# -*- coding: utf-8 -*-
"""nexus_core：无头数据底座。

只依赖 Python 3.10 标准库；GUI/TUI/CLI 共用。
真相源仍是 <项目>/.nexus/runs/<run_id>/ 下的 JSON/MD 文件，
nexus.db 只做全局索引与审计。
"""

from __future__ import annotations

__all__ = [
    "paths",
    "config_schema",
    "db_ledger",
    "lock_manager",
    "git_refs",
    "process_job",
    "supervisor",
]
