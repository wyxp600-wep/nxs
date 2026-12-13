# -*- coding: utf-8 -*-
"""Ctrl+K 命令面板（轻量数据模型与原生兜底弹窗）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from gui import theme
from gui.fonts import mono_font, ui_font
from gui.tokens import TYPE


@dataclass
class Command:
    title: str
    hint: str
    callback: Callable[[], None]


class CommandPalette(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVisible(False)
        self._commands: list[Command] = []
        self._filtered: list[Command] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.panel = QFrame(self)
        self.panel.setFixedSize(620, 420)
        row.addWidget(self.panel)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)
        inner = QVBoxLayout(self.panel)
        inner.setContentsMargins(16, 12, 16, 12)
        self.edit = QLineEdit()
        self.edit.setFont(ui_font(TYPE.body + 1))
        self.edit.textChanged.connect(self._refresh)
        self.edit.returnPressed.connect(self._execute_current)
        self.edit.installEventFilter(self)
        inner.addWidget(self.edit)
        self.list = QListWidget()
        self.list.setFont(mono_font(TYPE.mono_small))
        self.list.itemActivated.connect(lambda _: self._execute_current())
        inner.addWidget(self.list, 1)

    def open(self, commands: list[Command], placeholder: str = "输入命令或项目名…") -> None:
        self._commands = list(commands)
        self.edit.setPlaceholderText(placeholder)
        self.edit.clear()
        self._refresh()
        self.setVisible(True)
        self.raise_()
        self.edit.setFocus()

    def close(self) -> None:
        self.setVisible(False)

    def mousePressEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.close()
            return
        super().mousePressEvent(event)

    def _refresh(self) -> None:
        q = self.edit.text().strip().lower()
        self._filtered = [c for c in self._commands if not q or q in f"{c.title} {c.hint}".lower()]
        self.list.clear()
        for i, cmd in enumerate(self._filtered):
            item = QListWidgetItem(f"{cmd.title}    {cmd.hint}")
            item.setData(Qt.ItemDataRole.UserRole, i)
            self.list.addItem(item)
        if self._filtered:
            self.list.setCurrentRow(0)

    def _execute_current(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self._filtered):
            cmd = self._filtered[row]
            self.close()
            cmd.callback()

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            k = event.key()
            if k == Qt.Key.Key_Escape:
                self.close()
                return True
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                delta = 1 if k == Qt.Key.Key_Down else -1
                self.list.setCurrentRow(max(0, min(self.list.count() - 1, self.list.currentRow() + delta)))
                return True
        return super().eventFilter(obj, event)

    def apply_theme(self) -> None:
        p = theme.current()
        self.panel.setStyleSheet(
            f"QFrame{{background:{p.inverse_bg};border:1px solid {p.ink};border-radius:14px;}}"
            f"QLineEdit,QListWidget{{background:transparent;color:{p.inverse_ink};border:none;}}")
