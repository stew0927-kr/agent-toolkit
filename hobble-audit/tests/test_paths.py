"""test_paths.py — P01~P20: 봉인·제외·`.hobbleignore`·상한·원장 경로."""
from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import ledger, paths
from hobble_audit.errors import LedgerError, StoreError, ValidationError
from hobble_audit.models import Policy, ScanStats


def collect(root: Path, **kwargs):
    stats = ScanStats()
    pol = Policy(root=Path(root), db_path=Path("unused.db"), **kwargs)
    return list(paths.iter_files(Path(root), pol, stats)), stats


class RelPathTest(support.TempCase):
    def test_p01_normal_relative(self):
        root = self.tmp / "repo"
        target = root / "a" / "b.md"
        target.parent.mkdir(parents=True)
        target.write_text("x", encoding="utf-8")
        self.assertEqual(paths.rel_posix(target, root), "a/b.md")

    def test_p02_dotdot_rejected(self):
        root = self.tmp / "repo"
        root.mkdir()
        with self.assertRaises(ValueError):
            paths.rel_posix(root / ".." / "outside.md", root)

    def test_p03_absolute_outside_rejected(self):
        root = self.tmp / "repo"
        root.mkdir()
        with self.assertRaises(ValueError):
            paths.rel_posix(Path("/etc/passwd"), root)

    def test_p04_backslash_rejected(self):
        if os.name == "nt":
            # Windows에서 `a\b.md`는 'a' 디렉터리 아래 'b.md'라 경로 구분자로 동작한다.
            # 파일을 만드는 방식의 테스트는 이 계약을 검증할 수 없다.
            self.skipTest("Windows에서는 역슬래시가 경로 구분자입니다")
        root = self.tmp / "repo"
        root.mkdir()
        weird = root / "a\\b.md"
        weird.write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            paths.rel_posix(weird, root)

    def test_p04b_backslash_contract_is_platform_independent(self):
        """역슬래시 거부 계약을 OS와 무관하게 고정한다.

        `os.sep` 치환 **뒤에** 남은 역슬래시를 거부하는 분기를 직접 태운다.
        (Windows에서는 `relpath`가 이미 '/'로 바꾸므로 이 분기가 도달 불가능하다.)
        """
        from pathlib import PureWindowsPath
        root = self.tmp / "repo"
        root.mkdir()
        self.assertIn("\\", str(PureWindowsPath("a", "b.md")))
        with mock.patch.object(paths.os.path, "relpath",
                               return_value="a\\b.md"):
            if os.sep == "\\":
                self.assertEqual(paths.rel_posix(root / "b.md", root), "a/b.md")
            else:
                with self.assertRaises(ValueError):
                    paths.rel_posix(root / "b.md", root)

    def test_p05_drive_letter_rejected(self):
        root = self.tmp / "repo"
        root.mkdir()
        with mock.patch.object(paths.os.path, "relpath", return_value="C:/x/y.md"):
            with self.assertRaises(ValueError):
                paths.rel_posix(root / "y.md", root)

    def test_p06_normcase_same_tree(self):
        root = self.tmp / "repo"
        (root / "sub").mkdir(parents=True)
        self.assertTrue(paths.is_within(root / "sub", root))
        self.assertTrue(paths.is_within(root, root))

    def test_p07_prefix_sibling_is_outside(self):
        base = self.tmp
        self.assertFalse(paths.is_within(base / "repo2" / "x.md", base / "repo"))


class IterFilesTest(support.TempCase):
    def test_p08_symlink_outside_root(self):
        root = self.tmp / "repo"
        root.mkdir()
        outside = self.tmp / "outside.md"
        outside.write_text("환불 후 주문을 다시 조회하라.\n", encoding="utf-8")
        link = root / "link.md"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):  # pragma: no cover - Windows 권한
            self.skipTest("심볼릭 링크를 만들 수 없습니다")
        files, stats = collect(root, follow_symlinks=True)
        self.assertEqual(files, [])
        self.assertGreaterEqual(stats.skip_reasons.get("symlink_out", 0), 1)

    def test_p09_symlink_inside_root_is_scanned_when_followed(self):
        root = self.tmp / "repo"
        root.mkdir()
        target = root / "CLAUDE.md"
        target.write_text("환불 후 주문을 다시 조회하라.\n", encoding="utf-8")
        link = root / "AGENTS.md"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):  # pragma: no cover
            self.skipTest("심볼릭 링크를 만들 수 없습니다")
        files, _ = collect(root, follow_symlinks=True)
        self.assertEqual({f.rel for f in files}, {"CLAUDE.md", "AGENTS.md"})
        default_files, stats = collect(root)
        self.assertEqual({f.rel for f in default_files}, {"CLAUDE.md"})
        self.assertEqual(stats.skip_reasons.get("symlink_out"), 1)

    def test_p10_directory_loop_terminates(self):
        root = self.tmp / "repo"
        (root / "a").mkdir(parents=True)
        try:
            os.symlink(root, root / "a" / "loop", target_is_directory=True)
        except (OSError, NotImplementedError):  # pragma: no cover
            self.skipTest("심볼릭 링크를 만들 수 없습니다")
        files, _ = collect(root, follow_symlinks=True)
        self.assertEqual(files, [])

    def test_p11_depth_limit(self):
        root = self.tmp / "repo"
        deep = root
        for i in range(6):
            deep = deep / f"d{i}"
        deep.mkdir(parents=True)
        (deep / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        files, stats = collect(root, max_depth=2)
        self.assertEqual(files, [])
        self.assertGreaterEqual(stats.skip_reasons.get("depth", 0), 1)

    def test_p12_file_count_limit(self):
        root = self.tmp / "repo"
        root.mkdir()
        for i in range(3):
            (root / f"CLAUDE{i}.md").write_text("x\n", encoding="utf-8")
        files, stats = collect(root, max_files=2)
        self.assertLessEqual(len(files), 2)
        self.assertGreaterEqual(stats.skip_reasons.get("count", 0), 1)

    def test_p13_secret_names_excluded(self):
        root = self.tmp / "repo"
        root.mkdir()
        (root / ".env").write_text("TOKEN=1\n", encoding="utf-8")
        (root / "api_key.pem").write_text("x\n", encoding="utf-8")
        files, stats = collect(root)
        self.assertEqual(files, [])
        self.assertGreaterEqual(stats.skip_reasons.get("excluded", 0), 2)

    def test_p14_tests_excluded_by_default(self):
        root = self.tmp / "repo"
        (root / "tests").mkdir(parents=True)
        (root / "tests" / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        files, _ = collect(root)
        self.assertEqual(files, [])

    def test_p15_include_tests_flag(self):
        root = self.tmp / "repo"
        (root / "tests").mkdir(parents=True)
        (root / "tests" / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        files, _ = collect(root, include_tests=True)
        self.assertEqual({f.rel for f in files}, {"tests/CLAUDE.md"})

    def test_p16_ignore_glob(self):
        root = self.tmp / "repo"
        (root / "docs").mkdir(parents=True)
        (root / "docs" / "internal-CLAUDE.md").write_text("x\n", encoding="utf-8")
        (root / "docs" / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        (root / ".hobbleignore").write_text("# 주석\ndocs/internal-*\n",
                                            encoding="utf-8")
        files, stats = collect(root)
        self.assertEqual({f.rel for f in files}, {"docs/CLAUDE.md"})
        self.assertEqual(stats.skip_reasons.get("ignored"), 1)
        self.assertEqual(stats.ignore_patterns, 1)

    def test_p20_long_path_counted(self):
        root = self.tmp / "repo"
        (root / "deep").mkdir(parents=True)
        (root / "deep" / "CLAUDE.md").write_text("x\n", encoding="utf-8")
        with mock.patch.object(paths, "MAX_PATH_CHARS", 3):
            files, stats = collect(root)
        self.assertEqual(files, [])
        self.assertEqual(stats.skip_reasons.get("long_path"), 1)


class IgnoreFileTest(support.TempCase):
    def test_p19_ignore_forbidden_patterns(self):
        root = self.tmp / "repo"
        root.mkdir()
        bad_patterns = ["/abs/path.md", "../up.md", "a\\b.md", "a*b*c*d*e*"]
        for pattern in bad_patterns:
            with self.subTest(pattern=pattern):
                (root / ".hobbleignore").write_text(pattern + "\n", encoding="utf-8")
                with self.assertRaises(ValidationError) as ctx:
                    paths.load_ignore(root)
                self.assertEqual(ctx.exception.code, "HA-V007")
        (root / ".hobbleignore").write_text("\n".join(["a.md"] * 201) + "\n",
                                            encoding="utf-8")
        with self.assertRaises(ValidationError):
            paths.load_ignore(root)
        self.assertTrue(paths.is_ignored("Docs/Internal-A.md", ("docs/internal-a.md",)))
        self.assertFalse(paths.is_ignored("docs/CLAUDE.md", ("docs/internal-*",)))


class LedgerPathTest(support.TempCase):
    def test_p17_link_db_rejected(self):
        target = self.tmp / "real.db"
        target.write_bytes(b"")
        link = self.tmp / "link.db"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):  # pragma: no cover
            self.skipTest("심볼릭 링크를 만들 수 없습니다")
        with self.assertRaises(StoreError) as ctx:
            paths.resolve_db_path(str(link), self.tmp)
        self.assertEqual(ctx.exception.code, "HA-S005")

    def test_p18_db_identity_mismatch(self):
        root, db, con = support.make_ledger(self.tmp)
        con.close()
        copy = self.tmp / "copy.db"
        shutil.copy2(db, copy)
        with self.assertRaises(LedgerError) as ctx:
            ledger.open_ledger(copy)
        self.assertEqual(ctx.exception.code, "HA-L006")
        again = ledger.open_ledger(db)
        again.close()
        root_dir = self.tmp / "repo"
        root_dir.mkdir()
        self.assertEqual(paths.resolve_db_path(None, root_dir),
                         root_dir / ".hobble" / "ledger.db")


if __name__ == "__main__":
    unittest.main()
