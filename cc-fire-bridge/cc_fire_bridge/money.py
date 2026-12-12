"""microUSD 정수 화폐. float 산술 금지 (L1)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .errors import CfbError

MICRO_PER_USD = 1_000_000
MAX_USD = Decimal("1000000")
MAX_MICROS = 1_000_000 * MICRO_PER_USD
_USD_RE = re.compile(r"[0-9]+(?:\.[0-9]{1,12})?\Z")
_USD_ANY_DECIMALS_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?\Z")
_MICRO = Decimal(1).scaleb(-6)


def _to_decimal(value: str | Decimal) -> Decimal:
    if isinstance(value, bool) or isinstance(value, (int, float)):
        raise CfbError("CFB-E104", detail=f"금액은 문자열·Decimal만 됩니다: {type(value).__name__}")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("-") and _USD_ANY_DECIMALS_RE.match(text[1:]):
            raise CfbError("CFB-E121", detail=f"음수: {text[:40]}")
        if not _USD_RE.match(text):
            if _USD_ANY_DECIMALS_RE.match(text):
                raise CfbError("CFB-E120", detail=f"소수 12자리 초과: {text[:40]}")
            raise CfbError("CFB-E104", detail=f"10진 문자열이 아닙니다: {text[:40]}")
        try:
            return Decimal(text)
        except InvalidOperation:
            raise CfbError("CFB-E104", detail=text[:40])
    raise CfbError("CFB-E104", detail=f"금액 타입: {type(value).__name__}")


def _check_range(micros: int) -> int:
    if micros < 0 or micros > MAX_MICROS:
        raise CfbError("CFB-E121", detail=f"{micros} microUSD")
    return micros


def parse_usd(value: str | Decimal, *, allow_zero: bool = True) -> int:
    dec = _to_decimal(value)
    if dec < 0:
        raise CfbError("CFB-E121", detail=f"음수: {value}")
    if dec > MAX_USD:
        raise CfbError("CFB-E121", detail=f"상한 초과: {value}")
    if dec == 0 and not allow_zero:
        raise CfbError("CFB-E121", detail="0은 허용되지 않습니다")
    scaled = dec.scaleb(6)
    if scaled != scaled.to_integral_value():
        raise CfbError("CFB-E120",
                       detail=f"{value} 은 microUSD 정수로 표현되지 않습니다")
    return _check_range(int(scaled))


def format_micros(micros: int) -> str:
    if not isinstance(micros, int) or isinstance(micros, bool):
        raise CfbError("CFB-E104", detail="microUSD는 int만 됩니다")
    sign = "-" if micros < 0 else ""
    value = abs(int(micros))
    whole, frac = divmod(value, MICRO_PER_USD)
    frac_str = f"{frac:06d}".rstrip("0")
    if len(frac_str) < 2:
        frac_str = frac_str.ljust(2, "0")
    return f"{sign}{whole}.{frac_str}"


def micros_to_arg(micros: int) -> str:
    return format_micros(micros)


def from_json_number(value: Decimal, *, field: str = "total_cost_usd") -> tuple[int, bool]:
    if isinstance(value, bool) or isinstance(value, (int, float)):
        raise CfbError("CFB-E121", detail=f"{field}: 숫자 타입 {type(value).__name__}")
    if not isinstance(value, Decimal):
        raise CfbError("CFB-E121", detail=f"{field}: Decimal 아님")
    if not value.is_finite():
        raise CfbError("CFB-E121", detail=f"{field}: 유한하지 않음")
    if value < 0:
        raise CfbError("CFB-E121", detail=f"{field}: 음수")
    if value > MAX_USD:
        raise CfbError("CFB-E121", detail=f"{field}: 상한 초과")
    rounded = value.quantize(_MICRO, rounding=ROUND_HALF_UP)
    was_rounded = rounded != value
    micros = int(rounded.scaleb(6).to_integral_value())
    return _check_range(micros), was_rounded


def validate_micros(micros: int, *, field: str = "micros") -> int:
    if not isinstance(micros, int) or isinstance(micros, bool):
        raise CfbError("CFB-E104", detail=f"{field}: int 아님")
    return _check_range(micros)
