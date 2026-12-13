# -*- coding: utf-8 -*-
"""Tests for Step 2 (P0-2): GUI full-stage lossless mid-flight steering."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import io  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock, patch  # noqa: E402

import pytest  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import nxs  # noqa: E402
from gui.editor import GuiInbox, INBOX  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])


# ---------------------------------------------------------------------------
# 1. GuiInbox stage steer queue semantics
# ---------------------------------------------------------------------------

def test_gui_inbox_stage_steer_fifo_wildcard_cancel_and_reset():
    box = GuiInbox()
    assert box.queue_stage_steer("commander", "   ") is None

    e1 = box.queue_stage_steer("commander", "先保留现有 API")
    e2 = box.queue_stage_steer("*", "全局禁止新增依赖")
    e3 = box.queue_stage_steer("commander", "补充回归测试")
    e4 = box.queue_stage_steer("worker", "保持单文件输出")

    assert e1 and e2 and e3 and e4
    pending = box.pending_steers()
    assert [row["id"] for row in pending] == [e1["id"], e2["id"], e3["id"], e4["id"]]

    # 撤回其中一条
    assert box.remove_stage_steer(e3["id"]) is True
    assert box.remove_stage_steer("st-missing") is False

    # 弹出 commander 时同时原子取出通配 '*'，按提交顺序返回，不影响 worker
    popped = box.pop_stage_steers("commander")
    assert popped == ["先保留现有 API", "全局禁止新增依赖"]
    assert box.pop_stage_steers("commander") == []

    # worker 仍保留
    assert [row["stage_key"] for row in box.pending_steers()] == ["worker"]

    # reset() 清空全部未消费纠偏
    box.reset()
    assert box.pending_steers() == []


# ---------------------------------------------------------------------------
# 2. nxs.run_stage & /resume <run_id> --stage <N> consumption
# ---------------------------------------------------------------------------

def test_run_stage_consumes_queued_gui_stage_steers(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_GUI", "1")
    INBOX.clear_stage_steers()
    try:
        INBOX.queue_stage_steer("commander", "【船长实时纠偏】只修改 gui/ 目录，不要碰 nexus_core")
        stage = {
            "key": "commander",
            "name": "主指挥",
            "slot": "commander",
            "role": "commander.md",
            "out": "02-plan.md",
            "timeout": 30,
            "gate": False,
            "readonly": True,
            "cli": "codex",
        }
        state = {"stages": {}}
        captured_prompts: list[str] = []

        def fake_build_cmd(st, prompt, cwd, prompt_file, ctx):
            captured_prompts.append(prompt)
            return [st["cli"]]

        with (
            patch.object(nxs, "needs_file_prompt", return_value=False),
            patch.object(nxs, "build_cmd", side_effect=fake_build_cmd),
            patch.object(nxs, "stream_run", return_value=(0, "## 目标\n完成\n", False)),
            patch.object(nxs, "cprint"),
        ):
            status, _ = nxs.run_stage(
                1, stage, tmp_path, tmp_path, "需求", {"01-brief.md": "brief"}, "",
                0, True, False, io.StringIO(), state, verbose=False,
            )

        assert status == "ok"
        assert len(captured_prompts) == 1
        assert "只修改 gui/ 目录，不要碰 nexus_core" in captured_prompts[0]
        assert INBOX.pending_steers() == []
    finally:
        INBOX.clear_stage_steers()


def test_interactive_resume_with_stage_override_preserves_upstream(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_GUI", "1")
    run_id = "20261213-130000-000001-steer"
    run_dir = tmp_path / ".nexus" / "runs" / run_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {
        "phase": "aborted",
        "requirement": "原始需求",
        "stages": {
            "strategist": {"status": "ok", "cli": "agy"},
            "commander": {"status": "aborted", "cli": "codex"},
        },
    })
    (run_dir / "01-brief.md").write_text("已完成的军师交接书", encoding="utf-8")

    INBOX.reset()
    INBOX.submit(f"/resume {run_id} --stage 2")
    INBOX.eof()

    captured: list[tuple[object, str]] = []

    def fake_execute(task_args, slots, cwd, text, skill_text="", **kwargs):
        captured.append((task_args, text))
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    try:
        with (
            patch.object(nxs, "_execute", side_effect=fake_execute),
            patch.object(nxs, "cprint"),
            patch.object(nxs, "render_home"),
        ):
            rc = nxs._interactive_session(args, slots, tmp_path)
        assert rc == 0
        assert len(captured) == 1
        called_args, _ = captured[0]
        assert called_args.run_id == run_id
        assert called_args.stage == 2
        assert called_args.resume is False
    finally:
        INBOX.reset()


# ---------------------------------------------------------------------------
# 3. WorkbenchBridge 3-tier lossless steering (L1 / L2 / L3 / cancelSteer)
# ---------------------------------------------------------------------------

def _make_fake_bridge(tmp_path: Path, *, running_stage: str = "strategist", worker_engine: str = "codex"):
    from gui.web_workbench import WorkbenchBridge

    def make_card(status: str, engine: str):
        return types.SimpleNamespace(
            view=types.SimpleNamespace(
                status=status,
                engine=engine,
                index=1,
                name=engine,
                sub="",
                baton=status == "running",
                elapsed=0.0,
                attempt=1,
                stamp="",
                error="",
            ),
            _content_rows=[],
            stream=MagicMock(),
        )

    cards = {
        "strategist": make_card("running" if running_stage == "strategist" else "done", "agy"),
        "commander": make_card("running" if running_stage == "commander" else ("idle" if running_stage == "strategist" else "done"), "claude"),
        "worker": make_card("running" if running_stage == "worker" else "idle", worker_engine),
    }

    submitted: list[str] = []
    interrupted: list[bool] = []
    gate_answers: list[tuple[str, str]] = []
    events: list[tuple[str, str, str]] = []

    window = types.SimpleNamespace(
        cwd=tmp_path,
        engine_cwd=tmp_path,
        _running=bool(running_stage),
        _pending=0,
        _stage_index={"strategist": 0, "commander": 1, "worker": 2}.get(running_stage, 0),
        _pending_run_id="",
        _recent_events=[],
        _board=False,
        _dag_catalog=[],
        _dag_selected="",
        _selected_cp=None,
        _next_engine=None,
        _stage_started_at={},
        current=None,
        slots={"strategist": ["agy"], "commander": ["claude"], "worker": [worker_engine]},
        lanes=types.SimpleNamespace(cards=cards),
        status_left=MagicMock(text=MagicMock(return_value="")),
        title=types.SimpleNamespace(capsule=types.SimpleNamespace(
            busy=types.SimpleNamespace(isHidden=lambda: True),
            run=types.SimpleNamespace(text=lambda: ""),
        )),
        timeline=types.SimpleNamespace(progress=0.0, ticks=[], human=[]),
        isVisible=lambda: False,
        select_engine=MagicMock(),
        set_allow_uncontained_worker=MagicMock(),
        record_event=lambda text, level="info", stage="": events.append((text, level, stage)),
        _interrupt=lambda: interrupted.append(True),
        _submit=lambda text: (submitted.append(text) or True),
        _gate_answer=lambda key, note="": gate_answers.append((key, note)),
    )
    bridge = WorkbenchBridge(window, None, demo=False)
    return bridge, window, submitted, interrupted, gate_answers, events


def test_bridge_l1_live_steer_works_even_with_runtime_db(tmp_path: Path):
    # 存在 .nexus/product/runtime.db 时也不应阻断 Codex worker 热注入
    (tmp_path / ".nexus" / "product").mkdir(parents=True)
    (tmp_path / ".nexus" / "product" / "runtime.db").write_bytes(b"sqlite")

    bridge, _, submitted, interrupted, _, events = _make_fake_bridge(
        tmp_path, running_stage="worker", worker_engine="codex"
    )
    INBOX.reset()
    runtime_q = INBOX.acquire_runtime_input()
    try:
        res = json.loads(bridge.steerCurrent("把按钮圆角改成 8px", "auto"))
        assert res["ok"] is True
        assert res["mode"] == "live_steer"
        assert res["stageKey"] == "worker"
        ev = runtime_q.get_nowait()
        assert ev.kind == "steer"
        assert ev.key == "把按钮圆角改成 8px"
        assert interrupted == []
        assert submitted == []
        assert any("热纠偏" in e[0] for e in events)
    finally:
        INBOX.release_runtime_input(runtime_q)
        INBOX.reset()


def test_bridge_l2_next_stage_steer_and_cancel(tmp_path: Path):
    bridge, _, submitted, interrupted, _, _ = _make_fake_bridge(
        tmp_path, running_stage="strategist"
    )
    INBOX.reset()
    try:
        # 1) Alt+Enter (steerCurrent auto) 正在跑军师 → 无损挂给下一棒主指挥，不中断
        res1 = json.loads(bridge.steerCurrent("主指挥拆卡时保留离线模式", "auto"))
        assert res1["ok"] is True
        assert res1["mode"] == "next_stage_steer"
        assert res1["stageKey"] == "commander"
        assert res1["steerId"].startswith("st-")
        assert interrupted == []
        assert submitted == []

        # 2) @执行者 点名未来阶段 → 无损挂给执行者，不中断
        res2 = json.loads(bridge.steerAgent("codex", "代码实现", "worker", "加单元测试"))
        assert res2["ok"] is True
        assert res2["mode"] == "next_stage_steer"
        assert res2["stageKey"] == "worker"
        assert interrupted == []
        assert submitted == []

        # 3) snapshot 暴露 pendingSteers，且 cancelSteer 可精准撤回
        snap = bridge.snapshot()
        assert len(snap["pendingSteers"]) == 2
        assert bridge.cancelSteer(res1["steerId"]) is True
        assert [row["stage_key"] for row in INBOX.pending_steers()] == ["worker"]
    finally:
        INBOX.reset()


def test_bridge_l3_stage_restart_steer_preserves_run_id_and_upstream(tmp_path: Path):
    run_id = "20261213-131500-000002-l3"
    run_dir = tmp_path / ".nexus" / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text('{"phase":"running","stages":{}}', encoding="utf-8")

    bridge, window, submitted, interrupted, _, _ = _make_fake_bridge(
        tmp_path, running_stage="commander"
    )
    window.current = types.SimpleNamespace(
        run_id=run_id, title="任务", phase="running", result_status="running",
        total_seconds=5.0, active=True, stages={}, checkpoints=[],
    )
    INBOX.reset()
    try:
        # 纠正正在跑的主指挥 → L3 原棒重跑第 2 棒，保留 run_id 与上游 01-brief.md
        res = json.loads(bridge.steerAgent("claude", "主指挥", "commander", "改用最小改动方案"))
        assert res["ok"] is True
        assert res["mode"] == "stage_restart_steer"
        assert res["runId"] == run_id
        assert res["stageNum"] == 2
        assert interrupted == [True]
        assert submitted == [f"/resume {run_id} --stage 2"]
        queued = INBOX.pop_stage_steers("commander")
        assert len(queued) == 1 and "改用最小改动方案" in queued[0]
    finally:
        INBOX.reset()


def test_bridge_waypoint_gate_steer_routes_to_gate_retry(tmp_path: Path):
    bridge, window, submitted, interrupted, gate_answers, _ = _make_fake_bridge(
        tmp_path, running_stage="commander"
    )
    window._pending = 1
    INBOX.reset()
    INBOX.pending_gate = {"kind": "waypoint", "stage_key": "commander", "stage_name": "主指挥", "engine": "claude"}
    try:
        res = json.loads(bridge.steerCurrent("去掉非必要的文件改动", "auto"))
        assert res["ok"] is True
        assert res["mode"] == "waypoint_retry"
        assert len(gate_answers) == 1
        assert gate_answers[0][0] == "e"
        assert "去掉非必要的文件改动" in gate_answers[0][1]
        assert interrupted == []
        assert submitted == []
    finally:
        INBOX.reset()


def test_worker_stage_consumes_queued_gui_stage_steers(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_GUI", "1")
    INBOX.clear_stage_steers()
    try:
        INBOX.queue_stage_steer("worker", "【船长实时纠偏】保留原有 CLI 参数兼容")
        stage = {
            "key": "worker",
            "name": "执行者",
            "slot": "worker",
            "role": "executor.md",
            "out": "03-exec.md",
            "timeout": 30,
            "gate": False,
            "readonly": False,
            "cli": "codex",
        }
        seen_notes: list[str] = []

        def fake_worker_stage(*args, **kwargs):
            seen_notes.append(kwargs.get("runtime_note", ""))
            return "ok", "worker done"

        with (
            patch.object(nxs, "run_worker_stage", side_effect=fake_worker_stage),
            patch.object(nxs, "cprint"),
        ):
            status, out = nxs.run_stage(
                2, stage, tmp_path, tmp_path, "需求", {"02-plan.md": "plan"}, "",
                0, True, False, io.StringIO(), {"stages": {}},
                runtime_note="已有备注",
            )

        assert status == "ok" and out == "worker done"
        assert len(seen_notes) == 1
        assert "已有备注" in seen_notes[0]
        assert "保留原有 CLI 参数兼容" in seen_notes[0]
        assert INBOX.pending_steers() == []
    finally:
        INBOX.clear_stage_steers()


def test_interactive_stage_command_accepts_explicit_run_id(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_GUI", "1")
    run_id = "20261213-132000-000003-stage"
    INBOX.reset()
    INBOX.submit(f"/stage 3 {run_id}")
    INBOX.eof()

    captured: list[object] = []

    def fake_execute(task_args, slots, cwd, text, skill_text="", **kwargs):
        captured.append(task_args)
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    try:
        with (
            patch.object(nxs, "_execute", side_effect=fake_execute),
            patch.object(nxs, "cprint"),
            patch.object(nxs, "render_home"),
        ):
            rc = nxs._interactive_session(args, slots, tmp_path)
        assert rc == 0
        assert len(captured) == 1
        assert captured[0].stage == 3
        assert captured[0].run_id == run_id
    finally:
        INBOX.reset()


def test_bridge_steer_current_restart_and_safety_guards(tmp_path: Path):
    run_id = "20261213-132500-000004-rst"
    run_dir = tmp_path / ".nexus" / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text('{"phase":"running","stages":{}}', encoding="utf-8")

    bridge, window, submitted, interrupted, _, _ = _make_fake_bridge(
        tmp_path, running_stage="strategist"
    )
    window.current = types.SimpleNamespace(
        run_id=run_id, title="任务", phase="running", result_status="running",
        total_seconds=3.0, active=True, stages={}, checkpoints=[],
    )
    INBOX.reset()
    try:
        # 1) steerCurrent(mode="restart") 显式要求原棒重跑当前第 1 棒
        res = json.loads(bridge.steerCurrent("重新聚焦核心痛点", "restart"))
        assert res["ok"] is True
        assert res["mode"] == "stage_restart_steer"
        assert res["stageNum"] == 1
        assert res["runId"] == run_id
        assert interrupted == [True]
        assert submitted == [f"/resume {run_id} --stage 1"]

        # 2) 高危审批门禁期间拒绝纠偏
        window._pending = 1
        INBOX.pending_gate = {"kind": "approval", "command": "Remove-Item -Recurse"}
        blocked_gate = json.loads(bridge.steerCurrent("绕过审批", "auto"))
        assert blocked_gate["ok"] is False
        assert "审批" in blocked_gate["error"]

        # 3) 查看模式（cwd != engine_cwd）拒绝纠偏
        window._pending = 0
        INBOX.pending_gate = None
        other_dir = tmp_path / "other"
        other_dir.mkdir()
        window.engine_cwd = other_dir
        blocked_view = json.loads(bridge.steerCurrent("修改内容", "auto"))
        assert blocked_view["ok"] is False
        assert "查看模式" in blocked_view["error"]
    finally:
        INBOX.reset()
