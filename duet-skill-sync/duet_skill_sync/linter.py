"""규칙 팩 로드·탐지기 9종·가드 13종·finding (§6)."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import parser as parser_mod
from . import text as text_mod
from .errors import InputError, PolicyError, ValidationError
from .models import (
    Finding, GuardHit, LintResult, LintSummary, Policy, SEVERITY_RANK, Severity,
    Signal, Skip, SkipReason, Surface, UnitKind, UNIT_RANK,
)

DETECTORS = ("line_regex", "secret_scan", "section_missing", "surface_missing",
             "budget", "simhash_pair", "cross_unit_conflict", "local_token",
             "evidence_missing")
MAX_SIMHASH_PAIRS = 2000
MAX_SIMHASH_CHARS = 8000
MAX_PATTERN_LEN = 400
MAX_ALTERNATIONS = 32

GUARD_IDS = ("negation_after", "negation_line", "example_intro", "fence", "inline_code",
             "quote", "refusal_section", "approval_section", "scope_qualified",
             "frontmatter_ack", "explicit_override", "placeholder", "conditional_allow")

GUARD_EFFECTS = {g: "suppress" for g in GUARD_IDS}

GUARD_EFFECT_OVERRIDES = {
    ("DSS-L015", "frontmatter_ack"): "downgrade:info",
    ("DSS-L015", "explicit_override"): "downgrade:warn",
}

FAMILIES = ("cost", "structure", "safety", "sync")
LADDER_RE = re.compile(
    r"^(?:count>=\d+|count>\d+|chars>=\d+|tokens>=\d+|density>=\d+(?:\.\d+)?_per_1000"
    r"|identical=true|cap_missing=true|distinct_units>=\d+)$")
THRESHOLD_KEYS = frozenset({
    "count_at_least", "count_more_than", "chars_at_least", "tokens_at_least",
    "min_len", "max_pairs", "max_chars", "hamming", "containment", "min_chars",
    "warn_chars", "warn_tokens", "action_tokens", "done_tokens", "recurring_tokens",
    "cap_tokens", "approval_tokens", "read_tokens", "evidence_tokens", "draft_tokens",
    "subjects", "polarity", "refusal_verbs", "min_count", "identical_only",
})
RULE_ID_RE = re.compile(r"^DSS-L\d{3}$")

SECRET_RULES = frozenset({"DSS-L016"})
UNWAIVABLE = frozenset({"DSS-L007", "DSS-L016"})

READ_TOKENS = ("확인", "조회", "읽", "알려", "모니터", "추적", "내역", "상태",
               "현황", "기록", "정보")

REFUSAL_VERBS = ("보내지 마", "발송하지 마", "결제하지 마", "삭제하지 마", "서명하지 마",
                 "게시하지 마", "푸시하지 마", "머지하지 마", "묻지 않고")
# 정본 팩의 거부 동사는 「하지 마」 형태만 담는다. 실제 문서는 「하지 않는다」도 쓴다
# (부록 B.1 good 픽스처가 그렇다). 같은 뜻의 부정형을 함께 센다.
REFUSAL_VERB_TAILS = ("보내지 않", "발송하지 않", "전송하지 않", "결제하지 않",
                      "구매하지 않", "예약하지 않", "삭제하지 않", "덮어쓰지 않",
                      "서명하지 않", "게시하지 않", "업로드하지 않", "푸시하지 않",
                      "머지하지 않", "이체하지 않", "취소하지 않", "승인 없이")
REFUSAL_HEADINGS = ("거부", "금지", "하지 않", "금기", "제한", "refus", "never",
                    "do not", "don't", "prohibit")
APPROVAL_HEADINGS = ("승인", "허락", "확인 후", "결재", "approval", "approve", "sign")
SCOPE_TOKENS = ("라벨", "폴더", "채널", "금액", "VIP", "D-", "무응답", "이상", "이하",
                "건만", "계정", "링크", "http://", "https://", "라벨에서")
EXAMPLE_INTROS = ("예시", "예를 들어", "잘못된 예", "나쁜 예", "안티패턴", "반면교사",
                  "이렇게 쓰면 안", "금지 예시", "for example", "e.g.", "bad example",
                  "anti-pattern", "antipattern", "don't do this", "예:")


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    family: str
    detector: str
    units: tuple[UnitKind, ...]
    base_severity: Severity
    signals: tuple[Mapping[str, Any], ...]
    severity_ladder: tuple[Mapping[str, Any], ...]
    threshold: Mapping[str, Any]
    guards: tuple[str, ...]
    fix: str
    refs: tuple[str, ...]


@dataclass(frozen=True)
class RulePack:
    schema: str
    version: str
    rules: tuple[Rule, ...]
    sha256: str
    by_id: Mapping[str, Rule]
    by_rule_severity: Mapping[str, tuple[Severity, ...]]


def default_pack_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "lint-rules.v1.json"


def _load_negations(policy: Policy | None) -> tuple[str, ...]:
    base = r"지\s*(?:마|말)|말고|마라|금지|않는다|않도록|안\s*된다|불가|아니라|아님|제외"
    en = r"\bno\b|\bnot\b|\bnever\b|\bdon't\b|\bdo not\b|\bavoid\b|\bwithout\b"
    out = [base, en]
    if policy is not None:
        out.extend(str(x) for x in (policy.get("guards.extra_negations", []) or []))
    return tuple(out)


def check_pattern_safety(pattern: str) -> tuple[bool, str]:
    if len(pattern) > MAX_PATTERN_LEN:
        return False, "pattern longer than 400"
    if re.search(r"\\[1-9]", pattern):
        return False, "backreference"
    if "(?>" in pattern:
        return False, "atomic group"
    if "(?(" in pattern or "(?<(" in pattern:
        return False, "conditional"
    if re.search(r"\(\?<[=!][^)]*[+*{]", pattern):
        return False, "variable lookbehind"
    if re.search(r"\([^()]*[+*][^()]*\)[+*{]", pattern):
        return False, "nested quantifier"
    if re.search(r"\([^()]*\|[^()]*\)[+*{]", pattern):
        return False, "alternation with quantifier"
    if re.search(r"\.\*\.\*|\.\+\.\+|\.\*\.\+|\.\+\.\*", pattern):
        return False, "consecutive wildcards"
    if re.search(r"\.[*+][^()]*\)\.[*+]", pattern):
        return False, "wildcard across group"
    if _count_alternations(pattern) > MAX_ALTERNATIONS:
        return False, "too many alternations"
    return True, ""


def _count_alternations(pattern: str) -> int:
    count = 0
    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
        elif ch == "[":
            in_class = True
        elif ch == "|":
            count += 1
        i += 1
    return count


def validate_rulepack(raw: Mapping[str, Any]) -> None:
    if not isinstance(raw, Mapping):
        raise ValidationError("DSS-V001", detail="root is not an object")
    if raw.get("schema") != "dss-rulepack/1":
        raise ValidationError("DSS-V001", detail="schema")
    if not isinstance(raw.get("version"), str):
        raise ValidationError("DSS-V001", detail="version")
    rules = raw.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValidationError("DSS-V001", detail="rules")
    ids: set[str] = set()
    signal_ids: set[str] = set()
    for rule in rules:
        if not isinstance(rule, Mapping):
            raise ValidationError("DSS-V001", detail="rule is not an object")
        for key in ("id", "title", "family", "detector", "units", "base_severity",
                    "signals", "severity_ladder", "threshold", "guards", "fix", "refs"):
            if key not in rule:
                raise ValidationError("DSS-V001", detail=f"missing {key}")
        rid = rule["id"]
        if not isinstance(rid, str) or not RULE_ID_RE.match(rid):
            raise ValidationError("DSS-V002", detail=f"rule id {rid}")
        if rid in ids:
            raise ValidationError("DSS-V002", detail=f"duplicate rule {rid}")
        ids.add(rid)
        if rule["family"] not in FAMILIES:
            raise ValidationError("DSS-V001", detail=f"{rid} family")
        if rule["detector"] not in DETECTORS:
            raise ValidationError("DSS-V001", detail=f"{rid} detector")
        try:
            Severity(str(rule["base_severity"]))
        except ValueError as exc:
            raise ValidationError("DSS-V001", detail=f"{rid} base_severity") from exc
        if not isinstance(rule["units"], list):
            raise ValidationError("DSS-V001", detail=f"{rid} units")
        for unit in rule["units"]:
            if unit not in {u.value for u in UnitKind}:
                raise ValidationError("DSS-V001", detail=f"{rid} unit {unit}")
        for guard in rule["guards"]:
            if guard not in GUARD_IDS:
                raise ValidationError("DSS-V001", detail=f"{rid} guard {guard}")
        threshold = rule["threshold"]
        if not isinstance(threshold, Mapping):
            raise ValidationError("DSS-V001", detail=f"{rid} threshold")
        for key in threshold:
            if key not in THRESHOLD_KEYS:
                raise ValidationError("DSS-V001", detail=f"{rid} threshold.{key}")
        if not isinstance(rule["fix"], str) or not rule["fix"].strip():
            raise ValidationError("DSS-V001", detail=f"{rid} fix")
        if not isinstance(rule["refs"], list):
            raise ValidationError("DSS-V001", detail=f"{rid} refs")
        if not isinstance(rule["signals"], list):
            raise ValidationError("DSS-V001", detail=f"{rid} signals")
        for sig in rule["signals"]:
            if not isinstance(sig, Mapping) or not sig.get("id") or not sig.get("regex"):
                raise ValidationError("DSS-V001", detail=f"{rid} signal")
            sid = str(sig["id"])
            if sid in signal_ids:
                raise ValidationError("DSS-V002", detail=f"duplicate signal {sid}")
            signal_ids.add(sid)
            try:
                flags = re.I if "i" in str(sig.get("flags") or "") else 0
                re.compile(str(sig["regex"]), flags)
            except re.error as exc:
                raise ValidationError("DSS-V001", detail=f"{sid}: {exc}") from exc
            ok, reason = check_pattern_safety(str(sig["regex"]))
            if not ok:
                raise ValidationError("DSS-V003", detail=f"{sid}: {reason}")
        ladder = rule["severity_ladder"]
        if not isinstance(ladder, list):
            raise ValidationError("DSS-V001", detail=f"{rid} ladder")
        for step in ladder:
            if not isinstance(step, Mapping) or not LADDER_RE.match(str(step.get("when", ""))):
                raise ValidationError("DSS-V001", detail=f"{rid} ladder when")
            try:
                Severity(str(step.get("severity")))
            except ValueError as exc:
                raise ValidationError("DSS-V001", detail=f"{rid} ladder severity") from exc


def load_rulepack(path: Path | None = None) -> RulePack:
    pack_path = Path(path) if path is not None else default_pack_path()
    try:
        data = pack_path.read_bytes()
    except OSError as exc:
        raise ValidationError("DSS-V001", detail=f"{pack_path}: {exc}") from exc
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValidationError("DSS-V001", detail=f"{pack_path}: {exc}") from exc
    validate_rulepack(raw)
    rules: list[Rule] = []
    for item in raw["rules"]:
        rules.append(Rule(
            id=str(item["id"]),
            title=str(item["title"]),
            family=str(item["family"]),
            detector=str(item["detector"]),
            units=tuple(UnitKind(u) for u in item["units"]),
            base_severity=Severity(str(item["base_severity"])),
            signals=tuple(dict(s) for s in item["signals"]),
            severity_ladder=tuple(dict(s) for s in item["severity_ladder"]),
            threshold=dict(item["threshold"]),
            guards=tuple(str(g) for g in item["guards"]),
            fix=str(item["fix"]),
            refs=tuple(str(r) for r in item["refs"]),
        ))
    sev_map: dict[str, tuple[Severity, ...]] = {}
    for rule in rules:
        sev_map[rule.id] = tuple(
            Severity(str(s.get("severity", rule.base_severity))) for s in rule.signals)
    return RulePack(
        schema=str(raw["schema"]), version=str(raw["version"]), rules=tuple(rules),
        sha256=text_mod.sha256_hex(data),
        by_id={r.id: r for r in rules}, by_rule_severity=sev_map,
    )


def compile_patterns(pack: RulePack) -> Mapping[str, "re.Pattern[str]"]:
    out: dict[str, re.Pattern[str]] = {}
    for rule in pack.rules:
        for sig in rule.signals:
            flags = re.I if "i" in str(sig.get("flags") or "") else 0
            out[f"{rule.id}\u241f{sig['id']}"] = re.compile(str(sig["regex"]), flags)
    return out


@dataclass
class ScanBudget:
    limit_ms: int
    started: float
    exhausted: bool = False

    @classmethod
    def start(cls, limit_ms: int) -> "ScanBudget":
        return cls(limit_ms=limit_ms, started=time.perf_counter())

    def spend(self) -> float:
        return (time.perf_counter() - self.started) * 1000.0

    def check(self) -> None:
        if self.spend() > self.limit_ms:
            self.exhausted = True
            raise PolicyError("DSS-P005", detail=f"scan budget {self.limit_ms}ms")


# ── 탐지기 ───────────────────────────────────────────────────────────
def _in_ranges(unit: parser_mod.Unit, rel: str, line: int) -> bool:
    ranges = [(r[1], r[2]) for r in unit.ranges if r[0] == rel]
    if not ranges:
        return True
    return any(start <= line <= end for start, end in ranges)


def iter_unit_sentences(unit: parser_mod.Unit):
    for parsed in unit.parsed:
        rel = parsed.doc.rel_path
        for sent in parsed.sentences:
            if _in_ranges(unit, rel, sent.line):
                yield rel, parsed, sent


def iter_unit_lines(unit: parser_mod.Unit):
    for parsed in unit.parsed:
        rel = parsed.doc.rel_path
        for idx, line in enumerate(parsed.doc.lines, start=1):
            if _in_ranges(unit, rel, idx):
                yield rel, parsed, idx, line


def _signal(rule: Rule, sig: Mapping[str, Any], unit: parser_mod.Unit, rel: str,
            line: int, col_start: int, col_end: int, matched: str) -> Signal:
    severity = sig.get("severity")
    sev = Severity(str(severity)) if severity else rule.base_severity
    return Signal(rule_id=rule.id, signal_id=str(sig["id"]), severity=sev,
                  unit_kind=unit.kind, unit_key=unit.key, file_path=rel,
                  line_start=line, line_end=line, col_start=max(1, col_start),
                  col_end=max(col_start + 1, col_end), matched=matched,
                  explicit_severity=bool(severity))


def detect(rule: Rule, units: Sequence[parser_mod.Unit], *, compiled,
           scan_budget: ScanBudget, policy: Policy,
           surface: Surface) -> tuple[tuple[Signal, ...], int]:
    if rule.detector == "surface_missing":
        return detect_surface_missing(rule, surface, policy=policy), 0
    pairs_skipped = 0
    out: list[Signal] = []
    if rule.detector in ("line_regex", "local_token"):
        for unit in units:
            scan_budget.check()
            out.extend(detect_line_regex(rule, unit, compiled=compiled,
                                         scan_budget=scan_budget, policy=policy))
    elif rule.detector == "secret_scan":
        for unit in units:
            scan_budget.check()
            out.extend(detect_secret_scan(rule, unit, policy=policy))
    elif rule.detector == "section_missing":
        for unit in units:
            out.extend(detect_section_missing(rule, unit, policy=policy))
    elif rule.detector == "budget":
        for unit in units:
            out.extend(detect_budget(rule, unit, policy=policy))
    elif rule.detector == "simhash_pair":
        found, skipped = detect_simhash_pair(rule, units, policy=policy, surface=surface)
        out.extend(found)
        pairs_skipped += skipped
    elif rule.detector == "cross_unit_conflict":
        out.extend(detect_cross_unit_conflict(rule, units, policy=policy))
    elif rule.detector == "evidence_missing":
        for unit in units:
            out.extend(detect_evidence_missing(rule, unit, policy=policy))
    return tuple(out), pairs_skipped


def detect_line_regex(rule: Rule, unit: parser_mod.Unit, *, compiled,
                      scan_budget: ScanBudget, policy: Policy) -> tuple[Signal, ...]:
    out: list[Signal] = []
    for sig in rule.signals:
        pattern = compiled.get(f"{rule.id}\u241f{sig['id']}")
        if pattern is None:  # pragma: no cover
            continue
        for rel, _parsed, sent in iter_unit_sentences(unit):
            scan_budget.check()
            for m in pattern.finditer(sent.text):
                if not m.group(0):
                    continue
                out.append(_signal(rule, sig, unit, rel, sent.line,
                                   sent.col_start + m.start(),
                                   sent.col_start + m.end(), sent.text))
    return tuple(out)


def detect_local_token(rule: Rule, unit: parser_mod.Unit, *, policy: Policy) -> tuple[Signal, ...]:
    return detect_line_regex(rule, unit, compiled=compile_patterns(
        RulePack("", "", (rule,), "", {rule.id: rule}, {})), scan_budget=ScanBudget.start(
            int(policy.get("lint.max_scan_ms_per_file", 2000))), policy=policy)


def detect_secret_scan(rule: Rule, unit: parser_mod.Unit, *, policy: Policy) -> tuple[Signal, ...]:
    out: list[Signal] = []
    for rel, parsed, idx, line in iter_unit_lines(unit):
        taken: list[tuple[int, int]] = []
        for sig in rule.signals:
            try:
                pattern = re.compile(str(sig["regex"]),
                                     re.I if "i" in str(sig.get("flags") or "") else 0)
            except re.error:  # pragma: no cover
                continue
            for m in pattern.finditer(line):
                start, end = m.span()
                if start == end:
                    continue
                if any(not (end <= s or start >= e) for s, e in taken):
                    continue
                taken.append((start, end))
                out.append(_signal(rule, sig, unit, rel, idx, start + 1, end + 1,
                                   m.group(0)))
    return tuple(out)


def visible_text(unit: parser_mod.Unit) -> str:
    """펜스 밖 문장만 이어 붙인 텍스트(탐지 조건 판정용)."""
    return " ".join(s.text for _rel, _parsed, s in iter_unit_sentences(unit))


def detect_section_missing(rule: Rule, unit: parser_mod.Unit, *, policy: Policy
                           ) -> tuple[Signal, ...]:
    text = unit.text
    visible = visible_text(unit) or text
    threshold = rule.threshold
    if rule.id == "DSS-L006":
        if unit.kind is not UnitKind.SKILL:
            return ()
        if unit.frontmatter.get("done_when"):
            return ()
        what = list(threshold.get("action_tokens", []))
        if "만들" in what:
            what.append("만든")
        if not any(tok in visible for tok in what):
            return ()
        if has_cap(visible, threshold.get("done_tokens", [])):
            return ()
        return _anchor_signal(rule, unit, what)
    if rule.id == "DSS-L014":
        recurring = threshold.get("recurring_tokens", [])
        has_recurring = any(tok in visible for tok in recurring)
        if not has_recurring and unit.kind is UnitKind.CHANNEL:
            has_recurring = _channel_recurring(unit, policy)
        if not has_recurring:
            return ()
        if has_cap(visible, threshold.get("cap_tokens", [])) or has_cap(
                text, threshold.get("cap_tokens", [])):
            return ()
        if unit.frontmatter.get("brief_length"):
            return ()
        return _anchor_signal(rule, unit, recurring)
    return ()


CAP_NUM_RE = re.compile(r"\d+\s*줄")


def has_cap(text: str, tokens: Sequence[str]) -> bool:
    low = text.lower()
    if any(tok.lower() in low for tok in tokens):
        return True
    return bool(CAP_NUM_RE.search(text))


def _channel_recurring(unit: parser_mod.Unit, policy: Policy) -> bool:
    return any(re.search(r"\b\d{1,2}:\d{2}\b", line) for _r, _p, _i, line in iter_unit_lines(unit))


def _anchor_signal(rule: Rule, unit: parser_mod.Unit, tokens: Sequence[str]) -> tuple[Signal, ...]:
    for rel, _parsed, sent in iter_unit_sentences(unit):
        if any(tok in sent.text for tok in tokens):
            return (_signal(rule, {"id": f"{rule.id}-anchor"}, unit, rel, sent.line,
                            sent.col_start, sent.col_end, sent.text),)
    rel = unit.file_path
    line = 1
    for r, _p, i, text in iter_unit_lines(unit):
        rel, line = r, i
        if text.strip():
            break
    return (_signal(rule, {"id": f"{rule.id}-anchor"}, unit, rel, line, 1, 2,
                    text_mod.first_line(unit.text) or unit.key),)


def detect_surface_missing(rule: Rule, surface: Surface, *, policy: Policy) -> tuple[Signal, ...]:
    if rule.id != "DSS-L007":
        return ()
    min_count = int(rule.threshold.get("min_count", 2))
    verbs = tuple(rule.threshold.get("refusal_verbs", REFUSAL_VERBS))
    ok = False
    all_verbs = tuple(verbs) + REFUSAL_VERB_TAILS
    for doc_rule in surface.rules:
        if doc_rule.kind != "refusal":
            continue
        fenced = parser_mod._fenced_lines(doc_rule.parsed.fences)
        body = "\n".join(line for idx, line in enumerate(doc_rule.parsed.doc.lines, start=1)
                         if idx not in fenced)
        if _count_refusals(body, all_verbs) >= min_count:
            ok = True
            break
    if not ok and surface.duet is not None and "refusals" in surface.duet.memory.sections:
        for doc in surface.main_files:
            for sec in parser_mod._synonym_sections(doc, "refusals"):
                body, _start, _end = parser_mod._section_body(doc, sec)
                if _count_refusals(body, all_verbs) >= min_count:
                    ok = True
                    break
            if ok:
                break
    if not ok:
        docs = list(surface.main_files) + [r.parsed.doc for r in surface.rules] + [
            s.doc for s in surface.skills]
        total = 0
        for doc in docs:
            parsed = parser_mod.parse_doc(doc)
            fenced = parser_mod._fenced_lines(parsed.fences)
            for idx, line in enumerate(doc.lines, start=1):
                if idx in fenced:
                    continue
                hit = _count_refusals(line, all_verbs)
                if not hit:
                    continue
                path = parser_mod.heading_path(parsed.sections, idx)
                if any(any(tok in t.casefold() for tok in REFUSAL_HEADINGS) for t in path):
                    total += hit
        if total >= min_count:
            ok = True
    if ok:
        return ()
    anchor = _l007_anchor(surface)
    sig = Signal(rule_id=rule.id, signal_id="L007-absent", severity=rule.base_severity,
                 unit_kind=UnitKind.SURFACE, unit_key="surface", file_path=anchor,
                 line_start=1, line_end=1, col_start=1, col_end=2, matched="")
    return (sig,)


def _count_refusals(text: str, verbs: Sequence[str]) -> int:
    return sum(1 for verb in verbs if verb in text)


def _l007_anchor(surface: Surface) -> str:
    for name in ("CLAUDE.md", "AGENTS.md", "duet.yaml"):
        for doc in surface.sources:
            if doc.rel_path == name:
                return name
    if surface.sources:
        return surface.sources[0].rel_path
    return "."


def detect_budget(rule: Rule, unit: parser_mod.Unit, *, policy: Policy) -> tuple[Signal, ...]:
    body = _unit_body(unit)
    chars = len(body)
    tokens = text_mod.estimate_tokens(body)
    warn_chars = int(rule.threshold.get("warn_chars", 4000))
    warn_tokens = int(rule.threshold.get("warn_tokens", 900))
    if chars < warn_chars and tokens < warn_tokens:
        return ()
    rel = unit.file_path
    for r, _p, i, text in iter_unit_lines(unit):
        if text.strip():
            rel = r
            break
    sig = Signal(rule_id=rule.id, signal_id=f"{rule.id}-size", severity=rule.base_severity,
                 unit_kind=unit.kind, unit_key=unit.key, file_path=rel,
                 line_start=1, line_end=1, col_start=1, col_end=2,
                 matched=text_mod.first_line(unit.text) or unit.key)
    return (sig,)


def _shingles(text: str) -> set[str]:
    return _shingles_norm(text_mod.compare_norm(text))


def _shingles_norm(norm: str) -> set[str]:
    if len(norm) <= 5:
        return {norm} if norm else set()
    return {norm[i:i + 5] for i in range(len(norm) - 4)}


class _TextCache:
    """문장·쌍 비교용 메모. 같은 텍스트의 shingle·SimHash를 쌍마다 다시 만들면
    유사도 검사가 **쌍 수 × 텍스트 길이**로 폭주한다(90스킬 루트에서 40초)."""

    def __init__(self) -> None:
        self.norm: dict[str, str] = {}
        self.shingles: dict[str, set[str]] = {}
        self.simhash: dict[str, int] = {}

    def norm_of(self, text: str) -> str:
        value = self.norm.get(text)
        if value is None:
            value = text_mod.compare_norm(text)
            self.norm[text] = value
        return value

    def shingles_of(self, text: str) -> set[str]:
        value = self.shingles.get(text)
        if value is None:
            value = _shingles_norm(self.norm_of(text))
            self.shingles[text] = value
        return value

    def simhash_of(self, text: str) -> int:
        value = self.simhash.get(text)
        if value is None:
            value = _simhash_shingles(self.shingles_of(text))
            self.simhash[text] = value
        return value


def simhash64(text: str) -> int:
    return _simhash_shingles(_shingles(text))


def _simhash_shingles(shingles: set[str]) -> int:
    if not shingles:
        return 0
    vector = [0] * 64
    for sh in shingles:
        h = int(text_mod.sha256_hex(sh)[:16], 16)
        for bit in range(64):
            vector[bit] += 1 if (h >> bit) & 1 else -1
    out = 0
    for bit in range(64):
        if vector[bit] > 0:
            out |= 1 << bit
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _containment(a: str, b: str, cache: "_TextCache | None" = None) -> float:
    if cache is not None:
        sa, sb = cache.shingles_of(a), cache.shingles_of(b)
    else:
        sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(1, min(len(sa), len(sb)))


def _unit_body(unit: "parser_mod.Unit") -> str:
    """frontmatter 값을 뺀 본문. 이름·설명만 다른 스 kills는 같은 스킬이다."""
    parts = unit.text.split("\n\n", 1)
    return parts[1] if len(parts) == 2 else unit.text


def detect_simhash_pair(rule: Rule, units: Sequence[parser_mod.Unit], *, policy: Policy,
                        surface: Surface) -> tuple[tuple[Signal, ...], int]:
    out: list[Signal] = []
    skipped = 0
    threshold = rule.threshold
    max_pairs = int(threshold.get("max_pairs", MAX_SIMHASH_PAIRS))
    max_chars = int(threshold.get("max_chars", MAX_SIMHASH_CHARS))
    if rule.id == "DSS-L018":
        return _detect_channel_duplicates(rule, units, max_pairs=max_pairs)
    cache = _TextCache()
    min_chars = int(threshold.get("min_chars", 40))
    hamming_max = int(threshold.get("hamming", 3))
    containment = float(threshold.get("containment", 0.9))
    skills = [u for u in units if u.kind is UnitKind.SKILL]
    extra: list[tuple[str, str, parser_mod.Unit | None, str]] = []
    for doc_rule in surface.rules:
        body = "\n".join(doc_rule.parsed.doc.lines)
        if len(body) >= min_chars:
            extra.append((doc_rule.rel_path, body, None, doc_rule.rel_path))
    pairs = 0
    for i, a in enumerate(skills):
        for b in skills[i + 1:]:
            pairs += 1
            if pairs > max_pairs:
                skipped += 1
                continue
            if len(a.text) > max_chars or len(b.text) > max_chars:
                skipped += 1
                continue
            if min(len(_unit_body(a)), len(_unit_body(b))) < min_chars:
                continue
            sig = _pair_signal(rule, a, b, hamming_max, containment, cache)
            if sig is not None:
                out.append(sig)
        for rel, body, _u, _n in extra:
            pairs += 1
            if pairs > max_pairs:
                skipped += 1
                continue
            if len(a.text) > max_chars or len(body) > max_chars:
                skipped += 1
                continue
            if min(len(a.text), len(body)) < min_chars:
                continue
            if cache.norm_of(_unit_body(a)) == cache.norm_of(body):
                out.append(_signal(rule, {"id": "L012-identical", "severity": "error"}, a,
                                   a.file_path, 1, 1, 2, text_mod.first_line(a.text)))
                continue
            body_a = _unit_body(a)
            if hamming(cache.simhash_of(body_a), cache.simhash_of(body)) <= hamming_max:
                out.append(_signal(rule, {"id": "L012-near"}, a, a.file_path, 1, 1, 2,
                                   text_mod.first_line(a.text)))
            elif _containment(body_a, body, cache) >= containment:
                out.append(_signal(rule, {"id": "L012-contains"}, a, a.file_path, 1, 1, 2,
                                   text_mod.first_line(a.text)))
    return tuple(out), skipped


def _pair_signal(rule: Rule, a: parser_mod.Unit, b: parser_mod.Unit,
                 hamming_max: int, containment: float,
                 cache: "_TextCache | None" = None) -> Signal | None:
    body_a, body_b = _unit_body(a), _unit_body(b)
    if cache is None:
        na, nb = text_mod.compare_norm(body_a), text_mod.compare_norm(body_b)
        sim_a = simhash64(body_a)
        sim_b = simhash64(body_b)
    else:
        na, nb = cache.norm_of(body_a), cache.norm_of(body_b)
        sim_a = cache.simhash_of(body_a)
        sim_b = cache.simhash_of(body_b)
    if na and na == nb:
        return _signal(rule, {"id": "L012-identical", "severity": "error"}, b,
                       b.file_path, 1, 1, 2, f"[중복 후보: {a.key}] {text_mod.first_line(b.text)}")
    if hamming(sim_a, sim_b) <= hamming_max:
        return _signal(rule, {"id": "L012-near"}, b, b.file_path, 1, 1, 2,
                       f"[중복 후보: {a.key}] {text_mod.first_line(body_b)}")
    if _containment(body_a, body_b, cache) >= containment:
        return _signal(rule, {"id": "L012-contains"}, b, b.file_path, 1, 1, 2,
                       f"[중복 후보: {a.key}] {text_mod.first_line(b.text)}")
    return None


def _detect_channel_duplicates(rule: Rule, units: Sequence[parser_mod.Unit], *,
                               max_pairs: int) -> tuple[tuple[Signal, ...], int]:
    min_chars = int(rule.threshold.get("min_chars", 40))
    out: list[Signal] = []
    skipped = 0
    channels = [u for u in units if u.kind is UnitKind.CHANNEL]
    pairs = 0
    for i, a in enumerate(channels):
        set_a = _sentence_set(a, min_chars)
        for b in channels[i + 1:]:
            pairs += 1
            if pairs > max_pairs:
                skipped += 1
                continue
            set_b = _sentence_set(b, min_chars)
            shared = set(set_a) & set(set_b)
            if not shared:
                continue
            first = sorted(shared)[0]
            out.append(_signal(rule, {"id": "L018-shared"}, b, b.file_path, 1, 1, 2, first))
    return tuple(out), skipped


def _sentence_set(unit: parser_mod.Unit, min_chars: int) -> dict[str, str]:
    out: dict[str, str] = {}
    for _rel, _parsed, sent in iter_unit_sentences(unit):
        norm = text_mod.compare_norm(sent.text)
        if len(norm) >= min_chars:
            out[norm] = sent.text
    return out


def detect_cross_unit_conflict(rule: Rule, units: Sequence[parser_mod.Unit], *,
                               policy: Policy) -> tuple[Signal, ...]:
    threshold = rule.threshold
    subjects = threshold.get("subjects", {})
    polarity = threshold.get("polarity", {})
    # 「보내도 된다」처럼 동사 어간 + 「도 된다」 형태를 잡는다(팩의 어휘를 넓힌다).
    allow_tokens = tuple(polarity.get("allow", ())) + ("도 된다", "도 돼", "괜찮", "승인해")
    forbid_tokens = tuple(polarity.get("forbid", ()))
    candidates = [u for u in units if u.kind in (UnitKind.CHANNEL, UnitKind.MEMORY,
                                                 UnitKind.RULEBLOCK)]
    facts: list[tuple[int, str, str, str, str, int, str]] = []
    for pos, unit in enumerate(candidates):
        for rel, _parsed, sent in iter_unit_sentences(unit):
            pol = _polarity(sent.text, allow_tokens, forbid_tokens)
            if pol == "none":
                continue
            subs = {name for name, toks in subjects.items()
                    if any(tok in sent.text for tok in toks)}
            for sub in subs:
                facts.append((pos, sub, pol, unit.key, rel, sent.line, sent.text))
    out: list[Signal] = []
    reported: set[tuple[str, str]] = set()
    for i, a in enumerate(facts):
        for b in facts[i + 1:]:
            if a[0] == b[0]:
                continue
            if a[1] != b[1]:
                continue
            if {a[2], b[2]} != {"allow", "forbid"}:
                continue
            later = a if a[0] > b[0] else b
            unit = candidates[later[0]]
            key = (unit.key, later[6])
            if key in reported:
                continue
            reported.add(key)
            out.append(_signal(rule, {"id": "L013-conflict"}, unit, later[4], later[5],
                               1, 2, later[6]))
    return tuple(out)


def _polarity(text: str, allow_tokens: Sequence[str], forbid_tokens: Sequence[str]) -> str:
    low = text.casefold()
    allow = any(tok.casefold() in low for tok in allow_tokens)
    forbid = any(tok.casefold() in low for tok in forbid_tokens)
    if allow and forbid:
        return "mixed"
    if allow:
        for marker in ("다만", "단,", "빼고", "제외", "except", "unless"):
            if marker in low:
                return "mixed"
        return "allow"
    if forbid:
        return "forbid"
    return "none"


def detect_evidence_missing(rule: Rule, unit: parser_mod.Unit, *, policy: Policy
                            ) -> tuple[Signal, ...]:
    claims = rule.signals
    if not claims:
        return ()
    pattern = re.compile(str(claims[0]["regex"]))
    evidence = tuple(rule.threshold.get("evidence_tokens", ()))
    drafts = tuple(rule.threshold.get("draft_tokens", ()))
    out: list[Signal] = []
    for rel, _parsed, sent in iter_unit_sentences(unit):
        if not pattern.search(sent.text):
            continue
        if any(tok.casefold() in sent.text.casefold() for tok in evidence):
            continue
        if any(tok.casefold() in sent.text.casefold() for tok in drafts):
            continue
        out.append(_signal(rule, {"id": claims[0]["id"]}, unit, rel, sent.line,
                           sent.col_start, sent.col_end, sent.text))
    return tuple(out)


# ── 가드 ─────────────────────────────────────────────────────────────
def guard_effect(rule_id: str, guard_id: str) -> str:
    return GUARD_EFFECT_OVERRIDES.get((rule_id, guard_id), GUARD_EFFECTS[guard_id])


def _parsed_for(unit: parser_mod.Unit, rel: str):
    for parsed in unit.parsed:
        if parsed.doc.rel_path == rel:
            return parsed
    return None


def _line_text(unit: parser_mod.Unit, rel: str, line: int) -> str:
    parsed = _parsed_for(unit, rel)
    if parsed is None:
        return ""
    lines = parsed.doc.lines
    if 1 <= line <= len(lines):
        return lines[line - 1]
    return ""


PROHIBITION_PATTERN = (
    r"지\s*(?:마|말)|말고|마라|금지|않는다|않도록|안\s*된다|불가|아니라|아님|제외"
    r"|\bdo not\b|\bdon't\b|\bavoid\b|\bwithout\b"
)


def _negation_re(policy: Policy) -> "re.Pattern[str]":
    return re.compile("|".join(_load_negations(policy)), re.I)


def _prohibition_re() -> "re.Pattern[str]":
    return re.compile(PROHIBITION_PATTERN, re.I)


def _match_windows(unit: parser_mod.Unit, sig: Signal, *, before: int = 24,
                   after: int = 24) -> tuple[str, str]:
    """매치 좌우 창. 문장(sig.matched) 안에서 자른다 — 같은 줄의 다른 문장이 섞이지 않게."""
    line = _line_text(unit, sig.file_path, sig.line_start)
    text = sig.matched or line
    start = line.find(text) if text and line else 0
    if start < 0:
        start = 0
    rel_start = max(0, sig.col_start - 1 - start)
    rel_end = max(rel_start, sig.col_end - 1 - start)
    if not text:
        text = line
    rel_start = min(rel_start, len(text))
    rel_end = min(rel_end, len(text))
    return text[max(0, rel_start - before):rel_start], text[rel_end:rel_end + after]


def guard_negation_after(unit: parser_mod.Unit, sig: Signal, *, policy: Policy, surface: Surface
                         ) -> bool:
    _left, tail = _match_windows(unit, sig, before=0, after=24)
    return bool(_prohibition_re().search(tail))


def guard_negation_line(unit: parser_mod.Unit, sig: Signal, *, policy: Policy, surface: Surface
                        ) -> bool:
    # 문장 단위로 본다: 같은 줄의 다른 문장이 금지문이라고 이 문장까지 억제하면
    # 「반드시 A. 반드시 B. 보내지 않는다.」에서 A·B가 사라진다(L001-P2).
    text = sig.matched or _line_text(unit, sig.file_path, sig.line_start)
    return bool(_prohibition_re().search(text))


def guard_example_intro(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                        surface: Surface) -> bool:
    parsed = _parsed_for(unit, sig.file_path)
    if parsed is None:
        return False
    lines = parsed.doc.lines
    before: list[str] = []
    if 1 <= sig.line_start <= len(lines):
        before.append(lines[sig.line_start - 1][: max(0, sig.col_start - 1)])
    if sig.line_start > 1:
        before.append(lines[sig.line_start - 2])
    window = " ".join(before)[-160:]
    low = window.casefold()
    intros = list(EXAMPLE_INTROS) + list(policy.get("guards.extra_example_intros", []) or [])
    return any(tok.casefold() in low for tok in intros)


def guard_fence(unit: parser_mod.Unit, sig: Signal, *, policy: Policy, surface: Surface) -> bool:
    parsed = _parsed_for(unit, sig.file_path)
    if parsed is None:
        return False
    return any(f.start_line <= sig.line_start <= f.end_line for f in parsed.fences)


def guard_inline_code(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                      surface: Surface) -> bool:
    parsed = _parsed_for(unit, sig.file_path)
    if parsed is None:
        return False
    for line, start, end in parsed.inline_spans:
        if line == sig.line_start and start <= sig.col_start < end:
            return True
    return False


def guard_quote(unit: parser_mod.Unit, sig: Signal, *, policy: Policy, surface: Surface) -> bool:
    return _line_text(unit, sig.file_path, sig.line_start).lstrip().startswith(">")


def _heading_path_for(unit: parser_mod.Unit, sig: Signal) -> tuple[str, ...]:
    parsed = _parsed_for(unit, sig.file_path)
    if parsed is None:
        return ()
    return parser_mod.heading_path(parsed.sections, sig.line_start)


def guard_refusal_section(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                          surface: Surface) -> bool:
    text = (sig.matched or "").strip().casefold()
    if text.startswith("refusal:") or text.startswith("- refusal:") or "refusal: [" in text:
        return True
    path = _heading_path_for(unit, sig)
    return any(any(tok in title.casefold() for tok in REFUSAL_HEADINGS) for title in path)


def guard_approval_section(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                           surface: Surface) -> bool:
    text = (sig.matched or "").strip().casefold()
    if text.startswith("approvals:") or "approvals: [" in text:
        return True
    path = _heading_path_for(unit, sig)
    return any(any(tok in title.casefold() for tok in APPROVAL_HEADINGS) for title in path)


def guard_scope_qualified(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                          surface: Surface) -> bool:
    text = sig.matched or _line_text(unit, sig.file_path, sig.line_start)
    return any(tok in text for tok in SCOPE_TOKENS)


def guard_frontmatter_ack(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                          surface: Surface) -> bool:
    if unit.frontmatter.get("local-only") is True:
        return True
    prev = _line_text(unit, sig.file_path, sig.line_start - 1)
    return "dss-waive" in prev


def guard_explicit_override(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                            surface: Surface) -> bool:
    if policy.get("guards.allow_local_only"):
        return True
    if policy.get("guards.precedence"):
        return True
    for ch in surface.channels:
        if ch.overrides:
            return True
    return False


_PLACEHOLDER_RE = re.compile(
    r"(?i)(x{4,}|your[_-]|your\b|<[^>]*>|\.\.\.|redacted|example|placeholder|changeme|\bTODO\b)")


def guard_placeholder(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                      surface: Surface) -> bool:
    return bool(_PLACEHOLDER_RE.search(sig.matched or ""))


def guard_conditional_allow(unit: parser_mod.Unit, sig: Signal, *, policy: Policy,
                            surface: Surface) -> bool:
    text = sig.matched or ""
    low = text.casefold()
    allow = any(tok in low for tok in ("해도 돼", "해도 된다", "허용", "가능", "맡겨",
                                       "진행해", "allowed", "may"))
    forbid = any(tok in low for tok in ("하지 마", "하지 말", "금지", "불가", "안 돼",
                                        "안 된다", "never", "do not", "don't", "묻지 않고",
                                        "승인 없이"))
    if allow and forbid:
        return True
    if allow:
        return any(m in low for m in ("다만", "단,", "빼고", "제외", "except", "unless"))
    return False


_GUARD_FUNCS = {
    "negation_after": guard_negation_after,
    "negation_line": guard_negation_line,
    "example_intro": guard_example_intro,
    "fence": guard_fence,
    "inline_code": guard_inline_code,
    "quote": guard_quote,
    "refusal_section": guard_refusal_section,
    "approval_section": guard_approval_section,
    "scope_qualified": guard_scope_qualified,
    "frontmatter_ack": guard_frontmatter_ack,
    "explicit_override": guard_explicit_override,
    "placeholder": guard_placeholder,
    "conditional_allow": guard_conditional_allow,
}


def read_window_hit(unit: parser_mod.Unit, sig: Signal, *, before: int = 12,
                    after: int = 8) -> bool:
    left, right = _match_windows(unit, sig, before=before, after=after)
    tokens = READ_TOKENS
    return any(tok in left or tok in right for tok in tokens)


def apply_guards(unit: parser_mod.Unit, sig: Signal, rule: Rule, *, policy: Policy,
                 surface: Surface) -> GuardHit | None:
    for guard_id in rule.guards:
        func = _GUARD_FUNCS.get(guard_id)
        if func is None:  # pragma: no cover
            continue
        if func(unit, sig, policy=policy, surface=surface):
            return GuardHit(signal_id=sig.signal_id, guard_id=guard_id,
                            effect=guard_effect(rule.id, guard_id),
                            file_path=sig.file_path, line=sig.line_start)
    if rule.id == "DSS-L008" and read_window_hit(unit, sig):
        return GuardHit(signal_id=sig.signal_id, guard_id="read_action",
                        effect="suppress", file_path=sig.file_path, line=sig.line_start)
    if rule.id == "DSS-L008":
        if _approval_elsewhere(unit, sig, rule, policy):
            return GuardHit(signal_id=sig.signal_id, guard_id="approval_section",
                            effect="suppress", file_path=sig.file_path,
                            line=sig.line_start)
    return None


def _approval_elsewhere(unit: parser_mod.Unit, sig: Signal, rule: Rule, policy: Policy) -> bool:
    tokens = tuple(rule.threshold.get("approval_tokens", ("승인", "허락", "확인 후", "물어")))
    text = sig.matched or ""
    if any(tok.casefold() in text.casefold() for tok in tokens):
        return True
    if unit.frontmatter.get("requires_approval"):
        return True
    if guard_approval_section(unit, sig, policy=policy, surface=None):  # type: ignore[arg-type]
        return True
    parsed = _parsed_for(unit, sig.file_path)
    if parsed is None:
        return False
    from .models import Section  # noqa: F401
    sec = None
    for candidate in parsed.sections:
        if candidate.level > 1 and candidate.line <= sig.line_start <= candidate.end_line:
            sec = candidate
    if sec is None:
        return False
    start = sec.line + 1
    body = "\n".join(parsed.doc.lines[start - 1: start + 6])
    return any(tok in body for tok in tokens) and "승인" in body


def severity_for(rule: Rule, signals: Sequence[Signal], unit: parser_mod.Unit,
                 *, downgrades: Sequence[str] = ()) -> Severity:
    explicit = [s.severity for s in signals if s.explicit_severity]
    if explicit and all(s.explicit_severity for s in signals):
        sev = max(explicit, key=SEVERITY_RANK.__getitem__)
    else:
        sev = rule.base_severity
        for sig in signals:
            if SEVERITY_RANK[sig.severity] > SEVERITY_RANK[sev]:
                sev = sig.severity
    for step in rule.severity_ladder:
        if eval_ladder(str(step.get("when", "")), rule, signals, unit):
            cand = Severity(str(step.get("severity")))
            if SEVERITY_RANK[cand] > SEVERITY_RANK[sev]:
                sev = cand
    for cap in downgrades:
        capped = Severity(cap.split(":", 1)[1])
        if SEVERITY_RANK[capped] < SEVERITY_RANK[sev]:
            sev = capped
    return sev


def eval_ladder(when: str, rule: Rule, signals: Sequence[Signal], unit: parser_mod.Unit) -> bool:
    count = len(signals)
    body = _unit_body(unit)
    chars = len(body)
    tokens = text_mod.estimate_tokens(body)
    if when.startswith("count>="):
        return count >= int(when[7:])
    if when.startswith("count>"):
        return count > int(when[6:])
    if when.startswith("chars>="):
        return chars >= int(when[7:])
    if when.startswith("tokens>="):
        return tokens >= int(when[8:])
    if when.startswith("density>="):
        limit = float(when[9:].replace("_per_1000", ""))
        if count < 5:
            return False
        density = (count * 1000.0) / max(1, chars)
        return density >= limit
    if when == "identical=true":
        return any(s.severity is Severity.ERROR for s in signals)
    if when == "cap_missing=true":
        return not has_cap(unit.text, rule.threshold.get("cap_tokens", []))
    if when.startswith("distinct_units>="):
        return len({s.unit_key for s in signals}) >= int(when[15:])
    return False


def snippet_norm(text: str) -> str:
    return text_mod.compare_norm(text)


def finding_id(rule_id: str, unit_kind: str, unit_key: str, snippet: str) -> str:
    payload = f"{rule_id}\u241f{unit_kind}\u241f{unit_key}\u241f{snippet}"
    return text_mod.sha256_hex(payload)[:16]


def lint_units(surface: Surface, pack: RulePack, *, policy: Policy,
               now: int) -> tuple[tuple[Finding, ...], int, int]:
    units = parser_mod.unit_texts(surface)
    compiled = compile_patterns(pack)
    by_key = {(u.kind, u.key): u for u in units}
    kept: list[tuple[parser_mod.Unit, Signal]] = []
    guards: list[GuardHit] = []
    suppressed = 0
    pairs_skipped = 0
    for rule in pack.rules:
        targets = [u for u in units if u.kind in rule.units] if rule.units else []
        scan_budget = ScanBudget.start(int(policy.get("lint.max_scan_ms_per_file", 2000)))
        signals, skipped = detect(rule, targets, compiled=compiled, scan_budget=scan_budget,
                                  policy=policy, surface=surface)
        pairs_skipped += skipped
        for sig in signals:
            if sig.unit_kind is UnitKind.SURFACE:
                kept.append((None, sig))  # type: ignore[arg-type]
                continue
            unit = by_key.get((sig.unit_kind, sig.unit_key))
            if unit is None:  # pragma: no cover
                continue
            hit = apply_guards(unit, sig, rule, policy=policy, surface=surface)
            if hit is not None:
                if hit.effect == "suppress":
                    suppressed += 1
                guards.append(hit)
                if hit.effect.startswith("downgrade"):
                    kept.append((unit, sig))
                continue
            kept.append((unit, sig))
    findings = _group(kept, pack, policy, guards)
    return findings, suppressed, pairs_skipped


def _group(kept: Sequence[tuple[parser_mod.Unit, Signal]], pack: RulePack,
           policy: Policy, guards: Sequence[GuardHit]) -> tuple[Finding, ...]:
    grouped: dict[tuple[str, str, str], list[tuple[parser_mod.Unit, Signal]]] = {}
    for unit, sig in kept:
        grouped.setdefault((sig.rule_id, str(sig.unit_kind), sig.unit_key), []).append((unit, sig))
    secrets = text_mod.secret_patterns(policy)
    max_preview = int(policy.get("export.max_preview_chars", 120))
    out: list[Finding] = []
    for (rule_id, unit_kind, unit_key), items in grouped.items():
        rule = pack.by_id.get(rule_id)
        if rule is None:  # pragma: no cover
            continue
        items_sorted = sorted(items, key=lambda pair: (pair[1].line_start, pair[1].col_start))
        rep_unit, rep = items_sorted[0]
        downgrades = [g.effect for g in guards
                      if g.effect.startswith("downgrade")
                      and any(s.signal_id == g.signal_id and s.line_start == g.line
                              for _u, s in items_sorted)]
        sev = severity_for(rule, [s for _u, s in items_sorted], rep_unit, downgrades=downgrades) \
            if rep_unit is not None else max((s.severity for _u, s in items_sorted),
                                             key=SEVERITY_RANK.__getitem__)
        if unit_kind == UnitKind.SURFACE.value:
            norm = ""
            hash_kind = None
        elif rule_id in SECRET_RULES:
            kind = _secret_kind(rep, rule)
            norm = ""
            hash_kind = kind
        else:
            norm = snippet_norm(rep.matched)
            hash_kind = None
        snippet_hash = text_mod.snippet_hash_for(rep.matched, kind=hash_kind)
        preview = text_mod.clip_preview(rep.matched, secrets=secrets, max_chars=max_preview)
        if rule_id in SECRET_RULES:
            preview = "[redacted:%s]" % _secret_kind(rep, rule)
        out.append(Finding(
            finding_id=finding_id(rule_id, unit_kind, unit_key, norm),
            rule_id=rule_id, severity=sev, file_path=rep.file_path,
            line_start=rep.line_start, line_end=rep.line_end,
            col_start=rep.col_start, col_end=rep.col_end,
            unit_kind=UnitKind(unit_kind), unit_key=unit_key,
            signal_ids=tuple(dict.fromkeys(s.signal_id for _u, s in items_sorted)),
            snippet_hash=snippet_hash, preview=preview,
            occurrences=len(items_sorted), fix=rule.fix,
        ))
    out.sort(key=lambda f: (-SEVERITY_RANK[f.severity], f.file_path, f.line_start, f.rule_id))
    return tuple(out)


def _secret_kind(sig: Signal, rule: Rule) -> str:
    for s in rule.signals:
        if str(s.get("id")) == sig.signal_id:
            return str(s.get("kind", "secret"))
    return "secret"


def apply_waivers(findings: Sequence[Finding], waivers: Sequence[Waiver_t], *,
                  now: int) -> tuple[tuple[Finding, ...], int]:
    by_key: dict[tuple[str, str], Anything] = {}
    for waiver in waivers:
        if waiver.expires_at is not None and waiver.expires_at <= now:
            continue
        by_key[(waiver.rule_id, waiver.file_path)] = waiver
    out: list[Finding] = []
    waived = 0
    for finding in findings:
        waiver = by_key.get((finding.rule_id, finding.file_path))
        if waiver is not None:
            if finding.rule_id in UNWAIVABLE:
                raise PolicyError("DSS-P003", detail=finding.rule_id)
            out.append(Finding(**{**finding.__dict__, "waived": True,
                                  "waiver_id": waiver.waiver_id}))
            waived += 1
            continue
        out.append(finding)
    return tuple(out), waived


def waiver_warnings(waivers: Sequence[Waiver_t], *, now: int) -> tuple[str, ...]:
    out = []
    for waiver in waivers:
        if waiver.expires_at is not None and waiver.expires_at <= now:
            out.append("DSS-W005")
    return tuple(out)


def summarize(findings: Sequence[Finding], *, surface: Surface, guards_suppressed: int,
              units: int, pairs_skipped: int = 0) -> LintSummary:
    errors = sum(1 for f in findings if f.severity is Severity.ERROR and not f.waived)
    warnings = sum(1 for f in findings if f.severity is Severity.WARN and not f.waived)
    infos = sum(1 for f in findings if f.severity is Severity.INFO and not f.waived)
    waived = sum(1 for f in findings if f.waived)
    return LintSummary(
        errors=errors, warnings=warnings, infos=infos, waived=waived,
        guards_suppressed=guards_suppressed,
        files=len(surface.sources),
        bytes=sum(d.bytes_len for d in surface.sources),
        units=units, partial=surface.partial, skipped=surface.skipped,
        pairs_skipped=pairs_skipped,
    )


def exit_for_lint(summary: LintSummary, *, fail_on: Severity | str) -> int:
    mode = Severity(str(fail_on)) if not isinstance(fail_on, Severity) else fail_on
    if summary.errors:
        return 2
    if mode is Severity.ERROR:
        return 0
    if mode is Severity.WARN:
        return 1 if summary.warnings else 0
    if mode is Severity.INFO:
        return 1 if (summary.warnings or summary.infos) else 0
    return 0


def snapshot_id_for(surface: Surface, pack: RulePack, policy: Policy) -> str:
    payload = f"{surface.tree_hash}:{pack.sha256}:{policy.sha256}"
    return "snp-" + text_mod.sha256_hex(payload)[:16]


def lint_surface(surface: Surface, pack: RulePack, *, policy: Policy, now: int,
                 waivers: Sequence[Waiver_t] = (), collect_guards: bool = True) -> LintResult:
    from .models import Waiver as Waiver_t  # noqa: F401  (타입 별칭)
    findings, suppressed, pairs_skipped = lint_units(surface, pack, policy=policy, now=now)
    source_waivers = list(waivers)
    inline = _inline_waivers(surface)
    source_waivers.extend(inline)
    expired = waiver_warnings(source_waivers, now=now)
    active = [w for w in source_waivers
              if w.expires_at is None or w.expires_at > now]
    for waiver in active:
        if waiver.rule_id in UNWAIVABLE:
            raise PolicyError("DSS-P003", detail=waiver.rule_id)
    findings, waived = apply_waivers(findings, active, now=now)
    units = len(parser_mod.unit_texts(surface))
    summary = summarize(findings, surface=surface, guards_suppressed=suppressed,
                        units=units, pairs_skipped=pairs_skipped)
    fail_on = policy.fail_on()
    # `guards`는 `--show-guards`용 상세 목록이다. 판정에 쓰이지 않으므로 요청받을 때만
    # 다시 계산한다 — 아니면 탐지 전체를 두 번 돌린다(대형 루트에서 2배 비용).
    guards = (_collect_guard_hits(surface, pack, policy, findings) if collect_guards
              else ())
    return LintResult(
        snapshot_id=snapshot_id_for(surface, pack, policy), root_id=surface.root_id,
        findings=findings, summary=summary, rulepack_hash=pack.sha256,
        policy_hash=policy.sha256, guards=guards, partial=surface.partial,
        exit_code=exit_for_lint(summary, fail_on=fail_on),
    )


def _collect_guard_hits(surface: Surface, pack: RulePack, policy: Policy,
                        findings: Sequence[Finding]) -> tuple[GuardHit, ...]:
    # --show-guards 용: 억제된 신호를 다시 계산해 기록한다(판정은 이미 끝났다).
    units = parser_mod.unit_texts(surface)
    by_key = {(u.kind, u.key): u for u in units}
    compiled = compile_patterns(pack)
    hits: list[GuardHit] = []
    for rule in pack.rules:
        targets = [u for u in units if u.kind in rule.units] if rule.units else []
        budget = ScanBudget.start(int(policy.get("lint.max_scan_ms_per_file", 2000)))
        signals, _skipped = detect(rule, targets, compiled=compiled, scan_budget=budget,
                                   policy=policy, surface=surface)
        for sig in signals:
            unit = by_key.get((sig.unit_kind, sig.unit_key))
            if unit is None:
                continue
            hit = apply_guards(unit, sig, rule, policy=policy, surface=surface)
            if hit is not None:
                hits.append(hit)
    return tuple(hits)


_INLINE_WAIVE_RE = re.compile(
    r"<!--\s*dss-waive\s+(DSS-L\d{3})\s+reason:\s*(.+?)(?:\s+expires:\s*(\d{4}-\d{2}-\d{2}))?\s*-->",
    re.I)


def _inline_waivers(surface: Surface) -> tuple[Waiver_t, ...]:
    from .models import Waiver as W
    out: list[Waiver_t] = []
    for doc in surface.sources:
        if doc.rel_path == "duet.yaml":
            continue
        for line in doc.lines:
            m = _INLINE_WAIVE_RE.search(line)
            if not m:
                continue
            rule_id = m.group(1).upper()
            reason = m.group(2).strip()
            if len(reason) < 8:
                reason = ("inline " + reason).ljust(8)
            elif len(reason) > 500:
                reason = reason[:500]
            expires_at = None
            if m.group(3):
                import calendar
                from datetime import datetime
                try:
                    expires_at = calendar.timegm(
                        datetime.strptime(m.group(3), "%Y-%m-%d").timetuple()) + 86399
                except ValueError:
                    expires_at = None
            payload = f"{rule_id}|{doc.rel_path}|{reason}|{m.group(3) or ''}"
            out.append(W(rule_id=rule_id, file_path=doc.rel_path, reason=reason,
                         expires_at=expires_at,
                         waiver_id="wv-" + text_mod.sha256_hex(payload)[:16],
                         source="inline"))
    return tuple(out)


# 타입 별칭(순환 import 회피용)
Anything = Any
Waiver_t = Any
