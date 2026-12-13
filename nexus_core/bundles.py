# -*- coding: utf-8 -*-
"""Content-addressed multi-file Web bundle snapshots backed by deduplicated blobs."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Iterator

BUNDLE_FILE_RE = re.compile(r"bundle-([0-9a-f]{64})\.json")
_HEX64 = re.compile(r"[0-9a-f]{64}")
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_BUNDLE_FILES = 500
_BLOBS_DIR = "blobs"

_MIME_BY_EXT: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}
_FORBIDDEN_PARTS = frozenset((".git", ".nexus", "..", "."))


def is_bundle_filename(name: str) -> bool:
    return bool(BUNDLE_FILE_RE.fullmatch(str(name or "")))


def is_bundle(candidate: object) -> bool:
    return isinstance(candidate, Bundle)


def _local(root: Path, path: Path) -> bool:
    try:
        return path.resolve() == root.resolve() / path.relative_to(root)
    except ValueError:
        return False


def normalize_rel_path(raw: str) -> str:
    """Validate and normalize a bundle-relative POSIX path, rejecting traversal or hidden VCS dirs."""
    text = str(raw or "").replace("\\", "/").strip()
    if not text or text.startswith("/") or len(text) > 320:
        raise ValueError(f"产物相对路径无效：{raw!r}")
    if any(ord(ch) < 32 or ch in (":", "*", "?", '"', "<", ">", "|") for ch in text):
        raise ValueError(f"产物路径包含非法字符：{raw!r}")
    parts = text.split("/")
    if any(not part or part in _FORBIDDEN_PARTS for part in parts):
        raise ValueError(f"产物路径不允许越界或访问隐藏目录：{raw!r}")
    return "/".join(parts)


def guess_mime(rel_path: str) -> str:
    ext = Path(rel_path).suffix.lower()
    return _MIME_BY_EXT.get(ext, "application/octet-stream")


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, prefix=".bundle-") as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)


def _blobs_root(project: Path) -> Path:
    root = Path(project).resolve()
    blobs = root / ".nexus" / "product" / _BLOBS_DIR
    if not _local(root, blobs):
        raise ValueError("产物 Blob 目录路径异常")
    return blobs


@dataclass(frozen=True)
class Bundle:
    project: Path
    file: Path

    @property
    def sha256(self) -> str:
        match = BUNDLE_FILE_RE.fullmatch(self.file.name)
        if not match:
            raise ValueError("多文件产物清单名称无效")
        return match[1]

    def load_manifest(self) -> dict:
        match = BUNDLE_FILE_RE.fullmatch(self.file.name)
        if not match or not _local(self.project, self.file) or not self.file.is_file():
            raise ValueError("多文件产物清单缺失或位置已变化")
        raw = self.file.read_bytes()
        if not raw or len(raw) > 4 * 1024 * 1024 or sha256(raw).hexdigest() != match[1]:
            raise ValueError("多文件产物清单与保存时的内容不一致")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("多文件产物清单格式损坏") from exc
        if (
            not isinstance(data, dict)
            or data.get("schema") != 1
            or not isinstance(data.get("entry"), str)
            or not isinstance(data.get("files"), dict)
            or not data["files"]
            or len(data["files"]) > MAX_BUNDLE_FILES
        ):
            raise ValueError("多文件产物清单字段无效")
        entry = normalize_rel_path(data["entry"])
        if entry not in data["files"]:
            raise ValueError("多文件产物清单缺少入口文件")
        return data

    def entry_path(self) -> str:
        return normalize_rel_path(self.load_manifest()["entry"])

    def read_file(self, rel_path: str) -> tuple[bytes, str]:
        manifest = self.load_manifest()
        rel = normalize_rel_path(rel_path)
        meta = manifest["files"].get(rel)
        if not isinstance(meta, dict):
            raise FileNotFoundError(f"产物中不存在文件：{rel}")
        digest = str(meta.get("sha256") or "")
        size = meta.get("size")
        if not _HEX64.fullmatch(digest) or type(size) is not int or not 0 <= size <= MAX_FILE_BYTES:
            raise ValueError(f"产物文件元数据无效：{rel}")
        blobs = _blobs_root(self.project)
        blob_path = blobs / digest
        if not _local(self.project, blob_path) or not blob_path.is_file():
            raise ValueError(f"产物文件内容缺失：{rel}")
        data = blob_path.read_bytes()
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise ValueError(f"产物文件内容已变化：{rel}")
        mime = str(meta.get("mime") or guess_mime(rel))
        return data, mime

    def read(self) -> str:
        """Read entry HTML document as UTF-8 text (compatible with Candidate.read)."""
        data, _ = self.read_file(self.entry_path())
        return data.decode("utf-8-sig")

    def iter_files(self) -> Iterator[tuple[str, bytes, str]]:
        manifest = self.load_manifest()
        for rel in sorted(manifest["files"]):
            data, mime = self.read_file(rel)
            yield rel, data, mime


def _collect_source_files(source: dict[str, bytes] | Path) -> dict[str, bytes]:
    if isinstance(source, dict):
        collected: dict[str, bytes] = {}
        for raw_rel, content in source.items():
            rel = normalize_rel_path(raw_rel)
            if not isinstance(content, (bytes, bytearray)):
                raise ValueError(f"产物文件内容必须为字节串：{rel}")
            collected[rel] = bytes(content)
        return collected
    if isinstance(source, Path):
        base = source.resolve()
        if not base.is_dir():
            raise ValueError("多文件产物源目录不存在")
        collected = {}
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = [d for d in sorted(dirnames) if d not in _FORBIDDEN_PARTS]
            current = Path(dirpath)
            if current.is_symlink():
                raise ValueError("多文件产物目录不允许包含符号链接")
            for name in sorted(filenames):
                fp = current / name
                if fp.is_symlink():
                    raise ValueError(f"多文件产物不允许包含符号链接：{name}")
                rel = normalize_rel_path(fp.relative_to(base).as_posix())
                collected[rel] = fp.read_bytes()
        return collected
    raise ValueError("多文件产物输入必须为目录或文件映射")


def store_bundle(
    root: Path,
    directory: Path,
    source: dict[str, bytes] | Path,
    *,
    entry: str = "index.html",
    kind: str = "web_bundle",
    source_anchors: str = "",
) -> Bundle:
    """Persist a multi-file Web bundle with content-addressed blobs and immutable manifest."""
    root = Path(root).resolve()
    directory = Path(directory).resolve()
    if not _local(root, directory) or not directory.is_dir():
        raise ValueError("多文件产物快照目录异常")

    files = _collect_source_files(source)
    if not files:
        raise ValueError("多文件产物不能为空")
    if len(files) > MAX_BUNDLE_FILES:
        raise ValueError(f"多文件产物文件数超过上限（最多 {MAX_BUNDLE_FILES} 个）")

    entry_rel = normalize_rel_path(entry)
    if entry_rel not in files:
        raise ValueError(f"多文件产物缺少入口文件：{entry_rel}")

    total_bytes = 0
    for rel, data in files.items():
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"单文件超过 16 MiB 上限：{rel}")
        total_bytes += len(data)
        if total_bytes > MAX_BUNDLE_BYTES:
            raise ValueError("多文件产物总大小超过 64 MiB 上限")

    entry_bytes = files[entry_rel]
    if not entry_bytes.strip():
        raise ValueError("多文件产物入口 HTML 不能为空")
    entry_bytes.decode("utf-8-sig")

    blobs = _blobs_root(root)
    blobs.mkdir(parents=True, exist_ok=True)
    manifest_files: dict[str, dict] = {}
    for rel in sorted(files):
        data = files[rel]
        digest = sha256(data).hexdigest()
        blob_path = blobs / digest
        if not _local(root, blob_path):
            raise ValueError("产物 Blob 路径异常")
        if blob_path.exists():
            if sha256(blob_path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"产物 Blob 校验损坏：{rel}")
        else:
            _atomic_write_bytes(blob_path, data)
        manifest_files[rel] = {
            "sha256": digest,
            "size": len(data),
            "mime": guess_mime(rel),
        }

    manifest: dict[str, object] = {
        "schema": 1,
        "kind": str(kind or "web_bundle"),
        "entry": entry_rel,
        "total_bytes": total_bytes,
        "files": manifest_files,
    }
    if source_anchors:
        manifest["source_anchors"] = normalize_rel_path(source_anchors)

    raw_manifest = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    manifest_digest = sha256(raw_manifest).hexdigest()
    dest = directory / f"bundle-{manifest_digest}.json"
    if not _local(root, dest):
        raise ValueError("多文件产物清单路径异常")
    bundle = Bundle(root, dest)
    if dest.exists():
        bundle.load_manifest()
        return bundle
    _atomic_write_bytes(dest, raw_manifest)
    return bundle
