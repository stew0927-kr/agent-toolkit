"""가격·손실 (§9) 테스트 — 정수 나노달러."""
from __future__ import annotations

import os
import unittest
from decimal import Decimal

from prefix_guard.errors import UsageError
from prefix_guard.loss import estimate_loss, never_formed, savings
from prefix_guard.pricing import (ModelPrice, PriceTable, usd_per_mtok_to_nano_per_token)
from support import run_cli, temp_dir, write_json, write_jsonl, record

GOOD = {
    "version": 1, "unit": "usd_per_million_tokens", "default": None,
    "models": {
        "claude-sonnet-4-6": {"input": 3.00, "cache_read": 0.30, "cache_write": 3.75,
                              "output": 15.00},
        "gpt-5.6": {"input": 1.25, "cache_read": 0.125, "cache_write": None,
                    "output": 10.00},
    },
}


class TestPricingLoss(unittest.TestCase):
    def test_nano_conversion(self) -> None:
        self.assertEqual(usd_per_mtok_to_nano_per_token(Decimal("3.00")), 3000)
        self.assertEqual(usd_per_mtok_to_nano_per_token(Decimal("0.30")), 300)
        self.assertEqual(usd_per_mtok_to_nano_per_token(Decimal("3.75")), 3750)
        self.assertEqual(usd_per_mtok_to_nano_per_token(Decimal("1.5625")), 1563)
        self.assertEqual(usd_per_mtok_to_nano_per_token(Decimal("0.125")), 125)

    def test_price_file_load(self) -> None:
        path = write_json(os.path.join(temp_dir(), "prices.json"), GOOD)
        table = PriceTable.load(path)
        self.assertIn("claude-sonnet-4-6", table.models)
        self.assertEqual(table.models["claude-sonnet-4-6"].input_nano, 3000)
        self.assertIsNone(table.models["gpt-5.6"].cache_write_nano)
        self.assertEqual(len(table.models), 2)          # 시드를 대체한다

    def test_price_negative_rejected(self) -> None:
        bad = {"version": 1, "unit": "usd_per_million_tokens",
               "models": {"m": {"input": -1, "cache_read": 0, "output": 0}}}
        path = write_json(os.path.join(temp_dir(), "bad.json"), bad)
        with self.assertRaises(UsageError) as ctx:
            PriceTable.load(path)
        self.assertEqual(ctx.exception.code, "PG-U007")

    def test_cache_read_gt_input_rejected(self) -> None:
        bad = {"version": 1, "unit": "usd_per_million_tokens",
               "models": {"m": {"input": 1, "cache_read": 2, "output": 1}}}
        path = write_json(os.path.join(temp_dir(), "bad2.json"), bad)
        with self.assertRaises(UsageError):
            PriceTable.load(path)

    def test_cache_write_null_uses_input(self) -> None:
        table = PriceTable.load(None)
        price = table.resolve("gpt-5.6")
        self.assertIsNone(price.cache_write_nano)
        self.assertEqual(price.write_nano, price.input_nano)
        estimate = estimate_loss(lost_tokens=1000, prev_prefix_tokens=1000,
                                 price=price)
        self.assertEqual(estimate.lost_nano, 1000 * (1250 - 125))

    def test_resolve_exact(self) -> None:
        table = PriceTable.load(None)
        self.assertEqual(table.resolve("claude-sonnet-4-6").input_nano, 3000)

    def test_resolve_vendor_prefix(self) -> None:
        table = PriceTable.load(None)
        self.assertEqual(table.resolve("anthropic/claude-opus-4-6").input_nano, 15000)

    def test_resolve_longest_prefix(self) -> None:
        models = {"gpt-5": {"input": 1, "cache_read": 0, "output": 1},
                  "gpt-5.6-mini": {"input": 2, "cache_read": 0, "output": 1}}
        table = PriceTable(models={name: ModelPrice(name, int(spec["input"]) * 1000, 0,
                                                    None, 1000)
                                   for name, spec in models.items()})
        self.assertEqual(table.resolve("gpt-5.6-mini-2026-01").input_nano, 2000)
        self.assertEqual(table.resolve("gpt-5.6").input_nano, 1000)

    def test_resolve_default(self) -> None:
        default = ModelPrice("default", 1000, 100, None, 2000)
        table = PriceTable(models={}, default=default)
        self.assertIs(table.resolve("unknown-model"), default)

    def test_resolve_none(self) -> None:
        table = PriceTable.load(None)
        self.assertIsNone(table.resolve("completely-unknown"))
        estimate = estimate_loss(lost_tokens=10, prev_prefix_tokens=10,
                                 price=None)
        self.assertIsNone(estimate.lost_nano)
        self.assertIsNone(estimate.saved_nano)

    def test_saved_formula(self) -> None:
        price = PriceTable.load(None).resolve("claude-sonnet-4-6")
        self.assertEqual(savings(3400, price), 3400 * (3000 - 300))
        self.assertIsNone(savings(None, price))
        self.assertEqual(savings(10, None), None)

    def test_lost_formula(self) -> None:
        price = PriceTable.load(None).resolve("claude-sonnet-4-6")
        estimate = estimate_loss(lost_tokens=1467, prev_prefix_tokens=1471,
                                 observed_read=0, price=price)
        self.assertEqual(estimate.lost_nano, 1467 * (3750 - 300))
        zero = estimate_loss(lost_tokens=0, prev_prefix_tokens=100, observed_read=0,
                             price=price)
        self.assertEqual(zero.lost_nano, 0)

    def test_lost_implicit_cache(self) -> None:
        price = PriceTable.load(None).resolve("gpt-5.6")
        estimate = estimate_loss(lost_tokens=500, prev_prefix_tokens=500,
                                 observed_read=0, price=price)
        self.assertEqual(estimate.lost_nano, 500 * (1250 - 125))

    def test_never_formed(self) -> None:
        price = PriceTable.load(None).resolve("claude-sonnet-4-6")
        self.assertEqual(never_formed(1000, price), 1000 * (3000 - 300))
        estimate = estimate_loss(lost_tokens=0, prev_prefix_tokens=1000,
                                 never_formed_tokens=1000, price=price)
        self.assertEqual(estimate.never_formed_nano, 1000 * 2700)

    def test_free_model_zero(self) -> None:
        price = PriceTable.load(None).resolve("free-local")
        estimate = estimate_loss(lost_tokens=1000, prev_prefix_tokens=1000,
                                 observed_read=100, price=price)
        self.assertEqual((estimate.lost_nano, estimate.saved_nano), (0, 0))

    def test_strict_prices(self) -> None:
        path = write_jsonl(os.path.join(temp_dir(), "s.jsonl"),
                           [record(model="mystery-model", usage=None)])
        code, out, err = run_cli(["analyze", path, "--strict-prices"])
        self.assertEqual(code, 1)
        self.assertIn("PG-U008", err)
        code2, _out2, _err2 = run_cli(["analyze", path])
        self.assertEqual(code2, 0)

    def test_large_int_no_overflow(self) -> None:
        price = PriceTable.load(None).resolve("claude-opus-4-6")
        estimate = estimate_loss(lost_tokens=10_000_000, prev_prefix_tokens=10_000_000,
                                 observed_read=0, price=price)
        self.assertIsInstance(estimate.lost_nano, int)
        from prefix_guard.pricing import nano_to_usd_text
        self.assertEqual(nano_to_usd_text(12_345_000_000), "12.345000")


if __name__ == "__main__":
    unittest.main()
