"""SQLite WAL 원장 (§4): DDL·상태 전이·감사 체인·내보내기.

원장 1개 = 루트 1개. 모든 쓰기는 `BEGIN IMMEDIATE` 안에서 감사 이벤트와 함께 한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat as stat_mod
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .errors import InternalError, LedgerError, StoreError, ValidationError
from .models import (
    APPLICATION_ID, BUSY_BACKOFF_MS, BUSY_RETRIES, BUSY_TIMEOUT_MS,
    CHAIN_VERIFY_LIMIT, SCHEMA_VERSION, TOOL_VERSION, Action, ChainStatus,
    Confidence, Decision, EvalVerdict, ExportResult, Finding, FindingRow,
    FindingStatus, TraceRecordResult, TraceSummary, UpsertStats, iso_utc,
)
from .paths import is_reparse

GENESIS = "0" * 64
CHAIN_VERSION = "ha-chain/2"
REQUIRED_TABLES = ("meta", "runs", "findings", "decisions", "trace_summaries",
                   "audit_events")

CORE_STATEMENTS = """
CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  run_id         TEXT PRIMARY KEY,
  command        TEXT NOT NULL
                 CHECK (command IN ('init','scan','evidence','decide','gate','report','export-ledger')),
  root           TEXT NOT NULL,
  args_json      TEXT NOT NULL,
  rules_hash     TEXT,
  tool_version   TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  status         TEXT NOT NULL CHECK (status IN ('running','completed','failed')),
  exit_code      INTEGER,
  stats_json     TEXT,
  CHECK (finished_at IS NULL OR finished_at >= started_at),
  CHECK (status <> 'completed' OR exit_code IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status  ON runs(status, command);

CREATE TABLE IF NOT EXISTS findings (
  finding_id      TEXT PRIMARY KEY
                  CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  rule_id         TEXT NOT NULL,
  file_path       TEXT NOT NULL
                  CHECK (length(file_path) >= 1
                         AND file_path <> '.'
                         AND file_path NOT LIKE '/%'
                         AND file_path NOT LIKE '%/../%'
                         AND file_path NOT LIKE '../%'
                         AND file_path NOT LIKE '%\\%'),
  line_start      INTEGER NOT NULL CHECK (line_start >= 1),
  line_end        INTEGER NOT NULL CHECK (line_end >= line_start),
  col_start       INTEGER NOT NULL DEFAULT 1 CHECK (col_start >= 1),
  col_end         INTEGER NOT NULL DEFAULT 1 CHECK (col_end >= 1),
  snippet_hash    TEXT NOT NULL CHECK (length(snippet_hash) = 64),
  snippet_preview TEXT NOT NULL CHECK (length(snippet_preview) <= 120),
  confidence      TEXT NOT NULL CHECK (confidence IN ('high','medium','low')),
  status          TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open','kept','measuring','removed','deferred')),
  target_model    TEXT,
  occurrences     INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  guarded         INTEGER NOT NULL DEFAULT 0 CHECK (guarded IN (0,1)),
  first_seen_at   TEXT NOT NULL,
  last_seen_at    TEXT NOT NULL,
  first_run_id    TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  last_run_id     TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  stale_since     TEXT,
  updated_at      TEXT NOT NULL,
  CHECK (last_seen_at >= first_seen_at),
  CHECK (stale_since IS NULL OR stale_since >= first_seen_at)
);
CREATE INDEX IF NOT EXISTS idx_findings_rule_status ON findings(rule_id, status);
CREATE INDEX IF NOT EXISTS idx_findings_file        ON findings(file_path);
CREATE INDEX IF NOT EXISTS idx_findings_stale       ON findings(stale_since);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id      TEXT PRIMARY KEY,
  finding_id       TEXT NOT NULL REFERENCES findings(finding_id) ON DELETE RESTRICT,
  action           TEXT NOT NULL CHECK (action IN ('keep','remove','measure','defer')),
  reason           TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  target_model     TEXT,
  eval_before_json TEXT,
  eval_after_json  TEXT,
  eval_delta_json  TEXT,
  eval_verdict     TEXT
                   CHECK (eval_verdict IS NULL
                          OR eval_verdict IN ('improved','equivalent','regressed','incomparable')),
  decided_by       TEXT NOT NULL,
  decided_at       TEXT NOT NULL,
  supersedes_id    TEXT REFERENCES decisions(decision_id) ON DELETE RESTRICT,
  defer_until      TEXT,
  rule_id          TEXT NOT NULL,
  snippet_hash     TEXT NOT NULL,
  CHECK (action <> 'defer'  OR defer_until IS NOT NULL),
  CHECK (action <> 'remove' OR (eval_before_json IS NOT NULL
                                AND eval_after_json  IS NOT NULL
                                AND eval_delta_json  IS NOT NULL
                                AND eval_verdict     IS NOT NULL
                                AND eval_verdict IN ('improved','equivalent'))),
  CHECK (length(decided_at) BETWEEN 20 AND 24),
  CHECK (defer_until IS NULL
         OR (defer_until GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
             AND defer_until >= substr(decided_at, 1, 10)))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_decisions_supersedes
  ON decisions(supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_decisions_finding
  ON decisions(finding_id, decided_at DESC, decision_id DESC);

CREATE TABLE IF NOT EXISTS trace_summaries (
  trace_id             TEXT PRIMARY KEY,
  run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  file_name            TEXT NOT NULL,
  file_sha256          TEXT NOT NULL CHECK (length(file_sha256) = 64),
  format               TEXT NOT NULL CHECK (format IN ('neutral','claude-code')),
  schema_version       INTEGER NOT NULL,
  window               INTEGER NOT NULL CHECK (window BETWEEN 1 AND 100),
  events               INTEGER NOT NULL CHECK (events >= 0),
  runs                 INTEGER NOT NULL CHECK (runs >= 0),
  calls                INTEGER NOT NULL CHECK (calls >= 0),
  calls_with_hash      INTEGER NOT NULL CHECK (calls_with_hash >= 0),
  duplicate_calls      INTEGER NOT NULL CHECK (duplicate_calls >= 0),
  duplicate_ratio      REAL NOT NULL CHECK (duplicate_ratio BETWEEN 0.0 AND 1.0),
  reviews              INTEGER NOT NULL CHECK (reviews >= 0),
  per_call_reviews     INTEGER NOT NULL CHECK (per_call_reviews >= 0),
  reviewer_ratio       REAL NOT NULL CHECK (reviewer_ratio BETWEEN 0.0 AND 1.0),
  early_stops          INTEGER NOT NULL CHECK (early_stops >= 0),
  early_stop_unverified INTEGER NOT NULL CHECK (early_stop_unverified >= 0),
  runs_without_clock   INTEGER NOT NULL CHECK (runs_without_clock >= 0),
  delegation_duplicates INTEGER NOT NULL CHECK (delegation_duplicates >= 0),
  retry_bursts         INTEGER NOT NULL CHECK (retry_bursts >= 0),
  ignored_events       INTEGER NOT NULL CHECK (ignored_events >= 0),
  strength             TEXT NOT NULL CHECK (strength IN ('strong','weak','none')),
  metrics_json         TEXT NOT NULL,
  created_at           TEXT NOT NULL,
  CHECK (duplicate_calls <= calls_with_hash),
  CHECK (per_call_reviews <= reviews)
);
CREATE INDEX IF NOT EXISTS idx_trace_run ON trace_summaries(run_id);

CREATE TABLE IF NOT EXISTS audit_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT REFERENCES runs(run_id) ON DELETE RESTRICT,
  event_type   TEXT NOT NULL
               CHECK (event_type IN ('init','scan','finding_first_seen','finding_restaled',
                                     'decision','trace','gate','export','repair')),
  subject_id   TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  prev_hash    TEXT NOT NULL CHECK (length(prev_hash) = 64),
  hash         TEXT NOT NULL UNIQUE CHECK (length(hash) = 64)
);
CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type, id);

CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_update
BEFORE UPDATE ON decisions
BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_delete
BEFORE DELETE ON decisions
BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;
"""


# --------------------------------------------------------------------------
# 식별·초기화
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class InitResult:
    db_path: Path
    created: bool
    schema_version: int
    root: Path
    rules_hash: str


@dataclass(frozen=True)
class LedgerIdentity:
    state: str
    app_id: int
    user_version: int
    schema_version: str | None
    tables: int
    detail: str = ""


def _retry(fn: Any) -> Any:
    last: Exception | None = None
    for attempt in range(BUSY_RETRIES):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if "locked" not in message and "busy" not in message:
                raise StoreError(f"SQLite 오류: {exc}", code="HA-L005") from exc
            last = exc
            if attempt < BUSY_RETRIES - 1:
                time.sleep(BUSY_BACKOFF_MS[attempt] / 1000.0)
    raise LedgerError(f"원장 잠금 재시도 소진: {last}", code="HA-L005",
                      hint="다른 프로세스가 원장을 쓰고 있습니다")


def connect(db_path: Path, *, readonly: bool = False,
            timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    path = Path(db_path)
    if readonly:
        if not path.exists():
            raise LedgerError(f"원장이 없습니다: {path}", code="HA-L001",
                              hint="먼저 `hobble-audit init`을 실행하세요")
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        try:
            con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                                  isolation_level=None)
        except sqlite3.OperationalError as exc:
            raise LedgerError(f"원장을 읽기 전용으로 열 수 없습니다: {path} — {exc}",
                              code="HA-L008",
                              hint="읽기 전용 매체면 원장을 로컬로 복사한 뒤 실행하세요") from exc
    else:
        con = sqlite3.connect(str(path), timeout=timeout_ms / 1000.0,
                              isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
        if not readonly:
            # 감사 원장은 내구성이 목적이다: WAL이어도 synchronous=FULL(§4.3).
            con.execute("PRAGMA synchronous=FULL")
    except sqlite3.DatabaseError as exc:
        con.close()
        raise LedgerError(f"원장을 열 수 없습니다: {path} — {exc}", code="HA-L002") from exc
    return con


def _read_identity(con: sqlite3.Connection) -> tuple[int, int, int, str | None]:
    try:
        app_id = int(con.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(con.execute("PRAGMA user_version").fetchone()[0])
        tables = int(con.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        raise LedgerError(f"원장을 읽을 수 없습니다: {exc}", code="HA-L002") from exc
    schema_version: str | None = None
    if tables:
        try:
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            schema_version = None if row is None else str(row[0])
        except sqlite3.DatabaseError:
            schema_version = None
    return app_id, user_version, tables, schema_version


def check_identity(con: sqlite3.Connection) -> LedgerIdentity:
    app_id, user_version, tables, schema_version = _read_identity(con)
    if tables == 0:
        state = "empty"
    elif app_id != APPLICATION_ID:
        state = "not_ours"
    elif user_version > SCHEMA_VERSION:
        state = "future"
    elif user_version != SCHEMA_VERSION:
        state = "corrupt"
    elif schema_version != str(SCHEMA_VERSION):
        state = "corrupt"
    else:
        names = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        state = "ours" if all(t in names for t in REQUIRED_TABLES) else "corrupt"
    return LedgerIdentity(state=state, app_id=app_id, user_version=user_version,
                          schema_version=schema_version, tables=tables)


def _db_identity(path: Path) -> str:
    st = os.stat(path)
    return f"{getattr(st, 'st_dev', 0)}:{getattr(st, 'st_ino', 0)}"


def _meta_get(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return None if row is None else str(row[0])


def _meta_set(con: sqlite3.Connection, key: str, value: str, now: str) -> None:
    con.execute(
        "INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, now))


def initialize(db_path: Path, *, root: Path, rules_hash: str,
               tool_version: str = TOOL_VERSION, now: str | None = None) -> InitResult:
    now = now or iso_utc()
    path = Path(db_path)
    existed = path.exists()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoreError(f"원장 디렉터리를 만들 수 없습니다: {path.parent}",
                         code="HA-S002") from exc
    from .paths import resolve_db_path
    resolve_db_path(str(path), Path(root))
    con = connect(path)
    created = False
    try:
        ident = check_identity(con)
        if ident.state == "ours":
            stored_root = _meta_get(con, "root")
            if stored_root and stored_root != str(root):
                raise ValidationError(
                    f"원장 루트가 다릅니다: 원장={stored_root} / --root={root}",
                    code="HA-V004", hint="새 루트에는 새 --db를 지정하세요")
        elif ident.state == "future":
            raise LedgerError(f"미래 스키마입니다(user_version={ident.user_version})",
                              code="HA-L003")
        elif ident.state == "not_ours":
            raise LedgerError("다른 프로그램의 SQLite DB입니다", code="HA-L004")
        elif ident.state == "corrupt":
            raise LedgerError("원장이 손상되었습니다(테이블·meta 불일치)", code="HA-L002")
        try:
            mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise StoreError(f"WAL 모드를 켤 수 없습니다: {exc}", code="HA-S004") from exc
        if str(mode).lower() != "wal":
            raise StoreError("이 파일시스템은 SQLite WAL을 지원하지 않습니다",
                             code="HA-S004",
                             hint="네트워크 드라이브가 아닌 로컬 경로를 --db로 지정하세요")
        con.execute(f"PRAGMA application_id={APPLICATION_ID}")
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        con.executescript(CORE_STATEMENTS)
        identity = _db_identity(path)
        pairs = {
            "schema_version": str(SCHEMA_VERSION),
            "tool_version": tool_version,
            "root": str(root),
            "rules_hash": rules_hash,
            "created_at": now,
            "chain_version": CHAIN_VERSION,
            "db_identity": identity,
            "db_path": str(path.resolve()),
            "ignore_hash": hashlib.sha256(b"").hexdigest(),
            "last_scan_partial": "0",
            "last_scan_run_id": "",
            "last_scan_at": "",
        }
        for key, value in pairs.items():
            if _meta_get(con, key) is None or key in ("rules_hash", "tool_version"):
                _meta_set(con, key, value, now)
        if not existed or ident.state in ("empty",):
            created = True
        if created:
            with transaction(con):
                append_audit(con, run_id=None, event_type="init",
                             subject_id=str(root),
                             payload={"schema_version": SCHEMA_VERSION,
                                      "rules_hash": rules_hash,
                                      "tool_version": tool_version,
                                      "chain_version": CHAIN_VERSION},
                             now=now)
        if os.name == "posix":
            try:
                os.chmod(path, stat_mod.S_IRUSR | stat_mod.S_IWUSR)
            except OSError:  # pragma: no cover - 방어
                pass
        if _meta_get(con, "db_identity") != identity:
            _meta_set(con, "db_identity", identity, now)
    finally:
        con.close()
    return InitResult(db_path=path, created=created, schema_version=SCHEMA_VERSION,
                      root=Path(root), rules_hash=rules_hash)


def open_ledger(db_path: Path, *, readonly: bool = False,
                check_db_identity: bool = True) -> sqlite3.Connection:
    path = Path(db_path)
    if path.exists() and is_reparse(path):
        raise StoreError(f"원장 경로가 링크/reparse point입니다: {path}", code="HA-S005")
    con = connect(path, readonly=readonly)
    ident = check_identity(con)
    if ident.state in ("empty", "missing"):
        con.close()
        raise LedgerError(f"원장이 없거나 비어 있습니다: {path}", code="HA-L001",
                          hint="`hobble-audit init`을 실행하세요")
    if ident.state == "future":
        con.close()
        raise LedgerError("미래 스키마의 원장입니다", code="HA-L003")
    if ident.state == "not_ours":
        con.close()
        raise LedgerError("다른 프로그램의 SQLite DB입니다", code="HA-L004")
    if ident.state == "corrupt":
        con.close()
        raise LedgerError("원장이 손상되었습니다", code="HA-L002")
    if check_db_identity and path.exists():
        expected = _meta_get(con, "db_identity")
        actual = _db_identity(path)
        if expected and expected != actual:
            con.close()
            raise LedgerError(
                f"원장 동일성이 다릅니다(교체 의심): 기대={expected} 실제={actual}",
                code="HA-L006", detail={"expected": expected, "actual": actual},
                hint="복사한 원장을 쓰려면 새 --db로 init하세요")
    return con


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    _retry(lambda: con.execute("BEGIN IMMEDIATE"))
    try:
        yield con
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:  # pragma: no cover - 방어
            pass
        raise
    else:
        _retry(lambda: con.execute("COMMIT"))


# --------------------------------------------------------------------------
# 체인·다이제스트
# --------------------------------------------------------------------------
def _f(value: str) -> str:
    return f"{len(value)}:{value}"


def _sha_or_empty(text: str | None) -> str:
    return "" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_hash(prev_hash: str, run_id: str | None, event_type: str,
                subject_id: str, created_at: str, payload_json: str) -> str:
    preimage = "".join(_f(v) for v in (
        CHAIN_VERSION, prev_hash, run_id or "", event_type,
        subject_id, created_at, payload_json))
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def decision_digest(*, decision_id: str, finding_id: str, action: str, reason: str,
                    eval_before_json: str | None, eval_after_json: str | None,
                    eval_delta_json: str | None, eval_verdict: str | None,
                    decided_by: str, decided_at: str, supersedes_id: str | None,
                    rule_id: str, snippet_hash: str) -> str:
    canon = json.dumps({
        "decision_id": decision_id, "finding_id": finding_id,
        "action": action, "reason": reason,
        "eval_before_sha": _sha_or_empty(eval_before_json),
        "eval_after_sha": _sha_or_empty(eval_after_json),
        "eval_delta_sha": _sha_or_empty(eval_delta_json),
        "eval_verdict": eval_verdict or "",
        "decided_by": decided_by, "decided_at": decided_at,
        "supersedes_id": supersedes_id or "",
        "rule_id": rule_id, "snippet_hash": snippet_hash,
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def digest_for_decision(decision: Decision) -> str:
    return decision_digest(
        decision_id=decision.decision_id, finding_id=decision.finding_id,
        action=decision.action.value, reason=decision.reason,
        eval_before_json=decision.eval_before_json,
        eval_after_json=decision.eval_after_json,
        eval_delta_json=decision.eval_delta_json,
        eval_verdict=None if decision.eval_verdict is None else decision.eval_verdict.value,
        decided_by=decision.decided_by, decided_at=decision.decided_at,
        supersedes_id=decision.supersedes_id, rule_id=decision.rule_id,
        snippet_hash=decision.snippet_hash)


def append_audit(con: sqlite3.Connection, *, run_id: str | None, event_type: str,
                 subject_id: str, payload: Mapping[str, Any], now: str) -> str:
    payload_json = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False)
    row = con.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else GENESIS
    digest = _event_hash(prev, run_id, event_type, subject_id, now, payload_json)
    con.execute(
        "INSERT INTO audit_events(run_id,event_type,subject_id,payload_json,"
        "created_at,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
        (run_id, event_type, subject_id, payload_json, now, prev, digest))
    return digest


def verify_chain(con: sqlite3.Connection, *,
                 limit: int | None = CHAIN_VERIFY_LIMIT) -> ChainStatus:
    chain_version = _meta_get(con, "chain_version")
    if chain_version is not None and chain_version != CHAIN_VERSION:
        raise LedgerError(f"알 수 없는 chain_version: {chain_version}", code="HA-L007")
    total = int(con.execute("SELECT count(*) FROM audit_events").fetchone()[0])
    if total == 0:
        return ChainStatus(state="empty", checked=0, head=None, broken_at=None)
    if limit is None or limit >= total:
        rows = con.execute("SELECT * FROM audit_events ORDER BY id ASC").fetchall()
        partial = False
    else:
        rows = con.execute(
            "SELECT * FROM (SELECT * FROM audit_events ORDER BY id DESC LIMIT ?) "
            "ORDER BY id ASC", (limit,)).fetchall()
        partial = True
    prev_hash = rows[0]["prev_hash"]
    for idx, row in enumerate(rows):
        expected = _event_hash(row["prev_hash"], row["run_id"], row["event_type"],
                               row["subject_id"], row["created_at"], row["payload_json"])
        if expected != row["hash"]:
            return ChainStatus(state="broken", checked=idx + 1, head=None,
                               broken_at=int(row["id"]),
                               detail="해시 재계산 불일치")
        if idx > 0 and row["prev_hash"] != prev_hash:
            return ChainStatus(state="broken", checked=idx + 1, head=None,
                               broken_at=int(row["id"]), detail="prev_hash 연결 불일치")
        prev_hash = row["hash"]
    return ChainStatus(state="partial" if partial else "ok", checked=len(rows),
                       head=rows[-1]["hash"], broken_at=None)


# --------------------------------------------------------------------------
# 실행(run)
# --------------------------------------------------------------------------
def record_run_start(con: sqlite3.Connection, *, run_id: str, command: str, root: str,
                     args_json: str, rules_hash: str | None,
                     tool_version: str = TOOL_VERSION,
                     started_at: str) -> None:
    con.execute(
        "INSERT INTO runs(run_id,command,root,args_json,rules_hash,tool_version,"
        "schema_version,started_at,status) VALUES(?,?,?,?,?,?,?,?,'running')",
        (run_id, command, root, args_json, rules_hash, tool_version,
         SCHEMA_VERSION, started_at))


def record_run_end(con: sqlite3.Connection, *, run_id: str, status: str,
                   exit_code: int, stats_json: str, finished_at: str) -> None:
    con.execute(
        "UPDATE runs SET status=?, exit_code=?, stats_json=?, finished_at=? "
        "WHERE run_id=?", (status, exit_code, stats_json, finished_at, run_id))


# --------------------------------------------------------------------------
# finding
# --------------------------------------------------------------------------
def _row_to_finding(row: sqlite3.Row) -> FindingRow:
    return FindingRow(
        finding_id=row["finding_id"], rule_id=row["rule_id"],
        file_path=row["file_path"], line_start=int(row["line_start"]),
        line_end=int(row["line_end"]), col_start=int(row["col_start"]),
        col_end=int(row["col_end"]), snippet_hash=row["snippet_hash"],
        snippet_preview=row["snippet_preview"],
        confidence=Confidence(row["confidence"]),
        status=FindingStatus(row["status"]),
        target_model=row["target_model"], occurrences=int(row["occurrences"]),
        guarded=bool(row["guarded"]), first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"], stale_since=row["stale_since"])


def get_finding(con: sqlite3.Connection, finding_id: str) -> FindingRow | None:
    row = con.execute("SELECT * FROM findings WHERE finding_id=?",
                      (finding_id,)).fetchone()
    return None if row is None else _row_to_finding(row)


def current_findings(con: sqlite3.Connection, *,
                     include_stale: bool = False) -> list[FindingRow]:
    sql = "SELECT * FROM findings"
    if not include_stale:
        sql += " WHERE stale_since IS NULL"
    sql += " ORDER BY rule_id, file_path, line_start, finding_id"
    return [_row_to_finding(row) for row in con.execute(sql)]


def upsert_findings(con: sqlite3.Connection, *, run_id: str,
                    findings: Sequence[Finding], now: str) -> UpsertStats:
    fresh = updated = occurrences = restaled = 0
    for finding in findings:
        row = con.execute("SELECT * FROM findings WHERE finding_id=?",
                          (finding.finding_id,)).fetchone()
        if row is None:
            con.execute(
                "INSERT INTO findings(finding_id,rule_id,file_path,line_start,line_end,"
                "col_start,col_end,snippet_hash,snippet_preview,confidence,status,"
                "target_model,occurrences,guarded,first_seen_at,last_seen_at,"
                "first_run_id,last_run_id,stale_since,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                finding.ledger_row(run_id=run_id, now=now))
            fresh += 1
            occurrences += max(1, finding.occurrences)
            append_audit(con, run_id=run_id, event_type="finding_first_seen",
                         subject_id=finding.finding_id,
                         payload={"finding_id": finding.finding_id,
                                  "rule_id": finding.rule_id,
                                  "file_path": finding.file_path,
                                  "confidence": finding.confidence.value,
                                  "snippet_hash": finding.snippet_hash},
                         now=now)
            continue
        last_seen = str(row["last_seen_at"])
        effective_now = now if now >= last_seen else last_seen
        was_stale = row["stale_since"] is not None
        if was_stale:
            restaled += 1
        con.execute(
            "UPDATE findings SET last_seen_at=?, last_run_id=?, occurrences=?, "
            "confidence=?, snippet_preview=?, target_model=?, stale_since=NULL, "
            "updated_at=?, guarded=? WHERE finding_id=?",
            (effective_now, run_id, max(1, finding.occurrences),
             finding.confidence.value, finding.ledger_row(run_id=run_id, now=now)[8],
             finding.target_model, effective_now, 1 if finding.guard_id else 0,
             finding.finding_id))
        updated += 1
        occurrences += max(1, finding.occurrences)
    return UpsertStats(fresh=fresh, updated=updated, occurrences=occurrences,
                       restaled=restaled)


def mark_stale(con: sqlite3.Connection, *, run_id: str, now: str,
               scanned_paths: frozenset[str], partial: bool) -> int:
    """관측 범위(`scanned_paths`) 밖 finding은 건드리지 않는다(v1.1, A10)."""
    rows = con.execute(
        "SELECT finding_id, file_path FROM findings "
        "WHERE stale_since IS NULL AND last_run_id <> ?", (run_id,)).fetchall()
    count = 0
    for row in rows:
        if row["file_path"] not in scanned_paths:
            continue
        con.execute("UPDATE findings SET stale_since=?, updated_at=? "
                    "WHERE finding_id=?", (now, now, row["finding_id"]))
        append_audit(con, run_id=run_id, event_type="finding_restaled",
                     subject_id=row["finding_id"],
                     payload={"finding_id": row["finding_id"],
                              "file_path": row["file_path"], "partial": partial},
                     now=now)
        count += 1
    return count


# --------------------------------------------------------------------------
# 결정
# --------------------------------------------------------------------------
_ACTION_STATUS = {
    Action.KEEP: FindingStatus.KEPT,
    Action.MEASURE: FindingStatus.MEASURING,
    Action.DEFER: FindingStatus.DEFERRED,
    Action.REMOVE: FindingStatus.REMOVED,
}


def _row_to_decision(row: sqlite3.Row) -> Decision:
    verdict = row["eval_verdict"]
    return Decision(
        decision_id=row["decision_id"], finding_id=row["finding_id"],
        action=Action(row["action"]), reason=row["reason"],
        rule_id=row["rule_id"], snippet_hash=row["snippet_hash"],
        target_model=row["target_model"],
        eval_before_json=row["eval_before_json"],
        eval_after_json=row["eval_after_json"],
        eval_delta_json=row["eval_delta_json"],
        eval_verdict=None if verdict is None else EvalVerdict(verdict),
        decided_by=row["decided_by"], decided_at=row["decided_at"],
        supersedes_id=row["supersedes_id"], defer_until=row["defer_until"])


def decisions_for(con: sqlite3.Connection, finding_id: str) -> list[Decision]:
    rows = con.execute(
        "SELECT * FROM decisions WHERE finding_id=? "
        "ORDER BY decided_at ASC, decision_id ASC", (finding_id,)).fetchall()
    return [_row_to_decision(row) for row in rows]


def latest_decisions(con: sqlite3.Connection, *,
                     finding_ids: Sequence[str] | None = None) -> dict[str, Decision]:
    if finding_ids is not None and not finding_ids:
        return {}
    sql = ("SELECT d.* FROM decisions d JOIN ("
           "SELECT finding_id, MAX(decided_at || '|' || decision_id) AS k "
           "FROM decisions {where} GROUP BY finding_id) m "
           "ON d.finding_id=m.finding_id "
           "AND (d.decided_at || '|' || d.decision_id)=m.k").format(
        where="" if finding_ids is None else
        "WHERE finding_id IN (%s)" % ",".join("?" for _ in finding_ids))
    params = () if finding_ids is None else tuple(finding_ids)
    return {row["finding_id"]: _row_to_decision(row) for row in con.execute(sql, params)}


def _latest_for(con: sqlite3.Connection, finding_id: str) -> Decision | None:
    row = con.execute(
        "SELECT * FROM decisions WHERE finding_id=? "
        "ORDER BY decided_at DESC, decision_id DESC LIMIT 1", (finding_id,)).fetchone()
    return None if row is None else _row_to_decision(row)


ALLOWED_TRANSITIONS = {
    FindingStatus.OPEN: {Action.KEEP, Action.MEASURE, Action.DEFER, Action.REMOVE},
    FindingStatus.KEPT: {Action.KEEP, Action.MEASURE, Action.DEFER, Action.REMOVE},
    FindingStatus.MEASURING: {Action.KEEP, Action.MEASURE, Action.DEFER, Action.REMOVE},
    FindingStatus.DEFERRED: {Action.KEEP, Action.MEASURE, Action.DEFER, Action.REMOVE},
    FindingStatus.REMOVED: {Action.KEEP, Action.MEASURE},
}


def insert_decision(con: sqlite3.Connection, decision: Decision, *,
                    now: str | None = None) -> None:
    """`BEGIN IMMEDIATE` 안에서 최신 결정을 재조회하고 상태 전이를 강제한다."""
    now = now or iso_utc()
    with transaction(con):
        finding = get_finding(con, decision.finding_id)
        if finding is None:
            raise ValidationError(f"원장에 없는 finding id: {decision.finding_id}",
                                  code="HA-V013")
        latest = _latest_for(con, decision.finding_id)
        latest_id = None if latest is None else latest.decision_id
        if latest_id != decision.supersedes_id:
            raise ValidationError(
                "다른 결정이 먼저 기록됐습니다 — 다시 실행하세요", code="HA-V009",
                detail={"expected": latest_id, "got": decision.supersedes_id})
        if decision.supersedes_id is not None and latest is not None \
                and latest.finding_id != decision.finding_id:
            raise ValidationError("supersedes_id가 다른 finding의 결정입니다",
                                  code="HA-V005")
        allowed = ALLOWED_TRANSITIONS.get(finding.status, set())
        if decision.action not in allowed:
            raise ValidationError(
                f"허용되지 않는 상태 전이: {finding.status.value} → "
                f"{decision.action.value}", code="HA-V006")
        try:
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "target_model,eval_before_json,eval_after_json,eval_delta_json,"
                "eval_verdict,decided_by,decided_at,supersedes_id,defer_until,"
                "rule_id,snippet_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (decision.decision_id, decision.finding_id, decision.action.value,
                 decision.reason, decision.target_model,
                 decision.eval_before_json, decision.eval_after_json,
                 decision.eval_delta_json,
                 None if decision.eval_verdict is None else decision.eval_verdict.value,
                 decision.decided_by, decision.decided_at, decision.supersedes_id,
                 decision.defer_until, decision.rule_id, decision.snippet_hash))
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"결정을 기록할 수 없습니다(무결성): {exc}",
                                  code="HA-V005", detail={"error": str(exc)}) from exc
        status = _ACTION_STATUS[decision.action]
        con.execute("UPDATE findings SET status=?, updated_at=? WHERE finding_id=?",
                    (status.value, now, decision.finding_id))
        append_audit(con, run_id=None, event_type="decision",
                     subject_id=decision.decision_id,
                     payload={"finding_id": decision.finding_id,
                              "action": decision.action.value,
                              "decided_at": decision.decided_at,
                              "rule_id": decision.rule_id,
                              "snippet_hash": decision.snippet_hash,
                              "decision_digest": digest_for_decision(decision)},
                     now=now)


# --------------------------------------------------------------------------
# 트레이스
# --------------------------------------------------------------------------
def record_trace(con: sqlite3.Connection, summary: TraceSummary, *,
                 run_id: str, now: str) -> TraceRecordResult:
    metrics_json = json.dumps(summary.to_dict(), ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False)
    row = con.execute("SELECT * FROM trace_summaries WHERE trace_id=?",
                      (summary.trace_id,)).fetchone()
    if row is not None:
        if row["metrics_json"] == metrics_json:
            return TraceRecordResult(trace_id=summary.trace_id, unchanged=True,
                                     run_id=run_id)
        raise InternalError(
            f"같은 trace_id로 다른 요약이 나왔습니다(결정성 위반): {summary.trace_id}",
            code="HA-X001")
    con.execute(
        "INSERT INTO trace_summaries(trace_id,run_id,file_name,file_sha256,format,"
        "schema_version,window,events,runs,calls,calls_with_hash,duplicate_calls,"
        "duplicate_ratio,reviews,per_call_reviews,reviewer_ratio,early_stops,"
        "early_stop_unverified,runs_without_clock,delegation_duplicates,retry_bursts,"
        "ignored_events,strength,metrics_json,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (summary.trace_id, run_id, summary.file_name, summary.file_sha256,
         summary.format, SCHEMA_VERSION, summary.window, summary.events,
         summary.runs, summary.calls, summary.calls_with_hash,
         summary.duplicate_calls, summary.duplicate_ratio, summary.reviews,
         summary.per_call_reviews, summary.reviewer_ratio, summary.early_stops,
         summary.early_stop_unverified, summary.runs_without_clock,
         summary.delegation_duplicates, summary.retry_bursts,
         summary.ignored_events, summary.strength, metrics_json, now))
    append_audit(con, run_id=run_id, event_type="trace", subject_id=summary.trace_id,
                 payload={"trace_id": summary.trace_id,
                          "file_sha256": summary.file_sha256,
                          "calls": summary.calls,
                          "strength": summary.strength}, now=now)
    return TraceRecordResult(trace_id=summary.trace_id, unchanged=False, run_id=run_id)


def latest_trace(con: sqlite3.Connection, *,
                 max_age_days: int = 30) -> TraceSummary | None:
    row = con.execute("SELECT * FROM trace_summaries ORDER BY created_at DESC, "
                      "trace_id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    metrics = json.loads(row["metrics_json"])
    return TraceSummary(
        trace_id=row["trace_id"], file_name=row["file_name"],
        file_sha256=row["file_sha256"], format=row["format"],
        window=int(row["window"]), events=int(row["events"]), runs=int(row["runs"]),
        calls=int(row["calls"]), calls_with_hash=int(row["calls_with_hash"]),
        duplicate_calls=int(row["duplicate_calls"]),
        duplicate_ratio=float(row["duplicate_ratio"]),
        reviews=int(row["reviews"]), per_call_reviews=int(row["per_call_reviews"]),
        reviewer_ratio=float(row["reviewer_ratio"]),
        early_stops=int(row["early_stops"]),
        early_stop_unverified=int(row["early_stop_unverified"]),
        runs_without_clock=int(row["runs_without_clock"]),
        delegation_duplicates=int(row["delegation_duplicates"]),
        retry_bursts=int(row["retry_bursts"]),
        ignored_events=int(row["ignored_events"]), strength=row["strength"],
        metrics=metrics)


# --------------------------------------------------------------------------
# meta·내보내기·집계
# --------------------------------------------------------------------------
def write_meta(con: sqlite3.Connection, key: str, value: str, *, now: str) -> None:
    _meta_set(con, key, value, now)


def read_meta(con: sqlite3.Connection, key: str) -> str | None:
    return _meta_get(con, key)


def row_count(con: sqlite3.Connection) -> Mapping[str, int]:
    out: dict[str, int] = {}
    for table in REQUIRED_TABLES:
        out[table] = int(con.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    return out


def export_jsonl(con: sqlite3.Connection, out: Path, *, now: str) -> ExportResult:
    from .report import write_atomic

    with transaction(con):
        head = append_audit(con, run_id=None, event_type="export",
                            subject_id=str(Path(out)), payload={"path": str(Path(out))},
                            now=now)
    counts = row_count(con)
    records: list[str] = []
    header = {
        "type": "header", "schema": "hobble-ledger/1",
        "schema_version": SCHEMA_VERSION, "tool_version": TOOL_VERSION,
        "root": _meta_get(con, "root"), "rules_hash": _meta_get(con, "rules_hash"),
        "exported_at": now, "chain_head": head,
        "ignore_hash": _meta_get(con, "ignore_hash"),
        "counts": {"findings": counts["findings"], "decisions": counts["decisions"],
                   "runs": counts["runs"], "traces": counts["trace_summaries"],
                   "audit": counts["audit_events"]},
    }
    records.append(json.dumps(header, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")))
    for row in con.execute("SELECT * FROM findings ORDER BY finding_id").fetchall():
        records.append(json.dumps({"type": "finding", **{k: row[k] for k in row.keys()}},
                                  ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))
    for row in con.execute("SELECT * FROM decisions ORDER BY decision_id").fetchall():
        records.append(json.dumps({"type": "decision", **{k: row[k] for k in row.keys()}},
                                  ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))
    for row in con.execute("SELECT * FROM runs ORDER BY run_id").fetchall():
        records.append(json.dumps({"type": "run", **{k: row[k] for k in row.keys()}},
                                  ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))
    for row in con.execute("SELECT * FROM trace_summaries ORDER BY trace_id").fetchall():
        records.append(json.dumps({"type": "trace", **{k: row[k] for k in row.keys()}},
                                  ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))
    for row in con.execute("SELECT * FROM audit_events ORDER BY id").fetchall():
        records.append(json.dumps({"type": "audit", **{k: row[k] for k in row.keys()}},
                                  ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))
    text = "\n".join(records) + "\n"
    write_atomic(Path(out), text)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ExportResult(path=Path(out), records=len(records), sha256=digest,
                        chain_head=head)


def verify_export(path: Path, *, expect_head: str | None = None) -> tuple[bool, str | None]:
    """내보낸 JSONL의 감사 체인을 재계산하고 헤더 head와 대조한다."""
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise StoreError(f"내보낸 파일을 읽을 수 없습니다: {path}", code="HA-S003") from exc
    if not lines:
        return False, None
    header = json.loads(lines[0])
    head = header.get("chain_head")
    prev: str | None = None
    last_hash: str | None = None
    for line in lines[1:]:
        rec = json.loads(line)
        if rec.get("type") != "audit":
            continue
        expected = _event_hash(rec["prev_hash"], rec.get("run_id"), rec["event_type"],
                               rec["subject_id"], rec["created_at"],
                               rec["payload_json"])
        if expected != rec["hash"]:
            return False, last_hash
        if prev is not None and rec["prev_hash"] != prev:
            return False, last_hash
        prev = rec["hash"]
        last_hash = rec["hash"]
    target = expect_head if expect_head is not None else head
    return (last_hash == target and (head is None or last_hash == head)), last_hash
