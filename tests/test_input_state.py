from __future__ import annotations

import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nxs
import repl
from events import Segment


class FakeEditor:
    def __init__(self, commands, skills, **kwargs):
        self.cancelled = False
        self.segments: list[Segment] = []
        self.result = repl.EditorResult("")

    def reset(self) -> None:
        self.segments = []

    def read(self, prefix="", hint=""):
        self.segments = list(self.result.segments)
        self.cancelled = self.result.cancelled
        return self.result


class InputStateTests(unittest.TestCase):
    def test_projects_are_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            one = repl.InputStateStore(Path(first))
            two = repl.InputStateStore(Path(second))
            one.record_submission([Segment("text", "project one")])
            two.record_submission([Segment("text", "project two")])
            self.assertEqual(repl.InputStateStore(Path(first)).history[0][0].text, "project one")
            self.assertEqual(repl.InputStateStore(Path(second)).history[0][0].text, "project two")
            self.assertNotEqual(one.path, two.path)

    def test_corrupt_state_recovers_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ".nexus" / "input-state.json"
            path.parent.mkdir()
            path.write_text("{broken", encoding="utf-8")
            store = repl.InputStateStore(root)
            self.assertEqual(store.history, [])
            self.assertEqual(store.draft, ())
            store.save()
            restored = repl.InputStateStore(root)
            self.assertEqual(restored.history, [])

    def test_draft_snapshot_strips_image_bytes_and_persists_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file_path = root / "demo.txt"
            file_path.write_text("demo", encoding="utf-8")
            store = repl.InputStateStore(root)
            store.set_draft([
                Segment("text", "草稿"),
                Segment("file", "demo.txt", payload=str(file_path), label="demo.txt"),
                Segment("image", "截图", payload=b"SECRET_IMAGE_BYTES", label="截图"),
            ])
            raw = store.path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET_IMAGE_BYTES", raw)
            self.assertNotIn("base64", raw)
            snap = store.snapshot()
            self.assertEqual([s["kind"] for s in snap["draft"]], ["text", "file", "image"])

    def test_history_is_persisted_and_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = repl.InputStateStore(root)
            for idx in range(60):
                store.record_submission([Segment("text", f"item-{idx}")])
            self.assertEqual(len(store.history), 60)
            restored = repl.InputStateStore(root)
            self.assertEqual(len(restored.history), 50)
            self.assertEqual(restored.history[0][0].text, "item-10")
            self.assertEqual(restored.history[-1][0].text, "item-59")
            self.assertEqual(restored.draft, ())

    def test_interactive_session_records_submitted_segments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = FakeEditor([], [])
            fake.result = repl.EditorResult("任务", (Segment("text", "任务"),))
            with mock.patch.object(repl, "LineEditor", return_value=fake), \
                    mock.patch.object(nxs, "render_home"), \
                    mock.patch.object(nxs, "skills_dir_names", return_value=[]), \
                    mock.patch.object(nxs, "cprint"), \
                    mock.patch.object(nxs, "_print_exit"), \
                    mock.patch.object(nxs, "_execute", return_value=0) as execute:
                rc = nxs.interactive_session(argparse.Namespace(), {}, root)
            self.assertEqual(rc, 0)
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[3], "任务")
            restored = repl.InputStateStore(root)
            self.assertEqual(restored.history[0][0].text, "任务")
            self.assertEqual(restored.draft, ())

    def test_interactive_session_writes_cancelled_draft_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = FakeEditor([], [])
            fake.result = repl.EditorResult("未完成", (Segment("text", "未完成"),), cancelled=True)
            with mock.patch.object(repl, "LineEditor", return_value=fake), \
                    mock.patch.object(nxs, "render_home"), \
                    mock.patch.object(nxs, "skills_dir_names", return_value=[]), \
                    mock.patch.object(nxs, "cprint"), \
                    mock.patch.object(nxs, "_print_exit"), \
                    mock.patch.object(nxs, "_execute") as execute:
                rc = nxs.interactive_session(argparse.Namespace(), {}, root)
            self.assertEqual(rc, 0)
            execute.assert_not_called()
            saved = (root / ".nexus" / "input-state.json").read_text(encoding="utf-8")
            self.assertIn("未完成", saved)


class ProjectContextTests(unittest.TestCase):
    def test_nes_is_separate_context_for_every_stage_and_repair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            for stage in nxs.STAGES:
                with self.subTest(stage=stage["key"]):
                    prompt = nxs.build_prompt(
                        stage, cwd, "原始需求", {"01-brief.md": "brief", "02-plan.md": "plan"},
                        retry_note="repair note", project_context="NES project rules",
                    )
                    self.assertIn("【项目上下文（NES.md）】\nNES project rules", prompt)
                    self.assertIn("原始需求", prompt)
                    self.assertIn("repair note", prompt)
                    if stage["slot"] != "worker":
                        self.assertLess(prompt.index("【用户的原始需求】"),
                                        prompt.index("【项目上下文（NES.md）】"))

    def test_execute_loads_nes_once_and_injects_all_dry_run_stages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "NES.md").write_text("project context", encoding="utf-8")
            args = nxs.parse_args(["--dry-run", "--cwd", str(cwd), "task"])
            with mock.patch.object(nxs, "load_project_context",
                                   wraps=nxs.load_project_context) as load_context, \
                    mock.patch.object(nxs, "build_prompt",
                                      wraps=nxs.build_prompt) as build, \
                    mock.patch.object(nxs, "load_state") as load_state, \
                    mock.patch.object(nxs, "needs_file_prompt", return_value=False), \
                    mock.patch.object(nxs, "build_cmd", return_value=["fake"]), \
                    mock.patch.object(nxs, "cprint"):
                rc = nxs._execute(args, {}, cwd, "task")
            self.assertEqual(rc, 0)
            load_context.assert_called_once_with(cwd)
            self.assertEqual(build.call_count, len(nxs.STAGES))
            for call in build.call_args_list:
                self.assertEqual(call.kwargs["project_context"], "project context")
            load_state.assert_not_called()
            self.assertFalse((cwd / ".nexus").exists())

    def test_missing_or_unreadable_nes_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            self.assertEqual(nxs.load_project_context(cwd), "")
            (cwd / "NES.md").write_text("locked", encoding="utf-8")
            with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
                self.assertEqual(nxs.load_project_context(cwd), "")


if __name__ == "__main__":
    unittest.main()
