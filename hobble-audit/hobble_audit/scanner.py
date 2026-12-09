"""스캐너: 6 탐지기·가드·finding id·중복 제거 (§6).

`scan()`은 원장을 만지지 않는다(순수 함수).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import paths
from .models import (
    BUDGET_HARD_FLOOR, BUDGET_SMALL_TOKENS, SIMILARITY_HIGH, SIMILARITY_MEDIUM,
    TOOL_DESC_MIN_CHARS, Confidence, FileKind, Finding, Guard, Line, Policy,
    Rule, RulePack, ScanResult, ScanStats, normalize_snippet, sha256_hex,
)
from .paths import ScannedFile, iter_files, read_text, split_lines
from .rules import CompiledGuard, CompiledPattern, CompiledRule, compile_rule

# --------------------------------------------------------------------------
# 전역 가드 (§5.10)
# --------------------------------------------------------------------------
GLOBAL_GUARDS: tuple[Guard, ...] = (
    Guard(id="ha-guard-negation", scope="after", after_chars=12,
          regex=r"(하지\s*마|하지\s*않|지\s*말고|말고|금지|않도록|불필요|필요\s*없|"
                r"no\s+need|not\s+needed|unnecessary|avoid|must\s+not|do\s+not|don't|never)",
          why="금지문은 경계다. 재확인·호출별 리뷰·작은 예산을 금지하는 문장을 지우게 하면 안 된다"),
    Guard(id="ha-guard-negation-line", scope="line",
          regex=r"^\s*(?:[-*]\s*)?(?:금지|하지\s*마|금지\s*항목|never)\s*[:：]",
          why="금지 목록의 항목"),
    Guard(id="ha-guard-example-intro", scope="block",
          regex=r"(예시|예\s*:|나쁜\s*예|잘못된|안티패턴|반면교사|bad\s+example|anti-?pattern|❌|✗|before\s*/\s*after)",
          why="안티패턴을 가르치는 문장은 후보가 아니다"),
    Guard(id="ha-guard-fence", scope="block",
          regex=r"^\s*(```|~~~)",
          why="펜스 블록은 예시·샘플이다(텍스트 규칙은 펜스를 스캔하지 않는다)"),
    Guard(id="ha-guard-inline-code", scope="span",
          regex=r"`[^`\n]*`",
          why="인라인 코드로 인용한 문장은 예시다"),
    Guard(id="ha-guard-attribution", scope="block",
          regex=r"^\s*>",
          why="인용 블록은 남의 글을 인용해 가르치는 부분이다(--show-guards로 검토)"),
)

_STRUCTURAL_KEYS = {
    "fp-guard-checklist": "is_checklist",
    "no-guard-distinct-io": "io_differs",
}

# `fixed-process`의 문단/블록 신호. 같은 스팬이 아니어도 같은 섹션에서 ±3줄 안에
# 있으면 한 후보로 합성한다(예: 숫자 단계 블록 바로 위 문단의 "먼저 … 그다음 …").
# v1.1까지는 줄 범위가 **완전히 같을 때만** 합쳐, 순서어 문단과 단계 블록이
# 인접해 있어도 min_signals=2를 못 채우고 조용히 미탐이 됐다(B C-1).
_FP_MERGE_SIGNALS = frozenset({
    "fp-steps", "fp-ordered-ko", "fp-ordered-en",
    "fp-always-ko", "fp-always-en", "fp-must-order",
})
_FP_MERGE_GAP = 3
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")

# 가드 평가 결과를 병합 전 hit에 실어 나르는 내부 키(리포트·원장에 나가지 않는다).
_GUARD_KEY = "_guard_id"
_DOWNGRADE_KEY = "_downgraded"

# 예시 도입 문구(전역 가드 두 곳에서 같은 어휘를 쓴다: example-intro·attribution).
_EXAMPLE_INTRO_RE = re.compile(
    r"(예시|예\s*:|나쁜\s*예|잘못된|안티패턴|반면교사|bad\s+example|anti-?pattern|❌|✗|before\s*/\s*after)",
    re.IGNORECASE)

TEXT_RULES = ("verify-ritual", "per-call-reviewer", "fixed-process",
              "forced-delegation", "budget-signal", "reasoning-scaffold", "booster")
_TEXT_DETECTORS = frozenset({"line_regex", "para_regex", "numbered_steps"})
_SETTINGS_DETECTORS = frozenset({"json_hooks", "json_budget"})
_HARNESS_DETECTORS = frozenset({"json_budget", "line_regex"})
_TOOL_DETECTORS = frozenset({"tool_descriptions"})


def rules_for_kind(kind: FileKind) -> frozenset[str]:
    # 설정·도구 파일은 텍스트 규칙 대신 자기 탐지기만 쓴다(§6.1).
    if kind is FileKind.SETTINGS:
        return frozenset({"per-call-reviewer", "budget-signal"})
    if kind is FileKind.HARNESS_CFG:
        return frozenset({"budget-signal"})
    if kind is FileKind.TOOL_DEF:
        return frozenset({"narrow-overlap"})
    if kind.scans_text_rules:
        return frozenset(TEXT_RULES)
    return frozenset()


def detectors_for_kind(kind: FileKind) -> frozenset[str]:
    if kind is FileKind.SETTINGS:
        return _SETTINGS_DETECTORS
    if kind is FileKind.HARNESS_CFG:
        return _HARNESS_DETECTORS
    if kind is FileKind.TOOL_DEF:
        return _TOOL_DETECTORS
    if kind.scans_text_rules:
        return _TEXT_DETECTORS
    return frozenset()


# --------------------------------------------------------------------------
# 값 객체
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class RawHit:
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    span: str
    signal_id: str
    kind: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)
    origin: str = "text"


@dataclass
class Document:
    rel_path: str
    kind: FileKind
    lines: tuple[Line, ...]
    text: str
    json: Any | None = None
    frontmatter: Mapping[str, str] = field(default_factory=dict)
    fenced: frozenset[int] = frozenset()
    _by_no: dict[int, Line] = field(default_factory=dict)
    _paragraphs: tuple[tuple[int, int], ...] = ()

    def line(self, no: int) -> Line:
        return self._by_no.get(no, Line(no, "", False))

    @property
    def paragraphs(self) -> tuple[tuple[int, int], ...]:
        return self._paragraphs


# --------------------------------------------------------------------------
# 정규화·id
# --------------------------------------------------------------------------
def make_finding_id(rule_id: str, snippet: str, rel_path: str) -> str:
    preimage = rule_id + "|" + normalize_snippet(snippet) + "|" + rel_path
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()[:16]


def _snippet_hash(span: str) -> str:
    return sha256_hex(normalize_snippet(span).encode("utf-8"))


# --------------------------------------------------------------------------
# JSON 파싱 상한 (§6.11)
# --------------------------------------------------------------------------
def _parse_int(lit: str) -> int:
    if len(lit) > 20:
        raise ValueError("integer literal too long")
    return int(lit)


def _parse_float(lit: str) -> float:
    value = float(lit)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def parse_json_safe(text: str) -> Any | None:
    try:
        return json.loads(text, parse_int=_parse_int, parse_float=_parse_float)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None


# --------------------------------------------------------------------------
# 문서 만들기
# --------------------------------------------------------------------------
_FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_.-]{1,200})\s*:\s*(.*)$")


def _parse_frontmatter(lines: Sequence[Line]) -> dict[str, str]:
    if not lines or lines[0].text.strip() != "---":
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line.text.strip() in ("---", "..."):
            break
        m = _FRONTMATTER_KEY.match(line.text.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()[:200]
    return out


def _fence_lines(lines: Sequence[Line]) -> frozenset[int]:
    fenced: set[int] = set()
    inside = False
    marker = ""
    for line in lines:
        stripped = line.text.lstrip()
        if not inside and (stripped.startswith("```") or stripped.startswith("~~~")):
            inside = True
            marker = stripped[:3]
            fenced.add(line.no)
            continue
        if inside:
            fenced.add(line.no)
            if stripped.startswith(marker):
                inside = False
            continue
    return frozenset(fenced)


def _paragraphs(lines: Sequence[Line]) -> tuple[tuple[int, int], ...]:
    out: list[tuple[int, int]] = []
    start: int | None = None
    last = 0
    for line in lines:
        if line.text.strip() == "":
            if start is not None:
                out.append((start, last))
                start = None
            continue
        if start is None:
            start = line.no
        last = line.no
    if start is not None:
        out.append((start, last))
    return tuple(out)


def build_document(text: str, rel_path: str, kind: FileKind, policy: Policy,
                   stats: ScanStats | None = None) -> Document:
    stats = stats if stats is not None else ScanStats()
    lines = tuple(split_lines(text, policy.max_line_chars, stats))
    as_json: Any | None = None
    ext = "." + rel_path.rsplit(".", 1)[-1].casefold() if "." in rel_path else ""
    if ext == ".json" or kind in (FileKind.SETTINGS, FileKind.TOOL_DEF,
                                  FileKind.HARNESS_CFG):
        as_json = parse_json_safe(text)
        if as_json is None and ext == ".json":
            stats.skip("unparsed")
    return Document(rel_path=rel_path, kind=kind, lines=lines, text=text,
                    json=as_json, frontmatter=_parse_frontmatter(lines),
                    fenced=_fence_lines(lines),
                    _by_no={line.no: line for line in lines},
                    _paragraphs=_paragraphs(lines))


# --------------------------------------------------------------------------
# 컴파일 캐시
# --------------------------------------------------------------------------
_COMPILED: dict[tuple[str, str], CompiledRule] = {}


def _compiled(pack: RulePack, rule: Rule) -> CompiledRule:
    key = (pack.sha256, rule.rule_id)
    hit = _COMPILED.get(key)
    if hit is None:
        hit = compile_rule(rule)
        _COMPILED[key] = hit
    return hit


# --------------------------------------------------------------------------
# 탐지기
# --------------------------------------------------------------------------
def _line_hits(cr: CompiledRule, doc: Document) -> list[RawHit]:
    out: list[RawHit] = []
    for cp in cr.patterns:
        if cp.structural or cp.regex is None:
            continue
        need = cp.pattern.min_occurrences
        for line in doc.lines:
            matches = list(cp.regex.finditer(line.text))
            if len(matches) >= need:
                m = matches[0]
                out.append(RawHit(line.no, line.no, m.start() + 1, m.end(),
                                  m.group(0), cp.pattern.id))
    return out


def _para_hits(cr: CompiledRule, doc: Document, rule: Rule) -> list[RawHit]:
    out: list[RawHit] = []
    for start, end in doc.paragraphs:
        block = "\n".join(doc.line(n).text for n in range(start, end + 1))
        for cp in cr.patterns:
            if cp.structural or cp.regex is None:
                continue
            matches = list(cp.regex.finditer(block))
            if len(matches) >= cp.pattern.min_occurrences:
                m = matches[0]
                out.append(RawHit(start, end, 1, max(1, len(doc.line(end).text)),
                                  block[:rule.max_span_chars * 2], cp.pattern.id))
    return out


def _numbered_steps(cr: CompiledRule, doc: Document, rule: Rule) -> list[RawHit]:
    params = rule.params
    min_steps = int(params.get("min_steps", 3))
    step_rx = re.compile(str(params.get(
        "step_regex", r"^\s*(\d+[.)]|[①-⑳]|Step\s*\d+)")), re.IGNORECASE)
    verb_rx = re.compile(str(params.get(
        "process_verb_regex",
        r"(생성|작성|실행|확인|커밋|푸시|테스트|만들|추가|수정|열|닫|보고|정리|"
        r"create|write|run|check|commit|push|test|make|add|edit|open|report)")),
        re.IGNORECASE)
    checklist_rx = re.compile(r"(\[\s\]|체크리스트|checklist)", re.IGNORECASE)
    out: list[RawHit] = []
    block: list[Line] = []

    def flush() -> None:
        nonlocal block
        if len(block) >= min_steps:
            text = "\n".join(x.text for x in block)
            verbs = sum(1 for x in block if verb_rx.search(x.text))
            if verbs >= 2:
                extra: dict[str, Any] = {"steps": len(block)}
                if checklist_rx.search(text):
                    extra["is_checklist"] = True
                out.append(RawHit(block[0].no, block[-1].no, 1,
                                  max(1, len(block[-1].text)),
                                  text[:rule.max_span_chars], "fp-steps",
                                  extra=extra))
        block = []

    for line in doc.lines:
        if step_rx.match(line.text):
            block.append(line)
        else:
            flush()
    flush()
    return out


def _walk_key_values(node: Any, path: str = "") -> Iterable[tuple[str, str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield path, key, value
            yield from _walk_key_values(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            yield from _walk_key_values(item, f"{path}[{idx}]")


def _find_line(doc: Document, needle: str) -> int:
    if not needle:
        return 1
    for line in doc.lines:
        if needle in line.text:
            return line.no
    return 1


def _json_hook_hits(cr: CompiledRule, doc: Document, rule: Rule) -> list[RawHit]:
    if not isinstance(doc.json, dict):
        return []
    params = rule.params
    wildcards = tuple(str(x) for x in params.get(
        "wildcard_matchers", ["*", "", ".*"]))
    reviewer_rx = re.compile(str(params.get(
        "reviewer_regex", r"(review|critic|judge|audit|검토|리뷰)")), re.IGNORECASE)
    out: list[RawHit] = []
    for entry in _iter_hook_entries(doc.json):
        matcher = entry.get("matcher")
        if matcher is None:
            matcher = ""
        commands: list[str] = []
        if isinstance(entry.get("command"), str):
            commands.append(entry["command"])
        for sub in entry.get("hooks") or []:
            if isinstance(sub, dict) and isinstance(sub.get("command"), str):
                commands.append(sub["command"])
        if str(matcher) not in wildcards:
            continue
        if not any(reviewer_rx.search(cmd) for cmd in commands):
            continue
        cmd = next((c for c in commands if reviewer_rx.search(c)), "")
        line_no = _find_line(doc, cmd) if cmd else _find_line(doc, str(matcher))
        extra = {"matcher": str(matcher), "command": cmd}
        out.append(RawHit(line_no, line_no, 1, max(1, len(doc.line(line_no).text)),
                          cmd or str(matcher), "pcr-hook-wild", extra=extra,
                          origin="json"))
        out.append(RawHit(line_no, line_no, 1, max(1, len(doc.line(line_no).text)),
                          cmd or str(matcher), "pcr-hook-reviewer", extra=extra,
                          origin="json"))
    return out


def _iter_hook_entries(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "hooks":
                yield from _hook_entries(value)
            else:
                yield from _iter_hook_entries(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_hook_entries(item)


def _hook_entries(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        for _event, items in value.items():
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        yield item
            elif isinstance(items, dict):
                yield items
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item


_BUDGET_KEY = re.compile(
    r"^(max_tokens|token_budget|budget_tokens|max_output_tokens|token_limit|budget)$",
    re.IGNORECASE)
_TIMEOUT_KEY = re.compile(r"^(timeout|timeout_ms|timeout_sec)$", re.IGNORECASE)


def _json_budget_hits(cr: CompiledRule, doc: Document, rule: Rule) -> list[RawHit]:
    if not isinstance(doc.json, dict):
        return []
    params = rule.params
    small = int(params.get("small_max", BUDGET_SMALL_TOKENS))
    floor = int(params.get("hard_floor", BUDGET_HARD_FLOOR))
    context = re.compile(str(params.get("context_regex", r"(agent|run|task|loop|shift|ticket)")),
                         re.IGNORECASE)
    clock_keys = tuple(str(x) for x in params.get(
        "clock_keys", ["elapsed", "remaining", "deadline", "clock", "경과", "남은"]))
    has_context = bool(context.search(doc.text))
    out: list[RawHit] = []
    for _path, key, value in _walk_key_values(doc.json):
        if _BUDGET_KEY.match(key) and isinstance(value, int) and not isinstance(value, bool):
            if not has_context:
                continue
            if not (value <= small or value >= floor):
                continue
            signal = "bs-json-budget" if key.casefold() == "budget" else "bs-json-token"
            line_no = _find_line(doc, key)
            out.append(RawHit(line_no, line_no, 1, max(1, len(doc.line(line_no).text)),
                              doc.line(line_no).text or key, signal,
                              kind="undersized", extra={"value": value, "key": key},
                              origin="json"))
        elif _TIMEOUT_KEY.match(key) and isinstance(value, int) and not isinstance(value, bool):
            low_text = doc.text.casefold()
            if any(k.casefold() in low_text for k in clock_keys):
                continue
            line_no = _find_line(doc, key)
            out.append(RawHit(line_no, line_no, 1, max(1, len(doc.line(line_no).text)),
                              doc.line(line_no).text or key, "bs-json-timeout",
                              kind="no-clock", extra={"value": value, "key": key},
                              origin="json"))
    return out


def _budget_value(rx_match: re.Match[str]) -> int | None:
    raw = rx_match.group(1)
    digits = re.sub(r"[^0-9]", "", raw)
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


_BUDGET_NUMERIC_IDS = {"bs-ko-budget", "bs-en-budget", "bs-en-budget2"}
# JSON 줄 히트는 값(`extra['value']`)을 실어야 `bs-guard-large`(json scope)가
# 판정할 수 있다. 값이 없으면 큰 예산이 조용히 후보로 남는다(B H-1: 가드가
# 병합된 다른 hit의 extra에만 의존하던 문제).
_BUDGET_JSON_IDS = {"bs-json-token", "bs-json-budget"}
_JSON_LINE_VALUE = re.compile(r"[:=]\s*([0-9]{1,7})")


def _signal_match(cr: CompiledRule, signal_id: str, line: Line) -> re.Match[str] | None:
    for cp in cr.patterns:
        if cp.pattern.id == signal_id and cp.regex is not None:
            return cp.regex.search(line.text)
    return None


def _line_hits_budget(cr: CompiledRule, doc: Document, rule: Rule) -> list[RawHit]:
    small = int(rule.params.get("small_max", BUDGET_SMALL_TOKENS))
    floor = int(rule.params.get("hard_floor", BUDGET_HARD_FLOOR))
    out: list[RawHit] = []
    for hit in _line_hits(cr, doc):
        if hit.signal_id in _BUDGET_NUMERIC_IDS or hit.signal_id in _BUDGET_JSON_IDS:
            line = doc.line(hit.line_start)
            m = _signal_match(cr, hit.signal_id, line)
            if hit.signal_id in _BUDGET_JSON_IDS:
                raw = _JSON_LINE_VALUE.search(m.group(0)) if m else None
                value = int(raw.group(1)) if raw else None
                if value is not None:
                    extra = dict(hit.extra)
                    extra["value"] = value
                    hit = RawHit(hit.line_start, hit.line_end, hit.col_start,
                                 hit.col_end, hit.span, hit.signal_id,
                                 kind=hit.kind, extra=extra, origin=hit.origin)
                out.append(hit)
                continue
            value = _budget_value(m) if m else None
            if value is None or not (value <= small or value >= floor):
                continue
            hit = RawHit(hit.line_start, hit.line_end, hit.col_start, hit.col_end,
                         hit.span, hit.signal_id, kind="undersized",
                         extra={"value": value})
        out.append(hit)
    return out


def _normalize_desc(text: str) -> str:
    low = text.casefold()
    low = re.sub(r"[^\w\s가-힣]", " ", low)
    low = re.sub(r"\s+", " ", low).strip()
    return low


def _jaccard(a: str, b: str) -> float:
    sa, sb = set(a.split()), set(b.split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _collect_tools(doc: Document, params: Mapping[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    keys = tuple(str(k) for k in params.get("keys", ["tools", "functions"]))
    tools: list[dict[str, Any]] = []
    node = doc.json
    truncated = False
    if isinstance(node, dict):
        for key in keys:
            arr = node.get(key)
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict) and isinstance(item.get("name"), str):
                        tools.append(item)
        servers = node.get("mcpServers")
        if isinstance(servers, dict):
            for name, spec in servers.items():
                if isinstance(spec, dict):
                    merged = dict(spec)
                    merged.setdefault("name", name)
                    tools.append(merged)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                tools.append(item)
    max_tools = int(params.get("max_tools", 200))
    if len(tools) > max_tools:
        tools = tools[:max_tools]
        truncated = True
    return tools, truncated


def _io_signature(tool: Mapping[str, Any]) -> str:
    parts = []
    for key in ("input", "input_schema", "parameters", "output", "returns", "output_schema"):
        if key in tool:
            parts.append(key + ":" + json.dumps(tool[key], sort_keys=True, ensure_ascii=False,
                                                default=str))
    return "|".join(parts)


def _tool_hits(cr: CompiledRule, doc: Document, rule: Rule,
               stats: ScanStats) -> list[RawHit]:
    if not isinstance(doc.json, (dict, list)):
        return []
    params = rule.params
    min_chars = int(params.get("min_chars", TOOL_DESC_MIN_CHARS))
    medium = float(params.get("medium", SIMILARITY_MEDIUM))
    high = float(params.get("high", SIMILARITY_HIGH))
    max_desc = int(params.get("max_desc_chars", 1000))
    max_pairs = int(params.get("max_pairs", 10_000))
    tools, truncated = _collect_tools(doc, params)
    cands: list[tuple[dict[str, Any], str, str]] = []
    for tool in tools:
        desc = tool.get("description")
        if not isinstance(desc, str) or len(desc) < min_chars:
            continue
        clipped = desc[:max_desc]
        cands.append((tool, clipped, _normalize_desc(clipped)))
    out: list[RawHit] = []
    if truncated:
        stats.skip_reasons.setdefault("tools_truncated", 0)
        stats.skip_reasons["tools_truncated"] += 1
    pairs = 0
    skipped = 0
    from difflib import SequenceMatcher
    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            if pairs >= max_pairs:
                skipped += 1
                stats.pairs_skipped += 1
                continue
            pairs += 1
            stats.pairs_compared += 1
            tool_a, _desc_a, norm_a = cands[i]
            tool_b, _desc_b, norm_b = cands[j]
            if norm_a == norm_b:
                ratio = 1.0
            else:
                sm = SequenceMatcher(None, norm_a, norm_b, autojunk=False)
                if sm.quick_ratio() < medium:
                    continue
                ratio = sm.ratio()
            jacc = _jaccard(norm_a, norm_b)
            score = max(ratio, jacc)
            if score < medium:
                continue
            grade = "high" if score >= high else "medium"
            first_desc = str(cands[i][0].get("description", ""))
            io_differs = _io_signature(tool_a) != _io_signature(tool_b)
            line_no = _find_line(doc, first_desc[:60]) if first_desc else 1
            end_no = line_no
            extra = {"a_name": tool_a.get("name"), "b_name": tool_b.get("name"),
                     "ratio": round(ratio, 6), "jaccard": round(jacc, 6),
                     "grade": grade, "io_differs": io_differs}
            out.append(RawHit(line_no, end_no, 1, max(1, len(doc.line(end_no).text)),
                              first_desc, "no-tools", extra=extra, origin="json"))
    if skipped:
        stats.pairs_skipped += 0
    return out


def detect(rule: Rule, doc: Document, policy: Policy,
           *, pack: RulePack | None = None,
           stats: ScanStats | None = None,
           detectors: frozenset[str] | None = None) -> list[RawHit]:
    """규칙 하나를 문서 하나에 적용해 **가드를 통과한** hit을 낸다.

    가드 평가(`filter_hits`) → 신호 합성(`merge_hits`) 순서다. 억제된 hit은
    병합 대상에 들어가지 않는다(B C-1·H-1).
    """
    stats = stats if stats is not None else ScanStats()
    if pack is None:  # pragma: no cover - 방어
        raise ValueError("pack이 필요합니다")
    cr = _compiled(pack, rule)
    allowed = detectors if detectors is not None else detectors_for_kind(doc.kind)
    parts = [p for p in rule.detector.split("+") if p in allowed]
    hits: list[RawHit] = []
    for part in parts:
        if part == "line_regex":
            if rule.rule_id == "budget-signal":
                hits.extend(_line_hits_budget(cr, doc, rule))
            else:
                hits.extend(_line_hits(cr, doc))
        elif part == "para_regex":
            hits.extend(_para_hits(cr, doc, rule))
        elif part == "numbered_steps":
            hits.extend(_numbered_steps(cr, doc, rule))
        elif part == "json_hooks":
            hits.extend(_json_hook_hits(cr, doc, rule))
        elif part == "json_budget":
            hits.extend(_json_budget_hits(cr, doc, rule))
        elif part == "tool_descriptions":
            hits.extend(_tool_hits(cr, doc, rule, stats))
    stats.raw_hits += len(hits)
    survivors = filter_hits(hits, rule, doc, policy, stats, pack=pack)
    return merge_hits(survivors, doc)


def _line_gap(a: RawHit, b: RawHit) -> int:
    """두 스팬 사이의 빈 줄 수(겹치면 0)."""
    return max(0, max(a.line_start, b.line_start)
               - min(a.line_end, b.line_end) - 1)


def _section_start(doc: Document, line_no: int) -> int:
    """마크다운 제목 기준 섹션의 시작 줄. 제목이 없으면 문단 시작 줄."""
    if not any(_HEADING_RE.match(line.text) for line in doc.lines):
        return _paragraph_bounds(doc, line_no)[0]
    start = 1
    for line in doc.lines:
        if line.no > line_no:
            break
        if _HEADING_RE.match(line.text):
            start = line.no
    return start


def _same_section(doc: Document, a: RawHit, b: RawHit) -> bool:
    return _section_start(doc, a.line_start) == _section_start(doc, b.line_start)


def _fp_mergeable(doc: Document | None, a: RawHit, b: RawHit) -> bool:
    """fixed-process 문단/블록 신호끼리 같은 섹션·±3줄 안이면 합성 대상이다."""
    if doc is None:
        return False
    if not (_FP_MERGE_SIGNALS & set(hit_signals(a))):
        return False
    if not (_FP_MERGE_SIGNALS & set(hit_signals(b))):
        return False
    if _line_gap(a, b) > _FP_MERGE_GAP:
        return False
    return _same_section(doc, a, b)


def merge_hits(hits: Sequence[RawHit],
               doc: Document | None = None) -> list[RawHit]:
    """신호를 합쳐 후보 스팬을 만든다.

    - 같은 스팬(줄 범위가 같음)은 항상 합친다.
    - `fixed-process`의 문단/블록 신호는 같은 섹션에서 ±3줄 안이면 합친다.
      합성 범위를 ±3줄로 묶는 이유: 섹션만 같다는 이유로 멀리 떨어진 문단까지
      합치면 수십 줄짜리 가짜 후보가 생긴다.
    - 가드는 병합 **전에** raw hit 단위로 평가된다(`filter_hits`).
    """
    ordered = sorted(hits, key=lambda h: (h.line_start, h.line_end, h.col_start,
                                          h.signal_id))
    merged: list[RawHit] = []
    for hit in ordered:
        if "a_name" in hit.extra:
            merged.append(hit)
            continue
        target = None
        for idx in range(len(merged) - 1, -1, -1):
            prev = merged[idx]
            if prev.line_start - hit.line_end > _FP_MERGE_GAP:
                break
            if "a_name" in prev.extra:
                continue
            if prev.line_start == hit.line_start and prev.line_end == hit.line_end:
                target = idx
                break
            if _fp_mergeable(doc, prev, hit):
                target = idx
                break
        if target is None:
            merged.append(hit)
            continue
        prev = merged[target]
        signals = tuple(sorted(set(hit_signals(prev)) | set(hit_signals(hit))))
        extra = dict(prev.extra)
        for key, value in hit.extra.items():
            extra.setdefault(key, value)
        if hit.kind == "no-clock" or prev.kind == "no-clock":
            extra["has_no_clock"] = True
        extra["signals"] = signals
        same_line = prev.line_start == hit.line_start
        merged[target] = RawHit(
            min(prev.line_start, hit.line_start), max(prev.line_end, hit.line_end),
            min(prev.col_start, hit.col_start) if same_line else prev.col_start,
            max(prev.col_end, hit.col_end) if same_line else prev.col_end,
            prev.span if len(prev.span) >= len(hit.span) else hit.span,
            prev.signal_id, kind=prev.kind or hit.kind, extra=extra,
            origin=prev.origin)
    return merged


def _with_signals(hit: RawHit, signals: tuple[str, ...]) -> RawHit:
    extra = dict(hit.extra)
    existing = extra.get("signals")
    merged = tuple(sorted(set(signals) | set(existing or ())))
    extra["signals"] = merged
    return RawHit(hit.line_start, hit.line_end, hit.col_start, hit.col_end,
                  hit.span, hit.signal_id, kind=hit.kind, extra=extra,
                  origin=hit.origin)


def hit_signals(hit: RawHit) -> tuple[str, ...]:
    sig = hit.extra.get("signals") if isinstance(hit.extra, Mapping) else None
    if sig:
        return tuple(sorted(set(sig) | {hit.signal_id}))
    return (hit.signal_id,)


# --------------------------------------------------------------------------
# 가드
# --------------------------------------------------------------------------
def _paragraph_bounds(doc: Document, line_no: int) -> tuple[int, int]:
    for start, end in doc.paragraphs:
        if start <= line_no <= end:
            return start, end
    return line_no, line_no


def _unit_text(doc: Document, hit: RawHit, unit: str) -> str:
    if unit in ("paragraph", "block"):
        start, end = _paragraph_bounds(doc, hit.line_start)
        return "\n".join(doc.line(n).text for n in range(start, end + 1))
    if unit == "sentence":
        start, end = _paragraph_bounds(doc, hit.line_start)
        joined = " ".join(doc.line(n).text for n in range(start, end + 1))
        first = doc.line(hit.line_start).text
        pos = joined.find(first)
        pos = 0 if pos < 0 else pos + max(0, hit.col_start - 1)
        return _sentence_at(joined, pos)
    return "\n".join(doc.line(n).text for n in range(hit.line_start, hit.line_end + 1))


def _sentence_at(text: str, pos: int) -> str:
    pos = max(0, min(pos, len(text)))
    start = 0
    for m in re.finditer(r"[.!?。]", text[:pos]):
        start = m.end()
    m = re.search(r"[.!?。]", text[pos:])
    end = len(text) if m is None else pos + m.end()
    return text[start:end]


def _lines_in(doc: Document, hit: RawHit) -> list[Line]:
    return [doc.line(n) for n in range(hit.line_start, hit.line_end + 1)]


def _guard_matches(cg: CompiledGuard, hit: RawHit, doc: Document,
                   policy: Policy) -> bool:
    g = cg.guard
    if g.structural:
        key = _STRUCTURAL_KEYS.get(g.id, g.id)
        return bool(hit.extra.get(key))
    scope = g.scope
    if scope == "after":
        line = doc.line(hit.line_end)
        tail = line.text[max(0, hit.col_end - 1):
                         max(0, hit.col_end - 1) + (g.after_chars or 12)]
        return bool(cg.regex and cg.regex.search(tail))
    if scope == "line":
        lines = _lines_in(doc, hit) or [Line(hit.line_start, hit.span)]
        return any(cg.regex.search(line.text) for line in lines if cg.regex)
    if scope == "sentence":
        return bool(cg.regex and cg.regex.search(_unit_text(doc, hit, "sentence")))
    if scope in ("paragraph", "block"):
        return bool(cg.regex and cg.regex.search(_unit_text(doc, hit, "paragraph")))
    if scope == "file":
        if cg.all_of:
            return all(any(rx.search(line.text) for line in doc.lines) for rx in cg.all_of)
        return bool(cg.regex and any(cg.regex.search(line.text) for line in doc.lines))
    if scope == "frontmatter":
        blob = "\n".join(f"{k}: {v}" for k, v in doc.frontmatter.items())
        return bool(cg.regex and cg.regex.search(blob))
    if scope == "json":
        if g.json_path and g.value_regex:
            raw = hit.extra.get(g.json_path)
            if raw is None:
                return False
            return bool(cg.value_regex and cg.value_regex.search(str(raw)))
        return False
    if scope == "span":
        return bool(cg.regex and cg.regex.search(hit.span))
    return False


def _global_guard_matches(g: Guard, hit: RawHit, doc: Document,
                          policy: Policy) -> bool:
    if g.id == "ha-guard-negation":
        line = doc.line(hit.line_end)
        tail = line.text[max(0, hit.col_end - 1):
                         max(0, hit.col_end - 1) + (g.after_chars or 12)]
        return bool(re.search(g.regex or "", tail, re.IGNORECASE))
    if g.id == "ha-guard-negation-line":
        return any(re.search(g.regex or "", line.text, re.IGNORECASE)
                   for line in _lines_in(doc, hit))
    if g.id == "ha-guard-example-intro":
        prev = [doc.line(n).text for n in range(max(1, hit.line_start - 2),
                                                hit.line_start + 1)]
        return any(re.search(g.regex or "", text, re.IGNORECASE) for text in prev)
    if g.id == "ha-guard-fence":
        if policy.allow_fenced_text:
            return False
        if hit.origin != "text":
            return False
        return any(n in doc.fenced for n in range(hit.line_start, hit.line_end + 1))
    if g.id == "ha-guard-inline-code":
        line = doc.line(hit.line_start)
        if hit.line_start != hit.line_end:
            return False
        spans = [(m.start(), m.end()) for m in re.finditer(r"`[^`\n]*`", line.text)]
        s = hit.col_start - 1
        e = hit.col_end
        return any(a <= s and e <= b for a, b in spans)
    if g.id == "ha-guard-attribution":
        line = doc.line(hit.line_start)
        if not line.text.lstrip().startswith(">"):
            return False
        prev = [doc.line(n).text for n in range(max(1, hit.line_start - 2),
                                                hit.line_start)]
        return any(_EXAMPLE_INTRO_RE.search(text) for text in prev)
    return False


def _confidence_for(rule: Rule, hit: RawHit, doc: Document,
                    signals: tuple[str, ...]) -> Confidence | None:
    supporting = set(rule.params.get("supporting_signals") or [])
    effective = [s for s in signals if s not in supporting]
    if not effective:
        return None
    if len(effective) < rule.min_signals:
        return None
    if rule.detector == "tool_descriptions":
        grade = hit.extra.get("grade")
        return Confidence(grade) if grade in ("high", "medium", "low") else Confidence.MEDIUM
    if rule.rule_id == "fixed-process":
        params = rule.params
        high_steps = int(params.get("high_steps", 5))
        min_steps = int(params.get("min_steps", 3))
        steps = int(hit.extra.get("steps", 0))
        order = {"fp-always-ko", "fp-always-en", "fp-must-order",
                 "fp-ordered-ko", "fp-ordered-en"} & set(signals)
        if steps >= high_steps and order:
            conf = Confidence.HIGH
        elif steps >= min_steps or order:
            conf = Confidence.MEDIUM
        else:
            return None
    elif len(effective) >= 2:
        conf = rule.confidence_ceiling
    else:
        conf = rule.confidence_ceiling
        if conf is Confidence.HIGH:
            conf = Confidence.MEDIUM
    if hit.kind == "no-clock" or hit.extra.get("has_no_clock"):
        conf = conf.downgrade()
    if doc.kind is FileKind.AGENT and hit.origin == "text":
        conf = conf.downgrade()
    if conf.rank > rule.confidence_ceiling.rank:
        conf = rule.confidence_ceiling
    return conf


def _guard_verdict(cr: CompiledRule, hit: RawHit, doc: Document,
                   policy: Policy) -> tuple[str | None, str | None, bool]:
    """raw hit 하나의 (억제 가드 id, 매치 가드 id, low 강등 여부).

    규칙 가드 → 전역 가드 순서로 첫 매치에서 멈춘다(v1.1과 동일한 우선순위).
    `downgrade_to="low"` 가드는 억제하지 않고 매치 id만 남긴다.
    """
    guards_off = set(cr.rule.params.get("guards_off") or [])
    for cg in cr.guards:
        if _guard_matches(cg, hit, doc, policy):
            if cg.guard.downgrade_to == "low":
                return None, cg.guard.id, True
            return cg.guard.id, cg.guard.id, False
    for g in GLOBAL_GUARDS:
        if g.id in guards_off:
            continue
        if _global_guard_matches(g, hit, doc, policy):
            return g.id, g.id, False
    return None, None, False


def filter_hits(hits: Sequence[RawHit], rule: Rule, doc: Document,
                policy: Policy, stats: ScanStats,
                *, pack: RulePack | None = None) -> list[RawHit]:
    """병합 **전** raw hit 단위로 `requires`·가드를 평가한다(B C-1·H-1).

    병합 뒤에 가드를 보면 여러 신호 중 하나의 문장만 경계여도 후보 전체가 사라진다
    (억제가 과도). 반대로 억제된 신호가 다른 hit에 합쳐져 살아남을 수도 있다.
    여기서 살아남은 hit만 `merge_hits`로 넘긴다.
    """
    if pack is None:  # pragma: no cover - 방어
        raise ValueError("pack이 필요합니다")
    cr = _compiled(pack, rule)
    requires = [re.compile(str(x), re.IGNORECASE)
                for x in (rule.params.get("requires") or [])]
    survivors: list[RawHit] = []
    for hit in hits:
        if requires:
            unit_text = _unit_text(doc, hit, rule.unit)
            if not any(rx.search(unit_text) for rx in requires):
                continue
        suppress_id, matched_id, downgraded = _guard_verdict(cr, hit, doc, policy)
        if suppress_id is not None and not policy.show_guards:
            stats.guards_suppressed += 1
            continue
        extra = dict(hit.extra)
        extra[_GUARD_KEY] = matched_id
        if downgraded:
            extra[_DOWNGRADE_KEY] = True
        survivors.append(RawHit(hit.line_start, hit.line_end, hit.col_start,
                                hit.col_end, hit.span, hit.signal_id, kind=hit.kind,
                                extra=extra, origin=hit.origin))
    return survivors


def apply_guards(hits: Sequence[RawHit], rule: Rule, doc: Document,
                 policy: Policy, stats: ScanStats,
                 *, pack: RulePack | None = None) -> list[Finding]:
    """이미 `filter_hits`를 통과한(병합된) hit → finding.

    가드는 여기서 **다시 평가하지 않는다**. 병합된 스팬에 정규식을 다시 걸면
    raw hit 단위 판정과 결과가 달라져 같은 문장을 두 번 판정하게 된다.
    """
    out: list[Finding] = []
    for hit in hits:
        extra = hit.extra if isinstance(hit.extra, Mapping) else {}
        matched_id = extra.get(_GUARD_KEY)
        downgraded = bool(extra.get(_DOWNGRADE_KEY))
        signals = hit_signals(hit)
        conf = _confidence_for(rule, hit, doc, signals)
        if conf is None and matched_id is None:
            continue
        if conf is None:
            conf = Confidence.LOW
        if downgraded or matched_id is not None:
            conf = Confidence.LOW
        span_full = hit.span
        snippet = span_full[:rule.max_span_chars]
        out.append(Finding(
            finding_id=make_finding_id(rule.rule_id, span_full, doc.rel_path),
            rule_id=rule.rule_id,
            file_path=doc.rel_path,
            line_start=max(1, hit.line_start),
            line_end=max(hit.line_start, hit.line_end),
            col_start=max(1, hit.col_start),
            col_end=max(1, hit.col_end),
            snippet=snippet,
            snippet_hash=_snippet_hash(span_full),
            confidence=conf,
            recommendation=rule.recommendation,
            signals=signals,
            guard_id=matched_id,
            occurrences=1,
            target_model=policy.target_model,
            advice=rule.advice,
        ))
    return out


def dedupe(findings: Sequence[Finding], stats: ScanStats) -> list[Finding]:
    ordered = sorted(findings, key=lambda f: (f.file_path, f.line_start,
                                              f.col_start, f.finding_id))
    seen: dict[str, int] = {}
    out: list[Finding] = []
    for f in ordered:
        if f.finding_id in seen:
            idx = seen[f.finding_id]
            prev = out[idx]
            out[idx] = Finding(
                finding_id=prev.finding_id, rule_id=prev.rule_id,
                file_path=prev.file_path, line_start=prev.line_start,
                line_end=prev.line_end, col_start=prev.col_start,
                col_end=prev.col_end, snippet=prev.snippet,
                snippet_hash=prev.snippet_hash, confidence=prev.confidence,
                recommendation=prev.recommendation, signals=prev.signals,
                guard_id=prev.guard_id, occurrences=prev.occurrences + 1,
                target_model=prev.target_model, advice=prev.advice)
            stats.duplicates_collapsed += 1
            continue
        seen[f.finding_id] = len(out)
        out.append(f)
    return out


# --------------------------------------------------------------------------
# 공개 API
# --------------------------------------------------------------------------
def scan_text(text: str, rel_path: str, kind: FileKind, pack: RulePack,
              policy: Policy, stats: ScanStats | None = None,
              *, allow_fenced_text: bool | None = None) -> list[Finding]:
    stats = stats if stats is not None else ScanStats()
    if allow_fenced_text is not None:
        policy = policy.with_(allow_fenced_text=allow_fenced_text)
    text = paths.normalize_text(text)
    doc = build_document(text, rel_path, kind, policy, stats)
    want = rules_for_kind(kind)
    findings: list[Finding] = []
    for rule_id in sorted(want):
        rule = pack.rules.get(rule_id)
        if rule is None:
            continue
        hits = detect(rule, doc, policy, pack=pack, stats=stats)
        findings.extend(apply_guards(hits, rule, doc, policy, stats, pack=pack))
    return dedupe(findings, stats)


def scan(root: Path, pack: RulePack, policy: Policy, *,
         run_id: str, now: str, scope: Sequence[str] | None = None,
         include: Sequence[str] | None = None,
         started_at: str | None = None) -> ScanResult:
    started = time.perf_counter()
    if scope is not None or include is not None:
        policy = policy.with_(scope=tuple(scope or policy.scope),
                              include=tuple(include or policy.include))
    stats = ScanStats(rules_hash=pack.sha256)
    stats.ignore_hash = paths.ignore_hash(Path(root), policy.ignore_file)
    findings: list[Finding] = []
    warnings: list[str] = []
    for item in iter_files(Path(root), policy, stats):
        text = read_text(item.path, policy, stats, expected=(item.dev, item.ino))
        if text is None:
            continue
        stats.files_scanned += 1
        if stats.skip_reasons.get("cp949"):
            warnings.append(f"cp949-decoded:{item.rel}")
        doc = build_document(text, item.rel, item.kind, policy, stats)
        for rule_id in sorted(rules_for_kind(item.kind)):
            rule = pack.rules.get(rule_id)
            if rule is None:
                continue
            hits = detect(rule, doc, policy, pack=pack, stats=stats)
            findings.extend(apply_guards(hits, rule, doc, policy, stats, pack=pack))
    findings = dedupe(findings, stats)
    stats.observed_paths = frozenset(getattr(stats, "_observed_acc", set()))
    stats.findings = len(findings)
    stats.duration_ms = int((time.perf_counter() - started) * 1000)
    return ScanResult(run_id=run_id, root=Path(root), findings=tuple(findings),
                      stats=stats, started_at=started_at or now,
                      finished_at=now, warnings=tuple(warnings))
