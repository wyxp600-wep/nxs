# -*- coding: utf-8 -*-
"""轻量化 Qt 壳与状态容器：Web 画布为主 UI，原生控件只保留契约与无开销数据状态。"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QEvent, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QTextOption
from PyQt6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                             QPlainTextEdit, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

from gui import theme
from gui.fonts import display_font, mono_font, ui_font
from gui.tokens import (GLASS_ALPHA, HAIRLINE, RADIUS_BUTTON, RADIUS_DOCK,
                        RADIUS_PILL, TYPE)
from nexus_core.dag_workflows import MODES

_GLYPHS = {
    "files": "▤", "diff": "◫", "theme": "◐", "export": "↗", "settings": "⚙",
    "min": "−", "max": "□", "close": "×",
}


def _qcolor(value: str, alpha: float = 1.0) -> QColor:
    color = QColor(value)
    if alpha < 1.0:
        color.setAlphaF(alpha)
    return color


class Hairline(QFrame):
    def __init__(self, vertical: bool = False, parent=None):
        super().__init__(parent)
        self.color_override = None
        self.setProperty("role", "hairline-v" if vertical else "hairline")
        if vertical:
            self.setFixedWidth(HAIRLINE)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        else:
            self.setFixedHeight(HAIRLINE)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class GlassPanel(QWidget):
    def __init__(self, radius: int = RADIUS_DOCK, tint: float = GLASS_ALPHA,
                 shadow: bool = True, parent=None):
        super().__init__(parent)
        self.radius = radius
        self.tint = tint

    def refresh_shadow(self) -> None:
        pass


class GlyphButton(QPushButton):
    def __init__(self, kind: str, tooltip: str = "", parent=None):
        super().__init__(_GLYPHS.get(kind, "•"), parent)
        self.kind = kind
        self.setToolTip(tooltip)
        self.setFixedSize(30, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)


class StatusCapsule(GlassPanel):
    def __init__(self, parent=None):
        super().__init__(radius=RADIUS_PILL, shadow=False, parent=parent)
        self.setFixedHeight(30)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)
        self.run = QLabel("—")
        self.live = QLabel("")
        self.busy = QLabel("BUSY")
        self.busy.setVisible(False)
        self.status_left = QLabel("")
        self.status_right = QLabel("")
        for widget in (self.run, self.live, self.busy, self.status_left, self.status_right):
            widget.setFont(mono_font(TYPE.micro))
            layout.addWidget(widget, 1 if widget is self.status_left else 0)

    def apply_theme(self) -> None:
        p = theme.current()
        self.busy.setStyleSheet(f"color:{p.inverse_ink};background:{p.inverse_bg};padding:0 6px;")


class GridCanvas(QWidget):
    pass


@dataclass
class StageView:
    key: str
    index: int
    name: str
    sub: str
    engine: str
    status: str = "idle"
    elapsed: float = 0.0
    chars: int = 0
    attempt: int = 0
    error: str = ""
    baton: bool = False
    stamp: str = ""


class StreamView(QPlainTextEdit):
    new_content = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setProperty("role", "stream")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMaximumBlockCount(4000)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setFont(mono_font(TYPE.mono_small))
        self._lines: list[str] = []
        self._follow = True
        self._pending = 0
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def _on_scroll(self, value: int) -> None:
        bar = self.verticalScrollBar()
        at_bottom = bar.maximum() == 0 or value >= bar.maximum() - 4
        if at_bottom and not self._follow:
            self._follow, self._pending = True, 0
            self.new_content.emit(0)
        elif not at_bottom and self._follow:
            self._follow = False

    def append_text(self, text: str) -> None:
        if not text:
            return
        self._lines.append(text)
        if len(self._lines) > 4000:
            del self._lines[:1000]
        self.appendPlainText(text)
        if self._follow:
            self.scroll_to_bottom()
        else:
            self._pending += 1
            self.new_content.emit(self._pending)

    def scroll_to_bottom(self) -> None:
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        self._follow, self._pending = True, 0
        self.new_content.emit(0)

    def set_text(self, text: str) -> None:
        self._lines = text.splitlines()
        self.setPlainText(text)
        self.scroll_to_bottom()

    def clear_stream(self) -> None:
        self._lines.clear()
        self.clear()
        self._follow, self._pending = True, 0
        self.new_content.emit(0)

    def apply_theme(self, inverse: bool = False) -> None:
        p = theme.current()
        color = p.commander_ink if inverse else p.ink_soft
        self.setStyleSheet(f"QPlainTextEdit{{background:transparent;color:{color};border:none;}}")


class TailView(QPlainTextEdit):
    def __init__(self, lines: int = 10, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMaximumBlockCount(lines)
        self.setFont(mono_font(TYPE.mono_small))

    def set_lines(self, rows: list[str]) -> None:
        text = "\n".join(rows)
        if text != self.toPlainText():
            self.setPlainText(text)

    def clear_tail(self) -> None:
        self.clear()

    def apply_theme(self, inverse: bool = False) -> None:
        p = theme.current()
        color = p.commander_ink if inverse else p.ink_soft
        self.setStyleSheet(f"QPlainTextEdit{{background:transparent;color:{color};border:none;}}")


class StageCard(QWidget):
    clicked = pyqtSignal(str)

    def __init__(self, view: StageView, parent=None):
        super().__init__(parent)
        self.view = view
        self._progress = 0.0
        self.user_expanded = False
        self._running = False
        self._content_rows: list[str] = []
        self._displayed_rows: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 12, 10)
        root.setSpacing(6)
        head = QHBoxLayout()
        self.name = QLabel(view.name)
        self.name.setFont(display_font(TYPE.heading))
        self.baton = QLabel("")
        self.baton.setFont(mono_font(TYPE.micro))
        head.addWidget(self.name, 1)
        head.addWidget(self.baton, 0)
        root.addLayout(head)

        row = QHBoxLayout()
        self.summary = QLabel("")
        self.summary.setFont(mono_font(TYPE.micro))
        self.new_btn = QPushButton("")
        self.new_btn.setFlat(True)
        self.new_btn.hide()
        self.expand_btn = QPushButton("展开全文")
        self.expand_btn.setFlat(True)
        self.expand_btn.hide()
        row.addWidget(self.summary, 1)
        row.addWidget(self.new_btn, 0)
        row.addWidget(self.expand_btn, 0)
        root.addLayout(row)

        self.tail = TailView(10)
        self.tail.hide()
        root.addWidget(self.tail, 0)
        self.stream = StreamView()
        self.stream.hide()
        root.addWidget(self.stream, 1)

        self.expand_btn.clicked.connect(self.toggle_expanded)
        self.new_btn.clicked.connect(self.stream.scroll_to_bottom)
        self.stream.new_content.connect(self._on_new_content)

    def set_view(self, view: StageView) -> None:
        self.view = view
        self.name.setText(view.name)
        self.baton.setText("BATON" if view.baton else "")
        self._progress = 0.0 if view.status == "idle" else (
            1.0 if view.status in ("done", "failed", "aborted") else self._progress)
        self._running = view.status == "running"
        self._sync_visible()

    def set_progress(self, value: float) -> None:
        self._progress = max(0.0, min(1.0, value))

    def begin_run(self) -> None:
        self._running = True
        self.user_expanded = False
        self._content_rows = []
        self._displayed_rows = []
        self.tail.clear_tail()
        self.stream.clear_stream()
        self.summary.setText("运行中")
        self.expand_btn.setText("展开全文")
        self._sync_visible()

    def feed_rows(self, rows: list[str]) -> None:
        if not rows:
            return
        self._content_rows = list(rows)
        if self.user_expanded:
            self._append_stream(rows)
        else:
            self.tail.set_lines(rows[-10:])
        if self._running:
            self.summary.setText(f"运行中 · {len(rows)} 行")
            self.expand_btn.setText("展开全文")
            self._sync_visible()

    def set_full_text(self, text: str) -> None:
        self._content_rows = text.splitlines()
        self._displayed_rows = []
        if self.user_expanded:
            self.stream.set_text(text)
            self._displayed_rows = list(self._content_rows)

    def finish_stage(self, summary: str) -> None:
        self._running = False
        self.summary.setText(summary)
        if self.user_expanded:
            self.expand_btn.setText("收起")
            if self._content_rows:
                self.stream.set_text("\n".join(self._content_rows))
                self._displayed_rows = list(self._content_rows)
        else:
            self.expand_btn.setText("展开全文")
        self._sync_visible()

    def toggle_expanded(self) -> None:
        self.user_expanded = not self.user_expanded
        if self.user_expanded:
            self.stream.set_text("\n".join(self._content_rows))
            self._displayed_rows = list(self._content_rows)
            self.expand_btn.setText("收起")
        else:
            self.expand_btn.setText("展开全文")
        self._sync_visible()

    def _append_stream(self, rows: list[str]) -> None:
        shown = len(self._displayed_rows)
        if rows[:shown] != self._displayed_rows:
            self.stream.set_text("\n".join(rows))
        else:
            for row in rows[shown:]:
                self.stream.append_text(row)
        self._displayed_rows = list(rows)

    def _on_new_content(self, count: int) -> None:
        self.new_btn.setText(f"↓ {count} 条新内容" if count else "")
        self.new_btn.setVisible(count > 0)

    def _sync_visible(self) -> None:
        self.tail.setVisible(self._running and not self.user_expanded)
        self.stream.setVisible(self.user_expanded)
        self.expand_btn.setVisible(bool(self._content_rows))
        self.summary.setVisible(bool(self.summary.text()))

    def mousePressEvent(self, event):
        self.clicked.emit(self.view.key)
        super().mousePressEvent(event)

    def apply_theme(self) -> None:
        inverse = self.view.key == "commander"
        self.stream.apply_theme(inverse)
        self.tail.apply_theme(inverse)


class LaneBoard(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(16, 12, 16, 200)
        self.layout.setSpacing(10)
        self.cards: dict[str, StageCard] = {}

    def ensure(self, view: StageView) -> StageCard:
        card = self.cards.get(view.key)
        if card is None:
            card = StageCard(view)
            self.cards[view.key] = card
            self.layout.addWidget(card, 1)
        card.set_view(view)
        return card


@dataclass
class Tick:
    index: int
    label: str
    at: float
    density: float = 0.0
    kind: str = "CODE"


class TimelineRuler(GlassPanel):
    scrubbed = pyqtSignal(int)
    branched = pyqtSignal(int)
    human_selected = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(radius=RADIUS_DOCK, shadow=False, parent=parent)
        self.setFixedHeight(72)
        self.ticks: list[Tick] = []
        self.human: list[dict] = []
        self.playhead = -1
        self.progress = 0.0

    def set_data(self, ticks: list[Tick], progress: float = 0.0) -> None:
        self.ticks = ticks
        self.progress = progress
        self.setVisible(bool(ticks or self.human))
        if ticks and self.playhead < 0:
            self.playhead = len(ticks) - 1

    def set_human(self, records: list[dict]) -> None:
        self.human = list(records)
        self.setVisible(bool(self.ticks or self.human))

    def set_playhead(self, index: int) -> None:
        self.playhead = index


class InputBar(QWidget):
    submitted = pyqtSignal(str)
    interrupted = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(50)
        self._board_mode = False
        self._running = False
        self._history: list[str] = []
        self._pos = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 6, 14, 6)
        layout.setSpacing(10)
        self.dag_mode = QComboBox(self)
        for mode, name in MODES.items():
            self.dag_mode.addItem(name, mode)
        self.dag_mode.hide()
        layout.addWidget(self.dag_mode)
        self.edit = QLineEdit()
        self.edit.setFrame(False)
        self.edit.setFont(ui_font(TYPE.body + 1))
        self.edit.setPlaceholderText("写下你的要求，回车发送…")
        self.edit.returnPressed.connect(self._submit)
        self.edit.installEventFilter(self)
        layout.addWidget(self.edit, 1)

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Up and self._history:
                self._pos = max(0, self._pos - 1)
                self.edit.setText(self._history[self._pos])
                return True
            if event.key() == Qt.Key.Key_Down and self._history:
                self._pos = min(len(self._history), self._pos + 1)
                self.edit.setText(self._history[self._pos] if self._pos < len(self._history) else "")
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.edit.clear()
                self.interrupted.emit()
                return True
        return super().eventFilter(obj, event)

    def _submit(self) -> None:
        text = self.edit.text().strip()
        if not text:
            return
        self._history.append(text)
        self._pos = len(self._history)
        self.edit.clear()
        self.submitted.emit(text)

    def set_running(self, running: bool) -> None:
        self._running = running
        self.edit.setPlaceholderText(
            "输入目标，回车自动拆解" if self._board_mode else
            "运行中：回车加入队列 · Esc 中断" if running else "写下你的要求，回车发送…")

    def set_board(self, active: bool) -> None:
        self._board_mode = active
        self.dag_mode.setVisible(active)
        self.set_running(self._running)

    def apply_theme(self) -> None:
        p = theme.current()
        self.edit.setStyleSheet(f"QLineEdit{{background:transparent;color:{p.ink};border:none;}}")


class HoldButton(QPushButton):
    confirmed = pyqtSignal()

    def __init__(self, text: str = "长按确认", hold_ms: int = 800, parent=None):
        super().__init__(text, parent)
        self._done = False
        self._timer = QTimer(self, interval=hold_ms, singleShot=True)
        self._timer.timeout.connect(self._fire)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(34)

    def _fire(self) -> None:
        if not self._done:
            self._done = True
            self.confirmed.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self._done:
            self._timer.start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if not self._done:
            self._timer.stop()
        super().mouseReleaseEvent(event)

    def reset(self) -> None:
        self._done = False
        self._timer.stop()


class GateBar(QWidget):
    answered = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.embedded = False
        self.setVisible(False)
        self._payload: dict = {}
        self._armed = False
        self._guard = QTimer(self, singleShot=True)
        self._guard.timeout.connect(self._arm)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(10)
        self.badge = QLabel("等待审批")
        self.badge.setFont(mono_font(TYPE.micro, 500))
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.badge)
        self.command = QLabel("")
        self.command.setTextFormat(Qt.TextFormat.PlainText)
        self.command.setFont(mono_font(TYPE.mono_small))
        self.command.setWordWrap(True)
        layout.addWidget(self.command, 1)

        self.buttons: dict[str, QPushButton] = {}
        for key, label in (("1", "1 允许"), ("2", "2 信任"), ("3", "3 拒绝")):
            button = QPushButton(label)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, k=key: self._answer(k))
            layout.addWidget(button)
            self.buttons[key] = button
        self.hold = HoldButton("长按 0.8s 允许", 800)
        self.hold.setVisible(False)
        self.hold.confirmed.connect(lambda: self._answer("1"))
        layout.addWidget(self.hold)

    def _arm(self) -> None:
        self._armed = True
        self.buttons["1"].setEnabled(True)

    def _answer(self, key: str) -> None:
        if key == "1" and self._payload.get("high_risk") and not self._armed:
            return
        if "ENTER" in self._payload.get("choices", ("1", "2", "3")):
            key = {"1": "ENTER", "2": "e", "3": ""}[key]
        self.answered.emit(key)

    def show_gate(self, payload: dict) -> None:
        self._payload = payload
        high = bool(payload.get("high_risk"))
        self._armed = not high
        self.badge.setText(payload.get("badge", "高风险操作" if high else "等待审批"))
        self.command.setText(payload.get("command", ""))
        choices = payload.get("choices", ("1", "2", "3"))
        plan_review = "ENTER" in choices
        labels = ("开始执行", "修改计划", "取消") if plan_review else ("1 允许", "2 信任", "3 拒绝")
        for button, label in zip(self.buttons.values(), labels):
            button.setText(label)
        self.buttons["2"].setVisible(plan_review or "2" in choices)
        self.buttons["1"].setVisible(not high)
        self.hold.setVisible(high)
        self.buttons["1"].setEnabled(self._armed)
        if high:
            self.hold.reset()
            self._guard.start(600)
        self.setVisible(True)
        self.apply_theme()
        self.raise_()

    def hide_gate(self) -> None:
        self.setVisible(False)
        self.hold.setVisible(False)
        self.buttons["1"].setVisible(True)
        self._payload = {}

    def apply_theme(self) -> None:
        p = theme.current()
        high = bool(self._payload.get("high_risk"))
        bg = p.inverse_bg if high else p.surface_alt
        ink = p.inverse_ink if high else p.ink
        self.setStyleSheet(
            "GateBar{background:transparent;border:none;}" if self.embedded
            else f"GateBar{{background:{bg};border-top:1px solid {p.ink};}}")
        self.command.setStyleSheet(f"color:{ink};")
        for key, button in self.buttons.items():
            base = "#b93650" if key == "3" else "#525fce" if key == "1" else "#505970"
            button.setStyleSheet(
                f"QPushButton{{background:{base};color:white;border:0;border-radius:8px;padding:7px 12px;}}")


class ModeToggle(QWidget):
    changed = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.focus = QPushButton("单任务")
        self.board = QPushButton("DAG 看板")
        for button in (self.focus, self.board):
            button.setCheckable(True)
            layout.addWidget(button)
        self.focus.setChecked(True)
        self.focus.clicked.connect(lambda: self._set(False))
        self.board.clicked.connect(lambda: self._set(True))

    def _set(self, board: bool) -> None:
        self.focus.setChecked(not board)
        self.board.setChecked(board)
        self.changed.emit(board)

    def apply_theme(self) -> None:
        pass


class FloatingDock(GlassPanel):
    def __init__(self, parent=None):
        super().__init__(radius=RADIUS_DOCK, parent=parent)
        self._compact = 66
        self._expanded = 116
        self._gate_open = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        self.gate = GateBar()
        self.gate.embedded = True
        self.gate.setVisible(False)
        self.input = InputBar()
        layout.addWidget(self.gate)
        layout.addWidget(self.input)
        self.setFixedHeight(self._compact)

    def _sync_height(self, height: int) -> None:
        self.setFixedHeight(height)
        window = self.window()
        if hasattr(window, "_layout_overlays"):
            window._layout_overlays()

    def show_gate(self, payload: dict) -> None:
        self._gate_open = True
        self.gate.show_gate(payload)
        self.gate.setVisible(True)
        self._sync_height(self._expanded)
        self.raise_()

    def hide_gate(self) -> None:
        if not self._gate_open:
            return
        self._gate_open = False
        self.gate.hide_gate()
        self.gate.setVisible(False)
        self._sync_height(self._compact)


class PendingPill(QLabel):
    def __init__(self, parent=None):
        super().__init__("0 PENDING", parent)
        self.setFont(mono_font(TYPE.micro, 500))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(22)
        self.setVisible(False)

    def set_count(self, count: int) -> None:
        self.setVisible(count > 0)
        self.setText(f"{count} PENDING")

    def apply_theme(self) -> None:
        p = theme.current()
        self.setStyleSheet(
            f"background:{p.inverse_bg};color:{p.inverse_ink};border-radius:11px;padding:0 8px;")
