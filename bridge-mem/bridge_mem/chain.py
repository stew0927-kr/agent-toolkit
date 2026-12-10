"""체인: 꼬리·앞/뒤 창·확장·감사(§4.9, §11.4)."""

from __future__ import annotations

import sqlite3
from typing import Sequence

from .errors import IntegrityFailure, NotFoundError
from .models import ChainAudit, ChainEntry, ChainWindow, Note

NOTE_COLUMNS = ("id", "prev_id", "session_id", "ts", "kind", "summary", "detail",
                "source_ref", "rule_source", "rule_topic", "vector_dim",
                "vector_norm", "content_hash", "created_at")

_SELECT = "SELECT " + ", ".join(NOTE_COLUMNS) + " FROM notes"


def _norm_or_none(value: object) -> float | None:
    """저장된 vector_norm을 읽는다. 손상된 값(비수치·NaN)은 None으로 두어 읽기를 막지 않는다."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _row_to_note(row: Sequence[object]) -> Note:
    return Note(
        id=str(row[0]),
        prev_id=None if row[1] is None else str(row[1]),
        session_id=None if row[2] is None else str(row[2]),
        ts=int(row[3]),
        kind=str(row[4]),
        summary=str(row[5]),
        detail=None if row[6] is None else str(row[6]),
        source_ref=None if row[7] is None else str(row[7]),
        rule_source=str(row[8]),
        rule_topic=None if row[9] is None else str(row[9]),
        vector_dim=None if row[10] is None else int(row[10]),
        vector_norm=_norm_or_none(row[11]),
        content_hash=str(row[12]),
        created_at=int(row[13]),
    )


def load_notes(con: sqlite3.Connection, ids: Sequence[str]) -> dict[str, Note]:
    wanted = [str(i) for i in ids]
    if not wanted:
        return {}
    placeholders = ",".join("?" for _ in wanted)
    rows = con.execute(f"{_SELECT} WHERE id IN ({placeholders})", wanted).fetchall()
    found = {str(row[0]): _row_to_note(row) for row in rows}
    return {note_id: found[note_id] for note_id in wanted if note_id in found}


def prev_window(con: sqlite3.Connection, note_id: str, *, depth: int) -> list[str]:
    if depth <= 0:
        return []
    rows = con.execute(
        """
        WITH RECURSIVE back(start, id, prev_id, depth) AS (
          SELECT n.id, n.id, n.prev_id, 0 FROM notes n WHERE n.id = ?
          UNION ALL
          SELECT b.start, p.id, p.prev_id, b.depth + 1
          FROM back b JOIN notes p ON p.id = b.prev_id
          WHERE b.depth < ?
        )
        SELECT id, depth FROM back WHERE depth > 0 ORDER BY depth
        """,
        (note_id, depth),
    ).fetchall()
    return [str(row[0]) for row in rows]


def next_window(con: sqlite3.Connection, note_id: str, *, depth: int) -> list[str]:
    if depth <= 0:
        return []
    rows = con.execute(
        """
        WITH RECURSIVE fwd(start, id, depth) AS (
          SELECT n.id, n.id, 0 FROM notes n WHERE n.id = ?
          UNION ALL
          SELECT f.start, c.id, f.depth + 1
          FROM fwd f JOIN notes c ON c.prev_id = f.id
          WHERE f.depth < ?
        )
        SELECT id, depth FROM fwd WHERE depth > 0 ORDER BY depth
        """,
        (note_id, depth),
    ).fetchall()
    return [str(row[0]) for row in rows]


def expand(con: sqlite3.Connection, note_ids: Sequence[str], *,
           depth: int) -> dict[str, ChainEntry]:
    if depth <= 0:
        return {}
    found = load_notes(con, note_ids)
    result: dict[str, ChainEntry] = {}
    for note_id in note_ids:
        if note_id not in found:
            raise NotFoundError(message="note not found", code="BM-E201",
                                detail={"id": note_id})
    for note_id, note in found.items():
        pairs: list[tuple[int, Note]] = [(0, note)]
        for distance, other in enumerate(prev_window(con, note_id, depth=depth), start=1):
            other_note = load_notes(con, [other]).get(other)
            if other_note is not None:
                pairs.append((-distance, other_note))
        for distance, other in enumerate(next_window(con, note_id, depth=depth), start=1):
            other_note = load_notes(con, [other]).get(other)
            if other_note is not None:
                pairs.append((distance, other_note))
        for distance, other_note in pairs:
            existing = result.get(other_note.id)
            if existing is None or abs(distance) < abs(existing.distance):
                result[other_note.id] = ChainEntry(note=other_note, distance=distance)
    return result


def window(con: sqlite3.Connection, note_id: str, *, before: int,
           after: int) -> ChainWindow:
    center = load_notes(con, [note_id]).get(note_id)
    if center is None:
        raise NotFoundError(message="note not found", code="BM-E201",
                            detail={"id": note_id})
    back_ids = prev_window(con, note_id, depth=before)
    fwd_ids = next_window(con, note_id, depth=after)
    back_notes = load_notes(con, back_ids)
    fwd_notes = load_notes(con, fwd_ids)
    before_notes = tuple(back_notes[i] for i in back_ids if i in back_notes)
    after_notes = tuple(fwd_notes[i] for i in fwd_ids if i in fwd_notes)
    entries: list[ChainEntry] = [ChainEntry(note=n, distance=-(index + 1))
                                 for index, n in enumerate(before_notes)]
    entries = list(reversed(entries))
    entries.append(ChainEntry(note=center, distance=0))
    entries.extend(ChainEntry(note=n, distance=index + 1)
                   for index, n in enumerate(after_notes))
    return ChainWindow(center=center, before=before_notes, after=after_notes,
                       entries=tuple(entries))


def audit(con: sqlite3.Connection) -> ChainAudit:
    forks = int(con.execute(
        "SELECT COUNT(*) FROM (SELECT prev_id FROM notes WHERE prev_id IS NOT NULL "
        "GROUP BY prev_id HAVING COUNT(*) > 1)"
    ).fetchone()[0])
    backwards = int(con.execute(
        "SELECT COUNT(*) FROM notes WHERE prev_id IS NOT NULL AND prev_id >= id"
    ).fetchone()[0])
    breaks = int(con.execute(
        "SELECT COUNT(*) FROM notes n WHERE n.prev_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM notes p WHERE p.id = n.prev_id)"
    ).fetchone()[0])
    row = con.execute(
        """
        WITH RECURSIVE n(total) AS (SELECT COUNT(*) FROM notes),
        walk(id, depth) AS (
          SELECT id, 0 FROM notes WHERE prev_id IS NULL
          UNION ALL
          SELECT c.id, w.depth + 1
          FROM walk w JOIN notes c ON c.prev_id = w.id, n
          WHERE w.depth < n.total
        )
        SELECT (SELECT COUNT(*) FROM notes) AS N,
               (SELECT COUNT(*) FROM notes WHERE prev_id IS NULL) AS heads,
               (SELECT COUNT(*) FROM walk) AS visited,
               COALESCE((SELECT MAX(depth) FROM walk), 0) AS max_depth
        """
    ).fetchone()
    total, heads, visited, max_depth = (int(row[0]), int(row[1]), int(row[2]), int(row[3]))
    unreachable = max(0, total - visited)
    violations: list[str] = []
    if heads > 1:
        violations.append("multi_head")
    if forks:
        violations.append("fork")
    if breaks:
        violations.append("broken_link")
    if backwards:
        violations.append("backwards")
    if unreachable:
        violations.append("cycle")
    ok = (forks == 0 and breaks == 0 and backwards == 0 and unreachable == 0
          and (total == 0 or (heads == 1 and max_depth < total)))
    return ChainAudit(heads=heads, forks=forks, breaks=breaks, backwards=backwards,
                      cycles=unreachable, unreachable=unreachable,
                      max_depth=max_depth, violations=tuple(violations), ok=ok)


def require_healthy(con: sqlite3.Connection) -> ChainAudit:
    report = audit(con)
    if not report.ok:
        raise IntegrityFailure(
            message="chain invariant violated: " + ", ".join(report.violations),
            code="BM-I601", detail={"violations": list(report.violations)},
            hint="run `bridge-mem doctor`",
        )
    return report


def head_count(con: sqlite3.Connection, *, limit: int = 2) -> int:
    """머리(prev_id IS NULL) 개수를 `limit`까지만 센다 — 쓰기 경로용 경량 검사.

    중간에 멈추므로 건강한 체인에서는 노트 수에 비례하는 비용만 든다(H-6).
    """
    row = con.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM notes WHERE prev_id IS NULL LIMIT ?)",
        (int(limit),)).fetchone()
    return int(row[0])


def require_single_head(con: sqlite3.Connection) -> None:
    """쓰기 전 경량 무결성 검사: 머리가 2개 이상이면 BM-I601로 거절한다(H-6)."""
    heads = head_count(con)
    if heads > 1:
        raise IntegrityFailure(
            message="chain has multiple heads; refusing to append",
            code="BM-I601", detail={"heads": heads},
            hint="run `bridge-mem doctor`; fix the chain before adding notes")
