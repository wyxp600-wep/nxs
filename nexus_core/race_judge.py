# -*- coding: utf-8 -*-
"""Race branch patch archiving, automated comparative scorecard, and one-click 3-way merge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from nexus_core import worktree_pool
from nexus_core.bundles import is_bundle
from nexus_core.paths import now_iso

PATCH_FILENAME = "race.patch"
SCORECARD_FILENAME = "race-scorecard.json"
MAX_PATCH_BYTES = 32 * 1024 * 1024


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, prefix=".race-") as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)


def _atomic_write_json(dest: Path, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(dest, raw)


def save_race_patch(
    worktree_path: Path | str,
    base_commit: str,
    race_dir: Path | str,
) -> tuple[str, int, list[str]]:
    """Build and persist a lossless binary race.patch before the race worktree is removed."""
    patch_bytes, changed = worktree_pool.build_worktree_patch(worktree_path, base_commit)
    if not patch_bytes:
        return "", 0, changed
    if len(patch_bytes) > MAX_PATCH_BYTES:
        raise worktree_pool.WorktreeError(f"赛马补丁超过 32 MiB 上限（{len(patch_bytes)} 字节）")
    dest = Path(race_dir) / PATCH_FILENAME
    _atomic_write_bytes(dest, patch_bytes)
    return PATCH_FILENAME, len(patch_bytes), changed


def _score_candidate(
    root: Path,
    entry: dict[str, Any],
    race_dir: Path,
    *,
    run_recordings: bool = True,
    max_recorded_plans: int = 3,
) -> dict[str, Any]:
    """Compute a deterministic 0-100 quality scorecard for a single race branch."""
    from nexus_core import record_to_test
    from nexus_core.deliveries import audit_release_hygiene
    from nexus_core.product import Product

    card_id = str(entry.get("card_id") or race_dir.name)
    build_id = str(entry.get("candidate_build") or "")
    changed = [str(p) for p in (entry.get("changed_files") or []) if isinstance(p, str)]
    patch_file = str(entry.get("patch_file") or "")
    patch_path = race_dir / patch_file if patch_file else None
    has_patch = bool(patch_path and patch_path.is_file() and patch_path.stat().st_size > 0)

    metrics: dict[str, Any] = {
        "hasBuild": False,
        "isBundle": False,
        "fileCount": 0,
        "totalBytes": 0,
        "hygieneClean": False,
        "hygieneFindings": [],
        "changedFilesCount": len(changed),
        "hasPatch": has_patch,
        "patchBytes": patch_path.stat().st_size if has_patch and patch_path else 0,
        "gatesPassed": 0,
        "recordedRegression": {
            "total": 0,
            "passed": 0,
            "failed": 0,
            "passRate": None,
            "results": [],
        },
    }
    goal = ""
    score = 0
    notes: list[str] = []

    if build_id:
        try:
            prod = Product(root)
            build = prod.get(build_id)
            goal = build.goal
            metrics["hasBuild"] = True
            score += 35

            html_text = build.candidate.read()
            hygiene = audit_release_hygiene(html_text)
            metrics["hygieneClean"] = bool(hygiene.get("clean"))
            metrics["hygieneFindings"] = list(hygiene.get("findings") or [])
            if metrics["hygieneClean"]:
                score += 25
                notes.append("发布卫生审计零泄漏")
            else:
                notes.append(f"存在 {len(metrics['hygieneFindings'])} 项卫生告警")

            if is_bundle(build.candidate):
                manifest = build.candidate.load_manifest()
                metrics["isBundle"] = True
                metrics["fileCount"] = len(manifest.get("files") or {})
                metrics["totalBytes"] = int(manifest.get("total_bytes") or 0)
                score += 15
                notes.append(f"多文件工程产物（{metrics['fileCount']} 文件）")
            else:
                metrics["fileCount"] = 1
                metrics["totalBytes"] = len(html_text.encode("utf-8"))
                score += 10
                notes.append("单文件离线产物")

            if metrics["totalBytes"] >= 80:
                score += 10
            else:
                notes.append("产物内容过短")

            gates = prod.gate_status(build_id)
            passed = sum(1 for layer in gates.values() if layer.get("passed"))
            metrics["gatesPassed"] = passed
            if passed:
                score += min(10, passed * 5)
                notes.append(f"已通过 {passed} 项门禁验证")

            if run_recordings and record_to_test.list_recorded_plans(root, limit=max_recorded_plans):
                reg = record_to_test.run_recorded_regression(root, build_id, max_plans=max_recorded_plans)
                metrics["recordedRegression"] = {
                    "total": reg["total"],
                    "passed": reg["passed"],
                    "failed": reg["failed"],
                    "passRate": reg["passRate"],
                    "results": reg["results"],
                }
                if reg["total"] > 0:
                    if reg["passed"] == reg["total"]:
                        score += 20
                        notes.append(f"录制回归全通过（{reg['passed']}/{reg['total']}）")
                    elif reg["passed"] > 0:
                        score += int(round(12 * float(reg["passRate"] or 0.0)))
                        notes.append(f"录制回归部分通过（{reg['passed']}/{reg['total']}）")
                    else:
                        score -= 20
                        notes.append(f"录制回归未通过（0/{reg['total']}）")
        except Exception as exc:
            notes.append(f"产物读取异常：{exc}")
    else:
        notes.append("未产出可预览候选构建")

    if has_patch:
        score += 15
        notes.append(f"保留可合入补丁（{len(changed)} 文件）")
    else:
        notes.append("无工作区代码补丁")

    score = max(0, min(100, score))
    return {
        "cardId": card_id,
        "buildId": build_id,
        "shortId": build_id[:8] if build_id else card_id[:8],
        "goal": goal,
        "score": score,
        "hasPatch": has_patch,
        "changedFiles": changed,
        "mergedAt": str(entry.get("merged_at") or ""),
        "metrics": metrics,
        "notes": notes,
    }


def evaluate_race_round(
    repo_root: Path | str,
    workflow_dir: Path | str,
    *,
    run_recordings: bool = True,
    max_recorded_plans: int = 3,
) -> dict[str, Any]:
    """Evaluate all race branches under workflow_dir/dag/*/race-result.json and persist race-scorecard.json."""
    root = Path(repo_root).resolve()
    wf_dir = Path(workflow_dir).resolve()
    dag_dir = wf_dir / "dag"
    entries: list[dict[str, Any]] = []

    if dag_dir.is_dir():
        for result_file in sorted(dag_dir.glob("*/race-result.json")):
            try:
                raw = json.loads(result_file.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                entries.append(_score_candidate(
                    root,
                    raw,
                    result_file.parent,
                    run_recordings=run_recordings,
                    max_recorded_plans=max_recorded_plans,
                ))
            except (OSError, ValueError):
                continue

    entries.sort(
        key=lambda item: (
            -int(item["score"]),
            -int((item["metrics"].get("recordedRegression") or {}).get("passed") or 0),
            -int(bool(item["hasPatch"])),
            -int(item["metrics"]["hygieneClean"]),
            item["cardId"],
        )
    )
    for idx, item in enumerate(entries, start=1):
        item["rank"] = idx

    winner = entries[0] if entries else None
    scorecard: dict[str, Any] = {
        "schema": 1,
        "workflowId": wf_dir.name,
        "evaluatedAt": now_iso(),
        "winnerCardId": winner["cardId"] if winner else "",
        "winnerBuildId": winner["buildId"] if winner else "",
        "entries": entries,
    }
    if entries:
        _atomic_write_json(wf_dir / SCORECARD_FILENAME, scorecard)
    return scorecard


def find_race_entry_by_build(repo_root: Path | str, build_id: str) -> dict[str, Any] | None:
    """Locate the workflow_dir, race_dir, and metadata for a race candidate build_id."""
    root = Path(repo_root).resolve()
    bid = str(build_id or "").strip()
    if not bid:
        return None
    runs_dir = root / ".nexus" / "runs"
    if not runs_dir.is_dir():
        return None
    for result_file in sorted(runs_dir.glob("*/dag/*/race-result.json"), reverse=True):
        try:
            data = json.loads(result_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("candidate_build") == bid:
                return {
                    "workflow_dir": result_file.parents[2],
                    "race_dir": result_file.parent,
                    "result_file": result_file,
                    "data": data,
                }
        except (OSError, ValueError):
            continue
    return None


def load_or_evaluate_scorecard(
    repo_root: Path | str,
    build_id: str,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """Return the comparative scorecard for the race round containing build_id."""
    found = find_race_entry_by_build(repo_root, build_id)
    if found is None:
        return {"ok": False, "error": "该版本不属于任何赛马轮次"}
    wf_dir: Path = found["workflow_dir"]
    cached_file = wf_dir / SCORECARD_FILENAME
    if not refresh and cached_file.is_file():
        try:
            cached = json.loads(cached_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and isinstance(cached.get("entries"), list):
                return {"ok": True, **cached}
        except (OSError, ValueError):
            pass
    card = evaluate_race_round(repo_root, wf_dir)
    return {"ok": True, **card}


def merge_race_winner(
    repo_root: Path | str,
    build_id: str,
    *,
    checkpoint_label: str = "RACE-MERGE",
) -> dict[str, Any]:
    """Guard-checked, checkpointed 3-way merge of a winning race branch's race.patch into repo_root."""
    import guard_bridge
    from nexus_core.product import Product

    root = Path(repo_root).resolve()
    allowed, reason = guard_bridge.preflight(root)
    if not allowed:
        raise PermissionError(f"Guard 拒绝合入主工作区：{reason}")
    if not worktree_pool.is_git_repo(root):
        raise worktree_pool.WorktreeError("一键合入赛马补丁需要 Git 仓库")

    found = find_race_entry_by_build(root, build_id)
    if found is None:
        raise ValueError(f"找不到对应赛马候选：{build_id}")

    data = dict(found["data"])
    race_dir: Path = found["race_dir"]
    workflow_dir: Path = found["workflow_dir"]
    patch_name = str(data.get("patch_file") or PATCH_FILENAME)
    patch_path = race_dir / patch_name
    if not patch_path.is_file():
        raise FileNotFoundError("该赛马分支未保留可合入补丁（race.patch 缺失）")
    patch_bytes = patch_path.read_bytes()
    if not patch_bytes:
        raise ValueError("该赛马分支无代码改动可合入")

    changed_files = [str(p) for p in (data.get("changed_files") or []) if isinstance(p, str)]
    merged = worktree_pool.apply_patch_bytes(
        root,
        patch_bytes,
        changed_files=changed_files,
        run_dir=workflow_dir,
        checkpoint_label=checkpoint_label,
    )

    merged_at = now_iso()
    data["merged_at"] = merged_at
    data["merge_checkpoint"] = merged["checkpoint"]
    _atomic_write_json(found["result_file"], data)
    cached_file = workflow_dir / SCORECARD_FILENAME
    updated_cache = False
    if cached_file.is_file():
        try:
            cached = json.loads(cached_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and isinstance(cached.get("entries"), list):
                for item in cached["entries"]:
                    if isinstance(item, dict) and item.get("buildId") == build_id:
                        item["mergedAt"] = merged_at
                _atomic_write_json(cached_file, cached)
                updated_cache = True
        except (OSError, ValueError):
            pass
    if not updated_cache:
        evaluate_race_round(root, workflow_dir, run_recordings=False)

    try:
        Product(root).add_note(build_id, "keep", "赛马择优一键合入主工作区")
    except Exception:
        pass

    return {
        "ok": True,
        "buildId": build_id,
        "cardId": str(data.get("card_id") or race_dir.name),
        "workflowId": workflow_dir.name,
        "files": merged["files"],
        "checkpoint": merged["checkpoint"],
        "mergedAt": merged_at,
    }
