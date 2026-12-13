# -*- coding: utf-8 -*-
"""Task DAG 布局模型：Web 端负责渲染，Qt 侧只保留拓扑坐标与卡片索引。"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, pyqtSignal
from PyQt6.QtWidgets import QWidget

from nexus_core import dag_engine


class DagBoardView(QWidget):
    picked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cards: dict[str, dag_engine.TaskCard] = {}
        self._rects: dict[str, QRectF] = {}

    def set_cards(self, cards: list[dag_engine.TaskCard]) -> None:
        self.cards = {card.id: card for card in cards}
        self._layout()

    def card(self, card_id: str):
        return self.cards.get(card_id)

    def _layout(self) -> None:
        self._rects = {}
        if not self.cards:
            return
        try:
            order = dag_engine.topological_order(list(self.cards.values()))
        except dag_engine.DagError:
            order = list(self.cards.values())
        depth: dict[str, int] = {card.id: 0 for card in order}
        for card in order:
            if card.depends_on:
                depth[card.id] = max(depth.get(dep, 0) for dep in card.depends_on) + 1
        levels: dict[int, list[str]] = {}
        for card_id, level in depth.items():
            levels.setdefault(level, []).append(card_id)
        for level, ids in sorted(levels.items()):
            for row, card_id in enumerate(sorted(ids)):
                self._rects[card_id] = QRectF(28 + level * 262.0, 28 + row * 88.0, 190.0, 66.0)

    def apply_theme(self) -> None:
        pass
