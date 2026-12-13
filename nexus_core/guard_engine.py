# -*- coding: utf-8 -*-
"""规则级安全闸门：常规放行，高危才要求签署。

只做判定，不弹窗；GUI/TUI 根据 requires_signature 决定是否放行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from nexus_core import config_schema

DEFAULT_DENY_PATTERNS = (
    "rm -rf /",
    "rm -rf ~",
    "git push --force",
    "git push -f",
    "git reset --hard",
    "git clean -fdx",
    "Remove-Item -Recurse -Force",
    "del /f /s /q",
    "format ",
    "shutdown",
    "diskpart",
)

DEFAULT_TEXT_PATTERNS = (
    "删除 .git",
    "删掉 .git",
    "强推",
    "覆盖历史",
    "修改 lockfile",
    "改锁文件",
)

LOCKFILES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock",
    "pipfile.lock", "cargo.lock", "go.sum", "composer.lock",
}


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    rule: str = ""
    reason: str = ""
    requires_signature: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "rule": self.rule,
            "reason": self.reason,
            "requires_signature": self.requires_signature,
        }


def _allow() -> GuardDecision:
    return GuardDecision(allowed=True)


def _gate(rule: str, reason: str) -> GuardDecision:
    return GuardDecision(allowed=False, rule=rule, reason=reason,
                         requires_signature=True)


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def evaluate_paths(project_root: str | Path, paths: Iterable[str | Path],
                   action: str = "write") -> GuardDecision:
    root = Path(project_root).resolve()
    rules = config_schema.guard_rules(root)
    protected = {str(item).lower() for item in rules.get("protectedPaths", [])}
    lockfiles = {str(item).lower() for item in rules.get("lockfiles", [])} or LOCKFILES
    for raw in paths:
        path = Path(raw)
        target = path if path.is_absolute() else root / path
        name = target.name.lower()
        if rules.get("outsideRoot", True) and not _inside(root, target):
            return _gate("outside-root", f"目标在项目外: {target}")
        parts = {part.lower() for part in target.parts}
        if parts & protected:
            return _gate("protected-path", f"目标是受保护路径: {target}")
        if name in lockfiles:
            return _gate("lockfile", f"目标是依赖锁文件: {target}")
        if action == "delete" and name in {"readme.md", ".env", "config.json"}:
            return _gate("delete-key-file", f"删除关键文件: {target}")
    return _allow()


def evaluate_command(command: str) -> GuardDecision:
    text = (command or "").strip()
    lowered = text.lower()
    for pattern in DEFAULT_DENY_PATTERNS:
        if pattern.lower() in lowered:
            return _gate("dangerous-command", f"命令命中高危规则: {pattern}")
    return _allow()


def evaluate_text(project_root: str | Path, text: str) -> GuardDecision:
    root = Path(project_root).resolve()
    rules = config_schema.guard_rules(root)
    lowered = (text or "").lower()
    for pattern in (*DEFAULT_DENY_PATTERNS, *DEFAULT_TEXT_PATTERNS):
        if pattern.lower() in lowered:
            return _gate("dangerous-text", f"需求命中高危规则: {pattern}")
    for pattern in rules.get("denyPatterns", []) or ():
        if str(pattern).lower() in lowered:
            return _gate("config-pattern", f"需求命中配置规则: {pattern}")
    return _allow()


def evaluate_plan(project_root: str | Path, plan: str) -> GuardDecision:
    """审 worker 的 02-plan：锁文件、项目外绝对路径、代码块里的高危命令。"""
    root = Path(project_root).resolve()
    text = plan or ""
    for lock in LOCKFILES:
        if re.search(rf"(?<![\w.-]){re.escape(lock)}(?![\w.-])", text, re.I):
            return _gate("lockfile", f"计划涉及依赖锁文件: {lock}")
    for match in re.finditer(
            r"(?<![\w])([A-Za-z]:[\\/][^\s`'\"|,，。；;]+)", text):
        decision = evaluate_paths(root, [match.group(1)])
        if decision.requires_signature:
            return decision
    for block in re.findall(
            r"```(?:powershell|bash|sh|cmd)?\s*(.+?)```", text, re.S):
        decision = evaluate_command(block)
        if decision.requires_signature:
            return decision
    return _allow()


def needs_signature(project_root: str | Path, *, command: str = "",
                    text: str = "", paths: Iterable[str | Path] = ()) -> GuardDecision:
    decision = evaluate_command(command)
    if decision.requires_signature:
        return decision
    decision = evaluate_text(project_root, text)
    if decision.requires_signature:
        return decision
    return evaluate_paths(project_root, paths)
