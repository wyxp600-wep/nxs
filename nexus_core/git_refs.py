# -*- coding: utf-8 -*-
"""把 nxs 检查点映射为 nexus 可读的 Git 引用。

保留 nxs 原有的 refs/nexus/checkpoints/<uuid>，双写：
  refs/nexus/runs/<run_id>/<kind>-<NN>
  refs/nexus/runs/<run_id>/latest
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from nexus_core.paths import safe_ref_component
from nexus_core.process_job import creation_flags


def _git(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=30, check=check,
                          creationflags=creation_flags(new_group=False))


def _manifest_kind(manifest_path: Path) -> str:
    name = manifest_path.parent.name
    prefix = name.split("-", 1)[0].upper()
    return prefix if prefix in ("CODE", "ACCEPT", "TOOL") else "CODE"


def _checkpoint_indexes(run_dir: Path) -> dict[Path, int]:
    grouped: dict[str, list[Path]] = {}
    for manifest in (run_dir / "checkpoints").glob("*/manifest.json"):
        grouped.setdefault(_manifest_kind(manifest), []).append(manifest.parent)
    result: dict[Path, int] = {}
    for kind, dirs in grouped.items():
        dirs.sort(key=lambda p: p.stat().st_mtime)
        for index, directory in enumerate(dirs, 1):
            result[directory / "manifest.json"] = index
    return result


def sync_manifest(project_root: str | Path, run_id: str,
                  manifest_path: str | Path) -> list[str]:
    """把单个 manifest 的 tree 写成 run 级 ref。返回创建的 ref 列表。"""
    root = Path(project_root).resolve()
    path = Path(manifest_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict) or data.get("kind") != "git":
        return []
    tree = str(data.get("tree") or "")
    if not tree:
        return []
    run_component = safe_ref_component(run_id)
    kind = _manifest_kind(path).lower()
    indexes = _checkpoint_indexes(path.parent.parent)
    index = indexes.get(path, 1)
    refs = [f"refs/nexus/runs/{run_component}/{kind}-{index:02d}"]
    created: list[str] = []
    for ref in refs + [f"refs/nexus/runs/{run_component}/latest"]:
        try:
            result = _git(root, "update-ref", ref, tree)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            created.append(ref)
    return created


def sync_run(project_root: str | Path, run_dir: str | Path) -> list[str]:
    run = Path(run_dir).resolve()
    created: list[str] = []
    for manifest in sorted((run / "checkpoints").glob("*/manifest.json"),
                           key=lambda p: p.stat().st_mtime):
        created.extend(sync_manifest(project_root, run.name, manifest))
    return created


def list_run_refs(project_root: str | Path, run_id: str) -> list[str]:
    root = Path(project_root).resolve()
    prefix = f"refs/nexus/runs/{safe_ref_component(run_id)}/"
    try:
        result = _git(root, "for-each-ref", "--format=%(refname)", prefix)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def ref_tree(project_root: str | Path, ref: str) -> str | None:
    root = Path(project_root).resolve()
    try:
        result = _git(root, "rev-parse", "--verify", ref)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def decorator_for_manifest(data: dict[str, Any]) -> dict[str, Any]:
    """给 manifest 增加 run 级 ref 提示（不修改原文件）。"""
    result = dict(data)
    run_id = Path(str(data.get("checkpoint_dir") or "")).parent.parent.name
    result["run_id"] = run_id
    return result
