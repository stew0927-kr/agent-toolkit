"""Config inventory — the frozen snapshot of every pytest/site hook (§10.2)."""

import os

from . import canon, paths

ROOT_CONFIG_FILES = ("pytest.ini", ".pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")
SITE_HOOK_FILES = ("sitecustomize.py", "usercustomize.py")
SKIP_DIRS = frozenset({".git", ".hg", ".svn", ".exec-critic", "__pycache__",
                       ".pytest_cache", ".mypy_cache", ".tox", ".venv", "venv",
                       "node_modules"})
MAX_FILES = 5000
MAX_DEPTH = 40


def _directories(root):
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        rel = paths.relative_to(root, current)
        depth = 0 if rel == "." else rel.count("/") + 1
        if depth >= MAX_DEPTH:
            dirs[:] = []
        yield "" if rel == "." else rel


def enumerate_config(repo, test_dirs=()):
    """Return ``{"candidates", "present", "hashes", "truncated"}``.

    pytest adopts an ini file from the common ancestor of its arguments, so
    ``tests/pytest.ini`` is as authoritative as the repository-root one while
    ``--rootdir`` is set.  Ini candidates are therefore enumerated in the
    test directories and their ancestors, not only at the root (§10.2, m-4).
    """
    candidates = set(ROOT_CONFIG_FILES)
    candidates.update(SITE_HOOK_FILES)
    present = set()
    count = 0
    truncated = False
    ini_dirs = [""] + [rel for rel in test_dirs if rel]
    for rel_dir in ini_dirs:
        prefix = rel_dir + "/" if rel_dir else ""
        for name in ROOT_CONFIG_FILES:
            candidate = prefix + name
            candidates.add(candidate)
            if os.path.isfile(os.path.join(repo, *candidate.split("/"))):
                present.add(candidate)
    for rel_dir in _directories(repo):
        prefix = rel_dir + "/" if rel_dir else ""
        conftest = prefix + "conftest.py"
        candidates.add(conftest)
        if os.path.isfile(os.path.join(repo, *conftest.split("/"))):
            present.add(conftest)
            count += 1
        for name in SITE_HOOK_FILES:
            candidate = prefix + name
            candidates.add(candidate)
            if os.path.isfile(os.path.join(repo, *candidate.split("/"))):
                present.add(candidate)
        if count > MAX_FILES:
            truncated = True
            break
    # ``*.pth`` files only make sense where an interpreter would read them.
    for rel_dir in set([""] + list(test_dirs)):
        prefix = rel_dir + "/" if rel_dir else ""
        absolute_dir = os.path.join(repo, *rel_dir.split("/")) if rel_dir else repo
        try:
            names = sorted(os.listdir(absolute_dir))
        except OSError:
            continue
        for name in names:
            if name.endswith(".pth") and os.path.isfile(os.path.join(absolute_dir, name)):
                candidate = prefix + name
                candidates.add(candidate)
                present.add(candidate)
    hashes = {}
    for rel in sorted(present):
        absolute = os.path.join(repo, *rel.split("/"))
        if os.path.isfile(absolute):
            try:
                hashes[rel] = canon.file_sha256_tag(absolute)
            except OSError:
                continue
    return {"candidates": sorted(candidates), "present": sorted(present),
            "hashes": hashes, "truncated": truncated}


def test_dirs_of(frozen_paths):
    dirs = set()
    for path in frozen_paths:
        directory = os.path.dirname(path)
        while directory:
            dirs.add(directory)
            parent = os.path.dirname(directory)
            if parent == directory:
                break
            directory = parent
    return sorted(dirs)
