# -*- coding: utf-8 -*-
"""设计系统 Token：纯黑白灰、瑞士建筑网格、机械擒纵动效。

所有颜色都来自这里，组件不得硬编码色值。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str            # 纸面 / 曜石底
    surface: str       # 次级面板
    surface_alt: str   # 抽屉、浮层
    ink: str           # 主文字
    ink_soft: str      # 次级文字
    graphite: str      # 辅助信息
    hairline: str      # 1px 极细分割线
    hairline_strong: str
    hatch: str         # 军师底纹
    inverse_bg: str    # 反白控件（按钮、胶囊）
    inverse_ink: str
    commander_bg: str  # 主指挥墨块
    commander_ink: str
    commander_rim: str
    shadow: str


LIGHT = Palette(
    name="gallery",
    bg="#F6F6F4",
    surface="#EFEFEC",
    surface_alt="#EAEAE6",
    ink="#141413",
    ink_soft="#2A2A28",
    graphite="#7A7A76",
    hairline="#D6D6D1",
    hairline_strong="#B9B9B3",
    hatch="#E2E2DD",
    inverse_bg="#141413",
    inverse_ink="#F6F6F4",
    commander_bg="#141413",
    commander_ink="#F6F6F4",
    commander_rim="#141413",
    shadow="rgba(20,20,19,0.10)",
)

DARK = Palette(
    name="obsidian",
    bg="#0E0E0D",
    surface="#161615",
    surface_alt="#1D1D1B",
    ink="#F2F2EF",
    ink_soft="#D8D8D3",
    graphite="#9A9A94",
    hairline="#33332F",
    hairline_strong="#4A4A46",
    hatch="#232321",
    inverse_bg="#EDEDE9",
    inverse_ink="#0E0E0D",
    commander_bg="#050504",
    commander_ink="#F2F2EF",
    commander_rim="#F2F2EF",
    shadow="rgba(0,0,0,0.55)",
)


@dataclass(frozen=True)
class TypeScale:
    display: int = 46      # 01 / 02 / 03 超大序号
    title: int = 26
    heading: int = 17
    body: int = 13
    small: int = 11
    micro: int = 10
    mono: int = 12
    mono_small: int = 10


TYPE = TypeScale()


@dataclass(frozen=True)
class Motion:
    fast: int = 150
    base: int = 180
    slow: int = 200
    # 1px 级精密顿挫：高刚度、无过冲
    ease: str = "outquint"


MOTION = Motion()

GRID = 8
HAIRLINE = 1
RADIUS = 0

# Liquid Glass 控制层：同心圆角 = 外圆角 - 内边距
RADIUS_DOCK = 22
RADIUS_INNER = 14
RADIUS_BUTTON = 12
RADIUS_PILL = 999
GLASS_ALPHA = 0.84
GLASS_SHADOW = 0.18

STAGES = (
    {"key": "strategist", "index": 1, "name": "军师", "sub": "STRATEGIST", "engine": "agy"},
    {"key": "commander", "index": 2, "name": "主指挥", "sub": "COMMANDER", "engine": "claude"},
    {"key": "worker", "index": 3, "name": "执行者", "sub": "EXECUTOR", "engine": "codex"},
)


def muted_mix(hex_color: str, alpha: float, base: str) -> str:
    """把 hex 颜色按 alpha 混到 base 上，返回 #rrggbb。"""
    def rgb(value: str) -> tuple[int, int, int]:
        value = value.lstrip("#")
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)

    r1, g1, b1 = rgb(hex_color)
    r2, g2, b2 = rgb(base)
    return "#{:02x}{:02x}{:02x}".format(
        round(r1 * alpha + r2 * (1 - alpha)),
        round(g1 * alpha + g2 * (1 - alpha)),
        round(b1 * alpha + b2 * (1 - alpha)),
    )


def stylesheet(p: Palette, families: dict[str, str]) -> str:
    """全局 QSS。只允许这里出现色值。"""
    return f"""
    * {{
        outline: none;
    }}
    QWidget {{
        background: {p.bg};
        color: {p.ink};
        font-family: "{families['ui']}";
        font-size: {TYPE.body}px;
    }}
    QLabel {{ background: transparent; }}
    QLabel[role="title"] {{
        font-family: "{families['serif']}";
        font-size: {TYPE.title}px;
        color: {p.ink};
    }}
    QLabel[role="wordmark"] {{
        font-family: "{families['serif']}";
        font-style: italic;
        font-size: 22px;
        color: {p.ink};
    }}
    QLabel[role="mono"] {{
        font-size: {TYPE.mono}px;
        color: {p.graphite};
    }}
    QLabel[role="micro"] {{
        font-size: {TYPE.micro}px;
        letter-spacing: 1px;
        color: {p.graphite};
    }}
    QLabel[role="section"] {{
        font-size: {TYPE.micro}px;
        letter-spacing: 2px;
        color: {p.graphite};
    }}
    QLabel[role="ink"] {{ color: {p.ink}; }}
    QLabel[role="muted"] {{ color: {p.graphite}; }}
    QLabel[role="inverse"] {{ color: {p.inverse_ink}; background: transparent; }}
    QFrame[role="hairline"] {{ background: {p.hairline}; max-height: 1px; min-height: 1px; }}
    QFrame[role="hairline-v"] {{ background: {p.hairline}; max-width: 1px; min-width: 1px; }}
    QFrame[role="panel"] {{ background: {p.surface}; }}
    QFrame[role="drawer"] {{ background: {p.surface_alt}; }}
    QPushButton {{
        background: transparent;
        color: {p.ink};
        border: {HAIRLINE}px solid {p.hairline_strong};
        border-radius: {RADIUS_BUTTON}px;
        padding: 6px 12px;
        font-family: "{families['ui']}";
        font-size: {TYPE.small}px;
        letter-spacing: 1px;
    }}
    QPushButton:hover {{ border-color: {p.ink}; }}
    QPushButton:pressed {{ background: {p.ink}; color: {p.bg}; }}
    QPushButton[variant="inverse"] {{
        background: {p.inverse_bg};
        color: {p.inverse_ink};
        border: {HAIRLINE}px solid {p.inverse_bg};
    }}
    QPushButton[variant="inverse"]:hover {{ background: {p.ink_soft}; }}
    QPushButton[variant="ghost"] {{ border-color: transparent; color: {p.graphite}; }}
    QPushButton[variant="ghost"]:hover {{ color: {p.ink}; border-color: {p.hairline}; }}
    QPushButton[variant="danger"] {{ border-color: {p.ink}; color: {p.ink}; }}
    QLineEdit, QPlainTextEdit {{
        background: transparent;
        color: {p.ink};
        border: none;
        selection-background-color: {p.ink};
        selection-color: {p.bg};
    }}
    QPlainTextEdit[role="stream"] {{
        font-size: {TYPE.mono_small}px;
        color: {p.ink_soft};
    }}
    QPlainTextEdit[role="code"] {{
        font-size: {TYPE.mono_small + 1}px;
        color: {p.ink_soft};
        background: {p.surface};
    }}
    QScrollBar:vertical {{
        background: transparent; width: 6px; margin: 0;
    }}
    QScrollBar::handle:vertical {{
        background: {p.hairline_strong}; min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 6px; }}
    QScrollBar::handle:horizontal {{ background: {p.hairline_strong}; min-width: 24px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QTabWidget::pane {{ border: none; background: transparent; }}
    QTabBar::tab {{
        background: transparent;
        color: {p.graphite};
        border: none;
        padding: 6px 10px;
        font-family: "{families['ui']}";
        font-size: {TYPE.small}px;
        letter-spacing: 1px;
    }}
    QTabBar::tab:selected {{ color: {p.ink}; border-bottom: {HAIRLINE}px solid {p.ink}; }}
    QListWidget, QTreeView {{
        background: transparent;
        border: none;
        font-size: {TYPE.mono_small}px;
        color: {p.ink_soft};
    }}
    QListWidget::item {{ padding: 6px 4px; border-bottom: {HAIRLINE}px solid {p.hairline}; }}
    QListWidget::item:selected {{ background: {p.ink}; color: {p.bg}; }}
    QTreeView::item:selected {{ background: {p.ink}; color: {p.bg}; }}
    QToolTip {{
        background: {p.inverse_bg}; color: {p.inverse_ink};
        border: none; padding: 6px 8px;
        font-size: {TYPE.small}px;
    }}
    """
