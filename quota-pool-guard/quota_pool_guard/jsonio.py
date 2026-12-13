"""정규 JSON 직렬화·제어문자 정리·CLI 봉투 (`docs/PLAN.md` §2.2, §10.4, §12.3)."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from typing import Any, Iterable, TextIO

from .errors import WARNING_CODES

CLI_SCHEMA = "qpg-cli/1"
STATUS_SCHEMA = "qpg-status/1"
CHAIN_SCHEMA = "qpg-chain/1"

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_REDACT = re.compile(r"(?i)\b(token|secret|password|passwd|api[_-]?key)\b(\s*[:=]\s*)\S+")


def sanitize(text: str) -> str:
    """ANSI/OSC52·C0/C1 제어문자 제거. `\\n`·`\\t`는 남긴다(리포트·정렬용)."""
    if not text:
        return ""
    cleaned = _OSC.sub("", text)
    cleaned = _ANSI.sub("", cleaned)
    cleaned = cleaned.replace("\x1b", "")
    return _CTRL.sub("", cleaned)


def one_line(text: str, *, limit: int = 400) -> str:
    """사람용 한 줄 출력: 줄바꿈·탭을 공백으로 접는다."""
    flat = sanitize(text).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    flat = re.sub(r" {2,}", " ", flat).strip()
    if len(flat) > limit:
        flat = flat[: limit - 1] + "…"
    return flat


def redact(text: str) -> str:
    """`token=...`·`api_key: ...` 같은 값을 `***`로 가린다."""
    if not text:
        return ""
    return _REDACT.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def dumps(obj: Any) -> str:
    """정규 JSON(키 정렬·구분자 고정·비ASCII 그대로)."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def dumps_pretty(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest(obj: Any) -> str:
    return sha256_hex(dumps(obj))


def normalize_warnings(warnings: Iterable[str]) -> list[str]:
    """중복 제거 + 사전순 정렬(§10.4)."""
    return sorted({w for w in warnings if w})


def envelope(
    command: str,
    *,
    data: Any = None,
    error: dict[str, Any] | None = None,
    warnings: Iterable[str] = (),
    ok: bool = True,
    at: str | None = None,
) -> dict[str, Any]:
    """`qpg-cli/1` 봉투 하나(§10.4)."""
    return {
        "schema": CLI_SCHEMA,
        "ok": bool(ok),
        "command": command,
        "at": at,
        "data": data,
        "error": error,
        "warnings": normalize_warnings(warnings),
    }


def ensure_utf8_stdio() -> None:
    """stdout/stderr를 UTF-8로(§2.2). 이미 감싼 스트림은 건드리지 않는다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError):  # 리다이렉트·이미 감싼 스트림
            continue


def write_line(text: str, stream: TextIO | None = None) -> None:
    """사람용·기계용 모든 줄은 여기로 나간다 — 직렬화 직전 `sanitize` 1회(§12.3)."""
    target = sys.stdout if stream is None else stream
    target.write(sanitize(text) + "\n")
    target.flush()


def emit_envelope(env: dict[str, Any], stream: TextIO | None = None) -> None:
    """봉투 1줄. 직렬화 직전 `sanitize` 1회."""
    line = sanitize(dumps(env))
    write_line(line, stream)


def warning_label(code: str) -> str:
    from .errors import WARNING_TABLE

    meaning = WARNING_TABLE.get(code)
    return code if meaning is None else f"{code} {meaning}"


def is_warning(code: str) -> bool:
    return code in WARNING_CODES
