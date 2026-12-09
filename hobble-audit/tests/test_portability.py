"""test_portability.py — W01~W15: CRLF·BOM·경로·인코딩·정션."""
from __future__ import annotations

import os
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import cli, ledger, paths, report
from hobble_audit.models import Policy, ScanStats, sanitize_preview


class PortabilityTest(support.TempCase):
    def test_w01_crlf_same_ids(self):
        lf = "환불 후 주문을 다시 조회하라.\n"
        crlf = lf.replace("\n", "\r\n")
        a, _ = support.scan_file(lf)
        b, _ = support.scan_file(crlf)
        self.assertEqual(support.finding_ids(a), support.finding_ids(b))

    def test_w02_bom_stripped(self):
        text = "\ufeff환불 후 주문을 다시 조회하라.\n"
        self.assertFalse(paths.normalize_text(text).startswith("\ufeff"))
        findings, _ = support.scan_file(text)
        plain, _ = support.scan_file(text[1:])
        self.assertEqual(support.finding_ids(findings), support.finding_ids(plain))

    def test_w03_nfc_nfd_same_id(self):
        composed = unicodedata.normalize("NFC", "환불 후 주문을 다시 조회하라.\n")
        decomposed = unicodedata.normalize("NFD", composed)
        self.assertNotEqual(composed, decomposed)
        a, _ = support.scan_file(composed)
        b, _ = support.scan_file(decomposed)
        self.assertEqual(support.finding_ids(a), support.finding_ids(b))

    def test_w04_cp949_skipped(self):
        support.write_bytes(self.tmp / "root" / "CLAUDE.md",
                            "# 한글\n확인 방법을 적는다.\n".encode("cp949"))
        stats = ScanStats()
        pol = Policy(root=self.tmp / "root", db_path=Path("x.db"))
        from hobble_audit import scanner
        result = scanner.scan(self.tmp / "root", support.PACK, pol, run_id="r",
                              now="n")
        self.assertEqual(result.stats.skip_reasons.get("encoding"), 1)

    def test_w05_cp949_allowed(self):
        support.write_bytes(self.tmp / "root" / "CLAUDE.md",
                            "환불 후 주문을 다시 조회하라.\n".encode("cp949"))
        pol = Policy(root=self.tmp / "root", db_path=Path("x.db"), allow_cp949=True)
        from hobble_audit import scanner
        result = scanner.scan(self.tmp / "root", support.PACK, pol, run_id="r",
                              now="n")
        self.assertIn("verify-ritual", support.rule_ids(result.findings))

    def test_w06_relative_paths_use_posix_separator(self):
        root = self.tmp / "repo"
        deep = root / "a" / "b"
        deep.mkdir(parents=True)
        target = deep / "CLAUDE.md"
        target.write_text("x", encoding="utf-8")
        rel = paths.rel_posix(target, root)
        self.assertEqual(rel, "a/b/CLAUDE.md")
        self.assertNotIn("\\", rel)

    def test_w07_replace_retry(self):
        target = self.tmp / "out.txt"
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("busy")
            return real_replace(src, dst)

        with mock.patch("os.replace", side_effect=flaky), mock.patch("time.sleep"):
            report.write_atomic(target, "ok\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "ok\n")
        self.assertEqual(calls["n"], 3)

    def test_w08_utf8_streams(self):
        # StringIO에는 reconfigure가 없지만 예외 없이 넘어가야 한다.
        cli._reconfigure_streams()
        support.write(self.tmp / "root" / "CLAUDE.md", "환불 후 주문을 다시 조회하라.\n")
        db = self.tmp / "u.db"
        code = support.run_cli("--db", str(db), "init", "--root",
                               str(self.tmp / "root")).code
        self.assertEqual(code, 0)
        result = support.run_cli("--db", str(db), "scan", "--root",
                                 str(self.tmp / "root"))
        self.assertIn("verify-ritual", result.out)

    def test_w09_long_path_writes(self):
        root = self.tmp / "repo"
        deep = root
        for i in range(6):
            deep = deep / ("d" * 40)
        try:
            deep.mkdir(parents=True)
            (deep / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                            encoding="utf-8")
        except OSError:  # pragma: no cover - Windows 롱패스 제한
            self.skipTest("긴 경로를 만들 수 없습니다")
        pol = Policy(root=root, db_path=Path("x.db"), max_depth=40)
        from hobble_audit import scanner
        result = scanner.scan(root, support.PACK, pol, run_id="r", now="n")
        self.assertEqual(len(result.findings), 1)

    def test_w10_case_insensitive_exclusion(self):
        root = self.tmp / "repo"
        (root / "NODE_MODULES").mkdir(parents=True)
        (root / "NODE_MODULES" / "package.md").write_text("x", encoding="utf-8")
        from hobble_audit import scanner
        pol = Policy(root=root, db_path=Path("x.db"))
        result = scanner.scan(root, support.PACK, pol, run_id="r", now="n")
        self.assertEqual(result.stats.files_scanned, 0)
        self.assertGreaterEqual(result.stats.skip_reasons.get("excluded", 0), 1)

    def test_w11_symlink_skipped_when_unavailable(self):
        root = self.tmp / "repo"
        root.mkdir()
        target = root / "CLAUDE.md"
        target.write_text("x", encoding="utf-8")
        try:
            os.symlink(target, root / "link.md")
        except (OSError, NotImplementedError):  # pragma: no cover - Windows
            self.skipTest("심볼릭 링크 권한 없음(환경상 검증 불가)")
        stats = ScanStats()
        pol = Policy(root=root, db_path=Path("x.db"))
        files = list(paths.iter_files(root, pol, stats))
        self.assertEqual({f.rel for f in files}, {"CLAUDE.md"})

    def test_w12_report_newlines_are_lf(self):
        out = self.tmp / "r.txt"
        report.write_atomic(out, "a\nb\n")
        raw = out.read_bytes()
        self.assertNotIn(b"\r\n", raw)
        self.assertEqual(raw, b"a\nb\n")

    def test_w13_junction_outside_root(self):
        if os.name != "nt":  # pragma: no cover - Windows 전용
            self.skipTest("정션은 Windows 전용입니다")
        import subprocess  # pragma: no cover
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "CLAUDE.md").write_text("x", encoding="utf-8")
        root = self.tmp / "repo"
        root.mkdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "j"),
                        str(outside)], check=True)
        stats = ScanStats()
        pol = Policy(root=root, db_path=Path("x.db"))
        files = list(paths.iter_files(root, pol, stats))
        self.assertEqual(files, [])
        self.assertGreaterEqual(stats.skip_reasons.get("symlink_out", 0), 1)

    def test_w14_mixed_separator_db_path(self):
        root = self.tmp / "repo"
        root.mkdir()
        raw = str(self.tmp / "sub\\mixed" / "ledger.db")
        resolved = paths.resolve_db_path(raw, root)
        self.assertTrue(resolved.is_absolute())
        self.assertNotIn("..", resolved.parts)

    def test_w15_crlf_preview_matches_lf(self):
        lf = "환불 후 주문을 다시 조회하라.\n"
        crlf = lf.replace("\n", "\r\n")
        a, _ = support.scan_file(lf)
        b, _ = support.scan_file(crlf)
        self.assertEqual(sanitize_preview(a[0].snippet),
                         sanitize_preview(b[0].snippet))


if __name__ == "__main__":
    unittest.main()
