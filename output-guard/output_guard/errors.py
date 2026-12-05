"""Core value objects: Issue, Severity, Stage, StageResult, Verdict, OutputGuardError.

`errors.py` imports nothing from this package (cycle guard, PLAN 2.1).
Validation code must never use `assert` (PLAN §18.15 B9): `python -O` would
silently remove the check and make the gate fail-open.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


class Severity(str, enum.Enum):
    ERROR = "error"
    REVIEW = "review"
    WARN = "warn"
    INFO = "info"


class Stage(str, enum.Enum):
    SCHEMA = "schema"
    VALUES = "values"
    CONTRACT = "contract"


STAGE_ORDER = {Stage.SCHEMA: 0, Stage.VALUES: 1, Stage.CONTRACT: 2}
SEVERITY_ORDER = {Severity.ERROR: 0, Severity.REVIEW: 1, Severity.WARN: 2, Severity.INFO: 3}

#: stage status, worst first
STATUS_ORDER = {"error": 0, "fail": 1, "review": 2, "warn": 3, "pass": 4, "skipped": 5}

DECISIONS = ("PASS", "REVIEW", "BLOCKED", "ERROR")


def jsonable(value: Any) -> Any:
    """Convert Decimals/tuples/Enums into stable JSON-friendly values."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    return value


@dataclass(frozen=True)
class Issue:
    code: str
    stage: Stage
    severity: Severity
    pointer: str = ""
    schema_pointer: str = ""
    message: str = ""
    rule_id: str = ""
    evidence: dict = field(default_factory=dict, compare=False)
    hint: str = ""

    def sort_key(self) -> tuple:
        return (
            STAGE_ORDER[self.stage],
            self.pointer,
            self.code,
            SEVERITY_ORDER[self.severity],
            self.rule_id,
        )

    def to_dict(self) -> dict:
        out = {
            "code": self.code,
            "stage": self.stage.value,
            "severity": self.severity.value,
            "pointer": self.pointer,
            "message": self.message,
            "evidence": jsonable(self.evidence),
            "hint": self.hint,
        }
        if self.schema_pointer:
            out["schema_pointer"] = self.schema_pointer
        if self.rule_id:
            out["rule_id"] = self.rule_id
        return out


def worst_status(issues: list[Issue]) -> str:
    """Derive a stage status from its issues (ERROR -> fail; REVIEW -> review)."""
    status = "pass"
    for issue in issues:
        if issue.severity is Severity.ERROR:
            return "fail"
        if issue.severity is Severity.REVIEW:
            status = "review"
        elif issue.severity is Severity.WARN and status == "pass":
            status = "warn"
    return status


@dataclass
class StageResult:
    stage: Stage
    status: str = "pass"
    issues: list[Issue] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    skipped_reason: str = ""

    @classmethod
    def make(cls, stage: Stage, issues: list[Issue], stats: dict | None = None) -> "StageResult":
        return cls(stage=stage, status=worst_status(issues), issues=list(issues), stats=stats or {})

    @classmethod
    def skipped(cls, stage: Stage, reason: str, stats: dict | None = None) -> "StageResult":
        return cls(stage=stage, status="skipped", issues=[], stats=stats or {}, skipped_reason=reason)

    def add(self, issue: Issue) -> None:
        self.issues.append(issue)

    def by_severity(self, severity: Severity) -> list[Issue]:
        return [i for i in self.issues if i.severity is severity]

    def has_code(self, *codes: str) -> bool:
        wanted = set(codes)
        return any(i.code in wanted for i in self.issues)

    def to_dict(self) -> dict:
        out = {
            "status": self.status,
            "issues": [i.to_dict() for i in sorted(self.issues, key=Issue.sort_key)],
            "stats": jsonable(self.stats),
        }
        if self.skipped_reason:
            out["skipped_reason"] = self.skipped_reason
        return out


@dataclass
class Verdict:
    decision: str = "PASS"
    exit_code: int = 0
    stages: dict = field(default_factory=dict)
    blocked_by: list = field(default_factory=list)
    review: dict = field(default_factory=lambda: {"required": False, "reasons": []})
    stats: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.decision == "PASS"

    @property
    def issues(self) -> list[Issue]:
        out: list[Issue] = []
        for stage in Stage:
            result = self.stages.get(stage)
            if result is not None:
                out.extend(result.issues)
        return sorted(out, key=Issue.sort_key)

    def codes(self) -> list[str]:
        seen: list[str] = []
        for issue in self.issues:
            if issue.code not in seen:
                seen.append(issue.code)
        return seen

    def to_dict(self) -> dict:
        return {
            "decision": self.decision,
            "exit_code": self.exit_code,
            "blocked_by": list(self.blocked_by),
            "review": jsonable(self.review),
            "stages": {stage.value: self.stages[stage].to_dict() for stage in Stage if stage in self.stages},
            "stats": jsonable(self.stats),
        }


class OutputGuardError(Exception):
    """Raised only when a check cannot be performed (usage, IO, broken schema)."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = detail or {}

    @property
    def exit_code(self) -> int:
        if self.code.startswith("OG14"):
            return 30
        if self.code == "OG501":
            return 50
        if self.code.startswith("OG1"):  # OG101..OG126: format-stage rejection
            return 20
        return 40

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": jsonable(self.detail)}
