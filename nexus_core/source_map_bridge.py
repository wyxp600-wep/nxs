# -*- coding: utf-8 -*-
"""Zero-dependency dev-mode source anchor injection, 3-tier resolution, and Unified Diff editing."""
from __future__ import annotations

import difflib
from html import escape as html_escape
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import subprocess
import tempfile

from nexus_core.bundles import normalize_rel_path
from nexus_core.candidate_edits import COMPONENT, _STYLE_VALUE, apply_style, source_fragment

_ANCHOR_RE = re.compile(r"^([^:]{1,320}):([1-9][0-9]{0,6}):([0-9]{1,6})$")
_STRIP_ANCHOR_RE = re.compile(r'\s+data-nxs-src="[^"]*"', re.IGNORECASE)
_STRIP_DEV_SCRIPT_RE = re.compile(
    r'<script\b[^>]*\b(?:data-nxs-editor|data-nxs-dev-bridge)\s*=\s*["\'][^"\']*["\'][^>]*>.*?</script\s*>',
    re.IGNORECASE | re.DOTALL,
)
_VOID_TAGS = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)
_SKIP_TAGS = frozenset(("html", "head", "body", "script", "style", "meta", "link", "title", "noscript"))


def parse_source_anchor(anchor: str) -> tuple[str, int, int] | None:
    """Parse '<rel_path>:<line>:<col>' safely, rejecting path traversal or absolute paths."""
    clean = (anchor or "").strip().replace("\\", "/")
    match = _ANCHOR_RE.fullmatch(clean)
    if not match:
        return None
    rel_path, line_s, col_s = match.group(1), match.group(2), match.group(3)
    try:
        return normalize_rel_path(rel_path), int(line_s), int(col_s)
    except ValueError:
        return None


def strip_source_anchors(html: str) -> str:
    """Remove all dev-only data-nxs-src attributes from HTML."""
    if not html or "data-nxs-src" not in html:
        return html
    return _STRIP_ANCHOR_RE.sub("", html)


def strip_dev_artifacts(html: str) -> str:
    """Strip dev editor scripts, compare-sync bridges, and data-nxs-src anchors."""
    if not html:
        return html
    cleaned = _STRIP_DEV_SCRIPT_RE.sub("", html)
    return strip_source_anchors(cleaned)


class _ElementIndexer(HTMLParser):
    """Index opening tag offsets, (line, col), and full element spans for HTML documents."""

    def __init__(self, body: str):
        super().__init__(convert_charrefs=False)
        self.body = body
        self.lines = [0]
        self.lines.extend(m.end() for m in re.finditer(r"\n", body))
        self.elements: list[dict] = []
        self._stack: list[dict] = []
        self._in_body = False
        self.feed(body)
        self.close()

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag: str, attrs):
        lower = tag.lower()
        if lower == "body":
            self._in_body = True
        start = self._offset()
        raw = self.get_starttag_text() or ""
        open_end = start + len(raw)
        line, col = self.getpos()
        attr_map = dict(attrs)
        skip = (
            lower in _SKIP_TAGS
            or "data-nxs-editor" in attr_map
            or "data-nxs-dev-bridge" in attr_map
            or "data-nxs-overlay" in attr_map
            or "data-nxs-src" in attr_map
        )
        node = {
            "tag": lower,
            "line": line,
            "col": col,
            "start": start,
            "open_end": open_end,
            "end": open_end,
            "in_body": self._in_body,
            "injectable": self._in_body and not skip,
            "void": lower in _VOID_TAGS,
            "id": attr_map.get("id") or "",
        }
        self.elements.append(node)
        if lower not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs):
        lower = tag.lower()
        start = self._offset()
        raw = self.get_starttag_text() or ""
        open_end = start + len(raw)
        line, col = self.getpos()
        attr_map = dict(attrs)
        skip = (
            lower in _SKIP_TAGS
            or "data-nxs-editor" in attr_map
            or "data-nxs-dev-bridge" in attr_map
            or "data-nxs-overlay" in attr_map
            or "data-nxs-src" in attr_map
        )
        self.elements.append({
            "tag": lower,
            "line": line,
            "col": col,
            "start": start,
            "open_end": open_end,
            "end": open_end,
            "in_body": self._in_body,
            "injectable": self._in_body and not skip,
            "void": True,
            "id": attr_map.get("id") or "",
        })

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower == "body":
            self._in_body = False
        end_pos = self._offset()
        gt = self.body.find(">", end_pos)
        close_end = (gt + 1) if gt >= 0 else end_pos
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx]["tag"] == lower:
                self._stack[idx]["end"] = close_end
                del self._stack[idx:]
                break


def inject_source_anchors(html: str, rel_path: str = "index.html") -> tuple[str, list[dict]]:
    """Inject dev-only data-nxs-src='<rel_path>:<line>:<col>' onto body elements without altering original source."""
    if not html:
        return html, []
    safe_rel = normalize_rel_path((rel_path or "index.html").strip().replace("\\", "/").removeprefix("./"))
    indexer = _ElementIndexer(html)
    injections: list[tuple[int, str, dict]] = []
    anchors: list[dict] = []
    for node in indexer.elements:
        if not node["injectable"]:
            continue
        open_end = node["open_end"]
        raw_tag = html[node["start"]:open_end]
        if not raw_tag.endswith(">"):
            continue
        insert_at = open_end - 2 if raw_tag.endswith("/>") else open_end - 1
        anchor_val = f"{safe_rel}:{node['line']}:{node['col']}"
        attr = f' data-nxs-src="{html_escape(anchor_val)}"'
        info = {
            "anchor": anchor_val,
            "tag": node["tag"],
            "id": node["id"],
            "line": node["line"],
            "col": node["col"],
        }
        injections.append((insert_at, attr, info))
        anchors.append(info)
    if not injections:
        return html, []
    # Apply from end to start to keep offsets valid
    out = html
    for pos, attr, _ in reversed(injections):
        out = out[:pos] + attr + out[pos:]
    return out, anchors


def resolve_source_target(
    body: str,
    *,
    src_anchor: str = "",
    component_id: str = "",
    rel_path: str = "index.html",
) -> dict:
    """3-tier target resolution: (1) source_anchor -> (2) stable HTML #id -> (3) visual_annotation."""
    parsed = parse_source_anchor(src_anchor) if src_anchor else None
    if parsed is not None:
        anchor_rel, line, col = parsed
        expected_rel = normalize_rel_path((rel_path or "index.html").strip().replace("\\", "/").removeprefix("./"))
        if anchor_rel == expected_rel:
            indexer = _ElementIndexer(body)
            for node in indexer.elements:
                if node["line"] == line and node["col"] == col:
                    return {
                        "tier": "source_anchor",
                        "anchor": f"{anchor_rel}:{line}:{col}",
                        "rel_path": anchor_rel,
                        "line": line,
                        "col": col,
                        "tag": node["tag"],
                        "id": node["id"],
                        "start": node["start"],
                        "open_end": node["open_end"],
                        "end": node["end"],
                        "void": node["void"],
                        "fragment": body[node["start"]:node["end"]],
                    }

    cid = (component_id or "").strip().lstrip("#")
    if cid and COMPONENT.fullmatch(cid):
        try:
            frag = source_fragment(body, cid)
            return {
                "tier": "html_id",
                "component": cid,
                "fragment": frag,
            }
        except ValueError:
            pass

    return {
        "tier": "visual_annotation",
        "reason": "无法唯一定位源码节点，已降级为视觉批注模式",
    }


def _merge_inline_style(open_tag: str, styles: dict[str, str]) -> str:
    """Merge validated CSS properties into an element's inline style attribute."""
    valid_updates: dict[str, str] = {}
    for k, v in styles.items():
        if k in _STYLE_VALUE and isinstance(v, str) and _STYLE_VALUE[k].fullmatch(v.strip()):
            valid_updates[k] = v.strip()
    if not valid_updates:
        return open_tag
    style_re = re.compile(r'(\s+style\s*=\s*)(["\'])([^"\']*)\2', re.IGNORECASE)
    match = style_re.search(open_tag)
    existing: dict[str, str] = {}
    if match:
        for pair in match.group(3).split(";"):
            k, _, v = pair.partition(":")
            k, v = k.strip().lower(), v.strip()
            if k and v:
                existing[k] = v
    existing.update(valid_updates)
    serialized = ";".join(f"{k}:{v}" for k, v in existing.items())
    if match:
        return open_tag[:match.start()] + f'{match.group(1)}"{serialized}"' + open_tag[match.end():]
    insert_at = len(open_tag) - 2 if open_tag.endswith("/>") else len(open_tag) - 1
    return open_tag[:insert_at] + f' style="{serialized}"' + open_tag[insert_at:]


def unified_diff_text(before: str, after: str, rel_path: str = "index.html") -> str:
    # Without a trailing newline difflib otherwise concatenates the '-' and '+' lines.
    return "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=2,
            lineterm="",
        )
    )


def apply_source_edit(
    body: str,
    *,
    src_anchor: str = "",
    component_id: str = "",
    text: str | None = None,
    styles: dict[str, str] | None = None,
    rel_path: str = "index.html",
) -> dict:
    """Apply a lightweight text/style edit via 3-tier resolution and return updated HTML + Unified Diff."""
    clean_body = strip_source_anchors(body)
    resolved = resolve_source_target(
        clean_body, src_anchor=src_anchor, component_id=component_id, rel_path=rel_path
    )
    tier = resolved["tier"]
    if tier == "visual_annotation":
        return {"ok": False, "tier": tier, "reason": resolved["reason"], "diff": ""}

    updated = clean_body
    if tier == "html_id" and text is not None:
        # source_fragment already checked that this is a unique, complete component.
        node = next(n for n in _ElementIndexer(clean_body).elements if n["id"] == resolved["component"])
        resolved.update(node)
    if tier == "source_anchor" or text is not None:
        start, open_end, end = resolved["start"], resolved["open_end"], resolved["end"]
        open_tag = clean_body[start:open_end]
        if styles and tier == "source_anchor":
            open_tag = _merge_inline_style(open_tag, styles)
        inner = clean_body[open_end:end]
        if text is not None:
            close_idx = inner.rfind("</")
            if resolved["void"] or close_idx < 0 or "<" in inner[:close_idx] or resolved["tag"] in _SKIP_TAGS:
                raise ValueError("请选择不含子元素的文本节点，或仅修改样式")
            inner = html_escape(str(text)) + inner[close_idx:]
        updated = clean_body[:start] + open_tag + inner + clean_body[end:]
    if tier == "html_id":
        cid = resolved["component"]
        if styles:
            valid_styles = {
                k: v.strip()
                for k, v in styles.items()
                if k in _STYLE_VALUE and isinstance(v, str) and _STYLE_VALUE[k].fullmatch(v.strip())
            }
            if valid_styles:
                updated = apply_style(updated, cid, valid_styles)

    diff = unified_diff_text(clean_body, updated, rel_path=rel_path)
    return {
        "ok": True,
        "tier": tier,
        "anchor": resolved.get("anchor") or resolved.get("component") or "",
        "html": updated,
        "diff": diff,
    }


def resolve_workspace_source_file(
    workspace_root: Path | str,
    rel_path: str = "index.html",
    *,
    is_bundle_build: bool = False,
    explicit_target: str = "",
) -> Path:
    """Resolve the existing workspace source file corresponding to a canvas artifact."""
    root = Path(workspace_root).resolve()
    candidates: list[str] = []
    if explicit_target:
        candidates.append(normalize_rel_path(explicit_target))
    else:
        norm = normalize_rel_path(rel_path or "index.html")
        candidates.append(norm)
        if is_bundle_build:
            candidates.append(normalize_rel_path(f"nxs-preview/{norm}"))
        elif norm == "index.html":
            candidates.append("nxs-preview.html")

    for rel in candidates:
        candidate = root / rel
        if candidate.is_symlink():
            raise ValueError(f"不允许写入符号链接文件：{rel}")
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise ValueError(f"目标路径越界：{rel}") from exc
        if resolved.is_file():
            return resolved
    raise FileNotFoundError(f"工作区中未找到对应源码文件：{candidates[0]}")


def _atomic_write_text(dest: Path, text: str) -> None:
    data = text.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, prefix=".src-edit-") as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)


def _git_run(root: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    from nexus_core.process_job import creation_flags

    kwargs: dict = {
        "capture_output": True,
        "timeout": 20,
        "creationflags": creation_flags(new_group=False),
    }
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    else:
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(["git", "-C", str(root), *args], **kwargs)


def apply_source_edit_to_workspace(
    workspace_root: Path | str,
    before_html: str,
    after_html: str,
    *,
    rel_path: str = "index.html",
    is_bundle_build: bool = False,
    explicit_target: str = "",
    run_dir: Path | None = None,
    checkpoint_label: str = "SRC-EDIT",
) -> dict:
    """Safely write a verified source edit back to the workspace with Guard + Checkpoint + 3-way apply."""
    import guard_bridge
    from checkpoints import create_checkpoint, restore_checkpoint
    from nexus_core.worktree_pool import is_git_repo

    root = Path(workspace_root).resolve()
    allowed, reason = guard_bridge.preflight(root)
    if not allowed:
        raise PermissionError(f"Guard 拒绝写入工作区：{reason}")

    clean_before = strip_dev_artifacts(before_html)
    clean_after = strip_dev_artifacts(after_html)
    if clean_before == clean_after:
        raise ValueError("源码无实质变更，跳过工作区写入")

    target_file = resolve_workspace_source_file(
        root,
        rel_path,
        is_bundle_build=is_bundle_build,
        explicit_target=explicit_target,
    )
    target_rel = target_file.relative_to(root).as_posix()
    patch_text = unified_diff_text(clean_before, clean_after, rel_path=target_rel)
    if not patch_text:
        raise ValueError("未能生成有效的源码补丁")
    patch_bytes = (patch_text + "\n").encode("utf-8")

    use_git_3way = False
    if is_git_repo(root):
        tracked = _git_run(root, "ls-files", "--error-unmatch", "--", target_rel)
        if tracked.returncode == 0:
            check = _git_run(root, "apply", "--check", "--3way", "-", input_bytes=patch_bytes)
            if check.returncode == 0:
                use_git_3way = True
            else:
                current_text = target_file.read_text(encoding="utf-8-sig")
                if current_text != clean_before:
                    err = (check.stderr or b"").decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"工作区源码已漂移，3-Way 合入预演冲突：{err}")

    if not use_git_3way:
        current_text = target_file.read_text(encoding="utf-8-sig")
        if current_text != clean_before:
            raise RuntimeError(f"工作区源码 {target_rel} 与当前画布快照不一致，拒绝覆盖")

    cp_dir = run_dir if run_dir is not None else (root / ".nexus" / "runs" / "canvas-source-edits")
    cp_dir.mkdir(parents=True, exist_ok=True)
    manifest = create_checkpoint(root, cp_dir, checkpoint_label)
    checkpoint_path = str(Path(manifest.checkpoint_dir) / "manifest.json")

    try:
        if use_git_3way:
            applied = _git_run(root, "apply", "--3way", "-", input_bytes=patch_bytes)
            if applied.returncode != 0:
                err = (applied.stderr or b"").decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"3-Way 合入工作区失败：{err}")
        else:
            _atomic_write_text(target_file, clean_after)
    except Exception:
        try:
            restore_checkpoint(root, manifest)
        except Exception:
            pass
        raise

    return {
        "ok": True,
        "workspaceFile": target_rel,
        "checkpoint": checkpoint_path,
        "method": "git_3way" if use_git_3way else "atomic_write",
        "diff": patch_text,
    }
