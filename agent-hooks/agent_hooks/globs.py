"""경로 정규화와 glob 매칭.

Claude Code는 `tool_input.file_path`를 절대 경로로 주지만, Windows에서는 역슬래시가
섞이고 대소문자가 다를 수 있다. 같은 파일을 두 이름으로 읽고 쓰는 우회를 줄이려면
비교 전에 한 가지 표기로 모아야 한다.

glob은 `.gitignore`에 가까운 축소판이다.
- `**/` 0개 이상의 디렉터리, `**` 임의 문자
- `*` 한 경로 조각 안의 임의 문자, `?` 한 글자, `[abc]`
- `{a,b}` 대안
- 슬래시가 없는 패턴은 **파일 이름**과 비교한다(`.env` → `src/.env`도 매칭).
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

_WIN_DRIVE = re.compile(r"^([A-Za-z]):(/.*)?$")


def _collapse(path: str) -> str:
    """`/`로 시작하는 경로의 `.`/`..`/중복 슬래시 정리."""
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            elif not path.startswith("/"):
                parts.append("..")
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def normalize_path(
    path: str,
    cwd: str | None = None,
    casefold: bool | None = None,
    real: bool = False,
) -> str:
    """비교 가능한 정규 경로(`/` 구분, 절대, 선택적 소문자화)."""
    if casefold is None:
        casefold = os.name == "nt"
    raw = os.path.expanduser(str(path)).strip().replace("\\", "/")
    if real:
        raw = _realpath(raw)
    if _WIN_DRIVE.match(raw):
        m = _WIN_DRIVE.match(raw)
        drive = m.group(1).upper()
        rest = m.group(2) or "/"
        collapsed = _collapse(rest)
        out = drive + ":" + (collapsed if collapsed != "/" else "/")
    elif raw.startswith("//"):
        head, _, tail = raw[2:].partition("/")
        out = "//" + head + _collapse("/" + tail)
    elif raw.startswith("/"):
        out = _collapse(raw)
    else:
        base = cwd if cwd is not None else os.getcwd()
        base_norm = normalize_path(base, cwd=os.getcwd(), casefold=False)
        out = _collapse(base_norm.rstrip("/") + "/" + raw)
    if casefold:
        out = out.casefold()
    return out


def _realpath(path: str) -> str:
    try:
        if os.path.exists(path):
            return os.path.realpath(path).replace("\\", "/")
        parent = os.path.dirname(path) or "."
        if os.path.isdir(parent):
            return os.path.join(os.path.realpath(parent), os.path.basename(path)).replace("\\", "/")
    except OSError:
        pass
    return path


def join(base: str, *parts: str) -> str:
    return normalize_path(os.path.join(base, *parts), casefold=False)


def _expand_braces(pattern: str) -> list[str]:
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    out: list[str] = []
    for alt in m.group(1).split(","):
        out.extend(_expand_braces(pattern[: m.start()] + alt + pattern[m.end():]))
    return out


def _translate(pattern: str) -> str:
    """glob 한 개를 정규식 문자열로."""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if pattern[i : i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i : i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        if ch == "?":
            out.append("[^/]")
            i += 1
            continue
        if ch == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(r"\[")
                i += 1
                continue
            body = pattern[i + 1 : end]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = end + 1
            continue
        if ch == "\\":
            if i + 1 < n:
                out.append(re.escape(pattern[i + 1]))
                i += 2
                continue
            out.append(r"\\")
            i += 1
            continue
        out.append(re.escape(ch))
        i += 1
    return "".join(out)


@lru_cache(maxsize=2048)
def _regex_for(pattern: str, anchor: bool) -> re.Pattern[str]:
    prefix = "" if anchor else r"(?:.*/)?"
    body = prefix + _translate(pattern)
    try:
        return re.compile("^" + body + "$")
    except re.error:
        # `config/[!].json`처럼 빈 문자 클래스를 만드는 오타는 정규식 컴파일을 터뜨린다.
        # 훅에서 예외가 나면 가드가 "오류"로 끝나고, allow 경로에서는 통과로 보인다.
        # 매칭 함수는 어떤 패턴에도 답을 내야 하므로 리터럴 비교로 폴백한다.
        return re.compile("^" + prefix + re.escape(pattern) + "$")


def match_glob(pattern: str, path: str, casefold: bool = False) -> bool:
    """패턴 하나와 정규 경로 비교. `/`로 시작하지 않는 패턴은 경로 어디에서든 매칭된다."""
    pat = str(pattern).strip().replace("\\", "/")
    if not pat:
        return False
    if pat.endswith("/"):
        pat += "**"
    target = str(path).replace("\\", "/")
    if casefold:
        pat = pat.casefold()
        target = target.casefold()
    anchor = pat.startswith("/")
    for expanded in _expand_braces(pat):
        if _regex_for(expanded, anchor).match(target):
            return True
    return False


def any_match(patterns, path: str, casefold: bool = False) -> str | None:
    """매칭된 첫 패턴을 돌려준다(없으면 None)."""
    for pattern in patterns or ():
        if match_glob(pattern, path, casefold=casefold):
            return pattern
    return None
