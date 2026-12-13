"""정수 단위 해석·표기 (`docs/PLAN.md` §4.1).

비율은 ppm(`100% = 1_000_000`), 금액은 micro/nano 정수다. 이 모듈에는 `float`이
없고, 입력 해석에만 `Decimal`을 쓰고 즉시 정수로 바꾼다.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext

from .errors import UsageError

PPM_FULL = 1_000_000
PPM_PER_PERCENT = 10_000
MICRO_PER_USD = 1_000_000
NANO_PER_USD = 1_000_000_000
MAX_USD_MICRO = 1_000_000 * MICRO_PER_USD
MAX_USD_NANO = 1_000_000 * NANO_PER_USD
MAX_PCT_DECIMALS = 4
MAX_USD_DECIMALS = 6
MAX_USD_NANO_DECIMALS = 9

_PCT_CHARS = re.compile(r"^[0-9.eE+]+$")
_USD_CHARS = re.compile(r"^[0-9.eE+]+$")
_STEP_PCT = Decimal("0.0001")
_STEP_MICRO = Decimal("0.000001")
_STEP_NANO = Decimal("0.000000001")


def _half_up(numerator: int, denominator: int) -> int:
    """정수 half-up 나눗셈(음수는 내림)."""
    if denominator == 0:
        return 0
    if numerator < 0:
        return -((-numerator * 2 + denominator) // (2 * denominator))
    return (numerator * 2 + denominator) // (2 * denominator)


def _reject_wrong_type(value: object, field: str) -> None:
    if isinstance(value, bool):
        raise UsageError(code="QPG-E120", detail=f"{field}={value!r}")
    if isinstance(value, int):
        raise UsageError(code="QPG-E120", detail=f"{field}={value!r}")
    if isinstance(value, float):
        raise UsageError(code="QPG-E121", detail=f"{field}={value!r}")


def _to_decimal(value: object, *, field: str, pattern: re.Pattern[str], code: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text or "-" in text or not pattern.match(text):
            raise UsageError(code=code, detail=f"{field}={value!r}")
        try:
            return Decimal(text)
        except InvalidOperation:
            raise UsageError(code=code, detail=f"{field}={value!r}") from None
    _reject_wrong_type(value, field)
    raise UsageError(code="QPG-E105", detail=f"{field}={value!r}")


def _quantized(
    value: Decimal,
    step: Decimal,
    *,
    field: str,
    decimals_code: str,
    range_code: str,
    upper: int,
    scale: int,
) -> int:
    if not value.is_finite():
        raise UsageError(code=range_code, detail=f"{field}={value}")
    if value < 0:
        raise UsageError(code=range_code, detail=f"{field}={value}")
    try:
        with localcontext() as ctx:
            ctx.prec = 40
            quantized = value.quantize(step)
    except (InvalidOperation, ValueError):
        raise UsageError(code=range_code, detail=f"{field}={value}") from None
    if quantized != value:
        raise UsageError(code=decimals_code, detail=f"{field}={value}")
    scaled = quantized * scale
    try:
        total = int(scaled)
    except (ValueError, OverflowError):
        raise UsageError(code=range_code, detail=f"{field}={value}") from None
    if total < 0 or total > upper:
        raise UsageError(code=range_code, detail=f"{field}={value}")
    return total


def parse_pct(value: str | Decimal, *, field: str = "pct") -> int:
    """퍼센트 표기(`"42.5"`)를 ppm 정수로. `int`는 `QPG-E120`, `float`은 `QPG-E121`."""
    _reject_wrong_type(value, field)
    decimal = _to_decimal(value, field=field, pattern=_PCT_CHARS, code="QPG-E301")
    if decimal < 0:
        raise UsageError(code="QPG-E301", detail=f"{field}={value!r}")
    if not decimal.is_finite():
        raise UsageError(code="QPG-E301", detail=f"{field}={value!r}")
    return _quantized(
        decimal,
        _STEP_PCT,
        field=field,
        decimals_code="QPG-E303",
        range_code="QPG-E302",
        upper=PPM_FULL,
        scale=PPM_PER_PERCENT,
    )


def parse_usd_micro(value: str | Decimal, *, field: str = "usd") -> int:
    """USD 표기(`"120.5"`)를 micro 정수로. 소수 6자리까지."""
    _reject_wrong_type(value, field)
    decimal = _to_decimal(value, field=field, pattern=_USD_CHARS, code="QPG-E305")
    return _quantized(
        decimal,
        _STEP_MICRO,
        field=field,
        decimals_code="QPG-E303",
        range_code="QPG-E305",
        upper=MAX_USD_MICRO,
        scale=MICRO_PER_USD,
    )


def parse_usd_nano(value: str | Decimal | int, *, field: str = "usd") -> int:
    """USD 표기 또는 정수를 nano 정수로. 소수 9자리까지(추정 비용 해석용)."""
    if isinstance(value, bool):
        raise UsageError(code="QPG-E120", detail=f"{field}={value!r}")
    if isinstance(value, int):
        if value < 0 or value > MAX_USD_NANO:
            raise UsageError(code="QPG-E305", detail=f"{field}={value!r}")
        return value
    _reject_wrong_type(value, field)
    decimal = _to_decimal(value, field=field, pattern=_USD_CHARS, code="QPG-E305")
    return _quantized(
        decimal,
        _STEP_NANO,
        field=field,
        decimals_code="QPG-E303",
        range_code="QPG-E305",
        upper=MAX_USD_NANO,
        scale=NANO_PER_USD,
    )


def parse_ppm(value: int, *, field: str = "ppm") -> int:
    """내부 ppm 값을 검증한다(`*_ppm` 이름 인자·`--weekly-ppm` 전용)."""
    if isinstance(value, bool):
        raise UsageError(code="QPG-E120", detail=f"{field}={value!r}")
    if not isinstance(value, int):
        raise UsageError(code="QPG-E120", detail=f"{field}={value!r}")
    if value < 0 or value > PPM_FULL:
        raise UsageError(code="QPG-E304", detail=f"{field}={value}")
    return value


def check_int(
    value: object,
    *,
    field: str,
    minimum: int | None = None,
    maximum: int | None = None,
    type_code: str = "QPG-E106",
    range_code: str = "QPG-E106",
) -> int:
    """정수 범위 검사(설정·CLI 공용)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError(code=type_code, detail=f"{field}={value!r}")
    if minimum is not None and value < minimum:
        raise UsageError(code=range_code, detail=f"{field}={value} < {minimum}")
    if maximum is not None and value > maximum:
        raise UsageError(code=range_code, detail=f"{field}={value} > {maximum}")
    return value


def format_pct(ppm: int, *, places: int = 2) -> str:
    """`425000` → `'42.50%'` (float 없이 half-up)."""
    places = int(places)
    if places < 0:
        places = 0
    factor = 10**places
    scaled = (int(ppm) * factor * 2 + PPM_PER_PERCENT) // (2 * PPM_PER_PERCENT)
    whole = scaled // factor
    if places == 0:
        return f"{whole}%"
    frac = scaled % factor
    return f"{whole}.{frac:0{places}d}%"


def format_ppm(ppm: int) -> str:
    return f"{int(ppm)}ppm"


def format_usd_micro(micro: int) -> str:
    cents = (int(micro) * 100 * 2 + MICRO_PER_USD) // (2 * MICRO_PER_USD)
    return f"{cents // 100}.{cents % 100:02d}"


def format_usd_nano(nano: int) -> str:
    micro = _half_up(int(nano), 1000)
    return format_usd_micro(micro)


def remaining_ppm(used_ppm: int) -> int:
    rest = PPM_FULL - int(used_ppm)
    if rest < 0:
        return 0
    if rest > PPM_FULL:
        return PPM_FULL
    return rest


def ratio_ppm(part: int, whole: int) -> int:
    """`part/whole`을 ppm으로(half-up). `whole <= 0`이면 0."""
    if whole <= 0:
        return 0
    return _half_up(int(part) * PPM_FULL, int(whole))


def mul_ppm(base_ppm: int, factor_ppm: int) -> int:
    """`base × factor(ppm)` → ppm, half-up."""
    return _half_up(int(base_ppm) * int(factor_ppm), PPM_FULL)


def rate_per_day_ppm(delta_ppm: int, dt_sec: int) -> int:
    """`delta / dt × 86400`. 리셋을 먼저 거른 호출자만 쓴다."""
    if dt_sec <= 0:
        raise ValueError("dt_sec must be positive")
    if delta_ppm < 0:
        raise ValueError("delta_ppm must be non-negative")
    return _half_up(int(delta_ppm) * 86400, int(dt_sec))


def pct_of(used_ppm: int, total_ppm: int = PPM_FULL) -> str:
    return format_pct(used_ppm) if total_ppm == PPM_FULL else f"{used_ppm}/{total_ppm}"
