# -*- coding: utf-8 -*-
"""Tests for P0-1 dynamic model & CLI failover (cli_health, model_pool, nxs)."""
from __future__ import annotations

import http.client
import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import nxs
from nexus_core import cli_health, model_pool
from nexus_core.dag_engine import TaskCard
from nexus_core.product_runtime import AdmissionError, Limits, Runtime


def _remote_model(model_id: str, family: str, model: str, host: str, key_env: str, rate: int = 100) -> dict:
    return {
        "id": model_id,
        "model": model,
        "family": family,
        "url": f"https://{host}/v1/chat/completions",
        "key_env": key_env,
        "roles": ["plan", "code"],
        "remote": True,
        "rate": rate,
        "max_tokens": 16384,
    }


# ---------------------------------------------------------------------------
# 1. cli_health: failure classification, cooldown ledger, safe fallback chain
# ---------------------------------------------------------------------------

def test_classify_cli_failure_categories():
    assert cli_health.classify_cli_failure(1, "Eligibility check failed: EOF")[0] == "auth_or_region"
    assert cli_health.classify_cli_failure(1, "User location is not supported")[0] == "auth_or_region"
    assert cli_health.classify_cli_failure(1, "HTTP 429 Too Many Requests")[0] == "quota_429"
    assert cli_health.classify_cli_failure(1, "usage limit reached")[0] == "quota_429"
    assert cli_health.classify_cli_failure(1, "503 Service Unavailable")[0] == "transient_eof"
    assert cli_health.classify_cli_failure(1, "", timed_out=True)[0] == "transient_eof"
    assert cli_health.classify_cli_failure(1, "", timed_out=False) == ("logic_error", 0)
    assert cli_health.classify_cli_failure(1, "AssertionError: wrong output", timed_out=False) == ("logic_error", 0)


def test_cli_health_global_cooldown_and_recovery(tmp_path: Path):
    ledger = tmp_path / "cli-health.json"
    t0 = 1_700_000_000.0
    cli_health.record_failure("agy", "strategist", "quota_429", "429 rate limit", now=t0, path=ledger)
    # 429 冷却跨槽位生效，commander 也会暂时避开 agy
    assert cli_health.cooldown_remaining("agy", "strategist", now=t0 + 10, path=ledger) > 100
    assert cli_health.cooldown_remaining("agy", "commander", now=t0 + 10, path=ledger) > 100
    # 过期后自动恢复
    assert cli_health.cooldown_remaining("agy", "strategist", now=t0 + 300, path=ledger) == 0.0
    # 显式成功调用立即解冻
    cli_health.record_failure("agy", "strategist", "auth_or_region", "Eligibility check failed", now=t0, path=ledger)
    assert cli_health.cooldown_remaining("agy", "commander", now=t0 + 5, path=ledger) > 0
    cli_health.record_success("agy", "strategist", now=t0 + 20, path=ledger)
    assert cli_health.cooldown_remaining("agy", "strategist", now=t0 + 20, path=ledger) == 0.0
    assert cli_health.cooldown_remaining("agy", "commander", now=t0 + 20, path=ledger) == 0.0


def test_fallback_chain_ranks_by_health_and_enforces_worker_containment(tmp_path: Path):
    ledger = tmp_path / "cli-health.json"
    t0 = 1_700_000_000.0
    # 让 codex 战绩优于 claude，让 gemini 处于冷却中
    for _ in range(4):
        cli_health.record_success("codex", "strategist", now=t0, path=ledger)
    cli_health.record_failure("claude", "strategist", "logic_error", "bad format", now=t0, path=ledger)
    cli_health.record_failure("gemini", "strategist", "quota_429", "429", now=t0, path=ledger)

    chain = cli_health.fallback_chain(
        "strategist",
        "agy",
        available={"agy", "claude", "codex", "gemini", "pi"},
        now=t0 + 5,
        path=ledger,
    )
    assert chain[0] == "codex"
    assert "gemini" not in chain
    assert "agy" not in chain

    # 安全不变量：未允许非隔离 worker 时，严禁降级到任何非 codex 引擎
    assert cli_health.fallback_chain(
        "worker",
        "codex",
        configured_alts=["claude", "pi"],
        available={"codex", "claude", "pi"},
        allow_uncontained_worker=False,
        now=t0,
        path=ledger,
    ) == []

    # 显式允许非隔离 worker 时才放行其他引擎
    uncontained = cli_health.fallback_chain(
        "worker",
        "codex",
        configured_alts=["pi"],
        available={"codex", "claude", "pi"},
        allow_uncontained_worker=True,
        now=t0,
        path=ledger,
    )
    assert uncontained[0] == "pi"
    assert "claude" in uncontained


# ---------------------------------------------------------------------------
# 2. model_pool: safe failover on 503/connection-refused vs freeze on unknown
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None):
        self.status = status
        self._body = body
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}

    def getheader(self, name: str, default: str = "") -> str:
        return self._headers.get(name.lower(), default)

    def read(self, _limit: int = -1) -> bytes:
        return self._body


def test_model_pool_failover_on_503_and_connection_refused(tmp_path: Path, monkeypatch):
    rt = Runtime(tmp_path)
    rt.configure(Limits(False, False, 5, 10, 20, 0, 0))
    m1 = _remote_model("primary", "famA", "m-a", "primary.example.test", "NXS_TEST_KEY_A", rate=50)
    m2 = _remote_model("backup", "famB", "m-b", "backup.example.test", "NXS_TEST_KEY_B", rate=100)
    rt.save_resources({
        **model_pool.DEFAULT,
        "cash_enabled": True,
        "allow_upload": True,
        "task": 1_000_000,
        "day": 1_000_000,
        "project": 1_000_000,
        "models": [m1, m2],
    })
    monkeypatch.setenv("NXS_TEST_KEY_A", "token-a-1234567890")
    monkeypatch.setenv("NXS_TEST_KEY_B", "token-b-1234567890")

    seen_hosts: list[str] = []

    class FakeHTTPS:
        def __init__(self, host, port=None, timeout=None):
            self.host = host

        def request(self, method, path, body=None, headers=None):
            seen_hosts.append(self.host)

        def getresponse(self):
            if self.host == "primary.example.test":
                return _FakeResponse(503, b"Service Unavailable", {"Retry-After": "90"})
            return _FakeResponse(
                200,
                json.dumps({"choices": [{"message": {"content": "backup ok"}}], "usage": {"total_tokens": 42}}).encode(),
            )

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", FakeHTTPS)
    text, chosen = model_pool.invoke(rt, "plan", "hello", "task-503")
    assert text == "backup ok"
    assert chosen["id"] == "backup"
    assert seen_hosts == ["primary.example.test", "backup.example.test"]

    # primary 应被记入临时冷却，下一轮路由直接跳过 primary
    active_ids = [item["id"] for item in model_pool.routes(rt, "plan")]
    assert active_ids == ["backup"]

    # 测试建连被拒同样安全切换而非冻结
    m3 = _remote_model("refused", "famC", "m-c", "refused.example.test", "NXS_TEST_KEY_C", rate=10)
    rt.save_resources({
        **model_pool.DEFAULT,
        "cash_enabled": True,
        "allow_upload": True,
        "task": 1_000_000,
        "day": 1_000_000,
        "project": 1_000_000,
        "models": [m3, m2],
    })
    monkeypatch.setenv("NXS_TEST_KEY_C", "token-c-1234567890")

    class FakeRefusedHTTPS(FakeHTTPS):
        def request(self, method, path, body=None, headers=None):
            seen_hosts.append(self.host)
            if self.host == "refused.example.test":
                raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(http.client, "HTTPSConnection", FakeRefusedHTTPS)
    text2, chosen2 = model_pool.invoke(rt, "plan", "hello", "task-refused")
    assert text2 == "backup ok"
    assert chosen2["id"] == "backup"


def test_model_pool_freezes_on_ambiguous_remote_timeout(tmp_path: Path, monkeypatch):
    rt = Runtime(tmp_path)
    rt.configure(Limits(False, False, 5, 10, 20, 0, 0))
    m1 = _remote_model("primary", "famA", "m-a", "primary.example.test", "NXS_TEST_KEY_A", rate=50)
    m2 = _remote_model("backup", "famB", "m-b", "backup.example.test", "NXS_TEST_KEY_B", rate=100)
    rt.save_resources({
        **model_pool.DEFAULT,
        "cash_enabled": True,
        "allow_upload": True,
        "task": 1_000_000,
        "day": 1_000_000,
        "project": 1_000_000,
        "models": [m1, m2],
    })
    monkeypatch.setenv("NXS_TEST_KEY_A", "token-a-1234567890")
    monkeypatch.setenv("NXS_TEST_KEY_B", "token-b-1234567890")

    called: list[str] = []

    class TimeoutHTTPS:
        def __init__(self, host, port=None, timeout=None):
            self.host = host

        def request(self, method, path, body=None, headers=None):
            called.append(self.host)

        def getresponse(self):
            raise TimeoutError("read timed out after request sent")

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", TimeoutHTTPS)
    with pytest.raises(AdmissionError, match="回执不明确"):
        model_pool.invoke(rt, "plan", "hello", "task-timeout")
    # 严禁在扣费状态不明时自动重试下一个渠道
    assert called == ["primary.example.test"]


# ---------------------------------------------------------------------------
# 3. nxs.run_stage & _dag_readonly dynamic failover
# ---------------------------------------------------------------------------

def test_run_stage_auto_failover_skips_retry_on_eligibility_error(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_CLI_HEALTH_PATH", str(tmp_path / "health.json"))
    stage = {
        "key": "strategist",
        "name": "军师",
        "slot": "strategist",
        "role": "gemini.md",
        "out": "01-brief.md",
        "timeout": 30,
        "gate": True,
        "readonly": True,
        "cli": "agy",
    }
    state = {"stages": {}}
    engines_seen: list[str] = []

    def fake_stream(*args, **kwargs):
        eng = kwargs.get("engine")
        engines_seen.append(eng)
        if eng == "agy":
            return 1, "Eligibility check failed: EOF", False
        return 0, "## 目标\n完成\nNEED_CONFIRM: no\nCONFIDENCE: high\n", False

    with (
        patch.object(nxs, "_installed_clis", return_value={"agy", "claude", "codex"}),
        patch.object(nxs, "needs_file_prompt", return_value=False),
        patch.object(nxs, "build_cmd", side_effect=lambda st, *_a, **_k: [st["cli"]]),
        patch.object(nxs, "readonly_hook", return_value=nxs.nullcontext()),
        patch.object(nxs, "stream_run", side_effect=fake_stream),
        patch.object(nxs, "wait_for_retry") as retry_wait,
        patch.object(nxs, "cprint"),
    ):
        status, text = nxs.run_stage(
            0, stage, tmp_path, tmp_path, "需求", {}, "", 2, True, False,
            io.StringIO(), state, verbose=False,
        )

    assert status == "ok"
    assert "NEED_CONFIRM: no" in text
    assert engines_seen == ["agy", "claude"]
    retry_wait.assert_not_called()
    assert state["stages"]["strategist"]["cli"] == "claude"
    assert state["stages"]["strategist"]["fallbacks"][0]["from"] == "agy"
    assert state["stages"]["strategist"]["fallbacks"][0]["to"] == "claude"
    assert state["stages"]["strategist"]["fallbacks"][0]["reason"] == "auth_or_region"
    assert cli_health.cooldown_remaining("agy", "strategist") > 0


def test_run_stage_does_not_failover_on_plain_logic_error(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_CLI_HEALTH_PATH", str(tmp_path / "health.json"))
    stage = {
        "key": "strategist_review",
        "name": "军师终审",
        "slot": "strategist",
        "role": "strategist-review.md",
        "out": "04-review.md",
        "timeout": 30,
        "gate": False,
        "readonly": True,
        "cli": "agy",
    }
    state = {"stages": {}}
    engines_seen: list[str] = []

    def fake_stream(*args, **kwargs):
        engines_seen.append(kwargs.get("engine"))
        return 1, "", False

    with (
        patch.object(nxs, "_installed_clis", return_value={"agy", "claude", "codex"}),
        patch.object(nxs, "needs_file_prompt", return_value=False),
        patch.object(nxs, "build_cmd", return_value=["agy"]),
        patch.object(nxs, "readonly_hook", return_value=nxs.nullcontext()),
        patch.object(nxs, "stream_run", side_effect=fake_stream),
        patch.object(nxs, "cprint"),
    ):
        status, _ = nxs.run_stage(
            0, stage, tmp_path, tmp_path, "终审", {}, "", 0, True, False,
            io.StringIO(), state, verbose=False,
        )

    assert status == "abort"
    assert engines_seen == ["agy"]
    assert "fallbacks" not in state["stages"]["strategist_review"]


def test_dag_readonly_auto_failover_on_429(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NXS_CLI_HEALTH_PATH", str(tmp_path / "health.json"))
    card = TaskCard(
        id="wf1-T01",
        title="分析模块",
        goal="只读核对",
        acceptance="给出证据",
        workflow_id="20261213-000000-000000-wf",
    )
    engines_seen: list[str] = []

    def fake_stream(*args, **kwargs):
        eng = kwargs.get("engine")
        engines_seen.append(eng)
        if eng == "agy":
            return 1, "Error 429: rate limit exceeded", False
        return 0, json.dumps({"summary": "核对完成", "evidence": ["nxs.py:1"]}, ensure_ascii=False), False

    with (
        patch.object(nxs, "_installed_clis", return_value={"agy", "claude"}),
        patch.object(nxs, "build_cmd", side_effect=lambda st, *_a, **_k: [st["cli"]]),
        patch.object(nxs, "readonly_hook", return_value=nxs.nullcontext()),
        patch.object(nxs, "stream_run", side_effect=fake_stream),
        patch.object(nxs, "cprint"),
    ):
        result = nxs._dag_readonly(tmp_path, card, "分析目标", False, 1, cli="agy")

    assert result["summary"] == "核对完成"
    assert engines_seen == ["agy", "claude"]
    result_file = tmp_path / ".nexus" / card.artifact
    failover_file = result_file.parent / "failover.json"
    assert failover_file.is_file()
    records = json.loads(failover_file.read_text(encoding="utf-8"))
    assert records[0]["from"] == "agy" and records[0]["to"] == "claude" and records[0]["reason"] == "quota_429"
