# -*- coding: utf-8 -*-
"""Phase 3 的黑白灰小弹层：项目总览、Detox、Features、文本输入。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QPushButton,
                             QVBoxLayout)
from gui.workspace import WorkspacePage

from gui import theme
from gui.fonts import display_font, mono_font, ui_font
from gui.tokens import TYPE
from gui.widgets import Hairline


def _style(dialog: WorkspacePage) -> None:
    p = theme.current()
    dialog.setStyleSheet(
        f"WorkspacePage {{ background: {p.bg}; border: 1px solid {p.ink}; }}"
        f"QLabel {{ color: {p.ink}; background: transparent; }}"
        f"QLineEdit {{ background: transparent; color: {p.ink};"
        f" border: none; border-bottom: 1px solid {p.ink}; padding: 6px 2px; }}"
        f"QListWidget {{ background: transparent; color: {p.ink_soft};"
        f" border: none; }}"
        f"QListWidget::item {{ padding: 7px 6px;"
        f" border-bottom: 1px solid {p.hairline}; }}"
        f"QListWidget::item:selected {{ background: {p.ink}; color: {p.bg}; }}"
        f"QPushButton {{ border: 1px solid {p.ink}; border-radius: 12px;"
        f" padding: 6px 12px; color: {p.ink}; background: transparent; }}"
        f"QPushButton[variant='inverse'] {{ background: {p.ink}; color: {p.bg}; }}")


def _title(text: str) -> QLabel:
    label = QLabel(text)
    label.setFont(display_font(22))
    return label


class TextPromptDialog(WorkspacePage):
    def __init__(self, parent, title: str, placeholder: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(_title(title))
        self.edit = QLineEdit()
        self.edit.setFont(ui_font(TYPE.body + 1))
        self.edit.setPlaceholderText(placeholder)
        self.edit.returnPressed.connect(self.accept)
        layout.addWidget(self.edit)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        ok = QPushButton("确认")
        ok.setProperty("variant", "inverse")
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        layout.addLayout(row)
        _style(self)

    def text(self) -> str:
        return self.edit.text().strip()


class ProjectOverviewDialog(WorkspacePage):
    def __init__(self, parent, projects: list[dict[str, Any]]):
        super().__init__(parent)
        self.setWindowTitle("项目总览")
        self.resize(780, 540)
        self.selected_root = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(8)
        layout.addWidget(_title("已接入项目"))
        layout.addWidget(Hairline())
        self.list = QListWidget()
        self.list.setFont(mono_font(TYPE.mono_small))
        for row in projects:
            item = QListWidgetItem(f"{row.get('name', '')}    {row.get('root_path', '')}")
            item.setData(Qt.ItemDataRole.UserRole, row.get("root_path", ""))
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda _: self._accept_selected())
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("关闭")
        choose = QPushButton("切换查看")
        choose.setProperty("variant", "inverse")
        cancel.clicked.connect(self.reject)
        choose.clicked.connect(self._accept_selected)
        row.addWidget(cancel)
        row.addWidget(choose)
        layout.addLayout(row)
        _style(self)

    def _accept_selected(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        self.selected_root = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self.accept()


class DetoxDialog(WorkspacePage):
    def __init__(self, parent, items: list[Any]):
        super().__init__(parent)
        self.setWindowTitle("归档过期产物")
        self.resize(760, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(8)
        layout.addWidget(_title("过期产物"))
        total = sum(int(item.bytes) for item in items)
        note = QLabel(f"{len(items)} 项 · {total / 1024 / 1024:.1f} MB · 归档到 .nexus/trash，可恢复")
        note.setFont(mono_font(TYPE.micro))
        layout.addWidget(note)
        layout.addWidget(Hairline())
        self.list = QListWidget()
        self.list.setFont(mono_font(TYPE.mono_small))
        for item in items:
            self.list.addItem(f"{item.kind:<7} {item.bytes / 1024:>8.1f} KB  {item.path}")
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        purge = QPushButton("归档")
        purge.setProperty("variant", "inverse")
        cancel.clicked.connect(self.reject)
        purge.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(purge)
        layout.addLayout(row)
        _style(self)


class FeaturesDialog(WorkspacePage):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("实验功能开关")
        self.resize(660, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(8)
        layout.addWidget(_title("实验功能"))
        layout.addWidget(Hairline())
        self.list = QListWidget()
        self.list.setFont(mono_font(TYPE.mono_small))
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        toggle = QPushButton("启用 / 停用")
        remove = QPushButton("删除")
        close = QPushButton("关闭")
        toggle.clicked.connect(self._toggle)
        remove.clicked.connect(self._remove)
        close.clicked.connect(self.reject)
        row.addWidget(toggle)
        row.addWidget(remove)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
        _style(self)
        self._refresh()

    def _refresh(self) -> None:
        self.list.clear()
        for feature_id, payload in sorted(self.store.listing().items()):
            enabled = bool(payload.get("enabled", True))
            self.list.addItem(f"{feature_id:<20} {'ON ' if enabled else 'OFF'}  "
                              f"{payload}")

    def _selected(self) -> str:
        item = self.list.currentItem()
        if item is None:
            return ""
        return item.text().split()[0]

    def _toggle(self) -> None:
        feature_id = self._selected()
        if not feature_id:
            return
        current = self.store.get(feature_id) or {}
        if current.get("enabled", True):
            self.store.disable(feature_id)
        else:
            self.store.enable(feature_id)
        self._refresh()

    def _remove(self) -> None:
        feature_id = self._selected()
        if feature_id:
            self.store.expire(feature_id)
            self._refresh()
