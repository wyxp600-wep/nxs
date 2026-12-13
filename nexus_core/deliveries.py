"""Independent evidence and standalone Web release packages."""
from __future__ import annotations

from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
from random import SystemRandom
from zipfile import ZIP_DEFLATED, ZipFile

from nexus_core.bundles import Bundle, is_bundle
from nexus_core.product import Build, GATES

_HEX = re.compile(r"[0-9a-f]{64}")
_MAX_REPORT = 256 * 1024
_MAX_ATTACHMENT = 64 * 1024 * 1024
_OFFLINE = ("default-src 'none'; script-src 'unsafe-inline' blob:; "
            "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
            "media-src data: blob:; worker-src blob:; connect-src 'none'; "
            "object-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'")
_DEVELOPMENT = re.compile(
    r"qwebchannel(?:\.js)?|qt\.webChannelTransport|data-nxs-dev-bridge|data-nxs-editor|data-nxs-src|"
    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/\s'\"<>]|$)|"
    r"(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"][^'\"]{16,}|"
    r"[A-Za-z]:\\(?:Users|Windows|Program Files)\\", re.IGNORECASE
)


def audit_release_hygiene(html: str) -> dict:
    """Scan release HTML for dev bridges, localhost URLs, secrets, dev paths, or external links."""
    findings: list[str] = []
    if re.search(r"qwebchannel(?:\.js)?|qt\.webChannelTransport|data-nxs-dev-bridge|data-nxs-editor|data-nxs-src", html, re.I):
        findings.append("包含开发桥、源码锚点或画布编辑脚本")
    if re.search(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/\s'\"<>]|$)", html, re.I):
        findings.append("包含本地调试地址")
    if re.search(r"(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"][^'\"]{16,}", html, re.I):
        findings.append("疑似包含硬编码凭据或密钥")
    if re.search(r"[A-Za-z]:\\(?:Users|Windows|Program Files)\\", html, re.I):
        findings.append("包含开发机绝对路径")
    if re.search(r"""(?:src|href|action)\s*=\s*['"]https?://""", html, re.I):
        findings.append("包含外部网络资源链接")
    return {"clean": not findings, "findings": findings}


_BUNDLE_TEXT_EXTS = frozenset((".html", ".htm", ".js", ".mjs", ".css", ".json", ".svg", ".txt"))


def audit_bundle_hygiene(bundle: Bundle) -> dict:
    """Scan every text/code file in a multi-file Bundle for dev bridges, secrets, paths, or remote URLs."""
    findings: list[str] = []
    for rel, data, _mime in bundle.iter_files():
        if Path(rel).suffix.lower() not in _BUNDLE_TEXT_EXTS:
            continue
        text = data.decode("utf-8", errors="replace")
        res = audit_release_hygiene(text)
        for item in res["findings"]:
            findings.append(f"{rel}: {item}")
        if Path(rel).suffix.lower() in (".js", ".mjs", ".css"):
            if re.search(r"""(?:fetch|import|url)\s*\(\s*['"]https?://""", text, re.I):
                findings.append(f"{rel}: 包含外部网络资源请求")
    return {"clean": not findings, "findings": findings}


def release_digest(build: Build) -> str:
    """Compute canonical release SHA-256 for either single-file HTML or multi-file Bundle."""
    if is_bundle(build.candidate):
        hygiene = audit_bundle_hygiene(build.candidate)
        if not hygiene["clean"]:
            raise ValueError("多文件产物未通过发布卫生审计：" + "；".join(hygiene["findings"][:4]))
        manifest = build.candidate.load_manifest()
        canonical = json.dumps(
            {
                "entry": manifest["entry"],
                "files": {k: manifest["files"][k]["sha256"] for k in sorted(manifest["files"])},
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return sha256(canonical).hexdigest()
    return sha256(standalone_html(build)).hexdigest()


def _read(path: Path, limit: int) -> bytes:
    if not path.is_file():
        raise ValueError(f"缺少文件：{path.name}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError(f"文件为空或超过大小限制：{path.name}")
    return data


def _persist(directory: Path, data: bytes) -> str:
    digest = sha256(data).hexdigest()
    target = directory / digest
    if target.resolve() != directory / digest:
        raise ValueError("证据档案路径异常")
    if target.exists():
        if sha256(_read(target, _MAX_ATTACHMENT)).hexdigest() != digest:
            raise ValueError("证据档案已变化")
        return digest
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return digest


def record_evidence(build: Build, report_path: Path, directory: Path, *,
                    previous: str | None, protections: list[str], require_space, windows=False) -> tuple[str, dict]:
    report_path = Path(report_path).resolve()
    raw = _read(report_path, _MAX_REPORT)
    report = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(report, dict) or report.get("schema") != 1:
        raise ValueError("证据报告格式不受支持")
    layer, reviewer = report.get("layer"), report.get("reviewer")
    if not isinstance(layer, str) or layer not in GATES:
        raise ValueError("证据必须指定四层验收之一")
    if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 150:
        raise ValueError("请记录独立验收人的身份")
    if (report.get("build") != build.id
            or report.get("artifact_sha256") != build.artifact_sha256
            or report.get("release_sha256") != release_digest(build)):
        raise ValueError("证据要求与当前构建编号和内容校验值完全一致")
    if report.get("source") not in ("independent_operator", "independent_model", "instrumented_run"):
        raise ValueError("请记录独立操作、盲评或仪器采集来源")
    for key in ("environment", "task"):
        value = report.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("请记录验收环境和真实任务")
    checks = report.get("checks")
    if not isinstance(checks, dict) or set(checks) != GATES[layer]:
        raise ValueError("证据条目缺失或包含该层以外的检查")
    attachments: dict[str, str] = {}
    passed = True
    for key, result in checks.items():
        if not isinstance(result, dict) or result.get("outcome") not in ("pass", "fail", "unverified"):
            raise ValueError(f"验收结果无效：{key}")
        passed &= result["outcome"] == "pass"
        observed = result.get("observed")
        if not isinstance(observed, str) or not observed.strip() or len(observed) > 4000:
            raise ValueError(f"缺少可回查的实际观察：{key}")
        if result["outcome"] == "unverified":
            continue
        name = result.get("attachment")
        if not isinstance(name, str) or not name or len(name) > 240:
            raise ValueError(f"缺少独立证据文件：{key}")
        rel = Path(name)
        if rel.is_absolute() or rel.drive or ".." in rel.parts:
            raise ValueError("证据须位于报告所在目录下")
        attachment = report_path.parent / rel
        if attachment.resolve() != attachment or attachment == report_path:
            raise ValueError("证据不能引用报告自身或使用重定向路径")
        if name not in attachments:
            data = _read(attachment, _MAX_ATTACHMENT)
            require_space(len(data))
            attachments[name] = _persist(directory, data)
        if result.get("sha256") != attachments[name]:
            raise ValueError(f"证据内容已变化：{name}")
    if layer == "improvement" and report.get("previous") != previous:
        raise ValueError("对比证据与当前稳定版不匹配")
    if layer == "improvement" and previous and passed and report.get("swapped_order") is not True:
        raise ValueError("新旧版本需要交换顺序复核")
    if layer == "hard" and report.get("protections", []) != protections:
        raise ValueError("硬性验收须覆盖全部现行保护项，顺序与产品卡一致")
    if layer == "hard" and passed and windows:
        windows_file = checks["clean_start"]["attachment"]
        raw_guest = _read(directory / attachments[windows_file], _MAX_REPORT)
        guest = json.loads(raw_guest.decode("utf-8-sig"))
        if (not isinstance(guest,dict) or guest.get("environment") != "windows-sandbox"
                or guest.get("success") is not True or guest.get("entry") != "App.exe"
                or guest.get("build") != build.id or guest.get("release_sha256") != report["release_sha256"]
                or not _HEX.fullmatch(str(guest.get("package_sha256")))
                or guest.get("package_sha256") != report.get("package_sha256")):
            raise ValueError("Windows 交付须以同包 Windows Sandbox 的 windows.json 核验冷启动")
        facts = guest.get("facts")
        if (not isinstance(facts,dict) or facts.get("removed") is not True or facts.get("interrupted") is not True
                or any(type(facts.get(k)) is not int or facts[k] < 0 for k in ("cold_ms","restart_ms"))
                or any(facts.get(k) not in attachments.values() for k in ("before","after"))):
            raise ValueError("请在恢复和数据检查中分别附上沙盒重启前后截图，并完成卸载检查")
    if layer == "experience" and passed:
        repetition = checks["repetition"]
        count, records = repetition.get("completed"), repetition.get("records")
        if type(count) is not int or count < 50 or type(records) is not int or records < 200:
            raise ValueError("体验验收需要完成至少 50 次核心流程，并使用至少 200 条记录")
    require_space(len(raw))
    report_id = _persist(directory, raw)
    return report_id, {"layer": layer, "reviewer": reviewer.strip(), "passed": passed,
                       "report": report_id, "attachments": attachments,
                       "protections": report.get("protections", []), "previous": previous,
                       "release_sha256": report["release_sha256"]}


def verify_evidence(directory: Path, report: dict) -> bool:
    hashes = [report.get("report"), *report.get("attachments", {}).values()]
    try:
        for digest in hashes:
            if not isinstance(digest, str) or not _HEX.fullmatch(digest):
                return False
            path = directory / digest
            if path.resolve() != path or sha256(_read(path, _MAX_ATTACHMENT)).hexdigest() != digest:
                return False
    except (OSError, ValueError):
        return False
    return True


class _LocalDocument(HTMLParser):
    def __init__(self, body: str):
        super().__init__(convert_charrefs=True)
        self.has_document = False
        self.head_end = None
        self.lines = [0, *(match.end() for match in re.finditer("\n", body))]

    def handle_starttag(self, tag, attrs):
        self.has_document |= tag in ("html", "head", "body", "main", "section", "div", "form")
        if tag == "head" and self.head_end is None:
            line, column = self.getpos()
            self.head_end = self.lines[line - 1] + column + len(self.get_starttag_text())
        attrs = dict(attrs)
        if tag in ("frame", "iframe", "object", "embed", "base") or (
                tag == "meta" and (attrs.get("http-equiv") or "").lower() == "refresh"):
            raise ValueError("独立网页不能含嵌入式应用或自动跳转")
        for key, value in attrs.items():
            if value is None:
                continue
            if key in ("src", "poster", "background", "action", "formaction", "href"):
                value = value.strip()
                if value and not value.startswith(("#", "data:", "blob:")):
                    raise ValueError("独立网页包含外部地址或外部文件")
            if key == "srcset":
                raise ValueError("独立网页的图片请内嵌在 src 属性中")


def standalone_html(build: Build) -> bytes:
    body = build.candidate.read()
    if _DEVELOPMENT.search(body):
        raise ValueError("构建包含开发桥、调试地址、凭据或开发机路径")
    document = _LocalDocument(body)
    document.feed(body)
    document.close()
    if not document.has_document:
        raise ValueError("构建缺少可运行的 HTML 文档")
    policy = f'<meta http-equiv="Content-Security-Policy" content="{_OFFLINE}">'
    # Install the policy before any candidate script, including malformed markup before <head>.
    root = re.match(r"\s*(?:<!doctype\s+html\s*>\s*)?(?:<html(?:\s[^>]*)?>\s*)?",
                    body, re.IGNORECASE)
    index = root.end()
    if document.head_end is not None and re.match(r"<head(?:\s[^>]*)?>", body[index:], re.IGNORECASE):
        index = document.head_end
    body = body[:index] + policy + body[index:]
    return body.encode("utf-8")


def rebuilder_source(source: bytes, release: bytes) -> bytes:
    policy = f'<meta http-equiv="Content-Security-Policy" content="{_OFFLINE}">'.encode()
    offset = release.index(policy)
    if source[:offset] + policy + source[offset:] != release:
        raise ValueError("源码和成品的离线策略无法对应")
    return f'''"""Reproduce the exact offline HTML using only Python 3."""
from hashlib import sha256
from pathlib import Path
import sys

source = Path(__file__).with_name("index.html").read_bytes()
if sha256(source).hexdigest() != "{sha256(source).hexdigest()}":
    raise SystemExit("Source checksum mismatch")
release = source[:{offset}] + {policy!r} + source[{offset}:]
if sha256(release).hexdigest() != "{sha256(release).hexdigest()}":
    raise SystemExit("Release checksum mismatch")
target = Path(sys.argv[1] if len(sys.argv) > 1 else "rebuilt.html")
with target.open("xb") as stream:
    stream.write(release)
print(sha256(release).hexdigest(), target)
'''.encode('utf-8')


def add_rebuilder(archive, source: bytes, release: bytes):
    archive.writestr('source/index.html', source)
    archive.writestr('source/rebuild.py', rebuilder_source(source, release))


def delivery_card(product, build):
    from nexus_core.product import LABELS
    status = product.gate_status(build.id)
    layers = {"hard": "硬性底线", "experience": "核心体验", "quality": "综合品质", "improvement": "实际提升"}
    lines = [f"构建 {build.id}", f"蓝图版本 {build.blueprint_revision}", build.goal,
             f"本地录制 {len(product.recordings(build.id))} 份，录制原件未自动外发。"]
    for layer, label in layers.items():
        lines.extend(("", label))
        item = status.get(layer)
        if not item:
            lines.append("未提供本层证据")
            continue
        directory = product.directory / "evidence"
        if not verify_evidence(directory, item):
            lines.append("证据缺失或内容已变，暂停采信")
            continue
        report = json.loads((directory / item["report"]).read_text(encoding="utf-8-sig"))
        lines.extend((f"记录环境 · {report['environment']}", f"验收任务 · {report['task']}"))
        for key, check in report["checks"].items():
            state = {"pass": "通过", "unverified": "未验证", "fail": "失败"}[check["outcome"]]
            lines.append(f"{state}  {LABELS.get(key, key)} · {check['observed']}")
        lines.append("已知限制 · " + str(report.get("limitations") or "未提供说明"))
        lines.append("未覆盖范围 · " + str(report.get("untested") or "所列环境和任务之外的场景"))
    return "\n".join(lines) + "\n"


def export_web(build: Build, target: Path, *, licenses: str, evidence: dict | None = None) -> None:
    """Write an independent ZIP. The caller decides whether its status is deliverable."""
    target = Path(target).resolve()
    if target.is_relative_to(build.candidate.project / ".nexus") or target.suffix.lower() != ".zip":
        raise ValueError("请选择项目运行档案外的 ZIP 路径")
    if not licenses.strip() or len(licenses) > 32_000:
        raise ValueError("请明确第三方依赖及素材授权，或记录全部为自主资产")
    if evidence:
        from nexus_core.product import Product
        project = Product(build.candidate.project)
        if not project.deliverable(build.id) or any(project.gate_status(build.id).get(k) != evidence.get(k)
                                                   for k in GATES):
            raise ValueError("成品复核未完成或报告已变化")
    if is_bundle(build.candidate):
        bundle = build.candidate
        rel_digest = release_digest(build)
        bundle_manifest = bundle.load_manifest()
        file_hashes = {rel: meta["sha256"] for rel, meta in sorted(bundle_manifest["files"].items())}
        manifest = {
            "schema": 1,
            "kind": "web_bundle",
            "entry": bundle_manifest["entry"],
            "build": build.id,
            "blueprint_revision": build.blueprint_revision,
            "parents": build.parents,
            "candidate_sha256": build.artifact_sha256,
            "release_sha256": rel_digest,
            "files": file_hashes,
            "status": "可交付" if evidence else "验收用构建",
        }
        rebuilder = (
            '"""Verify and rebuild the multi-file Web bundle using only Python 3 stdlib."""\n'
            "from hashlib import sha256\n"
            "import json\n"
            "from pathlib import Path\n"
            "import shutil\n"
            "import sys\n\n"
            f"EXPECTED = {json.dumps(file_hashes, ensure_ascii=False, sort_keys=True)}\n"
            "src_root = Path(__file__).resolve().parent\n"
            "out_root = Path(sys.argv[1] if len(sys.argv) > 1 else 'rebuilt-bundle')\n"
            "out_root.mkdir(parents=True, exist_ok=True)\n"
            "for rel, expected_hash in sorted(EXPECTED.items()):\n"
            "    src = src_root / rel\n"
            "    data = src.read_bytes()\n"
            "    if sha256(data).hexdigest() != expected_hash:\n"
            "        raise SystemExit(f'Checksum mismatch: {rel}')\n"
            "    dst = out_root / rel\n"
            "    dst.parent.mkdir(parents=True, exist_ok=True)\n"
            "    shutil.copyfile(src, dst)\n"
            f"print({rel_digest!r}, out_root)\n"
        ).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
                for rel, data, _mime in bundle.iter_files():
                    archive.writestr(f"app/{rel}", data)
                    archive.writestr(f"source/{rel}", data)
                archive.writestr("source/rebuild.py", rebuilder)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                archive.writestr("LICENSES.md", licenses.strip() + "\n")
                archive.writestr(
                    "README.md",
                    f"# 多文件 Web 成品\n\n入口文件：`app/{bundle_manifest['entry']}`。\n\n"
                    "# 从源码校验重建\n\n运行 `python source/rebuild.py rebuilt-bundle`，仅依赖 Python 3 标准库。\n",
                )
                if evidence:
                    archive.writestr("DELIVERY.txt", delivery_card(project, build))
                    archive.writestr("evidence.json", json.dumps(evidence, ensure_ascii=False, indent=2))
                    found = set()
                    for item in evidence.values():
                        for digest in [item["report"], *item["attachments"].values()]:
                            if digest in found:
                                continue
                            found.add(digest)
                            path = build.candidate.file.parent.parent / "evidence" / digest
                            data = _read(path, _MAX_ATTACHMENT)
                            if sha256(data).hexdigest() != digest:
                                raise ValueError("导出时证据内容已变化")
                            archive.writestr(f"evidence/{digest}", data)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return

    source = build.candidate.read().encode("utf-8")
    release = standalone_html(build)
    manifest = {"schema": 1, "build": build.id, "blueprint_revision": build.blueprint_revision,
                "parents": build.parents, "candidate_sha256": build.artifact_sha256,
                "release_sha256": sha256(release).hexdigest(),
                "status": "可交付" if evidence else "验收用构建"}
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("index.html", release)
            add_rebuilder(archive, source, release)
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.writestr("LICENSES.md", licenses.strip() + "\n")
            archive.writestr("README.md", "# 使用\n\n解压后用浏览器打开 index.html。\n\n"
                             "# 从源码重建\n\n在解压目录运行 `python source/rebuild.py rebuilt.html`，"
                             "只依赖 Python 3 标准库。脚本核对原始源码和重建内容的 SHA-256。"
                             "修改源码时，可将 source/index.html 另存为入口文件，"
                             "在 head 的第一个脚本前加上下列离线策略。\n\n"
                             f'```html\n<meta http-equiv="Content-Security-Policy" content="{_OFFLINE}">\n```\n')
            if evidence:
                archive.writestr("DELIVERY.txt", delivery_card(project, build))
                archive.writestr("evidence.json", json.dumps(evidence, ensure_ascii=False, indent=2))
                found = set()
                for item in evidence.values():
                    for digest in [item["report"], *item["attachments"].values()]:
                        if digest in found:
                            continue
                        found.add(digest)
                        path = build.candidate.file.parent.parent / "evidence" / digest
                        data = _read(path, _MAX_ATTACHMENT)
                        if sha256(data).hexdigest() != digest:
                            raise ValueError("导出时证据内容已变化")
                        archive.writestr(f"evidence/{digest}", data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def export_blind_pair(first: Build, second: Build, folder: Path, task: str, session: str) -> dict:
    """Write two reviewer-facing packages with identical tasks and swapped ordering."""
    output = Path(folder).resolve()
    if output.is_relative_to(first.candidate.project / ".nexus") or not output.is_dir():
        raise ValueError("请选择运行档案之外的盲评目录")
    if not task.strip() or len(task) > 4000 or first.id == second.id:
        raise ValueError("盲评需要两个不同版本和一句共同任务")
    if second.candidate.project != first.candidate.project or not re.fullmatch(r"[a-f0-9]{32}", session):
        raise ValueError("盲评会话和版本不匹配")
    variants = [first, second]
    SystemRandom().shuffle(variants)
    documents = {variant.id: standalone_html(variant) for variant in variants}
    pairs = (variants, list(reversed(variants)))
    review = Path(tempfile.mkdtemp(prefix="nxs-blind-", dir=output))
    paths = []
    for index, pair in enumerate(pairs, 1):
        target = review / f"round-{index}.zip"
        with ZipFile(target, "x", compression=ZIP_DEFLATED) as archive:
            archive.writestr("TASK.txt", task.strip() + "\n")
            archive.writestr("A/index.html", documents[pair[0].id])
            archive.writestr("B/index.html", documents[pair[1].id])
        paths.append(target)
    return {"session": session, "task": task.strip(), "directory": str(review), "rounds": [
        {"package": path.name, "sha256": sha256(path.read_bytes()).hexdigest(),
         "A": pair[0].id, "B": pair[1].id} for path, pair in zip(paths, pairs)
    ]}
