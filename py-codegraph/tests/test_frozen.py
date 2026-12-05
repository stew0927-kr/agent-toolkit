"""Frozen corpus and golden output tests (T-FROZEN-01~08)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

import support
from py_codegraph.indexer import init_index
from py_codegraph.mcp import TOOLS
from py_codegraph.query import open_index
from py_codegraph.status import status
from py_codegraph.util import sha256_file

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CORPUS = os.path.join(ROOT, "evals", "corpus")
EXPECTED = os.path.join(ROOT, "evals", "expected")
DROP_KEYS = {"root", "db", "built_at", "score", "indexed_at", "last_update_at"}
VOLATILE = {"mtime_ns", "abspath"}


def normalise(value):
    """Drop volatile keys so goldens are reproducible."""
    if isinstance(value, dict):
        return {key: normalise(item) for key, item in value.items()
                if key not in DROP_KEYS and key not in VOLATILE}
    if isinstance(value, list):
        return [normalise(item) for item in value]
    return value


def canonical(value) -> str:
    """Stable JSON text for byte comparison."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


class TestFrozen(unittest.TestCase):
    """T-FROZEN-01~08: golden payloads and the corpus manifest."""

    @classmethod
    def setUpClass(cls):
        """Index a pristine copy of the frozen corpus once."""
        cls._temp = tempfile.mkdtemp(prefix="py-codegraph-frozen-")
        for current, dirs, files in os.walk(CORPUS):
            dirs[:] = [name for name in dirs if name != "__pycache__"]
            for name in files:
                if not name.endswith(".py"):
                    continue
                source = os.path.join(current, name)
                relative = os.path.relpath(source, CORPUS)
                target = os.path.join(cls._temp, relative)
                parent = os.path.dirname(target)
                if parent and not os.path.isdir(parent):
                    os.makedirs(parent, exist_ok=True)
                shutil.copyfile(source, target)
        cls.root = cls._temp
        init_index(cls.root)
        index = open_index(cls.root, os.path.join(cls.root, ".codegraph",
                                                  "codegraph.db"))
        try:
            cls.payloads = {
                "explore_load.json": index.explore("parse", limit=5),
                "explore_engine.json": index.explore("Engine", limit=5),
                "cycles.json": index.cycles(),
                "affected_engine.json": index.affected(["app/core.py"], depth=3),
                "affected_util.json": index.affected(["app/util.py"], depth=2),
            }
        finally:
            index.close()
        cls.payloads["status.json"] = status(
            root=cls.root, db_path=os.path.join(cls.root, ".codegraph",
                                                "codegraph.db"))
        cls.payloads["mcp_tools.json"] = {"tools": TOOLS}

    @classmethod
    def tearDownClass(cls):
        """Remove the indexed copy."""
        shutil.rmtree(cls._temp, ignore_errors=True)

    def _compare(self, name: str):
        """Compare one golden payload with the live result."""
        with open(os.path.join(EXPECTED, name), encoding="utf-8") as handle:
            expected = json.load(handle)
        actual = normalise(self.payloads[name])
        self.assertEqual(canonical(expected), canonical(actual))

    def test_frozen_01_explore_load(self):
        """T-FROZEN-01: explore 'parse' golden."""
        self._compare("explore_load.json")

    def test_frozen_02_explore_engine(self):
        """T-FROZEN-02: explore 'Engine' golden."""
        self._compare("explore_engine.json")

    def test_frozen_03_cycles(self):
        """T-FROZEN-03: cycles golden (one hard cycle)."""
        self._compare("cycles.json")

    def test_frozen_04_affected_engine(self):
        """T-FROZEN-04: affected app/core.py golden."""
        self._compare("affected_engine.json")

    def test_frozen_05_affected_util(self):
        """T-FROZEN-05: affected app/util.py golden."""
        self._compare("affected_util.json")

    def test_frozen_06_status(self):
        """T-FROZEN-06: status golden."""
        self._compare("status.json")

    def test_frozen_07_mcp_tools(self):
        """T-FROZEN-07: MCP tool schemas golden."""
        self._compare("mcp_tools.json")

    def test_frozen_08_manifest(self):
        """T-FROZEN-08: every corpus file matches corpus.sha256."""
        manifest_path = os.path.join(ROOT, "evals", "corpus.sha256")
        expected = {}
        with open(manifest_path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                digest, relative = line.split("  ", 1)
                expected[relative] = digest
        actual = {}
        for current, dirs, files in os.walk(CORPUS):
            dirs[:] = [name for name in dirs if name != "__pycache__"]
            for name in files:
                if not name.endswith(".py"):
                    continue
                full = os.path.join(current, name)
                relative = os.path.relpath(full, CORPUS).replace(os.sep, "/")
                actual[relative] = sha256_file(full)
        self.assertEqual(expected, actual)

    def test_frozen_corpus_features(self):
        """The corpus really contains the v1.1 traps the goldens exercise."""
        with open(os.path.join(CORPUS, "registry.py"), encoding="utf-8") as handle:
            self.assertIn("HANDLERS", handle.read())
        with open(os.path.join(CORPUS, "annotations.py"), encoding="utf-8") as handle:
            self.assertIn("list[Engine]", handle.read())
        with open(os.path.join(CORPUS, "shadows.py"), encoding="utf-8") as handle:
            self.assertIn("def call(self, parse)", handle.read())
        _ = support


if __name__ == "__main__":
    unittest.main()
