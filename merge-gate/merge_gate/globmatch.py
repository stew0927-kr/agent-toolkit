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
import warnings


class GlobError(ValueError):
    """A glob pattern that cannot be translated into a regular expression.

    Raised instead of leaking ``re.error`` so the CLI can report a configuration
    problem (exit 2) instead of dying with a traceback.
    """

    def __init__(self, pattern: str, reason: str) -> None:
        super().__init__(f"invalid glob pattern {pattern!r}: {reason}")
        self.pattern = pattern
        self.reason = reason


def _char_class(body: str) -> str | None:
    """Translate ``[...]`` body to a regex class, or None when it is not one.

    ``[]``, ``[!]`` and ``[z-a]`` are what a human types by mistake; they are not
    regex classes. Returning None lets the caller report a configuration error
    instead of crashing on ``re.error`` — or silently matching the wrong thing.

    ``[`` inside a glob class is a literal bracket (``[[]`` matches ``[``), but in
    a regex class it starts a nested set: Python emits ``FutureWarning: Possible
    nested set`` on every compile and plans to reject it. It is escaped here, so
    the accepted glob stays quiet and keeps matching the literal character.
    """
    if body.startswith("!"):
        body = "^" + body[1:]
    candidate = "[" + body.replace("\\", "\\\\").replace("[", "\\[") + "]"
    try:
        with warnings.catch_warnings():
            # `[a&&b]`·`[a~~b]` 같은 집합 연산 표기는 글로브 문법이 아니다. 이때
            # re 는 FutureWarning 으로 "다른 뜻일 수 있다"고 알리는데, 게이트가
            # 설정을 읽을 때마다 stderr 에 흘리지 않도록 오류로 승격해 거절한다.
            warnings.simplefilter("error", FutureWarning)
            re.compile(candidate)
    except (re.error, FutureWarning):
        return None
    return candidate


#: '임의 길이 문자열' 토큰. 바로 옆에 붙으면 하나로 접을 수 있다(같은 언어).
_ANY_TOKENS = frozenset({".*", "(?:.*/)?", "[^/]*"})


def _append_any(out: list[str], token: str) -> None:
    """임의 길이 토큰을 붙이되, 바로 앞이 같은 종류면 접는다.

    ``**/**/x`` 는 ``**/x`` 와 같은 언어다. 접지 않으면 ``(?:.*/)?`` 가 겹쳐
    경로 길이와 ``**`` 개수에 대해 매칭 시간이 지수적으로 늘어난다(백트래킹 폭발).
    ``.*`` 가 섞이면 어떤 조합이든 결과는 ``.*`` 하나와 같다.
    """
    prev = out[-1] if out and out[-1] in _ANY_TOKENS else None
    if prev is not None and token in _ANY_TOKENS:
        if prev == ".*" or token == ".*":
            out[-1] = ".*"
            return
        if prev == token:
            return
    out.append(token)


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
                    _append_any(out, "(?:.*/)?")
                    j += 1
                else:
                    _append_any(out, ".*")
                i = j
                continue
            _append_any(out, "[^/]*")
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
                cls = _char_class(pattern[i + 1 : j])
                if cls is None:
                    raise GlobError(pattern, f"invalid character class {pattern[i : j + 1]!r}")
                out.append(cls)
                i = j
        else:
            out.append(re.escape(char))
        i += 1
    out.append("$")
    try:
        return re.compile("".join(out))
    except re.error as exc:
        raise GlobError(pattern, str(exc)) from exc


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
