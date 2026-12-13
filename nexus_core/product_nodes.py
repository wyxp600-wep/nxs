"""Discover local execution capacity and supervise time-limited Windows trials."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import time

from nexus_core.process_job import JobObject, creation_flags


class _Input(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]


class _Memory(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("total", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("other", ctypes.c_uint64 * 5),
    ]


def input_tick():
    entry = _Input()
    entry.size = ctypes.sizeof(entry)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(entry)):
        raise OSError("读取前台活动失败")
    return entry.tick


def capacity():
    if os.name != "nt":
        return {}
    kernel = ctypes.windll.kernel32
    mem = _Memory()
    mem.size = ctypes.sizeof(mem)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(mem)):
        raise OSError("无法确认可用内存")

    def ticks():
        values = [ctypes.c_uint64() for _ in range(3)]
        if not kernel.GetSystemTimes(*(ctypes.byref(x) for x in values)):
            raise OSError("无法确认处理器负载")
        return tuple(x.value for x in values)

    before = ticks()
    time.sleep(0.22)
    idle, system, user = (x - y for x, y in zip(ticks(), before))
    return {
        "memory_mb": mem.available // 1048576,
        "pressure": mem.load,
        "cpu": round(100 - 100 * idle / max(1, system + user)),
        "idle_ms": (kernel.GetTickCount() - input_tick()) & 0xFFFFFFFF,
    }


def pause_reason(root, limits, heavy=False):
    if shutil.disk_usage(root).free < limits.min_free_mb * 1024**2:
        return "磁盘余量低于保护线"
    state = capacity()
    if state:
        if state["pressure"] >= 92 or state["memory_mb"] < 768:
            return "系统内存紧张"
        if state["cpu"] > 95:
            return "处理器繁忙"
        if heavy and state["idle_ms"] < 30000:
            return "主机有操作，等待空闲满 30 秒"
    return ""


def desktop_available():
    if os.name != "nt":
        return False
    user = ctypes.windll.user32
    user.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user.OpenInputDesktop.restype = wintypes.HANDLE
    user.GetThreadDesktop.argtypes = [wintypes.DWORD]
    user.GetThreadDesktop.restype = wintypes.HANDLE
    user.CloseDesktop.argtypes = [wintypes.HANDLE]
    user.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    desktop = user.OpenInputDesktop(0, False, 1)
    if not desktop:
        return False

    def name(handle):
        value = ctypes.create_unicode_buffer(256)
        size = wintypes.DWORD()
        if handle and user.GetUserObjectInformationW(handle, 2, value, ctypes.sizeof(value), ctypes.byref(size)):
            return value.value.casefold()
        return ""

    try:
        own = user.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        return name(desktop) == name(own) == "default"
    finally:
        user.CloseDesktop(desktop)


ADAPTERS = {
    "Web": ("独立 ZIP", "隔离浏览器", "DOM 与视觉批注", "帧间隔、堆、输入与 WebGL", "操作计划与盲评"),
    "Windows": ("Electron 与安装器", "Windows Sandbox", "同源开发页", "冷启动和恢复", "安装、重启、卸载"),
    "后台工具": ("Python x64", "容器与 Windows Sandbox", "源码", "用时与退出码", "输入输出断言"),
    "原生桌面": (None, None, "选定窗口录像", None, "人工证据"),
    "Unity": (None, None, None, None, None),
    "Blender": (None, None, None, None, None),
}


def desktop_capabilities():
    result = ["Electron · 可用官方 x64 ZIP 构建，打包前须验证运行时哈希",
              "原生 Qt · 允许选定窗口画面批注，未提供源码组件映射"]
    if os.name != "nt":
        return result + ["Tauri · 需要 Windows 构建节点"]
    import winreg
    found = set()
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\EdgeUpdate\Clients", 0,
                                    winreg.KEY_READ | view) as clients:
                    for i in range(winreg.QueryInfoKey(clients)[0]):
                        with winreg.OpenKey(clients, winreg.EnumKey(clients, i)) as child:
                            if "webview2" in str(winreg.QueryValueEx(child, "name")[0]).lower():
                                found.add(str(winreg.QueryValueEx(child, "pv")[0]))
            except OSError:
                continue
    components = {name: bool(shutil.which(name)) for name in ("rustc", "cargo", "cargo-tauri", "link.exe")}
    components["WebView2"] = bool(found)
    missing = [name for name, present in components.items() if not present]
    result.append("Tauri · " + ("当前环境未发现 " + "、".join(missing) if missing else "本机构建入口齐全") +
                  " · 仅预检，尚未编译或运行")
    if found:
        result.append("WebView2 · " + "、".join(sorted(found)))
    return result


def describe(root):
    state = capacity()
    result = [f"可用磁盘 {shutil.disk_usage(root).free / 1024**3:.1f} GiB"]
    if state:
        result.append(
            f"CPU {state['cpu']}% · 可用内存 {state['memory_mb']} MiB · "
            f"前台空闲 {state['idle_ms'] // 1000} 秒"
        )
    result.append("独立浏览器 · " + ("Playwright 已安装" if find_spec("playwright") else "待安装"))
    for name in ("docker", "wsl", "WindowsSandbox", "wsb"):
        result.append(f"{name} · " + ("发现入口，能力待实测" if shutil.which(name) else "本机未发现入口"))
    if os.name == "nt":
        tool = Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
        if tool.is_file():
            output = subprocess.run(
                [str(tool), "--query-gpu=name,memory.free,driver_version", "--format=csv,noheader"],
                capture_output=True,
                timeout=5,
                creationflags=creation_flags(new_group=False),
            )
            if output.returncode == 0:
                result.append("显卡、可用显存与驱动 · " + output.stdout.decode("utf-8", "replace")[:600])
    result.extend(desktop_capabilities())
    result.append("适配器能力 · 构建 / 隔离 / 编辑 / 测量 / 验收")
    for name, capabilities in ADAPTERS.items():
        result.append(name + " · " + (" / ".join(t or "未接入" for t in capabilities)
                                     if any(capabilities) else "预留接口"))
    result.append("真机授权 · 仅限本地 NxsTest 标准账户，每次单独开启")
    return "\n".join(result)


class DesktopTrial:
    """Owner must poll from its event loop and close on every exit."""

    def __init__(self, directory, minutes):
        if os.name != "nt" or not 1 <= minutes <= 120:
            raise ValueError("仅支持 1 至 120 分钟的 Windows 真机体验")
        import getpass

        system = Path(os.environ["SystemRoot"]) / "System32"
        groups = subprocess.run(
            [str(system / "whoami.exe"), "/groups"],
            capture_output=True,
            timeout=5,
            creationflags=creation_flags(new_group=False),
        )
        identity = subprocess.run(
            [str(system / "whoami.exe")],
            capture_output=True,
            timeout=5,
            creationflags=creation_flags(new_group=False),
        )
        if (
            getpass.getuser().casefold() != "nxstest"
            or identity.returncode
            or groups.returncode
            or identity.stdout.strip().lower()
            != (os.environ["COMPUTERNAME"] + "\\nxstest").lower().encode()
            or b"S-1-5-32-544" in groups.stdout
            or ctypes.windll.shell32.IsUserAnAdmin()
        ):
            raise ValueError("当前账户不满足独立低权限条件，任务保留在待真机列表")
        home = Path(os.environ["USERPROFILE"]).resolve()
        base = home / "NxsTrials"
        directory = Path(directory).absolute()
        exe = directory / "App.exe"
        if (
            directory.parent != base
            or exe.resolve() != exe
            or not exe.is_file()
            or (directory / "AppData").exists()
            or not (directory / "manifest.json").is_file()
        ):
            raise ValueError("只允许 NxsTest 用户目录 NxsTrials 下新解压的独立 Electron 应用")
        if not desktop_available():
            raise ValueError("未检测到已解锁的交互桌面，暂停真机体验")
        self.job = JobObject(memory_mb=3072, processes=24)
        self.process = None
        if not self.job.valid:
            raise OSError("无法建立独立进程组，未启动")
        self.end = time.monotonic() + minutes * 60
        self.tick = input_tick()
        self.directory = directory
        self.free = shutil.disk_usage(base).free
        try:
            safe = {
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE"}
            }
            self.process = subprocess.Popen(
                [str(exe)],
                cwd=directory,
                env=safe,
                creationflags=4,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if not self.job.assign(self.process):
                raise OSError("无法控制应用进程树")
            resume = ctypes.windll.ntdll.NtResumeProcess
            resume.argtypes = [wintypes.HANDLE]
            if resume(int(self.process._handle)) != 0:
                raise OSError("无法启动受控进程")
        except BaseException:
            self.close()
            raise

    def poll(self):
        if self.process.poll() is not None:
            return "应用已退出"
        if not desktop_available():
            return "桌面已锁定或切换，本次托管已撤销"
        if input_tick() != self.tick or ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
            return "检测到输入，已撤回托管"
        if time.monotonic() >= self.end:
            return "授权到期"
        if self.free - shutil.disk_usage(self.directory).free > 512 * 1024**2:
            return "超过磁盘使用上限"
        return ""

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
        self.job.close()
