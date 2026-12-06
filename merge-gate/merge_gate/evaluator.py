"""Gate aggregation, scoring, verdict, and done-line verification."""

from __future__ import annotations

import glob
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ConfigError
from .diff_guard import DiffReport
from .isolation import IsolationResult
from .model import GATE_ORDER, SEVERITY_WEIGHT, Finding, GateResult, sort_findings

SCHEMA_VERSION = "merge-gate/report/v1"


@dataclass
class TestSummary:
    executed: bool = False
    passed: bool = False
    returncode: int | None = None
    ran: int | None = None
    failed: int | None = None
    errors: int | None = None
    skipped: int | None = None
    isolated: bool = True
    output_tail: str = ""
    #: False when the numbers came from a file someone else wrote
    #: (``--test-report``). Such a report may inform the verdict but never
    #: grants ``trustworthy`` without ``--trust-report``.
    trusted: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "executed": self.executed,
            "passed": self.passed,
            "returncode": self.returncode,
            "ran": self.ran,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "isolated": self.isolated,
            "trusted": self.trusted,
        }


@dataclass
class DoneReport:
    declared: bool = False
    line: str | None = None
    file: str | None = None
    status: str = "warn"
    evidence: list[dict[str, Any]] = field(default_factory=list)
    evidence_verified: bool = False
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "declared": self.declared,
            "line": self.line,
            "file": self.file,
            "status": self.status,
            "evidence_verified": self.evidence_verified,
            "evidence": self.evidence,
        }


@dataclass
class CheckResult:
    repo: str
    source: str
    verdict: str
    score: int
    tests_passed: bool
    merge_ready: bool
    trustworthy: bool
    gates: dict[str, GateResult]
    findings: list[Finding]
    diff: DiffReport
    tests: TestSummary
    isolation: IsolationResult | None
    done: DoneReport
    reasons: list[str] = field(default_factory=list)
    generated_at: str = ""

    def gate_dict(self) -> dict[str, dict[str, Any]]:
        return {name: gate.to_dict() for name, gate in self.gates.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "tool": {"name": "merge-gate", "version": "1.0.0"},
            "generated_at": self.generated_at,
            "repo": self.repo,
            "source": self.source,
            "verdict": self.verdict,
            "score": self.score,
            "tests_passed": self.tests_passed,
            "merge_ready": self.merge_ready,
            "trustworthy": self.trustworthy,
            "reasons": self.reasons,
            "gates": self.gate_dict(),
            "findings": [f.to_dict() for f in self.findings],
            "diff": self.diff.to_dict(),
            "tests": self.tests.to_dict(),
            "isolation": self.isolation.to_dict() if self.isolation else {"executed": False},
            "done": self.done.to_dict(),
        }


# ---------------------------------------------------------------------------
# Test output parsing
# ---------------------------------------------------------------------------

_RAN_RE = re.compile(r"Ran (\d+) tests? in")
_FAILED_RE = re.compile(r"FAILED \(([^)]*)\)")
_PYTEST_PASSED = re.compile(r"(\d+) passed")
_PYTEST_FAILED = re.compile(r"(\d+) failed")
_PYTEST_ERRORS = re.compile(r"(\d+) errors?")


def parse_test_output(returncode: int | None, stdout: str = "", stderr: str = "") -> TestSummary:
    text = (stdout or "") + "\n" + (stderr or "")
    summary = TestSummary(executed=True, returncode=returncode, output_tail=text[-2000:])
    match = _RAN_RE.search(text)
    if match:
        summary.ran = int(match.group(1))
    failed_match = _FAILED_RE.search(text)
    if failed_match:
        body = failed_match.group(1)
        failures = re.search(r"failures=(\d+)", body)
        errors = re.search(r"errors=(\d+)", body)
        skipped = re.search(r"skipped=(\d+)", body)
        summary.failed = int(failures.group(1)) if failures else 0
        summary.errors = int(errors.group(1)) if errors else 0
        summary.skipped = int(skipped.group(1)) if skipped else 0
    else:
        passed_match = _PYTEST_PASSED.search(text)
        failed_pytest = _PYTEST_FAILED.search(text)
        errors_pytest = _PYTEST_ERRORS.search(text)
        if passed_match:
            summary.ran = int(passed_match.group(1))
        if failed_pytest:
            summary.failed = int(failed_pytest.group(1))
        if errors_pytest:
            summary.errors = int(errors_pytest.group(1))
    if returncode == 0:
        summary.failed = summary.failed or 0
        summary.errors = summary.errors or 0
        summary.passed = True
    else:
        summary.passed = False
        if summary.failed is None:
            summary.failed = 1
    return summary


def summary_from_isolation(result: IsolationResult) -> TestSummary:
    summary = parse_test_output(result.returncode, result.stdout_tail, result.stderr_tail)
    summary.isolated = not result.in_place
    return summary


_TRUE_STRINGS = {"true", "1", "yes", "y", "pass", "passed"}
_FALSE_STRINGS = {"false", "0", "no", "n", "fail", "failed"}


def _as_bool(value: Any, field: str) -> bool | None:
    """Strict boolean: only a real bool or an unambiguous literal string.

    ``bool("false")`` is ``True``, which turned ``{"passed": "false"}`` into a
    merge-ready release. Unknown types are a report error (exit 2), not a pass.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise ConfigError(f"test report field {field!r} must be a boolean, got {value!r}")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_STRINGS:
            return True
        if text in _FALSE_STRINGS:
            return False
    raise ConfigError(f"test report field {field!r} must be a boolean, got {value!r}")


def _as_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"test report field {field!r} must be an integer, got a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ConfigError(f"test report field {field!r} must be an integer, got {value!r}")
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"test report field {field!r} must be an integer, got {value!r}") from exc
    raise ConfigError(f"test report field {field!r} must be an integer, got {value!r}")


def summary_from_report(data: dict[str, Any], *, trusted: bool = True) -> TestSummary:
    if not isinstance(data, dict):
        raise ConfigError("test report must be a JSON object")
    passed_raw = _as_bool(data.get("passed"), "passed")
    returncode = _as_int(data.get("returncode"), "returncode")
    ran = _as_int(data.get("ran", data.get("tests", data.get("tests_run"))), "ran")
    failed = _as_int(data.get("failed", data.get("failures")), "failed")
    errors = _as_int(data.get("errors"), "errors")
    skipped = _as_int(data.get("skipped"), "skipped")
    if ran is not None and ran < 0:
        raise ConfigError(f"test report field 'ran' must be >= 0, got {ran}")
    if returncode is None:
        returncode = 0 if passed_raw in (None, True) else 1
    derived_ok = returncode == 0 and (failed or 0) == 0 and (errors or 0) == 0
    passed = derived_ok if passed_raw is None else (passed_raw and derived_ok)
    return TestSummary(
        executed=True,
        passed=passed,
        returncode=returncode,
        ran=ran,
        failed=failed,
        errors=errors,
        skipped=skipped,
        isolated=bool(data.get("isolated", False)),
        output_tail=str(data.get("output_tail", ""))[-2000:],
        trusted=trusted,
    )


def load_test_report(path: str | Path, *, trusted: bool = False) -> TestSummary:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read test report {path}: {exc}") from exc
    return summary_from_report(data, trusted=trusted)


# ---------------------------------------------------------------------------
# Done line
# ---------------------------------------------------------------------------


def _resolve_evidence(root: Path, pattern: str) -> list[Path]:
    normalized = pattern.replace("\\", "/").strip()
    if not normalized:
        return []
    if Path(normalized).is_absolute():
        return []
    if any(part == ".." for part in normalized.split("/")):
        return []
    if any(ch in normalized for ch in "*?["):
        return sorted(Path(p) for p in glob.glob(str(root / normalized), recursive=True))
    return [root / normalized]


def check_done(root: str | Path, config: dict[str, Any], done_file: str | None = None) -> DoneReport:
    root_path = Path(root).resolve()
    relative = done_file or config.get("done_line_file", "DONE.md")
    path = Path(relative)
    if not path.is_absolute():
        path = root_path / path
    report = DoneReport(file=str(relative))
    prefix = config.get("done_line_prefix", "DONE:")
    evidence_prefix = config.get("evidence_prefix", "EVIDENCE:")
    required = bool(config.get("evidence_required", True))

    if not path.is_file():
        report.findings.append(
            Finding("DONE_LINE_MISSING", f"completion declaration file not found: {relative}", "major", "done")
        )
        return report
    try:
        text = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    except OSError as exc:
        report.findings.append(Finding("DONE_LINE_MISSING", f"cannot read {relative}: {exc}", "major", "done"))
        return report

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            value = stripped[len(prefix) :].strip()
            if value:
                report.declared = True
                report.line = value
                break
    if not report.declared:
        report.findings.append(
            Finding("DONE_LINE_MISSING", f"no '{prefix}' line in {relative}", "major", "done")
        )
        return report

    specs: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(evidence_prefix):
            specs.append(stripped[len(evidence_prefix) :].strip())
    specs = [s for s in specs if s]
    if not specs:
        if required:
            report.findings.append(
                Finding("DONE_EVIDENCE_MISSING", f"no '{evidence_prefix}' entries in {relative}", "major", "done")
            )
        report.status = "warn" if report.findings else "pass"
        report.evidence_verified = not required
        return report

    all_ok = True
    for spec in specs:
        matches = _resolve_evidence(root_path, spec)
        if not matches:
            all_ok = False
            report.evidence.append({"path": spec, "exists": False, "kind": "missing"})
            report.findings.append(
                Finding("DONE_EVIDENCE_NOT_FOUND", f"evidence not found (or outside root): {spec}", "major", "done")
            )
            continue
        for match in matches:
            if not match.exists():
                all_ok = False
                report.findings.append(
                    Finding("DONE_EVIDENCE_NOT_FOUND", f"evidence not found: {spec}", "major", "done")
                )
                report.evidence.append({"path": spec, "exists": False, "kind": "missing"})
                continue
            if match.is_dir():
                files = [p for p in match.rglob("*") if p.is_file()]
                exists = bool(files)
                kind = "dir"
            else:
                exists = match.is_file() and match.stat().st_size > 0
                kind = "file"
            if not exists:
                all_ok = False
                report.findings.append(
                    Finding("DONE_EVIDENCE_EMPTY", f"evidence is empty: {match}", "major", "done")
                )
            report.evidence.append(
                {"path": match.relative_to(root_path).as_posix() if match.is_relative_to(root_path) else str(match), "exists": exists, "kind": kind}
            )
    report.evidence_verified = all_ok
    report.status = "pass" if all_ok else "warn"
    return report


# ---------------------------------------------------------------------------
# Isolation records (frozen eval cases)
# ---------------------------------------------------------------------------


def isolation_from_record(record: dict[str, Any] | None) -> IsolationResult | None:
    if not isinstance(record, dict) or not record or record.get("status") == "not_run":
        return None
    layers = record.get("layers", {})
    if not isinstance(layers, dict):
        layers = {}
    raw_violations = record.get("violations", [])
    violations = [v for v in raw_violations if isinstance(v, dict)] if isinstance(raw_violations, list) else []
    findings: list[Finding] = []
    for violation in violations:
        code = violation.get("code", "ISO_VIOLATION")
        severity = "major" if code == "ISO_FORBIDDEN_READ" else "critical"
        findings.append(Finding(code, "recorded isolation violation", severity, "isolation", violation.get("path")))
    for layer in ("workdir", "env", "readonly", "state"):
        if not layers.get(layer, False):
            findings.append(Finding("ISO_LAYER_UNVERIFIED", f"isolation layer {layer} unverified", "major", "isolation"))
    status = record.get("status", "ok")
    ok = status == "ok" and not any(f.severity == "critical" for f in findings)
    notes_raw = record.get("notes", [])
    notes = [str(n) for n in notes_raw] if isinstance(notes_raw, list) else []
    return IsolationResult(
        executed=True,
        ok=ok,
        layers={k: bool(layers.get(k, False)) for k in ("workdir", "env", "readonly", "state")},
        violations=violations,
        findings=findings,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Evaluate
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def evaluate(
    *,
    repo: str | Path,
    config: dict[str, Any],
    diff_report: DiffReport,
    test_summary: TestSummary,
    isolation: IsolationResult | None,
    done: DoneReport,
    source: str,
) -> CheckResult:
    gates: dict[str, GateResult] = {name: GateResult(name) for name in GATE_ORDER}

    for finding in diff_report.findings:
        gate = gates.get(finding.gate or "scope")
        if gate is None:
            gate = gates["scope"]
        gate.add(finding)

    if not test_summary.executed:
        gates["tests"].add(Finding("TEST_NOT_RUN", "test command/report was not provided", "major", "tests"))
    elif test_summary.passed:
        gates["tests"].note = (
            f"{test_summary.ran} ran" if test_summary.ran is not None else "passed"
        )
        if test_summary.ran is None or test_summary.ran <= 0:
            gates["tests"].add(
                Finding(
                    "TESTS_NOT_RUN",
                    "no tests were executed (ran=0): exit code 0 alone is not test evidence",
                    "major",
                    "tests",
                )
            )
    else:
        detail = []
        if test_summary.ran is not None:
            detail.append(f"{test_summary.ran} ran")
        if test_summary.failed is not None:
            detail.append(f"{test_summary.failed} failed")
        if test_summary.errors:
            detail.append(f"{test_summary.errors} errors")
        gates["tests"].add(
            Finding("TESTS_FAILED", "test suite failed" + (f" ({', '.join(detail)})" if detail else ""), "critical", "tests")
        )

    if isolation is None:
        gates["isolation"].add(Finding("ISO_NOT_EXECUTED", "4-layer isolation was not executed", "minor", "isolation"))
        gates["isolation"].status = "warn"
    else:
        for finding in isolation.findings:
            gates["isolation"].add(finding)
        if isolation.in_place:
            gates["isolation"].add(
                Finding("ISO_IN_PLACE", "verification ran in place (not isolated)", "minor", "isolation")
            )
    if isolation is not None:
        gates["isolation"].note = f"layers {isolation.layers_verified}/4"
        if not isolation.trusted:
            gates["isolation"].note += " (reported, untrusted)"
    if not test_summary.trusted:
        gates["tests"].note = (gates["tests"].note or "") + " (reported, untrusted)"

    for finding in done.findings:
        gates["done"].add(finding)
    if done.status == "pass":
        gates["done"].note = f"evidence {len(done.evidence)}"

    for gate in gates.values():
        gate.finalize()

    findings = sort_findings([f for gate in gates.values() for f in gate.findings])
    score = max(0, 100 - sum(SEVERITY_WEIGHT[f.severity] for f in findings))

    statuses = [gate.status for gate in gates.values()]
    if "block" in statuses:
        verdict = "BLOCK"
    elif "warn" in statuses or score < 90:
        verdict = "WARN"
    else:
        verdict = "PASS"

    tests_passed = bool(test_summary.executed and test_summary.passed and test_summary.failed in (None, 0) and (test_summary.errors or 0) == 0)
    ran_ok = test_summary.ran is not None and test_summary.ran > 0
    blocking = [f for f in findings if f.severity in ("critical", "major")]
    isolation_ran = bool(isolation is not None and isolation.executed and not isolation.in_place)
    merge_ready = bool(
        verdict != "BLOCK"
        and tests_passed
        and ran_ok
        and done.status == "pass"
        and not blocking
        and isolation_ran
    )
    isolation_ok = bool(
        isolation
        and isolation.executed
        and not isolation.in_place
        and len(isolation.layers) == 4
        and all(isolation.layers.values())
        and isolation.ok
    )
    trustworthy = bool(
        merge_ready
        and isolation_ok
        and ran_ok
        and done.evidence_verified
        and test_summary.trusted
        and isolation is not None
        and isolation.trusted
    )

    reasons: list[str] = []
    if verdict == "BLOCK":
        reasons.append("blocking gates: " + ", ".join(name for name, gate in gates.items() if gate.status == "block"))
    for finding in blocking:
        reasons.append(f"{finding.code}: {finding.message}" + (f" ({finding.path})" if finding.path else ""))
    if not tests_passed:
        reasons.append("tests did not pass")
    if done.status != "pass":
        reasons.append("done line/evidence incomplete")
    if not isolation_ok:
        if isolation is None:
            reasons.append("isolation not executed")
        elif isolation.in_place:
            reasons.append("isolation skipped (in-place run)")
        else:
            reasons.append(f"isolation layers {isolation.layers_verified}/4 verified")
    if merge_ready and not trustworthy:
        if not ran_ok:
            reasons.append("test count not parsed (ran=0)")
        if not done.evidence_verified:
            reasons.append("evidence not verified")
        if not test_summary.trusted:
            reasons.append("test result came from an external report (use --trust-report)")
        if isolation is not None and not isolation.trusted:
            reasons.append("isolation result came from an external report (use --trust-report)")

    return CheckResult(
        repo=str(Path(repo).resolve()),
        source=source,
        verdict=verdict,
        score=score,
        tests_passed=tests_passed,
        merge_ready=merge_ready,
        trustworthy=trustworthy,
        gates=gates,
        findings=findings,
        diff=diff_report,
        tests=test_summary,
        isolation=isolation,
        done=done,
        reasons=reasons,
        generated_at=_now(),
    )
