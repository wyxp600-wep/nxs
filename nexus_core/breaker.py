# -*- coding: utf-8 -*-
"""熔断器：同一任务连续两次验收失败，自动回滚并挂起。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexus_core.paths import now_iso

MAX_CONSECUTIVE_FAILURES = 2
MAX_KEYS = 64


@dataclass
class BreakerState:
    key: str
    failures: int = 0
    status: str = "closed"          # closed / tripped
    reason: str = ""
    checkpoint: str = ""
    updated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "failures": self.failures,
            "status": self.status,
            "reason": self.reason,
            "checkpoint": self.checkpoint,
            "updated_at": self.updated_at,
        }


def _path(project_root: str | Path) -> Path:
    return Path(project_root) / ".nexus" / "breaker.json"


def _read_all(project_root: str | Path) -> dict[str, Any]:
    path = _path(project_root)
    try:
        if path.is_file():
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def _write_all(project_root: str | Path, data: dict[str, Any]) -> None:
    path = _path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = list(data.items())[-MAX_KEYS:]
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(dict(items), ensure_ascii=False, indent=2),
                    encoding="utf-8")
    temp.replace(path)


def read(project_root: str | Path, key: str) -> BreakerState:
    row = _read_all(project_root).get(key) or {}
    return BreakerState(
        key=key,
        failures=int(row.get("failures", 0) or 0),
        status=str(row.get("status", "closed") or "closed"),
        reason=str(row.get("reason", "") or ""),
        checkpoint=str(row.get("checkpoint", "") or ""),
        updated_at=str(row.get("updated_at", "") or ""),
    )


def record_failure(project_root: str | Path, key: str, reason: str = "",
                   checkpoint: str = "") -> BreakerState:
    data = _read_all(project_root)
    row = data.get(key) if isinstance(data.get(key), dict) else {}
    failures = int(row.get("failures", 0) or 0) + 1
    state = BreakerState(
        key=key,
        failures=failures,
        status="tripped" if failures >= MAX_CONSECUTIVE_FAILURES else "closed",
        reason=reason,
        checkpoint=checkpoint or str(row.get("checkpoint", "") or ""),
        updated_at=now_iso(),
    )
    data[key] = state.as_dict()
    _write_all(project_root, data)
    return state


def record_success(project_root: str | Path, key: str) -> None:
    data = _read_all(project_root)
    if key in data:
        data.pop(key, None)
        _write_all(project_root, data)


def trip(project_root: str | Path, key: str, reason: str = "",
         checkpoint: str = "") -> BreakerState:
    data = _read_all(project_root)
    state = BreakerState(key=key, failures=MAX_CONSECUTIVE_FAILURES,
                         status="tripped", reason=reason, checkpoint=checkpoint,
                         updated_at=now_iso())
    data[key] = state.as_dict()
    _write_all(project_root, data)
    return state


def is_tripped(project_root: str | Path, key: str) -> bool:
    return read(project_root, key).status == "tripped"


def clear(project_root: str | Path, key: str) -> None:
    record_success(project_root, key)
