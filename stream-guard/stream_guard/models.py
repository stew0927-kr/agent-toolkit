"""stream-guard 데이터 모델과 URL 마스킹."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import re
import urllib.parse

# 정확히 일치하는 키(정규화: 소문자, 구분자 제거)와 접미사 규칙을 함께 쓴다. 공급자마다
# token/accessToken/access_token/refresh-token 처럼 표기가 달라 정확 일치만으로는 새는 값이 많다.
_SENSITIVE_KEYS = {
    "key",
    "apikey",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "authtoken",
    "auth",
    "authorization",
    "secret",
    "clientsecret",
    "password",
    "passwd",
    "pwd",
    "sig",
    "signature",
    "credential",
    "credentials",
    "session",
    "sessionid",
    "cookie",
    "pin",
}
_SENSITIVE_SUFFIXES = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "credential",
)
_KEY_SEPARATORS = re.compile(r"[-_.\s]")


def _is_sensitive_key(key: str) -> bool:
    norm = _KEY_SEPARATORS.sub("", key).lower()
    if not norm:
        return False
    if norm in _SENSITIVE_KEYS:
        return True
    if norm.endswith(_SENSITIVE_SUFFIXES):
        return True
    # x-api-key, api-key, sort_key처럼 key로 끝나는 이름은 값이 비밀일 가능성이 높다.
    return norm.endswith("key")


def mask_url(url: str) -> str:
    """URL 쿼리 문자열의 민감한 키 값과 userinfo를 마스킹한다."""
    if not url:
        return url
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    netloc = parsed.netloc
    if "@" in netloc:
        _, hostpart = netloc.rsplit("@", 1)
        netloc = "***@" + hostpart
    if not parsed.query:
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", parsed.fragment))
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    masked: list[tuple[str, str]] = []
    for k, v in pairs:
        if _is_sensitive_key(k):
            masked.append((k, "***"))
        else:
            masked.append((k, v))
    query = urllib.parse.urlencode(masked)
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))


@dataclass(frozen=True)
class SSEEvent:
    index: int
    event: str = "message"
    data: str = ""
    id: str | None = None
    retry: int | None = None
    raw_bytes: int = 0
    bytes_offset: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "event": self.event,
            "data": self.data,
            "id": self.id,
            "retry": self.retry,
            "raw_bytes": self.raw_bytes,
            "bytes_offset": self.bytes_offset,
        }


@dataclass
class PartialJSONResult:
    pieces: list[Any] = field(default_factory=list)
    tail_raw: str = ""
    preview: Any = None
    is_complete: bool = False
    is_strict: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "pieces": self.pieces,
            "tail_raw": self.tail_raw,
            "preview": self.preview,
            "is_complete": self.is_complete,
            "is_strict": self.is_strict,
        }


@dataclass
class StreamResult:
    run_id: str | None = None
    url_masked: str = ""
    status: int = 0
    stop_reason: str = "DONE"
    complete: bool = False
    events: int = 0
    reconnects: int = 0
    last_event_id: str | None = None
    bytes_wire: int = 0
    bytes_decoded: int = 0
    text_bytes: int = 0
    text_sha256: str = ""
    text_truncated: bool = False
    text_extracted: str = ""
    skipped_events: int = 0
    resumed_from: str | None = None
    error: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    partial_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "url": self.url_masked,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "complete": self.complete,
            "events": self.events,
            "reconnects": self.reconnects,
            "last_event_id": self.last_event_id,
            "bytes_wire": self.bytes_wire,
            "bytes_decoded": self.bytes_decoded,
            "text_bytes": self.text_bytes,
            "text_sha256": self.text_sha256,
            "text_truncated": self.text_truncated,
            "skipped": self.skipped_events,
            "resumed_from": self.resumed_from,
            "error": self.error,
            "warnings": self.warnings,
            "partial_dir": self.partial_dir,
        }
