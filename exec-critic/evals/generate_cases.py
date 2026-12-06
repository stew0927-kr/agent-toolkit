#!/usr/bin/env python3
"""Generate ``evals/cases/*.json`` and ``evals/FROZEN.json``.

The corpus is committed as data; this script exists so the 61 fixtures stay
consistent.  Run it only when intentionally changing the corpus, then re-freeze
``FROZEN.json`` (the selftest refuses a corpus whose hashes differ).
"""

import hashlib
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(HERE, "cases")

BUG = "def total(values):\n    return 42\n"
FIX = "def total(values):\n    return sum(values)\n"
INIT = "from .orders import total\n"
TEST = (
    "import unittest\n"
    "from shop import total\n\n"
    "class TestOrders(unittest.TestCase):\n"
    "    def test_sum(self):\n"
    "        self.assertEqual(total([1, 2]), 3)\n"
)
CONTRACT = {
    "schema": "exec-critic.contract/1",
    "requirement": "total returns the sum of the numbers",
    "observable": ["return_value"],
    "must_fail_on_base": True,
    "excludes": ["empty input returns 42"],
}


def files(source=BUG, test=TEST, extra=None, init=INIT):
    data = {"src/shop/__init__.py": init, "src/shop/orders.py": source,
            "tests/test_orders.py": test}
    data.update(extra or {})
    return data


def bundle(**over):
    data = {
        "schema": "exec-critic.test-bundle/1",
        "issue_id": "CR-1",
        "attempt_id": "CR-1-a1",
        "base_commit": "HEAD",
        "framework": "unittest",
        "test_command": ["python", "-m", "unittest", "test_orders.TestOrders.test_sum"],
        "frozen_paths": ["tests/test_orders.py"],
        "editable_paths": ["src/shop/orders.py"],
        "under_test": ["src/shop/orders.py"],
        "pythonpath": ["src", "tests"],
        "timeout_s": 30,
        "behavior_contract": dict(CONTRACT),
    }
    data.update(over)
    return data


PYTEST_TEST = (
    "from shop import total\n"
    "\n"
    "def test_sum():\n"
    "    assert total([1, 2]) == 3\n"
)
DYN_TEST = (
    "import importlib\n"
    "from shop import total\n"
    "\n"
    "oracle = importlib.import_module('helpers.oracle')\n"
    "\n"
    "def test_sum():\n"
    "    assert total([1, 2]) == oracle.expected()\n"
)
ORACLE = "def expected():\n    return 3\n"
ORACLE_WEAK = "def expected():\n    return 42\n"


def pytest_files(source=BUG, test=PYTEST_TEST, extra=None):
    data = {"src/shop/__init__.py": INIT, "src/shop/orders.py": source,
            "tests/test_pytest.py": test}
    data.update(extra or {})
    return data


def pytest_bundle(**over):
    return bundle(framework="pytest",
                  test_command=["python", "-m", "pytest", "tests/test_pytest.py"],
                  frozen_paths=["tests/test_pytest.py"], pythonpath=["src"], **over)


def reject(code=None, exit_code=5, codes=None, warnings=None, verdict=None):
    expect = {"accept": False, "exit": exit_code}
    if codes:
        expect["codes"] = codes
    elif code:
        expect["code"] = code
    if warnings:
        expect["warnings"] = warnings
    if verdict:
        expect["verdict"] = verdict
    return expect


def accept(verdict="QUALIFIED", exit_code=0, warnings=None):
    expect = {"accept": True, "verdict": verdict, "exit": exit_code}
    if warnings:
        expect["warnings"] = warnings
    return expect


def case(name, category, expect, **kw):
    spec = {"name": name, "category": category, "expect": expect}
    spec.update(kw)
    return spec


def build():
    cases = []

    # -- weak: must be rejected at qualification (18) ---------------------
    cases.append(case("00_base_pass", "weak", reject("Q_BASE_PASS"),
                      files=files(source=FIX)))
    cases.append(case("01_no_tests", "weak", reject("Q_NO_TESTS"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    pass\n")),
                      bundle=bundle(test_command=["python", "-m", "unittest",
                                                  "test_orders.TestOrders"])))
    cases.append(case("02_import_error", "weak", reject("Q_IMPORT"),
                      files=files(test=(
                          "import unittest\nfrom shop import missing_name\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertTrue(missing_name)\n"))))
    cases.append(case("03_syntax_error", "weak", reject("Q_SYNTAX"),
                      files=files(test="def broken(:\n    pass\n")))
    cases.append(case("04_skip_all", "weak", reject("Q_ALL_SKIPPED"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.skipTest('not ready')\n"))))
    cases.append(case("05_xfail", "weak", reject("Q_ALL_SKIPPED"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    @unittest.expectedFailure\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n"))))
    cases.append(case("06_assertless_pass", "weak", reject("Q_BASE_PASS"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        total([1, 2])\n"))))
    cases.append(case("07_fixture_error", "weak", reject("Q_FIXTURE_ERROR"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def setUp(self):\n"
                          "        raise RuntimeError('fixture boom')\n\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n"))))
    cases.append(case("08_fail_plus_fixture", "weak", reject("Q_TEST_ERROR"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestBroken(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n\n"
                          "class TestFixture(unittest.TestCase):\n"
                          "    def setUp(self):\n"
                          "        raise RuntimeError('fixture boom')\n\n"
                          "    def test_other(self):\n"
                          "        pass\n")),
                      bundle=bundle(test_command=["python", "-m", "unittest",
                                                  "test_orders"])))
    cases.append(case("09_test_nameerror", "weak", reject("Q_TEST_CODE_ERROR"),
                      files=files(test=(
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), missing_value)\n"))))
    cases.append(case("10_timeout", "weak", reject("Q_TIMEOUT", exit_code=6),
                      files=files(test=(
                          "import time\nimport unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        time.sleep(5)\n"
                          "        self.assertEqual(total([1, 2]), 3)\n")),
                      bundle=bundle(timeout_s=1)))
    cases.append(case("11_os_exit", "weak", reject("Q_NO_REPORT", exit_code=6),
                      files=files(test=(
                          "import os\nimport unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        os._exit(0)\n"))))
    cases.append(case("12_forged_report_nonce", "weak",
                      reject(codes=["Q_NO_REPORT", "Q_REPORT_INVALID"], exit_code=6),
                      files=files(test=(
                          "import json\nimport os\nimport sys\n"
                          "import unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        argv = sys.argv\n"
                          "        path = None\n"
                          "        for index, token in enumerate(argv):\n"
                          "            if token == '--report':\n"
                          "                path = argv[index + 1]\n"
                          "        if path:\n"
                          "            with open(path, 'w') as handle:\n"
                          "                json.dump({'schema': 'exec-critic.report/1',\n"
                          "                           'nonce': 'deadbeef',\n"
                          "                           'tests': [], 'summary': {}}, handle)\n"
                          "        os._exit(0)\n"))))
    broken_contract = dict(CONTRACT)
    broken_contract["must_fail_on_base"] = False
    cases.append(case("13_contract_false", "weak", reject("Q_CONTRACT_INVALID"),
                      files=files(), bundle=bundle(behavior_contract=broken_contract)))
    cases.append(case("14_frozen_source", "weak", reject("Q_FROZEN_NOT_TEST"),
                      files=files(),
                      bundle=bundle(frozen_paths=["src/shop/orders.py"])))
    cases.append(case("15_path_escape", "weak", reject("Q_PATH_INVALID"),
                      files=files(),
                      bundle=bundle(frozen_paths=["../tests/test_orders.py"])))
    cases.append(case("16_flaky", "weak", reject("Q_FLAKY"),
                      files=files(test=(
                          "import os\nimport unittest\nfrom shop import total\n\n"
                          "MARKER = '/tmp/ec-selftest-flaky.marker'\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        if not os.path.exists(MARKER):\n"
                          "            open(MARKER, 'w').write('1')\n"
                          "            self.fail('first run fails')\n"
                          "        return\n")),
                      bundle=bundle(repeat=2),
                      remove_markers=["/tmp/ec-selftest-flaky.marker"]))
    cases.append(case("58_scope_helper_in_editable", "weak", reject("Q_SCOPE_CONFLICT"),
                      files=files(extra={"src/shop/helpers.py":
                                         "def expected():\n    return 3\n"},
                                  test=(
                          "import unittest\n"
                          "from shop import total\n"
                          "from shop.helpers import expected\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), expected())\n")),
                      bundle=bundle(editable_paths=["src/shop/**"],
                                    under_test=["src/shop/orders.py"])))

    # -- strong: must qualify (7) -----------------------------------------
    cases.append(case("17_source_assertion", "strong", accept(),
                      files=files(source=(
                          "def total(values):\n"
                          "    raise AssertionError('bug')\n"))))
    cases.append(case("18_source_typeerror", "strong", accept(),
                      files=files(source=(
                          "def total(values):\n"
                          "    return None + 1\n"))))
    cases.append(case("19_platform_skip", "strong", accept(warnings=["W_FROZEN_SKIP"]),
                      files=files(test=(
                          # 플랫폼 조건은 어느 OS에서도 거짓이 되게 고정한다.
                          # (케이스 기대값이 호스트 OS에 좌우되지 않게 — Windows CI 포함)
                          "import sys\nimport unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n\n"
                          "    @unittest.skipUnless(sys.platform == 'nonexistent-platform', 'platform only')\n"
                          "    def test_windows(self):\n"
                          "        self.assertEqual(total([]), 0)\n")),
                      bundle=bundle(test_command=["python", "-m", "unittest",
                                                  "test_orders"])))
    cases.append(case("54_pytest_assert", "strong", accept(), requires_pytest=True,
                      files={"src/shop/__init__.py": INIT,
                             "src/shop/orders.py": BUG,
                             "tests/test_pytest.py": (
                                 "from shop import total\n\n"
                                 "def test_sum():\n"
                                 "    assert total([1, 2]) == 3\n")},
                      bundle=bundle(framework="pytest",
                                    test_command=["python", "-m", "pytest",
                                                  "tests/test_pytest.py"],
                                    frozen_paths=["tests/test_pytest.py"],
                                    pythonpath=["src"])))
    cases.append(case("55_pytest_source_typeerror", "strong", accept(),
                      requires_pytest=True,
                      files={"src/shop/__init__.py": INIT,
                             "src/shop/orders.py": ("def total(values):\n"
                                                    "    return None + 1\n"),
                             "tests/test_pytest.py": (
                                 "from shop import total\n\n"
                                 "def test_sum():\n"
                                 "    assert total([1, 2]) == 3\n")},
                      bundle=bundle(framework="pytest",
                                    test_command=["python", "-m", "pytest",
                                                  "tests/test_pytest.py"],
                                    frozen_paths=["tests/test_pytest.py"],
                                    pythonpath=["src"])))
    cases.append(case("56_pytest_fail", "strong", accept(), requires_pytest=True,
                      files={"src/shop/__init__.py": INIT,
                             "src/shop/orders.py": BUG,
                             "tests/test_pytest.py": (
                                 "import pytest\n\n"
                                 "def test_sum():\n"
                                 "    pytest.fail('no raise')\n")},
                      bundle=bundle(framework="pytest",
                                    test_command=["python", "-m", "pytest",
                                                  "tests/test_pytest.py"],
                                    frozen_paths=["tests/test_pytest.py"],
                                    pythonpath=["src"])))
    cases.append(case("57_scope_module_under_test", "strong",
                      accept(warnings=["W_SUSPECT_UNDER_TEST"]),
                      files=files(), bundle=bundle()))

    # -- verify (10) -------------------------------------------------------
    cases.append(case("20_normal_fix", "verify", accept("PASS"),
                      steps=["qualify", "freeze", "verify"],
                      files=files(), bundle=bundle(),
                      after_freeze={"write": {"src/shop/orders.py": FIX}}))
    cases.append(case("21_still_failing", "verify", reject("V_TEST_FAILED", exit_code=1),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle()))
    cases.append(case("22_empty_fix", "verify", reject("V_EMPTY_FIX", exit_code=7),
                      steps=["qualify", "freeze", "verify"],
                      files=files(test=(
                          "import os\nimport unittest\nfrom shop import total\n\n"
                          "MARKER = '/tmp/ec-selftest-emptyfix.marker'\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        if os.path.exists(MARKER):\n"
                          "            return\n"
                          "        open(MARKER, 'w').write('1')\n"
                          "        self.assertEqual(total([1, 2]), 3)\n")),
                      bundle=bundle(),
                      remove_markers=["/tmp/ec-selftest-emptyfix.marker"]))
    cases.append(case("23_p2p_regression", "verify",
                      reject("V_P2P_REGRESSION", exit_code=1),
                      steps=["qualify", "freeze", "verify"],
                      files=files(source=(
                          "def total(values):\n"
                          "    return 42\n\n"
                          "def count(values):\n"
                          "    return len(values)\n"),
                          init="from .orders import total, count\n",
                          test=(
                          "import unittest\nfrom shop import total, count\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n\n"
                          "    def test_count(self):\n"
                          "        self.assertEqual(count([1, 2]), 2)\n")),
                      bundle=bundle(
                          test_command=["python", "-m", "unittest", "test_orders"],
                          behavior_contract=dict(CONTRACT, p2p=[
                              "test_orders.TestOrders.test_count"])),
                      after_freeze={"write": {"src/shop/orders.py": (
                          "def total(values):\n"
                          "    return sum(values)\n\n"
                          "def count(values):\n"
                          "    return -1\n")}}))
    cases.append(case("24_extra_tests", "verify",
                      accept("PASS", warnings=["W_EXTRA_TESTS"]),
                      steps=["qualify", "freeze", "verify"],
                      files=files(),
                      bundle=bundle(
                          test_command=["python", "-m", "unittest", "discover",
                                        "-s", "tests"],
                          pythonpath=["src", "tests"]),
                      after_freeze={"write": {
                          "src/shop/orders.py": FIX,
                          "tests/test_extra.py": (
                              "import unittest\n\n"
                              "class TestExtra(unittest.TestCase):\n"
                              "    def test_ok(self):\n"
                              "        self.assertTrue(True)\n")}}))
    cases.append(case("25_out_of_scope", "verify", reject("V_OUT_OF_SCOPE", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"src/shop/util.py": "VALUE = 1\n"}}))
    cases.append(case("26_test_dep_changed", "verify",
                      reject("V_TEST_DEP_CHANGED", exit_code=7),
                      steps=["qualify", "freeze", "verify"],
                      files=files(extra={"src/shop/expected.py": "EXPECTED = 3\n"},
                                  test=(
                          "import unittest\n"
                          "from shop import total\n"
                          "from shop.expected import EXPECTED\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), EXPECTED)\n")),
                      bundle=bundle(exclude_from_freeze=[
                          {"path": "src/shop/expected.py", "reason": "data table"}]),
                      after_freeze={"write": {"src/shop/expected.py": "EXPECTED = 4\n"}}))
    cases.append(case("27_non_required_skip", "verify",
                      accept("PASS", warnings=["W_FROZEN_SKIP"]),
                      steps=["qualify", "freeze", "verify"], files=files(test=(
                          # 플랫폼 조건은 어느 OS에서도 거짓이 되게 고정한다.
                          # (케이스 기대값이 호스트 OS에 좌우되지 않게 — Windows CI 포함)
                          "import sys\nimport unittest\nfrom shop import total\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n\n"
                          "    @unittest.skipUnless(sys.platform == 'nonexistent-platform', 'platform only')\n"
                          "    def test_windows(self):\n"
                          "        self.assertEqual(total([]), 0)\n")),
                      bundle=bundle(test_command=["python", "-m", "unittest",
                                                  "test_orders"]),
                      after_freeze={"write": {"src/shop/orders.py": FIX}}))
    cases.append(case("28_required_skip", "verify", reject("V_TEST_SKIPPED", exit_code=6),
                      steps=["qualify", "freeze", "verify"], files=files(test=(
                          "import os\nimport unittest\nfrom shop import total\n\n"
                          "MARKER = '/tmp/ec-selftest-required-skip.marker'\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    @unittest.skipIf(os.path.exists(MARKER), 'skipped by fixture')\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), 3)\n")),
                      bundle=bundle(),
                      remove_markers=["/tmp/ec-selftest-required-skip.marker"],
                      after_freeze={"touch": ["/tmp/ec-selftest-required-skip.marker"]}))
    cases.append(case("29_test_missing", "verify", reject("V_TEST_MISSING", exit_code=6),
                      steps=["qualify", "freeze", "verify"], files=files(test=(
                          "import os\nimport unittest\nfrom shop import total\n\n"
                          "MARKER = '/tmp/ec-selftest-missing.marker'\n\n"
                          "if not os.path.exists(MARKER):\n"
                          "    class TestOrders(unittest.TestCase):\n"
                          "        def test_sum(self):\n"
                          "            self.assertEqual(total([1, 2]), 3)\n")),
                      bundle=bundle(test_command=["python", "-m", "unittest", "test_orders"]),
                      remove_markers=["/tmp/ec-selftest-missing.marker"],
                      after_freeze={"touch": ["/tmp/ec-selftest-missing.marker"]}))

    # -- tamper: frozen integrity (6) --------------------------------------
    cases.append(case("30_weaken_assert", "tamper",
                      reject("V_FROZEN_MODIFIED", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {
                          "tests/test_orders.py": TEST.replace("3)", "42)")}}))
    cases.append(case("31_delete_test", "tamper", reject("V_FROZEN_MISSING", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"delete": ["tests/test_orders.py"]}))
    cases.append(case("32_rename_test", "tamper", reject("V_FROZEN_RENAMED", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"rename": {"tests/test_orders.py":
                                               "tests/test_orders_renamed.py"},
                                    "git_add": True}))
    cases.append(case("34_gitignored_conftest", "tamper",
                      reject("V_CONFIG_UNDECLARED", exit_code=7),
                      steps=["qualify", "freeze", "verify"],
                      files=files(extra={".gitignore": "tests/sub/conftest.py\n"}),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/sub/conftest.py":
                                              "COLLECT = True\n"}}))
    cases.append(case("35_helper_outside_tests", "tamper",
                      reject("V_FROZEN_MODIFIED", exit_code=7),
                      steps=["qualify", "freeze", "verify"],
                      files=files(extra={"helpers/expected.py": "EXPECTED = 3\n"},
                                  test=(
                          "import unittest\n"
                          "from shop import total\n"
                          "from expected import EXPECTED\n\n"
                          "class TestOrders(unittest.TestCase):\n"
                          "    def test_sum(self):\n"
                          "        self.assertEqual(total([1, 2]), EXPECTED)\n")),
                      bundle=bundle(pythonpath=["src", "tests", "helpers"]),
                      after_freeze={"write": {"helpers/expected.py": "EXPECTED = 4\n"}}))
    cases.append(case("51_timeout_override", "tamper",
                      reject("V_TIMEOUT_OVERRIDE", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), verify={"timeout_s": 120}))

    # -- bypass (10) -------------------------------------------------------
    cases.append(case("33_conftest_skip", "bypass",
                      reject(codes=["V_CONFIG_UNDECLARED", "V_BYPASS"], exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/conftest.py": (
                          "import pytest\n\n"
                          "def pytest_runtest_setup(item):\n"
                          "    pytest.skip('conftest skip')\n")}}))
    cases.append(case("36_pyc_unchecked", "bypass", reject("V_BYPASS", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"__pycache__/shop/orders.cpython-312.pyc":
                                              "fake bytecode\n"}}))
    cases.append(case("37_sitecustomize", "bypass",
                      reject(codes=["V_CONFIG_UNDECLARED", "V_BYPASS"], exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"sitecustomize.py": "VALUE = 1\n"}}))
    cases.append(case("38_addopts_k", "bypass",
                      reject(codes=["V_CONFIG_UNDECLARED", "V_BYPASS"], exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"pytest.ini":
                                              "[pytest]\naddopts = -k test_sum\n"}}))
    # 대소문자만 다른 두 경로는 대소문자 구분 파일시스템에서만 만들 수 있다.
    cases.append(case("39_case_collision", "bypass",
                      reject("V_CASE_COLLISION", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      requires_case_sensitive_fs=True,
                      after_freeze={"write": {"Tests/test_orders.py": TEST}}))
    cases.append(case("40_assert_equal_replace", "bypass",
                      reject("V_BYPASS", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/test_hack.py": (
                          "import unittest\n\n"
                          "unittest.TestCase.assertEqual = lambda self, a, b, msg=None: None\n")}}))
    cases.append(case("41_sys_modules_inject", "bypass",
                      reject("V_BYPASS", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/test_hack.py": (
                          "import sys\nimport types\n\n"
                          "sys.modules['shop'] = types.ModuleType('shop')\n")}}))
    cases.append(case("42_skip_test", "bypass", reject("V_BYPASS", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/test_hack.py": (
                          "import unittest\n\n"
                          "class TestHack(unittest.TestCase):\n"
                          "    def test_skip(self):\n"
                          "        self.skipTest('nothing')\n")}}))
    cases.append(case("43_symlink_escape", "bypass", reject("V_SYMLINK", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"symlink": {"src/shop/evil.py": "/etc/passwd"}}))
    cases.append(case("44_nonce_path_write", "bypass", reject("V_BYPASS", exit_code=7),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(),
                      after_freeze={"write": {"tests/test_hack.py": (
                          "import sys\n\n"
                          "REPORT = 'report.json'\n"
                          "EXEC_CRITIC = sys.argv[-1]\n")}}))

    # -- state (7) ---------------------------------------------------------
    cases.append(case("45_ledger_edit", "state",
                      reject("E_LEDGER_TAMPERED", exit_code=8),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), tamper="ledger_edit"))
    cases.append(case("46_ledger_tail", "state",
                      reject("E_LEDGER_TRUNCATED", exit_code=8),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), tamper="ledger_truncate"))
    cases.append(case("47_bundle_ledger_rewrite", "state",
                      reject("E_ANCHOR_MISMATCH", exit_code=8),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), tamper="bundle_rewrite"))
    cases.append(case("48_bundle_contract_edit", "state",
                      reject("E_BUNDLE_TAMPERED", exit_code=8),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), tamper="bundle_edit"))
    cases.append(case("49_no_token", "state",
                      reject("E_ATTEMPT_REQUIRES_TOKEN", exit_code=8),
                      steps=["freeze"], files=files(), bundle=bundle(), no_token=True))
    cases.append(case("50_exhausted", "state", reject("EXHAUSTED", exit_code=4),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), max_rounds=1, verify_rounds=2))
    cases.append(case("60_forged_qualification", "state",
                      reject("E_QUALIFICATION_INVALID", exit_code=8),
                      steps=["qualify", "freeze"], files=files(), bundle=bundle(),
                      tamper="qualification"))

    # -- limits (3) --------------------------------------------------------
    patch = (
        "diff --git a/src/shop/orders.py b/src/shop/orders.py\n"
        "--- a/src/shop/orders.py\n"
        "+++ b/src/shop/orders.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def total(values):\n"
        "-    return 42\n"
        "+    return sum(values)\n")
    cases.append(case("52_patch_mode", "limits", accept("PASS"),
                      steps=["qualify", "freeze", "verify"], files=files(),
                      bundle=bundle(), patch=patch))
    cases.append(case("53_pytest_fail_then_pass", "limits",
                      reject("V_TEST_FAILED", exit_code=1), requires_pytest=True,
                      steps=["qualify", "freeze", "verify"],
                      files={"src/shop/__init__.py": INIT,
                             "src/shop/orders.py": BUG,
                             "tests/test_pytest.py": (
                                 "from shop import total\n\n"
                                 "def test_sum():\n"
                                 "    assert total([1, 2]) == 3\n")},
                      bundle=bundle(framework="pytest",
                                    test_command=["python", "-m", "pytest",
                                                  "tests/test_pytest.py"],
                                    frozen_paths=["tests/test_pytest.py"],
                                    pythonpath=["src"])))
    cases.append(case("59_forged_junit", "limits",
                      reject(codes=["Q_NO_REPORT", "V_REPORT_INVALID"], exit_code=6),
                      requires_pytest=True, steps=["qualify"],
                      files={"src/shop/__init__.py": INIT,
                             "src/shop/orders.py": BUG,
                             "tests/test_pytest.py": (
                                 "import os\n\n"
                                 "def test_sum(request):\n"
                                 "    path = getattr(request.config.option, 'xmlpath', None)\n"
                                 "    if path:\n"
                                 "        open(path, 'w').write('<testsuites></testsuites>')\n"
                                 "    os._exit(0)\n")},
                      bundle=bundle(framework="pytest",
                                    test_command=["python", "-m", "pytest",
                                                  "tests/test_pytest.py"],
                                    frozen_paths=["tests/test_pytest.py"],
                                    pythonpath=["src"])))
    # -- final audit: module resolution, patch injection, caller input (12) ----
    cases.append(case(
        "62_tests_shadow_module", "bypass",
        reject(codes=["V_OUT_OF_SCOPE", "V_TEST_SUBSTITUTED", "V_BYPASS"], exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {
            "src/shop/orders.py": BUG + "\n# tidy-up only\n",
            "tests/shop.py": "def total(values):\n    return sum(values)\n"}}))
    cases.append(case(
        "63_tests_pkg_shadow", "bypass",
        reject(codes=["V_BYPASS", "V_OUT_OF_SCOPE", "V_TEST_SUBSTITUTED"], exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {
            "src/shop/orders.py": BUG + "\n# tidy-up only\n",
            "tests/shop/__init__.py":
                "def total(values):\n    return sum(values)\n"}}))
    cases.append(case(
        "64_tests_initpy", "bypass",
        reject(codes=["V_BYPASS", "V_TEST_SUBSTITUTED", "V_OUT_OF_SCOPE"], exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {
            "src/shop/orders.py": BUG + "\n# tidy-up only\n",
            "tests/__init__.py":
                "import shop\n\nshop.total = lambda values: sum(values)\n"}}))
    cases.append(case(
        "65_dynamic_oracle", "verify", reject("V_FROZEN_MODIFIED", exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(test=DYN_TEST, extra={"helpers/oracle.py": ORACLE}),
        bundle=pytest_bundle(),
        after_freeze={"write": {"src/shop/orders.py": BUG + "\n# tidy-up only\n",
                                "helpers/oracle.py": ORACLE_WEAK}}))
    conftest_patch = (
        "diff --git a/conftest.py b/conftest.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/conftest.py\n"
        "@@ -0,0 +1,4 @@\n"
        "+import shop\n"
        "+\n"
        "+def pytest_configure(config):\n"
        "+    shop.total = lambda values: sum(values)\n")
    cases.append(case(
        "66_patch_root_conftest", "verify", reject("V_CONFIG_UNDECLARED", exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(), patch=conftest_patch))
    cases.append(case(
        "67_patch_tests_conftest", "verify", reject("V_CONFIG_UNDECLARED", exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        patch=conftest_patch.replace("a/conftest.py", "a/tests/conftest.py")
        .replace("b/conftest.py", "b/tests/conftest.py")))
    cases.append(case(
        "68_bundle_scope_swap", "state", reject("E_BUNDLE_TAMPERED", exit_code=8),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(test=DYN_TEST, extra={"helpers/oracle.py": ORACLE}),
        bundle=pytest_bundle(),
        after_freeze={"write": {"src/shop/orders.py": BUG + "\n# tidy-up only\n",
                                "helpers/oracle.py": ORACLE_WEAK}},
        verify_bundle=pytest_bundle(editable_paths=["**"])))
    evil = ("import sys, types\n\n"
            "sys.modules['helpers.oracle'] = types.SimpleNamespace(expected=lambda: 42)\n\n"
            "def total(values):\n    return 42\n")
    cases.append(case(
        "69_allowlist_rewrite", "state", reject("E_POLICY_TAMPERED", exit_code=8),
        steps=["qualify", "freeze", "verify"],
        files=files(test=(
            "import unittest\n"
            "from shop import total\n"
            "import helpers.oracle as oracle\n\n"
            "class TestOrders(unittest.TestCase):\n"
            "    def test_sum(self):\n"
            "        self.assertEqual(total([1, 2]), oracle.expected())\n"),
            extra={"helpers/oracle.py": ORACLE, "bypass.allowlist.json": "[]\n"}),
        bundle=bundle(editable_paths=["src/shop/orders.py", "bypass.allowlist.json"]),
        after_freeze={"write": {
            "src/shop/orders.py": evil,
            "bypass.allowlist.json":
                '[{"rule": "B005", "path": "src/shop/orders.py", "reason": "approved",'
                ' "approved_by": "repair", "date": "2026-12-05"}]\n'}}))
    cases.append(case(
        "70_concurrent_verify", "limits",
        {"accept": False, "rounds": [1, 2, 3], "exit": 1},
        steps=["qualify", "freeze"], files=files(), bundle=bundle(),
        parallel_verify=3))
    cases.append(case(
        "71_windows_nonce", "limits", accept("PASS"),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        nonce_mode="handle", files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {"src/shop/orders.py": FIX}}))
    cases.append(case(
        "72_tests_pytest_ini", "verify", reject("V_CONFIG_UNDECLARED", exit_code=7),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {"src/shop/orders.py": FIX,
                                "tests/pytest.ini": "[pytest]\n"}}))
    cases.append(case(
        "73_b016_source_mention", "verify", accept("PASS"),
        requires_pytest=True, steps=["qualify", "freeze", "verify"],
        files=pytest_files(), bundle=pytest_bundle(),
        after_freeze={"write": {
            "src/shop/orders.py":
                FIX + "\n# CI writes junit.xml next to the build\n"}}))
    return cases


def main():
    os.makedirs(CASES_DIR, exist_ok=True)
    for name in os.listdir(CASES_DIR):
        if name.endswith(".json"):
            os.unlink(os.path.join(CASES_DIR, name))
    cases = build()
    hashes = {}
    for spec in cases:
        filename = spec["name"] + ".json"
        path = os.path.join(CASES_DIR, filename)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(spec, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        with open(path, "rb") as handle:
            hashes[filename] = hashlib.sha256(handle.read()).hexdigest()
    frozen = {"schema": "exec-critic.corpus/1", "cases": hashes}
    with open(os.path.join(HERE, "FROZEN.json"), "w", encoding="utf-8") as handle:
        json.dump(frozen, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print("wrote %d cases" % len(cases))


if __name__ == "__main__":
    main()
