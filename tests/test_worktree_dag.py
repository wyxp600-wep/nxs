# -*- coding: utf-8 -*-
"""Tests for Step 9 (P2-2): Wave-based concurrent worktree/race DAG execution in DagRunner and nxs."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading
from unittest.mock import patch

import nxs
from nexus_core import dag_engine, dag_workflows, worktree_pool
from nexus_core.product import Product


def _git(cwd: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (root / "src" / "b.py").write_text("B = 2\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")
    return root


def test_dag_runner_parallel_waves_respect_disjoint_write_scopes(tmp_path: Path):
    # T1 与 T2 写集互斥 → 同一并发波次；T3 与 T1 重叠 → 延后至下一轮串行
    cards = [
        dag_engine.TaskCard(id="T1", title="改 A", goal="a", isolation="worktree", write_scope=("src/a.py",)),
        dag_engine.TaskCard(id="T2", title="改 B", goal="b", isolation="worktree", write_scope=("src/b.py",)),
        dag_engine.TaskCard(id="T3", title="也改 A", goal="a2", isolation="worktree", write_scope=("src/a.py",)),
    ]
    waves: list[list[str]] = []
    serials: list[str] = []

    def run_parallel(group):
        waves.append([c.id for c in group])
        return [(c, (True, "ok")) for c in group]

    def run_task(card):
        serials.append(card.id)
        return True, "ok"

    results = dag_engine.DagRunner(tmp_path).run(cards, run_task, run_parallel=run_parallel)
    assert all(r.ok for r in results)
    assert waves == [["T1", "T2"]]
    assert serials == ["T3"]


def test_run_dag_cards_concurrent_worktree_writes_merge_cleanly(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wf_id = "20261213-171000-000001-wt"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "并发写", "stages": {}})

    cards = [
        dag_engine.TaskCard(
            id=f"{wf_id}-T01", title="更新 A", goal="修改 src/a.py", acceptance="A=10",
            workflow_id=wf_id, mode="orchestrate", kind="implementation",
            isolation="worktree", write_scope=("src/a.py",),
        ),
        dag_engine.TaskCard(
            id=f"{wf_id}-T02", title="更新 B", goal="修改 src/b.py", acceptance="B=20",
            workflow_id=wf_id, mode="orchestrate", kind="implementation",
            isolation="worktree", write_scope=("src/b.py",),
        ),
    ]

    barrier = threading.Barrier(2, timeout=5)
    seen_cwds: list[Path] = []
    lock = threading.Lock()

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        assert getattr(card_args, "_dag_worktree_managed", False) is True
        with lock:
            seen_cwds.append(exec_cwd)
        barrier.wait()
        if "src/a.py" in goal:
            (exec_cwd / "src" / "a.py").write_text("A = 10\n", encoding="utf-8")
        else:
            (exec_cwd / "src" / "b.py").write_text("B = 20\n", encoding="utf-8")
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, repo, cards)

    assert rc == 0
    # 两个任务确实在不同 worktree 目录真正并发执行
    assert len(seen_cwds) == 2 and seen_cwds[0] != seen_cwds[1]
    assert all(p.parent.name == ".worktrees" for p in seen_cwds)
    # 两个分支的改动都已安全合入主工作区，且 worktree 已清理
    assert (repo / "src" / "a.py").read_text(encoding="utf-8") == "A = 10\n"
    assert (repo / "src" / "b.py").read_text(encoding="utf-8") == "B = 20\n"
    assert not any((repo / ".worktrees").glob("*"))


def test_race_mode_registers_multiple_candidates_without_mutating_main_workspace(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wf_id = "20261213-171500-000002-race"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "双方案赛马", "stages": {}})

    plan_json = json.dumps({
        "mode": "race",
        "constraints": ["离线运行"],
        "tasks": [
            {"id": "R1", "title": "方案甲", "goal": "极简风外壳", "acceptance": "可运行"},
            {"id": "R2", "title": "方案乙", "goal": "卡片风外壳", "acceptance": "可运行"},
        ],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "race", wf_id, final_review=True)
    assert len(cards) == 2
    assert all(c.isolation == "race" and c.kind == "implementation" for c in cards)

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        tag = "方案甲" if "极简风" in goal else "方案乙"
        (exec_cwd / "nxs-preview.html").write_text(
            f"<!doctype html><html><head><title>{tag}</title></head><body><h1>{tag}</h1></body></html>",
            encoding="utf-8",
        )
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, repo, cards)

    assert rc == 0
    # 主工作区没有被赛马分支污染
    assert not (repo / "nxs-preview.html").exists()
    # 两个赛马候选都已登记到 Product 供晨间收件箱与双视口对比
    builds = Product(repo).builds()
    assert len(builds) == 2
    assert not any((repo / ".worktrees").glob("*"))


def test_race_mode_registers_multi_file_bundle_candidates(tmp_path: Path):
    repo = _init_repo(tmp_path)
    wf_id = "20261213-203000-000003-race-bundle"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "多文件双方案赛马", "stages": {}})

    plan_json = json.dumps({
        "mode": "race",
        "constraints": ["离线运行"],
        "tasks": [
            {"id": "RB1", "title": "多文件方案甲", "goal": "模块化方案甲", "acceptance": "可运行"},
            {"id": "RB2", "title": "多文件方案乙", "goal": "模块化方案乙", "acceptance": "可运行"},
        ],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "race", wf_id, final_review=False)

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        tag = "甲" if "方案甲" in goal else "乙"
        out_dir = exec_cwd / "nxs-preview"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "index.html").write_text(
            f'<!doctype html><html><head><title>{tag}</title></head><body><h1>{tag}</h1><script src="app.js"></script></body></html>',
            encoding="utf-8",
        )
        (out_dir / "app.js").write_text(f'console.log("{tag}");\n', encoding="utf-8")
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, repo, cards)

    assert rc == 0
    assert not (repo / "nxs-preview").exists()
    builds = Product(repo).builds()
    assert len(builds) == 2
    assert all(b.is_bundle for b in builds)
    assert not any((repo / ".worktrees").glob("*"))


def test_isolated_cli_rejects_non_git_before_any_decomposition(tmp_path: Path):
    for mode in ("worktree", "race"):
        args = nxs.parse_args(["--cwd", str(tmp_path), "--dag", "--dag-mode", mode, "示例任务"])
        assert args.dag and args.dag_mode == mode
        with (patch.object(nxs, "_decompose_to_cards") as planner, patch.object(nxs, "_dag_announce") as info):
            assert nxs._run_auto_dag(args, {}, tmp_path, args.prompt, mode) == 2
        assert not planner.called and "Git 仓库" in info.call_args.args[0] and mode in info.call_args.args[0]
    assert not (tmp_path / ".nexus").exists()


def test_worktree_plan_fails_closed_and_normalizes_scope():
    import pytest

    row = {"id": "A", "title": "合成示例", "goal": "改样例", "acceptance": "样例可读"}
    for bad in ([], ["../other"], ["/root/file"]):
        spec = {"mode": "worktree", "tasks": [dict(row, write_scope=bad)]}
        with pytest.raises(dag_engine.DagError, match="write_scope"):
            dag_workflows.make_plan(json.dumps(spec), "worktree", "demo")
    spec = {"mode": "worktree", "tasks": [dict(row, write_scope=["src\\a.py"])]}
    cards, _ = dag_workflows.make_plan(json.dumps(spec), "worktree", "demo")
    assert cards[0].isolation == "worktree" and cards[0].write_scope == ("src/a.py",)


def test_dag_cli_plan_then_worktree_preserves_final_review(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    response = "\nNEED_CONFIRM: no\nCONFIDENCE: high"
    plan = {"mode": "worktree", "tasks": [{"id": "W1", "title": "写入样例",
             "goal": "更新 A", "acceptance": "内容可核对", "write_scope": ["src/a.py"]}]}

    def synthetic_worker(args, slots, cwd, goal):
        assert cwd.parent == repo / ".worktrees" and "src/a.py" in goal
        (cwd / "src/a.py").write_text("A = 21\n", encoding="utf8")
        return 0

    args = nxs.parse_args(["--cwd", str(repo), "--dag", "--dag-mode", "worktree", "--auto", "更新样例"])
    with (patch.dict(nxs.os.environ),
          patch.object(nxs, "run_stage", side_effect=[("ok", response), ("ok", "```json\n" + json.dumps(plan) + "\n```" + response)]),
          patch.object(nxs, "_execute", side_effect=synthetic_worker),
          patch.object(nxs, "_dag_readonly", return_value={"verdict": "pass", "summary": "确认内容"}) as review):
        assert nxs._main(args) == 0
    assert review.call_count == 1
    assert (repo / "src/a.py").read_text(encoding="utf8") == "A = 21\n"
    assert list((repo / ".nexus/runs").glob("*/checkpoints/*/manifest.json"))
    assert not list((repo / ".worktrees").glob("*"))


def test_dag_file_isolation_has_run_directory_for_checkpoint_and_comparison(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    path = tmp_path / "plan.json"

    def synthetic_worker(args, slots, cwd, goal):
        assert cwd.parent == repo / ".worktrees"
        if "write_scope" in goal:
            (cwd / "src/a.py").write_text("A = 42\n", encoding="utf8")
        else:
            (cwd / "nxs-preview.html").write_text(
                "<html><body><h1>离线样例</h1></body></html>", encoding="utf8")
        return 0

    def dispatch(plan):
        path.write_text(json.dumps(plan), encoding="utf8")
        args = nxs.parse_args(["--cwd", str(repo), "--dag-file", str(path), "--auto"])
        with patch.dict(nxs.os.environ), patch.object(nxs, "_execute", side_effect=synthetic_worker):
            return nxs._main(args)

    assert dispatch({"mode": "worktree", "tasks": [{"id": "T1"}]}) == 2
    assert not (repo / ".worktrees").exists()
    assert dispatch({"mode": "worktree", "tasks": [{"id": "T1", "write_scope": ["src/a.py"]}]}) == 0
    assert list((repo / ".nexus/runs").glob("*/checkpoints/*/manifest.json"))
    assert dispatch({"mode": "race", "tasks": [{"id": "A"}, {"id": "B"}]}) == 0
    results = list((repo / ".nexus/runs").glob("*/dag/*/race-result.json"))
    assert len(results) == 2 and results[0].parents[2] == results[1].parents[2]
    assert {json.loads(p.read_text())["candidate_build"] for p in results} == {b.id for b in Product(repo).builds()}
    assert not (repo / "nxs-preview.html").exists()
    assert not list((repo / ".worktrees").glob("*"))


def test_single_card_in_place_retry_reuses_done_upstream_and_clears_breaker(tmp_path: Path):
    from nexus_core import breaker

    wf_id = "20261213-220500-000001-retry"
    c1 = dag_engine.TaskCard(id="C1", title="上游卡", goal="搭建底座", acceptance="完成", workflow_id=wf_id, status="done", detail="已完成底座", run_id="run-1")
    c2 = dag_engine.TaskCard(id="C2", title="失败卡", goal="实现模块", acceptance="通过", depends_on=("C1",), workflow_id=wf_id, status="blocked", detail="熔断挂起")
    c3 = dag_engine.TaskCard(id="C3", title="下游卡", goal="集成验收", acceptance="通过", depends_on=("C2",), workflow_id=wf_id, status="blocked", detail="依赖未完成")
    dag_engine.write_cards(tmp_path, [c1, c2, c3])
    breaker.trip(tmp_path, "C2", "连续两次失败")
    assert breaker.is_tripped(tmp_path, "C2")

    executed: list[tuple[str, str]] = []

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        executed.append((card_args.prompt, goal))
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._retry_dag_card(args, slots, tmp_path, "C2", "改用原子写入避免竞争")

    assert rc == 0
    assert not breaker.is_tripped(tmp_path, "C2")
    # 上游 C1 未重跑，仅执行了 C2 与下游 C3
    assert len(executed) == 2
    assert "改用原子写入避免竞争" in executed[0][0]
    assert "集成验收" in executed[1][0]
    reloaded = {c.id: c for c in dag_engine.load_cards(tmp_path)}
    assert reloaded["C1"].status == "done" and reloaded["C1"].run_id == "run-1"
    assert reloaded["C2"].status == "done" and reloaded["C3"].status == "done"


def test_primary_modes_and_auto_strategy_summary():
    assert dag_workflows.PRIMARY_MODES == ("auto", "race")
    assert all(m in dag_workflows.MODES for m in dag_workflows.PRIMARY_MODES)
    prompt = dag_workflows.plan_prompt("拆分前后端模块", "auto")
    assert "worktree" in prompt and "write_scope" in prompt

    c1 = dag_engine.TaskCard(id="W1", title="模块A", goal="改A", mode="worktree")
    c2 = dag_engine.TaskCard(id="W2", title="模块B", goal="改B", mode="worktree")
    rev = dag_engine.TaskCard(id="R", title="终审", goal="审", kind="review", mode="worktree")
    assert "2 个隔离写模块" in dag_workflows.mode_summary("worktree", [c1, c2, rev])
    assert "2 路多方案赛马" in dag_workflows.mode_summary("race", [c1, c2])
