"""Package standalone Electron windows and console tools from verified runtimes."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
from zipfile import BadZipFile, ZipFile

from nexus_core.deliveries import rebuilder_source, standalone_html
from nexus_core.process_job import JobObject, creation_flags
from nexus_core.product import Build, Product
from nexus_core.windows_rebuild import _files as _files, _verify_runtime as _verify_runtime

PYTHON_RUNTIME_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"

_ELECTRON_MAIN = r"""
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { app, BrowserWindow, dialog, session } = require('electron');
const entry = path.join(__dirname, 'index.html');
const url = pathToFileURL(entry).href;
const data = path.join(path.dirname(process.execPath), 'AppData');
app.setName('Offline Application');
fs.mkdirSync(data, { recursive: true });
app.setPath('userData', data);
app.whenReady().then(async () => {
  const runtime = session.fromPartition('persist:standalone');
  runtime.setPermissionRequestHandler((_view, _permission, done) => done(false));
  runtime.setPermissionCheckHandler(() => false);
  runtime.webRequest.onBeforeRequest((request, done) => {
    const local = request.url === url || request.url.startsWith('data:') || request.url.startsWith('blob:');
    done({ cancel: !local });
  });
  const window = new BrowserWindow({
    width: 1100, height: 780, minWidth: 340, minHeight: 380, show: false, autoHideMenuBar: true,
    webPreferences: { session: runtime, sandbox: true, contextIsolation: true,
      nodeIntegration: false, webviewTag: false, devTools: false }
  });
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', (event) => event.preventDefault());
  window.once('ready-to-show', () => window.show());
  await window.loadFile(entry);
}).catch(error => {
  dialog.showErrorBox('无法启动应用', String(error.message));
  app.exit(1);
});
app.on('window-all-closed', () => app.quit());
"""

_CONSOLE_LAUNCHER = r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class Launcher {
    private static string Quote(string value) {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value) {
            if (character == '\\') { slashes++; continue; }
            result.Append('\\', character == '"' ? 2 * slashes + 1 : slashes).Append(character);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    private static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        var arguments = new StringBuilder("-I ").Append(Quote(Path.Combine(root, "source", "main.py")));
        foreach (string arg in args) arguments.Append(' ').Append(Quote(arg));
        try {
            using (Process process = Process.Start(new ProcessStartInfo {
                FileName = Path.Combine(root, "runtime", "python.exe"),
                WorkingDirectory = Environment.CurrentDirectory,
                Arguments = arguments.ToString(), UseShellExecute = false
            })) {
                process.WaitForExit();
                return process.ExitCode;
            }
        } catch (Exception error) {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }
}
"""


def _package(target: Path, runtime: Path, manifest: dict, licensing: str, readme: str, files: dict[str, bytes]):
    from nexus_core.windows_setup import _SOURCE

    runtime = runtime.resolve()
    target = target.absolute()
    if target.suffix.lower() != ".zip" or target.exists():
        raise ValueError("请选择尚不存在的 ZIP 成品路径")
    if not licensing.strip() or len(licensing) > 32000:
        raise ValueError("请提供不超过 32000 字的依赖和素材授权清单")
    readme += (
        "\n源码重建（Windows x64、Python 3.10+，工具启动器和安装器另需 .NET Framework 4.x 编译器）\n"
        "将 source 目录单独解压到空目录，按 manifest.json 的 runtime_sha256 核对原版运行时 ZIP。\n"
        "在该目录运行 python -I -S source/rebuild_windows.py runtime.zip rebuilt.zip --setup\n"
        "只需便携包时省略 --setup。输出必须使用新文件名。\n"
        "重建时校验源码与运行库。修改源码后须重新生成清单并重新验收。\n"
        "重建成功只证明打包完成，须另在隔离 Windows 节点验证运行和卸载。\n"
    )
    files.update({
        "rebuild_windows.py": Path(__file__).with_name("windows_rebuild.py").read_bytes(),
        "Setup.cs.in": _SOURCE.encode("utf-8"),
        "manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        "LICENSES.md": (licensing.strip() + "\n").encode("utf-8"),
        "README.txt": readme.encode("utf-8"),
    })
    recipe = {"schema": 1, "files": {name: sha256(blob).hexdigest() for name, blob in files.items()}}
    with tempfile.TemporaryDirectory(prefix="nxs-source-", dir=target.parent) as temp:
        folder = Path(temp)
        for name, data in files.items():
            (folder / name).write_bytes(data)
        (folder / "recipe.json").write_text(json.dumps(recipe, indent=2), encoding="utf-8")
        completed = folder / "verified.zip"
        command = [sys.executable, "-I", "-S", "-X", "utf8", str(folder / "rebuild_windows.py"),
                   str(runtime), str(completed)]
        job = JobObject()
        try:
            with subprocess.Popen(command, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  creationflags=creation_flags(new_group=False)) as process:
                job.assign(process)
                try:
                    _, stderr = process.communicate(timeout=300)
                except subprocess.TimeoutExpired:
                    process.kill()
                    job.terminate()
                    process.communicate()
                    raise
                if process.returncode or not completed.is_file():
                    reason = stderr.decode("utf-8", "replace")[-600:]
                    raise ValueError(f"独立源码重建失败，退出码 {process.returncode} {reason}")
        finally:
            job.close()
        with ZipFile(completed) as archive:
            if json.loads(archive.read("manifest.json")) != manifest:
                raise ValueError("重建包清单与申请不一致")
        if os.name == "nt":
            completed.rename(target)
        else:
            os.link(completed, target)


def electron(build: Build, runtime: Path, expected: str, target: Path, licensing: str) -> None:
    if target.resolve().is_relative_to(build.candidate.project / ".nexus"):
        raise ValueError("请选择运行档案之外的路径")
    release = standalone_html(build)
    source = build.candidate.read().encode("utf-8")
    package = {"name": "nxs-offline-app", "version": "1.0.0", "main": "main.js",
               "private": True, "productName": "Offline Application"}
    _package(target, runtime, {
        "schema": 1, "adapter": "windows-electron", "status": "验收用构建", "build": build.id,
        "runtime_sha256": expected.lower(), "html_sha256": sha256(release).hexdigest(),
    }, licensing, "解压后运行 App.exe。数据位于同一目录下的 AppData。卸载前请保留需要的数据。\n"
       "运行时使用 Electron 官方 Windows x64 原版 ZIP。\n", {
        "index.html": source, "rebuild.py": rebuilder_source(source, release),
        "main.js": _ELECTRON_MAIN.encode("utf-8"), "package.json": json.dumps(package, indent=2).encode(),
    })


def console_tool(root: Path, source_file: Path, runtime: Path, target: Path, licensing: str) -> None:
    root = root.resolve()
    source_file, target = source_file.resolve(), target.resolve()
    if (not source_file.is_relative_to(root) or source_file.is_relative_to(root / ".nexus")
            or source_file.suffix.lower() != ".py" or target.is_relative_to(root / ".nexus")):
        raise ValueError("请选择当前项目中的单文件 Python 工具及档案外的目标路径")
    with source_file.open("rb") as stream:
        code = stream.read(1024 * 1024 + 1)
    if not code.strip() or len(code) > 1024 * 1024:
        raise ValueError("工具源码须为非空且不超过 1 MiB")
    if not licensing.strip():
        raise ValueError("请提供应用依赖和素材的授权清单")
    from nexus_core.deliveries import _DEVELOPMENT
    if _DEVELOPMENT.search(code.decode("utf-8-sig")):
        raise ValueError("后台工具源码含开发凭据、调试地址或绝对路径")
    compile(code, "main.py", "exec")
    _package(target, runtime, {
        "schema": 1, "adapter": "windows-console", "status": "验收用构建",
        "source_sha256": sha256(code).hexdigest(), "runtime_sha256": PYTHON_RUNTIME_SHA256,
    }, licensing, "从终端运行 Tool.exe。参数和退出码由 source/main.py 提供。\n"
       "运行时使用 Python 官方 3.13 x64 嵌入版 ZIP。\n",
       {"main.py": code, "launcher.cs": _CONSOLE_LAUNCHER.encode("utf-8")})


def main(argv=None):
    parser = argparse.ArgumentParser(description="构建 Windows 验收用便携包")
    parser.add_argument("adapter", choices=["electron", "console"])
    parser.add_argument("root", type=Path)
    parser.add_argument("entry")
    parser.add_argument("runtime", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("license", type=Path)
    parser.add_argument("--sha256", default="")
    parser.add_argument("--setup", action="store_true")
    args = parser.parse_args(argv)
    try:
        license_text = args.license.read_text(encoding="utf-8-sig")
        if args.adapter == "electron":
            electron(Product(args.root).get(args.entry), args.runtime, args.sha256, args.target, license_text)
        else:
            from nexus_core.tool_archive import register
            import guard_bridge
            root = args.root.resolve()
            guard = guard_bridge.resolve(root)
            if not guard or not guard.get("is_active") or Path(guard.get("active_root") or "").resolve() != root:
                raise ValueError("后台工具须在登记的项目正本构建")
            console_tool(root, Path(args.entry), args.runtime, args.target, license_text)
            print("工具档案 " + register(Product(root), args.target), flush=True)
        if args.setup:
            from nexus_core.windows_setup import compile_setup
            target = args.target.resolve().with_suffix(".exe")
            compile_setup(args.target.resolve(), target)
            print(target, flush=True)
    except (OSError, ValueError, SyntaxError, BadZipFile, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")
    print(args.target, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
