#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nxs 流式交互层共用的不可变事件类型。只依赖标准库。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    kind: str
    text: str
    payload: object | None = None
    label: str = ""


def paste_summary(segment: Segment, number: int | None = None) -> str:
    if segment.kind != "text" or segment.payload != "paste":
        return ""
    lines = max(1, len(segment.text.splitlines()))
    if lines <= 3 and len(segment.text) <= 300:
        return ""
    name = f" #{number}" if number is not None else ""
    return f"[粘贴{name} · {lines} 行 · {len(segment.text)} 字符]"


@dataclass(frozen=True)
class OutputEvent:
    kind: str
    text: str = ""
    color: str = ""
    block_id: str | None = None
    raw_lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class InputEvent:
    kind: str
    key: str = ""
    segments: tuple[Segment, ...] = ()


@dataclass(frozen=True)
class CommandEvent:
    kind: str
    value: str = ""
