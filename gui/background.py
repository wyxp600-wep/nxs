# -*- coding: utf-8 -*-
"""多项目后台并发：每项目一个独立 nxs --background 子进程，最多 2 个。

不共享 GUI 的输入/输出队列；结果落在各项目 .nexus/runs，高危需求在启动前拒绝。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from nexus_core import guard_engine
from nexus_core.process_job import creation_flags

NXS = Path(__file__).resolve().parent.parent / "nxs.py"


@dataclass
class BackgroundJob:
    project_root: Path
    prompt: str
    process: subprocess.Popen
    log_path: Path
    started_at: float
    finished: bool = False
    returncode: int | None = None
    run_id: str = ""
    offset: int = 0
    last_state: dict = field(default_factory=dict)


class BackgroundManager:
    def __init__(self, max_parallel: int = 2,
                 command_factory: Callable[[Path, str], list[str]] | None = None,
                 on_change: Callable[[], None] | None = None,
                 on_stream: Callable[[Path, list[str], dict], None] | None = None):
        self.max_parallel = max(1, int(max_parallel))
        self.command_factory = command_factory or self._command
        self.on_change = on_change
        self.on_stream = on_stream
        self.jobs: dict[str, BackgroundJob] = {}

    @staticmethod
    def _command(root: Path, prompt: str) -> list[str]:
        entry = NXS
        if os.environ.get("NXS_PORTABLE") == "1":
            from nxs_portable import ROOT
            entry = ROOT / "nxs_portable.py"
        return [sys.executable, str(entry), "--background",
                "--cwd", str(root), prompt]

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                pass

    def _tail(self, job: BackgroundJob) -> None:
        runs = job.project_root / ".nexus" / "runs"
        if not runs.is_dir():
            return
        if not job.run_id:
            candidates: list[Path] = []
            for path in runs.glob("2*"):
                try:
                    if path.stat().st_mtime + 5 >= job.started_at:
                        candidates.append(path)
                except OSError:
                    continue
            if not candidates:
                return
            candidates.sort(key=lambda path: path.name)
            job.run_id = candidates[-1].name
        run = runs / job.run_id
        lines: list[str] = []
        try:
            log = run / "run.log"
            size = log.stat().st_size if log.is_file() else 0
            if job.offset > size:
                job.offset = 0
            if log.is_file():
                with log.open("rb") as handle:
                    handle.seek(job.offset)
                    data = handle.read(16_000)
                job.offset += len(data)
                lines = data.decode("utf-8", "replace").splitlines()
        except OSError:
            pass
        state: dict = {}
        try:
            state = json.loads((run / "state.json").read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                state = {}
        except (OSError, json.JSONDecodeError):
            state = {}
        if (lines or state != job.last_state) and self.on_stream is not None:
            job.last_state = state
            try:
                self.on_stream(job.project_root, lines, state)
            except Exception:
                pass

    def poll(self) -> None:
        changed = False
        for job in list(self.jobs.values()):
            self._tail(job)
            if not job.finished and job.process.poll() is not None:
                job.finished = True
                job.returncode = job.process.returncode
                self._tail(job)
                changed = True
        if changed:
            self._notify()

    def active(self) -> list[BackgroundJob]:
        self.poll()
        return [job for job in self.jobs.values() if not job.finished]

    def start(self, project_root: str | Path, prompt: str) -> tuple[bool, str]:
        root = Path(project_root).resolve()
        text = (prompt or "").strip()
        if not text:
            return False, "需求为空"
        decision = guard_engine.evaluate_text(root, text)
        if decision.requires_signature:
            return False, f"高危需求需前台签署：{decision.reason}"
        self.poll()
        if any(job.project_root == root and not job.finished
               for job in self.jobs.values()):
            return False, "该项目已有后台任务"
        if len(self.active()) >= self.max_parallel:
            return False, f"后台并发已满（{self.max_parallel}）"
        log_dir = root / ".nexus"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"background-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log"
        handle = log_path.open("w", encoding="utf-8")
        try:
            process = subprocess.Popen(
                self.command_factory(root, text), cwd=str(root),
                stdin=subprocess.DEVNULL, stdout=handle,
                stderr=subprocess.STDOUT, text=True,
                creationflags=creation_flags(new_group=False, hide_window=True))
        except OSError as exc:
            handle.close()
            return False, f"启动失败：{exc}"
        finally:
            try:
                handle.close()
            except OSError:
                pass
        self.jobs[str(root)] = BackgroundJob(root, text, process, log_path,
                                             time.time())
        self._notify()
        return True, str(log_path)

    def stop(self, project_root: str | Path) -> None:
        root = str(Path(project_root).resolve())
        job = self.jobs.get(root)
        if job is None or job.finished:
            return
        try:
            job.process.terminate()
            job.process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                job.process.kill()
            except OSError:
                pass
        job.finished = True
        job.returncode = job.process.poll()
        self._notify()

    def stop_all(self) -> None:
        for job in list(self.jobs.values()):
            if not job.finished:
                self.stop(job.project_root)
