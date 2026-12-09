"""test_trace.py — T01~T23: 어댑터·4지표·경계·실패·재기록."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from hobble_audit import ledger, trace
from hobble_audit.errors import InputError
from hobble_audit.models import Policy

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "traces"


def write_trace(tmp: Path, lines, name: str = "t.jsonl") -> Path:
    path = Path(tmp) / name
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def summarize(path: Path, *, window: int = 5, **kwargs):
    policy = Policy(root=path.parent, db_path=path.parent / "x.db", **kwargs)
    stats = trace.TraceStats()
    events = list(trace.iter_events(path, policy, stats=stats))
    fmt = policy.trace_format if policy.trace_format != "auto" else "neutral"
    summary = trace.summarize_trace(events, window=window, fmt=fmt,
                                    file_name=path.name, file_sha256=stats.sha256)
    return summary, stats


def calls(n: int, *, tool: str = "lookup_order", args: str = "aa",
          result: str = "rr") -> list[dict]:
    out = [{"event": "run_start", "run_id": "r1"}]
    for i in range(1, n + 1):
        out.append({"event": "tool_call", "run_id": "r1", "call_id": f"c{i}",
                    "tool": tool, "args_hash": args})
        out.append({"event": "tool_result", "run_id": "r1", "call_id": f"c{i}",
                    "result_hash": result, "status": "ok"})
    return out


class TraceTest(support.TempCase):
    def test_t01_neutral_parsing(self):
        summary, stats = summarize(FIXTURES / "neutral.jsonl")
        self.assertEqual(stats.events, 7)
        self.assertEqual(summary.calls, 2)
        self.assertEqual(summary.duplicate_calls, 1)
        self.assertEqual(summary.per_call_reviews, 1)
        self.assertEqual(summary.early_stops, 1)

    def test_t02_auto_detects_neutral(self):
        policy = Policy(root=FIXTURES, db_path=FIXTURES / "x.db")
        events = list(trace.iter_events(FIXTURES / "neutral.jsonl", policy))
        self.assertEqual(events[0].event, "run_start")

    def test_t03_claude_code_tool_use(self):
        policy = Policy(root=FIXTURES, db_path=FIXTURES / "x.db",
                        trace_format="claude-code")
        events = list(trace.iter_events(FIXTURES / "claude-code.jsonl", policy))
        kinds = [e.event for e in events]
        self.assertIn("tool_call", kinds)
        self.assertIn("review", kinds)
        call = next(e for e in events if e.event == "tool_call")
        self.assertEqual(call.tool, "lookup_order")
        self.assertEqual(call.call_id, "tu1")
        self.assertEqual(len(call.args_hash), 64)

    def test_t04_tool_result_join(self):
        policy = Policy(root=FIXTURES, db_path=FIXTURES / "x.db",
                        trace_format="claude-code")
        events = list(trace.iter_events(FIXTURES / "claude-code.jsonl", policy))
        result = next(e for e in events if e.event == "tool_result")
        self.assertEqual(result.call_id, "tu1")
        self.assertEqual(result.status, "ok")

    def test_t05_duplicate_within_window(self):
        path = write_trace(self.tmp, calls(3))
        summary, _ = summarize(path, window=5)
        self.assertEqual(summary.duplicate_calls, 2)
        self.assertAlmostEqual(summary.duplicate_ratio, 2 / 3, places=6)

    def test_t06_no_duplicate_outside_window(self):
        lines = [
            {"event": "tool_call", "run_id": "r1", "call_id": "c1",
             "tool": "t", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c1",
             "result_hash": "r"},
            {"event": "tool_call", "run_id": "r1", "call_id": "c2",
             "tool": "t", "args_hash": "bb"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c2",
             "result_hash": "r"},
            {"event": "tool_call", "run_id": "r1", "call_id": "c3",
             "tool": "t", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c3",
             "result_hash": "r"},
        ]
        path = write_trace(self.tmp, lines)
        self.assertEqual(summarize(path, window=1)[0].duplicate_calls, 0)
        self.assertEqual(summarize(path, window=5)[0].duplicate_calls, 1)

    def test_t07_result_hash_mismatch_not_duplicate(self):
        lines = [
            {"event": "tool_call", "run_id": "r1", "call_id": "c1",
             "tool": "t", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c1",
             "result_hash": "one"},
            {"event": "tool_call", "run_id": "r1", "call_id": "c2",
             "tool": "t", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c2",
             "result_hash": "two"},
        ]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.duplicate_calls, 0)

    def test_t08_missing_result_counted_separately(self):
        lines = [
            {"event": "tool_call", "run_id": "r1", "call_id": "c1",
             "tool": "t", "args_hash": "aa"},
            {"event": "tool_call", "run_id": "r1", "call_id": "c2",
             "tool": "t", "args_hash": "aa"},
        ]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.calls, 2)
        self.assertEqual(summary.calls_with_hash, 2)
        self.assertEqual(summary.duplicate_calls, 0)

    def test_t09_reviewer_ratio(self):
        lines = calls(4) + [{"event": "review", "run_id": "r1", "review_of": f"c{i}"}
                            for i in range(1, 3)]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.reviews, 2)
        self.assertAlmostEqual(summary.reviewer_ratio, 0.5, places=6)

    def test_t10_review_of_unknown_is_not_per_call(self):
        lines = calls(2) + [{"event": "review", "run_id": "r1", "review_of": "zzz"}]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.reviews, 1)
        self.assertEqual(summary.per_call_reviews, 0)

    def test_t11_early_stop(self):
        lines = [{"event": "run_start", "run_id": "r1", "budget_max": 1000,
                  "remaining_tasks": 5},
                 {"event": "run_end", "run_id": "r1", "status": "stopped",
                  "budget_used": 300, "remaining_tasks": 2, "elapsed_ms": 10}]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.early_stops, 1)

    def test_t12_sixty_percent_boundary(self):
        for used, expected in ((600, 1), (601, 0)):
            lines = [{"event": "run_start", "run_id": "r1", "budget_max": 1000,
                      "remaining_tasks": 5},
                     {"event": "run_end", "run_id": "r1", "status": "completed",
                      "budget_used": used, "remaining_tasks": 2, "elapsed_ms": 1}]
            summary, _ = summarize(write_trace(self.tmp, lines, f"t{used}.jsonl"))
            self.assertEqual(summary.early_stops, expected, used)

    def test_t13_early_stop_unverified(self):
        lines = [{"event": "run_start", "run_id": "r1", "budget_max": 1000},
                 {"event": "run_end", "run_id": "r1", "status": "stopped",
                  "budget_used": 100, "elapsed_ms": 5}]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.early_stops, 0)
        self.assertEqual(summary.early_stop_unverified, 1)

    def test_t14_runs_without_clock(self):
        lines = [{"event": "run_start", "run_id": "r1", "budget_max": 1000},
                 {"event": "run_end", "run_id": "r1", "status": "completed",
                  "budget_used": 900}]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.runs_without_clock, 1)

    def test_t15_delegation_duplicates(self):
        lines = [
            {"event": "tool_call", "run_id": "r1", "call_id": "c1",
             "tool": "lookup", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "r1", "call_id": "c1",
             "result_hash": "r"},
            {"event": "tool_call", "run_id": "r1", "call_id": "c2",
             "tool": "lookup", "args_hash": "aa", "delegated": True},
            {"event": "tool_result", "run_id": "r1", "call_id": "c2",
             "result_hash": "r"},
        ]
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.delegation_duplicates, 1)

    def test_t16_retry_bursts(self):
        lines = []
        for i in range(1, 4):
            lines.append({"event": "tool_call", "run_id": "r1", "call_id": f"c{i}",
                          "tool": "t", "args_hash": "aa"})
            lines.append({"event": "tool_result", "run_id": "r1",
                          "call_id": f"c{i}", "result_hash": "x", "status": "error"})
        summary, _ = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.retry_bursts, 1)

    def test_t17_unknown_events_warn(self):
        lines = [{"event": "mystery", "run_id": "r1"} for _ in range(4)]
        lines.append({"event": "tool_call", "run_id": "r1", "tool": "t",
                      "args_hash": "aa"})
        summary, stats = summarize(write_trace(self.tmp, lines))
        self.assertEqual(summary.ignored_events, 4)
        self.assertIn("HA-W003", summary.warnings)
        self.assertEqual(summary.strength, "weak")

    def test_t18_malformed_json(self):
        policy = Policy(root=FIXTURES, db_path=FIXTURES / "x.db")
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(FIXTURES / "malformed.jsonl", policy))
        self.assertEqual(ctx.exception.code, "HA-I003")
        skipped = list(trace.iter_events(FIXTURES / "malformed.jsonl", policy,
                                         on_invalid="skip", max_skip=1))
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0].event, "tool_call")

    def test_t19_line_limit(self):
        long_line = {"event": "tool_call", "run_id": "r1", "tool": "x" * 200}
        path = write_trace(self.tmp, [long_line])
        policy = Policy(root=self.tmp, db_path=self.tmp / "x.db",
                        max_trace_line_bytes=100)
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(path, policy))
        self.assertEqual(ctx.exception.code, "HA-I004")

    def test_t20_missing_run_id(self):
        path = write_trace(self.tmp, [{"event": "tool_call"}])
        policy = Policy(root=self.tmp, db_path=self.tmp / "x.db")
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(path, policy))
        self.assertEqual(ctx.exception.code, "HA-I007")

    def test_t21_format_detection_failure(self):
        path = write_trace(self.tmp, [{"foo": "bar"}])
        policy = Policy(root=self.tmp, db_path=self.tmp / "x.db")
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(path, policy))
        self.assertEqual(ctx.exception.code, "HA-I002")

    def test_t22_empty_file(self):
        policy = Policy(root=FIXTURES, db_path=FIXTURES / "x.db")
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(FIXTURES / "empty.jsonl", policy))
        self.assertEqual(ctx.exception.code, "HA-I006")
        events = list(trace.iter_events(FIXTURES / "empty.jsonl", policy,
                                        allow_empty=True))
        self.assertEqual(events, [])

    def test_t23_record_trace_is_idempotent(self):
        root, db, con = support.make_ledger(self.tmp)
        try:
            path = write_trace(self.tmp, calls(2))
            summary, _ = summarize(path)
            with ledger.transaction(con):
                ledger.record_run_start(con, run_id="r1", command="evidence",
                                        root=str(root), args_json="{}",
                                        rules_hash=None,
                                        started_at="2026-12-10T01:00:00.000Z")
                first = ledger.record_trace(con, summary, run_id="r1",
                                            now="2026-12-10T01:00:00.000Z")
                ledger.record_run_end(con, run_id="r1", status="completed",
                                      exit_code=0, stats_json="{}",
                                      finished_at="2026-12-10T01:00:00.000Z")
            counts = ledger.row_count(con)
            with ledger.transaction(con):
                ledger.record_run_start(con, run_id="r2", command="evidence",
                                        root=str(root), args_json="{}",
                                        rules_hash=None,
                                        started_at="2026-12-10T02:00:00.000Z")
                second = ledger.record_trace(con, summary, run_id="r2",
                                             now="2026-12-10T02:00:00.000Z")
                ledger.record_run_end(con, run_id="r2", status="completed",
                                      exit_code=0, stats_json="{}",
                                      finished_at="2026-12-10T02:00:00.000Z")
            self.assertFalse(first.unchanged)
            self.assertTrue(second.unchanged)
            after = ledger.row_count(con)
            self.assertEqual(counts["trace_summaries"], after["trace_summaries"])
            audit_before = con.execute(
                "SELECT count(*) FROM audit_events WHERE event_type='trace'"
            ).fetchone()[0]
            self.assertEqual(audit_before, 1)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
