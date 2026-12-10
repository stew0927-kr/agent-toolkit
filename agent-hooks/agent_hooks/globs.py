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
import warnings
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


def _class_regex(body: str) -> str | None:
    """`[...]` 내용을 정규식 클래스로. 정규식 클래스가 아니면 None.

    `[!]`·`[z-a]`처럼 사람이 잘못 쓴 클래스가 `re.error`로 훅을 죽이지 않도록
    호출자가 리터럴로 되돌릴 수 있게 None을 돌려준다.

    글로브에서 `[`는 클래스 안에서 리터럴 브래킷이다(`[[]` → `[`). 그대로
    정규식에 넣으면 중첩 집합으로 해석돼 Python이 매번
    `FutureWarning: Possible nested set`을 내고(추후 오류 예정), 훅 stderr에
    그 경고가 그대로 흐른다. 이스케이프해서 뜻대로 매칭한다.
    """
    if body.startswith("!"):
        body = "^" + body[1:]
    candidate = "[" + body.replace("\\", "\\\\").replace("[", "\\[") + "]"
    try:
        with warnings.catch_warnings():
            # `[a&&b]` 같은 집합 연산 표기는 글로브 문법이 아니다. re가 내는
            # FutureWarning을 오류로 승격해 "쓸 수 없는 클래스"로 돌려준다.
            warnings.simplefilter("error", FutureWarning)
            re.compile(candidate)
    except (re.error, FutureWarning):
        return None
    return candidate


def pattern_error(pattern: str) -> str | None:
    """글로브 패턴이 쓸 수 있는 형태인지 검사한다. 문제가 없으면 None.

    설정 검증(`config.validate`)이 이 함수로 잘못된 패턴을 미리 잡아
    훅 실행 중이 아니라 설정 로드 시점에 경고한다.
    """
    text = str(pattern).strip().replace("\\", "/")
    i = 0
    while True:
        start = text.find("[", i)
        if start == -1:
            return None
        end = text.find("]", start + 1)
        if end == -1:
            return None
        if _class_regex(text[start + 1 : end]) is None:
            return f"잘못된 문자 클래스: {text[start : end + 1]}"
        i = end + 1


#: '임의 길이 문자열' 토큰. 바로 옆에 붙으면 하나로 접을 수 있다(같은 언어).
_ANY_TOKENS = frozenset({".*", "(?:.*/)?", "[^/]*"})


def _append_any(out: list[str], token: str) -> None:
    """임의 길이 토큰을 붙이되, 바로 앞이 같은 종류면 접는다.

    `**/**/x` 는 `**/x` 와 같은 언어다. 접지 않으면 `(?:.*/)?` 가 겹쳐
    경로 길이에 대해 매칭 시간이 지수적으로 늘어난다(백트래킹 폭발).
    `.*` 가 섞이면 어떤 조합이든 결과는 `.*` 하나와 같다.
    """
    prev = out[-1] if out and out[-1] in _ANY_TOKENS else None
    if prev is not None and token in _ANY_TOKENS:
        if prev == ".*" or token == ".*":
            out[-1] = ".*"
            return
        if prev == token:
            return
    out.append(token)


def _translate(pattern: str) -> list[str]:
    """glob 한 개를 정규식 토큰 목록으로."""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if pattern[i : i + 3] == "**/":
                _append_any(out, "(?:.*/)?")
                i += 3
                continue
            if pattern[i : i + 2] == "**":
                _append_any(out, ".*")
                i += 2
                continue
            _append_any(out, "[^/]*")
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
            cls = _class_regex(pattern[i + 1 : end])
            # 쓸 수 없는 클래스는 리터럴로 되돌린다 — 매칭 중에는 절대 예외를 내지 않는다.
            out.append(cls if cls is not None else re.escape(pattern[i : end + 1]))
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
    return out


@lru_cache(maxsize=2048)
def _regex_for(pattern: str, anchor: bool) -> re.Pattern[str]:
    tokens: list[str] = []
    if not anchor:
        # `/`로 시작하지 않는 패턴은 경로 어디에서든 매칭된다. 본문이 `**`로
        # 시작하면 이 접두 토큰은 `_append_any`가 접어 준다(의미 동일).
        tokens.append(r"(?:.*/)?")
    for token in _translate(pattern):
        _append_any(tokens, token)
    return re.compile("^" + "".join(tokens) + "$")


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
