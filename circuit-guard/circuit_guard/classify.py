"""분류 함수 별칭 모듈 — `outcome`의 구현을 그대로 노출한다."""

from .outcome import (Classification, classify_exception, classify_status, classify_value,
                      is_slow)

__all__ = ["Classification", "classify_exception", "classify_status", "classify_value", "is_slow"]
