"""bridge-mem 개선 회귀 테스트.

저장된 벡터의 norm이 0·음수·비수치로 손상돼도 검색 전체가 죽지 않고
그 행만 건너뛰고 경고(BM-W114)를 남긴다.
"""

from __future__ import annotations

import sqlite3
import unittest

from tests.helpers import TempDirTest, add_note, make_db


class CorruptVectorNormTests(TempDirTest):
    def _corrupt_norm(self, mem, note_id: str, value: object) -> None:
        # 스키마 CHECK(vector_norm > 0)를 뚫고 손상 상태를 만든다(실제 손상·타 도구 쓰기와 같은 상태).
        con = sqlite3.connect(str(mem.path), isolation_level=None)
        try:
            con.execute("PRAGMA ignore_check_constraints=ON")
            con.execute("UPDATE notes SET vector_norm=? WHERE id=?", (value, note_id))
        finally:
            con.close()

    def test_zero_norm_row_is_skipped_not_fatal(self) -> None:
        with make_db(self.tmp) as mem:
            good = add_note(mem, "rate limiting rule", vector=(1.0, 0.0))
            bad = add_note(mem, "rate other", vector=(0.0, 1.0))
            self._corrupt_norm(mem, bad, 0.0)
            result = mem.search("rate", vector=(1.0, 0.0))
            self.assertEqual(result.channels.cosine, "used")
            self.assertIn("BM-W114", [w.code for w in result.warnings])
            ranked_ids = [item.note.id for item in result.ranked]
            self.assertIn(good, ranked_ids)
            # 손상된 행도 실제 벡터로 norm을 다시 계산해 순위에 남는다(조용한 누락 없음).
            self.assertIn(bad, ranked_ids)

    def test_negative_norm_row_is_skipped(self) -> None:
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limiting rule", vector=(1.0, 0.0))
            bad = add_note(mem, "rate other", vector=(0.0, 1.0))
            self._corrupt_norm(mem, bad, -3.0)
            result = mem.search("rate", vector=(1.0, 0.0))
            self.assertIn("BM-W114", [w.code for w in result.warnings])

    def test_non_numeric_norm_row_is_skipped(self) -> None:
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limiting rule", vector=(1.0, 0.0))
            bad = add_note(mem, "rate other", vector=(0.0, 1.0))
            self._corrupt_norm(mem, bad, "oops")
            result = mem.search("rate", vector=(1.0, 0.0))
            self.assertIn("BM-W114", [w.code for w in result.warnings])

    def test_valid_vectors_still_rank(self) -> None:
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limiting rule", vector=(1.0, 0.0))
            add_note(mem, "unrelated text", vector=(0.0, 1.0))
            result = mem.search("rate", vector=(1.0, 0.0))
            self.assertNotIn("BM-W114", [w.code for w in result.warnings])
            self.assertEqual(result.ranked[0].note.summary, "rate limiting rule")


if __name__ == "__main__":
    unittest.main()
