# -*- coding: utf-8 -*-
"""Tests for Step 3 (P0-3): incremental state delta streaming, log cursors, and on-demand reference images."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import base64  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

from PyQt6.QtCore import QObject, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.editor import INBOX  # noqa: E402
from gui.web_workbench import WorkbenchBridge  # noqa: E402
from nexus_core.product import Product  # noqa: E402

if QApplication.instance() is None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
APP = QApplication.instance() or QApplication([sys.argv[0]])


def _fake_png(size: int = 80_000) -> bytes:
    """Build a valid-header PNG byte payload large enough to verify zero-inline delta savings."""
    header = b"\x89PNG\r\n\x1a\n"
    return header + (b"NXSPAYLOAD" * ((size // 10) + 1))[: max(16, size - len(header))]


class _FakeWeb(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.activate = MagicMock()
        self.sync_poll_rate = MagicMock()


def _make_bridge(tmp_path: Path, *, demo: bool = False):
    def make_card(key: str, index: int, status: str, engine: str, rows=None):
        return types.SimpleNamespace(
            view=types.SimpleNamespace(
                status=status,
                engine=engine,
                index=index,
                name=key,
                sub=key.upper(),
                baton=status == "running",
                elapsed=1.2 if status == "running" else 0.0,
                attempt=1,
                stamp="",
                error="",
            ),
            _content_rows=list(rows or []),
            stream=types.SimpleNamespace(toPlainText=lambda: ""),
        )

    cards = {
        "strategist": make_card("strategist", 1, "done", "agy", ["brief ok"]),
        "commander": make_card("commander", 2, "done", "claude", ["plan ok"]),
        "worker": make_card("worker", 3, "running", "codex", []),
    }
    status_box = {"text": "执行中"}
    status_left = types.SimpleNamespace(
        text=lambda: status_box["text"],
        setText=lambda val: status_box.__setitem__("text", val),
    )
    window = types.SimpleNamespace(
        cwd=tmp_path,
        engine_cwd=tmp_path,
        _running=True,
        _pending=0,
        _stage_index=2,
        _pending_run_id="20261213-140000-000001-delta",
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
        lanes=types.SimpleNamespace(cards=cards),
        status_left=status_left,
        title=types.SimpleNamespace(capsule=types.SimpleNamespace(
            busy=types.SimpleNamespace(isHidden=lambda: True),
            run=types.SimpleNamespace(text=lambda: "demo-run"),
        )),
        timeline=types.SimpleNamespace(progress=0.4, ticks=[], human=[]),
        isVisible=lambda: True,
        board=types.SimpleNamespace(cards={}, _rects={}),
    )
    web = _FakeWeb()
    bridge = WorkbenchBridge(window, web, demo=demo)
    full_events: list[str] = []
    delta_events: list[str] = []
    bridge.updated.connect(full_events.append)
    bridge.deltaUpdated.connect(delta_events.append)
    return bridge, window, status_box, full_events, delta_events


def test_reference_image_is_excluded_from_state_and_fetched_on_demand(tmp_path: Path):
    product = Product(tmp_path)
    png_bytes = _fake_png(96_000)
    asset_id = product.add_reference(png_bytes, "大尺寸参考图")

    bridge, _, _, full_events, _ = _make_bridge(tmp_path)
    INBOX.reset()
    try:
        bridge.ready()
        assert len(full_events) == 1
        snap = json.loads(full_events[0])
        assert snap["rev"] == 1
        # 状态包中绝不内联大 PNG Base64
        assert "data:image/png;base64," not in full_events[0]
        assert len(full_events[0].encode("utf-8")) < 8192

        ref_cards = [c for c in snap["product"]["cards"] if c.get("kind") == "reference"]
        assert len(ref_cards) == 1
        assert ref_cards[0]["id"] == asset_id
        assert ref_cards[0]["image"] == ""
        assert ref_cards[0]["imageRef"] == asset_id
        assert len(ref_cards[0]["imageHash"]) == 64

        # 按需拉取槽位返回完整 Data URI 且字节与原图一致
        uri = bridge.referenceAssetData(asset_id)
        assert uri.startswith("data:image/png;base64,")
        decoded = base64.b64decode(uri.split(",", 1)[1])
        assert decoded == png_bytes
        assert bridge.referenceAssetData("nonexistent-id") == ""
    finally:
        INBOX.reset()


def test_demo_reference_image_uses_on_demand_ref_and_cleans_up_on_delete(tmp_path: Path):
    bridge, _, _, full_events, delta_events = _make_bridge(tmp_path, demo=True)
    bridge.ready()
    card_id = bridge.addReferenceImage()
    assert card_id
    assert len(delta_events) == 1
    delta = json.loads(delta_events[-1])
    ref_cards = [c for c in delta["patch"]["product"]["cards"] if c["id"] == card_id]
    assert len(ref_cards) == 1
    assert ref_cards[0]["image"] == ""
    assert ref_cards[0]["imageRef"] == card_id
    assert bridge.referenceAssetData(card_id).startswith("data:image/svg+xml;base64,")

    bridge.deleteCanvasCard(card_id, "reference")
    assert bridge.referenceAssetData(card_id) == ""


def test_dirty_section_delta_and_single_line_log_cursor_stays_under_4kib(tmp_path: Path):
    product = Product(tmp_path)
    product.add_reference(_fake_png(120_000), "参考视觉")

    bridge, window, status_box, full_events, delta_events = _make_bridge(tmp_path)
    worker_rows = window.lanes.cards["worker"]._content_rows
    for i in range(50):
        worker_rows.append(f"history-line-{i:03d}: " + ("x" * 180))

    INBOX.reset()
    try:
        # 1) 首次 ready() 推送全量快照
        bridge.ready()
        assert len(full_events) == 1
        assert len(delta_events) == 0

        # 2) 无变更时零 IPC、零发射
        bridge.publish()
        assert len(full_events) == 1
        assert len(delta_events) == 0

        # 3) 仅追加 1 行日志：增量包只带 logDeltas (+ 轻量 stagesMeta)，体积远小于 4 KiB，不含旧日志与参考图
        new_line = "→ pytest tests/test_workbench_delta.py passed"
        worker_rows.append(new_line)
        bridge.publish()
        assert len(full_events) == 1
        assert len(delta_events) == 1

        raw_delta = delta_events[-1]
        assert len(raw_delta.encode("utf-8")) < 4096
        assert "history-line-000" not in raw_delta
        assert "data:image/png" not in raw_delta

        delta = json.loads(raw_delta)
        assert delta["baseRev"] == 1 and delta["rev"] == 2
        assert "product" not in delta["patch"]
        assert "timeline" not in delta["patch"]
        assert "queue" not in delta["patch"]
        assert "dag" not in delta["patch"]
        assert "chrome" not in delta["patch"]
        assert delta["logDeltas"]["worker"] == {
            "from": 50,
            "total": 51,
            "reset": False,
            "lines": [new_line],
        }

        # 4) 仅更新状态栏文案：只推 chrome 分片，不带 stagesMeta / logDeltas
        status_box["text"] = "等待验收"
        bridge.publish()
        assert len(delta_events) == 2
        d2 = json.loads(delta_events[-1])
        assert d2["baseRev"] == 2 and d2["rev"] == 3
        assert set(d2["patch"].keys()) == {"chrome"}
        assert "logDeltas" not in d2
        assert d2["patch"]["chrome"]["status"] == "等待验收"
    finally:
        INBOX.reset()


def test_log_reset_project_switch_and_request_full_sync(tmp_path: Path):
    bridge, window, _, full_events, delta_events = _make_bridge(tmp_path)
    worker_rows = window.lanes.cards["worker"]._content_rows
    worker_rows.extend(["line-a", "line-b", "line-c"])

    INBOX.reset()
    try:
        bridge.ready()
        assert len(full_events) == 1

        # 1) 日志被替换/缩短触发 reset=True
        worker_rows[:] = ["fresh-start-1"]
        bridge.publish()
        assert len(delta_events) == 1
        d_reset = json.loads(delta_events[-1])
        assert d_reset["logDeltas"]["worker"]["reset"] is True
        assert d_reset["logDeltas"]["worker"]["lines"] == ["fresh-start-1"]
        assert d_reset["logDeltas"]["worker"]["total"] == 1

        # 2) 前端失步时调用 requestFullSync() 强制推送完整快照
        bridge.requestFullSync()
        assert len(full_events) == 2
        synced = json.loads(full_events[-1])
        assert synced["rev"] == d_reset["rev"] + 1
        assert synced["stages"][2]["log"] == "fresh-start-1"

        # 3) 切换项目目录时自动切回全量快照，避免跨项目残留状态
        other = tmp_path / "other_proj"
        other.mkdir()
        window.cwd = other
        window.engine_cwd = other
        bridge.publish()
        assert len(full_events) == 3
        switched = json.loads(full_events[-1])
        assert switched["project"] == "other_proj"
        assert switched["rev"] == synced["rev"] + 1
    finally:
        INBOX.reset()


def test_dag_progress_summary_and_single_card_retry_bridge(tmp_path: Path):
    from nexus_core.dag_engine import TaskCard

    bridge, window, _, _, _ = _make_bridge(tmp_path)
    window._board = True
    c1 = TaskCard(id="T1", title="上游", goal="g1", status="done")
    c2 = TaskCard(id="T2", title="并发A", goal="g2", status="running")
    c3 = TaskCard(id="T3", title="失败卡", goal="g3", status="failed", detail="单测报错")
    window.board.cards = {"T1": c1, "T2": c2, "T3": c3}
    window.board.card = lambda cid: window.board.cards.get(cid)
    submitted: list[str] = []
    window._submit = lambda text: (submitted.append(text), True)[1]

    snap = bridge.snapshot()
    prog = snap["dagProgress"]
    assert prog["total"] == 3 and prog["done"] == 1 and prog["running"] == 1 and prog["failed"] == 1
    assert prog["activeTitles"] == ["并发A"]

    detail_fail = json.loads(bridge.dagDetails("T3"))
    assert detail_fail["rawStatus"] == "failed" and detail_fail["canRetry"] is True
    detail_done = json.loads(bridge.dagDetails("T1"))
    assert detail_done["rawStatus"] == "done" and detail_done["canRetry"] is False

    assert bridge.retryDagCard("T3", "  补全空值检查 \n 重跑 ") is True
    assert submitted == ["/dag --retry=T3 补全空值检查 重跑"]
    assert bridge.retryDagCard("T3 bad", "x") is False

    # 查看模式下禁止重跑
    window.engine_cwd = tmp_path / "other"
    assert json.loads(bridge.dagDetails("T3"))["canRetry"] is False
    assert bridge.retryDagCard("T3", "hint") is False

    # 前端契约断言
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "workbench.js").read_text(encoding="utf-8")
    assert 'id="dag-progress"' in html and 'id="dag-retry-btn"' in html
    assert "state.dagProgress" in js and "backend.retryDagCard(" in js
    assert snap["dagPrimaryModes"] == ["auto", "race"]
    assert "renderDagModeOptions" in js and "高级协作模式" in js and "const dagMode = get('dag-mode');" in js
