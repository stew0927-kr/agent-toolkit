"""cc-fire-bridge — control-room 작업 → Claude Code 실행기 어댑터."""

from __future__ import annotations

__version__ = "0.1.0"
TOOL_NAME = "cc-fire-bridge"

# 공개 API(테스트·다른 도구가 쓰는 최소 표면). 여기 없는 것은 내부다.
from .errors import CfbError                      # noqa: E402
from .ledger import Ledger                        # noqa: E402
from .config import load_config                   # noqa: E402
from .task import load_task                       # noqa: E402
from .gate import GateResult, evaluate_gates      # noqa: E402
from .collect import parse_headless_json, evaluate_acceptance  # noqa: E402

__all__ = [
    "__version__",
    "TOOL_NAME",
    "CfbError",
    "Ledger",
    "load_config",
    "load_task",
    "GateResult",
    "evaluate_gates",
    "parse_headless_json",
    "evaluate_acceptance",
]
