# -*- coding: utf-8 -*-
"""轻量影子时间河：记录非 nxs 运行期间的人类手改。

- 每 2–5 秒轮询；运行期间检测到 .nexus 锁就跳过。
- 快照写入 Git 引用 refs/nexus/watch/<project>/<ts> 与 latest。
- 运行开始时记基线；运行结束时把 AI 改动记成 ai 基线，下一次手改与它 diff。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nexus_core import lock_manager
from nexus_core.paths import now_iso, safe_ref_component
from nexus_core.process_job import creation_flags

EXCLUDES = (".git", ".nexus", "node_modules", "target", "dist")
MAX_DIFF = 12_000


class ShadowError(RuntimeError):
    pass


def _git(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, env=env, timeout=60,
                          creationflags=creation_flags(new_group=False))


def is_git(root: str | Path) -> bool:
    path = Path(root)
    return (path / ".git").exists()


def project_key(root: str | Path) -> str:
    text = str(Path(root).resolve()).lower()
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return f"{safe_ref_component(Path(root).resolve().name)}-{digest}"


def _shadow_dir(root: Path) -> Path:
    return root / ".nexus" / "shadow"


def _latest_ref(root: Path) -> str:
    return f"refs/nexus/watch/{project_key(root)}/latest"


def latest_commit(root: str | Path) -> str:
    path = Path(root)
    result = _git(path, "rev-parse", "--verify", _latest_ref(path))
    return result.stdout.strip() if result.returncode == 0 else ""


def _commit_tree(root: Path, commit: str) -> str:
    if not commit:
        return ""
    result = _git(root, "rev-parse", f"{commit}^{{tree}}")
    return result.stdout.strip() if result.returncode == 0 else ""


def _index_env(index_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(index_path)
    env["GIT_AUTHOR_NAME"] = "nexus-shadow"
    env["GIT_AUTHOR_EMAIL"] = "nexus@local"
    env["GIT_COMMITTER_NAME"] = "nexus-shadow"
    env["GIT_COMMITTER_EMAIL"] = "nexus@local"
    return env


def _snapshot_tree(root: Path) -> tuple[str, Path]:
    shadow = _shadow_dir(root)
    shadow.mkdir(parents=True, exist_ok=True)
    fd, index_name = tempfile.mkstemp(prefix="index-", dir=str(shadow))
    os.close(fd)
    index_path = Path(index_name)
    env = _index_env(index_path)
    try:
        _git(root, "read-tree", "--empty", env=env)
        args = ["add", "-A", "--", "."]
        # 只对真实存在的目录加 exclude，避免 pathspec 不匹配报错。
        args += [f":(exclude){name}" for name in EXCLUDES
                 if (root / name).exists()]
        result = _git(root, *args, env=env)
        if result.returncode != 0:
            raise ShadowError(result.stderr.strip() or "git add failed")
        tree = _git(root, "write-tree", env=env)
        if tree.returncode != 0:
            raise ShadowError(tree.stderr.strip() or "git write-tree failed")
        return tree.stdout.strip(), index_path
    finally:
        try:
            index_path.unlink(missing_ok=True)
        except OSError:
            pass


def _changes(root: Path, before: str, after: str) -> list[dict[str, str]]:
    if not before:
        result = _git(root, "ls-tree", "-r", "--name-only", after)
        return [{"status": "A", "path": line} for line in result.stdout.splitlines()
                if line.strip()]
    result = _git(root, "diff", "--name-status", before, after)
    rows: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            rows.append({"status": parts[0], "path": parts[-1]})
    return rows


def _file_hashes(root: Path) -> dict[str, tuple[str, int]]:
    items: dict[str, tuple[str, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in EXCLUDES]
        for name in filenames:
            path = Path(dirpath) / name
            try:
                stat = path.stat()
                if stat.st_size > 1_000_000:
                    continue
                rel = path.relative_to(root).as_posix()
                items[rel] = (hashlib.sha256(path.read_bytes()).hexdigest(),
                              stat.st_size)
            except OSError:
                continue
            if len(items) >= 4000:
                return items
    return items


def _records_by_time(directory: Path) -> list[Path]:
    rows: list[tuple[int, Path]] = []
    if not directory.is_dir():
        return []
    for path in directory.glob("*.json"):
        if path.name == "last-run.json":
            continue
        try:
            rows.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    rows.sort(reverse=True)
    return [path for _, path in rows]


def _latest_file_manifest(root: Path) -> dict[str, Any]:
    for path in _records_by_time(_shadow_dir(root)):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and value.get("mode") == "files":
            return value
    return {}


def _snapshot_files(root: Path, kind: str, run_id: str) -> dict[str, Any] | None:
    files = _file_hashes(root)
    previous = _latest_file_manifest(root)
    current_map = {rel: digest for rel, (digest, _) in files.items()}
    if previous and current_map == (previous.get("files_map") or {}):
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    directory = _shadow_dir(root) / f"{stamp}-files"
    files_dir = directory / "files"
    copied: list[dict[str, Any]] = []
    total = 0
    truncated = False
    for rel, (digest, size) in sorted(files.items()):
        if total + size > 50_000_000:
            truncated = True
            break
        source = root / rel
        target = files_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(source, target)
        except OSError:
            continue
        copied.append({"path": rel, "sha256": digest, "size": size})
        total += size
    record = {
        "ts": stamp,
        "kind": kind,
        "run_id": run_id,
        "mode": "files",
        "dir": str(directory),
        "previous": str(previous.get("dir") or ""),
        "files": copied,
        "files_map": {item["path"]: item["sha256"] for item in copied},
        "count": len(copied),
        "truncated": truncated,
        "created_at": now_iso(),
    }
    directory.mkdir(parents=True, exist_ok=True)
    (_shadow_dir(root) / f"{stamp}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def _files_diff(previous_dir: str, current_dir: str,
                limit: int = MAX_DIFF) -> str:
    if not current_dir:
        return ""
    previous = Path(previous_dir) / "files" if previous_dir else None
    current = Path(current_dir) / "files"
    paths: set[str] = set()
    for base in (previous, current):
        if base is not None and base.is_dir():
            for path in base.rglob("*"):
                if path.is_file():
                    paths.add(path.relative_to(base).as_posix())
    chunks: list[str] = []
    for rel in sorted(paths):
        try:
            before = ((previous / rel).read_text(encoding="utf-8", errors="replace")
                      .splitlines(True)) if previous and (previous / rel).is_file() else []
            after = ((current / rel).read_text(encoding="utf-8", errors="replace")
                     .splitlines(True)) if (current / rel).is_file() else []
        except OSError:
            continue
        if before == after:
            continue
        chunks.extend(difflib.unified_diff(
            before, after, fromfile=f"影子/{rel}", tofile=f"当前/{rel}"))
        if sum(len(chunk) for chunk in chunks) > limit:
            break
    text = "".join(chunks).strip()
    if len(text) > limit:
        text = text[:limit] + f"\n… 已截断（上限 {limit} 字符）"
    return text


def snapshot(project_root: str | Path, *, force: bool = False, kind: str = "human",
             run_id: str = "") -> dict[str, Any] | None:
    """拍一张影子快照；无变化或正在跑 nxs 时返回 None。"""
    root = Path(project_root).resolve()
    if not force and (lock_manager.is_held(root) or
                      lock_manager.read_metadata(root).get("run_id")):
        return None
    if not is_git(root):
        return _snapshot_files(root, kind, run_id)
    tree, index_path = _snapshot_tree(root)
    previous = latest_commit(root)
    if previous and _commit_tree(root, previous) == tree:
        return None

    stamp = time.strftime("%Y%m%d-%H%M%S")
    message = f"nexus shadow {kind} {stamp}" + (f" {run_id}" if run_id else "")
    env = _index_env(index_path)
    try:
        commit_result = _git(root, "commit-tree", tree, "-m", message, env=env)
    finally:
        try:
            index_path.unlink(missing_ok=True)
        except OSError:
            pass
    if commit_result.returncode != 0:
        raise ShadowError(commit_result.stderr.strip() or "git commit-tree failed")
    commit = commit_result.stdout.strip()

    key = project_key(root)
    ref = f"refs/nexus/watch/{key}/{stamp}"
    _git(root, "update-ref", ref, commit)
    _git(root, "update-ref", _latest_ref(root), commit)

    changes = _changes(root, previous, commit)
    record = {
        "ts": stamp,
        "kind": kind,
        "run_id": run_id,
        "commit": commit,
        "previous": previous,
        "tree": tree,
        "files": changes[:400],
        "count": len(changes),
        "created_at": now_iso(),
    }
    _shadow_dir(root).mkdir(parents=True, exist_ok=True)
    record_path = _shadow_dir(root) / f"{stamp}.json"
    record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return record


def _marker_path(root: Path) -> Path:
    return _shadow_dir(root) / "last-run.json"


def read_marker(project_root: str | Path) -> dict[str, Any]:
    path = _marker_path(Path(project_root).resolve())
    try:
        if path.is_file():
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def mark_run_start(project_root: str | Path, run_id: str) -> None:
    root = Path(project_root).resolve()
    if not is_git(root):
        latest = _latest_file_manifest(root)
        commit = str(latest.get("dir") or "")
        if not commit:
            record = _snapshot_files(root, "baseline", "")
            commit = str((record or {}).get("dir") or "")
        _shadow_dir(root).mkdir(parents=True, exist_ok=True)
        _marker_path(root).write_text(json.dumps({
            "run_id": run_id,
            "commit": commit,
            "started_at": now_iso(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    commit = latest_commit(root)
    if not commit:
        try:
            record = snapshot(root, force=True, kind="baseline")
            commit = str((record or {}).get("commit") or "")
        except ShadowError:
            commit = ""
    _shadow_dir(root).mkdir(parents=True, exist_ok=True)
    _marker_path(root).write_text(json.dumps({
        "run_id": run_id,
        "commit": commit,
        "started_at": now_iso(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def mark_run_end(project_root: str | Path, run_id: str) -> None:
    root = Path(project_root).resolve()
    if not is_git(root):
        marker = read_marker(root)
        if marker.get("run_id") not in (run_id, ""):
            return
        latest = _latest_file_manifest(root)
        commit = str(latest.get("dir") or "")
        record = _snapshot_files(root, "ai", run_id)
        commit = str((record or {}).get("dir") or commit)
        _shadow_dir(root).mkdir(parents=True, exist_ok=True)
        _marker_path(root).write_text(json.dumps({
            "run_id": run_id,
            "commit": commit,
            "ended_at": now_iso(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    marker = read_marker(root)
    if marker.get("run_id") not in (run_id, ""):
        return
    commit = latest_commit(root)
    try:
        record = snapshot(root, force=True, kind="ai", run_id=run_id)
        commit = str((record or {}).get("commit") or commit)
    except ShadowError:
        pass
    _shadow_dir(root).mkdir(parents=True, exist_ok=True)
    _marker_path(root).write_text(json.dumps({
        "run_id": run_id,
        "commit": commit,
        "ended_at": now_iso(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def manual_diff(project_root: str | Path, run_id: str = "",
                limit: int = MAX_DIFF) -> str:
    root = Path(project_root).resolve()
    marker = read_marker(root)
    base = str(marker.get("commit") or "")
    if not is_git(root):
        latest = _latest_file_manifest(root)
        current = str(latest.get("dir") or "")
        if not base or not current or base == current:
            return ""
        return _files_diff(base, current, limit)
    latest = latest_commit(root)
    if not base or not latest or base == latest:
        return ""
    result = _git(root, "diff", "--no-color", "--no-ext-diff", base, latest)
    if result.returncode != 0:
        return ""
    text = result.stdout.strip()
    if len(text) > limit:
        text = text[:limit] + f"\n… 已截断（上限 {limit} 字符）"
    return text


def manual_diff_for_prompt(project_root: str | Path, run_id: str = "") -> str:
    text = manual_diff(project_root, run_id)
    if not text:
        return ""
    return f"【人类手动改动（影子时间河，未经过 AI）】\n{text}"


def diff_record(project_root: str | Path, record: dict[str, Any],
                limit: int = MAX_DIFF) -> str:
    root = Path(project_root).resolve()
    if not is_git(root):
        current = str(record.get("dir") or "")
        previous = str(record.get("previous") or "")
        return _files_diff(previous, current, limit) if current else ""
    commit = str(record.get("commit") or "")
    previous = str(record.get("previous") or "")
    if not commit:
        return ""
    if previous:
        result = _git(root, "diff", "--no-color", "--no-ext-diff", previous, commit)
    else:
        result = _git(root, "show", "--no-color", "--format=", commit)
    if result.returncode != 0:
        return ""
    text = result.stdout.strip()
    if len(text) > limit:
        text = text[:limit] + f"\n… 已截断（上限 {limit} 字符）"
    return text


def recent_changes(project_root: str | Path, limit: int = 20) -> list[dict[str, Any]]:
    directory = _shadow_dir(Path(project_root).resolve())
    rows: list[dict[str, Any]] = []
    for path in _records_by_time(directory)[:limit]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                rows.append(value)
        except (OSError, json.JSONDecodeError):
            continue
    return rows


class ShadowWatcher:
    """后台轮询线程；lock 持有期间自动跳过。"""

    def __init__(self, project_root: str | Path, interval: float = 3.0,
                 on_change: Callable[[dict[str, Any]], None] | None = None):
        self.project_root = Path(project_root).resolve()
        self.interval = max(2.0, min(5.0, float(interval)))
        self.on_change = on_change
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="nexus-shadow",
                                        daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self._paused.is_set():
                try:
                    record = snapshot(self.project_root)
                    if record and self.on_change is not None:
                        self.on_change(record)
                except Exception:
                    pass
            self._stop.wait(self.interval)

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
