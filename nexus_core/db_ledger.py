# -*- coding: utf-8 -*-
"""nexus.db 的兼容账本。

原则：
- 真相源仍是 .nexus/runs 下的 JSON/MD；这里只做全局索引与审计。
- 不写 schema_migrations，不复制 Rust 的迁移版本。
- 所有写入经单线程队列串行化；连接开 WAL + busy_timeout=5000。
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nexus_core.paths import backup_path, db_path, next_id, now_iso

SCHEMA: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS projects (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        root_path   TEXT NOT NULL UNIQUE,
        git_root    TEXT,
        created_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id              TEXT PRIMARY KEY,
        project_id      TEXT NOT NULL,
        title           TEXT NOT NULL,
        goal            TEXT NOT NULL,
        status          TEXT NOT NULL,
        owner_type      TEXT NOT NULL,
        owner_id        TEXT,
        universe        TEXT NOT NULL,
        worktree_id     TEXT,
        acceptance      TEXT NOT NULL,
        test_commands   TEXT NOT NULL,
        budget_tokens   INTEGER NOT NULL,
        budget_usd      REAL NOT NULL,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        id           TEXT PRIMARY KEY,
        project_id   TEXT NOT NULL,
        task_id      TEXT,
        agent_id     TEXT,
        universe     TEXT NOT NULL,
        type         TEXT NOT NULL,
        file         TEXT,
        line         INTEGER,
        before_text  TEXT,
        after_text   TEXT,
        payload_json TEXT NOT NULL,
        created_at   TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS telemetry_usage (
        id                  TEXT PRIMARY KEY,
        project_id          TEXT NOT NULL,
        task_id             TEXT,
        agent_id            TEXT NOT NULL,
        universe            TEXT NOT NULL,
        model               TEXT NOT NULL,
        input_tokens        INTEGER NOT NULL,
        output_tokens       INTEGER NOT NULL,
        cache_read_tokens   INTEGER NOT NULL,
        cache_write_tokens  INTEGER NOT NULL,
        cost_usd            REAL NOT NULL,
        source              TEXT NOT NULL,
        created_at          TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_log (
        id           TEXT PRIMARY KEY,
        project_id   TEXT NOT NULL,
        actor_type   TEXT NOT NULL,
        actor_id     TEXT NOT NULL,
        action       TEXT NOT NULL,
        target       TEXT NOT NULL,
        decision     TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at   TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key         TEXT PRIMARY KEY,
        value_json  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS feature_mirror (
        project_id   TEXT NOT NULL,
        feature_id   TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        updated_at   TEXT NOT NULL,
        PRIMARY KEY (project_id, feature_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_locks (
        project_id   TEXT PRIMARY KEY,
        run_id       TEXT,
        pid          INTEGER,
        lock_path    TEXT,
        acquired_at  TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_project_time ON events(project_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tasks_project_status ON tasks(project_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_audit_project_time ON audit_log(project_id, created_at)",
)


class LedgerError(RuntimeError):
    pass


class Ledger:
    """线程安全的 SQLite 单写者。"""

    def __init__(self, path: str | Path | None = None, *, autostart: bool = True):
        self.path = Path(path) if path is not None else db_path()
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._closed = False
        self._conn: sqlite3.Connection | None = None
        if autostart:
            self.start()

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._maybe_backup()
        self._thread = threading.Thread(target=self._loop, name="nexus-db-writer",
                                        daemon=True)
        self._thread.start()
        if not self._ready.wait(10):
            raise LedgerError("nexus.db 初始化超时")

    def _maybe_backup(self) -> None:
        if not self.path.is_file() or self.path.stat().st_size <= 0:
            return
        target = backup_path() if self.path == db_path() else self.path.with_suffix(
            self.path.suffix + ".pre-nxs.bak")
        if target.exists():
            return
        try:
            source = sqlite3.connect(str(self.path), timeout=5)
            dest = sqlite3.connect(str(target))
            try:
                with dest:
                    source.backup(dest)
            finally:
                source.close()
                dest.close()
        except sqlite3.Error:
            # 备份失败不能阻止启动；下一次写入前会再试。
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _loop(self) -> None:
        try:
            conn = self._connect()
            for statement in SCHEMA:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO settings(key, value_json) VALUES('nxs_schema', ?)"
                " ON CONFLICT(key) DO NOTHING",
                (json.dumps({"version": 1}),))
            conn.commit()
            self._conn = conn
            self._ready.set()
        except Exception as exc:  # noqa: BLE001
            self._ready.set()
            self._conn = None
            while True:
                try:
                    item = self._queue.get(timeout=0.2)
                except queue.Empty:
                    if self._closed:
                        return
                    continue
                if item is None:
                    return
                fn, future = item
                future.set_exception(LedgerError(f"数据库初始化失败: {exc}"))
            return

        while True:
            item = self._queue.get()
            if item is None:
                break
            fn, future = item
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    result = fn(conn)
                    conn.commit()
                    future.set_result(result)
                    last_error = None
                    break
                except sqlite3.OperationalError as exc:
                    conn.rollback()
                    last_error = exc
                    if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                        time.sleep(0.15 * (attempt + 1))
                        continue
                    break
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    last_error = exc
                    break
            if last_error is not None:
                future.set_exception(last_error)
        try:
            conn.close()
        except sqlite3.Error:
            pass

    def call(self, fn: Callable[[sqlite3.Connection], Any], timeout: float = 15.0) -> Any:
        if self._closed:
            raise LedgerError("账本已关闭")
        if self._thread is None:
            self.start()
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._queue.put((fn, future))
        return future.result(timeout=timeout)

    def flush(self) -> None:
        self.call(lambda conn: None)

    def mark_project_interrupted(self, project_id: str) -> None:
        terminal = ("done", "failed", "cancelled", "interrupted")
        placeholders = ", ".join("?" for _ in terminal)
        self.call(lambda conn: conn.execute(
            f"UPDATE tasks SET status = 'interrupted', updated_at = ?"
            f" WHERE project_id = ? AND status NOT IN ({placeholders})",
            (now_iso(), project_id, *terminal)))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join(timeout=5)
            self._thread = None

    # ---------------- 写入 ----------------
    def upsert_project(self, name: str, root_path: str,
                       git_root: str | None = None) -> str:
        def op(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT id, name, git_root FROM projects WHERE root_path = ?",
                (root_path,)).fetchone()
            if row is not None:
                if name and name != row["name"]:
                    conn.execute("UPDATE projects SET name = ? WHERE id = ?",
                                 (name, row["id"]))
                if git_root and git_root != row["git_root"]:
                    conn.execute("UPDATE projects SET git_root = ? WHERE id = ?",
                                 (git_root, row["id"]))
                return str(row["id"])
            project_id = next_id("proj")
            while conn.execute("SELECT 1 FROM projects WHERE id = ?",
                               (project_id,)).fetchone():
                project_id = next_id("proj")
            conn.execute(
                "INSERT INTO projects(id, name, root_path, git_root, created_at)"
                " VALUES(?, ?, ?, ?, ?)",
                (project_id, name or Path(root_path).name, root_path, git_root,
                 now_iso()))
            return project_id

        return self.call(op)

    def project_by_root(self, root_path: str) -> dict[str, Any] | None:
        row = self.call(lambda conn: conn.execute(
            "SELECT * FROM projects WHERE root_path = ?", (root_path,)).fetchone())
        return dict(row) if row is not None else None

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.call(lambda conn: conn.execute(
            "SELECT id, name, root_path, git_root, created_at FROM projects"
            " ORDER BY created_at DESC").fetchall())
        return [dict(row) for row in rows]

    def record_event(self, project_id: str, event_type: str, payload: dict,
                     *, task_id: str | None = None, agent_id: str | None = None,
                     universe: str = "A", file: str | None = None,
                     line: int | None = None,
                     before_text: str | None = None,
                     after_text: str | None = None) -> str:
        event_id = next_id("evt")
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.call(lambda conn: conn.execute(
            "INSERT INTO events(id, project_id, task_id, agent_id, universe, type,"
            " file, line, before_text, after_text, payload_json, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (event_id, project_id, task_id, agent_id, universe, event_type, file,
             line, before_text, after_text, data, now_iso())))
        return event_id

    def record_audit(self, project_id: str, actor_type: str, actor_id: str,
                     action: str, target: str, decision: str,
                     payload: dict | None = None) -> str:
        audit_id = next_id("aud")
        data = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        self.call(lambda conn: conn.execute(
            "INSERT INTO audit_log(id, project_id, actor_type, actor_id, action,"
            " target, decision, payload_json, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (audit_id, project_id, actor_type, actor_id, action, target, decision,
             data, now_iso())))
        return audit_id

    def upsert_task(self, task_id: str, project_id: str, title: str, goal: str,
                    *, status: str = "pending", owner_type: str = "human",
                    owner_id: str | None = None, universe: str = "A",
                    worktree_id: str | None = None, acceptance: str = "",
                    test_commands: str = "", budget_tokens: int = 0,
                    budget_usd: float = 0.0) -> bool:
        stamp = now_iso()

        def op(conn: sqlite3.Connection) -> bool:
            row = conn.execute("SELECT project_id FROM tasks WHERE id = ?",
                               (task_id,)).fetchone()
            if row is not None and row["project_id"] != project_id:
                return False
            conn.execute(
                "INSERT INTO tasks(id, project_id, title, goal, status, owner_type,"
                " owner_id, universe, worktree_id, acceptance, test_commands,"
                " budget_tokens, budget_usd, created_at, updated_at)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET title = excluded.title,"
                " goal = excluded.goal, status = excluded.status,"
                " owner_type = excluded.owner_type, owner_id = excluded.owner_id,"
                " universe = excluded.universe, worktree_id = excluded.worktree_id,"
                " acceptance = excluded.acceptance,"
                " test_commands = excluded.test_commands,"
                " budget_tokens = excluded.budget_tokens,"
                " budget_usd = excluded.budget_usd,"
                " updated_at = excluded.updated_at",
                (task_id, project_id, title, goal, status, owner_type, owner_id,
                 universe, worktree_id, acceptance, test_commands,
                 int(budget_tokens), float(budget_usd), stamp, stamp))
            return True

        return bool(self.call(op))

    def record_telemetry(self, project_id: str, model: str, source: str,
                         *, task_id: str | None = None, agent_id: str = "nxs",
                         universe: str = "A", input_tokens: int = 0,
                         output_tokens: int = 0, cache_read_tokens: int = 0,
                         cache_write_tokens: int = 0, cost_usd: float = 0.0) -> str:
        row_id = next_id("tel")
        self.call(lambda conn: conn.execute(
            "INSERT INTO telemetry_usage(id, project_id, task_id, agent_id, universe,"
            " model, input_tokens, output_tokens, cache_read_tokens,"
            " cache_write_tokens, cost_usd, source, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row_id, project_id, task_id, agent_id, universe, model,
             int(input_tokens), int(output_tokens), int(cache_read_tokens),
             int(cache_write_tokens), float(cost_usd), source, now_iso())))
        return row_id

    def set_setting(self, key: str, value: Any) -> None:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True)
        self.call(lambda conn: conn.execute(
            "INSERT INTO settings(key, value_json) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            (key, data)))

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.call(lambda conn: conn.execute(
            "SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone())
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except (TypeError, ValueError):
            return default

    def set_feature(self, project_id: str, feature_id: str, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.call(lambda conn: conn.execute(
            "INSERT INTO feature_mirror(project_id, feature_id, payload_json, updated_at)"
            " VALUES(?, ?, ?, ?)"
            " ON CONFLICT(project_id, feature_id) DO UPDATE SET"
            " payload_json = excluded.payload_json, updated_at = excluded.updated_at",
            (project_id, feature_id, data, now_iso())))

    def feature(self, project_id: str, feature_id: str) -> dict | None:
        row = self.call(lambda conn: conn.execute(
            "SELECT payload_json FROM feature_mirror WHERE project_id = ?"
            " AND feature_id = ?", (project_id, feature_id)).fetchone())
        if row is None:
            return None
        try:
            return json.loads(row["payload_json"])
        except (TypeError, ValueError):
            return None

    def list_features(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.call(lambda conn: conn.execute(
            "SELECT feature_id, payload_json, updated_at FROM feature_mirror"
            " WHERE project_id = ? ORDER BY feature_id", (project_id,)).fetchall())
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                payload = {}
            result.append({"feature_id": row["feature_id"], "payload": payload,
                           "updated_at": row["updated_at"]})
        return result

    def delete_feature(self, project_id: str, feature_id: str) -> None:
        self.call(lambda conn: conn.execute(
            "DELETE FROM feature_mirror WHERE project_id = ? AND feature_id = ?",
            (project_id, feature_id)))

    # ---------------- 工作区锁 ----------------
    def acquire_workspace_lock(self, project_id: str, run_id: str,
                               pid: int, lock_path: str) -> None:
        stamp = now_iso()
        self.call(lambda conn: conn.execute(
            "INSERT INTO workspace_locks(project_id, run_id, pid, lock_path,"
            " acquired_at, heartbeat_at) VALUES(?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(project_id) DO UPDATE SET run_id = excluded.run_id,"
            " pid = excluded.pid, lock_path = excluded.lock_path,"
            " acquired_at = excluded.acquired_at, heartbeat_at = excluded.heartbeat_at",
            (project_id, run_id, int(pid), lock_path, stamp, stamp)))

    def heartbeat_workspace_lock(self, project_id: str) -> None:
        self.call(lambda conn: conn.execute(
            "UPDATE workspace_locks SET heartbeat_at = ? WHERE project_id = ?",
            (now_iso(), project_id)))

    def release_workspace_lock(self, project_id: str) -> None:
        self.call(lambda conn: conn.execute(
            "DELETE FROM workspace_locks WHERE project_id = ?", (project_id,)))

    def workspace_locks(self) -> list[dict[str, Any]]:
        rows = self.call(lambda conn: conn.execute(
            "SELECT * FROM workspace_locks ORDER BY acquired_at").fetchall())
        return [dict(row) for row in rows]

    def close_stale_lock(self, project_id: str) -> None:
        self.release_workspace_lock(project_id)
