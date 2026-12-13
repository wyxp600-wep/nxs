"""Exercise packaged Python tools on local isolated containers without a project mount."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4
from zipfile import ZipFile, BadZipFile

from nexus_core.process_job import creation_flags
from nexus_core.windows_delivery import _files
from nexus_core.deliveries import _DEVELOPMENT, _read


def check(package, plan, output):
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("未找到 Docker，保留原包等待独立节点")
    options = {"creationflags": creation_flags(new_group=False), "capture_output": True}
    runtime = subprocess.run(
        [docker, "image", "inspect", "python:3.13-slim", "--format", "{{.Id}}"], timeout=15, **options
    )
    if runtime.returncode:
        raise ValueError("本机缺少 python:3.13-slim 镜像或 Docker 未启动，未联网下载")
    image = runtime.stdout.decode("ascii").strip()
    data = json.loads(_read(plan, 1024 * 1024).decode("utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("工具实操计划格式无效")
    cases = data.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 100:
        raise ValueError("请提供 1 到 100 组输入及预期输出")
    from nexus_core.offline_work import checksum
    package_id = checksum(Path(package))
    with ZipFile(package) as archive:
        files = _files(archive)
        for key in ("manifest.json", "source/main.py", "tool.exe"):
            if key not in files or files[key].file_size > 1024 * 1024:
                raise ValueError("工具包缺少源码、清单或启动器")
        meta = json.loads(archive.read(files["manifest.json"]))
        source = archive.read(files["source/main.py"])
        if (
            not isinstance(meta, dict)
            or meta.get("adapter") != "windows-console"
            or meta.get("source_sha256") != sha256(source).hexdigest()
            or _DEVELOPMENT.search(source.decode("utf-8-sig"))
        ):
            raise ValueError("工具源码或清单不符合交付条件")
    folder = Path(tempfile.mkdtemp(prefix="nxs-console-check-", dir=output))
    results = []
    report = folder / "console.json"
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "main.py"
        file.write_bytes(source)
        for case in cases:
            if (
                not isinstance(case, dict)
                or not isinstance(case.get("argv"), list)
                or not all(
                    isinstance(arg, str) and len(arg) < 8000 and "\x00" not in arg for arg in case["argv"]
                )
                or not isinstance(case.get("stdin", ""), str)
                or not isinstance(case.get("stdout"), str)
                or type(case.get("exit")) is not int
                or not 0 <= case["exit"] < 124
            ):
                raise ValueError("每个用例需要 argv 数组、期望的 stdout 文本、exit 退出码和可选 stdin")
            name = "nxs-console-" + uuid4().hex
            args = [
                docker,
                "run",
                "--pull=never",
                "--rm",
                "--name",
                name,
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=65534:65534",
                "--pids-limit=32",
                "--memory=512m",
                "--cpus=1",
                "--tmpfs=/tmp:rw,nosuid,size=64m",
                "--workdir=/tmp",
                "--mount",
                f"type=bind,source={file},target=/work/main.py,readonly",
                "-i",
                image,
                "timeout",
                "--kill-after=2",
                "28",
                "python",
                "-I",
                "-B",
                "/work/main.py",
                *case["argv"],
            ]
            start = time.monotonic()
            try:
                with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                    process = subprocess.Popen(
                        args,
                        stdin=subprocess.PIPE,
                        stdout=out,
                        stderr=err,
                        creationflags=creation_flags(new_group=False),
                    )
                    try:
                        process.communicate(input=case.get("stdin", "").encode(), timeout=30)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise
                    out.seek(0)
                    err.seek(0)
                    text = out.read(1024 * 1024 + 1).decode("utf-8", "replace")
                    errors = err.read(4096).decode("utf-8", "replace")
                    row = {
                        "exit": process.returncode,
                        "output_sha256": sha256(text.encode()).hexdigest(),
                        "stderr_sha256": sha256(errors.encode()).hexdigest(),
                        "passed": process.returncode == case["exit"] and text == case["stdout"],
                    }
            except subprocess.TimeoutExpired:
                subprocess.run([docker, "rm", "-f", name], timeout=10, **options)
                row = {"passed": False, "reason": "timeout"}
            row["seconds"] = round(time.monotonic() - start, 3)
            results.append(row)
            report.write_text(
                json.dumps(
                    {
                        "image": image,
                        "platform": "Linux Python 3.13 isolated",
                        "windows_verified": False,
                        "source": meta["source_sha256"],
                        "package_sha256": package_id,
                        "expected_cases": len(cases),
                        "cases": results,
                        "input": sha256(json.dumps(cases).encode()).hexdigest(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if not row["passed"]:
                raise ValueError(f"第 {len(results)} 组未通过，记录 {report}")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser()
    for name in ("package", "plan", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        print(check(args.package, args.plan, args.output))
    except (ValueError, OSError, subprocess.SubprocessError, BadZipFile) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0
