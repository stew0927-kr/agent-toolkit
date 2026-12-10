"""http.client 기반 SSE 스트림 클라이언트: 단일 _read_events 루프, 취소 전파, gzip/deflate 폭탄 방어, 재연결.

읽기는 ``HTTPResponse.read1``(도착분 즉시 반환)을 쓴다. ``read(n)``은 n바이트를 채울 때까지
블로킹하므로 SSE 이벤트(수백 바이트)가 EOF까지 전달되지 않는다(SG-01).
"""

from __future__ import annotations

import collections
import http.client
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
from .sse import DEFAULT_MAX_EVENT_BYTES, SSEParser
from .store import PartialStore, request_fingerprint

DEFAULT_MAX_DECODED_BYTES = 128 * 1024 * 1024  # 128 MiB
_READ_CHUNK_BYTES = 16 * 1024
_DECOMPRESS_MEMBER_STEP_BYTES = 64 * 1024
_DECOMPRESS_STEP_BYTES = _DECOMPRESS_MEMBER_STEP_BYTES  # 하위 호환(기존 이름)

# 중복 제거 집합 상한 (장기 스트림 OOM 방지, SG-A6)
MAX_SEEN_IDS = 10_000
# 재연결 백오프 (서버 retry: 값이 있으면 그 값을 기준으로 지수 증가, 상한 30초)
DEFAULT_BACKOFF_SEC = 0.2
MAX_BACKOFF_SEC = 30.0

_DEFAULT_PORTS = {"http": 80, "https": 443}
# 리다이렉트 출처가 바뀌면(스킴·호스트·포트 3-튜플) 제거해야 하는 자격증명 헤더
_CREDENTIAL_HEADERS = ("authorization", "cookie", "x-api-key", "proxy-authorization")


def _make_connection(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    """스킴별 커넥션 생성(테스트에서 이 함수만 바꿔 로컬 서버로 우회할 수 있다)."""
    if scheme == "https":
        ctx = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    return http.client.HTTPConnection(host, port, timeout=timeout)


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
            step = min(_DECOMPRESS_MEMBER_STEP_BYTES, room + 1)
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

            # gzip은 여러 member를 이어 붙이는 것이 허용된다(RFC 1952 §2.2). zlib는 첫 member가
            # 끝나면 나머지를 unused_data에만 담아 두므로, 새 decompressobj를 열어 이어 읽지 않으면
            # 두 번째 member부터가 조용히 사라진다(스트림 절반 유실).
            unused = self._z.unused_data
            if self._mode == "gzip" and unused:
                self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
                pending = unused
                continue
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


def _origin(parts: urllib.parse.SplitResult) -> tuple[str, str, int]:
    """리다이렉트 자격증명 비교용 정규화 출처: (scheme, host, port or 기본포트)."""
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise UsageError(f"URL 포트가 올바르지 않습니다: {mask_url(parts.geturl())}", code="SG-U001") from exc
    return scheme, host, port or _DEFAULT_PORTS.get(scheme, 0)


def _backoff_delay(attempt: int, retry_ms: int | None) -> float:
    """재연결 대기: 서버 retry(ms)가 있으면 그 값을 기준으로 2^(n-1) 증가, 상한 30초."""
    base = (retry_ms / 1000.0) if retry_ms is not None and retry_ms > 0 else DEFAULT_BACKOFF_SEC
    try:
        delay = base * (2 ** max(0, attempt - 1))
    except OverflowError:  # pragma: no cover - 방어적
        delay = MAX_BACKOFF_SEC
    return min(delay, MAX_BACKOFF_SEC)


class _SeenIds:
    """중복 제거 집합 — 최근 maxlen개만 유지(bounded)해 장기 스트림 메모리 폭주를 막는다."""

    def __init__(self, maxlen: int = MAX_SEEN_IDS) -> None:
        self.maxlen = max(1, int(maxlen))
        self._items: collections.OrderedDict[str, None] = collections.OrderedDict()

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def add(self, key: str) -> None:
        if key in self._items:
            return
        self._items[key] = None
        while len(self._items) > self.maxlen:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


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
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, str, Callable[[], None] | None]:
    current_url = url
    cur_headers = dict(headers)
    cur_method = method.upper()
    cur_body = body

    for _ in range(max_redirects + 1):
        token.raise_if_cancelled()
        timeout = deadline.timeout_for(socket_timeout)
        try:
            parsed = urllib.parse.urlsplit(current_url)
        except ValueError as exc:
            raise UsageError(f"URL을 해석할 수 없습니다: {mask_url(current_url)}", code="SG-U002") from exc
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise UsageError(f"http/https URL이 아닙니다: {mask_url(current_url)}", code="SG-U002")
        origin = _origin(parsed)

        port = parsed.port or _DEFAULT_PORTS[parsed.scheme]
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        if parsed.scheme == "https":
            conn: http.client.HTTPConnection = _make_connection("https", parsed.hostname, port, timeout)
        else:
            conn = _make_connection("http", parsed.hostname, port, timeout)

        def _abort_conn(conn: http.client.HTTPConnection = conn) -> None:
            try:
                conn.close()
            except Exception:
                pass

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
                raise TransportError(f"허용되지 않는 리다이렉트 스킴: {np.scheme}", code="SG-T007")
            # 자격증명은 (scheme, host, port) 3-튜플이 모두 같을 때만 유지한다.
            # https→http 다운그레이드는 스킴이 달라지므로 평문 전송되지 않는다(SG-A1, PLAN L-9).
            if _origin(np) != origin:
                for h in list(cur_headers):
                    if h.lower() in _CREDENTIAL_HEADERS:
                        cur_headers.pop(h, None)
            if resp.status == 303:
                cur_method = "GET"
                cur_body = None
            current_url = next_url
            continue

        # 취소 시 열린 소켓을 즉시 닫도록 콜백을 등록한다(읽기 루프가 끝나면 해제).
        token.on_cancel(_abort_conn)
        return conn, resp, current_url, _abort_conn

    raise TransportError("리다이렉트 횟수 초과", code="SG-T002")


class _StreamState:
    def __init__(self, parser: SSEParser, last_event_id: str | None = None) -> None:
        self.parser = parser
        self.last_event_id = last_event_id
        self.seen_ids = _SeenIds()
        # 재연결 직후 재전송 구간에서만 중복 id를 걸러낸다. 같은 연결 안에서 서버가 id를
        # 고정해 보내는 경우(예: 모든 이벤트에 id: 0)까지 지우면 이벤트가 통째로 사라진다.
        self.replay_pending = False
        self.status: int = 0
        self.bytes_wire: int = 0
        self.bytes_decoded: int = 0
        self.events_count: int = 0
        self.skipped_events: int = 0
        self.reconnects: int = 0
        self.retry_ms: int | None = None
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

    def _schedule_retry() -> bool:
        nonlocal attempt
        if attempt >= max_reconnects:
            return False
        attempt += 1
        state.reconnects += 1
        state.replay_pending = True
        _cancellable_sleep(_backoff_delay(attempt, state.retry_ms), token, deadline)
        return True

    def _accept(ev: SSEEvent) -> bool:
        """중복(id 재전송) 이벤트를 걸러낸다. 수락하면 True."""
        if ev.id is not None:
            if state.replay_pending and ev.id in state.seen_ids:
                state.skipped_events += 1
                return False
            state.seen_ids.add(ev.id)
            state.replay_pending = False
            state.last_event_id = ev.id
        if ev.retry is not None:
            state.retry_ms = ev.retry
        state.events_count += 1
        return True

    while True:
        token.raise_if_cancelled()
        deadline.raise_if_expired()
        if attempt > 0:
            state.parser.reset_pending()
        req_headers = dict(headers)
        if state.last_event_id:
            req_headers["Last-Event-ID"] = state.last_event_id

        conn: http.client.HTTPConnection | None = None
        resp: http.client.HTTPResponse | None = None
        abort_cb: Callable[[], None] | None = None
        try:
            conn, resp, _url, abort_cb = _open_connection(
                url,
                method=method,
                headers=req_headers,
                body=body,
                socket_timeout=socket_timeout,
                deadline=deadline,
                token=token,
            )
            state.status = resp.status
            if resp.status == 204:
                state.stop_reason = "DONE"
                state.complete = True
                return
            if resp.status >= 400:
                err = TransportError(f"HTTP 오류 상태: {resp.status} {resp.reason}", code="SG-T003")
                # 4xx는 재시도해도 결과가 같다(429 Too Many Requests만 예외).
                if 400 <= resp.status < 500 and resp.status != 429:
                    setattr(err, "retriable", False)
                raise err

            enc = resp.getheader("Content-Encoding") or ""
            decomp = _StreamDecompressor(enc, max_decoded_bytes=max_decoded_bytes)
            # read()는 n바이트를 채울 때까지 블로킹해 이벤트가 EOF까지 흐르지 않는다.
            # read1()은 "지금 소켓에 도착한 만큼"만 반환한다(SG-01). 3.3+에는 항상 있고,
            # 없는 구현(테스트 더블 등)에서는 read()로 폴백한다.
            read_fn = getattr(resp, "read1", None)
            if not callable(read_fn):
                read_fn = resp.read
            while True:
                token.raise_if_cancelled()
                deadline.raise_if_expired()
                if conn.sock is not None:
                    conn.sock.settimeout(deadline.timeout_for(socket_timeout))
                try:
                    raw = read_fn(_READ_CHUNK_BYTES)
                except Exception as exc:
                    token.raise_if_cancelled()
                    deadline.raise_if_expired()
                    raise TransportError(f"스트림 읽기 오류: {exc}", code="SG-T004") from exc
                if not raw:
                    # 소켓이 닫혀 EOF처럼 보여도 취소/deadline이면 정상 종료가 아니다.
                    token.raise_if_cancelled()
                    deadline.raise_if_expired()
                    break
                state.bytes_wire += len(raw)
                for decoded in decomp.feed(raw):
                    state.bytes_decoded += len(decoded)
                    for ev in state.parser.feed(decoded):
                        if _accept(ev):
                            yield ev
                    if state.parser.saw_done:
                        state.stop_reason = "DONE"
                        state.complete = True
                        return

            tail_events, tail_kind = state.parser.finish()
            for ev in tail_events:
                if _accept(ev):
                    yield ev

            if state.parser.saw_done or (tail_kind == "empty" and not require_done):
                state.stop_reason = "DONE"
                state.complete = True
                return

            # 미완성 꼬리 또는 require_done 미충족 EOF → last_event_id 유무와 무관하게 재시도(SG-06)
            if _schedule_retry():
                continue
            state.stop_reason = "EOF"
            state.complete = False
            raise TransportError(
                f"스트림이 미완성 상태로 종료되었습니다 (tail={tail_kind})",
                code="SG-T006",
            )
        except TransportError as exc:
            if getattr(exc, "retriable", True) and _schedule_retry():
                continue
            raise
        finally:
            try:
                if resp is not None:
                    resp.close()
            except Exception:
                pass
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            if abort_cb is not None:
                token.remove_on_cancel(abort_cb)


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
        catch_keyboard: bool = False,
        on_event: Callable[[SSEEvent], None] | None = None,
        text_extractor: Callable[[SSEEvent], str | None] | None = None,
    ) -> StreamResult:
        """SSE를 소비하며 부분 결과를 체크포인트한다.

        어떤 경로로 끝나든(취소·SIGINT·콜백 예외·파이프 절단·오류) ``finally``에서 최종
        체크포인트를 1회 수행한다(SG-02). ``catch_keyboard=True``면 ``KeyboardInterrupt``를
        ``stop_reason=CANCELLED``/``SG-C002`` 결과로 접어 반환하고(CLI가 exit 4), 아니면
        저장 후 그대로 재전파한다.
        """
        tok = token or CancelToken()
        dl = Deadline(deadline_sec)
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        fp = request_fingerprint(method, url, body)
        start_index = 0
        last_id: str | None = None
        prior_text = ""
        recovered_tail = False

        if save_partial:
            meta = self.store.ensure_run(rid, url=url, fingerprint=fp, resumed=resumed)
            if resumed:
                start_index = int(meta.get("next_index", 0))
                last_id = meta.get("last_event_id")
                prior_text, recovered_tail = self.store.resume_text(rid)

        parser = SSEParser(
            max_event_bytes=self.max_event_bytes,
            start_index=start_index,
            last_event_id=last_id,
        )
        state = _StreamState(parser, last_event_id=last_id)
        if recovered_tail:
            state.warnings.append(
                "SG-W001: 커밋되지 않은 꼬리 텍스트를 복구했습니다(직전 체크포인트 이후 도착분)"
            )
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

        pending: BaseException | None = None
        final_meta: dict[str, Any] = {}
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
        except UsageError as exc:
            # 예: 재시도 중 잘못된 포트를 만난 경우 — 기록만 하고 호출자에게 그대로 올린다.
            # 취소(CANCELLED)와 구분해야 부분 결과를 이어받을 때 이유를 오해하지 않는다.
            state.stop_reason = "USAGE"
            state.complete = False
            state.error = exc.to_dict()
            pending = exc
        except KeyboardInterrupt as exc:
            # SIGINT/SIGTERM 핸들러가 던진 인터럽트: 도착분을 저장하고 SG-C002로 접는다.
            state.stop_reason = "CANCELLED"
            state.complete = False
            state.error = CancelError(
                "키보드 인터럽트로 중단되었습니다", code="SG-C002"
            ).to_dict()
            pending = exc
        except BrokenPipeError as exc:
            state.stop_reason = "CANCELLED"
            state.complete = False
            state.error = CancelError(
                "출력 파이프가 닫혀 중단되었습니다", code="SG-C002"
            ).to_dict()
            pending = exc
        except Exception as exc:  # on_event 등 사용자 콜백 예외: 저장 후 재전파(M-1)
            state.stop_reason = "CANCELLED"
            state.complete = False
            state.error = {
                "code": "SG-C003",
                "message": f"콜백 처리 중 예외가 발생했습니다: {exc}",
            }
            pending = exc
        finally:
            # 어떤 경로든 최종 체크포인트를 보장한다(SG-02). 저장 실패는 결과에 남긴다.
            if save_partial:
                try:
                    final_meta = _flush_checkpoint(state.complete, state.stop_reason)
                except StoreError as exc:
                    state.stop_reason = "STORE"
                    state.complete = False
                    state.error = exc.to_dict()

        if pending is not None:
            if isinstance(pending, KeyboardInterrupt) and catch_keyboard:
                pass  # CLI 경로: 결과(exit 4)로 접는다
            else:
                raise pending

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
