import tempfile
import unittest
from pathlib import Path

from merge_gate.config import ConfigError, load_config
from merge_gate.diff_guard import (
    FileChange,
    analyze,
    check_encoding,
    collect_diff,
    parse_unified_diff,
    scan_secrets,
)

from tests.helpers import GitRepoTestCase


def make_diff(path: str, lines: list[str], status: str = "modified", old: str | None = None) -> bytes:
    old_path = old or path
    header = [f"diff --git a/{old_path} b/{path}"]
    if status == "added":
        header.append("new file mode 100644")
        header.append("--- /dev/null")
    elif status == "deleted":
        header.append("deleted file mode 100644")
        header.append(f"--- a/{old_path}")
    else:
        header.append(f"--- a/{old_path}")
    if status == "deleted":
        header.append("+++ /dev/null")
    else:
        header.append(f"+++ b/{path}")
    body = [f"@@ -1,1 +1,{len(lines)} @@"]
    body.extend("+" + line for line in lines)
    return ("\n".join(header + body) + "\n").encode("utf-8")


class DiffParseTests(unittest.TestCase):
    def test_parse_modified(self):
        changes = parse_unified_diff(make_diff("src/app.py", ["a", "b"]))
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].path, "src/app.py")
        self.assertEqual(changes[0].status, "modified")
        self.assertEqual(changes[0].added, 2)
        self.assertEqual(changes[0].added_lines[0], (1, "a"))

    def test_parse_added_and_deleted(self):
        diff = make_diff("new.py", ["x"], status="added") + make_diff("old.py", [], status="deleted")
        changes = parse_unified_diff(diff)
        self.assertEqual([c.status for c in changes], ["added", "deleted"])

    def test_parse_rename(self):
        diff = (
            "diff --git a/src/old.py b/src/new.py\n"
            "similarity index 100%\n"
            "rename from src/old.py\n"
            "rename to src/new.py\n"
        ).encode()
        changes = parse_unified_diff(diff)
        self.assertEqual(changes[0].status, "renamed")
        self.assertEqual(changes[0].path, "src/new.py")
        self.assertEqual(changes[0].old_path, "src/old.py")

    def test_parse_binary(self):
        diff = (
            "diff --git a/img.png b/img.png\n"
            "index 111..222 100644\n"
            "Binary files a/img.png and b/img.png differ\n"
        ).encode()
        self.assertTrue(parse_unified_diff(diff)[0].binary)

    def test_parse_path_with_spaces(self):
        diff = (
            "diff --git a/docs/my file.md b/docs/my file.md\n"
            "--- a/docs/my file.md\n"
            "+++ b/docs/my file.md\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        ).encode()
        self.assertEqual(parse_unified_diff(diff)[0].path, "docs/my file.md")

    def test_parse_korean_path(self):
        diff = (
            "diff --git a/docs/한글.md b/docs/한글.md\n"
            "--- a/docs/한글.md\n"
            "+++ b/docs/한글.md\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        ).encode("utf-8")
        self.assertEqual(parse_unified_diff(diff)[0].path, "docs/한글.md")

    def test_hunk_line_numbers(self):
        diff = (
            "diff --git a/a.py b/a.py\n"
            "--- a/a.py\n"
            "+++ b/a.py\n"
            "@@ -10,3 +10,4 @@\n"
            " ctx\n"
            "-old\n"
            "+new1\n"
            "+new2\n"
            " ctx2\n"
        ).encode()
        change = parse_unified_diff(diff)[0]
        self.assertEqual(change.added_lines, [(11, "new1"), (12, "new2")])
        self.assertEqual(change.deleted, 1)


class CollectDiffTests(GitRepoTestCase):
    def test_collect_staged(self):
        self.write("src/app.py", "print('a')\n")
        self.stage()
        changes, source = collect_diff(self.repo, staged=True)
        self.assertEqual(source, "staged")
        self.assertEqual(changes[0].path, "src/app.py")
        self.assertEqual(changes[0].status, "added")

    def test_collect_range(self):
        self.write("src/app.py", "print('a')\n")
        self.stage()
        self.commit("add app")
        self.write("src/app.py", "print('b')\n")
        self.stage()
        self.commit("change app")
        changes, source = collect_diff(self.repo, range_spec="HEAD~1..HEAD")
        self.assertTrue(source.startswith("range:"))
        self.assertEqual(changes[0].path, "src/app.py")
        self.assertEqual(changes[0].added, 1)
        self.assertEqual(changes[0].deleted, 1)

    def test_collect_paths(self):
        self.write("src/app.py", "one\ntwo\n")
        self.stage()
        self.commit("add app")
        self.write("src/app.py", "one\ntwo\nthree\n")
        changes, source = collect_diff(self.repo, paths=["src/app.py"])
        self.assertTrue(source.startswith("paths:"))
        self.assertEqual(changes[0].status, "modified")
        self.assertEqual(changes[0].added, 3)

    def test_collect_patch_file(self):
        patch = self.repo / "change.diff"
        patch.write_bytes(make_diff("src/app.py", ["hello"]))
        changes, source = collect_diff(self.repo, patch_path=patch)
        self.assertTrue(source.startswith("patch:"))
        self.assertEqual(changes[0].path, "src/app.py")

    def test_collect_requires_one_source(self):
        with self.assertRaises(ConfigError):
            collect_diff(self.repo)

    def test_collect_patch_missing(self):
        with self.assertRaises(ConfigError):
            collect_diff(self.repo, patch_path=self.repo / "nope.diff")

    def test_deleted_file_detected(self):
        self.write("old.py", "x\n")
        self.stage()
        self.commit("add old")
        (self.repo / "old.py").unlink()
        self.stage()
        changes, _ = collect_diff(self.repo, staged=True)
        self.assertEqual(changes[0].status, "deleted")


class ScopeTests(GitRepoTestCase):
    def _analyze(self, diff: bytes, **config):
        changes = parse_unified_diff(diff)
        cfg = load_config(overrides=config)
        return analyze(changes, repo=self.repo, config=cfg, source="patch:x", content_root=self.repo)

    def test_allow_and_deny(self):
        report = self._analyze(
            make_diff("src/app.py", ["ok"]),
            allow_paths=["src/**", "DONE.md"],
            deny_paths=["secrets/**"],
        )
        self.assertEqual([f.code for f in report.findings], [])

    def test_deny_wins(self):
        report = self._analyze(
            make_diff("secrets/key.txt", ["x"]),
            allow_paths=["**"],
            deny_paths=["secrets/**"],
        )
        self.assertIn("PATH_DENIED", [f.code for f in report.findings])
        self.assertEqual(report.findings[0].severity, "critical")

    def test_not_allowed(self):
        report = self._analyze(
            make_diff("infra/prod.tf", ["x"]),
            allow_paths=["src/**"],
            deny_paths=[],
        )
        self.assertIn("PATH_NOT_ALLOWED", [f.code for f in report.findings])

    def test_path_escape(self):
        report = self._analyze(make_diff("../evil.py", ["x"]), allow_paths=["**"], deny_paths=[])
        self.assertIn("PATH_ESCAPE", [f.code for f in report.findings])

    def test_rename_old_path_checked(self):
        diff = (
            "diff --git a/secrets/key.txt b/src/key.txt\n"
            "similarity index 100%\n"
            "rename from secrets/key.txt\n"
            "rename to src/key.txt\n"
        ).encode()
        report = self._analyze(diff, allow_paths=["src/**"], deny_paths=["secrets/**"])
        self.assertIn("PATH_DENIED", [f.code for f in report.findings])

    def test_conflict_marker(self):
        report = self._analyze(make_diff("src/app.py", ["<<<<<<< HEAD", "ours", ">>>>>>> branch"]), allow_paths=["**"], deny_paths=[])
        self.assertIn("MERGE_CONFLICT_MARKER", [f.code for f in report.findings])

    def test_no_changes(self):
        report = analyze([], repo=self.repo, config=load_config(), source="patch:x")
        self.assertIn("NO_CHANGES", [f.code for f in report.findings])


class SecretTests(unittest.TestCase):
    def _codes(self, text: str) -> list[str]:
        return [f.code for f in scan_secrets(text, "a.py", 1)]

    def test_each_provider(self):
        cases = {
            "SECRET_OPENAI": "key = 'sk-proj-" + "A" * 40 + "'",
            "SECRET_GITHUB": "token = 'ghp_" + "a" * 36 + "'",
            "SECRET_AWS": "aws = 'AKIA" + "B" * 16 + "'",
            "SECRET_PRIVATE_KEY": "-----BEGIN RSA PRIVATE KEY-----",  # pragma: allowlist secret
            "SECRET_GOOGLE": "key = 'AIza" + "C" * 35 + "'",
            "SECRET_SLACK": "token = 'xoxb-" + "1" * 12 + "'",
            "SECRET_STRIPE": "key = 'sk_live_" + "d" * 24 + "'",
            "SECRET_JWT": "auth = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijkl'",  # pragma: allowlist secret
            "SECRET_GENERIC": "password = 'supersecretvalue123'",  # pragma: allowlist secret
        }
        for expected, line in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, self._codes(line))

    def test_generic_skipped_when_specific_matches(self):
        codes = self._codes("sk-proj-" + "A" * 40)
        self.assertIn("SECRET_OPENAI", codes)
        self.assertNotIn("SECRET_GENERIC", codes)

    def test_placeholder_skipped(self):
        self.assertEqual(self._codes("api_key = 'your_api_key_here'"), [])
        self.assertEqual(self._codes("password = 'example_password'"), [])

    def test_allowlist_comment(self):
        line = "token = 'abcd1234efgh5678'  # pragma: allowlist secret"
        self.assertEqual(self._codes(line), [])

    def test_mask_shortens_evidence(self):
        findings = scan_secrets("sk-proj-" + "A" * 40, "a.py", 1)
        self.assertNotIn("A" * 20, findings[0].evidence or "")


class EncodingTests(unittest.TestCase):
    def test_invalid_utf8(self):
        findings = check_encoding(b"ok\n\xff\xfe bad\n", "a.py", {})
        self.assertEqual(findings[0].code, "ENCODING_INVALID_UTF8")
        self.assertEqual(findings[0].severity, "critical")

    def test_bom(self):
        findings = check_encoding(b"\xef\xbb\xbfhello\n", "a.py", {})
        self.assertIn("ENCODING_BOM", [f.code for f in findings])

    def test_utf16(self):
        findings = check_encoding("hello".encode("utf-16"), "a.py", {})
        self.assertEqual(findings[0].code, "ENCODING_UTF16")

    def test_mixed_eol(self):
        findings = check_encoding(b"a\r\nb\nc\r\n", "a.py", {})
        self.assertIn("ENCODING_MIXED_EOL", [f.code for f in findings])

    def test_crlf_only_is_clean(self):
        self.assertEqual(check_encoding(b"a\r\nb\r\n", "a.py", {}), [])

    def test_nul(self):
        findings = check_encoding(b"ab\x00cd", "a.py", {})
        self.assertEqual(findings[0].code, "ENCODING_NUL")

    def test_empty_is_clean(self):
        self.assertEqual(check_encoding(b"", "a.py", {}), [])


class AnomalyTests(GitRepoTestCase):
    def test_large_file_thresholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big.py").write_text("x" * 2000, encoding="utf-8")
            changes = parse_unified_diff(make_diff("big.py", ["x"]))
            cfg = load_config(overrides={"allow_paths": ["**"], "max_file_bytes": 1024, "max_file_bytes_block": 4096})
            report = analyze(changes, repo=root, config=cfg, source="patch:x", content_root=root)
            self.assertIn("FILE_TOO_LARGE", [f.code for f in report.findings])

    def test_huge_file_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big.py").write_text("x" * 5000, encoding="utf-8")
            changes = parse_unified_diff(make_diff("big.py", ["x"]))
            cfg = load_config(overrides={"allow_paths": ["**"], "max_file_bytes": 1024, "max_file_bytes_block": 2048})
            report = analyze(changes, repo=root, config=cfg, source="patch:x", content_root=root)
            self.assertIn("FILE_TOO_LARGE_BLOCK", [f.code for f in report.findings])

    def test_deletion_ratio(self):
        # build a patch with 50 deletions and 10 additions
        lines = ["diff --git a/src/a.py b/src/a.py", "--- a/src/a.py", "+++ b/src/a.py", "@@ -1,50 +1,10 @@"]
        lines += [f"-old {i}" for i in range(50)]
        lines += [f"+new {i}" for i in range(10)]
        diff = ("\n".join(lines) + "\n").encode()
        changes = parse_unified_diff(diff)
        cfg = load_config(overrides={"allow_paths": ["**"], "deletion_ratio_warn": 0.6})
        report = analyze(changes, repo=self.repo, config=cfg, source="patch:x")
        self.assertIn("DELETION_RATIO", [f.code for f in report.findings])

    def test_deleted_files_ratio(self):
        diff = b"".join(make_diff(f"src/a{i}.py", [], status="deleted") for i in range(4))
        cfg = load_config(overrides={"allow_paths": ["**"], "deleted_files_ratio_warn": 0.4})
        report = analyze(parse_unified_diff(diff), repo=self.repo, config=cfg, source="patch:x")
        self.assertIn("DELETED_FILES_RATIO", [f.code for f in report.findings])

    def test_trailing_whitespace(self):
        cfg = load_config(overrides={"allow_paths": ["**"]})
        report = analyze(parse_unified_diff(make_diff("src/a.py", ["hello   "])), repo=self.repo, config=cfg, source="patch:x")
        self.assertIn("TRAILING_WHITESPACE", [f.code for f in report.findings])


class ContentSourceTests(GitRepoTestCase):
    def test_staged_content_used_for_encoding(self):
        self.write("src/app.py", b"ok\n\xff\n")
        self.stage()
        changes, source = collect_diff(self.repo, staged=True)
        cfg = load_config(overrides={"allow_paths": ["**"]})
        report = analyze(changes, repo=self.repo, config=cfg, source=source)
        self.assertIn("ENCODING_INVALID_UTF8", [f.code for f in report.findings])

    def test_range_content_used(self):
        self.write("src/app.py", "ok\n")
        self.stage()
        self.commit("add")
        self.write("src/app.py", b"\xef\xbb\xbfok\nbom\n")
        self.stage()
        self.commit("bom")
        changes, source = collect_diff(self.repo, range_spec="HEAD~1..HEAD")
        report = analyze(changes, repo=self.repo, config=load_config(), source=source)
        self.assertIn("ENCODING_BOM", [f.code for f in report.findings])


if __name__ == "__main__":
    unittest.main()
