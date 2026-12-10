"""상수·Enum·dataclass·예외·종료 코드 표·URL redact·직렬화·시각.

이 모듈은 **패키지 내부 모듈을 import하지 않는다**(§1.2). 그래서 `errors.py` 대신
예외 계층과 종료 코드 표가 여기 있고(D16), `policy`·`extractor`·`ledger`·`cli`가
여기로 모인다.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum, IntEnum
from typing import Any, Literal, Mapping, Sequence

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
SCHEMA_VERSION = 1
TOOL_VERSION = "0.1.0"
CHAIN_VERSION = "fs-chain/1"
APPLICATION_ID = 0x46534E54          # 'FSNT' = 1179864660
DEFAULT_DB_REL = ".fetch-sentry/ledger.db"
DEFAULT_UA = "fetch-sentry/0.1 (+contract-check; contact: unset)"
KST = timezone(timedelta(hours=9))
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
GENESIS_HASH = "0" * 64

#: 정책으로 **낮출 수만** 있는 상한(올리려면 `--allow-high-limits` + 사유).
HARD: dict[str, int] = {
    "max_bytes": 32 * 1024 * 1024,
    "max_wire_bytes": 64 * 1024 * 1024,
    "max_tags": 400_000,
    "max_depth": 400,
    "max_text_node": 1_000_000,
    "max_items": 2_000,
    "max_fields": 64,
    "max_field_bytes": 4_096,
    "max_contract_bytes": 256 * 1024,
    "max_snapshot_mb": 2_048,
    "max_redirects": 10,
    "max_regex_count": 64,
    "max_regex_len": 400,
    "max_html_scan_bytes": 32 * 1024 * 1024,
}

#: URL 쿼리에서 값을 항상 가리는 이름(§12.8).
REDACT_PARAMS: tuple[str, ...] = (
    "token", "key", "sig", "signature", "session", "password", "auth", "code",
    "access_token",
)

Status = Literal["PASS", "WARN", "FAIL", "SKIP"]


# ---------------------------------------------------------------------------
# Enum
# ---------------------------------------------------------------------------
class _IntEnum(IntEnum):
    """int()·비교·JSON이 모두 정수로 동작하도록 __str__·__format__을 고정한다(A07)."""

    def __str__(self) -> str:            # f"{Exit.EMPTY}" == "11"
        return str(int(self))

    def __format__(self, spec: str) -> str:
        return format(int(self), spec)


class Exit(_IntEnum):
    """종료 코드 정본(정본 8개 + INTEGRITY 1개, D21)."""

    OK = 0
    INTERNAL = 1        # 환경·내부 오류(원장 손상·미지원 스키마·출력 실패)
    USAGE = 2           # 인자·계약·설정 오류
    EMPTY = 11          # min_items 미달
    PARTIAL = 12        # 필수 필드 결측
    BLOCKED = 13        # 도달 실패(HTTP·로그인·캡차·봇차단)
    DRIFT = 14          # 기준선 대비 구조·건수·앵커 변동
    SUSPECT = 15        # 값 이상
    POLICY = 16         # robots·호스트·요율 정책으로 요청하지 않음
    INTEGRITY = 20      # 입력·원장 무결성


class Verdict(str, Enum):
    """exit에서 1:1 파생. `verdict_for()`가 유일한 변환기다."""

    OK = "OK"
    EMPTY = "EMPTY"
    PARTIAL = "PARTIAL"
    BLOCKED_PAGE = "BLOCKED_PAGE"
    DRIFT = "DRIFT"
    SUSPECT = "SUSPECT"
    POLICY = "POLICY"
    INTEGRITY = "INTEGRITY"

    def __str__(self) -> str:
        return self.value


class Method(str, Enum):
    """값이 나온 단계(우선순위 낮을수록 강하다)."""

    JSONLD = "jsonld"
    META = "meta"
    SELECTOR = "selector"
    REGEX = "regex"
    NONE = "none"

    def __str__(self) -> str:
        return self.value


METHOD_RANK = {
    Method.JSONLD: 0, Method.META: 1, Method.SELECTOR: 2,
    Method.REGEX: 3, Method.NONE: 9,
}


class Kind(str, Enum):
    HTML_LIST = "html-list"
    HTML_SINGLE = "html-single"
    TABLE = "table"
    JSON = "json"
    CSV = "csv"

    def __str__(self) -> str:
        return self.value


class Severity(str, Enum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"

    def __str__(self) -> str:
        return self.value


class Scope(str, Enum):
    TARGET = "target"
    FIELD = "field"

    def __str__(self) -> str:
        return self.value


class RobotsPolicy(str, Enum):
    STRICT = "strict"
    WARN = "warn"
    OFF = "off"

    def __str__(self) -> str:
        return self.value


#: 코드 → exit 고정 표(정본). finding은 이 표 밖의 exit을 가질 수 없다.
CODE_EXIT: dict[str, Exit] = {
    "F001": Exit.EMPTY, "F002": Exit.PARTIAL,
    "F003": Exit.BLOCKED, "F004": Exit.BLOCKED, "F005": Exit.BLOCKED,
    "F006": Exit.BLOCKED, "F007": Exit.BLOCKED,
    "F008": Exit.DRIFT, "F009": Exit.DRIFT, "F010": Exit.DRIFT,
    "F011": Exit.SUSPECT, "F012": Exit.SUSPECT, "F013": Exit.SUSPECT,
    "F014": Exit.SUSPECT, "F015": Exit.SUSPECT, "F016": Exit.SUSPECT,
    "F017": Exit.SUSPECT,
    "F018": Exit.POLICY, "F019": Exit.POLICY, "F020": Exit.POLICY,
    "F021": Exit.INTEGRITY,
}
ALL_CODES: tuple[str, ...] = tuple(sorted(CODE_EXIT))

EXIT_PRIORITY: tuple[int, ...] = (20, 16, 13, 11, 12, 14, 15)
EXIT_TO_VERDICT: dict[int, Verdict] = {
    0: Verdict.OK, 11: Verdict.EMPTY, 12: Verdict.PARTIAL,
    13: Verdict.BLOCKED_PAGE, 14: Verdict.DRIFT, 15: Verdict.SUSPECT,
    16: Verdict.POLICY, 20: Verdict.INTEGRITY,
}
ACCEPTABLE = frozenset({"F002", "F008", "F009", "F010",
                        "F011", "F012", "F013", "F014", "F015", "F016", "F017"})
NEVER_ACCEPT = frozenset({"F001", "F003", "F004", "F005", "F006", "F007",
                          "F018", "F019", "F020", "F021"})

SEVERITY_OF: dict[str, Severity] = {
    "F001": Severity.BLOCK, "F002": Severity.BLOCK,
    "F003": Severity.BLOCK, "F004": Severity.BLOCK, "F005": Severity.BLOCK,
    "F006": Severity.BLOCK, "F007": Severity.BLOCK,
    "F008": Severity.WARN, "F009": Severity.WARN, "F010": Severity.WARN,
    "F011": Severity.WARN, "F012": Severity.WARN, "F013": Severity.WARN,
    "F014": Severity.WARN, "F015": Severity.WARN, "F016": Severity.WARN,
    "F017": Severity.INFO,
    "F018": Severity.BLOCK, "F019": Severity.BLOCK, "F020": Severity.BLOCK,
    "F021": Severity.BLOCK,
}


# ---------------------------------------------------------------------------
# 시각 (D12: 저장은 UTC ...Z, 표시만 +09:00)
# ---------------------------------------------------------------------------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def format_ts(value: datetime) -> str:
    """`2026-12-11T05:12:00Z` (초 단위, 소수점 없음)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def display_ts(text: str | None) -> str:
    """UTC 문자열 → `2026-12-11T14:12:00+09:00`(text 렌더 전용)."""
    if not text:
        return "-"
    try:
        return parse_ts(text).astimezone(KST).strftime("%Y-%m-%dT%H:%M:%S+09:00")
    except ValueError:
        return text


def age_hours(text: str | None, now: datetime) -> float | None:
    if not text:
        return None
    try:
        delta = now - parse_ts(text)
    except ValueError:
        return None
    return round(delta.total_seconds() / 3600.0, 1)


# ---------------------------------------------------------------------------
# 해시·직렬화
# ---------------------------------------------------------------------------
def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> str:
    """해시용 canonical JSON(§3.6-2)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def round6(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


# ---------------------------------------------------------------------------
# URL redact (G22·§12.8)
# ---------------------------------------------------------------------------
RE_SECRET = re.compile(
    r"\b(sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}|[A-Fa-f0-9]{32,})\b"
)


def redact_url(url: str, params: Sequence[str] = REDACT_PARAMS) -> str:
    """userinfo 제거 + 비밀 쿼리 값 마스킹 + 프래그먼트 제거(§12.8)."""
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "<unparsable>"
    netloc = parts.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
    names = {p.lower() for p in params}
    pairs: list[tuple[str, str]] = []
    try:
        raw = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raw = []
    for name, value in raw:
        mask = name.lower() in names or bool(RE_SECRET.search(value)) or len(value) > 128
        pairs.append((name, "***" if mask else value))
    query = urllib.parse.urlencode(pairs, doseq=True)
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, ""))


# ---------------------------------------------------------------------------
# 예외 계층 (D16 — errors.py를 만들지 않는다)
# ---------------------------------------------------------------------------
class FSError(Exception):
    code: str = "FS-X001"
    exit_code: Exit = Exit.INTERNAL

    def __init__(self, message: str, *, code: str | None = None,
                 hint: str | None = None, where: str | None = None,
                 detail: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.hint = hint
        self.where = where
        self.detail = detail

    @property
    def kind(self) -> str:
        return _KIND_OF.get(type(self).__name__, "internal")


class UsageError(FSError):
    code = "FS-U001"
    exit_code = Exit.USAGE


class TargetError(FSError):
    code = "FS-T001"
    exit_code = Exit.USAGE


class ContractError(FSError):
    code = "FS-C004"
    exit_code = Exit.USAGE


class PolicyError(FSError):
    code = "FS-P001"
    exit_code = Exit.USAGE


class NetworkError(FSError):
    code = "FS-N001"
    exit_code = Exit.USAGE


class InputError(FSError):
    code = "FS-S001"
    exit_code = Exit.USAGE


class StoreError(FSError):
    code = "FS-S008"
    exit_code = Exit.INTERNAL


class LedgerError(FSError):
    code = "FS-L001"
    exit_code = Exit.INTERNAL


class IntegrityError_(LedgerError):
    code = "FS-L010"
    exit_code = Exit.INTEGRITY


class InternalError(FSError):
    code = "FS-X001"
    exit_code = Exit.INTERNAL


class RateLimited(Exception):
    """`ledger.touch_host`가 던진다 → F020(cross-process). exit 16."""

    def __init__(self, wait_s: float):
        super().__init__(f"rate limited: {wait_s:.1f}s")
        self.wait_s = wait_s


_KIND_OF: dict[str, str] = {
    "UsageError": "usage",
    "TargetError": "target",
    "ContractError": "contract",
    "PolicyError": "policy",
    "NetworkError": "network",
    "InputError": "input",
    "StoreError": "store",
    "LedgerError": "ledger",
    "IntegrityError_": "integrity",
    "InternalError": "internal",
}


def exit_for(code: str) -> Exit:
    """코드 → exit. 모르는 코드는 내부 오류(계약 버그를 조용히 넘기지 않는다)."""
    try:
        return CODE_EXIT[code]
    except KeyError as exc:                                   # pragma: no cover
        raise InternalError(f"unknown finding code: {code}", code="FS-X002") from exc


def verdict_for(exit_code: int) -> Verdict:
    try:
        return EXIT_TO_VERDICT[int(exit_code)]
    except KeyError as exc:                                   # pragma: no cover
        raise InternalError(f"not a verdict exit: {exit_code}",
                            code="FS-X003") from exc


# ---------------------------------------------------------------------------
# 입력 값 객체 (§3.2)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class FieldSpec:
    """계약의 `fields.<name>`. 기본은 '필수 아님·문자열'."""

    name: str
    type: str = "text"
    required: bool = False
    currency: str | None = None
    decimal_style: str = "auto"
    min: float | None = None
    max: float | None = None
    reject_zero: bool = False
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    enum_values: tuple[str, ...] | None = None
    jsonld_path: str | None = None
    meta_key: str | None = None
    selector: str | None = None
    attr: str | None = None
    regex: str | None = None
    regex_group: str = "v"
    regex_flags: str = ""
    default: str | None = None
    expect_change: bool = False
    allow_missing_ratio: float = 0.0
    unique: bool = False


@dataclass(frozen=True, slots=True)
class Contract:
    name: str
    kind: Kind
    sha256: str
    min_items: int = 1
    max_items: int = 50
    item_anchor: str | None = None
    fields: Mapping[str, FieldSpec] = field(default_factory=dict)
    blocked_markers: tuple[str, ...] = ()
    robots: RobotsPolicy = RobotsPolicy.STRICT
    max_age_hours: int = 36
    extraction_order: tuple[Method, ...] = (
        Method.JSONLD, Method.META, Method.SELECTOR, Method.REGEX)
    allow_empty: bool = False
    empty_ok_max_streak: int = 2
    allow_cross_host: bool = False
    allowed_status: tuple[int, ...] = (200,)
    record_key: str | None = None
    item_path: str | None = None
    empty_reason: str | None = None
    table: Mapping[str, Any] = field(default_factory=dict)
    snapshot: str = "never"
    source_path: str = ""
    warnings: tuple[str, ...] = ()
    canonical: str = ""

    def field(self, name: str) -> FieldSpec | None:
        return self.fields.get(name)

    @property
    def required_fields(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields.values() if f.required)

    @property
    def label(self) -> str:
        return f"{self.name}@{self.sha256[:8]}"


@dataclass(frozen=True, slots=True)
class RawDoc:
    """이번 실행의 원문. `body`가 None이면 획득 실패(§2.1 ②)."""

    body: bytes | None
    sha256: str
    mode: str
    source: str
    status: int | None = None
    final_url: str | None = None
    redirects: int = 0
    content_type: str | None = None
    encoding: str | None = None
    bytes_raw: int = 0
    bytes_body: int = 0
    truncated: bool = False
    error: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# 추출 값 객체 (§3.3)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class FieldValue:
    field: str
    raw: str | None
    norm: str | None
    unit: str | None = None
    method: Method = Method.NONE
    absent: bool = False
    invalid: str | None = None

    @property
    def filled(self) -> bool:
        return not self.absent

    @property
    def missing(self) -> bool:
        return self.absent or self.invalid is not None


@dataclass(frozen=True, slots=True)
class Item:
    index: int
    key: str
    values: Mapping[str, FieldValue]
    anchor: str | None = None
    method: Method = Method.SELECTOR

    def get(self, name: str) -> FieldValue | None:
        return self.values.get(name)


@dataclass(frozen=True, slots=True)
class Anchors:
    selector: str
    matched: int
    filled: int
    item_keys: tuple[str, ...]
    tags: tuple[str, ...]
    classes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExtractResult:
    items: tuple[Item, ...]
    anchors: Anchors
    methods: Mapping[str, int]
    structure_sha256: str
    anchor_hash: str
    truncated_items: bool = False
    truncated_fields: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Node:
    tag: str
    attrs: Mapping[str, str]
    text: str
    children: tuple[int, ...]
    parent: int | None
    depth: int
    start: int = 0


@dataclass(frozen=True, slots=True)
class Dom:
    nodes: tuple[Node, ...]
    text_nodes: tuple[tuple[int, str], ...]
    title: str | None
    meta: Mapping[str, str]
    jsonld: tuple[Mapping[str, Any], ...]
    tag_count: int
    max_depth: int
    truncated: bool = False
    warnings: tuple[str, ...] = ()

    def children_of(self, index: int) -> tuple[int, ...]:
        return self.nodes[index].children

    def element_tags(self) -> tuple[str, ...]:
        return tuple(n.tag for n in self.nodes if n.tag != "#text")


# ---------------------------------------------------------------------------
# 판정 값 객체 (§3.4)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    exit: Exit
    severity: Severity
    sub_code: str
    detail: str
    field: str | None = None
    item_index: int | None = None
    evidence_ref: str | None = None
    policy_key: str = ""
    accepted: bool = False
    accept_reason: str | None = None
    finding_id: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.finding_id,
            "code": self.code,
            "exit": int(self.exit),
            "severity": str(self.severity),
            "sub_code": self.sub_code,
            "field": self.field,
            "item_index": self.item_index,
            "detail": self.detail,
            "evidence_ref": self.evidence_ref,
            "policy_key": self.policy_key,
            "accepted": self.accepted,
        }


@dataclass(frozen=True, slots=True)
class DriftMetrics:
    count_ratio: float | None = None
    anchor_jaccard: float | None = None
    structure_changed: bool | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "count_ratio": round6(self.count_ratio),
            "anchor_jaccard": round6(self.anchor_jaccard),
            "structure_changed": self.structure_changed,
        }


@dataclass(frozen=True, slots=True)
class Metrics:
    item_count: int = 0
    anchor_count: int = 0
    expected_min: int = 1
    fields_required: int = 0
    fields_present: int = 0
    fields_missing: int = 0
    missing_by_field: Mapping[str, int] = field(default_factory=dict)
    truncated: bool = False
    truncated_items: bool = False
    truncated_fields: bool = False
    truncated_findings: bool = False
    methods: Mapping[str, int] = field(default_factory=dict)
    count_delta_ratio: float | None = None
    anchor_jaccard: float | None = None
    structure_changed: bool | None = None
    consecutive_fail: int = 0
    consecutive_suspect: int = 0
    last_ok_at: str | None = None
    baseline_age_hours: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "item_count": self.item_count,
            "anchor_count": self.anchor_count,
            "expected_min": self.expected_min,
            "fields_required": self.fields_required,
            "fields_present": self.fields_present,
            "fields_missing": self.fields_missing,
            "missing_by_field": dict(self.missing_by_field),
            "methods": dict(self.methods),
            "truncated": self.truncated,
            "truncated_items": self.truncated_items,
            "truncated_fields": self.truncated_fields,
            "truncated_findings": self.truncated_findings,
            "count_delta_ratio": round6(self.count_delta_ratio),
            "anchor_jaccard": round6(self.anchor_jaccard),
            "structure_changed": self.structure_changed,
            "consecutive_fail": self.consecutive_fail,
            "consecutive_suspect": self.consecutive_suspect,
            "last_ok_at": self.last_ok_at,
            "baseline_age_hours": round6(self.baseline_age_hours),
        }


@dataclass(frozen=True, slots=True)
class Report:
    schema: str = "fs-report/1"
    generated_at: str | None = None
    target: str = ""
    contract: str = ""
    exit: Exit = Exit.OK
    verdict: Verdict = Verdict.OK
    primary_code: str | None = None
    codes: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    metrics: Metrics | None = None
    run_id: int | None = None
    recorded: bool = False
    replayed: bool = False
    chain_head: str | None = None
    snapshot_path: str | None = None
    warnings: tuple[str, ...] = ()
    needs_attention: bool = False
    strict_failed: bool = False
    dry_run: bool = False
    seq: int | None = None
    source: Mapping[str, Any] = field(default_factory=dict)
    drift: DriftMetrics | None = None
    empty_allowed: bool = False
    integrity_blocked: bool = False
    snapshot_planned: bool = False
    error_code: str | None = None

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": self.target,
            "contract": self.contract,
            "verdict": str(self.verdict),
            "primary_code": self.primary_code,
            "codes": list(self.codes),
            "generated_at": self.generated_at,
            "run_id": self.run_id,
            "seq": self.seq,
            "recorded": self.recorded,
            "replayed": self.replayed,
            "dry_run": self.dry_run,
            "chain_head": self.chain_head,
            "needs_attention": self.needs_attention,
            "strict_failed": self.strict_failed,
            "integrity_blocked": self.integrity_blocked,
            "empty_allowed": self.empty_allowed,
            "source": dict(self.source),
            "metrics": self.metrics.to_json() if self.metrics is not None else None,
            "findings": [f.to_json() for f in self.findings],
            "warnings": list(self.warnings),
            "snapshot_path": self.snapshot_path,
        }
        return data


@dataclass(frozen=True, slots=True)
class BaselineState:
    present: bool
    set_at: str | None = None
    set_by_run_id: int | None = None
    item_count: int = 0
    anchor_hash: str = ""
    structure_sha256: str = ""
    item_keys: tuple[str, ...] = ()
    value_stats: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    last_ok_at: str | None = None
    last_ok_run_id: int | None = None
    consecutive_fail: int = 0
    consecutive_suspect: int = 0
    consecutive_empty: int = 0
    total_runs: int = 0
    reset_at: str | None = None
    reset_count: int = 0
    field_presence: Mapping[str, float] = field(default_factory=dict)

    @classmethod
    def empty(cls) -> "BaselineState":
        return cls(present=False)


@dataclass(frozen=True, slots=True)
class SummaryRun:
    run_id: int
    at: str
    exit: Exit
    item_count: int
    body_sha256: str
    values: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    same_content: bool = False


@dataclass(frozen=True, slots=True)
class RunContext:
    """detector가 원장을 모르게 하기 위한 입력 묶음(§1.2의 import 금지)."""

    baseline: BaselineState
    previous_runs: tuple[SummaryRun, ...] = ()
    chain_ok: bool = True
    ledger_missing: bool = False
    now: datetime | None = None
    robots_decision: Any = None


# ---------------------------------------------------------------------------
# 보조 입출력 타입 (§3.3.1 — R42)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Signals:
    """`policy.load_signals()`의 결과. **전부 소문자·NFC·공백 접기** 상태."""

    blocked: tuple[str, ...] = ()
    login: tuple[str, ...] = ()
    captcha: tuple[str, ...] = ()
    challenge: tuple[str, ...] = ()
    placeholder: tuple[str, ...] = ()
    min_text_for_marker: int = 20
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AcceptSpec:
    code: str
    reason: str


@dataclass(frozen=True, slots=True)
class CheckResult:
    id: str
    status: Status
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "status": str(self.status), "detail": self.detail}
