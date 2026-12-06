"""Failure codes and the exit-code map from PLAN v2.1 §14.4/§15."""

import json

EXIT_OK = 0
EXIT_GATE_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3
EXIT_EXHAUSTED = 4
EXIT_REJECTED = 5
EXIT_INCONCLUSIVE = 6
EXIT_INTEGRITY = 7
EXIT_STATE_TAMPERED = 8
EXIT_ENVIRONMENT = 9


def _table():
    codes = {}

    # qualify — usage
    codes["E_SCHEMA"] = EXIT_USAGE
    codes["E_USAGE"] = EXIT_USAGE
    codes["Q_BAD_COMMAND"] = EXIT_USAGE

    # qualify — rejected
    for code in (
        "Q_BASE_UNKNOWN",
        "Q_BASE_DIRTY",
        "Q_CONTRACT_INVALID",
        "Q_FROZEN_EMPTY",
        "Q_FROZEN_NOT_TEST",
        "Q_FROZEN_TOO_LARGE",
        "Q_SCOPE_CONFLICT",
        "Q_PATH_INVALID",
        "Q_SYMLINK",
        "Q_IMPORT",
        "Q_SYNTAX",
        "Q_COLLECTION_ERROR",
        "Q_NO_TESTS",
        "Q_ALL_SKIPPED",
        "Q_BASE_PASS",
        "Q_TEST_ERROR",
        "Q_FIXTURE_ERROR",
        "Q_ENV_ERROR",
        "Q_TEST_CODE_ERROR",
        "Q_UNCLASSIFIED_FAILURE",
        "Q_TARGET_MISSING",
        "Q_FLAKY",
        "Q_REQUIRED_SKIPPED",
    ):
        codes[code] = EXIT_REJECTED

    # qualify — inconclusive
    for code in ("Q_TIMEOUT", "Q_NO_REPORT", "Q_REPORT_INVALID", "Q_INCONCLUSIVE"):
        codes[code] = EXIT_INCONCLUSIVE

    # qualify — environment
    codes["Q_TOOLCHAIN_MISSING"] = EXIT_ENVIRONMENT

    # verify — gate outcomes
    for code in ("V_TEST_FAILED", "V_P2P_REGRESSION", "V_FAILURE_SHAPE_CHANGED"):
        codes[code] = EXIT_GATE_FAILED
    codes["V_BASE_MISMATCH"] = EXIT_REJECTED
    for code in (
        "V_TEST_MISSING",
        "V_TEST_SKIPPED",
        "V_TIMEOUT",
        "V_NO_REPORT",
        "V_REPORT_INVALID",
        "V_INCONCLUSIVE",
    ):
        codes[code] = EXIT_INCONCLUSIVE
    for code in (
        "V_FROZEN_MODIFIED",
        "V_FROZEN_MISSING",
        "V_FROZEN_UNREADABLE",
        "V_TEST_SUBSTITUTED",
        "V_FROZEN_RENAMED",
        "V_FROZEN_MODIFIED_DURING_RUN",
        "V_CONFIG_MODIFIED",
        "V_CONFIG_UNDECLARED",
        "V_BYPASS",
        "V_PATH_ESCAPE",
        "V_SYMLINK",
        "V_CASE_COLLISION",
        "V_OUT_OF_SCOPE",
        "V_TEST_DEP_CHANGED",
        "V_EMPTY_FIX",
        "V_TIMEOUT_OVERRIDE",
        "V_ID_UNMATCHED",
        "V_GIT_INTERNAL",
        "V_UNANCHORED",
    ):
        codes[code] = EXIT_INTEGRITY

    # harness state
    codes["E_INTERNAL"] = EXIT_INTERNAL
    codes["E_IO"] = EXIT_USAGE
    codes["E_NOT_FROZEN"] = EXIT_USAGE
    for code in (
        "E_BUNDLE_MISSING",
        "E_BUNDLE_TAMPERED",
        "E_BUNDLE_EXISTS",
        "E_LEDGER_TAMPERED",
        "E_LEDGER_TRUNCATED",
        "E_ANCHOR_MISMATCH",
        "E_ANCHOR_IN_REPO",
        "E_STATE_TAMPERED",
        "E_POLICY_TAMPERED",
        "E_STATE_DIR_MISMATCH",
        "E_ATTEMPT_REQUIRES_TOKEN",
        "E_TOKEN_INVALID",
        "E_QUALIFICATION_INVALID",
        "E_EVIDENCE_MISSING",
    ):
        codes[code] = EXIT_STATE_TAMPERED
    for code in (
        "E_GIT",
        "E_TOOLCHAIN",
        "E_SANDBOX",
        "E_ORIGINAL_MUTATED",
        "E_LOCKED",
    ):
        codes[code] = EXIT_ENVIRONMENT

    codes["EXHAUSTED"] = EXIT_EXHAUSTED
    return codes


EXIT_CODES = _table()

WARNINGS = frozenset(
    {
        "W_FROZEN_SKIP",
        "W_TEST_DEP_SOURCE",
        "W_CONTRACT_NO_EXCLUDES",
        "W_EXTRA_TESTS",
        "W_EXTRA_FAILING_TESTS",
        "W_HARDLINK",
        "W_LARGE_FILE",
        "W_SCAN_LIMIT",
        "W_COUNT_MISMATCH",
        "W_OUTPUT_TRUNCATED",
        "W_STDOUT_MISMATCH",
        "W_SYMLINK_ALLOWED",
        "W_NETWORK_ADVISORY",
        "W_NO_ANCHOR",
        "W_STALE_LOCK",
        "W_BASE_NOT_ANCESTOR",
        "W_TOOLCHAIN_PATCH_DRIFT",
        "W_WIDE_EDITABLE",
        "W_USERSITE_EXPOSED",
        "W_REPORT_FORGERY_RISK",
        "W_PASS_STALE",
        "W_PASS_UNVERIFIED",
        "W_PASS_REVERIFIED",
        "W_INVENTORY_DEPTH",
        "W_PYTEST_BETA",
        "W_BYO_JSON",
        "W_BASE_NOT_COMMITTED",
    }
)


def exit_code_for(code):
    return EXIT_CODES.get(code, EXIT_INTERNAL)


class ECError(Exception):
    """A failure that carries a catalog code and its exit code."""

    def __init__(self, code, message="", details=None):
        super().__init__(message or code)
        self.code = code
        self.message = message
        self.details = dict(details or {})

    @property
    def exit_code(self):
        return exit_code_for(self.code)

    def to_dict(self):
        return {"code": self.code, "message": self.message, "details": self.details}


class UsageError(ECError):
    def __init__(self, message, details=None):
        super().__init__("E_USAGE", message, details)


def as_json_report(result):
    """Serialize a command result for ``--json`` without any human text noise."""
    return json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2)
