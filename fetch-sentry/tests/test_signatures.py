"""상태·차단 문구·로그인·캡차·챌린지 + 강/약 오탐 방어 (T-SIG-01..44)."""
from __future__ import annotations

import unittest

import support
from fetch_sentry import detector as D


def page(body: str, *, items: int = 0, **kwargs):
    """본문 + (선택) 상품 항목 N개로 페이지를 만들어 판정한다."""
    listing = ""
    if items:
        listing = support.build_html(
            [support.item_html(f"t{i}", "1,000원", f"p{i}") for i in range(items)])
    raw = support.page_raw(f"<html><body>{body}{listing}</body></html>", **kwargs)
    return support.judge_raw(raw)


def codes(report):
    return support.codes(report)


def subs(report):
    return support.sub_codes(report)


class SignatureTests(unittest.TestCase):
    def test_sig01_normal_page(self):
        report = page("<p>정상 상품 목록</p>", items=3)
        self.assertEqual(int(report.exit), 0)

    def test_sig02_401(self):
        report = page("<p>x</p>", status=401)
        self.assertIn("http_401", subs(report))
        self.assertEqual(int(report.exit), 13)

    def test_sig03_403(self):
        report = page("<p>x</p>", status=403)
        self.assertIn("http_403", subs(report))

    def test_sig04_404(self):
        report = page("<p>x</p>", status=404)
        self.assertIn("http_404", subs(report))

    def test_sig05_429(self):
        report = page("<p>x</p>", status=429)
        self.assertIn("http_429", subs(report))

    def test_sig06_451(self):
        report = page("<p>x</p>", status=451)
        self.assertIn("http_451", subs(report))

    def test_sig07_503(self):
        report = page("<p>x</p>", status=503)
        self.assertIn("http_5xx", subs(report))

    def test_sig08_999(self):
        report = page("<p>x</p>", status=999)
        self.assertIn("http_unexpected", subs(report))

    def test_sig09_timeout(self):
        raw = support.page_raw("", status=None, error="timeout")
        report = support.judge_raw(raw)
        self.assertIn("unreachable", subs(report))
        self.assertIn("timeout", (report.findings[0].evidence_ref or ""))

    def test_sig10_tls_error(self):
        raw = support.page_raw("", status=None, error="tls")
        report = support.judge_raw(raw)
        self.assertIn("unreachable", subs(report))
        self.assertIn("tls", report.findings[0].evidence_ref)

    def test_sig11_blocked_marker(self):
        report = page("<p>we saw unusual traffic from your network</p>")
        self.assertIn("F004", codes(report))

    def test_sig12_contract_marker(self):
        contract = support.load_contract(support.contract_dict(
            blocked_markers=["재고 없음 안내"]))
        report = support.judge_html("<p>재고 없음 안내</p>", contract=contract)
        self.assertIn("F004", codes(report))
        self.assertEqual(int(report.exit), 13)

    def test_sig13_script_text_not_marker(self):
        report = page('<script>var x="unusual traffic";</script><p>body</p>', items=2)
        self.assertNotIn("F004", codes(report))

    def test_sig14_noscript_sorry_not_marker(self):
        report = page("<noscript>Sorry, JavaScript disabled</noscript><p>body</p>", items=2)
        self.assertNotIn("F004", codes(report))

    def test_sig15_short_text_skips_scan(self):
        report = page("<p>unusual</p>")
        self.assertNotIn("F004", codes(report))

    def test_sig16_double_entity_not_marker(self):
        report = page("<p>&amp;lt;script&amp;gt; 지금 바로 확인</p>")
        self.assertNotIn("F004", codes(report))
        dom = support.parse("<p>&amp;lt;script&amp;gt;</p>")
        self.assertFalse(any(node.tag == "script" for node in dom.nodes))
        self.assertEqual(dom.text_nodes[0][1], "&lt;script&gt;")

    def test_sig17_case_insensitive_marker(self):
        report = page("<p>UNUSUAL TRAFFIC from your network</p>")
        self.assertIn("F004", codes(report))

    def test_sig18_marker_evidence_node(self):
        report = page("<p>we saw unusual traffic</p>")
        self.assertTrue(report.findings[0].evidence_ref.startswith("node:"))

    def test_sig19_password_form(self):
        html = ('<form action="/login" method="post"><input type="text" name="id">'
                '<input type="password" name="pw"><button>로그인</button></form>'
                "<p>로그인이 필요합니다</p>")
        report = page(html)
        self.assertIn("password_input", subs(report))

    def test_sig20_bare_password_input(self):
        report = page('<p>설정 안내</p><input type="password" name="pw">')
        self.assertNotIn("F005", codes(report))

    def test_sig21_login_redirect(self):
        report = page("<p>login</p>", mode="url", source="https://x.test/list",
                      final_url="https://x.test/login?next=/list")
        self.assertIn("login_redirect", subs(report))

    def test_sig22_login_path_no_content(self):
        report = page("<p>login</p>", mode="url", source="https://x.test/login",
                      final_url="https://x.test/login")
        self.assertIn("login_path", subs(report))
        self.assertEqual(int(report.exit), 13)

    def test_sig23_login_path_with_content(self):
        report = page("<p>x</p>", items=12, mode="url",
                      source="https://x.test/login", final_url="https://x.test/login")
        self.assertNotIn("F005", codes(report))

    def test_sig24_meta_refresh_login(self):
        report = page('<meta http-equiv="refresh" content="0;url=/auth">')
        self.assertIn("login_meta", subs(report))

    def test_sig25_sso_path(self):
        report = page("<p>x</p>", mode="url", source="https://x.test/list",
                      final_url="https://x.test/sso/saml")
        self.assertIn("F005", codes(report))

    def test_sig26_form_action_session(self):
        report = page('<form action="/session"><input type="password" name="pw">'
                      '<input type="submit" value="go"></form>')
        self.assertIn("F005", codes(report))

    def test_sig27_recaptcha_script(self):
        report = page('<script src="https://www.google.com/recaptcha/api.js"></script>')
        self.assertIn("captcha_script", subs(report))

    def test_sig28_hcaptcha_script(self):
        report = page('<script src="https://js.hcaptcha.com/1/api.js"></script>')
        self.assertIn("captcha_script", subs(report))

    def test_sig29_turnstile_widget(self):
        report = page('<div class="cf-turnstile"></div>')
        self.assertIn("captcha_widget", subs(report))

    def test_sig30_captcha_text(self):
        report = page("<p>로봇이 아닙니다. 아래 확인을 완료해 주세요. 자동입력 방지</p>")
        self.assertIn("captcha_text", subs(report))

    def test_sig31_captcha_word_with_content(self):
        report = page("<p>이 글은 캡차에 대해 설명합니다.</p>", items=12)
        self.assertNotIn("F006", codes(report))

    def test_sig32_cf_challenge_script(self):
        report = page('<script>window.__cf_chl_opt={};</script>')
        self.assertEqual(int(report.exit), 13)
        self.assertIn("cf_challenge", subs(report))

    def test_sig33_just_a_moment(self):
        report = page("<p>Just a moment...</p>")
        self.assertIn("cf_challenge", subs(report))

    def test_sig34_noscript_javascript(self):
        report = page("<noscript>Please turn JavaScript on and reload the page."
                      "</noscript>")
        self.assertIn("js_challenge", subs(report))

    def test_sig35_akamai_reference(self):
        report = page("<p>Reference #18.abc123 is akamai</p>")
        self.assertIn("akamai", subs(report))

    def test_sig36_access_denied_small(self):
        report = page("<p>Access Denied</p>" + "<p>x</p>" * 60)
        self.assertIn("access_denied", subs(report))

    def test_sig37_access_denied_footer_large(self):
        report = page("<p>Access Denied</p>" + ("<p>본문 문장입니다. " + "x" * 50 +
                                               "</p>") * 100)
        self.assertNotIn("F007", codes(report))

    def test_sig38_403_only(self):
        report = page("<p>x</p>", items=0, status=403)
        self.assertEqual(codes(report), ["F003"])

    def test_sig39_login_text_with_content(self):
        report = page("<p>로그인 후 이용해 주세요</p>", items=12)
        self.assertNotIn("F005", codes(report))
        self.assertTrue(any(w.startswith("signal_seen") for w in report.warnings))

    def test_sig40_header_login_widget(self):
        html = ('<header><form action="/login"><input type="password" name="pw">'
                "<button>login</button></form></header>")
        report = page(html, items=12)
        self.assertNotIn("F005", codes(report))

    def test_sig41_contact_form_captcha(self):
        report = page('<form><script src="https://www.google.com/recaptcha/api.js">'
                      "</script></form>", items=12)
        self.assertNotIn("F006", codes(report))

    def test_sig42_password_in_pre(self):
        report = page("<pre>&lt;input type=password&gt;</pre>")
        self.assertNotIn("F005", codes(report))

    def test_sig43_captcha_explained(self):
        report = page("<p>캡차는 자동입력 방지를 위한 장치입니다.</p>", items=12)
        self.assertNotIn("F006", codes(report))

    def test_sig44_access_denied_footer_with_content(self):
        report = page("<footer>Access Denied</footer>", items=12)
        self.assertNotIn("F007", codes(report))


if __name__ == "__main__":
    unittest.main()
