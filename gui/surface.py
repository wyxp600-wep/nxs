# -*- coding: utf-8 -*-
"""QtSurface：接管 ui._surface 的第三渲染层。

契约与 tui.FullScreen 相同。所有方法都可能从 worker 线程调用，
因此这里只做线程安全的缓冲，真正的 Qt 更新由 GUI 线程的定时器排空。
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass

import ui
from gui.editor import INBOX


def _plain(text: str) -> str:
    if not text:
        return ""
    if "\x1b" in text:
        try:
            return ui.strip_ansi(text)
        except Exception:
            pass
    return text


@dataclass
class Entry:
    kind: str          # line / event / piece / notice
    text: str
    color: str = ""
    block_id: str | None = None
    raw_lines: tuple[str, ...] = ()
    at: float = 0.0


class QtSurface:
    """实现 tui.FullScreen 的最小可用契约。"""

    instant_stream = True

    def __init__(self, bridge):
        self.bridge = bridge
        self.stream = sys.stdout
        self.viewport = None
        self.cols = 120
        self.rows = 40
        self.input_rows = 3
        self.engines: tuple[str, str, str] | None = None
        self.stage = -1
        self.entered = False
        self._lock = threading.RLock()
        self._piece_text = ""
        self._piece_color = ""
        self._piece_run = None
        self._closed = False

    # ---- 生命周期 ----
    def enter(self) -> None:
        self.entered = True
        self.bridge.sig_surface_entered.emit()

    def exit(self) -> None:
        self._closed = True
        self.bridge.sig_surface_exited.emit()

    def welcome(self, lines) -> None:
        for line in lines or ():
            self.append_line(line)

    # ---- 输出 ----
    def append(self, event) -> None:
        kind = getattr(event, "kind", "event") or "event"
        text = _plain(getattr(event, "text", "") or "")
        raw = tuple(_plain(x) for x in (getattr(event, "raw_lines", ()) or ()))
        if not text and not raw and kind not in ("stage-start", "stage-end"):
            return
        self._push(Entry(kind=kind,
                         text=text,
                         color=getattr(event, "color", "") or "",
                         block_id=getattr(event, "block_id", None),
                         raw_lines=raw,
                         at=time.time()))

    def append_line(self, text: str = "", color: str = "") -> None:
        self._push(Entry(kind="line", text=_plain(text), color=color or "", at=time.time()))

    def append_piece(self, run_id, text: str, color: str = "", final: bool = False) -> None:
        """PacedPiece 流式片段：增量立即上报，final 时落整行。"""
        with self._lock:
            clean = _plain(text or "")
            if not clean and not final:
                return
            if self._piece_run not in (None, run_id) and self._piece_text:
                self._pending(Entry(kind="line", text=self._piece_text,
                                    color=self._piece_color, at=time.time()),
                              render=False)
                self._piece_text = ""
            self._piece_run = run_id
            self._piece_text += clean
            if color:
                self._piece_color = color
            if final:
                entry = Entry(kind="line", text=self._piece_text,
                              color=self._piece_color, at=time.time())
                self._piece_text = ""
                self._piece_color = ""
                self._pending(entry, render=False)
            elif clean:
                self._pending(Entry(kind="partial", text=clean,
                                    color=self._piece_color,
                                    block_id=str(run_id), at=time.time()),
                              render=False)

    # ---- 状态 ----
    def set_status(self, left: str, right: str = "") -> None:
        self.bridge.sig_status.emit(_plain(left), _plain(right))

    def set_stage(self, index: int) -> None:
        self.stage = index
        self.bridge.sig_stage.emit(int(index))

    def set_input(self, segments, prefix: str = "❯ ", ghost: str = "",
                  candidates=(), active: int = 0, notice: str = "",
                  cursor=None) -> None:
        self.bridge.sig_input_state.emit({
            "piece": "",
            "prefix": prefix,
            "ghost": ghost,
            "candidates": list(candidates),
            "active": active,
            "notice": notice,
        })

    def rewind(self, run_id: str) -> None:
        self.bridge.sig_rewind.emit(str(run_id))

    def mark_turn(self, run_id: str) -> None:
        self.bridge.sig_turn.emit(str(run_id))

    def render(self) -> None:
        self.bridge.sig_repaint.emit()

    # ---- 内部 ----
    def _pending(self, entry: Entry, render: bool = True) -> None:
        self.bridge.push_entry(entry)
        if render:
            self.bridge.sig_repaint.emit()

    def _push(self, entry: Entry) -> None:
        if self._closed:
            return
        with self._lock:
            self._pending(entry)

    def size(self) -> tuple[int, int]:
        return self.cols, self.rows

    def acquire_runtime_input(self):
        return INBOX.acquire_runtime_input()

    def release_runtime_input(self, inputs):
        return INBOX.release_runtime_input(inputs)
