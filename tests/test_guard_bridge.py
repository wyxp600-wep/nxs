from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import guard_bridge

FAKE_GUARD = '''import json, os, sys
root = os.environ.get("DEMO_ROOT", "")
args = sys.argv[1:]
if args and args[0] == "resolve":
    print(json.dumps({
        "path": args[-1],
        "project_id": "demo",
        "role": "active",
        "active_root": root,
        "is_active": True,
        "is_copy": False,
        "in_runs_base": False,
    }))
elif args and args[0] == "check":
    deny = os.environ.get("DEMO_DENY") == "1"
    reason = ("目标不是 active 根\\n正确 active 根：" + root) if deny else ""
    print(json.dumps({
        "decision": "deny" if deny else "allow",
        "reason": reason,
        "project_id": "demo",
        "active_root": root,
        "path": args[-1],
        "role": "active",
    }))
else:
    print("{}")
'''


class GuardBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "src").mkdir()
        (self.root / ".project-id").write_text(
            json.dumps({"project_id": "demo", "instance_id": "inst-1"}), encoding="utf-8"
        )
        self.fake = self.root / "fake_guard.py"
        self.fake.write_text(FAKE_GUARD, encoding="utf-8")
        self.env = {
            "AGENT_GUARD_BIN": str(self.fake),
            "AGENT_GUARD_NODE": sys.executable,
            "DEMO_ROOT": str(self.root),
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_resolve_and_active_root(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            info = guard_bridge.resolve(self.root)
            self.assertEqual(info["project_id"], "demo")
            self.assertEqual(guard_bridge.active_root(self.root), self.root.resolve())

    def test_absolutize_handoff_files(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            files, root = guard_bridge.absolutize(["src/a.py", "C:/abs/b.py"], self.root)
            self.assertEqual(root, self.root.resolve())
            self.assertEqual(files[0], str((self.root / "src" / "a.py").resolve()))
            self.assertTrue(files[1].endswith("b.py"))

    def test_assignment_relative_to_nested_task_directory(self) -> None:
        workspace = self.root / "outputs" / "sample"
        workspace.mkdir(parents=True)
        with mock.patch.dict(os.environ, self.env, clear=False):
            files, root = guard_bridge.absolutize(["orders.csv"], workspace)
        self.assertEqual(root, self.root.resolve())
        self.assertEqual(files, [str(workspace.resolve() / "orders.csv")])

    def test_contract_keeps_relative_copy(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            contract = guard_bridge.absolutize_contract(
                {"files": ["src/a.py"], "steps": ["x"], "verify": ["y"]}, self.root
            )
            self.assertEqual(contract["files_rel"], ["src/a.py"])
            self.assertEqual(contract["files"][0], str((self.root / "src" / "a.py").resolve()))
            self.assertEqual(contract["active_root"], str(self.root.resolve()))

    def test_preflight_allow_and_deny(self) -> None:
        with mock.patch.dict(os.environ, self.env, clear=False):
            ok, reason = guard_bridge.preflight(self.root)
            self.assertTrue(ok)
            self.assertEqual(reason, "")
        with mock.patch.dict(os.environ, {**self.env, "DEMO_DENY": "1"}, clear=False):
            ok, reason = guard_bridge.preflight(self.root)
            self.assertFalse(ok)
            self.assertIn("active 根", reason)

    def test_stamp_snapshot_copies_fingerprint(self) -> None:
        base = self.root / "run" / "base"
        run = self.root / "run"
        with mock.patch.dict(os.environ, self.env, clear=False):
            guard_bridge.stamp_snapshot(self.root, base, run)
        self.assertTrue((base / ".project-id").is_file())
        self.assertTrue((run / "guard.json").is_file())


if __name__ == "__main__":
    unittest.main()
