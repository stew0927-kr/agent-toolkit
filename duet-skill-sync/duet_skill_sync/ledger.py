"""SQLite WAL 원장 (§4): DDL·append-only·해시 체인·조회."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from ._ddl import CORE_STATEMENTS, SCHEMA_SQL
from . import text as text_mod
from .errors import InternalError, LedgerError
from .models import (
    APPLICATION_ID, CHAIN_VERSION, DB_DIRNAME, DB_FILENAME, GENESIS,
    SCHEMA_VERSION, TOOL_VERSION, DriftEntry, DriftState, ExportResult,
    Finding, LintResult, Severity, Skip, Surface, Target, TrackedUnit, UnitKind,
    BundleResult, Waiver,
)

BUSY_TIMEOUT_MS = 5000
ACTOR = "local-user"


def set_actor(value: str | None) -> None:
    """`DSS_ACTOR` — 유예의 decided_by(인증이 아니라 기록). 64자로 자른다."""
    global ACTOR
    name = (value or "").strip()
    ACTOR = name[:64] if name else "local-user"

BUSY_RETRIES = (50, 150, 400)

REQUIRED_TABLES = frozenset({
    "schema_meta", "runs", "snapshots", "sources", "snapshot_sources", "lint_runs",
    "waivers", "lint_findings", "exports", "export_units", "bundles",
    "export_artifacts", "drift_events", "audit_events",
})


@dataclass(frozen=True)
class InitResult:
    db_path: Path
    created: bool
    schema_version: int
    root: str
    root_id: str


@dataclass(frozen=True)
class LedgerIdentity:
    state: str
    app_id: int
    user_version: int
    tables: int
    detail: str = ""


@dataclass(frozen=True)
class UpsertStats:
    fresh: int
    updated: int
    deleted: int


@dataclass(frozen=True)
class ChainStatus:
    state: str
    checked: int
    head: str
    broken_at: int | None = None
    detail: str = ""


def open_ledger(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """`connect`의 공개 이름(공개 API)."""
    return connect(db_path, readonly=readonly)


def default_db_path(root: Path) -> Path:
    return Path(root) / DB_DIRNAME / DB_FILENAME


def connect(db_path: Path, *, readonly: bool = False,
            timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    db_path = Path(db_path)
    try:
        if readonly:
            uri = f"file:{db_path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                                  isolation_level=None)
        else:
            con = sqlite3.connect(str(db_path), timeout=timeout_ms / 1000.0,
                                  isolation_level=None)
    except sqlite3.Error as exc:
        raise LedgerError("DSS-D005", detail=str(exc)) from exc
    con.row_factory = sqlite3.Row
    con.isolation_level = None
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
        # SQLite의 `INSERT OR REPLACE`는 기본값에서 **DELETE 트리거를 발화시키지 않는다**.
        # 그러면 append-only 5표의 행을 PK를 맞춰 통째로 갈아 끼워 이력 내용을 바꿀 수 있다
        # (T8 우회). recursive_triggers를 켜면 REPLACE의 암묵 DELETE가 트리거를 발화해
        # `RAISE(ABORT)`가 걸린다.
        con.execute("PRAGMA recursive_triggers=ON")
    except sqlite3.Error as exc:  # pragma: no cover
        con.close()
        raise LedgerError("DSS-D005", detail=str(exc)) from exc
    return con


def _pragma(con: sqlite3.Connection, name: str) -> Any:
    row = con.execute(f"PRAGMA {name}").fetchone()
    return row[0] if row is not None else None


def check_identity(con: sqlite3.Connection) -> LedgerIdentity:
    try:
        return _check_identity(con)
    except sqlite3.DatabaseError as exc:
        # SQLite 파일이 아닌 대상(`--db`에 텍스트 파일 등)은 「우리 원장 아님」으로 접는다.
        # 그대로 두면 남의 파일에 INSERT를 시도해 D005로 보인다.
        return LedgerIdentity("not_ours", 0, 0, 0, detail=str(exc))


def _check_identity(con: sqlite3.Connection) -> LedgerIdentity:
    tables = con.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchone()[0]
    app_id = int(_pragma(con, "application_id") or 0)
    user_version = int(_pragma(con, "user_version") or 0)
    if tables == 0:
        return LedgerIdentity("empty", app_id, user_version, 0)
    if user_version > SCHEMA_VERSION:
        return LedgerIdentity("future", app_id, user_version, tables)
    if app_id != APPLICATION_ID:
        return LedgerIdentity("not_ours", app_id, user_version, tables)
    names = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    missing = REQUIRED_TABLES - names
    if missing or user_version != SCHEMA_VERSION:
        return LedgerIdentity("corrupt", app_id, user_version, tables,
                              detail="missing tables: " + ",".join(sorted(missing)))
    try:
        row = con.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    except sqlite3.Error as exc:
        return LedgerIdentity("corrupt", app_id, user_version, tables, detail=str(exc))
    if row is None or str(row[0]) != str(SCHEMA_VERSION):
        return LedgerIdentity("corrupt", app_id, user_version, tables,
                              detail="schema_meta.schema_version")
    return LedgerIdentity("ours", app_id, user_version, tables)


def _retry(con: sqlite3.Connection, fn, *args, **kwargs):
    last: Exception | None = None
    for delay in (0,) + BUSY_RETRIES:
        if delay:
            time.sleep(delay / 1000.0)
        try:
            return fn(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            last = exc
            msg = str(exc).lower()
            if "locked" not in msg and "busy" not in msg:
                raise LedgerError("DSS-D005", detail=str(exc)) from exc
    raise LedgerError("DSS-D005", detail=str(last))


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    if con.in_transaction:
        yield con
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def initialize(db_path: Path, *, root: Path, tool_version: str = TOOL_VERSION,
               rulepack_hash: str, policy_hash: str, now: int) -> InitResult:
    db_path = Path(db_path)
    root_str = os.path.normcase(os.path.realpath(str(root)))
    from .paths import root_id as compute_root_id
    rid = compute_root_id(root)
    created = False
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LedgerError("DSS-E009", detail=str(exc)) from exc
    con = connect(db_path)
    try:
        identity = check_identity(con)
        if identity.state == "future":
            raise LedgerError("DSS-D002", detail=str(identity.user_version))
        if identity.state == "not_ours":
            raise LedgerError("DSS-D003", detail=str(db_path))
        if identity.state == "corrupt":
            raise LedgerError("DSS-D008", detail=identity.detail)
        if identity.state in ("empty",):
            mode = _pragma(con, "journal_mode")
            if str(mode).lower() != "wal":
                mode = con.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise LedgerError("DSS-D006", detail=str(mode))
            con.execute("PRAGMA synchronous=FULL")
            con.execute(f"PRAGMA application_id={APPLICATION_ID}")
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            con.executescript(SCHEMA_SQL)
            created = True
        else:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            stored_root = read_meta(con, "root_id")
            if stored_root and stored_root != rid:
                raise LedgerError("DSS-D007", detail=f"{stored_root} != {rid}")
        with transaction(con):
            defaults = {
                "schema_version": str(SCHEMA_VERSION),
                "tool_version": tool_version,
                "root": root_str,
                "root_id": rid,
                "rulepack_hash": rulepack_hash,
                "policy_hash": policy_hash,
                "created_at": str(int(now)),
                "chain_version": CHAIN_VERSION,
                "chain_count": "0",
                "chain_head": GENESIS,
                "db_path": str(db_path),
            }
            for key, value in defaults.items():
                if read_meta(con, key) is None:
                    _write_meta(con, key, value, now=now)
            st = os.stat(str(db_path))
            _write_meta(con, "db_identity", f"{st.st_dev}:{st.st_ino}", now=now)
        if created:
            with transaction(con):
                append_audit(con, run_id=None, event_type="init", subject_id=rid,
                             payload={"tool_version": tool_version,
                                      "schema_version": SCHEMA_VERSION,
                                      "created": True}, now=now)
        if os.name == "posix":
            try:
                os.chmod(str(db_path), 0o600)
            except OSError:  # pragma: no cover
                pass
    finally:
        con.close()
    return InitResult(db_path=db_path, created=created, schema_version=SCHEMA_VERSION,
                      root=root_str, root_id=rid)


def record_run_start(con: sqlite3.Connection, *, run_id: str, command: str, root: str,
                     args_json: str, tool_version: str, now: int,
                     root_id: str | None = None) -> None:
    if root_id is None:
        root_id = read_meta(con, "root_id") or "0" * 16

    def _do() -> None:
        with transaction(con):
            con.execute(
                "INSERT INTO runs (run_id, command, root, root_id, args_json, tool_version,"
                " schema_version, started_at, status) VALUES (?,?,?,?,?,?,?,?, 'running')",
                (run_id, command, root, root_id, args_json, tool_version,
                 SCHEMA_VERSION, int(now)))

    _retry(con, _do)


def record_run_end(con: sqlite3.Connection, *, run_id: str, status: str, exit_code: int,
                   stats_json: str, now: int) -> None:
    def _do() -> None:
        with transaction(con):
            con.execute(
                "UPDATE runs SET status=?, exit_code=?, stats_json=?, finished_at=?"
                " WHERE run_id=? AND status='running'",
                (status, int(exit_code), stats_json, int(now), run_id))

    try:
        _retry(con, _do)
    except (sqlite3.Error, LedgerError):
        pass


def snapshot_id_for_surface(surface: Surface, rulepack_hash: str, policy_hash: str) -> str:
    payload = f"{surface.tree_hash}:{rulepack_hash}:{policy_hash}"
    return "snp-" + text_mod.sha256_hex(payload)[:16]


def record_snapshot(con: sqlite3.Connection, surface: Surface, *, run_id: str,
                    now: int, rulepack_hash: str, policy_hash: str) -> str:
    snapshot_id = snapshot_id_for_surface(surface, rulepack_hash, policy_hash)
    row = con.execute("SELECT snapshot_id FROM snapshots WHERE snapshot_id=?",
                      (snapshot_id,)).fetchone()
    if row is not None:
        return snapshot_id
    skipped = [s.reason.value for s in surface.skipped]
    with transaction(con):
        con.execute(
            "INSERT INTO snapshots (snapshot_id, root, root_id, tree_hash, source_count,"
            " bytes_total, rulepack_hash, policy_hash, tool_version, created_at, partial,"
            " skipped_json, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (snapshot_id, os.path.normcase(str(surface.root)), surface.root_id,
             surface.tree_hash, len(surface.sources),
             sum(d.bytes_len for d in surface.sources), rulepack_hash, policy_hash,
             TOOL_VERSION, int(now), 1 if surface.partial else 0,
             canonical_json(skipped), run_id))
        _write_meta(con, "channel_count", str(len(surface.channels)), now=now)
    return snapshot_id


def source_id_for(rel_path: str) -> str:
    return "src-" + text_mod.sha256_hex(rel_path)[:16]


def upsert_sources(con: sqlite3.Connection, surface: Surface, *, snapshot_id: str,
                   now: int) -> UpsertStats:
    fresh = updated = deleted = 0
    rels = []
    with transaction(con):
        for doc in surface.sources:
            rels.append(doc.rel_path)
            sid = source_id_for(doc.rel_path)
            row = con.execute("SELECT sha256 FROM sources WHERE source_id=?", (sid,)).fetchone()
            if row is None:
                con.execute(
                    "INSERT INTO sources (source_id, rel_path, kind, unit_key, sha256, bytes,"
                    " line_count, encoding, had_bom, eol, first_seen_at, last_seen_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, doc.rel_path, _source_kind(doc.rel_path), _unit_key(doc.rel_path),
                     doc.sha256, doc.bytes_len, len(doc.lines), doc.encoding,
                     1 if doc.had_bom else 0, doc.eol, int(now), int(now)))
                fresh += 1
            else:
                con.execute(
                    "UPDATE sources SET sha256=?, bytes=?, line_count=?, encoding=?,"
                    " had_bom=?, eol=?, last_seen_at=?, deleted_at=NULL WHERE source_id=?",
                    (doc.sha256, doc.bytes_len, len(doc.lines), doc.encoding,
                     1 if doc.had_bom else 0, doc.eol, int(now), sid))
                if row[0] != doc.sha256:
                    updated += 1
            con.execute(
                "INSERT OR REPLACE INTO snapshot_sources (snapshot_id, source_id, sha256, bytes)"
                " VALUES (?,?,?,?)", (snapshot_id, sid, doc.sha256, doc.bytes_len))
        for row in con.execute("SELECT source_id, rel_path, deleted_at FROM sources").fetchall():
            if row["rel_path"] not in rels and row["deleted_at"] is None:
                con.execute("UPDATE sources SET deleted_at=? WHERE source_id=?",
                            (int(now), row["source_id"]))
                deleted += 1
    return UpsertStats(fresh=fresh, updated=updated, deleted=deleted)


def _source_kind(rel_path: str) -> str:
    if rel_path == "CLAUDE.md":
        return "claude_md"
    if rel_path == "AGENTS.md":
        return "agents_md"
    if rel_path == "duet.yaml":
        return "duet_yaml"
    if rel_path.startswith(".claude/skills/"):
        return "skill"
    return "rule"


def _unit_key(rel_path: str) -> str | None:
    if rel_path.startswith(".claude/skills/"):
        parts = rel_path.split("/")
        return parts[-2] if len(parts) >= 2 else None
    return None


def lint_run_id_for(snapshot_id: str, rulepack_hash: str, policy_hash: str,
                    started_at: int, run_id: str) -> str:
    payload = f"{snapshot_id}:{rulepack_hash}:{policy_hash}:{started_at}:{run_id}"
    return "lr-" + text_mod.sha256_hex(payload)[:16]


def record_lint(con: sqlite3.Connection, result: LintResult, *, snapshot_id: str,
                run_id: str, now: int, waivers: Sequence[Waiver] = ()) -> str:
    lint_run_id = lint_run_id_for(snapshot_id, result.rulepack_hash, result.policy_hash,
                                  now, run_id)
    s = result.summary
    with transaction(con):
        con.execute(
            "INSERT INTO lint_runs (lint_run_id, snapshot_id, run_id, rulepack_hash,"
            " policy_hash, started_at, duration_ms, files, bytes, units, errors, warnings,"
            " infos, waived, guards_suppressed, pairs_skipped, partial, exit_code)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(lint_run_id) DO UPDATE SET snapshot_id=excluded.snapshot_id,"
            " run_id=excluded.run_id, rulepack_hash=excluded.rulepack_hash,"
            " policy_hash=excluded.policy_hash, started_at=excluded.started_at,"
            " files=excluded.files, bytes=excluded.bytes, units=excluded.units,"
            " errors=excluded.errors, warnings=excluded.warnings, infos=excluded.infos,"
            " waived=excluded.waived, guards_suppressed=excluded.guards_suppressed,"
            " pairs_skipped=excluded.pairs_skipped, partial=excluded.partial,"
            " exit_code=excluded.exit_code",
            (lint_run_id, snapshot_id, run_id, result.rulepack_hash, result.policy_hash,
             int(now), 0, s.files, s.bytes, s.units, s.errors, s.warnings, s.infos,
             s.waived, s.guards_suppressed, s.pairs_skipped, 1 if s.partial else 0,
             int(result.exit_code)))
        _insert_waivers(con, waivers, lint_run_id=lint_run_id, now=now)
        for finding in result.findings:
            con.execute(
                "INSERT OR REPLACE INTO lint_findings (lint_run_id, finding_id, rule_id,"
                " severity, file_path, line_start, line_end, col_start, col_end, unit_kind,"
                " unit_key, signal_ids, snippet_hash, preview, occurrences, fix, waived,"
                " waiver_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lint_run_id, finding.finding_id, finding.rule_id, str(finding.severity),
                 finding.file_path, max(1, finding.line_start),
                 max(finding.line_start, finding.line_end),
                 max(1, finding.col_start), max(finding.col_start, finding.col_end),
                 str(finding.unit_kind), finding.unit_key,
                 canonical_json(list(finding.signal_ids)), finding.snippet_hash,
                 finding.preview[:120], max(1, finding.occurrences),
                 (finding.fix or "-")[:400], 1 if finding.waived else 0,
                 finding.waiver_id))
    return lint_run_id


def _insert_waivers(con: sqlite3.Connection, waivers: Sequence[Waiver], *,
                    lint_run_id: str, now: int) -> None:
    for waiver in waivers:
        row = con.execute("SELECT waiver_id FROM waivers WHERE waiver_id=?",
                          (waiver.waiver_id,)).fetchone()
        if row is not None:
            continue
        decided_at = int(now)
        expires = waiver.expires_at
        if expires is not None and expires <= decided_at:
            continue
        con.execute(
            "INSERT INTO waivers (waiver_id, rule_id, file_path, reason, decided_by,"
            " decided_at, first_lint_run_id, expires_at, source, supersedes_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,NULL)",
            (waiver.waiver_id, waiver.rule_id, waiver.file_path, waiver.reason[:500],
             (ACTOR if waiver.decided_by in ("", "local-user") else waiver.decided_by)[:64],
             decided_at, lint_run_id, expires, waiver.source))


def record_waivers(con: sqlite3.Connection, waivers: Sequence[Waiver], *,
                   lint_run_id: str, now: int) -> None:
    with transaction(con):
        _insert_waivers(con, waivers, lint_run_id=lint_run_id, now=now)


def export_id_for(target: str, text_sha256: str, snapshot_id: str, run_id: str) -> str:
    return "exp-" + text_mod.sha256_hex(f"{target}{text_sha256}{snapshot_id}{run_id}")[:16]


def record_export(con: sqlite3.Connection, result: ExportResult, *, snapshot_id: str,
                  run_id: str, now: int, fmt: str, out_path: str | None) -> str:
    export_id = export_id_for(str(result.target), result.text_sha256, snapshot_id, run_id)
    with transaction(con):
        con.execute(
            "INSERT INTO exports (export_id, snapshot_id, lint_run_id, run_id,"
            " target, format, text_sha256, chars, line_count, redactions, controls_removed,"
            " blocked, block_reason, out_path, created_at)"
            " VALUES (?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?)"
            # `exports`는 append-only다(UPDATE 트리거). `DO UPDATE` upsert는 같은 run에서
            # 두 번 기록될 때 트리거와 부딪혀 「append-only」로 죽었다 → 같은 id 재기록은
            # 조용히 무시(`DO NOTHING`)하는 것이 append-only 설계와 맞는다.
            " ON CONFLICT(export_id) DO NOTHING",
            (export_id, snapshot_id, run_id, str(result.target), fmt, result.text_sha256,
             result.chars, result.lines, result.redactions, result.controls_removed,
             1 if result.blocked else 0, result.block_reason, out_path, int(now)))
        if not result.blocked:
            for unit in result.units:
                con.execute(
                    "INSERT OR REPLACE INTO export_units (export_id, unit_kind, unit_key,"
                    " target, source_rel_path, sources_hash, export_sha256, chars, line_count)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (export_id, str(unit.unit_kind), unit.unit_key, str(unit.target),
                     unit.source_rel_path, unit.sources_hash, unit.sha256,
                     unit.chars, unit.lines))
    return export_id


def bundle_id_for(manifest_sha256: str, snapshot_id: str, run_id: str) -> str:
    return "bnd-" + text_mod.sha256_hex(f"{manifest_sha256}{snapshot_id}{run_id}")[:16]


def record_bundle(con: sqlite3.Connection, result: BundleResult, *, snapshot_id: str,
                  run_id: str, now: int) -> str:
    with transaction(con):
        con.execute(
            "INSERT INTO bundles (bundle_id, snapshot_id, run_id, out_dir,"
            " manifest_sha256, skills, dropped, total_bytes, blocked, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(bundle_id) DO UPDATE SET snapshot_id=excluded.snapshot_id,"
            " run_id=excluded.run_id, out_dir=excluded.out_dir,"
            " manifest_sha256=excluded.manifest_sha256, skills=excluded.skills,"
            " dropped=excluded.dropped, total_bytes=excluded.total_bytes,"
            " blocked=excluded.blocked",
            (result.bundle_id, snapshot_id, run_id, str(result.out_dir)[:1024],
             result.manifest_sha256, result.skills, result.dropped, result.total_bytes,
             1 if result.blocked else 0, int(now)))
        for entry in result.files:
            artifact_id = "art-" + text_mod.sha256_hex(
                f"{result.bundle_id}{entry.rel_path}")[:16]
            con.execute(
                "INSERT OR REPLACE INTO export_artifacts (artifact_id, export_id, bundle_id,"
                " rel_path, kind, sha256, bytes, line_count, created_at)"
                " VALUES (?,NULL,?,?,?,?,?,?,?)",
                (artifact_id, result.bundle_id, entry.rel_path[:1024], entry.kind,
                 entry.sha256, entry.bytes, entry.lines, int(now)))
    return result.bundle_id


def tracked_units(con: sqlite3.Connection, *, targets: Sequence[Target]) -> tuple[TrackedUnit, ...]:
    if not targets:
        return ()
    placeholders = ",".join("?" for _ in targets)
    sql = f"""
        SELECT eu.unit_kind, eu.unit_key, eu.target, eu.source_rel_path, eu.sources_hash,
               eu.export_sha256, ex.created_at, ex.export_id
        FROM export_units eu
        JOIN exports ex ON ex.export_id = eu.export_id
        JOIN (SELECT e2.unit_kind AS k, e2.unit_key AS u, e2.target AS t,
                     MAX(ex2.rowid) AS max_row
              FROM export_units e2 JOIN exports ex2 ON ex2.export_id = e2.export_id
              WHERE ex2.blocked = 0
              GROUP BY e2.unit_kind, e2.unit_key, e2.target) m
          ON m.k = eu.unit_kind AND m.u = eu.unit_key
         AND m.t = eu.target AND m.max_row = ex.rowid
        WHERE eu.target IN ({placeholders}) AND ex.blocked = 0
        ORDER BY eu.target, eu.unit_kind, eu.unit_key
    """
    rows = con.execute(sql, [str(t) for t in targets]).fetchall()
    best: dict[tuple[str, str, str], TrackedUnit] = {}
    for row in rows:
        key = (row["unit_kind"], row["unit_key"], row["target"])
        cand = TrackedUnit(unit_kind=UnitKind(row["unit_kind"]), unit_key=row["unit_key"],
                           target=Target(row["target"]),
                           source_rel_path=row["source_rel_path"],
                           sources_hash=row["sources_hash"],
                           export_sha256=row["export_sha256"],
                           last_export_at=int(row["created_at"]),
                           export_id=row["export_id"])
        prev = best.get(key)
        if prev is None or (cand.last_export_at, cand.export_id) > (prev.last_export_at,
                                                                   prev.export_id):
            best[key] = cand
    return tuple(best[k] for k in sorted(best))


def append_drift(con: sqlite3.Connection, entry: DriftEntry, *, now: int) -> int:
    with transaction(con):
        row = con.execute(
            "SELECT MAX(event_id) FROM drift_events WHERE unit_kind=? AND unit_key=?"
            " AND target=?", (str(entry.unit_kind), entry.unit_key, str(entry.target))
        ).fetchone()
        prev_id = row[0] if row and row[0] is not None else None
        cur = con.execute(
            "INSERT INTO drift_events (unit_kind, unit_key, target, state, source_rel_path,"
            " sources_hash, export_sha256, export_id, observed_at, detail_json, prev_event_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (str(entry.unit_kind), entry.unit_key, str(entry.target), str(entry.state),
             entry.source_rel_path, entry.current_sha256, entry.tracked_export_sha256,
             entry.export_id, int(now), canonical_json(dict(entry.detail)), prev_id))
        return int(cur.lastrowid or 0)


def current_drift(con: sqlite3.Connection, *, targets: Sequence[Target]) -> tuple[DriftEntry, ...]:
    if not targets:
        return ()
    placeholders = ",".join("?" for _ in targets)
    rows = con.execute(
        f"SELECT * FROM v_drift_current WHERE target IN ({placeholders})"
        " ORDER BY unit_kind, unit_key, target", [str(t) for t in targets]).fetchall()
    out = []
    for row in rows:
        detail = {}
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except ValueError:  # pragma: no cover
            detail = {}
        out.append(DriftEntry(
            unit_kind=UnitKind(row["unit_kind"]), unit_key=row["unit_key"],
            target=Target(row["target"]), state=DriftState(row["state"]),
            source_rel_path=row["source_rel_path"],
            tracked_sha256=row["sources_hash"], current_sha256=row["sources_hash"],
            tracked_export_sha256=row["export_sha256"], last_export_at=None,
            age_days=None, export_id=row["export_id"], detail=detail))
    return tuple(out)


def _f(value: str) -> str:
    return f"{len(value)}:{value}"


def audit_hash(*, run_id: str | None, event_type: str, subject_id: str, payload_json: str,
               created_at: int, prev_hash: str) -> str:
    preimage = "".join([
        _f(CHAIN_VERSION), _f(run_id or ""), _f(event_type), _f(subject_id),
        _f(payload_json), _f(str(int(created_at))), _f(prev_hash),
    ])
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def append_audit(con: sqlite3.Connection, *, run_id: str | None, event_type: str,
                 subject_id: str, payload: Mapping[str, Any], now: int) -> str:
    payload_json = canonical_json(dict(payload))
    with transaction(con):
        row = con.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = row[0] if row else GENESIS
        rows = int(con.execute("SELECT count(*) FROM audit_events").fetchone()[0])
        stored_count = read_meta(con, "chain_count")
        stored_head = read_meta(con, "chain_head")
        # D32: 로그를 비우거나 앞/뒤를 잘라낸 뒤 **다음 append가 meta를 0에서 다시 세면**
        # 그 순간부터 `verify_chain`이 정상으로 보인다(변조 증거 소실). 그래서 append도
        # meta와 실제 행을 대조하고, 어긋나면 fail-closed로 멈춘다.
        if stored_count is not None:
            try:
                claimed = int(stored_count)
            except ValueError:  # pragma: no cover
                raise LedgerError("DSS-D004", detail="chain_count is not an integer") from None
            if claimed != rows:
                raise LedgerError("DSS-D004",
                                  detail=f"rows {rows} != chain_count {claimed}")
            if rows == 0 and stored_head not in (None, "", GENESIS):
                raise LedgerError("DSS-D004", detail="empty log with non-genesis head")
            if row is not None and stored_head and stored_head != prev_hash:
                raise LedgerError("DSS-D004", detail="chain_head mismatch")
        digest = audit_hash(run_id=run_id, event_type=event_type, subject_id=subject_id,
                            payload_json=payload_json, created_at=int(now),
                            prev_hash=prev_hash)
        con.execute(
            "INSERT INTO audit_events (run_id, event_type, subject_id, payload_json,"
            " created_at, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
            (run_id, event_type, subject_id[:200], payload_json, int(now), prev_hash, digest))
        _write_meta(con, "chain_count", str(rows + 1), now=now)
        _write_meta(con, "chain_head", digest, now=now)
    return digest


def verify_chain(con: sqlite3.Connection, *, limit: int = 10000) -> ChainStatus:
    version = read_meta(con, "chain_version")
    if version != CHAIN_VERSION:
        raise LedgerError("DSS-D009", detail=str(version))
    expected_count = int(read_meta(con, "chain_count") or 0)
    expected_head = read_meta(con, "chain_head") or GENESIS
    total = con.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    rows = con.execute(
        "SELECT id, run_id, event_type, subject_id, payload_json, created_at, prev_hash, hash"
        " FROM audit_events ORDER BY id LIMIT ?", (int(limit),)).fetchall()
    prev = GENESIS
    checked = 0
    for row in rows:
        try:
            normalized = canonical_json(json.loads(row["payload_json"]))
        except ValueError:
            return ChainStatus("broken", checked, prev, broken_at=int(row["id"]),
                               detail="payload not canonical")
        if normalized != row["payload_json"]:
            return ChainStatus("broken", checked, prev, broken_at=int(row["id"]),
                               detail="payload not canonical")
        digest = audit_hash(run_id=row["run_id"], event_type=row["event_type"],
                            subject_id=row["subject_id"], payload_json=row["payload_json"],
                            created_at=int(row["created_at"]), prev_hash=prev)
        if digest != row["hash"] or row["prev_hash"] != prev:
            return ChainStatus("broken", checked, prev, broken_at=int(row["id"]),
                               detail="hash mismatch")
        prev = row["hash"]
        checked += 1
    if total != expected_count:
        return ChainStatus("broken", checked, prev, broken_at=None,
                           detail=f"rows {total} != chain_count {expected_count}")
    if total > checked:
        # limit 때문에 마지막 행을 못 봤다. 그 상태에서 head를 대조하면 **항상 불일치**가 되어
        # 긴 체인이 손상으로 보고된다(계약: `DSS-W012` partial).
        return ChainStatus("partial", checked, prev, broken_at=None,
                           detail=f"limit {limit}")
    if total and prev != expected_head:
        return ChainStatus("broken", checked, prev, broken_at=None,
                           detail="head mismatch")
    if total == 0 and expected_head != GENESIS:
        return ChainStatus("broken", 0, GENESIS, broken_at=None, detail="empty log")
    return ChainStatus("ok", checked, prev, broken_at=None)


def status_snapshot(con: sqlite3.Connection, *, targets: Sequence[Target]) -> Mapping[str, Any]:
    meta = {row["key"]: row["value"] for row in
            con.execute("SELECT key, value FROM schema_meta").fetchall()}
    snapshot = con.execute(
        "SELECT * FROM snapshots ORDER BY created_at DESC, snapshot_id DESC LIMIT 1").fetchone()
    lint_row = con.execute(
        "SELECT * FROM lint_runs ORDER BY started_at DESC, lint_run_id DESC LIMIT 1").fetchone()
    export_row = con.execute(
        "SELECT * FROM exports ORDER BY created_at DESC, export_id DESC LIMIT 1").fetchone()
    bundle_row = con.execute(
        "SELECT * FROM bundles ORDER BY created_at DESC, bundle_id DESC LIMIT 1").fetchone()
    drift_rows = con.execute("SELECT state, count(*) AS n FROM v_drift_current GROUP BY state"
                             ).fetchall()
    counts = {row["state"]: int(row["n"]) for row in drift_rows}
    chain = verify_chain(con)
    return {
        "root": meta.get("root", ""),
        "root_id": meta.get("root_id", ""),
        "db_path": meta.get("db_path", ""),
        "schema_version": int(meta.get("schema_version", 0)),
        "tool_version": meta.get("tool_version", ""),
        "rulepack_hash": meta.get("rulepack_hash", ""),
        "sources": {
            "files": int(snapshot["source_count"]) if snapshot else 0,
            "bytes": int(snapshot["bytes_total"]) if snapshot else 0,
            "skills": con.execute("SELECT count(*) FROM sources WHERE kind='skill'"
                                  " AND deleted_at IS NULL").fetchone()[0],
            "rules": con.execute("SELECT count(*) FROM sources WHERE kind='rule'"
                                 " AND deleted_at IS NULL").fetchone()[0],
            "channels": _channel_count(con),
        },
        "chain": {"state": chain.state, "checked": chain.checked, "head": chain.head,
                  "broken_at": chain.broken_at},
        "last_snapshot": {
            "snapshot_id": snapshot["snapshot_id"], "created_at": int(snapshot["created_at"]),
            "sources": int(snapshot["source_count"]), "bytes": int(snapshot["bytes_total"]),
            "partial": bool(snapshot["partial"]),
        } if snapshot else None,
        "last_lint": {
            "lint_run_id": lint_row["lint_run_id"], "errors": int(lint_row["errors"]),
            "warnings": int(lint_row["warnings"]), "infos": int(lint_row["infos"]),
            "waived": int(lint_row["waived"]), "exit_code": int(lint_row["exit_code"]),
        } if lint_row else None,
        "finding_delta": finding_delta(con),
        "last_export": {
            "export_id": export_row["export_id"], "target": export_row["target"],
            "chars": int(export_row["chars"]), "created_at": int(export_row["created_at"]),
            "blocked": bool(export_row["blocked"]),
        } if export_row else None,
        "last_bundle": {
            "bundle_id": bundle_row["bundle_id"], "out_dir": bundle_row["out_dir"],
            "skills": int(bundle_row["skills"]), "created_at": int(bundle_row["created_at"]),
            "blocked": bool(bundle_row["blocked"]),
        } if bundle_row else None,
        "drift": {state: counts.get(state, 0) for state in
                  ("tracked", "changed", "stale", "orphaned", "untracked")},
    }


def _channel_count(con: sqlite3.Connection) -> int:
    row = con.execute("SELECT value FROM schema_meta WHERE key='channel_count'").fetchone()
    return int(row[0]) if row else 0


def finding_delta(con: sqlite3.Connection) -> Mapping[str, int]:
    rows = con.execute(
        "SELECT lint_run_id FROM lint_runs ORDER BY started_at DESC, lint_run_id DESC LIMIT 2"
    ).fetchall()
    if len(rows) < 2:
        return {"new": 0, "resolved": 0, "persisting": 0}
    latest = {r[0] for r in con.execute(
        "SELECT finding_id FROM lint_findings WHERE lint_run_id=?", (rows[0][0],)).fetchall()}
    previous = {r[0] for r in con.execute(
        "SELECT finding_id FROM lint_findings WHERE lint_run_id=?", (rows[1][0],)).fetchall()}
    return {
        "new": len(latest - previous),
        "resolved": len(previous - latest),
        "persisting": len(latest & previous),
    }


def row_counts(con: sqlite3.Connection) -> Mapping[str, int]:
    out = {}
    for table in sorted(REQUIRED_TABLES):
        out[table] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return out


def read_meta(con: sqlite3.Connection, key: str) -> str | None:
    try:
        row = con.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return None if row is None else str(row[0])


def _write_meta(con: sqlite3.Connection, key: str, value: str, *, now: int) -> None:
    con.execute(
        "INSERT INTO schema_meta (key, value, updated_at) VALUES (?,?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key[:64], str(value), int(now)))


def write_meta(con: sqlite3.Connection, key: str, value: str, *, now: int) -> None:
    with transaction(con):
        _write_meta(con, key, value, now=now)
