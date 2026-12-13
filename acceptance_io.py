"""Prepare approved PowerShell scripts without following workspace links."""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path, PureWindowsPath

from checkpoints import atomic_write_bytes


class AcceptanceFileError(RuntimeError):
    """The approval artifact could not be prepared or verified."""


def resolve_powershell(workspace: Path) -> Path | None:
    """Search absolute PATH directories outside the project for a native launcher."""
    workspace = workspace.resolve(strict=True)
    names = ("pwsh.exe", "powershell.exe") if os.name == "nt" else ("pwsh", "powershell")
    for name in names:
        for entry in os.get_exec_path():
            directory = Path(entry.strip('"'))
            if not directory.is_absolute():
                continue
            try:
                directory = directory.resolve(strict=True)
                if directory.is_relative_to(workspace):
                    continue
                executable = (directory / name).resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if executable.is_relative_to(workspace) or not executable.is_file():
                continue
            if os.name == "nt" and executable.suffix.lower() != ".exe":
                continue
            if os.access(executable, os.X_OK):
                return executable
    return None


def _require_kind(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    reparse = getattr(info, "st_file_attributes", 0) & reparse_flag
    expected_kind = stat.S_ISDIR if directory else stat.S_ISREG
    if reparse or not expected_kind(info.st_mode):
        raise AcceptanceFileError("验收路径必须是普通目录或文件，不能经过链接或重解析点")


@contextmanager
def _windows_guard(path: Path, *, directory: bool) -> Iterator[None]:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                            wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    generic_read = 0x80000000
    list_directory = 0x00000001
    share_read = 0x00000001
    share_write = 0x00000002
    open_existing = 3
    open_reparse_point = 0x00200000
    backup_semantics = 0x02000000
    # Directories allow ordinary writes but prohibit rename/delete while serving
    # as path components. The script handle allows only additional readers.
    access = list_directory if directory else generic_read
    sharing = (share_read | share_write) if directory else share_read
    flags = open_reparse_point | (backup_semantics if directory else 0)
    # The wide string stays alive during the call and both optional pointers
    # are null. ctypes carries only an opaque, non-inheritable Win32 handle.
    # This context owns that handle and closes it once on every successful open.
    handle = create_file(str(path), access, sharing, None, open_existing, flags, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        close_handle(handle)


@contextmanager
def prepare_acceptance_script(
    workspace: Path, run_dir: Path | None, payload: bytes,
) -> Iterator[Path]:
    """Atomically prepare and verify the exact script bytes before launch."""
    workspace = workspace.resolve(strict=True)
    destination = (run_dir or (workspace / ".nexus" / "runs")).absolute()
    try:
        relative = destination.relative_to(workspace)
    except ValueError as exc:
        raise AcceptanceFileError("验收目录超出当前工作区") from exc
    if (not relative.parts or ".." in relative.parts or "\x00" in str(relative)
            or (os.name == "nt" and any(
                part.endswith((".", " ")) or ":" in part or PureWindowsPath(part).is_reserved()
                for part in relative.parts
            ))):
        raise AcceptanceFileError("验收目录必须是工作区内的普通子目录")

    with ExitStack() as guards:
        current = workspace
        if os.name == "nt":
            guards.enter_context(_windows_guard(current, directory=True))
        for part in relative.parts:
            current /= part
            try:
                current.mkdir()
            except FileExistsError:
                pass
            _require_kind(current, directory=True)
            if os.name == "nt":
                guards.enter_context(_windows_guard(current, directory=True))
                _require_kind(current, directory=True)

        path = current / "acceptance.ps1"
        try:
            _require_kind(path, directory=False)
        except FileNotFoundError:
            pass
        atomic_write_bytes(path, payload)
        if os.name == "nt":
            guards.enter_context(_windows_guard(path, directory=False))
        _require_kind(path, directory=False)
        with path.open("rb") as script:
            written = script.read(len(payload) + 1)
        expected = hashlib.sha256(payload).digest()
        actual = hashlib.sha256(written).digest()
        if not hmac.compare_digest(actual, expected):
            raise AcceptanceFileError("验收文件内容与批准的脚本不一致")
        yield path
