#!/usr/bin/env python3
"""설치·PYTHONPATH 없이 부르는 런처(훅 명령용). 자기 폴더를 sys.path에 넣는다."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from dev_gate.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
