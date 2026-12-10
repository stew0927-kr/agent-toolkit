"""Shared helpers: path normalisation, hashing, module names, output.

Path handling goes through :func:`normalize_path` only (PLAN §5.1, T-STYLE-07).
"""

from __future__ import annotations

__all__ = [
    "NFC", "to_posix", "quote_posix", "normalize_path", "normalize_path_literal",
    "resolve_root",
    "is_unsafe_root", "is_within", "module_info", "module_name_of", "is_test_path",
    "kind_rank", "node_sort_key", "token_estimate", "iso_now",
    "sha256_bytes", "sha256_file", "emit", "dumps", "strip_control", "like_escape",
    "write_text_if_absent",
    "split_ext", "parent_package", "package_chain",
]

import hashlib
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

from .errors import PathOutsideRoot, RootNotDir

KIND_RANK = {"class": 0, "function": 1, "method": 2, "property": 2,
             "module": 4, "global": 3, "class_var": 3}


def NFC(text: str) -> str:
    """Normalise text to Unicode NFC."""
    return unicodedata.normalize("NFC", text)


def to_posix(path: str) -> str:
    """Return ``path`` with POSIX separators (the single such conversion)."""
    return path.replace("\\", "/")


def quote_posix(path: str) -> str:
    """Percent-encode only ``?``, ``#`` and ``%`` in a POSIX-style path.

    Drive colons, spaces, and non-ASCII stay untouched so that
    ``file:C:/repo/x.db`` is a valid SQLite URI (PLAN §4.1, T-SCAN-09).
    """
    text = to_posix(path)
    text = text.replace("%", "%25")
    text = text.replace("?", "%3F")
    text = text.replace("#", "%23")
    return text


def split_ext(name: str) -> tuple[str, str]:
    """Split ``name`` into stem and extension (only ``.py`` matters here)."""
    if name.endswith(".py"):
        return name[:-3], ".py"
    return name, ""


@dataclass(frozen=True)
class ModuleInfo:
    """Module identity derived from a relative path (PLAN §5.2)."""

    module: str
    package: str
    is_package: int
    synthetic: bool


def module_info(relpath: str) -> ModuleInfo:
    """Build module/package names from a POSIX relative path."""
    parts = PurePosixPath(relpath).parts
    if not parts:
        return ModuleInfo("", "", 0, True)
    dirs = list(parts[:-1])
    base = parts[-1]
    if base == "__init__.py":
        if not dirs:
            return ModuleInfo("__init__", "__init__", 1, False)
        if not all(p.isidentifier() for p in dirs):
            return ModuleInfo("__file__:" + relpath, "", 1, True)
        return ModuleInfo(".".join(dirs), ".".join(dirs[:-1]) or ".".join(dirs), 1, False)
    stem = base[:-3] if base.endswith(".py") else base
    names = dirs + [stem]
    if not all(p.isidentifier() for p in names):
        return ModuleInfo("__file__:" + relpath, "", 0, True)
    return ModuleInfo(".".join(names), ".".join(dirs), 0, False)


def module_name_of(relpath: str) -> str:
    """Return just the module name for ``relpath``."""
    return module_info(relpath).module


def parent_package(module: str) -> str:
    """Return the dotted parent of ``module`` (``''`` for a top-level name)."""
    if "." in module:
        return module.rsplit(".", 1)[0]
    return ""


def package_chain(module: str, is_package: bool) -> list[str]:
    """Return ancestor packages of ``module`` from outermost to innermost.

    A package file (``__init__.py``) does not import itself, so its own module
    is excluded; ``a/b.py`` yields ``['a']`` and ``a/b/c.py`` yields
    ``['a', 'a.b']``.
    """
    parts = module.split(".") if module else []
    if parts:
        parts = parts[:-1]
    _ = is_package
    return [".".join(parts[:i]) for i in range(1, len(parts) + 1)]


def like_escape(text: str) -> str:
    """Escape ``%`` and ``_`` for a SQL LIKE pattern used with ESCAPE '\\'."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def is_test_path(relpath: str) -> bool:
    """Return True when ``relpath`` looks like a test file (PLAN §6.5)."""
    parts = relpath.split("/")
    if any(p in ("tests", "test") for p in parts[:-1]):
        return True
    base = parts[-1]
    if base == "conftest.py":
        return True
    if base.startswith("test_") and base.endswith(".py"):
        return True
    return base.endswith("_test.py")


def normalize_path(root: str, value: str) -> str:
    """Return a root-relative POSIX path for user input, or raise.

    Accepts ``pkg\\mod.py``, ``./pkg/mod.py`` and absolute paths inside the
    root; NFC-normalises the result and rejects escapes (PLAN §5.1).
    """
    raw = to_posix(value).strip()
    if not raw:
        raise PathOutsideRoot("empty path")
    root_abs = os.path.abspath(root)
    if os.path.isabs(raw):
        full = raw
    elif len(raw) > 1 and raw[1] == ":":
        full = raw
    else:
        full = os.path.join(root_abs, raw)
    full = os.path.normpath(full)
    rel = os.path.relpath(full, root_abs)
    rel = to_posix(rel)
    if rel == ".":
        raise PathOutsideRoot("path is the root itself")
    parts = PurePosixPath(rel).parts
    if parts and parts[0] == "..":
        raise PathOutsideRoot("path escapes root: %s" % value)
    return NFC(rel)


def normalize_path_literal(root: str, value: str) -> str:
    """Return a root-relative POSIX path keeping backslashes in names.

    ``normalize_path`` treats ``\\`` as a Windows separator, which is right for
    typed input and wrong for a legal POSIX file name such as ``a\\b.py``.
    Callers try the converted form first and fall back to this one (M-9).
    """
    raw = value.strip()
    if not raw:
        raise PathOutsideRoot("empty path")
    root_abs = os.path.abspath(root)
    if os.path.isabs(raw):
        full = raw
    elif len(raw) > 1 and raw[1] == ":":
        full = raw
    else:
        full = os.path.join(root_abs, raw)
    full = os.path.normpath(full)
    rel = os.path.relpath(full, root_abs)
    if rel == ".":
        raise PathOutsideRoot("path is the root itself")
    parts = rel.split(os.sep)
    if parts and parts[0] == "..":
        raise PathOutsideRoot("path escapes root: %s" % value)
    return NFC("/".join(parts))


def resolve_root(path: str | None = None, *, explicit: bool = False) -> str:
    """Resolve the project root (--root > nearest .codegraph > .git > cwd).

    With ``explicit=True`` (a ``--root`` option or an ``init <PATH>``
    argument) the given path *is* the root: the upward ``.codegraph``/``.git``
    search is skipped so that a subdirectory project is never silently
    indexed or queried as its parent (PLAN §5.1, M-4).
    """
    start = os.path.abspath(path or os.getcwd())
    if not os.path.isdir(start):
        raise RootNotDir("not a directory: %s" % start)
    if explicit and path is not None:
        return os.path.realpath(start)
    current = start
    while True:
        if os.path.isdir(os.path.join(current, ".codegraph")):
            return os.path.realpath(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    current = start
    while True:
        if os.path.isdir(os.path.join(current, ".git")):
            return os.path.realpath(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return os.path.realpath(start)


def _sensitive_roots() -> tuple[list[str], list[str]]:
    home = os.path.expanduser("~")
    # Windows에는 드라이브가 여러 개다. `os.sep`(`\\`)만 exact에 넣으면
    # `os.path.realpath`가 현재 드라이브 루트로 풀어 버려 `D:\` 전체를
    # 민감 루트로 못 본다(audit B 5-1).
    exact = list(_drive_roots())
    exact.append(home)
    nested = [os.path.join(home, ".ssh"), os.path.join(home, ".aws"),
              os.path.join(home, ".gnupg"), os.path.join(home, ".config"),
              os.path.join(home, ".local", "share", "keyrings")]
    if os.name == "nt":
        # Windows 자격 증명 디렉터리(홈 기준 POSIX 목록에는 없다).
        for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")):
            if base:
                nested.extend([os.path.join(base, "gcloud"),
                               os.path.join(base, "gh")])
    return exact, nested


def _drive_roots() -> list[str]:
    """마운트된 드라이브 루트 목록. POSIX에서는 `['/']` 하나다."""
    if os.name != "nt":
        return [os.sep]
    roots: list[str] = []
    listdrives = getattr(os, "listdrives", None)
    if listdrives is not None:
        try:
            roots = [str(item) for item in listdrives()]
        except OSError:  # pragma: no cover - 플랫폼 오류
            roots = []
    if not roots:  # pragma: no cover - listdrives가 없는 파이썬
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            candidate = letter + ":\\"
            if os.path.isdir(candidate):
                roots.append(candidate)
    return roots or [os.sep]


#: `D:`, `D:\`, `D:/` 처럼 드라이브 루트 자체를 가리키는 표기.
_DRIVE_ROOT = re.compile(r"^[A-Za-z]:[\\/]+$")


def is_within(root: str, path: str) -> bool:
    """Return True when ``path`` (real) is inside ``root`` (real)."""
    root_real = os.path.realpath(root)
    target = os.path.realpath(path)
    if target == root_real:
        return True
    prefix = root_real if root_real.endswith(os.sep) else root_real + os.sep
    return target.startswith(prefix)


def is_unsafe_root(path: str) -> bool:
    """Return True when ``path`` is a sensitive location (PLAN §12.2).

    The home directory and ``/`` match exactly; credential directories also
    match their descendants. A project *inside* home is fine. A Windows drive
    root other than the current one (``D:``) is sensitive too: ``os.sep`` alone
    resolves to whichever drive the process started on, so ``init D:`` slipped
    through and would index a whole drive without ``--unsafe-root``.
    """
    text = str(path).strip().replace("/", "\\")
    if _DRIVE_ROOT.match(text):
        return True
    real = os.path.normcase(os.path.realpath(path))
    exact, nested = _sensitive_roots()
    for item in exact:
        if real == os.path.normcase(os.path.realpath(item)):
            return True
    for item in nested:
        target = os.path.normcase(os.path.realpath(item))
        if real == target or real.startswith(target + os.sep):
            return True
    return False


def kind_rank(kind: str) -> int:
    """Return the deterministic tie-break rank for a node kind."""
    return KIND_RANK.get(kind, 9)


def node_sort_key(relpath: str, kind: str, lineno: int, name: str = "") -> tuple:
    """Sort key used by every query (kind, relpath, lineno, name)."""
    return (kind_rank(kind), relpath, lineno, name)


def token_estimate(text: str) -> int:
    """Estimate tokens as characters divided by four."""
    return len(text) // 4


def iso_now() -> str:
    """Return the current UTC time as ``YYYY-MM-DDTHH:MM:SSZ``."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    """Return the hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    """Return the hex SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def strip_control(text: str) -> str:
    """Remove control characters except spaces."""
    return "".join(ch for ch in text if ch == " " or ch >= " ")


def dumps(value, *, pretty: bool = False) -> str:
    """Serialize to JSON with stable separators and UTF-8 text."""
    if pretty:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def write_text_if_absent(path: str, text: str) -> bool:
    """Write ``text`` to ``path`` only when the file does not exist."""
    if os.path.exists(path):
        return False
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return True


def emit(text: str, *, stream=None) -> None:
    """Write text to a stream (stdout by default) without adding newlines."""
    target = stream if stream is not None else sys.stdout
    if text:
        target.write(text)
        target.flush()
