import os
import stat as stat_mod
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cc_fire_bridge import paths
from cc_fire_bridge.errors import CfbError


class _FakeStat:
    def __init__(self, mode, **extra):
        self.st_mode = mode
        for key, value in extra.items():
            setattr(self, key, value)


class PathsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "root"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_pa01_root_id_stable(self):
        first = paths.root_id(self.root)
        self.assertEqual(first, paths.root_id(self.root))
        self.assertEqual(len(first), 16)

    def test_pa02_three_spellings(self):
        variants = [self.root, Path(str(self.root) + "/"),
                    Path(str(self.root) + "//.")]
        ids = {paths.root_id(p) for p in variants}
        self.assertEqual(len(ids), 1)

    def test_pa03_escape_dotdot(self):
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_input(self.root, "../x")
        self.assertEqual(ctx.exception.code, "CFB-E123")

    def test_pa04_missing_file(self):
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_input(self.root, "nope.txt")
        self.assertEqual(ctx.exception.code, "CFB-E101")

    def test_pa05_rel_posix(self):
        target = self.root / "a" / "b.txt"
        self.assertEqual(paths.rel_posix(self.root, target), "a/b.txt")

    def test_pa06_backslash_rejected(self):
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_input(self.root, "a\\b")
        self.assertEqual(ctx.exception.code, "CFB-E123")

    def test_pa07_sibling_not_within(self):
        sibling = self.tmp / "rootab"
        sibling.mkdir()
        self.assertFalse(paths.is_within(self.root, sibling))

    def test_pa08_symlink_file(self):
        target = self.root / "real.txt"
        target.write_text("x", encoding="utf-8")
        link = self.root / "link.txt"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크 권한 없음")
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_input(self.root, "link.txt", must_be_file=True)
        self.assertEqual(ctx.exception.code, "CFB-E119")

    def test_pa09_symlink_ancestor_output(self):
        real_dir = self.root / "real"
        real_dir.mkdir()
        link_dir = self.root / "linkdir"
        try:
            link_dir.symlink_to(real_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("디렉터리 링크 권한 없음")
        with self.assertRaises(CfbError) as ctx:
            paths.check_out_path(link_dir / "x.txt")
        self.assertEqual(ctx.exception.code, "CFB-E119")

    def test_pa10_directory_in_file_slot(self):
        (self.root / "d").mkdir()
        with self.assertRaises(CfbError) as ctx:
            paths.check_out_path(self.root / "d")
        self.assertEqual(ctx.exception.code, "CFB-E104")

    def test_pa11_forbid_within(self):
        with self.assertRaises(CfbError) as ctx:
            paths.check_out_path(self.root / "out.txt", forbid_within=self.root)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_pa12_missing_repo(self):
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_repo(self.tmp / "norepo")
        self.assertEqual(ctx.exception.code, "CFB-E106")

    def test_pa13_link_repo(self):
        real = self.tmp / "realrepo"
        real.mkdir()
        link = self.tmp / "linkrepo"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("디렉터리 링크 권한 없음")
        with self.assertRaises(CfbError) as ctx:
            paths.resolve_repo(link)
        self.assertEqual(ctx.exception.code, "CFB-E107")

    def test_pa14_head_via_files(self):
        git = self.root / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git / "refs" / "heads" / "main").write_text("b" * 40 + "\n",
                                                     encoding="utf-8")
        head, source, _dirty = paths.resolve_repo_head(self.root)
        self.assertEqual(head, "b" * 40)
        self.assertIn(source, ("files", "git"))

    def test_pa15_worktree_gitdir_file(self):
        gitdir = self.tmp / "gitdir"
        (gitdir / "refs" / "heads").mkdir(parents=True)
        (gitdir / "HEAD").write_text("ref: refs/heads/wt\n", encoding="utf-8")
        (gitdir / "refs" / "heads" / "wt").write_text("c" * 40 + "\n",
                                                      encoding="utf-8")
        (self.root / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        head, _source, _dirty = paths.resolve_repo_head(self.root)
        self.assertEqual(head, "c" * 40)

    def test_pa16_packed_refs(self):
        git = self.root / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git / "packed-refs").write_text(
            "# pack-refs with: peeled\n" + "d" * 40 + " refs/heads/main\n",
            encoding="utf-8")
        head, _source, _dirty = paths.resolve_repo_head(self.root)
        self.assertEqual(head, "d" * 40)

    def test_pa17_stat_without_attributes(self):
        st = os.lstat(self.root)
        self.assertFalse(paths.is_reparse_point(st))

    def test_pa18_junction_mock(self):
        original = paths._lstat

        def fake_lstat(path):
            return _FakeStat(stat_mod.S_IFDIR | 0o755, st_file_attributes=0x400,
                             st_reparse_tag=0xA000000C)

        paths._lstat = fake_lstat
        try:
            self.assertTrue(paths.is_junction(self.root))
            with self.assertRaises(CfbError) as ctx:
                paths.resolve_repo(self.root)
            self.assertEqual(ctx.exception.code, "CFB-E107")
        finally:
            paths._lstat = original


if __name__ == "__main__":
    unittest.main()
