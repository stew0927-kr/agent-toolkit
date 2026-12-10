"""Glob matching with real `**` semantics.

`fnmatch` lets `*` cross directory separators, which makes ``*.py`` match
``src/deep/x.py``. That is wrong for an allow-list guard, so merge-gate uses
its own translator:

    *      matches any run of characters except "/"
    **     matches any run of characters including "/"
    **/    matches zero or more directories
    ?      matches one character except "/"
    [ab]   character class

A trailing "/" is treated as "/**".
"""

from __future__ import annotations

import re


def normalize_path(path: str) -> str:
    """Normalize a repository-relative path for matching."""
    text = str(path).replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    text = re.sub(r"/{2,}", "/", text)
    return text


def translate(pattern: str) -> re.Pattern[str]:
    pattern = normalize_path(pattern)
    if pattern.endswith("/"):
        pattern += "**"
    raw = pattern
    out: list[str] = ["^"]
    i, n = 0, len(pattern)
    while i < n:
        char = pattern[i]
        if char == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                if j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    j += 1
                else:
                    out.append(".*")
                i = j
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
            else:
                body = pattern[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(char))
        i += 1
    out.append("$")
    joined = "".join(out)
    try:
        return re.compile(joined)
    except re.error:
        # `[z-a]`처럼 잘못된 문자 범위는 컴파일을 터뜨린다. 설정 오타 하나로 게이트
        # 전체가 예외로 죽으면 판정 자체가 사라지므로, 그 패턴은 리터럴로 본다.
        return re.compile("^" + re.escape(raw) + "$")


def matches(path: str, pattern: str) -> bool:
    return translate(pattern).match(normalize_path(path)) is not None


def match_any(path: str, patterns) -> str | None:
    """Return the first pattern matching *path*, or None."""
    normalized = normalize_path(path)
    for pattern in patterns:
        if translate(pattern).match(normalized):
            return pattern
    return None


def match_any_raw(path: str, patterns) -> tuple[str, re.Pattern[str]] | None:
    """Return (pattern, compiled) for the first match (useful for caching)."""
    normalized = normalize_path(path)
    for pattern in patterns:
        compiled = translate(pattern)
        if compiled.match(normalized):
            return pattern, compiled
    return None
