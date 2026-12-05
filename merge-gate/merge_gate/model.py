"""Shared data model for merge-gate findings and check results."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Iterable

__version__ = "1.0.0"

SEVERITY_ORDER = {"info": 0, "minor": 1, "major": 2, "critical": 3}
SEVERITY_WEIGHT = {"info": 0, "minor": 5, "major": 15, "critical": 40}
GATE_ORDER = ("scope", "secrets", "encoding", "anomaly", "tests", "isolation", "done")


@dataclass
class Finding:
    """One concrete problem found by a gate."""

    code: str
    message: str
    severity: str = "major"
    gate: str = ""
    path: str | None = None
    line: int | None = None
    evidence: str | None = None

    def __post_init__(self) -> None:
        if self.severity not in SEVERITY_ORDER:
            raise ValueError(f"unknown severity: {self.severity!r}")

    @property
    def rank(self) -> int:
        return SEVERITY_ORDER[self.severity]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return {k: v for k, v in data.items() if v is not None or k in ("code", "message", "severity")}


@dataclass
class GateResult:
    """Aggregated status of one gate."""

    name: str
    status: str = "pass"  # pass | warn | block | skipped
    findings: list[Finding] = field(default_factory=list)
    note: str | None = None

    def add(self, finding: Finding) -> None:
        if not finding.gate:
            finding.gate = self.name
        self.findings.append(finding)

    def finalize(self) -> "GateResult":
        rank = max((f.rank for f in self.findings), default=-1)
        if rank >= SEVERITY_ORDER["critical"]:
            self.status = "block"
        elif rank >= SEVERITY_ORDER["minor"]:
            self.status = "warn"
        elif rank >= 0:
            self.status = "pass"
        return self

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"status": self.status, "findings": len(self.findings)}
        if self.note:
            data["note"] = self.note
        return data


def sort_findings(findings: Iterable[Finding]) -> list[Finding]:
    return sorted(
        findings,
        key=lambda f: (
            GATE_ORDER.index(f.gate) if f.gate in GATE_ORDER else len(GATE_ORDER),
            f.path or "",
            f.line if f.line is not None else 0,
            f.code,
        ),
    )


def worst_status(statuses: Iterable[str]) -> str:
    rank = {"skipped": -1, "pass": 0, "warn": 1, "block": 2}
    best = "pass"
    for status in statuses:
        if rank.get(status, 0) > rank.get(best, 0):
            best = status
    return best
