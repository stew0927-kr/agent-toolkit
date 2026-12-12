"""해시·정규화·리다크션·제어문자·원자적 쓰기 (L1)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

from .errors import CfbError

CONTROL_RE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    "\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
ESC_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\)")

SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("anthropic_key", r"sk-ant-[A-Za-z0-9_-]{16,}"),
    ("openai_key", r"sk-[A-Za-z0-9_-]{16,}"),
    ("bearer", r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
    ("x_api_key", r"(?i)\bx-api-key\s*[:=]\s*\S{12,}"),
    ("github_token", r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    ("aws_key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("aws_secret", r"(?i)\baws_secret_access_key\b\s*[:=]\s*\S{20,}"),
    ("google_key", r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("generic_kv", r"(?i)(?<![A-Za-z0-9_])(?:[A-Za-z0-9]+[_-])*(token|secret|password|passwd|"
                   r"api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|"
                   r"private[_-]?key|secret[_-]?key)[A-Za-z0-9_]*\s*[:=]\s*[\"']?[^\s\"']{8,}"),
)

_OSC52_RE = re.compile(r"\x1b\]52;[^\x07\x1b]*(?:\x07|\x1b\\)")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ESC_SEQ_RE = re.compile(r"\x1b[PX^_X][^\x1b]*\x1b\\")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def to_bytes(text: str) -> bytes:
    return text.encode("utf-8")


def normalize_text(raw: str, *, max_bytes: int | None = None) -> str:
    if not isinstance(raw, str):
        raise CfbError("CFB-E104", detail="문자열이 아닙니다")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw = unicodedata.normalize("NFC", raw)
    lines = [line.rstrip(" \t") for line in raw.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    out: list[str] = []
    blank = 0
    for line in lines:
        if line == "":
            blank += 1
            if blank <= 2:
                out.append(line)
        else:
            blank = 0
            out.append(line)
    text = "\n".join(out)
    if text:
        text += "\n"
    if max_bytes is not None and len(text.encode("utf-8")) > max_bytes:
        raise CfbError("CFB-E111",
                       detail=f"정규화 후 {len(text.encode('utf-8'))}바이트 > {max_bytes}")
    return text


def detect_eol(raw: str) -> str:
    crlf = raw.count("\r\n")
    rest = raw.replace("\r\n", "")
    lf = rest.count("\n")
    cr = rest.count("\r")
    kinds = sum(1 for n in (crlf, lf, cr) if n > 0)
    if kinds > 1:
        return "mixed"
    if crlf:
        return "crlf"
    return "lf"


def sanitize_controls(text: str, *, keep_newline: bool = True) -> tuple[str, int]:
    if not isinstance(text, str):
        return "", 0
    count = 0
    def _sub(m: re.Match) -> str:
        nonlocal count
        count += 1
        return ""
    out = CONTROL_RE.sub(_sub, text)
    if not keep_newline:
        n = out.count("\n") + out.count("\t")
        out = out.replace("\n", "").replace("\t", "")
        count += n
    return out, count


def neutralize_escapes(text: str) -> tuple[str, int]:
    if not isinstance(text, str) or "\x1b" not in text:
        return text, 0
    total = 0
    text, n = _OSC52_RE.subn("[OSC52]", text)
    total += n
    text, n = _OSC_RE.subn("[OSC]", text)
    total += n
    text, n = _CSI_RE.subn("[ESC]", text)
    total += n
    text, n = _ESC_SEQ_RE.subn("[ESC-SEQ]", text)
    total += n
    return text, total


def redact(text: str, patterns: Sequence[tuple[str, str]]) -> tuple[str, int]:
    if not isinstance(text, str):
        return "", 0
    total = 0
    holders: dict[str, str] = {}

    def protect(source: str) -> str:
        def _hold(match: re.Match) -> str:
            key = f"\x00R{len(holders)}\x00"
            holders[key] = match.group(0)
            return key
        return re.sub(r"\[REDACTED:[A-Za-z0-9_]+\]", _hold, source)

    for kind, pattern in patterns:
        text = protect(text)
        try:
            text, n = re.subn(pattern, f"[REDACTED:{kind}]", text)
        except re.error:
            continue
        total += n
    for key, value in holders.items():
        text = text.replace(key, value)
    return text, total


def redact_env(text: str, values: Sequence[str]) -> tuple[str, int]:
    if not isinstance(text, str):
        return "", 0
    total = 0
    for value in values:
        if not value or len(value) < 8:
            continue
        text, n = re.subn(re.escape(value), "[REDACTED:env]", text)
        total += n
    return text, total


_GROUP_RE = re.compile(r"\(([^()]*)\)([*+?{]?)")
_QUANT_RE = re.compile(r"[*+?]|\{\d+,?\d*\}")
_VAR_LOOKBEHIND = re.compile(r"\(\?<[=!][^()]*[*+]")


def regex_is_safe(pattern: str, *, strict_alternation: bool = False) -> bool:
    """ReDoS 휴리스틱(§15.5) — 완전 판정이 아니라 거칠게 위험한 것만 막는다.

    `strict_alternation=True`면 수량자가 붙은 그룹 안의 교대(`(a|aa)+`)도 위험으로 본다.
    실행 시간 예산(W032)이 없는 리다크션 패턴(extra_patterns)은 이 모드로 검사한다.
    """
    if len(pattern) > 200:
        return False
    if re.search(r"\\[1-9]", pattern):
        return False
    if _VAR_LOOKBEHIND.search(pattern):
        return False
    for match in _GROUP_RE.finditer(pattern):
        inner, tail = match.group(1), match.group(2)
        if tail in ("*", "+", "{"):
            if _QUANT_RE.search(inner):
                return False
            if strict_alternation and "|" in inner:
                return False
    # `(a|a)+` 같은 교대 중첩은 strict_alternation에서 잡고, 그래도 남는 형태는
    # grep의 시간 예산(W032)이 막는다.
    return True


def compile_patterns(extra: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """추가 리다크션 패턴. 잘못된 정규식과 ReDoS 위험 패턴을 모두 거절한다.

    이 패턴들은 실행기 출력(최대 1 MiB)에 그대로 적용되므로, 백트래킹이 폭발하는
    정규식을 허용하면 캡처·수집 경로가 무한정 멈춘다.
    """
    out = []
    for i, pattern in enumerate(extra):
        try:
            re.compile(pattern)
        except re.error as exc:
            raise CfbError("CFB-E109", detail=f"extra_patterns[{i}]: {exc}")
        if not regex_is_safe(pattern, strict_alternation=True):
            raise CfbError("CFB-E109",
                           detail=f"extra_patterns[{i}]: 위험한 정규식(ReDoS)")
        out.append((f"extra_{i}", pattern))
    return tuple(out)


def assert_redacted(obj: Any, *, patterns: Sequence[tuple[str, str]] = (),
                    env_values: Sequence[str] = ()) -> None:
    text = canonical_json(obj)
    for kind, pattern in tuple(SECRET_PATTERNS) + tuple(patterns):
        try:
            m = re.search(pattern, text)
        except re.error:
            continue
        if m is not None:
            raise CfbError("CFB-X013",
                           detail=f"pattern={kind} offset={m.start()}")
    for value in env_values:
        if value and len(value) >= 8 and value in text:
            raise CfbError("CFB-X013", detail="pattern=env")
    m = CONTROL_RE.search(text)
    if m is not None:
        raise CfbError("CFB-X013", detail=f"pattern=control offset={m.start()}")
    m = ESC_RE.search(text)
    if m is not None:
        raise CfbError("CFB-X013", detail=f"pattern=escape offset={m.start()}")


def sanitize_preview(text: str, *, max_chars: int = 120) -> str:
    if not text:
        return ""
    out, _ = neutralize_escapes(text)
    out, _ = sanitize_controls(out)
    out = out.replace("\n", " ").replace("\t", " ")
    out = re.sub(r" {2,}", " ", out).strip()
    return clip(out, max_chars)


def clip(text: str, limit: int, marker: str = "…") -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if len(marker) >= limit:
        return text[:limit]
    return text[: limit - len(marker)] + marker


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def read_text_limited(path: Path, *, max_bytes: int) -> tuple[str, bool]:
    try:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes + 1)
    except FileNotFoundError:
        raise CfbError("CFB-E101", detail=str(path))
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{path}: {exc}")
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    return data.decode("utf-8", errors="replace"), truncated


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _tmp_path(path: Path) -> Path:
    return path.with_name(f".tmp-{secrets.token_hex(6)}")


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    tmp = _tmp_path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise CfbError("CFB-E122", detail=f"{path}: {exc}")


def count_env_matches(text: str, values: Sequence[str]) -> int:
    total = 0
    for value in values:
        if value and len(value) >= 8:
            total += text.count(value)
    return total


def sanitize_url(url: str) -> tuple[str, bool]:
    """scheme+host+path만 남긴다. 쿼리·프래그먼트·userinfo 제거 여부를 함께 돌려준다."""
    if not url:
        return "", False
    try:
        parts = urlsplit(url)
    except ValueError:
        return "", True
    scheme = (parts.scheme or "").lower()
    if scheme != "https" or not parts.hostname:
        return "", True
    host = parts.hostname
    if ":" in host:            # IPv6
        host = f"[{host}]"
    netloc = host
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    path = parts.path or ""
    removed = bool(parts.query or parts.fragment or parts.username or parts.password)
    return f"https://{netloc}{path}", removed
