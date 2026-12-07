"""bridge-mem — 체인 노트 + BM25/코사인 RRF + 연대순 2단 렌더 (stdlib only)."""

from __future__ import annotations

__version__ = "0.1.0"

from .errors import (BridgeMemError, ChainError, IntegrityFailure, NotFoundError,
                     StoreError, UsageError, VectorError)
from .memory import Memory
from .models import (AddResult, BatchResult, ChainAudit, ChainEntry, ChainWindow,
                     ChannelReport, DoctorCheck, DoctorReport, Hit, InitResult, Note,
                     NoteInput, PinnedPlan, PinnedRule, RankedNote, RenderItem,
                     RenderResult, RenderedBlock, SearchResult, StatsReport, Warning)
from .vector import parse_vector

__all__ = [
    "__version__",
    "Memory", "Note", "NoteInput", "Hit", "RankedNote", "AddResult", "BatchResult",
    "ChainEntry", "ChainWindow", "ChainAudit", "InitResult",
    "SearchResult", "ChannelReport", "RenderResult", "RenderItem", "RenderedBlock",
    "PinnedRule", "PinnedPlan", "StatsReport", "DoctorReport", "DoctorCheck", "Warning",
    "parse_vector",
    "BridgeMemError", "UsageError", "NotFoundError", "ChainError", "VectorError",
    "StoreError", "IntegrityFailure",
]
