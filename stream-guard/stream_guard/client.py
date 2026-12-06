"""http.client 기반 SSE 스트림 클라이언트: 단일 _read_events 루프, 취소 전파, gzip/deflate 폭탄 방어, 재연결."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import ssl
import time
from typing import Any, Callable, Iterator
import urllib.parse
import uuid
import zlib

from .cancel import CancelToken, Deadline
from .errors import (
    CancelError,
    DeadlineError,
    ProtocolError,
    StoreError,
    TransportError,
    UsageError,
)
from .models import SSEEvent, StreamResult, mask_url
from .sse import DEFAULT_MAX_EVENT_BYTES, SSEParser, sse_tail_kind
from .store import PartialStore, request_fingerprint

DEFAULT_MAX_DECODED_BYTES = 128 * 1024 * 1024  # 128 MiB
_READ_CHUNK_BYTES = 16 * 1024
_DECOMPRESS_STEP_BYTES = 64 * 1024


class _StreamDecompressor:
    """gzip / deflate 스트리밍 압축 해제기 (폭탄 방어: step 크기 제한 + 누적 상한)."""

    def __init__(self, encoding: str, max_decoded_bytes: int) -> None:
        self.encoding = (encoding or "").strip().lower()
        self.max_decoded_bytes = int(max_decoded_bytes)
        self.decoded_total = 0
        self._mode = "identity"
        self._z: Any = None
        self._raw_tried = False
        self._buf = bytearray()

        if self.encoding in ("", "identity"):
            self._mode = "identity"
        elif self.encoding == "gzip":
            self._mode = "gzip"
            self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif self.encoding == "deflate":
            self._mode = "deflate"
            self._z = None  # 첫 바이트 보고 zlib/raw 판정
        else:
            raise TransportError(f"지원하지 않는 Content-Encoding입니다: {encoding!r}", code="SG-T008")

    def _init_deflate(self, data: bytes) -> None:
        # RFC 1950 zlib 헤더 휴리스틱: CM=8 (0x08), (CMF*256+FLG) % 31 == 0
        if len(data) >= 2 and (data[0] & 0x0F) == 8 and ((data[0] << 8) | data[1]) % 31 == 0:
            self._z = zlib.decompressobj(zlib.MAX_WBITS)
            self._raw_tried = False
        else:
            self._z = zlib.decompressobj(-zlib.MAX_WBITS)
            self._raw_tried = True

    def feed(self, chunk: bytes) -> Iterator[bytes]:
        if not chunk:
            return
        if self._mode == "identity":
            self.decoded_total += len(chunk)
            if self.decoded_total > self.max_decoded_bytes:
                raise ProtocolError("디코딩 바이트 상한 초과", code="SG-P003")
            yield chunk
            return

        if self._mode == "deflate" and self._z is None:
            self._init_deflate(chunk)

        pending = chunk
        while pending:
            room = self.max_decoded_bytes - self.decoded_total
            if room <= 0:
                raise ProtocolError("압축 해제 바이트 상한 초과(폭탄 의심)", code="SG-P003")
            step = min(_DECOMPRESS_STEP_BYTES, room + 1)
            try:
                out = self._z.decompress(pending, step)
            except zlib.error as exc:
                if self._mode == "deflate" and not self._raw_tried and self.decoded_total == 0:
                    self._raw_tried = True
                    self._z = zlib.decompressobj(-zlib.MAX_WBITS)
                    try:
                        out = self._z.decompress(pending, step)
                    except zlib.error as exc2:
                        raise TransportError(f"deflate 압축 해제 실패: {exc2}", code="SG-T008") from exc2
                else:
                    raise TransportError(f"{self._mode} 압축 해제 실패: {exc}", code="SG-T008") from exc

            if out:
                self.decoded_total += len(out)
                if self.decoded_total > self.max_decoded_bytes:
                    raise ProtocolError("압축 해제 바이트 상한 초과(폭탄 의심)", code="SG-P003")
                yield out
            pending = self._z.unconsumed_tail
            if not pending and not out:
                break


def _cancellable_sleep(seconds: float, token: CancelToken | None, deadline: Deadline | None) -> None:
    if seconds <= 0:
        return
    step = min(seconds, 0.05)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if token is not None:
            token.raise_if_cancelled()
        if deadline is not None:
            deadline.raise_if_expired()
        time.sleep(min(step, max(0.0, end - time.monotonic())))


def _open_connection(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    socket_timeout: float,
    deadline: Deadline,
    token: CancelToken,
    max_redirects: int = 5,
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, str]:
    current_url = url
    cur_headers = dict(headers)
    cur_method = method.upper()
    cur_body = body

    for _ in range(max_redirects + 1):
        token.raise_if_cancelled()
        timeout = deadline.timeout_for(socket_timeout)
        parsed = urllib.parse.urlsplit(current_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise UsageError(f"http/https URL이 아닙니다: {mask_url(current_url)}", code="SG-U002")

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        if parsed.scheme == "https":
            ctx = ssl.create_default_context()
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                parsed.hostname, port, timeout=timeout, context=ctx
            )
        else:
            conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)

        def _abort_conn() -> None:
            try:
                conn.close()
            except Exception:
                pass

        token.on_cancel(_abort_conn)
        try:
            req_headers = {"Accept": "text/event-stream", "Accept-Encoding": "gzip, deflate", **cur_headers}
            if cur_body is not None and "Content-Type" not in {k.title(): v for k, v in req_headers.items()}:
                req_headers["Content-Type"] = "application/json"
            conn.request(cur_method, path, body=cur_body, headers=req_headers)
            resp = conn.getresponse()
        except Exception as exc:
            _abort_conn()
            token.raise_if_cancelled()
            deadline.raise_if_expired()
            raise TransportError(f"HTTP 연결 실패: {exc}", code="SG-T001") from exc

        if resp.status in (301, 302, 303, 307, 308):
            location = resp.getheader("Location")
            resp.close()
            conn.close()
            if not location:
                raise TransportError(f"리다이렉트 Location 누락 (HTTP {resp.status})", code="SG-T002")
            next_url = urllib.parse.urljoin(current_url, location)
            np = urllib.parse.urlsplit(next_url)
            if np.scheme not in ("http", "https"):
                raise TransportError(f"허용되지 않는 리다이렉트 스킴: {np.scheme}", code="SG-T002")
            if (np.hostname, np.port) != (parsed.hostname, parsed.port):
                for h in list(cur_headers):
                    if h.lower() in ("authorization", "cookie", "x-api-key"):
                        cur_headers.pop(h, None)
            if resp.status == 303:
                cur_method = "GET"
                cur_body = None
            current_url = next_url
            continue

        return conn, resp, current_url

    raise TransportError("리다이렉트 횟수 초과", code="SG-T002")


class _StreamState:
    def __init__(self, parser: SSEParser, last_event_id: str | None = None) -> None:
        self.parser = parser
        self.last_event_id = last_event_id
        self.seen_ids: set[str] = set()
        self.status: int = 0
        self.bytes_wire: int = 0
        self.bytes_decoded: int = 0
        self.events_count: int = 0
        self.skipped_events: int = 0
        self.reconnects: int = 0
        self.stop_reason: str = "DONE"
        self.complete: bool = False
        self.error: dict[str, Any] | None = None
        self.warnings: list[str] = []


def _read_events(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    socket_timeout: float,
    deadline: Deadline,
    token: CancelToken,
    state: _StreamState,
    max_reconnects: int = 0,
    max_decoded_bytes: int = DEFAULT_MAX_DECODED_BYTES,
    require_done: bool = False,
) -> Iterator[SSEEvent]:
    """iter_events와 fetch가 공유하는 단일 SSE 읽기/재연결/중복제거 루프."""
    attempt = 0
    while True:
        token.raise_if_cancelled()
        deadline.raise_if_expired()
        if attempt > 0:
            state.parser.reset_pending()
        req_headers = dict(headers)
        if state.last_event_id:
            req_headers["Last-Event-ID"] = state.last_event_id

        conn, resp, _ = _open_connection(
            url,
            method=method,
            headers=req_headers,
            body=body,
            socket_timeout=socket_timeout,
            deadline=deadline,
            token=token,
        )
        state.status = resp.status
        try:
            if resp.status == 204:
                state.stop_reason = "DONE"
                state.complete = True
                return
            if resp.status >= 400:
                raise TransportError(f"HTTP 오류 상태: {resp.status} {resp.reason}", code="SG-T003")

            enc = resp.getheader("Content-Encoding") or ""
            decomp = _StreamDecompressor(enc, max_decoded_bytes=max_decoded_bytes)
            while True:
                token.raise_if_cancelled()
                deadline.raise_if_expired()
                if conn.sock is not None:
                    conn.sock.settimeout(deadline.timeout_for(socket_timeout))
                try:
                    raw = resp.read(_READ_CHUNK_BYTES)
                except Exception as exc:
                    token.raise_if_cancelled()
                    deadline.raise_if_expired()
                    raise TransportError(f"스트림 읽기 오류: {exc}", code="SG-T004") from exc
                if not raw:
                    break
                state.bytes_wire += len(raw)
                for decoded in decomp.feed(raw):
                    state.bytes_decoded += len(decoded)
                    for ev in state.parser.feed(decoded):
                        if ev.id is not None:
                            if ev.id in state.seen_ids:
                                state.skipped_events += 1
                                continue
                            state.seen_ids.add(ev.id)
                            state.last_event_id = ev.id
                        state.events_count += 1
                        yield ev
                    if state.parser.saw_done:
                        state.stop_reason = "DONE"
                        state.complete = True
                        return

            tail_events, tail_kind = state.parser.finish()
            for ev in tail_events:
                if ev.id is not None:
                    if ev.id in state.seen_ids:
                        state.skipped_events += 1
                        continue
                    state.seen_ids.add(ev.id)
                    state.last_event_id = ev.id
                state.events_count += 1
                yield ev

            if state.parser.saw_done or (tail_kind == "empty" and not require_done):
                state.stop_reason = "DONE"
                state.complete = True
                return

            # 미완성 꼬리 또는 require_done 미충족 EOF
            if attempt < max_reconnects and state.last_event_id is not None:
                attempt += 1
                state.reconnects += 1
                _cancellable_sleep(0.2 * attempt, token, deadline)
                continue
            state.stop_reason = "EOF"
            state.complete = False
            raise TransportError(
                f"스트림이 미완성 상태로 종료되었습니다 (tail={tail_kind})",
                code="SG-T006",
            )
        except TransportError:
            if attempt < max_reconnects and state.last_event_id is not None:
                attempt += 1
                state.reconnects += 1
                _cancellable_sleep(0.2 * attempt, token, deadline)
                continue
            raise
        finally:
            try:
                resp.close()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass


class StreamClient:
    """고수준 SSE 스트림 클라이언트."""

    def __init__(
        self,
        *,
        socket_timeout: float = 15.0,
        max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
        max_decoded_bytes: int = DEFAULT_MAX_DECODED_BYTES,
        state_dir: Path | None = None,
    ) -> None:
        self.socket_timeout = float(socket_timeout)
        self.max_event_bytes = int(max_event_bytes)
        self.max_decoded_bytes = int(max_decoded_bytes)
        self.store = PartialStore(state_dir)

    def iter_events(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        deadline_sec: float | None = None,
        token: CancelToken | None = None,
        max_reconnects: int = 0,
        require_done: bool = False,
    ) -> Iterator[SSEEvent]:
        tok = token or CancelToken()
        dl = Deadline(deadline_sec)
        parser = SSEParser(max_event_bytes=self.max_event_bytes)
        state = _StreamState(parser)
        yield from _read_events(
            url,
            method=method,
            headers=headers or {},
            body=body,
            socket_timeout=self.socket_timeout,
            deadline=dl,
            token=tok,
            state=state,
            max_reconnects=max_reconnects,
            max_decoded_bytes=self.max_decoded_bytes,
            require_done=require_done,
        )

    def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        deadline_sec: float | None = None,
        token: CancelToken | None = None,
        max_reconnects: int = 0,
        require_done: bool = False,
        run_id: str | None = None,
        save_partial: bool = True,
        resumed: bool = False,
        on_event: Callable[[SSEEvent], None] | None = None,
        text_extractor: Callable[[SSEEvent], str | None] | None = None,
    ) -> StreamResult:
        tok = token or CancelToken()
        dl = Deadline(deadline_sec)
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        fp = request_fingerprint(method, url, body)
        start_index = 0
        last_id: str | None = None
        prior_text = ""

        if save_partial:
            meta = self.store.ensure_run(rid, url=url, fingerprint=fp, resumed=resumed)
            if resumed:
                start_index = int(meta.get("next_index", 0))
                last_id = meta.get("last_event_id")
                prior_text, recovered = self.store.resume_text(rid)
                if recovered:
                    pass  # 경고는 결과에 추가

        parser = SSEParser(
            max_event_bytes=self.max_event_bytes,
            start_index=start_index,
            last_event_id=last_id,
        )
        state = _StreamState(parser, last_event_id=last_id)
        collected_texts: list[str] = [prior_text] if prior_text else []
        batch_events: list[SSEEvent] = []
        batch_text: list[str] = []

        def _flush_checkpoint(complete: bool, stop_reason: str) -> dict[str, Any]:
            if not save_partial:
                return {}
            if batch_events:
                self.store.append_events(rid, batch_events)
                batch_events.clear()
            if batch_text:
                self.store.append_text(rid, "".join(batch_text))
                batch_text.clear()
            return self.store.checkpoint(
                rid,
                events_count=state.events_count,
                next_index=parser.next_index,
                last_event_id=state.last_event_id,
                bytes_wire=state.bytes_wire,
                bytes_decoded=state.bytes_decoded,
                stop_reason=stop_reason,
                complete=complete,
            )
            return {}

        try:
            for ev in _read_events(
                url,
                method=method,
                headers=headers or {},
                body=body,
                socket_timeout=self.socket_timeout,
                deadline=dl,
                token=tok,
                state=state,
                max_reconnects=max_reconnects,
                max_decoded_bytes=self.max_decoded_bytes,
                require_done=require_done,
            ):
                if on_event is not None:
                    on_event(ev)
                extracted = text_extractor(ev) if text_extractor is not None else ev.data
                if extracted:
                    collected_texts.append(extracted)
                    batch_text.append(extracted)
                batch_events.append(ev)
                if save_partial and len(batch_events) >= 16:
                    _flush_checkpoint(False, "STREAMING")
        except CancelError as exc:
            state.stop_reason = "CANCELLED"
            state.complete = False
            state.error = exc.to_dict()
        except DeadlineError as exc:
            state.stop_reason = "DEADLINE"
            state.complete = False
            state.error = exc.to_dict()
        except ProtocolError as exc:
            state.stop_reason = "PROTOCOL"
            state.complete = False
            state.error = exc.to_dict()
        except TransportError as exc:
            if state.stop_reason != "EOF":
                state.stop_reason = "TRANSPORT"
            state.complete = False
            state.error = exc.to_dict()
        except StoreError as exc:
            state.stop_reason = "STORE"
            state.complete = False
            state.error = exc.to_dict()

        final_meta: dict[str, Any] = {}
        if save_partial:
            try:
                final_meta = _flush_checkpoint(state.complete, state.stop_reason)
            except StoreError as exc:
                state.stop_reason = "STORE"
                state.complete = False
                state.error = exc.to_dict()

        return StreamResult(
            run_id=rid if save_partial else None,
            url_masked=mask_url(url),
            status=state.status,
            stop_reason=state.stop_reason,
            complete=state.complete,
            events=state.events_count,
            reconnects=state.reconnects,
            last_event_id=state.last_event_id,
            bytes_wire=state.bytes_wire,
            bytes_decoded=state.bytes_decoded,
            text_bytes=int(final_meta.get("text_bytes", 0)),
            text_sha256=str(final_meta.get("text_sha256", "")),
            text_extracted="".join(collected_texts),
            skipped_events=state.skipped_events,
            resumed_from=rid if resumed else None,
            error=state.error,
            warnings=state.warnings,
            partial_dir=str(self.store.run_dir(rid)) if save_partial else None,
        )


def iter_events(url: str, **kwargs: Any) -> Iterator[SSEEvent]:
    return StreamClient().iter_events(url, **kwargs)


def fetch(url: str, **kwargs: Any) -> StreamResult:
    return StreamClient().fetch(url, **kwargs)
