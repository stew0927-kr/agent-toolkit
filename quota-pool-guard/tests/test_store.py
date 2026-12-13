"""T-D01~T-D15 — 연결·트랜잭션·체인·예외 매핑(§4.7)."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

import support
from support import LedgerTest

from quota_pool_guard.errors import StoreError
from quota_pool_guard.store import APPLICATION_ID, RetryPolicy, Store, _as_store_error, chain_hash


class StoreTest(LedgerTest):
    def test_d01_missing_file(self) -> None:
        target = self.tmp / "nope.db"
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E501")
        self.assertFalse(target.exists())

    def test_d02_create_and_init(self) -> None:
        target = self.tmp / "new.db"
        store = Store.connect(target, create=True)
        try:
            self.assertEqual(store.state, "uninitialized")
            ledger = self.open_ledger()
            self.assertEqual(ledger.store.user_version(), 1)
        finally:
            store.close()
        self.assertTrue(target.exists())

    def test_d03_foreign_application_id(self) -> None:
        target = self.tmp / "foreign.db"
        con = sqlite3.connect(str(target))
        con.execute("PRAGMA user_version=1")
        con.commit()
        con.close()
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E503")

    def test_d04_newer_schema(self) -> None:
        target = self.tmp / "newer.db"
        con = sqlite3.connect(str(target))
        con.execute(f"PRAGMA application_id={APPLICATION_ID}")
        con.execute("PRAGMA user_version=2")
        con.commit()
        con.close()
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E504")

    def test_d05_uninitialized(self) -> None:
        target = self.tmp / "empty.db"
        sqlite3.connect(str(target)).close()
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E505")

    def test_d06_not_a_database(self) -> None:
        target = self.tmp / "text.db"
        target.write_text("이것은 DB가 아닙니다", encoding="utf-8", newline="\n")
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E506")

    def test_d07_read_only_transaction(self) -> None:
        ledger = self.open_ledger()
        read_only = Store.connect(ledger.store.path, create=False, read_only=True)
        try:
            with self.assertRaises(StoreError) as caught:
                read_only.transaction(lambda con: None)
            self.assertEqual(caught.exception.code, "QPG-E508")
        finally:
            read_only.close()

    def test_d08_locked_database(self) -> None:
        ledger = self.open_ledger()
        other = Store.connect(ledger.store.path, create=False, busy_timeout_ms=100,
                              retry=RetryPolicy(attempts=2, base_delay_s=0.01))
        try:
            ledger.store.raw.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaises(StoreError) as caught:
                    other.transaction(lambda con: con.execute("SELECT 1").fetchone())
                self.assertEqual(caught.exception.code, "QPG-E502")
            finally:
                ledger.store.raw.execute("ROLLBACK")
        finally:
            other.close()

    def test_d09_transaction_rolls_back(self) -> None:
        ledger = self.open_ledger()
        before = support.row_count(ledger.store.raw, "pools")

        def _work(con: sqlite3.Connection) -> None:
            con.execute("UPDATE pools SET weight_ppm = 1 WHERE pool = 'cc-headless'")
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            ledger.store.transaction(_work)
        self.assertEqual(support.row_count(ledger.store.raw, "pools"), before)
        weight = ledger.store.raw.execute(
            "SELECT weight_ppm FROM pools WHERE pool = 'cc-headless'"
        ).fetchone()[0]
        self.assertEqual(weight, 300_000)

    def test_d10_nested_begin(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(StoreError) as caught:
            ledger.store.transaction(lambda con: con.execute("BEGIN"))
        self.assertEqual(caught.exception.code, "QPG-E702")

    def test_d11_append_chain_twice(self) -> None:
        ledger = self.open_ledger()
        first_seq, first_hash = ledger.store.append_chain("repair", "a", "1" * 64, self.now)
        second_seq, second_hash = ledger.store.append_chain("repair", "b", "2" * 64, self.now)
        self.assertEqual(second_seq, first_seq + 1)
        row = ledger.store.raw.execute(
            "SELECT prev_hash FROM chain WHERE seq = ?", (second_seq,)
        ).fetchone()
        self.assertEqual(row["prev_hash"], first_hash)
        expected = chain_hash(second_seq, self.now, "repair", "b", "2" * 64, first_hash)
        self.assertEqual(second_hash, expected)
        self.assertTrue(ledger.store.verify_chain().verified)

    def test_d12_tampered_chain(self) -> None:
        ledger = self.open_ledger()
        ledger.store.append_chain("repair", "a", "1" * 64, self.now)
        copy = support.copy_database(ledger.store.path, self.tmp / "copy.db")
        con = sqlite3.connect(str(copy))
        try:
            support.drop_triggers(con, "chain")
            con.execute("UPDATE chain SET hash = ? WHERE seq = 1", ("0" * 64,))
            con.commit()
        finally:
            con.close()
        store = Store.connect(copy, create=False)
        try:
            status = store.verify_chain()
            self.assertFalse(status.verified)
            self.assertEqual(status.first_bad_seq, 1)
        finally:
            store.close()

    def test_d13_directory_path(self) -> None:
        target = self.tmp / "folder"
        target.mkdir()
        with self.assertRaises(StoreError) as caught:
            Store.connect(target, create=False)
        self.assertEqual(caught.exception.code, "QPG-E507")

    def test_d14_disk_error_mapping(self) -> None:
        error = _as_store_error(sqlite3.OperationalError("disk I/O error"))
        self.assertEqual(error.code, "QPG-E509")

    def test_d15_missing_table_mapping(self) -> None:
        error = _as_store_error(sqlite3.OperationalError("no such table: x"))
        self.assertEqual(error.code, "QPG-E500")


if __name__ == "__main__":
    unittest.main()
