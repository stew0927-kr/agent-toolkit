"""모든 dataclass — 한 곳에만 둔다(M10, §4.13). errors·constants 밖에 import하지 않는다."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class Warning:
    code: str
    message: str
    detail: dict[str, Any] | None = None


@dataclass(frozen=True)
class NoteInput:
    summary: str
    detail: str | None = None
    kind: str = "observation"
    session_id: str | None = None
    ts: int | None = None
    source_ref: str | None = None
    vector: tuple[float, ...] | None = None
    rule_source: str = "user"
    rule_topic: str | None = None


@dataclass(frozen=True)
class PreparedNote:
    """검증·정규화를 마친 노트(트랜잭션 밖에서 만든다, §5.1)."""

    summary: str
    detail: str | None
    kind: str
    session_id: str | None
    ts: int
    source_ref: str | None
    vector: tuple[float, ...] | None
    rule_source: str
    rule_topic: str | None
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class Note:
    id: str
    prev_id: str | None
    session_id: str | None
    ts: int
    kind: str
    summary: str
    detail: str | None
    source_ref: str | None
    rule_source: str
    rule_topic: str | None
    vector_dim: int | None
    vector_norm: float | None
    content_hash: str
    created_at: int


@dataclass(frozen=True)
class Hit:
    note_id: str
    rank: int
    score: float


@dataclass(frozen=True)
class RankedNote:
    note: Note
    rrf: float
    channel_ranks: dict[str, int]
    channel_scores: dict[str, float]


@dataclass(frozen=True)
class PinnedRule:
    note: Note
    duplicates: int


@dataclass(frozen=True)
class PinnedPlan:
    user: tuple[PinnedRule, ...] = ()
    imported: tuple[PinnedRule, ...] = ()
    conflict: tuple[PinnedRule, ...] = ()
    superseded: tuple[str, ...] = ()
    truncated: tuple[str, ...] = ()
    duplicates: int = 0


@dataclass(frozen=True)
class AddResult:
    id: str
    created: bool
    kind: str
    prev_id: str | None
    content_hash: str
    chain_len: int
    dedupe_hit: bool
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class BatchResult:
    added: tuple[AddResult, ...]
    errors: tuple[dict[str, Any], ...]
    committed: bool


@dataclass(frozen=True)
class ChannelReport:
    bm25: str
    cosine: str
    like: str
    candidates: int
    scanned_vectors: int
    like_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderItem:
    note: Note
    role: Literal["selected", "context", "center"]
    distance: int
    raw: bool
    detail_chars: int = 0


@dataclass(frozen=True)
class RenderedBlock:
    note_id: str
    role: str
    raw: bool
    chars: int


@dataclass(frozen=True)
class RenderResult:
    text: str
    chars: int
    est_tokens: int
    budget_chars: int
    order: str
    blocks: tuple[RenderedBlock, ...]
    pinned: tuple[str, ...]
    pinned_imported: tuple[str, ...]
    selected: tuple[str, ...]
    context: tuple[str, ...]
    over_budget: bool
    over_budget_rules: bool
    over_budget_reason: str | None
    truncated_rules: tuple[str, ...]
    truncated_details: tuple[str, ...]
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class ChainEntry:
    note: Note
    distance: int


@dataclass(frozen=True)
class ChainWindow:
    center: Note
    before: tuple[Note, ...]          # 중심에서 가까운 것부터(-1, -2, …)
    after: tuple[Note, ...]           # 중심에서 가까운 것부터(+1, +2, …)
    entries: tuple[ChainEntry, ...]   # distance 오름차순(과거 → 중심 → 미래)


@dataclass(frozen=True)
class ChainAudit:
    heads: int
    forks: int
    breaks: int
    backwards: int
    cycles: int
    unreachable: int
    max_depth: int
    violations: tuple[str, ...]
    ok: bool


@dataclass(frozen=True)
class InitResult:
    path: str
    created: bool
    reason: str
    schema_version: int
    fingerprint: str
    fts_enabled: bool
    tokenizer: str | None
    backup_path: str | None = None


@dataclass(frozen=True)
class StatsReport:
    db: str
    bytes: int
    bytes_wal: int
    schema_version: int
    fts: bool
    tokenizer: str | None
    notes: int
    kinds: dict[str, int]
    sessions: int
    first_ts: int | None
    last_ts: int | None
    chains: dict[str, Any]
    vectors: dict[str, Any]
    text: dict[str, Any]
    duplicates: dict[str, int]
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class DoctorCheck:
    id: str
    title: str
    severity: str                     # pass | warn | fail | info | fixed
    detail: str
    fixable: bool


@dataclass(frozen=True)
class DoctorReport:
    ok: bool
    failed: int
    warned: int
    fixed: int
    checks: tuple[DoctorCheck, ...]
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class SearchResult:
    query: str
    terms: tuple[str, ...]
    order: str
    channels: ChannelReport
    ranked: tuple[RankedNote, ...]
    pinned: tuple[PinnedRule, ...]
    pinned_imported: tuple[PinnedRule, ...]
    selected: tuple[str, ...]
    context: tuple[str, ...]
    render: RenderResult | None
    warnings: tuple[Warning, ...] = ()


@dataclass(frozen=True)
class DbIdentity:
    state: str                        # missing | empty | ours | foreign | future | corrupt
    app_id: int
    user_version: int
    tables: int
    fingerprint: str | None
    fts_enabled: bool | None
    missing: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class FtsProbe:
    available: bool
    error: str | None = None


@dataclass(frozen=True)
class Filters:
    kinds: tuple[str, ...] | None = None
    session: str | None = None
    since_ms: int | None = None
    until_ms: int | None = None


@dataclass(frozen=True)
class SelftestCase:
    id: str
    title: str
    status: str
    ms: int
    detail: str = ""
