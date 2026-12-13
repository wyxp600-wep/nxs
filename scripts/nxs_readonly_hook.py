# -*- coding: utf-8 -*-
"""agy 的 PreToolUse 钩子：只读阶段拒绝一切可能改动工作区的工具。

由 nxs 在只读棒（军师 / 主指挥）运行期间临时写入 <cwd>/.agents/hooks.json，
并通过环境变量 NXS_READONLY=1 激活；其他阶段钩子显式放行，不影响正常写入。

输入（stdin）：agy 传入的 JSON，工具名在 toolCall.name。
输出（stdout）：{"decision": "allow" | "deny", "reason": "..."}
"""

from __future__ import annotations

import json
import os
import sys

READ_TOOLS = {
    "read_file", "view_file", "list_dir", "grep_search", "find_by_name",
    "read_url_content", "read_resource", "list_resources", "search_web",
    "read_browser_page", "list_browser_pages",
    "capture_browser_screenshot", "capture_browser_console_logs",
    "command_status", "wait", "wait_5_seconds", "finish", "ask_question",
}


def main() -> int:
    if os.environ.get("NXS_READONLY") != "1":
        # 钩子文件可能因异常残留；非只读阶段必须显式放行，否则 agy 会拒绝所有工具。
        print(json.dumps({"decision": "allow"}))
        return 0
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        print(json.dumps({"decision": "allow"}))
        return 0
    call = payload.get("toolCall") if isinstance(payload, dict) else None
    if not isinstance(call, dict):
        call = {}
    name = str(call.get("name") or payload.get("tool_name") or "")
    if name in READ_TOOLS:
        print(json.dumps({"decision": "allow"}))
    else:
        print(json.dumps({
            "decision": "deny",
            "reason": f"只读阶段不允许调用 {name or '未知工具'}；请使用读取类工具继续。",
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
