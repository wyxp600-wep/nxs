"""Update actions exposed only by the portable Windows launcher."""
from pathlib import Path
import os

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from gui.command_palette import Command
from gui.editor import INBOX


def attach(window, app, background) -> None:
    if os.environ.get("NXS_PORTABLE") != "1":
        return

    from nxs_portable import Installation, UpdateError, request_restart
    from nxs_release import BUILD_ID
    from nxs import read_lock_metadata
    from nexus_core.lock_manager import pid_alive

    installation = Installation()

    def report_pending(release):
        window.status_left.setText(f"版本 {release} 已准备，任务和队列结束后会重启切换")

    def import_update():
        filename, _ = QFileDialog.getOpenFileName(window, "导入 nxs 更新包", "", "nxs 更新包 (*.nxsupdate)")
        if filename:
            try:
                report_pending(installation.stage(Path(filename)))
            except (OSError, UpdateError, ValueError) as error:
                QMessageBox.warning(window, "更新未应用", str(error))

    def rollback():
        try:
            report_pending(installation.queue_rollback())
        except (OSError, UpdateError, ValueError) as error:
            QMessageBox.warning(window, "回退未应用", str(error))

    def commands():
        try:
            state = installation.state()
        except (OSError, UpdateError, ValueError):
            return []
        entries = [Command("导入更新包…", f"当前构建 {BUILD_ID}", import_update)]
        if state.get("previous"):
            entries.append(Command("回退到上一版", state["previous"], rollback))
        return entries

    def apply_when_idle():
        try:
            pending = installation.state().get("pending")
        except (OSError, UpdateError, ValueError):
            return
        if not pending or window._running or window._pending or INBOX.busy() or background.active():
            return
        metadata = read_lock_metadata(window.engine_cwd)
        if pid_alive(int(metadata.get("pid") or 0)):
            return
        timer.stop()
        request_restart(window.engine_cwd)
        app.quit()

    window.package_commands = commands
    timer = QTimer(window, interval=800)
    timer.timeout.connect(apply_when_idle)
    timer.start()
