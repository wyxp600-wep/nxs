"""Prepare a disposable Windows desktop with only the selected build mapped in."""
from __future__ import annotations

from hashlib import sha256
import json
import shutil
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def prepare_sandbox(package: Path, destination: Path, *, build=None, gpu=False) -> Path:
    package, destination = Path(package).resolve(), Path(destination).resolve()
    if not package.is_file() or package.suffix.lower() != ".zip":
        raise ValueError("请选择准备验收的独立 ZIP 成品包")
    if not destination.is_dir():
        raise ValueError("请选择一个已存在的验收输出目录")
    if shutil.disk_usage(destination).free < package.stat().st_size + 128 * 1024**2:
        raise ValueError("没有足够的磁盘空间准备隔离验收")
    with ZipFile(package) as archive:
        if archive.getinfo("manifest.json").file_size > 256 * 1024:
            raise ValueError("成品包的清单大小异常")
        metadata = json.loads(archive.read("manifest.json"))
        if not isinstance(metadata, dict):
            raise ValueError("成品清单无效")
        if build and metadata.get("adapter") != "windows-console":
            from nexus_core.deliveries import standalone_html
            digest = sha256(standalone_html(build)).hexdigest()
            if metadata.get("build") != build.id or digest != metadata.get("html_sha256",metadata.get("release_sha256")):
                raise ValueError("所选包不属于当前成品")
    session = Path(tempfile.mkdtemp(prefix="nxs-windows-check-", dir=destination))
    incoming = session / "build"
    outgoing = session / "evidence"
    incoming.mkdir()
    outgoing.mkdir()
    digest = sha256()
    with package.open("rb") as source, (incoming / "App.zip").open("xb") as output:
        while chunk := source.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
    (incoming / "Task.txt").write_text(
        "将 App.zip 解压到沙盒桌面的新目录并完成核心任务。\n"
        "保留冷启动、核心任务、强杀重启恢复、卸载与剩余数据记录。\n"
        "证据请保存到 C:\\NxsEvidence。\n"
        f"测试包 SHA-256：{digest.hexdigest()}\n", encoding="utf-8-sig",
    )
    config = ET.Element("Configuration")
    if type(gpu) is not bool:
        raise ValueError("虚拟 GPU 授权无效")
    ET.SubElement(config, "vGPU").text = "Enable" if gpu else "Disable"
    for setting in ("Networking", "AudioInput", "VideoInput", "PrinterRedirection",
                    "ClipboardRedirection"):
        ET.SubElement(config, setting).text = "Disable"
    ET.SubElement(config, "ProtectedClient").text = "Enable"
    ET.SubElement(config, "MemoryInMB").text = "4096"
    mapping = ET.SubElement(config, "MappedFolders")
    for folder, guest, readonly in ((incoming, "C:\\NxsBuild", "true"),
                                    (outgoing, "C:\\NxsEvidence", "false")):
        entry = ET.SubElement(mapping, "MappedFolder")
        ET.SubElement(entry, "HostFolder").text = str(folder)
        ET.SubElement(entry, "SandboxFolder").text = guest
        ET.SubElement(entry, "ReadOnly").text = readonly
    adapter = metadata.get("adapter")
    if adapter in ("windows-electron", "windows-console"):
        from nexus_core.windows_setup import compile_setup
        from nexus_core.windows_probe import compile_probe
        identity = compile_setup(incoming/"App.zip", incoming/"Setup.exe")
        console = adapter == "windows-console"
        compile_probe(incoming,identity,digest.hexdigest(),
                      metadata["source_sha256"][:20] if console else metadata["build"],
                      metadata["source_sha256"] if console else metadata["html_sha256"],
                      "Tool.exe" if console else "App.exe")
        logon = ET.SubElement(config,"LogonCommand")
        ET.SubElement(logon,"Command").text = r"C:\NxsBuild\Probe.exe"
        (incoming/"Task.txt").write_text("使用自动打开的独立验收窗口。仅在沙盒内填写任务并确认实际结果。"
                                        "证据会保存到 NxsEvidence。", encoding="utf-8-sig")
    (session / "node.json").write_text(json.dumps({
        "package_sha256": digest.hexdigest(), "adapter": adapter,
        "requested_vgpu": gpu, "hardware_verified": False, "network": False,
        "state": "prepared", "evidence": "evidence/windows.json",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    result = session / "Acceptance.wsb"
    ET.indent(config)
    ET.ElementTree(config).write(result, encoding="utf-8", xml_declaration=True)
    return result
