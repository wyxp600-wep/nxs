# -*- coding: utf-8 -*-
"""一次性迁移：旧 nexus.db 项目 + 旧 T_*.md 任务卡 → 统一 tasks 索引。

用法：
  python -m nexus_core.migrate --dry-run
  python -m nexus_core.migrate
  python -m nexus_core.migrate --scan-root D:\projects --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from nexus_core import dag_engine
from nexus_core.db_ledger import Ledger
from nexus_core.paths import canonical_root, db_path as default_db_path
from nexus_core.paths import from_canonical


def _fields(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\s*-\s*([^:]+):\s*(.*)$", line)
        if match:
            data[match.group(1).strip().lower()] = match.group(2).strip()
    return data


def _budget(text: str) -> tuple[int, float]:
    tokens = 0
    usd = 0.0
    match = re.search(r"([\d,]+)\s*tokens?", text or "", re.I)
    if match:
        tokens = int(match.group(1).replace(",", ""))
    match = re.search(r"\$\s*([\d.]+)", text or "")
    if match:
        usd = float(match.group(1))
    return tokens, usd


def parse_legacy(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    fields = _fields(text)
    title = path.stem
    for line in text.splitlines():
        if line.lower().startswith("# task:"):
            title = line.split(":", 1)[1].strip() or title
            break
    owner = fields.get("owner", "human:local")
    owner_type, _, owner_id = owner.partition(":")
    tokens, usd = _budget(fields.get("budget", ""))
    return {
        "id": fields.get("id") or path.stem,
        "title": title,
        "goal": fields.get("goal", ""),
        "acceptance": fields.get("acceptance", ""),
        "test_commands": fields.get("test commands", ""),
        "status": fields.get("status", "pending"),
        "owner_type": owner_type or "human",
        "owner_id": owner_id or None,
        "universe": fields.get("universe", "A"),
        "budget_tokens": tokens,
        "budget_usd": usd,
    }


def scan_cards(project_root: Path) -> list[dict[str, Any]]:
    cards: dict[str, dict[str, Any]] = {}
    export = project_root / ".nexus" / "tasks-export"
    if export.is_dir():
        for path in sorted(export.glob("T_*.md")):
            card = parse_legacy(path)
            cards[card["id"]] = card
    task_dir = project_root / ".nexus" / "tasks"
    if task_dir.is_dir():
        for path in sorted(task_dir.glob("TASK-*.md")):
            card = dag_engine.parse_card(path)
            if not card.id:
                continue
            cards[card.id] = {
                "id": card.id,
                "title": card.title,
                "goal": card.goal,
                "acceptance": card.acceptance,
                "test_commands": card.test_commands,
                "status": card.status,
                "owner_type": "nxs",
                "owner_id": None,
                "universe": card.universe,
                "budget_tokens": card.budget_tokens,
                "budget_usd": card.budget_usd,
            }
    return list(cards.values())


def _read_projects(db_path: Path) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, name, root_path FROM projects ORDER BY created_at").fetchall()
        conn.close()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []


def _existing_ids(ledger: Ledger) -> dict[str, str]:
    rows = ledger.call(lambda conn: conn.execute(
        "SELECT id, project_id FROM tasks").fetchall())
    return {row["id"]: row["project_id"] for row in rows}


def migrate(db_path: Path | None = None, scan_root: Path | None = None,
            dry_run: bool = False) -> dict[str, Any]:
    target = Path(db_path) if db_path is not None else default_db_path()
    projects = _read_projects(target)
    if scan_root is not None:
        projects.append({"id": "", "name": scan_root.name,
                         "root_path": canonical_root(scan_root)})
    report: dict[str, Any] = {
        "db": str(target),
        "dry_run": dry_run,
        "projects": len(projects),
        "tasks": 0,
        "skipped": 0,
        "details": [],
    }
    seen_roots: set[str] = set()
    if dry_run:
        for project in projects:
            root = from_canonical(str(project.get("root_path") or ""))
            key = str(root).lower()
            if key in seen_roots:
                continue
            seen_roots.add(key)
            cards = scan_cards(root) if root.is_dir() else []
            report["details"].append({"project": project.get("name"),
                                      "root": str(root), "tasks": len(cards)})
            report["tasks"] += len(cards)
        return report

    ledger = Ledger(target)
    try:
        used = _existing_ids(ledger)
        for project in projects:
            root = from_canonical(str(project.get("root_path") or ""))
            key = str(root).lower()
            if key in seen_roots:
                continue
            seen_roots.add(key)
            if not root.is_dir():
                continue
            project_id = project.get("id") or ledger.upsert_project(
                project.get("name") or root.name, canonical_root(root))
            cards = scan_cards(root)
            for card in cards:
                task_id = str(card["id"])
                if task_id in used and used[task_id] == project_id:
                    report["skipped"] += 1
                    continue
                if task_id in used and used[task_id] != project_id:
                    task_id = f"{project_id}:{task_id}"
                ok = ledger.upsert_task(
                    task_id, project_id, card["title"], card["goal"],
                    status=card["status"], owner_type=card["owner_type"],
                    owner_id=card["owner_id"], universe=card["universe"],
                    acceptance=card["acceptance"],
                    test_commands=card["test_commands"],
                    budget_tokens=card["budget_tokens"],
                    budget_usd=card["budget_usd"])
                if ok:
                    used[task_id] = project_id
                    report["tasks"] += 1
                else:
                    report["skipped"] += 1
            report["details"].append({"project": project.get("name"),
                                      "root": str(root), "tasks": len(cards)})
    finally:
        ledger.close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="迁移旧 nexus 任务索引")
    parser.add_argument("--db", help="nexus.db 路径，默认 %%LOCALAPPDATA%%")
    parser.add_argument("--scan-root", help="额外登记一个项目根")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    report = migrate(Path(args.db) if args.db else None,
                     Path(args.scan_root) if args.scan_root else None,
                     dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
