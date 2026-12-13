#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gemini_web.py —— 用浏览器打开 Gemini 网页版，把回答打到 stdout。

存在的理由：Gemini CLI 对个人 Google 账号已停发登录，只剩网页版还能用同一份账号额度。
代价是脆：Google 改 DOM 就会挂，所以这里做了多重选择器和失败兜底。

用法（由 nxs 调用，也可手动）：
    python gemini_web.py --prompt-file 提示词.md
    python gemini_web.py --prompt "一句话" --headless
    python gemini_web.py --login          # 只打开浏览器让你登录，不做别的

首次使用需要人工登录一次，cookie 存在 ~/.nxs/gemini-profile，之后复用。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

PROFILE = Path(os.path.expanduser("~")) / ".nxs" / "gemini-profile"
URL = "https://gemini.google.com/app"
INPUT_SELECTORS = [
    'div.ql-editor[contenteditable="true"]',          # 实测主输入框
    'div[contenteditable="true"][aria-label*="输入"]',
    'div[contenteditable="true"]',
]
RESPONSE_SELECTORS = [
    "model-response",
    "message-content",
    ".response-container",
]


def die(msg: str, code: int = 3) -> None:
    print(f"GEMINI_WEB_ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def open_browser(headless: bool):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        die("未安装 playwright，执行：pip install playwright && python -m playwright install chromium")

    PROFILE.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    last_err = None
    for channel in ("chrome", None):
        try:
            ctx = pw.chromium.launch_persistent_context(
                str(PROFILE),
                headless=headless,
                channel=channel,
                args=["--disable-blink-features=AutomationControlled"],
                viewport={"width": 1280, "height": 900},
            )
            return pw, ctx
        except Exception as e:      # 没装 Chrome 就退回内置 chromium
            last_err = e
    die(f"启动浏览器失败：{last_err}")


def wait_login(page, interactive: bool) -> None:
    """只有被重定向到 Google 登录页时才需要人工登录；匿名也能直接对话。"""
    if "accounts.google.com" not in page.url:
        return
    if not interactive:
        die("被要求登录 Gemini。先手动运行：python gemini_web.py --login")
    print("请在打开的浏览器里登录 Google 账号，登录完成后自动继续…", flush=True)
    for _ in range(120):
        time.sleep(2)
        if "accounts.google.com" not in page.url:
            time.sleep(2)
            return
    die("等待登录超时")


def send_prompt(page, prompt: str, timeout: int) -> str:
    box = None
    for sel in INPUT_SELECTORS:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=20000)
            box = loc
            break
        except Exception:
            continue
    if box is None:
        die("找不到输入框（页面结构可能变了）")

    box.click()
    # Quill 编辑器用 insert_text 一次性插入最稳，逐字 type 又慢又容易丢
    page.keyboard.insert_text(prompt)
    page.wait_for_timeout(600)
    page.keyboard.press("Enter")

    deadline = time.time() + timeout
    last, stable, best = "", 0, ""
    while time.time() < deadline:
        time.sleep(1.5)
        text = ""
        for sel in RESPONSE_SELECTORS:
            try:
                nodes = page.query_selector_all(sel)
                if nodes:
                    text = nodes[-1].inner_text()
                    break
            except Exception:
                continue
        if text and text == last:
            stable += 1
            if stable >= 3:          # 连续 3 次没变化，认定生成结束
                best = text
                break
        else:
            stable = 0
        last = text

    if not best:
        die(f"{timeout}s 内没等到回答（可能被风控或页面结构变了）")
    return best.strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt")
    ap.add_argument("--prompt-file")
    ap.add_argument("--login", action="store_true", help="只打开浏览器登录")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--version", action="version", version="gemini-web 1.0")
    args = ap.parse_args()

    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    else:
        prompt = args.prompt or ""

    pw, ctx = open_browser(args.headless)
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        wait_login(page, interactive=not args.headless and not args.login)
        if args.login:
            print("已登录，profile 保存在 " + str(PROFILE), flush=True)
            return 0
        if not prompt.strip():
            die("没有收到提示词")
        print(send_prompt(page, prompt, args.timeout))
        return 0
    finally:
        try:
            ctx.close()
            pw.stop()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
