"""Tests for 21-question completion & All-in-One Card Spatial Studio backend."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from nexus_core.deliveries import audit_release_hygiene
from nexus_core.model_pool import effective_unit_cost, model_stats
from nexus_core.product_runtime import Runtime


def test_effective_unit_cost_penalizes_rework():
    cheap_flaky = {"id": "a", "rate": 100}
    expensive_reliable = {"id": "b", "rate": 150}
    flaky_cost = effective_unit_cost(cheap_flaky, {"attempts": 8, "completed": 2, "settled": 0})
    reliable_cost = effective_unit_cost(expensive_reliable, {"attempts": 8, "completed": 8, "settled": 0})
    assert reliable_cost < flaky_cost


def test_effective_unit_cost_uses_settled_per_accepted():
    item = {"id": "a", "rate": 100}
    assert effective_unit_cost(item, {"attempts": 4, "completed": 2, "settled": 500}) == 250.0


def test_model_stats_empty_runtime(tmp_path: Path):
    rt = Runtime(tmp_path)
    assert model_stats(rt) == []


def test_audit_release_hygiene_flags_editor_and_dev_leaks():
    dirty = '<!doctype html><html><body><script data-nxs-editor="1"></script><a href="http://127.0.0.1:8080">x</a></body></html>'
    result = audit_release_hygiene(dirty)
    assert result["clean"] is False
    assert any("开发桥" in item for item in result["findings"])
    assert any("本地调试地址" in item for item in result["findings"])


def test_audit_release_hygiene_passes_clean_offline_html():
    clean = "<!doctype html><html><head><style>body{margin:0}</style></head><body><h1>Hello</h1></body></html>"
    result = audit_release_hygiene(clean)
    assert result == {"clean": True, "findings": []}


def test_canvas_studio_backend_slots(tmp_path: Path):
    from gui.web_workbench import WorkbenchBridge

    class _Status:
        def setText(self, _): pass

    fake_win = SimpleNamespace(cwd=tmp_path, engine_cwd=tmp_path, status_left=_Status())
    bridge = WorkbenchBridge.__new__(WorkbenchBridge)
    bridge.window = fake_win
    bridge.demo = False

    # 1. Grill-me keeps questioning and extracts param updates
    raw_q = bridge.grillQuestion("我要一个纯本地离线的暗色桌面工具", "{}", "[]")
    q = json.loads(raw_q)
    assert q["reply"] and q["options"]
    assert q["paramUpdates"]["theme"] == "dark"
    assert q["paramUpdates"]["storage"] == "local_offline"
    assert q["paramUpdates"]["platform"] == "desktop"

    # 2. Save spec doc writes .nexus/spec.md
    res = json.loads(bridge.saveSpecDoc("# 测试规格文档\n- 本地离线"))
    assert res["ok"] is True
    assert (tmp_path / ".nexus" / "spec.md").read_text(encoding="utf-8").startswith("# 测试规格文档")

    # 3. Auto-compose optimal workflow selects tailored topology
    wf = json.loads(bridge.autoComposeWorkflow("修复本地项目中的关键模块 Bug", "auto"))
    assert wf["key"] == "local_fix"
    assert len(wf["nodes"]) == 3 and wf["wires"]
    assert [n["role"] for n in wf["nodes"]] == ["架构规划", "主指挥", "代码实现"]
    assert all(isinstance(n.get("prompt"), str) and n["prompt"].strip() for n in wf["nodes"])

    # 4. Save & list workflow presets
    assert bridge.saveWorkflowPreset("我的测试配方", json.dumps({"nodes": wf["nodes"], "wires": wf["wires"]}))
    presets = json.loads(bridge.listWorkflowPresets())
    assert any(p["name"] == "我的测试配方" for p in presets)

    # 5. Scan project modules
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    scan = json.loads(bridge.scanProjectModules())
    paths = [item["path"] for item in scan["items"]]
    assert "src/" in paths and "README.md" in paths


def test_canvas_workflow_forwards_agent_directives_and_roles(tmp_path: Path):
    from gui.web_workbench import WorkbenchBridge

    selected: list[tuple[str, str]] = []
    submitted: list[tuple[str, str]] = []

    class _Status:
        def setText(self, _): pass

    fake_win = SimpleNamespace(
        cwd=tmp_path,
        engine_cwd=tmp_path,
        _pending=False,
        status_left=_Status(),
        record_event=lambda *a, **kw: None,
        select_engine=lambda role, eng: selected.append((role, eng)),
        set_allow_uncontained_worker=lambda flag: None,
    )
    bridge = WorkbenchBridge.__new__(WorkbenchBridge)
    bridge.window = fake_win
    bridge.demo = True
    bridge.publish = lambda: None
    bridge.submit = lambda text, mode: (submitted.append((text, mode)) or True)

    wf = {
        "nodes": [
            {"id": "n1", "engine": "claude", "role": "架构规划", "prompt": "锁定核心边界与验收口径"},
            {"id": "n2", "engine": "claude", "role": "主指挥", "prompt": "拆出写集互斥的任务清单"},
            {"id": "n3", "engine": "codex", "role": "代码实现", "prompt": "沙箱精准改动并自跑测试"},
        ],
        "wires": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}],
    }
    assert bridge.runCanvasWorkflow(json.dumps(wf, ensure_ascii=False), "修复导出按钮无响应") is True
    assert selected == [("strategist", "claude"), ("commander", "claude"), ("worker", "codex")]
    assert len(submitted) == 1
    body, mode = submitted[0]
    assert mode == "standard"
    assert "【画布多 Agent 协作指令" in body
    assert "[军师 · claude · 架构规划] 锁定核心边界与验收口径" in body
    assert "[主指挥 · claude · 主指挥] 拆出写集互斥的任务清单" in body
    assert "[执行者 · codex · 代码实现] 沙箱精准改动并自跑测试" in body
