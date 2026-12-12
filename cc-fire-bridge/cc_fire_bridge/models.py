"""상수·Enum·값 객체. 이 모듈은 stdlib 외 아무것도 import 하지 않는다 (L0)."""

from __future__ import annotations

import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Mapping

# ── 정체성 ──────────────────────────────────────────────────────────
TOOL_NAME = "cc-fire-bridge"
TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x43464231          # 'CFB1' — 원장 신원 판정
CHAIN_VERSION = "cfb-chain/1"
GENESIS = "0" * 64

# ── 파일·스키마 이름 ────────────────────────────────────────────────
CONFIG_FILENAME = "bridge.toml"
CONFIG_SEARCH = ("bridge.toml",)
DB_FILENAME = "ledger.db"
DB_DIRNAME = ".cfb"
EVIDENCE_DIRNAME = "evidence"
ATTEMPTS_DIRNAME = "attempts"
ANCHOR_FILENAME = "chain.anchor"
TASK_SCHEMA = "cfb-task/1"
EVIDENCE_SCHEMA = "cfb-evidence/1"
PLAN_SCHEMA = "cfb-plan/1"
CLI_SCHEMA = "cfb-cli/1"
STATUS_SCHEMA = "cfb-status/1"
REPORT_SCHEMA = "cfb-report/1"
DOCTOR_SCHEMA = "cfb-doctor/1"
SELFTEST_SCHEMA = "cfb-selftest/1"

# ── 상한 ────────────────────────────────────────────────────────────
MAX_CONFIG_BYTES = 65536
MAX_TASK_BYTES = 262144
MAX_PROMPT_BYTES = 32768
MAX_PROMPT_ARG_BYTES = 8192
MAX_EVIDENCE_BYTES = 262144
MAX_RESULT_EXCERPT = 800
MAX_CAPTURE_BYTES = 1048576
MAX_HTTP_BYTES = 65536
MAX_ACCEPTANCE = 20
MAX_CRITERIA_LOG_FILES = 500
MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_WINDOW_SEC = 86400
MAX_TIME_MS = 2 ** 52
MAX_COST_MICROS = 1_000_000 * 1_000_000
MAX_PRE_HASHES_BYTES = 20000
BUDGET_KEY_VERSION = "cfb-budget/1"
BUDGET_TTL_MAX = 86400
JOURNAL_KEY_VERSION = "cfb-journal/1"
REGEX_FILE_BUDGET_SEC = 2.0
REGEX_TOTAL_BUDGET_SEC = 30.0
MAX_FILE_READ_BYTES = 4 * 1024 * 1024
MAX_CRIT_FILE_BYTES = 1024 * 1024
MAX_LINE_BYTES = 2048

STATUSES = ("planned", "fired", "collected", "unconfirmed", "failed", "blocked")
TERMINAL_STATUSES = frozenset({"collected", "failed", "blocked"})
LIVE_STATUSES = frozenset({"planned", "fired", "collected", "unconfirmed"})
MODES = ("local", "cloud")
FORBIDDEN_TAGS = ("pay", "send", "delete", "sign")
COST_SOURCES = ("headless_json", "estimate", "none", "unknown")
VERDICTS = ("pass", "fail", "unverified")
CHECK_KINDS = ("file_exists", "file_changed", "grep", "result_contains", "manual")

ALLOWED_TRANSITIONS: Mapping[str, frozenset] = {
    "planned": frozenset({"fired", "failed", "blocked", "unconfirmed"}),
    "fired": frozenset({"collected", "failed", "unconfirmed"}),
    "unconfirmed": frozenset({"collected", "failed"}),
    "collected": frozenset(),
    "failed": frozenset(),
    "blocked": frozenset(),
}

EVENT_TYPES = (
    "init", "plan", "approve", "fire_requested", "fire_refused", "fired",
    "collected", "reconcile", "resolve", "report", "repair", "override",
)
# 방출되는 타입: init, approve, fire_refused, fire_requested, fired, collected,
# reconcile, resolve, report(--record), override(--again). `plan`·`repair`는 예약 타입.

# ── 금지 태그 어휘(경고 전용 스캔) ──────────────────────────────────
FORBIDDEN_VOCAB: Mapping[str, tuple] = {
    "pay": ("결제", "송금", "이체", "구매", "주문", "카드", "payment", "pay",
            "purchase", "checkout"),
    "send": ("발송", "보내", "메일", "메시지", "슬랙", "트윗", "게시", "send",
             "email", "message", "post", "publish"),
    "delete": ("삭제", "지워", "rm -rf", "drop table", "delete", "unlink", "purge"),
    "sign": ("서명", "계약", "sign", "signature", "agree to terms"),
}

# ── 미확인 가정(§0.7) — doctor가 그대로 출력한다 ──────────────────────
ASSUMPTIONS: Mapping[str, str] = {
    "A1": "/fire 본문은 {\"prompt\", \"metadata\"}를 받고 응답 JSON에 session_id/url이 있다",
    "A2": "세션 상태 조회 엔드포인트 경로·필드는 미확인이다(--fetch 전용)",
    "A3": "claude -p --output-format json은 stdout 마지막 줄에 완결 JSON 1개를 낸다",
    "A4": "claude -p는 프롬프트를 stdin에서 읽는다(prompt_arg=false)",
    "A5": "Windows에서 자식 트리 종료는 taskkill /T /F로 된다",
    "A6": "클라우드 시간당 상한(30/100)은 서버가 강제한다",
    "A7": "claude -p가 --model NAME을 받는다",
    "A8": "Windows taskkill /T가 손자 프로세스를 남기지 않는다",
}


class Status(str, Enum):
    PLANNED = "planned"
    FIRED = "fired"
    COLLECTED = "collected"
    UNCONFIRMED = "unconfirmed"
    FAILED = "failed"
    BLOCKED = "blocked"


class Mode(str, Enum):
    LOCAL = "local"
    CLOUD = "cloud"


class CostSource(str, Enum):
    HEADLESS_JSON = "headless_json"
    ESTIMATE = "estimate"
    NONE = "none"
    UNKNOWN = "unknown"


class Verdict(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    UNVERIFIED = "unverified"


class CheckKind(str, Enum):
    FILE_EXISTS = "file_exists"
    FILE_CHANGED = "file_changed"
    GREP = "grep"
    RESULT_CONTAINS = "result_contains"
    MANUAL = "manual"


@dataclass(frozen=True)
class Check:
    kind: CheckKind
    path: str = ""
    pattern: str = ""
    min_matches: int = 1
    value: str = ""
    max_files: int = 500


@dataclass(frozen=True)
class Criterion:
    id: str
    text: str
    check: Check


@dataclass(frozen=True)
class Task:
    task_id: str
    title: str
    prompt: str
    acceptance: tuple
    forbidden_tags: tuple
    repo_head: str
    max_cost_micros: int
    mode: str = ""
    notes: str = ""
    source_path: str = ""
    sha256: str = ""
    warnings: tuple = ()


@dataclass(frozen=True)
class RepoInfo:
    path: str
    real: str
    root_id: str
    head: str
    dirty: bool | None
    head_source: str


@dataclass(frozen=True)
class Prompt:
    text: str
    sha256: str
    bytes: int
    warnings: tuple = ()


@dataclass(frozen=True)
class Approval:
    hash: str
    task_id: str
    prompt_sha256: str
    repo_head: str
    forbidden_tags: tuple
    reason: str
    actor: str
    granted_ms: int
    expires_ms: int
    mode: str = ""
    used_attempt_id: str | None = None


@dataclass(frozen=True)
class GateDenial:
    code: str
    reason: str
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    denials: tuple
    warnings: tuple
    idem_key: str
    est_micros: int
    mode: str
    approval: Approval | None = None
    checks: tuple = ()
    override: dict | None = None


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reservation_id: str | None
    code: str
    reason: str
    est_micros: int
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecOutcome:
    kind: str
    exit_code: int | None = None
    pid: int | None = None
    timed_out: bool = False
    killed: bool = False
    started_ms: int | None = None
    finished_ms: int | None = None
    stdout_path: str = ""
    stderr_path: str = ""
    stdout_sha256: str = ""
    stderr_sha256: str = ""
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    warnings: tuple = ()
    error_code: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class CloudOutcome:
    kind: str
    http_status: int | None = None
    session_id: str | None = None
    session_url: str | None = None
    retry_after: int | None = None
    error_code: str | None = None
    detail: str = ""
    warnings: tuple = ()


@dataclass(frozen=True)
class HeadlessResult:
    found: bool
    type: str = ""
    subtype: str = ""
    is_error: bool | None = None
    result_text: str = ""
    session_id: str | None = None
    total_micros: int | None = None
    cost_source: str = "unknown"
    num_turns: int | None = None
    duration_ms: int | None = None
    warnings: tuple = ()


@dataclass(frozen=True)
class CriterionResult:
    id: str
    verdict: str
    detail: str


@dataclass(frozen=True)
class Acceptance:
    overall: str
    results: tuple = ()


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    task_id: str
    task_fp: str
    attempt_seq: int
    idem_key: str
    mode: str
    status: str
    approval_hash: str | None = None
    budget_reservation_id: str | None = None
    budget_est_micros: int = 0
    budget_settled: bool = False
    cost_micros: int | None = None
    cost_source: str | None = None
    exit_code: int | None = None
    session_id: str | None = None
    session_url: str | None = None
    evidence_path: str | None = None
    evidence_sha256: str | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None
    error_code: str | None = None
    warnings: tuple = ()
    created_ms: int = 0
    updated_ms: int = 0
    finished_ms: int | None = None
    pre_hashes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ChainStatus:
    ok: bool
    events: int = 0
    head: str = ""
    chain_len: int = 0
    anchor_present: bool = False
    anchor_status: str = "absent"
    first_bad_id: int | None = None
    problems: tuple = ()
    warnings: tuple = ()


# ── 시각 헬퍼 ────────────────────────────────────────────────────────
def now_ms(clock: Callable[[], float] | None = None) -> int:
    """현재 시각의 epoch ms (UTC). 테스트는 clock을 주입한다."""
    t = _time.time() if clock is None else clock()
    return int(t * 1000)


def to_iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % millis


def from_iso(text: str) -> int:
    from .errors import CfbError  # 지연 import(순환 없음)

    if not isinstance(text, str):
        raise CfbError("CFB-E124", detail="문자열이 아닙니다")
    raw = text.strip()
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise CfbError("CFB-E124", detail=text[:64])
    if dt.tzinfo is None:
        raise CfbError("CFB-E124", detail=text[:64])
    return int(round(dt.timestamp() * 1000))


def format_duration(ms: int) -> str:
    total = max(0, int(ms)) // 1000
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes}m{seconds}s"
    if minutes:
        return f"{minutes}m{seconds}s"
    return f"{seconds}s"
