"""판정 상수·예외·종료 코드 번역(§5.2)."""

from __future__ import annotations

PASS = "PASS"
WARN = "WARN"
BLOCK = "BLOCK"
NEEDS_HUMAN = "NEEDS_HUMAN"
ERROR = "ERROR"

VERDICTS = (PASS, WARN, BLOCK, NEEDS_HUMAN, ERROR)

#: `plain` 스타일 종료 코드(§5.2).
EXIT_PLAIN = {PASS: 0, WARN: 10, BLOCK: 20, NEEDS_HUMAN: 40, ERROR: 2}

#: 앞이 이긴다. 숫자 크기 순이 아니다 — BLOCK > NEEDS_HUMAN > ERROR > WARN > PASS.
PRECEDENCE = [BLOCK, NEEDS_HUMAN, ERROR, WARN, PASS]

#: 체크 status → 판정. pass·info·skip은 판정에 기여하지 않는다(R4).
STATUS_TO_VERDICT = {
    "block": BLOCK,
    "human": NEEDS_HUMAN,
    "error": ERROR,
    "warn": WARN,
}

#: 체크 status 전체.
STATUSES = ("pass", "warn", "block", "human", "error", "skip", "info")


class DGError(Exception):
    """사용법·환경 오류. 항상 판정 ERROR(exit 2)로 끝난다."""

    def __init__(self, message: str, *, code: str = "DG-E000") -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:
        return "%s: %s" % (self.code, self.message)


def exit_for(verdict: str, style: str) -> int:
    """판정을 종료 코드로 옮긴다(§5.2 종료 코드 스타일)."""
    if style == "plain":
        return EXIT_PLAIN[verdict]
    if style == "ci":
        # 번들 없는 PR이 대부분인 동안 WARN을 실패로 보면 모든 PR이 막힌다(§14 Q2).
        return 0 if verdict in (PASS, WARN) else EXIT_PLAIN[verdict]
    if style == "hook":
        # stop_gate는 0 아닌 종료를 모두 거부로 본다. BLOCK만 막는다.
        return 20 if verdict == BLOCK else 0
    raise DGError("unknown exit style: %r" % (style,), code="DG-E104")


def default_exit_style(mode: str) -> str:
    """모드별 기본 종료 코드 스타일(§2.3)."""
    return {"full": "plain", "ci": "ci", "fast": "hook"}.get(mode, "plain")
