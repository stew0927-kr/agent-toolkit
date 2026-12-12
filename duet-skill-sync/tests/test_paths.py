"""paths.py — 봉인·링크·순환·상한 (§15.6)."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

import support
from duet_skill_sync import paths
from duet_skill_sync.errors import InputError
from duet_skill_sync.models import Limits, Skip, SkipReason


def _names(items):
    out = []
    for item in items:
        if isinstance(item, Skip):
            out.append(("skip", str(item.reason)))
        else:
            out.append(("file", item[1]))
    return out


class PathTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def setUp(self):
        self.root = support.temp_root()
        (self.root / "rules").mkdir()
        (self.root / "rules" / "a.md").write_text("# a\n", encoding="utf-8")
        (self.root / "CLAUDE.md").write_text("# c\n", encoding="utf-8")

    def test_pa01_normal(self):
        resolved = paths.resolve_input(self.root, "rules/a.md")
        self.assertTrue(resolved.is_file())
        self.assertEqual(paths.rel_posix(self.root, resolved), "rules/a.md")

    def test_pa02_dotdot(self):
        with self.assertRaises(InputError) as ctx:
            paths.resolve_input(self.root, "../outside.md", must_exist=False)
        self.assertEqual(ctx.exception.code, "DSS-E002")

    def test_pa03_absolute(self):
        with self.assertRaises(InputError) as ctx:
            paths.resolve_input(self.root, "/etc/hostname", must_exist=False)
        self.assertEqual(ctx.exception.code, "DSS-E002")

    def test_pa04_prefix_sibling(self):
        sibling = Path(str(self.root) + "2")
        self.assertFalse(paths.is_within(self.root, sibling))
        self.assertTrue(paths.is_within(self.root, self.root / "rules"))

    def test_pa05_backslash(self):
        inside = paths.resolve_input(self.root, "rules/a.md")
        self.assertEqual(paths.rel_posix(self.root, inside), "rules/a.md")

    def test_pa06_other_volume(self):
        self.assertFalse(paths.is_within(self.root, Path("/")))
        with self.assertRaises(InputError):
            paths.rel_posix(self.root, Path("/tmp"))

    def test_pa07_normcase(self):
        self.assertEqual(paths.root_id(self.root), paths.root_id(Path(str(self.root) + "/")))

    def test_pa08_symlink_out_skip(self):
        outside = support.temp_root() / "out.md"
        outside.write_text("# out\n", encoding="utf-8")
        link = self.root / ".claude" / "skills" / "x" / "SKILL.md"
        link.parent.mkdir(parents=True)
        try:
            os.symlink(str(outside), str(link))
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        docs, skips = paths.iter_surface(self.root, limits=Limits())
        self.assertTrue(any(s.reason is SkipReason.SYMLINK_OUT for s in skips))
        self.assertFalse(any(d.rel_path.endswith("x/SKILL.md") for d in docs))

    def test_pa09_symlink_in(self):
        link = self.root / "rules" / "link.md"
        try:
            os.symlink(str(self.root / "rules" / "a.md"), str(link))
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        self.assertTrue(paths.is_within(self.root, link))
        self.assertTrue(paths.is_within(self.root, Path(os.path.realpath(str(link)))))
        seen = list(paths.iter_files(self.root, follow_symlinks=True))
        self.assertFalse(any(isinstance(i, Skip) and i.reason is SkipReason.SYMLINK_OUT
                             for i in seen))

    def test_pa10_cycle(self):
        loop = self.root / "rules" / "loop"
        try:
            os.symlink(str(self.root / "rules"), str(loop))
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        items = list(paths.iter_files(self.root, follow_symlinks=True))
        self.assertLess(len(items), 50)

    def test_pa11_depth(self):
        deep = self.root / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "d.md").write_text("x", encoding="utf-8")
        items = _names(paths.iter_files(self.root, limits=Limits(max_depth=1)))
        self.assertTrue(any(name == "skip" and reason == "depth" for name, reason in items))

    def test_pa12_count(self):
        for i in range(6):
            (self.root / "rules" / f"n{i}.md").write_text("x", encoding="utf-8")
        items = _names(paths.iter_files(self.root, limits=Limits(max_files=2)))
        self.assertTrue(any(name == "skip" and reason == "count" for name, reason in items))

    def test_pa13_size(self):
        (self.root / "rules" / "big.md").write_text("x" * 5000, encoding="utf-8")
        items = _names(paths.iter_files(self.root, limits=Limits(max_file_bytes=1000)))
        self.assertTrue(any(reason == "size" for name, reason in items))

    def test_pa14_binary(self):
        (self.root / "rules" / "bin.md").write_bytes(b"# t\n\x00\x01")
        docs, skips = paths.iter_surface(self.root, limits=Limits())
        self.assertTrue(any(s.reason is SkipReason.BINARY for s in skips))

    def test_pa15_total(self):
        for i in range(4):
            (self.root / "rules" / f"t{i}.md").write_text("x" * 400, encoding="utf-8")
        items = _names(paths.iter_files(self.root, limits=Limits(max_total_bytes=600)))
        self.assertTrue(any(reason == "size" for name, reason in items))

    def test_pa16_tests_excluded(self):
        tests_dir = self.root / "tests"
        tests_dir.mkdir()
        (tests_dir / "x.md").write_text("x", encoding="utf-8")
        rels = [i[1] for i in paths.iter_files(self.root) if not isinstance(i, Skip)]
        self.assertFalse(any(rel.startswith("tests/") for rel in rels))

    def test_pa17_include_tests(self):
        tests_dir = self.root / "tests"
        tests_dir.mkdir()
        (tests_dir / "x.md").write_text("x", encoding="utf-8")
        rels = [i[1] for i in paths.iter_files(self.root, limits=Limits(include_tests=True))
                if not isinstance(i, Skip)]
        self.assertTrue(any(rel.startswith("tests/") for rel in rels))

    def test_pa18_db_link(self):
        outside = support.temp_root() / "ledger.db"
        outside.write_text("", encoding="utf-8")
        link = self.root / "ledger.db"
        try:
            os.symlink(str(outside), str(link))
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        with self.assertRaises(InputError) as ctx:
            paths.check_db_path(link)
        self.assertEqual(ctx.exception.code, "DSS-E008")

    def test_pa19_long_path(self):
        deep = Path(self.root)
        name = "a" * 200
        for _ in range(6):
            deep = deep / name
        with self.assertRaises(InputError) as ctx:
            paths.rel_posix(self.root, deep)
        self.assertEqual(ctx.exception.code, "DSS-E010")

    def test_pa20_crlf_tree(self):
        (self.root / "rules" / "crlf.md").write_bytes("# t\r\n- a\r\n".encode("utf-8"))
        docs, _skips = paths.iter_surface(self.root, limits=Limits())
        doc = [d for d in docs if d.rel_path.endswith("crlf.md")][0]
        self.assertEqual(doc.eol, "crlf")
        self.assertIn("- a", doc.lines)


if __name__ == "__main__":
    unittest.main()
