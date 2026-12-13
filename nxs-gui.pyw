#! python3.10
"""Launch the Windows workbench from Explorer without opening a console."""

import os
import sys
from pathlib import Path

from nxs import main


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    raise SystemExit(main(["--gui", *sys.argv[1:]]))
