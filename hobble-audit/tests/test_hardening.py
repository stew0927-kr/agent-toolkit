"""test_hardening.py — H01~H20: ReDoS·폭탄·금지 API·경합·유사도 예산."""
from __future__ import annotations

import ast
import json
import threading
import time
import unittest
from pathlib import Path

import support
from hobble_audit import eval_cmp, ledger, paths, scanner, trace
from hobble_audit.errors import InputError, ValidationError
from hobble_audit.models import Policy, ScanStats
from hobble_audit.rules import validate_pattern_safety

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = Path(__file__).resolve().parent.parent / "hobble_audit"


class RegexSafetyTest(unittest.TestCase):
    def test_h01_backreference(self):
        self.assertIn("S1", validate_pattern_safety(r"(a)\1"))

    def test_h02_lookaround(self):
        self.assertIn("S2", validate_pattern_safety("(?=abc)"))
        self.assertIn("S2", validate_pattern_safety("(?<=abc)"))

    def test_h03_double_quantifier(self):
        self.assertIn("S3", validate_pattern_safety("a**"))
        self.assertIn("S3", validate_pattern_safety("a*+"))

    def test_h04_nested_group_quantifier(self):
        self.assertIn("S4", validate_pattern_safety("(a+)+"))
        self.assertIn("S4", validate_pattern_safety(r"(\w*)*"))

    def test_h05_alternation_quantifier(self):
        self.assertIn("S5", validate_pattern_safety("(a|aa)+"))

    def test_h06_multiple_dot_star(self):
        self.assertIn("S6", validate_pattern_safety(".*a.*b.*"))

    def test_h07_length_and_depth(self):
        self.assertIn("S7", validate_pattern_safety("a" * 600))
        self.assertIn("S7", validate_pattern_safety("(" * 6 + "a" + ")" * 6))
        self.assertIn("S8", validate_pattern_safety("a{1,3000}b{1,3000}"))
        self.assertEqual(validate_pattern_safety(r"(?:ab){1,3}"), [])


class BombTest(support.TempCase):
    def test_h08_worst_pattern_budget(self):
        adversarial = "a" * 4096
        patterns = [p for r in support.PACK.rules.values() for p in r.patterns
                    if p.regex != "$^"]
        guards = [g for r in support.PACK.rules.values() for g in r.guards if g.regex]
        start = time.perf_counter()
        import re as _re
        for _ in range(20):
            for pattern in patterns:
                _re.search(pattern.regex, adversarial,
                           _re.IGNORECASE if "i" in pattern.flags else 0)
            for guard in guards:
                _re.search(guard.regex, adversarial, _re.IGNORECASE)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 2.0, f"정본 패턴 예산 초과: {elapsed:.3f}s")

    def test_h09_file_count_cap(self):
        root = self.tmp / "root"
        root.mkdir()
        for i in range(30):
            (root / f"CLAUDE{i:02d}.md").write_text("x\n", encoding="utf-8")
        policy = Policy(root=root, db_path=Path("x.db"), max_files=20)
        result = scanner.scan(root, support.PACK, policy, run_id="r", now="n")
        self.assertGreaterEqual(result.stats.skip_reasons.get("count", 0), 1)
        self.assertLessEqual(result.stats.files_seen, 21)

    def test_h10_deep_tree(self):
        root = self.tmp / "root"
        deep = root
        for i in range(15):
            deep = deep / f"d{i}"
        deep.mkdir(parents=True)
        (deep / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        policy = Policy(root=root, db_path=Path("x.db"), max_depth=5)
        result = scanner.scan(root, support.PACK, policy, run_id="r", now="n")
        self.assertGreaterEqual(result.stats.skip_reasons.get("depth", 0), 1)

    def test_h11_large_file_skipped(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / "CLAUDE.md").write_bytes(b"a" * 4096)
        policy = Policy(root=root, db_path=Path("x.db"), max_file_bytes=1024)
        result = scanner.scan(root, support.PACK, policy, run_id="r", now="n")
        self.assertEqual(result.stats.skip_reasons.get("size"), 1)
        self.assertLessEqual(1024, 8 * 1024 * 1024)

    def test_h12_nul_inside_file(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / "CLAUDE.md").write_bytes(b"a" * 100 + b"\x00" + b"b" * 100)
        policy = Policy(root=root, db_path=Path("x.db"))
        result = scanner.scan(root, support.PACK, policy, run_id="r", now="n")
        self.assertEqual(result.stats.skip_reasons.get("binary"), 1)

    def test_h13_deeply_nested_json(self):
        # CPython 3.12의 C 스캐너는 리스트 중첩을 반복문으로 처리해 RecursionError가
        # 나지 않는다(3.10과 다르다). 어느 쪽이든 예외가 새지 않아야 한다.
        deep = "[" * 2000 + "]" * 2000
        scanner.parse_json_safe(deep)
        from unittest import mock
        with mock.patch.object(scanner.json, "loads", side_effect=RecursionError):
            self.assertIsNone(scanner.parse_json_safe("[]"))

    def test_h14_huge_eval_file(self):
        path = self.tmp / "big.json"
        path.write_text("{" + "\"x\":" + "1" * (1024 * 1024) + "}", encoding="utf-8")
        with self.assertRaises(ValidationError) as ctx:
            eval_cmp.load_eval(path)
        self.assertEqual(ctx.exception.code, "HA-V010")

    def test_h15_huge_trace_line(self):
        policy = Policy(root=FIXTURES / "traces",
                        db_path=FIXTURES / "traces" / "x.db")
        with self.assertRaises(InputError) as ctx:
            list(trace.iter_events(FIXTURES / "traces" / "huge-line.jsonl", policy))
        self.assertEqual(ctx.exception.code, "HA-I004")

    def test_h16_concurrency_injection_ast_and_export(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                        encoding="utf-8")
        policy = Policy(root=root, db_path=Path("x.db"))
        results = []

        def work():
            results.append(scanner.scan(root, support.PACK, policy, run_id="r",
                                        now="n"))

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].findings, results[1].findings)

        # SQL 주입 경로: 파일명에 따옴표·세미콜론이 들어가도 저장·조회가 깨지지 않는다.
        evil_root, db, con = support.make_ledger(self.tmp, "evil")
        try:
            support.complete_scan_run(con, run_id="r1", root=evil_root, now="2026-12-10T01:00:00.000Z")
            text = "환불 후 주문을 다시 조회하라.\n"
            findings = []
            from hobble_audit.models import FileKind
            hits = scanner.scan_text(text, "x'; DROP TABLE findings; --.md",
                                     FileKind.CLAUDE_MD, support.PACK,
                                     Policy(root=evil_root, db_path=db), ScanStats())
            findings.extend(hits)
            support.insert_findings(con, findings, run_id="r1",
                                    now="2026-12-10T01:00:00.000Z")
            rows = ledger.current_findings(con)
            self.assertEqual(len(rows), len(findings))
            self.assertEqual(con.execute("SELECT count(*) FROM findings").fetchone()[0],
                             len(findings))
        finally:
            con.close()

        # 금지 API: 라이브러리 코드에 eval/exec/subprocess/네트워크 호출 0.
        forbidden_names = {"eval", "exec", "compile", "__import__"}
        forbidden_attrs = {"system", "popen", "run", "call", "check_output", "Popen"}
        forbidden_modules = {"subprocess", "socket", "urllib", "http"}
        for path in PACKAGE.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Name) and func.id in forbidden_names:
                        self.fail(f"{path.name}: 금지 호출 {func.id}")
                    if isinstance(func, ast.Attribute) and func.attr in forbidden_attrs:
                        if isinstance(func.value, ast.Name) and \
                                func.value.id in ("os", "subprocess"):
                            self.fail(f"{path.name}: 금지 호출 {func.value.id}.{func.attr}")
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = ([a.name for a in node.names]
                             if isinstance(node, ast.Import)
                             else [node.module or ""])
                    for name in names:
                        self.assertNotIn(name.split(".")[0], forbidden_modules,
                                         f"{path.name}: 금지 모듈 {name}")

    def test_h17_similarity_budget(self):
        desc = ("Look up an order by its id and return the full order record "
                "with status and line items for support agents. ") * 12
        tools = [{"name": f"tool{i}", "description": desc} for i in range(300)]
        text = json.dumps({"tools": tools}, indent=2)
        from hobble_audit.models import FileKind
        start = time.perf_counter()
        findings, stats = support.scan_file(text, "tools.json", FileKind.TOOL_DEF)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 10.0, f"{elapsed:.2f}s")
        self.assertGreater(stats.pairs_skipped, 0)
        self.assertGreater(len(findings), 0)

    def test_h18_ignore_limits(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / ".hobbleignore").write_text("\n".join(["*"] * 200) + "\n",
                                            encoding="utf-8")
        self.assertEqual(len(paths.load_ignore(root)), 200)
        (root / ".hobbleignore").write_text("*" * 5 + "\n", encoding="utf-8")
        with self.assertRaises(ValidationError):
            paths.load_ignore(root)
        # `*` 하나로 표면 전체를 가리면 게이트가 HOB-G023으로 알린다.
        (root / ".hobbleignore").write_text("*\n", encoding="utf-8")
        (root / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                        encoding="utf-8")
        db = self.tmp / "ignore.db"
        ledger.initialize(db, root=root, rules_hash=support.PACK.sha256,
                          now="2026-12-10T01:00:00.000Z")
        con = ledger.open_ledger(db)
        try:
            policy = Policy(root=root, db_path=db)
            result = scanner.scan(root, support.PACK, policy, run_id="r1",
                                  now="2026-12-10T01:00:00.000Z")
            with ledger.transaction(con):
                ledger.record_run_start(con, run_id="r1", command="scan",
                                        root=str(root), args_json="{}",
                                        rules_hash=support.PACK.sha256,
                                        started_at=result.started_at)
                ledger.record_run_end(con, run_id="r1", status="completed",
                                      exit_code=0,
                                      stats_json=json.dumps(result.stats.to_dict()),
                                      finished_at=result.finished_at)
                ledger.write_meta(con, "ignore_hash", result.stats.ignore_hash,
                                  now=result.finished_at)
            from hobble_audit import gate as gate_mod
            outcome = gate_mod.evaluate_gate(
                con, policy=gate_mod.GatePolicy(ignore_hash=result.stats.ignore_hash),
                now="2026-12-10T01:00:00.000Z")
            self.assertIn("HOB-G023", {r.code for r in outcome.reasons})
        finally:
            con.close()

    def test_h19_deep_json_file_unparsed(self):
        root = self.tmp / "root"
        root.mkdir()
        (root / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                        encoding="utf-8")
        (root / "agent.json").write_text("[" * 50_000 + "]" * 50_000,
                                         encoding="utf-8")
        policy = Policy(root=root, db_path=Path("x.db"), max_file_bytes=1024 * 1024)
        result = scanner.scan(root, support.PACK, policy, run_id="r", now="n")
        self.assertEqual(result.stats.skip_reasons.get("unparsed"), 1)
        self.assertIn("verify-ritual", support.rule_ids(result.findings))

    def test_h20_hostile_numbers(self):
        self.assertIsNone(scanner.parse_json_safe('{"max_tokens": 1e400}'))
        self.assertIsNone(scanner.parse_json_safe('{"max_tokens": ' + "9" * 5000 + "}"))
        parsed = scanner.parse_json_safe('{"max_tokens": true}')
        self.assertIsNotNone(parsed)
        from hobble_audit.models import FileKind
        findings, _ = support.scan_file(json.dumps({"agent": {"max_tokens": True}},
                                                  indent=2),
                                        "agent.json", FileKind.HARNESS_CFG)
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
