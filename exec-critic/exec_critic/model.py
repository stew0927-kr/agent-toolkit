"""Bundle parsing, validation and shared execution records (§6.1)."""

import re

from . import canon
from .errors import ECError

BUNDLE_SCHEMA = "exec-critic.test-bundle/1"
CONTRACT_SCHEMA = "exec-critic.contract/1"
OBSERVABLES = {"return_value", "exception", "side_effect", "stdout", "file"}
FRAMEWORKS = {"pytest", "unittest", "json"}
IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

REQUIRED_BUNDLE_FIELDS = ("schema", "issue_id", "attempt_id", "base_commit", "framework",
                          "test_command", "frozen_paths", "editable_paths", "under_test")


class Bundle(object):
    """A validated test bundle."""

    def __init__(self, data):
        self.data = data
        self.validate()

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    @classmethod
    def load(cls, path):
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            raise ECError("E_SCHEMA", "cannot read bundle: %s" % exc)
        try:
            data = canon.check_document(raw, what="bundle")
        except ValueError as exc:
            raise ECError("E_SCHEMA", str(exc))
        return cls(data)

    # -- accessors ---------------------------------------------------------
    @property
    def schema(self):
        return self.data.get("schema")

    @property
    def issue_id(self):
        return self.data.get("issue_id")

    @property
    def attempt_id(self):
        return self.data.get("attempt_id")

    @property
    def base_commit(self):
        return self.data.get("base_commit")

    @property
    def framework(self):
        return self.data.get("framework")

    @property
    def test_command(self):
        return list(self.data.get("test_command") or [])

    @property
    def frozen_paths(self):
        return list(self.data.get("frozen_paths") or [])

    @property
    def editable_paths(self):
        return list(self.data.get("editable_paths") or [])

    @property
    def under_test(self):
        return list(self.data.get("under_test") or [])

    @property
    def exclude_from_freeze(self):
        return list(self.data.get("exclude_from_freeze") or [])

    @property
    def excluded_paths(self):
        return [item.get("path") for item in self.exclude_from_freeze if item.get("path")]

    @property
    def pythonpath(self):
        return list(self.data.get("pythonpath") or [])

    @property
    def pytest_plugins(self):
        return list(self.data.get("pytest_plugins") or [])

    @property
    def auto_freeze(self):
        value = self.data.get("auto_freeze") or {}
        return {"enabled": bool(value.get("enabled", True)),
                "extra_globs": list(value.get("extra_globs") or [])}

    @property
    def timeout_s(self):
        return int(self.data.get("timeout_s", 300))

    @property
    def repeat(self):
        return int(self.data.get("repeat", 1))

    @property
    def contract(self):
        return self.data.get("behavior_contract") or {}

    @property
    def p2p(self):
        return list(self.contract.get("p2p") or [])

    @property
    def title(self):
        return self.data.get("title", "")

    def normalized(self):
        """The bundle with defaults filled in — this is what gets hashed."""
        out = {
            "schema": self.schema,
            "issue_id": self.issue_id,
            "attempt_id": self.attempt_id,
            "base_commit": self.base_commit,
            "framework": self.framework,
            "test_command": self.test_command,
            "frozen_paths": self.frozen_paths,
            "editable_paths": self.editable_paths,
            "under_test": self.under_test,
            "exclude_from_freeze": self.exclude_from_freeze,
            "pythonpath": self.pythonpath,
            "pytest_plugins": self.pytest_plugins,
            "auto_freeze": self.auto_freeze,
            "timeout_s": self.timeout_s,
            "repeat": self.repeat,
            "behavior_contract": self.contract,
        }
        for optional in ("title", "notes"):
            if optional in self.data:
                out[optional] = self.data[optional]
        return out

    # -- validation -------------------------------------------------------
    def validate(self):
        data = self.data
        if not isinstance(data, dict):
            raise ECError("E_SCHEMA", "bundle must be a JSON object")
        for field in REQUIRED_BUNDLE_FIELDS:
            if field not in data:
                raise ECError("E_SCHEMA", "missing field: %s" % field)
        if data.get("schema") != BUNDLE_SCHEMA:
            raise ECError("E_SCHEMA", "schema must be %s" % BUNDLE_SCHEMA)
        for field in ("issue_id", "attempt_id"):
            value = data.get(field)
            if not isinstance(value, str) or not IDENTIFIER.match(value):
                raise ECError("E_SCHEMA", "invalid %s" % field)
        if "env" in data:
            raise ECError("Q_BAD_COMMAND", "env is not accepted (v1)")
        if not isinstance(data.get("base_commit"), str) or not data["base_commit"].strip():
            raise ECError("E_SCHEMA", "base_commit must be a non-empty string")
        if data.get("framework") not in FRAMEWORKS:
            raise ECError("Q_BAD_COMMAND", "framework must be one of %s" % sorted(FRAMEWORKS))
        command = data.get("test_command")
        if not isinstance(command, list) or not command or not all(
                isinstance(item, str) for item in command):
            raise ECError("Q_BAD_COMMAND", "test_command must be a non-empty argv array")
        frozen = data.get("frozen_paths")
        if not isinstance(frozen, list):
            raise ECError("E_SCHEMA", "frozen_paths must be a list")
        if not frozen:
            raise ECError("Q_FROZEN_EMPTY", "frozen_paths is empty")
        editable = data.get("editable_paths")
        if not isinstance(editable, list) or not editable:
            raise ECError("Q_CONTRACT_INVALID", "editable_paths must be a non-empty list")
        if not all(isinstance(item, str) for item in editable):
            raise ECError("Q_CONTRACT_INVALID", "editable_paths entries must be strings")
        under_test = data.get("under_test")
        if not isinstance(under_test, list) or not under_test:
            raise ECError("Q_CONTRACT_INVALID", "under_test must be a non-empty list")
        if not all(isinstance(item, str) for item in under_test):
            raise ECError("Q_CONTRACT_INVALID", "under_test entries must be strings")
        for item in self.exclude_from_freeze:
            if not isinstance(item, dict) or not item.get("path"):
                raise ECError("Q_PATH_INVALID", "exclude_from_freeze entries need path+reason")
        for item in self.pythonpath:
            if not isinstance(item, str):
                raise ECError("Q_PATH_INVALID", "pythonpath entries must be strings")
        if not all(isinstance(item, str) for item in self.pytest_plugins):
            raise ECError("Q_BAD_COMMAND", "pytest_plugins entries must be names")
        timeout = data.get("timeout_s", 300)
        if not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ECError("Q_BAD_COMMAND", "timeout_s must be 1..3600")
        repeat = data.get("repeat", 1)
        if not isinstance(repeat, int) or not 1 <= repeat <= 3:
            raise ECError("Q_BAD_COMMAND", "repeat must be 1..3")
        self._validate_contract()

    def _validate_contract(self):
        contract = self.data.get("behavior_contract")
        if not isinstance(contract, dict):
            raise ECError("Q_CONTRACT_INVALID", "behavior_contract is required")
        if contract.get("schema") not in (None, CONTRACT_SCHEMA):
            raise ECError("Q_CONTRACT_INVALID", "behavior_contract.schema must be %s"
                          % CONTRACT_SCHEMA)
        requirement = contract.get("requirement")
        if not isinstance(requirement, str) or not 5 <= len(requirement) <= 500:
            raise ECError("Q_CONTRACT_INVALID", "requirement must be 5..500 chars")
        observable = contract.get("observable")
        if not isinstance(observable, list) or not observable:
            raise ECError("Q_CONTRACT_INVALID", "observable must be a non-empty list")
        if not set(observable) <= OBSERVABLES:
            raise ECError("Q_CONTRACT_INVALID",
                          "observable must be a subset of %s" % sorted(OBSERVABLES))
        if contract.get("must_fail_on_base") is not True:
            raise ECError("Q_CONTRACT_INVALID", "must_fail_on_base must be true")
        p2p = contract.get("p2p", [])
        if not isinstance(p2p, list) or not all(isinstance(item, str) for item in p2p):
            raise ECError("Q_CONTRACT_INVALID", "p2p must be a list of ids")
        excludes = contract.get("excludes", [])
        if not isinstance(excludes, list):
            raise ECError("Q_CONTRACT_INVALID", "excludes must be a list")


class Execution(object):
    """Everything one isolated run produced."""

    def __init__(self, run_result):
        self.run_result = run_result
        self.report = None
        self.report_path = None
        self.report_bytes = None
        self.report_sha256 = None
        self.collect_ids = None
        self.junit_path = None
        self.junit_bytes = None
        self.junit_sha256 = None
        self.exec_plan = None
        self.exec_plan_sha256 = None
        self.nonce = None
        self.nonce_source = None
        self.verdict_path = None
        self.required_ids = []
        self.contract = {}
        self.toolchain = None
        self.archive_sha256 = None
        self.run_id = None
        self.modules = {}
        self.frozen_tampered = []

    @property
    def rc(self):
        return self.run_result.rc

    @property
    def timed_out(self):
        return self.run_result.timed_out


def failed_ids(report):
    out = []
    for test in (report or {}).get("tests") or []:
        if test.get("outcome") in ("failed", "errored"):
            out.append(test.get("id"))
    return out
