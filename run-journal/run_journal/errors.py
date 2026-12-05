"""Failure codes, exceptions and exit codes  —  the single source of truth.

Every error carries a ``RJ-E...`` code and the process exit code it maps to.
Scripts branch on the exit code (``exit``), humans read the code.
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# exit codes (PLAN §14.2)
# --------------------------------------------------------------------------
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_STEP_FAILED = 2
EXIT_STORE_UNKNOWN = 3
EXIT_INTEGRITY = 4
EXIT_NOT_FOUND = 5
EXIT_INTERNAL = 6
EXIT_SELFTEST_FAILED = 8
EXIT_ALREADY_DONE = 10
EXIT_WAITING_APPROVAL = 11
EXIT_NOT_APPROVED = 12
EXIT_FENCED = 13
EXIT_NEEDS_RESOLUTION = 14
EXIT_DUPLICATE_DECISION = 15
EXIT_KEY_MISMATCH = 16
EXIT_DIGEST_MISMATCH = 17

EXIT_NAMES = {
    0: "OK",
    1: "USAGE",
    2: "STEP_FAILED",
    3: "STORE_UNKNOWN",
    4: "INTEGRITY",
    5: "NOT_FOUND",
    6: "INTERNAL",
    8: "SELFTEST_FAILED",
    10: "ALREADY_DONE",
    11: "WAITING_APPROVAL",
    12: "NOT_APPROVED",
    13: "FENCED",
    14: "NEEDS_RESOLUTION",
    15: "DUPLICATE_DECISION",
    16: "KEY_MISMATCH",
    17: "DIGEST_MISMATCH",
}

# code -> (exit, short meaning).  Kept explicit so a code can never drift
# between two tables (the M-4 defect).
CODE_TABLE = {
    "RJ-E101": (EXIT_USAGE, "알 수 없는 명령·옵션"),
    "RJ-E102": (EXIT_USAGE, "run_id/step_id 형식·길이 위반"),
    "RJ-E103": (EXIT_USAGE, "멱등 키 누락·형식 위반"),
    "RJ-E104": (EXIT_USAGE, ":memory: DB 거부"),
    "RJ-E105": (EXIT_USAGE, "DB·앵커 경로 생성·쓰기 불가"),
    "RJ-E106": (EXIT_USAGE, "TTL/간격 범위 위반"),
    "RJ-E107": (EXIT_USAGE, "max_attempts 범위 위반"),
    "RJ-E108": (EXIT_USAGE, "결과/메타 상한 초과"),
    "RJ-E109": (EXIT_USAGE, "배타 플래그 조합"),
    "RJ-E110": (EXIT_USAGE, "필수 값 누락"),
    "RJ-E111": (EXIT_USAGE, "JSON 파싱·정규화 실패"),
    "RJ-E201": (EXIT_STORE_UNKNOWN, "SQLITE_BUSY 재시도 소진 — 상태 미확정"),
    "RJ-E202": (EXIT_STORE_UNKNOWN, "열기·쓰기 IO 실패"),
    "RJ-E204": (EXIT_INTEGRITY, "user_version 불일치"),
    "RJ-E205": (EXIT_STORE_UNKNOWN, "스키마 생성 실패"),
    "RJ-E301": (EXIT_FENCED, "세대·토큰 불일치(펜싱)"),
    "RJ-E302": (EXIT_FENCED, "리스 보유 중"),
    "RJ-E303": (EXIT_KEY_MISMATCH, "같은 step, 다른 멱등 키"),
    "RJ-E304": (EXIT_DUPLICATE_DECISION, "중복 승인·거부"),
    "RJ-E305": (EXIT_DIGEST_MISMATCH, "승인 digest 불일치·누락"),
    "RJ-E306": (EXIT_NEEDS_RESOLUTION, "사람 판정 필요"),
    "RJ-E307": (EXIT_NOT_APPROVED, "거부·취소·승인 만료"),
    "RJ-E308": (EXIT_ALREADY_DONE, "이미 완료·이미 확정"),
    "RJ-E309": (EXIT_NOT_FOUND, "run/step 없음"),
    "RJ-E310": (EXIT_WAITING_APPROVAL, "승인 대기"),
    "RJ-E311": (EXIT_USAGE, "intent 없이 --effect applied"),
    "RJ-E312": (EXIT_FENCED, "현재 상태에서 허용 불가"),
    "RJ-E313": (EXIT_USAGE, "다른 단계가 쓰는 멱등 키"),
    "RJ-E401": (EXIT_INTEGRITY, "해시 불일치"),
    "RJ-E402": (EXIT_INTEGRITY, "체인 길이·머리 불일치"),
    "RJ-E403": (EXIT_INTEGRITY, "seq 빈틈"),
    "RJ-E404": (EXIT_INTEGRITY, "세대 마지막 이벤트 불일치"),
    "RJ-E405": (EXIT_INTEGRITY, "앵커 대비 꼬리 절단·롤백"),
    "RJ-E406": (EXIT_INTEGRITY, "앵커 대비 이력 재작성"),
    "RJ-E410": (EXIT_INTEGRITY, "integrity_check 실패"),
    "RJ-E411": (EXIT_INTEGRITY, "foreign_key_check 실패"),
    "RJ-E601": (EXIT_INTERNAL, "예상 밖 예외"),
    "RJ-E701": (EXIT_SELFTEST_FAILED, "selftest 실패"),
}


def exit_for(code: str) -> int:
    entry = CODE_TABLE.get(code)
    if entry is not None:
        return entry[0]
    # never guess: an unknown code is an internal error
    return EXIT_INTERNAL


def meaning(code: str) -> str:
    entry = CODE_TABLE.get(code)
    return entry[1] if entry else "알 수 없는 코드"


class RunJournalError(Exception):
    """Base class.  ``code`` and ``exit_code`` are always present."""

    default_code = "RJ-E601"

    def __init__(self, message: str | None = None, *, code: str | None = None,
                 details: list[str] | None = None):
        self.code = code or self.default_code
        self.exit_code = exit_for(self.code)
        self.message = message or meaning(self.code)
        self.details = list(details or [])
        super().__init__(self.message)

    def to_dict(self) -> dict:
        return {
            "schema": "run-journal.error/1",
            "code": self.code,
            "message": self.message,
            "exit_code": self.exit_code,
            "details": self.details,
        }

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class UsageError(RunJournalError):
    default_code = "RJ-E101"


class StoreBusy(RunJournalError):
    default_code = "RJ-E201"


class StoreError(RunJournalError):
    default_code = "RJ-E202"


class IntegrityFailure(RunJournalError):
    default_code = "RJ-E401"


class NotFound(RunJournalError):
    default_code = "RJ-E309"


class InternalError(RunJournalError):
    default_code = "RJ-E601"


class SelftestFailed(RunJournalError):
    default_code = "RJ-E701"


class Fenced(RunJournalError):
    default_code = "RJ-E301"


class StateConflict(RunJournalError):
    default_code = "RJ-E312"


class AlreadyDone(RunJournalError):
    default_code = "RJ-E308"


class WaitingApproval(RunJournalError):
    default_code = "RJ-E310"


class NotApproved(RunJournalError):
    default_code = "RJ-E307"


class NeedsResolution(RunJournalError):
    default_code = "RJ-E306"


class DuplicateDecision(RunJournalError):
    default_code = "RJ-E304"


class KeyMismatch(RunJournalError):
    default_code = "RJ-E303"


class DigestMismatch(RunJournalError):
    default_code = "RJ-E305"


def fail(code: str, message: str | None = None, details: list[str] | None = None) -> RunJournalError:
    """Build the exception class that belongs to ``code``."""
    mapping = {
        EXIT_USAGE: UsageError,
        EXIT_STORE_UNKNOWN: StoreBusy,
        EXIT_INTEGRITY: IntegrityFailure,
        EXIT_NOT_FOUND: NotFound,
        EXIT_INTERNAL: InternalError,
        EXIT_SELFTEST_FAILED: SelftestFailed,
        EXIT_ALREADY_DONE: AlreadyDone,
        EXIT_WAITING_APPROVAL: WaitingApproval,
        EXIT_NOT_APPROVED: NotApproved,
        EXIT_FENCED: Fenced,
        EXIT_NEEDS_RESOLUTION: NeedsResolution,
        EXIT_DUPLICATE_DECISION: DuplicateDecision,
        EXIT_KEY_MISMATCH: KeyMismatch,
        EXIT_DIGEST_MISMATCH: DigestMismatch,
    }
    cls = mapping.get(exit_for(code), InternalError)
    if code == "RJ-E204":
        cls = IntegrityFailure
    if code == "RJ-E202":
        cls = StoreError
    return cls(message, code=code, details=details)


def error_code_of(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        return code
    return "RJ-E601"


def exit_code_of(exc: BaseException) -> int:
    value = getattr(exc, "exit_code", None)
    if isinstance(value, int):
        return value
    return EXIT_INTERNAL
