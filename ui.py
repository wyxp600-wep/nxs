# -*- coding: utf-8 -*-
"""轻量终端输出与 GUI Surface 路由层（已退役全屏 TUI 渲染器）。"""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from events import OutputEvent

RESET = "\x1b[0m"
_ANSI_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-9;?]*[A-Za-z])")
_LOCK = threading.RLock()
_SURFACE = None


@dataclass(frozen=True)
class ThemeSpec:
    name: str
    panel: str = "rounded"
    frame_ms: int = 33
    rgb: bool = True


THEMES: dict[str, ThemeSpec] = {
    "editorial": ThemeSpec("editorial"),
    "neon": ThemeSpec("neon"),
    "mono": ThemeSpec("mono", rgb=False),
}
_THEME = THEMES["editorial"]


@dataclass(frozen=True)
class Capabilities:
    tty: bool = False
    ansi: bool = False
    unicode: bool = True
    color_depth: int = 0
    sync_2026: bool = False
    motion: bool = False
    osc8: bool = False
    osc52: bool = False
    notify9: bool = False
    notify777: bool = False


@dataclass(frozen=True)
class MotionPolicy:
    enabled: bool = False
    frame_ms: int = 33


_CAPS = Capabilities()
_MOTION = MotionPolicy()


@dataclass(frozen=True)
class PacedPiece:
    run_id: str
    text: str
    color: str = ""
    final: bool = False


class DisplayPacer:
    def __init__(self, **_kwargs) -> None:
        self._buf: list[PacedPiece] = []

    @property
    def pending(self) -> bool:
        return bool(self._buf)

    @property
    def pending_units(self) -> int:
        return sum(len(p.text) for p in self._buf)

    def enqueue(self, piece: PacedPiece) -> None:
        self._buf.append(piece)

    def pump(self) -> list[PacedPiece]:
        return self.flush()

    def flush(self) -> list[PacedPiece]:
        items, self._buf = self._buf, []
        return items


class Ticker:
    def __init__(self, policy: MotionPolicy | None = None, **_kwargs) -> None:
        self.policy = policy or _MOTION
        self._active = False
        self._last = time.monotonic()

    @property
    def active(self) -> bool:
        return self._active

    def reset(self) -> None:
        self._last = time.monotonic()

    def suspend(self) -> None:
        self._active = False

    def resume(self) -> None:
        self._active = True

    def set_active(self, value: bool) -> None:
        self._active = bool(value)

    def poll(self) -> bool:
        return False

    def wait_seconds(self) -> float:
        return 0.05


def output_lock() -> threading.RLock:
    return _LOCK


def enable_console_ansi() -> bool:
    return bool(sys.stdout and sys.stdout.isatty())


def configure(theme: str | None = None, *, windows_ansi: bool = False, stream=None, env=None) -> ThemeSpec:
    global _THEME, _CAPS
    if theme:
        if theme not in THEMES:
            raise ValueError(f"未知主题: {theme}")
        _THEME = THEMES[theme]
    tty = bool((stream or sys.stdout) and (stream or sys.stdout).isatty())
    ansi = tty and (windows_ansi or os.name != "nt")
    _CAPS = Capabilities(tty=tty, ansi=ansi, unicode=True, color_depth=24 if ansi else 0)
    return _THEME


def select_theme(name: str) -> ThemeSpec:
    return configure(name)


def current_theme() -> ThemeSpec:
    return _THEME


def capabilities() -> Capabilities:
    return _CAPS


def refresh_capabilities() -> Capabilities:
    return _CAPS


def motion_policy() -> MotionPolicy:
    return _MOTION


def set_surface(surface) -> None:
    global _SURFACE
    _SURFACE = surface
    if surface is not None and hasattr(surface, "enter") and not getattr(surface, "entered", False):
        surface.enter()


def clear_surface() -> None:
    global _SURFACE
    surf, _SURFACE = _SURFACE, None
    if surf is not None and hasattr(surf, "exit"):
        try:
            surf.exit()
        except Exception:
            pass


def active_surface():
    return _SURFACE


def surface_active() -> bool:
    return _SURFACE is not None


def strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s or "")


def dw(s: str) -> int:
    return len(strip_ansi(s))


def display_units(text: str) -> list[str]:
    return list(text or "")


def pace_budget(pending_units: int, elapsed_ms: float = 33.0) -> int:
    return max(1, pending_units)


def truncate(s: str, width: int) -> str:
    text = s or ""
    return text if width <= 0 or len(text) <= width else text[: max(1, width - 1)] + "…"


def term_width(default: int = 100) -> int:
    try:
        return max(40, shutil.get_terminal_size((default, 24)).columns)
    except OSError:
        return default


def glyph(name: str, default: str = "·") -> str:
    return {"bullet": "·", "ok": "✓", "err": "✘", "warn": "⚠", "arrow": "→"}.get(name, default)


def color(name: str) -> str:
    return ""


def resolve_color(value: str) -> str:
    return value or ""


def file_url(path: Path | str) -> str:
    return "file:///" + quote(str(Path(path).resolve()).replace("\\", "/"), safe="/:")


def source_file_url(path: Path | str, line: int = 1) -> str:
    return f"{file_url(path)}#L{max(1, int(line))}"


def hyperlink(label: str, target: str) -> str:
    return label


def kv(key: str, value: str, key_width: int = 10) -> str:
    return f"{key:<{key_width}} {value}"


def panel(title: str, rows: list[str], color: str = "", width: int | None = None, title_color: str = "") -> str:
    body = "\n".join(f"  {r}" for r in rows)
    return f"=== {title} ===\n{body}" if title else body


def pacing_active() -> bool:
    return False


def effects_active() -> bool:
    return False


def pump_effects(now: float | None = None) -> bool:
    return False


def render_active_viewport(viewport=None) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "render"):
        _SURFACE.render()


def add_surface_line(text: str, color: str = "") -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "append_line"):
        _SURFACE.append_line(text, color)


def render_surface_input(prefix: str = "❯ ", segments=(), ghost: str = "", candidates=(),
                         active: int = 0, notice: str = "", cursor=None) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "set_input"):
        _SURFACE.set_input(segments, prefix=prefix, ghost=ghost, candidates=candidates,
                           active=active, notice=notice, cursor=cursor)


def mark_surface_turn(run_id: str) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "mark_turn"):
        _SURFACE.mark_turn(run_id)


def rewind_surface(run_id: str) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "rewind"):
        _SURFACE.rewind(run_id)


def set_surface_stage(index: int) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "set_stage"):
        _SURFACE.set_stage(index)


def set_surface_status(left: str, right: str = "") -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "set_status"):
        _SURFACE.set_status(left, right)


def handle_input(event, stream=None) -> bool:
    return False


def write_pieces(pieces: list[PacedPiece]) -> bool:
    if _SURFACE is None or not hasattr(_SURFACE, "append_piece"):
        return False
    for p in pieces:
        _SURFACE.append_piece(p.run_id, p.text, p.color, final=p.final)
    return True


def write_event(event: OutputEvent, stream=None, *, render: bool = True) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "append"):
        _SURFACE.append(event)
        if render and hasattr(_SURFACE, "render"):
            _SURFACE.render()
        return
    out = stream or sys.stdout
    text = getattr(event, "text", "") or ""
    if text:
        try:
            out.write(text + "\n")
            out.flush()
        except OSError:
            pass


def write_line(text: str = "", color: str = "", stream=None) -> None:
    if _SURFACE is not None and hasattr(_SURFACE, "append_line"):
        _SURFACE.append_line(text, color)
        return
    out = stream or sys.stdout
    try:
        out.write(f"{text}\n")
        out.flush()
    except OSError:
        pass


def write_final_line(text: str, color: str = "", stream=None) -> None:
    write_line(text, color, stream)


def write_completion_line(text: str, ok: bool = True, stream=None) -> None:
    write_line(text, "", stream)


def show_hint(text: str, color: str = "", stream=None) -> None:
    write_line(text, color, stream)


def write_handoff_line(text: str, stream=None) -> None:
    write_line(text, "", stream)


def draw_status(label: str, secs: float, tick: int, stream=None, *, engine: str = "") -> None:
    pass


def clear_status(stream=None) -> None:
    pass


def cleanup_output(stream=None) -> None:
    pass


def osc52_copy(text: str, stream=None) -> bool:
    return False


def set_title(title: str, stream=None) -> None:
    pass


def notify(title: str, body: str = "", stream=None) -> None:
    pass
