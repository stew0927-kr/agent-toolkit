"""기준선·드리프트 3축·동결·노후·attention·카운터 (T-BAS-01..27)."""
from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing

import support
from fetch_sentry import detector as D
from fetch_sentry import extractor as E
from fetch_sentry import ledger as L
from fetch_sentry.models import BaselineState, SummaryRun


def contract(**overrides):
    payload = support.contract_dict(**overrides)
    payload["fields"]["price"]["expect_change"] = True
    return support.load_contract(payload)


def page(count: int = 3, *, price: str = "1,000원", titles=None) -> str:
    titles = titles or [f"t{i}" for i in range(count)]
    return support.build_html([support.item_html(t, price, f"p{i}")
                               for i, t in enumerate(titles)])


def extract_of(html: str, contract_obj=None):
    contract_obj = contract_obj or contract()
    return support.extract_items(html, contract_obj)


def baseline_from(result, *, item_count=None, keys=None, structure=None,
                  last_ok="2026-12-10T05:00:00Z", **kwargs):
    return BaselineState(
        present=True, item_count=item_count if item_count is not None
        else len(result.items),
        anchor_hash=result.anchor_hash,
        structure_sha256=structure or result.structure_sha256,
        item_keys=tuple(keys if keys is not None else result.anchors.item_keys),
        last_ok_at=last_ok, field_presence={"title": 1.0, "price": 1.0},
        value_stats={"price": {"distinct": 3, "last": 1000, "unit": "KRW"}},
        **kwargs)


def judge(html: str, *, contract_obj=None, baseline=None, previous=(), **kwargs):
    return support.judge_html(html, contract_obj or contract(), baseline=baseline,
                              previous=previous, **kwargs)


def codes(report):
    return support.codes(report)


def subs(report):
    return support.sub_codes(report)


class BaselineTests(unittest.TestCase):
    def test_bas01_first_ok_creates_baseline(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html", page(3))
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 0, out)
            state = L.load_baseline(tmp / "l.db", "t")
            self.assertTrue(state.present)
            self.assertEqual(state.item_count, 3)

    def test_bas02_first_failure_has_no_baseline(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "e.html", "<p>없음</p>")
            code, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "e.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 11)
            self.assertFalse(L.load_baseline(tmp / "l.db", "t").present)

    def test_bas03_success_after_failure(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "e.html", "<p>없음</p>")
            support.write_text(tmp / "p.html", page(3))
            support.run_cli(["check", "--target", "t", "--html", "e.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            state = L.load_baseline(tmp / "l.db", "t")
            self.assertTrue(state.present)
            self.assertEqual(state.consecutive_fail, 0)

    def test_bas04_count_drop(self):
        result = extract_of(page(12))
        base = baseline_from(result, item_count=12)
        report = judge(page(4), baseline=base)
        self.assertIn("F008", codes(report))
        self.assertIn("-8", [f.detail for f in report.findings if f.code == "F008"][0])

    def test_bas05_count_growth(self):
        result = extract_of(page(12))
        base = baseline_from(result, item_count=12)
        report = judge(page(20), baseline=base)
        self.assertIn("F008", codes(report))

    def test_bas06_small_change_ok(self):
        result = extract_of(page(12))
        base = baseline_from(result, item_count=12)
        report = judge(page(10), baseline=base)
        self.assertNotIn("F008", codes(report))

    def test_bas07_anchor_jaccard_low(self):
        result = extract_of(page(3, titles=["a", "b", "c"]))
        base = baseline_from(result, item_count=3)
        report = judge(page(3, titles=["x", "y", "z"]), baseline=base)
        self.assertIn("F009", codes(report))

    def test_bas08_anchor_jaccard_high(self):
        result = extract_of(page(3, titles=["a", "b", "c"]))
        base = baseline_from(result, item_count=3,
                             keys=result.anchors.item_keys + ("extra",))
        report = judge(page(3, titles=["a", "b", "c"]), baseline=base)
        self.assertNotIn("F009", codes(report))

    def test_bas09_record_key_stable(self):
        payload = support.contract_dict(record_key="title")
        payload["fields"]["price"]["expect_change"] = True
        contract_obj = support.load_contract(payload)
        first = extract_of(page(2, price="1,000원", titles=["a", "b"]), contract_obj)
        second = extract_of(page(2, price="9,000원", titles=["a", "b"]), contract_obj)
        self.assertEqual(first.anchors.item_keys, second.anchors.item_keys)

    def test_bas10_price_change_keeps_anchor_key(self):
        first = extract_of(page(1, price="189,000원"))
        second = extract_of(page(1, price="219,000원"))
        self.assertEqual(first.anchors.item_keys, second.anchors.item_keys)

    def test_bas11_small_baseline_skips_drift(self):
        result = extract_of(page(2))
        base = baseline_from(result, item_count=2)
        report = judge(page(1), baseline=base)
        self.assertNotIn("F008", codes(report))

    def test_bas12_no_baseline_no_drift(self):
        report = judge("<p>없음</p>")
        self.assertEqual(codes(report), ["F001"])

    def test_bas13_structure_changed(self):
        result = extract_of(page(3))
        base = baseline_from(result, structure="f" * 64)
        report = judge(page(3), baseline=base)
        self.assertIn("F010", codes(report))
        self.assertIn("structure", subs(report))

    def test_bas14_field_removed(self):
        result = extract_of(page(3))
        base = baseline_from(result, structure="a" * 64)
        report = judge(page(3), baseline=base)
        self.assertIn("F010", codes(report))

    def test_bas15_anchor_drift_suppresses_structure(self):
        result = extract_of(page(3, titles=["a", "b", "c"]))
        base = baseline_from(result, structure="b" * 64)
        report = judge(page(3, titles=["x", "y", "z"]), baseline=base)
        self.assertIn("F009", codes(report))
        self.assertNotIn("F010", codes(report))

    def test_bas16_value_only_change(self):
        result = extract_of(page(3, price="1,000원"))
        base = baseline_from(result)
        report = judge(page(3, price="2,000원"), baseline=base)
        self.assertNotIn("F010", codes(report))

    def test_bas17_truncated_items(self):
        report = judge(page(12), contract_obj=contract(max_items=5))
        self.assertIn("too_many", subs(report))

    def test_bas18_frozen_value(self):
        html = page(1, price="1,000원")
        result = extract_of(html)
        key = result.anchors.item_keys[0]
        previous = tuple(SummaryRun(run_id=i, at="2026-12-10T00:00:00Z", exit=D.Exit.OK,
                                    item_count=1, body_sha256="x",
                                    values={"price": {key: "KRW:1000"}})
                         for i in range(4))
        base = baseline_from(result, last_ok="2026-12-10T05:00:00Z")
        report = judge(html, baseline=base, previous=previous)
        self.assertIn("F014", codes(report))
        self.assertIn("frozen", subs(report))

    def test_bas19_frozen_distinct_one(self):
        html = page(1, price="1,000원")
        result = extract_of(html)
        key = result.anchors.item_keys[0]
        previous = tuple(SummaryRun(run_id=i, at="2026-12-10T00:00:00Z", exit=D.Exit.OK,
                                    item_count=1, body_sha256="x",
                                    values={"price": {key: "KRW:1000"}})
                         for i in range(4))
        base = baseline_from(result)
        base = BaselineState(**{**{f: getattr(base, f) for f in base.__slots__},
                                "value_stats": {"price": {"distinct": 1, "last": 1000}}})
        report = judge(html, baseline=base, previous=previous)
        self.assertNotIn("F014", codes(report))

    def test_bas20_expect_change_false(self):
        payload = support.contract_dict()
        contract_obj = support.load_contract(payload)
        html = page(1)
        result = extract_of(html, contract_obj)
        key = result.anchors.item_keys[0]
        previous = tuple(SummaryRun(run_id=i, at="2026-12-10T00:00:00Z", exit=D.Exit.OK,
                                    item_count=1, body_sha256="x",
                                    values={"price": {key: "KRW:1000"}})
                         for i in range(4))
        report = judge(html, contract_obj=contract_obj,
                       baseline=baseline_from(result), previous=previous)
        self.assertNotIn("F014", codes(report))

    def test_bas21_same_content_mentioned(self):
        html = page(1, price="1,000원")
        result = extract_of(html)
        key = result.anchors.item_keys[0]
        previous = tuple(SummaryRun(run_id=i, at="2026-12-10T00:00:00Z", exit=D.Exit.OK,
                                    item_count=1, body_sha256="x", same_content=True,
                                    values={"price": {key: "KRW:1000"}})
                         for i in range(4))
        report = judge(html, baseline=baseline_from(result), previous=previous)
        detail = [f.detail for f in report.findings if f.code == "F014"][0]
        self.assertIn("page unchanged", detail)

    def test_bas22_no_items_no_frozen(self):
        contract_obj = contract()
        ctx = D.RunContext(baseline=BaselineState(present=True, item_count=1),
                           previous_runs=(), now=support.fixed_now())
        result = E.ExtractResult(items=(), anchors=E.Anchors("li", 0, 0, (), (), ()),
                                 methods={}, structure_sha256="0" * 64,
                                 anchor_hash="0" * 64)
        self.assertEqual(D.check_values(result, contract_obj, ctx, support.policy_obj(),
                                        support.signals()), [])

    def test_bas23_stale_baseline(self):
        result = extract_of(page(4, price="0원"))
        base = baseline_from(result, item_count=4, last_ok="2026-12-09T13:00:00Z")
        report = judge(page(4, price="0원"), baseline=base)
        self.assertIn("F017", codes(report))
        self.assertEqual(int(report.exit), 15)

    def test_bas24_no_baseline_no_stale(self):
        report = judge(page(3))
        self.assertNotIn("F017", codes(report))

    def test_bas25_fail_streak_attention(self):
        result = extract_of(page(3))
        base = baseline_from(result, consecutive_fail=2)
        report = judge("<p>없음</p>", baseline=base)
        self.assertEqual(int(report.exit), 11)
        self.assertTrue(report.needs_attention)
        self.assertEqual(report.metrics.consecutive_fail, 3)

    def test_bas26_stale_and_empty(self):
        result = extract_of(page(3))
        base = baseline_from(result, consecutive_fail=2,
                             last_ok="2026-12-09T13:00:00Z")
        report = judge("<p>없음</p>", baseline=base)
        self.assertIn("F017", codes(report))
        self.assertIn("F001", codes(report))
        self.assertEqual(int(report.exit), 11)

    def test_bas27_total_runs_monotonic(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract_obj = contract()
            support.register(db, contract_obj)
            L.record_run(db, support.make_record(
                contract_obj, update_baseline=support.baseline_update(contract_obj)))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fetch_baselines SET total_runs=0")
                    conn.execute("COMMIT")


if __name__ == "__main__":
    unittest.main()
