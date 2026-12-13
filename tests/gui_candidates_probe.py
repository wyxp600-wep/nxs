"""Run the real desktop entry and exercise its candidate viewport using test data."""
from __future__ import annotations

from pathlib import Path
import os
import json
import queue
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / "工作台验收"
        root.mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        os.environ.update(QTWEBENGINE_REMOTE_DEBUGGING=f"127.0.0.1:{port}",
                          QT_QPA_PLATFORM="windows", NXS_GUI_SINGLE="0",
                          LOCALAPPDATA=str(root / "local"), APPDATA=str(root / "roaming"),
                          NXS_GUI_NO_DB="1", NXS_GUI_EXIT_MS="65000")
        from PyQt6.QtCore import QTimer, Qt, QPoint
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication, QPushButton, QTabWidget
        from gui.candidate_studio import CandidateStudio
        from nexus_core.candidates import ENTRY, capture
        import nxs

        empty_project = bool(os.environ.get("NXS_TEST_EMPTY"))
        for i in (() if empty_project else (1, 2)):
            run = root / ".nexus" / "runs" / f"test-run-{i}"
            run.mkdir(parents=True)
            (root / ENTRY).write_text(
                f"""<button style="width:160px;height:84px;background:#e2e6ff"
                onclick="this.textContent=42;this.style.background='#5266cc'">版本 {i}</button>""",
                encoding="utf-8")
            capture(root, run)

        registered = bool(os.environ.get("NXS_TEST_REGISTERED"))
        if registered:
            from nexus_core.product import Product
            Product(root).create_build((root / ENTRY).read_bytes(), "清单整理工具", kind="prototype")

        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        app = QApplication([sys.executable])
        commands = queue.Queue()
        errors = []
        def drive():
            from playwright.sync_api import sync_playwright
            try:
                with sync_playwright() as pw:
                    url = f"http://127.0.0.1:{port}"
                    for _ in range(150):
                        try:
                            with urllib.request.urlopen(url + "/json/version", timeout=0.3):
                                break
                        except OSError:
                            time.sleep(.1)
                    browser = pw.chromium.connect_over_cdp(url, no_defaults=True)
                    host = next(p for ctx in browser.contexts for p in ctx.pages if p.url.endswith("/web/index.html"))
                    host.set_default_timeout(6000)
                    host.locator("#primary-product:enabled").wait_for()
                    def check_layout(name):
                        host.wait_for_timeout(800)
                        metrics = host.evaluate("""() => {
                            const rect = id => document.getElementById(id).getBoundingClientRect();
                            return [innerWidth,innerHeight,rect('overview').width,
                                    rect('overview').bottom,rect('dock').top,
                                    document.documentElement.scrollWidth]
                        }""")
                        print(name, metrics, flush=True)
                        if os.environ.get("NXS_UI_CAPTURE"):
                            host.screenshot(path=str(Path(os.environ["NXS_UI_CAPTURE"]) / (name + ".png")))
                        assert metrics[2] > 0 and metrics[3] <= metrics[4] and metrics[5] <= metrics[0]
                    assert host.locator("#product-name").inner_text() == ("清单整理工具" if registered else root.name)
                    check_layout("overview")
                    def capture_web(name):
                        host.wait_for_timeout(350)
                        if os.environ.get("NXS_UI_CAPTURE"):
                            host.screenshot(path=str(Path(os.environ["NXS_UI_CAPTURE"]) / (name + ".png")))
                    host.locator("#show-run").click()
                    host.locator("#stages").wait_for()
                    host.locator(".stage-link").nth(1).click()
                    assert host.locator(".stage-card:visible").count() == 1
                    assert host.locator(".stage-link").nth(1).get_attribute("aria-pressed") == "true"
                    capture_web("task")
                    host.locator("#follow-stage").click()
                    host.locator('[data-action="dag"]').click()
                    host.locator("#dag").wait_for()
                    capture_web("board")
                    host.locator('[data-action="settings"]').click()
                    host.locator(".engine-route").first.wait_for(timeout=4000)
                    capture_web("settings")
                    host.locator("#close-engine-settings").click()
                    host.locator("#home-tab").click()
                    host.locator("#dag-mode").wait_for(state="hidden")
                    host.locator('[data-action="theme"]').click()
                    check_layout("alternate")
                    host.locator('[data-action="theme"]').click()
                    if empty_project:
                        host.locator("#primary-product").click()
                        time.sleep(.8)
                        commands.put(("check", "Prompt"))
                        time.sleep(.3)
                        commands.put(("click", "back"))
                        time.sleep(.4)
                        commands.put(("check", "empty"))
                        time.sleep(.4)
                        commands.put(("click", "打开练习"))
                        time.sleep(.6)
                        commands.put(("check", "CandidateStudio"))
                        time.sleep(.4)
                        commands.put(("click", "back"))
                        time.sleep(.3)
                        host.locator('[data-studio="blueprint"]').click(timeout=3500)
                        time.sleep(.6)
                        commands.put(("check", "BlueprintDialog"))
                        time.sleep(.4)
                        commands.put(("click", "back"))
                        time.sleep(.3)
                        commands.put(("click", "back"))
                        time.sleep(.3)
                        print("PASS empty project and direct blueprint entry", flush=True)
                        return
                    if registered:
                        host.locator("#primary-product").click()
                    else:
                        host.locator('[data-action="candidates"]').click(timeout=10000)
                    for _ in range(100):
                        views = [p for ctx in browser.contexts for p in ctx.pages if p.url.startswith("data:")]
                        if views:
                            break
                        host.wait_for_timeout(100)
                    page = views[0]
                    frame = page.frame_locator("iframe")
                    frame.get_by_text("版本 2").click(timeout=5000)
                    assert frame.get_by_text("42").count() == 1
                    if registered:
                        def step(action, page):
                            commands.put(("click", action))
                            time.sleep(.46)
                            commands.put(("check", page))
                            time.sleep(.12)
                        editing = False
                        for action, page_name in [
                            ("", "CandidateStudio"), ("edit_blueprint", "BlueprintDialog"),
                            ("blue-form", "CandidateStudio"), ("edit_blueprint", "BlueprintDialog"),
                            ("blue-read", "BlueprintDialog"),
                            ("open_canvas", "VersionCanvas"), ("decisions", "Decisions"),
                            ("open_runtime", "RuntimeDialog"), ("模型渠道、现金上限与用量…", "Models"),
                            ("tab1", "Models"), ("添加渠道…", "ModelEditor"), ("back", "Models"),
                            ("back", "RuntimeDialog"), ("执行环境与真机授权…", "Nodes"),
                            ("back", "RuntimeDialog"), ("package_console", "WindowsPackageDialog"),
                            ("exam", "ExamDialog"), ("painting_review", "PaintingReview"),
                            ("preview", "CandidateStudio"), ("制作新成品…", "Prompt"),
                            ("back", "CandidateStudio"), ("批注与调整…", "FeedbackDialog"),
                            ("back", "CandidateStudio"), ("验收交付…", "DeliveryDialog"),
                            ("填写本层…", "EvidenceDialog"), ("back", "DeliveryDialog"),
                            ("编辑实操计划…", "PlanDialog"), ("back", "DeliveryDialog"),
                            ("back", "CandidateStudio"), ("compact", "CandidateStudio"),
                            ("edit_blueprint", "BlueprintDialog"), ("open_canvas", "VersionCanvas"),
                            ("open_runtime", "RuntimeDialog"), ("preview", "CandidateStudio"),
                        ]:
                            step(action, page_name)
                            if editing:
                                commands.put(("pixel", "CandidateStudio"))
                                time.sleep(.2)
                                editing = False
                            if action == "批注与调整…":
                                commands.put(("click", "preview-button"))
                                time.sleep(.45)
                                commands.put(("pixel", "FeedbackDialog"))
                                time.sleep(.2)
                                editing = True
                            if errors:
                                return
                        commands.put(("click","back"))
                        time.sleep(.35)
                        host.locator("#show-run").click(timeout=3000)
                        host.locator("#stages").wait_for(timeout=3000)
                        for action in ("left", "right"):
                            host.locator(f'[data-action="{action}"]').click()
                            step("", "Resources")
                            commands.put(("click","back"))
                            time.sleep(.35)
                        print("PASS registered product opened from home and interacted", flush=True)
                        return
                    commands.put("next")
                    frame.get_by_text("版本 1").wait_for(timeout=5000)
                    commands.put("stable")
                    state_file = root / ".nexus" / "candidates" / "stable.json"
                    for _ in range(50):
                        if state_file.is_file():
                            break
                        time.sleep(.1)
                    state = json.loads(state_file.read_text(encoding="utf-8"))
                    assert state["version"] == 1
                    assert state["candidate"].startswith("candidate-")
                    assert state["sha256"] in state["candidate"]
                    commands.put("compare")
                    candidate_frame = page.frame_locator("#candidate")
                    stable_frame = page.frame_locator("#stable")
                    candidate_frame.get_by_text("版本 1").wait_for(timeout=5000)
                    stable_frame.get_by_text("版本 2").wait_for(timeout=5000)
                    commands.put("sample")
                    frame = page.frame_locator("#candidate")
                    prefix = frame.locator("#prefix")
                    prefix.wait_for(state="visible", timeout=10000)
                    prefix.fill("稿件-")
                    frame.get_by_text("应用到列表").click()
                    names = frame.locator("#names")
                    assert names.input_value().startswith("稿件-01.jpg")
                    frame.get_by_text("撤销", exact=True).click()
                    assert names.input_value().startswith("旅行 01.jpg")
                    frame.locator("#files").set_input_files([
                        {"name": "素材 7.jpg", "mimeType": "image/jpeg", "buffer": b""},
                        {"name": "插画.png", "mimeType": "image/png", "buffer": b""},
                    ])
                    assert names.input_value() == "素材 7.jpg\n插画.png"
                    assert not __import__("pathlib").Path.cwd().joinpath("素材 7.jpg").exists()
                    names.fill("a.jpg\nA.jpg")
                    # The preview validates on the next animation frame after typing.
                    frame.locator("#note.warn").wait_for(state="visible", timeout=3000)
                    assert frame.locator("#apply").is_disabled()
                    assert "重名" in frame.locator("#note").inner_text()
                    assert prefix.evaluate("e => typeof window.qt") == "undefined"
                    print("PASS desktop entry, stable approval, side-by-side comparison, rename, undo, duplicate detection, no host bridge", flush=True)
            except Exception:
                errors.append(traceback.format_exc())
            finally:
                commands.put("quit")

        def native(cmd):
            try:
                from gui.window import MainWindow
                window = next(w for w in app.topLevelWidgets() if isinstance(w, MainWindow))
                shell = window.shell
                op, key = cmd
                assert shell.pages, (op, key, "workspace unexpectedly closed")
                page = shell.pages[-1]
                if op == "pixel":
                    assert type(page).__name__ == key
                    image = shell.studio.view.grab().toImage()
                    at = round(30 * image.devicePixelRatio())
                    pixel = image.pixelColor(at, at).name()
                    assert pixel == "#5266cc", (pixel, key)
                    print("PASS live preview", key, pixel, flush=True)
                elif key == "preview-button":
                    QTest.mouseClick(shell.studio.view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(30,30))
                elif op == "check":
                    if key == "empty":
                        assert isinstance(page, CandidateStudio) and page.empty.isVisible()
                        assert not page.view.isVisible() and not page.export.isEnabled()
                        assert not any(control.isVisible() for control in page.version_tools)
                        if os.environ.get("NXS_UI_CAPTURE"):
                            shot = window.grab().scaledToWidth(window.width(), Qt.TransformationMode.SmoothTransformation)
                            assert shot.save(str(Path(os.environ["NXS_UI_CAPTURE"]) / "start.png"))
                        return
                    assert type(page).__name__ == key, (key, type(page).__name__)
                    assert not page.isWindow() and page.isVisible()
                    box = shell.stack.currentWidget().layout().itemAt(0).widget()
                    print(key, window.width(), page.width(), page.height(), "overflow",
                          box.horizontalScrollBar().maximum(), box.verticalScrollBar().maximum(), flush=True)
                    assert box.horizontalScrollBar().maximum() == 0
                    if key == "RuntimeDialog":
                        assert len(page.options) == 6
                        assert len({field.mapTo(page, field.rect().center()).x() for field in page.options.values()}) == 3
                        assert len({field.mapTo(page, field.rect().center()).y() for field in page.options.values()}) == 2
                    if key == "CandidateStudio":
                        assert box.verticalScrollBar().maximum() == 0
                        assert page.view.isVisible() and page.isAncestorOf(page.view)
                    if key == "FeedbackDialog":
                        assert page.owner.view.isVisible() and page.isAncestorOf(page.owner.view)
                    if os.environ.get("NXS_UI_CAPTURE"):
                        shot = window.grab()
                        shot = shot.scaledToWidth(window.width(), Qt.TransformationMode.SmoothTransformation)
                        if key == "Resources":
                            key += str(page.findChild(QTabWidget).currentIndex())
                        name = ("small-" if window.width() == 1100 else "") + key + ".png"
                        assert shot.save(str(Path(os.environ["NXS_UI_CAPTURE"]) / name))
                elif key == "blue-form":
                    save = next(b for b in page.findChildren(QPushButton) if b.text() == "保存蓝图")
                    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
                    assert "产品名称" in page.status.text()
                    bar = page.tabs.tabBar()
                    for index, entries in enumerate([
                        [(page.fields[k], v) for k,v in (("title","List Studio"), ("platform","Windows"),
                         ("goal","Clean up lists"), ("core","Preview every change"))],
                        [(page.fields["excluded"],"No network"), (page.fields["milestones"],"Undo restores input")],
                        list(zip(page.advantages[0].values(), ("Format lists","Manual","Repeat edits","Compare time"))),
                    ]):
                        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
                        for widget, value in entries:
                            assert widget.isVisible()
                            QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
                            QTest.keyClicks(widget, value)
                    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
                    assert Product(root).blueprint()["revision"] == 1
                elif key == "blue-read":
                    assert page.fields["title"].text() == "List Studio"
                    assert page.advantages[0]["task"].text() == "Format lists"
                    print("PASS blueprint validation, typing, save and reopen", flush=True)
                elif key == "tab1":
                    bar = page.findChild(QTabWidget).tabBar()
                    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(1).center())
                elif key == "compact":
                    window.resize(1100, 680)
                    window.toggle_theme()
                elif key:
                    if key == "back":
                        item = shell.back
                    elif key in shell.links:
                        item = shell.links[key]
                    else:
                        item = next(b for b in page.findChildren(QPushButton) if b.text() == key)
                    assert item.isEnabled() and item.isVisible(), key
                    QTest.mouseClick(item, Qt.MouseButton.LeftButton)
            except Exception:
                errors.append(traceback.format_exc())
                print(errors[-1], flush=True)

        def tick():
            if not commands.empty():
                cmd = commands.get()
                if isinstance(cmd, tuple):
                    QTimer.singleShot(0, lambda: native(cmd))
                elif cmd == "next":
                    studio = next(w for w in app.allWidgets() if isinstance(w, CandidateStudio) and w.isVisible())
                    QTest.keyClick(studio.versions, Qt.Key.Key_Down)
                elif cmd == "stable":
                    studio = next(w for w in app.allWidgets() if isinstance(w, CandidateStudio) and w.isVisible())
                    candidate_index = next(i for i in range(studio.versions.count())
                                           if studio.versions.itemData(i) is not None)
                    studio.versions.setCurrentIndex(candidate_index)
                    QTest.mouseClick(studio.stable_button, Qt.MouseButton.LeftButton)
                elif cmd == "compare":
                    studio = next(w for w in app.allWidgets() if isinstance(w, CandidateStudio) and w.isVisible())
                    candidate_index = next(i for i in range(studio.versions.count())
                                           if getattr(studio.versions.itemData(i), "file", None)
                                           and studio.versions.itemData(i).file.parent.name == "test-run-1")
                    studio.versions.setCurrentIndex(candidate_index)
                    QTest.mouseClick(studio.compare_button, Qt.MouseButton.LeftButton)
                elif cmd == "sample":
                    studio = next(w for w in app.allWidgets() if isinstance(w, CandidateStudio) and w.isVisible())
                    sample_index = next(i for i in range(studio.versions.count())
                                        if studio.versions.itemData(i) is None)
                    studio.versions.setCurrentIndex(sample_index)
                else:
                    app.quit()
        timer = QTimer(interval=40)
        timer.timeout.connect(tick)
        timer.start()
        thread = threading.Thread(target=drive, daemon=True)
        thread.start()
        nxs.main(["--gui", "--cwd", str(root)])
        thread.join(4)
        if errors:
            raise RuntimeError(errors[0])
        if thread.is_alive():
            raise RuntimeError("UI probe did not finish")


if __name__ == "__main__":
    main()
