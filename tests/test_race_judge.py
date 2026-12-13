# -*- coding: utf-8 -*-
"""Tests for Race branch patch archiving, automated scorecard, and one-click 3-way merge."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

import nxs
from gui.web_workbench import WorkbenchBridge
from nexus_core import dag_workflows, race_judge
from nexus_core.product import Product


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@nxs.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "nxs"], check=True, capture_output=True)
    (root / "app.py").write_text("MODE = 'base'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "app.py"], check=True, capture_output=True)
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


def test_race_archives_patch_generates_scorecard_and_merges_winner_with_checkpoint(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    wf_id = "20261213-223500-000001-racejudge"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "双方案赛马评测", "stages": {}})

    plan_json = json.dumps({
        "mode": "race",
        "constraints": ["离线运行"],
        "tasks": [
            {"id": "R1", "title": "干净多文件方案", "goal": "模块化干净方案", "acceptance": "可运行"},
            {"id": "R2", "title": "带残留单文件方案", "goal": "单文件粗糙方案", "acceptance": "可运行"},
        ],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "race", wf_id, final_review=False)

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        if "模块化干净方案" in goal:
            (exec_cwd / "app.py").write_text("MODE = 'winner-bundle'\n", encoding="utf-8")
            out = exec_cwd / "nxs-preview"
            out.mkdir(parents=True, exist_ok=True)
            (out / "index.html").write_text(
                "<!doctype html><html><head><title>干净方案</title></head>"
                "<body><main><h1>干净多文件成品</h1><p>完整离线页面内容</p></main><script src=\"app.js\"></script></body></html>",
                encoding="utf-8",
            )
            (out / "app.js").write_text("console.log('clean');\n", encoding="utf-8")
        else:
            (exec_cwd / "app.py").write_text("MODE = 'leaky-single'\n", encoding="utf-8")
            (exec_cwd / "nxs-preview.html").write_text(
                "<!doctype html><html><body><h1 data-nxs-src=\"index.html:1:1\">粗糙版</h1></body></html>",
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
    # 主工作区仍保持初始基线，未被赛马污染
    assert (repo / "app.py").read_text(encoding="utf-8") == "MODE = 'base'\n"
    assert not any((repo / ".worktrees").glob("*"))

    # 两个分支均保留了 race.patch，且生成了 race-scorecard.json
    patches = sorted((run_dir / "dag").glob("*/race.patch"))
    assert len(patches) == 2 and all(p.stat().st_size > 0 for p in patches)
    scorecard_path = run_dir / race_judge.SCORECARD_FILENAME
    assert scorecard_path.is_file()

    scorecard = json.loads(scorecard_path.read_text(encoding="utf-8"))
    assert len(scorecard["entries"]) == 2
    winner, runner_up = scorecard["entries"][0], scorecard["entries"][1]
    assert winner["rank"] == 1 and runner_up["rank"] == 2
    assert winner["score"] > runner_up["score"]
    assert winner["metrics"]["isBundle"] is True and winner["metrics"]["hygieneClean"] is True
    assert runner_up["metrics"]["hygieneClean"] is False

    # 桥接层可拉取评分卡
    bridge = _make_bridge(repo)
    via_bridge = json.loads(bridge.raceScorecard(winner["buildId"]))
    assert via_bridge["ok"] is True and via_bridge["canMerge"] is True
    assert via_bridge["winnerBuildId"] == winner["buildId"]

    # Guard 拒绝时 fail-closed，不改动主工作区
    with patch("guard_bridge.preflight", return_value=(False, "非活跃项目")):
        denied = json.loads(bridge.mergeRaceWinner(winner["buildId"]))
    assert denied["ok"] is False and "Guard" in denied["error"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "MODE = 'base'\n"

    # Guard 放行后：一键 3-Way 合入主工作区 + 生成检查点 + 标记 keep 决策与 mergedAt
    with patch("guard_bridge.preflight", return_value=(True, "")):
        merged = json.loads(bridge.mergeRaceWinner(winner["buildId"]))
    assert merged["ok"] is True
    assert Path(merged["checkpoint"]).is_file()
    assert "app.py" in merged["files"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "MODE = 'winner-bundle'\n"

    refreshed = json.loads(bridge.raceScorecard(winner["buildId"]))
    assert refreshed["entries"][0]["mergedAt"]
    assert any(n["kind"] == "keep" for n in Product(repo).notes(winner["buildId"]))

    # 再次试图合入冲突分支 runner_up 时，3-Way 合入失败并自动回滚检查点，保持主工作区不受破坏
    with patch("guard_bridge.preflight", return_value=(True, "")):
        conflict = json.loads(bridge.mergeRaceWinner(runner_up["buildId"]))
    assert conflict["ok"] is False
    assert "冲突" in conflict["error"] or "conflict" in conflict["error"].lower()
    assert (repo / "app.py").read_text(encoding="utf-8") == "MODE = 'winner-bundle'\n"


def test_race_scorecard_frontend_contract():
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "workbench.js").read_text(encoding="utf-8")
    assert 'id="race-scorecard"' in html and 'id="race-score-body"' in html
    assert "backend.raceScorecard(" in js and "backend.mergeRaceWinner(" in js
    assert "showRaceScorecard(" in js
