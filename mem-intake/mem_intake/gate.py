"""gate.py — 정책 로드·검증, 후보 파싱, 3문·구조·TTL·중복/대체 판정, Verdict 조립.

`ledger`를 import하지 않는다(원장 문맥은 Neighborhood로 주입된다).
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .models import (
    KINDS, LAYERS, CONFIDENCES, RANK, Decision, Family, Severity, Confidence,
    Finding, Verdict, BatchReport, Candidate, CandidateKey, NeighborRow,
    Neighborhood, Provenance, SourceText, InputError, PolicyError, UsageError,
    canonical_json, parse_ts, add_hours, days_between, compute_expires_at,
    quote_in_text, StoreError,
)
from .simhash import (
    containment, hamming64, is_subject_alias, jaccard, make_key, normalize_claim,
    normalize_subject, shingles, subject_key, word_tokens,
)

DATA_DIR = Path(__file__).resolve().parent / "data"


# ==========================================================================
# 5.1 규칙 데이터 구조
# ==========================================================================
@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str
    family: Family
    severity: Severity
    title: str
    decision: str
    field: str
    policy_keys: tuple[str, ...] = ()


CATALOG: dict[str, RuleSpec] = {spec.code: spec for spec in (
    # 구조(X)
    RuleSpec("X401", Family.X, Severity.BLOCK, "claim에 개행이 있다", "REJECT", "claim"),
    RuleSpec("X402", Family.X, Severity.BLOCK, "claim 길이가 범위를 벗어났다", "REJECT", "claim",
             ("gate.min_claim_chars", "gate.max_claim_chars")),
    RuleSpec("X403", Family.X, Severity.BLOCK, "kind에 허용되지 않는 층이다", "REJECT", "layer",
             ("layers.allowed",)),
    RuleSpec("X404", Family.X, Severity.BLOCK, "주어 문법이 틀렸다", "REJECT", "subject",
             ("gate.max_subject_chars", "gate.max_subject_segments")),
    RuleSpec("X405", Family.X, Severity.BLOCK, "TTL이 kind의 범위를 벗어났다", "REJECT", "ttl_days",
             ("ttl.default_days", "ttl.max_days")),
    RuleSpec("X406", Family.X, Severity.BLOCK, "이 kind에 허용되지 않는 신뢰도다", "REJECT",
             "confidence", ("confidence.allowed",)),
    RuleSpec("X407", Family.X, Severity.BLOCK, "대체 대상이 원장에 없다", "REJECT", "supersedes"),
    RuleSpec("X408", Family.X, Severity.BLOCK, "대체 대상의 kind가 다르다", "REJECT", "supersedes"),
    RuleSpec("X409", Family.X, Severity.BLOCK, "대체 대상이 이미 은퇴했다", "REJECT", "supersedes"),
    RuleSpec("X410", Family.X, Severity.BLOCK, "자기 자신을 대체하려 했다", "REJECT", "supersedes"),
    RuleSpec("X411", Family.X, Severity.WARN, "태그가 형식에 맞지 않아 버렸다", "ACCEPT", "tags",
             ("limits.max_tags", "limits.max_tag_chars")),
    # Q1 재조회
    RuleSpec("Q101", Family.Q1, Severity.BLOCK, "재조회 가능하다고 선언됐다", "REJECT",
             "re_readable"),
    RuleSpec("Q102", Family.Q1, Severity.BLOCK, "상태인데 재조회 가능한 주어다", "REJECT",
             "subject", ("gate.re_readable_kinds", "gate.re_readable_subjects")),
    RuleSpec("Q103", Family.Q1, Severity.WARN, "재조회 가능성을 사유와 함께 무시했다", "ACCEPT",
             "re_readable"),
    # Q2 파생
    RuleSpec("Q201", Family.Q2, Severity.BLOCK, "원문을 그대로 옮긴 것을 파생으로 우겼다",
             "REJECT", "claim", ("gate.copy_ratio",)),
    RuleSpec("Q202", Family.Q2, Severity.WARN, "L0인데 파생 문장이다", "ACCEPT", "layer",
             ("gate.copy_ratio",)),
    RuleSpec("Q203", Family.Q2, Severity.INFO, "복사 판정을 할 수 없다", "INFO", "source.quote"),
    # Q3 출처
    RuleSpec("Q301", Family.Q3, Severity.BLOCK, "출처가 없다", "REJECT", "source.path",
             ("gate.require_quote_kinds",)),
    RuleSpec("Q302", Family.Q3, Severity.BLOCK, "인용이 원문에 없다", "REJECT", "source.quote"),
    RuleSpec("Q303", Family.Q3, Severity.BLOCK, "원문을 읽을 수 없다", "REJECT", "source.path"),
    RuleSpec("Q304", Family.Q3, Severity.BLOCK, "선언한 원문 해시가 다르다", "REJECT",
             "source.sha256"),
    RuleSpec("Q305", Family.Q3, Severity.BLOCK, "이 kind에 허용되지 않는 신뢰도다", "REJECT",
             "confidence", ("gate.verified_kinds",)),
    RuleSpec("Q306", Family.Q3, Severity.BLOCK, "검증일이 미래다", "REJECT", "verified_at",
             ("gate.future_tolerance_hours",)),
    RuleSpec("Q307", Family.Q3, Severity.WARN, "검증일이 오래됐다", "ACCEPT", "verified_at",
             ("gate.verified_max_age_days", "ttl.stale_cap_days")),
    # TTL
    RuleSpec("T601", Family.T, Severity.BLOCK, "TTL 0일은 즉시 만료된다", "REJECT", "ttl_days"),
    RuleSpec("T602", Family.T, Severity.WARN, "TTL이 없는 kind에 TTL을 줬다", "ACCEPT",
             "ttl_days", ("ttl.none_kinds",)),
    RuleSpec("T603", Family.T, Severity.WARN, "state TTL을 1일로 잘랐다", "ACCEPT", "ttl_days",
             ("ttl.max_days.state", "ttl.clamp_state")),
    RuleSpec("T604", Family.T, Severity.WARN, "추론 사실 TTL을 상한으로 잘랐다", "ACCEPT",
             "ttl_days", ("ttl.inferred_max_days",)),
    # 중복·대체
    RuleSpec("C501", Family.C, Severity.BLOCK, "같은 슬롯에 다른 사실이 살아 있다", "REJECT",
             "subject", ("gate.conflict_mode",)),
    RuleSpec("C502", Family.C, Severity.WARN, "옛 사실을 대체했다", "SUPERSEDE", "subject"),
    RuleSpec("C503", Family.C, Severity.INFO, "같은 사실이 이미 있다", "DUPLICATE", "claim"),
    RuleSpec("C504", Family.C, Severity.WARN, "표현만 다른 같은 사실이 있다", "DUPLICATE",
             "claim", ("sim.max_hamming", "sim.min_word_jaccard")),
    RuleSpec("C505", Family.C, Severity.WARN, "같은 claim이 다른 주어에 있다", "DUPLICATE",
             "subject"),
    RuleSpec("C506", Family.C, Severity.WARN, "주어가 표류한 것 같다", "ACCEPT", "subject",
             ("gate.subject_alias_mode", "gate.subject_alias_min_jaccard")),
    RuleSpec("C507", Family.C, Severity.BLOCK, "규칙은 명시적 대체 없이 밀어낼 수 없다",
             "REJECT", "subject", ("gate.rule_conflict_mode",)),
    RuleSpec("C508", Family.C, Severity.WARN, "같은 슬롯에 함께 두었다", "ACCEPT", "subject"),
    RuleSpec("C509", Family.C, Severity.WARN, "표현이 비슷한 다른 사실이 있다", "ACCEPT",
             "claim", ("sim.max_hamming",)),
    RuleSpec("C510", Family.C, Severity.BLOCK, "더 최신 사실을 낡은 claim으로 덮으려 했다",
             "REJECT", "verified_at"),
    # 품질 경고(W)
    RuleSpec("W801", Family.X, Severity.WARN, "claim이 질문이다", "ACCEPT", "claim"),
    RuleSpec("W802", Family.X, Severity.WARN, "검증일을 주지 않아 지금으로 잡았다", "ACCEPT",
             "verified_at"),
    RuleSpec("W803", Family.X, Severity.WARN, "지시문 형태의 claim이다", "ACCEPT", "claim"),
    RuleSpec("W804", Family.X, Severity.WARN, "주어가 한 마디다", "ACCEPT", "subject"),
    RuleSpec("W805", Family.X, Severity.WARN, "사실인데 변하는 값처럼 읽힌다", "ACCEPT", "kind"),
    RuleSpec("W806", Family.X, Severity.WARN, "추론으로 만든 기억이다", "ACCEPT", "confidence"),
    RuleSpec("W807", Family.X, Severity.WARN, "미확인 항목이 있는데 verified다", "ACCEPT",
             "unknowns"),
)}

PROTECTED_OVERRIDE_PREFIXES = ("X4", "Q3", "I9")

TOTAL_CODES = 45


# ==========================================================================
# 3.6 정책 스키마
# ==========================================================================
def _default_policy_dict() -> dict[str, Any]:
    path = DATA_DIR / "policy.default.json"
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError) as exc:      # pragma: no cover - 손상 데이터
            raise PolicyError("MI-P001", f"기본 정책을 읽을 수 없습니다: {exc}") from exc
    return _EMBEDDED_DEFAULT()


_EMBEDDED_DEFAULT_CACHE: dict[str, Any] | None = None


def _EMBEDDED_DEFAULT() -> dict[str, Any]:        # pragma: no cover - 폴백
    global _EMBEDDED_DEFAULT_CACHE
    if _EMBEDDED_DEFAULT_CACHE is None:
        raise PolicyError("MI-P001", "기본 정책 파일이 없습니다(data/policy.default.json)")
    return json.loads(json.dumps(_EMBEDDED_DEFAULT_CACHE))


class _Int(int):
    pass


_SCHEMA: dict[str, Any] = {
    "meta": {"policy_version": _Int, "name": str},
    "layers": {"allowed": dict, "default": dict},
    "gate": {
        "re_readable_kinds": list, "re_readable_subjects": list,
        "require_quote_kinds": list, "verified_kinds": list,
        "copy_ratio": float, "min_quote_chars": _Int, "max_quote_chars": _Int,
        "min_claim_chars": _Int, "max_claim_chars": _Int,
        "max_subject_chars": _Int, "max_subject_segments": _Int,
        "verified_max_age_days": _Int, "future_tolerance_hours": _Int,
        "conflict_mode": str, "rule_conflict_mode": str,
        "subject_alias_mode": str, "subject_alias_min_jaccard": float,
        "allow_coexist": bool,
    },
    "confidence": {"allowed": dict},
    "ttl": {
        "default_days": dict, "max_days": dict, "none_kinds": list,
        "clamp_state": bool, "inferred_max_days": dict, "stale_cap_days": _Int,
    },
    "sim": {
        "algo": str, "shingle": _Int, "bits": _Int, "max_hamming": _Int,
        "min_shingles": _Int, "min_claim_chars": _Int, "neighbors_k": _Int,
        "min_word_jaccard": float,
    },
    "dedupe": {"exact_claim_check": bool, "near_check": bool,
               "cross_subject_claim": str},
    "drift": {
        "changed_severity": str, "quote_gone_severity": str, "missing_severity": str,
        "unreadable_severity": str, "no_sha_severity": str,
        "max_file_bytes": _Int, "max_facts": _Int, "max_quote_scan_lines": _Int,
    },
    "gc": {
        "retire_grace_days": _Int, "promote_min_writes": _Int,
        "promote_min_sources": _Int, "promote_ttl_multiplier": _Int,
        "demote_ttl_days": _Int, "expiring_window_days": _Int,
    },
    "export": {
        "for": str, "kinds": list, "min_layer": str, "include_state": bool,
        "with_detail": bool, "rule_source": str, "max_records": _Int,
    },
    "limits": {
        "max_batch": _Int, "max_json_bytes": _Int, "max_line_chars": _Int,
        "max_tags": _Int, "max_tag_chars": _Int, "max_findings": _Int,
        "max_audit_per_batch": _Int, "chain_verify_tail": _Int,
        "max_history_last": _Int, "max_fixlist_records": _Int,
        "max_preview_chars": _Int, "regex_budget_ms": _Int,
    },
    "privacy": {"store_quote": bool, "store_raw_json": bool, "mask_preview": list},
    "vocabulary": {"re_readable": str, "injection_hints": str, "stopwords": str},
    "time": {"local_offset_minutes": _Int},
    "severity_overrides": dict,
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _type_ok(value: Any, want: Any) -> bool:
    if want is _Int:
        return _is_int(value)
    if want is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if want is bool:
        return isinstance(value, bool)
    if want is int:                                     # pragma: no cover
        return _is_int(value)
    if want is dict:
        return isinstance(value, dict)
    if want is list:
        return isinstance(value, list)
    if want is str:
        return isinstance(value, str)
    return isinstance(value, want)


def _validate_node(data: Any, schema: Any, path: str) -> None:
    if not isinstance(data, dict):
        raise PolicyError("MI-P002", f"정책 '{path}'가 객체가 아닙니다")
    for key, value in data.items():
        if key not in schema:
            raise PolicyError("MI-P002", f"정책에 모르는 키가 있습니다: '{path}.{key}'")
        sub = schema[key]
        if isinstance(sub, dict):
            _validate_node(value, sub, f"{path}.{key}")
        elif not _type_ok(value, sub):
            raise PolicyError("MI-P002",
                              f"정책 '{path}.{key}'의 타입이 맞지 않습니다: {type(value).__name__}")
    for key in schema:
        if key not in data:
            raise PolicyError("MI-P002", f"정책 키가 빠졌습니다: '{path}.{key}'")


@dataclass(frozen=True, slots=True)
class GatePolicy:
    re_readable_kinds: tuple[str, ...]
    re_readable_subjects: tuple[str, ...]
    require_quote_kinds: tuple[str, ...]
    verified_kinds: tuple[str, ...]
    copy_ratio: float
    min_quote_chars: int
    max_quote_chars: int
    min_claim_chars: int
    max_claim_chars: int
    max_subject_chars: int
    max_subject_segments: int
    verified_max_age_days: int
    future_tolerance_hours: int
    conflict_mode: str
    rule_conflict_mode: str
    subject_alias_mode: str
    subject_alias_min_jaccard: float
    allow_coexist: bool


@dataclass(frozen=True, slots=True)
class TtlPolicy:
    default_days: Mapping[str, int]
    max_days: Mapping[str, int]
    none_kinds: tuple[str, ...]
    clamp_state: bool
    inferred_max_days: Mapping[str, int]
    stale_cap_days: int


@dataclass(frozen=True, slots=True)
class SimPolicy:
    algo: str
    shingle: int
    bits: int
    max_hamming: int
    min_shingles: int
    min_claim_chars: int
    neighbors_k: int
    min_word_jaccard: float


@dataclass(frozen=True, slots=True)
class DedupePolicy:
    exact_claim_check: bool
    near_check: bool
    cross_subject_claim: str


@dataclass(frozen=True, slots=True)
class DriftPolicy:
    changed_severity: str
    quote_gone_severity: str
    missing_severity: str
    unreadable_severity: str
    no_sha_severity: str
    max_file_bytes: int
    max_facts: int
    max_quote_scan_lines: int


@dataclass(frozen=True, slots=True)
class GcPolicy:
    retire_grace_days: int
    promote_min_writes: int
    promote_min_sources: int
    promote_ttl_multiplier: int
    demote_ttl_days: int
    expiring_window_days: int


@dataclass(frozen=True, slots=True)
class ExportPolicy:
    for_: str
    kinds: tuple[str, ...]
    min_layer: str
    include_state: bool
    with_detail: bool
    rule_source: str
    max_records: int


@dataclass(frozen=True, slots=True)
class LimitsPolicy:
    max_batch: int
    max_json_bytes: int
    max_line_chars: int
    max_tags: int
    max_tag_chars: int
    max_findings: int
    max_audit_per_batch: int
    chain_verify_tail: int
    max_history_last: int
    max_fixlist_records: int
    max_preview_chars: int
    regex_budget_ms: int


@dataclass(frozen=True, slots=True)
class PrivacyPolicy:
    store_quote: bool
    store_raw_json: bool
    mask_preview: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TimePolicy:
    local_offset_minutes: int


@dataclass(frozen=True, slots=True)
class LayersPolicy:
    allowed: Mapping[str, tuple[str, ...]]
    default: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Policy:
    policy_version: int
    name: str
    gate: GatePolicy
    ttl: TtlPolicy
    sim: SimPolicy
    dedupe: DedupePolicy
    drift: DriftPolicy
    gc: GcPolicy
    export: ExportPolicy
    limits: LimitsPolicy
    privacy: PrivacyPolicy
    time: TimePolicy
    layers: LayersPolicy
    severity_overrides: Mapping[str, str]
    sha256: str
    source: str
    raw: Mapping[str, Any]
    injection_hints: tuple[str, ...] = ()
    stopwords: tuple[str, ...] = ()

    def severity(self, code: str, default: Severity) -> Severity:
        value = self.severity_overrides.get(code)
        return Severity(value) if value else default

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "sha256": self.sha256, "source": self.source,
                "policy_version": self.policy_version}


_YAML_POLICY_CACHE: dict[str, Any] = {}


def _load_vocab(rel: str) -> tuple[str, ...]:
    key = str(rel)
    if key in _YAML_POLICY_CACHE:
        return _YAML_POLICY_CACHE[key]
    clean = str(rel)
    if clean.startswith("data/"):
        clean = clean[len("data/"):]
    path = DATA_DIR / clean
    out: list[str] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                out.append(s)
    except OSError:
        out = []
    _YAML_POLICY_CACHE[key] = tuple(out)
    return tuple(out)


def policy_hash(data: Mapping[str, Any]) -> str:
    import hashlib
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def _deep_merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {k: (json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v)
                           for k, v in base.items()}
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = json.loads(json.dumps(value)) if isinstance(value, (dict, list)) else value
    return out


def coerce_scalar(text: str) -> Any:
    s = text.strip()
    if not s:
        return ""
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"[-+]?\d+", s):
        try:
            return int(s)
        except ValueError:                      # pragma: no cover
            return s
    if re.fullmatch(r"[-+]?\d*\.\d+", s):
        try:
            return float(s)
        except ValueError:                      # pragma: no cover
            return s
    return s


def _strip_comment(line: str) -> str:
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_inline_list(text: str) -> list[str]:
    inner = text.strip()[1:-1]
    items: list[str] = []
    buf = ""
    quote = None
    for ch in inner:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf += ch
            continue
        if ch == ",":
            items.append(buf.strip())
            buf = ""
            continue
        buf += ch
    if buf.strip():
        items.append(buf.strip())
    return [i for i in items if i != ""]


def parse_yaml_subset(text: str, *, source: str = "inline") -> dict[str, Any]:
    """YAML 부분집합 7규칙. 위반은 MI-P003(줄 번호)."""
    rows: list[tuple[int, str, int]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw.replace("\t", "\u0000"))
        if "\u0000" in line:
            raise PolicyError("MI-P003", f"{source}:{lineno} 탭 들여쓰기는 지원하지 않습니다")
        if not line.strip():
            continue
        if line.strip() in ("---", "..."):
            raise PolicyError("MI-P003", f"{source}:{lineno} 다중 문서는 지원하지 않습니다")
        if line.lstrip().startswith("&") or line.lstrip().startswith("*"):
            raise PolicyError("MI-P003", f"{source}:{lineno} 앵커/별칭은 지원하지 않습니다")
        body = line.lstrip(" ")
        indent = len(line) - len(body)
        if indent % 2:
            raise PolicyError("MI-P003", f"{source}:{lineno} 들여쓰기는 2칸 단위입니다")
        rows.append((indent, body.rstrip(), lineno))

    pos = [0]

    def parse_block(indent: int, depth: int) -> Any:
        if depth > 4:
            lineno = rows[pos[0]][2] if pos[0] < len(rows) else 0
            raise PolicyError("MI-P003", f"{source}:{lineno} 깊이가 4를 넘습니다")
        is_list = rows[pos[0]][1].startswith("- ") or rows[pos[0]][1] == "-"
        result: Any = [] if is_list else {}
        while pos[0] < len(rows):
            ind, body, lineno = rows[pos[0]]
            if ind < indent:
                break
            if ind > indent:
                raise PolicyError("MI-P003", f"{source}:{lineno} 들여쓰기가 어긋났습니다")
            if is_list:
                if not (body.startswith("- ") or body == "-"):
                    raise PolicyError("MI-P003", f"{source}:{lineno} 리스트 안에 매핑은 지원하지 않습니다")
                item = body[2:].strip() if body != "-" else ""
                pos[0] += 1
                if item == "":
                    if pos[0] < len(rows) and rows[pos[0]][0] > indent:
                        raise PolicyError("MI-P003",
                                          f"{source}:{lineno} 리스트 안의 매핑은 지원하지 않습니다")
                    result.append(None)
                elif ":" in item and not item.startswith(("'", '"')):
                    raise PolicyError("MI-P003", f"{source}:{lineno} 리스트 안에 매핑은 지원하지 않습니다")
                else:
                    result.append(coerce_scalar(item))
                continue
            if body.startswith("- "):
                raise PolicyError("MI-P003", f"{source}:{lineno} 매핑/리스트가 섞였습니다")
            if ":" not in body:
                raise PolicyError("MI-P003", f"{source}:{lineno} 'key: value' 형식이 아닙니다")
            key, _, rest = body.partition(":")
            key = key.strip()
            if not key:
                raise PolicyError("MI-P003", f"{source}:{lineno} 빈 키입니다")
            if key in result:
                raise PolicyError("MI-P003", f"{source}:{lineno} 중복 키입니다: {key}")
            rest = rest.strip()
            pos[0] += 1
            if rest == "":
                if pos[0] < len(rows) and rows[pos[0]][0] > indent:
                    result[key] = parse_block(rows[pos[0]][0], depth + 1)
                else:
                    result[key] = None
            elif rest.startswith("|") or rest.startswith(">"):
                raise PolicyError("MI-P003", f"{source}:{lineno} 블록 스칼라는 지원하지 않습니다")
            elif rest.startswith("[") and rest.endswith("]"):
                result[key] = [coerce_scalar(i) for i in _split_inline_list(rest)]
            elif rest.startswith("{"):
                raise PolicyError("MI-P003", f"{source}:{lineno} 인라인 매핑은 지원하지 않습니다")
            else:
                result[key] = coerce_scalar(rest)
        return result

    if not rows:
        return {}
    out = parse_block(rows[0][0], 1)
    if pos[0] != len(rows):
        raise PolicyError("MI-P003", f"{source}:{rows[pos[0]][2]} 해석하지 못한 줄이 있습니다")
    if not isinstance(out, dict):
        raise PolicyError("MI-P003", f"{source} 최상위가 매핑이 아닙니다")
    return out


def _check_layer_names(value: Any, path: str, *, single: bool = False) -> None:
    if single:
        if value not in LAYERS:
            raise PolicyError("MI-P002", f"'{path}'에 모르는 layer가 있습니다: {value}")
        return
    for item in value:
        if item not in LAYERS:
            raise PolicyError("MI-P002", f"'{path}'에 모르는 layer가 있습니다: {item}")


def validate_policy(data: Mapping[str, Any], *, source: str) -> Policy:
    _validate_node(data, _SCHEMA, "")
    d = data
    try:
        for k, v in d["layers"]["allowed"].items():
            if k not in KINDS:
                raise PolicyError("MI-P002", f"layers.allowed에 모르는 kind: {k}")
            _check_layer_names(v, f"layers.allowed.{k}")
        for k, v in d["layers"]["default"].items():
            if k not in KINDS:
                raise PolicyError("MI-P002", f"layers.default에 모르는 kind: {k}")
            _check_layer_names(v, f"layers.default.{k}", single=True)
        for k, v in d["confidence"]["allowed"].items():
            if k not in KINDS:
                raise PolicyError("MI-P002", f"confidence.allowed에 모르는 kind: {k}")
            for item in v:
                if item not in CONFIDENCES:
                    raise PolicyError("MI-P002",
                                      f"confidence.allowed.{k}에 모르는 값: {item}")
        for group in ("re_readable_kinds", "require_quote_kinds", "verified_kinds"):
            for item in d["gate"][group]:
                if item not in KINDS:
                    raise PolicyError("MI-P002", f"gate.{group}에 모르는 kind: {item}")
        for item in d["ttl"]["none_kinds"]:
            if item not in KINDS:
                raise PolicyError("MI-P002", f"ttl.none_kinds에 모르는 kind: {item}")
        for group in ("default_days", "max_days", "inferred_max_days"):
            for k in d["ttl"][group]:
                if k not in KINDS and k != "fact_l0":
                    raise PolicyError("MI-P002", f"ttl.{group}에 모르는 kind: {k}")
        if d["gate"]["conflict_mode"] not in ("supersede", "reject", "coexist"):
            raise PolicyError("MI-P002", "gate.conflict_mode 값이 올바르지 않습니다")
        if d["gate"]["rule_conflict_mode"] not in ("supersede", "reject"):
            raise PolicyError("MI-P002", "gate.rule_conflict_mode 값이 올바르지 않습니다")
        if d["gate"]["subject_alias_mode"] not in ("warn", "supersede"):
            raise PolicyError("MI-P002", "gate.subject_alias_mode 값이 올바르지 않습니다")
        if d["dedupe"]["cross_subject_claim"] not in ("duplicate", "allow"):
            raise PolicyError("MI-P002", "dedupe.cross_subject_claim 값이 올바르지 않습니다")
        if d["export"]["for"] != "bridge-mem":
            raise PolicyError("MI-P002", "export.for은 'bridge-mem'만 지원합니다")
        for item in d["export"]["kinds"]:
            if item not in KINDS:
                raise PolicyError("MI-P002", f"export.kinds에 모르는 kind: {item}")
        if d["export"]["min_layer"] not in LAYERS:
            raise PolicyError("MI-P002", "export.min_layer 값이 올바르지 않습니다")
        if d["sim"]["algo"] != "char":
            raise PolicyError("MI-P002", "sim.algo는 v1에서 'char'만 지원합니다")
        if int(d["sim"]["bits"]) != 64:
            raise PolicyError("MI-P002", "sim.bits는 64만 지원합니다")
        if not 3 <= int(d["sim"]["shingle"]) <= 8:
            raise PolicyError("MI-P002", "sim.shingle은 3~8입니다")
        if not 1 <= int(d["limits"]["chain_verify_tail"]) <= 10000:
            raise PolicyError("MI-P002", "limits.chain_verify_tail은 1~10000입니다")
        if int(d["drift"]["max_quote_scan_lines"]) < 1:
            raise PolicyError("MI-P002", "drift.max_quote_scan_lines는 1 이상입니다")
        if not 0.0 <= float(d["gate"]["copy_ratio"]) <= 1.0:
            raise PolicyError("MI-P002", "gate.copy_ratio는 0~1입니다")
        for code, sev in d["severity_overrides"].items():
            if code not in CATALOG:
                raise PolicyError("MI-P002", f"severity_overrides에 모르는 코드: {code}")
            if code.startswith(PROTECTED_OVERRIDE_PREFIXES):
                raise PolicyError("MI-P002", f"'{code}'의 심각도는 덮을 수 없습니다")
            if sev not in ("INFO", "WARN", "BLOCK"):
                raise PolicyError("MI-P002", f"severity_overrides['{code}'] 값이 올바르지 않습니다")
    except KeyError as exc:                        # pragma: no cover - _validate_node가 먼저 잡는다
        raise PolicyError("MI-P002", f"정책 키가 빠졌습니다: {exc}") from exc

    gate = GatePolicy(
        re_readable_kinds=tuple(d["gate"]["re_readable_kinds"]),
        re_readable_subjects=tuple(d["gate"]["re_readable_subjects"]),
        require_quote_kinds=tuple(d["gate"]["require_quote_kinds"]),
        verified_kinds=tuple(d["gate"]["verified_kinds"]),
        copy_ratio=float(d["gate"]["copy_ratio"]),
        min_quote_chars=int(d["gate"]["min_quote_chars"]),
        max_quote_chars=int(d["gate"]["max_quote_chars"]),
        min_claim_chars=int(d["gate"]["min_claim_chars"]),
        max_claim_chars=int(d["gate"]["max_claim_chars"]),
        max_subject_chars=int(d["gate"]["max_subject_chars"]),
        max_subject_segments=int(d["gate"]["max_subject_segments"]),
        verified_max_age_days=int(d["gate"]["verified_max_age_days"]),
        future_tolerance_hours=int(d["gate"]["future_tolerance_hours"]),
        conflict_mode=str(d["gate"]["conflict_mode"]),
        rule_conflict_mode=str(d["gate"]["rule_conflict_mode"]),
        subject_alias_mode=str(d["gate"]["subject_alias_mode"]),
        subject_alias_min_jaccard=float(d["gate"]["subject_alias_min_jaccard"]),
        allow_coexist=bool(d["gate"]["allow_coexist"]),
    )
    ttl = TtlPolicy(
        default_days={k: int(v) for k, v in d["ttl"]["default_days"].items()},
        max_days={k: int(v) for k, v in d["ttl"]["max_days"].items()},
        none_kinds=tuple(d["ttl"]["none_kinds"]),
        clamp_state=bool(d["ttl"]["clamp_state"]),
        inferred_max_days={k: int(v) for k, v in d["ttl"]["inferred_max_days"].items()},
        stale_cap_days=int(d["ttl"]["stale_cap_days"]),
    )
    sim = SimPolicy(
        algo=str(d["sim"]["algo"]), shingle=int(d["sim"]["shingle"]),
        bits=int(d["sim"]["bits"]), max_hamming=int(d["sim"]["max_hamming"]),
        min_shingles=int(d["sim"]["min_shingles"]),
        min_claim_chars=int(d["sim"]["min_claim_chars"]),
        neighbors_k=int(d["sim"]["neighbors_k"]),
        min_word_jaccard=float(d["sim"]["min_word_jaccard"]),
    )
    dedupe = DedupePolicy(
        exact_claim_check=bool(d["dedupe"]["exact_claim_check"]),
        near_check=bool(d["dedupe"]["near_check"]),
        cross_subject_claim=str(d["dedupe"]["cross_subject_claim"]),
    )
    drift = DriftPolicy(
        changed_severity=str(d["drift"]["changed_severity"]),
        quote_gone_severity=str(d["drift"]["quote_gone_severity"]),
        missing_severity=str(d["drift"]["missing_severity"]),
        unreadable_severity=str(d["drift"]["unreadable_severity"]),
        no_sha_severity=str(d["drift"]["no_sha_severity"]),
        max_file_bytes=int(d["drift"]["max_file_bytes"]),
        max_facts=int(d["drift"]["max_facts"]),
        max_quote_scan_lines=int(d["drift"]["max_quote_scan_lines"]),
    )
    gc = GcPolicy(
        retire_grace_days=int(d["gc"]["retire_grace_days"]),
        promote_min_writes=int(d["gc"]["promote_min_writes"]),
        promote_min_sources=int(d["gc"]["promote_min_sources"]),
        promote_ttl_multiplier=int(d["gc"]["promote_ttl_multiplier"]),
        demote_ttl_days=int(d["gc"]["demote_ttl_days"]),
        expiring_window_days=int(d["gc"]["expiring_window_days"]),
    )
    export = ExportPolicy(
        for_=str(d["export"]["for"]), kinds=tuple(d["export"]["kinds"]),
        min_layer=str(d["export"]["min_layer"]),
        include_state=bool(d["export"]["include_state"]),
        with_detail=bool(d["export"]["with_detail"]),
        rule_source=str(d["export"]["rule_source"]),
        max_records=int(d["export"]["max_records"]),
    )
    limits = LimitsPolicy(
        max_batch=int(d["limits"]["max_batch"]),
        max_json_bytes=int(d["limits"]["max_json_bytes"]),
        max_line_chars=int(d["limits"]["max_line_chars"]),
        max_tags=int(d["limits"]["max_tags"]),
        max_tag_chars=int(d["limits"]["max_tag_chars"]),
        max_findings=int(d["limits"]["max_findings"]),
        max_audit_per_batch=int(d["limits"]["max_audit_per_batch"]),
        chain_verify_tail=int(d["limits"]["chain_verify_tail"]),
        max_history_last=int(d["limits"]["max_history_last"]),
        max_fixlist_records=int(d["limits"]["max_fixlist_records"]),
        max_preview_chars=int(d["limits"]["max_preview_chars"]),
        regex_budget_ms=int(d["limits"]["regex_budget_ms"]),
    )
    privacy = PrivacyPolicy(
        store_quote=bool(d["privacy"]["store_quote"]),
        store_raw_json=bool(d["privacy"]["store_raw_json"]),
        mask_preview=tuple(d["privacy"]["mask_preview"]),
    )
    time_p = TimePolicy(local_offset_minutes=int(d["time"]["local_offset_minutes"]))
    layers = LayersPolicy(
        allowed={k: tuple(v) for k, v in d["layers"]["allowed"].items()},
        default={k: str(v) for k, v in d["layers"]["default"].items()},
    )
    vocab = d.get("vocabulary", {})
    return Policy(
        policy_version=int(d["meta"]["policy_version"]),
        name=str(d["meta"]["name"]),
        gate=gate, ttl=ttl, sim=sim, dedupe=dedupe, drift=drift, gc=gc,
        export=export, limits=limits, privacy=privacy, time=time_p, layers=layers,
        severity_overrides={k: str(v) for k, v in d["severity_overrides"].items()},
        sha256=policy_hash(data), source=source, raw=dict(d),
        injection_hints=_load_vocab(str(vocab.get("injection_hints", "injection-hints.txt"))),
        stopwords=_load_vocab(str(vocab.get("stopwords", "stopwords.ko-en.txt"))),
    )


def _apply_sets(data: dict[str, Any], set_items: Sequence[str]) -> dict[str, Any]:
    out = data
    for item in set_items:
        if "=" not in item:
            raise UsageError("MI-U004", f"--set 형식이 아닙니다: {item!r}",
                             hint="key.path=value 형식으로 주세요")
        key, _, raw = item.partition("=")
        key = key.strip()
        if not key:
            raise UsageError("MI-U004", "--set의 키가 비었습니다")
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            value = coerce_scalar(raw)
        cur: Any = out
        parts = key.split(".")
        for part in parts[:-1]:
            if not isinstance(cur, dict) or part not in cur:
                raise PolicyError("MI-P002", f"--set에 모르는 정책 키: '{key}'")
            cur = cur[part]
        if not isinstance(cur, dict) or parts[-1] not in cur:
            raise PolicyError("MI-P002", f"--set에 모르는 정책 키: '{key}'")
        cur[parts[-1]] = value
    return out


def load_policy(*, path: Path | None, root: Path, set_items: Sequence[str] = ()) -> Policy:
    """우선순위: --policy → MEM_INTAKE_POLICY → <root>/mem-intake.policy.json → 패키지 기본."""
    base = _default_policy_dict()
    source = "default"
    cfg: Path | None = None
    if path is not None:
        cfg = Path(path).expanduser()
    else:
        env = os.environ.get("MEM_INTAKE_POLICY")
        if env:
            cfg = Path(env).expanduser()
        else:
            cand = Path(root or Path.cwd()) / "mem-intake.policy.json"
            if cand.exists():
                cfg = cand
    data = base
    if cfg is not None:
        try:
            text = cfg.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise PolicyError("MI-P001", f"정책 파일을 읽을 수 없습니다: {cfg.name}",
                              hint=str(exc)) from exc
        try:
            if cfg.suffix.lower() in (".yaml", ".yml") or \
                    not text.lstrip().startswith("{"):
                over = parse_yaml_subset(text, source=cfg.name)
            else:
                over = json.loads(text)
        except PolicyError:
            raise
        except RecursionError as exc:
            raise PolicyError("MI-P001", f"정책 JSON 중첩이 너무 깊습니다: {cfg.name}") from exc
        except ValueError as exc:
            raise PolicyError("MI-P001", f"정책 파일을 파싱할 수 없습니다: {cfg.name}",
                              hint=str(exc)) from exc
        if not isinstance(over, dict):
            raise PolicyError("MI-P001", f"정책 파일의 최상위가 객체가 아닙니다: {cfg.name}")
        data = _deep_merge(base, over)
        source = cfg.stem or "inline"
    data = _apply_sets(data, set_items)
    return validate_policy(data, source=source)


# ==========================================================================
# C.4 후보 파싱
# ==========================================================================
ALLOWED_KEYS = ("subject", "claim", "kind", "layer", "confidence", "verified_at",
                "ttl_days", "source", "supersedes", "tags", "re_readable",
                "unknowns", "note", "seq")
SOURCE_KEYS = ("path", "quote", "line", "sha256")
ALLOWED_KEY_HINT = ("subject·claim·kind·layer·confidence·verified_at·ttl_days·"
                    "source·supersedes·tags·re_readable·unknowns·note")
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def validate_keys(obj: Mapping[str, Any], *, line: int | None = None) -> None:
    where = f"후보 {line}번째 줄에" if line else "후보에"
    for key in obj:
        if key not in ALLOWED_KEYS:
            raise InputError("MI-V003", f"{where} 모르는 키가 있습니다: {key!r}",
                             hint="허용 키: " + ALLOWED_KEY_HINT, detail={"line": line})


def _as_int(value: Any, name: str) -> int:
    if not _is_int(value):
        raise InputError("MI-V004", f"'{name}'는 정수여야 합니다")
    return int(value)


def _as_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise InputError("MI-V004", f"'{name}'는 문자열이어야 합니다")
    return value


def _clean_tags(tags: Sequence[str]) -> tuple[tuple[str, ...], int]:
    """유효 태그만 돌려준다 + 버린 개수."""
    out: list[str] = []
    dropped = 0
    for t in tags:
        s = str(t).strip()
        if not s:
            dropped += 1
            continue
        out.append(s)
    return tuple(out), dropped


def clean_tags(c: Candidate, policy: Policy) -> tuple[tuple[str, ...], int]:
    kept: list[str] = []
    dropped = 0
    for raw in c.tags:
        tag = str(raw).strip()
        if not tag:
            dropped += 1
            continue
        if len(tag) > policy.limits.max_tag_chars:
            dropped += 1
            continue
        if len(kept) >= policy.limits.max_tags:
            dropped += 1
            continue
        kept.append(tag)
    return tuple(kept), dropped


def parse_candidate(obj: Mapping[str, Any], *, seq: int, now: str,
                    policy: Policy) -> Candidate:
    if not isinstance(obj, Mapping):
        raise InputError("MI-V004", f"후보 {seq}번이 객체가 아닙니다")
    validate_keys(obj, line=seq)
    for key in ("subject", "claim", "kind"):
        if key not in obj:
            raise InputError("MI-V004", f"후보 {seq}번에 필수 키가 없습니다: {key}")
    subject = normalize_subject(_as_str(obj["subject"], "subject"))
    claim_raw = unicodedata.normalize("NFKC", _as_str(obj["claim"], "claim")).strip()
    kind = _as_str(obj["kind"], "kind")
    if kind not in KINDS:
        raise InputError("MI-V004", f"kind 값이 올바르지 않습니다: {kind!r}",
                         hint="rule·plan·trap·preference·fact·state")
    if kind not in policy.layers.default:
        raise InputError("MI-V004", f"kind '{kind}'의 기본 층이 정책에 없습니다")
    layer = _as_str(obj["layer"], "layer") if "layer" in obj else policy.layers.default[kind]
    if layer not in LAYERS:
        raise InputError("MI-V004", f"layer 값이 올바르지 않습니다: {layer!r}")
    conf_raw = obj.get("confidence")
    provenance: Provenance | None = None
    src = obj.get("source")
    if src is not None:
        if not isinstance(src, Mapping):
            raise InputError("MI-V004", "'source'는 객체여야 합니다")
        for key in src:
            if key not in SOURCE_KEYS:
                raise InputError("MI-V003", f"source에 모르는 키가 있습니다: {key!r}",
                                 hint="허용 키: path·quote·line·sha256",
                                 detail={"line": seq})
        if "path" not in src:
            raise InputError("MI-V004", "source.path가 없습니다")
        spath = _as_str(src["path"], "source.path").strip().replace("\\", "/")
        spath = unicodedata.normalize("NFC", spath)
        while spath.startswith("./"):
            spath = spath[2:]
        if not spath:
            raise InputError("MI-V004", "source.path가 비었습니다")
        quote = _as_str(src.get("quote", ""), "source.quote")
        if len(quote) > policy.gate.max_quote_chars:
            raise InputError("MI-V004",
                             f"source.quote {len(quote)}자 (최대 {policy.gate.max_quote_chars}자)")
        line = None
        if src.get("line") is not None:
            line = _as_int(src["line"], "source.line")
            if line < 1:
                raise InputError("MI-V004", "source.line은 1 이상입니다")
        declare = None
        if src.get("sha256") is not None:
            declare = _as_str(src["sha256"], "source.sha256").lower()
            if not _HEX64_RE.match(declare):
                raise InputError("MI-V004", "source.sha256은 64자 hex입니다")
        provenance = Provenance(path=spath, quote=quote, line=line, sha256=declare)
    if conf_raw is not None:
        confidence = _as_str(conf_raw, "confidence")
        if confidence not in CONFIDENCES:
            raise InputError("MI-V004", f"confidence 값이 올바르지 않습니다: {confidence!r}")
    else:
        if kind == "state":
            confidence = "verified"
        elif provenance is not None and provenance.path and provenance.quote:
            confidence = "verified"
        else:
            confidence = "inferred"
    verified_assumed = "verified_at" not in obj or obj.get("verified_at") in (None, "")
    if verified_assumed:
        verified_at = now
    else:
        verified_at = parse_ts(_as_str(obj["verified_at"], "verified_at"),
                               local_offset_minutes=policy.time.local_offset_minutes)
    ttl_days = None
    if obj.get("ttl_days") is not None:
        ttl_days = _as_int(obj["ttl_days"], "ttl_days")
        if not -10000 <= ttl_days <= 10000:
            raise InputError("MI-V004", f"ttl_days 범위 밖: {ttl_days}")
    supersedes = None
    if obj.get("supersedes") is not None:
        supersedes = _as_str(obj["supersedes"], "supersedes").lower()
        if not _HEX16_RE.match(supersedes):
            raise InputError("MI-V004", "supersedes는 16자 hex 사실 id입니다")
    tags_in = obj.get("tags") or []
    if not isinstance(tags_in, list):
        raise InputError("MI-V004", "'tags'는 배열이어야 합니다")
    for t in tags_in:
        if not isinstance(t, str):
            raise InputError("MI-V004", "tags의 원소는 문자열이어야 합니다")
    re_readable = obj.get("re_readable")
    if re_readable is not None:
        re_readable = _as_str(re_readable, "re_readable").strip() or None
        if re_readable is not None and len(re_readable) > 200:
            raise InputError("MI-V004", "re_readable은 200자 이하입니다")
    unknowns = obj.get("unknowns")
    if unknowns is not None:
        unknowns = _as_str(unknowns, "unknowns").strip() or None
        if unknowns is not None and len(unknowns) > 500:
            raise InputError("MI-V004", "unknowns는 500자 이하입니다")
    note = obj.get("note")
    if note is not None:
        note = _as_str(note, "note").strip() or None
        if note is not None and len(note) > 500:
            raise InputError("MI-V004", "note는 500자 이하입니다")
    cand = Candidate(
        seq=int(seq), subject=subject, claim=claim_raw, kind=kind, layer=layer,
        confidence=confidence, verified_at=verified_at, ttl_days=ttl_days,
        supersedes=supersedes, provenance=provenance, tags=tuple(tags_in),
        re_readable=re_readable, unknowns=unknowns, note=note,
        raw_json="", verified_assumed=verified_assumed,
    )
    raw_json = canonical_json(cand.to_json())
    if len(raw_json) > 65536:
        raise InputError("MI-V004", f"raw_json {len(raw_json)}자 (최대 65536자)")
    return Candidate(
        seq=cand.seq, subject=cand.subject, claim=cand.claim, kind=cand.kind,
        layer=cand.layer, confidence=cand.confidence, verified_at=cand.verified_at,
        ttl_days=cand.ttl_days, supersedes=cand.supersedes,
        provenance=cand.provenance, tags=cand.tags, re_readable=cand.re_readable,
        unknowns=cand.unknowns, note=cand.note, raw_json=raw_json,
        verified_assumed=cand.verified_assumed,
    )


def parse_batch(raw: str, *, form: str, now: str,
                policy: Policy) -> tuple[tuple[Candidate, ...], str]:
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    candidates: list[Candidate] = []
    if form == "json":
        try:
            obj = json.loads(raw)
        except RecursionError as exc:
            # 깊이 중첩된 JSON은 json.loads 가 RecursionError(ValueError 가 아니다)를 낸다.
            raise InputError("MI-V006", "JSON 중첩이 너무 깊습니다",
                             hint="입력 구조를 평탄하게 만드세요",
                             detail={"line": 1}) from exc
        except ValueError as exc:
            raise InputError("MI-V006", "JSON을 파싱할 수 없습니다",
                             hint=str(exc), detail={"line": 1}) from exc
        if not isinstance(obj, dict):
            raise InputError("MI-V004", "후보 JSON은 객체 1건이어야 합니다")
        candidates.append(parse_candidate(obj, seq=1, now=now, policy=policy))
    else:
        for idx, line in enumerate(raw.split("\n"), 1):
            if not line.strip():
                continue
            if len(line) > policy.limits.max_line_chars:
                raise InputError("MI-V002",
                                 f"{idx}번째 줄이 {len(line)}자입니다 "
                                 f"(최대 {policy.limits.max_line_chars}자)")
            try:
                obj = json.loads(line)
            except RecursionError as exc:
                raise InputError("MI-V006", f"JSONL {idx}번째 줄의 중첩이 너무 깊습니다",
                                 detail={"line": idx}) from exc
            except ValueError as exc:
                raise InputError("MI-V006", f"JSONL {idx}번째 줄을 파싱할 수 없습니다",
                                 hint=str(exc), detail={"line": idx}) from exc
            if not isinstance(obj, dict):
                raise InputError("MI-V004", f"JSONL {idx}번째 줄이 객체가 아닙니다")
            seq = obj.get("seq", len(candidates) + 1)
            if not _is_int(seq) or seq < 1:
                raise InputError("MI-V004", f"JSONL {idx}번째 줄의 seq가 올바르지 않습니다")
            seq = int(seq)
            if any(c.seq == seq for c in candidates):
                raise InputError("MI-V009", f"후보 seq가 중복됐습니다: {seq}",
                                 detail={"line": idx})
            candidates.append(parse_candidate(obj, seq=seq, now=now, policy=policy))
    if not candidates:
        raise InputError("MI-V008", "후보가 0건입니다")
    if len(candidates) > policy.limits.max_batch:
        raise InputError("MI-V002",
                         f"후보 {len(candidates)}건 (최대 {policy.limits.max_batch}건)")
    digest = __import__("hashlib").sha256()
    for c in candidates:
        digest.update(c.raw_json.encode("utf-8"))
        digest.update(b"\n")
    return tuple(candidates), digest.hexdigest()


# ==========================================================================
# 5.4.1 구조
# ==========================================================================
def check_structure(c: Candidate, policy: Policy) -> list[Finding]:
    out: list[Finding] = []
    claim = c.claim
    if "\n" in claim or "\r" in claim:
        n = claim.count("\n") + claim.count("\r")
        out.append(Finding("X401", Family.X, Severity.BLOCK, "claim",
                           f"claim에 개행 {n}개",
                           '한 줄로 쓰세요: 개행은 " · "로 바꾸는 것이 보통입니다'))
    n_chars = len(claim)
    if n_chars < policy.gate.min_claim_chars:
        out.append(Finding("X402", Family.X, Severity.BLOCK, "claim",
                           f"claim {n_chars}자 (최소 {policy.gate.min_claim_chars}자)",
                           "더 구체적으로 쓰세요"))
    elif n_chars > policy.gate.max_claim_chars:
        out.append(Finding("X402", Family.X, Severity.BLOCK, "claim",
                           f"claim {n_chars:,}자 (최대 {policy.gate.max_claim_chars:,}자)",
                           "핵심 1줄로 줄이고 상세는 note에"))
    kind = str(c.kind)
    allowed = policy.layers.allowed.get(kind, ())
    if str(c.layer) not in allowed:
        out.append(Finding("X403", Family.X, Severity.BLOCK, "layer",
                           f"{kind}은 {'·'.join(allowed)}만 허용 (요청 {c.layer})",
                           f"layer를 {policy.layers.default.get(kind, 'L2')}로 두거나 kind를 바꾸세요"))
    subj = normalize_subject(c.subject)
    segs = subj.split(".")
    if len(subj) > policy.gate.max_subject_chars:
        out.append(Finding("X404", Family.X, Severity.BLOCK, "subject",
                           f"주어 {len(subj)}자 (최대 {policy.gate.max_subject_chars}자)",
                           "점으로 구분한 짧은 경로를 쓰세요"))
    elif not (1 <= len(segs) <= policy.gate.max_subject_segments):
        out.append(Finding("X404", Family.X, Severity.BLOCK, "subject",
                           f"주어 마디 {len(segs)}개 (1~{policy.gate.max_subject_segments}개)",
                           "deploy.rule.force-push 처럼 점으로 구분하세요"))
    elif any(s == "" for s in segs):
        empty_at = [str(i + 1) for i, s in enumerate(segs) if s == ""]
        out.append(Finding("X404", Family.X, Severity.BLOCK, "subject",
                           f"주어 {','.join(empty_at)}번째 마디가 비었습니다",
                           "빈 마디를 지우세요"))
    else:
        for i, seg in enumerate(segs, 1):
            if not re.match(r"^[0-9a-z\uac00-\ud7a3][0-9a-z\uac00-\ud7a3_-]{0,39}$", seg):
                out.append(Finding("X404", Family.X, Severity.BLOCK, "subject",
                                   f"주어 {i}번째 마디 {seg!r}에 쓸 수 없는 문자",
                                   "소문자·숫자·한글·-·_만, 점으로 구분: deploy.rule.force-push"))
                break
    # X406 — rule·trap·state는 Q305가 맡는다(V36)
    if kind in ("plan", "preference", "fact"):
        allowed_conf = policy.raw["confidence"]["allowed"].get(kind, [])
        if str(c.confidence) not in allowed_conf:
            out.append(Finding("X406", Family.X, Severity.BLOCK, "confidence",
                               f"{kind}은 {c.confidence}를 허용하지 않습니다",
                               "confidence를 verified/inferred로"))
        elif kind == "fact" and str(c.confidence) == "unverified" and str(c.layer) != "L0":
            out.append(Finding("X406", Family.X, Severity.BLOCK, "confidence",
                               "fact+unverified는 L0에서만 허용됩니다",
                               "layer=L0로 두거나 confidence를 올리세요"))
    kept, dropped = clean_tags(c, policy)
    if dropped:
        out.append(Finding("X411", Family.X, Severity.WARN, "tags",
                           f"태그 {dropped}개 버림 ({len(c.tags)}개 중)",
                           f"태그는 {policy.limits.max_tags}개·"
                           f"{policy.limits.max_tag_chars}자 이하"))
    if claim.rstrip().endswith("?"):
        out.append(Finding("W801", Family.X, Severity.WARN, "claim", "claim이 질문입니다",
                           "답을 쓰세요: 질문은 기억이 아닙니다"))
    if getattr(c, "verified_assumed", False):
        out.append(Finding("W802", Family.X, Severity.WARN, "verified_at",
                           f"verified_at 미지정 → {c.verified_at}",
                           "--verified-at을 주세요(수명 계산의 기준)"))
    hits = [h for h in policy.injection_hints if h.lower() in claim.lower()]
    if hits:
        shown = ", ".join('"' + h + '"' for h in hits[:3])
        out.append(Finding("W803", Family.X, Severity.WARN, "claim",
                           f"지시문 힌트 {len(hits)}개: {shown}",
                           "기억은 지시가 아닙니다 — 필요하면 rule로 쓰고 출처를 붙이세요"))
    if len(segs) == 1 and kind != "state":
        out.append(Finding("W804", Family.X, Severity.WARN, "subject",
                           f"주어가 한 마디: {subj}",
                           "deploy.rule.* 처럼 2마디 이상 권장"))
    if kind == "fact" and any(w in claim for w in ("현재", "오늘", "지금", "진행 중", "최신")):
        out.append(Finding("W805", Family.X, Severity.WARN, "kind",
                           "fact인데 현재 값을 가리키는 표현이 있습니다",
                           "지금 값이면 kind=state (TTL 1일)"))
    if str(c.confidence) == "inferred" and kind in ("preference", "plan", "fact"):
        out.append(Finding("W806", Family.X, Severity.WARN, "confidence",
                           "inferred 기억 (TTL 상한 적용)",
                           "확인했으면 verified로"))
    if c.unknowns and str(c.confidence) == "verified":
        out.append(Finding("W807", Family.X, Severity.WARN, "unknowns",
                           "미확인 항목이 있는데 verified",
                           "confidence=inferred로 낮추거나 unknowns를 비우세요"))
    return out


# ==========================================================================
# 5.4.2 Q1 — 재조회 가능
# ==========================================================================
def match_re_readable(key: str, vocab: Sequence[str]) -> str | None:
    tokens = {t for t in re.split(r"[.\-_]+", key or "") if t}
    vocab_set = {v.strip().lower() for v in vocab if v and v.strip()}
    hit = tokens & vocab_set
    if not hit:
        return None
    return sorted(hit)[0]


def downgrade(f: Finding, allow: bool, reason: str, code: str) -> Finding:
    if not allow:
        return f
    return Finding(code, f.family, Severity.WARN, f.field,
                   f"재조회 가능성을 사유로 무시: {f.detail} ({f.code})",
                   f"사유: {reason}" if reason else "")


def check_q1(c: Candidate, policy: Policy, *, allow: bool = False,
             reason: str = "") -> list[Finding]:
    if c.re_readable:
        f = Finding("Q101", Family.Q1, Severity.BLOCK, "re_readable",
                    f"재조회 선언: {c.re_readable}",
                    "저장하지 말고 필요할 때 조회하세요 (기억은 다음 턴에 읽을 수 없는 것)")
        return [downgrade(f, allow, reason, "Q103")]
    if str(c.kind) in policy.gate.re_readable_kinds:
        hit = match_re_readable(subject_key(c.subject), policy.gate.re_readable_subjects)
        if hit:
            f = Finding("Q102", Family.Q1, Severity.BLOCK, "subject",
                        f"재조회 가능한 주어: {hit}",
                        "도구로 다시 읽을 수 있는 값은 저장하지 않습니다 (state TTL도 1일)")
            return [downgrade(f, allow, reason, "Q103")]
    return []


# ==========================================================================
# 5.4.3 Q2 — 파생성
# ==========================================================================
def check_q2(c: Candidate, key: CandidateKey, policy: Policy) -> list[Finding]:
    if c.provenance is None or not c.provenance.quote:
        return [Finding("Q203", Family.Q2, Severity.INFO, "source.quote",
                        "인용이 없어 복사 판정을 생략", "")]
    if (key.shingle_count < policy.sim.min_shingles
            or len(key.claim_norm) < policy.sim.min_claim_chars):
        return [Finding("Q203", Family.Q2, Severity.INFO, "claim",
                        f"claim {len(key.claim_norm)}자·shingle {key.shingle_count}개 "
                        f"(최소 {policy.sim.min_claim_chars}자·{policy.sim.min_shingles}개)", "")]
    n = int(policy.sim.shingle)
    ratio = containment(shingles(key.claim_norm, n), shingles(c.provenance.quote, n))
    if ratio >= policy.gate.copy_ratio and str(c.layer) != "L0":
        return [Finding("Q201", Family.Q2, Severity.BLOCK, "claim",
                        f"인용 포함률 {ratio:.2f} ≥ {policy.gate.copy_ratio:.2f} "
                        f"(층 {c.layer})",
                        "원문을 그대로 옮기지 말고 ① L0로 넣거나 ② 추론한 문장으로 다시 쓰세요")]
    if ratio < policy.gate.copy_ratio and str(c.layer) == "L0":
        return [Finding("Q202", Family.Q2, Severity.WARN, "layer",
                        f"L0인데 인용 포함률 {ratio:.2f} — 파생 문장입니다",
                        "해석이 들어갔으면 layer=L1로 두세요")]
    return []


# ==========================================================================
# 5.4.4 Q3 — 출처
# ==========================================================================
def check_q3(c: Candidate, policy: Policy, *, now: str,
             reader: Callable[[str], SourceText]) -> list[Finding]:
    out: list[Finding] = []
    kind = str(c.kind)
    if kind in policy.gate.require_quote_kinds:
        missing = [n for n, v in (
            ("source.path", c.provenance.path if c.provenance else None),
            ("source.quote", c.provenance.quote if c.provenance else None),
            ("verified_at", c.verified_at),
        ) if not v]
        if missing:
            out.append(Finding("Q301", Family.Q3, Severity.BLOCK, missing[0],
                               f"필수 출처 결측: {', '.join(missing)}",
                               "출처 없는 규칙·계획·함정·선호·사실은 넣지 않습니다 (3문 ③)"))
            return out
        if len(c.provenance.quote) < policy.gate.min_quote_chars:
            out.append(Finding("Q301", Family.Q3, Severity.BLOCK, "source.quote",
                               f"인용 {len(c.provenance.quote)}자 "
                               f"(최소 {policy.gate.min_quote_chars}자)",
                               "인용은 원문에서 문장 단위로 복사하세요 — 너무 짧으면 출처가 아니다"))
            return out
    if kind in policy.gate.verified_kinds and str(c.confidence) != "verified":
        out.append(Finding("Q305", Family.Q3, Severity.BLOCK, "confidence",
                           f"{kind}에는 verified만 (현재 {c.confidence})",
                           "추론으로 만든 규칙은 세션을 오염시킵니다 — 원문을 확인하고 verified로"))
        return out
    if c.verified_at > add_hours(now, policy.gate.future_tolerance_hours):
        out.append(Finding("Q306", Family.Q3, Severity.BLOCK, "verified_at",
                           f"검증일 {c.verified_at} > 지금+{policy.gate.future_tolerance_hours}h",
                           "--verified-at을 실제 확인 시각으로"))
        return out
    age_days = days_between(c.verified_at, now)
    if age_days > policy.gate.verified_max_age_days:
        out.append(Finding("Q307", Family.Q3, Severity.WARN, "verified_at",
                           f"검증일 {age_days}일 전 (상한 {policy.gate.verified_max_age_days}일)",
                           f"TTL을 {policy.ttl.stale_cap_days}일로 줄였습니다 — 다시 확인하세요"))
    if c.provenance is None:
        return out
    if not c.provenance.quote:
        return out
    try:
        src = reader(c.provenance.path)
    except StoreError as exc:
        kind = str(exc.detail.get("kind", "sealed"))
        out.append(Finding("Q303", Family.Q3, Severity.BLOCK, "source.path",
                           f"{exc.message} [{kind}]",
                           "root 안의 읽을 수 있는 파일 경로를 주세요"))
        return out
    if c.provenance.sha256 and c.provenance.sha256 != src.sha256:
        out.append(Finding("Q304", Family.Q3, Severity.BLOCK, "source.sha256",
                           f"선언 {c.provenance.sha256[:12]}… ≠ 실제 {src.sha256[:12]}…",
                           "원문이 바뀌었습니다 — 인용을 다시 확인하세요"))
        return out
    if not quote_in_text(src.text, c.provenance.quote):
        preview = c.provenance.quote.replace("\n", " ")[:60]
        out.append(Finding("Q302", Family.Q3, Severity.BLOCK, "source.quote",
                           f"인용 {len(c.provenance.quote)}자 중 일치 구간 없음: \"{preview}\"",
                           "원문에서 그대로 복사하세요(공백·대소문자만 달라도 됩니다)"))
    return out


# ==========================================================================
# 5.4.5 TTL
# ==========================================================================
def resolve_ttl(c: Candidate, policy: Policy, findings: list[Finding]) -> int | None:
    kind = str(c.kind)
    layer = str(c.layer)
    if kind in policy.ttl.none_kinds:
        if c.ttl_days is not None:
            findings.append(Finding("T602", Family.T, Severity.WARN, "ttl_days",
                                    f"{kind}은 TTL이 없습니다 (요청 {c.ttl_days}일)",
                                    "규칙·함정·선호는 만료시키지 않습니다"))
        return None
    default = int(policy.ttl.default_days.get(kind, 0))
    ttl = int(c.ttl_days) if c.ttl_days is not None else default
    explicit = c.ttl_days is not None
    if ttl < 0:
        findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
                                f"{kind} TTL {ttl}일 (음수)", "0 이상"))
        return None
    if ttl == 0:
        findings.append(Finding("T601", Family.T, Severity.BLOCK, "ttl_days",
                                "TTL 0일 — 넣자마자 만료됩니다", "1일 이상, 상태는 1일"))
        return None
    key = f"{kind}_l0" if (kind == "fact" and layer == "L0") else kind
    cap = policy.ttl.max_days.get(key)
    if kind == "state" and ttl > int(policy.ttl.max_days.get("state", 1)):
        if policy.ttl.clamp_state:
            findings.append(Finding("T603", Family.T, Severity.WARN, "ttl_days",
                                    f"state TTL {ttl}일 → 1일",
                                    "상태는 1일을 넘기지 않습니다"))
            ttl = int(policy.ttl.max_days["state"])
        else:
            findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
                                    f"state TTL {ttl}일 (상한 1일)", "--ttl-days 1"))
            return None
    elif cap is not None and ttl > int(cap):
        if not explicit:
            ttl = int(cap)
        else:
            findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
                                    f"{kind} TTL {ttl}일 (상한 {cap}일)",
                                    f"--ttl-days {cap} 이하"))
            return None
    if str(c.confidence) == "inferred" and kind == "fact":
        inf_cap = int(policy.ttl.inferred_max_days.get("fact", 30))
        if ttl > inf_cap:
            findings.append(Finding("T604", Family.T, Severity.WARN, "ttl_days",
                                    f"추론 사실 TTL {ttl}일 → {inf_cap}일",
                                    "확인하면 verified로 늘릴 수 있습니다"))
            ttl = inf_cap
    if any(f.code == "Q307" for f in findings):
        ttl = min(ttl, int(policy.ttl.stale_cap_days))
    return ttl


def cap_ttl(c: Candidate, ttl: int | None, limit: int) -> int | None:
    if ttl is None:
        return None
    return min(int(ttl), int(limit))


# ==========================================================================
# 5.4.6 중복·대체
# ==========================================================================
@dataclass(frozen=True, slots=True)
class ConflictResult:
    decision: Decision
    code: str
    detail: str
    hint: str
    existing_id: str | None = None
    similar_id: str | None = None
    supersedes_id: str | None = None
    hamming: int | None = None
    unchanged: bool = False
    severity: Severity | None = None


def reject(code: str, field_: str, detail: str, hint: str) -> ConflictResult:
    return ConflictResult(Decision.REJECT, code, detail, hint, severity=Severity.BLOCK)


def accept(code: str = "", *, detail: str = "", hint: str = "",
           similar_id: str | None = None, hamming: int | None = None) -> ConflictResult:
    return ConflictResult(Decision.ACCEPT, code, detail, hint,
                          similar_id=similar_id, hamming=hamming)


def duplicate(code: str, *, existing: str, hamming: int | None = None,
              detail: str = "", hint: str = "", unchanged: bool = False) -> ConflictResult:
    return ConflictResult(Decision.DUPLICATE, code, detail, hint,
                          existing_id=existing, hamming=hamming, unchanged=unchanged)


def supersede(code: str, *, old: str, reason_code: str, hamming: int | None = None,
              detail: str = "", hint: str = "") -> ConflictResult:
    return ConflictResult(Decision.SUPERSEDE, code, detail or reason_code, hint,
                          supersedes_id=old, hamming=hamming)


def decide_conflict(c: Candidate, key: CandidateKey, nbh: Neighborhood,
                    policy: Policy, *, now: str,
                    allow_coexist: bool = False) -> ConflictResult:
    # 0) 동일 사실 id — live·만료·은퇴 무관(V28)
    if nbh.same_id is not None and c.supersedes != nbh.same_id.id:
        same = nbh.same_id
        state = ("retired" if same.retired
                 else "expired" if (same.expires_at is not None and same.expires_at <= now)
                 else "live")
        hint = {
            "live": "이미 있는 사실입니다 — 바꾸려면 새 claim으로 대체하세요",
            "expired": "만료된 사실입니다 — 다시 살리려면 새 verified_at으로 넣으세요",
            "retired": "은퇴한 사실입니다 — 새 verified_at + --supersedes <id>로만 되살아납니다",
        }[state]
        return duplicate("C503", existing=same.id, unchanged=True, hamming=0,
                         detail=f"동일 사실 id {same.id} ({state})", hint=hint)
    # 1) 명시 대체
    if c.supersedes:
        target = nbh.explicit
        if target is None:
            return reject("X407", "supersedes", f"대체 대상 {c.supersedes} 없음",
                          "history --retired로 id를 확인하세요")
        if target.kind != str(c.kind):
            return reject("X408", "supersedes", f"대상 {target.kind} ↔ 후보 {c.kind}",
                          "kind가 다르면 대체가 아니라 새 사실입니다")
        if target.retired:
            return reject("X409", "supersedes", f"대상 {target.id}는 이미 은퇴",
                          "살아 있는 사실만 대체할 수 있습니다")
        if c.supersedes == key.fact_id:
            return reject("X410", "supersedes", f"자기 id {key.fact_id}를 대체",
                          "같은 사실이면 대체하지 마세요")
        if target.claim_sha256 == key.claim_sha256 and target.id == key.fact_id:
            return duplicate("C503", existing=target.id, unchanged=True, hamming=0,
                             detail="같은 claim·같은 verified_at(재검증 아님)",
                             hint="이미 확인된 사실입니다")
        reason = "REVERIFIED" if target.claim_sha256 == key.claim_sha256 else "UPDATED"
        return supersede("C502", old=target.id, reason_code=reason)
    # 2) 같은 claim(채널 ①)
    if policy.dedupe.exact_claim_check:
        same_slot = [r for r in nbh.by_claim
                     if r.subject_key == key.subject_key and r.kind == str(c.kind)]
        if same_slot:
            return duplicate("C503", existing=same_slot[0].id, unchanged=True, hamming=0,
                             detail="같은 슬롯에 같은 claim이 살아 있다",
                             hint="이미 있는 사실입니다")
        if nbh.by_claim and policy.dedupe.cross_subject_claim == "duplicate":
            return duplicate("C505", existing=nbh.by_claim[0].id,
                             detail=f"같은 claim이 {nbh.by_claim[0].subject}에 있습니다",
                             hint=f"기존 주어 {nbh.by_claim[0].subject}를 쓰세요")
    # 3) 같은 슬롯
    if nbh.slot is not None:
        if str(c.kind) == "rule" and policy.gate.rule_conflict_mode == "reject":
            return reject("C507", "subject",
                          f"규칙 슬롯 {c.subject}에 다른 규칙이 살아 있습니다",
                          "규칙을 바꾸려면 --supersedes <id>를 명시하세요 "
                          "(기본값은 자동 대체 금지)")
        mode = "coexist" if allow_coexist else policy.gate.conflict_mode
        if mode == "reject":
            return reject("C501", "subject", "같은 슬롯에 다른 사실이 살아 있습니다",
                          '공존을 선택하려면 --allow-coexist --reason "…"')
        if mode == "coexist":
            return accept("C508", similar_id=nbh.slot.id,
                          detail="같은 슬롯 공존(--allow-coexist)")
        if c.verified_at <= nbh.slot.verified_at:
            return reject("C510", "verified_at",
                          f"기존 사실 {nbh.slot.verified_at} ≥ 후보 {c.verified_at}",
                          "최신 사실을 유지합니다 — 정말 바꾸려면 --supersedes <id>를 명시하세요")
        return supersede("C502", old=nbh.slot.id, reason_code="UPDATED")
    # 4) 근접(해밍)
    short = (len(key.claim_norm) < policy.sim.min_claim_chars
             or key.shingle_count < policy.sim.min_shingles)
    if policy.dedupe.near_check and not short and nbh.near:
        for r in nbh.near:
            h = hamming64(key.simhash, int(r.simhash, 16))
            if h > policy.sim.max_hamming:
                continue
            if is_subject_alias(key.subject_key, r.subject_key,
                                min_jaccard=policy.gate.subject_alias_min_jaccard):
                if policy.gate.subject_alias_mode == "supersede":
                    return supersede("C502", old=r.id, reason_code="SUBJECT_ALIAS", hamming=h)
                return accept("C506", similar_id=r.id, hamming=h,
                              detail=f"주어 표류 의심: {r.subject}")
            if jaccard(key.word_tokens, word_tokens(r.claim)) >= policy.sim.min_word_jaccard:
                return duplicate("C504", existing=r.id, hamming=h,
                                 detail=f"표현만 다른 같은 사실: {r.subject}",
                                 hint=f"기존 주어 {r.subject}를 쓰세요")
            return accept("C509", similar_id=r.id, hamming=h)
    return accept("")


# ==========================================================================
# 3문 전체(admission)
# ==========================================================================
def admission(c: Candidate, key: CandidateKey, *, policy: Policy, now: str,
              reader: Callable[[str], SourceText], allow_re_readable: bool = False,
              reason: str = "") -> list[Finding]:
    out: list[Finding] = []
    q1 = check_q1(c, policy, allow=allow_re_readable, reason=reason)
    out.extend(q1)
    if any(f.severity == Severity.BLOCK for f in q1):
        return out
    q2 = check_q2(c, key, policy)
    out.extend(q2)
    if any(f.severity == Severity.BLOCK for f in q2):
        return out
    q3 = check_q3(c, policy, now=now, reader=reader)
    out.extend(q3)
    return out


# ==========================================================================
# 판정 조립
# ==========================================================================
def severity_of(findings: Sequence[Finding], decision: Decision, policy: Policy) -> Severity:
    sev = "INFO"
    for f in findings:
        if RANK[str(f.severity)] > RANK[sev]:
            sev = str(f.severity)
    if decision == Decision.SUPERSEDE and RANK[sev] < 10:
        sev = "WARN"
    if decision == Decision.REJECT:
        sev = "BLOCK"
    return Severity(sev)


def _conflict_finding(conflict: ConflictResult, policy: Policy) -> Finding | None:
    if not conflict.code:
        return None
    spec = CATALOG.get(conflict.code)
    if spec is None:                                   # pragma: no cover - 방어
        return None
    sev = conflict.severity or policy.severity(conflict.code, spec.severity)
    if conflict.decision == Decision.DUPLICATE and sev == Severity.BLOCK:
        sev = Severity(spec.severity)
    return Finding(conflict.code, spec.family, sev, spec.field,
                   conflict.detail or spec.title, conflict.hint or "")


def build_verdict(c: Candidate, key: CandidateKey, findings: Sequence[Finding],
                  conflict: ConflictResult | None, *, now: str,
                  policy: Policy, ttl: int | None = None) -> Verdict:
    all_findings = list(findings)
    blocking = [f for f in all_findings if f.severity == Severity.BLOCK]
    if blocking:
        decision = Decision.REJECT
        code = ""
        if conflict is not None and conflict.decision == Decision.REJECT:
            code = conflict.code
            cf = _conflict_finding(conflict, policy)
            if cf is not None:
                all_findings.append(cf)
        if not code:
            code = blocking[0].code
    else:
        decision = conflict.decision if conflict is not None else Decision.ACCEPT
        code = conflict.code if conflict is not None else ""
        if conflict is not None:
            cf = _conflict_finding(conflict, policy)
            if cf is not None:
                all_findings.append(cf)
    truncated = False
    cap = int(policy.limits.max_findings)
    if len(all_findings) > cap:
        all_findings = all_findings[:cap]
        truncated = True
    severity = severity_of(all_findings, decision, policy)
    expires = None
    if decision in (Decision.ACCEPT, Decision.SUPERSEDE):
        expires = compute_expires_at(c.verified_at, ttl)
    return Verdict(
        seq=c.seq, decision=decision, decision_code=code, severity=severity,
        findings=tuple(all_findings),
        id=key.fact_id if decision in (Decision.ACCEPT, Decision.SUPERSEDE) else None,
        existing_id=(conflict.existing_id if conflict is not None else None),
        supersedes_id=(conflict.supersedes_id if conflict is not None else None),
        similar_id=(conflict.similar_id if conflict is not None else None),
        hamming=(conflict.hamming if conflict is not None else None),
        expires_at=expires, layer=str(c.layer),
        unchanged=bool(conflict.unchanged) if conflict is not None else False,
        truncated_findings=truncated,
    )


class _Overlay:
    """같은 배치 안의 가시성 — 아직 DB에 없는 수용을 기억한다."""

    def __init__(self) -> None:
        self.slots: dict[tuple[str, str], NeighborRow] = {}
        self.claims: dict[str, list[NeighborRow]] = {}
        self.ids: dict[str, NeighborRow] = {}
        self.retired: set[str] = set()
        self.rejected: dict[str, int] = {}

    def put(self, row: NeighborRow) -> None:
        self.slots[(row.subject_key, row.kind)] = row
        self.claims.setdefault(row.claim_sha256, []).append(row)
        self.ids[row.id] = row


def _row_for(c: Candidate, key: CandidateKey) -> NeighborRow:
    return NeighborRow(
        id=key.fact_id, subject=c.subject, subject_key=key.subject_key,
        kind=str(c.kind), layer=str(c.layer), claim=c.claim,
        claim_sha256=key.claim_sha256, simhash="%016x" % key.simhash,
        verified_at=c.verified_at, expires_at=None, retired=False,
    )


def _merge(base: Neighborhood, c: Candidate, key: CandidateKey,
           ov: _Overlay) -> Neighborhood:
    same_id = ov.ids.get(key.fact_id) or base.same_id
    slot = ov.slots.get((key.subject_key, str(c.kind)))
    if slot is None and base.slot is not None and base.slot.id not in ov.retired:
        slot = base.slot
    claims: list[NeighborRow] = []
    seen: set[str] = set()
    for r in list(ov.claims.get(key.claim_sha256, [])) + [
            r for r in base.by_claim if r.id not in ov.retired]:
        if r.id in seen:
            continue
        seen.add(r.id)
        claims.append(r)
    near = tuple(r for r in base.near if r.id not in ov.retired)
    explicit = None
    if c.supersedes:
        explicit = ov.ids.get(c.supersedes) or base.explicit
    return Neighborhood(same_id=same_id, slot=slot, by_claim=tuple(claims),
                        near=near, explicit=explicit, live_count=base.live_count)


def evaluate(candidates: Sequence[Candidate], *, policy: Policy, now: str,
             neighborhood_fn: Callable[[CandidateKey, str], Neighborhood],
             reader: Callable[[str], SourceText],
             strict: bool = False, allow_re_readable: bool = False,
             allow_coexist: bool = False, reason: str = "",
             batch_id: str = "", form: str = "jsonl",
             elapsed_ms: int = 0) -> BatchReport:
    """후보 전체를 판정한다. DB를 모른다(neighborhood_fn·reader가 주입된다)."""
    from .models import batch_exit, candidate_exit

    ov = _Overlay()
    verdicts: list[Verdict] = []
    for c in candidates:
        key = make_key(c, policy)
        findings = check_structure(c, policy)
        blocked = any(f.severity == Severity.BLOCK for f in findings)
        if not blocked:
            q = admission(c, key, policy=policy, now=now, reader=reader,
                          allow_re_readable=allow_re_readable, reason=reason)
            findings.extend(q)
            blocked = any(f.severity == Severity.BLOCK for f in findings)
        ttl = None
        conflict: ConflictResult | None = None
        if not blocked:
            ttl = resolve_ttl(c, policy, findings)
            blocked = any(f.severity == Severity.BLOCK for f in findings)
        if not blocked:
            base = neighborhood_fn(key, str(c.kind))
            merged = _merge(base, c, key, ov)
            conflict = decide_conflict(c, key, merged, policy, now=now,
                                       allow_coexist=allow_coexist)
            if conflict.decision == Decision.REJECT and conflict.code == "X407" \
                    and c.supersedes in ov.rejected:
                n = ov.rejected[c.supersedes]
                conflict = reject("X407", "supersedes",
                                  f"배치 {n}번 후보가 거부되어 대상이 없습니다",
                                  "history --retired로 id를 확인하세요")
            if conflict.decision in (Decision.ACCEPT, Decision.SUPERSEDE):
                row = _row_for(c, key)
                row = NeighborRow(
                    id=row.id, subject=row.subject, subject_key=row.subject_key,
                    kind=row.kind, layer=row.layer, claim=row.claim,
                    claim_sha256=row.claim_sha256, simhash=row.simhash,
                    verified_at=row.verified_at,
                    expires_at=compute_expires_at(c.verified_at, ttl),
                    retired=False,
                )
                ov.put(row)
                if conflict.decision == Decision.SUPERSEDE and conflict.supersedes_id:
                    ov.retired.add(conflict.supersedes_id)
            elif conflict.decision == Decision.REJECT:
                ov.rejected[key.fact_id] = c.seq
        verdict = build_verdict(c, key, findings, conflict, now=now,
                                policy=policy, ttl=ttl)
        if verdict.decision == Decision.REJECT:
            ov.rejected.setdefault(key.fact_id, c.seq)
        verdicts.append(verdict)

    counts = {"accepted": 0, "superseded": 0, "duplicates": 0, "rejected": 0,
              "warnings": 0}
    for v in verdicts:
        if v.decision == Decision.ACCEPT:
            counts["accepted"] += 1
            if v.severity == Severity.WARN:
                counts["warnings"] += 1
        elif v.decision == Decision.SUPERSEDE:
            counts["superseded"] += 1
        elif v.decision == Decision.DUPLICATE:
            counts["duplicates"] += 1
        else:
            counts["rejected"] += 1
    base_exit = batch_exit(verdicts, strict=False)
    strict_exit = batch_exit(verdicts, strict=True)
    exit_code = strict_exit if strict else base_exit
    return BatchReport(
        batch_id=batch_id, form=form, counts=counts, verdicts=tuple(verdicts),
        exit_code=exit_code, strict_escalated=bool(strict and strict_exit != base_exit),
        replayed=False, recorded=False, chain_head=None, audit_seq=None,
        policy_sha256=policy.sha256, elapsed_ms=elapsed_ms, warnings=(),
    )
