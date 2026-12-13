from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from checkpoints import (
    CheckpointConflict,
    CheckpointError,
    CheckpointManifest,
    create_checkpoint,
    diff_manifests,
    restore_checkpoint,
    scan_workspace,
    snapshot_workspace,
)


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=30)
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stdout}{result.stderr}")
    return result.stdout


class GitCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.run = Path(self.tmp.name) / "run"
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "checkpoint@example.invalid")
        git(self.root, "config", "user.name", "Checkpoint Test")
        (self.root / "tracked.txt").write_text("base\n", encoding="utf-8")
        (self.root / "deleted.txt").write_text("delete me\n", encoding="utf-8")
        (self.root / "worker-deleted.txt").write_text("restore me\n", encoding="utf-8")
        (self.root / "binary.bin").write_bytes(bytes(range(256)))
        (self.root / "staged.txt").write_text("head\n", encoding="utf-8")
        (self.root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        (self.root / ".nexus").mkdir()
        (self.root / ".nexus" / "keep.txt").write_text("runtime-base\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_git_restores_dirty_untracked_deleted_binary_and_preserves_real_index(self) -> None:
        (self.root / "tracked.txt").write_text("dirty before checkpoint\n", encoding="utf-8")
        (self.root / "deleted.txt").unlink()
        (self.root / "untracked.txt").write_text("untracked before checkpoint\n", encoding="utf-8")
        (self.root / "staged.txt").write_text("staged before checkpoint\n", encoding="utf-8")
        git(self.root, "add", "staged.txt")
        (self.root / "ignored.txt").write_text("ignored before\n", encoding="utf-8")
        (self.root / ".nexus" / "keep.txt").write_text("runtime-before\n", encoding="utf-8")
        manifest = create_checkpoint(self.root, self.run)
        self.assertEqual(manifest.kind, "git")
        self.assertTrue(Path(manifest.ref).name)

        (self.root / "tracked.txt").write_text("worker\n", encoding="utf-8")
        (self.root / "deleted.txt").write_text("worker resurrected\n", encoding="utf-8")
        (self.root / "worker-deleted.txt").unlink()
        (self.root / "untracked.txt").write_text("worker untracked\n", encoding="utf-8")
        (self.root / "binary.bin").write_bytes(b"worker binary")
        (self.root / ".gitignore").write_text("ignored.txt\n# worker\n", encoding="utf-8")
        (self.root / "staged.txt").write_text("worker staged\n", encoding="utf-8")
        git(self.root, "add", "staged.txt")
        (self.root / "worker-added.txt").write_text("remove me\n", encoding="utf-8")
        (self.root / "ignored.txt").write_text("ignored worker\n", encoding="utf-8")
        (self.root / ".nexus" / "keep.txt").write_text("runtime-worker\n", encoding="utf-8")
        index_before_restore = git(self.root, "ls-files", "--stage")
        head_before = git(self.root, "rev-parse", "HEAD").strip()
        observed = snapshot_workspace(self.root)

        restore_checkpoint(self.root, manifest, expected_current=observed)

        self.assertEqual((self.root / "tracked.txt").read_text(encoding="utf-8"),
                         "dirty before checkpoint\n")
        self.assertFalse((self.root / "deleted.txt").exists())
        self.assertEqual((self.root / "worker-deleted.txt").read_text(encoding="utf-8"),
                         "restore me\n")
        self.assertEqual((self.root / "untracked.txt").read_text(encoding="utf-8"),
                         "untracked before checkpoint\n")
        self.assertEqual((self.root / "binary.bin").read_bytes(), bytes(range(256)))
        self.assertEqual((self.root / ".gitignore").read_text(encoding="utf-8"), "ignored.txt\n")
        self.assertEqual((self.root / "staged.txt").read_text(encoding="utf-8"),
                         "staged before checkpoint\n")
        self.assertFalse((self.root / "worker-added.txt").exists())
        self.assertEqual((self.root / "ignored.txt").read_text(encoding="utf-8"), "ignored worker\n")
        self.assertEqual((self.root / ".nexus" / "keep.txt").read_text(encoding="utf-8"),
                         "runtime-worker\n")
        self.assertEqual(git(self.root, "ls-files", "--stage"), index_before_restore)
        self.assertEqual(git(self.root, "rev-parse", "HEAD").strip(), head_before)

    def test_git_restore_is_idempotent(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        (self.root / "tracked.txt").write_text("worker\n", encoding="utf-8")
        observed = snapshot_workspace(self.root)
        restore_checkpoint(self.root, manifest, expected_current=observed)
        restore_checkpoint(self.root, manifest, expected_current=observed)
        self.assertEqual((self.root / "tracked.txt").read_text(encoding="utf-8"), "base\n")

    def test_empty_git_repo_supports_checkpoint_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty"
            root.mkdir()
            git(root, "init", "-q")
            (root / "base.txt").write_text("base\n", encoding="utf-8")
            manifest = create_checkpoint(root, Path(tmp) / "run")
            self.assertEqual(manifest.head, "")
            (root / "base.txt").write_text("worker\n", encoding="utf-8")
            (root / "added.txt").write_text("added\n", encoding="utf-8")
            observed = snapshot_workspace(root)
            restore_checkpoint(root, manifest, expected_current=observed)
            self.assertEqual((root / "base.txt").read_text(encoding="utf-8"), "base\n")
            self.assertFalse((root / "added.txt").exists())

    def test_git_concurrent_edit_conflicts_without_overwrite(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        (self.root / "tracked.txt").write_text("worker\n", encoding="utf-8")
        observed = snapshot_workspace(self.root)
        (self.root / "tracked.txt").write_text("external\n", encoding="utf-8")
        with self.assertRaises(CheckpointConflict):
            restore_checkpoint(self.root, manifest, expected_current=observed)
        self.assertEqual((self.root / "tracked.txt").read_text(encoding="utf-8"), "external\n")


class FileCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "work"
        self.root.mkdir()
        self.run = Path(self.tmp.name) / "run"
        (self.root / "nested").mkdir()
        (self.root / "nested" / "code.txt").write_text("base\n", encoding="utf-8")
        (self.root / "binary.bin").write_bytes(b"\x00\xffbinary")
        (self.root / ".nexus").mkdir()
        (self.root / ".nexus" / "runtime.txt").write_text("runtime-base\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_non_git_uses_actual_backups_and_restores_idempotently(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        self.assertEqual(manifest.kind, "files")
        payload = Path(manifest.checkpoint_dir) / "payload"
        self.assertEqual((payload / "nested" / "code.txt").read_text(encoding="utf-8"), "base\n")
        self.assertEqual((payload / "binary.bin").read_bytes(), b"\x00\xffbinary")
        self.assertFalse((payload / ".nexus").exists())

        (self.root / "nested" / "code.txt").write_text("worker\n", encoding="utf-8")
        (self.root / "binary.bin").unlink()
        (self.root / "added.txt").write_text("added\n", encoding="utf-8")
        (self.root / ".nexus" / "runtime.txt").write_text("runtime-worker\n", encoding="utf-8")
        observed = snapshot_workspace(self.root)
        restore_checkpoint(self.root, manifest, expected_current=observed)
        restore_checkpoint(self.root, manifest, expected_current=observed)

        self.assertEqual((self.root / "nested" / "code.txt").read_text(encoding="utf-8"), "base\n")
        self.assertEqual((self.root / "binary.bin").read_bytes(), b"\x00\xffbinary")
        self.assertFalse((self.root / "added.txt").exists())
        self.assertEqual((self.root / ".nexus" / "runtime.txt").read_text(encoding="utf-8"),
                         "runtime-worker\n")

    def test_hash_corruption_is_rejected_before_any_workspace_change(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        backup = Path(manifest.checkpoint_dir) / "payload" / "binary.bin"
        backup.write_bytes(b"corrupt")
        (self.root / "nested" / "code.txt").write_text("worker\n", encoding="utf-8")
        with self.assertRaisesRegex(CheckpointError, "SHA-256"):
            restore_checkpoint(self.root, manifest)
        self.assertEqual((self.root / "nested" / "code.txt").read_text(encoding="utf-8"), "worker\n")

    def test_manifest_path_escape_is_refused(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        data = manifest.to_dict()
        data["entries"][0]["path"] = "../escape.txt"
        (Path(manifest.checkpoint_dir) / "manifest.json").write_text(
            json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(CheckpointError, "路径逃逸"):
            CheckpointManifest.load(manifest.path)

    def test_backup_path_escape_is_refused(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        data = manifest.to_dict()
        data["entries"][0]["backup"] = "../../outside.txt"
        (Path(manifest.checkpoint_dir) / "manifest.json").write_text(
            json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(CheckpointError, "路径逃逸"):
            CheckpointManifest.load(manifest.path)

    def test_workspace_symlink_is_refused(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        link = self.root / "escape-link"
        try:
            link.symlink_to(self.root / "nested" / "code.txt", target_is_directory=False)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        with self.assertRaisesRegex(CheckpointError, "符号链接"):
            restore_checkpoint(self.root, manifest)

    def test_backup_symlink_is_refused(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        backup = Path(manifest.checkpoint_dir) / "payload" / "binary.bin"
        backup.unlink()
        try:
            backup.symlink_to(self.root / "binary.bin")
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        with self.assertRaisesRegex(CheckpointError, "符号链接"):
            restore_checkpoint(self.root, manifest)

    def test_non_git_concurrent_edit_conflicts_without_overwrite(self) -> None:
        manifest = create_checkpoint(self.root, self.run)
        (self.root / "nested" / "code.txt").write_text("worker\n", encoding="utf-8")
        observed = snapshot_workspace(self.root)
        (self.root / "nested" / "code.txt").write_text("external\n", encoding="utf-8")
        with self.assertRaises(CheckpointConflict):
            restore_checkpoint(self.root, manifest, expected_current=observed)
        self.assertEqual((self.root / "nested" / "code.txt").read_text(encoding="utf-8"),
                         "external\n")


class WorkspaceManifestIgnoreTests(unittest.TestCase):
    def test_literals_globs_and_directory_prefixes_preserve_manifest_and_copy_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "workspace"
            root.mkdir()
            copied = Path(directory) / "baseline"
            rules = (
                "# comment\n"
                "Exact.txt\n"
                "nested/only.txt\n"
                "reports/\n"
                "nested\\sub\\\n"
                "*.tmp\n"
                "group*/out[12].txt\n"
                "literal[.txt\n"
            )
            kept = (
                "nested/exact.txt", "open.txt", "group1/out3.txt",
                "nested/keep.txt", "other/only.txt",
            )
            ignored = (
                "Exact.txt", ".ENV.local", "nested/only.txt", "nested/a.tmp",
                "nested/sub/private.txt", "reports/deep/report.txt",
                "group1/out1.txt", "literal[.txt", "node_modules/keep.txt",
            )
            for path in kept + ignored:
                file = root / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(path, encoding="utf-8")
            (root / ".nexusignore").write_text(rules, encoding="utf-8")

            baseline = scan_workspace(root, copy_to=copied)
            expected = [
                ".nexusignore", "open.txt", "group1/out3.txt",
                "nested/exact.txt", "nested/keep.txt", "other/only.txt",
            ]
            self.assertEqual(list(baseline.files), expected)
            self.assertEqual(baseline.skipped, [])
            self.assertTrue(all(state.copied for state in baseline.files.values()))
            self.assertEqual(
                sorted(path.relative_to(copied).as_posix()
                       for path in copied.rglob("*") if path.is_file()),
                sorted(expected),
            )

            (root / "nested" / "keep.txt").write_text("new text", encoding="utf-8")
            latest = scan_workspace(root, cache_manifest=baseline)
            self.assertEqual(diff_manifests(baseline, latest).paths(), ["nested/keep.txt"])


if __name__ == "__main__":
    unittest.main()
