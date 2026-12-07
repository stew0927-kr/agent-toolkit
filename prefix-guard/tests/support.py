"""테스트 공용 도우미."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from prefix_guard import cli
from prefix_guard.canon import fingerprints, render
from prefix_guard.compare import compare_pair
from prefix_guard.models import Policy, Snapshot, SourceRef, Usage
from prefix_guard.pricing import PriceTable
from prefix_guard.snapshot import normalize_usage, parse_line

READ_FILE = {"name": "read_file", "description": "파일 읽기",
             "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}
GREP = {"name": "grep", "description": "검색",
        "input_schema": {"type": "object", "properties": {"pat": {"type": "string"}}}}
WRITE_FILE = {"name": "write_file", "description": "파일 쓰기",
              "input_schema": {"type": "object", "properties": {
                  "path": {"type": "string"}, "data": {"type": "string"}}}}
TOOLS = [READ_FILE, GREP, WRITE_FILE]

# 3줄 × 33회 = 5,841자(접두 ~1,500토큰) — below-min 후처리에 덮이지 않는다.
SYS_STATIC = (
    "You are a coding agent operating inside a repository.\n"
    "Follow the repository rules exactly and keep replies short.\n"
    "When you need a file, read it first; never guess its contents.\n") * 33

MSGS4 = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"},
         {"role": "user", "content": "u2"}, {"role": "assistant", "content": "a2"}]

TS1 = "2026-12-08T02:27:57Z"
TS2 = "2026-12-08T02:28:57Z"


def snapshot(**over: Any) -> Snapshot:
    base = dict(ts=datetime(2026, 12, 8, 2, 27, 57, tzinfo=timezone.utc), ts_raw=TS1,
                session_id="s-01", model="claude-sonnet-4-6", system=SYS_STATIC,
                tools=tuple(TOOLS), messages=tuple(MSGS4),
                settings={"effort": "high"}, usage=None,
                source=SourceRef(origin="test", line_no=1, byte_offset=0,
                                 line_sha256=""))
    base.update(over)
    return Snapshot(**base)


def record(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ts": TS1, "session_id": "s-01", "model": "claude-sonnet-4-6",
        "system": SYS_STATIC, "tools": TOOLS, "messages": MSGS4,
        "settings": {"effort": "high"},
        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0, "output_tokens": 10},
    }
    base.update(over)
    return base


def usage_record(cached: int = 0, *, base_tokens: int = 100, write: int = 0,
                 output: int = 10) -> dict[str, Any]:
    return {"input_tokens": base_tokens, "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": write, "output_tokens": output}


def openai_usage(prompt: int = 1000, cached: int = 0, *,
                 output: int = 10) -> dict[str, Any]:
    return {"prompt_tokens": prompt, "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens": output}


def parse_record(data: Mapping[str, Any], *, policy: Policy | None = None,
                 line_no: int = 1, **kwargs: Any) -> Snapshot:
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    source = SourceRef(origin="test", line_no=line_no, byte_offset=0, line_sha256="")
    return parse_line(raw, source=source, policy=policy or Policy(), **kwargs)


def pair(prev_record: Mapping[str, Any] | None = None,
         cur_record: Mapping[str, Any] | None = None,
         *, policy: Policy | None = None, price: Any = None,
         prices: PriceTable | None = None, ttl_sec: int | None = None):
    policy = policy or Policy()
    prev_data = dict(prev_record or record(ts=TS1))
    cur_data = dict(cur_record or record(ts=TS2))
    prev = parse_record(prev_data, policy=policy)
    prev = Snapshot(**{**prev.__dict__, "seq": 1})
    cur = parse_record(cur_data, policy=policy)
    cur = Snapshot(**{**cur.__dict__, "seq": 2})
    prev_r, cur_r = render(prev), render(cur)
    prev_fp = fingerprints(prev, prev_r, policy)
    cur_fp = fingerprints(cur, cur_r, policy)
    if price is None and prices is not None:
        price = prices.resolve(cur.model)
    verdict = compare_pair(prev, cur, policy, prev_r, cur_r, prev_fp, cur_fp,
                          price=price, ttl_sec=ttl_sec)
    return verdict, prev, cur, prev_r, cur_r, prev_fp, cur_fp


def run_cli(argv: Sequence[str], stdin_text: str | None = None):
    out, err = io.StringIO(), io.StringIO()
    old_stdin = sys.stdin
    if stdin_text is not None:
        sys.stdin = io.TextIOWrapper(io.BytesIO(stdin_text.encode("utf-8")),
                                     encoding="utf-8")
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
    finally:
        if stdin_text is not None:
            try:
                sys.stdin.detach()
            except Exception:
                pass
            sys.stdin = old_stdin
    return code, out.getvalue(), err.getvalue()


def write_jsonl(path: str, records: Sequence[Any]) -> str:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for item in records:
            if isinstance(item, (bytes, str)) and not isinstance(item, Mapping):
                text = item.decode("utf-8") if isinstance(item, bytes) else item
                fh.write(text + "\n")
            else:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    return path


def write_json(path: str, value: Any) -> str:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(value, fh, ensure_ascii=False)
    return path


class TempDir:
    def __enter__(self) -> str:
        self._dir = tempfile.TemporaryDirectory(prefix="pg-test-")
        return self._dir.name

    def __exit__(self, *exc) -> None:
        self._dir.cleanup()


def temp_dir() -> str:
    return tempfile.mkdtemp(prefix="pg-test-")


def statuses(page: str) -> list[str]:
    return [line.split()[0] for line in page.splitlines() if line.strip()]
