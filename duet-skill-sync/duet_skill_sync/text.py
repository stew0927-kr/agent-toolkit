"""해시·정규화·새니타이즈·토큰 근사·원자적 쓰기 (§3.3)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from .errors import InputError, PolicyError

if TYPE_CHECKING:  # pragma: no cover
    from .models import Policy

HAN_RE = re.compile(r"[\u1100-\u11FF\u3131-\u318E\uAC00-\uD7A3]")
_CONTROL_RE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f"
    "\u202a-\u202e\u2066-\u2069"
    "\u200b-\u200d\ufeff]"
)
_SENTENCE_PUNCT = "。.!?！？"


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def normalize_text(raw: str) -> str:
    """① BOM 제거 ② CRLF/CR→LF ③ NFC ④ 줄 끝 공백 ⑤ 빈 줄 3+→2 ⑥ 앞뒤 ⑦ '\\n' 1개."""
    if raw is None:
        return ""
    text = raw.replace("\ufeff", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    lines = [line.rstrip() for line in text.split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if line == "":
            blank += 1
            if blank >= 3:
                continue
            out.append("")
        else:
            blank = 0
            out.append(line)
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    if not out:
        return ""
    return "\n".join(out) + "\n"


def detect_eol(raw: str) -> str:
    if raw is None:
        return "lf"
    crlf = raw.count("\r\n")
    lone_lf = raw.count("\n") - crlf
    lone_cr = raw.count("\r") - crlf
    if crlf and (lone_lf or lone_cr):
        return "mixed"
    if crlf or lone_cr:
        return "crlf"
    return "lf"


def decode_bytes(data: bytes, *, allow_cp949: bool = False) -> tuple[str, str, bool]:
    had_bom = data.startswith(b"\xef\xbb\xbf")
    try:
        text = data.decode("utf-8-sig")
        return text, ("utf-8-sig" if had_bom else "utf-8"), had_bom
    except UnicodeDecodeError:
        if allow_cp949:
            try:
                return data.decode("cp949"), "cp949", False
            except UnicodeDecodeError as exc:
                raise InputError("DSS-E003", detail=f"utf-8/cp949: {exc.reason}") from exc
        raise InputError("DSS-E003", detail="not utf-8 and --allow-cp949 is off")


def strip_controls(text: str, *, keep_newline: bool = True) -> tuple[str, int]:
    count = 0

    def repl(m: "re.Match[str]") -> str:
        nonlocal count
        ch = m.group(0)
        if keep_newline and ch == "\n":
            return ch
        if keep_newline and ch == "\t":
            return ch
        count += 1
        return "\\u%04x" % ord(ch)

    return _CONTROL_RE.sub(repl, text), count


def sanitize_preview(text: str, *, max_chars: int = 120) -> str:
    if text is None:
        return ""
    out = unicodedata.normalize("NFC", text)
    out = out.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    out = out.replace("\t", " ").replace("\u2028", " ").replace("\u2029", " ")
    out, _ = strip_controls(out)
    out = out.replace("`", "′")
    out = re.sub(r"(?<!\\)\|", lambda _m: "\\|", out)
    out = re.sub(r" {2,}", " ", out).strip()
    if len(out) <= max_chars:
        return out
    return out[: max(0, max_chars - 1)] + "…"


def redact_secrets(text: str, patterns: Sequence[tuple[str, str]]) -> tuple[str, int]:
    total = 0
    out = text
    for kind, pattern in patterns:
        try:
            rx = re.compile(pattern)
        except re.error:  # pragma: no cover - 팩 검증이 먼저 막는다
            continue
        out, n = rx.subn("[redacted:%s]" % kind, out)
        total += n
    return out, total


def estimate_tokens(text: str) -> int:
    han = len(HAN_RE.findall(text or ""))
    other = len(text or "") - han
    return han + (other + 3) // 4


def hash_sources(pairs: Sequence[tuple[str, str]]) -> str:
    payload = "".join(f"{rel}\0{sha}\n" for rel, sha in sorted(pairs))
    return sha256_hex(payload.encode("utf-8"))


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InputError("DSS-E009", detail=str(exc)) from exc
    fd = -1
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".dss-", dir=str(parent))
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        tmp = ""
    except OSError as exc:
        raise InputError("DSS-E009", detail=str(exc)) from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:  # pragma: no cover
                pass
        if tmp:
            try:
                os.remove(tmp)
            except OSError:  # pragma: no cover
                pass


def read_text_file(path: Path) -> str:
    data = Path(path).read_bytes()
    text, _enc, _bom = decode_bytes(data, allow_cp949=True)
    return text


def compare_norm(text: str) -> str:
    out = unicodedata.normalize("NFC", text or "").casefold()
    kept = []
    for ch in out:
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("S"):
            kept.append(" ")
        elif cat.startswith("Z"):
            kept.append(" ")
        else:
            kept.append(ch)
    return re.sub(r"\s+", " ", "".join(kept)).strip()


_SECRET_PACK_CACHE: list[tuple[str, str]] | None = None


def _pack_secret_patterns() -> list[tuple[str, str]]:
    """data/lint-rules.v1.json 의 secret_scan 신호 — 린트와 같은 목록(단일 출처)."""
    global _SECRET_PACK_CACHE
    if _SECRET_PACK_CACHE is not None:
        return list(_SECRET_PACK_CACHE)
    out: list[tuple[str, str]] = []
    try:
        path = Path(__file__).resolve().parent / "data" / "lint-rules.v1.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        for rule in raw.get("rules", []):
            if rule.get("detector") != "secret_scan":
                continue
            for sig in rule.get("signals", []):
                rx = sig.get("regex")
                if rx:
                    out.append((str(sig.get("kind", "secret")), str(rx)))
    except (OSError, ValueError):  # pragma: no cover - 팩이 없으면 빈 목록
        out = []
    _SECRET_PACK_CACHE = list(out)
    return list(out)


def secret_patterns(policy: "Policy") -> tuple[tuple[str, str], ...]:
    out = _pack_secret_patterns()
    extra = []
    if policy is not None:
        extra = list(policy.get("secrets.extra_patterns", []) or [])
    for item in extra:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            out.append((str(item[0]), str(item[1])))
        elif isinstance(item, dict) and item.get("kind") and item.get("regex"):
            out.append((str(item["kind"]), str(item["regex"])))
    return tuple(out)


def clip_preview(text: str, *, secrets: Sequence[tuple[str, str]], max_chars: int = 120) -> str:
    if secrets:
        text, _ = redact_secrets(text, secrets)
    return sanitize_preview(text, max_chars=max_chars)


def snippet_hash_for(text: str, *, kind: str | None) -> str:
    if kind is None:
        return sha256_hex(normalize_text(text))
    body = text or ""
    head = body[:2]
    tail = body[-2:] if len(body) >= 2 else body
    return sha256_hex(f"{kind}\u241f{len(body)}\u241f{head}\u241f{tail}")


def escape_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def indent(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line if line else line for line in (text or "").split("\n"))


def truncate(text: str, limit: int, marker: str = "…") -> str:
    text = text or ""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(marker):
        return text[:limit]
    return text[: limit - len(marker)] + marker


def first_line(text: str) -> str:
    for line in (text or "").split("\n"):
        if line.strip():
            return line.strip()
    return ""


def join_blocks(blocks: Sequence[str], sep: str = "\n\n") -> str:
    return sep.join(b for b in blocks if b)


def split_sentence_candidates(line: str) -> list[tuple[int, int]]:
    """한 줄을 문장 경계로 나눈 (start, end) 열 구간 목록(1-based, end exclusive)."""
    spans: list[tuple[int, int]] = []
    start = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch in _SENTENCE_PUNCT:
            nxt = line[i + 1] if i + 1 < n else " "
            if nxt in (" ", "") or not nxt.strip():
                prev = line[i - 1] if i > 0 else ""
                is_abbrev = False
                if ch == "." and prev:
                    # 앞 토큰이 영문 1글자 또는 숫자이고 뒤가 공백이면 분리하지 않는다
                    if prev.isdigit():
                        is_abbrev = True
                    elif prev.isalpha() and prev.isascii():
                        j = i - 2
                        while j >= 0 and line[j].isalpha():
                            j -= 1
                        is_abbrev = (i - 1 - j) == 1
                if not is_abbrev:
                    end = i + 1
                    spans.append((start, end))
                    start = end
        i += 1
    if start < n:
        spans.append((start, n))
    return [(s, e) for s, e in spans if line[s:e].strip()]


def check_no_control_for_body(text: str) -> int:
    _out, n = strip_controls(text)
    return n


def policy_error_budget(actual: int, limit: int, label: str) -> None:
    raise PolicyError("DSS-P002", detail=f"{label}: {actual} > {limit}")
