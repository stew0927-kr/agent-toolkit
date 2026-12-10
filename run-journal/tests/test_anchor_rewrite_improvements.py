"""run-journal 개선 회귀 테스트.

앵커는 같은 길이에서 다시 쓰인 체인(rewrite in place)을 덮어쓰지 않는다. 예전에는
`current.seq > seq`만 거절해서, 체인을 같은 이벤트 수로 갈아치운 뒤 다음 쓰기가 앵커를
새 해시로 덮어썼다 — 유일한 외부 증거가 사라지는 경로였다.
"""

from __future__ import annotations

import unittest

from run_journal.anchor import Anchor
from support import Base


class AnchorRewriteTests(Base):
    def _events(self, count: int) -> None:
        self.start("r", [f"s{i}" for i in range(count)])
        for i in range(count):
            token = self.token(f"s{i}", pure=True)
            self.j.complete("r", f"s{i}", token=token)

    def test_same_length_different_hash_is_refused(self) -> None:
        self._events(2)
        anchor = self.j.store.anchor
        current = anchor.read()
        self.assertIsNotNone(current)
        written = anchor.write(seq=int(current["seq"]), hash_hex="f" * 64, at=self.clock.wall())
        self.assertFalse(written)
        self.assertEqual(anchor.read()["hash"], current["hash"])

    def test_same_length_same_hash_is_accepted(self) -> None:
        self._events(2)
        anchor = self.j.store.anchor
        current = anchor.read()
        written = anchor.write(seq=int(current["seq"]), hash_hex=current["hash"], at=self.clock.wall())
        self.assertTrue(written)

    def test_forward_move_is_still_accepted(self) -> None:
        self._events(1)
        anchor = self.j.store.anchor
        current = anchor.read()
        written = anchor.write(seq=int(current["seq"]) + 1, hash_hex="a" * 64, at=self.clock.wall())
        self.assertTrue(written)
        self.assertEqual(anchor.read()["seq"], int(current["seq"]) + 1)

    def test_rewrite_then_write_keeps_old_evidence_and_warns(self) -> None:
        self._events(3)
        anchor = self.j.store.anchor
        captured = anchor.read()
        # 같은 길이의 체인을 새 해시로 갈아치운 상황을 흉내낸다.
        self.assertFalse(anchor.write(seq=int(captured["seq"]), hash_hex="b" * 64, at=self.clock.wall()))
        self.assertEqual(anchor.read()["hash"], captured["hash"])
        # store 레벨에서도 조용히 넘어가지 않고 W014 경고를 남긴다.
        self.j.store.anchor_errors.clear()
        self.assertFalse(self.j.store.update_anchor(int(captured["seq"]), "b" * 64))
        self.assertIn("W014", self.j.store.anchor_errors)

    def test_evil_anchor_object_rejects_without_touching_file(self) -> None:
        anchor = Anchor(self.j.path.parent / "own.anchor", db_id="x")
        anchor.write(seq=5, hash_hex="1" * 64, at=self.clock.wall())
        self.assertFalse(anchor.write(seq=5, hash_hex="2" * 64, at=self.clock.wall()))
        self.assertTrue(anchor.write(seq=6, hash_hex="3" * 64, at=self.clock.wall()))
        self.assertFalse(anchor.write(seq=4, hash_hex="4" * 64, at=self.clock.wall()))
        self.assertEqual(anchor.read()["seq"], 6)


if __name__ == "__main__":
    unittest.main()
