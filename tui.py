# -*- coding: utf-8 -*-
"""已退役全屏终端 TUI 的最小兼容壳（桌面端与普通 CLI 无需全屏缓冲）。"""

from __future__ import annotations

import sys
from pathlib import Path

from events import OutputEvent


def default_header(version: str, cwd: Path, slots: dict, project_context: str = "") -> tuple[str, str]:
    chain = f"{slots['strategist'][0]} → {slots['commander'][0]} → {' → '.join(slots['worker'])}"
    note = " · 已加载项目规范" if project_context else ""
    return f"nxs {version} · {cwd.name or cwd}", f"{chain}{note}"


class FullScreen:
    """降级为标准流输出的空壳，保持 nxs_entry / nxs 调用兼容。"""

    def __init__(self, stream=None, **_kwargs) -> None:
        self.stream = stream or sys.stdout
        self.entered = False
        self.stage = -1

    def enter(self) -> None:
        self.entered = True

    def exit(self) -> None:
        self.entered = False

    def set_header(self, *_args, **_kwargs) -> None:
        pass

    def welcome(self, lines=()) -> None:
        for line in lines or ():
            self.append_line(line)

    def rewind(self, run_id: str) -> None:
        pass

    def mark_turn(self, run_id: str) -> None:
        pass

    def set_stage(self, index: int) -> None:
        self.stage = index

    def set_status(self, left: str, right: str = "") -> None:
        pass

    def set_input(self, *_args, **_kwargs) -> None:
        pass

    def append(self, event: OutputEvent) -> None:
        text = getattr(event, "text", "") or ""
        if text:
            self.append_line(text)

    def append_piece(self, _run_id, text: str, _color: str = "", final: bool = False) -> None:
        if text:
            try:
                self.stream.write(text + ("\n" if final and not text.endswith("\n") else ""))
                self.stream.flush()
            except OSError:
                pass

    def append_line(self, text: str = "", _color: str = "") -> None:
        try:
            self.stream.write(f"{text}\n")
            self.stream.flush()
        except OSError:
            pass

    def render(self) -> None:
        pass
