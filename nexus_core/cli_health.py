# -*- coding: utf-8 -*-
"""CLI channel health ledger, failure classification, and safe dynamic failover."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Iterable

from nexus_core.paths import app_dir, now_iso

_LOCK = threading.RLock()
_SCHEMA_VERSION = 1

# 明确不可用/需避让的失败类别及其默认冷却秒数
COOLDOWN_SECONDS: dict[str, int] = {
    "auth_or_region": 1800,
    "quota_429": 180,
    "transient_eof": 60,
    "logic_error": 0,
}

# 允许触发自动降级（即使 stage 未显式配置 alt_clis）的故障类别
AUTO_FAILOVER_KINDS = frozenset(("auth_or_region", "quota_429", "transient_eof"))

# 属于账号/配额/出口地区级故障，跨槽位共享冷却，避免同一 CLI 在下一棒立即踩坑
GLOBAL_COOLDOWN_KINDS = frozenset(("auth_or_region", "quota_429"))

# 按角色能力的默认只读/写入降级候选序
DEFAULT_FALLBACK_ORDER: dict[str, tuple[str, ...]] = {
    "strategist": ("claude", "codex", "agy", "gemini", "pi"),
    "commander": ("codex", "claude", "agy", "gemini", "pi"),
    "review": ("claude", "codex", "agy", "gemini", "pi"),
    "research": ("codex", "claude", "agy", "gemini", "pi"),
    "assistant": ("codex", "claude", "pi", "agy", "gemini"),
    "assistant-readonly": ("codex", "claude", "pi", "agy", "gemini"),
    "worker": ("codex",),
}

_AUTH_OR_REGION_RE = re.compile(
    r"(?i)"
    r"eligibility check failed"
    r"|no longer supported for gemini code assist"
    r"|user location is not supported"
    r"|authentication failed"
    r"|invalid[_\s-]?api[_\s-]?key"
    r"|not logged in"
    r"|login required"
    r"|account suspended"
    r"|\b401\b.*\bunauthorized\b"
    r"|\bunauthorized\b"
    r"|\b403\b.*\bforbidden\b"
)

_QUOTA_429_RE = re.compile(
    r"(?i)"
    r"\b429\b"
    r"|rate[\s._-]*limit"
    r"|too many requests"
    r"|usage[\s._-]*limit"
    r"|quota[\s._-]*exceeded"
    r"|insufficient[_\s-]?quota"
    r"|credit balance is too low"
)

_TRANSIENT_RE = re.compile(
    r"(?i)"
    r"connection reset"
    r"|temporarily unavailable"
    r"|service unavailable"
    r"|bad gateway"
    r"|gateway timeout"
    r"|\b(?:502|503|504)\b"
    r"|unexpected eof"
    r"|\beconnrefused\b"
    r"|\beconnreset\b"
    r"|\betimedout\b"
)


def health_path(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("NXS_CLI_HEALTH_PATH", "").strip()
    if env:
        return Path(env)
    return app_dir() / "cli-health.json"


def classify_cli_failure(rc: int, text: str, timed_out: bool = False) -> tuple[str, int]:
    """Classify a CLI invocation failure into (kind, cooldown_seconds)."""
    body = text or ""
    if _AUTH_OR_REGION_RE.search(body):
        return "auth_or_region", COOLDOWN_SECONDS["auth_or_region"]
    if _QUOTA_429_RE.search(body):
        return "quota_429", COOLDOWN_SECONDS["quota_429"]
    if timed_out or _TRANSIENT_RE.search(body):
        return "transient_eof", COOLDOWN_SECONDS["transient_eof"]
    return "logic_error", 0


def should_auto_failover(kind: str) -> bool:
    return kind in AUTO_FAILOVER_KINDS


def should_skip_same_cli_retry(kind: str) -> bool:
    """Auth/region/quota errors won't recover via immediate local retry."""
    return kind in ("auth_or_region", "quota_429")


def _empty_store() -> dict:
    return {"version": _SCHEMA_VERSION, "entries": {}}


def _load(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        if not raw or len(raw) > 512 * 1024:
            return _empty_store()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
            return _empty_store()
        return data
    except (OSError, ValueError, TypeError):
        return _empty_store()


def _save(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".cli-health-") as tmp:
            tmp_path = Path(tmp.name)
            try:
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp_path, path)
            finally:
                tmp_path.unlink(missing_ok=True)
    except OSError:
        pass


def _entry_key(cli: str, slot: str) -> str:
    return f"{cli}:{slot}"


def record_success(
    cli: str,
    slot: str,
    *,
    now: float | None = None,
    path: Path | str | None = None,
) -> None:
    if not cli or not slot:
        return
    ts = time.time() if now is None else float(now)
    target = health_path(path)
    with _LOCK:
        data = _load(target)
        entries = data["entries"]
        key = _entry_key(cli, slot)
        entry = entries.get(key) if isinstance(entries.get(key), dict) else {}
        entries[key] = {
            "cli": cli,
            "slot": slot,
            "ok": int(entry.get("ok") or 0) + 1,
            "fail": int(entry.get("fail") or 0),
            "cooldown_until": 0.0,
            "last_error_kind": "",
            "last_error": "",
            "updated_at": now_iso(),
            "updated_ts": ts,
        }
        # 成功调用说明该 CLI 全局已恢复，清除跨槽位冷却
        global_key = _entry_key(cli, "*")
        if isinstance(entries.get(global_key), dict):
            entries[global_key]["cooldown_until"] = 0.0
            entries[global_key]["updated_at"] = now_iso()
            entries[global_key]["updated_ts"] = ts
        _save(target, data)


def record_failure(
    cli: str,
    slot: str,
    kind: str,
    detail: str = "",
    *,
    cooldown_sec: int | None = None,
    now: float | None = None,
    path: Path | str | None = None,
) -> float:
    if not cli or not slot:
        return 0.0
    ts = time.time() if now is None else float(now)
    sec = COOLDOWN_SECONDS.get(kind, 0) if cooldown_sec is None else max(0, int(cooldown_sec))
    until = ts + sec if sec > 0 else 0.0
    snippet = " ".join((detail or "").split())[:200]
    target = health_path(path)
    with _LOCK:
        data = _load(target)
        entries = data["entries"]
        for scope in (slot, "*") if kind in GLOBAL_COOLDOWN_KINDS else (slot,):
            key = _entry_key(cli, scope)
            entry = entries.get(key) if isinstance(entries.get(key), dict) else {}
            prev_until = float(entry.get("cooldown_until") or 0.0)
            entries[key] = {
                "cli": cli,
                "slot": scope,
                "ok": int(entry.get("ok") or 0),
                "fail": int(entry.get("fail") or 0) + (1 if scope == slot else 0),
                "cooldown_until": max(prev_until, until),
                "last_error_kind": kind,
                "last_error": snippet,
                "updated_at": now_iso(),
                "updated_ts": ts,
            }
        _save(target, data)
    return until


def cooldown_remaining(
    cli: str,
    slot: str,
    *,
    now: float | None = None,
    path: Path | str | None = None,
) -> float:
    ts = time.time() if now is None else float(now)
    target = health_path(path)
    with _LOCK:
        entries = _load(target)["entries"]
    until = 0.0
    for scope in (slot, "*"):
        entry = entries.get(_entry_key(cli, scope))
        if isinstance(entry, dict):
            until = max(until, float(entry.get("cooldown_until") or 0.0))
    return max(0.0, until - ts)


def is_in_cooldown(
    cli: str,
    slot: str,
    *,
    now: float | None = None,
    path: Path | str | None = None,
) -> tuple[bool, int]:
    """Return (is_cooled, remaining_seconds) for a CLI and slot."""
    rem = cooldown_remaining(cli, slot, now=now, path=path)
    return rem > 0.0, int(round(rem))


def success_score(
    cli: str,
    slot: str,
    *,
    path: Path | str | None = None,
) -> float:
    """Laplace-smoothed historical success rate in (0, 1)."""
    target = health_path(path)
    with _LOCK:
        entry = _load(target)["entries"].get(_entry_key(cli, slot))
    if not isinstance(entry, dict):
        return 0.5
    ok = max(0, int(entry.get("ok") or 0))
    fail = max(0, int(entry.get("fail") or 0))
    return (ok + 1.0) / (ok + fail + 2.0)


def fallback_chain(
    slot: str,
    primary: str,
    configured_alts: Iterable[str] = (),
    *,
    available: Iterable[str] | None = None,
    allow_uncontained_worker: bool = False,
    now: float | None = None,
    path: Path | str | None = None,
) -> list[str]:
    """Build an ordered failover CLI chain respecting worker containment & cooldowns."""
    ts = time.time() if now is None else float(now)
    avail_set = set(available) if available is not None else None
    target = health_path(path)
    with _LOCK:
        entries = _load(target)["entries"]

    def is_cooled(cli: str) -> bool:
        for scope in (slot, "*"):
            entry = entries.get(_entry_key(cli, scope))
            if isinstance(entry, dict) and float(entry.get("cooldown_until") or 0.0) > ts:
                return True
        return False

    def score(cli: str) -> float:
        entry = entries.get(_entry_key(cli, slot))
        if not isinstance(entry, dict):
            return 0.5
        ok = max(0, int(entry.get("ok") or 0))
        fail = max(0, int(entry.get("fail") or 0))
        return (ok + 1.0) / (ok + fail + 2.0)

    def allowed_for_slot(cli: str) -> bool:
        if not cli or cli == primary:
            return False
        if slot == "worker" and not allow_uncontained_worker and cli != "codex":
            return False
        if avail_set is not None and cli not in avail_set:
            return False
        return True

    # 1. 显式配置的备选 CLI 优先，保持用户显式顺序（过滤冷却中的）
    result: list[str] = []
    seen: set[str] = {primary}
    for cli in configured_alts:
        if cli in seen or not allowed_for_slot(cli) or is_cooled(cli):
            continue
        seen.add(cli)
        result.append(cli)

    # 2. 按角色默认候选表补充未冷却、已安装的 CLI，按历史战绩降序排列
    defaults = DEFAULT_FALLBACK_ORDER.get(slot, ())
    if slot == "worker" and allow_uncontained_worker:
        defaults = ("codex", "claude", "pi", "agy", "gemini")
    pool: list[tuple[float, int, str]] = []
    for idx, cli in enumerate(defaults):
        if cli in seen or not allowed_for_slot(cli) or is_cooled(cli):
            continue
        seen.add(cli)
        pool.append((-score(cli), idx, cli))
    pool.sort()
    result.extend(cli for _, _, cli in pool)
    return result


def health_summary(
    *,
    now: float | None = None,
    path: Path | str | None = None,
) -> list[dict]:
    ts = time.time() if now is None else float(now)
    target = health_path(path)
    with _LOCK:
        entries = _load(target)["entries"]
    rows: list[dict] = []
    for key in sorted(entries):
        entry = entries[key]
        if not isinstance(entry, dict) or entry.get("slot") == "*":
            continue
        ok = int(entry.get("ok") or 0)
        fail = int(entry.get("fail") or 0)
        rem = max(0.0, float(entry.get("cooldown_until") or 0.0) - ts)
        rows.append({
            "cli": entry.get("cli", ""),
            "slot": entry.get("slot", ""),
            "ok": ok,
            "fail": fail,
            "success_rate": round(ok / (ok + fail), 3) if (ok + fail) else None,
            "cooldown_remaining_sec": round(rem, 1),
            "last_error_kind": entry.get("last_error_kind", ""),
            "last_error": entry.get("last_error", ""),
            "updated_at": entry.get("updated_at", ""),
        })
    return rows
