# -*- coding: utf-8 -*-
"""Tests for Record-to-Test: compiling recorded interactions into executable Playwright plans."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from gui.web_workbench import WorkbenchBridge
from nexus_core import record_to_test
from nexus_core.product import Product

INTERACTIVE_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>录制验收样例</title></head>
<body>
  <main>
    <input id="task-name" type="text" placeholder="输入名称">
    <select id="priority">
      <option value="low">低</option>
      <option value="high">高</option>
    </select>
    <label><input id="agree" type="checkbox"> 同意</label>
    <button id="submit-btn" type="button">提交</button>
    <div id="status">等待提交</div>
  </main>
  <script>
    document.getElementById('submit-btn').addEventListener('click', () => {
      const name = document.getElementById('task-name').value.trim();
      const prio = document.getElementById('priority').value;
      const ok = document.getElementById('agree').checked;
      document.getElementById('status').textContent = name + '|' + prio + '|' + (ok ? 'yes' : 'no');
    });
  </script>
</body>
</html>
"""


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


def test_compile_recording_coalesces_focus_clicks_and_validates_schema():
    events = [
        {"op": "click", "cssPath": "#task-name", "action": "点击"},
        {"op": "fill", "cssPath": "#task-name", "value": "初稿"},
        {"op": "fill", "cssPath": "#task-name", "value": "最终任务"},
        {"op": "select", "cssPath": "#priority", "value": "high"},
        {"op": "check", "cssPath": "#agree", "checked": True},
        {"op": "click", "cssPath": "#submit-btn", "assertTarget": "#status", "assertText": "最终任务|high|yes"},
    ]
    plan = record_to_test.compile_recording_to_plan(events, task="提交高优任务")
    assert plan["schema"] == 1
    assert plan["task"] == "提交高优任务"
    # 冗余聚焦点击与连续输入应合并：fill -> select -> check -> click -> text
    assert [a["op"] for a in plan["actions"]] == ["fill", "select", "check", "click", "text"]
    assert plan["actions"][0] == {"op": "fill", "target": "#task-name", "value": "最终任务"}
    assert plan["actions"][-1] == {"op": "text", "target": "#status", "value": "最终任务|high|yes"}

    # 仅输入未显式给断言时，自动补 value 断言以通过 web_validation 校验
    fill_only = record_to_test.compile_recording_to_plan([{"action": "输入", "selector": "#task-name", "summary": "测试"}])
    assert fill_only["actions"] == [
        {"op": "fill", "target": "#task-name", "value": "测试"},
        {"op": "value", "target": "#task-name", "value": "测试"},
    ]

    with pytest.raises(ValueError, match="为空"):
        record_to_test.compile_recording_to_plan([])


def test_bridge_compile_and_offline_playwright_run_recorded_plan(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    prod = Product(proj)
    build = prod.create_build(INTERACTIVE_HTML.encode("utf-8"), "交互表单样例")
    bridge = _make_bridge(proj)

    events = [
        {"op": "fill", "cssPath": "#task-name", "value": "核对报表"},
        {"op": "select", "cssPath": "#priority", "value": "high"},
        {"op": "check", "cssPath": "#agree", "checked": True},
        {"op": "click", "cssPath": "#submit-btn"},
    ]
    payload = json.dumps({
        "events": events,
        "task": "端到端录制回放",
        "assertion": {"op": "text", "target": "#status", "value": "核对报表|high|yes"},
    }, ensure_ascii=False)

    compiled = json.loads(bridge.compileRecordedTest(build.id, payload))
    assert compiled["ok"] is True
    assert compiled["actionsCount"] == 5
    assert compiled["planPath"].startswith(".nexus/product/recordings/plan-")
    assert (proj / compiled["planPath"]).is_file()

    # 真实离线 Playwright 回放验收
    ran = json.loads(bridge.runRecordedTest(build.id, json.dumps({"plan": compiled["plan"]}, ensure_ascii=False)))
    assert ran["ok"] is True
    assert ran["passed"] is True, ran.get("failure")
    assert ran["runs"] == 1
    assert Path(ran["evidenceDir"]).is_dir()

    # 查看模式禁止试跑
    bridge.window.engine_cwd = tmp_path / "other"
    denied = json.loads(bridge.runRecordedTest(build.id, payload))
    assert denied["ok"] is False and "查看模式" in denied["error"]


def test_record_to_test_frontend_contract():
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "workbench.js").read_text(encoding="utf-8")
    assert 'id="fb-gen-test"' in html and 'id="fb-run-test"' in html and 'id="rec-test-status"' in html
    assert "backend.compileRecordedTest(" in js and "backend.runRecordedTest(" in js
    assert "recordedEvents.push(" in js
