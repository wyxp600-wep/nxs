from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

import nxs


CLI = Path(nxs.__file__).resolve()
SLOTS = {"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"]}
PLAN = """NEED_CONFIRM: no
CONFIDENCE: high

## 验收命令
""" + chr(96) * 3 + """powershell
if ((Get-Content -Raw -LiteralPath './fixture.txt').Trim() -ne 'ready') { exit 1 }
""" + chr(96) * 3 + "\n"


class CliReliabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.cwd = Path(self.scratch.name)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(CLI), "--cwd", str(self.cwd), *args],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=20, stdin=subprocess.DEVNULL)

    def test_unique_run_id_at_same_instant_and_legacy_compatibility(self) -> None:
        with mock.patch.object(nxs, "datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 28, 22)
            first = nxs.new_run_dir(self.cwd)
            second = nxs.new_run_dir(self.cwd)
        self.assertNotEqual(first, second)
        for run in (first, second):
            nxs.save_state(run, {})
            self.assertEqual(nxs.find_run_dir(self.cwd, run.name), run)
        legacy = first.parent / "20261128-210000"
        nxs.save_state(legacy, {})
        self.assertEqual(nxs.find_run_dir(self.cwd, legacy.name), legacy)
        self.assertEqual(nxs.latest_run_dir(self.cwd), max(first, second))
        self.assertIsNone(nxs.find_run_dir(self.cwd, "../" + first.name))

    def test_busy_project_blocks_new_task_and_releases_after_exit(self) -> None:
        with nxs.workspace_lock(self.cwd):
            result = self.cli("create a temporary file")
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("工作区已有 nxs 任务在运行", result.stdout)
            self.assertFalse((self.cwd / ".nexus" / "runs").exists())
        with nxs.workspace_lock(self.cwd):
            self.assertTrue((self.cwd / ".nexus" / "run.lock").exists())

    def test_git_subdirectory_shares_worktree_lock(self) -> None:
        (self.cwd / ".git").mkdir()
        inner = self.cwd / "src"
        inner.mkdir()
        with nxs.workspace_lock(self.cwd):
            with self.assertRaises(nxs.WorkspaceLockError):
                with nxs.workspace_lock(inner):
                    self.fail("subdirectory entered locked Git worktree")
        with nxs.workspace_lock(inner):
            self.assertFalse((inner / ".nexus").exists())

    def test_dry_run_previews_file_prompt_without_writing_workspace(self) -> None:
        args = nxs.parse_args(["--cwd", str(self.cwd), "--strategist", "gemini-bridge",
                               "--dry-run", "sample task"])
        with mock.patch.object(nxs, "resolve_launcher", return_value=(["fixture"], False)), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(nxs._main(args), 0)
        self.assertIn("prompt-strategist.md", output.getvalue())
        self.assertEqual(list(self.cwd.iterdir()), [])

    def test_named_resume_selects_older_run_and_preserves_newer_run(self) -> None:
        old = self.cwd / ".nexus" / "runs" / "20261128-220000"
        new = old.with_name("20261128-230000")
        old_state = {"requirement": "older request", "stages": {"strategist": {"status": "skipped"}}}
        nxs.save_state(old, old_state)
        nxs.save_state(new, {"requirement": "newer request"})
        newer = (new / "state.json").read_bytes()
        args = nxs.parse_args(["--resume", "--run-id", old.name])
        with mock.patch.object(nxs, "run_stage", return_value=("abort", "")) as stage, \
                redirect_stdout(io.StringIO()):
            rc = nxs._execute(args, SLOTS, self.cwd, "")
        self.assertEqual(rc, 1)
        self.assertEqual(stage.call_args.args[:1], (1,))
        self.assertEqual(stage.call_args.args[3:5], (old, "older request"))
        self.assertIn("older request", stage.call_args.args[5]["01-brief.md"])
        self.assertEqual((new / "state.json").read_bytes(), newer)
        self.assertFalse((new / "result.json").exists())

    def test_damaged_history_stops_before_resume_or_acceptance(self) -> None:
        run = self.cwd / ".nexus" / "runs" / "20261128-220000"
        run.mkdir(parents=True)
        state_file = run / "state.json"
        payload = b'{"stages":{"worker":null}}'
        state_file.write_bytes(payload)
        (run / "02-plan.md").write_text(PLAN, encoding="utf-8")

        for flags in (["--resume"], ["--stage", "3"], ["--verify-only"]):
            with self.subTest(flags=flags), \
                    mock.patch.object(nxs, "run_stage") as stage, \
                    mock.patch.object(nxs, "approve_acceptance") as approve, \
                    redirect_stdout(io.StringIO()) as output:
                args = nxs.parse_args(flags + ["--run-id", run.name])
                if args.verify_only:
                    rc = nxs._verify_only(self.cwd, run_id=run.name)
                else:
                    rc = nxs._execute(args, SLOTS, self.cwd, "")
                self.assertEqual(rc, 2)
                self.assertIn("运行状态无效", output.getvalue())
                stage.assert_not_called()
                approve.assert_not_called()

        self.assertEqual(state_file.read_bytes(), payload)
        self.assertFalse((run / "result.json").exists())
        self.assertFalse((run / "run.log").exists())
        self.assertIn("运行记录不可读取", nxs._last_run_summary(self.cwd))

    def test_quick_is_two_stages_with_low_effort_and_approval_preserved(self) -> None:
        args = nxs.parse_args(["--quick", "--approve-acceptance", "approved", "sample task"])
        self.assertTrue(args.fast)
        self.assertTrue(args.skip_strategist)
        self.assertFalse(args.no_acceptance)
        with mock.patch.object(nxs, "run_stage", side_effect=[("ok", PLAN), ("abort", "")]) as stage, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(nxs._execute(args, SLOTS, self.cwd, "sample task"), 1)
        self.assertEqual([call.args[0] for call in stage.call_args_list], [1, 2])
        self.assertEqual([call.kwargs["effort"] for call in stage.call_args_list], ["low", "low"])
        self.assertEqual(stage.call_args.kwargs["approved_acceptance"], "approved")

    def test_engine_assignment_reloads_at_each_stage_boundary(self) -> None:
        slots = {role: list(names) for role, names in SLOTS.items()}
        slots["worker"].append("pi")
        args = nxs.parse_args(["--auto", "create fixture.txt"])

        def run_stage(index, stage, *unused, **options):
            if index == 0:
                slots["strategist"] = ["codex"]
                slots["commander"] = ["pi"]
                self.assertEqual(stage["cli"], "agy")
                return "ok", "brief"
            if index == 1:
                self.assertEqual(stage["cli"], "pi")
                slots["commander"] = ["codex"]
                return "ok", PLAN
            self.assertEqual(stage["cli"], "codex")
            self.assertEqual(stage["repair_commander"]["cli"], "codex")
            self.assertEqual(stage["alt_clis"].pop(), "pi")
            return "abort", ""

        with mock.patch.object(nxs, "run_stage", side_effect=run_stage) as stage, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(nxs._execute(args, slots, self.cwd, "create fixture.txt"), 1)
        self.assertEqual(stage.call_count, 3)
        self.assertEqual(slots["worker"], ["codex", "pi"])

    def test_new_result_codes_match_run_outcomes(self) -> None:
        scenarios = [
            ("passed", True, False, "succeeded", 0),
            ("passed", False, False, "already_satisfied", 0),
            ("skipped", False, False, "failed", 1),
            (None, False, True, "cancelled", 130),
        ]
        for acceptance, changed, cancelled, status, exit_code in scenarios:
            with self.subTest(status=status), tempfile.TemporaryDirectory(dir=self.cwd) as folder:
                cwd = Path(folder)
                args = nxs.parse_args(["sample task"])

                def finish(idx, stage, _cwd, run, _input, _upstream, _note, _retries,
                           _auto, _interactive, _log, state, **kwargs):
                    self.assertEqual(json.loads((run / "result.json").read_text(encoding="utf-8"))
                                     ["status"], "running")
                    if idx == 2 and cancelled:
                        raise KeyboardInterrupt
                    if idx == 2:
                        if changed:
                            (cwd / "fixture.txt").write_text("ready\n", encoding="utf-8")
                        state["acceptance"] = {"status": acceptance}
                        nxs.transition_state(run, state, nxs.RunPhase.SUCCEEDED)
                    return "ok", "stage output"

                with mock.patch.object(nxs, "run_stage", side_effect=finish), \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(nxs._execute(args, SLOTS, cwd, "sample task"), exit_code)
                run = nxs.latest_run_dir(cwd)
                result = json.loads((run / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["run_id"], run.name)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["exit_code"], exit_code)
                self.assertEqual(result["acceptance"], acceptance)
                self.assertEqual(result["changed_count"], None if cancelled else int(changed))

    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"),
                         "real acceptance requires PowerShell")
    def test_quick_real_child_processes_and_approved_acceptance_publish_result(self) -> None:
        script = nxs.acceptance_script(PLAN)
        args = nxs.parse_args(["--cwd", str(self.cwd), "--quick", "--approve-acceptance",
                               nxs.acceptance_digest(script), "create fixture.txt"])
        mock_worker = (
            "from pathlib import Path\n"
            "import sys\n"
            "Path('fixture.txt').write_text('ready\\n', encoding='utf-8')\n"
            "Path('nxs-preview.html').write_text('<button>ready</button>', encoding='utf-8')\n"
            "Path(sys.argv[1]).write_text('done\\n', encoding='utf-8')\n"
            "print('done')\n"
        )

        def command(stage, _prompt, _cwd, _prompt_file, ctx):
            if stage["key"] == "commander":
                return [sys.executable, "-B", "-c",
                        "print(" + repr(PLAN) + ")"]
            if stage["slot"] == "strategist":
                answer = json.dumps({
                    "verdict": "pass",
                    "summary": "独立核对通过",
                    "evidence": ["fixture.txt", "验收退出码 0"],
                }, ensure_ascii=False)
                event = json.dumps({
                    "event": "result",
                    "result": {"status": "success", "response": answer},
                }, ensure_ascii=False)
                return [sys.executable, "-B", "-c",
                        "print(" + repr(event) + ")"]
            return [sys.executable, "-B", "-c", mock_worker, str(ctx["answer_file"]),
                    "-s", "workspace-write", "-c", "sandbox_workspace_write.network_access=false"]

        with mock.patch.dict(os.environ, {"PYTHONIOENCODING": "utf-8"}), \
                mock.patch.object(nxs.sys, "stdin", io.StringIO()), \
                mock.patch.object(nxs, "build_cmd", side_effect=command), \
                mock.patch.object(nxs, "validate_worker_containment", return_value={
                    "cli": "codex", "native_containment": True,
                    "mode": "workspace-write", "network_access": False,
                    "uncontained_override": False, "override_requested": False,
                }), \
                mock.patch.object(nxs, "needs_file_prompt", return_value=False), \
                redirect_stdout(io.StringIO()) as output:
            rc = nxs._main(args)
        self.assertEqual(rc, 0, output.getvalue())
        run = nxs.latest_run_dir(self.cwd)
        result = json.loads((run / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["status"], result["acceptance"], result["changed_count"]),
                         ("succeeded", "passed", 2))
        snapshot = nxs.load_state(run)["candidate_artifact"]
        self.assertEqual((run / snapshot).read_text(encoding="utf-8"), "<button>ready</button>")
        self.assertEqual((self.cwd / "fixture.txt").read_text(encoding="utf-8"), "ready\n")
        self.assertFalse((run / "prompt-strategist.md").exists())

    def test_doctor_respects_nonzero_version_and_opt_in_probe(self) -> None:
        failure = subprocess.CompletedProcess(["fixture"], 7, "", "fixture failed")
        success = subprocess.CompletedProcess(["fixture"], 0, "fixture 1.0", "")
        with mock.patch.object(nxs, "resolve_launcher", return_value=(["fixture"], False)), \
                mock.patch.object(nxs.subprocess, "run", return_value=failure) as run, \
                mock.patch.object(nxs, "skill_stats", return_value=[]), \
                mock.patch.object(nxs, "probe_model", return_value=(True, "")) as probe, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(nxs.doctor(SLOTS), 1)
            self.assertIn("退出码 7", output.getvalue())
            self.assertNotIn("启动通过", output.getvalue())
            probe.assert_not_called()
            run.return_value = success
            self.assertEqual(nxs.doctor(SLOTS, probe=True), 0)
            self.assertEqual({call.args[0] for call in probe.call_args_list},
                             {"agy", "claude", "codex"})
            self.assertIn("模型可调用", output.getvalue())
