# -*- coding: utf-8 -*-
"""<项目>/.nexus/config.json 的统一读写。

完整兼容旧 nexus 字段，并扩展：
- guardRules：高危门禁规则
- shadowWatchEnabled：影子时间河开关
- engines：三棒高性能 CLI 路由
未知字段一律原样保留。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from nexus_core.paths import now_iso

DEFAULT_GUARD_RULES: dict[str, Any] = {
    "outsideRoot": True,
    "protectedPaths": [".git", ".nexus", "node_modules"],
    "lockfiles": ["package-lock.json", "pnpm-lock.yaml", "yarn.lock",
                  "poetry.lock", "Pipfile.lock", "Cargo.lock", "go.sum"],
    "denyPatterns": ["rm -rf /", "git push --force", "git reset --hard",
                     "Remove-Item -Recurse -Force"],
}

DEFAULT_ENGINES: dict[str, str] = {
    "strategist": "agy",
    "commander": "codex",
    "worker": "codex",
}

ROUTING_POLICIES: tuple[str, ...] = ("fixed", "balanced", "economy")
DEFAULT_ROUTING_POLICY = "balanced"


def config_path(project_root: str | Path) -> Path:
    return Path(project_root) / ".nexus" / "config.json"


def defaults(project_root: str | Path) -> dict[str, Any]:
    name = Path(project_root).resolve().name
    return {
        "name": name,
        "testCommand": "",
        "scanRoots": [{"id": "root_main", "path": ".", "kind": "root", "enabled": True}],
        "defaultExecutor": "claude",
        "updatedAt": now_iso(),
        "guardRules": dict(DEFAULT_GUARD_RULES),
        "shadowWatchEnabled": True,
        "engines": dict(DEFAULT_ENGINES),
        "routingPolicy": DEFAULT_ROUTING_POLICY,
    }


def load(project_root: str | Path) -> dict[str, Any]:
    path = config_path(project_root)
    data: dict[str, Any] = {}
    try:
        if path.is_file():
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                data = value
    except (OSError, json.JSONDecodeError):
        data = {}
    merged = defaults(project_root)
    merged.update(data)
    # 扩展字段做深合并，避免旧文件缺失子键
    for key, default_value in (("guardRules", DEFAULT_GUARD_RULES),
                               ("engines", DEFAULT_ENGINES)):
        current = merged.get(key)
        if not isinstance(current, dict):
            current = {}
        merged[key] = {**default_value, **current}
    return merged


def save(project_root: str | Path, config: dict[str, Any]) -> Path:
    path = config_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(config)
    payload["updatedAt"] = now_iso()
    fd, temp = tempfile.mkstemp(prefix="config-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, path)
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass
    return path


def ensure(project_root: str | Path, name: str | None = None) -> dict[str, Any]:
    config = load(project_root)
    if name:
        config["name"] = name
    if not config_path(project_root).is_file():
        save(project_root, config)
    return config


def engines(project_root: str | Path) -> dict[str, str]:
    value = load(project_root).get("engines")
    if not isinstance(value, dict):
        return dict(DEFAULT_ENGINES)
    return {**DEFAULT_ENGINES,
            **{k: str(v) for k, v in value.items() if k in DEFAULT_ENGINES}}


def guard_rules(project_root: str | Path) -> dict[str, Any]:
    value = load(project_root).get("guardRules")
    if not isinstance(value, dict):
        return dict(DEFAULT_GUARD_RULES)
    return {**DEFAULT_GUARD_RULES, **value}


def routing_policy(project_root: str | Path) -> str:
    value = str(load(project_root).get("routingPolicy") or DEFAULT_ROUTING_POLICY).strip().lower()
    return value if value in ROUTING_POLICIES else DEFAULT_ROUTING_POLICY


def set_routing_policy(project_root: str | Path, policy: str) -> str:
    clean = str(policy or "").strip().lower()
    if clean not in ROUTING_POLICIES:
        raise ValueError(f"无效的路由策略：{policy}")
    cfg = load(project_root)
    cfg["routingPolicy"] = clean
    save(project_root, cfg)
    return clean
