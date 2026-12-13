# -*- coding: utf-8 -*-
"""GUI 启动壳：单实例、托盘保活、退出确认、每项目执行监督器。"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QApplication


def _payload(args, cwd: Path) -> dict:
    return {
        "cwd": str(Path(cwd).resolve()),
        "run_id": getattr(args, "run_id", "") or "",
        "prompt": (getattr(args, "prompt", "") or "").strip(),
        "resume": bool(getattr(args, "resume", False)),
    }


def run_gui(args, slots, cwd, session=None, host=None) -> int:
    os.environ["NXS_GUI"] = "1"

    from PyQt6.QtGui import QFont

    import ui
    from gui import engine_settings, theme
    from gui.editor import INBOX
    from gui.quit_dialog import QuitDialog
    from gui.single_instance import InstanceServer, send as ipc_send
    from gui.surface import Entry, QtSurface
    from gui.tokens import stylesheet
    from gui.tray import NxsTray
    from gui.window import Bridge, MainWindow
    from nexus_core import process_job
    from nexus_core.db_ledger import Ledger
    from nexus_core.paths import canonical_root
    from nexus_core.supervisor import EngineSupervisor

    web_workbench = None
    if os.environ.get("NXS_GUI_NATIVE") != "1":
        try:
            from gui.web_workbench import WebWorkbench
            web_workbench = WebWorkbench
        except ImportError as exc:
            print(f"nxs：内嵌浏览器不可用，已打开原生工作台（{exc}）", file=sys.stderr)
    # Native mode can also open the candidate WebEngine after startup.
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("nxs")
    app.setApplicationDisplayName("nxs 工作台")
    families = theme.families()
    font = QFont(families["ui"])
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(stylesheet(theme.current(), families))

    demo = bool(getattr(args, "demo", False))
    slots.setdefault("assistant", ["codex"])
    headless = bool(os.environ.get("NXS_GUI_SHOT") or os.environ.get("NXS_GUI_EXIT_MS"))
    single = not demo and not headless and os.environ.get("NXS_GUI_SINGLE") != "0"

    if single and ipc_send(_payload(args, cwd)):
        return 0

    if not demo:
        engine_settings.restore(slots, args)
    window = MainWindow(Path(cwd), slots, args, host=host)
    if web_workbench is not None:
        window.install_web_workbench(web_workbench(window, demo=demo))
    bridge = Bridge()
    surface = QtSurface(bridge)
    window.attach(bridge, surface)
    window.setWindowTitle("nxs · 工作台")
    window.show()

    surface.engines = tuple(slots[key][0] for key in
                            ("strategist", "commander", "worker"))
    surface.set_status("@ 引用文件 · / 命令 · Esc 中断", "GUI")
    ui.set_surface(surface)

    # ---- 全局索引：真实运行时才写 nexus.db，demo/冒烟不碰 ----
    ledger = None
    project_id = ""
    if not demo and os.environ.get("NXS_GUI_NO_DB") != "1":
        try:
            ledger = Ledger()
            project_id = ledger.upsert_project(Path(cwd).name, canonical_root(cwd))
        except Exception:
            traceback.print_exc()
            ledger = None
            project_id = ""

    window.set_ledger(ledger, project_id)
    from gui.background import BackgroundManager
    background = BackgroundManager(
        max_parallel=2,
        on_change=lambda: window.status_left.setText(
            f"后台任务：{len(background.active())} 运行中"),
        on_stream=window.feed_background_stream)
    window.set_background_manager(background)
    supervisor = EngineSupervisor(max_parallel=2)
    window.set_supervisor(supervisor)
    supervisor.pause()
    lock_row = {"active": False}
    if ledger is not None and project_id:
        try:
            from nexus_core.lock_manager import sweep_stale
            sweep_stale(ledger, cwd)
        except Exception:
            pass

    def sync_lock_row() -> None:
        if ledger is None or not project_id:
            return
        try:
            import nxs
            meta = nxs.read_lock_metadata(Path(cwd))
        except Exception:
            meta = {}
        run_id = str(meta.get("run_id") or "")
        if run_id and not lock_row["active"]:
            try:
                from nexus_core.lock_manager import lock_path
                ledger.acquire_workspace_lock(
                    project_id, run_id, int(meta.get("pid") or 0),
                    str(lock_path(cwd)))
                lock_row["active"] = True
            except Exception:
                pass
        elif not run_id and lock_row["active"]:
            try:
                ledger.release_workspace_lock(project_id)
            except Exception:
                pass
            lock_row["active"] = False

    def heartbeat() -> None:
        if ledger is not None and project_id and lock_row["active"]:
            try:
                ledger.heartbeat_workspace_lock(project_id)
            except Exception:
                pass

    shadow = None
    if not demo:
        try:
            from nexus_core.shadow_watcher import ShadowWatcher, is_git
            if is_git(cwd):
                shadow = ShadowWatcher(cwd, interval=3.0)
                shadow.start()
        except Exception:
            shadow = None

    # ---- 托盘 ----
    tray = None
    tray_ok = NxsTray.isSystemTrayAvailable()
    if tray_ok:
        tray = NxsTray(window)
        tray.show()
    window.set_tray_available(tray_ok)
    app.setQuitOnLastWindowClosed(not tray_ok)

    def show_window() -> None:
        window.showNormal()
        window.raise_()
        window.activateWindow()
        window.setFocus()

    def request_quit() -> None:
        active: list[dict] = []
        if window._running and window.current is not None:
            active.append({"name": window.current.title,
                           "state": window.current.phase or "running",
                           "run_id": window.current.run_id})
        if not active:
            active = supervisor.active()
        if not active:
            tray and tray.hide()
            app.quit()
            return
        dialog = QuitDialog(window, active)
        if dialog.exec() != QuitDialog.DialogCode.Accepted:
            return
        INBOX.close()
        supervisor.cancel_all(timeout=5)
        process_job.JOBS.terminate_all()
        if ledger is not None and project_id and lock_row["active"]:
            try:
                ledger.release_workspace_lock(project_id)
            except Exception:
                pass
            lock_row["active"] = False
        try:
            import nxs
            if window.current is not None:
                nxs.mark_run_interrupted(Path(cwd), window.current.run_id)
        except Exception:
            pass
        try:
            if ledger is not None and project_id:
                ledger.mark_project_interrupted(project_id)
        except Exception:
            pass
        tray and tray.hide()
        app.quit()

    def toggle_pause(paused: bool) -> None:
        if paused:
            supervisor.pause()
            window.status_left.setText("队列已暂停；当前任务继续")
        else:
            supervisor.resume()
            window.status_left.setText("队列已恢复")

    if tray is not None:
        tray.opened.connect(show_window)
        tray.pause_toggled.connect(toggle_pause)
        tray.quit_requested.connect(request_quit)
    window.hidden_to_tray.connect(lambda: tray and tray.set_state("running"))

    def refresh_tray() -> None:
        if tray is None:
            return
        if window._pending:
            tray.set_state("gate")
        elif window._running:
            tray.set_state("running")
        else:
            tray.set_state("idle")
        tray.set_paused(supervisor.paused())

    tray_state = QTimer(window)
    tray_state.setInterval(500)
    tray_state.timeout.connect(refresh_tray)
    tray_state.start()

    lock_sync = QTimer(window)
    lock_sync.setInterval(1000)
    lock_sync.timeout.connect(sync_lock_row)
    lock_sync.start()

    lock_heartbeat = QTimer(window)
    lock_heartbeat.setInterval(30000)
    lock_heartbeat.timeout.connect(heartbeat)
    lock_heartbeat.start()
    sync_lock_row()

    server = None
    if single:
        server = InstanceServer(window)

        def on_ipc(payload: dict) -> None:
            show_window()
            target = str(payload.get("cwd") or "")
            run_id = str(payload.get("run_id") or "")
            prompt = str(payload.get("prompt") or "").strip()
            if target:
                try:
                    incoming = Path(target).resolve()
                except (OSError, RuntimeError, ValueError):
                    return
                if payload.get("enqueue"):
                    if incoming != window.engine_cwd:
                        window.status_left.setText("请先切换到目标项目再排队")
                        return
                    window.switch_project(incoming)
                elif run_id and not payload.get("resume") and not prompt:
                    window.switch_project(incoming)
                elif not window._switch_engine(incoming):
                    return
            if payload.get("resume") and run_id:
                window._submit(f"/resume {run_id}")
            elif run_id:
                window.open_run(run_id)
            if prompt:
                window._submit(prompt)

        server.message.connect(on_ipc)
        server.listen()

    shot = os.environ.get("NXS_GUI_SHOT")
    exit_ms = os.environ.get("NXS_GUI_EXIT_MS")
    if shot or exit_ms:
        if shot:
            def _shot() -> None:
                window.grab().save(shot)
                print("shot", shot)
            QTimer.singleShot(5400, _shot)
        QTimer.singleShot(int(exit_ms) if exit_ms else 6200, app.quit)

    if demo:
        from gui import demo
        demo.start(window)
        try:
            return app.exec()
        finally:
            ui.clear_surface()

    session_generation = 0

    def worker(cancel) -> None:
        generation = session_generation
        work_root = Path(cwd)
        if session is None:
            import nxs
            entry = nxs._interactive_session
        else:
            entry = session
        try:
            entry(args, slots, work_root)
        except BaseException:
            traceback.print_exc()
            bridge.push_entry(Entry(kind="line",
                                    text="✘ 会话异常退出：\n" + traceback.format_exc()[:4000]))
            bridge.sig_repaint.emit()
        finally:
            INBOX.close()
            if generation == session_generation:
                try:
                    bridge.sig_surface_exited.emit()
                except RuntimeError:
                    pass

    def restore_product_queue(root: Path):
        from sqlite3 import Error as RuntimeDatabaseError
        import subprocess
        import time

        from nexus_core.lock_manager import pid_alive
        from nexus_core.product_runtime import Runtime

        try:
            runtime = Runtime(root)
            config = runtime.limits()
            if not config or config.paused:
                return
            jobs = runtime.jobs()
            running = [job for job in jobs if job["state"] == "running"]
            if not running and not runtime.available(config) and not runtime.scheduled_recovery():
                return
            if any(pid_alive(job["owner"]) for job in running):
                return
            if not running and not any(job["state"] == "queued" and job["expiry"] > time.time() for job in jobs):
                return
            entry_py = Path(__file__).resolve().parent.parent / "nxs.py"
            launch = [sys.executable, str(entry_py), "--drain-product-queue", "--worker", "codex", "--cwd", str(root)]
            options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                       if os.name == "nt" else {"start_new_session": True})
            with runtime.db.with_suffix(".queue.txt").open("ab") as output:
                subprocess.Popen(launch, stdin=subprocess.DEVNULL, stdout=output, stderr=output, **options)
        except (OSError, ValueError, RuntimeDatabaseError) as exc:
            window.status_left.setText(f"成品队列未恢复：{exc}")

    def switch_engine(target: Path) -> bool:
        nonlocal cwd, project_id, supervisor, shadow, session_generation
        target = Path(target).resolve()
        if not target.is_dir() or window.engine_busy():
            return False
        if target == Path(cwd).resolve():
            return True
        old_project_id = project_id
        session_generation += 1
        INBOX.close()
        supervisor.shutdown()
        INBOX.reset()
        process_job.JOBS.terminate(cwd)
        if shadow is not None:
            shadow.stop()
            shadow = None
        if ledger is not None and old_project_id and lock_row["active"]:
            try:
                ledger.release_workspace_lock(old_project_id)
            except Exception:
                pass
        lock_row["active"] = False
        cwd = target
        project_id = ""
        if ledger is not None:
            try:
                project_id = ledger.upsert_project(
                    target.name, canonical_root(target))
            except Exception:
                project_id = ""
        window.engine_cwd = target
        window._engine_run_id = ""
        window.set_ledger(ledger, project_id)
        window.reset_session_view()
        supervisor = EngineSupervisor(max_parallel=2)
        window.set_supervisor(supervisor)
        supervisor.pause()
        supervisor.submit(target, worker, name=target.name, project_id=project_id)
        supervisor.resume()
        QTimer.singleShot(0, lambda: restore_product_queue(target))
        try:
            from nexus_core.shadow_watcher import ShadowWatcher, is_git
            if is_git(target):
                shadow = ShadowWatcher(target, interval=3.0)
                shadow.start()
        except Exception:
            shadow = None
        return True

    window.set_engine_switcher(switch_engine)
    supervisor.submit(Path(cwd), worker, name=Path(cwd).name, project_id=project_id)
    supervisor.resume()
    QTimer.singleShot(0, lambda: restore_product_queue(Path(cwd)))

    run_id = getattr(args, "run_id", None) or ""
    if run_id:
        window.open_run(str(run_id))
    if getattr(args, "resume", False):
        target = str(run_id or (window.current.run_id if window.current else ""))
        if target:
            window._submit(f"/resume {target}")
    prompt = (getattr(args, "prompt", "") or "").strip()
    if prompt:
        window._submit(prompt)

    def cleanup() -> None:
        background.stop_all()
        if shadow is not None:
            shadow.stop()
        INBOX.close()
        supervisor.shutdown()
        process_job.JOBS.terminate_all()
        process_job.JOBS.close_all()
        if server is not None:
            server.close()
        if ledger is not None:
            if project_id and lock_row["active"]:
                try:
                    ledger.release_workspace_lock(project_id)
                except Exception:
                    pass
            ledger.close()
        if tray is not None:
            tray.hide()

    app.aboutToQuit.connect(cleanup)
    if os.environ.get("NXS_PORTABLE") == "1":
        from gui.package_updates import attach
        attach(window, app, background)
    try:
        return app.exec()
    finally:
        ui.clear_surface()
