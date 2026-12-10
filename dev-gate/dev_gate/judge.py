"""체크 결과 → 판정(§6.3).

우선순위 `BLOCK > NEEDS_HUMAN > ERROR > WARN > PASS`, 그다음 상한(cap).
`skip`은 판정에 기여하지 않는다 — skip을 만든 원인이 자기 체크를 남긴다(R4).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .errors import (
    BLOCK,
    ERROR,
    EXIT_PLAIN,
    NEEDS_HUMAN,
    PASS,
    PRECEDENCE,
    STATUS_TO_VERDICT,
    WARN,
    exit_for,
)


@dataclass(frozen=True)
class Check:
    id: str
    tool: str
    status: str
    code: str | None = None
    detail: str = ""
    cap: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "tool": self.tool,
            "status": self.status,
            "code": self.code,
            "detail": self.detail,
            "cap": self.cap,
        }


@dataclass
class Verdict:
    verdict: str
    exit: int
    caught_by: list = field(default_factory=list)
    capped_by: list = field(default_factory=list)
    reasons: list = field(default_factory=list)


def _worst(checks) -> str:
    worst = PASS
    for check in checks:
        verdict = STATUS_TO_VERDICT.get(check.status)
        if verdict and PRECEDENCE.index(verdict) < PRECEDENCE.index(worst):
            worst = verdict
    return worst


def caught_by(checks) -> list:
    """status가 block·human인 체크의 도구 집합(R5) — warn은 넣지 않는다."""
    seen = []
    for check in checks:
        if check.status in ("block", "human") and check.tool not in seen:
            seen.append(check.tool)
    return seen


def reasons_of(checks, verdict: str) -> list:
    reasons = []
    for check in checks:
        if check.status in ("block", "human", "error", "warn") and check.detail:
            reasons.append("%s %s %s: %s" % (check.status.upper(), check.id, check.tool, check.detail))
    if verdict == PASS and not reasons:
        reasons.append("all checks pass")
    return reasons


def judge(checks, *, exit_style: str = "plain") -> Verdict:
    worst = _worst(checks)
    capped = [c.id for c in checks if c.cap == "warn"]
    if worst == PASS and capped:
        worst = WARN
    # J1/R3: 번들 있음(C20 pass)이 확인되지 않으면 PASS가 아니다.
    if worst == PASS and not any(c.id == "DG-C20" and c.status == "pass" for c in checks):
        worst = WARN
    caught = [
        {"tool": c.tool, "check": c.id, "code": c.code}
        for c in checks
        if c.status in ("block", "human")
    ]
    return Verdict(
        verdict=worst,
        exit=exit_for(worst, exit_style),
        caught_by=caught,
        capped_by=capped,
        reasons=reasons_of(checks, worst),
    )


def judge_tool(checks, tool: str, *, exit_style: str = "plain") -> Verdict:
    """그 도구 체크만으로 판정한 결과(R6 `standalone`)."""
    subset = [c for c in checks if c.tool == tool]
    if not subset:
        return Verdict(verdict=PASS, exit=exit_for(PASS, exit_style), caught_by=[], capped_by=[], reasons=[])
    result = judge(subset, exit_style=exit_style)
    # 단독 비교는 "그 도구만 썼다면 받았을 판정"이므로 번들 강제(J1)를 적용하지 않는다.
    if result.verdict == WARN and result.capped_by == [] and not any(
        STATUS_TO_VERDICT.get(c.status) for c in subset
    ):
        result.verdict = PASS
        result.exit = exit_for(PASS, exit_style)
    return result


def summarize(checks) -> dict:
    """상태별 개수(리포트·도그푸딩)."""
    counts = {}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    return counts
