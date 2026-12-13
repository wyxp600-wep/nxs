# -*- coding: utf-8 -*-
"""GUI 生命周期探针：主测试进程不加载 Qt，全部在子进程验证。"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class GuiLifecycleTests(unittest.TestCase):
    def test_probe(self) -> None:
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(ROOT))
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tests" / "gui_lifecycle_probe.py")],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-4000:])
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
