# -*- coding: utf-8 -*-
"""Phase 4：迁移、TUI 只读接管、索引入库、CLI 参数。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

import nxs
from nexus_core import dag_engine, indexer, migrate
from nexus_core.db_ledger import Ledger
from nexus_core.paths import canonical_root


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        (self.root / ".nexus" / "tasks-export").mkdir(parents=True)
        (self.root / ".nexus" / "tasks").mkdir(parents=True)
        (self.root / ".nexus" / "tasks-export" / "T_1.md").write_text(
            "# Task: QA 验收\n\n"
            "- id: T_1\n- owner: human:local\n- universe: A\n"
            "- goal: 做一次验收\n- acceptance: 通过\n"
            "- test commands: pnpm build\n"
            "- budget: 100000 tokens / $2.00\n- status: done\n",
            encoding="utf-8")
        dag_engine.write_cards(self.root, [dag_engine.TaskCard(
            id="A", title="导出接口", goal="实现导出",
            acceptance="pytest", test_commands="pytest -q")])
        self.db = Path(self.tmp.name) / "nexus.db"
        ledger = Ledger(self.db)
        self.project_id = ledger.upsert_project(
            "demo", canonical_root(self.root))
        ledger.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_migrate_tasks_and_dry_run(self) -> None:
        report = migrate.migrate(db_path=self.db, scan_root=self.root)
        self.assertEqual(report["tasks"], 2)
        con = sqlite3.connect(self.db)
        rows = {row[0]: row for row in con.execute(
            "SELECT id, project_id, title, goal, status, acceptance,"
            " test_commands, budget_tokens, budget_usd FROM tasks")}
        con.close()
        self.assertIn("T_1", rows)
        self.assertIn("A", rows)
        self.assertEqual(rows["T_1"][3], "做一次验收")
        self.assertEqual(rows["T_1"][7], 100000)
        self.assertEqual(rows["A"][6], "pytest -q")

        before = len(rows)
        dry = migrate.migrate(db_path=self.db, scan_root=self.root, dry_run=True)
        self.assertEqual(dry["tasks"], 2)
        con = sqlite3.connect(self.db)
        after = con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        con.close()
        self.assertEqual(after, before)


class AttachTests(unittest.TestCase):
    def test_attach_snapshot_and_finish(self) -> None:
        run_id = "20261209-000000-000000-x"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ".nexus" / "runs" / run_id
            run.mkdir(parents=True)
            log = run / "run.log"
            log.write_text("line1\n", encoding="utf-8")
            (run / "state.json").write_text(
                json.dumps({"phase": "running", "stages": {}}), encoding="utf-8")

            offset, lines, state = nxs.attach_snapshot(root, run_id)
            self.assertEqual(lines, ["line1"])
            self.assertEqual(state["phase"], "running")
            offset, lines, _ = nxs.attach_snapshot(root, run_id, offset)
            self.assertEqual(lines, [])

            with log.open("a", encoding="utf-8") as handle:
                handle.write("line2\n")
            offset, lines, _ = nxs.attach_snapshot(root, run_id, offset)
            self.assertEqual(lines, ["line2"])

            (run / "state.json").write_text(
                json.dumps({"phase": "succeeded", "stages": {}}),
                encoding="utf-8")
            self.assertEqual(nxs._attach_run(root, run_id), 0)


class IndexerTests(unittest.TestCase):
    def test_events_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "nexus.db"
            indexer.index_run_start(root, "R1", "需求", db_path=db)
            indexer.index_run_finish(root, "R1", "succeeded", {
                "phase": "succeeded", "total_seconds": 1.2,
                "changes": {"count": 3}}, db_path=db)
            con = sqlite3.connect(db)
            types = [row[0] for row in con.execute(
                "SELECT type FROM events ORDER BY created_at")]
            projects = con.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            con.close()
            self.assertEqual(types, ["run_started", "run_finished"])
            self.assertEqual(projects, 1)


class DispatchForwardTests(unittest.TestCase):
    def test_forward_command(self) -> None:
        import nexus_dispatch

        cmd = nexus_dispatch.forward_command("给订单加导出")
        self.assertTrue(cmd[1].endswith("nxs.py"))
        self.assertEqual(cmd[-2:], ["--dag", "给订单加导出"])


class WorkerGuardTests(unittest.TestCase):
    def test_plan_guard_aborts_before_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / ".nexus" / "runs" / "20261209-000000-000000-x"
            run.mkdir(parents=True)
            state = {"repair_round": 0, "stages": {}, "phase": "planned"}
            stage = dict(nxs.STAGES[2])
            stage["cli"] = "codex"
            stage["alt_clis"] = []
            logfp = open(os.devnull, "w", encoding="utf-8")
            try:
                status, _ = nxs.run_worker_stage(
                    stage, root, run, "需求",
                    {"02-plan.md": "请直接修改 package-lock.json"},
                    "", False, False, logfp, state)
            finally:
                logfp.close()
            self.assertEqual(status, "abort")


class InboxResetTests(unittest.TestCase):
    def test_reset_clears_queues(self) -> None:
        from gui.editor import INBOX

        INBOX.submit("queued")
        INBOX.answer("1")
        INBOX.close()
        INBOX.reset()
        self.assertTrue(INBOX.lines.empty())
        self.assertTrue(INBOX.choices.empty())
        self.assertFalse(INBOX.gate_open.is_set())


class CliFlagTests(unittest.TestCase):
    def test_attach_enqueue_dag_flags(self) -> None:
        args = nxs.parse_args(["--attach", "--run-id",
                               "20261209-000000-000000-x"])
        self.assertTrue(args.attach)
        args = nxs.parse_args(["--enqueue", "加一个按钮"])
        self.assertTrue(args.enqueue)
        self.assertEqual(args.prompt, "加一个按钮")
        args = nxs.parse_args(["--dag", "大需求"])
        self.assertTrue(args.dag)
        args = nxs.parse_args(["--background", "需求"])
        self.assertTrue(args.background)
        args = nxs.parse_args(["--decompose-only", "需求"])
        self.assertTrue(args.decompose_only)
        args = nxs.parse_args(["--sandbox-backend", "docker", "需求"])
        self.assertEqual(args.sandbox_backend, "docker")


class BackgroundManagerTests(unittest.TestCase):
    def test_limits_high_risk_and_completion(self) -> None:
        from gui.background import BackgroundManager

        factory = lambda root, prompt: [
            sys.executable, "-c", "import time; time.sleep(0.3)"]
        manager = BackgroundManager(max_parallel=2, command_factory=factory)
        with tempfile.TemporaryDirectory() as a, \
                tempfile.TemporaryDirectory() as b, \
                tempfile.TemporaryDirectory() as c:
            ok, _ = manager.start(a, "加一个按钮")
            self.assertTrue(ok)
            ok, _ = manager.start(a, "再加一个按钮")
            self.assertFalse(ok)
            ok, _ = manager.start(b, "加一个按钮")
            self.assertTrue(ok)
            ok, _ = manager.start(c, "加一个按钮")
            self.assertFalse(ok)
            ok, message = manager.start(c, "强推一下")
            self.assertFalse(ok)
            self.assertIn("高危", message)
            time.sleep(0.6)
            manager.poll()
            self.assertEqual(manager.active(), [])
            manager.stop_all()

    def test_background_stream_tail(self) -> None:
        from gui.background import BackgroundManager

        code = (
            "import json,pathlib,time\n"
            "r=pathlib.Path('.nexus/runs/20261209-000000-000000-x')\n"
            "r.mkdir(parents=True, exist_ok=True)\n"
            "(r/'run.log').write_text('line1\\n', encoding='utf-8')\n"
            "(r/'state.json').write_text(json.dumps({'phase':'running',"
            "'stages':{'worker':{'status':'running'}}}), encoding='utf-8')\n"
            "time.sleep(0.5)\n"
        )
        events = []
        manager = BackgroundManager(
            max_parallel=1,
            command_factory=lambda root, prompt: [sys.executable, "-c", code],
            on_stream=lambda root, lines, state: events.append((lines, state)))
        with tempfile.TemporaryDirectory() as root:
            ok, _ = manager.start(root, "加一个按钮")
            self.assertTrue(ok)
            time.sleep(0.3)
            manager.poll()
            time.sleep(0.4)
            manager.poll()
            self.assertTrue(any("line1" in line for lines, _ in events
                                for line in lines))
            manager.stop_all()


class SandboxTests(unittest.TestCase):
    def test_backend_audit_shape(self) -> None:
        from nexus_core import sandbox

        status = sandbox.SandboxStatus(True, False, False, False, False)
        self.assertIn("codex-native=True", sandbox.summary(status))
        self.assertEqual(sandbox.verified_backend(), "codex-native")

    def test_docker_container_runs(self) -> None:
        from nexus_core import sandbox

        if not sandbox.docker_ready():
            self.skipTest("Docker daemon 不可用")
        result = sandbox.run_container(
            ["sh", "-lc", "echo container-ok"], Path.cwd(),
            image=sandbox.DOCKER_ALPINE, network="none", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertIn("container-ok", result.stdout)

    def test_docker_pwsh_script(self) -> None:
        from nexus_core import sandbox

        if not sandbox.docker_ready():
            self.skipTest("Docker daemon 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "check.ps1").write_text(
                "Write-Output pwsh-ok\n", encoding="utf-8")
            result = sandbox.run_pwsh_script(
                "check.ps1", root, image=sandbox.DOCKER_PWSH,
                network="none", timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            self.assertIn("pwsh-ok", result.stdout)

    def test_docker_acceptance_result(self) -> None:
        from nexus_core import sandbox

        if not sandbox.docker_ready():
            self.skipTest("Docker daemon 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / ".nexus" / "runs" / "20261209-000000-000000-x"
            run_dir.mkdir(parents=True)
            script = "Write-Output acceptance-ok\n"
            approval = nxs.AcceptanceApproval(
                nxs.acceptance_digest(script), True, "test")
            old = os.environ.get("NXS_SANDBOX_BACKEND")
            os.environ["NXS_SANDBOX_BACKEND"] = "docker"
            logfp = open(os.devnull, "w", encoding="utf-8")
            try:
                result = nxs.run_acceptance_result(
                    script, root, logfp, run_dir=run_dir, approval=approval)
            finally:
                logfp.close()
                if old is None:
                    os.environ.pop("NXS_SANDBOX_BACKEND", None)
                else:
                    os.environ["NXS_SANDBOX_BACKEND"] = old
            self.assertTrue(result.passed, result.reason)
            self.assertEqual(result.rc, 0)
            self.assertIn("acceptance-ok", result.output)

    def test_codex_native_containment_is_required(self) -> None:
        from checkpoints import CheckpointError

        safe = ["codex", "-s", "workspace-write", "-c",
                "sandbox_workspace_write.network_access=false"]
        policy = nxs.validate_worker_containment("codex", safe)
        self.assertTrue(policy["native_containment"])
        with self.assertRaises(CheckpointError):
            nxs.validate_worker_containment("claude", ["claude"])
        bypass = ["codex", "-s", "workspace-write", "-c",
                  "sandbox_workspace_write.network_access=false",
                  "--dangerously-bypass-approvals-and-sandbox"]
        with self.assertRaises(CheckpointError):
            nxs.validate_worker_containment("codex", bypass)


if __name__ == "__main__":
    unittest.main()
