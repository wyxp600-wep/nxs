from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

import nxs
import ui
from events import CommandEvent, InputEvent, OutputEvent, Segment


class FakeStream(io.StringIO):
    def __init__(self, tty: bool = False, encoding: str | None = "utf-8"):
        super().__init__()
        self.tty = tty
        self._encoding = encoding

    @property
    def encoding(self) -> str | None:
        return self._encoding

    def isatty(self) -> bool:
        return self.tty


class EventShapeTests(unittest.TestCase):
    def test_dataclasses_are_frozen_with_planned_defaults(self) -> None:
        output = OutputEvent("line")
        self.assertEqual((output.text, output.color, output.block_id, output.raw_lines),
                         ("", "", None, ()))
        self.assertEqual(InputEvent("key").segments, ())
        self.assertEqual(CommandEvent("quit").value, "")
        segment = Segment("text", "hello", payload={"source": "keyboard"}, label="输入")
        self.assertEqual(segment.payload, {"source": "keyboard"})
        with self.assertRaises(FrozenInstanceError):
            output.text = "changed"


class LineFilterEventTests(unittest.TestCase):
    def test_order_and_filtered_raw_retention(self) -> None:
        nxs.apply_theme_colors()
        filt = nxs.LineFilter(compact=True, verbose=False)
        self.assertEqual(filt.feed("failed to load skill demo\n"), [])

        events = filt.feed("## Heading\n")
        self.assertEqual([event.kind for event in events], ["block", "line"])
        self.assertEqual(events[0].raw_lines, ("failed to load skill demo\n",))
        self.assertEqual(events[1].text, "## Heading")

        body = filt.feed("first body line\n")
        self.assertEqual([event.kind for event in body], ["line"])
        self.assertEqual(filt.feed("hidden one\n"), [])
        self.assertEqual(filt.feed("hidden two\n"), [])

        tail = filt.flush()
        self.assertEqual([event.kind for event in tail], ["block"])
        self.assertEqual(tail[0].raw_lines, ("hidden one\n", "hidden two\n"))
        self.assertIn("2 行正文", tail[0].text)

    def test_blank_filtered_lines_are_retained_without_new_output(self) -> None:
        filt = nxs.LineFilter(compact=False, verbose=False)
        self.assertEqual(filt.feed("\n"), [])
        visible = filt.feed("visible\n")
        self.assertEqual([event.kind for event in visible], ["line"])
        blocks = [event for event in filt.flush() if event.kind == "block"]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "")
        self.assertEqual(blocks[0].raw_lines, ("\n",))

    def test_verbose_noise_is_visible_not_filtered(self) -> None:
        filt = nxs.LineFilter(compact=True, verbose=True)
        events = filt.feed("failed to load skill demo\n")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "line")
        self.assertEqual(events[0].raw_lines, ())


class StreamEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stream = FakeStream(tty=False)
        ui.configure(windows_ansi=True, stream=self.stream,
                     env={"TERM": "xterm-256color"})
        nxs.apply_theme_colors()

    def _run(self, script: str, timeout: int = 5, **kwargs):
        log = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(nxs.sys, "stdout", self.stream):
            result = nxs.stream_run(
                [sys.executable, "-u", "-c", script], Path(tmp), timeout, "",
                log, prefix="", **kwargs,
            )
        return result, log.getvalue()

    def test_raw_log_precedes_events_and_sentinel_is_last(self) -> None:
        script = (
            "print('failed to load skill phase1', flush=True)\n"
            "print('## Heading', flush=True)\n"
            "print('body', flush=True)\n"
            "print('hidden one', flush=True)\n"
            "print('hidden two', flush=True)\n"
        )
        events: list[OutputEvent] = []
        write_counts: list[int] = []

        class ObservingLog(io.StringIO):
            def write(self, value: str) -> int:
                write_counts.append(len(events))
                return super().write(value)

        log = ObservingLog()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(nxs.sys, "stdout", self.stream):
            rc, text, timed_out = nxs.stream_run(
                [sys.executable, "-u", "-c", script], Path(tmp), 5, "",
                log, prefix="", compact=True, events=events,
            )

        self.assertEqual((rc, timed_out), (0, False))
        self.assertEqual(log.getvalue(), text)
        self.assertEqual(len(write_counts), 5)
        for index, event_count in enumerate(write_counts):
            self.assertLess(event_count, index + 1)
        self.assertEqual(events[-1], OutputEvent("sentinel"))
        self.assertEqual(sum(event.kind == "sentinel" for event in events), 1)
        self.assertEqual([event.kind for event in events[:-1]],
                         ["block", "line", "line", "block"])
        retained = [raw for event in events if event.kind == "block"
                    for raw in event.raw_lines]
        self.assertEqual(retained, [
            "failed to load skill phase1\n", "hidden one\n", "hidden two\n",
        ])

    def test_prompt_echo_filter_keeps_complete_raw_lines(self) -> None:
        script = (
            "print('user', flush=True)\n"
            "print('PROMPT LINE', flush=True)\n"
            "print('', flush=True)\n"
            "print('answer', flush=True)\n"
        )
        events: list[OutputEvent] = []
        (rc, text, timed_out), logged = self._run(
            script, prompt_text="PROMPT LINE\n", events=events,
        )
        self.assertEqual((rc, timed_out), (0, False))
        self.assertEqual(logged, text)
        blocks = [event for event in events if event.kind == "block"]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].raw_lines, ("PROMPT LINE\n", "\n"))
        self.assertNotIn("PROMPT LINE", self.stream.getvalue())

    def test_timeout_keeps_return_contract_and_kills_child(self) -> None:
        events: list[OutputEvent] = []
        (rc, text, timed_out), logged = self._run(
            "import time; time.sleep(5)", timeout=1, events=events,
        )
        self.assertNotEqual(rc, 0)
        self.assertTrue(timed_out)
        self.assertEqual(logged, text)
        self.assertEqual(events[-1].kind, "sentinel")
        self.assertTrue(any("超时 1s" in event.text for event in events))

    def test_plain_and_non_tty_keep_append_only_bytes(self) -> None:
        script = "print('alpha', flush=True); print('beta', flush=True)"
        expected_text = "alpha\nbeta\n"
        for theme, tty in (("mono", True), ("editorial", False)):
            with self.subTest(theme=theme, tty=tty):
                stream = FakeStream(tty=tty)
                env = {"WT_SESSION": "abc", "TERM": "xterm"}
                if theme == "mono":
                    env["NXS_PLAIN"] = "1"
                ui.configure(theme, windows_ansi=True, stream=stream, env=env)
                nxs.apply_theme_colors()
                log = io.StringIO()
                with tempfile.TemporaryDirectory() as tmp, \
                        mock.patch.object(nxs.sys, "stdout", stream):
                    rc, text, timed_out = nxs.stream_run(
                        [sys.executable, "-u", "-c", script], Path(tmp), 5, "",
                        log, prefix="", compact=False,
                    )
                self.assertEqual((rc, text, timed_out), (0, expected_text, False))
                self.assertEqual(log.getvalue(), expected_text)
                self.assertEqual(stream.getvalue(), expected_text)
                self.assertNotIn("\x1b", stream.getvalue())

    def test_child_command_shape_is_unchanged(self) -> None:
        real_popen = subprocess.Popen
        cmd = [sys.executable, "-u", "-c", "print('shape')"]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(nxs.sys, "stdout", self.stream), \
                mock.patch.object(nxs.subprocess, "Popen", wraps=real_popen) as popen:
            nxs.stream_run(cmd, Path(tmp), 5, "", io.StringIO(), prefix="")
        self.assertEqual(popen.call_args.args[0], cmd)
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs["cwd"], str(Path(tmp)))
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")
        self.assertEqual(kwargs["bufsize"], 1)


if __name__ == "__main__":
    unittest.main()
