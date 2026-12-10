"""models.py — 상수·Enum·값 객체·예외·종료 코드. 패키지 내부 import 0."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, IntEnum
from typing import Any, Mapping

TOOL_NAME = "mem-intake"
SCHEMA_VERSION = 1
CHAIN_VERSION = "mi-chain/1"
APPLICATION_ID = 0x4D494E54          # 'MINT' = 1296649812
BUSY_TIMEOUT_MS = 5000
BUSY_RETRIES = (0.05, 0.15, 0.40)
MAX_SESSION_DEPTH = 8                # (예약: 계보용, v1 미사용)
UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"

DEFAULT_LOCAL_OFFSET_MINUTES = 540   # Asia/Seoul. 정책 time.local_offset_minutes가 정본.


class _StrEnum(str, Enum):
    """3.10 호환 StrEnum. `str(x)`가 값이 되고 `x == "..."`가 성립한다."""

    def __str__(self) -> str:
        return str(self.value)

    def __format__(self, spec: str) -> str:
        return format(str(self.value), spec)


class Kind(_StrEnum):
    RULE = "rule"
    PLAN = "plan"
    TRAP = "trap"
    PREFERENCE = "preference"
    FACT = "fact"
    STATE = "state"


class Layer(_StrEnum):
    L0 = "L0"      # 원문·관찰
    L1 = "L1"      # 원자 사실
    L2 = "L2"      # 시나리오·구성 지식
    L3 = "L3"      # 코어·페르소나


class Confidence(_StrEnum):
    VERIFIED = "verified"
    INFERRED = "inferred"
    UNVERIFIED = "unverified"


class Decision(_StrEnum):
    ACCEPT = "ACCEPT"
    SUPERSEDE = "SUPERSEDE"
    DUPLICATE = "DUPLICATE"
    REJECT = "REJECT"


class Severity(_StrEnum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"


class Family(_StrEnum):
    Q1 = "Q1"
    Q2 = "Q2"
    Q3 = "Q3"
    X = "X"
    C = "C"
    T = "T"
    DR = "DR"
    I = "I"


class RejectCode(_StrEnum):
    """brief가 고정한 3문 거부 코드. 이 셋의 문자열을 바꾸지 않는다."""

    RE_READABLE = "RE_READABLE"
    NOT_DERIVED = "NOT_DERIVED"
    NO_PROVENANCE = "NO_PROVENANCE"


class ExitCode(IntEnum):
    OK = 0
    WARN = 10
    REJECTED = 20
    INTEGRITY = 21
    USAGE = 2
    ERROR = 1
    SIGINT = 130


RANK = {"INFO": 0, "WARN": 10, "BLOCK": 20}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SUBJECT_SEG_RE = re.compile(r"^[0-9a-z\uac00-\ud7a3][0-9a-z\uac00-\ud7a3_-]{0,39}$")

KINDS = tuple(k.value for k in Kind)
LAYERS = tuple(l.value for l in Layer)
CONFIDENCES = tuple(c.value for c in Confidence)


# --------------------------------------------------------------------------
# 오류 계층(단일 표 — 다른 모듈은 자기 표를 만들지 않는다)
# --------------------------------------------------------------------------
class MIError(Exception):
    """모든 오류의 뿌리. `code`·`message`·`hint`·`exit_code`를 갖는다."""

    default_exit = int(ExitCode.ERROR)

    def __init__(self, code: str, message: str, *, hint: str = "",
                 exit_code: int | None = None,
                 detail: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.detail = dict(detail or {})
        if exit_code is None:
            self.exit_code = ERROR_EXIT.get(code, self.default_exit)
        else:
            self.exit_code = int(exit_code)

    def __str__(self) -> str:                      # pragma: no cover - 자명
        return f"{self.code} {self.message}"


class UsageError(MIError):
    default_exit = int(ExitCode.USAGE)


class InputError(MIError):
    default_exit = int(ExitCode.USAGE)


class PolicyError(MIError):
    default_exit = int(ExitCode.USAGE)


class StoreError(MIError):
    default_exit = int(ExitCode.ERROR)


class LedgerError(MIError):
    default_exit = int(ExitCode.ERROR)


class IntegrityError_(MIError):
    default_exit = int(ExitCode.INTEGRITY)


class InternalError(MIError):
    default_exit = int(ExitCode.ERROR)


ERROR_EXIT: dict[str, int] = {}
for _i in range(1, 10):
    ERROR_EXIT[f"MI-U00{_i}"] = int(ExitCode.USAGE)
    ERROR_EXIT[f"MI-V00{_i}"] = int(ExitCode.USAGE)
for _i in range(1, 5):
    ERROR_EXIT[f"MI-P00{_i}"] = int(ExitCode.USAGE)
ERROR_EXIT.update({
    "MI-S001": 2, "MI-S002": 2, "MI-S003": 2, "MI-S004": 1,
    "MI-S005": 2, "MI-S006": 1, "MI-S007": 1,
    "MI-L001": 2, "MI-L002": 2, "MI-L003": 21, "MI-L004": 21,
    "MI-L005": 21, "MI-L006": 1, "MI-L007": 1, "MI-L008": 21,
    "MI-L009": 21, "MI-L010": 21, "MI-L011": 21, "MI-L012": 21,
    "MI-I901": 21, "MI-I902": 21, "MI-I903": 21, "MI-I904": 21, "MI-I905": 21,
    "MI-X001": 1,
})


def exit_for(code: str) -> int:
    """오류 코드 → 종료 코드. 모르는 코드는 내부 오류(1)."""
    return ERROR_EXIT.get(code, int(ExitCode.ERROR))


# --------------------------------------------------------------------------
# 시각 (모두 UTC '…Z' 문자열. 문자열 비교가 곧 시간 비교다)
# --------------------------------------------------------------------------
def now_utc() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_FMT)


def _short(value: Any, limit: int = 40) -> str:
    """오류 메시지에 넣을 입력 값 요약. 긴 입력을 그대로 되울리지 않는다(로그 폭주·유출)."""
    text = str(value)
    if len(text) > limit:
        return repr(text[:limit])[:-1] + "…'"
    return repr(text)


def _parse_utc(ts: str) -> datetime:
    if not isinstance(ts, str) or not TS_RE.match(ts):
        raise InputError("MI-V005", f"시각 형식이 아닙니다: {_short(ts)}",
                         hint="UTC 'YYYY-MM-DDTHH:MM:SSZ' 형식이어야 합니다")
    try:
        return datetime.strptime(ts, UTC_FMT).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise InputError("MI-V005", f"시각 값이 올바르지 않습니다: {_short(ts)}") from exc


_OFFSET_RE = re.compile(r"([+-])(\d{2}):(\d{2})$")


def parse_ts(text: str, *, local_offset_minutes: int = DEFAULT_LOCAL_OFFSET_MINUTES) -> str:
    """허용 형식: YYYY-MM-DD / YYYY-MM-DDTHH:MM / YYYY-MM-DDTHH:MM:SS (+Z 또는 ±HH:MM).

    오프셋이 없으면 로컬(기본 +540분)로 해석한다. 날짜만이면 로컬 자정이다.
    반환은 UTC '…Z'. 형식·범위 오류는 MI-V005.
    """
    if not isinstance(text, str):
        raise InputError("MI-V005", "시각은 문자열이어야 합니다")
    raw = text.strip()
    if not raw:
        raise InputError("MI-V005", "빈 시각입니다")
    tz: timezone | None = None
    body = raw
    if raw.endswith("Z"):
        body = raw[:-1]
        tz = timezone.utc
    else:
        m = _OFFSET_RE.search(raw)
        if m:
            sign = 1 if m.group(1) == "+" else -1
            hh, mm = int(m.group(2)), int(m.group(3))
            if hh > 23 or mm > 59:
                raise InputError("MI-V005", f"시간대 오프셋이 올바르지 않습니다: {_short(text)}")
            body = raw[: m.start()]
            tz = timezone(sign * timedelta(hours=hh, minutes=mm))
    dt: datetime | None = None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(body, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        raise InputError("MI-V005", f"시각 형식이 아닙니다: {_short(text)}",
                         hint="2026-12-11 / 2026-12-11T09:30 / …T09:30:00+09:00 / …Z")
    if tz is None:
        tz = timezone(timedelta(minutes=int(local_offset_minutes)))
    return _fmt(dt.replace(tzinfo=tz))


def add_days(ts: str, days: int) -> str:
    return _fmt(_parse_utc(ts) + timedelta(days=int(days)))


def add_hours(ts: str, hours: int) -> str:
    return _fmt(_parse_utc(ts) + timedelta(hours=int(hours)))


def days_between(earlier: str, later: str) -> int:
    """두 UTC 시각 사이의 일수(내림)."""
    delta = _parse_utc(later) - _parse_utc(earlier)
    return int(delta.total_seconds() // 86400)


def compute_expires_at(verified_at: str, ttl_days: int | None) -> str | None:
    """만료 = verified_at + ttl_days*86400초(UTC). ttl_days=None → None."""
    if ttl_days is None:
        return None
    return add_days(verified_at, int(ttl_days))


def to_kst(ts: str) -> str:
    """표시용 KST. 날짜만의 입력은 그대로 날짜만 돌려준다."""
    if not isinstance(ts, str):
        return str(ts)
    if len(ts) == 10 and ts[4] == "-":
        return ts
    if TS_RE.match(ts):
        dt = _parse_utc(ts) + timedelta(hours=9)
        return dt.strftime("%Y-%m-%d %H:%M") + " KST"
    return ts


# --------------------------------------------------------------------------
# 직렬화
# --------------------------------------------------------------------------
def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def normalize_for_quote(text: str) -> str:
    """인용 대조용: NFC + 개행 통일 + 공백 접기 + casefold."""
    import unicodedata
    out = unicodedata.normalize("NFC", text or "")
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    out = re.sub(r"[ \t\u00a0\u2007\u202f]+", " ", out)
    out = re.sub(r"\s*\n\s*", " ", out)
    return re.sub(r" +", " ", out).strip().casefold()


def quote_in_text(text: str, quote: str) -> bool:
    """정규화 후 부분 문자열 검사. 빈 인용은 절대 통과시키지 않는다(V55)."""
    if not quote:
        return False
    return normalize_for_quote(quote) in normalize_for_quote(text)


# --------------------------------------------------------------------------
# id 3종 (스코프를 섞지 않는다)
# --------------------------------------------------------------------------
def _sha16(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def source_id_for(path: str) -> str:
    """원문 id(16 hex): sha256('src\\x1f' + posix 경로)[:16]."""
    return _sha16("src\x1f" + path)


def candidate_id_for(batch_id: str, seq: int) -> str:
    """후보 id(16 hex). 배치 스코프다(V27)."""
    return _sha16("\x1f".join(("cand", batch_id, str(seq))))


# --------------------------------------------------------------------------
# 값 객체
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Provenance:
    """출처. `path`는 root 상대 posix 경로."""
    path: str
    quote: str
    line: int | None = None
    sha256: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "quote": self.quote,
                "line": self.line, "sha256": self.sha256}


def _subject_key_local(text: str) -> str:
    """models 내부 사본(simhash.subject_key와 같은 규칙 — 순환 import 회피)."""
    import unicodedata
    norm = unicodedata.normalize("NFKC", text or "").strip().casefold()
    return "".join(norm.split())


@dataclass(frozen=True, slots=True)
class Candidate:
    """정규화·검증을 마친 후보 1건. `gate.evaluate`의 입력."""
    seq: int
    subject: str
    claim: str
    kind: Kind
    layer: Layer
    confidence: Confidence
    verified_at: str
    ttl_days: int | None
    supersedes: str | None
    provenance: Provenance | None
    tags: tuple[str, ...]
    re_readable: str | None
    unknowns: str | None
    note: str | None
    raw_json: str
    verified_assumed: bool = False     # verified_at을 주지 않아 now로 채웠다(W802)

    @property
    def slot_key(self) -> tuple[str, str]:
        return (_subject_key_local(self.subject), str(self.kind))

    def to_json(self) -> dict[str, Any]:
        out = {
            "subject": self.subject,
            "claim": self.claim,
            "kind": str(self.kind),
            "layer": str(self.layer),
            "confidence": str(self.confidence),
            "verified_at": self.verified_at,
            "ttl_days": self.ttl_days,
            "supersedes": self.supersedes,
            "tags": list(self.tags),
            "re_readable": self.re_readable,
            "unknowns": self.unknowns,
            "note": self.note,
        }
        if self.provenance is not None:
            out["source"] = self.provenance.to_json()
        return out


@dataclass(frozen=True, slots=True)
class CandidateKey:
    """순수 함수 산출물(DB 없이 계산)."""
    subject_key: str
    claim_norm: str
    claim_sha256: str
    simhash: int
    shingle_count: int
    word_tokens: frozenset[str]
    fact_id: str


def fact_id(c: Candidate, key: CandidateKey) -> str:
    """사실 id(16 hex). verified_at을 포함한다(D6)."""
    raw = "\x1f".join((key.subject_key, str(c.kind), key.claim_norm, c.verified_at))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class SourceText:
    """원문 읽기 결과. `drift.read_source`가 만들고 `gate.Q3`가 소비한다."""
    path: str
    text: str
    sha256: str
    bytes_: int
    line_count: int
    encoding: str


@dataclass(frozen=True, slots=True)
class FactView:
    """드리프트 스캔 입력. `ledger.live_facts_for_drift()`가 만든다."""
    id: str
    subject: str
    kind: str
    claim: str
    source_path: str
    source_quote: str | None
    source_sha256: str | None
    source_line: int | None
    verified_at: str


@dataclass(frozen=True, slots=True)
class NeighborRow:
    """`ledger.neighborhood()`가 돌려주는 읽기 전용 사실 요약."""
    id: str
    subject: str
    subject_key: str
    kind: str
    layer: str
    claim: str
    claim_sha256: str
    simhash: int
    verified_at: str
    expires_at: str | None
    retired: bool = False
    source_id: str | None = None


@dataclass(frozen=True, slots=True)
class Neighborhood:
    """중복 판정에 필요한 원장 문맥. gate는 DB를 모른다(§1.1)."""
    same_id: NeighborRow | None = None
    slot: NeighborRow | None = None
    by_claim: tuple[NeighborRow, ...] = ()
    near: tuple[NeighborRow, ...] = ()
    explicit: NeighborRow | None = None
    live_count: int = 0


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    family: Family
    severity: Severity
    field: str
    detail: str
    hint: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"code": self.code, "family": str(self.family),
                "severity": str(self.severity), "field": self.field,
                "detail": self.detail, "hint": self.hint,
                "finding_id": self.finding_id}

    @property
    def finding_id(self) -> str:
        raw = "\x1f".join((self.code, self.field, self.detail))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def candidate_exit(v: "Verdict", *, strict: bool) -> int:
    if not v.findings:
        sev = "INFO"
    else:
        sev = max((str(f.severity) for f in v.findings), key=lambda s: RANK[s])
    if v.decision == "SUPERSEDE" and RANK[sev] < 10:
        sev = "WARN"
    if v.decision == "REJECT":
        sev = "BLOCK"
    code = RANK[sev]
    if strict and code == 10:
        return 20
    return code


def batch_exit(verdicts, *, strict: bool, integrity: bool = False) -> int:
    if integrity:
        return 21
    return max((candidate_exit(v, strict=strict) for v in verdicts), default=0)


@dataclass(frozen=True, slots=True)
class Verdict:
    seq: int
    decision: Decision
    decision_code: str
    severity: Severity
    findings: tuple[Finding, ...]
    id: str | None = None
    existing_id: str | None = None
    supersedes_id: str | None = None
    similar_id: str | None = None
    hamming: int | None = None
    expires_at: str | None = None
    layer: str | None = None
    unchanged: bool = False
    truncated_findings: bool = False

    @property
    def exit_code(self) -> int:
        return candidate_exit(self, strict=False)

    def to_json(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "decision": str(self.decision),
            "code": self.decision_code,
            "severity": str(self.severity),
            "findings": [f.to_json() for f in self.findings],
            "id": self.id,
            "existing_id": self.existing_id,
            "supersedes_id": self.supersedes_id,
            "similar_id": self.similar_id,
            "hamming": self.hamming,
            "expires_at": self.expires_at,
            "layer": self.layer,
            "unchanged": self.unchanged,
            "truncated_findings": self.truncated_findings,
        }


@dataclass(frozen=True, slots=True)
class BatchReport:
    batch_id: str
    form: str
    counts: Mapping[str, int]
    verdicts: tuple[Verdict, ...]
    exit_code: int
    strict_escalated: bool
    replayed: bool
    recorded: bool
    chain_head: str | None
    audit_seq: int | None
    policy_sha256: str
    elapsed_ms: int
    warnings: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": "mi-intake/1",
            "batch_id": self.batch_id,
            "form": self.form,
            "counts": dict(self.counts),
            "verdicts": [v.to_json() for v in self.verdicts],
            "exit_code": self.exit_code,
            "replayed": self.replayed,
            "recorded": self.recorded,
            "chain_head": self.chain_head,
            "audit_seq": self.audit_seq,
            "policy_sha256": self.policy_sha256,
            "strict_escalated": self.strict_escalated,
            "elapsed_ms": self.elapsed_ms,
            "warnings": list(self.warnings),
        }
