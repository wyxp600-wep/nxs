"""Reproducible offline exercises against the real queue, local HTTP adapter and revision store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from nexus_core.paths import CST
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
import time

from nexus_core.model_pool import DEFAULT, invoke
from nexus_core.process_job import creation_flags
from nexus_core.product import Product, BuildRequest
from nexus_core.product_runtime import Runtime, AdmissionError, Limits


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def isolated(root):
    runtime = Runtime(root)
    runtime.db = root / "drill.db"
    return runtime


def channel(port):
    return dict(id="drill", family="loopback", model="offline", roles=["code"],
                url=f"http://127.0.0.1:{port}/v1/chat/completions", remote=False,
                key_env="", rate=0, max_tokens=2048)


def prepare(root, port=1, calls=6):
    root.mkdir()
    runtime = isolated(root)
    runtime.configure(Limits(False, False, calls, calls, calls, 0, 32))
    runtime.save_resources({**DEFAULT, "models": [channel(port)], "review_reserve": 0})
    return runtime


class LocalChannel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(2)
        self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 4096))
        self.server.requests += 1
        if self.server.requests == 1:
            self.close_connection = True
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"choices":[{"message":{"content":"reconnected"}}],"usage":{"total_tokens":16}}')


def disconnect(root, rng):
    with HTTPServer(("127.0.0.1", 0), LocalChannel) as server:
        runtime = prepare(root / "network", server.server_port)
        server.requests = 0
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            try:
                invoke(runtime, "code", "drill", "disconnect")
            except AdmissionError:
                require(server.requests == 1, "未触发断连或出现隐式重试")
            else:
                raise ValueError("断连被误判为成功")
            time.sleep(rng.uniform(0.05, 0.4))
            value, _ = invoke(runtime, "code", "drill", "reconnect")
            require(value == "reconnected" and server.requests == 2, "回环通道未恢复")
            return {"requests": server.requests, "recovered": value}
        finally:
            server.shutdown()
            thread.join(2)


def quota(root, rng):
    runtime = prepare(root / "quota", calls=1)
    barrier = threading.Barrier(2)

    def acquire(key):
        barrier.wait(5)
        try:
            return runtime.reserve("drill", key, required=True, model=channel(1))
        except AdmissionError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(filter(None, pool.map(acquire, ("left", "right"))))
    require(len(result) == 1 and runtime.totals()[0] == 1, "额度并发保护失败")
    runtime.settle(result[0], "completed", bill=0)
    return {"reservations": result, "attempts": 2}


def revise(root, rng):
    path = root / "concurrent"
    path.mkdir()
    product = Product(path)
    spec = dict(title="演练", platform="Web", core="查找", goal="按名称筛选", excluded="外发",
                milestones="筛选后撤销", advantages=[
                    dict(task="筛选", current="逐条查", friction="耗时", comparison="计时")])
    product.save_blueprint(spec, expected=None)
    barrier = threading.Barrier(2)

    def change(goal):
        barrier.wait(5)
        try:
            return product.save_blueprint({**spec, "goal": goal}, expected=1)["goal"]
        except ValueError as error:
            if "已有新版" not in str(error):
                raise
            return None

    goals = ["按日期筛选", "按类型筛选"]
    rng.shuffle(goals)
    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(filter(None, pool.map(change, goals)))
    require(winners == [product.blueprint()["goal"]], "并发修订未正确拒绝冲突")
    product.save_blueprint({**spec, "goal": "、".join(goals)}, expected=2)
    require(product.blueprint(1)["goal"] == spec["goal"] and product.blueprint()["revision"] == 3,
            "修订后初始版本丢失")
    return {"original": spec["goal"], "accepted": winners[0], "updated": product.blueprint()["goal"]}


class ExerciseClock(Runtime):
    stamp = datetime(2026, 12, 12, 12, tzinfo=CST).timestamp()

    def _now(self):
        return self.stamp


def dates(root, rng):
    work = root / "clock"
    work.mkdir()
    runtime = ExerciseClock(work)
    runtime.db = work / "drill.db"
    runtime.configure(Limits(False, False, 1, 1, 3, 0, 32))
    runtime.save_resources({**DEFAULT, "models": [channel(1)], "review_reserve": 0})
    first = runtime.reserve("drill", "one", model=channel(1), required=True)
    runtime.settle(first, "completed", bill=0)
    try:
        runtime.reserve("drill", "two", model=channel(1), required=True)
    except AdmissionError as error:
        require("每日" in str(error), "拦截原因不是日限额")
    else:
        raise ValueError("超出每日上限仍放行")
    job = runtime.enqueue(BuildRequest("到期演练", "candidate", (), 1).header(), hours=1)
    runtime.stamp += 86400
    require(runtime.claim() is None and runtime.jobs()[0]["state"] == "expired", "过期授权仍生效")
    second = runtime.reserve("drill", "two", model=channel(1), required=True)
    runtime.settle(second, "completed", bill=0)
    require(runtime.totals() == (2, 1, 0), "跨日计数未正确恢复")
    return {"simulated": True, "expired": job, "total": 2, "today": 1}


def child():
    runtime = isolated(Path.cwd())
    item = runtime.claim()
    ticket = runtime.reserve("drill", item["id"], job=item["id"], model=channel(1), required=True)
    Path("ready").write_text(ticket, encoding="ascii")
    time.sleep(15)


def crash(root, rng):
    folder = root / "interrupt"
    runtime = prepare(folder)
    job = runtime.enqueue(BuildRequest("中断演练", "candidate", (), 1).header(), hours=1)
    app = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-I", "-B", "-c",
               "import sys;sys.path.insert(0,sys.argv[1]);from nexus_core.fault_drill import child;child()", str(app)]
    with subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, creationflags=creation_flags(new_group=False)) as proc:
        try:
            limit = time.monotonic() + 10
            marker = folder / "ready"
            while not marker.exists() and proc.poll() is None and time.monotonic() < limit:
                time.sleep(0.05)
            require(marker.exists() and proc.poll() is None, "专用子进程未进入可中断状态")
            time.sleep(rng.uniform(0.08, 0.45))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        ticket = marker.read_text(encoding="ascii")
        recovered = isolated(folder)
        require(any(t["id"] == ticket for t in recovered.pending()), "未发现待核对预留")
        recovered.finish(job, "frozen", "演练中断", owner=proc.pid)
        require(recovered.jobs()[0]["state"] == "frozen" and recovered.claim() is None, "中断任务重复派发")
        try:
            recovered.reserve("drill", job, required=True, model=channel(1))
        except AdmissionError:
            require(recovered.totals()[0] == 1, "中断后产生额外调用")
        else:
            raise ValueError("中断后未冻结不明预留")
        recovered.resolve(ticket, "专用演练进程未执行任何付费请求")
        require(not recovered.pending(), "核对后仍有待确认调用")
        return {"ticket": ticket, "job": job, "child_exit": proc.returncode, "reservations": 1}


def _delivery_child(step):
    from nexus_core.offline_work import advance, restore_interrupted

    class Interruptible(Runtime):
        def save_stage(self, job, stage):
            super().save_stage(job, stage)
            if (step == "candidate" and not stage.get("trace")) or (
                    step == "preview" and "preview.zip" in stage["files"]):
                Path(step).write_text(stage["build"], encoding="ascii")
                time.sleep(60)

    root = Path.cwd()
    runtime = Interruptible(root)
    runtime.db = root / "drill.db"
    product = Product(root)
    if step == "preview":
        restore_interrupted(runtime, product, runtime.jobs()[0])
        raise RuntimeError(runtime.jobs()[0]["detail"])
    job = runtime.claim()

    def generate(prompt):
        ticket = runtime.reserve("drill", job["id"], job=job["id"], model=channel(1), required=True)
        build = product.create_build(
            b'<!doctype html><html><head></head><body><button id="go" '
            b'onclick="this.textContent=42">Start</button></body></html>',
            BuildRequest.parse(prompt).goal, revision=1)
        runtime.bind(job["id"], build.id)
        runtime.settle(ticket, "completed", bill=0)
        return 0

    raise RuntimeError(advance(runtime, product, job, generate))


def resume_delivery(root, rng):
    from nexus_core.offline_work import checksum, recovered, restore_interrupted

    folder = root / "delivery"
    runtime = prepare(folder)
    product = Product(folder)
    product.save_blueprint(dict(
        title="恢复演练", platform="Web", core="点击", goal="显示结果", excluded="联网",
        milestones="按钮响应", advantages=[dict(task="点击", current="输入", friction="重复", comparison="步数")],
        max_feedback_ms=2000, max_frame_ms=1000), expected=None)
    plan = folder / "plan.json"
    plan.write_text(json.dumps({"schema": 1, "task": "点击后显示数字", "actions": [
        {"op": "click", "target": "#go"}, {"op": "text", "target": "#go", "value": "42"}]}),
        encoding="utf-8")
    job = runtime.enqueue(BuildRequest("按钮", "candidate", (), 1).header(), hours=1, plan=plan, target=folder)
    exits = []
    for step in ("candidate", "preview"):
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-c",
               "import sys;sys.path.insert(0,sys.argv[1]);"
               "from nexus_core.fault_drill import _delivery_child;_delivery_child(sys.argv[2])",
               str(Path(__file__).resolve().parents[1]), step]
        with subprocess.Popen(cmd, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, creationflags=creation_flags(new_group=False)) as proc:
            try:
                deadline = time.monotonic() + 40
                marker = folder / step
                while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(.05)
                if proc.poll() is not None:
                    raise ValueError(proc.stderr.read().decode("utf-8", "replace")[-300:])
                require(marker.exists(), f"{step} 未生成检查点")
                time.sleep(rng.uniform(.08, .25))
                require(proc.poll() is None, "演练进程过早退出")
            finally:
                if proc.poll() is None:
                    proc.kill()
                exits.append(proc.wait(timeout=5))
    row = runtime.jobs()[0]
    package = Path(runtime.plan(job)["directory"]) / "preview.zip"
    before = (checksum(package), package.stat().st_mtime_ns)
    restore_interrupted(runtime, product, row)
    final = runtime.jobs()[0]
    require(final["state"] == "done", final["detail"])
    require(before == (checksum(package), package.stat().st_mtime_ns), "已完成的包被重复生成")
    require(runtime.totals()[0] == 1 and not runtime.pending(), "模型调用被重发或遗留未知状态")
    policy = runtime.plan(job)
    require(recovered(policy, row["run_id"]), "未能复核回执")
    trace = package.parent / json.loads(policy["receipt"])["trace"]
    (trace / "measurements.json").write_text("{}", encoding="utf-8")
    require(not recovered(policy, row["run_id"]), "被改动的测量记录仍获采信")
    return {"child_exits": exits, "reservations": 1, "build": row["run_id"], "package": before[0],
            "two_restarts": True, "package_reused": True, "tamper_rejected": True, "model": "fixture"}


CASES = (disconnect, crash, quota, revise, dates, resume_delivery)


def exercise(seed):
    rng = random.Random(seed)
    cases = list(CASES)
    rng.shuffle(cases)
    report = {"seed": seed, "scope": "隔离演练，未中断业务任务，不计入正式耐力时长和故障证明", "checks": []}
    with tempfile.TemporaryDirectory(prefix="nxs-drill-") as tmp:
        for case in cases:
            start = time.time()
            record = {"case": case.__name__, "start": start}
            try:
                record["evidence"] = case(Path(tmp), rng)
            except Exception as exc:
                record["error"] = f"{type(exc).__name__} {exc}"[:350]
            record["elapsed"] = time.time() - start
            report["checks"].append(record)
    report["passed"] = all("evidence" in row for row in report["checks"])
    return report


def main(args):
    if len(args) != 1 or not args[0].isascii() or not args[0].isdecimal() or len(args[0]) > 12:
        return 2
    report = exercise(int(args[0]))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1
