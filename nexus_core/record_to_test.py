# -*- coding: utf-8 -*-
"""Compile recorded frontend interactions into executable offline Playwright web_validation plans."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

from nexus_core import web_validation

_INPUT_OPS = frozenset(("click", "fill", "press", "drag", "select", "wheel", "check", "uncheck"))
_ASSERT_OPS = frozenset(("value", "text", "count", "visible", "disabled"))
_VERIFY_OPS = frozenset(("value", "text", "count"))


def _atomic_write_json(dest: Path, payload: dict[str, Any]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, prefix=".rec-plan-") as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)


def _normalize_target(event: dict[str, Any]) -> str:
    for key in ("cssPath", "target", "selector"):
        val = str(event.get(key) or "").strip()
        if val:
            return val[:320]
    return ""


def _event_to_action(event: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(event, dict):
        return None
    target = _normalize_target(event)
    if not target:
        return None

    raw_op = str(event.get("op") or "").strip().lower()
    raw_action = str(event.get("action") or "").strip()
    tag = str(event.get("tag") or "").strip().lower()
    input_type = str(event.get("inputType") or "").strip().lower()

    if raw_op in _ASSERT_OPS:
        if raw_op in ("value", "text"):
            return {"op": raw_op, "target": target, "value": str(event.get("value") or "")}
        if raw_op == "count":
            val = event.get("value", 1)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError("count 断言需要非负整数")
            return {"op": "count", "target": target, "value": val}
        return {"op": raw_op, "target": target}

    if raw_op == "select" or (raw_action == "输入" and tag == "select"):
        val = str(event.get("value") if event.get("value") is not None else (event.get("summary") or ""))
        return {"op": "select", "target": target, "value": val}

    if raw_op in ("check", "uncheck") or (raw_action == "输入" and input_type in ("checkbox", "radio")):
        op = raw_op if raw_op in ("check", "uncheck") else ("check" if event.get("checked") else "uncheck")
        return {"op": op, "target": target}

    if raw_op == "fill" or raw_action == "输入":
        val = str(event.get("value") if event.get("value") is not None else (event.get("summary") or ""))
        return {"op": "fill", "target": target, "value": val[:2000]}

    if raw_op == "press":
        key = str(event.get("value") or event.get("key") or "Enter")
        return {"op": "press", "target": target, "value": key}

    if raw_op == "wheel":
        delta = int(event.get("value") or 240)
        if delta == 0:
            delta = 240
        delta = max(-10000, min(10000, delta))
        return {"op": "wheel", "target": target, "value": delta}

    if raw_op == "click" or raw_action == "点击":
        return {"op": "click", "target": target}

    return None


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Validate a plan dictionary using web_validation._plan to guarantee 100% schema compliance."""
    with tempfile.TemporaryDirectory(prefix="nxs-rec-val-") as tmp:
        plan_file = Path(tmp) / "plan.json"
        plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        return web_validation._plan(plan_file)


def compile_recording_to_plan(
    events: list[dict[str, Any]],
    *,
    task: str = "",
    viewport: dict[str, int] | None = None,
    repeats: int = 1,
    assertion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile raw frontend nxs-rec-event items into a validated web_validation plan."""
    if not isinstance(events, list) or not events:
        raise ValueError("录制事件列表为空，请先在成品内进行点击或输入操作")

    actions: list[dict[str, Any]] = []
    last_event_with_action: dict[str, Any] | None = None

    for raw in events:
        action = _event_to_action(raw)
        if action is None:
            continue
        # Coalesce consecutive fills on the same target to keep the plan concise
        if (
            actions
            and action["op"] == "fill"
            and actions[-1]["op"] == "fill"
            and actions[-1]["target"] == action["target"]
        ):
            actions[-1] = action
            last_event_with_action = raw
            continue
        # Drop redundant focus-click immediately before fill/select on the exact same element
        if (
            actions
            and action["op"] in ("fill", "select")
            and actions[-1]["op"] == "click"
            and actions[-1]["target"] == action["target"]
        ):
            actions[-1] = action
            last_event_with_action = raw
            continue
        actions.append(action)
        last_event_with_action = raw

    if not actions:
        raise ValueError("未识别出有效的交互动作，请确认录制了点击或输入操作")
    if not any(a["op"] in _INPUT_OPS for a in actions):
        raise ValueError("录制内容缺少真实输入或点击操作，无法生成验收计划")

    if assertion is not None:
        explicit = _event_to_action(assertion)
        if explicit is None or explicit["op"] not in _VERIFY_OPS:
            raise ValueError("自定义验收断言必须为 text、value 或 count")
        actions.append(explicit)

    last_input_idx = max(i for i, a in enumerate(actions) if a["op"] not in _ASSERT_OPS)
    has_trailing_verify = any(a["op"] in _VERIFY_OPS for a in actions[last_input_idx + 1:])

    if not has_trailing_verify:
        last_input = actions[last_input_idx]
        assert_target = str((last_event_with_action or {}).get("assertTarget") or "").strip()
        assert_text = (last_event_with_action or {}).get("assertText")
        if assert_target and isinstance(assert_text, str) and assert_text.strip():
            actions.append({"op": "text", "target": assert_target[:320], "value": assert_text.strip()[:400]})
        elif last_input["op"] in ("fill", "select"):
            actions.append({"op": "value", "target": last_input["target"], "value": last_input["value"]})
        else:
            actions.append({"op": "count", "target": last_input["target"], "value": 1})

    if len(actions) > 60:
        raise ValueError(f"录制动作过多（{len(actions)} 步，上限 60 步），请精简操作后重试")

    vp = viewport if isinstance(viewport, dict) else {"width": 1280, "height": 800}
    clean_task = " ".join(str(task or "").split())[:160] or f"录制回放验收（{len(actions)} 步交互）"
    plan: dict[str, Any] = {
        "schema": 1,
        "task": clean_task,
        "repeats": int(repeats),
        "viewport": {"width": int(vp.get("width", 1280)), "height": int(vp.get("height", 800))},
        "actions": actions,
    }
    return validate_plan(plan)


def save_recorded_plan(
    project_root: Path | str,
    build_id: str,
    plan: dict[str, Any],
    *,
    now: float | None = None,
) -> Path:
    """Persist a validated recorded plan under <project>/.nexus/product/recordings/."""
    validated = validate_plan(plan)
    root = Path(project_root).resolve()
    rec_dir = root / ".nexus" / "product" / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    safe_build = "".join(ch for ch in str(build_id or "build")[:12] if ch.isalnum() or ch in ("-", "_")) or "build"
    dest = rec_dir / f"plan-{safe_build}-{stamp}.json"
    _atomic_write_json(dest, validated)
    return dest


def run_recorded_plan(
    project_root: Path | str,
    build_id: str,
    plan: dict[str, Any],
    *,
    destination: Path | None = None,
) -> dict[str, Any]:
    """Save and execute a compiled plan offline via web_validation.run, returning a concise verdict."""
    root = Path(project_root).resolve()
    plan_path = save_recorded_plan(root, build_id, plan)
    dest_dir = Path(destination).resolve() if destination is not None else Path(tempfile.mkdtemp(prefix="nxs-rec-run-"))
    dest_dir.mkdir(parents=True, exist_ok=True)

    evidence_dir = web_validation.run(root, build_id, plan_path, dest_dir)
    measurements_file = evidence_dir / "measurements.json"
    measurements = json.loads(measurements_file.read_text(encoding="utf-8")) if measurements_file.is_file() else {}
    failure = str(measurements.get("failure") or "")
    runs = measurements.get("runs") if isinstance(measurements.get("runs"), list) else []
    passed = (not failure) and len(runs) > 0

    try:
        rel_plan = plan_path.resolve().relative_to(root).as_posix()
    except ValueError:
        rel_plan = str(plan_path)

    return {
        "ok": True,
        "passed": passed,
        "failure": failure,
        "planPath": rel_plan,
        "evidenceDir": str(evidence_dir),
        "actionsCount": len(plan.get("actions") or []),
        "runs": len(runs),
        "task": str(plan.get("task") or ""),
    }
