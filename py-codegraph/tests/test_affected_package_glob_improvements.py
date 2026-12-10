"""py-codegraph 개선 회귀 테스트.

`affected --package`가 디렉터리 접두사를 SQL LIKE 와일드카드로 넘기던 문제.
`py_codegraph/`처럼 `_`가 든 디렉터리 이름은 `pyXcodegraph/…`까지 영향 범위에
끌어들였다.
"""

from __future__ import annotations

import json
import unittest

import support


class AffectedPackageGlobTests(unittest.TestCase):
    def test_underscore_directory_does_not_pull_in_sibling(self):
        files = {
            "my_pkg/__init__.py": "",
            "my_pkg/core.py": "def f():\n    return 1\n",
            "my_pkg/other.py": "def g():\n    return 2\n",
            "myXpkg/core.py": "def h(i):\n    return 3\n",
        }
        with support.project(files) as root:
            result = support.run_main(["affected", "my_pkg/core.py", "--root", root, "--package", "--json"])
            payload = json.loads(result[1])
            files_out = {item["file"] for item in payload["tests"] + payload["sources"]}
            seed = payload["targets"][0]["files"]
            self.assertIn("my_pkg/core.py", seed)
            self.assertIn("my_pkg/other.py", seed)
            self.assertNotIn("myXpkg/core.py", seed)
            self.assertNotIn("myXpkg/core.py", files_out)

    def test_percent_in_directory_name_is_literal(self):
        files = {
            "100%/a.py": "x = 1\n",
            "1000/b.py": "y = 2\n",
            "user/b.py": "z = 3\n",
        }
        with support.project(files) as root:
            result = support.run_main(["affected", "100%/a.py", "--root", root, "--package", "--json"])
            payload = json.loads(result[1])
            seed = payload["targets"][0]["files"]
            self.assertEqual(seed, ["100%/a.py"])

    def test_package_flag_still_collects_the_real_package(self):
        files = {
            "pkg/__init__.py": "",
            "pkg/a.py": "def a():\n    return 1\n",
            "pkg/sub/b.py": "def b():\n    return 2\n",
        }
        with support.project(files) as root:
            result = support.run_main(["affected", "pkg/a.py", "--root", root, "--package", "--json"])
            payload = json.loads(result[1])
            seed = set(payload["targets"][0]["files"])
            self.assertEqual(seed, {"pkg/__init__.py", "pkg/a.py", "pkg/sub/b.py"})


if __name__ == "__main__":
    unittest.main()
