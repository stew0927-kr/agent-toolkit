"""tests.test_errors — 오류 카탈로그 6건."""

from __future__ import annotations

import os
import re
import unittest

from bridge_mem import errors as errors_mod
from bridge_mem.errors import (BridgeMemError, CODES, EXITS, WARNINGS, StoreError,
                               UsageError)


class TestErrors(unittest.TestCase):
    def test_codes_registry_complete(self):
        for code, exit_code in EXITS.items():
            self.assertIn(code, CODES, code)
            self.assertIsInstance(CODES[code], str)
            self.assertTrue(CODES[code])
            self.assertIn(exit_code, (1, 2, 3, 4, 5, 6, 7, 130))

    def test_exit_codes_match_catalog(self):
        expected = {
            "BM-U001": 1, "BM-U009": 1, "BM-E101": 1, "BM-E201": 3,
            "BM-E202": 3, "BM-E301": 4, "BM-E303": 4, "BM-S403": 3,
            "BM-S404": 6, "BM-S408": 6, "BM-S409": 6, "BM-S410": 6,
            "BM-S501": 5, "BM-I601": 6, "BM-T701": 7, "BM-X001": 2,
        }
        for code, exit_code in expected.items():
            self.assertEqual(EXITS[code], exit_code, code)

    def test_warning_codes_documented(self):
        self.assertEqual(set(WARNINGS), {f"BM-W{n}" for n in range(101, 121)})
        self.assertEqual(len(WARNINGS), 20)

    def test_to_dict_omits_none(self):
        exc = UsageError(message="bad", code="BM-U001")
        self.assertEqual(exc.to_dict(), {"code": "BM-U001", "message": "bad"})
        exc2 = BridgeMemError(message="m", code="BM-X001", hint="h", detail={"a": 1})
        self.assertEqual(exc2.to_dict(),
                         {"code": "BM-X001", "message": "m", "hint": "h",
                          "detail": {"a": 1}})

    def test_error_raise_sites_use_codes(self):
        package = os.path.dirname(errors_mod.__file__)
        error_classes = {name for name, value in vars(errors_mod).items()
                         if isinstance(value, type)
                         and issubclass(value, BridgeMemError)}
        checked = 0
        for name in sorted(os.listdir(package)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(package, name)
            with open(path, "r", encoding="utf-8") as handle:
                lines = handle.readlines()
            index = 0
            while index < len(lines):
                line = lines[index]
                stripped = line.strip()
                if stripped.startswith("raise "):
                    error_class = re.match(r"raise\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
                    if not error_class or error_class.group(1) not in error_classes:
                        index += 1
                        continue
                    statement = line
                    while ("code=" not in statement
                           and not statement.rstrip().endswith(")")
                           and index + 1 < len(lines)
                           and len(statement.splitlines()) < 6):
                        index += 1
                        statement += lines[index]
                    self.assertIn("code=", statement, f"{name}:{index + 1}: {statement}")
                    match = re.search(r'"(BM-[A-Z]\d{3})"', statement)
                    self.assertIsNotNone(match, f"{name}:{index + 1}: no code literal")
                    code = match.group(1)
                    self.assertIn(code, CODES, f"{name}:{index + 1}: {code}")
                    self.assertIn(code, EXITS, f"{name}:{index + 1}: {code}")
                    checked += 1
                index += 1
        self.assertGreater(checked, 30)

    def test_store_error_s408_exit_6(self):
        self.assertEqual(StoreError(code="BM-S408").exit_code, 6)
        self.assertEqual(StoreError().exit_code, 5)


if __name__ == "__main__":
    unittest.main()
