# -*- coding: utf-8 -*-
"""演示数据：不调用任何模型，用真实形状的数据走一遍界面。"""

from __future__ import annotations

from PyQt6.QtCore import QTimer

from gui import theme
from gui.widgets import StageView, Tick

REQUIREMENT = "给订单模块加导出 Excel"

BRIEF = [
    "01 BRIEF · 需求复述",
    "在订单列表增加「导出 Excel」，覆盖当前筛选结果，保留列顺序。",
    "",
    "歧义：",
    "  · 导出范围取筛选结果还是全量 —— 假设取筛选结果。",
    "  · 是否需要权限校验 —— 沿用订单查询权限。",
    "",
    "技术路线：订单查询 → openpyxl 写入 → 浏览器下载。",
]

PLAN = [
    "02 PLAN · 文件级改动",
    "orders/service.py    + export_orders(queryset) -> bytes",
    "orders/views.py      + ExportOrdersView (GET, 302 下载)",
    "orders/urls.py       + path('orders/export/', ...)",
    "tests/test_export.py + 4 个用例（列顺序、空结果、权限、文件名）",
    "",
    "验收命令：pytest -q",
]

EXEC = [
    "03 EXEC · 执行与自检",
    "$ pytest -q",
    "....                                                     [100%]",
    "4 passed in 1.83s",
    "",
    "自检：空结果返回表头；文件名带时间戳；权限沿用查询权限。",
]

LOG = [
    "10:42:07  · 取得工作区锁",
    "10:42:07  · 创建检查点 CODE-01",
    "10:42:09  · 军师 agy 只读启动",
    "10:42:31  · 01-brief.md 42 行",
    "10:42:31  · 主指挥 claude 只读启动",
    "10:43:12  · 02-plan.md 18 行",
    "10:43:12  · 执行者 codex 可写启动",
    "10:43:40  · 修改 4 个文件",
    "10:44:02  · 调度器独立复跑 pytest -q",
    "10:44:12  · rc=0 · 4 passed",
]


def _view(index: int, status: str, elapsed: float, chars: int,
          baton: bool = False, stamp: str = "") -> StageView:
    stage = (
        ("strategist", 1, "军师", "STRATEGIST"),
        ("commander", 2, "主指挥", "COMMANDER"),
        ("worker", 3, "执行者", "EXECUTOR"),
    )[index]
    return StageView(key=stage[0], index=stage[1], name=stage[2], sub=stage[3],
                     engine=("agy", "claude", "codex")[index],
                     status=status, elapsed=elapsed, chars=chars,
                     baton=baton, stamp=stamp)


def start(window) -> None:
    """依次喂入三棒内容，让设计稿活起来。"""
    cards = window.lanes.cards
    timeline = window.timeline

    ticks = [
        Tick(1, "CODE-01", 0, 0.18, "CODE"),
        Tick(2, "BRIEF", 0, 0.42, "BRIEF"),
        Tick(3, "PLAN", 0, 0.30, "PLAN"),
        Tick(4, "CODE-02", 0, 0.74, "CODE"),
        Tick(5, "ACCEPT", 0, 0.55, "ACCEPT"),
    ]
    timeline.set_data(ticks, 0.85)
    timeline.playhead = 4
    window.title.capsule.run.setText("DEMO-20261208")
    window.title.capsule.live.setText("[LIVE]")
    window.status_left.setText("演示数据 · nxs --gui --demo")

    window.lanes.ensure(_view(0, "running", 0, 0, baton=True))
    window.lanes.ensure(_view(1, "idle", 0, 0))
    window.lanes.ensure(_view(2, "idle", 0, 0))

    state = {"step": 0}

    def feed(card_key: str, lines: list[str], delay: int = 55) -> None:
        card = cards[card_key]

        def push(i: int = 0) -> None:
            if i >= len(lines):
                return
            card.stream.append_text(lines[i])
            card.set_progress((i + 1) / max(1, len(lines)))
            QTimer.singleShot(delay, lambda: push(i + 1))

        push()

    def step1() -> None:
        feed("strategist", BRIEF)
        QTimer.singleShot(900, step2)

    def step2() -> None:
        cards["strategist"].set_view(_view(
            0, "done", 22.4, 412, stamp="[ VERIFIED · 22.4s · 412 字 ]"))
        cards["commander"].set_view(_view(1, "running", 0, 0, baton=True))
        feed("commander", PLAN)
        QTimer.singleShot(900, step3)

    def step3() -> None:
        cards["commander"].set_view(_view(
            1, "done", 41.0, 318, stamp="[ VERIFIED · 41.0s · 318 字 ]"))
        cards["worker"].set_view(_view(2, "running", 0, 0, baton=True))
        feed("worker", EXEC)
        QTimer.singleShot(1400, step4)

    def step4() -> None:
        cards["worker"].set_view(_view(
            2, "done", 88.6, 1264, stamp="[ VERIFIED · 88.6s · 1264 字 ]"))
        window.title.capsule.live.setText("[DONE]")
        window.status_left.setText("验收通过 · 4 passed · 总耗时 152.0s")
        window.show_gate({
            "badge": "GATE // 01",
            "command": "$ pytest -q   ·   独立验收复跑，SHA-256 已绑定",
            "high_risk": False,
            "confirm": "1",
        })

    QTimer.singleShot(200, step1)
