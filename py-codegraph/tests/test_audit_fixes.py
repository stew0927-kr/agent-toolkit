"""Regression tests for the final-audit findings C-1~C-2 and M-1~M-9.

Each test names the audit item it locks down, so a regression points at the
report entry that explains the expected behaviour.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

import support
from py_codegraph import db
from py_codegraph.errors import IndexIncomplete
from py_codegraph.imports_resolve import submodule_imports
from py_codegraph.indexer import init_index
from py_codegraph.modmap import load_map
from py_codegraph.query import open_index
from py_codegraph.status import status


class TestCriticalFixes(unittest.TestCase):
    """C-1: multi-name relative imports; C-2: R11 stays module-level."""

    def test_multi_name_relative_import_targets_each_submodule(self):
        """T-IMP-19 (C-1): ``from . import a, b`` resolves both submodules."""
        files = {"pkg/__init__.py": "from . import core, util\n",
                 "pkg/core.py": "import pkg\n\ndef core_fn():\n    return 1\n",
                 "pkg/util.py": "def util_fn():\n    return 1\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                targets = {item["dst_file"] for item in submodule_imports(con)}
                paths = {row[0] for row in con.execute(
                    "SELECT relpath FROM files WHERE id IN (%s)"
                    % ",".join("?" for _ in targets), sorted(targets))}
            finally:
                con.close()
            self.assertEqual({"pkg/core.py", "pkg/util.py"}, paths)

    def test_multi_name_relative_import_affected_and_cycles(self):
        """T-CYC-10 (C-1): the package cycle is found and the importer listed."""
        files = {"pkg/__init__.py": "from . import core, util\n",
                 "pkg/core.py": "import pkg\n\ndef core_fn():\n    return 1\n",
                 "pkg/util.py": "def util_fn():\n    return 1\n"}
        with support.project(files) as root:
            code, out, _err = support.run_main(["cycles", "--root", root])
            self.assertEqual(1, code)
            self.assertIn("package_init", out)
            result = support.run_main(["affected", "pkg/core.py", "--root", root,
                                       "--json"])
            payload = __import__("json").loads(result[1])
            names = {item["file"] for item in payload["sources"]}
            self.assertIn("pkg/__init__.py", names)

    def test_single_name_relative_import_still_shared_edges(self):
        """C-1: the ``from . import core`` path is not double counted."""
        files = {"pkg/__init__.py": "from . import core\n",
                 "pkg/core.py": "import pkg\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = __import__("py_codegraph.cycles", fromlist=["x"]
                                    ).find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["total"])
            self.assertEqual(2, len(report["cycles"][0]["path"]))

    def test_bare_call_does_not_bind_to_method(self):
        """T-RES-24 (C-2): ``save()`` with only a method named save → no edge."""
        files = {"impl.py": "class Service:\n    def save(self):\n        return 1\n",
                 "caller.py": "def write():\n    return save()\n"}
        with support.project(files) as root:
            self.assertEqual([], [item for item in support.edges(root)
                                  if item[1] == "write"])
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_UNKNOWN_NAME", codes)
            result = support.run_main(["explore", "save", "--root", root, "--json"])
            payload = __import__("json").loads(result[1])
            self.assertEqual([], [hit["callers"] for hit in payload["hits"]
                                  if hit["callers"]])

    def test_bare_call_still_binds_module_level_function(self):
        """C-2 keeps the legitimate R11 case (module-level functions)."""
        files = {"lib.py": "def save():\n    return 1\n",
                 "caller.py": "def write():\n    return save()\n"}
        with support.project(files) as root:
            found = [item for item in support.edges(root) if item[1] == "write"]
            self.assertEqual("save", found[0][3])
            self.assertEqual("heuristic", found[0][5])


class TestStatusAndSchema(unittest.TestCase):
    """M-1, M-2 and M-3: gate trust for status/query commands."""

    def test_status_readonly_database_does_not_open_writer(self):
        """T-ST-11 (M-1): status keeps mode=ro and never opens rwc."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            calls = []
            original = db.connect

            def spy(path, **kwargs):
                calls.append(kwargs.get("readonly", False))
                return original(path, **kwargs)

            with mock.patch("py_codegraph.db.connect", side_effect=spy):
                report = status(root=root,
                                db_path=os.path.join(root, ".codegraph",
                                                     "codegraph.db"),
                                strict=True)
            self.assertTrue(report["ok"], report["problems"])
            self.assertTrue(calls)
            self.assertNotIn(False, calls)

    def test_status_readonly_filesystem(self):
        """T-ST-11 (M-1): a chmod-ed read-only index still passes --strict."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            directory = os.path.join(root, ".codegraph")
            database = os.path.join(directory, "codegraph.db")
            os.chmod(database, 0o444)
            os.chmod(directory, 0o555)
            try:
                code, out, err = support.run_main(["status", "--strict",
                                                   "--root", root])
            finally:
                os.chmod(directory, 0o755)
                os.chmod(database, 0o644)
            self.assertEqual(0, code, out + err)
            self.assertNotIn("S_FTS_MISMATCH", out)

    def test_status_fts_mismatch_still_detected_readonly(self):
        """T-ST-11 (M-1): the read-only check still notices a stale FTS."""
        with support.project({"a.py": "def visible():\n    return 1\n"}) as root:
            con = support.connect(root, readonly=False)
            con.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('delete-all')")
            con.close()
            report = status(root=root, db_path=os.path.join(root, ".codegraph",
                                                            "codegraph.db"))
            codes = {item["code"] for item in report["problems"]}
            self.assertIn("S_FTS_MISMATCH", codes)

    def test_query_rejects_tampered_schema_version(self):
        """T-DB-08 (M-2): queries exit 4 on a foreign schema version."""
        with support.project({"a.py": "class Engine:\n    pass\n"}) as root:
            con = support.connect(root, readonly=False)
            db.write_meta(con, "schema_version", 99)
            con.close()
            for argv in (["explore", "Engine"], ["cycles"], ["affected", "a.py"]):
                code, _out, err = support.run_main(argv + ["--root", root])
                self.assertEqual(4, code, argv)
                self.assertIn("E_DB_SCHEMA", err)

    def test_query_rejects_missing_tables(self):
        """T-DB-08 (M-2): a dropped table is E_DB_SCHEMA, not a silent answer."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            con = support.connect(root, readonly=False)
            con.execute("DROP TABLE edges")
            con.close()
            code, _out, err = support.run_main(["explore", "f", "--root", root])
            self.assertEqual(4, code)
            self.assertIn("E_DB_SCHEMA", err)
            code, out, _err = support.run_main(["status", "--strict", "--root",
                                                root])
            self.assertEqual(1, code)
            self.assertIn("S_SCHEMA_MISMATCH", out)

    def test_failed_init_is_reported_incomplete(self):
        """T-INC-13 (M-3): a failed init cannot pass the gates."""
        with support.temp_dir() as root:
            support.write(root, "a.py", "def f():\n    return 1\n")
            with mock.patch("py_codegraph.indexer._extract",
                            side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    init_index(root)
            code, out, _err = support.run_main(["status", "--strict", "--root",
                                                root])
            self.assertEqual(1, code)
            self.assertIn("S_INDEX_INCOMPLETE", out)
            code, _out, err = support.run_main(["cycles", "--root", root])
            self.assertEqual(4, code)
            self.assertIn("E_INDEX_INCOMPLETE", err)
            support.run_main(["update", root])
            code, _out, _err = support.run_main(["status", "--strict", "--root",
                                                 root])
            self.assertEqual(0, code)

    def test_index_refuses_incomplete_build(self):
        """T-INC-13 (M-3): ``open_index`` raises for a half-built index."""
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            db.write_meta(con, "build_state", "building")
            con.close()
            with self.assertRaises(IndexIncomplete):
                open_index(root)


    def test_status_reports_scan_warnings(self):
        """m-10: scanner warnings are counted in status.warnings."""
        with support.temp_dir() as outer:
            support.write(outer, "outside/secret.py", "x = 1\n")
            root = os.path.join(outer, "proj")
            os.makedirs(root)
            support.write(root, "a.py", "x = 1\n")
            os.symlink(os.path.join(outer, "outside", "secret.py"),
                       os.path.join(root, "link.py"))
            init_index(root)
            report = status(root=root, db_path=os.path.join(
                root, ".codegraph", "codegraph.db"))
            self.assertIn("W_SYMLINK_ESCAPE: 1", report["warnings"])

    def test_resolve_limit_marks_degraded(self):
        """W_RESOLVE_DEGRADED is written when the node limit is exceeded."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            code, _out, _err = support.run_main(["update", root,
                                                 "--resolve-limit", "1"])
            self.assertEqual(0, code)
            report = status(root=root, db_path=os.path.join(
                root, ".codegraph", "codegraph.db"))
            codes = {item["code"] for item in report["problems"]}
            self.assertIn("W_RESOLVE_DEGRADED", codes)

    def test_no_tests_excludes_test_files(self):
        """m-5: --no-tests drops test files from the scan entirely."""
        with support.temp_dir() as root:
            support.write(root, "a.py", "def f():\n    return 1\n")
            support.write(root, "tests/test_a.py", "def test_x():\n    pass\n")
            code, _out, _err = support.run_main(["init", root, "--no-tests"])
            self.assertEqual(0, code)
            con = support.connect(root)
            try:
                relpaths = [row[0] for row in con.execute(
                    "SELECT relpath FROM files ORDER BY relpath")]
            finally:
                con.close()
            self.assertEqual(["a.py"], relpaths)
            code, out, _err = support.run_main(["status", "--strict", "--root",
                                                root])
            self.assertEqual(0, code, out)
            self.assertNotIn("W_UNINDEXED_RATIO", out)


class TestRootsAndScaling(unittest.TestCase):
    """M-4: explicit root; M-5: iterative cycle path."""

    def test_explicit_root_skips_parent_index(self):
        """T-CLI-10 (M-4): ``init <subdir>`` never indexes the parent."""
        with support.temp_dir() as outer:
            support.write(outer, "top.py", "x = 1\n")
            support.write(outer, "inner/only.py", "def f():\n    return 1\n")
            code, _out, _err = support.run_main(["init", outer])
            self.assertEqual(0, code)
            code, _out, _err = support.run_main(["init", os.path.join(outer,
                                                                      "inner")])
            self.assertEqual(0, code)
            self.assertTrue(os.path.isdir(os.path.join(outer, "inner",
                                                       ".codegraph")))
            inner = open_index(os.path.join(outer, "inner"))
            try:
                files = [row[0] for row in inner.con.execute(
                    "SELECT relpath FROM files ORDER BY relpath")]
            finally:
                inner.close()
            self.assertEqual(["only.py"], files)

    def test_large_scc_path_without_recursion(self):
        """T-CYC-11 (M-5): a 2,000-module cycle yields one path, no crash."""
        with support.temp_dir() as root:
            support.write(root, "m/__init__.py", "")
            count = 2000
            for index in range(count):
                support.write(root, "m/m%d.py" % index,
                              "import m.m%d\nVALUE=%d\n"
                              % ((index + 1) % count, index))
            init_index(root)
            con = support.connect(root)
            try:
                from py_codegraph.cycles import find_cycles
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["total"])
            self.assertEqual(count, len(report["cycles"][0]["path"]))
            self.assertEqual(1, report["counts"]["hard"])


class TestAffectedAndStars(unittest.TestCase):
    """M-6: symbol-level affected; M-7: star reexports."""

    def test_symbol_targets_do_not_cross_contaminate(self):
        """T-AFF-13 (M-6): ``a.f1`` and ``a.f2`` reach different callers."""
        files = {"a.py": "def f1():\n    return 1\n\ndef f2():\n    return 2\n",
                 "b.py": "from a import f1\n\ndef use_b():\n    return f1()\n",
                 "c.py": "from a import f2\n\ndef use_c():\n    return f2()\n"}
        with support.project(files) as root:
            import json
            first = support.run_main(["affected", "a.f1", "--root", root, "--json"])
            second = support.run_main(["affected", "a.f2", "--root", root, "--json"])
            whole = support.run_main(["affected", "a.py", "--root", root, "--json"])
            first_names = {item["file"] for item in
                           json.loads(first[1])["sources"]}
            second_names = {item["file"] for item in
                            json.loads(second[1])["sources"]}
            whole_names = {item["file"] for item in json.loads(whole[1])["sources"]}
            self.assertEqual({"b.py"}, first_names)
            self.assertEqual({"c.py"}, second_names)
            self.assertEqual({"b.py", "c.py"}, whole_names)

    def test_star_import_follows_reexport_and_all(self):
        """T-RES-25 (M-7): ``import *`` resolves reexports and honours __all__."""
        files = {"pkg/__init__.py": "__all__ = ['Engine']\n"
                                    "from .core import Engine\n"
                                    "from .other import Hidden\n",
                 "pkg/core.py": "class Engine:\n    def run(self):\n"
                                "        return 1\n",
                 "pkg/other.py": "class Hidden:\n    pass\n",
                 "starter.py": "from pkg import *\n\ndef boot():\n"
                               "    return Engine()\n",
                 "hidden.py": "from pkg import *\n\ndef bad():\n"
                              "    return Hidden()\n"}
        with support.project(files) as root:
            found = [item for item in support.edges(root) if item[1] == "boot"]
            self.assertEqual("Engine", found[0][3])
            self.assertEqual("star", found[0][6])
            self.assertEqual([], [item for item in support.edges(root)
                                  if item[1] == "bad"])
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_STAR_IMPORT", codes)

    def test_explain_chain_is_emitted(self):
        """T-AFF-14: --explain carries the seed-to-file chain."""
        files = {"core.py": "def f():\n    return 1\n",
                 "mid.py": "from core import f\n\ndef g():\n    return f()\n"}
        with support.project(files) as root:
            code, out, _err = support.run_main(["affected", "core.py", "--root",
                                                root, "--explain", "--json"])
            self.assertEqual(0, code)
            payload = __import__("json").loads(out)
            chain = payload["sources"][0]["chain"]
            self.assertEqual("core.py", chain[0]["file"])
            self.assertEqual("mid.py", chain[-1]["file"])

    def test_parent_path_target_is_rejected(self):
        """m-3: ``affected ..`` is a path error, not a missing target."""
        with support.project({"a.py": "x = 1\n"}) as root:
            code, _out, err = support.run_main(["affected", "..", "--root", root])
            self.assertEqual(2, code)
            self.assertIn("E_PATH_OUTSIDE_ROOT", err)


class TestScannerAndAnnotations(unittest.TestCase):
    """M-8: annotation index; M-9: literal backslashes in names."""

    def test_backslash_in_name_is_not_a_separator(self):
        """T-SCAN-10 (M-9): 이름 안의 역슬래시는 구분자로 접지 않는다.

        NTFS는 파일 이름에 역슬래시를 허용하지 않으므로, 모든 플랫폼에서 검증할 수
        있는 이름 조합 단계에서 확인한다.
        """
        from py_codegraph.scanner import _join_rel

        self.assertEqual("a/b.py", _join_rel("a", "b.py"))
        self.assertEqual("a/x\\y.py", _join_rel("a", "x\\y.py"))
        self.assertEqual("x\\y.py", _join_rel("", "x\\y.py"))

    @unittest.skipIf(os.name == "nt", "NTFS는 파일 이름에 역슬래시를 허용하지 않는다")
    def test_backslash_filename_is_not_a_separator(self):
        """T-SCAN-10 (M-9): ``a\\b.py`` and ``a/b.py`` are two records."""
        with support.temp_dir() as root:
            support.write(root, "a/b.py", "def dir_fn():\n    pass\n")
            support.write(root, "a\\b.py", "def bs_fn():\n    pass\n")
            init_index(root)
            con = support.connect(root)
            try:
                relpaths = sorted(row[0] for row in con.execute(
                    "SELECT relpath FROM files"))
                modules = sorted(row[0] for row in con.execute(
                    "SELECT module FROM files"))
            finally:
                con.close()
            self.assertEqual(["a/b.py", "a\\b.py"], relpaths)
            self.assertIn("a.b", modules)
            self.assertIn("__file__:a\\b.py", modules)
            code, out, _err = support.run_main(["affected", "a\\b.py",
                                                "--root", root])
            self.assertEqual(0, code)
            self.assertIn("a\\b.py", out)

    def test_annotation_index_resolves_parameters(self):
        """T-RES-26 (M-8): parameter annotations come from the (file,name) map."""
        files = {"m.py": "class Svc:\n    def go(self):\n        return 1\n\n"
                         "def other(obj: Svc):\n    return 0\n\n"
                         "def use(obj: Svc):\n    return obj.go()\n\n"
                         "engine: Svc = Svc()\n\ndef boot():\n"
                         "    return engine.go()\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                mm = load_map(con)
                file_id = mm.by_relpath["m.py"].id
                self.assertEqual("Svc", mm.annotation_of(file_id, "obj"))
                self.assertEqual("Svc", mm.annotation_of(file_id, "engine"))
                self.assertIsNone(mm.annotation_of(file_id, "unknown"))
            finally:
                con.close()
            found = [item for item in support.edges(root)
                     if item[1] == "use" and item[3] == "go"]
            self.assertEqual(1, len(found))
            self.assertEqual("annotation", found[0][6])
            boot = [item for item in support.edges(root)
                    if item[1] == "boot" and item[3] == "go"]
            self.assertEqual(1, len(boot))


class TestMcpArguments(unittest.TestCase):
    """m-2: non-object params and non-string query answers are -32602."""

    def test_params_must_be_object(self):
        """T-MCP-17: ``params: 7`` is a JSON-RPC -32602."""
        import io
        import json

        from py_codegraph.mcp import serve
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            request = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": 7}
            out = io.BytesIO()
            serve(root, os.path.join(root, ".codegraph", "codegraph.db"),
                  framing="ndjson",
                  stdin=io.BytesIO(json.dumps(request).encode() + b"\n"),
                  stdout=out)
            reply = json.loads(out.getvalue().decode().strip())
            self.assertEqual(-32602, reply["error"]["code"])

    def test_query_type_error_is_distinct(self):
        """T-MCP-17: ``query: 7`` says the type is wrong."""
        import io
        import json

        from py_codegraph.mcp import serve
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "codegraph_explore",
                                  "arguments": {"query": 7}}}
            out = io.BytesIO()
            serve(root, os.path.join(root, ".codegraph", "codegraph.db"),
                  framing="ndjson",
                  stdin=io.BytesIO(json.dumps(request).encode() + b"\n"),
                  stdout=out)
            reply = json.loads(out.getvalue().decode().strip())
            self.assertEqual(-32602, reply["error"]["code"])
            self.assertIn("string", reply["error"]["message"])


class TestBenchCorpus(unittest.TestCase):
    """M-8: the benchmark corpus really exercises calls and imports."""

    def test_corpus_contains_resolution_work(self):
        """T-PERF-06: bench corpus has imports, calls and classes."""
        import sys

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
                                            "scripts"))
        if root not in sys.path:
            sys.path.insert(0, root)
        import bench
        with support.temp_dir() as folder:
            bench.write_corpus(folder, 12, 30)
            text = ""
            for current, _dirs, names in os.walk(folder):
                for name in names:
                    if name.endswith(".py"):
                        with open(os.path.join(current, name),
                                  encoding="utf-8") as handle:
                            text += handle.read()
            self.assertIn("import", text)
            self.assertIn("class ", text)
            self.assertIn("(", text)
            self.assertIn("from gen", text)


if __name__ == "__main__":
    unittest.main()
