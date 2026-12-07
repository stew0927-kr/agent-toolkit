"""가격표 (§9). 금액은 정수 나노달러(1 USD = 1e9 nano)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Mapping

from .errors import UsageError

NANO_PER_USD = 1_000_000_000
UNITS = "usd_per_million_tokens"

SEED_MODELS: dict[str, dict[str, Any]] = {
    "claude-sonnet-4-6": {"input": 3.00, "cache_read": 0.30, "cache_write": 3.75, "output": 15.00},
    "claude-opus-4-6": {"input": 15.00, "cache_read": 1.50, "cache_write": 18.75, "output": 75.00},
    "claude-haiku-4-5": {"input": 0.80, "cache_read": 0.08, "cache_write": 1.00, "output": 4.00},
    "gpt-5.6": {"input": 1.25, "cache_read": 0.125, "cache_write": None, "output": 10.00},
    "gpt-5.6-mini": {"input": 0.25, "cache_read": 0.025, "cache_write": None, "output": 2.00},
    "free-local": {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0},
}


def usd_per_mtok_to_nano_per_token(value: Any) -> int:
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        raise UsageError("단가가 숫자가 아닙니다: %r" % (value,), code="PG-U007")
    if not dec.is_finite() or dec < 0:
        raise UsageError("단가는 0 이상의 유한수여야 합니다: %r" % (value,), code="PG-U007")
    return int((dec * Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def nano_to_usd_text(nano: int | None) -> str | None:
    """정수 나노달러 → 소수 6자리 문자열(부동소수 없음).

    정밀도를 금액 자릿수에 맞춘다 — 거대 usage(41자리)에서도 `InvalidOperation`을
    내지 않는다(감사 A-05).
    """
    if nano is None:
        return None
    value_int = int(nano)
    sign = "-" if value_int < 0 else ""
    digits = len(str(abs(value_int)))
    with localcontext() as context:
        context.prec = max(28, digits + 12)
        value = Decimal(abs(value_int)) / Decimal(NANO_PER_USD)
        return sign + str(value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class ModelPrice:
    name: str
    input_nano: int
    cache_read_nano: int
    cache_write_nano: int | None      # None = 암묵 캐시(쓰기를 따로 과금하지 않는다)
    output_nano: int

    @property
    def write_nano(self) -> int:
        """`null`이면 `W := I` (감사 M16)."""
        return self.input_nano if self.cache_write_nano is None else self.cache_write_nano

    def to_dict(self) -> dict[str, Any]:
        return {"input": self.input_nano, "cache_read": self.cache_read_nano,
                "cache_write": self.cache_write_nano, "output": self.output_nano}


class PriceTable:
    """단가표. 파일을 주면 **내장 시드를 완전히 대체**한다(부분 병합 아님)."""

    def __init__(self, models: Mapping[str, ModelPrice] | None = None,
                 default: ModelPrice | None = None, version: int = 1,
                 source: str = "default") -> None:
        self.models = dict(models or {})
        self.default = default
        self.version = version
        self.source = source

    # ---- 생성

    @classmethod
    def from_seed(cls) -> "PriceTable":
        models = {}
        for name, spec in SEED_MODELS.items():
            models[name] = _price_from_spec(name, spec)
        return cls(models=models, default=None, version=1, source="default")

    @classmethod
    def load(cls, path: str | Path | None) -> "PriceTable":
        if path is None:
            return cls.from_seed()
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError("가격 파일을 읽을 수 없습니다: %s (%s)" % (path, exc),
                             code="PG-U007")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UsageError("가격 파일이 JSON이 아닙니다: %s" % exc.msg, code="PG-U007")
        if not isinstance(data, Mapping):
            raise UsageError("가격 파일의 최상위가 객체가 아닙니다", code="PG-U007")
        if data.get("unit", UNITS) != UNITS:
            raise UsageError("가격 파일 unit은 %s여야 합니다" % UNITS, code="PG-U007")
        if int(data.get("version", 0) or 0) != 1:
            raise UsageError("가격 파일 version은 1이어야 합니다", code="PG-U007")
        raw_models = data.get("models", {})
        if not isinstance(raw_models, Mapping):
            raise UsageError("가격 파일 models가 객체가 아닙니다", code="PG-U007")
        models: dict[str, ModelPrice] = {}
        for name, spec in raw_models.items():
            if not isinstance(spec, Mapping):
                raise UsageError("모델 %s의 단가가 객체가 아닙니다" % name, code="PG-U007")
            models[str(name)] = _price_from_spec(str(name), spec)
        default = None
        raw_default = data.get("default")
        if isinstance(raw_default, Mapping):
            default = _price_from_spec("default", raw_default)
        return cls(models=models, default=default, version=1, source=str(path))

    # ---- 조회

    def resolve(self, model: str) -> ModelPrice | None:
        """1. 정확 일치 → 2. 벤더 접두 제거 → 3. 가장 긴 접두 → 4. default."""
        if model in self.models:
            return self.models[model]
        tail = model.rsplit("/", 1)[-1]
        if tail in self.models:
            return self.models[tail]
        candidates = [k for k in self.models if model.startswith(k) or tail.startswith(k)]
        if candidates:
            return self.models[max(candidates, key=len)]
        return self.default

    def has(self, model: str) -> bool:
        return self.resolve(model) is not None

    def sha256(self) -> str:
        payload = json.dumps(
            {"version": self.version, "unit": UNITS,
             "models": {k: v.to_dict() for k, v in sorted(self.models.items())},
             "default": self.default.to_dict() if self.default else None},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "unit": UNITS, "source": self.source,
                "models": {k: v.to_dict() for k, v in sorted(self.models.items())},
                "default": self.default.to_dict() if self.default else None}


def _price_from_spec(name: str, spec: Mapping[str, Any]) -> ModelPrice:
    for key in ("input", "cache_read", "output"):
        if key not in spec:
            raise UsageError("모델 %s에 %s 단가가 없습니다" % (name, key), code="PG-U007")
    input_nano = usd_per_mtok_to_nano_per_token(spec["input"])
    read_nano = usd_per_mtok_to_nano_per_token(spec["cache_read"])
    output_nano = usd_per_mtok_to_nano_per_token(spec["output"])
    raw_write = spec.get("cache_write")
    write_nano = None if raw_write is None else usd_per_mtok_to_nano_per_token(raw_write)
    if read_nano > input_nano:
        raise UsageError("모델 %s의 cache_read가 input보다 비쌉니다" % name, code="PG-U007")
    if write_nano is not None and write_nano < read_nano:
        raise UsageError("모델 %s의 cache_write가 cache_read보다 쌉니다" % name, code="PG-U007")
    return ModelPrice(name=name, input_nano=input_nano, cache_read_nano=read_nano,
                      cache_write_nano=write_nano, output_nano=output_nano)


def default_prices() -> PriceTable:
    return PriceTable.from_seed()
