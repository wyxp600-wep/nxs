"""Project-local blueprints, runnable versions and product decisions."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import re
import shutil
import sqlite3
from uuid import uuid4

from nexus_core.bundles import Bundle, is_bundle, is_bundle_filename, store_bundle
from nexus_core.candidates import Candidate, REQUEST_PREFIX, stable_candidate, store
from nexus_core.paths import now_iso

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}")
_BUILD_FILE = re.compile(r"(?:candidate-([0-9a-f]{64})\.html|bundle-([0-9a-f]{64})\.json)")
_KINDS = {"candidate", "prototype", "baseline", "edit"}
_REQUEST_MARKER = "nxs-product/1 "

_SCHEMA = """
CREATE TABLE IF NOT EXISTS blueprint (
    revision INTEGER PRIMARY KEY, saved_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS build (
    id TEXT PRIMARY KEY, file TEXT NOT NULL, goal TEXT NOT NULL, kind TEXT NOT NULL,
    blueprint_revision INTEGER REFERENCES blueprint(revision), created_at TEXT NOT NULL,
    run_id TEXT, x INTEGER NOT NULL, y INTEGER NOT NULL, confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS ancestry (
    child TEXT NOT NULL REFERENCES build(id), parent TEXT NOT NULL REFERENCES build(id),
    PRIMARY KEY (child, parent)
);
CREATE TABLE IF NOT EXISTS reference_asset (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, file TEXT NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS build_reference (
    build TEXT NOT NULL REFERENCES build(id), asset TEXT NOT NULL REFERENCES reference_asset(id),
    PRIMARY KEY (build, asset)
);
CREATE TABLE IF NOT EXISTS current_stable (
    slot INTEGER PRIMARY KEY CHECK (slot = 1), build TEXT NOT NULL REFERENCES build(id)
);
CREATE TABLE IF NOT EXISTS stability_history (
    id INTEGER PRIMARY KEY, previous TEXT, current TEXT NOT NULL REFERENCES build(id),
    reason TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS publication (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), channel TEXT NOT NULL,
    destination TEXT NOT NULL, release_sha256 TEXT NOT NULL, approved TEXT NOT NULL,
    completed TEXT, receipt TEXT
);
CREATE TABLE IF NOT EXISTS publication_scope (
    approval TEXT PRIMARY KEY REFERENCES publication(id), action TEXT NOT NULL, revoked TEXT
);
CREATE TABLE IF NOT EXISTS device_check (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), release TEXT NOT NULL,
    reason TEXT NOT NULL, created TEXT NOT NULL, evidence TEXT, decision TEXT
);
CREATE TABLE IF NOT EXISTS canvas_pin (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), kind TEXT NOT NULL,
    target TEXT NOT NULL, title TEXT NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
    UNIQUE(build, kind, target)
);
CREATE TABLE IF NOT EXISTS feedback_queue (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), kind TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS note (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), kind TEXT NOT NULL,
    body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS protection (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), component TEXT NOT NULL,
    mode TEXT NOT NULL, intent TEXT NOT NULL, created_at TEXT NOT NULL, released_at TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id),
    layer TEXT NOT NULL, reviewer TEXT NOT NULL, report TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_build (
    build TEXT PRIMARY KEY REFERENCES build(id), seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY, category TEXT NOT NULL, body TEXT NOT NULL, at TEXT NOT NULL, retired TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id), signature TEXT NOT NULL,
    outcome TEXT NOT NULL, details TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_artifact (
    digest TEXT PRIMARY KEY, source TEXT NOT NULL, file TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_evidence (
    digest TEXT NOT NULL REFERENCES tool_artifact(digest), kind TEXT NOT NULL, report TEXT NOT NULL,
    attachments TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (digest, kind, report)
);
CREATE TABLE IF NOT EXISTS knowledge_export (
    digest TEXT PRIMARY KEY, build TEXT NOT NULL REFERENCES build(id),
    state TEXT NOT NULL, receipt TEXT
);
CREATE TABLE IF NOT EXISTS draft (
    build TEXT PRIMARY KEY REFERENCES build(id), body TEXT NOT NULL, saved_at TEXT NOT NULL
);
"""

PUBLIC_ACTIONS = ("公开发行", "公开仓库推送", "公网部署", "商店发布")
EXTERNAL_ACTIONS = PUBLIC_ACTIONS + ("签名", "外部内测", "反馈收集", "遥测", "崩溃上报", "宣传展示")


LABELS = dict(
    core="核心功能",
    performance="性能",
    data="数据完整性",
    protections="人工保护",
    exclusions="禁做项",
    clean_start="全新启动",
    recovery="强杀恢复",
    uninstall="卸载检查",
    rebuild="源码重建",
    licenses="素材许可",
    positive_task="正向任务",
    negative_case="反例",
    new_user="陌生人上手",
    repetition="连续操作",
    visual="视觉一致性",
    interaction="交互节奏",
    accessibility="可访问性",
    domain="品类原生与减法对照",
    extremes="极端环境",
    same_input="同一输入",
    regression="回归",
    comparison="标杆与提升",
)


GATES = {
    "hard": frozenset(("core", "performance", "data", "protections", "exclusions",
                       "clean_start", "recovery", "uninstall", "rebuild", "licenses")),
    "experience": frozenset(("positive_task", "negative_case", "new_user", "repetition")),
    "quality": frozenset(("visual", "interaction", "accessibility", "domain", "extremes")),
    "improvement": frozenset(("same_input", "regression", "comparison")),
}


def _text(value: object, field: str, limit: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field}不能为空且不得超过 {limit} 个字符")
    return value.strip()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class BuildRequest:
    goal: str
    kind: str
    parents: tuple[str, ...]
    revision: int
    references: tuple[str, ...] = ()

    def header(self) -> str:
        return REQUEST_PREFIX + "\n" + _REQUEST_MARKER + _json({
            "goal": self.goal, "kind": self.kind, "parents": self.parents,
            "revision": self.revision,
            "references": self.references,
        })

    @classmethod
    def parse(cls, prompt: str) -> BuildRequest | None:
        first, _, rest = prompt.partition("\n")
        header, _, _ = rest.partition("\n")
        if first != REQUEST_PREFIX or not header.startswith(_REQUEST_MARKER):
            return None
        try:
            data = json.loads(header[len(_REQUEST_MARKER):])
            goal = _text(data["goal"], "版本目标", 8000)
            kind, parents, revision = data["kind"], data["parents"], data["revision"]
            refs = data.get("references", [])
            if (kind not in ("candidate", "prototype") or type(revision) is not int or revision < 1
                    or not isinstance(parents, list) or len(parents) > 8
                    or any(not isinstance(p, str) or not _ID.fullmatch(p) for p in parents)
                    or len(set(parents)) != len(parents)
                    or not isinstance(refs, list) or len(refs) > 8
                    or any(not isinstance(ref, str) or not _ID.fullmatch(ref) for ref in refs)
                    or len(set(refs)) != len(refs)):
                raise ValueError("分支信息无效")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"产品任务格式错误：{exc}") from exc
        return cls(goal, kind, tuple(parents), revision, tuple(refs))


@dataclass(frozen=True)
class Build:
    id: str
    candidate: Candidate | Bundle
    goal: str
    kind: str
    blueprint_revision: int | None
    parents: tuple[str, ...]
    created_at: str
    run_id: str | None
    position: tuple[int, int]
    confirmed_at: str | None
    references: tuple[str, ...] = ()

    @property
    def is_bundle(self) -> bool:
        return is_bundle(self.candidate)

    @property
    def artifact_sha256(self) -> str:
        match = _BUILD_FILE.fullmatch(self.candidate.file.name)
        if not match:
            raise ValueError("产品版本的文件名无效")
        return match[1] or match[2]


class Product:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.directory = self.root / ".nexus" / "product"
        self.db = self.directory / "product.db"
        self.artifacts = self.directory / "builds"

    def _local(self, path: Path) -> Path:
        if path.resolve() != self.root / path.relative_to(self.root):
            raise ValueError("项目产品数据使用了重定向路径")
        return path

    def capture_directory(self, name: str) -> Path:
        if not _ID.fullmatch(name):
            raise ValueError("采集记录名称无效")
        path = self._local(self.directory / "recordings" / name)
        self.require_space(24 * 1024**2)
        path.mkdir(parents=True)
        return path

    def require_space(self, extra: int) -> None:
        from nexus_core.product_runtime import Runtime

        policy = Runtime(self.root).limits()
        cap = (policy.artifact_cap_mb if policy else 2048) * 1024**2
        free = (policy.min_free_mb if policy else 128) * 1024**2
        if shutil.disk_usage(self.root).free - extra < free:
            raise ValueError("剩余磁盘空间低于保护线，现有记录已保留")
        if not self.directory.is_dir():
            return
        folders = [self.directory / item for item in ("builds", "blobs", "evidence", "references", "publications")]
        recordings = self._local(self.directory / "recordings")
        if recordings.is_dir():
            folders.extend(self._local(path) for path in recordings.iterdir() if path.is_dir())
        paths = chain((self.db, self.db.with_name(self.db.name + "-journal")),
                      *(self._local(folder).iterdir() for folder in folders if folder.is_dir()))
        total = extra
        for path in paths:
            if path.is_file():
                total += self._local(path).stat().st_size
                if total > cap:
                    raise ValueError("项目证据和成品已达到磁盘配额")

    def recordings(self, build_id: str) -> list[Path]:
        parent = self._local(self.directory / "recordings")
        if not parent.is_dir():
            return []
        paths = []
        for folder in sorted(parent.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
            path = self._local(folder / "timeline.json")
            if not path.is_file() or path.stat().st_size > 2 * 1024**2:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == build_id:
                paths.append(path)
        return paths

    @contextmanager
    def _connect(self, *, write: bool = False):
        self._local(self.db)
        if write:
            self.directory.mkdir(parents=True, exist_ok=True)
        elif not self.db.is_file():
            yield None
            return
        with closing(sqlite3.connect(self.db, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.executescript(_SCHEMA)
                conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn

    def blueprint(self, revision: int | None = None) -> dict | None:
        with self._connect() as conn:
            if conn is None:
                return None
            row = (conn.execute("SELECT * FROM blueprint ORDER BY revision DESC LIMIT 1").fetchone()
                   if revision is None else
                   conn.execute("SELECT * FROM blueprint WHERE revision=?", (revision,)).fetchone())
            return {**json.loads(row["body"]), "revision": row["revision"]} if row else None

    def save_blueprint(self, draft: dict, *, expected: int | None) -> dict:
        body = {key: _text(draft.get(key), label) for key, label in (
            ("title", "名称"), ("platform", "平台与设备"), ("goal", "目标"),
            ("core", "核心体验"), ("excluded", "禁做项"), ("milestones", "阶段及验收"),
        )}
        body["references"] = str(draft.get("references") or "").strip()[:8000]
        advantages = draft.get("advantages")
        if not isinstance(advantages, list) or not 1 <= len(advantages) <= 2:
            raise ValueError("请填写一到两个迁移优势")
        body["advantages"] = [
            {key: _text(item.get(key), label, 1500) for key, label in (
                ("task", "用户任务"), ("current", "现有做法"),
                ("friction", "最费力的步骤"), ("comparison", "亲测比较方法"),
            )} for item in advantages if isinstance(item, dict)
        ]
        if len(body["advantages"]) != len(advantages):
            raise ValueError("迁移优势格式错误")
        level = draft.get("level", 2)
        if type(level) is not int or level not in (1, 2, 3, 4):
            raise ValueError("产品等级无效")
        body["level"] = level
        for key, default in (("max_start_ms", 3000), ("max_task_ms", 15000),
                             ("max_frame_ms", 100), ("max_feedback_ms", 250), ("max_heap_mb", 256)):
            value = draft.get(key, default)
            if type(value) is not int or not 1 <= value <= 60000:
                raise ValueError("性能上限须在 1 至 60000 之间")
            body[key] = value
        with self._connect(write=True) as conn:
            current = conn.execute("SELECT MAX(revision) FROM blueprint").fetchone()[0]
            if current != expected:
                raise ValueError("蓝图已有新版，请重新打开后合并修改")
            revision = (current or 0) + 1
            conn.execute("INSERT INTO blueprint VALUES (?, ?, ?)", (revision, now_iso(), _json(body)))
        return {**body, "revision": revision}

    def _build(self, conn: sqlite3.Connection, row: sqlite3.Row) -> Build:
        if not _BUILD_FILE.fullmatch(row["file"]):
            raise ValueError("产品版本的文件名无效")
        parents = conn.execute("SELECT parent FROM ancestry WHERE child=? ORDER BY rowid", (row["id"],))
        references = conn.execute("SELECT asset FROM build_reference WHERE build=? ORDER BY rowid", (row["id"],))
        artifact_path = self.artifacts / row["file"]
        artifact: Candidate | Bundle = (
            Bundle(self.root, artifact_path)
            if is_bundle_filename(row["file"])
            else Candidate(self.root, artifact_path)
        )
        return Build(row["id"], artifact, row["goal"],
                     row["kind"], row["blueprint_revision"], tuple(item[0] for item in parents),
                     row["created_at"], row["run_id"], (row["x"], row["y"]), row["confirmed_at"],
                     tuple(item[0] for item in references))

    def builds(self) -> list[Build]:
        with self._connect() as conn:
            if conn is None:
                return []
            return [self._build(conn, row) for row in conn.execute("SELECT * FROM build ORDER BY rowid DESC")]

    def get(self, build_id: str) -> Build:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone() if conn else None
            if row is None:
                raise ValueError("找不到项目中的成品版本")
            return self._build(conn, row)

    def create_build(self, data: bytes, goal: str, *, kind: str = "candidate",
                     parents: tuple[str, ...] = (), revision: int | None = None,
                     run_id: str | None = None, build_id: str | None = None,
                     references: tuple[str, ...] = ()) -> Build:
        goal = _text(goal, "版本目标", 24_000)
        build_id = build_id or uuid4().hex
        if (kind not in _KINDS or not _ID.fullmatch(build_id) or len(parents) > 8
                or len(set(parents)) != len(parents) or build_id in parents):
            raise ValueError("版本或父版本参数无效")
        with self._connect(write=True) as conn:
            if kind in ("candidate", "edit"):
                self.check_locked_html(data.decode("utf-8-sig"))
            for parent in parents:
                if conn.execute("SELECT 1 FROM build WHERE id=?", (parent,)).fetchone() is None:
                    raise ValueError(f"父版本已不存在：{parent}")
            if len(references) > 8 or len(set(references)) != len(references):
                raise ValueError("请选择最多八个参考")
            for asset in references:
                if conn.execute("SELECT 1 FROM reference_asset WHERE id=?", (asset,)).fetchone() is None:
                    raise ValueError("选中的参考已经不存在")
            if revision is not None and conn.execute(
                    "SELECT 1 FROM blueprint WHERE revision=?", (revision,)).fetchone() is None:
                raise ValueError("关联蓝图已不存在")
            self.require_space(len(data))
            self._local(self.artifacts).mkdir(exist_ok=True)
            candidate = store(self.root, self.artifacts, data)
            row = conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone()
            if row:
                previous = self._build(conn, row)
                if (previous.candidate.file != candidate.file or previous.parents != parents
                        or previous.kind != kind or previous.blueprint_revision != revision
                        or previous.goal != goal or previous.run_id != run_id
                        or previous.references != references):
                    raise ValueError("版本已登记，重试必须引用同一构建")
                return previous
            index = conn.execute("SELECT COUNT(*) FROM build").fetchone()[0]
            conn.execute("INSERT INTO build VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                         (build_id, candidate.file.name, goal, kind, revision, now_iso(), run_id,
                          36 + (index % 4) * 248, 36 + (index // 4) * 145))
            conn.executemany("INSERT INTO ancestry VALUES (?, ?)", ((build_id, parent) for parent in parents))
            conn.executemany("INSERT INTO build_reference VALUES (?, ?)", ((build_id, asset) for asset in references))
            return self._build(conn, conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone())

    def create_bundle(self, source: dict[str, bytes] | Path, goal: str, *, entry: str = "index.html",
                      kind: str = "candidate", parents: tuple[str, ...] = (),
                      revision: int | None = None, run_id: str | None = None,
                      build_id: str | None = None, references: tuple[str, ...] = (),
                      source_anchors: str = "") -> Build:
        goal = _text(goal, "版本目标", 24_000)
        build_id = build_id or uuid4().hex
        if (kind not in _KINDS or not _ID.fullmatch(build_id) or len(parents) > 8
                or len(set(parents)) != len(parents) or build_id in parents):
            raise ValueError("版本或父版本参数无效")
        with self._connect(write=True) as conn:
            for parent in parents:
                if conn.execute("SELECT 1 FROM build WHERE id=?", (parent,)).fetchone() is None:
                    raise ValueError(f"父版本已不存在：{parent}")
            if len(references) > 8 or len(set(references)) != len(references):
                raise ValueError("请选择最多八个参考")
            for asset in references:
                if conn.execute("SELECT 1 FROM reference_asset WHERE id=?", (asset,)).fetchone() is None:
                    raise ValueError("选中的参考已经不存在")
            if revision is not None and conn.execute(
                    "SELECT 1 FROM blueprint WHERE revision=?", (revision,)).fetchone() is None:
                raise ValueError("关联蓝图已不存在")
            self._local(self.artifacts).mkdir(exist_ok=True)
            bundle = store_bundle(
                self.root, self.artifacts, source,
                entry=entry, source_anchors=source_anchors,
            )
            manifest = bundle.load_manifest()
            self.require_space(int(manifest.get("total_bytes") or 0))
            if kind in ("candidate", "edit") and self.protections():
                bundle_files = {rel: data for rel, data, _mime in bundle.iter_files()}
                self.check_locked_bundle(bundle_files, entry=bundle.entry_path())
            row = conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone()
            if row:
                previous = self._build(conn, row)
                if (previous.candidate.file != bundle.file or previous.parents != parents
                        or previous.kind != kind or previous.blueprint_revision != revision
                        or previous.goal != goal or previous.run_id != run_id
                        or previous.references != references):
                    raise ValueError("版本已登记，重试必须引用同一构建")
                return previous
            index = conn.execute("SELECT COUNT(*) FROM build").fetchone()[0]
            conn.execute("INSERT INTO build VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                         (build_id, bundle.file.name, goal, kind, revision, now_iso(), run_id,
                          36 + (index % 4) * 248, 36 + (index // 4) * 145))
            conn.executemany("INSERT INTO ancestry VALUES (?, ?)", ((build_id, parent) for parent in parents))
            conn.executemany("INSERT INTO build_reference VALUES (?, ?)", ((build_id, asset) for asset in references))
            return self._build(conn, conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone())

    def move(self, build_id: str, x: int, y: int) -> None:
        self._move_item("build", build_id, x, y)

    def device_checks(self):
        with self._connect() as conn:
            if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='device_check'").fetchone():
                return []
            return [dict(row) for row in conn.execute("SELECT * FROM device_check ORDER BY rowid DESC")]

    def request_device(self, identifier, reason):
        from nexus_core.deliveries import standalone_html
        digest = sha256(standalone_html(self.get(identifier))).hexdigest()
        reason = _text(reason, "缺测原因与实际任务", 1500)
        with self._connect(write=True) as conn:
            existing = conn.execute("SELECT id FROM device_check WHERE build=? AND reason=? AND decision IS NULL",
                                    (identifier, reason)).fetchone()
            if existing:
                return existing[0]
            key = uuid4().hex
            conn.execute("INSERT INTO device_check VALUES(?,?,?,?,?,NULL,NULL)",
                         (key, identifier, digest, reason, now_iso()))
        return key

    def record_device(self, key, evidence, outcome):
        from nexus_core.deliveries import _read, _persist, standalone_html
        if outcome not in ("实测符合", "实测不符合", "取消排队"):
            raise ValueError("请选择实测结果或取消")
        raw = _read(evidence, 64 * 1024**2) if outcome != "取消排队" else None
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM device_check WHERE id=? AND decision IS NULL", (key,)).fetchone()
            if not row:
                raise ValueError("此条记录已处理")
            digest = None
            if raw:
                if sha256(standalone_html(self.get(row["build"]))).hexdigest() != row["release"]:
                    raise ValueError("版本已变化，请重新排队")
                self.require_space(len(raw))
                folder = self._local(self.directory / "evidence")
                folder.mkdir(exist_ok=True)
                digest = _persist(folder, raw)
            conn.execute("UPDATE device_check SET evidence=?,decision=? WHERE id=?",
                         (digest, outcome + " · " + now_iso(), key))

    def pins(self):
        with self._connect() as conn:
            if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='canvas_pin'").fetchone():
                return []
            return [dict(row) for row in conn.execute("SELECT * FROM canvas_pin ORDER BY rowid")]

    def pin(self, build_id, kind, target, title):
        build = self.get(build_id)
        if kind == "recording":
            valid = {p.parent.name for p in self.recordings(build_id)}
        elif kind == "decision":
            valid = {n["id"] for n in self.notes(build_id)}
        else:
            raise ValueError("不支持的画布卡片")
        if target not in valid:
            raise ValueError("此项不属于选中版本")
        with self._connect(write=True) as conn:
            count = conn.execute("SELECT COUNT(*) FROM canvas_pin WHERE build=?", (build_id,)).fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO canvas_pin VALUES(?,?,?,?,?,?,?)",
                         (uuid4().hex, build_id, kind, target, _text(title, "卡片标题", 150),
                          min(100000, build.position[0] + 32 * (count % 4)),
                          min(100000, build.position[1] + 106 + 62 * count)))
            return dict(conn.execute("SELECT * FROM canvas_pin WHERE build=? AND kind=? AND target=?",
                                     (build_id, kind, target)).fetchone())

    def unpin(self, identifier):
        with self._connect(write=True) as conn:
            conn.execute("DELETE FROM canvas_pin WHERE id=?", (identifier,))

    def move_pin(self, identifier, x, y):
        self._move_item("canvas_pin", identifier, x, y)

    def move_reference(self, asset: str, x: int, y: int) -> None:
        self._move_item("reference_asset", asset, x, y)

    def _move_item(self, table: str, item_id: str, x: int, y: int) -> None:
        if any(type(value) is not int or abs(value) > 100_000 for value in (x, y)):
            raise ValueError("画布位置超出范围")
        with self._connect(write=True) as conn:
            if conn.execute(f"UPDATE {table} SET x=?, y=? WHERE id=?", (x, y, item_id)).rowcount != 1:
                raise ValueError("画布中的成品已不存在")

    def add_reference(self, png: bytes, title: str) -> str:
        from nexus_core.deliveries import _persist

        title = _text(title, "参考图片名称", 150)
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 12 * 1024**2:
            raise ValueError("参考图片须为不超过 12 MiB 的 PNG")
        with self._connect(write=True) as conn:
            self.require_space(len(png))
            folder = self._local(self.directory / "references")
            folder.mkdir(exist_ok=True)
            digest = _persist(folder, png)
            index = conn.execute("SELECT COUNT(*) FROM reference_asset").fetchone()[0]
            asset = uuid4().hex
            conn.execute("INSERT INTO reference_asset VALUES (?, ?, ?, ?, ?)",
                         (asset, title, digest, -250 - (index % 3) * 232, 38 + (index // 3) * 190))
        return asset

    def references(self) -> list[dict]:
        with self._connect() as conn:
            if not conn:
                return []
            result = []
            for row in conn.execute("SELECT * FROM reference_asset ORDER BY rowid"):
                if not re.fullmatch(r"[0-9a-f]{64}", row["file"]):
                    raise ValueError("画布参考资源记录损坏")
                path = self._local(self.directory / "references" / row["file"])
                result.append({**dict(row), "path": path})
            return result

    def stable_id(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone() if conn else None
            return row[0] if row else None

    def stable(self) -> Candidate | None:
        build_id = self.stable_id()
        return self.get(build_id).candidate if build_id else stable_candidate(self.root)

    def notes(self, build_id: str) -> list[dict]:
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM note WHERE build=? ORDER BY rowid", (build_id,))] if conn else []

    def add_note(self, build_id: str, kind: str, body: str) -> None:
        if kind not in ("feedback", "keep", "reject", "blend", "dead_end", "reference"):
            raise ValueError("决策类型无效")
        body = _text(body, "反馈或决策", 12_000)
        with self._connect(write=True) as conn:
            if conn.execute("SELECT 1 FROM build WHERE id=?", (build_id,)).fetchone() is None:
                raise ValueError("反馈目标版本不存在")
            conn.execute("INSERT INTO note VALUES (?, ?, ?, ?, ?)", (uuid4().hex, build_id, kind, body, now_iso()))

    def queued_feedback(self, build_id):
        with self._connect() as conn:
            if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_queue'").fetchone():
                return []
            return [dict(row) for row in conn.execute(
                "SELECT * FROM feedback_queue WHERE build=? ORDER BY rowid", (build_id,))]

    def stage_feedback(self, build_id, kind, body):
        if kind not in ("feedback", "keep", "reject", "blend", "dead_end", "reference"):
            raise ValueError("反馈类型无效")
        body = _text(body, "待发送反馈", 12000)
        with self._connect(write=True) as conn:
            conn.execute("INSERT INTO feedback_queue VALUES(?,?,?,?)", (uuid4().hex, build_id, kind, body))

    def revise_feedback(self, build_id, previous, changes, *, send):
        with self._connect(write=True) as conn:
            current = [dict(row) for row in conn.execute(
                "SELECT * FROM feedback_queue WHERE build=? ORDER BY rowid", (build_id,))]
            if not current or current != previous or set(changes) != {row["id"] for row in current}:
                raise ValueError("待发送清单已更新，请重开后核对")
            if send and not any(value is not None for value in changes.values()):
                raise ValueError("没有选中反馈")
            for row in current:
                key = row["id"]
                value = changes[key]
                if value is not None:
                    body = _text(value, "反馈", 12000)
                    if send:
                        conn.execute("INSERT INTO note VALUES (?,?,?,?,?)",
                                     (key, build_id, row["kind"], body, now_iso()))
                    else:
                        conn.execute("UPDATE feedback_queue SET body=? WHERE id=?", (body, key))
                if (send and value is not None) or (not send and value is None):
                    conn.execute("DELETE FROM feedback_queue WHERE id=?", (key,))

    def protections(self) -> list[dict]:
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM protection WHERE released_at IS NULL ORDER BY rowid")] if conn else []

    def protect(self, build_id: str, component: str, mode: str, intent: str) -> None:
        from nexus_core.candidate_edits import source_fragment
        from nexus_core.source_map_bridge import resolve_source_target

        build = self.get(build_id)
        body = build.candidate.read()
        component = _text(component, "保护区域", 250)
        intent = _text(intent, "保护意图", 1500)
        if mode not in ("intent", "locked", "visual", "interaction"):
            raise ValueError("保护级别无效")
        if mode != "intent":
            if component.startswith("src:"):
                anchor = component[4:].strip()
                rel_path = anchor.split(":", 1)[0] if ":" in anchor else "index.html"
                target_body = body
                if is_bundle(build.candidate):
                    try:
                        raw_file, _mime = build.candidate.read_file(rel_path)
                    except FileNotFoundError:
                        raw_file = b""
                    target_body = raw_file.decode("utf-8-sig") if raw_file else ""
                resolved = resolve_source_target(target_body, src_anchor=anchor, rel_path=rel_path)
                if resolved["tier"] != "source_anchor":
                    raise ValueError(f"找不到源码锚点 {component}，可改用视觉批注")
            else:
                source_fragment(body, component)
        with self._connect(write=True) as conn:
            conn.execute("INSERT INTO protection VALUES (?, ?, ?, ?, ?, ?, NULL)",
                         (uuid4().hex, build_id, component, mode, intent, now_iso()))

    def revise_protection(self, protection_id: str, intent: str):
        intent = _text(intent, "保护意图", 1500)
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM protection WHERE id=? AND released_at IS NULL",
                               (protection_id,)).fetchone()
            if not row:
                raise ValueError("保护项已变更")
            stamp = now_iso()
            replacement = uuid4().hex
            conn.execute("UPDATE protection SET released_at=? WHERE id=?", (stamp,protection_id))
            conn.execute("INSERT INTO protection VALUES(?,?,?,?,?,?,NULL)",
                         (replacement,row["build"],row["component"],row["mode"],intent,stamp))
            conn.execute("INSERT INTO note VALUES(?,?,?,?,?)",
                         (uuid4().hex,row["build"],"reference",f"保护修订 {protection_id} → {replacement}",stamp))

    def release_protection(self, protection_id: str) -> None:
        with self._connect(write=True) as conn:
            if conn.execute("UPDATE protection SET released_at=? WHERE id=? AND released_at IS NULL",
                            (now_iso(), protection_id)).rowcount != 1:
                raise ValueError("该保护项已解除或不存在")

    def check_locked_html(self, body: str) -> None:
        from nexus_core.candidate_edits import component_signature
        from nexus_core.source_map_bridge import resolve_source_target

        for rule in self.protections():
            if rule["mode"] == "intent":
                continue
            source_build = self.get(rule["build"])
            source = source_build.candidate.read()
            component = rule["component"]
            if component.startswith("src:"):
                anchor = component[4:].strip()
                rel_path = anchor.split(":", 1)[0] if ":" in anchor else "index.html"
                orig = resolve_source_target(source, src_anchor=anchor, rel_path=rel_path)
                curr = resolve_source_target(body, src_anchor=anchor, rel_path=rel_path)
                if orig["tier"] != "source_anchor" or curr["tier"] != "source_anchor" or orig["fragment"] != curr["fragment"]:
                    raise ValueError(f"绝对锁定的源码组件 {component} 已改变")
                continue
            if component_signature(source, component, rule["mode"]) != component_signature(body, component, rule["mode"]):
                raise ValueError(f"绝对锁定的组件 #{component} 已改变")

    def check_locked_bundle(self, files: dict[str, bytes], entry: str = "index.html") -> None:
        """Verify all active locked protections against a candidate multi-file bundle."""
        from nexus_core.candidate_edits import component_signature
        from nexus_core.source_map_bridge import resolve_source_target

        entry_bytes = files.get(entry) or b""
        entry_html = entry_bytes.decode("utf-8-sig", errors="replace") if entry_bytes else ""
        for rule in self.protections():
            if rule["mode"] == "intent":
                continue
            source_build = self.get(rule["build"])
            component = rule["component"]
            if component.startswith("src:"):
                anchor = component[4:].strip()
                rel_path = anchor.split(":", 1)[0] if ":" in anchor else entry
                if is_bundle(source_build.candidate):
                    try:
                        orig_raw, _mime = source_build.candidate.read_file(rel_path)
                    except FileNotFoundError:
                        orig_raw = b""
                else:
                    orig_raw = source_build.candidate.read().encode("utf-8")
                orig_text = orig_raw.decode("utf-8-sig", errors="replace") if orig_raw else ""
                curr_raw = files.get(rel_path)
                curr_text = curr_raw.decode("utf-8-sig", errors="replace") if curr_raw else ""
                orig = resolve_source_target(orig_text, src_anchor=anchor, rel_path=rel_path)
                curr = resolve_source_target(curr_text, src_anchor=anchor, rel_path=rel_path)
                if orig["tier"] != "source_anchor" or curr["tier"] != "source_anchor" or orig["fragment"] != curr["fragment"]:
                    raise ValueError(f"绝对锁定的源码组件 {component} 已改变")
                continue
            source_html = source_build.candidate.read()
            if component_signature(source_html, component, rule["mode"]) != component_signature(entry_html, component, rule["mode"]):
                raise ValueError(f"绝对锁定的组件 #{component} 已改变")

    def draft(self, build_id: str) -> dict:
        with self._connect() as conn:
            if conn is None:
                return {}
            try:
                row = conn.execute("SELECT body FROM draft WHERE build=?", (build_id,)).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such table: draft" not in str(exc):
                    raise
                row = None
            return json.loads(row[0]) if row else {}

    def save_draft(self, build_id: str, draft: dict) -> None:
        data = _json(draft)
        if len(data) > 16_000:
            raise ValueError("当前版本的反馈草稿过长")
        with self._connect(write=True) as conn:
            conn.execute("INSERT INTO draft VALUES (?, ?, ?) ON CONFLICT(build) DO UPDATE SET "
                         "body=excluded.body,saved_at=excluded.saved_at", (build_id, data, now_iso()))

    def unseen(self):
        with self._connect() as conn:
            if not conn:
                return []
            where = ""
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='seen_build'").fetchone():
                where = "AND id NOT IN (SELECT build FROM seen_build)"
            return [row[0] for row in conn.execute(
                "SELECT id FROM build WHERE confirmed_at IS NULL " + where + " ORDER BY rowid DESC")]

    def mark_seen(self, identifiers):
        with self._connect(write=True) as conn:
            conn.executemany("INSERT OR IGNORE INTO seen_build VALUES (?,?)",
                             [(identifier,now_iso()) for identifier in identifiers])

    def _perf_peaks(self, conn: sqlite3.Connection, build_id: str) -> dict[str, float] | None:
        status = self._gate_status(conn, build_id)
        evidence_dir = self.directory / "evidence"
        for layer in ("hard", "experience"):
            report = status.get(layer) or {}
            attachments = report.get("attachments") or {}
            digest = attachments.get("measurements.json")
            if not digest or not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
                continue
            path = evidence_dir / str(digest)
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                rows = data.get("runs") or []
                if not rows:
                    continue
                peaks: dict[str, float] = {}
                for key in ("start_ms", "max_frame_ms", "max_heap_mb", "max_feedback_ms"):
                    vals = [float(r[key]) for r in rows if isinstance(r, dict) and isinstance(r.get(key), (int, float))]
                    if vals:
                        peaks[key] = round(max(vals), 2)
                if peaks:
                    return peaks
            except (OSError, ValueError, TypeError):
                continue
        return None

    def morning_inbox(self) -> dict:
        """Aggregate unseen builds, four-gate/perf summaries, dead-end routes, and pending decisions."""
        empty = {
            "stableId": "",
            "unseenBuilds": [],
            "deadEnds": [],
            "pendingDecisions": [],
            "summary": {"unseen": 0, "deadEnds": 0, "pending": 0},
        }
        with self._connect() as conn:
            if conn is None:
                return empty
            stable_row = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
            stable_id = stable_row["build"] if stable_row else ""
            stable_peaks = self._perf_peaks(conn, stable_id) if stable_id else None

            seen_ids = set()
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='seen_build'").fetchone():
                seen_ids = {row[0] for row in conn.execute("SELECT build FROM seen_build")}

            ancestry: dict[str, list[str]] = {}
            for edge in conn.execute("SELECT child, parent FROM ancestry"):
                ancestry.setdefault(edge["child"], []).append(edge["parent"])

            decisions: dict[str, str] = {}
            for nrow in conn.execute(
                "SELECT build, kind FROM note WHERE kind IN ('keep','reject','blend','dead_end') ORDER BY rowid"
            ):
                decisions[nrow["build"]] = nrow["kind"]

            build_rows = conn.execute(
                "SELECT id, goal, kind, blueprint_revision, created_at, x, y, confirmed_at "
                "FROM build ORDER BY rowid DESC LIMIT 32"
            ).fetchall()
            goal_by_id = {r["id"]: " ".join(r["goal"].split())[:80] for r in build_rows}

            unseen_builds: list[dict] = []
            pending_decisions: list[dict] = []
            for row in build_rows:
                bid = row["id"]
                if row["confirmed_at"]:
                    continue
                is_unseen = bid not in seen_ids
                dec = decisions.get(bid, "")
                if not is_unseen and dec in ("keep", "reject"):
                    continue
                gate_reports = self._gate_status(conn, bid)
                gates = {
                    layer: ("pass" if gate_reports[layer].get("passed") else "fail")
                    if layer in gate_reports else "missing"
                    for layer in ("hard", "experience", "quality", "improvement")
                }
                audit = self.review(bid, conn)
                audit_summary = None
                if audit:
                    reason = ""
                    try:
                        reason = str(json.loads(audit["details"]).get("reason") or "")[:240]
                    except (ValueError, TypeError):
                        reason = ""
                    audit_summary = {
                        "outcome": audit["outcome"],
                        "current": bool(audit["current"]),
                        "reason": reason,
                        "at": audit["at"],
                    }
                peaks = self._perf_peaks(conn, bid)
                perf_delta = None
                if peaks and stable_peaks:
                    perf_delta = {
                        k: round(peaks[k] - stable_peaks[k], 2)
                        for k in peaks
                        if k in stable_peaks
                    }
                entry = {
                    "id": bid,
                    "shortId": bid[:8],
                    "goal": goal_by_id[bid],
                    "kind": row["kind"],
                    "createdAt": row["created_at"],
                    "x": int(row["x"] or 0),
                    "y": int(row["y"] or 0),
                    "parents": ancestry.get(bid, []),
                    "gates": gates,
                    "audit": audit_summary,
                    "perf": peaks,
                    "perfDelta": perf_delta,
                    "decision": dec,
                    "deliverable": all(v == "pass" for v in gates.values()) and bool(
                        audit_summary and audit_summary["outcome"] == "pass" and audit_summary["current"]
                    ),
                }
                if is_unseen and len(unseen_builds) < 12:
                    unseen_builds.append(entry)
                if dec not in ("keep", "reject", "dead_end") and len(pending_decisions) < 12:
                    pending_decisions.append({
                        "kind": "candidate",
                        "buildId": bid,
                        "shortId": bid[:8],
                        "title": goal_by_id[bid],
                        "detail": (
                            f"待拍板（{'四层通过，可采纳定稿' if entry['deliverable'] else '可对比试用 / 融合 / 驳回'}）"
                        ),
                        "decision": dec,
                        "x": entry["x"],
                        "y": entry["y"],
                    })

            dead_ends: list[dict] = []
            for drow in conn.execute(
                "SELECT id, build, body, created_at FROM note WHERE kind='dead_end' ORDER BY rowid DESC LIMIT 12"
            ):
                dead_ends.append({
                    "id": drow["id"],
                    "buildId": drow["build"],
                    "shortId": drow["build"][:8],
                    "buildGoal": goal_by_id.get(drow["build"], ""),
                    "body": drow["body"],
                    "createdAt": drow["created_at"],
                })

        # 附带项目熔断挂起提醒（如有）
        breaker_file = self.root / ".nexus" / "breaker.json"
        if breaker_file.is_file():
            try:
                bdata = json.loads(breaker_file.read_text(encoding="utf-8"))
                if isinstance(bdata, dict) and bdata.get("status") == "tripped":
                    pending_decisions.insert(0, {
                        "kind": "breaker",
                        "buildId": "",
                        "shortId": "BREAKER",
                        "title": f"任务熔断挂起 · {bdata.get('task_id') or bdata.get('run_id') or ''}".strip(" ·"),
                        "detail": str(bdata.get("reason") or "连续两次验收失败已自动回滚并挂起")[:200],
                        "decision": "",
                        "x": 0,
                        "y": 0,
                    })
            except (OSError, ValueError, TypeError):
                pass

        return {
            "stableId": stable_id,
            "unseenBuilds": unseen_builds,
            "deadEnds": dead_ends,
            "pendingDecisions": pending_decisions,
            "summary": {
                "unseen": len(unseen_builds),
                "deadEnds": len(dead_ends),
                "pending": len(pending_decisions),
            },
        }

    def preferences(self):
        with self._connect() as conn:
            if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='preferences'").fetchone():
                return []
            return [dict(row) for row in conn.execute(
                "SELECT * FROM preferences WHERE retired IS NULL ORDER BY id DESC")]

    def change_preference(self, category, body, old=None):
        with self._connect(write=True) as conn:
            if old is not None and not conn.execute(
                    "UPDATE preferences SET retired=? WHERE id=? AND retired IS NULL",
                    (now_iso(), old)).rowcount:
                raise ValueError("偏好已变化，请刷新后继续")
            if body is not None:
                conn.execute("INSERT INTO preferences(category,body,at) VALUES(?,?,?)",
                             (_text(category, "适用品类", 100), _text(body, "偏好", 1200), now_iso()))

    def brief(self):
        with self._connect() as conn:
            if conn is None:
                return {}
            notes = [dict(row) for row in conn.execute(
                "SELECT kind,build,body FROM note WHERE kind IN ('reject','dead_end','keep','blend','reference') "
                "ORDER BY rowid DESC LIMIT 12")]
            drafts = []
            has_drafts = conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft'").fetchone()
            recent = conn.execute("SELECT * FROM draft WHERE datetime(saved_at)>datetime('now','-15 minutes')") if has_drafts else ()
            for row in recent:
                component = json.loads(row["body"]).get("component")
                if component:
                    drafts.append({"build": row["build"], "component": component})
            return {"手动编辑中，请避让": drafts, "历史决策和证伪": notes,
                    "用户确认的偏好": self.preferences()}

    def prompt_context(self, revision: int | None, parents: tuple[str, ...],
                       references: tuple[str, ...] = ()) -> str:
        blueprint = self.blueprint(revision) if revision is not None else None
        context = ["【交接】" + _json(self.brief())]
        if blueprint:
            context.append("【已确认蓝图与阶段验收】\n" + _json(blueprint))
        protections = self.protections()
        if protections:
            context.append("【现行保护】\n" + _json(protections))
        for parent in parents:
            build = self.get(parent)
            build.candidate.read()
            notes = self.notes(parent)
            context.append(f"【可运行父版本】\n{build.goal}\n源码：{build.candidate.file}"
                           + ("\n决策/反例：" + _json(notes) if notes else ""))
        if references:
            by_id = {asset["id"]: asset for asset in self.references()}
            for asset_id in references:
                asset = by_id.get(asset_id)
                if not asset or not asset["path"].is_file():
                    raise ValueError("任务引用的参考图片不可用")
                if sha256(asset["path"].read_bytes()).hexdigest() != asset["file"]:
                    raise ValueError("任务引用的参考图片已变化")
                context.append(f"【用户选中的参考图片】\n{asset['title']}\n文件：{asset['path']}")
        return "\n\n".join(context)

    def _gate_status(self, conn: sqlite3.Connection, build_id: str) -> dict[str, dict]:
        status = {}
        for row in conn.execute("SELECT layer, report FROM evidence WHERE build=? ORDER BY rowid", (build_id,)):
            status[row["layer"]] = json.loads(row["report"])
        return status

    def gate_status(self, build_id: str) -> dict[str, dict]:
        with self._connect() as conn:
            return self._gate_status(conn, build_id) if conn else {}

    def add_evidence(self, build_id: str, report_path: Path) -> str:
        from nexus_core.deliveries import record_evidence

        build = self.get(build_id)
        build.candidate.read()
        with self._connect(write=True) as conn:
            directory = self._local(self.directory / "evidence")
            directory.mkdir(exist_ok=True)
            stable = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
            if conn.execute("SELECT 1 FROM build WHERE id=? AND confirmed_at IS NOT NULL",
                            (build_id,)).fetchone():
                raise ValueError("已定稿版本保留原始验收，新的报告应归属独立复验版本")
            protections = [row[0] for row in conn.execute(
                "SELECT id FROM protection WHERE released_at IS NULL ORDER BY rowid")]
            report_id, report = record_evidence(
                build, report_path, directory, previous=stable[0] if stable else None,
                protections=protections, require_space=self.require_space,
                windows=bool(re.search(r"windows|win(?:32|64|10|11)|electron|桌面",
                                      (self.blueprint(build.blueprint_revision) or {}).get("platform",""), re.I)),
            )
            conn.execute("INSERT OR IGNORE INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
                         (report_id, build.id, report["layer"], report["reviewer"], _json(report), now_iso()))
        return report_id

    def deliverable(self, build_id: str) -> bool:
        with self._connect() as conn:
            if conn is None:
                return False
            build = conn.execute("SELECT kind, blueprint_revision, confirmed_at FROM build WHERE id=?",
                                 (build_id,)).fetchone()
            if (not build or build["kind"] == "prototype" or build["blueprint_revision"] is None or
                    (not build["confirmed_at"] and build["blueprint_revision"] !=
                     conn.execute("SELECT MAX(revision) FROM blueprint").fetchone()[0])):
                return False
            return self._all_gates(conn, build_id)

    def review_key(self, conn, build_id):
        reports = self._gate_status(conn, build_id)
        row = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
        rules = [r[0] for r in conn.execute("SELECT id FROM protection WHERE released_at IS NULL ORDER BY id")]
        revision = conn.execute("SELECT MAX(revision) FROM blueprint").fetchone()[0]
        return sha256(_json([build_id, revision, row[0] if row else None, rules,
                             [reports.get(layer, {}).get("report") for layer in GATES]]).encode()).hexdigest()

    def review(self, build_id, conn=None):
        if conn is None:
            with self._connect() as db:
                return self.review(build_id, db) if db else None
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='audit'").fetchone():
            return None
        row = conn.execute("SELECT * FROM audit WHERE build=? ORDER BY id DESC LIMIT 1", (build_id,)).fetchone()
        if not row:
            return None
        return {**dict(row), "current": row["signature"] == self.review_key(conn, build_id)}

    def _all_gates(self, conn: sqlite3.Connection, build_id: str) -> bool:
        from nexus_core.deliveries import release_digest, verify_evidence

        status = self._gate_status(conn, build_id)
        if not all(status.get(layer, {}).get("passed") for layer in GATES):
            return False
        build = self._build(conn, conn.execute("SELECT * FROM build WHERE id=?", (build_id,)).fetchone())
        audit = self.review(build_id, conn)
        if not audit or audit["outcome"] != "pass" or (not build.confirmed_at and not audit["current"]):
            return False
        details = json.loads(audit["details"])
        if (details.get("reports") != [status[layer]["report"] for layer in GATES]
                or not verify_evidence(self.directory / "evidence", details)):
            return False
        digest = release_digest(build)
        if any(layer.get("release_sha256") != digest for layer in status.values()):
            return False
        stable = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
        confirmed = conn.execute("SELECT confirmed_at FROM build WHERE id=?", (build_id,)).fetchone()
        if not confirmed[0] and status["improvement"]["previous"] != (stable[0] if stable else None):
            return False
        active = {row[0] for row in conn.execute("SELECT id FROM protection WHERE released_at IS NULL")}
        if not confirmed[0] and set(status["hard"]["protections"]) != active:
            return False
        return all(verify_evidence(self.directory / "evidence", report) for report in status.values())

    def confirm(self, build_id: str, *, expected_stable: str | None) -> None:
        build = self.get(build_id)
        build.candidate.read()
        with self._connect(write=True) as conn:
            actual = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
            if (actual[0] if actual else None) != expected_stable:
                raise ValueError("稳定版已更新，请重新对比后再定稿")
            blueprint = conn.execute("SELECT MAX(revision) FROM blueprint").fetchone()[0]
            if build.blueprint_revision is None or build.blueprint_revision != blueprint:
                raise ValueError("请先按当前蓝图生成并验收一个版本")
            if build.kind == "prototype" or not self._all_gates(conn, build_id):
                raise ValueError("定稿需要四层验收全部通过，隔离原型须先制作正式候选")
            self._set_stable(conn, expected_stable, build_id, "confirm")
            core = self.blueprint(blueprint)["core"]
            conn.execute("INSERT INTO protection VALUES (?,?,?,?,?,?,NULL)",
                         (uuid4().hex, build_id, "定稿核心体验", "intent", core, now_iso()))
            conn.execute("UPDATE build SET confirmed_at=? WHERE id=?", (now_iso(), build_id))

    @staticmethod
    def _set_stable(conn, previous, build_id: str, reason: str) -> None:
        conn.execute("INSERT INTO current_stable VALUES (1, ?) ON CONFLICT(slot) DO UPDATE SET build=excluded.build",
                     (build_id,))
        conn.execute("INSERT INTO stability_history(previous,current,reason,at) VALUES (?,?,?,?)",
                     (previous, build_id, reason, now_iso()))

    def restore_stable(self, build_id: str, *, expected_stable: str | None) -> None:
        build = self.get(build_id)
        self.check_locked_html(build.candidate.read())
        with self._connect(write=True) as conn:
            actual = conn.execute("SELECT build FROM current_stable WHERE slot=1").fetchone()
            if not actual or actual[0] != expected_stable:
                raise ValueError("稳定版已更新，请重新打开版本对比")
            if not build.confirmed_at:
                raise ValueError("回退目标必须是已由用户亲测确认的版本")
            self._set_stable(conn, expected_stable, build_id, "restore")

    def publications(self, build_id: str) -> list[dict]:
        with self._connect() as conn:
            if not conn:
                return []
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='publication_scope'").fetchone():
                return [{**dict(row), "action": "历史发布", "revoked": None} for row in conn.execute(
                    "SELECT * FROM publication WHERE build=? ORDER BY rowid DESC", (build_id,))]
            return [dict(row) for row in conn.execute(
                "SELECT p.*,COALESCE(s.action,'历史发布') action,s.revoked FROM publication p "
                "LEFT JOIN publication_scope s ON s.approval=p.id WHERE p.build=? ORDER BY p.rowid DESC",
                (build_id,))]

    def revoke_publication(self, build_id, identifier):
        with self._connect(write=True) as conn:
            if not conn.execute("SELECT 1 FROM publication WHERE id=? AND build=? AND completed IS NULL",
                                (identifier, build_id)).fetchone():
                raise ValueError("没有可撤销的待执行授权")
            conn.execute("INSERT OR IGNORE INTO publication_scope VALUES(?,'历史发布',NULL)", (identifier,))
            if not conn.execute("UPDATE publication_scope SET revoked=? WHERE approval=? AND revoked IS NULL",
                                (now_iso(), identifier)).rowcount:
                raise ValueError("此项已撤回")

    def approve_publication(self, build_id: str, channel: str, destination: str, *, action="公开发行") -> str:
        from nexus_core.deliveries import standalone_html

        if action not in EXTERNAL_ACTIONS:
            raise ValueError("请分别指定外部动作")
        channel = _text(channel, "发布渠道", 120)
        destination = _text(destination, "发布位置或版本号", 800)
        build = self.get(build_id)
        if not build.confirmed_at:
            raise ValueError("请先亲测确认这个构建")
        digest = sha256(standalone_html(build)).hexdigest()
        with self._connect(write=True) as conn:
            if not self._all_gates(conn, build_id):
                raise ValueError("当前独立交付证据不完整")
            identifier = uuid4().hex
            conn.execute("INSERT INTO publication VALUES (?,?,?,?,?,?,NULL,NULL)",
                         (identifier, build_id, channel, destination, digest, now_iso()))
            conn.execute("INSERT INTO publication_scope VALUES(?,?,NULL)", (identifier, action))
        return identifier

    def record_publication(self, build_id: str, file: Path) -> None:
        from nexus_core.deliveries import _persist, _read

        raw = _read(Path(file), 256 * 1024)
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict) or data.get("schema") != 1 or data.get("status") != "succeeded":
            raise ValueError("回执必须明确记录发布成功")
        identifier = data.get("approval")
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise ValueError("回执缺少对应的授权编号")
        _text(data.get("result"), "可回查的发布结果", 1500)
        with self._connect(write=True) as conn:
            approved = conn.execute("SELECT * FROM publication WHERE build=? AND id=?",
                                    (build_id, identifier)).fetchone()
            if not approved:
                raise ValueError("找不到该构建对这个外部动作的授权")
            scope = conn.execute("SELECT * FROM publication_scope WHERE approval=?", (identifier,)).fetchone()
            if scope and (scope["revoked"] or data.get("action") != scope["action"]):
                raise ValueError("授权已撤回或回执动作不一致")
            if not scope and data.get("action") is not None:
                raise ValueError("历史发布授权不能转用于新动作")
            if any(data.get(key) != approved[key] for key in ("channel", "destination", "release_sha256")):
                raise ValueError("发布回执与原授权的渠道、位置或构建不一致")
            digest = sha256(raw).hexdigest()
            if approved["receipt"] == digest:
                return
            if approved["completed"]:
                raise ValueError("该授权已有回执")
            self.require_space(len(raw))
            directory = self._local(self.directory / "publications")
            directory.mkdir(exist_ok=True)
            stored = _persist(directory, raw)
            conn.execute("UPDATE publication SET completed=?,receipt=? WHERE id=?",
                         (now_iso(), stored, identifier))
