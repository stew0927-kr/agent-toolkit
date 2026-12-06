"""Stage 2 — source crosscheck engine (PLAN §5, §18.4).

One pass tokenizes each source (url > email > identifier > date > number,
longest match first) and *consumes* the matched span, so digits inside a phone
number, business number or date can never satisfy an amount claim. Claims are
then matched against that index, never by scanning the source again.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from . import dates, korenum
from .codes import severity_of
from .entities import email_equal, find_entities, identifier_present, parse_url, url_differences
from .errors import Issue, Severity, Stage, StageResult
from .options import normalize as normalize_options
from .textnorm import NormText, normalize as normalize_text, window

VALUES = Stage.VALUES

URL_TOKEN = re.compile(r"(?:https?)://[^\s<>\"'`]+", re.IGNORECASE)
EMAIL_TOKEN = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
ID_PATTERNS = [
    ("bizno", re.compile(r"\d{3}-\d{2}-\d{5}")),
    # M2: 공백·괄호·국가번호 표기도 하나의 식별자 토큰으로 소비한다.
    # (그러지 않으면 8051 같은 내부 숫자가 금액 claim을 만족시킨다)
    ("phone", re.compile(
        r"(?:\+?82[- ]?0?\d{1,2}[- ]?\d{3,4}[- ]?\d{4}"
        r"|\(0\d{1,2}\)\s*\d{3,4}[- ]?\d{4}"
        r"|0\d{1,2}[- ]\d{3,4}[- ]\d{4}"
        r"|\d{2,4}-\d{3,4}-\d{4})(?!\d)")),
    ("card", re.compile(r"\d{4}-?\d{4}-?\d{4}-?\d{4}(?!\d)")),
    ("account", re.compile(r"\d{3,6}-\d{2,6}-\d{4,8}")),
    ("invoice", re.compile(r"[A-Z]{1,}[-_]?\d{3,}(?:[-_]\d{1,6})*")),
    ("hashed", re.compile(r"#\d{3,}")),
]
#: 비금액 수량 단위 — 이 단위가 붙은 수는 금액 claim을 만족하지 못한다(PLAN §5.4.3).
QUANTITY_UNITS = frozenset(korenum.UNIT_WORDS)
SPACED_THOUSANDS = re.compile(r"\d{1,3}(?:[ \u00a0]\d{3})+")
#: 공백 구분 전화번호를 값싸게 미리 걸러낸다(모든 숫자 위치에서 4개 패턴을 돌리지 않게).
SPACED_PHONE_HINT = re.compile(r"\d{2,4}[ ]+\d{3,4}[ -]?\d{4}")
DATE_HINT = re.compile(r"\d{4}[-./_]\d|\d{1,2}[-./]\d|\d{4}\s*년|\d{1,2}\s*월|(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?!\d)")
VAT_PATTERNS = {
    "included": ("부가세 포함", "부가세포함", "vat 포함", "세금 포함", "부가세 포함가"),
    "excluded": ("부가세 별도", "부가세별도", "vat 별도", "세금 별도", "부가세 제외"),
    "exempt": ("면세", "부가세 면제", "영세율"),
}
NEGATION_WORDS = ("않", "없", "미달", "미만", "아니", "못", "제외", "반대",
                  "하락", "감소", "부족", "초과", "이하", "인하", "감액", "차감",
                  # M1(PLAN §18.11): 방향·부과 어휘. 부가세는 VAT 전용 검사(_vat_check)가
                  # 처리하므로 여기에 넣지 않는다(일반 문장의 '부가세 계산 예시'까지 REVIEW가 된다).
                  "할인", "인상", "증액", "공제", "선납", "예약금", "보증금",
                  "계약금", "잔금", "중도금", "배송비", "수수료")
ATTRIBUTION_WORDS = ("할인", "공제", "차감", "감액", "예약금", "보증금", "계약금",
                     "잔금", "중도금", "배송비", "수수료")
AMOUNT_POINTER_NAMES = {"amount", "price", "total", "subtotal", "unit_price", "합계", "총액",
                        "금액", "단가", "가격", "공급가액"}
COMPONENT_NAMES = {
    "year": "year", "연도": "year", "년": "year",
    "month": "month", "월": "month",
    "day": "day", "일": "day",
    "hour": "hour", "시": "hour",
    "minute": "minute", "분": "minute",
}


@dataclass
class SourceDoc:
    name: str
    raw: str
    norm: NormText
    format: str = "text"
    _prepared: tuple | None = None

    def prepared_entities(self):
        if self._prepared is None:
            from .entities import prepare_source

            self._prepared = prepare_source(self.norm.text)
        return self._prepared


@dataclass
class UrlToken:
    url: dict
    start: int
    end: int
    text: str


@dataclass
class TokenIndex:
    numbers: list = field(default_factory=list)
    dates: list = field(default_factory=list)
    urls: list = field(default_factory=list)
    emails: list = field(default_factory=list)
    identifiers: list = field(default_factory=list)
    number_by_value: dict = field(default_factory=dict)
    number_by_mantissa: dict = field(default_factory=dict)
    percent_by_value: dict = field(default_factory=dict)

    def _index_numbers(self) -> None:
        for token in self.numbers:
            bucket = self.percent_by_value if token.is_percent else self.number_by_value
            bucket.setdefault(token.value, []).append(token)
            if token.mantissa is not None:
                self.number_by_mantissa.setdefault(token.mantissa, []).append(token)

    def find_numbers(self, value, *, percent: bool = False):
        return (self.percent_by_value if percent else self.number_by_value).get(value, ())

    @classmethod
    def build(cls, norm: NormText, options: dict) -> "TokenIndex":
        text = norm.text
        index = cls()
        position = 0
        length = len(text)
        sino = korenum.SINO_ALL
        date_starters = set("오내모어그금작명다")
        id_kinds = {name for name, _ in ID_PATTERNS}
        # C2: 회계식 (1,000) · 증감 △/▲/− · '마이너스'를 토큰 시작 문자로 인정한다.
        # (인덱스가 부호를 건너뛰고 숫자만 토큰화하면 음수 표기를 양수로 비교하게 된다)
        signed_starters = "(\u25b3\u25b2\u25b5\u2212"
        while position < length:
            ch = text[position]
            is_digit = "0" <= ch <= "9"
            is_alpha = ch.isascii() and ch.isalpha()
            is_signed = ch in signed_starters or text.startswith("마이너스", position)
            if not (is_digit or is_alpha or ch in sino or ch in date_starters
                    or ch == "#" or ch in "\u20a9$\u00a5\u20ac" or is_signed or ch == "+"):
                position += 1
                continue
            candidates: list[tuple[int, int, str, object]] = []
            if is_digit or ch in date_starters:
                look = text[position:position + 16]
                has_separator = ("-" in look[:14] or "." in look or "/" in look or "_" in look)
                looks_date = (has_separator or "\ub144" in look or "\uc6d4" in look
                              or ":" in look[:6] or ch in date_starters)
            else:
                look = text[position:position + 16]
                looks_date = False

            if is_alpha and ch in "hH" and text.startswith("http", position):
                match = URL_TOKEN.match(text, position)
                if match:
                    candidates.append((match.end() - position, 0, "url", match))
            if (is_alpha or is_digit) and "@" in text[position:position + 60]:
                match = EMAIL_TOKEN.match(text, position)
                if match:
                    candidates.append((match.end() - position, 1, "email", match))
            if is_alpha and ch.isupper():
                match = ID_PATTERNS[4][1].match(text, position)  # invoice (A-1024)
                if match:
                    candidates.append((match.end() - position, 2, "invoice", match))
            if ch in "(+" or (is_digit and ("-" in look[:14] or SPACED_PHONE_HINT.match(look))):
                for name, pattern in ID_PATTERNS[:4]:
                    match = pattern.match(text, position)
                    if match:
                        candidates.append((match.end() - position, 2, name, match))
            if ch == "#":
                match = ID_PATTERNS[5][1].match(text, position)
                if match:
                    candidates.append((match.end() - position, 2, "hashed", match))
            if is_digit or ch in sino or is_signed:
                number_match = korenum.parse_number_at(text, position)
                if number_match is not None:
                    token, end = number_match
                    candidates.append((end - position, 4, "number", token))
            try_currency = (ch in "\u20a9$\u00a5\u20ac" or (is_alpha and ch.isupper()))
            for word, code in (korenum.CURRENCY_PREFIX if try_currency else ()):
                if text.startswith(word, position):
                    probe = position + len(word)
                    while probe < length and text[probe] == " ":
                        probe += 1
                    if probe < length and "0" <= text[probe] <= "9":
                        parsed = korenum.parse_number_at(text, probe)
                        if parsed is not None:
                            token, end = parsed
                            token.start = position
                            token.currency = token.currency or code
                            token.text = text[position:end]
                            candidates.append((end - position, 4, "number", token))
                    break
            if (is_digit or ch in date_starters) and looks_date and (
                    ch in date_starters or DATE_HINT.match(text, position)):
                date_match = dates.match_at(text, position, options)
                if date_match is not None:
                    token, end = date_match
                    candidates.append((end - position, 3, "date", token))

            if not candidates:
                position += 1
                continue
            candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
            size, _priority, kind, payload = candidates[0]
            end = position + size

            if kind == "url":
                text_value = payload.group(0).rstrip(".,;:)]}>'\"")
                parsed = parse_url(text_value)
                if parsed is not None:
                    index.urls.append(UrlToken(parsed, position, position + len(text_value), text_value))
                end = position + len(text_value)
            elif kind == "email":
                index.emails.append((payload.group(0), position, end))
            elif kind in id_kinds:
                index.identifiers.append((payload.group(0), kind, position, end))
            elif kind == "date":
                index.dates.append(payload)
                follow = _range_follow(text, end)
                if follow is not None:
                    second = dates.match_at(text, follow, options)
                    if second is not None and second[0].y is not None:
                        payload.range_role = "start"
                        second[0].range_role = "end"
                        index.dates.append(second[0])
                        end = second[1]
                    elif payload.mo is not None:
                        day_match = re.match(r"(\d{1,2})\s*일", text[follow:follow + 6])
                        if day_match:
                            day = int(day_match.group(1))
                            if 1 <= day <= 31:
                                payload.range_role = "start"
                                second_token = dates.DateToken(
                                    start=follow, end=follow + day_match.end(),
                                    text=day_match.group(0), y=payload.y, mo=payload.mo, d=day,
                                    year_given=payload.year_given, range_role="end",
                                )
                                second_token.invalid = (not dates._valid(second_token.y, second_token.mo, day)
                                                        if second_token.y else False)
                                index.dates.append(second_token)
                                end = second_token.end
            elif kind == "number":
                index.numbers.append(payload)
                follow = _range_follow(text, end)
                if follow is not None:
                    second = korenum.parse_number_at(text, follow)
                    if second is not None:
                        payload.range_role = "start"
                        second[0].range_role = "end"
                        index.numbers.append(second[0])
                        end = second[1]
            position = max(end, position + 1)
        index.numbers.sort(key=lambda token: token.start)
        index.dates.sort(key=lambda token: token.start)
        index._index_numbers()
        return index


def _range_follow(text: str, index: int) -> int | None:
    if index >= len(text):
        return None
    if text[index] not in "~-\u2013\u2014":
        return None
    probe = index + 1
    while probe < len(text) and text[probe] == " ":
        probe += 1
    if probe < len(text) and (text[probe].isdigit()):
        return probe
    return None


@dataclass
class MatchReport:
    issues: list = field(default_factory=list)
    matched: int = 0
    failed: int = 0
    reviewed: int = 0
    skipped: int = 0
    prose_skipped: int = 0


class Matcher:
    def __init__(self, sources: list[SourceDoc], options: dict):
        self.sources = sources
        self.options = options
        self.indexes = [(source, TokenIndex.build(source.norm, options)) for source in sources]
        self.used: set[int] = set()

    # ---------------------------------------------------------------- helpers
    def issue(self, code: str, pointer: str, message: str, *, evidence: dict | None = None,
              hint: str = "", severity: Severity | None = None) -> Issue:
        return Issue(code=code, stage=VALUES, severity=severity or severity_of(code),
                     pointer=pointer, message=message, evidence=evidence or {}, hint=hint)

    def _evidence(self, source: SourceDoc, start: int, end: int, **extra) -> dict:
        raw_start, raw_end = source.norm.span(start, end)
        evidence = {
            "token": source.norm.text[start:end],
            "raw_token": source.raw[raw_start:raw_end],
            "span": [raw_start, raw_end],
            "source": source.name,
        }
        evidence.update(extra)
        return evidence

    def _window(self, source: SourceDoc, start: int, end: int) -> str:
        radius = int(self.options.get("negation_window", 12))
        return window(source.norm.text, start, end, radius)

    # ---------------------------------------------------------------- entry
    def match(self, claim, value, pointer: str, out: MatchReport) -> None:
        kind = claim.kind
        if claim.skip or kind == "prose":
            out.skipped += 1
            out.prose_skipped += 1
            out.issues.append(self.issue(
                "I2_PROSE_SKIPPED", pointer,
                "산문 필드라 값 대조를 생략했습니다(auto).",
                evidence={"kind": kind},
                hint="필요하면 claims 파일에서 이 필드를 선언하세요.",
            ))
            return
        handler = {
            "amount": self._amount,
            "number": self._number,
            "count": self._count,
            "percent": self._percent,
            "date": self._date,
            "entity": self._entity,
            "url": self._url,
            "email": self._email,
            "identifier": self._identifier,
        }.get(kind)
        if handler is None:
            out.issues.append(self.issue("OG212", pointer, f"지원하지 않는 claim kind: {kind}"))
            out.failed += 1
            return
        issues = handler(claim, value, pointer)
        for issue in issues:
            out.issues.append(issue)
            if issue.severity is Severity.ERROR:
                out.failed += 1
            elif issue.severity is Severity.REVIEW:
                out.reviewed += 1
        if not any(issue.severity in (Severity.ERROR, Severity.REVIEW) for issue in issues):
            out.matched += 1

    def _expected_amount(self, claim, value, pointer: str) -> tuple[Decimal | None, list[Issue]]:
        token = korenum.parse_claim_amount(value)
        if token is None:
            return None, [self.issue("OG212", pointer, f"금액으로 해석할 수 없는 claim 값입니다: {value!r}",
                                     evidence={"value": str(value)})]
        return token.value, []

    def _range_issue(self, pointer: str, message: str, evidence: dict) -> list[Issue]:
        """`--range-policy`: endpoint(기본)=REVIEW · within=통과 · reject=ERROR."""
        policy = self.options.get("range_policy", "endpoint")
        if policy == "within":
            return []
        if policy == "reject":
            return [self.issue("W2_RANGE_ENDPOINT", pointer, message + " (--range-policy reject)",
                               evidence=evidence, severity=Severity.ERROR)]
        return [self.issue("W2_RANGE_ENDPOINT", pointer, message, evidence=evidence)]

    def _amount_candidates(self, index, value) -> list:
        # C1: 수량 단위(개/명/건/배/시간…)가 붙은 수는 금액이 아니다(PLAN §5.4.3).
        return [token for token in index.find_numbers(value) if token.unit not in QUANTITY_UNITS]

    # ---------------------------------------------------------------- amount
    def _amount(self, claim, value, pointer: str) -> list[Issue]:
        expected, issues = self._expected_amount(claim, value, pointer)
        if expected is None:
            return issues
        if abs(expected) > Decimal("1e15"):
            return [self.issue("OG216", pointer, f"물리적으로 불가능한 값입니다: {expected}",
                               evidence={"expected": str(expected)},
                               hint="단위(원/만원)를 확인하세요. 경(10^16) 이상은 v1 미지원입니다.")]
        matches = []
        total_matches = 0
        conflicts = False
        for source, index in self.indexes:
            bucket = self._amount_candidates(index, expected)
            if not bucket:
                continue
            total_matches += len(bucket)
            if not matches:
                matches.append((source, bucket[0]))
            if len(bucket) > 1 or len(matches) > 1:
                sample = bucket[:32]
                if len({(token.currency, token.multiplier, token.range_role) for token in sample}) > 1:
                    conflicts = True
        if total_matches > 1 and len(self.indexes) > 1:
            conflicts = True
        if matches:
            source, token = matches[0]
            self.used.add(id(token))
            result: list[Issue] = []
            evidence = self._evidence(source, token.start, token.end, expected=str(expected),
                                      found=str(token.value))
            if token.currency and claim.currency and token.currency != claim.currency:
                return [self.issue("OG203", pointer,
                                   f"통화 불일치: 원문 {token.currency}, 선언 {claim.currency}",
                                   evidence=evidence)]
            context = self._window(source, token.start, token.end)
            if token.range_role:
                result.extend(self._range_issue(pointer, "원문이 범위 표기이고 값이 끝점 중 하나입니다.",
                                                evidence))
            qualifiers = korenum.qualifiers_in(context)
            if qualifiers:
                result.append(self.issue("OG215", pointer,
                                         f"원문 한정어({', '.join(qualifiers)})가 출력에 없습니다.",
                                         evidence=dict(evidence, qualifiers=qualifiers),
                                         hint="한정어를 보존하거나 사람이 확인하세요."))
            if token.bad_commas:
                result.append(self.issue("W2_COMMAS_MALFORMED", pointer,
                                         "원문 콤마 표기가 올바르지 않습니다(1,00).", evidence=evidence))
            negations = [word for word in NEGATION_WORDS if word in context and word not in qualifiers]
            if negations:
                result.append(self.issue("W2_NEGATION_CONTEXT", pointer,
                                         "값 근처에 부정/방향 어휘가 있어 귀속을 확정할 수 없습니다.",
                                         evidence=dict(evidence, words=negations)))
            name = _leaf(pointer)
            attribution = [word for word in ATTRIBUTION_WORDS if word in context]
            if attribution and name in AMOUNT_POINTER_NAMES:
                result.append(self.issue("W2_VALUE_ATTRIBUTION", pointer,
                                         f"금액 문맥에 '{attribution[0]}'이 있어 가격이 아닐 수 있습니다.",
                                         evidence=dict(evidence, words=attribution)))
            if claim.vat:
                result.extend(self._vat_check(claim, source, token, pointer, evidence))
            if total_matches > 1:
                result.append(self.issue("W2_MULTIPLE_MATCHES", pointer,
                                         f"같은 값이 원문에 {total_matches}번 등장합니다.",
                                         evidence=dict(evidence, count=total_matches),
                                         severity=Severity.REVIEW if conflicts else None))
            if not result:
                return []
            return result
        return self._amount_miss(claim, expected, pointer)

    def _amount_miss(self, claim, expected: Decimal, pointer: str) -> list[Issue]:
        rounded = self._rounded_match(expected, pointer)
        if rounded is not None:
            return rounded
        for source, index in self.indexes:
            if expected != 0:
                for token in self._amount_candidates(index, -expected):
                    return [self.issue("OG205", pointer,
                                       f"부호 불일치: 원문 {token.value}, 출력 {expected}",
                                       evidence=self._evidence(source, token.start, token.end,
                                                               expected=str(expected), found=str(token.value)))]
            for token in self._amount_candidates(index, abs(expected)):
                if token.currency and claim.currency and token.currency != claim.currency:
                    return [self.issue("OG203", pointer,
                                       f"통화 불일치: 원문 {token.currency}, 선언 {claim.currency}",
                                       evidence=self._evidence(source, token.start, token.end))]
            for token in index.number_by_mantissa.get(abs(expected), ()):
                if token.unit in QUANTITY_UNITS:
                    continue
                if token.multiplier != 1 and token.value != expected:
                    return [self.issue("OG204", pointer,
                                       f"배수 미반영: 원문 {token.text}(={token.value}), 출력 {expected}",
                                       evidence=self._evidence(source, token.start, token.end,
                                                               expected=str(expected), found=str(token.value)),
                                       hint=f"배수({token.multiplier})를 반영했는지 확인하세요.")]
        tolerance = self.options.get("amount_tolerance") or Decimal(0)
        if tolerance > 0:
            for source, index in self.indexes:
                for token in index.numbers:
                    if token.is_percent or token.unit in QUANTITY_UNITS:
                        continue
                    if abs(token.value - expected) <= tolerance:
                        self.used.add(id(token))
                        return [self.issue("W2_ROUNDED", pointer,
                                           f"허용오차({tolerance}) 이내로 통과했습니다: 원문 {token.value} → {expected}",
                                           evidence=self._evidence(source, token.start, token.end,
                                                                   expected=str(expected),
                                                                   found=str(token.value), tolerance=str(tolerance)))]
        spaced = self._spaced_ambiguous(expected)
        if spaced is not None:
            source, match = spaced
            return [self.issue("W2_SPACE_AMBIGUOUS", pointer,
                               "원문에 공백으로 나뉜 천단위 표기가 있습니다(공백은 천단위 구분자가 아닙니다).",
                               evidence=self._evidence(source, match.start(), match.end(),
                                                       pattern=match.group(0)))]
        hint = "원문에 있는 값을 그대로 쓰세요."
        if expected >= Decimal("1e16"):
            hint = "경(10^16) 단위는 v1 미지원입니다."
        return [self.issue("OG201", pointer, f"금액/수가 원문에 없습니다: {expected}",
                           evidence={"expected": str(expected)}, hint=hint)]

    def _spaced_ambiguous(self, expected: Decimal):
        """M5: 공백 천단위는 *그 값과 같은 숫자*일 때만 REVIEW 근거로 삼는다.

        예전에는 모든 소스를 join해 찾아서, 무관한 '1 000'이 날조값 999999를
        REVIEW로 강등했다(FAIL이 사람 확인 큐로 내려가는 구멍).
        """
        target = abs(expected)
        for source, _index in self.indexes:
            for match in SPACED_THOUSANDS.finditer(source.norm.text):
                digits = match.group(0).replace(" ", "").replace("\u00a0", "")
                try:
                    value = Decimal(digits)
                except Exception:  # noqa: BLE001 - 숫자가 아니면 건너뛴다
                    continue
                if value == target:
                    return source, match
        return None

    def _rounded_match(self, expected: Decimal, pointer: str) -> list[Issue] | None:
        mode = self.options.get("rounding", "none")
        precision = int(self.options.get("precision", 0) or 0)
        if mode == "none" or precision <= 0:
            return None
        step = Decimal(10) ** precision
        for source, index in self.indexes:
            for token in index.numbers:
                if token.is_percent:
                    continue
                quotient = token.value / step
                if mode == "half-up":
                    rounded = (quotient + Decimal("0.5")).to_integral_value(rounding="ROUND_FLOOR") * step
                else:
                    rounded = quotient.to_integral_value(rounding="ROUND_HALF_EVEN") * step
                if rounded == expected:
                    self.used.add(id(token))
                    return [self.issue("W2_ROUNDED", pointer,
                                       f"반올림 허용으로 통과했습니다: 원문 {token.value} → {expected}",
                                       evidence=self._evidence(source, token.start, token.end,
                                                               expected=str(expected), found=str(token.value)))]
        return None

    def _vat_check(self, claim, source: SourceDoc, token, pointer: str, evidence: dict) -> list[Issue]:
        context = self._window(source, token.start, token.end).replace(" ", "")
        markers = VAT_PATTERNS.get(claim.vat, ())
        opposite = {"included": "excluded", "excluded": "included"}.get(claim.vat)
        for word in markers:
            if word.replace(" ", "") in context:
                return []
        if opposite:
            for word in VAT_PATTERNS.get(opposite, ()):
                if word.replace(" ", "") in context:
                    return [self.issue("OG218", pointer,
                                       f"부가세 표기 불일치: 원문 '{word}', 선언 vat={claim.vat}",
                                       evidence=dict(evidence, vat=claim.vat, found=word),
                                       hint="vat 옵션과 원문을 맞추세요.")]
        return [self.issue("W2_VAT_UNSPECIFIED", pointer,
                           "vat를 선언했지만 원문에서 부가세 표기를 찾지 못했습니다.",
                           evidence=dict(evidence, vat=claim.vat))]

    # ---------------------------------------------------------------- number
    def _number(self, claim, value, pointer: str) -> list[Issue]:
        expected, issues = self._expected_amount(claim, value, pointer)
        if expected is None:
            return issues
        for source, index in self.indexes:
            for token in index.find_numbers(expected):
                if True:
                    self.used.add(id(token))
                    result = []
                    evidence = self._evidence(source, token.start, token.end, expected=str(expected),
                                              found=str(token.value))
                    if token.range_role:
                        result.extend(self._range_issue(pointer, "원문이 범위 표기이고 값이 끝점입니다.",
                                                        evidence))
                    qualifiers = korenum.qualifiers_in(self._window(source, token.start, token.end))
                    if qualifiers:
                        result.append(self.issue("OG215", pointer,
                                                 f"원문 한정어({', '.join(qualifiers)})가 손실됐습니다.",
                                                 evidence=dict(evidence, qualifiers=qualifiers)))
                    return result
        component = self._component_for(claim, pointer)
        for source, index in self.indexes:
            for token in index.dates:
                parts = token.components()
                if component and parts.get(component) is not None and Decimal(parts[component]) == expected:
                    result = []
                    evidence = self._evidence(source, token.start, token.end, expected=str(expected),
                                              component=component)
                    if token.two_digit and component == "year":
                        result.append(self.issue("W2_TWO_DIGIT_YEAR", pointer,
                                                 "원문 연도가 2자리라 세기를 확정할 수 없습니다.", evidence=evidence))
                    if token.range_role:
                        result.extend(self._range_issue(pointer, "날짜 범위의 끝점 값입니다.", evidence))
                    return result
        if component is None:
            for source, index in self.indexes:
                for token in index.dates:
                    if expected in [Decimal(v) for v in token.components().values() if v is not None]:
                        return [self.issue("W2_CONTEXT_AMBIGUOUS", pointer,
                                           "날짜 구성요소로 보이는데 어느 필드인지 확정할 수 없습니다.",
                                           evidence={"expected": str(expected)},
                                           hint="x-og.component 또는 필드명(year/month/day)으로 명시하세요.")]
        else:
            return [self.issue("OG206", pointer,
                               f"날짜 구성요소({component})가 원문 날짜와 맞지 않습니다: {expected}",
                               evidence={"expected": str(expected), "component": component})]
        return self._amount_miss(claim, expected, pointer)

    def _component_for(self, claim, pointer: str) -> str | None:
        if claim.component:
            return claim.component
        return COMPONENT_NAMES.get(_leaf(pointer))

    def _count(self, claim, value, pointer: str) -> list[Issue]:
        expected, issues = self._expected_amount(claim, value, pointer)
        if expected is None:
            return issues
        for source, index in self.indexes:
            for token in index.numbers:
                if token.is_percent or token.currency:
                    continue
                if token.value == expected:
                    self.used.add(id(token))
                    return []
        return self._amount_miss(claim, expected, pointer)

    # ---------------------------------------------------------------- percent
    def _percent(self, claim, value, pointer: str) -> list[Issue]:
        expected, issues = self._expected_amount(claim, value, pointer)
        if expected is None:
            return issues
        candidates = []
        for source, index in self.indexes:
            seen = set()
            for value in (expected, expected * 100, expected / 100):
                for token in index.find_numbers(value, percent=True):
                    if id(token) in seen:
                        continue
                    seen.add(id(token))
                    candidates.append((source, token))
        for source, token in candidates:
            evidence = self._evidence(source, token.start, token.end, expected=str(expected),
                                      found=str(token.value))
            if claim.scale == "fraction" and token.value == expected * 100:
                self.used.add(id(token))
                return []
            if claim.scale == "hundred" and token.value == expected:
                self.used.add(id(token))
                return []
            if token.value == expected:
                self.used.add(id(token))
                return []
            if token.value == expected * 100 or expected == token.value * 100:
                return [self.issue("W2_PERCENT_SCALE", pointer,
                                   f"퍼센트 스케일을 확정할 수 없습니다: 원문 {token.value}, 출력 {expected}",
                                   evidence=evidence, hint="scale(fraction|hundred)을 명시하세요.")]
        return [self.issue("OG214", pointer, f"퍼센트가 원문에 없습니다: {expected}",
                           evidence={"expected": str(expected)})]

    # ---------------------------------------------------------------- date
    def _date(self, claim, value, pointer: str) -> list[Issue]:
        claim_date = dates.parse_date_value(value, self.options)
        if claim_date is None:
            return [self.issue("OG207", pointer, f"날짜로 해석할 수 없는 값입니다: {value!r}",
                               evidence={"value": str(value)})]
        if claim_date.invalid:
            return [self.issue("OG207", pointer, f"존재하지 않는 날짜입니다: {value}",
                               evidence={"value": str(value), "reason": "DATE_INVALID"})]
        if claim_date.ambiguous:
            return [self.issue("OG208", pointer, f"월/일 순서가 모호합니다: {value}",
                               evidence={"value": str(value)},
                               hint="--date-order mdy|dmy로 명시하세요.")]
        granularity = self.options.get("date_granularity", "day")
        best: list[Issue] | None = None
        for source, index in self.indexes:
            for token in index.dates:
                if token.relative:
                    if best is None:
                        best = [self.issue("W2_DATE_RELATIVE", pointer,
                                           "원문이 상대 날짜입니다.", evidence=self._evidence(source, token.start, token.end))]
                    continue
                matched = self._date_matches(claim_date, token, granularity)
                if matched is None:
                    continue
                result: list[Issue] = []
                evidence = self._evidence(source, token.start, token.end,
                                          expected=str(value), found=token.text)
                if token.invalid:
                    result.append(self.issue("OG207", pointer,
                                             f"원문의 날짜가 존재하지 않습니다: {token.text}", evidence=evidence))
                if token.ambiguous:
                    result.append(self.issue("OG208", pointer,
                                             f"원문의 월/일 순서가 모호합니다: {token.text}",
                                             evidence=evidence, hint="--date-order mdy|dmy로 명시하세요."))
                if token.two_digit and claim_date.year_given:
                    result.append(self.issue("W2_TWO_DIGIT_YEAR", pointer,
                                             "원문 연도가 2자리라 세기를 확정할 수 없습니다.", evidence=evidence))
                if claim_date.has_time and not token.has_time and (claim_date.hh or 0) + (claim_date.mi or 0) > 0:
                    # M6: 원문에 시각이 없으면 출력의 시각을 대조할 수 없다(0시 0분은 지정 없음으로 본다).
                    result.append(self.issue("W2_TIME_UNVERIFIED", pointer,
                                             "원문 날짜에 시각이 없어 출력의 시각을 확인할 수 없습니다.",
                                             evidence=dict(evidence, claim_time=f"{claim_date.hh or 0:02d}:{claim_date.mi or 0:02d}")))
                if not token.year_given and claim_date.y is not None:
                    result.append(self.issue("W2_DATE_YEAR_OMITTED", pointer,
                                             "원문에 연도가 없어 출력의 연도를 확인할 수 없습니다.", evidence=evidence))
                if token.range_role:
                    result.extend(self._range_issue(pointer, "원문이 기간 표기이고 값이 끝점입니다.", evidence))
                qualifiers = [word for word in dates.DATE_QUALIFIERS
                              if word in self._window(source, token.start, token.end)]
                if qualifiers:
                    result.append(self.issue("W2_DATE_QUALIFIER", pointer,
                                             f"날짜에 한정어('{qualifiers[0]}')가 붙어 있습니다.",
                                             evidence=dict(evidence, words=qualifiers)))
                if token.weekday and self.options.get("check_weekday"):
                    if token.y and token.mo and token.d:
                        weekday = "월화수목금토일"[__import__("datetime").date(token.y, token.mo, token.d).weekday()]
                        if weekday != token.weekday:
                            result.append(self.issue("OG207", pointer,
                                                     f"요일 불일치: 원문 ({token.weekday}), 실제 ({weekday})",
                                                     evidence=evidence))
                if not result:
                    return []
                best = result if best is None else best
        if best is not None:
            return best
        return [self.issue("OG206", pointer, f"날짜가 원문에 없습니다: {value}",
                           evidence={"expected": str(value)})]

    def _date_matches(self, claim, token, granularity: str) -> bool | None:
        if token.invalid:
            return None
        if token.has_time and claim.has_time:
            claim_instant = claim.instant()
            token_instant = token.instant()
            if claim_instant and token_instant and claim_instant == token_instant:
                return True
            if claim.tz_offset is not None and token.tz_offset is not None:
                # 오프셋을 둘 다 알면 순간으로 비교한다(같은 순간이 아니면 불일치).
                if claim_instant is not None and token_instant is not None:
                    return None
            elif (claim.hh or 0, claim.mi or 0) != (token.hh or 0, token.mi or 0):
                return None
        if claim.y is not None and token.y is not None and claim.y != token.y:
            return None
        if claim.mo is not None and token.mo is not None and claim.mo != token.mo:
            return None
        if granularity == "month":
            return claim.mo == token.mo
        if claim.d is not None and token.d is not None and claim.d != token.d:
            return None
        if token.d is None:
            return None
        if granularity == "minute" and claim.hh is not None and token.hh is not None:
            return claim.hh == token.hh and (claim.mi or 0) == (token.mi or 0)
        return True

    # ---------------------------------------------------------------- entity
    def _entity(self, claim, value, pointer: str) -> list[Issue]:
        text = str(value)
        for source, _index in self.indexes:
            occurrences = find_entities(text, source.norm.text, prepared=source.prepared_entities())
            if not occurrences:
                continue
            best = occurrences[0]
            if best.kind in ("exact", "josa", "space"):
                return []
            if best.kind == "abbrev":
                return [self.issue("W2_NAME_ABBREV", pointer,
                                   f"이름 약칭입니다: 원문 '{best.matched}', 출력 '{text}'",
                                   evidence=self._evidence(source, best.start, best.end, expected=text))]
            if best.kind == "partial":
                return [self.issue("W2_NAME_PARTIAL", pointer,
                                   f"원문에 이름의 일부만 있습니다: '{best.matched}'",
                                   evidence=self._evidence(source, best.start, best.end, expected=text))]
        return [self.issue("OG209", pointer, f"고유명사가 원문에 없습니다: {text}",
                           evidence={"expected": text})]

    # ---------------------------------------------------------------- url
    def _url(self, claim, value, pointer: str) -> list[Issue]:
        claim_url = parse_url(str(value))
        if claim_url is None:
            return [self.issue("OG210", pointer, f"URL로 해석할 수 없습니다: {value!r}")]
        for source, index in self.indexes:
            for token in index.urls:
                if token.url["host"] != claim_url["host"]:
                    continue
                differences = url_differences(claim_url, token.url)
                evidence = self._evidence(source, token.start, token.end, expected=str(value))
                if "host" in differences or "path" in differences or "query" in differences or "port" in differences:
                    return [self.issue("OG210", pointer,
                                       f"URL 불일치({', '.join(differences)}): 원문 {token.text}",
                                       evidence=evidence)]
                if claim_url["scheme"] and token.url["scheme"] and claim_url["scheme"] != token.url["scheme"]:
                    return [self.issue("W2_URL_SCHEME", pointer,
                                       f"스킴만 다릅니다: 원문 {token.url['scheme']}, 출력 {claim_url['scheme']}",
                                       evidence=evidence)]
                return []
        for source, _index in self.indexes:
            if find_entities(claim_url["host"], source.norm.text,
                             prepared=source.prepared_entities()):
                return [self.issue("W2_URL_SCHEME", pointer,
                                   "원문에는 스킴 없는 주소만 있습니다.",
                                   evidence={"expected": str(value), "host": claim_url["host"]})]
        return [self.issue("OG210", pointer, f"URL이 원문에 없습니다: {value}",
                           evidence={"expected": str(value)})]

    def _email(self, claim, value, pointer: str) -> list[Issue]:
        for source, _index in self.indexes:
            if email_equal(str(value), source.norm.text):
                return []
        return [self.issue("OG211", pointer, f"이메일이 원문에 없습니다: {value}")]

    def _identifier(self, claim, value, pointer: str) -> list[Issue]:
        text = str(value)
        for source, index in self.indexes:
            for token_text, _kind, start, end in index.identifiers:
                if token_text == text:
                    return []
            if identifier_present(text, source.norm.text) and len(text) >= 4:
                return []
        return [self.issue("OG211", pointer, f"식별자가 원문에 없습니다: {text}",
                           evidence={"expected": text})]


def _leaf(pointer: str) -> str:
    from .pointer import leaf_name

    return leaf_name(pointer)


def build_sources(source_text, options: dict, *, name: str = "source") -> list[SourceDoc]:
    if source_text is None:
        return []
    if isinstance(source_text, str):
        items = [(name, source_text)]
    elif isinstance(source_text, dict):
        items = list(source_text.items())
    else:
        items = [(f"{name}-{index + 1}", text) for index, text in enumerate(source_text)]
    out = []
    for item_name, raw in items:
        if raw is None:
            continue
        out.append(SourceDoc(name=str(item_name), raw=raw,
                             norm=normalize_text(raw, options.get("source_format", "text")),
                             format=options.get("source_format", "text")))
    return out


def crosscheck_document(document, claims, sources: list[SourceDoc], options: dict | None = None) -> StageResult:
    opts = normalize_options(options)
    from .errors import OutputGuardError

    if not sources:
        raise OutputGuardError("OG404", "2단에는 원문(--source)이 필요합니다")
    matcher = Matcher(sources, opts)
    report = MatchReport()
    nodes = 0
    stopped = False
    for claim in claims:
        if opts.get("stop_on_first") and report.failed:
            stopped = True
            break
        from . import pointer as ptr

        pairs = ptr.expand(document, claim.pointer)
        if not pairs:
            report.issues.append(Issue(code="OG212", stage=VALUES, severity=severity_of("OG212"),
                                       pointer=claim.pointer,
                                       message=f"claim 경로가 문서에 없습니다: {claim.pointer}",
                                       hint="경로를 확인하거나 optional:true를 쓰세요."))
            report.failed += 1
            continue
        if not claim.multi:
            pairs = pairs[:1]
        for pointer_str, value in pairs:
            nodes += 1
            if value is None and claim.optional:
                report.skipped += 1
                continue
            if value is None or value == "" or value == [] or value == {}:
                report.issues.append(Issue(code="OG213", stage=VALUES, severity=severity_of("OG213"),
                                           pointer=pointer_str,
                                           message="값이 비었습니다(null/빈 문자열) — 필수 claim입니다.",
                                           hint="값을 채우거나 optional:true를 쓰세요."))
                report.failed += 1
                continue
            matcher.match(claim, value, pointer_str, report)

    if opts.get("report_unused"):
        unused = 0
        for source, index in matcher.indexes:
            for token in index.numbers:
                if id(token) in matcher.used or token.is_percent:
                    continue
                report.issues.append(Issue(
                    code="OG217", stage=VALUES, severity=severity_of("OG217"),
                    pointer="", message=f"원문에만 있는 수입니다: {token.text}",
                    evidence=matcher._evidence(source, token.start, token.end)))
                unused += 1
                if unused >= 20:
                    break
    checked = report.matched + report.failed + report.reviewed
    if checked == 0:
        # 검사 0건은 claim 출처와 무관하게 PASS가 될 수 없다. 빈 claims 파일이나
        # --claims none 한 줄로 값 게이트 전체를 끌 수 있으면 안 된다.
        report.issues.append(Issue(
            code="W2_NOTHING_CHECKED", stage=VALUES,
            severity=Severity.REVIEW,
            pointer="", message="검사한 claim이 0건이라 아무것도 보증하지 못했습니다.",
            hint="claims를 선언하세요. 빈 claims/--claims none으로는 PASS가 될 수 없습니다.",
        ))
    issues = sorted(report.issues, key=Issue.sort_key)
    stats = {
        "claims": len(claims), "matched": report.matched, "failed": report.failed,
        "reviewed": report.reviewed, "skipped": report.skipped,
        "prose_skipped": report.prose_skipped, "nodes": nodes,
        "stopped": stopped,
        "tokens": sum(len(index.numbers) + len(index.dates) + len(index.urls) + len(index.identifiers)
                      for _source, index in matcher.indexes),
        "sources": len(sources),
    }
    return StageResult.make(VALUES, issues, stats)


def crosscheck(*, document, claims, source_text, options: dict | None = None) -> StageResult:
    opts = normalize_options(options)
    from .claims import parse_claims

    claim_list = parse_claims(claims) if not isinstance(claims, list) or (
        claims and not hasattr(claims[0], "kind")) else claims
    sources = build_sources(source_text, opts)
    return crosscheck_document(document, claim_list, sources, opts)
