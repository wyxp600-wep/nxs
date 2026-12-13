#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Workspace checkpoints and file-backed run state for nxs."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable

from nexus_core.process_job import creation_flags
from run_state import (
    ALLOWED_TRANSITIONS,
    RunPhase,
    RunStateError,
    apply_transition,
    derive_phase,
    normalize_state as normalize_run_state,
    validate_saved_state,
)


class CheckpointError(RuntimeError):
    """A checkpoint or its associated run state cannot be used safely."""


class CheckpointConflict(CheckpointError):
    """The workspace changed after the post-worker snapshot was taken."""


@dataclass(frozen=True)
class CheckpointEntry:
    path: str
    sha256: str
    size: int
    backup: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256,
                "size": self.size, "backup": self.backup}


@dataclass(frozen=True)
class CheckpointManifest:
    version: int
    kind: str
    root: str
    checkpoint_dir: str
    entries: tuple[CheckpointEntry, ...] = ()
    tree: str = ""
    head: str = ""
    ref: str = ""
    created_at: str = ""

    @property
    def path(self) -> Path:
        return Path(self.checkpoint_dir) / "manifest.json"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "kind": self.kind,
            "root": self.root,
            "created_at": self.created_at,
            "head": self.head,
            "tree": self.tree,
            "ref": self.ref,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    def save(self) -> None:
        atomic_write_json(self.path, self.to_dict())

    @classmethod
    def load(cls, path: Path) -> "CheckpointManifest":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"无法读取 checkpoint manifest: {path}: {exc}") from exc
        return from_manifest_dict(data, path.parent)


@dataclass(frozen=True)
class WorkspaceSnapshot:
    kind: str
    fingerprint: str


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Replace a file atomically, never leaving a partial destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                    dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(payload)
            fp.flush()
            os.fsync(fp.fileno())
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                # A Windows status reader may hold the old file briefly without delete sharing.
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 3:
                    raise
                time.sleep(0.025 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


MAX_RUN_STATE_BYTES = 4 * 1024 * 1024


class RunStateFileError(RuntimeError):
    """Persisted run state could not be read, validated or saved."""


def _unique_state_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RunStateError("JSON 包含重复字段")
        result[key] = value
    return result


def _state_integer(token: str) -> int:
    if len(token.lstrip("-")) > 128:
        raise RunStateError("JSON 整数超过 128 位")
    return int(token)


def _state_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise RunStateError("JSON 包含非有限数值")
    return value


def read_run_state(path: Path, *, allow_missing: bool = False) -> dict[str, Any]:
    """Read bounded, validated state without treating damaged history as new."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RunStateFileError(f"运行状态不是普通文件：{path}")
        if info.st_size > MAX_RUN_STATE_BYTES:
            raise RunStateFileError(f"运行状态超过 {MAX_RUN_STATE_BYTES} 字节：{path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_RUN_STATE_BYTES + 1)
    except FileNotFoundError as exc:
        if allow_missing:
            return normalize_run_state({})
        raise RunStateFileError(f"运行状态文件缺失：{path}") from exc
    except OSError as exc:
        raise RunStateFileError(f"无法读取运行状态：{path}") from exc
    if len(raw) > MAX_RUN_STATE_BYTES:
        raise RunStateFileError(f"运行状态超过 {MAX_RUN_STATE_BYTES} 字节：{path}")

    try:
        state = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_state_object,
                           parse_int=_state_integer, parse_float=_state_float,
                           parse_constant=_state_float)
        return normalize_run_state(validate_saved_state(state))
    except RunStateError as exc:
        raise RunStateFileError(f"运行状态无效：{path}（{exc}）") from exc
    except (ValueError, RecursionError) as exc:
        raise RunStateFileError(f"运行状态不是有效的 UTF-8 JSON：{path}") from exc


def write_run_state(path: Path, state: dict[str, Any]) -> None:
    """Keep state writes atomic and within the reader's size limit."""
    try:
        validate_saved_state(state)
        payload = (
            json.dumps(state, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
    except RunStateError as exc:
        raise RunStateFileError(f"无法保存运行状态：{path}（{exc}）") from exc
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise RunStateFileError(f"运行状态不能编码为 UTF-8 JSON：{path}") from exc
    if len(payload) > MAX_RUN_STATE_BYTES:
        raise RunStateFileError(f"运行状态超过 {MAX_RUN_STATE_BYTES} 字节：{path}")
    try:
        atomic_write_bytes(path, payload)
    except OSError as exc:
        raise RunStateFileError(f"无法写入运行状态：{path}") from exc


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CheckpointError(f"非法 checkpoint 路径: {value!r}")
    if "\\" in value:
        raise CheckpointError(f"checkpoint 路径必须使用 / 分隔符: {value!r}")
    posix = PurePosixPath(value)
    windows = PureWindowsPath(value)
    if (posix.is_absolute() or windows.drive or value.startswith("/")
            or any(part in ("", ".", "..") for part in posix.parts)):
        raise CheckpointError(f"checkpoint 路径逃逸被拒绝: {value!r}")
    if posix.parts and posix.parts[0] == ".nexus":
        raise CheckpointError(f"根目录 .nexus 不允许进入 checkpoint: {value!r}")
    return posix.as_posix()


def _resolved(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise CheckpointError(f"路径不存在或不可解析: {path}: {exc}") from exc


def _assert_no_symlink_components(root: Path, target: Path) -> None:
    root = _resolved(root)
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise CheckpointError(f"目标路径逃逸: {target}") from exc
    current = root
    for part in relative.parts:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            break
        if stat.S_ISLNK(mode):
            raise CheckpointError(f"符号链接被拒绝: {current}")


def _target_path(root: Path, relative: str) -> Path:
    rel = _safe_relative(relative)
    root = _resolved(root)
    target = root.joinpath(*PurePosixPath(rel).parts)
    _assert_no_symlink_components(root, target)
    try:
        target.resolve(strict=False).relative_to(root)
    except (OSError, ValueError) as exc:
        raise CheckpointError(f"目标路径逃逸: {relative}") from exc
    return target


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(cwd: Path, *args: str, index: Path | None = None,
         check: bool = True, input_data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True,
            env=env, timeout=120, input=input_data, creationflags=creation_flags(new_group=False),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckpointError(f"git 操作失败: {' '.join(args)}: {exc}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
        raise CheckpointError(f"git 操作失败: {' '.join(args)}: {detail}")
    return result


def _git_root(cwd: Path) -> Path | None:
    try:
        result = _git(cwd, "rev-parse", "--show-toplevel", check=False)
    except CheckpointError:
        return None
    if result.returncode != 0:
        return None
    try:
        root = Path(result.stdout.decode("utf-8", "surrogateescape").strip()).resolve()
    except OSError:
        return None
    return root if root == cwd.resolve() else None


def _temporary_index(checkpoint_dir: Path) -> Path:
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    return checkpoint_dir / f"index-{uuid.uuid4().hex}"


def _remove_index(index: Path) -> None:
    for candidate in (index, Path(str(index) + ".lock")):
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass


def _git_head_tree(cwd: Path) -> str:
    result = _git(cwd, "rev-parse", "--verify", "HEAD", check=False)
    if result.returncode == 0:
        return result.stdout.decode("ascii", "replace").strip()
    empty = _git(cwd, "mktree", input_data=b"")
    tree = empty.stdout.decode("ascii", "replace").strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", tree):
        raise CheckpointError(f"git 返回非法空 tree: {tree!r}")
    return tree


def _git_snapshot_tree(cwd: Path, checkpoint_dir: Path) -> str:
    index = _temporary_index(checkpoint_dir)
    try:
        _git(cwd, "read-tree", _git_head_tree(cwd), index=index)
        # 不要把 .nexus 写进 exclude pathspec：git 2.55 会把 `:(exclude).nexus`
        # 当成显式路径，.nexus 被 .gitignore 忽略时 `git add` 直接退出 1，
        # CODE checkpoint 建不起来。先正常 add（忽略项自动跳过），再从索引删掉。
        _git(cwd, "add", "-A", "--", ".", index=index)
        # A tracked/unignored .nexus or .worktrees must not leak into the snapshot tree either.
        _git(cwd, "rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", ".nexus", ".worktrees",
             index=index)
        result = _git(cwd, "write-tree", index=index)
        tree = result.stdout.decode("ascii", "replace").strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", tree):
            raise CheckpointError(f"git 返回非法 tree: {tree!r}")
        return tree
    finally:
        _remove_index(index)


def _git_tree_files(cwd: Path, tree: str) -> dict[str, tuple[str, str]]:
    if not re.fullmatch(r"[0-9a-f]{40,64}", tree):
        raise CheckpointError(f"非法 git tree: {tree!r}")
    _git(cwd, "cat-file", "-e", f"{tree}^{{tree}}")
    result = _git(cwd, "ls-tree", "-r", "-z", "--full-tree", tree)
    files: dict[str, tuple[str, str]] = {}
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        try:
            metadata, raw_path = record.split(b"\t", 1)
            mode, _, object_id = metadata.decode("ascii").split()
            path = _safe_relative(raw_path.decode("utf-8", "surrogateescape"))
        except (ValueError, UnicodeError, CheckpointError) as exc:
            raise CheckpointError(f"git tree 含非法路径: {record!r}") from exc
        if mode == "120000":
            raise CheckpointError(f"git checkpoint 拒绝符号链接: {path}")
        if mode not in ("100644", "100755"):
            raise CheckpointError(f"git checkpoint 拒绝非普通文件: {path} ({mode})")
        files[path] = (mode, object_id)
    return files


def _workspace_files(root: Path) -> dict[str, tuple[str, int]]:
    root = _resolved(root)
    files: dict[str, tuple[str, int]] = {}
    for current, dirs, names in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        kept: list[str] = []
        for name in sorted(dirs):
            candidate = current_path / name
            if name == ".nexus" and current_path == root:
                continue
            if candidate.is_symlink():
                raise CheckpointError(f"非 git checkpoint 拒绝符号链接: {candidate}")
            kept.append(name)
        dirs[:] = kept
        for name in sorted(names):
            candidate = current_path / name
            rel = _safe_relative(candidate.relative_to(root).as_posix())
            mode = candidate.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise CheckpointError(f"非 git checkpoint 拒绝符号链接: {candidate}")
            if not stat.S_ISREG(mode):
                raise CheckpointError(f"非 git checkpoint 拒绝非普通文件: {candidate}")
            files[rel] = (_sha256_file(candidate), candidate.stat().st_size)
    return files


def _non_git_fingerprint(files: dict[str, tuple[str, int]]) -> str:
    payload = [[path, digest, size] for path, (digest, size) in sorted(files.items())]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def snapshot_workspace(cwd: Path) -> WorkspaceSnapshot:
    """Fingerprint the same workspace view that a checkpoint captures."""
    cwd = cwd.resolve()
    if _git_root(cwd) is not None:
        with tempfile.TemporaryDirectory(prefix="nxs-snapshot-") as tmp:
            tree = _git_snapshot_tree(cwd, Path(tmp))
        _git_tree_files(cwd, tree)
        return WorkspaceSnapshot("git", tree)
    files = _workspace_files(cwd)
    return WorkspaceSnapshot("files", _non_git_fingerprint(files))


# ============================================================================
# 改动清单：内容级工作区快照（报告用，失败不阻断任务）
#
# 与 checkpoint 的分工：
#   checkpoint —— 回滚用，fail-closed，非 git 项目存整份备份；
#   清单快照   —— 报告用，"本次到底改了什么"必须看得见，包括 .gitignore
#                 里的生成物、删除、改名，以及非 git 项目。
# 判定依据是 SHA-256 而不是 git status，所以跑前就脏的文件、
# 改了又改回原样的文件都不会被误报或漏报。
# ============================================================================

MANIFEST_VERSION = 1
MANIFEST_IGNORE_FILE = ".nexusignore"
# 只排除依赖/缓存目录。dist、build、logs、*.db 故意保留：
# 执行者改了生成物也必须让用户看到。
MANIFEST_EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn",
    "node_modules", "bower_components", "jspm_packages",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox",
    ".venv", "venv", "virtualenv",
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".cache",
    ".gradle", ".m2", ".idea", ".vs", "target",
})
MANIFEST_TEXT_LIMIT = 512 * 1024          # 超过它不存基线正文（仍算哈希）
MANIFEST_HASH_LIMIT = 512 * 1024 * 1024   # 超过它只按大小 + 时间戳判等
MANIFEST_COPY_BUDGET = 64 * 1024 * 1024   # 单次基线正文总预算
MANIFEST_PATCH_LIMIT = 4 * 1024 * 1024    # patch.diff 总量上限
RACY_WINDOW_NS = 2_000_000_000            # 缓存复用只信"跑前 2 秒以前"的 mtime


@dataclass(frozen=True)
class FileState:
    size: int
    mtime_ns: int
    sha256: str
    heavy: bool = False     # 超大文件：没有内容哈希，按大小 + 时间戳判等
    copied: bool = False    # 基线正文已存进 run/base/，可生成精确补丁


@dataclass
class WorkspaceManifest:
    root: str
    created_at: str
    scan_started_ns: int
    files: dict[str, FileState] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": MANIFEST_VERSION,
            "root": self.root,
            "created_at": self.created_at,
            "scan_started_ns": self.scan_started_ns,
            "files": [
                {"path": path, "size": state.size, "mtime_ns": state.mtime_ns,
                 "sha256": state.sha256, "heavy": state.heavy, "copied": state.copied}
                for path, state in sorted(self.files.items())
            ],
            "skipped": list(self.skipped),
        }

    def save(self, path: Path) -> None:
        atomic_write_json(path, self.to_dict())

    @classmethod
    def load(cls, path: Path) -> "WorkspaceManifest":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"无法读取工作区清单: {path}: {exc}") from exc
        files: dict[str, FileState] = {}
        for item in data.get("files", []):
            try:
                files[str(item["path"])] = FileState(
                    int(item["size"]), int(item["mtime_ns"]), str(item["sha256"]),
                    bool(item.get("heavy")), bool(item.get("copied")))
            except (KeyError, TypeError, ValueError) as exc:
                raise CheckpointError(f"工作区清单缺字段: {item!r}") from exc
        return cls(str(data.get("root", "")), str(data.get("created_at", "")),
                   int(data.get("scan_started_ns", 0)), files,
                   list(data.get("skipped", [])))


@dataclass
class ChangeEntry:
    status: str                 # A 新增 / M 修改 / D 删除 / R 改名
    path: str
    old_path: str = ""
    old_size: int = 0
    new_size: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "path": self.path, "old_path": self.old_path,
                "old_size": self.old_size, "new_size": self.new_size}


@dataclass
class WorkspaceChanges:
    root: str
    entries: list[ChangeEntry] = field(default_factory=list)
    ignored: set[str] = field(default_factory=set)

    def paths(self) -> list[str]:
        return sorted(entry.path for entry in self.entries)

    def mark_ignored(self, ignored: set[str]) -> None:
        self.ignored = set(ignored)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "count": len(self.entries),
            "entries": [{**entry.to_dict(), "ignored": entry.path in self.ignored}
                        for entry in self.entries],
        }

    def save(self, path: Path) -> None:
        atomic_write_json(path, self.to_dict())


def _manifest_patterns(root: Path) -> tuple[str, ...]:
    try:
        lines = (root / MANIFEST_IGNORE_FILE).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    patterns: list[str] = []
    for line in lines:
        value = line.strip().replace("\\", "/")
        if not value or value.startswith("#"):
            continue
        patterns.append(value)
    return tuple(patterns)


def _manifest_excluder(patterns: tuple[str, ...]) -> Callable[[str, str], bool]:
    """Index literal rules and compile glob rules once for this scan."""
    names = set(MANIFEST_EXCLUDED_DIRS)
    paths: set[str] = set()
    prefixes: set[str] = set()
    name_globs: list[re.Pattern[str]] = []
    path_globs: list[re.Pattern[str]] = []
    for pattern in patterns:
        is_path = "/" in pattern
        if is_path:
            # Path rules also match a literal ancestor, including rules ending in "/".
            prefixes.add(pattern.rstrip("/"))
        if any(char in pattern for char in "*?["):
            globs = path_globs if is_path else name_globs
            globs.append(re.compile(fnmatch.translate(pattern)))
        elif is_path:
            paths.add(pattern)
        else:
            names.add(pattern)

    def excluded(rel: str, name: str) -> bool:
        # 只有项目根的 .nexus 是 nxs 自己的运行态；仓库里嵌套的 .nexus
        # （例如 sandbox/.nexus/）属于用户内容，必须出现在改动清单里。
        if rel == ".nexus" or rel.startswith(".nexus/"):
            return True
        if name in names or rel in paths:
            return True
        # The report copies small text files into its baseline and patch.
        normalized_name = name.casefold()
        if normalized_name == ".env" or normalized_name.startswith(".env."):
            return True
        if prefixes:
            parent = rel.rpartition("/")[0]
            while parent:
                if parent in prefixes:
                    return True
                parent = parent.rpartition("/")[0]
        for glob in name_globs:
            if glob.match(name):
                return True
        for glob in path_globs:
            if glob.match(rel):
                return True
        return False

    return excluded


def _looks_binary(head: bytes) -> bool:
    return b"\x00" in head[:8192]


def _file_state(path: Path, st: os.stat_result, dest: Path | None) -> FileState:
    if st.st_size > MANIFEST_HASH_LIMIT:
        return FileState(st.st_size, st.st_mtime_ns, "", heavy=True)
    digest = hashlib.sha256()
    head = b""
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            if not head:
                head = chunk[:8192]
            digest.update(chunk)
    sha = digest.hexdigest()
    copied = False
    if dest is not None and st.st_size <= MANIFEST_TEXT_LIMIT and not _looks_binary(head):
        dest.parent.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        copied = True
    return FileState(st.st_size, st.st_mtime_ns, sha, copied=copied)


def scan_workspace(root: Path, *, cache_manifest: "WorkspaceManifest | None" = None,
                   copy_to: Path | None = None) -> WorkspaceManifest:
    """内容级扫描整个工作区；copy_to 给定时把小的文本文件存成基线正文。"""
    root = _resolved(root)
    started_ns = time.time_ns()
    excluded = _manifest_excluder(_manifest_patterns(root))
    cache = cache_manifest.files if cache_manifest is not None else {}
    racy_before = (cache_manifest.scan_started_ns - RACY_WINDOW_NS
                   if cache_manifest is not None else 0)
    files: dict[str, FileState] = {}
    skipped: list[str] = []
    budget = [MANIFEST_COPY_BUDGET]
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        current_path, prefix = stack.pop()
        try:
            with os.scandir(current_path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        subdirs: list[tuple[Path, str]] = []
        for entry in entries:
            name = entry.name
            rel = prefix + name
            if excluded(rel, name):
                continue
            try:
                if entry.is_symlink():
                    skipped.append(rel)
                    continue
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append((Path(entry.path), rel + "/"))
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                skipped.append(rel)
                continue
            previous = cache.get(rel)
            if (copy_to is None and previous is not None
                    and previous.size == st.st_size
                    and previous.mtime_ns == st.st_mtime_ns
                    and st.st_mtime_ns < racy_before):
                files[rel] = previous
                continue
            dest = None
            if copy_to is not None and budget[0] > 0 and st.st_size <= budget[0]:
                dest = copy_to.joinpath(*PurePosixPath(rel).parts)
            try:
                state = _file_state(Path(entry.path), st, dest)
            except OSError:
                skipped.append(rel)
                continue
            if state.copied:
                budget[0] -= st.st_size
            files[rel] = state
        for sub in reversed(subdirs):
            stack.append(sub)
    return WorkspaceManifest(str(root), datetime.now(timezone.utc).isoformat(),
                             started_ns, files, skipped)


def _same_state(left: FileState, right: FileState) -> bool:
    if left.heavy or right.heavy:
        return left.size == right.size and left.mtime_ns == right.mtime_ns
    return left.sha256 == right.sha256


def _sha_groups(files: dict[str, FileState], paths: set[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for path in paths:
        state = files[path]
        if state.heavy or not state.sha256:
            continue
        groups.setdefault(state.sha256, []).append(path)
    return groups


def diff_manifests(before: WorkspaceManifest,
                   after: WorkspaceManifest) -> WorkspaceChanges:
    """两次清单之间的新增 / 修改 / 删除 / 改名；内容相同的一律不算改动。"""
    old_paths, new_paths = set(before.files), set(after.files)
    added = new_paths - old_paths
    deleted = old_paths - new_paths
    modified = {path for path in old_paths & new_paths
                if not _same_state(before.files[path], after.files[path])}
    renames: list[tuple[str, str]] = []
    old_groups = _sha_groups(before.files, deleted)
    new_groups = _sha_groups(after.files, added)
    for sha, olds in old_groups.items():
        news = new_groups.get(sha, [])
        # 只有一对一才敢认定改名；同内容多份时宁可报成新增 + 删除。
        if len(olds) == 1 and len(news) == 1:
            renames.append((olds[0], news[0]))
    for old_path, new_path in renames:
        deleted.discard(old_path)
        added.discard(new_path)
    entries = [ChangeEntry("M", path, old_size=before.files[path].size,
                           new_size=after.files[path].size) for path in modified]
    entries += [ChangeEntry("A", path, new_size=after.files[path].size) for path in added]
    entries += [ChangeEntry("D", path, old_size=before.files[path].size) for path in deleted]
    entries += [ChangeEntry("R", new_path, old_path=old_path,
                            old_size=before.files[old_path].size,
                            new_size=after.files[new_path].size)
                for old_path, new_path in renames]
    entries.sort(key=lambda item: item.path)
    return WorkspaceChanges(after.root, entries)


def mark_git_ignored(changes: WorkspaceChanges, cwd: Path) -> None:
    """把 git 不跟踪的改动单独标出来（生成物、日志、数据库）。"""
    paths = sorted({entry.path for entry in changes.entries}
                   | {entry.old_path for entry in changes.entries if entry.old_path})
    if not paths:
        return
    root = Path(changes.root)
    try:
        if _git_root(root) is None:
            return
        payload = b"\0".join(path.encode("utf-8", "surrogateescape")
                             for path in paths) + b"\0"
        result = _git(root, "check-ignore", "--stdin", "-z", check=False,
                      input_data=payload)
    except (CheckpointError, OSError):
        return
    if result.returncode not in (0, 1):
        return
    ignored = {raw.decode("utf-8", "surrogateescape")
               for raw in result.stdout.split(b"\0") if raw}
    changes.mark_ignored(ignored)


def _decode_text(data: bytes) -> str | None:
    if b"\x00" in data[:8192]:
        return None
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _read_text_file(path: Path) -> str | None:
    try:
        if path.stat().st_size > MANIFEST_TEXT_LIMIT:
            return None
        return _decode_text(path.read_bytes())
    except OSError:
        return None


def _git_show_text(cwd: Path, tree: str, path: str) -> str | None:
    """从基线 Git 树读旧正文；Git 轻量快照不落 base 时用。"""
    try:
        result = _git(cwd, "show", f"{tree}:{path}", check=False)
    except CheckpointError:
        return None
    if result.returncode != 0:
        return None
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _entry_diff(entry: ChangeEntry, root: Path, baseline_dir: Path | None,
                baseline_tree: str | None = None) -> str | None:
    old_text, new_text = "", ""
    old_label, new_label = "/dev/null", "/dev/null"
    if entry.status in ("M", "D", "R"):
        old_path = entry.old_path or entry.path
        old_text = None
        if baseline_dir is not None:
            old_file = baseline_dir.joinpath(*PurePosixPath(old_path).parts)
            if old_file.is_file():
                old_text = _read_text_file(old_file)
        if old_text is None and baseline_tree:
            old_text = _git_show_text(root, baseline_tree, old_path)
        if old_text is None:
            return None
        old_label = f"a/{old_path}"
    if entry.status in ("M", "A", "R"):
        new_file = root.joinpath(*PurePosixPath(entry.path).parts)
        new_text = _read_text_file(new_file)
        if new_text is None:
            return None
        new_label = f"b/{entry.path}"
    body = "".join(difflib.unified_diff(old_text.splitlines(keepends=True),
                                        new_text.splitlines(keepends=True),
                                        fromfile=old_label, tofile=new_label, n=3))
    # 源文件可能是 CRLF；统一成 LF，避免写文件时二次翻译出空行。
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    if not body and entry.status == "R":
        body = (f"similarity index 100%\n"
                f"rename from {entry.old_path}\nrename to {entry.path}\n")
    return body


def build_patch(changes: WorkspaceChanges, root: Path,
                baseline_dir: Path | None,
                baseline_tree: str | None = None) -> tuple[str, list[str]]:
    """生成精确到本次的 patch；取不到基线正文的文件记进 skipped。

    baseline_tree 是 Git 基线树哈希；baseline_dir 缺失时从树里读旧正文，
    这样 Git 项目不用再复制整份 base。
    """
    root = _resolved(root)
    chunks: list[str] = []
    skipped: list[str] = []
    total = 0
    for entry in changes.entries:
        body = _entry_diff(entry, root, baseline_dir, baseline_tree)
        if body is None:
            skipped.append(entry.path)
            continue
        if total + len(body) > MANIFEST_PATCH_LIMIT:
            skipped.append(entry.path)
            break
        total += len(body)
        header = f"diff --git a/{entry.old_path or entry.path} b/{entry.path}\n"
        chunks.append(header)
        if body:
            chunks.append(body if body.endswith("\n") else body + "\n")
    return "".join(chunks), skipped


def _checkpoint_name(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip(".-")
    if not safe:
        raise CheckpointError("checkpoint 名称为空")
    return safe


def create_checkpoint(cwd: Path, run_dir: Path, name: str = "CODE") -> CheckpointManifest:
    """Capture tracked, untracked and deleted Git state, or actual non-Git files."""
    cwd = cwd.resolve()
    if not cwd.is_dir():
        raise CheckpointError(f"工作目录不存在: {cwd}")
    checkpoint_dir = run_dir.resolve() / "checkpoints" / f"{_checkpoint_name(name)}-{uuid.uuid4().hex}"
    checkpoint_dir.mkdir(parents=True, exist_ok=False)
    created_at = datetime.now(timezone.utc).isoformat()
    ref = ""
    try:
        if _git_root(cwd) is not None:
            head_result = _git(cwd, "rev-parse", "--verify", "HEAD", check=False)
            head = head_result.stdout.decode("ascii", "replace").strip() \
                if head_result.returncode == 0 else ""
            tree = _git_snapshot_tree(cwd, checkpoint_dir)
            _git_tree_files(cwd, tree)
            ref = f"refs/nexus/checkpoints/{uuid.uuid4().hex}"
            _git(cwd, "update-ref", ref, tree)
            manifest = CheckpointManifest(
                version=1, kind="git", root=str(cwd), checkpoint_dir=str(checkpoint_dir),
                tree=tree, head=head, ref=ref, created_at=created_at,
            )
        else:
            files = _workspace_files(cwd)
            payload = checkpoint_dir / "payload"
            payload.mkdir()
            entries: list[CheckpointEntry] = []
            for rel, (digest, size) in sorted(files.items()):
                source = _target_path(cwd, rel)
                backup = _target_path(payload, rel)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, backup)
                if _sha256_file(backup) != digest or backup.stat().st_size != size:
                    raise CheckpointError(f"备份期间文件发生变化: {rel}")
                entries.append(CheckpointEntry(rel, digest, size, rel))
            manifest = CheckpointManifest(
                version=1, kind="files", root=str(cwd), checkpoint_dir=str(checkpoint_dir),
                entries=tuple(entries), created_at=created_at,
            )
        manifest.save()
        try:
            from nexus_core import git_refs
            git_refs.sync_manifest(cwd, run_dir.name, manifest.path)
        except Exception:
            pass
        return manifest
    except Exception:
        if ref:
            try:
                _git(cwd, "update-ref", "-d", ref, check=False)
            except CheckpointError:
                pass
        shutil.rmtree(checkpoint_dir, ignore_errors=True)
        raise


def from_manifest_dict(data: Any, checkpoint_dir: Path) -> CheckpointManifest:
    if not isinstance(data, dict) or data.get("version") != 1:
        raise CheckpointError("不支持的 checkpoint manifest 版本")
    kind = data.get("kind")
    if kind not in ("git", "files"):
        raise CheckpointError(f"非法 checkpoint 类型: {kind!r}")
    root = data.get("root")
    if not isinstance(root, str) or not root:
        raise CheckpointError("manifest 缺少 root")
    try:
        root_path = Path(root).resolve(strict=True)
    except OSError as exc:
        raise CheckpointError(f"manifest root 无效: {root}") from exc
    raw_entries = data.get("entries", [])
    if not isinstance(raw_entries, list):
        raise CheckpointError("manifest entries 必须是列表")
    entries: list[CheckpointEntry] = []
    seen: set[str] = set()
    for raw in raw_entries:
        if not isinstance(raw, dict):
            raise CheckpointError("manifest entry 必须是对象")
        path = _safe_relative(raw.get("path"))
        backup = _safe_relative(raw.get("backup", "")) if raw.get("backup", "") else ""
        digest = raw.get("sha256")
        size = raw.get("size")
        if path in seen:
            raise CheckpointError(f"manifest 路径重复: {path}")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise CheckpointError(f"manifest SHA-256 无效: {path}")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise CheckpointError(f"manifest 文件大小无效: {path}")
        if kind == "files" and not backup:
            raise CheckpointError(f"非 git manifest 缺少 backup: {path}")
        seen.add(path)
        entries.append(CheckpointEntry(path, digest, size, backup))
    tree = data.get("tree", "")
    head = data.get("head", "")
    ref = data.get("ref", "")
    for value, label in ((tree, "tree"), (head, "head")):
        if not isinstance(value, str) or (value and not re.fullmatch(r"[0-9a-f]{40,64}", value)):
            raise CheckpointError(f"manifest {label} 无效")
    if kind == "git" and (not tree or entries):
        raise CheckpointError("git manifest 缺少 tree 或包含 files")
    if kind == "files" and tree:
        raise CheckpointError("非 git manifest 不应包含 tree")
    if not isinstance(ref, str):
        raise CheckpointError("manifest ref 无效")
    return CheckpointManifest(
        version=1, kind=kind, root=str(root_path),
        checkpoint_dir=str(checkpoint_dir.resolve()), entries=tuple(entries),
        tree=tree, head=head, ref=ref, created_at=str(data.get("created_at", "")),
    )


def _preflight_file_backups(manifest: CheckpointManifest) -> None:
    payload = _resolved(Path(manifest.checkpoint_dir) / "payload")
    for entry in manifest.entries:
        backup = _target_path(payload, entry.backup)
        try:
            mode = backup.lstat().st_mode
        except FileNotFoundError as exc:
            raise CheckpointError(f"备份文件缺失: {entry.path}") from exc
        if not stat.S_ISREG(mode):
            raise CheckpointError(f"备份不是普通文件: {entry.path}")
        if backup.stat().st_size != entry.size or _sha256_file(backup) != entry.sha256:
            raise CheckpointError(f"备份 SHA-256 校验失败: {entry.path}")


def _remove_current_extras(root: Path, baseline: set[str], current: set[str]) -> None:
    for rel in sorted(current - baseline, key=lambda item: item.count("/"), reverse=True):
        target = _target_path(root, rel)
        try:
            if target.is_dir():
                target.rmdir()
            else:
                target.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise CheckpointError(f"无法移除 worker 新增路径: {rel}: {exc}") from exc


def _restore_git(cwd: Path, manifest: CheckpointManifest,
                 expected_current: WorkspaceSnapshot | None) -> None:
    if manifest.ref:
        _git(cwd, "rev-parse", "--verify", manifest.ref)
    baseline_files = _git_tree_files(cwd, manifest.tree)
    current_tree = _git_snapshot_tree(cwd, Path(manifest.checkpoint_dir))
    current_files = _git_tree_files(cwd, current_tree)
    current = WorkspaceSnapshot("git", current_tree)
    if current.fingerprint == manifest.tree:
        return
    if expected_current is not None and current.fingerprint != expected_current.fingerprint:
        raise CheckpointConflict("git 工作区在 worker 后快照之后被并发修改，拒绝恢复")
    _remove_current_extras(cwd, set(baseline_files), set(current_files))

    # A baseline file cannot replace a non-empty directory. Ignored files are
    # deliberately not in the Git snapshot, so fail instead of deleting them.
    for rel in baseline_files:
        target = _target_path(cwd, rel)
        if target.is_dir():
            try:
                target.rmdir()
            except OSError as exc:
                raise CheckpointError(f"恢复目标目录非空，拒绝覆盖: {rel}") from exc

    index = _temporary_index(Path(manifest.checkpoint_dir))
    try:
        _git(cwd, "read-tree", manifest.tree, index=index)
        _git(cwd, "checkout-index", "--all", "--force", index=index)
    finally:
        _remove_index(index)
    verified = _git_snapshot_tree(cwd, Path(manifest.checkpoint_dir))
    if verified != manifest.tree:
        raise CheckpointError("git checkpoint 恢复后校验失败")


def _restore_files(cwd: Path, manifest: CheckpointManifest,
                   expected_current: WorkspaceSnapshot | None) -> None:
    _preflight_file_backups(manifest)
    baseline = {entry.path: entry for entry in manifest.entries}
    current = _workspace_files(cwd)
    fingerprint = _non_git_fingerprint(current)
    if fingerprint == _non_git_fingerprint({path: (entry.sha256, entry.size)
                                            for path, entry in baseline.items()}):
        return
    if expected_current is not None and fingerprint != expected_current.fingerprint:
        raise CheckpointConflict("非 git 工作区在 worker 后快照之后被并发修改，拒绝恢复")
    _remove_current_extras(cwd, set(baseline), set(current))
    payload = _resolved(Path(manifest.checkpoint_dir) / "payload")
    for rel, entry in sorted(baseline.items()):
        target = _target_path(cwd, rel)
        if target.is_dir():
            try:
                target.rmdir()
            except OSError as exc:
                raise CheckpointError(f"恢复目标目录非空，拒绝覆盖: {rel}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        _assert_no_symlink_components(cwd, target)
        source = _target_path(payload, entry.backup)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp",
                                        dir=str(target.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as dst, source.open("rb") as src:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            if _sha256_file(tmp) != entry.sha256 or tmp.stat().st_size != entry.size:
                raise CheckpointError(f"恢复文件 SHA-256 校验失败: {rel}")
            os.replace(tmp, target)
        finally:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
    verified = _workspace_files(cwd)
    expected = {path: (entry.sha256, entry.size) for path, entry in baseline.items()}
    if verified != expected:
        raise CheckpointError("非 git checkpoint 恢复后校验失败")


def preview_checkpoint(cwd: Path, manifest: CheckpointManifest) -> tuple[WorkspaceSnapshot, list[tuple[str, str]]]:
    """Compare current working files to the checkpoint without writing the worktree."""
    cwd = cwd.resolve()
    if manifest.root != str(cwd):
        raise CheckpointError("检查点不属于当前工作区")
    current = snapshot_workspace(cwd)
    if current.kind != manifest.kind:
        raise CheckpointError("工作区类型已改变")
    if manifest.kind == "git":
        before = _git_tree_files(cwd, manifest.tree)
        after = _git_tree_files(cwd, current.fingerprint)
    else:
        _preflight_file_backups(manifest)
        before = {entry.path: (entry.sha256, entry.size) for entry in manifest.entries}
        after = _workspace_files(cwd)
    if snapshot_workspace(cwd) != current:
        raise CheckpointConflict("生成预览期间工作区发生变化")
    changes = [
        ("恢复" if path not in after else "移除" if path not in before else "还原", path)
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path)
    ]
    return current, changes


def restore_checkpoint(cwd: Path, manifest: CheckpointManifest,
                       expected_current: WorkspaceSnapshot | None = None) -> None:
    """Restore only when hashes, paths and the observed worker state all agree."""
    cwd = cwd.resolve()
    if manifest.root != str(cwd):
        raise CheckpointError(f"checkpoint root 不匹配: {manifest.root} != {cwd}")
    if manifest.kind == "git":
        if _git_root(cwd) is None:
            raise CheckpointError("git checkpoint 需要在原 Git 仓库恢复")
        _restore_git(cwd, manifest, expected_current)
    elif manifest.kind == "files":
        if _git_root(cwd) is not None:
            raise CheckpointError("非 git checkpoint 不能在 Git 仓库恢复")
        _restore_files(cwd, manifest, expected_current)
    else:
        raise CheckpointError(f"未知 checkpoint 类型: {manifest.kind}")


def normalize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Normalize run data with the legacy checkpoint error contract."""
    try:
        return normalize_run_state(state)
    except RunStateError as exc:
        raise CheckpointError(str(exc)) from exc


def transition_state(
    run: Path,
    state: dict[str, Any],
    phase: RunPhase | str,
    last_error: str | None = None,
    reset: bool = False,
    *,
    write_state: Callable[[Path, dict[str, Any]], None] | None = None,
) -> RunPhase:
    """Apply a run-phase transition and atomically persist it by default."""
    try:
        target = apply_transition(state, phase, last_error, reset)
    except RunStateError as exc:
        raise CheckpointError(str(exc)) from exc

    writer = write_run_state if write_state is None else write_state
    writer(run / "state.json", state)
    return target
