"""task.json 로드·검증 (L2)."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from . import money
from .errors import CfbError
from .models import (CHECK_KINDS, FORBIDDEN_TAGS, MAX_ACCEPTANCE, MAX_PROMPT_BYTES,
                     MAX_TASK_BYTES, TASK_SCHEMA, Check, CheckKind, Criterion, Task)
from .text import CONTROL_RE, canonical_json, normalize_text, regex_is_safe, sha256_hex

_TOP_KEYS = {"schema", "task_id", "title", "prompt", "acceptance_criteria",
             "forbidden_tags", "repo_head", "max_cost_usd", "mode", "notes"}
_REQUIRED = ("schema", "task_id", "title", "prompt", "acceptance_criteria",
             "forbidden_tags", "repo_head", "max_cost_usd")
_RE_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
_RE_CRIT_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_RE_HEAD = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")

# 정규식 안전검사는 text.regex_is_safe(단일 구현)를 쓴다(구 이름 호출 호환).


class _JsonProblem(Exception):
    pass


def _no_dup_pairs(pairs):
    seen = set()
    out = {}
    for key, value in pairs:
        if key in seen:
            raise _JsonProblem(f"중복 키: {key}")
        seen.add(key)
        out[key] = value
    return out


def _reject_constant(text: str):
    raise _JsonProblem(f"허용되지 않는 숫자 상수: {text}")


def _loads(text: str) -> Any:
    try:
        return json.loads(text, parse_float=Decimal, parse_int=int,
                          object_pairs_hook=_no_dup_pairs,
                          parse_constant=_reject_constant)
    except _JsonProblem as exc:
        raise CfbError("CFB-E113", detail=str(exc))
    except (json.JSONDecodeError, ValueError) as exc:
        raise CfbError("CFB-E113", detail=str(exc)[:200])


def _check_path(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise CfbError("CFB-E116", detail=f"{where}: path가 없습니다")
    if len(value) > 512:
        raise CfbError("CFB-E116", detail=f"{where}: path가 512자를 넘습니다")
    if "\\" in value:
        raise CfbError("CFB-E116", detail=f"{where}: 역슬래시 금지")
    if "\x00" in value:
        raise CfbError("CFB-E116", detail=f"{where}: NUL")
    if value.startswith("/") or value.startswith("//"):
        raise CfbError("CFB-E116", detail=f"{where}: 절대 경로 금지")
    if re.match(r"^[A-Za-z]:", value):
        raise CfbError("CFB-E116", detail=f"{where}: 드라이브 문자 금지")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise CfbError("CFB-E116", detail=f"{where}: ..·빈 세그먼트 금지")
    return value


def _compile_pattern(pattern: Any, where: str) -> str:
    if not isinstance(pattern, str) or not pattern:
        raise CfbError("CFB-E116", detail=f"{where}: pattern이 없습니다")
    if len(pattern) > 200:
        raise CfbError("CFB-E116", detail=f"{where}: pattern 200자 초과")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise CfbError("CFB-E116", detail=f"{where}: {exc}")
    if not regex_is_safe(pattern):
        raise CfbError("CFB-E116", detail=f"{where}: 위험한 정규식(ReDoS)")
    return pattern


def _parse_check(raw: Any, where: str) -> Check:
    if not isinstance(raw, dict):
        raise CfbError("CFB-E116", detail=f"{where}: check가 객체가 아닙니다")
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in CHECK_KINDS:
        raise CfbError("CFB-E116", detail=f"{where}: kind={kind!r}")
    allowed = {"kind"}
    path = ""
    pattern = ""
    value = ""
    min_matches = 1
    max_files = 500
    if kind in ("file_exists", "file_changed"):
        allowed |= {"path"}
        path = _check_path(raw.get("path"), where)
    elif kind == "grep":
        allowed |= {"path", "pattern", "min_matches", "max_files"}
        path = _check_path(raw.get("path"), where)
        pattern = _compile_pattern(raw.get("pattern"), where)
        min_matches = raw.get("min_matches", 1)
        if not isinstance(min_matches, int) or isinstance(min_matches, bool) \
                or not 1 <= min_matches <= 1000:
            raise CfbError("CFB-E116", detail=f"{where}: min_matches")
        max_files = raw.get("max_files", 500)
        if not isinstance(max_files, int) or isinstance(max_files, bool) \
                or not 1 <= max_files <= 5000:
            raise CfbError("CFB-E116", detail=f"{where}: max_files")
    elif kind == "result_contains":
        allowed |= {"value"}
        value = raw.get("value")
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise CfbError("CFB-E116", detail=f"{where}: value")
    for key in raw:
        if key not in allowed:
            raise CfbError("CFB-E116", detail=f"{where}: 알 수 없는 필드 {key}")
    return Check(kind=CheckKind(kind), path=path, pattern=pattern,
                 min_matches=min_matches, value=value, max_files=max_files)


def _parse_criteria(raw: Any) -> tuple:
    if not isinstance(raw, list) or not raw:
        raise CfbError("CFB-E116", detail="acceptance_criteria는 1..20개 배열")
    if len(raw) > MAX_ACCEPTANCE:
        raise CfbError("CFB-E116", detail=f"수용 기준 {len(raw)}개 > {MAX_ACCEPTANCE}")
    out = []
    seen = set()
    for idx, item in enumerate(raw):
        where = f"acceptance_criteria[{idx}]"
        if not isinstance(item, dict):
            raise CfbError("CFB-E116", detail=f"{where}: 객체가 아닙니다")
        for key in item:
            if key not in ("id", "text", "check"):
                raise CfbError("CFB-E116", detail=f"{where}: 알 수 없는 필드 {key}")
        crit_id = item.get("id")
        if not isinstance(crit_id, str) or not _RE_CRIT_ID.match(crit_id):
            raise CfbError("CFB-E116", detail=f"{where}: id 형식")
        if crit_id in seen:
            raise CfbError("CFB-E116", detail=f"{where}: id 중복 {crit_id}")
        seen.add(crit_id)
        text = item.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 300:
            raise CfbError("CFB-E116", detail=f"{where}: text")
        if CONTROL_RE.search(text):
            raise CfbError("CFB-E116", detail=f"{where}: text 제어문자")
        out.append(Criterion(id=crit_id, text=text,
                             check=_parse_check(item.get("check"), where)))
    return tuple(out)


def criteria_to_json(acceptance) -> str:
    items = []
    for crit in acceptance:
        check = {"kind": crit.check.kind.value}
        if crit.check.path:
            check["path"] = crit.check.path
        if crit.check.pattern:
            check["pattern"] = crit.check.pattern
        if crit.check.kind == CheckKind.GREP:
            check["min_matches"] = crit.check.min_matches
            check["max_files"] = crit.check.max_files
        if crit.check.value:
            check["value"] = crit.check.value
        items.append({"id": crit.id, "text": crit.text, "check": check})
    return canonical_json(items)


def parse_task(doc: Any, *, source: str, repo_root: Path | None = None,
               max_cost_micros: int | None = None) -> Task:
    if not isinstance(doc, dict):
        raise CfbError("CFB-E113", detail="최상위가 객체가 아닙니다")
    for key in doc:
        if key not in _TOP_KEYS:
            raise CfbError("CFB-E114", detail=f"알 수 없는 키: {key}")
    for key in _REQUIRED:
        if key not in doc:
            raise CfbError("CFB-E114", detail=f"필수 키 없음: {key}")
    if doc.get("schema") != TASK_SCHEMA:
        raise CfbError("CFB-E114", detail=f"schema={doc.get('schema')!r}")

    task_id = doc.get("task_id")
    if not isinstance(task_id, str) or not _RE_TASK_ID.match(task_id):
        raise CfbError("CFB-E115", detail=repr(task_id)[:80])
    if CONTROL_RE.search(task_id):
        raise CfbError("CFB-E115", detail="제어문자")

    title_raw = doc.get("title")
    if not isinstance(title_raw, str):
        raise CfbError("CFB-E114", detail="title이 문자열이 아닙니다")
    title = normalize_text(title_raw).strip()
    if CONTROL_RE.search(title):
        raise CfbError("CFB-E114", detail="title 제어문자")
    if not 1 <= len(title) <= 200:
        raise CfbError("CFB-E114", detail=f"title 길이 {len(title)}")

    prompt_raw = doc.get("prompt")
    if not isinstance(prompt_raw, str):
        raise CfbError("CFB-E111", detail="prompt가 문자열이 아닙니다")
    if "\x00" in prompt_raw:
        raise CfbError("CFB-E111", detail="prompt에 NUL")
    prompt = normalize_text(prompt_raw, max_bytes=MAX_PROMPT_BYTES)

    acceptance = _parse_criteria(doc.get("acceptance_criteria"))

    tags_raw = doc.get("forbidden_tags")
    if not isinstance(tags_raw, list):
        raise CfbError("CFB-E117", detail="배열이 아닙니다")
    tags: list[str] = []
    for tag in tags_raw:
        if not isinstance(tag, str) or tag not in FORBIDDEN_TAGS:
            raise CfbError("CFB-E117", detail=f"지원하지 않는 태그: {tag!r}")
        if tag in tags:
            raise CfbError("CFB-E117", detail=f"중복 태그: {tag}")
        tags.append(tag)

    repo_head = doc.get("repo_head")
    if not isinstance(repo_head, str):
        raise CfbError("CFB-E108", detail="repo_head가 문자열이 아닙니다")
    if repo_head and not _RE_HEAD.match(repo_head):
        raise CfbError("CFB-E108", detail=f"repo_head 형식: {repo_head[:16]}")

    max_cost_raw = doc.get("max_cost_usd")
    if not isinstance(max_cost_raw, str):
        raise CfbError("CFB-E109", detail="max_cost_usd는 문자열")
    max_cost = money.parse_usd(max_cost_raw, allow_zero=False)
    if max_cost_micros is not None and max_cost > max_cost_micros:
        raise CfbError("CFB-G003",
                       detail=f"{money.format_micros(max_cost)} > "
                              f"{money.format_micros(max_cost_micros)}")

    mode = doc.get("mode", "")
    if not isinstance(mode, str) or mode not in ("", "local", "cloud"):
        raise CfbError("CFB-E114", detail=f"mode={mode!r}")

    notes = doc.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 2000:
        raise CfbError("CFB-E114", detail="notes")

    task = Task(task_id=task_id, title=title, prompt=prompt,
                acceptance=acceptance, forbidden_tags=tuple(tags),
                repo_head=repo_head, max_cost_micros=max_cost, mode=mode,
                notes=notes, source_path=source,
                sha256="", warnings=())
    return replace(task, sha256=task_fingerprint(task))


def task_fingerprint(task: Task) -> str:
    material = {
        "v": 1,
        "task_id": task.task_id,
        "title": task.title,
        "prompt_sha256": sha256_hex(task.prompt),
        "acceptance": criteria_to_json(task.acceptance),
        "forbidden_tags": list(task.forbidden_tags),
        "max_cost_micros": task.max_cost_micros,
        "mode": task.mode,
        "notes_sha256": sha256_hex(task.notes),
    }
    return sha256_hex(canonical_json(material))


def acceptance_hash(task: Task) -> str:
    return sha256_hex(criteria_to_json(task.acceptance))


def notes_hash(task: Task) -> str:
    return sha256_hex(task.notes)


def load_task(path: str | Path, *, repo_root: Path | None = None,
              max_cost_micros: int | None = None) -> Task:
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            raw = fh.read(MAX_TASK_BYTES + 1)
    except FileNotFoundError:
        raise CfbError("CFB-E101", detail=str(p))
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{p}: {exc}")
    if len(raw) > MAX_TASK_BYTES:
        raise CfbError("CFB-E111", detail=f"task.json {len(raw)} > {MAX_TASK_BYTES}")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise CfbError("CFB-E112", detail=str(p))
    doc = _loads(text)
    return parse_task(doc, source=str(p), repo_root=repo_root,
                      max_cost_micros=max_cost_micros)


def with_head(task: Task, head: str) -> Task:
    return replace(task, repo_head=head)


def task_summary(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "title": task.title,
        "schema": TASK_SCHEMA,
        "acceptance_count": len(task.acceptance),
        "forbidden_tags": list(task.forbidden_tags),
        "repo_head": task.repo_head,
        "max_cost_usd": money.format_micros(task.max_cost_micros),
        "mode": task.mode,
        "notes_present": bool(task.notes),
        "prompt_sha256": sha256_hex(task.prompt),
    }


def task_from_snapshot(row: Mapping[str, Any], *, source: str = "ledger") -> Task:
    def get(key, default=None):
        try:
            return row[key]
        except (KeyError, IndexError):
            return default

    acceptance_json = get("acceptance_json") or "[]"
    try:
        criteria = json.loads(acceptance_json)
    except json.JSONDecodeError:
        criteria = []
    tags_json = get("forbidden_tags_json") or "[]"
    try:
        tags = tuple(json.loads(tags_json))
    except json.JSONDecodeError:
        tags = ()
    return Task(
        task_id=get("task_id", ""),
        title=get("title", ""),
        prompt="",
        acceptance=_parse_criteria(criteria) if criteria else (),
        forbidden_tags=tuple(tags),
        repo_head=get("repo_head", "") or "",
        max_cost_micros=int(get("max_cost_micros", 1) or 1),
        mode="",
        notes="",
        source_path=source,
        sha256=get("task_fp", ""),
        warnings=(),
    )
