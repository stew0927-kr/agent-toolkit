"""prefix-guard 데이터 모델 (계약, 계획 §3).

이 모듈은 패키지 내부 모듈을 import하지 않는다(의존 방향: models ← errors ← 나머지).
필드 이름·순서·기본값을 바꾸지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping

RENDER_VERSION = "PG-R1"

# 캐시 키(또는 요청 정체성)에 영향을 주지만 `settings` 별칭이 아닌 최상위 키.
# `snapshot.parse_line`이 `settings`로 승격해 지문에서 무시되지 않게 한다(감사 A-01).
CACHE_AFFECTING_EXTRAS = frozenset({
    "prompt_cache_key", "prompt_cache_retention", "tool_choice", "parallel_tool_calls",
    "reasoning", "reasoning_effort", "response_format", "extra_body", "betas",
    "anthropic_beta", "anthropic-beta", "thinking", "cache_control",
    "system_instruction", "safety_settings", "generation_config",
})


class Provider(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    UNKNOWN = "unknown"


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:          # 게이트 비교용: error=3, warning=2, info=1
        return {"error": 3, "warning": 2, "info": 1}[self.value]


class Cause(str, Enum):
    OK = "ok"
    TOOLS_ORDER = "tools-order"
    SYSTEM_EDIT = "system-edit"
    MID_INSERT = "mid-insert"
    MODEL_SWITCH = "model-switch"
    COMPACTION = "compaction"
    SETTINGS_MUTATION = "settings-mutation"
    BELOW_MIN_TOKENS = "below-min-tokens"
    TTL_EXPIRY = "ttl-expiry"
    UNKNOWN = "unknown"


class Reconciliation(str, Enum):
    CONSISTENT = "consistent"
    UNEXPLAINED_MISS = "unexplained-miss"
    PARTIAL_HIT = "partial-hit"
    TTL = "ttl"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class SourceRef:
    """레코드의 출처. 감사 로그에는 basename만 남긴다(경로 노출 최소화)."""
    origin: str          # 입력 파일 경로(표시용). audit에는 basename만
    line_no: int         # 1-based
    byte_offset: int     # 0-based 파일 시작 기준
    line_sha256: str     # 라인 원문의 해시(원문 대신)


@dataclass(frozen=True)
class Counts:
    """문자 분류 카운트. **가산적**이며 토큰 추정의 유일한 입력이다."""
    chars: int
    cjk: int
    other: int
    spaces: int

    @classmethod
    def empty(cls) -> "Counts":
        return cls(0, 0, 0, 0)

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(self.chars + other.chars, self.cjk + other.cjk,
                      self.other + other.other, self.spaces + other.spaces)

    def __sub__(self, other: "Counts") -> "Counts":
        # 음수가 나오면 호출자의 논리 오류다(내부 오류로 올린다).
        return Counts(self.chars - other.chars, self.cjk - other.cjk,
                      self.other - other.other, self.spaces - other.spaces)


@dataclass(frozen=True)
class TokenEstimate:
    counts: Counts
    chars_per_token: float | None    # None이면 스크립트 혼합
    method: str                      # "script-mix/1" | "fixed-cpt/1"

    @property
    def chars(self) -> int:
        return self.counts.chars

    @property
    def point(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(-(-c.chars // self.chars_per_token)) if c.chars else 0
        return round(c.cjk / 1.6 + c.other / 3.8 + c.spaces / 8.0)

    @property
    def lower(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(self.point / 1.35)
        return int(c.cjk / 2.6 + c.other / 5.2 + c.spaces / 16.0)

    @property
    def upper(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(self.point * 1.35) + 1
        return int(c.cjk / 1.1 + c.other / 2.6 + c.spaces / 4.0) + 1

    def to_dict(self) -> dict[str, Any]:
        return {"chars": self.chars, "point": self.point, "lower": self.lower,
                "upper": self.upper, "method": self.method,
                "chars_per_token": self.chars_per_token}


@dataclass(frozen=True)
class Usage:
    """프로바이더 usage를 하나의 의미로 정규화한 값(§6.4)."""
    provider: Provider
    input_total: int        # 총 입력 = 비캐시 입력 + 캐시 읽기 + 캐시 쓰기
    cached_read: int        # 캐시에서 읽은 토큰
    cache_write: int        # 캐시에 쓴 토큰(관측 불가면 0)
    output: int
    raw: Mapping[str, Any] = field(default_factory=dict)   # 감사에 절대 쓰지 않는다
    valid: bool = True
    issues: tuple[str, ...] = ()

    @property
    def uncached_input(self) -> int:
        return max(0, self.input_total - self.cached_read)

    @property
    def hit_rate(self) -> float | None:
        if not self.valid or self.input_total <= 0:
            return None
        return self.cached_read / self.input_total


@dataclass(frozen=True)
class Snapshot:
    ts: datetime                       # tz-aware UTC
    ts_raw: str
    session_id: str
    model: str
    system: str                        # 정규화된 텍스트(블록이면 개행 결합)
    tools: tuple[Mapping[str, Any], ...]     # 원본 보존(정규화는 canon이 한다)
    messages: tuple[Mapping[str, Any], ...]
    settings: Mapping[str, Any]
    usage: Usage | None
    source: SourceRef
    seq: int = 0                       # 분석기가 부여(1-based)
    extras: Mapping[str, Any] = field(default_factory=dict)   # 미지 최상위 키
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rendered:
    """두 렌더와 그 좌표. §4.1."""
    canonical_prefix: str
    canonical_tools: str
    canonical_system: str
    canonical_messages: str
    aligned: str
    aligned_tools_len: int
    aligned_system_len: int
    aligned_messages_start: int
    msg_starts: tuple[int, ...]        # aligned 안에서 각 메시지의 시작
    message_frames: tuple[str, ...]    # 메시지별 정규 프레임(해시 입력)


@dataclass(frozen=True)
class Fingerprints:
    prefix: str                 # tools+system+messages
    cache_key: str              # model + settings + prefix
    tools: str
    tools_set: str              # 이름→정의 canon의 정렬 리스트(중복 포함, 순서 무관)
    system: str
    messages: str
    settings: str
    model: str
    message_hashes: tuple[str, ...]
    settings_effective: Mapping[str, Any]   # 감사·evidence에 그대로 쓰지 않는다(키 이름만)


@dataclass(frozen=True)
class Divergence:
    block: str | None           # "model"|"tools"|"system"|"messages"|"settings"|None
    offset: int                 # **prev 정렬 텍스트** 기준 문자 오프셋
    line: int                   # 1-based, prev 정렬 텍스트의 줄
    opcode: str                 # "insert"|"delete"|"replace"|"identical"
    op_size: int                # insert/delete일 때 바뀐 문자 수, 그 외 0
    msg_index: int | None       # append/identical/tail-extend는 None, truncate는 사라진 첫 인덱스
    prev_len: int
    cur_len: int
    approximate_opcode: bool    # 앵커 probe 한계(512자) 초과로 opcode가 근사

    def to_dict(self) -> dict[str, Any]:
        return {"block": self.block, "offset": self.offset, "line": self.line,
                "opcode": self.opcode, "op_size": self.op_size,
                "msg_index": self.msg_index, "prev_len": self.prev_len,
                "cur_len": self.cur_len,
                "approximate_opcode": self.approximate_opcode}


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: Severity
    message: str                # 한국어 한 문장. **프롬프트 원문을 넣지 않는다**
    hint: str | None = None
    session_id: str | None = None
    seq: int | None = None
    block: str | None = None
    offset: int | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"rule_id": self.rule_id, "severity": self.severity.value,
                               "message": self.message, "hint": self.hint,
                               "session": self.session_id, "seq": self.seq,
                               "block": self.block, "offset": self.offset,
                               "evidence": dict(self.evidence)}
        return out


@dataclass(frozen=True)
class PairVerdict:
    session_id: str
    prev_seq: int
    cur_seq: int
    cause: Cause
    kind: str                    # 원인별 세부 종류(§7.4·§7.5)
    block: str | None
    divergence: Divergence
    confidence: str              # "high"|"medium"|"low"
    evidence: Mapping[str, Any]
    prev_prefix_tokens: int
    matched_tokens: int
    lost_tokens: int
    never_formed_tokens: int
    lost_nano: int | None
    saved_nano: int | None
    never_formed_nano: int | None
    expected_read: int
    observed_read: int | None
    reconciliation: Reconciliation
    findings: tuple[Finding, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "session": self.session_id, "prev_seq": self.prev_seq, "cur_seq": self.cur_seq,
            "cause": self.cause.value, "kind": self.kind, "block": self.block,
            "divergence": self.divergence.to_dict(), "confidence": self.confidence,
            "evidence": dict(self.evidence), "prev_prefix_tokens": self.prev_prefix_tokens,
            "matched": self.matched_tokens, "lost": self.lost_tokens,
            "lost_nano": self.lost_nano, "saved_nano": self.saved_nano,
            "never_formed_nano": self.never_formed_nano,
            "never_formed": self.never_formed_tokens,
            "expected_read": self.expected_read, "observed_read": self.observed_read,
            "reconciliation": self.reconciliation.value,
            "findings": [f.rule_id for f in self.findings],
        }
        return out


@dataclass(frozen=True)
class Gate:
    fail_on: Severity | None = Severity.ERROR      # None = 게이트 없음
    max_loss_nano: int | None = None               # 총 손실 상한
    min_hit_rate: float | None = None              # 관측 히트율 하한


@dataclass(frozen=True)
class Policy:
    min_tokens: int | None = None          # None → 해석 사다리(§5.3)
    min_tokens_model: Mapping[str, int] = field(default_factory=dict)   # --min-tokens-model NAME=N
    chars_per_token: float | None = None   # None → 스크립트 혼합
    ttl_sec: int | None = None             # None → 프로바이더 기본(§7.7)
    hit_tolerance: float = 0.5             # 화해 허용 오차(§7.7)
    compaction_shrink: float = 0.85        # 압축 판정 크기 비율(§7.5)
    anchor_limit: int = 512                # insert/delete probe 최대 길이
    anchor_window: int = 256               # probe 창 크기
    settings_ignored: frozenset[str] = frozenset({
        "stream", "timeout", "max_retries", "metadata", "user", "request_id",
        "logprobs", "top_logprobs",
    })
    assume_tz: str = "UTC"                 # naive ts에 쓸 시간대 이름(§6.3). 기본은 UTC 객체
    normalize_nfc: bool = False            # --normalize-nfc(옵트인). 기본은 변환 없음
    max_diff_chars: int = 4_000_000        # 블록 비교 상한


@dataclass
class SessionSummary:
    session_id: str
    requests: int
    pairs: int
    breaks: int
    by_cause: dict[str, int]
    models: tuple[str, ...]
    first_ts: datetime
    last_ts: datetime
    prev_prefix_tokens_max: int
    input_total: int
    cached_read: int
    lost_tokens: int
    lost_nano: int | None
    saved_nano: int | None
    never_formed_tokens: int
    finding_count: int
    skipped_in_session: int = 0
    incomplete: bool = False        # repair-order 버퍼 상한 등으로 일부만 처리

    @property
    def hit_rate(self) -> float | None:
        if self.input_total <= 0:
            return None
        return self.cached_read / self.input_total

    def to_dict(self) -> dict[str, Any]:
        return {"session": self.session_id, "requests": self.requests, "pairs": self.pairs,
                "breaks": self.breaks, "by_cause": dict(self.by_cause),
                "models": list(self.models),
                "first_ts": _iso(self.first_ts), "last_ts": _iso(self.last_ts),
                "prev_prefix_tokens_max": self.prev_prefix_tokens_max,
                "input_total": self.input_total, "cached_read": self.cached_read,
                "hit_rate": self.hit_rate, "lost_tokens": self.lost_tokens,
                "lost_nano": self.lost_nano, "saved_nano": self.saved_nano,
                "never_formed_tokens": self.never_formed_tokens,
                "findings": self.finding_count,
                "skipped_in_session": self.skipped_in_session,
                "incomplete": self.incomplete}


@dataclass
class Totals:
    sessions: int = 0
    requests: int = 0
    pairs: int = 0
    breaks: int = 0                                        # cause != ok 쌍 수
    input_total: int = 0
    cached_read: int = 0
    lost_tokens: int = 0
    lost_nano: int | None = 0
    saved_nano: int | None = 0
    never_formed_tokens: int = 0
    never_formed_nano: int | None = 0                      # X6·§9.4
    hit_rate_mean: float | None = None
    hit_rate_p50: float | None = None                      # 레코드 상한 넘으면 None
    by_cause: dict[str, int] = field(default_factory=dict)
    by_cause_lost: dict[str, int] = field(default_factory=dict)
    findings_by_severity: dict[str, int] = field(default_factory=dict)
    findings_suppressed: int = 0                           # §8.6 --max-findings-per-rule
    findings_hidden: int = 0                               # --min-severity로 출력에서만 빠진 수
    reconciliation: dict[str, int] = field(default_factory=dict)
    skipped: int = 0
    invalid_usage: int = 0
    unknown_models: dict[str, int] = field(default_factory=dict)

    @property
    def hit_rate(self) -> float | None:
        """가중 히트율 = Σ cached_read / Σ input_total (valid usage만)."""
        if self.input_total <= 0:
            return None
        return self.cached_read / self.input_total


@dataclass
class InputStats:
    """입력 파일 요약(§11.9 `input` 객체와 1:1)."""
    name: str = ""
    sha256: str = ""
    bytes: int = 0
    records: int = 0
    skipped: int = 0
    blank_lines: int = 0
    invalid_usage: int = 0


@dataclass
class AnalysisResult:
    run_id: str
    started_at: datetime
    finished_at: datetime
    by_session: dict[str, SessionSummary]
    findings: list[Finding]
    totals: Totals
    input: InputStats = field(default_factory=InputStats)
    warnings: list[str] = field(default_factory=list)
    verdicts: list[PairVerdict] = field(default_factory=list)   # 기본 비움(메모리)

    def exit_code(self, gate: Gate) -> int:
        failed, _ = gate_reasons(self, gate)
        return 3 if failed else 0


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def gate_reasons(result: AnalysisResult, gate: Gate) -> tuple[bool, list[str]]:
    """게이트 판정의 단일 구현(계획 §11.3). cli.gate_failed가 이것을 감싼다.

    게이트는 **출력 필터 전** 전체 finding으로 판정한다(감사 m18).
    reasons 문법(§11.9): "findings:<level>:<count>" | "lost_usd:<obs>:<limit>" |
    "hit_rate:<obs>:<min>" | "suppressed:<N>" | "hidden:<N>" | "prices_missing:1:0"
    """
    reasons: list[str] = []
    if gate.fail_on is not None:
        hit = [f for f in result.findings if f.severity.rank >= gate.fail_on.rank]
        if hit:
            reasons.append("findings:%s:%d" % (gate.fail_on.value, len(hit)))
    if gate.max_loss_nano is not None:
        lost = result.totals.lost_nano
        if lost is None:
            reasons.append("prices_missing:1:0")
        elif lost > gate.max_loss_nano:
            reasons.append("lost_usd:%d:%d" % (lost, gate.max_loss_nano))
    if gate.min_hit_rate is not None:
        rate = result.totals.hit_rate
        if rate is not None and rate < gate.min_hit_rate:
            reasons.append("hit_rate:%.6f:%.6f" % (rate, gate.min_hit_rate))
    if result.totals.findings_suppressed:
        reasons.append("suppressed:%d" % result.totals.findings_suppressed)
    hidden = result.totals.findings_hidden
    if hidden:
        reasons.append("hidden:%d" % hidden)
    failed = any(not r.startswith(("suppressed:", "hidden:")) for r in reasons)
    return failed, reasons
