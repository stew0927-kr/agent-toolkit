"""quota-pool-guard — 5시간·주간 한도를 풀로 나눠 쓰는 판정기 (stdlib only)."""

from __future__ import annotations

__version__ = "0.1.0"

from .config import Config, RoutineBinding, load_config
from .errors import (
    ConfigError,
    HoldError,
    InputError,
    IntegrityError,
    PolicyError,
    QpgError,
    StoreError,
    UsageError,
)
from .ledger import QpgLedger
from .models import (
    Allocation,
    Anomaly,
    BurnPoint,
    BurnSummary,
    CauseScore,
    Decision,
    FreezeResult,
    Hold,
    IngestResult,
    InitResult,
    Ladder,
    Plan,
    Pool,
    Report,
    Snapshot,
    SnapshotResult,
    UnfreezeResult,
    Verdict,
    WindowReading,
)
from .units import format_pct, parse_pct, parse_ppm, parse_usd_micro, remaining_ppm

__all__ = [
    "__version__",
    "QpgLedger",
    "SnapshotResult",
    "IngestResult",
    "InitResult",
    "Decision",
    "FreezeResult",
    "UnfreezeResult",
    "Report",
    "Snapshot",
    "WindowReading",
    "BurnPoint",
    "BurnSummary",
    "CauseScore",
    "Anomaly",
    "Allocation",
    "Plan",
    "Hold",
    "Pool",
    "Ladder",
    "Verdict",
    "Config",
    "RoutineBinding",
    "load_config",
    "parse_pct",
    "parse_ppm",
    "parse_usd_micro",
    "format_pct",
    "remaining_ppm",
    "QpgError",
    "UsageError",
    "ConfigError",
    "InputError",
    "PolicyError",
    "HoldError",
    "StoreError",
    "IntegrityError",
]
