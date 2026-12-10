"""test_candidates — 후보 스키마·경계값·배치·batch_id (26)."""
from __future__ import annotations

import json
import unittest

from tests.support import (Env, candidate, default_policy, make_root, parse,
                           run_cli, temp_dir, write, write_bytes)

from mem_intake import gate
from mem_intake.models import InputError, UsageError


class TestCandidates(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.policy = default_policy(self.root)

    def _parse(self, **kw):
        return parse(candidate(**kw), policy=self.policy)

    def _assert_code(self, code, fn, *args, **kw):
        with self.assertRaises(InputError) as ctx:
            fn(*args, **kw)
        self.assertEqual(ctx.exception.code, code)

    def test_T_CAND_01_minimal_defaults(self):
        c = self._parse()
        self.assertEqual(str(c.layer), "L1")
        self.assertEqual(c.verified_at, "2026-12-11T00:00:00Z")
        self.assertTrue(c.verified_assumed)

    def test_T_CAND_02_unknown_key(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "summry": "x"}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V003")
        self.assertIn("subject", ctx.exception.hint)

    def test_T_CAND_03_claim_type(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "claim": 123}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V004")

    def test_T_CAND_04_kind_case_sensitive(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "kind": "RULE"}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V004")

    def test_T_CAND_05_tags_string(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "tags": "deploy"}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V004")

    def test_T_CAND_06_tags_count(self):
        c = self._parse(tags=[f"t{i}" for i in range(10)])
        found = gate.check_structure(c, self.policy)
        self.assertIn("X411", [f.code for f in found])
        kept, dropped = gate.clean_tags(c, self.policy)
        self.assertEqual(len(kept), 8)
        self.assertEqual(dropped, 2)

    def test_T_CAND_07_tags_length(self):
        c = self._parse(tags=["x" * 40])
        self.assertIn("X411", [f.code for f in gate.check_structure(c, self.policy)])

    def test_T_CAND_08_note_too_long(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "note": "x" * 600}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V004")

    def test_T_CAND_09_unknowns_too_long(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_candidate({**candidate(), "unknowns": "x" * 600}, seq=1,
                                 now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V004")

    def test_T_CAND_10_jsonl_three(self):
        raw = "\n".join(json.dumps(candidate(subject=f"a.b.{i}", claim=f"사실 번호 {i} 확인"))
                        for i in range(3))
        cands, sha = gate.parse_batch(raw, form="jsonl", now="2026-12-11T00:00:00Z",
                                      policy=self.policy)
        self.assertEqual([c.seq for c in cands], [1, 2, 3])
        self.assertEqual(len(sha), 64)

    def test_T_CAND_11_jsonl_broken_line(self):
        raw = json.dumps(candidate()) + "\n{broken\n"
        with self.assertRaises(InputError) as ctx:
            gate.parse_batch(raw, form="jsonl", now="2026-12-11T00:00:00Z",
                             policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V006")
        self.assertEqual(ctx.exception.detail.get("line"), 2)

    def test_T_CAND_12_duplicate_seq(self):
        a = json.dumps({**candidate(), "seq": 1})
        b = json.dumps({**candidate(subject="b.c.d"), "seq": 1})
        with self.assertRaises(InputError) as ctx:
            gate.parse_batch(a + "\n" + b, form="jsonl", now="2026-12-11T00:00:00Z",
                             policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V009")

    def test_T_CAND_13_single_json(self):
        cands, _ = gate.parse_batch(json.dumps(candidate()), form="json",
                                    now="2026-12-11T00:00:00Z", policy=self.policy)
        self.assertEqual(len(cands), 1)

    def test_T_CAND_14_empty(self):
        with self.assertRaises(InputError) as ctx:
            gate.parse_batch("", form="jsonl", now="2026-12-11T00:00:00Z",
                             policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V008")

    def test_T_CAND_15_batch_too_large(self):
        raw = "\n".join(json.dumps(candidate(subject=f"a.b.{i}", claim=f"사실 {i} 확인함"))
                        for i in range(1001))
        with self.assertRaises(InputError) as ctx:
            gate.parse_batch(raw, form="jsonl", now="2026-12-11T00:00:00Z",
                             policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V002")

    def test_T_CAND_16_json_too_large(self):
        write_bytes(self.root, "big.json", b"{" + b" " * (4 * 1024 * 1024))
        code, out, err = run_cli(["intake", "--root", str(self.root),
                                  "--from-json", "big.json", "--db",
                                  str(self.root / "x.db")])
        self.assertEqual(code, 2)
        self.assertIn("MI-V002", err)

    def test_T_CAND_17_line_too_long(self):
        raw = json.dumps(candidate(claim="가" * 70000))
        with self.assertRaises(InputError) as ctx:
            gate.parse_batch(raw, form="jsonl", now="2026-12-11T00:00:00Z",
                             policy=self.policy)
        self.assertEqual(ctx.exception.code, "MI-V002")

    def test_T_CAND_18_from_json_and_single(self):
        code, _, err = run_cli(["intake", "--root", str(self.root), "--from-json", "x",
                                "--subject", "a.b", "--claim", "c", "--kind", "fact"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U002", err)

    def test_T_CAND_19_supersedes_format(self):
        code, _, err = run_cli(["intake", "--root", str(self.root),
                                "--subject", "a.b", "--claim", "배포는 화요일이다",
                                "--kind", "fact", "--supersedes", "XYZ"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U007", err)

    def test_T_CAND_20_batch_id_format(self):
        code, _, err = run_cli(["intake", "--root", str(self.root),
                                "--subject", "a.b", "--claim", "배포는 화요일이다",
                                "--kind", "fact", "--batch-id", "b-zzzz"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U009", err)

    def test_T_CAND_21_batch_id_content_mismatch(self):
        env = Env(self)
        state = {"subject": "deploy.state.result", "claim": "배포가 성공했다",
                 "kind": "state", "layer": "L0"}
        write(env.root, "a.jsonl", json.dumps(state) + "\n")
        write(env.root, "b.jsonl", json.dumps({**state, "claim": "배포가 실패했다"}) + "\n")
        code, _, _ = env.cli(["intake", "--from-json", "a.jsonl",
                              "--batch-id", "b-aaaaaaaa"])
        self.assertIn(code, (0, 10))
        code2, _, err2 = env.cli(["intake", "--from-json", "b.jsonl",
                                  "--batch-id", "b-aaaaaaaa"])
        self.assertEqual(code2, 2)
        self.assertIn("MI-V007", err2)

    def test_T_CAND_22_now_format(self):
        code, _, err = run_cli(["intake", "--root", str(self.root), "--now", "어제",
                                "--subject", "a.b", "--claim", "배포는 화요일이다",
                                "--kind", "fact"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U008", err)

    def test_T_CAND_23_same_batch_twice(self):
        env = Env(self)
        write(env.root, "a.jsonl", json.dumps(candidate()) + "\n")
        code1, d1, _ = env.json_cli(["intake", "--from-json", "a.jsonl"])
        code2, d2, _ = env.json_cli(["intake", "--from-json", "a.jsonl"])
        self.assertEqual(d1["data"]["batch_id"], d2["data"]["batch_id"])
        self.assertFalse(d1["data"]["replayed"])
        self.assertTrue(d2["data"]["replayed"])
        self.assertEqual(env.count("mem_batches"), 1)

    def test_T_CAND_24_claim_trimmed(self):
        c = self._parse(claim="   배포는 매주 화요일이다   ")
        self.assertEqual(c.claim, "배포는 매주 화요일이다")

    def test_T_CAND_25_claim_nfkc(self):
        c = self._parse(claim="ＡＢＣ 배포 확인")
        self.assertEqual(c.claim, "ABC 배포 확인")

    def test_T_CAND_26_subject_nfc(self):
        import unicodedata
        c = self._parse(subject=unicodedata.normalize("NFD", "배포.규칙"))
        self.assertEqual(c.subject, unicodedata.normalize("NFC", "배포.규칙"))


if __name__ == "__main__":
    unittest.main()
