"""토큰 근사 (§5) 테스트."""
from __future__ import annotations

import unittest

from prefix_guard.models import Counts, Policy, Provider, TokenEstimate
from prefix_guard.tokens import (counts, estimate_from_counts, estimate_tokens,
                                 min_token_state, resolve_min_tokens)


class TestTokens(unittest.TestCase):
    def test_empty(self) -> None:
        est = estimate_tokens("")
        self.assertEqual(est.counts, Counts(0, 0, 0, 0))
        self.assertEqual((est.point, est.lower, est.upper), (0, 0, 1))

    def test_ascii_only(self) -> None:
        est = estimate_tokens("abcdefgh")
        self.assertEqual(est.counts.cjk, 0)
        self.assertEqual(est.counts.other, 8)
        self.assertGreater(est.point, 0)

    def test_korean_only(self) -> None:
        est = estimate_tokens("안녕하세요")
        self.assertEqual(est.counts.cjk, 5)
        self.assertEqual(est.counts.other, 0)
        self.assertEqual(est.point, round(5 / 1.6))

    def test_mixed_script(self) -> None:
        est = estimate_tokens("한글 abc 123")
        self.assertEqual(est.counts.cjk, 2)
        self.assertEqual(est.counts.spaces, 2)
        self.assertEqual(est.counts.chars, 10)

    def test_band_invariant(self) -> None:
        samples = ["", "a", "가", "a" * 7, "가" * 7, "가a 1" * 3, "\n\n\n",
                   "😀😀", "{}[]", "x" * 101, "한" * 101]
        samples += ["%s%d" % ("테스트 ", i) for i in range(89)]
        for text in samples:
            est = estimate_tokens(text)
            self.assertLessEqual(est.lower, est.point, text)
            self.assertLessEqual(est.point, est.upper, text)

    def test_additive(self) -> None:
        left, right = "가나다 abc\n", "라마 바"
        whole = counts(left + right)
        split = counts(left) + counts(right)
        self.assertEqual(whole, split)

    def test_fixed_cpt_override(self) -> None:
        est = estimate_tokens("a" * 100, chars_per_token=4.0)
        self.assertEqual(est.method, "fixed-cpt/1")
        self.assertEqual(est.chars_per_token, 4.0)
        self.assertEqual(est.point, 25)
        self.assertEqual(est.lower, int(25 / 1.35))
        self.assertEqual(est.upper, int(25 * 1.35) + 1)

    def test_monotone_in_length(self) -> None:
        previous = -1
        for size in (0, 1, 5, 40, 400, 4000):
            point = estimate_tokens("가" * size).point
            self.assertGreaterEqual(point, previous)
            previous = point

    def test_whitespace_counting(self) -> None:
        est = estimate_tokens("a b\tc\nd\r")
        self.assertEqual(est.counts.spaces, 4)
        self.assertEqual(est.counts.other, 4)

    def test_huge_text_1mb(self) -> None:
        text = "가a " * 333_334
        est = estimate_tokens(text)
        self.assertGreater(est.counts.chars, 999_000)
        self.assertLessEqual(est.lower, est.point)
        self.assertLessEqual(est.point, est.upper)

    def test_min_token_state(self) -> None:
        below = estimate_from_counts(Counts(chars=10, cjk=0, other=10, spaces=0))
        self.assertEqual(min_token_state(below, 1024), "below")
        big = estimate_tokens("가" * 5000)
        self.assertEqual(min_token_state(big, 1024), "above")
        self.assertEqual(min_token_state(estimate_tokens("a" * 3900), 1024),
                         "indeterminate")

    def test_resolve_min_tokens_ladder(self) -> None:
        policy = Policy(min_tokens=777, min_tokens_model={"claude-haiku-4-5": 4096})
        self.assertEqual(resolve_min_tokens("any", Provider.OPENAI, policy), (777, None))
        policy2 = Policy(min_tokens_model={"claude-haiku-4-5": 4096})
        self.assertEqual(resolve_min_tokens("claude-haiku-4-5", Provider.ANTHROPIC,
                                            policy2), (4096, None))
        self.assertEqual(resolve_min_tokens("claude-haiku-4-5", Provider.ANTHROPIC,
                                            Policy()), (2048, None))
        self.assertEqual(resolve_min_tokens("gpt-5.6", Provider.OPENAI, Policy()),
                         (1024, None))
        self.assertEqual(resolve_min_tokens("mystery", Provider.UNKNOWN, Policy()),
                         (1024, "PG-W007"))
        # haiku 휴리스틱은 Anthropic에만 적용된다
        self.assertEqual(resolve_min_tokens("openai/gpt-4o-haiku-mini", Provider.OPENAI,
                                            Policy()), (1024, None))

    def test_estimate_from_counts_matches_text(self) -> None:
        text = "가a b" * 10
        self.assertEqual(estimate_from_counts(counts(text)).point,
                         estimate_tokens(text).point)
        self.assertIsInstance(estimate_tokens(text), TokenEstimate)


if __name__ == "__main__":
    unittest.main()
