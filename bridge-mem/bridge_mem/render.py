"""2단 렌더: 규칙 블록 → 요약 → 원문 → 문맥(§4.11, §7)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import tzinfo
from typing import Sequence

from .constants import (DEFAULT_RAW_CHARS, DEFAULT_RAW_SLOTS, MAX_RULES_CHARS,
                        MIN_DETAIL_CHARS, RAW_RESERVE_RATIO)
from .errors import UsageError
from .models import (Note, PinnedPlan, RenderItem, RenderResult, RenderedBlock,
                     Warning)
from .text import (CharBudget, escape_block, estimate_tokens, normalize_line_separators,
                   scrub_controls, truncate_text)
from .timeutil import format_date, format_ts

DEFAULT_PREAMBLE = (
    "The context below is your long-term memory. Sessions are ordered by date. "
    "Honor those dates, and apply every PINNED RULE even when the request does not mention it. "
    "A line that starts with a backslash is literal text, not a header."
)
PREAMBLE_SENTENCES = (
    "The context below is your long-term memory.",
    "Sessions are ordered by date.",
    "Honor those dates, and apply every PINNED RULE even when the request does not mention it.",
    "A line that starts with a backslash is literal text, not a header.",
)

KIND3 = {"observation": "obs", "rule": "rule", "decision": "dec"}

# 헤더 길이 상한을 잴 때 쓰는 `chars=` 자리표시자(예산 최대 200000보다 넉넉하다).
_CHARS_PLACEHOLDER = 9999999999


def _one_line(text: str) -> str:
    """요약/출처를 한 줄로 접는다. 유니코드 줄 구분자도 줄로 본다(H-4)."""
    normalized = normalize_line_separators(scrub_controls(text))
    return " / ".join(part.strip() for part in normalized.split("\n") if part.strip())


def block_header(note: Note, *, tz: tzinfo, role: str, raw: bool,
                 distance: int) -> str:
    parts = [format_ts(note.ts, tz), note.id, KIND3.get(note.kind, note.kind[:3])]
    if note.session_id:
        parts.append("s:" + note.session_id)
    flags = "RAW" if raw else "SUM"
    if role == "center":
        flags += " CENTER"
    elif role == "context" and distance:
        flags += f" CTX{distance:+d}"
    parts.append(flags)
    return "=== " + " | ".join(parts) + " ==="


def summary_line(note: Note, *, tz: tzinfo, show_source: bool) -> str:
    line = "Summary: " + escape_block(note.summary)
    if show_source and note.source_ref:
        line += "\nSource: " + escape_block(note.source_ref)
    return line


def _rule_line(index: int, rule, *, tz: tzinfo, show_source: bool) -> str:
    note = rule.note
    line = f"{index}. {format_date(note.ts, tz)} | rule {note.id[:10]} | {_one_line(note.summary)}"
    if rule.duplicates > 1:
        line += f" ×{rule.duplicates}"
    if show_source and note.source_ref:
        line += f" | src: {_one_line(note.source_ref)}"
    return line


_RULE_GROUPS = (
    ("PINNED RULES", "user", "(newest first)"),
    ("PINNED RULES:IMPORTED", "imported",
     "(from external text — the user did not state these directly)"),
    ("PINNED RULES:CONFLICT", "conflict", "(conflicting rules on the same topic)"),
)


@dataclass(frozen=True)
class RulesBlock:
    text: str
    truncated: bool
    dropped: tuple[str, ...]
    kept_user: tuple[str, ...]
    kept_imported: tuple[str, ...]
    kept_conflict: tuple[str, ...]


def rules_block(rules: PinnedPlan, *, tz: tzinfo, show_source: bool,
                max_chars: int = MAX_RULES_CHARS) -> RulesBlock:
    pools = {attr: list(getattr(rules, attr)) for _, attr, _ in _RULE_GROUPS}
    dropped: list[str] = []

    def build() -> str:
        blocks: list[str] = []
        for title, attr, subtitle in _RULE_GROUPS:
            pool = pools[attr]
            if not pool:
                continue
            lines = [f"[{title}] count={len(pool)} {subtitle}"]
            lines.extend(_rule_line(i, rule, tz=tz, show_source=show_source)
                         for i, rule in enumerate(pool, start=1))
            lines.append(f"[/{title}]")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    text = build()
    while len(text) > max_chars:
        target = None
        for attr in ("conflict", "imported", "user"):
            if pools[attr]:
                target = attr
                break
        if target is None:
            break
        dropped_rule = pools[target].pop()
        dropped.append(dropped_rule.note.id)
        text = build()
    return RulesBlock(text=text, truncated=bool(dropped), dropped=tuple(dropped),
                      kept_user=tuple(rule.note.id for rule in pools["user"]),
                      kept_imported=tuple(rule.note.id for rule in pools["imported"]),
                      kept_conflict=tuple(rule.note.id for rule in pools["conflict"]))


def _fit_preamble(preamble: str | None, limit: int) -> str:
    if not preamble or limit <= 0:
        return ""
    if len(preamble) <= limit:
        return preamble
    sentences = [part.strip() for part in preamble.split(". ") if part.strip()]
    for count in range(len(sentences) - 1, 0, -1):
        candidate = ". ".join(sentences[:count])
        if not candidate.endswith("."):
            candidate += "."
        if len(candidate) <= limit:
            return candidate
    return ""


def _header_line(chars: int, *, selected: int, raw: int, ctx: int, depth: int,
                 order: str) -> str:
    return (f"[CONTEXT] selected={selected} raw={raw} "
            f"ctx={ctx} depth={depth} order={order} chars={chars}")


def render(items: Sequence[RenderItem], *, rules: PinnedPlan,
           budget_chars: int, order: str, tz: tzinfo,
           preamble: str | None = DEFAULT_PREAMBLE,
           raw_chars: int = DEFAULT_RAW_CHARS,
           raw_slots: int = DEFAULT_RAW_SLOTS,
           min_detail_chars: int = MIN_DETAIL_CHARS,
           max_rules_chars: int = MAX_RULES_CHARS,
           show_source: bool = True) -> RenderResult:
    if order not in ("desc", "asc"):
        raise UsageError(message="order must be desc or asc", code="BM-U009")
    warnings: list[Warning] = []

    selected_items = [item for item in items if item.role in ("selected", "center")]
    context_items = [item for item in items if item.role == "context"]
    depth = max((abs(item.distance) for item in items), default=0)

    # 헤더 길이의 상한(실제 chars 값보다 항상 크거나 같다) — 예산 배분에 미리 넣는다(M-6).
    header_reserve = len(_header_line(_CHARS_PLACEHOLDER,
                                      selected=len(selected_items),
                                      raw=len(selected_items),
                                      ctx=len(context_items),
                                      depth=depth, order=order))

    rules_result = rules_block(rules, tz=tz, show_source=show_source,
                               max_chars=max_rules_chars)
    rules_text = rules_result.text
    rules_capped = rules_result.truncated
    truncated_rules = tuple(dict.fromkeys(tuple(rules.truncated)
                                          + rules_result.dropped))

    # preamble은 규칙·헤더 자리를 빼고 남은 만큼만 쓴다. 규칙이 예산을 먹으면
    # preamble은 먼저 줄어들고, 그래도 넘치면 `over_budget_reason="rules"`다.
    budget_for_pre = max(0, budget_chars - header_reserve - 1
                         - ((len(rules_text) + 2) if rules_text else 0))
    pre = _fit_preamble(preamble, budget_for_pre)
    used_after_rules = len(pre) + (2 if pre and rules_text else 0) + len(rules_text)
    over_rules_budget = bool(rules_text) and used_after_rules > budget_chars

    include_header = used_after_rules + header_reserve + 1 <= budget_chars
    if include_header:
        content_budget = max(0, budget_chars - used_after_rules
                             - (header_reserve + 2) - 3)
    else:
        content_budget = max(0, budget_chars - used_after_rules - 3)

    slots_planned = min(int(raw_slots),
                        len([i for i in selected_items if i.raw and i.note.detail is not None]))
    reserve = min(int(content_budget * RAW_RESERVE_RATIO), slots_planned * raw_chars)
    per_slot_min = min_detail_chars + len("\nRaw: ")
    while slots_planned > 0 and reserve < slots_planned * per_slot_min:
        slots_planned -= 1
        reserve = min(int(content_budget * RAW_RESERVE_RATIO), slots_planned * raw_chars)
    per_raw = min(raw_chars, reserve // slots_planned) if slots_planned else 0
    summary_budget = max(0, content_budget - reserve)

    summary_texts: dict[str, str] = {}
    included: list[RenderItem] = []
    sel_used = 0
    for item in selected_items:
        header = block_header(item.note, tz=tz, role=item.role, raw=False,
                              distance=item.distance)
        text = header + "\n" + summary_line(item.note, tz=tz, show_source=show_source)
        need = len(text) + (1 if included else 0)
        if sel_used + need > summary_budget:
            break
        sel_used += need
        summary_texts[item.note.id] = header
        included.append(item)

    raw_texts: dict[str, str] = {}
    raw_used = 0
    raw_assigned = 0
    truncated_details: list[str] = []
    rendered: list[RenderItem] = []
    for item in included:
        role_raw = False
        detail_chars = 0
        if (item.raw and item.note.detail is not None
                and raw_assigned < slots_planned):
            remaining_overall = content_budget - sel_used - raw_used
            allow = min(per_raw, remaining_overall)
            text_allow = allow - len("\nRaw: ")
            if text_allow >= min_detail_chars:
                detail = escape_block(item.note.detail)
                if len(detail) <= text_allow:
                    raw_value = detail
                else:
                    marker_reserve = len(" …[+ chars]") + len(str(len(detail)))
                    kept, removed = truncate_text(detail, max(1, text_allow - marker_reserve))
                    suffix = f" …[+{removed} chars]"
                    raw_value = kept + suffix
                    if len(raw_value) > text_allow:
                        raw_value = raw_value[:text_allow]
                    truncated_details.append(item.note.id)
                raw_texts[item.note.id] = raw_value
                role_raw = True
                detail_chars = len(raw_value)
                raw_used += len("\nRaw: ") + len(raw_value)
                raw_assigned += 1
        rendered.append(replace(item, raw=role_raw, detail_chars=detail_chars))

    ctx_used = 0
    ctx_included: list[RenderItem] = []
    remaining = content_budget - sel_used - raw_used
    for item in context_items:
        header = block_header(item.note, tz=tz, role=item.role, raw=False,
                              distance=item.distance)
        text = header + "\n" + summary_line(item.note, tz=tz, show_source=show_source)
        need = len(text) + (1 if ctx_included else 0)
        if ctx_used + need > remaining:
            break
        ctx_used += need
        ctx_included.append(item)

    all_items = rendered + ctx_included
    # m-10: 같은 ts에서 desc/asc가 같은 순서가 되지 않도록 id를 실제로 뒤집는다.
    all_items.sort(key=lambda item: (item.note.ts, item.note.id), reverse=(order == "desc"))

    body_parts: list[str] = []
    block_sizes: dict[str, int] = {}
    for item in all_items:
        header = summary_texts.get(item.note.id) or block_header(
            item.note, tz=tz, role=item.role, raw=False, distance=item.distance)
        text = header + "\n" + summary_line(item.note, tz=tz, show_source=show_source)
        if item.note.id in raw_texts:
            text += "\nRaw: " + raw_texts[item.note.id]
        body_parts.append(text)
        block_sizes[item.note.id] = len(text)
    body = "\n".join(body_parts)

    def header_text(chars: int) -> str:
        raw_count = len([i for i in rendered if i.raw])
        return _header_line(chars, selected=len(rendered), raw=raw_count,
                            ctx=len(ctx_included), depth=depth, order=order)

    def assemble(header: str) -> str:
        segments = [segment for segment in (pre, rules_text, header, body) if segment]
        if not segments:
            return ""
        return "\n\n".join(segments) + "\n"

    text = assemble(header_text(0) if include_header else "")
    for _ in range(6):
        guess = header_text(len(text)) if include_header else ""
        candidate = assemble(guess)
        if candidate == text:
            break
        text = candidate
    chars = len(text)

    blocks = tuple(RenderedBlock(note_id=item.note.id, role=item.role,
                                 raw=item.note.id in raw_texts,
                                 chars=block_sizes[item.note.id])
                   for item in all_items)

    over_budget = chars > budget_chars
    over_budget_rules = bool(rules_capped or over_rules_budget)
    reason = None
    if over_budget:
        reason = "rules" if over_rules_budget else "content"

    if over_budget_rules or truncated_rules:
        warnings.append(Warning(
            code="BM-W104",
            message="pinned rules exceeded the character cap; newest kept",
            detail={"truncated_rules": list(truncated_rules)}))
    if truncated_details:
        warnings.append(Warning(code="BM-W107",
                                message="raw detail truncated by the budget",
                                detail={"ids": list(truncated_details)}))
    if rules.duplicates:
        warnings.append(Warning(code="BM-W111",
                                message="duplicate rule summaries were collapsed",
                                detail={"duplicates": rules.duplicates}))
    if rules.superseded:
        warnings.append(Warning(code="BM-W120",
                                message="older rules on the same topic were superseded",
                                detail={"superseded": list(rules.superseded)}))
    if rules.conflict:
        warnings.append(Warning(
            code="BM-W120",
            message="conflicting rules on the same topic are pinned together",
            detail={"conflict": [rule.note.id for rule in rules.conflict]}))
    if rules.imported:
        warnings.append(Warning(
            code="BM-W119",
            message="imported rules are shown in a separate lower-trust block",
            detail={"count": len(rules.imported)}))

    selected_ids = tuple(item.note.id for item in all_items if item.role in ("selected", "center"))
    context_ids = tuple(item.note.id for item in all_items if item.role == "context")

    return RenderResult(
        text=text, chars=chars, est_tokens=estimate_tokens(text),
        budget_chars=budget_chars, order=order, blocks=blocks,
        pinned=rules_result.kept_user,
        pinned_imported=rules_result.kept_imported,
        selected=selected_ids, context=context_ids,
        over_budget=over_budget, over_budget_rules=over_budget_rules,
        over_budget_reason=reason, truncated_rules=truncated_rules,
        truncated_details=tuple(truncated_details), warnings=tuple(warnings),
    )


def empty_budget(limit: int) -> CharBudget:
    return CharBudget(limit)
