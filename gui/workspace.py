"""Present project tools as pages of the frameless desktop window."""
from __future__ import annotations

from PyQt6.QtCore import QEventLoop, QProcess, Qt, QTimer
from PyQt6.QtGui import QShortcut, QKeySequence
from PyQt6.QtWidgets import (
    QComboBox, QTreeView, QListWidget, QListWidgetItem, QSplitter, QInputDialog, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QStackedWidget, QVBoxLayout, QWidget, QTabWidget, QFormLayout,
)

from gui import theme


def button(text, callback, kind=""):
    item = QPushButton(text)
    item.setProperty("kind", kind)
    item.clicked.connect(lambda _=False: callback())
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    return item


def section(text):
    title = QLabel(text)
    title.setObjectName("section")
    return title


class Sections(QTabWidget):
    """Group a long editor without replacing or copying the controls."""
    def add(self, title, *, form=False):
        pane = QWidget()
        pane.setObjectName("sectionBody")
        content = QFormLayout(pane) if form else QVBoxLayout(pane)
        content.setSpacing(12)
        content.setContentsMargins(8, 20, 8, 12)
        if form:
            content.setFormAlignment(Qt.AlignmentFlag.AlignTop)
            content.setHorizontalSpacing(24)
            content.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(pane)
        self.addTab(scroll, title)
        return content


class WorkspacePage(QDialog):
    """Keep the existing accept/reject contracts and support standalone fallback."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.owner = parent
        self.shell = getattr(parent, "shell", None)

    def done(self, result):
        for process in self.findChildren(QProcess):
            if process is not getattr(self, "probe", None) and process.state() != QProcess.ProcessState.NotRunning:
                if hasattr(self, "status"):
                    self.status.setText("正在处理，请等待完成后再离开。")
                return
        super().done(result)

    def exec(self):
        if self.shell is None or not self.shell.main._web_enabled:
            return super().exec()
        return self.shell.run(self)


class Prompt(WorkspacePage):
    @classmethod
    def ask(cls, owner, title, caption, field, value):
        page = cls(owner)
        page.setWindowTitle(title)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        label = QLabel(caption)
        label.setObjectName("fieldLabel")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setBuddy(field)
        field.setAccessibleName(caption)
        layout.addWidget(label)
        layout.addWidget(field)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Ok).setText("确认")
        actions.button(QDialogButtonBox.StandardButton.Ok).setProperty("kind", "primary")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        actions.accepted.connect(page.accept)
        actions.rejected.connect(page.reject)
        layout.addSpacing(4)
        layout.addWidget(actions)
        if isinstance(field, QLineEdit):
            field.returnPressed.connect(page.accept)
        QTimer.singleShot(0, field.setFocus)
        accepted = bool(page.exec())
        return value(), accepted

    @classmethod
    def getText(cls, parent, title, label, text=""):
        if getattr(parent, "shell", None) is None:
            return QInputDialog.getText(parent, title, label, text=text)
        field = QLineEdit(text)
        return cls.ask(parent, title, label, field, field.text)

    @classmethod
    def getMultiLineText(cls, parent, title, label, text=""):
        if getattr(parent, "shell", None) is None:
            return QInputDialog.getMultiLineText(parent, title, label, text)
        field = QPlainTextEdit(text)
        field.setMinimumHeight(160)
        return cls.ask(parent, title, label, field, field.toPlainText)

    @classmethod
    def getItem(cls, parent, title, label, items, current=0, editable=True):
        if getattr(parent, "shell", None) is None:
            return QInputDialog.getItem(parent, title, label, items, current, editable)
        field = QComboBox()
        field.addItems(items)
        field.setEditable(editable)
        field.setCurrentIndex(current)
        return cls.ask(parent, title, label, field, field.currentText)

    @classmethod
    def getInt(cls, parent, title, label, value, minimum, maximum):
        if getattr(parent, "shell", None) is None:
            return QInputDialog.getInt(parent, title, label, value, minimum, maximum)
        field = QSpinBox()
        field.setRange(minimum, maximum)
        field.setValue(value)
        return cls.ask(parent, title, label, field, field.value)


class Header(QFrame):
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().toggle_max()


class Workspace(QFrame):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setObjectName("workspace")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.pages = []
        self.studio = None
        self.links = {}
        self.focus_mode = False
        self.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.header = Header()
        self.header.setObjectName("header")
        self.header.setFixedHeight(54)
        top = QHBoxLayout(self.header)
        top.setContentsMargins(18, 9, 14, 9)
        top.setSpacing(6)
        self.back = button("‹  返回", self.pop)
        top.addWidget(self.back)
        self.title = QLabel()
        self.title.setObjectName("heading")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        top.addSpacing(10)
        top.addWidget(self.title, 1)
        for title, callback, tip in (("◐", main.toggle_theme, "切换配色"), ("−", main.showMinimized, "最小化"),
                                     ("□", main.toggle_max, "最大化或还原"), ("×", main.close, "关闭窗口")):
            action = button(title, callback, "icon")
            action.setAccessibleName(tip)
            action.setToolTip(tip)
            top.addWidget(action)
        layout.addWidget(self.header)
        body = QHBoxLayout()
        body.setSpacing(0)
        layout.addLayout(body, 1)
        self.rail = QFrame()
        self.rail.setObjectName("rail")
        self.rail.setFixedWidth(204)
        nav = QVBoxLayout(self.rail)
        nav.setContentsMargins(12, 14, 12, 14)
        nav.setSpacing(4)
        for title, key in (
            ("创作", ""), ("成品预览", "preview"), ("产品蓝图", "edit_blueprint"),
            ("版本画布", "open_canvas"), ("体验与偏好", "decisions"),
            ("研发", ""), ("授权与预算", "open_runtime"), ("打包管理", "package_console"),
            ("耐力测试", "exam"), ("绘画盲评", "painting_review"),
        ):
            if not key:
                group = QLabel(title)
                group.setObjectName("category")
                nav.addWidget(group)
                continue
            link = button(title, lambda key=key: self.navigate(key), "nav")
            link.setCheckable(True)
            self.links[key] = link
            nav.addWidget(link)
        nav.addStretch()
        self.exit = button("←  回到工作台", self.leave, "nav")
        nav.addWidget(self.exit)
        body.addWidget(self.rail)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.escape = QShortcut(QKeySequence("Esc"), self)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.activated.connect(self.pop)
        self.apply_theme()

    def apply_theme(self):
        self.setStyleSheet(styles(theme.is_dark()))

    def present(self, studio):
        self.studio = studio
        studio.finished.connect(lambda _: self.finish(studio))
        self.push(studio)

    def resources(self, artifacts):
        if self.pages:
            return
        page = Resources(self.main, artifacts)
        page.finished.connect(lambda _: self.finish(page))
        self.push(page)

    def navigate(self, key):
        if not self.studio or self.studio.recording is not None or len(self.pages) > 2:
            self.sync()
            return
        if self.current == key:
            self.sync()
            return
        studio = self.studio
        if len(self.pages) == 2:
            previous = self.pages[-1]
            previous.reject()
            if previous in self.pages:
                self.sync()
                return

        def switch():
            if self.studio is studio and self.pages == [studio] and key != "preview":
                getattr(studio, key)()
        QTimer.singleShot(0, switch)

    def leave(self):
        if len(self.pages) > 1:
            previous = self.pages[-1]
            previous.reject()
            if previous in self.pages:
                return
            QTimer.singleShot(0, self.leave)
        elif self.pages:
            self.pop()

    def pop(self):
        if self.focus_mode:
            self.focus_preview(False)
        elif self.pages:
            self.pages[-1].reject()

    def focus_preview(self, enabled):
        self.focus_mode = enabled
        self.sync()

    def sync(self):
        page = self.pages[-1]
        focus = self.focus_mode and page is self.studio
        self.header.setVisible(not focus)
        self.rail.setVisible(bool(self.studio) and not focus)
        self.back.setText("‹  工作台" if len(self.pages) == 1 else "‹  返回")
        self.title.setText("成品预览" if page is self.studio else page.windowTitle())
        self.current = {
            "CandidateStudio": "preview", "BlueprintDialog": "edit_blueprint",
            "VersionCanvas": "open_canvas", "Decisions": "decisions", "RuntimeDialog": "open_runtime",
            "WindowsPackageDialog": "package_console", "ExamDialog": "exam", "PaintingReview": "painting_review",
        }.get(type(page).__name__)
        if self.studio:
            unlocked = len(self.pages) < 3 and self.current is not None and self.studio.recording is None
            self.exit.setEnabled(unlocked)
            for key, link in self.links.items():
                link.setChecked(key == self.current)
                link.setEnabled(unlocked and (key == "preview" or not self.studio.demo))

    def push(self, page):
        if not self.pages:
            self.main.stack.setEnabled(False)
            self.main._palette_shortcut.setEnabled(False)
            self.setGeometry(self.main.rect())
            self.show()
            self.raise_()
            self.main._layout_overlays()
        self.pages.append(page)
        frame = QWidget()
        frame.setObjectName("surface")
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(20, 20, 20, 20)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner.addWidget(scroll)
        page.setParent(scroll, Qt.WindowType.Widget)
        page.setStyleSheet("")
        page.setObjectName("sheet")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        if page.layout():
            page.layout().setContentsMargins(20, 20, 20, 20)
            page.layout().setSpacing(12)
        if page.maximumWidth() < 1000:
            scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if isinstance(page, Prompt):
            page.setMaximumSize(640, 360)
            scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if page is self.studio:
            # Chromium updates the viewport hint after every navigation. Let the
            # layout shrink it again when returning to a smaller desktop window.
            from PyQt6.QtWidgets import QSizePolicy
            page.view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        scroll.setWidget(page)
        self.stack.addWidget(frame)
        self.stack.setCurrentWidget(frame)
        self.sync()
        page.show()
        page.setFocus()

    def finish(self, page):
        if not self.pages or self.pages[-1] is not page:
            return
        frame = self.stack.currentWidget()
        self.pages.pop()
        self.stack.removeWidget(frame)
        if page is self.studio or isinstance(page, Resources):
            frame.deleteLater()
        else:
            page._frame = frame
        if self.pages:
            self.stack.setCurrentIndex(len(self.pages) - 1)
            self.sync()
            self.pages[-1].setFocus()
        else:
            self.hide()
            self.studio = None
            self.focus_mode = False
            self.main.stack.setEnabled(True)
            self.main._palette_shortcut.setEnabled(True)
            self.main.stack.currentWidget().setFocus()
            self.main._web.publish_stream()

    def run(self, page):
        loop = QEventLoop()
        def completed(result):
            self.finish(page)
            loop.exit(result)
        page.finished.connect(completed)
        self.push(page)
        try:
            return loop.exec()
        finally:
            page.finished.disconnect(completed)
            self.finish(page)
            page._frame.deleteLater()

def styles(dark):
    canvas, paper, paper2, ink, muted, line, strong, tint, accent, accent_hover, field, primary_bg, primary_hover = (
        ("#0d0f15", "#151822", "#1b1f2e", "#eef1fa", "#8891ad", "#252a3d", "#39415c",
         "#232a47", "#95a2ff", "#acb7ff", "#10131c", "#eef1fa", "#ffffff")
        if dark else
        ("#f6f6f4", "#ffffff", "#f9f9fb", "#14151a", "#666b7d", "#e5e7ef", "#cfd4e3",
         "#eef0ff", "#3f4cc2", "#333fa8", "#f7f8fb", "#14151a", "#2a2d3a")
    )
    primary_ink = "#0d0f15" if dark else "#ffffff"
    return f"""
    QFrame#workspace, QWidget#surface, QScrollArea {{ background: {canvas}; border: none; }}
    QFrame#rail, QFrame#header, QDialog#sheet {{ background: {paper}; border: 1px solid {line}; }}
    QFrame#rail {{ border-top: none; border-bottom: none; border-left: none; background: {paper2}; }}
    QFrame#header {{ border-top: none; border-left: none; border-right: none; }}
    QDialog#sheet {{ border-radius: 16px; }}
    QWidget {{ color: {ink}; font-family: "Inter", "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; }}
    QLabel {{ background: transparent; border: none; }}
    QLabel#heading {{ font-weight: 700; font-size: 16px; color: {ink}; letter-spacing: -0.2px; }}
    QLabel#bannerTitle {{ font-size: 18px; font-weight: 700; color: {ink}; padding-left: 8px; }}
    QLabel#bannerDetail {{ font-size: 12.5px; color: {muted}; padding-left: 8px; }}
    QLabel#category {{ color: {muted}; font-size: 11px; font-weight: 700; padding: 14px 12px 6px; }}
    QLabel#section {{ color: {ink}; font-size: 14.5px; font-weight: 700; padding: 6px 0 4px; }}
    QPushButton, QToolButton {{
        color: {ink}; background: {paper}; border: 1px solid {line};
        padding: 7px 14px; border-radius: 10px; min-height: 20px; font-weight: 500;
    }}
    QPushButton[kind="nav"] {{
        text-align: left; padding: 9px 12px; border: 1px solid transparent;
        border-radius: 10px; background: transparent; color: {muted}; font-weight: 500;
    }}
    QPushButton[kind="icon"] {{
        border: 1px solid transparent; background: transparent; font-size: 15px;
        min-width: 28px; min-height: 28px; padding: 2px 6px; border-radius: 8px; color: {muted};
    }}
    QPushButton:hover, QToolButton:hover {{ background: {paper2}; color: {ink}; border-color: {strong}; }}
    QPushButton[kind="icon"]:hover {{ background: {tint}; color: {accent}; border-color: transparent; }}
    QPushButton[kind="nav"]:hover {{ background: {paper}; color: {ink}; border-color: {line}; }}
    QPushButton:checked, QPushButton[kind="nav"]:checked {{
        background: {tint}; color: {accent}; border-color: transparent; font-weight: 700;
    }}
    QPushButton[kind="primary"], QPushButton[variant="inverse"] {{
        color: {primary_ink}; background: {primary_bg}; border-color: {primary_bg};
        font-weight: 600; padding: 7px 16px; border-radius: 10px;
    }}
    QPushButton[kind="primary"]:hover, QPushButton[variant="inverse"]:hover {{
        background: {primary_hover}; border-color: {primary_hover}; color: {primary_ink};
    }}
    QPlainTextEdit, QTextEdit, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTreeView, QListView, QTableView {{
        background: {field}; color: {ink}; border: 1px solid {line}; padding: 8px 11px; border-radius: 10px;
        selection-color: #ffffff; selection-background-color: {accent};
    }}
    QSpinBox, QDoubleSpinBox, QComboBox, QLineEdit {{ min-height: 22px; }}
    QTreeView::item, QListView::item {{ padding: 8px 10px; border-radius: 8px; }}
    QTreeView::item:hover, QListView::item:hover {{ background: {paper2}; }}
    QTreeView::item:selected, QListView::item:selected {{ background: {tint}; color: {accent}; font-weight: 600; }}
    QWidget#sectionBody, QTabWidget::pane {{ background: {paper}; border: 1px solid {line}; border-radius: 14px; padding: 4px; }}
    QTabWidget::tab-bar {{ left: 2px; }}
    QTabBar::tab {{
        background: transparent; color: {muted}; padding: 8px 16px; margin-right: 4px; margin-bottom: 8px;
        border: 1px solid transparent; border-radius: 999px; font-weight: 500;
        font-family: "Inter", "Microsoft YaHei UI", "Segoe UI"; font-size: 13px;
    }}
    QTabBar::tab:selected {{ background: {tint}; color: {accent}; border-color: transparent; font-weight: 700; }}
    QTabBar::tab:hover:!selected {{ background: {paper2}; color: {ink}; }}
    QGroupBox {{
        border: 1px solid {line}; border-radius: 14px; background: {paper};
        padding: 20px 14px 14px; margin-top: 16px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin; left: 16px; padding: 0 8px; color: {ink};
        font-weight: 700; font-size: 12.5px;
    }}
    QCheckBox {{ spacing: 8px; padding: 5px 0; background: transparent; }}
    QCheckBox::indicator {{ width: 16px; height: 16px; border: 1.5px solid {strong}; border-radius: 5px; background: {paper}; }}
    QCheckBox::indicator:checked {{ background: {accent}; border: 3px solid {tint}; width: 12px; height: 12px; }}
    QCheckBox::indicator:disabled {{ border-color: {line}; }}
    QCheckBox:disabled {{ color: {muted}; }}
    QCheckBox:hover, QCheckBox:focus {{ color: {accent}; }}
    QWidget#fieldGroup, QFrame#banner, QSplitter, QWidget#history {{ background: transparent; }}
    QComboBox::drop-down {{ width: 26px; border: none; }}
    QLabel#fieldLabel {{ font-weight: 600; font-size: 12.5px; color: {ink}; }}
    QWidget#sectionBody QLineEdit, QWidget#sectionBody QComboBox, QWidget#sectionBody QSpinBox {{ padding: 9px 12px; }}
    QHeaderView::section {{
        background: {paper2}; color: {muted}; font-weight: 600; font-size: 12px;
        padding: 9px 12px; border: 0; border-bottom: 1px solid {line};
    }}
    QAbstractScrollArea::corner {{ background: {paper}; }}
    QPushButton[kind="nav"]:disabled {{ background: transparent; border-color: transparent; }}
    QSplitter::handle {{ background: {line}; width: 2px; }}
    QPushButton:focus, QPlainTextEdit:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QListView:focus {{
        border: 1.5px solid {accent};
    }}
    QPushButton:disabled, QPushButton[kind="primary"]:disabled, QComboBox:disabled, QLineEdit:disabled {{
        color: {muted}; background: {canvas}; border-color: {line};
    }}
    QScrollBar:vertical {{ background: transparent; width: 7px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {strong}; border-radius: 3.5px; min-height: 28px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: {strong}; border-radius: 3.5px; min-width: 28px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    """

class Resources(WorkspacePage):
    """Explore the current project without shrinking the task canvas."""
    def __init__(self, main, artifacts):
        super().__init__(main)
        self.setWindowTitle("项目资料  /  " + main.cwd.name)
        layout = QVBoxLayout(self)
        tabs = Sections()
        layout.addWidget(tabs)
        library = tabs.add("文件与历史")
        output = tabs.add("产物与差异")
        panes = QSplitter()
        library.addWidget(panes, 1)
        tree = QTreeView()
        tree.setAccessibleName("项目文件")
        tree.setModel(main.left.model)
        tree.setRootIndex(main.left.tree.rootIndex())
        tree.setHeaderHidden(True)
        for i in range(1, 4):
            tree.hideColumn(i)
        panes.addWidget(tree)
        history = QWidget()
        history.setObjectName("history")
        right = QVBoxLayout(history)
        right.setContentsMargins(16, 0, 0, 0)
        right.addWidget(section("运行历史"))
        search = QLineEdit()
        search.setPlaceholderText("搜索任务或运行编号")
        search.setAccessibleName("筛选运行历史")
        right.addWidget(search)
        runs = QListWidget()
        runs.setAccessibleName("运行历史")
        self.root = main.cwd
        for index in range(main.left.history.count()):
            old = main.left.history.item(index)
            item = QListWidgetItem(old)
            item.setText((old.toolTip() or "未命名任务")[:100] + "\n" + old.text())
            runs.addItem(item)
        right.addWidget(runs, 1)
        empty = QLabel("还没有运行记录")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setVisible(not runs.count())
        runs.setVisible(bool(runs.count()))
        right.addWidget(empty, 1)
        view = button("查看任务", lambda: self.open_run(runs.currentItem()), "primary")
        view.setEnabled(False)
        right.addWidget(view, 0, Qt.AlignmentFlag.AlignRight)
        runs.currentItemChanged.connect(lambda current, _: view.setEnabled(current is not None))
        runs.itemDoubleClicked.connect(self.open_run)

        def filter_runs(text):
            matches = 0
            for i in range(runs.count()):
                item = runs.item(i)
                match = text.casefold() in item.text().casefold()
                item.setHidden(not match)
                matches += int(match)
            runs.setCurrentRow(-1)
            empty.setText("没有匹配的任务" if text else "还没有运行记录")
            runs.setVisible(bool(matches))
            empty.setVisible(not matches)
        search.textChanged.connect(filter_runs)
        panes.addWidget(history)
        panes.setSizes([480, 640])
        self.sources = QComboBox()
        self.sources.setAccessibleName("查看内容")
        for stage in main.lanes.cards.values():
            self.sources.addItem(stage.view.name + "  /  产物", stage.view.key)
        self.sources.addItem("运行差异", "run")
        self.sources.addItem("检查点差异", "checkpoint")
        self.sources.addItem("当前所选内容", "selection")
        output.addWidget(self.sources)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("暂无可查看的内容")
        output.addWidget(self.details, 1)
        self.checkpoint = main._selected_cp
        self.restore = button("查看回滚清单", self.rollback)
        output.addWidget(self.restore, 0, Qt.AlignmentFlag.AlignRight)
        self.sources.currentIndexChanged.connect(self.refresh)
        if main.right.tabs.currentIndex() == 1 and main.right.diff.toPlainText():
            self.sources.setCurrentIndex(self.sources.findData("checkpoint"))
        elif main.right.artifact.toPlainText():
            self.sources.setCurrentIndex(self.sources.findData("selection"))
        self.refresh()
        tabs.setCurrentIndex(int(artifacts))

    def open_run(self, item):
        if item and self.owner.cwd == self.root:
            self.owner.open_run(item.data(Qt.ItemDataRole.UserRole))
            self.accept()
            self.owner._web.page().runJavaScript("document.querySelector('[data-action=single]').click()")

    def refresh(self):
        main = self.owner
        source = self.sources.currentData()
        self.restore.setVisible(source == "checkpoint")
        self.restore.setEnabled(self.checkpoint is not None and main.right.rollback.isEnabled())
        if main.cwd != self.root:
            self.reject()
            return
        if source == "checkpoint":
            text = main.right.diff.toPlainText()
        elif source == "selection":
            text = main.right.artifact.toPlainText()
        elif source == "run":
            text = main._web._bridge.inspect(next(iter(main.lanes.cards)), "diff")
        else:
            text = main._web._bridge.inspect(source, "artifact")
        self.details.setPlainText(text)

    def rollback(self):
        main = self.owner
        if main.cwd == self.root and self.checkpoint is main._selected_cp and main.right.rollback.isEnabled():
            main._confirm_rollback()
            self.refresh()
