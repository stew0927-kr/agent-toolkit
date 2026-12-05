"""circuit-guard — 외부 호출을 타임아웃→벌크헤드→서킷→재시도로 감싸는 stdlib 전용 보호 레이어."""

from __future__ import annotations

__version__ = "1.0.0"

from .breaker import Breaker
from .bulkhead import Admission, BoundedWorkerPool, LeaseBulkhead, Task
from .clock import Clock, ManualClock, RealClock, Session
from .deadline import Deadline
from .errors import (BulkheadFullError, CallFailedError, CallTimeoutError, CircuitOpenError,
                     ConfigError, ConfigIssue, GuardError, StoreBusy, StoreError,
                     UnknownStateError, UsageError)
from .guard import CallResult, Guard, derive_name
from .outcome import Classification, Outcome, classify_exception, classify_status
from .policy import BreakerPolicy, BulkheadPolicy, GuardConfig, RetryPolicy, WindowSpec
from .store import BreakerRow, BreakerStatus, Decision, MemoryStore, Permit, Sample, SqliteStore, Store
from .window import WindowSnapshot

__all__ = [
    "__version__",
    "Admission", "BoundedWorkerPool", "LeaseBulkhead", "Task",
    "Breaker", "BreakerPolicy", "BreakerRow", "BreakerStatus", "BulkheadPolicy",
    "BulkheadFullError", "CallFailedError", "CallResult", "CallTimeoutError",
    "CircuitOpenError", "Classification", "Clock", "ConfigError", "ConfigIssue",
    "Deadline", "Decision", "Guard", "GuardConfig", "GuardError", "ManualClock",
    "MemoryStore", "Outcome", "Permit", "RealClock", "RetryPolicy", "Sample",
    "Session", "SqliteStore", "Store", "StoreBusy", "StoreError", "UnknownStateError",
    "UsageError", "WindowSpec", "WindowSnapshot", "classify_exception", "classify_status",
    "derive_name",
]
