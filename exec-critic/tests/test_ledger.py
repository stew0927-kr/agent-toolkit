import json
import os
import time
import unittest

from exec_critic import canon, ledger
from exec_critic.errors import ECError

import helpers


class LedgerTest(helpers.RepoTestCase):
    def book(self):
        return ledger.Ledger(os.path.join(self.temp_dir("ec-ledger-"), "state"))

    def test_chain_and_head(self):
        book = self.book()
        first = book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        second = book.append(kind="verify", attempt_id="a", outcome="FAIL", round_number=1)
        self.assertEqual(first["seq"], 1)
        self.assertEqual(second["seq"], 2)
        summary = book.verify()
        self.assertEqual(summary["entries"], 2)
        self.assertEqual(summary["head_seq"], 2)

    def test_entry_edit_is_detected(self):
        book = self.book()
        book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        with open(book.ledger_path, "rb") as handle:
            entry = json.loads(handle.read().decode("utf-8").splitlines()[0])
        entry["outcome"] = "PASS"
        canon.atomic_write_bytes(book.ledger_path,
                                 canon.canonical_json(entry) + b"\n")
        with self.assertRaises(ECError) as context:
            book.verify()
        self.assertEqual(context.exception.code, "E_LEDGER_TAMPERED")

    def test_tail_truncation_is_detected(self):
        book = self.book()
        book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        book.append(kind="verify", attempt_id="a", outcome="FAIL", round_number=1)
        with open(book.ledger_path, "rb") as handle:
            lines = handle.read().splitlines()
        canon.atomic_write_bytes(book.ledger_path, b"\n".join(lines[:-1]) + b"\n")
        with self.assertRaises(ECError) as context:
            book.verify()
        self.assertEqual(context.exception.code, "E_LEDGER_TRUNCATED")

    def test_anchor_bundle_mismatch(self):
        book = self.book()
        entry = book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        book.anchor_append("a", entry["seq"], "sha256:first", entry["entry_sha256"])
        with self.assertRaises(ECError) as context:
            book.verify(attempt_id="a", bundle_sha256="sha256:second")
        self.assertEqual(context.exception.code, "E_ANCHOR_MISMATCH")

    def test_anchor_chain_is_verified(self):
        book = self.book()
        first = book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        book.anchor_append("a", first["seq"], "sha256:b", first["entry_sha256"])
        second = book.append(kind="verify", attempt_id="a", outcome="FAIL")
        book.anchor_append("a", second["seq"], "sha256:b", second["entry_sha256"])
        self.assertEqual(book.verify()["anchors"], 2)

    def test_stale_lock_is_reclaimed(self):
        state = os.path.join(self.temp_dir("ec-lock-"), "state")
        ledger.ensure_state(state)
        lock = os.path.join(state, "lock")
        with open(lock, "w", encoding="utf-8") as handle:
            handle.write("{}")
        old = time.time() - (ledger.LOCK_STALE_SECONDS + 60)
        os.utime(lock, (old, old))
        with ledger.StateLock(state) as acquired:
            self.assertIn("W_STALE_LOCK", acquired.warnings)
        self.assertFalse(os.path.exists(lock))

    def test_next_round_uses_max_of_ledger_and_runs(self):
        book = self.book()
        book.append(kind="verify", attempt_id="a", outcome="FAIL", round_number=2)
        run_dir = os.path.join(book.state_dir, "runs", "r1")
        os.makedirs(run_dir, exist_ok=True)
        canon.atomic_write_json(os.path.join(run_dir, "verdict.json"),
                                {"schema": "exec-critic.verify/1",
                                 "attempt_id": "a", "round": 4})
        self.assertEqual(book.next_round("a"), 5)

    def test_runs_without_ledger_entries_are_truncation(self):
        book = self.book()
        book.append(kind="freeze", attempt_id="a", outcome="FROZEN")
        run_dir = os.path.join(book.state_dir, "runs", "r1")
        os.makedirs(run_dir, exist_ok=True)
        canon.atomic_write_json(os.path.join(run_dir, "verdict.json"),
                                {"schema": "exec-critic.verify/1",
                                 "attempt_id": "a", "round": 1})
        with self.assertRaises(ECError) as context:
            book.cross_check("a")
        self.assertEqual(context.exception.code, "E_LEDGER_TRUNCATED")

    def test_qualification_verdicts_are_not_rounds(self):
        book = self.book()
        run_dir = os.path.join(book.state_dir, "runs", "q1")
        os.makedirs(run_dir, exist_ok=True)
        canon.atomic_write_json(os.path.join(run_dir, "verdict.json"),
                                {"schema": "exec-critic.qualification/1",
                                 "attempt_id": "a"})
        self.assertEqual(book.cross_check("a")["run_verdicts"], 0)

    def test_token_roundtrip_and_expiry(self):
        book = self.book()
        token = book.issue_token("CR-1", "CR-1-a1", approve_new=True)
        path = os.path.join(self.temp_dir("ec-token-"), "token.json")
        canon.atomic_write_json(path, token)
        checked = book.check_token(path, "CR-1", "CR-1-a1")
        self.assertEqual(checked["max_rounds"], 5)
        expired = dict(token)
        expired["expires"] = 1
        expired["hmac"] = book.sign({k: v for k, v in expired.items() if k != "hmac"})
        canon.atomic_write_json(path, expired)
        with self.assertRaises(ECError) as context:
            book.check_token(path, "CR-1", "CR-1-a1")
        self.assertEqual(context.exception.code, "E_TOKEN_INVALID")

    def test_token_signature_tamper(self):
        book = self.book()
        token = book.issue_token("CR-1", "CR-1-a1", approve_new=True)
        token["max_rounds"] = 99
        path = os.path.join(self.temp_dir("ec-token2-"), "token.json")
        canon.atomic_write_json(path, token)
        with self.assertRaises(ECError) as context:
            book.check_token(path, "CR-1", "CR-1-a1")
        self.assertEqual(context.exception.code, "E_TOKEN_INVALID")


if __name__ == "__main__":
    unittest.main()
