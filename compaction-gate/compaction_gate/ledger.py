"""SQLite WAL 원장: DDL·식별·append-only·해시 체인·기록·조회·내보내기.

모든 연결은 `connect()` 하나를 지나고 **항상 닫힌다**(Windows 잠금 회피).
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .models import (
    APPLICATION_ID, BUSY_BACKOFF_MS, BUSY_RETRIES, BUSY_TIMEOUT_MS, CHAIN_VERSION,
    CGError, ChainBroken, DEFAULT_DB_REL, ENGINE, Evidence, Finding, GENESIS_HASH,
    InternalError, LedgerError, LoopContext, MAX_SESSION_DEPTH, Policy, Report,
    SCHEMA_VERSION, SLOT_ORDER, Severity, Slot, SourceMeta, StoreError, SummaryMeta,
    TOOL_VERSION, TermKind, Verdict, canonical_json,
)

# --------------------------------------------------------------------------
# DDL (§4.1)
# --------------------------------------------------------------------------
CORE_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS compaction_policies (
  policy_id  TEXT PRIMARY KEY,
  name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sha256     TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  source     TEXT NOT NULL,
  json       TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (sha256, name)
)""",
    "CREATE INDEX IF NOT EXISTS idx_policies_sha ON compaction_policies(sha256)",
    """CREATE TABLE IF NOT EXISTS compaction_sessions (
  session_id        TEXT PRIMARY KEY CHECK (length(session_id) BETWEEN 1 AND 128),
  parent_session_id TEXT REFERENCES compaction_sessions(session_id) ON DELETE RESTRICT,
  root              TEXT NOT NULL,
  harness           TEXT,
  model             TEXT,
  effective_window  INTEGER CHECK (effective_window IS NULL OR effective_window > 0),
  started_at        TEXT NOT NULL,
  ended_at          TEXT,
  note              TEXT CHECK (note IS NULL OR length(note) <= 500),
  created_at        TEXT NOT NULL,
  CHECK (parent_session_id IS NULL OR parent_session_id <> session_id),
  CHECK (ended_at IS NULL OR ended_at >= started_at)
)""",
    "CREATE INDEX IF NOT EXISTS idx_sessions_parent ON compaction_sessions(parent_session_id)",
    """CREATE TABLE IF NOT EXISTS compaction_runs (
  run_id              INTEGER PRIMARY KEY,
  session_id          TEXT NOT NULL REFERENCES compaction_sessions(session_id) ON DELETE RESTRICT,
  seq                 INTEGER NOT NULL CHECK (seq >= 1),
  consecutive         INTEGER NOT NULL CHECK (consecutive >= 1),
  created_at          TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 30),
  source_path         TEXT NOT NULL CHECK (length(source_path) BETWEEN 1 AND 1024),
  source_sha256       TEXT NOT NULL CHECK (length(source_sha256) = 64),
  source_chars        INTEGER NOT NULL CHECK (source_chars >= 0),
  source_tokens       INTEGER CHECK (source_tokens IS NULL OR source_tokens >= 0),
  source_truncated    INTEGER NOT NULL DEFAULT 0 CHECK (source_truncated IN (0,1)),
  summary_path        TEXT NOT NULL CHECK (length(summary_path) BETWEEN 1 AND 1024),
  summary_sha256      TEXT NOT NULL CHECK (length(summary_sha256) = 64),
  summary_chars       INTEGER NOT NULL CHECK (summary_chars >= 0),
  summary_tokens      INTEGER CHECK (summary_tokens IS NULL OR summary_tokens >= 0),
  prev_summary_sha256 TEXT CHECK (prev_summary_sha256 IS NULL OR length(prev_summary_sha256) = 64),
  prev_run_id         INTEGER REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  ratio               REAL CHECK (ratio IS NULL OR ratio >= 0.0),
  is_estimate         INTEGER NOT NULL DEFAULT 1 CHECK (is_estimate IN (0,1)),
  policy_id           TEXT NOT NULL REFERENCES compaction_policies(policy_id) ON DELETE RESTRICT,
  policy_sha256       TEXT NOT NULL CHECK (length(policy_sha256) = 64),
  verdict             TEXT NOT NULL CHECK (verdict IN ('PASS','WARN','BLOCKED')),
  exit_code           INTEGER NOT NULL CHECK (exit_code IN (0,10,20)),
  codes_json          TEXT NOT NULL,
  block_count         INTEGER NOT NULL CHECK (block_count >= 0),
  warn_count          INTEGER NOT NULL CHECK (warn_count >= 0),
  info_count          INTEGER NOT NULL DEFAULT 0 CHECK (info_count >= 0),
  waived_count        INTEGER NOT NULL DEFAULT 0 CHECK (waived_count >= 0),
  slot_found          INTEGER NOT NULL CHECK (slot_found BETWEEN 0 AND 6),
  slot_required       INTEGER NOT NULL CHECK (slot_required BETWEEN 0 AND 6),
  lines_total         INTEGER NOT NULL CHECK (lines_total >= 0),
  lines_unevidenced   INTEGER NOT NULL CHECK (lines_unevidenced >= 0),
  unevidenced_ratio   REAL NOT NULL CHECK (unevidenced_ratio BETWEEN 0.0 AND 1.0),
  carry_ratio         REAL CHECK (carry_ratio IS NULL OR carry_ratio BETWEEN 0.0 AND 1.0),
  tool_version        TEXT NOT NULL,
  schema_version      INTEGER NOT NULL,
  elapsed_ms          INTEGER NOT NULL CHECK (elapsed_ms >= 0),
  args_json           TEXT NOT NULL,
  warnings_json       TEXT NOT NULL DEFAULT '[]',
  integrity_blocked   INTEGER NOT NULL DEFAULT 0 CHECK (integrity_blocked IN (0,1)),
  UNIQUE (session_id, seq),
  CHECK (prev_run_id IS NULL OR prev_run_id <> run_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_runs_session_seq ON compaction_runs(session_id, seq DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_created ON compaction_runs(created_at DESC, run_id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_verdict ON compaction_runs(verdict, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS compaction_slots (
  run_id       INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  slot         TEXT NOT NULL CHECK (slot IN ('GOAL','CONSTRAINTS','PROGRESS','DECISIONS','OPEN','NEXT')),
  line_no      INTEGER NOT NULL CHECK (line_no >= 1),
  kind         TEXT NOT NULL CHECK (kind IN ('header','item')),
  text         TEXT NOT NULL DEFAULT '' CHECK (length(text) <= 8000),
  text_stored  INTEGER NOT NULL DEFAULT 1 CHECK (text_stored IN (0,1)),
  text_sha256  TEXT NOT NULL CHECK (length(text_sha256) = 64),
  evidence     TEXT NOT NULL CHECK (evidence IN ('QUOTED','TERM','NGRAM','NONE','EXEMPT')),
  evidence_ref TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  PRIMARY KEY (run_id, slot, line_no),
  CHECK (text_stored = 0 OR length(text) > 0),
  CHECK (text_stored = 1 OR text = '')
)""",
    "CREATE INDEX IF NOT EXISTS idx_slots_slot ON compaction_slots(run_id, slot, line_no)",
    """CREATE TABLE IF NOT EXISTS compaction_terms (
  run_id      INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  origin      TEXT NOT NULL CHECK (origin IN ('source','summary')),
  kind        TEXT NOT NULL CHECK (kind IN ('money','number','date','path','url','command','id')),
  value       TEXT NOT NULL CHECK (length(value) BETWEEN 1 AND 1024),
  raw         TEXT NOT NULL CHECK (length(raw) BETWEEN 1 AND 1024),
  occurrences INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  protected   INTEGER NOT NULL DEFAULT 0 CHECK (protected IN (0,1)),
  PRIMARY KEY (run_id, origin, kind, value)
)""",
    "CREATE INDEX IF NOT EXISTS idx_terms_kind ON compaction_terms(run_id, origin, kind)",
    """CREATE TABLE IF NOT EXISTS compaction_findings (
  run_id      INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  finding_id  TEXT NOT NULL CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  code        TEXT NOT NULL CHECK (code GLOB 'C0[0-2][0-9]' AND code BETWEEN 'C001' AND 'C024'),
  severity    TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
  effective_severity TEXT NOT NULL CHECK (effective_severity IN ('INFO','WARN','BLOCK')),
  waived      INTEGER NOT NULL DEFAULT 0 CHECK (waived IN (0,1)),
  sub_code    TEXT NOT NULL DEFAULT '' CHECK (length(sub_code) <= 32),
  slot        TEXT CHECK (slot IS NULL OR slot IN ('GOAL','CONSTRAINTS','PROGRESS','DECISIONS','OPEN','NEXT')),
  line_no     INTEGER CHECK (line_no IS NULL OR line_no >= 1),
  term_kind   TEXT CHECK (term_kind IS NULL OR term_kind IN ('money','number','date','path','url','command','id')),
  term_value  TEXT CHECK (term_value IS NULL OR length(term_value) <= 1024),
  detail      TEXT NOT NULL CHECK (length(detail) <= 500),
  evidence_ref TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  policy_key  TEXT NOT NULL DEFAULT '' CHECK (length(policy_key) <= 80),
  created_at  TEXT NOT NULL,
  PRIMARY KEY (run_id, finding_id),
  CHECK (waived = 0 OR effective_severity = 'WARN')
)""",
    "CREATE INDEX IF NOT EXISTS idx_findings_code ON compaction_findings(code, severity)",
    "CREATE INDEX IF NOT EXISTS idx_findings_run  ON compaction_findings(run_id, severity, code)",
    """CREATE TABLE IF NOT EXISTS compaction_overrides (
  run_id     INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  finding_id TEXT NOT NULL,
  code       TEXT NOT NULL,
  sub_code   TEXT NOT NULL DEFAULT '',
  slot       TEXT,
  line_no    INTEGER,
  term_kind  TEXT,
  term_value TEXT,
  original   TEXT NOT NULL CHECK (original = 'BLOCK'),
  by         TEXT NOT NULL CHECK (length(by) BETWEEN 1 AND 64),
  reason     TEXT NOT NULL CHECK (length(reason) BETWEEN 40 AND 500),
  at         TEXT NOT NULL,
  PRIMARY KEY (run_id, finding_id),
  FOREIGN KEY (run_id, finding_id)
    REFERENCES compaction_findings(run_id, finding_id) ON DELETE RESTRICT,
  CHECK (code NOT IN ('C023','C024')),
  CHECK (code <> 'C022' OR sub_code <> 'consecutive')
)""",
    "CREATE INDEX IF NOT EXISTS idx_overrides_code ON compaction_overrides(code, at DESC)",
    """CREATE TABLE IF NOT EXISTS audit_events (
  seq           INTEGER PRIMARY KEY,
  at            TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN (
                  'init','check','unchanged','policy','waive','verify','export','doctor')),
  run_id        INTEGER REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  detail_json   TEXT NOT NULL DEFAULT '{}',
  chain_version TEXT NOT NULL CHECK (chain_version = 'cg-chain/1'),
  prev_hash     TEXT NOT NULL CHECK (length(prev_hash) = 64),
  entry_hash    TEXT NOT NULL CHECK (length(entry_hash) = 64)
)""",
    "CREATE INDEX IF NOT EXISTS idx_audit_kind ON audit_events(kind, seq DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_run  ON audit_events(run_id)",
    """CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_runs_no_update
BEFORE UPDATE ON compaction_runs
BEGIN SELECT RAISE(ABORT, 'compaction_runs is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete
BEFORE DELETE ON compaction_runs
BEGIN SELECT RAISE(ABORT, 'compaction_runs is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_findings_no_update
BEFORE UPDATE ON compaction_findings
BEGIN SELECT RAISE(ABORT, 'compaction_findings is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_findings_no_delete
BEFORE DELETE ON compaction_findings
BEGIN SELECT RAISE(ABORT, 'compaction_findings is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_findings_effective_guard
BEFORE INSERT ON compaction_findings
WHEN (NEW.severity = 'INFO' AND NEW.effective_severity <> 'INFO')
  OR (NEW.severity = 'WARN' AND NEW.effective_severity = 'BLOCK')
BEGIN SELECT RAISE(ABORT, 'effective_severity cannot exceed severity'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_slots_no_update
BEFORE UPDATE ON compaction_slots
BEGIN SELECT RAISE(ABORT, 'compaction_slots is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_slots_no_delete
BEFORE DELETE ON compaction_slots
BEGIN SELECT RAISE(ABORT, 'compaction_slots is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_terms_no_update
BEFORE UPDATE ON compaction_terms
BEGIN SELECT RAISE(ABORT, 'compaction_terms is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_terms_no_delete
BEFORE DELETE ON compaction_terms
BEGIN SELECT RAISE(ABORT, 'compaction_terms is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_policies_no_update
BEFORE UPDATE ON compaction_policies
BEGIN SELECT RAISE(ABORT, 'compaction_policies is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_policies_no_delete
BEFORE DELETE ON compaction_policies
BEGIN SELECT RAISE(ABORT, 'compaction_policies is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_overrides_no_update
BEFORE UPDATE ON compaction_overrides
BEGIN SELECT RAISE(ABORT, 'compaction_overrides is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_overrides_no_delete
BEFORE DELETE ON compaction_overrides
BEGIN SELECT RAISE(ABORT, 'compaction_overrides is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
BEFORE UPDATE ON meta
WHEN NEW.key NOT IN ('chain_len', 'tool_version', 'updated_at')
BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
BEFORE INSERT ON meta
WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len','db_identity','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_sessions_no_delete
BEFORE DELETE ON compaction_sessions
BEGIN SELECT RAISE(ABORT, 'compaction_sessions is append-only'); END""",
    """CREATE VIEW IF NOT EXISTS v_latest_runs AS
SELECT r.*, s.effective_window
FROM compaction_runs r
JOIN compaction_sessions s USING (session_id)
WHERE r.seq = (SELECT MAX(seq) FROM compaction_runs x WHERE x.session_id = r.session_id)""",
    """CREATE VIEW IF NOT EXISTS v_blocked_runs AS
SELECT run_id, session_id, seq, consecutive, created_at, codes_json
FROM compaction_runs
WHERE verdict = 'BLOCKED' AND integrity_blocked = 0""",
    """CREATE VIEW IF NOT EXISTS v_waived AS
SELECT o.run_id, o.code, o.by, o.reason, o.at, f.severity
FROM compaction_overrides o
JOIN compaction_findings f ON f.run_id = o.run_id AND f.finding_id = o.finding_id""",
)

TRIGGER_NAMES = tuple(
    f"trg_{name}" for name in (
        "audit_no_update", "audit_no_delete", "runs_no_update", "runs_no_delete",
        "findings_no_update", "findings_no_delete", "findings_effective_guard",
        "slots_no_update", "slots_no_delete", "terms_no_update", "terms_no_delete",
        "policies_no_update", "policies_no_delete", "overrides_no_update",
        "overrides_no_delete", "meta_no_delete", "meta_update_guard",
        "meta_insert_guard", "sessions_no_delete"))

TABLE_NAMES = ("meta", "compaction_policies", "compaction_sessions", "compaction_runs",
               "compaction_slots", "compaction_terms", "compaction_findings",
               "compaction_overrides", "audit_events")
VIEW_NAMES = ("v_latest_runs", "v_blocked_runs", "v_waived")

_META_KEYS = ("schema_version", "engine", "tool_version", "created_at", "chain_len",
              "db_identity", "policy_default_sha")


# --------------------------------------------------------------------------
# 결과·행 레코드
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DbIdentity:
    kind: str
    path: Path
    application_id: int | None = None
    user_version: int | None = None
    schema_version: int | None = None
    chain_len: int | None = None
    journal_mode: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class InitResult:
    db_path: Path
    created: bool
    schema_version: int
    root: Path
    policy_sha256: str | None = None
    chain_len: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    checked: int
    total: int
    head: str
    partial: bool = False
    first_bad_seq: int | None = None
    reason: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: int
    session_id: str
    seq: int
    consecutive: int
    created_at: str
    source_sha256: str
    summary_sha256: str
    prev_summary_sha256: str | None
    ratio: float | None
    verdict: Verdict
    exit_code: int
    codes: tuple[str, ...]
    block_count: int
    warn_count: int
    waived_count: int
    slot_found: int
    unevidenced_ratio: float
    carry_ratio: float | None
    policy_sha256: str
    is_estimate: bool
    source_tokens: int | None = None
    summary_tokens: int | None = None
    lines_total: int = 0
    lines_unevidenced: int = 0
    info_count: int = 0
    integrity_blocked: bool = False
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "session_id": self.session_id, "seq": self.seq,
            "consecutive": self.consecutive, "created_at": self.created_at,
            "verdict": str(self.verdict), "exit_code": self.exit_code,
            "codes": list(self.codes), "block_count": self.block_count,
            "warn_count": self.warn_count, "waived_count": self.waived_count,
            "slot_found": self.slot_found,
            "unevidenced_ratio": round(self.unevidenced_ratio, 6),
            "carry_ratio": None if self.carry_ratio is None else round(self.carry_ratio, 6),
            "ratio": None if self.ratio is None else round(self.ratio, 6),
            "policy_sha256": self.policy_sha256, "is_estimate": self.is_estimate,
            "source_sha256": self.source_sha256, "summary_sha256": self.summary_sha256,
            "prev_summary_sha256": self.prev_summary_sha256,
            "source_tokens": self.source_tokens, "summary_tokens": self.summary_tokens,
            "lines_total": self.lines_total, "lines_unevidenced": self.lines_unevidenced,
            "info_count": self.info_count,
            "integrity_blocked": self.integrity_blocked,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class SessionRow:
    session_id: str
    parent_session_id: str | None
    root: str
    harness: str | None
    model: str | None
    effective_window: int | None
    started_at: str
    ended_at: str | None
    note: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class FindingRow:
    run_id: int
    finding_id: str
    code: str
    severity: str
    sub_code: str
    slot: str | None
    line_no: int | None
    term_kind: str | None
    term_value: str | None
    detail: str
    evidence_ref: str | None
    policy_key: str
    waived: int
    created_at: str
    effective_severity: str = ""


@dataclass(frozen=True, slots=True)
class SlotRow:
    run_id: int
    slot: str
    line_no: int
    kind: str
    text: str
    text_stored: int
    text_sha256: str
    evidence: str
    evidence_ref: str | None


@dataclass(frozen=True, slots=True)
class ExportResult:
    path: Path | None
    records: int
    sha256: str
    schema: str
    for_target: str
    text: str = ""


@dataclass(frozen=True, slots=True)
class SlotRecord:
    slot: Slot
    line_no: int
    kind: str
    text: str
    text_stored: bool
    text_sha256: str
    evidence: Evidence = Evidence.NONE
    evidence_ref: str | None = None


@dataclass(frozen=True, slots=True)
class TermRecord:
    origin: str
    kind: TermKind
    value: str
    raw: str
    occurrences: int = 1
    protected: bool = False


@dataclass(frozen=True, slots=True)
class OverrideRecord:
    finding_id: str
    code: str
    sub_code: str
    slot: Slot | None
    line_no: int | None
    term_kind: TermKind | None
    term_value: str | None
    original: str
    by: str
    reason: str
    at: str


@dataclass(frozen=True, slots=True)
class RecordResult:
    run_id: int | None
    unchanged: bool
    recorded: bool
    verdict: Verdict
    exit_code: int
    chain_head: str
    audit_seq: int
    warnings: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# 경로·연결
# --------------------------------------------------------------------------
def resolve_db_path(db: Path | str | None, root: Path) -> Path:
    raw = str(db) if db else os.environ.get("COMPACTION_GATE_DB") or DEFAULT_DB_REL
    if raw in (":memory:",) or raw.startswith("file:"):
        raise StoreError("--db 에 :memory: 나 file: URI 는 쓸 수 없습니다", code="CG-S002")
    if "?" in raw or "#" in raw:
        raise StoreError("--db 경로에 '?' 나 '#' 를 쓸 수 없습니다", code="CG-S002")
    if raw.startswith("\\\\") or re.match(r"^[A-Za-z]:[^\\/]", raw):
        raise StoreError("UNC·드라이브 상대 경로는 허용하지 않습니다", code="CG-S002")
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = Path(root) / p
    p = Path(os.path.abspath(str(p)))
    if p.exists() and p.is_dir():
        raise StoreError(f"DB 경로가 디렉터리입니다: {p}", code="CG-S001")
    if p.exists() and is_reparse_point(p):
        raise StoreError(f"DB 가 링크/reparse point 입니다: {p}", code="CG-S005",
                         exit_code=1)
    parent = p.parent
    if parent.exists() and is_reparse_point(parent):
        raise StoreError(f"DB 부모 디렉터리가 링크입니다: {parent}", code="CG-S005",
                         exit_code=1)
    try:
        return Path(os.path.realpath(p))
    except OSError as exc:
        raise StoreError(f"DB 경로를 해석할 수 없습니다: {raw}", code="CG-S002",
                         hint=str(exc)) from exc


def is_reparse_point(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
    except OSError:
        return True
    if os.name == "nt":
        try:
            st = os.lstat(path)
        except OSError:
            return False
        return bool(getattr(st, "st_file_attributes", 0) &
                    getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    return False


def _retry_os(fn, *, attempts: int = BUSY_RETRIES):
    delays = BUSY_BACKOFF_MS
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except (PermissionError, OSError) as exc:
            code = getattr(exc, "errno", None)
            if code not in (13, 16, 1, None):
                raise
            last = exc
            if attempt + 1 < attempts:
                time.sleep(delays[min(attempt, len(delays) - 1)] / 1000.0)
    raise last if last else OSError("retry failed")


@contextmanager
def connect(db: Path | str, *, mode: str = "rw", timeout_ms: int = BUSY_TIMEOUT_MS,
            attempts: int = BUSY_RETRIES) -> Iterator[sqlite3.Connection]:
    """단일 진입점. **반환 시 항상 close**한다. URI는 `as_uri()`로 만든다(V04)."""
    p = Path(db)
    raw = str(p)
    if raw in (":memory:",) or raw.startswith("file:"):
        raise StoreError("DB 경로는 일반 경로여야 합니다", code="CG-S002")
    if "?" in raw or "#" in raw:
        raise StoreError("DB 경로에 '?' 나 '#' 를 쓸 수 없습니다", code="CG-S002")
    if not p.is_absolute():
        raise StoreError("DB 경로는 절대경로여야 합니다", code="CG-S002")
    if mode == "rw":
        try:
            _retry_os(lambda: p.parent.mkdir(parents=True, exist_ok=True))
        except OSError as exc:
            raise StoreError(f"DB 디렉터리를 만들 수 없습니다: {p.parent}", code="CG-S001",
                             hint=str(exc)) from exc
    uri = p.as_uri() + ("?mode=ro" if mode == "ro" else "?mode=rwc")
    con: sqlite3.Connection | None = None
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                                  isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys = ON")
            con.execute(f"PRAGMA busy_timeout = {int(timeout_ms)}")
            if mode == "ro":
                con.execute("PRAGMA query_only = ON")
            else:
                con.execute("PRAGMA synchronous = FULL")
            break
        except sqlite3.OperationalError as exc:
            last = exc
            if con is not None:
                con.close()
                con = None
            message = str(exc).lower()
            if "unable to open" in message or "no such table" in message:
                raise LedgerError(f"원장을 열 수 없습니다: {p}", code="CG-L001",
                                  hint=str(exc)) from exc
            if "locked" in message and attempt + 1 < attempts:
                time.sleep(BUSY_BACKOFF_MS[min(attempt, len(BUSY_BACKOFF_MS) - 1)] / 1000.0)
                continue
            raise LedgerError(f"원장을 열 수 없습니다: {p}", code="CG-L004",
                              hint=str(exc)) from exc
        except sqlite3.Error as exc:
            raise LedgerError(f"SQLite 오류: {exc}", code="CG-L005") from exc
    if con is None:
        raise LedgerError(f"원장을 열 수 없습니다: {p}", code="CG-L004",
                          hint=str(last) if last else "")
    try:
        yield con
    finally:
        con.close()


# 공개 별칭
open_ledger = connect


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    if con.in_transaction:
        raise InternalError("트랜잭션 중첩은 지원하지 않습니다", code="CG-X001")
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        con.execute("COMMIT")


def checkpoint(con: sqlite3.Connection) -> str:
    try:
        row = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.Error:
        return "skipped"
    if row is None:
        return "skipped"
    busy = row[0] if not isinstance(row, sqlite3.Row) else row["busy"]
    return "ok" if not busy else "busy"


def _identify_at(p: Path) -> DbIdentity:
    if not p.exists():
        return DbIdentity(kind="missing", path=p)
    try:
        if p.stat().st_size == 0:
            return DbIdentity(kind="empty", path=p)
    except OSError as exc:
        return DbIdentity(kind="corrupt", path=p, detail=str(exc))
    con = None
    try:
        uri = p.as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000.0,
                              isolation_level=None)
        con.row_factory = sqlite3.Row
        app_id = con.execute("PRAGMA application_id").fetchone()[0]
        user_version = con.execute("PRAGMA user_version").fetchone()[0]
        try:
            journal = con.execute("PRAGMA journal_mode").fetchone()[0]
        except sqlite3.Error:
            journal = None
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        if not tables:
            return DbIdentity(kind="empty", path=p, application_id=app_id,
                              user_version=user_version, journal_mode=journal)
        if app_id != APPLICATION_ID:
            return DbIdentity(kind="not_ours", path=p, application_id=app_id,
                              user_version=user_version, journal_mode=journal)
        if user_version > SCHEMA_VERSION:
            return DbIdentity(kind="future", path=p, application_id=app_id,
                              user_version=user_version, journal_mode=journal)
        schema_version = None
        chain_len = None
        try:
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            schema_version = int(row[0]) if row else None
            row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
            chain_len = int(row[0]) if row else None
        except (sqlite3.Error, TypeError, ValueError):
            pass
        if schema_version is not None and schema_version > SCHEMA_VERSION:
            return DbIdentity(kind="future", path=p, application_id=app_id,
                              user_version=user_version, schema_version=schema_version,
                              chain_len=chain_len, journal_mode=journal)
        return DbIdentity(kind="ours", path=p, application_id=app_id,
                          user_version=user_version, schema_version=schema_version,
                          chain_len=chain_len, journal_mode=journal)
    except sqlite3.DatabaseError as exc:
        return DbIdentity(kind="corrupt", path=p, detail=str(exc))
    except sqlite3.Error as exc:
        return DbIdentity(kind="corrupt", path=p, detail=str(exc))
    finally:
        if con is not None:
            con.close()


def identify(db: Path | str) -> DbIdentity:
    return _identify_at(Path(db))


def ensure_schema(con: sqlite3.Connection) -> None:
    user_version = con.execute("PRAGMA user_version").fetchone()[0]
    if user_version > SCHEMA_VERSION:
        raise LedgerError(f"원장 스키마가 미래 버전입니다({user_version})", code="CG-L003")
    try:
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and int(row[0]) > SCHEMA_VERSION:
        raise LedgerError(f"원장 스키마가 미래 버전입니다({row[0]})", code="CG-L003")


# --------------------------------------------------------------------------
# 해시 체인 (§4.5)
# --------------------------------------------------------------------------
def chain_preimage(seq: int, at: str, kind: str, run_id: int | None, subject: str,
                   detail: Mapping[str, Any], prev_hash: str,
                   *, chain_version: str = CHAIN_VERSION) -> bytes:
    detail_sha = hashlib.sha256(canonical_json(dict(detail)).encode("utf-8")).hexdigest()
    values = [chain_version, str(seq), at, kind,
              "-" if run_id is None else str(run_id), subject, detail_sha, prev_hash]
    return b"\n".join(
        f"{len(v.encode('utf-8'))}:{v}".encode("utf-8") for v in values)


def entry_hash(seq: int, at: str, kind: str, run_id: int | None, subject: str,
               detail: Mapping[str, Any], prev_hash: str) -> str:
    return hashlib.sha256(chain_preimage(seq, at, kind, run_id, subject, detail,
                                         prev_hash)).hexdigest()


def head(db: Path | str) -> tuple[str | None, int]:
    p = Path(db)
    if not p.exists():
        return None, 0
    try:
        with connect(p, mode="ro") as con:
            row = con.execute(
                "SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            if row is None:
                return None, 0
            return row["entry_hash"], int(row["seq"])
    except (LedgerError, sqlite3.Error):
        return None, 0


# --------------------------------------------------------------------------
# 초기화
# --------------------------------------------------------------------------
def initialize(db: Path | str, *, root: Path, policy: Policy | None = None,
               now: str | None = None) -> InitResult:
    p = Path(db)
    warnings: list[str] = []
    ident = identify(p)
    if ident.kind == "ours":
        return InitResult(db_path=p, created=False, schema_version=SCHEMA_VERSION,
                          root=Path(root), chain_len=ident.chain_len or 0)
    if ident.kind in ("future",):
        raise LedgerError("원장 스키마가 미래 버전입니다", code="CG-L003")
    if ident.kind == "not_ours":
        raise LedgerError("이 파일은 compaction-gate 원장이 아닙니다", code="CG-L002")
    if ident.kind == "corrupt":
        raise LedgerError("원장 파일이 손상되었습니다", code="CG-L005",
                          hint=ident.detail)
    created_dir = False
    try:
        if not p.parent.exists():
            _retry_os(lambda: p.parent.mkdir(parents=True, exist_ok=True))
            created_dir = True
            try:
                os.chmod(p.parent, 0o700)
            except OSError:
                warnings.append("chmod_failed")
    except OSError as exc:
        raise StoreError(f"원장 디렉터리를 만들 수 없습니다: {p.parent}", code="CG-S001",
                         hint=str(exc)) from exc
    at = now or _now()
    with connect(p, mode="rw") as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = FULL")
        con.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        try:
            os.chmod(p, 0o600)
        except OSError:
            warnings.append("chmod_failed")
        with transaction(con):
            ensure_schema(con)
            for statement in CORE_STATEMENTS:
                con.execute(statement)
            rows = {
                "schema_version": str(SCHEMA_VERSION),
                "engine": ENGINE,
                "tool_version": TOOL_VERSION,
                "created_at": at,
                "chain_len": "0",
            }
            try:
                st = p.stat()
                if st.st_ino:
                    rows["db_identity"] = f"{st.st_dev}:{st.st_ino}"
            except OSError:
                pass
            if policy is not None:
                rows["policy_default_sha"] = policy.sha256
            for key, value in rows.items():
                con.execute(
                    "INSERT OR REPLACE INTO meta(key, value, updated_at) VALUES (?,?,?)",
                    (key, value, at))
            policy_id = None
            if policy is not None:
                policy_id = ensure_policy(con, policy, at=at)
            append_audit(con, kind="init", run_id=None, subject="init",
                         detail={"schema_version": SCHEMA_VERSION,
                                 "tool_version": TOOL_VERSION,
                                 "policy_sha256": policy.sha256 if policy else None},
                         at=at, actor="local")
            if policy is not None and policy_id:
                append_audit(con, kind="policy", run_id=None,
                             subject=policy_id, detail={"sha256": policy.sha256},
                             at=at, actor="local")
        try:
            checkpoint(con)
        except sqlite3.Error:
            warnings.append("checkpoint_busy")
        chain_len = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    return InitResult(db_path=p, created=True, schema_version=SCHEMA_VERSION,
                      root=Path(root), policy_sha256=policy.sha256 if policy else None,
                      chain_len=int(chain_len), warnings=tuple(warnings))


def _now() -> str:
    from .models import now_iso
    return now_iso()


def append_audit(con: sqlite3.Connection, *, kind: str, run_id: int | None,
                 subject: str, detail: Mapping[str, Any], at: str, actor: str
                 ) -> tuple[int, str]:
    if not con.in_transaction:
        raise InternalError("append_audit 은 트랜잭션 안에서만 호출할 수 있습니다",
                            code="CG-X001")
    row = con.execute("SELECT seq, entry_hash FROM audit_events "
                      "ORDER BY seq DESC LIMIT 1").fetchone()
    prev = row["entry_hash"] if row else GENESIS_HASH
    seq = (int(row["seq"]) + 1) if row else 1
    digest = entry_hash(seq, at, kind, run_id, subject, dict(detail), prev)
    con.execute(
        "INSERT INTO audit_events(seq, at, kind, run_id, subject, detail_json,"
        " chain_version, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?)",
        (seq, at, kind, run_id, subject, canonical_json(dict(detail)), CHAIN_VERSION,
         prev, digest))
    con.execute("UPDATE meta SET value=?, updated_at=? WHERE key='chain_len'",
                (str(seq), at))
    return seq, digest


def ensure_policy(con: sqlite3.Connection, policy: Policy, *, at: str) -> str:
    policy_id = f"{policy.name}@{policy.sha256[:16]}"
    row = con.execute("SELECT policy_id, json FROM compaction_policies "
                      "WHERE sha256=? AND name=?", (policy.sha256, policy.name)).fetchone()
    body = canonical_json(policy.raw)
    if row is not None:
        if canonical_json(json.loads(row["json"])) != canonical_json(json.loads(body)):
            raise LedgerError("같은 정책 해시에 다른 내용이 있습니다", code="CG-L014")
        return row["policy_id"]
    con.execute(
        "INSERT INTO compaction_policies(policy_id, name, sha256, source, json, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (policy_id, policy.name, policy.sha256, policy.source, body, at))
    return policy_id


def ensure_session(con: sqlite3.Connection, *, session_id: str, parent_id: str | None,
                   root: str, harness: str | None = None, model: str | None = None,
                   effective_window: int | None = None, at: str | None = None) -> str:
    row = con.execute("SELECT * FROM compaction_sessions WHERE session_id=?",
                      (session_id,)).fetchone()
    if row is not None:
        if (row["parent_session_id"] or None) != (parent_id or None) or \
                str(row["root"]) != str(root):
            raise LedgerError("같은 session_id 에 다른 parent/root 가 있습니다",
                              code="CG-L013")
        return session_id
    if parent_id is not None:
        parent = con.execute("SELECT session_id FROM compaction_sessions "
                             "WHERE session_id=?", (parent_id,)).fetchone()
        if parent is None:
            raise LedgerError(f"부모 세션이 없습니다: {parent_id}", code="CG-L013")
    stamp = at or _now()
    con.execute(
        "INSERT INTO compaction_sessions(session_id, parent_session_id, root, harness,"
        " model, effective_window, started_at, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (session_id, parent_id, root, harness, model, effective_window, stamp, stamp))
    return session_id


def lineage(con: sqlite3.Connection, session_id: str, *,
            depth: int = MAX_SESSION_DEPTH) -> tuple[SessionRow, ...]:
    out: list[SessionRow] = []
    current: str | None = session_id
    seen: set[str] = set()
    while current and len(out) < depth and current not in seen:
        seen.add(current)
        row = con.execute("SELECT * FROM compaction_sessions WHERE session_id=?",
                          (current,)).fetchone()
        if row is None:
            break
        out.append(SessionRow(session_id=row["session_id"],
                              parent_session_id=row["parent_session_id"],
                              root=row["root"], harness=row["harness"],
                              model=row["model"],
                              effective_window=row["effective_window"],
                              started_at=row["started_at"], ended_at=row["ended_at"],
                              note=row["note"], created_at=row["created_at"]))
        current = row["parent_session_id"]
    return tuple(out)


def last_run(con: sqlite3.Connection, session_id: str) -> RunRow | None:
    row = con.execute("SELECT * FROM compaction_runs WHERE session_id=? "
                      "ORDER BY seq DESC LIMIT 1", (session_id,)).fetchone()
    return _run_row(row) if row else None


def find_run_by_seq(con: sqlite3.Connection, session_id: str, seq: int) -> RunRow | None:
    row = con.execute("SELECT * FROM compaction_runs WHERE session_id=? AND seq=?",
                      (session_id, seq)).fetchone()
    return _run_row(row) if row else None


def compute_consecutive(prev_run: RunRow | None, parent_last: RunRow | None) -> int:
    base = prev_run or parent_last
    return 1 if base is None else base.consecutive + 1


def _run_row(row: sqlite3.Row) -> RunRow:
    try:
        codes = tuple(json.loads(row["codes_json"]))
    except (TypeError, ValueError):
        codes = ()
    try:
        warnings = tuple(json.loads(row["warnings_json"]))
    except (TypeError, ValueError):
        warnings = ()
    return RunRow(
        run_id=int(row["run_id"]), session_id=row["session_id"], seq=int(row["seq"]),
        consecutive=int(row["consecutive"]), created_at=row["created_at"],
        source_sha256=row["source_sha256"], summary_sha256=row["summary_sha256"],
        prev_summary_sha256=row["prev_summary_sha256"],
        ratio=row["ratio"], verdict=Verdict(row["verdict"]),
        exit_code=int(row["exit_code"]), codes=codes,
        block_count=int(row["block_count"]), warn_count=int(row["warn_count"]),
        waived_count=int(row["waived_count"]), slot_found=int(row["slot_found"]),
        unevidenced_ratio=float(row["unevidenced_ratio"]),
        carry_ratio=row["carry_ratio"], policy_sha256=row["policy_sha256"],
        is_estimate=bool(row["is_estimate"]),
        source_tokens=row["source_tokens"], summary_tokens=row["summary_tokens"],
        lines_total=int(row["lines_total"]),
        lines_unevidenced=int(row["lines_unevidenced"]),
        info_count=int(row["info_count"]),
        integrity_blocked=bool(row["integrity_blocked"]),
        warnings=warnings)


# --------------------------------------------------------------------------
# 루프 문맥
# --------------------------------------------------------------------------
def loop_context(db: Path | str, *, session_id: str, seq: int,
                 prev_summary_sha256: str | None = None, prev_decisions: int = 0,
                 parent_id: str | None = None, tail: int = 200,
                 parent_known: bool = True, seq_contiguous: bool = True,
                 chain_ok: bool = True, dry_run: bool = False) -> LoopContext:
    p = Path(db)
    ident = identify(p)
    if ident.kind == "missing" or ident.kind == "empty":
        return LoopContext(session_id=session_id, seq=seq, consecutive=1,
                           lineage_depth=0, chain_ok=True, ledger_missing=True,
                           effective_window=None,
                           prev_summary_sha256=prev_summary_sha256)
    if ident.kind in ("not_ours", "future", "corrupt"):
        if ident.kind == "not_ours":
            raise LedgerError("이 파일은 compaction-gate 원장이 아닙니다", code="CG-L002")
        if ident.kind == "future":
            raise LedgerError("원장 스키마가 미래 버전입니다", code="CG-L003")
        raise LedgerError("원장 파일이 손상되었습니다", code="CG-L005",
                          hint=ident.detail)
    with connect(p, mode="ro") as con:
        session = con.execute("SELECT * FROM compaction_sessions WHERE session_id=?",
                              (session_id,)).fetchone()
        depth = 1 if session is not None else 0
        consecutive = 1
        prev_run: RunRow | None = None
        parent_last: RunRow | None = None
        recorded = find_run_by_seq(con, session_id, seq)
        if session is not None:
            if seq > 1:
                prev_run = find_run_by_seq(con, session_id, seq - 1)
                if prev_run is None:
                    seq_contiguous = False
            if parent_id is not None:
                prow = con.execute("SELECT * FROM compaction_runs WHERE session_id=? "
                                   "ORDER BY seq DESC LIMIT 1", (parent_id,)).fetchone()
                parent_last = _run_row(prow) if prow else None
            consecutive = compute_consecutive(prev_run, parent_last)
            depth = len(lineage(con, session_id))
        prev_text: str | None = None
        prev_present = False
        if seq > 1:
            prev_text, prev_present = _slots_text(con, session_id, seq - 1)
        effective_window = session["effective_window"] if session is not None else None
    if tail > 0:
        try:
            result = verify_tail(p, n=tail)
            chain_ok = result.ok
        except LedgerError:
            chain_ok = False
    return LoopContext(
        session_id=session_id, seq=seq, consecutive=consecutive,
        lineage_depth=depth,
        prev_summary_sha256=prev_run.summary_sha256 if prev_run else prev_summary_sha256,
        prev_decisions=prev_decisions,
        recorded_summary_sha256=recorded.summary_sha256 if recorded else None,
        recorded_source_sha256=recorded.source_sha256 if recorded else None,
        recorded_prev_sha256=recorded.prev_summary_sha256 if recorded else None,
        recorded_run_id=recorded.run_id if recorded else None,
        recorded_verdict=str(recorded.verdict) if recorded else None,
        parent_known=parent_known, seq_contiguous=seq_contiguous, chain_ok=chain_ok,
        ledger_missing=False, effective_window=effective_window,
        recorded=False, prev_text=prev_text,
        prev_slots_present=prev_present)


def _slots_text(con: sqlite3.Connection, session_id: str, seq: int
                ) -> tuple[str | None, bool]:
    row = con.execute("SELECT run_id FROM compaction_runs WHERE session_id=? AND seq=?",
                      (session_id, seq)).fetchone()
    if row is None:
        return None, False
    out: dict[str, list[str]] = {}
    for slot_row in con.execute(
            "SELECT slot, line_no, text, text_stored FROM compaction_slots "
            "WHERE run_id=? AND kind='item' ORDER BY slot, line_no", (row["run_id"],)):
        if not slot_row["text_stored"]:
            return None, True
        out.setdefault(slot_row["slot"], []).append(slot_row["text"])
    if not out:
        return None, False
    chunks = []
    for name in SLOT_ORDER:
        if name in out:
            chunks.append(f"[{name}]")
            chunks.extend(f"- {t}" for t in out[name])
    return "\n".join(chunks), True


# --------------------------------------------------------------------------
# 기록
# --------------------------------------------------------------------------
class _SeqRace(Exception):
    """같은 (session, seq)가 동시에 INSERT 되었다(재시도로 수렴시킨다)."""


def record_run(db: Path | str, *, report: Report, policy: Policy, session_id: str,
               seq: int, parent_id: str | None, root: Path, source: SourceMeta,
               summary: SummaryMeta, prev_sha: str | None, prev_decisions: int,
               slots: Sequence[SlotRecord], terms: Sequence[TermRecord],
               overrides: Sequence[OverrideRecord], args: Mapping[str, Any],
               elapsed_ms: int, dry_run: bool = False) -> RecordResult:
    """INSERT 경쟁(UNIQUE 위반)은 **한 번 재시도**해 unchanged/seq_conflict로 수렴시킨다(§4.4 3)."""
    for attempt in range(2):
        try:
            return _record_once(
                db, report=report, policy=policy, session_id=session_id, seq=seq,
                parent_id=parent_id, root=root, source=source, summary=summary,
                prev_sha=prev_sha, prev_decisions=prev_decisions, slots=slots,
                terms=terms, overrides=overrides, args=args,
                elapsed_ms=elapsed_ms, dry_run=dry_run)
        except _SeqRace as exc:
            if attempt:
                raise LedgerError(
                    "같은 (session, seq) 기록이 동시에 진행되었습니다 — 다시 실행하세요",
                    code="CG-L012") from exc
    raise LedgerError("같은 (session, seq) 기록 경쟁을 해소하지 못했습니다", code="CG-L012")


def _record_once(db: Path | str, *, report: Report, policy: Policy, session_id: str,
                 seq: int, parent_id: str | None, root: Path, source: SourceMeta,
                 summary: SummaryMeta, prev_sha: str | None, prev_decisions: int,
                 slots: Sequence[SlotRecord], terms: Sequence[TermRecord],
                 overrides: Sequence[OverrideRecord], args: Mapping[str, Any],
                 elapsed_ms: int, dry_run: bool = False) -> RecordResult:
    p = Path(db)
    if dry_run:
        return RecordResult(run_id=None, unchanged=False, recorded=False,
                            verdict=report.verdict, exit_code=report.exit_code,
                            chain_head="", audit_seq=0,
                            warnings=("dry_run",))
    at = _now()
    root_str = str(Path(root))
    body_args = canonical_json(dict(args))
    with connect(p, mode="rw") as con:
        # 사전 조회(트랜잭션 밖, 읽기만): 같은 입력이면 멱등 재생
        existing = None
        try:
            existing = find_run_by_seq(con, session_id, seq)
        except sqlite3.Error:
            existing = None
        if existing is not None:
            same = (existing.summary_sha256 == summary.sha256 and
                    existing.source_sha256 == source.sha256 and
                    (existing.prev_summary_sha256 or None) == (prev_sha or None))
            if same:
                with transaction(con):
                    audit_seq, digest = append_audit(
                        con, kind="unchanged", run_id=existing.run_id,
                        subject=f"{session_id}#{seq}",
                        detail={"run_id": existing.run_id}, at=at, actor="local")
                try:
                    checkpoint(con)
                except sqlite3.Error:
                    pass
                return RecordResult(run_id=existing.run_id, unchanged=True,
                                    recorded=False, verdict=existing.verdict,
                                    exit_code=existing.exit_code, chain_head=digest,
                                    audit_seq=audit_seq, warnings=("unchanged",))
            with transaction(con):
                audit_seq, digest = append_audit(
                    con, kind="check", run_id=None, subject="seq_conflict",
                    detail={"session_id": session_id, "seq": seq,
                            "existing_run_id": existing.run_id,
                            "existing_summary_sha256": existing.summary_sha256,
                            "new_summary_sha256": summary.sha256}, at=at,
                    actor="local")
            try:
                checkpoint(con)
            except sqlite3.Error:
                pass
            return RecordResult(run_id=None, unchanged=False, recorded=False,
                                verdict=Verdict.BLOCKED, exit_code=20,
                                chain_head=digest, audit_seq=audit_seq,
                                warnings=("seq_conflict",))

        if parent_id is not None:
            prow = con.execute("SELECT session_id FROM compaction_sessions "
                               "WHERE session_id=?", (parent_id,)).fetchone()
            if prow is None:
                with transaction(con):
                    audit_seq, digest = append_audit(
                        con, kind="check", run_id=None, subject="parent_unknown",
                        detail={"session_id": session_id, "parent": parent_id},
                        at=at, actor="local")
                return RecordResult(run_id=None, unchanged=False, recorded=False,
                                    verdict=Verdict.BLOCKED, exit_code=20,
                                    chain_head=digest, audit_seq=audit_seq,
                                    warnings=("parent_unknown",))
        prev_run = None
        if seq > 1:
            prow = con.execute("SELECT * FROM compaction_runs WHERE session_id=? AND seq=?",
                               (session_id, seq - 1)).fetchone()
            prev_run = _run_row(prow) if prow else None
        parent_last = None
        if parent_id is not None:
            prow = con.execute("SELECT * FROM compaction_runs WHERE session_id=? "
                               "ORDER BY seq DESC LIMIT 1", (parent_id,)).fetchone()
            parent_last = _run_row(prow) if prow else None
        consecutive = compute_consecutive(prev_run, parent_last)

        with transaction(con):
            policy_id = ensure_policy(con, policy, at=at)
            ensure_session(con, session_id=session_id, parent_id=parent_id,
                           root=root_str, at=at)
            counts = report.counts
            try:
                cur = con.execute(
                    "INSERT INTO compaction_runs(session_id, seq, consecutive, created_at,"
                    " source_path, source_sha256, source_chars, source_tokens,"
                    " source_truncated, summary_path, summary_sha256, summary_chars,"
                    " summary_tokens, prev_summary_sha256, prev_run_id, ratio, is_estimate,"
                    " policy_id, policy_sha256, verdict, exit_code, codes_json,"
                    " block_count, warn_count, info_count, waived_count, slot_found,"
                    " slot_required, lines_total, lines_unevidenced, unevidenced_ratio,"
                    " carry_ratio, tool_version, schema_version, elapsed_ms, args_json,"
                    " warnings_json, integrity_blocked)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (session_id, seq, consecutive, at, source.path, source.sha256,
                     source.chars, report.tokens_before,
                     1 if source.truncated else 0, summary.path, summary.sha256,
                     summary.chars, report.tokens_after, prev_sha,
                     prev_run.run_id if prev_run else None, report.ratio,
                     1 if report.is_estimate else 0, policy_id, policy.sha256,
                     str(report.verdict), report.exit_code,
                     canonical_json(list(report.codes)),
                     int(counts.get("block", 0)), int(counts.get("warn", 0)),
                     int(counts.get("info", 0)), int(counts.get("waived", 0)),
                     len(report.slots_found), len(policy.slots.required),
                     report.lines_total, report.lines_unevidenced,
                     float(report.unevidenced_ratio), report.carry_ratio,
                     TOOL_VERSION, SCHEMA_VERSION, max(0, int(elapsed_ms)), body_args,
                     canonical_json(list(report.warnings)),
                     1 if report.integrity_blocked else 0))
            except sqlite3.IntegrityError as exc:
                # 다른 프로세스가 같은 (session, seq)를 먼저 커밋했다. 트랜잭션은 롤백되고,
                # 호출자(record_run)가 한 번 더 시도해 재조회로 수렴시킨다(§4.4 3).
                raise _SeqRace() from exc
            run_id = int(cur.lastrowid)
            for record in slots:
                stored = bool(record.text_stored) and policy.privacy.store_text
                con.execute(
                    "INSERT OR REPLACE INTO compaction_slots(run_id, slot, line_no, kind,"
                    " text, text_stored, text_sha256, evidence, evidence_ref)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (run_id, str(record.slot), record.line_no, record.kind,
                     record.text if stored else "", 1 if stored else 0,
                     record.text_sha256, str(record.evidence), record.evidence_ref))
            for term in terms:
                con.execute(
                    "INSERT OR REPLACE INTO compaction_terms(run_id, origin, kind, value,"
                    " raw, occurrences, protected) VALUES (?,?,?,?,?,?,?)",
                    (run_id, term.origin, str(term.kind), term.value[:1024],
                     term.raw[:1024], max(1, term.occurrences),
                     1 if term.protected else 0))
            for finding in report.findings:
                con.execute(
                    "INSERT OR REPLACE INTO compaction_findings(run_id, finding_id, code,"
                    " severity, effective_severity, waived, sub_code, slot, line_no,"
                    " term_kind, term_value, detail, evidence_ref, policy_key, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, finding.finding_id, finding.code, str(finding.severity),
                     str(finding.effective), 1 if finding.waived else 0,
                     finding.sub_code[:32],
                     str(finding.slot) if finding.slot else None, finding.line_no,
                     str(finding.term_kind) if finding.term_kind else None,
                     (finding.term_value or None) and finding.term_value[:1024],
                     finding.detail[:500], finding.evidence_ref or None,
                     finding.policy_key[:80], at))
            for override in overrides:
                con.execute(
                    "INSERT OR REPLACE INTO compaction_overrides(run_id, finding_id, code,"
                    " sub_code, slot, line_no, term_kind, term_value, original, by, reason, at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, override.finding_id, override.code, override.sub_code,
                     str(override.slot) if override.slot else None, override.line_no,
                     str(override.term_kind) if override.term_kind else None,
                     override.term_value, override.original, override.by[:64],
                     override.reason[:500], override.at))
            audit_seq, digest = append_audit(
                con, kind="check", run_id=run_id, subject=f"{session_id}#{seq}",
                detail={"run_id": run_id, "seq": seq, "verdict": str(report.verdict),
                        "codes": list(report.codes),
                        "source_sha256": source.sha256,
                        "summary_sha256": summary.sha256}, at=at, actor="local")
            for override in overrides:
                _seq, digest = append_audit(
                    con, kind="waive", run_id=run_id,
                    subject=f"{override.code}:{override.finding_id}",
                    detail={"code": override.code, "reason": override.reason},
                    at=at, actor=override.by)
        # chain_head는 **마지막 감사 이벤트**의 해시다(waive 이벤트가 뒤에 붙으면 그것이 머리다).
        try:
            checkpoint(con)
        except sqlite3.Error:
            pass
    return RecordResult(run_id=run_id, unchanged=False, recorded=True,
                        verdict=report.verdict, exit_code=report.exit_code,
                        chain_head=digest, audit_seq=audit_seq, warnings=())



# --------------------------------------------------------------------------
# 체인 검증
# --------------------------------------------------------------------------
def verify_tail(db: Path | str, *, n: int) -> ChainResult:
    p = Path(db)
    if n <= 0:
        return ChainResult(ok=True, checked=0, total=0, head=GENESIS_HASH,
                           reason="skipped")
    ident = identify(p)
    if ident.kind in ("missing", "empty"):
        return ChainResult(ok=True, checked=0, total=0, head=GENESIS_HASH,
                           reason="skipped")
    with connect(p, mode="ro") as con:
        total = int(con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])
        meta_row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
        try:
            chain_len = int(meta_row[0]) if meta_row else 0
        except (TypeError, ValueError):
            chain_len = 0
        max_row = con.execute("SELECT MAX(seq) FROM audit_events").fetchone()
        max_seq = int(max_row[0]) if max_row and max_row[0] is not None else 0
        runs = int(con.execute("SELECT COUNT(*) FROM compaction_runs").fetchone()[0])
        rows = con.execute("SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?",
                           (n,)).fetchall()
    return _verify_rows(rows, total=total, chain_len=chain_len, max_seq=max_seq,
                        partial=total > n, tail_only=True, has_runs=runs > 0)


def verify_chain(db: Path | str, *, limit: int = 50_000,
                 expect_head: str | None = None, full: bool = False) -> ChainResult:
    p = Path(db)
    ident = identify(p)
    if ident.kind == "missing":
        raise LedgerError("원장이 없습니다", code="CG-L001")
    if ident.kind == "not_ours":
        raise LedgerError("이 파일은 compaction-gate 원장이 아닙니다", code="CG-L002")
    if ident.kind == "future":
        raise LedgerError("원장 스키마가 미래 버전입니다", code="CG-L003")
    with connect(p, mode="ro") as con:
        total = int(con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])
        meta_row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
        try:
            chain_len = int(meta_row[0]) if meta_row else 0
        except (TypeError, ValueError):
            chain_len = 0
        max_row = con.execute("SELECT MAX(seq) FROM audit_events").fetchone()
        max_seq = int(max_row[0]) if max_row and max_row[0] is not None else 0
        runs = int(con.execute("SELECT COUNT(*) FROM compaction_runs").fetchone()[0])
        if full:
            rows = con.execute("SELECT * FROM audit_events ORDER BY seq").fetchall()
        else:
            rows = con.execute("SELECT * FROM audit_events ORDER BY seq LIMIT ?",
                               (limit,)).fetchall()
        last = con.execute("SELECT seq, entry_hash FROM audit_events "
                           "ORDER BY seq DESC LIMIT 1").fetchone()
    head_hash = last["entry_hash"] if last else GENESIS_HASH
    result = _verify_rows(rows, total=total, chain_len=chain_len, max_seq=max_seq,
                          partial=(not full) and total > len(rows), tail_only=False,
                          has_runs=runs > 0)
    if expect_head and expect_head != head_hash:
        return ChainResult(ok=False, checked=result.checked, total=total,
                           head=head_hash, partial=result.partial,
                           first_bad_seq=None, reason="head_mismatch",
                           detail=f"머리 불일치: 실제 {head_hash[:16]}…")
    if result.ok:
        return ChainResult(ok=True, checked=result.checked, total=total,
                           head=head_hash, partial=result.partial,
                           reason=result.reason)
    return result


def _verify_rows(rows: Sequence[sqlite3.Row], *, total: int, chain_len: int,
                 max_seq: int, partial: bool, tail_only: bool,
                 has_runs: bool = False) -> ChainResult:
    if total == 0 or not rows:
        if chain_len > 0:
            return ChainResult(ok=False, checked=0, total=total, head=GENESIS_HASH,
                               reason="empty_or_truncated",
                               detail=f"meta.chain_len={chain_len} 인데 감사 행이 없습니다")
        if max_seq > 0:
            return ChainResult(ok=False, checked=0, total=total, head=GENESIS_HASH,
                               reason="empty_or_truncated",
                               detail=f"MAX(seq)={max_seq} 인데 감사 행이 없습니다")
        if has_runs:
            # 런이 있는데 감사 행이 0개면 원장을 비우고 chain_len을 0으로 맞춘 것이다.
            return ChainResult(ok=False, checked=0, total=total, head=GENESIS_HASH,
                               reason="empty_or_truncated",
                               detail="compaction_runs 는 있는데 audit_events 가 비었습니다")
        return ChainResult(ok=True, checked=0, total=0, head=GENESIS_HASH)
    # §4.5 ②: meta.chain_len 이 권위는 아니지만 **MAX(seq)와 어긋나면** 원장을 신뢰하지 않는다.
    # (chain_len 만 낮춰 두고 유효한 해시로 행을 덧붙이는 변조를 꼬리 검사에서도 잡는다.)
    if chain_len != max_seq:
        return ChainResult(ok=False, checked=0, total=total, head=GENESIS_HASH,
                           reason="tail_truncated",
                           detail=f"meta.chain_len={chain_len} != MAX(seq)={max_seq}")
    ordered = sorted(rows, key=lambda r: int(r["seq"]))
    expected_prev = None
    if not partial:
        # 전체를 봤다(테일 모드라도 total <= n이면 전부 본 것이다) → seq 1·GENESIS에서 시작해야 한다.
        expected_prev = GENESIS_HASH
    previous_seq = None
    checked = 0
    for row in ordered:
        seq = int(row["seq"])
        if previous_seq is not None and seq != previous_seq + 1:
            return ChainResult(ok=False, checked=checked, total=total,
                               head=ordered[-1]["entry_hash"], partial=partial,
                               first_bad_seq=seq, reason="seq_gap",
                               detail=f"seq {previous_seq} 다음이 {seq}")
        if not partial and previous_seq is None and seq != 1:
            return ChainResult(ok=False, checked=0, total=total,
                               head=ordered[-1]["entry_hash"], partial=partial,
                               first_bad_seq=seq, reason="seq_gap")
        if row["chain_version"] != CHAIN_VERSION:
            return ChainResult(ok=False, checked=checked, total=total,
                               head=ordered[-1]["entry_hash"], partial=partial,
                               first_bad_seq=seq, reason="hash_mismatch",
                               detail="chain_version")
        try:
            detail = json.loads(row["detail_json"])
        except (TypeError, ValueError):
            detail = {}
        recomputed = entry_hash(seq, row["at"], row["kind"], row["run_id"],
                               row["subject"], detail, row["prev_hash"])
        if recomputed != row["entry_hash"]:
            return ChainResult(ok=False, checked=checked, total=total,
                               head=ordered[-1]["entry_hash"], partial=partial,
                               first_bad_seq=seq, reason="hash_mismatch",
                               detail="entry_hash 재계산 불일치")
        if expected_prev is not None and row["prev_hash"] != expected_prev:
            return ChainResult(ok=False, checked=checked, total=total,
                               head=ordered[-1]["entry_hash"], partial=partial,
                               first_bad_seq=seq, reason="prev_mismatch",
                               detail="prev_hash 연결 불일치")
        expected_prev = row["entry_hash"]
        previous_seq = seq
        checked += 1
    return ChainResult(ok=True, checked=checked, total=total,
                       head=ordered[-1]["entry_hash"], partial=partial,
                       reason="partial" if partial else "")


# --------------------------------------------------------------------------
# 조회
# --------------------------------------------------------------------------
def history(db: Path | str, *, session: str | None = None, last: int = 20,
            verdict: Verdict | None = None, code: str | None = None,
            since: str | None = None) -> tuple[RunRow, ...]:
    p = Path(db)
    ident = identify(p)
    if ident.kind == "missing":
        raise LedgerError("원장이 없습니다", code="CG-L001")
    if ident.kind == "empty":
        return ()
    query = ("SELECT * FROM compaction_runs WHERE 1=1")
    params: list[Any] = []
    if session is not None:
        query += " AND session_id = ?"
        params.append(session)
    if verdict is not None:
        query += " AND verdict = ?"
        params.append(str(verdict))
    if since is not None:
        query += " AND created_at >= ?"
        params.append(since)
    if code is not None:
        query += " AND codes_json LIKE ?"
        params.append(f'%"{code}"%')
    query += " ORDER BY created_at DESC, run_id DESC LIMIT ?"
    params.append(int(last))
    with connect(p, mode="ro") as con:
        rows = con.execute(query, tuple(params)).fetchall()
    return tuple(_run_row(r) for r in rows)


def run_detail(db: Path | str, run_id: int
               ) -> tuple[RunRow, tuple[FindingRow, ...], tuple[SlotRow, ...]]:
    with connect(Path(db), mode="ro") as con:
        row = con.execute("SELECT * FROM compaction_runs WHERE run_id=?",
                          (run_id,)).fetchone()
        if row is None:
            raise LedgerError(f"run {run_id} 이 없습니다", code="CG-L001")
        run = _run_row(row)
        findings = tuple(
            FindingRow(run_id=int(f["run_id"]), finding_id=f["finding_id"],
                       code=f["code"], severity=f["severity"],
                       sub_code=f["sub_code"], slot=f["slot"], line_no=f["line_no"],
                       term_kind=f["term_kind"], term_value=f["term_value"],
                       detail=f["detail"], evidence_ref=f["evidence_ref"],
                       policy_key=f["policy_key"], waived=int(f["waived"]),
                       created_at=f["created_at"],
                       effective_severity=f["effective_severity"])
            for f in con.execute("SELECT * FROM compaction_findings WHERE run_id=? "
                                 "ORDER BY code, line_no", (run_id,)))
        slots = tuple(
            SlotRow(run_id=int(s["run_id"]), slot=s["slot"], line_no=int(s["line_no"]),
                    kind=s["kind"], text=s["text"], text_stored=int(s["text_stored"]),
                    text_sha256=s["text_sha256"], evidence=s["evidence"],
                    evidence_ref=s["evidence_ref"])
            for s in con.execute("SELECT * FROM compaction_slots WHERE run_id=? "
                                 "ORDER BY slot, line_no", (run_id,)))
    return run, findings, slots


def replay_report(db: Path | str, run_id: int) -> Report:
    """기존 run에서 Report를 복원한다(재계산 없음)."""
    p = Path(db)
    run, findings, slots = run_detail(p, run_id)
    with connect(p, mode="ro") as con:
        prow = con.execute("SELECT p.name, p.sha256, p.json FROM compaction_policies p "
                           "JOIN compaction_runs r ON r.policy_id = p.policy_id "
                           "WHERE r.run_id=?", (run_id,)).fetchone()
        slot_rows = con.execute("SELECT * FROM compaction_runs WHERE run_id=?",
                                (run_id,)).fetchone()
        terms = con.execute("SELECT origin, kind, value, raw, occurrences, protected "
                            "FROM compaction_terms WHERE run_id=? ORDER BY origin, kind",
                            (run_id,)).fetchall()
        seq_row = con.execute("SELECT seq, entry_hash FROM audit_events "
                              "ORDER BY seq DESC LIMIT 1").fetchone()
    policy_name = prow["name"] if prow else "unknown"
    policy_sha = prow["sha256"] if prow else run.policy_sha256
    finding_objs = []
    for f in findings:
        severity = Severity(f.severity)
        effective = Severity(f.effective_severity or f.severity)
        finding_objs.append(Finding(
            finding_id=f.finding_id, code=f.code, severity=severity,
            sub_code=f.sub_code,
            slot=Slot(f.slot) if f.slot else None, line_no=f.line_no,
            term_kind=TermKind(f.term_kind) if f.term_kind else None,
            term_value=f.term_value, detail=f.detail,
            evidence_ref=f.evidence_ref or "", policy_key=f.policy_key,
            waived=bool(f.waived), effective_severity=effective))
    counts = {"block": run.block_count, "warn": run.warn_count,
              "info": run.info_count, "waived": run.waived_count}
    lost = tuple(
        _ref_from_row(t) for t in terms
        if t["origin"] == "source" and t["protected"])
    terms_source: dict[str, int] = {}
    terms_summary: dict[str, int] = {}
    for t in terms:
        target = terms_source if t["origin"] == "source" else terms_summary
        target[str(t["kind"])] = target.get(str(t["kind"]), 0) + 1
    try:
        warnings = tuple(json.loads(slot_rows["warnings_json"])) if slot_rows else ()
    except (TypeError, ValueError):
        warnings = ()
    lines_total = run.lines_total
    return Report(
        verdict=run.verdict, exit_code=run.exit_code, findings=tuple(finding_objs),
        codes=run.codes, counts=counts,
        slots_found=(), slots_missing=(), slots_empty=(),
        slot_order_ok=True, lines_total=lines_total,
        lines_unevidenced=run.lines_unevidenced,
        unevidenced_ratio=run.unevidenced_ratio,
        evidence_mix={}, evidence_kinds={},
        terms_source=terms_source, terms_summary=terms_summary,
        lost=lost, lost_unprotected={}, unsupported=(),
        flips=(), conflicts=0, prohibition_suspected=0,
        carry_ratio=run.carry_ratio, consecutive=run.consecutive, seq=run.seq,
        session_id=run.session_id, ratio=run.ratio,
        tokens_before=run.source_tokens, tokens_after=run.summary_tokens,
        is_estimate=run.is_estimate, policy_name=policy_name,
        policy_sha256=policy_sha, source_sha256=run.source_sha256,
        summary_sha256=run.summary_sha256,
        prev_summary_sha256=run.prev_summary_sha256,
        created_at=run.created_at, recorded=True, run_id=run.run_id,
        chain_head=seq_row["entry_hash"] if seq_row else None,
        warnings=warnings, integrity_blocked=run.integrity_blocked)


def _ref_from_row(row: sqlite3.Row):
    from .models import TermRef
    return TermRef(kind=TermKind(row["kind"]), value=row["value"], raw=row["raw"],
                   occurrences=int(row["occurrences"]),
                   protected=bool(row["protected"]))


def stats(db: Path | str) -> dict[str, Any]:
    p = Path(db)
    ident = identify(p)
    if ident.kind in ("missing", "empty"):
        return {"runs": 0, "sessions": 0, "pass": 0, "warn": 0, "blocked": 0,
                "top_codes": [], "waived": 0, "chain_len": 0}
    with connect(p, mode="ro") as con:
        runs = con.execute("SELECT COUNT(*) FROM compaction_runs").fetchone()[0]
        sessions = con.execute("SELECT COUNT(*) FROM compaction_sessions").fetchone()[0]
        by_verdict = {r["verdict"]: int(r["n"]) for r in con.execute(
            "SELECT verdict, COUNT(*) AS n FROM compaction_runs GROUP BY verdict")}
        waived = con.execute("SELECT COUNT(*) FROM compaction_overrides").fetchone()[0]
        chain_len = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        top = [[r["code"], int(r["n"])] for r in con.execute(
            "SELECT code, COUNT(*) AS n FROM compaction_findings WHERE severity='BLOCK' "
            "GROUP BY code ORDER BY n DESC, code LIMIT 10")]
    return {"runs": int(runs), "sessions": int(sessions),
            "pass": by_verdict.get("PASS", 0), "warn": by_verdict.get("WARN", 0),
            "blocked": by_verdict.get("BLOCKED", 0), "top_codes": top,
            "waived": int(waived), "chain_len": int(chain_len)}


def term_counts(db: Path | str, run_ids: Sequence[int]) -> dict[int, dict[str, int]]:
    """런별 (origin, kind) 토큰 개수(history --terms)."""
    out: dict[int, dict[str, int]] = {}
    if not run_ids:
        return out
    p = Path(db)
    with connect(p, mode="ro") as con:
        placeholders = ",".join("?" for _ in run_ids)
        rows = con.execute(
            f"SELECT run_id, origin, kind, COUNT(*) AS n FROM compaction_terms"
            f" WHERE run_id IN ({placeholders}) GROUP BY run_id, origin, kind",
            tuple(int(r) for r in run_ids)).fetchall()
    for row in rows:
        bucket = out.setdefault(int(row["run_id"]), {})
        bucket[f"{row['origin']}:{row['kind']}"] = int(row["n"])
    return out


def waived_entries(db: Path | str, *, last: int = 20) -> list[dict[str, Any]]:
    """waive된 finding과 사유(history --waived)."""
    p = Path(db)
    ident = identify(p)
    if ident.kind in ("missing", "empty"):
        return []
    with connect(p, mode="ro") as con:
        rows = con.execute(
            "SELECT o.run_id, o.code, o.sub_code, o.slot, o.line_no, o.by, o.reason,"
            " o.at, f.severity FROM compaction_overrides o"
            " JOIN compaction_findings f ON f.run_id = o.run_id"
            " AND f.finding_id = o.finding_id"
            " ORDER BY o.at DESC, o.run_id DESC LIMIT ?", (int(last),)).fetchall()
    return [{"run_id": int(r["run_id"]), "code": r["code"], "sub_code": r["sub_code"],
             "slot": r["slot"], "line_no": r["line_no"], "by": r["by"],
             "reason": r["reason"], "at": r["at"], "severity": r["severity"]}
            for r in rows]


def sessions(db: Path | str, *, last: int = 20) -> list[dict[str, Any]]:
    p = Path(db)
    if not p.exists():
        return []
    with connect(p, mode="ro") as con:
        rows = con.execute(
            "SELECT session_id, COUNT(*) AS runs, MIN(created_at) AS first_at,"
            " MAX(created_at) AS last_at,"
            " SUM(CASE WHEN verdict='BLOCKED' THEN 1 ELSE 0 END) AS blocked,"
            " MAX(consecutive) AS max_consecutive"
            " FROM compaction_runs GROUP BY session_id ORDER BY last_at DESC LIMIT ?",
            (int(last),)).fetchall()
    return [{"session_id": r["session_id"], "runs": int(r["runs"]),
             "first_at": r["first_at"], "last_at": r["last_at"],
             "blocked": int(r["blocked"] or 0),
             "max_consecutive": int(r["max_consecutive"] or 0)} for r in rows]


# --------------------------------------------------------------------------
# 내보내기
# --------------------------------------------------------------------------
_BRIDGE_KIND = {"DECISIONS": "decision", "CONSTRAINTS": "rule", "OPEN": "observation"}
_SCHEMAS = {"bridge-mem": "cg-bridge/1", "run-journal": "cg-journal/1",
            "budgetctl": "cg-budget/1", "prefix-guard": "cg-prefix/1"}


def export_bridge(db: Path | str, *, run_id: int | None, last: int, target: str,
                  out: Path | None, include_waived: bool = False) -> ExportResult:
    if target not in _SCHEMAS:
        raise StoreError(f"알 수 없는 --for 값: {target}", code="CG-U008")
    p = Path(db)
    ident = identify(p)
    if ident.kind == "missing":
        raise LedgerError("원장이 없습니다", code="CG-L001")
    runs: list[RunRow] = []
    if run_id is not None:
        row, _f, _s = run_detail(p, run_id)
        runs = [row]
    else:
        runs = list(history(p, last=last))
    runs.sort(key=lambda r: (r.created_at, r.run_id))
    lines: list[str] = []
    records = 0
    with connect(p, mode="ro") as con:
        for run in runs:
            if target == "bridge-mem":
                rows = con.execute(
                    "SELECT slot, line_no, text, text_stored, text_sha256 FROM compaction_slots"
                    " WHERE run_id=? AND kind='item' AND slot IN ('DECISIONS','CONSTRAINTS','OPEN')"
                    " ORDER BY slot, line_no", (run.run_id,)).fetchall()
                if not rows:
                    if run.slot_found == 0:
                        continue
                    raise StoreError(
                        "이 런은 요약 텍스트가 원장에 없어 bridge-mem으로 내보낼 수 없습니다",
                        code="CG-U008",
                        hint="--summary 를 주고 --no-store-text 없이 다시 실행하세요")
                ordered = sorted(rows, key=lambda r: (SLOT_ORDER.index(r["slot"]),
                                                      int(r["line_no"])))
                for row in ordered:
                    if not row["text_stored"]:
                        raise StoreError(
                            "이 런은 요약 텍스트가 원장에 없어 bridge-mem으로 내보낼 수 없습니다",
                            code="CG-U008")
                    slot = row["slot"]
                    key = _bridge_kind_of(slot)
                    if key is None:
                        continue
                    obj = {"summary": f"[{slot}] {row['text']}", "kind": key,
                           "session_id": run.session_id,
                           "ts": run.created_at,
                           "source_ref": f"compaction://{run.session_id}/{run.seq}"
                                         f"#{slot}:{row['line_no']}"}
                    lines.append(canonical_json(obj))
                    records += 1
            elif target == "run-journal":
                obj = {"schema": "cg-journal/1", "run": run.session_id, "seq": run.seq,
                       "at": run.created_at, "verdict": str(run.verdict),
                       "exit": run.exit_code, "codes": list(run.codes),
                       "source_sha256": run.source_sha256,
                       "summary_sha256": run.summary_sha256,
                       "step": f"compaction-{run.seq}",
                       "intent": f"세션 압축 (seq {run.seq})",
                       "complete": f"{run.verdict}: "
                                   + (", ".join(run.codes) if run.codes else "위반 없음")}
                lines.append(canonical_json(obj))
                records += 1
            elif target == "budgetctl":
                obj = {"schema": "cg-budget/1", "job": "compaction",
                       "session": run.session_id, "run": run.seq, "model": None,
                       "in_tokens": run.source_tokens, "out_tokens": run.summary_tokens,
                       "is_estimate": run.is_estimate, "at": run.created_at}
                lines.append(canonical_json(obj))
                records += 1
            else:
                obj = {"schema": "cg-prefix/1", "session": run.session_id,
                       "run": run.seq, "at": run.created_at,
                       "prefix_recompute_tokens": run.source_tokens,
                       "tokens_after": run.summary_tokens,
                       "ratio": None if run.ratio is None else round(run.ratio, 6)}
                lines.append(canonical_json(obj))
                records += 1
    text = "".join(line + "\n" for line in lines)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if out is None:
        return ExportResult(path=None, records=records, sha256=digest,
                            schema=_SCHEMAS[target], for_target=target, text=text)
    write_atomic(Path(out), text)
    return ExportResult(path=Path(out), records=records, sha256=digest,
                        schema=_SCHEMAS[target], for_target=target, text=text)


def _bridge_kind_of(slot: str) -> str | None:
    return _BRIDGE_KIND.get(slot)


def write_atomic(path: Path, text: str) -> str:
    p = Path(path)
    if not p.parent.exists():
        raise StoreError(f"출력 디렉터리가 없습니다: {p.parent}", code="CG-S004",
                         exit_code=1)
    if is_reparse_point(p.parent):
        raise StoreError(f"출력 부모가 링크입니다: {p.parent}", code="CG-S004",
                         exit_code=1)
    payload = text.encode("utf-8")
    tmp_name = None
    try:
        fd, tmp_name = _mkstemp(p.parent)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        _retry_os(lambda: os.replace(tmp_name, p))
        tmp_name = None
    except OSError as exc:
        raise StoreError(f"출력 파일을 쓸 수 없습니다: {p}", code="CG-S004",
                         hint=str(exc), exit_code=1) from exc
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return hashlib.sha256(payload).hexdigest()


def _mkstemp(directory: Path) -> tuple[int, str]:
    import tempfile
    return tempfile.mkstemp(prefix=".cg-", suffix=".tmp", dir=str(directory))
