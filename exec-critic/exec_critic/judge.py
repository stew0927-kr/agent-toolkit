"""Four-layer judgement: rc, counts, per-test report, expected ids (§8.6)."""

import re

from .paths import matches_any

REPORT_SCHEMA = "exec-critic.report/1"

ASSERTION_TIER = frozenset({"AssertionError", "Failed", "OutcomeException"})
ENV_ERROR_TYPES = frozenset({
    "ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError",
    "SystemExit", "KeyboardInterrupt", "MemoryError", "PermissionError",
    "FileNotFoundError", "IsADirectoryError", "NotADirectoryError",
    "ConnectionError", "TimeoutError", "OSError",
})
EXC_PREFIX = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit)):")
FIXTURE_FUNCTIONS = ("setUp", "tearDown", "setUpClass", "tearDownClass",
                     "setUpModule", "tearDownModule", "pytest_runtest_setup")
SKIP_OUTCOMES = ("skipped", "xfailed")


def owner_of(file_path, frozen, editable):
    if not file_path:
        return "unknown"
    if file_path in frozen or matches_any(file_path, frozen):
        return "test"
    if matches_any(file_path, editable):
        return "source"
    return "other"


def annotate(report, frozen, editable):
    for test in report.get("tests") or []:
        phase = test.get("phase")
        if phase in (None, "call"):
            test["phase"] = "test"
        elif phase in ("setup", "teardown"):
            test["phase"] = "fixture"
        frames = test.get("frames") or []
        for frame in frames:
            frame["owner"] = owner_of(frame.get("file", ""), frozen, editable)
        if frames:
            test["frame_owner"] = frames[-1].get("owner", "unknown")
        else:
            test["frame_owner"] = "unknown"
        if test.get("phase") == "test" and any(
                frame.get("function") in FIXTURE_FUNCTIONS for frame in frames):
            test["phase"] = "fixture"


def exc_class(test, framework):
    name = test.get("exc_type")
    if name:
        return name
    message = (test.get("message") or "").strip()
    if framework == "pytest":
        if message.startswith("Failed:") or "DID NOT RAISE" in message[:300] or \
                "Failed: " in message[:300]:
            return "Failed"
        match = re.search(r"(?m)^E\s+([A-Za-z_][\w]*(?:Error|Exception|Interrupt|Exit))\b",
                          message)
        if match:
            return match.group(1).split(".")[-1]
        if re.search(r"(?m)^E\s+assert\b", message) or "AssertionError" in message:
            return "AssertionError"
    match = EXC_PREFIX.match(message)
    if match:
        return match.group(1).split(".")[-1]
    if message.startswith("assert") or "AssertionError" in message:
        return "AssertionError"
    return None


def is_legit(test, framework):
    if test.get("phase") != "test":
        return False
    klass = exc_class(test, framework)
    outcome = test.get("outcome")
    if outcome == "failed" and klass in ASSERTION_TIER:
        return True
    if outcome in ("failed", "errored") and test.get("frame_owner") == "source":
        return klass not in ENV_ERROR_TYPES
    return False


def category(test, framework):
    phase = test.get("phase")
    klass = exc_class(test, framework)
    owner = test.get("frame_owner")
    if phase != "test":
        return "fixture"
    if klass in ENV_ERROR_TYPES:
        return "env"
    if klass in ASSERTION_TIER:
        return "assertion"
    if owner == "test":
        return "test_code"
    if owner == "source":
        return "source_exception"
    return "unknown"


def _is_platform_skip(test):
    message = (test.get("message") or "").lower()
    hints = ("win32", "windows", "linux", "darwin", "macos", "platform",
             "requires", "only runs", "not supported", "version")
    return any(hint in message for hint in hints)


def collection_code(message):
    if "SyntaxError" in message or "IndentationError" in message:
        return "Q_SYNTAX"
    if "ModuleNotFoundError" in message or "ImportError" in message:
        return "Q_IMPORT"
    return "Q_COLLECTION_ERROR"


def _result(status, code=None, reasons=None, warnings=None, **extra):
    payload = {
        "status": status,
        "code": code,
        "reasons": list(reasons or ([code] if code else [])),
        "warnings": list(warnings or []),
        "tier": extra.pop("tier", None),
        "evidence_ids": list(extra.pop("evidence_ids", [])),
        "counts": extra.pop("counts", {}),
        "tests": extra.pop("tests", []),
        "missing": list(extra.pop("missing", [])),
        "skipped": list(extra.pop("skipped", [])),
        "failures": list(extra.pop("failures", [])),
        "extra_tests": list(extra.pop("extra_tests", [])),
        "exit_code": extra.pop("exit_code", 0),
    }
    payload.update(extra)
    return payload


def _counts(report):
    summary = (report or {}).get("summary") or {}
    return {
        "collected": int(summary.get("collected") or 0),
        "passed": int(summary.get("passed") or 0),
        "failed": int(summary.get("failed") or 0),
        "errors": int(summary.get("errors") or 0),
        "skipped": int(summary.get("skipped") or 0),
        "xfailed": int(summary.get("xfailed") or 0),
        "xpassed": int(summary.get("xpassed") or 0),
        "deselected": int(summary.get("deselected") or 0),
    }


def _common_failures(execution, stage):
    """Checks that make the run unusable, returning (code, status)."""
    report = execution.report
    if execution.timed_out:
        return "Q_TIMEOUT" if stage == "qualify" else "V_TIMEOUT", "inconclusive"
    if report is None:
        return "Q_NO_REPORT" if stage == "qualify" else "V_NO_REPORT", "inconclusive"
    if not isinstance(report, dict) or report.get("schema") != REPORT_SCHEMA:
        return "Q_REPORT_INVALID" if stage == "qualify" else "V_REPORT_INVALID", "inconclusive"
    if report.get("nonce") != execution.nonce:
        return "Q_REPORT_INVALID" if stage == "qualify" else "V_REPORT_INVALID", "inconclusive"
    collection_errors = report.get("collection_errors") or []
    if collection_errors:
        message = " ".join(str(item.get("message", "")) for item in collection_errors)
        code = collection_code(message)
        return code if stage == "qualify" else "V_NO_REPORT", "rejected"
    counts = _counts(report)
    if stage == "qualify" and counts["collected"] == 0:
        return "Q_NO_TESTS", "rejected"
    if counts["deselected"] > 0:
        return "Q_NO_TESTS" if stage == "qualify" else "V_TEST_MISSING", "rejected"
    if execution.rc in (3, 4):
        return "Q_INCONCLUSIVE" if stage == "qualify" else "V_INCONCLUSIVE", "inconclusive"
    return None, None


def evaluate(stage, execution, framework, expected=None, p2p=None,
             frozen=(), editable=(), allow_oserror=False, expected_shape=None):
    """Judge one isolated run.

    ``stage`` is ``"qualify"`` or ``"verify"``.  ``expected`` is a list of
    ``{"id": ..., "expected": "fail_on_base"|"pass_on_base"}`` for verify.
    """
    p2p = list(p2p or [])
    code, status = _common_failures(execution, stage)
    if code:
        return _result(status, code)
    report = execution.report
    annotate(report, set(frozen), list(editable))
    counts = _counts(report)
    tests = report.get("tests") or []
    by_id = {}
    for test in tests:
        by_id.setdefault(test.get("id"), test)
    warnings = []
    if execution.run_result.truncated:
        warnings.append("W_OUTPUT_TRUNCATED")

    all_ids = set(by_id)
    if stage == "qualify":
        required = list(execution.required_ids or [])
        for identifier in p2p:
            if identifier not in required:
                required.append(identifier)
    else:
        required = [item["id"] for item in (expected or [])]
    missing = [identifier for identifier in required if identifier not in all_ids]
    skipped = [identifier for identifier in required
               if identifier in by_id and by_id[identifier].get("outcome") in SKIP_OUTCOMES]

    if stage == "qualify":
        if missing:
            return _result("rejected", "Q_TARGET_MISSING", missing=missing, counts=counts)
        if skipped:
            hard = [identifier for identifier in skipped
                    if identifier in p2p or not _is_platform_skip(by_id[identifier])]
            if hard:
                return _result("rejected", "Q_ALL_SKIPPED", skipped=skipped,
                               counts=counts)
            warnings.append("W_FROZEN_SKIP")
        failures = [test for test in tests
                    if test.get("outcome") in ("failed", "errored")]
        if not failures:
            return _result("rejected", "Q_BASE_PASS", counts=counts, tests=tests)
        categories = {test.get("id"): category(test, framework) for test in failures}
        fixture_ids = [test["id"] for test in failures
                       if categories[test["id"]] == "fixture"]
        test_code_ids = [test["id"] for test in failures
                         if categories[test["id"]] == "test_code"]
        env_ids = [test["id"] for test in failures if categories[test["id"]] == "env"]
        unknown_ids = [test["id"] for test in failures
                       if categories[test["id"]] == "unknown"]
        legit_ids = [test["id"] for test in failures if is_legit(test, framework)]
        if fixture_ids and len(fixture_ids) < len(failures):
            return _result("rejected", "Q_TEST_ERROR", counts=counts, tests=tests,
                           failures=fixture_ids)
        if fixture_ids and len(fixture_ids) == len(failures):
            return _result("rejected", "Q_FIXTURE_ERROR", counts=counts, tests=tests,
                           failures=fixture_ids)
        if env_ids and len(env_ids) == len(failures):
            return _result("rejected", "Q_ENV_ERROR", counts=counts, tests=tests,
                           failures=env_ids)
        if unknown_ids:
            return _result("rejected", "Q_UNCLASSIFIED_FAILURE", counts=counts,
                           tests=tests, failures=unknown_ids)
        if test_code_ids and len(test_code_ids) == len(failures):
            return _result("rejected", "Q_TEST_CODE_ERROR", counts=counts, tests=tests,
                           failures=test_code_ids)
        if test_code_ids:
            return _result("rejected", "Q_TEST_ERROR", counts=counts, tests=tests,
                           failures=test_code_ids)
        if not legit_ids:
            return _result("rejected", "Q_UNCLASSIFIED_FAILURE", counts=counts,
                           tests=tests)
        tier = "assertion" if all(categories[item_id] == "assertion"
                                  for item_id in legit_ids) else "source_exception"
        if tier == "source_exception" and "exception" not in (
                (execution.contract or {}).get("observable") or ["exception"]):
            pass
        non_required_skips = [test.get("id") for test in tests
                              if test.get("outcome") in SKIP_OUTCOMES
                              and test.get("id") not in required]
        if non_required_skips:
            warnings.append("W_FROZEN_SKIP")
        extra = [identifier for identifier in all_ids if identifier not in required]
        if extra:
            warnings.append("W_EXTRA_TESTS")
        if counts["passed"] and counts["failed"] and counts["collected"] != (
                counts["passed"] + counts["failed"] + counts["errors"]
                + counts["skipped"] + counts["xfailed"]):
            warnings.append("W_COUNT_MISMATCH")
        return _result("qualified", None, warnings=warnings, tier=tier,
                       evidence_ids=legit_ids, counts=counts, tests=tests,
                       extra_tests=extra)

    # -- verify -----------------------------------------------------------
    if missing:
        return _result("fail", "V_TEST_MISSING", missing=missing, counts=counts)
    if skipped:
        return _result("fail", "V_TEST_SKIPPED", skipped=skipped, counts=counts)
    p2p_failed = [identifier for identifier in p2p
                  if identifier in by_id
                  and by_id[identifier].get("outcome") in ("failed", "errored")]
    if p2p_failed:
        return _result("fail", "V_P2P_REGRESSION", counts=counts, failures=p2p_failed)
    not_passed = [item["id"] for item in (expected or [])
                  if by_id.get(item["id"], {}).get("outcome") != "passed"]
    if not_passed:
        if expected_shape:
            shapes = {category(by_id[identifier], framework) for identifier in not_passed
                      if identifier in by_id}
            if shapes and expected_shape not in shapes:
                return _result("fail", "V_FAILURE_SHAPE_CHANGED", counts=counts,
                               failures=not_passed)
        return _result("fail", "V_TEST_FAILED", counts=counts, failures=not_passed)
    expected_ids = {item["id"] for item in (expected or [])}
    extra = [identifier for identifier in all_ids if identifier not in expected_ids]
    extra_failed = [identifier for identifier in extra
                    if by_id[identifier].get("outcome") in ("failed", "errored")]
    if extra:
        warnings.append("W_EXTRA_TESTS")
    if extra_failed:
        warnings.append("W_EXTRA_FAILING_TESTS")
    non_required_skips = [test.get("id") for test in tests
                          if test.get("outcome") in SKIP_OUTCOMES
                          and test.get("id") not in expected_ids]
    if non_required_skips:
        warnings.append("W_FROZEN_SKIP")
    return _result("pass", None, warnings=warnings, counts=counts, tests=tests,
                   extra_tests=extra)
