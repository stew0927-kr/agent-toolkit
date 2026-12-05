"""JSON Pointer (RFC 6901) plus the wildcard subset used by claims/contract (PLAN §4.4, §6.2)."""

from __future__ import annotations


class PathError(ValueError):
    """Raised for a syntactically unsupported path expression."""


def escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def parse(pointer: str) -> list[str]:
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise PathError(f"포인터는 /로 시작해야 합니다: {pointer!r}")
    return [unescape(part) for part in pointer[1:].split("/")]


def build(tokens: list[str]) -> str:
    return "".join("/" + escape(t) for t in tokens)


def parse_pattern(pattern: str) -> list[str]:
    """Parse a path with `*`/`[*]` wildcards. Rejects other extension syntax (OG313)."""
    if pattern == "":
        return []
    if not pattern.startswith("/"):
        raise PathError(f"경로는 /로 시작해야 합니다: {pattern!r}")
    tokens = []
    for raw in pattern[1:].split("/"):
        if raw == "*" or raw == "[*]":
            tokens.append("*")
            continue
        if raw.endswith("[*]"):
            head = raw[:-3]
            if "*" in head or "[" in head or "]" in head:
                raise PathError(f"지원하지 않는 경로 문법입니다: {pattern!r}")
            if head:
                tokens.append(unescape(head))
            tokens.append("*")
            continue
        if "*" in raw or "[" in raw or "]" in raw or "?" in raw:
            raise PathError(f"지원하지 않는 경로 문법입니다: {pattern!r} (와일드카드는 * 또는 [*]만)")
        tokens.append(unescape(raw))
    return tokens


def get(document: object, pointer: str) -> tuple[bool, object]:
    """Return (found, value). Missing path is not an exception."""
    try:
        tokens = parse(pointer)
    except PathError:
        return False, None
    node = document
    for token in tokens:
        if isinstance(node, dict):
            if token not in node:
                return False, None
            node = node[token]
        elif isinstance(node, list):
            try:
                index = int(token)
            except ValueError:
                return False, None
            if index < 0 or index >= len(node):
                return False, None
            node = node[index]
        else:
            return False, None
    return True, node


def expand(document: object, pattern: str) -> list[tuple[str, object]]:
    """Expand a wildcard path into concrete (pointer, value) pairs in document order."""
    tokens = parse_pattern(pattern)
    out: list[tuple[str, object]] = []

    def walk(node: object, index: int, path: list[str]) -> None:
        if index == len(tokens):
            out.append((build(path), node))
            return
        token = tokens[index]
        if token == "*":
            if isinstance(node, dict):
                for key, child in node.items():
                    walk(child, index + 1, path + [key])
            elif isinstance(node, list):
                for position, child in enumerate(node):
                    walk(child, index + 1, path + [str(position)])
            return
        if isinstance(node, dict):
            if token in node:
                walk(node[token], index + 1, path + [token])
        elif isinstance(node, list):
            try:
                position = int(token)
            except ValueError:
                return
            if 0 <= position < len(node):
                walk(node[position], index + 1, path + [str(position)])

    walk(document, 0, [])
    return out


def leaf_name(pointer: str) -> str:
    try:
        tokens = parse(pointer)
    except PathError:
        return ""
    return tokens[-1] if tokens else ""


def to_jsonpath(pointer: str) -> str:
    try:
        tokens = parse(pointer)
    except PathError:
        return pointer
    out = "$"
    for token in tokens:
        if token.isdigit():
            out += f"[{token}]"
        elif token and all(ch.isalnum() or ch in "_-" for ch in token):
            out += "." + token
        else:
            out += "[" + repr(token) + "]"
    return out
