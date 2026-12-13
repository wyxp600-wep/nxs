# -*- coding: utf-8 -*-
"""把三家 CLI 的 stream-json NDJSON 解析成统一的增量 / 进度 / 结果事件。

后端只负责「原样透传」：文本增量、工具进度、最终全文、错误，一个都不丢。
是否折叠、滑动窗口多大、怎么收起，全部由渲染层决定。

只依赖标准库。
"""

from __future__ import annotations

import json


# ---------------------------------------------------------------- 事件

class StreamChunk:
    """一条待渲染的流事件。"""

    __slots__ = ("kind", "text", "tool", "detail", "is_error")

    def __init__(self, kind: str, text: str = "", tool: str = "",
                 detail: str = "", is_error: bool = False) -> None:
        self.kind = kind          # delta / activity / tool / final / error
        self.text = text
        self.tool = tool
        self.detail = detail
        self.is_error = is_error

    def __repr__(self) -> str:
        return f"StreamChunk({self.kind!r}, {self.text!r}, {self.tool!r})"


# ---------------------------------------------------------------- 工具函数

def _loads(line: str) -> dict | None:
    text = (line or "").strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _short(value: object, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _tool_detail(params: object) -> str:
    """从各引擎五花八门的参数里挑一条最能说明「在干什么」的线索。"""
    if not isinstance(params, dict) or not params:
        return ""
    for key in ("CommandLine", "command", "cmd", "path", "file_path",
                "file", "pattern", "query", "url", "prompt"):
        if key in params and isinstance(params[key], (str, int, float)):
            return _short(params[key])
    args = params.get("Arguments") or params.get("arguments")
    if isinstance(args, dict):
        for value in args.values():
            if isinstance(value, str) and value.strip():
                return _short(value)
    pairs = [f"{key}={value}" for key, value in list(params.items())[:2]
             if isinstance(value, (str, int, float))]
    return _short(", ".join(pairs))


# ---------------------------------------------------------------- 适配器

class StreamJsonAdapter:
    """统一入口：feed(line) -> list[StreamChunk]。"""

    engine = ""

    def __init__(self) -> None:
        self.answer = ""        # 已累积的助手正文
        self.done_text = ""     # result 事件里的权威全文
        self.error = ""         # 非空即失败
        self.saw_delta = False

    # ---- 子类实现 ----
    def feed(self, line: str) -> list[StreamChunk]:
        raise NotImplementedError

    def close(self) -> list[StreamChunk]:
        return []

    # ---- 公共工具 ----
    def _delta(self, text: str) -> StreamChunk:
        self.answer += text
        self.saw_delta = True
        return StreamChunk("delta", text=text)

    @property
    def final_text(self) -> str:
        return self.done_text or self.answer


class AgyAdapter(StreamJsonAdapter):
    """agy 1.5.x：step_update.text_delta 是增量；result.response 是全文。"""

    engine = "agy"

    def __init__(self) -> None:
        super().__init__()
        self._tool_steps: set[object] = set()
        self._thinking_steps: set[object] = set()

    def feed(self, line: str) -> list[StreamChunk]:
        event = _loads(line)
        if event is None:
            return []
        name = str(event.get("event") or "")

        if name == "step_update":
            step = event.get("step_update") or {}
            out: list[StreamChunk] = []
            step_type = step.get("step_type")
            index = step.get("step_index")
            state = str(step.get("state") or "").upper()
            if step_type in ("thinking", "thought", "reasoning"):
                delta = step.get("text_delta")
                if isinstance(delta, str) and delta:
                    self._thinking_steps.add(index)
                    return [StreamChunk("thinking", text=delta)]
                if index not in self._thinking_steps:
                    self._thinking_steps.add(index)
                    return [StreamChunk("activity", text="引擎正在推理")]
                return []
            delta = step.get("text_delta")
            if step_type in (None, "agent_response") and isinstance(delta, str) and delta:
                out.append(self._delta(delta))
            if step_type == "tool":
                tool = str(step.get("tool_name") or "tool")
                detail = _tool_detail(
                    (step.get("tool_info") or {}).get("parameters") or {})
                if state == "ACTIVE" and index not in self._tool_steps:
                    self._tool_steps.add(index)
                    out.append(StreamChunk("tool", tool=tool, detail=detail))
                elif state == "ERROR":
                    self.error = self.error or f"{tool} 失败"
                    out.append(StreamChunk("error", text=self.error))
            return out

        if name == "result":
            result = event.get("result") or {}
            status = str(result.get("status") or "").lower()
            text = result.get("response")
            if isinstance(text, str) and text:
                self.done_text = text
            if status and status not in ("success", "ok", "done", "completed"):
                self.error = self.error or _short(text) or f"agy: {status}"
                return [StreamChunk("error", text=self.error)]
            return [StreamChunk("final", text=self.done_text)]

        if name == "error":
            message = event.get("message") or event.get("error") or "agy 运行失败"
            self.error = self.error or _short(message)
            return [StreamChunk("error", text=self.error)]
        return []


class ClaudeAdapter(StreamJsonAdapter):
    """claude -p --output-format stream-json --include-partial-messages。

    增量来自 stream_event.content_block_delta.text_delta；
    assistant 整条消息只在没有增量时兜底，避免重复。
    """

    engine = "claude"

    def __init__(self) -> None:
        super().__init__()
        self._message_has_delta = False
        self._tool_blocks: dict[int, tuple[str, list[str]]] = {}

    def feed(self, line: str) -> list[StreamChunk]:
        event = _loads(line)
        if event is None:
            return []
        kind = str(event.get("type") or "")

        if kind == "stream_event":
            inner = event.get("event") or {}
            inner_kind = str(inner.get("type") or "")
            if inner_kind == "message_start":
                self._message_has_delta = False
                self._tool_blocks.clear()
            elif inner_kind == "content_block_delta":
                delta = inner.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "text_delta":
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        self._message_has_delta = True
                        return [self._delta(text)]
                elif dtype == "thinking_delta":
                    thinking = delta.get("thinking")
                    if isinstance(thinking, str) and thinking:
                        return [StreamChunk("thinking", text=thinking)]
                elif dtype == "input_json_delta":
                    idx = inner.get("index")
                    part = delta.get("partial_json")
                    if idx in self._tool_blocks and isinstance(part, str) and part:
                        self._tool_blocks[idx][1].append(part)
            elif inner_kind == "content_block_start":
                block = inner.get("content_block") or {}
                btype = block.get("type")
                if btype in ("thinking", "redacted_thinking"):
                    return [StreamChunk("activity", text="引擎正在推理")]
                if btype == "tool_use":
                    tool_name = str(block.get("name") or "tool")
                    idx = inner.get("index")
                    if isinstance(idx, int):
                        self._tool_blocks[idx] = (tool_name, [])
                    return [StreamChunk("tool",
                                        tool=tool_name,
                                        detail=_tool_detail(block.get("input") or {}))]
            elif inner_kind == "content_block_stop":
                idx = inner.get("index")
                info = self._tool_blocks.pop(idx, None)
                if info:
                    tool_name, parts = info
                    raw_json = "".join(parts).strip()
                    if raw_json:
                        parsed = _loads(raw_json)
                        detail = _tool_detail(parsed) if parsed else _short(raw_json, 140)
                        if detail:
                            return [StreamChunk("tool", tool=tool_name, detail=detail)]
            return []

        if kind == "user":
            message = event.get("message") or {}
            out: list[StreamChunk] = []
            for block in (message.get("content") or []):
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    if block.get("is_error"):
                        out.append(StreamChunk("activity", text=f"⚠ 工具返回错误：{_short(block.get('content'), 100)}"))
            return out

        if kind == "assistant":
            if self._message_has_delta:
                return []
            message = event.get("message") or {}
            text = "".join(
                block.get("text", "")
                for block in (message.get("content") or [])
                if isinstance(block, dict) and block.get("type") == "text")
            return [self._delta(text)] if text else []

        if kind == "result":
            text = event.get("result")
            if isinstance(text, str) and text:
                self.done_text = text
            if event.get("is_error") or str(event.get("subtype") or "").startswith("error"):
                self.error = self.error or _short(text) or "claude 运行失败"
                return [StreamChunk("error", text=self.error)]
            return [StreamChunk("final", text=self.done_text)]
        return []


class GeminiAdapter(StreamJsonAdapter):
    """gemini -p --output-format stream-json。

    助手消息带 delta=true 时是增量；否则是完整消息，仅在未见过增量时采用。
    """

    engine = "gemini"

    def feed(self, line: str) -> list[StreamChunk]:
        event = _loads(line)
        if event is None:
            return []
        kind = str(event.get("type") or "")

        if kind == "message":
            if str(event.get("role") or "") != "assistant":
                return []
            content = event.get("content")
            if not isinstance(content, str) or not content:
                return []
            if event.get("delta"):
                return [self._delta(content)]
            if self.saw_delta:
                return []
            return [self._delta(content)]

        if kind in ("result", "error"):
            status = str(event.get("status") or "").lower()
            text = event.get("content") or event.get("message") or ""
            if kind == "error" or status not in ("", "success", "ok", "done", "completed"):
                self.error = self.error or _short(text) or f"gemini: {status or 'error'}"
                return [StreamChunk("error", text=self.error)]
            if isinstance(text, str) and text:
                self.done_text = text
            return [StreamChunk("final", text=self.done_text)]

        if kind in ("tool_call", "tool_call_request") or event.get("tool"):
            return [StreamChunk("tool",
                                tool=str(event.get("tool") or event.get("name") or "tool"),
                                detail=_tool_detail(event.get("args")
                                                    or event.get("input") or {}))]
        return []


class PiAdapter(StreamJsonAdapter):
    """Pi JSON event mode. Only assistant text becomes the task artifact."""

    engine = "pi"

    def __init__(self) -> None:
        super().__init__()
        self._streamed_blocks: set[int] = set()
        self._thinking = False

    def feed(self, line: str) -> list[StreamChunk]:
        event = _loads(line)
        if event is None:
            return []
        kind = event.get("type")
        if kind == "agent_start":
            return [StreamChunk("activity", text="引擎已开始处理请求")]
        if kind == "message_start" and (event.get("message") or {}).get("role") == "assistant":
            self._streamed_blocks.clear()
            self._thinking = False
        elif kind == "message_update":
            update = event.get("assistantMessageEvent") or {}
            update_kind = update.get("type")
            index = update.get("contentIndex", 0)
            if update_kind == "text_delta":
                text = update.get("delta")
                if isinstance(text, str) and text:
                    self._streamed_blocks.add(index)
                    return [self._delta(text)]
            if update_kind == "thinking_delta":
                thinking = update.get("delta")
                if isinstance(thinking, str) and thinking:
                    self._thinking = True
                    return [StreamChunk("thinking", text=thinking)]
            if update_kind in ("thinking_start", "thinking_delta") and not self._thinking:
                self._thinking = True
                return [StreamChunk("activity", text="引擎正在推理")]
        elif kind == "message_end":
            message = event.get("message") or {}
            if message.get("role") != "assistant":
                return []
            text_blocks = [(index, block["text"]) for index, block in
                           enumerate(message.get("content") or [])
                           if isinstance(block, dict) and block.get("type") == "text"
                           and isinstance(block.get("text"), str) and block["text"]]
            out = [self._delta(text) for index, text in text_blocks
                   if index not in self._streamed_blocks]
            if text_blocks:
                self.done_text = "".join(text + "\n" for _, text in text_blocks)
                if not text_blocks[-1][1].endswith("\n"):
                    out.append(self._delta("\n"))
            self._streamed_blocks.clear()
            self._thinking = False
            return out
        elif kind in ("tool_execution_start", "tool_execution_end"):
            tool = _short(event.get("toolName") or "工具", 80)
            if kind == "tool_execution_start":
                args = event.get("args") or {}
                target = _short(args.get("path") or args.get("file_path") or "") if isinstance(args, dict) else ""
                return [StreamChunk("tool", tool=tool, detail=target)]
            status = "失败" if event.get("isError") else "完成"
            return [StreamChunk("activity", text=f"{tool} · {status}")]
        elif kind == "agent_end" and not event.get("willRetry"):
            message = next((item for item in reversed(event.get("messages") or [])
                            if isinstance(item, dict) and item.get("role") == "assistant"), {})
            reason = message.get("stopReason")
            if reason in ("error", "aborted", "length"):
                self.error = _short(message.get("errorMessage") or {
                    "error": "Pi 请求失败", "aborted": "Pi 请求已中断",
                    "length": "Pi 输出达到长度限制",
                }[reason])
                return [StreamChunk("error", text=self.error)]
        return []


_ADAPTERS = {
    "agy": AgyAdapter,
    "claude": ClaudeAdapter,
    "gemini": GeminiAdapter,
    "pi": PiAdapter,
}


def adapter_for(engine: str) -> StreamJsonAdapter | None:
    """只有显式支持的引擎才接管；其余保持原来的纯文本路径。"""
    factory = _ADAPTERS.get((engine or "").strip().lower())
    return factory() if factory is not None else None
