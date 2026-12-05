"""Path normalization, containment and glob helpers (PLAN §9.7, §11.3)."""

import os
import posixpath
import re
import unicodedata

from .errors import ECError

TESTS_DIR_MARKERS = ("tests", "test", "__tests__")
SPECIAL_FILES = (".git",)


def nfc(text):
    return unicodedata.normalize("NFC", text)


def to_posix(path):
    return path.replace(os.sep, "/") if os.sep != "/" else path


def validate_relative(rel, code="Q_PATH_INVALID", allow_globs=False):
    """Validate a repository-relative path or glob and return its POSIX form.

    Rejects absolute paths, drive letters, ``..`` segments, NUL and backslash
    escapes.  Globs may contain ``*`` and ``?``.
    """
    if not isinstance(rel, str) or not rel.strip():
        raise ECError(code, "empty path")
    if "\x00" in rel:
        raise ECError(code, "NUL in path: %r" % rel)
    raw = rel.replace("\\", "/")
    if raw.startswith("/"):
        raise ECError(code, "absolute path: %s" % rel)
    if re.match(r"^[A-Za-z]:", raw):
        raise ECError(code, "drive path: %s" % rel)
    if raw.startswith("~"):
        raise ECError(code, "home path: %s" % rel)
    parts = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ECError(code, "parent escape: %s" % rel)
        if not allow_globs and ("*" in part or "?" in part or "[" in part):
            raise ECError(code, "wildcard in concrete path: %s" % rel)
        parts.append(part)
    if not parts:
        raise ECError(code, "empty path: %r" % rel)
    return nfc("/".join(parts))


def is_inside(root, path):
    root_real = os.path.realpath(root)
    path_real = os.path.realpath(path)
    try:
        common = os.path.commonpath([root_real, path_real])
    except ValueError:
        return False
    return nfc(common) == nfc(root_real)


def resolve_relative(root, rel, code="Q_PATH_INVALID"):
    rel_posix = validate_relative(rel, code=code)
    absolute = os.path.join(root, *rel_posix.split("/"))
    if not is_inside(root, absolute):
        raise ECError(code, "path escapes repository: %s" % rel)
    return absolute


def symlink_components(root, rel):
    """Return the components of ``rel`` that are symbolic links inside root."""
    linked = []
    current = root
    for part in validate_relative(rel).split("/"):
        current = os.path.join(current, part)
        if os.path.islink(current):
            linked.append(to_posix(os.path.relpath(current, root)))
    return linked


def glob_to_regex(pattern):
    """Translate a repository glob (``**`` aware) to a regex string."""
    pat = pattern.replace("\\", "/")
    out = []
    index = 0
    length = len(pat)
    while index < length:
        char = pat[index]
        if char == "*":
            if pat.startswith("**/", index):
                out.append("(?:.*/)?")
                index += 3
                continue
            if pat.startswith("**", index):
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
        elif char in ".+()|[]{}^$":
            out.append("\\" + char)
        else:
            out.append(char)
        index += 1
    return "^" + "".join(out) + "$"


def glob_match(rel, pattern):
    rel_posix = rel.replace("\\", "/")
    pat = pattern.replace("\\", "/")
    if "/" not in pat.strip("/"):
        return re.match(glob_to_regex("**/" + pat), rel_posix) is not None
    if re.match(glob_to_regex(pat), rel_posix):
        return True
    # A directory glob such as ``shop`` or ``src/**`` also covers its children.
    if pat.endswith("/**"):
        return False
    return re.match(glob_to_regex(pat.rstrip("/") + "/**"), rel_posix) is not None


def matches_any(rel, patterns):
    return any(glob_match(rel, pattern) for pattern in patterns)


def is_test_path(rel):
    parts = rel.replace("\\", "/").split("/")
    base = parts[-1]
    if base == "conftest.py":
        return True
    if any(part in TESTS_DIR_MARKERS for part in parts[:-1]):
        return True
    if base.startswith("test_") and base.endswith(".py"):
        return True
    if base.endswith("_test.py"):
        return True
    return False


def case_collisions(paths):
    """Return groups of paths that differ only by case (NFC-normalized)."""
    buckets = {}
    for path in paths:
        key = nfc(path).casefold()
        buckets.setdefault(key, set()).add(nfc(path))
    return [sorted(group) for group in buckets.values() if len(group) > 1]


def walk_rel(root, skip_dirs=(), skip_suffixes=(), limit=5000):
    """Yield repository-relative POSIX paths of regular files under root."""
    skip_dirs = set(skip_dirs)
    count = 0
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(
            name for name in dirs if name not in skip_dirs and not name.startswith(".ec-")
        )
        for name in sorted(files):
            if any(name.endswith(suffix) for suffix in skip_suffixes):
                continue
            absolute = os.path.join(current, name)
            rel = to_posix(os.path.relpath(absolute, root))
            yield nfc(rel)
            count += 1
            if count >= limit:
                return


def relative_to(root, path):
    return nfc(to_posix(os.path.relpath(os.path.abspath(path), os.path.abspath(root))))


def posix_join(*parts):
    return posixpath.join(*[part.replace("\\", "/") for part in parts])


def safe_rmtree(path):
    import shutil

    def onerror(func, target, exc_info):
        try:
            os.chmod(target, 0o700)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=onerror)
