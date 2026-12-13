# -*- coding: utf-8 -*-
"""实验功能开关：优先写 nexus.db 的 feature_mirror，缺库时退回本地 JSON。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from nexus_core.paths import now_iso


class FeatureStore:
    def __init__(self, project_root: str | Path, project_id: str = "",
                 ledger=None):
        self.project_root = Path(project_root)
        self.project_id = project_id or str(self.project_root)
        self.ledger = ledger

    def _local_path(self) -> Path:
        return self.project_root / ".nexus" / "features.json"

    def _local(self) -> dict[str, Any]:
        path = self._local_path()
        try:
            if path.is_file():
                value = json.loads(path.read_text(encoding="utf-8"))
                return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _write_local(self, data: dict[str, Any]) -> None:
        path = self._local_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        temp.replace(path)

    def get(self, feature_id: str) -> dict[str, Any] | None:
        if self.ledger is not None:
            value = self.ledger.feature(self.project_id, feature_id)
            if value is not None:
                return value
        return self._local().get(feature_id)

    def set(self, feature_id: str, payload: dict[str, Any]) -> None:
        data = dict(payload)
        data.setdefault("enabled", True)
        data["updated_at"] = now_iso()
        if self.ledger is not None:
            self.ledger.set_feature(self.project_id, feature_id, data)
        local = self._local()
        local[feature_id] = data
        self._write_local(local)

    def enable(self, feature_id: str) -> None:
        self.set(feature_id, {"enabled": True})

    def disable(self, feature_id: str) -> None:
        self.set(feature_id, {"enabled": False})

    def listing(self) -> dict[str, dict[str, Any]]:
        if self.ledger is not None:
            return {row["feature_id"]: row.get("payload", {})
                    for row in self.ledger.list_features(self.project_id)}
        return self._local()

    def expire(self, feature_id: str) -> None:
        if self.ledger is not None:
            self.ledger.delete_feature(self.project_id, feature_id)
        data = self._local()
        if feature_id in data:
            data.pop(feature_id, None)
            self._write_local(data)
