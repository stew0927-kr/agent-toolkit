"""FTS query tests (T-FTS-01~11)."""

from __future__ import annotations

import os
import unittest

import support
from py_codegraph import db, fts

FILES = {
    "pkg/__init__.py": "",
    "pkg/mod.py": '''
class Cls:
    def m(self):
        return load_config()

def load_config(path):
    return path

def getHTTPResponse():
    return 1

def foo_bar_baz():
    return 2

def 한글모듈():
    return 3
''',
    "pkg/other.py": "def load_something():\n    return 1\n",
}


class TestFts(unittest.TestCase):
    """T-FTS-01~11: tokenisation, fallbacks and determinism."""

    def test_dotted_query_hits_node(self):
        """T-FTS-01: ``pkg.mod.Cls.m`` ranks the exact method first."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "pkg.mod.Cls.m", limit=5)
            finally:
                con.close()
            self.assertEqual("pkg/mod.py::Cls.m", hits[0].key)

    def test_injection_is_safe(self):
        """T-FTS-02: eight hostile inputs never raise."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                for text in ('"', "*", "NEAR(", "a:b", "AND", "-", "^", '""',
                             "x\" OR 1=1; DROP TABLE nodes; --", "' OR '1'='1"):
                    hits, _ = fts.search(con, text, limit=5)
                    self.assertTrue(isinstance(hits, list), msg=text)
                count = con.execute("SELECT count(*) FROM nodes").fetchone()[0]
                self.assertGreater(count, 0)
            finally:
                con.close()

    def test_token_cap_and_length(self):
        """T-FTS-03: at most sixteen tokens, each at most 64 characters."""
        text = " ".join("token%d" % index for index in range(20))
        match, tokens = fts.build_match(text)
        self.assertEqual(16, len(tokens))
        self.assertEqual(16, len(match.split(" ")))
        long_match, long_tokens = fts.build_match("x" * 200)
        self.assertEqual(64, len(long_tokens[0]))

    def test_empty_query(self):
        """T-FTS-04: blank input yields no MATCH and no crash."""
        self.assertEqual((None, []), fts.build_match(""))
        self.assertEqual((None, []), fts.build_match("   \x00\t"))
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, warnings = fts.search(con, "   ")
                self.assertEqual([], hits)
                self.assertEqual([], warnings)
            finally:
                con.close()

    def test_korean_partial_via_like(self):
        """T-FTS-05: ``한글`` finds ``한글모듈`` through the LIKE fallback."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "한글", limit=5)
            finally:
                con.close()
            self.assertIn("한글모듈", [hit.name for hit in hits])

    def test_token_prefix_lookup(self):
        """T-FTS-06: ``load`` finds ``load_config`` (unicode61 token split)."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "load", limit=10)
            finally:
                con.close()
            self.assertIn("load_config", [hit.name for hit in hits])

    def test_or_fallback_expands(self):
        """T-FTS-07: a two-token AND miss falls back to OR."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "load_config 한글모듈", limit=10)
            finally:
                con.close()
            names = {hit.name for hit in hits}
            self.assertIn("load_config", names)
            self.assertIn("한글모듈", names)

    def test_name_match_ranks_above_keyword(self):
        """T-FTS-08: an exact name hit outranks a keyword-only hit."""
        files = {"m.py": "def target():\n    return 1\n",
                 "n.py": "target = 1\n\ndef other():\n    return 2\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "target", limit=5)
            finally:
                con.close()
            self.assertEqual("target", hits[0].name)
            self.assertEqual("m.py", hits[0].relpath)

    def test_operators_never_come_from_input(self):
        """T-FTS-09: builder output is only quoted tokens."""
        match, _ = fts.build_match('AND OR NOT NEAR( name:value')
        self.assertNotIn(" NEAR", match)
        self.assertNotIn(" name:", match)
        self.assertNotIn(" AND ", match)
        self.assertTrue(all(part.startswith('"') and part.endswith('"')
                            for part in match.split(" ")))

    def test_match_error_degrades(self):
        """T-FTS-10: a missing FTS table degrades to LIKE with W_FTS_QUERY."""
        with support.project(FILES) as root:
            con = db.connect(os.path.join(root, ".codegraph", "codegraph.db"))
            try:
                con.execute("DROP TABLE nodes_fts")
                hits, warnings = fts.search(con, "load_config")
                self.assertIn("W_FTS_QUERY", warnings)
                self.assertIn("load_config", [hit.name for hit in hits])
            finally:
                con.close()

    def test_phrase_and_camel_behaviour(self):
        """T-FTS-11: load_config phrase match; HTTP only via LIKE."""
        with support.project(FILES) as root:
            con = support.connect(root)
            try:
                hits, _ = fts.search(con, "load_config", limit=5)
                self.assertEqual("load_config", hits[0].name)
                camel, _ = fts.search(con, "HTTP", limit=5)
            finally:
                con.close()
            self.assertIn("getHTTPResponse", [hit.name for hit in camel])


if __name__ == "__main__":
    unittest.main()
