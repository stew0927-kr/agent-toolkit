"""Memory — store·fts·chain·ranking·render 조합(§4.12, §5, §6)."""

from __future__ import annotations

import math
import os
import random
import re
import sqlite3
from dataclasses import replace
from datetime import tzinfo
from typing import Any, Iterable, Sequence

from . import chain as chainmod
from . import fts as ftsmod
from .constants import (DEFAULT_CANDIDATES, DEFAULT_CHAIN_DEPTH, DEFAULT_LIMIT,
                        DEFAULT_MAX_CHARS, DEFAULT_MAX_RULES, DEFAULT_RAW_CHARS,
                        DEFAULT_RAW_SLOTS, DEFAULT_RRF_K, DEFAULT_TZ,
                        DEFAULT_VECTOR_SCAN_LIMIT, FUTURE_TOLERANCE_MS, KINDS,
                        MAX_BATCH_LINES, MAX_CHAIN_DEPTH, MAX_DETAIL_CHARS,
                        MAX_MAX_CHARS, MAX_MAX_RULES, MAX_QUERY_TERMS,
                        MAX_RAW_CHARS, MAX_RRF_K, MAX_RULE_TOPIC_CHARS,
                        MAX_SESSION_CHARS, MAX_SOURCE_REF_CHARS,
                        MAX_SUMMARY_CHARS, MIN_MAX_CHARS, RULE_SOURCES,
                        SCHEMA_VERSION, TS_MAX)
from .errors import (ChainError, InternalError, IntegrityFailure, NotFoundError,
                     UsageError, ValidationError, VectorError)
from .ids import UlidFactory, is_ulid, ulid_ms
from .models import (AddResult, BatchResult, ChainWindow, ChannelReport,
                     Filters, Hit, Note, NoteInput, PinnedPlan, PreparedNote,
                     RankedNote, RenderItem, RenderResult, SearchResult,
                     StatsReport, Warning)
from .ranking import fuse, plan_rules, select_raw_slots, sort_selected
from .render import DEFAULT_PREAMBLE, render as render_items
from .store import (cleanup_readonly_artifacts, lock_artifacts, meta_int, note_count,
                    open_db, read_meta, require_ours, tail_id, transaction)
from .text import (build_match, content_hash, estimate_tokens, normalize_query,
                   normalize_text, query_terms)
from .timeutil import (Clock, SystemClock, default_zone_fallback, format_ts, parse_ts,
                       zone_for)
from .vector import cosine, norm as vector_norm, pack_vector, unpack_vector, validate_vector

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # 현행 OpenAI/Anthropic/Stripe 형식은 하이픈·언더스코어를 포함한다(H-5).
    (re.compile(r"sk-(?:proj|svcacct|admin|ant|or)-[A-Za-z0-9_\-]{16,}"),
     "[REDACTED:api_key]"),
    (re.compile(r"sk_live_[A-Za-z0-9]{16,}|sk_test_[A-Za-z0-9]{16,}"),
     "[REDACTED:stripe_key]"),
    (re.compile(r"sk-[A-Za-z0-9]{16,}"), "[REDACTED:api_key]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"),
     "[REDACTED:github_token]"),
    (re.compile(r"glpat-[A-Za-z0-9_\-]{20,}"), "[REDACTED:gitlab_token]"),
    (re.compile(r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"), "[REDACTED:aws_key]"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "[REDACTED:slack_token]"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{35}"), "[REDACTED:google_key]"),
    (re.compile(r"ya29\.[A-Za-z0-9._\-]{20,}"), "[REDACTED:google_oauth]"),
    (re.compile(r"hf_[A-Za-z0-9]{30,}"), "[REDACTED:huggingface_token]"),
    (re.compile(r"SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"),
     "[REDACTED:sendgrid_key]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED:token]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.S), "[REDACTED:private_key]"),
)

_PREFIX_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{8,26}$")


def _redact_text(text: str | None) -> tuple[str | None, int]:
    if text is None:
        return None, 0
    count = 0
    out = text
    for pattern, replacement in _REDACT_PATTERNS:
        out, hits = pattern.subn(replacement, out)
        count += hits
    return out, count


class Memory:
    def __init__(self, db_path: str, *, clock: Clock | None = None,
                 tz: tzinfo | None = None, immutable: bool = False,
                 rng: random.Random | None = None) -> None:
        self.path = os.path.abspath(os.path.expanduser(db_path))
        self.immutable = bool(immutable)
        self._init_warnings: list[Warning] = []
        self._pre_wal, self._pre_shm = lock_artifacts(self.path)
        self._ro = open_db(self.path, mode="ro", immutable=immutable)
        try:
            ident = require_ours(self._ro)
        except Exception:
            self._ro.close()
            cleanup_readonly_artifacts(self.path, self._pre_wal, self._pre_shm)
            raise
        self.fts_enabled = bool(ident.fts_enabled)
        if immutable:
            self._init_warnings.append(Warning(
                code="BM-W116",
                message="opened with immutable=1; recent commits in -wal may be invisible"))
        if os.name == "nt" and self.path.startswith("\\\\"):
            self._init_warnings.append(Warning(
                code="BM-W115",
                message="database is on a network (UNC) path; WAL locking is not reliable "
                        "there, keep access to a single host"))
        meta = read_meta(self._ro)
        self.meta = meta
        if tz is None:
            resolved, message = zone_for(DEFAULT_TZ)
            self.tz = resolved
            if message and not default_zone_fallback(DEFAULT_TZ, message):
                self._init_warnings.append(Warning(code="BM-W117", message=message))
        else:
            self.tz = tz
        if clock is None:
            from .timeutil import resolve_clock
            now_text = os.environ.get("BRIDGE_MEM_NOW")
            self.clock = resolve_clock(
                now_text=now_text,
                db_has_testing_clock=meta.get("testing_clock") == "manual",
                warnings=self._init_warnings,
            )
        else:
            self.clock = clock
        self.factory = UlidFactory(clock=self.clock, rng=rng)
        self._rw: sqlite3.Connection | None = None
        self._warnings = list(self._init_warnings)

    # ------------------------------------------------------------------ 연결
    def _write_con(self) -> sqlite3.Connection:
        if self._rw is None:
            con = open_db(self.path, mode="rw", immutable=self.immutable)
            try:
                require_ours(con)
            except Exception:
                con.close()
                raise
            self._rw = con
        return self._rw
        return self._rw

    def close(self) -> None:
        for con in (self._ro, self._rw):
            if con is not None:
                con.close()
        self._rw = None
        # 읽기만 한 세션이 남긴 빈 `-wal`/`-shm`을 정리한다(다음 reset이
        # "사용 중"으로 오인하지 않게). 데이터가 있는 WAL은 건드리지 않는다.
        cleanup_readonly_artifacts(self.path, self._pre_wal, self._pre_shm)

    def __enter__(self) -> "Memory":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------ 준비(검증)
    def _prepare(self, note: NoteInput, *, now: int, redact: bool = False) -> PreparedNote:
        warnings: list[Warning] = []
        kind = (note.kind or "observation").strip().lower()
        if kind not in KINDS:
            raise UsageError(message=f"invalid kind: {note.kind!r}", code="BM-U003")

        raw_summary = note.summary if isinstance(note.summary, str) else str(note.summary)
        summary = normalize_text(raw_summary, field="summary", max_chars=MAX_SUMMARY_CHARS)
        if not summary:
            raise UsageError(message="summary is empty", code="BM-U004")

        detail: str | None = note.detail
        if detail is not None:
            raw_detail = detail
            detail = normalize_text(raw_detail, field="detail", max_chars=MAX_DETAIL_CHARS)
            if detail == "":
                detail = None
            elif detail != raw_detail.strip():
                warnings.append(Warning(code="BM-W106",
                                        message="detail normalized (NFC/CRLF/controls)"))
        if summary != raw_summary.strip():
            warnings.append(Warning(code="BM-W106",
                                    message="summary normalized (NFC/CRLF/controls)"))

        source_ref = note.source_ref
        if source_ref is not None:
            source_ref = normalize_text(source_ref, field="source_ref",
                                        max_chars=MAX_SOURCE_REF_CHARS)
            if not source_ref:
                source_ref = None
            elif any(ord(ch) < 32 for ch in source_ref):
                raise UsageError(message="source_ref contains control characters",
                                 code="BM-E104")

        session_id = note.session_id
        if session_id is not None:
            session_id = normalize_text(session_id, field="session_id",
                                        max_chars=MAX_SESSION_CHARS)
            if not session_id or any(ch.isspace() or ord(ch) < 32 for ch in session_id):
                raise UsageError(message="session_id must not contain spaces",
                                 code="BM-E103")

        ts = note.ts if note.ts is not None else now
        if ts is not None and note.ts is not None:
            ts = int(ts)
        if ts < 0 or ts >= 4102444800000:
            raise UsageError(message="timestamp out of range", code="BM-U005")

        vector = None
        if note.vector is not None:
            vector = validate_vector(note.vector)

        rule_source = (note.rule_source or "user").strip().lower()
        if rule_source not in RULE_SOURCES:
            raise UsageError(message=f"invalid rule_source: {note.rule_source!r}",
                             code="BM-U003")
        rule_topic = note.rule_topic
        if rule_topic is not None:
            rule_topic = rule_topic.strip()
            if not rule_topic or len(rule_topic) > MAX_RULE_TOPIC_CHARS:
                raise UsageError(message=f"rule_topic must be 1..{MAX_RULE_TOPIC_CHARS} chars",
                                 code="BM-E107")
            if any(ord(ch) < 32 for ch in rule_topic):
                raise UsageError(message="rule_topic contains control characters",
                                 code="BM-E107")
        if kind != "rule" and (rule_source != "user" or rule_topic is not None):
            raise UsageError(message="rule_source/rule_topic are only valid for kind=rule",
                             code="BM-U003")

        if redact:
            summary, hits1 = _redact_text(summary) or ("", 0)
            detail, hits2 = _redact_text(detail)
            source_ref, hits3 = _redact_text(source_ref)
            session_id, hits4 = _redact_text(session_id)
            rule_topic, hits5 = _redact_text(rule_topic)
            total = hits1 + hits2 + hits3 + hits4 + hits5
            if total:
                warnings.append(Warning(code="BM-W113",
                                        message=f"redacted {total} secret pattern(s)"))

        if ts > now + FUTURE_TOLERANCE_MS:
            warnings.append(Warning(code="BM-W109",
                                    message="note timestamp is more than a day in the future",
                                    detail={"ts": ts}))

        return PreparedNote(summary=summary, detail=detail, kind=kind,
                            session_id=session_id, ts=int(ts),
                            source_ref=source_ref, vector=vector,
                            rule_source=rule_source, rule_topic=rule_topic,
                            warnings=tuple(warnings))

    # ---------------------------------------------------------------- 쓰기
    def add(self, note: NoteInput, *, prev_id: str | None = None,
            note_id: str | None = None, dedupe: bool = False,
            redact: bool = False, expect_empty: bool = False) -> AddResult:
        now = self.clock.now_ms()
        prepared = self._prepare(note, now=now, redact=redact)
        if note_id is not None:
            if not is_ulid(note_id):
                raise UsageError(message=f"invalid note id: {note_id!r}", code="BM-U006")
            # C-2: 2100년 이후의 ULID는 꼬리에 붙는 순간 이후 기본 add를 막았었다.
            # 상한을 넘는 시각은 받지 않는다(들어오면 이후 append가 영구 고장).
            if ulid_ms(note_id) >= TS_MAX:
                raise UsageError(
                    message=f"note id timestamp is out of range (>= 2100): {note_id!r}",
                    code="BM-U005",
                    hint="ULID ids must encode a time before 2100-01-01")
            if ulid_ms(note_id) > now + FUTURE_TOLERANCE_MS:
                raise UsageError(
                    message=(f"note id timestamp is more than a day in the future: "
                             f"{note_id!r}"),
                    code="BM-U005",
                    hint="check the clock of the machine that created this id")
        con = self._write_con()
        with transaction(con):
            return self._add_in_tx(con, prepared, prev_id=prev_id, note_id=note_id,
                                   dedupe=dedupe, now=now, expect_empty=expect_empty)

    def _add_in_tx(self, con: sqlite3.Connection, prepared: PreparedNote, *,
                   prev_id: str | None, note_id: str | None, dedupe: bool,
                   now: int, expect_empty: bool = False,
                   check_integrity: bool = True) -> AddResult:
        digest = content_hash(
            kind=prepared.kind, ts=prepared.ts, session_id=prepared.session_id,
            summary=prepared.summary, detail=prepared.detail,
            source_ref=prepared.source_ref, rule_source=prepared.rule_source,
            rule_topic=prepared.rule_topic)
        tail = tail_id(con)
        count = note_count(con)
        if tail is None and count > 0:
            raise IntegrityFailure(
                message="chain has no tail; the chain is cyclic or broken",
                code="BM-I601", hint="run `bridge-mem doctor`")
        if expect_empty and count > 0:
            raise ChainError(
                message="chain is not empty (--expect-tail none)",
                code="BM-E301",
                detail={"expected": None, "tail": tail},
                hint="re-read the tail and retry, or drop --expect-tail none")
        if check_integrity and count:
            # H-6: 머리가 2개 이상인 손상 체인에는 쓰지 않는다. 다른 가지가
            # 꼬리에서 영구히 사라지는 것을 막는다(경량 카운트).
            chainmod.require_single_head(con)
        if prev_id is not None and prev_id != tail:
            exists = con.execute("SELECT 1 FROM notes WHERE id=?", (prev_id,)).fetchone()
            if exists:
                raise ChainError(message="tail moved; another writer appended first",
                                 code="BM-E301",
                                 detail={"expected": tail, "got": prev_id},
                                 hint="re-read the tail and retry")
            raise NotFoundError(message="prev note not found", code="BM-E202",
                                detail={"prev_id": prev_id})
        if dedupe:
            row = con.execute(
                "SELECT id FROM notes WHERE content_hash = ? ORDER BY id LIMIT 1",
                (digest,)).fetchone()
            if row:
                return AddResult(id=str(row[0]), created=False, kind=prepared.kind,
                                 prev_id=tail, content_hash=digest,
                                 chain_len=count, dedupe_hit=True,
                                 warnings=prepared.warnings + (
                                     Warning(code="BM-W110",
                                             message="content hash already exists"),
                                 ))
        new_id = note_id or self.factory.next_after(tail, now)
        if note_id is not None:
            if con.execute("SELECT 1 FROM notes WHERE id=?", (new_id,)).fetchone():
                raise ChainError(message="duplicate id", code="BM-E303",
                                 detail={"id": new_id})
            if tail is not None and new_id <= tail:
                raise ChainError(message="id must be greater than tail", code="BM-E302",
                                 detail={"tail": tail, "id": new_id})
        else:
            # ULID 충돌(가져온 id·시계 역행)은 다음 확률로 다시 뽑아 회피한다.
            for _ in range(5):
                if not con.execute("SELECT 1 FROM notes WHERE id=?", (new_id,)).fetchone():
                    break
                new_id = self.factory.next_after(tail, now)
            else:
                raise IntegrityFailure(message="could not allocate a unique note id",
                                       code="BM-E303", hint="run `bridge-mem doctor`")

        vdim = vnorm = vblob = None
        if prepared.vector is not None:
            vdim = len(prepared.vector)
            meta_dim = meta_int(con, "embedding_dim", 0) or 0
            if meta_dim <= 0:
                self._write_meta(con, "embedding_dim", str(vdim), now)
                meta_dim = vdim
            elif meta_dim != vdim:
                raise VectorError(
                    message="vector dimension differs from this database",
                    code="BM-E404",
                    detail={"meta_dim": meta_dim, "vector_dim": vdim},
                    hint="use one embedding model per database, or init a new one")
            vblob = pack_vector(prepared.vector)
            vnorm = vector_norm(prepared.vector)

        con.execute(
            """
            INSERT INTO notes(id, prev_id, session_id, ts, kind, summary, detail,
                              source_ref, rule_source, rule_topic, vector_blob,
                              vector_dim, vector_norm, content_hash, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (new_id, tail, prepared.session_id, prepared.ts, prepared.kind,
             prepared.summary, prepared.detail, prepared.source_ref,
             prepared.rule_source, prepared.rule_topic, vblob, vdim, vnorm,
             digest, now),
        )
        if self.fts_enabled:
            # M-1: note_id는 UNINDEXED라 `WHERE note_id=?`는 FTS 전체 스캔이었다.
            # 트리거가 new.rowid로 색인하므로 rowid로 확인하면 O(1)이다.
            rowid = con.execute("SELECT rowid FROM notes WHERE id = ?", (new_id,)).fetchone()[0]
            indexed = con.execute(
                "SELECT COUNT(*) FROM notes_fts WHERE rowid = ?", (rowid,)
            ).fetchone()[0]
            if indexed != 1:
                raise IntegrityFailure(
                    message="fts trigger did not index the note", code="BM-I602",
                    hint="run `bridge-mem doctor --fix`")
        return AddResult(id=new_id, created=True, kind=prepared.kind, prev_id=tail,
                         content_hash=digest, chain_len=count + 1, dedupe_hit=False,
                         warnings=prepared.warnings)

    def _write_meta(self, con: sqlite3.Connection, key: str, value: str, now: int) -> None:
        from .store import write_meta
        write_meta(con, key, value, now_ms=now)

    def add_batch(self, notes: Iterable[NoteInput], *, atomic: bool = True,
                  dedupe: bool = False, continue_on_error: bool = False,
                  redact: bool = False) -> BatchResult:
        if atomic and continue_on_error:
            raise UsageError(message="--atomic and --continue-on-error are exclusive",
                             code="BM-U002")
        con = self._write_con()
        added: list[AddResult] = []
        errors: list[dict[str, Any]] = []
        if atomic:
            now = self.clock.now_ms()
            prepared_rows: list[PreparedNote] = []
            for index, note in enumerate(notes, start=1):
                if index > MAX_BATCH_LINES:
                    raise UsageError(message="batch exceeds 100000 lines",
                                     code="BM-U008")
                try:
                    prepared_rows.append(self._prepare(note, now=now, redact=redact))
                except Exception as exc:  # 검증 실패는 배치 전체를 막는다
                    code = getattr(exc, "code", "BM-U008")
                    message = getattr(exc, "message", str(exc))
                    errors.append({"line": index, "code": code, "message": message})
            if errors:
                return BatchResult(added=(), errors=tuple(errors), committed=False)
            try:
                with transaction(con):
                    for index, prepared in enumerate(prepared_rows, start=1):
                        try:
                            added.append(self._add_in_tx(
                                con, prepared, prev_id=None, note_id=None,
                                dedupe=dedupe, now=now,
                                check_integrity=(index == 1)))
                        except Exception as exc:
                            code = getattr(exc, "code", "BM-X001")
                            message = getattr(exc, "message", str(exc))
                            errors.append({"line": index, "code": code,
                                           "message": message})
                            raise _BatchAbort() from exc
            except _BatchAbort:
                return BatchResult(added=(), errors=tuple(errors), committed=False)
            if errors:
                return BatchResult(added=(), errors=tuple(errors), committed=False)
            return BatchResult(added=tuple(added), errors=(), committed=True)

        now = self.clock.now_ms()
        for index, note in enumerate(notes, start=1):
            if index > MAX_BATCH_LINES:
                raise UsageError(message="batch exceeds 100000 lines", code="BM-U008")
            try:
                prepared = self._prepare(note, now=now, redact=redact)
                with transaction(con):
                    added.append(self._add_in_tx(con, prepared, prev_id=None,
                                                 note_id=None, dedupe=dedupe,
                                                 now=now,
                                                 check_integrity=(index == 1)))
            except Exception as exc:
                code = getattr(exc, "code", "BM-X001")
                message = getattr(exc, "message", str(exc))
                errors.append({"line": index, "code": code, "message": message})
        return BatchResult(added=tuple(added), errors=tuple(errors),
                           committed=bool(added))

    # ---------------------------------------------------------------- 읽기
    def get(self, note_id: str) -> Note | None:
        return chainmod.load_notes(self._ro, [note_id]).get(note_id)

    def load_vector(self, note_id: str) -> tuple[float, ...] | None:
        row = self._ro.execute(
            "SELECT vector_blob, vector_dim FROM notes WHERE id = ?", (note_id,)
        ).fetchone()
        if row is None or row[0] is None:
            return None
        return unpack_vector(bytes(row[0]), int(row[1]))

    def resolve_id(self, prefix: str) -> str:
        text = (prefix or "").strip()
        if len(text) == 26:
            if not is_ulid(text):
                raise UsageError(message=f"invalid ULID: {prefix!r}", code="BM-U006")
            row = self._ro.execute("SELECT id FROM notes WHERE id = ?", (text,)).fetchone()
            if row is None:
                raise NotFoundError(message="note not found", code="BM-E201",
                                    detail={"id": text},
                                    hint="run `bridge-mem chain --tail`")
            return str(row[0])
        if len(text) < 8:
            raise NotFoundError(message="id prefix must be at least 8 characters",
                                code="BM-E204", detail={"prefix": text})
        if not _PREFIX_RE.match(text):
            raise UsageError(message=f"invalid id prefix: {prefix!r}", code="BM-U006",
                             hint="prefixes use Crockford Base32 (0-9, A-H, J-K, M-N, P-T, V-Z)")
        upper = text[:-1] + chr(ord(text[-1]) + 1)
        rows = self._ro.execute(
            "SELECT id FROM notes WHERE id >= ? AND id < ? ORDER BY id LIMIT 2",
            (text, upper)).fetchall()
        if not rows:
            raise NotFoundError(message="note not found", code="BM-E201",
                                detail={"prefix": text},
                                hint="run `bridge-mem chain --tail`")
        if len(rows) > 1:
            raise NotFoundError(message="id prefix is ambiguous", code="BM-E203",
                                detail={"prefix": text, "matches": len(rows)})
        return str(rows[0][0])

    def chain(self, note_id: str, *, before: int = 0, after: int = 0) -> ChainWindow:
        return chainmod.window(self._ro, note_id, before=before, after=after)

    def tail(self, *, count: int = 1) -> list[Note]:
        if count <= 0:
            return []
        # m-17: add가 붙는 꼬리(v_tail)와 같은 지점을 보여 준다.
        tail = tail_id(self._ro)
        if tail is None:
            return []
        rows = self._ro.execute(
            "SELECT " + ", ".join(chainmod.NOTE_COLUMNS) + " FROM notes "
            "WHERE id <= ? ORDER BY id DESC LIMIT ?", (tail, count)).fetchall()
        notes = [chainmod._row_to_note(row) for row in rows]
        notes.reverse()
        return notes

    def integrity_warnings(self) -> list[Warning]:
        """머리가 2개 이상인 손상 체인이면 BM-W105(m-11, m-16)."""
        heads = chainmod.head_count(self._ro)
        if heads > 1:
            return [Warning(code="BM-W105",
                            message="chain has multiple heads (corrupt); run `bridge-mem doctor`")]
        return []

    # -------------------------------------------------------------- 검색
    def search(self, query: str, *, vector: Sequence[float] | None = None,
               limit: int = DEFAULT_LIMIT, candidates: int = DEFAULT_CANDIDATES,
               rrf_k: int = DEFAULT_RRF_K, chain_depth: int = DEFAULT_CHAIN_DEPTH,
               max_chars: int = DEFAULT_MAX_CHARS, order: str = "desc",
               raw_slots: int = DEFAULT_RAW_SLOTS, raw_chars: int = DEFAULT_RAW_CHARS,
               max_rules: int = DEFAULT_MAX_RULES, include_rules: bool = True,
               preamble: str | None = DEFAULT_PREAMBLE,
               kinds: Sequence[str] | None = None, session: str | None = None,
               since_ms: int | None = None, until_ms: int | None = None,
               vector_scan_limit: int = DEFAULT_VECTOR_SCAN_LIMIT,
               show_source: bool = True) -> SearchResult:
        if not 1 <= int(limit) <= 100:
            raise UsageError(message="limit must be 1..100", code="BM-U009")
        if not 1 <= int(candidates) <= 1000:
            raise UsageError(message="candidates must be 1..1000", code="BM-U009")
        candidates = max(int(candidates), int(limit))
        if not 1 <= int(rrf_k) <= MAX_RRF_K:
            raise UsageError(message="rrf-k must be 1..1000", code="BM-U009")
        if not 0 <= int(chain_depth) <= MAX_CHAIN_DEPTH:
            raise UsageError(message="chain-depth must be 0..5", code="BM-U009")
        if not MIN_MAX_CHARS <= int(max_chars) <= MAX_MAX_CHARS:
            raise UsageError(message="max-chars must be 200..200000", code="BM-U009")
        if not 0 <= int(raw_slots) <= 100:
            raise UsageError(message="raw-slots must be 0..100", code="BM-U009")
        raw_slots = min(int(raw_slots), int(limit))
        if not 0 <= int(raw_chars) <= MAX_RAW_CHARS:
            raise UsageError(message="raw-chars must be 0..20000", code="BM-U009")
        if not 0 <= int(max_rules) <= MAX_MAX_RULES:
            raise UsageError(message="max-rules must be 0..500", code="BM-U009")
        if order not in ("desc", "asc"):
            raise UsageError(message="order must be desc or asc", code="BM-U009")
        if kinds:
            for kind in kinds:
                if kind not in KINDS:
                    raise UsageError(message=f"invalid kind filter: {kind}", code="BM-U003")
        filters = Filters(kinds=tuple(kinds) if kinds else None, session=session,
                          since_ms=since_ms, until_ms=until_ms)
        if since_ms is not None and until_ms is not None and since_ms >= until_ms:
            raise UsageError(message="--since must be earlier than --until", code="BM-U009")
        if not 1 <= int(vector_scan_limit) <= 1_000_000:
            raise UsageError(message="vector-scan-limit must be 1..1000000", code="BM-U009")

        warnings: list[Warning] = list(self._init_warnings)
        warnings.extend(self.integrity_warnings())
        query_norm = normalize_query(query)
        tokenizer = self.meta.get("fts_tokenizer") or "unicode61 remove_diacritics 2"
        terms = query_terms(query_norm, tokenizer=tokenizer)
        if not terms and vector is None:
            raise ValidationError(message="query has no searchable terms and no vector",
                                  code="BM-E101")
        query_vector = validate_vector(vector) if vector is not None else None

        bm25_hits: list[Hit] = []
        like_hits: list[Hit] = []
        like_terms: tuple[str, ...] = ()
        if self.fts_enabled and terms:
            bm25_status = "used"
            try:
                bm25_hits = ftsmod.bm25_channel(
                    self._ro, build_match(terms), limit=candidates, filters=filters)
            except sqlite3.OperationalError:
                bm25_status = "error:fts"
                bm25_hits = []
            counts = ftsmod.term_hit_counts(self._ro, terms)
            zero = [term for term in terms if counts.get(term, 0) == 0]
            if not bm25_hits:
                like_hits = ftsmod.like_channel(
                    self._ro, terms, limit=candidates, filters=filters)
                # LIKE를 실제로 시도했으면 0건이어도 `used:fallback`이다(m-12).
                like_status = "used:fallback"
                if like_hits:
                    warnings.append(Warning(
                        code="BM-W103",
                        message="no FTS hits; short terms were rescued with LIKE",
                        detail={"terms": terms}))
            elif zero:
                like_hits = ftsmod.like_channel(
                    self._ro, zero, limit=candidates, filters=filters,
                    exclude_ids=[hit.note_id for hit in bm25_hits])
                like_status = "used:partial" if like_hits else "skipped:fts_ok"
                if like_hits:
                    like_terms = tuple(zero)
                    warnings.append(Warning(
                        code="BM-W103",
                        message="terms with no FTS hits were rescued with LIKE",
                        detail={"terms": zero}))
            else:
                like_status = "skipped:fts_ok"
        else:
            bm25_status = "skipped:no_terms" if not terms else "skipped:no_fts"
            if terms and not self.fts_enabled:
                like_hits = ftsmod.like_channel(
                    self._ro, terms, limit=candidates, filters=filters)
                like_status = "used"
                warnings.append(Warning(code="BM-W108",
                                        message="FTS5 is disabled; LIKE channel only"))
            else:
                like_status = "skipped:no_terms"

        cosine_hits: list[Hit] = []
        scanned = 0
        if query_vector is None:
            cosine_status = "skipped:no_vector"
        else:
            cosine_hits, scanned, cosine_status = self._cosine_channel(
                query_vector, filters, candidates, int(vector_scan_limit), warnings)

        ids: list[str] = []
        for hits in (bm25_hits, like_hits, cosine_hits):
            ids.extend(hit.note_id for hit in hits)
        notes = chainmod.load_notes(self._ro, list(dict.fromkeys(ids)))
        channel_ranks: dict[str, Sequence[Hit]] = {}
        if bm25_hits:
            channel_ranks["bm25"] = bm25_hits
        if like_hits:
            channel_ranks["like"] = like_hits
        if cosine_hits:
            channel_ranks["cosine"] = cosine_hits
        fused = fuse(channel_ranks, k=int(rrf_k), limit=int(limit), notes=notes)

        if include_rules and max_rules > 0:
            recent = self._recent_rules(max(int(max_rules) * 3, 60))
            matched = [item.note for item in fused if item.note.kind == "rule"]
            plan = plan_rules(matched, recent, max_rules=int(max_rules))
        else:
            plan = PinnedPlan()

        entries = chainmod.expand(self._ro, [item.note.id for item in fused],
                                  depth=int(chain_depth)) if chain_depth else {}
        context_entries = [entry for entry in entries.values() if entry.distance != 0]

        raw_ids = set(select_raw_slots(fused, r=int(raw_slots), notes=notes))
        items: list[RenderItem] = []
        for ranked in fused:
            items.append(RenderItem(note=ranked.note, role="selected", distance=0,
                                    raw=ranked.note.id in raw_ids, detail_chars=0))
        for entry in sorted(context_entries, key=lambda e: (e.note.ts, e.note.id),
                            reverse=(order == "desc")):
            if any(item.note.id == entry.note.id for item in items):
                continue
            items.append(RenderItem(note=entry.note, role="context",
                                    distance=entry.distance, raw=False, detail_chars=0))

        rendered = render_items(
            items, rules=plan, budget_chars=int(max_chars), order=order, tz=self.tz,
            preamble=preamble, raw_chars=int(raw_chars), raw_slots=int(raw_slots),
            show_source=show_source)
        warnings.extend(rendered.warnings)
        channels = ChannelReport(bm25=bm25_status, cosine=cosine_status, like=like_status,
                                 candidates=int(candidates), scanned_vectors=scanned,
                                 like_terms=like_terms)
        return SearchResult(query=query_norm, terms=tuple(terms), order=order,
                            channels=channels, ranked=tuple(fused),
                            pinned=plan.user, pinned_imported=plan.imported,
                            selected=rendered.selected, context=rendered.context,
                            render=rendered, warnings=tuple(_dedupe_warnings(warnings)))

    def _cosine_channel(self, query_vector: Sequence[float], filters: Filters,
                        candidates: int, scan_limit: int,
                        warnings: list[Warning]) -> tuple[list[Hit], int, str]:
        where, params = ftsmod._where(filters)
        total = int(self._ro.execute(
            "SELECT COUNT(*) FROM notes n WHERE n.vector_blob IS NOT NULL"
            + ((" AND " + where) if where else ""), params).fetchone()[0])
        if total == 0:
            warnings.append(Warning(code="BM-W101",
                                    message="no stored vectors; cosine channel skipped"))
            return [], 0, "skipped:no_vectors_in_db"
        qdim = len(query_vector)
        meta_dim = meta_int(self._ro, "embedding_dim", 0) or 0
        if meta_dim and qdim != meta_dim:
            raise VectorError(message="query vector dimension differs from this database",
                              code="BM-E404",
                              detail={"meta_dim": meta_dim, "vector_dim": qdim})
        sql = ("SELECT n.id, n.vector_blob, n.vector_dim, n.vector_norm, n.ts "
               "FROM notes n WHERE n.vector_blob IS NOT NULL")
        if where:
            sql += " AND " + where
        sql += " ORDER BY n.ts DESC, n.id DESC LIMIT ?"
        rows = self._ro.execute(sql, [*params, scan_limit]).fetchall()
        scanned = len(rows)
        qnorm = vector_norm(query_vector)
        raw_hits: list[tuple[str, float, int]] = []
        for note_id, blob, dim, stored_norm, ts in rows:
            if int(dim) != qdim:
                warnings.append(Warning(code="BM-W114",
                                        message="stored vector dimension mismatch; skipped",
                                        detail={"id": str(note_id)}))
                continue
            try:
                values = unpack_vector(bytes(blob), int(dim))
            except VectorError:
                warnings.append(Warning(code="BM-W114",
                                        message="stored vector blob is invalid; skipped",
                                        detail={"id": str(note_id)}))
                continue
            try:
                nb = float(stored_norm)
            except (TypeError, ValueError):
                nb = 0.0
            if not math.isfinite(nb) or nb <= 0:
                # 저장된 norm이 손상됐으면 실제 값에서 다시 계산한다(행을 버리지 않고 순위를 지킨다).
                warnings.append(Warning(code="BM-W114",
                                        message="stored vector norm is invalid; recomputed from the vector",
                                        detail={"id": str(note_id)}))
                nb = vector_norm(values)
            try:
                score = cosine(query_vector, values, norm_a=qnorm, norm_b=nb)
            except (TypeError, ValueError, VectorError):
                # 저장된 norm이 0·음수·비수치면 한 행이 검색 전체를 죽이면 안 된다.
                warnings.append(Warning(code="BM-W114",
                                        message="stored vector norm is invalid; skipped",
                                        detail={"id": str(note_id)}))
                continue
            raw_hits.append((str(note_id), score, int(ts)))
        raw_hits.sort(key=lambda item: (-item[1], -item[2], item[0]))
        status = "used"
        if scanned >= scan_limit and total > scanned:
            status = "truncated"
            warnings.append(Warning(
                code="BM-W102",
                message=(f"scanned the newest {scan_limit} vector notes only; older notes "
                         "are permanently excluded from the cosine channel, so ranking "
                         "may skew toward recent notes"),
                detail={"scanned": scanned}))
        hits = [Hit(note_id=note_id, rank=index + 1, score=score)
                for index, (note_id, score, _ts) in enumerate(raw_hits[:candidates])]
        return hits, scanned, status

    def _recent_rules(self, limit: int) -> list[Note]:
        rows = self._ro.execute(
            "SELECT " + ", ".join(chainmod.NOTE_COLUMNS) + " FROM notes "
            "WHERE kind = 'rule' ORDER BY ts DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [chainmod._row_to_note(row) for row in rows]

    # -------------------------------------------------------------- 렌더
    def render(self, note_ids: Sequence[str], *, before: int = 0, after: int = 0,
               **render_kwargs: Any) -> RenderResult:
        ids = list(note_ids)
        if not ids:
            raise NotFoundError(message="no note ids given", code="BM-E201")
        warnings: list[Warning] = []
        items: list[RenderItem] = []
        resolved: list[str] = []
        for raw_id in ids:
            resolved.append(self.resolve_id(raw_id))
        if len(resolved) == 1 and (before or after):
            window = self.chain(resolved[0], before=before, after=after)
            items.append(RenderItem(note=window.center, role="center", distance=0,
                                    raw=window.center.detail is not None))
            for index, note in enumerate(window.before, start=1):
                items.append(RenderItem(note=note, role="context", distance=-index,
                                        raw=False))
            for index, note in enumerate(window.after, start=1):
                items.append(RenderItem(note=note, role="context", distance=index,
                                        raw=False))
        else:
            notes = chainmod.load_notes(self._ro, resolved)
            for note_id in resolved:
                note = notes.get(note_id)
                if note is None:
                    raise NotFoundError(message="note not found", code="BM-E201",
                                        detail={"id": note_id})
                items.append(RenderItem(note=note, role="selected", distance=0,
                                        raw=note.detail is not None))
        max_rules = int(render_kwargs.pop("max_rules", DEFAULT_MAX_RULES))
        include_rules = bool(render_kwargs.pop("include_rules", True))
        if include_rules and max_rules > 0:
            matched = [item.note for item in items if item.note.kind == "rule"]
            plan = plan_rules(matched, self._recent_rules(max(max_rules * 3, 60)),
                              max_rules=max_rules)
        else:
            plan = PinnedPlan()
        rendered = render_items(items, rules=plan,
                                budget_chars=int(render_kwargs.pop("max_chars", DEFAULT_MAX_CHARS)),
                                order=str(render_kwargs.pop("order", "desc")),
                                tz=self.tz, **render_kwargs)
        warnings.extend(rendered.warnings)
        return rendered

    # -------------------------------------------------------------- 통계
    def stats(self) -> StatsReport:
        con = self._ro
        warnings: list[Warning] = list(self._init_warnings)
        notes = int(con.execute("SELECT COUNT(*) FROM notes").fetchone()[0])
        kinds = {kind: 0 for kind in KINDS}
        for kind, count in con.execute("SELECT kind, COUNT(*) FROM notes GROUP BY kind"):
            kinds[str(kind)] = int(count)
        sessions = int(con.execute(
            "SELECT COUNT(DISTINCT session_id) FROM notes WHERE session_id IS NOT NULL"
        ).fetchone()[0])
        first_ts = con.execute("SELECT MIN(ts) FROM notes").fetchone()[0]
        last_ts = con.execute("SELECT MAX(ts) FROM notes").fetchone()[0]
        audit = chainmod.audit(con)
        if not audit.ok:
            warnings.append(Warning(
                code="BM-W105",
                message=("chain is not intact (" + ", ".join(audit.violations)
                         + "); run `bridge-mem doctor`"),
                detail={"heads": audit.heads, "breaks": audit.breaks,
                        "backwards": audit.backwards}))
        gap = 0
        if notes > 1 and first_ts is not None and last_ts is not None:
            gap = int((int(last_ts) - int(first_ts)) / (notes - 1))
        vector_notes = int(con.execute(
            "SELECT COUNT(*) FROM notes WHERE vector_blob IS NOT NULL").fetchone()[0])
        vector_bytes = int(con.execute(
            "SELECT COALESCE(SUM(length(vector_blob)), 0) FROM notes").fetchone()[0])
        meta_dim_raw = read_meta(con).get("embedding_dim") or ""
        try:
            dim = int(meta_dim_raw) if meta_dim_raw else None
        except ValueError:
            dim = None
        with_detail = int(con.execute(
            "SELECT COUNT(*) FROM notes WHERE detail IS NOT NULL").fetchone()[0])
        detail_chars = int(con.execute(
            "SELECT COALESCE(SUM(length(detail)), 0) FROM notes").fetchone()[0])
        avg_summary = int(con.execute(
            "SELECT COALESCE(AVG(length(summary)), 0) FROM notes").fetchone()[0])
        duplicates = int(con.execute(
            "SELECT COUNT(*) FROM (SELECT content_hash FROM notes "
            "GROUP BY content_hash HAVING COUNT(*) > 1)").fetchone()[0])
        wal_path = self.path + "-wal"
        return StatsReport(
            db=self.path,
            bytes=os.path.getsize(self.path) if os.path.exists(self.path) else 0,
            bytes_wal=os.path.getsize(wal_path) if os.path.exists(wal_path) else 0,
            schema_version=meta_int(con, "schema_version", SCHEMA_VERSION) or SCHEMA_VERSION,
            fts=self.fts_enabled,
            tokenizer=(self.meta.get("fts_tokenizer") or None) if self.fts_enabled else None,
            notes=notes, kinds=kinds, sessions=sessions,
            first_ts=None if first_ts is None else int(first_ts),
            last_ts=None if last_ts is None else int(last_ts),
            chains={"heads": audit.heads, "longest": audit.max_depth + 1 if notes else 0,
                    "avg_gap_ms": gap, "ok": audit.ok, "breaks": audit.breaks,
                    "backwards": audit.backwards},
            vectors={"notes": vector_notes, "dim": dim,
                     "coverage": (vector_notes / notes) if notes else 0.0,
                     "bytes": vector_bytes},
            text={"avg_summary_chars": avg_summary, "with_detail": with_detail,
                  "detail_chars": detail_chars},
            duplicates={"content_hashes": duplicates},
            warnings=tuple(warnings),
        )


class _BatchAbort(Exception):
    pass


def _dedupe_warnings(items: Sequence[Warning]) -> list[Warning]:
    seen: set[tuple[str, str]] = set()
    out: list[Warning] = []
    for item in items:
        key = (item.code, item.message)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
