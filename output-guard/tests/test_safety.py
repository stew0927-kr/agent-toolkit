"""Safety nets: catalog coverage, stdlib-only, performance, frozen corpus."""

from __future__ import annotations

import ast
import glob
import os
import time
import unittest

from output_guard.codes import ALL_CODES, CATALOG
from output_guard.errors import Severity, Stage, StageResult, Verdict
from output_guard.selftest import run_corpus

HERE = os.path.dirname(__file__)
ROOT = os.path.dirname(HERE)


class CodesCoveredTests(unittest.TestCase):
    """Every catalog code must be exercised somewhere in the suite or the corpus."""

    def test_catalog_codes_referenced(self):
        texts = []
        for path in glob.glob(os.path.join(HERE, "*.py")) + glob.glob(os.path.join(ROOT, "evals", "cases", "*", "*.json")):
            with open(path, encoding="utf-8") as fh:
                texts.append(fh.read())
        blob = "\n".join(texts)
        missing = [code for code in ALL_CODES if code not in blob]
        self.assertEqual(missing, [], f"테스트에 등장하지 않는 코드: {missing}")

    def test_catalog_shape(self):
        for code, item in CATALOG.items():
            self.assertIsInstance(item["stage"], Stage, code)
            self.assertIsInstance(item["severity"], Severity, code)
            self.assertTrue(item["title"], code)
            self.assertTrue(item["why"], code)
            self.assertTrue(item["fix"], code)

    def test_explain_registered(self):
        from output_guard.codes import explain

        for code in ALL_CODES:
            self.assertEqual(explain(code)["code"], code)

    def test_review_codes_are_review(self):
        review_codes = ["W2_DATE_YEAR_OMITTED", "W2_TWO_DIGIT_YEAR", "W2_RANGE_ENDPOINT",
                        "OG215", "W2_CONTEXT_AMBIGUOUS", "W2_NEGATION_CONTEXT", "W2_URL_SCHEME",
                        "W2_TZ_DIFFERS", "W2_SKIPPED_BY_FLAG", "W2_VALUE_ATTRIBUTION",
                        "W2_PERCENT_SCALE", "W2_DATE_QUALIFIER", "W2_NAME_ABBREV",
                        "W2_SPACE_AMBIGUOUS", "W2_VAT_UNSPECIFIED", "OG208"]
        for code in review_codes:
            self.assertIs(CATALOG[code]["severity"], Severity.REVIEW, code)


class StdlibOnlyTests(unittest.TestCase):
    ALLOWED = {
        "json", "re", "decimal", "unicodedata", "datetime", "argparse", "unittest", "enum",
        "dataclasses", "typing", "pathlib", "os", "sys", "hashlib", "time", "glob", "io",
        "collections", "functools", "itertools", "math", "textwrap", "shutil", "tempfile",
        "traceback", "contextlib", "copy", "string", "warnings", "__future__",
    }

    def test_imports_are_stdlib(self):
        problems = []
        for path in glob.glob(os.path.join(ROOT, "output_guard", "*.py")):
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        if root not in self.ALLOWED and root != "output_guard":
                            problems.append(f"{os.path.basename(path)}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        continue
                    if node.module is None:
                        continue
                    root = node.module.split(".")[0]
                    if root not in self.ALLOWED and root != "output_guard":
                        problems.append(f"{os.path.basename(path)}: from {node.module}")
        self.assertEqual(problems, [], problems)

    def test_no_eval_exec_subprocess(self):
        problems = []
        for path in glob.glob(os.path.join(ROOT, "output_guard", "*.py")):
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            tree = ast.parse(source, path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in ("eval", "exec", "compile"):
                        problems.append(f"{os.path.basename(path)}: {node.func.id}()")
                if (isinstance(node, ast.Attribute) and node.attr in ("Popen", "check_output", "system")
                        and isinstance(node.value, ast.Name) and node.value.id in ("subprocess", "os")):
                    problems.append(f"{os.path.basename(path)}: {node.value.id}.{node.attr}")
        self.assertEqual(problems, [], problems)

    def test_no_assert_in_package(self):
        problems = []
        for path in glob.glob(os.path.join(ROOT, "output_guard", "*.py")):
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    problems.append(f"{os.path.basename(path)}:{node.lineno}")
        self.assertEqual(problems, [], "검증 경로에 assert를 쓰면 -O에서 사라집니다")

    def test_package_files_exist(self):
        for name in ("__init__.py", "__main__.py", "cli.py", "errors.py", "codes.py", "jsonio.py",
                     "pointer.py", "schemacompile.py", "schema.py", "korenum.py", "dates.py",
                     "textnorm.py", "entities.py", "claims.py", "crosscheck.py", "contract.py",
                     "gate.py", "report.py", "selftest.py", "options.py"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, "output_guard", name)), name)


class PerformanceTests(unittest.TestCase):
    def test_one_mb_source_50_claims(self):
        from output_guard.claims import Claim

        block = "항목 금액 1,000원, 2,000원, 3,000원. 발행일 2026년 12월 5일. 회사 (주)한양테크. "
        source = (block * (1_000_000 // len(block) + 1))[:1_000_000]
        document = {f"a{i}": 1000 for i in range(45)}
        document.update({"v": "(주)한양테크", "d": "2026-12-05", "n": 3000, "t": 2000, "u": 1000})
        claims = [Claim(pointer=f"/a{i}", kind="amount") for i in range(45)]
        claims += [Claim(pointer="/v", kind="entity"), Claim(pointer="/d", kind="date"),
                   Claim(pointer="/n", kind="amount"), Claim(pointer="/t", kind="amount"),
                   Claim(pointer="/u", kind="amount")]
        from output_guard.crosscheck import build_sources, crosscheck_document
        from output_guard.options import normalize

        opts = normalize({})
        started = time.monotonic()
        result = crosscheck_document(document, claims, build_sources(source, opts), opts)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0, f"{elapsed:.2f}s")
        self.assertTrue(result.stats["tokens"] > 0)

    def test_unique_items_50k(self):
        from output_guard.schema import validate

        items = list(range(50_000))
        started = time.monotonic()
        issues = validate(document=items, schema={"type": "array", "uniqueItems": True})
        elapsed = time.monotonic() - started
        self.assertEqual([i.code for i in issues], [])
        self.assertLess(elapsed, 5.0)

    def test_depth_60(self):
        document = 1
        schema = {"type": "integer"}
        for _ in range(60):
            document = [document]
            schema = {"type": "array", "items": schema}
        from output_guard.schema import validate

        issues = validate(document=document, schema=schema)
        self.assertEqual([i.code for i in issues], [])

    def test_node_budget(self):
        from output_guard.jsonio import check_value_budget
        from output_guard.errors import OutputGuardError

        big = [[1] * 1000 for _ in range(300)]
        with self.assertRaises(OutputGuardError):
            check_value_budget(big)


class FrozenCorpusTests(unittest.TestCase):
    def test_corpus_passes(self):
        result = run_corpus(os.path.join(ROOT, "evals", "cases"))
        self.assertTrue(result["ok"], result["summary_text"])
        self.assertEqual(result["report"]["false_pass_rate"], 0.0)
        self.assertGreaterEqual(result["report"]["total"], 28)

    def test_all_exit_codes_covered(self):
        result = run_corpus(os.path.join(ROOT, "evals", "cases"))
        exits = {case.get("exit_code") for case in result["report"]["cases"]}
        for code in (0, 10, 11, 20, 30, 40):
            self.assertIn(code, exits, f"exit {code} 케이스가 없습니다")


if __name__ == "__main__":
    unittest.main()
