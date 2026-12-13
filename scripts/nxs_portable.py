"""Stable launcher and offline update manager for the Windows portable bundle."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import msvcrt
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parent
RUNTIME_ABI = "nxs-win-x64-cp313-qt6-v1"
RELEASE_ID = re.compile(r"[0-9]{8}\.[1-9][0-9]{0,3}")
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
REQUIRED_FILES = {"nxs.py", "nxs_entry.py", "gui/web/index.html", "gui/package_updates.py",
                  "roles/gemini.md", "roles/commander.md", "roles/executor.md",
                  "roles/strategist-review.md", "roles/product-preview.md"}
MAX_UPDATE_BYTES = 64 * 1024 * 1024
_restart_directory: Path | None = None


class UpdateError(RuntimeError):
    pass


class LockUnavailable(UpdateError):
    pass


@contextmanager
def locked(path: Path):
    with path.open("a+b") as file:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise LockUnavailable("工作台或更新操作正在使用安装目录") from exc
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def release_id(value) -> str:
    if not isinstance(value, str) or not RELEASE_ID.fullmatch(value):
        raise UpdateError("更新包版本号无效")
    return value


def _reserved(part: str) -> bool:
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def payload_name(name: str) -> str:
    parts = name.split("/")
    if any(not PART.fullmatch(part) or part.endswith(".") or _reserved(part)
           for part in parts):
        raise UpdateError(f"更新文件路径无效：{name}")
    return name


def parse_manifest(text: bytes) -> dict:
    value = json.loads(text)
    if not isinstance(value, dict) or value.get("format") != 1 or value.get("product") != "nxs":
        raise UpdateError("文件不是 nxs 工作台更新包")
    if value.get("runtime") != RUNTIME_ABI:
        raise UpdateError("该版本需要另一套 Windows 运行环境，请使用对应的完整包")
    release_id(value.get("release"))
    files = value.get("files")
    if not isinstance(files, dict) or not REQUIRED_FILES.issubset(files):
        raise UpdateError("更新包缺少工作台文件")
    if len({name.casefold() for name in files}) != len(files):
        raise UpdateError("更新包文件名冲突")
    for name, digest in files.items():
        payload_name(name)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise UpdateError("更新包文件摘要无效")
    return value


def check_contents(directory: Path, manifest: dict) -> None:
    for name, expected in manifest["files"].items():
        file = directory / name
        if not file.resolve().is_relative_to(directory.resolve()) or not file.is_file():
            raise UpdateError(f"版本文件缺失或路径无效：{name}")
        if sha256(file.read_bytes()).hexdigest() != expected:
            raise UpdateError(f"版本文件校验失败：{name}")


class Installation:
    def __init__(self, root: Path = ROOT):
        self.root = root.resolve()
        self.releases = self.root / "releases"
        self.state_file = self.root / "release-state.json"
        self.state_lock = self.root / ".release.lock"

    def state(self) -> dict:
        value = json.loads(self.state_file.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise UpdateError("版本状态文件无效")
        release_id(value.get("current"))
        for key in ("pending", "previous"):
            if value.get(key) is not None:
                release_id(value[key])
        return value

    def _write_state(self, state: dict) -> None:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, delete=False) as file:
            path = Path(file.name)
            json.dump(state, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.replace(path, self.state_file)
        finally:
            path.unlink(missing_ok=True)

    def _manifest(self, release: str) -> dict:
        path = self.releases / release_id(release) / "manifest.json"
        manifest = parse_manifest(path.read_bytes())
        if manifest["release"] != release:
            raise UpdateError("版本目录和版本清单不一致")
        return manifest

    def stage(self, path: Path) -> str:
        try:
            with ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix=".stage-", dir=self.releases) as temporary:
                entries = archive.infolist()
                names = [entry.filename for entry in entries]
                if (sum(entry.file_size for entry in entries) > MAX_UPDATE_BYTES or
                        len(names) != len(set(names)) or "manifest.json" not in names or
                        any(stat.S_ISLNK(entry.external_attr >> 16) for entry in entries)):
                    raise UpdateError("更新包大小或文件列表无效")
                manifest = parse_manifest(archive.read("manifest.json"))
                release = manifest["release"]
                expected_names = {"manifest.json", *(f"app/{name}" for name in manifest["files"])}
                if set(names) != expected_names:
                    raise UpdateError("更新包文件列表与清单不一致")
                staged = Path(temporary) / "release"
                for name, digest in manifest["files"].items():
                    data = archive.read(f"app/{name}")
                    if sha256(data).hexdigest() != digest:
                        raise UpdateError(f"更新文件校验失败：{name}")
                    if name.endswith((".py", ".pyw")):
                        compile(data, name, "exec")
                    target = staged / "app" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                (staged / "manifest.json").write_bytes(archive.read("manifest.json"))
                with locked(self.state_lock):
                    state = self.state()
                    current = state["current"]
                    if tuple(map(int, release.split("."))) <= tuple(map(int, current.split("."))):
                        raise UpdateError(f"更新包 {release} 不高于当前版本 {current}")
                    target = self.releases / release
                    if target.exists():
                        if self._manifest(release) != manifest:
                            raise UpdateError("同一版本号下发现不同的应用内容")
                        check_contents(target / "app", manifest)
                    else:
                        staged.rename(target)
                    state["pending"] = release
                    self._write_state(state)
            return release
        except (BadZipFile, OSError, ValueError, SyntaxError) as exc:
            raise UpdateError(f"无法读取或校验更新包：{exc}") from exc

    def queue_rollback(self) -> str:
        with locked(self.state_lock):
            state = self.state()
            release = state.get("previous")
            if not release:
                raise UpdateError("没有可回退的版本")
            check_contents(self.releases / release / "app", self._manifest(release))
            state["pending"] = release
            self._write_state(state)
            return release

    def activate(self) -> tuple[str, str | None]:
        """Switch the pointer just before a fresh GUI loads any app modules."""
        with locked(self.state_lock):
            state = self.state()
            release = state["current"]
            pending = state.get("pending")
            if not pending:
                check_contents(self.releases / release / "app", self._manifest(release))
                return release, None
            try:
                check_contents(self.releases / pending / "app", self._manifest(pending))
            except (UpdateError, OSError, ValueError):
                state["pending"] = None
                self._write_state(state)
                check_contents(self.releases / release / "app", self._manifest(release))
                return release, None
            self._write_state({"current": pending, "previous": release, "pending": None})
            return pending, release

    def restore_failed_launch(self, release: str, previous: str) -> None:
        with locked(self.state_lock):
            state = self.state()
            if state["current"] == release:
                state.update(current=previous, previous=None)
                self._write_state(state)


def request_restart(workspace: Path) -> None:
    global _restart_directory
    _restart_directory = workspace.resolve()


def run(arguments: list[str]) -> int:
    installation = Installation()
    if arguments == ["--build-id"]:
        print(installation.state()["current"])
        return 0
    if len(arguments) == 2 and arguments[0] == "--stage-update":
        print(f"更新已暂存：{installation.stage(Path(arguments[1]))}")
        return 0
    if arguments == ["--rollback-build"]:
        print(f"待回退到：{installation.queue_rollback()}")
        return 0

    gui = "--gui" in arguments
    os.environ["NXS_PORTABLE"] = "1"
    os.environ["NXS_INSTANCE_SCOPE"] = sha256(str(ROOT).casefold().encode()).hexdigest()[:16]
    retry_previous = False
    try:
        with locked(ROOT / ".workbench.lock") if gui else nullcontext():
            release, previous = installation.activate() if gui else (installation.state()["current"], None)
            sys.path.insert(0, str(installation.releases / release / "app"))
            if gui and not any(arg == "--cwd" or arg.startswith("--cwd=") for arg in arguments):
                workspace = ROOT / "workspace"
                workspace.mkdir(exist_ok=True)
                arguments = [*arguments, "--cwd", str(workspace)]
            try:
                from nxs import main
                code = main(arguments)
            except Exception:
                if not previous:
                    raise
                installation.restore_failed_launch(release, previous)
                code = 1
                retry_previous = True
    except LockUnavailable:
        if not gui:
            raise
        sys.path.insert(0, str(installation.releases / installation.state()["current"] / "app"))
        from gui.single_instance import send
        if send({}):
            return 0
        raise
    if retry_previous:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *arguments])
    elif _restart_directory is not None:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--gui", "--cwd", str(_restart_directory)])
    return int(code or 0)


if __name__ == "__main__":
    sys.modules["nxs_portable"] = sys.modules[__name__]
    sys.dont_write_bytecode = True
    try:
        raise SystemExit(run(sys.argv[1:]))
    except (UpdateError, OSError, ValueError) as error:
        if sys.stderr is not None:
            print(error, file=sys.stderr)
        else:
            from ctypes import windll
            windll.user32.MessageBoxW(None, str(error), "nxs 工作台", 0x10)
        raise SystemExit(1) from error
