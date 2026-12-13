from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from checkpoints import build_patch, diff_manifests, scan_workspace, snapshot_workspace


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stdout}{result.stderr}")
    return result.stdout


class GitLightSnapshotTests(unittest.TestCase):
    def test_patch_without_base_uses_baseline_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init")
            git(root, "config", "user.email", "test@example.com")
            git(root, "config", "user.name", "Test")
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            git(root, "add", "a.txt")
            git(root, "commit", "-m", "init")

            baseline = scan_workspace(root, copy_to=None)
            tree = snapshot_workspace(root).fingerprint
            (root / "a.txt").write_text("hello\nworld\n", encoding="utf-8")
            final = scan_workspace(root, cache_manifest=baseline)
            changes = diff_manifests(baseline, final)

            patch, skipped = build_patch(changes, root, None, tree)
            self.assertEqual(skipped, [])
            self.assertIn("+world", patch)


if __name__ == "__main__":
    unittest.main()
