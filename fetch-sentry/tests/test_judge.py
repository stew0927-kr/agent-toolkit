"""EMPTY·PARTIAL·우선순위·수용·strict·상한·F017 회복·expect-head (T-JDG-01..37)."""
from __future__ import annotations

import json
import unittest

import support
from fetch_sentry import detector as D
from fetch_sentry import ledger as L
from fetch_sentry.models import AcceptSpec, BaselineState, SummaryRun


def contract(**overrides):
    return support.load_contract(support.contract_dict(**overrides))


def report_for(html: str, *, items_contract=None, **kwargs):
    return support.judge_html(html, items_contract or contract(), **kwargs)


def empty_page() -> str:
    return "<html><body><p>아무 항목도 없습니다</p></body></html>"


def page_items(count: int, *, price: str | None = "1,000원") -> str:
    return support.build_html([support.item_html(f"t{i}", price, f"p{i}")
                               for i in range(count)])


class JudgeTests(unittest.TestCase):
    def test_jdg01_zero_items(self):
        report = report_for(empty_page())
        self.assertEqual(int(report.exit), 11)
        self.assertIn("zero", support.sub_codes(report))

    def test_jdg02_below_min(self):
        report = report_for(page_items(2), items_contract=contract(min_items=3))
        self.assertEqual(int(report.exit), 11)
        self.assertIn("below_min", support.sub_codes(report))

    def test_jdg03_min_satisfied(self):
        report = report_for(page_items(3), items_contract=contract(min_items=3))
        self.assertEqual(int(report.exit), 0)

    def test_jdg04_allow_empty_ok(self):
        payload = support.contract_dict(min_items=1, allow_empty=True,
                                        empty_reason="검색 결과가 원래 비어 있을 수 있는"
                                                     " 공지 목록이며 빈 결과가 정상입니다.")
        report = report_for(empty_page(), items_contract=support.load_contract(payload))
        self.assertEqual(int(report.exit), 0)
        self.assertTrue(report.empty_allowed)

    def test_jdg05_empty_streak_exceeded(self):
        payload = support.contract_dict(min_items=1, allow_empty=True,
                                        empty_ok_max_streak=2,
                                        empty_reason="검색 결과가 원래 비어 있을 수 있는"
                                                     " 공지 목록이며 빈 결과가 정상입니다.")
        baseline = BaselineState(present=True, consecutive_empty=2,
                                 last_ok_at="2026-12-10T00:00:00Z")
        report = report_for(empty_page(), items_contract=support.load_contract(payload),
                            baseline=baseline)
        self.assertEqual(int(report.exit), 11)
        self.assertIn("empty_streak", support.sub_codes(report))

    def test_jdg06_soft_404(self):
        page = "<html><body><p>페이지를 찾을 수 없습니다</p></body></html>"
        report = report_for(page)
        self.assertEqual(int(report.exit), 11)
        self.assertIn("soft_404", support.sub_codes(report))

    def test_jdg07_anchor_count_in_detail(self):
        page = support.build_html([f'<li class="product"><span class="ad">광고{i}</span>'
                                   f"</li>" for i in range(14)])
        report = report_for(page)
        self.assertEqual(int(report.exit), 11)
        self.assertIn("anchor_count=14", report.findings[0].detail)

    def test_jdg08_max_items_truncated(self):
        report = report_for(page_items(12), items_contract=contract(max_items=5))
        self.assertTrue(report.metrics.truncated_items)
        self.assertIn("too_many", support.sub_codes(report))
        self.assertEqual(int(report.exit), 14)

    def test_jdg09_one_item_missing_price(self):
        page = support.build_html([support.item_html()] +
                                  [support.item_html(f"t{i}") for i in range(11)])
        page = page.replace('<span class="price">₩189,000</span>', "", 1)
        report = report_for(page)
        self.assertEqual(int(report.exit), 12)
        self.assertIn("some_items", support.sub_codes(report))

    def test_jdg10_allow_missing_ratio(self):
        page = support.build_html([support.item_html()] +
                                  [support.item_html(f"t{i}") for i in range(11)])
        page = page.replace('<span class="price">₩189,000</span>', "", 1)
        report = report_for(page, items_contract=contract())
        self.assertEqual(int(report.exit), 12)

    def test_jdg11_all_items_missing(self):
        html = support.build_html(
            ['<li class="product"><span class="title">a</span></li>' for _ in range(3)])
        report = report_for(html)
        self.assertEqual(int(report.exit), 12)
        self.assertIn("all_items", support.sub_codes(report))

    def test_jdg12_invalid_counts_as_missing(self):
        html = support.build_html(
            ['<li class="product"><span class="title">a</span>'
             '<span class="price">1,000~2,000</span></li>'])
        report = report_for(html)
        self.assertEqual(int(report.exit), 12)

    def test_jdg13_presence_drop(self):
        baseline = BaselineState(present=True, item_count=5, anchor_hash="0" * 64,
                                 structure_sha256="0" * 64,
                                 item_keys=tuple(f"k{i}" for i in range(5)),
                                 field_presence={"title": 1.0, "price": 1.0},
                                 last_ok_at="2026-12-10T00:00:00Z")
        html = support.build_html([support.item_html(f"t{i}") for i in range(2)] +
                                  ['<li class="product"><span class="title">b</span></li>'
                                   for _ in range(3)])
        report = report_for(html, baseline=baseline)
        self.assertIn("presence_drop", support.sub_codes(report))

    def test_jdg14_field_streak(self):
        previous = tuple(
            SummaryRun(run_id=i, at="2026-12-10T00:00:00Z", exit=D.Exit.OK,
                       item_count=1, body_sha256="x",
                       values={"price": {"li.product|abc": ""}}) for i in range(3))
        html = support.build_html(
            ['<li class="product"><span class="title">a</span></li>'])
        report = report_for(html, previous=previous)
        self.assertIn("field_streak", support.sub_codes(report))

    def test_jdg15_optional_missing_is_ok(self):
        html = support.build_html([support.item_html()])
        report = report_for(html)
        self.assertEqual(int(report.exit), 0)

    def test_jdg16_two_fields_missing(self):
        payload = support.contract_dict()
        payload["fields"]["sku"] = {"type": "text", "required": True, "selector": ".sku"}
        payload["fields"]["brand"] = {"type": "text", "required": True,
                                      "selector": ".brand"}
        html = support.build_html([support.item_html()])
        report = report_for(html, items_contract=support.load_contract(payload))
        self.assertEqual(int(report.exit), 12)
        self.assertEqual(sum(1 for f in report.findings if f.code == "F002"), 2)

    def test_jdg17_status_401(self):
        report = support.judge_raw(support.page_raw("<p>x</p>", status=401))
        self.assertEqual(int(report.exit), 13)

    def test_jdg18_connection_refused(self):
        report = support.judge_raw(support.page_raw("", status=None, error="refused"))
        self.assertIn("unreachable", support.sub_codes(report))
        self.assertEqual(int(report.exit), 13)

    def test_jdg19_403_has_no_f001(self):
        report = support.judge_raw(support.page_raw("<p>x</p>", status=403))
        self.assertEqual(support.codes(report), ["F003"])

    def test_jdg20_login_has_no_f001(self):
        html = ('<form action="/login"><input type="password" name="pw">'
                "<button>go</button></form>")
        report = support.judge_raw(support.page_raw(html))
        self.assertEqual(support.codes(report), ["F005"])

    def test_jdg21_ssrf(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            # SSRF는 `--url` 경로의 정책 판정이다 — FS_OFFLINE=1이면 G17이 먼저 2로 거부하므로
            # 이 테스트만은 오프라인 강제를 끄고 호스트 정책까지만 간다(소켓 0).
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--url", "http://127.0.0.1/",
                 "--contract", "c.json", "--root", ".", "--db", "ledger.db"], cwd=tmp,
                env={"FS_OFFLINE": None})
            self.assertEqual(code, 16, out)
            self.assertIn("F019", out)

    def test_jdg22_host_not_allowed(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            with support.fake_network({}):
                code, out, _err = support.run_cli(
                    ["check", "--target", "t", "--url", "https://other.test/x",
                     "--contract", "c.json", "--root", ".", "--db", "ledger.db",
                     "--set", 'network.allow_hosts=["example.com"]'], cwd=tmp)
            self.assertEqual(code, 16, out)
            self.assertIn("host_not_allowed", out)

    def test_jdg23_robots_disallow(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            robots = support.response("User-agent: *\nDisallow: /\n")
            with support.fake_network({"https://shop.test/robots.txt": robots}) as transport:
                code, out, _err = support.run_cli(
                    ["check", "--target", "t", "--url", "https://shop.test/list",
                     "--contract", "c.json", "--root", ".", "--db", "ledger.db"],
                    cwd=tmp)
            self.assertEqual(code, 16, out)
            self.assertIn("F018", out)
            self.assertEqual(transport.calls, ["https://shop.test/robots.txt"])

    def test_jdg24_403_beats_drift(self):
        baseline = BaselineState(present=True, item_count=12, anchor_hash="0" * 64,
                                 structure_sha256="0" * 64,
                                 item_keys=tuple(f"k{i}" for i in range(12)),
                                 last_ok_at="2026-12-10T00:00:00Z")
        report = support.judge_raw(support.page_raw("<p>x</p>", status=403),
                                   baseline=baseline)
        self.assertEqual(int(report.exit), 13)

    def test_jdg25_empty_beats_values(self):
        html = support.build_html(['<li class="product"><span class="ad">x</span></li>'],
                                  extra='<span class="price">0원</span>')
        report = report_for(html)
        self.assertEqual(int(report.exit), 11)

    def test_jdg26_integrity_beats_blocked(self):
        report = support.judge_raw(support.page_raw("<p>x</p>", status=403),
                                   expect_sha256="0" * 64)
        self.assertEqual(int(report.exit), 20)
        self.assertIn("body_sha", support.sub_codes(report))

    def test_jdg27_accept_partial(self):
        html = support.build_html(
            ['<li class="product"><span class="title">a</span></li>'])
        accept = (AcceptSpec("F002", "2026-12-11 일부 상품 가격이 원래 비어 있는 목록입니다"),
                  )
        report = report_for(html, accept=accept)
        self.assertEqual(int(report.exit), 0)
        self.assertEqual(list(report.codes), ["F002"])
        self.assertEqual(sum(1 for f in report.findings if f.accepted), 1)

    def test_jdg28_accept_frozen(self):
        html = support.build_html([support.item_html()])
        accept = (AcceptSpec("F014", "2026-12-11 연 1회 개정되는 요금이라 동결이 정상입니다"),)
        report = report_for(html, accept=accept)
        self.assertEqual(int(report.exit), 0)

    def test_jdg29_accept_empty_rejected(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "e.html", empty_page())
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--html", "e.html", "--contract", "c.json",
                 "--accept", "F001", "--reason", "r" * 40, "--root", ".", "--db", "l.db"],
                cwd=tmp)
            self.assertEqual(code, 2)
            self.assertIn("FS-U004", err)

    def test_jdg30_accept_reason_too_short(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html", page_items(3))
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--accept", "F002", "--reason", "짧은 사유", "--root", ".", "--db", "l.db"],
                cwd=tmp)
            self.assertEqual(code, 2)
            self.assertIn("FS-U005", err)

    def test_jdg31_strict_values(self):
        baseline = BaselineState(present=True, item_count=1,
                                 value_stats={"price": {"distinct": 3, "last": 1000}},
                                 last_ok_at="2026-12-10T00:00:00Z")
        report = report_for(page_items(1, price="0원"), baseline=baseline)
        self.assertEqual(int(report.exit), 15)

    def test_jdg32_truncated_findings(self):
        html = support.build_html([support.item_html(f"t{i}", "0원", f"p{i}")
                                   for i in range(320)])
        report = report_for(html, items_contract=contract(max_items=320))
        self.assertTrue(report.metrics.truncated_findings)
        self.assertEqual(len(report.findings), 300)

    def test_jdg33_deterministic(self):
        html = page_items(3)
        first = report_for(html)
        second = report_for(html)
        self.assertEqual([f.to_json() for f in first.findings],
                         [f.to_json() for f in second.findings])
        self.assertEqual(first.codes, second.codes)
        self.assertEqual(first.metrics.to_json(), second.metrics.to_json())

    def test_jdg34_empty_streak_boundary(self):
        payload = support.contract_dict(min_items=1, allow_empty=True,
                                        empty_ok_max_streak=2,
                                        empty_reason="검색 결과가 원래 비어 있을 수 있는"
                                                     " 공지 목록이며 빈 결과가 정상입니다.")
        baseline = BaselineState(present=True, consecutive_empty=1,
                                 last_ok_at="2026-12-10T00:00:00Z")
        report = report_for(empty_page(), items_contract=support.load_contract(payload),
                            baseline=baseline)
        self.assertEqual(int(report.exit), 0)

    def test_jdg35_stale_recovers(self):
        extracted = support.extract_items(page_items(3))
        baseline = BaselineState(present=True, item_count=3,
                                 anchor_hash=extracted.anchor_hash,
                                 structure_sha256=extracted.structure_sha256,
                                 item_keys=extracted.anchors.item_keys,
                                 last_ok_at="2026-12-09T13:00:00Z",
                                 field_presence={"title": 1.0, "price": 1.0},
                                 value_stats={"price": {"distinct": 3, "last": 1000}})
        report = report_for(page_items(3), baseline=baseline)
        self.assertEqual(int(report.exit), 0)
        self.assertNotIn("F017", support.codes(report))

    def test_jdg36_baseline_from_drift_run(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract_obj = contract()
            support.register(db, contract_obj)
            drift = support.make_record(contract_obj, exit_code=14, verdict="DRIFT",
                                        primary="F009", codes=["F009"])
            L.record_run(db, drift)
            outcome = L.record_run(db, support.make_record(contract_obj))
            reason = "2026-12-11 의도된 개편이며 새 레이아웃을 승인한 것으로 판단합니다"
            code, out, err = support.run_cli(
                ["baseline", "set", "--target", "price-watch", "--from-run",
                 str(outcome.run_id), "--reason", reason, "--root", ".", "--db",
                 str(db), "--json"], cwd=tmp)
            self.assertEqual(code, 0, err + out)
            failing = support.make_record(contract_obj, exit_code=11, verdict="EMPTY",
                                          primary="F001", codes=["F001"])
            L.record_run(db, failing)
            code2, _out2, err2 = support.run_cli(
                ["baseline", "set", "--target", "price-watch", "--reason", reason,
                 "--root", ".", "--db", str(db)], cwd=tmp)
            self.assertEqual(code2, 1, err2)
            self.assertIn("FS-L021", err2)

    def test_jdg37_expect_head_mismatch(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html", page_items(3))
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 0, out)
            code2, out2, _err2 = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--expect-head", "0" * 64, "--json"],
                cwd=tmp)
            self.assertEqual(code2, 20, out2)
            self.assertIn("head_mismatch", out2)

    def test_jdg38_url_check_survives_offline_env(self):
        """`fake_network`는 소켓을 막으므로 `FS_OFFLINE=1` 아래에서도 `--url` 판정이 돈다."""
        import os
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            old = os.environ.get("FS_OFFLINE")
            os.environ["FS_OFFLINE"] = "1"
            try:
                with support.fake_network({
                        "https://shop.test/list":
                            support.response(support.list_html(3))}):
                    code, out, err = support.run_cli(
                        ["check", "--target", "t", "--url", "https://shop.test/list",
                         "--contract", "c.json", "--root", ".", "--db", "l.db"],
                        cwd=tmp)
            finally:
                if old is None:
                    os.environ.pop("FS_OFFLINE", None)
                else:
                    os.environ["FS_OFFLINE"] = old
            self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()
