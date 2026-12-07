"""Directory scan, ignore rules, hashing and module naming (PLAN §9.1)."""

from __future__ import annotations

__all__ = ["DEFAULT_EXCLUDES", "SCAN_WARN_CODES", "load_ignore_patterns",
           "scan", "detect_encoding"]

import fnmatch
import io
import os
import tokenize

from .model import ScannedFile
from .util import is_within, module_info, sha256_bytes, sha256_file, to_posix

DEFAULT_EXCLUDES = {
    ".git", ".hg", ".svn", ".codegraph", "__pycache__", ".venv", "venv",
    "env", ".tox", ".nox", "node_modules", "build", "dist", "site-packages",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".vscode",
}

SCAN_WARN_CODES = ("W_SYMLINK_ESCAPE", "W_SYMLINK_LOOP", "W_SYMLINK_FILE",
                   "W_IGNORED_PATH", "W_ENCODING", "W_FILE_TOO_LARGE", "W_BINARY")


def load_ignore_patterns(root: str) -> list[str]:
    """Read ``.codegraphignore`` (one pattern per line, ``#`` comments)."""
    path = os.path.join(root, ".codegraphignore")
    patterns: list[str] = []
    if not os.path.isfile(path):
        return patterns
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                text = line.strip()
                if not text or text.startswith("#"):
                    continue
                patterns.append(text)
    except OSError:
        return patterns
    return patterns


def _pattern_hits(pattern: str, relpath: str, name: str, is_dir: bool) -> bool:
    """Return True when an ignore pattern matches this entry."""
    text = pattern
    if text.endswith("/"):
        if not is_dir:
            return False
        text = text[:-1]
    if "/" in text:
        return fnmatch.fnmatchcase(relpath, text) or relpath.startswith(text + "/")
    return fnmatch.fnmatchcase(name, text)


def _is_excluded_dir(name: str, relpath: str, patterns: list[str],
                     excludes: tuple[str, ...]) -> bool:
    """Decide whether to prune a directory before entering it."""
    if name.lower() in DEFAULT_EXCLUDES:
        return True
    for pattern in excludes:
        if _pattern_hits(pattern, relpath, name, True):
            return True
    for pattern in patterns:
        if _pattern_hits(pattern, relpath, name, True):
            return True
    return False


def detect_encoding(data: bytes) -> tuple[str, str | None]:
    """Detect source encoding from bytes (PEP 263 cookie and BOM)."""
    try:
        encoding, _lines = tokenize.detect_encoding(io.BytesIO(data).readline)
        warning = None
        if encoding.replace("_", "-").lower() not in ("utf-8", "utf-8-sig", "ascii"):
            warning = "W_ENCODING"
        return encoding, warning
    except (SyntaxError, LookupError):
        return "utf-8", "W_ENCODING"


def scan(root: str, *, excludes: tuple[str, ...] = (), include_tests: bool = True,
         max_file_bytes: int = 2 * 1024 * 1024) -> tuple[list[ScannedFile], list[tuple[str, str]]]:
    """Walk ``root`` and return (files, warnings) deterministically sorted."""
    patterns = []
    warnings: list[tuple[str, str]] = []
    for pattern in load_ignore_patterns(root):
        if ".." in pattern.split("/"):
            warnings.append(("W_IGNORED_PATH", "ignore pattern escapes root: %s" % pattern))
            continue
        patterns.append(pattern)
    found: list[ScannedFile] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = to_posix(os.path.relpath(current, root))
        if rel_dir == ".":
            rel_dir = ""
        keep: list[str] = []
        for name in sorted(dirnames):
            child_rel = _join_rel(rel_dir, name)
            if _is_excluded_dir(name, child_rel, patterns, excludes):
                continue
            full = os.path.join(current, name)
            if os.path.islink(full):
                if not is_within(root, full):
                    warnings.append(("W_SYMLINK_ESCAPE", "dir symlink outside root: %s" % child_rel))
                    continue
                warnings.append(("W_SYMLINK_LOOP", "dir symlink not followed: %s" % child_rel))
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            child_rel = _join_rel(rel_dir, name)
            if not include_tests and _is_test(child_rel):
                continue
            matched = any(_pattern_hits(p, child_rel, name, False) for p in patterns)
            matched = matched or any(_pattern_hits(p, child_rel, name, False) for p in excludes)
            if matched:
                continue
            full = os.path.join(current, name)
            if os.path.islink(full):
                # A file symlink is never indexed under its own name: the same
                # source would appear twice (alias.f and pkg.mod.f), inflating
                # orphan counts and hiding the alias from ``affected``
                # (audit P-2). The real file is indexed through its own path.
                if not is_within(root, full):
                    warnings.append(("W_SYMLINK_ESCAPE", "file symlink outside root: %s" % child_rel))
                else:
                    warnings.append(("W_SYMLINK_FILE", "file symlink not indexed: %s" % child_rel))
                continue
            try:
                size = os.path.getsize(full)
                mtime_ns = os.stat(full).st_mtime_ns
            except OSError as exc:
                warnings.append(("W_IGNORED_PATH", "%s: %s" % (child_rel, exc)))
                continue
            content = None
            warning = None
            if size > max_file_bytes:
                warning = "W_FILE_TOO_LARGE"
                # 내용은 메모리에 올리지 않되 신선도 판정용 전체 해시는 스트리밍으로
                # 계산한다. 크기+mtime만 비교하던 예전 분기는 같은 길이로 고치고
                # 시각을 되돌린 편집을 놓쳤다(audit E1).
                try:
                    digest = sha256_file(full)
                except OSError as exc:
                    warnings.append(("W_IGNORED_PATH", "%s: %s" % (child_rel, exc)))
                    digest = ""
            else:
                try:
                    with open(full, "rb") as handle:
                        content = handle.read()
                except OSError as exc:
                    warnings.append(("W_IGNORED_PATH", "%s: %s" % (child_rel, exc)))
                    continue
                digest = sha256_bytes(content)
                if b"\x00" in content:
                    warning = "W_BINARY"
            encoding = "utf-8"
            if content is not None:
                encoding, encoding_warning = detect_encoding(content)
                if encoding_warning and warning is None:
                    warning = encoding_warning
            info = module_info(child_rel)
            if info.synthetic:
                warnings.append(("W_IGNORED_PATH", "non-importable path: %s" % child_rel))
            is_test = 1 if _is_test(child_rel) else 0
            found.append(ScannedFile(
                relpath=child_rel, abspath=full, size=size, mtime_ns=mtime_ns,
                sha256=digest, encoding=encoding, module=info.module,
                package=info.package, is_package=info.is_package,
                is_test=is_test, synthetic=info.synthetic, content=content,
                warning=warning))
    found.sort(key=lambda f: f.relpath)
    return found, warnings


def _join_rel(rel_dir: str, name: str) -> str:
    """Join a POSIX relative directory and one entry name.

    Only the *separator* is normalised to ``/``; a name that itself contains
    a backslash (legal on POSIX) is kept verbatim (M-9, H-06).
    """
    return name if not rel_dir else rel_dir + "/" + name


def _is_test(relpath: str) -> bool:
    """Re-export of the shared test-path predicate for scan-time flags."""
    from .util import is_test_path
    return is_test_path(relpath)
