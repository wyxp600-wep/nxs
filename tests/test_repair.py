from __future__ import annotations

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import nxs
from checkpoints import (
    CheckpointError,
    RunPhase,
    create_checkpoint,
    snapshot_workspace,
)


PLAN = """## 分派
### 执行者1
文件：one.txt
任务：改第一个文件
### 执行者2
文件：two.txt
任务：改第二个文件

## 验收命令
```powershell
Write-Output acceptance
```
"""


class RepairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmp.name)
        (self.cwd / "work.txt").write_text("base\n", encoding="utf-8")
        self.run = self.cwd / ".nexus" / "runs" / "20261128-000000"
        self.run.mkdir(parents=True)
        self.log = io.StringIO()
        self.state = nxs.load_state(self.run)
        self.stage = dict(nxs.STAGES[2])
        self.stage["cli"] = "codex"
        self.prompts: list[str] = []
        self.script = nxs.acceptance_script(PLAN)
        self.approval = nxs.AcceptanceApproval(
            nxs.acceptance_digest(self.script), True, "test")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _patches(self, acceptance_results: list[nxs.AcceptanceResult],
                 stream_side_effect):
        acceptance_mock = mock.Mock(side_effect=acceptance_results)
        self.acceptance_mock = acceptance_mock

        def build(stage, prompt, cwd, prompt_file, ctx=None):
            self.prompts.append(prompt)
            return ["fake-worker"]

        stream_patch = mock.patch.object(nxs, "stream_run", side_effect=stream_side_effect)
        return (
            mock.patch.object(nxs, "needs_file_prompt", return_value=False),
            mock.patch.object(nxs, "build_cmd", side_effect=build),
            mock.patch.object(nxs, "validate_worker_containment", return_value={
                "cli": "codex", "native_containment": True, "mode": "workspace-write",
                "network_access": False, "uncontained_override": False,
                "override_requested": False,
            }),
            mock.patch.object(nxs, "approve_acceptance", return_value=self.approval),
            mock.patch.object(nxs, "run_acceptance_result", acceptance_mock),
            stream_patch,
        )

    def _run(self, acceptance_results, stream_side_effect, stage=None, **kwargs):
        patches = self._patches(acceptance_results, stream_side_effect)
        for patch in patches:
            patch.start()
        try:
            return nxs.run_stage(
                2, stage or self.stage, self.cwd, self.run, "task",
                {"02-plan.md": PLAN}, "", 1, False, False, self.log, self.state,
                **kwargs,
            )
        finally:
            for patch in reversed(patches):
                patch.stop()

    @staticmethod
    def _accepted(passed: bool, rc: int = 0, output: str = "") -> nxs.AcceptanceResult:
        return nxs.AcceptanceResult(passed, rc, output, "digest", True)

    def _single_stream(self, calls: list[int], fail_rc: int = 0):
        def fake(*args, **kwargs):
            calls[0] += 1
            number = calls[0]
            (self.cwd / "work.txt").write_text(f"attempt {number}\n", encoding="utf-8")
            (self.run / "03-answer.md").write_text("done\n", encoding="utf-8")
            if fail_rc and number == 1:
                return fail_rc, "worker exploded\n", False
            return 0, f"worker {number}\n", False
        return fake

    def test_zero_repairs_marks_ok_only_after_acceptance(self) -> None:
        calls = [0]
        result, _ = self._run([self._accepted(True)], self._single_stream(calls))
        self.assertEqual(result, "ok")
        self.assertEqual(calls[0], 1)
        self.assertEqual(self.state["stages"]["worker"]["status"], "ok")
        self.assertEqual(self.state["phase"], RunPhase.SUCCEEDED.value)
        self.assertEqual(self.state["repair_round"], 0)
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "attempt 1\n")

    def test_one_repair_restores_then_reruns_with_error_note(self) -> None:
        calls = [0]
        failure = self._accepted(False, 7, "acceptance exploded")
        result, _ = self._run([failure, self._accepted(True)], self._single_stream(calls))
        self.assertEqual(result, "ok")
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.state["repair_round"], 1)
        self.assertIn("退出码 7", self.prompts[1])
        self.assertIn("acceptance exploded", self.prompts[1])
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "attempt 2\n")

    def test_two_repairs_are_allowed(self) -> None:
        calls = [0]
        failure = self._accepted(False, 8, "still failing")
        result, _ = self._run(
            [failure, failure, self._accepted(True)], self._single_stream(calls))
        self.assertEqual(result, "ok")
        self.assertEqual(calls[0], 3)
        self.assertEqual(self.state["repair_round"], 2)
        self.assertEqual(self.state["stages"]["worker"]["repair_round"], 2)
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "attempt 3\n")

    def test_exhaustion_restores_checkpoint_and_fails_after_three_attempts(self) -> None:
        calls = [0]
        failure = self._accepted(False, 9, "x" * 10000)
        result, _ = self._run([failure, failure, failure], self._single_stream(calls))
        self.assertEqual(result, "abort")
        self.assertEqual(calls[0], 3)
        self.assertEqual(self.state["repair_round"], 2)
        self.assertEqual(self.state["phase"], RunPhase.FAILED.value)
        self.assertLessEqual(len(self.state["last_error"]), nxs.MAX_ERROR_CHARS)
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "base\n")

    def test_worker_exit_failure_repairs_same_worker_with_exit_code(self) -> None:
        calls = [0]
        result, _ = self._run([self._accepted(True)], self._single_stream(calls, fail_rc=4))
        self.assertEqual(result, "ok")
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.state["repair_round"], 1)
        self.assertIn("退出码 4", self.prompts[1])
        self.assertIn("worker exploded", self.prompts[1])
        self.assertEqual(self.state["stages"]["worker"]["cli"], "codex")

    def test_parallel_group_gets_same_repair_note_and_reruns_together(self) -> None:
        stage = dict(self.stage)
        stage["alt_clis"] = ["pi"]
        lock = threading.Lock()
        calls = 0

        def fake(*args, **kwargs):
            nonlocal calls
            with lock:
                calls += 1
                number = calls
            index = int(kwargs["tag"].strip("[]"))
            (self.cwd / f"{'one' if index == 1 else 'two'}.txt").write_text(
                f"round {(number + 1) // 2} member {index}\n", encoding="utf-8")
            (self.run / f"03-answer-{index}.md").write_text("done\n", encoding="utf-8")
            return 0, f"member {index}\n", False

        failure = self._accepted(False, 6, "parallel acceptance failed")
        result, _ = self._run([failure, self._accepted(True)], fake, stage=stage)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, 4)
        self.assertEqual(len(self.prompts), 4)
        self.assertIn("退出码 6", self.prompts[2])
        self.assertIn("退出码 6", self.prompts[3])
        self.assertIn("parallel acceptance failed", self.prompts[2])
        self.assertIn("parallel acceptance failed", self.prompts[3])
        self.assertEqual(self.state["repair_round"], 1)
        self.assertEqual(len(self.state["stages"]["worker"]["executors"]), 2)

    def test_restore_failure_aborts_without_another_worker(self) -> None:
        calls = [0]
        failure = self._accepted(False, 2, "acceptance failed")
        patches = self._patches([failure], self._single_stream(calls))
        for patch in patches:
            patch.start()
        try:
            with mock.patch.object(nxs, "restore_checkpoint",
                                   side_effect=CheckpointError("restore boom")):
                result, _ = nxs.run_stage(
                    2, self.stage, self.cwd, self.run, "task",
                    {"02-plan.md": PLAN}, "", 1, False, False, self.log, self.state,
                )
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertEqual(result, "abort")
        self.assertEqual(calls[0], 1)
        self.assertEqual(self.state["phase"], RunPhase.ABORTED.value)
        self.assertEqual(self.state["repair_round"], 0)
        self.assertIn("restore boom", self.state["last_error"])

    def test_resume_preserves_repair_budget_and_note(self) -> None:
        self.state["phase"] = RunPhase.REPAIR.value
        self.state["repair_round"] = 1
        self.state["last_error"] = "persisted exit 5"
        self.state["stages"]["worker"] = {"status": "repair", "repair_round": 1}
        nxs.save_state(self.run, self.state)
        calls = [0]
        failure = self._accepted(False, 5, "again")
        result, _ = self._run([failure, self._accepted(True)], self._single_stream(calls))
        self.assertEqual(result, "ok")
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.state["repair_round"], 2)
        self.assertIn("persisted exit 5", self.prompts[0])

    def test_resume_after_exhaustion_spawns_nothing(self) -> None:
        self.state["phase"] = RunPhase.FAILED.value
        self.state["repair_round"] = 2
        self.state["last_error"] = "already exhausted"
        nxs.save_state(self.run, self.state)
        with mock.patch.object(nxs, "stream_run") as stream:
            result, _ = nxs.run_stage(
                2, self.stage, self.cwd, self.run, "task",
                {"02-plan.md": PLAN}, "", 1, False, False, self.log, self.state,
            )
        self.assertEqual(result, "abort")
        stream.assert_not_called()
        self.assertEqual(self.state["phase"], RunPhase.FAILED.value)
        self.assertEqual(self.state["repair_round"], 2)

    def test_resume_restore_refuses_post_snapshot_concurrent_edit(self) -> None:
        manifest = create_checkpoint(self.cwd, self.run)
        baseline = snapshot_workspace(self.cwd).fingerprint
        (self.cwd / "work.txt").write_text("worker\n", encoding="utf-8")
        observed = snapshot_workspace(self.cwd)
        (self.cwd / "work.txt").write_text("external\n", encoding="utf-8")
        self.state.update({
            "phase": RunPhase.FAILED.value,
            "repair_round": 1,
            "last_error": "acceptance failed",
            "stages": {
                "strategist": {"status": "ok"},
                "commander": {"status": "ok"},
                "worker": {"status": "failed"},
            },
            "checkpoint": {
                "manifest": str(manifest.path), "kind": manifest.kind,
                "tree": manifest.tree, "attempt": 2, "baseline": baseline,
                "observed": {"kind": observed.kind, "fingerprint": observed.fingerprint},
            },
        })
        nxs.save_state(self.run, self.state)
        args = nxs.parse_args(["--resume", "--cwd", str(self.cwd)])
        with mock.patch.object(nxs, "stream_run") as stream:
            rc = nxs._execute(args, {}, self.cwd, "")
        self.assertEqual(rc, 2)
        stream.assert_not_called()
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "external\n")
        self.assertEqual(nxs.load_state(self.run)["phase"], RunPhase.ABORTED.value)

    def test_worker_cancel_restores_without_repair(self) -> None:
        calls = [0]

        def cancelled(*args, **kwargs):
            calls[0] += 1
            kwargs["cancel_flag"][0] = True
            (self.cwd / "work.txt").write_text("partial cancel\n", encoding="utf-8")
            (self.run / "03-answer.md").write_text("cancelled\n", encoding="utf-8")
            return -1, "cancelled\n", False

        result, _ = self._run([], cancelled)
        self.assertEqual(result, "abort")
        self.assertEqual(calls[0], 1)
        self.acceptance_mock.assert_not_called()
        self.assertEqual(self.state["repair_round"], 0)
        self.assertEqual(self.state["phase"], RunPhase.ABORTED.value)
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "base\n")

    def test_blocked_restores_but_never_repairs_or_runs_acceptance(self) -> None:
        calls = [0]

        def blocked(*args, **kwargs):
            calls[0] += 1
            (self.cwd / "work.txt").write_text("partial blocked work\n", encoding="utf-8")
            (self.run / "03-answer.md").write_text("BLOCKED: need requirement\n", encoding="utf-8")
            return 0, "blocked output\n", False

        result, _ = self._run([], blocked)
        self.assertEqual(result, "abort")
        self.assertEqual(calls[0], 1)
        self.acceptance_mock.assert_not_called()
        self.assertEqual(self.state["stages"]["worker"]["status"], "blocked")
        self.assertEqual(self.state["repair_round"], 0)
        self.assertEqual((self.cwd / "work.txt").read_text(encoding="utf-8"), "base\n")


if __name__ == "__main__":
    unittest.main()
