"""Durable product queue and admission controls for metered model calls."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from uuid import uuid4

from datetime import datetime
from nexus_core.paths import CST, app_dir, now_iso
from nexus_core.product import BuildRequest

_SCHEMA = """
CREATE TABLE IF NOT EXISTS policy (
    slot INTEGER PRIMARY KEY CHECK (slot = 1), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, prompt TEXT NOT NULL, lane TEXT NOT NULL, expiry REAL NOT NULL,
    state TEXT NOT NULL, owner INTEGER, run_id TEXT, created REAL NOT NULL,
    started REAL, finished REAL, detail TEXT NOT NULL DEFAULT '',
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS forecast (
 job TEXT PRIMARY KEY REFERENCES jobs(id), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shell_group (
 job TEXT PRIMARY KEY REFERENCES jobs(id), first_job TEXT NOT NULL REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS grant_snapshot (
 job TEXT PRIMARY KEY REFERENCES jobs(id), terms TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_plans (
    job TEXT PRIMARY KEY REFERENCES jobs(id), plan TEXT NOT NULL, target TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_output (
 job TEXT PRIMARY KEY REFERENCES jobs(id), directory TEXT NOT NULL,
 windows TEXT, receipt TEXT, completed REAL
);
CREATE TABLE IF NOT EXISTS offline_stage (
 job TEXT PRIMARY KEY REFERENCES jobs(id), build TEXT NOT NULL, body TEXT NOT NULL,
 resumes INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS resources (
    slot INTEGER PRIMARY KEY CHECK(slot=1), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS charges (
    ticket TEXT PRIMARY KEY REFERENCES calls(id), task TEXT NOT NULL, purpose TEXT NOT NULL,
    ceiling INTEGER NOT NULL, billed INTEGER, tokens INTEGER, elapsed REAL, retry_after REAL
);
CREATE TABLE IF NOT EXISTS reconciliation (
    ticket TEXT PRIMARY KEY REFERENCES calls(id), at REAL NOT NULL, receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pauses (
    job TEXT NOT NULL REFERENCES jobs(id), start REAL NOT NULL, stop REAL, reason TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS close_job_wait AFTER UPDATE OF finished ON jobs
WHEN NEW.finished IS NOT NULL AND OLD.finished IS NULL
BEGIN
    UPDATE pauses SET stop=NEW.finished WHERE job=NEW.id AND stop IS NULL;
END;
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY, job TEXT, engine TEXT NOT NULL, lane TEXT NOT NULL,
    day TEXT NOT NULL, reserved REAL NOT NULL, settled REAL, outcome TEXT NOT NULL,
    owner INTEGER NOT NULL,
    FOREIGN KEY(job) REFERENCES jobs(id)
);
"""
_CASH_ENV = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY")


class AdmissionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Limits:
    subscription_assured: bool
    paused: bool
    per_task: int
    per_day: int
    total: int
    exploration: int
    min_free_mb: int
    artifact_cap_mb: int = 2048

    def validate(self):
        if type(self.subscription_assured) is not bool or type(self.paused) is not bool:
            raise ValueError("授权状态格式错误")
        numbers = (self.per_task, self.per_day, self.total, self.exploration,
                   self.min_free_mb, self.artifact_cap_mb)
        if any(type(number) is not int or number < 0 or number > 1_000_000 for number in numbers):
            raise ValueError("额度参数超出范围")
        if not self.per_task or self.per_task > self.per_day or self.per_day > self.total:
            raise ValueError("调用次数上限应满足 1 ≤ 单任务 ≤ 每日 ≤ 项目")
        if self.artifact_cap_mb < 32:
            raise ValueError("请给成品与证据至少保留 32 MiB 的项目配额")


class Runtime:
    def _now(self):
        return time.time()

    def _today(self):
        return datetime.fromtimestamp(self._now(), CST).date().isoformat()

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.db = app_dir() / "product-runtime" / (sha256(os.fsencode(os.path.normcase(self.root))).hexdigest()
                                                   + ".db")

    @contextmanager
    def _connect(self, *, write=False):
        if write:
            self.db.parent.mkdir(parents=True, exist_ok=True)
        elif not self.db.is_file():
            yield None
            return
        with closing(sqlite3.connect(self.db, timeout=3.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.executescript(_SCHEMA)
                conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn

    @staticmethod
    def _config(conn) -> Limits | None:
        row = conn.execute("SELECT body FROM policy WHERE slot=1").fetchone() if conn else None
        if not row:
            return None
        limits = Limits(**json.loads(row[0]))
        limits.validate()
        return limits

    def limits(self) -> Limits | None:
        with self._connect() as conn:
            return self._config(conn)

    def configure(self, limits: Limits) -> None:
        limits.validate()
        with self._connect(write=True) as conn:
            conn.execute("INSERT INTO policy VALUES (1, ?) ON CONFLICT(slot) DO UPDATE SET body=excluded.body",
                         (json.dumps(limits.__dict__),))

    def jobs(self) -> list[dict]:
        with self._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM jobs ORDER BY created DESC")] if conn else []

    def totals(self) -> tuple[int, int, int]:
        with self._connect() as conn:
            if conn is None:
                return 0, 0, 0
            row = conn.execute("SELECT COUNT(*), COUNT(CASE WHEN day=? THEN 1 END), "
                               "COUNT(CASE WHEN lane='exploration' THEN 1 END) FROM calls",
                               (self._today(),)).fetchone()
            return tuple(row)

    def resources(self, conn=None):
        if conn is None:
            with self._connect() as db:
                return self.resources(db) if db else {}
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='resources'").fetchone():
            return {}
        row = conn.execute("SELECT body FROM resources WHERE slot=1").fetchone()
        return json.loads(row[0]) if row else {}

    def save_resources(self, config):
        from nexus_core.model_pool import validate
        validate(config)
        with self._connect(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO resources VALUES (1, ?)", (json.dumps(config),))

    def available(self, config):
        if not config or config.paused:
            return False
        from nexus_core.model_pool import routes
        return bool(config.subscription_assured or routes(self, "code"))

    def _terms(self, conn):
        config = self._config(conn)
        if not config:
            return ""
        limits = dict(config.__dict__)
        limits.pop("paused")
        return sha256(json.dumps([limits, self.resources(conn)], sort_keys=True).encode()).hexdigest()

    def forecast(self, product, request, plan, windows):
        from importlib.util import find_spec
        config = self.limits()
        if not self.available(config):
            raise AdmissionError("尚无可用的授权渠道")
        current = product.blueprint()
        if not current or current["revision"] != request.revision:
            raise AdmissionError("蓝图已变化，请按新版提交")
        total, daily, explored = self.totals()
        reserve = self.resources().get("review_reserve", 0)
        remaining = min(config.per_day - daily, config.total - total - reserve)
        if request.kind == "prototype":
            remaining = min(remaining, config.exploration - explored)
        if remaining <= 0:
            raise AdmissionError("额度不足以生成本次候选，已保留验收额度")
        if plan == "auto":
            from nexus_core.model_pool import routes
            if not routes(self, "plan"):
                raise AdmissionError("自动实操需要已授权的规划渠道")
            if min(remaining, config.per_task) < 3:
                raise AdmissionError("自动实操至少需要规划、提案复核和编码三次调用额度")
        if plan and find_spec("playwright") is None:
            raise AdmissionError("缺少实操运行时，无法随任务执行操作计划")
        if windows:
            from nexus_core.windows_delivery import _verify_runtime
            _verify_runtime(Path(windows["path"]), windows["sha256"].lower())
        product.require_space(1024**2)
        for parent in request.parents:
            product.get(parent).candidate.read()
        brief = product.brief()
        risks = []
        if brief.get("手动编辑中，请避让"):
            risks.append("有并行手动编辑，保留独立分支并在合入前对比")
        if self.pending():
            risks.append("存在尚未核对的调用，相关渠道可能受限")
        if len({n["build"] for n in brief.get("历史决策和证伪", []) if n["kind"] == "reject"}) >= 2:
            risks.append("近期已有多个否决，可改用待体验面板的多方向探索")
        if min(remaining, config.per_task) < (3 if plan else 2):
            risks.append("可用次数有限，可能无法完成全部返工")
        return {"蓝图版本": request.revision, "依赖版本": list(request.parents),
                "目标": "安装包" if windows else "体验包" if plan else "候选",
                "预计最多调用": min(remaining, config.per_task), "提醒": risks,
                "检查时间": now_iso(), "主线": product.stable_id()}

    def enqueue(self, prompt: str, *, hours: int, plan=None, target=None, windows=None, forecast=None) -> str:
        return self.enqueue_batch([prompt], hours=hours, plan=plan, target=target, windows=windows, forecast=forecast)[0]

    def enqueue_batch(self, prompts, *, hours: int, plan=None, target=None, windows=None, forecast=None):
        requests = [BuildRequest.parse(prompt) for prompt in prompts]
        if not 1 <= len(requests) <= 3 or not all(requests) or type(hours) is not int or not 1 <= hours <= 72:
            raise ValueError("离线授权只支持产品候选任务，时长为 1 至 72 小时")
        limits = self.limits()
        if not self.available(limits):
            raise AdmissionError("请先保存可用的订阅授权及额度")
        now = self._now()
        ids = [uuid4().hex for _ in requests]
        with self._connect(write=True) as conn:
            conn.executemany("INSERT INTO jobs (id,prompt,lane,expiry,state,created) VALUES (?,?,?,?,?,?)",
                [(job, prompt, "exploration" if request.kind == "prototype" else "main",
                  now + hours * 3600, "queued", now) for job, prompt, request in zip(ids, prompts, requests)])
            if forecast:
                conn.executemany("INSERT INTO forecast VALUES(?,?)",
                                 [(job, json.dumps(forecast, ensure_ascii=False)) for job in ids])
            if len(ids) > 1 and all(r.kind == "prototype" for r in requests):
                conn.executemany("INSERT INTO shell_group VALUES(?,?)", [(job, ids[0]) for job in ids])
            terms = self._terms(conn)
            conn.executemany("INSERT INTO grant_snapshot VALUES (?,?)", [(job,terms) for job in ids])
            if plan is not None:
                from nexus_core.web_validation import _plan
                destination = Path(target).resolve()
                if not destination.is_dir() or destination.is_relative_to(self.root / ".nexus"):
                    raise ValueError("请选择档案外的成品输出目录")
                frozen = {"automatic": True} if plan == "auto" else _plan(Path(plan))
                conn.executemany("INSERT INTO job_plans VALUES(?,?,?)",
                                 [(job,json.dumps(frozen,ensure_ascii=False),str(destination)) for job in ids])
                conn.executemany("INSERT INTO job_output(job,directory,windows) VALUES(?,?,?)",
                                 [(job,str(destination/("offline-"+job)),json.dumps(windows) if windows else None)
                                  for job in ids])
        return ids

    def shell_group(self, job):
        with self._connect() as conn:
            if not conn or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='shell_group'").fetchone():
                return None
            row = conn.execute("SELECT jobs.id,jobs.run_id,jobs.state FROM shell_group "
                               "JOIN jobs ON jobs.id=first_job WHERE job=?", (job,)).fetchone()
            return dict(row) if row else None

    def _check_local_work(self, conn, job, owner, build):
        limits = self._config(conn)
        if not limits or limits.paused:
            raise AdmissionError("项目暂停，不能继续本地验收")
        active = conn.execute(
            "SELECT 1 FROM jobs j JOIN grant_snapshot g ON g.job=j.id JOIN job_output o ON o.job=j.id "
            "WHERE j.id=? AND j.owner=? AND j.run_id=? AND j.state='running' AND j.revoked=0 "
            "AND j.expiry>? AND g.terms=? AND o.receipt IS NULL",
            (job, owner, build, self._now(), self._terms(conn))).fetchone()
        if not active:
            raise AdmissionError("任务授权、候选或运行进程已变化，停止本地验收")
        if conn.execute("SELECT 1 FROM calls WHERE job=? AND outcome IN ('unknown','reserved')",
                        (job,)).fetchone():
            raise AdmissionError("模型调用状态未核对，不能继续本地验收")

    def save_stage(self, job, stage):
        with self._connect(write=True) as conn:
            self._check_local_work(conn, job, os.getpid(), stage["build"])
            conn.execute("INSERT INTO offline_stage(job,build,body) VALUES(?,?,?) "
                         "ON CONFLICT(job) DO UPDATE SET build=excluded.build,body=excluded.body",
                         (job, stage["build"], json.dumps(stage, ensure_ascii=False)))

    def resume_stage(self, job):
        from nexus_core.lock_manager import pid_alive

        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM offline_stage WHERE job=? AND build=?",
                               (job["id"], job["run_id"])).fetchone()
            if not row or pid_alive(job["owner"]):
                return None
            self._check_local_work(conn, job["id"], job["owner"], job["run_id"])
            if row["resumes"] >= 2:
                raise AdmissionError("本地验收已连续中断两次，保留检查点等待核对")
            stage = json.loads(row["body"])
            if not isinstance(stage, dict) or stage.get("build") != job["run_id"]:
                raise AdmissionError("恢复点与任务不匹配")
            conn.execute("UPDATE pauses SET stop=? WHERE job=? AND stop IS NULL", (self._now(), job["id"]))
            conn.execute("UPDATE jobs SET owner=?,detail=? WHERE id=? AND owner=?",
                         (os.getpid(), "从已保存候选恢复本地验收，不再调用模型", job["id"], job["owner"]))
            conn.execute("UPDATE offline_stage SET resumes=resumes+1 WHERE job=?", (job["id"],))
            return stage

    def record_output(self, job, receipt):
        with self._connect(write=True) as conn:
            self._check_local_work(conn, job, os.getpid(), receipt["build"])
            if not conn.execute("UPDATE job_output SET receipt=?,completed=? WHERE job=? AND receipt IS NULL "
                                "AND EXISTS(SELECT 1 FROM jobs WHERE id=? AND state='running' "
                                "AND owner=? AND expiry>? AND revoked=0)",
                                (json.dumps(receipt),self._now(),job,job,os.getpid(),self._now())).rowcount:
                raise AdmissionError("产物已保存，任务授权已失效或已有回执")

    def plan(self, job):
        with self._connect() as conn:
            if not conn or not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_plans'").fetchone():
                return None
            row = conn.execute("SELECT p.*,o.directory,o.windows,o.receipt FROM job_plans p "
                               "LEFT JOIN job_output o ON o.job=p.job WHERE p.job=?", (job,)).fetchone()
            return dict(row) if row else None

    def freeze_operations(self, job, original, plan):
        self.time_left(job)
        if json.loads(original) != {"automatic": True}:
            raise AdmissionError("只有自动规划任务可首次登记操作")
        with self._connect(write=True) as conn:
            changed = conn.execute(
                "UPDATE job_plans SET plan=? WHERE job=? AND plan=? AND job IN "
                "(SELECT id FROM jobs WHERE state='running' AND revoked=0 AND owner=? AND expiry>?)",
                (json.dumps(plan, ensure_ascii=False), job, original, os.getpid(), self._now()))
            if changed.rowcount != 1:
                raise AdmissionError("操作计划已登记或授权已失效")

    def pending(self):
        from nexus_core.lock_manager import pid_alive
        with self._connect(write=True) as conn:
            return [dict(row) for row in conn.execute(
                "SELECT c.* FROM calls c LEFT JOIN charges b ON c.id=b.ticket "
                "WHERE c.outcome IN ('unknown','reserved') OR b.retry_after>?", (self._now(),))
                if row["outcome"] != "reserved" or not pid_alive(row["owner"])]

    def resolve(self, ticket, receipt):
        if not receipt.strip() or len(receipt)>300 or not any(r["id"]==ticket for r in self.pending()):
            raise AdmissionError("调用不在待核对列表或回执长度无效")
        with self._connect(write=True) as conn:
            conn.execute("INSERT INTO reconciliation VALUES (?,?,?)", (ticket, self._now(), receipt))
            conn.execute("UPDATE calls SET outcome='reconciled',settled=? WHERE id=?", (self._now(),ticket))
            conn.execute("UPDATE charges SET billed=COALESCE(billed,ceiling),retry_after=0 WHERE ticket=?", (ticket,))

    def cancel(self, job: str) -> bool:
        with self._connect(write=True) as conn:
            after = conn.execute("UPDATE jobs SET state='cancelled', finished=?, revoked=1 "
                                 "WHERE id=? AND state='queued'", (self._now(), job))
            if after.rowcount == 1:
                return True
            return conn.execute("UPDATE jobs SET revoked=1, detail='正在停止，保留已有成品和证据' "
                                "WHERE id=? AND state='running' AND revoked=0", (job,)).rowcount == 1

    def wait_for(self, reason):
        with self._connect(write=True) as conn:
            now = self._now()
            conn.execute("UPDATE jobs SET state='expired',finished=? WHERE state='queued' AND expiry<=?",
                         (now, now))
            conn.execute("UPDATE pauses SET stop=? WHERE stop IS NULL AND reason<>? AND job IN "
                         "(SELECT id FROM jobs WHERE state='queued')", (now, reason))
            if reason:
                conn.execute("INSERT INTO pauses(job,start,reason) SELECT id,?,? FROM jobs "
                             "WHERE state='queued' AND id NOT IN (SELECT job FROM pauses WHERE stop IS NULL)",
                             (now, reason))
                conn.execute("UPDATE jobs SET detail=? WHERE state='queued'", (reason,))
            return bool(conn.execute("SELECT 1 FROM jobs WHERE state='queued'").fetchone())

    def scheduled_recovery(self):
        from nexus_core.model_pool import next_recovery

        limits = self.limits()
        if not limits or limits.paused or limits.subscription_assured:
            return None
        resume = next_recovery(self, "code")
        if resume and any(j["state"] == "queued" and j["expiry"] > resume for j in self.jobs()):
            return resume
        return None

    @contextmanager
    def _waiting(self, job, reason):
        with self._connect(write=True) as conn:
            if not conn.execute("UPDATE jobs SET detail=? WHERE id=? AND owner=? AND state='running' "
                                "AND revoked=0 AND expiry>?", (reason, job, os.getpid(), self._now())).rowcount:
                raise AdmissionError("等待任务已撤销、到期或由其他进程接管")
            pause = conn.execute("INSERT INTO pauses(job,start,reason) VALUES(?,?,?)",
                                 (job, self._now(), reason)).lastrowid
        try:
            yield
        finally:
            with self._connect(write=True) as conn:
                conn.execute("UPDATE pauses SET stop=? WHERE rowid=? AND stop IS NULL", (self._now(), pause))
                conn.execute("UPDATE jobs SET detail='' WHERE id=? AND owner=? AND state='running' AND detail=?",
                             (job, os.getpid(), reason))

    def wait_during_job(self, job, resume):
        with self._waiting(job, "限流，等待已知恢复时间"):
            while self._now() < resume:
                self.time_left(job)
                time.sleep(max(0, min(0.5, resume - self._now())))

    def wait_for_packaging(self, job):
        from nexus_core.product_nodes import pause_reason

        def probe():
            self.time_left(job)
            return pause_reason(self.root, self.limits(), heavy=True)

        reason = probe()
        while reason:
            with self._waiting(job, "等待打包 · " + reason):
                previous = reason
                while reason == previous:
                    time.sleep(min(2, self.time_left(job)))
                    reason = probe()

    def timing(self, job):
        with self._connect() as conn:
            if conn is None:
                raise ValueError("任务不存在")
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if not row:
                raise ValueError("任务不存在")
            end = row["finished"] or self._now()
            waits = [dict(r) for r in conn.execute("SELECT * FROM pauses WHERE job=? ORDER BY rowid", (job,))]
            for wait in waits:
                if wait["stop"] is None and row["finished"] is not None:
                    wait["stop"] = end
                wait["seconds"] = round(max(0, min(end, wait["stop"] or end) - wait["start"]), 2)
            spent = sum(max(0, min(end, w["stop"] or end)-w["start"]) for w in waits)
            duration = max(0,end-row["created"])
            begun = row["started"] or end
            during = sum(max(0, min(end, w["stop"] or end) - max(begun, w["start"])) for w in waits)
            running = max(0, end - begun - during)
            prediction = conn.execute("SELECT body FROM forecast WHERE job=?", (job,)).fetchone()
            charges = [dict(item) for item in conn.execute(
                "SELECT engine AS 渠道,purpose AS 角色,outcome AS 结果,tokens AS 令牌数,elapsed AS 调用秒,"
                "billed/1000000.0 AS 费用上界分,ceiling/1000000.0 AS 预留上界分 FROM calls "
                "LEFT JOIN charges ON ticket=id WHERE calls.job=? ORDER BY calls.rowid", (job,))]
            return {"已结束": row["finished"] is not None,
                    "出发前检查": json.loads(prediction["body"]) if prediction else None,
                    "自然经过秒":round(duration,2),"执行进程占用秒":round(running,2),
                    "交付有效秒上界":round(running,2) if row["state"]=="done" else 0,
                    "外部阻塞秒":round(spent,2),"队列等待秒":round(max(0,duration-running-spent),2),
                    "等待明细":waits,"调用明细":charges,"结果":row["detail"]}

    def claim(self) -> dict | None:
        with self._connect(write=True) as conn:
            limits = self._config(conn)
            if not self.available(limits):
                return None
            if conn.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
                return None
            now = self._now()
            conn.execute("UPDATE jobs SET state='expired',finished=? WHERE state='queued' AND expiry<=?",
                         (now, now))
            conn.execute("UPDATE jobs SET state='frozen',finished=?,detail='授权条件已变化，需重新提交' "
                         "WHERE state='queued' AND id NOT IN (SELECT job FROM grant_snapshot WHERE terms=?)",
                         (now, self._terms(conn)))
            row = conn.execute("SELECT * FROM jobs WHERE state='queued' "
                               "ORDER BY CASE lane WHEN 'main' THEN 0 ELSE 1 END, created, rowid LIMIT 1").fetchone()
            if row is None:
                return None
            conn.execute("UPDATE pauses SET stop=? WHERE job=? AND stop IS NULL", (now,row["id"]))
            conn.execute("UPDATE jobs SET state='running',detail='',owner=?,started=? WHERE id=?",
                         (os.getpid(), now, row["id"]))
            return {**dict(row), "owner": os.getpid(), "started": now, "state": "running"}

    def bind(self, job: str, run_id: str) -> None:
        with self._connect(write=True) as conn:
            if conn.execute("UPDATE jobs SET run_id=? WHERE id=? AND state='running' AND owner=?",
                            (run_id, job, os.getpid())).rowcount != 1:
                raise AdmissionError("后台任务租约已失效")

    def finish(self, job: str, outcome: str, detail: str = "", *, owner: int | None = None) -> None:
        if outcome not in ("done", "failed", "frozen", "cancelled"):
            raise ValueError("无效的任务结束状态")
        with self._connect(write=True) as conn:
            if conn.execute("SELECT 1 FROM calls WHERE job=? AND outcome IN ('unknown','reserved')", (job,)).fetchone():
                outcome, detail = "frozen", "上次调用尚未核对，禁止自动重发"
            cursor = conn.execute("UPDATE jobs SET state=CASE WHEN revoked=1 "
                                  "THEN 'cancelled' ELSE ? END,finished=?,detail=? "
                                  "WHERE id=? AND state='running' AND owner=?",
                                  (outcome, self._now(), detail[:1500], job, owner or os.getpid()))
            if cursor.rowcount and outcome == "frozen":
                conn.execute("UPDATE calls SET outcome='unknown' WHERE job=? AND outcome='reserved'", (job,))

    def reserve(self, engine: str, task: str, *, lane: str = "main", job: str | None = None,
                required: bool = False, model=None, purpose="code") -> str | None:
        from nexus_core.lock_manager import pid_alive

        with self._connect(write=self.db.is_file()) as conn:
            limits = self._config(conn)
            if limits is None:
                if required:
                    raise AdmissionError("请在成品的项目菜单保存订阅授权和额度")
                return None
            if limits.paused or (not model and not limits.subscription_assured):
                raise AdmissionError("项目模型调用已暂停或缺少有效订阅")
            if not model and (engine != "codex" or any(os.environ.get(name) for name in _CASH_ENV)):
                raise AdmissionError("无法证明该渠道只使用订阅额度，已停止调用")
            if shutil.disk_usage(self.root).free < limits.min_free_mb * 1024**2:
                raise AdmissionError("剩余磁盘空间低于项目保护线")
            if job:
                active = conn.execute("SELECT * FROM jobs WHERE id=? AND state='running' AND owner=?",
                                      (job, os.getpid())).fetchone()
                if active is None or active["revoked"] or active["expiry"] <= self._now():
                    raise AdmissionError("后台任务缺少有效授权或授权已到期")
                if not conn.execute("SELECT 1 FROM grant_snapshot WHERE job=? AND terms=?",
                                    (job,self._terms(conn))).fetchone():
                    raise AdmissionError("渠道或额度已变化，原任务授权失效")
                lane = active["lane"]
                task = job
            if lane not in ("main", "exploration") or not task:
                raise AdmissionError("无法将模型调用归属到具体任务")
            day = self._today()
            total, today, explored = conn.execute(
                "SELECT COUNT(*), COUNT(CASE WHEN day=? THEN 1 END), "
                "COUNT(CASE WHEN lane='exploration' THEN 1 END) FROM calls", (day,)).fetchone()
            # The task key is part of the immutable reservation ID so concurrent callers share its limit.
            prefix = sha256(task.encode()).hexdigest() + "-"
            count = conn.execute("SELECT COUNT(*) FROM calls WHERE id LIKE ?", (prefix + "%",)).fetchone()[0]
            if lane == "exploration" and explored >= limits.exploration:
                raise AdmissionError("探索额度已耗尽")
            config = self.resources(conn)
            reserve = config.get("review_reserve", 0) if purpose == "code" else 0
            if total + reserve >= limits.total or today >= limits.per_day or count >= limits.per_task:
                raise AdmissionError("单任务、每日或项目调用额度已达到上限，含验收预留")
            ceiling = 0
            if model:
                if model not in config.get("models", []) or model["id"] != engine or purpose not in model["roles"]:
                    raise AdmissionError("资源配置已更改")
                if conn.execute("SELECT 1 FROM calls c JOIN charges b ON c.id=b.ticket "
                                "WHERE c.engine=? AND (b.retry_after>? OR c.outcome='unknown' "
                                "OR (b.ceiling>0 AND c.outcome='reserved'))",
                                (engine, self._now())).fetchone():
                    raise AdmissionError("该渠道限流或有未核对的调用")
                if model["remote"]:
                    if not config["cash_enabled"] or not config["allow_upload"]:
                        raise AdmissionError("未允许现金支出或向远程模型发送材料")
                    ceiling = model["max_tokens"] * model["rate"]
                    spent = conn.execute(
                        "SELECT COALESCE(SUM(cost),0),COALESCE(SUM(CASE WHEN day=? THEN cost END),0),"
                        "COALESCE(SUM(CASE WHEN task=? THEN cost END),0) FROM "
                        "(SELECT day,task,COALESCE(billed,ceiling) cost FROM calls JOIN charges ON id=ticket)",
                        (day, task)).fetchone()
                    for used, key in zip(spent, ("project", "day", "task")):
                        if used + ceiling > config[key] * 1_000_000:
                            raise AdmissionError("本次最坏费用超过已授权现金上限")
            if conn.execute("SELECT 1 FROM calls WHERE outcome='unknown' AND id LIKE ?",
                            (prefix + "%",)).fetchone():
                raise AdmissionError("上次调用的外部状态不明，任务已冻结")
            reservations = conn.execute("SELECT owner FROM calls WHERE outcome='reserved' AND id LIKE ?",
                                        (prefix + "%",))
            if any(not pid_alive(row["owner"]) for row in reservations):
                raise AdmissionError("上次调用未结算，任务已冻结")
            ticket = prefix + uuid4().hex
            conn.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?, NULL, 'reserved', ?)",
                         (ticket, job, engine, lane, day, self._now(), os.getpid()))
            if model:
                conn.execute("INSERT INTO charges(ticket,task,purpose,ceiling) VALUES(?,?,?,?)",
                             (ticket, task, purpose, ceiling))
            return ticket

    def settle(self, ticket: str, outcome: str, *, usage=None, bill=None, elapsed=None, retry=0) -> None:
        if outcome not in ("completed", "failed", "unknown"):
            raise ValueError("无效的调用结算状态")
        with self._connect(write=True) as conn:
            conn.execute("UPDATE calls SET outcome=?,settled=? WHERE id=? AND outcome='reserved'",
                         (outcome, self._now(), ticket))
            conn.execute("UPDATE charges SET billed=?, tokens=?, elapsed=?, retry_after=? "
                         "WHERE ticket=? AND elapsed IS NULL", (bill, usage, elapsed, retry, ticket))

    def time_left(self, job: str) -> int:
        with self._connect() as conn:
            limits = self._config(conn)
            if not limits or limits.paused:
                raise AdmissionError("项目后台暂停")
            if not conn.execute("SELECT 1 FROM grant_snapshot WHERE job=? AND terms=?",
                                (job,self._terms(conn))).fetchone():
                raise AdmissionError("渠道或额度已变化，原任务授权失效")
            row = conn.execute("SELECT expiry FROM jobs WHERE id=? AND state='running' AND owner=? AND revoked=0",
                               (job, os.getpid())).fetchone() if conn else None
            if row is None or row[0] - self._now() < 1:
                raise AdmissionError("后台调用许可已过期")
            return int(row[0] - self._now())
