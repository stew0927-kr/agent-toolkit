"""쌍 델타·일 버킷·기저·급증·원인 점수 — **순수 함수** (`docs/PLAN.md` §4.6, §6.6)."""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .models import AnomalyCause, BurnPoint, CauseScore, Confidence
from .params import Thresholds
from .timeutil import day_label, day_start as _day_start
from .units import PPM_FULL, mul_ppm, ratio_ppm


def _field(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def pair_points(
    rows: Iterable[Any],
    tz: Any,
    *,
    start: int | None = None,
) -> tuple[BurnPoint, ...]:
    """`captured_at` 인접 쌍의 델타를 **끝점의 날**에 귀속한다(§6.6.1)."""
    items = list(rows)
    items.sort(key=lambda row: (int(_field(row, "captured_at") or 0), str(_field(row, "snapshot_id") or "")))
    days: dict[int, dict[str, int]] = {}

    def bucket(epoch: int) -> dict[str, int]:
        key = _day_start(int(epoch), tz)
        if key not in days:
            days[key] = {"delta": 0, "samples": 0, "span": 0, "resets": 0}
        return days[key]

    previous: tuple[int, int | None] | None = None
    for row in items:
        at = _field(row, "captured_at")
        used = _field(row, "weekly_used_ppm")
        if at is None:
            continue
        at = int(at)
        used = None if used is None else int(used)
        if previous is not None:
            prev_at, prev_used = previous
            if prev_used is not None and used is not None:
                dt = at - prev_at
                if dt > 0:
                    if used < prev_used:
                        bucket(at)["resets"] += 1
                    else:
                        entry = bucket(at)
                        entry["delta"] += used - prev_used
                        entry["samples"] += 1
                        entry["span"] += dt
        previous = (at, used)

    points: list[BurnPoint] = []
    for key in sorted(days):
        if start is not None and key < start:
            continue
        entry = days[key]
        points.append(
            BurnPoint(
                day_start=key,
                day=day_label(key, tz),
                delta_ppm=entry["delta"],
                samples=entry["samples"],
                span_sec=entry["span"],
                resets=entry["resets"],
            )
        )
    return tuple(points)


def day_buckets(points: Iterable[BurnPoint]) -> dict[int, int]:
    buckets: dict[int, int] = {}
    for point in points:
        buckets[point.day_start] = buckets.get(point.day_start, 0) + point.delta_ppm
    return buckets


def baseline(
    days: Mapping[int, int],
    *,
    day_start: int,
    baseline_days: int,
    min_days: int,
    tz: Any = None,
) -> tuple[int | None, int]:
    """`day_start`의 **직전** `baseline_days`일 평균(데이터 있는 날만)."""
    window_start = int(day_start) - int(baseline_days) * 86_400
    keys = [key for key in days if window_start < int(key) < int(day_start)]
    used_days = len(keys)
    if used_days < max(1, int(min_days)):
        return None, used_days
    total = sum(int(days[key]) for key in keys)
    average = (total * 2 + used_days) // (2 * used_days)
    return average, used_days


def detect_spike(
    day_ppm: int,
    baseline_ppm: int | None,
    thresholds: Thresholds,
) -> tuple[bool, int, str]:
    """(is_spike, ratio_ppm, severity)."""
    if baseline_ppm is None or int(baseline_ppm) <= 0:
        return False, 0, "notice"
    day = int(day_ppm)
    base = int(baseline_ppm)
    ratio = ratio_ppm(day, base)
    is_spike = day >= mul_ppm(base, thresholds.spike_ratio_ppm) and (
        day - base
    ) >= thresholds.spike_min_delta_ppm
    if not is_spike:
        return False, ratio, "notice"
    severity = "critical" if ratio >= 3_000_000 else "warning"
    return True, ratio, severity


def project(
    remaining_ppm: int,
    burn_day_ppm: int,
    now: int,
) -> tuple[int | None, int | None]:
    """(exhaustion_at, days_left_x1000)."""
    burn = int(burn_day_ppm)
    if burn <= 0:
        return None, None
    remaining = max(0, int(remaining_ppm))
    days_left = (remaining * 1000 * 2 + burn) // (2 * burn)
    exhaustion = int(now) + (remaining * 86_400 * 2 + burn) // (2 * burn)
    return exhaustion, days_left


def _ladder_score(share_ppm: int, events: int) -> int:
    if share_ppm >= 500_000:
        return 80
    if share_ppm >= 300_000:
        return 60
    if share_ppm >= 150_000:
        return 40
    if events > 0:
        return 20
    return 5


def score_causes(
    events: Sequence[Any],
    *,
    day_start: int,
    day_end: int,
    prev_day_ppm: int | None,
    day_ppm: int,
    breaker_open: bool,
    thresholds: Thresholds,
    dup_skipped: int = 0,
) -> tuple[CauseScore, ...]:
    """원인 후보 5개 점수(항상 5개, 내림차순, 동점은 ①→⑤)."""
    day_events = [
        event
        for event in events
        if (at := _field(event, "at")) is not None and int(day_start) <= int(at) < int(day_end)
    ]
    prior_window_start = int(day_start) - 7 * 86_400
    prior_events = [
        event
        for event in events
        if (at := _field(event, "at")) is not None
        and prior_window_start <= int(at) < int(day_start)
    ]
    prior_days = len({int(_field(event, "at")) // 86_400 for event in prior_events})
    events_in_day = len(day_events)

    total_cost = sum(int(_field(event, "cost_nano") or 0) for event in day_events)

    def pool_cost(pool: str) -> tuple[int, int]:
        matched = [event for event in day_events if _field(event, "pool") == pool]
        cost = sum(int(_field(event, "cost_nano") or 0) for event in matched)
        return cost, len(matched)

    def confidence_for() -> str:
        if events_in_day >= 20 and prior_days >= 3:
            return Confidence.HIGH.value
        if events_in_day >= 5:
            return Confidence.MEDIUM.value
        return Confidence.LOW.value

    def pool_share(pool: str) -> tuple[int, int, int]:
        cost, count = pool_cost(pool)
        share = ratio_ppm(cost, total_cost) if total_cost > 0 else 0
        return share, count, cost

    brief_share, brief_events, brief_cost = pool_share("duet-brief")
    routine_share, routine_events, routine_cost = pool_share("duet-routine")

    # ③ 모델·effort 상향
    day_cost_per_event = (total_cost // events_in_day) if events_in_day else 0
    prior_cost = sum(int(_field(event, "cost_nano") or 0) for event in prior_events)
    prior_cost_per_event = (prior_cost // len(prior_events)) if prior_events else 0
    if prior_cost_per_event > 0 and day_cost_per_event > 0:
        ratio = ratio_ppm(day_cost_per_event, prior_cost_per_event)
    else:
        ratio = 0
    if ratio >= 2_000_000:
        effort_score = 80
    elif ratio >= 1_500_000:
        effort_score = 60
    elif ratio >= 1_200_000:
        effort_score = 40
    elif ratio > 0:
        effort_score = 10
    else:
        effort_score = 0
    models = sorted(
        {
            str(_field(event, "model"))
            for event in day_events
            if _field(event, "model")
        }
    )

    # ④ 장문 컨텍스트·캐시 손실
    lost_total = sum(int(_field(event, "lost_tokens") or 0) for event in day_events)
    input_total = sum(int(_field(event, "input_tokens") or 0) for event in day_events)
    lost_share = ratio_ppm(lost_total, input_total + lost_total) if (input_total + lost_total) > 0 else 0
    has_lost = any(_field(event, "lost_tokens") is not None for event in day_events)
    if not has_lost:
        context_score = 5
    elif lost_share >= 300_000:
        context_score = 80
    elif lost_share >= 150_000:
        context_score = 60
    elif lost_share >= 50_000:
        context_score = 40
    else:
        context_score = 10
    sessions = len({str(_field(event, "job")) for event in day_events if _field(event, "job")})

    # ⑤ 재시도 폭주
    job_counts: dict[str, int] = {}
    for event in day_events:
        job = _field(event, "job")
        if job:
            job_counts[str(job)] = job_counts.get(str(job), 0) + 1
    max_job_events = max(job_counts.values()) if job_counts else 0
    top_job = max(job_counts, key=lambda key: (job_counts[key], key)) if job_counts else None
    prior_job_counts: dict[str, int] = {}
    for event in prior_events:
        job = _field(event, "job")
        if job:
            prior_job_counts[str(job)] = prior_job_counts.get(str(job), 0) + 1
    prior_days_safe = max(1, prior_days)
    prior_avg = (prior_job_counts.get(top_job, 0) / prior_days_safe) if top_job else 0.0
    if breaker_open:
        retry_score = 70
    elif top_job and max_job_events >= 3 and max_job_events >= 3 * max(prior_avg, 1.0):
        retry_score = 60
    elif dup_skipped >= 10:
        retry_score = 50
    else:
        retry_score = 5

    candidates: list[tuple[int, CauseScore]] = [
        (
            0,
            CauseScore(
                AnomalyCause.BRIEF_CHECKIN.value,
                _ladder_score(brief_share, brief_events),
                confidence_for(),
                {
                    "share_ppm": brief_share,
                    "events": brief_events,
                    "cost_nano": brief_cost,
                    "prev_day_events": len(
                        [e for e in prior_events if _field(e, "pool") == "duet-brief"]
                    ),
                },
            ),
        ),
        (
            1,
            CauseScore(
                AnomalyCause.WATCH_AUDIT.value,
                _ladder_score(routine_share, routine_events),
                confidence_for(),
                {
                    "share_ppm": routine_share,
                    "events": routine_events,
                    "cost_nano": routine_cost,
                    "prev_day_events": len(
                        [e for e in prior_events if _field(e, "pool") == "duet-routine"]
                    ),
                },
            ),
        ),
        (
            2,
            CauseScore(
                AnomalyCause.MODEL_EFFORT.value,
                effort_score,
                confidence_for(),
                {
                    "cost_per_event_nano": day_cost_per_event,
                    "prior_cost_per_event_nano": prior_cost_per_event,
                    "ratio_ppm": ratio,
                    "models": models,
                },
            ),
        ),
        (
            3,
            CauseScore(
                AnomalyCause.LONG_CONTEXT.value,
                context_score,
                confidence_for(),
                {
                    "lost_tokens": lost_total,
                    "input_tokens": input_total,
                    "lost_share_ppm": lost_share,
                    "sessions": sessions,
                },
            ),
        ),
        (
            4,
            CauseScore(
                AnomalyCause.RETRY_STORM.value,
                retry_score,
                confidence_for(),
                {
                    "breaker_open": bool(breaker_open),
                    "max_job_events": max_job_events,
                    "dup_skipped": int(dup_skipped),
                    "top_job": top_job,
                },
            ),
        ),
    ]
    ordered = sorted(candidates, key=lambda item: (-item[1].score, item[0]))
    return tuple(score for _, score in ordered)


def pick_top(scores: Sequence[CauseScore]) -> tuple[str, str]:
    """(top_cause, confidence). 1위 점수가 20 미만이면 unknown."""
    if not scores:
        return AnomalyCause.UNKNOWN.value, Confidence.LOW.value
    best = scores[0]
    if best.score < 20:
        return AnomalyCause.UNKNOWN.value, Confidence.LOW.value
    return best.cause, best.confidence


def within_window(events: Sequence[Any], start: int, end: int) -> list[Any]:
    return [
        event
        for event in events
        if (at := _field(event, "at")) is not None and int(start) <= int(at) < int(end)
    ]


def total_cost(events: Sequence[Any]) -> int:
    return sum(int(_field(event, "cost_nano") or 0) for event in events)


def remaining_ratio(remaining_ppm: int) -> int:
    return max(0, min(PPM_FULL, int(remaining_ppm)))
