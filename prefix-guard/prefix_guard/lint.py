"""정적 린트 (§8) — 규칙 카탈로그 20개와 마스킹."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

from .canon import canon, content_text, esc, normalize_message, normalize_tool
from .models import (Cause, Finding, Fingerprints, PairVerdict, Policy, Rendered,
                     Severity, Snapshot)
from .tokens import estimate_tokens, min_token_state, resolve_min_tokens


@dataclass(frozen=True)
class Rule:
    rule_id: str
    name: str
    severity: Severity
    scope: str            # "record" | "pair"
    message: str
    hint: str | None = None


RULES: dict[str, Rule] = {}


def _rule(rule_id: str, name: str, severity: Severity, scope: str,
          message: str, hint: str | None = None) -> None:
    RULES[rule_id] = Rule(rule_id, name, severity, scope, message, hint)


_rule("PG-L101", "below-min-tokens", Severity.ERROR, "record",
      "접두가 최소 캐시 토큰 미만이라 캐시가 만들어지지 않습니다.",
      "정적 블록을 앞에 모아 1,024토큰 이상으로 만드세요.")
_rule("PG-L102", "dynamic-system-value", Severity.WARNING, "record",
      "시스템 프롬프트에 요청마다 달라지는 값이 있습니다.",
      "날짜·세션ID는 시스템 끝이 아니라 메시지 뒤로 옮기세요.")
_rule("PG-L103", "dynamic-tool-definition", Severity.WARNING, "record",
      "도구 정의에 요청마다 달라지는 값이 있습니다.",
      "도구 설명·스키마에 버전·날짜·UUID를 넣지 마세요.")
_rule("PG-L104", "tools-unsorted", Severity.WARNING, "record",
      "도구 순서가 정렬되어 있지 않습니다.",
      "도구는 항상 같은 정렬 순서로 보내세요.")
_rule("PG-L105", "tools-duplicate", Severity.ERROR, "record",
      "같은 이름의 도구가 두 번 이상 있습니다.",
      "중복 도구는 스키마·지문을 흔듭니다.")
_rule("PG-L106", "tool-schema-invalid", Severity.ERROR, "record",
      "도구 스키마가 유효하지 않습니다.",
      "스키마를 고치지 말고 도구를 하나 더 만드세요.")
_rule("PG-L107", "tool-choice-unknown", Severity.ERROR, "record",
      "tool_choice가 없는 도구를 지목합니다.",
      "tool_choice는 auto/none/required 또는 실제 이름이어야 합니다.")
_rule("PG-L108", "request-scoped-settings", Severity.INFO, "record",
      "설정에 요청마다 달라지는 키가 있습니다.",
      "요청별 값은 설정에 넣지 마세요.")
_rule("PG-L109", "no-cache-breakpoint", Severity.INFO, "record",
      "명시적 캐시 브레이크포인트가 없습니다.",
      "명시 캐시를 쓰면 브레이크포인트를 지정하세요.")
_rule("PG-L110", "mid-conversation-instruction", Severity.INFO, "record",
      "마지막이 아닌 메시지에 지시문이 있습니다.",
      "지시는 뒤에 붙이세요(중간 삽입 금지).")
_rule("PG-L201", "tools-removed", Severity.WARNING, "pair",
      "도구가 목록에서 빠졌습니다.",
      "도구를 빼지 말고 tool_choice=\"none\" 또는 allowed_tools로 막으세요.")
_rule("PG-L202", "unknown-cause", Severity.ERROR, "pair",
      "캐시 파괴 원인을 판정하지 못했습니다.", None)
_rule("PG-L203", "compaction-detected", Severity.WARNING, "pair",
      "대화가 압축/절단되었습니다.",
      "압축은 세션 경계에서만 하세요.")
_rule("PG-L204", "mid-insert-detected", Severity.WARNING, "pair",
      "대화 중간에 메시지가 삽입/수정되었습니다.",
      "추가 지시는 마지막 메시지 뒤에 붙이세요.")
_rule("PG-L205", "settings-mutation", Severity.WARNING, "pair",
      "설정(캐시 키 구성요소)이 바뀌었습니다.", None)
_rule("PG-L206", "ttl-expiry-suspected", Severity.WARNING, "pair",
      "접두는 같지만 TTL 만료로 캐시가 사라진 것으로 보입니다.",
      "TTL 안에 요청하거나 브레이크포인트를 확인하세요.")
_rule("PG-L207", "below-min-break", Severity.ERROR, "pair",
      "접두가 최소 토큰 미만이라 캐시가 애초에 만들어지지 않았습니다.",
      "정적 접두를 1,024토큰 이상으로 만드세요.")
_rule("PG-L208", "unexplained-miss", Severity.WARNING, "pair",
      "캐시가 유지되어야 하는데 읽히지 않았습니다.",
      "TTL·브레이크포인트·프로바이더 캐시 설정을 확인하세요.")
_rule("PG-L209", "partial-hit", Severity.WARNING, "pair",
      "캐시가 일부만 읽혔습니다.", None)
_rule("PG-L210", "model-switch", Severity.INFO, "pair",
      "모델이 바뀌었습니다.", None)

RECORD_RULES = tuple(sorted(k for k, v in RULES.items() if v.scope == "record"))
PAIR_RULES = tuple(sorted(k for k, v in RULES.items() if v.scope == "pair"))


@dataclass(frozen=True)
class RuleConfig:
    disabled: frozenset[str] = frozenset()
    enabled: frozenset[str] = frozenset()
    severity: Mapping[str, Severity] = field(default_factory=dict)
    max_per_rule: int = 50
    min_severity: Severity = Severity.INFO
    rules_file: str | None = None
    patterns: tuple[tuple[str, str, str], ...] = ()     # (id, regex, weight)

    def is_on(self, rule_id: str) -> bool:
        if rule_id in self.enabled:
            return True
        return rule_id not in self.disabled


# ------------------------------------------------------------------ 패턴

PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("P01", r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b", "high"),
    ("P02", r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b", "high"),
    ("P03", r"\d{4}년\s?\d{1,2}월\s?\d{1,2}일", "high"),
    ("P04", r"\b\d{1,2}:\d{2}(?::\d{2})?\b", "medium"),
    ("P05", r"\b1[6-9]\d{8}(?:\d{3})?\b", "high"),
    ("P06", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "high"),
    ("P07", r"\b[0-9a-f]{16,}\b", "high"),
    ("P08", r"(request|call|attempt|turn|step|요청|시도|턴)\s*#?\s*\d{1,6}\b", "high"),
    ("P09", r"(session|thread|trace|span|run|conversation)[_-]?id\s*[:=]\s*[A-Za-z0-9_-]{6,}", "high"),
    ("P10", r"\b(?:pid|port)\s*[:=]\s*\d{2,6}\b", "medium"),
    ("P11", r"\b(?:uptime|elapsed|latency|duration)\s*[:=]?\s*\d+(?:\.\d+)?\s*(?:ms|s|sec|초)\b", "medium"),
    ("P12", r"\bv\d+\.\d+\.\d+\b", "low"),
)
_WEIGHTS = {pid: weight for pid, _rx, weight in PATTERNS}
_COMPILED = tuple((pid, re.compile(rx), weight) for pid, rx, weight in PATTERNS)

_GRADES = (Severity.ERROR, Severity.WARNING, Severity.INFO)


def _downgrade(sev: Severity) -> Severity:
    order = {Severity.ERROR: Severity.WARNING, Severity.WARNING: Severity.INFO,
             Severity.INFO: Severity.INFO}
    return order[sev]


def pattern_scan(text: str, limits: int = 3) -> list[tuple[str, int, str]]:
    """앞에서부터 첫 매치만, 같은 패턴 최대 `limits`개."""
    found: list[tuple[str, int, str]] = []
    counts: dict[str, int] = {}
    for pid, rx, weight in _COMPILED:
        for match in rx.finditer(text[:65_536]):
            if counts.get(pid, 0) >= limits:
                break
            counts[pid] = counts.get(pid, 0) + 1
            found.append((pid, match.start(), weight))
    found.sort(key=lambda item: (item[1], item[0]))
    return found


MAX_EXTRA_PATTERNS = 200
MAX_EXTRA_PATTERN_CHARS = 4096


def compile_extra_patterns(specs: Iterable[Mapping[str, Any]]) -> tuple[tuple[str, str, str], ...]:
    from .errors import UsageError
    out: list[tuple[str, str, str]] = []
    for spec in specs:
        pid = str(spec.get("id", "")).strip()
        regex = str(spec.get("regex", ""))
        weight = str(spec.get("weight", "high"))
        if not pid or not regex:
            raise UsageError("--rules-file 항목에는 id와 regex가 필요합니다", code="PG-U006")
        if len(out) >= MAX_EXTRA_PATTERNS:
            # 사용자 규칙은 메시지마다 적용된다. 상한이 없으면 한 파일로 스캔 비용을 통제 불가능하게 만든다.
            raise UsageError("--rules-file 항목이 너무 많습니다(최대 %d개)" % MAX_EXTRA_PATTERNS,
                             code="PG-U006")
        if len(regex) > MAX_EXTRA_PATTERN_CHARS:
            raise UsageError("--rules-file 정규식이 너무 깁니다(%s, 최대 %d자)"
                             % (pid, MAX_EXTRA_PATTERN_CHARS), code="PG-U006")
        try:
            re.compile(regex)
        except re.error as exc:
            raise UsageError("--rules-file 정규식 오류(%s): %s" % (pid, exc), code="PG-U006")
        if weight not in ("high", "medium", "low"):
            raise UsageError("--rules-file weight는 high/medium/low입니다: %s" % pid,
                             code="PG-U006")
        out.append((pid, regex, weight))
    return tuple(out)


@lru_cache(maxsize=512)
def _compiled_extra(rx: str) -> re.Pattern[str] | None:
    """사용자 정규식을 한 번만 컴파일한다(메시지·레코드마다 재컴파일하던 비용 제거)."""
    try:
        return re.compile(rx)
    except re.error:
        return None


def scan_patterns(text: str, extra: tuple[tuple[str, str, str], ...] = ()) -> list[tuple[str, int, str]]:
    found = pattern_scan(text)
    window = text[:65_536]        # v1.1: ReDoS 노출면을 64 KiB로 제한한다(PLAN §18.2-13)
    for pid, rx, weight in extra:
        pattern = _compiled_extra(rx)
        if pattern is None:
            continue
        match = pattern.search(window)
        if match:
            found.append((pid, match.start(), weight))
    found.sort(key=lambda item: (item[1], item[0]))
    return found


# ------------------------------------------------------------------ 마스킹

_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),                     # Google API key
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),                 # GitHub token
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"),                # Slack token
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{2,}"),  # JWT
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),        # base64 blob
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),                 # 긴 hex 비밀·해시
]

_CONTROL_TABLE = {code: " " for code in range(0x00, 0x20)}
_CONTROL_TABLE[0x7F] = " "
_CONTROL_TABLE.update({code: " " for code in range(0x80, 0xA0)})


def mask(text: str, limit: int = 120) -> str:
    for pat in _SECRET_PATTERNS:
        text = pat.sub("<redacted>", text)
    text = text.translate(_CONTROL_TABLE)
    return text[:limit] + ("…" if len(text) > limit else "")


# ------------------------------------------------------------------ 도우미

def _code_point_key(name: str) -> str:
    return name.casefold()


_BREAKPOINT_KEYS = ("cache_control", "prompt_cache_options",
                    "prompt_cache_breakpoint", "cache_breakpoints")


def _has_breakpoint(snapshot: Snapshot) -> bool:
    def walk(value: Any) -> bool:
        if isinstance(value, Mapping):
            for key, inner in value.items():
                if key in _BREAKPOINT_KEYS:
                    return True
                if walk(inner):
                    return True
        elif isinstance(value, list):
            return any(walk(item) for item in value)
        return False
    return walk(snapshot.settings) or walk(list(snapshot.messages))


def _block_start(block: str, rendered: Rendered) -> int:
    return {"tools": 0, "system": rendered.aligned_tools_len,
            "messages": rendered.aligned_messages_start}[block]


def severity_for_position(block: str, offset: int, rendered: Rendered,
                          weight: str = "high") -> Severity:
    start = _block_start(block, rendered)
    affected = len(rendered.aligned) - (start + offset)
    ratio = affected / max(1, len(rendered.aligned))
    if ratio >= 0.20:
        sev = Severity.ERROR
    elif ratio >= 0.05:
        sev = Severity.WARNING
    else:
        sev = Severity.INFO
    if weight == "low":
        return Severity.INFO
    if weight == "medium":
        sev = _downgrade(sev)
    return sev


def _finding(rule_id: str, *, session: str | None, seq: int | None,
             block: str | None = None, offset: int | None = None,
             evidence: Mapping[str, Any] | None = None,
             severity: Severity | None = None,
             message: str | None = None) -> Finding:
    rule = RULES[rule_id]
    return Finding(rule_id=rule_id, severity=severity or rule.severity,
                   message=message or rule.message, hint=rule.hint,
                   session_id=session, seq=seq, block=block, offset=offset,
                   evidence=dict(evidence or {}))


# ------------------------------------------------------------------ 레코드 규칙

def lint_snapshot(snapshot: Snapshot, *, policy: Policy,
                  rendered: Rendered | None = None,
                  fingerprints: Fingerprints | None = None,
                  config: RuleConfig | None = None,
                  include_snippets: bool = False) -> list[Finding]:
    from .canon import fingerprints as make_fp, render as make_render
    config = config or RuleConfig()
    rendered = rendered or make_render(snapshot)
    fp = fingerprints or make_fp(snapshot, rendered, policy)
    out: list[Finding] = []
    session, seq = snapshot.session_id, snapshot.seq

    est = estimate_tokens(rendered.aligned, policy.chars_per_token)
    provider = snapshot.usage.provider if snapshot.usage else None
    min_tokens, _warn = resolve_min_tokens(snapshot.model, provider, policy)
    state = min_token_state(est, min_tokens)

    # L101
    if config.is_on("PG-L101") and state != "above":
        sev = Severity.ERROR if state == "below" else Severity.WARNING
        out.append(_finding("PG-L101", session=session, seq=seq, block="messages",
                            offset=0, severity=sev,
                            evidence={"state": state, "lower": est.lower,
                                      "upper": est.upper, "min_tokens": min_tokens}))

    # L102 — 시스템의 동적 값
    if config.is_on("PG-L102"):
        system_text = esc(rendered.aligned[rendered.aligned_tools_len:
                                           rendered.aligned_messages_start])
        for pid, pos, weight in scan_patterns(system_text, config.patterns)[:6]:
            out.append(_finding("PG-L102", session=session, seq=seq, block="system",
                                offset=pos,
                                severity=severity_for_position("system", pos, rendered, weight),
                                evidence={"pattern_id": pid, "offset": pos,
                                          "affected_ratio": round(
                                              (len(rendered.aligned)
                                               - (rendered.aligned_tools_len + pos))
                                              / max(1, len(rendered.aligned)), 4),
                                          "affected_tokens": estimate_tokens(
                                              rendered.aligned[rendered.aligned_tools_len
                                                               + pos:],
                                              policy.chars_per_token).point}))
    # L103 — 도구 정의의 동적 값
    if config.is_on("PG-L103"):
        offset = 0
        for index, tool in enumerate(snapshot.tools):
            body = canon(normalize_tool(tool))
            name = normalize_tool(tool)["name"]
            for pid, pos, weight in scan_patterns(body, config.patterns)[:4]:
                evidence: dict[str, Any] = {"tool_index": index, "tool_name": name,
                                            "pattern_id": pid, "offset": offset + 1 + pos}
                if include_snippets:
                    evidence["snippet"] = mask(body[max(0, pos - 20):pos + 40])
                out.append(_finding("PG-L103", session=session, seq=seq, block="tools",
                                    offset=offset + 1 + pos,
                                    severity=severity_for_position("tools", offset + 1 + pos,
                                                                   rendered, weight),
                                    evidence=evidence))
            offset += 1 + len(body)

    tools = [normalize_tool(t) for t in snapshot.tools]
    names = [str(t.get("name", "")) for t in tools]

    # L104 — 정렬
    if config.is_on("PG-L104") and len(names) >= 2:
        ordered = sorted(names, key=_code_point_key)
        inversion = next((i for i in range(len(names)) if names[i] != ordered[i]), None)
        if inversion is not None:
            from .canon import digest
            out.append(_finding("PG-L104", session=session, seq=seq, block="tools",
                                offset=0, evidence={"first_inversion": inversion,
                                                    "names_hash": digest(
                                                        canon(names))}))

    # L105 — 중복
    if config.is_on("PG-L105"):
        seen: dict[str, int] = {}
        for name in names:
            key = name.casefold()
            seen[key] = seen.get(key, 0) + 1
        for key, count in sorted(seen.items()):
            if count > 1:
                out.append(_finding("PG-L105", session=session, seq=seq, block="tools",
                                    evidence={"name": key, "count": count}))

    # L106 — 스키마
    if config.is_on("PG-L106"):
        for index, tool in enumerate(tools):
            problem, severity, key_name = _schema_problem(tool)
            if problem:
                evidence = {"tool_name": tool.get("name", ""), "problem": problem}
                if include_snippets and key_name:
                    evidence["snippet"] = mask(key_name)
                out.append(_finding("PG-L106", session=session, seq=seq, block="tools",
                                    severity=severity, evidence=evidence))

    # L107 — tool_choice
    if config.is_on("PG-L107"):
        choice = snapshot.settings.get("tool_choice") if isinstance(snapshot.settings, Mapping) else None
        target = None
        if isinstance(choice, str):
            target = choice
        elif isinstance(choice, Mapping) and isinstance(choice.get("name"), str):
            target = choice["name"]
        if target is not None and target not in ("auto", "none", "required", "any"):
            if target not in names:
                out.append(_finding("PG-L107", session=session, seq=seq, block="settings",
                                    evidence={"tool_choice": target}))

    # L108 — 요청별 설정
    if config.is_on("PG-L108") and isinstance(snapshot.settings, Mapping):
        per_request = {"seed", "nonce", "request_id", "requestId", "timestamp", "now"}
        keys = sorted(k for k in snapshot.settings if k in per_request)
        if keys:
            out.append(_finding("PG-L108", session=session, seq=seq, block="settings",
                                evidence={"keys": keys}))

    # L109 — 브레이크포인트
    if config.is_on("PG-L109") and state == "above" and not _has_breakpoint(snapshot):
        out.append(_finding("PG-L109", session=session, seq=seq, block="messages",
                            offset=0, evidence={"prefix_tokens": est.point,
                                                "checked_keys": list(_BREAKPOINT_KEYS)}))

    # L110 — 중간 지시
    if config.is_on("PG-L110"):
        rx = re.compile(r"^\s*(추가\s*지시|지시\s*:|IMPORTANT\s*:|NOTE\s*:|Instruction\s*:|#\s*지시)")
        for index, message in enumerate(snapshot.messages[:-1]):
            role = str(message.get("role", "")) if isinstance(message, Mapping) else ""
            if role not in ("user", "system"):
                continue
            body = content_text(normalize_message(message).get("content"))
            if rx.match(body):
                out.append(_finding("PG-L110", session=session, seq=seq, block="messages",
                                    offset=rendered.aligned_messages_start
                                    + rendered.msg_starts[index] if index < len(rendered.msg_starts)
                                    else None,
                                    evidence={"msg_index": index, "pattern_id": "instruction"}))

    return out


def _schema_problem(tool: Mapping[str, Any]) -> tuple[str | None, Severity, str | None]:
    schema = tool.get("schema")
    if schema is None:
        return None, Severity.INFO, None
    if not isinstance(schema, Mapping):
        return "schema_not_object", Severity.ERROR, None
    root_type = schema.get("type")
    if root_type is not None and root_type != "object":
        return "root_type", Severity.ERROR, None
    props = schema.get("properties")
    if props is not None and not isinstance(props, Mapping):
        return "properties_not_object", Severity.ERROR, None
    required = schema.get("required")
    if required is not None:
        if not isinstance(required, list) or any(not isinstance(x, str) for x in required):
            return "required_not_list", Severity.ERROR, None
        missing = [name for name in required
                   if not isinstance(props, Mapping) or name not in props]
        if missing:
            return "required_not_in_properties", Severity.ERROR, missing[0]
    if isinstance(props, Mapping):
        for key in props:
            if _unstable_key(str(key)):
                return "unstable_key", Severity.WARNING, str(key)
    return None, Severity.INFO, None


def _unstable_key(key: str) -> bool:
    if not key:
        return True
    for ch in key:
        if ch.isspace() or ord(ch) < 0x20:
            return True
        if ord(ch) > 0x7F and ch.isalpha():
            return True
    return False


# ------------------------------------------------------------------ 쌍 규칙

def lint_pair(verdict: PairVerdict) -> list[Finding]:
    out: list[Finding] = []
    session, seq = verdict.session_id, verdict.cur_seq
    cause = verdict.cause
    ev = verdict.evidence

    if cause is Cause.TOOLS_ORDER and verdict.kind in ("remove", "add+remove"):
        out.append(_finding("PG-L201", session=session, seq=seq, block="tools",
                            evidence={"removed": ev.get("removed", []),
                                      "removed_count": ev.get("removed_count", 0)}))
    if cause is Cause.UNKNOWN:
        out.append(_finding("PG-L202", session=session, seq=seq,
                            evidence={"hashes": {"prefix": verdict.evidence.get("prefix", "")}}))
    if cause is Cause.COMPACTION:
        out.append(_finding("PG-L203", session=session, seq=seq, block="messages",
                            offset=verdict.divergence.offset,
                            evidence={"kind": verdict.kind,
                                      "msg_index": ev.get("msg_index", verdict.divergence.msg_index),
                                      "shrink_ratio": ev.get("shrink_ratio")}))
    if cause is Cause.MID_INSERT:
        out.append(_finding("PG-L204", session=session, seq=seq, block="messages",
                            offset=verdict.divergence.offset,
                            evidence={"kind": verdict.kind,
                                      "msg_index": verdict.divergence.msg_index}))
    if cause is Cause.SETTINGS_MUTATION:
        out.append(_finding("PG-L205", session=session, seq=seq, block="settings",
                            evidence={"settings_keys": ev.get("settings_keys", [])}))
    if cause is Cause.TTL_EXPIRY:
        out.append(_finding("PG-L206", session=session, seq=seq, block=None,
                            evidence={"gap_sec": ev.get("gap_sec"),
                                      "ttl_sec": ev.get("ttl_sec")}))
    if cause is Cause.BELOW_MIN_TOKENS:
        out.append(_finding("PG-L207", session=session, seq=seq,
                            evidence={"prior_cause": ev.get("prior_cause"),
                                      "min_tokens": ev.get("min_tokens")}))
    if verdict.reconciliation.value == "unexplained-miss":
        out.append(_finding("PG-L208", session=session, seq=seq,
                            evidence={"expected_read": verdict.expected_read,
                                      "observed_read": verdict.observed_read}))
    if verdict.reconciliation.value == "partial-hit":
        out.append(_finding("PG-L209", session=session, seq=seq,
                            evidence={"expected_read": verdict.expected_read,
                                      "observed_read": verdict.observed_read}))
    if cause is Cause.MODEL_SWITCH:
        out.append(_finding("PG-L210", session=session, seq=seq, block="model",
                            evidence={"prev_model": ev.get("prev_model"),
                                      "cur_model": ev.get("cur_model")}))
    return out


# ------------------------------------------------------------------ 설정 적용

def apply_rules(findings: Sequence[Finding], config: RuleConfig) -> tuple[list[Finding], int]:
    """규칙 on/off·severity 덮기·규칙별 상한. (남은 목록, 억제 수)를 돌려준다."""
    kept: list[Finding] = []
    per_rule: dict[str, int] = {}
    suppressed = 0
    for item in findings:
        if not config.is_on(item.rule_id):
            continue
        severity = config.severity.get(item.rule_id, item.severity)
        item = replace(item, severity=severity)
        count = per_rule.get(item.rule_id, 0)
        if count >= max(1, config.max_per_rule):
            suppressed += 1
            continue
        per_rule[item.rule_id] = count + 1
        kept.append(item)
    return kept, suppressed


def filter_for_display(findings: Sequence[Finding],
                       config: RuleConfig) -> tuple[list[Finding], int]:
    """`--min-severity`는 **출력**에만 적용한다(게이트는 전체로 판정 — 감사 m18)."""
    kept = [f for f in findings if f.severity.rank >= config.min_severity.rank]
    return kept, len(findings) - len(kept)
