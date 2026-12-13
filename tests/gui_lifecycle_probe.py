# -*- coding: utf-8 -*-
"""在独立进程里验证 GUI 生命周期，避免 Qt 状态污染主测试进程。"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

app = QApplication([])
from gui import theme
from gui.quit_dialog import QuitDialog
from gui.single_instance import InstanceServer
from gui.tokens import stylesheet
from gui.tray import _icon
from gui.window import MainWindow

app.setStyleSheet(stylesheet(theme.current(), theme.families()))


def check_tray() -> None:
    for state in ("idle", "running", "gate"):
        assert not _icon(state).isNull(), state


def check_quit_dialog() -> None:
    for key, expected in ((Qt.Key.Key_Return, QuitDialog.DialogCode.Accepted),
                          (Qt.Key.Key_Escape, QuitDialog.DialogCode.Rejected)):
        dialog = QuitDialog(None, [{"name": "demo", "state": "running",
                                    "run_id": "run-1"}])
        dialog.show()
        QTest.keyClick(dialog, key)
        assert dialog.result() == expected, (key, dialog.result())
        dialog.deleteLater()
        app.processEvents()


def check_window() -> None:
    from nexus_core.dag_engine import TaskCard

    tmp = tempfile.TemporaryDirectory()
    window = MainWindow(Path(tmp.name),
                        {"strategist": ["agy"], "commander": ["claude"],
                         "worker": ["codex"]},
                        argparse.Namespace(fast=False))
    window.set_tray_available(True)
    window.show()
    app.processEvents()
    window.setFocus()

    # Phase 3: zero-occupancy, palette, DAG, shadow ticks, view switch
    assert not window._left_open and not window.left.isVisible()
    assert not window._right_open and not window.right.isVisible()
    window.toggle_left()
    assert window._left_open and window.left.isVisible()
    window.toggle_right()
    assert window._right_open and window.right.isVisible()
    window.open_palette()
    assert window.palette.isVisible()
    window.palette.close()
    window.board.set_cards([TaskCard(id="T1", title="a", goal="do a",
                                     status="running")])
    assert window.board.card("T1").status == "running"
    window.timeline.set_human([{"count": 2, "ts": "t", "commit": "c"}])
    assert window.timeline.human
    other = tempfile.TemporaryDirectory()
    window.switch_project(other.name)
    assert window.cwd == Path(other.name).resolve()
    other.cleanup()

    engine_target = tempfile.TemporaryDirectory()
    window.set_engine_switcher(lambda target: True)
    window._switch_engine(engine_target.name)
    assert window.engine_cwd == Path(engine_target.name).resolve()
    assert window.cwd == Path(engine_target.name).resolve()

    from gui.editor import INBOX
    from unittest.mock import patch

    old_root = window.engine_cwd
    another = Path(tmp.name).resolve()
    with patch("guard_bridge.registered_projects", return_value=[
        {"name": "已登记项目", "active_root": str(another)},
    ]):
        choices = window._palette_commands("projects")
        assert any(item.title == "切换项目 · 已登记项目" for item in choices)
        assert all("后台执行" not in item.title for item in choices)

    try:
        switches = []
        window.set_engine_switcher(lambda target: switches.append(target) or True)
        INBOX.submit("keep the old task")
        assert not window._switch_engine(another)
        assert window.cwd == another and window.engine_cwd == old_root
        assert not switches
        assert INBOX.read_line().text == "keep the old task"
        window._on_input_waiting()
        assert not switches
        INBOX.eof()
        assert INBOX.read_line().eof
        window._on_input_waiting()
        assert switches == [another] and window.engine_cwd == another
    finally:
        INBOX.reset()

    hidden = []
    window.hidden_to_tray.connect(lambda: hidden.append(True))
    window.close()
    app.processEvents()
    assert hidden and not window.isVisible()
    window.deleteLater()
    app.processEvents()
    engine_target.cleanup()
    tmp.cleanup()


def check_ipc() -> None:
    name = f"nxs-probe-{os.getpid()}"
    server = InstanceServer(name=name)
    assert server.listen()
    received = []
    server.message.connect(received.append)
    code = (
        "import sys\n"
        "from PyQt6.QtCore import QCoreApplication\n"
        "app = QCoreApplication([])\n"
        "from gui.single_instance import send\n"
        f"sys.exit(0 if send({{'prompt': 'hello'}}, name={name!r}) else 2)\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=str(ROOT), env=env)
    deadline = time.time() + 8
    while time.time() < deadline and not received:
        app.processEvents()
        time.sleep(0.02)
    proc.wait(timeout=10)
    server.close()
    assert proc.returncode == 0
    assert received and received[0]["prompt"] == "hello"


def main() -> int:
    check_tray()
    check_quit_dialog()
    check_window()
    check_ipc()
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
