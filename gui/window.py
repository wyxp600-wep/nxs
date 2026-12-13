# -*- coding: utf-8 -*-
"""主窗口：无边框、三栏瑞士网格、三泳道、游标卡尺时间轴。"""

from __future__ import annotations

import re
import tempfile
import threading
import time
from pathlib import Path

from PyQt6.QtCore import (QEasingCurve, QEvent, QFileSystemWatcher, QModelIndex,
                          QObject, QPoint, QPropertyAnimation, QSize, Qt, QTimer,
                          pyqtSignal)
from PyQt6.QtGui import (QAction, QColor, QFileSystemModel, QFont, QFontMetrics,
                         QKeySequence, QPainter, QPen, QShortcut)
from PyQt6.QtWidgets import (QApplication, QDialog, QFileDialog,
                             QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit,
                             QPushButton, QSizeGrip, QStackedWidget, QTabWidget,
                             QTreeView, QVBoxLayout, QWidget)

from gui.workspace import WorkspacePage
from gui.command_palette import Command, CommandPalette
from gui.dag_view import DagBoardView
from gui.dialogs import (DetoxDialog, FeaturesDialog, ProjectOverviewDialog,
                         TextPromptDialog)
from nexus_core.paths import canonical_root, from_canonical

import guard_bridge
import gui.runstore as runstore
from nexus_core.dag_workflows import MODES, STATUS_LABELS
from gui import engine_settings, theme
from gui.editor import INBOX
from gui.fonts import display_font, mono_font, ui_font
from gui.tokens import GRID, HAIRLINE, MOTION, STAGES, TYPE, stylesheet
from gui.widgets import (FloatingDock, GateBar, GlassPanel, GlyphButton,
                         GridCanvas, Hairline, HoldButton, InputBar, LaneBoard,
                         ModeToggle, PendingPill, StageView, StatusCapsule,
                         StreamView, TimelineRuler, Tick, _qcolor)


class Bridge(QObject):
    """线程安全的事件中转：worker 只 append，GUI 线程排空。"""

    sig_repaint = pyqtSignal()
    sig_status = pyqtSignal(str, str)
    sig_stage = pyqtSignal(int)
    sig_gate = pyqtSignal(dict)
    sig_input_waiting = pyqtSignal()
    sig_input_state = pyqtSignal(object)
    sig_rewind = pyqtSignal(str)
    sig_turn = pyqtSignal(str)
    sig_surface_entered = pyqtSignal()
    sig_surface_exited = pyqtSignal()

    def __init__(self):
        super().__init__()
        import threading
        self._lock = threading.Lock()
        self._buffer: list = []

    def push_entry(self, entry) -> None:
        with self._lock:
            self._buffer.append(entry)

    def drain(self) -> list:
        with self._lock:
            items, self._buffer = self._buffer, []
        return items


class TitleBar(QFrame):
    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window_ref = window
        self.setFixedHeight(46)
        self.setMouseTracking(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 0, 10, 0)
        layout.setSpacing(12)

        self.wordmark = QLabel("nxs")
        self.wordmark.setFont(display_font(23))
        self.wordmark.setStyleSheet("font-style: italic;")
        layout.addWidget(self.wordmark)

        self.project = QPushButton("—")
        self.project.setFont(mono_font(TYPE.micro))
        self.project.setFlat(True)
        self.project.setCursor(Qt.CursorShape.PointingHandCursor)
        self.project.setMaximumWidth(240)
        self.project.setToolTip("切换项目")
        self.project.clicked.connect(window.open_projects)
        layout.addWidget(self.project)

        self.capsule = StatusCapsule()
        layout.addStretch(1)
        layout.addWidget(self.capsule)
        layout.addStretch(1)

        self.mode = ModeToggle()
        self.mode.changed.connect(window.toggle_board)
        layout.addWidget(self.mode)

        self.pending = PendingPill()
        layout.addWidget(self.pending)

        self.btn_left = self._icon("files", "工作区文件", window.toggle_left)
        self.btn_right = self._icon("diff", "DIFF 检视器", window.toggle_right)
        self.btn_theme = self._icon("theme", "日间 / 夜间", window.toggle_theme)
        self.btn_export = self._icon("export", "导出复盘报告", window.export_report)
        self.btn_settings = self._icon("settings", "设置", window.open_settings)
        for button in (self.btn_left, self.btn_right, self.btn_theme,
                       self.btn_export, self.btn_settings):
            layout.addWidget(button)

        self.btn_min = self._icon("min", "最小化", window.showMinimized)
        self.btn_max = self._icon("max", "最大化", window.toggle_max)
        self.btn_close = self._icon("close", "关闭", window.close)
        for button in (self.btn_min, self.btn_max, self.btn_close):
            layout.addWidget(button)

    def _icon(self, kind: str, tip: str, slot) -> GlyphButton:
        button = GlyphButton(kind, tip)
        button.clicked.connect(slot)
        return button

    def set_project(self, name: str, view_only: bool = False) -> None:
        text = " ".join((name or "—").split()) or "—"
        if view_only:
            text += " · 查看"
        if len(text) > 22:
            text = text[:21] + "…"
        self.project.setText(text)
        self.project.setToolTip(name)

    def paintEvent(self, event):
        p = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), _qcolor(p.bg))
        painter.setPen(QPen(_qcolor(p.hairline), 1))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self.window_ref.windowHandle()
            if handle is not None:
                handle.startSystemMove()

    def apply_theme(self) -> None:
        p = theme.current()
        self.wordmark.setStyleSheet(f"color: {p.ink}; font-style: italic;")
        self.project.setStyleSheet(
            f"QPushButton {{ border: 1px solid {p.hairline}; border-radius: 11px;"
            f" padding: 3px 9px; color: {p.graphite}; background: transparent;"
            f" font-family: '{theme.families()['mono']}'; font-size: {TYPE.micro}px; }}"
            f"QPushButton:hover {{ color: {p.ink}; border-color: {p.ink}; }}")
        self.capsule.apply_theme()
        self.mode.apply_theme()
        self.pending.apply_theme()
        for button in (self.btn_left, self.btn_right, self.btn_theme,
                       self.btn_export, self.btn_settings,
                       self.btn_min, self.btn_max, self.btn_close):
            button.update()
        self.update()


class LeftDrawer(QFrame):
    def __init__(self, cwd: Path, window: "MainWindow"):
        super().__init__(window)
        self.window_ref = window
        self.setMinimumWidth(0)
        self.setMaximumWidth(238)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(14, 0, 10, 0)
        title = QLabel("WORKSPACE")
        title.setFont(mono_font(TYPE.micro))
        head.addWidget(title)
        head.addStretch(1)
        layout.addLayout(head)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        self.model = QFileSystemModel(self)
        self.model.setRootPath(str(cwd))
        self.tree = QTreeView()
        self.tree.setModel(self.model)
        self.tree.setRootIndex(self.model.index(str(cwd)))
        self.tree.setFont(mono_font(10))
        self.tree.setIconSize(QSize(1, 1))
        self.tree.setIndentation(14)
        self.tree.setHeaderHidden(True)
        for column in range(1, 4):
            self.tree.hideColumn(column)
        self.tree.setAnimated(False)
        self.tabs.addTab(self.tree, "文件")

        self.history = QListWidget()
        self.history.setFont(mono_font(10))
        self.history.itemDoubleClicked.connect(self._open_history)
        self.tabs.addTab(self.history, "历史")
        layout.addWidget(self.tabs, 1)

        self.footer = QLabel("")
        self.footer.setFont(mono_font(9))
        self.footer.setContentsMargins(14, 0, 10, 8)
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)

    def _open_history(self, item: QListWidgetItem) -> None:
        run_id = item.data(Qt.ItemDataRole.UserRole)
        if run_id:
            self.window_ref.open_run(str(run_id))

    def set_root(self, cwd: Path) -> None:
        self.model.setRootPath(str(cwd))
        self.tree.setRootIndex(self.model.index(str(cwd)))

    def set_runs(self, runs) -> None:
        self.history.clear()
        for info in runs:
            stage = {1: "军师", 2: "指挥", 3: "执行"}.get(info.stage_index, "—")
            state = info.phase or "draft"
            item = QListWidgetItem(f"{info.run_id[:15]}  {stage}  {state}")
            item.setData(Qt.ItemDataRole.UserRole, info.run_id)
            item.setToolTip(info.title)
            self.history.addItem(item)

    def apply_theme(self) -> None:
        p = theme.current()
        self.setStyleSheet(f"LeftDrawer {{ background: {p.surface_alt};"
                           f" border-right: 1px solid {p.hairline}; }}")
        self.footer.setStyleSheet(f"color: {p.graphite};")
        self.tree.setStyleSheet(f"QTreeView {{ background: transparent; color: {p.ink_soft}; }}")
        self.history.setStyleSheet(f"QListWidget {{ background: transparent; color: {p.ink_soft}; }}")


class RightDrawer(QFrame):
    rollback_requested = pyqtSignal()

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.setMinimumWidth(0)
        self.setMaximumWidth(392)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(6)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.artifact = QPlainTextEdit()
        self.artifact.setReadOnly(True)
        self.artifact.setProperty("role", "code")
        self.artifact.setFont(mono_font(TYPE.mono_small))
        self.artifact.setFrameShape(QFrame.Shape.NoFrame)
        self.tabs.addTab(self.artifact, "产物")
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setProperty("role", "code")
        self.diff.setFont(mono_font(TYPE.mono_small))
        self.diff.setFrameShape(QFrame.Shape.NoFrame)
        self.tabs.addTab(self.diff, "DIFF")
        layout.addWidget(self.tabs, 1)

        self.caption = QLabel("")
        self.caption.setFont(mono_font(9))
        self.caption.setContentsMargins(14, 0, 10, 4)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)

        self.rollback = QPushButton("ROLLBACK 到此检查点")
        self.rollback.setFont(mono_font(TYPE.micro))
        self.rollback.setMinimumHeight(30)
        self.rollback.setEnabled(False)
        self.rollback.clicked.connect(self.rollback_requested.emit)
        layout.addWidget(self.rollback)

    def show_text(self, text: str, caption: str = "", tab: int = 0,
                  can_rollback: bool = False) -> None:
        if tab == 1:
            self.diff.setPlainText(text)
            self.tabs.setCurrentIndex(1)
        else:
            self.artifact.setPlainText(text)
            self.tabs.setCurrentIndex(0)
        self.caption.setText(caption)
        self.rollback.setEnabled(can_rollback)

    def apply_theme(self) -> None:
        p = theme.current()
        self.setStyleSheet(f"RightDrawer {{ background: {p.surface};"
                           f" border-left: 1px solid {p.hairline}; }}")
        self.caption.setStyleSheet(f"color: {p.graphite};")
        self.rollback.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {p.ink};"
            f" border: 1px solid {p.ink}; border-radius: 12px; margin: 8px 14px;"
            f" font-size: {TYPE.micro}px; letter-spacing: 1px; }}"
            f"QPushButton:hover {{ background: {p.ink}; color: {p.bg}; }}"
            f"QPushButton:disabled {{ color: {p.graphite}; border-color: {p.hairline}; }}")
        for view in (self.artifact, self.diff):
            view.setStyleSheet(
                f"QPlainTextEdit {{ background: {p.surface}; color: {p.ink_soft};"
                f" font-family: '{theme.families()['mono']}'; font-size: {TYPE.mono_small}px;"
                f" border: none; selection-background-color: {p.ink}; selection-color: {p.bg}; }}")


class MainWindow(QWidget):
    diff_ready = pyqtSignal(object, str, str)
    rollback_done = pyqtSignal(str)
    hidden_to_tray = pyqtSignal()

    def __init__(self, cwd: Path, slots: dict, args, host=None):
        super().__init__()
        self.cwd = Path(cwd)
        self.slots = slots
        self._demo = bool(getattr(args, "demo", False))
        self.args = args
        self.host = host
        self.current = None
        self.bridge: Bridge | None = None
        self.surface = None
        self._pending = 0
        self.package_commands = None
        self._running = False
        self._stage_index = -1
        self._pending_run_id = ""
        self._left_open = False
        self._right_open = False
        self._board = False
        self._dag_catalog = []
        self._dag_selected = ""
        self._dag_latest = None
        self._web = None
        self._web_enabled = False
        self._auto_scroll = True
        self._selected_cp = None
        self._last_terminal_line = ""
        self._recent_events: list[dict] = []
        self._stage_started_at: dict[str, float] = {}
        self._tray_available = True
        self._force_close = False
        self.supervisor = None
        self.engine_switcher = None
        self.background = None
        self._bg_buffers: dict[Path, list[str]] = {}
        self._bg_states: dict[Path, dict] = {}
        self.ledger = None
        self.project_id = ""
        self.engine_cwd = Path(cwd).resolve()
        self._next_engine: Path | None = None
        self._engine_run_id = ""
        self._explicit_projects = {self.engine_cwd}

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setMinimumSize(QSize(840, 560))
        self.resize(1440, 900)
        self.setMouseTracking(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.title = TitleBar(self)
        root.addWidget(self.title)
        self.title_rule = Hairline()
        root.addWidget(self.title_rule)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.left = LeftDrawer(self.cwd, self)
        self.left.setMaximumWidth(0)
        self.left.setVisible(False)
        body.addWidget(self.left)

        self.center = QWidget()
        center_layout = QVBoxLayout(self.center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.canvas = GridCanvas()
        canvas_layout = QVBoxLayout(self.canvas)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        canvas_layout.setSpacing(0)

        self.lanes = LaneBoard()
        for stage in STAGES:
            self.lanes.ensure(StageView(
                key=stage["key"], index=stage["index"], name=stage["name"],
                sub=stage["sub"], engine=slots.get(stage["key"], [stage["engine"]])[0]))
            self.lanes.cards[stage["key"]].clicked.connect(self._show_stage_artifact)
        canvas_layout.addWidget(self.lanes, 1)

        self.stack.addWidget(self.canvas)

        self.board = DagBoardView()
        self.board.picked.connect(self._show_dag_card)
        self.stack.addWidget(self.board)
        center_layout.addWidget(self.stack, 1)
        body.addWidget(self.center, 1)

        self.right = RightDrawer(self)
        self.right.setMaximumWidth(0)
        self.right.setVisible(False)
        self.right.rollback_requested.connect(self._confirm_rollback)
        body.addWidget(self.right)
        root.addLayout(body, 1)

        self.palette = CommandPalette(self)
        self.palette.setVisible(False)

        # 控制层：悬浮玻璃坞 + 悬浮游标卡尺，覆盖在内容之上
        self.dock = FloatingDock(self)
        self.input = self.dock.input
        self.gate = self.dock.gate
        self.input.submitted.connect(self._submit_input)
        self.input.interrupted.connect(self._interrupt)
        self.gate.answered.connect(self._gate_answer)

        self.timeline = TimelineRuler(self)
        self.timeline.setVisible(False)
        self.timeline.scrubbed.connect(self._scrub)
        self.timeline.branched.connect(self._branch)
        self.timeline.human_selected.connect(self._human_selected)

        self.status_left = self.title.capsule.status_left
        self.status_right = self.title.capsule.status_right
        self.title.set_project(self.cwd.name)

        self._palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._palette_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._palette_shortcut.activated.connect(self.open_palette)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        self._grip = grip

        self._poll = QTimer(self)
        self._poll.setInterval(900)
        self._poll.timeout.connect(self.refresh_runs)
        self._poll.start()

        self._drain = QTimer(self)
        self._drain.setInterval(40)
        self._drain.timeout.connect(self._flush_entries)
        self._drain.start()

        self._bg_poll = QTimer(self)
        self._bg_poll.setInterval(200)
        self._bg_poll.timeout.connect(self._poll_background)
        self._bg_poll.start()

        self.diff_ready.connect(self._on_diff_ready)
        self.rollback_done.connect(self._on_rollback_done)
        self._watch = QFileSystemWatcher(self)
        self._watch.directoryChanged.connect(self._on_watch)
        self._watch.fileChanged.connect(self._on_watch)
        runs_dir = runstore.runs_root(self.cwd)
        if runs_dir.is_dir():
            self._watch.addPath(str(runs_dir))

        self.apply_theme()
        self.refresh_runs()
        self._layout_overlays()

    def _on_watch(self, _path: str) -> None:
        self.refresh_runs()
        if self.current is not None:
            self._watch_run_files(self.current)

    # ------------------------------------------------------------ 外观
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._grip.move(self.width() - self._grip.width(),
                        self.height() - self._grip.height())
        self._layout_overlays()

    def _layout_overlays(self) -> None:
        if not hasattr(self, "dock") or not hasattr(self, "timeline"):
            return
        if getattr(self, "shell", None) is not None:
            self.shell.setGeometry(self.rect())
        width = min(920, max(560, self.width() - 2 * 260))
        x = (self.width() - width) // 2
        dock_height = self.dock.height()
        y = self.height() - dock_height - 22
        self.dock.setGeometry(x, y, width, dock_height)
        self.timeline.setGeometry(x, y - 82, width, 72)
        if self._web_enabled:
            self.timeline.hide()
            self.dock.setVisible(bool(self._pending))
        if hasattr(self, "palette"):
            self.palette.setGeometry(0, 0, self.width(), self.height())
            self.palette.raise_()
        self.dock.raise_()
        self.timeline.raise_()
        self._grip.raise_()

    def install_web_workbench(self, widget) -> None:
        from gui.workspace import Workspace
        self.shell = Workspace(self)
        self._web = widget
        self.stack.addWidget(widget)
        widget.start()

    def present_web_workbench(self, enabled: bool) -> None:
        self._web_enabled = enabled
        self.title.setVisible(not enabled)
        self.title_rule.setVisible(not enabled)
        self.input.setVisible(not enabled)
        self.dock.setVisible(not enabled or bool(self._pending))
        self.timeline.setVisible(not enabled and bool(self.timeline.ticks or self.timeline.human))
        self.toggle_board(self._board)
        self._layout_overlays()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), _qcolor(theme.current().bg))
        painter.setPen(QPen(_qcolor(theme.current().hairline), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()

    def apply_theme(self) -> None:
        p = theme.current()
        self.setStyleSheet(
            f"MainWindow {{ background: {p.bg}; border: 1px solid {p.hairline}; }}")
        if getattr(self, "shell", None) is not None:
            self.shell.apply_theme()
        self.title.apply_theme()
        self.left.apply_theme()
        self.right.apply_theme()
        self.board.apply_theme()
        self.palette.apply_theme()
        self.gate.apply_theme()
        self.input.apply_theme()
        for card in self.lanes.cards.values():
            card.apply_theme()
        self.dock.refresh_shadow()
        self.dock.update()
        self.timeline.update()
        self.canvas.update()
        self.update()

    def toggle_theme(self) -> None:
        theme.toggle()
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(stylesheet(theme.current(), theme.families()))
        self.apply_theme()

    # ------------------------------------------------------------ 抽屉
    def _input_focused(self) -> bool:
        widget = QApplication.focusWidget()
        return isinstance(widget, (QLineEdit, QPlainTextEdit))

    def _animate_drawer(self, widget, target: int) -> None:
        widget.setVisible(True)
        anim = QPropertyAnimation(widget, b"maximumWidth", self)
        anim.setDuration(MOTION.base)
        anim.setEasingCurve(QEasingCurve.Type.OutQuint)
        anim.setStartValue(widget.maximumWidth())
        anim.setEndValue(target)
        anim.finished.connect(lambda: widget.setVisible(target > 0))
        setattr(widget, "_drawer_anim", anim)
        anim.start()

    def toggle_left(self) -> None:
        if self._web_enabled:
            self.shell.resources(False)
            return
        if self._input_focused():
            return
        self._left_open = not self._left_open
        self._animate_drawer(self.left, 238 if self._left_open else 0)

    def toggle_right(self) -> None:
        if self._web_enabled:
            self.shell.resources(True)
            return
        if self._input_focused():
            return
        self._right_open = not self._right_open
        self._animate_drawer(self.right, 392 if self._right_open else 0)

    def toggle_max(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def start_resize(self, edge_spec: str) -> None:
        if self.isMaximized():
            return
        handle = self.windowHandle()
        if handle is None:
            return
        edges = Qt.Edge(0)
        if "l" in edge_spec:
            edges |= Qt.Edge.LeftEdge
        if "r" in edge_spec:
            edges |= Qt.Edge.RightEdge
        if "t" in edge_spec:
            edges |= Qt.Edge.TopEdge
        if "b" in edge_spec:
            edges |= Qt.Edge.BottomEdge
        if edges != Qt.Edge(0):
            handle.startSystemResize(edges)

    # ------------------------------------------------------------ 运行数据
    def attach(self, bridge: Bridge, surface) -> None:
        self.bridge = bridge
        self.surface = surface
        bridge.sig_repaint.connect(self._flush_entries)
        bridge.sig_status.connect(self._on_status)
        bridge.sig_stage.connect(self._on_foreground_stage)
        bridge.sig_turn.connect(self._on_turn)
        bridge.sig_rewind.connect(self._on_rewind)
        bridge.sig_surface_exited.connect(self._on_surface_exit)

        bridge.sig_gate.connect(self.show_gate, Qt.ConnectionType.QueuedConnection)
        bridge.sig_input_waiting.connect(self._on_input_waiting, Qt.ConnectionType.QueuedConnection)
        INBOX.on_gate = bridge.sig_gate.emit
        INBOX.on_wait = bridge.sig_input_waiting.emit

    def open_run(self, run_id: str) -> None:
        info = runstore.find_run(self.cwd, run_id)
        if info:
            self.load_run(info)

    def _watch_run_files(self, info) -> None:
        for name in ("state.json", "run.log"):
            path = info.path / name
            text = str(path)
            if text not in self._watch.files():
                self._watch.addPath(text)

    def load_run(self, info) -> None:
        if self.current is None or self.current.path != info.path:
            self._selected_cp = None
            self.right.rollback.setEnabled(False)
            for card in self.lanes.cards.values():
                card.begin_run()
                card.summary.clear()
        self.current = info
        self._watch_run_files(info)
        live = info.active and runstore.workspace_busy(self.cwd)
        self.title.capsule.run.setText(info.run_id)
        self.title.capsule.live.setText("[LIVE]" if live else "")
        for index, (key, stage) in enumerate(zip(
                ("strategist", "commander", "worker"), STAGES)):
            state = info.stages.get(key)
            view = StageView(
                key=key, index=stage["index"], name=stage["name"], sub=stage["sub"],
                engine=info.engines.get(key) or self.slots[key][0],
                status=("aborted" if state and state.status == "running" and not live
                        else state.status if state else "idle"),
                elapsed=state.elapsed if state else 0.0,
                chars=state.chars if state else 0,
                attempt=state.attempt if state else 0,
                error=state.error if state else "",
                baton=live and info.stage_index == index,
                stamp=(f"[ VERIFIED · {state.elapsed:0.1f}s · {state.chars} 字 ]"
                       if state and state.status == "done" else ""),
            )
            if key == "worker" and info.breaker.get("status") == "tripped":
                view.status = "failed"
                view.stamp = "[ BREAKER ]"
            card = self.lanes.ensure(view)
            card.set_view(view)
            if view.status == "running":
                if not card._running:
                    card.begin_run()
                full = runstore.read_stage_log(info, key)
                if full:
                    card.feed_rows(full.splitlines())
            elif state and view.status in ("done", "failed", "aborted"):
                if not card.summary.text() or card.summary.text() == "运行中":
                    full = runstore.read_stage_log(info, key)
                    if full:
                        card.set_full_text(full)
                    elif state.artifact:
                        card.set_full_text(self._preview(state.artifact))
                    mark = "✓" if state.status == "done" else "✗"
                    card.finish_stage(
                        f"{mark} {view.name}{'完成' if mark == '✓' else '失败'}"
                        f" · {state.elapsed:.1f}s · {len(card._content_rows)} 行")

        ticks = [Tick(index=cp.index, label=cp.label,
                      at=cp.mtime, density=min(1.0, cp.diff_lines / 80.0), kind=cp.kind)
                 for cp in info.checkpoints]
        progress = 0.0
        if info.total_seconds:
            progress = 1.0
        elif live:
            progress = 0.55
        self.timeline.set_data(ticks, progress)
        self.input.set_running(live)
        self._running = live
        self.left.set_runs(runstore.list_runs(self.cwd, 40))
        self._refresh_dag_cards()
        if self._web_enabled:
            self.timeline.hide()

    def refresh_runs(self) -> None:
        if self._demo:
            return
        if self._finish_project_switch():
            return
        active = bool(self._running or self._pending_run_id or self._pending)
        want_interval = 900 if active else 2500
        if self._poll.interval() != want_interval:
            self._poll.setInterval(want_interval)
        runs = runstore.list_runs(self.cwd, 40 if (not self._web_enabled or self._left_open) else 8)
        if not self._web_enabled or self._left_open:
            self.left.set_runs(runs)
        if self._board or not self._web_enabled:
            self._refresh_dag_cards()
        self._refresh_shadow()
        self.title.capsule.busy.setVisible(runstore.workspace_busy(self.cwd))
        if self._pending_run_id:
            fresh = next((run for run in runs if run.run_id == self._pending_run_id), None)
            if fresh is not None:
                self._pending_run_id = ""
                self.load_run(fresh)
            return
        if self.current is None and runs:
            self.load_run(runs[0])
            return
        if self.current is not None:
            fresh = runstore.find_run(self.cwd, self.current.run_id)
            if fresh is None:
                newest = runs[0] if runs else None
                if newest is not None and newest.run_id != self.current.run_id:
                    self.load_run(newest)
            elif runstore.run_signature(fresh) != runstore.run_signature(self.current):
                self.load_run(fresh)

    def _preview(self, artifact: str) -> str:
        try:
            text = Path(artifact).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = text.splitlines()
        if len(lines) > 120:
            return "\n".join(lines[:120]) + f"\n… 共 {len(lines)} 行"
        return text

    # ------------------------------------------------------------ 事件流
    def _current_key(self) -> str:
        return ("strategist", "commander", "worker")[max(0, min(2, self._stage_index))]

    def _stage_index_of(self, key: str) -> int:
        try:
            return ("strategist", "commander", "worker").index(key)
        except ValueError:
            return self._stage_index

    def record_event(self, text: str, level: str = "info", stage: str = "") -> None:
        clean = " ".join((text or "").split())[:220]
        if not clean:
            return
        if self._recent_events and self._recent_events[-1].get("text") == clean:
            return
        self._recent_events.append({
            "at": round(time.time(), 2),
            "stage": stage or self._current_key(),
            "level": level,
            "text": clean,
        })
        if len(self._recent_events) > 40:
            self._recent_events = self._recent_events[-40:]

    def _begin_stage(self, key: str) -> None:
        card = self.lanes.cards.get(key)
        if card is None:
            return
        self._stage_index = self._stage_index_of(key)
        self._stage_started_at[key] = time.time()
        if not card._running:
            card.view.status = "running"
            card.view.baton = True
            card.set_view(card.view)
            card.begin_run()
        self.record_event(f"开始执行 {card.view.name}（{card.view.engine}）", "info", key)
        if self._web_enabled and self._web is not None:
            self._web.publish_stream()

    def _end_stage(self, key: str, note: str = "") -> None:
        card = self.lanes.cards.get(key)
        if card is None:
            return
        info = self.current or runstore.latest_run(self.cwd)
        state = info.stages.get(key) if info is not None else None
        parts = (note or "").split("|")
        hint = parts[0].strip().lower() if parts else ""
        elapsed_hint = 0.0
        if len(parts) > 1 and parts[1].strip():
            try:
                elapsed_hint = float(parts[1])
            except ValueError:
                elapsed_hint = 0.0
        elapsed = (elapsed_hint
                   or (state.elapsed if state is not None else 0.0)
                   or card.view.elapsed)
        if hint in ("ok", "done", "skipped", "skip"):
            status = "done"
        elif hint in ("failed", "abort", "aborted", "cancelled"):
            status = "failed"
        else:
            status = (state.status if state is not None else "") or card.view.status
        if info is not None:
            full = runstore.read_stage_log(info, key)
            if full:
                card.set_full_text(full)
        ok = status in ("done", "ok", "skipped", "skip")
        card.view.status = "done" if ok else "failed"
        card.set_view(card.view)
        mark = "✓" if ok else "✗"
        card.finish_stage(
            f"{mark} {card.view.name}{'完成' if ok else '失败'}"
            f" · {elapsed:.1f}s · {len(card._content_rows)} 行")

    def _flush_entries(self) -> None:
        if self.bridge is None:
            return
        entries = self.bridge.drain()
        if not entries:
            return
        if self.cwd != self.engine_cwd:
            for entry in entries:
                INBOX.note(entry.raw_lines[-1] if entry.raw_lines else entry.text)
            return
        stream_changed = False
        for entry in entries:
            kind = entry.kind
            key = entry.block_id or ""
            if kind == "stage-start" and key in self.lanes.cards:
                self._begin_stage(key)
                continue
            if kind == "stage-end" and key in self.lanes.cards:
                self._end_stage(key, entry.text)
                continue
            if kind in ("live-update", "live-done", "live-error"):
                rows = list(entry.raw_lines)
                if not rows:
                    continue  # 纯状态帧不进尾窗
                card = self.lanes.cards[self._current_key()]
                if kind == "live-update" and card.view.status in ("idle", ""):
                    card.view.status = "running"
                    card.view.baton = True
                    card.set_view(card.view)
                    card.begin_run()
                stream_changed |= rows != card._content_rows
                card.feed_rows(rows)
                if rows:
                    INBOX.note(rows[-1])
                card.set_progress(min(1.0, len(rows) / 220))
                continue
            if kind == "partial":
                card = self.lanes.cards[self._current_key()]
                rows = list(card._content_rows)
                if entry.text:
                    rows.append(entry.text)
                card.feed_rows(rows)
                continue
            text = entry.text or "\n".join(entry.raw_lines)
            if not text:
                continue
            index = self._infer_stage(text)
            if index >= 0 and index != self._stage_index:
                self._stage_index = index
                self._on_stage(index)
            card = self.lanes.cards[self._current_key()]
            stage_key = self._current_key()
            added_rows = []
            for line in text.splitlines():
                clean = line.strip()
                if not clean:
                    continue
                INBOX.note(clean)
                self._last_terminal_line = clean
                lvl = (
                    "error" if any(k in clean for k in ("✘", "失败", "拦截", "拒绝", "异常", "超时")) else
                    "warn" if any(k in clean for k in ("⚠", "⏸", "◆", "↻", "取消", "中止", "等待船长")) else
                    "ok" if any(k in clean for k in ("✓", "已完成", "通过")) else "info"
                )
                self.record_event(clean, lvl, stage_key)
                if lvl == "error":
                    self.status_left.setText(clean[:200])
                if self._running or card.view.status == "running" or lvl in ("error", "warn"):
                    added_rows.append(clean[:2000])
            if added_rows:
                merged = list(card._content_rows) + added_rows
                if len(merged) > 400:
                    merged = merged[-400:]
                card.feed_rows(merged)
                stream_changed = True
            if card.user_expanded:
                for line in text.splitlines():
                    if line.strip():
                        card.stream.append_text(line[:4000])
        if stream_changed and self._web_enabled and self._web is not None:
            self._web.publish_stream()
        if self._running and self.current is None and not self._pending_run_id:
            newest = runstore.latest_run(self.cwd)
            if newest is not None:
                self.load_run(newest)

    def _poll_background(self) -> None:
        if self.background is None:
            return
        try:
            self.background.poll()
        except Exception:
            pass

    def _infer_stage(self, text: str) -> int:
        """只认 banner() 的 `[n/3]` 与 run.log 的阶段标记，避免误判提示词正文。"""
        head = text.strip()[:120]
        marker = re.search(r"=====\s*stage\s*([123])\b", head)
        if marker:
            return int(marker.group(1)) - 1
        match = re.search(r"\[([123])/3\]", head)
        if match:
            index = int(match.group(1)) - 1
            if ("军师", "主指挥", "执行者")[index] in head:
                return index
        return -1

    def _on_status(self, left: str, right: str) -> None:
        if self.cwd != self.engine_cwd:
            return
        self.status_left.setText(left[:200])
        self.status_right.setText(right[:80])

    def _on_turn(self, run_id: str) -> None:
        self._engine_run_id = run_id
        if self.cwd != self.engine_cwd:
            return
        info = runstore.find_run(self.cwd, run_id)
        if info is not None:
            self.load_run(info)
        else:
            self.reset_session_view(drain=False)
            self._pending_run_id = run_id
        self._running = True
        self.input.set_running(True)

    def _on_foreground_stage(self, index: int) -> None:
        if self.cwd == self.engine_cwd:
            self._on_stage(index)

    def _on_stage(self, index: int) -> None:
        self._stage_index = index
        for i, key in enumerate(("strategist", "commander", "worker")):
            card = self.lanes.cards[key]
            if i < index and card.view.status in ("idle", "running"):
                card.view.status = "done"
                card.set_view(card.view)
            if i == index and card.view.status == "idle":
                card.view.status = "running"
                card.set_view(card.view)
            card.view.baton = (i == index)
            card.baton.setText("BATON" if i == index else "")
        if index >= 3:
            self._running = False
            self.input.set_running(False)
            self.title.capsule.live.setText("[DONE]")
            self.refresh_runs()
        elif index < 0 and self._running:
            self._running = False
            self.input.set_running(False)
            self.title.capsule.live.setText("[FAILED]")

    def _on_rewind(self, run_id: str) -> None:
        if self.current and self.current.run_id == run_id:
            self.load_run(runstore.load_run(self.current.path))

    def _on_surface_exit(self) -> None:
        if self.cwd != self.engine_cwd:
            return
        self._pending_run_id = ""
        self._running = False
        self.input.set_running(False)
        self.status_left.setText("会话已结束")

    def _on_input_waiting(self) -> None:
        if self._finish_project_switch() or self.cwd != self.engine_cwd:
            return
        if self._running and not (self.current and self.current.active):
            self._running = False
            self.input.set_running(False)
            if self.status_left.text() == "已发送，等待运行目录…":
                self.status_left.setText(self._last_terminal_line or "等待输入")

    # ------------------------------------------------------------ 时间轴
    def _scrub(self, index: int) -> None:
        if not self.current or not 0 <= index < len(self.current.checkpoints):
            return
        cp = self.current.checkpoints[index]
        self._selected_cp = cp
        self.right.rollback.setEnabled(False)
        self._apply_playback(index, cp)
        self.status_left.setText(
            f"检查点 {cp.index:02d} · {cp.kind} · 计算真实 diff…")
        threading.Thread(target=self._compute_diff, args=(self.cwd, cp), daemon=True).start()

    def _apply_playback(self, index: int, cp) -> None:
        """把三泳道回放到该检查点时刻：看产物在该时刻是否已存在。"""
        if not self.current:
            return
        keys = ("strategist", "commander", "worker")
        names = ("军师", "主指挥", "执行者")
        subs = ("STRATEGIST", "COMMANDER", "EXECUTOR")
        artifacts = (self.current.brief, self.current.plan, self.current.exec_text)
        for i, (key, name, sub, body) in enumerate(zip(keys, names, subs, artifacts)):
            stage = self.current.stages[key]
            try:
                artifact_mtime = Path(stage.artifact).stat().st_mtime if stage.artifact else 0.0
            except OSError:
                artifact_mtime = 0.0
            existed = bool(body) and bool(stage.artifact) and artifact_mtime <= cp.mtime + 1.0
            view = StageView(
                key=key, index=i + 1, name=name, sub=sub,
                engine=self.current.engines.get(key) or self.slots.get(key, ["?"])[0],
                status="done" if existed else "idle",
                elapsed=stage.elapsed if existed else 0.0,
                chars=len(body) if existed else 0,
                baton=(not existed and i == sum(1 for k in keys
                                                if self.current.stages[k].artifact)),
                stamp=f"[ 回放 · {cp.kind} · {cp.index:02d} ]" if existed else "",
            )
            card = self.lanes.cards[key]
            card.set_view(view)
            card.set_full_text(body if existed else "")
            card.stream.clear_stream()
            if existed:
                card.stream.append_text(self._preview_text(body, 60))
        self.status_left.setText(f"回放至检查点 {cp.index:02d} · {cp.kind}")

    def _preview_text(self, text: str, lines: int) -> str:
        rows = text.splitlines()
        if len(rows) > lines:
            return "\n".join(rows[:lines]) + f"\n… 共 {len(rows)} 行"
        return text

    def _compute_diff(self, cwd: Path, cp) -> None:
        try:
            text = runstore.checkpoint_diff(cwd, cp)
        except Exception as exc:  # noqa: BLE001
            text = f"（diff 计算失败：{exc}）"
        caption = f"{cp.kind} · {cp.index:02d} · {cp.files} 文件 · {cp.diff_lines} 行"
        self.diff_ready.emit(cp, text, caption)

    def _on_diff_ready(self, cp, text: str, caption: str) -> None:
        if cp is not self._selected_cp:
            return
        self.right.show_text(text, caption, tab=1, can_rollback=True)
        if not self._right_open:
            self.toggle_right()
        self.status_left.setText(f"{caption} · 可回滚")

    def _confirm_rollback(self) -> None:
        cp = self._selected_cp
        if cp is None:
            return
        if runstore.workspace_busy(self.cwd):
            QMessageBox.warning(self, "无法回滚", "检测到另一个 nxs 任务正在运行，先结束它再回滚。")
            return
        try:
            manifest = runstore.load_manifest(cp)
            _current, changes = runstore.preview(self.cwd, manifest)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法读取检查点", str(exc))
            return
        dialog = RollbackDialog(self, cp, changes)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.right.rollback.setEnabled(False)
        self.status_left.setText("回滚中…")
        threading.Thread(target=self._do_rollback, args=(cp,), daemon=True).start()

    def _do_rollback(self, cp) -> None:
        try:
            host = self.host
            if host is None:
                import nxs as host
            with host.workspace_lock(self.cwd):
                count = runstore.rollback(self.cwd, cp)
            self.rollback_done.emit(f"已回滚到检查点 {cp.index:02d} · {count} 个文件")
        except Exception as exc:  # noqa: BLE001
            self.rollback_done.emit(f"回滚失败：{exc}")

    def _on_rollback_done(self, message: str) -> None:
        self.status_left.setText(message)
        if self.current is not None:
            fresh = runstore.find_run(self.cwd, self.current.run_id)
            if fresh is not None:
                self.load_run(fresh)

    def _branch(self, index: int) -> None:
        if not self.current or not 0 <= index < len(self.current.checkpoints):
            return
        cp = self.current.checkpoints[index]
        answer = QMessageBox.question(
            self, "从此检查点分叉重跑",
            f"将以检查点 {cp.index:02d}（{cp.kind}）为基线，回到终端执行：\n\n"
            f"nxs --resume --run-id {self.current.run_id}\n\n"
            "GUI 当前版本先复制命令到剪贴板，确认后自行执行。",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Ok:
            QApplication.clipboard().setText(
                f"nxs --resume --run-id {self.current.run_id}")
            self.status_left.setText("已复制续跑命令到剪贴板")

    # ------------------------------------------------------------ 交互
    def _submit_input(self, text: str, mode: str | None = None) -> bool:
        text = text.strip()
        if self._pending:
            return False
        if self._board and text and not text.startswith("/"):
            mode = mode if mode is not None else self.input.dag_mode.currentData()
            if mode not in MODES:
                return False
            return self._submit(f"/dag --mode={mode} {text}")
        return self._submit(text)

    def _submit(self, text: str) -> bool:
        if not text.strip():
            return False
        if self.cwd.resolve() != self.engine_cwd.resolve():
            msg = "查看模式：执行仍属启动项目；Ctrl+K 返回执行项目后再提交"
            self.status_left.setText(msg)
            self.record_event(msg, "error", "strategist")
            return False
        self._last_terminal_line = ""
        self._stage_index = 0
        self._stage_started_at = {"strategist": time.time()}
        for i, key in enumerate(("strategist", "commander", "worker")):
            card = self.lanes.cards.get(key)
            if card is not None:
                card.view.status = "running" if i == 0 else "idle"
                card.view.baton = (i == 0)
                card.view.elapsed = 0.0
                card.view.error = ""
                card.view.stamp = ""
                card._content_rows = ["正在唤醒调度引擎，准备启动本阶段…"] if i == 0 else []
                card.set_view(card.view)
        self.record_event("已接收航行指令，正在创建本次运行目录并启动引擎…", "info", "strategist")
        INBOX.submit(text)
        self.title.capsule.live.setText("[LIVE]")
        self._running = True
        self.input.set_running(True)
        self.status_left.setText("已派发任务，正在启动本地 Agent…")
        if self._web_enabled and self._web is not None:
            self._web.publish_stream()
        return True

    def _interrupt(self) -> None:
        INBOX.cancel(running=self._running or INBOX.busy())
        self.status_left.setText("已请求中断")
        self.record_event("船长已请求中断当前航行", "warn")
        if self._web_enabled and self._web is not None:
            self._web.publish_stream()

    def _gate_answer(self, key: str, note: str = "") -> None:
        self.dock.hide_gate()
        self._pending = max(0, self._pending - 1)
        self.title.pending.set_count(self._pending)
        INBOX.answer(key, note=note)
        action_label = "放行下一棒" if key in ("ENTER", "1") else ("要求修改重跑" if key.lower() == "e" else "中止")
        self.record_event(f"船长裁决：{action_label}" + (f"（{note[:60]}）" if note else ""), "ok" if key in ("ENTER", "1") else "warn")
        self._layout_overlays()
        if self._web_enabled and self._web is not None:
            self._web.publish_stream()

    def show_gate(self, payload: dict) -> None:
        self._pending += 1
        self.title.pending.set_count(self._pending)
        self.status_left.setText(payload.get("command", "等待船长确认"))
        self.record_event(payload.get("command", "等待船长确认"), "warn", payload.get("stage_key") or "")
        if not (self._web_enabled and payload.get("kind") == "waypoint"):
            self.dock.show_gate(payload)
            self._layout_overlays()
        if self._web_enabled and self._web is not None:
            self._web.publish_stream()

    def eventFilter(self, obj, event):
        if getattr(self, "shell", None) is not None and self.shell.pages:
            return super().eventFilter(obj, event)
        if (self.isVisible() and event.type() == QEvent.Type.KeyPress
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            if event.key() == Qt.Key.Key_BracketLeft and not self._input_focused():
                self.toggle_left()
                return True
            if event.key() == Qt.Key.Key_BracketRight and not self._input_focused():
                self.toggle_right()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if self.dock.gate.isVisible() and event.text() in ("1", "2", "3"):
            if not self.gate._payload.get("high_risk") or event.text() == "3":
                self.gate._answer(event.text())
            return
        if event.key() == Qt.Key.Key_Escape:
            self._interrupt()
            return
        super().keyPressEvent(event)

    def _show_stage_artifact(self, key: str) -> None:
        if not self.current:
            return
        text = {"strategist": self.current.brief,
                "commander": self.current.plan,
                "worker": self.current.exec_text}.get(key, "")
        self.right.show_text(text or "（该阶段还没有产物）", caption=key, tab=0)
        if not self._right_open:
            self.toggle_right()

    def toggle_board(self, board: bool) -> None:
        self._board = board
        self.input.set_board(board)
        self.stack.setCurrentWidget(self._web if self._web_enabled else
                                    self.board if board else self.canvas)
        if board:
            self._refresh_dag_cards()
        self.title.mode.apply_theme()

    # ------------------------------------------------------------ 报告 / 设置
    # ------------------------------------------------------------ Phase 3
    def set_ledger(self, ledger, project_id: str) -> None:
        self.ledger = ledger
        self.project_id = project_id or ""

    def set_engine_switcher(self, callback) -> None:
        self.engine_switcher = callback

    def set_background_manager(self, manager) -> None:
        self.background = manager

    def feed_background_stream(self, project_root, lines: list[str],
                               state: dict) -> None:
        root = Path(project_root).resolve()
        if root != self.cwd.resolve():
            buffer = self._bg_buffers.setdefault(root, [])
            buffer.extend(lines)
            del buffer[:-1000]
            self._bg_states[root] = state
            return
        self._apply_bg_stream(root, lines, state)

    def _apply_bg_stream(self, root: Path, lines: list[str], state: dict) -> None:
        if root != self.cwd.resolve():
            return
        for line in lines:
            index = self._infer_stage(line)
            if index >= 0 and index != self._stage_index:
                self._stage_index = index
                self._on_stage(index)
            key = ("strategist", "commander", "worker")[
                max(0, min(2, self._stage_index))]
            card = self.lanes.cards[key]
            if card.view.status == "idle":
                card.view.status = "running"
                card.view.baton = True
                card.set_view(card.view)
            if line.strip():
                INBOX.note(line)
                if not card._running:
                    card.view.status = "running"
                    card.set_view(card.view)
                    card.begin_run()
                card.feed_rows(list(card._content_rows) + [line.strip()[:4000]])
        stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
        mapping = {"ok": "done", "running": "running", "failed": "failed",
                   "aborted": "aborted", "blocked": "blocked",
                   "skipped": "done", "repair": "running"}
        for index, key in enumerate(("strategist", "commander", "worker")):
            raw = stages.get(key) if isinstance(stages.get(key), dict) else {}
            status = mapping.get(str(raw.get("status") or ""))
            if not status:
                continue
            card = self.lanes.cards[key]
            was_running = card._running
            card.view.status = status
            card.view.elapsed = float(raw.get("elapsed", 0) or 0)
            if status == "running":
                self._stage_index = index
                card.set_view(card.view)
                if not was_running:
                    card.begin_run()
            else:
                card.set_view(card.view)
                if was_running and status in ("done", "failed", "aborted"):
                    self._end_stage(key)
        phase = str(state.get("phase") or "")
        if phase in ("succeeded", "failed", "aborted", "interrupted"):
            self._running = False
            self.input.set_running(False)
            self.title.capsule.live.setText(f"[{phase.upper()}]")

    def _background_project(self, root) -> None:
        try:
            target = from_canonical(str(root)).resolve()
        except Exception:
            target = Path(str(root)).resolve()
        if self.background is None:
            self.status_left.setText("后台管理器未就绪")
            return
        if target == self.engine_cwd and self.engine_busy():
            self.status_left.setText("当前项目正在运行，不能同时后台执行")
            return
        dialog = TextPromptDialog(self, "后台执行", f"{target.name} · 一句话需求")
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.text():
            return
        ok, message = self.background.start(target, dialog.text())
        self.status_left.setText(("后台已启动 · " if ok else "后台拒绝 · ") + message)
        if ok:
            self.switch_project(target)

    def engine_busy(self) -> bool:
        return INBOX.busy() or bool(self._pending) or runstore.workspace_busy(self.engine_cwd)

    def _finish_project_switch(self) -> bool:
        if self._next_engine is None or self.engine_busy():
            return False
        target, self._next_engine = self._next_engine, None
        return self._switch_engine(target)

    def _switch_engine(self, root) -> bool:
        try:
            target = from_canonical(str(root)).resolve()
        except (OSError, RuntimeError, ValueError):
            self.status_left.setText("无法打开该项目目录")
            return False
        if not target.is_dir():
            self.status_left.setText(f"目录不存在 · {target}")
            return False
        if target == self.engine_cwd:
            self._next_engine = None
            self.switch_project(target)
            return True
        if self.engine_switcher is None:
            self.status_left.setText("执行引擎切换不可用")
            return False
        if self.engine_busy():
            self._next_engine = target
            self.switch_project(target)
            if self.engine_cwd != target:
                self.status_left.setText(f"{self.engine_cwd.name} 正在执行，空闲后切换到 {target.name}")
            return self.engine_cwd == target
        if self.engine_switcher(target):
            self._next_engine = None
            self.engine_cwd = target
            self.switch_project(target)
            self.status_left.setText(f"执行项目已切换 · {target}")
            return True
        self.status_left.setText(f"暂时无法切换到 {target.name}，请稍后重试")
        return False

    def reset_session_view(self, *, drain: bool = True, preserve_gate: bool = False) -> None:
        self.current = None
        self._running = False
        self._stage_index = -1
        if not preserve_gate:
            self._pending = 0
            self.title.pending.set_count(0)
        self.title.capsule.run.clear()
        self.title.capsule.live.setText("")
        self.input.set_running(False)
        for card in self.lanes.cards.values():
            card.view.status = "idle"
            card.view.engine = self.slots[card.view.key][0]
            card.view.elapsed = 0.0
            card.view.chars = 0
            card.view.attempt = 0
            card.view.error = ""
            card.view.baton = False
            card.view.stamp = ""
            card.begin_run()
            card.finish_stage("")
            card.set_view(card.view)
        self.timeline.set_data([], 0)
        self.timeline.set_human([])
        self.board.set_cards([])
        if drain and self.bridge is not None:
            self.bridge.drain()

    def _projects(self) -> list[dict]:
        temp = Path(tempfile.gettempdir()).resolve()
        roots = {}
        rows = [{"name": root.name, "root_path": str(root)}
                for root in (self.cwd, self.engine_cwd)]
        registered = guard_bridge.registered_projects()
        rows.extend({"name": row.get("name"), "root_path": row.get("active_root"),
                     "registered": True}
                    for row in registered)
        rows.extend({"name": root.name, "root_path": str(root)}
                    for root in sorted(self._explicit_projects))
        if self.ledger is not None:
            try:
                rows.extend(self.ledger.list_projects())
            except Exception:
                pass
        for row in rows:
            if not row.get("root_path"):
                continue
            try:
                root = from_canonical(str(row["root_path"])).resolve()
                if not root.is_dir() or root in roots:
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            if ((root == temp or temp in root.parents) and not row.get("registered")
                    and root not in self._explicit_projects):
                continue
            roots[root] = {"name": row.get("name") or root.name, "root_path": str(root)}
        return list(roots.values())

    def open_palette(self) -> None:
        self._open_palette("all")

    def open_projects(self) -> None:
        self._open_palette("projects")

    def _open_palette(self, scope: str) -> None:
        if not self.isVisible():
            return
        if self._web_enabled:
            self._web.request_palette(scope)
            return
        if self.palette.isVisible():
            self.palette.close()
            return
        self.palette.open(self._palette_commands(scope))

    def open_candidates(self, shortcut=""):
        self.status_left.setText("旧版 PyQt 工作室弹窗已退役，请直接在画布左侧卡片与成品视口操作")

    def _palette_commands(self, scope: str = "all") -> list[Command]:
        projects = self._projects()
        choices = [Command("选择项目文件夹…", "", self._add_project)]
        for project in projects:
            raw, name = project["root_path"], project["name"]
            command = "当前执行项目" if Path(raw) == self.engine_cwd else "切换项目"
            choices.append(Command(f"{command} · {name}", raw,
                                   lambda raw=raw: self._switch_engine(raw)))
        if scope == "projects":
            return choices
        commands = [
            Command("成品", "运行候选与历史版本", self.open_candidates),
            Command("项目总览", "全部已接入项目", self._show_overview),
            Command("DAG 拆解…", "主指挥拆解并分派任务", self._prompt_dag),
            Command("Workspace Detox…", "扫描并归档过期产物", self._run_detox),
            Command("实验功能开关…", "feature_mirror", self._show_features),
            Command("手动创建检查点", "当前运行", self._manual_checkpoint),
        ]
        if self.package_commands is not None:
            commands.extend(self.package_commands())
        return commands + choices + [
            Command(f"后台执行 · {project['name']}", project["root_path"],
                    lambda root=project["root_path"]: self._background_project(root))
            for project in projects]

    def switch_project(self, root) -> None:
        try:
            target = from_canonical(str(root)).resolve()
        except Exception:
            target = Path(str(root)).resolve()
        if not target.is_dir():
            self.status_left.setText(f"目录不存在：{target}")
            return
        if target != self.cwd:
            self._pending_run_id = ""
            self._selected_cp = None
            self.right.rollback.setEnabled(False)
            self.reset_session_view(drain=False, preserve_gate=True)
        if self._next_engine is not None and self._next_engine != target:
            self._next_engine = None
        self.cwd = target
        self.current = None
        self.left.set_root(target)
        self.right.artifact.clear()
        self.right.diff.clear()
        self.right.caption.clear()
        if self.ledger is not None:
            try:
                self.project_id = self.ledger.upsert_project(
                    target.name, canonical_root(target))
            except Exception:
                pass
        view_only = target != self.engine_cwd
        self.title.set_project(target.name, view_only=view_only)
        self.setWindowTitle(f"nxs · {target.name}")
        self.status_left.setText(
            ("查看项目 · " if view_only else "执行项目 · ") + str(target))
        if not view_only and self._engine_run_id and INBOX.busy():
            self.open_run(self._engine_run_id)
        self.refresh_runs()
        buffered = self._bg_buffers.pop(target, None)
        if buffered:
            self._apply_bg_stream(target, buffered, self._bg_states.pop(target, {}))

    def _add_project(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "接入项目", str(self.cwd))
        if not chosen:
            return
        root = Path(chosen).resolve()
        self._explicit_projects.add(root)
        if self.ledger is not None:
            try:
                self.ledger.upsert_project(root.name, canonical_root(root))
            except Exception:
                pass
        self._switch_engine(root)

    def _show_overview(self) -> None:
        dialog = ProjectOverviewDialog(self, self._projects())
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_root:
            self._switch_engine(dialog.selected_root)

    def _prompt_dag(self) -> None:
        if self.cwd.resolve() != self.engine_cwd.resolve():
            self.status_left.setText("请先返回执行项目再拆 DAG")
            return
        dialog = TextPromptDialog(self, "DAG 拆解", "一句话需求")
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.text():
            self.toggle_board(True)
            self._submit(f"/dag {dialog.text()}")

    def _run_detox(self) -> None:
        from nexus_core import detox
        items = detox.scan(self.cwd, older_than_days=30)
        if not items:
            self.status_left.setText("没有超过 30 天的运行产物")
            return
        dialog = DetoxDialog(self, items)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            batch = detox.purge(self.cwd, [item.path for item in items])
            self.status_left.setText(
                f"已归档 {len(items)} 项到 .nexus/trash/{batch}")

    def _show_features(self) -> None:
        from nexus_core.features import FeatureStore
        store = FeatureStore(self.cwd, self.project_id, self.ledger)
        FeaturesDialog(self, store).exec()

    def _manual_checkpoint(self) -> None:
        if self.current is None:
            self.status_left.setText("没有可创建检查点的运行")
            return
        try:
            from checkpoints import create_checkpoint
            manifest = create_checkpoint(self.cwd, self.current.path, "MANUAL")
            self.status_left.setText(
                f"已创建检查点 {Path(manifest.checkpoint_dir).name}")
        except Exception as exc:
            self.status_left.setText(f"检查点失败：{exc}")

    def _refresh_dag_cards(self) -> None:
        try:
            from nexus_core import dag_engine
            cards = dag_engine.load_cards(self.cwd)
        except (OSError, ValueError, dag_engine.DagError) as exc:
            if self._board:
                self.status_left.setText(f"任务卡读取失败：{exc}")
            cards = []
        groups = {}
        for card in cards:
            groups.setdefault(card.workflow_id, []).append(card)
        self._dag_catalog = [
            {"id": group, "title": f"{MODES.get(items[0].mode, '旧任务卡')} · {items[0].title}"}
            for group, items in sorted(groups.items(), reverse=True)
        ]
        latest = (self.cwd, self._dag_catalog[0]["id"] if self._dag_catalog else "")
        if latest != self._dag_latest or self._dag_selected not in groups:
            self._dag_latest = latest
            self._dag_selected = latest[1]
        self.board.set_cards(groups.get(self._dag_selected, []))

    def _select_dag_batch(self, batch_id: str) -> None:
        if any(batch["id"] == batch_id for batch in self._dag_catalog):
            self._dag_selected = batch_id
            self._refresh_dag_cards()

    def _refresh_shadow(self) -> None:
        try:
            from nexus_core import shadow_watcher
            records = list(reversed(shadow_watcher.recent_changes(self.cwd, 16)))
        except Exception:
            records = []
        self.timeline.set_human(records)
        if self._web_enabled:
            self.timeline.hide()

    def _show_dag_card(self, card_id: str) -> None:
        card = self.board.card(card_id)
        if card is None:
            return
        if card.run_id and not card.artifact:
            self.open_run(card.run_id)
            if self.current is not None and self.current.run_id == card.run_id:
                self.toggle_board(False)
            return
        text = (f"# {card.title}\n\n{card.goal}\n\n"
                f"验收：{card.acceptance or '—'}\n"
                f"测试：{card.test_commands or '—'}\n"
                f"状态：{STATUS_LABELS.get(card.status, card.status)}\n{card.detail}")
        if (artifact := card.artifact_path(self.cwd)) and artifact.is_file():
            text += "\n\n" + self._preview(artifact)
        self.right.show_text(text, caption=f"{card.id} · {card.status}", tab=0)
        if not self._right_open:
            self.toggle_right()

    def _human_selected(self, index: int) -> None:
        if not 0 <= index < len(self.timeline.human):
            return
        record = self.timeline.human[index]
        try:
            from nexus_core import shadow_watcher
            text = shadow_watcher.diff_record(self.cwd, record)
        except Exception:
            text = ""
        caption = (f"人类手改 · {record.get('count', 0)} 文件 · "
                   f"{record.get('ts', '')}")
        self.right.show_text(text or "（没有可展示的差异）", caption=caption, tab=1)
        if not self._right_open:
            self.toggle_right()

    def export_report(self) -> None:
        if not self.current:
            QMessageBox.information(self, "导出", "还没有可导出的运行")
            return
        text = runstore.export_markdown(self.current)
        target, _ = QFileDialog.getSaveFileName(
            self, "导出复盘报告", str(self.current.path / "report.md"),
            "Markdown (*.md);;JSON (*.json)")
        if not target:
            return
        try:
            if target.lower().endswith(".json"):
                import json
                info = self.current
                payload = {
                    "run_id": info.run_id, "requirement": info.requirement,
                    "phase": info.phase, "result_status": info.result_status,
                    "total_seconds": info.total_seconds, "repair_round": info.repair_round,
                    "stages": {k: vars(v) for k, v in info.stages.items()},
                    "checkpoints": [{"index": c.index, "kind": c.kind,
                                     "files": c.files, "diff_lines": c.diff_lines}
                                    for c in info.checkpoints],
                }
                Path(target).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
            else:
                Path(target).write_text(text, encoding="utf-8")
            self.status_left.setText(f"已导出 {target}")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def open_settings(self) -> None:
        if self._web_enabled:
            self._web.request_settings()
        else:
            SettingsDialog(self).exec()

    def engine_routes(self) -> list[dict]:
        roles = [(stage["key"], stage["name"]) for stage in STAGES]
        roles.append(("assistant", "助理"))
        unlocked = engine_settings.allow_uncontained(self.args)
        return [{"key": key, "name": name, "current": self.slots.get(key, ["codex"])[0],
                 "fallback": self.slots.get(key, [])[1:],
                 "allowUncontained": unlocked,
                 "writeRestricted": not engine_settings.can_select("worker", self.slots.get(key, ["codex"])[0], self.args),
                 "options": [{"id": name, "label": label,
                              "enabled": engine_settings.can_select(key, name, self.args)}
                             for name, label in engine_settings.ENGINE_LABELS.items()
                             if not name.startswith("gemini-") or name in self.slots.get(key, [])],
                 } for key, name in roles]

    def set_allow_uncontained_worker(self, enabled: bool) -> str:
        flag = bool(enabled)
        if self._demo:
            try:
                setattr(self.args, "allow_uncontained_worker", flag)
            except (AttributeError, TypeError):
                pass
        elif not engine_settings.set_allow_uncontained(flag, self.args):
            return "保存失败，请重试"
        if not flag and self.slots.get("worker", ["codex"])[0] != "codex":
            self.select_engine("worker", "codex")
        self.status_left.setText("已解锁非沙箱执行者（Claude / Gemini / AGY / Pi）" if flag else "已恢复执行者仅限 Codex 沙箱")
        return ""

    def select_engine(self, role: str, engine: str) -> str:
        self.slots.setdefault("assistant", ["codex"])
        if role not in self.slots or not engine_settings.can_select(role, engine, self.args):
            return "当前角色无法使用该引擎"
        if self.slots[role][0] == engine:
            return ""
        if not self._demo and not engine_settings.save(role, engine):
            return "保存失败，请重试"

        self.slots[role] = engine_settings.replace_primary(self.slots[role], engine)
        if self.surface is not None:
            self.surface.engines = tuple(self.slots[stage["key"]][0] for stage in STAGES)
        card = self.lanes.cards.get(role)
        if card is not None and (card.view.status == "idle" or not (self.current and role in self.current.engines)):
            card.view.engine = engine
            card.set_view(card.view)
        name = card.view.name if card is not None else "助理"
        self.status_left.setText(f"{name}已切换为 {engine_settings.ENGINE_LABELS[engine]}")
        return ""

    def set_tray_available(self, available: bool) -> None:
        self._tray_available = bool(available)

    def set_supervisor(self, supervisor) -> None:
        self.supervisor = supervisor

    def force_close(self) -> None:
        self._force_close = True
        self.close()

    def closeEvent(self, event):
        self.palette.close()
        if self._force_close or not self._tray_available:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            event.accept()
            return
        # 关闭只隐藏；后台引擎与队列继续运行。
        self.hide()
        event.ignore()
        self.hidden_to_tray.emit()


class RollbackDialog(WorkspacePage):
    """高风险签署：先看清单，再长按确认。"""

    def __init__(self, parent, checkpoint, changes):
        super().__init__(parent)
        self.setWindowTitle("回滚检查点")
        self.setFixedWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(10)

        title = QLabel(f"回滚到检查点 {checkpoint.index:02d}")
        title.setFont(display_font(22))
        layout.addWidget(title)
        meta = QLabel(f"{checkpoint.kind} · {checkpoint.path}")
        meta.setFont(mono_font(TYPE.micro))
        layout.addWidget(meta)
        layout.addWidget(Hairline())

        warning = QLabel(
            "将把工作区恢复到该检查点。回滚前 nxs 会生成恢复点，"
            "但仍请确认没有需要保留的新改动。")
        warning.setWordWrap(True)
        warning.setFont(ui_font(TYPE.body))
        layout.addWidget(warning)

        listing = QPlainTextEdit()
        listing.setReadOnly(True)
        listing.setFont(mono_font(TYPE.mono_small))
        listing.setMinimumHeight(160)
        lines = [f"{status:<12} {path}" for path, status in changes[:200]]
        if len(changes) > 200:
            lines.append(f"… 其余 {len(changes) - 200} 项")
        listing.setPlainText("\n".join(lines) or "（没有需要恢复的差异）")
        layout.addWidget(listing, 1)

        note = QLabel("按住下方按钮 0.8 秒完成签署")
        note.setFont(mono_font(TYPE.micro))
        layout.addWidget(note)

        self.hold = HoldButton("长按 0.8s 回滚")
        self.hold.confirmed.connect(self.accept)
        layout.addWidget(self.hold)

        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)


class SettingsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumWidth(500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(12)

        title = QLabel("引擎分配")
        title.setFont(display_font(20))
        layout.addWidget(title)
        self.buttons = {}
        for route in parent.engine_routes():
            layout.addWidget(Hairline())
            row = QHBoxLayout()
            name = QLabel(route["name"])
            name.setMinimumWidth(65)
            row.addWidget(name)
            for option in route["options"]:
                button = QPushButton(option["label"])
                button.setCheckable(True)
                button.setChecked(option["id"] == route["current"])
                button.setEnabled(option["enabled"])
                if not option["enabled"] and route["key"] == "worker":
                    button.setToolTip("写入项目需要通过隔离校验，目前仅 Codex 已通过")
                button.setAutoDefault(False)
                key, engine = route["key"], option["id"]
                button.clicked.connect(lambda _, key=key, engine=engine: self.choose(key, engine))
                self.buttons[key, engine] = button
                row.addWidget(button)
            layout.addLayout(row)

        buttons = QHBoxLayout()
        self.note = QLabel("点选即保存 · 在运行的阶段继续使用原引擎")
        buttons.addWidget(self.note, 1)
        close = QPushButton("完成")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        p = theme.current()
        self.setStyleSheet(f"SettingsDialog {{ background: {p.bg}; }}"
                           f"QPushButton:checked {{ background: {p.ink}; color: {p.bg}; }}")

    def choose(self, key: str, engine: str) -> None:
        parent = self.parent()
        error = parent.select_engine(key, engine)
        self.note.setText(error or f"已使用 {engine_settings.ENGINE_LABELS[engine]}")
        for (role, candidate), button in self.buttons.items():
            if role == key:
                button.setChecked(candidate == parent.slots[key][0])
