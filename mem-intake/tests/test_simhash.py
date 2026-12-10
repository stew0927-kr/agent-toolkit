"""test_simhash — 정규화·shingle·simhash·해밍·질의 조립 (21)."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

from tests.support import ROOT

from mem_intake import simhash
from mem_intake.simhash import (
    build_match_query, containment, hamming64, jaccard, normalize_claim,
    normalize_for_sim, shingle_counts, shingles, simhash64, subject_key,
)

SIM_A = "배포 전에는 반드시 테스트를 실행하고 결과를 기록한 뒤에 main 브랜치에 병합한다"
SIM_B = "배포 전에는 반드시 테스트를 실행하고 결과를 기록한 뒤에 main 브랜치에 합친다"
FAR_A = "오늘 회의는 세 시에 시작하고 다섯 시에 끝난다"
FAR_B = "내일 날씨가 아주 추울 예정이니 두꺼운 옷을 입고 나가야 한다"


class TestSimhash(unittest.TestCase):
    def test_T_SIM_01_normalize_claim(self):
        self.assertEqual(normalize_claim(" 확인함. "), "확인함")

    def test_T_SIM_02_nfkc(self):
        self.assertEqual(normalize_claim("ＡＢＣ"), "ABC")

    def test_T_SIM_03_strip_punct(self):
        self.assertEqual(normalize_for_sim("force-push"), "forcepush")

    def test_T_SIM_04_subject_key(self):
        self.assertEqual(subject_key("Deploy . Rule"), "deploy.rule")

    def test_T_SIM_05_shingle_equals_text(self):
        self.assertEqual(shingles("가나다라마", 5), frozenset({"가나다라마"}))

    def test_T_SIM_06_short_text(self):
        self.assertEqual(shingles("가나다", 5), frozenset({"가나다"}))

    def test_T_SIM_07_shingle_counts(self):
        self.assertEqual(shingle_counts("aaaa", 2), {"aa": 3})

    def test_T_SIM_08_deterministic_twice(self):
        text = normalize_for_sim(SIM_A)
        self.assertEqual(simhash64(text), simhash64(text))

    def test_T_SIM_09_cross_process(self):
        code = ("import sys;sys.path.insert(0,%r);"
                "from mem_intake.simhash import simhash64,normalize_for_sim;"
                "print(simhash64(normalize_for_sim(%r)))" % (str(ROOT), SIM_A))
        outs = []
        for seed in ("0", "123"):
            env = os.environ.copy()
            env["PYTHONHASHSEED"] = seed
            env["PYTHONPATH"] = str(ROOT)
            res = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                 text=True, env=env, timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)
            outs.append(res.stdout.strip())
        self.assertEqual(outs[0], outs[1])

    def test_T_SIM_10_empty_is_zero(self):
        self.assertEqual(simhash64(""), 0)

    def test_T_SIM_11_single_char_not_zero(self):
        self.assertNotEqual(simhash64(normalize_for_sim("가")), 0)

    def test_T_SIM_12_similar_close(self):
        h = hamming64(simhash64(normalize_for_sim(SIM_A)),
                      simhash64(normalize_for_sim(SIM_B)))
        self.assertLessEqual(h, 8)

    def test_T_SIM_13_unrelated_far(self):
        h = hamming64(simhash64(normalize_for_sim(FAR_A)),
                      simhash64(normalize_for_sim(FAR_B)))
        self.assertGreaterEqual(h, 16)

    def test_T_SIM_14_hamming_extremes(self):
        self.assertEqual(hamming64(0, 2 ** 64 - 1), 64)

    def test_T_SIM_15_hamming_same(self):
        self.assertEqual(hamming64(12345, 12345), 0)

    def test_T_SIM_16_jaccard_empty(self):
        self.assertEqual(jaccard(frozenset(), frozenset()), 1.0)

    def test_T_SIM_17_jaccard_one_empty(self):
        self.assertEqual(jaccard(frozenset({"a"}), frozenset()), 0.0)

    def test_T_SIM_18_containment(self):
        self.assertEqual(containment(frozenset({"a", "b"}), frozenset({"a"})), 0.5)

    def test_T_SIM_19_near_operator(self):
        self.assertEqual(build_match_query("a NEAR/2 b"), '"a" OR "b"')

    def test_T_SIM_20_emoji_empty(self):
        self.assertEqual(build_match_query("🙂🙂"), "")

    def test_T_SIM_21_flags_dropped(self):
        self.assertEqual(build_match_query("pytest -q는 3분"), '"pytest" OR "3분"')


if __name__ == "__main__":
    unittest.main()
