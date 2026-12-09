"""규칙 팩 로드·검증·ReDoS 안전 검사 (§5).

규칙은 **데이터**다(`hobble_audit/data/patterns.json`). 이 모듈은 그 데이터를
검증하고 컴파일할 뿐, 판정 로직을 갖지 않는다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .errors import ValidationError
from .models import (
    NO_NUMERIC_PRIOR_LABEL, PRIOR_LABEL, Confidence, Guard, Pattern, Prior,
    Recommendation, Rule, RulePack,
)

PACK_SCHEMA = "hobble-rules/1"
PACK_VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.\d+$")

KNOWN_RULES: tuple[str, ...] = (
    "verify-ritual", "per-call-reviewer", "fixed-process", "forced-delegation",
    "budget-signal", "reasoning-scaffold", "booster", "narrow-overlap",
)

SIMPLE_DETECTORS = frozenset({
    "line_regex", "para_regex", "numbered_steps", "json_hooks",
    "json_budget", "tool_descriptions",
})
ALLOWED_DETECTORS = frozenset({
    "line_regex", "para_regex", "numbered_steps", "json_hooks",
    "json_budget", "tool_descriptions",
    "line_regex+json_hooks", "json_budget+line_regex", "numbered_steps+para_regex",
})
ALLOWED_UNITS = frozenset({"line", "sentence", "paragraph", "block", "json", "tool-list"})
GUARD_SCOPES = frozenset({"line", "sentence", "paragraph", "block", "file",
                          "frontmatter", "json", "after", "span"})
STRUCTURAL_PLACEHOLDER = "$^"

RULE_KEYS = frozenset({
    "rule_id", "title_ko", "anti_pattern_en", "detector", "unit",
    "confidence_ceiling", "patterns", "guards", "min_signals", "recommendation",
    "advice", "prior", "kinds", "max_span_chars", "params",
})
PATTERN_KEYS = frozenset({"id", "regex", "flags", "note", "min_occurrences"})
GUARD_KEYS = frozenset({"id", "scope", "regex", "json_path", "value_regex", "why",
                        "downgrade_to", "all_of", "after_chars", "structural"})
PRIOR_KEYS = frozenset({"label", "cost_delta_pct", "quality", "source"})
TOP_KEYS = frozenset({"schema", "version", "updated_at", "rules"})

_COMMON_PARAM_KEYS = frozenset({"requires", "supporting_signals", "guards_off"})
PARAM_KEYS: dict[str, frozenset[str]] = {
    "numbered_steps": frozenset({"min_steps", "high_steps", "step_regex",
                                 "process_verb_regex", "checklist_max"}),
    "json_hooks": frozenset({"wildcard_matchers", "reviewer_regex"}),
    "json_budget": frozenset({"key_regex", "context_regex", "small_max",
                              "hard_floor", "clock_keys"}),
    "tool_descriptions": frozenset({"keys", "min_chars", "medium", "high",
                                    "max_tools", "max_desc_chars", "max_pairs"}),
}
EXTRA_PARAM_KEYS = frozenset({"mcp_keys", "names"})

_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


# --------------------------------------------------------------------------
# ReDoS 안전 검사 (§5.3)
# --------------------------------------------------------------------------
def _parse_brace(s: str, i: int) -> tuple[int, int | None, int | None, bool] | None:
    m = re.match(r"\{(\d+)(,(\d*))?\}", s[i:])
    if not m:
        return None
    if m.group(2) is None:
        mn = mx = int(m.group(1))
        return i + m.end(), mn, mx, False
    mn = int(m.group(1))
    raw = m.group(3)
    if raw == "":
        return i + m.end(), mn, None, True
    return i + m.end(), mn, int(raw), False


def _skip_class(s: str, i: int) -> int:
    """`[` ... `]` 를 건너뛴 다음 위치를 돌려준다."""
    j = i + 1
    if j < len(s) and s[j] == "^":
        j += 1
    if j < len(s) and s[j] == "]":
        j += 1
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == "]":
            return j + 1
        j += 1
    return len(s)


_INLINE_FLAGS = re.compile(r"\(\?[aiLmsux]*(?:-[aiLmsux]+)?\)")

# 중첩 유한 수량자의 허용 반복 곱(§5.3 S4 확장).
_MAX_BOUNDED_PRODUCT = 25


def validate_pattern_safety(regex: str) -> list[str]:
    """위험 요소 코드 목록을 돌려준다(빈 리스트 = 통과)."""
    problems: list[str] = []
    if len(regex) > 512:
        problems.append("S7")
    frames: list[dict[str, Any]] = [{"inner_quant": False, "inner_unbounded": False,
                                     "has_alt": False, "bound": 1}]
    dot_star = 0
    brace_budget = 0
    last_was_quant = False
    i = 0
    n = len(regex)
    depth_max = 1
    while i < n:
        c = regex[i]
        if c == "\\":
            nxt = regex[i + 1] if i + 1 < n else ""
            if nxt.isdigit() and nxt != "0":
                problems.append("S1")
            i += 2
            last_was_quant = False
            continue
        if c == "[":
            i = _skip_class(regex, i)
            last_was_quant = False
            continue
        if c == "(":
            m = _INLINE_FLAGS.match(regex, i)
            if m:
                i = m.end()
                last_was_quant = False
                continue
            if regex.startswith("(?P=", i):
                problems.append("S1")
                close = regex.find(")", i)
                i = n if close < 0 else close + 1
                last_was_quant = False
                continue
            if regex.startswith(("(?=", "(?!", "(?<=", "(?<!"), i):
                problems.append("S2")
            if regex.startswith("(?:", i) or regex.startswith("(?P<", i):
                i = regex.index(":", i) + 1 if regex.startswith("(?:", i) else i + 1
                frames.append({"inner_quant": False, "inner_unbounded": False,
                               "has_alt": False, "bound": 1})
                depth_max = max(depth_max, len(frames))
                last_was_quant = False
                continue
            frames.append({"inner_quant": False, "inner_unbounded": False,
                           "has_alt": False, "bound": 1})
            depth_max = max(depth_max, len(frames))
            i += 1
            last_was_quant = False
            continue
        if c == ")":
            frame = frames.pop() if len(frames) > 1 else frames[0]
            i += 1
            quant: tuple[bool, bool] | None = None  # (present, unbounded)
            bound_max: int | None = None
            if i < n and regex[i] in "*+?":
                quant = (True, regex[i] in "*+")
                i += 1
            elif i < n and regex[i] == "{":
                parsed = _parse_brace(regex, i)
                if parsed:
                    end, _mn, mx, unbounded = parsed
                    if mx is not None:
                        brace_budget += mx
                        bound_max = mx
                    quant = (True, unbounded)
                    i = end
            if quant is not None:
                present, unbounded = quant
                if frame["has_alt"] and unbounded:
                    problems.append("S5")
                if frame["inner_quant"] and unbounded:
                    problems.append("S4")
                # 유한 상한의 중첩도 반복 곱이 크면 지수적 백트래킹이 된다.
                # `(a{1,40}){1,40}` → 40×40=1600(S4), 정본 `(\s+[A-Z]{4,}){1,3}`
                # → 4×3=12(허용). 무한 상한은 위의 inner_unbounded가 잡는다.
                if bound_max is not None:
                    product = bound_max * max(1, int(frame.get("bound", 1)))
                    if product > _MAX_BOUNDED_PRODUCT:
                        problems.append("S4")
                    frame["bound"] = max(int(frame.get("bound", 1)), product)
            parent = frames[-1]
            parent["inner_quant"] = (parent["inner_quant"]
                                     or frame["inner_quant"] or quant is not None)
            parent["inner_unbounded"] = (parent["inner_unbounded"]
                                         or frame["inner_unbounded"]
                                         or bool(quant and quant[1]))
            parent["bound"] = max(int(parent.get("bound", 1)),
                                  int(frame.get("bound", 1)))
            last_was_quant = quant is not None
            continue
        if c == "|":
            frames[-1]["has_alt"] = True
            last_was_quant = False
            i += 1
            continue
        if c in "*+?":
            if last_was_quant:
                problems.append("S3")
            frames[-1]["inner_quant"] = True
            if c in "*+":
                frames[-1]["inner_unbounded"] = True
            last_was_quant = True
            i += 1
            continue
        if c == "{":
            parsed = _parse_brace(regex, i)
            if parsed:
                end, _mn, mx, unbounded = parsed
                if mx is not None:
                    brace_budget += mx
                    frames[-1]["bound"] = max(int(frames[-1].get("bound", 1)), mx)
                if last_was_quant:
                    problems.append("S3")
                frames[-1]["inner_quant"] = True
                if unbounded:
                    frames[-1]["inner_unbounded"] = True
                last_was_quant = True
                i = end
                continue
            last_was_quant = False
            i += 1
            continue
        if c == "." and i + 1 < n and regex[i + 1] in "*+":
            dot_star += 1
        last_was_quant = False
        i += 1
    if dot_star >= 2:
        problems.append("S6")
    if depth_max > 4:
        problems.append("S7")
    if brace_budget > 4000:
        problems.append("S8")
    return problems


def _flags(flags: Iterable[str]) -> int:
    out = 0
    for f in flags:
        out |= _FLAG_MAP[f]
    return out


# --------------------------------------------------------------------------
# 컴파일 결과
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class CompiledPattern:
    pattern: Pattern
    regex: re.Pattern[str] | None
    structural: bool


@dataclass(frozen=True)
class CompiledGuard:
    guard: Guard
    regex: re.Pattern[str] | None
    value_regex: re.Pattern[str] | None
    all_of: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class CompiledRule:
    rule: Rule
    patterns: tuple[CompiledPattern, ...]
    guards: tuple[CompiledGuard, ...]

    def params(self, key: str, default: Any = None) -> Any:
        return self.rule.params.get(key, default)


def compile_rule(rule: Rule) -> CompiledRule:
    pats: list[CompiledPattern] = []
    for p in rule.patterns:
        if p.regex == STRUCTURAL_PLACEHOLDER:
            pats.append(CompiledPattern(p, None, True))
        else:
            pats.append(CompiledPattern(p, re.compile(p.regex, _flags(p.flags)), False))
    guards: list[CompiledGuard] = []
    for g in rule.guards:
        grx = re.compile(g.regex, re.IGNORECASE) if g.regex else None
        vrx = re.compile(g.value_regex, re.IGNORECASE) if g.value_regex else None
        allo = tuple(re.compile(x, re.IGNORECASE) for x in g.all_of)
        guards.append(CompiledGuard(g, grx, vrx, allo))
    return CompiledRule(rule, tuple(pats), tuple(guards))


# --------------------------------------------------------------------------
# 검증
# --------------------------------------------------------------------------
def _require(cond: bool, code: str, message: str, *, detail: Any = None) -> None:
    if not cond:
        raise ValidationError(message, code=code, detail=detail)


def _check_safety(regex: str, label: str) -> None:
    problems = validate_pattern_safety(regex)
    if problems:
        raise ValidationError(
            f"정규식 안전 검사 실패({label}): {', '.join(sorted(set(problems)))}",
            code="HA-V002",
            detail={"regex": regex[:200], "codes": sorted(set(problems))},
            hint="고정 문자열 + 짧은 문자 클래스로 다시 쓰세요(lookaround·역참조·중첩 수량자 금지).")


def _validate_prior(raw: Any) -> Prior | None:
    if raw is None:
        return None
    _require(isinstance(raw, dict), "HA-V001", "prior는 객체 또는 null이어야 합니다")
    unknown = set(raw) - PRIOR_KEYS
    _require(not unknown, "HA-V001", f"prior에 알 수 없는 키: {sorted(unknown)}")
    label = raw.get("label")
    _require(isinstance(label, str) and label.strip() != "", "HA-V001",
             "prior.label은 비어 있지 않은 문자열이어야 합니다")
    _require(label in (PRIOR_LABEL, NO_NUMERIC_PRIOR_LABEL), "HA-V001",
             "prior.label은 정해진 라벨 문자열이어야 합니다(라벨 없는 수치 금지)",
             detail={"label": label})
    cost = raw.get("cost_delta_pct")
    if cost is not None:
        _require(isinstance(cost, (int, float)) and not isinstance(cost, bool),
                 "HA-V001", "prior.cost_delta_pct는 숫자 또는 null")
    quality = raw.get("quality")
    _require(quality is None or isinstance(quality, str), "HA-V001",
             "prior.quality는 문자열 또는 null")
    source = raw.get("source")
    _require(isinstance(source, str) and source.strip() != "", "HA-V001",
             "prior.source는 비어 있지 않은 문자열이어야 합니다")
    return Prior(label=label, cost_delta_pct=None if cost is None else float(cost),
                 quality=quality, source=source)


def _validate_pattern(raw: Any, rule_id: str, seen: set[str]) -> Pattern:
    _require(isinstance(raw, dict), "HA-V001", f"{rule_id}: pattern은 객체여야 합니다")
    unknown = set(raw) - PATTERN_KEYS
    _require(not unknown, "HA-V001", f"{rule_id}: pattern 알 수 없는 키 {sorted(unknown)}")
    pid = raw.get("id")
    _require(isinstance(pid, str) and re.fullmatch(r"[a-z0-9-]{3,40}", pid) is not None,
             "HA-V001", f"{rule_id}: pattern id 형식 오류({pid!r})")
    _require(pid not in seen, "HA-V001", f"{rule_id}: pattern id 중복({pid})")
    seen.add(pid)
    regex = raw.get("regex")
    _require(isinstance(regex, str) and regex != "", "HA-V001",
             f"{rule_id}/{pid}: regex는 비어 있지 않은 문자열")
    flags = raw.get("flags", [])
    _require(isinstance(flags, list) and all(isinstance(f, str) for f in flags),
             "HA-V001", f"{rule_id}/{pid}: flags는 문자열 배열")
    bad = [f for f in flags if f not in _FLAG_MAP]
    _require(not bad, "HA-V002", f"{rule_id}/{pid}: 허용되지 않는 flag {bad}")
    note = raw.get("note", "")
    _require(isinstance(note, str), "HA-V001", f"{rule_id}/{pid}: note는 문자열")
    moc = raw.get("min_occurrences", 1)
    _require(isinstance(moc, int) and not isinstance(moc, bool) and 1 <= moc <= 20,
             "HA-V001", f"{rule_id}/{pid}: min_occurrences는 1~20 정수")
    if regex != STRUCTURAL_PLACEHOLDER:
        _check_safety(regex, f"{rule_id}/{pid}")
        try:
            re.compile(regex, _flags(flags))
        except re.error as exc:
            raise ValidationError(f"{rule_id}/{pid}: 정규식 컴파일 실패 — {exc}",
                                  code="HA-V002", detail={"regex": regex}) from exc
    return Pattern(id=pid, regex=regex, flags=tuple(flags), note=note,
                   min_occurrences=moc)


def _validate_guard(raw: Any, rule_id: str, seen: set[str]) -> Guard:
    _require(isinstance(raw, dict), "HA-V001", f"{rule_id}: guard는 객체여야 합니다")
    unknown = set(raw) - GUARD_KEYS
    _require(not unknown, "HA-V001", f"{rule_id}: guard 알 수 없는 키 {sorted(unknown)}")
    gid = raw.get("id")
    _require(isinstance(gid, str) and re.fullmatch(r"[a-z0-9-]{3,60}", gid) is not None,
             "HA-V001", f"{rule_id}: guard id 형식 오류({gid!r})")
    _require(gid not in seen, "HA-V001", f"{rule_id}: guard id 중복({gid})")
    seen.add(gid)
    scope = raw.get("scope")
    _require(scope in GUARD_SCOPES, "HA-V001", f"{rule_id}/{gid}: scope 오류({scope!r})")
    regex = raw.get("regex")
    _require(regex is None or isinstance(regex, str), "HA-V001",
             f"{rule_id}/{gid}: regex는 문자열")
    json_path = raw.get("json_path")
    value_regex = raw.get("value_regex")
    all_of = raw.get("all_of", [])
    _require(isinstance(all_of, list) and all(isinstance(x, str) for x in all_of),
             "HA-V001", f"{rule_id}/{gid}: all_of는 문자열 배열")
    structural = bool(raw.get("structural", False))
    has_matcher = bool(regex) or (bool(json_path) and bool(value_regex)) \
        or bool(all_of) or structural
    _require(has_matcher, "HA-V001",
             f"{rule_id}/{gid}: 가드에 매처가 없습니다(모든 후보를 조용히 지운다)")
    if scope == "json" and not structural:
        _require(bool(json_path) and bool(value_regex), "HA-V001",
                 f"{rule_id}/{gid}: json scope는 json_path+value_regex가 필요합니다")
    why = raw.get("why", "")
    _require(isinstance(why, str), "HA-V001", f"{rule_id}/{gid}: why는 문자열")
    downgrade = raw.get("downgrade_to")
    _require(downgrade is None or downgrade == "low", "HA-V001",
             f"{rule_id}/{gid}: downgrade_to는 null 또는 'low'")
    after_chars = raw.get("after_chars")
    if after_chars is not None:
        _require(isinstance(after_chars, int) and not isinstance(after_chars, bool)
                 and 1 <= after_chars <= 500, "HA-V001",
                 f"{rule_id}/{gid}: after_chars는 1~500 정수")
    if regex:
        _check_safety(regex, f"{rule_id}/{gid}")
        try:
            re.compile(regex, re.IGNORECASE)
        except re.error as exc:
            raise ValidationError(f"{rule_id}/{gid}: 정규식 컴파일 실패 — {exc}",
                                  code="HA-V002", detail={"regex": regex}) from exc
    for extra in all_of:
        _check_safety(extra, f"{rule_id}/{gid}/all_of")
        try:
            re.compile(extra, re.IGNORECASE)
        except re.error as exc:
            raise ValidationError(f"{rule_id}/{gid}: all_of 정규식 오류 — {exc}",
                                  code="HA-V002") from exc
    if value_regex:
        _check_safety(value_regex, f"{rule_id}/{gid}/value_regex")
        try:
            re.compile(value_regex, re.IGNORECASE)
        except re.error as exc:
            raise ValidationError(f"{rule_id}/{gid}: value_regex 오류 — {exc}",
                                  code="HA-V002") from exc
    return Guard(id=gid, scope=scope, regex=regex, json_path=json_path,
                 value_regex=value_regex, why=why, downgrade_to=downgrade,
                 all_of=tuple(all_of), after_chars=after_chars,
                 structural=structural)


def _validate_params(raw: Any, detector: str, rule_id: str) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if raw is None:
        return params
    _require(isinstance(raw, dict), "HA-V001", f"{rule_id}: params는 객체")
    allowed: set[str] = set(_COMMON_PARAM_KEYS) | set(EXTRA_PARAM_KEYS)
    for part in detector.split("+"):
        allowed |= set(PARAM_KEYS.get(part, frozenset()))
    unknown = set(raw) - allowed
    _require(not unknown, "HA-V001", f"{rule_id}: params 알 수 없는 키 {sorted(unknown)}")
    if "requires" in raw:
        req = raw["requires"]
        _require(isinstance(req, list) and all(isinstance(x, str) for x in req),
                 "HA-V001", f"{rule_id}: params.requires는 문자열 배열")
        for rx in req:
            _check_safety(rx, f"{rule_id}/requires")
            try:
                re.compile(rx, re.IGNORECASE)
            except re.error as exc:
                raise ValidationError(f"{rule_id}: requires 정규식 오류 — {exc}",
                                      code="HA-V002") from exc
    if "supporting_signals" in raw:
        sup = raw["supporting_signals"]
        _require(isinstance(sup, list) and all(isinstance(x, str) for x in sup),
                 "HA-V001", f"{rule_id}: supporting_signals는 문자열 배열")
    if "guards_off" in raw:
        off = raw["guards_off"]
        _require(isinstance(off, list) and all(isinstance(x, str) for x in off),
                 "HA-V001", f"{rule_id}: guards_off는 문자열 배열")
    return dict(raw)


def _validate_rule(raw: Any, seen_rules: set[str], allow_extra: bool) -> Rule:
    _require(isinstance(raw, dict), "HA-V001", "rule은 객체여야 합니다")
    unknown = set(raw) - RULE_KEYS
    _require(not unknown, "HA-V001", f"rule 알 수 없는 키 {sorted(unknown)}")
    rule_id = raw.get("rule_id")
    _require(isinstance(rule_id, str) and rule_id != "", "HA-V001", "rule_id 누락")
    if rule_id not in KNOWN_RULES:
        _require(allow_extra, "HA-V003", f"알 수 없는 rule_id: {rule_id}",
                 detail={"rule_id": rule_id})
    _require(rule_id not in seen_rules, "HA-V001", f"rule_id 중복: {rule_id}")
    seen_rules.add(rule_id)
    title = raw.get("title_ko")
    _require(isinstance(title, str) and 1 <= len(title) <= 80, "HA-V001",
             f"{rule_id}: title_ko는 1~80자")
    anti = raw.get("anti_pattern_en")
    _require(isinstance(anti, str) and anti.strip() != "", "HA-V001",
             f"{rule_id}: anti_pattern_en 누락")
    detector = raw.get("detector")
    _require(detector in ALLOWED_DETECTORS, "HA-V001",
             f"{rule_id}: 허용되지 않는 detector({detector!r})")
    unit = raw.get("unit")
    _require(unit in ALLOWED_UNITS, "HA-V001", f"{rule_id}: unit 오류({unit!r})")
    ceiling_raw = raw.get("confidence_ceiling")
    _require(ceiling_raw in ("high", "medium", "low"), "HA-V001",
             f"{rule_id}: confidence_ceiling 오류({ceiling_raw!r})")
    rec_raw = raw.get("recommendation")
    _require(rec_raw in ("rewrite", "remove", "measure"), "HA-V001",
             f"{rule_id}: recommendation 오류({rec_raw!r})")
    advice = raw.get("advice")
    _require(isinstance(advice, str) and 10 <= len(advice) <= 400, "HA-V001",
             f"{rule_id}: advice는 10~400자")
    ms = raw.get("min_signals", 1)
    _require(isinstance(ms, int) and not isinstance(ms, bool) and 1 <= ms <= 5,
             "HA-V001", f"{rule_id}: min_signals는 1~5 정수")
    kinds = raw.get("kinds", [])
    _require(isinstance(kinds, list), "HA-V001", f"{rule_id}: kinds는 배열")
    if rule_id != "budget-signal":
        _require(not kinds, "HA-V001", f"{rule_id}: kinds는 budget-signal 전용입니다")
    else:
        _require(set(kinds) <= {"undersized", "no-clock"}, "HA-V001",
                 f"{rule_id}: kinds 값 오류 {kinds}")
    span = raw.get("max_span_chars", 400)
    _require(isinstance(span, int) and not isinstance(span, bool) and 40 <= span <= 2000,
             "HA-V001", f"{rule_id}: max_span_chars는 40~2000 정수")
    patterns_raw = raw.get("patterns", [])
    _require(isinstance(patterns_raw, list), "HA-V001", f"{rule_id}: patterns는 배열")
    needs_patterns = any(x in detector for x in ("line_regex", "para_regex", "numbered_steps"))
    _require(not needs_patterns or len(patterns_raw) >= 1, "HA-V001",
             f"{rule_id}: {detector} 규칙에는 patterns가 1개 이상 필요합니다")
    seen_ids: set[str] = set()
    patterns = tuple(_validate_pattern(p, rule_id, seen_ids) for p in patterns_raw)
    guards_raw = raw.get("guards", [])
    _require(isinstance(guards_raw, list), "HA-V001", f"{rule_id}: guards는 배열")
    seen_guards: set[str] = set()
    guards = tuple(_validate_guard(g, rule_id, seen_guards) for g in guards_raw)
    prior = _validate_prior(raw.get("prior"))
    params = _validate_params(raw.get("params"), detector, rule_id)
    return Rule(rule_id=rule_id, title_ko=title, anti_pattern_en=anti,
                detector=detector, unit=unit,
                confidence_ceiling=Confidence(ceiling_raw),
                patterns=patterns, guards=guards, min_signals=ms,
                recommendation=Recommendation(rec_raw), advice=advice,
                prior=prior, kinds=tuple(kinds), max_span_chars=span,
                params=params)


def default_pack_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "patterns.json"


def resolve_pack_path(path: Path | None = None, *, root: Path | None = None,
                      env: Mapping[str, str] | None = None) -> tuple[Path, list[str]]:
    """해석 순서(위가 이김): --rules → HOBBLE_RULES → <root>/rules/patterns.json → 정본."""
    warnings: list[str] = []
    if path is not None:
        return Path(path), warnings
    env = env if env is not None else {}
    env_value = env.get("HOBBLE_RULES")
    if env_value:
        warnings.append("rules-env:HOBBLE_RULES")
        return Path(env_value).expanduser(), warnings
    if root is not None:
        override = Path(root) / "rules" / "patterns.json"
        if override.is_file():
            warnings.append("rules-override:rules/patterns.json")
            return override, warnings
    return default_pack_path(), warnings


def load_rules(path: Path | None = None, *, root: Path | None = None,
               env: Mapping[str, str] | None = None,
               allow_extra_rules: bool = False) -> RulePack:
    pack_path, warnings = resolve_pack_path(path, root=root, env=env)
    try:
        raw_bytes = Path(pack_path).read_bytes()
    except OSError as exc:
        raise ValidationError(f"규칙 팩을 읽을 수 없습니다: {pack_path}",
                              code="HA-V001", detail={"path": str(pack_path)}) from exc
    import hashlib
    sha = hashlib.sha256(raw_bytes).hexdigest()
    try:
        data = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"규칙 팩 JSON 문법 오류: {exc}", code="HA-V001",
                              detail={"path": str(pack_path)}) from exc
    _require(isinstance(data, dict), "HA-V001", "규칙 팩 최상위는 객체여야 합니다")
    unknown = set(data) - TOP_KEYS
    _require(not unknown, "HA-V001", f"규칙 팩 알 수 없는 키 {sorted(unknown)}")
    _require(data.get("schema") == PACK_SCHEMA, "HA-V001",
             f"schema는 {PACK_SCHEMA}여야 합니다")
    version = data.get("version")
    _require(isinstance(version, str) and PACK_VERSION_RE.match(version) is not None,
             "HA-V001", f"version 형식 오류({version!r})")
    _require(isinstance(data.get("updated_at"), str), "HA-V001", "updated_at 누락")
    rules_raw = data.get("rules")
    _require(isinstance(rules_raw, list), "HA-V001", "rules는 배열이어야 합니다")
    seen: set[str] = set()
    rules: dict[str, Rule] = {}
    for raw in rules_raw:
        rule = _validate_rule(raw, seen, allow_extra_rules)
        rules[rule.rule_id] = rule
    missing = [r for r in KNOWN_RULES if r not in rules]
    _require(not missing or allow_extra_rules, "HA-V003",
             f"규칙 8종이 모두 있어야 합니다 — 누락: {missing}",
             detail={"missing": missing})
    return RulePack(version=version, sha256=sha, path=Path(pack_path),
                    rules=rules, warnings=tuple(warnings))
