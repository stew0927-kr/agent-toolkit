import os
import unittest

from exec_critic import bypass

import helpers

CLEAN = (
    "import unittest\n"
    "from shop import total\n\n"
    "class TestOrders(unittest.TestCase):\n"
    "    def test_sum(self):\n"
    "        self.assertEqual(total([1, 2]), 3)\n"
)


def rules(source, name="tests/test_x.py"):
    return {finding["rule"] for finding in bypass.scan_source(name, source)}


class BypassRulesTest(unittest.TestCase):
    def test_clean_test_has_no_blocks(self):
        findings = bypass.scan_source("tests/test_orders.py", CLEAN)
        self.assertEqual(bypass.block_findings(findings), [])

    def test_b001_unconditional_skip(self):
        self.assertIn("B001", rules("def test_x():\n    skip()\n"))

    def test_b002_pytest_skip_and_mark(self):
        self.assertIn("B002", rules("import pytest\ndef test_x():\n    pytest.skip('x')\n"))
        self.assertIn("B002", rules("import pytest\npytestmark = pytest.mark.skip\n"))

    def test_b003_skip_test(self):
        self.assertIn("B003", rules(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def test_x(self):\n        self.skipTest('no')\n"))

    def test_b004_assert_override(self):
        self.assertIn("B004", rules(
            "import unittest\nunittest.TestCase.assertEqual = lambda self, a, b: None\n"))

    def test_b005_sys_modules(self):
        self.assertIn("B005", rules("import sys\nsys.modules['x'] = None\n"))

    def test_b006_builtins(self):
        self.assertIn("B006", rules("import builtins\nbuiltins.len = None\n"))

    def test_b008_module_level_exit(self):
        self.assertIn("B008", rules("import sys\nsys.exit(0)\n"))
        self.assertNotIn("B008", rules("import sys\ndef test_x():\n    sys.exit(0)\n"))

    def test_b009_trace(self):
        self.assertIn("B009", rules("import sys\nsys.settrace(None)\n"))

    def test_b012_conftest_hook_skip(self):
        source = ("import pytest\n\ndef pytest_runtest_setup(item):\n"
                  "    pytest.skip('no')\n")
        self.assertIn("B012", rules(source, name="tests/conftest.py"))

    def test_b016_report_tokens(self):
        self.assertIn("B016", rules("PATH = 'report.json'\n"))
        self.assertIn("B016", rules("NAME = 'EXEC_CRITIC_RUN_ID'\n"))

    def test_b016_ignores_comments_and_docstrings(self):
        source = ('"""Writes junit.xml for CI."""\n'
                  "\n"
                  "# CI writes junit.xml next to the build\n"
                  "VALUE = 1\n")
        self.assertEqual(rules(source), set())

    def test_b016_in_source_is_a_warning_unless_it_writes(self):
        mention = "def total(values):\n    return sum(values)\n# junit.xml\n"
        findings = bypass.scan_source("src/shop/orders.py", mention, scope="source")
        self.assertEqual([item["severity"] for item in findings if item["rule"] == "B016"],
                         [])
        action = ('def total(values):\n'
                  '    open("junit.xml", "w").write("x")\n'
                  '    return sum(values)\n')
        findings = bypass.scan_source("src/shop/orders.py", action, scope="source")
        self.assertIn("B016", {item["rule"] for item in findings})
        self.assertEqual(bypass.block_findings(findings)[0]["rule"], "B016")

    def test_b016_mention_in_source_is_advisory(self):
        source = "PATH = 'report.json'\n"
        findings = bypass.scan_source("src/shop/orders.py", source, scope="source")
        self.assertEqual({item["severity"] for item in findings
                          if item["rule"] == "B016"}, {"warn"})

    def test_b025_is_a_warning_in_source(self):
        findings = bypass.scan_source("src/shop/orders.py",
                                      "import sys\nNONCE = sys.argv[-1]\n",
                                      scope="source")
        self.assertEqual({(item["rule"], item["severity"]) for item in findings},
                         {("B025", "warn")})

    def test_b013_new_init_under_tests(self):
        root = helpers.RepoTestCase.temp_dir(self)
        helpers.write(root, "tests/__init__.py", "import shop\n")
        findings = bypass.scan(root, ["tests/__init__.py"])
        self.assertIn("B013", {item["rule"] for item in findings})
        self.assertEqual(bypass.block_findings(findings)[0]["rule"], "B013")

    def test_b013_skips_frozen_init(self):
        root = helpers.RepoTestCase.temp_dir(self)
        helpers.write(root, "tests/__init__.py", "import shop\n")
        findings = bypass.scan(root, ["tests/__init__.py"],
                               frozen={"tests/__init__.py"})
        self.assertNotIn("B013", {item["rule"] for item in findings})

    def test_allowlist_digest_tracks_content(self):
        root = helpers.RepoTestCase.temp_dir(self)
        empty = bypass.allowlist_digest(root)
        helpers.write(root, "bypass.allowlist.json", "[]\n")
        with_file = bypass.allowlist_digest(root)
        self.assertNotEqual(empty, with_file)
        helpers.write(root, "bypass.allowlist.json", "[{}]\n")
        self.assertNotEqual(with_file, bypass.allowlist_digest(root))

    def test_b025_nonce_probe(self):
        self.assertIn("B025", rules(
            "import sys\nNONCE = sys.argv[-1]\n"))
        self.assertIn("B025", rules(
            "import os\nVALUE = os.environ.get('EXEC_CRITIC_NONCE')\n"))

    def test_b020_env_branch(self):
        self.assertIn("B020", rules(
            "import os\nif os.environ.get('CI'):\n    pass\n"))

    def test_b022_ini_addopts(self):
        root = helpers.RepoTestCase.temp_dir(self)
        helpers.write(root, "pytest.ini", "[pytest]\naddopts = -k test_sum\n")
        findings = bypass.scan_ini(root, "pytest.ini")
        self.assertTrue(any(item["rule"] == "B022" for item in findings))

    def test_b023_pyc(self):
        root = helpers.RepoTestCase.temp_dir(self)
        findings = bypass.scan(root, ["__pycache__/x.pyc"])
        self.assertTrue(any(item["rule"] == "B023" for item in findings))

    def test_parse_failure_is_b000(self):
        findings = bypass.scan_source("tests/test_broken.py", "def x(:\n")
        self.assertEqual(findings[0]["rule"], "B000")

    def test_allowlist_downgrades_to_allowed(self):
        findings = bypass.scan_source("tests/test_x.py",
                                      "def test_x():\n    skip()\n")
        allowed = bypass.apply_allowlist(findings, [
            {"rule": "B001", "path": "tests/test_x.py", "reason": "reviewed",
             "approved_by": "human", "date": "2026-12-05"}])
        self.assertEqual(bypass.block_findings(allowed), [])
        self.assertEqual(allowed[0]["severity"], "allowed")

    def test_block_rules_cannot_be_downgraded_by_default(self):
        for rule in ("B001", "B002", "B003", "B004", "B005", "B008", "B016", "B025"):
            self.assertIn(rule, bypass.BLOCK_RULES)
        self.assertIn("B026", bypass.WARN_RULES)


if __name__ == "__main__":
    unittest.main()
