"""doctor D01~D24 + --fix(§11.7). 신원 확인이 모든 진단·수정보다 앞선다(H-2/H-3)."""

from __future__ import annotations

import math
import os
import sqlite3

from . import chain as chainmod
from . import fts as ftsmod
from .constants import (APPLICATION_ID, FUTURE_TOLERANCE_MS, SCHEMA_VERSION, TS_MAX)
from .errors import StoreError
from .ids import is_ulid, ulid_ms
from .models import (DoctorCheck, DoctorReport, Warning)
from .store import (FTS_TRIGGERS, INDEX_NAMES, NOTES_COLUMNS, cleanup_readonly_artifacts,
                    index_names, identify, lock_artifacts, meta_int, open_db, read_meta,
                    schema_fingerprint, table_columns, transaction)
from .text import content_hash
from .timeutil import SystemClock
from .vector import norm as vector_norm, unpack_vector

_INDEX_DDL = {
    "uq_notes_prev": "CREATE UNIQUE INDEX IF NOT EXISTS uq_notes_prev "
                     "ON notes(prev_id) WHERE prev_id IS NOT NULL",
    "idx_notes_ts": "CREATE INDEX IF NOT EXISTS idx_notes_ts ON notes(ts, id)",
    "idx_notes_kind_ts": "CREATE INDEX IF NOT EXISTS idx_notes_kind_ts ON notes(kind, ts)",
    "idx_notes_session": "CREATE INDEX IF NOT EXISTS idx_notes_session "
                         "ON notes(session_id, ts) WHERE session_id IS NOT NULL",
    "idx_notes_hash": "CREATE INDEX IF NOT EXISTS idx_notes_hash ON notes(content_hash)",
}


def _missing_triggers(con: sqlite3.Connection) -> list[str]:
    names = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
    return [name for name in ("notes_ai", "notes_au", "notes_ad") if name not in names]


def _report(checks: list[DoctorCheck], warnings: list[Warning],
            fixed: int) -> DoctorReport:
    failed = sum(1 for check in checks if check.severity == "fail")
    warned = sum(1 for check in checks if check.severity == "warn")
    return DoctorReport(ok=failed == 0, failed=failed, warned=warned, fixed=fixed,
                        checks=tuple(checks), warnings=tuple(warnings))


def run_doctor(db_path: str, *, fix: bool = False, deep: bool = False) -> DoctorReport:
    path = os.path.abspath(os.path.expanduser(db_path))
    checks: list[DoctorCheck] = []
    warnings: list[Warning] = []
    fixed = 0
    ours = False
    deferred_wal = False

    # 1) 읽기 전용으로 먼저 연다 — 남의 파일이면 여기서 끝나고 아무것도 바뀌지 않는다(C-1).
    pre_wal, pre_shm = lock_artifacts(path)
    try:
        con = open_db(path, mode="ro")
    except StoreError as exc:
        cleanup_readonly_artifacts(path, pre_wal, pre_shm)
        checks.append(DoctorCheck("D01", "db opens read-only", "fail",
                                  f"{exc.code}: {exc.message}", False))
        return _report(checks, warnings, fixed)

    try:
        ident = identify(con)
        if ident.state in ("foreign", "empty"):
            checks.append(DoctorCheck(
                "D00", "database identity is bridge-mem", "fail",
                (f"BM-S404: not a bridge-mem database ({ident.detail}); "
                 "nothing was opened read-write, checked, or fixed"), False))
            if fix:
                checks.append(DoctorCheck("D25", "fixes applied", "info",
                                          "skipped: --fix runs only on a bridge-mem database",
                                          False))
            return _report(checks, warnings, fixed)

        meta = read_meta(con)
        # `ours`는 객체가 전부 있는 완전한 상태다. 객체 하나가 빠진 것(D07/D09가
        # 고치는 바로 그 상태)도 identify()에는 corrupt로 보이므로, "이 파일이
        # 우리 것인가"는 app_id + user_version + 지문으로 따로 판단한다(H-3).
        # 남의 DB(app_id != BMEM, 지문 없음)는 여전히 수정 대상에서 배제된다.
        ours = (ident.app_id == APPLICATION_ID
                and ident.user_version == SCHEMA_VERSION
                and meta.get("schema_fingerprint") == schema_fingerprint())
        fix_ok = bool(fix and ours)
        if not ours:
            code = "BM-S405" if ident.state == "future" else "BM-S406"
            checks.append(DoctorCheck(
                "D00", "database identity is bridge-mem", "warn",
                (f"{code}: {ident.detail}; read-only diagnosis only, --fix is disabled"),
                False))

        if ours:
            try:
                rw = open_db(path, mode="rw")
                rw.close()
                checks.append(DoctorCheck("D01", "db opens read-write", "pass", path, False))
            except StoreError as exc:
                checks.append(DoctorCheck("D01", "db opens read-write", "fail",
                                          f"{exc.code}: {exc.message}", False))
                return _report(checks, warnings, fixed)
        else:
            checks.append(DoctorCheck("D01", "db opens read-write", "info",
                                      "skipped: identity is not ours (read-only diagnosis)",
                                      False))

        try:
            fixed, deferred_wal = _diagnose(con, path, checks, warnings, ident=ident,
                                            meta=meta, ours=ours, fix=fix_ok,
                                            deep=deep)
        except sqlite3.Error as exc:
            checks.append(DoctorCheck("D02", "diagnosis finished", "fail",
                                      f"BM-S406: {exc}", False))
    finally:
        con.close()
        cleanup_readonly_artifacts(path, pre_wal, pre_shm)

    if deferred_wal and fix and ours:
        # WAL 전환은 이 프로세스의 ro 연결이 닫힌 뒤에만 가능하다.
        try:
            wcon = open_db(path, mode="rw")
            try:
                wcon.execute("PRAGMA journal_mode=WAL")
                mode = str(wcon.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            finally:
                wcon.close()
            if mode == "wal":
                for index, check in enumerate(checks):
                    if check.id == "D15":
                        checks[index] = DoctorCheck("D15", "journal_mode is wal", "fixed",
                                                    "wal", True)
                        break
                fixed += 1
        except StoreError:
            pass

    if fix and not ours:
        checks.append(DoctorCheck("D25", "fixes applied", "info",
                                  "skipped: --fix runs only on a bridge-mem database", False))
    return _report(checks, warnings, fixed)


def _diagnose(con: sqlite3.Connection, path: str, checks: list[DoctorCheck],
              warnings: list[Warning], *, ident, meta: dict[str, str], ours: bool,
              fix: bool, deep: bool) -> tuple[int, bool]:
    fixed = 0
    fts_enabled = (ident.fts_enabled if ident.fts_enabled is not None
                   else meta.get("fts_enabled") == "1")

    checks.append(DoctorCheck(
        "D02", "application_id is BMEM", "pass" if ident.app_id == APPLICATION_ID else "fail",
        f"0x{ident.app_id:08X}", False))
    checks.append(DoctorCheck(
        "D03", "user_version is current", "pass" if ident.user_version == SCHEMA_VERSION else "fail",
        f"{ident.user_version} (expected {SCHEMA_VERSION})", False))
    fp_ok = meta.get("schema_fingerprint") == schema_fingerprint()
    checks.append(DoctorCheck("D04", "schema fingerprint matches code",
                              "pass" if fp_ok else "fail",
                              meta.get("schema_fingerprint") or "missing", False))

    mem = sqlite3.connect(":memory:")
    try:
        probe = ftsmod.probe_fts5(mem)
    finally:
        mem.close()
    if fts_enabled:
        checks.append(DoctorCheck("D05", "FTS5 is available",
                                  "pass" if probe.available else "fail",
                                  probe.error or "fts5 ok", False))
    else:
        warnings.append(Warning(code="BM-W108",
                                message="FTS is disabled by design (--no-fts)"))
        checks.append(DoctorCheck("D05", "FTS5 is available", "warn",
                                  "fts disabled by design; LIKE channel only", False))

    if fts_enabled:
        try:
            fts_count, notes_count, mapping_missing = ftsmod.drift(con, deep=deep)
            d06_ok = fts_count == notes_count and mapping_missing == 0
            detail = f"{fts_count} vs {notes_count} notes, mapping_missing={mapping_missing}"
            was_fixed = False
            if fix and not d06_ok:
                wcon = open_db(path, mode="rw")
                try:
                    with transaction(wcon):
                        ftsmod.reindex(wcon)
                finally:
                    wcon.close()
                fts_count, notes_count, mapping_missing = ftsmod.drift(con, deep=deep)
                d06_ok = fts_count == notes_count and mapping_missing == 0
                if d06_ok:
                    fixed += 1
                    was_fixed = True
                    detail = f"reindexed: {fts_count} == {notes_count}"
            checks.append(DoctorCheck("D06", "fts row count matches notes",
                                      "fixed" if was_fixed else ("pass" if d06_ok else "fail"),
                                      detail, True))
        except sqlite3.Error as exc:
            checks.append(DoctorCheck("D06", "fts row count matches notes", "fail",
                                      f"BM-S406: {exc}", True))
    else:
        checks.append(DoctorCheck("D06", "fts row count matches notes", "info",
                                  "skipped: fts disabled", True))

    missing_trig = _missing_triggers(con)
    if fts_enabled:
        d07_ok = not missing_trig
        was_fixed = False
        if fix and not d07_ok:
            wcon = open_db(path, mode="rw")
            try:
                with transaction(wcon):
                    for stmt in FTS_TRIGGERS:
                        wcon.execute(stmt)
            finally:
                wcon.close()
            missing_trig = _missing_triggers(con)
            d07_ok = not missing_trig
            if d07_ok:
                fixed += 1
                was_fixed = True
        checks.append(DoctorCheck("D07", "fts triggers exist",
                                  "fixed" if was_fixed else ("pass" if d07_ok else "fail"),
                                  ", ".join(missing_trig) or "all 3 present", True))
    else:
        present = [n for n in ("notes_ai", "notes_au", "notes_ad") if n in
                   {row[0] for row in con.execute(
                       "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}]
        d07_ok = not present
        was_fixed = False
        if fix and present:
            wcon = open_db(path, mode="rw")
            try:
                with transaction(wcon):
                    for name in present:
                        wcon.execute(f"DROP TRIGGER IF EXISTS {name}")
            finally:
                wcon.close()
            remaining = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
            present = [n for n in ("notes_ai", "notes_au", "notes_ad") if n in remaining]
            d07_ok = not present
            if d07_ok:
                fixed += 1
                was_fixed = True
        checks.append(DoctorCheck("D07", "no fts triggers without fts",
                                  "fixed" if was_fixed else ("pass" if d07_ok else "fail"),
                                  ", ".join(present) or "none", True))

    columns = table_columns(con, "notes")
    d08_ok = columns == NOTES_COLUMNS
    checks.append(DoctorCheck("D08", "notes has 15 columns",
                              "pass" if d08_ok else "fail",
                              f"{len(columns)} columns", False))

    present_indexes = set(index_names(con))
    missing_indexes = [name for name in INDEX_NAMES if name not in present_indexes]
    d09_ok = not missing_indexes
    was_fixed = False
    if fix and not d09_ok:
        wcon = open_db(path, mode="rw")
        try:
            with transaction(wcon):
                for name in missing_indexes:
                    wcon.execute(_INDEX_DDL[name])
        finally:
            wcon.close()
        present_indexes = set(index_names(con))
        missing_indexes = [name for name in INDEX_NAMES if name not in present_indexes]
        d09_ok = not missing_indexes
        if d09_ok:
            fixed += 1
            was_fixed = True
    checks.append(DoctorCheck("D09", "required indexes exist",
                              "fixed" if was_fixed else ("pass" if d09_ok else "fail"),
                              ", ".join(missing_indexes) or "5 indexes", True))

    audit = chainmod.audit(con)
    n_notes = int(con.execute("SELECT COUNT(*) FROM notes").fetchone()[0])
    heads_ok = (audit.heads == 0) if n_notes == 0 else (audit.heads == 1)
    checks.append(DoctorCheck("D10", "chain has exactly one head",
                              "pass" if heads_ok else "warn",
                              f"heads={audit.heads} notes={n_notes}", False))
    if audit.heads > 1:
        warnings.append(Warning(code="BM-W105", message="chain has multiple heads"))
    d11_ok = (audit.forks == 0 and audit.breaks == 0 and audit.backwards == 0
              and audit.unreachable == 0
              and (n_notes == 0 or audit.max_depth < n_notes))
    checks.append(DoctorCheck("D11", "chain is intact",
                              "pass" if d11_ok else "fail",
                              ("ok" if d11_ok else
                               f"violations={','.join(audit.violations)} "
                               f"unreachable={audit.unreachable} max_depth={audit.max_depth}"),
                              False))

    triplet_bad = int(con.execute(
        "SELECT COUNT(*) FROM notes WHERE NOT ("
        "(vector_blob IS NULL AND vector_dim IS NULL AND vector_norm IS NULL) OR "
        "(vector_blob IS NOT NULL AND vector_dim IS NOT NULL AND vector_norm IS NOT NULL "
        "AND length(vector_blob) = 4 * vector_dim AND vector_dim BETWEEN 1 AND 8192 "
        "AND vector_norm > 0)) OR "
        "(vector_blob IS NULL AND (vector_dim IS NOT NULL OR vector_norm IS NOT NULL)) OR "
        "(vector_dim IS NULL AND (vector_blob IS NOT NULL OR vector_norm IS NOT NULL)) OR "
        "(vector_norm IS NULL AND (vector_blob IS NOT NULL OR vector_dim IS NOT NULL))"
    ).fetchone()[0])
    checks.append(DoctorCheck("D12", "vector columns are consistent",
                              "pass" if triplet_bad == 0 else "fail",
                              f"{triplet_bad} bad rows", False))

    meta_dim = meta_int(con, "embedding_dim")
    if meta_dim is not None:
        dim_bad = int(con.execute(
            "SELECT COUNT(*) FROM notes WHERE vector_dim IS NOT NULL AND vector_dim != ?",
            (int(meta_dim),)).fetchone()[0])
        checks.append(DoctorCheck("D13", "vector dimension matches meta",
                                  "pass" if dim_bad == 0 else "fail",
                                  f"{dim_bad} mismatched rows (meta={meta_dim})", False))
    else:
        any_vec = int(con.execute(
            "SELECT COUNT(*) FROM notes WHERE vector_dim IS NOT NULL").fetchone()[0])
        checks.append(DoctorCheck("D13", "vector dimension matches meta",
                                  "pass" if any_vec == 0 else "fail",
                                  "meta.embedding_dim missing", False))

    sample_limit = "" if deep else " LIMIT 200"
    norm_bad = 0
    for row in con.execute(
            "SELECT vector_blob, vector_dim, vector_norm FROM notes "
            "WHERE vector_blob IS NOT NULL" + sample_limit).fetchall():
        if row[1] is None or row[2] is None:
            norm_bad += 1
            continue
        try:
            values = unpack_vector(bytes(row[0]), int(row[1]))
            recomputed = vector_norm(values)
        except Exception:  # 손상 blob/nan은 여기서 걸러 낸다(L-6)
            norm_bad += 1
            continue
        stored = float(row[2])
        if (not math.isfinite(recomputed) or not math.isfinite(stored)
                or recomputed <= 0
                or abs(recomputed - stored) / recomputed > 1e-6):
            norm_bad += 1
    checks.append(DoctorCheck("D14", "stored vector norms are correct",
                              "pass" if norm_bad == 0 else "fail",
                              f"{norm_bad} bad norms", False))

    journal = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    d15_ok = journal == "wal"
    checks.append(DoctorCheck("D15", "journal_mode is wal",
                              "pass" if d15_ok else "warn", journal, True))
    checks.append(DoctorCheck("D16", "busy_timeout is applied", "info",
                              str(con.execute("PRAGMA busy_timeout").fetchone()[0]), False))

    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    checks.append(DoctorCheck("D17", "integrity_check", "pass" if integrity == "ok" else "fail",
                              str(integrity), False))
    fk_rows = int(con.execute("SELECT COUNT(*) FROM pragma_foreign_key_check").fetchone()[0])
    checks.append(DoctorCheck("D18", "foreign_key_check", "pass" if fk_rows == 0 else "fail",
                              f"{fk_rows} violations", False))

    if ours:
        try:
            wcon = open_db(path, mode="rw")
            try:
                with transaction(wcon):
                    pass
                d19_ok, d19_detail = True, "BEGIN IMMEDIATE + COMMIT ok"
            except Exception as exc:  # 진단은 예외를 삼킨다
                d19_ok, d19_detail = False, str(exc)
            finally:
                wcon.close()
        except StoreError as exc:
            d19_ok, d19_detail = False, exc.message
    else:
        d19_ok, d19_detail = True, "skipped: identity is not ours (read-only diagnosis)"
    checks.append(DoctorCheck("D19", "database is writable",
                              "pass" if d19_ok else "fail", d19_detail, False))

    if fts_enabled:
        actual = ftsmod.actual_tokenizer(con)
        expected = meta.get("fts_tokenizer") or ""
        d20_ok = actual == expected
        checks.append(DoctorCheck("D20", "fts tokenizer matches meta",
                                  "pass" if d20_ok else "fail",
                                  f"{actual!r} vs {expected!r}", False))
    else:
        checks.append(DoctorCheck("D20", "fts tokenizer matches meta", "info",
                                  "skipped: fts disabled", False))

    hash_bad = 0
    for row in con.execute(
            "SELECT kind, ts, session_id, summary, detail, source_ref, rule_source, "
            "rule_topic, content_hash FROM notes" + sample_limit).fetchall():
        digest = content_hash(kind=str(row[0]), ts=int(row[1]),
                              session_id=None if row[2] is None else str(row[2]),
                              summary=str(row[3]),
                              detail=None if row[4] is None else str(row[4]),
                              source_ref=None if row[5] is None else str(row[5]),
                              rule_source=str(row[6]),
                              rule_topic=None if row[7] is None else str(row[7]))
        if digest != str(row[8]):
            hash_bad += 1
    checks.append(DoctorCheck("D21", "content hashes match text",
                              "pass" if hash_bad == 0 else "fail",
                              f"{hash_bad} mismatched hashes", False))

    now = SystemClock().now_ms()
    future = int(con.execute("SELECT COUNT(*) FROM notes WHERE ts > ?",
                             (now + FUTURE_TOLERANCE_MS,)).fetchone()[0])
    if future:
        warnings.append(Warning(code="BM-W109",
                                message=f"{future} notes have a future timestamp"))
    checks.append(DoctorCheck("D22", "no future timestamps", "warn" if future else "pass",
                              f"{future} future notes", False))

    size = os.path.getsize(path) if os.path.exists(path) else 0
    checks.append(DoctorCheck("D23", "size and composition", "info",
                              f"notes={n_notes}, {size} bytes", False))

    # D24: 꼬리 ULID 시각이 2100 상한을 넘으면 이후 기본 add의 시각 계산이 무너진다(C-2).
    tail_row = con.execute("SELECT id FROM v_tail").fetchone()
    if tail_row is None:
        checks.append(DoctorCheck("D24", "tail id timestamp is in range", "info",
                                  "empty chain", False))
    else:
        tail_id = str(tail_row[0])
        if not is_ulid(tail_id):
            checks.append(DoctorCheck("D24", "tail id timestamp is in range", "fail",
                                      f"tail id is not a ULID: {tail_id!r}", False))
        else:
            ms = ulid_ms(tail_id)
            if ms >= TS_MAX:
                checks.append(DoctorCheck("D24", "tail id timestamp is in range", "fail",
                                          f"tail ULID encodes {ms} ms (>= 2100 limit)", False))
            elif ms > now + FUTURE_TOLERANCE_MS:
                checks.append(DoctorCheck("D24", "tail id timestamp is in range", "warn",
                                          f"tail ULID is far in the future ({ms} ms)", False))
            else:
                checks.append(DoctorCheck("D24", "tail id timestamp is in range", "pass",
                                          "ok", False))

    if fix and not d15_ok:
        deferred_wal = True
    else:
        deferred_wal = False

    return fixed, deferred_wal
