"""nxs 与 agent-projects guard 的桥接层。

唯一事实源仍是 `%USERPROFILE%\\.agent-projects\\registry.json`；这里只调用
同一份 `guard.mjs`，不复制第二套判定规则。guard 缺失时一律 fail-open，
不让副本治理故障阻塞正常调度。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from nexus_core.process_job import creation_flags

GUARD_TIMEOUT = 10


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))


def guard_bin() -> Path | None:
    override = os.environ.get("AGENT_GUARD_BIN")
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    path = _home() / ".agent-projects" / "bin" / "guard.mjs"
    return path if path.is_file() else None


def _node() -> str:
    override = os.environ.get("AGENT_GUARD_NODE")
    if override:
        return override
    found = shutil.which("node")
    if found:
        return found
    for candidate in (r"C:\Program Files\nodejs\node.exe",
                      r"C:\Program Files (x86)\nodejs\node.exe"):
        if Path(candidate).is_file():
            return candidate
    return "node"


def _run(args: list[str]) -> dict | None:
    bin_path = guard_bin()
    if bin_path is None:
        return None
    try:
        proc = subprocess.run(
            [_node(), str(bin_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GUARD_TIMEOUT,
            creationflags=creation_flags(new_group=False),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    raw = (proc.stdout or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def available() -> bool:
    return guard_bin() is not None


def registered_projects() -> list[dict]:
    """Read the active project roots without changing the guard registry."""
    try:
        data = json.loads((_home() / ".agent-projects" / "registry.json").read_text(encoding="utf-8-sig"))
        projects = data.get("projects", {})
        return [project for project in projects.values() if isinstance(project, dict)]
    except (OSError, ValueError, AttributeError):
        return []


def resolve(path: Path | str) -> dict | None:
    return _run(["resolve", "--path", str(path)])


def check(path: Path | str, op: str = "write") -> dict | None:
    return _run(["check", "--path", str(path), "--op", op])


def preflight(cwd: Path) -> tuple[bool, str]:
    """派发前检查工作目录。guard 缺失时放行；受管 worktree 继承已放行父根权限。"""
    data = check(cwd, "write")
    if data is None:
        return True, ""
    if str(data.get("decision", "")).lower() == "deny":
        try:
            from nexus_core.worktree_pool import is_managed_worktree
            parent_root = is_managed_worktree(cwd)
            if parent_root is not None:
                parent_data = check(parent_root, "write")
                if parent_data is None or str(parent_data.get("decision", "")).lower() != "deny":
                    return True, ""
        except Exception:
            pass
        return False, str(data.get("reason") or "目标不是 active 根")
    return True, ""


def active_root(cwd: Path) -> Path | None:
    data = resolve(cwd)
    if not data:
        return None
    root = data.get("active_root") or data.get("activeRoot")
    if not root:
        return None
    try:
        return Path(str(root))
    except (OSError, ValueError):
        return None


def absolutize(files, cwd: Path) -> tuple[list[str], Path]:
    """按照任务工作目录解析相对文件，并返回所属的 active 根。"""
    workspace = cwd.resolve()
    root = active_root(cwd) or workspace
    out: list[str] = []
    for name in files or []:
        path = Path(str(name))
        if not path.is_absolute():
            path = workspace / path
        try:
            path = path.resolve()
        except OSError:
            pass
        out.append(str(path))
    return out, root


def absolutize_contract(contract: dict, cwd: Path) -> dict:
    original = [str(name) for name in contract.get("files", [])]
    files, root = absolutize(original, cwd)
    enriched = dict(contract)
    enriched["files"] = files
    enriched["files_rel"] = original
    enriched["active_root"] = str(root)
    enriched["cwd"] = str(cwd.resolve())
    return enriched


def git_root(cwd: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=creation_flags(new_group=False),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    try:
        return Path(text).resolve()
    except OSError:
        return None


def stamp_snapshot(cwd: Path, baseline_dir: Path, run: Path) -> dict | None:
    """给 runs/<id>/base 写指纹；同时把判定结果落到 run/guard.json。"""
    data = resolve(cwd)
    baseline_dir.mkdir(parents=True, exist_ok=True)
    run.mkdir(parents=True, exist_ok=True)
    if data is None:
        (run / "guard.json").write_text(
            json.dumps({"available": False, "cwd": str(cwd)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return None
    (run / "guard.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    root = data.get("active_root") or data.get("activeRoot")
    if root:
        fingerprint = Path(str(root)) / ".project-id"
        if fingerprint.is_file():
            shutil.copy2(fingerprint, baseline_dir / ".project-id")
            return data
    (baseline_dir / "guard.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return data
