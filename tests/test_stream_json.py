# -*- coding: utf-8 -*-
"""stream-json 适配器：真实 CLI 采样 + stream_run 端到端透传。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import nxs
from stream_json import adapter_for


class AgyAdapterTests(unittest.TestCase):
    def test_incremental_deltas_and_result(self) -> None:
        adapter = adapter_for("agy")
        chunks = []
        for event in (
            {"event": "step_update",
             "step_update": {"step_index": 0, "state": "DONE",
                             "step_type": "user_input"}},
            {"event": "step_update",
             "step_update": {"step_index": 2, "state": "ACTIVE",
                             "step_type": "agent_response", "text_delta": "OK"}},
            {"event": "step_update",
             "step_update": {"step_index": 2, "state": "DONE",
                             "step_type": "agent_response", "text_delta": "\n"}},
            {"event": "result",
             "result": {"status": "SUCCESS", "response": "OK\n"}},
        ):
            chunks.extend(adapter.feed(json.dumps(event)))
        deltas = [chunk.text for chunk in chunks if chunk.kind == "delta"]
        self.assertEqual(deltas, ["OK", "\n"])
        self.assertEqual(adapter.final_text, "OK\n")
        self.assertEqual(adapter.error, "")
        self.assertEqual([chunk.kind for chunk in chunks if chunk.kind == "final"],
                         ["final"])

    def test_tool_active_is_emitted_once(self) -> None:
        adapter = adapter_for("agy")
        events = [
            {"event": "step_update",
             "step_update": {"step_index": 3, "state": "ACTIVE", "step_type": "tool",
                             "tool_name": "run_command",
                             "tool_info": {"parameters": {"CommandLine": "ls -la"}}}},
            {"event": "step_update",
             "step_update": {"step_index": 3, "state": "DONE", "step_type": "tool",
                             "tool_name": "run_command", "duration_seconds": 0.6}},
        ]
        chunks = []
        for event in events:
            chunks.extend(adapter.feed(json.dumps(event)))
        tools = [chunk for chunk in chunks if chunk.kind == "tool"]
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0].tool, "run_command")
        self.assertIn("ls -la", tools[0].detail)

    def test_failed_result_marks_error(self) -> None:
        adapter = adapter_for("agy")
        chunks = adapter.feed(json.dumps(
            {"event": "result", "result": {"status": "FAILED", "response": "boom"}}))
        self.assertTrue(any(chunk.kind == "error" for chunk in chunks))
        self.assertEqual(adapter.error, "boom")


class ClaudeAdapterTests(unittest.TestCase):
    def test_partial_deltas_not_duplicated_by_assistant_message(self) -> None:
        adapter = adapter_for("claude")
        chunks = []
        for event in (
            {"type": "stream_event",
             "event": {"type": "content_block_delta",
                       "delta": {"type": "text_delta", "text": "你"}}},
            {"type": "stream_event",
             "event": {"type": "content_block_delta",
                       "delta": {"type": "text_delta", "text": "好"}}},
            {"type": "assistant",
             "message": {"content": [{"type": "text", "text": "你好"}]}},
            {"type": "result", "subtype": "success", "result": "你好"},
        ):
            chunks.extend(adapter.feed(json.dumps(event)))
        self.assertEqual([chunk.text for chunk in chunks if chunk.kind == "delta"],
                         ["你", "好"])
        self.assertEqual(adapter.final_text, "你好")

    def test_tool_use_start(self) -> None:
        adapter = adapter_for("claude")
        chunks = adapter.feed(json.dumps(
            {"type": "stream_event",
             "event": {"type": "content_block_start",
                       "content_block": {"type": "tool_use", "name": "Bash",
                                         "input": {}}}}))
        self.assertEqual(chunks[0].kind, "tool")
        self.assertEqual(chunks[0].tool, "Bash")

    def test_error_result(self) -> None:
        adapter = adapter_for("claude")
        chunks = adapter.feed(json.dumps(
            {"type": "result", "subtype": "error_during_execution",
             "is_error": True, "result": "额度不足"}))
        self.assertEqual(chunks[0].kind, "error")
        self.assertEqual(adapter.error, "额度不足")


class GeminiAdapterTests(unittest.TestCase):
    def test_user_message_is_ignored(self) -> None:
        adapter = adapter_for("gemini")
        chunks = adapter.feed(json.dumps(
            {"type": "message", "role": "user", "content": "原样回显的任务书"}))
        self.assertEqual(chunks, [])

    def test_assistant_delta_and_result(self) -> None:
        adapter = adapter_for("gemini")
        chunks = []
        for event in (
            {"type": "message", "role": "assistant", "content": "你", "delta": True},
            {"type": "message", "role": "assistant", "content": "好", "delta": True},
            {"type": "result", "status": "success", "content": "你好"},
        ):
            chunks.extend(adapter.feed(json.dumps(event)))
        self.assertEqual([chunk.text for chunk in chunks if chunk.kind == "delta"],
                         ["你", "好"])
        self.assertEqual(adapter.final_text, "你好")


class AdapterFactoryTests(unittest.TestCase):
    def test_unknown_engine_keeps_plain_path(self) -> None:
        self.assertIsNone(adapter_for("codex"))
        self.assertIsNone(adapter_for(""))
        self.assertIsNotNone(adapter_for("agy"))

    def test_non_json_lines_are_ignored(self) -> None:
        adapter = adapter_for("agy")
        self.assertEqual(adapter.feed("warning: something"), [])
        self.assertEqual(adapter.feed("not json {"), [])


class StreamRunIntegrationTests(unittest.TestCase):
    """真正走一遍 stream_run：子进程输出 NDJSON，后端应透传正文与工具进度。"""

    def _run(self, events: list[dict]) -> tuple[int, str, str, str]:
        script = (
            "import json, sys\n"
            "for event in " + repr(events) + ":\n"
            "    print(json.dumps(event), flush=True)\n"
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        out = io.StringIO()
        with (root / "run.log").open("w", encoding="utf-8") as log:
            with redirect_stdout(out):
                rc, text, timed = nxs.stream_run(
                    [sys.executable, "-c", script], root, 30, "",
                    log, label="测试", engine="agy", manage_input=False,
                    collect_input=False)
        self.assertFalse(timed)
        run_log = (root / "run.log").read_text(encoding="utf-8")
        stream = (root / "stream.jsonl").read_text(encoding="utf-8") \
            if (root / "stream.jsonl").is_file() else ""
        return rc, text, run_log, stream

    def test_deltas_become_full_text(self) -> None:
        rc, text, run_log, stream = self._run([
            {"event": "step_update",
             "step_update": {"step_index": 1, "state": "ACTIVE",
                             "step_type": "agent_response", "text_delta": "第一行\n"}},
            {"event": "step_update",
             "step_update": {"step_index": 2, "state": "ACTIVE",
                             "step_type": "agent_response", "text_delta": "第二行"}},
            {"event": "result", "result": {"status": "SUCCESS",
                                           "response": "第一行\n第二行"}},
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(text, "第一行\n第二行")
        self.assertIn("第一行\n第二行", run_log)
        self.assertIn('"step_update"', stream)

    def test_failed_result_sets_nonzero_exit(self) -> None:
        rc, text, run_log, _stream = self._run([
            {"event": "result", "result": {"status": "FAILED", "response": "失败原因"}},
        ])
        self.assertNotEqual(rc, 0)
        self.assertIn("失败原因", text)
        self.assertIn("失败原因", run_log)


if __name__ == "__main__":
    unittest.main()
