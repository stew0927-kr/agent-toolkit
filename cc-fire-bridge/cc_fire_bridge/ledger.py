"""SQLite WAL 원장 — 전이·해시 체인·앵커·조회 (L3)."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import _ddl
from .errors import CfbError
from .models import (ALLOWED_TRANSITIONS, ANCHOR_FILENAME, APPLICATION_ID,
                     CHAIN_VERSION, EVIDENCE_DIRNAME, GENESIS,
                     LIVE_STATUSES, MAX_PRE_HASHES_BYTES, SCHEMA_VERSION,
                     STATUSES, TERMINAL_STATUSES, TOOL_VERSION, Acceptance,
                     Approval, Attempt, ChainStatus, CriterionResult, Task,
                     now_ms)
from .paths import ensure_dir, norm_key, root_id
from .task import acceptance_hash, criteria_to_json, notes_hash, task_fingerprint
from .text import (SECRET_PATTERNS, assert_redacted, canonical_json,
                   neutralize_escapes, redact, sanitize_controls, sha256_hex)

REQUIRED_TABLES = frozenset({"meta", "tasks", "attempts", "acceptance_results",
                             "calls", "approvals", "audit_events",
                             "immutability_guard"})
_EVENT_FOR_STATUS = {
    "fired": "fired",
    "collected": "collected",
    "unconfirmed": "reconcile",
    "failed": "collected",
    "blocked": "fire_refused",
}


def connect(db: Path, *, readonly: bool = False, timeout_ms: int = 5000) -> sqlite3.Connection:
    if readonly:
        uri = "file:" + str(Path(db).absolute()).replace(os.sep, "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, isolation_level=None,
                              timeout=timeout_ms / 1000.0)
    else:
        con = sqlite3.connect(str(db), isolation_level=None,
                              timeout=timeout_ms / 1000.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
    con.execute("PRAGMA recursive_triggers=ON")
    if not readonly:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() != "wal":
            con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    return con


def _locked(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def map_integrity(exc: Exception) -> CfbError:
    msg = str(exc)
    low = msg.lower()
    if "illegal state transition" in low:
        return CfbError("CFB-D010", detail=msg[:200])
    if ("append-only" in low or "replace forbidden" in low
            or "snapshot content differs" in low or "single-use" in low
            or "identity columns are immutable" in low):
        return CfbError("CFB-D012", detail=msg[:200])
    if "unique constraint failed: attempts.idem_key" in low:
        return CfbError("CFB-G011", detail="같은 멱등키가 살아 있습니다")
    if "unique constraint failed: attempts.task_id, attempts.attempt_seq" in low:
        return CfbError("CFB-D005", detail="attempt_seq 경합")
    if "check constraint failed" in low or "must not decrease" in low:
        return CfbError("CFB-D013", detail=msg[:200])
    return CfbError("CFB-D008", detail=msg[:200])


def _row_get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


class Ledger:
    def __init__(self, con: sqlite3.Connection, db: Path, config: Any,
                 *, readonly: bool = False) -> None:
        self._con = con
        self.db = Path(db)
        self.config = config
        self.readonly = readonly
        self._in_tx = False
        self.anchor_path = Path(config.ledger_dir()) / ANCHOR_FILENAME
        self.warnings: list[str] = []

    # ── 열기·초기화 ───────────────────────────────────────────────
    @classmethod
    def open(cls, config: Any, *, create: bool = False,
             readonly: bool = False) -> "Ledger":
        db = config.ledger_db()
        exists = db.exists()
        if not exists and (readonly or not create):
            raise CfbError("CFB-D001", detail=str(db))
        con = connect(db, readonly=readonly)
        ledger = cls(con, db, config, readonly=readonly)
        ident = ledger.identity()
        if ident == "empty":
            if create:
                return ledger
            ledger.close()
            raise CfbError("CFB-D001", detail=str(db))
        if ident == "not_ours":
            ledger.close()
            raise CfbError("CFB-D003", detail=str(db))
        if ident == "future":
            ledger.close()
            raise CfbError("CFB-D002", detail=str(db))
        if ident == "corrupt":
            ledger.close()
            raise CfbError("CFB-D008", detail=str(db))
        root_meta = ledger.meta("root_id")
        repo = config.repo_real() if hasattr(config, "repo_real") else None
        if root_meta and repo is not None and root_id(repo) != root_meta:
            ledger.close()
            raise CfbError("CFB-D007",
                           detail=f"원장 {root_meta} != 설정 {root_id(repo)}")
        return ledger

    @classmethod
    def init(cls, config: Any, *, actor: str, now: int | None = None) -> dict[str, Any]:
        now = now_ms() if now is None else int(now)
        repo = config.repo_real()
        if repo is None:
            raise CfbError("CFB-E106", detail=config.repo.path)
        ledger_dir = config.ledger_dir()
        ensure_dir(ledger_dir)
        db = config.ledger_db()
        existed = db.exists()
        con = connect(db)
        ledger = cls(con, db, config)
        ident = ledger.identity()
        if ident == "not_ours":
            ledger.close()
            raise CfbError("CFB-D003", detail=str(db))
        if ident == "future":
            ledger.close()
            raise CfbError("CFB-D002", detail=str(db))
        if ident == "corrupt":
            ledger.close()
            raise CfbError("CFB-D008", detail=str(db))
        if ident == "ours":
            chain = ledger.verify_chain()
            ledger.close()
            return {"created": False, "db": str(db), "root": str(repo),
                    "root_id": root_id(repo), "schema_version": SCHEMA_VERSION,
                    "chain": _chain_dict(chain), "warnings": list(chain.warnings)}
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() != "wal":
            ledger.close()
            raise CfbError("CFB-D006", detail=str(db))
        try:
            con.execute("BEGIN IMMEDIATE")
            for statement in _ddl.CORE_STATEMENTS:
                con.execute(statement)
            for statement in _ddl.TRIGGER_STATEMENTS:
                con.execute(statement)
            con.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            meta = {
                "schema_version": str(SCHEMA_VERSION),
                "tool_version": TOOL_VERSION,
                "chain_version": CHAIN_VERSION,
                "chain_head": GENESIS,
                "chain_len": "0",
                "root": str(repo),
                "root_id": root_id(repo),
                "created_ms": str(now),
                "config_sha256": config.sha256,
                "last_seen_ms": str(now),
            }
            for key, value in meta.items():
                con.execute(
                    "INSERT INTO meta(key, value, updated_at_ms) VALUES (?,?,?)",
                    (key, value, now))
            ledger._in_tx = True
            ledger.add_event("init", task_id=None, attempt_id=None, actor=actor,
                             payload={"config_sha256": config.sha256,
                                      "root_id": root_id(repo),
                                      "tool_version": TOOL_VERSION}, now=now)
            con.execute("COMMIT")
        except CfbError:
            con.execute("ROLLBACK")
            ledger.close()
            raise
        except sqlite3.Error as exc:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            ledger.close()
            raise map_integrity(exc)
        finally:
            ledger._in_tx = False
        ensure_dir(config.evidence_dir())
        ensure_dir(config.attempts_dir())
        ledger._write_anchor()
        warnings = list(ledger.warnings)
        chain = ledger.verify_chain()
        ledger.close()
        return {"created": True, "db": str(db), "root": str(repo),
                "root_id": root_id(repo), "schema_version": SCHEMA_VERSION,
                "chain": _chain_dict(chain), "warnings": warnings}

    # ── 신원·상태 ─────────────────────────────────────────────────
    def identity(self) -> str:
        try:
            app_id = self._con.execute("PRAGMA application_id").fetchone()[0]
            user_version = self._con.execute("PRAGMA user_version").fetchone()[0]
            tables = {row[0] for row in self._con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.DatabaseError:
            return "corrupt"
        if not tables:
            return "empty"
        if int(app_id) != APPLICATION_ID:
            return "not_ours"
        if int(user_version) > SCHEMA_VERSION:
            return "future"
        if not REQUIRED_TABLES <= tables:
            return "corrupt"
        try:
            schema = self.meta("schema_version")
        except sqlite3.DatabaseError:
            return "corrupt"
        if schema is None:
            return "corrupt"
        if int(schema) > SCHEMA_VERSION:
            return "future"
        return "ours"

    def meta(self, key: str) -> str | None:
        row = self._con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return None if row is None else row["value"]

    def _set_meta(self, key: str, value: str, now: int) -> None:
        self._con.execute(
            "INSERT INTO meta(key, value, updated_at_ms) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at_ms=excluded.updated_at_ms", (key, value, now))

    def stats(self) -> dict[str, Any]:
        counts = {status: 0 for status in STATUSES}
        for row in self._con.execute(
                "SELECT status, COUNT(*) AS n FROM attempts GROUP BY status"):
            counts[row["status"]] = int(row["n"])
        row = self._con.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_micros),0) AS c FROM attempts"
        ).fetchone()
        events = self._con.execute("SELECT COUNT(*) AS n FROM audit_events").fetchone()["n"]
        return {"counts": counts, "attempts": int(row["n"]),
                "cost_micros": int(row["c"]), "events": int(events),
                "chain_head": self.meta("chain_head") or GENESIS,
                "chain_len": int(self.meta("chain_len") or 0)}

    # ── 트랜잭션 ─────────────────────────────────────────────────
    @contextmanager
    def _tx(self):
        if self._in_tx:
            yield
            return
        delays = [0.0, 0.05, 0.15, 0.4]
        last: Exception | None = None
        for idx, delay in enumerate(delays):
            try:
                self._con.execute("BEGIN IMMEDIATE")
                last = None
                break
            except sqlite3.OperationalError as exc:
                last = exc
                if not _locked(exc):
                    raise CfbError("CFB-D005", detail=str(exc)[:200])
                if delay:
                    time.sleep(delay)
        if last is not None:
            raise CfbError("CFB-D005", detail=str(last)[:200])
        self._in_tx = True
        try:
            yield
            self._con.execute("COMMIT")
        except BaseException:
            try:
                self._con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            self._in_tx = False
        self._write_anchor()

    def _write_anchor(self) -> None:
        try:
            head = self.meta("chain_head") or GENESIS
            length = int(self.meta("chain_len") or 0)
            payload = {"chain": CHAIN_VERSION, "seq": length, "head": head,
                       "at_ms": now_ms()}
            text = canonical_json(payload) + "\n"
            tmp = self.anchor_path.with_name(f".tmp-{secrets.token_hex(6)}")
            ensure_dir(self.anchor_path.parent)
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.anchor_path)
        except (OSError, CfbError):
            if "CFB-W027" not in self.warnings:
                self.warnings.append("CFB-W027")

    # ── 쓰기 ─────────────────────────────────────────────────────
    def upsert_task(self, task: Task, *, now: int) -> str:
        fp = task.sha256 or task_fingerprint(task)
        prompt_sha = sha256_hex(task.prompt)
        acc_hash = acceptance_hash(task)
        notes_h = notes_hash(task)
        acc_json = criteria_to_json(task.acceptance) if task.acceptance else "[]"
        tags_json = canonical_json(list(task.forbidden_tags))
        prompt_bytes = max(1, len(task.prompt.encode("utf-8")))
        if len(acc_json.encode("utf-8")) > 8192:
            raise CfbError("CFB-D013", detail="acceptance_json 8192 바이트 초과")
        with self._tx():
            row = self._con.execute(
                "SELECT prompt_sha256, acceptance_hash, max_cost_micros, notes_hash "
                "FROM tasks WHERE task_fp=?", (fp,)).fetchone()
            if row is not None:
                stored = (row["prompt_sha256"], row["acceptance_hash"],
                          int(row["max_cost_micros"]), row["notes_hash"])
                if stored != (prompt_sha, acc_hash, int(task.max_cost_micros), notes_h):
                    raise CfbError("CFB-D012",
                                   detail="같은 task_fp의 내용이 다릅니다(스냅샷 불변)")
                return fp
            try:
                self._con.execute(
                    "INSERT INTO tasks(task_fp, task_id, title, prompt_sha256, "
                    "prompt_bytes, acceptance_hash, acceptance_json, "
                    "forbidden_tags_json, repo_head, max_cost_micros, notes_hash, "
                    "first_seen_ms, updated_at_ms) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(task_fp) DO NOTHING",
                    (fp, task.task_id, task.title[:200], prompt_sha, prompt_bytes,
                     acc_hash, acc_json, tags_json, task.repo_head,
                     int(task.max_cost_micros), notes_h, now, now))
            except sqlite3.IntegrityError as exc:
                raise map_integrity(exc)
        return fp

    def insert_planned(self, *, task: Task, attempt_id: str, mode: str,
                       idem_key: str, est_micros: int, approval: Approval | None,
                       pre_hashes: Mapping[str, str],
                       reservation_id: str | None = None,
                       actor: str, now: int) -> Attempt:
        fp = self.upsert_task(task, now=now)
        pre_json = canonical_json(dict(pre_hashes))
        if len(pre_json.encode("utf-8")) > MAX_PRE_HASHES_BYTES:
            raise CfbError("CFB-E111", detail="pre_hashes 20000 바이트 초과")
        with self._tx():
            seq_row = self._con.execute(
                "SELECT COALESCE(MAX(attempt_seq), 0) AS mx FROM attempts WHERE task_id=?",
                (task.task_id,)).fetchone()
            seq = int(seq_row["mx"]) + 1
            try:
                self._con.execute(
                    "INSERT INTO attempts(attempt_id, attempt_seq, task_fp, task_id, "
                    "idem_key, mode, status, approval_hash, budget_reservation_id, "
                    "budget_est_micros, budget_settled, cost_micros, cost_source, "
                    "exit_code, session_id, session_url, evidence_path, evidence_sha256, "
                    "stdout_path, stderr_path, error_code, warnings_json, "
                    "pre_hashes_json, created_ms, updated_ms, finished_ms) "
                    "VALUES (?,?,?,?,?,?, 'planned', ?, ?, ?, 0, NULL, NULL, NULL, "
                    "NULL, NULL, NULL, NULL, NULL, NULL, NULL, '[]', ?, ?, ?, NULL)",
                    (attempt_id, seq, fp, task.task_id, idem_key, mode,
                     approval.hash if approval else None, reservation_id,
                     int(est_micros), pre_json, now, now))
            except sqlite3.IntegrityError as exc:
                raise map_integrity(exc)
            if approval is not None:
                if not self.use_approval(approval.hash, attempt_id):
                    raise CfbError("CFB-G007", detail="승인이 다른 프로세스에서 쓰였습니다")
            self._set_meta("last_seen_ms", str(now), now)
            self.add_event("fire_requested", task_id=task.task_id,
                           attempt_id=attempt_id, actor=actor,
                           payload={"idem_key": idem_key, "mode": mode,
                                    "est_micros": int(est_micros),
                                    "reservation_id": reservation_id,
                                    "approval_hash": approval.hash if approval else None},
                           now=now)
        return self.get_attempt(attempt_id)

    def next_attempt_seq(self, task_id: str) -> int:
        seq_row = self._con.execute(
            "SELECT COALESCE(MAX(attempt_seq), 0) AS mx FROM attempts WHERE task_id=?",
            (task_id,)).fetchone()
        return int(seq_row["mx"]) + 1

    def insert_blocked(self, *, task: Task, mode: str, idem_key: str,
                       error: CfbError, actor: str, now: int,
                       approval_hash: str | None = None,
                       attempt_id: str | None = None,
                       attempt_seq: int | None = None,
                       evidence_path: str | None = None,
                       evidence_sha256: str | None = None) -> Attempt:
        fp = self.upsert_task(task, now=now)
        attempt_id = attempt_id or self.new_attempt_id()
        with self._tx():
            seq = (int(attempt_seq) if attempt_seq is not None
                   else self.next_attempt_seq(task.task_id))
            try:
                self._con.execute(
                    "INSERT INTO attempts(attempt_id, attempt_seq, task_fp, task_id, "
                    "idem_key, mode, status, approval_hash, budget_reservation_id, "
                    "budget_est_micros, budget_settled, cost_micros, cost_source, "
                    "exit_code, session_id, session_url, evidence_path, evidence_sha256, "
                    "stdout_path, stderr_path, error_code, warnings_json, "
                    "pre_hashes_json, created_ms, updated_ms, finished_ms) "
                    "VALUES (?,?,?,?,?,?, 'blocked', ?, NULL, 0, 0, NULL, 'none', "
                    "NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?, '[]', '{}', ?, ?, ?)",
                    (attempt_id, seq, fp, task.task_id, idem_key, mode,
                     approval_hash, error.code, now, now, now))
            except sqlite3.IntegrityError as exc:
                raise map_integrity(exc)
            if evidence_path:
                self._con.execute(
                    "UPDATE attempts SET evidence_path=?, evidence_sha256=? "
                    "WHERE attempt_id=?",
                    (str(evidence_path)[:1024], evidence_sha256, attempt_id))
            self._set_meta("last_seen_ms", str(now), now)
            self.add_event("fire_refused", task_id=task.task_id,
                           attempt_id=attempt_id, actor=actor,
                           payload={"code": error.code, "message": error.message,
                                    "idem_key": idem_key, "mode": mode}, now=now)
        return self.get_attempt(attempt_id)

    def transition(self, attempt_id: str, to_status: str, *, actor: str, now: int,
                   finished_ms: int | None = None,
                   error: CfbError | None = None, cost_micros: int | None = None,
                   cost_source: str | None = None, exit_code: int | None = None,
                   session_id: str | None = None, session_url: str | None = None,
                   evidence_path: str | None = None, evidence_sha256: str | None = None,
                   reservation_id: str | None = None, est_micros: int | None = None,
                   budget_settled: bool | None = None,
                   stdout_path: str | None = None,
                   stderr_path: str | None = None,
                   warnings: Sequence[str] = (),
                   event_type: str | None = None,
                   payload_extra: Mapping[str, Any] | None = None) -> Attempt:
        if to_status not in STATUSES:
            raise CfbError("CFB-D010", detail=f"알 수 없는 상태: {to_status}")
        old = self.get_attempt(attempt_id)
        if old.status == to_status:
            return old
        allowed = ALLOWED_TRANSITIONS.get(old.status, frozenset())
        if to_status not in allowed:
            raise CfbError("CFB-D010",
                           detail=f"{old.status} → {to_status} (attempt {attempt_id})")
        terminal = to_status in TERMINAL_STATUSES
        if terminal and finished_ms is None:
            raise CfbError("CFB-D013",
                           detail="종결 상태에는 finished_ms가 필요합니다")
        if not terminal:
            finished_ms = None
        error_code = error.code if error is not None else None
        if terminal and to_status != "collected" and not error_code \
                and not old.error_code:
            raise CfbError("CFB-D013",
                           detail=f"{to_status}에는 error_code가 필요합니다")
        sets: list[str] = ["status=?", "updated_ms=?"]
        params: list[Any] = [to_status, now]
        sets.append("finished_ms=?")
        params.append(finished_ms)
        if error_code:
            sets.append("error_code=?")
            params.append(error_code)
        if cost_micros is not None:
            sets.append("cost_micros=?")
            params.append(int(cost_micros))
        if cost_source is not None:
            sets.append("cost_source=?")
            params.append(cost_source)
        if exit_code is not None:
            sets.append("exit_code=?")
            params.append(int(exit_code))
        if session_id is not None:
            sets.append("session_id=?")
            params.append(self._safe_ident(session_id, 200))
        if session_url is not None:
            sets.append("session_url=?")
            params.append(self._safe_ident(session_url, 512))
        if evidence_path is not None:
            sets.append("evidence_path=?")
            params.append(str(evidence_path)[:1024])
        if evidence_sha256 is not None:
            sets.append("evidence_sha256=?")
            params.append(evidence_sha256)
        if reservation_id is not None:
            sets.append("budget_reservation_id=?")
            params.append(reservation_id[:200])
        if est_micros is not None:
            sets.append("budget_est_micros=?")
            params.append(int(est_micros))
        if budget_settled is not None:
            sets.append("budget_settled=?")
            params.append(1 if budget_settled else 0)
        if stdout_path is not None:
            sets.append("stdout_path=?")
            params.append(str(stdout_path)[:1024])
        if stderr_path is not None:
            sets.append("stderr_path=?")
            params.append(str(stderr_path)[:1024])
        merged = list(old.warnings)
        for warning in warnings:
            if warning not in merged:
                merged.append(warning)
        sets.append("warnings_json=?")
        params.append(canonical_json(merged))
        params.append(attempt_id)
        with self._tx():
            try:
                cur = self._con.execute(
                    f"UPDATE attempts SET {', '.join(sets)} WHERE attempt_id=? AND status=?",
                    (*params, old.status))
            except sqlite3.IntegrityError as exc:
                raise map_integrity(exc)
            if cur.rowcount != 1:
                raise CfbError("CFB-D010",
                               detail="상태가 다른 프로세스에서 바뀌었습니다")
            self._set_meta("last_seen_ms", str(now), now)
            payload: dict[str, Any] = {"from": old.status, "to": to_status}
            if error_code:
                payload["code"] = error_code
                payload["message"] = error.message if error else ""
            if cost_micros is not None:
                payload["cost_micros"] = int(cost_micros)
            if finished_ms is not None:
                payload["finished_ms"] = int(finished_ms)
            if payload_extra:
                payload.update(dict(payload_extra))
            self.add_event(event_type or _EVENT_FOR_STATUS.get(to_status, "collected"),
                           task_id=old.task_id, attempt_id=attempt_id, actor=actor,
                           payload=payload, now=now)
        return self.get_attempt(attempt_id)

    def add_acceptance(self, attempt_id: str, acceptance: Acceptance, *, now: int) -> int:
        with self._tx():
            row = self._con.execute(
                "SELECT COALESCE(MAX(revision), 0) AS mx FROM acceptance_results "
                "WHERE attempt_id=?", (attempt_id,)).fetchone()
            revision = int(row["mx"]) + 1
            for result in acceptance.results:
                try:
                    self._con.execute(
                        "INSERT INTO acceptance_results(attempt_id, revision, "
                        "criterion_id, verdict, detail, measured_json, at_ms) "
                        "VALUES (?,?,?,?,?,'{}',?)",
                        (attempt_id, revision, result.id[:32], result.verdict,
                         (result.detail or "")[:500], now))
                except sqlite3.IntegrityError as exc:
                    raise map_integrity(exc)
        return revision

    def record_call(self, *, task_id: str, attempt_id: str | None, mode: str,
                    outcome: str, now: int) -> None:
        with self._tx():
            self._con.execute(
                "INSERT INTO calls(at_ms, task_id, attempt_id, mode, outcome) "
                "VALUES (?,?,?,?,?)", (now, task_id[:64], attempt_id, mode, outcome))
            self._set_meta("last_seen_ms", str(now), now)

    def add_approval(self, approval: Approval) -> None:
        reason = self._safe_ident(approval.reason, 500)
        actor = self._safe_ident(approval.actor, 64) or "local-user"
        with self._tx():
            try:
                self._con.execute(
                    "INSERT INTO approvals(approval_hash, task_id, prompt_sha256, "
                    "repo_head, forbidden_tags_json, reason, actor, granted_ms, "
                    "expires_ms, used_attempt_id, note) "
                    "VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)",
                    (approval.hash, approval.task_id, approval.prompt_sha256,
                     approval.repo_head, canonical_json(list(approval.forbidden_tags)),
                     reason, actor, approval.granted_ms,
                     approval.expires_ms))
            except sqlite3.IntegrityError as exc:
                raise map_integrity(exc)
            self.add_event("approve", task_id=approval.task_id, attempt_id=None,
                           actor=approval.actor,
                           payload={"approval_hash": approval.hash,
                                    "expires_ms": approval.expires_ms,
                                    "forbidden_tags": list(approval.forbidden_tags)},
                           now=approval.granted_ms)

    def use_approval(self, approval_hash: str, attempt_id: str) -> bool:
        try:
            cur = self._con.execute(
                "UPDATE approvals SET used_attempt_id=? WHERE approval_hash=? "
                "AND used_attempt_id IS NULL", (attempt_id, approval_hash))
        except sqlite3.IntegrityError as exc:
            raise map_integrity(exc)
        return cur.rowcount == 1

    def add_event(self, event_type: str, *, task_id: str | None,
                  attempt_id: str | None, actor: str,
                  payload: Mapping[str, Any], now: int) -> str:
        with self._tx():
            return self._add_event_inner(event_type, task_id, attempt_id, actor,
                                         payload, now)

    # `approve_events`는 add_event의 옛 이름(호출 호환).
    def approve_events(self, *, event_type: str, task_id: str | None,
                       attempt_id: str | None, actor: str,
                       payload: Mapping[str, Any], now: int) -> str:
        return self.add_event(event_type, task_id=task_id, attempt_id=attempt_id,
                              actor=actor, payload=payload, now=now)

    def _safe_ident(self, value: Any, limit: int) -> str:
        """원장에 들어가는 외부 유래 식별자(서버 응답·파일) — 제어문자·비밀값 제거."""
        text, _ = sanitize_controls(str(value) if value is not None else "")
        patterns = tuple(SECRET_PATTERNS)
        if hasattr(self.config, "patterns"):
            patterns += tuple(self.config.patterns() or ())
        text, _ = redact(text, patterns)
        return text[:limit]

    def _add_event_inner(self, event_type: str, task_id: str | None,
                         attempt_id: str | None, actor: str,
                         payload: Mapping[str, Any], now: int) -> str:
        patterns = self.config.patterns() if hasattr(self.config, "patterns") else ()
        safe_payload = _redact_payload(payload, patterns)
        safe_actor = self._safe_ident(actor, 64) or "local-user"
        prev = self.meta("chain_head") or GENESIS
        length = int(self.meta("chain_len") or 0)
        event_id = length + 1
        body = {"chain": CHAIN_VERSION, "id": event_id, "at_ms": int(now),
                "event_type": event_type, "task_id": task_id,
                "attempt_id": attempt_id, "actor": safe_actor[:64] or "local-user",
                "payload_json": safe_payload, "prev_hash": prev}
        digest = sha256_hex(canonical_json(body))
        try:
            self._con.execute(
                "INSERT INTO audit_events(id, at_ms, event_type, task_id, attempt_id, "
                "actor, payload_json, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (event_id, int(now), event_type, task_id, attempt_id,
                 safe_actor[:64] or "local-user", safe_payload, prev, digest))
        except sqlite3.IntegrityError as exc:
            raise map_integrity(exc)
        self._set_meta("chain_head", digest, now)
        self._set_meta("chain_len", str(event_id), now)
        return digest

    # ── 읽기 ─────────────────────────────────────────────────────
    def get_attempt(self, attempt_id: str) -> Attempt:
        row = self._con.execute("SELECT * FROM attempts WHERE attempt_id=?",
                                (attempt_id,)).fetchone()
        if row is None:
            raise CfbError("CFB-D011", detail=attempt_id)
        return _row_to_attempt(row)

    def task_snapshot(self, task_fp: str) -> dict[str, Any]:
        row = self._con.execute("SELECT * FROM tasks WHERE task_fp=?",
                                (task_fp,)).fetchone()
        if row is None:
            raise CfbError("CFB-D011", detail=f"task_fp {task_fp}")
        return dict(row)

    def find_live_by_idem(self, idem_key: str) -> Attempt | None:
        row = self._con.execute(
            "SELECT * FROM attempts WHERE idem_key=? AND status IN "
            "('planned','fired','collected','unconfirmed') "
            "ORDER BY attempt_seq DESC LIMIT 1", (idem_key,)).fetchone()
        return None if row is None else _row_to_attempt(row)

    def latest_attempt(self, task_id: str) -> Attempt | None:
        row = self._con.execute(
            "SELECT * FROM attempts WHERE task_id=? ORDER BY attempt_seq DESC LIMIT 1",
            (task_id,)).fetchone()
        return None if row is None else _row_to_attempt(row)

    def list_attempts(self, *, status: Sequence[str] | None = None,
                      task_id: str | None = None, since_ms: int | None = None,
                      limit: int = 200) -> list[Attempt]:
        clauses = []
        params: list[Any] = []
        if status:
            clauses.append("status IN (" + ",".join("?" for _ in status) + ")")
            params.extend(status)
        if task_id:
            clauses.append("task_id=?")
            params.append(task_id)
        if since_ms is not None:
            clauses.append("created_ms>=?")
            params.append(int(since_ms))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        rows = self._con.execute(
            f"SELECT * FROM attempts{where} ORDER BY created_ms DESC, attempt_id DESC "
            f"LIMIT ?", params).fetchall()
        return [_row_to_attempt(row) for row in rows]

    def count_calls(self, *, task_id: str, since_ms: int) -> tuple[int, int]:
        task_calls = self._con.execute(
            "SELECT COUNT(*) AS n FROM calls WHERE task_id=? AND at_ms>? "
            "AND outcome='fired'", (task_id, int(since_ms))).fetchone()["n"]
        acct_calls = self._con.execute(
            "SELECT COUNT(*) AS n FROM calls WHERE at_ms>? AND outcome='fired'",
            (int(since_ms),)).fetchone()["n"]
        return int(task_calls), int(acct_calls)

    def fired_call_count(self, attempt_id: str) -> int:
        return int(self._con.execute(
            "SELECT COUNT(*) AS n FROM calls WHERE attempt_id=? AND outcome='fired'",
            (attempt_id,)).fetchone()["n"])

    def get_approval(self, approval_hash: str) -> Approval | None:
        row = self._con.execute("SELECT * FROM approvals WHERE approval_hash=?",
                                (approval_hash,)).fetchone()
        if row is None:
            return None
        try:
            tags = tuple(json.loads(row["forbidden_tags_json"] or "[]"))
        except json.JSONDecodeError:
            tags = ()
        return Approval(hash=row["approval_hash"], task_id=row["task_id"],
                        prompt_sha256=row["prompt_sha256"],
                        repo_head=row["repo_head"], forbidden_tags=tags,
                        reason=row["reason"], actor=row["actor"],
                        granted_ms=int(row["granted_ms"]),
                        expires_ms=int(row["expires_ms"]),
                        used_attempt_id=row["used_attempt_id"])

    def acceptance_of(self, attempt_id: str) -> Acceptance:
        row = self._con.execute(
            "SELECT COALESCE(MAX(revision), 0) AS mx FROM acceptance_results "
            "WHERE attempt_id=?", (attempt_id,)).fetchone()
        revision = int(row["mx"])
        if revision == 0:
            return Acceptance(overall="not_run", results=())
        rows = self._con.execute(
            "SELECT criterion_id, verdict, detail FROM acceptance_results "
            "WHERE attempt_id=? AND revision=? ORDER BY criterion_id",
            (attempt_id, revision)).fetchall()
        results = tuple(
            CriterionResult(id=r["criterion_id"], verdict=r["verdict"],
                            detail=r["detail"])
            for r in rows)
        return Acceptance(overall=_overall([r.verdict for r in results]),
                          results=results)

    def new_attempt_id(self) -> str:
        for _ in range(3):
            candidate = "att-" + secrets.token_hex(10)
            row = self._con.execute(
                "SELECT 1 FROM attempts WHERE attempt_id=?", (candidate,)).fetchone()
            if row is None:
                return candidate
        raise CfbError("CFB-D005", detail="attempt_id 충돌 3회")

    # ── 체인 검증 ────────────────────────────────────────────────
    def verify_chain(self, *, limit: int | None = None) -> ChainStatus:
        problems: list[str] = []
        warnings: list[str] = []
        try:
            if limit is not None:
                rows = self._con.execute(
                    "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?",
                    (int(limit),)).fetchall()
                rows = list(reversed(rows))
                if rows:
                    warnings.append("CFB-W009")
            else:
                rows = self._con.execute(
                    "SELECT * FROM audit_events ORDER BY id ASC").fetchall()
        except sqlite3.DatabaseError as exc:
            return ChainStatus(ok=False, problems=(f"조회 실패: {exc}",))
        first_bad: int | None = None
        prev_hash: str | None = None
        expected_id: int | None = None
        for row in rows:
            event_id = int(row["id"])
            if prev_hash is None:
                if limit is None:
                    if event_id != 1:
                        problems.append(f"id {event_id}에서 시작(1이 아님)")
                        first_bad = first_bad or event_id
                    if row["prev_hash"] != GENESIS:
                        problems.append(f"id {event_id}: prev_hash가 GENESIS가 아님")
                        first_bad = first_bad or event_id
                expected_id = event_id + 1
            else:
                if event_id != expected_id:
                    problems.append(f"id 연속성 끊김: {expected_id} 기대, {event_id}")
                    first_bad = first_bad or event_id
                if row["prev_hash"] != prev_hash:
                    problems.append(f"id {event_id}: prev_hash 불일치")
                    first_bad = first_bad or event_id
                expected_id = event_id + 1
            body = {"chain": CHAIN_VERSION, "id": event_id,
                    "at_ms": int(row["at_ms"]), "event_type": row["event_type"],
                    "task_id": row["task_id"], "attempt_id": row["attempt_id"],
                    "actor": row["actor"], "payload_json": row["payload_json"],
                    "prev_hash": row["prev_hash"]}
            digest = sha256_hex(canonical_json(body))
            if digest != row["hash"]:
                problems.append(f"id {event_id}: 해시 불일치")
                first_bad = first_bad or event_id
            prev_hash = row["hash"]
        total = int(self._con.execute(
            "SELECT COUNT(*) AS n FROM audit_events").fetchone()["n"])
        chain_len_meta = int(self.meta("chain_len") or 0)
        chain_head_meta = self.meta("chain_head") or GENESIS
        last_hash = rows[-1]["hash"] if rows else GENESIS
        if limit is None:
            if chain_len_meta != total:
                problems.append(f"meta.chain_len {chain_len_meta} != {total}")
            if chain_head_meta != last_hash:
                problems.append("meta.chain_head가 마지막 해시와 다릅니다")
        anchor_status, anchor_problem = self._check_anchor(total, last_hash)
        if anchor_problem:
            problems.append(anchor_problem)
        if anchor_status == "stale":
            warnings.append("CFB-W022")
        ok = not problems
        return ChainStatus(ok=ok, events=total, head=last_hash,
                           chain_len=chain_len_meta,
                           anchor_present=(anchor_status != "absent"),
                           anchor_status=anchor_status,
                           first_bad_id=first_bad, problems=tuple(problems),
                           warnings=tuple(warnings))

    def _check_anchor(self, total: int, last_hash: str) -> tuple[str, str | None]:
        path = self.anchor_path
        if not path.exists():
            return "absent", None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            seq = int(data["seq"])
            head = str(data["head"])
        except (OSError, ValueError, KeyError, TypeError):
            return "absent", None
        if seq > total:
            return "truncated", f"앵커 seq {seq} > 이벤트 {total} (체인 꼬리 절단)"
        if seq == total and head != last_hash:
            return "rewritten", "앵커 head가 마지막 해시와 다릅니다(체인 재작성)"
        if seq < total:
            return "stale", None
        return "ok", None

    def close(self) -> None:
        try:
            self._con.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class _Unused:
    pass


def _overall(verdicts: Sequence[str]) -> str:
    if not verdicts:
        return "not_run"
    if any(v == "fail" for v in verdicts):
        return "fail"
    if any(v == "unverified" for v in verdicts):
        return "unverified"
    return "pass"


def _redact_payload(payload: Mapping[str, Any], patterns) -> str:
    text = canonical_json(dict(payload))
    text, _ = neutralize_escapes(text)
    text, _ = sanitize_controls(text, keep_newline=False)
    text, _ = redact(text, tuple(SECRET_PATTERNS) + tuple(patterns or ()))
    assert_redacted(text, patterns=patterns or ())
    if len(text.encode("utf-8")) > 65536:
        raise CfbError("CFB-E111", detail="event payload 64 KiB 초과")
    return text


def _row_to_attempt(row: Mapping[str, Any]) -> Attempt:
    try:
        warnings = tuple(json.loads(row["warnings_json"] or "[]"))
    except json.JSONDecodeError:
        warnings = ()
    try:
        pre = json.loads(row["pre_hashes_json"] or "{}")
    except json.JSONDecodeError:
        pre = {}
    return Attempt(
        attempt_id=row["attempt_id"],
        task_id=row["task_id"],
        task_fp=row["task_fp"],
        attempt_seq=int(row["attempt_seq"]),
        idem_key=row["idem_key"],
        mode=row["mode"],
        status=row["status"],
        approval_hash=row["approval_hash"],
        budget_reservation_id=row["budget_reservation_id"],
        budget_est_micros=int(row["budget_est_micros"]),
        budget_settled=bool(row["budget_settled"]),
        cost_micros=None if row["cost_micros"] is None else int(row["cost_micros"]),
        cost_source=row["cost_source"],
        exit_code=None if row["exit_code"] is None else int(row["exit_code"]),
        session_id=row["session_id"],
        session_url=row["session_url"],
        evidence_path=row["evidence_path"],
        evidence_sha256=row["evidence_sha256"],
        stdout_path=row["stdout_path"],
        stderr_path=row["stderr_path"],
        error_code=row["error_code"],
        warnings=warnings,
        created_ms=int(row["created_ms"]),
        updated_ms=int(row["updated_ms"]),
        finished_ms=None if row["finished_ms"] is None else int(row["finished_ms"]),
        pre_hashes=pre,
    )


def _chain_dict(chain: ChainStatus) -> dict[str, Any]:
    return {"ok": chain.ok, "events": chain.events, "head": chain.head,
            "chain_len": chain.chain_len, "anchor_status": chain.anchor_status,
            "first_bad_id": chain.first_bad_id, "problems": list(chain.problems),
            "warnings": list(chain.warnings)}
