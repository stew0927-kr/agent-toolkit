"""최장 일치·캐시·요율·교차 검증·퍼센트 인코딩·잘림 (T-ROB-01..20)."""
from __future__ import annotations

import json
import time
import unittest

import support
from fetch_sentry import extractor as E
from fetch_sentry import ledger as L
from fetch_sentry import policy as P
from fetch_sentry.models import RateLimited


def robots(text: str, url: str = "/", ua: str = "fetch-sentry/0.1"):
    return P.allows(P.parse_robots(text, ua), url, ua)


class RobotsTests(unittest.TestCase):
    def test_rob01_empty_disallow_allows(self):
        self.assertTrue(robots("User-agent: *\nDisallow:\n", "/anything"))

    def test_rob02_disallow_prefix(self):
        text = "User-agent: *\nDisallow: /private\n"
        self.assertFalse(robots(text, "/private/x"))
        report = support.judge_raw(support.page_raw("", mode="url",
                                                    source="https://x.test/private/x",
                                                    error="policy:robots"))
        self.assertIn("F018", support.codes(report))
        self.assertEqual(int(report.exit), 16)

    def test_rob03_longest_match_wins(self):
        text = "User-agent: *\nDisallow: /p\nAllow: /p/x\n"
        self.assertTrue(robots(text, "/p/x/1"))
        self.assertFalse(robots(text, "/p/y"))

    def test_rob04_wildcard_end_anchor(self):
        text = "User-agent: *\nDisallow: /*.json$\n"
        self.assertFalse(robots(text, "/a/b.json"))
        self.assertTrue(robots(text, "/a/b.html"))

    def test_rob05_prefix_is_not_segment(self):
        # RFC 9309 §2.2.2: 규칙은 경로 **접두사**로 매치된다(`/a`는 `/abc`도 막는다).
        text = "User-agent: *\nDisallow: /a\n"
        self.assertFalse(robots(text, "/abc"))

    def test_rob06_specific_group_wins(self):
        text = ("User-agent: *\nDisallow: /\n\n"
                "User-agent: fetch-sentry\nDisallow:\n")
        self.assertTrue(robots(text, "/list"))

    def test_rob07_partial_token_group(self):
        text = ("User-agent: *\nDisallow: /\n\n"
                "User-agent: fetch-sentry/0.1\nDisallow: /x\n")
        self.assertTrue(robots(text, "/list"))
        self.assertFalse(robots(text, "/x/1"))

    def test_rob08_star_fallback(self):
        text = "User-agent: otherbot\nDisallow: /\n\nUser-agent: *\nDisallow: /no\n"
        self.assertTrue(robots(text, "/yes"))
        self.assertFalse(robots(text, "/no"))

    def test_rob09_robots_404_allows(self):
        with support.temp_dir() as tmp, support.fake_network({
                "https://x.test/robots.txt": support.response("", status=404)}):
            fetched = E.fetch_robots("x.test", "https", policy=support.policy_obj(),
                                     allow_network=True, now=support.NOW)
        self.assertTrue(fetched.rules.allow_all)
        self.assertEqual(fetched.http_status, 404)

    def test_rob10_robots_403_denies(self):
        with support.fake_network({"https://x.test/robots.txt":
                                   support.response("", status=403)}):
            fetched = E.fetch_robots("x.test", "https", policy=support.policy_obj(),
                                     allow_network=True, now=support.NOW)
        self.assertTrue(fetched.rules.disallow_all)

    def test_rob11_robots_503_denies_after_retry(self):
        with support.fake_network({"https://x.test/robots.txt":
                                   support.response("", status=503)}) as transport:
            fetched = E.fetch_robots("x.test", "https", policy=support.policy_obj(),
                                     allow_network=True, now=support.NOW)
        self.assertTrue(fetched.rules.disallow_all)
        self.assertEqual(fetched.error, "unavailable")
        self.assertEqual(len(transport.calls), 2)

    def test_rob12_crawl_delay_enforced(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            L.put_robots(db, L.RobotsRow(host="x.test", ua="ua", fetched_at=support.NOW,
                                         expires_at="2026-12-12T05:00:00Z",
                                         crawl_delay=10.0, last_fetch_at=support.NOW))
            with self.assertRaises(RateLimited) as ctx:
                L.touch_host(db, "x.test", "ua", "2026-12-11T05:12:03Z", 2.0, 10.0)
            self.assertAlmostEqual(ctx.exception.wait_s, 7.0)

    def test_rob13_min_interval_enforced(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            L.put_robots(db, L.RobotsRow(host="x.test", ua="ua", fetched_at=support.NOW,
                                         expires_at="2026-12-12T05:00:00Z",
                                         last_fetch_at=support.NOW))
            with self.assertRaises(RateLimited):
                L.touch_host(db, "x.test", "ua", "2026-12-11T05:12:01Z", 2.0, None)

    def test_rob14_interval_elapsed_passes(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            L.put_robots(db, L.RobotsRow(host="x.test", ua="ua", fetched_at=support.NOW,
                                         expires_at="2026-12-12T05:00:00Z",
                                         last_fetch_at=support.NOW))
            L.touch_host(db, "x.test", "ua", "2026-12-11T05:12:03Z", 2.0, None)
            row = L.get_robots(db, "x.test", "ua")
            self.assertEqual(row.last_fetch_at, "2026-12-11T05:12:03Z")

    def test_rob15_cache_within_ttl(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            L.put_robots(db, L.RobotsRow(host="x.test", ua="ua", fetched_at=support.NOW,
                                         expires_at="2026-12-12T05:00:00Z",
                                         rules=((False, "/p"),)))
            row = L.get_robots(db, "x.test", "ua")
            self.assertEqual(row.rules, ((False, "/p"),))
            self.assertGreater(row.expires_at, support.NOW)

    def test_rob16_disagreement_restrictive(self):
        text = "User-agent: *\nDisallow: /p\nAllow: /p/x\n"
        policy = support.policy_obj()
        allowed, warnings = P.crosscheck(text, "https://x.test/p/x/1", "fetch-sentry/0.1",
                                         policy=policy)
        self.assertFalse(allowed)
        self.assertIn("robots_disagreement", warnings)

    def test_rob17_percent_encoded(self):
        text = "User-agent: *\nDisallow: /한글\n"
        self.assertFalse(robots(text, "/한글/x"))

    def test_rob18_adversarial_pattern_is_fast(self):
        text = "User-agent: *\nDisallow: /*a*a*a*a*a*a*a*a*b\n"
        pattern = "/*a*a*a*a*a*a*a*a*b"
        started = time.perf_counter()
        _result = P.rule_matches(pattern, "/" + "a" * 4000)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.1)

    def test_rob19_truncated_robots_denies(self):
        rules = P.parse_robots("User-agent: *\nDisallow: /p\n", truncated=True)
        self.assertFalse(P.allows(rules, "/other"))

    def test_rob20_crosscheck_rfc_mode(self):
        text = "User-agent: *\nDisallow: /p\nAllow: /p/x\n"
        policy = support.policy_obj({"robots": {"crosscheck": "rfc"}})
        allowed, warnings = P.crosscheck(text, "https://x.test/p/x/1", "fetch-sentry/0.1",
                                         policy=policy)
        self.assertTrue(allowed)
        self.assertIn("robots_disagreement", warnings)

    def test_rob21_redirect_same_host_is_followed(self):
        """§9.1: robots.txt 리다이렉트는 같은 호스트만 최대 3회 따라간다."""
        routes = {
            "https://x.test/robots.txt": support.response(
                "", status=301, headers={"location": "/robots2.txt"}),
            "https://x.test/robots2.txt": support.response(
                "User-agent: *\nDisallow: /private\n"),
        }
        with support.fake_network(routes) as transport:
            fetched = E.fetch_robots("x.test", "https", policy=support.policy_obj(),
                                     allow_network=True, now=support.NOW)
        self.assertIsNone(fetched.error)
        self.assertEqual(len(transport.calls), 2)
        self.assertFalse(P.allows(fetched.rules, "/private/x"))

    def test_rob22_redirect_other_host_is_refused(self):
        routes = {
            "https://x.test/robots.txt": support.response(
                "", status=302, headers={"location": "https://cdn.test/robots.txt"}),
            "https://cdn.test/robots.txt": support.response("User-agent: *\nDisallow:\n"),
        }
        with support.fake_network(routes) as transport:
            fetched = E.fetch_robots("x.test", "https", policy=support.policy_obj(),
                                     allow_network=True, now=support.NOW)
        self.assertTrue(fetched.rules.disallow_all)
        self.assertEqual(fetched.error, "redirect_host")
        self.assertEqual(transport.calls, ["https://x.test/robots.txt"])

    def test_rob23_crawl_delay_from_robots_is_enforced(self):
        """A17: robots의 `Crawl-delay`가 `min_interval_s`보다 크면 그것을 쓴다."""
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            with support.fake_network({
                    "https://x.test/robots.txt": support.response(
                        "User-agent: *\nCrawl-delay: 30\nDisallow:\n"),
                    "https://x.test/list": support.response(support.list_html(3))}) as t:
                first, _out, _err = support.run_cli(
                    ["check", "--target", "t", "--url", "https://x.test/list",
                     "--contract", "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
                second, out, _err = support.run_cli(
                    ["check", "--target", "t", "--url", "https://x.test/list",
                     "--contract", "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
        self.assertEqual(first, 0, out)
        self.assertEqual(second, 16, out)
        self.assertIn("F020", out)
        self.assertEqual(t.calls.count("https://x.test/list"), 1)


if __name__ == "__main__":
    unittest.main()
