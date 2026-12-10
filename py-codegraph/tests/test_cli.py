"""CLI tests (T-CLI-01~09)."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import support
from py_codegraph.errors import FTS5Unavailable


class TestCli(unittest.TestCase):
    """T-CLI-01~09: round trips, exit codes, JSON and output hygiene."""

    def test_version_flag(self):
        """`--version` prints one line and exits 0 (all 13 tools share it)."""
        code, out, _err = support.run_main(["--version"])
        self.assertEqual(0, code)
        self.assertIn("py-codegraph", out)

    def test_round_trip(self):
        """T-CLI-01: init → update → explore through ``main``."""
        with support.temp_dir() as root:
            support.write(root, "a.py", "def load_config():\n    return 1\n")
            code, out, _err = support.run_main(["init", root])
            self.assertEqual(0, code)
            self.assertIn("init", out)
            code, out, _err = support.run_main(["update", root, "--json"])
            payload = json.loads(out)
            self.assertEqual(0, payload["report"]["added"])
            code, out, _err = support.run_main(["explore", "load_config",
                                                "--root", root, "--json"])
            self.assertEqual(0, code)
            self.assertEqual("load_config", json.loads(out)["hits"][0]["name"])

    def test_exit_code_table(self):
        """T-CLI-02: 0/1/2/3/4/5 each have a case."""
        with support.project({"a.py": "def f():\n    return 1\n",
                              "b.py": "import a\n"}) as root:
            self.assertEqual(0, support.run_main(["explore", "f", "--root", root])[0])
            self.assertEqual(2, support.run_main([])[0])
            self.assertEqual(2, support.run_main(["affected", "nope",
                                                  "--root", root])[0])
            support.write(root, "x.py", "import y\n")
            support.write(root, "y.py", "import x\n")
            support.run_main(["update", root])
            self.assertEqual(1, support.run_main(["cycles", "--root", root])[0])
        with support.temp_dir() as empty:
            self.assertEqual(4, support.run_main(["explore", "x", "--root", empty])[0])
            support.write(empty, "bad.db", "not a database at all")
            code = support.run_main(["explore", "x", "--root", empty,
                                     "--db", os.path.join(empty, "bad.db")])[0]
            self.assertEqual(3, code)
            with mock.patch("py_codegraph.db.probe_fts5",
                            side_effect=FTS5Unavailable("no fts5")):
                code = support.run_main(["init", empty,
                                         "--db", os.path.join(empty, "new.db")])[0]
            self.assertEqual(5, code)

    def test_json_single_document(self):
        """T-CLI-03: --json writes exactly one JSON document to stdout."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            code, out, err = support.run_main(["status", "--root", root, "--json"])
            self.assertEqual(0, code)
            payload = json.loads(out)
            self.assertIn("problems", payload)
            self.assertNotIn("py-codegraph:", out)
            self.assertTrue(all(line.startswith("py-codegraph:")
                                for line in err.splitlines() if line))

    def test_bad_arguments(self):
        """T-CLI-04: wrong usage exits 2."""
        code, _out, err = support.run_main(["explore"])
        self.assertEqual(2, code)
        self.assertIn("usage", err.lower())

    def test_missing_database(self):
        """T-CLI-05: explore without an index exits 4 with E_DB_MISSING."""
        with support.temp_dir() as root:
            code, _out, err = support.run_main(["explore", "x", "--root", root])
            self.assertEqual(4, code)
            self.assertIn("E_DB_MISSING", err)

    def test_require_hit(self):
        """T-CLI-06: --require-hit turns an empty result into exit 1."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            self.assertEqual(0, support.run_main(["explore", "zzz", "--root", root])[0])
            self.assertEqual(1, support.run_main(["explore", "zzz", "--root", root,
                                                  "--require-hit"])[0])

    def test_check_only(self):
        """T-CLI-07: update --check-only reports pending changes as exit 1."""
        with support.project({"a.py": "x = 1\n"}) as root:
            self.assertEqual(0, support.run_main(["update", root,
                                                  "--check-only"])[0])
            support.write(root, "a.py", "x = 2\n")
            self.assertEqual(1, support.run_main(["update", root,
                                                  "--check-only"])[0])

    def test_quiet(self):
        """T-CLI-08: --quiet suppresses stdout on success."""
        with support.project({"a.py": "x = 1\n"}) as root:
            code, out, _err = support.run_main(["status", "--root", root, "--quiet"])
            self.assertEqual(0, code)
            self.assertEqual("", out)

    def test_windows_launcher(self):
        """T-CLI-09: `.cmd`는 py -3를 먼저 쓰고, 모듈은 괄호 블록 밖에서 한 번만 부른다.

        `%*`를 `if (...)` 안에 넣으면 인자에 `)`나 `&`가 들어오는 순간 cmd 파서가
        문장을 잘못 끊는다(`--paths "src/(old)/a.py"`). 그래서 정확한 명령 문자열이
        아니라 "한 번만, 블록 밖에서"를 고정한다.
        """
        path = os.path.join(os.path.dirname(__file__), "..", "bin",
                            "py-codegraph.cmd")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn('set "PY=py -3"', text)   # py 런처를 먼저
        self.assertIn('set "PY=python"', text)  # 없으면 python
        invocations = [line.strip() for line in text.splitlines()
                       if "-m py_codegraph" in line]
        self.assertEqual(["%PY% -m py_codegraph %*"], invocations)


if __name__ == "__main__":
    unittest.main()
