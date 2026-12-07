"""ULID 생성·검증·단조 공장(§3.2, §4.3)."""

from __future__ import annotations

import random
import time

from .constants import TS_MAX
from .errors import InternalError, UsageError
from .timeutil import Clock, SystemClock

ID_LEN = 26
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RAND_MAX = (1 << 80) - 1


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(ALPHABET[value & 0x1F])
        value >>= 5
    chars.reverse()
    return "".join(chars)


def _decode(text: str) -> int:
    value = 0
    for ch in text:
        idx = ALPHABET.find(ch)
        if idx < 0:
            raise UsageError(message=f"invalid ULID character: {ch!r}", code="BM-U006")
        value = (value << 5) | idx
    return value


def build_ulid(ms: int, rand80: int) -> str:
    if ms < 0 or ms >= (1 << 48):
        raise UsageError(message="ULID timestamp out of range", code="BM-U006")
    if rand80 < 0 or rand80 > _RAND_MAX:
        raise UsageError(message="ULID entropy out of range", code="BM-U006")
    return _encode(ms, 10) + _encode(rand80, 16)


def new_ulid(ms: int, entropy: int | None = None) -> str:
    rand = entropy if entropy is not None else random.getrandbits(80)
    return build_ulid(ms, rand)


def is_ulid(text: str) -> bool:
    if not isinstance(text, str) or len(text) != ID_LEN:
        return False
    return all(ch in ALPHABET for ch in text)


def ulid_parts(text: str) -> tuple[int, int]:
    if not is_ulid(text):
        raise UsageError(message=f"invalid ULID: {text!r}", code="BM-U006")
    ms = _decode(text[:10])
    rand = _decode(text[10:])
    return ms, rand


def ulid_ms(text: str) -> int:
    return ulid_parts(text)[0]


class UlidFactory:
    def __init__(self, *, rng: random.Random | None = None,
                 clock: Clock | None = None) -> None:
        self._rng = rng or random.Random()
        self._clock = clock or SystemClock()
        self._last_ms = 0
        self._last_id = ""

    def _rng80(self) -> int:
        return self._rng.getrandbits(80)

    def next(self, ts_ms: int | None = None) -> str:
        return self.next_after(self._last_id or None, ts_ms)

    def next_after(self, prev_id: str | None, ts_ms: int | None = None) -> str:
        now = ts_ms if ts_ms is not None else self._clock.now_ms()
        if prev_id is None:
            ms = max(now, self._last_ms)
            rand = self._rng80()
        else:
            prev_ms, prev_rand = ulid_parts(prev_id)
            ms = max(now, prev_ms)
            if ms == prev_ms:
                rand = prev_rand + 1
            else:
                rand = self._rng80()
            if rand > _RAND_MAX:
                ms, rand = ms + 1, self._rng80()
        # 포화(C-2): 시계에서 온 시각이 상한(2100)을 넘으면 상한으로 붙잡고,
        # 80비트 엔트로피로 단조 증가를 이어 간다. 이미 상한을 넘긴 꼬리가
        # 들어와 있으면(과거 `--id` 오염) 그 시각을 이어 받아 진행한다.
        # 어느 경우에도 "이후 기본 add가 영구히 실패"하지 않는다.
        if ms > TS_MAX:
            if prev_id is not None and prev_ms > TS_MAX:
                ms = prev_ms
                rand = prev_rand + 1
                if rand > _RAND_MAX:
                    ms, rand = ms + 1, self._rng80()
            else:
                ms = TS_MAX
        result = build_ulid(ms, rand)
        if prev_id is not None and result <= prev_id:
            raise InternalError(message="ULID monotonicity violated", code="BM-X002")
        self._last_ms, self._last_id = ms, result
        return result


def now_ms() -> int:
    return time.time_ns() // 1_000_000
