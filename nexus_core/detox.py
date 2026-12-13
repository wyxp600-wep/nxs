# -*- coding: utf-8 -*-
"""无头 Detox：扫描过期运行产物，移动到 .nexus/trash 归档，可恢复。"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class ScanItem:
    path: str
    kind: str
    bytes: int
    mtime: float

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "kind": self.kind,
                "bytes": self.bytes, "mtime": self.mtime}


def _size(path: Path) -> int:
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def referenced_bundle_blobs(project_root: str | Path) -> set[str] | None:
    """Return SHA-256 digests referenced by live bundle manifests, or None on parse error (fail-safe)."""
    root = Path(project_root)
    product_dir = root / ".nexus" / "product"
    builds_dir = product_dir / "builds"
    referenced: set[str] = set()
    bundle_files: set[Path] = set()

    if builds_dir.is_dir():
        for manifest in builds_dir.glob("bundle-*.json"):
            if manifest.is_file():
                bundle_files.add(manifest)

    db_path = product_dir / "product.db"
    if db_path.is_file():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0) as conn:
                rows = conn.execute("SELECT file FROM build WHERE file LIKE 'bundle-%.json'").fetchall()
            for (filename,) in rows:
                if isinstance(filename, str) and filename:
                    bundle_files.add(builds_dir / filename)
        except sqlite3.Error:
            return None

    for manifest_path in sorted(bundle_files):
        if not manifest_path.is_file():
            return None
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, dict):
            return None
        for meta in files.values():
            if not isinstance(meta, dict):
                return None
            digest = str(meta.get("sha256") or "")
            if _HEX64.fullmatch(digest):
                referenced.add(digest)
    return referenced


def scan(project_root: str | Path, older_than_days: int = 30,
         now: float | None = None) -> list[ScanItem]:
    root = Path(project_root)
    cutoff = (now if now is not None else time.time()) - older_than_days * 86400
    items: list[ScanItem] = []
    runs = root / ".nexus" / "runs"
    if runs.is_dir():
        for child in sorted(runs.iterdir()):
            try:
                mtime = child.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                items.append(ScanItem(str(child), "run", _size(child), mtime))
    shadow = root / ".nexus" / "shadow"
    if shadow.is_dir():
        for child in sorted(shadow.glob("*.json")):
            if child.name == "last-run.json":
                continue
            try:
                mtime = child.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                items.append(ScanItem(str(child), "shadow", _size(child), mtime))
    blobs = root / ".nexus" / "product" / "blobs"
    if blobs.is_dir():
        referenced = referenced_bundle_blobs(root)
        if referenced is not None:
            for child in sorted(blobs.iterdir()):
                if not child.is_file() or not _HEX64.fullmatch(child.name):
                    continue
                if child.name in referenced:
                    continue
                try:
                    mtime = child.stat().st_mtime
                except OSError:
                    continue
                if mtime < cutoff:
                    items.append(ScanItem(str(child), "blob", _size(child), mtime))
    return items


def purge(project_root: str | Path, paths: list[str],
          now: float | None = None) -> str:
    root = Path(project_root)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    batch = root / ".nexus" / "trash" / stamp
    batch.mkdir(parents=True, exist_ok=False)
    moved: list[dict[str, str]] = []
    for raw in paths:
        source = Path(raw)
        try:
            relative = source.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            continue
        target = batch / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        try:
            shutil.move(str(source), str(target))
        except OSError:
            continue
        moved.append({"from": str(relative), "to": str(target)})
    (batch / "manifest.json").write_text(json.dumps({
        "batch": stamp,
        "created_at": stamp,
        "moved": moved,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return stamp


def list_batches(project_root: str | Path) -> list[dict[str, Any]]:
    directory = Path(project_root) / ".nexus" / "trash"
    if not directory.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for manifest in sorted(directory.glob("*/manifest.json"), reverse=True):
        try:
            value = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                rows.append(value)
        except (OSError, json.JSONDecodeError):
            continue
    return rows


def restore(project_root: str | Path, batch: str) -> int:
    root = Path(project_root)
    directory = root / ".nexus" / "trash" / batch
    manifest = directory / "manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    restored = 0
    for row in data.get("moved", []):
        source = directory / str(row.get("from") or "")
        target = root / str(row.get("from") or "")
        if not source.exists() or target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(source), str(target))
            restored += 1
        except OSError:
            continue
    if restored:
        try:
            manifest.unlink()
        except OSError:
            pass
        try:
            directory.rmdir()
        except OSError:
            pass
    return restored
