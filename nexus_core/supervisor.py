# -*- coding: utf-8 -*-
"""每项目独立执行引擎 + 全局并行上限。

项目内串行：同一项目同时只允许一个引擎；
跨项目限流：默认最多 2 个引擎同时跑，其余排队。
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nexus_core import process_job


class EngineBusy(RuntimeError):
    pass


@dataclass
class Engine:
    project_root: str
    name: str
    project_id: str
    cancel: threading.Event
    thread: threading.Thread
    started_at: float
    run_id: str = ""
    state: str = "running"
    extra: dict[str, Any] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        return {
            "project_root": self.project_root,
            "name": self.name,
            "project_id": self.project_id,
            "run_id": self.run_id,
            "state": self.state,
            "started_at": self.started_at,
            **self.extra,
        }


@dataclass
class _Pending:
    project_root: str
    name: str
    project_id: str
    fn: Callable[[threading.Event], Any]
    engine: Engine


class EngineSupervisor:
    def __init__(self, max_parallel: int = 2):
        self.max_parallel = max(1, int(max_parallel))
        self._sem = threading.Semaphore(self.max_parallel)
        self._queue: queue.Queue = queue.Queue()
        self._active: dict[str, Engine] = {}
        self._queued: dict[str, _Pending] = {}
        self._lock = threading.RLock()
        self._paused = threading.Event()
        self._dispatcher = threading.Thread(target=self._dispatch,
                                            name="nexus-engines", daemon=True)
        self._dispatcher.start()

    # ---------------- 提交 / 取消 ----------------
    def submit(self, project_root: str | Path, fn: Callable[[threading.Event], Any],
               *, name: str = "", project_id: str = "", run_id: str = "") -> Engine:
        key = self._key(project_root)
        engine = Engine(project_root=key, name=name or Path(key).name,
                        project_id=project_id, cancel=threading.Event(),
                        thread=threading.Thread(), started_at=time.time(),
                        run_id=run_id, state="queued")
        with self._lock:
            if key in self._active or key in self._queued:
                raise EngineBusy(f"项目已在执行: {project_root}")
            pending = _Pending(key, engine.name, project_id, fn, engine)
            self._queued[key] = pending
            self._queue.put(pending)
        return engine

    def _dispatch(self) -> None:
        while True:
            pending = self._queue.get()
            if pending is None:
                return
            with self._lock:
                self._queued.pop(pending.project_root, None)
            if pending.engine.cancel.is_set():
                pending.engine.state = "cancelled"
                continue
            while self._paused.is_set():
                time.sleep(0.1)
            self._sem.acquire()
            engine = pending.engine
            engine.state = "running"
            engine.started_at = time.time()
            engine.thread = threading.Thread(
                target=self._run, args=(engine, pending.fn), daemon=True,
                name=f"engine-{pending.name}")
            with self._lock:
                self._active[pending.project_root] = engine
            engine.thread.start()

    def _run(self, engine: Engine, fn: Callable[[threading.Event], Any]) -> None:
        try:
            fn(engine.cancel)
        except BaseException as exc:  # noqa: BLE001
            engine.state = "failed"
            engine.extra["error"] = str(exc)[:400]
        else:
            engine.state = "cancelled" if engine.cancel.is_set() else "done"
        finally:
            process_job.JOBS.terminate(engine.project_root)
            engine.state = engine.state if engine.state != "running" else "done"
            with self._lock:
                self._active.pop(engine.project_root, None)
            self._sem.release()

    def cancel(self, project_root: str | Path) -> bool:
        key = self._key(project_root)
        with self._lock:
            engine = self._active.get(key)
            pending = self._queued.pop(key, None)
        if pending is not None:
            pending.engine.cancel.set()
            pending.engine.state = "cancelled"
            return True
        if engine is None:
            return False
        engine.cancel.set()
        process_job.JOBS.terminate(engine.project_root)
        return True

    def cancel_all(self, timeout: float = 5.0) -> list[dict[str, Any]]:
        with self._lock:
            active = list(self._active.values())
        # 先礼后兵：CTRL_BREAK 让 CLI 自己收尾，超时才整组强杀。
        for engine in active:
            engine.cancel.set()
            process_job.JOBS.send_break(engine.project_root)
        deadline = time.monotonic() + timeout
        for engine in active:
            remaining = max(0.0, deadline - time.monotonic())
            engine.thread.join(timeout=remaining)
        still_alive = [engine for engine in active if engine.thread.is_alive()]
        if still_alive:
            process_job.JOBS.terminate_all()
            for engine in still_alive:
                engine.thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return [engine.snapshot() for engine in active]

    # ---------------- 状态 ----------------
    def active(self) -> list[dict[str, Any]]:
        with self._lock:
            return [engine.snapshot() for engine in self._active.values()]

    def running(self) -> bool:
        with self._lock:
            return bool(self._active)

    def queued(self) -> list[str]:
        with self._lock:
            return list(self._queued)

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def paused(self) -> bool:
        return self._paused.is_set()

    def shutdown(self) -> None:
        self.cancel_all()
        self._queue.put(None)

    @staticmethod
    def _key(project_root: str | Path) -> str:
        return str(Path(project_root).resolve())
