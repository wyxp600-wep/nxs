# -*- coding: utf-8 -*-
"""把每次真实运行写入 nexus.db 的全局索引。

测试进程默认不写真实库；需要时显式传 db_path。
"""

from __future__ import annotations

import sys
from pathlib import Path

from nexus_core.db_ledger import Ledger
from nexus_core.paths import canonical_root


def _ledger(db_path=None) -> Ledger | None:
    if db_path is None and "unittest" in sys.modules:
        return None
    return Ledger(db_path)


def _project(ledger: Ledger, cwd: Path) -> str:
    return ledger.upsert_project(Path(cwd).name, canonical_root(cwd))


def index_run_start(cwd: str | Path, run_id: str, requirement: str,
                    db_path=None) -> None:
    ledger = _ledger(db_path)
    if ledger is None:
        return
    try:
        project_id = _project(ledger, Path(cwd))
        ledger.record_event(project_id, "run_started", {
            "run_id": run_id,
            "requirement": " ".join((requirement or "").split())[:500],
        })
    finally:
        ledger.close()


def index_run_finish(cwd: str | Path, run_id: str, status: str,
                     state: dict, db_path=None) -> None:
    ledger = _ledger(db_path)
    if ledger is None:
        return
    try:
        project_id = _project(ledger, Path(cwd))
        changes = state.get("changes") if isinstance(state.get("changes"), dict) else {}
        ledger.record_event(project_id, "run_finished", {
            "run_id": run_id,
            "status": status,
            "phase": state.get("phase", ""),
            "total_seconds": state.get("total_seconds", 0),
            "changed_count": changes.get("count"),
            "repair_round": state.get("repair_round", 0),
        })
    finally:
        ledger.close()
