"""stream-guard: 전송 계층 SSE 꼬리 보존·취소 전파·부분 JSON·원자적 체크포인트 도구."""

from .cancel import CancelToken, Deadline
from .client import StreamClient, fetch, iter_events
from .errors import (
    CancelError,
    DeadlineError,
    PartialJSONError,
    ProtocolError,
    StoreError,
    StreamGuardError,
    TransportError,
    UsageError,
)
from .models import PartialJSONResult, SSEEvent, StreamResult, mask_url
from .partialjson import PartialJSONParser
from .sse import SSEParser, iter_sse_events, sse_tail_kind
from .store import PartialStore

__version__ = "0.1.0"

__all__ = [
    "CancelError",
    "CancelToken",
    "Deadline",
    "DeadlineError",
    "PartialJSONError",
    "PartialJSONParser",
    "PartialJSONResult",
    "PartialStore",
    "ProtocolError",
    "SSEEvent",
    "SSEParser",
    "StoreError",
    "StreamClient",
    "StreamGuardError",
    "StreamResult",
    "TransportError",
    "UsageError",
    "__version__",
    "fetch",
    "iter_events",
    "iter_sse_events",
    "mask_url",
    "sse_tail_kind",
]
