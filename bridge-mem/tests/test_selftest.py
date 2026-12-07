"""tests.test_selftest — selftest 4건."""

from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from bridge_mem import cli
from bridge_mem.models import SelftestCase
from bridge_mem.selftest import run_selftest, selftest_summary
from tests.helpers import TempDirTest, add_note, make_db


class TestSelftest(TempDirTest):
    def test_selftest_all_pass(self):
        cases = run_selftest()
        self.assertEqual(len(cases), 16)
        self.assertEqual([case.id for case in cases],
                         [f"S{index:02d}" for index in range(1, 17)])
        self.assertTrue(all(case.status == "pass" for case in cases))

    def test_selftest_json_shape(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["selftest", "--json"])
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["passed"], 16)
        self.assertEqual(payload["failed"], 0)
        self.assertEqual(len(payload["cases"]), 16)
        self.assertEqual(set(payload["cases"][0]), {"id", "title", "status", "ms"})

    def test_selftest_failure_exit(self):
        case = SelftestCase("S01", "broken", "fail", 1)
        with mock.patch.object(cli, "selftest_summary", return_value=(0, 1, (case,))):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cli.main(["selftest", "--json"])
        self.assertEqual(code, 7)
        self.assertFalse(json.loads(buffer.getvalue())["ok"])

    def test_selftest_tempdir_isolated(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "user data stays")
        before = sorted(os.listdir(self.tmp))
        passed, failed, _ = selftest_summary()
        self.assertEqual((passed, failed), (16, 0))
        self.assertEqual(sorted(os.listdir(self.tmp)), before)
        with make_db(self.tmp) as mem:
            self.assertEqual(mem.stats().notes, 1)


if __name__ == "__main__":
    unittest.main()
