# -*- coding: utf-8 -*-
"""agy 只读钩子：脚本判定、工作区安装/恢复、环境变量透传。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import nxs

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "nxs_readonly_hook.py"


def call_hook(payload: object, readonly: bool = True) -> dict:
    env = dict(os.environ)
    env.pop("NXS_READONLY", None)
    if readonly:
        env["NXS_READONLY"] = "1"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload), capture_output=True, text=True,
        encoding="utf-8", env=env, timeout=20)
    return json.loads(proc.stdout)


class HookScriptTests(unittest.TestCase):
    def test_readonly_denies_write_and_allows_read(self) -> None:
        self.assertEqual(
            call_hook({"toolCall": {"name": "write_file"}})["decision"], "deny")
        self.assertEqual(
            call_hook({"toolCall": {"name": "replace_file_content"}})["decision"], "deny")
        self.assertEqual(
            call_hook({"toolCall": {"name": "run_command"}})["decision"], "deny")
        self.assertEqual(
            call_hook({"toolCall": {"name": "call_mcp_tool"}})["decision"], "deny")
        self.assertEqual(
            call_hook({"toolCall": {"name": "read_file"}})["decision"], "allow")
        self.assertEqual(
            call_hook({"toolCall": {"name": "grep_search"}})["decision"], "allow")

    def test_without_env_explicitly_allows_everything(self) -> None:
        self.assertEqual(
            call_hook({"toolCall": {"name": "write_file"}}, readonly=False)["decision"],
            "allow")

    def test_unknown_or_broken_input_is_safe(self) -> None:
        self.assertEqual(
            call_hook({"toolCall": {}})["decision"], "deny")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)], input="not json",
            capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "NXS_READONLY": "1"}, timeout=20)
        self.assertEqual(json.loads(proc.stdout)["decision"], "allow")


class ReadonlyHookInstallTests(unittest.TestCase):
    def test_created_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            with nxs.readonly_hook(cwd) as installed:
                self.assertTrue(installed)
                path = cwd / ".agents" / "hooks.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                entry = data["nxs-readonly"]["PreToolUse"][0]
                self.assertEqual(entry["matcher"], "*")
                self.assertEqual(entry["hooks"][0]["type"], "command")
                self.assertIn("nxs_readonly_hook.py", entry["hooks"][0]["command"])
            self.assertFalse((cwd / ".agents" / "hooks.json").exists())
            self.assertFalse((cwd / ".agents").exists())

    def test_existing_file_is_restored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            path = cwd / ".agents" / "hooks.json"
            path.parent.mkdir(parents=True)
            original = '{\n  "other": {"Stop": []}\n}\n'
            path.write_text(original, encoding="utf-8")
            with nxs.readonly_hook(cwd):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIn("nxs-readonly", data)
                self.assertIn("other", data)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_stale_hook_from_killed_run_is_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            path = cwd / ".agents" / "hooks.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "nxs-readonly": {"PreToolUse": [{
                    "matcher": "*",
                    "hooks": [{"type": "command",
                               "command": "python nxs_readonly_hook.py"}]}]},
                "other": {"Stop": []},
            }, ensure_ascii=False), encoding="utf-8")
            with nxs.readonly_hook(cwd):
                self.assertIn("nxs-readonly",
                              json.loads(path.read_text(encoding="utf-8")))
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("nxs-readonly", data)
            self.assertIn("other", data)

    def test_invalid_existing_file_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            path = cwd / ".agents" / "hooks.json"
            path.parent.mkdir(parents=True)
            path.write_text("{broken", encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                with nxs.readonly_hook(cwd) as installed:
                    self.assertFalse(installed)
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")


class EnvPropagationTests(unittest.TestCase):
    def test_env_extra_reaches_child_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = "import os; print(os.environ.get('NXS_READONLY', ''))"
            with (root / "run.log").open("w", encoding="utf-8") as log:
                with redirect_stdout(io.StringIO()):
                    rc, text, timed = nxs.stream_run(
                        [sys.executable, "-c", script], root, 20, "", log,
                        label="测试", manage_input=False, collect_input=False,
                        env_extra={"NXS_READONLY": "1"})
            self.assertFalse(timed)
            self.assertIn("1", text)
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
