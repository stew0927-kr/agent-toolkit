"""모델 단가표 및 토큰 기반 추정 (단가 미등록 모델은 기본 거절)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .errors import PricingError
from .money import compute_token_cost_nano, parse_usd

# 구조 검증 및 테스트용 기본 시드 (실제 청구 단가와 다를 수 있으므로 운영 시 price set으로 갱신)
DEFAULT_PRICING: dict[str, dict[str, int]] = {
    "free-local": {"input_nano_per_1m": 0, "output_nano_per_1m": 0},
    "test-model-a": {"input_nano_per_1m": 1_000_000_000, "output_nano_per_1m": 2_000_000_000},
    "gpt-4o-mini": {"input_nano_per_1m": 150_000_000, "output_nano_per_1m": 600_000_000},
    "claude-3-5-haiku": {"input_nano_per_1m": 800_000_000, "output_nano_per_1m": 4_000_000_000},
}


def normalize_model(model: Any) -> str:
    """모델명 앞뒤 공백을 제거하고 빈 이름·비문자열을 거절한다(A4)."""
    if not isinstance(model, str):
        raise PricingError(f"모델명은 문자열이어야 합니다: {model!r}", code="BC-E201")
    name = model.strip()
    if not name:
        raise PricingError("모델명이 비어 있습니다", code="BC-E201")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise PricingError(f"모델명에 제어문자를 쓸 수 없습니다: {model!r}", code="BC-E201")
    return name


@dataclass(frozen=True)
class ModelPrice:
    model: str
    input_nano_per_1m: int
    output_nano_per_1m: int

    def estimate_nano(self, input_tokens: int, output_tokens: int) -> int:
        return compute_token_cost_nano(input_tokens, self.input_nano_per_1m) + compute_token_cost_nano(
            output_tokens, self.output_nano_per_1m
        )


class PricingTable:
    def __init__(self, entries: dict[str, dict[str, int]] | None = None) -> None:
        self._prices: dict[str, ModelPrice] = {}
        src = entries if entries is not None else DEFAULT_PRICING
        for name, row in src.items():
            key = normalize_model(name)
            self._prices[key] = ModelPrice(
                model=key,
                input_nano_per_1m=int(row["input_nano_per_1m"]),
                output_nano_per_1m=int(row["output_nano_per_1m"]),
            )

    @classmethod
    def from_file(cls, path: Path | None) -> "PricingTable":
        table = cls()
        if path is not None and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for name, row in data.items():
                    if isinstance(row, dict):
                        inp = row.get("input_nano_per_1m")
                        outp = row.get("output_nano_per_1m")
                        if inp is None and "input_usd_per_1m" in row:
                            inp = parse_usd(str(row["input_usd_per_1m"]))
                        if outp is None and "output_usd_per_1m" in row:
                            outp = parse_usd(str(row["output_usd_per_1m"]))
                        if inp is not None and outp is not None:
                            table.set_price(name, int(inp), int(outp))
        return table

    def has(self, model: str) -> bool:
        return normalize_model(model) in self._prices

    def get(self, model: str) -> ModelPrice:
        name = normalize_model(model)
        if name not in self._prices:
            raise PricingError(f"단가표에 등록되지 않은 모델입니다: {name!r}", code="BC-E201")
        return self._prices[name]

    def entries(self) -> list[ModelPrice]:
        return [self._prices[name] for name in sorted(self._prices)]

    def set_price(self, model: str, input_nano_per_1m: int, output_nano_per_1m: int) -> None:
        if input_nano_per_1m < 0 or output_nano_per_1m < 0:
            raise PricingError("단가는 0 이상이어야 합니다", code="BC-E202")
        name = normalize_model(model)
        self._prices[name] = ModelPrice(name, int(input_nano_per_1m), int(output_nano_per_1m))
