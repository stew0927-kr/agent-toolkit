"""규칙 카탈로그 C001~C024 + 정책 로드·검증·병합·해시 + 어휘 로드.

카탈로그는 **코드 상수**다(도구의 정체성). 사용자가 바꿀 수 있는 것은 심각도·임계·어휘뿐이다.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    BudgetPolicy, CGError, EvidencePolicy, InternalError, LimitsPolicy, LossPolicy,
    MergePolicy, Policy, PolicyError, PrivacyPolicy, ProhibitionPolicy, SLOT_ORDER,
    Severity, ShapePolicy, Slot, SlotsPolicy, TermKind, TermsPolicy, TokensPolicy,
    canonical_json,
)


@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str
    name: str
    title_ko: str
    severity: Severity
    detector: str
    kinds: tuple[TermKind, ...] = ()
    policy_keys: tuple[str, ...] = ()
    sub_codes: tuple[str, ...] = ()
    blockable: bool = True
    non_waivable_sub_codes: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    without: str = ""          # "무엇을 찾지 않는지"(README §4)


DETECTORS = (
    "slot_structure", "line_hygiene", "term_loss", "term_support",
    "line_evidence", "prohibition", "merge", "loop",
)


def _r(code, name, title, sev, det, *, kinds=(), keys=(), subs=(), blockable=True,
       nonwaive=(), tests=(), without="") -> RuleSpec:
    return RuleSpec(code=code, name=name, title_ko=title, severity=sev,
                    detector=det, kinds=tuple(kinds), policy_keys=tuple(keys),
                    sub_codes=tuple(subs), blockable=blockable,
                    non_waivable_sub_codes=tuple(nonwaive),
                    tests=tuple(tests), without=without)


_SPECS = (
    _r("C001", "SLOT_MISSING", "필수 슬롯 누락", Severity.BLOCK, "slot_structure",
       keys=("slots.required",), subs=("slot",),
       tests=("T-SLOT-04", "T-SLOT-09"), without="슬롯 내용의 품질"),
    _r("C002", "SLOT_EMPTY", "슬롯은 있으나 줄 0", Severity.BLOCK, "slot_structure",
       keys=("slots.required_non_empty",), subs=("required", "optional"),
       tests=("T-SLOT-06", "T-SLOT-07"), without="헤더만 있고 줄이 없는 이유"),
    _r("C003", "SLOT_ORDER", "슬롯 순서 뒤바뀜", Severity.WARN, "slot_structure",
       keys=("slots.strict_order",), subs=("order",),
       tests=("T-SLOT-08",), without="누락된 슬롯(C001)"),
    _r("C004", "LINE_DUPLICATE", "같은 슬롯 안 중복 줄", Severity.WARN, "line_hygiene",
       keys=("slots.max_lines_per_slot",), subs=("duplicate", "overflow"),
       tests=("T-SLOT-10", "T-SLOT-11", "T-SLOT-16"), without="다른 슬롯의 반복"),
    _r("C005", "MONEY_LOST", "보호 금액 소실", Severity.BLOCK, "term_loss",
       kinds=(TermKind.MONEY,), subs=("protected", "ratio", "approx"),
       keys=("loss.protect_tail_chars", "loss.protect_head_chars",
             "loss.critical_patterns", "loss.warn_lost_ratio"),
       tests=("T-LOSS-01",), without="비보호 구간의 모든 금액 보존"),
    _r("C006", "NUMBER_LOST", "(보호) 숫자 소실", Severity.BLOCK, "term_loss",
       kinds=(TermKind.NUMBER,), subs=("protected", "ratio"),
       keys=("loss.warn_lost_ratio",), tests=("T-LOSS-09",),
       without="단위 없는 모든 정수"),
    _r("C007", "DATE_LOST", "날짜·기한 소실", Severity.BLOCK, "term_loss",
       kinds=(TermKind.DATE,), subs=("protected", "ratio"),
       keys=("loss.warn_lost_ratio",), tests=("T-LOSS-15",),
       without="시간대 표기 차이"),
    _r("C008", "PATH_LOST", "경로·파일명 소실", Severity.BLOCK, "term_loss",
       kinds=(TermKind.PATH,), subs=("protected", "ratio"),
       keys=("terms.path_extensions",), tests=("T-LOSS-23",),
       without="확장자 없는 일반 단어"),
    _r("C009", "URL_LOST", "URL 소실", Severity.WARN, "term_loss",
       kinds=(TermKind.URL,), subs=("ratio",), keys=("loss.warn_lost_ratio",),
       tests=("T-LOSS-31",), without="스킴 없는 도메인 표기"),
    _r("C010", "COMMAND_LOST", "명령·플래그 소실", Severity.WARN, "term_loss",
       kinds=(TermKind.COMMAND,), subs=("ratio",), keys=("terms.commands",),
       tests=("T-LOSS-34",), without="목록 밖 일반 동사"),
    _r("C011", "ID_LOST", "이슈·PR·커밋·버전 소실", Severity.WARN, "term_loss",
       kinds=(TermKind.ID,), subs=("ratio",), keys=("loss.warn_lost_ratio",),
       tests=("T-LOSS-37",), without="순수 숫자·64 hex 해시"),
    _r("C012", "PROHIBITION_LOST", "금지 규칙 소실", Severity.BLOCK, "prohibition",
       subs=("absent", "wrong_slot"),
       keys=("prohibition.ko_markers", "prohibition.require_constraint_slot"),
       tests=("T-PRO-02",), without="완곡 표현(의심 카운터로만)"),
    _r("C013", "NEGATION_FLIP", "금지→허용 극성 반전", Severity.BLOCK, "prohibition",
       subs=("flip",), keys=("prohibition.polarity_window_chars",),
       tests=("T-PRO-05",), without="어미 변화·완곡의 의미 판정"),
    _r("C014", "VALUE_CONFLICT", "슬롯 간 같은 대상 다른 값", Severity.BLOCK,
       "term_support", subs=("conflict", "open_pending"),
       keys=("evidence.conflict_min_shared", "limits.max_pairs"),
       tests=("T-EVID-20",), without="한 줄 안의 값 범위"),
    _r("C015", "GOAL_DRIFT", "GOAL이 원문과 어긋남", Severity.WARN, "line_evidence",
       subs=("drift",), keys=("evidence.goal_scan_chars", "evidence.goal_min_overlap"),
       tests=("T-EVID-24",), without="첫 사용자 메시지와의 정확한 일치"),
    _r("C016", "NEXT_UNVERIFIABLE", "NEXT가 검증 불가능", Severity.WARN, "line_evidence",
       subs=("vague", "restates_goal"), keys=("evidence.min_content_tokens",),
       tests=("T-EVID-27",), without="계획의 실현 가능성"),
    _r("C017", "QUOTE_UNSUPPORTED", "인용이 원문에 없음", Severity.BLOCK, "line_evidence",
       subs=("not_found", "truncated_source"), keys=("evidence.min_quote_chars",),
       tests=("T-EVID-02",), without="4자 미만 인용"),
    _r("C018", "TERM_UNSUPPORTED", "요약에만 있는 토큰(환각)", Severity.BLOCK,
       "term_support", subs=("unsupported",), keys=("evidence.min_identifiers",),
       tests=("T-EVID-07",), without="원문이 잘렸을 때의 값(그때는 WARN)"),
    _r("C019", "LINE_UNEVIDENCED", "줄 단위 근거 없음", Severity.WARN, "line_evidence",
       subs=("lines",), keys=("evidence.unevidenced_warn_ratio",
                              "evidence.unevidenced_block_ratio"),
       tests=("T-EVID-13",), without="의미 유사도"),
    _r("C020", "COMPRESSION_SHAPE", "요약이 더 김 / 과압축", Severity.WARN, "loop",
       subs=("longer", "over"), keys=("shape.max_ratio", "shape.min_ratio"),
       tests=("T-LOOP-01",), without="압축 품질"),
    _r("C021", "FROM_SCRATCH", "이전 요약 병합 흔적 없음", Severity.WARN, "merge",
       subs=("zero_carry", "low_carry"), keys=("merge.min_carry_ratio",),
       tests=("T-MRG-01",), without="사라진 PROGRESS(끝난 일)"),
    _r("C022", "COMPACTION_BUDGET", "연속 압축 초과·조기·포화", Severity.BLOCK, "loop",
       subs=("consecutive", "consecutive_warn", "premature", "window_full"),
       keys=("budget.max_consecutive", "budget.window_tokens"),
       nonwaive=("consecutive",), tests=("T-LOOP-05",),
       without="토큰이 실제로 줄었는지(C020)"),
    _r("C023", "LOOP_NO_PROGRESS", "직전과 같거나 거의 같은 요약", Severity.BLOCK,
       "loop", subs=("identical", "similar"), blockable=False,
       keys=("merge.similarity_threshold",), tests=("T-LOOP-15",),
       without="요약의 유용성"),
    _r("C024", "SOURCE_INTEGRITY", "입력·계보 무결성", Severity.BLOCK, "loop",
       subs=("chain_broken", "seq_conflict", "gapped_seq", "parent_unknown",
             "prev_mismatch", "source_changed"), blockable=False,
       keys=("limits.chain_verify_tail",), tests=("T-MRG-09",),
       without="요약의 내용(입력 전제를 본다)"),
)

CATALOG: dict[str, RuleSpec] = {spec.code: spec for spec in _SPECS}
CATALOG_ORDER: tuple[str, ...] = tuple(spec.code for spec in _SPECS)

if len(CATALOG_ORDER) != 24 or CATALOG_ORDER != tuple(
        f"C{i:03d}" for i in range(1, 25)):
    raise InternalError("규칙 카탈로그가 깨졌습니다(C001~C024 24개)", code="CG-X001")
if len({s.name for s in _SPECS}) != 24:
    raise InternalError("규칙 이름이 중복됩니다", code="CG-X001")
if any(s.detector not in DETECTORS for s in _SPECS):
    raise InternalError("알 수 없는 detector", code="CG-X001")


# --------------------------------------------------------------------------
# 정책 스키마: 범위·타입·provenance
# --------------------------------------------------------------------------
_SLOT_NAMES = set(SLOT_ORDER)
_KIND_NAMES = {k.value for k in TermKind}

# (min, max) — 정수 키
_RANGES: dict[str, tuple[float, float]] = {
    "policy_version": (1, 1),
    "slots.max_lines_per_slot": (1, 500),
    "limits.max_source_bytes": (1024, 64 * 1024 * 1024),
    "limits.max_summary_bytes": (1024, 8 * 1024 * 1024),
    "limits.max_line_chars": (80, 65_536),
    "limits.max_summary_lines": (6, 20_000),
    "limits.max_terms_per_kind": (10, 50_000),
    "limits.max_findings": (10, 10_000),
    "limits.max_quote_chars": (4, 4_000),
    "limits.max_pairs": (100, 100_000),
    "limits.max_prohibitions": (10, 2_000),
    "limits.max_prohibition_sentence_chars": (100, 2_000),
    "limits.max_core_tokens": (2, 20),
    "limits.max_similarity_chars": (2_000, 200_000),
    "limits.max_ngram_chars": (65_536, 8_388_608),
    "limits.chain_verify_tail": (0, 50_000),
    "limits.max_history_last": (1, 10_000),
    "limits.max_protect_regex_chars": (1, 2_000),
    "limits.regex_budget_ms": (50, 60_000),
    "limits.max_preview_chars": (40, 500),
    "terms.reference_year": (2000, 2100),
    "terms.min_number_digits": (1, 6),
    "evidence.min_quote_chars": (2, 40),
    "evidence.ngram_n": (3, 8),
    "evidence.min_ngram_coverage": (0.05, 0.95),
    "evidence.min_word_coverage": (0.1, 0.95),
    "evidence.min_syllable_coverage": (0.1, 0.95),
    "evidence.term_min_coverage": (0.0, 1.0),
    "evidence.min_identifiers": (1, 10),
    "evidence.unevidenced_warn_ratio": (0.0, 1.0),
    "evidence.unevidenced_block_ratio": (0.0, 1.0),
    "evidence.goal_scan_chars": (200, 50_000),
    "evidence.goal_min_overlap": (0.0, 1.0),
    "evidence.goal_min_tokens": (1, 50),
    "evidence.min_content_tokens": (1, 20),
    "evidence.conflict_min_shared": (1, 10),
    "evidence.next_goal_similarity": (0.5, 1.0),
    "loss.protect_tail_chars": (0, 200_000),
    "loss.protect_tail_ratio": (0.0, 0.5),
    "loss.protect_head_chars": (0, 50_000),
    "loss.critical_window_chars": (0, 4_000),
    "loss.max_block_terms": (1, 100),
    "prohibition.polarity_window_chars": (4, 200),
    "prohibition.same_rule_jaccard": (0.2, 1.0),
    "prohibition.min_core_tokens": (1, 10),
    "merge.min_carry_ratio": (0.0, 1.0),
    "merge.block_carry_ratio": (0.0, 1.0),
    "merge.min_prev_items": (1, 50),
    "merge.same_item_jaccard": (0.1, 1.0),
    "merge.similarity_ngram": (3, 8),
    "merge.similarity_threshold": (0.8, 1.0),
    "merge.short_summary_chars": (0, 2_000),
    "shape.max_ratio": (0.2, 5.0),
    "shape.min_ratio": (0.0, 0.5),
    "shape.min_source_tokens": (0, 100_000),
    "budget.window_tokens": (1_000, 10_000_000),
    "budget.buffer_tokens": (0, 200_000),
    "budget.max_consecutive": (1, 20),
    "budget.warn_consecutive": (1, 20),
    "budget.max_window_fill": (0.3, 1.0),
    "tokens.ascii_chars_per_token": (1.0, 10.0),
    "tokens.nonascii_chars_per_token": (0.5, 6.0),
}

_FLOAT_KEYS = {k for k, (lo, hi) in _RANGES.items()
               if isinstance(lo, float) or isinstance(hi, float)} - {
    "terms.reference_year"}
_INT_KEYS = {k for k in _RANGES if k not in _FLOAT_KEYS}

_BOOL_KEYS = {
    "slots.strict_order", "slots.allow_alias_headings",
    "terms.include_bare_numbers", "loss.protect_prohibition",
    "loss.block_when_protected", "loss.approx_downgrade",
    "prohibition.require_constraint_slot", "prohibition.strict",
    "prohibition.hedge_suspicion", "budget.enforce_premature",
    "privacy.store_text", "privacy.store_source_text",
}

_LIST_SLOT_KEYS = {
    "slots.required", "slots.required_non_empty", "evidence.slots_exempt_ngram",
    "privacy.store_text_slots",
}
_LIST_KIND_KEYS = {"terms.kinds", "loss.protect_kinds"}
_LIST_STR_KEYS = {
    "terms.path_extensions", "terms.commands", "loss.critical_patterns",
    "prohibition.ko_markers", "prohibition.en_markers",
    "prohibition.hedge_markers", "prohibition.double_negation",
    "privacy.mask_preview", "severity.strict_escalate", "evidence.ngram_kinds",
}
_MAP_KEYS = {"loss.warn_lost_ratio", "severity.overrides"}

PROVENANCE: dict[str, str] = {
    "slots.required": "brief",
    "slots.required_non_empty": "ours",
    "slots.strict_order": "docs",
    "slots.allow_alias_headings": "ours",
    "terms.kinds": "brief",
    "loss.protect_tail_chars": "docs(최근 30% 발상)",
    "loss.protect_head_chars": "ours(브리프 4)",
    "loss.block_when_protected": "brief",
    "prohibition.ko_markers": "brief",
    "prohibition.en_markers": "brief",
    "prohibition.require_constraint_slot": "brief",
    "evidence.min_ngram_coverage": "ours(미캘리브레이션)",
    "evidence.min_word_coverage": "ours(미캘리브레이션)",
    "evidence.min_syllable_coverage": "ours(미캘리브레이션)",
    "shape.min_ratio": "docs(98% 압축 경고)",
    "budget.window_tokens": "docs(Claude Code 400K)",
    "budget.buffer_tokens": "docs(13K)",
    "budget.max_consecutive": "brief(3회) + docs(2회 초과 중단)",
    "privacy.store_text": "ours(D13)",
    "privacy.store_text_slots": "ours(V24)",
    "privacy.store_source_text": "D13(고정)",
}


def provenance(key: str) -> str:
    return PROVENANCE.get(key, "ours")


def default_policy_path() -> Path:
    return Path(__file__).resolve().parent / "data" / "policy.default.json"


def default_policy_data() -> dict[str, Any]:
    path = default_policy_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        raise PolicyError(f"기본 정책 파일을 읽을 수 없습니다: {path}",
                          code="CG-P001", hint=str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise PolicyError(f"기본 정책 JSON이 깨졌습니다: {exc}", code="CG-P001") from exc


# --------------------------------------------------------------------------
# YAML 부분집합 (7규칙)
# --------------------------------------------------------------------------
def _strip_comment(line: str) -> str:
    out = []
    quote = None
    prev = ""
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            prev = ch
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            prev = ch
            continue
        if ch == "#" and (prev == "" or prev in " \t"):
            break
        out.append(ch)
        prev = ch
    return "".join(out).rstrip()


def _scalar(text: str, *, source: str, line_no: int) -> Any:
    s = text.strip()
    if s == "":
        return None
    if s.startswith("&") or s.startswith("*"):
        raise PolicyError(f"YAML 앵커/별칭은 지원하지 않습니다: {s}", code="CG-P003",
                          hint=f"{source}:{line_no}")
    if s in ("|", ">") or s.startswith("|") or s.startswith(">"):
        raise PolicyError("YAML 블록 스칼라는 지원하지 않습니다", code="CG-P003",
                          hint=f"{source}:{line_no}")
    if s == "{}":
        return {}
    if s.startswith("{"):
        raise PolicyError("인라인 매핑은 지원하지 않습니다", code="CG-P003",
                          hint=f"{source}:{line_no}")
    if s.startswith("["):
        if not s.endswith("]"):
            raise PolicyError("인라인 리스트가 닫히지 않았습니다", code="CG-P003",
                              hint=f"{source}:{line_no}")
        inner = s[1:-1].strip()
        if not inner:
            return []
        items = []
        for part in inner.split(","):
            v = part.strip()
            if v.startswith("{"):
                raise PolicyError("리스트 안의 매핑은 지원하지 않습니다", code="CG-P003",
                                  hint=f"{source}:{line_no}")
            items.append(_plain(v, source, line_no))
        return items
    return _plain(s, source, line_no)


def _plain(s: str, source: str, line_no: int) -> Any:
    if len(s) >= 2 and s[0] == s[-1] and s[0] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == s[-1] and s[0] == '"':
        return s[1:-1].replace('\\"', '"')
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    try:
        return int(s, 10)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def parse_yaml_subset(text: str, *, source: str) -> dict[str, Any]:
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    rows: list[tuple[int, int, str]] = []       # (indent, line_no, content)
    for idx, line in enumerate(raw_lines, 1):
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise PolicyError("YAML 들여쓰기에 탭을 쓸 수 없습니다", code="CG-P003",
                              hint=f"{source}:{idx}")
        body = _strip_comment(line)
        if not body.strip():
            continue
        if body.strip() in ("---", "..."):
            raise PolicyError("YAML 다중 문서는 지원하지 않습니다", code="CG-P003",
                              hint=f"{source}:{idx}")
        indent = len(body) - len(body.lstrip(" "))
        if indent % 2:
            raise PolicyError("YAML 들여쓰기는 2칸 단위여야 합니다", code="CG-P003",
                              hint=f"{source}:{idx}")
        rows.append((indent, idx, body.strip()))

    pos = 0

    def parse_block(depth: int, indent: int) -> Any:
        nonlocal pos
        if depth > 4:
            raise PolicyError("YAML 깊이가 4를 넘습니다", code="CG-P003",
                              hint=f"{source}:{rows[pos][1] if pos < len(rows) else 1}")
        if pos >= len(rows):
            return {}
        if rows[pos][2].startswith("- "):
            out: list[Any] = []
            while pos < len(rows) and rows[pos][0] == indent and rows[pos][2].startswith("- "):
                item = rows[pos][2][2:].strip()
                if ":" in item and not item.startswith(("'", '"')):
                    raise PolicyError("리스트 안의 매핑은 지원하지 않습니다", code="CG-P003",
                                      hint=f"{source}:{rows[pos][1]}")
                out.append(_scalar(item, source=source, line_no=rows[pos][1]))
                pos += 1
            return out
        out_map: dict[str, Any] = {}
        while pos < len(rows) and rows[pos][0] == indent:
            _, line_no, content = rows[pos]
            if content.startswith("- "):
                break
            if ":" not in content:
                raise PolicyError("key: value 형식이 아닙니다", code="CG-P003",
                                  hint=f"{source}:{line_no}")
            key, _, rest = content.partition(":")
            key = key.strip()
            if key in out_map:
                raise PolicyError(f"중복 키: {key}", code="CG-P003",
                                  hint=f"{source}:{line_no}")
            if rest.strip() == "":
                pos += 1
                if pos < len(rows) and rows[pos][0] > indent:
                    out_map[key] = parse_block(depth + 1, rows[pos][0])
                else:
                    out_map[key] = None
                continue
            out_map[key] = _scalar(rest, source=source, line_no=line_no)
            pos += 1
        return out_map

    result = parse_block(1, rows[0][0] if rows else 0)
    if pos < len(rows):
        raise PolicyError("YAML 구조를 해석할 수 없습니다", code="CG-P003",
                          hint=f"{source}:{rows[pos][1]}")
    if not isinstance(result, dict):
        raise PolicyError("YAML 최상위는 매핑이어야 합니다", code="CG-P003",
                          hint=source)
    return result


def parse_policy_text(text: str, *, source: str = "<inline>") -> dict[str, Any]:
    stripped = text.lstrip("\ufeff \t\r\n")
    if stripped.startswith("{") or source.lower().endswith(".json"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise PolicyError(f"JSON 파싱 실패: {exc.msg}", code="CG-P002",
                              hint=f"{source}:{exc.lineno}") from exc
        if not isinstance(data, dict):
            raise PolicyError("정책 최상위는 객체여야 합니다", code="CG-P002",
                              hint=source)
        return data
    return parse_yaml_subset(text, source=source)


# --------------------------------------------------------------------------
# 병합·검증·해시
# --------------------------------------------------------------------------
def merge_policy(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """깊은 병합. 리스트는 교체한다."""
    out: dict[str, Any] = {k: (dict(v) if isinstance(v, Mapping) else v)
                           for k, v in base.items()}
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = merge_policy(out[key], value)
        else:
            out[key] = value
    return out


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, Mapping) and path not in _MAP_KEYS:
            out.update(_flatten(value, path + "."))
        else:
            out[path] = value
    return out


def _line_of(source_text: str | None, leaf: str) -> str:
    if not source_text:
        return ""
    for idx, line in enumerate(source_text.split("\n"), 1):
        if f'"{leaf}"' in line or f"{leaf}:" in line:
            return f" (줄 {idx})"
    return ""


def validate_policy(data: Mapping[str, Any], *, source: str,
                    source_text: str | None = None) -> dict[str, Any]:
    """정규화된 dict를 돌려준다. 모르는 키·타입·범위 위반은 CG-P002."""
    base = default_policy_data()
    flat = _flatten(data)
    defaults = _flatten(base)
    known = set(defaults)
    for key in flat:
        if key not in known:
            raise PolicyError(f"알 수 없는 정책 키: {key}", code="CG-P002",
                              hint=f"{source}{_line_of(source_text, key.rsplit('.', 1)[-1])}")
    merged = merge_policy(base, dict(data))
    flat = _flatten(merged)

    def fail(key: str, why: str) -> None:
        raise PolicyError(f"정책 키 {key}: {why}", code="CG-P002",
                          hint=f"{source}{_line_of(source_text, key.rsplit('.', 1)[-1])}")

    for key in known:
        value = flat.get(key)
        if key == "terms.reference_year" and value is None:
            continue
        if key in _INT_KEYS:
            if isinstance(value, bool) or not isinstance(value, int):
                fail(key, f"정수여야 합니다(현재 {value!r})")
            lo, hi = _RANGES[key]
            if not (lo <= value <= hi):
                fail(key, f"범위를 벗어났습니다({lo}~{hi}, 현재 {value})")
        elif key in _FLOAT_KEYS:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                fail(key, f"숫자여야 합니다(현재 {value!r})")
            lo, hi = _RANGES[key]
            if not (lo <= float(value) <= hi):
                fail(key, f"범위를 벗어났습니다({lo}~{hi}, 현재 {value})")
        elif key in _BOOL_KEYS:
            if not isinstance(value, bool):
                fail(key, f"불리언이어야 합니다(현재 {value!r})")
        elif key in _LIST_SLOT_KEYS:
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                fail(key, "문자열 리스트여야 합니다")
            bad = [v for v in value if v not in _SLOT_NAMES]
            if bad:
                fail(key, f"알 수 없는 슬롯: {bad}")
        elif key in _LIST_KIND_KEYS:
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                fail(key, "문자열 리스트여야 합니다")
            bad = [v for v in value if v not in _KIND_NAMES]
            if bad:
                fail(key, f"알 수 없는 토큰 종류: {bad}")
        elif key in _LIST_STR_KEYS:
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                fail(key, "문자열 리스트여야 합니다")
            if key == "evidence.ngram_kinds":
                bad = [v for v in value if v not in ("char", "syll", "word")]
                if bad:
                    fail(key, f"알 수 없는 지수: {bad}")
            if key == "severity.strict_escalate":
                bad = [v for v in value if v not in CATALOG]
                if bad:
                    fail(key, f"알 수 없는 규칙 코드: {bad}")
        elif key == "loss.warn_lost_ratio":
            if not isinstance(value, Mapping):
                fail(key, "객체여야 합니다")
            for k, v in value.items():
                if k not in _KIND_NAMES:
                    fail(key, f"알 수 없는 토큰 종류: {k}")
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    fail(key, f"{k} 값은 숫자여야 합니다")
                if not (0.0 <= float(v) <= 1.0):
                    fail(key, f"{k} 값이 범위를 벗어났습니다(0~1)")
        elif key == "severity.overrides":
            if not isinstance(value, Mapping):
                fail(key, "객체여야 합니다")
            for k, v in value.items():
                if k not in CATALOG:
                    fail(key, f"알 수 없는 규칙 코드: {k}")
                if v not in ("INFO", "WARN", "BLOCK"):
                    fail(key, f"{k} 심각도는 INFO/WARN/BLOCK이어야 합니다")
        elif key == "name":
            if not isinstance(value, str) or not (1 <= len(value) <= 64):
                fail(key, "1~64자 문자열이어야 합니다")

    if merged["privacy"]["store_source_text"] is not False:
        fail("privacy.store_source_text",
             "false만 허용합니다(원문 저장은 이 도구의 계약이 아닙니다)")
    if merged["policy_version"] != 1:
        fail("policy_version", "1만 지원합니다")
    if flat.get("evidence.unevidenced_block_ratio", 0.25) < flat.get(
            "evidence.unevidenced_warn_ratio", 0.10):
        fail("evidence.unevidenced_block_ratio", "WARN 비율보다 작을 수 없습니다")
    if flat.get("budget.warn_consecutive", 2) > flat.get("budget.max_consecutive", 3):
        fail("budget.warn_consecutive", "max_consecutive보다 클 수 없습니다")
    req = set(flat.get("slots.required", []))
    rne = set(flat.get("slots.required_non_empty", []))
    if not rne <= req:
        fail("slots.required_non_empty", "required의 부분집합이어야 합니다")
    return merged


def policy_hash(data: Mapping[str, Any]) -> str:
    import hashlib
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def coerce_scalar(text: str) -> Any:
    s = text.strip()
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none"):
        return None
    try:
        return int(s, 10)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    if len(s) >= 2 and s[0] == s[-1] and s[0] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == s[-1] and s[0] == '"':
        return s[1:-1].replace('\\"', '"')
    return s


def parse_set_override(text: str) -> tuple[str, Any]:
    if "=" not in text:
        from .models import UsageError
        raise UsageError(f"--set 은 key=value 형식이어야 합니다: {text}", code="CG-U009")
    key, _, value = text.partition("=")
    key = key.strip()
    if not key or "." not in key:
        from .models import UsageError
        raise UsageError(f"--set 키는 점 표기여야 합니다: {key}", code="CG-U009")
    return key, coerce_scalar(value)


def _apply_set(data: dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    node: Any = data
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            if part not in node and node is data:
                node[part] = {}
            elif isinstance(node.get(part), dict):
                pass
            else:
                node[part] = {}
        node = node[part]
    node[parts[-1]] = value


def policy_from_mapping(data: Mapping[str, Any], *, source: str) -> Policy:
    d = validate_policy(data, source=source)
    slots = SlotsPolicy(
        required=tuple(Slot(x) for x in d["slots"]["required"]),
        required_non_empty=tuple(Slot(x) for x in d["slots"]["required_non_empty"]),
        strict_order=bool(d["slots"]["strict_order"]),
        allow_alias_headings=bool(d["slots"]["allow_alias_headings"]),
        max_lines_per_slot=int(d["slots"]["max_lines_per_slot"]),
    )
    lim = d["limits"]
    limits = LimitsPolicy(
        max_source_bytes=int(lim["max_source_bytes"]),
        max_summary_bytes=int(lim["max_summary_bytes"]),
        max_line_chars=int(lim["max_line_chars"]),
        max_summary_lines=int(lim["max_summary_lines"]),
        max_terms_per_kind=int(lim["max_terms_per_kind"]),
        max_findings=int(lim["max_findings"]),
        max_quote_chars=int(lim["max_quote_chars"]),
        max_pairs=int(lim["max_pairs"]),
        max_protect_regex_chars=int(lim["max_protect_regex_chars"]),
        regex_budget_ms=int(lim["regex_budget_ms"]),
        max_preview_chars=int(lim["max_preview_chars"]),
        max_prohibitions=int(lim["max_prohibitions"]),
        max_prohibition_sentence_chars=int(lim["max_prohibition_sentence_chars"]),
        max_core_tokens=int(lim["max_core_tokens"]),
        max_similarity_chars=int(lim["max_similarity_chars"]),
        max_ngram_chars=int(lim["max_ngram_chars"]),
        chain_verify_tail=int(lim["chain_verify_tail"]),
        max_history_last=int(lim["max_history_last"]),
    )
    t = d["terms"]
    terms = TermsPolicy(
        kinds=tuple(TermKind(x) for x in t["kinds"]),
        reference_year=None if t["reference_year"] is None else int(t["reference_year"]),
        include_bare_numbers=bool(t["include_bare_numbers"]),
        min_number_digits=int(t["min_number_digits"]),
        path_extensions=tuple(str(x) for x in t["path_extensions"]),
        commands=tuple(str(x) for x in t["commands"]),
    )
    e = d["evidence"]
    evidence = EvidencePolicy(
        min_quote_chars=int(e["min_quote_chars"]),
        ngram_n=int(e["ngram_n"]),
        min_ngram_coverage=float(e["min_ngram_coverage"]),
        min_word_coverage=float(e["min_word_coverage"]),
        min_syllable_coverage=float(e["min_syllable_coverage"]),
        ngram_kinds=tuple(str(x) for x in e["ngram_kinds"]),
        term_min_coverage=float(e["term_min_coverage"]),
        min_identifiers=int(e["min_identifiers"]),
        unevidenced_warn_ratio=float(e["unevidenced_warn_ratio"]),
        unevidenced_block_ratio=float(e["unevidenced_block_ratio"]),
        slots_exempt_ngram=tuple(Slot(x) for x in e["slots_exempt_ngram"]),
        goal_scan_chars=int(e["goal_scan_chars"]),
        goal_min_overlap=float(e["goal_min_overlap"]),
        goal_min_tokens=int(e["goal_min_tokens"]),
        min_content_tokens=int(e["min_content_tokens"]),
        conflict_min_shared=int(e["conflict_min_shared"]),
        next_goal_similarity=float(e["next_goal_similarity"]),
    )
    lo = d["loss"]
    loss = LossPolicy(
        protect_tail_chars=int(lo["protect_tail_chars"]),
        protect_tail_ratio=float(lo["protect_tail_ratio"]),
        protect_head_chars=int(lo["protect_head_chars"]),
        protect_prohibition=bool(lo["protect_prohibition"]),
        critical_patterns=tuple(str(x) for x in lo["critical_patterns"]),
        critical_window_chars=int(lo["critical_window_chars"]),
        protect_kinds=tuple(TermKind(x) for x in lo["protect_kinds"]),
        warn_lost_ratio={str(k): float(v) for k, v in lo["warn_lost_ratio"].items()},
        block_when_protected=bool(lo["block_when_protected"]),
        max_block_terms=int(lo["max_block_terms"]),
        approx_downgrade=bool(lo["approx_downgrade"]),
    )
    p = d["prohibition"]
    prohibition = ProhibitionPolicy(
        ko_markers=tuple(str(x) for x in p["ko_markers"]),
        en_markers=tuple(str(x) for x in p["en_markers"]),
        require_constraint_slot=bool(p["require_constraint_slot"]),
        polarity_window_chars=int(p["polarity_window_chars"]),
        same_rule_jaccard=float(p["same_rule_jaccard"]),
        min_core_tokens=int(p["min_core_tokens"]),
        strict=bool(p["strict"]),
        hedge_suspicion=bool(p["hedge_suspicion"]),
        double_negation=tuple(str(x) for x in p["double_negation"]),
        hedge_markers=tuple(str(x) for x in p["hedge_markers"]),
    )
    m = d["merge"]
    merge = MergePolicy(
        min_carry_ratio=float(m["min_carry_ratio"]),
        block_carry_ratio=float(m["block_carry_ratio"]),
        min_prev_items=int(m["min_prev_items"]),
        same_item_jaccard=float(m["same_item_jaccard"]),
        similarity_ngram=int(m["similarity_ngram"]),
        similarity_threshold=float(m["similarity_threshold"]),
        short_summary_chars=int(m["short_summary_chars"]),
    )
    s = d["shape"]
    shape = ShapePolicy(max_ratio=float(s["max_ratio"]),
                        min_ratio=float(s["min_ratio"]),
                        min_source_tokens=int(s["min_source_tokens"]))
    b = d["budget"]
    budget = BudgetPolicy(
        window_tokens=int(b["window_tokens"]),
        buffer_tokens=int(b["buffer_tokens"]),
        max_consecutive=int(b["max_consecutive"]),
        warn_consecutive=int(b["warn_consecutive"]),
        max_window_fill=float(b["max_window_fill"]),
        enforce_premature=bool(b["enforce_premature"]),
    )
    tk = d["tokens"]
    tokens = TokensPolicy(ascii_chars_per_token=float(tk["ascii_chars_per_token"]),
                          nonascii_chars_per_token=float(tk["nonascii_chars_per_token"]))
    pr = d["privacy"]
    privacy = PrivacyPolicy(
        store_text=bool(pr["store_text"]),
        store_text_slots=tuple(Slot(x) for x in pr["store_text_slots"]),
        store_source_text=bool(pr["store_source_text"]),
        mask_preview=tuple(str(x) for x in pr["mask_preview"]),
    )
    overrides = {str(k): Severity(str(v)) for k, v in d["severity"]["overrides"].items()}
    return Policy(
        policy_version=int(d["policy_version"]),
        name=str(d["name"]),
        slots=slots, limits=limits, terms=terms, evidence=evidence, loss=loss,
        prohibition=prohibition, merge=merge, shape=shape, budget=budget,
        tokens=tokens, severity_overrides=overrides,
        strict_escalate=tuple(str(x) for x in d["severity"]["strict_escalate"]),
        privacy=privacy, sha256=policy_hash(d), source=source,
        default_severities={code: spec.severity for code, spec in CATALOG.items()},
        raw=d,
    )


def load_policy(path: Path | None = None, *, overrides: Sequence[str] = (),
                base: Mapping[str, Any] | None = None, strict: bool = False,
                root: Path | None = None) -> Policy:
    """`--policy` → ENV → `<root>/compaction-gate.policy.json` → 패키지 기본."""
    source_text: str | None = None
    name_source = "default"
    data: dict[str, Any]
    if base is not None:
        data = dict(base)
        name_source = "inline"
    elif path is not None:
        p = Path(os.path.expanduser(str(path)))
        if not p.is_file():
            raise PolicyError(f"정책 파일이 없습니다: {p}", code="CG-P001")
        try:
            text = p.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise PolicyError(f"정책 파일을 읽을 수 없습니다: {p}", code="CG-P001",
                              hint=str(exc)) from exc
        data = parse_policy_text(text, source=str(p))
        source_text = text
        name_source = p.stem
        if "name" not in data:
            data["name"] = p.stem
    else:
        data = default_policy_data()
    if overrides:
        data = json.loads(json.dumps(data))
        for item in overrides:
            key, value = parse_set_override(item)
            _apply_set(data, key, value)
    merged = validate_policy(data, source=name_source, source_text=source_text)
    if strict:
        pass
    return policy_from_mapping(merged, source=name_source)


# --------------------------------------------------------------------------
# 어휘·불용어 로드
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Vocabulary:
    strong_ko: frozenset[str]
    strong_en: frozenset[str]
    hedge_ko: frozenset[str]
    hedge_en: frozenset[str]
    dbl_ko: frozenset[str]
    dbl_en: frozenset[str]
    pos_ko: frozenset[str]
    pos_en: frozenset[str]


def _read_data_lines(name: str) -> list[str]:
    path = Path(__file__).resolve().parent / "data" / name
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        from .models import StoreError
        raise StoreError(f"데이터 파일을 읽을 수 없습니다: {name}", code="CG-S001",
                         hint=str(exc)) from exc
    return text.split("\n")


def load_vocabulary() -> Vocabulary:
    buckets: dict[str, dict[str, set[str]]] = {"ko": {}, "en": {}}
    for lang, fname in (("ko", "vocabulary.ko.txt"), ("en", "vocabulary.en.txt")):
        section = "strong"
        for line in _read_data_lines(fname):
            s = line.strip()
            if not s:
                continue
            if s.startswith("#"):
                tag = s.lstrip("#").strip()
                if tag.startswith("["):
                    end = tag.find("]")
                    if end > 1:
                        section = tag[1:end].strip().lower()
                continue
            buckets[lang].setdefault(section, set()).add(s.lower())
    def get(lang: str, section: str) -> frozenset[str]:
        return frozenset(buckets[lang].get(section, set()))
    return Vocabulary(
        strong_ko=get("ko", "strong"), strong_en=get("en", "strong"),
        hedge_ko=get("ko", "hedge"), hedge_en=get("en", "hedge"),
        dbl_ko=get("ko", "dbl"), dbl_en=get("en", "dbl"),
        pos_ko=get("ko", "pos"), pos_en=get("en", "pos"),
    )


def load_stopwords() -> frozenset[str]:
    words: set[str] = set()
    for line in _read_data_lines("stopwords.ko-en.txt"):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        words.update(s.lower().split())
    return frozenset(words)
