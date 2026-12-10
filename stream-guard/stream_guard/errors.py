"""stream-guard 예외 계층과 종료 코드 계약."""

from __future__ import annotations

from typing import Any


EXIT_OK = 0
EXIT_USAGE = 1
EXIT_EOF = 2
EXIT_TRANSPORT = 3
EXIT_CANCELLED = 4
EXIT_DEADLINE = 5
EXIT_PARTIAL_JSON = 6
EXIT_STORE = 7
EXIT_SELFTEST = 8
EXIT_INTERNAL = 9
EXIT_PROTOCOL = 10
EXIT_SIGINT = 130


class StreamGuardError(Exception):
    """stream-guard 기본 예외."""

    default_code = "SG-E000"
    exit_code = EXIT_INTERNAL

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        detail: Any = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.detail = detail
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.detail is not None:
            out["detail"] = self.detail
        if self.hint:
            out["hint"] = self.hint
        return out


class UsageError(StreamGuardError):
    default_code = "SG-U001"
    exit_code = EXIT_USAGE


class CancelError(StreamGuardError):
    default_code = "SG-C001"
    exit_code = EXIT_CANCELLED


class DeadlineError(StreamGuardError):
    default_code = "SG-D001"
    exit_code = EXIT_DEADLINE


class TransportError(StreamGuardError):
    default_code = "SG-T001"
    exit_code = EXIT_TRANSPORT


class ProtocolError(StreamGuardError):
    default_code = "SG-P001"
    exit_code = EXIT_PROTOCOL


class TooManyEventsError(ProtocolError):
    """이벤트 수 상한(`max_events`) 초과. 프로토콜 오류로 접는다(SG-P005)."""

    default_code = "SG-P005"


class PartialJSONError(StreamGuardError):
    default_code = "SG-J001"
    exit_code = EXIT_PARTIAL_JSON


class StoreError(StreamGuardError):
    default_code = "SG-S001"
    exit_code = EXIT_STORE
