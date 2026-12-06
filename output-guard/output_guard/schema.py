"""Stage 1 — JSON Schema subset validator (PLAN §4, §11.1).

Semantics deliberately chosen and documented in PLAN §4.2/§18.15:
- `true` is not an integer, `1.0` is not an integer (draft-07 meaning; W1_STRICT_INTEGER
  warns when the schema declares 2020-12),
- enum/const/uniqueItems equality is deep and type-aware (`1 == 1.0`, `true != 1`, `[] != {}`),
- nested boolean schemas: `true` accepts, `false` always fails (OG127).
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from .codes import severity_of
from .errors import Issue, Severity, Stage, StageResult
from .options import normalize
from .schemacompile import CompiledSchema, compile_schema

SCHEMA = Stage.SCHEMA
MAX_REF_DEPTH = 64
MAX_VALUE_NODES = 200_000


def _canon(node) -> tuple:
    """Canonical hashable form used for enum/const/uniqueItems equality."""
    if node is None:
        return ("null",)
    if isinstance(node, bool):
        return ("bool", node)
    if isinstance(node, int):
        return ("num", Decimal(node))
    if isinstance(node, Decimal):
        return ("num", node.normalize() if node == node.normalize() else node)
    if isinstance(node, float):
        return ("num", Decimal(str(node)))
    if isinstance(node, str):
        return ("str", node)
    if isinstance(node, (list, tuple)):
        return ("list", tuple(_canon(v) for v in node))
    if isinstance(node, dict):
        return ("dict", tuple(sorted((str(k), _canon(v)) for k, v in node.items())))
    return ("other", repr(node))


def _deep_equal(left, right) -> bool:
    left_c, right_c = _canon(left), _canon(right)
    if left_c[0] == "num" and right_c[0] == "num":
        return Decimal(left_c[1]) == Decimal(right_c[1])
    return left_c == right_c


def _type_of(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, (Decimal, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _matches_type(value, name: str) -> bool:
    if name == "integer":
        return type(value) is int
    if name == "number":
        return type(value) is int or isinstance(value, Decimal) or isinstance(value, float)
    if name == "boolean":
        return type(value) is bool
    if name == "string":
        return isinstance(value, str)
    if name == "array":
        return isinstance(value, list)
    if name == "object":
        return isinstance(value, dict)
    if name == "null":
        return value is None
    return False


def _decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _is_extend(char: str) -> bool:
    """Characters that attach to the previous grapheme."""
    if unicodedata.combining(char):
        return True
    code = ord(char)
    # Variation selectors (FE00-FE0F, E0100-E01EF) and ZWJ (200D).
    return 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF or code == 0x200D


def _length(text: str, mode: str = "codepoint") -> int:
    if mode == "grapheme":
        # Base character + combining marks / variation selectors / ZWJ join as
        # one user-perceived character. The old loop counted like `len()`.
        count = 0
        previous_zwj = False
        for char in text:
            if _is_extend(char) or previous_zwj:
                previous_zwj = char == "\u200d"
                continue
            count += 1
            previous_zwj = False
        return count
    return len(text)


def _valid_date_text(text: str) -> bool:
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not match:
        return False
    import datetime as _dt

    try:
        _dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return False
    return True


_FORMAT_CHECKS = {
    "time": re.compile(r"^\d{2}:\d{2}(:\d{2})?$"),
    "email": re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
    "uri": re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$"),
    "uuid": re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
}


class _Validator:
    def __init__(self, compiled: CompiledSchema):
        self.compiled = compiled
        self.options = compiled.options
        self.schema = compiled.root
        self.issues: list[Issue] = []
        self.stats = {"nodes": 0, "keywords": 0}

    # -------------------------------------------------------------- helpers
    def issue(self, code: str, path: str, message: str, spath: str = "",
              evidence: dict | None = None, hint: str = "") -> None:
        self.issues.append(Issue(
            code=code, stage=SCHEMA, severity=severity_of(code), pointer=path,
            schema_pointer=spath, message=message, hint=hint, evidence=evidence or {},
        ))

    def run(self, document) -> list[Issue]:
        self.check(document, self.schema, "", "", 0)
        return self.issues

    # -------------------------------------------------------------- core
    def check(self, node, schema, path: str, spath: str, depth: int) -> bool:
        self.stats["nodes"] += 1
        if self.stats["nodes"] > MAX_VALUE_NODES:
            self.issue("OG124", path, "검증 노드 수가 예산(200,000)을 넘었습니다.")
            return False
        if depth > MAX_REF_DEPTH:
            self.issue("OG123", spath or path, "스키마 참조 깊이가 예산(64)을 넘었습니다(순환 의심).")
            return False

        if schema is True:
            return True
        if schema is False:
            self.issue("OG127", path, "스키마가 false인 위치에는 어떤 값도 올 수 없습니다.", spath)
            return False
        if not isinstance(schema, dict):
            return True

        if self.compiled.uses_openapi and schema.get("nullable") is True and node is None:
            return True

        if isinstance(node, float) and (node != node or node in (float("inf"), float("-inf"))):
            self.issue("OG125", path, f"유한하지 않은 수입니다: {node}", spath)
            return False

        ok = True
        if "$ref" in schema:
            ref = schema["$ref"]
            found, target = self.compiled.resolve(ref) if isinstance(ref, str) else (False, None)
            if not found:
                self.issue("OG122", path, f"$ref 대상 없음: {ref!r}", spath)
                return False
            before = len(self.issues)
            ref_ok = self.check(node, target, path, ref, depth + 1)
            siblings = {k: v for k, v in schema.items() if k != "$ref"}
            if siblings:
                ref_ok = self.check(node, siblings, path, spath, depth) and ref_ok
            if len(self.issues) > before:
                ok = False
            if not ref_ok:
                ok = False

        if "type" in schema:
            names = schema["type"]
            names = names if isinstance(names, list) else [names]
            if "integer" in names and isinstance(node, Decimal) and node == node.to_integral_value() \
                    and self.compiled.strict_integer_warning:
                self.issue("W1_STRICT_INTEGER", path,
                           "2020-12는 1.0을 integer로 봅니다. 이 도구는 draft-07 의미로 엄격하게 봅니다.")
            if not any(_matches_type(node, name) for name in names):
                self.issue("OG101", path,
                           f"타입 불일치: 기대 {names}, 실제 {_type_of(node)}",
                           spath, {"expected": names, "found": _type_of(node)})
                return False
            self.stats["keywords"] += 1

        if "enum" in schema and isinstance(schema["enum"], list):
            if not any(_deep_equal(node, candidate) for candidate in schema["enum"]):
                self.issue("OG104", path, "값이 enum에 없습니다.", spath,
                           {"value": node, "enum": schema["enum"]})
                ok = False

        if "const" in schema:
            if not _deep_equal(node, schema["const"]):
                self.issue("OG105", path, "값이 const와 다릅니다.", spath,
                           {"value": node, "const": schema["const"]})
                ok = False

        if isinstance(node, bool):
            pass
        elif isinstance(node, (int, Decimal, float)):
            ok = self.check_number(node, schema, path, spath) and ok
        if isinstance(node, str):
            ok = self.check_string(node, schema, path, spath) and ok
        if isinstance(node, list):
            ok = self.check_array(node, schema, path, spath, depth) and ok
        if isinstance(node, dict):
            ok = self.check_object(node, schema, path, spath, depth) and ok

        ok = self.check_combinators(node, schema, path, spath, depth) and ok
        return ok

    # -------------------------------------------------------------- numbers
    def check_number(self, node, schema, path: str, spath: str) -> bool:
        ok = True
        value = _decimal(node)
        if type(node) is int and abs(node) > 2 ** 53:
            self.issue("W1_BIG_INTEGER", path, "|값| > 2^53 — JS 소비자에서 정밀도를 잃습니다.",
                       spath, {"value": node})
        if "minimum" in schema:
            bound = _decimal(schema["minimum"])
            if value < bound:
                self.issue("OG109", path, f"minimum 위반: {value} < {bound}", spath)
                ok = False
        if "maximum" in schema:
            bound = _decimal(schema["maximum"])
            if value > bound:
                self.issue("OG110", path, f"maximum 위반: {value} > {bound}", spath)
                ok = False
        if "exclusiveMinimum" in schema:
            bound = _decimal(schema["exclusiveMinimum"])
            if value <= bound:
                self.issue("OG111", path, f"exclusiveMinimum 위반: {value} <= {bound}", spath)
                ok = False
        if "exclusiveMaximum" in schema:
            bound = _decimal(schema["exclusiveMaximum"])
            if value >= bound:
                self.issue("OG111", path, f"exclusiveMaximum 위반: {value} >= {bound}", spath)
                ok = False
        if "multipleOf" in schema:
            divisor = _decimal(schema["multipleOf"])
            if divisor != 0:
                quotient = value / divisor
                if quotient != quotient.to_integral_value():
                    self.issue("OG112", path, f"multipleOf 위반: {value} % {divisor} ≠ 0", spath)
                    ok = False
        return ok

    # -------------------------------------------------------------- strings
    def check_string(self, node: str, schema, path: str, spath: str) -> bool:
        ok = True
        mode = self.options.get("length_mode", "codepoint")
        length = _length(node, mode)
        if "minLength" in schema and length < schema["minLength"]:
            self.issue("OG107", path, f"minLength 위반: {length} < {schema['minLength']} (코드포인트)",
                       spath, {"length": length})
            ok = False
        if "maxLength" in schema and length > schema["maxLength"]:
            self.issue("OG108", path, f"maxLength 위반: {length} > {schema['maxLength']} (코드포인트)",
                       spath, {"length": length})
            ok = False
        if "pattern" in schema and isinstance(schema["pattern"], str):
            pattern = schema["pattern"]
            if self.options.get("pattern_strict_end"):
                pattern = re.sub(r"(?<!\\)\$", r"\\Z", pattern)
            if len(node) > int(self.options.get("max_pattern_input", 10000)):
                self.issue("OG406", path,
                           f"pattern 적용 대상 문자열이 상한({self.options['max_pattern_input']})을 넘었습니다.",
                           spath)
                ok = False
            else:
                try:
                    if re.search(pattern, node, re.ASCII) is None:
                        self.issue("OG106", path, "pattern 불일치", spath,
                                   {"pattern": pattern, "value": node})
                        ok = False
                except re.error as exc:
                    self.issue("OG141", spath, f"pattern 실행 실패: {exc}", spath)
                    ok = False
        if self.options.get("format_check") and isinstance(schema.get("format"), str):
            fmt = schema["format"]
            bad = False
            if fmt in ("date", "date-time"):
                head = node.split("T")[0].split(" ")[0]
                bad = not _valid_date_text(head)
            else:
                checker = _FORMAT_CHECKS.get(fmt)
                if checker is not None:
                    bad = checker.match(node) is None
            if bad:
                self.issue("OG106", path, f"format 불일치: {fmt}", spath,
                           {"format": fmt, "value": node})
                ok = False
        return ok

    # -------------------------------------------------------------- arrays
    def check_array(self, node: list, schema, path: str, spath: str, depth: int) -> bool:
        ok = True
        if "minItems" in schema and len(node) < schema["minItems"]:
            self.issue("OG113", path, f"minItems 위반: {len(node)} < {schema['minItems']}", spath)
            ok = False
        if "maxItems" in schema and len(node) > schema["maxItems"]:
            self.issue("OG114", path, f"maxItems 위반: {len(node)} > {schema['maxItems']}", spath)
            ok = False
        prefix = schema.get("prefixItems")
        start = 0
        if isinstance(prefix, list):
            for index, subschema in enumerate(prefix):
                if index >= len(node):
                    break
                start = index + 1
                if not self.check(node[index], subschema, f"{path}/{index}", f"{spath}/prefixItems/{index}", depth + 1):
                    ok = False
        items = schema.get("items")
        if isinstance(items, list):  # draft-04 tuple form (only with --legacy-tuple-items)
            for index, subschema in enumerate(items):
                if index >= len(node):
                    break
                start = max(start, index + 1)
                if not self.check(node[index], subschema, f"{path}/{index}", f"{spath}/items/{index}", depth + 1):
                    ok = False
            if len(node) > len(items):
                additional = schema.get("additionalItems", True)
                for index in range(len(items), len(node)):
                    if not self.check(node[index], additional, f"{path}/{index}", f"{spath}/additionalItems", depth + 1):
                        ok = False
        elif items is not None:
            for index in range(start, len(node)):
                if not self.check(node[index], items, f"{path}/{index}", f"{spath}/items", depth + 1):
                    ok = False
        if schema.get("uniqueItems") is True:
            seen = {}
            for index, item in enumerate(node):
                key = _canon(item)
                if key in seen:
                    self.issue("OG115", path, f"uniqueItems 위반: /{seen[key]}와 /{index}가 같습니다.", spath,
                               {"first": seen[key], "second": index})
                    ok = False
                    break
                seen[key] = index
        if "contains" in schema:
            minimum = schema.get("minContains", 1)
            maximum = schema.get("maxContains")
            count = 0
            for index, item in enumerate(node):
                probe = _Probe(self, item, schema["contains"], f"{path}/{index}", f"{spath}/contains", depth + 1)
                if probe.valid():
                    count += 1
            if count < minimum or (maximum is not None and count > maximum):
                self.issue("OG116", path,
                           f"contains 위반: 조건 만족 {count}건 (min {minimum}, max {maximum})", spath)
                ok = False
        return ok

    # -------------------------------------------------------------- objects
    def check_object(self, node: dict, schema, path: str, spath: str, depth: int) -> bool:
        ok = True
        if "minProperties" in schema and len(node) < schema["minProperties"]:
            self.issue("OG117", path, f"minProperties 위반: {len(node)} < {schema['minProperties']}", spath)
            ok = False
        if "maxProperties" in schema and len(node) > schema["maxProperties"]:
            self.issue("OG118", path, f"maxProperties 위반: {len(node)} > {schema['maxProperties']}", spath)
            ok = False
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in node:
                    self.issue("OG102", path, f"필수 키 누락: {key}", spath, {"missing": key})
                    ok = False
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        pattern_properties = schema.get("patternProperties") if isinstance(schema.get("patternProperties"), dict) else {}
        matched_by_pattern: set[str] = set()
        for pattern, subschema in pattern_properties.items():
            try:
                compiled = re.compile(pattern, re.ASCII)
            except re.error:
                continue
            for key, value in node.items():
                if compiled.search(key):
                    matched_by_pattern.add(key)
                    if not self.check(value, subschema, f"{path}/{_escape(key)}",
                                      f"{spath}/patternProperties/{_escape(pattern)}", depth + 1):
                        ok = False
        for key, value in node.items():
            if key in properties:
                if not self.check(value, properties[key], f"{path}/{_escape(key)}",
                                  f"{spath}/properties/{_escape(key)}", depth + 1):
                    ok = False
            elif key in matched_by_pattern:
                continue
            elif "additionalProperties" in schema:
                additional = schema["additionalProperties"]
                if additional is False:
                    self.issue("OG103", path, f"additionalProperties:false 위반: '{key}'", spath,
                               {"property": key})
                    ok = False
                elif additional is not True:
                    if not self.check(value, additional, f"{path}/{_escape(key)}",
                                      f"{spath}/additionalProperties", depth + 1):
                        ok = False
        if "propertyNames" in schema:
            for key in node:
                probe = _Probe(self, key, schema["propertyNames"], f"{path}/{_escape(key)}",
                               f"{spath}/propertyNames", depth + 1)
                if not probe.valid():
                    self.issue("OG120", path, f"propertyNames 위반: '{key}'", spath, {"property": key})
                    ok = False
        dependent = schema.get("dependentRequired")
        if isinstance(dependent, dict):
            for key, needs in dependent.items():
                if key in node:
                    for needed in needs:
                        if needed not in node:
                            self.issue("OG119", path, f"dependentRequired 위반: '{key}'가 있으면 '{needed}'도 필요합니다.",
                                       spath, {"property": key, "missing": needed})
                            ok = False
        return ok

    # -------------------------------------------------------------- combinators
    def check_combinators(self, node, schema, path: str, spath: str, depth: int) -> bool:
        ok = True
        for keyword in ("allOf",):
            if isinstance(schema.get(keyword), list):
                for index, subschema in enumerate(schema[keyword]):
                    if not self.check(node, subschema, path, f"{spath}/{keyword}/{index}", depth + 1):
                        ok = False
        if isinstance(schema.get("anyOf"), list):
            results = [
                _Probe(self, node, subschema, path, f"{spath}/anyOf/{index}", depth + 1).valid()
                for index, subschema in enumerate(schema["anyOf"])
            ]
            if not any(results):
                self.issue("OG121", path, "anyOf: 어느 하위 스키마도 만족하지 못했습니다.", spath)
                ok = False
        if isinstance(schema.get("oneOf"), list):
            results = [
                _Probe(self, node, subschema, path, f"{spath}/oneOf/{index}", depth + 1).valid()
                for index, subschema in enumerate(schema["oneOf"])
            ]
            if sum(1 for r in results if r) != 1:
                self.issue("OG121", path,
                           f"oneOf: 정확히 하나가 만족해야 하는데 {sum(1 for r in results if r)}건입니다.", spath)
                ok = False
        if "not" in schema:
            if _Probe(self, node, schema["not"], path, f"{spath}/not", depth + 1).valid():
                self.issue("OG121", path, "not: 하위 스키마를 만족하면 안 됩니다.", spath)
                ok = False
        if "if" in schema:
            branch = "then" if _Probe(self, node, schema["if"], path, f"{spath}/if", depth + 1).valid() else "else"
            if branch in schema:
                if not self.check(node, schema[branch], path, f"{spath}/{branch}", depth + 1):
                    ok = False
        return ok


class _Probe:
    """Evaluate a subschema for validity without leaking its issues into the report."""

    def __init__(self, parent: _Validator, node, schema, path, spath, depth):
        self.parent = parent
        self.node = node
        self.schema = schema
        self.path = path
        self.spath = spath
        self.depth = depth

    def valid(self) -> bool:
        parent = self.parent
        saved = parent.issues
        parent.issues = []
        try:
            result = parent.check(self.node, self.schema, self.path, self.spath, self.depth)
            failures = [i for i in parent.issues if i.severity is Severity.ERROR]
            return bool(result) and not failures
        finally:
            parent.issues = saved


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def validate_document(compiled: CompiledSchema, document, options: dict | None = None) -> StageResult:
    validator = _Validator(compiled)
    issues = sorted(validator.run(document), key=Issue.sort_key)
    stats = dict(validator.stats)
    stats["schema_issues"] = len(compiled.issues)
    return StageResult.make(SCHEMA, issues, stats)


def validate(*, document, schema, options: dict | None = None) -> list[Issue]:
    opts = normalize(options)
    compiled = compile_schema(schema, opts)
    issues = list(compiled.issues)
    issues.extend(validate_document(compiled, document, opts).issues)
    return sorted(issues, key=Issue.sort_key)
