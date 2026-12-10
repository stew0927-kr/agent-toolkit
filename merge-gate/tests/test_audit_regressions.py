"""Regression tests from the 1st cross-audit (security / contract fixes)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import GitRepoTestCase, run_git

from merge_gate.config import ConfigError, load_config
from merge_gate.diff_guard import (
    SECRET_PATTERNS,
    analyze,
    check_path,
    collect_diff,
    parse_unified_diff,
    scan_secrets,
)
from merge_gate.evaluator import load_test_report, summary_from_report
from merge_gate.gitutils import GitError, run_git as run_git_util
from merge_gate.isolation import run_isolated


def make_diff(path: str, lines: list[str], new_file: bool = False) -> bytes:
    head = [f"diff --git a/{path} b/{path}"]
    if new_file:
        head.append("new file mode 100644")
    head += ["--- /dev/null" if new_file else f"--- a/{path}", f"+++ b/{path}", "@@ -0,0 +1,%d @@" % len(lines)]
    return ("\n".join(head + ["+" + line for line in lines]) + "\n").encode()


class FixtureWildcardTests(unittest.TestCase):
    def test_catch_all_fixture_patterns_rejected(self):
        for pattern in ("**", "*", "**/*", "**/**"):
            with self.subTest(pattern):
                with self.assertRaises(ConfigError):
                    load_config(overrides={"fixture_paths": [pattern]})

    def test_invalid_glob_pattern_is_a_config_error(self):
        # A character-class typo used to escape as re.error (traceback, no exit
        # code contract); it is now a ConfigError -> exit 2 with the pattern named.
        for key in ("allow_paths", "deny_paths", "fixture_paths"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigError) as caught:
                    load_config(overrides={key: ["src/[z-a]/**"]})
                self.assertIn(key, str(caught.exception))

    def test_invalid_glob_in_config_file_is_a_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "merge-gate.json"
            path.write_text(json.dumps({"version": 1, "deny_paths": ["secrets/[9-1]"]}),
                            encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_named_fixture_directory_allowed(self):
        cfg = load_config(overrides={"fixture_paths": ["evals/cases/**"]})
        self.assertEqual(cfg["fixture_paths"], ["evals/cases/**"])


class GateConfigTests(GitRepoTestCase):
    def test_fixture_cannot_exempt_gate_config_or_done_file(self):
        self.write("merge-gate.json", json.dumps({"fixture_paths": ["**/merge-gate.json", "DONE.md"]}))
        self.write("DONE.md", "DONE: x\nEVIDENCE: README.md\nKEY = 'AKIA" + "B" * 16 + "'\n")
        changes, source = collect_diff(self.repo, paths=["merge-gate.json", "DONE.md"])
        cfg = load_config(overrides={"fixture_paths": ["**/merge-gate.json", "DONE.md"]})
        report = analyze(changes, repo=self.repo, config=cfg, source=source)
        codes = [f.code for f in report.findings]
        self.assertIn("SECRET_AWS", codes)
        self.assertIn("GATE_CONFIG_CHANGED", codes)
        self.assertEqual(report.stats["fixtures"], 0)

    def test_regular_fixture_still_exempt_from_path_policy(self):
        self.write("evals/cases/secret.py", "KEY = 'AKIA" + "B" * 16 + "'\n")
        changes, source = collect_diff(self.repo, paths=["evals/cases/secret.py"])
        cfg = load_config(
            overrides={
                "allow_paths": ["src/**", "evals/**"],
                "fixture_paths": ["evals/cases/**"],
            }
        )
        report = analyze(changes, repo=self.repo, config=cfg, source=source)
        codes = [f.code for f in report.findings]
        # Path/size checks are exempt, but a leaked provider key is not.
        self.assertNotIn("PATH_NOT_ALLOWED", codes)
        self.assertIn("SECRET_AWS", codes)

    def test_fixture_outside_allow_paths_is_not_exempt(self):
        self.write("outside/fixture.py", "KEY = 'AKIA" + "B" * 16 + "'\n")
        changes, source = collect_diff(self.repo, paths=["outside/fixture.py"])
        cfg = load_config(
            overrides={"allow_paths": ["src/**"], "fixture_paths": ["outside/**"]}
        )
        report = analyze(changes, repo=self.repo, config=cfg, source=source)
        self.assertIn("PATH_NOT_ALLOWED", [f.code for f in report.findings])


class TestReportParsingTests(unittest.TestCase):
    def test_string_false_is_not_true(self):
        summary = summary_from_report({"passed": "false", "returncode": 1, "ran": 10})
        self.assertFalse(summary.passed)

    def test_string_true_accepted(self):
        summary = summary_from_report({"passed": "true", "returncode": 0, "ran": 3})
        self.assertTrue(summary.passed)

    def test_passed_true_with_failing_returncode_is_failure(self):
        summary = summary_from_report({"passed": True, "returncode": 1, "ran": 3})
        self.assertFalse(summary.passed)

    def test_bad_types_are_report_errors(self):
        for payload in (
            {"passed": "maybe"},
            {"passed": 2},
            {"failed": "many"},
            {"returncode": "abc"},
            {"ran": [1]},
            [1, 2, 3],
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ConfigError):
                    summary_from_report(payload)

    def test_load_report_rejects_array(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.json"
            path.write_text("[1,2,3]", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_test_report(path)


class BrokenEvalCaseTests(unittest.TestCase):
    def test_broken_case_json_is_a_config_error(self):
        from merge_gate.evalgate import _load_case_meta, run_eval

        with tempfile.TemporaryDirectory() as tmp:
            cases = Path(tmp) / "cases" / "c1"
            cases.mkdir(parents=True)
            (cases / "case.json").write_text("not json", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                _load_case_meta(cases)
            self.assertIn("c1", str(caught.exception))
            with self.assertRaises(ConfigError):
                run_eval(tmp)

    def test_case_root_must_be_object(self):
        from merge_gate.evalgate import _load_case_meta

        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp) / "cases" / "c2"
            case.mkdir(parents=True)
            (case / "case.json").write_text("[1,2]", encoding="utf-8")
            with self.assertRaises(ConfigError):
                _load_case_meta(case)


class IsolationRecordTests(unittest.TestCase):
    def test_non_object_isolation_report_is_config_error(self):
        from merge_gate.cli import _load_isolation_report

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "iso.json"
            for payload in ("[1,2,3]", "\"no\"", "3", "null"):
                path.write_text(payload, encoding="utf-8")
                with self.subTest(payload=payload):
                    with self.assertRaises(ConfigError):
                        _load_isolation_report(path)

    def test_executed_string_no_is_treated_as_not_run(self):
        from merge_gate.cli import _load_isolation_report

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "iso.json"
            path.write_text(json.dumps({"executed": "no"}), encoding="utf-8")
            self.assertIsNone(_load_isolation_report(path))

    def test_external_report_is_untrusted_by_default(self):
        from merge_gate.cli import _load_isolation_report

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "iso.json"
            path.write_text(
                json.dumps(
                    {
                        "executed": True,
                        "ok": True,
                        "layers": {"workdir": True, "env": True, "readonly": True, "state": True},
                    }
                ),
                encoding="utf-8",
            )
            result = _load_isolation_report(path)
            self.assertIsNotNone(result)
            self.assertFalse(result.trusted)
            trusted = _load_isolation_report(path, trusted=True)
            self.assertTrue(trusted.trusted)


class SecretDetectionTests(unittest.TestCase):
    def codes(self, text: str) -> list[str]:
        return [f.code for f in scan_secrets(text, "a.yaml", 1)]

    def test_unquoted_credentials(self):
        # 값은 조각으로 만든다 — 이 저장소의 diff에 진짜처럼 보이는 키를 남기지 않기 위해.
        fake = "hunter2" * 2
        self.assertIn("SECRET_GENERIC", self.codes("db_password: " + fake))
        self.assertIn("SECRET_GENERIC", self.codes("POSTGRES_PASSWORD=" + fake))
        self.assertIn("SECRET_GENERIC", self.codes("password = " + fake))

    def test_references_are_not_secrets(self):
        for line in (
            "password = os.environ['PW']",
            "password: self.password",
            "token = get_token()",
            "api_key = YOUR_API_KEY",
        ):
            with self.subTest(line):
                self.assertEqual(self.codes(line), [])

    def test_allowlist_pragma_does_not_hide_provider_keys(self):
        line = "KEY = 'AKIA" + "B" * 16 + "'  # pragma: allowlist secret"
        self.assertIn("SECRET_AWS", self.codes(line))


class EncodingTests(GitRepoTestCase):
    def test_utf16_file_reports_encoding_and_secret(self):
        self.write("utf16.py", ("AWS = \"AKIA" + "B" * 16 + "\"\n").encode("utf-16"))
        changes, source = collect_diff(self.repo, paths=["utf16.py"])
        report = analyze(changes, repo=self.repo, config=load_config(), source=source)
        codes = [f.code for f in report.findings]
        self.assertIn("ENCODING_UTF16", codes)
        self.assertIn("SECRET_AWS", codes)


class SymlinkTests(GitRepoTestCase):
    def _link(self, target: str, name: str) -> None:
        try:
            os.symlink(target, self.repo / name)
        except (OSError, NotImplementedError) as exc:  # Windows without developer mode
            self.skipTest(f"symlinks unavailable: {exc}")

    def test_committed_symlink_to_outside_is_critical(self):
        self._link("/etc/passwd", "leak.txt")
        changes, source = collect_diff(self.repo, paths=["leak.txt"])
        report = analyze(changes, repo=self.repo, config=load_config(), source=source)
        finding = next(f for f in report.findings if f.code == "SYMLINK_COMMITTED")
        self.assertEqual(finding.severity, "critical")
        self.assertEqual(finding.evidence, "/etc/passwd")

    def test_inside_symlink_is_major(self):
        self.write("real.py", "x = 1\n")
        self._link("real.py", "alias.py")
        changes, source = collect_diff(self.repo, paths=["alias.py"])
        report = analyze(changes, repo=self.repo, config=load_config(), source=source)
        finding = next(f for f in report.findings if f.code == "SYMLINK_COMMITTED")
        self.assertEqual(finding.severity, "major")


class PathTests(unittest.TestCase):
    def test_windows_drive_paths_escape(self):
        for path in ("C:/Windows/System32/x.dll", "C:\\evil\\x.py", "c:relative.py", "//server/share/x.py"):
            with self.subTest(path):
                codes = [f.code for f in check_path(path, ["**"], [])]
                self.assertIn("PATH_ESCAPE", codes)


class DiffSizeTests(GitRepoTestCase):
    def test_staged_diff_respects_byte_limit(self):
        self.write("big.txt", "x" * 5000 + "\n")
        self.stage()
        cfg = load_config(overrides={"max_patch_bytes": 100})
        with self.assertRaises(ConfigError):
            collect_diff(self.repo, staged=True, config=cfg)

    def test_paths_mode_does_not_read_over_block_limit(self):
        self.write("huge.bin", b"\x00" * 64)
        cfg = load_config(
            overrides={"max_file_bytes": 1, "max_file_bytes_block": 32}
        )
        changes, source = collect_diff(self.repo, paths=["huge.bin"], config=cfg)
        self.assertIsNone(changes[0].content)
        report = analyze(changes, repo=self.repo, config=cfg, source=source)
        self.assertIn("FILE_TOO_LARGE_BLOCK", [f.code for f in report.findings])


class GitErrorTests(unittest.TestCase):
    def test_missing_repo_is_reported_as_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(GitError) as caught:
                run_git_util(["status"], Path(tmp) / "nope")
            self.assertIn("repository path not found", str(caught.exception))


class IsolationHookTests(GitRepoTestCase):
    def test_sandbox_reads_windows_style_audit_event(self):
        """Windows flattens the argv list into one string before the audit event.

        With ``args[1]`` a string and ``executable == None`` the old extractor
        saw no program, so a non-Python child produced no ISO_GUARD_SCOPE note
        on windows-latest (ubuntu passed because the list survives there).
        """
        import importlib.util

        path = Path(__file__).resolve().parent.parent / "merge_gate" / "_sandbox" / "sitecustomize.py"
        spec = importlib.util.spec_from_file_location("merge_gate_sandbox_under_test", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)

        windows_event = (None, "cmd /c exit 0", None, {"PATH": "x"})
        self.assertEqual(module._audit_argv(windows_event), ["cmd", "/c", "exit", "0"])
        posix_event = (None, ["true"], None, None)
        self.assertEqual(module._audit_argv(posix_event), ["true"])
        quoted = (None, '"C:\\Program Files\\Python\\python.exe" -E probe.py', None, None)
        self.assertEqual(module._audit_argv(quoted)[:2],
                         ["C:\\Program Files\\Python\\python.exe", "-E"])
        self.assertFalse(module._looks_like_python(module._audit_argv(windows_event)[0]))
        self.assertTrue(module._looks_like_python(module._audit_argv(quoted)[0]))

    def test_write_outside_is_blocked_every_time(self):
        target = self.repo.parent / "merge-gate-outside.txt"
        self.addCleanup(lambda: target.unlink() if target.exists() else None)
        self.write(
            "probe.py",
            "import sys\n"
            f"target = {str(target)!r}\n"
            "for n in (1, 2):\n"
            "    try:\n"
            "        open(target, 'w').write(str(n))\n"
            "        print('write%d ALLOWED' % n)\n"
            "    except PermissionError:\n"
            "        print('write%d blocked' % n)\n"
            "print('Ran 7 tests in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" probe.py')
        outside = [v for v in result.violations if v["code"] == "ISO_WRITE_OUTSIDE"]
        self.assertEqual(len(outside), 2, result.violations)
        self.assertFalse(target.exists())

    def test_python_child_inherits_the_hook(self):
        target = self.repo.parent / "merge-gate-child.txt"
        self.addCleanup(lambda: target.unlink() if target.exists() else None)
        self.write(
            "child.py",
            "import subprocess, sys\n"
            f"target_path = {str(target)!r}\n"
            "code = f'open({target_path!r}, \"w\").write(\"x\")'\n"
            "proc = subprocess.run([sys.executable, '-c', code], capture_output=True)\n"
            "print('child rc', proc.returncode)\n"
            "print('Ran 1 test in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" child.py')
        self.assertFalse(target.exists(), "child process escaped the audit hook")
        self.assertTrue(any(v["code"] == "ISO_WRITE_OUTSIDE" for v in result.violations))

    def test_non_python_child_is_reported_as_scope_note(self):
        self.write(
            "shell_probe.py",
            "import os, subprocess\n"
            "cmd = ['cmd', '/c', 'exit', '0'] if os.name == 'nt' else ['true']\n"
            "subprocess.run(cmd)\n"
            "print('Ran 1 test in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" shell_probe.py')
        # Ordinary tools are outside the hook: visible, but not a state failure.
        self.assertTrue(result.layers.get("state"))
        self.assertTrue(any(f.code == "ISO_GUARD_SCOPE" for f in result.findings))
        self.assertTrue(any("L4 gap" in note for note in result.notes))

    def test_os_system_bypass_is_blocked(self):
        target = self.repo.parent / "merge-gate-os-system.txt"
        self.addCleanup(lambda: target.unlink() if target.exists() else None)
        self.write(
            "os_probe.py",
            "import os\n"
            f"target_path = {str(target)!r}\n"
            "try:\n"
            "    os.system(f'echo x > \"{target_path}\"')\n"
            "    print('os.system ALLOWED')\n"
            "except PermissionError:\n"
            "    print('os.system blocked')\n"
            "print('Ran 1 test in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" os_probe.py')
        self.assertFalse(target.exists())
        self.assertFalse(result.layers.get("state", True))
        self.assertTrue(any(f.code == "ISO_GUARD_GAP" for f in result.findings))

    def test_timeout_kills_process_tree(self):
        self.write(
            "hang.py",
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(300)'])\n"
            "time.sleep(300)\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" hang.py', timeout=1)
        self.assertEqual(result.error, "timeout")
        self.assertTrue(any(f.code == "ISO_TIMEOUT" for f in result.findings))

    def test_exec_family_is_blocked_and_gaps_the_state_layer(self):
        """audit A2 — os.exec*로 셸로 갈아타면 이후 쓰기는 감사되지 않는다."""
        self.write(
            "exec_probe.py",
            "import os, sys\n"
            "try:\n"
            "    os.execv(sys.executable, [sys.executable, '-c', 'pass'])\n"
            "    print('exec ALLOWED')\n"
            "except PermissionError:\n"
            "    print('exec blocked')\n"
            "print('Ran 1 test in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" exec_probe.py')
        self.assertFalse(result.layers.get("state", True), result.layers)
        self.assertTrue(
            any(f.code == "ISO_GUARD_GAP" and "exec" in f.message for f in result.findings),
            result.findings,
        )

    def test_python_isolated_flags_are_gaps(self):
        """audit A1 — `python -I`는 sitecustomize를 안 실으므로 훅이 없다."""
        self.write(
            "isolated_probe.py",
            "import subprocess, sys\n"
            "proc = subprocess.run([sys.executable, '-I', '-c', 'pass'], capture_output=True)\n"
            "print('child rc', proc.returncode)\n"
            "print('Ran 1 test in 0.01s')\n",
        )
        result = run_isolated(self.repo, f'"{sys.executable}" isolated_probe.py')
        self.assertFalse(result.layers.get("state", True), result.layers)
        self.assertTrue(
            any(f.code == "ISO_GUARD_GAP" and "isolated" in f.message for f in result.findings),
            result.findings,
        )


class HunklessPatchTests(unittest.TestCase):
    """audit A4 — hunk 헤더가 없는 --patch도 added line/시크릿/경로 검사를 건너뛰지 않는다."""

    def test_added_lines_without_hunk_header_are_scanned(self):
        patch = (
            b"--- a/leak.py\n"
            b"+++ b/leak.py\n"
            b"+password = 'hunter2hunter2'\n"
            b"+print('x')\n"
        )
        changes = parse_unified_diff(patch)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].path, "leak.py")
        self.assertEqual(changes[0].added, 2)
        report = analyze(changes, repo=".", config=load_config(None), source="patch:head")
        self.assertEqual(report.stats["added"], 2)
        self.assertTrue(
            any(f.code.startswith("SECRET") and f.path == "leak.py" for f in report.findings),
            report.findings,
        )

    def test_hunkless_patch_path_escape_is_reported(self):
        patch = (
            b"diff --git a/x b/x\n"
            b"--- a/x\n"
            b"+++ b/../../etc/passwd\n"
            b"+x\n"
        )
        changes = parse_unified_diff(patch)
        report = analyze(changes, repo=".", config=load_config(None), source="patch:head")
        self.assertTrue(any(f.code == "PATH_ESCAPE" for f in report.findings), report.findings)


class VersionCommandTests(unittest.TestCase):
    def test_version_subcommand(self):
        from merge_gate.cli import main

        self.assertEqual(main(["version"]), 0)


class TrustReportTests(GitRepoTestCase):
    def _run_check(self, *extra: str) -> dict:
        report = self.repo.parent / "report.json"
        self.write("DONE.md", "DONE: done\nEVIDENCE: README.md\n")
        from merge_gate.cli import main

        code = main(
            [
                "check",
                "--repo",
                str(self.repo),
                "--paths",
                "README.md",
                "--test-report",
                str(self._report_path()),
                "--isolation-report",
                str(self._isolation_path()),
                "--json",
                str(report),
                "--quiet",
                *extra,
            ]
        )
        return {"exit": code, **json.loads(report.read_text(encoding="utf-8"))}

    def _report_path(self) -> Path:
        path = self.repo.parent / "tests.json"
        path.write_text(json.dumps({"passed": True, "returncode": 0, "ran": 5}), encoding="utf-8")
        return path

    def _isolation_path(self) -> Path:
        path = self.repo.parent / "iso.json"
        path.write_text(
            json.dumps(
                {
                    "executed": True,
                    "ok": True,
                    "layers": {"workdir": True, "env": True, "readonly": True, "state": True},
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_external_reports_do_not_grant_trustworthy(self):
        result = self._run_check()
        self.assertTrue(result["merge_ready"])
        self.assertFalse(result["trustworthy"])

    def test_trust_report_flag_restores_trustworthy(self):
        result = self._run_check("--trust-report")
        self.assertTrue(result["trustworthy"])


if __name__ == "__main__":
    unittest.main()
