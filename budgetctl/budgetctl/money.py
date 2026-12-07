"""정수 나노달러 금액 파싱·포맷 (1 USD = 1_000_000_000 nanoUSD)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any

from .errors import MoneyError, UsageError

NANO_PER_USD = 1_000_000_000
MAX_USD = Decimal("1000000")
MAX_AMOUNT_NANO = 1_000_000 * NANO_PER_USD
# ASCII 10진 표기만 허용: "1_000"·"+1"·"1e3"·유니코드 숫자를 거부한다(A13).
_USD_RE = re.compile(r"[0-9]+(?:\.[0-9]{1,9})?\Z")


def parse_usd(value: Any, *, allow_zero: bool = True) -> int:
    """USD 금액 문자열 또는 Decimal을 정수 나노달러로 변환한다.

    단위 없는 int(BC-U008)와 float(BC-U007)은 명시적으로 거절한다.
    """
    if isinstance(value, bool) or isinstance(value, int):
        raise UsageError(
            "단위 없는 int 금액은 허용되지 않습니다 (str/Decimal 또는 *_nano를 사용하세요)",
            code="BC-U008",
        )
    if isinstance(value, float):
        raise UsageError(
            "부동소수점(float) 금액은 정밀도 오차 때문에 허용되지 않습니다",
            code="BC-U007",
        )
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            raise MoneyError("빈 금액 문자열입니다", code="BC-E120")
        if not _USD_RE.match(s):
            raise MoneyError(f"금액 표기는 숫자와 소수점(최대 9자리)만 허용됩니다: {value!r}", code="BC-E120")
        try:
            dec = Decimal(s)
        except InvalidOperation as exc:
            raise MoneyError(f"금액을 해석할 수 없습니다: {value!r}", code="BC-E120") from exc
    else:
        raise UsageError(f"지원하지 않는 금액 타입입니다: {type(value).__name__}", code="BC-U008")

    if not dec.is_finite():
        raise MoneyError(f"유한하지 않은 금액입니다: {value!r}", code="BC-E121")
    if dec < 0 or (not allow_zero and dec == 0):
        raise MoneyError(f"금액 범위 오류: {value!r}", code="BC-E122")
    if dec > MAX_USD:
        raise MoneyError(f"단일 금액 상한($1,000,000) 초과: {value!r}", code="BC-E123")

    scaled = dec * NANO_PER_USD
    if scaled != scaled.to_integral_value():
        raise MoneyError(f"소수점 9자리(1 nanoUSD)를 초과했습니다: {value!r}", code="BC-E120")
    return int(scaled)


def format_usd(nano: int) -> str:
    """정수 나노달러를 불필요한 뒤 0을 줄인 USD 문자열로 포맷한다."""
    neg = nano < 0
    val = abs(int(nano))
    whole, frac = divmod(val, NANO_PER_USD)
    if frac == 0:
        out = f"{whole}.00"
    else:
        frac_str = f"{frac:09d}".rstrip("0")
        if len(frac_str) < 2:
            frac_str = frac_str.ljust(2, "0")
        out = f"{whole}.{frac_str}"
    return f"-{out}" if neg else out


def compute_token_cost_nano(tokens: int, nano_per_million: int) -> int:
    if tokens < 0 or nano_per_million < 0:
        raise MoneyError("토큰 수와 단가는 0 이상이어야 합니다", code="BC-E122")
    return (tokens * nano_per_million + 500_000) // 1_000_000
