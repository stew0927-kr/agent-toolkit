"""Schema compilation: whitelist, keyword type checks, $ref index, pattern safety.

fail-closed rules (PLAN §4.1, §18.7):
- unknown keyword -> OG140 (WARN only with --ignore-unknown-keywords/--lenient),
- malformed schema -> OG141,
- non-object root -> OG143,
- a risky `pattern` is rejected here (OG141) instead of being run against values (C3).
"""

from __future__ import annotations

import json as _json
import re
from dataclasses import dataclass, field
from decimal import Decimal

from . import pointer
from .codes import severity_of
from .errors import Issue, Severity, Stage, OutputGuardError
from .options import normalize

SCHEMA = Stage.SCHEMA

ANNOTATION_KEYWORDS = {
    "$schema", "$id", "$comment", "title", "description", "default", "examples",
    "deprecated", "readOnly", "writeOnly", "format", "contentMediaType",
    "contentEncoding", "$anchor",
}
REF_KEYWORDS = {"$defs", "definitions", "$ref"}
TYPE_KEYWORDS = {"type"}
NUMBER_KEYWORDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
STRING_KEYWORDS = {"minLength", "maxLength", "pattern", "format"}
ARRAY_KEYWORDS = {"items", "prefixItems", "minItems", "maxItems", "uniqueItems", "contains",
                  "minContains", "maxContains"}
OBJECT_KEYWORDS = {"properties", "required", "additionalProperties", "patternProperties",
                   "propertyNames", "minProperties", "maxProperties", "dependentRequired"}
VALUE_KEYWORDS = {"enum", "const"}
COMBINATOR_KEYWORDS = {"allOf", "anyOf", "oneOf", "not", "if", "then", "else"}
OPENAPI_META = {"nullable", "example", "externalDocs", "discriminator", "xml"}
X_OG = "x-og"

CONSTRAINT_KEYWORDS = (
    TYPE_KEYWORDS | NUMBER_KEYWORDS | STRING_KEYWORDS | ARRAY_KEYWORDS | OBJECT_KEYWORDS
    | VALUE_KEYWORDS | COMBINATOR_KEYWORDS | {"$ref"}
)

TYPE_NAMES = {"string", "number", "integer", "boolean", "object", "array", "null"}
CLAIM_KINDS = {"amount", "number", "percent", "date", "entity", "url", "email",
               "identifier", "count", "prose"}
X_OG_KEYS = {"kind", "currency", "vat", "scale", "match", "component", "optional",
             "multi", "josa", "skip", "source_format"}
CURRENCIES = {"KRW", "USD", "EUR", "JPY", "CNY", "GBP", "CHF"}
SCHEMA_VERSIONS = {"draft-07", "2019-09", "2020-12", "openapi-3.0", "openapi-3.1",
                   "http://json-schema.org/draft-07/schema#",
                   "https://json-schema.org/draft/2020-12/schema",
                   "https://json-schema.org/draft/2019-09/schema",
                   "http://json-schema.org/draft-04/schema#"}
OPENAPI_VERSIONS = {"openapi-3.0", "openapi-3.1"}

MAX_SCHEMA_DEPTH = 64
MAX_SCHEMA_NODES = 100_000
MAX_SCHEMA_BYTES = 2_000_000
MAX_PATTERN_LENGTH = 500


# ------------------------------------------------------------------ pattern safety
_QUANT_START = re.compile(r"[*+?]|\{\d+(?:,\d*)?\}")


def _skip_escape(text: str, index: int) -> int:
    return index + 2


def _group_spans(pattern: str) -> tuple[list[tuple[int, int]], int]:
    spans: list[tuple[int, int]] = []
    stack: list[int] = []
    max_depth = 0
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "\\":
            index = _skip_escape(pattern, index)
            continue
        if char == "[":
            index += 1
            while index < length and pattern[index] != "]":
                if pattern[index] == "\\":
                    index += 1
                index += 1
            index += 1
            continue
        if char == "(":
            stack.append(index)
            max_depth = max(max_depth, len(stack))
        elif char == ")":
            if stack:
                spans.append((stack.pop(), index))
        index += 1
    return spans, max_depth


def _split_top_level_alternation(content: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    index = 0
    length = len(content)
    while index < length:
        char = content[index]
        if char == "\\":
            current.append(content[index:index + 2])
            index += 2
            continue
        if char == "[":
            start = index
            index += 1
            while index < length and content[index] != "]":
                if content[index] == "\\":
                    index += 1
                index += 1
            index += 1
            current.append(content[start:index])
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        if char == "|" and depth == 0:
            parts.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def _has_ambiguous_alternation(content: str) -> bool:
    branches = _split_top_level_alternation(content)
    if len(branches) < 2:
        return False
    for index, left in enumerate(branches):
        for right_index, right in enumerate(branches):
            if index == right_index:
                continue
            if left == right or (right.startswith(left) and left):
                return True
    return False


def _content_has_quantifier_or_alt(content: str) -> bool:
    r"""M9: 그룹 안에서 '중첩 수량자'로 볼 것은 *무한* 수량자(*, +, {n,})뿐이다.

    고정 폭 `{3}`·`{1,3}`은 반복 횟수가 정해져 있어 바깥 수량자와 만나도
    지수 폭발하지 않는다. 예전에는 `(,\d{3})*` 같은 한국 금액 패턴을
    "중첩 수량자"로 오판해 정상 스키마를 exit 30으로 막았다.
    """
    depth = 0
    index = 0
    length = len(content)
    while index < length:
        char = content[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            index += 1
            while index < length and content[index] != "]":
                if content[index] == "\\":
                    index += 1
                index += 1
            index += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            if char in "*+":
                return True
            if char == "{" and re.match(r"\{\d+,\}", content[index:]):
                return True
        index += 1
    return _has_ambiguous_alternation(content)


def _quantifier_after(pattern: str, index: int) -> bool:
    if index >= len(pattern):
        return False
    char = pattern[index]
    if char in "*+?":
        return True
    return bool(re.match(r"\{\d+(?:,\d*)?\}", pattern[index:]))


#: One regex atom: class escape, escaped literal, character class, or a char.
_ATOM_RE = re.compile(r"\\[dDwWsS]|\\.|\[[^\]]*\]|.", re.DOTALL)


def _optional_chain_length(pattern: str) -> int:
    """Longest run of adjacent optional/repeatable atoms (`a?a?a?…`).

    Each `a?` can match empty, so N of them in a row before a required `a`
    give the engine 2^N ways to split the input — the short-pattern ReDoS the
    old screener let through. Four or more in a row is refused.
    """
    index = 0
    run = 0
    longest = 0
    while index < len(pattern):
        match = _ATOM_RE.match(pattern, index)
        if not match:
            index += 1
            continue
        atom = match.group(0)
        index = match.end()
        quantifier = ""
        if index < len(pattern) and pattern[index] in "?*+}":
            quantifier = pattern[index]
            index += 1
        elif pattern[index:index + 1] == "{":
            braced = re.match(r"\{\d*(?:,\d*)?\}", pattern[index:])
            if braced:
                quantifier = braced.group(0)
                index += len(quantifier)
        elif atom in ("^", "$") or atom.startswith("(?"):
            run = 0
            continue
        if quantifier in ("?", "*") or (quantifier.startswith("{0,")):
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return longest


def pattern_is_safe(pattern: str) -> tuple[bool, str]:
    """Static ReDoS gate. Returns (safe, reason). Never matches a value (PLAN §18.3)."""
    if not isinstance(pattern, str):
        return False, "pattern이 문자열이 아닙니다"
    if len(pattern) > MAX_PATTERN_LENGTH:
        return False, f"pattern 길이 {len(pattern)} > {MAX_PATTERN_LENGTH}"
    if "\\p{" in pattern or "\\P{" in pattern:
        return False, "\\p{...} 유니코드 클래스는 v1 미지원입니다([가-힣]로 바꾸세요)"
    if re.search(r"(?<!\\)\\[1-9]", pattern):
        return False, "역참조(\\1)는 ReDoS 위험이 있어 거부합니다"
    spans, max_depth = _group_spans(pattern)
    if max_depth >= 3:
        return False, f"그룹 중첩이 {max_depth}단입니다(3단 이상 거부)"
    for start, end in spans:
        content = pattern[start + 1:end]
        if _content_has_quantifier_or_alt(content) and _quantifier_after(pattern, end + 1):
            return False, "중첩 수량자(예: (a+)+)는 ReDoS 위험이 있어 거부합니다"
    if re.search(r"\{\d{3,},", pattern) and re.search(r"[*+]", pattern):
        return False, "대형 {n,} 반복 + 내부 수량자 조합은 거부합니다"
    chain = _optional_chain_length(pattern)
    if chain >= 4:
        return False, (
            f"인접한 선택적 반복이 {chain}개 연속입니다(예: a?a?a?) — "
            "지수적 백트래킹으로 검증이 멈출 수 있어 거부합니다. {0,3} 같은 범위로 바꾸세요"
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        return False, f"정규식 문법 오류: {exc}"
    return True, ""


# ------------------------------------------------------------------ schema validation
@dataclass
class CompiledSchema:
    root: object
    options: dict
    issues: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    schema_version: str = ""

    @property
    def ok(self) -> bool:
        return not any(i.severity is Severity.ERROR for i in self.issues)

    @property
    def uses_openapi(self) -> bool:
        version = self.schema_version
        return version in OPENAPI_VERSIONS or self.options.get("compat") == "openapi"

    @property
    def strict_integer_warning(self) -> bool:
        return "2020-12" in self.schema_version or "2019-09" in self.schema_version

    def resolve(self, ref: str):
        if ref == "#":
            return True, self.root
        if not ref.startswith("#"):
            return False, None
        return pointer.get(self.root, ref[1:])

    def x_og(self, pointer_str: str) -> dict | None:
        found, node = pointer.get(self.root, pointer_str)
        if found and isinstance(node, dict):
            value = node.get(X_OG)
            if isinstance(value, dict):
                return value
        return None


class _SchemaChecker:
    def __init__(self, options: dict):
        self.options = options
        self.issues: list[Issue] = []
        self.nodes = 0
        self.saw_constraint = False
        self.open_objects: list[str] = []
        self.ref_siblings = False
        self.format_used = False

    def issue(self, code: str, pointer_str: str, message: str, hint: str = "",
              schema_pointer: str = "", evidence: dict | None = None) -> None:
        self.issues.append(Issue(
            code=code, stage=SCHEMA, severity=severity_of(code), pointer=pointer_str,
            schema_pointer=schema_pointer, message=message, hint=hint,
            evidence=evidence or {},
        ))

    def warn_unknown(self, keyword: str, pointer_str: str) -> None:
        if self.options.get("ignore_unknown_keywords") or self.options.get("lenient"):
            self.issue("W1_UNKNOWN_KEYWORD", pointer_str,
                       f"미지원 키워드 '{keyword}'를 관대 모드에서 무시했습니다.",
                       "파이프라인에서는 --lenient를 쓰지 마세요.", schema_pointer=pointer_str,
                       evidence={"keyword": keyword})
            return
        self.issue("OG140", pointer_str,
                   f"미지원 스키마 키워드 '{keyword}' — 이 도구는 모르는 제약을 통과시키지 않습니다.",
                   f"키워드를 지우거나 --ignore-unknown-keywords로 WARN 처리하세요.", schema_pointer=pointer_str,
                   evidence={"keyword": keyword})

    def walk(self, node: object, path: str, depth: int) -> None:
        self.nodes += 1
        if self.nodes > MAX_SCHEMA_NODES:
            self.issue("OG123", path, "스키마 노드 수가 예산(100,000)을 넘었습니다.")
            return
        if depth > MAX_SCHEMA_DEPTH:
            self.issue("OG123", path, f"스키마 깊이가 예산({MAX_SCHEMA_DEPTH})을 넘었습니다.")
            return
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            self.issue("OG141", path, "스키마는 객체 또는 boolean이어야 합니다.", schema_pointer=path)
            return

        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#"):
                self.issue("OG141", path, f"외부/형식이 잘못된 $ref입니다: {ref!r} (로컬 # 참조만 허용)",
                           schema_pointer=path)
            elif len(node) > 1:
                self.ref_siblings = True

        for keyword, value in node.items():
            location = f"{path}/{pointer.escape(keyword)}" if path else f"/{pointer.escape(keyword)}"
            if keyword == X_OG:
                self.check_x_og(value, location)
                continue
            if keyword in OPENAPI_META:
                if not self.openapi_allowed():
                    if keyword == "nullable":
                        self.issue("OG140", location,
                                   "'nullable'은 OpenAPI 확장입니다. --compat openapi 또는 $schema: openapi-3.0/3.1에서만 허용합니다.",
                                   schema_pointer=location)
                    else:
                        self.warn_unknown(keyword, location)
                continue
            if keyword in ANNOTATION_KEYWORDS:
                if keyword == "format":
                    self.format_used = True
                    if self.options.get("format_check"):
                        self.saw_constraint = True
                if keyword == "$schema":
                    self.check_schema_version(value, location)
                continue
            if keyword in REF_KEYWORDS:
                if keyword in ("$defs", "definitions"):
                    if not isinstance(value, dict):
                        self.issue("OG141", location, f"{keyword}는 객체여야 합니다.", schema_pointer=location)
                continue
            if keyword in CONSTRAINT_KEYWORDS:
                self.saw_constraint = True
                self.check_keyword(keyword, value, node, location)
                continue
            self.warn_unknown(keyword, location)

        # recurse
        for keyword in ("properties", "patternProperties", "$defs", "definitions"):
            child = node.get(keyword)
            if isinstance(child, dict):
                for name, subschema in child.items():
                    self.walk(subschema, f"{path}/{keyword}/{pointer.escape(name)}", depth + 1)
        for keyword in ("items", "additionalProperties", "contains", "propertyNames", "not",
                        "if", "then", "else"):
            if keyword in node and isinstance(node[keyword], (dict, bool)):
                self.walk(node[keyword], f"{path}/{keyword}" if path else f"/{keyword}", depth + 1)
        for keyword in ("prefixItems", "allOf", "anyOf", "oneOf"):
            child = node.get(keyword)
            if isinstance(child, list):
                for index, subschema in enumerate(child):
                    self.walk(subschema, f"{path}/{keyword}/{index}", depth + 1)

        if node.get("type") == "object" or "properties" in node:
            if "additionalProperties" not in node and "patternProperties" not in node:
                self.open_objects.append(path or "/")

    def openapi_allowed(self) -> bool:
        return self.options.get("compat") == "openapi" or bool(self.options.get("_openapi_schema"))

    def check_schema_version(self, value, location: str) -> None:
        if not isinstance(value, str) or value not in SCHEMA_VERSIONS:
            self.issue("OG408", location, f"$schema 버전을 모릅니다: {value!r}. subset 기준으로 계속합니다.",
                       schema_pointer=location)

    def check_x_og(self, value, location: str) -> None:
        if not isinstance(value, dict):
            self.issue("OG141", location, "x-og는 객체여야 합니다.", schema_pointer=location)
            return
        for key, item in value.items():
            if key not in X_OG_KEYS:
                self.issue("OG141", f"{location}/{key}", f"x-og에 모르는 키가 있습니다: {key}",
                           schema_pointer=location)
        kind = value.get("kind")
        if kind is not None and kind not in CLAIM_KINDS:
            self.issue("OG141", f"{location}/kind", f"x-og.kind가 잘못됐습니다: {kind!r}",
                       schema_pointer=location, evidence={"allowed": sorted(CLAIM_KINDS)})
        currency = value.get("currency")
        if currency is not None and currency not in CURRENCIES:
            self.issue("OG141", f"{location}/currency", f"x-og.currency가 잘못됐습니다: {currency!r}",
                       schema_pointer=location)
        if value.get("vat") not in (None, "included", "excluded", "exempt"):
            self.issue("OG141", f"{location}/vat", "x-og.vat은 included|excluded|exempt만 허용합니다.",
                       schema_pointer=location)
        if value.get("scale") not in (None, "auto", "fraction", "hundred"):
            self.issue("OG141", f"{location}/scale", "x-og.scale은 auto|fraction|hundred만 허용합니다.",
                       schema_pointer=location)
        if value.get("component") not in (None, "year", "month", "day", "hour", "minute"):
            self.issue("OG141", f"{location}/component",
                       "x-og.component는 year|month|day|hour|minute만 허용합니다.", schema_pointer=location)

    def check_keyword(self, keyword: str, value, node: dict, location: str) -> None:
        def bad(message: str) -> None:
            self.issue("OG141", location, message, schema_pointer=location,
                       evidence={"keyword": keyword})

        def is_number(candidate) -> bool:
            return isinstance(candidate, (int, float, Decimal)) and not isinstance(candidate, bool)

        if keyword == "type":
            names = value if isinstance(value, list) else [value]
            if not names or any(not isinstance(n, str) or n not in TYPE_NAMES for n in names):
                bad(f"type 값이 잘못됐습니다: {value!r} (허용: {sorted(TYPE_NAMES)})")
        elif keyword == "enum":
            if not isinstance(value, list):
                bad("enum은 배열이어야 합니다.")
            elif not value:
                bad("enum이 비었습니다.")
        elif keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
            if not is_number(value):
                bad(f"{keyword}은 수여야 합니다: {value!r}")
            elif keyword == "multipleOf" and Decimal(str(value)) <= 0:
                bad("multipleOf는 0보다 커야 합니다.")
        elif keyword in ("minLength", "maxLength", "minItems", "maxItems", "minProperties",
                         "maxProperties", "minContains", "maxContains"):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                bad(f"{keyword}은 0 이상의 정수여야 합니다: {value!r}")
        elif keyword == "pattern":
            if not isinstance(value, str):
                bad(f"pattern은 문자열이어야 합니다: {value!r}")
                return
            safe, reason = pattern_is_safe(value)
            if not safe and not self.options.get("allow_risky_pattern"):
                self.issue("OG141", location, f"위험한 pattern을 거부했습니다: {reason}",
                           hint="정규식을 단순화하거나, 정말 필요하면 --allow-risky-pattern을 쓰세요.",
                           schema_pointer=location, evidence={"pattern": value, "reason": reason})
        elif keyword == "required":
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                bad("required는 문자열 배열이어야 합니다.")
            elif len(set(value)) != len(value):
                bad("required에 중복 항목이 있습니다.")
        elif keyword in ("properties", "patternProperties", "$defs", "definitions"):
            if not isinstance(value, dict):
                bad(f"{keyword}는 객체여야 합니다.")
            elif keyword == "patternProperties":
                for pattern in value:
                    safe, reason = pattern_is_safe(pattern)
                    if not safe:
                        self.issue("OG141", f"{location}/{pointer.escape(pattern)}",
                                   f"patternProperties 키가 위험한 정규식입니다: {reason}",
                                   schema_pointer=location)
        elif keyword in ("items", "additionalProperties", "contains", "propertyNames", "not",
                         "if", "then", "else"):
            if not isinstance(value, (dict, bool)):
                if keyword == "items" and isinstance(value, list):
                    if not self.options.get("legacy_tuple_items"):
                        self.issue("OG140", location, "draft-04 튜플형 items는 --legacy-tuple-items 없이는 지원하지 않습니다.",
                                   schema_pointer=location)
                else:
                    bad(f"{keyword}는 스키마(객체/boolean)여야 합니다.")
        elif keyword in ("prefixItems", "allOf", "anyOf", "oneOf"):
            if not isinstance(value, list) or not value:
                bad(f"{keyword}는 비어 있지 않은 스키마 배열이어야 합니다.")
        elif keyword == "uniqueItems":
            if not isinstance(value, bool):
                bad("uniqueItems는 boolean이어야 합니다.")
        elif keyword == "dependentRequired":
            if not isinstance(value, dict) or any(
                not isinstance(k, str) or not isinstance(v, list)
                or any(not isinstance(x, str) for x in v)
                for k, v in value.items()
            ):
                bad("dependentRequired는 {키: [키...]} 형태여야 합니다.")
        elif keyword == "format":
            if not isinstance(value, str):
                bad("format은 문자열이어야 합니다.")


def compile_schema(schema: object, options: dict | None = None, *, raise_on_error: bool = False) -> CompiledSchema:
    opts = normalize(options)
    if isinstance(schema, bool):
        checker = _SchemaChecker(opts)
        checker.issue("OG143", "", "스키마 루트가 boolean입니다. 루트는 객체여야 합니다.")
        compiled = CompiledSchema(root=schema, options=opts, issues=checker.issues,
                                  stats={"nodes": 1})
        if raise_on_error:
            raise OutputGuardError("OG143", "스키마 루트가 boolean입니다")
        return compiled
    if not isinstance(schema, dict):
        checker = _SchemaChecker(opts)
        checker.issue("OG143", "", f"스키마 루트가 객체가 아닙니다: {type(schema).__name__}")
        if raise_on_error:
            raise OutputGuardError("OG143", "스키마가 객체가 아닙니다")
        return CompiledSchema(root=schema, options=opts, issues=checker.issues, stats={"nodes": 0})

    try:
        size = len(_json.dumps(schema, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        size = 0
    if size > MAX_SCHEMA_BYTES:
        checker = _SchemaChecker(opts)
        checker.issue("OG142", "", f"스키마 크기가 예산({MAX_SCHEMA_BYTES} bytes)을 넘었습니다.",
                      evidence={"bytes": size})
        return CompiledSchema(root=schema, options=opts, issues=checker.issues,
                             stats={"bytes": size})

    version = schema.get("$schema") if isinstance(schema.get("$schema"), str) else ""
    opts = dict(opts)
    opts["_openapi_schema"] = version in OPENAPI_VERSIONS
    checker = _SchemaChecker(opts)
    checker.walk(schema, "", 0)

    if not checker.saw_constraint:
        checker.issue("W1_VACUOUS_SCHEMA", "", "강제 가능한 제약이 하나도 없습니다(아무 값이나 통과).",
                      "type/required/additionalProperties를 추가하세요.")
    if checker.format_used and not opts.get("format_check"):
        checker.issue("W1_FORMAT_IGNORED", "", "format은 주석이며 --format-check일 때만 검사합니다.",
                      "정말 검사하려면 pattern을 쓰세요.")
    for path in checker.open_objects:
        checker.issue("W1_OPEN_OBJECT", path,
                      "객체 스키마에 additionalProperties가 없어 여분 필드가 무검증으로 통과합니다.",
                      "additionalProperties:false를 기본형으로 쓰세요.")
    if checker.ref_siblings and "draft-07" in version:
        checker.issue("W1_REF_SIBLINGS", "", "draft-07에서는 $ref 형제 키워드가 무시되지만 이 도구는 함께 적용합니다.")

    issues = sorted(checker.issues, key=Issue.sort_key)
    compiled = CompiledSchema(root=schema, options=opts, issues=issues,
                              stats={"nodes": checker.nodes}, schema_version=version)
    if raise_on_error and not compiled.ok:
        first = next(i for i in issues if i.severity is Severity.ERROR)
        raise OutputGuardError(first.code, first.message, {"pointer": first.pointer})
    return compiled


def compile_schema_stage(schema: object, options: dict | None = None):
    from .errors import StageResult

    compiled = compile_schema(schema, options)
    return compiled, StageResult.make(SCHEMA, compiled.issues, compiled.stats)


def audit_schema(compiled: CompiledSchema, provider: str = "none") -> dict:
    """schema-audit: which constraints the provider will silently drop (PLAN §4.5)."""
    from .codes import PROVIDER_RULES

    rules = PROVIDER_RULES.get(provider, PROVIDER_RULES["none"])
    enforced: dict[str, list[str]] = {}
    dropped: dict[str, list[str]] = {}
    rejected: dict[str, list[str]] = {}
    keywords_allowed = CONSTRAINT_KEYWORDS | ANNOTATION_KEYWORDS | OPENAPI_META

    def walk(node, path):
        if not isinstance(node, dict):
            return
        for keyword, value in node.items():
            if keyword not in keywords_allowed:
                continue

            def put(bucket, name):
                bucket.setdefault(name, []).append(path or "/")

            if keyword in rules["rejected"]:
                put(rejected, keyword)
            elif keyword in rules["dropped"]:
                put(dropped, keyword)
            else:
                put(enforced, keyword)
        for keyword in ("properties", "$defs", "definitions", "patternProperties"):
            child = node.get(keyword)
            if isinstance(child, dict):
                for name, sub in child.items():
                    walk(sub, f"{path}/{keyword}/{name}")
        for keyword in ("items", "additionalProperties", "contains", "not", "if", "then", "else"):
            walk(node.get(keyword), f"{path}/{keyword}")
        for keyword in ("prefixItems", "allOf", "anyOf", "oneOf"):
            child = node.get(keyword)
            if isinstance(child, list):
                for index, sub in enumerate(child):
                    walk(sub, f"{path}/{keyword}/{index}")

    walk(compiled.root, "")
    enforced.pop("$schema", None)
    return {
        "provider": provider,
        "enforced": enforced,
        "dropped": dropped,
        "rejected": rejected,
        "dropped_total": sum(len(v) for v in dropped.values()),
    }
