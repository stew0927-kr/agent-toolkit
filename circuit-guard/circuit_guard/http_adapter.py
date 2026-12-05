"""참조 HTTP GET 어댑터 — 매 소켓 연산에 남은 데드라인을 재적용한다(§10.6).

`urlopen(timeout=N)`은 연산별 상한이다. 0.4초마다 1바이트를 흘리는 서버에
`timeout=0.5`로도 1.21초에 "성공"했다(실측 TO-01). 이 어댑터는 recv마다 남은 시간을
`settimeout`하므로 slow drip이 데드라인에서 끊긴다.
"""

from __future__ import annotations

import http.client
import io
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit


class DeadlineExceeded(TimeoutError):
    """호출 전체 예산 초과 — `TimeoutError`로 분류된다."""


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool = False
    http_result: bool = True

    def header(self, name: str) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return None


def _remaining(deadline: Any) -> float:
    return deadline.remaining()


def _decode_chunked(data: bytes) -> tuple[bytes, bool]:
    """`Transfer-Encoding: chunked` 프레이밍을 벗긴다(M-4).

    반환: (디코딩된 본문, 완결 여부). 중간에 끊겼으면 그때까지의 본문만 준다.
    """
    out = bytearray()
    position = 0
    length = len(data)
    while True:
        line_end = data.find(b"\r\n", position)
        if line_end < 0:
            return bytes(out), False
        size_text = data[position:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            return bytes(out), False
        position = line_end + 2
        if size == 0:
            # 마지막 chunk 뒤 trailer는 빈 줄로 끝난다.
            while True:
                trailer_end = data.find(b"\r\n", position)
                if trailer_end < 0:
                    return bytes(out), False
                if trailer_end == position:
                    return bytes(out), True
                position = trailer_end + 2
        if length - position < size + 2:
            return bytes(out), False
        out.extend(data[position:position + size])
        position += size
        if data[position:position + 2] != b"\r\n":
            return bytes(out), False
        position += 2


def http_get(url: str, *, deadline: Any, connect_timeout: float = 5.0,
             read_slice: float = 5.0, max_bytes: int = 1 << 20,
             headers: Mapping[str, str] | None = None,
             on_warning: Any = None) -> HttpResult:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported scheme: {parts.scheme}")
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    if on_warning is not None:
        # DNS는 timeout 인자가 없다 — 해석이 멈추면 이 스레드는 데드라인을 넘긴다(한계).
        on_warning("CG-W013")
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise DeadlineExceeded("deadline exceeded before connect")
    address = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)[0]
    family, socktype, proto, _canon, sockaddr = address
    if _remaining(deadline) <= 0:
        raise DeadlineExceeded("deadline exceeded during dns")
    sock = socket.socket(family, socktype, proto)
    try:
        sock.settimeout(min(connect_timeout, max(0.001, _remaining(deadline))))
        sock.connect(sockaddr)
        if parts.scheme == "https":
            context = ssl.create_default_context()
            sock.settimeout(min(connect_timeout, max(0.001, _remaining(deadline))))
            sock = context.wrap_socket(sock, server_hostname=host)
        request_headers = {
            "Host": host if port in (80, 443) else f"{host}:{port}",
            "Connection": "close",
            "Accept": "*/*",
            "User-Agent": "circuit-guard/1.0",
        }
        if headers is not None:
            request_headers.update({str(k): str(v) for k, v in headers.items()})
        request = f"GET {path} HTTP/1.1\r\n" + "".join(
            f"{key}: {value}\r\n" for key, value in request_headers.items()) + "\r\n"
        payload = request.encode("ascii", "replace")
        sock.settimeout(min(connect_timeout, max(0.001, _remaining(deadline))))
        sent = 0
        while sent < len(payload):
            if _remaining(deadline) <= 0:
                raise DeadlineExceeded("deadline exceeded during send")
            sent += sock.send(payload[sent:])
        buffer = bytearray()
        header_end = -1
        while header_end < 0:
            if _remaining(deadline) <= 0:
                raise DeadlineExceeded("deadline exceeded while reading headers")
            sock.settimeout(max(0.001, min(read_slice, _remaining(deadline))))
            chunk = sock.recv(65536)
            if not chunk:
                raise DeadlineExceeded("connection closed before headers")
            buffer.extend(chunk)
            header_end = buffer.find(b"\r\n\r\n")
            if len(buffer) > max_bytes and header_end < 0:
                raise DeadlineExceeded("header too large")
        head = bytes(buffer[:header_end])
        body = bytearray(buffer[header_end + 4:])
        lines = head.split(b"\r\n")
        status_line = lines[0].decode("latin-1")
        pieces = status_line.split(" ", 2)
        if len(pieces) < 2:
            raise ValueError(f"bad status line: {status_line!r}")
        status = int(pieces[1])
        parsed = http.client.parse_headers(io.BytesIO(b"\r\n".join(lines[1:]) + b"\r\n\r\n"))
        header_map = {key: value for key, value in parsed.items()}
        length = parsed.get("Content-Length")
        expected = int(length) if length is not None and str(length).isdigit() else None
        transfer_encoding = str(parsed.get("Transfer-Encoding", "") or "").lower()
        chunked = "chunked" in transfer_encoding
        chunked_done = False
        truncated = False
        while True:
            if chunked:
                decoded, complete = _decode_chunked(bytes(body))
                if complete:
                    body = bytearray(decoded)
                    chunked_done = True
                    if len(body) > max_bytes:
                        body = body[:max_bytes]
                        truncated = True
                    break
            elif expected is not None and len(body) >= expected:
                break
            if len(body) >= max_bytes:
                truncated = True
                break
            if _remaining(deadline) <= 0:
                raise DeadlineExceeded("deadline exceeded while reading body")
            sock.settimeout(max(0.001, min(read_slice, _remaining(deadline))))
            try:
                chunk = sock.recv(65536)
            except socket.timeout as exc:
                raise DeadlineExceeded("socket read timeout") from exc
            if not chunk:
                break
            body.extend(chunk)
        if chunked and not chunked_done:
            decoded, complete = _decode_chunked(bytes(body))
            if len(decoded) > max_bytes:
                decoded = decoded[:max_bytes]
                truncated = True
            if not complete:
                truncated = True
            body = bytearray(decoded)
        if len(body) > max_bytes:
            body = body[:max_bytes]
            truncated = True
        return HttpResult(status=status, headers=header_map, body=bytes(body),
                          truncated=truncated)
    except socket.timeout as exc:
        raise DeadlineExceeded("socket timeout") from exc
    finally:
        try:
            sock.close()
        except OSError:
            pass
