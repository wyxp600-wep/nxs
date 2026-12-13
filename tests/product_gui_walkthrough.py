"""Run in a separate process, with no existing project, account or model required."""
from __future__ import annotations

import argparse
import json
from zipfile import ZipFile
import os
from pathlib import Path
import sys
import tempfile

from PyQt6.QtCore import Qt, QTimer, QPoint
from PyQt6.QtTest import QTest
from PyQt6.QtWebEngineCore import QWebEngineScript
from PyQt6.QtWidgets import QApplication, QWidget, QPushButton, QDialog, QInputDialog, QDialogButtonBox

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui.candidate_studio import CandidateStudio
from gui.product_tools import BlueprintDialog, DeliveryDialog, VersionCanvas
from gui.product_runtime import RuntimeDialog
from gui.product_feedback import FeedbackDialog
from gui.product_control import ExamDialog
from gui.painting_review import PaintingReview
from nexus_core.product import Product


def press(widget, label=None):
    if label:
        widget = next(b for b in widget.findChildren(QPushButton) if b.text() == label)
    assert widget.isVisible() and widget.isEnabled(), (label, widget)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    QTest.qWait(80)


def show(dialog):
    dialog.show()
    QTest.qWait(150)
    assert dialog.isVisible()
    return dialog


def draw(dialog, file):
    if file:
        assert dialog.grab().save(str(file))


def check_wait_dialog(studio, root, evidence):
    from nexus_core.product import BuildRequest
    from nexus_core.product_runtime import Limits
    from nexus_core.fault_drill import channel
    from nexus_core.model_pool import DEFAULT

    dialog = show(RuntimeDialog(studio, Product(root)))
    rt = dialog.runtime
    rt.configure(Limits(False, False, 5, 10, 10, 1, 0))
    rt.save_resources({**DEFAULT, "models": [channel(1)]})
    job = rt.enqueue(BuildRequest("验收队列", "candidate", (), 1).header(), hours=1)
    assert rt.claim()["id"] == job
    observed = []

    def inspect():
        modal = QApplication.activeModalWidget()
        if modal and modal.windowTitle() == "时间记录":
            from PyQt6.QtWidgets import QTabWidget
            tabs = modal.findChild(QTabWidget)
            observed.append(tabs.currentWidget().toPlainText())
            QTest.qWait(1250)
            observed.append(tabs.currentWidget().toPlainText())
            draw(modal, evidence / "timing.png")
            bar = tabs.tabBar()
            QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(1).center())
            observed.append(tabs.currentWidget().toPlainText())
            press(modal, "关闭")

    with rt._waiting(job, "等待打包 · 主机有操作，等待空闲满 30 秒"):
        dialog.refresh()
        tab_bar = dialog.tabs.tabBar()
        QTest.mouseClick(tab_bar, Qt.MouseButton.LeftButton, pos=tab_bar.tabRect(1).center())
        QTest.qWait(100)
        item = dialog.queue.item(0)
        assert "等待打包" in item.text()
        point = dialog.queue.visualItemRect(item).center()
        QTest.mouseClick(dialog.queue.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTimer.singleShot(250, inspect)
        QTest.mouseDClick(dialog.queue.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert observed and "仍在等待" in observed[0] and "等待空闲满 30 秒" in observed[0]
        assert observed[0] != observed[1] and json.loads(observed[2])["外部阻塞秒"] >= 1
        press(dialog, "撤回选中任务授权")
    assert rt.jobs()[0]["revoked"]
    rt.finish(job, "failed")
    dialog.refresh()
    assert "已撤销" in dialog.queue.item(0).text()
    result = rt.timing(job)
    assert result["外部阻塞秒"] > 0 and result["等待明细"][0]["stop"] is not None
    (evidence / "timing.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    dialog.reject()
    print("queue wait details and live revocation verified", flush=True)


def walk(root, evidence):
    window = QWidget()
    window.cwd = root
    studio = show(CandidateStudio(window, root))
    product = studio.product
    blue = show(BlueprintDialog(studio, product))
    for key, field in blue.fields.items():
        QTest.mouseClick(field, Qt.MouseButton.LeftButton)
        QTest.keyClicks(field, "Web" if key == "platform" else "Rename files offline")
    for field in blue.advantages[0].values():
        QTest.keyClicks(field, "Preview and undo")
    press(blue, "保存蓝图")
    assert blue.result() == QDialog.DialogCode.Accepted, blue.status.text()
    assert Product(root).blueprint()["revision"] == 1
    print("blueprint saved", flush=True)
    limits = show(RuntimeDialog(studio, product))
    limits.options["total"].setValue(52)
    press(limits, "保存授权与额度")
    assert limits.runtime.limits().total == 52
    limits.reject()
    check_wait_dialog(studio, root / "timing-trial", evidence)
    page = (b'<!doctype html><html><head><style>body{margin:0}button{display:block;width:240px;'
            b'height:110px;background:#337755}</style></head><body><button id="run" '
            b'onclick="this.style.backgroundColor=String.fromCharCode(35,97,97,51,51,51,51)">'
            b'Run</button></body></html>')
    version = product.create_build(page, "Button", revision=1)
    studio.refresh()
    studio.select_build(version.id)
    view = studio.view
    point = QPoint(35, 35)

    def pixel():
        image = view.grab().toImage()
        return image.pixelColor(round(35*image.devicePixelRatio()), round(35*image.devicePixelRatio())).name()

    for _ in range(100):
        QTest.qWait(75)
        if pixel() == "#337755":
            break
    draw(studio, evidence / "studio.png")
    assert pixel() == "#337755", (pixel(), studio.status.text())
    results = []

    def playback():
        replay = QApplication.activeModalWidget()
        press(replay.play)
        QTest.qWait(250)
        results.append(replay.slider.value() > 0 and not replay.canvas.pixmap().isNull())
        replay.reject()

    def review_capture():
        review = QApplication.activeModalWidget()
        results.append(review.events.count() >= 2)
        with ZipFile(evidence / "recording.zip", "w") as archive:
            archive.write(review.path, "timeline.json")
            for image in review.path.parent.glob("frame-*.jpg"):
                archive.write(image, image.name)
        QTimer.singleShot(180, playback)
        press(review, "回放")
        press(review, "仅留存本地")

    QTimer.singleShot(250, lambda: QApplication.activeModalWidget().accept())
    press(studio.record)
    assert studio.recording is not None, studio.status.text()
    QTest.qWait(330)
    QTest.mouseClick(view.focusProxy(), Qt.MouseButton.LeftButton, pos=point)
    QTest.keyClick(view.focusProxy(), Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(320)
    assert pixel() == "#aa3333", pixel()
    QTimer.singleShot(350, review_capture)
    press(studio.record)
    QTest.qWait(650)
    assert results == [True, True], results
    print("active web viewport clicked; color, click and shortcut recording and replay verified", flush=True)
    def mark(start, end, extra=Qt.KeyboardModifier.NoModifier):
        key = {"Alt": Qt.KeyboardModifier.AltModifier, "Control": Qt.KeyboardModifier.ControlModifier,
               "Meta": Qt.KeyboardModifier.MetaModifier}[studio.modifier] | extra
        widget = view.focusProxy()
        QTest.mousePress(widget, Qt.MouseButton.LeftButton, key, start)
        QTest.mouseMove(widget, end, 50)
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, key, end)
        QTest.qWait(180)
        found = []
        view.page().runJavaScript("globalThis.nxsLastMark || null",
                                   QWebEngineScript.ScriptWorldId.ApplicationWorld.value, found.append)
        for _ in range(60):
            if found:
                break
            QTest.qWait(30)
        assert found and found[0], found
        return found[0]

    stroke = mark(point, QPoint(58, 56), Qt.KeyboardModifier.ShiftModifier)
    assert stroke["stroke"] and not stroke["id"], stroke
    region = mark(point, QPoint(55, 50))
    assert region["id"] == "run" and region["dx"] == 20 and region["dy"] == 15, region
    panel = show(FeedbackDialog(studio, product, version, region))
    assert panel.styles["translate"].text() == "20px 15px"
    print("freehand and component drag verified", flush=True)
    QTest.keyClicks(panel.body, "Keep click behavior")
    press(panel, "加入待发送")
    assert not product.notes(version.id) and len(product.queued_feedback(version.id)) == 1

    def send():
        press(QApplication.activeModalWidget(), "提交勾选项")

    QTimer.singleShot(150, send)
    press(panel.pending)
    assert "Keep click behavior" in product.notes(version.id)[0]["body"]
    QTest.keyClicks(panel.styles["font-size"], "24px")
    press(panel, "生成调整版")
    assert panel.created and "font-size:24px" in panel.created.candidate.read(), panel.status.text()
    assert panel.created.parents == (version.id,)
    print("batch feedback committed and style fork applied", flush=True)
    product.pin(version.id, "decision", product.notes(version.id)[0]["id"], "Keep behavior")
    canvas = show(VersionCanvas(studio, product, open_version=studio.select_build, fork=studio.request_candidate))
    QTest.qWait(800)
    press(canvas.engineering)
    assert panel.created.id in canvas.details.toPlainText()
    assert len(canvas.pins) == 1 and len(canvas.nodes) == 2
    draw(canvas, evidence / "canvas.png")
    for target, expected in ((version.id, "#337755"), (panel.created.id, "#ffffff")):
        node = canvas.nodes[target]
        center = canvas.view.mapFromScene(node.sceneBoundingRect().center())
        QTest.mouseClick(canvas.view.viewport(), Qt.MouseButton.LeftButton, pos=center)
        for _ in range(70):
            QTest.qWait(50)
            screen = canvas.live.grab().toImage()
            scale = screen.devicePixelRatio()
            if (screen.pixelColor(round(10 * scale), round(10 * scale)).name() == expected
                    and screen.pixelColor(round(45 * scale), round(45 * scale)).name() == "#337755"):
                break
        else:
            raise AssertionError(("canvas did not switch", target, canvas.status.text()))
        assert target in canvas.details.toPlainText()
    print("canvas parent and adjusted child clicked and positions verified", flush=True)
    canvas.reject()
    canvas.deleteLater()
    QTest.qWait(150)
    delivery = show(DeliveryDialog(studio, product, panel.created))
    assert not delivery.confirm.isEnabled() and not delivery.approve_release.isEnabled()
    assert not delivery.install_verified.isEnabled() and not delivery.knowledge.isEnabled()
    draw(delivery, evidence / "gates.png")
    delivery.reject()
    assert not product.stable_id()
    exam = show(ExamDialog(studio, product))
    assert "尚无考次" in exam.report.toPlainText()

    def accept_seed():
        prompt = QApplication.activeModalWidget()
        if isinstance(prompt, QInputDialog):
            prompt.setIntValue(3421)
            box = prompt.findChild(QDialogButtonBox)
            QTest.mouseClick(box.button(QDialogButtonBox.StandardButton.Ok), Qt.MouseButton.LeftButton)

    QTimer.singleShot(250, accept_seed)
    press(exam.drill)
    for _ in range(1100):
        if exam.drill.isEnabled():
            break
        QTest.qWait(100)
    draw(exam, evidence / "drill.png")
    raw = exam.report.toPlainText()
    (evidence / "drill.json").write_text(raw, encoding="utf-8")
    assert "隔离演练通过" in exam.status.text(), (exam.status.text(), raw[-900:])
    result = json.loads(raw)
    assert result["seed"] == 3421 and result["passed"] and len(result["checks"]) == 6
    proof = next(x["evidence"] for x in result["checks"] if x["case"] == "resume_delivery")
    assert proof["two_restarts"] and proof["package_reused"] and proof["tamper_rejected"]
    assert proof["reservations"] == 1 and len(proof["child_exits"]) == 2
    print("GUI fault drill and two local recovery checkpoints verified", flush=True)
    exam.reject()
    painting = show(PaintingReview(studio, product))
    press(painting.begin)
    assert "任务" in painting.status.text()
    painting.reject()
    print("canvas reopened, unverified release blocked, exam and painting empty states OK", flush=True)
    studio.close()
    window.deleteLater()
    QTest.qWait(320)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="nxs-product-gui-") as directory:
        project = Path(directory)
        os.environ["LOCALAPPDATA"] = str(project / "profile")
        os.environ["APPDATA"] = str(project / "roaming")
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        app = QApplication([sys.argv[0]])
        app.setQuitOnLastWindowClosed(False)
        walk(project, args.evidence)
        print("UI walkthrough completed", flush=True)
