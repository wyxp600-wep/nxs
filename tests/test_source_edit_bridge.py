# -*- coding: utf-8 -*-
"""Tests for Step 10 (P2-3): Dev source-anchor injection, 3-tier resolution, immutable edit derivation, and lock protection."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402
from PyQt6.QtCore import QObject, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.editor import INBOX  # noqa: E402
from gui.web_workbench import WorkbenchBridge  # noqa: E402
from nexus_core.deliveries import audit_release_hygiene, standalone_html  # noqa: E402
from nexus_core.product import Product  # noqa: E402
from nexus_core import source_map_bridge as smb  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])

SAMPLE_HTML = """<!doctype html>
<html>
<head><title>App</title></head>
<body>
  <main id="app">
    <h1 class="title">旧标题</h1>
    <button id="go">运行</button>
  </main>
</body>
</html>
"""


class _FakeWeb(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.activate = MagicMock()
        self.sync_poll_rate = MagicMock()


def _make_bridge(tmp_path: Path):
    def make_card(key: str, index: int):
        return types.SimpleNamespace(
            view=types.SimpleNamespace(
                status="idle", engine="codex", index=index, name=key, sub=key.upper(),
                baton=False, elapsed=0.0, attempt=1, stamp="", error="",
            ),
            _content_rows=[],
            stream=types.SimpleNamespace(toPlainText=lambda: ""),
        )

    window = types.SimpleNamespace(
        cwd=tmp_path,
        engine_cwd=tmp_path,
        _running=False,
        _pending=0,
        _stage_index=0,
        _pending_run_id="",
        _recent_events=[],
        _last_terminal_line="",
        _board=False,
        _dag_catalog=[],
        _dag_selected="",
        _selected_cp=None,
        _next_engine=None,
        _stage_started_at={},
        current=None,
        slots={"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"]},
        lanes=types.SimpleNamespace(cards={
            "strategist": make_card("strategist", 1),
            "commander": make_card("commander", 2),
            "worker": make_card("worker", 3),
        }),
        status_left=types.SimpleNamespace(text=lambda: "", setText=lambda _v: None),
        title=types.SimpleNamespace(capsule=types.SimpleNamespace(
            busy=types.SimpleNamespace(isHidden=lambda: True),
            run=types.SimpleNamespace(text=lambda: ""),
        )),
        timeline=types.SimpleNamespace(progress=0.0, ticks=[], human=[]),
        board=types.SimpleNamespace(cards={}, _rects={}, card=lambda _id: None),
        isVisible=lambda: True,
        record_event=lambda *_a, **_kw: None,
    )
    return WorkbenchBridge(window, _FakeWeb(), demo=False)


def test_inject_strip_resolve_and_unified_diff_three_tiers():
    annotated, anchors = smb.inject_source_anchors(SAMPLE_HTML, rel_path="index.html")
    assert 'data-nxs-src="index.html:' in annotated
    assert any(a["tag"] == "h1" for a in anchors)
    assert any(a["id"] == "go" for a in anchors)

    # 发布卫生审计必须 100% 拦截 data-nxs-src，剥离后完全干净
    assert audit_release_hygiene(annotated)["clean"] is False
    stripped = smb.strip_source_anchors(annotated)
    assert stripped == SAMPLE_HTML
    assert audit_release_hygiene(stripped)["clean"] is True

    # Tier 1: 按精确源码锚点修改文本与样式，生成 Unified Diff
    h1_anchor = next(a["anchor"] for a in anchors if a["tag"] == "h1")
    res1 = smb.apply_source_edit(
        SAMPLE_HTML,
        src_anchor=h1_anchor,
        text="新标题",
        styles={"color": "#4c58cc", "font-size": "28px"},
        rel_path="index.html",
    )
    assert res1["ok"] is True
    assert res1["tier"] == "source_anchor"
    assert "新标题" in res1["html"]
    assert "color:#4c58cc" in res1["html"]
    assert "--- a/index.html" in res1["diff"] and "+    <h1" in res1["diff"]

    # Tier 2: 无锚点时回退至稳定 #id 样式编辑
    res2 = smb.apply_source_edit(
        SAMPLE_HTML,
        component_id="go",
        styles={"border-radius": "12px"},
        rel_path="index.html",
    )
    assert res2["ok"] is True
    assert res2["tier"] == "html_id"
    assert 'data-nxs-edit="go"' in res2["html"]

    # Tier 3: 无法定位时优雅降级为视觉批注
    res3 = smb.apply_source_edit(
        SAMPLE_HTML,
        src_anchor="index.html:999:0",
        component_id="missing_id",
        rel_path="index.html",
    )
    assert res3["ok"] is False
    assert res3["tier"] == "visual_annotation"


def test_save_build_html_derives_immutable_edit_version_and_protects_src_anchor(tmp_path: Path):
    prod = Product(tmp_path)
    orig_build = prod.create_build(SAMPLE_HTML.encode("utf-8"), "初始版")
    orig_bytes = orig_build.candidate.file.read_bytes()

    bridge = _make_bridge(tmp_path)
    INBOX.reset()
    try:
        # 1) _inject_editor 注入源码锚点，saveBuildHtml 派生不可变 edit 子版本且不覆写原快照
        injected = bridge._inject_editor(SAMPLE_HTML)
        assert 'data-nxs-src="index.html:' in injected

        edited_html = injected.replace("旧标题", "已编辑标题")
        res = json.loads(bridge.saveBuildHtml(orig_build.id, edited_html))
        assert res["ok"] is True
        assert res["immutable"] is True
        assert res["buildId"] != orig_build.id

        # 原文件字节与哈希纹丝不动
        assert orig_build.candidate.file.read_bytes() == orig_bytes
        orig_build.candidate.read()

        # 新版本是 kind='edit'、父版本指向 orig_build，且已彻底剥离 data-nxs-src
        derived = prod.get(res["buildId"])
        assert derived.kind == "edit"
        assert derived.parents == (orig_build.id,)
        derived_text = derived.candidate.read()
        assert "已编辑标题" in derived_text
        assert "data-nxs-src" not in derived_text
        assert standalone_html(derived)

        # 2) previewSourceEdit 无法定位时自动写入视觉批注降级到 feedback_queue
        fallback = json.loads(bridge.previewSourceEdit(
            orig_build.id,
            json.dumps({"srcAnchor": "index.html:999:0", "selector": "div.dynamic"}, ensure_ascii=False),
        ))
        assert fallback["ok"] is False and fallback["tier"] == "visual_annotation"
        assert any("视觉批注降级" in item["body"] for item in prod.queued_feedback(orig_build.id))

        # 3) src:<anchor> 保护项可拦截单文件与多文件 Bundle 的越权篡改
        _, anchors = smb.inject_source_anchors(SAMPLE_HTML, rel_path="index.html")
        btn_anchor = next(a["anchor"] for a in anchors if a["id"] == "go")
        prod.protect(orig_build.id, f"src:{btn_anchor}", "locked", "锁死主按钮")
        mutated = SAMPLE_HTML.replace(">运行<", ">改坏<")
        with pytest.raises(ValueError, match="绝对锁定的源码组件"):
            prod.check_locked_html(mutated)
        with pytest.raises(ValueError, match="绝对锁定的源码组件"):
            prod.check_locked_bundle({"index.html": mutated.encode("utf-8")}, entry="index.html")
    finally:
        INBOX.reset()


def test_bundle_src_anchor_protection_blocks_non_entry_mutation(tmp_path: Path):
    prod = Product(tmp_path)
    sub_html = "<!doctype html><html><body><section id=\"panel\"><h2>受保护子页</h2></section></body></html>"
    bundle_files = {
        "index.html": SAMPLE_HTML.encode("utf-8"),
        "pages/detail.html": sub_html.encode("utf-8"),
    }
    base_bundle = prod.create_bundle(bundle_files, "多文件基线")

    _, sub_anchors = smb.inject_source_anchors(sub_html, rel_path="pages/detail.html")
    h2_anchor = next(a["anchor"] for a in sub_anchors if a["tag"] == "h2")
    prod.protect(base_bundle.id, f"src:{h2_anchor}", "locked", "锁定子页标题")

    # 仅改入口文件、未动被锁子页时放行
    ok_files = dict(bundle_files)
    ok_files["index.html"] = SAMPLE_HTML.replace("旧标题", "新入口标题").encode("utf-8")
    next_bundle = prod.create_bundle(ok_files, "合法迭代", parents=(base_bundle.id,))
    assert next_bundle.is_bundle

    # 篡改被锁定的非入口子页时被 create_bundle 阻断
    bad_files = dict(bundle_files)
    bad_files["pages/detail.html"] = sub_html.replace("受保护子页", "被篡改标题").encode("utf-8")
    with pytest.raises(ValueError, match="绝对锁定的源码组件"):
        prod.create_bundle(bad_files, "越权迭代", parents=(base_bundle.id,))


def test_preview_save_edit_contract_three_tiers_and_immutable_input(tmp_path: Path):
    prod = Product(tmp_path)
    parent = prod.create_build(SAMPLE_HTML.strip().encode(), "原始页面")
    bridge = _make_bridge(tmp_path)
    original = parent.candidate.read()
    _, anchors = smb.inject_source_anchors(original)
    anchor = next(a["anchor"] for a in anchors if a["tag"] == "h1")
    edit = json.dumps({"srcAnchor": anchor, "text": "<新标题>", "styles": {"font-size": "25px"}})
    preview = json.loads(bridge.previewSourceEdit(parent.id, edit))
    assert (preview["tier"], preview["anchor"]) == ("source_anchor", anchor)
    assert "html" not in preview and "&lt;新标题&gt;" in preview["diff"] and "font-size:25px" in preview["diff"]
    by_id = json.dumps({"elementId": "go", "text": "确定", "styles": {"background-color": "#123456"}})
    preview = json.loads(bridge.previewSourceEdit(parent.id, by_id))
    assert preview["tier"] == "html_id" and preview["anchor"] == "go"
    assert "确定" in preview["diff"] and "background-color:#123456" in preview["diff"]
    missing = json.dumps({"selector": "div.dynamic", "text": "动态标题"})
    for _ in range(2):
        fallback = json.loads(bridge.previewSourceEdit(parent.id, missing))
        assert fallback["tier"] == "visual_annotation" and fallback["queued"] and not fallback["ok"]
    assert not json.loads(bridge.saveSourceEdit(parent.id, missing))["ok"]
    feedback = prod.queued_feedback(parent.id)
    assert len(feedback) == 1 and "动态标题" in feedback[0]["body"]
    assert bridge.product_summary()["count"] == 1
    saved = json.loads(bridge.saveSourceEdit(parent.id, by_id))
    child = prod.get(saved["buildId"])
    assert saved["immutable"] and child.kind == "edit" and child.parents == (parent.id,)
    assert "确定" in child.candidate.read() and parent.candidate.read() == original
    assert audit_release_hygiene(child.candidate.read())["clean"]
    bridge.window.engine_cwd = tmp_path / "another"
    assert not json.loads(bridge.saveSourceEdit(parent.id, edit))["ok"]
    assert not json.loads(bridge.previewSourceEdit(parent.id, '{"selector":"other"}')).get("queued")
    assert len(prod.queued_feedback(parent.id)) == 1


def test_data_frame_csp_and_inspector_contract(tmp_path: Path):
    import base64
    from hashlib import sha256
    import re

    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf8")
    js = (web / "workbench.js").read_text(encoding="utf8")
    injected = _make_bridge(tmp_path)._inject_editor(SAMPLE_HTML)
    scripts = re.findall(r'<script data-nxs-[^>]+>(.*?)</script>', injected, re.S)
    assert len(scripts) == 2
    for script in scripts:
        digest = base64.b64encode(sha256(script.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in html  # data: frames inherit the parent's CSP
    assert "script-src 'self' qrc: 'unsafe-inline'" not in html
    assert 'id="el-preview"' in html and 'id="el-apply"' in html and 'id="el-diff"' in html
    assert "backend.previewSourceEdit(" in js and "backend.saveSourceEdit(" in js
    assert "nxs-el-apply" not in js + injected  # typing must never write snapshots
    assert "nxs-el-patch" in js and "nxs-el-patch" in injected  # flicker-free hot patch on save
    assert 'id="el-apply-workspace"' in html and "backend.applySourceEditToWorkspace(" in js
    assert "rev !== sourceRevision" in js and "edit !== sourceRequest()" in js
    assert "span.textContent = line" in js and "res?.tier === 'visual_annotation'" in js
    assert "\n+new" in smb.unified_diff_text("old", "new")


def test_apply_source_edit_to_workspace_git_3way_checkpoint_and_guards(tmp_path: Path):
    import subprocess
    from unittest.mock import patch

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@nxs.local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "nxs"], check=True, capture_output=True)

    src_html = SAMPLE_HTML.strip() + "\n"
    (repo / "nxs-preview.html").write_text(src_html, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "nxs-preview.html"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    prod = Product(repo)
    parent = prod.create_build(src_html.encode("utf-8"), "基线构建")
    parent_bytes = parent.candidate.file.read_bytes()
    bridge = _make_bridge(repo)
    _, anchors = smb.inject_source_anchors(src_html, rel_path="index.html")
    h1_anchor = next(a["anchor"] for a in anchors if a["tag"] == "h1")
    edit_json = json.dumps({"srcAnchor": h1_anchor, "text": "已写回主仓标题", "styles": {"color": "#112233"}})

    # 1) Guard 拒绝时 fail-closed，工作区与产物均不受影响
    with patch("guard_bridge.preflight", return_value=(False, "非活跃工作区")):
        denied = json.loads(bridge.applySourceEditToWorkspace(parent.id, edit_json))
    assert denied["ok"] is False and "Guard" in denied["error"]
    assert "旧标题" in (repo / "nxs-preview.html").read_text(encoding="utf-8")

    # 2) Guard 放行后：git_3way 回写 + 生成检查点 + 同步派生不可变 kind='edit' 子版本
    with patch("guard_bridge.preflight", return_value=(True, "")):
        applied = json.loads(bridge.applySourceEditToWorkspace(parent.id, edit_json))
    assert applied["ok"] is True
    assert applied["workspaceFile"] == "nxs-preview.html"
    assert applied["method"] == "git_3way"
    assert applied["immutable"] is True
    assert Path(applied["checkpoint"]).is_file()

    ws_text = (repo / "nxs-preview.html").read_text(encoding="utf-8")
    assert "已写回主仓标题" in ws_text and "color:#112233" in ws_text
    assert "data-nxs-src" not in ws_text
    assert parent.candidate.file.read_bytes() == parent_bytes

    derived = prod.get(applied["buildId"])
    assert derived.kind == "edit" and derived.parents == (parent.id,)
    assert "已写回主仓标题" in derived.candidate.read()

    # 3) 非 Git 仓库：内容匹配走 atomic_write，手工漂移后 fail-closed 拒绝覆盖
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "index.html").write_text(src_html, encoding="utf-8")
    plain_prod = Product(plain)
    plain_parent = plain_prod.create_build(src_html.encode("utf-8"), "非Git基线")
    plain_bridge = _make_bridge(plain)
    with patch("guard_bridge.preflight", return_value=(True, "")):
        ok_plain = json.loads(plain_bridge.applySourceEditToWorkspace(plain_parent.id, edit_json))
    assert ok_plain["ok"] is True and ok_plain["method"] == "atomic_write"
    assert Path(ok_plain["checkpoint"]).is_file()
    assert "已写回主仓标题" in (plain / "index.html").read_text(encoding="utf-8")

    # 再次对旧 parent 写回时，工作区已漂移应被拒绝
    with patch("guard_bridge.preflight", return_value=(True, "")):
        drifted = json.loads(plain_bridge.applySourceEditToWorkspace(plain_parent.id, edit_json))
    assert drifted["ok"] is False and "不一致" in drifted["error"]
