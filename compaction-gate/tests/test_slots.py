"""정규화·헤더 별칭·펜스·중복·순서·JSON 슬롯·상한·슬롯별 line_no (17)."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDir, run_cli, write

from compaction_gate import extractor as ex
from compaction_gate.models import InputError, Slot


class SlotTests(TempDir):
    def _parse(self, text: str, **kw):
        return ex.parse_slots(text, self.policy.slots, limits=self.policy.limits, **kw)

    # T-SLOT-01
    def test_T_SLOT_01_english_headers(self):
        text = support.summary_with(goal="목표 문장", constraints="제약",
                                    progress="진행", decisions="결정",
                                    open="질문", next="다음")
        blocks, warnings = self._parse(text)
        self.assertEqual([b.slot for b in blocks if b.header_line],
                         [Slot.GOAL, Slot.CONSTRAINTS, Slot.PROGRESS,
                          Slot.DECISIONS, Slot.OPEN, Slot.NEXT])
        report = self.report(summary=text)
        self.assertTrue(report.slot_order_ok)

    # T-SLOT-02
    def test_T_SLOT_02_korean_headers(self):
        text = ("목표:\n- 가\n제약조건:\n- 나\n진행상황:\n- 다\n"
                "결정사항:\n- 라\n열린 질문:\n- 마\n다음 단계:\n- 바\n")
        blocks, _ = self._parse(text)
        found = [b.slot for b in blocks if b.header_line]
        self.assertEqual(found, [Slot.GOAL, Slot.CONSTRAINTS, Slot.PROGRESS,
                                 Slot.DECISIONS, Slot.OPEN, Slot.NEXT])

    # T-SLOT-03
    def test_T_SLOT_03_markdown_and_bullet_header(self):
        text = "## **GOAL**\n- 항목\n- GOAL\n## NEXT\n- 다음\n"
        blocks, _ = self._parse(text)
        goal = next(b for b in blocks if b.slot is Slot.GOAL)
        self.assertEqual(len(goal.lines), 2)
        self.assertEqual(goal.lines[1].text, "GOAL")

    # T-SLOT-04
    def test_T_SLOT_04_missing_slot(self):
        text = support.summary_with(goal="가", constraints=None, progress="나",
                                    decisions="다", open="라", next="마")
        report = self.report(summary=text)
        self.assertIn("C001", self.codes(report))
        self.assertIn(Slot.CONSTRAINTS, report.slots_missing)
        blocking = [f for f in report.findings if f.code == "C001"]
        self.assertTrue(all(str(f.severity) == "BLOCK" for f in blocking))

    # T-SLOT-05
    def test_T_SLOT_05_no_header_is_input_error(self):
        with self.assertRaises(InputError) as ctx:
            self._parse("그냥 문장입니다.\n아무 슬롯도 없습니다.\n")
        self.assertEqual(ctx.exception.code, "CG-V002")
        src, summ, _ = self.files(summary="헤더가 없는 요약\n")
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record")
        self.assertEqual(result.code, 2)

    # T-SLOT-06
    def test_T_SLOT_06_required_slot_empty(self):
        text = support.summary_with(goal="가", constraints="나", progress="다",
                                    decisions="라", open="마", next="")
        report = self.report(summary=text)
        empty = [f for f in report.findings if f.code == "C002"]
        self.assertTrue(any(f.sub_code == "required" and str(f.slot) == "NEXT"
                            for f in empty))
        self.assertTrue(any(str(f.severity) == "BLOCK" for f in empty))

    # T-SLOT-07
    def test_T_SLOT_07_optional_slot_empty_is_warn(self):
        text = support.summary_with(goal="가", constraints="나", progress="다",
                                    decisions="라", open="", next="마")
        report = self.report(summary=text)
        empty = [f for f in report.findings if f.code == "C002"]
        self.assertTrue(empty)
        self.assertTrue(all(str(f.severity) == "WARN" for f in empty))

    # T-SLOT-08
    def test_T_SLOT_08_order(self):
        text = ("## GOAL\n- 가\n## DECISIONS\n- 다\n## PROGRESS\n- 나\n"
                "## CONSTRAINTS\n- 제\n## OPEN\n- 라\n## NEXT\n- 마\n")
        blocks, _ = self._parse(text)
        self.assertEqual(sum(1 for b in blocks if b.header_line), 6)
        report = self.report(summary=text)
        self.assertIn("C003", self.codes(report))
        self.assertFalse(report.slot_order_ok)

    # T-SLOT-09
    def test_T_SLOT_09_five_slots_ordered(self):
        text = ("## GOAL\n- 가\n## CONSTRAINTS\n- 나\n## PROGRESS\n- 다\n"
                "## DECISIONS\n- 라\n## NEXT\n- 마\n")
        report = self.report(summary=text)
        self.assertIn("C001", self.codes(report))
        self.assertNotIn("C003", self.codes(report))

    # T-SLOT-10
    def test_T_SLOT_10_duplicate_line_same_slot(self):
        text = support.summary_with(goal="가", constraints="같은 문장\n같은 문장",
                                    progress="다", decisions="라", open="마", next="바")
        report = self.report(summary=text)
        found = [f for f in report.findings if f.code == "C004"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].sub_code, "duplicate")

    # T-SLOT-11
    def test_T_SLOT_11_same_line_other_slot(self):
        text = support.summary_with(goal="가", constraints="공통 문장",
                                    progress="다", decisions="공통 문장",
                                    open="마", next="바")
        report = self.report(summary=text)
        self.assertNotIn("C004", self.codes(report))

    # T-SLOT-12
    def test_T_SLOT_12_fence_header_ignored(self):
        text = ("## GOAL\n- 가\n```\nGOAL:\n- 코드 안\n```\n## NEXT\n- 마\n")
        blocks, _ = self._parse(text)
        goal = next(b for b in blocks if b.slot is Slot.GOAL)
        self.assertEqual(goal.header_line, 1)
        self.assertTrue(any("코드 안" in line.text for line in goal.lines))

    # T-SLOT-13
    def test_T_SLOT_13_duplicate_header_appends(self):
        text = "## GOAL\n- 가\n## GOAL\n- 나\n## NEXT\n- 마\n"
        blocks, warnings = self._parse(text)
        goal = next(b for b in blocks if b.slot is Slot.GOAL)
        self.assertEqual(len(goal.lines), 2)
        self.assertIn("duplicate_header", warnings)
        self.assertNotIn("C004", self.codes(self.report(summary=text)))

    # T-SLOT-14
    def test_T_SLOT_14_json_slots(self):
        payload = {s: [f"{s} 항목"] for s in ("GOAL", "CONSTRAINTS", "PROGRESS",
                                             "DECISIONS", "OPEN", "NEXT")}
        blocks, _ = self._parse(json.dumps(payload), fmt="json-slots")
        self.assertEqual(sum(1 for b in blocks if b.lines), 6)
        for block_ in blocks:
            if block_.lines:
                self.assertEqual(block_.lines[0].line_no, 1)

    # T-SLOT-15
    def test_T_SLOT_15_json_numeric_value(self):
        payload = {"GOAL": 3, "NEXT": ["x"]}
        with self.assertRaises(InputError) as ctx:
            self._parse(json.dumps(payload), fmt="json-slots")
        self.assertEqual(ctx.exception.code, "CG-V003")

    # T-SLOT-16
    def test_T_SLOT_16_slot_overflow(self):
        many = "\n".join(f"항목 {i}" for i in range(45))
        text = support.summary_with(goal="가", constraints=many, progress="다",
                                    decisions="라", open="마", next="바")
        report = self.report(summary=text)
        found = [f for f in report.findings if f.code == "C004"]
        self.assertTrue(any(f.sub_code == "overflow" for f in found))

    # T-SLOT-17
    def test_T_SLOT_17_json_slots_persist_rows(self):
        payload = {s: [f"{s} 하나"] for s in ("GOAL", "CONSTRAINTS", "PROGRESS",
                                             "DECISIONS", "OPEN", "NEXT")}
        src = write(self.root / "source.txt", support.SHORT_SOURCE)
        summ = write(self.root / "slots.json", json.dumps(payload, ensure_ascii=False))
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--session", "s-json",
                         "--input-format", "json-slots")
        self.assertIn(result.code, (0, 10, 20), result.err)
        with support.L.connect(self.root / ".compaction-gate" / "ledger.db",
                              mode="ro") as con:
            rows = con.execute("SELECT slot, line_no FROM compaction_slots "
                               "ORDER BY slot, line_no").fetchall()
        self.assertEqual(len(rows), 6)
        self.assertEqual({r["line_no"] for r in rows}, {1})


if __name__ == "__main__":
    unittest.main()
