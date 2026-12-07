"""RRF 융합·원문 슬롯·연대순 정렬·규칙 계획(§4.10, §6.4~6.5)."""

from __future__ import annotations

from typing import Iterable, Literal, Mapping, Sequence

from .errors import InternalError, UsageError
from .models import Hit, Note, PinnedPlan, PinnedRule, RankedNote
from .text import collapse_ws


def rrf_score(ranks: Iterable[int], *, k: int) -> float:
    if k < 1:
        raise UsageError(message="rrf k must be >= 1", code="BM-U009")
    return round(sum(1.0 / (k + int(rank)) for rank in ranks), 12)


def fuse(channel_ranks: Mapping[str, Sequence[Hit]], *, k: int, limit: int,
         notes: Mapping[str, Note]) -> list[RankedNote]:
    if k < 1:
        raise UsageError(message="rrf k must be >= 1", code="BM-U009")
    if limit < 0:
        raise UsageError(message="limit must be >= 0", code="BM-U009")
    scored: dict[str, dict[str, object]] = {}
    for channel, hits in channel_ranks.items():
        for hit in hits:
            entry = scored.setdefault(
                hit.note_id, {"rrf": 0.0, "ranks": {}, "scores": {}})
            entry["rrf"] = float(entry["rrf"]) + 1.0 / (k + hit.rank)  # type: ignore[arg-type]
            ranks = entry["ranks"]
            scores = entry["scores"]
            ranks[channel] = hit.rank  # type: ignore[index]
            scores[channel] = hit.score  # type: ignore[index]
    for note_id in scored:
        if note_id not in notes:
            raise InternalError(message="channel returned an unknown note id",
                                code="BM-X001", detail={"id": note_id})

    def key(item: tuple[str, dict[str, object]]) -> tuple[float, int, int, str]:
        note_id, data = item
        ranks = data["ranks"]
        return (-round(float(data["rrf"]), 12),  # type: ignore[arg-type]
                min(ranks.values()),  # type: ignore[union-attr]
                -notes[note_id].ts,
                note_id)

    ordered = sorted(scored.items(), key=key)[:limit]
    return [
        RankedNote(
            note=notes[note_id],
            rrf=round(float(data["rrf"]), 12),  # type: ignore[arg-type]
            channel_ranks=dict(data["ranks"]),  # type: ignore[arg-type]
            channel_scores={ch: round(float(v), 9)
                            for ch, v in dict(data["scores"]).items()},  # type: ignore[arg-type]
        )
        for note_id, data in ordered
    ]


def select_raw_slots(ranked: Sequence[RankedNote], *, r: int,
                     notes: Mapping[str, Note]) -> tuple[str, ...]:
    if r <= 0:
        return ()
    has_cosine = any("cosine" in item.channel_ranks for item in ranked)
    if has_cosine:
        pool = sorted(
            ranked,
            key=lambda item: (item.channel_ranks.get("cosine", 1 << 30),
                              -notes[item.note.id].ts, item.note.id),
        )
    else:
        pool = list(ranked)
    chosen: list[str] = []
    for item in pool:
        if item.note.detail is None:
            continue
        chosen.append(item.note.id)
        if len(chosen) >= r:
            break
    return tuple(chosen)


def sort_selected(ranked: Sequence[RankedNote], *,
                  order: Literal["desc", "asc"]) -> list[RankedNote]:
    if order not in ("desc", "asc"):
        raise UsageError(message="order must be desc or asc", code="BM-U009")
    sign = -1 if order == "desc" else 1
    return sorted(ranked, key=lambda item: (sign * item.note.ts, sign * item.note.id))


def plan_rules(matched: Sequence[Note], recent: Sequence[Note], *,
               max_rules: int = 20) -> PinnedPlan:
    """정렬 → 텍스트 접기 → topic 접기 → 절단(m8)."""
    merged: dict[str, Note] = {}
    for note in list(recent) + list(matched):
        merged[note.id] = note
    ordered = sorted(merged.values(), key=lambda n: (-n.ts, n.id))

    kept: list[Note] = []
    duplicates = 0
    seen_text: dict[tuple[str, str], str] = {}
    for note in ordered:
        key = (note.rule_source, collapse_ws(note.summary).casefold())
        if key in seen_text:
            duplicates += 1
            continue
        seen_text[key] = note.id
        kept.append(note)

    superseded: list[str] = []
    topic_seen: dict[str, Note] = {}
    collapsed: list[Note] = []
    conflict_notes: list[Note] = []
    limit = max(0, int(max_rules))
    for note in kept:
        if note.rule_topic:
            first = topic_seen.get(note.rule_topic)
            if first is not None:
                superseded.append(note.id)
                # L-9: 같은 topic에서 출처가 다른 규칙(user vs imported)은
                # "상충"이다 — 최신 것만 남기지 않고 CONFLICT 블록에도 싣는다.
                # (붕괴 뒤에는 topic당 1건뿐이라 이 분기가 도달 불가였음)
                if first.rule_source != note.rule_source and len(conflict_notes) < limit:
                    conflict_notes.append(note)
                continue
            topic_seen[note.rule_topic] = note
        collapsed.append(note)

    user: list[PinnedRule] = []
    imported: list[PinnedRule] = []
    conflict: list[PinnedRule] = [PinnedRule(note=note, duplicates=1)
                                  for note in conflict_notes]
    truncated: list[str] = []
    for note in collapsed:
        if note.rule_source == "imported":
            if len(user) + len(imported) < limit:
                imported.append(PinnedRule(note=note, duplicates=1))
            else:
                truncated.append(note.id)
        else:
            if len(user) < limit:
                user.append(PinnedRule(note=note, duplicates=1))
            else:
                truncated.append(note.id)

    return PinnedPlan(user=tuple(user), imported=tuple(imported),
                      conflict=tuple(conflict), superseded=tuple(superseded),
                      truncated=tuple(truncated), duplicates=duplicates)
