"""Exception types and exit-code mapping for py-codegraph.

Every failure the tool can report is an instance of :class:`CodeGraphError`
carrying a stable ``code`` and the process exit code the plan fixes (§14.1).
"""

from __future__ import annotations

__all__ = [
    "CodeGraphError",
    "UsageError",
    "RootNotDir",
    "UnsafeRoot",
    "PathOutsideRoot",
    "TargetNotFound",
    "DBMissing",
    "DBSchema",
    "IndexIncomplete",
    "DBCorrupt",
    "DBLocked",
    "FTS5Unavailable",
    "PyVersion",
    "JSONError",
    "map_sqlite_error",
]

import sqlite3


class CodeGraphError(Exception):
    """Base error with a stable code and an exit code."""

    code = "E_INTERNAL"
    exit_code = 3

    def __init__(self, detail: str = "", *, code: str | None = None,
                 exit_code: int | None = None) -> None:
        """Store the human-readable detail and allow per-instance overrides."""
        super().__init__(detail)
        self.detail = detail
        if code is not None:
            self.code = code
        if exit_code is not None:
            self.exit_code = exit_code

    def __str__(self) -> str:
        """Return ``CODE: detail`` for stderr lines."""
        return "%s: %s" % (self.code, self.detail) if self.detail else self.code


class UsageError(CodeGraphError):
    """Wrong arguments, unsafe root, or an unresolvable target."""

    code = "E_USAGE"
    exit_code = 2


class RootNotDir(UsageError):
    """The root path exists but is not a directory."""

    code = "E_ROOT_NOT_DIR"


class UnsafeRoot(UsageError):
    """The root or a destructive operation would touch a sensitive location."""

    code = "E_UNSAFE_ROOT"


class PathOutsideRoot(UsageError):
    """An input path resolves outside the project root."""

    code = "E_PATH_OUTSIDE_ROOT"


class TargetNotFound(UsageError):
    """``affected`` target does not exist in the graph."""

    code = "E_TARGET_NOT_FOUND"


class DBMissing(CodeGraphError):
    """No index database at the requested path."""

    code = "E_DB_MISSING"
    exit_code = 4


class DBSchema(CodeGraphError):
    """Schema version mismatch or required tables missing."""

    code = "E_DB_SCHEMA"
    exit_code = 4


class IndexIncomplete(CodeGraphError):
    """A build was interrupted; the index is not usable as a gate."""

    code = "E_INDEX_INCOMPLETE"
    exit_code = 4


class DBCorrupt(CodeGraphError):
    """SQLite reported database corruption."""

    code = "E_DB_CORRUPT"
    exit_code = 3


class DBLocked(CodeGraphError):
    """Busy timeout expired while waiting for the write lock."""

    code = "E_DB_LOCKED"
    exit_code = 3


class FTS5Unavailable(CodeGraphError):
    """The SQLite build has no FTS5 module."""

    code = "E_FTS5_UNAVAILABLE"
    exit_code = 5


class PyVersion(CodeGraphError):
    """Python older than 3.10."""

    code = "E_PY_VERSION"
    exit_code = 5


class JSONError(CodeGraphError):
    """A value could not be serialized to JSON."""

    code = "E_JSON"
    exit_code = 3


def map_sqlite_error(exc: BaseException) -> CodeGraphError:
    """Translate a sqlite3 exception into the tool's error type."""
    text = str(exc).lower()
    if "database is locked" in text or "busy" in text:
        return DBLocked(str(exc))
    if "malformed" in text or "corrupt" in text or "not a database" in text:
        return DBCorrupt(str(exc))
    return CodeGraphError(str(exc), code="E_INTERNAL", exit_code=3)
