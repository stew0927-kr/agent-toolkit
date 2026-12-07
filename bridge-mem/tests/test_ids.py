"""tests.test_ids — ULID 15건."""

from __future__ import annotations

import random
import unittest

from bridge_mem.errors import UsageError
from bridge_mem.ids import (ALPHABET, UlidFactory, build_ulid, is_ulid, new_ulid,
                            ulid_ms, ulid_parts)
from bridge_mem.timeutil import ManualClock

MS = 1796000000000
SAMPLE = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


class TestIds(unittest.TestCase):
    def test_build_ulid_length(self):
        value = build_ulid(MS, 12345)
        self.assertEqual(len(value), 26)
        self.assertTrue(all(ch in ALPHABET for ch in value))

    def test_build_ulid_lexicographic_is_time(self):
        self.assertLess(build_ulid(1000, 5), build_ulid(2000, 5))
        self.assertLess(build_ulid(1000, 5), build_ulid(1000, 6))

    def test_is_ulid_accepts_upper(self):
        self.assertTrue(is_ulid(SAMPLE))
        self.assertTrue(is_ulid(new_ulid(MS)))

    def test_is_ulid_rejects_lowercase(self):
        self.assertFalse(is_ulid(SAMPLE.lower()))

    def test_is_ulid_rejects_i_l_o_u(self):
        for letter in ("I", "L", "O", "U"):
            candidate = SAMPLE[:25] + letter
            self.assertFalse(is_ulid(candidate), letter)

    def test_is_ulid_rejects_short_long(self):
        self.assertFalse(is_ulid(SAMPLE[:25]))
        self.assertFalse(is_ulid(SAMPLE + "A"))

    def test_ulid_parts_roundtrip(self):
        value = build_ulid(MS, 2 ** 70 + 123)
        self.assertEqual(ulid_parts(value), (MS, 2 ** 70 + 123))

    def test_ulid_ms_decodes(self):
        self.assertEqual(ulid_ms(build_ulid(MS, 0)), MS)

    def test_next_after_none(self):
        factory = UlidFactory(clock=ManualClock(MS))
        value = factory.next_after(None)
        self.assertTrue(is_ulid(value))
        self.assertEqual(ulid_ms(value), MS)

    def test_next_after_same_ms_increments(self):
        factory = UlidFactory(clock=ManualClock(MS))
        previous = build_ulid(MS, 5)
        result = factory.next_after(previous, MS)
        self.assertGreater(result, previous)
        self.assertEqual(ulid_parts(result), (MS, 6))

    def test_next_after_random_overflow_bumps_ms(self):
        factory = UlidFactory(clock=ManualClock(MS))
        previous = build_ulid(MS, (1 << 80) - 1)
        result = factory.next_after(previous, MS)
        self.assertEqual(ulid_ms(result), MS + 1)

    def test_next_after_backdated_ts_does_not_go_backwards(self):
        factory = UlidFactory(clock=ManualClock(MS))
        previous = build_ulid(MS, 10)
        result = factory.next_after(previous, MS - 5000)
        self.assertGreater(result, previous)

    def test_factory_deterministic_with_seed(self):
        first = UlidFactory(rng=random.Random(11), clock=ManualClock(MS))
        second = UlidFactory(rng=random.Random(11), clock=ManualClock(MS))
        self.assertEqual([first.next() for _ in range(3)],
                         [second.next() for _ in range(3)])

    def test_next_after_raises_on_corrupt_prev(self):
        factory = UlidFactory(clock=ManualClock(MS))
        with self.assertRaises(UsageError) as ctx:
            factory.next_after("NOT-A-ULID", MS)
        self.assertEqual(ctx.exception.code, "BM-U006")

    def test_factory_state_starts_clean(self):
        factory = UlidFactory(clock=ManualClock(MS))
        self.assertEqual(factory._last_ms, 0)
        self.assertEqual(factory._last_id, "")
        value = factory.next()
        self.assertGreater(factory._last_ms, 0)
        self.assertEqual(factory._last_id, value)


if __name__ == "__main__":
    unittest.main()
