"""budgetctl 예외 계층과 종료 코드 계약."""

from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_DENIED = 3
EXIT_RESERVATION = 4
EXIT_UNAVAILABLE = 5
EXIT_INTEGRITY = 6
EXIT_SELFTEST = 7
EXIT_SIGINT = 130


class BudgetError(Exception):
    default_code = "BC-E000"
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


class UsageError(BudgetError):
    default_code = "BC-U001"
    exit_code = EXIT_USAGE


class ConfigError(BudgetError):
    default_code = "BC-E101"
    exit_code = EXIT_USAGE

    def __init__(self, issues: list[str] | None = None, message: str = "설정 오류", **kw: Any) -> None:
        self.issues = issues or []
        super().__init__(message, **kw)


class MoneyError(BudgetError):
    default_code = "BC-E120"
    exit_code = EXIT_USAGE


class PricingError(BudgetError):
    default_code = "BC-E201"
    exit_code = EXIT_USAGE


class ReservationError(BudgetError):
    default_code = "BC-E301"
    exit_code = EXIT_RESERVATION


class StoreError(BudgetError):
    default_code = "BC-S500"
    exit_code = EXIT_UNAVAILABLE


class StoreBusy(StoreError):
    default_code = "BC-S501"
    exit_code = EXIT_UNAVAILABLE


class SchemaMismatch(StoreError):
    default_code = "BC-S503"
    exit_code = EXIT_UNAVAILABLE


class IntegrityError(BudgetError):
    default_code = "BC-S404"
    exit_code = EXIT_INTEGRITY


class InternalError(BudgetError):
    default_code = "BC-X001"
    exit_code = EXIT_INTERNAL
