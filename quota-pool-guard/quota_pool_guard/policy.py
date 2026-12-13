"""사다리·배분·판정 — **순수 함수** (`docs/PLAN.md` §4.5, §6.2~§6.5).

I/O도 시계도 모른다. `check`의 거절은 예외가 아니라 반환값(`hold`/`fail_closed`)이다.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .errors import PolicyError
from .models import (
    Allocation,
    Anomaly,
    DecisionCore,
    Hold,
    Ladder,
    Plan,
    Pool,
    Reason,
    SessionLevel,
    Verdict,
    WindowReading,
)
from .params import Freshness, PolicyParams, PoolRow, Thresholds
from .units import PPM_FULL, format_pct, mul_ppm

# 사다리 × 풀 배분 계수(ppm) — §6.3
LADDER_FACTOR: dict[str, dict[str, int]] = {
    Ladder.NORMAL.value: {
        Pool.CC_INTERACTIVE.value: 1_000_000,
        Pool.CC_HEADLESS.value: 1_000_000,
        Pool.DUET_BRIEF.value: 1_000_000,
        Pool.DUET_ROUTINE.value: 1_000_000,
    },
    Ladder.GUARDED.value: {
        Pool.CC_INTERACTIVE.value: 1_000_000,
        Pool.CC_HEADLESS.value: 1_000_000,
        Pool.DUET_BRIEF.value: 500_000,
        Pool.DUET_ROUTINE.value: 0,
    },
    Ladder.TIGHT.value: {
        Pool.CC_INTERACTIVE.value: 1_000_000,
        Pool.CC_HEADLESS.value: 1_000_000,
        Pool.DUET_BRIEF.value: 0,
        Pool.DUET_ROUTINE.value: 0,
    },
    Ladder.CRITICAL.value: {
        Pool.CC_INTERACTIVE.value: 1_000_000,
        Pool.CC_HEADLESS.value: 0,
        Pool.DUET_BRIEF.value: 0,
        Pool.DUET_ROUTINE.value: 0,
    },
}

THROTTLE_NUMERATOR = 500_000   # throttle은 budget에 ×0.5 (§6.4)
THROTTLE_DENOMINATOR = 1_000_000

# §6.4 64셀 표 — (ladder, session) → {pool: (action, rule)}
_ALLOW = ("allow", "allow_ok")
_TABLE: dict[tuple[str, str], dict[str, tuple[str, str | None]]] = {}


def _row(ladder: str, level: str, interactive: tuple, headless: tuple, brief: tuple,
         routine: tuple) -> None:
    _TABLE[(ladder, level)] = {
        Pool.CC_INTERACTIVE.value: interactive,
        Pool.CC_HEADLESS.value: headless,
        Pool.DUET_BRIEF.value: brief,
        Pool.DUET_ROUTINE.value: routine,
    }


_R10 = ("allow", "QPG-R10")
_R01 = ("hold", "QPG-R01")
_R02 = ("hold", "QPG-R02")
_R03 = ("hold", "QPG-R03")
_R04 = ("hold", "QPG-R04")
_R05 = ("hold", "QPG-R05")
_THROTTLE = ("throttle", None)

_row("normal", "ok", _ALLOW, _ALLOW, _ALLOW, _ALLOW)
_row("normal", "unknown", _ALLOW, _ALLOW, _ALLOW, _ALLOW)
_row("normal", "high", _R10, _R04, _R04, _R04)
_row("normal", "critical", _R10, _R05, _R05, _R05)
_row("guarded", "ok", _R10, _ALLOW, _THROTTLE, _R01)
_row("guarded", "unknown", _R10, _ALLOW, _THROTTLE, _R01)
_row("guarded", "high", _R10, _R04, _R04, _R04)
_row("guarded", "critical", _R10, _R05, _R05, _R05)
_row("tight", "ok", _R10, _ALLOW, _R02, _R01)
_row("tight", "unknown", _R10, _ALLOW, _R02, _R01)
_row("tight", "high", _R10, _R04, _R04, _R04)
_row("tight", "critical", _R10, _R05, _R05, _R05)
_row("critical", "ok", _R10, _R03, _R02, _R01)
_row("critical", "unknown", _R10, _R03, _R02, _R01)
_row("critical", "high", _R10, _R04, _R04, _R04)
_row("critical", "critical", _R10, _R05, _R05, _R05)


def ladder_for(weekly_remaining_ppm: int | None, thresholds: Thresholds) -> Ladder:
    """주간 잔여 → 사다리. 경계는 **아래 단계가 이긴다**."""
    if weekly_remaining_ppm is None:
        return Ladder.UNKNOWN
    remaining = int(weekly_remaining_ppm)
    if remaining >= thresholds.guarded_remaining_ppm:
        return Ladder.NORMAL
    if remaining >= thresholds.tight_remaining_ppm:
        return Ladder.GUARDED
    if remaining >= thresholds.critical_remaining_ppm:
        return Ladder.TIGHT
    return Ladder.CRITICAL


def session_level(session_used_ppm: int | None, thresholds: Thresholds) -> SessionLevel:
    if session_used_ppm is None:
        return SessionLevel.UNKNOWN
    used = int(session_used_ppm)
    if used >= thresholds.session_critical_ppm:
        return SessionLevel.CRITICAL
    if used >= thresholds.session_high_ppm:
        return SessionLevel.HIGH
    return SessionLevel.OK


def _cell(ladder: Ladder | str, level: SessionLevel | str, pool: Pool | str) -> tuple[str, str | None]:
    ladder_key = ladder.value if isinstance(ladder, Ladder) else str(ladder)
    level_key = level.value if isinstance(level, SessionLevel) else str(level)
    pool_key = pool.value if isinstance(pool, Pool) else str(pool)
    if ladder_key == Ladder.UNKNOWN.value:
        ladder_key = Ladder.NORMAL.value
    if level_key == SessionLevel.UNKNOWN.value:
        level_key = "unknown"
    row = _TABLE.get((ladder_key, level_key))
    if row is None:
        return _ALLOW
    return row.get(pool_key, _ALLOW)


def pool_action(
    ladder: Ladder,
    level: SessionLevel,
    pool: Pool,
    *,
    anomaly_critical: bool = False,
) -> tuple[str, str | None]:
    """(action, rule) — §6.4 표 그대로. throttle의 rule은 `None`."""
    action, rule = _cell(ladder, level, pool)
    if anomaly_critical and pool in (Pool.DUET_BRIEF, Pool.DUET_ROUTINE) and action != "hold":
        return "hold", "QPG-R09"
    return action, rule


def allocate(
    *,
    weekly_remaining_ppm: int,
    ladder: Ladder,
    pools: Sequence[PoolRow],
    thresholds: Thresholds,
    horizon_days: int,
    anomaly_critical: bool = False,
) -> tuple[int, tuple[Allocation, ...]]:
    """(distributable_ppm, allocations) — `sum(budget) == R` 불변식(§6.3)."""
    remaining = int(weekly_remaining_ppm)
    if remaining < 0:
        remaining = 0
    if remaining > PPM_FULL:
        remaining = PPM_FULL
    ordered = sorted(pools, key=lambda row: row.priority)
    ladder_key = ladder.value if isinstance(ladder, Ladder) else str(ladder)
    factors = LADDER_FACTOR.get(ladder_key, LADDER_FACTOR[Ladder.NORMAL.value])

    enabled = [row for row in ordered if row.enabled]
    if not enabled:
        allocations = tuple(
            Allocation(row.pool, 0, 0, 0, row.priority, f"{ladder_key}: 비활성")
            for row in ordered
        )
        return 0, allocations

    total_weight = sum(row.weight_ppm for row in enabled)
    shares: dict[str, int] = {}
    factors_ppm: dict[str, int] = {}
    for row in enabled:
        if total_weight <= 0:
            shares[row.pool] = 0
        else:
            shares[row.pool] = (remaining * row.weight_ppm + total_weight // 2) // total_weight
        factor = factors.get(row.pool, 1_000_000)
        if anomaly_critical and row.pool == Pool.DUET_BRIEF.value:
            factor = 0
        factors_ppm[row.pool] = factor

    capped: dict[str, int] = {
        row.pool: mul_ppm(shares[row.pool], factors_ppm[row.pool]) for row in enabled
    }
    for row in ordered:
        if row.pool not in capped:
            capped[row.pool] = 0

    total = sum(capped.values())
    while total > remaining:
        excess = total - remaining
        candidates = [row for row in enabled if capped[row.pool] > 0]
        if not candidates:
            break
        victim = max(candidates, key=lambda row: (row.priority, row.pool))
        take = min(capped[victim.pool], excess)
        capped[victim.pool] -= take
        total -= take

    unclaimed = remaining - sum(capped.values())
    interactive = next(
        (row for row in enabled if row.pool == Pool.CC_INTERACTIVE.value), None
    )
    if interactive is not None and unclaimed:
        capped[interactive.pool] += unclaimed
    unclaimed_for_text = unclaimed

    interactive_floor = 0
    if interactive is not None:
        interactive_floor = min(interactive.reserve_ppm, remaining)
        # 바닥은 **보장**이다: 대화형이 바닥보다 작으면 다른 풀에서 priority 역순으로 가져온다.
        if capped[interactive.pool] < interactive_floor:
            deficit = interactive_floor - capped[interactive.pool]
            others = sorted(
                (row for row in enabled if row.pool != interactive.pool),
                key=lambda row: (-row.priority, row.pool),
            )
            for row in others:
                if deficit <= 0:
                    break
                take = min(capped[row.pool], deficit)
                capped[row.pool] -= take
                deficit -= take
            capped[interactive.pool] = interactive_floor
            unclaimed_for_text = unclaimed
    distributable = remaining - interactive_floor

    allocations: list[Allocation] = []
    for row in ordered:
        if row.pool not in {r.pool for r in enabled}:
            allocations.append(
                Allocation(row.pool, 0, 0, 0, row.priority, f"{ladder_key}: 비활성")
            )
            continue
        budget = capped[row.pool]
        floor = min(row.reserve_ppm, remaining) if row.pool == Pool.CC_INTERACTIVE.value else 0
        if budget < floor:
            raise PolicyError(
                code="QPG-E702",
                detail=f"{row.pool} budget={budget} < floor={floor} (R={remaining})",
            )
        cap = remaining if row.pool == Pool.CC_INTERACTIVE.value else shares[row.pool]
        if budget > cap:
            raise PolicyError(
                code="QPG-E702", detail=f"{row.pool} budget={budget} > cap={cap} (R={remaining})"
            )
        rationale = (
            f"{ladder_key}: share {shares[row.pool]}×{factors_ppm[row.pool]}"
            f" + unclaimed {unclaimed_for_text if row.pool == Pool.CC_INTERACTIVE.value else 0}"
        )
        if anomaly_critical and row.pool == Pool.DUET_BRIEF.value:
            rationale += " anomaly"
        allocations.append(
            Allocation(row.pool, budget, floor, cap, row.priority, rationale[:200])
        )

    if sum(a.budget_ppm for a in allocations) != remaining and remaining >= 0:
        raise PolicyError(
            code="QPG-E702",
            detail=f"sum(budget)={sum(a.budget_ppm for a in allocations)} != R={remaining}",
        )
    return distributable, tuple(allocations)


def hold_expiry(now: int, params: PolicyParams, *, minutes: int | None = None) -> int:
    """`now + minutes×60`. 기본 `policy_hold_minutes`, 상한 `max_hold_minutes`."""
    chosen = params.policy_hold_minutes if minutes is None else int(minutes)
    chosen = max(1, min(int(chosen), int(params.max_hold_minutes)))
    return int(now) + chosen * 60


def hold_minutes_ok(minutes: int, params: PolicyParams) -> bool:
    return isinstance(minutes, int) and not isinstance(minutes, bool) and 1 <= minutes <= params.max_hold_minutes


def _reason(code: str, detail: str, **evidence: Any) -> Reason:
    return Reason(code=code, detail=detail[:200], evidence=dict(evidence))


def decide(
    *,
    pool: Pool,
    now: int,
    weekly: WindowReading | None,
    session: WindowReading | None,
    thresholds: Thresholds,
    freshness: Freshness,
    plan: Plan | None,
    active_holds: Sequence[Hold],
    pool_enabled: bool,
    pool_used_ppm: int | None,
    est_ppm: int | None = None,
    anomaly: Anomaly | None,
    allow_stale: bool = False,
    policy: PolicyParams | None = None,
    explain: bool = False,
) -> DecisionCore:
    """§6.5 판정 순서 그대로. 판정 불가·정책 위반은 예외가 아니다."""
    params = policy or PolicyParams()
    if est_ppm is None:
        est_ppm = params.est_for(pool)
    if isinstance(est_ppm, bool) or not isinstance(est_ppm, int) or not 0 <= est_ppm <= 100_000:
        raise PolicyError(code="QPG-E409", detail=f"est_ppm={est_ppm!r}")
    warnings: list[str] = []
    reasons: list[Reason] = []
    pool_key = pool.value if isinstance(pool, Pool) else str(pool)

    def done(verdict: str, rule: str, expires_at: int | None = None,
             budget: int | None = None, headroom: int | None = None,
             factor: int | None = None, level: str | None = None) -> DecisionCore:
        return DecisionCore(
            verdict=verdict,
            rule=rule,
            reasons=tuple(reasons),
            expires_at=expires_at,
            warnings=tuple(sorted(set(warnings))),
            budget_ppm=budget,
            headroom_ppm=headroom,
            factor_ppm=factor,
            ladder=None,
            session_level=level,
        )

    # 1) 주간 스냅샷 없음
    if weekly is None:
        reasons.append(_reason("fail_closed_no_snapshot", "주간 스냅샷이 없습니다"))
        return done(Verdict.FAIL_CLOSED.value, "fail_closed_no_snapshot")

    age = weekly.age_sec(now)
    if age < 0:
        warnings.append("QPG-W018")
    # 2) 신선도
    if age > freshness.snapshot_max_age_sec:
        if not allow_stale:
            reasons.append(
                _reason(
                    "fail_closed_stale_weekly",
                    f"주간 스냅샷 {age}초 전 > {freshness.snapshot_max_age_sec}초",
                    age_sec=age,
                    max_age_sec=freshness.snapshot_max_age_sec,
                )
            )
            return done(Verdict.FAIL_CLOSED.value, "fail_closed_stale_weekly")
        warnings.append("QPG-W003")
        reasons.append(
            _reason(
                "QPG-W003",
                f"오래된 스냅샷({age}초)으로 판정했습니다",
                age_sec=age,
            )
        )

    # 3) 세션 축
    level = SessionLevel.UNKNOWN
    session_used: int | None = None
    if session is not None:
        session_age = session.age_sec(now)
        if session_age < 0:
            warnings.append("QPG-W018")
        if session_age > freshness.session_max_age_sec:
            warnings.append("QPG-W004")
            level = SessionLevel.UNKNOWN
            reasons.append(
                _reason(
                    "QPG-W004",
                    f"세션 값이 {session_age}초 전으로 오래되었습니다(축 생략)",
                    age_sec=session_age,
                    max_age_sec=freshness.session_max_age_sec,
                )
            )
        else:
            level = session_level(session.used_ppm, thresholds)
            session_used = session.used_ppm
    else:
        level = SessionLevel.UNKNOWN

    ladder = ladder_for(weekly.remaining_ppm(), thresholds)
    reasons.append(
        _reason(
            "ladder",
            f"주간 잔여 {format_pct(weekly.remaining_ppm())} → {ladder.value}",
            remaining_ppm=weekly.remaining_ppm(),
            ladder=ladder.value,
        )
    )
    reasons.append(
        _reason(
            "session",
            f"세션 레벨 {level.value}",
            level=level.value,
            used_ppm=session_used,
        )
    )

    # 4) 계획 없음
    if plan is None:
        reasons.append(_reason("fail_closed_no_plan", "사용할 계획이 없습니다"))
        return done(Verdict.FAIL_CLOSED.value, "fail_closed_no_plan", level=level.value)

    # 5) 명시 동결
    for hold in active_holds:
        if hold.pool == pool_key and hold.is_active(now):
            reasons.append(
                _reason(
                    "QPG-R07",
                    f"명시 동결 중입니다(만료 {hold.expires_at})",
                    hold_id=hold.hold_id,
                    expires_at=hold.expires_at,
                )
            )
            return done(
                Verdict.HOLD.value,
                "QPG-R07",
                expires_at=hold.expires_at,
                level=level.value,
            )

    # 6) 풀 비활성
    if not pool_enabled:
        expires = hold_expiry(now, params)
        reasons.append(_reason("QPG-R08", f"{pool_key} 풀이 비활성입니다", pool=pool_key))
        return done(Verdict.HOLD.value, "QPG-R08", expires_at=expires, level=level.value)

    # 7) 사다리·세션 표
    anomaly_critical = bool(anomaly is not None and anomaly.severity == "critical")
    action, rule = pool_action(ladder, level, pool, anomaly_critical=anomaly_critical)

    # 8) hold
    if action == "hold":
        code = rule or "QPG-R01"
        factor = LADDER_FACTOR.get(ladder.value, {}).get(pool_key, 1_000_000)
        detail = f"{ladder.value} 사다리·세션 {level.value}에서 {pool_key} 정지"
        if code == "QPG-R09":
            detail = f"이상 급증(critical)으로 {pool_key} 정지"
        reasons.append(
            _reason(code, detail, ladder=ladder.value, factor_ppm=factor,
                    remaining_ppm=weekly.remaining_ppm(), session=level.value)
        )
        expires = hold_expiry(now, params)
        allocation = plan.allocation(pool)
        budget = None if allocation is None else allocation.budget_ppm
        return done(Verdict.HOLD.value, code, expires_at=expires, budget=budget,
                    factor=factor, level=level.value)

    # 9) 예산·여유
    allocation = plan.allocation(pool)
    if allocation is None:
        reasons.append(_reason("fail_closed_no_plan", f"계획에 {pool_key} 배분이 없습니다"))
        return done(Verdict.FAIL_CLOSED.value, "fail_closed_no_plan", level=level.value)
    budget = allocation.budget_ppm
    if action == "throttle":
        budget = (budget * THROTTLE_NUMERATOR + THROTTLE_DENOMINATOR // 2) // THROTTLE_DENOMINATOR
        reasons.append(
            _reason(
                "throttle",
                f"throttle 적용: 예산 ×0.5 → {budget}ppm",
                base_ppm=allocation.budget_ppm,
                budget_ppm=budget,
            )
        )
    if pool_used_ppm is None:
        warnings.append("QPG-W006")
        headroom = budget
        reasons.append(
            _reason("QPG-W006", "풀 사용량을 알 수 없습니다(예산만 봅니다)", budget_ppm=budget)
        )
    else:
        headroom = budget - int(pool_used_ppm)
    reasons.append(
        _reason(
            "budget",
            f"예산 {budget}ppm · 사용 {pool_used_ppm} · 여유 {headroom}ppm · est {est_ppm}ppm",
            budget_ppm=budget,
            used_ppm=pool_used_ppm,
            headroom_ppm=headroom,
            est_ppm=est_ppm,
        )
    )

    # 10) est > headroom
    if est_ppm > headroom:
        reset_at = weekly.reset_at
        expires = reset_at if reset_at is not None and reset_at > now else hold_expiry(now, params)
        reasons.append(
            _reason(
                "QPG-R06",
                f"est {est_ppm}ppm > 여유 {headroom}ppm",
                est_ppm=est_ppm,
                headroom_ppm=headroom,
                budget_ppm=budget,
            )
        )
        return done(Verdict.HOLD.value, "QPG-R06", expires_at=expires, budget=budget,
                    headroom=headroom, level=level.value)

    # 11) allow
    final_rule = rule or "allow_ok"
    if final_rule == "QPG-R10":
        warnings.append("QPG-W020")
    reasons.append(
        _reason(
            final_rule,
            f"{pool_key} 허용(여유 {headroom}ppm ≥ est {est_ppm}ppm)",
            budget_ppm=budget,
            headroom_ppm=headroom,
            est_ppm=est_ppm,
        )
    )
    return done(Verdict.ALLOW.value, final_rule, budget=budget, headroom=headroom,
                level=level.value)


def describe_ladder(ladder: Ladder, remaining_ppm: int | None, thresholds: Thresholds) -> str:
    """리포트·사람용 요약의 사다리 한 줄."""
    if remaining_ppm is None:
        return "주간 스냅샷이 없어 사다리를 계산하지 못했습니다"
    return (
        f"{ladder.value} (잔여 {format_pct(remaining_ppm)} · guarded 경계 "
        f"{format_pct(thresholds.guarded_remaining_ppm)})"
    )


def table_cells() -> Mapping[tuple[str, str], Mapping[str, tuple[str, str | None]]]:
    """64셀 표(테스트·문서 대조용 읽기 전용 뷰)."""
    return {key: dict(value) for key, value in _TABLE.items()}
