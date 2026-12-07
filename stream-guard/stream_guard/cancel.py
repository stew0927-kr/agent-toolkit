"""취소 토큰과 벽시계 데드라인."""

from __future__ import annotations

import math
import threading
import time
from typing import Callable

from .errors import CancelError, DeadlineError, UsageError


class CancelToken:
    """스레드 안전한 취소 전파 토큰. 콜백으로 열린 소켓 등을 즉시 닫는다."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str = ""
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def cancel(self, reason: str = "cancelled") -> None:
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            if not self._event.is_set():
                self._reason = reason
                self._event.set()
                callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def on_cancel(self, callback: Callable[[], None]) -> None:
        run_now = False
        with self._lock:
            if self._event.is_set():
                run_now = True
            elif callback not in self._callbacks:
                self._callbacks.append(callback)
        if run_now:
            try:
                callback()
            except Exception:
                pass

    def remove_on_cancel(self, callback: Callable[[], None] | None) -> None:
        """등록한 취소 콜백을 해제한다(재연결마다 콜백이 누적되지 않도록)."""
        if callback is None:
            return
        with self._lock:
            try:
                self._callbacks.remove(callback)
            except ValueError:
                pass

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelError(
                f"스트림이 취소되었습니다: {self.reason or 'cancelled'}",
                code="SG-C001",
            )

    def wait(self, timeout: float) -> bool:
        return self._event.wait(max(0.0, timeout))


class Deadline:
    """전체 벽시계 상한 (Windows/Linux 동일하게 monotonic 기준)."""

    def __init__(self, deadline_sec: float | None) -> None:
        if deadline_sec is not None:
            if math.isnan(deadline_sec) or math.isinf(deadline_sec) or deadline_sec <= 0:
                raise UsageError(
                    f"deadline은 0보다 큰 유한한 초여야 합니다: {deadline_sec!r}",
                    code="SG-U004",
                )
            self._end: float | None = time.monotonic() + float(deadline_sec)
            self.seconds: float | None = float(deadline_sec)
        else:
            self._end = None
            self.seconds = None

    def remaining(self) -> float | None:
        if self._end is None:
            return None
        return self._end - time.monotonic()

    def expired(self) -> bool:
        rem = self.remaining()
        return rem is not None and rem <= 0.0

    def timeout_for(self, socket_timeout: float) -> float:
        rem = self.remaining()
        if rem is None:
            return socket_timeout
        if rem <= 0.0:
            raise DeadlineError("전체 작업 시간 상한(deadline)을 초과했습니다", code="SG-D001")
        return max(0.01, min(float(socket_timeout), rem))

    def raise_if_expired(self) -> None:
        if self.expired():
            raise DeadlineError("전체 작업 시간 상한(deadline)을 초과했습니다", code="SG-D001")
