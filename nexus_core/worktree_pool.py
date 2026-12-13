# -*- coding: utf-8 -*-
"""Managed Git worktree pool for concurrent isolated write execution and safe 3-way merge."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Iterable

from nexus_core.lock_manager import pid_alive
from nexus_core.paths import now_iso, safe_ref_component
from nexus_core.process_job import creation_flags


class WorktreeError(RuntimeError):
    """Base error for managed Git worktree operations."""


class WorktreeScopeError(WorktreeError):
    """Raised when a worktree modifies files outside its declared write_scope."""


class WorktreeMergeConflict(WorktreeError):
    """Raised when a worktree patch cannot be cleanly applied to the main workspace."""


@dataclass(frozen=True)
class WorktreeLease:
    card_id: str
    repo_root: Path
    path: Path
    base_commit: str
    workflow_id: str
    mode: str
    write_scope: tuple[str, ...]
    meta_path: Path
    pid: int
    created_at: str


def _git(cwd: Path, *args: str, env_extra: dict[str, str] | None = None,
         input_bytes: bytes | None = None, text: bool = True, timeout: int = 30) -> subprocess.CompletedProcess:
    env = None
    if env_extra:
        env = dict(os.environ)
        env.update(env_extra)
    kwargs: dict = {
        "capture_output": True,
        "timeout": timeout,
        "creationflags": creation_flags(new_group=False),
        "env": env,
    }
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    else:
        kwargs["stdin"] = subprocess.DEVNULL
    if text:
        kwargs["text"] = True
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return subprocess.run(["git", "-C", str(cwd), *args], **kwargs)


def is_git_repo(root: Path | str) -> bool:
    try:
        res = _git(Path(root), "rev-parse", "--is-inside-work-tree", timeout=10)
        return res.returncode == 0 and res.stdout.strip().lower() == "true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def require_isolation_base(root: Path, mode: str) -> None:
    """Preflight before planning or starting a worker; never fall back to an ordinary write."""
    try:
        top = _git(root, "rev-parse", "--show-toplevel", timeout=10)
        if top.returncode or not top.stdout.strip() or Path(top.stdout.strip()).resolve() != root.resolve():
            raise WorktreeError(f"{mode} 需要在 Git 仓库根目录运行，请切换到已提交的项目")
        if _git(root, "rev-parse", "--verify", "HEAD^{commit}", timeout=10).returncode:
            raise WorktreeError(f"{mode} 需要 Git 基线提交，请先创建初始提交")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError(f"{mode} 无法检查 Git 仓库，请确认 Git 可用") from exc


def normalize_scope_entry(entry: str) -> str:
    raw = str(entry or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    if not raw or any(part in ("", ".", "..") for part in raw.split("/")):
        raise WorktreeScopeError(f"无效的 write_scope 路径：{entry!r}")
    if re.match(r"^[A-Za-z]:", raw) or raw.startswith("/"):
        raise WorktreeScopeError(f"write_scope 必须为相对路径：{entry!r}")
    return raw


def normalize_write_scope(scope: Iterable[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for item in scope or ():
        norm = normalize_scope_entry(item)
        if norm not in seen:
            seen.append(norm)
    return tuple(seen)


def _strip_dot_slash(raw: str) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def path_in_scope(rel_path: str, write_scope: Iterable[str]) -> bool:
    norm_path = _strip_dot_slash(rel_path)
    if not norm_path:
        return False
    for raw in write_scope or ():
        entry = normalize_scope_entry(raw)
        if norm_path == entry or norm_path.startswith(entry + "/"):
            return True
    return False


def scopes_overlap(scope_a: Iterable[str], scope_b: Iterable[str]) -> bool:
    norm_a = normalize_write_scope(scope_a)
    norm_b = normalize_write_scope(scope_b)
    for a in norm_a:
        for b in norm_b:
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return True
    return False


def _meta_dir(repo_root: Path) -> Path:
    return repo_root / ".nexus" / "worktrees"


def _worktrees_dir(repo_root: Path) -> Path:
    return repo_root / ".worktrees"


def _safe_name(card_id: str) -> str:
    return safe_ref_component(card_id)[:80] or "card"


def create_worktree(
    repo_root: Path | str,
    card_id: str,
    *,
    base_ref: str = "HEAD",
    workflow_id: str = "",
    mode: str = "worktree",
    write_scope: Iterable[str] = (),
) -> WorktreeLease:
    """Create an isolated detached Git worktree under <repo_root>/.worktrees/<safe_card_id>."""
    root = Path(repo_root).resolve()
    if mode not in ("worktree", "race"):
        raise WorktreeError(f"不支持的隔离模式：{mode}")
    if not is_git_repo(root):
        raise WorktreeError("并发写隔离需要 Git 仓库")

    scope = normalize_write_scope(write_scope) if write_scope else ()
    if mode == "worktree" and not scope:
        raise WorktreeScopeError("worktree 并发写任务必须声明非空 write_scope")

    rev = _git(root, "rev-parse", "--verify", f"{base_ref}^{{commit}}")
    if rev.returncode != 0 or not rev.stdout.strip():
        raise WorktreeError(f"无法解析基线提交 {base_ref}：{rev.stderr.strip()}")
    base_commit = rev.stdout.strip()

    safe = _safe_name(card_id)
    wt_root = _worktrees_dir(root)
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_path = (wt_root / safe).resolve()
    if wt_path.parent != wt_root.resolve():
        raise WorktreeError("worktree 路径越界")

    if wt_path.exists():
        remove_worktree(root, card_id, force=True)

    add = _git(root, "worktree", "add", "--detach", str(wt_path), base_commit, timeout=60)
    if add.returncode != 0:
        raise WorktreeError(f"创建 Git worktree 失败：{add.stderr.strip() or add.stdout.strip()}")

    meta_dir = _meta_dir(root)
    meta_dir.mkdir(parents=True, exist_ok=True)
    meta_path = meta_dir / f"{safe}.json"
    created_at = now_iso()
    pid = os.getpid()
    record = {
        "card_id": card_id,
        "safe_name": safe,
        "workflow_id": workflow_id,
        "mode": mode,
        "base_commit": base_commit,
        "write_scope": list(scope),
        "path": str(wt_path),
        "pid": pid,
        "created_at": created_at,
    }
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, meta_path)

    return WorktreeLease(
        card_id=card_id,
        repo_root=root,
        path=wt_path,
        base_commit=base_commit,
        workflow_id=workflow_id,
        mode=mode,
        write_scope=scope,
        meta_path=meta_path,
        pid=pid,
        created_at=created_at,
    )


def remove_worktree(repo_root: Path | str, card_id: str, *, force: bool = True) -> bool:
    """Remove a managed worktree directory, prune Git metadata, and delete its lease record."""
    root = Path(repo_root).resolve()
    safe = _safe_name(card_id)
    wt_path = _worktrees_dir(root) / safe
    meta_path = _meta_dir(root) / f"{safe}.json"
    removed = False

    if wt_path.exists():
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(wt_path))
        res = _git(root, *args, timeout=45)
        if res.returncode == 0:
            removed = True
        elif wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)
            removed = not wt_path.exists()

    if is_git_repo(root):
        _git(root, "worktree", "prune", timeout=20)

    if meta_path.exists():
        try:
            meta_path.unlink()
            removed = True
        except OSError:
            pass
    return removed


def prune_stale_worktrees(repo_root: Path | str) -> list[str]:
    """Clean up orphaned managed worktrees whose owning PID is no longer alive."""
    root = Path(repo_root).resolve()
    meta_dir = _meta_dir(root)
    if not meta_dir.is_dir():
        return []
    pruned: list[str] = []
    for meta_file in sorted(meta_dir.glob("*.json")):
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta_file.unlink(missing_ok=True)
            continue
        pid = int(data.get("pid") or 0)
        card_id = str(data.get("card_id") or meta_file.stem)
        if pid > 0 and pid != os.getpid() and pid_alive(pid):
            continue
        if pid == os.getpid():
            continue
        remove_worktree(root, card_id, force=True)
        pruned.append(card_id)
    if is_git_repo(root):
        _git(root, "worktree", "prune", timeout=20)
    return pruned


def _is_internal_path(rel_path: str) -> bool:
    norm = _strip_dot_slash(rel_path)
    return norm == ".nexus" or norm.startswith(".nexus/") or norm == ".worktrees" or norm.startswith(".worktrees/")


def list_changed_paths(worktree_path: Path | str, base_commit: str) -> list[str]:
    """Return sorted relative POSIX paths modified, added, or deleted relative to base_commit."""
    wt = Path(worktree_path).resolve()
    changed: set[str] = set()

    tracked = _git(wt, "diff", "--name-only", base_commit)
    if tracked.returncode != 0:
        raise WorktreeError(f"无法读取 worktree 改动列表：{tracked.stderr.strip()}")
    for line in tracked.stdout.splitlines():
        clean = line.strip().replace("\\", "/")
        if clean and not _is_internal_path(clean):
            changed.add(clean)

    untracked = _git(wt, "ls-files", "--others", "--exclude-standard")
    if untracked.returncode != 0:
        raise WorktreeError(f"无法读取 worktree 未跟踪文件：{untracked.stderr.strip()}")
    for line in untracked.stdout.splitlines():
        clean = line.strip().replace("\\", "/")
        if clean and not _is_internal_path(clean):
            changed.add(clean)

    return sorted(changed)


def audit_worktree_changes(worktree_path: Path | str, base_commit: str, write_scope: Iterable[str]) -> list[str]:
    """Fail-closed audit: every changed/untracked path must lie within declared write_scope."""
    scope = normalize_write_scope(write_scope)
    if not scope:
        raise WorktreeScopeError("缺少 write_scope 声明，拒绝合入并发改动")
    changed = list_changed_paths(worktree_path, base_commit)
    violations = [path for path in changed if not path_in_scope(path, scope)]
    if violations:
        preview = ", ".join(violations[:6])
        raise WorktreeScopeError(f"并发写越界：改动了 write_scope 之外的文件 ({preview})")
    return changed


def build_worktree_patch(worktree_path: Path | str, base_commit: str) -> tuple[bytes, list[str]]:
    """Build a lossless binary patch from base_commit (including untracked files) via a temp index."""
    wt = Path(worktree_path).resolve()
    changed = list_changed_paths(wt, base_commit)
    if not changed:
        return b"", []

    with tempfile.TemporaryDirectory(prefix="nxs-wt-idx-") as tmp_dir:
        idx_file = Path(tmp_dir) / "index"
        env = {"GIT_INDEX_FILE": str(idx_file)}
        rt = _git(wt, "read-tree", base_commit, env_extra=env)
        if rt.returncode != 0:
            raise WorktreeError(f"初始化临时索引失败：{rt.stderr.strip()}")

        existing = [p for p in changed if (wt / p).exists() or (wt / p).is_symlink()]
        deleted = [p for p in changed if not (wt / p).exists() and not (wt / p).is_symlink()]
        if existing:
            add = _git(wt, "add", "-f", "--", *existing, env_extra=env)
            if add.returncode != 0:
                raise WorktreeError(f"暂存 worktree 改动失败：{add.stderr.strip()}")
        if deleted:
            rm = _git(wt, "rm", "--cached", "--ignore-unmatch", "--", *deleted, env_extra=env)
            if rm.returncode != 0:
                raise WorktreeError(f"暂存 worktree 删除项失败：{rm.stderr.strip()}")

        diff = _git(wt, "diff", "--cached", "--binary", base_commit, env_extra=env, text=False)
        if diff.returncode != 0:
            err = (diff.stderr or b"").decode("utf-8", errors="replace").strip()
            raise WorktreeError(f"生成 worktree 补丁失败：{err}")
        return diff.stdout or b"", changed


def apply_patch_bytes(
    repo_root: Path | str,
    patch_bytes: bytes,
    *,
    changed_files: list[str] | None = None,
    run_dir: Path | None = None,
    checkpoint_label: str = "WT-MERGE",
) -> dict:
    """Dry-run check then checkpointed 3-way apply of raw binary patch bytes onto repo_root."""
    root = Path(repo_root).resolve()
    if not patch_bytes:
        return {"applied": False, "files": [], "checkpoint": ""}

    check = _git(root, "apply", "--check", "--3way", "-", input_bytes=patch_bytes, text=False)
    if check.returncode != 0:
        err = (check.stderr or b"").decode("utf-8", errors="replace").strip()
        raise WorktreeMergeConflict(f"合入预演冲突，主工作区未改动：{err}")

    manifest = None
    manifest_path = ""
    if run_dir is not None:
        from checkpoints import create_checkpoint
        manifest = create_checkpoint(root, run_dir, checkpoint_label)
        manifest_path = str(Path(manifest.checkpoint_dir) / "manifest.json")

    apply = _git(root, "apply", "--3way", "-", input_bytes=patch_bytes, text=False)
    if apply.returncode != 0:
        err = (apply.stderr or b"").decode("utf-8", errors="replace").strip()
        if manifest is not None:
            try:
                from checkpoints import restore_checkpoint
                restore_checkpoint(root, manifest)
            except Exception:
                pass
        raise WorktreeMergeConflict(f"合入主工作区失败（已回滚检查点）：{err}")

    return {"applied": True, "files": list(changed_files or []), "checkpoint": manifest_path}


def apply_worktree_patch(
    repo_root: Path | str,
    worktree_path: Path | str,
    base_commit: str,
    *,
    run_dir: Path | None = None,
    checkpoint_label: str = "WT-MERGE",
) -> dict:
    """Dry-run check then checkpointed 3-way apply of a worktree patch onto repo_root."""
    patch_bytes, changed = build_worktree_patch(worktree_path, base_commit)
    return apply_patch_bytes(
        repo_root,
        patch_bytes,
        changed_files=changed,
        run_dir=run_dir,
        checkpoint_label=checkpoint_label,
    )


def is_managed_worktree(path: Path | str) -> Path | None:
    """Return parent repo root if path is a managed worktree under <repo>/.worktrees/<name>."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return None
    if resolved.parent.name != ".worktrees":
        return None
    repo_root = resolved.parent.parent
    meta_file = _meta_dir(repo_root) / f"{resolved.name}.json"
    if meta_file.is_file():
        return repo_root
    git_marker = resolved / ".git"
    if git_marker.is_file():
        try:
            text = git_marker.read_text(encoding="utf-8", errors="replace")
            if "gitdir:" in text and str((repo_root / ".git" / "worktrees").resolve()).lower() in text.lower():
                return repo_root
        except OSError:
            pass
    return None
