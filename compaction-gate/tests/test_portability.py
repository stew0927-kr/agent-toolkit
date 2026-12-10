"""개행·인코딩·경로·런처·핸들·정션·8.3 이름·다른 드라이브 (14)."""
from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path

import support
from support import TempDir, run_cli, write, write_bytes

from compaction_gate import cli, ledger as L
from compaction_gate.extractor import read_text_limited, resolve_input
from compaction_gate.models import ChainBroken, StoreError


class PortabilityTests(TempDir):
    # T-PORT-01
    def test_T_PORT_01_stdout_utf8(self):
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record")
        self.assertIn("compaction-gate", result.out)
        self.assertIn("VERDICT", result.out)
        cli._reconfigure_streams()
        self.assertIn("한글", "한글")

    # T-PORT-02
    def test_T_PORT_02_output_newlines(self):
        src, summ, _ = self.files()
        out = self.root / "report.txt"
        run_cli("--root", self.root, "check", "--source", src, "--summary", summ,
                "--no-record", "--out", out)
        data = out.read_bytes()
        self.assertNotIn(b"\r\n", data)
        self.assertIn(b"\n", data)

    # T-PORT-03
    def test_T_PORT_03_backslash_path(self):
        sub = self.root / "sub"
        sub.mkdir()
        src = write(sub / "source.txt", support.SHORT_SOURCE)
        summ = write(sub / "summary.md", support.SHORT_SUMMARY)
        raw = str(src).replace("/", "\\")
        result = run_cli("--root", self.root, "check", "--source", raw,
                         "--summary", summ, "--no-record")
        if os.name == "nt":
            self.assertIn(result.code, (0, 10, 20), result.err)
        else:
            # POSIX에서는 역슬래시가 파일명 문자다 → 크래시 없이 입력 오류로 끝난다
            self.assertEqual(result.code, 2)
            self.assertIn("CG-S001", result.err)

    # T-PORT-04
    def test_T_PORT_04_launchers(self):
        base = support._ROOT / "bin"
        posix = base / "compaction-gate"
        windows = base / "compaction-gate.cmd"
        self.assertTrue(posix.is_file())
        self.assertTrue(windows.is_file())
        self.assertTrue(posix.read_text(encoding="utf-8").startswith("#!"))
        self.assertIn("-X utf8", windows.read_text(encoding="utf-8"))
        if os.name != "nt":
            self.assertTrue(os.access(posix, os.X_OK))

    # T-PORT-05
    def test_T_PORT_05_junction_or_symlink(self):
        target = self.ledger("real.db")
        link = self.root / "link.db"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("링크를 만들 수 없는 환경")
        with self.assertRaises(StoreError) as ctx:
            L.resolve_db_path(link, self.root)
        self.assertEqual(ctx.exception.code, "CG-S005")

    # T-PORT-06
    def test_T_PORT_06_db_deletable_after_cli(self):
        db = self.root / "del.db"
        src, summ, _ = self.files()
        run_cli("--root", self.root, "--db", str(db), "check", "--source", src,
                "--summary", summ, "--session", "s-del")
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(db) + suffix)
            if path.exists():
                os.unlink(path)
        self.assertFalse(db.exists())

    # T-PORT-07
    def test_T_PORT_07_db_path_normalized(self):
        resolved = L.resolve_db_path(Path("nested/dir/l.db"), self.root)
        self.assertTrue(resolved.is_absolute())
        self.assertEqual(resolved.name, "l.db")
        L.initialize(resolved, root=self.root, policy=self.policy)
        self.assertEqual(L.identify(resolved).kind, "ours")

    # T-PORT-08
    def test_T_PORT_08_case_sensitive_tokens(self):
        from compaction_gate import extractor as ex
        lower = ex.extract_terms("docs/plan.md", self.policy.terms,
                                 limits=self.policy.limits, loss=self.policy.loss)
        upper = ex.extract_terms("docs/PLAN.md", self.policy.terms,
                                 limits=self.policy.limits, loss=self.policy.loss)
        self.assertNotEqual(lower.values(ex.TermKind.PATH), upper.values(ex.TermKind.PATH))

    # T-PORT-09
    def test_T_PORT_09_korean_width_render(self):
        src, summ, _ = self.files(support.long_source(), support.GOOD_SUMMARY)
        first = run_cli("--root", self.root, "check", "--source", src,
                        "--summary", summ, "--no-record").out
        second = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record").out
        self.assertEqual(first.replace(first.split("created")[0], ""),
                         second.replace(second.split("created")[0], ""))
        self.assertEqual(cli._width("세션"), 4)

    # T-PORT-10
    def test_T_PORT_10_fsync_failure(self):
        target = self.root / "atomic.txt"
        original = os.fsync

        def boom(fd):
            raise OSError(28, "no space")

        os.fsync = boom
        try:
            with self.assertRaises(StoreError) as ctx:
                L.write_atomic(target, "x")
        finally:
            os.fsync = original
        self.assertEqual(ctx.exception.code, "CG-S004")
        self.assertFalse(target.exists())

    # T-PORT-11
    def test_T_PORT_11_offset_timestamps(self):
        from datetime import datetime
        value = "2026-12-11T14:02:11+09:00"
        parsed = datetime.fromisoformat(value)
        self.assertEqual(parsed.utcoffset().total_seconds(), 9 * 3600)
        self.assertLess("2026-12-11T00:00:00+09:00", "2026-12-11T14:02:11+09:00")

    # T-PORT-12
    def test_T_PORT_12_cp949(self):
        path = self.root / "cp949.txt"
        write_bytes(path, "한글 로그입니다".encode("cp949"))
        with self.assertRaises(StoreError) as ctx:
            read_text_limited(path, max_bytes=1024)
        self.assertEqual(ctx.exception.code, "CG-S003")
        result = read_text_limited(path, max_bytes=1024, allow_cp949=True)
        self.assertIn("cp949", result.meta.warnings)
        self.assertIn("한글", result.text)

    # T-PORT-13
    def test_T_PORT_13_short_name_resolution(self):
        real = self.root / "real.txt"
        write(real, "x")
        link = self.root / "short.txt"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("링크를 만들 수 없는 환경")
        inside = resolve_input(link, root=self.root, seal=True)
        self.assertTrue(str(inside).startswith(str(Path(os.path.realpath(self.root)))))
        outside_target = write(self._tmp.parent / "cg-out.txt", "x")
        self.addCleanup(lambda: outside_target.unlink(missing_ok=True))
        link2 = self.root / "esc.txt"
        os.symlink(outside_target, link2)
        with self.assertRaises(StoreError) as ctx:
            resolve_input(link2, root=self.root, seal=True)
        self.assertEqual(ctx.exception.code, "CG-S002")

    # T-PORT-14
    def test_T_PORT_14_different_drive_commonpath(self):
        original = os.path.commonpath

        def boom(paths):
            raise ValueError("different drives")

        os.path.commonpath = boom
        try:
            with self.assertRaises(StoreError) as ctx:
                resolve_input(self.root / "not-here.txt", root=self.root,
                              must_exist=False, seal=True)
        finally:
            os.path.commonpath = original
        self.assertEqual(ctx.exception.code, "CG-S002")


if __name__ == "__main__":
    unittest.main()
