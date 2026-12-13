# -*- coding: utf-8 -*-
"""轻量输入与会话状态适配层（已退役全屏终端交互编辑器）。"""

from __future__ import annotations

import json
import queue
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from events import InputEvent, Segment


@dataclass
class EditorResult:
    text: str = ""
    segments: tuple[Segment, ...] = ()
    cancelled: bool = False
    eof: bool = False


def serialize_segments(segments: list[Segment] | tuple[Segment, ...] | None) -> str:
    return "".join(seg.text for seg in (segments or ()))


def segments_display(segments: list[Segment] | tuple[Segment, ...] | None, cursor: int | None = None) -> str:
    return serialize_segments(segments)


def next_step_suggestion(requirement: str = "", touched: tuple[str, ...] = ()) -> str:
    return ""


class KeyboardReader:
    def __init__(self) -> None:
        self._q: queue.SimpleQueue[InputEvent] = queue.SimpleQueue()

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass

    def feed(self, event: InputEvent) -> None:
        self._q.put(event)

    def read_nowait(self) -> InputEvent | None:
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def read_key(self, timeout: float | None = None) -> InputEvent | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None


def acquire_keyboard_reader() -> queue.SimpleQueue[InputEvent]:
    return queue.SimpleQueue()


def release_keyboard_reader(events: queue.SimpleQueue[InputEvent]) -> None:
    pass


class RuntimeInputBuffer:
    """运行期输入与纠偏缓冲（保持与 nxs._stream_run 的完整接口契约）。"""

    def __init__(self, **_kwargs) -> None:
        self.segments: list[Segment] = []
        self._submissions: list[tuple[Segment, ...]] = []
        self.cancelled = False
        self._lock = threading.RLock()
        self.queued: list[tuple[Segment, ...]] | None = None
        self.steering: list[Segment] | None = None

    def feed(self, event: InputEvent) -> bool:
        with self._lock:
            key = (event.key or "").upper()
            if event.kind in ("text", "paste"):
                if event.segments:
                    self.segments.extend(event.segments)
                elif event.key:
                    self.segments.append(Segment("text", event.key))
                return True
            if key == "ALT_ENTER" and self.steering is not None:
                if self.segments:
                    if self.steering:
                        self.steering.append(Segment("text", "\n"))
                    self.steering.extend(self.segments)
                    self.segments.clear()
                return True
            if key == "ENTER":
                if self.segments:
                    self._submissions.append(tuple(self.segments))
                    self.segments.clear()
                return True
            if key == "BACKSPACE" and self.segments:
                last = self.segments.pop()
                if len(last.text) > 1:
                    self.segments.append(Segment(last.kind, last.text[:-1]))
                return True
            return False

    def draft_segments(self) -> tuple[Segment, ...]:
        with self._lock:
            return tuple(self.segments)

    def take_submissions(self) -> list[tuple[Segment, ...]]:
        with self._lock:
            items, self._submissions = self._submissions, []
            return items

    def clear_draft(self) -> None:
        with self._lock:
            self.segments.clear()

    def cancel(self, *, discard: bool = False) -> None:
        with self._lock:
            self.cancelled = True
            if discard:
                self.segments.clear()
                self._submissions.clear()

    def render(self) -> None:
        pass

    def clear_line(self) -> None:
        pass


class InputStateStore:
    """持久化最近输入历史与草稿到 .nexus/input-state.json。"""

    def __init__(self, cwd: Path) -> None:
        self.path = Path(cwd) / ".nexus" / "input-state.json"
        self.history: list[tuple[Segment, ...]] = []
        self.draft: tuple[Segment, ...] = ()
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for row in data.get("history", [])[-200:]:
            if isinstance(row, list):
                self.history.append(tuple(Segment(str(s.get("kind", "text")), str(s.get("text", "")))
                                          for s in row if isinstance(s, dict)))

    def snapshot(self, *, before: tuple[Segment, ...] = ()) -> dict[str, Any]:
        return {
            "version": 1,
            "history": [[{"kind": s.kind, "text": s.text, "atomic": False} for s in row]
                        for row in self.history[-50:]],
            "draft": [{"kind": s.kind, "text": s.text, "atomic": False} for s in (before or self.draft)],
        }

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.snapshot(), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def set_draft(self, segments: tuple[Segment, ...] | list[Segment]) -> None:
        self.draft = tuple(segments or ())
        self.save()

    def record_submission(self, segments: tuple[Segment, ...] | list[Segment]) -> None:
        segs = tuple(segments or ())
        if segs:
            self.history.append(segs)
            self.history = self.history[-200:]
        self.draft = ()
        self.save()


class FileCandidateProvider:
    def __init__(self, cwd: Path) -> None:
        self.cwd = Path(cwd)

    def candidates(self, query: str = "") -> list[str]:
        return []


class ClipboardAdapter:
    def __init__(self, cwd: Path) -> None:
        self.cwd = Path(cwd)

    def read_text(self) -> str:
        return ""

    def write_text(self, text: str) -> bool:
        return False


class LineEditor:
    """最小命令行输入基类（GUI 由 GuiEditor 覆写 read()）。"""

    continues_session = False

    def __init__(self, slash_commands=(), skills=(), **_kwargs) -> None:
        self.slash_commands = list(slash_commands)
        self.skills = list(skills)
        self.history: list[Any] = list(_kwargs.get("history") or [])
        self.segments: list[Segment] = list(_kwargs.get("draft") or [])
        self.cancelled = False
        self.eof = False
        self.modal = False
        self.double_escape = False
        self.on_shift_tab = None
        self.draft_update = None
        self.on_idle = None

    def _result(self, *, cancelled: bool = False, eof: bool = False) -> EditorResult:
        return EditorResult(text="", segments=(), cancelled=cancelled, eof=eof)

    def set_ghost(self, text: str) -> None:
        pass

    def reset(self, draft=()) -> None:
        self.segments = list(draft or ())

    def read(self, prefix: str = "❯ ", hint: str = "") -> EditorResult:
        try:
            line = input(prefix)
        except EOFError:
            self.eof = True
            return self._result(eof=True)
        except KeyboardInterrupt:
            self.cancelled = True
            return self._result(cancelled=True)
        segs = (Segment("text", line),) if line else ()
        self.segments = list(segs)
        return EditorResult(text=line, segments=segs)
