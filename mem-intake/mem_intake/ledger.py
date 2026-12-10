"""ledger.py — SQLite WAL 원장: DDL·식별·연결·append-only·mi-chain/1·조회·기록·내보내기."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .models import (
    APPLICATION_ID, BUSY_RETRIES, BUSY_TIMEOUT_MS, CHAIN_VERSION, SCHEMA_VERSION,
    TOOL_NAME, UTC_FMT, BatchReport, Candidate, CandidateKey, Decision, FactView,
    Finding, IntegrityError_, InternalError, Kind, LedgerError, NeighborRow,
    Neighborhood, Severity, StoreError, SourceText, Verdict, canonical_json,
    candidate_id_for, compute_expires_at, now_utc, source_id_for,
)

TABLES = ("meta", "mem_policies", "mem_sources", "mem_batches", "mem_candidates",
          "mem_accepted", "mem_rejected", "mem_supersedes", "audit_events")
VIEWS = ("v_current", "v_superseded", "v_slot_unretired", "v_source_usage")
TRIGGERS = (
    "trg_accepted_fts_ins",
    "trg_policies_no_update", "trg_policies_no_delete",
    "trg_sources_no_update", "trg_sources_no_delete",
    "trg_batches_no_update", "trg_batches_no_delete",
    "trg_candidates_no_update", "trg_candidates_no_delete",
    "trg_accepted_no_update", "trg_accepted_no_delete",
    "trg_rejected_no_update", "trg_rejected_no_delete",
    "trg_supersedes_no_update", "trg_supersedes_no_delete",
    "trg_audit_no_update", "trg_audit_no_delete",
    "trg_meta_no_delete", "trg_meta_update_guard", "trg_meta_insert_guard",
)
TSGLOB = "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'"

CORE_STATEMENTS: tuple[str, ...] = (
    f"""
    CREATE TABLE IF NOT EXISTS meta (
      key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
      value      TEXT NOT NULL,
      updated_at TEXT NOT NULL CHECK (updated_at GLOB {TSGLOB})
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mem_policies (
      policy_id  TEXT PRIMARY KEY,
      name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
      sha256     TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
      source     TEXT NOT NULL,
      json       TEXT NOT NULL CHECK (length(json) <= 262144),
      created_at TEXT NOT NULL CHECK (created_at GLOB {g}),
      UNIQUE (sha256, name)
    )
    """.replace("{g}", TSGLOB),
    "CREATE INDEX IF NOT EXISTS idx_policies_sha ON mem_policies(sha256)",
    f"""
    CREATE TABLE IF NOT EXISTS mem_sources (
      source_id   TEXT NOT NULL CHECK (length(source_id) = 16 AND source_id NOT GLOB '*[^0-9a-f]*'),
      path        TEXT NOT NULL CHECK (length(path) BETWEEN 1 AND 1024),
      sha256      TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
      bytes       INTEGER NOT NULL CHECK (bytes >= 0),
      line_count  INTEGER NOT NULL CHECK (line_count >= 0),
      first_seen_at TEXT NOT NULL CHECK (first_seen_at GLOB {TSGLOB}),
      PRIMARY KEY (source_id, sha256)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sources_path ON mem_sources(path)",
    f"""
    CREATE TABLE IF NOT EXISTS mem_batches (
      batch_id       TEXT PRIMARY KEY CHECK (length(batch_id) BETWEEN 10 AND 40),
      content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
      form           TEXT NOT NULL CHECK (form IN ('json','jsonl','args')),
      input_path     TEXT CHECK (input_path IS NULL OR length(input_path) <= 1024),
      candidates     INTEGER NOT NULL CHECK (candidates >= 1),
      accepted       INTEGER NOT NULL DEFAULT 0 CHECK (accepted >= 0),
      superseded     INTEGER NOT NULL DEFAULT 0 CHECK (superseded >= 0),
      duplicates     INTEGER NOT NULL DEFAULT 0 CHECK (duplicates >= 0),
      rejected       INTEGER NOT NULL DEFAULT 0 CHECK (rejected >= 0),
      warnings       INTEGER NOT NULL DEFAULT 0 CHECK (warnings >= 0),
      exit_code      INTEGER NOT NULL CHECK (exit_code IN (0,10,20)),
      strict_escalated INTEGER NOT NULL DEFAULT 0 CHECK (strict_escalated IN (0,1)),
      policy_id      TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
      tool_version   TEXT NOT NULL,
      schema_version INTEGER NOT NULL,
      at             TEXT NOT NULL CHECK (at GLOB {TSGLOB}),
      elapsed_ms     INTEGER NOT NULL CHECK (elapsed_ms >= 0),
      UNIQUE (content_sha256, batch_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_batches_at ON mem_batches(at DESC, batch_id)",
    f"""
    CREATE TABLE IF NOT EXISTS mem_candidates (
      batch_id      TEXT NOT NULL REFERENCES mem_batches(batch_id) ON DELETE RESTRICT,
      seq           INTEGER NOT NULL CHECK (seq >= 1),
      candidate_id  TEXT NOT NULL UNIQUE
                    CHECK (length(candidate_id) = 16 AND candidate_id NOT GLOB '*[^0-9a-f]*'),
      subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
      subject_key   TEXT NOT NULL CHECK (length(subject_key) BETWEEN 1 AND 200),
      claim         TEXT NOT NULL CHECK (length(claim) BETWEEN 1 AND 2000),
      claim_norm    TEXT NOT NULL CHECK (length(claim_norm) BETWEEN 1 AND 2000),
      claim_sha256  TEXT NOT NULL CHECK (length(claim_sha256) = 64),
      kind          TEXT NOT NULL CHECK (kind IN ('rule','plan','trap','preference','fact','state')),
      layer_req     TEXT NOT NULL CHECK (layer_req IN ('L0','L1','L2','L3')),
      confidence    TEXT NOT NULL CHECK (confidence IN ('verified','inferred','unverified')),
      source_id     TEXT CHECK (source_id IS NULL OR length(source_id) = 16),
      source_path   TEXT CHECK (source_path IS NULL OR length(source_path) <= 1024),
      source_quote  TEXT CHECK (source_quote IS NULL OR length(source_quote) <= 4000),
      source_line   INTEGER CHECK (source_line IS NULL OR source_line >= 1),
      source_sha256 TEXT CHECK (source_sha256 IS NULL OR length(source_sha256) = 64),
      verified_at   TEXT NOT NULL CHECK (verified_at GLOB {TSGLOB}),
      ttl_days      INTEGER CHECK (ttl_days IS NULL OR ttl_days BETWEEN 0 AND 3650),
      supersedes    TEXT CHECK (supersedes IS NULL OR length(supersedes) = 16),
      tags_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(tags_json) <= 1024),
      re_readable   TEXT CHECK (re_readable IS NULL OR length(re_readable) <= 200),
      unknowns      TEXT CHECK (unknowns IS NULL OR length(unknowns) <= 500),
      note          TEXT CHECK (note IS NULL OR length(note) <= 500),
      simhash       TEXT NOT NULL CHECK (length(simhash) = 16 AND simhash NOT GLOB '*[^0-9a-f]*'),
      raw_sha256    TEXT NOT NULL CHECK (length(raw_sha256) = 64),
      raw_json      TEXT NOT NULL CHECK (length(raw_json) <= 65536),
      received_at   TEXT NOT NULL CHECK (received_at GLOB {TSGLOB}),
      PRIMARY KEY (batch_id, seq),
      FOREIGN KEY (source_id, source_sha256) REFERENCES mem_sources(source_id, sha256)
        ON DELETE RESTRICT,
      CHECK (source_id IS NOT NULL OR source_sha256 IS NULL)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_candidates_slot  ON mem_candidates(subject_key, kind)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_claim ON mem_candidates(claim_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_src   ON mem_candidates(source_id)",
    f"""
    CREATE TABLE IF NOT EXISTS mem_accepted (
      id            TEXT PRIMARY KEY
                    CHECK (length(id) = 16 AND id NOT GLOB '*[^0-9a-f]*'),
      candidate_id  TEXT UNIQUE REFERENCES mem_candidates(candidate_id) ON DELETE RESTRICT,
      origin        TEXT NOT NULL CHECK (origin IN ('intake','promote','demote')),
      subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
      subject_key   TEXT NOT NULL CHECK (length(subject_key) BETWEEN 1 AND 200),
      claim         TEXT NOT NULL CHECK (length(claim) BETWEEN 1 AND 2000),
      claim_norm    TEXT NOT NULL CHECK (length(claim_norm) BETWEEN 1 AND 2000),
      claim_sha256  TEXT NOT NULL CHECK (length(claim_sha256) = 64),
      kind          TEXT NOT NULL CHECK (kind IN ('rule','plan','trap','preference','fact','state')),
      layer         TEXT NOT NULL CHECK (layer IN ('L0','L1','L2','L3')),
      confidence    TEXT NOT NULL CHECK (confidence IN ('verified','inferred','unverified')),
      ttl_days      INTEGER CHECK (ttl_days IS NULL OR ttl_days BETWEEN 0 AND 3650),
      expires_at    TEXT CHECK (expires_at IS NULL OR expires_at GLOB {TSGLOB}),
      verified_at   TEXT NOT NULL CHECK (verified_at GLOB {TSGLOB}),
      created_at    TEXT NOT NULL CHECK (created_at GLOB {TSGLOB}),
      source_id     TEXT CHECK (source_id IS NULL OR length(source_id) = 16),
      source_path   TEXT CHECK (source_path IS NULL OR length(source_path) <= 1024),
      source_quote  TEXT CHECK (source_quote IS NULL OR length(source_quote) <= 4000),
      source_line   INTEGER CHECK (source_line IS NULL OR source_line >= 1),
      source_sha256 TEXT CHECK (source_sha256 IS NULL OR length(source_sha256) = 64),
      simhash       TEXT NOT NULL CHECK (length(simhash) = 16 AND simhash NOT GLOB '*[^0-9a-f]*'),
      tags_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(tags_json) <= 1024),
      unknowns      TEXT CHECK (unknowns IS NULL OR length(unknowns) <= 500),
      note          TEXT CHECK (note IS NULL OR length(note) <= 500),
      findings_json TEXT NOT NULL DEFAULT '[]' CHECK (length(findings_json) <= 16384),
      waivers_json  TEXT NOT NULL DEFAULT '[]' CHECK (length(waivers_json) <= 4096),
      policy_id     TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
      tool_version  TEXT NOT NULL,
      schema_version INTEGER NOT NULL,
      CHECK ((ttl_days IS NULL) = (expires_at IS NULL)),
      CHECK (expires_at IS NULL OR expires_at >= verified_at),
      CHECK (origin <> 'intake' OR candidate_id IS NOT NULL),
      FOREIGN KEY (source_id, source_sha256) REFERENCES mem_sources(source_id, sha256)
        ON DELETE RESTRICT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_accepted_slot    ON mem_accepted(subject_key, kind)",
    "CREATE INDEX IF NOT EXISTS idx_accepted_claim   ON mem_accepted(claim_sha256)",
    "CREATE INDEX IF NOT EXISTS idx_accepted_sim     ON mem_accepted(simhash)",
    "CREATE INDEX IF NOT EXISTS idx_accepted_src     ON mem_accepted(source_id)",
    "CREATE INDEX IF NOT EXISTS idx_accepted_expires ON mem_accepted(expires_at) "
    "WHERE expires_at IS NOT NULL",
    f"""
    CREATE TABLE IF NOT EXISTS mem_rejected (
      rejection_id  INTEGER PRIMARY KEY,
      candidate_id  TEXT NOT NULL UNIQUE REFERENCES mem_candidates(candidate_id)
                    ON DELETE RESTRICT,
      code          TEXT NOT NULL CHECK (length(code) BETWEEN 3 AND 24),
      family        TEXT NOT NULL CHECK (family IN ('Q1','Q2','Q3','X','C','T','DR','I')),
      severity      TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
      decision      TEXT NOT NULL CHECK (decision IN ('REJECT','DUPLICATE')),
      field         TEXT NOT NULL CHECK (length(field) <= 40),
      detail        TEXT NOT NULL CHECK (length(detail) <= 500),
      hint          TEXT CHECK (hint IS NULL OR length(hint) <= 500),
      existing_id   TEXT CHECK (existing_id IS NULL OR length(existing_id) = 16),
      similar_id    TEXT CHECK (similar_id IS NULL OR length(similar_id) = 16),
      hamming       INTEGER CHECK (hamming IS NULL OR hamming BETWEEN 0 AND 64),
      findings_json TEXT NOT NULL DEFAULT '[]' CHECK (length(findings_json) <= 16384),
      policy_id     TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
      created_at    TEXT NOT NULL CHECK (created_at GLOB {TSGLOB}),
      CHECK (decision <> 'REJECT' OR severity = 'BLOCK'),
      CHECK (decision <> 'DUPLICATE' OR severity IN ('INFO','WARN'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rejected_code  ON mem_rejected(code, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rejected_sim   ON mem_rejected(similar_id)",
    f"""
    CREATE TABLE IF NOT EXISTS mem_supersedes (
      old_id      TEXT PRIMARY KEY REFERENCES mem_accepted(id) ON DELETE RESTRICT,
      new_id      TEXT REFERENCES mem_accepted(id) ON DELETE RESTRICT,
      relation    TEXT NOT NULL CHECK (relation IN ('supersede','retire','promote','demote','merge')),
      reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 3 AND 24),
      reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
      at          TEXT NOT NULL CHECK (at GLOB {TSGLOB}),
      audit_seq   INTEGER CHECK (audit_seq IS NULL OR audit_seq >= 1),
      CHECK (new_id IS NULL OR new_id <> old_id),
      CHECK ((relation = 'retire' AND new_id IS NULL)
          OR (relation <> 'retire' AND (relation = 'merge' OR new_id IS NOT NULL)))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_supersedes_new ON mem_supersedes(new_id)",
    f"""
    CREATE TABLE IF NOT EXISTS audit_events (
      seq           INTEGER PRIMARY KEY,
      at            TEXT NOT NULL CHECK (at GLOB {TSGLOB}),
      kind          TEXT NOT NULL CHECK (kind IN (
                      'init','intake','reject','duplicate','supersede','retire','promote',
                      'demote','gc','drift','verify','export','doctor','rebuild_fts')),
      ref_kind      TEXT NOT NULL DEFAULT '' CHECK (ref_kind IN ('','batch','fact','rejection','source','policy')),
      ref_id        TEXT NOT NULL DEFAULT '' CHECK (length(ref_id) <= 64),
      subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
      detail_json   TEXT NOT NULL DEFAULT '{{}}' CHECK (length(detail_json) <= 8192),
      chain_version TEXT NOT NULL CHECK (chain_version = 'mi-chain/1'),
      prev_hash     TEXT NOT NULL CHECK (length(prev_hash) = 64 AND prev_hash NOT GLOB '*[^0-9a-f]*'),
      entry_hash    TEXT NOT NULL CHECK (length(entry_hash) = 64 AND entry_hash NOT GLOB '*[^0-9a-f]*')
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_kind ON audit_events(kind, seq DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_ref  ON audit_events(ref_kind, ref_id)",
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5(
      claim,
      subject,
      tags_json,
      content='mem_accepted',
      content_rowid='rowid',
      tokenize="unicode61 remove_diacritics 2",
      prefix='2 3'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_accepted_fts_ins
    AFTER INSERT ON mem_accepted
    BEGIN
      INSERT INTO mem_fts(rowid, claim, subject, tags_json)
      VALUES (new.rowid, new.claim, new.subject, new.tags_json);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_policies_no_update
    BEFORE UPDATE ON mem_policies
    BEGIN SELECT RAISE(ABORT, 'mem_policies is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_policies_no_delete
    BEFORE DELETE ON mem_policies
    BEGIN SELECT RAISE(ABORT, 'mem_policies is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_sources_no_update
    BEFORE UPDATE ON mem_sources
    BEGIN SELECT RAISE(ABORT, 'mem_sources is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_sources_no_delete
    BEFORE DELETE ON mem_sources
    BEGIN SELECT RAISE(ABORT, 'mem_sources is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_batches_no_update
    BEFORE UPDATE ON mem_batches
    BEGIN SELECT RAISE(ABORT, 'mem_batches is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_batches_no_delete
    BEFORE DELETE ON mem_batches
    BEGIN SELECT RAISE(ABORT, 'mem_batches is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_candidates_no_update
    BEFORE UPDATE ON mem_candidates
    BEGIN SELECT RAISE(ABORT, 'mem_candidates is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_candidates_no_delete
    BEFORE DELETE ON mem_candidates
    BEGIN SELECT RAISE(ABORT, 'mem_candidates is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_accepted_no_update
    BEFORE UPDATE ON mem_accepted
    BEGIN SELECT RAISE(ABORT, 'mem_accepted is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_accepted_no_delete
    BEFORE DELETE ON mem_accepted
    BEGIN SELECT RAISE(ABORT, 'mem_accepted is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_rejected_no_update
    BEFORE UPDATE ON mem_rejected
    BEGIN SELECT RAISE(ABORT, 'mem_rejected is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_rejected_no_delete
    BEFORE DELETE ON mem_rejected
    BEGIN SELECT RAISE(ABORT, 'mem_rejected is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_supersedes_no_update
    BEFORE UPDATE ON mem_supersedes
    BEGIN SELECT RAISE(ABORT, 'mem_supersedes is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_supersedes_no_delete
    BEFORE DELETE ON mem_supersedes
    BEGIN SELECT RAISE(ABORT, 'mem_supersedes is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
    BEFORE UPDATE ON audit_events
    BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
    BEFORE DELETE ON audit_events
    BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
    BEFORE DELETE ON meta
    BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
    BEFORE UPDATE ON meta
    WHEN NEW.key NOT IN ('chain_len', 'tool_version', 'updated_at')
    BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
    BEFORE INSERT ON meta
    WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len',
                         'db_identity','policy_default_sha')
    BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END
    """,
    """
    CREATE VIEW IF NOT EXISTS v_current AS
    SELECT a.* FROM mem_accepted a
    WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
    """,
    """
    CREATE VIEW IF NOT EXISTS v_superseded AS
    SELECT s.old_id, s.new_id, s.relation, s.reason_code, s.reason, s.at,
           o.subject, o.kind, o.claim AS old_claim, n.claim AS new_claim
    FROM mem_supersedes s
    JOIN mem_accepted o ON o.id = s.old_id
    LEFT JOIN mem_accepted n ON n.id = s.new_id
    """,
    """
    CREATE VIEW IF NOT EXISTS v_slot_unretired AS
    SELECT subject_key, kind, COUNT(*) AS unretired_rows, MIN(id) AS sample_id
    FROM v_current
    GROUP BY subject_key, kind
    """,
    """
    CREATE VIEW IF NOT EXISTS v_source_usage AS
    SELECT source_id, COUNT(*) AS facts, MIN(verified_at) AS first_verified,
           MAX(verified_at) AS last_verified
    FROM mem_accepted
    WHERE source_id IS NOT NULL
    GROUP BY source_id
    """,
)



# ==========================================================================
# 보조 레코드
# ==========================================================================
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
class BatchRow:
    batch_id: str
    content_sha256: str
    exit_code: int
    accepted: int
    superseded: int
    duplicates: int
    rejected: int
    warnings: int
    strict_escalated: bool
    at: str


@dataclass(frozen=True, slots=True)
class SourceMeta:
    path: str
    sha256: str
    bytes_: int
    line_count: int
    read: bool


@dataclass(frozen=True, slots=True)
class HistoryResult:
    rows: tuple[Mapping[str, Any], ...]
    stats: Mapping[str, Any] | None
    partial: bool
    truncated: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    checked: int
    total: int
    head: str
    partial: bool
    first_bad_seq: int | None
    reason: str


@dataclass(frozen=True, slots=True)
class RecordResult:
    recorded: bool
    batch_id: str
    chain_head: str
    audit_seq: int
    accepted: int
    superseded: int
    duplicates: int
    rejected: int
    warnings: tuple[str, ...] = ()


# ==========================================================================
# 4.2 식별·버전
# ==========================================================================
def resolve_db_path(db: Path | None, root: Path) -> Path:
    if db is None:
        env = os.environ.get("MEM_INTAKE_DB")
        candidate = Path(env) if env else Path(root) / ".mem-intake" / "mem.db"
    else:
        candidate = Path(db)
    if str(candidate) in (":memory:",) or str(candidate).startswith("file:"):
        raise StoreError("MI-S002", "메모리/URI 경로는 지원하지 않습니다")
    if "?" in str(candidate) or "#" in str(candidate):
        raise StoreError("MI-S002", "경로에 ? 또는 # 이 있습니다")
    p = candidate.expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if str(p) in (":memory:",) or str(p).startswith("file:"):
        raise StoreError("MI-S002", "메모리/URI 경로는 지원하지 않습니다")
    if "?" in str(p) or "#" in str(p):
        raise StoreError("MI-S002", "경로에 ? 또는 # 이 있습니다")
    return Path(os.path.abspath(str(p)))


def db_uri(db: Path, mode: str) -> str:
    if str(db) in (":memory:",) or str(db).startswith("file:"):
        raise StoreError("MI-S002", "메모리/URI 경로는 지원하지 않습니다")
    if "?" in str(db) or "#" in str(db):
        raise StoreError("MI-S002", "경로에 ? 또는 # 이 있습니다")
    p = db.expanduser().resolve()
    return p.as_uri() + ("?mode=ro" if mode == "ro" else "?mode=rwc")


@contextmanager
def connect(db: Path, *, mode: str = "rw", timeout_ms: int = BUSY_TIMEOUT_MS,
            attempts: Sequence[float] = BUSY_RETRIES) -> Iterator[sqlite3.Connection]:
    """단일 진입점. 반환 시 항상 close(Windows 잠금 회피)."""
    uri = db_uri(Path(db), mode)
    last: Exception | None = None
    con: sqlite3.Connection | None = None
    for delay in (0.0,) + tuple(attempts):
        if delay:
            import time as _t
            _t.sleep(delay)
        try:
            con = sqlite3.connect(uri, uri=True, timeout=max(0.001, timeout_ms / 1000.0),
                                  isolation_level=None)
            break
        except sqlite3.OperationalError as exc:
            msg = str(exc)
            last = exc
            if mode == "ro" and ("unable to open" in msg or "no such file" in msg):
                raise LedgerError("MI-L001", f"원장 파일이 없습니다: {Path(db).name}",
                                  hint="mem-intake init") from exc
            if "locked" in msg:
                continue
            raise LedgerError("MI-L005", f"원장을 열 수 없습니다: {msg}",
                              hint="mem-intake doctor") from exc
        except sqlite3.DatabaseError as exc:
            raise LedgerError("MI-L005", f"원장이 손상됐습니다: {exc}",
                              hint="mem-intake doctor") from exc
    if con is None:
        raise LedgerError("MI-L006", "원장이 잠겨 있습니다",
                          hint="다른 mem-intake가 기록 중입니다 — 잠시 뒤 다시") from last
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute(f"PRAGMA busy_timeout = {int(timeout_ms)}")
        if mode == "ro":
            con.execute("PRAGMA query_only = ON")
        else:
            con.execute("PRAGMA synchronous = FULL")
        yield con
    finally:
        try:
            con.close()
        except sqlite3.Error:                       # pragma: no cover - 방어
            pass


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    if con.in_transaction:
        raise InternalError("MI-X001", "중첩 트랜잭션은 지원하지 않습니다")
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:                       # pragma: no cover
            pass
        raise
    else:
        con.execute("COMMIT")


def checkpoint(con: sqlite3.Connection) -> str:
    try:
        row = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.OperationalError:                # pragma: no cover
        return "busy"
    if row is None:
        return "ok"
    busy = row[0]
    return "busy" if busy else "ok"


def identify(db: Path) -> DbIdentity:
    p = Path(db)
    if not p.exists():
        return DbIdentity("missing", p)
    try:
        if p.stat().st_size == 0:
            return DbIdentity("empty", p)
    except OSError:
        return DbIdentity("missing", p)
    try:
        with connect(p, mode="ro") as con:
            app = con.execute("PRAGMA application_id").fetchone()[0]
            ver = con.execute("PRAGMA user_version").fetchone()[0]
            journal = con.execute("PRAGMA journal_mode").fetchone()[0]
            names = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not names:
                return DbIdentity("empty", p, app, ver, None, None, journal)
            schema_version = None
            chain_len = None
            if "meta" in names:
                row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row:
                    try:
                        schema_version = int(row[0])
                    except (TypeError, ValueError):
                        schema_version = None
                row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
                if row:
                    try:
                        chain_len = int(row[0])
                    except (TypeError, ValueError):
                        chain_len = None
            if app not in (0, APPLICATION_ID):
                return DbIdentity("not_ours", p, app, ver, schema_version, chain_len, journal)
            if ver > SCHEMA_VERSION:
                return DbIdentity("future", p, app, ver, schema_version, chain_len, journal)
            if app != APPLICATION_ID:
                return DbIdentity("not_ours", p, app, ver, schema_version, chain_len, journal)
            return DbIdentity("ours", p, app, ver, schema_version, chain_len, journal)
    except LedgerError as exc:
        if exc.code == "MI-L001":
            return DbIdentity("missing", p)
        return DbIdentity("corrupt", p, detail=exc.message)
    except sqlite3.DatabaseError as exc:
        return DbIdentity("corrupt", p, detail=str(exc))


def ensure_schema(con: sqlite3.Connection) -> None:
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None:
        raise LedgerError("MI-L008", "원장에 schema_version이 없습니다", hint="mem-intake doctor")
    try:
        meta_ver = int(row[0])
    except (TypeError, ValueError) as exc:
        raise LedgerError("MI-L008", "schema_version이 올바르지 않습니다") from exc
    if ver != meta_ver:
        raise LedgerError("MI-L008", f"스키마 불일치(user_version={ver}, meta={meta_ver})",
                          hint="mem-intake doctor")


def _db_identity_text(p: Path) -> str:
    try:
        st = p.stat()
    except OSError:
        return ""
    if os.name == "nt":
        return ""
    return f"{st.st_dev}:{st.st_ino}"


def initialize(db: Path, *, root: Path, policy) -> dict[str, Any]:
    p = Path(db)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
    except OSError as exc:
        raise StoreError("MI-S004", f"원장 디렉터리를 만들 수 없습니다: {p.parent.name}",
                         hint=str(exc)) from exc
    ident = identify(p)
    if ident.kind == "ours":
        return {"created": False, "path": p, "schema_version": SCHEMA_VERSION,
                "policy_sha256": policy.sha256, "tables": len(TABLES),
                "views": len(VIEWS), "triggers": len(TRIGGERS), "fts5": True}
    if ident.kind not in ("missing", "empty"):
        if ident.kind == "not_ours":
            raise LedgerError("MI-L003", "다른 도구의 DB입니다(application_id 불일치)")
        if ident.kind == "future":
            raise LedgerError("MI-L004", "미래 스키마입니다(user_version > 1)",
                              hint="도구를 최신 버전으로 올리세요")
        raise LedgerError("MI-L005", "원장이 손상됐습니다", hint="mem-intake doctor")
    try:
        with connect(p, mode="rw") as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("PRAGMA synchronous = FULL")
            con.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            at = now_utc()
            with transaction(con) as tx:
                try:
                    for stmt in CORE_STATEMENTS:
                        tx.execute(stmt)
                except sqlite3.OperationalError as exc:
                    if "fts5" in str(exc).lower():
                        raise StoreError("MI-S007", "이 sqlite3에는 FTS5가 없습니다",
                                         exit_code=1) from exc
                    raise
                meta = {
                    "schema_version": str(SCHEMA_VERSION),
                    "engine": TOOL_NAME,
                    "tool_version": __import__("mem_intake").__version__,
                    "created_at": at,
                    "chain_len": "0",
                    "db_identity": _db_identity_text(p),
                    "policy_default_sha": policy.sha256,
                }
                for key, value in meta.items():
                    tx.execute(
                        "INSERT INTO meta(key, value, updated_at) VALUES (?,?,?)",
                        (key, value, at))
                ensure_policy(tx, policy, at=at)
                append_audit(tx, kind="init", ref_kind="", ref_id="", subject="-",
                             detail={"engine": TOOL_NAME, "schema_version": SCHEMA_VERSION,
                                     "policy_sha256": policy.sha256}, at=at)
            checkpoint(con)
    except sqlite3.DatabaseError as exc:
        raise LedgerError("MI-L005", f"원장을 초기화할 수 없습니다: {exc}") from exc
    if os.name != "nt":
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return {"created": True, "path": p, "schema_version": SCHEMA_VERSION,
            "policy_sha256": policy.sha256, "tables": len(TABLES),
            "views": len(VIEWS), "triggers": len(TRIGGERS), "fts5": True}


def object_names(con: sqlite3.Connection) -> tuple[set[str], set[str], set[str]]:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    views = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='view'")}
    triggers = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    return tables, views, triggers


# ==========================================================================
# 4.4 정책·원문
# ==========================================================================
def ensure_policy(con: sqlite3.Connection, policy, *, at: str) -> str:
    policy_id = f"{policy.name}@{policy.sha256[:16]}"
    row = con.execute("SELECT policy_id, json FROM mem_policies WHERE sha256=? AND name=?",
                      (policy.sha256, policy.name)).fetchone()
    if row is not None:
        if canonical_json(json.loads(row["json"])) != canonical_json(dict(policy.raw)):
            raise LedgerError("MI-L010", "정책 해시 충돌(같은 이름·다른 내용)")
        return str(row["policy_id"])
    con.execute(
        "INSERT INTO mem_policies(policy_id, name, sha256, source, json, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (policy_id, policy.name, policy.sha256, policy.source,
         canonical_json(dict(policy.raw)), at))
    return policy_id


def ensure_source(con: sqlite3.Connection, *, path: str, sha256: str, bytes_: int,
                  line_count: int, at: str) -> str:
    sid = source_id_for(path)
    row = con.execute("SELECT source_id FROM mem_sources WHERE source_id=? AND sha256=?",
                      (sid, sha256)).fetchone()
    if row is None:
        con.execute(
            "INSERT INTO mem_sources(source_id, path, sha256, bytes, line_count, first_seen_at) "
            "VALUES (?,?,?,?,?,?)",
            (sid, path, sha256, int(bytes_), int(line_count), at))
    return sid


# ==========================================================================
# 4.4 배치
# ==========================================================================
def find_batch(con: sqlite3.Connection, batch_id: str, *,
               content_sha256: str | None = None) -> BatchRow | None:
    row = con.execute(
        "SELECT * FROM mem_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None and content_sha256:
        row = con.execute(
            "SELECT * FROM mem_batches WHERE content_sha256=? ORDER BY at, batch_id",
            (content_sha256,)).fetchone()
    if row is None:
        return None
    return BatchRow(
        batch_id=row["batch_id"], content_sha256=row["content_sha256"],
        exit_code=int(row["exit_code"]), accepted=int(row["accepted"]),
        superseded=int(row["superseded"]), duplicates=int(row["duplicates"]),
        rejected=int(row["rejected"]), warnings=int(row["warnings"]),
        strict_escalated=bool(row["strict_escalated"]), at=row["at"])


def _neighbor_from_row(row: sqlite3.Row, *, retired: bool = False) -> NeighborRow:
    return NeighborRow(
        id=row["id"], subject=row["subject"], subject_key=row["subject_key"],
        kind=row["kind"], layer=row["layer"], claim=row["claim"],
        claim_sha256=row["claim_sha256"], simhash=row["simhash"],
        verified_at=row["verified_at"], expires_at=row["expires_at"],
        retired=retired, source_id=row["source_id"],
    )


def get_fact(con: sqlite3.Connection, fact_id: str) -> NeighborRow | None:
    row = con.execute(
        "SELECT a.*, EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) AS retired "
        "FROM mem_accepted a WHERE a.id = ?", (fact_id,)).fetchone()
    if row is None:
        return None
    return _neighbor_from_row(row, retired=bool(row["retired"]))


def neighborhood(con: sqlite3.Connection, key: CandidateKey, *, subject: str,
                 kind: str, now: str, policy, explicit_id: str | None = None) -> Neighborhood:
    from .simhash import build_match_query

    row = con.execute(
        "SELECT a.*, EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) AS retired "
        "FROM mem_accepted a WHERE a.id = ?", (key.fact_id,)).fetchone()
    same_id = _neighbor_from_row(row, retired=bool(row["retired"])) if row else None

    row = con.execute(
        "SELECT a.* FROM mem_accepted a "
        "WHERE a.subject_key = ? AND a.kind = ? "
        "  AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
        "ORDER BY a.verified_at DESC, a.id ASC LIMIT 1",
        (key.subject_key, kind, now)).fetchone()
    slot = _neighbor_from_row(row) if row else None

    live_count = con.execute(
        "SELECT COUNT(*) FROM mem_accepted a "
        "WHERE a.subject_key = ? AND a.kind = ? "
        "  AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND (a.expires_at IS NULL OR a.expires_at > ?)",
        (key.subject_key, kind, now)).fetchone()[0]

    rows = con.execute(
        "SELECT a.* FROM mem_accepted a "
        "WHERE a.claim_sha256 = ? "
        "  AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
        "ORDER BY a.verified_at DESC, a.id ASC LIMIT 5",
        (key.claim_sha256, now)).fetchall()
    by_claim = tuple(_neighbor_from_row(r) for r in rows)

    near: tuple[NeighborRow, ...] = ()
    q = build_match_query(subject + " " + key.claim_norm, max_tokens=16)
    if q:
        rows = con.execute(
            "SELECT a.*, bm25(mem_fts) AS score FROM mem_fts "
            "JOIN mem_accepted a ON a.rowid = mem_fts.rowid "
            "WHERE mem_fts MATCH ? "
            "  AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
            "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
            "ORDER BY score, a.verified_at DESC, a.id ASC LIMIT ?",
            (q, now, int(policy.sim.neighbors_k))).fetchall()
        near = tuple(_neighbor_from_row(r) for r in rows)

    explicit = get_fact(con, explicit_id) if explicit_id else None
    return Neighborhood(same_id=same_id, slot=slot, by_claim=by_claim, near=near,
                        explicit=explicit, live_count=int(live_count))


# ==========================================================================
# 4.5 감사 체인 mi-chain/1
# ==========================================================================
GENESIS = "0" * 64


def _lp(name: str, value: str) -> bytes:
    raw = value.encode("utf-8")
    return f"{name}={len(raw)}:".encode("ascii") + raw + b"\n"


def chain_preimage(*, seq: int, at: str, kind: str, ref_kind: str, ref_id: str,
                   subject: str, detail_json: str, prev_hash: str) -> tuple[bytes, str]:
    detail_obj = json.loads(detail_json) if detail_json else {}
    detail_sha = hashlib.sha256(canonical_json(detail_obj).encode("utf-8")).hexdigest()
    pre = (b"mi-chain/1\n"
           + _lp("seq", str(seq))
           + _lp("at", at)
           + _lp("kind", kind)
           + _lp("ref", f"{ref_kind}:{ref_id}")
           + _lp("subject", subject)
           + _lp("detail", detail_sha)
           + _lp("prev", prev_hash))
    return pre, hashlib.sha256(pre).hexdigest()


def append_audit(con: sqlite3.Connection, *, kind: str, ref_kind: str, ref_id: str,
                 subject: str, detail: Mapping[str, Any], at: str) -> tuple[int, str]:
    if not con.in_transaction:
        raise InternalError("MI-X001", "append_audit은 트랜잭션 안에서만 호출됩니다")
    if not subject:
        raise InternalError("MI-X001", "audit subject가 비었습니다(주어 없는 이벤트는 '-')")
    prev = con.execute(
        "SELECT seq, entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
    seq = int(prev["seq"]) + 1 if prev else 1
    prev_hash = prev["entry_hash"] if prev else GENESIS
    detail_json = canonical_json(dict(detail))
    _, entry_hash = chain_preimage(seq=seq, at=at, kind=kind, ref_kind=ref_kind,
                                   ref_id=ref_id, subject=subject,
                                   detail_json=detail_json, prev_hash=prev_hash)
    con.execute(
        "INSERT INTO audit_events(seq, at, kind, ref_kind, ref_id, subject, detail_json, "
        "chain_version, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (seq, at, kind, ref_kind, ref_id, subject, detail_json, CHAIN_VERSION,
         prev_hash, entry_hash))
    con.execute("UPDATE meta SET value=?, updated_at=? WHERE key='chain_len'",
                (str(seq), at))
    return seq, entry_hash


def _chain_row_check(row: sqlite3.Row, prev_hash: str) -> str:
    if row["prev_hash"] != prev_hash:
        return "link_mismatch"
    _, expect = chain_preimage(seq=int(row["seq"]), at=row["at"], kind=row["kind"],
                               ref_kind=row["ref_kind"], ref_id=row["ref_id"],
                               subject=row["subject"], detail_json=row["detail_json"],
                               prev_hash=row["prev_hash"])
    if expect != row["entry_hash"]:
        return "hash_mismatch"
    return ""


def verify_chain(db: Path, *, limit: int = 50000, full: bool = False) -> ChainResult:
    with connect(Path(db), mode="ro") as con:
        return _verify_chain_con(con, limit=limit, full=full)


def _verify_chain_con(con: sqlite3.Connection, *, limit: int = 50000,
                      full: bool = False) -> ChainResult:
    """열린 연결에서 체인을 재계산한다(기록 트랜잭션 안에서도 같은 규칙으로 쓴다)."""
    total = int(con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])
    max_seq = con.execute("SELECT MAX(seq) FROM audit_events").fetchone()[0]
    row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
    try:
        chain_len = int(row[0]) if row else 0
    except (TypeError, ValueError):
        chain_len = -1
    eff_limit = total if full else int(limit)
    checked = 0
    prev_hash = GENESIS
    expected_seq = 1
    first_bad = None
    reason = "ok"
    head = GENESIS
    for r in con.execute("SELECT * FROM audit_events ORDER BY seq ASC"):
        if checked >= eff_limit:
            break
        if int(r["seq"]) != expected_seq:
            first_bad = expected_seq
            reason = "gap"
            break
        why = _chain_row_check(r, prev_hash)
        if why:
            first_bad = int(r["seq"])
            reason = why
            break
        prev_hash = r["entry_hash"]
        head = r["entry_hash"]
        expected_seq += 1
        checked += 1
    partial = checked < total
    if reason == "ok" and not partial:
        if total == 0:
            # `init`은 항상 init 이벤트를 같은 트랜잭션에 쓴다 → 빈 체인은 위조·삭제다.
            # chain_len을 0으로 맞춰 두면 "처음 쓰는 기억"이 되는 우회를 막는다(G9).
            reason = "empty"
            first_bad = 1
        elif (max_seq or 0) != chain_len:
            reason = "chain_len_mismatch"
            first_bad = (max_seq or 0) + 1
    if reason != "ok":
        return ChainResult(False, checked, total, head, partial, first_bad, reason)
    return ChainResult(True, checked, total, head, partial, None, "ok")


def verify_tail(db: Path, *, n: int) -> ChainResult:
    with connect(Path(db), mode="ro") as con:
        return _verify_tail_con(con, n=n)


def _verify_tail_con(con: sqlite3.Connection, *, n: int) -> ChainResult:
    """테일 `n`개를 검증한다(기록 트랜잭션 안에서 쓰는 판본 포함)."""
    total = int(con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])
    row = con.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
    try:
        chain_len = int(row[0]) if row else 0
    except (TypeError, ValueError):
        chain_len = -1
    if total == 0:
        # chain_len이 0이어도 빈 체인은 정상 원장이 아니다(init 이벤트가 사라졌다).
        return ChainResult(False, 0, total, GENESIS, False, 1, "empty")
    if n <= 0:
        return ChainResult(True, 0, total, GENESIS, True, None, "skipped")
    rows = con.execute(
        "SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?", (int(n) + 1,)).fetchall()
    rows = list(reversed(rows))
    head = rows[-1]["entry_hash"]
    if chain_len != int(rows[-1]["seq"]):
        return ChainResult(False, len(rows), total, head, True,
                           int(rows[-1]["seq"]), "chain_len_mismatch")
    prev = rows[0]["prev_hash"]
    checked = 0
    for r in rows:
        why = _chain_row_check(r, prev)
        if why:
            return ChainResult(False, checked, total, head, True, int(r["seq"]), why)
        prev = r["entry_hash"]
        checked += 1
    return ChainResult(True, checked, total, head, True, None, "ok")


# ==========================================================================
# 4.6 history
# ==========================================================================
def history(con: sqlite3.Connection, *, now: str, subject: str | None = None,
            kind: str | None = None, layer: str | None = None,
            decision: str | None = None, match: str | None = None,
            live: bool = True, expired: bool = False, retired: bool = False,
            last: int = 20, stats: bool = False) -> HistoryResult:
    from .simhash import build_match_query

    warnings: list[str] = []
    rows: list[Mapping[str, Any]] = []
    truncated = False
    limit = int(last)
    if stats:
        params: list[Any] = [now]
        conds = ["NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)",
                 "(a.expires_at IS NULL OR a.expires_at > ?)"]
        if kind:
            conds.append("a.kind = ?")
            params.append(kind)
        if layer:
            conds.append("a.layer = ?")
            params.append(layer)
        cur = con.execute(
            "SELECT a.kind, a.layer, COUNT(*) AS live FROM mem_accepted a WHERE "
            + " AND ".join(conds) + " GROUP BY a.kind, a.layer ORDER BY a.kind, a.layer",
            params)
        by_kind_layer = [dict(r) for r in cur]
        rejected = con.execute(
            "SELECT decision, code, COUNT(*) AS n FROM mem_rejected GROUP BY decision, code "
            "ORDER BY decision, code").fetchall()
        stat = {"live": by_kind_layer,
                "rejected": [dict(r) for r in rejected]}
        return HistoryResult((), stat, False, False, ())

    if decision:
        conds = ["r.decision = ?"]
        params = [decision.upper()]
        if kind:
            conds.append("c.kind = ?")
            params.append(kind)
        params.append(limit)
        cur = con.execute(
            "SELECT r.created_at, c.batch_id, c.seq, c.subject, c.kind, r.code, r.severity, "
            "r.decision, r.detail, r.hint, r.existing_id, r.similar_id, r.hamming, "
            "r.findings_json FROM mem_rejected r "
            "JOIN mem_candidates c ON c.candidate_id = r.candidate_id "
            "WHERE " + " AND ".join(conds) +
            " ORDER BY r.created_at DESC, r.rejection_id DESC LIMIT ?", params)
        rows = [dict(r) for r in cur]
        return HistoryResult(tuple(rows), None, False, False, ())
    if match:
        q = build_match_query(match, max_tokens=16)
        if not q:
            from .models import UsageError
            raise UsageError("MI-U004", "--match 질의에 쓸 수 있는 토큰이 없습니다",
                             hint="두 글자 이상 토큰을 주세요")
        params = [q, now]
        conds = ["NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)",
                 "(a.expires_at IS NULL OR a.expires_at > ?)"]
        if kind:
            conds.append("a.kind = ?")
            params.append(kind)
        if layer:
            conds.append("a.layer = ?")
            params.append(layer)
        params.append(limit)
        cur = con.execute(
            "SELECT a.id, a.subject, a.kind, a.layer, a.claim, a.verified_at, "
            "bm25(mem_fts) AS score FROM mem_fts "
            "JOIN mem_accepted a ON a.rowid = mem_fts.rowid "
            "WHERE mem_fts MATCH ? AND " + " AND ".join(conds) +
            " ORDER BY score, a.verified_at DESC, a.id ASC LIMIT ?", params)
        rows = [dict(r) for r in cur]
        return HistoryResult(tuple(rows), None, False, False, ())

    if retired:
        params = [limit]
        cur = con.execute(
            "SELECT a.id, a.subject, a.kind, a.claim, s.relation, s.reason_code, s.at, "
            "s.new_id, n.claim AS new_claim FROM mem_supersedes s "
            "JOIN mem_accepted a ON a.id = s.old_id "
            "LEFT JOIN mem_accepted n ON n.id = s.new_id "
            "ORDER BY s.at DESC, a.id ASC LIMIT ?", params)
        rows = [dict(r) for r in cur]
        return HistoryResult(tuple(rows), None, False, False, ())

    if expired:
        params = [now, limit]
        cur = con.execute(
            "SELECT a.id, a.subject, a.kind, a.layer, a.claim, a.verified_at, a.expires_at "
            "FROM mem_accepted a "
            "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
            "  AND a.expires_at IS NOT NULL AND a.expires_at <= ? "
            "ORDER BY a.expires_at DESC, a.id ASC LIMIT ?", params)
        rows = [dict(r) for r in cur]
        return HistoryResult(tuple(rows), None, False, False, ())

    conds = ["NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)"]
    params = []
    if live:
        conds.append("(a.expires_at IS NULL OR a.expires_at > ?)")
        params.append(now)
    if subject:
        conds.append("a.subject_key LIKE ?")
        params.append(subject + "%")
    if kind:
        conds.append("a.kind = ?")
        params.append(kind)
    if layer:
        conds.append("a.layer = ?")
        params.append(layer)
    params.append(limit)
    cur = con.execute(
        "SELECT a.id, a.subject, a.subject_key, a.kind, a.layer, a.claim, a.verified_at, "
        "a.expires_at, a.confidence, a.origin, a.source_path, a.created_at "
        "FROM mem_accepted a WHERE " + " AND ".join(conds) +
        " ORDER BY a.verified_at DESC, a.id ASC LIMIT ?", params)
    rows = [dict(r) for r in cur]
    total = con.execute(
        "SELECT COUNT(*) FROM mem_accepted a WHERE NOT EXISTS "
        "(SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "AND (a.expires_at IS NULL OR a.expires_at > ?)", (now,)).fetchone()[0]
    return HistoryResult(tuple(rows), None, False, len(rows) >= limit and int(total) > limit,
                         tuple(warnings))


# ==========================================================================
# 4.7 export-bridge
# ==========================================================================
KIND_MAP = {"rule": "rule", "trap": "rule", "preference": "rule",
            "plan": "decision", "fact": "observation", "state": "observation"}
KIND_RANK = {"rule": 0, "trap": 1, "preference": 2, "plan": 3, "fact": 4, "state": 5}


def _epoch_ms(ts: str) -> int:
    return int(datetime.strptime(ts, UTC_FMT).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _layer_rank(layer: str) -> int:
    return {"L0": 0, "L1": 1, "L2": 2, "L3": 3}.get(layer, 3)


def _export_where(*, now: str, kinds: Sequence[str], include_state: bool,
                  min_layer: str, since: str | None) -> tuple[str, list[Any]]:
    use = [k for k in kinds if k != "state"]
    if include_state and "state" not in use:
        use.append("state")
    conds = ["NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)",
             "(a.expires_at IS NULL OR a.expires_at > ?)"]
    params: list[Any] = [now]
    ph = ",".join("?" * len(use))
    conds.append(f"a.kind IN ({ph})")
    params.extend(use)
    conds.append("(a.kind = 'state' OR (CASE a.layer WHEN 'L0' THEN 0 "
                 "WHEN 'L1' THEN 1 WHEN 'L2' THEN 2 ELSE 3 END) >= ?)")
    params.append(_layer_rank(min_layer))
    if since:
        conds.append("a.verified_at >= ?")
        params.append(since)
    return " AND ".join(conds), params


def export_bridge_rows(con: sqlite3.Connection, *, now: str, policy,
                       kinds: Sequence[str] | None = None,
                       include_state: bool = False,
                       since: str | None = None,
                       min_layer: str | None = None,
                       with_detail: bool | None = None,
                       max_records: int | None = None,
                       notes: list[str] | None = None) -> Iterator[dict[str, Any]]:
    use_kinds = list(kinds) if kinds else list(policy.export.kinds)
    layer = min_layer or policy.export.min_layer
    detail_on = policy.export.with_detail if with_detail is None else with_detail
    limit = int(max_records if max_records is not None else policy.export.max_records) + 1
    where, params = _export_where(now=now, kinds=use_kinds, include_state=include_state,
                                  min_layer=layer, since=since)
    sql = (
        "SELECT a.id, a.subject, a.kind, a.claim, a.source_quote, a.source_path, "
        "a.source_line, a.source_sha256, a.verified_at, a.layer FROM mem_accepted a "
        "WHERE " + where +
        " ORDER BY CASE a.kind WHEN 'rule' THEN 0 WHEN 'trap' THEN 1 "
        "WHEN 'preference' THEN 2 WHEN 'plan' THEN 3 WHEN 'fact' THEN 4 ELSE 5 END, "
        "a.verified_at ASC, a.id ASC LIMIT ?")
    params.append(limit)
    for row in con.execute(sql, params):
        kind = row["kind"]
        rec: dict[str, Any] = {
            "summary": row["claim"],
            "kind": KIND_MAP[kind],
            "ts": _epoch_ms(row["verified_at"]),
            "source_ref": _source_ref(row),
        }
        if detail_on and row["source_quote"]:
            rec["detail"] = row["source_quote"]
        if kind in ("rule", "trap", "preference"):
            rec["rule_source"] = policy.export.rule_source
            topic = row["subject"]
            if len(topic) > 64:
                if notes is not None and "rule_topic_truncated" not in notes:
                    notes.append("rule_topic_truncated")
                topic = topic[:64]
            rec["rule_topic"] = topic
        yield rec


def export_skipped(con: sqlite3.Connection, *, now: str, policy,
                   kinds: Sequence[str] | None = None,
                   include_state: bool = False,
                   min_layer: str | None = None) -> dict[str, int]:
    use_kinds = list(kinds) if kinds else list(policy.export.kinds)
    layer = min_layer or policy.export.min_layer
    skipped = {"state": 0, "layer": 0}
    if not include_state and "state" not in use_kinds:
        skipped["state"] = int(con.execute(
            "SELECT COUNT(*) FROM mem_accepted a WHERE a.kind='state' "
            "AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
            "AND (a.expires_at IS NULL OR a.expires_at > ?)", (now,)).fetchone()[0])
    ph = ",".join("?" * len(use_kinds))
    params: list[Any] = [now] + list(use_kinds) + [_layer_rank(layer)]
    skipped["layer"] = int(con.execute(
        "SELECT COUNT(*) FROM mem_accepted a WHERE "
        "NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "AND (a.expires_at IS NULL OR a.expires_at > ?) "
        f"AND a.kind IN ({ph}) "
        "AND (CASE a.layer WHEN 'L0' THEN 0 WHEN 'L1' THEN 1 WHEN 'L2' THEN 2 ELSE 3 END) < ?",
        params).fetchone()[0])
    return skipped


def _source_ref(row: sqlite3.Row) -> str:
    path = row["source_path"] or "(none)"
    if row["source_line"]:
        return f"{path}#L{int(row['source_line'])}"
    if row["source_sha256"]:
        return f"{path}#sha:{row['source_sha256'][:12]}"
    return path


# ==========================================================================
# 기록
# ==========================================================================
def _findings_json(findings: Sequence[Finding]) -> str:
    payload = [f.to_json() for f in findings]
    text = canonical_json(payload)
    while len(text) > 16000 and payload:
        payload.pop()
        text = canonical_json(payload)
    return text


def _waivers_json(verdict: Verdict) -> str:
    """우회 흔적(§4.1·§12.2 T-Q1-13). 코드는 계약대로 `Q102`/`C501`을 쓴다."""
    items = []
    for f in verdict.findings:
        if f.code == "Q103":
            items.append({"code": "Q102", "reason": f.hint[:300], "by": "cli"})
        elif f.code == "C508":
            items.append({"code": "C501", "reason": f.hint[:300], "by": "cli"})
    return canonical_json(items) if items else "[]"


def _verdict_counts(verdicts: Sequence[Verdict]) -> dict[str, int]:
    counts = {"accepted": 0, "superseded": 0, "duplicates": 0, "rejected": 0,
              "warnings": 0}
    for v in verdicts:
        if v.decision == Decision.ACCEPT:
            counts["accepted"] += 1
            if v.severity == Severity.WARN:
                counts["warnings"] += 1
        elif v.decision == Decision.SUPERSEDE:
            counts["superseded"] += 1
        elif v.decision == Decision.DUPLICATE:
            counts["duplicates"] += 1
        else:
            counts["rejected"] += 1
    return counts


def record_batch(db: Path, *, report: BatchReport, policy, candidates: Sequence[Candidate],
                 verdicts: Sequence[Verdict], source_rows: Sequence[SourceMeta],
                 args: Mapping[str, Any], elapsed_ms: int, dry_run: bool = False,
                 keys: Sequence[CandidateKey] | None = None,
                 at: str | None = None, verify_tail_n: int = 0,
                 expect_head: str | None = None) -> RecordResult:
    """판정을 원장에 쓴다(멱등). keys는 cli가 make_key로 계산해 넘긴다.

    `verify_tail_n`/`expect_head`는 **같은 쓰기 트랜잭션 안에서** 검사한다(§10.10 TOCTOU):
    호출자가 먼저 ro 연결로 검증해도 그 뒤·커밋 전에 원장이 교체되면 의미가 없다.
    """
    counts = _verdict_counts(verdicts)
    if dry_run:
        return RecordResult(False, report.batch_id, "", 0, counts["accepted"],
                            counts["superseded"], counts["duplicates"],
                            counts["rejected"], ())
    if keys is None:
        raise InternalError("MI-X001", "record_batch requires precomputed keys")
    at = at or now_utc()
    src_map = {s.path: s for s in source_rows if s.read}
    warnings: list[str] = []
    try:
        with connect(Path(db), mode="rw") as con:
            with transaction(con) as tx:
                if int(verify_tail_n) > 0 or expect_head:
                    tail = _verify_tail_con(tx, n=int(verify_tail_n or 1))
                    if not tail.ok:
                        raise IntegrityError_(
                            "MI-I901", "감사 체인이 깨졌습니다 — 기록을 거부합니다",
                            hint="verify-chain --json 으로 first_bad_seq 확인",
                            detail={"first_bad_seq": tail.first_bad_seq,
                                    "reason": tail.reason})
                    if expect_head:
                        full = _verify_chain_con(tx, full=True)
                        if not full.ok:
                            raise IntegrityError_(
                                "MI-I901", "감사 체인이 깨졌습니다",
                                detail={"first_bad_seq": full.first_bad_seq,
                                        "reason": full.reason})
                        if full.head.lower() != str(expect_head).lower():
                            raise IntegrityError_(
                                "MI-L011", "--expect-head와 체인 머리가 다릅니다",
                                hint="원장이 교체됐을 수 있습니다")
                policy_id = ensure_policy(tx, policy, at=at)
                for meta in source_rows:
                    if meta.read:
                        ensure_source(tx, path=meta.path, sha256=meta.sha256,
                                      bytes_=meta.bytes_, line_count=meta.line_count, at=at)
                try:
                    tx.execute(
                        "INSERT INTO mem_batches(batch_id, content_sha256, form, input_path, "
                        "candidates, accepted, superseded, duplicates, rejected, warnings, "
                        "exit_code, strict_escalated, policy_id, tool_version, schema_version, "
                        "at, elapsed_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (report.batch_id, args.get("content_sha256", ""), report.form,
                         args.get("input_path"), len(candidates), counts["accepted"],
                         counts["superseded"], counts["duplicates"], counts["rejected"],
                         counts["warnings"], int(report.exit_code),
                         1 if report.strict_escalated else 0, policy_id,
                         __import__("mem_intake").__version__, SCHEMA_VERSION, at,
                         int(elapsed_ms)))
                except sqlite3.IntegrityError as exc:
                    msg = str(exc)
                    existing = find_batch(tx, report.batch_id)
                    if ("UNIQUE" in msg and existing is not None
                            and existing.content_sha256 == args.get("content_sha256")):
                        return RecordResult(False, report.batch_id, "", 0,
                                            existing.accepted, existing.superseded,
                                            existing.duplicates, existing.rejected,
                                            ("batch_replayed",))
                    raise LedgerError("MI-L009", f"배치를 기록할 수 없습니다: {msg}",
                                      hint="doctor로 원장을 점검하세요") from exc

                store_quote = policy.privacy.store_quote
                store_raw = policy.privacy.store_raw_json
                for cand, verdict, key in zip(candidates, verdicts, keys):
                    cid = candidate_id_for(report.batch_id, cand.seq)
                    prov = cand.provenance
                    meta = src_map.get(prov.path) if prov else None
                    sid = None
                    sha = None
                    spath = prov.path if prov else None
                    squote = (prov.quote if prov else None) if store_quote else None
                    sline = prov.line if prov else None
                    if meta is not None:
                        sid = source_id_for(meta.path)
                        sha = meta.sha256
                    raw_sha = hashlib.sha256(cand.raw_json.encode("utf-8")).hexdigest()
                    tx.execute(
                        "INSERT INTO mem_candidates(batch_id, seq, candidate_id, subject, "
                        "subject_key, claim, claim_norm, claim_sha256, kind, layer_req, "
                        "confidence, source_id, source_path, source_quote, source_line, "
                        "source_sha256, verified_at, ttl_days, supersedes, tags_json, "
                        "re_readable, unknowns, note, simhash, raw_sha256, raw_json, "
                        "received_at) VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (report.batch_id, cand.seq, cid, cand.subject, key.subject_key,
                         cand.claim[:2000], key.claim_norm[:2000], key.claim_sha256,
                         str(cand.kind), str(cand.layer), str(cand.confidence), sid,
                         spath, squote, sline, sha, cand.verified_at,
                         _ttl_store(cand.ttl_days), cand.supersedes,
                         _tags_json(cand, policy),
                         cand.re_readable, cand.unknowns, cand.note,
                         "%016x" % key.simhash, raw_sha,
                         cand.raw_json if store_raw else "{}", at))
                    if verdict.decision in (Decision.ACCEPT, Decision.SUPERSEDE):
                        tags_json = _tags_json(cand, policy)
                        tx.execute(
                            "INSERT INTO mem_accepted(id, candidate_id, origin, subject, "
                            "subject_key, claim, claim_norm, claim_sha256, kind, layer, "
                            "confidence, ttl_days, expires_at, verified_at, created_at, "
                            "source_id, source_path, source_quote, source_line, "
                            "source_sha256, simhash, tags_json, unknowns, note, "
                            "findings_json, waivers_json, policy_id, tool_version, "
                            "schema_version) VALUES "
                            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (verdict.id, cid, "intake", cand.subject, key.subject_key,
                             cand.claim[:2000], key.claim_norm[:2000], key.claim_sha256,
                             str(cand.kind), str(cand.layer), str(cand.confidence),
                             _ttl_days(cand.verified_at, verdict.expires_at),
                             verdict.expires_at, cand.verified_at, at, sid, spath,
                             squote, sline, sha, "%016x" % key.simhash, tags_json,
                             cand.unknowns, cand.note, _findings_json(verdict.findings),
                             _waivers_json(verdict), policy_id,
                             __import__("mem_intake").__version__, SCHEMA_VERSION))
                    else:
                        code = verdict.decision_code or "C503"
                        family = _family_for(code)
                        first = verdict.findings[0] if verdict.findings else None
                        tx.execute(
                            "INSERT INTO mem_rejected(candidate_id, code, family, severity, "
                            "decision, field, detail, hint, existing_id, similar_id, hamming, "
                            "findings_json, policy_id, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (cid, code[:24], family, str(verdict.severity),
                             str(verdict.decision),
                             (first.field if first else "claim")[:40],
                             ((first.detail if first else verdict.decision_code) or "-")[:500],
                             (first.hint if first else "")[:500] or None,
                             verdict.existing_id, verdict.similar_id, verdict.hamming,
                             _findings_json(verdict.findings), policy_id, at))
                for cand, verdict in zip(candidates, verdicts):
                    if verdict.decision == Decision.SUPERSEDE and verdict.supersedes_id:
                        detail = ""
                        for f in verdict.findings:
                            if f.code == "C502":
                                detail = f.detail
                                break
                        reason_code = detail if detail in ("UPDATED", "REVERIFIED",
                                                           "SUBJECT_ALIAS") else "UPDATED"
                        tx.execute(
                            "INSERT INTO mem_supersedes(old_id, new_id, relation, reason_code, "
                            "reason, at, audit_seq) VALUES (?,?,?,?,?,?,?)",
                            (verdict.supersedes_id, verdict.id, "supersede", reason_code,
                             f"{reason_code} by {cand.subject}"[:500], at, None))
                dup = tx.execute(
                    "SELECT subject_key, kind, COUNT(*) AS n FROM mem_accepted a "
                    "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
                    "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
                    "GROUP BY subject_key, kind HAVING n > 1 LIMIT 1", (at,)).fetchone()
                if dup is not None:
                    raise IntegrityError_("MI-I903",
                                          "살아 있는 사실이 같은 슬롯에 2개 이상입니다",
                                          hint="doctor로 원장을 점검하세요")
                # 감사 이벤트
                budget = int(policy.limits.max_audit_per_batch)
                per_result = [(c, v) for c, v in zip(candidates, verdicts)
                              if v.decision != Decision.ACCEPT]
                detail_batch = {"batch_id": report.batch_id, "form": report.form,
                                "candidates": len(candidates), "counts": counts,
                                "exit_code": int(report.exit_code)}
                seq, head = append_audit(tx, kind="intake", ref_kind="batch",
                                         ref_id=report.batch_id, subject="-",
                                         detail=detail_batch, at=at)
                audit_seq = seq
                if 1 + len(per_result) > budget:
                    warnings.append("audit_truncated")
                else:
                    for cand, v in per_result:
                        if v.decision == Decision.REJECT:
                            k, rk, rid = "reject", "rejection", candidate_id_for(
                                report.batch_id, cand.seq)
                        elif v.decision == Decision.DUPLICATE:
                            k, rk, rid = "duplicate", "fact", v.existing_id or "-"
                        else:
                            k, rk, rid = "supersede", "fact", v.id or "-"
                        audit_seq, head = append_audit(
                            tx, kind=k, ref_kind=rk, ref_id=rid or "-",
                            subject=cand.subject[:200],
                            detail={"code": v.decision_code,
                                    "seq": cand.seq,
                                    "decision": str(v.decision)}, at=at)
                checkpoint_after = True
            if checkpoint_after:
                mode = checkpoint(con)
                if mode == "busy":
                    warnings.append("checkpoint_busy")
    except LedgerError:
        raise
    except sqlite3.IntegrityError as exc:
        raise LedgerError("MI-L009", f"원장 쓰기 UNIQUE/FK 충돌: {exc}",
                          hint="doctor로 원장을 점검하세요") from exc
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        if "locked" in msg:
            raise LedgerError("MI-L006", "원장이 잠겨 있습니다",
                              hint="다른 mem-intake가 기록 중입니다") from exc
        if "malformed" in msg or "I/O" in msg or "disk" in msg:
            raise LedgerError("MI-L005", f"원장 오류: {msg}", hint="mem-intake doctor") from exc
        raise LedgerError("MI-L007", f"원장 I/O 오류: {msg}") from exc
    except OSError as exc:
        raise StoreError("MI-S004", f"원장 파일에 쓸 수 없습니다: {exc}") from exc
    return RecordResult(True, report.batch_id, head, audit_seq, counts["accepted"],
                        counts["superseded"], counts["duplicates"], counts["rejected"],
                        tuple(warnings))


def _valid_tags(cand: Candidate, policy) -> tuple[str, ...]:
    from .gate import clean_tags
    return clean_tags(cand, policy)[0]


def _tags_json(cand: Candidate, policy) -> str:
    """`tags_json` 은 DDL CHECK(length ≤ 1024)를 만족해야 한다.

    정책이 태그 상한을 키우면 1024를 넘길 수 있는데, 그때 문자열을 그대로 자르면
    **짤린 JSON**이 저장된다. 그래서 넘치면 유효한 빈 배열로 낮춘다(원문은 raw_json에 있다).
    """
    text = canonical_json(list(_valid_tags(cand, policy)))
    return text if len(text) <= 1024 else "[]"


def _ttl_store(ttl_days: int | None) -> int | None:
    """`mem_candidates.ttl_days` 는 DDL CHECK(0~3650)를 만족해야 한다.

    음수·상한 초과 TTL은 게이트가 `X405`로 **거부**하지만 그 후보 행도 기록된다.
    원본 값은 `raw_json`에 남아 있으므로 컬럼에는 NULL을 쓴다 — 그대로 넣으면
    CHECK 위반으로 **거부 판정이 원장 오류(21)로 바뀌고 배치 전체가 롤백**된다.
    """
    if ttl_days is None:
        return None
    value = int(ttl_days)
    return value if 0 <= value <= 3650 else None


def _ttl_days(verified_at: str, expires_at: str | None) -> int | None:
    if expires_at is None:
        return None
    from .models import days_between
    return days_between(verified_at, expires_at)


def _family_for(code: str) -> str:
    if not code:
        return "C"
    if code.startswith("DR"):
        return "DR"
    if code.startswith("Q1"):
        return "Q1"
    if code.startswith("Q2"):
        return "Q2"
    if code.startswith("Q3"):
        return "Q3"
    if code.startswith("I"):
        return "I"
    head = code[0]
    if head in ("X", "C", "T"):
        return head
    if head == "W":
        return "X"
    return "X"


def replay_batch(con: sqlite3.Connection, batch_id: str, *, policy) -> BatchReport:
    row = con.execute("SELECT * FROM mem_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None:
        raise LedgerError("MI-L012", f"배치 {batch_id}를 찾을 수 없습니다")
    cand_rows = con.execute(
        "SELECT * FROM mem_candidates WHERE batch_id=? ORDER BY seq", (batch_id,)).fetchall()
    verdicts: list[Verdict] = []
    for c in cand_rows:
        cid = c["candidate_id"]
        acc = con.execute("SELECT * FROM mem_accepted WHERE candidate_id=?", (cid,)).fetchone()
        rej = con.execute("SELECT * FROM mem_rejected WHERE candidate_id=?", (cid,)).fetchone()
        if acc is None and rej is None:
            raise LedgerError("MI-L012", f"후보 {cid}의 결과 행이 없습니다")
        findings: tuple[Finding, ...] = ()
        if acc is not None:
            findings = _load_findings(acc["findings_json"])
            edge = con.execute(
                "SELECT * FROM mem_supersedes WHERE new_id=? LIMIT 1", (acc["id"],)).fetchone()
            if edge is not None:
                decision = Decision.SUPERSEDE
                code = "C502"
                sup = edge["old_id"]
            else:
                decision = Decision.ACCEPT
                code = ""
                sup = None
            verdicts.append(Verdict(
                seq=int(c["seq"]), decision=decision, decision_code=code,
                severity=_severity_from_findings(findings, decision),
                findings=findings, id=acc["id"], supersedes_id=sup,
                expires_at=acc["expires_at"], layer=acc["layer"],
                unchanged=False))
        else:
            findings = _load_findings(rej["findings_json"])
            decision = Decision(rej["decision"])
            verdicts.append(Verdict(
                seq=int(c["seq"]), decision=decision, decision_code=rej["code"],
                severity=Severity(rej["severity"]), findings=findings,
                existing_id=rej["existing_id"], similar_id=rej["similar_id"],
                hamming=rej["hamming"], layer=c["layer_req"],
                unchanged=(rej["code"] == "C503")))
    policy_row = con.execute("SELECT sha256 FROM mem_policies WHERE policy_id=?",
                             (row["policy_id"],)).fetchone()
    counts = {"accepted": int(row["accepted"]), "superseded": int(row["superseded"]),
              "duplicates": int(row["duplicates"]), "rejected": int(row["rejected"]),
              "warnings": int(row["warnings"])}
    return BatchReport(
        batch_id=batch_id, form=row["form"], counts=counts, verdicts=tuple(verdicts),
        exit_code=int(row["exit_code"]), strict_escalated=bool(row["strict_escalated"]),
        replayed=True, recorded=False, chain_head=None, audit_seq=None,
        policy_sha256=(policy_row["sha256"] if policy_row else policy.sha256),
        elapsed_ms=int(row["elapsed_ms"]), warnings=())


def _load_findings(text: str) -> tuple[Finding, ...]:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return ()
    out: list[Finding] = []
    for item in data:
        if not isinstance(item, dict) or "code" not in item:
            continue
        out.append(Finding(item.get("code", ""), item.get("family", "X"),
                           item.get("severity", "INFO"), item.get("field", ""),
                           item.get("detail", ""), item.get("hint", "")))
    return tuple(out)


def _severity_from_findings(findings: Sequence[Finding], decision: Decision) -> Severity:
    rank = {"INFO": 0, "WARN": 10, "BLOCK": 20}
    sev = "INFO"
    for f in findings:
        if rank[str(f.severity)] > rank[sev]:
            sev = str(f.severity)
    if decision == Decision.SUPERSEDE and rank[sev] < 10:
        sev = "WARN"
    if decision == Decision.REJECT:
        sev = "BLOCK"
    return Severity(sev)


# ==========================================================================
# 드리프트·GC 보조 조회
# ==========================================================================
def live_facts_for_drift(con: sqlite3.Connection, *, now: str,
                         limit: int) -> tuple[FactView, ...]:
    rows = con.execute(
        "SELECT a.id, a.subject, a.kind, a.claim, a.source_path, a.source_quote, "
        "a.source_sha256, a.source_line, a.verified_at FROM mem_accepted a "
        "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
        "  AND a.source_path IS NOT NULL "
        "ORDER BY a.verified_at ASC, a.id ASC LIMIT ?", (now, int(limit))).fetchall()
    return tuple(FactView(id=r["id"], subject=r["subject"], kind=r["kind"],
                          claim=r["claim"], source_path=r["source_path"],
                          source_quote=r["source_quote"],
                          source_sha256=r["source_sha256"],
                          source_line=r["source_line"],
                          verified_at=r["verified_at"]) for r in rows)


def all_fact_views(con: sqlite3.Connection) -> tuple[FactView, ...]:
    rows = con.execute(
        "SELECT id, subject, kind, claim, source_path, source_quote, source_sha256, "
        "source_line, verified_at FROM mem_accepted ORDER BY verified_at ASC, id ASC").fetchall()
    return tuple(FactView(id=r["id"], subject=r["subject"], kind=r["kind"],
                          claim=r["claim"], source_path=r["source_path"],
                          source_quote=r["source_quote"], source_sha256=r["source_sha256"],
                          source_line=r["source_line"], verified_at=r["verified_at"])
                 for r in rows)


def expired_facts(con: sqlite3.Connection, *, now: str, grace_days: int | None = None,
                  limit: int = 10000) -> tuple[Mapping[str, Any], ...]:
    threshold = now
    if grace_days is not None:
        from .models import add_days
        threshold = add_days(now, -int(grace_days))
    rows = con.execute(
        "SELECT a.id, a.subject, a.kind, a.layer, a.claim, a.expires_at, a.verified_at "
        "FROM mem_accepted a "
        "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND a.expires_at IS NOT NULL AND a.expires_at <= ? "
        "ORDER BY a.expires_at ASC, a.id ASC LIMIT ?", (threshold, int(limit))).fetchall()
    return tuple(dict(r) for r in rows)


def expiring_facts(con: sqlite3.Connection, *, now: str, window_days: int,
                   limit: int = 10000) -> tuple[Mapping[str, Any], ...]:
    from .models import add_days
    horizon = add_days(now, int(window_days))
    rows = con.execute(
        "SELECT a.id, a.subject, a.kind, a.claim, a.expires_at FROM mem_accepted a "
        "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND a.expires_at IS NOT NULL AND a.expires_at > ? AND a.expires_at <= ? "
        "ORDER BY a.expires_at ASC, a.id ASC LIMIT ?", (now, horizon, int(limit))).fetchall()
    return tuple(dict(r) for r in rows)


def slot_conflicts(con: sqlite3.Connection, *, now: str) -> tuple[Mapping[str, Any], ...]:
    rows = con.execute(
        "SELECT subject_key, kind, COUNT(*) AS n FROM mem_accepted a "
        "WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) "
        "  AND (a.expires_at IS NULL OR a.expires_at > ?) "
        "GROUP BY subject_key, kind HAVING n > 1", (now,)).fetchall()
    return tuple(dict(r) for r in rows)


def promotion_candidates(con: sqlite3.Connection, *, now: str, policy) -> tuple[dict[str, Any], ...]:
    rows = con.execute(
        "SELECT a.subject_key, a.kind, COUNT(*) AS writes, "
        "COUNT(DISTINCT a.source_id) AS sources, MIN(a.id) AS sample_id "
        "FROM mem_accepted a "
        "WHERE a.kind = 'fact' AND a.layer = 'L1' "
        "GROUP BY a.subject_key, a.kind "
        "HAVING writes >= ? AND sources >= ? "
        "ORDER BY a.subject_key, a.kind",
        (int(policy.gc.promote_min_writes), int(policy.gc.promote_min_sources))).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        live = con.execute(
            "SELECT a.id, a.subject, a.layer, a.claim, a.ttl_days, a.source_id, a.verified_at "
            "FROM mem_accepted a WHERE a.subject_key=? AND a.kind='fact' "
            "AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id=a.id) "
            "AND (a.expires_at IS NULL OR a.expires_at > ?) "
            "ORDER BY a.verified_at DESC, a.id ASC LIMIT 1",
            (r["subject_key"], now)).fetchone()
        if live is None:
            continue
        out.append({"id": live["id"], "subject": live["subject"], "layer": live["layer"],
                    "claim": live["claim"], "writes": int(r["writes"]),
                    "sources": int(r["sources"]), "ttl_days": live["ttl_days"]})
    return tuple(out)


def current_layer_facts(con: sqlite3.Connection, *, now: str,
                        layers: Sequence[str]) -> tuple[FactView, ...]:
    ph = ",".join("?" * len(layers))
    rows = con.execute(
        "SELECT a.id, a.subject, a.kind, a.claim, a.layer, a.ttl_days, a.verified_at, "
        "a.source_path, a.source_quote, a.source_sha256, a.source_line "
        "FROM mem_accepted a WHERE a.kind='fact' "
        "AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id=a.id) "
        "AND (a.expires_at IS NULL OR a.expires_at > ?) "
        f"AND a.layer IN ({ph}) ORDER BY a.verified_at ASC, a.id ASC",
        [now, *layers]).fetchall()
    return tuple(FactView(id=r["id"], subject=r["subject"], kind=r["kind"],
                          claim=r["claim"], source_path=r["source_path"],
                          source_quote=r["source_quote"],
                          source_sha256=r["source_sha256"],
                          source_line=r["source_line"],
                          verified_at=r["verified_at"]) for r in rows)


def retire_fact(con: sqlite3.Connection, fact_id: str, *, reason_code: str, reason: str,
                at: str) -> None:
    """retire edge + 감사 이벤트. 트랜잭션 안에서 호출한다."""
    if not con.in_transaction:
        raise InternalError("MI-X001", "retire_fact는 트랜잭션 안에서만 호출됩니다")
    row = con.execute("SELECT subject FROM mem_accepted WHERE id=?", (fact_id,)).fetchone()
    if row is None:
        raise LedgerError("MI-L009", f"사실 {fact_id}가 없습니다")
    edge = con.execute("SELECT 1 FROM mem_supersedes WHERE old_id=?", (fact_id,)).fetchone()
    if edge is not None:
        raise LedgerError("MI-L009", f"사실 {fact_id}는 이미 은퇴했습니다")
    con.execute(
        "INSERT INTO mem_supersedes(old_id, new_id, relation, reason_code, reason, at, "
        "audit_seq) VALUES (?,?,?,?,?,?,?)",
        (fact_id, None, "retire", reason_code[:24], reason[:500] or reason_code, at, None))
    append_audit(con, kind="retire", ref_kind="fact", ref_id=fact_id,
                 subject=row["subject"][:200],
                 detail={"reason_code": reason_code, "reason": reason}, at=at)


def promote_fact(con: sqlite3.Connection, old_id: str, *, relation: str, lay: str,
                 ttl_days: int | None, reason_code: str, reason: str, at: str,
                 policy_id: str, origin: str | None = None) -> str:
    """승격/강등: 새 행 + edge. 새 id = sha16(relation + '\\x1f' + old_id)."""
    if not con.in_transaction:
        raise InternalError("MI-X001", "promote_fact는 트랜잭션 안에서만 호출됩니다")
    src = con.execute("SELECT * FROM mem_accepted WHERE id=?", (old_id,)).fetchone()
    if src is None:
        raise LedgerError("MI-L009", f"사실 {old_id}가 없습니다")
    if con.execute("SELECT 1 FROM mem_supersedes WHERE old_id=?", (old_id,)).fetchone():
        raise LedgerError("MI-L009", f"사실 {old_id}는 이미 은퇴했습니다")
    new_id = hashlib.sha256((relation + "\x1f" + old_id).encode("utf-8")).hexdigest()[:16]
    exp = compute_expires_at(src["verified_at"], ttl_days)
    con.execute(
        "INSERT INTO mem_accepted(id, candidate_id, origin, subject, subject_key, claim, "
        "claim_norm, claim_sha256, kind, layer, confidence, ttl_days, expires_at, "
        "verified_at, created_at, source_id, source_path, source_quote, source_line, "
        "source_sha256, simhash, tags_json, unknowns, note, findings_json, waivers_json, "
        "policy_id, tool_version, schema_version) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id, None, origin or relation, src["subject"], src["subject_key"], src["claim"],
         src["claim_norm"], src["claim_sha256"], src["kind"], lay, src["confidence"],
         ttl_days, exp, src["verified_at"], at, src["source_id"], src["source_path"],
         src["source_quote"], src["source_line"], src["source_sha256"], src["simhash"],
         src["tags_json"], src["unknowns"], src["note"], "[]", "[]", policy_id,
         __import__("mem_intake").__version__, SCHEMA_VERSION))
    con.execute(
        "INSERT INTO mem_supersedes(old_id, new_id, relation, reason_code, reason, at, "
        "audit_seq) VALUES (?,?,?,?,?,?,?)",
        (old_id, new_id, relation, reason_code[:24], reason[:500] or reason_code, at, None))
    append_audit(con, kind=relation, ref_kind="fact", ref_id=new_id,
                 subject=src["subject"][:200],
                 detail={"old_id": old_id, "new_id": new_id, "reason_code": reason_code},
                 at=at)
    return new_id
