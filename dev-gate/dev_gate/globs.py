"""경로 정규화와 최소 glob 매처(`**` 지원).

경로는 항상 POSIX 구분자로 다룬다(E28). Windows 대소문자 차이는 비교에서 무시한다.
"""

from __future__ import annotations

import re

_CACHE: dict = {}


def normalize(path: str) -> str:
    text = str(path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/")


def match(path: str, pattern: str, *, casefold: bool = False) -> bool:
    """`**`·`*`·`?`를 지원하는 간단한 매처."""
    key = (pattern, casefold)
    regex = _CACHE.get(key)
    if regex is None:
        regex = _compile(pattern, casefold)
        _CACHE[key] = regex
    target = path.lower() if casefold else path
    return bool(regex.match(target))


def _compile(pattern: str, casefold: bool) -> re.Pattern:
    out = []
    i = 0
    text = pattern
    while i < len(text):
        char = text[i]
        if char == "*":
            if text.startswith("**/", i):
                out.append("(?:[^/]+/)*")
                i += 3
                continue
            if text.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if char == "?":
            out.append("[^/]")
            i += 1
            continue
        out.append(re.escape(char))
        i += 1
    body = "".join(out)
    flags = re.IGNORECASE if casefold else 0
    return re.compile("^" + body + "$", flags)


def match_any(path: str, patterns, *, casefold: bool = False) -> str | None:
    for pattern in patterns or ():
        if match(path, pattern, casefold=casefold):
            return pattern
    return None


def any_match(paths, patterns, *, casefold: bool = False) -> bool:
    return any(match_any(path, patterns, casefold=casefold) for path in paths)
