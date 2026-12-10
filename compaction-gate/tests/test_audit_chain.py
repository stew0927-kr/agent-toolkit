"""체인 재계산·변조·삭제·구멍·expect-head·partial·빈 테이블·meta 조작 (15)."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDir, run_cli, write

from compaction_gate import ledger as L
from compaction_gate.models import GENESIS_HASH


class ChainTests(TempDir):
    def make(self) -> tuple[object, str]:
        db = self.ledger()
        src, summ, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        for seq in (1, 2, 3):
            run_cli("--root", self.root, "--db", db, "check", "--source", src,
                    "--summary", summ, "--session", f"s{seq}", "--seq", 1)
        return db, str(db)

    def tamper(self, db, *statements: str) -> None:
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                for name in ("trg_audit_no_update", "trg_audit_no_delete",
                             "trg_runs_no_update", "trg_runs_no_delete"):
                    con.execute(f"DROP TRIGGER IF EXISTS {name}")
                for statement in statements:
                    con.execute(statement)

    def verify(self, db, *extra):
        return run_cli("--root", self.root, "verify-chain", "--db", db, *extra)

    # T-CHAIN-01
    def test_T_CHAIN_01_init_chain(self):
        db = self.ledger()
        result = L.verify_chain(db, full=True)
        self.assertTrue(result.ok)
        self.assertGreaterEqual(result.checked, 1)
        with L.connect(db, mode="ro") as con:
            first = con.execute("SELECT seq, prev_hash FROM audit_events "
                                "ORDER BY seq LIMIT 1").fetchone()
        self.assertEqual(first["seq"], 1)
        self.assertEqual(first["prev_hash"], GENESIS_HASH)

    # T-CHAIN-02
    def test_T_CHAIN_02_three_rows(self):
        db, _ = self.make()
        result = L.verify_chain(db, full=True)
        self.assertTrue(result.ok)
        self.assertGreaterEqual(result.checked, 3)
        with L.connect(db, mode="ro") as con:
            rows = con.execute("SELECT seq, prev_hash, entry_hash FROM audit_events "
                               "ORDER BY seq").fetchall()
        for prev, cur in zip(rows, rows[1:]):
            self.assertEqual(cur["prev_hash"], prev["entry_hash"])

    # T-CHAIN-03
    def test_T_CHAIN_03_entry_hash_tamper(self):
        db, _ = self.make()
        self.tamper(db, "UPDATE audit_events SET entry_hash='%s' WHERE seq=2"
                    % ("f" * 64))
        result = self.verify(db)
        self.assertEqual(result.code, 20)
        self.assertIn("CG-L010", result.err)

    # T-CHAIN-04
    def test_T_CHAIN_04_detail_tamper(self):
        db, _ = self.make()
        self.tamper(db, "UPDATE audit_events SET detail_json='{\"x\":1}' WHERE seq=2")
        result = self.verify(db)
        self.assertEqual(result.code, 20)

    # T-CHAIN-05
    def test_T_CHAIN_05_middle_row_deleted(self):
        db, _ = self.make()
        # chain_len을 MAX(seq)에 맞춰 두어 "구멍"만 남긴다(§4.5 검증 순서 ② 다음 ③).
        self.tamper(db, "DELETE FROM audit_events WHERE seq=2",
                    "UPDATE meta SET value=(SELECT MAX(seq) FROM audit_events)"
                    " WHERE key='chain_len'")
        result = self.verify(db)
        self.assertEqual(result.code, 20)
        detail = L.verify_chain(db, full=True)
        self.assertFalse(detail.ok)
        self.assertEqual(detail.reason, "seq_gap")

    # T-CHAIN-06
    def test_T_CHAIN_06_last_row_deleted(self):
        db, _ = self.make()
        self.tamper(db, "DELETE FROM audit_events WHERE seq=(SELECT MAX(seq) FROM audit_events)")
        result = self.verify(db)
        self.assertEqual(result.code, 20)

    # T-CHAIN-07
    def test_T_CHAIN_07_run_id_moved(self):
        db, _ = self.make()
        self.tamper(db, "UPDATE audit_events SET run_id=NULL WHERE seq=(SELECT MIN(seq)"
                        " FROM audit_events WHERE run_id IS NOT NULL)")
        result = self.verify(db)
        self.assertEqual(result.code, 20)

    # T-CHAIN-08
    def test_T_CHAIN_08_expect_head_ok(self):
        db, _ = self.make()
        current, _seq = L.head(db)
        result = self.verify(db, "--expect-head", current)
        self.assertEqual(result.code, 0, result.err)

    # T-CHAIN-09
    def test_T_CHAIN_09_expect_head_mismatch(self):
        db, _ = self.make()
        result = self.verify(db, "--expect-head", "a" * 64)
        self.assertEqual(result.code, 20)
        self.assertIn("CG-L011", result.err)

    # T-CHAIN-10
    def test_T_CHAIN_10_partial(self):
        db, _ = self.make()
        result = self.verify(db, "--limit", 2)
        self.assertEqual(result.code, 10, result.err)

    # T-CHAIN-11
    def test_T_CHAIN_11_full(self):
        db, _ = self.make()
        result = self.verify(db, "--full")
        self.assertEqual(result.code, 0, result.err)

    # T-CHAIN-12
    def test_T_CHAIN_12_verify_event(self):
        db, _ = self.make()
        self.verify(db)
        with L.connect(db, mode="ro") as con:
            kinds = [r[0] for r in con.execute("SELECT kind FROM audit_events ORDER BY seq")]
        self.assertEqual(kinds[-1], "verify")
        self.assertTrue(L.verify_chain(db, full=True).ok)

    # T-CHAIN-13
    def test_T_CHAIN_13_empty_table_expect_head(self):
        db, _ = self.make()
        self.tamper(db, "DELETE FROM audit_events",
                    "UPDATE meta SET value='9' WHERE key='chain_len'")
        result = self.verify(db, "--expect-head", "b" * 64)
        self.assertEqual(result.code, 20)

    # T-CHAIN-14
    def test_T_CHAIN_14_meta_chain_len_tamper(self):
        db, _ = self.make()
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                con.execute("UPDATE meta SET value='999' WHERE key='chain_len'")
        result = self.verify(db)
        self.assertEqual(result.code, 20)
        detail = L.verify_chain(db, full=True)
        self.assertFalse(detail.ok)
        self.assertEqual(detail.reason, "tail_truncated")

    # T-CHAIN-15
    def test_T_CHAIN_15_check_tail_broken(self):
        db, _ = self.make()
        self.tamper(db, "UPDATE audit_events SET entry_hash='%s' WHERE seq=2" % ("e" * 64))
        src, summ, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        data = json.loads(run_cli("--root", self.root, "--db", db, "check", "--source", src,
                                  "--summary", summ, "--session", "s-new",
                                  "--json").out)
        self.assertEqual(data["data"]["verdict"], "BLOCKED")
        self.assertTrue(any(f["sub_code"] == "chain_broken"
                            for f in data["data"]["findings"]))
        self.assertFalse(data["data"]["recorded"])

    # T-CHAIN-16
    def test_T_CHAIN_16_chain_len_below_max_detected(self):
        # chain_len을 그대로 둔 채 유효한 해시로 행을 덧붙이면(원장 직접 편집)
        # 꼬리 검사도 전체 검사도 잡아야 한다(§4.5 ②: chain_len != MAX(seq)).
        db, _ = self.make()
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                for name in ("trg_audit_no_update", "trg_audit_no_delete",
                             "trg_meta_update_guard"):
                    con.execute(f"DROP TRIGGER IF EXISTS {name}")
                prev = con.execute("SELECT seq, entry_hash FROM audit_events "
                                   "ORDER BY seq DESC LIMIT 1").fetchone()
                seq = int(prev["seq"]) + 1
                at = "2026-12-11T00:00:00+09:00"
                digest = L.entry_hash(seq, at, "check", None, "forged",
                                      {"forged": True}, prev["entry_hash"])
                con.execute(
                    "INSERT INTO audit_events(seq, at, kind, run_id, subject,"
                    " detail_json, chain_version, prev_hash, entry_hash)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (seq, at, "check", None, "forged", '{\"forged\":true}',
                     L.CHAIN_VERSION, prev["entry_hash"], digest))
        result = self.verify(db)
        self.assertEqual(result.code, 20, result.out + result.err)
        detail = L.verify_chain(db, full=True)
        self.assertFalse(detail.ok)
        self.assertEqual(detail.reason, "tail_truncated")
        src, summ, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        data = json.loads(run_cli("--root", self.root, "--db", db, "check",
                                  "--source", src, "--summary", summ,
                                  "--session", "s-forged", "--json").out)
        self.assertEqual(data["data"]["verdict"], "BLOCKED")
        self.assertTrue(any(f["sub_code"] == "chain_broken"
                            for f in data["data"]["findings"]))
        self.assertFalse(data["data"]["recorded"])

    # T-CHAIN-17
    def test_T_CHAIN_17_reported_head_is_current(self):
        # verify-chain은 verify 이벤트를 쓴다. 보고하는 head가 **그 뒤의 실제 머리**여야
        # 그 값을 --expect-head로 쓰는 CI 절차가 거짓 불일치로 죽지 않는다.
        db, _ = self.make()
        result = self.verify(db, "--json")
        self.assertEqual(result.code, 0, result.err)
        head = result.json["data"]["head"]
        self.assertEqual(head, L.head(db)[0])
        again = self.verify(db, "--json", "--expect-head", head)
        self.assertEqual(again.code, 0, again.out + again.err)

    # T-CHAIN-18
    def test_T_CHAIN_18_head_truncation_caught_by_check(self):
        # 앞쪽 감사 행을 지우고 chain_len을 맞춰도, 테이블 전체를 보는 경우(check의 테일 창보다 작은 원장)
        # 에는 seq가 1에서 시작하지 않으므로 꼬리 검사가 거부해야 한다.
        db, _ = self.make()
        self.tamper(db, "DELETE FROM audit_events WHERE seq <= 2",
                    "UPDATE meta SET value=(SELECT MAX(seq) FROM audit_events)"
                    " WHERE key='chain_len'")
        src, summ, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        data = json.loads(run_cli("--root", self.root, "--db", db, "check",
                                  "--source", src, "--summary", summ,
                                  "--session", "s-head", "--json").out)
        self.assertEqual(data["data"]["verdict"], "BLOCKED")
        self.assertTrue(any(f["sub_code"] == "chain_broken"
                            for f in data["data"]["findings"]))
        self.assertFalse(data["data"]["recorded"])

    # T-CHAIN-19
    def test_T_CHAIN_19_emptied_audit_with_runs_detected(self):
        # 감사 행을 모두 지우고 chain_len을 0으로 맞추면 --expect-head 없이도
        # `check`가 원장 불신(C024 chain_broken)으로 거부해야 한다(런이 남아 있으므로 모순).
        db, _ = self.make()
        self.tamper(db, "DELETE FROM audit_events",
                    "UPDATE meta SET value='0' WHERE key='chain_len'")
        result = self.verify(db)
        self.assertEqual(result.code, 20, result.out + result.err)
        src, summ, _ = self.files(support.SHORT_SOURCE, support.SHORT_SUMMARY)
        data = json.loads(run_cli("--root", self.root, "--db", db, "check",
                                  "--source", src, "--summary", summ,
                                  "--session", "s-empty", "--json").out)
        self.assertEqual(data["data"]["verdict"], "BLOCKED")
        self.assertTrue(any(f["sub_code"] == "chain_broken"
                            for f in data["data"]["findings"]))
        self.assertFalse(data["data"]["recorded"])


if __name__ == "__main__":
    unittest.main()
