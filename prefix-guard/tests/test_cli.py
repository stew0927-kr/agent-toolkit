"""CLI (§11) 테스트 — 7개 서브커맨드·종료 코드."""
from __future__ import annotations

import glob
import json
import os
import unittest
from unittest import mock

from support import (GREP, MSGS4, READ_FILE, SYS_STATIC, TS1, TS2, WRITE_FILE, record,
                     run_cli, temp_dir, usage_record, write_json, write_jsonl)

SORTED = [GREP, READ_FILE, WRITE_FILE]


def base_record(**over):
    data = record(**over)
    data.setdefault("tools", SORTED)
    if "tools" not in over:
        data["tools"] = SORTED
    return data


class TestCli(unittest.TestCase):
    def _file(self, records=None, name="snap.jsonl"):
        work = temp_dir()
        path = write_jsonl(os.path.join(work, name), records or [base_record()])
        return work, path

    def test_help_all(self) -> None:
        code, out, _err = run_cli(["--help"])
        self.assertEqual(code, 0)
        for command in ("analyze", "lint", "diff", "report", "selftest", "doctor", "version"):
            code, out, _err = run_cli([command, "--help"])
            self.assertEqual(code, 0, command)
            self.assertTrue(out.strip(), command)

    def test_global_before_subcommand(self) -> None:
        _work, path = self._file()
        code, out, _err = run_cli(["--json", "analyze", path])
        self.assertEqual(code, 0)
        self.assertIn('"tool": "prefix-guard"', out)
        code2, out2, _err2 = run_cli(["analyze", path, "--json"])
        self.assertEqual(json.loads(out)["run_id"], json.loads(out2)["run_id"])

    def test_usage_error_exit1(self) -> None:
        code, _out, err = run_cli(["analyze", "--nonsense"])
        self.assertEqual(code, 1)
        self.assertIn("PG-U001", err)
        code2, _out2, err2 = run_cli(["analyze", "/no/such/file.jsonl"])
        self.assertEqual(code2, 1)
        self.assertIn("PG-U002", err2)

    def test_analyze_basic(self) -> None:
        _work, path = self._file([base_record(ts=TS1),
                                  base_record(ts=TS2, messages=MSGS4[:2])])
        code, out, err = run_cli(["analyze", path])
        self.assertEqual(code, 0, err)
        self.assertIn("sessions 1", out)
        self.assertIn("pairs 1", out)
        self.assertIn("gate:", out)

    def test_analyze_json(self) -> None:
        _work, path = self._file()
        code, out, _err = run_cli(["analyze", path, "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["tool"], "prefix-guard")
        self.assertEqual(payload["input"]["records"], 1)
        self.assertIn("sessions", payload)
        self.assertIn("findings", payload)
        self.assertIn("gate", payload)
        self.assertFalse(payload["gate"]["failed"])

    def test_json_single_object(self) -> None:
        work, path = self._file()
        for command in (["analyze", path, "--json"], ["lint", path, "--json"],
                        ["diff", path, path, "--json"]):
            code, out, _err = run_cli(command)
            self.assertIn(code, (0, 3))
            self.assertTrue(out.strip().startswith("{"))
            obj = json.loads(out)
            self.assertIsInstance(obj, dict)
        report = os.path.join(work, "a.jsonl")
        run_cli(["analyze", path, "--audit", report])
        code, out, _err = run_cli(["report", report, "--json"])
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(out), dict)

    def test_analyze_out_atomic(self) -> None:
        work, path = self._file()
        target = os.path.join(work, "summary.txt")
        code, out, _err = run_cli(["analyze", path, "--out", target])
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertTrue(os.path.exists(target))
        with open(target, encoding="utf-8") as fh:
            self.assertIn("prefix-guard", fh.read())
        leftovers = [f for f in os.listdir(work) if f.startswith(".pg-")]
        self.assertEqual(leftovers, [])

    def test_out_temp_in_target_dir(self) -> None:
        work, path = self._file()
        target = os.path.join(work, "summary.txt")
        with mock.patch("prefix_guard.cli.os.replace",
                        side_effect=OSError(13, "denied")):
            code, _out, err = run_cli(["analyze", path, "--out", target])
        self.assertEqual(code, 5)
        self.assertIn("PG-S003", err)
        self.assertEqual([f for f in os.listdir(work) if f.startswith(".pg-")], [])
        self.assertFalse(os.path.exists(target))

    def test_analyze_audit(self) -> None:
        work, path = self._file()
        audit = os.path.join(work, "audit.jsonl")
        code, _out, _err = run_cli(["analyze", path, "--audit", audit])
        self.assertEqual(code, 0)
        with open(audit, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        self.assertEqual(rows[0]["type"], "run")
        self.assertEqual(rows[-1]["type"], "run_end")

    def test_analyze_gate_exit3(self) -> None:
        _work, path = self._file([record(ts=TS1, system="짧음", tools=[])])
        code, out, _err = run_cli(["analyze", path])
        self.assertEqual(code, 3)
        self.assertIn("실패", out)

    def test_analyze_max_loss(self) -> None:
        _work, path = self._file([
            base_record(ts=TS1, usage=usage_record(0)),
            base_record(ts=TS2, tools=[WRITE_FILE, READ_FILE, GREP],
                        usage=usage_record(0))])
        code, _out, _err = run_cli(["analyze", path, "--max-loss-usd", "0.001",
                                    "--fail-on", "never"])
        self.assertEqual(code, 3)
        code2, _out2, _err2 = run_cli(["analyze", path, "--max-loss-usd", "100",
                                       "--fail-on", "never"])
        self.assertEqual(code2, 0)

    def test_min_severity_does_not_disable_gate(self) -> None:
        unsorted = [dict(READ_FILE, name="b"), dict(GREP, name="a")]
        _work, path = self._file([base_record(ts=TS1, tools=unsorted)])
        code, out, _err = run_cli(["analyze", path, "--fail-on", "warning",
                                   "--min-severity", "error"])
        self.assertEqual(code, 3)
        self.assertNotIn("PG-L104", out)
        reasons = json.loads(run_cli(["analyze", path, "--fail-on", "warning",
                                      "--min-severity", "error", "--json"])[1])["gate"]
        self.assertIn("findings:warning:1", reasons["reasons"])
        self.assertTrue(any(reason.startswith("hidden:") for reason in reasons["reasons"]))

    def test_repair_order_two_pass(self) -> None:
        records = [base_record(ts="2026-12-08T02:30:00Z"),
                   base_record(ts="2026-12-08T02:27:00Z"),
                   base_record(ts="2026-12-08T02:31:00Z")]
        _work, path = self._file(records)
        code, _out, err = run_cli(["analyze", path])
        self.assertEqual(code, 4)
        self.assertIn("PG-I008", err)
        code2, out, _err2 = run_cli(["analyze", path, "--repair-order"])
        self.assertEqual(code2, 0)
        self.assertIn("records, 0 skipped", out)
        code3, _o, err3 = run_cli(["analyze", "-", "--repair-order"], stdin_text="")
        self.assertEqual(code3, 1)
        self.assertIn("PG-U003", err3)

    def test_repair_order_interleaved_reversal(self) -> None:
        records = []
        for index in range(20):
            records.append(base_record(ts="2026-12-08T02:0%d:00Z" % (index % 10),
                                       session_id="s-a"))
            records.append(base_record(ts="2026-12-08T02:0%d:30Z" % (index % 10),
                                       session_id="s-b"))
        records.insert(5, base_record(ts="2026-12-07T23:00:00Z", session_id="s-a"))
        _work, path = self._file(records)
        code, _out, _err = run_cli(["analyze", path, "--repair-order", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(run_cli(["analyze", path, "--repair-order", "--json"])[1])
        sessions = {item["session"]: item for item in payload["sessions"]}
        self.assertEqual(set(sessions), {"s-a", "s-b"})
        self.assertEqual(sessions["s-a"]["requests"], 21)
        self.assertEqual(sessions["s-b"]["requests"], 20)

    def test_lint_single_object(self) -> None:
        work = temp_dir()
        path = write_json(os.path.join(work, "one.json"), base_record())
        code, out, _err = run_cli(["lint", path, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["records"], 1)

    def test_lint_multi_records(self) -> None:
        _work, path = self._file([base_record(ts=TS1), base_record(ts=TS2),
                                  base_record(ts="2026-12-08T02:29:57Z")])
        code, out, _err = run_cli(["lint", path, "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["records"], 3)
        rule_ids = {item["rule_id"] for item in payload["findings"]}
        self.assertFalse(rule_ids & {"PG-L201", "PG-L203", "PG-L204", "PG-L205"})

    def test_lint_list_rules(self) -> None:
        code, out, _err = run_cli(["lint", "--list-rules"])
        self.assertEqual(code, 0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 20)
        self.assertTrue(lines[0].startswith("PG-L101"))

    def test_diff_equal_exit0(self) -> None:
        work, path = self._file()
        other = write_jsonl(os.path.join(work, "copy.jsonl"), [base_record()])
        code, out, _err = run_cli(["diff", path, other])
        self.assertEqual(code, 0)
        self.assertIn("SAME", out)

    def test_diff_break_exit3(self) -> None:
        work, path = self._file()
        other = write_jsonl(os.path.join(work, "b.jsonl"),
                            [base_record(tools=[WRITE_FILE, READ_FILE, GREP])])
        code, out, _err = run_cli(["diff", path, other])
        self.assertEqual(code, 3)
        self.assertIn("tools-order", out)

    def test_diff_no_gate(self) -> None:
        work, path = self._file()
        other = write_jsonl(os.path.join(work, "b.jsonl"),
                            [base_record(tools=[WRITE_FILE, READ_FILE, GREP])])
        code, _out, _err = run_cli(["diff", path, other, "--no-gate"])
        self.assertEqual(code, 0)

    def test_diff_unified_masked(self) -> None:
        work, path = self._file([base_record(system="api_key=sk-abcdef1234567890\n")])
        other = write_jsonl(os.path.join(work, "b.jsonl"),
                            [base_record(system="api_key=sk-abcdef1234567890 changed\n")])
        code, out, _err = run_cli(["diff", path, other, "--unified"])
        self.assertIn(code, (0, 3))
        self.assertNotIn("sk-abcdef1234567890", out)
        self.assertIn("<redacted>", out)

    def test_diff_raw_requires_tty(self) -> None:
        work, path = self._file()
        other = write_jsonl(os.path.join(work, "b.jsonl"), [base_record(ts=TS2)])
        code, _out, err = run_cli(["diff", path, other, "--raw"])
        self.assertEqual(code, 1)
        self.assertIn("PG-U003", err)
        code2, _out2, err2 = run_cli(["diff", path, other, "--raw", "--include-snippets"])
        self.assertEqual(code2, 1)
        self.assertIn("PG-U003", err2)

    def test_report_basic(self) -> None:
        work, path = self._file([base_record(ts=TS1), base_record(ts=TS2)])
        audit = os.path.join(work, "audit.jsonl")
        run_cli(["analyze", path, "--audit", audit])
        code, out, _err = run_cli(["report", audit])
        self.assertEqual(code, 0)
        self.assertIn("requests", out)
        self.assertIn("hit rate", out)

    def test_report_md(self) -> None:
        work, path = self._file()
        audit = os.path.join(work, "audit.jsonl")
        run_cli(["analyze", path, "--audit", audit])
        code, out, _err = run_cli(["report", audit, "--format", "md", "--by", "cause"])
        self.assertEqual(code, 0)
        self.assertIn("| 항목 | 값 |", out)

    def test_selftest_ok(self) -> None:
        code, out, _err = run_cli(["selftest"])
        self.assertEqual(code, 0)
        self.assertIn("5/5 통과", out)

    def test_doctor_json(self) -> None:
        code, out, _err = run_cli(["doctor", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(len(payload["checks"]), 14)
        self.assertTrue(all(item["status"] in ("PASS", "WARN", "FAIL", "SKIP")
                            for item in payload["checks"]))

    def test_version(self) -> None:
        code, out, _err = run_cli(["version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "prefix-guard 0.1.0 (render PG-R1)")
        code2, out2, _err2 = run_cli(["--version"])
        self.assertEqual(code2, 0)
        self.assertIn("prefix-guard", out2)

    def test_stdin_dash(self) -> None:
        text = json.dumps(base_record(), ensure_ascii=False) + "\n"
        code, out, _err = run_cli(["analyze", "-", "--json"], stdin_text=text)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["input"]["records"], 1)

    def test_exit3_only_from_gate(self) -> None:
        work, path = self._file([base_record(), "{bad json"])
        code, _out, _err = run_cli(["analyze", path])
        self.assertEqual(code, 4)
        code2, _out2, _err2 = run_cli(["analyze", os.path.join(work, "missing.jsonl")])
        self.assertEqual(code2, 1)
        dup = write_jsonl(os.path.join(work, "dup.jsonl"),
                          [base_record(ts="2026-12-08T02:28:00Z"),
                           base_record(ts="2026-12-08T02:27:00Z")])
        self.assertEqual(run_cli(["analyze", dup])[0], 4)


if __name__ == "__main__":
    unittest.main()
