from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import nxs
from acceptance_io import resolve_powershell
from checkpoints import CheckpointError


class ApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmp.name)
        self.script = "Write-Output 'acceptance ok'\nexit 0"
        self.log = io.StringIO()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_interactive_denial_spawns_nothing(self) -> None:
        with mock.patch("builtins.input", return_value="no"), \
                mock.patch.object(nxs.subprocess, "run") as spawn:
            passed = nxs.run_acceptance(
                self.script, self.cwd, self.log, self.cwd / "run", interactive=True)
        self.assertFalse(passed)
        spawn.assert_not_called()
        self.assertFalse((self.cwd / "run" / "acceptance.ps1").exists())
        self.assertIn("no process spawned", self.log.getvalue())

    def test_non_interactive_requires_exact_digest(self) -> None:
        digest = nxs.acceptance_digest(self.script)
        result = SimpleNamespace(returncode=0, stdout="ok\n", stderr="")
        with mock.patch.object(nxs.subprocess, "run", return_value=result) as spawn:
            passed = nxs.run_acceptance(
                self.script, self.cwd, self.log, self.cwd / "run",
                approved_sha256=digest, interactive=False)
        self.assertTrue(passed)
        spawn.assert_called_once()
        self.assertIn(str(self.cwd), spawn.call_args.kwargs["cwd"])
        self.assertTrue((self.cwd / "run" / "acceptance.ps1").is_file())

    def test_digest_mismatch_spawns_nothing(self) -> None:
        with mock.patch.object(nxs.subprocess, "run") as spawn:
            passed = nxs.run_acceptance(
                self.script, self.cwd, self.log, self.cwd / "run",
                approved_sha256="0" * 64, interactive=False)
        self.assertFalse(passed)
        spawn.assert_not_called()

    def test_auto_is_not_acceptance_approval(self) -> None:
        args = nxs.parse_args(["--auto"])
        self.assertTrue(args.auto)
        self.assertIsNone(args.approve_acceptance)
        with mock.patch.object(nxs.subprocess, "run") as spawn:
            passed = nxs.run_acceptance(
                self.script, self.cwd, self.log, self.cwd / "run",
                approved_sha256=args.approve_acceptance, interactive=False)
        self.assertFalse(passed)
        spawn.assert_not_called()

    def test_forged_approval_digest_cannot_spawn(self) -> None:
        approval = nxs.AcceptanceApproval("0" * 64, True, "digest")
        with mock.patch.object(nxs.subprocess, "run") as spawn, \
                mock.patch.object(nxs.hmac, "compare_digest",
                                  wraps=nxs.hmac.compare_digest) as compare:
            result = nxs.run_acceptance_result(
                self.script, self.cwd, self.log, self.cwd / "run", approval)
        self.assertFalse(result.passed)
        compare.assert_called_once_with(approval.digest, nxs.acceptance_digest(self.script))
        spawn.assert_not_called()

    def test_invalid_approval_fields_are_denied(self) -> None:
        digest = nxs.acceptance_digest(self.script)
        cases = (
            nxs.AcceptanceApproval(None, True, "test"),
            nxs.AcceptanceApproval(digest, "yes", "test"),
        )
        with mock.patch.object(nxs.subprocess, "run") as spawn:
            for approval in cases:
                with self.subTest(approval=approval):
                    result = nxs.run_acceptance_result(self.script, self.cwd, self.log,
                                                       self.cwd / "run", approval)
                    self.assertFalse(result.approved)
            spawn.assert_not_called()

    def test_preview_escapes_display_controls_and_preserves_digest(self) -> None:
        script = "Write-Output 'hello\u202eworld'"
        with mock.patch.object(nxs, "cprint") as print_line:
            approval = nxs.approve_acceptance(script, self.cwd, interactive=False)
        printed = "\n".join(str(call.args[0]) for call in print_line.call_args_list)
        self.assertIn(r"hello\u202eworld", printed)
        self.assertNotIn("\u202e", printed)
        self.assertEqual(approval.digest, nxs.acceptance_digest(script))

    def test_rejects_acceptance_directory_outside_project(self) -> None:
        digest = nxs.acceptance_digest(self.script)
        approval = nxs.AcceptanceApproval(digest, True, "test")
        with tempfile.TemporaryDirectory() as outside, \
                mock.patch.object(nxs.subprocess, "run") as spawn:
            run = Path(outside)
            result = nxs.run_acceptance_result(self.script, self.cwd, self.log, run, approval)
            self.assertFalse(result.approved)
            self.assertEqual(list(run.iterdir()), [])
            spawn.assert_not_called()

    def test_launcher_lookup_uses_absolute_path_outside_project(self) -> None:
        name = "pwsh.exe" if os.name == "nt" else "pwsh"
        (self.cwd / name).touch()
        with tempfile.TemporaryDirectory() as outside:
            expected = Path(outside) / name
            expected.touch()
            expected.chmod(0o700)
            with mock.patch("acceptance_io.os.get_exec_path", return_value=[".", str(self.cwd), outside]):
                self.assertEqual(resolve_powershell(self.cwd), expected.resolve())

    @unittest.skipUnless(os.name == "nt", "requires Windows file sharing")
    def test_windows_script_is_readable_but_write_protected_during_launch(self) -> None:
        digest = nxs.acceptance_digest(self.script)
        approval = nxs.AcceptanceApproval(digest, True, "test")
        run = self.cwd / "run"

        def launch(command, **kwargs):
            self.assertEqual(command[-2], "-File")
            self.assertEqual(Path(command[-1]), run.resolve() / "acceptance.ps1")
            self.assertIn(self.script, Path(command[-1]).read_text(encoding="utf-8-sig"))
            with self.assertRaises(PermissionError):
                with Path(command[-1]).open("ab"):
                    pass
            with self.assertRaises(PermissionError):
                run.rename(run.with_name("renamed"))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with mock.patch.object(nxs.subprocess, "run", side_effect=launch) as spawn:
            result = nxs.run_acceptance_result(self.script, self.cwd, self.log, run, approval)
        self.assertTrue(result.passed)
        spawn.assert_called_once()
        with (run / "acceptance.ps1").open("ab"):
            pass

    def test_codex_worker_command_has_native_networkless_containment(self) -> None:
        command = nxs._codex_args("prompt", False, self.cwd, {})
        self.assertIn("workspace-write", command)
        self.assertNotIn("--add-dir", command)
        policy = nxs.validate_worker_containment("codex", command)
        self.assertTrue(policy["native_containment"])
        self.assertIs(policy["network_access"], False)
        readonly = nxs._codex_args("prompt", True, self.cwd, {})
        self.assertIn("read-only", readonly)
        self.assertNotIn("sandbox_workspace_write.network_access=false", readonly)

    def test_later_flags_cannot_weaken_codex_containment(self) -> None:
        command = nxs._codex_args("prompt", False, self.cwd, {})
        for weaker in (
            command + ["-s", "danger-full-access"],
            command + ["-c", "sandbox_workspace_write.network_access=true"],
            command + ["--dangerously-bypass-approvals-and-sandbox"],
        ):
            with self.subTest(weaker=weaker[-2:]):
                with self.assertRaises(CheckpointError):
                    nxs.validate_worker_containment("codex", weaker)

    def test_native_nonzero_is_not_hidden_by_later_output(self) -> None:
        script = "cmd.exe /c exit 7\nWrite-Output 'must not pass'"
        digest = nxs.acceptance_digest(script)
        result = nxs.run_acceptance_result(
            script, self.cwd, self.log, self.cwd / "run",
            nxs.AcceptanceApproval(digest, True, "test"),
        )
        self.assertFalse(result.passed)
        self.assertNotEqual(result.rc, 0)

    def test_unsafe_profile_and_missing_codex_flag_fail_closed(self) -> None:
        with self.assertRaises(CheckpointError):
            nxs.validate_worker_containment("pi", ["pi", "-p", "prompt"])
        with self.assertRaises(CheckpointError):
            nxs.validate_worker_containment("codex", ["codex", "-s", "workspace-write"])

    def test_override_is_explicit_and_recorded(self) -> None:
        policy = nxs.validate_worker_containment(
            "pi", ["pi", "-p", "prompt"], allow_uncontained=True)
        state = {"stages": {}}
        nxs.record_worker_policy(state, policy, 1)
        self.assertTrue(state["worker_policy"]["uncontained_override"])
        self.assertFalse(state["worker_policy"]["native_containment"])
        self.assertEqual(state["worker_policy_history"][0]["attempt"], 1)

    def test_uncontained_worker_is_refused_before_stream_spawn(self) -> None:
        run = self.cwd / ".nexus" / "runs" / "20261128-000000"
        run.mkdir(parents=True)
        state = nxs.load_state(run)
        stage = dict(nxs.STAGES[2])
        stage["cli"] = "pi"
        with mock.patch.object(nxs, "build_cmd", return_value=["pi", "-p", "prompt"]), \
                mock.patch.object(nxs, "stream_run") as stream:
            result, _ = nxs.run_stage(
                2, stage, self.cwd, run, "task", {"02-plan.md": ""}, "", 1,
                False, False, self.log, state,
            )
        self.assertEqual(result, "abort")
        stream.assert_not_called()
        self.assertEqual(state["phase"], "aborted")

    def test_override_allows_worker_and_records_policy(self) -> None:
        run = self.cwd / ".nexus" / "runs" / "20261128-000000"
        run.mkdir(parents=True)
        state = nxs.load_state(run)
        stage = dict(nxs.STAGES[2])
        stage["cli"] = "pi"

        def fake_stream(*args, **kwargs):
            (run / "03-answer.md").write_text("done\n", encoding="utf-8")
            return 0, "done\n", False

        with mock.patch.object(nxs, "build_cmd", return_value=["pi", "-p", "prompt"]), \
                mock.patch.object(nxs, "stream_run", side_effect=fake_stream) as stream:
            result, _ = nxs.run_stage(
                2, stage, self.cwd, run, "task", {"02-plan.md": ""}, "", 1,
                False, False, self.log, state, allow_uncontained_worker=True,
            )
        self.assertEqual(result, "ok")
        stream.assert_called_once()
        self.assertTrue(state["worker_policy"]["uncontained_override"])
        self.assertTrue(nxs.load_state(run)["worker_policy"]["uncontained_override"])
        self.assertEqual(state["phase"], "succeeded")

    def test_verify_only_denial_spawns_nothing(self) -> None:
        run = self.cwd / ".nexus" / "runs" / "20261128-000000"
        run.mkdir(parents=True)
        (run / "state.json").write_text('{"stages": {}}', encoding="utf-8")
        (run / "02-plan.md").write_text(
            "## 验收命令\n```powershell\nWrite-Output ok\n```\n", encoding="utf-8")
        with mock.patch.object(nxs.sys, "stdin", SimpleNamespace(isatty=lambda: False)), \
                mock.patch.object(nxs.subprocess, "run") as spawn:
            rc = nxs._verify_only(self.cwd)
        self.assertEqual(rc, 1)
        spawn.assert_not_called()

    def test_verify_only_still_requires_approval(self) -> None:
        run = self.cwd / ".nexus" / "runs" / "20261128-000000"
        run.mkdir(parents=True)
        (run / "state.json").write_text('{"stages": {}}', encoding="utf-8")
        (run / "02-plan.md").write_text(
            "## 验收命令\n```powershell\nWrite-Output ok\n```\n", encoding="utf-8")
        script = nxs.acceptance_script((run / "02-plan.md").read_text(encoding="utf-8"))
        result = SimpleNamespace(returncode=0, stdout="ok\n", stderr="")
        with mock.patch.object(nxs.sys, "stdin", SimpleNamespace(isatty=lambda: False)), \
                mock.patch.object(nxs.subprocess, "run", return_value=result) as spawn:
            rc = nxs._verify_only(self.cwd, nxs.acceptance_digest(script))
        self.assertEqual(rc, 0)
        spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
