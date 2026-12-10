"""새 CLI 옵션 회귀 테스트 — `--out`·`--text`·`--data-join`·`--max-events`.

PLAN §9.2의 옵션 표에는 있었지만 CLI에 없던 네 옵션과, 조용히 무시되던
`--data`+`--data-file` 충돌을 고정한다.
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from stream_guard.cli import main
from stream_guard.errors import EXIT_PROTOCOL, EXIT_USAGE
from stream_guard.sse import SSEParser


def _serve(handler_cls) -> tuple[http.server.ThreadingHTTPServer, str]:
    class QuietServer(http.server.ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            pass

    srv = QuietServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _sse_handler(events: list[str], done: bool = True):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802 - http.server 계약
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for index, data in enumerate(events):
                    payload = f"id: {index}\ndata: {data}\n\n".encode()
                    self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                    self.wfile.flush()
                if done:
                    payload = b"data: [DONE]\n\n"
                    self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass

        def log_message(self, *args):
            pass

    return Handler


def _main_quiet(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class ParserMaxEventsTests(unittest.TestCase):
    def test_limit_raises_sg_p005_at_the_n_plus_one_event(self):
        parser = SSEParser(max_events=2)
        self.assertEqual(len(parser.feed(b"data: a\n\ndata: b\n\n")), 2)
        with self.assertRaises(Exception) as caught:
            parser.feed(b"data: c\n\n")
        self.assertEqual(getattr(caught.exception, "code", None), "SG-P005")

    def test_zero_and_none_mean_unlimited(self):
        for limit in (0, None):
            parser = SSEParser(max_events=limit)
            self.assertEqual(len(parser.feed(b"data: a\n\n" * 50)), 50)

    def test_negative_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            SSEParser(max_events=-1)

    def test_start_index_does_not_count_towards_the_limit(self):
        # 재개(start_index=10)에서도 상한은 "이 파서가 만든 개수"로 센다(L-11).
        parser = SSEParser(start_index=10, max_events=1)
        events = parser.feed(b"data: a\n\n")
        self.assertEqual(events[0].index, 10)
        with self.assertRaises(Exception):
            parser.feed(b"data: b\n\n")


class OutOptionTests(unittest.TestCase):
    def test_out_writes_text_atomically_and_prints_a_summary(self):
        srv, base = _serve(_sse_handler(["hello ", "world"]))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "out" / "answer.txt"
                code, out, err = _main_quiet(
                    ["fetch", base + "/s", "--out", str(target), "--state-dir", tmp]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(target.read_text(encoding="utf-8"), "hello world")
                self.assertIn("hello world", target.read_text(encoding="utf-8"))
                self.assertIn("answer.txt", out)
                self.assertNotIn("hello ", out)  # 텍스트는 stdout으로 가지 않는다
                leftovers = [p.name for p in target.parent.iterdir() if p.name != "answer.txt"]
                self.assertEqual(leftovers, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_out_with_events_keeps_ndjson_on_stdout(self):
        srv, base = _serve(_sse_handler(["a", "b"]))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "text.part"
                code, out, err = _main_quiet(
                    ["fetch", base + "/s", "--events", "--out", str(target), "--state-dir", tmp]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(target.read_text(encoding="utf-8"), "ab")
                lines = [line for line in out.splitlines() if line.startswith("{")]
                self.assertEqual(len(lines), 2)
                for line in lines:
                    json.loads(line)  # NDJSON 계약
        finally:
            srv.shutdown()
            srv.server_close()

    def test_out_with_events_keeps_stdout_pure_ndjson(self):
        # `--events`의 stdout은 "한 줄 = JSON 한 개" 계약이다. `--out` 요약을
        # stdout에 붙이면 소비자의 JSON 파서가 깨진다.
        srv, base = _serve(_sse_handler(["a", "b"]))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "text.part"
                code, out, err = _main_quiet(
                    ["fetch", base + "/s", "--events", "--out", str(target), "--state-dir", tmp]
                )
                self.assertEqual(code, 0, err)
                for line in out.splitlines():
                    json.loads(line)  # 전 줄이 NDJSON이어야 한다
                self.assertEqual(len(out.splitlines()), 2)
                self.assertNotIn("stream-guard: events", out)
                self.assertIn("stream-guard: events", err)
                self.assertEqual(target.read_text(encoding="utf-8"), "ab")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_data_join_separates_events(self):
        srv, base = _serve(_sse_handler(["a", "b", "c"]))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "joined.txt"
                code, _, err = _main_quiet(
                    ["fetch", base + "/s", "--out", str(target), "--data-join", "|", "--state-dir", tmp]
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(target.read_text(encoding="utf-8"), "a|b|c")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_max_events_stops_the_stream_with_a_protocol_error(self):
        srv, base = _serve(_sse_handler(["a", "b", "c", "d"]))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                code, out, err = _main_quiet(
                    ["fetch", base + "/s", "--max-events", "2", "--state-dir", tmp]
                )
                self.assertEqual(code, EXIT_PROTOCOL, err)
                self.assertIn("SG-P005", err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(out, "ab")
        finally:
            srv.shutdown()
            srv.server_close()


class OptionConflictTests(unittest.TestCase):
    def test_events_with_explicit_text_is_usage(self):
        code, _, err = _main_quiet(["fetch", "http://127.0.0.1:1/x", "--events", "--text"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U003", err)

    def test_events_with_text_path_is_usage(self):
        code, _, err = _main_quiet(
            ["fetch", "http://127.0.0.1:1/x", "--events", "--text-path", "delta"]
        )
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U003", err)

    def test_text_path_with_no_text_is_usage(self):
        code, _, err = _main_quiet(
            ["fetch", "http://127.0.0.1:1/x", "--text-path", "delta", "--no-text"]
        )
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U003", err)

    def test_data_and_data_file_is_usage(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{}")
            path = handle.name
        try:
            code, _, err = _main_quiet(
                ["fetch", "http://127.0.0.1:1/x", "--data", "{}", "--data-file", path]
            )
        finally:
            os.unlink(path)
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U003", err)

    def test_negative_max_events_is_usage(self):
        code, _, err = _main_quiet(["fetch", "http://127.0.0.1:1/x", "--max-events", "-1"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U004", err)

    def test_empty_out_path_is_usage(self):
        # 빈 값은 조용히 "--out 없음"으로 처리하지 않는다(텍스트가 예상 밖 stdout으로 샌다).
        code, out, err = _main_quiet(["fetch", "http://127.0.0.1:1/x", "--out", ""])
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("SG-U003", err)
        self.assertEqual(out, "")


class LauncherTests(unittest.TestCase):
    """bin/ 런처: POSIX에서 실행되고, .cmd는 CRLF만 쓴다(cmd 파서가 LF에서 깨진다)."""

    ROOT = Path(__file__).resolve().parent.parent

    def test_posix_launcher_is_executable_and_runs(self):
        sh = self.ROOT / "bin" / "stream-guard"
        self.assertTrue(sh.is_file())
        if os.name != "posix":
            self.skipTest("POSIX 실행 권한은 POSIX에서만 검사합니다")
        self.assertTrue(os.access(sh, os.X_OK), "bin/stream-guard에 실행 권한이 없다")
        out = subprocess.run([str(sh), "--version"], capture_output=True, text=True, timeout=60)
        self.assertEqual(0, out.returncode, out.stderr)
        self.assertIn("stream-guard", out.stdout)

    def test_windows_launcher_uses_crlf_only(self):
        raw = (self.ROOT / "bin" / "stream-guard.cmd").read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        text = raw.decode("utf-8")
        invocations = [line.strip() for line in text.splitlines() if "-m stream_guard" in line]
        self.assertEqual(["%PY% -m stream_guard %*"], invocations)


if __name__ == "__main__":
    unittest.main()
