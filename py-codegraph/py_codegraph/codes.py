"""Catalog of failure, unresolved, and status codes (PLAN §14)."""

from __future__ import annotations

__all__ = ["EXIT_CODES", "GLOBAL_CODES", "R_CODES", "S_CODES", "W_CODES",
           "describe", "exit_for", "severity_for"]

EXIT_CODES = {
    0: "success / no finding",
    1: "finding (cycles, strict status, unapplied changes, required hit missing)",
    2: "usage or configuration error",
    3: "internal error",
    4: "state error (missing or incompatible database)",
    5: "unsupported environment (Python < 3.10, FTS5 missing)",
}

GLOBAL_CODES = {
    "E_USAGE": 2,
    "E_ROOT_NOT_DIR": 2,
    "E_UNSAFE_ROOT": 2,
    "E_PATH_OUTSIDE_ROOT": 2,
    "E_TARGET_NOT_FOUND": 2,
    "E_DB_MISSING": 4,
    "E_DB_SCHEMA": 4,
    "E_INDEX_INCOMPLETE": 4,
    "E_DB_CORRUPT": 3,
    "E_DB_LOCKED": 3,
    "E_FTS5_UNAVAILABLE": 5,
    "E_PY_VERSION": 5,
    "E_JSON": 3,
    "E_INTERNAL": 3,
}

R_CODES = {
    "R_BUILTIN": "built-in name",
    "R_EXTERNAL_MODULE": "module outside the index",
    "R_EXTERNAL_SYMBOL": "base/decorator outside the index",
    "R_UNKNOWN_NAME": "name not found anywhere",
    "R_AMBIGUOUS_NAME": "more than 8 candidates",
    "R_DYNAMIC_RECEIVER": "receiver type unknown",
    "R_DYNAMIC_GETATTR": "non-literal getattr or __getattr__",
    "R_DYNAMIC_IMPORT": "import_module(variable)",
    "R_CHAIN_FROM_CALL": "inner call of a chain unresolved",
    "R_CHAIN_TOO_DEEP": "more than 3 segments",
    "R_RELATIVE_BEYOND_ROOT": "relative import climbs past the top",
    "R_RELATIVE_NO_PACKAGE": "relative import in a root script",
    "R_REEXPORT_LOOP": "reexport chain longer than 4 hops",
    "R_STAR_IMPORT": "star import could not bind",
    "R_NAMESPACE_PACKAGE": "package without __init__.py",
    "R_TARGET_GONE": "target file was deleted",
    "R_NOT_CALLABLE": "module or variable called",
    "R_CONDITIONAL_ONLY": "only defined under TYPE_CHECKING",
    "R_SHADOWED_LOCAL": "shadowed by a parameter or local variable",
}

S_CODES = {
    "S_SCHEMA_MISMATCH": "error",
    "S_ENGINE_MISMATCH": "warning",
    "S_STALE_EDGES": "error",
    "S_STALE_FILES": "error",
    "S_MISSING_FILES": "error",
    "S_ORPHAN_ROWS": "error",
    "S_FTS_MISMATCH": "error",
    "S_INDEX_INCOMPLETE": "error",
    "S_FK_VIOLATION": "error",
    "S_PARSE_FAILED": "warning",
    "S_UNRESOLVED_GAP": "error",
    "W_ORPHAN_SYMBOLS": "warning",
    "S_CYCLE_HARD": "error",
    "W_CYCLE_PACKAGE_INIT": "warning",
    "W_UNINDEXED_RATIO": "warning",
    "W_RESOLVE_DEGRADED": "warning",
    "W_INDEX_MISSING": "warning",
    "W_FTS_QUERY": "warning",
    "W_FTS_CHECK_SKIPPED": "warning",
}

W_CODES = {
    "W_PARSE_ERROR", "W_ENCODING", "W_FILE_TOO_LARGE", "W_BINARY",
    "W_SYMLINK_ESCAPE", "W_SYMLINK_LOOP", "W_SYMLINK_FILE", "W_IGNORED_PATH",
    "W_DUPLICATE_DEF", "W_NESTED_TOO_DEEP", "W_AST_RECURSION",
    "W_STALE_EDGES", "W_FTS_QUERY", "W_RESOLVE_DEGRADED", "W_TRUNCATED",
    "W_FTS_CHECK_SKIPPED",
}


def describe(code: str) -> str:
    """Return a one-line English description for a known code."""
    if code in GLOBAL_CODES:
        return "global failure (%s)" % EXIT_CODES[GLOBAL_CODES[code]]
    if code in R_CODES:
        return R_CODES[code]
    if code in S_CODES:
        return S_CODES[code]
    return code


def exit_for(code: str) -> int:
    """Return the process exit code for a global failure code."""
    return GLOBAL_CODES.get(code, 3)


def severity_for(code: str) -> str:
    """Return ``error`` or ``warning`` for a status problem code."""
    return S_CODES.get(code, "error")
