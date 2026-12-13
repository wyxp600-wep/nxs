# -*- coding: utf-8 -*-
"""Windows Job Object：整组清理外部 CLI，防止退出后留下孤儿进程。

非 Windows 为 no-op；调用方仍应保留 kill_tree 兜底。
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import threading
from pathlib import Path

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
STILL_ACTIVE = 259


class _LARGE_INTEGER(ctypes.Structure):
    _fields_ = [("QuadPart", ctypes.c_longlong)]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", _LARGE_INTEGER),
        ("PerJobUserTimeLimit", _LARGE_INTEGER),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JobObject:
    def __init__(self, *, memory_mb=0, processes=0):
        self._handle = None
        if os.name != "nt":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_mb:
            info.BasicLimitInformation.LimitFlags |= 0x200
            info.JobMemoryLimit = memory_mb * 1024**2
        if processes:
            info.BasicLimitInformation.LimitFlags |= 0x8
            info.BasicLimitInformation.ActiveProcessLimit = processes
        ok = kernel32.SetInformationJobObject(
            handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(handle)
            return
        self._handle = handle

    @property
    def valid(self) -> bool:
        return self._handle is not None

    def assign(self, proc: subprocess.Popen) -> bool:
        if not self.valid:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE,
                                      False, int(proc.pid))
        if not handle:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(self._handle, handle))
        finally:
            kernel32.CloseHandle(handle)

    def terminate(self) -> bool:
        if not self.valid:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        return bool(kernel32.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        if self._handle is not None:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(self._handle)
            self._handle = None


class JobRegistry:
    def __init__(self):
        self._jobs: dict[str, JobObject] = {}
        self._procs: dict[str, list[subprocess.Popen]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def key(cwd: str | Path) -> str:
        return os.path.normcase(os.path.abspath(str(cwd)))

    def job_for(self, cwd: str | Path) -> JobObject:
        key = self.key(cwd)
        with self._lock:
            job = self._jobs.get(key)
            if job is None:
                job = JobObject()
                self._jobs[key] = job
            return job

    def assign(self, proc: subprocess.Popen, cwd: str | Path) -> bool:
        key = self.key(cwd)
        with self._lock:
            alive = [p for p in self._procs.get(key, []) if p.poll() is None]
            alive.append(proc)
            self._procs[key] = alive
        return self.job_for(cwd).assign(proc)

    def send_break(self, cwd: str | Path) -> int:
        key = self.key(cwd)
        with self._lock:
            procs = list(self._procs.get(key, []))
        sent = 0
        for proc in procs:
            if proc.poll() is None and send_break(proc):
                sent += 1
        return sent

    def send_break_all(self) -> int:
        with self._lock:
            keys = list(self._procs)
        return sum(self.send_break(key) for key in keys)

    def terminate(self, cwd: str | Path) -> bool:
        key = self.key(cwd)
        with self._lock:
            job = self._jobs.pop(key, None)
            self._procs.pop(key, None)
        if job is None:
            return False
        try:
            return job.terminate()
        finally:
            job.close()

    def terminate_all(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
            self._jobs.clear()
            self._procs.clear()
        for job in jobs:
            try:
                job.terminate()
            finally:
                job.close()

    def close_all(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
            self._jobs.clear()
            self._procs.clear()
        for job in jobs:
            job.close()


JOBS = JobRegistry()


def creation_flags(*, new_group: bool = True, hide_window: bool = False) -> int:
    if os.name != "nt":
        return 0
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if new_group else 0
    if hide_window or os.environ.get("NXS_GUI") == "1" or os.environ.get("NXS_BACKGROUND") == "1":
        flags |= subprocess.CREATE_NO_WINDOW
    return flags


def send_break(proc: subprocess.Popen) -> bool:
    if os.name != "nt":
        return False
    try:
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        return True
    except (OSError, ValueError, AttributeError):
        return False
