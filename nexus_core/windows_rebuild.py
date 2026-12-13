"""Build a standalone Windows ZIP and optional installer with no nxs installation."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _verify_runtime(source: Path, expected: str) -> None:
    if not re.fullmatch(r"[\da-fA-F]{64}", expected) or source.stat().st_size > 768 * 1024**2:
        raise ValueError("运行时压缩包或校验值无效")
    digest = sha256()
    with source.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise ValueError("运行时与上游发布校验值不一致")


def _reserved(part: str) -> bool:
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def _files(runtime: ZipFile) -> dict[str, ZipInfo]:
    files = {}
    total = 0
    for entry in runtime.infolist():
        name = PureWindowsPath(entry.filename)
        folded = name.as_posix().casefold()
        if (not name.parts or name.drive or name.root or ".." in name.parts
                or any(part.endswith((".", " ")) or ":" in part or _reserved(part)
                       for part in name.parts)
                or stat.S_ISLNK(entry.external_attr >> 16)):
            raise ValueError("运行时压缩包含异常路径或链接")
        if entry.is_dir():
            continue
        if folded in files:
            raise ValueError("运行时压缩包含重复路径")
        files[folded] = entry
        total += entry.file_size
    if len(files) > 6000 or total > 2 * 1024**3:
        raise ValueError("运行时解压大小超过限制")
    return files


def build_setup(package: Path, target: Path, template: str, *, expected_digest: str | None = None):
    if target.suffix.lower() != ".exe" or target.exists():
        raise ValueError("请选择尚不存在的安装程序 EXE 路径")
    with ZipFile(package) as archive:
        files = _files(archive)
        if "manifest.json" not in files or files["manifest.json"].file_size > 65536:
            raise ValueError("找不到成品包清单")
        manifest = json.loads(archive.read(files["manifest.json"]))
        entry = {"windows-electron": "App.exe", "windows-console": "Tool.exe"}.get(manifest.get("adapter"))
        if not entry or entry.casefold() not in files or len(files) != len(archive.infolist()):
            raise ValueError("需要由工作台生成的 Windows 应用包")
        if any(name.startswith(("appdata/", ".nxs-installed")) for name in files):
            raise ValueError("不允许打包运行数据")
        if archive.testzip():
            raise ValueError("成品包已损坏")
    digest = sha256()
    with package.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if expected_digest is not None and digest.hexdigest() != expected_digest:
        raise ValueError("所选 ZIP 与已验收的 Windows 包不一致")
    identity = digest.hexdigest()[:20]
    compiler = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if "," in str(package):
        raise ValueError("编译器不支持含逗号的压缩包路径")
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        source = Path(temporary) / "Setup.cs"
        exe = source.with_suffix(".exe")
        source.write_text(
            template.replace("@ENTRY@", entry).replace("@IDENTITY@", identity)
            .replace("@DIGEST@", digest.hexdigest()), encoding="utf-8-sig"
        )
        result = subprocess.run(
            [
                str(compiler),
                "/nologo",
                "/target:winexe",
                "/platform:x64",
                "/reference:System.IO.Compression.dll",
                "/reference:Microsoft.CSharp.dll",
                "/reference:System.Windows.Forms.dll",
                f"/resource:{package},Bundle",
                f"/out:{exe}",
                str(source),
            ],
            capture_output=True,
            timeout=180,
            creationflags=_HIDDEN,
        )
        if result.returncode or not exe.is_file():
            raise ValueError("安装器编译失败 " + result.stdout.decode("utf-8", "replace")[-600:])
        exe.rename(target)
    return identity


def _launcher(source: Path, output: Path):
    compiler = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    result = subprocess.run([str(compiler), "/nologo", "/target:exe", "/platform:x64",
                             f"/out:{output}", str(source)], capture_output=True,
                            timeout=40, creationflags=_HIDDEN)
    if result.returncode or not output.is_file():
        raise ValueError(f"控制台启动器编译失败，退出码 {result.returncode}")


def _source_tree(directory: Path):
    recipe = json.loads((directory / "recipe.json").read_text(encoding="utf-8"))
    if not isinstance(recipe, dict) or recipe.get("schema") != 1 or not isinstance(recipe.get("files"), dict):
        raise ValueError("无效的源码清单")
    shared = {"rebuild_windows.py", "manifest.json", "Setup.cs.in", "LICENSES.md", "README.txt"}
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("adapter") not in ("windows-console", "windows-electron"):
        raise ValueError("不支持的 Windows 交付类型")
    electron = manifest["adapter"] == "windows-electron"
    expected = shared | ({"index.html", "main.js", "package.json", "rebuild.py"} if electron
                         else {"main.py", "launcher.cs"})
    if set(recipe["files"]) != expected:
        raise ValueError("重建清单与源码类型不符")
    for name, digest in recipe["files"].items():
        path = directory / name
        if path.resolve() != path or not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"缺少源码或校验不一致：{name}")
    return manifest, sorted(expected | {"recipe.json"})


def _runtime(archive: ZipFile, source: ZipFile, electron: bool):
    files = _files(source)
    if electron:
        if not {"electron.exe", "resources.pak", "license", "version"}.issubset(files):
            raise ValueError("请选择 Electron 官方 Windows x64 运行时 ZIP")
        with source.open(files["electron.exe"]) as exe:
            data = exe.read(8192)
        pe = int.from_bytes(data[60:64], "little")
        if not data.startswith(b"MZ") or data[pe:pe + 6] != b"PE\0\0\x64\x86":
            raise ValueError("Electron 运行时的体系结构不是 Windows x64")
    elif not {"python.exe", "python313.zip", "python313.dll", "license.txt"}.issubset(files):
        raise ValueError("Python 3.13 x64 嵌入运行时缺少必要文件")
    rename = {"electron.exe": "App.exe", "electron_wer.dll": "App_wer.dll"}
    for key, entry in files.items():
        if electron:
            if key in ("resources/app.asar", "resources/default_app.asar") or key.startswith("resources/app/"):
                continue
            name = rename.get(key, entry.filename)
            if (key.startswith(("source/", "appdata/")) or key in
                    {"app.exe", "app_wer.dll", "manifest.json", "readme.txt", "licenses.md", "rebuild.json"}):
                raise ValueError("运行库与应用文件冲突")
        else:
            if key == "python313._pth":
                continue
            name = "runtime/" + entry.filename
        with source.open(entry) as reader, archive.open(name, "w") as writer:
            shutil.copyfileobj(reader, writer, 1024 * 1024)
    if not electron:
        archive.writestr("runtime/python313._pth", "python313.zip\n.\n")


def build(directory: Path, runtime: Path, target: Path, setup: bool = False):
    manifest, names = _source_tree(directory)
    electron = manifest["adapter"] == "windows-electron"
    installer = target.with_suffix(".exe")
    if target.suffix.lower() != ".zip" or target.exists() or (setup and installer.exists()):
        raise ValueError("请选择尚不存在的 ZIP 和安装器路径")
    expected = manifest.get("runtime_sha256")
    if not isinstance(expected, str):
        raise ValueError("缺少运行库校验值")
    _verify_runtime(runtime, expected)
    with tempfile.TemporaryDirectory(prefix="nxs-clean-", dir=target.parent) as temp:
        folder = Path(temp)
        output = folder / "package.zip"
        if electron:
            html = folder / "index.html"
            result = subprocess.run([sys.executable, "-I", "-S", str(directory / "rebuild.py"), str(html)],
                                    capture_output=True, timeout=30, creationflags=_HIDDEN, cwd=folder)
            if result.returncode or not html.is_file() or sha256(html.read_bytes()).hexdigest() != manifest["html_sha256"]:
                raise ValueError("重建页面与交付清单不一致")
        else:
            if sha256((directory / "main.py").read_bytes()).hexdigest() != manifest["source_sha256"]:
                raise ValueError("工具源码与交付清单不一致")
            _launcher(directory / "launcher.cs", folder / "Tool.exe")
        with ZipFile(runtime) as source, ZipFile(output, "x", ZIP_DEFLATED, compresslevel=4) as archive:
            _runtime(archive, source, electron)
            for name in names:
                archive.write(directory / name, "source/" + name)
            for name in ("manifest.json", "README.txt", "LICENSES.md"):
                archive.write(directory / name, name)
            if electron:
                for name in ("main.js", "package.json"):
                    archive.write(directory / name, "resources/app/" + name)
                archive.write(html, "resources/app/index.html")
            else:
                archive.write(folder / "Tool.exe", "Tool.exe")
            archive.writestr("rebuild.json", json.dumps(dict(
                schema=1, adapter=manifest["adapter"], runtime_sha256=expected,
                recipe_sha256=sha256((directory / "recipe.json").read_bytes()).hexdigest(),
                entry="App.exe" if electron else "Tool.exe",
                content_sha256=manifest["html_sha256" if electron else "source_sha256"],
                execution_verified=False), indent=2))
        with ZipFile(output) as archive:
            if archive.testzip() or len(_files(archive)) != len(archive.infolist()):
                raise ValueError("重建包完整性检查失败")
        if setup:
            build_setup(output, folder / "Setup.exe", (directory / "Setup.cs.in").read_text(encoding="utf-8"))
        _publish(output, target)
        if setup:
            _publish(folder / "Setup.exe", installer)


def _publish(source: Path, target: Path):
    with source.open("rb") as reader, target.open("xb") as writer:
        try:
            shutil.copyfileobj(reader, writer, 1024 * 1024)
            writer.flush()
        except OSError:
            writer.close()
            target.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--setup", action="store_true")
    options = parser.parse_args()
    try:
        build(Path(__file__).resolve().parent, options.runtime.resolve(), options.target.absolute(), options.setup)
    except (ValueError, OSError, BadZipFile, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")
    print(options.target)
