"""selftest·doctor (§12) 테스트."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from prefix_guard import doctor as doctor_mod
from prefix_guard.doctor import run_doctor
from prefix_guard.selftest import run_selftest
from support import run_cli, temp_dir


class TestSelftestDoctor(unittest.TestCase):
    def _results(self):
        results, code = run_selftest()
        return {item["id"]: item for item in results}, code

    def test_s01(self) -> None:
        results, code = self._results()
        self.assertEqual(code, 0)
        self.assertEqual(results["S01"]["status"], "PASS", results["S01"]["message"])

    def test_s02(self) -> None:
        results, _code = self._results()
        self.assertEqual(results["S02"]["status"], "PASS", results["S02"]["message"])

    def test_s03(self) -> None:
        results, _code = self._results()
        self.assertEqual(results["S03"]["status"], "PASS", results["S03"]["message"])

    def test_s04(self) -> None:
        results, _code = self._results()
        self.assertEqual(results["S04"]["status"], "PASS", results["S04"]["message"])

    def test_s05(self) -> None:
        results, _code = self._results()
        self.assertEqual(results["S05"]["status"], "PASS", results["S05"]["message"])

    def test_doctor_all_pass(self) -> None:
        payload, code = run_doctor()
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(len(payload["checks"]), 14)
        for check in payload["checks"]:
            self.assertEqual(check["status"], "PASS", check["id"])
        ids = [check["id"] for check in payload["checks"]]
        self.assertEqual(ids, ["D%02d" % index for index in range(1, 15)])

    def test_doctor_fail_exit6(self) -> None:
        broken = dict(doctor_mod.GOLDEN)
        broken["prefix"] = "0" * 32
        with mock.patch.object(doctor_mod, "GOLDEN", broken):
            payload, code = run_doctor()
        self.assertEqual(code, 6)
        self.assertEqual(payload["status"], "fail")
        d14 = [check for check in payload["checks"] if check["id"] == "D14"][0]
        self.assertEqual(d14["status"], "FAIL")

    def test_doctor_writes_only_tmp(self) -> None:
        work = temp_dir()
        with mock.patch("prefix_guard.doctor.tempfile.mkdtemp",
                        side_effect=AssertionError("tmp_dir를 무시했습니다")):
            payload, code = run_doctor(tmp_dir=work)
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "ok")
        names = set(os.listdir(work))
        self.assertIn("newline.txt", names)
        self.assertIn("audit-roundtrip.jsonl", names)
        self.assertFalse([name for name in names if name.endswith(".tmp")])

    def test_cli_selftest_json(self) -> None:
        code, out, _err = run_cli(["selftest", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload["passed"])
        self.assertEqual(len(payload["checks"]), 5)


if __name__ == "__main__":
    unittest.main()
