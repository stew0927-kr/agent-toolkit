"""SSRF·경로 봉인·압축 폭탄·새니타이즈·ReDoS (T-SEC-01..26)."""
from __future__ import annotations

import gzip
import json
import os
import stat
import time
import unittest

import support
from fetch_sentry import cli
from fetch_sentry import extractor as E
from fetch_sentry import policy as P
from fetch_sentry.models import ContractError


def url_check(url: str, *, contract=None, policy=None, addresses=None):
    """fake 네트워크로 `--url` 판정을 돌린다(소켓 0)."""
    contract = contract or support.load_contract()
    policy = policy or support.policy_obj()
    with support.fake_network({}, addresses=addresses or ("93.184.216.34",)):
        raw = E.fetch_url(url, policy=policy, contract=contract, allow_network=True,
                          limits=support.limits())
    return raw, support.judge_raw(raw, contract=contract, policy=policy)


class SecurityTests(unittest.TestCase):
    def test_sec01_policy_has_no_socket(self):
        source = (support.ROOT / "fetch_sentry" / "policy.py").read_text(encoding="utf-8")
        self.assertNotIn("import socket", source)

    def test_sec02_file_scheme(self):
        from fetch_sentry.models import NetworkError
        with support.fake_network({}):
            with self.assertRaises(NetworkError) as ctx:
                E.fetch_url("file:///etc/passwd", policy=support.policy_obj(),
                            contract=support.load_contract(), allow_network=True)
        self.assertEqual(ctx.exception.code, "FS-N001")
        self.assertEqual(int(ctx.exception.exit_code), 2)

    def test_sec03_userinfo(self):
        from fetch_sentry.models import NetworkError
        with support.fake_network({}):
            with self.assertRaises(NetworkError) as ctx:
                E.fetch_url("http://user:pass@shop.test/", policy=support.policy_obj(),
                            contract=support.load_contract(), allow_network=True)
        self.assertEqual(ctx.exception.code, "FS-N001")

    def test_sec04_loopback(self):
        _raw, report = url_check("http://127.0.0.1/")
        self.assertIn("ssrf", support.sub_codes(report))
        self.assertEqual(int(report.exit), 16)

    def test_sec05_private_range(self):
        _raw, report = url_check("http://10.0.0.5/")
        self.assertIn("ssrf", support.sub_codes(report))

    def test_sec06_metadata_link_local(self):
        _raw, report = url_check("http://169.254.169.254/latest/meta-data/")
        self.assertIn("ssrf", support.sub_codes(report))

    def test_sec07_metadata_hostname(self):
        _raw, report = url_check("http://metadata.google.internal/")
        self.assertIn("ssrf", support.sub_codes(report))

    def test_sec08_snapshot_outside_root(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract = support.load_contract()
            support.register(db, contract)
            outcome = support.L.record_run(db, support.make_record(contract))
            from fetch_sentry.models import InputError
            with self.assertRaises(InputError) as ctx:
                support.L.register_snapshot(
                    db, run_id=outcome.run_id,
                    snapshot_root=tmp.parent / "elsewhere", root=tmp,
                    body=b"x", sha256="a" * 64, content_type="text/html",
                    policy=support.policy_obj(), now=support.NOW)
            self.assertEqual(ctx.exception.code, "FS-S009")

    def test_sec09_html_outside_root(self):
        with support.temp_dir() as tmp:
            outside = tmp.parent / "secret.html"
            support.write_text(outside, "<p>secret</p>")
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--html", "../secret.html", "--contract",
                 "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 2)
            self.assertIn("FS-S005", err)

    @unittest.skipIf(os.name == "nt", "symlink test")
    def test_sec10_symlink_input(self):
        with support.temp_dir() as tmp:
            target = tmp / "real.html"
            support.write_text(target, support.list_html(3))
            link = tmp / "link.html"
            os.symlink(target, link)
            from fetch_sentry.models import InputError
            with self.assertRaises(InputError) as ctx:
                E.resolve_input(link, tmp)
            self.assertEqual(ctx.exception.code, "FS-S006")

    @unittest.skipIf(os.name == "nt", "fifo test")
    def test_sec11_fifo_input(self):
        with support.temp_dir() as tmp:
            fifo = tmp / "pipe"
            os.mkfifo(fifo)
            from fetch_sentry.models import InputError
            with self.assertRaises(InputError) as ctx:
                E.resolve_input(fifo, tmp)
            self.assertEqual(ctx.exception.code, "FS-S006")

    def test_sec12_gzip_bomb(self):
        raw = gzip.compress(b"\0" * (2 * 1024 * 1024))
        body, truncated, _warnings = E._decompress_body(raw, "gzip", 64 * 1024)
        self.assertTrue(truncated)
        self.assertLessEqual(len(body), 64 * 1024)

    def test_sec13_large_body_truncated(self):
        body, truncated, _warnings = E._decompress_body(b"x" * 100000, "identity", 1000)
        self.assertTrue(truncated)
        self.assertEqual(len(body), 1000)

    def test_sec14_escape_sequence(self):
        preview = cli.sanitize_preview("상품명\x1b[2J위험")
        self.assertIn("\\x1b", preview)
        self.assertNotIn("\x1b", preview)

    def test_sec15_token_redacted(self):
        preview = cli.sanitize_preview("token ghp_" + "A" * 20)
        self.assertIn("<redacted>", preview)
        self.assertNotIn("ghp_", preview)

    def test_sec16_bidi_escaped(self):
        preview = cli.sanitize_preview("가격\u202e원")
        self.assertIn("\\u202e", preview)

    def test_sec17_db_uri_prefix(self):
        from fetch_sentry.models import StoreError
        with self.assertRaises(StoreError) as ctx:
            support.L.resolve_db_path("file:x.db", support.ROOT)
        self.assertEqual(ctx.exception.code, "FS-S002")

    @unittest.skipIf(os.name == "nt", "Windows filenames cannot contain '?'")
    def test_sec18_db_question_mark_is_literal(self):
        with support.temp_dir() as tmp:
            path = support.L.resolve_db_path("a?mode=rw", tmp)
            support.L.initialize(path, root=tmp,
                                 policy_default_sha=P.policy_hash(support.policy_obj()))
            self.assertTrue(path.exists())
            self.assertEqual(path.name, "a?mode=rw")

    def test_sec19_contract_regex_redos(self):
        with self.assertRaises(ContractError) as ctx:
            support.load_contract(support.contract_dict(
                fields={"title": {"type": "text", "required": True,
                                  "regex": "(a+)+$"}}))
        self.assertEqual(ctx.exception.code, "FS-C006")

    def test_sec20_deep_html(self):
        html = "<div>" * 2000 + "x"
        dom = support.parse(html)
        self.assertTrue(dom.truncated)

    def test_sec21_tls_verification_on(self):
        context = E._tls_context(True)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, 2)      # ssl.CERT_REQUIRED == 2
        self.assertTrue(issubclass(E._PinnedHTTPSConnection, E._PinnedBase))

    def test_sec22_redirect_to_private(self):
        with support.fake_network({"https://shop.test/list":
                                   support.response("", status=302, headers={
                                       "location": "https://10.0.0.9/"})},
                                  addresses=("93.184.216.34",)):
            raw = E.fetch_url("https://shop.test/list", policy=support.policy_obj(),
                              contract=support.load_contract(), allow_network=True,
                              limits=support.limits())
        report = support.judge_raw(raw)
        self.assertIn("F019", support.codes(report))
        self.assertIn("ssrf", support.sub_codes(report))

    def test_sec23_ipv4_mapped(self):
        _raw, report = url_check("http://[::ffff:127.0.0.1]/")
        self.assertIn("ssrf", support.sub_codes(report))

    def test_sec24_redirect_loop(self):
        routes = {
            "https://shop.test/a": support.response("", status=302,
                                                    headers={"location": "/b"}),
            "https://shop.test/b": support.response("", status=302,
                                                    headers={"location": "/a"}),
        }
        with support.fake_network(routes, addresses=("93.184.216.34",)):
            raw = E.fetch_url("https://shop.test/a", policy=support.policy_obj(),
                              contract=support.load_contract(), allow_network=True,
                              limits=support.limits())
        self.assertEqual(raw.error, "redirect_loop")

    def test_sec25_location_too_large(self):
        big = "https://shop.test/" + "a" * 9000
        with support.fake_network({"https://shop.test/list":
                                   support.response("", status=302,
                                                    headers={"location": big})},
                                  addresses=("93.184.216.34",)):
            raw = E.fetch_url("https://shop.test/list", policy=support.policy_obj(),
                              contract=support.load_contract(), allow_network=True,
                              limits=support.limits())
        self.assertEqual(raw.error, "location_too_large")

    def test_sec26_robots_pattern_fast(self):
        pattern = "/*a*a*a*a*a*a*a*b"
        started = time.perf_counter()
        P.rule_matches(pattern, "/" + "a" * 20000)
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_sec27_cgnat_nat64_sixtofour(self):
        """R15: `is_private`가 놓치는 대역도 명시 표로 막는다."""
        for url in ("http://100.64.0.1/", "http://[64:ff9b::7f00:1]/",
                    "http://[2002:7f00:1::]/", "http://[::ffff:169.254.169.254]/"):
            _raw, report = url_check(url)
            self.assertIn("ssrf", support.sub_codes(report), url)
            self.assertEqual(int(report.exit), 16, url)

    def test_sec28_https_downgrade_refused(self):
        routes = {
            "https://shop.test/a": support.response("", status=302,
                                                    headers={"location":
                                                             "http://shop.test/b"}),
            "http://shop.test/b": support.response("ok"),
        }
        with support.fake_network(routes, addresses=("93.184.216.34",)) as transport:
            raw = E.fetch_url("https://shop.test/a", policy=support.policy_obj(),
                              contract=support.load_contract(), allow_network=True,
                              limits=support.limits())
        self.assertEqual(raw.error, "scheme_downgrade")
        self.assertEqual(transport.calls, ["https://shop.test/a"])

    def test_sec29_unknown_content_encoding(self):
        """모르는 Content-Encoding은 '빈 본문 EMPTY'가 아니라 F003(encoding) 13이다(§7.3)."""
        class _Headers(dict):
            def get(self, key, default=None):
                return dict.get(self, key.lower(), default)

        class _Resp:
            status = 200
            headers = _Headers({"content-encoding": "br"})

            def __init__(self):
                self._done = False

            def read(self, size):
                if self._done:
                    return b""
                self._done = True
                return b"compressed"

            def getheaders(self):
                return list(self.headers.items())

        class _Conn:
            def __init__(self, host, port, timeout=None):
                self.host, self.port = host, port

            def request(self, *args, **kwargs):
                return None

            def getresponse(self):
                return _Resp()

            def close(self):
                return None

        old = E._PinnedHTTPConnection
        E._PinnedHTTPConnection = _Conn
        try:
            response = E._http_transport("http://shop.test/list",
                                         policy=support.policy_obj(),
                                         pinned_ips=[support.PUBLIC_IP],
                                         deadline=time.monotonic() + 5)
        finally:
            E._PinnedHTTPConnection = old
        self.assertEqual(response.error, "encoding")
        raw = support.M.RawDoc(body=response.body, sha256=support.M.sha256_hex(b""),
                               mode="url", source="http://shop.test/list",
                               status=response.status, error=response.error,
                               warnings=response.warnings)
        report = support.judge_raw(raw)
        self.assertEqual(int(report.exit), 13)
        self.assertIn("encoding", support.sub_codes(report))

    def test_sec30_invalid_port(self):
        from fetch_sentry.models import NetworkError
        for url in ("http://shop.test:99999/", "http://shop.test:abc/"):
            with self.assertRaises(NetworkError) as ctx:
                E.validate_url(url)
            self.assertEqual(ctx.exception.code, "FS-N001")
            self.assertEqual(int(ctx.exception.exit_code), 2)

    def test_sec31_snapshot_sibling_prefix_is_outside(self):
        """`root/sub`의 스냅샷 루트 `root/subx`는 접두사가 같아도 밖이다(FS-S009)."""
        with support.temp_dir() as tmp:
            root = tmp / "sub"
            root.mkdir()
            (tmp / "subx").mkdir()
            db = support.init_ledger(root)
            contract = support.load_contract()
            support.register(db, contract)
            outcome = support.L.record_run(db, support.make_record(contract))
            from fetch_sentry.models import InputError
            with self.assertRaises(InputError) as ctx:
                support.L.register_snapshot(
                    db, run_id=outcome.run_id, snapshot_root=tmp / "subx", root=root,
                    body=b"x", sha256="a" * 64, content_type="text/html",
                    policy=support.policy_obj(), now=support.NOW)
            self.assertEqual(ctx.exception.code, "FS-S009")

    def test_sec32_pinned_https_keeps_host_and_pins_ip(self):
        """R13: `self.host`는 원래 호스트(SNI·인증서), 연결 목적지만 고정 IP다."""
        import socket as _socket
        calls = {}

        class _Sock:
            def getpeername(self):
                return (support.PUBLIC_IP, 443)

            def close(self):
                calls["closed"] = True

        def _create(address, timeout=None, source_address=None):
            calls["address"] = address
            return _Sock()

        class _Context:
            def wrap_socket(self, sock, server_hostname=None):
                calls["server_hostname"] = server_hostname
                return sock

        conn = E._PinnedHTTPSConnection("shop.test", 443, timeout=5)
        conn._pinned_ip = support.PUBLIC_IP
        conn._context = _Context()
        original = _socket.create_connection
        _socket.create_connection = _create
        try:
            conn.connect()
        finally:
            _socket.create_connection = original
        self.assertEqual(conn.host, "shop.test")
        self.assertEqual(calls["address"], (support.PUBLIC_IP, 443))
        self.assertEqual(calls["server_hostname"], "shop.test")


if __name__ == "__main__":
    unittest.main()
