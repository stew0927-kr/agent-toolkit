"""stream-guard 개선 회귀 테스트.

- gzip 다중 member(연결된 gzip 스트림) 꼬리 유실
- 한 연결 안에서 id가 고정된 서버의 이벤트가 중복 제거로 사라지는 문제
- URL 마스킹이 놓치던 공급자별 토큰 표기
- --data/--data-file 동시 지정, 빈 --text-path, 헤더 개행 주입
- 사용법 오류가 부분 결과에 CANCELLED로 기록되던 문제
"""

from __future__ import annotations

import contextlib
import gzip
import http.server
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

from stream_guard import cli as cli_mod
from stream_guard.client import StreamClient, _StreamDecompressor
from stream_guard.errors import EXIT_USAGE, UsageError
from stream_guard.models import StreamResult, mask_url
from stream_guard.store import PartialStore


class _Server:
    """테스트용 1회성 HTTP 서버."""

    def __init__(self, handler_cls: type[http.server.BaseHTTPRequestHandler]) -> None:
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class MultiMemberGzipTests(unittest.TestCase):
    def test_two_gzip_members_are_both_decoded(self) -> None:
        first = b"data: A\n\n"
        second = b"data: B\n\n"
        wire = gzip.compress(first) + gzip.compress(second)
        dec = _StreamDecompressor("gzip", max_decoded_bytes=1024)
        out = b"".join(dec.feed(wire))
        self.assertEqual(out, first + second)

    def test_member_boundary_split_across_chunks(self) -> None:
        body = b"".join(b"data: %d\n\n" % i for i in range(20))
        parts = [b"data: 0\n\n", b"data: 1\n\n"]
        rest = body[len(b"".join(parts)):]
        wire = b"".join(gzip.compress(p) for p in parts) + gzip.compress(rest)
        dec = _StreamDecompressor("gzip", max_decoded_bytes=4096)
        out = bytearray()
        # 1바이트씩 넣어 member 경계가 청크 경계와 겹치지 않게 한다.
        for i in range(len(wire)):
            out += b"".join(dec.feed(wire[i : i + 1]))
        self.assertEqual(bytes(out), body)

    def test_gzip_member_still_respects_decoded_cap(self) -> None:
        from stream_guard.errors import ProtocolError

        wire = gzip.compress(b"x" * 5000) + gzip.compress(b"y" * 5000)
        dec = _StreamDecompressor("gzip", max_decoded_bytes=6000)
        with self.assertRaises(ProtocolError):
            for _ in dec.feed(wire):
                pass

    def test_single_member_unchanged(self) -> None:
        body = b"data: hello\n\n"
        dec = _StreamDecompressor("gzip", max_decoded_bytes=1024)
        self.assertEqual(b"".join(dec.feed(gzip.compress(body))), body)


class FixedIdDedupeTests(unittest.TestCase):
    """서버가 같은 id를 반복하는 정상 스트림에서 이벤트를 잃지 않아야 한다."""

    def test_constant_event_id_does_not_drop_events(self) -> None:
        class Fixed(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 계약
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.close_connection = True
                payload = (
                    b"id: 0\ndata: A\n\n"
                    b"id: 0\ndata: B\n\n"
                    b"id: 0\ndata: C\n\n"
                    b"data: [DONE]\n\n"
                )
                self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n0\r\n\r\n")
                self.wfile.flush()

            def log_message(self, *args) -> None:
                pass

        srv = _Server(Fixed)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(f"{srv.base}/fixed", run_id="fixed-id")
        finally:
            srv.close()
        self.assertTrue(res.complete)
        self.assertEqual(res.events, 3)
        self.assertEqual(res.skipped_events, 0)
        self.assertEqual(res.text_extracted, "ABC")

    def test_reconnect_replay_is_still_deduped(self) -> None:
        calls: list[str | None] = []

        class Replay(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:  # noqa: N802
                last = self.headers.get("Last-Event-ID")
                calls.append(last)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if len(calls) == 1:
                    self.wfile.write(b"id: 7\ndata: A\n\ndata: incom")
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(b"id: 7\ndata: A\n\nid: 8\ndata: B\n\ndata: [DONE]\n\n")
                self.wfile.flush()

            def log_message(self, *args) -> None:
                pass

        srv = _Server(Replay)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = StreamClient(state_dir=Path(tmp)).fetch(
                    f"{srv.base}/replay", max_reconnects=1, run_id="replay"
                )
        finally:
            srv.close()
        self.assertTrue(res.complete)
        self.assertEqual(res.skipped_events, 1)
        self.assertEqual(res.text_extracted, "AB")
        self.assertEqual(calls, [None, "7"])


class MaskUrlTests(unittest.TestCase):
    def test_provider_token_spellings_are_masked(self) -> None:
        url = (
            "https://api.example.com/sse?access_token=a1&refreshToken=b2"
            "&client_secret=c3&x-api-key=d4&session_id=e5&q=keep"
        )
        masked = mask_url(url)
        for leaked in ("a1", "b2", "c3", "d4", "e5"):
            self.assertNotIn(leaked, masked)
        self.assertIn("q=keep", masked)

    def test_harmless_keys_stay_readable(self) -> None:
        masked = mask_url("https://example.com/sse?model=gpt&cursor=42&stream=true")
        self.assertIn("model=gpt", masked)
        self.assertIn("cursor=42", masked)

    def test_userinfo_is_masked_but_host_kept(self) -> None:
        masked = mask_url("https://alice:hunter2@example.com/sse")
        self.assertNotIn("hunter2", masked)
        self.assertIn("example.com", masked)


class UsageValidationTests(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_data_and_data_file_together_is_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "body.json"
            path.write_text("{}", encoding="utf-8")
            code, _out, err = self._run(
                [
                    "fetch",
                    "http://127.0.0.1:1/x",
                    "--data",
                    "{}",
                    "--data-file",
                    str(path),
                    "--no-save-partial",
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("SG-U003", err)

    def test_empty_text_path_is_usage_error(self) -> None:
        code, _out, err = self._run(
            ["fetch", "http://127.0.0.1:1/x", "--text-path", "   ", "--no-save-partial"]
        )
        self.assertEqual(code, 1)
        self.assertIn("SG-U003", err)

    def test_header_with_newline_is_rejected(self) -> None:
        code, _out, err = self._run(
            ["fetch", "http://127.0.0.1:1/x", "-H", "X-Test: a\r\nX-Evil: b", "--no-save-partial"]
        )
        self.assertEqual(code, 1)
        self.assertIn("SG-U005", err)

    def test_usage_stop_reason_maps_to_exit_usage(self) -> None:
        result = StreamResult(stop_reason="USAGE", complete=False)
        self.assertEqual(cli_mod.exit_code_for_result(result), EXIT_USAGE)

    def test_usage_error_inside_fetch_is_recorded_as_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UsageError):
                StreamClient(state_dir=Path(tmp)).fetch(
                    "http://127.0.0.1:99999/x", run_id="bad-port"
                )
            meta = PartialStore(Path(tmp)).load_meta("bad-port")
        self.assertEqual(meta["stop_reason"], "USAGE")
        self.assertFalse(meta["complete"])


if __name__ == "__main__":
    unittest.main()
