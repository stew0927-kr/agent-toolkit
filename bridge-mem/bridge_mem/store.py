"""연결(ro/rw)·신원 5단계·DDL·트랜잭션(§3.3~3.5, §4.8)."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat as statmod
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator, Literal, Sequence
from urllib.parse import quote

from .constants import (APPLICATION_ID, BUSY_BACKOFF_MS, BUSY_RETRIES,
                        BUSY_TIMEOUT_MS, ENGINE, SCHEMA_VERSION)
from .errors import IntegrityFailure, InternalError, StoreError
from .models import DbIdentity, InitResult
from .timeutil import Clock, SystemClock

CORE_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS meta (
      key        TEXT PRIMARY KEY,
      value      TEXT NOT NULL,
      updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notes (
      id           TEXT PRIMARY KEY,
      prev_id      TEXT REFERENCES notes(id) ON DELETE RESTRICT,
      session_id   TEXT,
      ts           INTEGER NOT NULL,
      kind         TEXT NOT NULL CHECK (kind IN ('observation','rule','decision')),
      summary      TEXT NOT NULL,
      detail       TEXT,
      source_ref   TEXT,
      rule_source  TEXT NOT NULL DEFAULT 'user'
                   CHECK (rule_source IN ('user','imported')),
      rule_topic   TEXT,
      vector_blob  BLOB,
      vector_dim   INTEGER,
      vector_norm  REAL,
      content_hash TEXT NOT NULL,
      created_at   INTEGER NOT NULL,
      CHECK (length(id) = 26 AND id NOT GLOB '*[^0-9A-HJKMNP-TV-Z]*'),
      CHECK (prev_id IS NULL OR (
               length(prev_id) = 26
               AND prev_id NOT GLOB '*[^0-9A-HJKMNP-TV-Z]*'
               AND prev_id < id)),
      CHECK (length(summary) BETWEEN 1 AND 2000),
      CHECK (detail IS NULL OR length(detail) <= 100000),
      CHECK (source_ref IS NULL OR length(source_ref) <= 1024),
      CHECK (session_id IS NULL OR length(session_id) BETWEEN 1 AND 128),
      CHECK (rule_topic IS NULL OR length(rule_topic) BETWEEN 1 AND 64),
      CHECK (kind = 'rule' OR (rule_source = 'user' AND rule_topic IS NULL)),
      CHECK (ts >= 0 AND ts < 4102444800000),
      CHECK (created_at >= 0),
      CHECK (content_hash LIKE 'sha256:%' AND length(content_hash) = 71),
      CHECK (
        (vector_blob IS NULL AND vector_dim IS NULL AND vector_norm IS NULL)
        OR (vector_blob IS NOT NULL
            AND vector_dim IS NOT NULL
            AND vector_norm IS NOT NULL
            AND vector_dim BETWEEN 1 AND 8192
            AND length(vector_blob) = 4 * vector_dim
            AND vector_norm > 0)
      )
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_notes_prev ON notes(prev_id) WHERE prev_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_notes_ts ON notes(ts, id)",
    "CREATE INDEX IF NOT EXISTS idx_notes_kind_ts ON notes(kind, ts)",
    "CREATE INDEX IF NOT EXISTS idx_notes_session ON notes(session_id, ts) WHERE session_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_notes_hash ON notes(content_hash)",
    """
    CREATE VIEW IF NOT EXISTS v_tail AS
    SELECT n.id, n.ts
    FROM notes n
    WHERE NOT EXISTS (SELECT 1 FROM notes c WHERE c.prev_id = n.id)
    ORDER BY n.id DESC
    LIMIT 1
    """,
)

FTS_TABLE: tuple[str, ...] = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
      note_id UNINDEXED,
      summary,
      detail,
      source_ref,
      tokenize = '{tokenizer}'
    )
    """,
)

FTS_TRIGGERS: tuple[str, ...] = (
    """
    CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
      INSERT INTO notes_fts(rowid, note_id, summary, detail, source_ref)
      VALUES (new.rowid, new.id, new.summary, COALESCE(new.detail, ''), COALESCE(new.source_ref, ''));
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
      DELETE FROM notes_fts WHERE rowid = old.rowid;
      INSERT INTO notes_fts(rowid, note_id, summary, detail, source_ref)
      VALUES (new.rowid, new.id, new.summary, COALESCE(new.detail, ''), COALESCE(new.source_ref, ''));
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
      DELETE FROM notes_fts WHERE rowid = old.rowid;
    END
    """,
)

CORE_OBJECTS = ("meta", "notes", "v_tail", "uq_notes_prev", "idx_notes_ts",
                "idx_notes_kind_ts", "idx_notes_session", "idx_notes_hash")
FTS_OBJECTS = ("notes_fts", "notes_fts_data", "notes_fts_idx", "notes_fts_content",
               "notes_fts_docsize", "notes_fts_config",
               "notes_ai", "notes_au", "notes_ad")
INDEX_NAMES = ("uq_notes_prev", "idx_notes_ts", "idx_notes_kind_ts",
               "idx_notes_session", "idx_notes_hash")

NOTES_COLUMNS = ("id", "prev_id", "session_id", "ts", "kind", "summary", "detail",
                 "source_ref", "rule_source", "rule_topic", "vector_blob",
                 "vector_dim", "vector_norm", "content_hash", "created_at")


def schema_statements(tokenizer: str, *, with_fts: bool) -> tuple[str, ...]:
    """init이 실행할 정확한 문장 순서. CORE는 항상, FTS는 with_fts일 때만(C3)."""
    stmts = list(CORE_STATEMENTS)
    if with_fts:
        stmts += [s.replace("{tokenizer}", tokenizer) for s in FTS_TABLE]
        stmts += list(FTS_TRIGGERS)
    return tuple(stmts)


def normalize_ddl(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        line = raw.split("--", 1)[0]
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _fingerprint_text() -> str:
    return normalize_ddl("\n".join(CORE_STATEMENTS + FTS_TABLE + FTS_TRIGGERS))


def schema_fingerprint() -> str:
    return hashlib.sha256(_fingerprint_text().encode("utf-8")).hexdigest()


def _mdir(path: str) -> bool:
    """부모 디렉터리를 만든다. **새로 만든 경우에만** True를 돌려준다(L-3)."""
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, mode=0o700, exist_ok=True)
        return True
    return False


def _is_regular_file(path: str) -> bool:
    try:
        return statmod.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def _classify_open_error(path: str, exc: sqlite3.Error, *, mode: str) -> StoreError:
    message = str(exc)
    lowered = message.lower()
    if os.path.isdir(path):
        return StoreError(message="path is a directory", code="BM-S410",
                          detail={"path": path})
    if not os.path.exists(path):
        return StoreError(message="database not found", code="BM-S403",
                          hint="run `bridge-mem init` first", detail={"path": path})
    if "unable to open database file" in lowered:
        return StoreError(message="cannot open database (permissions or read-only directory)",
                          code="BM-S407",
                          hint="check write permission on the database directory",
                          detail={"path": path, "error": message})
    if "readonly" in lowered or "read-only" in lowered or "attempt to write" in lowered:
        return StoreError(
            message="database is on read-only media or in a read-only directory",
            code="BM-S407",
            hint=("use `--immutable` for read-only media, or grant write permission "
                  "to the database directory (the -shm file must be creatable for WAL)"),
            detail={"path": path, "error": message})
    if "not a database" in lowered:
        return StoreError(message="file is not a database", code="BM-S406",
                          detail={"path": path})
    return StoreError(message=f"cannot open database: {message}", code="BM-S406",
                      detail={"path": path})


def open_db(path: str, *, mode: Literal["ro", "rw"], create: bool = False,
            immutable: bool = False,
            timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """연결을 연다. 읽기 전용 세션은 `readonly_session()`을 써야 `-wal`/`-shm`
    잔여물이 남지 않는다(ro 연결은 종료 시 그 파일을 지우지 못한다).
    """
    target = os.path.abspath(os.path.expanduser(path))
    if os.path.isdir(target):
        raise StoreError(message="path is a directory", code="BM-S410",
                         detail={"path": target})
    if os.path.exists(target) and not _is_regular_file(target):
        raise StoreError(message="path is not a regular file (device, FIFO or socket)",
                         code="BM-U007",
                         hint="point --db at a normal SQLite file",
                         detail={"path": target})
    try:
        if mode == "rw":
            if immutable:
                raise StoreError(message="--immutable opens a read-only snapshot",
                                 code="BM-S407",
                                 hint="immutable mode cannot write; drop --immutable")
            if not create and not os.path.exists(target):
                raise StoreError(message="database not found", code="BM-S403",
                                 hint="run `bridge-mem init` first",
                                 detail={"path": target})
            con = sqlite3.connect(target, timeout=timeout_ms / 1000.0,
                                  isolation_level=None)
        else:
            if not os.path.exists(target):
                raise StoreError(message="database not found", code="BM-S403",
                                 hint="run `bridge-mem init` first",
                                 detail={"path": target})
            uri = ("file:" + quote(target.replace(os.sep, "/"), safe="/:")
                   + "?mode=ro" + ("&immutable=1" if immutable else ""))
            try:
                con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                                      isolation_level=None)
            except sqlite3.Error as exc:
                raise _classify_open_error(target, exc, mode=mode) from exc
    except sqlite3.Error as exc:
        raise _classify_open_error(target, exc, mode=mode) from exc
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
        if mode == "ro":
            con.execute("PRAGMA query_only=ON")
        con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as exc:
        con.close()
        raise _classify_open_error(target, exc, mode=mode) from exc
    return con


def _objects(con: sqlite3.Connection) -> dict[str, str]:
    rows = con.execute("SELECT type, name FROM sqlite_master").fetchall()
    return {name: kind for kind, name in rows}


def _meta_value(con: sqlite3.Connection, key: str) -> str | None:
    try:
        row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return None if row is None else str(row[0])


def read_meta(con: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = con.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error:
        return {}
    return {str(k): str(v) for k, v in rows}


def _invalid_meta(con: sqlite3.Connection, keys: Sequence[str]) -> str | None:
    """meta 값의 형식을 검사한다(L-1). 정수가 아니면 손상으로 본다."""
    for key in keys:
        raw = _meta_value(con, key)
        if raw is None or raw == "":
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return f"meta.{key}={raw!r}"
        if key == "embedding_dim" and not 1 <= value <= 8192:
            return f"meta.{key}={raw!r}"
        if key == "schema_version" and value != SCHEMA_VERSION:
            return f"meta.{key}={raw!r}"
    return None


def meta_int(con: sqlite3.Connection, key: str, default: int | None = None) -> int | None:
    """meta 정수를 안전하게 읽는다. 형식이 깨졌으면 StoreError(BM-S406)."""
    raw = _meta_value(con, key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise StoreError(message=f"meta.{key} is not an integer ({raw!r})",
                         code="BM-S406",
                         hint="run `bridge-mem doctor`") from exc


def write_meta(con: sqlite3.Connection, key: str, value: str, *, now_ms: int) -> None:
    con.execute(
        "INSERT INTO meta(key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, now_ms),
    )


def identify(con: sqlite3.Connection) -> DbIdentity:
    """항상 읽기 전용 연결에서만 부른다(C5). 쓰기 PRAGMA를 실행하지 않는다."""
    try:
        app_id = int(con.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(con.execute("PRAGMA user_version").fetchone()[0])
        objects = _objects(con)
    except sqlite3.DatabaseError as exc:
        return DbIdentity(state="corrupt", app_id=0, user_version=0, tables=0,
                          fingerprint=None, fts_enabled=None,
                          detail=f"cannot read database: {exc}")
    tables = sum(1 for kind in objects.values() if kind == "table")
    if app_id == 0 and tables == 0 and user_version == 0:
        return DbIdentity(state="empty", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=None, fts_enabled=None,
                          detail="empty database")
    if app_id != APPLICATION_ID:
        if tables > 0 or user_version != 0:
            return DbIdentity(state="foreign", app_id=app_id,
                              user_version=user_version, tables=tables,
                              fingerprint=None, fts_enabled=None,
                              detail=(f"application_id=0x{app_id:08X}, "
                                      f"user_version={user_version}, tables={tables}"))
        return DbIdentity(state="empty", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=None, fts_enabled=None,
                          detail="empty database")
    if user_version > SCHEMA_VERSION:
        return DbIdentity(state="future", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=None, fts_enabled=None,
                          detail=f"user_version={user_version} is newer than {SCHEMA_VERSION}")
    if user_version != SCHEMA_VERSION:
        return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=None, fts_enabled=None,
                          detail=f"user_version={user_version} != {SCHEMA_VERSION}")
    fingerprint = _meta_value(con, "schema_fingerprint")
    if fingerprint != schema_fingerprint():
        return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=fingerprint, fts_enabled=None,
                          detail="schema fingerprint mismatch or missing meta")
    fts_raw = _meta_value(con, "fts_enabled")
    if fts_raw not in ("0", "1"):
        return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=fingerprint, fts_enabled=None,
                          detail="meta.fts_enabled missing or invalid")
    bad_meta = _invalid_meta(con, ("schema_version", "embedding_dim"))
    if bad_meta:
        return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=fingerprint, fts_enabled=None,
                          detail=f"meta value is invalid: {bad_meta}")
    fts_enabled = fts_raw == "1"
    expected = list(CORE_OBJECTS)
    if fts_enabled:
        expected += list(FTS_OBJECTS)
    missing = tuple(name for name in expected if name not in objects)
    if missing:
        return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                          tables=tables, fingerprint=fingerprint,
                          fts_enabled=fts_enabled, missing=missing,
                          detail="missing objects: " + ", ".join(missing))
    if not fts_enabled:
        leftovers = tuple(name for name in FTS_OBJECTS if name in objects)
        if leftovers:
            return DbIdentity(state="corrupt", app_id=app_id, user_version=user_version,
                              tables=tables, fingerprint=fingerprint,
                              fts_enabled=False, missing=leftovers,
                              detail="FTS objects exist in a --no-fts database: "
                                     + ", ".join(leftovers))
    return DbIdentity(state="ours", app_id=app_id, user_version=user_version,
                      tables=tables, fingerprint=fingerprint, fts_enabled=fts_enabled,
                      detail="ok")


def require_ours(con: sqlite3.Connection) -> DbIdentity:
    ident = identify(con)
    if ident.state == "ours":
        return ident
    if ident.state == "missing":
        raise StoreError(message="database not found", code="BM-S403",
                         hint="run `bridge-mem init` first")
    if ident.state == "empty":
        raise StoreError(message="database is not initialized", code="BM-S404",
                         hint="run `bridge-mem init`")
    if ident.state == "foreign":
        raise StoreError(
            message=f"not a bridge-mem database ({ident.detail})", code="BM-S404",
            hint="point --db at your own memory.db; this file is left untouched")
    if ident.state == "future":
        raise StoreError(message=f"database schema is newer ({ident.detail})",
                         code="BM-S405",
                         hint="upgrade bridge-mem or use another --db")
    raise StoreError(message=f"database is corrupt ({ident.detail})", code="BM-S406",
                     hint="see docs/RUNBOOK.md; `init --reset --yes` starts over")


def backup_to(con: sqlite3.Connection, target_path: str) -> None:
    target = os.path.abspath(os.path.expanduser(target_path))
    _mdir(target)
    try:
        dst = sqlite3.connect(target, isolation_level=None)
    except sqlite3.Error as exc:
        raise StoreError(message=f"cannot create backup: {exc}", code="BM-S407",
                         hint="check write permission on the backup directory",
                         detail={"path": target}) from exc
    try:
        con.backup(dst)
    except sqlite3.Error as exc:
        raise StoreError(message=f"backup failed: {exc}", code="BM-S502",
                         detail={"path": target}) from exc
    finally:
        dst.close()


def _unique_backup_path(path: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    candidate = f"{path}.bak-{stamp}"
    counter = 1
    while os.path.exists(candidate):
        candidate = f"{path}.bak-{stamp}-{counter}"
        counter += 1
    return candidate


def _remove_if_exists(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise StoreError(message=f"cannot remove {path}: {exc}", code="BM-S502",
                         detail={"path": path}) from exc


def lock_artifacts(path: str) -> tuple[bool, bool]:
    """(지금 -wal이 있는가, -shm이 있는가) — 읽기 전 세션 기록용."""
    return os.path.exists(path + "-wal"), os.path.exists(path + "-shm")


def cleanup_readonly_artifacts(path: str, pre_wal: bool, pre_shm: bool) -> None:
    """읽기 전용 연결이 남긴 빈 `-wal`/`-shm`을 정리한다.

    `mode=ro` 연결은 종료 시 WAL 파일을 지우지 못한다(SQLite 계약). 그래서
    읽기만 한 프로세스도 `-shm`을 남겨, "다른 프로세스가 열어 둔 DB"처럼 보이게
    된다. 우리가 열기 전에 없던 파일이고 `-wal`이 비어 있으면(아무도 쓰지 않았다)
    지운다. 데이터가 있는 `-wal`은 절대 건드리지 않는다.
    """
    wal, shm = path + "-wal", path + "-shm"
    if not pre_wal and os.path.exists(wal):
        try:
            if os.path.getsize(wal) == 0:
                os.remove(wal)
        except OSError:
            pass
    if not pre_shm and os.path.exists(shm) and not os.path.exists(wal):
        try:
            os.remove(shm)
        except OSError:
            pass


@contextmanager
def readonly_session(path: str, *, immutable: bool = False) -> Iterator[sqlite3.Connection]:
    """읽기 전용 세션 — 끝나면 우리가 만든 빈 `-wal`/`-shm`을 정리한다."""
    target = os.path.abspath(os.path.expanduser(path))
    pre_wal, pre_shm = lock_artifacts(target)
    try:
        con = open_db(target, mode="ro", immutable=immutable)
    except BaseException:
        cleanup_readonly_artifacts(target, pre_wal, pre_shm)
        raise
    try:
        yield con
    finally:
        con.close()
        cleanup_readonly_artifacts(target, pre_wal, pre_shm)


def _probe_in_use(path: str) -> None:
    """reset 전에 다른 프로세스가 이 DB를 쓰고 있는지 확인한다(C-1).

    - WAL의 `-shm` 파일은 살아 있는 연결이 하나라도 있으면 존재한다. 이 파일이
      남아 있으면 다른 프로세스가 열어 둔 것으로 보고 중단한다.
    - 그 다음 `BEGIN IMMEDIATE`를 `busy_timeout=0`으로 시도해, 쓰기 락을
      실제로 잡을 수 있는지 확인한다(활성 writer가 있으면 여기서 실패).
    두 검사를 통과해도 "잠금 없이 열기만 한 다른 연결"까지는 알 수 없다는
    한계가 있다(README/RUNBOOK에 명시). 그 경우를 줄이려고 reset은 호출자가
    넘긴 close_hooks로 자기 연결을 먼저 닫은 뒤에만 이 함수를 부른다.
    """
    for suffix in ("-shm", "-wal"):
        if os.path.exists(path + suffix):
            raise StoreError(
                message="database appears to be open in another process",
                code="BM-S501",
                hint=("close every other bridge-mem process and retry; if you are certain "
                      "nothing is running, remove the -wal and -shm files first"),
                detail={"path": path, "file": path + suffix})
    con = open_db(path, mode="rw", timeout_ms=0)
    try:
        try:
            con.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise StoreError(message="database is locked by another process",
                             code="BM-S501",
                             hint="retry after the other writer finishes",
                             detail={"path": path, "error": str(exc)}) from exc
        con.execute("ROLLBACK")
    finally:
        con.close()


def init_db(path: str, *, tokenizer: str | None = None,
            allow_no_fts: bool = False, embedding_dim: int | None = None,
            testing_clock: bool = False, reset: bool = False,
            clock: Clock | None = None,
            close_hooks: Sequence[Callable[[], None]] = ()) -> InitResult:
    from .fts import probe_fts5
    from .fts import TOKENIZERS

    tokenizer = tokenizer or TOKENIZERS[0]
    if tokenizer not in TOKENIZERS:
        raise StoreError(message=f"unknown fts tokenizer: {tokenizer}", code="BM-U003")
    clock = clock or SystemClock()
    now = clock.now_ms()
    target = os.path.abspath(os.path.expanduser(path))
    if os.path.isdir(target):
        raise StoreError(message="path is a directory", code="BM-S410",
                         detail={"path": target})
    if os.path.exists(target) and not _is_regular_file(target):
        raise StoreError(message="path is not a regular file (device, FIFO or socket)",
                         code="BM-U007", detail={"path": target})
    if embedding_dim is not None and not (1 <= embedding_dim <= 8192):
        raise StoreError(message="embedding_dim must be 1..8192", code="BM-U003")

    backup_path: str | None = None
    existed = os.path.exists(target)

    if existed:
        # 신원 확인은 **항상 읽기 전용으로 먼저** 한다(C4/C5). 여기서 바이트를
        # 건드리지 않으므로 남의 DB라도 삭제·체크포인트가 일어나지 않는다.
        pre_wal, pre_shm = lock_artifacts(target)
        with readonly_session(target) as con_ro:
            ident = identify(con_ro)
            meta = read_meta(con_ro) if ident.state == "ours" else {}
        del pre_wal, pre_shm  # readonly_session이 자기 흔적을 정리했다

        if reset:
            # 남의 DB는 절대 지우지 않는다(H-1). 우리 것으로 확인된 경우
            # (app_id가 BMEM)에만 reset을 허용한다 — corrupt/future는 복구 목적.
            # 빈 파일(state=empty)은 잃을 것이 없으므로 허용한다.
            if ident.app_id != APPLICATION_ID and ident.state != "empty":
                raise StoreError(
                    message=(f"refusing to reset a file that is not a bridge-mem database "
                             f"({ident.detail})"),
                    code="BM-S404",
                    hint="point --db at your own memory.db; nothing was changed")
            for hook in close_hooks:
                hook()
            _probe_in_use(target)
            con_src = open_db(target, mode="rw")
            backup_path = _unique_backup_path(target)
            try:
                backup_to(con_src, backup_path)
            finally:
                con_src.close()
            _remove_if_exists(target + "-wal")
            _remove_if_exists(target + "-shm")
            _remove_if_exists(target)
            existed = False
        elif ident.state == "ours":
            changed = []
            if tokenizer != (meta.get("fts_tokenizer") or tokenizer) and meta.get("fts_tokenizer"):
                changed.append(f"fts_tokenizer={meta.get('fts_tokenizer')!r}")
            existing_dim = meta.get("embedding_dim") or ""
            if embedding_dim is not None and existing_dim != str(embedding_dim):
                changed.append(f"embedding_dim={existing_dim or 'empty'}")
            if changed:
                raise StoreError(
                    message=("database is already initialized with different settings: "
                             + ", ".join(changed)),
                    code="BM-U003",
                    hint="settings are fixed at init; use `init --reset --yes` to start over")
            return InitResult(path=target, created=False, reason="already initialized",
                              schema_version=SCHEMA_VERSION,
                              fingerprint=schema_fingerprint(),
                              fts_enabled=meta.get("fts_enabled", "1") == "1",
                              tokenizer=meta.get("fts_tokenizer"))
        elif ident.state in ("foreign", "future", "corrupt"):
            con_check = open_db(target, mode="ro")
            try:
                require_ours(con_check)
            finally:
                con_check.close()
            raise StoreError(message="unexpected identity state", code="BM-S406")

    created_parent = _mdir(target)
    con = open_db(target, mode="rw", create=True)
    try:
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error as exc:
            raise StoreError(message=f"cannot enable WAL: {exc}", code="BM-S411",
                             detail={"path": target}) from exc
        con.execute("PRAGMA synchronous=NORMAL")
        probe = probe_fts5(con)
        if not probe.available and not allow_no_fts:
            raise StoreError(message="FTS5 is unavailable in this SQLite build",
                             code="BM-S408", detail={"error": probe.error},
                             hint="reinstall Python with FTS5, or init --no-fts")
        with_fts = probe.available and not allow_no_fts
        try:
            con.execute("BEGIN IMMEDIATE")
            for stmt in schema_statements(tokenizer, with_fts=with_fts):
                con.execute(stmt)
            write_meta(con, "engine", ENGINE, now_ms=now)
            write_meta(con, "schema_version", str(SCHEMA_VERSION), now_ms=now)
            write_meta(con, "schema_fingerprint", schema_fingerprint(), now_ms=now)
            write_meta(con, "fts_tokenizer", tokenizer if with_fts else "", now_ms=now)
            write_meta(con, "fts_enabled", "1" if with_fts else "0", now_ms=now)
            write_meta(con, "embedding_dim", "" if embedding_dim is None else str(embedding_dim),
                       now_ms=now)
            write_meta(con, "created_at", str(now), now_ms=now)
            from . import __version__
            write_meta(con, "created_by", __version__, now_ms=now)
            if testing_clock:
                write_meta(con, "testing_clock", "manual", now_ms=now)
            con.execute(f"PRAGMA application_id={APPLICATION_ID}")
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            if with_fts:
                fts_count = con.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0]
                notes_count = con.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
                if fts_count != notes_count:
                    raise IntegrityFailure(message="fts row count mismatch after init",
                                           code="BM-I602")
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        con.close()

    if os.name == "posix":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        if created_parent:
            try:
                os.chmod(os.path.dirname(target), 0o700)
            except OSError:
                pass

    return InitResult(path=target, created=True,
                      reason="reset" if reset else "created",
                      schema_version=SCHEMA_VERSION,
                      fingerprint=schema_fingerprint(),
                      fts_enabled=with_fts,
                      tokenizer=tokenizer if with_fts else None,
                      backup_path=backup_path)


@contextmanager
def transaction(con: sqlite3.Connection, *, immediate: bool = True) -> Iterator[None]:
    if con.in_transaction:
        raise InternalError(message="nested transaction", code="BM-X001")
    begin = "BEGIN IMMEDIATE" if immediate else "BEGIN"
    attempt = 0
    while True:
        try:
            con.execute(begin)
            break
        except sqlite3.OperationalError as exc:
            message = str(exc)
            if "locked" in message and attempt < BUSY_RETRIES:
                time.sleep(BUSY_BACKOFF_MS[min(attempt, len(BUSY_BACKOFF_MS) - 1)] / 1000.0)
                attempt += 1
                continue
            if "locked" in message or "busy" in message:
                raise StoreError(message="database is busy", code="BM-S501",
                                 hint="retry shortly") from exc
            if "disk" in message or "full" in message:
                raise StoreError(message=f"i/o error: {message}", code="BM-S502") from exc
            raise
    try:
        yield
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    try:
        con.execute("COMMIT")
    except sqlite3.OperationalError as exc:
        message = str(exc)
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        if "locked" in message or "busy" in message:
            raise StoreError(message="database is busy on commit", code="BM-S501") from exc
        raise StoreError(message=f"commit failed: {message}", code="BM-S502") from exc


def tail_id(con: sqlite3.Connection) -> str | None:
    row = con.execute("SELECT id FROM v_tail").fetchone()
    return None if row is None else str(row[0])


def note_count(con: sqlite3.Connection) -> int:
    return int(con.execute("SELECT COUNT(*) FROM notes").fetchone()[0])


def table_columns(con: sqlite3.Connection, table: str) -> tuple[str, ...]:
    rows = con.execute(f"PRAGMA table_info({table})").fetchall()
    return tuple(str(row[1]) for row in rows)


def index_names(con: sqlite3.Connection) -> tuple[str, ...]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return tuple(str(row[0]) for row in rows)
