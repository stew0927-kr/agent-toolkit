"""Subprocess launcher for the packaged fake tool (same code as selftest)."""

import runpy
import sys
from pathlib import Path

FAKE = Path(__file__).resolve().parents[2] / "guarded_step" / "_fakes" / "fake_tool.py"
sys.argv[0] = str(FAKE)
runpy.run_path(str(FAKE), run_name="__main__")
