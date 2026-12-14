# -*- coding: utf-8 -*-
"""Tests for Taste & Pitfall Memory distilled from shadow diffs and .agents/skills."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import nxs
from gui.web_workbench import WorkbenchBridge
from nexus_core import dag_workflows, taste_memory


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@nxs.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "nxs"], check=True, capture_output=True)
    (root / "ui.css").write_text(".panel {\n  border-radius: 16px;\n}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "ui.css"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "init"], check=True, capture_output=True)
    return root


def _make_bridge(root: Path) -> WorkbenchBridge:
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
    bridge = WorkbenchBridge(win, None, demo=False)
    bridge.publish = lambda: None
    return bridge


def test_distill_approve_disable_and_scoped_prompt_injection(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    # 准备 .agents/INDEX.md 技能索引供按需触发
    agents_dir = repo / ".agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "INDEX.md").write_text(
        "# Memory index\n\n"
        "ID | 标签 | 状态 | 触发条件 | 路径\n"
        "--- | --- | --- | --- | ---\n"
        "mem-test-1 | ui-fix | active | 连续任务验收或样式调整 | skills/mem-test-1.md\n",
        encoding="utf-8",
    )

    # 模拟 ShadowWatcher 基线与人类手改
    from nexus_core import shadow_watcher
    shadow_watcher.mark_run_start(repo, "run-1")
    (repo / "ui.css").write_text(".panel {\n  border-radius: 6px;\n}\n", encoding="utf-8")
    shadow_watcher.snapshot(repo, force=True, kind="human", run_id="run-1")

    distilled = taste_memory.distill_from_shadow(repo, run_id="run-1")
    assert distilled["ok"] is True and distilled["added"] >= 1
    entry = distilled["entries"][0]
    assert entry["status"] == "pending"
    assert "ui.css" in entry["files"]

    # 未批准（pending）时不会注入上下文
    assert taste_memory.build_prompt_context(repo, "优化 ui.css 样式", role="strategist") == ""

    # 批准后按上下文命中注入军师/执行者
    taste_memory.set_entry_status(repo, entry["id"], "approved")
    strat_ctx = taste_memory.build_prompt_context(repo, "重构 ui.css 样式调整与边框", role="strategist")
    assert entry["id"] in strat_ctx and "军师" in strat_ctx and "mem-test-1" in strat_ctx

    worker_ctx = taste_memory.build_prompt_context(repo, "更新 ui.css 样式", role="worker")
    assert entry["id"] in worker_ctx and "执行者" in worker_ctx

    # 无关上下文时不误注入专属文件记忆
    assert taste_memory.build_prompt_context(repo, "编写后端数据库迁移", role="worker") == ""

    # 停用后立即停止注入
    taste_memory.set_entry_status(repo, entry["id"], "disabled")
    assert taste_memory.build_prompt_context(repo, "重构 ui.css 边框", role="strategist") == ""


def test_bridge_taste_memory_management_and_dag_worker_injection(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    from nexus_core import shadow_watcher
    shadow_watcher.mark_run_start(repo, "run-a")
    (repo / "ui.css").write_text(".panel {\n  border-radius: 8px;\n}\n", encoding="utf-8")
    shadow_watcher.snapshot(repo, force=True, kind="human", run_id="run-a")

    bridge = _make_bridge(repo)
    listed = json.loads(bridge.tasteMemories())
    assert listed["ok"] is True and listed["canManage"] is True
    mem_id = listed["entries"][0]["id"]
    assert listed["entries"][0]["status"] == "pending"

    approved = json.loads(bridge.setTasteMemoryStatus(mem_id, "approved"))
    assert approved["ok"] is True and approved["entry"]["status"] == "approved"

    # 验证 DAG 执行卡在拼装 goal 时注入已批准记忆
    wf_id = "20261213-225500-000001-taste"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "调整 ui.css", "stages": {}})
    plan_json = json.dumps({
        "mode": "orchestrate",
        "tasks": [{"id": "T1", "title": "调整 ui.css 视觉", "goal": "调整 ui.css 圆角", "acceptance": "完成"}],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "orchestrate", wf_id, final_review=False)

    seen_goals: list[str] = []

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        seen_goals.append(goal)
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, repo, cards)

    assert rc == 0 and len(seen_goals) == 1
    assert mem_id in seen_goals[0] and "项目品味与防坑记忆库" in seen_goals[0]

    # 前端契约断言
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "workbench.js").read_text(encoding="utf-8")
    assert 'id="taste-memory"' in html and 'id="taste-body"' in html
    assert "backend.tasteMemories(" in js and "backend.setTasteMemoryStatus(" in js
    assert "backend.promoteTasteMemory(" in js


def test_promote_to_skill_idempotent_bidirectional_sync_and_bridge(tmp_path: Path):
    import pytest
    from nexus_core import shadow_watcher

    repo = _init_repo(tmp_path / "repo")
    shadow_watcher.mark_run_start(repo, "run-p2")
    (repo / "ui.css").write_text(".panel {\n  border-radius: 4px;\n}\n", encoding="utf-8")
    shadow_watcher.snapshot(repo, force=True, kind="human", run_id="run-p2")

    distilled = taste_memory.distill_from_shadow(repo, run_id="run-p2")
    mem_id = distilled["entries"][0]["id"]

    # 未批准条目禁止晋升
    with pytest.raises(ValueError):
        taste_memory.promote_to_skill(repo, mem_id)

    taste_memory.set_entry_status(repo, mem_id, "approved")
    promoted = taste_memory.promote_to_skill(repo, mem_id, domains=("ui", "render"), skill_type="pitfall")
    assert promoted["ok"] is True
    assert promoted["skillPath"] == f".agents/skills/{mem_id}.md"
    assert promoted["entry"]["promotedSkillPath"] == f".agents/skills/{mem_id}.md"

    skill_file = repo / ".agents" / "skills" / f"{mem_id}.md"
    assert skill_file.is_file()
    skill_text = skill_file.read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert f'id: "{mem_id}"' in skill_text
    assert 'type: "pitfall"' in skill_text
    assert 'status: "active"' in skill_text
    assert "结论\n" in skill_text

    index_file = repo / ".agents" / "INDEX.md"
    assert index_file.is_file()
    idx_lines = [ln for ln in index_file.read_text(encoding="utf-8").splitlines() if mem_id in ln]
    assert len(idx_lines) == 1 and "active" in idx_lines[0]

    # 幂等重复晋升不产生重复索引行
    taste_memory.promote_to_skill(repo, mem_id)
    idx_lines2 = [ln for ln in index_file.read_text(encoding="utf-8").splitlines() if mem_id in ln]
    assert len(idx_lines2) == 1

    # 上下文注入对已晋升同 ID 条目去重，不出现重复两遍
    ctx = taste_memory.build_prompt_context(repo, "修改 ui.css 圆角", role="strategist")
    assert ctx.count(mem_id) == 1

    # 双向同步：停用后 .agents/INDEX.md 同步变为 disabled，重新启用恢复 active
    taste_memory.set_entry_status(repo, mem_id, "disabled")
    assert all(row["id"] != mem_id for row in taste_memory.load_skill_index_entries(repo))
    assert "disabled" in index_file.read_text(encoding="utf-8")

    taste_memory.set_entry_status(repo, mem_id, "approved")
    assert any(row["id"] == mem_id for row in taste_memory.load_skill_index_entries(repo))

    # Bridge 晋升与查看模式拦截
    bridge = _make_bridge(repo)
    res_ok = json.loads(bridge.promoteTasteMemory(mem_id))
    assert res_ok["ok"] is True and res_ok["skillPath"] == f".agents/skills/{mem_id}.md"

    bridge.window.engine_cwd = tmp_path / "other"
    res_denied = json.loads(bridge.promoteTasteMemory(mem_id))
    assert res_denied["ok"] is False and "查看模式" in res_denied["error"]
