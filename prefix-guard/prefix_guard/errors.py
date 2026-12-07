"""prefix-guard 예외 계층과 종료 코드 계약 (§3.6)."""
from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_GATE = 3
EXIT_INPUT = 4
EXIT_IO = 5
EXIT_ENV = 6
EXIT_SELFTEST = 7
EXIT_SIGINT = 130


class PrefixGuardError(Exception):
    default_code = "PG-X001"
    exit_code = EXIT_INTERNAL

    def __init__(self, message: str, *, code: str | None = None,
                 detail: Any = None, hint: str | None = None) -> None:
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


class UsageError(PrefixGuardError):        # PG-U0xx → exit 1
    default_code = "PG-U001"
    exit_code = EXIT_USAGE


class InternalError(PrefixGuardError):     # PG-X0xx → exit 2
    default_code = "PG-X001"
    exit_code = EXIT_INTERNAL


class InputError(PrefixGuardError):        # PG-I0xx → exit 4
    default_code = "PG-I001"
    exit_code = EXIT_INPUT


class StoreError(PrefixGuardError):        # PG-S0xx → exit 5
    default_code = "PG-S001"
    exit_code = EXIT_IO


class EnvironmentError_(PrefixGuardError):  # PG-E0xx → exit 6 (내장 예외명 회피)
    default_code = "PG-E001"
    exit_code = EXIT_ENV


class SelftestError(PrefixGuardError):     # PG-T0xx → exit 7
    default_code = "PG-T001"
    exit_code = EXIT_SELFTEST


# 내장 이름(EnvironmentError)을 가리지 않기 위한 공개 별칭.
EnvError = EnvironmentError_


def exit_code_for(result_exit: int, gate_failed: bool) -> int:
    """게이트 실패만 3으로 바꾼다. 다른 코드는 절대 덮지 않는다(불변식 I16)."""
    if gate_failed and result_exit == EXIT_OK:
        return EXIT_GATE
    return result_exit
