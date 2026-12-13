# -*- coding: utf-8 -*-
""".nexus/run.lock 的唯一权威锁 + 元数据 + 僵尸锁回收。

锁本身仍是跨进程文件咨询锁；元数据写进同一文件，
供 TUI 读取 run_id、GUI 展示占用者、崩溃后判断 PID 是否存活。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from nexus_core.paths import canonical_root, now_iso


class LockHeld(RuntimeError):
    def __init__(self, metadata: dict[str, Any] | None = None):
        self.metadata = metadata or {}
        super().__init__("工作区已有任务在运行")


def lock_path(project_root: str | Path) -> Path:
    return Path(project_root) / ".nexus" / "run.lock"


def metadata_path(project_root: str | Path) -> Path:
    """Windows 的 run.lock 被强制锁住后不可读，元数据放旁边的 JSON。"""
    return Path(project_root) / ".nexus" / "run.lock.json"


def read_metadata(project_root: str | Path) -> dict[str, Any]:
    path = metadata_path(project_root)
    try:
        if not path.is_file():
            return {}
        value = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_metadata(metadata: dict[str, Any], project_root: str | Path) -> None:
    path = metadata_path(project_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(metadata, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def _clear_metadata(project_root: str | Path) -> None:
    try:
        metadata_path(project_root).unlink(missing_ok=True)
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class WorkspaceLock:
    """上下文管理器；拿不到锁时抛出 LockHeld（带当前持有者元数据）。"""

    def __init__(self, project_root: str | Path, *, run_id: str = "",
                 project_id: str = ""):
        self.project_root = Path(project_root).resolve()
        self.run_id = run_id
        self.project_id = project_id
        self.path = lock_path(self.project_root)
        self.handle = None
        self.metadata: dict[str, Any] = {}

    def acquire(self) -> "WorkspaceLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            current = read_metadata(self.project_root)
            handle.close()
            raise LockHeld(current) from exc
        self.handle = handle
        self.metadata = {
            "pid": os.getpid(),
            "run_id": self.run_id,
            "project_id": self.project_id,
            "project_root": canonical_root(self.project_root),
            "started_at": now_iso(),
            "heartbeat_at": now_iso(),
        }
        _write_metadata(self.metadata, self.project_root)
        return self

    def update(self, *, run_id: str | None = None, project_id: str | None = None) -> None:
        if self.handle is None:
            return
        if run_id is not None:
            self.run_id = run_id
            self.metadata["run_id"] = run_id
        if project_id is not None:
            self.project_id = project_id
            self.metadata["project_id"] = project_id
        self.metadata["heartbeat_at"] = now_iso()
        _write_metadata(self.metadata, self.project_root)

    def heartbeat(self) -> None:
        self.update()

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                try:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None
            _clear_metadata(self.project_root)

    def __enter__(self) -> "WorkspaceLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def probe(project_root: str | Path) -> dict[str, Any]:
    """不持锁，只读当前元数据；用于 UI 展示。"""
    return read_metadata(project_root)


def is_held(project_root: str | Path) -> bool:
    path = lock_path(project_root)
    if not path.is_file():
        return False
    try:
        handle = path.open("a+b")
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
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        import fcntl
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def sweep_stale(ledger, project_root: str | Path) -> list[dict[str, Any]]:
    """回收 PID 已死且锁文件可被重新拿到的僵尸记录。"""
    root = Path(project_root).resolve()
    reclaimed: list[dict[str, Any]] = []
    records = [row for row in ledger.workspace_locks()
               if row.get("lock_path") == str(lock_path(root))
               or row.get("project_id") == ""]
    for row in records:
        pid = int(row.get("pid") or 0)
        if pid_alive(pid):
            continue
        if is_held(root):
            continue
        ledger.release_workspace_lock(str(row.get("project_id") or ""))
        reclaimed.append(row)
    return reclaimed


def wait_released(project_root: str | Path, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_held(project_root):
            return True
        time.sleep(0.1)
    return not is_held(project_root)
