"""강화 — ReDoS·폭탄·금지 API·경합·출력 주입 (§15.14 HD01~HD19)."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path

import support
from duet_skill_sync import bundler, exporter, ledger, linter, parser
from duet_skill_sync import text as t
from duet_skill_sync.errors import DssError
from duet_skill_sync.models import ExportOptions, GateMode, Target

NOW = support.NOW
PACKAGE = Path(__file__).resolve().parents[1] / "duet_skill_sync"


class HardeningTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def test_hd01_redos(self):
        for pattern in ("(a+)+$", "(a|aa)+$", "(.*).*x", r"(\w+\s?)+$"):
            ok, reason = linter.check_pattern_safety(pattern)
            self.assertFalse(ok, pattern)
        self.assertTrue(linter.check_pattern_safety("(?<![가-힣])반드시")[0])

    def test_hd02_scan_budget(self):
        root = support.case_root("hd02", {"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"})
        surf = parser.parse_surface(root, policy=support.policy())
        units = parser.unit_texts(surf)
        rule = support.pack().by_id["DSS-L001"]
        budget = linter.ScanBudget(limit_ms=-1, started=time.perf_counter())
        with self.assertRaises(DssError) as ctx:
            linter.detect(rule, [u for u in units if u.kind in rule.units],
                          compiled=linter.compile_patterns(support.pack()),
                          scan_budget=budget, policy=support.policy(), surface=surf)
        self.assertEqual(ctx.exception.code, "DSS-P005")

    def test_hd03_many_files(self):
        root = support.temp_root() / "hd03"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS})
        for i in range(60):
            (root / "rules" / f"r{i:03d}.md").write_text("# t\n", encoding="utf-8")
        items = list(__import__("duet_skill_sync.paths", fromlist=["x"]).iter_files(
            root, limits=__import__("duet_skill_sync.models", fromlist=["x"]).Limits(
                max_files=20)))
        skipped = [i for i in items if not isinstance(i, tuple)]
        self.assertTrue(skipped)

    def test_hd04_deep_tree(self):
        from duet_skill_sync import paths as paths_mod
        from duet_skill_sync.models import Limits
        root = support.temp_root() / "hd04"
        deep = root
        for i in range(8):
            deep = deep / f"d{i}"
        deep.mkdir(parents=True)
        (deep / "x.md").write_text("x", encoding="utf-8")
        items = list(paths_mod.iter_files(root, limits=Limits(max_depth=3)))
        self.assertTrue(any(not isinstance(i, tuple) for i in items))

    def test_hd05_total_bytes(self):
        from duet_skill_sync import paths as paths_mod
        from duet_skill_sync.models import Limits
        root = support.temp_root() / "hd05"
        root.mkdir()
        for i in range(5):
            (root / f"f{i}.md").write_text("x" * 500, encoding="utf-8")
        items = list(paths_mod.iter_files(root, limits=Limits(max_total_bytes=800)))
        self.assertTrue(any(not isinstance(i, tuple) for i in items))

    def test_hd06_nul(self):
        root = support.temp_root() / "hd06"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS})
        (root / "rules" / "nul.md").write_bytes(b"# t\n\x00\x01\n")
        surf = parser.parse_surface(root, policy=support.policy())
        self.assertTrue(any(str(s.reason) == "binary" for s in surf.skipped))

    def test_hd07_deep_yaml(self):
        text = "version: 1\na:\n  b:\n    c:\n      d: 1\n"
        with self.assertRaises(DssError) as ctx:
            parser.parse_yaml_subset(text, where="d.yaml", max_depth=2)
        self.assertEqual(ctx.exception.code, "DSS-E006")

    def test_hd08_large_frontmatter(self):
        body = "---\nname: big\ndescription: " + "가" * 9000 + "\n---\n\n# t\n"
        with self.assertRaises(DssError) as ctx:
            support.surface_of(support.case_root(
                "hd08", {".claude/skills/big/SKILL.md": body}, False))
        self.assertEqual(ctx.exception.code, "DSS-E007")

    def test_hd09_similarity_budget(self):
        files = {}
        sentences = [f"문장 {i}를 정리해서 표로 만든다." for i in range(600)]
        body = "\n".join(" ".join(sentences[i:i + 50]) for i in range(0, 600, 50))
        for i in range(12):
            files[f".claude/skills/s{i:02d}/SKILL.md"] = support.skill_md(
                f"s{i:02d}", "## 하는 일\n" + body)
        files["rules/refusals.md"] = support.BASE_REFUSALS
        files["CLAUDE.md"] = support.BASE_CLAUDE
        root = support.case_root("hd09", files, False)
        started = time.perf_counter()
        _surf, result = support.lint_of(root)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0)
        self.assertGreater(result.summary.pairs_skipped, 0)

    def test_hd10_ansi(self):
        out = t.sanitize_preview("\x1b[31mred\x1b]52;c;xx\x07")
        self.assertNotIn("\x1b", out)
        self.assertIn("\\u001b", out)

    def test_hd11_bidi(self):
        out = t.sanitize_preview("a\u202eb\u200bc\ufeff")
        self.assertNotIn("\u202e", out)
        self.assertNotIn("\u200b", out)
        self.assertNotIn("\ufeff", out)

    def test_hd12_image_injection(self):
        out = t.sanitize_preview("![x](http://evil.example/p.png)")
        self.assertTrue(out.startswith("!["))
        self.assertNotIn("\n", out)

    def test_hd13_manual_update(self):
        base = support.temp_root()
        db = base / "ledger.db"
        root = support.good_root(base)
        ledger.initialize(db, root=root, rulepack_hash=support.pack().sha256,
                          policy_hash=support.policy().sha256, now=NOW)
        warn_root = support.case_root("hd13warn", {
            "rules/warn.md": "# 범위\n내 메일 확인해.\n", "CLAUDE.md": support.BASE_CLAUDE,
            "rules/refusals.md": support.BASE_REFUSALS}, False)
        surf = parser.parse_surface(root, policy=support.policy())
        con = ledger.connect(db)
        try:
            ledger.record_run_start(con, run_id="run-1765580400-hd1300000001",
                                    command="lint", root=str(root), args_json="{}",
                                    tool_version="0.1.0", now=NOW)
            sid = ledger.record_snapshot(con, surf, run_id="run-1765580400-hd1300000001",
                                         now=NOW, rulepack_hash=support.pack().sha256,
                                         policy_hash=support.policy().sha256)
            lint = support.lint_of(warn_root)[1]
            self.assertTrue(lint.findings)
            ledger.record_lint(con, lint, snapshot_id=sid,
                               run_id="run-1765580400-hd1300000001", now=NOW)
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE lint_findings SET severity='warn'")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM lint_findings")
        finally:
            con.close()

    def test_hd14_sql_injection_path(self):
        base = support.temp_root()
        db = base / "ledger.db"
        root = support.good_root(base)
        evil = "rules/a'; DROP TABLE runs; --.md"
        support.write(root, {evil: "# t\n- 정리한다.\n"})
        ledger.initialize(db, root=root, rulepack_hash=support.pack().sha256,
                          policy_hash=support.policy().sha256, now=NOW)
        surf = parser.parse_surface(root, policy=support.policy())
        con = ledger.connect(db)
        try:
            ledger.record_run_start(con, run_id="run-1765580400-aaaaaaaaaaaa",
                                    command="lint", root=str(root), args_json="{}",
                                    tool_version="0.1.0", now=NOW)
            sid = ledger.record_snapshot(con, surf, run_id="run-1765580400-aaaaaaaaaaaa",
                                         now=NOW, rulepack_hash=support.pack().sha256,
                                         policy_hash=support.policy().sha256)
            ledger.upsert_sources(con, surf, snapshot_id=sid, now=NOW)
            row = con.execute("SELECT rel_path FROM sources WHERE rel_path=?",
                              (evil,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(ledger.row_counts(con)["runs"], 1)
        finally:
            con.close()

    def test_hd15_forbidden_api(self):
        forbidden_modules = {"subprocess", "socket", "urllib", "http", "requests",
                             "clipboard", "tkinter"}
        forbidden_calls = {"eval", "exec", "compile"}
        problems = []
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in forbidden_modules:
                            problems.append((path.name, alias.name))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split(".")[0] in forbidden_modules:
                        problems.append((path.name, node.module))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in forbidden_calls:
                        problems.append((path.name, node.func.id))
        self.assertEqual(problems, [])

    def test_hd16_concurrent_lint(self):
        base = support.temp_root()
        db = base / "ledger.db"
        root = support.good_root(base)
        ledger.initialize(db, root=root, rulepack_hash=support.pack().sha256,
                          policy_hash=support.policy().sha256, now=NOW)
        results = []

        def worker(index: int) -> None:
            run_id = f"run-1765580400-conc{index:08d}"
            try:
                con = ledger.connect(db)
                try:
                    ledger.record_run_start(con, run_id=run_id, command="lint",
                                            root=str(root), args_json="{}",
                                            tool_version="0.1.0", now=NOW)
                    surf = parser.parse_surface(root, policy=support.policy())
                    sid = ledger.record_snapshot(con, surf, run_id=run_id, now=NOW,
                                                 rulepack_hash=support.pack().sha256,
                                                 policy_hash=support.policy().sha256)
                    ledger.upsert_sources(con, surf, snapshot_id=sid, now=NOW)
                    results.append("ok")
                finally:
                    con.close()
            except DssError as exc:
                results.append(exc.code)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(results)
        self.assertTrue(all(item in ("ok", "DSS-D005") for item in results), results)
        con = ledger.connect(db, readonly=True)
        try:
            self.assertEqual(ledger.verify_chain(con).state, "ok")
        finally:
            con.close()

    def test_hd17_bundle_midway_failure(self):
        base = support.temp_root()
        root = support.good_root(base)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        out = base / "bundle"
        bundler.build_bundle(surf, out, plan=plan, lint=lint, policy=support.policy(),
                             now=NOW)
        before = (out / "bundle.json").read_bytes()
        (out / "skills").mkdir(exist_ok=True)
        (out / "REPORT.md").unlink()
        (out / "REPORT.md").mkdir()
        with self.assertRaises(Exception):
            bundler.build_bundle(surf, out, plan=plan, lint=lint, policy=support.policy(),
                                 now=NOW + 1)
        self.assertEqual((out / "bundle.json").read_bytes(), before)
        verified = bundler.verify_bundle(out)
        self.assertFalse(verified.ok)
        self.assertIn("REPORT.md", verified.missing)

    def test_hd18_secret_not_logged(self):
        secret = "ghp_" + "z" * 30
        root = support.case_root("hd18", {"rules/s.md": "# 비밀\ntoken: " + secret + "\n"})
        code, out, err = support.run_cli(["--root", str(root), "--now", str(NOW), "lint",
                                          "--no-db", "--json"])
        self.assertEqual(code, 2)
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)
        payload = json.loads(out)
        previews = [f.get("preview", "") for f in payload["data"]["findings"]]
        self.assertTrue(any("[redacted:" in p for p in previews))

    def test_hd19_snippet_hash_not_original(self):
        value = "hunter2!"
        root = support.case_root("hd19", {"rules/s.md": "# 비밀\npassword= " + value + "\n"})
        _surf, result = support.lint_of(root)
        hit = support.rules_hit(result, "DSS-L016")[0]
        naive = hashlib.sha256(value.encode("utf-8")).hexdigest()
        naive2 = hashlib.sha256(t.normalize_text(value).encode("utf-8")).hexdigest()
        self.assertNotEqual(hit.snippet_hash, naive)
        self.assertNotEqual(hit.snippet_hash, naive2)
        self.assertEqual(len(hit.snippet_hash), 64)
        matched = "password= " + value
        expected = t.sha256_hex(
            f"secret\u241f{len(matched)}\u241f{matched[:2]}\u241f{matched[-2:]}")
        self.assertEqual(hit.snippet_hash, expected)


if __name__ == "__main__":
    unittest.main()
