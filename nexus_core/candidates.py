"""Immutable single-page Web deliveries attached to successful project runs."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import tempfile

ENTRY = "nxs-preview.html"
REQUEST_PREFIX = "制作可体验成品（单文件网页）"
LIMIT = 8 * 1024 * 1024
_NAME = re.compile(r"candidate-([0-9a-f]{64})\.html")
_STABLE_DIR = "candidates"
_STABLE_STATE = "stable.json"


def _local(root: Path, path: Path) -> bool:
    return path.resolve() == root.resolve() / path.relative_to(root)


@dataclass(frozen=True)
class Candidate:
    project: Path
    file: Path

    def read(self) -> str:
        match = _NAME.fullmatch(self.file.name)
        if not match or not _local(self.project, self.file):
            raise ValueError("候选文件位置已变化")
        with self.file.open("rb") as stream:
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT or sha256(data).hexdigest() != match[1]:
            raise ValueError("候选文件与保存时的内容不一致")
        return data.decode("utf-8-sig")


def capture(root: Path, run: Path) -> str:
    source = root / ENTRY
    if run.parent != root / ".nexus" / "runs" or not _local(root, run) or not _local(root, source):
        raise ValueError("候选文件必须位于本项目及对应运行目录")
    with source.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    return store(root, run, data).file.name


def store(root: Path, directory: Path, data: bytes) -> Candidate:
    if not _local(root, directory) or not directory.is_dir():
        raise ValueError("候选快照目录异常")
    if not data.strip() or len(data) > LIMIT:
        raise ValueError("候选网页须为非空且不超过 8 MiB 的 UTF-8 单文件")
    data.decode("utf-8-sig")
    dest = directory / f"candidate-{sha256(data).hexdigest()}.html"
    candidate = Candidate(root, dest)
    if not _local(root, dest):
        raise ValueError("候选快照路径异常")
    if dest.exists():
        candidate.read()
        return candidate
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    return candidate


def history(root: Path) -> list[Candidate]:
    root = Path(root).resolve()
    runs = root / ".nexus" / "runs"
    archive = root / ".nexus" / _STABLE_DIR
    items: dict[str, tuple[int, int, str, Candidate]] = {}

    def add(path: Path, priority: int) -> None:
        match = _NAME.fullmatch(path.name)
        if (not match or not _local(root, path) or not path.is_file()):
            return
        candidate = Candidate(root, path)
        item = (priority, path.stat().st_mtime_ns, str(path), candidate)
        previous = items.get(match[1])
        if previous is None or item[:3] > previous[:3]:
            items[match[1]] = item

    if _local(root, runs) and runs.is_dir():
        for run in runs.iterdir():
            if run.is_dir() and _local(root, run):
                for path in run.glob("candidate-*.html"):
                    add(path, 0)
    if _local(root, archive) and archive.is_dir():
        for path in archive.glob("candidate-*.html"):
            add(path, 1)
    ordered = sorted(items.values(), key=lambda item: (item[1], item[2]), reverse=True)
    return [item[3] for item in ordered]


def stable_candidate(root: Path) -> Candidate | None:
    root = Path(root).resolve()
    state_file = root / ".nexus" / _STABLE_DIR / _STABLE_STATE
    if not _local(root, state_file):
        raise ValueError("稳定版记录路径异常")
    if not state_file.exists():
        if state_file.is_symlink():
            raise ValueError("稳定版记录路径异常")
        return None
    if not state_file.is_file():
        raise ValueError("稳定版记录路径异常")
    with state_file.open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("稳定版记录过大")
    try:
        state = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("稳定版记录格式错误") from exc
    if not isinstance(state, dict) or state.get("version") != 1:
        raise ValueError("稳定版记录版本不受支持")
    name = state.get("candidate")
    match = _NAME.fullmatch(name) if isinstance(name, str) else None
    if not match or state.get("sha256") != match[1]:
        raise ValueError("稳定版记录内容无效")
    path = root / ".nexus" / _STABLE_DIR / name
    if not _local(root, path) or not path.is_file():
        raise ValueError("稳定版快照缺失或路径异常")
    candidate = Candidate(root, path)
    candidate.read()
    return candidate


def set_stable(root: Path, candidate: Candidate) -> Candidate:
    root = Path(root).resolve()
    if (candidate.project.resolve() != root or not _local(root, candidate.file)
            or not candidate.file.is_file()):
        raise ValueError("只能确认本项目中的候选版本")
    candidate.read()
    match = _NAME.fullmatch(candidate.file.name)
    if not match:
        raise ValueError("候选版本名称无效")
    with candidate.file.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT or sha256(data).hexdigest() != match[1]:
        raise ValueError("候选文件与保存时的内容不一致")
    data.decode("utf-8-sig")

    metadata = root / ".nexus"
    directory = metadata / _STABLE_DIR
    if not _local(root, metadata) or not _local(root, directory):
        raise ValueError("稳定版目录路径异常")
    directory.mkdir(parents=True, exist_ok=True)
    if not _local(root, directory):
        raise ValueError("稳定版目录路径异常")

    archived_path = directory / candidate.file.name
    if archived_path.exists():
        archived = Candidate(root, archived_path)
        archived.read()
    else:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            tmp = Path(temp.name)
            try:
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
                temp.close()
                os.replace(tmp, archived_path)
            finally:
                tmp.unlink(missing_ok=True)

    state_file = directory / _STABLE_STATE
    if not _local(root, state_file):
        raise ValueError("稳定版记录路径异常")
    state = {
        "version": 1,
        "candidate": archived_path.name,
        "sha256": match[1],
        "confirmed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=directory, delete=False) as temp:
        tmp = Path(temp.name)
        try:
            json.dump(state, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(tmp, state_file)
        finally:
            tmp.unlink(missing_ok=True)
    return Candidate(root, archived_path)
