# -*- coding: utf-8 -*-
"""Tests for Step 4 (P1-4): 6 native roles, canvas DAG compiler, per-node engine/preview execution, and canvasNodeStates."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock, patch  # noqa: E402

import pytest  # noqa: E402
from PyQt6.QtCore import QObject, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import nxs  # noqa: E402
from gui.editor import INBOX  # noqa: E402
from gui.web_workbench import WorkbenchBridge  # noqa: E402
from nexus_core import dag_engine, dag_workflows  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])


# ---------------------------------------------------------------------------
# 1. T4-A: TaskCard fields, role prompts, and canvas DAG compiler
# ---------------------------------------------------------------------------

def test_native_role_prompts_exist_and_load():
    for filename, marker in (
        ("visual-design.md", "视觉设计专家"),
        ("visual-review.md", "视觉审校专家"),
        ("qa-critic.md", "测试挑错专家"),
    ):
        body = nxs.read_role(filename)
        assert marker in body
        assert "只读" in body


def test_task_card_roundtrip_preserves_native_role_fields_and_legacy_compat(tmp_path: Path):
    card = dag_engine.TaskCard(
        id="20261213-140000-000001-canvas-N01",
        title="视觉审校 · gemini",
        goal="核对深浅色与排版",
        acceptance="给出 pass 或 revise",
        workflow_id="20261213-140000-000001-canvas",
        mode="orchestrate",
        kind="visual_review",
        role_id="visual_review",
        engine="gemini",
        custom_prompt="重点检查移动端 360px 折行",
        canvas_node_id="ag-vr-1",
        attach_preview=True,
    )
    dag_engine.write_cards(tmp_path, [card])
    loaded = dag_engine.load_cards(tmp_path)
    assert len(loaded) == 1
    got = loaded[0]
    assert got.role_id == "visual_review"
    assert got.engine == "gemini"
    assert got.custom_prompt == "重点检查移动端 360px 折行"
    assert got.canvas_node_id == "ag-vr-1"
    assert got.attach_preview is True

    # 向后兼容：旧版 nxs record 缺少新增 5 字段仍可正常解析
    legacy_path = tmp_path / ".nexus" / "tasks" / "TASK-legacy-T01.md"
    legacy_record = {
        "id": "legacy-T01", "title": "旧卡", "goal": "兼容测试", "acceptance": "通过",
        "test_commands": "", "depends_on": [], "status": "pending", "run_id": "",
        "owner": "nxs", "universe": "A", "budget_tokens": 0, "budget_usd": 0.0,
        "workflow_id": "20261210-100000", "mode": "orchestrate", "kind": "work",
        "detail": "", "artifact": "",
    }
    legacy_path.write_text(
        f"# Task: 旧卡\n\n- id: legacy-T01\n- nxs record: {json.dumps(legacy_record)}\n",
        encoding="utf-8",
    )
    parsed = dag_engine.parse_card(legacy_path)
    assert parsed.id == "legacy-T01"
    assert parsed.role_id == ""
    assert parsed.engine == ""
    assert parsed.attach_preview is False


def test_needs_canvas_dag_and_compile_six_roles():
    # 标准 3 棒不触发 DAG（走快速 3 阶段路径）
    standard_nodes = [
        {"id": "n1", "engine": "claude", "role": "架构规划", "prompt": "理清边界"},
        {"id": "n2", "engine": "claude", "role": "主指挥", "prompt": "拆任务"},
        {"id": "n3", "engine": "codex", "role": "代码实现", "prompt": "写代码"},
    ]
    standard_wires = [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}]
    assert dag_workflows.needs_canvas_dag(standard_nodes, standard_wires) is False

    # 同槽双角色（架构规划 + 视觉设计）+ 4 节点触发画布 DAG，互不覆盖引擎
    rich_nodes = [
        {"id": "n-arch", "engine": "claude", "role": "架构规划", "prompt": "锁定状态机"},
        {"id": "n-vis", "engine": "gemini", "role": "视觉设计", "prompt": "定义极简网格与色板"},
        {"id": "n-code", "engine": "codex", "role": "代码实现", "prompt": "按架构与视觉落地"},
        {"id": "n-rev", "engine": "gemini", "role": "视觉审校", "prompt": "查桌面和移动端截图"},
        {"id": "n-qa", "engine": "agy", "role": "测试挑错", "prompt": "红队攻击边界输入"},
    ]
    rich_wires = [
        {"from": "card-spec", "to": "n-arch"},  # 非 Agent 连线应自动忽略
        {"from": "n-arch", "to": "n-vis"},
        {"from": "n-vis", "to": "n-code"},
        {"from": "n-code", "to": "n-rev"},
        {"from": "n-code", "to": "n-qa"},
    ]
    assert dag_workflows.needs_canvas_dag(rich_nodes, rich_wires) is True

    wf_id = "20261213-141000-000001-canvas"
    cards, _ = dag_workflows.compile_canvas_workflow(rich_nodes, rich_wires, "做番茄钟工具", wf_id)
    assert len(cards) == 5
    by_canvas = {c.canvas_node_id: c for c in cards}
    assert by_canvas["n-arch"].engine == "claude" and by_canvas["n-arch"].role_id == "architect"
    assert by_canvas["n-vis"].engine == "gemini" and by_canvas["n-vis"].role_id == "visual_design"
    assert by_canvas["n-code"].engine == "codex" and by_canvas["n-code"].kind == "implementation"
    assert by_canvas["n-rev"].attach_preview is True and by_canvas["n-rev"].engine == "gemini"
    assert by_canvas["n-qa"].attach_preview is True and by_canvas["n-qa"].engine == "agy"
    assert by_canvas["n-rev"].depends_on == (by_canvas["n-code"].id,)
    assert by_canvas["n-qa"].depends_on == (by_canvas["n-code"].id,)

    # 循环连线必须被拒绝
    cyclic_wires = [{"from": "n-arch", "to": "n-vis"}, {"from": "n-vis", "to": "n-arch"}]
    with pytest.raises(dag_engine.DagError, match="循环"):
        dag_workflows.compile_canvas_workflow(rich_nodes[:2], cyclic_wires, "循环测试", wf_id)


# ---------------------------------------------------------------------------
# 2. T4-B: nxs._run_dag_cards per-node engine, role prompts, preview capture & /dag --file
# ---------------------------------------------------------------------------

def test_run_dag_cards_executes_distinct_engines_prompts_and_preview_evidence(tmp_path: Path):
    wf_id = "20261213-141500-000002-canvas"
    run_dir = tmp_path / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "番茄钟", "stages": {}})

    nodes = [
        {"id": "n-arch", "engine": "claude", "role": "架构规划", "prompt": "定义计时状态机"},
        {"id": "n-vis", "engine": "gemini", "role": "视觉设计", "prompt": "设计留白与字号阶梯"},
        {"id": "n-code", "engine": "codex", "role": "代码实现", "prompt": "输出可运行单文件"},
        {"id": "n-rev", "engine": "gemini", "role": "视觉审校", "prompt": "核对多视口截图"},
        {"id": "n-qa", "engine": "agy", "role": "测试挑错", "prompt": "测试极值与中断"},
    ]
    wires = [
        {"from": "n-arch", "to": "n-vis"},
        {"from": "n-vis", "to": "n-code"},
        {"from": "n-code", "to": "n-rev"},
        {"from": "n-rev", "to": "n-qa"},
    ]
    cards, constraints = dag_workflows.compile_canvas_workflow(nodes, wires, "番茄钟应用", wf_id)
    (run_dir / "dag-plan.json").write_text(
        json.dumps({"goal": "番茄钟应用", "mode": "orchestrate", "constraints": constraints,
                    "tasks": [c.as_dict() for c in cards]}, ensure_ascii=False),
        encoding="utf-8",
    )

    readonly_calls: list[tuple[str, str, bool, str]] = []
    work_calls: list[tuple[str, list[str]]] = []
    preview_captured: list[str] = []

    def fake_readonly(cwd, card, prompt, review, attempt, cancel=None, *, cli="codex"):
        readonly_calls.append((card.canvas_node_id, cli, review, prompt))
        if review:
            return {"verdict": "pass", "summary": f"{card.role_id} ok", "evidence": ["desktop-1280x800.png"]}
        return {"summary": f"{card.role_id} spec", "evidence": ["nxs-preview.html"]}

    def fake_execute(card_args, card_slots, cwd, goal):
        work_calls.append((goal, list(card_slots["worker"])))
        return 0

    def fake_preview(cwd, wf_dir, card):
        preview_captured.append(card.canvas_node_id)
        return {
            "preview_html": "nxs-preview.html",
            "screenshots": [{"name": "desktop-1280x800.png", "viewport": "1280x800", "path": "shot.png"}],
            "note": "",
        }

    args = nxs.parse_args(["--auto"])
    slots = {"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"], "assistant": ["codex"]}
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_dag_readonly", side_effect=fake_readonly),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "_capture_preview_evidence", side_effect=fake_preview),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, tmp_path, cards)

    assert rc == 0
    # 四个只读角色均用各自指定引擎，互不覆盖
    assert [(cid, cli, rev) for cid, cli, rev, _ in readonly_calls] == [
        ("n-arch", "claude", False),
        ("n-vis", "gemini", False),
        ("n-rev", "gemini", True),
        ("n-qa", "agy", True),
    ]
    # 角色专用提示词与截图证据正确注入
    prompts_by_id = {cid: p for cid, _, _, p in readonly_calls}
    assert "视觉设计专家" in prompts_by_id["n-vis"]
    assert "视觉审校专家" in prompts_by_id["n-rev"]
    assert "desktop-1280x800.png" in prompts_by_id["n-rev"]
    assert "测试挑错专家" in prompts_by_id["n-qa"]
    assert preview_captured == ["n-rev", "n-qa"]
    assert len(work_calls) == 1 and work_calls[0][1] == ["codex"]


def test_visual_review_revise_verdict_fails_card_and_blocks_downstream(tmp_path: Path):
    wf_id = "20261213-142000-000003-canvas"
    run_dir = tmp_path / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "审校拦截", "stages": {}})

    nodes = [
        {"id": "n-rev", "engine": "gemini", "role": "视觉审校", "prompt": "查对比度"},
        {"id": "n-qa", "engine": "agy", "role": "测试挑错", "prompt": "后续红队"},
    ]
    cards, _ = dag_workflows.compile_canvas_workflow(nodes, [{"from": "n-rev", "to": "n-qa"}], "审校", wf_id)

    def fake_readonly(cwd, card, prompt, review, attempt, cancel=None, *, cli="codex"):
        return {"verdict": "revise", "summary": "暗色模式文字对比度不足", "evidence": ["desktop-1280x800.png"]}

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_dag_readonly", side_effect=fake_readonly),
        patch.object(nxs, "_capture_preview_evidence", return_value={"preview_html": "", "screenshots": [], "note": ""}),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, tmp_path, cards)

    assert rc == 1
    by_canvas = {c.canvas_node_id: c for c in cards}
    assert by_canvas["n-rev"].status == "failed"
    assert "视觉审校退回" in by_canvas["n-rev"].detail
    assert by_canvas["n-qa"].status == "blocked"


def test_interactive_dag_file_command_dispatches_to_run_dag_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_GUI", "1")
    plan_file = tmp_path / "my plan.json"
    plan_file.write_text('{"tasks":[]}', encoding="utf-8")

    INBOX.reset()
    INBOX.submit(f'/dag --file "{plan_file}"')
    INBOX.eof()
    seen: list[Path] = []
    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    try:
        with (
            patch.object(nxs, "_run_dag_file", side_effect=lambda _a, _s, _c, p: (seen.append(p) or 0)),
            patch.object(nxs, "cprint"),
            patch.object(nxs, "render_home"),
        ):
            rc = nxs._interactive_session(args, slots, tmp_path)
        assert rc == 0
        assert seen == [plan_file]
    finally:
        INBOX.reset()


# ---------------------------------------------------------------------------
# 3. T4-B: WorkbenchBridge compiles multi-role canvas DAG & streams canvasNodeStates
# ---------------------------------------------------------------------------

class _FakeWeb(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.activate = MagicMock()
        self.sync_poll_rate = MagicMock()


def test_workbench_bridge_compiles_multi_role_canvas_dag_and_emits_node_states(tmp_path: Path):
    submitted: list[tuple[str, str]] = []
    selected: list[tuple[str, str]] = []

    def make_card(key: str, index: int):
        return types.SimpleNamespace(
            view=types.SimpleNamespace(
                status="idle", engine="codex", index=index, name=key, sub=key.upper(),
                baton=False, elapsed=0.0, attempt=1, stamp="", error="",
            ),
            _content_rows=[],
            stream=types.SimpleNamespace(toPlainText=lambda: ""),
        )

    window = types.SimpleNamespace(
        cwd=tmp_path,
        engine_cwd=tmp_path,
        _running=False,
        _pending=0,
        _stage_index=0,
        _pending_run_id="",
        _recent_events=[],
        _last_terminal_line="",
        _board=False,
        _dag_catalog=[],
        _dag_selected="",
        _selected_cp=None,
        _next_engine=None,
        _stage_started_at={},
        current=None,
        slots={"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"]},
        lanes=types.SimpleNamespace(cards={
            "strategist": make_card("strategist", 1),
            "commander": make_card("commander", 2),
            "worker": make_card("worker", 3),
        }),
        status_left=types.SimpleNamespace(text=lambda: "", setText=lambda _v: None),
        title=types.SimpleNamespace(capsule=types.SimpleNamespace(
            busy=types.SimpleNamespace(isHidden=lambda: True),
            run=types.SimpleNamespace(text=lambda: ""),
        )),
        timeline=types.SimpleNamespace(progress=0.0, ticks=[], human=[]),
        board=types.SimpleNamespace(cards={}, _rects={}, card=lambda _id: None),
        isVisible=lambda: True,
        record_event=lambda *_a, **_kw: None,
        select_engine=lambda role, eng: selected.append((role, eng)),
        set_allow_uncontained_worker=MagicMock(),
    )
    bridge = WorkbenchBridge(window, _FakeWeb(), demo=False)
    bridge.submit = lambda text, mode: (submitted.append((text, mode)) or True)
    deltas: list[str] = []
    bridge.deltaUpdated.connect(deltas.append)

    INBOX.reset()
    try:
        bridge.ready()
        wf = {
            "nodes": [
                {"id": "ag-1", "engine": "claude", "role": "架构规划", "prompt": "梳理架构"},
                {"id": "ag-2", "engine": "gemini", "role": "视觉设计", "prompt": "设计界面"},
                {"id": "ag-3", "engine": "codex", "role": "代码实现", "prompt": "编码落地"},
                {"id": "ag-4", "engine": "gemini", "role": "视觉审校", "prompt": "视觉把关"},
            ],
            "wires": [
                {"from": "ag-1", "to": "ag-2"},
                {"from": "ag-2", "to": "ag-3"},
                {"from": "ag-3", "to": "ag-4"},
            ],
        }
        with patch("guard_bridge.preflight", return_value=(True, "")):
            ok = bridge.runCanvasWorkflow(json.dumps(wf, ensure_ascii=False), "新建番茄钟")
        assert ok is True
        # 4 角色编译为独立 DAG，不再走 select_engine 互相覆盖同槽
        assert selected == []
        assert len(submitted) == 1
        cmd_text, _ = submitted[0]
        assert cmd_text.startswith('/dag --file "')
        plan_path = Path(cmd_text.removeprefix('/dag --file "').rstrip('"'))
        assert plan_path.is_file()
        assert (plan_path.parent / "state.json").is_file()

        # snapshot 暴露逐节点独立状态
        snap = bridge.snapshot()
        ns = snap["canvasNodeStates"]
        assert set(ns.keys()) == {"ag-1", "ag-2", "ag-3", "ag-4"}
        assert ns["ag-1"]["engine"] == "claude" and ns["ag-2"]["engine"] == "gemini"
        assert ns["ag-4"]["roleId"] == "visual_review"

        # 模拟节点 2 更新状态 → deltaUpdated 精准下发 canvasNodeStates 增量
        cards = dag_engine.load_cards(tmp_path)
        for c in cards:
            if c.canvas_node_id == "ag-2":
                c.status = "running"
                c.detail = "视觉设计规范撰写中"
                dag_engine.write_cards(tmp_path, [c])
        bridge.publish()
        assert deltas
        latest_delta = json.loads(deltas[-1])
        assert latest_delta["patch"]["canvasNodeStates"]["ag-2"]["status"] == "running"
        assert latest_delta["patch"]["canvasNodeStates"]["ag-2"]["detail"] == "视觉设计规范撰写中"

        # dagDetails 即使不在 DAG 看板也能按 cardId 读取该节点详情
        detail = json.loads(bridge.dagDetails(ns["ag-2"]["cardId"]))
        assert detail["detail"] == "视觉设计规范撰写中"
    finally:
        INBOX.reset()
