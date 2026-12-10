"""output-guard 개선 회귀 테스트.

HTML 소스에서 화면에 보이지 않는 구역(`<script>`·`<style>`·주석·`<noscript>`·`<template>`)은
값 대조의 근거가 될 수 없다. 태그만 벗기던 예전 정규화는 렌더된 페이지에 없는 숫자를
"원문에 있음"으로 통과시켰다.
"""

from __future__ import annotations

import unittest

from output_guard.textnorm import normalize, normalize_for_match


class HtmlHiddenBlockTests(unittest.TestCase):
    HTML = (
        "<html><body>"
        "<p>매출은 1조원</p>"
        '<script>var hidden = "9조원";</script>'
        "<!-- 7조원 -->"
        '<style>.x{content:"5조원"}</style>'
        "<noscript>4조원</noscript>"
        "<template><span>3조원</span></template>"
        "</body></html>"
    )

    def test_hidden_blocks_do_not_reach_source_text(self) -> None:
        normalized = normalize(self.HTML, "html")
        for hidden in ("9조원", "7조원", "5조원", "4조원", "3조원"):
            self.assertNotIn(hidden, normalized.text)

    def test_visible_text_survives(self) -> None:
        normalized = normalize(self.HTML, "html")
        self.assertIn("매출은 1조원", normalized.text)

    def test_offsets_still_point_into_the_raw_source(self) -> None:
        normalized = normalize(self.HTML, "html")
        index = normalized.text.find("1조원")
        start, end = normalized.span(index, index + 3)
        self.assertEqual(normalized.raw[start:end], "1조원")

    def test_comment_with_gt_inside_is_removed(self) -> None:
        html = "<div>10만원</div><!-- a > b 20만원 -->"
        normalized = normalize(html, "html")
        self.assertNotIn("20만원", normalized.text)
        self.assertIn("10만원", normalized.text)

    def test_plain_text_mode_is_untouched(self) -> None:
        text = "매출은 1조원. <script>는 텍스트로 남는다.</script>"
        normalized = normalize(text, "text")
        self.assertIn("<script>", normalized.text)

    def test_markdown_mode_keeps_inline_html_as_text(self) -> None:
        normalized = normalize("가격은 2만원\n\n```html\n<script>x</script>\n```", "markdown")
        self.assertIn("2만원", normalized.text)


class NormalizeForMatchTests(unittest.TestCase):
    def test_case_and_space_folding_is_stable(self) -> None:
        self.assertEqual(normalize_for_match("  Samsung   Electronics "), normalize_for_match("samsung electronics"))

    def test_zero_width_is_removed(self) -> None:
        self.assertEqual(normalize_for_match("삼성\u200b전자"), "삼성전자")


if __name__ == "__main__":
    unittest.main()
