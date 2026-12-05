"""Entry point for ``python -m py_codegraph``."""

from __future__ import annotations

__all__ = []

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
