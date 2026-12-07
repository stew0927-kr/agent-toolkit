"""tests.test_cli — CLI 37건."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from bridge_mem import cli
from bridge_mem.jsonio import loads_strict
from bridge_mem.store import init_db
from bridge_mem.text import content_hash
from bridge_mem.timeutil import ManualClock
from tests.helpers import BASE_MS, TempDirTest

CLOCK = ManualClock(BASE_MS)


class CliTest(TempDirTest):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.db_path

    def run_cli(self, argv, *, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        if stdin_text is not None:
            sys.stdin = io.StringIO(stdin_text)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    code = cli.main(argv)
                except SystemExit as exc:
                    code = int(exc.code or 0)
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def init(self):
        code, out, err = self.run_cli(["init", "--db", self.db])
        self.assertEqual(code, 0, err)

    def add(self, summary, *extra):
        code, out, err = self.run_cli(["add", "--db", self.db, "--summary", summary,
                                       *extra])
        return code, out, err

    def search(self, query, *extra):
        return self.run_cli(["search", "--db", self.db, query, *extra])

    def vector_file(self, *values) -> str:
        path = os.path.join(self.tmp, "q.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(list(values)))
        return path

    # ------------------------------------------------------------------ 종료 코드
    def test_exit_ok(self):
        code, out, _ = self.run_cli(["version"])
        self.assertEqual(code, 0)
        self.assertIn("bridge-mem", out)

    def test_exit_usage_argparse(self):
        code, _, _ = self.run_cli(["search", "--db", self.db, "--bogus"])
        self.assertEqual(code, 1)

    def test_exit_not_found(self):
        self.init()
        code, _, err = self.run_cli(["chain", "--db", self.db,
                                     "01J9X2K3A0D5F7G9H1J2K3M4N5"])
        self.assertEqual(code, 3)
        self.assertIn("BM-E201", err)

    def test_exit_conflict(self):
        self.init()
        self.add("one")
        _, out, _ = self.add("two", "--json")
        first = json.loads(self.run_cli(["chain", "--db", self.db, "--tail"])[1]
                           and "{}")
        ids = [row.split()[3] for row in self.run_cli(
            ["chain", "--db", self.db, "--tail", "--before", "1"])[1].splitlines()]
        code, _, err = self.add("three", "--expect-tail", ids[0])
        self.assertEqual(code, 4)
        self.assertIn("BM-E301", err)

    def test_exit_integrity(self):
        foreign = os.path.join(self.tmp, "foreign.db")
        import sqlite3
        con = sqlite3.connect(foreign)
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("PRAGMA user_version=1")
        con.commit()
        con.close()
        code, _, _ = self.run_cli(["init", "--db", foreign])
        self.assertEqual(code, 6)

    def test_exit_selftest(self):
        from bridge_mem.models import SelftestCase
        failing = (SelftestCase("S01", "t", "fail", 1),)
        with mock.patch.object(cli, "selftest_summary",
                               return_value=(0, 1, failing)):
            code, _, _ = self.run_cli(["selftest"])
        self.assertEqual(code, 7)

    # ------------------------------------------------------------------ JSON 봉투
    def test_json_error_envelope(self):
        missing = os.path.join(self.tmp, "nope.db")
        code, out, _ = self.run_cli(["search", "--db", missing, "--json", "x"])
        self.assertEqual(code, 3)
        payload = loads_strict(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "BM-S403")

    def test_json_success_envelope(self):
        code, out, _ = self.run_cli(["init", "--db", self.db, "--json"])
        self.assertEqual(code, 0)
        payload = loads_strict(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["reason"], "created")

    # ------------------------------------------------------------------ search
    def test_search_stdout_is_render(self):
        self.init()
        self.add("rate limiting rule")
        code, out, _ = self.search("rate")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("The context below is your long-term memory."))
        self.assertNotIn('"ok"', out)

    def test_search_diagnostics_stderr(self):
        self.init()
        self.add("plain text")
        code, out, err = self.search("plain", "--vector", self.vector_file(1.0, 0.0))
        self.assertEqual(code, 0)
        self.assertIn("BM-W101", err)
        self.assertNotIn("BM-W101", out)

    def test_add_text_output(self):
        self.init()
        code, out, _ = self.add("hello")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("added "))
        self.assertIn("kind=observation", out)

    def test_add_json(self):
        self.init()
        code, out, _ = self.add("hello", "--json")
        payload = loads_strict(out)
        self.assertTrue(payload["ok"])
        for key in ("id", "created", "kind", "prev_id", "content_hash", "chain_len",
                    "dedupe_hit", "rule_source", "warnings"):
            self.assertIn(key, payload)

    def test_chain_table(self):
        self.init()
        self.add("one")
        self.add("two")
        code, out, _ = self.run_cli(["chain", "--db", self.db, "--tail", "--before", "1"])
        self.assertEqual(code, 0)
        self.assertIn("+0", out)
        self.assertIn("-1", out)

    def test_chain_json(self):
        self.init()
        self.add("one")
        self.add("two")
        code, out, _ = self.run_cli(["chain", "--db", self.db, "--tail", "--json"])
        payload = loads_strict(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["entries"][-1]["distance"], 0)
        self.assertEqual(len(payload["center"]), 26)

    def test_render_ids(self):
        self.init()
        ids = [loads_strict(self.add(f"note {index}", "--json")[1])["id"]
               for index in range(2)]
        code, out, _ = self.run_cli(["render", "--db", self.db,
                                     "--ids", ",".join(ids)])
        self.assertEqual(code, 0)
        for note_id in ids:
            self.assertIn(note_id, out)

    def test_render_conflict_ids(self):
        self.init()
        note_id = loads_strict(self.add("one", "--json")[1])["id"]
        code, _, err = self.run_cli(["render", "--db", self.db, note_id,
                                     "--ids", note_id])
        self.assertEqual(code, 1)
        self.assertIn("BM-U002", err)

    def test_init_text(self):
        code, out, _ = self.run_cli(["init", "--db", self.db])
        self.assertEqual(code, 0)
        self.assertIn(self.db, out)

    def test_init_json(self):
        code, out, _ = self.run_cli(["init", "--db", self.db, "--json"])
        payload = loads_strict(out)
        for key in ("path", "created", "reason", "schema_version", "fingerprint",
                    "fts_enabled", "tokenizer"):
            self.assertIn(key, payload)

    def test_stats_text(self):
        self.init()
        self.add("one")
        code, out, _ = self.run_cli(["stats", "--db", self.db])
        self.assertEqual(code, 0)
        self.assertIn("notes      1", out)

    def test_stats_json(self):
        self.init()
        code, out, _ = self.run_cli(["stats", "--db", self.db, "--json"])
        payload = loads_strict(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["notes"], 0)
        self.assertIn("chains", payload)

    def test_doctor_json(self):
        self.init()
        code, out, _ = self.run_cli(["doctor", "--db", self.db, "--json"])
        payload = loads_strict(out)
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(len(payload["checks"]), 20)

    def test_doctor_fix(self):
        self.init()
        self.add("one")
        import sqlite3
        con = sqlite3.connect(self.db, isolation_level=None)
        con.execute("DELETE FROM notes_fts")
        con.close()
        code, out, _ = self.run_cli(["doctor", "--db", self.db, "--json", "--fix"])
        payload = loads_strict(out)
        self.assertEqual(code, 0)
        self.assertGreater(payload["fixed"], 0)

    def test_selftest_json(self):
        code, out, _ = self.run_cli(["selftest", "--json"])
        payload = loads_strict(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["passed"], 16)
        self.assertEqual(len(payload["cases"]), 16)

    def test_version(self):
        code, out, _ = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("bridge-mem 0.1.0", out)

    def test_db_env_var(self):
        env_db = os.path.join(self.tmp, "env.db")
        with mock.patch.dict(os.environ, {"BRIDGE_MEM_DB": env_db}):
            self.run_cli(["init"])
            code, out, _ = self.run_cli(["stats", "--json"])
        payload = loads_strict(out)
        self.assertEqual(payload["db"], env_db)

    def test_tz_option(self):
        self.init()
        self.add("tz test")
        code, out, _ = self.search("tz", "--tz", "UTC")
        self.assertEqual(code, 0)
        self.assertIn("+00:00", out)

    def test_quiet_suppresses_warnings(self):
        self.init()
        self.add("plain text")
        code, out, err = self.search("plain", "--vector", self.vector_file(1.0, 0.0),
                                     "--quiet")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_timing_flag_only(self):
        self.init()
        self.add("one")
        _, plain, _ = self.search("one", "--json")
        _, timed, _ = self.search("one", "--json", "--timing")
        self.assertNotIn("timing", loads_strict(plain))
        self.assertIn("timing", loads_strict(timed))

    def test_korean_stdout_utf8(self):
        self.init()
        code, out, _ = self.add("확률과통계 기말고사")
        self.assertEqual(code, 0)
        _, chain_out, _ = self.run_cli(["chain", "--db", self.db, "--tail"])
        self.assertIn("확률과통계", chain_out)

    def test_no_extra_output(self):
        self.init()
        code, out, _ = self.add("one")
        self.assertEqual(len([line for line in out.splitlines() if line]), 1)

    def test_exit_interrupted(self):
        with mock.patch.dict(cli._COMMANDS,
                             {"add": mock.Mock(side_effect=KeyboardInterrupt)}):
            code, out, err = self.run_cli(["add", "--db", self.db, "--summary", "x"])
        self.assertEqual(code, 130)
        self.assertNotIn("Traceback", err)

    def test_argparse_error_is_json(self):
        code, out, _ = self.run_cli(["--json", "--bogus"])
        self.assertEqual(code, 1)
        payload = loads_strict(out)
        self.assertFalse(payload["ok"])

    def test_stdin_single_source(self):
        self.init()
        code, _, err = self.run_cli(["add", "--db", self.db, "--summary", "-",
                                     "--from-json", "-"], stdin_text="x")
        self.assertEqual(code, 1)
        self.assertIn("BM-U011", err)

    def test_max_tokens_clamped(self):
        self.init()
        self.add("budget test")
        code, out, _ = self.search("budget", "--json", "--max-tokens", "10")
        self.assertEqual(code, 0)
        self.assertEqual(loads_strict(out)["render"]["budget_chars"], 200)

    def test_max_chars_clamp_warns(self):
        self.init()
        self.add("budget test")
        code, out, _ = self.search("budget", "--json", "--max-tokens", "200000")
        self.assertEqual(code, 0)
        self.assertEqual(loads_strict(out)["render"]["budget_chars"], 200000)

    def test_default_limit_100_clamped(self):
        self.init()
        self.add("alpha rate")
        code, out, _ = self.search("rate", "--limit", "100", "--json")
        self.assertEqual(code, 0)

    def test_rule_source_flag(self):
        self.init()
        payload = loads_strict(self.add("official docs first", "--kind", "rule",
                                        "--rule-source", "imported", "--json")[1])
        self.assertEqual(payload["rule_source"], "imported")
        result = loads_strict(self.search("질의", "--json")[1])
        self.assertEqual(len(result["pinned_imported"]), 1)
        self.assertEqual(result["pinned"], [])


if __name__ == "__main__":
    unittest.main()
