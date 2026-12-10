"""상수·Enum·dataclass·예외·종료 코드 표. **패키지 내부 import 0**(D16).

이 모듈이 실패하면 아무것도 동작하지 않으므로, 여기에는 로직을 최소한만 둔다:
정규화 상수, 값 객체, 직렬화 헬퍼, 예외 계층.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x434F4D47          # 'COMG' = 1129270599
ENGINE = "compaction-gate"
DEFAULT_DB_REL = ".compaction-gate/ledger.db"
DEFAULT_POLICY_REL = "compaction-gate.policy.json"
ENV_DB = "COMPACTION_GATE_DB"
ENV_POLICY = "COMPACTION_GATE_POLICY"
ENV_ACTOR = "COMPACTION_GATE_ACTOR"

# --- 종료 코드 (정본) ---
EXIT_PASS = 0
EXIT_ENV = 1
EXIT_USAGE = 2
EXIT_WARN = 10
EXIT_BLOCKED = 20
EXIT_SIGINT = 130

# --- 절대 상한(정책으로 낮출 수만 있다) ---
ABSOLUTE_MAX_SOURCE_BYTES = 64 * 1024 * 1024
ABSOLUTE_MAX_SUMMARY_BYTES = 8 * 1024 * 1024
ABSOLUTE_MAX_TERMS_PER_KIND = 50_000
ABSOLUTE_MAX_LINE_CHARS = 65_536
ABSOLUTE_MAX_LINES = 20_000
MAX_SESSION_DEPTH = 16
BUSY_TIMEOUT_MS = 5_000
BUSY_RETRIES = 3
BUSY_BACKOFF_MS = (50, 150, 400)
CHAIN_VERSION = "cg-chain/1"
GENESIS_HASH = "0" * 64
CHAIN_VERIFY_LIMIT = 50_000
SLOT_ORDER = ("GOAL", "CONSTRAINTS", "PROGRESS", "DECISIONS", "OPEN", "NEXT")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """로컬 오프셋을 붙인 ISO8601(초 단위). 예: 2026-12-11T14:02:11+09:00"""
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def canonical_json(data: Any) -> str:
    """정본 직렬화(해시·비교의 유일한 기준)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _StrEnum(str, Enum):
    """`str(x)`/f-string/`%s`가 멤버 이름이 아니라 값을 돌려주게 한다."""

    __str__ = str.__str__
    __format__ = str.__format__


class Verdict(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCKED = "BLOCKED"

    @property
    def exit_code(self) -> int:
        return {"PASS": EXIT_PASS, "WARN": EXIT_WARN, "BLOCKED": EXIT_BLOCKED}[self.value]

    @property
    def rank(self) -> int:
        return {"PASS": 0, "WARN": 1, "BLOCKED": 2}[self.value]


class Severity(_StrEnum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"

    @property
    def verdict(self) -> Verdict:
        return {"INFO": Verdict.PASS, "WARN": Verdict.WARN,
                "BLOCK": Verdict.BLOCKED}[self.value]

    @property
    def rank(self) -> int:
        return {"INFO": 0, "WARN": 1, "BLOCK": 2}[self.value]


class Slot(_StrEnum):
    GOAL = "GOAL"
    CONSTRAINTS = "CONSTRAINTS"
    PROGRESS = "PROGRESS"
    DECISIONS = "DECISIONS"
    OPEN = "OPEN"
    NEXT = "NEXT"

    @property
    def index(self) -> int:
        return SLOT_ORDER.index(self.value)


class TermKind(_StrEnum):
    MONEY = "money"
    NUMBER = "number"
    DATE = "date"
    PATH = "path"
    URL = "url"
    COMMAND = "command"
    ID = "id"

    @property
    def is_value(self) -> bool:
        """값 종류(환각이면 BLOCK): 금액·숫자·날짜·경로."""
        return self in (TermKind.MONEY, TermKind.NUMBER, TermKind.DATE, TermKind.PATH)


class Evidence(_StrEnum):
    QUOTED = "QUOTED"
    TERM = "TERM"
    NGRAM = "NGRAM"
    NONE = "NONE"
    EXEMPT = "EXEMPT"

    @property
    def rank(self) -> int:
        return {"QUOTED": 4, "TERM": 3, "NGRAM": 2, "EXEMPT": 1, "NONE": 0}[self.value]


class Polarity(_StrEnum):
    NEG = "NEG"
    POS = "POS"
    UNKNOWN = "UNKNOWN"


class CheckStatus(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


# --------------------------------------------------------------------------
# 값 객체 — 입력
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Term:
    """토큰 1개. `value`는 정규화 키, `raw`는 사람이 읽을 원 표기."""
    kind: TermKind
    value: str
    raw: str
    first_offset: int
    occurrences: int = 1
    protected: bool = False
    approximate: bool = False

    def key(self) -> tuple[str, str]:
        return (self.kind.value, self.value)


@dataclass(frozen=True, slots=True)
class SummaryLine:
    slot: Slot
    line_no: int
    text: str
    normalized: str
    text_sha256: str
    terms: tuple[Term, ...] = ()
    quotes: tuple[str, ...] = ()
    polarity: Polarity = Polarity.UNKNOWN


@dataclass(frozen=True, slots=True)
class SlotBlock:
    slot: Slot
    header_line: int | None
    header_text: str | None
    lines: tuple[SummaryLine, ...]

    @property
    def is_empty(self) -> bool:
        return len(self.lines) == 0


@dataclass(frozen=True, slots=True)
class Prohibition:
    """원문의 금지 규칙 1건."""
    raw: str
    line_no: int
    polarity: Polarity
    marker: str
    core: tuple[str, ...]
    terms: tuple[Term, ...] = ()
    protected: bool = True
    start: int = 0
    end: int = 0

    def is_same_rule(self, other: "Prohibition", threshold: float = 0.5) -> bool:
        a, b = set(self.core), set(other.core)
        if not a or not b:
            return False
        return len(a & b) / len(a | b) >= threshold


@dataclass(frozen=True, slots=True)
class TermIndex:
    by_kind: Mapping[TermKind, Mapping[str, Term]]
    all_terms: tuple[Term, ...]
    truncated: tuple[str, ...] = ()

    def has(self, kind: TermKind, value: str) -> bool:
        return value in self.by_kind.get(kind, {})

    def count(self, kind: TermKind) -> int:
        return len(self.by_kind.get(kind, {}))

    def values(self, kind: TermKind) -> frozenset[str]:
        return frozenset(self.by_kind.get(kind, {}))

    def get(self, kind: TermKind, value: str) -> Term | None:
        return self.by_kind.get(kind, {}).get(value)

    def counts(self) -> dict[str, int]:
        return {k.value: self.count(k) for k in TermKind}


@dataclass(frozen=True, slots=True)
class NgramIndex:
    """원문의 근거 지문 3종. 어느 하나가 겹치면 근거가 있다(OR, max)."""
    n: int = 5
    grams: frozenset[int] = frozenset()
    kgrams: frozenset[int] = frozenset()
    words: frozenset[str] = frozenset()
    identifiers: frozenset[str] = frozenset()
    truncated: bool = False

    def coverage(self, text: str) -> float:
        grams = char_grams(text, self.n)
        if not grams:
            return -1.0
        return len(grams & self.grams) / len(grams)

    def korean_coverage(self, text: str) -> float:
        grams = syllable_grams(text)
        if grams is None:
            return -1.0
        if not grams:
            return -1.0
        return len(grams & self.kgrams) / len(grams)

    def word_coverage(self, text: str, stopwords: frozenset[str]) -> float:
        words = word_set(text, stopwords)
        if len(words) < 2:
            return -1.0
        return len(words & self.words) / len(words)

    def matched_identifiers(self, text: str) -> int:
        return len(identifiers_of(text) & self.identifiers)


@dataclass(frozen=True, slots=True)
class ProtectSpec:
    terms: frozenset[str] = frozenset()
    regexes: tuple[Any, ...] = ()
    tail_chars: int | None = None


@dataclass(frozen=True, slots=True)
class SourceMeta:
    path: str
    abs_path: Path
    sha256: str
    chars: int
    bytes_read: int
    truncated: bool
    encoding: str
    warnings: tuple[str, ...] = ()
    text: str = field(default="", repr=False, compare=False)
    raw_text: str = field(default="", repr=False, compare=False)


SummaryMeta = SourceMeta


@dataclass(frozen=True, slots=True)
class ReadResult:
    text: str
    meta: SourceMeta


# --------------------------------------------------------------------------
# 값 객체 — 판정
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Finding:
    finding_id: str
    code: str
    severity: Severity
    sub_code: str = ""
    slot: Slot | None = None
    line_no: int | None = None
    term_kind: TermKind | None = None
    term_value: str | None = None
    detail: str = ""
    evidence_ref: str = ""
    policy_key: str = ""
    waived: bool = False
    effective_severity: Severity | None = None

    @property
    def effective(self) -> Severity:
        return self.effective_severity or self.severity

    def with_effective(self, sev: Severity, *, waived: bool) -> "Finding":
        return Finding(finding_id=self.finding_id, code=self.code,
                       severity=self.severity, sub_code=self.sub_code,
                       slot=self.slot, line_no=self.line_no,
                       term_kind=self.term_kind, term_value=self.term_value,
                       detail=self.detail, evidence_ref=self.evidence_ref,
                       policy_key=self.policy_key, waived=waived,
                       effective_severity=sev)

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "code": self.code,
            "severity": str(self.severity),
            "effective_severity": str(self.effective),
            "sub_code": self.sub_code,
            "slot": str(self.slot) if self.slot else None,
            "line_no": self.line_no,
            "term_kind": str(self.term_kind) if self.term_kind else None,
            "term_value": self.term_value,
            "detail": self.detail,
            "evidence_ref": self.evidence_ref,
            "policy_key": self.policy_key,
            "waived": self.waived,
        }


@dataclass(frozen=True, slots=True)
class TermRef:
    kind: TermKind
    value: str
    raw: str
    occurrences: int = 1
    protected: bool = False
    source_line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": str(self.kind), "value": self.value, "raw": self.raw,
                "occurrences": self.occurrences, "protected": self.protected,
                "source_line": self.source_line}


@dataclass(frozen=True, slots=True)
class Flip:
    prohibition: Prohibition
    summary_slot: Slot
    summary_line: int
    summary_text: str
    matched_core: tuple[str, ...]
    marker_found: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"rule_line": self.prohibition.line_no,
                "core": list(self.prohibition.core),
                "slot": str(self.summary_slot),
                "line_no": self.summary_line,
                "matched_core": list(self.matched_core),
                "marker_found": self.marker_found}


@dataclass(frozen=True, slots=True)
class LoopContext:
    session_id: str
    seq: int
    consecutive: int = 1
    lineage_depth: int = 1
    prev_summary_sha256: str | None = None
    prev_decisions: int = 0
    recorded_summary_sha256: str | None = None
    recorded_source_sha256: str | None = None
    recorded_prev_sha256: str | None = None
    recorded_run_id: int | None = None
    recorded_verdict: str | None = None
    parent_known: bool = True
    seq_contiguous: bool = True
    chain_ok: bool = True
    ledger_missing: bool = False
    effective_window: int | None = None
    recorded: bool = False
    prev_text: str | None = None
    prev_slots_present: bool = False
    session_implicit: bool = False

    @classmethod
    def empty(cls, session_id: str, seq: int) -> "LoopContext":
        return cls(session_id=session_id, seq=seq, consecutive=1, lineage_depth=0,
                   chain_ok=True, recorded=False)


@dataclass(frozen=True, slots=True)
class Report:
    verdict: Verdict
    exit_code: int
    findings: tuple[Finding, ...]
    codes: tuple[str, ...]
    counts: Mapping[str, int]
    slots_found: tuple[Slot, ...]
    slots_missing: tuple[Slot, ...]
    slots_empty: tuple[Slot, ...]
    slot_order_ok: bool
    lines_total: int
    lines_unevidenced: int
    unevidenced_ratio: float
    evidence_mix: Mapping[str, int]
    evidence_kinds: Mapping[str, int]
    terms_source: Mapping[str, int]
    terms_summary: Mapping[str, int]
    lost: tuple[TermRef, ...]
    lost_unprotected: Mapping[str, int]
    unsupported: tuple[TermRef, ...]
    flips: tuple[Flip, ...]
    conflicts: int
    prohibition_suspected: int
    carry_ratio: float | None
    consecutive: int
    seq: int
    session_id: str
    ratio: float | None
    tokens_before: int | None
    tokens_after: int | None
    is_estimate: bool
    policy_name: str
    policy_sha256: str
    source_sha256: str
    summary_sha256: str
    prev_summary_sha256: str | None
    created_at: str
    recorded: bool
    run_id: int | None
    chain_head: str | None
    warnings: tuple[str, ...]
    integrity_blocked: bool = False
    truncated_blocks: bool = False
    # 원장 기록용 부가 데이터(직렬화하지 않는다): (slot, line_no, kind, text, sha, evidence, ref)
    slots_data: tuple[tuple[Any, ...], ...] = ()
    # (origin, kind, value, raw, occurrences, protected)
    terms_data: tuple[tuple[Any, ...], ...] = ()

    @property
    def has_block(self) -> bool:
        return any(f.effective is Severity.BLOCK for f in self.findings)

    def to_json(self) -> dict[str, Any]:
        """`cg-check/1`. 키 순서 고정(§3.3)."""
        return {
            "schema": "cg-check/1",
            "verdict": str(self.verdict),
            "exit_code": self.exit_code,
            "counts": {k: int(self.counts.get(k, 0))
                       for k in ("block", "warn", "info", "waived")},
            "truncated_blocks": self.truncated_blocks,
            "session_id": self.session_id,
            "seq": self.seq,
            "consecutive": self.consecutive,
            "ratio": _round(self.ratio),
            "tokens": {"before": self.tokens_before, "after": self.tokens_after,
                       "is_estimate": self.is_estimate},
            "slots": {"found": [str(s) for s in self.slots_found],
                      "missing": [str(s) for s in self.slots_missing],
                      "empty": [str(s) for s in self.slots_empty],
                      "order_ok": self.slot_order_ok,
                      "lines_total": self.lines_total},
            "evidence": {"total": self.lines_total,
                         "unevidenced": self.lines_unevidenced,
                         "ratio": _round(self.unevidenced_ratio),
                         "mix": {k: int(v) for k, v in self.evidence_mix.items()},
                         "kinds": {k: int(v) for k, v in self.evidence_kinds.items()}},
            "terms": {"source": {k: int(v) for k, v in self.terms_source.items()},
                      "summary": {k: int(v) for k, v in self.terms_summary.items()},
                      "lost": [t.to_dict() for t in self.lost],
                      "lost_unprotected": {k: int(v)
                                           for k, v in self.lost_unprotected.items()},
                      "unsupported": [t.to_dict() for t in self.unsupported]},
            "findings": [f.to_dict() for f in self.findings],
            "flips": [f.to_dict() for f in self.flips],
            "conflicts": self.conflicts,
            "prohibition_suspected": self.prohibition_suspected,
            "carry_ratio": _round(self.carry_ratio),
            "policy": {"name": self.policy_name, "sha256": self.policy_sha256},
            "inputs": {"source_sha256": self.source_sha256,
                       "summary_sha256": self.summary_sha256,
                       "prev_summary_sha256": self.prev_summary_sha256},
            "created_at": self.created_at,
            "recorded": self.recorded,
            "run_id": self.run_id,
            "chain_head": self.chain_head,
            "warnings": list(self.warnings),
            "integrity_blocked": self.integrity_blocked,
        }

    def replace(self, **kw: Any) -> "Report":
        data = {f: getattr(self, f) for f in self.__slots__}
        data.update(kw)
        return Report(**data)


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return round(float(value), 6)


# --------------------------------------------------------------------------
# 정책 데이터클래스 (내부 import 0을 위해 models에 둔다: rules가 여기로 import)
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SlotsPolicy:
    required: tuple[Slot, ...]
    required_non_empty: tuple[Slot, ...]
    strict_order: bool
    allow_alias_headings: bool
    max_lines_per_slot: int


@dataclass(frozen=True, slots=True)
class LimitsPolicy:
    max_source_bytes: int
    max_summary_bytes: int
    max_line_chars: int
    max_summary_lines: int
    max_terms_per_kind: int
    max_findings: int
    max_quote_chars: int
    max_pairs: int
    max_protect_regex_chars: int
    regex_budget_ms: int
    max_preview_chars: int
    max_prohibitions: int
    max_prohibition_sentence_chars: int
    max_core_tokens: int
    max_similarity_chars: int
    max_ngram_chars: int
    chain_verify_tail: int
    max_history_last: int


@dataclass(frozen=True, slots=True)
class TermsPolicy:
    kinds: tuple[TermKind, ...]
    reference_year: int | None
    include_bare_numbers: bool
    min_number_digits: int
    path_extensions: tuple[str, ...]
    commands: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EvidencePolicy:
    min_quote_chars: int
    ngram_n: int
    min_ngram_coverage: float
    min_word_coverage: float
    min_syllable_coverage: float
    ngram_kinds: tuple[str, ...]
    term_min_coverage: float
    min_identifiers: int
    unevidenced_warn_ratio: float
    unevidenced_block_ratio: float
    slots_exempt_ngram: tuple[Slot, ...]
    goal_scan_chars: int
    goal_min_overlap: float
    goal_min_tokens: int
    min_content_tokens: int
    conflict_min_shared: int
    next_goal_similarity: float


@dataclass(frozen=True, slots=True)
class LossPolicy:
    protect_tail_chars: int
    protect_tail_ratio: float
    protect_head_chars: int
    protect_prohibition: bool
    critical_patterns: tuple[str, ...]
    critical_window_chars: int
    protect_kinds: tuple[TermKind, ...]
    warn_lost_ratio: Mapping[str, float]
    block_when_protected: bool
    max_block_terms: int
    approx_downgrade: bool


@dataclass(frozen=True, slots=True)
class ProhibitionPolicy:
    ko_markers: tuple[str, ...]
    en_markers: tuple[str, ...]
    require_constraint_slot: bool
    polarity_window_chars: int
    same_rule_jaccard: float
    min_core_tokens: int
    strict: bool
    hedge_suspicion: bool
    double_negation: tuple[str, ...]
    hedge_markers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MergePolicy:
    min_carry_ratio: float
    block_carry_ratio: float
    min_prev_items: int
    same_item_jaccard: float
    similarity_ngram: int
    similarity_threshold: float
    short_summary_chars: int


@dataclass(frozen=True, slots=True)
class ShapePolicy:
    max_ratio: float
    min_ratio: float
    min_source_tokens: int


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    window_tokens: int
    buffer_tokens: int
    max_consecutive: int
    warn_consecutive: int
    max_window_fill: float
    enforce_premature: bool


@dataclass(frozen=True, slots=True)
class TokensPolicy:
    ascii_chars_per_token: float
    nonascii_chars_per_token: float


@dataclass(frozen=True, slots=True)
class PrivacyPolicy:
    store_text: bool
    store_text_slots: tuple[Slot, ...]
    store_source_text: bool
    mask_preview: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Policy:
    policy_version: int
    name: str
    slots: SlotsPolicy
    limits: LimitsPolicy
    terms: TermsPolicy
    evidence: EvidencePolicy
    loss: LossPolicy
    prohibition: ProhibitionPolicy
    merge: MergePolicy
    shape: ShapePolicy
    budget: BudgetPolicy
    tokens: TokensPolicy
    severity_overrides: Mapping[str, Severity]
    strict_escalate: tuple[str, ...]
    privacy: PrivacyPolicy
    sha256: str
    source: str
    default_severities: Mapping[str, Severity] = field(default_factory=dict, repr=False)
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def severity(self, code: str) -> Severity:
        if code in self.severity_overrides:
            return self.severity_overrides[code]
        sev = self.default_severities.get(code)
        if sev is None:
            raise InternalError(f"알 수 없는 규칙 코드: {code}", code="CG-X001")
        return sev

    def to_json(self) -> dict[str, Any]:
        return json.loads(canonical_json(self.raw))


# --------------------------------------------------------------------------
# check() 입력 묶음
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CheckOptions:
    """검사 **범위**를 넓히는 옵션만 있다. 규칙을 끄는 옵션은 없다(V09)."""
    strict: bool = False
    allow_new_terms: bool = False
    goal_ref: str | None = None
    max_findings: int | None = None
    prev_scope: str = "full"          # "full" | "stored_slots"
    protect: ProtectSpec | None = None
    tokens_before: int | None = None
    tokens_after: int | None = None
    expect_source_sha: str | None = None
    reference_year: int | None = None
    reference_date: str | None = None
    store_text_all: bool = False
    no_store_text: bool = False
    input_format: str = "text"
    overrides: tuple["OverrideRequest", ...] = ()


@dataclass(frozen=True, slots=True)
class CheckInput:
    source: SourceMeta
    summary: SummaryMeta
    prev: SummaryMeta | None
    policy: Policy
    loop: LoopContext
    options: CheckOptions = field(default_factory=CheckOptions)
    now: str = ""


@dataclass(frozen=True, slots=True)
class Metas:
    source: SourceMeta
    summary: SummaryMeta
    prev: SummaryMeta | None = None


@dataclass(frozen=True, slots=True)
class OverrideRequest:
    code: str
    slot: Slot | None = None
    line_no: int | None = None
    term_kind: TermKind | None = None
    term_value: str | None = None
    reason: str = ""
    by: str = "local"


# --------------------------------------------------------------------------
# 예외 계층 + 종료 코드
# --------------------------------------------------------------------------
class CGError(Exception):
    code: str = "CG-X001"
    exit_code: int = EXIT_ENV

    def __init__(self, message: str, *, hint: str = "", code: str | None = None,
                 exit_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        if code is not None:
            self.code = code
        if exit_code is not None:
            self.exit_code = exit_code

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class UsageError(CGError):
    code = "CG-U001"
    exit_code = EXIT_USAGE


class InputError(CGError):
    code = "CG-V001"
    exit_code = EXIT_USAGE


class PolicyError(InputError):
    code = "CG-P001"


class StoreError(CGError):
    """파일·경로 오류. 입력 경로 문제는 2, 쓰기 실패는 1로 코드별 지정한다."""
    code = "CG-S001"
    exit_code = EXIT_USAGE


class LedgerError(CGError):
    code = "CG-L001"
    exit_code = EXIT_ENV


class ChainBroken(LedgerError):
    code = "CG-L010"
    exit_code = EXIT_BLOCKED


class InternalError(CGError):
    code = "CG-X001"
    exit_code = EXIT_ENV


def exit_for(verdict: Verdict) -> int:
    return verdict.exit_code


# --------------------------------------------------------------------------
# n-gram · 어절 · 식별자 (models에 두는 순수 텍스트 유틸 — extractor가 재사용)
# --------------------------------------------------------------------------
import hashlib as _hashlib  # noqa: E402  (stdlib 재노출 방지용 별칭)
import re as _re  # noqa: E402

_CONTENT_CHARS = _re.compile(r"[0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ._\-]")
_HANGUL = _re.compile(r"[가-힣]")
_WORD_SPLIT = _re.compile(r"[^0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ_]+")
_PARTICLES = ("에서", "으로", "에게", "부터", "까지", "처럼", "보다",
              "은", "는", "이", "가", "을", "를", "에", "로", "와", "과", "도", "만", "의")


def _gram_hash(gram: str) -> int:
    return int.from_bytes(_hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest(),
                          "big")


def content_chars(text: str) -> str:
    return "".join(_CONTENT_CHARS.findall(text))


def char_grams(text: str, n: int = 5) -> frozenset[int]:
    s = content_chars(text.lower())
    if len(s) < n:
        return frozenset()
    return frozenset(_gram_hash(s[i:i + n]) for i in range(len(s) - n + 1))


def _strip_particles(word: str) -> str:
    for p in _PARTICLES:
        if len(word) > len(p) and word.endswith(p):
            return word[: -len(p)]
    return word


def word_set(text: str, stopwords: frozenset[str]) -> frozenset[str]:
    out: set[str] = set()
    for raw in _WORD_SPLIT.split(text.lower()):
        if not raw:
            continue
        w = _strip_particles(raw)
        if not w or w in stopwords or raw in stopwords:
            continue
        if _HANGUL.search(w):
            if len(w) >= 2:
                out.add(w)
        elif len(w) >= 3:
            out.add(w)
    return frozenset(out)


def syllable_grams(text: str):
    """한글 음절 2-gram. 한글 음절이 2개 미만이면 None(검사 제외)."""
    syllables: list[str] = []
    prev_hangul = False
    for ch in text:
        if _HANGUL.match(ch):
            syllables.append(ch)
            prev_hangul = True
        else:
            if prev_hangul:
                syllables.append("\u0000")      # 경계
            prev_hangul = False
    if not syllables:
        return None
    seq = "".join(syllables)
    grams = [seq[i:i + 2] for i in range(len(seq) - 1)]
    grams = [g for g in grams if "\u0000" not in g]
    if not grams:
        return None
    return frozenset(_gram_hash(g) for g in grams)


_ID_PATTERNS = (
    _re.compile(r"(?<![\w/])[\w.\-가-힣]{1,256}\.[A-Za-z][A-Za-z0-9]{0,4}\b"),
    _re.compile(r"(?<![\w-])--[A-Za-z][\w\-]*"),
    _re.compile(r"\bv\d{1,3}(?:\.\d{1,3}){1,3}\b"),
    _re.compile(r"\b[A-Z]{2,10}-\d{1,6}\b"),
    _re.compile(r"\b[A-Z]{2,10}\b"),
)


def identifiers_of(text: str) -> frozenset[str]:
    out: set[str] = set()
    for pat in _ID_PATTERNS:
        for m in pat.finditer(text):
            token = m.group(0).lower()
            if token.startswith(".", ) or token in ("the", "and"):
                continue
            out.add(token)
            if "." in token:
                out.add(token.rsplit(".", 1)[0])
    return frozenset(out)
