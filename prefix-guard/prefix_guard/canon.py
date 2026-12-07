"""표준 렌더 2종과 지문 (§4). 파일·네트워크·시각을 모른다."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Mapping

from .models import Fingerprints, Policy, Rendered, RENDER_VERSION, Snapshot

TAG_TOOLS, TAG_SYSTEM, TAG_MESSAGES = "\x1eT", "\x1eS", "\x1eM"
TOOL_PREFIX, MSG_PREFIX, FIELD_SEP, PART_PREFIX = "\x02", "\x04", "\x00", "\x01"

_TOOL_KNOWN = {"function", "name", "description", "parameters", "input_schema"}
_SENTINELS = frozenset("\x00\x01\x02\x04\x1e\x7f")
_SHRINK_LIMIT = 8192
_SHRINK_DEPTH = 32


# ---------------------------------------------------------------- 직렬화

def _canon_default(value: Any) -> str:
    """`json`이 모르는 값을 **결정적으로** 문자열화한다(감사 m9)."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return "<unrepresentable:%s>" % type(value).__name__


def canon(value: Any) -> str:
    """정규 JSON. 키 정렬·공백 없음·비ASCII 보존·NaN 거부."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=_canon_default)


def frame(tag: str, payload: str) -> str:
    """길이 프레이밍: 태그 + UTF-8 바이트 길이 + 개행 + 본문 + 개행."""
    return "[%s:%d]\n%s\n" % (tag, len(payload.encode("utf-8")), payload)


def esc(text: str) -> str:
    """정렬 텍스트용 이스케이프(감사 M8). 센티널 문자를 `\\x7f` + 2 hex로 바꾼다."""
    if not any(ch in _SENTINELS for ch in text):
        return text
    out = []
    for ch in text:
        if ch in _SENTINELS:
            out.append("\x7f%02x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------- 정규화

def _shrink(value: Any, *, limit: int = _SHRINK_LIMIT, depth: int = 0) -> Any:
    """거대한 base64/데이터 문자열을 해시로 접는다(메모리 2배 방지)."""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return "<sha256:%s:%d>" % (hashlib.sha256(value.encode("utf-8")).hexdigest()[:16],
                                   len(value))
    if depth >= _SHRINK_DEPTH:
        return "<depth-limit>"
    if isinstance(value, Mapping):
        return {k: _shrink(v, limit=limit, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_shrink(v, limit=limit, depth=depth + 1) for v in value]
    if isinstance(value, tuple):
        return [_shrink(v, limit=limit, depth=depth + 1) for v in value]
    return value


def _blob_of(part: Mapping[str, Any]) -> str:
    """이미지·파일 파트의 원바이트 후보를 한 곳에서 꺼낸다."""
    for key in ("data", "base64"):
        value = part.get(key)
        if isinstance(value, str):
            return value
    source = part.get("source")
    if isinstance(source, Mapping):
        for key in ("data", "base64", "url"):
            value = source.get(key)
            if isinstance(value, str):
                return value
    image_url = part.get("image_url")
    if isinstance(image_url, Mapping) and isinstance(image_url.get("url"), str):
        return image_url["url"]
    if isinstance(image_url, str):
        return image_url
    return ""


def _digest(part: Mapping[str, Any]) -> str:
    return hashlib.sha256(_blob_of(part).encode("utf-8")).hexdigest()[:16]


def _size(part: Mapping[str, Any]) -> int:
    return len(_blob_of(part))


def normalize_tool(tool: Any) -> dict[str, Any]:
    """OpenAI({type:function, function:{...}})와 Anthropic({name, ...})을 한 모양으로."""
    fn = None
    if isinstance(tool, Mapping) and isinstance(tool.get("function"), Mapping):
        fn = tool.get("function")
    src = fn if fn is not None else tool
    extra: dict[str, Any] = {}
    if isinstance(tool, Mapping):
        for key, value in tool.items():
            if key not in _TOOL_KNOWN:
                extra[key] = _shrink(value)
    if fn is not None:
        extra.pop("type", None)          # OpenAI 봉투의 type만 버린다(감사 M4)
        for key, value in fn.items():
            if key not in ("name", "description", "parameters", "input_schema"):
                extra[key] = _shrink(value)
    if not isinstance(src, Mapping):
        return {"name": "", "description": "", "schema": _shrink(src),
                "extra": {"raw_type": type(src).__name__}}
    return {
        "name": str(src.get("name", "")),
        "description": str(src.get("description", "")),
        "schema": _shrink(src.get("parameters", src.get("input_schema"))),
        "extra": extra,
    }


def normalize_part(part: Any) -> Any:
    if isinstance(part, str):
        return {"type": "text", "text": part}
    if not isinstance(part, Mapping):
        return {"type": "unknown", "value": _shrink(part)}
    kind = str(part.get("type", ""))
    if kind == "image" or "image_url" in part:
        # 원본 키를 **보존**한다(cache_control·source·annotations — 감사 M5).
        out = {k: _shrink(v) for k, v in part.items()}
        out["sha256"] = _digest(part)
        out["bytes"] = _size(part)
        return out
    if kind == "tool_result":
        out = {k: _shrink(v) for k, v in part.items()}
        out["content"] = normalize_content(part.get("content"))
        return out
    return _shrink(part)


def normalize_content(content: Any) -> Any:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return [normalize_part(p) for p in content]
    return _shrink(content)


def normalize_message(message: Any) -> dict[str, Any]:
    if not isinstance(message, Mapping):
        return {"role": "", "content": content_text(message)}
    out: dict[str, Any] = {"role": str(message.get("role", ""))}
    out["content"] = normalize_content(message.get("content"))
    for key, value in message.items():
        if key not in ("role", "content"):
            out[key] = _shrink(value)      # tool_calls·name·tool_call_id 등 보존
    return out


def normalize_system(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value                       # 공백을 자르지 않는다(내용이 곧 캐시 키)
    if isinstance(value, list):
        parts = []
        for part in value:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                parts.append(content_text(part))
        return "\n".join(parts)
    return canon(_shrink(value))


def content_text(content: Any) -> str:
    """정렬 텍스트용 평탄화. 구조는 버리고 '같은 자리인가'만 남긴다."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return canon(_shrink(content))
    out = []
    for part in content:
        if isinstance(part, str):
            out.append(part)
        elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
            out.append(part["text"])
        elif isinstance(part, Mapping):
            kind = str(part.get("type", "?"))
            blob = canon(_shrink(part))
            out.append(PART_PREFIX + kind + ":"
                       + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16])
        else:
            out.append(canon(part))
    return "\n".join(out)


def message_role(message: Any) -> str:
    if isinstance(message, Mapping):
        return str(message.get("role", ""))
    return ""


# ---------------------------------------------------------------- 렌더

def render(snapshot: Snapshot) -> Rendered:
    tools_c = "".join(frame("T", canon(normalize_tool(t))) for t in snapshot.tools)
    system_text = normalize_system(snapshot.system)
    frames = tuple(frame("M", canon(normalize_message(m))) for m in snapshot.messages)

    canonical_tools = TAG_TOOLS + tools_c
    canonical_system = TAG_SYSTEM + system_text
    canonical_messages = TAG_MESSAGES + "".join(frames)

    # ---- 정렬 텍스트 (오프셋 전용) ----
    tools_a = "".join(TOOL_PREFIX + canon(normalize_tool(t)) for t in snapshot.tools)
    system_a = esc(system_text)
    starts: list[int] = []
    parts: list[str] = []
    cursor = 0
    for m in snapshot.messages:
        nm = normalize_message(m)          # 정규화 1회 공유 — 원소가 매핑이 아니어도 안전(M1)
        piece = (MSG_PREFIX + esc(str(nm.get("role", ""))) + FIELD_SEP
                 + esc(content_text(nm.get("content"))))
        starts.append(cursor)
        parts.append(piece)
        cursor += len(piece)
    messages_a = "".join(parts)
    aligned = tools_a + system_a + messages_a

    return Rendered(
        canonical_prefix=canonical_tools + canonical_system + canonical_messages,
        canonical_tools=canonical_tools,
        canonical_system=canonical_system,
        canonical_messages=canonical_messages,
        aligned=aligned,
        aligned_tools_len=len(tools_a),
        aligned_system_len=len(system_a),
        aligned_messages_start=len(tools_a) + len(system_a),
        msg_starts=tuple(starts),
        message_frames=frames,
    )


# ---------------------------------------------------------------- 지문

def settings_effective(settings: Mapping[str, Any] | None, policy: Policy) -> dict[str, Any]:
    data = dict(settings or {})
    for key in policy.settings_ignored:
        data.pop(key, None)
    return data


def fingerprints(snapshot: Snapshot, rendered: Rendered, policy: Policy) -> Fingerprints:
    version = RENDER_VERSION + "\n"
    effective = settings_effective(snapshot.settings, policy)
    effective_json = canon(effective)
    tool_items = [canon(normalize_tool(t)) for t in snapshot.tools]

    prefix = digest(version + rendered.canonical_prefix)
    tools = digest(version + rendered.canonical_tools)
    tools_set = digest(version + canon(sorted(tool_items)))
    system = digest(version + rendered.canonical_system)
    messages = digest(version + rendered.canonical_messages)
    settings = digest(version + effective_json)
    model = digest(version + snapshot.model)
    message_hashes = tuple(digest(version + f) for f in rendered.message_frames)
    cache_key = digest(version + "K\n" + snapshot.model + "\n" + effective_json + "\n" + prefix)

    return Fingerprints(
        prefix=prefix, cache_key=cache_key, tools=tools, tools_set=tools_set,
        system=system, messages=messages, settings=settings, model=model,
        message_hashes=message_hashes, settings_effective=effective,
    )
