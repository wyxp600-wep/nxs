# -*- coding: utf-8 -*-
"""极简黑白托盘：只显示状态点，不发任何 Toast。"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from gui import theme


def _icon(state: str) -> QIcon:
    p = theme.current()
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(6, 6, 20, 20)
    ink = QColor(p.ink)
    graphite = QColor(p.graphite)
    if state == "running":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        painter.drawEllipse(rect)
    elif state == "gate":
        painter.setPen(QPen(ink, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        painter.drawEllipse(QRectF(13, 13, 6, 6))
    else:
        painter.setPen(QPen(graphite, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect)
    painter.end()
    return QIcon(pixmap)


class NxsTray(QSystemTrayIcon):
    opened = pyqtSignal()
    pause_toggled = pyqtSignal(bool)
    quit_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(_icon("idle"), parent)
        self._state = "idle"
        self.setToolTip("nxs · 空闲")
        menu = QMenu()
        self.action_open = QAction("打开工作台", menu)
        self.action_pause = QAction("暂停队列", menu)
        self.action_pause.setCheckable(True)
        self.action_quit = QAction("彻底退出", menu)
        menu.addAction(self.action_open)
        menu.addAction(self.action_pause)
        menu.addSeparator()
        menu.addAction(self.action_quit)
        self.setContextMenu(menu)
        self._menu = menu
        self.action_open.triggered.connect(self.opened.emit)
        self.action_pause.toggled.connect(self.pause_toggled.emit)
        self.action_quit.triggered.connect(self.quit_requested.emit)
        self.activated.connect(self._activated)

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.opened.emit()

    def set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        self.setIcon(_icon(state))
        label = {"idle": "空闲", "running": "运行中", "gate": "待签署"}.get(state, state)
        self.setToolTip(f"nxs · {label}")

    def set_paused(self, paused: bool) -> None:
        self.action_pause.blockSignals(True)
        self.action_pause.setChecked(paused)
        self.action_pause.blockSignals(False)
