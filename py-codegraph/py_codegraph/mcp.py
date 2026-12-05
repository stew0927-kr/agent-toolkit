"""Stdio MCP server: JSON-RPC 2.0 over NDJSON (PLAN §13)."""

from __future__ import annotations

__all__ = ["serve", "handle_message", "TOOLS", "PROTOCOLS"]

import json
import sys

from . import __version__
from .affected import format_text as affected_text
from .cycles import format_text as cycles_text
from .errors import CodeGraphError, DBMissing
from .query import format_explore, open_index
from . import db as dbmod

MAX_LINE = 1024 * 1024
PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
DEFAULT_PROTOCOL = "2025-06-18"

TOOLS = [
    {
        "name": "codegraph_explore",
        "description": "Search the Python knowledge graph. Returns definition,"
                       " 1-hop callers/callees and file context for the best"
                       " matches.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 512},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50,
                          "default": 10},
                "kind": {"type": "string",
                         "enum": ["module", "class", "function", "method",
                                  "property", "global", "class_var"]},
                "file": {"type": "string"},
                "budget": {"type": "integer", "minimum": 200, "maximum": 8000,
                           "default": 1500},
                "format": {"type": "string", "enum": ["text", "json"],
                           "default": "text"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "codegraph_cycles",
        "description": "Detect circular imports between modules. Exit-equivalent:"
                       " returns findings + a boolean 'clean'.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_type_checking": {"type": "boolean", "default": False},
                "include_dynamic": {"type": "boolean", "default": False},
                "max_report": {"type": "integer", "minimum": 1, "maximum": 200,
                               "default": 20},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "codegraph_affected",
        "description": "List files and tests affected by changing a file or"
                       " symbol, following reverse call/import/inheritance edges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "targets": {"type": "array", "items": {"type": "string"},
                            "maxItems": 20},
                "depth": {"type": "integer", "minimum": 1, "maximum": 64},
                "tests_only": {"type": "boolean", "default": False},
                "exact_only": {"type": "boolean", "default": False},
                "include_possible": {"type": "boolean", "default": False},
                "format": {"type": "string", "enum": ["text", "json"],
                           "default": "text"},
            },
            "additionalProperties": False,
        },
    },
]

INSTRUCTIONS = ("py-codegraph exposes a precomputed AST knowledge graph for this"
                " Python repository. Use codegraph_explore to find definitions"
                " with callers, codegraph_cycles before shipping, and"
                " codegraph_affected to know which tests to run. Call update via"
                " the CLI when 'stale' is true.")


class _Server:
    """Stateful dispatcher holding the read-only index."""

    def __init__(self, index, out, *, framing: str = "auto", verbose: bool = False):
        """Store the index and output stream."""
        self.index = index
        self.out = out
        self.framing = framing
        self.verbose = verbose

    def log(self, text: str) -> None:
        """Write a log line to stderr (never stdout)."""
        sys.stderr.write("py-codegraph[mcp]: %s\n" % text)
        sys.stderr.flush()

    def send(self, payload) -> None:
        """Write one JSON-RPC message as a single NDJSON line."""
        data = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8") + b"\n"
        self.out.write(data)
        self.out.flush()

    def send_error(self, request_id, code: int, message: str) -> None:
        """Write a JSON-RPC error response."""
        self.send({"jsonrpc": "2.0", "id": request_id,
                   "error": {"code": code, "message": message}})

    def handle(self, message):
        """Handle one decoded message; return a response or None."""
        if isinstance(message, list):
            responses = [self.handle(item) for item in message]
            responses = [item for item in responses if item is not None]
            return responses or None
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}
        if message.get("jsonrpc") != "2.0" or "method" not in message:
            if "id" in message:
                return {"jsonrpc": "2.0", "id": message.get("id"),
                        "error": {"code": -32600, "message": "invalid request"}}
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}
        method = message.get("method")
        request_id = message.get("id", None)
        is_notification = "id" not in message
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": "params must be an object"}}
        try:
            result = self._dispatch(method, params)
        except _RpcError as exc:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # noqa: BLE001
            if self.verbose:
                import traceback
                traceback.print_exc()
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32603,
                              "message": "%s: %s" % (type(exc).__name__, exc)}}
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: dict):
        """Run one JSON-RPC method."""
        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol = requested if requested in PROTOCOLS else DEFAULT_PROTOCOL
            return {"protocolVersion": protocol,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "py-codegraph", "version": __version__},
                    "instructions": INSTRUCTIONS}
        if method == "ping":
            return {}
        if method in ("notifications/initialized",) or method.startswith("notifications/"):
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            return self._call_tool(params)
        raise _RpcError(-32601, "method not found: %s" % method)

    def _call_tool(self, params: dict) -> dict:
        """Execute one of the three tools."""
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise _RpcError(-32602, "arguments must be an object")
        if name == "codegraph_explore":
            return self._tool_explore(arguments)
        if name == "codegraph_cycles":
            return self._tool_cycles(arguments)
        if name == "codegraph_affected":
            return self._tool_affected(arguments)
        raise _RpcError(-32602, "unknown tool: %r" % (name,))

    # -- tools -----------------------------------------------------------
    def _tool_explore(self, args: dict) -> dict:
        """Run codegraph_explore."""
        query = args.get("query")
        if query is None:
            raise _RpcError(-32602, "query is required")
        if not isinstance(query, str):
            raise _RpcError(-32602, "query must be a string")
        if not query:
            raise _RpcError(-32602, "query must not be empty")
        limit = _bounded(args.get("limit", 10), 1, 50, "limit")
        budget = _bounded(args.get("budget", 1500), 200, 8000, "budget")
        kind = args.get("kind")
        if kind is not None and kind not in (
                "module", "class", "function", "method", "property",
                "global", "class_var"):
            raise _RpcError(-32602, "invalid kind")
        file = args.get("file")
        if file is not None and not isinstance(file, str):
            raise _RpcError(-32602, "file must be a string")
        fmt = args.get("format", "text")
        if fmt not in ("text", "json"):
            raise _RpcError(-32602, "invalid format")
        try:
            result = self.index.explore(query, limit=limit, kind=kind, file=file,
                                        budget=budget)
        except CodeGraphError as exc:
            return _error_content(exc)
        text = (format_explore(result) if fmt == "text"
                else json.dumps(result, ensure_ascii=False))
        return _content(text)

    def _tool_cycles(self, args: dict) -> dict:
        """Run codegraph_cycles."""
        include_tc = bool(args.get("include_type_checking", False))
        include_dyn = bool(args.get("include_dynamic", False))
        max_report = _bounded(args.get("max_report", 20), 1, 200, "max_report")
        report = self.index.cycles(include_type_checking=include_tc,
                                   include_dynamic=include_dyn,
                                   max_report=max_report)
        clean = report["total"] == 0
        flags = {"clean": clean, "counts": report["counts"],
                 "truncated": report["truncated"]}
        return {"content": [{"type": "text", "text": cycles_text(report)},
                            {"type": "text",
                             "text": json.dumps(flags, ensure_ascii=False)}],
                "isError": False}

    def _tool_affected(self, args: dict) -> dict:
        """Run codegraph_affected."""
        target = args.get("target")
        targets = args.get("targets")
        if (target is None) == (targets is None):
            raise _RpcError(-32602, "exactly one of target/targets is required")
        if target is not None and not isinstance(target, str):
            raise _RpcError(-32602, "target must be a string")
        if targets is not None and (not isinstance(targets, list)
                                    or len(targets) > 20):
            raise _RpcError(-32602, "targets must be an array of at most 20")
        if targets is not None and not all(isinstance(item, str) for item in targets):
            raise _RpcError(-32602, "targets must contain strings")
        selected = [target] if target is not None else list(targets)
        depth = args.get("depth")
        if depth is not None:
            depth = _bounded(depth, 1, 64, "depth")
        fmt = args.get("format", "text")
        if fmt not in ("text", "json"):
            raise _RpcError(-32602, "invalid format")
        try:
            result = self.index.affected(
                selected, depth=depth, tests_only=bool(args.get("tests_only")),
                exact_only=bool(args.get("exact_only")),
                include_possible=bool(args.get("include_possible")))
        except CodeGraphError as exc:
            return _error_content(exc)
        text = (affected_text(result) if fmt == "text"
                else json.dumps(result, ensure_ascii=False))
        return _content(text)


def _content(text: str) -> dict:
    """Wrap text as an MCP tool result."""
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _error_content(exc: Exception) -> dict:
    """Wrap a tool failure as ``isError: true`` (not a JSON-RPC error)."""
    return {"content": [{"type": "text", "text": "%s: %s"
                         % (getattr(exc, "code", "E_INTERNAL"),
                            getattr(exc, "detail", str(exc)))}],
            "isError": True}


def _bounded(value, low: int, high: int, name: str) -> int:
    """Validate an integer argument within bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise _RpcError(-32602, "%s must be an integer" % name)
    if value < low or value > high:
        raise _RpcError(-32602, "%s out of range" % name)
    return value


class _RpcError(Exception):
    """Internal JSON-RPC error with a code."""

    def __init__(self, code: int, message: str):
        """Store the code and message."""
        super().__init__(message)
        self.code = code
        self.message = message


class _LineReader:
    """Buffered line reader that survives partial pipe reads (T-MCP-16)."""

    def __init__(self, stream):
        """Wrap a binary stream."""
        self.stream = stream
        self.buffer = b""
        self.eof = False

    def _fill(self) -> bool:
        """Read one chunk; return False at EOF."""
        if self.eof:
            return False
        reader = getattr(self.stream, "read1", None)
        data = reader(65536) if reader is not None else self.stream.read(65536)
        if not data:
            self.eof = True
            return False
        self.buffer += data
        return True

    def readline(self, limit: int = MAX_LINE + 1) -> bytes:
        """Return one line including the newline, or a partial line at EOF."""
        while b"\n" not in self.buffer and len(self.buffer) < limit and not self.eof:
            if not self._fill():
                break
        if b"\n" in self.buffer:
            head, self.buffer = self.buffer.split(b"\n", 1)
            return head + b"\n"
        if len(self.buffer) >= limit:
            head, self.buffer = self.buffer[:limit], self.buffer[limit:]
            return head
        head, self.buffer = self.buffer, b""
        return head

    def read(self, count: int) -> bytes:
        """Read exactly ``count`` bytes unless EOF arrives first."""
        while len(self.buffer) < count and not self.eof:
            if not self._fill():
                break
        head, self.buffer = self.buffer[:count], self.buffer[count:]
        return head


def _read_line(stream) -> bytes:
    """Read one line from a line reader."""
    return stream.readline(MAX_LINE + 1)


def _read_framed(stream, first_line: bytes) -> bytes:
    """Read a Content-Length framed body after its header line."""
    length = None
    line = first_line
    while line not in (b"\r\n", b"\n", b""):
        text = line.decode("ascii", "replace").strip()
        if text.lower().startswith("content-length:"):
            try:
                length = int(text.split(":", 1)[1].strip())
            except ValueError:
                length = None
        line = stream.readline(MAX_LINE + 1)
    if length is None or length < 0 or length > MAX_LINE:
        return b""
    body = stream.read(length)
    return body


def serve(root: str, db_path: str, *, framing: str = "auto",
          log_level: str = "info", verbose: bool = False,
          stdin=None, stdout=None) -> int:
    """Run the stdio MCP server until EOF."""
    if not db_path:
        raise DBMissing("no database path")
    import os
    if not os.path.exists(db_path):
        sys.stderr.write("py-codegraph: E_DB_MISSING: index not found: %s\n" % db_path)
        return 4
    index = open_index(root, db_path)
    try:
        dbmod.check_schema(index.con)
    except CodeGraphError as exc:
        index.close()
        sys.stderr.write("py-codegraph: %s: %s\n" % (exc.code, exc.detail))
        return 4
    raw_reader = stdin if stdin is not None else sys.stdin.buffer
    reader = _LineReader(raw_reader)
    writer = stdout if stdout is not None else sys.stdout.buffer
    server = _Server(index, writer, framing=framing, verbose=verbose)
    _ = log_level
    try:
        while True:
            line = _read_line(reader)
            if not line:
                break
            if len(line) > MAX_LINE:
                if not line.endswith(b"\n"):
                    while True:
                        chunk = reader.readline(MAX_LINE)
                        if not chunk or chunk.endswith(b"\n"):
                            break
                server.send_error(None, -32700, "M_LINE_TOO_LONG")
                continue
            text = line.rstrip(b"\r\n")
            if not text.strip():
                continue
            if framing == "auto" and text.lower().startswith(b"content-length:"):
                text = _read_framed(reader, line + b"\n").strip()
                if not text:
                    continue
            try:
                message = json.loads(text.decode("utf-8", "replace"))
            except (ValueError, UnicodeDecodeError):
                server.send_error(None, -32700, "parse error")
                continue
            response = server.handle(message)
            if response is not None:
                server.send(response)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        index.close()
    return 0
