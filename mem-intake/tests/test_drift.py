"""test_drift — 정규화 해시·DR701~705·줄 재탐색·fix list·--retire (18)."""
from __future__ import annotations

import json
import unittest

from tests.support import Env, write, write_bytes

from mem_intake import drift, ledger
from mem_intake.models import add_days, now_utc

NOW = "2026-12-11T00:00:00Z"
QUOTE = "배포 전에는 반드시 테스트를 실행한다"
TEXT = "머리말\n\n메모\n\n배포 전에는 반드시 테스트를 실행한다\n꼬리말\n"


def fact(claim="배포 전 테스트를 실행한다", quote=QUOTE, path="s.md",
         verified="2026-12-10T00:00:00Z"):
    return {"subject": "deploy.fact.check", "claim": claim, "kind": "fact",
            "layer": "L1", "verified_at": verified, "ttl_days": 90,
            "source": {"path": path, "quote": quote}}


class TestDrift(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        self.env.source("s.md", TEXT)

    def _scan(self, only=(), reader=None):
        with ledger.connect(self.env.db, mode="ro") as con:
            views = ledger.live_facts_for_drift(con, now=NOW, limit=1000)
        return drift.scan(views, root=self.env.root, reader=reader or self.env.read,
                          policy=self.env.policy, now=NOW, only=only)

    def test_T_DR_01_crlf_same_hash(self):
        a, _ = drift.canonical_source_bytes(b"a\r\nb\r\n")
        b, _ = drift.canonical_source_bytes(b"a\nb\n")
        self.assertEqual(a, b)

    def test_T_DR_02_bom_same_hash(self):
        a, _ = drift.canonical_source_bytes(b"\xef\xbb\xbfa\n")
        b, _ = drift.canonical_source_bytes(b"a\n")
        self.assertEqual(a, b)

    def test_T_DR_03_nfd_same_hash(self):
        import unicodedata
        a, _ = drift.canonical_source_bytes(unicodedata.normalize("NFD", "배포\n").encode())
        b, _ = drift.canonical_source_bytes(unicodedata.normalize("NFC", "배포\n").encode())
        self.assertEqual(a, b)

    def test_T_DR_04_cp949_allowed(self):
        write_bytes(self.env.root, "c.md", "한글 배포 로그\n".encode("cp949"))
        src = drift.read_source(self.env.root, "c.md", max_bytes=1024,
                                allow_cp949=True)
        self.assertEqual(src.encoding, "cp949")
        self.assertIn("한글", src.text)

    def test_T_DR_05_cp949_default_fails(self):
        write_bytes(self.env.root, "c.md", "한글 배포 로그\n".encode("cp949"))
        with self.assertRaises(Exception) as ctx:
            drift.read_source(self.env.root, "c.md", max_bytes=1024)
        self.assertEqual(getattr(ctx.exception, "code", ""), "MI-S002")

    def test_T_DR_06_changed_quote_present(self):
        self.env.intake([fact()])
        self.env.source("s.md", TEXT + "새 문단이 추가됐다\n")
        findings = self._scan()
        self.assertEqual([f.code for f in findings], ["DR701"])
        self.assertEqual(findings[0].action, "reverify")

    def test_T_DR_07_quote_gone(self):
        self.env.intake([fact()])
        self.env.source("s.md", "완전히 다른 내용만 남았다\n")
        findings = self._scan()
        self.assertEqual([f.code for f in findings], ["DR702"])
        self.assertEqual(findings[0].action, "rewrite")
        self.assertEqual(str(findings[0].severity), "BLOCK")

    def test_T_DR_08_missing_file(self):
        self.env.intake([fact()])
        (self.env.root / "s.md").unlink()
        findings = self._scan()
        self.assertEqual([f.code for f in findings], ["DR703"])
        self.assertEqual(findings[0].action, "restore")

    def test_T_DR_09_too_large(self):
        self.env.intake([fact()])
        (self.env.root / "s.md").write_bytes(b"a" * (8 * 1024 * 1024 + 1))
        findings = self._scan()
        self.assertEqual([f.code for f in findings], ["DR704"])

    def test_T_DR_10_no_sha(self):
        self.env.intake([fact()])
        fid = self.env.scalar("SELECT id FROM mem_accepted LIMIT 1")
        pid = self.env.scalar("SELECT policy_id FROM mem_accepted LIMIT 1")
        with ledger.connect(self.env.db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                tx.execute(
                    "INSERT INTO mem_accepted(id, candidate_id, origin, subject, subject_key, "
                    "claim, claim_norm, claim_sha256, kind, layer, confidence, ttl_days, "
                    "expires_at, verified_at, created_at, source_id, source_path, "
                    "source_quote, source_line, source_sha256, simhash, tags_json, "
                    "unknowns, note, findings_json, waivers_json, policy_id, tool_version, "
                    "schema_version) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("ffffffffffffffff", None, "promote", "deploy.fact.nosha",
                     "deploy.fact.nosha", "해시 없는 사실이다", "해시 없는 사실이다",
                     "0" * 64, "fact", "L1", "verified", None, None,
                     "2026-12-10T00:00:00Z", NOW, None, "s.md", QUOTE, None, None,
                     "0" * 16, "[]", None, None, "[]", "[]", pid, "0.1.0", 1))
        findings = self._scan()
        self.assertIn("DR705", [f.code for f in findings])
        self.assertEqual([f.code for f in findings if f.code == "DR705"][0], "DR705")

    def _two_drifts(self):
        self.env.source("t.md", "회의는 매주 월요일이다\n")
        self.env.intake([
            fact(claim="배포 전 테스트를 실행한다"),
            {"subject": "team.fact.meeting", "claim": "회의는 월요일에 한다",
             "kind": "fact", "layer": "L1", "verified_at": "2026-12-10T00:00:00Z",
             "ttl_days": 90, "source": {"path": "t.md",
                                        "quote": "회의는 매주 월요일이다"}},
        ])
        self.env.source("s.md", TEXT + "추가\n")
        self.env.source("t.md", "회의 일정이 사라졌다\n")

    def test_T_DR_11_only_filter(self):
        self._two_drifts()
        code, data, _ = self.env.json_cli(["drift", "--only", "DR702"], now=NOW)
        self.assertEqual([f["code"] for f in data["data"]["findings"]], ["DR702"])
        self.assertEqual(code, 20)

    def test_T_DR_12_reverify_id(self):
        self._two_drifts()
        fid = self.env.scalar(
            "SELECT id FROM mem_accepted WHERE subject='deploy.fact.check'")
        code, data, _ = self.env.json_cli(["drift", "--reverify-id", fid], now=NOW)
        self.assertEqual([f["fact_id"] for f in data["data"]["findings"]], [fid])

    def test_T_DR_13_fix_list(self):
        self._two_drifts()
        code, data, _ = self.env.json_cli(
            ["drift", "--fix-list", "fix.md"], now=NOW)
        text = (self.env.root / "fix.md").read_text(encoding="utf-8")
        self.assertIn("mi-fixlist", text.lower().replace("mem-intake drift", "mi-fixlist"))
        self.assertIn("DR702", text)
        self.assertLess(text.index("DR702"), text.index("DR701"))

    def test_T_DR_14_fix_list_truncated(self):
        objs = [fact(claim=f"배포 전 테스트를 실행한다 {i}",
                     quote=QUOTE) for i in range(1)]
        self._two_drifts()
        code, data, _ = self.env.json_cli(
            ["drift", "--fix-list", "fix.md", "--set", "limits.max_fixlist_records=1"],
            now=NOW)
        self.assertTrue(data["data"]["truncated"])
        text = (self.env.root / "fix.md").read_text(encoding="utf-8")
        self.assertIn("외", text)

    def test_T_DR_15_retire(self):
        self.env.intake([fact()])
        self.env.source("s.md", "완전히 다른 내용만 남았다\n")
        code, data, _ = self.env.json_cli(["drift", "--retire"], now=NOW)
        edge = self.env.with_db(lambda con: con.execute(
            "SELECT relation, reason_code FROM mem_supersedes").fetchone())
        self.assertEqual(edge["relation"], "retire")
        self.assertEqual(edge["reason_code"], "SOURCE_QUOTE_GONE")

    def test_T_DR_16_no_retire_by_default(self):
        self.env.intake([fact()])
        self.env.source("s.md", "완전히 다른 내용만 남았다\n")
        code, data, _ = self.env.json_cli(["drift"], now=NOW)
        self.assertEqual(self.env.count("mem_supersedes"), 0)

    def test_T_DR_17_line_relocated(self):
        self.env.intake([{**fact(), "source": {"path": "s.md", "quote": QUOTE,
                                              "line": 412}}])
        self.env.source("s.md", TEXT + "추가\n")
        code, data, _ = self.env.json_cli(
            ["drift", "--fix-list", "fix.md"], now=NOW)
        finding = data["data"]["findings"][0]
        self.assertEqual(finding["declared_line"], 412)
        self.assertEqual(finding["current_line"], 5)
        text = (self.env.root / "fix.md").read_text(encoding="utf-8")
        self.assertIn("L412", text)
        self.assertIn("L5", text)

    def test_T_DR_18_same_source_read_once(self):
        objs = []
        for i in range(200):
            objs.append({"subject": f"deploy.fact.check{i:03d}",
                         "claim": f"배포 전 테스트 규칙 {i:03d}번이다",
                         "kind": "fact", "layer": "L1",
                         "verified_at": "2026-12-10T00:00:00Z", "ttl_days": 90,
                         "source": {"path": "s.md", "quote": QUOTE}})
        self.env.intake(objs)
        calls = {"n": 0}

        def counting(rel):
            calls["n"] += 1
            return self.env.read(rel)

        self._scan(reader=counting)
        self.assertEqual(calls["n"], 1)

    # ---- V59~ 감독 감사 회귀 ----
    def test_T_DR_19_source_version_recorded(self):
        self.env.intake([fact()])
        self.env.source("s.md", TEXT + "추가\n")
        before = self.env.count("mem_sources")
        code, data, _ = self.env.json_cli(["drift"], now=NOW)
        self.assertEqual(code, 10)                     # DR701 = WARN
        self.assertEqual(self.env.count("mem_sources"), before + 1)
        rows = self.env.with_db(lambda con: con.execute(
            "SELECT path, sha256 FROM mem_sources ORDER BY first_seen_at DESC, sha256"
        ).fetchall())
        self.assertEqual(len({(r["path"], r["sha256"]) for r in rows}), len(rows))
        kinds = self.env.with_db(lambda con: [r["kind"] for r in con.execute(
            "SELECT kind FROM audit_events ORDER BY seq").fetchall()])
        self.assertIn("drift", kinds)

    def test_T_DR_20_no_change_no_write(self):
        self.env.intake([fact()])
        before = self.env.count("audit_events")
        code, _, _ = self.env.json_cli(["drift"], now=NOW)
        self.assertEqual(code, 0)
        self.assertEqual(self.env.count("audit_events"), before)

    def test_T_DR_21_reverify_unknown_id_is_usage(self):
        code, _, err = self.env.cli(["drift", "--reverify-id", "1" * 16])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_DR_22_read_only_ledger_warns_not_fails(self):
        import os
        import stat as stat_mod
        if os.name == "nt":
            self.skipTest("POSIX 권한 필요")
        self.env.intake([fact()])
        self.env.source("s.md", TEXT + "추가\n")
        os.chmod(self.env.db, stat_mod.S_IRUSR | stat_mod.S_IRGRP | stat_mod.S_IROTH)
        self.addCleanup(os.chmod, self.env.db, stat_mod.S_IRUSR | stat_mod.S_IWUSR)
        code, data, err = self.env.json_cli(["drift"], now=NOW)
        self.assertEqual(code, 10, err)          # DR701(WARN) 판정은 그대로
        self.assertIn("source_record_skipped", data["data"]["warnings"])


if __name__ == "__main__":
    unittest.main()
