from __future__ import annotations

import io
import json
import queue
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import checkpoints
from codex_session import CodexSession
from events import InputEvent, OutputEvent, Segment
import nxs
import repl
import tui
import ui


class UpgradeTests(unittest.TestCase):
    def test_interrupt_after_acceptance_preserves_completed_result(self):
        def accepted(_args, _cwd, run, state, *_rest):
            nxs.transition_state(run, state, nxs.RunPhase.RUNNING)
            nxs.transition_state(run, state, nxs.RunPhase.ACCEPTANCE)
            state["acceptance"] = {"status": "passed", "exit_code": 0}
            nxs.transition_state(run, state, nxs.RunPhase.SUCCEEDED)
            nxs.finish_run(run, state, "succeeded", 0, 1.0)
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(nxs, "_continue_run", side_effect=accepted):
            cwd = Path(tmp)
            args = nxs.parse_args(["--cwd", str(cwd), "task"])
            self.assertEqual(nxs._execute(args, {}, cwd, "task"), 0)
            run, = (cwd / ".nexus" / "runs").iterdir()
            result = json.loads((run / "result.json").read_text(encoding="utf-8"))
            state = json.loads((run / "state.json").read_text(encoding="utf-8"))

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["acceptance"], "passed")
        self.assertEqual(state["result_status"], "succeeded")
        self.assertEqual(state["phase"], "succeeded")

    def test_project_handoff_is_structured_and_bounded(self):
        fence = chr(96) * 3
        handoff = fence + "nxs-handoff\n" + json.dumps({
            "files": ["src/test.py"], "steps": ["Add test"], "verify": ["python -m unittest"],
        }) + "\n" + fence
        result = nxs.build_prompt(nxs.STAGES[1], Path.cwd(), "task", {
            "01-brief.md": "Unrelated upstream transcript\n" + handoff,
        })
        self.assertIn("src/test.py", result)
        self.assertNotIn("Unrelated upstream transcript", result)
        self.assertIsNone(nxs.parse_architecture(handoff.replace("src/test.py", "../secret")))
        self.assertTrue(nxs.parse_args(["-c"]).resume)

    def test_file_checkpoint_preview_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            path = project / "fixture.txt"
            path.write_text("old", encoding="utf-8")
            manifest = checkpoints.create_checkpoint(project, nxs.new_run_dir(project), "CODE-1")
            path.write_text("new", encoding="utf-8")
            fingerprint, rows = checkpoints.preview_checkpoint(project, manifest)
            self.assertEqual(rows, [("还原", "fixture.txt")])
            path.write_text("external", encoding="utf-8")
            with self.assertRaises(checkpoints.CheckpointConflict):
                checkpoints.restore_checkpoint(project, manifest, expected_current=fingerprint)
            self.assertEqual(path.read_text(encoding="utf-8"), "external")
            current, _ = checkpoints.preview_checkpoint(project, manifest)
            checkpoints.restore_checkpoint(project, manifest, expected_current=current)
            self.assertEqual(path.read_text(encoding="utf-8"), "old")

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_git_preview_detects_same_mode_edits_and_preserves_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            def git(*command):
                return subprocess.check_output(["git", "-C", tmp, *command], stderr=subprocess.DEVNULL)
            git("init", "-q")
            (project / ".gitignore").write_text("excluded.txt\n", encoding="utf-8")
            path = project / "fixture.txt"
            path.write_text("staged", encoding="utf-8")
            (project / "excluded.txt").write_text("irrelevant", encoding="utf-8")
            git("add", "--", ".gitignore", path.name)
            original_index = git("ls-files", "--stage")
            self.assertFalse(repl.FileCandidateProvider(project).candidates("excluded"))
            path.write_text("before", encoding="utf-8")
            manifest = checkpoints.create_checkpoint(project, nxs.new_run_dir(project), "CODE-1")
            path.write_text("after", encoding="utf-8")
            current, rows = checkpoints.preview_checkpoint(project, manifest)
            self.assertEqual(rows, [("还原", "fixture.txt")])
            checkpoints.restore_checkpoint(project, manifest, expected_current=current)
            self.assertEqual(path.read_text(encoding="utf-8"), "before")
            self.assertEqual(git("ls-files", "--stage"), original_index)

    def test_codex_adapter_mediates_real_subprocess(self):
        fixture = """
import json, sys
def receive(): return json.loads(sys.stdin.readline())
def send(message): print(json.dumps(message), flush=True)
assert receive()['method']=='initialize'
send({'id':1, 'result':{}})
assert receive()['method']=='initialized'
thread=receive()
assert thread['params']['approvalPolicy']=='untrusted'
send({'id':2, 'result':{'thread':{'id':'thread'}}})
turn=receive()
assert not turn['params']['sandboxPolicy']['networkAccess']
send({'id':3, 'result':{'turn':{'id':'turn'}}})
send({'id':'gate','method':'item/commandExecution/requestApproval',
      'params':{'threadId':'thread','turnId':'turn','itemId':'item',
                'command':'pytest tests','cwd':'.'}})
assert receive()=={'id':'gate','result':{'decision':'decline'}}
steer=receive()
assert steer['method']=='turn/steer' and '只跑一个测试' in steer['params']['input'][0]['text']
send({'method':'item/completed','params':{'item':{'type':'agentMessage','text':'fixture ran'}}})
send({'method':'turn/completed','params':{'turn':{'id':'turn','status':'completed'}}})
"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            path = work / "provider.py"
            path.write_text(fixture, encoding="utf-8")
            keys = queue.SimpleQueue()
            protocol = CodexSession(work, "test scheduler")
            log = io.StringIO()

            def responds(*_, **__):
                for key in (
                    InputEvent("text", "3"), InputEvent("text", "只跑一个测试"),
                    InputEvent("key", "ENTER"),
                ):
                    keys.put(key)

            with patch.object(ui, "notify", side_effect=responds), patch.object(nxs, "cprint"):
                rc, answer, timed_out = nxs.stream_run(
                    [sys.executable, "-B", str(path)], work, 5, "", log,
                    protocol=protocol, input_queue=keys,
                )
            self.assertEqual(rc, 0)
            self.assertFalse(timed_out)
            self.assertIn("fixture ran", answer)
            self.assertEqual(protocol.answer, "fixture ran")



    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 is required")
    def test_acceptance_failure_is_replanned_after_restore(self):
        shell = (
            "if ((Get-Content -LiteralPath './fixture.txt' -Raw).Trim() -ne 'fixed') { exit 7 }\n"
            "exit 0"
        )
        fence = chr(96) * 3
        plan = f"## 验收命令\n{fence}powershell\n{shell}\n{fence}"
        script = nxs.acceptance_script(plan)
        self.assertTrue(script)
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "fixture.txt"
            source.write_text("baseline", encoding="utf-8")
            run = nxs.new_run_dir(project)
            state = checkpoints.normalize_state({})
            stages = []
            def execute(*args, **kwargs):
                stages.append("worker")
                self.assertEqual(source.read_text(encoding="utf-8"), "baseline")
                source.write_text("wrong" if len(stages) == 1 else "fixed", encoding="utf-8")
                return nxs.WorkerAttempt(True, "done", 0, False, 0)
            def revise(*args, **kwargs):
                stages.append("commander")
                self.assertIn("退出码", args[6])
                self.assertEqual(source.read_text(encoding="utf-8"), "baseline")
                return "ok", plan
            stage = dict(nxs.STAGES[2], cli="codex", repair_commander=dict(nxs.STAGES[1], cli="claude"))
            with patch.object(nxs, "_run_single_attempt", side_effect=execute), \
                    patch.object(nxs, "run_stage", side_effect=revise), patch.object(nxs, "cprint"):
                status, _ = nxs.run_worker_stage(
                    stage, project, run, "repair fixture", {"02-plan.md": plan}, "",
                    False, False, io.StringIO(), state, approved_acceptance=nxs.acceptance_digest(script),
                )
            self.assertEqual(status, "ok")
            self.assertEqual(stages, ["worker", "commander", "worker"])
            self.assertEqual(state["repair_round"], 1)
            self.assertEqual(state["acceptance"]["status"], "passed")
            self.assertEqual(source.read_text(encoding="utf-8"), "fixed")
            self.assertEqual(len(list((run / "checkpoints").glob("ACCEPT-*/manifest.json"))), 2)
