"""Exercise Windows packaging and rebuild only from the delivered source files."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

from PyQt6.QtCore import Qt, QTimer, QProcess
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gui.product_tools import WindowsPackageDialog
from nexus_core.product import Product
from nexus_core.windows_delivery import console_tool


def package_gui(product, build, runtime, expected, target, licenses):
    panel = WindowsPackageDialog(None, product, build)
    panel.show()
    QTest.qWait(150)
    for field, value in ((panel.runtime, runtime), (panel.digest, expected), (panel.licenses, licenses)):
        QTest.mouseClick(field, Qt.MouseButton.LeftButton)
        field.insert(str(value))
    QTest.mouseClick(panel.setup, Qt.MouseButton.LeftButton)
    assert panel.setup.isChecked()

    def choose():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QFileDialog):
            return
        dialog.setDirectory(str(target.parent))
        name = dialog.findChild(QLineEdit, "fileNameEdit")
        name.selectAll()
        QTest.keyClicks(name, target.name)
        save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        QTest.mouseClick(save, Qt.MouseButton.LeftButton)

    watchdog = QTimer(panel)
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: QApplication.activeModalWidget() and QApplication.activeModalWidget().reject())
    watchdog.start(6000)
    QTimer.singleShot(300, choose)
    QTest.mouseClick(panel.button, Qt.MouseButton.LeftButton)
    watchdog.stop()
    until = time.monotonic() + 180
    while panel.process.state() != QProcess.ProcessState.NotRunning and time.monotonic() < until:
        QTest.qWait(100)
    QTest.qWait(150)
    panel.grab().save(str(target.with_suffix(".png")))
    print(panel.status.text(), flush=True)
    assert target.is_file() and target.with_suffix(".exe").is_file() and panel.install.isVisible()
    assert panel.process.exitCode() == 0
    panel.reject()


def rebuild(package, runtime):
    dest = package.parent / (package.stem + "-clean")
    dest.mkdir()
    with ZipFile(package) as original:
        source = [name for name in original.namelist() if name.startswith("source/")]
        original.extractall(dest, members=source)
        assert set(p.name for p in dest.iterdir()) == {"source"}
        command = [sys.executable, "-I", "-S", "-X", "utf8", "source/rebuild_windows.py",
                   str(runtime), "rebuilt.zip", "--setup"]
        subprocess.run(command, check=True, cwd=dest, timeout=300)
        assert (dest / "rebuilt.exe").stat().st_size > (dest / "rebuilt.zip").stat().st_size
        with ZipFile(dest / "rebuilt.zip") as rebuilt:
            assert original.namelist() == rebuilt.namelist()
            changes = []
            for name in original.namelist():
                if sha256(original.read(name)).digest() != sha256(rebuilt.read(name)).digest():
                    changes.append(name)
            assert not set(changes) - {"Tool.exe"}, changes
            record = json.loads(rebuilt.read("rebuild.json"))
            assert not record["execution_verified"]
            assert rebuilt.read(record["entry"]).startswith(b"MZ")
            assert record["runtime_sha256"] == sha256(runtime.read_bytes()).hexdigest()
            print(package.stem, "files", len(rebuilt.namelist()), "compiler differences", changes, record)
        changed = dest / "source" / ("main.js" if "source/main.js" in source else "main.py")
        changed.write_bytes(changed.read_bytes() + b" ")
        command[-2] = "changed.zip"
        result = subprocess.run(command, cwd=dest, capture_output=True, timeout=20)
        assert result.returncode and changed.name.encode() in result.stderr
        assert not (dest / "changed.zip").exists() and not (dest / "changed.exe").exists()
        changed.write_bytes(original.read("source/" + changed.name))
        print("PASS changed source rejected", changed.name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("electron", type=Path)
    parser.add_argument("digest")
    parser.add_argument("python_runtime", type=Path)
    args = parser.parse_args()
    directory = args.output.resolve()
    directory.mkdir()
    with tempfile.TemporaryDirectory(prefix="nxs-qa-windows-") as temp:
        workspace = Path(temp)
        os.environ.update(LOCALAPPDATA=str(workspace / "local"), APPDATA=str(workspace / "roaming"))
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
        app = QApplication([sys.argv[0]])
        app.setQuitOnLastWindowClosed(False)
        product = Product(workspace)
        candidate = product.create_build((ROOT / "gui/web/rename-preview.html").read_bytes(), "批量改名预览")
        licenses = workspace / "licenses.txt"
        licenses.write_text("公开练习，运行库许可见包内原文。仅供隔离验收。", encoding="utf-8")
        package_gui(product, candidate, args.electron.resolve(), args.digest,
                    directory / "desktop.zip", licenses)
        tool = workspace / "csv.py"
        tool.write_text("import csv, sys\nrows = csv.DictReader(sys.stdin)\n"
                        "if not rows.fieldnames or sys.argv[1] not in rows.fieldnames: sys.exit(2)\n"
                        "print(sum(int(row[sys.argv[1]]) for row in rows))\n", encoding="utf-8")
        console_tool(workspace, tool, args.python_runtime, directory / "csv.zip", licenses.read_text(encoding="utf-8"))
        rebuild(directory / "csv.zip", args.python_runtime.resolve())
        rebuild(directory / "desktop.zip", args.electron.resolve())
        print("PASS clean desktop and console rebuilds; no host installation")
