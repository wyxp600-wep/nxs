# -*- coding: utf-8 -*-
"""P1 tests: recorded Playwright plans integrated into race scorecard & 3-stage regression."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import nxs
from nexus_core import dag_workflows, race_judge, record_to_test
from nexus_core.product import Product

GOOD_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>正常交互版</title></head>
<body>
  <main>
    <input id="note-input" type="text" placeholder="输入内容">
    <button id="apply-btn" type="button">应用</button>
    <div id="result">空闲</div>
  </main>
  <script>
    document.getElementById('apply-btn').addEventListener('click', () => {
      document.getElementById('result').textContent = '已应用:' + document.getElementById('note-input').value.trim();
    });
  </script>
</body>
</html>
"""

BROKEN_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>交互损坏多文件版</title></head>
<body>
  <main>
    <input id="note-input" type="text" placeholder="输入内容">
    <button id="apply-btn" type="button">应用</button>
    <div id="result">始终不变</div>
  </main>
  <script src="app.js"></script>
</body>
</html>
"""


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@nxs.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "nxs"], check=True, capture_output=True)
    (root / "app.py").write_text("VER = 0\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "init"], check=True, capture_output=True)
    return root


def _save_sample_plan(root: Path) -> Path:
    plan = record_to_test.compile_recording_to_plan(
        [
            {"op": "fill", "cssPath": "#note-input", "value": "回归用例"},
            {"op": "click", "cssPath": "#apply-btn"},
        ],
        task="输入并点击应用按钮",
        assertion={"op": "text", "target": "#result", "value": "已应用:回归用例"},
    )
    return record_to_test.save_recorded_plan(root, "seed", plan)


def test_list_recorded_plans_ignores_corrupt_files_and_respects_limit(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    rec_dir = proj / ".nexus" / "product" / "recordings"
    rec_dir.mkdir(parents=True)
    (rec_dir / "plan-bad.json").write_text("{broken", encoding="utf-8")
    p1 = _save_sample_plan(proj)
    assert record_to_test.list_recorded_plans(proj, limit=3) == [p1]


def test_race_scorecard_runs_recorded_regression_and_prefers_passing_candidate(tmp_path: Path):
    repo = _init_repo(tmp_path / "repo")
    _save_sample_plan(repo)

    wf_id = "20261214-154000-000001-regrace"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "录制回归赛马评测", "stages": {}})

    plan_json = json.dumps({
        "mode": "race",
        "constraints": ["离线运行"],
        "tasks": [
            {"id": "R_BROKEN", "title": "多文件但交互失效", "goal": "多文件失效版", "acceptance": "可运行"},
            {"id": "R_GOOD", "title": "单文件但交互通过", "goal": "单文件通过版", "acceptance": "可运行"},
        ],
    }, ensure_ascii=False)
    cards, _ = dag_workflows.make_plan(plan_json, "race", wf_id, final_review=False)

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        if "多文件失效版" in goal:
            (exec_cwd / "app.py").write_text("VER = 1\n", encoding="utf-8")
            out = exec_cwd / "nxs-preview"
            out.mkdir(parents=True, exist_ok=True)
            (out / "index.html").write_text(BROKEN_HTML, encoding="utf-8")
            (out / "app.js").write_text("// no-op click handler\n", encoding="utf-8")
        else:
            (exec_cwd / "app.py").write_text("VER = 2\n", encoding="utf-8")
            (exec_cwd / "nxs-preview.html").write_text(GOOD_HTML, encoding="utf-8")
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
    scorecard = json.loads((run_dir / race_judge.SCORECARD_FILENAME).read_text(encoding="utf-8"))
    assert len(scorecard["entries"]) == 2
    winner, loser = scorecard["entries"][0], scorecard["entries"][1]

    # 尽管多文件版静态分更高，但录制回归失败被扣分，交互全通过的单文件版反超成为冠军
    assert winner["goal"] == "单文件通过版"
    assert winner["score"] > loser["score"]
    assert winner["metrics"]["recordedRegression"]["passed"] == 1
    assert winner["metrics"]["recordedRegression"]["failed"] == 0
    assert loser["metrics"]["recordedRegression"]["passed"] == 0
    assert loser["metrics"]["recordedRegression"]["failed"] == 1
    assert any("录制回归全通过" in n for n in winner["notes"])
    assert any("录制回归未通过" in n for n in loser["notes"])

    # 读取评分卡命中本地缓存，不重复启动 Playwright
    with patch.object(record_to_test, "run_recorded_regression", side_effect=AssertionError("should use cache")):
        cached = race_judge.load_or_evaluate_scorecard(repo, winner["buildId"])
    assert cached["ok"] is True and cached["winnerBuildId"] == winner["buildId"]


def test_workspace_regression_passes_and_catches_broken_preview(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    _save_sample_plan(proj)

    (proj / "nxs-preview.html").write_text(GOOD_HTML, encoding="utf-8")
    ok_res = record_to_test.run_workspace_regression(proj, goal="三棒通过验证")
    assert ok_res["total"] == 1 and ok_res["passed"] == 1 and ok_res["failed"] == 0
    assert ok_res["buildId"] and Product(proj).get(ok_res["buildId"])

    (proj / "nxs-preview.html").write_text(BROKEN_HTML, encoding="utf-8")
    fail_res = record_to_test.run_workspace_regression(proj, goal="三棒失败验证")
    assert fail_res["total"] == 1 and fail_res["passed"] == 0 and fail_res["failed"] == 1
    assert fail_res["results"][0]["failure"]
