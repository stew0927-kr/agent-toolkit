"""Repository-local import closure used by the frozen set (§10.1, N2′)."""

import ast
import os

from . import paths

SKIP_DIRS = frozenset({".git", ".hg", ".svn", ".exec-critic", "__pycache__",
                       ".pytest_cache", ".mypy_cache", ".tox", ".venv", "venv",
                       "node_modules"})


def module_name(rel, roots):
    rel = rel.replace("\\", "/")
    candidates = []
    for root in roots:
        prefix = root.strip("/")
        if prefix:
            if not rel.startswith(prefix + "/"):
                continue
            rest = rel[len(prefix) + 1:]
        else:
            rest = rel
        parts = rest.split("/")
        if parts and parts[-1] == "__init__.py":
            parts = parts[:-1]
        elif parts:
            parts[-1] = parts[-1][:-3]
        if parts:
            candidates.append(".".join(parts))
    return candidates


def build_index(repo, pythonpath=()):
    """Map module name -> repository-relative file path."""
    roots = [p for p in pythonpath] + [""]
    index = {}
    for current, dirs, files in os.walk(repo):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            rel = paths.relative_to(repo, os.path.join(current, name))
            for candidate in module_name(rel, roots):
                index.setdefault(candidate, rel)
    return index


def parse_imports(rel, source):
    """Return module names imported by a file (absolute form)."""
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError:
        return []
    package_parts = []
    parts = rel.replace("\\", "/").split("/")
    if parts[-1] == "__init__.py":
        package_parts = parts[:-1]
    else:
        package_parts = parts[:-1]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            level = node.level or 0
            if level:
                base = package_parts[:len(package_parts) - (level - 1)]
                prefix = ".".join(base)
                module = node.module or ""
                target = (prefix + "." + module).strip(".") if module else prefix
                if target:
                    found.append(target)
                for alias in node.names:
                    if alias.name != "*" and target:
                        found.append(target + "." + alias.name)
            elif node.module:
                found.append(node.module)
                for alias in node.names:
                    if alias.name != "*":
                        found.append(node.module + "." + alias.name)
    return found


def read_source(repo, rel):
    try:
        with open(os.path.join(repo, *rel.split("/")), "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return None


def package_chain(rel, repo):
    """Every ``__init__.py`` from the file up to the repository root."""
    out = []
    parts = rel.split("/")[:-1]
    while parts:
        candidate = "/".join(parts + ["__init__.py"])
        if os.path.isfile(os.path.join(repo, *candidate.split("/"))):
            out.append(candidate)
        parts = parts[:-1]
    return out


def transitive_closure(repo, seeds, pythonpath=()):
    """BFS over repository-local imports starting from seed files."""
    index = build_index(repo, pythonpath)
    seen = set()
    queue = list(seeds)
    while queue:
        rel = queue.pop(0)
        if rel in seen:
            continue
        source = read_source(repo, rel)
        if source is None:
            continue
        seen.add(rel)
        for name in parse_imports(rel, source):
            target = index.get(name)
            if target and target not in seen:
                queue.append(target)
    return seen, index


def compute(bundle, repo):
    """Return the frozen import closure and its classification.

    ``closure`` excludes ``under_test``; ``help`` lists files that are test-only
    but sit inside ``editable_paths`` (the C4 contradiction).
    """
    test_files = [path for path in bundle.frozen_paths
                  if path.endswith(".py") or path.endswith("conftest.py")]
    closure_files, index = transitive_closure(repo, test_files, bundle.pythonpath)
    closure_files = set(closure_files)
    for rel in list(closure_files):
        closure_files.update(package_chain(rel, repo))

    under_test = set()
    for pattern in bundle.under_test:
        for rel in _files_matching(repo, pattern):
            under_test.add(rel)
    closure = sorted(closure_files - under_test)

    editable = set()
    for pattern in bundle.editable_paths:
        editable.update(_files_matching(repo, pattern))

    conflicts = sorted(set(closure) & editable)
    warnings = []
    suspects = []
    for rel in sorted(under_test):
        if os.path.basename(rel) == "__init__.py":
            continue
        if not _has_non_test_importer(repo, rel, closure_files, bundle.pythonpath):
            suspects.append(rel)
    if suspects:
        warnings.append("W_SUSPECT_UNDER_TEST")
    return {
        "closure": closure,
        "under_test_files": sorted(under_test),
        "conflicts": conflicts,
        "suspects": suspects,
        "warnings": warnings,
        "index": index,
    }


def _files_matching(repo, pattern):
    from . import paths as path_tools

    if not any(char in pattern for char in "*?["):
        absolute = os.path.join(repo, *pattern.split("/"))
        if os.path.isfile(absolute):
            yield pattern
        return
    for rel in path_tools.walk_rel(repo, skip_dirs=SKIP_DIRS,
                                   skip_suffixes=(".pyc", ".pyo")):
        if path_tools.glob_match(rel, pattern):
            yield rel


def _has_non_test_importer(repo, rel, test_files, pythonpath):
    target_names = set(module_name(rel, list(pythonpath) + [""]))
    if not target_names:
        return False
    for current, dirs, files in os.walk(repo):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            other = paths.relative_to(repo, os.path.join(current, name))
            if other == rel or other in test_files:
                continue
            source = read_source(repo, other)
            if source is None:
                continue
            for name in parse_imports(other, source):
                if name in target_names:
                    return True
    return False
