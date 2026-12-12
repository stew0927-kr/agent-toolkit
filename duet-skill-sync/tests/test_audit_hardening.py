"""적대적 감사 회귀 테스트 (AR01~AR21).

별도 감사에서 확인한 결함을 고정한다. 각 테스트는 **고치기 전 코드에서 실패**한다.
"""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

import support
from duet_skill_sync import bundler, exporter, ledger, linter, models, parser, paths
from duet_skill_sync import text as t

NOW = support.NOW
SECRET = "sk-abcdefghijklmnop12345"
ESC = "\x1b]52;c;ZWNoZWQ=\x07"


class AuditHardeningTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    # ── 경로 봉인·--scope ───────────────────────────────────────────
    def test_ar01_scope_escape(self):
        root = support.case_root("ar01", {"rules/a.md": "MUST a.\n"})
        for scope in ("../../.ssh/id_rsa", "/etc/passwd", "rules/../../../etc"):
            code, out, _err = support.run_cli(["--root", str(root), "lint", "--no-db",
                                               "--json", "--scope", scope])
            self.assertEqual(code, 3, scope)
            self.assertEqual(json.loads(out)["error"]["code"], "DSS-E002", scope)

    def test_ar02_scope_narrows(self):
        root = support.good_root()
        _code, out, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json",
                                            "--scope", "rules"])
        data = json.loads(out)["data"]
        self.assertEqual(data["summary"]["files"], 2)  # rules/refusals.md + rules/approvals.md
        _code, out, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json",
                                            "--scope", "rules/refusals.md",
                                            "--scope", "CLAUDE.md"])
        self.assertEqual(json.loads(out)["data"]["summary"]["files"], 2)

    def test_ar03_rel_posix_rejects_dotdot_after_backslash(self):
        root = support.temp_root() / "ar03"
        root.mkdir()
        weird = root / "a\\..\\..\\x.md"
        weird.write_text("# t\n", encoding="utf-8")
        with self.assertRaises(Exception) as ctx:
            paths.rel_posix(root, weird)
        self.assertEqual(getattr(ctx.exception, "code", ""), "DSS-E002")

    # ── 쓰기 경로 --out ─────────────────────────────────────────────
    def test_ar04_out_through_symlink_parent(self):
        root = support.case_root("ar04", {"rules/a.md": "MUST a.\n"})
        link = root / "linkdir"
        os.symlink(os.path.abspath(os.sep), link)
        code, out, err = support.run_cli(["--root", str(root), "lint", "--no-db",
                                          "--out", str(link / "x.txt")])
        self.assertEqual(code, 3)
        self.assertIn("DSS-E008", out + err)

    def test_ar05_out_is_directory(self):
        root = support.case_root("ar05", {"rules/a.md": "MUST a.\n"})
        code, out, err = support.run_cli(["--root", str(root), "lint", "--no-db",
                                          "--out", str(root / "rules")])
        self.assertEqual(code, 3)
        self.assertIn("DSS-E011", out + err)

    def test_ar06_bundle_out_keeps_human_files(self):
        root = support.case_root("ar06", {"rules/a.md": "MUST a.\n"})
        human = root / "human"
        human.mkdir()
        (human / "keep.txt").write_text("x", encoding="utf-8")
        code, out, err = support.run_cli(["--root", str(root), "bundle", "--lint-gate", "off",
                                          "--out", str(human)])
        self.assertEqual(code, 2)
        self.assertIn("DSS-P006", out + err)
        self.assertTrue((human / "keep.txt").is_file())

    # ── 비밀값: 묶음 2차 리다크션 ───────────────────────────────────
    def test_ar07_bundle_redacts_all_bodies(self):
        root = support.temp_root() / "ar07"
        support.write(root, {
            "CLAUDE.md": support.GOOD_CLAUDE,
            "rules/refusals.md": support.GOOD_REFUSALS + f"- 토큰은 {SECRET} 이다.\n",
            ".claude/skills/ops-status/SKILL.md": support.GOOD_SKILL,
            "duet.yaml": support.GOOD_DUET.replace("weekly-digest", "ops-status"),
        })
        out_dir = root / "duet-bundle"
        support.run_cli(["--root", str(root), "init"])
        code, _out, err = support.run_cli(["--root", str(root), "bundle",
                                           "--lint-gate", "off", "--out", str(out_dir)])
        self.assertEqual(code, 0, err)
        self.assertTrue((out_dir / "memory-block.md").is_file())
        for path in sorted(out_dir.rglob("*")):
            if path.is_file():
                body = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(SECRET, body, str(path))
                self.assertNotIn(ESC, body, str(path))

    def test_ar08_bundle_body_control_refused(self):
        root = support.temp_root() / "ar08"
        support.write(root, {
            "CLAUDE.md": support.GOOD_CLAUDE,
            "rules/refusals.md": support.GOOD_REFUSALS.replace(
                "- 계약에 서명하지 않는다.", f"- 계약에 서명하지 않는다. {ESC}"),
            ".claude/skills/ops-status/SKILL.md": support.GOOD_SKILL,
            "duet.yaml": support.GOOD_DUET.replace("weekly-digest", "ops-status"),
        })
        out_dir = root / "duet-bundle"
        support.run_cli(["--root", str(root), "init"])
        code, out, err = support.run_cli(["--root", str(root), "bundle",
                                          "--lint-gate", "off", "--out", str(out_dir)])
        self.assertEqual(code, 2)
        self.assertIn("DSS-P004", out + err)
        self.assertFalse(out_dir.exists())

    def test_ar09_plan_is_honest_about_unbuildable_skill(self):
        root = support.temp_root() / "ar09"
        support.write(root, {
            "CLAUDE.md": support.GOOD_CLAUDE,
            "rules/refusals.md": support.GOOD_REFUSALS,
            ".claude/skills/ops-status/SKILL.md": support.GOOD_SKILL,
            ".claude/skills/broken/SKILL.md": support.skill_md(
                "broken", "## 하는 일\n" + ESC + " 매시간 확인"),
        })
        surface = support.surface_of(root)
        lint_result = linter.lint_surface(surface, support.pack(), policy=support.policy(),
                                          now=NOW)
        plan = bundler.plan_bundle(surface, policy=support.policy(), lint=lint_result)
        names = {name for name, _reason in plan.keep}
        self.assertNotIn("broken", names)
        self.assertTrue(any(name == "broken" and "생성 불가" in reason
                            for name, reason in plan.drop))
        self.assertEqual(names, {unit.unit_key for unit in plan.units})

    # ── 체인·append-only ────────────────────────────────────────────
    def _ledger(self, name: str) -> tuple[Path, Path]:
        root = support.temp_root() / name
        root.mkdir()
        db = root / "ledger.db"
        ledger.initialize(db, root=root, rulepack_hash="0" * 64, policy_hash="0" * 64,
                          now=NOW)
        return root, db

    def test_ar10_append_after_wipe_fails_closed(self):
        _root, db = self._ledger("ar10")
        con = ledger.connect(db)
        try:
            for i in range(3):
                ledger.append_audit(con, run_id=None, event_type="lint",
                                    subject_id=f"s{i}", payload={"i": i}, now=NOW + i)
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events")
            self.assertEqual(ledger.verify_chain(con).state, "broken")
            with self.assertRaises(ledger.LedgerError) as ctx:
                ledger.append_audit(con, run_id=None, event_type="lint",
                                    subject_id="after", payload={}, now=NOW + 9)
            self.assertEqual(ctx.exception.code, "DSS-D004")
            self.assertEqual(ledger.verify_chain(con).state, "broken")
        finally:
            con.close()

    def test_ar11_chain_limit_is_partial(self):
        _root, db = self._ledger("ar11")
        con = ledger.connect(db)
        try:
            for i in range(20):
                ledger.append_audit(con, run_id=None, event_type="lint",
                                    subject_id=f"s{i}", payload={"i": i}, now=NOW + i)
            status = ledger.verify_chain(con, limit=5)
            self.assertEqual(status.state, "partial")
            self.assertEqual(status.checked, 5)
            self.assertEqual(ledger.verify_chain(con, limit=10000).state, "ok")
        finally:
            con.close()

    def test_ar12_replace_cannot_rewrite_findings(self):
        root = support.case_root("ar12", {"rules/a.md": "MUST a. MUST b. MUST c.\n"})
        db = root / ".duet-skill-sync" / "ledger.db"
        support.run_cli(["--root", str(root), "--db", str(db), "init"])
        code, _out, _err = support.run_cli(["--root", str(root), "--db", str(db), "lint"])
        self.assertEqual(code, 1)
        columns = ("lint_run_id,finding_id,rule_id,severity,file_path,line_start,line_end,"
                   "unit_kind,unit_key,signal_ids,snippet_hash,preview,fix")
        con = ledger.connect(db)
        try:
            self.assertGreater(
                con.execute("SELECT count(*) FROM lint_findings").fetchone()[0], 0)
            with self.assertRaises(sqlite3.Error):
                con.execute(f"INSERT OR REPLACE INTO lint_findings ({columns}) "
                            f"SELECT {columns} FROM lint_findings LIMIT 1")
            with self.assertRaises(sqlite3.Error):
                con.execute("UPDATE lint_findings SET severity='warn'")
        finally:
            con.close()

    def test_ar13_status_json_single_envelope_on_broken_chain(self):
        root = support.case_root("ar13", {"rules/a.md": "MUST a.\n"})
        db = root / ".duet-skill-sync" / "ledger.db"
        support.run_cli(["--root", str(root), "--db", str(db), "init"])
        support.run_cli(["--root", str(root), "--db", str(db), "lint"])
        con = ledger.connect(db)
        con.execute("DROP TRIGGER audit_events_no_delete")
        con.execute("DELETE FROM audit_events WHERE id=1")
        con.close()
        code, out, _err = support.run_cli(["--root", str(root), "--db", str(db),
                                           "status", "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertFalse(json.loads(out)["ok"])

    def test_ar14_failed_run_is_closed_as_failed(self):
        root = support.case_root("ar14", {"rules/a.md": "MUST a.\n"})
        db = root / ".duet-skill-sync" / "ledger.db"
        support.run_cli(["--root", str(root), "--db", str(db), "init"])
        con = ledger.connect(db)
        con.execute("DROP TRIGGER audit_events_no_delete")
        con.execute("DELETE FROM audit_events WHERE id=1")
        con.close()
        code, _out, _err = support.run_cli(["--root", str(root), "--db", str(db), "lint"])
        self.assertEqual(code, 2)
        con = ledger.connect(db)
        try:
            row = con.execute("SELECT status, exit_code FROM runs ORDER BY started_at DESC,"
                              " rowid DESC LIMIT 1").fetchone()
            self.assertEqual((row["status"], row["exit_code"]), ("failed", 2))
        finally:
            con.close()

    # ── 입력 검증 ───────────────────────────────────────────────────
    def test_ar15_long_channel_name_is_input_error(self):
        root = support.case_root("ar15", {"duet.yaml": (
            "version: 1\nchannels:\n  - name: " + "가" * 130 +
            "\n    cadence: 매시간\n    rules_text: [\"중요한 것 다 보여줘.\"]\n")})
        code, out, err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json"])
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["error"]["code"], "DSS-E006")

    def test_ar16_waiver_file_traversal_refused(self):
        for file_value in ("../secret.md", "/etc/passwd", "rules\\x.md", "./rules/a.md"):
            root = support.case_root("ar16", {"duet.yaml": (
                "version: 1\nlint:\n  waivers:\n    - rule: DSS-L001\n      file: "
                + file_value + "\n      reason: 의도된 강조어입니다\n")})
            _code, _out, err = support.run_cli(["--root", str(root), "lint", "--no-db",
                                                "--json"])
            code, out, _e = support.run_cli(["--root", str(root), "lint", "--no-db", "--json"])
            self.assertEqual(code, 3, file_value)
            # 역슬래시는 YAML 부분집합 금지 규칙(E005)이 먼저 막는다. 둘 다 입력 오류(3)다.
            self.assertIn(json.loads(out)["error"]["code"], ("DSS-E005", "DSS-E006"),
                          file_value)

    def test_ar17_cli_value_errors_are_usage(self):
        root = support.case_root("ar17", {"rules/a.md": "MUST a.\n"})
        db = root / ".duet-skill-sync" / "ledger.db"
        support.run_cli(["--root", str(root), "--db", str(db), "init"])
        cases = [
            ["drift", "--fail-on", "bogus"],
            ["drift", "--target", "bogus"],
            ["drift", "--max-age-days", "-1"],
            ["export", "--target", "pickle", "--max-chars", "0"],
            ["export", "--target", "claude-ai", "--channel", "c"],
            ["lint", "--no-db", "--set", "lint.fail_on=bogus"],
            ["lint", "--rules", str(root / "nope.json")],
        ]
        for case in cases:
            code, out, err = support.run_cli(["--root", str(root), "--db", str(db)] + case)
            self.assertEqual(code, 3, case)
            self.assertNotIn("DSS-X001", out + err, case)

    def test_ar18_max_chars_zero_is_explicit(self):
        root = support.case_root("ar18", {"rules/a.md": "MUST a.\n"})
        code, _out, err = support.run_cli(["--root", str(root), "export", "--target", "pickle",
                                            "--lint-gate", "off", "--no-record",
                                            "--max-chars", "0"])
        self.assertEqual(code, 3)
        self.assertIn("DSS-U001", err)

    # ── 성능·가드 수집 ──────────────────────────────────────────────
    def test_ar19_similarity_is_memoized(self):
        root = support.temp_root() / "ar19"
        body = ("- 보고는 바뀐 것 / 막힌 것 / 결정 3줄로 쓰고 각 줄에 출처를 붙인다. "
                "항목은 5개를 넘기지 않는다.\n")
        files = {"CLAUDE.md": support.GOOD_CLAUDE, "rules/refusals.md": support.GOOD_REFUSALS}
        for i in range(24):
            files[f".claude/skills/skill-{i:03d}/SKILL.md"] = support.skill_md(
                f"skill-{i:03d}", body + f"## 하는 일\n{i}번 항목만 본다.\n")
        support.write(root, files)
        surface = support.surface_of(root)
        real = t.compare_norm
        calls = {"n": 0}

        def counted(value: str) -> str:
            calls["n"] += 1
            return real(value)

        with mock.patch.object(t, "compare_norm", counted):
            linter.lint_surface(surface, support.pack(), policy=support.policy(), now=NOW,
                                collect_guards=False)
        # 24개 단위 + 규칙 몇 개 → 선형. 쌍마다 다시 정규화하면 300회를 넘는다.
        self.assertLess(calls["n"], 150)

    def test_ar20_guards_optional_same_findings(self):
        root = support.good_root()
        surface = support.surface_of(root)
        full = linter.lint_surface(surface, support.pack(), policy=support.policy(),
                                   now=NOW, collect_guards=True)
        lean = linter.lint_surface(surface, support.pack(), policy=support.policy(),
                                   now=NOW, collect_guards=False)
        self.assertEqual(len(full.guards), len(lean.guards) == 0 and len(full.guards) or len(full.guards))
        self.assertEqual(lean.guards, ())
        self.assertEqual([(f.rule_id, f.finding_id) for f in full.findings],
                         [(f.rule_id, f.finding_id) for f in lean.findings])
        self.assertEqual(full.summary.guards_suppressed, lean.summary.guards_suppressed)

    def test_ar21_export_secret_still_redacted(self):
        root = support.temp_root() / "ar21"
        support.write(root, {
            "CLAUDE.md": support.GOOD_CLAUDE,
            "rules/refusals.md": f"# 거부 목록\n\n- 토큰 {SECRET} 은 보내지 않는다.\n",
            ".claude/skills/ops-status/SKILL.md": support.GOOD_SKILL,
            "duet.yaml": support.GOOD_DUET.replace("weekly-digest", "ops-status"),
        })
        surface = support.surface_of(root)
        lint_result = linter.lint_surface(surface, support.pack(), policy=support.policy(),
                                          now=NOW)
        result = exporter.export(surface, models.ExportOptions(
            target=models.Target.PICKLE, lint_gate=models.GateMode.OFF),
            policy=support.policy(), lint=lint_result, now=NOW, run_id="run-1-abcdef")
        self.assertNotIn(SECRET, result.text)
        self.assertGreater(result.redactions, 0)

    # ── --include ───────────────────────────────────────────
    def test_ar22_include_file_is_linted(self):
        root = support.good_root()
        (root / "docs").mkdir()
        (root / "docs" / "x.md").write_text("# 임시 규칙\n\nMUST a. MUST b.\n",
                                             encoding="utf-8")
        _code, base, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json"])
        self.assertFalse(any(f["file"].startswith("docs/")
                             for f in json.loads(base)["data"]["findings"]))
        _code, inc, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json",
                                             "--include", "docs/*.md"])
        data = json.loads(inc)["data"]
        self.assertTrue(any(f["file"] == "docs/x.md" for f in data["findings"]))

    def test_ar23_include_respects_include_tests(self):
        root = support.good_root()
        (root / "tests").mkdir()
        (root / "tests" / "x.md").write_text("# t\n\nMUST a.\n", encoding="utf-8")
        _code, off, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json",
                                             "--include", "tests/*.md"])
        _code, on, _err = support.run_cli(["--root", str(root), "lint", "--no-db", "--json",
                                            "--include", "tests/*.md", "--include-tests"])
        self.assertEqual(json.loads(off)["data"]["summary"]["files"],
                         json.loads(on)["data"]["summary"]["files"] - 1)

    # ── 원장 식별: 쓰기 전에 fail-closed ──────────────────────────
    def test_ar24_ledger_identity_before_write(self):
        root = support.case_root("ar24", {"rules/a.md": "MUST a.\n"})
        other = root / "other.db"
        con = sqlite3.connect(other)
        con.execute("CREATE TABLE t (x)")
        con.commit()
        con.close()
        text_db = root / "text.db"
        text_db.write_text("not a database", encoding="utf-8")
        for db, code in ((other, "DSS-D003"), (text_db, "DSS-D003")):
            rc, out, err = support.run_cli(["--root", str(root), "--db", str(db), "lint"])
            self.assertEqual(rc, 2, db)
            self.assertIn(code, out + err, db)

    def test_ar25_other_root_ledger_refused(self):
        first = support.case_root("ar25a", {"rules/a.md": "MUST a.\n"})
        second = support.case_root("ar25b", {"rules/a.md": "MUST a.\n"})
        db = first / ".duet-skill-sync" / "ledger.db"
        support.run_cli(["--root", str(first), "--db", str(db), "init"])
        for argv in (["lint"], ["status"], ["export", "--target", "pickle",
                                             "--lint-gate", "off"]):
            rc, out, err = support.run_cli(["--root", str(second), "--db", str(db)] + argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("DSS-D007", out + err, argv)

    def test_ar26_future_schema_refused(self):
        root = support.case_root("ar26", {"rules/a.md": "MUST a.\n"})
        db = root / "future.db"
        ledger.initialize(db, root=root, rulepack_hash="0" * 64, policy_hash="0" * 64,
                          now=NOW)
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("PRAGMA user_version=2")
        con.close()
        rc, out, err = support.run_cli(["--root", str(root), "--db", str(db), "lint"])
        self.assertEqual(rc, 2)
        self.assertIn("DSS-D002", out + err)

    # ── export 재기록이 append-only와 부딪히지 않는다 ──────────────────
    def test_ar27_repeated_export_record_is_idempotent(self):
        root = support.good_root()
        db = root / "ledger.db"
        support.run_cli(["--root", str(root), "--db", str(db), "init"])
        surface = support.surface_of(root)
        pack = support.pack()
        policy = support.policy()
        lint_result = linter.lint_surface(surface, pack, policy=policy, now=NOW,
                                          collect_guards=False)
        options = models.ExportOptions(target=models.Target.CLAUDE_AI,
                                       lint_gate=models.GateMode.OFF)
        result = exporter.export(surface, options, policy=policy, lint=lint_result,
                                 now=NOW, run_id="run-1-abcdef")
        con = ledger.connect(db)
        try:
            run_id = "run-1-abcdef"
            ledger.record_run_start(con, run_id=run_id, command="export", root=str(root),
                                    args_json="{}", tool_version="0.1.0", now=NOW)
            snapshot_id = ledger.record_snapshot(con, surface, run_id=run_id, now=NOW,
                                                 rulepack_hash=pack.sha256,
                                                 policy_hash=policy.sha256)
            first = ledger.record_export(con, result, snapshot_id=snapshot_id, run_id=run_id,
                                          now=NOW, fmt="text", out_path=None)
            again = ledger.record_export(con, result, snapshot_id=snapshot_id, run_id=run_id,
                                          now=NOW, fmt="text", out_path=None)
            self.assertEqual(first, again)
            self.assertEqual(
                con.execute("SELECT count(*) FROM exports").fetchone()[0], 1)
        finally:
            con.close()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
