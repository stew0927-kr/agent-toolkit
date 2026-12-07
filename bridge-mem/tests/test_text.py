"""tests.test_text — 텍스트 24건."""

from __future__ import annotations

import unicodedata
import unittest

from bridge_mem.errors import UsageError
from bridge_mem.text import (CharBudget, build_match, collapse_ws, content_hash,
                             escape_block, estimate_tokens, like_pattern,
                             normalize_query, normalize_text, query_terms,
                             strip_escape, truncate_text)


class TestText(unittest.TestCase):
    def test_normalize_nfc_idempotent(self):
        raw = "확률과통계 기말"
        once = normalize_text(raw, field="summary")
        self.assertEqual(once, normalize_text(once, field="summary"))

    def test_normalize_nfd_input(self):
        nfd = unicodedata.normalize("NFD", "한글")
        self.assertNotEqual(nfd, "한글")
        self.assertEqual(normalize_text(nfd, field="summary"), "한글")

    def test_normalize_crlf(self):
        self.assertEqual(normalize_text("a\r\nb\rc", field="detail"), "a\nb\nc")

    def test_normalize_nul_rejected(self):
        with self.assertRaises(UsageError) as ctx:
            normalize_text("a\x00b", field="summary")
        self.assertEqual(ctx.exception.code, "BM-U013")

    def test_normalize_max_chars(self):
        self.assertEqual(len(normalize_text("a" * 2000, field="summary")), 2000)
        with self.assertRaises(UsageError) as ctx:
            normalize_text("a" * 2001, field="summary")
        self.assertEqual(ctx.exception.code, "BM-E105")

    def test_normalize_strip_edges(self):
        self.assertEqual(normalize_text("  hello world  ", field="summary"),
                         "hello world")

    def test_content_hash_stable(self):
        first = content_hash(kind="observation", ts=1, session_id="s", summary="x",
                             detail="y", source_ref="z")
        second = content_hash(kind="observation", ts=1, session_id="s", summary="x",
                              detail="y", source_ref="z")
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("sha256:"))
        self.assertEqual(len(first), 71)

    def test_content_hash_crlf_equals_lf(self):
        import unicodedata
        lf = normalize_text("a\nb", field="detail")
        crlf = normalize_text("a\r\nb", field="detail")
        self.assertEqual(
            content_hash(kind="observation", ts=1, session_id=None, summary="s",
                         detail=lf, source_ref=None),
            content_hash(kind="observation", ts=1, session_id=None, summary="s",
                         detail=crlf, source_ref=None))

    def test_content_hash_none_equals_empty(self):
        self.assertEqual(
            content_hash(kind="observation", ts=1, session_id=None, summary="s",
                         detail=None, source_ref=None),
            content_hash(kind="observation", ts=1, session_id=None, summary="s",
                         detail="", source_ref=None))

    def test_content_hash_differs_on_kind(self):
        base = dict(ts=1, session_id=None, summary="s", detail=None, source_ref=None)
        self.assertNotEqual(content_hash(kind="rule", **base),
                            content_hash(kind="observation", **base))

    def test_query_terms_split(self):
        self.assertEqual(query_terms("rate limiting, 규칙!", tokenizer="unicode61"),
                         ["rate", "limiting", "규칙"])

    def test_query_terms_trigram_short_dropped(self):
        self.assertEqual(query_terms("확률과 통계", tokenizer="trigram"), ["확률과"])

    def test_query_terms_cap(self):
        terms = query_terms(" ".join(f"t{i}" for i in range(33)), tokenizer="unicode61")
        self.assertEqual(len(terms), 32)

    def test_build_match_quotes(self):
        self.assertEqual(build_match(["rate", "limit"]), '"rate" OR "limit"')

    def test_build_match_embedded_quote(self):
        self.assertEqual(build_match(['he"llo']), '"he""llo"')

    def test_build_match_operator_words(self):
        self.assertEqual(build_match(["OR", "NEAR"]), '"OR" OR "NEAR"')

    def test_build_match_no_terms(self):
        self.assertEqual(build_match([]), "")

    def test_like_pattern_escape(self):
        self.assertEqual(like_pattern("100%"), "%100\\%%")
        self.assertEqual(like_pattern("a_b"), "%a\\_b%")
        self.assertEqual(like_pattern("a\\b"), "%a\\\\b%")

    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens("abc"), 1)
        self.assertEqual(estimate_tokens("abcd"), 2)
        self.assertEqual(estimate_tokens(""), 1)

    def test_truncate_newline_boundary(self):
        text = "a" * 80 + "\n" + "b" * 100
        kept, removed = truncate_text(text, 100)
        self.assertEqual(kept, "a" * 80)
        self.assertEqual(removed, 101)

    def test_truncate_space_boundary(self):
        text = "a" * 80 + " " + "b" * 100
        kept, removed = truncate_text(text, 100)
        self.assertEqual(kept, "a" * 80)

    def test_truncate_force(self):
        kept, removed = truncate_text("a" * 100, 50)
        self.assertEqual(len(kept), 50)
        self.assertEqual(removed, 50)

    def test_budget_take_counts_separator(self):
        budget = CharBudget(7)
        self.assertTrue(budget.take("abc"))
        self.assertTrue(budget.take("def", sep=1))
        self.assertEqual(budget.remaining, 0)
        self.assertFalse(budget.fits("x", sep=1))

    def test_budget_over_allowed_only_for_rules(self):
        budget = CharBudget(5)
        self.assertFalse(budget.take("0123456789"))
        self.assertTrue(budget.take("0123456789", allow_over=True))
        self.assertEqual(budget.used, 10)





if __name__ == "__main__":
    unittest.main()
