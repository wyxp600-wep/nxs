# -*- coding: utf-8 -*-
"""沙箱后端审计。

当前唯一已验证的 OS 级后端是 Codex 原生 workspace-write；
Docker / WSL 只做可用性探测，不冒充已验证的 worker 沙箱。
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexus_core.process_job import creation_flags

DOCKER_ALPINE = "alpine:3.20"
DOCKER_PWSH = "mcr.microsoft.com/powershell:lts-alpine"


class SandboxError(RuntimeError):
    pass


def docker_ready() -> bool:
    docker = shutil.which("docker")
    if not docker:
        return False
    try:
        return subprocess.run(
            [docker, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True, timeout=6,
            creationflags=creation_flags(new_group=False)).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ensure_image(image: str, timeout: int = 600) -> None:
    docker = shutil.which("docker")
    if not docker:
        raise SandboxError("找不到 docker CLI")
    if subprocess.run([docker, "image", "inspect", image],
                      capture_output=True, timeout=10,
                      creationflags=creation_flags(new_group=False)).returncode == 0:
        return
    result = subprocess.run([docker, "pull", image], capture_output=True,
                            text=True, timeout=timeout, creationflags=creation_flags(new_group=False))
    if result.returncode != 0:
        raise SandboxError(f"拉取镜像失败: {image}: {result.stderr[-300:]}")


def run_container(command: list[str], cwd: str | Path, *,
                  image: str = DOCKER_ALPINE, network: str = "none",
                  timeout: int = 600, read_only: bool = True,
                  memory: str = "2g", cpus: str = "2") -> subprocess.CompletedProcess:
    """在禁用网络、只读根文件系统、受限资源的容器里执行命令。"""
    if not docker_ready():
        raise SandboxError("Docker daemon 不可用")
    ensure_image(image)
    root = Path(cwd).resolve()
    cmd = [
        "docker", "run", "--rm", "--network", network,
        "--security-opt", "no-new-privileges",
        "--memory", memory, "--cpus", cpus,
        "-v", f"{root}:/work", "-w", "/work",
    ]
    if read_only:
        cmd += ["--read-only", "--tmpfs", "/tmp"]
    cmd += [image, *command]
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=creation_flags(new_group=False))


def run_pwsh_script(script_relative: str | Path, cwd: str | Path, *,
                    image: str = DOCKER_PWSH, network: str = "none",
                    timeout: int = 600) -> subprocess.CompletedProcess:
    rel = Path(script_relative).as_posix()
    return run_container(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", f"/work/{rel}"],
        cwd, image=image, network=network, timeout=timeout)


@dataclass(frozen=True)
class SandboxStatus:
    codex_native: bool
    docker: bool
    docker_daemon: bool
    wsl: bool
    wsl_distro: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "codex_native": self.codex_native,
            "docker": self.docker,
            "docker_daemon": self.docker_daemon,
            "wsl": self.wsl,
            "wsl_distro": self.wsl_distro,
        }


def inspect() -> SandboxStatus:
    docker = shutil.which("docker")
    docker_daemon = False
    if docker:
        try:
            docker_daemon = subprocess.run(
                [docker, "version", "--format", "{{.Server.Version}}"],
                capture_output=True, text=True, timeout=4,
                creationflags=creation_flags(new_group=False)).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            docker_daemon = False
    wsl = shutil.which("wsl")
    wsl_distro = False
    if wsl:
        try:
            result = subprocess.run([wsl, "-l", "-q"], capture_output=True,
                                    text=True, timeout=4, creationflags=creation_flags(new_group=False))
            wsl_distro = result.returncode == 0 and bool(result.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            wsl_distro = False
    return SandboxStatus(
        codex_native=bool(shutil.which("codex")),
        docker=bool(docker),
        docker_daemon=docker_daemon,
        wsl=bool(wsl),
        wsl_distro=wsl_distro,
    )


def summary(status: SandboxStatus | None = None) -> str:
    info = status or inspect()
    return (f"codex-native={info.codex_native} "
            f"docker={info.docker}(daemon={info.docker_daemon}) "
            f"wsl={info.wsl}(distro={info.wsl_distro})")


def verified_backend() -> str:
    """只有 Codex 原生沙箱被 nxs 视为已验收后端。"""
    return "codex-native"
