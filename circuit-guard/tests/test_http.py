"""T102~T106, T119 — 참조 HTTP 어댑터·리다이렉트 루프."""

from __future__ import annotations

import http.server
import socket
import threading
import time
import unittest
import urllib.error

from tests.helpers import real_guard

from circuit_guard.clock import RealClock
from circuit_guard.deadline import Deadline
from circuit_guard.http_adapter import DeadlineExceeded, http_get
from circuit_guard.outcome import Outcome, classify_exception
from circuit_guard.policy import BreakerPolicy


class TrickleHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:            # noqa: N802
        if self.path.startswith("/trickle"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            try:
                for _ in range(10):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.4)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self.path.startswith("/loop"):
            self.send_response(302)
            self.send_header("Location", "/loop")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args) -> None:   # 조용히
        return


class ServerMixin(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TrickleHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


class AdapterTests(ServerMixin):
    def test_t102_trickle_stops_at_deadline(self) -> None:
        clock = RealClock()
        deadline = Deadline(0.5, clock)
        started = time.monotonic()
        with self.assertRaises((DeadlineExceeded, TimeoutError)):
            http_get(self.url("/trickle"), deadline=deadline)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)
        self.assertGreater(elapsed, 0.35)

    def test_t103_dns_delay_respects_caller_deadline(self) -> None:
        warnings: list[str] = []
        original = socket.getaddrinfo

        def slow_dns(*args, **kwargs):
            time.sleep(0.4)
            return original(*args, **kwargs)

        socket.getaddrinfo = slow_dns   # type: ignore[assignment]
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.1, max_elapsed=0.3,
                                         slow_after=0.02))
        try:
            def call() -> None:
                http_get(self.url("/trickle"), deadline=Deadline(0.1, RealClock()),
                         on_warning=warnings.append)
            started = time.monotonic()
            result = guard.invoke(call, name="s")
            elapsed = time.monotonic() - started
        finally:
            socket.getaddrinfo = original   # type: ignore[assignment]
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertLess(elapsed, 0.5)
        self.assertIn("CG-W013", warnings)
        guard.close(wait=False)

    def test_t104_http_error_404_vs_500(self) -> None:
        import io
        notfound = urllib.error.HTTPError(self.url("/"), 404, "nf", {}, io.BytesIO(b""))
        server = urllib.error.HTTPError(self.url("/"), 500, "err", {}, io.BytesIO(b""))
        self.assertIs(classify_exception(notfound).outcome, Outcome.IGNORED)
        self.assertIs(classify_exception(server).outcome, Outcome.FAILURE)

    def test_t105_urlerror_timeout_reason(self) -> None:
        exc = urllib.error.URLError(TimeoutError("timed out"))
        self.assertIs(classify_exception(exc).outcome, Outcome.TIMEOUT)

    def test_t106_http_error_body_read_and_closed(self) -> None:
        import io

        class Tracked(io.BytesIO):
            def __init__(self, data: bytes) -> None:
                super().__init__(data)
                self.was_read = 0
                self.closed_flag = False

            def read(self, *args, **kwargs):   # type: ignore[override]
                self.was_read += 1
                return super().read(*args, **kwargs)

            def close(self) -> None:
                self.closed_flag = True
                super().close()

        body = Tracked(b"12345678")
        exc = urllib.error.HTTPError(self.url("/"), 500, "err", {}, body)
        classify_exception(exc)
        self.assertGreaterEqual(body.was_read, 1)
        self.assertTrue(body.closed_flag)

    def test_t119_redirect_loop_is_failure(self) -> None:
        import urllib.request
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.url("/loop"), timeout=2.0)
        self.assertEqual(caught.exception.code, 302)
        result = classify_exception(caught.exception)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertFalse(result.retryable)
        self.assertIn("redirect_loop", result.detail)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
