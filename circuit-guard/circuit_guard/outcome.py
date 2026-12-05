"""결과 분류 — 예외 계층과 HTTP 상태.

순서 고정: `HTTPError`(.code) → 내장 `TimeoutError` → `URLError.reason`.
`except (URLError, HTTPError)`나 `except OSError`로 뭉뚱그리면 4xx가 실패로,
타임아웃이 미분류로 떨어진다(실측 HC-HIER·TO-02).
"""

from __future__ import annotations

import socket
import urllib.error
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from .retry import parse_retry_after_checked


class Outcome(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    REJECTED_OPEN = "rejected_open"
    REJECTED_BULKHEAD = "rejected_bulkhead"
    UNKNOWN = "unknown"
    IGNORED = "ignored"

    def __str__(self) -> str:  # pragma: no cover - 표시용
        return self.value


#: 서킷 윈도우에 표본으로 들어가는 결과(I7).
SAMPLE_OUTCOMES = frozenset({Outcome.SUCCESS, Outcome.FAILURE, Outcome.TIMEOUT})

#: 서킷 실패로 계상되는 결과.
FAILING_OUTCOMES = frozenset({Outcome.FAILURE, Outcome.TIMEOUT})

DEFAULT_CLIENT_ERRORS = frozenset({400, 401, 403, 404, 405, 409, 410, 422})
DEFAULT_PERMANENT = frozenset({501})
THROTTLE = 429


@dataclass(frozen=True)
class Classification:
    outcome: Outcome
    retryable: bool
    retry_after: float | None = None
    detail: str = ""
    status: int | None = None


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return value
        return None
    getter = getattr(headers, "get", None)
    if getter is not None:
        return getter(name)
    return None


def classify_status(code: int, headers: Any = None, policy: Any = None, *,
                    body: bytes | None = None, now_wall: float | None = None) -> Classification:
    """호출자가 넘긴(=서버가 실제로 돌려준) 상태 코드 분류.

    `HTTPError`로 올라온 3xx는 여기로 오지 않는다 — 리다이렉트 루프다(§9.3).
    """
    client_error_mode = getattr(policy, "client_error", "ignore")
    permanent = getattr(policy, "permanent_status", DEFAULT_PERMANENT)
    retry_after_max = getattr(policy, "retry_after_max", 30.0)
    if code is None:
        return Classification(Outcome.FAILURE, True, detail="no status", status=0)
    if 200 <= code < 300:
        return Classification(Outcome.SUCCESS, False, status=code)
    if 300 <= code < 400:
        return Classification(Outcome.SUCCESS, False, detail="redirect", status=code)
    if code == 408:
        return Classification(Outcome.FAILURE, True, detail="request timeout", status=code)
    if code == 425:
        return Classification(Outcome.FAILURE, True, detail="too early", status=code)
    if code == THROTTLE:
        retry_after, parse_error = parse_retry_after_checked(_header(headers, "Retry-After"),
                                                             now_wall or 0.0)
        if retry_after is not None:
            retry_after = min(retry_after, retry_after_max)
        detail = "retry_after_parse" if parse_error else "throttled"
        return Classification(Outcome.FAILURE, True, retry_after=retry_after,
                              detail=detail, status=code)
    if 400 <= code < 500:
        if client_error_mode == "failure":
            return Classification(Outcome.FAILURE, False, detail="client error", status=code)
        return Classification(Outcome.IGNORED, False, detail="client error", status=code)
    if 500 <= code < 600:
        if code in permanent:
            return Classification(Outcome.FAILURE, False, detail="permanent", status=code)
        return Classification(Outcome.FAILURE, True, detail="server error", status=code)
    return Classification(Outcome.FAILURE, True, detail=f"abnormal status {code}", status=code)


def classify_exception(exc: BaseException, policy: Any = None,
                       now_wall: float | None = None) -> Classification:
    """예외 → 분류. 순서를 바꾸지 않는다(B-01·B-02·B-05)."""
    # 1) HTTPError 먼저 — .code로 상태 분류
    if isinstance(exc, urllib.error.HTTPError):
        try:
            exc.read(65536)   # 본문을 읽어 커넥션 회수(B-07)
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        code = int(getattr(exc, "code", 0) or 0)
        if 300 <= code < 400:
            # urllib은 정상 3xx를 자동 추적한다 → HTTPError 3xx는 리다이렉트 루프뿐(MJ-8)
            return Classification(Outcome.FAILURE, False,
                                  detail=f"redirect_loop http={code}", status=code)
        return classify_status(code, getattr(exc, "headers", None), policy, now_wall=now_wall)
    # 2) 내장 TimeoutError (socket.timeout의 별칭)
    if isinstance(exc, TimeoutError):
        return Classification(Outcome.TIMEOUT, True, detail="timeout")
    # 3) URLError.reason 타입으로 네트워크 오류 분류
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return Classification(Outcome.TIMEOUT, True, detail="urlopen timeout")
        if isinstance(reason, socket.gaierror):
            return Classification(Outcome.FAILURE, True, detail="dns")
        if isinstance(reason, ConnectionError):
            return Classification(Outcome.FAILURE, True, detail="connection")
        return Classification(Outcome.FAILURE, True, detail=f"urlerror {reason!r}")
    # 4) 명시적 무시 타입
    ignore = getattr(policy, "ignore_exceptions", ()) if policy is not None else ()
    if ignore and isinstance(exc, tuple(ignore)):
        return Classification(Outcome.IGNORED, False, detail=f"ignored {type(exc).__name__}")
    # 5) 알 수 없음 → 실패, 재시도 없음, 원문 보존
    return Classification(Outcome.FAILURE, False, detail=repr(exc))


def is_slow(duration: float, policy: Any) -> bool:
    """느린 호출 = `slow_after` **엄격 초과**(resilience4j 'greater than')."""
    threshold = getattr(policy, "slow_after", 5.0)
    return duration > threshold


def classify_value(value: Any, policy: Any = None) -> Classification:
    """함수 반환값 분류. `HttpResult`면 상태 코드, 그 밖은 성공."""
    status = getattr(value, "status", None)
    headers = getattr(value, "headers", None)
    if status is not None and isinstance(status, int) and getattr(value, "http_result", False):
        return classify_status(status, headers, policy)
    return Classification(Outcome.SUCCESS, False)
