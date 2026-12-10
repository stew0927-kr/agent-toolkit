"""경로 탈출·정션·미리보기 새니타이즈·ReDoS·상한·DB URI 주입 (18)."""
from __future__ import annotations

import json
import os
import unicodedata
import unittest

import support
from support import TempDir, run_cli, summary_with, write, write_bytes

from compaction_gate import ledger as L
from compaction_gate.extractor import apply_protect_regex, compile_safe, read_text_limited
from compaction_gate.models import StoreError


class SecurityTests(TempDir):
    # T-SEC-01
    def test_T_SEC_01_seal_outside_root(self):
        outside = write(self._tmp.parent / "cg-secret.txt", "비밀")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", outside,
                         "--summary", summ, "--seal", "--no-record")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-S002", result.err)

    # T-SEC-02
    def test_T_SEC_02_directory_source(self):
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", self.root,
                         "--summary", summ, "--no-record")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-S001", result.err)

    # T-SEC-03
    def test_T_SEC_03_fifo_source(self):
        fifo = self.root / "pipe"
        try:
            os.mkfifo(fifo)
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("FIFO를 만들 수 없는 환경")
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", fifo,
                         "--summary", summ, "--no-record")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-S001", result.err)

    # T-SEC-04
    def test_T_SEC_04_out_parent_symlink(self):
        real = self.root / "realdir"
        real.mkdir()
        link = self.root / "linkdir"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record",
                         "--out", link / "out.txt")
        self.assertEqual(result.code, 1)
        self.assertIn("CG-S004", result.err)

    # T-SEC-05
    def test_T_SEC_05_db_reparse(self):
        target = self.ledger("real.db")
        link = self.root / "link.db"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        with self.assertRaises(StoreError) as ctx:
            L.resolve_db_path(link, self.root)
        self.assertEqual(ctx.exception.code, "CG-S005")

    # T-SEC-06
    def test_T_SEC_06_unc_path(self):
        with self.assertRaises(StoreError) as ctx:
            L.resolve_db_path(r"\\server\share\db", self.root)
        self.assertEqual(ctx.exception.code, "CG-S002")

    # T-SEC-07
    def test_T_SEC_07_catastrophic_regex(self):
        with self.assertRaises(StoreError) as ctx:
            compile_safe("(a+)+$", max_chars=200)
        self.assertEqual(ctx.exception.code, "CG-S006")

    # T-SEC-08
    def test_T_SEC_08_regex_too_long(self):
        with self.assertRaises(StoreError) as ctx:
            compile_safe("a" * 201, max_chars=200)
        self.assertEqual(ctx.exception.code, "CG-S006")

    # T-SEC-09
    def test_T_SEC_09_regex_budget(self):
        pattern = compile_safe(r"\w+\s+\w+", max_chars=200)
        with self.assertRaises(StoreError) as ctx:
            apply_protect_regex(pattern, "한 줄\n두 줄", budget_ms=0)
        self.assertEqual(ctx.exception.code, "CG-S006")

    # T-SEC-10
    def test_T_SEC_10_ansi_in_report(self):
        summary = support.SHORT_SUMMARY.replace("리뷰 확인", "\x1b[2J")
        src, summ, _ = self.files(summary=summary)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record")
        self.assertNotIn("\x1b", result.out)
        self.assertIn("\ufffd", result.out)
        from compaction_gate.extractor import sanitize_preview
        self.assertIn("\\x1b", sanitize_preview("리뷰 \x1b[2J 확인"))

    # T-SEC-11
    def test_T_SEC_11_markdown_image(self):
        summary = support.SHORT_SUMMARY.replace("리뷰 확인", "리뷰 ![x](http://evil) 확인")
        src, summ, _ = self.files(summary=summary)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record", "--format", "md")
        self.assertNotIn("](http://evil)", result.out)

    # T-SEC-12
    def test_T_SEC_12_api_key_not_stored(self):
        secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
        summary = support.SHORT_SUMMARY.replace("리뷰 확인", f"리뷰 {secret} 확인")
        db = self.root / "s.db"
        src, summ, _ = self.files(summary=summary)
        run_cli("--root", self.root, "--db", str(db), "check", "--source", src,
                "--summary", summ, "--session", "s-sec")
        with L.connect(db, mode="ro") as con:
            values = [r[0] for r in con.execute("SELECT value FROM compaction_terms")]
            texts = [r[0] for r in con.execute("SELECT text FROM compaction_slots")]
        self.assertFalse(any(secret in v for v in values))
        self.assertFalse(any(secret in t for t in texts))

    # T-SEC-13
    def test_T_SEC_13_source_truncated(self):
        path = self.root / "huge.txt"
        write_bytes(path, b"a" * (4 * 1024 * 1024 + 1))
        result = read_text_limited(path, max_bytes=4 * 1024 * 1024)
        self.assertTrue(result.meta.truncated)
        self.assertIn("truncated", result.meta.warnings)
        self.assertEqual(len(result.meta.sha256), 64)

    # T-SEC-14
    def test_T_SEC_14_nfd_summary(self):
        nfd = unicodedata.normalize("NFD", support.SHORT_SUMMARY)
        nfc = unicodedata.normalize("NFC", support.SHORT_SUMMARY)
        self.assertNotEqual(nfd, nfc)
        a = support.run_check(support.SHORT_SOURCE, nfd, self.policy)
        b = support.run_check(support.SHORT_SOURCE, nfc, self.policy)
        self.assertEqual(a.summary_sha256, b.summary_sha256)
        self.assertEqual(sorted(f.code for f in a.findings),
                         sorted(f.code for f in b.findings))

    # T-SEC-15
    def test_T_SEC_15_osc52_clipboard(self):
        summary = support.SHORT_SUMMARY.replace(
            "리뷰 확인", "\x1b]52;c;Zm9v\x07 \u009d")
        src, summ, _ = self.files(summary=summary)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record")
        self.assertNotIn("\x1b", result.out)
        self.assertNotIn("\x07", result.out)
        self.assertNotIn("\u009d", result.out)

    # T-SEC-16
    def test_T_SEC_16_ghp_secret_masked(self):
        secret = "ghp_" + "b" * 30
        summary = support.SHORT_SUMMARY.replace("리뷰 확인", f"리뷰 {secret} 확인")
        src, summ, _ = self.files(summary=summary)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record", "--json")
        self.assertNotIn(secret, result.out)
        report = support.run_check(support.SHORT_SOURCE, summary, self.policy)
        self.assertFalse(any(secret in (t.value or "") for t in report.unsupported))

    # T-SEC-17
    def test_T_SEC_17_db_query_string(self):
        with self.assertRaises(StoreError) as ctx:
            L.resolve_db_path("a.db?mode=rw", self.root)
        self.assertEqual(ctx.exception.code, "CG-S002")

    # T-SEC-18
    def test_T_SEC_18_db_uri_forms(self):
        for raw in (":memory:", "file:x.db"):
            with self.assertRaises(StoreError) as ctx:
                L.resolve_db_path(raw, self.root)
            self.assertEqual(ctx.exception.code, "CG-S002")

    # T-SEC-19
    def test_T_SEC_19_repeated_nullable_quantifier_regex(self):
        # `(a+)+`만 잡는 휴리스틱은 `a*a*a*`·`(a*)(a*)`를 놓쳤다 — 4000자 한 줄에서
        # 지수적 백트래킹을 만든다(감사 V13·ReDoS).
        for pattern in ("a*" * 12, "(a*)(a*)", "(a?)(a?)", "a*a*"):
            with self.assertRaises(StoreError) as ctx:
                compile_safe(pattern, max_chars=200)
            self.assertEqual(ctx.exception.code, "CG-S006")
        # 안전한 패턴(다른 원자·비널 분量)은 여전히 통과한다
        self.assertIsNotNone(compile_safe(r"\d+\s+\w+", max_chars=200))
        self.assertIsNotNone(compile_safe(r"a*b*", max_chars=200))

    # T-SEC-20
    def test_T_SEC_20_truncated_multibyte_decodes(self):
        # 4MiB 상한이 한글 3바이트 문자 **중간**을 자르면 예전에는 CG-S003으로 죽었다.
        # 상한 초과는 조용히 버리지 않고 잘라 읽되(long_line·truncated), 문자 중간은 버려야 한다.
        path = self.root / "huge-ko.txt"
        write_bytes(path, ("가" * 1_400_000).encode("utf-8"))     # 약 4.2MiB
        result = read_text_limited(path, max_bytes=4 * 1024 * 1024)
        self.assertTrue(result.meta.truncated)
        self.assertIn("truncated", result.meta.warnings)
        self.assertTrue(result.text)
        self.assertEqual(len(result.meta.sha256), 64)
        # 잘리지 않은 짧은 한글은 그대로
        short = self.root / "short-ko.txt"
        write_bytes(short, "한글 로그".encode("utf-8"))
        self.assertEqual(read_text_limited(short, max_bytes=1024).text, "한글 로그")

    # T-SEC-21
    def test_T_SEC_21_symlink_resolved_warning(self):
        real = write(self.root / "real.txt", support.SHORT_SOURCE)
        link = self.root / "link.txt"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        _src, summ, _ = self.files()
        data = json.loads(run_cli("--root", self.root, "check", "--source", link,
                                  "--summary", summ, "--no-record", "--json").out)
        self.assertIn("symlink_resolved", data["data"]["warnings"])

    # T-SEC-22
    def test_T_SEC_22_db_equal_to_input_rejected(self):
        src, summ, _ = self.files()
        before = src.read_text(encoding="utf-8")
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--session", "s-db", "--db", src)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U003", result.err)
        self.assertEqual(src.read_text(encoding="utf-8"), before)
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--session", "s-db", "--db", summ)
        self.assertEqual(result.code, 2)

    # T-SEC-23
    def test_T_SEC_23_warning_list_is_deduplicated(self):
        summary = ("## GOAL\n" +
                   "\n".join(f"- 줄 {i} 입니다" for i in range(3000)) + "\n")
        src, summ, _ = self.files(summary=summary)
        data = json.loads(run_cli("--root", self.root, "check", "--source", src,
                                  "--summary", summ, "--no-record", "--json").out)
        warnings = data["data"]["warnings"]
        self.assertEqual(warnings.count("slot_truncated"), 1)
        self.assertEqual(warnings.count("C004_overflow:GOAL"), 1)
        self.assertLess(len(warnings), 20)

    # T-SEC-24
    def test_T_SEC_24_long_token_is_not_quadratic(self):
        # 구분자가 없는 긴 어절 하나에서 경로/날짜 정규식이 위치마다 끝까지 되짚으면
        # O(n²)이 된다(4MiB 원문에서 사실상 정지). 상한·lookbehind로 선형이어야 한다.
        import time
        from compaction_gate.extractor import extract_terms
        started = time.perf_counter()
        index = extract_terms("가" * 40_000, self.policy.terms,
                              limits=self.policy.limits, loss=self.policy.loss)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0, f"긴 어절 토큰 추출이 너무 느립니다: {elapsed:.1f}s")
        from compaction_gate.models import TermKind
        self.assertEqual(len(index.values(TermKind.PATH)), 0)


if __name__ == "__main__":
    unittest.main()
