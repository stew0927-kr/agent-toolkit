"""bridge-mem 예외 계층과 종료 코드 계약(§4.1, §14)."""

from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_NOT_FOUND = 3
EXIT_CONFLICT = 4
EXIT_STORE = 5
EXIT_INTEGRITY = 6
EXIT_SELFTEST = 7
EXIT_INTERRUPTED = 130

# 코드 → 기본 메시지(영어 1줄). §14.1 카탈로그가 정본이다.
CODES: dict[str, str] = {
    "BM-U001": "invalid usage",
    "BM-U002": "mutually exclusive options",
    "BM-U003": "invalid value",
    "BM-U004": "summary is empty",
    "BM-U005": "cannot parse timestamp or out of range",
    "BM-U006": "invalid ULID",
    "BM-U007": "cannot read input file",
    "BM-U008": "batch input is invalid",
    "BM-U009": "numeric option out of range",
    "BM-U010": "--reset requires --yes",
    "BM-U011": "only one stdin source per request",
    "BM-U012": "stdin is empty or not a pipe",
    "BM-U013": "text contains a forbidden character (NUL)",
    "BM-U014": "vector input is invalid or too large",
    "BM-E101": "query has no searchable terms and no vector",
    "BM-E102": "query is too long",
    "BM-E103": "session_id is invalid",
    "BM-E104": "source_ref is invalid",
    "BM-E105": "summary is too long",
    "BM-E106": "detail is too long",
    "BM-E107": "rule_topic is invalid",
    "BM-E201": "note not found",
    "BM-E202": "previous note not found",
    "BM-E203": "note id prefix is ambiguous",
    "BM-E204": "note id prefix is too short",
    "BM-E301": "previous note is not the current tail",
    "BM-E302": "new id must be greater than the previous id",
    "BM-E303": "duplicate note id",
    "BM-E401": "vector dimension mismatch",
    "BM-E402": "vector contains a non-finite value",
    "BM-E403": "vector norm is zero",
    "BM-E404": "vector dimension differs from this db",
    "BM-E405": "vector dimension exceeds the limit",
    "BM-S403": "database not found",
    "BM-S404": "not a bridge-mem database",
    "BM-S405": "schema version or fingerprint mismatch",
    "BM-S406": "database is corrupt or partially initialized",
    "BM-S407": "permission or read-only filesystem",
    "BM-S408": "FTS5 is unavailable",
    "BM-S409": "reserved code",
    "BM-S410": "path is a directory",
    "BM-S411": "cannot enable WAL journal mode",
    "BM-S501": "database is busy (lock contention)",
    "BM-S502": "I/O error or disk full",
    "BM-I601": "chain invariant violated",
    "BM-I602": "fts row count or mapping mismatch",
    "BM-I603": "vector blob or norm mismatch",
    "BM-I604": "content hash mismatch",
    "BM-I605": "foreign key violation",
    "BM-T701": "selftest failed",
    "BM-X001": "internal error",
    "BM-X002": "ULID monotonicity violated",
}

EXITS: dict[str, int] = {
    **{f"BM-U{n:03d}": EXIT_USAGE for n in range(1, 15)},
    **{f"BM-E{n:03d}": EXIT_USAGE for n in (101, 102, 103, 104, 105, 106, 107,
                                            401, 402, 403, 404, 405)},
    "BM-E201": EXIT_NOT_FOUND,
    "BM-E202": EXIT_NOT_FOUND,
    "BM-E203": EXIT_NOT_FOUND,
    "BM-E204": EXIT_NOT_FOUND,
    "BM-E301": EXIT_CONFLICT,
    "BM-E302": EXIT_CONFLICT,
    "BM-E303": EXIT_CONFLICT,
    "BM-S403": EXIT_NOT_FOUND,
    "BM-S404": EXIT_INTEGRITY,
    "BM-S405": EXIT_INTEGRITY,
    "BM-S406": EXIT_INTEGRITY,
    "BM-S407": EXIT_INTEGRITY,
    "BM-S408": EXIT_INTEGRITY,
    "BM-S409": EXIT_INTEGRITY,   # 예약(사용하지 않음, m2)
    "BM-S410": EXIT_INTEGRITY,
    "BM-S411": EXIT_INTEGRITY,
    "BM-S501": EXIT_STORE,
    "BM-S502": EXIT_STORE,
    **{f"BM-I{n:03d}": EXIT_INTEGRITY for n in range(601, 606)},
    "BM-T701": EXIT_SELFTEST,
    "BM-X001": EXIT_INTERNAL,
    "BM-X002": EXIT_INTERNAL,
}

# 경고 코드(오류 아님, exit 0). 단일 출처는 이 튜플과 §14.3 표다.
WARNINGS: tuple[str, ...] = tuple(f"BM-W{n}" for n in range(101, 121))


class BridgeMemError(Exception):
    code: str = "BM-X001"

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        hint: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message or CODES.get(code or self.code, ""))
        self.message = message or CODES.get(code or self.code, "")
        if code is not None:
            self.code = code
        self.hint = hint
        self.detail = detail

    @property
    def exit_code(self) -> int:
        """코드로 결정된다(§14.1). 클래스별 exit_code 속성은 두지 않는다."""
        return EXITS.get(self.code, EXIT_INTERNAL)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint is not None:
            out["hint"] = self.hint
        if self.detail is not None:
            out["detail"] = {k: v for k, v in self.detail.items() if v is not None}
        return out


class UsageError(BridgeMemError):
    code = "BM-U001"


class ValidationError(BridgeMemError):
    code = "BM-E101"


class NotFoundError(BridgeMemError):
    code = "BM-E201"


class ChainError(BridgeMemError):
    code = "BM-E301"


class VectorError(BridgeMemError):
    code = "BM-E401"


class StoreError(BridgeMemError):
    code = "BM-S501"


class IntegrityFailure(BridgeMemError):
    code = "BM-I601"


class SelftestError(BridgeMemError):
    code = "BM-T701"


class InternalError(BridgeMemError):
    code = "BM-X001"
