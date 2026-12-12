"""드리프트 (§9): 기여 원본 해시·상태기계. exporter·parser를 import하지 않는다."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from . import text as text_mod
from .errors import InputError
from .models import (
    DriftEntry, DriftResult, DriftState, Policy, Surface, Target, TrackedUnit,
    UnitHash, UnitKind,
)

STATE_RANK = {
    DriftState.CHANGED: 0,
    DriftState.ORPHANED: 1,
    DriftState.STALE: 2,
    DriftState.UNTRACKED: 3,
    DriftState.TRACKED: 4,
}
KIND_RANK = {UnitKind.SKILL: 0, UnitKind.MEMORY: 1, UnitKind.CHANNEL: 2,
             UnitKind.RULEBLOCK: 3, UnitKind.SURFACE: 4}


def contributing_sources(surface: Surface, unit_kind: UnitKind, unit_key: str,
                         target: Target) -> tuple[tuple[str, str], ...]:
    if unit_kind is UnitKind.SKILL:
        doc = surface.skill(unit_key)
        return ((doc.doc.rel_path, doc.doc.sha256),)
    if unit_kind is UnitKind.MEMORY:
        return tuple((d.rel_path, d.sha256) for d in surface.memory_docs)
    if unit_kind is UnitKind.CHANNEL:
        channel = surface.channel(unit_key)
        duet_doc = surface.duet_doc
        pairs: list[tuple[str, str]] = []
        if duet_doc is not None:
            pairs.append((duet_doc.rel_path, duet_doc.sha256))
        for name in channel.skills:
            skill = surface.skill(name)
            pairs.append((skill.doc.rel_path, skill.doc.sha256))
        return tuple(pairs)
    if unit_kind is UnitKind.RULEBLOCK:
        return tuple((d.rel_path, d.sha256) for d in surface.ruleblock_docs)
    return ()


def _units_for_target(surface: Surface, target: Target) -> list[tuple[UnitKind, str, str]]:
    if target is Target.CLAUDE_AI:
        return [(UnitKind.SKILL, s.name, s.doc.rel_path) for s in surface.skills]
    if target is Target.DUET_CHANNEL:
        return [(UnitKind.CHANNEL, c.name, "duet.yaml") for c in surface.channels]
    return [(UnitKind.RULEBLOCK, "pickle-rules", "")]


def unit_hashes(surface: Surface, *, targets: Sequence[Target],
                policy: Policy) -> tuple[UnitHash, ...]:
    out: list[UnitHash] = []
    for target in targets:
        for kind, key, rel in _units_for_target(surface, target):
            try:
                pairs = contributing_sources(surface, kind, key, target)
            except InputError:  # pragma: no cover
                continue
            sources_hash = text_mod.hash_sources(pairs)
            body = ""
            if kind is UnitKind.SKILL:
                try:
                    body = text_mod.normalize_text(surface.skill(key).doc.text)
                except InputError:  # pragma: no cover
                    body = ""
            elif kind is UnitKind.CHANNEL:
                channel = surface.channel(key)
                body = "\n".join(channel.raw_rules) + (channel.output or "")
            else:
                body = "".join(d.text for d in surface.ruleblock_docs)
            out.append(UnitHash(unit_kind=kind, unit_key=key, target=target,
                                source_rel_path=rel or None,
                                sources_hash=sources_hash,
                                export_sha256=text_mod.sha256_hex(body) if body else "",
                                chars=len(body), lines=len(body.splitlines())))
    return tuple(out)


def state_for(*, tracked: TrackedUnit | None, current: UnitHash | None,
              now: int, max_age_days: int) -> DriftState:
    if tracked is None:
        return DriftState.UNTRACKED
    if current is None:
        return DriftState.ORPHANED
    if current.sources_hash != tracked.sources_hash:
        return DriftState.CHANGED
    age = int(now) - int(tracked.last_export_at)
    if age < 0:
        return DriftState.TRACKED
    if age > max_age_days * 86400:
        return DriftState.STALE
    return DriftState.TRACKED


def _age_days(now: int, last_export_at: int | None) -> int | None:
    if last_export_at is None:
        return None
    return max(0, (int(now) - int(last_export_at)) // 86400)


def sort_entries(entries: Sequence[DriftEntry]) -> tuple[DriftEntry, ...]:
    return tuple(sorted(entries, key=lambda e: (STATE_RANK.get(e.state, 9),
                                               KIND_RANK.get(e.unit_kind, 9),
                                               e.unit_key.casefold(),
                                               str(e.target))))


def exit_for_drift(counts: Mapping[str, int], *, fail_on: Sequence[DriftState]) -> int:
    for state in fail_on:
        if counts.get(str(state), 0) > 0:
            return 1
    return 0


def evaluate_drift(surface: Surface, tracked: Sequence[TrackedUnit], *, now: int,
                   policy: Policy, targets: Sequence[Target],
                   fail_on: Sequence[DriftState] = (DriftState.CHANGED,),
                   max_age_days: int | None = None) -> DriftResult:
    if max_age_days is None:
        max_age_days = int(policy.get("drift.max_age_days", 30))
    current = {(u.unit_kind, u.unit_key, u.target): u
               for u in unit_hashes(surface, targets=targets, policy=policy)}
    entries: list[DriftEntry] = []
    seen: set[tuple[UnitKind, str, Target]] = set()
    for item in tracked:
        key = (item.unit_kind, item.unit_key, item.target)
        cur = current.get(key)
        state = state_for(tracked=item, current=cur, now=now, max_age_days=max_age_days)
        changed_files: list[str] = []
        if cur is not None and state is DriftState.CHANGED:
            try:
                now_pairs = dict(contributing_sources(surface, item.unit_kind,
                                                      item.unit_key, item.target))
            except InputError:  # pragma: no cover
                now_pairs = {}
            changed_files = sorted(now_pairs)
        entries.append(DriftEntry(
            unit_kind=item.unit_kind, unit_key=item.unit_key, target=item.target,
            state=state, source_rel_path=(cur.source_rel_path if cur else
                                          item.source_rel_path),
            tracked_sha256=item.sources_hash,
            current_sha256=cur.sources_hash if cur else None,
            tracked_export_sha256=item.export_sha256,
            last_export_at=item.last_export_at,
            age_days=_age_days(now, item.last_export_at),
            export_id=item.export_id,
            detail={"changed_files": changed_files} if changed_files else {},
        ))
        seen.add(key)
    for key, cur in current.items():
        if key in seen:
            continue
        entries.append(DriftEntry(
            unit_kind=cur.unit_kind, unit_key=cur.unit_key, target=cur.target,
            state=DriftState.UNTRACKED, source_rel_path=cur.source_rel_path,
            tracked_sha256=None, current_sha256=cur.sources_hash,
            tracked_export_sha256=None, last_export_at=None, age_days=None,
            detail={},
        ))
    ordered = sort_entries(entries)
    counts: dict[str, int] = {str(s): 0 for s in DriftState}
    for entry in ordered:
        counts[str(entry.state)] = counts.get(str(entry.state), 0) + 1
    return DriftResult(entries=ordered, counts=counts,
                       exit_code=exit_for_drift(counts, fail_on=fail_on),
                       checked_at=int(now))


def counts_of(result: DriftResult) -> Mapping[str, int]:
    return result.counts
