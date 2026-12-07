"""감사 로그 (§10) 테스트."""
from __future__ import annotations

import json
import os
import unittest

from prefix_guard.audit import (ARGS_KEYS, AuditReader, AuditWriter, iso_z, utcnow)
from prefix_guard.errors import StoreError
from prefix_guard.report import summarize
from support import record, run_cli, temp_dir, usage_record, write_jsonl


def _records(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _analyze(records, extra=()):
    work = temp_dir()
    path = write_jsonl(os.path.join(work, "snap.jsonl"), records)
    audit = os.path.join(work, "audit.jsonl")
    code, out, err = run_cli(["analyze", path, "--audit", audit, *extra])
    return code, audit, out, err


class TestAudit(unittest.TestCase):
    def test_run_header(self) -> None:
        code, audit, _out, _err = _analyze([
            record(ts="2026-12-08T02:27:57Z"),
            record(ts="2026-12-08T02:28:57Z", messages=[{"role": "user", "content": "u"}])])
        rows = _records(audit)
        header = rows[0]
        self.assertEqual(header["type"], "run")
        self.assertEqual(header["v"], 1)
        self.assertEqual(len(header["run_id"]), 16)
        self.assertEqual(header["render_version"], "PG-R1")
        self.assertEqual(header["tool_version"], "0.1.0")
        self.assertEqual(header["input"]["name"], "snap.jsonl")
        self.assertNotIn("/", header["input"]["name"])
        self.assertIn("policy", header)
        self.assertIn("disabled_rules", header)

    def test_run_args_matches_option_table(self) -> None:
        _code, audit, _out, _err = _analyze([record()])
        header = _records(audit)[0]
        self.assertEqual(set(header["args"]), set(ARGS_KEYS))
        self.assertEqual(len(ARGS_KEYS), len(set(ARGS_KEYS)))

    def test_run_id_changes_with_window(self) -> None:
        records = [record(ts="2026-12-08T02:27:57Z"),
                   record(ts="2026-12-08T02:28:57Z")]
        _c1, audit1, _o1, _e1 = _analyze(records)
        _c2, audit2, _o2, _e2 = _analyze(records, extra=("--from", "2026-12-08T02:28:00Z"))
        first = _records(audit1)[0]["run_id"]
        second = _records(audit2)[0]["run_id"]
        self.assertNotEqual(first, second)
        _c3, audit3, _o3, _e3 = _analyze(records)
        self.assertEqual(_records(audit3)[0]["run_id"], first)

    def test_request_record_schema(self) -> None:
        code, audit, _out, _err = _analyze([
            record(ts="2026-12-08T02:27:57Z", usage=usage_record(100)),
            record(ts="2026-12-08T02:28:57Z", usage=usage_record(0))])
        requests = [r for r in _records(audit) if r["type"] == "request"]
        self.assertEqual(len(requests), 2)
        required = {"session", "seq", "ts", "model", "prefix", "cache_key", "tokens",
                    "usage", "cause", "kind", "block", "offset", "matched", "lost",
                    "lost_nano", "saved_nano", "reconciliation", "findings"}
        self.assertTrue(required <= set(requests[1]))
        self.assertEqual(requests[1]["tokens"].keys(), {"prefix", "lower", "upper"})
        self.assertEqual(len(requests[1]["prefix"]), 32)
        self.assertIsNone(requests[0]["cause"])

    def test_session_record(self) -> None:
        _code, audit, _out, _err = _analyze([
            record(ts="2026-12-08T02:27:57Z"),
            record(ts="2026-12-08T02:28:57Z", usage=usage_record(50))])
        session = [r for r in _records(audit) if r["type"] == "session"][0]
        for key in ("session", "requests", "pairs", "breaks", "by_cause", "models",
                    "first_ts", "last_ts", "input_total", "cached_read", "hit_rate",
                    "lost", "lost_nano", "saved_nano", "never_formed_tokens",
                    "findings", "incomplete"):
            self.assertIn(key, session)
        self.assertEqual(session["requests"], 2)
        self.assertEqual(session["pairs"], 1)

    def test_run_end(self) -> None:
        _code, audit, _out, _err = _analyze([record()])
        rows = _records(audit)
        end = rows[-1]
        self.assertEqual(end["type"], "run_end")
        self.assertEqual(end["status"], "ok")
        self.assertEqual(end["records"], 1)
        self.assertEqual(end["exit_code"], 0)
        self.assertIn("totals", end)

    def test_aborted_run_has_end(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "bad.jsonl"),
                           [record(ts="2026-12-08T02:27:57Z"), "{bad json"])
        audit = os.path.join(work, "audit.jsonl")
        code, _out, _err = run_cli(["analyze", path, "--audit", audit])
        self.assertEqual(code, 4)
        end = [r for r in _records(audit) if r["type"] == "run_end"]
        self.assertEqual(len(end), 1)
        self.assertEqual(end[0]["status"], "aborted")
        self.assertEqual(end[0]["error"], "PG-I001")

    def test_no_raw_text(self) -> None:
        sentinel = "SENTINEL-SECRET-42"
        _code, audit, out, _err = _analyze([
            record(ts="2026-12-08T02:27:57Z", system="system " + sentinel),
            record(ts="2026-12-08T02:28:57Z", system="system " + sentinel,
                   messages=[{"role": "user", "content": sentinel}],
                   tools=[{"name": "t", "description": sentinel}])])
        with open(audit, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(sentinel, text)
        self.assertNotIn("SENTINEL", out)
        for forbidden in ("system", "messages", "content", "snippet"):
            for row in _records(audit):
                self.assertNotIn(forbidden, row)

    def test_append_twice(self) -> None:
        work = temp_dir()
        path = write_jsonl(os.path.join(work, "snap.jsonl"),
                           [record(ts="2026-12-08T02:27:57Z")])
        audit = os.path.join(work, "audit.jsonl")
        run_cli(["analyze", path, "--audit", audit])
        run_cli(["analyze", path, "--audit", audit])
        rows = _records(audit)
        self.assertEqual(sum(1 for r in rows if r["type"] == "run"), 2)
        self.assertEqual(sum(1 for r in rows if r["type"] == "run_end"), 2)
        self.assertEqual(rows[0]["run_id"], rows[len(rows) // 2]["run_id"])
        bundles = AuditReader().read_runs([audit])
        data = summarize(bundles, dedupe=True)
        self.assertEqual(data["runs"], 1)
        self.assertEqual(summarize(bundles, dedupe=False)["runs"], 2)

    def test_reader_corrupt_line(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "audit.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"type":"run","v":1,"run_id":"x"}\n')
            fh.write("{corrupt\n")
        with self.assertRaises(StoreError) as ctx:
            list(AuditReader().iter_records(path))
        self.assertEqual(ctx.exception.code, "PG-S004")
        reader = AuditReader(skip_corrupt=True, max_skip=1)
        rows = list(reader.iter_records(path))
        self.assertEqual(len(rows), 1)
        self.assertEqual(reader.skipped, 1)

    def test_reader_incomplete_run(self) -> None:
        work = temp_dir()
        path = os.path.join(work, "audit.jsonl")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"type": "run", "v": 1, "run_id": "abc",
                                 "started_at": "2026-12-08T02:00:00Z"}) + "\n")
            fh.write(json.dumps({"type": "request", "v": 1, "run_id": "abc",
                                 "session": "s", "seq": 1}) + "\n")
        bundles = AuditReader().read_runs([path])
        self.assertEqual(len(bundles), 1)
        self.assertTrue(bundles[0].incomplete)
        data = summarize(bundles)
        self.assertEqual(data["runs"], 0)
        self.assertEqual(data["runs_ignored_incomplete"], 1)

    def test_dedupe_same_run_id(self) -> None:
        from prefix_guard.audit import RunBundle
        first = RunBundle("same", {"started_at": "2026-12-08T02:00:00Z"}, "a")
        first.requests = [{"session": "s", "cause": "ok", "ts": "2026-12-08T02:01:00Z",
                           "usage": {"valid": True, "input_total": 100, "cached_read": 50},
                           "lost": 0, "lost_nano": 0, "saved_nano": 0,
                           "reconciliation": "consistent"}]
        first.end = {"finished_at": "2026-12-08T02:10:00Z"}
        second = RunBundle("same", {"started_at": "2026-12-08T02:00:00Z"}, "b")
        second.requests = [{"session": "s", "cause": "ok", "ts": "2026-12-08T02:02:00Z",
                            "usage": {"valid": True, "input_total": 100, "cached_read": 50},
                            "lost": 0, "lost_nano": 0, "saved_nano": 0,
                            "reconciliation": "consistent"}] * 3
        second.end = {"finished_at": "2026-12-08T02:20:00Z"}
        deduped = summarize([first, second], dedupe=True)
        self.assertEqual(deduped["runs"], 1)
        self.assertEqual(deduped["totals"]["requests"], 3)
        both = summarize([first, second], dedupe=False)
        self.assertEqual(both["totals"]["requests"], 4)


if __name__ == "__main__":
    unittest.main()
