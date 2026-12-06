"""stream-guard 포괄 테스트 (1바이트 분할, UTF-8, gzip 폭탄, 취소, 커밋 경계, 로컬 서버, CLI)."""

from __future__ import annotations

import gzip
import hashlib
import http.server
import json
from pathlib import Path
import random
import tempfile
import threading
import time
import unittest
import zlib

from stream_guard.cancel import CancelToken, Deadline
from stream_guard.cli import exit_code_for_result, main
from stream_guard.client import StreamClient
from stream_guard.errors import (
    EXIT_CANCELLED,
    EXIT_DEADLINE,
    EXIT_EOF,
    EXIT_OK,
    EXIT_PARTIAL_JSON,
    EXIT_PROTOCOL,
    EXIT_STORE,
    EXIT_USAGE,
    ProtocolError,
    StoreError,
    UsageError,
)
from stream_guard.models import StreamResult, mask_url
from stream_guard.partialjson import PartialJSONParser
from stream_guard.sse import SSEParser, sse_tail_kind
from stream_guard.store import PartialStore, atomic_write, request_fingerprint


class SSEParserTests(unittest.TestCase):
    def test_one_byte_feed_utf8_and_crlf(self) -> None:
        raw = b"\xef\xbb\xbf: comment\r\nevent: tok\r\nid: 10\r\nretry: 500\r\ndata: \xec\x95\x88\xeb\x85\x95\r\ndata: \xed\x95\x98\xec\x84\xb8\xec\x9a\x94\r\n\r\ndata: [DONE]\n\n"
        p = SSEParser()
        evs = []
        for i in range(len(raw)):
            evs.extend(p.feed(raw[i : i + 1]))
        tail_evs, kind = p.finish()
        evs.extend(tail_evs)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].event, "tok")
        self.assertEqual(evs[0].id, "10")
        self.assertEqual(evs[0].retry, 500)
        self.assertEqual(evs[0].data, "안녕\n하세요")
        self.assertTrue(p.saw_done)
        self.assertEqual(kind, "empty")

    def test_random_splits_invariant(self) -> None:
        raw = ("data: alpha\n\ndata: beta\r\n\r\ndata: gamma\n\n").encode("utf-8")
        rng = random.Random(42)
        for _ in range(25):
            p = SSEParser()
            pos = 0
            evs = []
            while pos < len(raw):
                step = rng.randint(1, 5)
                evs.extend(p.feed(raw[pos : pos + step]))
                pos += step
            t_evs, kind = p.finish()
            evs.extend(t_evs)
            self.assertEqual([e.data for e in evs], ["alpha", "beta", "gamma"])
            self.assertEqual(kind, "empty")

    def test_cr_at_chunk_boundary_waits_for_lf(self) -> None:
        p = SSEParser()
        e1 = p.feed(b"data: one\r")
        self.assertEqual(e1, [])
        e2 = p.feed(b"\n\r\n")
        self.assertEqual(len(e2), 1)
        self.assertEqual(e2[0].data, "one")

    def test_incomplete_tail_detected_on_finish(self) -> None:
        p = SSEParser()
        self.assertEqual(p.feed(b"data: half"), [])
        evs, kind = p.finish()
        self.assertEqual(evs, [])
        self.assertEqual(kind, "incomplete_event")
        self.assertEqual(sse_tail_kind(p.pending_tail()), "incomplete_event")

    def test_max_event_bytes_enforced(self) -> None:
        p = SSEParser(max_event_bytes=128)
        with self.assertRaises(ProtocolError):
            p.feed(b"data: " + b"a" * 200 + b"\n\n")


class PartialJSONTests(unittest.TestCase):
    def test_scalar_boundary_a_rule(self) -> None:
        pj = PartialJSONParser()
        self.assertEqual(pj.feed("123").pieces, [])
        self.assertEqual(pj.feed("456").pieces, [])
        res = pj.finish()
        self.assertEqual(res.pieces, [123456])
        self.assertTrue(res.is_complete)
        self.assertTrue(res.is_strict)

    def test_incomplete_object_preview_and_strict_false(self) -> None:
        pj = PartialJSONParser()
        snap = pj.feed('{"name": "완두", "items": [1, 2')
        self.assertFalse(snap.is_complete)
        self.assertFalse(snap.is_strict)
        self.assertEqual(snap.preview, {"name": "완두", "items": [1, 2]})

    def test_continuous_objects(self) -> None:
        pj = PartialJSONParser()
        snap = pj.feed('{"a":1}{"b":2}')
        self.assertEqual(snap.pieces, [{"a": 1}, {"b": 2}])
        self.assertTrue(snap.is_complete)
        self.assertFalse(snap.is_strict)


class StoreTests(unittest.TestCase):
    def test_commit_boundary_recovers_uncommitted_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = PartialStore(Path(tmp))
            st.ensure_run("run1", url="https://x.test/sse?api_key=TOPSECRET", fingerprint="fp")
            st.append_text("run1", "committed ")
            st.checkpoint(
                "run1",
                events_count=1,
                next_index=1,
                last_event_id="1",
                bytes_wire=10,
                bytes_decoded=10,
                stop_reason="STREAMING",
                complete=False,
            )
            st.append_text("run1", "uncommitted")
            text, recovered = st.resume_text("run1")
            self.assertEqual(text, "committed uncommitted")
            self.assertTrue(recovered)
            self.assertNotIn("TOPSECRET", st.load_meta("run1")["url"])

    def test_prefix_corruption_raises_store_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st = PartialStore(Path(tmp))
            st.ensure_run("run2", url="https://x.test/sse", fingerprint="fp")
            st.append_text("run2", "abc")
            st.checkpoint(
                "run2",
                events_count=1,
                next_index=1,
                last_event_id=None,
                bytes_wire=3,
                bytes_decoded=3,
                stop_reason="DONE",
                complete=True,
            )
            tpath = st.run_dir("run2") / "text.part"
            tpath.write_bytes(b"xyz")
            with self.assertRaises(StoreError):
                st.resume_text("run2")


class HttpMockTests(unittest.TestCase):
    def _serve(self, handler_cls):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def test_clean_eof_without_done_and_204_are_complete(self) -> None:
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/204":
                    self.send_response(204)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: hello\n\n")

            def log_message(self, *args):
                pass

        srv, base = self._serve(H)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = StreamClient(state_dir=Path(tmp))
                r1 = c.fetch(f"{base}/ok", run_id="r-eof")
                self.assertTrue(r1.complete)
                self.assertEqual(r1.stop_reason, "DONE")
                self.assertEqual(r1.events, 1)

                r2 = c.fetch(f"{base}/204", run_id="r-204")
                self.assertTrue(r2.complete)
                self.assertEqual(r2.events, 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_gzip_bomb_blocked_early(self) -> None:
        bomb = gzip.compress(b"data: " + b"x" * (2 * 1024 * 1024) + b"\n\n")

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(bomb)))
                self.end_headers()
                self.wfile.write(bomb)

            def log_message(self, *args):
                pass

        srv, base = self._serve(H)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = StreamClient(max_decoded_bytes=256 * 1024, state_dir=Path(tmp))
                res = c.fetch(f"{base}/bomb", run_id="r-bomb")
                self.assertFalse(res.complete)
                self.assertEqual(res.stop_reason, "PROTOCOL")
                self.assertLessEqual(res.bytes_decoded, 256 * 1024)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cancel_token_closes_socket_and_preserves_partial(self) -> None:
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self.wfile.write(b"id: 1\ndata: first\n\n")
                    self.wfile.flush()
                    time.sleep(5.0)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv, base = self._serve(H)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = StreamClient(state_dir=Path(tmp))
                tok = CancelToken()
                threading.Timer(0.15, lambda: tok.cancel("stop")).start()
                res = c.fetch(f"{base}/slow", token=tok, run_id="r-cancel")
                self.assertFalse(res.complete)
                self.assertEqual(res.stop_reason, "CANCELLED")
                self.assertEqual(res.events, 1)
                self.assertEqual(res.text_extracted, "first")
                self.assertEqual(exit_code_for_result(res, allow_partial=False), EXIT_CANCELLED)
                self.assertEqual(exit_code_for_result(res, allow_partial=True), EXIT_OK)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_reconnect_last_event_id_and_dedup(self) -> None:
        calls = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.headers.get("Last-Event-ID"))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if len(calls) == 1:
                    self.wfile.write(b"id: 1\ndata: A\n\ndata: incomplete")
                else:
                    # id 1 중복 재전송 + id 2 신규 + 완료
                    self.wfile.write(b"id: 1\ndata: A\n\nid: 2\ndata: B\n\ndata: [DONE]\n\n")

            def log_message(self, *args):
                pass

        srv, base = self._serve(H)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = StreamClient(state_dir=Path(tmp))
                res = c.fetch(f"{base}/re", max_reconnects=1, run_id="r-re")
                self.assertTrue(res.complete)
                self.assertEqual(res.reconnects, 1)
                self.assertEqual(res.events, 2)
                self.assertEqual(res.skipped_events, 1)
                self.assertEqual(res.text_extracted, "AB")
                self.assertEqual(calls, [None, "1"])
        finally:
            srv.shutdown()
            srv.server_close()


class CLITests(unittest.TestCase):
    def test_global_options_before_and_after_subcommand(self) -> None:
        self.assertEqual(main(["--json", "selftest"]), 0)
        self.assertEqual(main(["selftest", "--json"]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["--state-dir", tmp, "doctor"]), 0)
            self.assertEqual(main(["doctor", "--state-dir", tmp]), 0)

    def test_mask_url_redacts_secrets(self) -> None:
        m = mask_url("https://user:pw@example.com/sse?key=abc&q=1")
        self.assertNotIn("pw", m)
        self.assertNotIn("abc", m)
        self.assertIn("q=1", m)


if __name__ == "__main__":
    unittest.main()
