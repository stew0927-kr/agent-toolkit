"""순수 바이트 스트림 SSE 파서 (꼬리 보존, CR/LF 안전 분할, UTF-8 증분 디코더, 2 MiB 상한)."""

from __future__ import annotations

import codecs
from typing import Iterable, Iterator

from .errors import ProtocolError, TooManyEventsError
from .models import SSEEvent

DEFAULT_MAX_EVENT_BYTES = 2 * 1024 * 1024  # 2 MiB
_UTF8_BOM = b"\xef\xbb\xbf"


def sse_tail_kind(tail: bytes) -> str:
    """남아 있는 미완성 바이트의 성격 분류."""
    if not tail:
        return "empty"
    if tail in (b"\r", b"\n", b"\r\n"):
        return "trailing_newline"
    return "incomplete_event"


class SSEParser:
    """WHATWG EventSource 호환 바이트-단위 SSE 상태 기계."""

    def __init__(
        self,
        *,
        max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
        start_index: int = 0,
        last_event_id: str | None = None,
        max_events: int | None = None,
    ) -> None:
        if max_event_bytes <= 0:
            raise ValueError("max_event_bytes must be > 0")
        if max_events is not None and int(max_events) < 0:
            raise ValueError("max_events must be >= 0")
        self.max_event_bytes = int(max_event_bytes)
        # 0(또는 None)은 무제한(PLAN §9.2). 이 파서 인스턴스가 만든 이벤트 수로 센다.
        self.max_events: int | None = None if not max_events else int(max_events)
        self.events_seen: int = 0
        self.next_index = int(start_index)
        self.last_event_id: str | None = last_event_id
        self.saw_done: bool = False
        self.bytes_consumed: int = 0

        self._buf = bytearray()
        self._first_chunk = True
        # BOM 판정 전 선두 바이트 보류(청크 경계에서 BOM이 쪼개져도 잃지 않는다, SG-A7)
        self._bom_pending = b""
        self._bom_checked = False
        self._utf8 = codecs.getincrementaldecoder("utf-8")(errors="replace")

        # 현재 조립 중인 이벤트 필드
        self._event_name: str = ""
        self._data_lines: list[str] = []
        self._has_data: bool = False
        self._event_id: str | None = None
        self._has_id: bool = False
        self._retry: int | None = None
        self._event_raw_bytes: int = 0
        self._raw_lines: list[bytes] = []

    @property
    def pending_bytes(self) -> int:
        return len(self._buf) + self._event_raw_bytes

    def pending_tail(self) -> bytes:
        return b"".join(self._raw_lines) + bytes(self._buf)

    def reset_pending(self) -> None:
        """재연결 시 이전 연결의 미완성 버퍼·조립 중 이벤트를 비운다 (next_index/last_event_id 유지)."""
        self._buf.clear()
        self._first_chunk = True
        # 재연결 스트림은 BOM으로 다시 시작하지 않는다(선두 바이트 재판정 금지).
        self._bom_pending = b""
        self._bom_checked = True
        self._utf8 = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._reset_event()

    def _reset_event(self) -> None:
        self._event_name = ""
        self._data_lines.clear()
        self._has_data = False
        self._event_id = None
        self._has_id = False
        self._retry = None
        self._event_raw_bytes = 0
        self._raw_lines.clear()

    def _dispatch(self) -> SSEEvent | None:
        if self._has_id:
            self.last_event_id = self._event_id
        if not self._has_data:
            self._reset_event()
            return None
        data = "\n".join(self._data_lines)
        if data == "[DONE]":
            self.saw_done = True
            self._reset_event()
            return None
        if self.max_events is not None and self.events_seen >= self.max_events:
            raise TooManyEventsError(
                f"이벤트 수 상한({self.max_events})을 초과했습니다",
                code="SG-P005",
                detail={"max_events": self.max_events},
            )
        ev_name = self._event_name or "message"
        raw_sz = self._event_raw_bytes
        idx = self.next_index
        self.next_index += 1
        self.events_seen += 1
        ev = SSEEvent(
            index=idx,
            event=ev_name,
            data=data,
            id=self.last_event_id if self._has_id else None,
            retry=self._retry,
            raw_bytes=raw_sz,
            bytes_offset=self.bytes_consumed,
        )
        self._reset_event()
        return ev

    def _process_line(self, raw_line: bytes, line_with_eol: bytes) -> SSEEvent | None:
        self._event_raw_bytes += len(line_with_eol)
        self._raw_lines.append(line_with_eol)
        if self._event_raw_bytes > self.max_event_bytes:
            raise ProtocolError(
                f"SSE 이벤트 크기가 상한({self.max_event_bytes} bytes)을 초과했습니다",
                code="SG-P002",
            )
        if raw_line == b"":
            # 빈 줄 -> 이벤트 디스패치
            return self._dispatch()

        line = self._utf8.decode(raw_line, final=False)
        if line.startswith(":"):
            return None
        if ":" in line:
            field, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""

        if field == "event":
            self._event_name = value
        elif field == "data":
            self._data_lines.append(value)
            self._has_data = True
        elif field == "id":
            if "\x00" not in value:
                self._event_id = value
                self._has_id = True
        elif field == "retry":
            if value.isdigit():
                self._retry = int(value)
        return None

    def feed(self, chunk: bytes) -> list[SSEEvent]:
        """바이트 청크를 소비해 완성된 SSEEvent 목록을 반환한다."""
        if not chunk or self.saw_done:
            return []
        data = chunk
        if not self._bom_checked:
            buf = self._bom_pending + data
            if len(buf) < len(_UTF8_BOM) and _UTF8_BOM.startswith(buf):
                # BOM일 수도 있는 접두만 도착했다 → 다음 청크까지 보류
                self._bom_pending = buf
                return []
            if buf.startswith(_UTF8_BOM):
                buf = buf[len(_UTF8_BOM):]
            self._bom_pending = b""
            self._bom_checked = True
            data = buf
        self._first_chunk = False
        self._buf.extend(data)
        events: list[SSEEvent] = []

        pos = 0
        n = len(self._buf)
        while pos < n:
            cr_idx = self._buf.find(b"\r", pos)
            lf_idx = self._buf.find(b"\n", pos)
            if cr_idx == -1 and lf_idx == -1:
                break
            if lf_idx != -1 and (cr_idx == -1 or lf_idx < cr_idx):
                line = bytes(self._buf[pos:lf_idx])
                eol_len = 1
                end = lf_idx + 1
            else:
                # cr_idx found first
                if cr_idx + 1 >= n:
                    # CR이 버퍼의 마지막 바이트: 다음 바이트가 LF인지 기다린다!
                    break
                if self._buf[cr_idx + 1] == 0x0A:
                    eol_len = 2
                    end = cr_idx + 2
                else:
                    eol_len = 1
                    end = cr_idx + 1
                line = bytes(self._buf[pos:cr_idx])

            raw_with_eol = bytes(self._buf[pos:end])
            self.bytes_consumed += len(raw_with_eol)
            pos = end
            ev = self._process_line(line, raw_with_eol)
            if ev is not None:
                events.append(ev)
                if self.saw_done:
                    # [DONE] 이후 남은 버퍼는 버린다
                    pos = n
                    break

        if pos > 0:
            del self._buf[:pos]

        if self.pending_bytes > self.max_event_bytes:
            raise ProtocolError(
                f"SSE 미완성 버퍼가 상한({self.max_event_bytes} bytes)을 초과했습니다",
                code="SG-P002",
            )
        return events

    def finish(self) -> tuple[list[SSEEvent], str]:
        """스트림 EOF 시 호출. 남은 버퍼가 trailing_newline이면 비우고, 아니면 incomplete_event를 보고한다."""
        self._utf8.decode(b"", final=True)
        tail = self.pending_tail()
        kind = sse_tail_kind(tail)
        if kind == "trailing_newline":
            # 마지막 빈 줄 없이 개행 1개만 남았거나 빈 줄을 완성할 수 있는 경우
            if bytes(self._buf) == b"\r":
                self.bytes_consumed += 1
                self._process_line(b"", b"\r")
                self._buf.clear()
                ev = self._dispatch()
                return ([ev] if ev is not None else []), "empty"
            if self._has_data:
                ev = self._dispatch()
                self._buf.clear()
                return ([ev] if ev is not None else []), "empty"
            self._buf.clear()
            self._reset_event()
            return [], "empty"
        return [], kind


def iter_sse_events(chunks: Iterable[bytes], *, max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES) -> Iterator[SSEEvent]:
    """바이트 청크 이터러블에서 완성된 SSEEvent를 yield한다."""
    parser = SSEParser(max_event_bytes=max_event_bytes)
    for chunk in chunks:
        for ev in parser.feed(chunk):
            yield ev
    events, _ = parser.finish()
    for ev in events:
        yield ev
