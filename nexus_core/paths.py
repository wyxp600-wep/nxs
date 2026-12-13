# -*- coding: utf-8 -*-
r"""跨项目共享的路径、时间与 ID 规则。

必须与旧 nexus（Rust）保持一致：
- 项目根用 `\\?\C:\...` 形式登记；
- 时间戳为 UTC+8 ISO-8601；
- ID 形如 `proj_<epoch_ms>_<seq>`。
"""

from __future__ import annotations

import itertools
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SEQ = itertools.count(1)
_SEQ_LOCK = threading.Lock()
CST = timezone(timedelta(hours=8))


def app_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = str(Path.home() / "AppData" / "Local")
    return Path(base) / "AIDevNexus"


def db_path() -> Path:
    return app_dir() / "nexus.db"


def backup_path() -> Path:
    """首次写入前的一次性备份，名字按合并方案固定。"""
    return app_dir() / "nexus.db.pre-nxs.bak"


def canonical_root(path: str | Path) -> str:
    """返回与 Rust fs::canonicalize 对齐的项目根字符串。"""
    resolved = Path(path).resolve()
    text = str(resolved)
    if os.name != "nt":
        return text
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def from_canonical(text: str) -> Path:
    if os.name == "nt" and text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[len("\\\\?\\UNC\\"):])
    if os.name == "nt" and text.startswith("\\\\?\\"):
        return Path(text[len("\\\\?\\"):])
    return Path(text)


def now_iso() -> str:
    return datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def now_ms() -> int:
    return int(time.time() * 1000)


def next_id(prefix: str) -> str:
    with _SEQ_LOCK:
        seq = next(_SEQ)
    return f"{prefix}_{now_ms()}_{seq}"


def run_id(path: str | Path) -> str:
    return Path(path).name


def safe_ref_component(value: str) -> str:
    """Git ref 只允许这些字符；非法字符替换成 -。"""
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    cleaned = "".join(ch if ch in allowed else "-" for ch in value).strip(".-")
    return cleaned or "run"
