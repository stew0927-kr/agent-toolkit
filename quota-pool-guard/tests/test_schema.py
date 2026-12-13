"""T-S01~T-S13 — 스키마·PRAGMA·DDL 정적 검사(§5.3)."""

from __future__ import annotations

import re
import unittest

import support
from support import LedgerTest

from quota_pool_guard import schema


class SchemaTest(LedgerTest):
    def test_s01_tables(self) -> None:
        ledger = self.open_ledger()
        tables = ledger.store.table_names()
        expected = set(schema.TABLE_NAMES)
        self.assertEqual(len(expected), 14)
        self.assertEqual(tables & expected, expected)
        self.assertEqual(ledger.store.count("pools"), 4)

    def test_s02_views(self) -> None:
        ledger = self.open_ledger()
        views = ledger.store.view_names()
        self.assertEqual(len(schema.VIEW_NAMES), 7)
        self.assertEqual(views & set(schema.VIEW_NAMES), set(schema.VIEW_NAMES))

    def test_s03_triggers(self) -> None:
        ledger = self.open_ledger()
        triggers = ledger.store.trigger_names()
        expected = set(schema.TRIGGER_NAMES)
        self.assertEqual(len(expected), 58)
        self.assertEqual(triggers, expected)

    def test_s04_indexes(self) -> None:
        ledger = self.open_ledger()
        names = ledger.store.index_names()
        expected = set(schema.INDEX_NAMES)
        self.assertEqual(len(expected), 14)
        self.assertTrue(expected.issubset(names), sorted(expected - names))
        self.assertEqual(len(names), 23)

    def test_s05_schema_sql_is_derived(self) -> None:
        self.assertEqual(schema.SCHEMA_SQL, ";\n".join(schema.CORE_STATEMENTS))
        self.assertEqual(len(schema.CORE_STATEMENTS), 93)

    def test_s06_application_id_and_version(self) -> None:
        ledger = self.open_ledger()
        self.assertEqual(ledger.store.application_id(), 0x51504731)
        self.assertEqual(ledger.store.user_version(), 1)

    def test_s07_journal_mode_wal(self) -> None:
        ledger = self.open_ledger()
        self.assertEqual(ledger.store.journal_mode(), "wal")

    def test_s08_pool_seed(self) -> None:
        ledger = self.open_ledger()
        rows = ledger.store.raw.execute(
            "SELECT pool, weight_ppm, reserve_ppm, priority FROM pools ORDER BY priority"
        ).fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual([row["weight_ppm"] for row in rows], [400_000, 300_000, 200_000, 100_000])
        self.assertEqual([row["priority"] for row in rows], [1, 2, 3, 4])

    def test_s09_chain_first_row(self) -> None:
        ledger = self.open_ledger()
        rows = support.chain_rows(ledger.store.raw)
        self.assertEqual(rows[0][0], 1)
        self.assertEqual(rows[0][2], "init")
        self.assertEqual(rows[0][5], "")

    def test_s10_meta_keys(self) -> None:
        ledger = self.open_ledger()
        for key in ("created_at", "policy_version", "schema"):
            self.assertIsNotNone(ledger.store.meta_get(key), key)
        self.assertEqual(ledger.store.meta_get("schema"), "qpg-chain/1")

    def test_s11_ddl_twice(self) -> None:
        ledger = self.open_ledger()
        con = ledger.store.raw
        for statement in schema.CORE_STATEMENTS:
            con.execute(statement)
        self.assertEqual(len(ledger.store.table_names() & set(schema.TABLE_NAMES)), 14)

    def test_s12_no_real_tokens(self) -> None:
        text = "\n".join(
            line for line in schema.SCHEMA_SQL.splitlines() if not line.strip().startswith("--")
        )
        for token in ("REAL", "NUMERIC", "FLOAT", "DOUBLE"):
            self.assertIsNone(re.search(rf"\b{token}\b", text, re.IGNORECASE), token)

    def test_s13_integer_columns_have_typeof(self) -> None:
        problems: list[str] = []
        count = 0
        for statement in schema.CORE_STATEMENTS:
            head = [line for line in statement.splitlines()
                    if line.strip() and not line.strip().startswith("--")]
            if not head or not head[0].upper().startswith("CREATE TABLE"):
                continue
            for line in statement.splitlines():
                match = re.match(r"\s*([a-z_]+)\s+INTEGER\b", line)
                if match:
                    count += 1
                    if "typeof(" not in line:
                        problems.append(match.group(1))
        self.assertEqual(count, 64, f"INTEGER 열 {count}개")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
