"""TYPE_CHECKING 가드 임포트: 정적으로는 순환이지만 런타임 의존은 아니다."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cycle_b import BThing


def use_b(value: "BThing") -> None:
    return None
