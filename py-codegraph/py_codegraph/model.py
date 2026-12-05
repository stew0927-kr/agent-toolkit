"""Plain data records passed between scanner, extractor, resolver and writers."""

from __future__ import annotations

__all__ = ["ScannedFile", "NodeRec", "ImportRec", "BindingRec", "RefRec",
           "ExtractResult", "ResolveReport", "NodeView", "FileView", "Frame",
           "MAX_KEYWORDS", "MAX_SIGNATURE", "MAX_DOC"]

from dataclasses import dataclass, field


@dataclass
class ScannedFile:
    """One Python file found on disk."""

    relpath: str
    abspath: str
    size: int
    mtime_ns: int
    sha256: str
    encoding: str
    module: str
    package: str
    is_package: int
    is_test: int
    synthetic: bool = False
    content: bytes | None = None
    warning: str | None = None


@dataclass
class NodeRec:
    """A module/class/function/method/property/global/class-variable."""

    key: str
    kind: str
    name: str
    qualname: str
    dotted: str
    module: str
    parent_key: str | None
    parent_qual: str
    lineno: int
    end_lineno: int | None = None
    col: int | None = None
    signature: str | None = None
    returns: str | None = None
    params: str | None = None
    decorators: str | None = None
    bases: str | None = None
    keywords: str = ""
    doc: str | None = None
    is_public: int = 1
    is_async: int = 0
    is_static: int = 0
    is_classmethod: int = 0
    is_property: int = 0
    is_overload: int = 0
    is_conditional: int = 0
    is_shadowed: int = 0
    is_test: int = 0
    n_lines: int | None = None


@dataclass
class ImportRec:
    """One import statement or dynamic import call."""

    lineno: int
    kind: str
    module: str = ""
    level: int = 0
    col: int | None = None
    names: str = "[]"
    resolved_module: str | None = None
    is_type_checking: int = 0
    is_guarded: int = 0
    is_optional: int = 0
    is_literal: int = 1
    is_implicit: int = 0
    resolution: str = "unresolved"
    unresolved_code: str | None = None
    hops: int = 0
    target_relpath: str | None = None


@dataclass
class BindingRec:
    """A name inside a file and what it refers to (PLAN §4.6)."""

    scope: str
    name: str
    kind: str
    lineno: int | None = None
    target_key: str | None = None
    target_module: str | None = None
    target_name: str | None = None
    import_index: int | None = None
    is_type_checking: int = 0


@dataclass
class RefRec:
    """A raw fact extracted from one AST file (PLAN §4.7)."""

    src_key: str
    kind: str
    raw: str
    head: str
    tail: str
    depth: int
    recv_kind: str
    lineno: int
    col: int | None = None
    is_conditional: int = 0
    in_type_checking: int = 0
    flags: str = ""


@dataclass
class ExtractResult:
    """Everything one file contributes to the index."""

    relpath: str
    nodes: list[NodeRec] = field(default_factory=list)
    imports: list[ImportRec] = field(default_factory=list)
    bindings: list[BindingRec] = field(default_factory=list)
    refs: list[RefRec] = field(default_factory=list)
    parse_ok: int = 1
    parse_error: str | None = None
    encoding: str = "utf-8"
    n_lines: int = 0
    warnings: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class ResolveReport:
    """Counters produced by one resolve pass."""

    refs_seen: int = 0
    edges: int = 0
    unresolved: int = 0
    imports_resolved: int = 0
    degraded: bool = False
    fts_errors: int = 0


@dataclass
class NodeView:
    """A light node projection used by queries."""

    key: str
    kind: str
    name: str
    qualname: str
    dotted: str
    module: str
    relpath: str
    lineno: int
    end_lineno: int | None
    signature: str | None
    is_test: int
    is_shadowed: int
    score: float = 0.0
    id: int = 0


@dataclass
class FileView:
    """A light file projection used by queries."""

    id: int
    relpath: str
    module: str
    package: str
    is_package: int
    is_test: int
    parse_ok: int


MAX_KEYWORDS = 512
MAX_SIGNATURE = 200
MAX_DOC = 160


class Frame:
    """One scope on the walk stack: module, class or function."""

    def __init__(self, kind: str, qualname: str, key: str) -> None:
        """Create a frame for the given scope kind and stable key."""
        self.kind = kind
        self.qualname = qualname
        self.key = key
        self.locals: dict[str, int] = {}
        self.declared: set[str] = set()
