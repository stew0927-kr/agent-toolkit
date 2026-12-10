"""SQLite WAL 원장 — DDL·append-only·해시 체인·기준선·스냅샷·history.

`detector`·`extractor`·`cli`를 import하지 않는다(§1.2).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from .models import (
    APPLICATION_ID, CHAIN_VERSION, GENESIS_HASH, SCHEMA_VERSION, TOOL_VERSION,
    BaselineState, Contract, DriftMetrics, Exit, Finding, IntegrityError_,
    LedgerError, Report, Severity, StoreError, SummaryRun, canonical_json,
    format_ts, now_utc, parse_ts, sha256_hex, verdict_for,
)

SQLIntegrityError = sqlite3.IntegrityError

_TS = ("CHECK ({col} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
       "T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')")


def _ts_check(col: str) -> str:
    return _TS.format(col=col)


# ---------------------------------------------------------------------------
# DDL (§4.1)
# ---------------------------------------------------------------------------
CORE_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL """ + _ts_check("updated_at") + """
)""",
    """CREATE TABLE IF NOT EXISTS fetch_contracts (
  contract_id  TEXT PRIMARY KEY CHECK (length(contract_id) BETWEEN 3 AND 96),
  name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sha256       TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  json         TEXT NOT NULL,
  source_path  TEXT NOT NULL CHECK (length(source_path) BETWEEN 1 AND 1024),
  kind         TEXT NOT NULL CHECK (kind IN ('html-list','html-single','table','json','csv')),
  min_items    INTEGER NOT NULL CHECK (min_items >= 1),
  max_items    INTEGER NOT NULL CHECK (max_items >= min_items),
  order_json   TEXT NOT NULL,
  created_at   TEXT NOT NULL """ + _ts_check("created_at") + """,
  UNIQUE (name, sha256)
)""",
    "CREATE INDEX IF NOT EXISTS idx_contracts_sha  ON fetch_contracts(sha256)",
    "CREATE INDEX IF NOT EXISTS idx_contracts_name ON fetch_contracts(name, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS fetch_targets (
  target_id   INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE
              CHECK (length(name) BETWEEN 1 AND 64 AND name NOT GLOB '*[^A-Za-z0-9._-]*'),
  contract_id TEXT NOT NULL REFERENCES fetch_contracts(contract_id) ON DELETE RESTRICT,
  url         TEXT CHECK (url IS NULL OR length(url) BETWEEN 1 AND 2048),
  url_sha256  TEXT CHECK (url_sha256 IS NULL OR length(url_sha256) = 64),
  enabled     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  note        TEXT CHECK (note IS NULL OR length(note) <= 500),
  created_at  TEXT NOT NULL """ + _ts_check("created_at") + """,
  retired_at  TEXT CHECK (retired_at IS NULL OR retired_at GLOB
              '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  CHECK (retired_at IS NULL OR retired_at >= created_at),
  CHECK (enabled = 0 OR retired_at IS NULL)
)""",
    "CREATE INDEX IF NOT EXISTS idx_targets_contract ON fetch_targets(contract_id)",
    """CREATE TABLE IF NOT EXISTS fetch_runs (
  run_id            INTEGER PRIMARY KEY,
  target_id         INTEGER NOT NULL REFERENCES fetch_targets(target_id) ON DELETE RESTRICT,
  seq               INTEGER NOT NULL CHECK (seq >= 1),
  mode              TEXT NOT NULL CHECK (mode IN ('url','html','file')),
  started_at        TEXT NOT NULL """ + _ts_check("started_at") + """,
  finished_at       TEXT NOT NULL CHECK (finished_at GLOB
                      '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                      AND finished_at >= started_at),
  elapsed_ms        INTEGER NOT NULL CHECK (elapsed_ms >= 0),
  source            TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 2048),
  final_url         TEXT CHECK (final_url IS NULL OR length(final_url) <= 2048),
  http_status       INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 999),
  redirect_count    INTEGER NOT NULL DEFAULT 0 CHECK (redirect_count >= 0),
  content_type      TEXT CHECK (content_type IS NULL OR length(content_type) <= 200),
  encoding          TEXT CHECK (encoding IS NULL OR length(encoding) <= 40),
  bytes_raw         INTEGER NOT NULL DEFAULT 0 CHECK (bytes_raw >= 0),
  bytes_body        INTEGER NOT NULL DEFAULT 0 CHECK (bytes_body >= 0),
  body_sha256       TEXT CHECK (body_sha256 IS NULL OR (length(body_sha256) = 64
                       AND body_sha256 NOT GLOB '*[^0-9a-f]*')),
  truncated         INTEGER NOT NULL DEFAULT 0 CHECK (truncated IN (0,1)),
  contract_id       TEXT NOT NULL REFERENCES fetch_contracts(contract_id) ON DELETE RESTRICT,
  contract_sha256   TEXT NOT NULL CHECK (length(contract_sha256) = 64),
  policy_sha256     TEXT NOT NULL CHECK (length(policy_sha256) = 64),
  item_count        INTEGER NOT NULL DEFAULT 0 CHECK (item_count >= 0),
  anchor_count      INTEGER NOT NULL DEFAULT 0 CHECK (anchor_count >= 0),
  anchor_hash       TEXT CHECK (anchor_hash IS NULL OR length(anchor_hash) = 64),
  structure_sha256  TEXT CHECK (structure_sha256 IS NULL OR length(structure_sha256) = 64),
  item_keys_json    TEXT NOT NULL DEFAULT '[]',
  methods_json      TEXT NOT NULL DEFAULT '{}',
  fields_missing    INTEGER NOT NULL DEFAULT 0 CHECK (fields_missing >= 0),
  verdict           TEXT NOT NULL CHECK (verdict IN (
                      'OK','EMPTY','PARTIAL','BLOCKED_PAGE','DRIFT','SUSPECT','POLICY','INTEGRITY')),
  exit_code         INTEGER NOT NULL CHECK (exit_code IN (0,11,12,13,14,15,16,20)),
  primary_code      TEXT NOT NULL DEFAULT ''
                    CHECK (primary_code = '' OR (length(primary_code) = 4
                           AND primary_code GLOB 'F0[0-2][0-9]')),
  codes_json        TEXT NOT NULL DEFAULT '[]',
  block_count       INTEGER NOT NULL DEFAULT 0 CHECK (block_count >= 0),
  warn_count        INTEGER NOT NULL DEFAULT 0 CHECK (warn_count >= 0),
  info_count        INTEGER NOT NULL DEFAULT 0 CHECK (info_count >= 0),
  accepted_count    INTEGER NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
  baseline_run_id   INTEGER REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  baseline_item_count INTEGER CHECK (baseline_item_count IS NULL OR baseline_item_count >= 0),
  count_delta_ratio REAL CHECK (count_delta_ratio IS NULL OR count_delta_ratio >= 0.0),
  anchor_jaccard    REAL CHECK (anchor_jaccard IS NULL OR anchor_jaccard BETWEEN 0.0 AND 1.0),
  consecutive_fail  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fail >= 0),
  consecutive_suspect INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_suspect >= 0),
  consecutive_empty INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_empty >= 0),
  needs_attention   INTEGER NOT NULL DEFAULT 0 CHECK (needs_attention IN (0,1)),
  same_content      INTEGER NOT NULL DEFAULT 0 CHECK (same_content IN (0,1)),
  integrity_blocked INTEGER NOT NULL DEFAULT 0 CHECK (integrity_blocked IN (0,1)),
  tool_version      TEXT NOT NULL,
  schema_version    INTEGER NOT NULL,
  args_json         TEXT NOT NULL DEFAULT '{}',
  warnings_json     TEXT NOT NULL DEFAULT '[]',
  error_code        TEXT CHECK (error_code IS NULL OR length(error_code) <= 12),
  UNIQUE (target_id, seq)
)""",
    "CREATE INDEX IF NOT EXISTS idx_runs_target_seq ON fetch_runs(target_id, seq DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_started    ON fetch_runs(started_at DESC, run_id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_verdict    ON fetch_runs(verdict, started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_body       ON fetch_runs(target_id, body_sha256, contract_sha256)",
    """CREATE TABLE IF NOT EXISTS fetch_extracts (
  run_id       INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  item_index   INTEGER NOT NULL CHECK (item_index >= 0),
  item_key     TEXT NOT NULL CHECK (length(item_key) BETWEEN 1 AND 128),
  field        TEXT NOT NULL CHECK (length(field) BETWEEN 1 AND 64),
  value        TEXT NOT NULL DEFAULT '' CHECK (length(value) <= 512),
  value_norm   TEXT CHECK (value_norm IS NULL OR length(value_norm) <= 512),
  unit         TEXT CHECK (unit IS NULL OR length(unit) <= 40),
  method       TEXT NOT NULL CHECK (method IN ('jsonld','meta','selector','regex','none')),
  absent       INTEGER NOT NULL DEFAULT 0 CHECK (absent IN (0,1)),
  invalid      TEXT CHECK (invalid IS NULL OR length(invalid) <= 32),
  value_sha256 TEXT NOT NULL CHECK (length(value_sha256) = 64),
  PRIMARY KEY (run_id, item_index, field)
)""",
    "CREATE INDEX IF NOT EXISTS idx_extracts_field ON fetch_extracts(run_id, field)",
    """CREATE TABLE IF NOT EXISTS fetch_findings (
  run_id        INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  finding_id    TEXT NOT NULL CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  code          TEXT NOT NULL CHECK (length(code) = 4 AND code GLOB 'F0[0-2][0-9]'),
  exit_code     INTEGER NOT NULL CHECK (exit_code IN (11,12,13,14,15,16,20)),
  severity      TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
  sub_code      TEXT NOT NULL DEFAULT '' CHECK (length(sub_code) <= 32),
  field         TEXT CHECK (field IS NULL OR length(field) <= 64),
  item_index    INTEGER CHECK (item_index IS NULL OR item_index >= 0),
  detail        TEXT NOT NULL CHECK (length(detail) <= 500),
  evidence_ref  TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  policy_key    TEXT NOT NULL DEFAULT '' CHECK (length(policy_key) <= 80),
  accepted      INTEGER NOT NULL DEFAULT 0 CHECK (accepted IN (0,1)),
  accept_reason TEXT CHECK (accept_reason IS NULL OR length(accept_reason) BETWEEN 40 AND 500),
  created_at    TEXT NOT NULL """ + _ts_check("created_at") + """,
  PRIMARY KEY (run_id, finding_id),
  CHECK (accepted = 0 OR accept_reason IS NOT NULL),
  CHECK (code IN ('F002','F008','F009','F010','F011','F012','F013','F014','F015','F016','F017')
         OR accepted = 0)
)""",
    "CREATE INDEX IF NOT EXISTS idx_findings_code ON fetch_findings(code, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_findings_run  ON fetch_findings(run_id, exit_code, code)",
    """CREATE TABLE IF NOT EXISTS fetch_baselines (
  target_id          INTEGER NOT NULL REFERENCES fetch_targets(target_id) ON DELETE RESTRICT,
  scope              TEXT NOT NULL CHECK (scope IN ('target','field')),
  field              TEXT NOT NULL DEFAULT '',
  set_at             TEXT NOT NULL """ + _ts_check("set_at") + """,
  set_by_run_id      INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  item_count         INTEGER NOT NULL CHECK (item_count >= 0),
  anchor_hash        TEXT NOT NULL CHECK (length(anchor_hash) = 64),
  structure_sha256   TEXT NOT NULL CHECK (length(structure_sha256) = 64),
  item_keys_json     TEXT NOT NULL DEFAULT '[]',
  field_presence_json TEXT NOT NULL DEFAULT '{}',
  value_stats_json   TEXT NOT NULL DEFAULT '{}',
  last_ok_at         TEXT NOT NULL """ + _ts_check("last_ok_at") + """,
  last_ok_run_id     INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  consecutive_fail   INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fail >= 0),
  consecutive_suspect INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_suspect >= 0),
  consecutive_empty  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_empty >= 0),
  total_runs         INTEGER NOT NULL DEFAULT 0 CHECK (total_runs >= 0),
  reset_at           TEXT CHECK (reset_at IS NULL OR reset_at GLOB
                     '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  reset_count        INTEGER NOT NULL DEFAULT 0 CHECK (reset_count >= 0),
  PRIMARY KEY (target_id, scope, field),
  CHECK ((scope = 'target' AND field = '') OR (scope = 'field' AND length(field) > 0))
)""",
    "CREATE INDEX IF NOT EXISTS idx_baselines_ok ON fetch_baselines(last_ok_at)",
    """CREATE TABLE IF NOT EXISTS fetch_snapshots (
  snapshot_id  INTEGER PRIMARY KEY,
  run_id       INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  rel_path     TEXT NOT NULL CHECK (length(rel_path) BETWEEN 3 AND 512),
  body_sha256  TEXT NOT NULL CHECK (length(body_sha256) = 64),
  bytes        INTEGER NOT NULL CHECK (bytes >= 0),
  content_type TEXT CHECK (content_type IS NULL OR length(content_type) <= 200),
  saved_at     TEXT NOT NULL """ + _ts_check("saved_at") + """,
  pruned_at    TEXT CHECK (pruned_at IS NULL OR pruned_at GLOB
               '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  UNIQUE (rel_path, body_sha256),
  CHECK (instr(rel_path, char(92)) = 0 AND instr(rel_path, '..') = 0
         AND substr(rel_path, 1, 1) <> '/')
)""",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_run ON fetch_snapshots(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_at  ON fetch_snapshots(saved_at DESC)",
    """CREATE TABLE IF NOT EXISTS fetch_robots (
  host         TEXT NOT NULL CHECK (length(host) BETWEEN 1 AND 255),
  ua           TEXT NOT NULL CHECK (length(ua) BETWEEN 1 AND 200),
  fetched_at   TEXT NOT NULL """ + _ts_check("fetched_at") + """,
  http_status  INTEGER,
  body_sha256  TEXT CHECK (body_sha256 IS NULL OR length(body_sha256) = 64),
  allow_all    INTEGER NOT NULL DEFAULT 0 CHECK (allow_all IN (0,1)),
  disallow_all INTEGER NOT NULL DEFAULT 0 CHECK (disallow_all IN (0,1)),
  crawl_delay  REAL CHECK (crawl_delay IS NULL OR crawl_delay >= 0.0),
  rules_json   TEXT NOT NULL DEFAULT '[]',
  expires_at   TEXT NOT NULL """ + _ts_check("expires_at") + """,
  last_fetch_at TEXT CHECK (last_fetch_at IS NULL OR last_fetch_at GLOB
               '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  error        TEXT,
  PRIMARY KEY (host, ua)
)""",
    """CREATE TABLE IF NOT EXISTS audit_events (
  seq           INTEGER PRIMARY KEY,
  event_id      TEXT NOT NULL UNIQUE,
  at            TEXT NOT NULL """ + _ts_check("at") + """,
  kind          TEXT NOT NULL CHECK (kind IN (
                  'init','check','replay','baseline','accept','verify','snapshot','doctor','policy','robots')),
  run_id        INTEGER REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  detail_json   TEXT NOT NULL DEFAULT '{}',
  chain_version TEXT NOT NULL CHECK (chain_version = 'fs-chain/1'),
  prev_hash     TEXT NOT NULL CHECK (length(prev_hash) = 64),
  entry_hash    TEXT NOT NULL CHECK (length(entry_hash) = 64)
)""",
    "CREATE INDEX IF NOT EXISTS idx_audit_kind ON audit_events(kind, seq DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_run  ON audit_events(run_id)",
    # ---- append-only 집행
    """CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_runs_no_update
BEFORE UPDATE ON fetch_runs
BEGIN SELECT RAISE(ABORT, 'fetch_runs is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete
BEFORE DELETE ON fetch_runs
BEGIN SELECT RAISE(ABORT, 'fetch_runs is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_extracts_no_update
BEFORE UPDATE ON fetch_extracts
BEGIN SELECT RAISE(ABORT, 'fetch_extracts is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_extracts_no_delete
BEFORE DELETE ON fetch_extracts
BEGIN SELECT RAISE(ABORT, 'fetch_extracts is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_findings_no_update
BEFORE UPDATE ON fetch_findings
BEGIN SELECT RAISE(ABORT, 'fetch_findings is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_findings_no_delete
BEFORE DELETE ON fetch_findings
BEGIN SELECT RAISE(ABORT, 'fetch_findings is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_contracts_no_update
BEFORE UPDATE ON fetch_contracts
BEGIN SELECT RAISE(ABORT, 'fetch_contracts is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_contracts_no_delete
BEFORE DELETE ON fetch_contracts
BEGIN SELECT RAISE(ABORT, 'fetch_contracts is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_update
BEFORE UPDATE ON fetch_snapshots
WHEN NEW.snapshot_id <> OLD.snapshot_id OR NEW.run_id <> OLD.run_id
  OR NEW.rel_path <> OLD.rel_path OR NEW.body_sha256 <> OLD.body_sha256
  OR NEW.bytes <> OLD.bytes OR NEW.saved_at <> OLD.saved_at
  OR NEW.content_type IS NOT OLD.content_type
BEGIN SELECT RAISE(ABORT, 'fetch_snapshots is append-only except pruned_at'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_delete
BEFORE DELETE ON fetch_snapshots
BEGIN SELECT RAISE(ABORT, 'fetch_snapshots is append-only (use pruned_at)'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_robots_no_update
BEFORE UPDATE ON fetch_robots
WHEN NEW.host <> OLD.host OR NEW.ua <> OLD.ua OR NEW.fetched_at <> OLD.fetched_at
BEGIN SELECT RAISE(ABORT, 'fetch_robots identity is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_robots_no_delete
BEFORE DELETE ON fetch_robots
BEGIN SELECT RAISE(ABORT, 'fetch_robots rows are kept (update in place)'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_targets_no_delete
BEFORE DELETE ON fetch_targets
BEGIN SELECT RAISE(ABORT, 'fetch_targets is not deletable (use enabled=0)'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_targets_update_guard
BEFORE UPDATE ON fetch_targets
WHEN NEW.target_id <> OLD.target_id OR NEW.name <> OLD.name
  OR NEW.created_at <> OLD.created_at
BEGIN SELECT RAISE(ABORT, 'only contract_id, url, enabled, retired_at, note are mutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_baselines_no_delete
BEFORE DELETE ON fetch_baselines
BEGIN SELECT RAISE(ABORT, 'fetch_baselines is not deletable (use baseline reset)'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_baselines_monotonic
BEFORE UPDATE ON fetch_baselines
WHEN NEW.reset_count < OLD.reset_count
  OR NEW.total_runs < OLD.total_runs
  OR (NEW.reset_at IS NOT OLD.reset_at AND NEW.reset_count = OLD.reset_count)
  OR (NEW.last_ok_at < OLD.last_ok_at AND NEW.reset_at IS OLD.reset_at)
BEGIN SELECT RAISE(ABORT, 'baseline counters are monotonic'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
BEFORE UPDATE ON meta
WHEN NEW.key NOT IN ('chain_len','tool_version','updated_at','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
BEFORE INSERT ON meta
WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len',
                     'db_identity','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END""",
    # ---- 읽기용 뷰
    """CREATE VIEW IF NOT EXISTS v_latest_runs AS
SELECT r.* FROM fetch_runs r
WHERE r.seq = (SELECT MAX(seq) FROM fetch_runs x WHERE x.target_id = r.target_id)""",
    """CREATE VIEW IF NOT EXISTS v_failing_targets AS
SELECT t.name, r.seq AS last_seq, r.exit_code, r.verdict, r.primary_code, r.started_at,
       r.integrity_blocked
FROM fetch_targets t
JOIN fetch_runs r ON r.target_id = t.target_id
WHERE r.seq = (SELECT MAX(seq) FROM fetch_runs x WHERE x.target_id = t.target_id)
  AND r.exit_code <> 0""",
    """CREATE VIEW IF NOT EXISTS v_attention AS
SELECT b.target_id, t.name, b.consecutive_fail, b.consecutive_suspect, b.consecutive_empty,
       b.last_ok_at, b.item_count
FROM fetch_baselines b
JOIN fetch_targets t USING (target_id)
WHERE b.scope = 'target'""",
)

META_KEYS = ("schema_version", "engine", "tool_version", "created_at", "chain_len",
             "db_identity", "policy_default_sha")


# ---------------------------------------------------------------------------
# 값 객체
# ---------------------------------------------------------------------------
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
    created: bool
    path: Path
    schema_version: int


@dataclass(frozen=True, slots=True)
class ExtractRow:
    item_index: int
    item_key: str
    field: str
    value: str
    value_norm: str | None
    unit: str | None
    method: str
    absent: bool
    invalid: str | None


@dataclass(frozen=True, slots=True)
class FindingRow:
    finding_id: str
    code: str
    exit_code: int
    severity: str
    sub_code: str
    field: str | None
    item_index: int | None
    detail: str
    evidence_ref: str | None
    policy_key: str
    accepted: bool
    accept_reason: str | None


@dataclass(frozen=True, slots=True)
class BaselineUpdate:
    set_at: str
    set_by_run_id: int
    item_count: int
    anchor_hash: str
    structure_sha256: str
    item_keys: tuple[str, ...]
    field_presence: Mapping[str, float] = field(default_factory=dict)
    value_stats: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    reset: bool = False


@dataclass(frozen=True, slots=True)
class RunRecord:
    target: str
    contract_sha256: str
    policy_sha256: str
    started_at: str
    finished_at: str
    elapsed_ms: int
    mode: str
    source: str
    final_url: str | None
    http_status: int | None
    redirect_count: int
    content_type: str | None
    encoding: str | None
    bytes_raw: int
    bytes_body: int
    body_sha256: str | None
    truncated: bool
    item_count: int
    anchor_count: int
    anchor_hash: str | None
    structure_sha256: str | None
    item_keys: tuple[str, ...]
    methods: Mapping[str, int]
    fields_missing: int
    verdict: str
    exit_code: int
    primary_code: str | None
    codes: tuple[str, ...]
    block_count: int
    warn_count: int
    info_count: int
    accepted_count: int
    baseline_run_id: int | None = None
    baseline_item_count: int | None = None
    count_delta_ratio: float | None = None
    anchor_jaccard: float | None = None
    consecutive_fail: int = 0
    consecutive_suspect: int = 0
    consecutive_empty: int = 0
    needs_attention: bool = False
    same_content: bool = False
    integrity_blocked: bool = False
    args: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    error_code: str | None = None
    extracts: tuple[ExtractRow, ...] = ()
    findings: tuple[FindingRow, ...] = ()
    update_baseline: BaselineUpdate | None = None


@dataclass(frozen=True, slots=True)
class RecordResult:
    run_id: int
    seq: int
    recorded: bool
    chain_head: str
    same_content: bool = False


@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    head: str
    checked: int
    present: bool = True
    broken_at: int | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class HistoryRow:
    seq: int
    at: str
    mode: str
    http_status: int | None
    item_count: int
    anchor_count: int
    exit_code: int
    verdict: str
    primary_code: str
    codes: tuple[str, ...]
    elapsed_ms: int
    consecutive_fail: int
    needs_attention: bool
    same_content: bool


@dataclass(frozen=True, slots=True)
class HistoryTable:
    target: str
    contract: str
    rows: tuple[HistoryRow, ...]
    baseline: BaselineState | None = None
    drift: DriftMetrics | None = None
    artifact: str | None = None
    field_missing: tuple[tuple[int, str, int], ...] = ()
    accepted: tuple[tuple[int, str, str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    snapshot_id: int
    path: Path
    rel_path: str
    reused: bool
    pruned: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RobotsRow:
    host: str
    ua: str
    fetched_at: str
    expires_at: str
    http_status: int | None = None
    body_sha256: str | None = None
    allow_all: bool = False
    disallow_all: bool = False
    crawl_delay: float | None = None
    rules: tuple[tuple[bool, str], ...] = ()
    last_fetch_at: str | None = None
    error: str | None = None


# ---------------------------------------------------------------------------
# 식별·연결
# ---------------------------------------------------------------------------
def resolve_db_path(db: Path | str | None, root: Path) -> Path:
    raw = str(db) if db is not None else os.environ.get("FS_DB") or ".fetch-sentry/ledger.db"
    if raw in (":memory:",) or raw.startswith("file:"):
        raise StoreError("--db must be a plain file path", code="FS-S002",
                         hint="URI and in-memory databases are refused")
    if any(ord(ch) < 32 for ch in raw):
        raise StoreError("--db contains control characters", code="FS-S002")
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = Path(root) / path
    return Path(os.path.abspath(str(path)))


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """쓰기는 순수 경로, 읽기는 `as_uri()?mode=ro` (D26)."""
    absolute = Path(os.path.abspath(str(path)))
    if readonly:
        uri = absolute.as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5.0)
    else:
        conn = sqlite3.connect(str(absolute), uri=False, isolation_level=None,
                               timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


def identify(db: Path | str) -> DbIdentity:
    path = Path(db)
    if not path.exists():
        return DbIdentity(kind="missing", path=path)
    if path.stat().st_size == 0:
        return DbIdentity(kind="empty", path=path)
    try:
        with closing(connect(path, readonly=True)) as conn:
            application_id = conn.execute("PRAGMA application_id").fetchone()[0]
            user_version = conn.execute("PRAGMA user_version").fetchone()[0]
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "meta" in tables:
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'"
                                   ).fetchone()
                schema_version = int(row[0]) if row else None
                row = conn.execute("SELECT value FROM meta WHERE key='chain_len'"
                                   ).fetchone()
                chain_len = int(row[0]) if row else None
            else:
                schema_version = None
                chain_len = None
    except sqlite3.DatabaseError as exc:
        return DbIdentity(kind="corrupt", path=path, detail=str(exc))
    if application_id == 0 and not tables:
        return DbIdentity(kind="empty", path=path, application_id=application_id,
                          user_version=user_version, journal_mode=journal)
    if application_id != APPLICATION_ID:
        return DbIdentity(kind="not_ours", path=path, application_id=application_id,
                          user_version=user_version, journal_mode=journal)
    if user_version > SCHEMA_VERSION:
        return DbIdentity(kind="future", path=path, application_id=application_id,
                          user_version=user_version, schema_version=schema_version,
                          chain_len=chain_len, journal_mode=journal)
    if schema_version is not None and schema_version > SCHEMA_VERSION:
        return DbIdentity(kind="future", path=path, application_id=application_id,
                          user_version=user_version, schema_version=schema_version,
                          journal_mode=journal)
    return DbIdentity(kind="ours", path=path, application_id=application_id,
                      user_version=user_version, schema_version=schema_version,
                      chain_len=chain_len, journal_mode=journal)


def _db_identity_value(path: Path) -> str:
    posix = path.as_posix()
    return "fsnt:" + sha256_hex(posix)[:16]


def initialize(db: Path | str, *, root: Path, policy_default_sha: str) -> InitResult:
    path = Path(db)
    existing = identify(path)
    if existing.kind == "future":
        raise LedgerError("ledger schema is newer than this tool", code="FS-L003",
                          hint="upgrade fetch-sentry")
    if existing.kind == "not_ours":
        raise LedgerError("ledger belongs to another tool", code="FS-L002",
                          hint="check --db")
    created = existing.kind != "ours"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in CORE_STATEMENTS:
                conn.execute(statement)
            now = format_ts(now_utc())
            seed = {
                "schema_version": str(SCHEMA_VERSION),
                "engine": "sqlite-wal",
                "tool_version": TOOL_VERSION,
                "created_at": now,
                "chain_len": "0",
                "db_identity": _db_identity_value(path),
                "policy_default_sha": policy_default_sha,
            }
            for key, value in seed.items():
                row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO meta(key, value, updated_at) VALUES (?,?,?)",
                        (key, value, now))
                elif key == "tool_version" and row[0] != value:
                    conn.execute("UPDATE meta SET value=?, updated_at=? WHERE key=?",
                                 (value, now, key))
            chain_len = conn.execute(
                "SELECT value FROM meta WHERE key='chain_len'").fetchone()[0]
            if not created and int(chain_len) == 0:
                append_audit(conn, at=now, kind="init", run_id=None,
                             subject="initialize", detail={"schema": SCHEMA_VERSION},
                             now_id=now)
            elif created:
                append_audit(conn, at=now, kind="init", run_id=None,
                             subject="initialize", detail={"schema": SCHEMA_VERSION},
                             now_id=now)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return InitResult(created=created, path=path, schema_version=SCHEMA_VERSION)


# ---------------------------------------------------------------------------
# 해시 체인
# ---------------------------------------------------------------------------
def _len_prefixed(value: bytes) -> bytes:
    return str(len(value)).encode("ascii") + b":" + value


def chain_preimage(*, seq: int, at: str, kind: str, run_id: int | None,
                   subject: str, detail_sha256: str, prev_hash: str) -> bytes:
    fields = [
        ("v", CHAIN_VERSION.encode("ascii")),
        ("seq", str(seq).encode("ascii")),
        ("at", at.encode("utf-8")),
        ("kind", kind.encode("utf-8")),
        ("run", b"" if run_id is None else str(run_id).encode("ascii")),
        ("subject", subject.encode("utf-8")),
        ("detail", detail_sha256.encode("ascii")),
        ("prev", prev_hash.encode("ascii")),
    ]
    return b"".join(_len_prefixed(name.encode("ascii")) + _len_prefixed(value)
                    for name, value in fields)


def entry_hash(**kwargs: Any) -> str:
    return hashlib.sha256(chain_preimage(**kwargs)).hexdigest()


def append_audit(conn: sqlite3.Connection, *, at: str, kind: str, run_id: int | None,
                 subject: str, detail: Mapping[str, Any], now_id: str
                 ) -> tuple[int, str]:
    row = conn.execute("SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC "
                       "LIMIT 1").fetchone()
    seq = 1 if row is None else int(row[0]) + 1
    prev_hash = GENESIS_HASH if row is None else row[1]
    subject_text = subject[:200]
    detail_json = canonical_json(detail)
    detail_sha = sha256_hex(detail_json)
    computed = entry_hash(seq=seq, at=at, kind=kind, run_id=run_id,
                          subject=subject_text, detail_sha256=detail_sha,
                          prev_hash=prev_hash)
    event_id = sha256_hex(f"{seq}|{kind}|{run_id or 0}|{subject_text}")[:16]
    conn.execute(
        "INSERT INTO audit_events(seq, event_id, at, kind, run_id, subject, detail_json,"
        " chain_version, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (seq, event_id, at, kind, run_id, subject_text, detail_json, CHAIN_VERSION,
         prev_hash, computed))
    conn.execute("UPDATE meta SET value=?, updated_at=? WHERE key='chain_len'",
                 (str(seq), at))
    return seq, computed


def verify_tail(conn: sqlite3.Connection, tail: int) -> tuple[bool, str, str]:
    rows = conn.execute(
        "SELECT seq, at, kind, run_id, subject, detail_json, prev_hash, entry_hash"
        " FROM audit_events ORDER BY seq DESC LIMIT ?", (int(tail),)).fetchall()
    meta_row = conn.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
    if not rows:
        # 행이 하나도 없어도 `meta.chain_len`이 0이 아니면 꼬리 삭제다(§4.5).
        # 이 검사를 빼면 테이블을 비우고 체인을 다시 시작하는 우회가 통과한다.
        if meta_row is not None and int(meta_row[0]) != 0:
            return False, GENESIS_HASH, "chain_len"
        return True, GENESIS_HASH, ""
    rows = list(reversed(rows))
    for offset, row in enumerate(rows):
        if int(row[0]) != int(rows[0][0]) + offset:
            return False, rows[-1][7], "seq_gap"
        computed = entry_hash(seq=int(row[0]), at=row[1], kind=row[2], run_id=row[3],
                              subject=row[4], detail_sha256=sha256_hex(row[5]),
                              prev_hash=row[6])
        if computed != row[7]:
            return False, row[7], "entry_hash"
        if offset and row[6] != rows[offset - 1][7]:
            return False, row[7], "prev_hash"
    if meta_row is not None:
        maximum = conn.execute("SELECT MAX(seq) FROM audit_events").fetchone()[0]
        if int(meta_row[0]) != int(maximum or 0):
            return False, rows[-1][7], "chain_len"
    return True, rows[-1][7], ""


def _verify_full(conn: sqlite3.Connection) -> tuple[bool, str, int, int | None, str | None]:
    rows = conn.execute(
        "SELECT seq, at, kind, run_id, subject, detail_json, prev_hash, entry_hash"
        " FROM audit_events ORDER BY seq").fetchall()
    head = GENESIS_HASH
    previous_seq = 0
    for row in rows:
        seq = int(row[0])
        if seq != previous_seq + 1:
            return False, head, len(rows), seq, "seq_gap"
        computed = entry_hash(seq=seq, at=row[1], kind=row[2], run_id=row[3],
                              subject=row[4], detail_sha256=sha256_hex(row[5]),
                              prev_hash=row[6])
        if computed != row[7]:
            return False, head, len(rows), seq, "entry_hash"
        if row[6] != head:
            return False, head, len(rows), seq, "prev_hash"
        head = row[7]
        previous_seq = seq
    meta_row = conn.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
    if meta_row is not None and int(meta_row[0]) != previous_seq:
        return False, head, len(rows), previous_seq, "chain_len"
    return True, head, len(rows), None, None


def verify_chain(db: Path | str, *, expect_head: str | None = None,
                 tail: int | None = None) -> ChainResult:
    path = Path(db)
    if not path.exists():
        return ChainResult(ok=True, head=GENESIS_HASH, checked=0, present=False)
    try:
        with closing(connect(path, readonly=True)) as conn:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "audit_events" not in tables:
                return ChainResult(ok=True, head=GENESIS_HASH, checked=0, present=False)
            if tail is not None:
                ok, head, reason = verify_tail(conn, tail)
                count = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
                result = ChainResult(ok=ok, head=head, checked=min(int(tail), int(count)),
                                     reason=reason or None)
            else:
                ok, head, checked, broken_at, reason = _verify_full(conn)
                result = ChainResult(ok=reason is None, head=head, checked=checked,
                                     broken_at=broken_at, reason=reason)
    except sqlite3.DatabaseError:
        return ChainResult(ok=False, head=GENESIS_HASH, checked=0, reason="corrupt")
    if expect_head is not None and expect_head != result.head:
        return ChainResult(ok=False, head=result.head, checked=result.checked,
                           present=result.present, broken_at=None,
                           reason="head_mismatch")
    return result


# ---------------------------------------------------------------------------
# 계약·대상 등록
# ---------------------------------------------------------------------------
def contract_id_of(contract: Contract) -> str:
    return f"{contract.name}@{contract.sha256[:16]}"


def register_contract(db: Path | str, contract: Contract, *, now: str,
                      source_path: str | None = None) -> str:
    identifier = contract_id_of(contract)
    with closing(connect(Path(db))) as conn:
        row = conn.execute("SELECT contract_id FROM fetch_contracts WHERE sha256=?",
                           (contract.sha256,)).fetchone()
        if row is not None:
            return row[0]
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO fetch_contracts(contract_id, name, sha256, json, source_path,"
                " kind, min_items, max_items, order_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (identifier, contract.name, contract.sha256,
                 contract.canonical or canonical_json({}), source_path
                 or contract.source_path or contract.name,
                 contract.kind.value, contract.min_items, contract.max_items,
                 canonical_json([m.value for m in contract.extraction_order]), now))
            conn.execute("COMMIT")
        except SQLIntegrityError:
            conn.execute("ROLLBACK")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return identifier


def register_target(db: Path | str, *, name: str, contract_id: str, now: str,
                    url: str | None = None, note: str | None = None,
                    force: bool = False) -> int:
    from .models import TargetError
    with closing(connect(Path(db))) as conn:
        row = conn.execute("SELECT target_id, contract_id, enabled FROM fetch_targets"
                           " WHERE name=?", (name,)).fetchone()
        if row is not None:
            if not force:
                if row[2] == 0:
                    raise TargetError(f"target {name!r} is disabled", code="FS-T002")
                if row[1] != contract_id:
                    raise TargetError(
                        f"target {name!r} already exists with another contract",
                        code="FS-T003", hint="use --force-register")
                return int(row[0])
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE fetch_targets SET contract_id=?, url=?, url_sha256=?"
                         " WHERE target_id=?",
                         (contract_id, url, sha256_hex(url) if url else None,
                          int(row[0])))
            conn.execute("COMMIT")
            return int(row[0])
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                "INSERT INTO fetch_targets(name, contract_id, url, url_sha256, enabled,"
                " note, created_at) VALUES (?,?,?,?,1,?,?)",
                (name, contract_id, url, sha256_hex(url) if url else None, note, now))
            target_id = int(cursor.lastrowid)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return target_id


def get_target(db: Path | str, name: str) -> sqlite3.Row | None:
    path = Path(db)
    if not path.exists():
        return None
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_targets" not in tables:
            return None
        row = conn.execute("SELECT * FROM fetch_targets WHERE name=?", (name,)).fetchone()
        return row


def contract_json_for_target(db: Path | str, target: str) -> tuple[str, str] | None:
    """등록된 대상의 계약 JSON과 sha256을 돌려준다(계약 파일 없이 `check`할 때)."""
    path = Path(db)
    if not path.exists():
        return None
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_targets" not in tables:
            return None
        row = conn.execute(
            "SELECT c.json, c.sha256 FROM fetch_targets t"
            " JOIN fetch_contracts c USING (contract_id) WHERE t.name=?", (target,)
        ).fetchone()
        if row is None:
            return None
        return row[0], row[1]


def list_targets(db: Path | str) -> list[sqlite3.Row]:
    path = Path(db)
    if not path.exists():
        return []
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_targets" not in tables:
            return []
        return list(conn.execute("SELECT * FROM fetch_targets ORDER BY name"))


# ---------------------------------------------------------------------------
# 기록 (§4.4)
# ---------------------------------------------------------------------------
def _insert_extracts(conn: sqlite3.Connection, run_id: int,
                     extracts: Sequence[ExtractRow]) -> None:
    if not extracts:
        return
    payload = [
        (run_id, row.item_index, row.item_key[:128], row.field[:64],
         (row.value or "")[:512],
         None if row.value_norm is None else row.value_norm[:512],
         None if row.unit is None else row.unit[:40], row.method,
         1 if row.absent else 0,
         None if row.invalid is None else row.invalid[:32],
         sha256_hex(row.value or ""))
        for row in extracts
    ]
    conn.executemany(
        "INSERT INTO fetch_extracts(run_id, item_index, item_key, field, value,"
        " value_norm, unit, method, absent, invalid, value_sha256)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)", payload)


def _insert_findings(conn: sqlite3.Connection, run_id: int,
                     findings: Sequence[FindingRow], created_at: str) -> None:
    payload = []
    for row in findings:
        if row.accepted and not row.accept_reason:
            raise LedgerError("accepted finding requires a reason", code="FS-U005")
        payload.append((run_id, row.finding_id, row.code, row.exit_code, row.severity,
                        row.sub_code[:32], row.field, row.item_index,
                        row.detail[:500], row.evidence_ref, row.policy_key[:80],
                        1 if row.accepted else 0, row.accept_reason, created_at))
    if payload:
        conn.executemany(
            "INSERT INTO fetch_findings(run_id, finding_id, code, exit_code, severity,"
            " sub_code, field, item_index, detail, evidence_ref, policy_key, accepted,"
            " accept_reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", payload)


def _upsert_baseline(conn: sqlite3.Connection, target_id: int, update: BaselineUpdate,
                     *, consecutive_fail: int, consecutive_suspect: int,
                     consecutive_empty: int) -> None:
    item_keys = canonical_json(list(update.item_keys))
    presence = canonical_json(dict(update.field_presence))
    stats = canonical_json({k: dict(v) for k, v in update.value_stats.items()})
    existing = conn.execute(
        "SELECT item_count, anchor_hash, structure_sha256, item_keys_json,"
        " field_presence_json, value_stats_json, reset_count, reset_at"
        " FROM fetch_baselines WHERE target_id=? AND scope='target' AND field=''",
        (target_id,)).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO fetch_baselines(target_id, scope, field, set_at, set_by_run_id,"
            " item_count, anchor_hash, structure_sha256, item_keys_json,"
            " field_presence_json, value_stats_json, last_ok_at, last_ok_run_id,"
            " consecutive_fail, consecutive_suspect, consecutive_empty, total_runs,"
            " reset_at, reset_count) VALUES (?,'target','',?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
            (target_id, update.set_at, update.set_by_run_id, update.item_count,
             update.anchor_hash, update.structure_sha256, item_keys, presence, stats,
             update.set_at, update.set_by_run_id, 0 if update.reset else consecutive_fail,
             0 if update.reset else consecutive_suspect,
             0 if update.reset else consecutive_empty,
             update.set_at if update.reset else None,
             1 if update.reset else 0))
        return
    total_runs = conn.execute(
        "SELECT total_runs FROM fetch_baselines WHERE target_id=? AND scope='target'"
        " AND field=''", (target_id,)).fetchone()[0]
    reset_count = int(existing[6]) + (1 if update.reset else 0)
    reset_at = update.set_at if update.reset else existing[7]
    conn.execute(
        "UPDATE fetch_baselines SET set_at=?, set_by_run_id=?, item_count=?,"
        " anchor_hash=?, structure_sha256=?, item_keys_json=?, field_presence_json=?,"
        " value_stats_json=?, last_ok_at=?, last_ok_run_id=?, consecutive_fail=?,"
        " consecutive_suspect=?, consecutive_empty=?, total_runs=?, reset_at=?,"
        " reset_count=? WHERE target_id=? AND scope='target' AND field=''",
        (update.set_at, update.set_by_run_id, update.item_count, update.anchor_hash,
         update.structure_sha256, item_keys, presence, stats, update.set_at,
         update.set_by_run_id,
         0 if update.reset else consecutive_fail,
         0 if update.reset else consecutive_suspect,
         0 if update.reset else consecutive_empty,
         int(total_runs) + 1, reset_at, reset_count, target_id))


def _bump_counters(conn: sqlite3.Connection, target_id: int, record: RunRecord) -> None:
    row = conn.execute(
        "SELECT total_runs FROM fetch_baselines WHERE target_id=? AND scope='target'"
        " AND field=''", (target_id,)).fetchone()
    if row is None:
        return
    conn.execute(
        "UPDATE fetch_baselines SET consecutive_fail=?, consecutive_suspect=?,"
        " consecutive_empty=?, total_runs=? WHERE target_id=? AND scope='target'"
        " AND field=''",
        (record.consecutive_fail, record.consecutive_suspect, record.consecutive_empty,
         int(row[0]) + 1, target_id))


def record_run(db: Path | str, record: RunRecord, *, expect_head: str | None = None,
               chain_tail: int = 50) -> RecordResult:
    """한 트랜잭션으로 run·extracts·findings·기준선·감사 체인을 쓴다(§4.4)."""
    from .models import TargetError
    path = Path(db)
    with closing(connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            target = conn.execute("SELECT target_id FROM fetch_targets WHERE name=?",
                                  (record.target,)).fetchone()
            if target is None:
                raise TargetError(f"target {record.target!r} is not registered",
                                  code="FS-T001", hint="init --register")
            target_id = int(target[0])
            contract_row = conn.execute(
                "SELECT contract_id FROM fetch_contracts WHERE sha256=?",
                (record.contract_sha256,)).fetchone()
            if contract_row is None:
                raise LedgerError("contract is not registered in the ledger",
                                  code="FS-L001", hint="run init --register first")
            contract_id = contract_row[0]
            seq = int(conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM fetch_runs WHERE target_id=?",
                (target_id,)).fetchone()[0])
            if expect_head is not None:
                ok, head, _checked, _broken, reason = _verify_full(conn)
                if not ok or head != expect_head:
                    raise IntegrityError_("ledger chain does not match --expect-head",
                                          code="FS-L011", detail=reason or "head_mismatch")
            else:
                ok, _head, reason = verify_tail(conn, chain_tail)
                if not ok:
                    raise IntegrityError_("ledger chain tail is broken",
                                          code="FS-L011", detail=reason)
            previous = conn.execute(
                "SELECT body_sha256 FROM fetch_runs WHERE target_id=? AND seq=?",
                (target_id, seq - 1)).fetchone()
            same_content = bool(previous is not None and previous[0]
                                and record.body_sha256
                                and previous[0] == record.body_sha256)
            primary = record.primary_code or ""
            cursor = conn.execute(
                "INSERT INTO fetch_runs(target_id, seq, mode, started_at, finished_at,"
                " elapsed_ms, source, final_url, http_status, redirect_count,"
                " content_type, encoding, bytes_raw, bytes_body, body_sha256, truncated,"
                " contract_id, contract_sha256, policy_sha256, item_count, anchor_count,"
                " anchor_hash, structure_sha256, item_keys_json, methods_json,"
                " fields_missing, verdict, exit_code, primary_code, codes_json,"
                " block_count, warn_count, info_count, accepted_count, baseline_run_id,"
                " baseline_item_count, count_delta_ratio, anchor_jaccard,"
                " consecutive_fail, consecutive_suspect, consecutive_empty,"
                " needs_attention, same_content, integrity_blocked, tool_version,"
                " schema_version, args_json, warnings_json, error_code)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                "?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (target_id, seq, record.mode, record.started_at, record.finished_at,
                 record.elapsed_ms, record.source[:2048], record.final_url,
                 record.http_status, record.redirect_count, record.content_type,
                 record.encoding, record.bytes_raw, record.bytes_body,
                 record.body_sha256, 1 if record.truncated else 0, contract_id,
                 record.contract_sha256, record.policy_sha256, record.item_count,
                 record.anchor_count, record.anchor_hash, record.structure_sha256,
                 canonical_json(list(record.item_keys)),
                 canonical_json(dict(record.methods)), record.fields_missing,
                 record.verdict, record.exit_code, primary,
                 canonical_json(sorted(set(record.codes))), record.block_count,
                 record.warn_count, record.info_count, record.accepted_count,
                 record.baseline_run_id, record.baseline_item_count,
                 record.count_delta_ratio, record.anchor_jaccard,
                 record.consecutive_fail, record.consecutive_suspect,
                 record.consecutive_empty, 1 if record.needs_attention else 0,
                 1 if same_content else 0, 1 if record.integrity_blocked else 0,
                 TOOL_VERSION, SCHEMA_VERSION, canonical_json(dict(record.args)),
                 canonical_json(list(record.warnings)), record.error_code))
            run_id = int(cursor.lastrowid)
            _insert_extracts(conn, run_id, record.extracts)
            _insert_findings(conn, run_id, record.findings, record.finished_at)
            if record.update_baseline is not None:
                update = BaselineUpdate(**{**{f: getattr(record.update_baseline, f)
                                              for f in record.update_baseline.__slots__},
                                           "set_by_run_id": run_id})
                _upsert_baseline(conn, target_id, update,
                                 consecutive_fail=record.consecutive_fail,
                                 consecutive_suspect=record.consecutive_suspect,
                                 consecutive_empty=record.consecutive_empty)
            else:
                _bump_counters(conn, target_id, record)
            _seq, head = append_audit(conn, at=record.finished_at, kind="check",
                                      run_id=run_id, subject=record.verdict,
                                      detail={"exit": record.exit_code,
                                              "codes": sorted(set(record.codes)),
                                              "seq": seq}, now_id=record.finished_at)
            conn.execute("COMMIT")
            return RecordResult(run_id=run_id, seq=seq, recorded=True, chain_head=head,
                                same_content=same_content)
        except (SQLIntegrityError, sqlite3.OperationalError) as exc:
            conn.execute("ROLLBACK")
            raise LedgerError(f"ledger write failed: {exc}", code="FS-L012",
                              hint="retry the command") from exc
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def record_replay(db: Path | str, *, run_id: int, verdict: str, at: str,
                  expect_head: str | None = None) -> RecordResult:
    path = Path(db)
    with closing(connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if expect_head is not None:
                ok, head_now, _checked, _broken, reason = _verify_full(conn)
                if not ok or head_now != expect_head:
                    raise IntegrityError_("ledger chain does not match --expect-head",
                                          code="FS-L011", detail=reason or "head_mismatch")
            row = conn.execute("SELECT target_id, seq, same_content FROM fetch_runs"
                               " WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise LedgerError(f"run {run_id} not found", code="FS-L001")
            _seq, head = append_audit(conn, at=at, kind="replay", run_id=run_id,
                                      subject=verdict, detail={"run_id": run_id},
                                      now_id=at)
            conn.execute("COMMIT")
            return RecordResult(run_id=run_id, seq=int(row[1]), recorded=False,
                                chain_head=head, same_content=bool(row[2]))
        except BaseException:
            conn.execute("ROLLBACK")
            raise


# ---------------------------------------------------------------------------
# 조회
# ---------------------------------------------------------------------------
def load_baseline(db: Path | str, target: str) -> BaselineState:
    path = Path(db)
    if not path.exists():
        return BaselineState.empty()
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_baselines" not in tables:
            return BaselineState.empty()
        row = conn.execute(
            "SELECT b.* FROM fetch_baselines b JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? AND b.scope='target'", (target,)).fetchone()
        if row is None:
            return BaselineState.empty()
        return BaselineState(
            present=True, set_at=row["set_at"], set_by_run_id=row["set_by_run_id"],
            item_count=row["item_count"], anchor_hash=row["anchor_hash"],
            structure_sha256=row["structure_sha256"],
            item_keys=tuple(json.loads(row["item_keys_json"] or "[]")),
            value_stats=json.loads(row["value_stats_json"] or "{}"),
            field_presence=json.loads(row["field_presence_json"] or "{}"),
            last_ok_at=row["last_ok_at"], last_ok_run_id=row["last_ok_run_id"],
            consecutive_fail=row["consecutive_fail"],
            consecutive_suspect=row["consecutive_suspect"],
            consecutive_empty=row["consecutive_empty"],
            total_runs=row["total_runs"], reset_at=row["reset_at"],
            reset_count=row["reset_count"])


def load_field_baselines(db: Path | str, target: str) -> Mapping[str, Mapping[str, Any]]:
    path = Path(db)
    if not path.exists():
        return {}
    with closing(connect(path, readonly=True)) as conn:
        rows = conn.execute(
            "SELECT b.field, b.value_stats_json FROM fetch_baselines b"
            " JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? AND b.scope='field'", (target,)).fetchall()
        return {row[0]: json.loads(row[1] or "{}") for row in rows}


def recent_runs(db: Path | str, target: str, n: int) -> tuple[SummaryRun, ...]:
    path = Path(db)
    if not path.exists():
        return ()
    with closing(connect(path, readonly=True)) as conn:
        rows = conn.execute(
            "SELECT r.run_id, r.finished_at, r.exit_code, r.item_count, r.body_sha256,"
            " r.same_content FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? ORDER BY r.seq DESC LIMIT ?", (target, int(n))).fetchall()
        if not rows:
            return ()
        ids = [int(row[0]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        values: dict[int, dict[str, dict[str, str]]] = {rid: {} for rid in ids}
        for entry in conn.execute(
                f"SELECT run_id, field, item_key, value_norm FROM fetch_extracts"
                f" WHERE run_id IN ({placeholders}) AND absent=0", ids):
            values[int(entry[0])].setdefault(entry[1], {})[entry[2]] = entry[3] or ""
        return tuple(
            SummaryRun(run_id=int(row[0]), at=row[1], exit=Exit(int(row[2])),
                       item_count=int(row[3]), body_sha256=row[4] or "",
                       values=values[int(row[0])], same_content=bool(row[5]))
            for row in rows)


def find_run_by_input(db: Path | str, target: str, body_sha256: str,
                      contract_sha256: str) -> int | None:
    path = Path(db)
    if not path.exists():
        return None
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_runs" not in tables:
            return None
        row = conn.execute(
            "SELECT r.run_id FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? AND r.body_sha256=? AND r.contract_sha256=?"
            " ORDER BY r.seq DESC LIMIT 1",
            (target, body_sha256, contract_sha256)).fetchone()
        return int(row[0]) if row else None


def next_seq(db: Path | str, target_id: int) -> int:
    with closing(connect(Path(db), readonly=True)) as conn:
        return int(conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM fetch_runs WHERE target_id=?",
            (target_id,)).fetchone()[0])


def load_report(db: Path | str, run_id: int) -> Report:
    path = Path(db)
    with closing(connect(path, readonly=True)) as conn:
        row = conn.execute(
            "SELECT r.*, t.name AS target_name, c.name AS contract_name"
            " FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
            " JOIN fetch_contracts c USING (contract_id) WHERE r.run_id=?",
            (int(run_id),)).fetchone()
        if row is None:
            raise LedgerError(f"run {run_id} not found", code="FS-L001")
        findings = []
        for entry in conn.execute(
                "SELECT * FROM fetch_findings WHERE run_id=? ORDER BY code, finding_id",
                (int(run_id),)):
            findings.append(Finding(
                code=entry["code"], exit=Exit(entry["exit_code"]),
                severity=Severity(entry["severity"]), sub_code=entry["sub_code"],
                detail=entry["detail"], field=entry["field"],
                item_index=entry["item_index"], evidence_ref=entry["evidence_ref"],
                policy_key=entry["policy_key"], accepted=bool(entry["accepted"]),
                accept_reason=entry["accept_reason"], finding_id=entry["finding_id"]))
        exit_code = Exit(int(row["exit_code"]))
        return Report(
            generated_at=row["finished_at"], target=row["target_name"],
            contract=f"{row['contract_name']}@{row['contract_sha256'][:8]}",
            exit=exit_code, verdict=verdict_for(int(exit_code)),
            primary_code=row["primary_code"] or None,
            codes=tuple(json.loads(row["codes_json"] or "[]")),
            findings=tuple(findings), run_id=int(run_id),
            recorded=True, chain_head=None,
            warnings=tuple(json.loads(row["warnings_json"] or "[]")),
            needs_attention=bool(row["needs_attention"]),
            integrity_blocked=bool(row["integrity_blocked"]),
            seq=int(row["seq"]))


def history(db: Path | str, *, target: str | None, last: int = 20, drift: bool = False,
            accepted: bool = False) -> HistoryTable:
    path = Path(db)
    if not path.exists():
        return HistoryTable(target=target or "", contract="", rows=())
    with closing(connect(path, readonly=True)) as conn:
        row = conn.execute(
            "SELECT t.name, c.name AS contract_name, c.sha256 AS contract_sha"
            " FROM fetch_targets t JOIN fetch_contracts c USING (contract_id)"
            " WHERE t.name=?", (target,)).fetchone() if target else None
        contract_label = f"{row['contract_name']}@{row['contract_sha'][:8]}" if row else ""
        if target:
            rows = conn.execute(
                "SELECT r.seq, r.finished_at, r.mode, r.http_status, r.item_count,"
                " r.anchor_count, r.exit_code, r.verdict, r.primary_code, r.codes_json,"
                " r.elapsed_ms, r.consecutive_fail, r.needs_attention, r.same_content"
                " FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
                " WHERE t.name=? ORDER BY r.seq DESC LIMIT ?", (target, int(last))
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT r.seq, r.finished_at, r.mode, r.http_status, r.item_count,"
                " r.anchor_count, r.exit_code, r.verdict, r.primary_code, r.codes_json,"
                " r.elapsed_ms, r.consecutive_fail, r.needs_attention, r.same_content"
                " FROM fetch_runs r ORDER BY r.run_id DESC LIMIT ?", (int(last),)
            ).fetchall()
        history_rows = tuple(
            HistoryRow(seq=int(item[0]), at=item[1], mode=item[2],
                       http_status=item[3], item_count=int(item[4]),
                       anchor_count=int(item[5]), exit_code=int(item[6]),
                       verdict=item[7], primary_code=item[8] or "",
                       codes=tuple(json.loads(item[9] or "[]")),
                       elapsed_ms=int(item[10]), consecutive_fail=int(item[11]),
                       needs_attention=bool(item[12]), same_content=bool(item[13]))
            for item in rows)
        baseline = load_baseline(path, target) if target else None
        drift_metrics_obj: DriftMetrics | None = None
        field_missing: list[tuple[int, str, int]] = []
        if drift and target and baseline is not None and baseline.present:
            last_row = conn.execute(
                "SELECT r.item_count, r.anchor_hash, r.structure_sha256"
                " FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
                " WHERE t.name=? ORDER BY r.seq DESC LIMIT 1", (target,)).fetchone()
            if last_row is not None:
                ratio = None
                if baseline.item_count > 0:
                    ratio = abs(int(last_row[0]) - baseline.item_count) / baseline.item_count
                drift_metrics_obj = DriftMetrics(
                    count_ratio=ratio, anchor_jaccard=None,
                    structure_changed=(last_row[2] or "") != baseline.structure_sha256)
            for entry in conn.execute(
                    "SELECT r.seq, f.field, COUNT(*) FROM fetch_findings f"
                    " JOIN fetch_runs r USING (run_id) JOIN fetch_targets t USING (target_id)"
                    " WHERE t.name=? AND f.code='F002' AND f.field IS NOT NULL"
                    " GROUP BY r.seq, f.field ORDER BY r.seq DESC LIMIT 20", (target,)):
                field_missing.append((int(entry[0]), entry[1], int(entry[2])))
        artifact_row = conn.execute(
            "SELECT s.rel_path FROM fetch_snapshots s JOIN fetch_runs r USING (run_id)"
            " JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? AND s.pruned_at IS NULL"
            " ORDER BY s.snapshot_id DESC LIMIT 1", (target,)).fetchone() if target else None
        accepted_rows: list[tuple[int, str, str, str]] = []
        if accepted and target:
            for entry in conn.execute(
                    "SELECT r.seq, f.code, f.sub_code, f.accept_reason FROM fetch_findings f"
                    " JOIN fetch_runs r USING (run_id) JOIN fetch_targets t USING (target_id)"
                    " WHERE t.name=? AND f.accepted=1 ORDER BY r.seq DESC LIMIT 20",
                    (target,)):
                accepted_rows.append((int(entry[0]), entry[1], entry[2], entry[3] or ""))
    return HistoryTable(target=target or "", contract=contract_label,
                        rows=history_rows, baseline=baseline,
                        drift=drift_metrics_obj,
                        artifact=artifact_row[0] if artifact_row else None,
                        field_missing=tuple(field_missing),
                        accepted=tuple(accepted_rows))


def accepted_stats(db: Path | str, last: int = 200) -> tuple[int, int]:
    path = Path(db)
    if not path.exists():
        return 0, 0
    with closing(connect(path, readonly=True)) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(accepted),0), COUNT(*) FROM ("
            " SELECT accepted FROM fetch_findings ORDER BY created_at DESC LIMIT ?)",
            (int(last),)).fetchone()
        return int(row[0] or 0), int(row[1] or 0)


# ---------------------------------------------------------------------------
# 스냅샷 (§4.7)
# ---------------------------------------------------------------------------
def _ext_for(content_type: str | None) -> str:
    if not content_type:
        return "bin"
    lowered = content_type.split(";")[0].strip().lower()
    if lowered in ("text/html", "application/xhtml+xml"):
        return "html"
    if lowered in ("application/json", "application/ld+json"):
        return "json"
    if lowered == "text/csv":
        return "csv"
    if lowered in ("application/xml", "text/xml"):
        return "xml"
    return "bin"


def _write_atomic_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{random.randrange(1 << 30)}")
    last_error: Exception | None = None
    for attempt, delay in enumerate((0.0, 0.01, 0.05, 0.2)):
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            if os.name != "nt":
                try:
                    os.chmod(path, mode)
                except OSError:
                    pass
            return
        except OSError as exc:
            last_error = exc
            time.sleep(delay)
            try:
                tmp.unlink()
            except OSError:
                pass
    raise StoreError(f"atomic write failed: {last_error}", code="FS-S008")


def register_snapshot(db: Path | str, *, run_id: int, snapshot_root: Path, root: Path,
                      body: bytes, sha256: str, content_type: str | None,
                      policy: Mapping[str, Any], now: str, dry_run: bool = False,
                      target: str | None = None, seq: int | None = None,
                      url: str | None = None, contract: str | None = None
                      ) -> SnapshotResult:
    from .models import InputError
    if dry_run:
        rel_name = f"{sha256[:16]}.{_ext_for(content_type)}"
        rel = str(PurePosixPath(rel_name))
        return SnapshotResult(snapshot_id=0, path=Path(snapshot_root) / rel_name,
                              rel_path=rel, reused=False)
    snapshot_root = Path(snapshot_root)
    try:
        resolved_root = Path(os.path.realpath(str(snapshot_root)))
        allowed_root = Path(os.path.realpath(str(root)))
        try:
            inside = os.path.commonpath([os.path.normcase(str(resolved_root)),
                                         os.path.normcase(str(allowed_root))])
        except ValueError:
            inside = ""
        # 접두사 비교는 `root/sub`와 `root/subx`를 구분하지 못한다 — commonpath를 쓴다(§12.3).
        if inside != os.path.normcase(str(allowed_root)):
            raise InputError("snapshot directory is outside --root", code="FS-S009")
    except InputError:
        raise
    name = f"{sha256[:16]}.{_ext_for(content_type)}"
    absolute = snapshot_root / name
    try:
        rel_path = PurePosixPath(os.path.relpath(str(absolute),
                                                 str(Path(root)))).as_posix()
        if rel_path.startswith(".."):
            rel_path = name
    except ValueError:                                       # pragma: no cover
        rel_path = name
    with closing(connect(Path(db))) as conn:
        existing = conn.execute(
            "SELECT snapshot_id FROM fetch_snapshots WHERE rel_path=? AND body_sha256=?",
            (rel_path, sha256)).fetchone()
        if existing is not None and absolute.exists():
            return SnapshotResult(snapshot_id=int(existing[0]), path=absolute,
                                  rel_path=rel_path, reused=True)
        _write_atomic_bytes(absolute, body)
        sidecar = {
            "schema": "fs-snapshot/1", "sha256": sha256, "bytes": len(body),
            "content_type": content_type, "target": target, "run_id": run_id,
            "seq": seq, "url": url, "saved_at": now, "contract": contract,
        }
        _write_atomic_bytes(absolute.with_suffix(".json"),
                            json.dumps(sidecar, ensure_ascii=False,
                                       indent=1).encode("utf-8"))
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                "INSERT INTO fetch_snapshots(run_id, rel_path, body_sha256, bytes,"
                " content_type, saved_at) VALUES (?,?,?,?,?,?)",
                (run_id, rel_path, sha256, len(body), content_type, now))
            snapshot_id = int(cursor.lastrowid)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        pruned = _prune_snapshots(conn, snapshot_root, policy, now)
    return SnapshotResult(snapshot_id=snapshot_id, path=absolute, rel_path=rel_path,
                          reused=False, pruned=tuple(pruned))


def _prune_snapshots(conn: sqlite3.Connection, snapshot_root: Path,
                     policy: Mapping[str, Any], now: str) -> list[str]:
    from . import policy as pol
    keep = int(pol.get(policy, "snapshot.keep_last", 20))
    max_mb = int(pol.get(policy, "snapshot.max_total_mb", 200))
    pruned: list[str] = []
    rows = conn.execute(
        "SELECT snapshot_id, rel_path, bytes FROM fetch_snapshots"
        " WHERE pruned_at IS NULL ORDER BY snapshot_id DESC").fetchall()
    total = sum(int(row[2]) for row in rows)
    keep_ids = {int(row[0]) for row in rows[:keep]}
    for row in rows:
        snapshot_id, rel_path, size = int(row[0]), row[1], int(row[2])
        too_many = snapshot_id not in keep_ids
        too_large = total > max_mb * 1024 * 1024
        if not (too_many or too_large):
            continue
        conn.execute("UPDATE fetch_snapshots SET pruned_at=? WHERE snapshot_id=?",
                     (now, snapshot_id))
        total -= size
        pruned.append(rel_path)
        others = conn.execute(
            "SELECT 1 FROM fetch_snapshots WHERE rel_path=? AND pruned_at IS NULL LIMIT 1",
            (rel_path,)).fetchone()
        if others is None:
            base_path = Path(rel_path)
            if not base_path.is_absolute():
                base_path = Path(snapshot_root) / Path(rel_path).name
            for candidate in (base_path, base_path.with_suffix(".json")):
                try:
                    candidate.unlink()
                except OSError:
                    pass
    return pruned


# ---------------------------------------------------------------------------
# robots 캐시·요율
# ---------------------------------------------------------------------------
def get_robots(db: Path | str, host: str, ua: str) -> RobotsRow | None:
    path = Path(db)
    if not path.exists():
        return None
    with closing(connect(path, readonly=True)) as conn:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "fetch_robots" not in tables:
            return None
        row = conn.execute("SELECT * FROM fetch_robots WHERE host=? AND ua=?",
                           (host, ua)).fetchone()
        if row is None:
            return None
        return RobotsRow(host=row["host"], ua=row["ua"], fetched_at=row["fetched_at"],
                         expires_at=row["expires_at"], http_status=row["http_status"],
                         body_sha256=row["body_sha256"], allow_all=bool(row["allow_all"]),
                         disallow_all=bool(row["disallow_all"]),
                         crawl_delay=row["crawl_delay"],
                         rules=tuple((bool(a), p) for a, p in
                                     json.loads(row["rules_json"] or "[]")),
                         last_fetch_at=row["last_fetch_at"], error=row["error"])


def put_robots(db: Path | str, row: RobotsRow) -> None:
    with closing(connect(Path(db))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO fetch_robots(host, ua, fetched_at, http_status, body_sha256,"
                " allow_all, disallow_all, crawl_delay, rules_json, expires_at,"
                " last_fetch_at, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(host, ua) DO UPDATE SET fetched_at=excluded.fetched_at,"
                " http_status=excluded.http_status, body_sha256=excluded.body_sha256,"
                " allow_all=excluded.allow_all, disallow_all=excluded.disallow_all,"
                " crawl_delay=excluded.crawl_delay, rules_json=excluded.rules_json,"
                " expires_at=excluded.expires_at, error=excluded.error",
                (row.host[:255], row.ua[:200], row.fetched_at, row.http_status,
                 row.body_sha256, 1 if row.allow_all else 0,
                 1 if row.disallow_all else 0, row.crawl_delay,
                 canonical_json([[bool(a), p] for a, p in row.rules]),
                 row.expires_at, row.last_fetch_at, row.error))
            conn.execute("COMMIT")
        except SQLIntegrityError as exc:
            conn.execute("ROLLBACK")
            raise LedgerError(f"robots row rejected: {exc}", code="FS-L012") from exc
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def robots_table_present(db: Path | str) -> bool:
    """`fetch_robots` 표가 있는지 — 없는 원장(dry-run·첫 체크아웃)에 쓰지 않으려고 본다."""
    path = Path(db)
    if not path.exists():
        return False
    try:
        with closing(connect(path, readonly=True)) as conn:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError:
        return False
    return "fetch_robots" in tables


def ensure_robots_row(db: Path | str, host: str, ua: str, now: str) -> RobotsRow | None:
    """`robots=off`에도 요율 강제를 위한 행은 만든다(§9.5).

    `expires_at=now`로 두어 다음 strict 실행이 이 행을 캐시로 쓰지 않는다.
    원장이 아직 없거나 우리 스키마가 아니면 아무것도 하지 않는다(no-record 경로).
    """
    path = Path(db)
    if not robots_table_present(path):
        return None
    try:
        put_robots(path, RobotsRow(host=host[:255], ua=ua[:200], fetched_at=now,
                                   expires_at=now, allow_all=False,
                                   disallow_all=False, rules=(), last_fetch_at=None))
    except (sqlite3.DatabaseError, LedgerError):
        return None
    return get_robots(path, host, ua)


def touch_host(db: Path | str, host: str, ua: str, at: str, min_interval_s: float,
               crawl_delay: float | None = None) -> None:
    """`last_fetch_at`을 `BEGIN IMMEDIATE` 안에서 갱신한다(프로세스 간 요율, §9.5)."""
    from .models import RateLimited
    path = Path(db)
    if not path.exists():
        return
    with closing(connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT last_fetch_at FROM fetch_robots WHERE host=? AND ua=?",
                               (host, ua)).fetchone()
            wait = 0.0
            if row is not None and row[0]:
                elapsed = (parse_ts(at) - parse_ts(row[0])).total_seconds()
                needed = max(float(min_interval_s), float(crawl_delay or 0.0))
                wait = max(0.0, needed - elapsed)
                if wait > 0:
                    raise RateLimited(wait)
            conn.execute("UPDATE fetch_robots SET last_fetch_at=? WHERE host=? AND ua=?",
                         (at, host, ua))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


# ---------------------------------------------------------------------------
# 기준선 명령
# ---------------------------------------------------------------------------
def reset_baseline(db: Path | str, target: str, *, at: str, reason: str) -> None:
    with closing(connect(Path(db))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT b.target_id, b.reset_count FROM fetch_baselines b"
                " JOIN fetch_targets t USING (target_id)"
                " WHERE t.name=? AND b.scope='target'", (target,)).fetchone()
            if row is None:
                raise LedgerError(f"no baseline for target {target!r}", code="FS-L020",
                                  hint="run baseline set first")
            conn.execute(
                "UPDATE fetch_baselines SET consecutive_fail=0, consecutive_suspect=0,"
                " consecutive_empty=0, reset_at=?, reset_count=? WHERE target_id=?"
                " AND scope='target' AND field=''",
                (at, int(row[1]) + 1, int(row[0])))
            append_audit(conn, at=at, kind="baseline", run_id=None,
                         subject=f"reset:{target}", detail={"reason": reason},
                         now_id=at)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def set_baseline_from_run(db: Path | str, target: str, *, run_id: int, at: str,
                          reason: str, rebuild: bool = False) -> None:
    with closing(connect(Path(db))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            target_row = conn.execute("SELECT target_id FROM fetch_targets WHERE name=?",
                                      (target,)).fetchone()
            if target_row is None:
                raise LedgerError(f"target {target!r} not found", code="FS-L001")
            run = conn.execute("SELECT * FROM fetch_runs WHERE run_id=? AND target_id=?",
                               (int(run_id), int(target_row[0]))).fetchone()
            if run is None:
                raise LedgerError(f"run {run_id} not found for {target!r}", code="FS-L001")
            existing = conn.execute(
                "SELECT value_stats_json, reset_count FROM fetch_baselines"
                " WHERE target_id=? AND scope='target' AND field=''",
                (int(target_row[0]),)).fetchone()
            stats = "{}" if rebuild or existing is None else existing[0]
            reset_count = (int(existing[1]) + 1) if existing is not None else 0
            conn.execute(
                "INSERT INTO fetch_baselines(target_id, scope, field, set_at, set_by_run_id,"
                " item_count, anchor_hash, structure_sha256, item_keys_json,"
                " field_presence_json, value_stats_json, last_ok_at, last_ok_run_id,"
                " consecutive_fail, consecutive_suspect, consecutive_empty, total_runs,"
                " reset_at, reset_count) VALUES (?,'target','',?,?,?,?,?,?,?,?,?,?,0,0,0,1,?,?)"
                " ON CONFLICT(target_id, scope, field) DO UPDATE SET set_at=excluded.set_at,"
                " set_by_run_id=excluded.set_by_run_id, item_count=excluded.item_count,"
                " anchor_hash=excluded.anchor_hash,"
                " structure_sha256=excluded.structure_sha256,"
                " item_keys_json=excluded.item_keys_json,"
                " field_presence_json=excluded.field_presence_json,"
                " value_stats_json=excluded.value_stats_json,"
                " last_ok_at=excluded.last_ok_at, last_ok_run_id=excluded.last_ok_run_id,"
                " consecutive_fail=0, consecutive_suspect=0, consecutive_empty=0,"
                " reset_at=excluded.reset_at, reset_count=excluded.reset_count",
                (int(target_row[0]), at, int(run_id), int(run["item_count"]),
                 run["anchor_hash"] or "", run["structure_sha256"] or "",
                 run["item_keys_json"] or "[]", "{}", stats, at, int(run_id), at,
                 reset_count))
            member = {"reason": reason, "from_run": int(run_id), "rebuild": rebuild}
            append_audit(conn, at=at, kind="baseline", run_id=int(run_id),
                         subject=f"set:{target}", detail=member, now_id=at)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def fix_meta(db: Path | str, key: str, value: str, *, at: str, reason: str,
             kind: str = "policy") -> None:
    with closing(connect(Path(db))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            old = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            conn.execute("UPDATE meta SET value=?, updated_at=? WHERE key=?",
                         (value, at, key))
            append_audit(conn, at=at, kind=kind, run_id=None, subject=f"meta:{key}",
                         detail={"old": old[0] if old else None, "new": value,
                                 "reason": reason}, now_id=at)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
