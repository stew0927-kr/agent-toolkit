"""Korean amount/number parser (PLAN §5.4).

Two-level accumulator: 만/억/조 are section boundaries, 천/백/십 are digit
values. Conflating them turns 3억5천만 into 8억 or 3,500만 (PLAN §5.4.2 table).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

SINO_DIGIT = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
SMALL_UNIT = {"천": 1000, "백": 100, "십": 10}
BIG_UNIT = {"만": 10000, "억": 10 ** 8, "조": 10 ** 12}
SINO_ALL = set(SINO_DIGIT) | set(SMALL_UNIT) | set(BIG_UNIT)

CURRENCY_WORDS = [
    ("KRW", "KRW"), ("USD", "USD"), ("JPY", "JPY"), ("EUR", "EUR"), ("CNY", "CNY"),
    ("GBP", "GBP"), ("CHF", "CHF"), ("달러", "USD"), ("유로", "EUR"), ("위안", "CNY"),
    ("파운드", "GBP"), ("프랑", "CHF"), ("원", "KRW"), ("엔", "JPY"),
    ("₩", "KRW"), ("￦", "KRW"), ("$", "USD"), ("¥", "JPY"), ("€", "EUR"),
]
CURRENCY_PREFIX = [("KRW", "KRW"), ("USD", "USD"), ("JPY", "JPY"), ("EUR", "EUR"),
                   ("CNY", "CNY"), ("GBP", "GBP"), ("CHF", "CHF"),
                   ("₩", "KRW"), ("￦", "KRW"), ("$", "USD"), ("¥", "JPY"), ("€", "EUR")]
PERCENT_WORDS = ["퍼센트", "프로", "%p", "%", "％"]
QUALIFIERS = ["반올림", "대략", "정도", "가량", "내외", "전후", "수준",
              "최소", "최저", "최대", "최고", "약", "거의", "이상", "이하", "초과", "미만"]
UNIT_WORDS = ["시간", "개", "명", "건", "배", "회", "번", "분", "년", "월", "일", "군데", "곳", "정"]


def _by_first(words):
    table = {}
    for item in words:
        word = item[0] if isinstance(item, tuple) else item
        table.setdefault(word[0], []).append(item)
    return table


CURRENCY_TABLE = _by_first(CURRENCY_WORDS)
PERCENT_TABLE = _by_first(PERCENT_WORDS)
UNIT_TABLE = _by_first(UNIT_WORDS)


def _match_suffix(text, position, table):
    if position >= len(text):
        return None
    for item in table.get(text[position], ()):
        word = item[0] if isinstance(item, tuple) else item
        if text.startswith(word, position):
            return item
    return None
DIGIT_RUN = re.compile(r"[0-9][0-9,]*")


@dataclass
class NumberToken:
    value: Decimal
    start: int
    end: int
    text: str
    currency: str | None = None
    is_percent: bool = False
    mantissa: Decimal | None = None
    multiplier: int = 1
    is_integer: bool = True
    bad_commas: bool = False
    unit: str | None = None
    range_role: str | None = None
    invalid: bool = False
    negative: bool = False

    def to_evidence(self) -> dict:
        out = {"token": self.text, "expected": str(self.value)}
        if self.currency:
            out["currency"] = self.currency
        if self.is_percent:
            out["percent"] = True
        if self.multiplier != 1:
            out["multiplier"] = self.multiplier
        return out


@dataclass
class Amount:
    value: Decimal
    currency: str | None = None
    is_percent: bool = False
    qualifiers: list = field(default_factory=list)
    start: int = 0
    end: int = 0
    text: str = ""


def _read_digits(text: str, index: int) -> tuple[Decimal | None, int, bool] | None:
    match = DIGIT_RUN.match(text, index)
    if not match:
        return None
    raw = match.group(0)
    bad = False
    if "," in raw:
        groups = raw.split(",")
        if any(len(group) != 3 for group in groups[1:]) or not (1 <= len(groups[0]) <= 3):
            bad = True
    digits = raw.replace(",", "")
    if not digits:
        return None
    end = match.end()
    if end < len(text) and text[end] == "." and end + 1 < len(text) and text[end + 1].isdigit():
        # decimal part (dates were already consumed by the tokenizer's priority rule)
        frac_end = end + 1
        while frac_end < len(text) and text[frac_end].isdigit():
            frac_end += 1
        digits = digits + "." + text[end + 1:frac_end]
        end = frac_end
    try:
        return Decimal(digits), end, bad
    except InvalidOperation:
        return None


def _read_sino(text: str, index: int) -> tuple[list, int] | None:
    tokens = []
    end = index
    while end < len(text) and text[end] in SINO_ALL:
        char = text[end]
        if char in SINO_DIGIT:
            tokens.append(("num", Decimal(SINO_DIGIT[char])))
        elif char in SMALL_UNIT:
            tokens.append(("small", SMALL_UNIT[char]))
        else:
            tokens.append(("big", BIG_UNIT[char]))
        end += 1
    if not tokens:
        return None
    return tokens, end


def _accumulate(tokens: list) -> tuple[Decimal, int, Decimal | None]:
    total = Decimal(0)
    acc = Decimal(0)
    digit: Decimal | None = None
    multiplier = 1
    for kind, value in tokens:
        if kind == "num":
            digit = value
        elif kind == "small":
            acc += (digit if digit is not None else Decimal(1)) * value
            digit = None
        else:  # big
            base = acc + (digit if digit is not None else (Decimal(1) if acc == 0 else Decimal(0)))
            total += base * value
            multiplier = value
            acc = Decimal(0)
            digit = None
    value = total + acc + (digit if digit is not None else Decimal(0))
    return value, multiplier, digit


def _read_scale_run(text: str, index: int, tokens: list, *, allow_space: bool) -> int:
    position = index
    while True:
        probe = position
        if allow_space:
            while probe < len(text) and text[probe] in (" ", "\n"):
                probe += 1
        if probe < len(text) and text[probe] in SMALL_UNIT:
            tokens.append(("small", SMALL_UNIT[text[probe]]))
            position = probe + 1
            continue
        if probe < len(text) and text[probe] in BIG_UNIT:
            tokens.append(("big", BIG_UNIT[text[probe]]))
            position = probe + 1
            continue
        if allow_space and probe > position and probe < len(text) and text[probe].isdigit():
            return position
        return position


def _starts_number(text: str, index: int) -> bool:
    if index >= len(text):
        return False
    if text[index] == "." and index + 1 < len(text) and text[index + 1].isdigit():
        return True
    return text[index].isdigit() or text[index] in SINO_ALL


def parse_number_at(text: str, index: int, *, allow_range: bool = True):
    """Parse one number at `index`. Returns (NumberToken, end)."""
    start = index
    length = len(text)
    negative = False
    paren = False

    if index >= length:
        return None
    char = text[index]

    if char == "(":
        probe = index + 1
        while probe < length and text[probe] == " ":
            probe += 1
        if _starts_number(text, probe):
            negative = True
            paren = True
            index = probe
        else:
            return None
    elif char in ("-", "\u2212") and index + 1 < length and _starts_number(text, index + 1):
        negative = True
        index += 1
    elif char in ("△", "▲", "▵"):
        negative = True
        index += 1
    elif text.startswith("마이너스", index):
        probe = index + len("마이너스")
        while probe < length and text[probe] == " ":
            probe += 1
        if _starts_number(text, probe):
            negative = True
            index = probe

    first_char = text[index] if index < length else ""
    tokens: list = []
    is_integer = True
    bad_commas = False

    if first_char == "." and index + 1 < length and text[index + 1].isdigit():
        frac_end = index + 1
        while frac_end < length and text[frac_end].isdigit():
            frac_end += 1
        tokens.append(("num", Decimal("0." + text[index + 1:frac_end])))
        is_integer = False
        index = frac_end
        index = _read_scale_run(text, index, tokens, allow_space=True)
    elif first_char.isdigit():
        read = _read_digits(text, index)
        if read is None:
            return None
        value, position, bad = read
        bad_commas = bad
        if "." in text[index:position]:
            is_integer = False
        tokens.append(("num", value))
        index = position
        before_run = index
        index = _read_scale_run(text, index, tokens, allow_space=True)
        had_unit = index != before_run
        # continue with further digit/sino chunks only after a scale unit (1,200만3천)
        while had_unit:
            probe = index
            while probe < length and text[probe] == " ":
                probe += 1
            if probe < length and text[probe].isdigit():
                read = _read_digits(text, probe)
                if read is None:
                    break
                value, position, bad = read
                bad_commas = bad_commas or bad
                tokens.append(("num", value))
                index = position
                before_run = index
                index = _read_scale_run(text, index, tokens, allow_space=True)
                had_unit = index != before_run
                continue
            if probe < length and text[probe] in SINO_ALL:
                read = _read_sino(text, probe)
                if read is None:
                    break
                sino_tokens, position = read
                tokens.extend(sino_tokens)
                before_run = position
                index = _read_scale_run(text, position, tokens, allow_space=True)
                had_unit = index != before_run or True
                continue
            break
    elif first_char in SINO_ALL:
        # A Sino numeral right after a Hangul letter is part of a word ("발행일", "계약일"),
        # not a number: otherwise "일 2026년" swallows the date that follows.
        if index > 0 and ("\uac00" <= text[index - 1] <= "\ud7a3"):
            return None
        read = _read_sino(text, index)
        if read is None:
            return None
        sino_tokens, index = read
        tokens.extend(sino_tokens)
        before_run = index
        index = _read_scale_run(text, index, tokens, allow_space=True)
        while True:
            probe = index
            while probe < length and text[probe] == " ":
                probe += 1
            if probe < length and text[probe].isdigit():
                read = _read_digits(text, probe)
                if read is None:
                    break
                value, position, bad = read
                bad_commas = bad_commas or bad
                tokens.append(("num", value))
                is_integer = False
                index = _read_scale_run(text, position, tokens, allow_space=True)
                continue
            if probe < length and text[probe] in SINO_ALL:
                read = _read_sino(text, probe)
                if read is None:
                    break
                sino_tokens, position = read
                tokens.extend(sino_tokens)
                index = _read_scale_run(text, position, tokens, allow_space=True)
                continue
            break
    else:
        return None

    if not tokens:
        return None

    value, multiplier, last_digit = _accumulate(tokens)
    if last_digit is not None or any(kind == "small" for kind, _ in tokens):
        is_integer = is_integer and (value == value.to_integral_value())

    if negative:
        value = -value

    position = index
    currency = None
    is_percent = False
    unit = None

    # suffix: currency / percent / unit (one optional space before a currency word)
    probe = position
    while probe < length and text[probe] == " " and probe + 1 < length and (
        text[probe + 1] in "원엔$₩¥€" or text[probe + 1:].startswith("KRW")
    ):
        probe += 1
    found_currency = _match_suffix(text, probe, CURRENCY_TABLE)
    if found_currency is not None:
        currency = found_currency[1]
        position = probe + len(found_currency[0])
    else:
        found_percent = _match_suffix(text, position, PERCENT_TABLE)
        if found_percent is not None:
            is_percent = True
            position += len(found_percent)
        else:
            found_unit = _match_suffix(text, position, UNIT_TABLE)
            if found_unit is not None:
                # UNIT_TABLE 값은 문자열이다(과거에는 [0]으로 첫 글자만 집어 '시'가 됐다).
                unit = found_unit
                position += len(found_unit)
    if paren:
        close = text.find(")", position)
        if close == -1 or close > position + 3:
            return None
        position = close + 1

    mantissa = value / Decimal(multiplier) if multiplier != 1 else value
    token = NumberToken(
        value=value, start=start, end=position, text=text[start:position],
        currency=currency, is_percent=is_percent, mantissa=mantissa,
        multiplier=multiplier, is_integer=is_integer, bad_commas=bad_commas,
        unit=unit, negative=negative,
    )
    return token, position


def parse_amount(text: str) -> list[Amount]:
    """Parse every amount in `text` (public API, PLAN §9)."""
    out: list[Amount] = []
    index = 0
    while index < len(text):
        parsed = parse_number_at(text, index)
        if parsed is None:
            index += 1
            continue
        token, end = parsed
        out.append(Amount(value=token.value, currency=token.currency,
                          is_percent=token.is_percent, start=token.start, end=token.end,
                          text=text[token.start:token.end]))
        index = max(end, index + 1)
    return out


def parse_claim_amount(value) -> NumberToken | None:
    """Parse a claim value (JSON number or Korean string like "130만원")."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        # M4: float는 str()을 거쳐 Decimal로 (0.1 이진 오차를 들이지 않는다)
        decimal_value = Decimal(str(value))
        return NumberToken(value=decimal_value, start=0, end=0, text=str(value),
                           mantissa=decimal_value, multiplier=1,
                           is_integer=float(value).is_integer())
    if isinstance(value, (int, Decimal)):
        decimal_value = Decimal(value) if not isinstance(value, Decimal) else value
        return NumberToken(value=decimal_value, start=0, end=0, text=str(value),
                           mantissa=decimal_value, multiplier=1,
                           is_integer=isinstance(value, int))
    if isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).strip()
        if not text:
            return None
        token = None
        match = re.match(r"^[+-]?[0-9][0-9,]*(\.[0-9]+)?[^0-9]*$", text)
        if match:
            parsed = parse_number_at(text, 0)
            if parsed is not None:
                candidate, end = parsed
                if end == len(text):
                    token = candidate
        if token is None:
            parsed = parse_number_at(text, 0)
            if parsed is not None:
                token = parsed[0]
        return token
    return None


def qualifiers_in(window_text: str) -> list[str]:
    found = []
    for word in QUALIFIERS:
        if word in window_text:
            found.append(word)
    return found
