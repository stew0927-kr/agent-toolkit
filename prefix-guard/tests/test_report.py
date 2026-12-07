"""집계·렌더 (§10.4·§11.9) 테스트."""
from __future__ import annotations

import json
import unittest

from prefix_guard.audit import RunBundle
from prefix_guard.models import Gate, Policy, Severity, Totals
from prefix_guard.report import (analysis_to_dict, render_analysis_md,
                                 render_analysis_text, render_report_text,
                                 summarize)
from support import run_cli, temp_dir, write_jsonl, record


def request(ts: str, cause: str = "ok", *, cached: int = 500, total: int = 1000,
            model: str = "claude-sonnet-4-6", session: str = "s-1",
            lost: int = 0, lost_nano: int = 0, saved_nano: int = 0,
            reconciliation: str = "consistent", valid: bool = True):
    return {"session": session, "model": model, "cause": cause, "ts": ts,
            "usage": {"valid": valid, "input_total": total, "cached_read": cached},
            "lost": lost, "lost_nano": lost_nano, "saved_nano": saved_nano,
            "never_formed": 0, "reconciliation": reconciliation}


def bundle(rid: str, requests, *, finished: str = "2026-12-08T03:00:00Z",
           incomplete: bool = False) -> RunBundle:
    item = RunBundle(rid, {"started_at": "2026-12-08T02:00:00Z"}, "x")
    item.requests = list(requests)
    item.end = None if incomplete else {"finished_at": finished}
    return item


class TestReport(unittest.TestCase):
    def test_empty(self) -> None:
        data = summarize([])
        self.assertEqual(data["totals"]["requests"], 0)
        self.assertIsNone(data["totals"]["hit_rate"])
        self.assertEqual(data["runs"], 0)
        self.assertIn("prefix-guard", render_report_text(data))

    def test_weighted_hit_rate(self) -> None:
        data = summarize([bundle("r1", [
            request("2026-12-08T02:01:00Z", cached=900, total=1000),
            request("2026-12-08T02:02:00Z", cached=100, total=200)])])
        self.assertAlmostEqual(data["totals"]["hit_rate"], 1000 / 1200)
        self.assertAlmostEqual(data["totals"]["hit_rate_mean"], (0.9 + 0.5) / 2)

    def test_by_cause(self) -> None:
        data = summarize([bundle("r1", [
            request("2026-12-08T02:01:00Z", "ok"),
            request("2026-12-08T02:02:00Z", "tools-order"),
            request("2026-12-08T02:03:00Z", "tools-order")])], by="cause")
        self.assertEqual(data["totals"]["by_cause"]["tools-order"], 2)
        self.assertEqual(data["totals"]["breaks"], 2)
        self.assertEqual(data["group_by"], "cause")
        self.assertEqual(data["groups"][0]["key"], "tools-order")

    def test_by_model(self) -> None:
        data = summarize([bundle("r1", [
            request("2026-12-08T02:01:00Z", model="claude-sonnet-4-6"),
            request("2026-12-08T02:02:00Z", model="gpt-5.6")])], by="model")
        keys = {group["key"] for group in data["groups"]}
        self.assertEqual(keys, {"claude-sonnet-4-6", "gpt-5.6"})

    def test_by_day_utc(self) -> None:
        data = summarize([bundle("r1", [
            request("2026-12-07T23:59:00Z"),
            request("2026-12-08T00:01:00Z"),
            request("2026-12-08T05:00:00Z")])], by="day")
        keys = [group["key"] for group in data["groups"]]
        self.assertEqual(sorted(keys), ["2026-12-07", "2026-12-08"])

    def test_since_until(self) -> None:
        bundles = [bundle("r1", [
            request("2026-12-07T23:00:00Z"),
            request("2026-12-08T02:00:00Z"),
            request("2026-12-08T05:00:00Z")])]
        data = summarize(bundles, since="2026-12-08T00:00:00Z",
                         until="2026-12-08T03:00:00Z")
        self.assertEqual(data["totals"]["requests"], 1)

    def test_exclude_partial(self) -> None:
        bundles = [bundle("r1", [request("2026-12-08T02:01:00Z")], incomplete=True),
                   bundle("r2", [request("2026-12-08T02:02:00Z")])]
        data = summarize(bundles)
        self.assertEqual(data["runs"], 1)
        self.assertEqual(data["runs_ignored_incomplete"], 1)
        included = summarize(bundles, include_partial=True)
        self.assertEqual(included["totals"]["requests"], 2)

    def test_no_dedupe(self) -> None:
        first = bundle("same", [request("2026-12-08T02:01:00Z")],
                       finished="2026-12-08T02:10:00Z")
        second = bundle("same", [request("2026-12-08T02:02:00Z")] * 2,
                        finished="2026-12-08T02:20:00Z")
        self.assertEqual(summarize([first, second])["totals"]["requests"], 2)
        self.assertEqual(summarize([first, second], dedupe=False)["totals"]["requests"], 3)

    def test_p50_cap(self) -> None:
        requests = [request("2026-12-08T02:0%d:00Z" % index, cached=index * 100,
                            total=1000) for index in range(1, 5)]
        capped = summarize([bundle("r1", requests)], max_records=2)
        self.assertIsNone(capped["totals"]["hit_rate_p50"])
        self.assertTrue(any("PG-W006" in warning for warning in capped["warnings"]))
        full = summarize([bundle("r1", requests)])
        self.assertIsNotNone(full["totals"]["hit_rate_p50"])

    def test_json_shape(self) -> None:
        data = summarize([bundle("r1", [request("2026-12-08T02:01:00Z")])])
        self.assertEqual(set(data), {"tool", "version", "runs", "runs_ignored_incomplete",
                                     "window", "totals", "group_by", "groups", "warnings"})
        self.assertIsInstance(data["totals"]["lost_usd"], str)
        json.dumps(data, ensure_ascii=False)

    def test_json_shape_matches_dataclasses(self) -> None:
        work = temp_dir()
        path = write_jsonl("%s/snap.jsonl" % work,
                           [record(ts="2026-12-08T02:27:57Z"),
                            record(ts="2026-12-08T02:28:57Z")])
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        mapping = {"lost_usd": "lost_nano", "saved_usd": "saved_nano",
                   "never_formed_usd": "never_formed_nano",
                   "findings": "findings_by_severity"}
        json_fields = {mapping.get(key, key) for key in payload["totals"]}
        missing = set(Totals.__dataclass_fields__) - json_fields
        self.assertEqual(missing, set(), missing)
        self.assertIn("hit_rate", payload["totals"])
        self.assertIn("run_id", payload)
        self.assertIn("gate", payload)

    def test_text_and_md_render(self) -> None:
        work = temp_dir()
        path = write_jsonl("%s/snap.jsonl" % work,
                           [record(ts="2026-12-08T02:27:57Z"),
                            record(ts="2026-12-08T02:28:57Z")])
        code, out, _err = run_cli(["analyze", path])
        self.assertIn("prefix-guard", out)
        self.assertIn("findings", out)
        code2, md, _err2 = run_cli(["analyze", path, "--format", "md"])
        self.assertIn("| 항목 | 값 |", md)


if __name__ == "__main__":
    unittest.main()
