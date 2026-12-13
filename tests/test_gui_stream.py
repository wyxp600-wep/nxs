# -*- coding: utf-8 -*-
"""GUI 实时尾窗 / 折叠 / 阶段日志切分。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import io  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import nxs  # noqa: E402
import ui  # noqa: E402
from gui import runstore  # noqa: E402
from gui.surface import QtSurface  # noqa: E402
from gui.widgets import GateBar, StageCard, StageView  # noqa: E402
from gui.window import Bridge  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])


class GateBarTests(unittest.TestCase):
    def test_plan_buttons_use_plan_answers_and_restore_numbered_approval(self) -> None:
        gate = GateBar()
        answers = []
        gate.answered.connect(answers.append)
        gate.show_gate({"choices": ("ENTER", "e", "E"), "high_risk": False})
        self.assertEqual(gate.buttons["1"].text(), "开始执行")
        for key in ("1", "2", "3"):
            gate.buttons[key].click()
        self.assertEqual(answers, ["ENTER", "e", ""])
        gate.show_gate({"choices": ("1", "3"), "high_risk": False})
        self.assertTrue(gate.buttons["2"].isHidden())
        self.assertEqual(gate.buttons["1"].text(), "1 允许")
        gate.buttons["1"].click()
        self.assertEqual(answers[-1], "1")
        gate.close()


def _view(status: str = "running") -> StageView:
    return StageView(key="strategist", index=1, name="军师", sub="STRATEGIST",
                     engine="agy", status=status, baton=True)


class StageCardTests(unittest.TestCase):
    def test_tail_follows_then_collapses(self) -> None:
        card = StageCard(_view())
        card.begin_run()
        self.assertFalse(card.tail.isHidden())
        self.assertTrue(card.stream.isHidden())
        card.feed_rows([f"第{index}行" for index in range(1, 16)])
        self.assertEqual(card._content_rows[-1], "第15行")
        self.assertLessEqual(card.tail.blockCount(), 10)
        self.assertIn("运行中", card.summary.text())

        card.finish_stage("✓ 军师完成 · 1.0s · 15 行")
        self.assertTrue(card.tail.isHidden())
        self.assertTrue(card.stream.isHidden())
        self.assertIn("完成", card.summary.text())
        self.assertFalse(card.expand_btn.isHidden())

    def test_manual_expand_survives_stage_end(self) -> None:
        card = StageCard(_view())
        card.begin_run()
        card.feed_rows(["A", "B"])
        card.toggle_expanded()
        self.assertTrue(card.user_expanded)
        self.assertFalse(card.stream.isHidden())
        self.assertIn("A", card.stream.toPlainText())

        card.finish_stage("✓ 军师完成 · 1.0s · 2 行")
        self.assertTrue(card.user_expanded)
        self.assertFalse(card.stream.isHidden())

    def test_full_text_replaces_content(self) -> None:
        card = StageCard(_view())
        card.begin_run()
        card.feed_rows(["草稿"])
        card.set_full_text("第一行\n第二行\n第三行")
        card.finish_stage("✓ 完成")
        card.toggle_expanded()
        self.assertIn("第三行", card.stream.toPlainText())


class SurfaceStageTests(unittest.TestCase):
    def test_stage_markers_and_partials_pass_through(self) -> None:
        bridge = Bridge()
        surface = QtSurface(bridge)
        event = type("E", (), {"kind": "stage-start", "text": "", "color": "",
                               "block_id": "strategist", "raw_lines": ()})()
        surface.append(event)
        surface.append_piece("r1", "半", final=False)
        surface.append_piece("r1", "行", final=True)
        entries = bridge.drain()
        self.assertEqual(entries[0].kind, "stage-start")
        self.assertEqual(entries[0].block_id, "strategist")
        self.assertEqual([entry.kind for entry in entries[1:]],
                         ["partial", "line"])
        self.assertEqual(entries[2].text, "半行")

    def test_desktop_streams_utf8_before_newline_or_child_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / "release"
            bridge = Bridge()
            log = io.StringIO()
            answers = []
            script = (
                "import os, sys, time; from pathlib import Path\n"
                "data = '首'.encode('utf-8'); os.write(1, data[:2]); os.write(1, data[2:])\n"
                "until = time.monotonic() + 5\n"
                "while not Path(sys.argv[1]).exists() and time.monotonic() < until: time.sleep(.01)\n"
                "os.write(1, '字\\r\\n'.encode('utf-8'))\n"
            )

            def stream():
                answers.append(nxs.stream_run(
                    [sys.executable, "-u", "-c", script, str(release)], root, 8, "", log,
                    engine="pi", label="执行者", manage_input=False))

            ui.set_surface(QtSurface(bridge))
            worker = threading.Thread(target=stream, daemon=True)
            worker.start()
            try:
                first = ""
                deadline = time.monotonic() + 4
                while not first and time.monotonic() < deadline:
                    for entry in bridge.drain():
                        if entry.kind == "live-update" and entry.raw_lines:
                            first = entry.raw_lines[-1]
                    if not first:
                        time.sleep(.01)
                self.assertEqual(first, "首")
                self.assertTrue(worker.is_alive())
                self.assertEqual(log.getvalue(), "")
            finally:
                release.touch()
                worker.join(8)
                ui.clear_surface()
            self.assertEqual(answers, [(0, "首字\n", False)])
            self.assertEqual(log.getvalue(), "首字\n")


class StageLogTests(unittest.TestCase):
    def test_segment_by_stage_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            run.mkdir()
            (run / "state.json").write_text(
                '{"phase": "running", "requirement": "t", "stages": {}}',
                encoding="utf-8")
            (run / "run.log").write_text(
                "\n===== stage 1 军师 attempt 1 =====\n"
                "CMD: 这一行是提示词，应该被跳过\n"
                "第一行\n第二行\n\n"
                "===== stage 2 主指挥 attempt 1 =====\n"
                "CMD: x\n计划\n",
                encoding="utf-8")
            info = runstore.load_run(run)
            self.assertEqual(runstore.read_stage_log(info, "strategist"),
                             "第一行\n第二行")
            self.assertEqual(runstore.read_stage_log(info, "commander"), "计划")
            self.assertEqual(runstore.read_stage_log(info, "worker"), "")


def _event(kind: str, text: str = "", block_id: str = "", raw=()) -> object:
    return type("E", (), {"kind": kind, "text": text, "color": "",
                          "block_id": block_id, "raw_lines": tuple(raw)})()


class WindowRoutingTests(unittest.TestCase):
    def test_entries_drive_tail_then_collapse(self) -> None:
        import types
        from gui.window import MainWindow

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        slots = {"strategist": ["agy"], "commander": ["claude"],
                 "worker": ["codex"]}
        args = types.SimpleNamespace(demo=False, resume=False, run_id="",
                                     prompt="", stage=None, fast=False)
        window = MainWindow(Path(tmp.name), slots, args)
        self.addCleanup(window.close)
        bridge = Bridge()
        surface = QtSurface(bridge)
        window.attach(bridge, surface)
        card = window.lanes.cards["strategist"]

        surface.append(_event("stage-start", block_id="strategist"))
        window._flush_entries()
        self.assertFalse(card.tail.isHidden())

        surface.append(_event("live-update", "军师 · 运行中",
                              block_id="process-1", raw=("第一行", "第二行")))
        window._flush_entries()
        self.assertIn("第二行", card.tail.toPlainText())

        card.view.status = "done"
        surface.append(_event("stage-end", block_id="strategist"))
        window._flush_entries()
        self.assertTrue(card.tail.isHidden())
        self.assertIn("完成", card.summary.text())

    def test_abandoned_run_reopens_without_busy_indicator(self) -> None:
        import types
        from gui.window import MainWindow

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ".nexus" / "runs" / "20261210-103000"
            run.mkdir(parents=True)
            nxs.save_state(run, {"phase": "running", "stages": {
                "strategist": {"status": "running", "cli": "agy"},
            }})
            args = types.SimpleNamespace(demo=False, resume=False, run_id="", prompt="")
            window = MainWindow(root, nxs.resolve_slots(args), args)
            self.addCleanup(window.force_close)
            self.assertFalse(window._running)
            self.assertEqual(window.lanes.cards["strategist"].view.status, "aborted")
            with nxs.workspace_lock(root):
                window.load_run(runstore.load_run(run))
                self.assertTrue(window._running)
                self.assertEqual(window.lanes.cards["strategist"].view.status, "running")


if __name__ == "__main__":
    unittest.main()
