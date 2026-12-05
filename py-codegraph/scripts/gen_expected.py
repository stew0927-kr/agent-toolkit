"""Regenerate ``evals/expected/*.json`` and ``evals/corpus.sha256``.

Run from the repository root::

    python3 scripts/gen_expected.py

The goldens are normalised (no timestamps, roots or scores) so that the frozen
test compares structure and ordering only.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from py_codegraph.indexer import init_index  # noqa: E402
from py_codegraph.mcp import TOOLS  # noqa: E402
from py_codegraph.query import open_index  # noqa: E402
from py_codegraph.util import sha256_file  # noqa: E402

CORPUS = os.path.join(ROOT, "evals", "corpus")
EXPECTED = os.path.join(ROOT, "evals", "expected")

DROP_KEYS = {"root", "db", "built_at", "score", "indexed_at", "last_update_at"}
VOLATILE = {"mtime_ns", "abspath"}


def normalise(value):
    """Recursively drop volatile keys from a payload."""
    if isinstance(value, dict):
        return {key: normalise(item) for key, item in value.items()
                if key not in DROP_KEYS and key not in VOLATILE}
    if isinstance(value, list):
        return [normalise(item) for item in value]
    return value


def build_payloads(root: str) -> dict:
    """Produce every golden payload for an indexed corpus copy."""
    init_index(root)
    index = open_index(root, os.path.join(root, ".codegraph", "codegraph.db"))
    try:
        explore_load = index.explore("parse", limit=5)
        explore_engine = index.explore("Engine", limit=5)
        cycles = index.cycles()
        affected_engine = index.affected(["app/core.py"], depth=3)
        affected_util = index.affected(["app/util.py"], depth=2)
    finally:
        index.close()
    from py_codegraph.status import status
    report = status(root=root, db_path=os.path.join(root, ".codegraph",
                                                  "codegraph.db"))
    return {
        "explore_load.json": explore_load,
        "explore_engine.json": explore_engine,
        "cycles.json": cycles,
        "affected_engine.json": affected_engine,
        "affected_util.json": affected_util,
        "status.json": report,
        "mcp_tools.json": {"tools": TOOLS},
    }


def copy_corpus(destination: str) -> None:
    """Copy the corpus without any build artefacts."""
    for current, dirs, files in os.walk(CORPUS):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in files:
            if not name.endswith(".py"):
                continue
            source = os.path.join(current, name)
            relative = os.path.relpath(source, CORPUS)
            target = os.path.join(destination, relative)
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            shutil.copyfile(source, target)


def main() -> int:
    """Write goldens and the manifest; return 0."""
    os.makedirs(EXPECTED, exist_ok=True)
    temporary = tempfile.mkdtemp(prefix="py-codegraph-goldens-")
    try:
        copy_corpus(temporary)
        payloads = build_payloads(temporary)
        for name, payload in payloads.items():
            with open(os.path.join(EXPECTED, name), "w", encoding="utf-8") as handle:
                json.dump(normalise(payload), handle, ensure_ascii=False,
                          indent=2, sort_keys=True)
                handle.write("\n")
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    manifest = {}
    for current, dirs, files in os.walk(CORPUS):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            full = os.path.join(current, name)
            relative = os.path.relpath(full, CORPUS).replace(os.sep, "/")
            manifest[relative] = sha256_file(full)
    with open(os.path.join(ROOT, "evals", "corpus.sha256"), "w",
              encoding="utf-8") as handle:
        for relative in sorted(manifest):
            handle.write("%s  %s\n" % (manifest[relative], relative))
    print("wrote %d goldens, %d manifest entries" % (len(payloads), len(manifest)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
