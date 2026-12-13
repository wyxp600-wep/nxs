# -*- coding: utf-8 -*-
"""Task DAG：卡片读写、拓扑排序、连续执行与熔断。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from uuid import uuid4

from nexus_core import breaker


class DagError(RuntimeError):
    pass


@dataclass
class TaskCard:
    id: str
    title: str
    goal: str
    acceptance: str = ""
    test_commands: str = ""
    depends_on: tuple[str, ...] = ()
    status: str = "pending"
    run_id: str = ""
    owner: str = "nxs"
    universe: str = "A"
    budget_tokens: int = 0
    budget_usd: float = 0.0
    workflow_id: str = ""
    mode: str = ""
    kind: str = "work"
    detail: str = ""
    artifact: str = ""
    role_id: str = ""
    engine: str = ""
    custom_prompt: str = ""
    canvas_node_id: str = ""
    attach_preview: bool = False
    isolation: str = ""
    write_scope: tuple[str, ...] = ()

    def artifact_path(self, project_root: Path) -> Path | None:
        if not self.artifact or not self.workflow_id:
            return None
        runs = (project_root / ".nexus" / "runs").resolve()
        workflow = (runs / self.workflow_id).resolve()
        path = (runs.parent / self.artifact).resolve()
        if workflow.parent == runs and path.is_relative_to(workflow):
            return path
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "goal": self.goal,
            "acceptance": self.acceptance,
            "test_commands": self.test_commands,
            "depends_on": list(self.depends_on),
            "status": self.status,
            "run_id": self.run_id,
            "owner": self.owner,
            "universe": self.universe,
            "budget_tokens": self.budget_tokens,
            "budget_usd": self.budget_usd,
            "workflow_id": self.workflow_id,
            "mode": self.mode,
            "kind": self.kind,
            "detail": self.detail,
            "artifact": self.artifact,
            "role_id": self.role_id,
            "engine": self.engine,
            "custom_prompt": self.custom_prompt,
            "canvas_node_id": self.canvas_node_id,
            "attach_preview": self.attach_preview,
            "isolation": self.isolation,
            "write_scope": list(self.write_scope),
        }


@dataclass
class TaskResult:
    card_id: str
    ok: bool
    detail: str = ""
    status: str = "done"


def json_payload(text: str, accepts: Callable[[Any], bool]) -> Any:
    fences = re.findall(r"```(?:json)?\s*(.+?)```", text or "", re.S)
    candidates = [body.strip() for body in fences] or [(text or "").strip()]
    last_error: Exception | None = None
    for body in candidates:
        try:
            value = json.loads(body)
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if accepts(value):
            return value
    raise DagError(f"DAG JSON 无效：{last_error or '结构不符合要求'}")


def parse_json(text: str) -> list[TaskCard]:
    data = json_payload(text, lambda value: isinstance(value, list) or
                        isinstance(value, dict) and isinstance(value.get("tasks"), list))
    return parse_tasks(data)


_ALLOWED_EXPLICIT_KINDS = frozenset((
    "work", "assistant", "assistant-readonly",
    "analysis", "design", "implementation", "research", "review", "summary",
    "architect", "visual_design", "commander", "visual_review", "qa_critic",
))


def parse_tasks(data: dict | list) -> list[TaskCard]:
    rows = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows:
        raise DagError("DAG 必须包含非空 tasks 列表")
    top_workflow = str(data.get("workflow_id") or "").strip() if isinstance(data, dict) else ""
    top_mode = str(data.get("mode") or "").strip() if isinstance(data, dict) else ""
    cards: list[TaskCard] = []
    seen: set[str] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            raise DagError("tasks 中每项必须是对象")
        task_id = str(raw.get("id") or "").strip()
        if not task_id or task_id in seen:
            raise DagError(f"任务 id 为空或重复: {task_id!r}")
        seen.add(task_id)
        depends = raw.get("depends_on") or raw.get("dependsOn") or []
        if isinstance(depends, str):
            depends = [part.strip() for part in depends.split(",") if part.strip()]
        if not isinstance(depends, list):
            raise DagError(f"{task_id} 的 depends_on 必须是列表")
        raw_kind = str(raw.get("kind") or "").strip()
        if "assignee" in raw and raw.get("assignee") is not None:
            assignee = raw.get("assignee")
            if assignee not in ("worker", "assistant", "assistant-readonly"):
                raise DagError(f"{task_id} 的分派角色无效")
            resolved_kind = "work" if assignee == "worker" else assignee
        elif raw_kind:
            if raw_kind not in _ALLOWED_EXPLICIT_KINDS:
                raise DagError(f"{task_id} 的分派角色无效")
            resolved_kind = raw_kind
        else:
            resolved_kind = "work"
        try:
            budget_tokens = int(raw.get("budget_tokens") or 0)
            budget_usd = float(raw.get("budget_usd") or 0.0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise DagError(f"{task_id} 的预算字段无效") from exc
        raw_isolation = str(raw.get("isolation") or "").strip().lower()
        if raw_isolation not in ("", "worktree", "race"):
            raise DagError(f"{task_id} 的隔离模式无效：{raw_isolation}")
        raw_scope = raw.get("write_scope") or raw.get("writeScope") or []
        if isinstance(raw_scope, str):
            raw_scope = [part.strip() for part in raw_scope.split(",") if part.strip()]
        if not isinstance(raw_scope, list):
            raise DagError(f"{task_id} 的 write_scope 必须是列表")
        cards.append(TaskCard(
            id=task_id,
            title=str(raw.get("title") or task_id).strip(),
            goal=str(raw.get("goal") or raw.get("title") or task_id).strip(),
            acceptance=str(raw.get("acceptance") or "").strip(),
            test_commands=str(raw.get("test_commands") or raw.get("testCommands") or "").strip(),
            depends_on=tuple(str(item).strip() for item in depends if str(item).strip()),
            owner=str(raw.get("owner") or "nxs"),
            universe=str(raw.get("universe") or "A"),
            budget_tokens=budget_tokens,
            budget_usd=budget_usd,
            workflow_id=str(raw.get("workflow_id") or top_workflow).strip(),
            mode=str(raw.get("mode") or top_mode).strip(),
            kind=resolved_kind,
            role_id=str(raw.get("role_id") or "").strip(),
            engine=str(raw.get("engine") or "").strip().lower(),
            custom_prompt=str(raw.get("custom_prompt") or "").strip()[:1600],
            canvas_node_id=str(raw.get("canvas_node_id") or "").strip(),
            attach_preview=bool(raw.get("attach_preview", False)),
            isolation=raw_isolation,
            write_scope=tuple(str(item).strip() for item in raw_scope if str(item).strip()),
        ))
    topological_order(cards)
    return cards


def _card_path(root: Path, task_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", task_id).strip(".-") or "task"
    return root / ".nexus" / "tasks" / f"TASK-{safe}.md"


def write_cards(project_root: str | Path, cards: Iterable[TaskCard]) -> list[Path]:
    root = Path(project_root)
    directory = root / ".nexus" / "tasks"
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for card in cards:
        path = _card_path(root, card.id)
        record = card.as_dict()
        visible = {key: " ".join(str(value).splitlines()) for key, value in record.items()}
        lines = [
            f"# Task: {visible['title']}",
            "",
            f"- id: {visible['id']}",
            f"- title: {visible['title']}",
            f"- owner: {visible['owner']}",
            f"- universe: {visible['universe']}",
            f"- goal: {visible['goal']}",
            f"- acceptance: {visible['acceptance']}",
            f"- test commands: {visible['test_commands']}",
            f"- depends_on: {','.join(' '.join(dep.splitlines()) for dep in card.depends_on)}",
            f"- status: {card.status}",
            f"- run_id: {card.run_id}",
            f"- budget tokens: {card.budget_tokens}",
            f"- budget usd: {card.budget_usd}",
            "",
        ]
        if card.workflow_id:
            lines.extend([f"- nxs record: {json.dumps(record, ensure_ascii=True)}", ""])
        temp = directory / f".task-{uuid4().hex}.tmp"
        try:
            temp.write_text("\n".join(lines), encoding="utf-8")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        written.append(path)
    return written


def parse_card(path: str | Path) -> TaskCard:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    fields: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\s*-\s*([^:]+):\s*(.*)$", line)
        if match:
            fields[match.group(1).strip().lower()] = match.group(2).strip()
    depends = fields.get("depends_on", "")
    if record := fields.get("nxs record"):
        data = json.loads(record)
        data["depends_on"] = tuple(data.get("depends_on") or ())
        if "write_scope" in data and isinstance(data["write_scope"], list):
            data["write_scope"] = tuple(str(x) for x in data["write_scope"])
        valid_fields = TaskCard.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return TaskCard(**filtered)
    return TaskCard(
        id=fields.get("id", ""),
        title=fields.get("title", "") or Path(path).stem,
        goal=fields.get("goal", ""),
        acceptance=fields.get("acceptance", ""),
        test_commands=fields.get("test commands", ""),
        depends_on=tuple(part.strip() for part in depends.split(",") if part.strip()),
        status=fields.get("status", "pending"),
        run_id=fields.get("run_id", ""),
        owner=fields.get("owner", "nxs"),
        universe=fields.get("universe", "A"),
        budget_tokens=int(fields.get("budget tokens", "0") or 0),
        budget_usd=float(fields.get("budget usd", "0") or 0.0),
    )


def load_cards(project_root: str | Path) -> list[TaskCard]:
    directory = Path(project_root) / ".nexus" / "tasks"
    if not directory.is_dir():
        return []
    cards = [parse_card(path) for path in sorted(directory.glob("TASK-*.md"))]
    cards = [card for card in cards if card.id]
    topological_order(cards)
    return cards


def topological_order(cards: Iterable[TaskCard]) -> list[TaskCard]:
    items = {card.id: card for card in cards}
    if not items:
        return []
    for card in items.values():
        for dep in card.depends_on:
            if dep not in items:
                raise DagError(f"{card.id} 依赖不存在的任务: {dep}")
    indegree = {task_id: 0 for task_id in items}
    children: dict[str, list[str]] = {task_id: [] for task_id in items}
    for card in items.values():
        for dep in card.depends_on:
            indegree[card.id] += 1
            children[dep].append(card.id)
    ready = sorted(task_id for task_id, degree in indegree.items() if degree == 0)
    order: list[TaskCard] = []
    while ready:
        task_id = ready.pop(0)
        order.append(items[task_id])
        for child in children[task_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
                ready.sort()
    if len(order) != len(items):
        raise DagError("DAG 存在循环依赖")
    return order


def reset_for_retry(
    cards: Iterable[TaskCard],
    target_id: str,
    *,
    extra_hint: str = "",
    project_root: str | Path | None = None,
) -> list[str]:
    """Reset target_id and all transitive downstream cards to pending while preserving upstream done cards."""
    card_list = list(cards)
    by_id = {card.id: card for card in card_list}
    if target_id not in by_id:
        raise DagError(f"找不到任务卡：{target_id}")

    children: dict[str, list[str]] = {card.id: [] for card in card_list}
    for card in card_list:
        for dep in card.depends_on:
            if dep in children:
                children[dep].append(card.id)

    affected: set[str] = set()
    stack = [target_id]
    while stack:
        current = stack.pop()
        if current in affected:
            continue
        affected.add(current)
        stack.extend(children.get(current, ()))

    for card in card_list:
        if card.id in affected:
            card.status = "pending"
            card.detail = ""
            card.run_id = ""
            card.artifact = ""
            if project_root is not None:
                breaker.clear(project_root, card.id)

    hint = str(extra_hint or "").strip()
    if hint:
        target = by_id[target_id]
        target.goal = f"{target.goal.rstrip()}\n\n[单卡重跑补充要求]\n{hint}"

    return sorted(affected)


class DagRunner:
    def __init__(self, project_root: str | Path, *,
                 on_event: Callable[[str, TaskCard, str], None] | None = None):
        self.project_root = Path(project_root)
        self.on_event = on_event

    def _emit(self, kind: str, card: TaskCard, detail: str = "") -> None:
        if self.on_event is not None:
            self.on_event(kind, card, detail)

    def run(self, cards: Iterable[TaskCard],
            run_task: Callable[[TaskCard], Any], *,
            run_parallel: Callable[[list[TaskCard]], Iterable[tuple[TaskCard, Any]]] | None = None,
            resume_done: bool = False,
            ) -> list[TaskResult]:
        order = topological_order(cards)
        results: list[TaskResult] = []
        finished: dict[str, str] = {}
        halted = ""

        if resume_done:
            pending_order: list[TaskCard] = []
            for card in order:
                if card.status == "done":
                    finished[card.id] = "done"
                    results.append(TaskResult(card.id, True, card.detail or "复用已完成上游产物", "done"))
                else:
                    pending_order.append(card)
        else:
            pending_order = list(order)

        def start(card: TaskCard) -> bool:
            deps = [finished.get(dep, "pending") for dep in card.depends_on]
            detail = halted
            if not detail and any(status != "done" for status in deps):
                detail = "依赖未完成"
            if not detail and breaker.is_tripped(self.project_root, card.id):
                detail = "熔断挂起"
            if detail:
                card.status = "blocked"
                finished[card.id] = "blocked"
                results.append(TaskResult(card.id, False, detail, "blocked"))
                self._emit("blocked", card, detail)
                return False
            card.status = "running"
            self._emit("start", card)
            return True

        def finish(card: TaskCard, outcome: Any) -> None:
            nonlocal halted
            cancelled = False
            if isinstance(outcome, tuple):
                ok, detail = bool(outcome[0]), str(outcome[1] or "")
                cancelled = len(outcome) > 2 and outcome[2] == "cancelled"
            else:
                ok, detail = bool(outcome), ""
            if cancelled:
                halted = "流程已中断"
                card.status = "cancelled"
                finished[card.id] = card.status
                results.append(TaskResult(card.id, False, detail, card.status))
                self._emit(card.status, card, detail)
            elif ok:
                card.status = "done"
                finished[card.id] = "done"
                breaker.record_success(self.project_root, card.id)
                results.append(TaskResult(card.id, True, detail))
                self._emit("done", card, detail)
            else:
                state = breaker.record_failure(self.project_root, card.id, detail)
                card.status = "blocked" if state.status == "tripped" else "failed"
                finished[card.id] = card.status
                results.append(TaskResult(card.id, False, detail, card.status))
                self._emit(card.status, card, detail)
                if state.status == "tripped":
                    halted = "流程已熔断"

        if run_parallel is None:
            for card in pending_order:
                if start(card):
                    finish(card, run_task(card))
            return results

        from nexus_core.worktree_pool import scopes_overlap

        remaining = list(pending_order)
        max_wave = 3
        while remaining:
            ready = [c for c in remaining if all(dep in finished for dep in c.depends_on)]
            if not ready:
                break

            # 先处理研究并行波次（保持既有 parallel 语义）
            research_ready = [c for c in ready if c.kind == "research"]
            if research_ready:
                wave = research_ready[:max_wave]
                for c in wave:
                    remaining.remove(c)
                active = [c for c in wave if start(c)]
                for card, outcome in run_parallel(active) if active else ():
                    finish(card, outcome)
                continue

            # 多方案赛马并发波次（各自独立 worktree，不合入主工作区）
            race_ready = [c for c in ready if c.isolation == "race"]
            if len(race_ready) >= 2:
                wave = race_ready[:max_wave]
                for c in wave:
                    remaining.remove(c)
                active = [c for c in wave if start(c)]
                for card, outcome in run_parallel(active) if active else ():
                    finish(card, outcome)
                continue

            # 声明了互不重叠 write_scope 的 worktree 并发写波次
            wt_ready = [c for c in ready if c.isolation == "worktree" and c.write_scope]
            if len(wt_ready) >= 2:
                wave: list[TaskCard] = []
                for cand in wt_ready:
                    if len(wave) >= max_wave:
                        break
                    try:
                        conflict = any(scopes_overlap(cand.write_scope, chosen.write_scope) for chosen in wave)
                    except Exception:
                        conflict = True
                    if not conflict:
                        wave.append(cand)
                if len(wave) >= 2:
                    for c in wave:
                        remaining.remove(c)
                    active = [c for c in wave if start(c)]
                    for card, outcome in run_parallel(active) if active else ():
                        finish(card, outcome)
                    continue

            # 其余情况严格按拓扑序串行执行单张卡
            card = ready[0]
            remaining.remove(card)
            if start(card):
                finish(card, run_task(card))
        return results
