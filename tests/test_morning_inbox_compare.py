# -*- coding: utf-8 -*-
"""Tests for Step 5 (P1-5): Morning Decision Inbox, one-click decisions, and compare-sync hygiene."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

from PyQt6.QtCore import QObject, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.editor import INBOX  # noqa: E402
from gui.web_workbench import WorkbenchBridge  # noqa: E402
from nexus_core.deliveries import audit_release_hygiene  # noqa: E402
from nexus_core.product import Product  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])

PAGE_A = "<!doctype html><html><head><title>A</title></head><body><button id='go'>Go A</button></body></html>"
PAGE_B = "<!doctype html><html><head><title>B</title></head><body><button id='go'>Go B</button></body></html>"


class _FakeWeb(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.activate = MagicMock()
        self.sync_poll_rate = MagicMock()


def _make_bridge(tmp_path: Path, *, demo: bool = False):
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
            run=types.SimpleNamespace(text=lambda: "demo"),
        )),
        timeline=types.SimpleNamespace(progress=0.0, ticks=[], human=[]),
        board=types.SimpleNamespace(cards={}, _rects={}, card=lambda _id: None),
        isVisible=lambda: True,
        record_event=lambda *_a, **_kw: None,
    )
    return WorkbenchBridge(window, _FakeWeb(), demo=demo)


def _init_product(tmp_path: Path) -> Product:
    prod = Product(tmp_path)
    prod.save_blueprint(
        {
            "title": "改名工具",
            "goal": "批量重命名预览",
            "platform": "Web",
            "core": "重名冲突高亮与一键撤销",
            "excluded": "无登录弹窗",
            "milestones": "完成改名预览与撤销",
            "references": "无",
            "advantages": [
                {
                    "task": "批量改名",
                    "current": "手工逐个重命名",
                    "friction": "耗时易覆盖",
                    "comparison": "计时与撤销验证",
                }
            ],
        },
        expected=None,
    )
    return prod


def test_product_morning_inbox_aggregates_unseen_dead_ends_and_breaker(tmp_path: Path):
    prod = _init_product(tmp_path)
    b1 = prod.create_build(PAGE_A.encode("utf-8"), "版本 A", revision=1)
    b2 = prod.create_build(PAGE_B.encode("utf-8"), "版本 B", parents=(b1.id,), revision=1)
    prod.add_note(b1.id, "dead_end", "放弃弹窗确认方案：阻断高频批量操作")

    # 写入熔断文件以验证收件箱聚合挂起告警
    breaker_path = tmp_path / ".nexus" / "breaker.json"
    breaker_path.parent.mkdir(parents=True, exist_ok=True)
    breaker_path.write_text(
        json.dumps({"status": "tripped", "task_id": "T2", "reason": "连续两次验收失败"}),
        encoding="utf-8",
    )

    inbox = prod.morning_inbox()
    assert inbox["summary"]["unseen"] == 2
    assert inbox["summary"]["deadEnds"] == 1
    assert inbox["deadEnds"][0]["buildId"] == b1.id
    assert any(item["kind"] == "breaker" for item in inbox["pendingDecisions"])
    assert any(item["id"] == b2.id and item["gates"]["hard"] == "missing" for item in inbox["unseenBuilds"])

    # 标记已阅后 unseen 数量下降
    prod.mark_seen([b1.id])
    inbox2 = prod.morning_inbox()
    assert [b["id"] for b in inbox2["unseenBuilds"]] == [b2.id]


def test_bridge_morning_inbox_decisions_and_four_gate_guard(tmp_path: Path):
    prod = _init_product(tmp_path)
    b1 = prod.create_build(PAGE_A.encode("utf-8"), "候选甲", revision=1)
    bridge = _make_bridge(tmp_path, demo=False)
    INBOX.reset()
    try:
        # 1) product_summary 携带 inboxSummary
        summary = bridge.product_summary()
        assert summary["inboxSummary"]["unseen"] == 1

        # 2) 未通过四层验收时，adopt_stable 严守 Product.confirm 硬门禁，降级记为保留候选而非强行定稿
        res_adopt = json.loads(bridge.resolveBuildDecision(b1.id, "adopt_stable", ""))
        assert res_adopt["ok"] is False
        assert res_adopt["adopted"] is False
        assert "四层验收" in res_adopt["error"]
        assert prod.stable_id() is None

        # 3) blend_with_stable 返回可直接填入输入框的融合指令，并标记已阅
        res_blend = json.loads(bridge.resolveBuildDecision(b1.id, "blend_with_stable", "保留紧凑排版"))
        assert res_blend["ok"] is True
        assert b1.id in res_blend["prompt"]
        assert "保留紧凑排版" in res_blend["prompt"]

        # 4) reject 记入反例笔记
        res_rej = json.loads(bridge.resolveBuildDecision(b1.id, "reject", "对比度偏低"))
        assert res_rej["ok"] is True
        assert any(n["kind"] == "reject" and "对比度偏低" in n["body"] for n in prod.notes(b1.id))

        # 5) demo 模式收件箱与定稿闭环
        demo_bridge = _make_bridge(tmp_path, demo=True)
        demo_inbox = json.loads(demo_bridge.morningInbox())
        assert demo_inbox["summary"]["unseen"] == 1
        assert demo_bridge.markBuildSeen("*") is True
        assert json.loads(demo_bridge.morningInbox())["summary"]["unseen"] == 0
        demo_adopt = json.loads(demo_bridge.resolveBuildDecision("demo-v2", "adopt_stable", ""))
        assert demo_adopt["ok"] is True and demo_adopt["adopted"] is True
    finally:
        INBOX.reset()


def test_compare_sync_bridge_is_blocked_by_release_hygiene_audit(tmp_path: Path):
    bridge = _make_bridge(tmp_path, demo=True)
    injected = bridge._inject_editor(PAGE_A)
    assert 'data-nxs-dev-bridge="compare-sync"' in injected
    assert "nxs-sync-event" in injected
    assert "nxs-sync-replay" in injected

    # 安全硬约束：Release 卫生扫描必须 100% 拦截包含开发编辑/同步桥的 HTML
    hygiene = audit_release_hygiene(injected)
    assert hygiene["clean"] is False
    assert any("开发桥" in finding for finding in hygiene["findings"])
    assert audit_release_hygiene(PAGE_A)["clean"] is True
