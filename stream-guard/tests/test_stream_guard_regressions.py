"""stream-guard 회귀 테스트 — 교차검증 감사(2026-12-07) 지적 사항 재발 방지.

SG-01 실시간 스트리밍 · SG-A1 리다이렉트 자격증명 · SG-02 중단/파이프/콜백 저장 ·
SG-03/04 CLI 오류·UTF-8 · SG-05/06 재개/재연결 · SG-A2 JSON 크래시 ·
SG-A3 권한 · SG-A4 증분 해시 · SG-A5 run 재사용 · SG-A6 seen_ids 상한.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from stream_guard import client as sg_client
from stream_guard.cli import main
from stream_guard.client import StreamClient, _SeenIds, _backoff_delay
from stream_guard.errors import (
    EXIT_CANCELLED,
    EXIT_OK,
    EXIT_PARTIAL_JSON,
    EXIT_SIGINT,
    EXIT_STORE,
    EXIT_USAGE,
    StoreError,
)
from stream_guard.models import SSEEvent
from stream_guard.store import PartialStore

REPO_ROOT = Path(__file__).resolve().parents[1]
POSIX = os.name == "posix"


def _serve(handler_cls) -> tuple[http.server.ThreadingHTTPServer, str, int]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    return srv, f"http://127.0.0.1:{port}", port


def _main_quiet(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class StreamingTests(unittest.TestCase):
    """SG-01: 16 KiB read()가 아니라 read1()로 즉시 흘러야 한다."""

    def test_events_arrive_before_eof(self) -> None:
        class Slow(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for i in range(10):
                        payload = f"id: {i}\ndata: token{i:02d}\n\n".encode()
                        self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.35)
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Slow)
        arrivals: list[float] = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                t0 = time.monotonic()
                res = StreamClient(state_dir=Path(tmp)).fetch(
                    f"{base}/slow",
                    run_id="r-slow",
                    on_event=lambda ev: arrivals.append(time.monotonic() - t0),
                )
                total = time.monotonic() - t0
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(res.events, 10)
        self.assertTrue(res.complete)
        self.assertGreaterEqual(len(arrivals), 10)
        # 첫 이벤트는 서버가 첫 청크를 보낸 직후(<1초) 도착해야 한다(EOF 시점이면 실패).
        self.assertLess(arrivals[0], 1.0)
        self.assertGreaterEqual(total, 3.0)
        self.assertGreater(arrivals[-1], 2.5)


class RedirectCredentialTests(unittest.TestCase):
    """SG-A1: 리다이렉트 자격증명은 (scheme, host, port) 3-튜플이 같을 때만 유지."""

    def _target(self, record: list[tuple[str | None, str | None]]) -> tuple[http.server.ThreadingHTTPServer, str, int]:
        class Target(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                record.append((self.headers.get("Authorization"), self.headers.get("Cookie")))
                body = b"data: ok\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        return _serve(Target)

    def test_scheme_downgrade_drops_credentials(self) -> None:
        record: list[tuple[str | None, str | None]] = []
        target, _base, tport = self._target(record)

        class Redirector(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{tport}/plain")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        redir, _rbase, rport = _serve(Redirector)

        def fake_make(scheme, host, port, timeout):  # https → 로컬 평문 리다이렉터
            if scheme == "https":
                return http.client.HTTPConnection("127.0.0.1", rport, timeout=timeout)
            return http.client.HTTPConnection(host, port, timeout=timeout)

        try:
            with mock.patch.object(sg_client, "_make_connection", fake_make):
                with tempfile.TemporaryDirectory() as tmp:
                    res = StreamClient(state_dir=Path(tmp)).fetch(
                        "https://api.example.com/v1/start",
                        headers={"Authorization": "Bearer TOP-SECRET", "Cookie": "sid=abc"},
                        run_id="r-down",
                    )
        finally:
            redir.shutdown()
            target.shutdown()
            redir.server_close()
            target.server_close()

        self.assertTrue(res.complete)
        self.assertEqual(record, [(None, None)])

    def test_same_origin_redirect_keeps_credentials(self) -> None:
        record: list[tuple[str | None, str | None]] = []

        class Same(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", "/next")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                record.append((self.headers.get("Authorization"), self.headers.get("Cookie")))
                body = b"data: ok\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Same)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(
                    f"{base}/start",
                    headers={"Authorization": "Bearer KEEP", "Cookie": "c=1"},
                    run_id="r-same",
                )
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertTrue(res.complete)
        self.assertEqual(record, [("Bearer KEEP", "c=1")])

    def test_port_change_drops_credentials(self) -> None:
        record: list[tuple[str | None, str | None]] = []
        target, _base, tport = self._target(record)

        class Redirector(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{tport}/other")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        redir, rbase, _ = _serve(Redirector)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(
                    f"{rbase}/start",
                    headers={"Authorization": "Bearer TOP-SECRET", "Cookie": "sid=abc"},
                    run_id="r-port",
                )
        finally:
            redir.shutdown()
            target.shutdown()
            redir.server_close()
            target.server_close()
        self.assertTrue(res.complete)
        self.assertEqual(record, [(None, None)])


class LifecycleTests(unittest.TestCase):
    """SG-02: 취소·콜백 예외·파이프 절단에서도 도착분을 저장한다."""

    def test_keyboard_interrupt_is_cancelled_result(self) -> None:
        class Burst(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for i in range(20):
                        payload = f"id: {i}\ndata: chunk{i:02d}\n\n".encode()
                        self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.02)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Burst)
        seen = {"n": 0}

        def on_event(ev: SSEEvent) -> None:
            seen["n"] += 1
            if seen["n"] == 5:
                raise KeyboardInterrupt()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(
                    f"{base}/burst", run_id="r-kb", catch_keyboard=True, on_event=on_event
                )
                rdir = Path(tmp) / "r-kb"
                meta = json.loads((rdir / "partial.json").read_text(encoding="utf-8"))
                text = (rdir / "text.part").read_text(encoding="utf-8")
                lines = (rdir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(res.stop_reason, "CANCELLED")
        self.assertFalse(res.complete)
        self.assertEqual(res.error["code"], "SG-C002")
        self.assertEqual(meta["stop_reason"], "CANCELLED")
        # 예외를 던진 이벤트는 배치에 들어가기 전이므로 직전까지(4개)가 저장된다.
        self.assertEqual(len(lines), 4)
        self.assertIn("chunk00", text)

    def test_on_event_exception_saves_then_raises(self) -> None:
        class Burst(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for i in range(20):
                        payload = f"id: {i}\ndata: chunk{i:02d}\n\n".encode()
                        self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.02)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Burst)
        count = {"n": 0}

        def on_event(ev: SSEEvent) -> None:
            count["n"] += 1
            if count["n"] == 3:
                raise RuntimeError("callback boom")

        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(RuntimeError):
                    StreamClient(state_dir=Path(tmp)).fetch(f"{base}/burst", run_id="r-cb", on_event=on_event)
                rdir = Path(tmp) / "r-cb"
                meta = json.loads((rdir / "partial.json").read_text(encoding="utf-8"))
                size = (rdir / "text.part").stat().st_size
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(meta["events"], 3)
        self.assertEqual(meta["stop_reason"], "CANCELLED")
        self.assertGreater(size, 0)

    @unittest.skipUnless(POSIX, "POSIX 신호/파이프 테스트")
    def test_sigint_saves_partial_and_exits_4(self) -> None:
        class Slow(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for i in range(100):
                        payload = f"id: {i}\ndata: chunk{i:03d}\n\n".encode()
                        self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Slow)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
                proc = subprocess.Popen(
                    [sys.executable, "-m", "stream_guard", "--state-dir", tmp, "fetch", base + "/s", "--run-id", "sig"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                )
                time.sleep(0.6)
                proc.send_signal(signal.SIGINT)
                out, err = proc.communicate(timeout=15)
                rdir = Path(tmp) / "sig"
                text = (rdir / "text.part").read_text(encoding="utf-8") if (rdir / "text.part").exists() else ""
                meta = json.loads((rdir / "partial.json").read_text(encoding="utf-8"))
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(proc.returncode, EXIT_CANCELLED)
        self.assertNotIn(b"Traceback", err)
        self.assertEqual(err, b"")
        self.assertIn("chunk000", out.decode("utf-8"))
        self.assertGreater(len(text), 0)
        self.assertEqual(meta["stop_reason"], "CANCELLED")

    @unittest.skipUnless(POSIX, "POSIX 파이프 테스트")
    def test_broken_pipe_is_silent(self) -> None:
        class Slow(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for i in range(200):
                        payload = f"id: {i}\ndata: {'x' * 40}\n\n".encode()
                        self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.01)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Slow)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
                proc = subprocess.Popen(
                    [sys.executable, "-m", "stream_guard", "--state-dir", tmp, "fetch", base + "/s", "--run-id", "bp"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                )
                assert proc.stdout is not None
                head = subprocess.Popen(["head", "-c", "20"], stdin=proc.stdout, stdout=subprocess.DEVNULL)
                proc.stdout.close()
                head.communicate(timeout=15)
                err = proc.stderr.read() if proc.stderr is not None else b""
                proc.wait(timeout=15)
                if proc.stderr is not None:
                    proc.stderr.close()
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(proc.returncode, EXIT_SIGINT)
        self.assertNotIn(b"Traceback", err)
        self.assertEqual(err, b"")


class CliErrorPathTests(unittest.TestCase):
    """SG-03/SG-04: 모든 오류가 구조화되고, stdin/stdout/stderr는 UTF-8."""

    def test_missing_argument_is_usage_not_eof(self) -> None:
        code, _out, err = _main_quiet(["fetch"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertNotEqual(code, 2)  # EXIT_EOF와 충돌 금지
        self.assertNotIn("Traceback", err)

    def test_json_error_contract_for_bad_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                ["--json", "fetch", "http://127.0.0.1:1/x", "-H", "bad"],
                ["--json", "fetch", "http://127.0.0.1:9ixo/x"],
                ["--json", "fetch", "http://127.0.0.1:1/x", "--data-file", "/nonexistent/file"],
                ["--json", "fetch", "http://127.0.0.1:1/x", "--timeout", "-1"],
                ["--json", "fetch", "http://127.0.0.1:1/x", "--reconnects", "-2"],
                ["--json", "fetch", "ftp://example.com/x"],
            ]
            for argv in cases:
                with self.subTest(argv=argv):
                    code, out, err = _main_quiet([argv[0], "--state-dir", tmp, *argv[1:]])
                    self.assertEqual(code, EXIT_USAGE)
                    self.assertNotIn("Traceback", err)
                    payload = json.loads(out)
                    self.assertIn("code", payload["error"])
            # 잘못된 인자로는 run 디렉터리가 생기지 않는다
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_unwritable_state_dir_is_structured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "file"
            target.write_text("not a dir", encoding="utf-8")
            code, out, err = _main_quiet(["--json", "fetch", "http://127.0.0.1:1/x", "--state-dir", str(target)])
        self.assertEqual(code, EXIT_STORE)
        self.assertNotIn("Traceback", err)
        self.assertEqual(json.loads(out)["error"]["code"], "SG-S001")

    def test_stdin_is_utf8_even_on_cp1252_locale(self) -> None:
        payload = json.dumps({"t": "완두"}, ensure_ascii=False).encode("utf-8")
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONPATH=str(REPO_ROOT))
        proc = subprocess.run(
            [sys.executable, "-m", "stream_guard", "partial-json"],
            input=payload,
            capture_output=True,
            env=env,
        )
        self.assertEqual(proc.returncode, EXIT_OK, proc.stderr.decode("utf-8", "replace"))
        self.assertIn("완두", proc.stdout.decode("utf-8", "replace"))


class ResumeAndReconnectTests(unittest.TestCase):
    """SG-05/SG-06: 재개는 명시적, 재연결은 last_event_id 없이도 동작."""

    def test_resume_without_target_is_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = _main_quiet(
                ["--json", "--state-dir", tmp, "fetch", "http://127.0.0.1:1/x", "--resume", "--run-id", "ghost"]
            )
            self.assertEqual(code, EXIT_STORE)
            self.assertFalse((Path(tmp) / "ghost").exists())
            self.assertEqual(json.loads(out)["error"]["code"], "SG-S004")
            self.assertNotIn("Traceback", err)

    def test_resume_with_different_fingerprint_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = PartialStore(Path(tmp))
            st.ensure_run("fp", url="https://a.test/sse", fingerprint="fpA")
            with self.assertRaises(StoreError) as ctx:
                st.ensure_run("fp", url="https://b.test/sse", fingerprint="fpB", resumed=True)
            self.assertEqual(ctx.exception.code, "SG-S005")

    def test_resume_continues_text_and_requests_last_event_id(self) -> None:
        seen_headers: list[str | None] = []

        class Resumable(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                last = self.headers.get("Last-Event-ID")
                seen_headers.append(last)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def chunk(payload: bytes) -> None:
                    self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                    self.wfile.flush()

                try:
                    if last is None:
                        chunk(b"id: 0\ndata: A\n\nid: 1\ndata: B\n\nid: 2\ndata: C\n\n")
                        chunk(b"data: incom")  # 미완성 SSE 꼬리
                        self.wfile.write(b"0\r\n\r\n")  # 정상 chunked 종료 → EOF
                        self.wfile.flush()
                        self.close_connection = True
                    else:
                        chunk(b"id: 3\ndata: D\n\nid: 4\ndata: E\n\ndata: [DONE]\n\n0\r\n\r\n")
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Resumable)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = StreamClient(state_dir=Path(tmp))
                first = c.fetch(f"{base}/r", run_id="resume-1")
                self.assertFalse(first.complete)
                self.assertEqual(first.stop_reason, "EOF")
                self.assertEqual(first.text_extracted, "ABC")

                second = c.fetch(f"{base}/r", run_id="resume-1", resumed=True)
                self.assertTrue(second.complete)
                self.assertEqual(second.text_extracted, "ABCDE")
                self.assertEqual(second.resumed_from, "resume-1")
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertEqual(seen_headers, [None, "2"])

    def test_reconnect_without_event_ids(self) -> None:
        calls: list[int] = []

        class NoIds(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                calls.append(1)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if len(calls) == 1:
                    self.wfile.write(b"data: A\n\ndata: incom")
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(b"data: A\n\ndata: B\n\ndata: [DONE]\n\n")
                self.wfile.flush()

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(NoIds)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(f"{base}/n", max_reconnects=2, run_id="re-noid")
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertGreaterEqual(res.reconnects, 1)
        self.assertTrue(res.complete)
        self.assertIn("B", res.text_extracted)

    def test_reconnect_on_connect_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = StreamClient(state_dir=Path(tmp)).fetch(
                "http://127.0.0.1:1/x", max_reconnects=1, run_id="re-conn"
            )
        self.assertEqual(res.reconnects, 1)
        self.assertEqual(res.stop_reason, "TRANSPORT")
        self.assertEqual(res.error["code"], "SG-T001")

    def test_backoff_uses_server_retry(self) -> None:
        self.assertAlmostEqual(_backoff_delay(1, None), 0.2)
        self.assertAlmostEqual(_backoff_delay(3, None), 0.8)
        self.assertAlmostEqual(_backoff_delay(1, 500), 0.5)
        self.assertAlmostEqual(_backoff_delay(4, 1000), 8.0)
        self.assertAlmostEqual(_backoff_delay(50, 1000), 30.0)


class JsonRobustnessTests(unittest.TestCase):
    """SG-A2: 서버 데이터로 인한 RecursionError/ValueError 비복구 크래시 차단."""

    def _run_stdin(self, payload: bytes) -> tuple[int, str, str]:
        fake_stdin = mock.Mock()
        fake_stdin.buffer = io.BytesIO(payload)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", fake_stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["partial-json"])
        return code, out.getvalue(), err.getvalue()

    def test_deep_nesting_does_not_crash(self) -> None:
        code, out, err = self._run_stdin(b"[" * 30000)
        self.assertEqual(code, EXIT_PARTIAL_JSON)
        self.assertNotIn("Traceback", err)
        self.assertIn("SG-J002", err)

    def test_huge_integer_does_not_crash(self) -> None:
        code, out, err = self._run_stdin(b"9" * 4400)
        self.assertEqual(code, EXIT_PARTIAL_JSON)
        self.assertNotIn("Traceback", err)
        self.assertIn("SG-J002", err)

    def test_deep_nesting_json_mode_keeps_json_contract(self) -> None:
        fake_stdin = mock.Mock()
        fake_stdin.buffer = io.BytesIO(b"[" * 30000)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", fake_stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--json", "partial-json"])
        self.assertEqual(code, EXIT_PARTIAL_JSON)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], "SG-J002")
        self.assertNotIn("Traceback", err.getvalue())

    def test_text_path_deep_json_does_not_crash(self) -> None:
        deep = "[" * 600 + "]" * 600

        class Deep(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = f"data: {deep}\n\ndata: [DONE]\n\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Deep)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code, out, err = _main_quiet(
                    ["--json", "--state-dir", tmp, "fetch", base + "/d", "--run-id", "deep", "--text-path", "a.b"]
                )
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(code, EXIT_PARTIAL_JSON)
        self.assertNotIn("Traceback", err)
        self.assertEqual(json.loads(out)["events"], 1)


class ParserEdgeTests(unittest.TestCase):
    """SG-A7: 청크 경계에서 쪼개진 BOM, run_id 검증(SG-A16)."""

    def test_bom_split_across_chunks(self) -> None:
        from stream_guard.sse import SSEParser as _SSEParser

        raw = b"\xef\xbb\xbfdata: x\n\n"
        for split in (1, 2):
            with self.subTest(split=split):
                p = _SSEParser()
                evs = p.feed(raw[:split]) + p.feed(raw[split:])
                tail, _kind = p.finish()
                evs.extend(tail)
                self.assertEqual([e.data for e in evs], ["x"])

    def test_reserved_and_trailing_run_ids_rejected(self) -> None:
        from stream_guard.store import validate_run_id

        for bad in ("aux.txt", "COM1", "LPT9", "run.", "run "):
            with self.subTest(run_id=bad):
                with self.assertRaises(StoreError) as ctx:
                    validate_run_id(bad)
                self.assertEqual(ctx.exception.code, "SG-S003")
        self.assertEqual(validate_run_id("run-2026.12.07_ok"), "run-2026.12.07_ok")


class StoreSafetyTests(unittest.TestCase):
    """SG-A3/A4/A5/A6: 권한, 증분 해시, run 재사용 거부, seen_ids 상한."""

    def test_posix_permissions(self) -> None:
        if not POSIX:
            self.skipTest("POSIX 권한 테스트")
        old = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                st = PartialStore(Path(tmp) / "state")
                st.ensure_run("perm", url="https://x.test/sse", fingerprint="fp")
                st.append_text("perm", "secret")
                st.append_events("perm", [SSEEvent(index=0, data="secret")])
                st.checkpoint(
                    "perm",
                    events_count=1,
                    next_index=1,
                    last_event_id=None,
                    bytes_wire=1,
                    bytes_decoded=1,
                    stop_reason="DONE",
                    complete=True,
                )
                rdir = Path(tmp) / "state" / "perm"
                modes = {
                    "state": stat.S_IMODE((Path(tmp) / "state").stat().st_mode),
                    "run": stat.S_IMODE(rdir.stat().st_mode),
                    "text.part": stat.S_IMODE((rdir / "text.part").stat().st_mode),
                    "events.jsonl": stat.S_IMODE((rdir / "events.jsonl").stat().st_mode),
                    "partial.json": stat.S_IMODE((rdir / "partial.json").stat().st_mode),
                }
        finally:
            os.umask(old)
        self.assertEqual(modes["state"], 0o700)
        self.assertEqual(modes["run"], 0o700)
        self.assertEqual(modes["text.part"], 0o600)
        self.assertEqual(modes["events.jsonl"], 0o600)
        self.assertEqual(modes["partial.json"], 0o600)

    def test_checkpoint_does_not_reread_whole_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = PartialStore(Path(tmp))
            st.ensure_run("inc", url="https://x.test/sse", fingerprint="fp")
            st.append_text("inc", "a" * (512 * 1024))
            meta = st.checkpoint(
                "inc",
                events_count=1,
                next_index=1,
                last_event_id=None,
                bytes_wire=1,
                bytes_decoded=1,
                stop_reason="STREAMING",
                complete=False,
            )
            self.assertEqual(meta["text_bytes"], 512 * 1024)
            st.append_text("inc", "b")
            real_read_text = Path.read_text

            def fake_read_text(self_path, *a, **k):
                if self_path.name == "text.part":
                    raise AssertionError("text.part 전체 재독")
                return real_read_text(self_path, *a, **k)

            with mock.patch.object(Path, "read_text", fake_read_text), \
                    mock.patch.object(Path, "read_bytes", side_effect=AssertionError("text.part 전체 재독")):
                meta2 = st.checkpoint(
                    "inc",
                    events_count=2,
                    next_index=2,
                    last_event_id=None,
                    bytes_wire=2,
                    bytes_decoded=2,
                    stop_reason="STREAMING",
                    complete=False,
                )
            self.assertEqual(meta2["text_bytes"], 512 * 1024 + 1)
            import hashlib

            expected = hashlib.sha256(b"a" * (512 * 1024) + b"b").hexdigest()
            self.assertEqual(meta2["text_sha256"], expected)

    def test_existing_run_id_rejected_without_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = PartialStore(Path(tmp))
            st.ensure_run("dup", url="https://x.test/sse", fingerprint="fp")
            st.append_text("dup", "OLD")
            st.checkpoint(
                "dup",
                events_count=1,
                next_index=1,
                last_event_id="1",
                bytes_wire=3,
                bytes_decoded=3,
                stop_reason="DONE",
                complete=True,
            )
            with self.assertRaises(StoreError) as ctx:
                st.ensure_run("dup", url="https://x.test/sse", fingerprint="fp", resumed=False)
            self.assertEqual(ctx.exception.code, "SG-S006")
            self.assertEqual((st.run_dir("dup") / "text.part").read_text(encoding="utf-8"), "OLD")

    def test_run_id_reuse_through_cli_is_store_error(self) -> None:
        class Once(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = b"data: hello\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Once)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code1, _o1, _e1 = _main_quiet(["--state-dir", tmp, "fetch", base + "/once", "--run-id", "same"])
                code2, out2, err2 = _main_quiet(
                    ["--json", "--state-dir", tmp, "fetch", base + "/once", "--run-id", "same"]
                )
                text = (Path(tmp) / "same" / "text.part").read_text(encoding="utf-8")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(code1, EXIT_OK)
        self.assertEqual(code2, EXIT_STORE)
        self.assertNotIn("Traceback", err2)
        self.assertEqual(json.loads(out2)["error"]["code"], "SG-S006")
        self.assertEqual(text, "hello")

    def test_seen_ids_are_bounded(self) -> None:
        seen = _SeenIds(maxlen=100)
        for i in range(1000):
            seen.add(f"id-{i}")
        self.assertEqual(len(seen), 100)
        self.assertNotIn("id-0", seen)
        self.assertIn("id-999", seen)

    def test_long_stream_with_many_ids(self) -> None:
        class Many(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.close_connection = True
                payload = bytearray()
                for i in range(2000):
                    payload += f"id: {i}\ndata: x\n\n".encode()
                payload += b"data: [DONE]\n\n"
                try:
                    self.wfile.write(b"%x\r\n" % len(payload) + bytes(payload) + b"\r\n0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base, _ = _serve(Many)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(f"{base}/many", run_id="many")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertTrue(res.complete)
        self.assertEqual(res.events, 2000)
        self.assertEqual(res.skipped_events, 0)


if __name__ == "__main__":
    unittest.main()
