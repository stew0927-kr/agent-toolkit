"""부분 JSON 파서: raw_decode 연속 추출 + 미완성 꼬리 미리보기(A안).

외부 데이터(LLM 스트림)로 인한 비복구 크래시를 막는다(SG-A2): 깊은 중첩(``RecursionError``),
파이썬 정수 문자열 변환 한계를 넘는 리터럴(``ValueError``)은 ``PartialJSONError``로 매핑한다.
"""

from __future__ import annotations

import json
from typing import Any

from .errors import PartialJSONError
from .models import PartialJSONResult

# 파이썬 기본 int 변환 한계(4300자리)보다 훨씬 낮게 잡아 미리 거른다.
MAX_JSON_DEPTH = 256
MAX_INT_DIGITS = 4000


def _safe_json_loads(text: str) -> tuple[Any, bool]:
    """json.loads를 감싸 비복구 예외를 흡수한다. 반환: (값, 성공 여부)."""
    try:
        return json.loads(text), True
    except (json.JSONDecodeError, RecursionError, ValueError):
        return None, False


def _repair_json_prefix(fragment: str) -> Any:
    """미완성 JSON 조각의 열린 문자열/괄호를 닫아 미리보기 객체를 시도한다."""
    text = fragment.strip()
    if not text:
        return None
    # 먼저 그대로 시도
    value, ok = _safe_json_loads(text)
    if ok:
        return value

    # 상태 추적: 문자열 내부 여부, 이스케이프, 괄호 스택
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in text:
        if escape:
            escape = False
            continue
        if in_string:
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]"):
            if stack and stack[-1] == ch:
                stack.pop()

    candidate = text
    if escape:
        candidate = candidate[:-1]
    if in_string:
        candidate += '"'
    # 뒤의 불완전한 쉼표나 콜론 정리
    stripped = candidate.rstrip()
    if stripped.endswith(":"):
        candidate = stripped + "null"
    elif stripped.endswith(","):
        candidate = stripped[:-1]

    candidate += "".join(reversed(stack))
    value, ok = _safe_json_loads(candidate)
    return value if ok else None


class PartialJSONParser:
    """스트리밍 JSON 조각을 누적하며 완성 조각과 미완성 미리보기를 분리한다 (A안)."""

    def __init__(
        self,
        *,
        max_buffer_chars: int = 4 * 1024 * 1024,
        max_depth: int = MAX_JSON_DEPTH,
        max_int_digits: int = MAX_INT_DIGITS,
    ) -> None:
        self.max_buffer_chars = int(max_buffer_chars)
        self.max_depth = int(max_depth)
        self.max_int_digits = int(max_int_digits)
        self._buf: str = ""
        self._pieces: list[Any] = []
        self._decoder = json.JSONDecoder()
        self._finished: bool = False
        # 증분 스캔 상태(깊이/문자열/숫자 리터럴 길이)
        self._scan_depth = 0
        self._scan_in_string = False
        self._scan_escape = False
        self._scan_digits = 0

    def _guard(self, text: str) -> None:
        """새로 들어온 텍스트만 훑어 깊이·정수 리터럴 길이를 미리 제한한다(O(n))."""
        depth = self._scan_depth
        in_string = self._scan_in_string
        escape = self._scan_escape
        digits = self._scan_digits
        for ch in text:
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                digits = 0
                continue
            if ch == '"':
                in_string = True
                digits = 0
            elif ch in "[{":
                depth += 1
                digits = 0
                if depth > self.max_depth:
                    raise PartialJSONError(
                        f"JSON 중첩 깊이가 상한({self.max_depth})을 넘습니다",
                        code="SG-J002",
                    )
            elif ch in "]}":
                if depth > 0:
                    depth -= 1
                digits = 0
            elif ch.isdigit():
                digits += 1
                if digits > self.max_int_digits:
                    raise PartialJSONError(
                        f"정수 리터럴이 상한({self.max_int_digits}자리)을 넘습니다",
                        code="SG-J002",
                    )
            else:
                digits = 0
        self._scan_depth = depth
        self._scan_in_string = in_string
        self._scan_escape = escape
        self._scan_digits = digits

    def feed(self, text: str) -> PartialJSONResult:
        if not text:
            return self.snapshot()
        if len(self._buf) + len(text) > self.max_buffer_chars:
            raise PartialJSONError("PartialJSONParser 버퍼 상한 초과", code="SG-J003")
        self._guard(text)
        self._buf += text
        self._extract_complete(at_eof=False)
        return self.snapshot()

    def _extract_complete(self, *, at_eof: bool) -> None:
        pos = 0
        n = len(self._buf)
        while pos < n:
            while pos < n and self._buf[pos].isspace():
                pos += 1
            if pos >= n:
                break
            try:
                val, end = self._decoder.raw_decode(self._buf, pos)
            except json.JSONDecodeError:
                break
            except (RecursionError, ValueError) as exc:
                raise PartialJSONError(f"JSON 조각 해석 실패: {exc}", code="SG-J002") from exc
            # A안: 스칼라(숫자/True/False/null)가 버퍼 끝과 맞닿아 있으면
            # 다음 청크에서 이어질 수 있으므로(예: "123" + "456", "1e" + "3") EOF 전에는 보류!
            if not at_eof and end == n and not isinstance(val, (dict, list, str)):
                break
            self._pieces.append(val)
            pos = end
        if pos > 0:
            self._buf = self._buf[pos:]

    def finish(self) -> PartialJSONResult:
        self._finished = True
        self._extract_complete(at_eof=True)
        return self.snapshot()

    def snapshot(self) -> PartialJSONResult:
        tail = self._buf.strip()
        preview = _repair_json_prefix(tail) if tail else (self._pieces[-1] if self._pieces else None)
        is_complete = bool(self._pieces) and not tail
        is_strict = len(self._pieces) == 1 and not tail
        return PartialJSONResult(
            pieces=list(self._pieces),
            tail_raw=self._buf,
            preview=preview,
            is_complete=is_complete,
            is_strict=is_strict,
        )
