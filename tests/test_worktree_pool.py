# -*- coding: utf-8 -*-
"""Tests for Step 9 (P2-2): Managed Git worktree pool, write_scope audit, 3-way merge, and guard_bridge."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

import guard_bridge
from nexus_core import worktree_pool as wp


def _git(cwd: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "src" / "b.py").write_text("VALUE = 2\n", encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "initial")
    return root


def test_scope_normalization_matching_and_overlap():
    assert wp.normalize_scope_entry("./src\\a.py/") == "src/a.py"
    assert wp.path_in_scope("src/ui/btn.js", ("src/ui",)) is True
    assert wp.path_in_scope("src/ui_extra/btn.js", ("src/ui",)) is False
    assert wp.scopes_overlap(("src/a.py",), ("src/b.py",)) is False
    assert wp.scopes_overlap(("src",), ("src/a.py",)) is True
    assert wp.scopes_overlap(("src/ui",), ("src/ui/btn.js",)) is True
    with pytest.raises(wp.WorktreeScopeError):
        wp.normalize_scope_entry("../escape.py")
    with pytest.raises(wp.WorktreeScopeError):
        wp.normalize_scope_entry("C:/abs/path.py")


def test_create_audit_merge_and_cleanup_worktree(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")

    # worktree 模式缺少 write_scope 必须 fail-closed
    with pytest.raises(wp.WorktreeScopeError):
        wp.create_worktree(repo, "card-no-scope", mode="worktree", write_scope=())

    lease = wp.create_worktree(
        repo, "card-a", workflow_id="wf-1", mode="worktree", write_scope=("src/a.py", "src/new_dir")
    )
    assert lease.path.is_dir()
    assert lease.meta_path.is_file()
    assert wp.is_managed_worktree(lease.path) == repo.resolve()

    # 在隔离 worktree 修改声明范围内的文件 + 新建未跟踪文件
    (lease.path / "src" / "a.py").write_text("VALUE = 100\n", encoding="utf-8")
    (lease.path / "src" / "new_dir").mkdir()
    (lease.path / "src" / "new_dir" / "extra.py").write_text("OK = True\n", encoding="utf-8")
    # 写入 .nexus 内部目录应被审计忽略
    (lease.path / ".nexus").mkdir(exist_ok=True)
    (lease.path / ".nexus" / "run.log").write_text("log", encoding="utf-8")

    changed = wp.audit_worktree_changes(lease.path, lease.base_commit, lease.write_scope)
    assert changed == ["src/a.py", "src/new_dir/extra.py"]

    # 主工作区此时仍未受影响
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # 带检查点合入主工作区
    run_dir = repo / ".nexus" / "runs" / "20261213-170000"
    run_dir.mkdir(parents=True)
    merged = wp.apply_worktree_patch(repo, lease.path, lease.base_commit, run_dir=run_dir)
    assert merged["applied"] is True
    assert merged["files"] == ["src/a.py", "src/new_dir/extra.py"]
    assert Path(merged["checkpoint"]).is_file()
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 100\n"
    assert (repo / "src" / "new_dir" / "extra.py").read_text(encoding="utf-8") == "OK = True\n"

    assert wp.remove_worktree(repo, "card-a") is True
    assert not lease.path.exists()
    assert not lease.meta_path.exists()


def test_worktree_scope_violation_and_merge_conflict_fail_closed(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    lease = wp.create_worktree(repo, "card-bad", mode="worktree", write_scope=("src/a.py",))
    try:
        # 越界改动 README.md 必须被审计拦截
        (lease.path / "README.md").write_text("# hacked\n", encoding="utf-8")
        with pytest.raises(wp.WorktreeScopeError, match="README.md"):
            wp.audit_worktree_changes(lease.path, lease.base_commit, lease.write_scope)

        # 恢复 README.md，仅改 src/a.py，同时在主工作区制造冲突改动
        (lease.path / "README.md").write_text("# demo\n", encoding="utf-8")
        (lease.path / "src" / "a.py").write_text("VALUE = 999\n", encoding="utf-8")
        (repo / "src" / "a.py").write_text("VALUE = 555\n", encoding="utf-8")

        with pytest.raises(wp.WorktreeMergeConflict, match="合入预演冲突"):
            wp.apply_worktree_patch(repo, lease.path, lease.base_commit)
        # 主工作区必须原样保留，不能产生半合并冲突标记
        assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 555\n"
    finally:
        wp.remove_worktree(repo, "card-bad")


def test_prune_stale_worktrees_and_guard_bridge_inheritance(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    lease = wp.create_worktree(repo, "card-stale", mode="race")

    # 1) guard_bridge: 若 worktree 本身被拒但父 active 根放行，则 preflight 继承放行
    def fake_check(path, op="write"):
        resolved = Path(path).resolve()
        if resolved == repo.resolve():
            return {"decision": "allow"}
        return {"decision": "deny", "reason": "not active root"}

    with patch.object(guard_bridge, "check", side_effect=fake_check):
        ok, reason = guard_bridge.preflight(lease.path)
        assert ok is True and reason == ""

    # 若父根也被拒，则依然拒绝
    with patch.object(guard_bridge, "check", return_value={"decision": "deny", "reason": "denied"}):
        ok2, _ = guard_bridge.preflight(lease.path)
        assert ok2 is False

    # 2) 把 lease 的 pid 改成不存在的死进程号 → prune_stale_worktrees 自动回收
    data = json.loads(lease.meta_path.read_text(encoding="utf-8"))
    data["pid"] = 99999999
    lease.meta_path.write_text(json.dumps(data), encoding="utf-8")
    with patch.object(wp, "pid_alive", return_value=False):
        pruned = wp.prune_stale_worktrees(repo)
    assert pruned == ["card-stale"]
    assert not lease.path.exists()
    assert not lease.meta_path.exists()
