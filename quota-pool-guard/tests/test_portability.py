"""T-W01~T-W14 — Windows/Linux 이식성(§13)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support
from support import PROJECT_ROOT, LedgerTest

PACKAGE = PROJECT_ROOT / "quota_pool_guard"


def _package_sources() -> list[Path]:
    return sorted(path for path in PACKAGE.glob("*.py"))


class PortabilityTest(LedgerTest):
    def test_w01_out_file_lf_only(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000)
        out = self.tmp / "report.md"
        code, stdout, stderr = support.cli(
            "report", "--out", str(out), "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 0, stderr)
        data = out.read_bytes()
        self.assertNotIn(b"\r\n", data)
        self.assertTrue(data)

    def test_w02_realpath_normalizes(self) -> None:
        folder = self.tmp / "sub"
        folder.mkdir()
        target = folder / "file.jsonl"
        target.write_text("{}\n", encoding="utf-8", newline="\n")
        tricky = folder / ".." / "sub" / "." / "file.jsonl"
        self.assertEqual(os.path.realpath(str(tricky)), os.path.realpath(str(target)))
        link = self.tmp / "dirlink"
        try:
            os.symlink(str(folder), str(link))
        except (OSError, NotImplementedError):
            link = None
        if link is not None:
            self.assertEqual(
                os.path.realpath(str(link / "file.jsonl")), os.path.realpath(str(target))
            )

    def test_w03_python_runs_scripts(self) -> None:
        script = self.tmp / "probe.py"
        script.write_text("import sys\nprint(sys.argv[0])\n", encoding="utf-8", newline="\n")
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", str(script)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("probe.py", completed.stdout)
        self.assertTrue(Path(sys.executable).name.lower().startswith("python"))

    def test_w04_cp949_parent_pipe(self) -> None:
        self.open_ledger()
        environ = dict(os.environ)
        environ.update({
            "PYTHONPATH": str(PROJECT_ROOT),
            "PYTHONIOENCODING": "cp949",
            "PYTHONUTF8": "0",
        })
        completed = subprocess.run(
            [sys.executable, "-m", "quota_pool_guard", "--json", "snapshot", "--list",
             "--db", str(self.config.db_path)],
            cwd=str(self.tmp), env=environ, capture_output=True, timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", "replace"))
        text = completed.stdout.decode("utf-8")
        self.assertIn("qpg-cli/1", text)

    def test_w05_gitattributes(self) -> None:
        text = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("* text=auto eol=lf", text)
        self.assertIn("*.cmd text eol=crlf", text)

    def test_w06_symlink_seal(self) -> None:
        from quota_pool_guard.errors import InputError
        from quota_pool_guard.ingest import seal

        real = self.tmp / "real.jsonl"
        real.write_text("{}\n", encoding="utf-8", newline="\n")
        link = self.tmp / "link.jsonl"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        with self.assertRaises(InputError) as caught:
            seal(link)
        self.assertEqual(caught.exception.code, "QPG-E311")
        self.assertEqual(seal(real), Path(os.path.realpath(real)))

    def test_w07_long_path(self) -> None:
        from quota_pool_guard.ingest import seal

        folder = self.tmp
        name = "a" * 60
        for _ in range(4):
            folder = folder / name
        folder.mkdir(parents=True)
        target = folder / "audit.jsonl"
        target.write_text("{}\n", encoding="utf-8", newline="\n")
        self.assertGreater(len(str(target)), 250)
        sealed = seal(target)
        self.assertTrue(str(sealed).endswith("audit.jsonl"))

    def test_w08_monotonic_only_in_cli(self) -> None:
        hits = []
        for path in _package_sources():
            text = path.read_text(encoding="utf-8")
            if "time.monotonic" in text:
                hits.append(path.name)
        self.assertEqual(hits, ["cli.py"])

    def test_w09_no_manual_path_joins(self) -> None:
        for path in _package_sources():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("os.sep", text, path.name)
            self.assertNotIn('"\\\\"', text, path.name)

    def test_w10_time_time_only_in_clock(self) -> None:
        hits = []
        for path in _package_sources():
            text = path.read_text(encoding="utf-8")
            if "time.time(" in text:
                hits.append(path.name)
        self.assertEqual(hits, ["clock.py"])

    def test_w11_no_network_imports(self) -> None:
        banned = ("urllib", "socket", "requests", "http.client", "httpx", "aiohttp")
        for path in _package_sources():
            text = path.read_text(encoding="utf-8")
            for name in banned:
                self.assertNotIn(f"import {name}", text, f"{path.name}: {name}")

    def test_w12_no_assert_statements(self) -> None:
        import re

        pattern = re.compile(r"^\s*assert\s", re.MULTILINE)
        for path in _package_sources():
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(pattern.search(text), path.name)

    def test_w13_writes_use_newline(self) -> None:
        import re

        for path in _package_sources():
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ".write_text(" in line and "newline=" not in line:
                    raise AssertionError(f"{path.name}:{number} newline 누락")
                if re.search(r'open\([^)]*"w"', line) and "newline=" not in line:
                    raise AssertionError(f"{path.name}:{number} open(w) newline 누락")

    def test_w14_pool_case_sensitive(self) -> None:
        from quota_pool_guard.errors import UsageError
        from quota_pool_guard.models import Pool

        with self.assertRaises(UsageError) as caught:
            Pool.parse("CC-Interactive")
        self.assertEqual(caught.exception.code, "QPG-E111")


if __name__ == "__main__":
    unittest.main()
