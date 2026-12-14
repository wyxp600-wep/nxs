# -*- coding: utf-8 -*-
"""Tests for three-engine cost-efficiency & win-rate radar adaptive routing."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import nxs
from gui.web_workbench import WorkbenchBridge
from nexus_core import cli_health, config_schema, dag_workflows, engine_radar


def _make_bridge(root: Path, *, demo: bool = False) -> WorkbenchBridge:
    QApplication.instance() or QApplication([])
    win = SimpleNamespace(
        cwd=root,
        engine_cwd=root,
        _pending=0,
        _board=False,
        _running=False,
        _dag_catalog=[],
        _dag_selected="",
        _next_engine=None,
        _recent_events=[],
        current=None,
        lanes=SimpleNamespace(cards={}),
        title=SimpleNamespace(capsule=SimpleNamespace(busy=SimpleNamespace(isHidden=lambda: True))),
        timeline=SimpleNamespace(progress=0, ticks=[], human=[]),
        board=SimpleNamespace(cards={}, _rects={}, card=lambda _cid: None),
        status_left=SimpleNamespace(text=lambda: "", setText=lambda _s: None),
    )
    bridge = WorkbenchBridge(win, None, demo=demo)
    bridge.publish = lambda: None
    return bridge


def test_classify_task_domain_covers_all_five_domains():
    assert engine_radar.classify_task_domain("优化画布圆角与按钮样式", write_scope=("gui/web/workbench.css",)) == "ui_visual"
    assert engine_radar.classify_task_domain("核查接口", role_id="visual_review") == "ui_visual"
    assert engine_radar.classify_task_domain("重构调度引擎并解耦并发模块", write_scope=("a.py", "b.py", "c.py")) == "code_refactor"
    assert engine_radar.classify_task_domain("修复单个函数空指针", write_scope=("utils.py",)) == "quick_fix"
    assert engine_radar.classify_task_domain("独立审校方案", kind="review") == "analysis_review"
    assert engine_radar.classify_task_domain("修复 Windows 打包脚本和 pytest 回归") == "ops_build"


def test_radar_scoring_cooldown_filter_escalation_and_economy_policy(tmp_path: Path):
    radar_file = tmp_path / "engine-radar.json"
    health_file = tmp_path / "cli-health.json"
    now = 1_800_000_000.0

    # 1) 在 ui_visual 域中，agy 胜率高且耗时短，claude 多次失败
    for _ in range(5):
        engine_radar.record_outcome(
            tmp_path, engine="agy", slot="strategist", domain="ui_visual",
            ok=True, first_pass=True, elapsed_sec=12.0, cost_usd=0.02, now=now - 3600, path=radar_file,
        )
    for _ in range(4):
        engine_radar.record_outcome(
            tmp_path, engine="claude", slot="strategist", domain="ui_visual",
            ok=False, first_pass=False, elapsed_sec=40.0, cost_usd=0.08, now=now - 3600, path=radar_file,
        )
    for _ in range(4):
        engine_radar.record_outcome(
            tmp_path, engine="codex", slot="strategist", domain="ui_visual",
            ok=True, first_pass=True, elapsed_sec=26.0, cost_usd=0.05, now=now - 3600, path=radar_file,
        )

    rec = engine_radar.recommend_engine(
        tmp_path, "strategist",
        goal="优化画布弹窗样式",
        primary="claude",
        available=("claude", "codex", "agy"),
        policy="balanced",
        now=now,
        path=radar_file,
        health_file=health_file,
    )
    assert rec["domain"] == "ui_visual"
    assert rec["engine"] == "agy"

    # 2) agy 触发冷却后，自动跳过并选出次优 codex
    cli_health.record_failure("agy", "strategist", "quota_429", "429", now=now, path=health_file)
    cooled, rem = cli_health.is_in_cooldown("agy", "strategist", now=now, path=health_file)
    assert cooled is True and rem > 0

    rec_cooled = engine_radar.recommend_engine(
        tmp_path, "strategist",
        goal="优化画布弹窗样式",
        primary="agy",
        available=("claude", "codex", "agy"),
        policy="balanced",
        now=now,
        path=radar_file,
        health_file=health_file,
    )
    assert rec_cooled["engine"] == "codex"

    # 3) 返工升档 (attempt=2) + exclude 上次失败引擎 -> effort='high'
    rec_retry = engine_radar.recommend_engine(
        tmp_path, "strategist",
        goal="优化画布弹窗样式",
        available=("claude", "codex", "agy"),
        exclude=("agy", "codex"),
        attempt=2,
        now=now,
        path=radar_file,
        health_file=health_file,
    )
    assert rec_retry["engine"] == "claude" and rec_retry["effort"] == "high"

    # 4) fixed 模式严格尊重 primary
    rec_fixed = engine_radar.recommend_engine(
        tmp_path, "strategist",
        goal="优化画布弹窗样式",
        primary="claude",
        available=("claude", "codex"),
        policy="fixed",
        now=now,
        path=radar_file,
        health_file=health_file,
    )
    assert rec_fixed["engine"] == "claude"

    # 5) worker 沙箱红线：未开启 allow_uncontained_worker 时只允许 codex
    rec_worker = engine_radar.recommend_engine(
        tmp_path, "worker",
        goal="优化画布弹窗样式",
        available=("claude", "codex", "pi"),
        allow_uncontained_worker=False,
        now=now,
        path=radar_file,
        health_file=health_file,
    )
    assert rec_worker["engine"] == "codex"


def test_bridge_radar_policy_persistence_and_dag_integration(tmp_path: Path, monkeypatch):
    radar_file = tmp_path / "engine-radar.json"
    health_file = tmp_path / "cli-health.json"
    monkeypatch.setenv("NXS_ENGINE_RADAR_PATH", str(radar_file))
    monkeypatch.setenv("NXS_CLI_HEALTH_PATH", str(health_file))

    bridge = _make_bridge(tmp_path)
    snap0 = json.loads(bridge.engineRadar())
    assert snap0["ok"] is True and snap0["policy"] == "balanced" and snap0["canManage"] is True

    updated = json.loads(bridge.setRoutingPolicy("economy"))
    assert updated["ok"] is True and updated["policy"] == "economy"
    assert config_schema.routing_policy(tmp_path) == "economy"

    invalid = json.loads(bridge.setRoutingPolicy("turbo"))
    assert invalid["ok"] is False

    # 查看模式禁止修改策略
    bridge.window.engine_cwd = tmp_path / "other"
    denied = json.loads(bridge.setRoutingPolicy("fixed"))
    assert denied["ok"] is False and "查看模式" in denied["error"]

    # DAG 执行工作卡后自动回写雷达样本，且显式 card.engine 锁定不被覆盖
    wf_id = "20261214-152000-000001-radar"
    run_dir = tmp_path / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "雷达集成", "stages": {}})
    plan_json = json.dumps({
        "mode": "orchestrate",
        "tasks": [{"id": "T1", "title": "修复局部逻辑", "goal": "修复单文件函数", "acceptance": "通过"}],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "orchestrate", wf_id, final_review=False)

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", return_value=0),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, tmp_path, cards)

    assert rc == 0
    snap1 = engine_radar.radar_snapshot(tmp_path)
    assert snap1["totalSamples"] >= 1
    codex_row = next(e for e in snap1["engines"] if e["engine"] == "codex")
    assert codex_row["samples"] >= 1

    # 前端契约断言
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "workbench.js").read_text(encoding="utf-8")
    assert 'id="engine-radar-panel"' in html and 'id="routing-policy-group"' in html
    assert "backend.engineRadar(" in js and "backend.setRoutingPolicy(" in js
