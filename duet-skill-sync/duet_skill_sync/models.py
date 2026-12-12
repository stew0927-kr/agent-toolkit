"""값 객체·Enum·정책 (§3.1·§3.2). 패키지 내부 모듈을 import하지 않는다."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

# ── 식별 ──────────────────────────────────────────────────────────────
TOOL_NAME = "duet-skill-sync"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x44535359          # 'DSSY' = 1146311513
CHAIN_VERSION = "dss-chain/1"
GENESIS = "0" * 64

SCHEMA_CLI = "dss-cli/1"
SCHEMA_LINT = "dss-lint/1"
SCHEMA_EXPORT = "dss-export/1"
SCHEMA_BUNDLE = "dss-bundle/1"
SCHEMA_STATUS = "dss-status/1"
SCHEMA_RULEPACK = "dss-rulepack/1"
SCHEMA_POLICY = "dss-policy/1"
SCHEMA_DUET_YAML = "dss-duet/1"
SCHEMA_DRIFT = "dss-drift/1"
SCHEMA_INIT = "dss-init/1"
SCHEMA_DOCTOR = "dss-doctor/1"
SCHEMA_SELFTEST = "dss-selftest/1"

TOOL_VERSION = "0.1.0"

DB_DIRNAME = ".duet-skill-sync"
DB_FILENAME = "ledger.db"
BUNDLE_DIRNAME = "duet-bundle"
BUNDLE_MARKER = "bundle.json"


class _StrEnum(str, Enum):
    __str__ = str.__str__


class Severity(_StrEnum):
    ERROR = "error"
    WARN = "warn"
    INFO = "info"


class Target(_StrEnum):
    CLAUDE_AI = "claude-ai"
    DUET_CHANNEL = "duet-channel"
    PICKLE = "pickle"
    MUSE = "muse"


class SourceKind(_StrEnum):
    CLAUDE_MD = "claude_md"
    AGENTS_MD = "agents_md"
    SKILL = "skill"
    RULE = "rule"
    DUET_YAML = "duet_yaml"


class UnitKind(_StrEnum):
    SKILL = "skill"
    MEMORY = "memory"
    CHANNEL = "channel"
    RULEBLOCK = "ruleblock"
    SURFACE = "surface"


class GateMode(_StrEnum):
    OFF = "off"
    ERROR = "error"
    WARN = "warn"


class DriftState(_StrEnum):
    TRACKED = "tracked"
    CHANGED = "changed"
    STALE = "stale"
    ORPHANED = "orphaned"
    UNTRACKED = "untracked"


class ExportFormat(_StrEnum):
    TEXT = "text"
    MD = "md"
    JSON = "json"


class SkipReason(_StrEnum):
    SIZE = "size"
    COUNT = "count"
    DEPTH = "depth"
    LINE_TOO_LONG = "line_too_long"
    BINARY = "binary"
    ENCODING = "encoding"
    SYMLINK_OUT = "symlink_out"
    REPARSE = "reparse"
    UNREADABLE = "unreadable"
    LONG_PATH = "long_path"
    DUPLICATE_NAME = "duplicate_name"


UNIT_RANK = {UnitKind.SKILL: 0, UnitKind.MEMORY: 1, UnitKind.CHANNEL: 2,
             UnitKind.RULEBLOCK: 3, UnitKind.SURFACE: 4}
SEVERITY_RANK = {Severity.INFO: 1, Severity.WARN: 2, Severity.ERROR: 3}
GATE_RANK = {GateMode.OFF: 0, GateMode.ERROR: 3, GateMode.WARN: 2}


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int = 512 * 1024
    max_files: int = 2000
    max_depth: int = 12
    max_line_chars: int = 4096
    max_total_bytes: int = 8 * 1024 * 1024
    max_skills: int = 200
    max_rule_files: int = 100
    max_sections: int = 2000
    allow_cp949: bool = False
    include_tests: bool = False


@dataclass(frozen=True)
class Skip:
    rel_path: str
    reason: SkipReason
    detail: str = ""


@dataclass(frozen=True)
class TextDoc:
    rel_path: str
    data: bytes
    text: str
    sha256: str
    norm_sha256: str
    encoding: str
    had_bom: bool
    eol: str
    bytes_len: int
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Fence:
    start_line: int
    end_line: int


@dataclass(frozen=True)
class Section:
    level: int
    title: str
    line: int
    end_line: int
    parent: str | None


@dataclass(frozen=True)
class Sentence:
    line: int
    col_start: int
    col_end: int
    text: str


@dataclass(frozen=True)
class ParsedDoc:
    doc: TextDoc
    sections: tuple[Section, ...]
    fences: tuple[Fence, ...]
    inline_spans: tuple[tuple[int, int, int], ...]
    sentences: tuple[Sentence, ...]


@dataclass(frozen=True)
class SkillDoc:
    name: str
    description: str
    frontmatter: Mapping[str, Any]
    doc: TextDoc
    parsed: ParsedDoc
    body_start_line: int
    dir_name: str


@dataclass(frozen=True)
class RuleDoc:
    rel_path: str
    title: str
    kind: str
    parsed: ParsedDoc


@dataclass(frozen=True)
class Channel:
    name: str
    purpose: str
    sources: tuple[str, ...]
    cadence: str | None
    output: str | None
    skills: tuple[str, ...]
    refusal: tuple[str, ...]
    approvals: tuple[str, ...]
    overrides: tuple[str, ...]
    raw_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemoryConfig:
    max_lines: int = 12
    max_chars: int = 1200
    sections: tuple[str, ...] = ("refusals", "reporting", "evidence")


@dataclass(frozen=True)
class Waiver:
    rule_id: str
    file_path: str
    reason: str
    expires_at: int | None
    waiver_id: str
    source: str = "duet_yaml"
    decided_by: str = "local-user"


@dataclass(frozen=True)
class DuetConfig:
    version: int
    memory: MemoryConfig
    channels: tuple[Channel, ...]
    waivers: tuple[Waiver, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Policy:
    raw: Mapping[str, Any]
    sha256: str

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return default
            node = node[part]
        return node

    def fail_on(self) -> Severity:
        raw = self.get("lint.fail_on", "warn")
        try:
            return Severity(str(raw))
        except ValueError:
            return Severity.WARN

    def limits(self) -> Limits:
        return Limits(
            max_file_bytes=int(self.get("lint.max_file_bytes", 512 * 1024)),
            max_files=int(self.get("lint.max_files", 2000)),
            max_depth=int(self.get("lint.max_depth", 12)),
            max_line_chars=int(self.get("lint.max_line_chars", 4096)),
            max_total_bytes=int(self.get("lint.max_total_bytes", 8 * 1024 * 1024)),
            max_skills=int(self.get("lint.max_skills", 200)),
            max_rule_files=int(self.get("lint.max_rule_files", 100)),
            max_sections=int(self.get("lint.max_sections", 2000)),
            allow_cp949=bool(self.get("lint.allow_cp949", False)),
            include_tests=bool(self.get("lint.include_tests", False)),
        )

    def with_overrides(self, pairs: Sequence[tuple[str, Any]]) -> "Policy":
        node = json.loads(json.dumps(dict(self.raw)))
        for dotted, value in pairs:
            parts = dotted.split(".")
            cur = node
            for part in parts[:-1]:
                nxt = cur.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    cur[part] = nxt
                cur = nxt
            cur[parts[-1]] = value
        return policy_from_raw(node)


def policy_from_raw(raw: Mapping[str, Any]) -> Policy:
    payload = json.dumps(dict(raw), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return Policy(raw=dict(raw), sha256=hashlib.sha256(payload).hexdigest())


@dataclass(frozen=True)
class Surface:
    root: Path
    root_id: str
    sources: tuple[TextDoc, ...]
    skills: tuple[SkillDoc, ...]
    rules: tuple[RuleDoc, ...]
    channels: tuple[Channel, ...]
    memory_config: MemoryConfig
    main_files: tuple[TextDoc, ...]
    tree_hash: str
    skipped: tuple[Skip, ...]
    partial: bool
    duet: DuetConfig | None
    policy: Policy

    def skill(self, name: str) -> SkillDoc:
        for s in self.skills:
            if s.name == name:
                return s
        from .errors import InputError
        raise InputError("DSS-E015", detail=f"skill {name}")

    def channel(self, name: str) -> Channel:
        for c in self.channels:
            if c.name == name:
                return c
        from .errors import InputError
        raise InputError("DSS-E013", detail=f"channel {name}")

    def doc(self, rel_path: str) -> TextDoc:
        for d in self.sources:
            if d.rel_path == rel_path:
                return d
        from .errors import InputError
        raise InputError("DSS-E009", detail=f"source {rel_path}")

    @property
    def memory_docs(self) -> tuple[TextDoc, ...]:
        return self.main_files + tuple(r.parsed.doc for r in self.rules)

    @property
    def ruleblock_docs(self) -> tuple[TextDoc, ...]:
        return self.main_files + tuple(r.parsed.doc for r in self.rules)

    @property
    def duet_doc(self) -> TextDoc | None:
        for d in self.sources:
            if d.rel_path == "duet.yaml":
                return d
        return None

    @property
    def parsed_docs(self) -> tuple[ParsedDoc, ...]:
        out = [parse_doc_cache(d) for d in self.main_files]
        out.extend(s.parsed for s in self.skills)
        out.extend(r.parsed for r in self.rules)
        return tuple(out)


def parse_doc_cache(doc: TextDoc) -> ParsedDoc:
    # 표면 생성 시 이미 파싱된 문서는 Surface.main_files 로만 오고, 필요하면 다시 만든다.
    from .parser import parse_doc
    return parse_doc(doc)


@dataclass(frozen=True)
class Signal:
    rule_id: str
    signal_id: str
    severity: Severity
    unit_kind: UnitKind
    unit_key: str
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    matched: str
    explicit_severity: bool = False


@dataclass(frozen=True)
class GuardHit:
    signal_id: str
    guard_id: str
    effect: str
    file_path: str
    line: int


@dataclass(frozen=True)
class Finding:
    finding_id: str
    rule_id: str
    severity: Severity
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    unit_kind: UnitKind
    unit_key: str
    signal_ids: tuple[str, ...]
    snippet_hash: str
    preview: str
    occurrences: int
    fix: str
    waived: bool = False
    waiver_id: str | None = None


@dataclass(frozen=True)
class LintSummary:
    errors: int
    warnings: int
    infos: int
    waived: int
    guards_suppressed: int
    files: int
    bytes: int
    units: int
    partial: bool
    skipped: tuple[Skip, ...]
    pairs_skipped: int = 0


@dataclass(frozen=True)
class LintResult:
    snapshot_id: str
    root_id: str
    findings: tuple[Finding, ...]
    summary: LintSummary
    rulepack_hash: str
    policy_hash: str
    guards: tuple[GuardHit, ...]
    partial: bool
    exit_code: int


@dataclass(frozen=True)
class ExportUnit:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None
    sources_hash: str
    text: str
    chars: int
    lines: int
    sha256: str


@dataclass(frozen=True)
class ExportOptions:
    target: Target
    fmt: ExportFormat = ExportFormat.TEXT
    channel: str | None = None
    skills: tuple[str, ...] | None = None
    lint_gate: GateMode = GateMode.ERROR
    max_chars: int | None = None
    strip_controls: bool = False
    allow_local_only: bool = False
    redact_secrets: bool = True
    include_text_in_json: bool = False
    no_timestamp: bool = False


@dataclass(frozen=True)
class ExportResult:
    target: Target
    units: tuple[ExportUnit, ...]
    text: str
    text_sha256: str
    chars: int
    lines: int
    redactions: int
    controls_removed: int
    blocked: bool
    block_reason: str | None
    lint: LintResult
    export_id: str


@dataclass(frozen=True)
class BundleEntry:
    name: str
    rel_path: str
    kind: str
    source_rel_path: str | None
    sha256: str
    bytes: int
    lines: int


@dataclass(frozen=True)
class BundlePlan:
    keep: tuple[tuple[str, str], ...]
    merge: tuple[tuple[str, str, str], ...]
    drop: tuple[tuple[str, str], ...]
    units: tuple[ExportUnit, ...]


@dataclass(frozen=True)
class BundleResult:
    bundle_id: str
    out_dir: Path
    manifest_path: Path
    manifest_sha256: str
    files: tuple[BundleEntry, ...]
    skills: int
    dropped: int
    total_bytes: int
    blocked: bool
    block_reason: str | None


@dataclass(frozen=True)
class UnitHash:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None
    sources_hash: str
    export_sha256: str
    chars: int
    lines: int


@dataclass(frozen=True)
class TrackedUnit:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None
    sources_hash: str
    export_sha256: str
    last_export_at: int
    export_id: str


@dataclass(frozen=True)
class DriftEntry:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    state: DriftState
    source_rel_path: str | None
    tracked_sha256: str | None
    current_sha256: str | None
    tracked_export_sha256: str | None
    last_export_at: int | None
    age_days: int | None
    export_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DriftResult:
    entries: tuple[DriftEntry, ...]
    counts: Mapping[str, int]
    exit_code: int
    checked_at: int
