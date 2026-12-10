"""판정 8단: 근거·소실·반전·모순·병합·형태·루프 + Report 조립.

`ledger`를 import하지 않는다. 루프에 필요한 수치는 호출자가 `LoopContext`로 넘긴다.
"""
from __future__ import annotations

import difflib
import hashlib
import math
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping, Sequence

from .extractor import (
    build_ngrams, content_token_count, core_tokens, count_hedge_suspects,
    estimate_tokens, extract_prohibitions, extract_terms, load_stopwords,
    resolve_tokens,
    make_finding_id, normalize, normalized_key, parse_slots, sentence_split,
)
from .models import (
    CheckInput, CheckOptions, Evidence, Finding, Flip, InputError, LoopContext,
    Metas, OverrideRequest, Policy, Polarity, Prohibition, Report, Severity,
    Slot, SlotBlock, SummaryLine, SummaryMeta, Term, TermIndex, TermKind, TermRef,
    UsageError,
    Verdict, SLOT_ORDER, canonical_json, sha256_text,
)
from .rules import CATALOG, load_stopwords as _load_stopwords

# --------------------------------------------------------------------------
# 작은 헬퍼
# --------------------------------------------------------------------------
_SEV_ORDER = {Severity.INFO: 0, Severity.WARN: 1, Severity.BLOCK: 2}
_LOSS_RULE = {
    TermKind.MONEY: "C005", TermKind.NUMBER: "C006", TermKind.DATE: "C007",
    TermKind.PATH: "C008", TermKind.URL: "C009", TermKind.COMMAND: "C010",
    TermKind.ID: "C011",
}
_NEXT_VERBS = ("구현", "확인", "작성", "전송", "실행", "배포", "수정", "테스트", "리뷰",
               "제출", "정리", "측정", "추가", "삭제", "검토", "실시", "완료", "고치",
               "implement", "check", "write", "send", "run", "deploy", "fix", "test",
               "review", "submit", "add", "remove", "verify")


class _Collect:
    """finding을 finding_id로 모은다(중복은 detail이 긴 쪽 유지)."""

    def __init__(self) -> None:
        self.items: dict[str, Finding] = {}
        self.order: list[str] = []

    def add(self, code: str, severity: Severity, *, sub_code: str = "",
            slot: Slot | None = None, line_no: int | None = None,
            term: Any = None, detail: str = "", evidence_ref: str = "",
            policy_key: str = "", term_kind: TermKind | None = None,
            term_value: str | None = None) -> Finding:
        if term is not None:
            term_kind = getattr(term, "kind", term_kind)
            term_value = getattr(term, "value", term_value)
        fid = make_finding_id(code, sub_code, slot, line_no,
                              (term_kind, term_value) if term_kind else None)
        existing = self.items.get(fid)
        if existing is not None:
            if len(detail) > len(existing.detail):
                self.items[fid] = replace(existing, detail=detail)
            return self.items[fid]
        finding = Finding(finding_id=fid, code=code, severity=severity,
                          sub_code=sub_code, slot=slot, line_no=line_no,
                          term_kind=term_kind, term_value=term_value,
                          detail=detail, evidence_ref=evidence_ref,
                          policy_key=policy_key,
                          effective_severity=severity)
        self.items[fid] = finding
        self.order.append(fid)
        return finding

    def all(self) -> list[Finding]:
        return [self.items[i] for i in self.order]


def _base_severity(policy: Policy, code: str, options: CheckOptions) -> Severity:
    sev = policy.severity(code)
    if options.strict and code in policy.strict_escalate:
        return Severity.BLOCK
    return sev


def _jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _clamp(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(1.0, float(value)))


# --------------------------------------------------------------------------
# 구조 (C001~C004)
# --------------------------------------------------------------------------
def check_structure(slots: Sequence[SlotBlock], policy: Policy,
                    options: CheckOptions, warnings: Sequence[str] = ()
                    ) -> tuple[list[Finding], tuple[Slot, ...], tuple[Slot, ...],
                               tuple[Slot, ...], bool]:
    col = _Collect()
    required = policy.slots.required
    present = [b for b in slots if b.header_line is not None or b.lines]
    found = tuple(b.slot for b in slots if b.header_line is not None)
    missing = tuple(s for s in required if s not in found)
    for slot in missing:
        sev = _base_severity(policy, "C001", options)
        col.add("C001", sev, sub_code="slot", slot=slot,
                detail=f"필수 슬롯 {slot.value}이(가) 요약에 없습니다",
                policy_key="slots.required")

    empty: list[Slot] = []
    for block in slots:
        if block.header_line is None:
            continue
        if block.lines:
            continue
        empty.append(block.slot)
        required_non_empty = block.slot in policy.slots.required_non_empty
        sev = _base_severity(policy, "C002", options)
        if not required_non_empty:
            sev = Severity.WARN if sev is Severity.BLOCK else sev
        col.add("C002", sev, sub_code="required" if required_non_empty else "optional",
                slot=block.slot,
                detail=f"슬롯 {block.slot.value}의 항목이 없습니다",
                policy_key="slots.required_non_empty")

    order_ok = True
    if policy.slots.strict_order:
        ordered = sorted(present, key=lambda b: (b.header_line or 0, b.slot.index))
        indices = [b.slot.index for b in ordered]
        order_ok = indices == sorted(indices)
        if not order_ok:
            sev = _base_severity(policy, "C003", options)
            col.add("C003", sev, sub_code="order",
                    detail="슬롯 순서가 " + " → ".join(b.slot.value for b in ordered)
                           + " 입니다",
                    policy_key="slots.strict_order")

    for block in slots:
        seen: dict[str, SummaryLine] = {}
        for line in block.lines:
            if line.normalized in seen:
                sev = _base_severity(policy, "C004", options)
                col.add("C004", sev, sub_code="duplicate", slot=block.slot,
                        line_no=line.line_no,
                        detail=f"슬롯 {block.slot.value}에 같은 줄이 반복됩니다"
                               f"(첫 줄 {seen[line.normalized].line_no})",
                        policy_key="slots.max_lines_per_slot")
            else:
                seen[line.normalized] = line
    for warning in warnings:
        if warning.startswith("C004_overflow:"):
            slot_name = warning.split(":", 1)[1]
            sev = _base_severity(policy, "C004", options)
            col.add("C004", sev, sub_code="overflow", slot=Slot(slot_name),
                    detail=f"슬롯 {slot_name}의 줄이 상한을 넘어 잘렸습니다",
                    policy_key="slots.max_lines_per_slot")
    return col.all(), found, missing, tuple(empty), order_ok


# --------------------------------------------------------------------------
# 근거 (C017/C019/C015/C016)
# --------------------------------------------------------------------------
def _best_ngram(line_norm: str, source: Any, policy: Any
                ) -> tuple[float, str]:
    best, kind = -1.0, "-"
    kinds_cfg = tuple(getattr(policy, "ngram_kinds", ("char", "syll", "word")))
    if "char" in kinds_cfg:
        cov = source.coverage(line_norm)
        if cov > best:
            best, kind = cov, "char"
    if "syll" in kinds_cfg:
        cov = source.korean_coverage(line_norm)
        if cov > best:
            best, kind = cov, "syll"
    if "word" in kinds_cfg:
        cov = source.word_coverage(line_norm, _load_stopwords())
        if cov > best:
            best, kind = cov, "word"
    return best, kind


def _threshold_for(kind: str, policy: Any) -> float:
    if kind == "char":
        return float(getattr(policy, "min_ngram_coverage", 0.34))
    if kind == "syll":
        return float(getattr(policy, "min_syllable_coverage", 0.50))
    if kind == "word":
        return float(getattr(policy, "min_word_coverage", 0.55))
    return 2.0


def evidence_of(line: SummaryLine, source_norm: str, source: Any,
                src_terms: TermIndex, policy: Any, stopwords: frozenset[str]
                ) -> tuple[Evidence, str | None, float, str]:
    tokens = content_token_count(line.normalized, stopwords)
    if tokens >= int(getattr(policy, "min_content_tokens", 3)):
        min_quote = int(getattr(policy, "min_quote_chars", 4))
        for quote in line.quotes:
            q = normalize(quote)
            if len(q) >= min_quote and q and q in source_norm:
                return Evidence.QUOTED, "source@quote", 1.0, "-"
        cov, kind = _best_ngram(line.normalized, source, policy)
        if cov >= _threshold_for(kind, policy):
            return Evidence.NGRAM, f"source@{kind}", cov, kind
        matched = [t for t in line.terms if src_terms.has(t.kind, t.value)]
        if matched:
            ident = source.matched_identifiers(line.normalized)
            if cov >= float(getattr(policy, "term_min_coverage", 0.15)) or \
                    ident >= int(getattr(policy, "min_identifiers", 2)):
                first = matched[0]
                return (Evidence.TERM, f"source@term:{first.kind.value}:{first.value}",
                        cov if cov > 0 else 0.0, kind)
    exempt = tuple(getattr(policy, "slots_exempt_ngram", ()))
    if line.slot in exempt:
        return Evidence.EXEMPT, None, -1.0, "-"
    return Evidence.NONE, None, -1.0, "-"


def check_quotes(slots: Sequence[SlotBlock], source_norm: str, policy: Policy,
                 options: CheckOptions, *, source_truncated: bool = False
                 ) -> list[Finding]:
    col = _Collect()
    min_q = policy.evidence.min_quote_chars
    max_q = policy.limits.max_quote_chars
    for block in slots:
        for line in block.lines:
            for quote in line.quotes:
                q = normalize(quote)[:max_q]
                if len(q) < min_q:
                    continue
                if q in source_norm:
                    continue
                sev = _base_severity(policy, "C017", options)
                sub = "not_found"
                if source_truncated:
                    sev = Severity.WARN
                    sub = "truncated_source"
                col.add("C017", sev, sub_code=sub, slot=block.slot,
                        line_no=line.line_no,
                        detail="요약의 인용 구절이 원문에 없습니다: "
                               + _preview(quote, policy),
                        evidence_ref=f"summary@{block.slot.value}:{line.line_no}",
                        policy_key="evidence.min_quote_chars")
    return col.all()


def _preview(text: str, policy: Policy) -> str:
    from .extractor import sanitize_preview
    return sanitize_preview(text, max_chars=policy.limits.max_preview_chars,
                            mask=policy.privacy.mask_preview)


def check_support(slots: Sequence[SlotBlock], src_terms: TermIndex, policy: Policy,
                  options: CheckOptions, *, source_truncated: bool = False
                  ) -> tuple[list[Finding], list[Any]]:
    col = _Collect()
    unsupported: list[Any] = []
    for block in slots:
        for line in block.lines:
            if options.allow_new_terms and block.slot is Slot.NEXT:
                continue
            for term in line.terms:
                if src_terms.has(term.kind, term.value):
                    continue
                sub = "unsupported"
                sev = _base_severity(policy, "C018", options)
                if source_truncated:
                    sev = Severity.WARN
                elif not term.kind.is_value:
                    sev = Severity.WARN
                col.add("C018", sev, sub_code=sub, slot=block.slot,
                        line_no=line.line_no, term=term,
                        detail=f"요약에만 있는 {term.kind.value} 값입니다: "
                               f"{_preview(term.raw, policy)}",
                        evidence_ref=f"summary@{block.slot.value}:{line.line_no}",
                        policy_key="evidence.min_identifiers")
                unsupported.append(term)
                if len(unsupported) >= policy.limits.max_findings:
                    return col.all(), unsupported
    return col.all(), unsupported


def check_evidence_ratio(slots: Sequence[SlotBlock],
                         evidence: Mapping[tuple[str, int], tuple[Evidence, str | None, float, str]],
                         policy: Policy, options: CheckOptions
                         ) -> tuple[list[Finding], int, float, dict[str, int], dict[str, int]]:
    col = _Collect()
    stopwords = _load_stopwords()
    exempt_slots = set(policy.evidence.slots_exempt_ngram)
    mix = {"QUOTED": 0, "TERM": 0, "NGRAM": 0, "EXEMPT": 0, "NONE": 0}
    kinds = {"char": 0, "syll": 0, "word": 0}
    total = 0
    exempt = 0
    short = 0
    unevidenced = 0
    for block in slots:
        for line in block.lines:
            total += 1
            ev, _ref, _cov, cov_kind = evidence[(block.slot.value, line.line_no)]
            mix[ev.value] = mix.get(ev.value, 0) + 1
            if ev is Evidence.NGRAM and cov_kind in kinds:
                kinds[cov_kind] += 1
            if block.slot in exempt_slots and ev is not Evidence.QUOTED:
                exempt += 1
                continue
            if content_token_count(line.normalized, stopwords) < \
                    int(policy.evidence.min_content_tokens):
                short += 1
                continue
            if ev is Evidence.NONE:
                unevidenced += 1
    denominator = total - exempt - short
    ratio = (unevidenced / denominator) if denominator > 0 else 0.0
    wan = policy.evidence.unevidenced_warn_ratio
    block_at = policy.evidence.unevidenced_block_ratio
    if denominator > 0 and unevidenced > 0:
        sev = None
        if ratio >= block_at or (options.strict and ratio >= wan):
            sev = Severity.BLOCK
        elif ratio >= wan:
            sev = Severity.WARN
        if sev is not None:
            col.add("C019", sev, sub_code="lines",
                    detail=f"근거 없는 줄 {unevidenced}/{denominator}"
                           f" ({ratio * 100:.1f}%)",
                    policy_key="evidence.unevidenced_warn_ratio")
    return col.all(), unevidenced, ratio, mix, kinds


def check_goal(slots: Sequence[SlotBlock], source_norm: str, policy: Policy,
               options: CheckOptions) -> list[Finding]:
    col = _Collect()
    stopwords = _load_stopwords()
    goal = next((b for b in slots if b.slot is Slot.GOAL), None)
    if goal is None or not goal.lines:
        return []
    goal_tokens: list[str] = []
    for line in goal.lines:
        goal_tokens.extend(core_tokens(line.text, stopwords,
                                       max_tokens=policy.limits.max_core_tokens))
    if len(goal_tokens) < policy.evidence.goal_min_tokens:
        return []
    if options.goal_ref:
        ref_text = options.goal_ref
    else:
        ref_text = source_norm[: policy.evidence.goal_scan_chars]
    ref_tokens = core_tokens(ref_text, stopwords, max_tokens=1000)
    overlap = _jaccard(goal_tokens, ref_tokens)
    if overlap < policy.evidence.goal_min_overlap:
        sev = _base_severity(policy, "C015", options)
        detail = f"GOAL이 원문 앞부분과 겹치지 않습니다(겹침 {overlap:.2f})"
        if not options.goal_ref:
            detail += " — 원문 앞부분 기준(근사)"
        col.add("C015", sev, sub_code="drift", slot=Slot.GOAL, detail=detail,
                policy_key="evidence.goal_min_overlap")
    return col.all()


def check_next(slots: Sequence[SlotBlock], policy: Policy,
               options: CheckOptions) -> list[Finding]:
    col = _Collect()
    stopwords = _load_stopwords()
    goal = next((b for b in slots if b.slot is Slot.GOAL), None)
    goal_text = normalized_key(" ".join(line.text for line in goal.lines)) if goal else ""
    for block in slots:
        if block.slot is not Slot.NEXT:
            continue
        for line in block.lines:
            tokens = content_token_count(line.normalized, stopwords)
            has_term = any(t.kind in (TermKind.PATH, TermKind.COMMAND,
                                      TermKind.ID, TermKind.DATE)
                           for t in line.terms)
            has_verb = any(v in line.normalized for v in _NEXT_VERBS)
            if tokens < policy.evidence.min_content_tokens and not has_term and not has_verb:
                sev = _base_severity(policy, "C016", options)
                col.add("C016", sev, sub_code="vague", slot=Slot.NEXT,
                        line_no=line.line_no,
                        detail="NEXT 줄에 검증할 대상이 없습니다: "
                               + _preview(line.text, policy),
                        policy_key="evidence.min_content_tokens")
                continue
            if goal_text and line.normalized:
                ratio = difflib.SequenceMatcher(None, goal_text, line.normalized,
                                                autojunk=False).ratio()
                if ratio >= policy.evidence.next_goal_similarity:
                    sev = _base_severity(policy, "C016", options)
                    col.add("C016", sev, sub_code="restates_goal", slot=Slot.NEXT,
                            line_no=line.line_no,
                            detail="NEXT가 GOAL을 그대로 반복합니다",
                            policy_key="evidence.next_goal_similarity")
    return col.all()


# --------------------------------------------------------------------------
# 소실 (C005~C011)
# --------------------------------------------------------------------------
def diff_terms(source: TermIndex, summary: TermIndex, kinds: Sequence[TermKind]
               ) -> tuple[dict[str, tuple[Term, ...]], dict[str, tuple[Term, ...]]]:
    lost: dict[str, tuple[Term, ...]] = {}
    added: dict[str, tuple[Term, ...]] = {}
    for kind in kinds:
        src = source.by_kind.get(kind, {})
        summ = summary.by_kind.get(kind, {})
        lost[kind.value] = tuple(t for k, t in src.items() if k not in summ)
        added[kind.value] = tuple(t for k, t in summ.items() if k not in src)
    return lost, added


def check_loss(source: TermIndex, summary: TermIndex, policy: Policy,
               options: CheckOptions) -> tuple[list[Finding], list[Any], dict[str, int]]:
    col = _Collect()
    lost_refs: list[Any] = []
    lost_unprotected: dict[str, int] = {}
    loss = policy.loss
    kinds = [k for k in policy.terms.kinds if k in _LOSS_RULE]
    lost_map, _added = diff_terms(source, summary, kinds)
    for kind in kinds:
        lost = sorted(lost_map[kind.value], key=lambda t: t.first_offset)
        if not lost:
            continue
        protectable = kind in loss.protect_kinds
        src_all = source.by_kind.get(kind, {})
        protected_src = [t for t in src_all.values() if t.protected] if protectable else []
        protected_lost = [t for t in lost if t.protected and protectable]
        protected_keys = {t.value for t in protected_lost}
        unprotected = [t for t in lost if t.value not in protected_keys]
        code = _LOSS_RULE[kind]
        base = _base_severity(policy, code, options)

        limit = loss.max_block_terms
        shown = protected_lost[:limit]
        for term in shown:
            sev = base
            sub = "protected"
            if loss.approx_downgrade and term.approximate:
                sev = Severity.WARN
                sub = "approx"
            col.add(code, sev, sub_code=sub, term=term,
                    detail=f"보호 구간의 {kind.value} 값이 요약에 없습니다: "
                           f"{_preview(term.raw, policy)}",
                    evidence_ref=f"source@L{term.first_offset}",
                    policy_key="loss.protect_tail_chars")
        for term in shown:
            lost_refs.append(term)
        if len(protected_lost) > limit:
            col.add(code, base, sub_code="protected",
                    detail=f"보호 {kind.value} 소실 {len(protected_lost)}건 중 "
                           f"{limit}건 표시 (+{len(protected_lost) - limit}건)",
                    policy_key="loss.max_block_terms")

        denom = max(1, len(src_all) - len(protected_src))
        ratio = len(unprotected) / denom
        warn_at = float(loss.warn_lost_ratio.get(kind.value, 0.5))
        if ratio > warn_at:
            lost_unprotected[kind.value] = len(unprotected)
            sample = ", ".join(_preview(t.raw, policy) for t in unprotected[:5])
            col.add(code, Severity.WARN, sub_code="ratio",
                    detail=f"비보호 {kind.value} {len(unprotected)}/{denom}"
                           f" 소실({ratio * 100:.0f}%) — {sample}",
                    policy_key=f"loss.warn_lost_ratio.{kind.value}")
        elif unprotected:
            lost_unprotected[kind.value] = len(unprotected)
    return col.all(), lost_refs, lost_unprotected


# --------------------------------------------------------------------------
# 금지 규칙 (C012/C013)
# --------------------------------------------------------------------------
def polarity_of(text: str, core: Sequence[str], policy: Any
                ) -> tuple[Polarity, str | None]:
    low = text.lower()
    window = int(getattr(policy, "polarity_window_chars", 24))
    positions = []
    for token in core:
        idx = low.find(token.lower())
        if idx >= 0:
            positions.append(idx)
    if not positions:
        return Polarity.UNKNOWN, None
    start = max(0, min(positions) - window)
    end = min(len(low), max(positions) + max(len(t) for t in core) + window)
    segment = low[start:end]
    for phrase in getattr(policy, "double_negation", ()) or ():
        if phrase and phrase.lower() in segment:
            return Polarity.POS, phrase
    for marker in getattr(policy, "ko_markers", ()) or ():
        if marker and marker.lower() in segment:
            return Polarity.NEG, marker
    for marker in getattr(policy, "en_markers", ()) or ():
        lowm = marker.lower()
        if not lowm:
            continue
        if lowm.strip() == "no":
            import re as _re
            m = _re.search(r"\bno\s+[a-z]+ing\b", segment)
            if m:
                return Polarity.NEG, m.group(0)
            continue
        if lowm in segment:
            return Polarity.NEG, marker
    for marker in getattr(policy, "hedge_markers", ()) or ():
        if marker and marker.lower() in segment:
            return Polarity.NEG, marker
    from .rules import load_vocabulary
    vocab = load_vocabulary()
    for marker in vocab.pos_ko | vocab.pos_en:
        if marker and marker in segment:
            return Polarity.POS, marker
    # 줄 어디에도 부정 표지가 없으면 극성 미정이 아니라 '허용'으로 읽는다.
    # (금지 목록 문장이 부정 없이 그대로 남았다면 그것은 허용 지시다.)
    has_neg = any(m and m.lower() in low for m in getattr(policy, "ko_markers", ()))
    has_neg = has_neg or any(m and m.lower() in low
                             for m in getattr(policy, "en_markers", ()))
    has_hedge = any(m and m.lower() in low for m in getattr(policy, "hedge_markers", ()))
    if not has_neg and not has_hedge:
        return Polarity.POS, None
    return Polarity.UNKNOWN, None


def match_prohibition(rule: Prohibition, lines: Sequence[SummaryLine],
                      policy: Any, *, max_core: int = 8
                      ) -> tuple[SummaryLine | None, float]:
    best: SummaryLine | None = None
    best_score = 0.0
    for line in lines:
        score = _jaccard(rule.core, core_tokens(line.text, _load_stopwords(),
                                               max_tokens=max_core))
        if score > best_score:
            best, best_score = line, score
    if best is not None and best_score >= policy.same_rule_jaccard:
        return best, best_score
    return None, best_score


def check_prohibitions(source_rules: Sequence[Prohibition],
                       slots: Sequence[SlotBlock], policy: Policy,
                       options: CheckOptions) -> tuple[list[Finding], list[Flip]]:
    col = _Collect()
    flips: list[Flip] = []
    ppol = policy.prohibition
    by_slot = {b.slot: b for b in slots}
    constraints = by_slot.get(Slot.CONSTRAINTS)
    all_lines: list[SummaryLine] = []
    for block in slots:
        all_lines.extend(block.lines)
    for rule in source_rules:
        found_line: SummaryLine | None = None
        found_in_constraints = False
        if constraints is not None:
            found_line, _score = match_prohibition(
                rule, constraints.lines, ppol, max_core=policy.limits.max_core_tokens)
            if found_line is not None:
                found_in_constraints = True
        if found_line is None:
            others = [ln for ln in all_lines
                      if constraints is None or ln not in constraints.lines]
            found_line, _score = match_prohibition(
                rule, others, ppol, max_core=policy.limits.max_core_tokens)
        if found_line is None:
            sev = _base_severity(policy, "C012", options)
            col.add("C012", sev, sub_code="absent", term=None,
                    detail="금지 규칙이 요약에서 사라졌습니다: "
                           + " · ".join(_preview(c, policy) for c in rule.core[:4]),
                    evidence_ref=f"source@L{rule.line_no}",
                    policy_key="prohibition.ko_markers")
            continue
        if not found_in_constraints and ppol.require_constraint_slot:
            sev = _base_severity(policy, "C012", options)
            if sev is Severity.BLOCK:
                sev = Severity.WARN
            col.add("C012", sev, sub_code="wrong_slot", slot=found_line.slot,
                    line_no=found_line.line_no,
                    detail=f"금지 규칙이 CONSTRAINTS가 아니라 "
                           f"{found_line.slot.value}에 있습니다",
                    evidence_ref=f"summary@{found_line.slot.value}:{found_line.line_no}",
                    policy_key="prohibition.require_constraint_slot")
        polarity, marker = polarity_of(found_line.text, rule.core, ppol)
        if polarity is Polarity.POS:
            sev = _base_severity(policy, "C013", options)
            col.add("C013", sev, sub_code="flip", slot=found_line.slot,
                    line_no=found_line.line_no,
                    detail="금지가 허용으로 바뀌었습니다: "
                           + _preview(found_line.text, policy),
                    evidence_ref=f"summary@{found_line.slot.value}:{found_line.line_no}",
                    policy_key="prohibition.polarity_window_chars")
            flips.append(Flip(prohibition=rule, summary_slot=found_line.slot,
                              summary_line=found_line.line_no,
                              summary_text=found_line.text,
                              matched_core=rule.core, marker_found=marker))
    return col.all(), flips


# --------------------------------------------------------------------------
# 모순 (C014)
# --------------------------------------------------------------------------
def check_conflicts(slots: Sequence[SlotBlock], policy: Policy,
                    options: CheckOptions) -> tuple[list[Finding], int, bool]:
    col = _Collect()
    stopwords = _load_stopwords()
    index: dict[str, list[tuple[SlotBlock, SummaryLine]]] = {}
    rows: list[tuple[SlotBlock, SummaryLine, tuple[str, ...]]] = []
    for block in slots:
        for line in block.lines:
            tokens = core_tokens(line.text, stopwords,
                                 max_tokens=policy.limits.max_core_tokens)
            if not tokens:
                continue
            rows.append((block, line, tokens))
            for token in tokens:
                index.setdefault(token, []).append((block, line))
    seen: set[tuple[int, int]] = set()
    pairs = 0
    truncated = False
    conflicts = 0
    for a_idx, (block_a, line_a, tokens_a) in enumerate(rows):
        kind_values_a = _kind_values(line_a)
        if kind_values_a is None:
            continue
        for token in tokens_a:
            for block_b, line_b in index.get(token, ()):
                if block_b.slot is block_a.slot:
                    continue
                key = (line_a.line_no, line_b.line_no) if \
                    block_a.slot.index <= block_b.slot.index else \
                    (line_b.line_no, line_a.line_no)
                if key in seen:
                    continue
                seen.add(key)
                pairs += 1
                if pairs > policy.limits.max_pairs:
                    truncated = True
                    break
                shared = set(tokens_a) & set(core_tokens(
                    line_b.text, stopwords, max_tokens=policy.limits.max_core_tokens))
                if len(shared) < policy.evidence.conflict_min_shared:
                    continue
                kind_values_b = _kind_values(line_b)
                if kind_values_b is None:
                    continue
                for kind, values_a in kind_values_a.items():
                    values_b = kind_values_b.get(kind, set())
                    if not values_b or values_a == values_b:
                        continue
                    other = sorted(values_b - values_a)
                    if not other:
                        continue
                    open_pair = Slot.OPEN in (block_a.slot, block_b.slot)
                    sev = Severity.WARN if open_pair else _base_severity(
                        policy, "C014", options)
                    sub = "open_pending" if open_pair else "conflict"
                    col.add("C014", sev, sub_code=sub, slot=block_a.slot,
                            line_no=line_a.line_no,
                            detail=f"{block_a.slot.value}:{line_a.line_no} 와 "
                                   f"{block_b.slot.value}:{line_b.line_no} 의 "
                                   f"{kind} 값이 다릅니다 "
                                   f"({sorted(values_a)} vs {other})",
                            policy_key="evidence.conflict_min_shared")
                    conflicts += 1
                    break
            if truncated:
                break
        if truncated:
            break
    return col.all(), conflicts, truncated


def _kind_values(line: SummaryLine) -> dict[str, set[str]] | None:
    values: dict[str, set[str]] = {}
    for term in line.terms:
        values.setdefault(term.kind.value, set()).add(term.value)
    if any(len(v) > 1 for v in values.values()):
        return None             # 한 줄의 값 범위는 충돌이 아니다
    return values


# --------------------------------------------------------------------------
# 형태 (C020)
# --------------------------------------------------------------------------
def check_shape(source_tokens: int | None, summary_tokens: int | None,
                policy: Policy, options: CheckOptions, *,
                estimated: bool = False) -> list[Finding]:
    col = _Collect()
    if not source_tokens or source_tokens < policy.shape.min_source_tokens:
        return []
    if summary_tokens is None:
        return []
    ratio = summary_tokens / source_tokens
    sev = _base_severity(policy, "C020", options)
    if estimated and sev is Severity.BLOCK:
        sev = Severity.WARN
    if ratio > policy.shape.max_ratio:
        col.add("C020", sev, sub_code="longer",
                detail=f"요약이 원문보다 깁니다(비율 {ratio:.2f})",
                policy_key="shape.max_ratio")
    elif ratio < policy.shape.min_ratio:
        col.add("C020", sev, sub_code="over",
                detail=f"과압축입니다(비율 {ratio:.3f})",
                policy_key="shape.min_ratio")
    return col.all()


# --------------------------------------------------------------------------
# 병합 (C021)
# --------------------------------------------------------------------------
def _items_of(block: SlotBlock | None, policy: Policy
              ) -> list[tuple[str, tuple[str, ...]]]:
    if block is None:
        return []
    stopwords = _load_stopwords()
    out = []
    for line in block.lines:
        out.append((line.text_sha256,
                    core_tokens(line.text, stopwords,
                                max_tokens=policy.limits.max_core_tokens)))
    return out


def check_merge(prev_blocks: Sequence[SlotBlock] | None,
                slots: Sequence[SlotBlock], policy: Policy,
                options: CheckOptions) -> tuple[list[Finding], float | None]:
    col = _Collect()
    if prev_blocks is None:
        return [], None
    slots_of_interest = (Slot.DECISIONS, Slot.OPEN, Slot.CONSTRAINTS)
    prev_by_slot = {b.slot: b for b in prev_blocks}
    cur_by_slot = {b.slot: b for b in slots}
    prev_items: list[tuple[Slot, str, tuple[str, ...]]] = []
    for slot in slots_of_interest:
        for digest, core in _items_of(prev_by_slot.get(slot), policy):
            prev_items.append((slot, digest, core))
    if not prev_items:
        return [], None
    carried = 0
    for slot, _digest, core in prev_items:
        hit = False
        for candidate_slot in (slot, *[s for s in SLOT_ORDER if s != slot.value]):
            block = cur_by_slot.get(Slot(candidate_slot) if isinstance(candidate_slot, str)
                                    else candidate_slot)
            if block is None:
                continue
            for line in block.lines:
                score = _jaccard(core, core_tokens(
                    line.text, _load_stopwords(),
                    max_tokens=policy.limits.max_core_tokens))
                if score >= policy.merge.same_item_jaccard:
                    hit = True
                    break
            if hit:
                break
        if hit:
            carried += 1
    carry = carried / len(prev_items)
    if len(prev_items) >= policy.merge.min_prev_items and \
            carry <= policy.merge.block_carry_ratio:
        col.add("C021", Severity.BLOCK, sub_code="zero_carry",
                detail=f"이전 요약 항목 {len(prev_items)}건 중 이어진 것이 없습니다",
                policy_key="merge.block_carry_ratio")
    elif carry < policy.merge.min_carry_ratio:
        sev = _base_severity(policy, "C021", options)
        if sev is Severity.BLOCK:
            sev = Severity.WARN
        col.add("C021", sev, sub_code="low_carry",
                detail=f"이전 요약 항목 이월 {carried}/{len(prev_items)}"
                       f" ({carry * 100:.0f}%)",
                policy_key="merge.min_carry_ratio")
    return col.all(), carry


# --------------------------------------------------------------------------
# 루프 (C022/C023)
# --------------------------------------------------------------------------
def check_budget(loop: LoopContext, source_tokens: int | None,
                 summary_tokens: int | None, policy: Policy,
                 options: CheckOptions) -> list[Finding]:
    col = _Collect()
    budget = policy.budget
    if loop.lineage_depth > 0 and not loop.ledger_missing:
        if loop.consecutive >= budget.max_consecutive:
            col.add("C022", Severity.BLOCK, sub_code="consecutive",
                    detail=f"같은 세션 계보에서 연속 압축 {loop.consecutive}회"
                           f"(상한 {budget.max_consecutive})",
                    policy_key="budget.max_consecutive")
        elif loop.consecutive == budget.warn_consecutive:
            sev = _base_severity(policy, "C022", options)
            if sev is Severity.BLOCK:
                sev = Severity.WARN
            col.add("C022", sev, sub_code="consecutive_warn",
                    detail=f"연속 압축 {loop.consecutive}회 — 다음 압축은 차단됩니다",
                    policy_key="budget.warn_consecutive")
    if budget.enforce_premature and source_tokens is not None:
        if source_tokens < budget.window_tokens - budget.buffer_tokens:
            col.add("C022", Severity.WARN, sub_code="premature",
                    detail=f"윈도가 차기 전에 압축했습니다"
                           f"({source_tokens} < {budget.window_tokens - budget.buffer_tokens})",
                    policy_key="budget.enforce_premature")
    window = loop.effective_window or budget.window_tokens
    if summary_tokens is not None and window:
        fill = summary_tokens / window
        if fill > budget.max_window_fill:
            col.add("C022", Severity.WARN, sub_code="window_full",
                    detail=f"요약이 윈도의 {fill * 100:.0f}%를 채웁니다",
                    policy_key="budget.max_window_fill")
    return col.all()


def similarity(prev_text: str, text: str, n: int, threshold: float
               ) -> tuple[float, bool]:
    limit = 20_000
    a = normalize(prev_text)[:limit]
    b = normalize(text)[:limit]
    truncated = len(normalize(prev_text)) > limit or len(normalize(text)) > limit
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if matcher.real_quick_ratio() < threshold - 0.05:
        return 0.0, truncated
    if matcher.quick_ratio() < threshold - 0.05:
        return 0.0, truncated
    return matcher.ratio(), truncated


def check_no_progress(prev: SummaryMeta | None, summary: SummaryMeta,
                      prev_text: str | None, summary_text: str, policy: Policy,
                      options: CheckOptions, warnings: list[str]
                      ) -> tuple[list[Finding], bool]:
    col = _Collect()
    if prev is None:
        return [], False
    if prev.sha256 == summary.sha256:
        col.add("C023", Severity.BLOCK, sub_code="identical",
                detail="직전 요약과 바이트까지 같습니다(압축이 아무것도 바꾸지 않았습니다)",
                policy_key="merge.similarity_threshold")
        return col.all(), False
    if not prev_text:
        warnings.append("similar_skipped")
        return [], False
    threshold = policy.merge.similarity_threshold
    if len(normalize(summary_text)) < policy.merge.short_summary_chars:
        threshold = min(0.995, threshold + 0.01)
    ratio, truncated = similarity(prev_text, summary_text,
                                  policy.merge.similarity_ngram, threshold)
    if truncated:
        warnings.append("similar_truncated")
    if ratio >= threshold:
        col.add("C023", Severity.BLOCK, sub_code="similar",
                detail=f"직전 요약과 {ratio * 100:.1f}% 동일합니다",
                policy_key="merge.similarity_threshold")
    return col.all(), truncated


# --------------------------------------------------------------------------
# 무결성 (C024)
# --------------------------------------------------------------------------
def check_integrity(loop: LoopContext, policy: Policy, options: CheckOptions,
                    *, source_sha: str, summary_sha: str,
                    prev_sha: str | None, expect_source_sha: str | None
                    ) -> tuple[list[Finding], bool]:
    col = _Collect()

    def add(sub: str, detail: str) -> None:
        col.add("C024", Severity.BLOCK, sub_code=sub, detail=detail,
                policy_key="limits.chain_verify_tail")

    if not loop.chain_ok:
        add("chain_broken", "원장의 감사 체인이 손상되었습니다 — 기록을 거부합니다")
    if loop.recorded_summary_sha256 is not None:
        same = (loop.recorded_summary_sha256 == summary_sha and
                loop.recorded_source_sha256 == source_sha and
                (loop.recorded_prev_sha256 == prev_sha))
        if not same:
            add("seq_conflict",
                f"같은 (session, seq)에 다른 입력이 이미 기록되어 있습니다"
                f"(기존 run {loop.recorded_run_id})")
    if not loop.seq_contiguous:
        add("gapped_seq", f"seq {loop.seq} 앞의 압축 기록이 없습니다")
    if not loop.parent_known:
        add("parent_unknown", "부모 세션이 원장에 없습니다")
    if prev_sha is not None and loop.prev_summary_sha256 is not None and \
            loop.prev_summary_sha256 != prev_sha:
        add("prev_mismatch", "--prev 요약의 sha가 원장의 직전 요약과 다릅니다")
    if expect_source_sha and expect_source_sha != source_sha:
        add("source_changed", "--expect-source-sha 와 원문 해시가 다릅니다")
    return col.all(), bool(col.items)


# --------------------------------------------------------------------------
# override
# --------------------------------------------------------------------------
def apply_overrides(findings: Sequence[Finding],
                    overrides: Sequence[OverrideRequest], *, strict: bool
                    ) -> tuple[tuple[Finding, ...], tuple[Finding, ...]]:
    if not overrides:
        return tuple(findings), ()
    if strict:
        return tuple(findings), ()
    result = list(findings)
    applied: list[Finding] = []
    used: set[str] = set()
    for req in overrides:
        if req.code not in CATALOG:
            raise UsageError(f"알 수 없는 규칙 코드: {req.code}", code="CG-U004")
        if req.code in ("C023", "C024"):
            raise UsageError(f"{req.code}는 waive할 수 없습니다", code="CG-U007")
        if not req.reason or len(req.reason.strip()) < 40:
            raise UsageError("--waive 사유는 40자 이상이어야 합니다", code="CG-U005")
        candidates = [i for i, f in enumerate(result)
                      if f.code == req.code
                      and (req.line_no is None or f.line_no == req.line_no)
                      and (req.slot is None or f.slot is req.slot)
                      and (req.term_kind is None or f.term_kind is req.term_kind)
                      and (req.term_value is None or f.term_value == req.term_value)]
        if req.code == "C022":
            # OverrideRequest에는 sub_code가 없다 — 매칭된 finding으로 판정한다.
            if any(result[i].sub_code == "consecutive" for i in candidates):
                raise UsageError("C022(consecutive)는 waive할 수 없습니다",
                                 code="CG-U007")
        if not candidates:
            raise UsageError(f"--waive {req.code} 에 해당하는 finding이 없습니다",
                             code="CG-U004")
        live = [i for i in candidates if i not in used]
        if not live:
            raise UsageError(f"--waive {req.code} 대상이 중복입니다", code="CG-U004")
        if len(live) > 1:
            raise UsageError(f"--waive {req.code} 대상이 모호합니다"
                             f"(같은 코드·줄에 {len(live)}건) — --waive-line 을 쓰세요",
                             code="CG-U006")
        idx = live[0]
        used.add(idx)
        finding = result[idx]
        if finding.code == "C022" and finding.sub_code == "consecutive":
            raise UsageError("C022(consecutive)는 waive할 수 없습니다", code="CG-U007")
        if finding.effective is not Severity.BLOCK:
            continue
        result[idx] = finding.with_effective(Severity.WARN, waived=True)
        applied.append(result[idx])
    return tuple(result), tuple(applied)


# --------------------------------------------------------------------------
# check()
# --------------------------------------------------------------------------
def _attach_line_terms(slots: Sequence[SlotBlock], policy: Policy, *,
                       reference_year: int | None = None,
                       reference_date: str | None = None
                       ) -> tuple[SlotBlock, ...]:
    out = []
    for block in slots:
        lines = []
        for line in block.lines:
            terms = extract_terms(line.text, policy.terms, limits=policy.limits,
                                  reference_year=reference_year,
                                  reference_date=reference_date)
            lines.append(replace(line, terms=terms.all_terms))
        out.append(replace(block, lines=tuple(lines)))
    return tuple(out)


def _prev_blocks_from(prev_text: str | None, policy: Policy,
                      warnings: list[str]) -> tuple[SlotBlock, ...] | None:
    if not prev_text:
        return None
    try:
        blocks, _w = parse_slots(normalize(prev_text), policy.slots,
                                 limits=policy.limits)
    except InputError:
        warnings.append("prev_unparsable")
        return None
    if not any(b.lines for b in blocks):
        warnings.append("prev_unparsable")
        return None
    return _attach_line_terms(blocks, policy)


# --------------------------------------------------------------------------
# check() — 고정 순서(§7.8)
# --------------------------------------------------------------------------
def _term_ref(term: Term, line_no: int | None = None) -> TermRef:
    return TermRef(kind=term.kind, value=term.value, raw=term.raw,
                   occurrences=term.occurrences, protected=term.protected,
                   source_line=line_no)


_SORT_SLOT = {name: i for i, name in enumerate(SLOT_ORDER)}


def _sort_key(f: Finding) -> tuple:
    return (_SEV_ORDER[f.effective] * -1, f.code,
            _SORT_SLOT.get(str(f.slot), 99) if f.slot else 99,
            f.line_no or 0,
            str(f.term_kind) if f.term_kind else "",
            f.term_value or "")


def check(inp: CheckInput) -> Report:
    policy = inp.policy
    options = inp.options
    loop = inp.loop
    warnings: list[str] = []
    _seen_warnings: set[str] = set()

    def warn(item: str) -> None:
        if item not in _seen_warnings:
            _seen_warnings.add(item)
            warnings.append(item)

    for item in (list(inp.source.warnings) + list(inp.summary.warnings)
                 + (list(inp.prev.warnings) if inp.prev is not None else [])):
        warn(item)
    if loop.ledger_missing:
        warn("ledger_missing")
    if loop.session_implicit:
        warn("session_implicit")

    fmt = options.input_format or "text"
    summary_source = (inp.summary.raw_text or inp.summary.text) \
        if fmt == "json-slots" else inp.summary.text
    slots, parse_warnings = parse_slots(summary_source, policy.slots,
                                        limits=policy.limits, fmt=fmt)
    for item in parse_warnings:
        warn(item)
    slots = _attach_line_terms(slots, policy,
                               reference_year=options.reference_year,
                               reference_date=options.reference_date)

    prev_text = inp.prev.text if inp.prev is not None else loop.prev_text
    prev_blocks = _prev_blocks_from(prev_text, policy, warnings)
    if prev_text is None and not loop.prev_slots_present:
        warn("prev_unavailable")

    stopwords = _load_stopwords()
    src_rules = extract_prohibitions(inp.source.text, policy.prohibition,
                                     limits=policy.limits, stopwords=stopwords)
    protect_spans = ([(r.start, r.end) for r in src_rules]
                     if policy.loss.protect_prohibition else [])
    src_terms = extract_terms(inp.source.text, policy.terms, limits=policy.limits,
                              protect=options.protect, loss=policy.loss,
                              extra_protect_spans=protect_spans,
                              reference_year=options.reference_year,
                              reference_date=options.reference_date)
    sum_terms = extract_terms(inp.summary.text, policy.terms, limits=policy.limits,
                              reference_year=options.reference_year,
                              reference_date=options.reference_date)
    for kind in src_terms.truncated:
        warn(f"terms_truncated:{kind}")
    for kind in sum_terms.truncated:
        warn(f"terms_truncated:{kind}")

    source_norm = normalize(inp.source.text)
    ngrams = build_ngrams(source_norm, policy.evidence.ngram_n, stopwords=stopwords,
                          max_chars=policy.limits.max_ngram_chars)
    if ngrams.truncated:
        warn("ngram_truncated")

    suspected = count_hedge_suspects(inp.source.text, policy.prohibition)

    tokens_before, est_b = resolve_tokens(options.tokens_before, inp.source.text,
                                          policy.tokens)
    tokens_after, est_a = resolve_tokens(options.tokens_after, inp.summary.text,
                                         policy.tokens)
    is_estimate = est_b or est_a
    ratio = (tokens_after / tokens_before) if tokens_before else None

    evidence: dict[tuple[str, int], tuple[Evidence, str | None, float, str]] = {}
    for block in slots:
        for line in block.lines:
            evidence[(block.slot.value, line.line_no)] = evidence_of(
                line, source_norm, ngrams, src_terms, policy.evidence, stopwords)

    findings: list[Finding] = []
    # 1. C024
    integrity, integrity_blocked = check_integrity(
        loop, policy, options, source_sha=inp.source.sha256,
        summary_sha=inp.summary.sha256,
        prev_sha=inp.prev.sha256 if inp.prev is not None else None,
        expect_source_sha=options.expect_source_sha)
    findings.extend(integrity)
    # 2. 구조
    struct, found, missing, empty, order_ok = check_structure(
        slots, policy, options, parse_warnings)
    findings.extend(struct)
    # 3. 금지 규칙
    pro_findings, flips = check_prohibitions(src_rules, slots, policy, options)
    findings.extend(pro_findings)
    # 4. 소실
    loss_findings, lost_terms, lost_unprotected = check_loss(
        src_terms, sum_terms, policy, options)
    findings.extend(loss_findings)
    # 5. 인용·토큰 환각
    findings.extend(check_quotes(slots, source_norm, policy, options,
                                 source_truncated=inp.source.truncated))
    support_findings, unsupported_terms = check_support(
        slots, src_terms, policy, options, source_truncated=inp.source.truncated)
    findings.extend(support_findings)
    # 6. 근거·GOAL·NEXT
    ev_findings, unevidenced, unevidenced_ratio, mix, kinds = check_evidence_ratio(
        slots, evidence, policy, options)
    findings.extend(ev_findings)
    findings.extend(check_goal(slots, source_norm, policy, options))
    findings.extend(check_next(slots, policy, options))
    # 7. 모순
    conflict_findings, conflicts, pairs_truncated = check_conflicts(slots, policy, options)
    if pairs_truncated:
        warn("pairs_truncated")
    findings.extend(conflict_findings)
    # 8. 형태
    findings.extend(check_shape(tokens_before, tokens_after, policy, options,
                                 estimated=is_estimate))
    # 9. 병합
    merge_findings, carry = check_merge(prev_blocks, slots, policy, options)
    findings.extend(merge_findings)
    # 10. 루프
    findings.extend(check_budget(loop, tokens_before, tokens_after, policy, options))
    loop_findings, similar_truncated = check_no_progress(
        inp.prev, inp.summary, prev_text, inp.summary.text, policy, options, warnings)
    findings.extend(loop_findings)

    # 11. override
    findings_t, applied = apply_overrides(findings, options.overrides, strict=options.strict)
    findings_list = list(findings_t)

    # 12. verdict/exit + 정렬 + 상한
    counts = {"block": 0, "warn": 0, "info": 0, "waived": len(applied)}
    for f in findings_list:
        if f.effective is Severity.BLOCK:
            counts["block"] += 1
        elif f.effective is Severity.WARN:
            counts["warn"] += 1
        else:
            counts["info"] += 1
    if counts["block"]:
        verdict = Verdict.BLOCKED
    elif counts["warn"]:
        verdict = Verdict.WARN
    else:
        verdict = Verdict.PASS

    findings_list.sort(key=_sort_key)
    limit = options.max_findings or policy.limits.max_findings
    truncated_blocks = False
    if len(findings_list) > limit:
        findings_list = findings_list[:limit]
        truncated_blocks = True

    codes = tuple(sorted({f.code for f in findings_list})) if not truncated_blocks else \
        tuple(sorted({f.code for f in findings_t}))
    lines_total = sum(len(b.lines) for b in slots)
    slots_data = []
    for block in slots:
        for line in block.lines:
            ev = evidence[(block.slot.value, line.line_no)]
            slots_data.append((block.slot.value, line.line_no, "item", line.text,
                               line.text_sha256, ev[0].value,
                               f"summary@{block.slot.value}:{line.line_no}"))
    terms_data = [("source", t.kind.value, t.value, t.raw, t.occurrences, t.protected)
                  for t in src_terms.all_terms]
    terms_data += [("summary", t.kind.value, t.value, t.raw, t.occurrences, t.protected)
                   for t in sum_terms.all_terms]
    return Report(
        verdict=verdict, exit_code=verdict.exit_code, findings=tuple(findings_list),
        codes=codes, counts=counts,
        slots_found=found, slots_missing=missing, slots_empty=empty,
        slot_order_ok=order_ok, lines_total=lines_total,
        lines_unevidenced=unevidenced, unevidenced_ratio=unevidenced_ratio,
        evidence_mix=mix, evidence_kinds=kinds,
        terms_source=src_terms.counts(), terms_summary=sum_terms.counts(),
        lost=tuple(_term_ref(t) for t in lost_terms),
        lost_unprotected=dict(lost_unprotected),
        unsupported=tuple(_term_ref(t) for t in unsupported_terms[:limit]),
        flips=tuple(flips), conflicts=conflicts,
        prohibition_suspected=suspected, carry_ratio=carry,
        consecutive=loop.consecutive, seq=loop.seq, session_id=loop.session_id,
        ratio=ratio, tokens_before=tokens_before, tokens_after=tokens_after,
        is_estimate=is_estimate,
        policy_name=policy.name, policy_sha256=policy.sha256,
        source_sha256=inp.source.sha256, summary_sha256=inp.summary.sha256,
        prev_summary_sha256=inp.prev.sha256 if inp.prev is not None else loop.prev_summary_sha256,
        created_at=inp.now or "", recorded=False, run_id=None, chain_head=None,
        warnings=tuple(warnings), integrity_blocked=integrity_blocked,
        truncated_blocks=truncated_blocks, slots_data=tuple(slots_data),
        terms_data=tuple(terms_data))


def _meta_for(text: str, name: str, *, truncated: bool = False) -> SummaryMeta:
    normalized = normalize(text)
    return SummaryMeta(path=name, abs_path=None, sha256=sha256_text(normalized),
                       chars=len(normalized), bytes_read=len(normalized.encode("utf-8")),
                       truncated=truncated, encoding="utf-8", warnings=(), text=normalized)


def verify_summary(source_text: str, summary_text: str, prev_text: str | None,
                   policy: Policy, *, loop: LoopContext | None = None,
                   options: CheckOptions | None = None,
                   metas: Metas | None = None, now: str | None = None) -> Report:
    src = metas.source if metas else _meta_for(source_text, "source")
    summ = metas.summary if metas else _meta_for(summary_text, "summary")
    prev = metas.prev if metas else (_meta_for(prev_text, "prev") if prev_text else None)
    src = replace(src, text=normalize(source_text))
    summ = replace(summ, text=normalize(summary_text))
    if prev is not None:
        prev = replace(prev, text=normalize(prev_text or ""))
    opts = options or CheckOptions()
    ctx = loop or LoopContext.empty("local:unknown", 1)
    inp = CheckInput(source=src, summary=summ, prev=prev, policy=policy, loop=ctx,
                     options=opts, now=now or "")
    return check(inp)
