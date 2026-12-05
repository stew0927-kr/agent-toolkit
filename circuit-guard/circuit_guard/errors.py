"""circuit-guard 실패 코드와 예외 계층.

`assert` 문을 쓰지 않는다. 모든 검사는 `raise`로 끝난다(Python -O 에서도 같은 판정).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class ConfigIssue:
    """설정 검증에서 모은 문제 1건. 첫 오류에서 멈추지 않는다(`config validate`)."""

    code: str
    key: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "key": self.key, "message": self.message}


class GuardError(Exception):
    """모든 공개 예외의 뿌리."""

    code: str = "CG-E900"
    exit_code: int = 7

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


class ConfigError(GuardError):
    code = "CG-E102"
    exit_code = 1

    def __init__(self, issues: Iterable[ConfigIssue] | ConfigIssue, message: str = "") -> None:
        if isinstance(issues, ConfigIssue):
            collected = [issues]
        else:
            collected = list(issues)
        self.issues: list[ConfigIssue] = collected
        if not message:
            message = "; ".join(f"{i.code} {i.key}: {i.message}" for i in collected) or "설정 오류"
        super().__init__(message)
        if collected:
            self.code = collected[0].code

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "issues": [i.as_dict() for i in self.issues],
        }


class StoreError(GuardError):
    code = "CG-E202"
    exit_code = 6

    def __init__(self, message: str = "", *, code: str | None = None,
                 sqlite_code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.sqlite_code = sqlite_code


class StoreBusy(StoreError):
    """`SQLITE_BUSY` 재시도 소진 → 판정 불가(UNKNOWN). 실패로 집계하지 않는다."""

    code = "CG-E201"

    def __init__(self, message: str = "database busy") -> None:
        super().__init__(message, sqlite_code="SQLITE_BUSY")


class CircuitOpenError(GuardError):
    code = "CG-E301"
    exit_code = 3

    def __init__(self, message: str = "circuit open", *, retry_after: float | None = None,
                 state: str = "open") -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.state = state


class BulkheadFullError(GuardError):
    code = "CG-E302"
    exit_code = 4

    def __init__(self, message: str = "bulkhead full", *, name: str = "",
                 in_use: int = 0) -> None:
        super().__init__(message)
        self.name = name
        self.in_use = in_use


class CallTimeoutError(GuardError):
    code = "CG-E304"
    exit_code = 5

    def __init__(self, message: str = "call timed out", *, duration: float = 0.0,
                 reason: str | None = None) -> None:
        super().__init__(message)
        self.duration = duration
        self.reason = reason


class CallFailedError(GuardError):
    code = "CG-E305"
    exit_code = 2

    def __init__(self, message: str = "call failed", *, cause: BaseException | None = None,
                 exit_code: int = 2) -> None:
        super().__init__(message)
        self.cause = cause
        self.exit_code = exit_code


class UnknownStateError(GuardError):
    code = "CG-E205"
    exit_code = 6

    def __init__(self, message: str = "state unknown", *, cause: str = "") -> None:
        super().__init__(message)
        self.cause = cause


class UsageError(GuardError):
    code = "CG-E100"
    exit_code = 1


class NameError_(GuardError):
    """이름 형식 위반(`CG-E111`). 내장 `NameError`와 충돌하지 않게 별도 이름."""

    code = "CG-E111"
    exit_code = 1


class InternalError(GuardError):
    code = "CG-E900"
    exit_code = 7
