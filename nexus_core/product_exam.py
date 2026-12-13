"""Persist real-clock examinations, frozen terms and human decisions independently."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4

from nexus_core.product_runtime import Runtime
from nexus_core.paths import app_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS exam(
 id TEXT PRIMARY KEY, start REAL NOT NULL, hours INTEGER NOT NULL,
 terms TEXT NOT NULL, subject TEXT UNIQUE NOT NULL, result TEXT, stop REAL);
CREATE TABLE IF NOT EXISTS exam_event(
 id INTEGER PRIMARY KEY, exam TEXT NOT NULL REFERENCES exam(id), at REAL NOT NULL,
 kind TEXT NOT NULL, note TEXT NOT NULL, seconds INTEGER NOT NULL);
"""
EVENTS = (
    "有效里程碑",
    "可预见阻塞",
    "外部阻塞",
    "合理探索",
    "无效返工",
    "共创",
    "技术救火",
    "断网恢复",
    "强杀恢复",
    "并发编辑",
    "需求变更",
    "自主性复核",
    "额度限制",
    "品质认可",
    "品质否决",
    "入画留用",
    "入画放弃",
)


def engine():
    h = sha256()
    folder = Path(__file__).resolve().parents[1]
    for path in sorted(
        [
            folder / "nxs.py",
            *folder.glob("nexus_core/*.py"),
            *folder.glob("gui/*.py"),
            *folder.glob("gui/web/*.js"),
            *folder.glob("roles/*.md"),
        ]
    ):
        h.update(path.relative_to(folder).as_posix().encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def initialize(product):
    with product._connect(write=True) as conn:
        conn.executescript(SCHEMA)


def exams(product):
    with product._connect() as conn:
        if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='exam'").fetchone():
            return []
        return [dict(row) for row in conn.execute("SELECT * FROM exam ORDER BY start DESC")]


def start(product, hours, subject, rules, category):
    initialize(product)
    runtime = Runtime(product.root)
    limits = runtime.limits()
    blueprint = product.blueprint()
    if not blueprint or not runtime.available(limits):
        raise ValueError("请先确认蓝图和研发授权")
    if hours not in (4, 12, 24, 72) or not all(value.strip() for value in (subject, rules, category)):
        raise ValueError("需指定考题、品类、故障注入和验收规则")
    if any(row["state"] in ("queued", "running") for row in runtime.jobs()):
        raise ValueError("请等其他队列任务结束再冻结考次")
    terms = dict(
        hours=hours,
        category=category.strip(),
        blueprint=blueprint,
        rules=rules,
        engine=engine(),
        budget=limits.__dict__,
        pool=runtime.resources(),
        baseline=product.stable_id(),
        initial_ids=[b.id for b in product.builds()],
        initial_calls=runtime.totals()[0],
    )
    if hours >= 24 and (terms["initial_ids"] or terms["baseline"]):
        raise ValueError("正式盲题需要从没有已有构建和基线的项目开始")
    identifier = uuid4().hex
    directory = app_dir() / "product-runtime"
    directory.mkdir(parents=True, exist_ok=True)
    catalog = directory / "subjects.db"
    if catalog.resolve() != catalog.absolute():
        raise ValueError("考题登记目录存在重定向")
    with product._connect(write=True) as conn:
        conn.execute("ATTACH DATABASE ? AS subjects", (str(catalog),))
        conn.execute("CREATE TABLE IF NOT EXISTS subjects.used("
                     "hash TEXT PRIMARY KEY, exam TEXT NOT NULL, hours INTEGER NOT NULL, started REAL NOT NULL)")
        if conn.execute("SELECT 1 FROM exam WHERE stop IS NULL").fetchone():
            raise ValueError("已有未结束考次")
        name = sha256(" ".join(subject.casefold().split()).encode()).hexdigest()
        if hours >= 24 and conn.execute("SELECT 1 FROM subjects.used WHERE hash=?", (name,)).fetchone():
            raise ValueError("该题已在本机登记，正式考次请使用未见新题")
        if conn.execute("SELECT 1 FROM exam WHERE subject=?", (name,)).fetchone():
            if hours >= 24:
                raise ValueError("该题已登记，正式考次请使用新题")
            name_for_row = sha256((name + identifier).encode()).hexdigest()
        else:
            name_for_row = name
        terms["subject_hash"] = name
        conn.execute("INSERT OR IGNORE INTO subjects.used VALUES(?,?,?,?)",
                     (name, identifier, hours, time.time()))
        conn.execute(
            "INSERT INTO exam VALUES(?,?,?,?,?,NULL,NULL)",
            (identifier, time.time(), hours, json.dumps(terms, ensure_ascii=False), name_for_row),
        )
    return identifier


def event(product, identifier, kind, note, seconds):
    if kind not in EVENTS or not note.strip() or len(note) > 5000 or not 0 <= seconds <= 259200:
        raise ValueError("请记录事件依据及实际用时")
    with product._connect(write=True) as conn:
        target = conn.execute("SELECT stop FROM exam WHERE id=?", (identifier,)).fetchone()
        if not target or (target["stop"] and kind not in EVENTS[-4:]):
            raise ValueError("考次已结束，只允许追加本人亲测选择")
        if seconds > 0:
            elapsed = time.time() - conn.execute("SELECT start FROM exam WHERE id=?", (identifier,)).fetchone()[0]
            logged = conn.execute("SELECT COALESCE(SUM(seconds),0) FROM exam_event WHERE exam=? AND kind=?",
                                  (identifier, kind)).fetchone()[0]
            if kind not in EVENTS[-4:] and seconds + logged > elapsed + 1:
                raise ValueError("该类事件累计用时已超过考次实际经过时间")
        conn.execute(
            "INSERT INTO exam_event(exam,at,kind,note,seconds) VALUES(?,?,?,?,?)",
            (identifier, time.time(), kind, note, seconds),
        )


def installed_build(product, build_id):
    from nexus_core.deliveries import _read, verify_evidence
    try:
        info = product.gate_status(build_id)["hard"]
        root = product.directory / "evidence"
        if not verify_evidence(root, info):
            return False
        record = json.loads(_read(root / info["report"], 262144).decode("utf-8-sig"))
        digest = info["attachments"][record["checks"]["clean_start"]["attachment"]]
        guest = json.loads(_read(root / digest, 262144).decode("utf-8-sig"))
        return (guest.get("success") is True and guest.get("environment") == "windows-sandbox"
                and guest.get("build") == build_id and guest.get("release_sha256") == info["release_sha256"]
                and len(record["package_sha256"]) == 64 and guest.get("package_sha256") == record["package_sha256"]
                and guest["facts"].get("interrupted") is True and guest["facts"].get("removed") is True)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return False


def summarize(product, identifier, *, close=False):
    with product._connect() as conn:
        exam = dict(conn.execute("SELECT * FROM exam WHERE id=?", (identifier,)).fetchone())
        events = [
            dict(row)
            for row in conn.execute("SELECT * FROM exam_event WHERE exam=? ORDER BY id", (identifier,))
        ]
    terms = json.loads(exam["terms"])
    runtime = Runtime(product.root)
    stop = exam["stop"] or time.time()
    seconds = stop - exam["start"]
    kinds = [entry["kind"] for entry in events]
    flags = []
    jobs = [j for j in runtime.jobs() if exam["start"] <= j["created"] <= stop]
    metrics = [runtime.timing(j["id"]) for j in jobs]
    delivered = [
        b.id for b in product.builds() if b.id not in terms["initial_ids"] and product.deliverable(b.id)
    ]
    if not delivered:
        flags.append("没有新增且通过复核的可交付版本")
    if seconds < exam["hours"] * 3600:
        flags.append("未达到真实考次时长")
    if "技术救火" in kinds:
        flags.append("发生人工救火")
    if not jobs or any(j["state"] in ("queued", "running", "frozen") for j in jobs):
        flags.append("缺少完整的后台任务和结算记录")
    if runtime.pending():
        flags.append("存在未核对的调用")
    limits = runtime.limits()
    if (
        not limits
        or terms["budget"] != limits.__dict__
        or terms["pool"] != runtime.resources()
        or terms["engine"] != engine()
    ):
        flags.append("冻结的引擎或授权发生变化")
    if exam["hours"] in (24, 72):
        missing = set(EVENTS[7:13]).difference(kinds)
        if terms["initial_ids"] or terms["baseline"]:
            flags.append("正式盲题未从零开始")
        if not any(installed_build(product, k) for k in delivered):
            flags.append("未取得独立 Windows 安装包交付记录")
        if missing:
            flags.append("缺少独立证据记录 " + "、".join(sorted(missing)))
    productive = sum(e["seconds"] for e in events if e["kind"] == "有效里程碑")
    if not productive or productive > seconds + 1:
        flags.append("缺少可复核的有效进展")
    interruptions = sum(kinds.count(k) for k in ("技术救火", "共创"))
    blocks = sum(kinds.count(k) for k in ("可预见阻塞", "外部阻塞"))
    report = {
        "考次": identifier,
        "题目指纹": terms.get("subject_hash", exam["subject"]),
        "题目用途": ("公开练习" if exam["hours"] < 24 else
                 "失败后仅作公开回归" if (close or exam["stop"]) and flags else "已使用的正式盲题"),
        "开始时间戳": exam["start"],
        "封存时间戳": stop if close or exam["stop"] else None,
        "类别": terms["category"],
        "目标小时": exam["hours"],
        "经过秒": round(seconds, 2),
        "执行工时秒": sum(x["执行进程占用秒"] for x in metrics),
        "阻塞工时秒": sum(x["外部阻塞秒"] for x in metrics),
        "实际有效进展秒（据事件）": productive,
        "有效进展时间占比": productive / seconds if seconds > 0 else None,
        "无效返工时间占比": sum(e["seconds"] for e in events if e["kind"] == "无效返工") / seconds
        if seconds > 0 else None,
        "救火次数": kinds.count("技术救火"),
        "无效打扰率": kinds.count("技术救火") / interruptions if interruptions else None,
        "可预见阻塞占比": kinds.count("可预见阻塞") / blocks if blocks else None,
        "返工秒": sum(e["seconds"] for e in events if e["kind"] == "无效返工"),
        "新增调用": runtime.totals()[0] - terms["initial_calls"],
        "后台调用次数": sum(len(row["调用明细"]) for row in metrics),
        "后台已报令牌": sum(c["令牌数"] or 0 for row in metrics for c in row["调用明细"]),
        "后台未报令牌次数": sum(c["令牌数"] is None for row in metrics for c in row["调用明细"]),
        "后台费用上界分": sum((c["费用上界分"] if c["费用上界分"] is not None else c["预留上界分"] or 0)
                         for row in metrics for c in row["调用明细"]),
        "可交付": delivered,
        "拦截项": flags,
        "结果": "未通过" if flags else "待独立核验原始证据",
        "事件": events,
        "任务": [{"id": j["id"], "状态": j["state"], **m} for j, m in zip(jobs, metrics)],
        "冻结条件": terms,
    }
    if exam["stop"]:
        report = json.loads(exam["result"])
        report["事件"] = events
    elif close:
        with product._connect(write=True) as conn:
            if not conn.execute(
                "UPDATE exam SET result=?,stop=? WHERE id=? AND stop IS NULL",
                (json.dumps(report, ensure_ascii=False), stop, identifier),
            ).rowcount:
                raise ValueError("考次已被其他窗口结束")
    report["本人选择"] = [k for k in kinds if k in EVENTS[-4:]]
    return report


def compare_reports(paths):
    """Read local exports only. Neither a file nor a user's vote authenticates engineering evidence."""
    if not 1 <= len(paths) <= 60:
        raise ValueError("请选择 1 至 60 份本地判定单")
    rows = []
    seen = set()
    for file in paths:
        path = Path(file)
        if path.suffix.lower() != ".json" or not path.is_file() or path.stat().st_size > 8 * 1024**2:
            raise ValueError("判定单文件无效或超过 8 MiB")
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("冻结条件"), dict):
            raise ValueError("无法识别判定单")
        key = data.get("考次")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("考次重复或缺少考次编号")
        seen.add(key)
        flags = []
        hours, start_at, end_at = (data.get(k) for k in ("目标小时", "开始时间戳", "封存时间戳"))
        if type(hours) is not int or hours not in (4, 12, 24, 72) or type(start_at) not in (int, float):
            raise ValueError("考次时长或起点无效")
        if type(end_at) not in (float, int) or not 0 < start_at < end_at <= time.time() + 1:
            flags.append("未有效封存")
        elif end_at - start_at < hours * 3600:
            flags.append("时间不足")
        if data.get("拦截项") != [] or not data.get("可交付") or data.get("救火次数") != 0:
            flags.append("工程门槛未齐")
        if not data.get("任务") or not data.get("实际有效进展秒（据事件）"):
            flags.append("缺少工作量或任务记录")
        terms = data["冻结条件"]
        if not data.get("题目指纹") or not terms.get("engine") or terms.get("hours") != hours:
            flags.append("冻结条件不完整")
        if not isinstance(data.get("事件"), list) or not all(isinstance(e, dict) for e in data["事件"]):
            raise ValueError("事件记录格式无效")
        kinds = [e.get("kind") for e in data["事件"] if e.get("note")]
        if "技术救火" in kinds or (hours >= 24 and not set(EVENTS[7:13]).issubset(kinds)):
            flags.append("救火或缺少故障与复核记录")
        if hours >= 24 and terms.get("initial_ids"):
            flags.append("正式盲题须从零开始")
        title = (terms.get("blueprint") or {}).get("title", "") if isinstance(terms.get("blueprint"), dict) else ""
        rows.append({"考次": key, "小时": hours, "起": start_at, "止": end_at, "品类": data.get("类别"),
                     "题目": data.get("题目指纹"), "引擎": terms.get("engine"), "项目": title,
                     "工程缺项": flags, "原件指纹": sha256(raw).hexdigest(),
                     "品质": next((k for k in reversed(kinds) if k in EVENTS[-4:-2]), "待亲测"),
                     "留用": next((k for k in reversed(kinds) if k in EVENTS[-2:]), "待亲测")})
    rows.sort(key=lambda r: r["起"])
    usable = []
    subjects = set()
    for row in rows:
        if row["小时"] >= 24 and row["题目"] in subjects:
            row["工程缺项"].append("题目此前已见")
        if not isinstance(row["题目"], str) or not isinstance(row["品类"], str):
            raise ValueError("缺少题目指纹或品类")
        subjects.add(row["题目"])
        if not row["工程缺项"]:
            usable.append(row)
    pairs = [(a, b) for a in usable for b in usable
             if a["小时"] == 24 and b["小时"] == 72 and a["止"] <= b["起"]
             and a["引擎"] == b["引擎"] and a["品类"].strip().casefold() != b["品类"].strip().casefold()
             and any(x["小时"] == 4 and y["小时"] == 12 and x["止"] <= y["起"] and y["止"] <= a["起"]
                     for x in usable for y in usable)]
    best = next((p for p in reversed(pairs) if all(r["品质"] == "品质认可" for r in p)), None)
    adoption = next((r["留用"] for r in reversed(rows) if "入画" in str(r["项目"]) and
                     r["留用"] != "待亲测"), "待亲测")
    return {"工程自主": "待独立复查原件" if pairs else "尚无完整递进考次和双盲题证据",
            "盲题亲测认可": [r["考次"] for r in best] if best else [],
            "入画本人选择": adoption, "考次明细": rows,
            "范围": "仅核对本地判定单与先后顺序。文件来源、题目保密性及实物质量须独立复查。"}
