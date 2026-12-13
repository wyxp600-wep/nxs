#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gemini_bridge.py —— 走本机 magpie 的 Gemini 网页桥（OpenAI 兼容接口）。

背景：Gemini CLI 对个人账号已停发登录，Gemini 桌面版是 Electron 壳、还不吃
--remote-debugging-port。但 magpie 起了个 gemini-web2api-go，把网页后端暴露成
/v1/chat/completions，账号 cookie 由它自己维护。这个脚本就是那层薄适配。

地址默认 http://127.0.0.1:8083；key 依次取：
  1. 环境变量 GEMINI_BRIDGE_API_KEY
  2. ~/.local/share/magpie-gemini-web/secrets.json 的 apiKey
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE = os.environ.get("GEMINI_BRIDGE_BASE", "http://127.0.0.1:8083")
SECRETS = Path(os.path.expanduser("~")) / ".local/share/magpie-gemini-web/secrets.json"


def die(msg: str, code: int = 3) -> None:
    print(f"GEMINI_BRIDGE_ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def read_key() -> str:
    key = os.environ.get("GEMINI_BRIDGE_API_KEY", "").strip()
    if key:
        return key
    if SECRETS.is_file():
        try:
            return (json.loads(SECRETS.read_text(encoding="utf-8")).get("apiKey") or "").strip()
        except (OSError, json.JSONDecodeError):
            pass
    die("找不到桥的 apiKey：设 GEMINI_BRIDGE_API_KEY，或确认 magpie 的 gemini-web 服务在跑")
    return ""


def call(base: str, key: str, model: str, prompt: str, timeout: int) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        die(f"HTTP {e.code}：{body}")
    except (urllib.error.URLError, TimeoutError) as e:
        die(f"连不上 {base}（{e}）。确认 magpie 的 Gemini 桥在跑")

    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError):
        die(f"返回结构异常：{json.dumps(data, ensure_ascii=False)[:300]}")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt")
    ap.add_argument("--prompt-file")
    ap.add_argument("--model", default=os.environ.get("GEMINI_BRIDGE_MODEL", "gemini-4-hydrogen"))
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--version", action="version", version="gemini-bridge 1.0")
    args = ap.parse_args()

    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file \
        else (args.prompt or "")
    if not prompt.strip():
        die("没有提示词")

    key = read_key()
    t0 = time.time()
    out = call(DEFAULT_BASE, key, args.model, prompt, args.timeout)
    if not out:
        die("模型返回空内容")
    print(out)
    print(f"[gemini-bridge] {args.model} {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
