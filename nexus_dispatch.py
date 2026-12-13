#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nexus 双核调度器（兼容旁路）：DeepSeek 拆解需求 -> 落盘 TASK -> 唤醒 codex exec 执行。

新版本请优先使用 `nxs --dag "需求"`（军师拆解 + 拓扑连发 + 验收/检查点）；
也可以直接 `python nexus_dispatch.py --forward "需求"` 转发到该路径。
本脚本默认仍走旧 DeepSeek 路径，仅作向后兼容。


只用标准库，不依赖 openai/httpx，避免第三方库损坏时整个调度器瘫痪。

用法:
    python nexus_dispatch.py "给项目加一个读取 CSV 的工具类"
    python nexus_dispatch.py --dry-run "写个冒烟测试"
    python nexus_dispatch.py --task-file TASK.md --sandbox read-only
    echo "需求" | python nexus_dispatch.py

环境变量:
    DEEPSEEK_API_KEY   必需（--task-file / --dry-run 除外）
    DEEPSEEK_BASE_URL  默认 https://api.deepseek.com
    DEEPSEEK_MODEL     默认 deepseek-chat
    NEXUS_SANDBOX      默认 workspace-write

退出码: 0 成功 / 2 参数或输入错误 / 3 DeepSeek 调用失败 / 4 找不到 codex / 5 codex 执行失败
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Protocol

EXIT_USAGE, EXIT_PM, EXIT_NO_CODEX, EXIT_CODEX = 2, 3, 4, 5
PROMPT_ARG_LIMIT = 8000  # Windows 命令行约 32k，留余量，超长改走文件引用

SYSTEM_PROMPT = """你是首席项目经理。用户的需求是一句话，你要把它转成给 Codex（一个只会严格执行、不会猜测的程序员）的作业指导书。

硬性要求：
1. 只输出一个 JSON 对象，不要任何解释文字、不要 Markdown 代码围栏。
2. JSON 恰好包含两个键：
   - "reasoning": 你对需求的拆解与架构取舍，简体中文，200 字以内。
   - "codex_instruction": 给 Codex 的 Markdown 任务书正文。
3. codex_instruction 必须写清：目标、要改动或新建的文件路径、接口/函数签名、边界条件与错误处理、验收标准（可执行的验证命令）。
4. 明确列出「不要做的事」，防止 Codex 顺手重构无关代码。
5. 信息不足时，在任务书里写明需要向用户确认的问题，禁止编造业务规则。
"""


class FileSystem(Protocol):
    def resolve(self, path: Path) -> Path: ...
    def is_file(self, path: Path) -> bool: ...
    def read_text(self, path: Path) -> str: ...
    def mkdir(self, path: Path) -> None: ...
    def exists(self, path: Path) -> bool: ...
    def write_text(self, path: Path, text: str) -> None: ...


class LocalFileSystem:
    def resolve(self, path: Path) -> Path:
        return path.resolve()

    def is_file(self, path: Path) -> bool:
        return path.is_file()

    def read_text(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def mkdir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)

    def exists(self, path: Path) -> bool:
        return path.exists()

    def write_text(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")


@dataclass(frozen=True)
class DispatchDependencies:
    fs: FileSystem
    post_json: Callable[[str, dict, str], dict]
    now: Callable[[], datetime]
    sleep: Callable[[float], None]
    which: Callable[[str], str | None]
    run_process: Callable[[list[str], Path], int]
    environ: Mapping[str, str]
    read_piped: Callable[[], str]
    read_line: Callable[[str], str]
    log: Callable[[str], None]
    setup_console: Callable[[], None]


def log(msg: str = "") -> None:
    print(msg, flush=True)


def setup_console() -> None:
    """Windows 控制台默认 cp936，打印中文/符号会 UnicodeEncodeError，强制 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def read_stdin_if_piped() -> str:
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    try:
        return sys.stdin.read()
    except (OSError, UnicodeDecodeError):
        return ""


def http_post_json(url: str, payload: dict, api_key: str, timeout: int = 180) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_codex_process(command: list[str], cwd: Path) -> int:
    # 关闭 stdin，避免 codex exec 把父进程的输入当成待读取的管道。
    return subprocess.run(command, cwd=str(cwd), stdin=subprocess.DEVNULL).returncode


def system_dependencies() -> DispatchDependencies:
    return DispatchDependencies(
        fs=LocalFileSystem(),
        post_json=http_post_json,
        now=datetime.now,
        sleep=time.sleep,
        which=shutil.which,
        run_process=run_codex_process,
        environ=os.environ,
        read_piped=read_stdin_if_piped,
        read_line=input,
        log=log,
        setup_console=setup_console,
    )


def call_deepseek(
    user_input: str, api_key: str, model: str, base_url: str, *, deps: DispatchDependencies | None = None,
) -> dict:
    deps = deps if deps is not None else system_dependencies()
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_input},
        ],
        # DeepSeek 的 JSON 模式要求提示词里出现 "json" 字样（上面已满足）
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
        "max_tokens": 4000,
        "stream": False,
    }

    last_err: Exception | None = None
    for attempt in (1, 2):
        try:
            resp = deps.post_json(url, payload, api_key)
            content = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            if content.strip():
                return parse_pm_json(content)
            last_err = RuntimeError("DeepSeek 返回了空 content（JSON 模式偶发）")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            last_err = RuntimeError(f"HTTP {e.code}: {detail}")
            if e.code in (400, 401, 403, 404):
                break  # 参数/密钥/地址错误，重试无意义
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last_err = e
        if attempt == 1:
            deps.log(f"⚠️  第 1 次调用失败（{last_err}），2 秒后重试...")
            deps.sleep(2)

    raise RuntimeError(f"DeepSeek 调用失败: {last_err}")


def parse_pm_json(raw: str) -> dict:
    """容忍模型偶尔套的 ```json 围栏或前后废话。"""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(text[start : end + 1])

    if not isinstance(data, dict):
        raise ValueError("PM 返回的不是 JSON 对象")
    instruction = str(data.get("codex_instruction") or "").strip()
    if not instruction:
        raise ValueError("PM 返回的 JSON 缺少 codex_instruction")
    return {"reasoning": str(data.get("reasoning") or "").strip(), "codex_instruction": instruction}


def write_task(instruction: str, cwd: Path, *, deps: DispatchDependencies | None = None) -> Path:
    """产物落在 .nexus/tasks/，自带 .gitignore，不污染仓库根目录。"""
    deps = deps if deps is not None else system_dependencies()
    task_dir = cwd / ".nexus" / "tasks"
    deps.fs.mkdir(task_dir)
    gitignore = cwd / ".nexus" / ".gitignore"
    if not deps.fs.exists(gitignore):
        deps.fs.write_text(gitignore, "*\n")

    stamp = deps.now().strftime("%Y%m%d-%H%M%S")
    task_file = task_dir / f"TASK-{stamp}.md"
    deps.fs.write_text(task_file, instruction.rstrip() + "\n")
    return task_file


def resolve_codex(*, deps: DispatchDependencies | None = None) -> str:
    """关键：Windows 上 npm 装的是 codex.cmd，subprocess 不查 PATHEXT，必须解析成绝对路径。"""
    deps = deps if deps is not None else system_dependencies()
    for name in ("codex", "codex.cmd", "codex.exe", "codex.bat"):
        found = deps.which(name)
        if found:
            return found
    raise FileNotFoundError("PATH 中找不到 codex 命令")


def build_prompt(task_file: Path, instruction: str, cwd: Path) -> str:
    header = (
        f"你在 {cwd} 目录下工作。下面是本次唯一的任务书（原文也已落盘：{task_file}）。\n\n"
        "执行规则：\n"
        "1. 只做任务书范围内的事；不要重构、格式化或删除无关代码与文件。\n"
        "2. 任务书有歧义或缺少必要信息时，不要猜测：停止改动，输出 `BLOCKED: 具体原因` 后退出。\n"
        "3. 完成后输出改动文件清单和验收命令的执行结果。\n\n"
        "===== 任务书开始 =====\n"
    )
    footer = "\n===== 任务书结束 ====="
    prompt = header + instruction + footer
    if len(prompt) > PROMPT_ARG_LIMIT:
        # 超长内容不塞命令行，交给 codex 自己读文件
        prompt = (
            f"你在 {cwd} 目录下工作。请先完整读取任务书文件：{task_file}，然后严格按其中的要求执行。\n"
            "只做任务书范围内的事；有歧义就输出 `BLOCKED: 原因` 后退出。"
        )
    return prompt


def dispatch(
    task_file: Path, instruction: str, cwd: Path, sandbox: str, extra: list[str], *,
    deps: DispatchDependencies | None = None,
) -> int:
    deps = deps if deps is not None else system_dependencies()
    codex = resolve_codex(deps=deps)
    cmd = [codex, "exec", "-C", str(cwd), "-s", sandbox, "--skip-git-repo-check", *extra]
    cmd.append(build_prompt(task_file, instruction, cwd))

    deps.log(f"👷 唤醒 Codex（sandbox={sandbox}）...\n" + "=" * 60)
    try:
        returncode = deps.run_process(cmd, cwd)
    except OSError as e:
        deps.log(f"❌ 启动 codex 失败: {e}")
        return EXIT_CODEX
    deps.log("=" * 60)
    if returncode != 0:
        deps.log(f"❌ Codex 退出码 {returncode}，未完成或中途失败。")
        return EXIT_CODEX
    deps.log("✅ Codex 执行完毕。")
    return 0


def forward_command(requirement: str) -> list[str]:
    """把需求转给 nxs --dag；不经过 DeepSeek。"""
    return [sys.executable, str(Path(__file__).with_name("nxs.py")),
            "--dag", requirement]


def forward_to_nxs(requirement: str, cwd: Path, dry_run: bool = False,
                   deps: DispatchDependencies | None = None) -> int:
    cmd = forward_command(requirement)
    log = deps.log if deps is not None else print
    if dry_run:
        log("🚫 dry-run：将执行 " + " ".join(cmd))
        return 0
    log("↪ 转发到 nxs --dag（军师拆解 + 拓扑连发）")
    try:
        return subprocess.run(cmd, cwd=str(cwd)).returncode
    except FileNotFoundError:
        log("❌ 找不到 nxs.py，无法转发")
        return EXIT_NO_CODEX


def main(argv: list[str] | None = None, *, deps: DispatchDependencies | None = None) -> int:
    deps = deps if deps is not None else system_dependencies()
    deps.setup_console()
    parser = argparse.ArgumentParser(description="DeepSeek 规划 + Codex 执行的本地调度器")
    parser.add_argument("prompt", nargs="?", help="开发需求，省略则进入交互输入")
    parser.add_argument("--task-file", help="跳过 DeepSeek，直接用这个 Markdown 当任务书")
    parser.add_argument("--sandbox", default=deps.environ.get("NEXUS_SANDBOX", "workspace-write"),
                        choices=["read-only", "workspace-write", "danger-full-access"])
    parser.add_argument("--model", default=deps.environ.get("DEEPSEEK_MODEL", "deepseek-chat"))
    parser.add_argument("--cwd", default=".", help="Codex 的工作根目录，默认当前目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划与命令，不调 API、不执行")
    parser.add_argument("--no-exec", action="store_true", help="生成任务书但不启动 Codex")
    parser.add_argument("--forward", action="store_true",
                        help="转发到 nxs --dag（推荐；不调用 DeepSeek）")
    parser.add_argument("--codex-arg", action="append", default=[], help="透传给 codex exec 的参数，可重复")
    args = parser.parse_args(argv)

    cwd = deps.fs.resolve(Path(args.cwd))

    if args.forward:
        requirement = (args.prompt or "").strip() or deps.read_piped().strip()
        if not requirement:
            deps.log("❌ 需求为空，无法转发。")
            return EXIT_USAGE
        return forward_to_nxs(requirement, cwd, args.dry_run, deps=deps)

    from nexus_core.product_runtime import Runtime

    if not args.dry_run and Runtime(cwd).db.is_file():
        deps.log("此项目已开启模型额度控制。旧派发入口无法核对计费渠道，请使用 --forward 走 nxs。")
        return EXIT_USAGE

    # ---- 1. 拿到任务书 ----
    if args.task_file:
        task_path = deps.fs.resolve(Path(args.task_file))
        if not deps.fs.is_file(task_path):
            deps.log(f"❌ 找不到任务书: {task_path}")
            return EXIT_USAGE
        instruction = deps.fs.read_text(task_path).strip()
        reasoning = "（跳过 DeepSeek，直接使用给定任务书）"
    else:
        user_input = (args.prompt or "").strip() or deps.read_piped().strip()
        if not user_input and not args.dry_run:
            try:
                user_input = deps.read_line("请输入你的开发需求:\n> ").strip()
            except EOFError:
                user_input = ""
        if not user_input:
            if args.dry_run:
                user_input = "（dry-run 占位需求）"
            else:
                deps.log("❌ 需求为空，退出。")
                return EXIT_USAGE

        api_key = (deps.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if args.dry_run:
            reasoning = "（dry-run：不调用 DeepSeek）"
            instruction = (
                "# 任务书（dry-run 占位）\n\n"
                f"- 原始需求：{user_input}\n"
                "- 目标：验证调度链路，不产生任何代码改动。\n"
                "- 验收：本文件存在且 Codex 命令可正常构造。\n"
            )
        else:
            if not api_key:
                deps.log("❌ 未设置 DEEPSEEK_API_KEY。请在环境变量中配置后重试。")
                return EXIT_USAGE
            deps.log("🧠 正在请求项目经理 (DeepSeek) 拆解任务...")
            try:
                plan = call_deepseek(
                    user_input, api_key, args.model,
                    deps.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"), deps=deps,
                )
            except Exception as e:  # noqa: BLE001 - 边界处统一收口
                deps.log(f"❌ {e}")
                return EXIT_PM
            reasoning, instruction = plan["reasoning"], plan["codex_instruction"]

    # ---- 2. 落盘 ----
    task_file = write_task(instruction, cwd, deps=deps)
    deps.log(f"💡 PM 思路: {reasoning}")
    deps.log(f"📝 任务书已生成: {task_file}")

    if args.no_exec or args.dry_run:
        try:
            codex = resolve_codex(deps=deps)
        except FileNotFoundError as e:
            codex = f"<未找到: {e}>"
        deps.log(f"🛠  将执行: {codex} exec -C {cwd} -s {args.sandbox} --skip-git-repo-check …")
        if args.dry_run:
            deps.log("🚫 dry-run：未启动 Codex。")
        return 0

    # ---- 3. 执行 ----
    # 注意：不要加 --ignore-user-config。实测它会同时切断 MCP，而全局 AGENTS.md 里的
    # MemoryOS 门禁要求先读记忆，Codex 会因此直接回一句「无法调用 memory_context」罢工。
    try:
        return dispatch(task_file, instruction, cwd, args.sandbox, list(args.codex_arg), deps=deps)
    except FileNotFoundError as e:
        deps.log(f"❌ {e}\n提示: 确认 codex 已安装（npm i -g @openai/codex）且在 PATH 中。")
        return EXIT_NO_CODEX


if __name__ == "__main__":
    sys.exit(main())
