"""Link console executables, source and isolated test receipts by content hash."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from nexus_core.deliveries import _persist, _read, verify_evidence
from nexus_core.offline_work import checksum
from nexus_core.paths import now_iso
from nexus_core.windows_delivery import _files


def register(product, path):
    package = Path(path).resolve()
    with ZipFile(package) as archive:
        files = _files(archive)
        if any(k not in files or files[k].file_size > 1048576
               for k in ("manifest.json", "source/main.py", "tool.exe")):
            raise ValueError("工具包缺少必要文件或超过大小限制")
        code = archive.read(files["source/main.py"])
        metadata = json.loads(archive.read(files["manifest.json"]))
        source = sha256(code).hexdigest()
        if (not isinstance(metadata, dict) or metadata.get("adapter") != "windows-console"
                or metadata.get("source_sha256") != source):
            raise ValueError("后台工具包源码和清单不一致")
    digest = checksum(package)
    with product._connect(write=True) as conn:
        directory = product._local(product.directory / "evidence")
        directory.mkdir(exist_ok=True)
        product.require_space(len(code))
        _persist(directory, code)
        conn.execute("INSERT INTO tool_artifact VALUES(?,?,?,?) ON CONFLICT(digest) DO UPDATE SET file=excluded.file",
                     (digest, source, str(package), now_iso()))
    return digest


def attach(product, file):
    raw = _read(file, 1024 * 1024)
    report = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(report, dict) or not isinstance(report.get("package_sha256"), str):
        raise ValueError("请提供含工具包校验值的 console.json 或 windows.json")
    digest = report["package_sha256"]
    with product._connect(write=True) as conn:
        row = conn.execute("SELECT * FROM tool_artifact WHERE digest=?", (digest,)).fetchone()
        if not row or checksum(Path(row["file"])) != digest:
            raise ValueError("对应的工具包未登记、已移走或内容变化")
        source = row["source"]
        data = {}
        if report.get("environment") == "windows-sandbox":
            kind = "Windows"
            facts = report.get("facts")
            if (not isinstance(facts, dict) or report.get("entry") != "Tool.exe"
                    or report.get("build") != source[:20] or report.get("release_sha256") != source
                    or report.get("success") is not True or facts.get("removed") is not True
                    or facts.get("interrupted") is not True
                    or any(facts.get(k+"_exit") != 0 or type(facts.get(k)) is not int or facts[k] < 0
                           for k in ("cold_ms", "restart_ms"))):
                raise ValueError("缺少同一程序的实际启动、强杀恢复和卸载证据")
            for key in ("before", "after"):
                path = file.parent / (key + ".png")
                if path.resolve() != path:
                    raise ValueError("截图路径发生重定向")
                png = _read(path, 16 * 1024**2)
                if not png.startswith(b"\x89PNG\r\n\x1a\n") or facts.get(key) != sha256(png).hexdigest():
                    raise ValueError("沙盒截图缺失或内容不一致")
                data[key] = png
        else:
            kind = "容器"
            cases = report.get("cases")
            if (report.get("source") != source or report.get("windows_verified") is not False
                    or not report.get("image") or not report.get("input") or not isinstance(cases, list)
                    or not 1 <= len(cases) <= 100 or report.get("expected_cases") != len(cases)
                    or not all(isinstance(c, dict) and c.get("passed") is True and type(c.get("exit")) is int
                               and c.get("output_sha256") for c in cases)):
                raise ValueError("实操计划未全部通过，未记为完整证据")
        directory = product._local(product.directory / "evidence")
        product.require_space(len(raw) + sum(map(len, data.values())))
        attachments = {k: _persist(directory, v) for k, v in data.items()}
        conn.execute("INSERT OR IGNORE INTO tool_evidence VALUES(?,?,?,?,?)",
                     (digest, kind, _persist(directory, raw), json.dumps(attachments), now_iso()))
    return f"{kind}记录已关联 · {digest[:16]}"


def history(product):
    with product._connect() as conn:
        if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='tool_artifact'").fetchone():
            return []
        directory = product._local(product.directory / "evidence")
        result = []
        for item in conn.execute("SELECT * FROM tool_artifact ORDER BY rowid DESC"):
            receipts = []
            for receipt in conn.execute("SELECT * FROM tool_evidence WHERE digest=?", (item["digest"],)):
                evidence = dict(report=receipt["report"], attachments=json.loads(receipt["attachments"]))
                intact = verify_evidence(directory, evidence)
                receipts.append(f"{receipt['kind']} · " + ("证据完整" if intact else "证据异常"))
            result.append(f"{item['at']}  {item['file']}\n包 {item['digest']}\n源码 {item['source']}\n" +
                          ("，".join(receipts) if receipts else "等待验收证据"))
        return result
