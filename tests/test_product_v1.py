"""Versioned product acceptance cases, isolated from live model credentials and personal data."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json

import pytest

from nexus_core.candidate_edits import apply_style
from nexus_core.deliveries import standalone_html
from nexus_core.model_pool import DEFAULT, validate
from nexus_core.product import Product, BuildRequest, GATES
from nexus_core.product_runtime import AdmissionError, Limits, Runtime
from nexus_core.web_sources import StaticSite

PAGE = '<!doctype html><html><head></head><body><button id="go">操作</button></body></html>'


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "profile"))
    for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    app = Product(tmp_path)
    spec = dict(
        title="素材整理",
        platform="Web",
        core="批量操作和撤销",
        goal="减少点击",
        excluded="上传资料",
        milestones="改名后撤销，内容保持不变",
        advantages=[
            dict(task="批量改名", current="逐个改名", friction="要做几十次", comparison="同一份清单录屏")
        ],
    )
    app.save_blueprint(spec, expected=None)
    return app


def test_atomic_budget_across_lanes(project):
    runtime = Runtime(project.root)
    runtime.configure(Limits(True, False, 1, 1, 1, 1, 0))

    def attempt(lane):
        try:
            return runtime.reserve("codex", lane, lane=lane, required=True)
        except AdmissionError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("main", "exploration")))
    assert len([r for r in results if r]) == 1
    assert runtime.totals()[:2] == (1, 1)


def test_grant_binds_model_policy_and_cannot_expand(project):
    runtime = Runtime(project.root)
    runtime.configure(Limits(True, False, 2, 4, 8, 1, 0))
    request = BuildRequest("测试版", "candidate", (), 1)
    runtime.enqueue(request.header(), hours=1)
    runtime.configure(Limits(True, False, 2, 4, 10, 1, 0))
    assert runtime.claim() is None
    assert runtime.jobs()[0]["state"] == "frozen"


def test_job_repair_uses_same_cap(project):
    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 1, 3, 4, 1, 0))
    ident = rt.enqueue(BuildRequest("测试版", "candidate", (), 1).header(), hours=1)
    assert rt.claim()["id"] == ident
    rt.bind(ident, "one")
    ticket = rt.reserve("codex", "one", job=ident)
    rt.settle(ticket, "failed")
    rt.bind(ident, "two")
    with pytest.raises(AdmissionError):
        rt.reserve("codex", "two", job=ident)
    rt.cancel(ident)
    with pytest.raises(AdmissionError):
        rt.time_left(ident)


@pytest.mark.parametrize(
    "change",
    [
        {"remote": False},
        {"rate": 0},
        {"url": "http://service.invalid/chat/completions"},
        {"key_env": "OTHER_SECRET"},
        {"url": "https://name:pass@service.invalid/chat/completions"},
    ],
)
def test_unsafe_channel_denied(change):
    model = dict(
        id="api",
        model="vision",
        family="remote",
        remote=True,
        roles=["audit"],
        url="https://service.invalid/v1/chat/completions",
        rate=1000,
        key_env="NXS_TEST",
        max_tokens=5000,
    )
    with pytest.raises(ValueError):
        validate({**DEFAULT, "models": [{**model, **change}]})


def test_hold_unknown_and_reconcile_without_resend(project):
    rt = Runtime(project.root)
    rt.configure(Limits(False, False, 2, 4, 8, 1, 0))
    model = dict(
        id="api",
        model="vision",
        family="remote",
        remote=True,
        roles=["audit"],
        url="https://service.invalid/v1/chat/completions",
        rate=1000,
        key_env="NXS_TEST",
        max_tokens=5000,
    )
    config = {**DEFAULT, "models": [model], "day": 5, "project": 5, "task": 5}
    rt.save_resources(config)

    def reserve():
        return rt.reserve("api", "deliver", model=model, purpose="audit", required=True)

    with pytest.raises(AdmissionError):
        reserve()
    rt.save_resources({**config, "allow_upload": True, "cash_enabled": True})
    ticket = reserve()
    rt.settle(ticket, "unknown")
    with pytest.raises(AdmissionError):
        reserve()
    assert rt.pending()[0]["id"] == ticket
    rt.resolve(ticket, "账单核对，按预留上限计费")
    assert not rt.pending()
    with pytest.raises(AdmissionError):
        reserve()
    assert rt.totals()[0] == 1


def test_preferences_and_locks_persist_across_reopen(project):
    baseline = project.create_build(PAGE.encode(), "初始", revision=1)
    project.change_preference("列表", "保留行内撤销")
    project.protect(baseline.id, "go", "visual", "不要改变位置")
    reopened = Product(project.root)
    assert "保留行内撤销" in reopened.prompt_context(1, (baseline.id,))
    modified = apply_style(PAGE, "go", {"padding": "8px"}).encode()
    with pytest.raises(ValueError, match="锁定"):
        reopened.create_build(modified, "越界", parents=(baseline.id,), revision=1)
    reopened.release_protection(reopened.protections()[0]["id"])
    candidate = reopened.create_build(modified, "新布局", parents=(baseline.id,), revision=1)
    assert reopened.get(candidate.id).parents == (baseline.id,)
    assert reopened.get(baseline.id).candidate.read() == PAGE
    assert not reopened.stable_id()


def test_imported_claims_do_not_finalize(project):
    build = project.create_build(PAGE.encode(), "初始", revision=1)
    evidence = project.root / "proof.txt"
    evidence.write_text("未经验证的说法", encoding="utf-8")
    for layer, keys in GATES.items():
        checks = {
            key: dict(
                outcome="pass",
                observed="自述通过",
                attachment=evidence.name,
                sha256=sha256(evidence.read_bytes()).hexdigest(),
                records=200,
                completed=50,
            )
            for key in keys
        }
        file = project.root / f"{layer}.json"
        report = dict(
            schema=1,
            build=build.id,
            layer=layer,
            reviewer="未核验",
            source="independent_operator",
            artifact_sha256=sha256(PAGE.encode()).hexdigest(),
            release_sha256=sha256(standalone_html(build)).hexdigest(),
            environment="本机",
            task="改名",
            checks=checks,
        )
        file.write_text(json.dumps(report))
        project.add_evidence(build.id, file)
    assert not project.deliverable(build.id)
    with pytest.raises(ValueError):
        project.confirm(build.id, expected_stable=None)
    assert not project.stable_id()


def test_static_page_bundles_owned_files_and_denies_escape(project):
    site = project.root
    path = site / "index.html"
    path.write_text('<link rel="stylesheet" href="style.css"><script src="app.js"></script>')
    (site / "style.css").write_text("body{color:green}")
    (site / "app.js").write_text("document.title='ready';")
    compiled, raw = StaticSite(site, path).bundle()
    assert b"color:green" in compiled and b"document.title" in compiled
    assert set(json.loads(raw)["files"]) == {"app.js", "style.css", "index.html"}
    path.write_text('<script src="../else.js"></script>')
    with pytest.raises(ValueError):
        StaticSite(site, path)


def test_batch_derives_from_first_shell_and_snapshots_forecast(project):
    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 3, 6, 10, 4, 0))
    requests = [BuildRequest(goal, "prototype", (), 1) for goal in ("直接操作", "结果预览")]
    forecast = rt.forecast(project, requests[0], None, None)
    a, b = rt.enqueue_batch([r.header() for r in requests], hours=4, forecast=forecast)
    assert rt.claim()["id"] == a
    rt.bind(a, "first")
    rt.finish(a, "done")
    assert rt.claim()["id"] == b
    assert rt.shell_group(b) == {"id": a, "state": "done", "run_id": "first"}
    assert rt.timing(b)["出发前检查"] == forecast


def test_shared_core_without_document_and_changed_cases_blocked():
    from nexus_core.product_shells import check, extract

    examples = [dict(state=i, action=i + 1, expected=2*i + 1) for i in range(3)]
    page = ('<script id="product-core">function reduceProduct(s,a){return s+a}</script>'
            '<script type="application/json" id="product-cases">' + json.dumps(examples) +
            '</script><script>let n=reduceProduct(0,1)</script>')
    reference = extract(page)
    with pytest.raises(ValueError, match="更改"):
        check(page.replace("s+a", "s-a"), reference)
    assert check(page, reference)["checks"] == 3


def test_import_nested_modules_and_cycles(project):
    root = project.root
    (root / "a.js").write_text('import {b} from "./b.js"; export const a=1;')
    (root / "b.js").write_text('import "./a.js"; export const b=2;')
    entry = root / "index.html"
    entry.write_text('<html><script type="module" src="./a.js"></script></html>')
    payload, manifest = StaticSite(root, entry).bundle()
    assert payload.count(b"export const a=1") == 1 and b"importmap" in payload
    assert set(json.loads(manifest)["files"]) == {"index.html", "a.js", "b.js"}
    (root / "a.js").write_text('import "../external.js";')
    with pytest.raises(ValueError):
        StaticSite(root, entry)


def test_recorded_hours_cannot_be_granted_in_advance(project):
    from nexus_core.product_exam import start, event, summarize

    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 3, 6, 10, 4, 0))
    key = start(project, 24, "未见题样例", "不可人工救火", "效率工具")
    with pytest.raises(ValueError, match="经过时间"):
        event(project, key, "有效里程碑", "产物", 3600)
    assert "未达到真实考次时长" in summarize(project, key, close=True)["拦截项"]


def test_pending_batch_atomic_and_version_scoped(project):
    build = project.create_build(PAGE.encode(), "批注", revision=1)
    project.stage_feedback(build.id, "feedback", "稍慢一些")
    stale = project.queued_feedback(build.id)
    project.stage_feedback(build.id, "feedback", "保留原来的快捷键")
    assert "稍慢一些" not in project.prompt_context(1, (build.id,))
    with pytest.raises(ValueError):
        project.revise_feedback(build.id, stale, {stale[0]["id"]: "早期版本"}, send=True)
    assert not project.notes(build.id)
    rows = Product(project.root).queued_feedback(build.id)
    changes = {rows[0]["id"]: "动画再慢半秒", rows[1]["id"]: None}
    project.revise_feedback(build.id, rows, changes, send=True)
    assert [item["body"] for item in project.notes(build.id)] == ["动画再慢半秒"]
    assert project.queued_feedback(build.id) == rows[1:]
    with pytest.raises(ValueError):
        project.revise_feedback(build.id, rows, changes, send=True)


def test_generated_rebuilder_matches_unicode_release(project):
    from nexus_core.deliveries import export_web
    from zipfile import ZipFile
    import subprocess
    import sys

    build = project.create_build(PAGE.replace("<head>", "<head lang='中文'>").encode(), "导出", revision=1)
    target = project.root / "preview.zip"
    export_web(build, target, licenses="自主创作")
    with ZipFile(target) as bundle:
        for name in ("source/index.html", "source/rebuild.py"):
            bundle.extract(name, project.root)
        expected = bundle.read("index.html")
    result = project.root / "result.html"
    subprocess.run([sys.executable, "-I", str(project.root / "source/rebuild.py"), str(result)],
                   check=True, timeout=15)
    assert result.read_bytes() == expected == standalone_html(build)


def test_responsive_layout_replaces_incompatible_rules():
    from nexus_core.candidate_edits import LAYOUTS

    initial = apply_style(PAGE, "go", {"gap": "8px", **LAYOUTS["grid"]})
    assert "repeat(auto-fit" in initial
    changed = apply_style(initial, "go", LAYOUTS["wrap"])
    assert "gap:8px" in changed and "flex-wrap:wrap" in changed and "grid-template" not in changed


def test_drill_does_not_touch_active_project(project):
    from nexus_core.fault_drill import exercise

    before = project.blueprint()
    result = exercise(3421)
    assert result["passed"], result["checks"]
    assert len(result["checks"]) == 6
    delivery = next(row for row in result["checks"] if row["case"] == "resume_delivery")
    assert delivery["evidence"]["two_restarts"] and delivery["evidence"]["package_reused"]
    assert project.blueprint() == before and not Runtime(project.root).jobs()


@pytest.mark.parametrize("change", ["rule", "plan", "cancel", "unknown", "grant", "blueprint", "expiry"])
def test_offline_recovery_freezes_invalid_context(project, monkeypatch, change):
    from nexus_core.offline_work import _snapshot, restore_interrupted
    from pathlib import Path
    import os

    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 2, 3, 4, 0, 0))
    entry = project.root / "check.json"
    entry.write_text(json.dumps({"schema": 1, "task": "Click", "actions": [
        {"op": "click", "target": "#go"}, {"op": "text", "target": "#go", "value": "ok"}]}))
    key = rt.enqueue(BuildRequest("操作", "candidate", (), 1).header(), hours=1,
                     plan=entry, target=project.root)
    assert rt.claim()["id"] == key
    candidate = project.create_build(PAGE.encode(), "操作", revision=1)
    rt.bind(key, candidate.id)
    policy = rt.plan(key)
    folder = Path(policy["directory"])
    folder.mkdir()
    (folder / "operation.json").write_text(policy["plan"], encoding="utf-8")
    rt.save_stage(key, {"build": candidate.id, "files": {}, "attempt": 0,
                        "snapshot": _snapshot(project, candidate, policy)})
    row = rt.jobs()[0]
    assert row["owner"] == os.getpid()
    assert rt.resume_stage(row) is None
    if change == "rule":
        project.protect(candidate.id, "go", "locked", "保留")
    elif change == "plan":
        (folder / "operation.json").write_text("{}")
    elif change == "cancel":
        assert rt.cancel(key)
    elif change == "unknown":
        ticket = rt.reserve("codex", key, job=key, required=True)
        rt.settle(ticket, "unknown")
    elif change == "grant":
        rt.configure(Limits(True, False, 1, 2, 3, 0, 0))
    elif change == "blueprint":
        project.save_blueprint({**project.blueprint(), "goal": "改动目标"}, expected=1)
    elif change == "expiry":
        monkeypatch.setattr(rt, "_now", lambda: row["expiry"] + 1)
    monkeypatch.setattr("nexus_core.lock_manager.pid_alive", lambda _pid: False)
    monkeypatch.setattr("nexus_core.web_validation.run", lambda *a, **k: pytest.fail("错误续跑"))
    restore_interrupted(rt, project, rt.jobs()[0])
    final = rt.jobs()[0]
    assert final["state"] == ("cancelled" if change == "cancel" else "frozen")
    assert rt.plan(key)["receipt"] is None
    assert rt.totals()[0] == int(change == "unknown")


def test_memory_export_is_opt_in_and_loopback_only(project, monkeypatch):
    from nexus_core.product_knowledge import template, endpoint

    build = project.create_build(PAGE.encode(), "草稿", revision=1)
    with pytest.raises(ValueError):
        template(project, build.id)
    for val in ("", "https://service.invalid/mcp", "http://127.0.0.1:8787/mcp?token=oops"):
        monkeypatch.setenv("NXS_MEMORYOS_MCP_URL", val)
        with pytest.raises(ValueError):
            endpoint()


def test_exam_rejects_seen_subject_in_another_project(project):
    from nexus_core.product_exam import start, summarize
    common = Limits(True, False, 5, 6, 10, 4, 0)
    Runtime(project.root).configure(common)
    identifier = start(project, 4, "Case  Alpha", "公开题", "效率工具")
    summarize(project, identifier, close=True)
    other = Product(project.root / "other")
    other.save_blueprint(project.blueprint(), expected=None)
    Runtime(other.root).configure(common)
    with pytest.raises(ValueError, match="本机登记"):
        start(other, 72, "case alpha", "规则", "另一个品类")
    assert start(other, 4, "case alpha", "回归", "效率工具")


def test_pinned_decision_ownership_and_position(project):
    a, b = [project.create_build(PAGE.encode(), goal, revision=1) for goal in ("甲", "乙")]
    project.add_note(a.id, "reject", "对比后保留旧版")
    note = project.notes(a.id)[0]
    with pytest.raises(ValueError):
        project.pin(b.id, "decision", note["id"], "错误归属")
    pin = project.pin(a.id, "decision", note["id"], note["body"])
    project.move_pin(pin["id"], 80, -42)
    assert Product(project.root).pins()[0]["y"] == -42
    project.unpin(pin["id"])
    assert not project.pins() and project.notes(a.id)[0] == note


def test_legacy_plan_and_known_cooldown(project):
    from nexus_core.fault_drill import channel
    import time

    rt = Runtime(project.root)
    assert rt.plan("missing") is None
    rt.configure(Limits(False, False, 5, 10, 10, 1, 0))
    route = channel(1)
    rt.save_resources({**DEFAULT, "models": [route]})
    rt.enqueue(BuildRequest("有界等待", "candidate", (), 1).header(), hours=1)
    ticket = rt.reserve("drill", "limited", model=route)
    resume = time.time() + 90
    rt.settle(ticket, "failed", retry=resume, bill=0, elapsed=0.5)
    assert rt.scheduled_recovery() == resume
    rt.resolve(ticket, "渠道确认恢复")
    assert rt.scheduled_recovery() is None


def test_packaging_waits_split_reasons_and_exclude_idle_time(project, monkeypatch):
    import time
    from nexus_core import product_nodes

    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 5, 10, 10, 1, 0))
    now = [time.time()]
    monkeypatch.setattr(rt, "_now", lambda: now[0])
    job = rt.enqueue(BuildRequest("等待打包", "candidate", (), 1).header(), hours=1)
    rt.wait_for("项目正在使用")
    now[0] += 3
    assert rt.claim()["id"] == job
    now[0] += 7
    samples = iter(["忙", "忙", "内存紧张", ""])
    monkeypatch.setattr(product_nodes, "pause_reason", lambda root, limits, heavy: next(samples))

    def sleep(seconds):
        now[0] += seconds
        rt.wait_for("其他任务排队")
        assert rt.timing(job)["等待明细"][-1]["stop"] is None

    monkeypatch.setattr(time, "sleep", sleep)
    rt.wait_for_packaging(job)
    now[0] += 5
    rt.finish(job, "done")
    metrics = rt.timing(job)
    assert [w["seconds"] for w in metrics["等待明细"]] == [3, 4, 2]
    assert metrics["等待明细"][-1]["reason"] == "等待打包 · 内存紧张"
    assert metrics["自然经过秒"] == 21 and metrics["外部阻塞秒"] == 9
    assert metrics["执行进程占用秒"] == metrics["交付有效秒上界"] == 12
    assert metrics["队列等待秒"] == 0


@pytest.mark.parametrize("action", ["cancel", "pause", "expire", "freeze"])
def test_packaging_wait_interruption(project, monkeypatch, action):
    import time
    from nexus_core import product_nodes

    rt = Runtime(project.root)
    rt.configure(Limits(True, False, 5, 10, 10, 1, 0))
    job = rt.enqueue(BuildRequest("等待打包", "candidate", (), 1).header(), hours=1)
    row = rt.claim()
    monkeypatch.setattr(product_nodes, "pause_reason", lambda *a, **kw: "系统繁忙")

    def interrupt(seconds):
        assert rt.jobs()[0]["detail"] == "等待打包 · 系统繁忙"
        if action == "cancel":
            assert rt.cancel(job)
        elif action == "pause":
            rt.configure(Limits(True, True, 5, 10, 10, 1, 0))
        elif action == "freeze":
            rt.finish(job, "frozen", "人工冻结")
        else:
            monkeypatch.setattr(rt, "_now", lambda: row["expiry"])

    monkeypatch.setattr(time, "sleep", interrupt)
    with pytest.raises(AdmissionError):
        rt.wait_for_packaging(job)
    assert rt.timing(job)["等待明细"][0]["stop"] is not None
    if action == "cancel":
        assert rt.jobs()[0]["revoked"] and "正在停止" in rt.jobs()[0]["detail"]
    if action == "freeze":
        assert rt.jobs()[0]["detail"] == "人工冻结"


def test_no_retrospective_intermediate_assertions(project):
    from nexus_core.web_validation import _plan

    path = project.root / "operations.json"
    steps = [{"op": "click", "target": "#apply"}, {"op": "text", "target": "#status", "value": "Done"},
             {"op": "click", "target": "#undo"}]
    plan = {"schema": 1, "task": "撤销改名", "actions": steps}
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="最后一次"):
        _plan(path)
    steps.append({"op": "text", "target": "#status", "value": "Restored"})
    path.write_text(json.dumps(plan))
    assert len(_plan(path)["actions"]) == 4


def test_device_queue_does_not_implicitly_confirm(project):
    build = project.create_build(PAGE.encode(), "验收设备", revision=1)
    identifier = project.request_device(build.id, "手写笔")
    assert project.request_device(build.id, "手写笔") == identifier
    assert Product(project.root).device_checks()[0]["decision"] is None
    path = project.root / "measurements.json"
    path.write_text('{"pressure_samples":0}')
    project.record_device(identifier, path, "实测不符合")
    assert project.device_checks()[0]["evidence"] == sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        project.record_device(identifier, path, "实测符合")
    assert not project.deliverable(build.id)


def test_generated_operation_plan_is_immutable(project, monkeypatch):
    from nexus_core.fault_drill import channel
    from nexus_core.offline_work import automatic_plan
    import nexus_core.model_pool as pool

    runtime = Runtime(project.root)
    runtime.configure(Limits(False, False, 5, 8, 20, 2, 0))
    model = {**channel(1), "roles": ["code", "plan"]}
    runtime.save_resources({**DEFAULT, "models": [model]})
    request = BuildRequest("改名预览", "candidate", (), 1)
    key = runtime.enqueue(request.header(), hours=1, plan="auto", target=project.root)
    assert runtime.claim()["id"] == key
    initial = runtime.plan(key)
    generated = {"actions": [dict(op="click", target="#go"), dict(op="text", target="#status", value="完成")]}
    monkeypatch.setattr(pool, "invoke", lambda *args, **kwargs: (json.dumps(generated), model))
    saved = automatic_plan(runtime, project, request, key, project.root, initial)
    assert json.loads(saved["plan"])["task"] == request.goal
    with pytest.raises(AdmissionError):
        runtime.freeze_operations(key, initial["plan"], generated)
