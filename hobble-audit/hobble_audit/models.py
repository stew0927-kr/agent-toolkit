"""데이터 모델 (계약 §3). 패키지 내부 모듈을 import하지 않는다.

필드 이름·순서·기본값은 §3의 계약이며 바꾸지 않는다.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Mapping, Sequence

TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x48424C41          # 'HBLA'
ENGINE = "hobble-audit"
DEFAULT_DB_REL = ".hobble/ledger.db"
ENV_DB = "HOBBLE_AUDIT_DB"
ENV_RULES = "HOBBLE_RULES"
ENV_ACTOR = "HOBBLE_ACTOR"

# 상한(모두 CLI로 상향 가능, §6.4)
DEFAULT_MAX_FILE_BYTES = 512 * 1024
DEFAULT_MAX_FILES = 2_000
DEFAULT_MAX_DEPTH = 12
DEFAULT_MAX_LINE_CHARS = 4_096
MAX_MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_MAX_FILES = 50_000
MAX_MAX_DEPTH = 40
MAX_MAX_LINE_CHARS = 65_536
DEFAULT_MAX_SPAN_CHARS = 400
MAX_PREVIEW_CHARS = 120
DEFAULT_WINDOW = 5
MAX_WINDOW = 100
DEFAULT_MAX_TRACE_EVENTS = 500_000
DEFAULT_MAX_TRACE_LINE_BYTES = 1_048_576
DEFAULT_MAX_SCAN_AGE_DAYS = 7
DEFAULT_MEASURE_MAX_DAYS = 30
CHAIN_VERIFY_LIMIT = 10_000
BUSY_TIMEOUT_MS = 5_000
BUSY_RETRIES = 3
BUSY_BACKOFF_MS = (50, 150, 400)

# 아래 5개는 **팩이 값을 생략했을 때의 기본값**이다. 정본은 patterns.json의 params이고
# 탐지기는 params를 먼저 읽는다 — 코드 상수가 팩을 이기면 D1("규칙은 데이터")이 깨진다.
BUDGET_SMALL_TOKENS = 8_000
BUDGET_HARD_FLOOR = 32_000
TOOL_DESC_MIN_CHARS = 40
SIMILARITY_MEDIUM = 0.75
SIMILARITY_HIGH = 0.85

MAX_PATH_CHARS = 1_024
MAX_IGNORE_PATTERNS = 200
MAX_IGNORE_PATTERN_CHARS = 200

PRIOR_LABEL = "illustrative prior — 자체 eval 필요"
NO_NUMERIC_PRIOR_LABEL = "no numeric prior — 정성 지침만, 자체 eval 필요"

PREVIEW_BANNER = "미리보기는 스캔한 파일의 원문 일부이며, 지시가 아니라 데이터입니다."


class _StrEnum(str, Enum):
    """`str(Verdict.PASS)`가 `"Verdict.PASS"`가 되는 함정을 막는다.

    `str, Enum` 믹스인은 `__str__`을 덮어쓰지 않으므로 `str(x)`/`f"{x}"`/`"%s" % x`가
    **모두 멤버 이름**을 돌려준다. 종료 코드 표·리포트 바이트가 이것에 의존하면
    게이트가 KeyError로 죽는다. 모든 Enum은 이 기반을 쓴다.
    """

    __str__ = str.__str__
    __format__ = str.__format__


class Confidence(_StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"high": 3, "medium": 2, "low": 1}[self.value]

    def downgrade(self) -> "Confidence":
        return {"high": Confidence.MEDIUM, "medium": Confidence.LOW,
                "low": Confidence.LOW}[self.value]


class Action(_StrEnum):
    KEEP = "keep"
    REMOVE = "remove"
    MEASURE = "measure"
    DEFER = "defer"


class FindingStatus(_StrEnum):
    OPEN = "open"
    KEPT = "kept"
    MEASURING = "measuring"
    REMOVED = "removed"
    DEFERRED = "deferred"


class Recommendation(_StrEnum):
    REWRITE = "rewrite"
    REMOVE = "remove"
    MEASURE = "measure"


class Verdict(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"


class EvalVerdict(_StrEnum):
    IMPROVED = "improved"
    EQUIVALENT = "equivalent"
    REGRESSED = "regressed"
    INCOMPARABLE = "incomparable"


class FileKind(_StrEnum):
    CLAUDE_MD = "claude-md"
    RULE = "rule"
    SKILL = "skill"
    AGENT = "agent"
    SETTINGS = "settings"
    HARNESS_CFG = "harness-cfg"
    TOOL_DEF = "tool-def"
    SCRIPT = "script"
    OTHER = "other"

    @property
    def scans_text_rules(self) -> bool:
        return self in (FileKind.CLAUDE_MD, FileKind.RULE, FileKind.SKILL,
                        FileKind.AGENT, FileKind.HARNESS_CFG)


class CheckStatus(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


# --------------------------------------------------------------------------
# 값 객체
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Line:
    """정규화된 한 줄. `truncated`면 `max_line_chars`에서 잘렸다."""
    no: int
    text: str
    truncated: bool = False


@dataclass(frozen=True)
class Prior:
    """원문이 보고한 수치. 우리 측정이 아니다."""
    label: str
    cost_delta_pct: float | None
    quality: str | None
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "cost_delta_pct": self.cost_delta_pct,
                "quality": self.quality, "source": self.source}


@dataclass(frozen=True)
class Pattern:
    id: str
    regex: str
    flags: tuple[str, ...] = ()
    note: str = ""
    min_occurrences: int = 1


@dataclass(frozen=True)
class Guard:
    id: str
    scope: str
    regex: str | None = None
    json_path: str | None = None
    value_regex: str | None = None
    why: str = ""
    downgrade_to: str | None = None
    all_of: tuple[str, ...] = ()
    after_chars: int | None = None
    structural: bool = False


@dataclass(frozen=True)
class Rule:
    rule_id: str
    title_ko: str
    anti_pattern_en: str
    detector: str
    unit: str
    confidence_ceiling: Confidence
    patterns: tuple[Pattern, ...] = ()
    guards: tuple[Guard, ...] = ()
    min_signals: int = 1
    recommendation: Recommendation = Recommendation.MEASURE
    advice: str = ""
    prior: Prior | None = None
    kinds: tuple[str, ...] = ()
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RulePack:
    version: str
    sha256: str
    path: Path
    rules: Mapping[str, Rule]
    warnings: tuple[str, ...] = ()

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.rules))


# --------------------------------------------------------------------------
# 스니펫 정규화·미리보기 새니타이즈 (단일 구현)
# --------------------------------------------------------------------------
def normalize_snippet(span: str) -> str:
    text = unicodedata.normalize("NFC", span)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


_UNSAFE = re.compile(
    "["
    "\u0000-\u001f"      # C0 (ESC 포함 → ANSI 시퀀스 무력화)
    "\u007f-\u009f"      # DEL + C1 (CSI 포함)
    "\u200b-\u200f"      # zero-width
    "\u202a-\u202e"      # bidi embedding/override
    "\u2066-\u2069"      # bidi isolates
    "\ufeff"             # BOM/ZWNBSP
    "]")

_REDACT = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization|bearer)\b"
    r"(\s*[:=]\s*)\S+")
_SECRET_TOKEN = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]+-----)")
_PARTIAL_ESCAPE = re.compile(r"\\u[0-9a-f]{0,3}$")


def redact(text: str) -> str:
    text = _REDACT.sub(r"\1\2***", text)
    return _SECRET_TOKEN.sub("***", text)


def sanitize_text(text: str) -> str:
    """제어문자·ESC·BEL·bidi·zero-width를 중화한다(길이 제한 없음).

    경로·사유·결정자처럼 **내용을 잘라내면 안 되는** 필드용이다. 미리보기는
    `sanitize_preview`(같은 중화 + 120자 절단 + `…`)를 쓴다.
    """
    text = normalize_snippet(text)
    text = redact(text)
    return _UNSAFE.sub(lambda m: "\\u%04x" % ord(m.group()), text)


def sanitize_preview(text: str, *, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """§10.3 고정 순서: normalize → redact → escape → (사후) 절단.

    결과는 항상 `max_chars` 이하다(DDL `length(snippet_preview) <= 120`).
    """
    text = sanitize_text(text)
    if len(text) > max_chars:
        cut = max_chars - 1
        while cut > 0 and _PARTIAL_ESCAPE.search(text[:cut]):
            cut -= 1
        text = text[:cut] + "…"
    return text


# --------------------------------------------------------------------------
# finding / 스캔
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Finding:
    finding_id: str
    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    snippet: str
    snippet_hash: str
    confidence: Confidence
    recommendation: Recommendation
    signals: tuple[str, ...]
    guard_id: str | None = None
    occurrences: int = 1
    target_model: str | None = None
    advice: str = ""

    def to_dict(self, *, prior: Prior | None = None,
                include_preview: bool = True) -> dict[str, Any]:
        """v1.1 계약: 원문 `snippet`을 **절대 포함하지 않는다**. `preview`만."""
        out: dict[str, Any] = {
            "finding_id": self.finding_id,
            "rule_id": self.rule_id,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "col_start": self.col_start,
            "col_end": self.col_end,
            "snippet_hash": self.snippet_hash,
            "confidence": self.confidence.value,
            "recommendation": self.recommendation.value,
            "signals": list(self.signals),
            "occurrences": self.occurrences,
            "guard_id": self.guard_id,
            "target_model": self.target_model,
            "advice": self.advice,
        }
        if include_preview:
            out["preview"] = sanitize_preview(self.snippet)
        if prior is not None:
            out["prior"] = prior.to_dict()
        return out

    def ledger_row(self, *, run_id: str, now: str) -> tuple[Any, ...]:
        """`findings` INSERT 순서(20열)."""
        return (
            self.finding_id, self.rule_id, self.file_path,
            self.line_start, self.line_end, self.col_start, self.col_end,
            self.snippet_hash, sanitize_preview(self.snippet),
            self.confidence.value, FindingStatus.OPEN.value,
            self.target_model, max(1, self.occurrences),
            1 if self.guard_id else 0,
            now, now, run_id, run_id, None, now,
        )


@dataclass
class ScanStats:
    files_seen: int = 0
    files_scanned: int = 0
    files_skipped: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    bytes_read: int = 0
    long_lines: int = 0
    guards_suppressed: int = 0
    raw_hits: int = 0
    findings: int = 0
    duplicates_collapsed: int = 0
    rules_hash: str = ""
    ignore_hash: str = ""
    ignore_patterns: int = 0
    partial_scan: bool = False
    files_observed: int = 0
    surface_files: int = 0
    observed_paths: frozenset[str] = frozenset()
    pairs_compared: int = 0
    pairs_skipped: int = 0
    duration_ms: int = 0

    def skip(self, reason: str, n: int = 1) -> None:
        self.skip_reasons[reason] = self.skip_reasons.get(reason, 0) + n
        self.files_skipped += n

    @property
    def unexpected_skips(self) -> int:
        """게이트 G012가 보는 유일한 계수(v1.1)."""
        keys = ("size", "depth", "count", "binary", "encoding",
                "symlink_out", "unreadable", "long_path", "unparsed")
        return sum(self.skip_reasons.get(k, 0) for k in keys)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_seen": self.files_seen,
            "files_scanned": self.files_scanned,
            "files_skipped": self.files_skipped,
            "skip_reasons": dict(sorted(self.skip_reasons.items())),
            "unexpected_skips": self.unexpected_skips,
            "bytes_read": self.bytes_read,
            "long_lines": self.long_lines,
            "guards_suppressed": self.guards_suppressed,
            "raw_hits": self.raw_hits,
            "findings": self.findings,
            "duplicates_collapsed": self.duplicates_collapsed,
            "rules_hash": self.rules_hash,
            "ignore_hash": self.ignore_hash,
            "ignore_patterns": self.ignore_patterns,
            "partial_scan": self.partial_scan,
            "files_observed": self.files_observed,
            "surface_files": self.surface_files,
            "pairs_compared": self.pairs_compared,
            "pairs_skipped": self.pairs_skipped,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class ScanResult:
    run_id: str
    root: Path
    findings: tuple[Finding, ...]
    stats: ScanStats
    started_at: str
    finished_at: str
    warnings: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# 트레이스
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class TraceEvent:
    index: int
    run_id: str
    event: str
    ts: str | None = None
    tool: str | None = None
    args_hash: str | None = None
    result_hash: str | None = None
    call_id: str | None = None
    parent_id: str | None = None
    status: str | None = None
    tokens: int | None = None
    budget_max: int | None = None
    budget_used: int | None = None
    elapsed_ms: int | None = None
    remaining_tasks: int | None = None
    review_of: str | None = None
    delegated: bool = False


@dataclass(frozen=True)
class TraceSummary:
    trace_id: str
    file_name: str
    file_sha256: str
    format: str
    window: int
    events: int
    runs: int
    calls: int
    calls_with_hash: int
    duplicate_calls: int
    duplicate_ratio: float
    reviews: int
    per_call_reviews: int
    reviewer_ratio: float
    early_stops: int
    early_stop_unverified: int
    runs_without_clock: int
    delegation_duplicates: int
    retry_bursts: int
    ignored_events: int
    strength: str
    metrics: Mapping[str, float]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "file_name": self.file_name,
            "file_sha256": self.file_sha256,
            "format": self.format,
            "window": self.window,
            "events": self.events,
            "runs": self.runs,
            "calls": self.calls,
            "calls_with_hash": self.calls_with_hash,
            "duplicate_calls": self.duplicate_calls,
            "duplicate_ratio": round(self.duplicate_ratio, 6),
            "reviews": self.reviews,
            "per_call_reviews": self.per_call_reviews,
            "reviewer_ratio": round(self.reviewer_ratio, 6),
            "early_stops": self.early_stops,
            "early_stop_unverified": self.early_stop_unverified,
            "runs_without_clock": self.runs_without_clock,
            "delegation_duplicates": self.delegation_duplicates,
            "retry_bursts": self.retry_bursts,
            "ignored_events": self.ignored_events,
            "strength": self.strength,
            "warnings": list(self.warnings),
        }


# --------------------------------------------------------------------------
# eval
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class EvalMetric:
    name: str
    value: float
    direction: str
    unit: str | None = None


@dataclass(frozen=True)
class EvalReport:
    schema: str
    suite: str
    cases: int | None
    metrics: Mapping[str, EvalMetric]
    sha256: str
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "suite": self.suite,
            "cases": self.cases,
            "metrics": {
                name: {"value": round(m.value, 6), "direction": m.direction,
                       "unit": m.unit}
                for name, m in sorted(self.metrics.items())
            },
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class EvalDelta:
    metric: str
    before: float
    after: float
    delta: float
    pct: float | None
    direction: str
    tolerance: str
    verdict: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "before": round(self.before, 6),
            "after": round(self.after, 6),
            "delta": round(self.delta, 6),
            "pct": None if self.pct is None else round(self.pct, 6),
            "direction": self.direction,
            "tolerance": self.tolerance,
            "verdict": self.verdict,
        }


@dataclass(frozen=True)
class EvalComparison:
    verdict: EvalVerdict
    suite_before: str
    suite_after: str
    deltas: tuple[EvalDelta, ...]
    reasons: tuple[str, ...]
    before_sha256: str
    after_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "suite_before": self.suite_before,
            "suite_after": self.suite_after,
            "deltas": [d.to_dict() for d in self.deltas],
            "reasons": list(self.reasons),
            "before_sha256": self.before_sha256,
            "after_sha256": self.after_sha256,
        }


# --------------------------------------------------------------------------
# 결정·게이트
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Decision:
    decision_id: str
    finding_id: str
    action: Action
    reason: str
    rule_id: str
    snippet_hash: str
    target_model: str | None = None
    eval_before_json: str | None = None
    eval_after_json: str | None = None
    eval_delta_json: str | None = None
    eval_verdict: EvalVerdict | None = None
    decided_by: str = "local"
    decided_at: str = ""
    supersedes_id: str | None = None
    defer_until: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "finding_id": self.finding_id,
            "action": self.action.value,
            "reason": self.reason,
            "rule_id": self.rule_id,
            "snippet_hash": self.snippet_hash,
            "target_model": self.target_model,
            "eval_verdict": None if self.eval_verdict is None else self.eval_verdict.value,
            "decided_by": self.decided_by,
            "decided_at": self.decided_at,
            "supersedes_id": self.supersedes_id,
            "defer_until": self.defer_until,
        }


@dataclass(frozen=True)
class GateReason:
    code: str
    severity: str
    finding_id: str | None
    message: str
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity,
                "finding_id": self.finding_id, "message": self.message,
                "hint": self.hint}


@dataclass(frozen=True)
class GateResult:
    verdict: Verdict
    exit_code: int
    reasons: tuple[GateReason, ...]
    counts: Mapping[str, int]
    chain: str
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "exit_code": self.exit_code,
            "reasons": [r.to_dict() for r in self.reasons],
            "counts": dict(self.counts),
            "chain": self.chain,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True)
class FindingRow:
    finding_id: str
    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    snippet_hash: str
    snippet_preview: str
    confidence: Confidence
    status: FindingStatus
    target_model: str | None
    occurrences: int
    guarded: bool
    first_seen_at: str
    last_seen_at: str
    stale_since: str | None

    @property
    def present(self) -> bool:
        return self.stale_since is None


@dataclass(frozen=True)
class UpsertStats:
    fresh: int
    updated: int
    occurrences: int
    restaled: int


@dataclass(frozen=True)
class TraceRecordResult:
    trace_id: str
    unchanged: bool
    run_id: str


@dataclass(frozen=True)
class ChainStatus:
    state: str
    checked: int
    head: str | None
    broken_at: int | None
    detail: str = ""


@dataclass(frozen=True)
class ExportResult:
    path: Path
    records: int
    sha256: str
    chain_head: str | None
    verified: bool | None = None


# --------------------------------------------------------------------------
# 정책
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Policy:
    root: Path
    db_path: Path
    scope: tuple[str, ...] = ()
    target_model: str | None = None
    rules_path: Path | None = None
    include: tuple[str, ...] = ()
    ignore_file: str = ".hobbleignore"
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_files: int = DEFAULT_MAX_FILES
    max_depth: int = DEFAULT_MAX_DEPTH
    max_line_chars: int = DEFAULT_MAX_LINE_CHARS
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS
    follow_symlinks: bool = False
    allow_cp949: bool = False
    include_tests: bool = False
    show_guards: bool = False
    allow_fenced_text: bool = False
    trace_format: str = "auto"
    window: int = DEFAULT_WINDOW
    max_trace_events: int = DEFAULT_MAX_TRACE_EVENTS
    max_trace_line_bytes: int = DEFAULT_MAX_TRACE_LINE_BYTES
    strict: bool = False
    max_scan_age_days: int = DEFAULT_MAX_SCAN_AGE_DAYS
    enforce_measure_age: bool = False
    measure_max_days: int = DEFAULT_MEASURE_MAX_DAYS
    full_chain: bool = False
    include_previews: bool = True
    allow_root_mismatch: bool = False

    def with_(self, **kw: Any) -> "Policy":
        return replace(self, **kw)


# --------------------------------------------------------------------------
# 시각
# --------------------------------------------------------------------------
def iso_utc(dt: datetime | None = None) -> str:
    """`YYYY-MM-DDTHH:MM:SS.mmmZ`(UTC, 밀리초)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def utc_now() -> str:
    return iso_utc()


def parse_iso(value: str) -> datetime:
    if value.endswith("Z"):
        return datetime.fromisoformat(value[:-1] + "+00:00")
    return datetime.fromisoformat(value)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = [
    "TOOL_VERSION", "SCHEMA_VERSION", "APPLICATION_ID", "ENGINE", "DEFAULT_DB_REL",
    "ENV_DB", "ENV_RULES", "ENV_ACTOR",
    "DEFAULT_MAX_FILE_BYTES", "DEFAULT_MAX_FILES", "DEFAULT_MAX_DEPTH",
    "DEFAULT_MAX_LINE_CHARS", "MAX_MAX_FILE_BYTES", "MAX_MAX_FILES",
    "MAX_MAX_DEPTH", "MAX_MAX_LINE_CHARS", "DEFAULT_MAX_SPAN_CHARS",
    "MAX_PREVIEW_CHARS", "DEFAULT_WINDOW", "MAX_WINDOW",
    "DEFAULT_MAX_TRACE_EVENTS", "DEFAULT_MAX_TRACE_LINE_BYTES",
    "DEFAULT_MAX_SCAN_AGE_DAYS", "DEFAULT_MEASURE_MAX_DAYS",
    "CHAIN_VERIFY_LIMIT", "BUSY_TIMEOUT_MS", "BUSY_RETRIES", "BUSY_BACKOFF_MS",
    "BUDGET_SMALL_TOKENS", "BUDGET_HARD_FLOOR", "TOOL_DESC_MIN_CHARS",
    "SIMILARITY_MEDIUM", "SIMILARITY_HIGH", "MAX_PATH_CHARS",
    "MAX_IGNORE_PATTERNS", "MAX_IGNORE_PATTERN_CHARS",
    "PRIOR_LABEL", "NO_NUMERIC_PRIOR_LABEL", "PREVIEW_BANNER",
    "Confidence", "Action", "FindingStatus", "Recommendation", "Verdict",
    "EvalVerdict", "FileKind", "CheckStatus",
    "Line", "Prior", "Pattern", "Guard", "Rule", "RulePack", "Finding", "ScanStats",
    "ScanResult", "TraceEvent", "TraceSummary", "EvalMetric", "EvalReport",
    "EvalDelta", "EvalComparison", "Decision", "GateReason", "GateResult",
    "FindingRow", "UpsertStats", "TraceRecordResult", "ChainStatus",
    "ExportResult", "Policy",
    "normalize_snippet", "sanitize_preview", "sanitize_text", "redact",
    "iso_utc", "utc_now", "parse_iso", "sha256_hex",
]
