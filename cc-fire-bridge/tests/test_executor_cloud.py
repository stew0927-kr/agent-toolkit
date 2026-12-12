import dataclasses
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge import executor
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.executor import build_url, fire_cloud


class ExecutorCloudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        support.stop_servers()
        cls._tmp.cleanup()

    def env(self, url="https://api.claude.ai", name=None, **overrides):
        values = {"executor.cloud.routine_id": "r-1",
                  "executor.cloud.base_url": url,
                  "executor.cloud.research_preview": False,
                  "executor.cloud.allow_insecure_loopback": url.startswith("http://")}
        values.update(overrides)
        _repo, _cfg, config = support.make_env(
            self.tmp, name or f"cloud-{abs(hash(url)) % 100000}",
            **values)
        return config

    def fire(self, config, *, prompt="PROMPT", env=None):
        return fire_cloud(config, prompt, attempt_id="att-" + "0" * 20,
                          task_id="TASK-001", idem_key="i" * 64, patterns=(),
                          env=env or {"CFB_CLOUD_TOKEN": "token-value-1234"})

    def test_ec01_build_url(self):
        config = self.env()
        self.assertEqual(build_url(config),
                         "https://api.claude.ai/v1/claude_code/routines/r-1/fire")

    def test_ec02_routine_encoded(self):
        config = self.env()
        cloud = dataclasses.replace(config.cloud, routine_id="a/b")
        config = dataclasses.replace(config, cloud=cloud)
        self.assertIn("/routines/a%2Fb/fire", build_url(config))

    def test_ec03_202_session(self):
        url, _requests = support.start_fake_server([
            {"status": 202, "body": b'{"session_id": "ses-9"}'}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "fired")
        self.assertEqual(outcome.session_id, "ses-9")

    def test_ec04_aliases(self):
        url, _requests = support.start_fake_server([
            {"status": 200,
             "body": b'{"id": "ses-alias", "url": "https://claude.ai/x"}'}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "fired")
        self.assertEqual(outcome.session_id, "ses-alias")
        self.assertEqual(outcome.session_url, "https://claude.ai/x")

    def test_ec05_no_session(self):
        url, _requests = support.start_fake_server([
            {"status": 202, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "fired")
        self.assertIn("CFB-W004", outcome.warnings)

    def test_ec06_401(self):
        url, _requests = support.start_fake_server([
            {"status": 401, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "blocked")
        self.assertEqual(outcome.error_code, "CFB-G012")

    def test_ec07_403(self):
        url, _requests = support.start_fake_server([
            {"status": 403, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.error_code, "CFB-G012")

    def test_ec08_429_retry_after(self):
        url, _requests = support.start_fake_server([
            {"status": 429, "headers": {"Retry-After": "30"}, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.error_code, "CFB-G009")
        self.assertEqual(outcome.retry_after, 30)
        self.assertIn("CFB-W015", outcome.warnings)

    def test_ec09_500(self):
        url, _requests = support.start_fake_server([
            {"status": 500, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "unconfirmed")
        self.assertEqual(outcome.error_code, "CFB-X008")

    def test_ec10_400(self):
        url, _requests = support.start_fake_server([
            {"status": 400, "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "blocked")
        self.assertEqual(outcome.error_code, "CFB-X007")

    def test_ec11_redirect_rejected(self):
        url, _requests = support.start_fake_server([
            {"status": 302, "headers": {"Location": "https://evil.example"},
             "body": b"{}"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.error_code, "CFB-X010")

    def test_ec12_connection_refused(self):
        config = self.env("http://127.0.0.1:1")
        outcome = self.fire(config)
        self.assertEqual(outcome.kind, "failed")
        self.assertEqual(outcome.error_code, "CFB-X006")

    def test_ec13_read_timeout(self):
        config = self.env()

        def boom(*args, **kwargs):
            raise socket.timeout("timed out")

        original = executor._post
        executor._post = boom
        try:
            outcome = self.fire(config)
        finally:
            executor._post = original
        self.assertEqual(outcome.kind, "unconfirmed")
        self.assertEqual(outcome.error_code, "CFB-X006")

    def test_ec14_plain_http_remote(self):
        config = self.env()
        cloud = dataclasses.replace(config.cloud, base_url="http://api.example.com")
        config = dataclasses.replace(config, cloud=cloud)
        outcome = self.fire(config)
        self.assertEqual(outcome.error_code, "CFB-X010")

    def test_ec15_body_extra_merged(self):
        url, requests = support.start_fake_server([
            {"status": 202, "body": b'{"session_id": "s"}'}])
        config = self.env(url, **{"executor.cloud.body_extra_json": '{"trace": 1}'})
        self.fire(config)
        body = json.loads(requests[0]["body"].decode("utf-8"))
        self.assertEqual(body["trace"], 1)
        self.assertIn("prompt", body)
        self.assertIn("metadata", body)

    def test_ec16_body_extra_prompt_conflict(self):
        with self.assertRaises(CfbError) as ctx:
            self.env(name="conflict",
                     **{"executor.cloud.body_extra_json": '{"prompt": "x"}'})
        self.assertEqual(ctx.exception.code, "CFB-E103")

    def test_ec17_not_json(self):
        url, _requests = support.start_fake_server([
            {"status": 202, "body": b"not json at all"}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.kind, "unconfirmed")
        self.assertEqual(outcome.error_code, "CFB-X009")

    def test_ec18_response_too_large(self):
        url, _requests = support.start_fake_server([
            {"status": 202, "body": b"x" * (70 * 1024)}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.error_code, "CFB-X011")

    def test_ec19_headers(self):
        url, requests = support.start_fake_server([
            {"status": 202, "body": b'{"session_id": "s"}'}])
        token = "token-value-1234"
        outcome = self.fire(self.env(url), env={"CFB_CLOUD_TOKEN": token})
        headers = {k.lower(): v for k, v in requests[0]["headers"].items()}
        self.assertEqual(headers["authorization"], f"Bearer {token}")
        self.assertIn("application/json", headers["content-type"])
        self.assertNotIn(token, outcome.detail)

    def test_ec20_no_retry(self):
        url, requests = support.start_fake_server([
            {"status": 500, "body": b"{}"}])
        self.fire(self.env(url))
        self.assertEqual(len(requests), 1)

    def test_ec21_session_url_sanitized(self):
        url, _requests = support.start_fake_server([
            {"status": 202,
             "body": b'{"session_id": "s", "session_url": '
                     b'"https://claude.ai/s/1?token=abc#frag"}'}])
        outcome = self.fire(self.env(url))
        self.assertEqual(outcome.session_url, "https://claude.ai/s/1")
        self.assertIn("CFB-W004", outcome.warnings)

    def test_ec22_body_extra_metadata_conflict(self):
        with self.assertRaises(CfbError) as ctx:
            self.env(name="conflict2",
                     **{"executor.cloud.body_extra_json": '{"metadata": 1}'})
        self.assertEqual(ctx.exception.code, "CFB-E103")


if __name__ == "__main__":
    unittest.main()
