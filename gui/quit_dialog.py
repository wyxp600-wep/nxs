# -*- coding: utf-8 -*-
"""后台任务退出确认：Enter 中断退出，Esc 继续后台。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from gui import theme
from gui.workspace import styles
from gui.fonts import display_font, mono_font, ui_font
from gui.tokens import TYPE
from gui.widgets import Hairline


class QuitDialog(QDialog):
    def __init__(self, parent, active: list[dict]):
        super().__init__(parent)
        self.setWindowTitle("彻底退出")
        self.setModal(True)
        self.setFixedWidth(520)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 20)
        layout.setSpacing(10)

        title = QLabel("彻底退出 nxs")
        title.setFont(display_font(24))
        layout.addWidget(title)
        hint = QLabel("以下项目仍在运行。确认后将中断任务、保留可恢复检查点，并退出进程。")
        hint.setWordWrap(True)
        hint.setFont(ui_font(TYPE.body))
        layout.addWidget(hint)
        layout.addWidget(Hairline())

        for item in active[:8]:
            name = str(item.get("name") or "未命名项目")
            state = str(item.get("state") or "running")
            run_id = str(item.get("run_id") or "")
            row = QLabel(f"{name}  ·  {state}  ·  {run_id}")
            row.setTextFormat(Qt.TextFormat.PlainText)
            row.setFont(mono_font(TYPE.mono_small))
            row.setWordWrap(True)
            layout.addWidget(row)

        note = QLabel("Enter 中断退出   ·   Esc 继续后台")
        note.setFont(mono_font(TYPE.micro))
        note.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel = QPushButton("继续后台")
        self.cancel.setAutoDefault(False)
        self.confirm = QPushButton("中断并退出")
        self.confirm.setAutoDefault(False)
        self.confirm.setProperty("variant", "inverse")
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)
        self.cancel.clicked.connect(self.reject)
        self.confirm.clicked.connect(self.accept)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.apply_theme()

    def apply_theme(self) -> None:
        dark = theme.is_dark()
        surface = "#1c2030" if dark else "#ffffff"
        self.setStyleSheet(styles(dark) + f"""
            QDialog {{background:{surface}; border:1px solid #7984af;}}
            QPushButton[variant="inverse"] {{background:#b93550;border-color:#b93550;}}
            QPushButton[variant="inverse"]:hover {{background:#982a41;}}
        """)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)
