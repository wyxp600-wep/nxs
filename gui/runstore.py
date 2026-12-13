# -*- coding: utf-8 -*-
"""读取 .nexus/runs 的运行产物。只读，不写，不做锁。

GUI 与 TUI 可以同时看同一条运行：state.json 由 nxs 原子写入，
这里只取快照，写操作仍回到 nxs 自己的 workspace_lock。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from nexus_core.process_job import creation_flags

RUN_ROOT = ".nexus"
STAGE_KEYS = ("strategist", "commander", "worker")
ARTIFACTS = {"strategist": "01-brief.md", "commander": "02-plan.md", "worker": "03-exec.md"}


@dataclass
class Checkpoint:
    index: int
    label: str
    kind: str
    path: Path
    mtime: float
    files: int = 0
    diff_lines: int = 0


@dataclass
class StageState:
    key: str
    status: str = "idle"          # idle / running / done / failed / aborted
    elapsed: float = 0.0
    attempt: int = 0
    error: str = ""
    artifact: str = ""
    chars: int = 0


@dataclass
class RunInfo:
    run_id: str
    path: Path
    requirement: str = ""
    phase: str = ""
    result_status: str = ""
    stage_index: int = -1
    updated: float = 0.0
    total_seconds: float = 0.0
    repair_round: int = 0
    last_error: str = ""
    breaker: dict = field(default_factory=dict)
    stages: dict[str, StageState] = field(default_factory=dict)
    checkpoints: list[Checkpoint] = field(default_factory=list)
    brief: str = ""
    plan: str = ""
    exec_text: str = ""
    answer: str = ""
    log_path: Path | None = None
    log_size: int = 0
    state_mtime_ns: int = 0
    # 引擎分配（GUI 设置面板可覆盖）
    engines: dict[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.phase in ("running", "plan_review", "acceptance", "repair",
                              "planning", "executing", "verifying", "repairing")

    @property
    def title(self) -> str:
        text = " ".join(self.requirement.split())
        return text or self.run_id


def _read_json(path: Path) -> dict:
    try:
        if path.is_file() and path.stat().st_size <= 4 * 1024 * 1024:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def _read_text(path: Path, limit: int = 400_000) -> str:
    try:
        if path.is_file():
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                return handle.read(limit)
    except OSError:
        pass
    return ""


def _stage_status(raw: dict, artifact_exists: bool) -> str:
    status = str(raw.get("status") or "").lower()
    if status in ("ok", "succeeded"):
        return "done"
    if status == "repair":
        return "running"
    if status == "skipped":
        return status
    if status in ("running", "done", "succeeded", "failed", "aborted", "blocked", "cancelled"):
        return status
    if artifact_exists:
        return "done"
    return "idle"


def _checkpoints(run: Path) -> list[Checkpoint]:
    directory = run / "checkpoints"
    if not directory.is_dir():
        return []
    items: list[Checkpoint] = []
    for manifest in directory.glob("*/manifest.json"):
        name = manifest.parent.name
        kind = name.split("-", 1)[0]
        data = _read_json(manifest)
        files = 0
        diff_lines = 0
        entries = data.get("entries") or data.get("files") or data.get("changes") or []
        if isinstance(entries, list):
            files = len(entries)
            for entry in entries:
                if isinstance(entry, dict):
                    diff_lines += int(entry.get("added", 0) or 0) + int(entry.get("removed", 0) or 0)
        try:
            mtime = manifest.stat().st_mtime
        except OSError:
            mtime = 0.0
        items.append(Checkpoint(index=0, label=name, kind=kind, path=manifest.parent,
                                mtime=mtime, files=files, diff_lines=diff_lines))
    items.sort(key=lambda item: item.mtime)
    for index, item in enumerate(items, 1):
        item.index = index
    return items


_RUN_CACHE: dict[str, tuple[tuple[int, int, int, int, int], RunInfo]] = {}


def load_run(run: Path, engines: dict[str, str] | None = None) -> RunInfo:
    state_path = run / "state.json"
    log_path = run / "run.log"
    try:
        st_state = state_path.stat()
        state_mtime_ns, state_size = st_state.st_mtime_ns, st_state.st_size
    except OSError:
        state_mtime_ns, state_size = 0, 0
    try:
        st_log = log_path.stat()
        log_size, log_mtime_ns, updated = st_log.st_size, st_log.st_mtime_ns, st_log.st_mtime
    except OSError:
        log_size, log_mtime_ns, updated = 0, 0, 0.0
    try:
        dir_mtime_ns = run.stat().st_mtime_ns
    except OSError:
        dir_mtime_ns = 0
    cache_key = str(run)
    sig = (state_mtime_ns, state_size, log_mtime_ns, log_size, dir_mtime_ns)
    if not engines:
        hit = _RUN_CACHE.get(cache_key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    state = _read_json(state_path)
    stages_raw = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    engines = dict(engines or {})
    stages: dict[str, StageState] = {}
    for key in STAGE_KEYS:
        raw = stages_raw.get(key) if isinstance(stages_raw.get(key), dict) else {}
        if isinstance(raw.get("cli"), str) and raw["cli"]:
            engines[key] = raw["cli"]
        artifact = run / ARTIFACTS[key]
        text = _read_text(artifact)
        stages[key] = StageState(
            key=key,
            status=_stage_status(raw, bool(text)),
            elapsed=float(raw.get("elapsed", 0) or 0),
            attempt=int(raw.get("attempt", 0) or 0),
            error=str(raw.get("error", "") or "")[:400],
            artifact=str(artifact) if text else "",
            chars=len(text),
        )

    phase = str(state.get("phase", "") or "")
    stage_index = -1
    for index, key in enumerate(STAGE_KEYS):
        if stages[key].status == "running":
            stage_index = index
    if phase in ("succeeded", "failed", "aborted") and stage_index < 0:
        stage_index = 3
    elif phase and stage_index < 0:
        stage_index = 0

    if not updated:
        try:
            updated = state_path.stat().st_mtime
        except OSError:
            updated = 0.0

    info = RunInfo(
        run_id=run.name,
        path=run,
        requirement=str(state.get("requirement", "") or ""),
        phase=phase,
        result_status=str(state.get("result_status", "") or ""),
        stage_index=stage_index,
        updated=updated,
        total_seconds=float(state.get("total_seconds", 0) or 0),
        repair_round=int(state.get("repair_round", 0) or 0),
        last_error=str(state.get("last_error", "") or "")[:800],
        breaker=state.get("breaker") if isinstance(state.get("breaker"), dict) else {},
        stages=stages,
        checkpoints=_checkpoints(run),
        brief=_read_text(run / ARTIFACTS["strategist"]),
        plan=_read_text(run / ARTIFACTS["commander"]),
        exec_text=_read_text(run / ARTIFACTS["worker"]),
        answer=_read_text(run / "03-answer.md"),
        log_path=log_path if log_path.is_file() else None,
        log_size=log_size,
        state_mtime_ns=state_mtime_ns,
        engines=engines,
    )
    if len(_RUN_CACHE) > 128:
        _RUN_CACHE.clear()
    _RUN_CACHE[cache_key] = (sig, info)
    return info


def runs_root(cwd: Path) -> Path:
    return Path(cwd) / RUN_ROOT / "runs"


def list_runs(cwd: Path, limit: int = 60) -> list[RunInfo]:
    root = runs_root(cwd)
    if not root.is_dir():
        return []
    candidates: list[Path] = []
    try:
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink() and (child / "state.json").is_file():
                candidates.append(child)
    except OSError:
        return []
    candidates.sort(key=lambda p: p.name, reverse=True)
    return [load_run(path) for path in candidates[:limit]]


def latest_run(cwd: Path) -> RunInfo | None:
    items = list_runs(cwd, limit=1)
    return items[0] if items else None


def find_run(cwd: Path, run_id: str) -> RunInfo | None:
    path = runs_root(cwd) / run_id
    if path.is_dir() and (path / "state.json").is_file():
        return load_run(path)
    return None


def read_stage_log(info: RunInfo, key: str, limit: int = 400_000) -> str:
    """从 run.log 切出某一棒的正文，实时与回放共用这一份。

    跳过阶段标记与 CMD 行（CMD 里带着整段提示词，不适合回显）。
    """
    path = info.path / "run.log"
    if not path.is_file():
        return ""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max(1024, limit)))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    if size > limit:
        text = text.split("\n", 1)[-1]  # 丢掉截断的首行
    try:
        index = ("strategist", "commander", "worker").index(key) + 1
    except ValueError:
        return ""
    marker = f"===== stage {index} "
    rows: list[str] = []
    active = False
    for line in text.splitlines():
        if line.startswith("===== stage "):
            if active and rows:
                break
            active = line.startswith(marker)
            continue
        if not active:
            continue
        if line.startswith("CMD: "):
            continue
        rows.append(line.rstrip("\r"))
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    return "\n".join(rows)


def run_signature(info: RunInfo) -> tuple:
    """轮询用的轻量指纹：文件大小 + mtime + 检查点数量。"""
    return (info.log_size, info.state_mtime_ns, len(info.checkpoints), info.phase)


def workspace_root(cwd: Path) -> Path:
    base = Path(cwd).resolve()
    return next((parent for parent in (base, *base.parents)
                 if (parent / ".git").exists()), base)


def workspace_busy(cwd: Path) -> bool:
    """用同一个咨询锁做非破坏探针：能拿到说明没人跑，拿不到说明有任务。"""
    lock_path = workspace_root(cwd) / RUN_ROOT / "run.lock"
    if not lock_path.is_file():
        return False
    try:
        handle = lock_path.open("a+b")
    except OSError:
        return True
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            return False
        import fcntl
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        handle.close()


def load_manifest(checkpoint: Checkpoint):
    from checkpoints import CheckpointManifest

    return CheckpointManifest.load(checkpoint.path / "manifest.json")


def preview(cwd: Path, manifest):
    from checkpoints import preview_checkpoint

    return preview_checkpoint(Path(cwd).resolve(), manifest)


def checkpoint_diff(cwd: Path, checkpoint: Checkpoint, limit: int = 240_000) -> str:
    """真实 unified diff：git 清单用 tree 对比，文件清单用备份对比当前。"""
    try:
        manifest = load_manifest(checkpoint)
    except Exception as exc:  # noqa: BLE001 - 展示层不因单个清单坏掉而崩
        return f"（无法读取检查点清单：{exc}）"
    if manifest.kind == "git" and manifest.tree:
        import subprocess

        try:
            result = subprocess.run(
                ["git", "-C", str(Path(cwd).resolve()), "--no-pager", "diff",
                 "--no-color", "--no-ext-diff", manifest.tree],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, stdin=subprocess.DEVNULL, creationflags=creation_flags(new_group=False))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"（git diff 失败：{exc}）"
        text = (result.stdout or "").strip()
        return (text or "（工作区与检查点一致）")[:limit]
    if manifest.kind == "files":
        import difflib

        chunks: list[str] = []
        for entry in manifest.entries:
            backup = checkpoint.path / entry.backup if entry.backup else None
            current = Path(cwd).resolve() / entry.path
            try:
                before = backup.read_text(encoding="utf-8", errors="replace").splitlines(True) \
                    if backup and backup.is_file() else []
                after = current.read_text(encoding="utf-8", errors="replace").splitlines(True) \
                    if current.is_file() else []
            except OSError:
                continue
            if before == after:
                continue
            chunks.extend(difflib.unified_diff(before, after,
                                               fromfile=f"检查点/{entry.path}",
                                               tofile=f"当前/{entry.path}"))
            if sum(len(c) for c in chunks) > limit:
                break
        return ("".join(chunks).strip() or "（工作区与检查点一致）")[:limit]
    return "（该检查点没有可展示的 diff）"


def rollback(cwd: Path, checkpoint: Checkpoint) -> int:
    """恢复到检查点。调用方必须持有 nxs.workspace_lock。"""
    from checkpoints import preview_checkpoint, restore_checkpoint

    manifest = load_manifest(checkpoint)
    current, changes = preview_checkpoint(Path(cwd).resolve(), manifest)
    restore_checkpoint(Path(cwd).resolve(), manifest, current)
    return len(changes)


def export_markdown(info: RunInfo) -> str:
    lines = [
        f"# nxs 运行复盘 · {info.run_id}",
        "",
        f"- 需求：{info.title}",
        f"- 阶段：{info.phase or '—'}",
        f"- 结果：{info.result_status or '—'}",
        f"- 总耗时：{info.total_seconds:.1f}s",
        f"- 返工轮次：{info.repair_round}",
        "",
        "## 三棒决策链",
        "",
    ]
    for key in STAGE_KEYS:
        stage = info.stages[key]
        lines.append(f"### {key} · {stage.status} · {stage.elapsed:.1f}s · {stage.chars} 字")
        if stage.error:
            lines.append(f"\n> 错误：{stage.error}")
        body = {"strategist": info.brief, "commander": info.plan, "worker": info.exec_text}[key]
        if body:
            lines.extend(["", "```text", body[:20000], "```"])
        lines.append("")
    if info.checkpoints:
        lines.extend(["## 检查点", "", "| # | 类型 | 文件 | Diff 行 |", "| --- | --- | --- | --- |"])
        for cp in info.checkpoints:
            lines.append(f"| {cp.index} | {cp.kind} | {cp.files} | {cp.diff_lines} |")
        lines.append("")
    if info.last_error:
        lines.extend(["## 异常归因", "", "```text", info.last_error, "```", ""])
    if info.breaker.get("status") == "tripped":
        lines.extend(["## 熔断", "",
                      f"- 原因：{info.breaker.get('reason', '')}",
                      f"- 检查点：{info.breaker.get('checkpoint', '')}", ""])
    return "\n".join(lines)
