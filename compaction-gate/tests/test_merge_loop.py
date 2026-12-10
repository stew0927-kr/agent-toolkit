"""from-scratch·carry·연속 압축·조기·동일 요약·체인 손상·멱등 재생 (35)."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDir, policy_with, run_check, run_cli, summary_with, write

from compaction_gate import ledger as L
from compaction_gate.models import CheckOptions, LoopContext

PREV3 = """## GOAL
- 이전 목표
## CONSTRAINTS
- 리뷰는 두 사람이 확인
## PROGRESS
- 진행
## DECISIONS
- A안 채택
- B안 폐기
- 배포 확정
## OPEN
- 일정 미정
## NEXT
- 결과 정리
"""

PREV_EMPTY_SIDE = """## GOAL
- 이전 목표
## CONSTRAINTS
## PROGRESS
- 진행
## DECISIONS
- A안 채택
- B안 폐기
- 배포 확정
## OPEN
## NEXT
- 결과 정리
"""


def summ(decisions: str, *, open_: str = "미정", progress: str = "배포 정리",
         constraints: str = "리뷰 두 사람 확인") -> str:
    return summary_with(goal="배포 절차 정리", constraints=constraints,
                        progress=progress, decisions=decisions, open=open_,
                        next="배포 확인")


class MergeLoopTests(TempDir):
    def rep(self, prev: str | None, summary: str, *, policy=None, loop=None,
            options=None, source: str = support.SHORT_SOURCE):
        return run_check(source, summary, policy or self.policy, prev=prev,
                         options=options, loop=loop)

    def codes(self, report) -> set[str]:
        return {f.code for f in report.findings}

    # T-MRG-01
    def test_T_MRG_01_zero_carry(self):
        report = self.rep(PREV_EMPTY_SIDE, summ("없음"))
        found = [f for f in report.findings if f.code == "C021"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "zero_carry")
        self.assertEqual(str(found[0].severity), "BLOCK")
        self.assertEqual(report.carry_ratio, 0.0)

    # T-MRG-02
    def test_T_MRG_02_two_of_three(self):
        report = self.rep(PREV_EMPTY_SIDE, summ("A안 채택\nB안 폐기"))
        self.assertNotIn("C021", self.codes(report))
        self.assertAlmostEqual(report.carry_ratio, 2 / 3, places=3)

    # T-MRG-03
    def test_T_MRG_03_one_of_three(self):
        report = self.rep(PREV_EMPTY_SIDE, summ("A안 채택"))
        found = [f for f in report.findings if f.code == "C021"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "low_carry")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-MRG-04
    def test_T_MRG_04_two_prev_items_no_block(self):
        prev = """## GOAL
- 이전 목표
## CONSTRAINTS
## PROGRESS
- 진행
## DECISIONS
- A안 채택
- B안 폐기
## OPEN
## NEXT
- 결과 정리
"""
        report = self.rep(prev, summ("없음"))
        found = [f for f in report.findings if f.code == "C021"]
        self.assertTrue(found)
        self.assertTrue(all(str(f.severity) != "BLOCK" for f in found))

    # T-MRG-05
    def test_T_MRG_05_no_prev(self):
        report = self.rep(None, summ("없음"))
        self.assertIsNone(report.carry_ratio)
        self.assertNotIn("C021", self.codes(report))

    # T-MRG-06
    def test_T_MRG_06_prev_not_six_slots(self):
        report = self.rep("그냥 메모입니다.\n- 항목", summ("없음"))
        self.assertIsNone(report.carry_ratio)
        self.assertNotIn("C021", self.codes(report))

    # T-MRG-07
    def test_T_MRG_07_moved_to_open(self):
        report = self.rep(PREV3, summ("A안 채택\nB안 폐기", open_="배포 확정"))
        self.assertNotIn("C021", self.codes(report))

    # T-MRG-08
    def test_T_MRG_08_progress_disappears(self):
        report = self.rep(PREV3, summ("A안 채택\nB안 폐기\n배포 확정"))
        self.assertNotIn("C021", self.codes(report))

    # T-MRG-09
    def test_T_MRG_09_seq_conflict(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        other = write(self.root / "other.md", summ("다른 결정"))
        first = run_cli("--root", self.root, "check", "--source", src,
                        "--summary", good, "--session", "s-conf", "--seq", 1)
        self.assertIn(first.code, (0, 10, 20), first.err)
        second = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", other, "--session", "s-conf", "--seq", 1)
        self.assertEqual(second.code, 20)
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", other, "--session", "s-conf",
                                  "--seq", 1, "--json").out)
        self.assertFalse(data["data"]["recorded"])
        self.assertTrue(data["data"]["integrity_blocked"])
        with L.connect(self.root / ".compaction-gate" / "ledger.db", mode="ro") as con:
            rows = con.execute("SELECT COUNT(*) FROM audit_events "
                               "WHERE subject='seq_conflict'").fetchone()[0]
            runs = con.execute("SELECT COUNT(*) FROM compaction_runs").fetchone()[0]
        self.assertGreaterEqual(rows, 1)
        self.assertEqual(runs, 1)

    # T-MRG-10
    def test_T_MRG_10_gapped_seq(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", good, "--session", "s-gap", "--seq", 3)
        self.assertEqual(result.code, 20)
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", good, "--session", "s-gap",
                                  "--seq", 3, "--json").out)
        codes = {f["code"] for f in data["data"]["findings"]}
        self.assertIn("C024", codes)
        self.assertTrue(any(f["sub_code"] == "gapped_seq"
                            for f in data["data"]["findings"]))

    # T-MRG-11
    def test_T_MRG_11_parent_unknown(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", good, "--session", "s-child",
                         "--parent", "nope")
        self.assertEqual(result.code, 20)
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", good, "--session", "s-child",
                                  "--parent", "nope", "--json").out)
        self.assertTrue(any(f["sub_code"] == "parent_unknown"
                            for f in data["data"]["findings"]))

    # T-MRG-12
    def test_T_MRG_12_prev_mismatch(self):
        src, first, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        run_cli("--root", self.root, "check", "--source", src, "--summary", first,
                "--session", "s-prev", "--seq", 1)
        wrong_prev = write(self.root / "wrong-prev.md", summ("전혀 다른 이전 요약"))
        second = write(self.root / "second.md", summ("A안 채택"))
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", second, "--session", "s-prev",
                                  "--seq", 2, "--prev", wrong_prev, "--json").out)
        subs = {f["sub_code"] for f in data["data"]["findings"]}
        self.assertIn("prev_mismatch", subs)

    # T-MRG-13
    def test_T_MRG_13_expect_source_sha(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           options=CheckOptions(expect_source_sha="0" * 64))
        self.assertTrue(any(f.sub_code == "source_changed" for f in report.findings))

    # T-MRG-14
    def test_T_MRG_14_integrity_flagged(self):
        src, summ_file, _ = self.files(support.SHORT_SOURCE, summ("없음"))
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", summ_file, "--session", "s-int",
                                  "--seq", 5, "--json").out)
        self.assertTrue(data["data"]["integrity_blocked"])
        codes = {f["code"] for f in data["data"]["findings"]}
        self.assertIn("C024", codes)
        self.assertGreaterEqual(len(codes), 2)

    # T-MRG-15
    def test_T_MRG_15_idempotent_after_policy_change(self):
        src, good, _ = self.files(support.long_source(), support.NO_TAIL_SUMMARY)
        first = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                   "--summary", good, "--session", "s-idem",
                                   "--seq", 1, "--json").out)
        self.assertIn("C005", [f["code"] for f in first["data"]["findings"]])
        second = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                    "--summary", good, "--session", "s-idem",
                                    "--seq", 1, "--set",
                                    "loss.protect_tail_chars=0", "--json").out)
        self.assertTrue(second["data"]["recorded"] is False)
        codes = [f["code"] for f in second["data"]["findings"]]
        self.assertIn("C005", codes)
        self.assertEqual(second["data"]["verdict"], first["data"]["verdict"])

    # T-LOOP-01
    def test_T_LOOP_01_ratio_longer(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           options=CheckOptions(tokens_before=1000,
                                                tokens_after=1200))
        found = [f for f in report.findings if f.code == "C020"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "longer")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOOP-02
    def test_T_LOOP_02_ratio_over(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           options=CheckOptions(tokens_before=1000, tokens_after=10))
        found = [f for f in report.findings if f.code == "C020"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "over")

    # T-LOOP-03
    def test_T_LOOP_03_small_source_exempt(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           options=CheckOptions(tokens_before=500, tokens_after=900))
        self.assertNotIn("C020", self.codes(report))

    # T-LOOP-04
    def test_T_LOOP_04_estimate_never_blocks(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           options=CheckOptions(strict=True))
        found = [f for f in report.findings if f.code == "C020"]
        for finding in found:
            self.assertNotEqual(str(finding.severity), "BLOCK")

    # T-LOOP-05
    def test_T_LOOP_05_consecutive_block(self):
        loop = LoopContext(session_id="s", seq=3, consecutive=3, lineage_depth=1)
        report = self.rep(None, summ("없음"), loop=loop)
        found = [f for f in report.findings if f.code == "C022"
                 and f.sub_code == "consecutive"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOOP-06
    def test_T_LOOP_06_consecutive_warn(self):
        loop = LoopContext(session_id="s", seq=2, consecutive=2, lineage_depth=1)
        report = self.rep(None, summ("없음"), loop=loop)
        found = [f for f in report.findings if f.code == "C022"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "consecutive_warn")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOOP-07
    def test_T_LOOP_07_consecutive_one(self):
        loop = LoopContext(session_id="s", seq=1, consecutive=1, lineage_depth=1)
        report = self.rep(None, summ("없음"), loop=loop)
        self.assertNotIn("C022", self.codes(report))

    # T-LOOP-08
    def test_T_LOOP_08_no_record_exempt(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", good, "--no-record", "--json")
        data = json.loads(result.out)
        codes = [f["code"] for f in data["data"]["findings"]]
        self.assertNotIn("C022", codes)
        self.assertIn("session_implicit", data["data"]["warnings"])
        self.assertFalse((self.root / ".compaction-gate").exists())

    # T-LOOP-09
    def test_T_LOOP_09_dry_run_checks_loop(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        for seq in (1, 2):
            run_cli("--root", self.root, "check", "--source", src, "--summary", good,
                    "--session", "s-dry", "--seq", seq)
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", good, "--session", "s-dry",
                                  "--seq", 3, "--dry-run", "--json").out)
        codes = [f["code"] for f in data["data"]["findings"]]
        self.assertIn("C022", codes)
        self.assertFalse(data["data"]["recorded"])
        with L.connect(self.root / ".compaction-gate" / "ledger.db", mode="ro") as con:
            runs = con.execute("SELECT COUNT(*) FROM compaction_runs").fetchone()[0]
        self.assertEqual(runs, 2)

    # T-LOOP-10
    def test_T_LOOP_10_premature_warn(self):
        policy = policy_with({"budget": {"enforce_premature": True}})
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, policy,
                           options=CheckOptions(tokens_before=380_000,
                                                tokens_after=6_000))
        found = [f for f in report.findings if f.code == "C022"]
        self.assertTrue(any(f.sub_code == "premature" for f in found))

    # T-LOOP-11
    def test_T_LOOP_11_premature_not_enforced(self):
        policy = policy_with({"budget": {"enforce_premature": True}})
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, policy,
                           options=CheckOptions(tokens_before=390_000,
                                                tokens_after=6_000))
        found = [f for f in report.findings if f.code == "C022"]
        self.assertFalse(any(f.sub_code == "premature" for f in found))

    # T-LOOP-12
    def test_T_LOOP_12_window_full(self):
        loop = LoopContext(session_id="s", seq=1, consecutive=1, lineage_depth=1,
                           effective_window=1000)
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           loop=loop, options=CheckOptions(tokens_before=1000,
                                                           tokens_after=900))
        found = [f for f in report.findings if f.code == "C022"]
        self.assertTrue(any(f.sub_code == "window_full" for f in found))

    # T-LOOP-13
    def test_T_LOOP_13_no_window_skips(self):
        loop = LoopContext(session_id="s", seq=1, consecutive=1, lineage_depth=1,
                           effective_window=None)
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           loop=loop, options=CheckOptions(tokens_before=1000,
                                                           tokens_after=900))
        found = [f for f in report.findings if f.code == "C022"]
        self.assertFalse(any(f.sub_code == "window_full" for f in found))

    # T-LOOP-14
    def test_T_LOOP_14_parent_lineage(self):
        loop = LoopContext(session_id="s", seq=1, consecutive=5, lineage_depth=2)
        report = self.rep(None, summ("없음"), loop=loop)
        found = [f for f in report.findings if f.code == "C022"
                 and f.sub_code == "consecutive"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOOP-15
    def test_T_LOOP_15_identical(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           prev=support.SHORT_SUMMARY)
        found = [f for f in report.findings if f.code == "C023"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "identical")

    # T-LOOP-16
    def test_T_LOOP_16_similar(self):
        prev = support.SHORT_SUMMARY
        changed = prev.replace("리뷰 확인", "리뷰 확인함")
        report = run_check(support.SHORT_SOURCE, changed, self.policy, prev=prev)
        found = [f for f in report.findings if f.code == "C023"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "similar")
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOOP-17
    def test_T_LOOP_17_not_similar(self):
        prev = support.SHORT_SUMMARY
        changed = summary_with(goal="전혀 다른 목표", constraints="다른 제약",
                               progress="다른 진행", decisions="다른 결정",
                               open="다른 질문", next="다른 다음")
        report = run_check(support.SHORT_SOURCE, changed, self.policy, prev=prev)
        self.assertNotIn("C023", self.codes(report))

    # T-LOOP-18
    def test_T_LOOP_18_similar_skipped(self):
        report = run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY, self.policy,
                           prev="", loop=LoopContext(session_id="s", seq=2,
                                                     consecutive=1, lineage_depth=1,
                                                     prev_slots_present=True))
        self.assertIn("similar_skipped", report.warnings)
        self.assertNotIn("C023", self.codes(report))

    # T-LOOP-19
    def test_T_LOOP_19_long_similarity_truncated(self):
        base = support.SHORT_SUMMARY + ("- 배포 절차를 문서로 정리합니다\n" * 1200)
        prev = base
        changed = base + "- 마지막 한 줄만 다릅니다\n"
        report = run_check(support.SHORT_SOURCE, changed, self.policy, prev=prev)
        self.assertIn("similar_truncated", report.warnings)

    # T-LOOP-20
    def test_T_LOOP_20_chain_broken(self):
        src, good, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        run_cli("--root", self.root, "check", "--source", src, "--summary", good,
                "--session", "s-chain", "--seq", 1)
        db = self.root / ".compaction-gate" / "ledger.db"
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                con.execute("DROP TRIGGER trg_audit_no_delete")
                con.execute("DELETE FROM audit_events")
                con.execute("UPDATE meta SET value='12' WHERE key='chain_len'")
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", good, "--session", "s-chain",
                                  "--seq", 2, "--json").out)
        self.assertEqual(data["data"]["verdict"], "BLOCKED")
        self.assertTrue(data["data"]["integrity_blocked"])
        self.assertTrue(any(f["sub_code"] == "chain_broken"
                            for f in data["data"]["findings"]))
        self.assertFalse(data["data"]["recorded"])


if __name__ == "__main__":
    unittest.main()
