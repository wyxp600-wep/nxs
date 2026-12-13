# -*- coding: utf-8 -*-
"""Phase 1 无头底座：路径、配置、账本、锁、Git ref、监督器。"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus_core import config_schema, git_refs, paths
from nexus_core.db_ledger import Ledger
from nexus_core.lock_manager import LockHeld, WorkspaceLock, is_held, read_metadata
from nexus_core.supervisor import EngineBusy, EngineSupervisor


class PathsTests(unittest.TestCase):
    def test_canonical_root_and_iso(self) -> None:
        text = paths.canonical_root(Path.cwd())
        if os.name == "nt":
            self.assertTrue(text.startswith("\\\\?\\"))
        self.assertTrue(paths.now_iso().endswith("+08:00"))
        self.assertRegex(paths.next_id("proj"), r"^proj_\d+_\d+$")


class ConfigTests(unittest.TestCase):
    def test_roundtrip_preserves_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ".nexus" / "config.json"
            path.parent.mkdir()
            path.write_text(json.dumps({
                "name": "demo", "custom": {"keep": 1},
                "engines": {"worker": "gemini"},
            }), encoding="utf-8")
            config = config_schema.load(root)
            self.assertEqual(config["custom"], {"keep": 1})
            self.assertEqual(config["engines"]["worker"], "gemini")
            self.assertEqual(config["engines"]["commander"], "codex")
            self.assertIn("guardRules", config)
            config_schema.save(root, config)
            again = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(again["custom"], {"keep": 1})


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "nexus.db"
        self.ledger = Ledger(self.db)

    def tearDown(self) -> None:
        self.ledger.close()
        self.tmp.cleanup()

    def test_schema_and_roundtrip(self) -> None:
        root = paths.canonical_root(self.tmp.name)
        first = self.ledger.upsert_project("demo", root)
        second = self.ledger.upsert_project("demo-renamed", root)
        self.assertEqual(first, second)

        self.ledger.record_event(first, "agent_spawned", {"stage": "strategist"})
        self.ledger.record_audit(first, "agent", "nxs", "run", "demo", "allow")
        self.ledger.record_telemetry(first, "claude", "test", input_tokens=12)
        self.ledger.set_setting("theme", "dark")
        self.ledger.set_feature(first, "detox", {"enabled": True})
        self.assertEqual(self.ledger.get_setting("theme"), "dark")
        self.assertEqual(self.ledger.feature(first, "detox"), {"enabled": True})

        self.ledger.acquire_workspace_lock(first, "run-1", os.getpid(), "x")
        self.assertEqual(len(self.ledger.workspace_locks()), 1)
        self.ledger.heartbeat_workspace_lock(first)
        self.ledger.release_workspace_lock(first)
        self.assertEqual(self.ledger.workspace_locks(), [])

        rows = self.ledger.call(lambda conn: conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        names = {row["name"] for row in rows}
        for table in ("projects", "tasks", "events", "telemetry_usage",
                      "audit_log", "settings", "feature_mirror", "workspace_locks"):
            self.assertIn(table, names)


class LockTests(unittest.TestCase):
    def test_lock_metadata_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with WorkspaceLock(root, run_id="run-42"):
                self.assertTrue(is_held(root))
                self.assertEqual(read_metadata(root).get("run_id"), "run-42")
                with self.assertRaises(LockHeld):
                    WorkspaceLock(root).acquire()
            self.assertFalse(is_held(root))
            self.assertEqual(read_metadata(root), {})


class GitRefTests(unittest.TestCase):
    def test_manifest_maps_to_run_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "init"], check=True)
            tree = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"],
                                  capture_output=True, text=True, check=True).stdout.strip()

            run_dir = root / ".nexus" / "runs" / "20261209-000000-000000-test"
            checkpoint = run_dir / "checkpoints" / "CODE-abc"
            checkpoint.mkdir(parents=True)
            manifest = checkpoint / "manifest.json"
            manifest.write_text(json.dumps({
                "version": 1, "kind": "git", "root": str(root),
                "checkpoint_dir": str(checkpoint), "tree": tree,
            }), encoding="utf-8")

            created = git_refs.sync_manifest(root, run_dir.name, manifest)
            self.assertTrue(created)
            ref = "refs/nexus/runs/20261209-000000-000000-test/code-01"
            self.assertEqual(git_refs.ref_tree(root, ref), tree)
            self.assertEqual(git_refs.ref_tree(
                root, "refs/nexus/runs/20261209-000000-000000-test/latest"), tree)


class NxsIntegrationTests(unittest.TestCase):
    def test_workspace_lock_metadata(self) -> None:
        import nxs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with nxs.workspace_lock(root, run_id="run-meta"):
                self.assertEqual(nxs.read_lock_metadata(root).get("run_id"),
                                 "run-meta")
            self.assertEqual(nxs.read_lock_metadata(root), {})

    def test_mark_run_interrupted(self) -> None:
        import nxs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = nxs.new_run_dir(root)
            nxs.write_run_state(run / "state.json",
                                nxs.normalize_state({"phase": "running",
                                                     "stages": {}}))
            self.assertTrue(nxs.mark_run_interrupted(root, run.name))
            state = nxs.read_run_state(run / "state.json")
            self.assertEqual(state["phase"], "interrupted")


class ProcessJobTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows console flags")
    def test_desktop_children_hide_the_console_and_keep_process_groups(self) -> None:
        from nexus_core import process_job

        with patch.dict(os.environ, {"NXS_GUI": "0", "NXS_BACKGROUND": "0"}):
            self.assertEqual(process_job.creation_flags(), subprocess.CREATE_NEW_PROCESS_GROUP)
            self.assertEqual(process_job.creation_flags(new_group=False), 0)
            for mode in ("NXS_GUI", "NXS_BACKGROUND"):
                with patch.dict(os.environ, {mode: "1"}):
                    self.assertEqual(process_job.creation_flags(),
                                     subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
                    self.assertEqual(process_job.creation_flags(new_group=False), subprocess.CREATE_NO_WINDOW)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object")
    def test_job_kills_child_tree(self) -> None:
        from nexus_core import process_job

        proc = subprocess.Popen(["cmd", "/c", "ping", "-n", "30", "127.0.0.1"],
                                creationflags=process_job.creation_flags())
        try:
            if not process_job.JOBS.assign(proc, Path.cwd()):
                self.skipTest("当前环境不允许 AssignProcessToJobObject")
            time.sleep(0.2)
            self.assertTrue(process_job.JOBS.terminate(Path.cwd()))
            proc.wait(timeout=5)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()


class SupervisorTests(unittest.TestCase):
    def test_project_serial_and_global_cancel(self) -> None:
        sup = EngineSupervisor(max_parallel=2)
        gate = {}
        started = []

        def work(cancel):
            started.append(time.time())
            while not cancel.is_set():
                time.sleep(0.02)
            gate["done"] = True

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            sup.submit(a, work, name="a")
            with self.assertRaises(EngineBusy):
                sup.submit(a, work, name="a")
            sup.submit(b, work, name="b")
            deadline = time.time() + 3
            while time.time() < deadline and len(sup.active()) < 2:
                time.sleep(0.02)
            self.assertEqual(len(sup.active()), 2)
            sup.cancel_all(timeout=2)
            self.assertTrue(gate.get("done"))
            self.assertEqual(sup.active(), [])
            sup.shutdown()


if __name__ == "__main__":
    unittest.main()
