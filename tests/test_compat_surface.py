"""Smoke tests for the lightweight ui / tui / repl compatibility surface."""
from __future__ import annotations

import io
from pathlib import Path
import unittest

import repl
import tui
import ui
from events import OutputEvent, Segment


class CompatSurfaceTests(unittest.TestCase):
    def tearDown(self) -> None:
        ui.clear_surface()

    def test_ui_themes_and_configure(self) -> None:
        for name in ("editorial", "neon", "mono"):
            spec = ui.configure(name, windows_ansi=False, stream=io.StringIO())
            self.assertEqual(spec.name, name)
            self.assertEqual(ui.current_theme().name, name)
        with self.assertRaises(ValueError):
            ui.configure("unknown-theme")

    def test_ui_surface_routing_and_lifecycle(self) -> None:
        stream = io.StringIO()
        surface = tui.FullScreen(stream=stream)
        ui.set_surface(surface)
        self.assertTrue(ui.surface_active())
        self.assertTrue(surface.entered)

        ui.set_surface_stage(1)
        self.assertEqual(surface.stage, 1)
        ui.add_surface_line("hello surface")
        surface.append(OutputEvent("line", "event line"))
        surface.append_piece("r1", "chunk", final=True)
        self.assertIn("hello surface", stream.getvalue())
        self.assertIn("event line", stream.getvalue())
        self.assertIn("chunk\n", stream.getvalue())

        ui.clear_surface()
        self.assertFalse(ui.surface_active())
        self.assertFalse(surface.entered)

    def test_tui_default_header_and_ui_helpers(self) -> None:
        slots = {"strategist": ["agy"], "commander": ["claude"], "worker": ["codex"]}
        title, sub = tui.default_header("1.8.8", Path("demo-proj"), slots, project_context="rules")
        self.assertIn("1.8.8", title)
        self.assertIn("demo-proj", title)
        self.assertIn("agy → claude → codex", sub)
        self.assertIn("已加载项目规范", sub)

        self.assertEqual(ui.strip_ansi("\x1b[32mok\x1b[0m"), "ok")
        self.assertEqual(ui.dw("\x1b[32mok\x1b[0m"), 2)
        self.assertIn("=== Title ===", ui.panel("Title", ["row 1"]))
        self.assertTrue(ui.file_url(Path(".")).startswith("file:///"))

    def test_repl_keyboard_reader_and_serialize_segments(self) -> None:
        reader = repl.KeyboardReader()
        reader.start()
        reader.feed(repl.InputEvent("text", "hi"))
        ev = reader.read_nowait()
        self.assertIsNotNone(ev)
        self.assertEqual(ev.key, "hi")
        self.assertIsNone(reader.read_nowait())
        reader.close()

        self.assertEqual(
            repl.serialize_segments((Segment("text", "foo "), Segment("file", "bar.py"))),
            "foo bar.py",
        )


if __name__ == "__main__":
    unittest.main()
