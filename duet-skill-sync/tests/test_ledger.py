"""ledger.py — DDL·식별·트리거·체인·델타 (§15.11 LD01~LD22)."""
from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path

import support
from duet_skill_sync import bundler, exporter, ledger, linter, models, parser
from duet_skill_sync.errors import DssError
from duet_skill_sync.models import (DriftEntry, DriftState, ExportOptions, GateMode,
                                    Target, UnitKind)

NOW = support.NOW


class LedgerTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def setUp(self):
        self.base = support.temp_root()
        self.root = support.good_root(self.base)
        self.db = self.base / "ledger.db"
        self.pol = support.policy()
        self.pack = support.pack()
        self.surface = parser.parse_surface(self.root, policy=self.pol)
        self.lint = linter.lint_surface(self.surface, self.pack, policy=self.pol, now=NOW)

    def _init(self):
        return ledger.initialize(self.db, root=self.root, rulepack_hash=self.pack.sha256,
                                 policy_hash=self.pol.sha256, now=NOW)

    def _record_snapshot(self, con, run_id="run-1765580400-aaaaaaaaaaaa"):
        ledger.record_run_start(con, run_id=run_id, command="lint", root=str(self.root),
                                args_json="{}", tool_version=models.TOOL_VERSION, now=NOW)
        sid = ledger.record_snapshot(con, self.surface, run_id=run_id, now=NOW,
                                     rulepack_hash=self.pack.sha256,
                                     policy_hash=self.pol.sha256)
        ledger.upsert_sources(con, self.surface, snapshot_id=sid, now=NOW)
        return sid

    def test_ld01_create(self):
        result = self._init()
        self.assertTrue(result.created)
        self.assertTrue(self.db.is_file())
        self.assertEqual(result.schema_version, 1)

    def test_ld02_idempotent(self):
        self._init()
        again = self._init()
        self.assertFalse(again.created)
        con = ledger.connect(self.db)
        try:
            self.assertEqual(ledger.row_counts(con)["runs"], 0)
            self.assertEqual(ledger.verify_chain(con).state, "ok")
        finally:
            con.close()

    def test_ld03_root_mismatch(self):
        self._init()
        other = support.good_root(support.temp_root())
        with self.assertRaises(DssError) as ctx:
            ledger.initialize(self.db, root=other, rulepack_hash=self.pack.sha256,
                              policy_hash=self.pol.sha256, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-D007")

    def test_ld04_future(self):
        self._init()
        con = sqlite3.connect(str(self.db))
        try:
            con.execute("PRAGMA user_version=99")
            con.commit()
        finally:
            con.close()
        con = ledger.connect(self.db)
        try:
            self.assertEqual(ledger.check_identity(con).state, "future")
        finally:
            con.close()
        with self.assertRaises(DssError) as ctx:
            ledger.initialize(self.db, root=self.root, rulepack_hash=self.pack.sha256,
                              policy_hash=self.pol.sha256, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-D002")

    def test_ld05_not_ours(self):
        con = sqlite3.connect(str(self.db))
        try:
            con.execute("CREATE TABLE other (x INTEGER)")
            con.commit()
        finally:
            con.close()
        con = ledger.connect(self.db)
        try:
            self.assertEqual(ledger.check_identity(con).state, "not_ours")
        finally:
            con.close()
        with self.assertRaises(DssError) as ctx:
            ledger.initialize(self.db, root=self.root, rulepack_hash=self.pack.sha256,
                              policy_hash=self.pol.sha256, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-D003")

    def test_ld06_corrupt(self):
        self._init()
        con = sqlite3.connect(str(self.db))
        try:
            con.execute("DROP TABLE waivers")
            con.commit()
        finally:
            con.close()
        con = ledger.connect(self.db)
        try:
            self.assertEqual(ledger.check_identity(con).state, "corrupt")
        finally:
            con.close()
        with self.assertRaises(DssError) as ctx:
            ledger.initialize(self.db, root=self.root, rulepack_hash=self.pack.sha256,
                              policy_hash=self.pol.sha256, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-D008")

    def test_ld07_wal(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            self.assertEqual(str(ledger._pragma(con, "journal_mode")).lower(), "wal")
        finally:
            con.close()

    def test_ld08_synchronous(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            con.execute("PRAGMA synchronous=FULL")
            self.assertEqual(int(ledger._pragma(con, "synchronous")), 2)
        finally:
            con.close()

    def test_ld09_fk(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute(
                    "INSERT INTO snapshots (snapshot_id, root, root_id, tree_hash,"
                    " source_count, bytes_total, rulepack_hash, policy_hash, tool_version,"
                    " created_at, partial, skipped_json, run_id)"
                    " VALUES ('snp-0000000000000000','r','0'*16,'0'*64,0,0,'0'*64,'0'*64,"
                    "'v',0,0,'[]','run-missing-000000')")
        finally:
            con.close()

    def test_ld10_source_upsert(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid = self._record_snapshot(con)
            counts = ledger.row_counts(con)
            self.assertEqual(counts["sources"], len(self.surface.sources))
            stats = ledger.upsert_sources(con, self.surface, snapshot_id=sid, now=NOW)
            self.assertEqual(stats.fresh, 0)
            skill = self.root / ".claude/skills/ops-status/SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + "\n추가.\n",
                             encoding="utf-8", newline="\n")
            surf2 = parser.parse_surface(self.root, policy=self.pol)
            stats2 = ledger.upsert_sources(con, surf2, snapshot_id=sid, now=NOW + 1)
            self.assertGreaterEqual(stats2.updated, 1)
            (self.root / "rules" / "approvals.md").unlink()
            surf3 = parser.parse_surface(self.root, policy=self.pol)
            stats3 = ledger.upsert_sources(con, surf3, snapshot_id=sid, now=NOW + 2)
            self.assertGreaterEqual(stats3.deleted, 1)
        finally:
            con.close()

    def test_ld11_snapshot_reuse(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid1 = self._record_snapshot(con, "run-1765580400-aaaaaaaaaaaa")
            sid2 = ledger.record_snapshot(con, self.surface,
                                          run_id="run-1765580400-bbbbbbbbbbbb", now=NOW,
                                          rulepack_hash=self.pack.sha256,
                                          policy_hash=self.pol.sha256)
            self.assertEqual(sid1, sid2)
            self.assertEqual(ledger.row_counts(con)["snapshots"], 1)
        finally:
            con.close()

    def test_ld12_findings_transaction(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid = self._record_snapshot(con)
            lr = ledger.record_lint(con, self.lint, snapshot_id=sid,
                                    run_id="run-1765580400-aaaaaaaaaaaa", now=NOW)
            self.assertTrue(lr.startswith("lr-"))
            self.assertEqual(ledger.row_counts(con)["lint_findings"],
                             len(self.lint.findings))
        finally:
            con.close()

    def test_ld13_blocked_export(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid = self._record_snapshot(con)
            options = ExportOptions(target=Target.CLAUDE_AI, lint_gate=GateMode.ERROR)
            blocked = exporter.export(self.surface, options, policy=self.pol,
                                      lint=models.LintResult(
                                          snapshot_id=sid, root_id=self.surface.root_id,
                                          findings=(), summary=models.LintSummary(
                                              1, 0, 0, 0, 0, 1, 1, 1, False, ()),
                                          rulepack_hash=self.pack.sha256,
                                          policy_hash=self.pol.sha256, guards=(),
                                          partial=False, exit_code=2),
                                      now=NOW, run_id="run-1765580400-aaaaaaaaaaaa")
            self.assertTrue(blocked.blocked)
            ledger.record_export(con, blocked, snapshot_id=sid,
                                 run_id="run-1765580400-aaaaaaaaaaaa", now=NOW,
                                 fmt="text", out_path=None)
            self.assertEqual(ledger.row_counts(con)["exports"], 1)
            self.assertEqual(ledger.row_counts(con)["export_units"], 0)
        finally:
            con.close()

    def test_ld14_tracked_latest(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid = self._record_snapshot(con)
            for i in range(2):
                run_id = f"run-1765580400-aaaaaaaaaa{i:02d}"
                ledger.record_run_start(con, run_id=run_id, command="export",
                                        root=str(self.root), args_json="{}",
                                        tool_version=models.TOOL_VERSION, now=NOW)
                result = exporter.export(self.surface,
                                         ExportOptions(target=Target.CLAUDE_AI,
                                                       lint_gate=GateMode.OFF,
                                                       no_timestamp=True),
                                         policy=self.pol, lint=self.lint, now=NOW,
                                         run_id=run_id)
                ledger.record_export(con, result, snapshot_id=sid, run_id=run_id,
                                     now=NOW + i, fmt="text", out_path=None)
            tracked = ledger.tracked_units(con, targets=[Target.CLAUDE_AI])
            self.assertEqual(len(tracked), len(self.surface.skills))
            self.assertEqual(len({(t.unit_kind, t.unit_key) for t in tracked}), len(tracked))
        finally:
            con.close()

    def test_ld15_prev_event(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            entry = DriftEntry(unit_kind=UnitKind.SKILL, unit_key="ops-status",
                               target=Target.CLAUDE_AI, state=DriftState.CHANGED,
                               source_rel_path=".claude/skills/ops-status/SKILL.md",
                               tracked_sha256="a" * 64, current_sha256="b" * 64,
                               tracked_export_sha256="c" * 64, last_export_at=NOW,
                               age_days=0, detail={})
            first = ledger.append_drift(con, entry, now=NOW)
            second = ledger.append_drift(con, entry, now=NOW + 1)
            row = con.execute("SELECT prev_event_id FROM drift_events WHERE event_id=?",
                              (second,)).fetchone()
            self.assertEqual(row[0], first)
        finally:
            con.close()

    def test_ld16_canonical_json(self):
        a = ledger.canonical_json({"b": 1, "a": [1, 2]})
        b = ledger.canonical_json({"a": [1, 2], "b": 1})
        self.assertEqual(a, b)
        self.assertEqual(json.loads(a), {"a": [1, 2], "b": 1})
        self.assertNotIn(" ", a)

    def test_ld17_chain_append(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            before = int(ledger.read_meta(con, "chain_count"))
            digest = ledger.append_audit(con, run_id=None, event_type="lint",
                                         subject_id="x", payload={"a": 1}, now=NOW)
            self.assertEqual(int(ledger.read_meta(con, "chain_count")), before + 1)
            self.assertEqual(ledger.read_meta(con, "chain_head"), digest)
            self.assertEqual(ledger.verify_chain(con).state, "ok")
        finally:
            con.close()

    def test_ld18_tamper(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            ledger.append_audit(con, run_id=None, event_type="lint", subject_id="x",
                                payload={"a": 1}, now=NOW)
            con.execute("DROP TRIGGER audit_events_no_update")
            con.execute("UPDATE audit_events SET payload_json='{\"a\":2}' WHERE id=2")
            con.execute("UPDATE schema_meta SET value=value WHERE key='chain_head'")
            status = ledger.verify_chain(con)
            self.assertEqual(status.state, "broken")
        finally:
            con.close()

    def test_ld19_triggers(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            names = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
            self.assertEqual(len(names), 10)
            # 각 표에 행을 만든 뒤 UPDATE/DELETE 가 ABORT 되는지 본다.
            self._record_snapshot(con)
            warn_root = support.case_root("ld19", {
                "rules/warn.md": "# 범위\n내 메일 확인해.\n",
                "CLAUDE.md": support.BASE_CLAUDE,
                "rules/refusals.md": support.BASE_REFUSALS}, False)
            warn_surface = parser.parse_surface(warn_root, policy=self.pol)
            warn_result = linter.lint_surface(warn_surface, self.pack, policy=self.pol,
                                              now=NOW)
            self.assertTrue(warn_result.findings)
            warning_lint = models.LintResult(
                snapshot_id=self.lint.snapshot_id, root_id=self.surface.root_id,
                findings=warn_result.findings,
                summary=models.LintSummary(0, 1, 0, 0, 0, 1, 1, 1, False, ()),
                rulepack_hash=self.pack.sha256, policy_hash=self.pol.sha256, guards=(),
                partial=False, exit_code=1)
            waiver = models.Waiver(rule_id="DSS-L005", file_path="rules/a.md",
                                   reason="의도된 범위 표현이다", expires_at=None,
                                   waiver_id="wv-" + "a" * 16)
            ledger.record_lint(con, warning_lint, snapshot_id=self.lint.snapshot_id,
                               run_id="run-1765580400-aaaaaaaaaaaa", now=NOW,
                               waivers=[waiver])
            result = exporter.export(self.surface,
                                     ExportOptions(target=Target.CLAUDE_AI,
                                                   lint_gate=GateMode.OFF, no_timestamp=True),
                                     policy=self.pol, lint=self.lint, now=NOW,
                                     run_id="run-1765580400-aaaaaaaaaaaa")
            ledger.record_export(con, result, snapshot_id=self.lint.snapshot_id,
                                 run_id="run-1765580400-aaaaaaaaaaaa", now=NOW,
                                 fmt="text", out_path=None)
            ledger.append_drift(con, DriftEntry(
                unit_kind=UnitKind.SKILL, unit_key="ops-status", target=Target.CLAUDE_AI,
                state=DriftState.TRACKED, source_rel_path=None, tracked_sha256=None,
                current_sha256=None, tracked_export_sha256=None, last_export_at=None,
                age_days=None), now=NOW)
            columns = {"audit_events": "subject_id", "waivers": "reason",
                       "drift_events": "state", "lint_findings": "severity",
                       "exports": "chars"}
            for table, column in columns.items():
                count = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                self.assertGreater(count, 0, table)
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(f"UPDATE {table} SET {column}={column}")
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute(f"DELETE FROM {table}")
        finally:
            con.close()

    def test_ld20_finding_delta(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            sid = self._record_snapshot(con)
            first = linter.lint_surface(self.surface, self.pack, policy=self.pol, now=NOW)
            ledger.record_lint(con, first, snapshot_id=sid,
                               run_id="run-1765580400-aaaaaaaaaaaa", now=NOW)
            support.write(self.root, {"rules/new.md": "# 주기\n매시간 확인한다.\n"})
            surf2 = parser.parse_surface(self.root, policy=self.pol)
            second = linter.lint_surface(surf2, self.pack, policy=self.pol, now=NOW + 1)
            ledger.record_lint(con, second, snapshot_id=sid,
                               run_id="run-1765580400-aaaaaaaaaaaa", now=NOW + 1)
            delta = ledger.finding_delta(con)
            self.assertGreaterEqual(delta["new"], 1)
            self.assertEqual(set(delta), {"new", "resolved", "persisting"})
        finally:
            con.close()

    def test_ld21_chain_count_head(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            for i in range(3):
                ledger.append_audit(con, run_id=None, event_type="lint", subject_id="x",
                                    payload={"i": i}, now=NOW + i)
            self.assertEqual(ledger.verify_chain(con).state, "ok")
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events WHERE id=1")
            self.assertEqual(ledger.verify_chain(con).state, "broken")
            ledger.write_meta(con, "chain_count", "3", now=NOW)
            self.assertEqual(ledger.verify_chain(con).state, "broken")
            con.execute("DELETE FROM audit_events")
            ledger.write_meta(con, "chain_count", "0", now=NOW)
            self.assertEqual(ledger.verify_chain(con).state, "broken")
        finally:
            con.close()

    def test_ld22_same_now_twice(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            for i in range(2):
                run_id = f"run-1765580400-aaaaaaaaaa{i:02d}"
                ledger.record_run_start(con, run_id=run_id, command="lint",
                                        root=str(self.root), args_json="{}",
                                        tool_version=models.TOOL_VERSION, now=NOW)
                sid = ledger.record_snapshot(con, self.surface, run_id=run_id, now=NOW,
                                             rulepack_hash=self.pack.sha256,
                                             policy_hash=self.pol.sha256)
                ledger.record_lint(con, self.lint, snapshot_id=sid, run_id=run_id,
                                   now=NOW)
                result = exporter.export(self.surface,
                                         ExportOptions(target=Target.CLAUDE_AI,
                                                       lint_gate=GateMode.OFF,
                                                       no_timestamp=True),
                                         policy=self.pol, lint=self.lint, now=NOW,
                                         run_id=run_id)
                ledger.record_export(con, result, snapshot_id=sid, run_id=run_id,
                                     now=NOW, fmt="text", out_path=None)
                plan = bundler.plan_bundle(self.surface, policy=self.pol, lint=self.lint)
                bundled = bundler.build_bundle(self.surface, self.base / "bundle",
                                               plan=plan, lint=self.lint, policy=self.pol,
                                               dry_run=True, now=NOW)
                ledger.record_bundle(con, bundled, snapshot_id=sid, run_id=run_id,
                                     now=NOW)
            counts = ledger.row_counts(con)
            self.assertEqual(counts["lint_runs"], 2)
            self.assertEqual(counts["exports"], 2)
            self.assertEqual(counts["snapshots"], 1)
            self.assertEqual(counts["bundles"], 1)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
