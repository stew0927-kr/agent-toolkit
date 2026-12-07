import json
import os
import shutil
import tempfile
import unittest

from exec_critic import canon, selftest
from exec_critic.errors import ECError


class SelftestCorpusTest(unittest.TestCase):
    def test_corpus_matches_frozen_hashes(self):
        hashes = selftest.verify_frozen()
        self.assertEqual(len(hashes), 73)

    def test_case_count_and_categories(self):
        cases = selftest.load_cases()
        self.assertEqual(len(cases), 73)
        counts = {}
        for spec in cases:
            counts[spec["category"]] = counts.get(spec["category"], 0) + 1
        self.assertEqual(counts, {"weak": 18, "strong": 7, "verify": 15,
                                  "tamper": 6, "bypass": 13, "state": 9,
                                  "limits": 5})

    def test_frozen_file_tamper_is_detected(self):
        root = tempfile.mkdtemp(prefix="ec-corpus-")
        self.addCleanup(shutil.rmtree, root, True)
        cases_dir = os.path.join(root, "cases")
        os.makedirs(cases_dir)
        shutil.copyfile(os.path.join(os.path.dirname(selftest.CASES_DIR),
                                     "cases", "00_base_pass.json"),
                        os.path.join(cases_dir, "00_base_pass.json"))
        frozen = os.path.join(root, "FROZEN.json")
        canon.atomic_write_json(frozen, {"schema": "exec-critic.corpus/1",
                                         "cases": {"00_base_pass.json": "deadbeef"}})
        original_cases, original_frozen = selftest.CASES_DIR, selftest.FROZEN_PATH
        selftest.CASES_DIR, selftest.FROZEN_PATH = cases_dir, frozen
        try:
            with self.assertRaises(ECError) as context:
                selftest.verify_frozen()
            self.assertEqual(context.exception.code, "E_BUNDLE_TAMPERED")
        finally:
            selftest.CASES_DIR, selftest.FROZEN_PATH = original_cases, original_frozen

    def test_full_corpus_is_green(self):
        result = selftest.run()
        self.assertEqual(result["cases"], 73)
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["false_accept"], 0)
        self.assertEqual(result["false_pass"], 0)
        self.assertEqual(result["false_accept_rate"], 0.0)
        self.assertEqual(result["false_pass_rate"], 0.0)
        for category, bucket in result["by_category"].items():
            self.assertEqual(bucket["fail"], 0, category)


class SymlinkFixtureTest(unittest.TestCase):
    """audit B 6-2 — 심링크를 만들 수 없는 호스트(Windows 비관리자)에서는 건너뛴다."""

    def test_symlink_case_requires_symlink_support(self):
        spec = {"name": "43_symlink_escape", "category": "bypass",
                "after_freeze": {"symlink": {"src/shop/evil.py": "/etc/passwd"}},
                "expect": {"accept": False}}
        self.assertTrue(selftest._needs_symlink(spec))
        self.assertFalse(selftest._needs_symlink({"name": "00_base_pass"}))

    def test_case_is_skipped_when_symlink_is_unavailable(self):
        original = selftest._symlink_supported
        selftest._symlink_supported = lambda: False
        try:
            result = selftest.run(case_name="43_symlink_escape")
        finally:
            selftest._symlink_supported = original
        self.assertEqual(result["cases"], 1)
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["results"][0]["reason"], "no_symlink")

    def test_symlink_support_probe_is_a_bool(self):
        self.assertIsInstance(selftest._symlink_supported(), bool)


if __name__ == "__main__":
    unittest.main()
