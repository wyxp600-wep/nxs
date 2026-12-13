# -*- coding: utf-8 -*-
"""GUI 输入适配：把 QLineEdit 的提交变成 EditorResult，把审批变成按键。

不碰字符级编辑：GUI 用原生输入框，只有「提交一行」和「按 1/2/3」两种事件
进入 nxs 原有的阻塞点。
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field

import repl
from events import InputEvent, Segment


@dataclass
class Submitted:
    text: str
    segments: tuple[Segment, ...] = ()
    cancelled: bool = False
    eof: bool = False
    skill: str = ""


class GuiInbox:
    """GUI 与流水线之间的两条单向队列。"""

    def __init__(self) -> None:
        self.lines: queue.SimpleQueue[Submitted] = queue.SimpleQueue()
        self.choices: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.gate_open = threading.Event()
        self.pending_gate: dict | None = None
        self.step_gate: bool = True
        self._gate_note: str = ""
        self.history: list[str] = []
        self._queued: list[Submitted] = []
        self._runtime_inputs: set[queue.SimpleQueue[InputEvent]] = set()
        self._stage_steers: dict[str, list[dict]] = {}
        self._steer_seq: int = 0
        self._executing = False
        self._cancel_pending = False
        self.last_line = ""
        self.on_gate = None
        self.on_wait = None
        self._lock = threading.Lock()

    def note(self, text: str) -> None:
        """记录最后一段输出，作为审批条的上下文。"""
        text = " ".join((text or "").split())
        if text:
            self.last_line = text[-240:]

    def submit(self, text: str, segments: tuple[Segment, ...] = ()) -> None:
        text = text.strip()
        if not text:
            return
        item = Submitted(text=text, segments=segments or (Segment("text", text),))
        with self._lock:
            self.history.append(text)
            self.history = self.history[-200:]
            self._queued.append(item)
            self.lines.put(item)

    def queued(self) -> list[str]:
        with self._lock:
            return [item.text for item in self._queued]

    def busy(self) -> bool:
        with self._lock:
            return self._executing or bool(self._queued or self._runtime_inputs)

    def acquire_runtime_input(self) -> queue.SimpleQueue[InputEvent]:
        inputs: queue.SimpleQueue[InputEvent] = queue.SimpleQueue()
        with self._lock:
            self._runtime_inputs.add(inputs)
            if self._cancel_pending:
                self._cancel_pending = False
                inputs.put(InputEvent("cancel"))
        return inputs

    def release_runtime_input(self, inputs: queue.SimpleQueue[InputEvent]) -> bool:
        with self._lock:
            if inputs not in self._runtime_inputs:
                return False
            self._runtime_inputs.remove(inputs)
            return True

    def cancel(self, *, running: bool = False) -> None:
        with self._lock:
            if self._runtime_inputs:
                for inputs in self._runtime_inputs:
                    inputs.put(InputEvent("cancel"))
                return
            if running:
                self._cancel_pending = True
                return
        self.lines.put(Submitted(text="", cancelled=True))

    def steer(self, text: str) -> bool:
        """向运行中的子进程输入队列发送实时纠偏事件（Codex app-server 可直接热生效）。"""
        clean = (text or "").strip()
        if not clean:
            return False
        with self._lock:
            if not self._runtime_inputs:
                return False
            for inputs in self._runtime_inputs:
                inputs.put(InputEvent("steer", clean, (Segment("text", clean),)))
            return True

    def queue_stage_steer(self, stage_key: str, text: str) -> dict | None:
        """无损挂载定向纠偏，在对应阶段启动（或进入下一轮修复）时自动拼入 runtime_note。"""
        clean = (text or "").strip()
        if not clean:
            return None
        sk = (stage_key or "*").strip().lower() or "*"
        with self._lock:
            self._steer_seq += 1
            entry = {
                "id": f"st-{self._steer_seq}",
                "seq": self._steer_seq,
                "stage_key": sk,
                "text": clean,
                "at": time.time(),
            }
            bucket = self._stage_steers.setdefault(sk, [])
            bucket.append(entry)
            if len(bucket) > 12:
                del bucket[:-12]
            return dict(entry)

    def pop_stage_steers(self, stage_key: str) -> list[str]:
        """原子取出某阶段（含通配 '*'）挂起的纠偏文本，按提交顺序返回。"""
        sk = (stage_key or "").strip().lower()
        with self._lock:
            items: list[dict] = []
            if sk and sk in self._stage_steers:
                items.extend(self._stage_steers.pop(sk, []))
            if sk != "*" and "*" in self._stage_steers:
                items.extend(self._stage_steers.pop("*", []))
        items.sort(key=lambda item: (item.get("at", 0.0), item.get("seq", 0)))
        return [item["text"] for item in items if item.get("text")]

    def pending_steers(self) -> list[dict]:
        """返回当前尚未被消费的阶段纠偏列表（供 GUI HUD 展示与撤回）。"""
        with self._lock:
            rows = [
                dict(entry)
                for bucket in self._stage_steers.values()
                for entry in bucket
            ]
        rows.sort(key=lambda item: (item.get("at", 0.0), item.get("seq", 0)))
        return rows

    def remove_stage_steer(self, steer_id: str) -> bool:
        """按 ID 撤回一条尚未生效的阶段纠偏。"""
        target_id = (steer_id or "").strip()
        if not target_id:
            return False
        with self._lock:
            for sk in list(self._stage_steers):
                bucket = self._stage_steers[sk]
                for idx, entry in enumerate(bucket):
                    if entry.get("id") == target_id:
                        bucket.pop(idx)
                        if not bucket:
                            del self._stage_steers[sk]
                        return True
        return False

    def clear_stage_steers(self, stage_key: str | None = None) -> int:
        with self._lock:
            if stage_key is None:
                count = sum(len(bucket) for bucket in self._stage_steers.values())
                self._stage_steers.clear()
                return count
            sk = stage_key.strip().lower()
            return len(self._stage_steers.pop(sk, []))

    def eof(self) -> None:
        self.lines.put(Submitted(text="", eof=True))

    def read_line(self, timeout: float | None = None) -> Submitted:
        with self._lock:
            self._cancel_pending = False
            self._executing = False
        if self.on_wait is not None:
            self.on_wait()
        item = self.lines.get(timeout=timeout)
        if item.text:
            with self._lock:
                self._executing = True
                for index, queued in enumerate(self._queued):
                    if item is queued:
                        self._queued.pop(index)
                        break
        return item

    # ---- 审批 / 船长航点 ----
    def set_step_gate(self, enabled: bool) -> bool:
        with self._lock:
            self.step_gate = bool(enabled)
            return self.step_gate

    def open_gate(self, payload: dict) -> None:
        self.pending_gate = payload
        self._gate_note = ""
        self.gate_open.set()
        if self.on_gate is not None:
            try:
                self.on_gate(payload)
            except Exception:
                pass

    def answer(self, key: str, note: str = "") -> None:
        self._gate_note = (note or "").strip()
        self.pending_gate = None
        self.gate_open.clear()
        self.choices.put(key)

    def consume_gate_note(self) -> str:
        note = self._gate_note
        self._gate_note = ""
        return note

    def read_choice(self, timeout: float | None = None) -> str:
        return self.choices.get(timeout=timeout)

    def reset(self) -> None:
        """引擎切换后清空旧队列，保留历史。"""
        with self._lock:
            while True:
                try:
                    self.lines.get_nowait()
                except queue.Empty:
                    break
            self._queued.clear()
            self._stage_steers.clear()
            self._cancel_pending = False
            self._executing = False
        while True:
            try:
                self.choices.get_nowait()
            except queue.Empty:
                break
        self.gate_open.clear()
        self.pending_gate = None

    def close(self) -> None:
        self.eof()
        self.answer("")


INBOX = GuiInbox()


class GuiEditor(repl.LineEditor):
    """覆写唯一阻塞点：read()。其余历史/候选/草稿全部继承。"""

    continues_session = True

    def read(self, prefix: str = "❯ ", hint: str = ""):
        self.cancelled = False
        self.eof = False
        item = INBOX.read_line()
        if item.eof:
            self.eof = True
            return self._result(eof=True)
        if item.cancelled:
            self.cancelled = True
            return self._result(cancelled=True)
        self.segments = list(item.segments)
        return repl.EditorResult(text=item.text, segments=item.segments)

def choose(choices: tuple[str, ...], badge: str = "GATE // 01",
           meta: dict | None = None) -> str:
    """把 read_choice 的阻塞转成 GUI 门禁条 / 船长航点确认。返回按下的键，取消返回空串。"""
    meta = dict(meta or {})
    plan_review = "ENTER" in choices
    context = meta.get("command") or ("确认主指挥的执行计划" if plan_review else INBOX.last_line)
    high_risk = bool(meta.get("high_risk")) or any(
        word in context for word in
        ("验收", "SHA-256", "sha256", "删除", "回滚", "rm ", "Remove-Item"))
    try:
        from nexus_core.guard_engine import evaluate_command
        if evaluate_command(context).requires_signature:
            high_risk = True
    except Exception:
        pass
    if INBOX.on_gate is None:
        # 没有 GUI 消费者时 fail-closed，绝不放行。
        return ""
    payload = {
        "badge": meta.get("badge") or badge,
        "command": context or "等待确认",
        "high_risk": high_risk,
        "choices": list(choices),
        "confirm": meta.get("confirm") or ("ENTER" if plan_review else "1"),
        "kind": meta.get("kind") or ("waypoint" if plan_review else "approval"),
        "stage_key": meta.get("stage_key") or "",
        "stage_name": meta.get("stage_name") or "",
        "engine": meta.get("engine") or "",
        "summary": meta.get("summary") or "",
        "files": list(meta.get("files") or []),
        "artifact_excerpt": meta.get("artifact_excerpt") or "",
    }
    INBOX.open_gate(payload)
    return INBOX.read_choice()
