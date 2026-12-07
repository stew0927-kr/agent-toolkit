"""입력 정규화 (§6): 라인 리더·스냅샷 파싱·usage 정규화·2패스 재정렬."""
from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, BinaryIO, Iterable, Iterator, Mapping

from .canon import normalize_system
from .errors import InputError, InternalError, StoreError
from .models import (CACHE_AFFECTING_EXTRAS, Policy, Provider, Snapshot, SourceRef,
                     Usage)

BOM = b"\xef\xbb\xbf"
DEFAULT_MAX_LINE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_TOOLS = 512
DEFAULT_MAX_MESSAGES = 10_000
DEFAULT_MAX_SESSIONS = 20_000
DEFAULT_MAX_SESSION_BYTES = 64 * 1024 * 1024
SKIPPABLE = frozenset({"PG-I001", "PG-I002", "PG-I003", "PG-I005", "PG-I016"})

_ALIASES = {
    "ts": ("ts", "timestamp", "time", "created_at"),
    "session_id": ("session_id", "session", "conversation_id", "thread_id"),
    "model": ("model", "model_id"),
    "system": ("system", "system_prompt", "instructions"),
    "tools": ("tools", "functions"),
    "messages": ("messages", "conversation"),
    "settings": ("settings", "config", "params", "options"),
    "usage": ("usage", "token_usage"),
}
_KNOWN_TOP = frozenset(name for names in _ALIASES.values() for name in names)


@dataclass(frozen=True)
class ParseLimits:
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES
    max_tools: int = DEFAULT_MAX_TOOLS
    max_messages: int = DEFAULT_MAX_MESSAGES
    max_sessions: int = DEFAULT_MAX_SESSIONS
    max_session_bytes: int = DEFAULT_MAX_SESSION_BYTES
    allow_large: bool = False

    @property
    def tools_cap(self) -> int:
        return 8_192 if self.allow_large else self.max_tools

    @property
    def messages_cap(self) -> int:
        return 200_000 if self.allow_large else self.max_messages


# ------------------------------------------------------------------ 시간대

def resolve_tz(name: str) -> tuple[Any, str | None]:
    """시간대 이름 → tzinfo. 기본 경로는 `timezone.utc` 객체이고 `ZoneInfo`를 쓰지 않는다."""
    cleaned = (name or "").strip()
    if cleaned.upper() in ("UTC", "Z", "GMT", ""):
        return timezone.utc, None
    try:
        from zoneinfo import ZoneInfo        # 이름을 준 경우에만 시도한다
        return ZoneInfo(cleaned), None
    except Exception:                        # 모듈 부재·DB 부재(tzdata 없음)
        return timezone(timedelta(hours=9)), "PG-W002"


def parse_ts(value: Any, *, assume_tz: str = "UTC") -> tuple[datetime, str | None]:
    """(UTC datetime, 경고 코드)를 돌려준다. naive면 경고 `PG-W002`를 함께 낸다."""
    if isinstance(value, bool):
        raise InputError("ts가 bool입니다", code="PG-I002")
    warn: str | None = None
    if isinstance(value, (int, float)):
        try:
            number = float(value)          # 10**400 같은 거대 정수 → OverflowError
        except (OverflowError, ValueError):
            raise InputError("ts 범위를 해석할 수 없습니다", code="PG-I003")
        sec = number / 1000.0 if number > 1e11 else number   # ms 휴리스틱
        try:
            dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise InputError("ts 범위를 해석할 수 없습니다", code="PG-I003")
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"          # 3.10의 fromisoformat은 'Z'를 모른다
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            raise InputError("ts 형식이 ISO8601이 아닙니다", code="PG-I003")
        if dt.tzinfo is None:
            tz, tz_warn = resolve_tz(assume_tz)
            dt = dt.replace(tzinfo=tz)
            warn = tz_warn or "PG-W002"    # naive ts → UTC(또는 --assume-tz) 가정
    else:
        raise InputError("ts가 문자열/숫자가 아닙니다", code="PG-I002")
    dt = dt.astimezone(timezone.utc)
    if not (datetime(2000, 1, 1, tzinfo=timezone.utc)
            <= dt <= datetime(2100, 1, 1, tzinfo=timezone.utc)):
        raise InputError("ts가 허용 범위(2000~2100) 밖입니다", code="PG-I003")
    return dt, warn


# ------------------------------------------------------------------ 라인 리더

class LineReader:
    """바이트 스트림을 라인 단위로 자르되, 라인 길이에 상한을 둔다."""

    def __init__(self, fh: BinaryIO, *, origin: str,
                 max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
                 chunk_size: int = 64 * 1024) -> None:
        self.fh = fh
        self.origin = origin
        self.max_line_bytes = max_line_bytes
        self.chunk_size = chunk_size
        self.blank_lines = 0
        self.bom_stripped = False
        self.lines_read = 0

    def _too_long(self, line_no: int, size: int) -> InputError:
        return InputError("라인 %d이(가) 상한(%d bytes)을 넘었습니다" % (line_no, self.max_line_bytes),
                          code="PG-I007",
                          detail={"line_no": line_no, "bytes": size,
                                  "limit": self.max_line_bytes},
                          hint="--max-line-bytes 상향 또는 입력 분할")

    def __iter__(self) -> Iterator[tuple[int, int, bytes]]:
        """O(N) 라인 분해 — 버퍼 연결/슬라이스 복사를 쓰지 않는다(감사 A-07)."""
        buf = bytearray()
        start = 0                 # 아직 처리하지 않은 줄의 시작(buf 안)
        scan = 0                  # 다음 개행 탐색 시작 위치
        consumed = 0              # buf[0]의 파일 오프셋
        line_no = 0
        first = True
        while True:
            chunk = self.fh.read(self.chunk_size)
            if not chunk:
                break
            if first:
                first = False
                if not buf and chunk.startswith(BOM):
                    chunk = chunk[len(BOM):]
                    consumed = len(BOM)
                self.bom_stripped = True
            buf += chunk
            while True:
                idx = buf.find(b"\n", scan)
                if idx < 0:
                    scan = len(buf)
                    pending = len(buf) - start
                    if pending > self.max_line_bytes:
                        raise self._too_long(line_no + 1, pending)
                    break
                size = idx - start
                line_no += 1
                if size > self.max_line_bytes:
                    raise self._too_long(line_no, size)
                raw = bytes(buf[start:idx])
                offset = consumed + start
                start = idx + 1
                scan = start
                if raw.endswith(b"\r"):
                    raw = raw[:-1]
                if not raw or not raw.strip():
                    self.blank_lines += 1
                else:
                    yield line_no, offset, raw
            if start >= self.chunk_size:
                consumed += start
                del buf[:start]
                scan -= start
                if scan < 0:
                    scan = 0
                start = 0
        if len(buf) > start:
            line_no += 1
            pending = len(buf) - start
            if pending > self.max_line_bytes:
                raise self._too_long(line_no, pending)
            raw = bytes(buf[start:])
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            if raw.strip():
                yield line_no, consumed + start, raw
            else:
                self.blank_lines += 1


def read_line_at(fh: BinaryIO, offset: int, max_line_bytes: int,
                 line_no: int) -> bytes:
    """2패스에서 색인한 오프셋을 다시 읽는다."""
    fh.seek(offset)
    raw = fh.readline()
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if raw.endswith(b"\r"):
        raw = raw[:-1]
    if len(raw) > max_line_bytes:
        raise InputError("라인 %d이(가) 상한을 넘었습니다" % line_no, code="PG-I007")
    return raw


# ------------------------------------------------------------------ JSON

def _reject_constant(value: str) -> Any:
    raise InputError("JSON에 NaN/Infinity는 허용되지 않습니다: %s" % value, code="PG-I001")


class _DupTracker:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def hook(self, pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                self.keys.append(key)
            out[key] = value
        return out


def _loads(text: str) -> tuple[Any, list[str]]:
    tracker = _DupTracker()
    try:
        value = json.loads(text, parse_constant=_reject_constant,
                           object_pairs_hook=tracker.hook)
    except InputError:
        raise
    except json.JSONDecodeError as exc:
        raise InputError("JSON 문법 오류: %s" % exc.msg, code="PG-I001",
                         detail={"pos": exc.pos, "line": exc.lineno, "col": exc.colno})
    except RecursionError:
        raise InputError("JSON이 너무 깊이 중첩되었습니다", code="PG-I001")
    except ValueError as exc:
        # CPython 3.11+ 정수 문자열 변환 한도(JSON 폭탄) 등 — 파싱 오류로 분류(감사 A-06).
        raise InputError("JSON 값을 해석할 수 없습니다: %s" % exc, code="PG-I001")
    return value, tracker.keys


# ------------------------------------------------------------------ usage

def _int_field(raw: Mapping[str, Any], key: str, issues: list[str]) -> int:
    if key not in raw or raw[key] is None:
        issues.append("missing:%s" % key)
        return 0
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        issues.append("type:%s" % key)
        return 0
    if value < 0:
        issues.append("negative:%s" % key)
        return value
    return value


def _details(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    return value if isinstance(value, Mapping) else {}


def _detail_int(details: Mapping[str, Any], key: str, issues: list[str],
                problems: list[str]) -> int:
    """OpenAI details.cached_tokens — 비정수/음수를 조용히 0으로 두지 않는다(감사 M4)."""
    if key not in details or details[key] is None:
        return 0
    value = details[key]
    if isinstance(value, bool) or not isinstance(value, int):
        issues.append("type:%s" % key)
        problems.append("type:%s" % key)
        return 0
    if value < 0:
        issues.append("negative:%s" % key)
        problems.append("negative:%s" % key)
    return value


def normalize_usage(raw: Any, *, provider_hint: str = "auto",
                    model: str = "") -> Usage | None:
    """프로바이더 usage를 하나의 의미로 정규화한다(§6.4). 예외를 올리지 않는다."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        return Usage(provider=Provider.UNKNOWN, input_total=0, cached_read=0,
                     cache_write=0, output=0, raw={}, valid=False,
                     issues=("PG-W011", "not_object"))
    issues: list[str] = []
    problems: list[str] = []

    def get(key: str, *, required: bool = False) -> int:
        if key not in raw or raw[key] is None:
            issues.append("missing:%s" % key)
            if required:
                problems.append("missing:%s" % key)
            return 0
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int):
            issues.append("type:%s" % key)
            problems.append("type:%s" % key)
            return 0
        if value < 0:
            issues.append("negative:%s" % key)
            problems.append("negative:%s" % key)
        return value

    hint = (provider_hint or "auto").lower()
    provider = Provider.UNKNOWN
    if hint == "anthropic":
        provider = Provider.ANTHROPIC
    elif hint == "openai":
        provider = Provider.OPENAI
    elif ("cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw):
        provider = Provider.ANTHROPIC
    elif ("prompt_tokens_details" in raw or "input_tokens_details" in raw
          or "prompt_tokens" in raw):
        provider = Provider.OPENAI

    output = 0
    for key in ("output_tokens", "completion_tokens"):
        if key in raw:
            output = get(key)
            break

    if provider is Provider.ANTHROPIC:
        base = get("input_tokens", required=True)
        cached = get("cache_read_input_tokens")
        write = get("cache_creation_input_tokens")
        total = base + cached + write
    elif provider is Provider.OPENAI:
        if "prompt_tokens" in raw:
            total = get("prompt_tokens", required=True)
            details_key = "prompt_tokens_details"
        else:
            total = get("input_tokens", required=True)
            details_key = "input_tokens_details"
        if details_key in raw and raw[details_key] is not None \
                and not isinstance(raw[details_key], Mapping):
            issues.append("type:%s" % details_key)
            problems.append("type:%s" % details_key)
        details = _details(raw, details_key)
        cached = _detail_int(details, "cached_tokens", issues, problems)
        write = 0
        if isinstance(raw.get("cache_creation_input_tokens"), int) \
                and not isinstance(raw.get("cache_creation_input_tokens"), bool):
            write = raw["cache_creation_input_tokens"]
            if write > 0:
                issues.append("cache_write_outside_schema")
        elif "cache_creation_input_tokens" in raw \
                and raw["cache_creation_input_tokens"] is not None:
            issues.append("type:cache_creation_input_tokens")
            problems.append("type:cache_creation_input_tokens")
    else:
        if "input_tokens" in raw:
            base = get("input_tokens", required=True)
            cached = 0
            for key in ("cache_read_input_tokens", "cached_tokens"):
                if key in raw:
                    cached = get(key)
                    break
            write = get("cache_creation_input_tokens") \
                if "cache_creation_input_tokens" in raw else 0
            total = base + cached + write
        else:
            total = get("prompt_tokens", required=True)
            cached = get("cached_tokens")
            write = get("cache_creation_input_tokens") \
                if "cache_creation_input_tokens" in raw else 0
        issues.append("PG-W001")

    bad = list(problems)
    if total <= 0:
        bad.append("zero_input")
    if cached > total:
        bad.append("cached_gt_input")
    valid = not bad
    codes = tuple(sorted({i for i in issues if i.startswith("PG-")} | (
        {"PG-W011"} if not valid else set())))

    return Usage(provider=provider, input_total=total, cached_read=max(0, cached),
                 cache_write=max(0, write), output=max(0, output), raw=dict(raw),
                 valid=valid, issues=codes)


# ------------------------------------------------------------------ 파싱

def _nfc(value: Any) -> Any:
    """`--normalize-nfc`일 때만 쓰는 옵트인 NFC 정규화(기본은 변환 없음)."""
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, Mapping):
        return {key: _nfc(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [_nfc(inner) for inner in value]
    return value


def _pick(record: Mapping[str, Any], canonical: str, strict: bool) -> tuple[bool, Any]:
    names = (_ALIASES[canonical][0],) if strict else _ALIASES[canonical]
    for name in names:
        if name in record:
            return True, record[name]
    return False, None


def parse_line(raw: bytes, *, source: SourceRef, policy: Policy,
               limits: ParseLimits | None = None,
               default_session: str | None = None,
               strict_schema: bool = False,
               usage_format: str = "auto") -> Snapshot:
    """레코드 1건 → Snapshot. 순서는 §6.6에 고정되어 있다."""
    limits = limits or ParseLimits()
    warnings: list[str] = []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("라인 %d의 UTF-8 디코드 실패" % source.line_no, code="PG-I016",
                         detail={"line_no": source.line_no})
    if text.startswith("\ufeff"):
        text = text[1:]
    record, dups = _loads(text)
    if dups:
        warnings.append("PG-W008")
    if not isinstance(record, Mapping):
        raise InputError("최상위 JSON이 객체가 아닙니다", code="PG-I002",
                         detail={"line_no": source.line_no})

    has_ts, ts_value = _pick(record, "ts", strict_schema)
    if not has_ts:
        raise InputError("필수 필드 ts가 없습니다", code="PG-I002")
    has_session, session_value = _pick(record, "session_id", strict_schema)
    has_model, model_value = _pick(record, "model", strict_schema)
    if not has_model or not isinstance(model_value, str):
        raise InputError("필수 필드 model이 문자열이 아닙니다", code="PG-I002")

    ts, ts_warn = parse_ts(ts_value, assume_tz=policy.assume_tz)
    if ts_warn:
        warnings.append(ts_warn)

    session_id = ""
    if has_session and isinstance(session_value, str) and session_value.strip():
        session_id = session_value
    elif default_session:
        session_id = default_session
    else:
        raise InputError("session_id가 없거나 비어 있습니다", code="PG-I005",
                         detail={"line_no": source.line_no})

    has_system, system_value = _pick(record, "system", strict_schema)
    system_text = normalize_system(system_value if has_system else "")

    has_tools, tools_value = _pick(record, "tools", strict_schema)
    tools: tuple[Mapping[str, Any], ...] = ()
    if has_tools and tools_value is not None:
        if not isinstance(tools_value, list):
            raise InputError("tools가 배열이 아닙니다", code="PG-I002")
        if len(tools_value) > limits.tools_cap:
            raise InputError("도구 수 상한(%d) 초과" % limits.tools_cap, code="PG-I010",
                             detail={"count": len(tools_value), "limit": limits.tools_cap})
        for item in tools_value:
            if not isinstance(item, Mapping):
                raise InputError("tools의 원소가 객체가 아닙니다", code="PG-I002",
                                 detail={"line_no": source.line_no})
        tools = tuple(tools_value)

    has_messages, messages_value = _pick(record, "messages", strict_schema)
    used_input = False
    if (not has_messages and not strict_schema and "input" in record
            and isinstance(record["input"], list)
            and all(isinstance(x, Mapping) and "role" in x for x in record["input"])):
        has_messages, messages_value = True, record["input"]
        used_input = True
    elif (not has_messages and "input" in record):
        warnings.append("PG-W010")
    messages: tuple[Mapping[str, Any], ...] = ()
    if has_messages and messages_value is not None:
        if not isinstance(messages_value, list):
            raise InputError("messages가 배열이 아닙니다", code="PG-I002")
        if len(messages_value) > limits.messages_cap:
            raise InputError("메시지 수 상한(%d) 초과" % limits.messages_cap, code="PG-I010",
                             detail={"count": len(messages_value), "limit": limits.messages_cap})
        for item in messages_value:
            if not isinstance(item, Mapping):
                raise InputError("messages의 원소가 객체가 아닙니다", code="PG-I002",
                                 detail={"line_no": source.line_no})
            if "role" not in item:
                warnings.append("PG-W009")
        messages = tuple(messages_value)

    has_settings, settings_value = _pick(record, "settings", strict_schema)
    if has_settings and settings_value is not None and not isinstance(settings_value, Mapping):
        raise InputError("settings가 객체가 아닙니다", code="PG-I002")
    settings = dict(settings_value) if isinstance(settings_value, Mapping) else {}

    has_usage, usage_value = _pick(record, "usage", strict_schema)
    usage = normalize_usage(usage_value if has_usage else None,
                            provider_hint=usage_format, model=str(model_value))
    if usage is not None and not usage.valid:
        warnings.append("PG-W011")
    if usage is not None and usage.provider is Provider.UNKNOWN:
        warnings.append("PG-W001")
    if usage is not None and usage.provider is Provider.OPENAI and usage.cache_write > 0:
        warnings.append("PG-W001")

    extras = {k: v for k, v in record.items() if k not in _KNOWN_TOP}
    if used_input:
        extras.pop("input", None)
    for key in CACHE_AFFECTING_EXTRAS:
        if key in extras:
            value = extras.pop(key)
            if key not in settings:
                settings[key] = value
    if extras:
        warnings.append("PG-W012")
    if policy.normalize_nfc:
        system_text = _nfc(system_text)
        tools = tuple(_nfc(dict(item)) for item in tools)
        messages = tuple(_nfc(dict(item)) for item in messages)
        settings = _nfc(settings)

    return Snapshot(
        ts=ts, ts_raw=str(ts_value), session_id=session_id, model=str(model_value),
        system=system_text, tools=tools, messages=messages, settings=settings,
        usage=usage, source=source, seq=0, extras=extras,
        warnings=tuple(sorted(set(warnings))),
    )


# ------------------------------------------------------------------ 반복자

def hash_stream(fh: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = fh.read(1024 * 1024)
        if not chunk:
            break
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


@dataclass
class StreamStats:
    records: int = 0
    skipped: int = 0
    blank_lines: int = 0
    invalid_usage: int = 0
    reordered_sessions: int = 0
    warnings: list[str] = field(default_factory=list)
    window_skipped: dict[str, int] = field(default_factory=dict)   # 창/세션 필터로 빠진 레코드

    def note(self, code: str) -> None:
        if code not in self.warnings:
            self.warnings.append(code)

    def hidden(self, session_id: str) -> None:
        self.window_skipped[session_id] = self.window_skipped.get(session_id, 0) + 1


def iter_snapshots(path: str, *, policy: Policy, limits: ParseLimits | None = None,
                   on_invalid: str = "fail", max_skip: int | None = None,
                   default_session: str | None = None, strict_schema: bool = False,
                   usage_format: str = "auto", repair_order: bool = False,
                   since: datetime | None = None, until: datetime | None = None,
                   only_session: str | None = None,
                   stats: StreamStats | None = None) -> Iterator[Snapshot]:
    """스냅샷을 파일 순서(또는 --repair-order면 세션·시간 순)로 낸다."""
    limits = limits or ParseLimits()
    stats = stats if stats is not None else StreamStats()
    if max_skip is None:
        max_skip = 10 if on_invalid == "skip" else 0
    fh = None
    try:
        fh = open_binary(path)
        if repair_order:
            yield from _iter_repair(fh, path, policy=policy, limits=limits,
                                    on_invalid=on_invalid, max_skip=max_skip,
                                    default_session=default_session,
                                    strict_schema=strict_schema,
                                    usage_format=usage_format, since=since, until=until,
                                    only_session=only_session, stats=stats)
            return
        reader = LineReader(fh, origin=path, max_line_bytes=limits.max_line_bytes)
        last_ts: dict[str, datetime] = {}
        for line_no, byte_offset, raw in reader:
            sha = hashlib.sha256(raw).hexdigest()
            source = SourceRef(origin=path, line_no=line_no,
                               byte_offset=byte_offset, line_sha256=sha)
            try:
                snap = parse_line(raw, source=source, policy=policy, limits=limits,
                                  default_session=default_session,
                                  strict_schema=strict_schema, usage_format=usage_format)
            except InputError as exc:
                if on_invalid == "skip" and exc.code in SKIPPABLE:
                    stats.skipped += 1
                    if stats.skipped > max_skip:
                        raise InputError("--max-skip(%d) 초과: 손상 레코드 %d건"
                                         % (max_skip, stats.skipped), code="PG-I009")
                    stats.note("PG-W004")
                    continue
                raise
            previous = last_ts.get(snap.session_id)
            if previous is not None and snap.ts < previous:
                raise InputError("세션 %s에서 ts가 감소했습니다" % snap.session_id,
                                 code="PG-I008", detail={"line_no": line_no},
                                 hint="--repair-order")
            last_ts[snap.session_id] = snap.ts
            if not _in_window(snap, since, until) or (
                    only_session is not None and snap.session_id != only_session):
                stats.hidden(snap.session_id)
                continue
            stats.records += 1
            if snap.usage is not None and not snap.usage.valid:
                stats.invalid_usage += 1
            for code in snap.warnings:
                stats.note(code)
            yield snap
        stats.blank_lines = reader.blank_lines
    finally:
        if fh is not None and path != "-":
            fh.close()


def open_binary(path: str) -> BinaryIO:
    if path == "-":
        stream = getattr(sys.stdin, "buffer", None)
        if stream is None:
            raise InputError("stdin을 바이너리로 읽을 수 없습니다", code="PG-I001")
        return stream
    try:
        fh = open(path, "rb")
    except FileNotFoundError:
        raise StoreError("입력 파일을 열 수 없습니다: %s" % path, code="PG-S001",
                         hint="경로를 확인하세요")
    except IsADirectoryError:
        raise StoreError("입력이 디렉터리입니다: %s" % path, code="PG-S001")
    except OSError as exc:
        raise StoreError("입력 파일을 열 수 없습니다: %s (%s)" % (path, exc), code="PG-S001")
    return fh


def _in_window(snap: Snapshot, since: datetime | None, until: datetime | None) -> bool:
    if since is not None and snap.ts < since:
        return False
    if until is not None and snap.ts > until:
        return False
    return True


@dataclass
class _IndexEntry:
    ts: datetime
    line_no: int
    byte_offset: int
    line_sha256: str


def _iter_repair(fh: BinaryIO, path: str, *, policy: Policy, limits: ParseLimits,
                 on_invalid: str, max_skip: int, default_session: str | None,
                 strict_schema: bool, usage_format: str, since: datetime | None,
                 until: datetime | None, only_session: str | None,
                 stats: StreamStats) -> Iterator[Snapshot]:
    """`--repair-order` 2패스: 1패스 색인 → 세션·시간 정렬 → 2패스 재읽기(§2.3)."""
    reader = LineReader(fh, origin=path, max_line_bytes=limits.max_line_bytes)
    index: dict[str, list[_IndexEntry]] = {}
    order: list[str] = []
    budget: dict[str, int] = {}
    for line_no, byte_offset, raw in reader:
        sha = hashlib.sha256(raw).hexdigest()
        source = SourceRef(origin=path, line_no=line_no, byte_offset=byte_offset,
                           line_sha256=sha)
        try:
            snap = parse_line(raw, source=source, policy=policy, limits=limits,
                              default_session=default_session,
                              strict_schema=strict_schema, usage_format=usage_format)
        except InputError as exc:
            if on_invalid == "skip" and exc.code in SKIPPABLE:
                stats.skipped += 1
                if stats.skipped > max_skip:
                    raise InputError("--max-skip(%d) 초과: 손상 레코드 %d건"
                                     % (max_skip, stats.skipped), code="PG-I009")
                stats.note("PG-W004")
                continue
            raise
        if not _in_window(snap, since, until):
            stats.hidden(snap.session_id)
            continue
        if only_session is not None and snap.session_id != only_session:
            stats.hidden(snap.session_id)
            continue
        if snap.session_id not in index:
            index[snap.session_id] = []
            order.append(snap.session_id)
        index[snap.session_id].append(_IndexEntry(snap.ts, line_no, byte_offset, sha))
        budget[snap.session_id] = budget.get(snap.session_id, 0) + 100
        if budget[snap.session_id] > limits.max_session_bytes:
            raise InputError("세션 %s의 색인 상한 초과" % snap.session_id, code="PG-I012")

    for session_id in order:
        entries = index[session_id]
        ordered = sorted(entries, key=lambda e: (e.ts, e.line_no))
        if ordered != sorted(entries, key=lambda e: e.line_no):
            stats.reordered_sessions += 1
        for entry in ordered:
            raw = read_line_at(fh, entry.byte_offset, limits.max_line_bytes, entry.line_no)
            got = hashlib.sha256(raw).hexdigest()
            if got != entry.line_sha256:
                raise StoreError("2패스 도중 파일이 변경되었습니다 (line %d)" % entry.line_no,
                                 code="PG-S001")
            source = SourceRef(origin=path, line_no=entry.line_no,
                               byte_offset=entry.byte_offset, line_sha256=entry.line_sha256)
            snap = parse_line(raw, source=source, policy=policy, limits=limits,
                              default_session=default_session,
                              strict_schema=strict_schema, usage_format=usage_format)
            stats.records += 1
            if snap.usage is not None and not snap.usage.valid:
                stats.invalid_usage += 1
            for code in snap.warnings:
                stats.note(code)
            yield snap
    if stats.reordered_sessions:
        stats.note("PG-W003")
    stats.blank_lines += reader.blank_lines
