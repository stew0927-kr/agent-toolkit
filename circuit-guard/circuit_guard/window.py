"""슬라이딩 윈도우 집계 — 순수 함수."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .outcome import FAILING_OUTCOMES, Outcome


@dataclass(frozen=True)
class WindowSnapshot:
    calls: int = 0
    failures: int = 0
    slows: int = 0

    @property
    def fail_rate(self) -> float:
        return 0.0 if self.calls == 0 else self.failures / self.calls

    @property
    def slow_rate(self) -> float:
        return 0.0 if self.calls == 0 else self.slows / self.calls

    def as_dict(self) -> dict[str, float]:
        return {
            "calls": self.calls,
            "failures": self.failures,
            "slows": self.slows,
            "fail_rate": self.fail_rate,
            "slow_rate": self.slow_rate,
        }

    @classmethod
    def of(cls, rows: Iterable[Sequence[Any]]) -> "WindowSnapshot":
        calls = failures = slows = 0
        for row in rows:
            outcome, slow = row[0], row[1]
            if outcome not in {o.value for o in SAMPLE_OUTCOMES_SET}:
                continue
            calls += 1
            if outcome in {o.value for o in FAILING_OUTCOMES}:
                failures += 1
            if slow:
                slows += 1
        return cls(calls, failures, slows)


SAMPLE_OUTCOMES_SET = frozenset({Outcome.SUCCESS, Outcome.FAILURE, Outcome.TIMEOUT})


@dataclass(frozen=True)
class SampleRetention:
    """표본 보존 규칙. `count`는 행 수, `time`은 시각 기준(MJ-3)."""

    kind: str = "count"
    rows: int = 200
    seconds: float = 60.0
    guard: float = 60.0
    max_rows: int = 2000

    @classmethod
    def for_spec(cls, spec: Any) -> "SampleRetention":
        if getattr(spec, "kind", "count") == "time":
            size = float(spec.size)
            return cls(kind="time", rows=max(2 * int(size), 200), seconds=size,
                       guard=60.0, max_rows=max(20 * int(size), 2000))
        size = int(spec.size)
        return cls(kind="count", rows=max(2 * size, 200))


def should_open(snapshot: WindowSnapshot, policy: Any) -> bool:
    """`calls >= minimum_calls` 이고 (실패율 또는 느림 비율)이 임계 이상."""
    min_calls = int(getattr(policy, "minimum_calls", 10))
    if snapshot.calls < min_calls:
        return False
    return snapshot.fail_rate >= float(policy.failure_rate) or snapshot.slow_rate >= float(policy.slow_rate)


def open_reason(snapshot: WindowSnapshot, policy: Any) -> str:
    if snapshot.fail_rate >= float(policy.failure_rate):
        return f"failure_rate {snapshot.fail_rate:.0%} >= {float(policy.failure_rate):.0%}"
    return f"slow_rate {snapshot.slow_rate:.0%} >= {float(policy.slow_rate):.0%}"
