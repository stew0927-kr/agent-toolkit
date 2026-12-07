"""FTS5 프로브·채널·LIKE 폴백·재색인(§4.7, §9)."""

from __future__ import annotations

import math
import re
import sqlite3
from typing import Any, Iterable, Sequence

from .models import Filters, FtsProbe, Hit
from .store import FTS_TABLE, FTS_TRIGGERS
from .text import build_match, like_pattern

FTS_COLUMNS = ("note_id", "summary", "detail", "source_ref")
BM25_WEIGHTS = (0.0, 1.0, 0.9, 0.4)
TOKENIZERS = ("unicode61 remove_diacritics 2", "unicode61", "porter", "trigram")

_LIKE_CLAUSE = "(n.summary LIKE ? ESCAPE '\\' OR n.detail LIKE ? ESCAPE '\\')"


def probe_fts5(con: sqlite3.Connection) -> FtsProbe:
    try:
        con.execute("CREATE VIRTUAL TABLE temp.bm_probe USING fts5(x)")
    except sqlite3.Error as exc:
        return FtsProbe(available=False, error=str(exc))
    try:
        con.execute("DROP TABLE temp.bm_probe")
    except sqlite3.Error:
        pass
    return FtsProbe(available=True, error=None)


def create_fts_objects(con: sqlite3.Connection, tokenizer: str) -> None:
    for stmt in FTS_TABLE:
        con.execute(stmt.replace("{tokenizer}", tokenizer))
    for stmt in FTS_TRIGGERS:
        con.execute(stmt)


def drop_fts_objects(con: sqlite3.Connection) -> None:
    for name in ("notes_ai", "notes_au", "notes_ad"):
        con.execute(f"DROP TRIGGER IF EXISTS {name}")
    con.execute("DROP TABLE IF EXISTS notes_fts")


def actual_tokenizer(con: sqlite3.Connection) -> str | None:
    row = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='notes_fts'"
    ).fetchone()
    if row is None or not row[0]:
        return None
    match = re.search(r"tokenize\s*=\s*'([^']*)'", str(row[0]))
    if not match:
        return None
    return match.group(1)


def count_rows(con: sqlite3.Connection) -> int:
    return int(con.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0])


def drift(con: sqlite3.Connection, *, deep: bool = False) -> tuple[int, int, int]:
    """(fts 행 수, notes 행 수, 매핑이 어긋난 노트 수). O(N) — 집합 차분(M-2).

    `note_id`는 UNINDEXED라 상관 서브쿼리(`f.note_id = n.id`)는 FTS 전체 스캔을
    노트마다 돌렸다. rowid↔note_id 쌍을 한 번만 읽어 사전으로 비교하면 두 표를
    각각 한 번씩만 읽는다. `deep`은 노트에 대응하지 않는 FTS 고아 행도 센다.
    """
    fts_rows = con.execute("SELECT rowid, note_id FROM notes_fts").fetchall()
    notes_rows = con.execute("SELECT rowid, id FROM notes").fetchall()
    fts_count = len(fts_rows)
    notes_count = len(notes_rows)
    fts_map = {int(row[0]): str(row[1]) for row in fts_rows}
    notes_map = {int(row[0]): str(row[1]) for row in notes_rows}
    missing = sum(1 for rowid, note_id in notes_map.items()
                  if fts_map.get(rowid) != note_id)
    if deep:
        missing += sum(1 for rowid in fts_map if rowid not in notes_map)
    return fts_count, notes_count, missing


def reindex(con: sqlite3.Connection) -> int:
    """독립 FTS 표의 올바른 복구 경로(§9.6). 'rebuild'는 삭제 행을 살리지 못한다."""
    con.execute("DELETE FROM notes_fts")
    con.execute(
        "INSERT INTO notes_fts(rowid, note_id, summary, detail, source_ref) "
        "SELECT rowid, id, summary, COALESCE(detail,''), COALESCE(source_ref,'') FROM notes"
    )
    return count_rows(con)


def _where(filters: Filters, *, alias: str = "n") -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if filters.kinds:
        placeholders = ",".join("?" for _ in filters.kinds)
        clauses.append(f"{alias}.kind IN ({placeholders})")
        params.extend(filters.kinds)
    if filters.session is not None:
        clauses.append(f"{alias}.session_id = ?")
        params.append(filters.session)
    if filters.since_ms is not None:
        clauses.append(f"{alias}.ts >= ?")
        params.append(filters.since_ms)
    if filters.until_ms is not None:
        clauses.append(f"{alias}.ts <= ?")
        params.append(filters.until_ms)
    return " AND ".join(clauses), params


def bm25_channel(con: sqlite3.Connection, match: str, *, limit: int,
                 filters: Filters) -> list[Hit]:
    where, params = _where(filters)
    sql = (
        "SELECT n.id, -bm25(notes_fts, 0.0, 1.0, 0.9, 0.4) AS score, n.ts "
        "FROM notes_fts f JOIN notes n ON n.id = f.note_id "
        "WHERE notes_fts MATCH ?"
    )
    if where:
        sql += " AND " + where
    sql += " ORDER BY score DESC, n.ts DESC, n.id ASC LIMIT ?"
    rows = con.execute(sql, [match, *params, limit]).fetchall()
    return [Hit(note_id=str(row[0]), rank=index + 1, score=float(row[1]))
            for index, row in enumerate(rows)]


def term_hit_counts(con: sqlite3.Connection, terms: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for term in terms:
        match = build_match([term])
        try:
            counts[term] = int(con.execute(
                "SELECT COUNT(*) FROM notes_fts WHERE notes_fts MATCH ?", (match,)
            ).fetchone()[0])
        except sqlite3.Error:
            counts[term] = 0
    return counts


def like_channel(con: sqlite3.Connection, terms: Sequence[str], *, limit: int,
                 filters: Filters, exclude_ids: Iterable[str] = ()) -> list[Hit]:
    clean = [term for term in terms if term]
    if not clean:
        return []
    where, params = _where(filters)
    suffix = (" AND " + where) if where else ""
    base = "SELECT COUNT(*) FROM notes n"
    if where:
        base += " WHERE " + where
    total = int(con.execute(base, params).fetchone()[0])
    if total == 0:
        return []
    excluded = set(exclude_ids)
    scores: dict[str, float] = {}
    timestamps: dict[str, int] = {}
    for term in clean:
        pattern = like_pattern(term)
        df = int(con.execute(
            f"SELECT COUNT(*) FROM notes n WHERE {_LIKE_CLAUSE}{suffix}",
            [pattern, pattern, *params],
        ).fetchone()[0])
        if df == 0:
            continue
        idf = math.log((total + 1) / (df + 1)) + 1.0
        rows = con.execute(
            f"SELECT n.id, n.ts FROM notes n WHERE {_LIKE_CLAUSE}{suffix} "
            "ORDER BY n.ts DESC, n.id ASC LIMIT ?",
            [pattern, pattern, *params, max(limit, total)],
        ).fetchall()
        for note_id, ts in rows:
            note_id = str(note_id)
            if note_id in excluded:
                continue
            scores[note_id] = scores.get(note_id, 0.0) + idf
            timestamps[note_id] = int(ts)
    ordered = sorted(scores.items(),
                     key=lambda kv: (-round(kv[1], 9), -timestamps[kv[0]], kv[0]))
    return [Hit(note_id=note_id, rank=index + 1, score=round(score, 9))
            for index, (note_id, score) in enumerate(ordered[:limit])]
