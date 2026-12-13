# -*- coding: utf-8 -*-
"""运行期主题状态。组件统一从 current() 取色，切换主题后全局重绘。"""

from __future__ import annotations

from gui import fonts
from gui.tokens import DARK, LIGHT, MOTION, Palette

_state = {"palette": LIGHT, "families": None}


def families() -> dict[str, str]:
    if _state["families"] is None:
        _state["families"] = fonts.families()
    return _state["families"]


def current() -> Palette:
    return _state["palette"]


def is_dark() -> bool:
    return _state["palette"] is DARK


def toggle() -> Palette:
    _state["palette"] = DARK if not is_dark() else LIGHT
    return _state["palette"]


def set_dark(dark: bool) -> Palette:
    _state["palette"] = DARK if dark else LIGHT
    return _state["palette"]


__all__ = ["current", "families", "is_dark", "toggle", "set_dark", "MOTION"]
