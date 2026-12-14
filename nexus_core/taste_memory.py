# -*- coding: utf-8 -*-
"""Project taste & pitfall memory bank distilled from human shadow diffs and .agents/skills."""
from __future__ import annotations

from hashlib import sha1
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from nexus_core import shadow_watcher
from nexus_core.paths import now_iso

_MEMORY_DIR = ".nexus/memories"
_CANDIDATES_FILE = "candidates.json"
_ALLOWED_STATUSES = frozenset(("pending", "approved", "disabled"))
_HUNK_ADD_RE = re.compile(r"^\+(?!\+\+)(.+)$")
_HUNK_DEL_RE = re.compile(r"^-(?!--)(.+)$")
_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+(?:b/|当前/)?(.+)$")


def _memory_dir(project_root: Path | str) -> Path:
    return Path(project_root).resolve() / _MEMORY_DIR


def _candidates_path(project_root: Path | str) -> Path:
    return _memory_dir(project_root) / _CANDIDATES_FILE


def _atomic_write_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, prefix=".mem-") as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)


def _atomic_write_json(dest: Path, payload: Any) -> None:
    _atomic_write_text(dest, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def load_entries(project_root: Path | str) -> list[dict[str, Any]]:
    path = _candidates_path(project_root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        rows: list[dict[str, Any]] = []
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                status = str(item.get("status") or "pending")
                if status not in _ALLOWED_STATUSES:
                    status = "pending"
                rows.append({
                    "id": str(item["id"]),
                    "rule": str(item.get("rule") or ""),
                    "trigger": str(item.get("trigger") or ""),
                    "files": [str(f) for f in (item.get("files") or []) if isinstance(f, str)][:8],
                    "status": status,
                    "source": str(item.get("source") or "shadow_diff"),
                    "evidence": str(item.get("evidence") or "")[:240],
                    "promotedSkillPath": str(item.get("promotedSkillPath") or ""),
                    "promotedAt": str(item.get("promotedAt") or ""),
                    "createdAt": str(item.get("createdAt") or ""),
                    "updatedAt": str(item.get("updatedAt") or ""),
                })
        return rows
    except (OSError, ValueError):
        return []


def save_entries(project_root: Path | str, entries: list[dict[str, Any]]) -> None:
    _atomic_write_json(_candidates_path(project_root), entries)


def _distill_from_diff_text(diff_text: str, *, source_label: str = "shadow_diff") -> list[dict[str, Any]]:
    """Extract concise, reviewable preference/pitfall rules from a unified diff snippet."""
    if not diff_text or not diff_text.strip():
        return []

    current_file = ""
    added_lines: list[str] = []
    removed_lines: list[str] = []
    file_signals: dict[str, dict[str, Any]] = {}

    def flush_file(fp: str, adds: list[str], dels: list[str]) -> None:
        if not fp or (not adds and not dels):
            return
        sig = file_signals.setdefault(fp, {"adds": [], "dels": []})
        sig["adds"].extend(adds[:6])
        sig["dels"].extend(dels[:6])

    for raw_line in diff_text.splitlines():
        m_file = _DIFF_FILE_RE.match(raw_line)
        if m_file:
            flush_file(current_file, added_lines, removed_lines)
            current_file = m_file.group(1).strip()
            added_lines, removed_lines = [], []
            continue
        m_add = _HUNK_ADD_RE.match(raw_line)
        if m_add:
            s = m_add.group(1).strip()
            if s:
                added_lines.append(s)
            continue
        m_del = _HUNK_DEL_RE.match(raw_line)
        if m_del:
            s = m_del.group(1).strip()
            if s:
                removed_lines.append(s)

    flush_file(current_file, added_lines, removed_lines)
    if not file_signals:
        return []

    distilled: list[dict[str, Any]] = []
    for fp in sorted(file_signals):
        sig = file_signals[fp]
        adds_preview = " ; ".join(sig["adds"][:2])[:110]
        dels_preview = " ; ".join(sig["dels"][:2])[:110]
        if adds_preview and dels_preview:
            rule = f"修改 {fp} 时偏好调整为「{adds_preview}」（替代「{dels_preview}」）"
        elif adds_preview:
            rule = f"涉及 {fp} 时注意保留人工补充逻辑「{adds_preview}」"
        else:
            rule = f"涉及 {fp} 时避免引入被人工移除的写法「{dels_preview}」"

        stem = Path(fp).stem or fp
        trigger = f"修改或审校 {fp}（{stem}）及相关逻辑时"
        mem_id = "taste-" + sha1(f"{fp}|{rule}".encode("utf-8")).hexdigest()[:12]
        distilled.append({
            "id": mem_id,
            "rule": rule[:240],
            "trigger": trigger[:140],
            "files": [fp],
            "status": "pending",
            "source": source_label,
            "evidence": f"{source_label} @ {fp}"[:240],
            "createdAt": now_iso(),
            "updatedAt": now_iso(),
        })
    return distilled[:6]


def distill_from_shadow(project_root: Path | str, *, run_id: str = "") -> dict[str, Any]:
    """Scan shadow watcher diffs and recent human shadow records to distill pending taste/pitfall rules."""
    root = Path(project_root).resolve()
    existing = load_entries(root)
    by_id = {item["id"]: item for item in existing}
    added_ids: list[str] = []

    diff_sources: list[tuple[str, str]] = []
    m_diff = shadow_watcher.manual_diff(root, run_id)
    if m_diff:
        diff_sources.append((f"shadow_manual:{run_id or 'latest'}", m_diff))

    for rec in shadow_watcher.recent_changes(root, limit=10):
        if str(rec.get("kind") or "human") != "human":
            continue
        r_diff = shadow_watcher.diff_record(root, rec)
        if r_diff:
            ts = str(rec.get("ts") or "snap")
            diff_sources.append((f"shadow_snap:{ts}", r_diff))

    for src_label, diff_text in diff_sources:
        for cand in _distill_from_diff_text(diff_text, source_label=src_label):
            mid = cand["id"]
            if mid not in by_id:
                by_id[mid] = cand
                added_ids.append(mid)
            else:
                # 若曾被用户停用或已批准，不覆盖其审核状态，仅刷新证据时间
                by_id[mid]["evidence"] = cand["evidence"]
                by_id[mid]["updatedAt"] = now_iso()

    merged = list(by_id.values())
    if added_ids or merged:
        save_entries(root, merged)
    return {
        "ok": True,
        "added": len(added_ids),
        "addedIds": added_ids,
        "total": len(merged),
        "entries": merged,
    }


def set_entry_status(project_root: Path | str, memory_id: str, status: str) -> dict[str, Any]:
    """Approve or disable a distilled taste/pitfall memory entry."""
    target_status = str(status or "").strip().lower()
    if target_status not in ("approved", "disabled", "pending"):
        raise ValueError(f"无效的记忆状态：{status}")
    root = Path(project_root).resolve()
    entries = load_entries(root)
    matched: dict[str, Any] | None = None
    for item in entries:
        if item["id"] == memory_id:
            item["status"] = target_status
            item["updatedAt"] = now_iso()
            matched = item
            break
    if matched is None:
        raise KeyError(f"找不到记忆条目：{memory_id}")
    save_entries(root, entries)
    if matched.get("promotedSkillPath"):
        _sync_index_status(root, memory_id, "active" if target_status == "approved" else "disabled")
    return matched


def _infer_domains(files: list[str], extra_domains: tuple[str, ...] = ()) -> list[str]:
    out: list[str] = []
    for d in extra_domains:
        clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(d or "").strip().lower())
        if clean and clean not in out:
            out.append(clean)
    joined = " ".join(files).lower()
    if any(ext in joined for ext in (".css", ".html", ".htm", ".svg", "gui/")):
        if "ui" not in out:
            out.append("ui")
    if "test" in joined:
        if "test" not in out:
            out.append("test")
    if not out:
        out.append("code")
    return out[:4]


def _yaml_quote(text: str) -> str:
    return json.dumps(" ".join(str(text or "").split()), ensure_ascii=False)


def _sync_index_status(root: Path, memory_id: str, new_status: str) -> None:
    index_path = root / ".agents" / "INDEX.md"
    if not index_path.is_file():
        return
    try:
        lines = index_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    changed = False
    updated: list[str] = []
    for line in lines:
        if "|" in line:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and cells[0] == memory_id:
                cells[2] = new_status
                updated.append(" | ".join(cells[:5]))
                changed = True
                continue
        updated.append(line)
    if changed:
        _atomic_write_text(index_path, "\n".join(updated).rstrip() + "\n")


def _upsert_skill_index(
    root: Path,
    *,
    memory_id: str,
    tags: str,
    status: str,
    trigger: str,
    rel_skill_path: str,
) -> Path:
    index_path = root / ".agents" / "INDEX.md"
    clean_trigger = " ".join(str(trigger or "").replace("|", "／").split())
    row_line = f"{memory_id} | {tags} | {status} | {clean_trigger} | {rel_skill_path}"
    if not index_path.is_file():
        content = (
            "# Memory index\n\n"
            "ID | 标签 | 状态 | 触发条件 | 路径\n"
            "--- | --- | --- | --- | ---\n"
            f"{row_line}\n"
        )
        _atomic_write_text(index_path, content)
        return index_path

    lines = index_path.read_text(encoding="utf-8", errors="replace").splitlines()
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        if "|" in line:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and cells[0] == memory_id:
                out_lines.append(row_line)
                replaced = True
                continue
        out_lines.append(line)
    if not replaced:
        out_lines.append(row_line)
    _atomic_write_text(index_path, "\n".join(out_lines).rstrip() + "\n")
    return index_path


def promote_to_skill(
    project_root: Path | str,
    memory_id: str,
    *,
    domains: tuple[str, ...] | list[str] = (),
    skill_type: str = "preference",
) -> dict[str, Any]:
    """Promote an approved taste/pitfall memory entry into .agents/skills/<id>.md and .agents/INDEX.md."""
    root = Path(project_root).resolve()
    entries = load_entries(root)
    matched: dict[str, Any] | None = None
    for item in entries:
        if item["id"] == memory_id:
            matched = item
            break
    if matched is None:
        raise KeyError(f"找不到记忆条目：{memory_id}")
    if matched.get("status") != "approved":
        raise ValueError("仅允许将已批准（approved）的记忆条目晋升为正式 Skill")

    safe_id = re.sub(r"[^a-zA-Z0-9._-]", "-", memory_id).strip("-")
    if not safe_id:
        raise ValueError(f"非法的记忆编号：{memory_id}")

    scope_slug = "proj-" + (re.sub(r"[^a-zA-Z0-9_-]", "", root.name.lower())[:24] or "workspace")
    domain_list = _infer_domains(matched.get("files") or [], tuple(domains or ()))
    clean_type = re.sub(r"[^a-zA-Z0-9_-]", "", str(skill_type or "preference").strip().lower()) or "preference"
    ts = now_iso()

    rel_in_agents = f"skills/{safe_id}.md"
    rel_from_root = f".agents/{rel_in_agents}"
    skill_file = root / ".agents" / "skills" / f"{safe_id}.md"

    files_list = matched.get("files") or []
    features = [Path(fp).name for fp in files_list[:4]] or [safe_id]
    evidence_obj = {
        "kind": "shadow_diff",
        "reference": matched.get("source") or "shadow_diff",
        "observed": matched.get("evidence") or matched.get("rule") or "",
        "outcome": "approved",
    }

    frontmatter = "\n".join([
        "---",
        f"id: {_yaml_quote(safe_id)}",
        f"scope: {_yaml_quote(scope_slug)}",
        f"domains: {json.dumps(domain_list, ensure_ascii=False)}",
        f"type: {_yaml_quote(clean_type)}",
        'status: "active"',
        f"trigger: {_yaml_quote(matched.get('trigger') or '')}",
        f"features: {json.dumps(features, ensure_ascii=False)}",
        f"root_cause: {_yaml_quote(matched.get('evidence') or '人工手改沉淀的项目偏好')}",
        f"conditions: {_yaml_quote(', '.join(files_list) if files_list else '项目通用')}",
        "related_ids: []",
        "legacy_origins: []",
        f"evidence: {json.dumps(evidence_obj, ensure_ascii=False)}",
        f"updated_at: {_yaml_quote(ts)}",
        "---",
    ])
    keywords = "；".join(files_list) if files_list else safe_id
    body = (
        f"{frontmatter}\n"
        f"结论\n{matched.get('rule') or ''}\n\n"
        f"关键词\n{keywords}\n\n"
        f"适用范围\n项目 `{root.name}` 中涉及 {keywords} 的改动与审校。\n\n"
        f"依据\n由 ShadowWatcher 人工手改差异提炼并经工作台审核批准（来源：{matched.get('source') or 'shadow_diff'}）。\n\n"
        f"行动\n当触发条件「{matched.get('trigger') or ''}」命中时，军师规划与执行者实现须遵守上述结论。\n\n"
        f"状态\n已晋升为正式 Skill，更新日期 {ts[:10]}。\n"
    )
    _atomic_write_text(skill_file, body)

    tags = " ".join([scope_slug, *domain_list, clean_type])
    _upsert_skill_index(
        root,
        memory_id=safe_id,
        tags=tags,
        status="active",
        trigger=matched.get("trigger") or "",
        rel_skill_path=rel_in_agents,
    )

    matched["promotedSkillPath"] = rel_from_root
    matched["promotedAt"] = ts
    matched["updatedAt"] = ts
    save_entries(root, entries)
    return {
        "ok": True,
        "memoryId": safe_id,
        "skillPath": rel_from_root,
        "indexPath": ".agents/INDEX.md",
        "entry": matched,
        "entries": entries,
    }


def load_skill_index_entries(project_root: Path | str) -> list[dict[str, str]]:
    """Parse active entries from .agents/INDEX.md when present."""
    index_path = Path(project_root).resolve() / ".agents" / "INDEX.md"
    if not index_path.is_file():
        return []
    try:
        lines = index_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict[str, str]] = []
    for line in lines:
        if "|" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5 or cells[0] == "ID" or set(cells[0]) <= {"-"}:
            continue
        mem_id, tags, status, trigger, rel_path = cells[:5]
        if status.lower() == "active":
            rows.append({
                "id": mem_id,
                "tags": tags,
                "trigger": trigger,
                "path": rel_path,
            })
    return rows


def build_prompt_context(
    project_root: Path | str,
    context_text: str = "",
    *,
    role: str = "strategist",
    max_items: int = 4,
) -> str:
    """Select only approved project taste rules and matching .agents/skills triggers for prompt injection."""
    root = Path(project_root).resolve()
    haystack = str(context_text or "").casefold()
    approved = [e for e in load_entries(root) if e.get("status") == "approved"]

    scored: list[tuple[int, dict[str, Any]]] = []
    for item in approved:
        score = 0
        for fp in item.get("files") or ():
            clean_fp = fp.strip().casefold()
            stem = Path(clean_fp).stem
            if clean_fp and clean_fp in haystack:
                score += 4
            elif stem and len(stem) >= 2 and stem in haystack:
                score += 2
        if not haystack:
            score += 1
        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    picked_rules = [item for _, item in scored[:max_items]]
    picked_ids = {item["id"] for item in picked_rules}

    skill_hits: list[dict[str, str]] = []
    for sk in load_skill_index_entries(root):
        if sk.get("id") in picked_ids:
            continue
        trig = sk.get("trigger", "")
        tokens = [tok.strip().casefold() for tok in re.split(r"[\s/、,，或与及]+", trig) if len(tok.strip()) >= 2]
        if haystack and any(tok in haystack for tok in tokens[:8]):
            skill_hits.append(sk)
            if len(skill_hits) >= 2:
                break

    if not picked_rules and not skill_hits:
        return ""

    role_label = "军师" if role == "strategist" else "执行者"
    lines = [f"【项目品味与防坑记忆库（已审核 · 供{role_label}参考）】"]
    for r in picked_rules:
        lines.append(f"- [{r['id']}] {r['rule']}（触发：{r['trigger']}）")
    for sk in skill_hits:
        lines.append(f"- [技能索引 {sk['id']}] {sk['trigger']}（详情见 .agents/{sk['path']}）")
    return "\n".join(lines)


def purge_batch(project_root: Path | str, batch_id: str) -> int:
    """Archive legacy taste candidate records via detox.purge if requested."""
    _ = (project_root, batch_id, time.time())
    return 0
