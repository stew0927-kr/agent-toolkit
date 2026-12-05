"""시계 — 지속 시간은 monotonic, 영속 만료 시각은 wall epoch float.

`time.time()`/`time.monotonic()` 직접 호출은 이 모듈 밖에서 금지한다(T97).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def monotonic(self) -> float: ...

    def wall(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class RealClock:
    """실제 시계. 프로덕션 경로."""

    __slots__ = ()

    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    def __repr__(self) -> str:  # pragma: no cover - 표시용
        return "RealClock()"


@dataclass
class ManualClock:
    """결정론 테스트용. `sleep()`은 즉시 두 시계를 함께 진행시킨다."""

    mono: float = 1000.0
    wall_time: float = 1_800_000_000.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.mono

    def wall(self) -> float:
        return self.wall_time

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.sleeps.append(seconds)
            self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall_time += seconds

    def jump_wall(self, delta: float) -> None:
        """벽시계만 점프(monotonic은 그대로) — 스큐 테스트."""
        self.wall_time += delta

    def set_wall(self, value: float) -> None:
        self.wall_time = value


@dataclass(frozen=True)
class Session:
    """프로세스 세션 — 프로브 소유자·lease 소유자 id."""

    boot_id: str
    started_wall: float
    started_mono: float

    @classmethod
    def new(cls, clock: Clock) -> "Session":
        return cls(uuid.uuid4().hex, clock.wall(), clock.monotonic())
