"""Tests for the lightweight repl.RuntimeInputBuffer contract used by nxs._stream_run."""
from __future__ import annotations

import unittest

import repl
from events import InputEvent, Segment


class RuntimeInputBufferTests(unittest.TestCase):
    def test_text_paste_backspace_and_enter_submit(self) -> None:
        buf = repl.RuntimeInputBuffer()
        self.assertTrue(buf.feed(InputEvent("text", "abc")))
        self.assertTrue(buf.feed(InputEvent("key", "BACKSPACE")))
        self.assertTrue(buf.feed(InputEvent("paste", "", (Segment("text", "def"),))))
        self.assertEqual(repl.serialize_segments(buf.draft_segments()), "abdef")

        self.assertTrue(buf.feed(InputEvent("key", "ENTER")))
        self.assertEqual(buf.draft_segments(), ())
        submissions = buf.take_submissions()
        self.assertEqual(len(submissions), 1)
        self.assertEqual(repl.serialize_segments(submissions[0]), "abdef")
        self.assertEqual(buf.take_submissions(), [])

    def test_alt_enter_appends_to_steering_without_submitting(self) -> None:
        buf = repl.RuntimeInputBuffer()
        steering: list[Segment] = []
        buf.steering = steering

        buf.feed(InputEvent("text", "先改接口"))
        self.assertTrue(buf.feed(InputEvent("key", "ALT_ENTER")))
        self.assertEqual(buf.draft_segments(), ())
        self.assertEqual(buf.take_submissions(), [])
        self.assertEqual(repl.serialize_segments(steering), "先改接口")

        buf.feed(InputEvent("text", "再补测试"))
        self.assertTrue(buf.feed(InputEvent("key", "ALT_ENTER")))
        self.assertEqual(repl.serialize_segments(steering), "先改接口\n再补测试")

    def test_cancel_and_clear_draft(self) -> None:
        buf = repl.RuntimeInputBuffer()
        buf.feed(InputEvent("text", "pending"))
        buf.feed(InputEvent("key", "ENTER"))
        buf.feed(InputEvent("text", "draft"))

        buf.cancel(discard=False)
        self.assertTrue(buf.cancelled)
        self.assertEqual(repl.serialize_segments(buf.draft_segments()), "draft")

        buf.cancel(discard=True)
        self.assertEqual(buf.draft_segments(), ())
        self.assertEqual(buf.take_submissions(), [])


if __name__ == "__main__":
    unittest.main()
