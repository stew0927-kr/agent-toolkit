"""부분 JSON 파서: raw_decode 연속 추출 + 미완성 꼬리 미리보기(A안)."""

from __future__ import annotations

import json
from typing import Any

from .models import PartialJSONResult


def _repair_json_prefix(fragment: str) -> Any:
    """미완성 JSON 조각의 열린 문자열/괄호를 닫아 미리보기 객체를 시도한다."""
    text = fragment.strip()
    if not text:
        return None
    # 먼저 그대로 시도
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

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
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return None


class PartialJSONParser:
    """스트리밍 JSON 조각을 누적하며 완성 조각과 미완성 미리보기를 분리한다 (A안)."""

    def __init__(self, *, max_buffer_chars: int = 4 * 1024 * 1024) -> None:
        self.max_buffer_chars = int(max_buffer_chars)
        self._buf: str = ""
        self._pieces: list[Any] = []
        self._decoder = json.JSONDecoder()
        self._finished: bool = False

    def feed(self, text: str) -> PartialJSONResult:
        if not text:
            return self.snapshot()
        if len(self._buf) + len(text) > self.max_buffer_chars:
            raise ValueError("PartialJSONParser 버퍼 상한 초과")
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
