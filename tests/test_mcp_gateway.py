# -*- coding: utf-8 -*-
"""Tests for P0 local MCP stdio gateway (`nexus_core/mcp_gateway.py` & `nxs.py --mcp`)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import nxs
from nexus_core import dag_workflows, mcp_gateway, shadow_watcher


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@nxs.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "nxs"], check=True, capture_output=True)
    (root / "app.py").write_text("VAL = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "init"], check=True, capture_output=True)
    return root


def _parse_tool_text(response: dict) -> dict:
    assert "result" in response, response
    content = response["result"]["content"]
    assert len(content) == 1 and content[0]["type"] == "text"
    return json.loads(content[0]["text"])


def test_mcp_stdio_handshake_tools_list_and_error_handling(tmp_path: Path):
    requests = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"}),
        "{invalid-json",
    ]
    stdin = io.StringIO("\n".join(requests) + "\n")
    stdout = io.StringIO()
    stderr = io.StringIO()

    rc = mcp_gateway.serve_stdio(tmp_path, stdin=stdin, stdout=stdout, stderr=stderr)
    assert rc == 0

    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    # Notification produces no response -> 5 responses total
    assert [row["id"] for row in lines] == [1, 2, 3, 4, None]

    init_res = lines[0]["result"]
    assert init_res["serverInfo"]["name"] == "nxs-mcp-gateway"
    assert "tools" in init_res["capabilities"]

    assert lines[1]["result"] == {}

    tools = lines[2]["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {
        "nxs_dag_status",
        "nxs_dag_run",
        "nxs_dag_retry_card",
        "nxs_race_scorecard",
        "nxs_race_merge_winner",
        "nxs_recorded_regression",
        "nxs_taste_memory",
        "nxs_engine_radar",
    }.issubset(names)

    assert lines[3]["error"]["code"] == -32601
    assert lines[4]["error"]["code"] == -32700


def test_mcp_tools_end_to_end_dag_race_taste_recording_and_radar(tmp_path: Path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setenv("NXS_ENGINE_RADAR_PATH", str(tmp_path / "radar.json"))
    monkeypatch.setenv("NXS_CLI_HEALTH_PATH", str(tmp_path / "health.json"))

    # 1) Taste memory distill -> approve -> context via MCP
    shadow_watcher.mark_run_start(repo, "run-mcp-1")
    (repo / "app.py").write_text("VAL = 42\n", encoding="utf-8")
    shadow_watcher.snapshot(repo, force=True, kind="human", run_id="run-mcp-1")

    distilled = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "nxs_taste_memory", "arguments": {"project_root": str(repo), "action": "distill"}},
    }))
    assert distilled["ok"] is True and distilled["added"] >= 1
    mem_id = distilled["entries"][0]["id"]

    approved = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {
            "name": "nxs_taste_memory",
            "arguments": {"project_root": str(repo), "action": "approve", "memory_id": mem_id},
        },
    }))
    assert approved["ok"] is True and approved["entry"]["status"] == "approved"
    promoted = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 110,
        "method": "tools/call",
        "params": {
            "name": "nxs_taste_memory",
            "arguments": {"project_root": str(repo), "action": "promote", "memory_id": mem_id},
        },
    }))
    assert promoted["ok"] is True and (repo / promoted["skillPath"]).is_file()
    assert (repo / ".agents" / "INDEX.md").is_file()
    # Restore clean working tree before subsequent race 3-way merge test
    (repo / "app.py").write_text("VAL = 1\n", encoding="utf-8")

    # 2) Engine radar policy switch & recommendation via MCP
    radar_set = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 12,
        "method": "tools/call",
        "params": {
            "name": "nxs_engine_radar",
            "arguments": {"project_root": str(repo), "action": "set_policy", "policy": "economy"},
        },
    }))
    assert radar_set["ok"] is True and radar_set["policy"] == "economy"

    radar_rec = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 13,
        "method": "tools/call",
        "params": {
            "name": "nxs_engine_radar",
            "arguments": {
                "project_root": str(repo),
                "action": "recommend",
                "slot": "strategist",
                "goal": "优化界面样式",
            },
        },
    }))
    assert radar_rec["ok"] is True and radar_rec["domain"] == "ui_visual"

    # 3) Recorded regression compile & run via MCP
    sample_html = (
        "<!doctype html><html><body>"
        "<input id='q' type='text'><button id='go' type='button'>Go</button><div id='out'>idle</div>"
        "<script>document.getElementById('go').onclick=()=>{document.getElementById('out').textContent='ok:'+document.getElementById('q').value};</script>"
        "</body></html>"
    )
    (repo / "nxs-preview.html").write_text(sample_html, encoding="utf-8")
    rec_run = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 14,
        "method": "tools/call",
        "params": {
            "name": "nxs_recorded_regression",
            "arguments": {
                "project_root": str(repo),
                "action": "run",
                "task": "MCP 录制回放",
                "events": [
                    {"op": "fill", "cssPath": "#q", "value": "hello"},
                    {"op": "click", "cssPath": "#go"},
                ],
                "assertion": {"op": "text", "target": "#out", "value": "ok:hello"},
            },
        },
    }))
    assert rec_run["ok"] is True and rec_run["passed"] == 1 and rec_run["failed"] == 0
    # Restore clean working tree before subsequent race 3-way merge test
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "app.py"], check=True, capture_output=True)
    (repo / "nxs-preview.html").unlink(missing_ok=True)

    # 4) DAG race run + scorecard + 3-way merge via MCP (stdout redirected so stdio stream stays clean)
    wf_id = "20261214-155000-000001-mcprace"
    run_dir = repo / ".nexus" / "runs" / wf_id
    run_dir.mkdir(parents=True)
    nxs.save_state(run_dir, {"phase": "planned", "requirement": "MCP 赛马", "stages": {}})
    cards, _ = dag_workflows.make_plan(
        json.dumps({
            "mode": "race",
            "tasks": [
                {"id": "M1", "title": "方案一", "goal": "修改 app.py 方案一", "acceptance": "通过"},
                {"id": "M2", "title": "方案二", "goal": "修改 app.py 方案二", "acceptance": "通过"},
            ],
        }, ensure_ascii=False),
        "race",
        wf_id,
        final_review=False,
    )

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        if "方案一" in goal:
            (exec_cwd / "app.py").write_text("VAL = 99\n", encoding="utf-8")
            (exec_cwd / "nxs-preview.html").write_text(sample_html, encoding="utf-8")
        else:
            (exec_cwd / "app.py").write_text("VAL = 77\n", encoding="utf-8")
            (exec_cwd / "nxs-preview.html").write_text(
                "<!doctype html><html><body><div>broken</div></body></html>", encoding="utf-8"
            )
        return 0

    stderr_buf = io.StringIO()
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        dag_res = _parse_tool_text(mcp_gateway.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "nxs_dag_run",
                    "arguments": {
                        "project_root": str(repo),
                        "mode": "race",
                        "tasks": [c.as_dict() for c in cards],
                    },
                },
            },
            stderr=stderr_buf,
        ))
    assert dag_res["ok"] is True

    status_res = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 16,
        "method": "tools/call",
        "params": {"name": "nxs_dag_status", "arguments": {"project_root": str(repo)}},
    }))
    assert status_res["total"] == 2 and status_res["counts"]["done"] == 2

    sc_res = _parse_tool_text(mcp_gateway.handle_message({
        "jsonrpc": "2.0",
        "id": 17,
        "method": "tools/call",
        "params": {"name": "nxs_race_scorecard", "arguments": {"project_root": str(repo), "workflow_id": wf_id}},
    }))
    assert sc_res["ok"] is True and sc_res["winnerCardId"] == cards[0].id
    winner_build = sc_res["winnerBuildId"]

    with patch("guard_bridge.preflight", return_value=(True, "")):
        merge_res = _parse_tool_text(mcp_gateway.handle_message({
            "jsonrpc": "2.0",
            "id": 18,
            "method": "tools/call",
            "params": {
                "name": "nxs_race_merge_winner",
                "arguments": {"project_root": str(repo), "build_id": winner_build},
            },
        }))
    assert merge_res["ok"] is True, merge_res
    assert (repo / "app.py").read_text(encoding="utf-8") == "VAL = 99\n"


def test_nxs_main_mcp_flag_invokes_stdio_gateway(tmp_path: Path):
    stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n")
    stdout = io.StringIO()
    with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
        rc = nxs.main(["--mcp", "--cwd", str(tmp_path)])
    assert rc == 0
    out = json.loads(stdout.getvalue().strip())
    assert out == {"jsonrpc": "2.0", "id": 1, "result": {}}
