# -*- coding: utf-8 -*-
"""Tests for Step 6 (P1-6): Hybrid Set-of-Marks operator, pixel_blind guard, stall hints, and UI settle wait."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus_core import independent_review as ir
from nexus_core.web_validation import wait_ui_settled


def test_adaptive_step_limit_bounds():
    assert ir._adaptive_step_limit({"actions": [{"op": "click", "target": "#a"}]}) == 20
    assert ir._adaptive_step_limit({"actions": [{"op": "click", "target": "#a"}] * 8}) == 24
    assert ir._adaptive_step_limit({"actions": [{"op": "click", "target": "#a"}] * 30}) == 32


class _FakeMouse:
    def __init__(self, page):
        self.page = page
        self.clicks: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))
        self.page.on_click(x, y)

    def wheel(self, _dx: int, _dy: int) -> None:
        pass


class _FakeKeyboard:
    def __init__(self):
        self.typed: list[str] = []
        self.pressed: list[str] = []

    def insert_text(self, text: str) -> None:
        self.typed.append(text)

    def press(self, key: str) -> None:
        self.pressed.append(key)


class _FakePage:
    def __init__(self, *, dynamic_frames: bool = True):
        self.mouse = _FakeMouse(self)
        self.keyboard = _FakeKeyboard()
        self.clicks_count = 0
        self.dynamic_frames = dynamic_frames
        self.dom_mutated = False
        self.eval_calls = 0

    def goto(self, _url: str, timeout: int = 12000) -> None:
        pass

    def on_click(self, x: int, y: int) -> None:
        if 80 <= x <= 180 and 40 <= y <= 80:
            self.clicks_count += 1

    def screenshot(self, timeout: int = 5000) -> bytes:
        tag = f"CLICKED-{self.clicks_count}" if self.dynamic_frames else "STATIC-FRAME"
        return b"\x89PNG\r\n\x1a\n" + tag.encode("ascii")

    def evaluate(self, script: str, arg=None):
        self.eval_calls += 1
        if "getAnimations" in script:
            return 0
        if "querySelectorAll" in script:
            return [
                {
                    "mark": 1,
                    "role": "button",
                    "label": "执行改名",
                    "bbox": {"x": 100, "y": 40, "w": 60, "h": 30},
                    "cx": 130,
                    "cy": 55,
                }
            ]
        return None

    def wait_for_timeout(self, _ms: int) -> None:
        pass


class _FakeContext:
    def __init__(self, page: _FakePage):
        self.page = page

    def route(self, _pattern, _handler):
        pass

    def new_page(self):
        return self.page

    def close(self):
        pass


class _FakeBrowser:
    def __init__(self, page: _FakePage):
        self.page = page

    def new_context(self, **_kwargs):
        return _FakeContext(self.page)

    def close(self):
        pass


class _FakePlaywrightCM:
    def __init__(self, page: _FakePage):
        self.page = page

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass


def _sample_plan() -> dict:
    return {
        "schema": 1,
        "task": "点击执行改名按钮",
        "viewport": {"width": 800, "height": 600},
        "actions": [
            {"op": "click", "target": "#run"},
            {"op": "text", "target": "#status", "value": "完成"},
        ],
        "repeats": 1,
    }


def test_wait_ui_settled_returns_settled_metadata():
    page = _FakePage()
    res = wait_ui_settled(page, max_ms=500)
    assert res["settled"] is True
    assert res["pending_animations"] == 0
    assert res["elapsed_ms"] >= 0.0


def test_hybrid_mode_supports_click_mark_and_records_audit_fields(tmp_path: Path):
    page = _FakePage(dynamic_frames=True)
    record: dict = {}
    prompts: list[str] = []
    answers = iter([
        json.dumps({"op": "click_mark", "mark": 1}),
        json.dumps({"op": "done"}),
    ])

    def fake_invoke(_runtime, role, content, _task):
        assert role == "operator"
        prompts.append(content[0]["text"])
        return next(answers), {"id": "op-hybrid"}

    with (
        patch("playwright.sync_api.sync_playwright", return_value=_FakePlaywrightCM(page)),
        patch.object(ir, "_browser", return_value=_FakeBrowser(page)),
        patch.object(ir, "invoke", side_effect=fake_invoke),
        patch.object(ir, "_action"),
        patch.object(ir, "_annotate_screenshot_offscreen", side_effect=lambda png, _m, **_kw: png + b"MARKS"),
    ):
        ir.operate(None, "task-1", b"<!doctype html><html><body></body></html>", _sample_plan(), tmp_path, record, experienced=True)

    assert page.mouse.clicks == [(130, 55)]
    assert page.clicks_count == 1
    assert record["mode"] == "hybrid"
    assert record["max_steps"] == 20
    assert record["stalled_steps"] == 0
    assert record["settled_waits"] == 1
    assert "执行改名" in prompts[0]
    assert "click_mark" in prompts[0]
    assert (tmp_path / "operator-0-marks.png").read_bytes().endswith(b"MARKS")


def test_pixel_blind_mode_forbids_click_mark_and_injects_stall_hint(tmp_path: Path):
    # 1) pixel_blind 严禁使用 click_mark（保持零先验纯像素黑盒红线）
    page_reject = _FakePage(dynamic_frames=True)
    with (
        patch("playwright.sync_api.sync_playwright", return_value=_FakePlaywrightCM(page_reject)),
        patch.object(ir, "_browser", return_value=_FakeBrowser(page_reject)),
        patch.object(ir, "invoke", return_value=(json.dumps({"op": "click_mark", "mark": 1}), {"id": "op-blind"})),
        patch.object(ir, "_action"),
    ):
        with pytest.raises(ValueError, match="禁止使用 click_mark"):
            ir.operate(None, "task-2", b"<!doctype html><html><body></body></html>", _sample_plan(), tmp_path, {}, experienced=False)

    # 2) 连续 2 步画面无变化 → 第 3 步自动注入卡死提示并记录 stalled_steps
    page_stall = _FakePage(dynamic_frames=False)
    prompts: list[str] = []
    answers = iter([
        json.dumps({"op": "click", "x": 10, "y": 10}),
        json.dumps({"op": "click", "x": 12, "y": 12}),
        json.dumps({"op": "click", "x": 130, "y": 55}),
        json.dumps({"op": "done"}),
    ])

    def fake_invoke(_runtime, _role, content, _task):
        prompts.append(content[0]["text"])
        return next(answers), {"id": "op-blind"}

    record: dict = {}
    out_dir = tmp_path / "stall"
    out_dir.mkdir()
    with (
        patch("playwright.sync_api.sync_playwright", return_value=_FakePlaywrightCM(page_stall)),
        patch.object(ir, "_browser", return_value=_FakeBrowser(page_stall)),
        patch.object(ir, "invoke", side_effect=fake_invoke),
        patch.object(ir, "_action"),
    ):
        ir.operate(None, "task-3", b"<!doctype html><html><body></body></html>", _sample_plan(), out_dir, record, experienced=False)

    assert record["mode"] == "pixel_blind"
    assert record["stalled_steps"] >= 2
    assert "前两步操作后画面无变化" not in prompts[0]
    assert "前两步操作后画面无变化" not in prompts[1]
    assert "前两步操作后画面无变化" in prompts[2]
    assert "可交互元素清单" not in prompts[0]
    assert not (out_dir / "operator-0-marks.png").exists()
