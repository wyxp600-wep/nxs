"""Build the portable x64 Windows bundle and its application-only update archive."""
from __future__ import annotations

import argparse
from hashlib import sha256
from importlib.metadata import distributions
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from nxs_portable import REQUIRED_FILES, RUNTIME_ABI, payload_name, release_id


PROJECT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT / "scripts"
PYTHON_HASH = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
ROOT_MODULES = ("acceptance_io", "checkpoints", "codex_session", "events", "gemini_bridge",
                "gemini_web", "guard_bridge", "nexus_dispatch", "nxs_entry", "nxs", "repl",
                "run_state", "stream_json", "tui", "ui")


def app_payload(release: str) -> dict[str, bytes]:
    paths = [PROJECT / f"{name}.py" for name in ROOT_MODULES]
    paths.extend((PROJECT / "LICENSE", PROJECT / "THIRD_PARTY_NOTICES.md"))
    for directory, patterns in (
        ("gui", ("[a-z]*.py", "__init__.py")),
        ("gui/web", ("*.html", "*.css", "*.js")),
        ("gui/assets/fonts", ("*.ttf", "OFL-*.txt")),
        ("nexus_core", ("*.py",)),
        ("roles", ("*.md",)),
    ):
        for pattern in patterns:
            paths.extend((PROJECT / directory).glob(pattern))
    paths.extend((SCRIPTS / "nxs_readonly_hook.py", PROJECT / "nxs-gui.pyw"))
    payload = {payload_name(path.relative_to(PROJECT).as_posix()): path.read_bytes() for path in paths}
    payload["nxs_release.py"] = f"BUILD_ID = {release!r}\n".encode()
    if not REQUIRED_FILES.issubset(payload):
        raise ValueError("Application files required by the portable launcher are missing")
    return payload


def write_update(archive: ZipFile, prefix: str, payload: dict[str, bytes], manifest: bytes) -> None:
    archive.writestr(f"{prefix}manifest.json", manifest)
    for name, content in sorted(payload.items()):
        archive.writestr(f"{prefix}app/{name}", content)


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.lower())


def add_dependencies(archive: ZipFile, targets: Path) -> None:
    requirements = dict(line.split("==") for line in
                        (SCRIPTS / "windows-runtime-requirements.txt").read_text().splitlines()
                        if line.strip())
    installed = {normalized(d.metadata["Name"]): d for d in distributions(path=[str(targets)])}
    files: dict[str, str] = {}
    for name, version in requirements.items():
        dist = installed.get(normalized(name))
        if dist is None or dist.version != version:
            raise ValueError(f"Runtime dependency missing: {name}=={version}")
        for entry in dist.files or ():
            relative = PureWindowsPath(str(entry))
            if not relative.drive and not relative.root and not {"..", "node_modules", "__pycache__"}.intersection(relative.parts):
                name = relative.as_posix()
                files.setdefault(name.casefold(), name)
    for name in sorted(files.values()):
        path = targets / name
        if path.is_file():
            archive.write(path, f"runtime/Lib/site-packages/{name}")


def add_runtime(archive: ZipFile, python_zip: Path, targets: Path) -> None:
    if sha256(python_zip.read_bytes()).hexdigest() != PYTHON_HASH:
        raise ValueError("Python embeddable archive differs from the Python.org checksum")
    with ZipFile(python_zip) as python:
        for info in python.infolist():
            if not info.is_dir() and info.filename != "python313._pth":
                archive.writestr(f"runtime/{info.filename}", python.read(info))
    archive.writestr("runtime/python313._pth", "python313.zip\n.\nLib\\site-packages\n")
    add_dependencies(archive, targets)


def add_launcher(archive: ZipFile) -> None:
    compiler = (Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" /
                "v4.0.30319" / "csc.exe")
    with TemporaryDirectory(prefix="nxs-launcher-") as temporary:
        exe = Path(temporary) / "nxs.exe"
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64",
                        "/reference:System.Windows.Forms.dll", f"/out:{exe}",
                        str(SCRIPTS / "nxs_launcher.cs")], check=True)
        archive.write(exe, "nxs.exe")
    archive.write(SCRIPTS / "nxs_portable.py", "nxs_portable.py")
    archive.writestr("nxs.cmd", '@echo off\r\n"%~dp0runtime\\python.exe" "%~dp0nxs_portable.py" %*\r\n')
    archive.writestr("README.txt", (
        "nxs Windows x64 便携版\r\n\r\n"
        "解压到可写的本地目录，再双击 nxs.exe。\r\n"
        "Ctrl+K → 导入更新包…，选择 .nxsupdate 文件。工作台会在任务和队列空闲后重启。\r\n"
        "更新后可在 Ctrl+K 选择回退到上一版。命令行可用 nxs.cmd --stage-update <文件> 或 --rollback-build。\r\n"
        "更新包由本地文件导入，项目、记录和偏好在版本目录以外保存。\r\n"
        "Agent CLI 及其登录沿用当前 Windows 用户环境。首次打开的默认项目是 workspace 目录。\r\n"
        "Python 和第三方运行库的许可文本随各自的运行文件和包元数据提供。\r\n"
    ).encode("utf-8-sig"))


def build(release: str, output: Path, python_zip: Path | None, targets: Path | None) -> None:
    release_id(release)
    payload = app_payload(release)
    manifest = json.dumps({
        "format": 1, "product": "nxs", "runtime": RUNTIME_ABI, "release": release,
        "files": {name: sha256(data).hexdigest() for name, data in sorted(payload.items())},
    }, indent=2).encode()
    output.mkdir(parents=True, exist_ok=True)
    if python_zip is None or targets is None:
        update = output / f"nxs-{release}.nxsupdate"
        with TemporaryDirectory(prefix=".nxs-update-", dir=output) as temporary:
            completed = Path(temporary) / update.name
            with ZipFile(completed, "w", ZIP_DEFLATED, compresslevel=6) as archive:
                write_update(archive, "", payload, manifest)
            os.replace(completed, update)
        print(update)
    else:
        package = output / f"nxs-{release}-Windows-x64-portable.zip"
        with TemporaryDirectory(prefix=".nxs-package-", dir=output) as temporary:
            completed = Path(temporary) / package.name
            with ZipFile(completed, "w", ZIP_DEFLATED, compresslevel=4) as archive:
                add_launcher(archive)
                add_runtime(archive, python_zip, targets)
                archive.writestr("release-state.json", json.dumps({"current": release, "previous": None, "pending": None}))
                write_update(archive, f"releases/{release}/", payload, manifest)
            os.replace(completed, package)
        print(package)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--python-zip", type=Path)
    parser.add_argument("--site-packages", type=Path)
    args = parser.parse_args()
    if (args.python_zip is None) != (args.site_packages is None):
        parser.error("--python-zip and --site-packages are required together for a full bundle")
    build(args.release, args.output, args.python_zip, args.site_packages)
