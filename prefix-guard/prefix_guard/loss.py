"""손실·절감·미형성 계산 (§9.4). 정수 나노달러만 쓴다."""
from __future__ import annotations

from dataclasses import dataclass

from .pricing import ModelPrice


@dataclass(frozen=True)
class LossEstimate:
    lost_nano: int | None
    saved_nano: int | None
    never_formed_nano: int | None


def estimate_loss(*, lost_tokens: int, prev_prefix_tokens: int,
                  never_formed_tokens: int = 0,
                  observed_read: int | None = None,
                  price: ModelPrice | None = None) -> LossEstimate:
    """`saved = observed*(I-R)`, `lost = lost_tokens*(W-R)`, `never_formed = prefix*(I-R)`.

    단가가 없으면 금액은 **None**이다(0으로 취급하지 않는다 — 거짓 0 금지).
    """
    if price is None:
        return LossEstimate(lost_nano=None, saved_nano=None, never_formed_nano=None)
    input_nano = price.input_nano
    read_nano = price.cache_read_nano
    write_nano = price.write_nano
    lost_nano = max(0, int(lost_tokens)) * max(0, write_nano - read_nano)
    saved_nano = None if observed_read is None else \
        max(0, int(observed_read)) * max(0, input_nano - read_nano)
    never_nano = max(0, int(never_formed_tokens)) * max(0, input_nano - read_nano)
    return LossEstimate(lost_nano=lost_nano, saved_nano=saved_nano,
                        never_formed_nano=never_nano)


def savings(observed_read: int | None, price: ModelPrice | None) -> int | None:
    if price is None or observed_read is None:
        return None
    return max(0, int(observed_read)) * max(0, price.input_nano - price.cache_read_nano)


def never_formed(prefix_tokens: int, price: ModelPrice | None) -> int | None:
    if price is None:
        return None
    return max(0, int(prefix_tokens)) * max(0, price.input_nano - price.cache_read_nano)


def total_lost(pairs_losses: list[int | None]) -> int | None:
    """None(단가 없음)이 하나라도 있으면 합계도 None이다(부분 합으로 속이지 않는다)."""
    if any(v is None for v in pairs_losses):
        return None
    return sum(int(v) for v in pairs_losses if v is not None)
