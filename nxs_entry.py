"""Show the interactive terminal before loading the scheduler."""
from __future__ import annotations

import os
import sys


def _start_surface(args):
    if args and not (len(args) == 2 and args[0] == "--theme"
                     or len(args) == 1 and args[0].startswith("--theme=")):
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    if os.environ.get("NXS_PLAIN") or os.environ.get("NXS_NO_TUI"):
        return

    import ui
    import tui

    theme = (args[-1].partition("=")[2] if len(args) == 1 else args[-1]) if args else None
    if theme is not None and theme not in ui.THEMES:
        return
    try:
        ui.configure(theme, windows_ansi=ui.enable_console_ansi())
    except ValueError:
        return
    if ui.capabilities().ansi:
        ui.set_surface(tui.FullScreen())


def main() -> int:
    _start_surface(sys.argv[1:])
    try:
        import nxs
        return nxs.main()
    finally:
        if "ui" in sys.modules:
            sys.modules["ui"].clear_surface()


if __name__ == "__main__":
    raise SystemExit(main())
