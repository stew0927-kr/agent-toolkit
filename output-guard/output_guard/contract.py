"""Stage 3 — business contract rules (PLAN §6, §18.15 B7/B8/B13).

No `eval`: the condition AST is data, evaluated by a fixed interpreter.
Unknown rule types and empty path resolutions are failures, not skips (fail-closed).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from . import dates, pointer as ptr
from .codes import severity_of
from .errors import Issue, OutputGuardError, Severity, Stage, StageResult
from .options import normalize
from .textnorm import normalize_for_match

CONTRACT = Stage.CONTRACT
RULE_TYPES = {"sum", "percent_total", "date_order", "range", "unique", "required_non_empty",
              "forbidden_terms", "field_policy", "implies", "currency_consistency", "equals_field"}
OPS = {"eq", "ne", "gt", "ge", "lt", "le", "in", "not_in", "matches", "exists", "is_null",
       "is_empty", "len_ge", "len_le"}


# ------------------------------------------------------------------ values
def _decimal(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, Decimal)):
        return Decimal(value)
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _flat(value) -> str:
    return normalize_for_match(value)


def _is_empty(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


class _Evaluator:
    def __init__(self, document, options: dict):
        self.document = document
        self.options = options
        self.issues: list[Issue] = []
        self.stats = {"rules": 0, "failed": 0, "warned": 0, "paths": 0}

    def issue(self, code: str, message: str, *, rule_id: str = "", pointer_str: str = "",
              evidence: dict | None = None, severity: Severity | None = None, hint: str = "") -> None:
        self.issues.append(Issue(
            code=code, stage=CONTRACT, severity=severity or severity_of(code),
            pointer=pointer_str, rule_id=rule_id, message=message,
            evidence=evidence or {}, hint=hint,
        ))

    # -------------------------------------------------------------- paths
    def resolve(self, rule: dict, path, *, required: bool = True) -> list[tuple[str, object]]:
        rule_id = rule.get("id", "")
        if not isinstance(path, str):
            self.issue("OG312", f"경로가 문자열이 아닙니다: {path!r}", rule_id=rule_id)
            return []
        try:
            pairs = ptr.expand(self.document, path)
        except ptr.PathError as exc:
            self.issue("OG313", str(exc), rule_id=rule_id)
            return []
        self.stats["paths"] += len(pairs)
        if not pairs and required and not rule.get("allow_missing"):
            self.issue("OG309", f"규칙 경로가 0건입니다: {path}",
                       rule_id=rule_id, pointer_str=path,
                       hint="경로를 고치거나 allow_missing:true를 쓰세요.")
        elif not pairs and rule.get("allow_missing"):
            self.issue("OG309", f"규칙 경로가 0건입니다(allow_missing): {path}",
                       rule_id=rule_id, pointer_str=path, severity=Severity.WARN)
        return pairs

    def values(self, rule: dict, path) -> list:
        return [value for _p, value in self.resolve(rule, path)]

    def single(self, rule: dict, path, *, required: bool = True):
        pairs = self.resolve(rule, path, required=required)
        if not pairs:
            return None
        return pairs[0][1]

    # -------------------------------------------------------------- rules
    def run(self, contract) -> StageResult:
        if not isinstance(contract, dict):
            raise OutputGuardError("OG312", "계약 파일은 객체여야 합니다")
        version = contract.get("version", 1)
        if version != 1:
            raise OutputGuardError("OG312", f"계약 version을 모릅니다: {version}")
        if contract.get("fail_closed") is False:
            self.issue("W3_NOT_FAIL_CLOSED", "fail_closed:false — 계약이 열려 있습니다.",
                       hint="fail_closed를 켜세요.")
        rules = contract.get("rules", [])
        if not isinstance(rules, list):
            raise OutputGuardError("OG312", "rules는 배열이어야 합니다")
        if not rules:
            self.issue("W3_NO_RULES", "규칙이 0개입니다.",
                       severity=Severity.ERROR if self.options.get("strict") else Severity.WARN)
        seen = set()
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                self.issue("OG312", f"규칙이 객체가 아닙니다: {rule!r}")
                continue
            rule_id = rule.get("id")
            if not isinstance(rule_id, str) or not rule_id:
                self.issue("OG312", f"규칙 {index}에 id가 없습니다.")
                continue
            if rule_id in seen:
                self.issue("OG312", f"규칙 id가 중복됐습니다: {rule_id}", rule_id=rule_id)
                continue
            seen.add(rule_id)
            rule_type = rule.get("type")
            if rule_type not in RULE_TYPES:
                self.issue("OG308", f"미지원 규칙 타입입니다: {rule_type!r}", rule_id=rule_id,
                           hint="PLAN §6.3의 11개 타입만 v1에서 지원합니다.")
                continue
            self.stats["rules"] += 1
            before = len(self.issues)
            handler = getattr(self, f"_rule_{rule_type}")
            try:
                handler(rule, rule_id)
            except OutputGuardError as exc:
                self.issue(exc.code, exc.message, rule_id=rule_id)
            if any(i.severity is Severity.ERROR for i in self.issues[before:]):
                self.stats["failed"] += 1
            elif any(i.severity is Severity.WARN for i in self.issues[before:]):
                self.stats["warned"] += 1
        issues = sorted(self.issues, key=Issue.sort_key)
        return StageResult.make(CONTRACT, issues, dict(self.stats))

    def _severity(self, rule: dict) -> Severity:
        return Severity.WARN if rule.get("severity") == "warn" else Severity.ERROR

    def _fail(self, rule: dict, rule_id: str, code: str, message: str, **kwargs) -> None:
        kwargs.setdefault("severity", self._severity(rule))
        self.issue(code, message, rule_id=rule_id, **kwargs)

    # -------------------------------------------------------------- sum
    def _rule_sum(self, rule, rule_id):
        tolerance = _decimal(rule.get("tolerance", 0)) or Decimal(0)
        scale = _decimal(rule.get("scale", 1)) or Decimal(1)
        total = Decimal(0)
        count = 0
        for item in _as_terms(rule.get("sum_of")):
            path = item["path"]
            sign = item["sign"]
            for value in self.values(rule, path):
                number = _decimal(value)
                if number is None:
                    self._fail(rule, rule_id, "OG312",
                               f"sum 대상이 수가 아닙니다: {path} = {value!r}",
                               pointer_str=path)
                    continue
                total += number * sign
                count += 1
        equals = rule.get("equals")
        if "equals_path" in rule:
            equals = self.single(rule, rule["equals_path"])
        elif isinstance(equals, str) and equals.startswith("/"):
            # B7: `equals`는 리터럴, 경로는 `equals_path`. 기존 계약 파일 호환을 위해
            # 경로로 해석되는 문자열만 경로로 읽는다(리터럴 "/a" 같은 값은 드물다).
            found, target = ptr.get(self.document, equals)
            if found:
                equals = target
                self.stats["equals_path_compat"] = self.stats.get("equals_path_compat", 0) + 1
        target_number = _decimal(equals)
        if target_number is None:
            self._fail(rule, rule_id, "OG312", f"sum의 equals가 수가 아닙니다: {equals!r}")
            return
        expected = target_number * scale
        if count == 0:
            self._fail(rule, rule_id, "OG309", f"sum 대상이 0건입니다: {rule.get('sum_of')}")
            return
        difference = total - expected
        if abs(difference) > tolerance:
            self._fail(rule, rule_id, "OG301",
                       f"합계 불일치: 계산 {total} ≠ 기대 {expected} (차 {difference})",
                       pointer_str=rule.get("equals_path", ""),
                       evidence={"total": str(total), "expected": str(expected),
                                 "difference": str(difference), "count": count})
        elif tolerance and difference != 0:
            self.issue("W3_TOLERANCE_USED", f"허용오차로 통과했습니다(차 {difference}).",
                       rule_id=rule_id, severity=Severity.WARN)

    # -------------------------------------------------------------- percent_total
    def _rule_percent_total(self, rule, rule_id):
        tolerance = _decimal(rule.get("tolerance", 0)) or Decimal(0)
        total = Decimal(0)
        count = 0
        for path in rule.get("parts", []):
            for value in self.values(rule, path):
                number = _decimal(value)
                if number is None:
                    self._fail(rule, rule_id, "OG312", f"percent 대상이 수가 아닙니다: {path}")
                    continue
                total += number
                count += 1
        if count == 0:
            self._fail(rule, rule_id, "OG309", "percent_total 대상이 0건입니다.")
            return
        if abs(total - 100) > tolerance:
            self._fail(rule, rule_id, "OG310", f"구성비 합이 100이 아닙니다: {total}",
                       evidence={"total": str(total), "count": count})

    # -------------------------------------------------------------- date_order
    def _rule_date_order(self, rule, rule_id):
        start = self.single(rule, rule.get("start"))
        end = self.single(rule, rule.get("end"))
        if start is None or end is None:
            return
        start_date = dates.parse_date_value(str(start), self.options)
        end_date = dates.parse_date_value(str(end), self.options)
        if start_date is None or end_date is None:
            self._fail(rule, rule_id, "OG312",
                       f"date_order 대상이 날짜가 아닙니다: {start!r}, {end!r}")
            return
        start_key = (start_date.y or 0, start_date.mo or 0, start_date.d or 0)
        end_key = (end_date.y or 0, end_date.mo or 0, end_date.d or 0)
        allow_equal = rule.get("allow_equal", True)
        if start_key > end_key or (not allow_equal and start_key == end_key):
            self._fail(rule, rule_id, "OG302", f"날짜 순서 위반: {start} > {end}",
                       evidence={"start": str(start), "end": str(end)})

    # -------------------------------------------------------------- range
    def _rule_range(self, rule, rule_id):
        minimum = _decimal(rule.get("min")) if "min" in rule else None
        maximum = _decimal(rule.get("max")) if "max" in rule else None
        inclusive = rule.get("inclusive", True)
        for path, value in self.resolve(rule, rule.get("path")):
            number = _decimal(value)
            if number is None:
                self._fail(rule, rule_id, "OG312", f"range 대상이 수가 아닙니다: {path}")
                continue
            low_bad = minimum is not None and (number < minimum if inclusive else number <= minimum)
            high_bad = maximum is not None and (number > maximum if inclusive else number >= maximum)
            if low_bad or high_bad:
                self._fail(rule, rule_id, "OG307",
                           f"업무 범위 위반: {number} (min {minimum}, max {maximum})",
                           pointer_str=path, evidence={"value": str(number)})

    # -------------------------------------------------------------- unique
    def _rule_unique(self, rule, rule_id):
        seen = {}
        key_name = rule.get("key")
        for path, value in self.resolve(rule, rule.get("path")):
            if key_name and isinstance(value, dict):
                value = value.get(key_name)
            canon = _canon(value)
            if canon in seen:
                self._fail(rule, rule_id, "OG305", f"중복 값입니다: {value!r} ({seen[canon]}와 같음)",
                           pointer_str=path, evidence={"value": str(value), "first": seen[canon]})
            else:
                seen[canon] = path

    # -------------------------------------------------------------- required_non_empty
    def _rule_required_non_empty(self, rule, rule_id):
        for path in rule.get("paths", []):
            pairs = self.resolve(rule, path)
            if not pairs:
                continue
            for pointer_str, value in pairs:
                if _is_empty(value):
                    self._fail(rule, rule_id, "OG304", f"필수 값이 비었습니다: {path}",
                               pointer_str=pointer_str, evidence={"value": value})

    # -------------------------------------------------------------- forbidden_terms
    def _rule_forbidden_terms(self, rule, rule_id):
        terms = [str(term) for term in rule.get("terms", [])]
        if not terms:
            self._fail(rule, rule_id, "OG312", "forbidden_terms에 terms가 없습니다.")
            return
        paths = rule.get("paths") or [""]
        case_insensitive = bool(rule.get("case_insensitive", True))
        boundary = rule.get("boundary", "stem" if rule.get("token_boundary", True) else "substring")
        if boundary not in ("stem", "token", "substring"):
            self._fail(rule, rule_id, "OG312", f"forbidden_terms boundary가 잘못됐습니다: {boundary}")
            return
        for path in paths:
            items = self.resolve(self.document, "") if path in ("", None) else self.resolve(rule, path)
            for pointer_str, value in items:
                haystack = str(value)
                for term in terms:
                    if _term_found(haystack, term, boundary, case_insensitive):
                        self._fail(rule, rule_id, "OG303", f"금지어 발견: '{term}'",
                                   pointer_str=pointer_str,
                                   evidence={"term": term, "text": haystack[:80]})

    # -------------------------------------------------------------- field_policy
    def _rule_field_policy(self, rule, rule_id):
        null_policy = rule.get("null_policy", "error")
        zero_policy = rule.get("zero_policy", "allow")
        for path, value in self.resolve(rule, rule.get("path")):
            if value is None:
                if null_policy == "error":
                    self._fail(rule, rule_id, "OG304", f"null이 허용되지 않습니다: {path}",
                               pointer_str=path)
                elif null_policy == "empty_string":
                    self._fail(rule, rule_id, "OG304", f"null 대신 빈 문자열을 쓰세요: {path}",
                               pointer_str=path)
            elif value == "" and null_policy == "error":
                self._fail(rule, rule_id, "OG304", f"빈 문자열이 허용되지 않습니다: {path}",
                           pointer_str=path)
            elif zero_policy == "error" and _decimal(value) == 0:
                self._fail(rule, rule_id, "OG304", f"0이 허용되지 않습니다: {path}",
                           pointer_str=path)

    # -------------------------------------------------------------- implies
    def _rule_implies(self, rule, rule_id):
        condition = rule.get("if")
        conclusion = rule.get("then")
        if not isinstance(condition, dict) or not isinstance(conclusion, dict):
            self._fail(rule, rule_id, "OG312", "implies에는 if/then 조건 객체가 필요합니다.")
            return
        if self.condition(rule, condition, rule_id):
            if not self.condition(rule, conclusion, rule_id):
                self._fail(rule, rule_id, "OG306",
                           f"조건 위반: {_describe(condition)} 이면 {_describe(conclusion)} 이어야 합니다.",
                           pointer_str=conclusion.get("path", ""),
                           evidence={"if": condition, "then": conclusion})

    # -------------------------------------------------------------- currency_consistency
    def _rule_currency_consistency(self, rule, rule_id):
        expected = rule.get("expected")
        found = set()
        for path, value in self.resolve(rule, rule.get("path")):
            if isinstance(value, dict):
                currency = value.get("currency")
            else:
                currency = value
            if currency:
                found.add(str(currency))
        if expected:
            found.discard(str(expected))
        if len(found) > 0:
            self._fail(rule, rule_id, "OG311", f"통화가 혼재합니다: {sorted(found)}",
                       evidence={"currencies": sorted(found)})

    # -------------------------------------------------------------- equals_field
    def _rule_equals_field(self, rule, rule_id):
        left = self.single(rule, rule.get("left"))
        right = self.single(rule, rule.get("right"))
        if left is None or right is None:
            return
        mode = rule.get("normalize", "none")
        if mode == "flat":
            from .textnorm import collapse_spaces

            same = collapse_spaces(_flat(left)) == collapse_spaces(_flat(right))
        elif mode in ("space", "strip"):
            same = str(left).strip() == str(right).strip()
        else:
            same = _canon(left) == _canon(right)
        if not same:
            self._fail(rule, rule_id, "OG301", f"두 필드가 다릅니다: {left!r} ≠ {right!r}",
                       pointer_str=rule.get("left", ""),
                       evidence={"left": left, "right": right})

    # -------------------------------------------------------------- condition AST
    def condition(self, rule: dict, cond, rule_id: str) -> bool:
        if not isinstance(cond, dict):
            self.issue("OG312", f"조건이 객체가 아닙니다: {cond!r}", rule_id=rule_id)
            return False
        if "all" in cond:
            return all(self.condition(rule, item, rule_id) for item in cond["all"])
        if "any" in cond:
            return any(self.condition(rule, item, rule_id) for item in cond["any"])
        if "not" in cond:
            return not self.condition(rule, cond["not"], rule_id)
        path = cond.get("path")
        op = cond.get("op")
        if op not in OPS:
            self.issue("OG312", f"지원하지 않는 조건 연산자입니다: {op!r}", rule_id=rule_id)
            return False
        pairs = self.resolve(rule, path, required=False)
        value = pairs[0][1] if pairs else None
        # missing field: exists is the only operator that can be true
        if not pairs and op != "exists":
            return False
        if op == "exists":
            return bool(pairs) and not _is_empty(value)
        if op == "is_null":
            return value is None
        if op == "is_empty":
            return _is_empty(value)
        if "path2" in cond:
            other_pairs = self.resolve(rule, cond["path2"], required=False)
            if not other_pairs:
                return False
            expected = other_pairs[0][1]
        else:
            expected = cond.get("value")
        if op == "matches":
            # M8: 계약 정규식도 1단 pattern과 같은 ReDoS 정적 검사를 받아야 한다.
            from .schemacompile import pattern_is_safe

            if not isinstance(expected, str):
                self.issue("OG312", f"matches의 패턴이 문자열이 아닙니다: {expected!r}", rule_id=rule_id)
                return False
            safe, reason = pattern_is_safe(expected)
            if not safe:
                self.issue("OG312", f"계약 matches 패턴이 위험합니다: {reason}", rule_id=rule_id,
                           pointer_str=path if isinstance(path, str) else "",
                           evidence={"pattern": expected, "reason": reason})
                return False
            limit = int(self.options.get("max_pattern_input") or 10000)
            if len(str(value)) > limit:
                self.issue("OG406", f"matches 대상 문자열이 상한({limit})을 넘었습니다.",
                           rule_id=rule_id, pointer_str=path if isinstance(path, str) else "")
                return False
        if op in ("len_ge", "len_le"):
            # m7: 길이 비교 값이 수가 아니면 내부 예외(ERROR 50)가 아니라 설정 오류(OG312)다.
            try:
                int(expected)
            except (TypeError, ValueError):
                self.issue("OG312", f"{op}의 값이 정수가 아닙니다: {expected!r}", rule_id=rule_id)
                return False
        return _compare(value, op, expected)


def _as_terms(spec) -> list[dict]:
    if spec is None:
        return []
    if isinstance(spec, str):
        return [{"path": spec, "sign": Decimal(1)}]
    if isinstance(spec, list):
        out = []
        for item in spec:
            if isinstance(item, str):
                out.append({"path": item, "sign": Decimal(1)})
            elif isinstance(item, dict) and "path" in item:
                sign = Decimal(-1) if item.get("sign") in ("-", -1, "-1") else Decimal(1)
                out.append({"path": item["path"], "sign": sign})
        return out
    return []


def _canon(value) -> tuple:
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, Decimal)):
        return ("num", str(Decimal(value)))
    if isinstance(value, str):
        return ("str", value)
    if value is None:
        return ("null",)
    if isinstance(value, list):
        return ("list", tuple(_canon(v) for v in value))
    if isinstance(value, dict):
        return ("dict", tuple(sorted((str(k), _canon(v)) for k, v in value.items())))
    return ("other", repr(value))


def _compare(value, op: str, expected) -> bool:
    if op in ("eq", "ne"):
        left_num, right_num = _decimal(value), _decimal(expected)
        if left_num is not None and right_num is not None:
            same = left_num == right_num
        elif isinstance(value, bool) or isinstance(expected, bool):
            same = value is expected
        elif isinstance(value, (list, dict)) or isinstance(expected, (list, dict)):
            same = _canon(value) == _canon(expected)
        else:
            same = str(value) == str(expected)
        return same if op == "eq" else not same
    if op in ("gt", "ge", "lt", "le"):
        left_num, right_num = _decimal(value), _decimal(expected)
        if left_num is None or right_num is None:
            return False
        return {"gt": left_num > right_num, "ge": left_num >= right_num,
                "lt": left_num < right_num, "le": left_num <= right_num}[op]
    if op == "in":
        if not isinstance(expected, (list, tuple)):
            return False
        return any(_compare(value, "eq", item) for item in expected)
    if op == "not_in":
        return not _compare(value, "in", expected)
    if op == "matches":
        try:
            return re.search(str(expected), str(value)) is not None
        except re.error:
            return False
    if op == "len_ge":
        try:
            return len(value) >= int(expected)
        except (TypeError, ValueError):
            return False
    if op == "len_le":
        try:
            return len(value) <= int(expected)
        except (TypeError, ValueError):
            return False
    return False


KOREAN_ENDINGS = ("합니다", "했습니다", "됩니다", "입니다", "한다", "된다", "했다", "였다",
                  "이며", "이고", "적으로", "적인", "적", "성", "의", "이", "가", "은", "는",
                  "을", "를", "와", "과", "도", "만", "에", "로", "으로", "부터", "까지")


def _is_name_char(char: str) -> bool:
    return char.isalnum()


def _term_found(text: str, term: str, boundary: str, case_insensitive: bool) -> bool:
    haystack = normalize_for_match(text) if case_insensitive else str(text)
    needle = normalize_for_match(term) if case_insensitive else str(term)
    if not needle:
        return False
    if boundary == "substring":
        return needle in haystack
    start = 0
    while True:
        position = haystack.find(needle, start)
        if position == -1:
            return False
        end = position + len(needle)
        before_ok = position == 0 or not _is_name_char(haystack[position - 1])
        if boundary == "stem":
            # Korean is agglutinative: endings/josa may follow (최저가격, 무조건적)
            if before_ok:
                return True
        else:  # token (Korean endings still count as a boundary)
            rest = haystack[end:]
            after_ok = (not rest) or not _is_name_char(rest[0]) or any(
                rest.startswith(ending) for ending in KOREAN_ENDINGS)
            if before_ok and after_ok:
                return True
        start = position + 1


def _describe(cond: dict) -> str:
    if "all" in cond:
        return " and ".join(_describe(c) for c in cond["all"])
    if "any" in cond:
        return " or ".join(_describe(c) for c in cond["any"])
    if "not" in cond:
        return "not(" + _describe(cond["not"]) + ")"
    return f"{cond.get('path')} {cond.get('op')} {cond.get('value', cond.get('path2', ''))}"


def contract_check(*, document, contract, options: dict | None = None) -> StageResult:
    opts = normalize(options)
    evaluator = _Evaluator(document, opts)
    return evaluator.run(contract)


def contract_check_file(*, document, contract_path, options: dict | None = None) -> StageResult:
    from .jsonio import load_json_file

    return contract_check(document=document, contract=load_json_file(contract_path), options=options)
