"""Rules for nxs run phases and legacy state normalization."""

from __future__ import annotations

from enum import Enum
from sys import float_info
from typing import Any


class RunPhase(str, Enum):
    PLANNED = "planned"
    RUNNING = "running"
    PLAN_REVIEW = "plan_review"
    ACCEPTANCE = "acceptance"
    REPAIR = "repair"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ABORTED = "aborted"
    INTERRUPTED = "interrupted"


class RunStateError(RuntimeError):
    """Run data is invalid or a requested phase transition is disallowed."""


class InvalidRunPhaseError(RunStateError):
    """The requested phase or transition is invalid."""


STAGE_STATUSES = frozenset({"running", "ok", "skipped", "failed", "blocked", "aborted", "repair"})


def validate_saved_state(state: Any) -> dict[str, Any]:
    """Check persisted fields used by resume, verification and the run summary."""
    if not isinstance(state, dict):
        raise RunStateError("state 必须是对象")

    if "phase" in state:
        try:
            RunPhase(state["phase"])
        except (ValueError, TypeError) as exc:
            raise InvalidRunPhaseError("phase 不是有效的运行阶段") from exc
    if "repair_round" in state:
        rounds = state["repair_round"]
        if type(rounds) is not int or rounds < 0:
            raise RunStateError("repair_round 必须是非负整数")

    for field in ("requirement", "result_status"):
        if field in state and not isinstance(state[field], str):
            raise RunStateError(f"{field} 必须是字符串")
    if state.get("last_error") is not None and not isinstance(state["last_error"], str):
        raise RunStateError("last_error 必须是字符串或 null")
    if "total_seconds" in state:
        seconds = state["total_seconds"]
        if type(seconds) not in (int, float) or not 0 <= seconds <= float_info.max:
            raise RunStateError("total_seconds 必须是有限的非负数")

    stages = state.get("stages", {})
    if not isinstance(stages, dict):
        raise RunStateError("stages 必须是对象")
    for stage in stages.values():
        if not isinstance(stage, dict):
            raise RunStateError("stages 中的阶段记录必须是对象")
        if "status" in stage:
            status = stage["status"]
            if not isinstance(status, str) or status not in STAGE_STATUSES:
                raise RunStateError("stages 中的 status 不是有效的阶段状态")

    for field in ("acceptance", "changes", "checkpoint"):
        if state.get(field) is not None and not isinstance(state[field], dict):
            raise RunStateError(f"{field} 必须是对象或 null")

    checkpoint = state.get("checkpoint") or {}
    for field in ("manifest", "baseline"):
        if field in checkpoint:
            value = checkpoint[field]
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise RunStateError(f"checkpoint.{field} 必须是有效的非空字符串")
    observed = checkpoint.get("observed")
    if observed is not None and not isinstance(observed, dict):
        raise RunStateError("checkpoint.observed 必须是对象或 null")
    if observed:
        fingerprint = observed.get("fingerprint")
        if (observed.get("kind") not in ("git", "files")
                or not isinstance(fingerprint, str) or not fingerprint.strip()):
            raise RunStateError("checkpoint.observed 缺少有效的类型或指纹")

    windows = state.get("attribution_windows")
    if windows is not None:
        if not isinstance(windows, list):
            raise RunStateError("attribution_windows 必须是列表")
        for window in windows:
            if not isinstance(window, dict):
                raise RunStateError("attribution_windows 中的记录必须是对象")
            files = window.get("files", [])
            if not isinstance(files, list) or any(not isinstance(file, str) for file in files):
                raise RunStateError("attribution_windows 中的 files 必须是字符串列表")
    return state


def derive_phase(stages: Any) -> RunPhase:
    """Derive a phase for state.json files written before Phase 2."""
    if not isinstance(stages, dict):
        return RunPhase.PLANNED
    statuses = [item.get("status") for item in stages.values() if isinstance(item, dict)]
    if "aborted" in statuses:
        return RunPhase.ABORTED
    if any(status in ("failed", "blocked") for status in statuses):
        return RunPhase.FAILED
    if statuses and all(status in ("ok", "skipped") for status in statuses) \
            and "worker" in stages:
        return RunPhase.SUCCEEDED
    if statuses:
        return RunPhase.RUNNING
    return RunPhase.PLANNED


ALLOWED_TRANSITIONS: dict[RunPhase, set[RunPhase]] = {
    RunPhase.PLANNED: {RunPhase.RUNNING, RunPhase.ABORTED, RunPhase.INTERRUPTED},
    RunPhase.RUNNING: {RunPhase.PLAN_REVIEW, RunPhase.ACCEPTANCE, RunPhase.REPAIR,
                       RunPhase.SUCCEEDED, RunPhase.FAILED, RunPhase.ABORTED,
                       RunPhase.INTERRUPTED},
    RunPhase.PLAN_REVIEW: {RunPhase.RUNNING, RunPhase.ABORTED, RunPhase.INTERRUPTED},
    RunPhase.ACCEPTANCE: {RunPhase.RUNNING, RunPhase.REPAIR, RunPhase.SUCCEEDED,
                          RunPhase.FAILED, RunPhase.ABORTED, RunPhase.INTERRUPTED},
    RunPhase.REPAIR: {RunPhase.RUNNING, RunPhase.ACCEPTANCE, RunPhase.FAILED,
                      RunPhase.ABORTED, RunPhase.INTERRUPTED},
    RunPhase.INTERRUPTED: {RunPhase.RUNNING, RunPhase.PLANNED, RunPhase.ABORTED},
    RunPhase.SUCCEEDED: {RunPhase.FAILED},
    RunPhase.FAILED: set(),
    RunPhase.ABORTED: set(),
}


def _state_phase(state: dict[str, Any]) -> RunPhase:
    if not isinstance(state, dict):
        raise RunStateError("state 必须是对象")
    try:
        return RunPhase(state.get("phase"))
    except (TypeError, ValueError):
        return derive_phase(state.get("stages"))


def normalize_state(state: dict[str, Any]) -> dict[str, Any]:
    state["phase"] = _state_phase(state).value
    repair_round = state.get("repair_round", 0)
    if isinstance(repair_round, bool) or not isinstance(repair_round, int) or repair_round < 0:
        repair_round = 0
    state["repair_round"] = repair_round
    last_error = state.get("last_error", "")
    state["last_error"] = "" if last_error is None else str(last_error)
    if not isinstance(state.get("stages"), dict):
        state["stages"] = {}
    return state


def apply_transition(
    state: dict[str, Any],
    phase: RunPhase | str,
    last_error: str | None = None,
    reset: bool = False,
) -> RunPhase:
    """Normalize and apply a run-phase transition in memory."""
    try:
        target = RunPhase(phase)
    except (TypeError, ValueError) as exc:
        raise InvalidRunPhaseError("目标运行阶段无效") from exc
    if not isinstance(reset, bool):
        raise RunStateError("reset 必须是布尔值")
    if last_error is not None and not isinstance(last_error, str):
        raise RunStateError("last_error 必须是字符串或 null")
    current = _state_phase(validate_saved_state(state))
    allowed_reset = reset and target == RunPhase.PLANNED
    if not allowed_reset and current != target and target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidRunPhaseError(f"非法状态转移: {current.value} -> {target.value}")
    normalize_state(state)
    state["phase"] = target.value
    if last_error is not None:
        state["last_error"] = last_error
    return target
