"""hobble-audit 오류 계층·오류 코드·종료 코드 (단일 소스, G16).

다른 모듈은 자체 종료 코드 표를 두지 않는다.
"""
from __future__ import annotations

from typing import Any, ClassVar

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_WARN = 10
EXIT_BLOCK = 20
EXIT_SIGINT = 130


class HobbleError(Exception):
    """모든 hobble-audit 예외의 기반. `code`는 HA- 접두 표 코드다."""

    default_code: ClassVar[str] = "HA-X001"
    exit_code: ClassVar[int] = EXIT_RUNTIME

    def __init__(self, message: str, *, code: str | None = None,
                 detail: Any = None, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.detail = detail
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint is not None:
            out["hint"] = self.hint
        return out

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class UsageError(HobbleError):          # HA-U0xx → 2
    default_code = "HA-U001"
    exit_code = EXIT_USAGE


class ValidationError(HobbleError):     # HA-V0xx → 2
    default_code = "HA-V001"
    exit_code = EXIT_USAGE


class InputError(HobbleError):          # HA-I0xx → 2
    default_code = "HA-I001"
    exit_code = EXIT_USAGE


class StoreError(HobbleError):          # HA-S0xx → 1
    default_code = "HA-S001"
    exit_code = EXIT_RUNTIME


class LedgerError(HobbleError):         # HA-L0xx → 1
    default_code = "HA-L001"
    exit_code = EXIT_RUNTIME


class InternalError(HobbleError):       # HA-X0xx → 1
    default_code = "HA-X001"
    exit_code = EXIT_RUNTIME


def gate_exit(verdict: Any) -> int:
    """게이트 verdict → 0/10/20.

    `Verdict`는 `str, Enum` 믹스인이므로 `str(Verdict.PASS)`가 멤버 **이름**이 될 수
    있다(`_StrEnum`이 그 함정을 이미 막지만, 여기서도 `.value`로 매핑해 이중 방어한다).
    """
    from .models import Verdict  # 순환 import 회피(함수 안에서만)
    return {"PASS": EXIT_OK, "WARN": EXIT_WARN, "BLOCK": EXIT_BLOCK}[Verdict(verdict).value]
