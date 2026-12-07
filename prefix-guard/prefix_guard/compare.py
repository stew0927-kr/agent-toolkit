"""비교·분류 (§7) — 이 도구의 심장. 사다리 순서를 고정한다."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

from .canon import canon, normalize_message
from .errors import InternalError
from .loss import LossEstimate, estimate_loss
from .models import (Cause, Divergence, Fingerprints, PairVerdict, Policy,
                     Reconciliation, Rendered, Snapshot, Usage)
from .pricing import ModelPrice
from .tokens import default_ttl, estimate_tokens, min_token_state, resolve_min_tokens


@dataclass(frozen=True)
class VerdictCore:
    """`classify`의 산출. 공개 API가 아니다."""
    cause: Cause
    kind: str
    block: str | None
    divergence: Divergence
    confidence: str
    evidence: Mapping[str, Any]
    prev_prefix_tokens: int
    matched_tokens: int
    lost_tokens: int
    never_formed_tokens: int
    min_token_state: str

    def with_ttl_expiry(self, gap_sec: float, ttl_sec: int) -> "VerdictCore":
        evidence = dict(self.evidence)
        evidence["gap_sec"] = gap_sec
        evidence["ttl_sec"] = ttl_sec
        return replace(self, cause=Cause.TTL_EXPIRY, confidence="medium",
                       matched_tokens=0, lost_tokens=self.prev_prefix_tokens,
                       evidence=evidence,
                       divergence=replace(self.divergence, block=None, offset=0, line=1))


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1 + (1 if pos >= len(text) else 0)


def locate(prev: str, cur: str, *, policy: Policy) -> Divergence:
    """공통 접두 스캔 + 앵커 probe. **`block`은 채우지 않는다**(감사 m1)."""
    i = 0
    n = min(len(prev), len(cur))
    while i < n and prev[i] == cur[i]:
        i += 1

    base = dict(block=None, offset=i, line=_line(prev, i), msg_index=None,
                prev_len=len(prev), cur_len=len(cur), approximate_opcode=False)
    if i == len(prev) and i == len(cur):
        return Divergence(opcode="identical", op_size=0, **base)
    if i == len(prev):                       # prev가 끝났다 = 순수 append
        return Divergence(opcode="insert", op_size=len(cur) - i, **base)
    if i == len(cur):                        # cur가 끝났다 = 순수 truncate
        return Divergence(opcode="delete", op_size=len(prev) - i, **base)

    # 삽입 판정: cur가 prev[i:]를 cur[i+k]에서 이어받는가
    window = prev[i:i + policy.anchor_window]
    for k in range(1, policy.anchor_limit + 1):
        if i + k >= len(cur):
            break
        if (cur[i + k] == prev[i]
                and cur[i + k:i + k + len(window)] == window
                and cur[i + k:] == prev[i:]):
            return Divergence(opcode="insert", op_size=k, **base)

    # 삭제 판정: 대칭
    window = cur[i:i + policy.anchor_window]
    for k in range(1, policy.anchor_limit + 1):
        if i + k >= len(prev):
            break
        if (prev[i + k] == cur[i]
                and prev[i + k:i + k + len(window)] == window
                and prev[i + k:] == cur[i:]):
            return Divergence(opcode="delete", op_size=k, **base)

    return Divergence(opcode="replace", op_size=0,
                      **{**base, "approximate_opcode": True})


def tool_kind(prev_tools: Sequence[Mapping[str, Any]],
              cur_tools: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
    from .canon import normalize_tool
    pa = {normalize_tool(t)["name"]: canon(normalize_tool(t)) for t in prev_tools}
    pb = {normalize_tool(t)["name"]: canon(normalize_tool(t)) for t in cur_tools}
    if set(pa) == set(pb) and all(pa[k] == pb[k] for k in pa):
        return "reorder", {}
    added = sorted(set(pb) - set(pa))
    removed = sorted(set(pa) - set(pb))
    changed = sorted(k for k in set(pa) & set(pb) if pa[k] != pb[k])
    if added and not removed and not changed:
        return "add", {"added": added[:20], "added_count": len(added)}
    if removed and not added and not changed:
        return "remove", {"removed": removed[:20], "removed_count": len(removed)}
    if not added and not removed:
        return "definition", {"changed": changed[:20], "changed_count": len(changed)}
    return "add+remove", {"added": added[:20], "removed": removed[:20],
                          "changed": changed[:20]}


_MARKER_RE = re.compile("요약|summary|compacted|압축|compaction", re.I)


def _compaction_marker(messages: Sequence[Mapping], k: int) -> bool:
    """압축 마커 검사 (계약 — 감사 C1): 범위 클램프, 메시지 0개는 False."""
    if not messages:
        return False
    idx = k if 0 <= k < len(messages) else len(messages) - 1
    return bool(_MARKER_RE.search(canon(normalize_message(messages[idx]))))


def message_kind(prev: Snapshot, cur: Snapshot, prev_r: Rendered, cur_r: Rendered,
                 prev_fp: Fingerprints, cur_fp: Fingerprints,
                 policy: Policy) -> tuple[str, str, int | None, dict[str, Any]]:
    """(cause, kind, msg_index|None, evidence). append/identical/tail-extend는 None(감사 m2)."""
    ha, hb = prev_fp.message_hashes, cur_fp.message_hashes
    prefix_ok = cur_r.aligned.startswith(prev_r.aligned)

    if prefix_ok and ha == hb[:len(ha)]:
        return "ok", ("append" if len(hb) > len(ha) else "identical"), None, {}

    if prefix_ok:
        # (2) 접두 보존인데 정규 해시가 다르다 → tail-extend 또는 canonical_only(감사 M2)
        k = next((i for i in range(min(len(ha), len(hb))) if ha[i] != hb[i]), None)
        if (k is not None and k == len(ha) - 1 and len(hb) == len(ha)
                and len(cur_r.aligned) > len(prev_r.aligned)):
            return "ok", "tail-extend", None, {"extended": True}
        kk = k if k is not None else min(len(ha), len(hb))
        return "mid-insert", "edit", kk, {"canonical_only": True}

    # (3) 접두가 깨졌다 → 해시 정렬로 내려간다
    k = next((i for i in range(min(len(ha), len(hb))) if ha[i] != hb[i]), None)
    if k is None:
        # 한쪽이 다른 쪽의 접두다 → 첫 번째로 "없는" 메시지의 인덱스가 분기 지점이다.
        k = min(len(ha), len(hb))
    a_chars = len(prev_r.aligned) - prev_r.aligned_messages_start
    b_chars = len(cur_r.aligned) - cur_r.aligned_messages_start
    ev: dict[str, Any] = {"msg_count_prev": len(ha), "msg_count_cur": len(hb),
                          "shrink_ratio": round(b_chars / a_chars, 3) if a_chars else 1.0}

    if len(hb) < len(ha) and ha[:len(hb)] == hb:
        return "compaction", "truncate", k, ev        # 꼬리 절단(정확)
    if len(hb) < len(ha) and ha[:k] + ha[k + 1:] == hb:
        return "compaction", "drop", k, ev            # 중간 1개 삭제(정확)

    marker = _compaction_marker(cur.messages, k)      # truncate/drop 판정 **뒤**에만
    ev["marker"] = marker

    if len(hb) < len(ha) and (len(ha) - len(hb) >= 2
                              or b_chars < policy.compaction_shrink * a_chars or marker):
        return "compaction", "summary", k, ev          # 여러 개 → 요약 1개(휴리스틱)
    if len(hb) > len(ha) and ha[k:] == hb[k + 1:]:
        return "mid-insert", "insert", k, ev           # 순수 삽입(정확)
    return "mid-insert", "edit", k, ev                 # 수정


def _settings_keys(prev: Mapping[str, Any], cur: Mapping[str, Any],
                   prev_raw: Mapping[str, Any] | None = None,
                   cur_raw: Mapping[str, Any] | None = None,
                   ignored_keys: frozenset[str] = frozenset()
                   ) -> tuple[list[str], list[str]]:
    changed = sorted(k for k in set(prev) | set(cur) if prev.get(k) != cur.get(k))
    raw_prev = prev_raw if prev_raw is not None else prev
    raw_cur = cur_raw if cur_raw is not None else cur
    ignored = sorted(k for k in ignored_keys
                     if k not in changed and raw_prev.get(k) != raw_cur.get(k))
    return changed, ignored


def classify(prev: Snapshot, cur: Snapshot, prev_r: Rendered, cur_r: Rendered,
             prev_fp: Fingerprints, cur_fp: Fingerprints,
             policy: Policy) -> VerdictCore:
    """사다리 1~6단계 + below-min 후처리. TTL은 보지 않는다(§7.7이 한다)."""
    prefix_est = estimate_tokens(prev_r.aligned, policy.chars_per_token)
    prev_prefix_tokens = prefix_est.point
    provider = _provider_of(prev, cur)
    min_tokens, _warn = resolve_min_tokens(cur.model, provider, policy)
    state = min_token_state(prefix_est, min_tokens)

    evidence: dict[str, Any] = {
        "min_token_state": state,
        "min_tokens": min_tokens,
        "prefix_lower": prefix_est.lower,
        "prefix_upper": prefix_est.upper,
        "provider": provider.value,
        "usage_provider": cur.usage.provider.value if cur.usage else None,
    }

    def core(cause: Cause, kind: str, block: str | None, div: Divergence,
             confidence: str, extra: Mapping[str, Any] | None = None,
             matched: int | None = None) -> VerdictCore:
        ev = dict(evidence)
        if extra:
            ev.update(extra)
        offset = div.offset
        if matched is None:
            matched = estimate_tokens(prev_r.aligned[:offset], policy.chars_per_token).point
        matched = max(0, min(matched, prev_prefix_tokens))
        lost = max(0, prev_prefix_tokens - matched)
        ev["gap_sec"] = (cur.ts - prev.ts).total_seconds()
        return VerdictCore(cause=cause, kind=kind, block=block, divergence=div,
                           confidence=confidence, evidence=ev,
                           prev_prefix_tokens=prev_prefix_tokens,
                           matched_tokens=matched, lost_tokens=lost,
                           never_formed_tokens=0, min_token_state=state)

    if prev.model != cur.model:
        div = Divergence(block="model", offset=0, line=1, opcode="replace", op_size=0,
                         msg_index=None, prev_len=len(prev_r.aligned),
                         cur_len=len(cur_r.aligned), approximate_opcode=False)
        return core(Cause.MODEL_SWITCH, "model", "model", div, "high",
                    matched=0)

    if prev_fp.settings != cur_fp.settings:
        changed, ignored = _settings_keys(prev_fp.settings_effective,
                                          cur_fp.settings_effective,
                                          prev.settings, cur.settings,
                                          policy.settings_ignored)
        div = Divergence(block="settings", offset=0, line=1, opcode="replace", op_size=0,
                         msg_index=None, prev_len=len(prev_r.aligned),
                         cur_len=len(cur_r.aligned), approximate_opcode=False)
        return core(Cause.SETTINGS_MUTATION, "settings", "settings", div, "high",
                    {"settings_keys": changed, "settings_ignored": ignored}, matched=0)

    if prev_fp.tools != cur_fp.tools:
        div = locate(prev_r.aligned[:prev_r.aligned_tools_len],
                     cur_r.aligned[:cur_r.aligned_tools_len], policy=policy)
        div = replace(div, block="tools")
        kind, extra = tool_kind(prev.tools, cur.tools)
        return core(Cause.TOOLS_ORDER, kind, "tools", div, "high", extra)

    if prev_fp.system != cur_fp.system:
        prev_sys = prev_r.aligned[prev_r.aligned_tools_len:prev_r.aligned_messages_start]
        cur_sys = cur_r.aligned[cur_r.aligned_tools_len:cur_r.aligned_messages_start]
        inner = locate(prev_sys, cur_sys, policy=policy)
        div = replace(inner, block="system",
                      offset=prev_r.aligned_tools_len + inner.offset,
                      line=_line(prev_r.aligned, prev_r.aligned_tools_len + inner.offset))
        kind = "append" if cur_sys.startswith(prev_sys) else "edit"
        unicode_only = (unicodedata.normalize("NFC", prev_sys)
                        == unicodedata.normalize("NFC", cur_sys))
        extra: dict[str, Any] = {"system_kind": kind}
        if unicode_only:
            extra["unicode_only"] = True
        if prev_r.aligned_system_len:
            extra["offset_ratio"] = round(inner.offset / max(1, prev_r.aligned_system_len), 4)
        return core(Cause.SYSTEM_EDIT, kind, "system", div, "high", extra)

    if prev_fp.messages != cur_fp.messages:
        cause, kind, msg_index, extra = message_kind(prev, cur, prev_r, cur_r,
                                                     prev_fp, cur_fp, policy)
        div = locate(prev_r.aligned, cur_r.aligned, policy=policy)
        div = replace(div, block="messages", msg_index=msg_index)
        base = prev_r.aligned_messages_start
        if msg_index is not None and msg_index < len(prev_r.msg_starts):
            base += prev_r.msg_starts[msg_index]
        elif msg_index is not None:
            base = len(prev_r.aligned)
        confidence = "high"
        if extra.get("canonical_only"):
            div = replace(div, offset=base, line=_line(prev_r.aligned, base),
                          opcode="replace", op_size=0)
            confidence = "low"
        elif kind != "edit":
            # 삽입·삭제·절단·요약은 **메시지 경계**가 첫 분기다(§7.2).
            div = replace(div, offset=base, line=_line(prev_r.aligned, base))
            confidence = "high" if kind != "summary" or extra.get("marker") else "medium"
        elif kind == "summary":
            confidence = "high" if extra.get("marker") else "medium"
        elif kind == "edit":
            confidence = "medium"
        if cause == "ok":
            div = replace(div, block=None)
            return core(Cause.OK, kind, None, div, "high", extra,
                        matched=prev_prefix_tokens)
        new_cause = Cause.MID_INSERT if cause == "mid-insert" else Cause.COMPACTION
        return core(new_cause, kind, "messages", div, confidence, extra)

    # 모두 같다
    div = Divergence(block=None, offset=len(prev_r.aligned),
                     line=_line(prev_r.aligned, len(prev_r.aligned)),
                     opcode="identical", op_size=0, msg_index=None,
                     prev_len=len(prev_r.aligned), cur_len=len(cur_r.aligned),
                     approximate_opcode=False)
    return core(Cause.OK, "identical", None, div, "high", matched=prev_prefix_tokens)


_BELOW_MIN_OVERRIDABLE = frozenset({
    Cause.TOOLS_ORDER, Cause.SYSTEM_EDIT, Cause.MID_INSERT,
    Cause.COMPACTION, Cause.SETTINGS_MUTATION,
})


def _apply_below_min(vc: VerdictCore) -> VerdictCore:
    if vc.min_token_state != "below" or vc.cause not in _BELOW_MIN_OVERRIDABLE:
        return vc
    evidence = dict(vc.evidence)
    evidence["prior_cause"] = vc.cause.value
    evidence["prior_offset"] = vc.divergence.offset
    return replace(vc, cause=Cause.BELOW_MIN_TOKENS, evidence=evidence,
                   matched_tokens=vc.prev_prefix_tokens, lost_tokens=0,
                   never_formed_tokens=vc.prev_prefix_tokens)


def _provider_of(prev: Snapshot, cur: Snapshot):
    from .models import Provider
    if cur.usage is not None:
        return cur.usage.provider
    if prev.usage is not None:
        return prev.usage.provider
    return Provider.UNKNOWN


def reconcile(cause: Cause, matched: int, observed: int | None, gap_sec: float | None,
              ttl_sec: int | None, tol: float) -> Reconciliation:
    if observed is None:
        return Reconciliation.UNKNOWN
    if cause in (Cause.MODEL_SWITCH, Cause.SETTINGS_MUTATION):
        return Reconciliation.CONSISTENT if observed == 0 else Reconciliation.PARTIAL_HIT
    expected = matched
    if expected <= 0:
        return Reconciliation.CONSISTENT if observed == 0 else Reconciliation.PARTIAL_HIT
    if observed >= tol * expected:
        return Reconciliation.CONSISTENT
    if observed > 0:
        return Reconciliation.PARTIAL_HIT
    if cause is Cause.OK and gap_sec is not None and ttl_sec is not None and gap_sec > ttl_sec:
        return Reconciliation.TTL
    if cause is Cause.OK:
        return Reconciliation.UNEXPLAINED_MISS
    return Reconciliation.CONSISTENT          # 깨졌으니 못 읽는 것이 정상


def observed_read_of(cur: Snapshot) -> int | None:
    usage: Usage | None = cur.usage
    if usage is None or not usage.valid:
        return None
    return usage.cached_read


def ttl_for(prev: Snapshot, cur: Snapshot, policy: Policy) -> int | None:
    if policy.ttl_sec is not None:
        return int(policy.ttl_sec)
    provider = _provider_of(prev, cur)
    return default_ttl(provider)


def compare_pair(prev: Snapshot, cur: Snapshot, policy: Policy,
                 prev_r: Rendered, cur_r: Rendered,
                 prev_fp: Fingerprints | None = None,
                 cur_fp: Fingerprints | None = None,
                 *, price: ModelPrice | None = None,
                 ttl_sec: int | None = None) -> PairVerdict:
    """classify → below-min → reconcile → ttl 후처리 → 손실. 순서를 바꾸지 않는다(§2.1)."""
    if prev_fp is None or cur_fp is None:
        from .canon import fingerprints
        prev_fp = prev_fp or fingerprints(prev, prev_r, policy)
        cur_fp = cur_fp or fingerprints(cur, cur_r, policy)

    core = _apply_below_min(classify(prev, cur, prev_r, cur_r, prev_fp, cur_fp, policy))

    observed = observed_read_of(cur)
    gap = (cur.ts - prev.ts).total_seconds()
    if ttl_sec is None:
        ttl_sec = ttl_for(prev, cur, policy)
    rec = reconcile(core.cause, core.matched_tokens, observed, gap, ttl_sec,
                    policy.hit_tolerance)
    if rec is Reconciliation.TTL:
        if core.min_token_state == "below":
            # 캐시가 애초에 만들어지지 않았다 — TTL 만료도 손실도 아니다(계획 X6).
            evidence = dict(core.evidence)
            evidence["prior_cause"] = core.cause.value
            evidence["prior_reconciliation"] = rec.value
            core = replace(core, cause=Cause.BELOW_MIN_TOKENS, confidence="high",
                           evidence=evidence, matched_tokens=core.prev_prefix_tokens,
                           lost_tokens=0, never_formed_tokens=core.prev_prefix_tokens)
            rec = reconcile(core.cause, core.matched_tokens, observed, gap, ttl_sec,
                            policy.hit_tolerance)
        else:
            core = core.with_ttl_expiry(gap, ttl_sec)
    else:
        evidence = dict(core.evidence)
        evidence["gap_sec"] = gap
        evidence["ttl_sec"] = ttl_sec
        core = replace(core, evidence=evidence)

    loss: LossEstimate = estimate_loss(
        lost_tokens=core.lost_tokens,
        prev_prefix_tokens=core.prev_prefix_tokens,
        never_formed_tokens=core.never_formed_tokens,
        observed_read=observed,
        price=price,
    )

    evidence = dict(core.evidence)
    evidence["never_formed_tokens"] = core.never_formed_tokens
    evidence["prev_model"] = prev.model
    evidence["cur_model"] = cur.model

    if (core.cause is Cause.OK and prev_fp.prefix == cur_fp.prefix
            and prev_r.aligned != cur_r.aligned):
        raise InternalError("정규 해시는 같은데 정렬 텍스트가 다릅니다", code="PG-X002")

    return PairVerdict(
        session_id=cur.session_id, prev_seq=prev.seq, cur_seq=cur.seq,
        cause=core.cause, kind=core.kind, block=core.block,
        divergence=core.divergence, confidence=core.confidence,
        evidence=evidence, prev_prefix_tokens=core.prev_prefix_tokens,
        matched_tokens=core.matched_tokens, lost_tokens=core.lost_tokens,
        never_formed_tokens=core.never_formed_tokens,
        lost_nano=loss.lost_nano, saved_nano=loss.saved_nano,
        never_formed_nano=loss.never_formed_nano,
        expected_read=core.matched_tokens, observed_read=observed,
        reconciliation=rec,
    )
