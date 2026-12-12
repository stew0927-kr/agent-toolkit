"""표면 파싱 (§5): frontmatter·duet.yaml 부분집합·문장 분리·단위 구성."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import paths as paths_mod
from . import text as text_mod
from .errors import InputError
from .models import (
    Channel, DuetConfig, Fence, Limits, MemoryConfig, ParsedDoc, Policy,
    RuleDoc, Section, Sentence, SkillDoc, Skip, SourceKind, Surface, TextDoc,
    UnitKind, Waiver,
)

FRONTMATTER_MAX_LINES = 80
FRONTMATTER_MAX_BYTES = 8 * 1024
YAML_MAX_BYTES = 64 * 1024
YAML_MAX_DEPTH = 3
YAML_MAX_KEYS = 200
SENTENCE_MAX_CHARS = 400
MAX_RULES_TEXT_ITEMS = 40
MAX_RULES_TEXT_ITEM_CHARS = 200

SKILL_FRONTMATTER_KEYS = frozenset({
    "name", "description", "allowed-tools", "license", "version", "metadata",
    "local-only", "targets", "done_when", "brief_length", "cadence",
    "requires_approval", "cite_sources", "default_action",
})
DUET_TOP_KEYS = frozenset({"version", "memory", "channels", "lint"})
DUET_MEMORY_KEYS = frozenset({"max_lines", "max_chars", "sections"})
DUET_CHANNEL_KEYS = frozenset({
    "name", "purpose", "sources", "cadence", "output", "skills",
    "refusal", "approvals", "overrides", "rules_text",
})
DUET_LINT_KEYS = frozenset({"waivers", "fail_on", "budgets", "guards"})
DUET_WAIVER_KEYS = frozenset({"rule", "file", "reason", "expires"})

SECTION_SYNONYMS = {
    "refusals": ("거부", "금지", "하지 않는 일", "하지 않", "refus", "never"),
    "reporting": ("보고", "리포트", "보고 형식", "출력 형식", "reporting", "report"),
    "evidence": ("증거", "출처", "근거", "확인", "evidence", "sources"),
    "rules": ("규칙", "상임 규칙", "원칙", "운영 규칙", "rules", "principles"),
    "priority": ("우선순위", "결정", "priority"),
}

_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
_FLOW_ITEM_SPLIT = re.compile(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)")


@dataclass(frozen=True)
class Unit:
    kind: UnitKind
    key: str
    file_path: str
    text: str
    parsed: tuple[ParsedDoc, ...]
    sources: tuple[tuple[str, str], ...]
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    section_titles: tuple[str, ...] = ()
    ranges: tuple[tuple[str, int, int], ...] = ()


# ── 문법 조각 ────────────────────────────────────────────────────────
def find_fences(lines: Sequence[str]) -> tuple[Fence, ...]:
    fences: list[Fence] = []
    start = 0
    marker = ""
    for idx, line in enumerate(lines, start=1):
        stripped = line.lstrip()
        if not marker:
            m = re.match(r"^(`{3,}|~{3,})", stripped)
            if m:
                marker = m.group(1)[0] * len(m.group(1))
                start = idx
        else:
            if stripped.startswith(marker[0] * len(marker)):
                fences.append(Fence(start_line=start, end_line=idx))
                marker = ""
    if marker:
        fences.append(Fence(start_line=start, end_line=len(lines)))
    return tuple(fences)


def find_inline_spans(lines: Sequence[str], fences: Sequence[Fence]
                      ) -> tuple[tuple[int, int, int], ...]:
    spans: list[tuple[int, int, int]] = []
    fenced = _fenced_lines(fences)
    for idx, line in enumerate(lines, start=1):
        if idx in fenced:
            continue
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "`":
                run = 1
                while i + run < n and line[i + run] == "`":
                    run += 1
                close = _find_backtick_run(line, i + run, run)
                if close < 0:
                    break
                spans.append(( idx, i + 1, close + run + 1))
                i = close + run
                continue
            i += 1
    return tuple(spans)


def _find_backtick_run(line: str, start: int, run: int) -> int:
    i = start
    n = len(line)
    while i < n:
        if line[i] == "`":
            k = 1
            while i + k < n and line[i + k] == "`":
                k += 1
            if k == run:
                return i
            i += k
            continue
        i += 1
    return -1


def _fenced_lines(fences: Sequence[Fence]) -> set[int]:
    out: set[int] = set()
    for fence in fences:
        for line in range(fence.start_line, fence.end_line + 1):
            out.add(line)
    return out


def parse_headings(lines: Sequence[str], fences: Sequence[Fence]) -> tuple[Section, ...]:
    fenced = _fenced_lines(fences)
    raw: list[tuple[int, str, int]] = []
    for idx, line in enumerate(lines, start=1):
        if idx in fenced:
            continue
        m = _HEADING_RE.match(line)
        if not m:
            continue
        raw.append((len(m.group(1)), m.group(2).strip(), idx))
    sections: list[Section] = []
    for pos, (level, title, line) in enumerate(raw):
        end = len(lines)
        for level2, _t2, line2 in raw[pos + 1:]:
            if level2 <= level:
                end = line2 - 1
                break
        parent = None
        for level2, title2, _l2 in reversed(raw[:pos]):
            if level2 < level:
                parent = title2
                break
        sections.append(Section(level=level, title=title, line=line,
                                end_line=max(line, end), parent=parent))
    return tuple(sections)


def section_title_at(sections: Sequence[Section], line: int) -> str | None:
    best: Section | None = None
    for sec in sections:
        if sec.line <= line <= sec.end_line:
            if best is None or sec.level >= best.level:
                best = sec
    return best.title if best else None


def heading_path(sections: Sequence[Section], line: int) -> tuple[str, ...]:
    chain: list[Section] = []
    for sec in sections:
        if sec.line <= line <= sec.end_line:
            chain.append(sec)
    chain.sort(key=lambda s: (s.level, s.line))
    # 같은 레벨이 겹치면 마지막 것만 취한다
    dedup: list[Section] = []
    for sec in chain:
        if dedup and dedup[-1].level >= sec.level:
            while dedup and dedup[-1].level >= sec.level:
                dedup.pop()
        dedup.append(sec)
    return tuple(s.title for s in dedup)


def split_sentences(parsed: ParsedDoc) -> tuple[Sentence, ...]:
    lines = parsed.doc.lines
    fenced = _fenced_lines(parsed.fences)
    out: list[Sentence] = []
    for idx, line in enumerate(lines, start=1):
        if idx in fenced or not line.strip():
            continue
        if _HEADING_RE.match(line):
            continue
        bullet = _BULLET_RE.match(line)
        base = 0
        body = line
        if bullet:
            base = bullet.start(2)
            body = bullet.group(2)
        for start, end in text_mod.split_sentence_candidates(body):
            text = body[start:end].strip()
            if not text:
                continue
            offset = base + start + (len(body[start:end]) - len(body[start:end].lstrip()))
            pieces = _split_long(text)
            cursor = 0
            for piece in pieces:
                pos = text.find(piece, cursor)
                if pos < 0:
                    pos = cursor
                out.append(Sentence(line=idx, col_start=offset + pos + 1,
                                    col_end=offset + pos + len(piece) + 1,
                                    text=piece))
                cursor = pos + len(piece)
    return tuple(out)


def _split_long(text: str) -> list[str]:
    if len(text) <= SENTENCE_MAX_CHARS:
        return [text]
    pieces: list[str] = []
    rest = text
    while len(rest) > SENTENCE_MAX_CHARS:
        window = rest[:SENTENCE_MAX_CHARS]
        cut = max(window.rfind(","), window.rfind(";"), window.rfind("그리고 "),
                  window.rfind("、"))
        if cut <= SENTENCE_MAX_CHARS // 2:
            cut = SENTENCE_MAX_CHARS
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


@lru_cache(maxsize=256)
def parse_doc(doc: TextDoc) -> ParsedDoc:
    lines = doc.lines
    fences = find_fences(lines)
    return ParsedDoc(
        doc=doc,
        sections=parse_headings(lines, fences),
        fences=fences,
        inline_spans=find_inline_spans(lines, fences),
        sentences=split_sentences(ParsedDoc(doc, (), fences, (), ())),
    )


# ── YAML 부분집합 ────────────────────────────────────────────────────
@dataclass
class _YLine:
    no: int
    indent: int
    text: str


class _YamlParser:
    def __init__(self, text: str, where: str) -> None:
        if len(text.encode("utf-8")) > YAML_MAX_BYTES:
            raise InputError("DSS-E006", detail=f"{where}: too large")
        self.where = where
        self.lines = self._prepare(text)
        self.i = 0
        self.keys = 0

    def _err(self, code: str, no: int, msg: str) -> InputError:
        return InputError(code, detail=f"{self.where}:{no} {msg}")

    def _prepare(self, text: str) -> list[_YLine]:
        out: list[_YLine] = []
        for idx, raw in enumerate(text.split("\n"), start=1):
            lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
            if "\t" in lead:
                raise self._err("DSS-E005", idx, "tab indentation")
            trimmed = raw.rstrip()
            if not trimmed.strip():
                continue
            body = trimmed.lstrip(" ")
            if body.startswith("#"):
                continue
            if body.strip() in ("---", "..."):
                raise self._err("DSS-E005", idx, "document marker")
            indent = len(trimmed) - len(trimmed.lstrip(" "))
            if indent % 2:
                raise self._err("DSS-E005", idx, "odd indentation")
            out.append(_YLine(idx, indent, body.rstrip()))
        return out

    def parse(self) -> Any:
        if not self.lines:
            return {}
        if self.lines[0].indent != 0:
            raise self._err("DSS-E005", self.lines[0].no, "root indentation")
        value, i = self._node(0, 0, 1)
        if i != len(self.lines):
            raise self._err("DSS-E005", self.lines[i].no, "unexpected line")
        return value

    def _node(self, i: int, indent: int, depth: int) -> tuple[Any, int]:
        if depth > YAML_MAX_DEPTH:
            raise self._err("DSS-E006", self.lines[i].no, "depth")
        if self.lines[i].text.startswith("- "):
            return self._sequence(i, indent, depth)
        if self.lines[i].text == "-":
            raise self._err("DSS-E005", self.lines[i].no, "empty item")
        return self._mapping(i, indent, depth)

    def _mapping(self, i: int, indent: int, depth: int) -> tuple[dict, int]:
        result: dict[str, Any] = {}
        n = len(self.lines)
        while i < n and self.lines[i].indent == indent:
            line = self.lines[i]
            if line.text.startswith("- "):
                break
            key, value = self._split_key(line)
            if key in result:
                raise self._err("DSS-E006", line.no, f"duplicate key {key}")
            self.keys += 1
            if self.keys > YAML_MAX_KEYS:
                raise self._err("DSS-E006", line.no, "too many keys")
            if value == "":
                i += 1
                if i < n and self.lines[i].indent == indent + 2:
                    node, i = self._node(i, indent + 2, depth + 1)
                elif i < n and self.lines[i].indent > indent:
                    raise self._err("DSS-E005", self.lines[i].no, "indent step")
                else:
                    node = None
            else:
                node = self._scalar(value, line.no)
                i += 1
            result[key] = node
            if i < n and self.lines[i].indent > indent:
                raise self._err("DSS-E005", self.lines[i].no, "unexpected indentation")
        return result, i

    def _sequence(self, i: int, indent: int, depth: int) -> tuple[list, int]:
        items: list[Any] = []
        n = len(self.lines)
        while i < n and self.lines[i].indent == indent and self.lines[i].text.startswith("- "):
            line = self.lines[i]
            body = line.text[2:]
            if _looks_mapping(body):
                self.lines[i] = _YLine(line.no, indent + 2, body)
                node, i = self._mapping(i, indent + 2, depth + 1)
                items.append(node)
                continue
            if body.startswith("- ") or body == "-":
                self.lines[i] = _YLine(line.no, indent + 2, body)
                node, i = self._sequence(i, indent + 2, depth + 1)
                items.append(node)
                continue
            items.append(self._scalar(body, line.no))
            i += 1
            if i < n and self.lines[i].indent > indent:
                raise self._err("DSS-E005", self.lines[i].no, "item continuation")
        return items, i

    def _split_key(self, line: _YLine) -> tuple[str, str]:
        text = line.text
        idx = -1
        quote = ""
        for pos, ch in enumerate(text):
            if quote:
                if ch == quote:
                    quote = ""
                continue
            if ch in "\"'":
                quote = ch
                continue
            if ch == ":" and pos + 1 < len(text) and text[pos + 1] == " ":
                idx = pos
                break
            if ch == ":" and pos + 1 == len(text):
                idx = pos
                break
        if idx <= 0:
            raise self._err("DSS-E005", line.no, "missing key")
        key = text[:idx].strip()
        value = text[idx + 1:].strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", key):
            raise self._err("DSS-E005", line.no, f"bad key {key[:20]}")
        if "\\" in value:
            raise self._err("DSS-E005", line.no, "backslash")
        return key, value

    def _scalar(self, value: str, no: int) -> Any:
        v = value.strip()
        if not v:
            return None
        if v[0] in "\"'":
            quote = v[0]
            if len(v) < 2 or v[-1] != quote:
                raise self._err("DSS-E005", no, "unterminated quote")
            inner = v[1:-1]
            if "\\" in inner:
                raise self._err("DSS-E005", no, "backslash in quotes")
            return inner
        if v[0] == "[":
            return self._flow_sequence(v, no)
        if v[0] in "{|>&*!%":
            raise self._err("DSS-E005", no, f"unsupported {v[0]}")
        if "{" in v:
            raise self._err("DSS-E005", no, "flow map")
        if "\\" in v:
            raise self._err("DSS-E005", no, "backslash")
        m = re.search(r"\s#", v)
        if m:
            v = v[: m.start()].strip()
            if not v:
                return None
        if len(v) > 1000:
            raise self._err("DSS-E006", no, "value too long")
        low = v.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        if low == "null":
            return None
        if re.fullmatch(r"-?\d+", v):
            return int(v)
        if re.fullmatch(r"-?\d+\.\d+", v):
            raise self._err("DSS-E006", no, "decimal")
        return v

    def _flow_sequence(self, v: str, no: int) -> list:
        if not v.endswith("]"):
            raise self._err("DSS-E005", no, "unterminated flow sequence")
        inner = v[1:-1].strip()
        if "[" in inner or "{" in inner:
            raise self._err("DSS-E005", no, "nested flow")
        if not inner:
            return []
        items: list[Any] = []
        for part in _FLOW_ITEM_SPLIT.split(inner):
            part = part.strip()
            if not part:
                raise self._err("DSS-E006", no, "empty flow item")
            items.append(self._scalar(part, no))
        return items


def _looks_mapping(body: str) -> bool:
    quote = ""
    for pos, ch in enumerate(body):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            continue
        if ch == ":" and (pos + 1 == len(body) or body[pos + 1] == " "):
            return True
    return False


def parse_yaml_subset(text: str, *, where: str, max_depth: int = YAML_MAX_DEPTH,
                      allowed_keys: frozenset[str] | None = None) -> Any:
    parser = _YamlParser(text, where)
    value = parser.parse()
    if allowed_keys is not None and isinstance(value, dict):
        for key in value:
            if key not in allowed_keys:
                raise InputError("DSS-E006", detail=f"{where}: unknown key {key}")
    return value


# ── 문서 파싱 ────────────────────────────────────────────────────────
def parse_text_doc(rel_path: str, data: bytes, *, allow_cp949: bool) -> TextDoc:
    limits = Limits(allow_cp949=allow_cp949)
    return paths_mod.build_text_doc(rel_path, data, limits=limits)


def parse_frontmatter(doc: TextDoc) -> tuple[Mapping[str, Any], int, int]:
    lines = doc.lines
    # 앞에 빈 줄·공백이 있으면 frontmatter 가 아니다(§5.4). 정규화가 그 흔적을 지우므로
    # 원문 바이트의 첫 글자로 판정한다.
    head = doc.data.lstrip(b"\xef\xbb\xbf")[:1]
    if head in (b"\n", b"\r", b" ", b"\t"):
        return {}, 0, 0
    if not lines or lines[0].strip() != "---":
        return {}, 0, 0
    close = -1
    for idx in range(1, min(len(lines), FRONTMATTER_MAX_LINES + 1)):
        if lines[idx].strip() == "---":
            close = idx
            break
    if close < 0:
        raise InputError("DSS-E007", detail=f"{doc.rel_path}: opening ---")
    body = "\n".join(lines[1:close])
    if len(body.encode("utf-8")) > FRONTMATTER_MAX_BYTES:
        raise InputError("DSS-E007", detail=f"{doc.rel_path}: frontmatter too large")
    data = parse_yaml_subset(body, where=doc.rel_path, max_depth=2)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise InputError("DSS-E007", detail=f"{doc.rel_path}: frontmatter is not a mapping")
    return data, 1, close + 1


def _first_paragraph(doc: TextDoc, start_line: int) -> str:
    buf: list[str] = []
    for line in doc.lines[start_line:]:
        if line.startswith("#"):
            continue
        if not line.strip():
            if buf:
                break
            continue
        buf.append(line.strip())
    text = " ".join(buf)
    if not text:
        return ""
    for sent in re.split(r"(?<=[.!?。])\s", text):
        if sent.strip():
            return text_mod.truncate(sent.strip(), 200)
    return text_mod.truncate(text, 200)


def parse_skill(doc: TextDoc, *, dir_name: str) -> SkillDoc:
    frontmatter, _start, end_line = parse_frontmatter(doc)
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name:
        name = dir_name
    if not _SKILL_NAME_RE.match(name):
        raise InputError("DSS-E007", detail=f"{doc.rel_path}: name {name[:40]}")
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        description = _first_paragraph(doc, end_line)
    parsed = parse_doc(doc)
    return SkillDoc(name=name, description=description,
                    frontmatter=dict(frontmatter), doc=doc, parsed=parsed,
                    body_start_line=end_line + 1, dir_name=dir_name)


def classify_rule_section(title: str) -> str:
    low = (title or "").casefold()
    for token in ("거부", "금지", "하지 않", "금기", "제한", "refus", "never",
                  "do not", "don't", "prohibit"):
        if token in low:
            return "refusal"
    for token in ("승인", "허락", "확인 후", "결재", "approval", "approve", "sign"):
        if token in low:
            return "approval"
    return "general"


def parse_rule_doc(doc: TextDoc) -> RuleDoc:
    parsed = parse_doc(doc)
    title = ""
    for sec in parsed.sections:
        if sec.level == 1:
            title = sec.title
            break
    if not title:
        title = doc.rel_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return RuleDoc(rel_path=doc.rel_path, title=title,
                   kind=classify_rule_section(title), parsed=parsed)


def _as_int(value: Any, where: str, key: str) -> int:
    if isinstance(value, bool) or value is None:
        raise InputError("DSS-E006", detail=f"{where}: {key}")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value)
    raise InputError("DSS-E006", detail=f"{where}: {key}")


def _as_str_list(value: Any, where: str, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise InputError("DSS-E006", detail=f"{where}: {key}")
    out = []
    for item in value:
        if isinstance(item, bool) or isinstance(item, (dict, list)):
            raise InputError("DSS-E006", detail=f"{where}: {key} item")
        out.append("" if item is None else str(item))
    return tuple(out)


def _waiver_id(rule: str, file: str, reason: str, expires: Any) -> str:
    payload = f"{rule}|{file}|{reason}|{expires}"
    return "wv-" + text_mod.sha256_hex(payload)[:16]


def _parse_expires(value: Any, where: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise InputError("DSS-E006", detail=f"{where}: expires")
    try:
        dt = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise InputError("DSS-E006", detail=f"{where}: expires") from exc
    return calendar.timegm(dt.timetuple()) + 86399


def parse_duet_config(doc: TextDoc) -> DuetConfig:
    raw = parse_yaml_subset(doc.text, where=doc.rel_path, max_depth=YAML_MAX_DEPTH,
                            allowed_keys=DUET_TOP_KEYS)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: root")
    version = _as_int(raw.get("version"), doc.rel_path, "version")
    if version != 1:
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: version {version}")
    memory_raw = raw.get("memory") or {}
    if not isinstance(memory_raw, dict):
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: memory")
    for key in memory_raw:
        if key not in DUET_MEMORY_KEYS:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: memory.{key}")
    memory = MemoryConfig(
        max_lines=_as_int(memory_raw.get("max_lines", 12), doc.rel_path, "max_lines"),
        max_chars=_as_int(memory_raw.get("max_chars", 1200), doc.rel_path, "max_chars"),
        sections=_as_str_list(memory_raw.get("sections"), doc.rel_path, "sections"),
    )
    channels_raw = raw.get("channels") or []
    if not isinstance(channels_raw, list):
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: channels")
    channels: list[Channel] = []
    for item in channels_raw:
        if not isinstance(item, dict):
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: channel item")
        for key in item:
            if key not in DUET_CHANNEL_KEYS:
                raise InputError("DSS-E006", detail=f"{doc.rel_path}: channels.{key}")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: channel name")
        # unit_key는 원장 DDL에서 1~120자다. 여기서 막지 않으면 큰 린트가 DB CHECK에서
        # 죽어(DSS-D005) 입력 오류가 원장 오류로 둔갑한다.
        if len(name.strip()) > 120:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: channel name too long")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: channel name control char")
        rules_text = _as_str_list(item.get("rules_text"), doc.rel_path, "rules_text")
        if len(rules_text) > MAX_RULES_TEXT_ITEMS:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: rules_text count")
        for line in rules_text:
            if len(line) > MAX_RULES_TEXT_ITEM_CHARS:
                raise InputError("DSS-E006", detail=f"{doc.rel_path}: rules_text length")
        channels.append(Channel(
            name=name.strip(),
            purpose=str(item.get("purpose") or ""),
            sources=_as_str_list(item.get("sources"), doc.rel_path, "sources"),
            cadence=None if item.get("cadence") is None else str(item.get("cadence")),
            output=None if item.get("output") is None else str(item.get("output")),
            skills=_as_str_list(item.get("skills"), doc.rel_path, "skills"),
            refusal=_as_str_list(item.get("refusal"), doc.rel_path, "refusal"),
            approvals=_as_str_list(item.get("approvals"), doc.rel_path, "approvals"),
            overrides=_as_str_list(item.get("overrides"), doc.rel_path, "overrides"),
            raw_rules=rules_text,
        ))
    lint_raw = raw.get("lint") or {}
    if not isinstance(lint_raw, dict):
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: lint")
    for key in lint_raw:
        if key not in DUET_LINT_KEYS:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: lint.{key}")
    waivers_raw = lint_raw.get("waivers") or []
    if not isinstance(waivers_raw, list):
        raise InputError("DSS-E006", detail=f"{doc.rel_path}: waivers")
    waivers: list[Waiver] = []
    for item in waivers_raw:
        if not isinstance(item, dict):
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: waiver item")
        for key in item:
            if key not in DUET_WAIVER_KEYS:
                raise InputError("DSS-E006", detail=f"{doc.rel_path}: waivers.{key}")
        rule = str(item.get("rule") or "")
        file_path = str(item.get("file") or "")
        reason = str(item.get("reason") or "")
        if not re.fullmatch(r"DSS-L\d{3}", rule):
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: waiver rule")
        if not file_path or len(file_path) > 1024:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: waiver file")
        # 유예는 「어느 파일의 finding을 면제하는가」를 가리킨다. `..`·절대 경로·역슬래시를
        # 허용하면 원장에 루트 밖 표기가 들어가고, 정당한 파일과 구분이 모호해진다.
        if (file_path.startswith("/") or re.search(r"(^|/)\.\.?(/|$)", file_path)
                or "\\" in file_path):
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: waiver file path")
        if not 8 <= len(reason) <= 500:
            raise InputError("DSS-E006", detail=f"{doc.rel_path}: waiver reason")
        expires = item.get("expires")
        expires_at = _parse_expires(expires, doc.rel_path)
        waivers.append(Waiver(
            rule_id=rule, file_path=file_path, reason=reason,
            expires_at=expires_at,
            waiver_id=_waiver_id(rule, file_path, reason,
                                 expires if expires is not None else ""),
            source="duet_yaml",
        ))
    return DuetConfig(version=version, memory=memory, channels=tuple(channels),
                      waivers=tuple(waivers), raw=dict(raw))


# ── 표면 ─────────────────────────────────────────────────────────────
def _skill_dir_name(rel_path: str) -> str:
    parts = rel_path.split("/")
    return parts[-2] if len(parts) >= 2 else parts[-1]


def parse_surface(root: Path | str, *, policy: Policy, include: Sequence[str] = (),
                  limits: Limits | None = None, scope: Sequence[str] = ()) -> Surface:
    root_path = paths_mod.canonical_root(root)
    limits = limits or policy.limits()
    docs, skips = paths_mod.iter_surface(root_path, limits=limits, include=include,
                                         scope=scope)
    duet_doc = None
    for d in docs:
        if d.rel_path == "duet.yaml":
            duet_doc = d
            break
    duet_cfg = parse_duet_config(duet_doc) if duet_doc is not None else None
    if duet_cfg is not None and isinstance(duet_cfg.raw.get("lint"), dict):
        policy = _apply_budgets(policy, duet_cfg.raw["lint"])
    if not docs:
        raise InputError("DSS-E012", detail=str(root_path))
    main_files = tuple(d for d in docs if d.rel_path in ("CLAUDE.md", "AGENTS.md"))
    skill_docs = [d for d in docs if d.rel_path.startswith(".claude/skills/")]
    rule_docs = [d for d in docs if d.rel_path.startswith("rules/")]
    if include:
        # `--include`로 표면 밖 파일을 넣었으면 그것도 **입력**이다. 규칙 문서로 다루어
        # ruleblock·memory 단위에 들어가게 한다(아니면 읽기만 하고 린트하지 않는다).
        known = {d.rel_path for d in main_files} | {d.rel_path for d in skill_docs}
        known |= {d.rel_path for d in rule_docs} | {"duet.yaml"}
        rule_docs.extend(d for d in docs if d.rel_path not in known)
    skills: list[SkillDoc] = []
    seen: dict[str, str] = {}
    for d in skill_docs:
        skill = parse_skill(d, dir_name=_skill_dir_name(d.rel_path))
        if skill.name in seen:
            raise InputError("DSS-E014",
                             detail=f"{skill.name}: {seen[skill.name]} + {d.rel_path}")
        seen[skill.name] = d.rel_path
        skills.append(skill)
    skills.sort(key=lambda s: s.name.casefold())
    rules = [parse_rule_doc(d) for d in rule_docs]
    rules.sort(key=lambda r: r.rel_path.casefold())
    channels = duet_cfg.channels if duet_cfg is not None else ()
    if duet_cfg is not None:
        for ch in channels:
            for name in ch.skills:
                if name not in seen:
                    raise InputError("DSS-E015", detail=f"duet.yaml: {name}")
    tree = text_mod.hash_sources([(d.rel_path, d.sha256) for d in docs])
    return Surface(
        root=root_path, root_id=paths_mod.root_id(root_path),
        sources=docs, skills=tuple(skills), rules=tuple(rules),
        channels=tuple(channels),
        memory_config=duet_cfg.memory if duet_cfg is not None else MemoryConfig(),
        main_files=main_files,
        tree_hash=tree, skipped=skips, partial=bool(skips),
        duet=duet_cfg, policy=policy,
    )


def _apply_budgets(policy: Policy, lint_raw: Mapping[str, Any]) -> Policy:
    budgets = lint_raw.get("budgets")
    if not isinstance(budgets, dict):
        return policy
    pairs: list[tuple[str, Any]] = []
    for key, value in budgets.items():
        if isinstance(value, bool) or isinstance(value, int):
            pairs.append((f"lint.{key}", value))
    if not pairs:
        return policy
    return policy.with_overrides(pairs)


# ── 단위 ─────────────────────────────────────────────────────────────
def _section_body(doc: TextDoc, sec: Section) -> tuple[str, int, int]:
    start = sec.line + 1
    end = sec.end_line
    lines = doc.lines
    body = "\n".join(lines[start - 1: end]) if start <= end else ""
    return body, start, end


def _match_heading(sections: Sequence[Section], title: str) -> Section | None:
    want = title.replace(" ", "").casefold()
    best = None
    best_key = None
    for sec in sections:
        have = sec.title.replace(" ", "").casefold()
        if not want or not (want == have or want in have):
            continue
        key = (0 if want == have else 1, len(have), -sec.level)
        if best_key is None or key < best_key:
            best, best_key = sec, key
    return best


def _synonym_sections(doc: TextDoc, name: str) -> list[Section]:
    tokens = [t.replace(" ", "").casefold() for t in SECTION_SYNONYMS.get(name, (name,))]
    found: list[Section] = []
    for sec in parse_doc(doc).sections:
        low = sec.title.replace(" ", "").casefold()
        exact = any(low == token for token in tokens)
        if not exact and not any(token in low for token in tokens):
            continue
        found.append(sec)
    found.sort(key=lambda sec: (0 if sec.title.replace(" ", "").casefold() in tokens else 1,
                                len(sec.title), -sec.level))
    return found


def memory_section_pairs(surface: Surface) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    if surface.duet is not None and surface.duet.memory.sections:
        contents = list(surface.main_files) + [r.parsed.doc for r in surface.rules]
        for name in surface.duet.memory.sections:
            hit = None
            for doc in contents:
                secs = _synonym_sections(doc, name)
                if secs:
                    hit = (doc, secs[0])
                    break
            if hit is None:
                raise InputError("DSS-E015", detail=f"memory.sections: {name}")
            pairs.append((name, hit[1].title))
        return tuple(pairs)
    contents = list(surface.main_files) + [r.parsed.doc for r in surface.rules]
    for name in ("rules", "refusals", "reporting", "evidence"):
        for doc in contents:
            secs = _synonym_sections(doc, name)
            if secs:
                pairs.append((name, secs[0].title))
                break
    return tuple(pairs)


def memory_units(surface: Surface) -> tuple[Unit, ...]:
    blocks: list[str] = []
    ranges: list[tuple[str, int, int]] = []
    titles: list[str] = []
    used: set[tuple[str, int]] = set()
    try:
        pairs = memory_section_pairs(surface)
    except InputError:
        raise
    contents = list(surface.main_files) + [r.parsed.doc for r in surface.rules]
    for _name, title in pairs:
        for doc in contents:
            sec = _match_heading(parse_doc(doc).sections, title)
            if sec is None:
                continue
            key = (doc.rel_path, sec.line)
            if key in used:
                break
            used.add(key)
            body, start, end = _section_body(doc, sec)
            if body.strip():
                blocks.append(body.strip())
                ranges.append((doc.rel_path, start, end))
                titles.append(sec.title)
            break
    used_docs = {rel for rel, _s, _e in ranges}
    for rule in surface.rules:
        if rule.kind in ("refusal", "approval"):
            if rule.rel_path in used_docs:
                continue
            body = "\n".join(rule.parsed.doc.lines)
            if body.strip():
                blocks.append(body.strip())
                ranges.append((rule.rel_path, 1, len(rule.parsed.doc.lines)))
                titles.append(rule.title)
                used_docs.add(rule.rel_path)
    if not blocks:
        return ()
    dedup: list[tuple[str, int, int]] = []
    for item in ranges:
        if item not in dedup:
            dedup.append(item)
    ranges = dedup
    text_blob = "\n\n".join(blocks)
    sources = []
    for rel, start, end in ranges:
        try:
            doc = surface.doc(rel)
        except InputError:  # pragma: no cover
            continue
        sources.append((rel, doc.sha256))
    parsed = tuple(parse_doc(surface.doc(rel)) for rel, _s, _e in ranges
                   if any(rel == d.rel_path for d in surface.sources))
    return (Unit(kind=UnitKind.MEMORY, key="memory-block",
                 file_path=ranges[0][0], text=text_blob,
                 parsed=parsed, sources=tuple(sources),
                 section_titles=tuple(titles), ranges=tuple(ranges)),)


def _channel_text(ch: Channel, surface: Surface) -> str:
    lines = [f"이 채널은 {ch.purpose} 전용이야. 규칙:"]
    for rule in ch.raw_rules:
        lines.append(f"- {rule}")
    if not ch.raw_rules:
        for name in ch.skills:
            try:
                skill = surface.skill(name)
            except InputError:
                continue
            summary = _section_text(skill.parsed, ("하는 일", "절차", "단계"))
            if summary:
                lines.append(f"- {summary}")
    if ch.cadence:
        lines.append(f"- 주기는 {ch.cadence}. 바뀐 것이 없으면 \"변화 없음\" 한 줄로 끝내.")
    if ch.output:
        lines.append(f"- 산출물은 {ch.output}. 항목은 5개를 넘기지 마.")
    lines.append("- 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙이고, 없으면 '미확인'으로 써.")
    if ch.sources:
        lines.append("주 소스: " + ", ".join(ch.sources))
    if ch.refusal:
        lines.append("하지 않는 일:")
        for item in ch.refusal:
            lines.append(f"- {item}")
    if ch.approvals:
        lines.append("승인: " + ", ".join(ch.approvals))
    return "\n".join(lines)


def _section_text(parsed: ParsedDoc, tokens: Sequence[str]) -> str:
    for sec in parsed.sections:
        low = sec.title.replace(" ", "").casefold()
        if any(tok.casefold() in low for tok in tokens):
            body, _s, _e = _section_body(parsed.doc, sec)
            first = text_mod.first_line(body)
            if first:
                return first.lstrip("-*+ ").strip()
    return ""


def _channel_span(duet_doc: TextDoc, name: str) -> tuple[int, int]:
    """duet.yaml 안에서 그 채널 선언 블록의 줄 범위(1-based, 포함)."""
    lines = duet_doc.lines
    start = 0
    for idx, line in enumerate(lines, start=1):
        if re.match(r"^\s*-\s*name:\s*" + re.escape(name) + r"\s*$", line):
            start = idx
            break
    if not start:
        return (1, len(lines))
    end = len(lines)
    for idx in range(start + 1, len(lines) + 1):
        if re.match(r"^\s*-\s*name:\s*", lines[idx - 1]):
            end = idx - 1
            break
    return (start, end)


def channel_units(surface: Surface) -> tuple[Unit, ...]:
    units: list[Unit] = []
    duet_doc = surface.duet_doc
    for ch in surface.channels:
        text = _channel_text(ch, surface)
        parsed: list[ParsedDoc] = []
        ranges: list[tuple[str, int, int]] = []
        sources: list[tuple[str, str]] = []
        if duet_doc is not None:
            parsed.append(parse_doc(duet_doc))
            span = _channel_span(duet_doc, ch.name)
            ranges.append((duet_doc.rel_path, span[0], span[1]))
            sources.append((duet_doc.rel_path, duet_doc.sha256))
        for name in ch.skills:
            try:
                skill = surface.skill(name)
            except InputError:
                continue
            parsed.append(skill.parsed)
            ranges.append((skill.doc.rel_path, 1, len(skill.doc.lines)))
            sources.append((skill.doc.rel_path, skill.doc.sha256))
        units.append(Unit(kind=UnitKind.CHANNEL, key=ch.name,
                          file_path=duet_doc.rel_path if duet_doc else "duet.yaml",
                          text=text, parsed=tuple(parsed), sources=tuple(sources),
                          ranges=tuple(ranges)))
    return tuple(units)


def ruleblock_units(surface: Surface) -> tuple[Unit, ...]:
    blocks: list[str] = []
    ranges: list[tuple[str, int, int]] = []
    sources: list[tuple[str, str]] = []
    for doc in surface.main_files:
        secs = _synonym_sections(doc, "rules")
        for sec in secs[:1]:
            body, start, end = _section_body(doc, sec)
            if body.strip():
                blocks.append(body.strip())
                ranges.append((doc.rel_path, start, end))
                sources.append((doc.rel_path, doc.sha256))
    for rule in surface.rules:
        body = "\n".join(rule.parsed.doc.lines).strip()
        if body:
            blocks.append(body)
            ranges.append((rule.rel_path, 1, len(rule.parsed.doc.lines)))
            sources.append((rule.rel_path, rule.parsed.doc.sha256))
    if not blocks:
        return ()
    parsed = tuple(parse_doc(surface.doc(rel)) for rel, _s, _e in ranges)
    return (Unit(kind=UnitKind.RULEBLOCK, key="pickle-rules",
                 file_path=ranges[0][0], text="\n\n".join(blocks),
                 parsed=parsed, sources=tuple(sources), ranges=tuple(ranges)),)


def skill_units(surface: Surface) -> tuple[Unit, ...]:
    units: list[Unit] = []
    for skill in surface.skills:
        fm_values = []
        for key in sorted(skill.frontmatter):
            value = skill.frontmatter[key]
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v) for v in value)
            fm_values.append(f"{key}: {value}")
        body = "\n".join(skill.doc.lines[skill.body_start_line - 1:]) \
            if skill.body_start_line <= len(skill.doc.lines) else ""
        unit = Unit(kind=UnitKind.SKILL, key=skill.name,
                    file_path=skill.doc.rel_path,
                    text="\n".join(fm_values + [body]),
                    parsed=(skill.parsed,), sources=((skill.doc.rel_path, skill.doc.sha256),),
                    frontmatter=dict(skill.frontmatter),
                    section_titles=tuple(s.title for s in skill.parsed.sections),
                    ranges=((skill.doc.rel_path, 1, len(skill.doc.lines)),))
        units.append(unit)
    return tuple(units)


def unit_texts(surface: Surface) -> tuple[Unit, ...]:
    units: list[Unit] = list(skill_units(surface))
    units.extend(memory_units(surface))
    units.extend(channel_units(surface))
    units.extend(ruleblock_units(surface))
    return tuple(units)
