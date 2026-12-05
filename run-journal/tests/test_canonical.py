"""T01~T06 — canonical JSON and the hash chain."""

from __future__ import annotations

import unittest

from run_journal import hashchain
from run_journal.canonical import canonical_bytes, canonical_json, digest_of
from run_journal.errors import UsageError
from support import Base


class CanonicalTests(Base):
    def test_t01_canonical_is_platform_free(self) -> None:
        a = {"b": 1, "a": [1, 2, {"z": "한글", "y": None}]}
        b = {"a": [1, 2, {"y": None, "z": "한글"}], "b": 1}
        self.assertEqual(canonical_bytes(a), canonical_bytes(b))
        self.assertEqual(canonical_json(a), '{"a":[1,2,{"y":null,"z":"한글"}],"b":1}')
        self.assertIn("한글", canonical_json(a))

    def test_t02_nan_is_rejected(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            canonical_bytes({"x": float("nan")})
        self.assertEqual(ctx.exception.code, "RJ-E111")

    def test_t03_fixed_event_vectors(self) -> None:
        vectors = [
            (dict(seq=1, ts=1700000000.123456, run_id="r1", step_id="a", generation=1,
                  kind="run_created", from_state=None, to_state="ACTIVE", actor="tester",
                  detail_json='{"plan_steps":["a","b"]}', prev_hash=hashchain.GENESIS),
             "34e4427940b185a8f6faa859a0c4498a8cd48f1b2469e6ac4ccb74aa37d9da8d"),
            (dict(seq=2, ts=1700000001.5, run_id="r1", step_id="a", generation=1,
                  kind="step_claimed", from_state="PENDING", to_state="RUNNING",
                  actor="tester", detail_json='{"owner":"h:1","ttl":120}',
                  prev_hash="a" * 64),
             "8b700150cff95c00e389146e3c5dd4f351128f07242e3ae7f829f1ae7e48ba69"),
            (dict(seq=3, ts=1700000002.0, run_id="한글run", step_id="보내기", generation=2,
                  kind="note", from_state=None, to_state=None, actor=None,
                  detail_json='{"why":"한글"}', prev_hash="b" * 64),
             "0b36170c793de3a561c2605395d1ae91cac7dd43e34ac53fc7626c8b442bf2c6"),
        ]
        for payload, expected in vectors:
            self.assertEqual(hashchain.event_hash(**payload), expected)

    def test_t04_real_seconds_round_to_microseconds(self) -> None:
        base = dict(seq=1, ts=0.0, run_id="r", step_id="a", generation=1, kind="note",
                    from_state=None, to_state=None, actor=None, detail_json="{}",
                    prev_hash=hashchain.GENESIS)
        one = dict(base, ts=1700000000.1234561)
        two = dict(base, ts=1700000000.1234564)
        self.assertEqual(hashchain.event_hash(**one), hashchain.event_hash(**two))

    def test_t05_detail_tamper_is_detected_at_its_seq(self) -> None:
        self.start("r", ["a", "b"])
        self.claim("a", pure=True)
        conn = self.j.store.connect()
        conn.execute("UPDATE events SET detail_json='{\"x\":1}' WHERE seq=2")
        report = self.j.inspect_chain()
        self.assertFalse(report["ok"])
        self.assertEqual(report["first_bad_seq"], 2)
        self.assertEqual(report["code"], "RJ-E401")

    def test_t06_middle_delete_and_tail_delete(self) -> None:
        self.start("r", ["a", "b", "c"])
        for step in ("a", "b", "c"):
            token = self.token(step, pure=True)
            self.j.complete("r", step, token=token)
        conn = self.j.store.connect()
        conn.execute("DELETE FROM events WHERE seq=3")
        report = self.j.inspect_chain()
        self.assertFalse(report["ok"])
        self.assertIn("RJ-E403", [report["code"], "RJ-E402"])
        # restore and cut the tail: the chain alone cannot see it, the anchor can
        self.tearDown()
        self.setUp()
        self.start("r", ["a", "b", "c"])
        for step in ("a", "b", "c"):
            token = self.token(step, pure=True)
            self.j.complete("r", step, token=token)
        conn = self.j.store.connect()
        max_seq = conn.execute("SELECT MAX(seq) AS m FROM events").fetchone()["m"]
        conn.execute("DELETE FROM events WHERE seq > ?", (max_seq - 1,))
        conn.execute("UPDATE meta SET value=? WHERE key='chain_len'", (str(max_seq - 1),))
        head = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        conn.execute("UPDATE meta SET value=? WHERE key='chain_head'", (head["hash"],))
        report = self.j.inspect_chain()
        self.assertFalse(report["ok"])
        self.assertEqual(report["code"], "RJ-E405")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
