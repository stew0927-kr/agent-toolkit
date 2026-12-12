"""drift.py — 5상태·exit·해시·의존 금지 (§15.10 DR01~DR19)."""
from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

import support
from duet_skill_sync import drift, exporter, ledger, models, parser
from duet_skill_sync.errors import DssError
from duet_skill_sync.models import (DriftState, ExportOptions, GateMode, Target,
                                    TrackedUnit, UnitHash, UnitKind)

NOW = support.NOW
DAY = 86400


def tracked(kind=UnitKind.SKILL, key="ops-status", target=Target.CLAUDE_AI,
            sha="a" * 64, at=NOW, export_sha="b" * 64) -> TrackedUnit:
    return TrackedUnit(unit_kind=kind, unit_key=key, target=target,
                       source_rel_path=".claude/skills/ops-status/SKILL.md",
                       sources_hash=sha, export_sha256=export_sha,
                       last_export_at=at, export_id="exp-" + "0" * 16)


def current(kind=UnitKind.SKILL, key="ops-status", target=Target.CLAUDE_AI,
            sha="a" * 64) -> UnitHash:
    return UnitHash(unit_kind=kind, unit_key=key, target=target,
                    source_rel_path=".claude/skills/ops-status/SKILL.md",
                    sources_hash=sha, export_sha256="c" * 64, chars=10, lines=1)


class DriftTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def _export_tree(self, name: str):
        """good 트리에 원장 + export를 만든다."""
        base = support.temp_root()
        root = support.good_root(base)
        support.write(root, {".claude/skills/solo-one/SKILL.md":
                             support.skill_md("solo-one", "## 하는 일\n- 정리한다.\n")})
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        db = base / "ledger.db"
        ledger.initialize(db, root=root, rulepack_hash=support.pack().sha256,
                          policy_hash=support.policy().sha256, now=NOW)
        con = ledger.connect(db)
        run_id = "run-1765580400-drift0000001"
        ledger.record_run_start(con, run_id=run_id, command="export", root=str(root),
                                args_json="{}", tool_version=models.TOOL_VERSION, now=NOW)
        sid = ledger.record_snapshot(con, surf, run_id=run_id, now=NOW,
                                     rulepack_hash=support.pack().sha256,
                                     policy_hash=support.policy().sha256)
        ledger.upsert_sources(con, surf, snapshot_id=sid, now=NOW)
        opts = ExportOptions(target=Target.CLAUDE_AI, lint_gate=GateMode.OFF)
        result = exporter.export(surf, opts, policy=support.policy(), lint=lint, now=NOW,
                                 run_id=run_id)
        ledger.record_export(con, result, snapshot_id=sid, run_id=run_id, now=NOW,
                             fmt="text", out_path=None)
        return root, con, db

    def test_dr01_tracked(self):
        self.assertIs(drift.state_for(tracked=tracked(), current=current(), now=NOW,
                                      max_age_days=30), DriftState.TRACKED)

    def test_dr02_changed(self):
        self.assertIs(drift.state_for(tracked=tracked(), current=current(sha="d" * 64),
                                      now=NOW, max_age_days=30), DriftState.CHANGED)

    def test_dr03_stale(self):
        self.assertIs(drift.state_for(tracked=tracked(at=NOW - 40 * DAY), current=current(),
                                      now=NOW, max_age_days=30), DriftState.STALE)

    def test_dr04_orphaned(self):
        self.assertIs(drift.state_for(tracked=tracked(), current=None, now=NOW,
                                      max_age_days=30), DriftState.ORPHANED)

    def test_dr05_untracked(self):
        self.assertIs(drift.state_for(tracked=None, current=current(), now=NOW,
                                      max_age_days=30), DriftState.UNTRACKED)

    def test_dr06_changed_beats_stale(self):
        state = drift.state_for(tracked=tracked(at=NOW - 90 * DAY),
                                current=current(sha="e" * 64), now=NOW, max_age_days=30)
        self.assertIs(state, DriftState.CHANGED)

    def test_dr07_exit_changed(self):
        self.assertEqual(drift.exit_for_drift({"changed": 1},
                                              fail_on=(DriftState.CHANGED,)), 1)
        self.assertEqual(drift.exit_for_drift({"tracked": 3},
                                              fail_on=(DriftState.CHANGED,)), 0)

    def test_dr08_allow_drift(self):
        root, con, _db = self._export_tree("dr08")
        try:
            skill = root / ".claude/skills/ops-status/SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + "\n추가.\n",
                             encoding="utf-8", newline="\n")
            code, payload = support.run_cli_json([
                "--root", str(root), "--db", str(_db), "--now", str(NOW), "drift",
                "--allow-drift"])
            self.assertEqual(code, 0)
            self.assertEqual(payload["data"]["counts"]["changed"], 1)
        finally:
            con.close()

    def test_dr09_fail_on_orphaned(self):
        root, con, db = self._export_tree("dr09")
        try:
            (root / ".claude/skills/solo-one" / "SKILL.md").unlink()
            code, payload = support.run_cli_json([
                "--root", str(root), "--db", str(db), "--now", str(NOW), "drift",
                "--fail-on", "orphaned", "--no-record"])
            self.assertEqual(code, 1)
            self.assertGreaterEqual(payload["data"]["counts"]["orphaned"], 1)
        finally:
            con.close()

    def test_dr10_sort(self):
        entries = [
            models.DriftEntry(UnitKind.SKILL, "b", Target.CLAUDE_AI, DriftState.TRACKED,
                              None, None, None, None, None, None),
            models.DriftEntry(UnitKind.SKILL, "a", Target.CLAUDE_AI, DriftState.CHANGED,
                              None, None, None, None, None, None),
            models.DriftEntry(UnitKind.CHANNEL, "c", Target.CLAUDE_AI, DriftState.ORPHANED,
                              None, None, None, None, None, None),
        ]
        ordered = drift.sort_entries(entries)
        self.assertEqual([(str(e.state), e.unit_key) for e in ordered],
                         [("changed", "a"), ("orphaned", "c"), ("tracked", "b")])

    def test_dr11_two_sources(self):
        surf = support.surface_of(support.good_root())
        pairs = drift.contributing_sources(surf, UnitKind.CHANNEL, "관제", Target.DUET_CHANNEL)
        self.assertIn("duet.yaml", [rel for rel, _sha in pairs])
        self.assertGreaterEqual(len(pairs), 2)

    def test_dr12_skill_sha_change(self):
        base = support.temp_root()
        root = support.good_root(base)
        support.write(root, {".claude/skills/solo-one/SKILL.md":
                             support.skill_md("solo-one", "## 하는 일\n- 정리한다.\n")})
        surf = parser.parse_surface(root, policy=support.policy())
        before = {(u.unit_kind, u.unit_key): u.sources_hash for u in
                  drift.unit_hashes(surf, targets=[Target.CLAUDE_AI], policy=support.policy())}
        skill = root / ".claude/skills/ops-status/SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "\n추가 문장.\n",
                         encoding="utf-8", newline="\n")
        surf2 = parser.parse_surface(root, policy=support.policy())
        after = {(u.unit_kind, u.unit_key): u.sources_hash for u in
                 drift.unit_hashes(surf2, targets=[Target.CLAUDE_AI], policy=support.policy())}
        self.assertNotEqual(before[(UnitKind.SKILL, "ops-status")],
                            after[(UnitKind.SKILL, "ops-status")])

    def test_dr13_duet_change(self):
        base = support.temp_root()
        root = support.good_root(base)
        support.write(root, {".claude/skills/solo-one/SKILL.md":
                             support.skill_md("solo-one", "## 하는 일\n- 정리한다.\n")})
        surf = parser.parse_surface(root, policy=support.policy())
        before = [u for u in drift.unit_hashes(surf, targets=[Target.DUET_CHANNEL],
                                               policy=support.policy())][0]
        duet = root / "duet.yaml"
        duet.write_text(duet.read_text(encoding="utf-8") + "\n", encoding="utf-8", newline="\n")
        (root / "duet.yaml").write_text(
            duet.read_text(encoding="utf-8").replace("daily 08:00", "daily 09:00"),
            encoding="utf-8", newline="\n")
        surf2 = parser.parse_surface(root, policy=support.policy())
        after = [u for u in drift.unit_hashes(surf2, targets=[Target.DUET_CHANNEL],
                                              policy=support.policy())][0]
        self.assertNotEqual(before.sources_hash, after.sources_hash)

    def test_dr14_skill_deleted(self):
        root, con, db = self._export_tree("dr14")
        try:
            (root / ".claude/skills/solo-one" / "SKILL.md").unlink()
            surf = parser.parse_surface(root, policy=support.policy())
            result = drift.evaluate_drift(surf, ledger.tracked_units(
                con, targets=[Target.CLAUDE_AI]), now=NOW, policy=support.policy(),
                targets=[Target.CLAUDE_AI])
            states = {e.unit_key: str(e.state) for e in result.entries}
            self.assertEqual(states["solo-one"], "orphaned")
        finally:
            con.close()

    def test_dr15_new_skill(self):
        root, con, db = self._export_tree("dr15")
        try:
            support.write(root, {".claude/skills/new-one/SKILL.md":
                                 support.skill_md("new-one", "## 하는 일\n- 정리한다.\n")})
            surf = parser.parse_surface(root, policy=support.policy())
            result = drift.evaluate_drift(surf, ledger.tracked_units(
                con, targets=[Target.CLAUDE_AI]), now=NOW, policy=support.policy(),
                targets=[Target.CLAUDE_AI])
            states = {e.unit_key: str(e.state) for e in result.entries}
            self.assertEqual(states["new-one"], "untracked")
        finally:
            con.close()

    def test_dr16_no_record(self):
        root, con, db = self._export_tree("dr16")
        try:
            before = ledger.row_counts(con)["drift_events"]
            support.run_cli_json(["--root", str(root), "--db", str(db), "--now", str(NOW),
                                  "drift", "--no-record"])
            after = ledger.row_counts(con)["drift_events"]
            self.assertEqual(before, after)
        finally:
            con.close()

    def test_dr17_no_ledger_d001(self):
        root = support.good_root()
        code, payload = support.run_cli_json(["--root", str(root), "--db",
                                              str(root / "missing" / "ledger.db"),
                                              "--now", str(NOW), "drift"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "DSS-D001")

    def test_dr18_no_exporter_import(self):
        path = Path(drift.__file__)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
        self.assertFalse(any("exporter" in name for name in imported), imported)

    def test_dr19_backwards_clock(self):
        surface = support.surface_of(support.good_root())
        hashes = {u.unit_key: u for u in drift.unit_hashes(
            surface, targets=[Target.CLAUDE_AI], policy=support.policy())}
        real = hashes["ops-status"]
        state = drift.state_for(tracked=tracked(at=NOW + 5 * DAY, sha=real.sources_hash),
                                current=real, now=NOW, max_age_days=30)
        self.assertIs(state, DriftState.TRACKED)
        result = drift.evaluate_drift(
            surface, [tracked(at=NOW + 5 * DAY, sha=real.sources_hash)], now=NOW,
            policy=support.policy(), targets=[Target.CLAUDE_AI])
        entry = [e for e in result.entries if e.state is DriftState.TRACKED][0]
        self.assertEqual(entry.age_days, 0)


if __name__ == "__main__":
    unittest.main()
