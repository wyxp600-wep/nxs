# -*- coding: utf-8 -*-
"""Three-engine cost-efficiency & win-rate radar with adaptive routing."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Iterable

from nexus_core import cli_health, config_schema
from nexus_core.paths import app_dir, now_iso

_LOCK = threading.RLock()
_SCHEMA_VERSION = 1
_MAX_SAMPLES = 400
HALF_LIFE_SECONDS = 14.0 * 86400.0

DOMAINS: tuple[str, ...] = (
    "ui_visual",
    "code_refactor",
    "quick_fix",
    "analysis_review",
    "ops_build",
)

DOMAIN_LABELS: dict[str, str] = {
    "ui_visual": "界面与视觉",
    "code_refactor": "架构与重构",
    "quick_fix": "局部修复",
    "analysis_review": "分析与评审",
    "ops_build": "构建与运维",
}

KNOWN_ENGINES: tuple[str, ...] = ("codex", "claude", "agy", "gemini", "pi")

# Baseline relative cost proxy (USD per run) when real billing is unavailable
DEFAULT_COST_PROXY_USD: dict[str, float] = {
    "pi": 0.015,
    "gemini": 0.025,
    "agy": 0.030,
    "codex": 0.045,
    "claude": 0.065,
}

_UI_RE = re.compile(
    r"(?i)(\.html\b|\.css\b|\.svg\b|ui|ux|canvas|画布|样式|视觉|动效|配色|排版|界面|布局|弹窗|按钮)"
)
_OPS_RE = re.compile(
    r"(?i)(docker|build|installer|portable|worktree|git\b|ci\b|打包|构建|安装|部署|环境变量|脚本|回归|pytest)"
)
_REFACTOR_RE = re.compile(
    r"(?i)(refactor|architect|migrate|decouple|重构|架构|拆分|解耦|迁移|并发|调度|引擎)"
)
_REVIEW_RE = re.compile(
    r"(?i)(review|audit|analy|research|critic|评审|审校|分析|核查|调研|汇总)"
)


def radar_path(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("NXS_ENGINE_RADAR_PATH", "").strip()
    if env:
        return Path(env)
    return app_dir() / "engine-radar.json"


def _empty_store() -> dict[str, Any]:
    return {"version": _SCHEMA_VERSION, "samples": []}


def _load(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file():
            return _empty_store()
        raw = path.read_bytes()
        if not raw or len(raw) > 512 * 1024:
            return _empty_store()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("samples"), list):
            return _empty_store()
        return data
    except (OSError, ValueError, TypeError):
        return _empty_store()


def _save(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".engine-radar-") as tmp:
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


def classify_task_domain(
    goal: str = "",
    *,
    kind: str = "",
    write_scope: Iterable[str] = (),
    role_id: str = "",
) -> str:
    """Zero-cost deterministic classifier mapping a task/card into one of 5 radar domains."""
    role = (role_id or kind or "").strip().lower()
    scope = [str(p).strip().lower() for p in (write_scope or ()) if str(p).strip()]
    text = f"{goal or ''} {' '.join(scope)}"

    if role in ("visual_design", "visual_review"):
        return "ui_visual"
    if role in ("research", "review", "qa_critic", "summary", "assistant-readonly", "analysis"):
        return "analysis_review"
    if role in ("architect", "design"):
        return "code_refactor"
    if scope and all(p.endswith((".html", ".htm", ".css", ".svg")) for p in scope):
        return "ui_visual"
    if _UI_RE.search(text):
        return "ui_visual"
    if _OPS_RE.search(text):
        return "ops_build"
    if len(scope) >= 3 or _REFACTOR_RE.search(text):
        return "code_refactor"
    if role == "assistant" or len(scope) == 1:
        return "quick_fix"
    if _REVIEW_RE.search(text):
        return "analysis_review"
    return "quick_fix"


def record_outcome(
    project_root: Path | str | None,
    *,
    engine: str,
    slot: str,
    domain: str,
    ok: bool,
    first_pass: bool | None = None,
    elapsed_sec: float = 0.0,
    cost_usd: float = 0.0,
    run_id: str = "",
    now: float | None = None,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Append a bounded execution outcome sample to the shared engine-radar ledger."""
    eng = str(engine or "").strip().lower()
    sl = str(slot or "").strip().lower()
    dom = domain if domain in DOMAINS else "quick_fix"
    if not eng or not sl:
        return {}
    ts = time.time() if now is None else float(now)
    sample = {
        "engine": eng,
        "slot": sl,
        "domain": dom,
        "ok": bool(ok),
        "first_pass": bool(ok if first_pass is None else first_pass),
        "elapsed_sec": max(0.0, round(float(elapsed_sec or 0.0), 2)),
        "cost_usd": max(0.0, round(float(cost_usd or 0.0), 5)),
        "project": Path(project_root).resolve().name if project_root else "",
        "run_id": str(run_id or "")[:64],
        "ts": ts,
        "at": now_iso(),
    }
    target = radar_path(path)
    with _LOCK:
        data = _load(target)
        samples = data["samples"]
        samples.append(sample)
        if len(samples) > _MAX_SAMPLES:
            data["samples"] = samples[-_MAX_SAMPLES:]
        _save(target, data)
    return sample


def _aggregate_metrics(
    samples: list[dict[str, Any]],
    *,
    now: float,
    window_days: int = 30,
) -> dict[tuple[str, str], dict[str, Any]]:
    cutoff = now - max(1, int(window_days)) * 86400.0
    buckets: dict[tuple[str, str], dict[str, float]] = {}

    for row in samples:
        if not isinstance(row, dict):
            continue
        ts = float(row.get("ts") or 0.0)
        if ts < cutoff:
            continue
        eng = str(row.get("engine") or "").strip().lower()
        dom = str(row.get("domain") or "").strip().lower()
        if not eng or dom not in DOMAINS:
            continue
        age = max(0.0, now - ts)
        weight = math.pow(0.5, age / HALF_LIFE_SECONDS)
        b = buckets.setdefault(
            (eng, dom),
            {"w_sum": 0.0, "w_win": 0.0, "w_sec": 0.0, "w_cost": 0.0, "count": 0.0},
        )
        b["w_sum"] += weight
        if row.get("first_pass", row.get("ok")):
            b["w_win"] += weight
        b["w_sec"] += weight * max(0.0, float(row.get("elapsed_sec") or 0.0))
        cost = float(row.get("cost_usd") or 0.0)
        if cost <= 0.0:
            cost = DEFAULT_COST_PROXY_USD.get(eng, 0.04)
        b["w_cost"] += weight * cost
        b["count"] += 1.0

    result: dict[tuple[str, str], dict[str, Any]] = {}
    alpha, beta = 1.5, 1.0
    for (eng, dom), b in buckets.items():
        w_sum = b["w_sum"]
        win_rate = (b["w_win"] + alpha) / (w_sum + alpha + beta)
        avg_sec = b["w_sec"] / w_sum if w_sum > 0 else 20.0
        avg_cost = b["w_cost"] / w_sum if w_sum > 0 else DEFAULT_COST_PROXY_USD.get(eng, 0.04)
        eff_cost = (avg_cost + 0.0005 * avg_sec) / max(0.15, win_rate)
        result[(eng, dom)] = {
            "samples": int(b["count"]),
            "winRate": round(win_rate, 3),
            "avgSeconds": round(avg_sec, 1),
            "effectiveCost": round(eff_cost, 4),
        }
    return result


def _score_engine_in_domain(
    eng: str,
    stats: dict[str, Any] | None,
    *,
    policy: str = "balanced",
    attempt: int = 1,
) -> tuple[float, dict[str, Any]]:
    if stats is None:
        win_rate = 0.6
        avg_sec = 25.0
        base_cost = DEFAULT_COST_PROXY_USD.get(eng, 0.04)
        eff_cost = (base_cost + 0.0005 * avg_sec) / win_rate
        samples = 0
    else:
        win_rate = float(stats["winRate"])
        avg_sec = float(stats["avgSeconds"])
        eff_cost = float(stats["effectiveCost"])
        samples = int(stats["samples"])

    # Normalize cost inverse and speed into (0, 1]
    cost_norm = 1.0 / (1.0 + eff_cost * 12.0)
    speed_norm = 1.0 / (1.0 + avg_sec / 45.0)

    if attempt >= 2:
        w_win, w_cost, w_speed = 0.75, 0.10, 0.15
    elif policy == "economy":
        w_win, w_cost, w_speed = 0.35, 0.50, 0.15
    else:
        w_win, w_cost, w_speed = 0.50, 0.30, 0.20

    raw_score = 100.0 * (w_win * win_rate + w_cost * cost_norm + w_speed * speed_norm)
    # Light cold-start exploration bonus so newly added/rarely tried engines aren't starved
    explore_bonus = 4.0 * max(0.0, (5.0 - samples) / 5.0) if attempt == 1 else 0.0
    total = round(min(100.0, raw_score + explore_bonus), 1)
    return total, {
        "engine": eng,
        "score": total,
        "winRate": round(win_rate, 3),
        "avgSeconds": round(avg_sec, 1),
        "effectiveCost": round(eff_cost, 4),
        "samples": samples,
    }


def recommend_engine(
    project_root: Path | str | None,
    slot: str,
    *,
    goal: str = "",
    kind: str = "",
    write_scope: Iterable[str] = (),
    role_id: str = "",
    primary: str = "",
    available: Iterable[str] | None = None,
    exclude: Iterable[str] = (),
    policy: str | None = None,
    attempt: int = 1,
    allow_uncontained_worker: bool = False,
    now: float | None = None,
    path: Path | str | None = None,
    health_file: Path | str | None = None,
) -> dict[str, Any]:
    """Recommend the best available CLI engine and effort tier for a given slot & task."""
    ts = time.time() if now is None else float(now)
    sl = str(slot or "worker").strip().lower()
    active_policy = (
        policy
        if policy in config_schema.ROUTING_POLICIES
        else (config_schema.routing_policy(project_root) if project_root else config_schema.DEFAULT_ROUTING_POLICY)
    )
    domain = classify_task_domain(goal, kind=kind, write_scope=write_scope, role_id=role_id)
    scope_list = [str(p).strip() for p in (write_scope or ()) if str(p).strip()]

    avail_set = {str(c).strip().lower() for c in available if str(c).strip()} if available is not None else None
    excl_set = {str(c).strip().lower() for c in (exclude or ()) if str(c).strip()}

    defaults = list(cli_health.DEFAULT_FALLBACK_ORDER.get(sl, ("codex", "claude", "agy", "gemini", "pi")))
    if sl == "worker" and allow_uncontained_worker:
        defaults = ["codex", "claude", "pi", "agy", "gemini"]

    candidates: list[str] = []
    if primary:
        p_norm = primary.strip().lower()
        if p_norm not in defaults:
            defaults.insert(0, p_norm)

    for eng in defaults:
        if eng in excl_set:
            continue
        if sl == "worker" and not allow_uncontained_worker and eng != "codex":
            continue
        if avail_set is not None and eng not in avail_set:
            continue
        cooled, _rem = cli_health.is_in_cooldown(eng, sl, now=ts, path=health_file)
        if cooled:
            continue
        if eng not in candidates:
            candidates.append(eng)

    if not candidates:
        fallback_eng = (primary or (defaults[0] if defaults else "codex")).strip().lower()
        return {
            "engine": fallback_eng,
            "domain": domain,
            "policy": active_policy,
            "effort": "high" if attempt >= 2 else "",
            "reason": "无未冷却候选，保留默认引擎",
            "scores": [],
        }

    if active_policy == "fixed":
        chosen = primary.strip().lower() if primary and primary.strip().lower() in candidates else candidates[0]
        return {
            "engine": chosen,
            "domain": domain,
            "policy": active_policy,
            "effort": "high" if attempt >= 2 else "",
            "reason": f"固定槽位模式 · 使用 {chosen}",
            "scores": [],
        }

    target = radar_path(path)
    with _LOCK:
        samples = list(_load(target)["samples"])
    metrics = _aggregate_metrics(samples, now=ts, window_days=30)

    # Cold-start preservation: only override primary when we have sufficient domain evidence (>=3 samples),
    # or when explicitly in economy mode / rework escalation (attempt >= 2).
    has_domain_evidence = any(
        int((metrics.get((eng, domain)) or {}).get("samples", 0)) >= 3
        for eng in candidates
    )
    scored: list[dict[str, Any]] = []
    for idx, eng in enumerate(candidates):
        score, detail = _score_engine_in_domain(
            eng,
            metrics.get((eng, domain)),
            policy=active_policy,
            attempt=attempt,
        )
        detail["_order"] = idx
        scored.append(detail)

    if has_domain_evidence or active_policy == "economy" or attempt >= 2:
        scored.sort(key=lambda item: (-item["score"], item["_order"]))
    elif primary and primary.strip().lower() in candidates:
        p_norm = primary.strip().lower()
        scored.sort(key=lambda item: (0 if item["engine"] == p_norm else 1, item["_order"]))

    for item in scored:
        item.pop("_order", None)

    best = scored[0]
    effort = ""
    if attempt >= 2:
        effort = "high"
    elif domain == "quick_fix" and len(scope_list) <= 1 and best["winRate"] >= 0.65:
        effort = "low"

    dom_label = DOMAIN_LABELS.get(domain, domain)
    mode_tag = "返工升档" if attempt >= 2 else ("省钱优先" if active_policy == "economy" else "智能均衡")
    reason = (
        f"自适应路由（{mode_tag} · {dom_label}）：选择 {best['engine']}"
        f"（胜率 {int(round(best['winRate'] * 100))}% · 均耗 {best['avgSeconds']}s）"
    )
    return {
        "engine": best["engine"],
        "domain": domain,
        "policy": active_policy,
        "effort": effort,
        "reason": reason,
        "scores": scored,
    }


def radar_snapshot(
    project_root: Path | str | None = None,
    *,
    window_days: int = 30,
    now: float | None = None,
    path: Path | str | None = None,
    health_file: Path | str | None = None,
) -> dict[str, Any]:
    """Return full engine × domain radar matrix and active routing policy for UI display."""
    ts = time.time() if now is None else float(now)
    policy = config_schema.routing_policy(project_root) if project_root else config_schema.DEFAULT_ROUTING_POLICY
    target = radar_path(path)
    with _LOCK:
        samples = list(_load(target)["samples"])
    metrics = _aggregate_metrics(samples, now=ts, window_days=window_days)

    engines_seen = list(KNOWN_ENGINES)
    for eng, _dom in metrics:
        if eng not in engines_seen:
            engines_seen.append(eng)

    engines_out: list[dict[str, Any]] = []
    for eng in engines_seen:
        domain_rows: dict[str, dict[str, Any]] = {}
        total_samples = 0
        weighted_wins = 0.0
        weighted_sec = 0.0
        for dom in DOMAINS:
            st = metrics.get((eng, dom))
            if st:
                score, detail = _score_engine_in_domain(eng, st, policy=policy, attempt=1)
                domain_rows[dom] = {
                    "score": score,
                    "winRate": detail["winRate"],
                    "avgSeconds": detail["avgSeconds"],
                    "effectiveCost": detail["effectiveCost"],
                    "samples": detail["samples"],
                }
                total_samples += detail["samples"]
                weighted_wins += detail["winRate"] * detail["samples"]
                weighted_sec += detail["avgSeconds"] * detail["samples"]

        cooled, rem_sec = cli_health.is_in_cooldown(eng, "*", now=ts, path=health_file)
        if not cooled:
            for probe_slot in ("strategist", "commander", "worker"):
                c2, r2 = cli_health.is_in_cooldown(eng, probe_slot, now=ts, path=health_file)
                if c2 and r2 > rem_sec:
                    cooled, rem_sec = True, r2

        engines_out.append({
            "engine": eng,
            "samples": total_samples,
            "overallWinRate": round(weighted_wins / total_samples, 3) if total_samples else None,
            "avgSeconds": round(weighted_sec / total_samples, 1) if total_samples else None,
            "cooldown": cooled,
            "cooldownRemainingSec": rem_sec,
            "domains": domain_rows,
        })

    return {
        "ok": True,
        "policy": policy,
        "policies": list(config_schema.ROUTING_POLICIES),
        "domains": [{"id": d, "label": DOMAIN_LABELS[d]} for d in DOMAINS],
        "windowDays": int(window_days),
        "totalSamples": len(samples),
        "engines": engines_out,
    }
