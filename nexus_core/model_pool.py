"""Explicit, per-project model permissions. Compatible endpoints, no ambient credentials."""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import time
from urllib.parse import urlsplit

from nexus_core.product_runtime import AdmissionError, Runtime

DEFAULT = {
    "cash_enabled": False,
    "allow_upload": False,
    "project": 0,
    "day": 0,
    "task": 0,
    "review_reserve": 0,
    "models": [],
}
ROLES = {"code", "plan", "audit", "critic", "operator"}


def validate(cfg):
    if not isinstance(cfg, dict) or cfg.keys() != DEFAULT.keys():
        raise ValueError("资源配置字段不完整")
    if any(type(cfg[key]) is not bool for key in ("cash_enabled", "allow_upload")):
        raise ValueError("请明确授权状态")
    if any(
        type(cfg[key]) is not int or not 0 <= cfg[key] <= 100_000_000
        for key in ("task", "day", "project", "review_reserve")
    ):
        raise ValueError("额度须为非负整数")
    if not cfg["task"] <= cfg["day"] <= cfg["project"]:
        raise ValueError("现金上限应满足 单任务 ≤ 每日 ≤ 项目")
    if not isinstance(cfg["models"], list) or len(cfg["models"]) > 24:
        raise ValueError("模型列表过长")
    seen = {"codex"}
    for item in cfg["models"]:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "model",
            "family",
            "url",
            "key_env",
            "roles",
            "remote",
            "rate",
            "max_tokens",
        }:
            raise ValueError("请完整填写模型配置，仅可填写密钥环境变量名")
        for key in ("id", "model", "family"):
            if not isinstance(item[key], str) or not re.fullmatch(r"[\w./:-]{1,128}", item[key]):
                raise ValueError("模型标识无效")
        if item["id"] in seen:
            raise ValueError("渠道名称重复")
        seen.add(item["id"])
        if not isinstance(item["url"], str) or len(item["url"]) > 512:
            raise ValueError("模型地址无效")
        url = urlsplit(item["url"])
        if (
            url.username is not None
            or url.query
            or url.fragment
            or not url.hostname
            or not url.path.endswith("/chat/completions")
            or "\\" in item["url"]
            or type(item["remote"]) is not bool
            or url.scheme not in ("http", "https")
            or not isinstance(item["key_env"], str)
            or not re.fullmatch(r"(?:NXS_[A-Z0-9_]{1,64})?", item["key_env"])
        ):
            raise ValueError("需要完整的兼容渠道地址与 NXS_ 开头的密钥变量名")
        if type(item["max_tokens"]) is not int or not 256 <= item["max_tokens"] <= 4_000_000:
            raise ValueError("请填写服务端的上下文硬上限")
        if type(item["rate"]) is not int or not 0 <= item["rate"] <= 10_000_000:
            raise ValueError("单价须是每百万 Token 的最高单价，单位为分")
        if item["remote"]:
            if not item["rate"] or url.scheme != "https" or not item["key_env"]:
                raise ValueError("远程模型需要 HTTPS、授权变量和最高单价")
        elif url.hostname not in ("127.0.0.1", "::1") or item["rate"] or item["key_env"]:
            raise ValueError("本地免费模型只允许无密钥的回环地址")
        if (
            not isinstance(item["roles"], list)
            or not item["roles"]
            or any(not isinstance(role, str) or role not in ROLES for role in item["roles"])
        ):
            raise ValueError("未指定有效模型能力")


def history(runtime):
    with runtime._connect() as conn:
        if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='charges'").fetchone():
            return []
        return [
            dict(row)
            for row in conn.execute(
                "SELECT engine,purpose,COUNT(*) attempts,SUM(outcome='completed') completed,"
                "SUM(tokens) tokens,SUM(elapsed) seconds,SUM(billed) settled,"
                "SUM(CASE WHEN billed IS NULL THEN ceiling ELSE 0 END) held,MAX(retry_after) cooldown "
                "FROM calls LEFT JOIN charges ON ticket=id GROUP BY engine,purpose"
            )
        ]


def effective_unit_cost(item: dict, row: dict | None = None) -> float:
    """Estimate effective cost per accepted delivery (accounting for rework/failures)."""
    row = row or {}
    attempts = row.get("attempts") or 0
    completed = row.get("completed") or 0
    settled = row.get("settled") or 0
    success_rate = (completed + 1) / (attempts + 2)
    if completed > 0 and settled > 0:
        return round(settled / completed, 2)
    return round((item.get("rate") or 0) / success_rate, 2)


def model_stats(runtime) -> list[dict]:
    cfg = runtime.resources() or DEFAULT
    rows = history(runtime)
    by_engine: dict[str, dict] = {}
    for row in rows:
        eng = row["engine"]
        agg = by_engine.setdefault(
            eng, {"attempts": 0, "completed": 0, "tokens": 0, "seconds": 0.0, "settled": 0, "cooldown": 0}
        )
        agg["attempts"] += row.get("attempts") or 0
        agg["completed"] += row.get("completed") or 0
        agg["tokens"] += row.get("tokens") or 0
        agg["seconds"] += row.get("seconds") or 0.0
        agg["settled"] += row.get("settled") or 0
        agg["cooldown"] = max(agg["cooldown"], row.get("cooldown") or 0)
    out = []
    for item in cfg.get("models", []):
        row = by_engine.get(item["id"], {})
        attempts = row.get("attempts", 0)
        completed = row.get("completed", 0)
        out.append({
            "id": item["id"],
            "model": item["model"],
            "family": item["family"],
            "remote": item["remote"],
            "rate": item["rate"],
            "attempts": attempts,
            "completed": completed,
            "success_rate": round(completed / attempts, 3) if attempts else None,
            "effective_cost": effective_unit_cost(item, row),
            "avg_seconds": round(row.get("seconds", 0.0) / attempts, 2) if attempts else None,
            "cooldown": row.get("cooldown", 0),
        })
    return out


def routes(runtime, purpose):
    cfg = runtime.resources() or DEFAULT
    validate(cfg)
    stats = {row["engine"]: row for row in history(runtime) if row["purpose"] == purpose}

    def rank(item):
        row = stats.get(item["id"], {})
        return (
            item["remote"],
            effective_unit_cost(item, row),
            -(row.get("completed", 0) + 1) / (row.get("attempts", 0) + 2),
            item["rate"],
            (row.get("seconds") or 0) / max(1, row.get("attempts", 0)),
        )

    return sorted(
        (
            item
            for item in cfg["models"]
            if purpose in item["roles"]
            and (not item["remote"] or (cfg["cash_enabled"] and cfg["allow_upload"]))
            and (stats.get(item["id"], {}).get("cooldown") or 0) <= time.time()
        ),
        key=rank,
    )


def next_recovery(runtime, purpose):
    cfg = runtime.resources() or DEFAULT
    enabled = {item["id"] for item in cfg["models"]
               if purpose in item["roles"] and (not item["remote"] or
               (cfg["cash_enabled"] and cfg["allow_upload"] and os.environ.get(item["key_env"])))}
    now = time.time()
    return min((row["cooldown"] for row in history(runtime)
                if row["engine"] in enabled and row["purpose"] == purpose
                and now < (row["cooldown"] or 0) < 253402300799), default=None)


def invoke(
    runtime: Runtime, purpose, content, task, *, lane="main", job=None, exclude=(), exclude_models=()
):
    for attempt in range(2):
        try:
            return _attempt(runtime, purpose, content, task, lane=lane, job=job,
                            exclude=exclude, exclude_models=exclude_models)
        except AdmissionError as error:
            msg = str(error)
            if (
                not job
                or attempt
                or ("触发限流" not in msg and "临时冷却" not in msg)
                or "回执不明确" in msg
            ):
                raise
            resume = next_recovery(runtime, purpose)
            if not resume or resume - time.time() >= runtime.time_left(job):
                raise
            runtime.wait_during_job(job, resume)


def _attempt(runtime, purpose, content, task, *, lane, job, exclude, exclude_models):
    errors = []
    for item in routes(runtime, purpose):
        if item["family"].casefold() in exclude or item["model"].casefold() in exclude_models:
            continue
        key = os.environ.get(item["key_env"], "") if item["remote"] else ""
        if item["remote"] and not key:
            errors.append("缺少授权的环境变量")
            continue
        if item["remote"]:
            from nexus_core.deliveries import _DEVELOPMENT

            material = (
                content
                if isinstance(content, str)
                else "\n".join(str(part.get("text", "")) for part in content)
            )
            if _DEVELOPMENT.search(material) or re.search(
                r"(?i)bearer\s+\S{12,}|\bsk-[a-z0-9_-]{15,}|-----BEGIN .*PRIVATE KEY", material
            ):
                raise AdmissionError("材料含开发地址或敏感字段，已停止发送")
        url = urlsplit(item["url"])
        deadline = min(180, runtime.time_left(job)) if job else 180
        transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        client = transport(url.hostname, url.port, timeout=deadline)
        payload = json.dumps(
            {
                "model": item["model"],
                "stream": False,
                "max_tokens": min(item["max_tokens"] // 2, 16384 if purpose == "code" else 3000),
                "messages": [{"role": "user", "content": content}],
            },
            ensure_ascii=False,
        ).encode()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
        try:
            ticket = runtime.reserve(
                item["id"], task, lane=lane, job=job, required=True, model=item, purpose=purpose
            )
        except AdmissionError as exc:
            errors.append(str(exc))
            continue
        status, tokens, cost, retry = "unknown", None, None, 0
        start = time.monotonic()
        try:
            client.request("POST", url.path, body=payload, headers=headers)
            response = client.getresponse()
            if response.status == 429:
                delay = response.getheader("Retry-After", "")
                retry = time.time() + int(delay) if re.fullmatch(r"\d{1,6}", delay) else 253402300799
                status, cost = "failed", 0
                errors.append("模型触发限流，已停用至已知恢复时间或手工核对")
                continue
            if response.status in (408, 502, 503, 504):
                delay = response.getheader("Retry-After", "")
                if re.fullmatch(r"\d{1,6}", delay):
                    retry = time.time() + int(delay)
                elif item["remote"]:
                    retry = time.time() + 60
                status, cost = "failed", 0
                errors.append(f"渠道 {item['id']} 返回 HTTP {response.status}，已临时冷却并切换备用渠道")
                continue
            if response.status != 200:
                raise ValueError("渠道未返回有效结果")
            result = json.loads(response.read(2_000_000))
            value = result["choices"][0]["message"]["content"]
            tokens = (result.get("usage") or {}).get("total_tokens")
            if type(tokens) is not int or not 0 < tokens <= item["max_tokens"]:
                tokens = None
                if item["remote"]:
                    raise ValueError("调用量无法核实")
            cost = (tokens or 0) * item["rate"]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("模型未返回内容")
            status = "completed"
            if job:
                runtime.time_left(job)
            return value.strip(), item
        except (ConnectionRefusedError, socket.gaierror):
            status, cost = "failed", 0
            if item["remote"]:
                retry = time.time() + 60
            errors.append(f"渠道 {item['id']} 无法建立连接，已临时冷却并切换备用渠道")
            continue
        except (ValueError, KeyError, IndexError, TypeError, OSError, http.client.HTTPException) as exc:
            if item["remote"]:
                raise AdmissionError("外部调用回执不明确，已冻结该渠道及本次费用，禁止自动重试") from exc
            status, cost = "failed", 0
            errors.append("本地模型无响应或返回值无效")
        finally:
            client.close()
            runtime.settle(
                ticket, status, usage=tokens, bill=cost, retry=retry, elapsed=time.monotonic() - start
            )
    raise AdmissionError("；".join(dict.fromkeys(errors)) or "没有已授权且符合能力要求的模型渠道")
