"""Windows/Linux 이식성 (§15.13 PT01~PT16)."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

import support
from duet_skill_sync import bundler, exporter, parser, paths, text as t
from duet_skill_sync.models import ExportOptions, GateMode, Target

NOW = support.NOW
IS_WIN = os.name == "nt"


class PortabilityTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def test_pt01_crlf(self):
        files = {"rules/a.md": b"# \xea\xb7\x9c\xeb\xaa\xa8\r\nMUST a. MUST b. MUST c.\r\n"}
        root = support.temp_root() / "pt01"
        (root / "rules").mkdir(parents=True)
        (root / "rules" / "a.md").write_bytes(files["rules/a.md"])
        (root / "CLAUDE.md").write_bytes(support.BASE_CLAUDE.encode("utf-8"))
        (root / "rules" / "refusals.md").write_bytes(support.BASE_REFUSALS.encode("utf-8"))
        surf = parser.parse_surface(root, policy=support.policy())
        doc = [d for d in surf.sources if d.rel_path == "rules/a.md"][0]
        self.assertEqual(doc.eol, "crlf")
        self.assertNotIn("\r", doc.text)

    def test_pt02_bom_same_lint(self):
        plain = support.case_root("pt02a", {"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"})
        bom_root = support.temp_root() / "pt02b"
        support.write(bom_root, {"CLAUDE.md": support.BASE_CLAUDE,
                                 "rules/refusals.md": support.BASE_REFUSALS})
        (bom_root / "rules" / "a.md").write_bytes(
            b"\xef\xbb\xbf" + "# t\nMUST a. MUST b. MUST c.\n".encode("utf-8"))
        _a, first = support.lint_of(plain)
        _b, second = support.lint_of(bom_root)
        self.assertEqual([(f.rule_id, f.preview) for f in first.findings],
                         [(f.rule_id, f.preview) for f in second.findings])

    def test_pt03_nfc_nfd(self):
        import unicodedata
        nfd = unicodedata.normalize("NFD", "규칙")
        surf = support.surface_of(support.case_root(
            "pt03", {"rules/a.md": f"# {nfd}\n- 정리한다.\n"}, False))
        self.assertIn(unicodedata.normalize("NFC", nfd), surf.rules[0].parsed.doc.text)

    def test_pt04_cp949_skip(self):
        root = support.temp_root() / "pt04"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS})
        (root / "rules" / "cp.md").write_bytes("# 한글\n- 정리한다.\n".encode("cp949"))
        surf = parser.parse_surface(root, policy=support.policy())
        self.assertTrue(any(str(s.reason) == "encoding" for s in surf.skipped))

    def test_pt05_cp949_allow(self):
        root = support.temp_root() / "pt05"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS})
        (root / "rules" / "cp.md").write_bytes("# 한글\n- 정리한다.\n".encode("cp949"))
        pol = support.policy(lint__allow_cp949=True)
        surf = parser.parse_surface(root, policy=pol)
        self.assertEqual(len(surf.sources), 3)
        self.assertEqual([d for d in surf.sources if d.rel_path == "rules/cp.md"][0].encoding,
                         "cp949")

    def test_pt06_relative_path(self):
        root = support.good_root()
        resolved = paths.resolve_input(root, os.path.join("rules", "refusals.md"))
        self.assertEqual(paths.rel_posix(root, resolved), "rules/refusals.md")

    def test_pt07_short_name(self):
        """`..`·`.`·상대 표기가 같은 트리로 접히는지(8.3 해소의 일반형)."""
        root = support.temp_root() / "pt07"
        (root / "a" / "b").mkdir(parents=True)
        (root / "a" / "b" / "f.md").write_text("# t\n", encoding="utf-8")
        dotted = root / "a" / ".." / "a" / "b" / "f.md"
        self.assertEqual(paths.rel_posix(root, dotted), "a/b/f.md")
        self.assertEqual(paths.norm_key(root / "a" / ".."), paths.norm_key(root))
        self.assertEqual(paths.root_id(root), paths.root_id(Path(str(root) + "/./")))
        if IS_WIN:  # pragma: no cover - Windows 러너에서만
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            ctypes.windll.kernel32.GetShortPathNameW(str(root), buf, 260)  # type: ignore[attr-defined]
            if buf.value:
                self.assertEqual(paths.root_id(Path(buf.value)), paths.root_id(root))

    def test_pt08_case_duplicate(self):
        """`normcase` 비교로 대소문자만 다른 같은 이름을 한 번만 읽는다."""
        if IS_WIN:
            self.skipTest("case-insensitive filesystem cannot hold a.md and A.md together")
        root = support.temp_root() / "pt08"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS,
                             "rules/a.md": "# a\n", "rules/A.md": "# A\n"})
        original = os.path.normcase
        os.path.normcase = lambda value: value.lower()  # type: ignore[assignment]
        try:
            surf = parser.parse_surface(root, policy=support.policy())
        finally:
            os.path.normcase = original  # type: ignore[assignment]
        self.assertEqual(len(surf.main_files), 1)
        self.assertEqual(len(surf.rules), 2)
        self.assertTrue(any(str(s.reason) == "duplicate_name" for s in surf.skipped))

    def test_pt09_long_path(self):
        deep = Path(support.temp_root())
        name = "d" * 60
        for _ in range(3):
            deep = deep / name
        deep.mkdir(parents=True)
        (deep / "a.md").write_text("# t\n", encoding="utf-8")
        rel = paths.rel_posix(Path(str(deep).split(name)[0]), deep / "a.md")
        self.assertIn("/", rel)
        self.assertLessEqual(len(rel), 1024)

    def test_pt10_symlink_skip(self):
        outside = support.temp_root() / "o.md"
        outside.write_text("# o\n", encoding="utf-8")
        root = support.temp_root() / "pt10"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS})
        (root / ".claude" / "skills" / "s").mkdir(parents=True)
        try:
            os.symlink(str(outside), str(root / ".claude" / "skills" / "s" / "SKILL.md"))
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        surf = parser.parse_surface(root, policy=support.policy())
        self.assertTrue(any(str(s.reason) == "symlink_out" for s in surf.skipped))

    def test_pt11_junction(self):
        """정션은 `islink()`로 잡히지 않는다 — reparse 비트 경로를 시뮬레이션한다."""
        root = support.temp_root() / "pt11"
        support.write(root, {"CLAUDE.md": support.BASE_CLAUDE,
                             "rules/refusals.md": support.BASE_REFUSALS,
                             ".claude/skills/j/SKILL.md": support.skill_md(
                                 "j", "## 하는 일\n- 정리한다.\n")})
        original_link = paths._is_link
        original_reason = paths.link_reason
        target = str(paths.canonical_root(root / ".claude" / "skills" / "j" / "SKILL.md"))
        paths._is_link = lambda p: str(p) == target or original_link(p)
        paths.link_reason = lambda p: (paths.SkipReason.REPARSE if str(p) == target
                                       else original_reason(p))
        try:
            _docs, skips = paths.iter_surface(root, limits=paths.Limits())
        finally:
            paths._is_link = original_link
            paths.link_reason = original_reason
        self.assertTrue(any(s.reason is paths.SkipReason.REPARSE for s in skips))
        st = os.stat_result((0o40777, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        self.assertFalse(paths.is_reparse_point(st))

    def test_pt12_utf8_stdout(self):
        root = support.good_root()
        code, out, err = support.run_cli(["--root", str(root), "--now", str(NOW), "lint",
                                          "--no-db"])
        self.assertEqual(code, 0)
        self.assertIn("억제", out)

    def test_pt13_cmd_launcher(self):
        cmd = Path(__file__).resolve().parents[1] / "bin" / "duet-skill-sync.cmd"
        data = cmd.read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertIn(b"-m duet_skill_sync", data)
        text = data.decode("ascii", errors="replace")
        self.assertIn('set "ROOT=%~dp0.."', text)
        self.assertIn("where py", text)

    def test_pt14_cmd_arguments(self):
        cmd = Path(__file__).resolve().parents[1] / "bin" / "duet-skill-sync.cmd"
        text = cmd.read_text(encoding="ascii", errors="replace")
        lines = [line.strip() for line in text.splitlines()]
        call_lines = [line for line in lines if "%PY%" in line and "%*" in line]
        self.assertTrue(call_lines)
        self.assertFalse(call_lines[0].startswith("rem"))
        self.assertIn("%PY% -m duet_skill_sync %*", text)

    def test_pt15_db_handles_closed(self):
        base = support.temp_root()
        root = support.good_root(base)
        db = base / "ledger.db"
        code, _out, _err = support.run_cli(["--root", str(root), "--db", str(db),
                                            "--now", str(NOW), "init"])
        self.assertEqual(code, 0)
        renamed = base / "moved.db"
        db.rename(renamed)
        self.assertTrue(renamed.is_file())

    def test_pt16_report_lf(self):
        base = support.temp_root()
        root = support.good_root(base)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        out = base / "bundle"
        bundler.build_bundle(surf, out, plan=plan, lint=lint, policy=support.policy(),
                             now=NOW)
        data = (out / "REPORT.md").read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"))


if __name__ == "__main__":
    unittest.main()
