"""자기검사 S01~S05 (§12.2). 네트워크·홈 디렉터리 의존 없음."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from .canon import render
from .errors import InputError, PrefixGuardError
from .models import Cause, Policy, Reconciliation, Severity, Snapshot
from .snapshot import iter_snapshots

SYS_STATIC = (
    "You are a coding agent operating inside a repository.\n"
    "Follow the repository rules exactly and keep replies short.\n"
    "When you need a file, read it first; never guess its contents.\n") * 33

READ_FILE = {"name": "read_file", "description": "파일 읽기",
             "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}
GREP = {"name": "grep", "description": "검색",
        "input_schema": {"type": "object", "properties": {"pat": {"type": "string"}}}}
WRITE_FILE = {"name": "write_file", "description": "파일 쓰기",
              "input_schema": {"type": "object", "properties": {
                  "path": {"type": "string"}, "data": {"type": "string"}}}}

MSGS4 = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"},
         {"role": "user", "content": "u2"}, {"role": "assistant", "content": "a2"}]


def _record(**over: Any) -> dict[str, Any]:
    base = {
        "ts": "2026-12-08T02:27:57Z", "session_id": "s-01", "model": "claude-sonnet-4-6",
        "system": SYS_STATIC, "tools": [GREP, READ_FILE, WRITE_FILE],
        "messages": list(MSGS4), "settings": {"effort": "high"},
        "usage": {"input_tokens": 200, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0, "output_tokens": 40},
    }
    base.update(over)
    return base


def _write_jsonl(path: str, records: Sequence[Any]) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for record in records:
            if isinstance(record, str):
                fh.write(record + "\n")
            else:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _namespace(**over: Any):
    from .cli import default_namespace
    ns = default_namespace()
    for key, value in over.items():
        setattr(ns, key, value)
    return ns


def _parsed(path: str, ns: Any) -> list[Snapshot]:
    policy = _policy(ns)
    return list(iter_snapshots(path, policy=policy,
                               on_invalid=getattr(ns, "on_invalid", "fail"),
                               max_skip=getattr(ns, "max_skip", None),
                               usage_format=getattr(ns, "usage_format", "auto")))


def _policy(ns: Any) -> Policy:
    from .cli import _policy as build
    return build(ns)


def _run(path: str, **over: Any):
    from .cli import run_analysis
    ns = _namespace(**over)
    ns.input = path
    return run_analysis(ns), ns


def _mk(tmp: str, name: str, records: Sequence[Any]) -> str:
    path = os.path.join(tmp, name)
    _write_jsonl(path, records)
    return path


class _Collector:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, sid: str, ok: bool, message: str, detail: Any = None) -> None:
        item = {"id": sid, "status": "PASS" if ok else "FAIL", "message": message,
                "detail": detail}
        self.items.append(item)
        if not ok:
            raise _Failed(sid, message, detail)


class _Failed(Exception):
    def __init__(self, sid: str, message: str, detail: Any) -> None:
        super().__init__(message)
        self.sid = sid
        self.message = message
        self.detail = detail


# ------------------------------------------------------------------ S01

def s01(tmp: str, out: _Collector) -> None:
    records = []
    reads = [100, 2000, 4000]
    for index in range(3):
        records.append(_record(
            ts="2026-12-08T02:2%d:57Z" % (7 + index),
            messages=MSGS4[:index + 1],
            usage={"input_tokens": 200, "cache_read_input_tokens": reads[index],
                   "cache_creation_input_tokens": 0, "output_tokens": 40}))
    path = _mk(tmp, "s01.jsonl", records)
    result, _ns = _run(path, collect_verdicts=True)
    verdicts = result.verdicts
    out.add("S01", len(verdicts) == 2, "append-only 쌍 2개", len(verdicts))
    out.add("S01", all(v.cause is Cause.OK and v.kind in ("append", "identical")
                       for v in verdicts),
            "두 쌍 모두 ok/append", [(v.cause.value, v.kind) for v in verdicts])
    out.add("S01", all(v.lost_tokens == 0 for v in verdicts), "lost 0",
            [v.lost_tokens for v in verdicts])
    out.add("S01", all(v.reconciliation is Reconciliation.CONSISTENT for v in verdicts),
            "화해 consistent", [v.reconciliation.value for v in verdicts])
    bad = [f for f in result.findings if f.severity.rank >= Severity.WARNING.rank]
    out.add("S01", not bad, "error·warning 0", [f.rule_id for f in bad])
    expected = (100 + 2000 + 4000) / ((200 + 100) + (200 + 2000) + (200 + 4000))
    out.add("S01", result.totals.hit_rate is not None
            and abs(result.totals.hit_rate - expected) < 1e-9,
            "가중 히트율 %.4f" % expected, result.totals.hit_rate)


# ------------------------------------------------------------------ S02

def s02(tmp: str, out: _Collector) -> None:
    reordered = [WRITE_FILE, READ_FILE, GREP]
    base_tools = [READ_FILE, GREP, WRITE_FILE]
    path = _mk(tmp, "s02.jsonl", [
        _record(ts="2026-12-08T02:27:57Z", messages=MSGS4[:1], tools=base_tools),
        _record(ts="2026-12-08T02:28:31Z", messages=MSGS4[:1], tools=reordered),
    ])
    result, _ns = _run(path, collect_verdicts=True)
    verdict = result.verdicts[0]
    prev_prefix = verdict.prev_prefix_tokens
    out.add("S02", verdict.cause is Cause.TOOLS_ORDER and verdict.kind == "reorder",
            "tools-order/reorder", (verdict.cause.value, verdict.kind))
    out.add("S02", verdict.block == "tools", "block=tools", verdict.block)
    out.add("S02", verdict.divergence.offset == 20, "offset 20",
            verdict.divergence.offset)
    out.add("S02", verdict.matched_tokens == 6, "matched 6", verdict.matched_tokens)
    out.add("S02", verdict.matched_tokens < 0.1 * prev_prefix,
            "matched < 0.1·prev (prev=%d)" % prev_prefix, verdict.matched_tokens)
    out.add("S02", verdict.lost_tokens > 0.9 * prev_prefix,
            "lost > 0.9·prev", verdict.lost_tokens)
    out.add("S02", "PG-L201" not in [f.rule_id for f in result.findings],
            "PG-L201 미발행", [f.rule_id for f in result.findings])
    prev_snap, cur_snap = _parsed(path, _namespace())[:2]
    from .canon import fingerprints
    policy = Policy()
    prev_fp = fingerprints(prev_snap, render(prev_snap), policy)
    cur_fp = fingerprints(cur_snap, render(cur_snap), policy)
    out.add("S02", prev_fp.tools_set == cur_fp.tools_set, "tools_set 지문 동일",
            (prev_fp.tools_set, cur_fp.tools_set))
    out.add("S02", prev_prefix > 1024, "정적 블록이 최소치를 넘는다(above)", prev_prefix)


# ------------------------------------------------------------------ S03

def s03(tmp: str, out: _Collector) -> None:
    dynamic = "너는 비서다.\n현재 시각: %s\n"
    records = [
        _record(ts="2026-12-08T02:27:57Z", system=dynamic % "2026-12-08T02:27:57Z",
                tools=[], messages=MSGS4[:1], usage=None),
        _record(ts="2026-12-08T02:28:31Z", system=dynamic % "2026-12-08T02:28:31Z",
                tools=[], messages=MSGS4[:2], usage=None),
    ]
    path = _mk(tmp, "s03a.jsonl", records)
    result, _ns = _run(path, collect_verdicts=True)
    ids = [f.rule_id for f in result.findings]
    out.add("S03", "PG-L102" in ids, "PG-L102 발행", ids)
    l102 = [f for f in result.findings if f.rule_id == "PG-L102"]
    out.add("S03", any(f.evidence.get("pattern_id") == "P01" for f in l102),
            "P01 타임스탬프 탐지", [f.evidence.get("pattern_id") for f in l102])
    l101 = [f for f in result.findings if f.rule_id == "PG-L101"]
    out.add("S03", bool(l101) and any(f.evidence.get("state") == "below" for f in l101),
            "PG-L101 below", [f.evidence.get("state") for f in l101])
    out.add("S03", any(f.severity is Severity.ERROR for f in l101), "L101 severity error",
            [f.severity.value for f in l101])
    verdict = result.verdicts[0]
    out.add("S03", verdict.cause is Cause.BELOW_MIN_TOKENS,
            "cause below-min-tokens", verdict.cause.value)
    out.add("S03", verdict.evidence.get("prior_cause") == "system-edit",
            "prior_cause system-edit", verdict.evidence.get("prior_cause"))
    out.add("S03", verdict.lost_tokens == 0, "lost 0", verdict.lost_tokens)
    never = int(verdict.evidence.get("never_formed_tokens", 0) or 0)
    out.add("S03", never > 0, "never_formed > 0", never)
    blob = json.dumps([f.to_dict() for f in result.findings], ensure_ascii=False)
    out.add("S03", "2026-12-08T02:27:57Z" not in blob, "finding에 타임스탬프 원문 없음")

    big_tool = {"name": "huge", "description": "설명 " * 2200,
                "input_schema": {"type": "object", "properties": {}}}
    path_b = _mk(tmp, "s03b.jsonl", [_record(system=dynamic % "2026-12-08T02:27:57Z",
                                             tools=[big_tool],
                                             messages=MSGS4[:1], usage=None)])
    result_b, _ns = _run(path_b)
    out.add("S03", "PG-L101" not in [f.rule_id for f in result_b.findings],
            "1,200토큰 도구가 있으면 L101 미발행",
            [f.rule_id for f in result_b.findings])


# ------------------------------------------------------------------ S04

def s04(tmp: str, out: _Collector) -> None:
    with_insert = [MSGS4[0], {"role": "system", "content": "추가 지시: 짧게"},
                   MSGS4[1], MSGS4[2], MSGS4[3]]
    records = [
        _record(ts="2026-12-08T02:27:57Z", messages=MSGS4),
        _record(ts="2026-12-08T02:28:31Z", messages=with_insert),
        _record(ts="2026-12-08T02:29:05Z",
                messages=[MSGS4[0], {"role": "system", "content": "추가 지시: 짧게"}]),
    ]
    path = _mk(tmp, "s04a.jsonl", records)
    result, _ns = _run(path, collect_verdicts=True)
    first, second = result.verdicts[0], result.verdicts[1]
    out.add("S04", first.cause is Cause.MID_INSERT and first.kind == "insert",
            "A1 mid-insert/insert", (first.cause.value, first.kind))
    out.add("S04", first.divergence.msg_index == 1, "A1 msg_index 1",
            first.divergence.msg_index)
    out.add("S04", second.cause is Cause.COMPACTION and second.kind == "truncate",
            "A2 compaction/truncate (IndexError 없음)",
            (second.cause.value, second.kind))
    out.add("S04", second.divergence.msg_index == 2, "A2 msg_index 2",
            second.divergence.msg_index)

    snaps = _parsed(path, _namespace())
    rendered = [render(s) for s in snaps]
    expected_first = rendered[0].aligned_messages_start + rendered[0].msg_starts[1]
    expected_second = rendered[1].aligned_messages_start + rendered[1].msg_starts[2]
    out.add("S04", first.divergence.offset == expected_first,
            "A1 offset == 메시지 1 시작(%d)" % expected_first, first.divergence.offset)
    out.add("S04", second.divergence.offset == expected_second,
            "A2 offset == 메시지 2 시작(%d)" % expected_second, second.divergence.offset)
    ids = [f.rule_id for f in result.findings]
    out.add("S04", "PG-L204" in ids and "PG-L203" in ids, "PG-L204·PG-L203 발행", ids)
    out.add("S04", first.evidence.get("msg_count_prev") == 4
            and first.evidence.get("msg_count_cur") == 5, "A1 4→5",
            (first.evidence.get("msg_count_prev"), first.evidence.get("msg_count_cur")))

    path_b = _mk(tmp, "s04b.jsonl", [
        _record(ts="2026-12-08T02:27:57Z", messages=MSGS4),
        _record(ts="2026-12-08T02:28:31Z",
                messages=[MSGS4[0], {"role": "system", "content": "요약: u2,a2"}]),
    ])
    result_b, _ns = _run(path_b, collect_verdicts=True)
    verdict_b = result_b.verdicts[0]
    out.add("S04", verdict_b.cause is Cause.COMPACTION and verdict_b.kind == "summary",
            "B1 compaction/summary", (verdict_b.cause.value, verdict_b.kind))
    out.add("S04", verdict_b.divergence.msg_index == 1, "B1 msg_index 1",
            verdict_b.divergence.msg_index)
    out.add("S04", verdict_b.evidence.get("msg_count_prev") == 4
            and verdict_b.evidence.get("msg_count_cur") == 2, "B1 4→2",
            (verdict_b.evidence.get("msg_count_prev"),
             verdict_b.evidence.get("msg_count_cur")))


# ------------------------------------------------------------------ S05

def s05(tmp: str, out: _Collector) -> None:
    sentinel = "SENTINEL-SECRET-42"
    lines = [
        {"ts": "2026-12-08T02:27:57Z", "session_id": "a", "model": "gpt-5.6",
         "system": "s", "messages": [{"role": "user", "content": "u"}],
         "usage": {"prompt_tokens": 1000,
                   "prompt_tokens_details": {"cached_tokens": 800},
                   "completion_tokens": 10}},
        {"ts": "2026-12-08T02:28:57Z", "session_id": "b", "model": "gpt-5.6",
         "system": "s", "messages": [{"role": "user", "content": "u"}],
         "usage": {"input_tokens": 500,
                   "input_tokens_details": {"cached_tokens": 100},
                   "output_tokens": 10}},
        {"ts": "2026-12-08T02:29:57Z", "session_id": "c", "model": "claude-sonnet-4-6",
         "system": "s", "messages": [{"role": "user", "content": "u"}],
         "usage": {"input_tokens": 100, "cache_read_input_tokens": 900,
                   "cache_creation_input_tokens": 0, "output_tokens": 10}},
        {"ts": "2026-12-08T02:30:57Z", "session_id": "d", "model": "claude-sonnet-4-6",
         "system": sentinel, "messages": [{"role": "user", "content": "u"}],
         "usage": {"input_tokens": 0, "cache_read_input_tokens": 0,
                   "cache_creation_input_tokens": 1000, "output_tokens": 10}},
        "{not json " + sentinel,
    ]
    path = _mk(tmp, "s05.jsonl", lines)
    ns = _namespace(on_invalid="skip", max_skip=1, allow_empty=True)
    snaps = _parsed(path, ns)
    out.add("S05", len(snaps) == 4, "무효 1건 건너뛴 4레코드", len(snaps))
    checks = [(s.usage.input_total, s.usage.cached_read) for s in snaps if s.usage]
    out.add("S05", checks == [(1000, 800), (500, 100), (1000, 900), (1000, 0)],
            "usage 정규화(OpenAI Chat/Responses/Anthropic)", checks)

    audit = os.path.join(tmp, "s05.audit.jsonl")
    result, _ns = _run(path, on_invalid="skip", max_skip=1, audit=audit)
    out.add("S05", result.input.records == 4 and result.input.skipped == 1,
            "skip 모드 records/skipped = 4/1",
            (result.input.records, result.input.skipped))
    text = Path(audit).read_text(encoding="utf-8")
    out.add("S05", sentinel not in text, "감사 로그에 센티널 없음")
    out.add("S05", any('"records":4' in line and '"skipped":1' in line
                       for line in text.splitlines()), "run_end 4/1")
    fails = False
    try:
        list(iter_snapshots(path, policy=Policy(), on_invalid="fail"))
    except InputError as exc:
        fails = exc.code == "PG-I001"
    out.add("S05", fails, "기본 fail → PG-I001(exit 4)")


# ------------------------------------------------------------------ 실행

def run_selftest(*, tmp_dir: str | None = None,
                 verbose: bool = False) -> tuple[list[dict[str, Any]], int]:
    if tmp_dir:
        Path(tmp_dir).mkdir(parents=True, exist_ok=True)
        base = tmp_dir
        cleanup = False
    else:
        base = tempfile.mkdtemp(prefix="pg-selftest-")
        cleanup = True
    collected: list[dict[str, Any]] = []
    code = 0
    try:
        for sid, func in (("S01", s01), ("S02", s02), ("S03", s03),
                          ("S04", s04), ("S05", s05)):
            collector = _Collector()
            try:
                func(base, collector)
                collected.append({"id": sid, "status": "PASS",
                                  "message": "통과 (%d개 단언)" % len(collector.items),
                                  "detail": collector.items if verbose else None})
            except _Failed as exc:
                collected.append({"id": sid, "status": "FAIL",
                                  "message": "%s: %s" % (exc.sid, exc.message),
                                  "detail": collector.items})
                code = 7
            except PrefixGuardError as exc:
                collected.append({"id": sid, "status": "FAIL",
                                  "message": "%s: %s" % (exc.code, exc.message),
                                  "detail": None})
                code = 7
            except Exception as exc:                 # 자기검사 실패는 exit 7
                collected.append({"id": sid, "status": "FAIL",
                                  "message": "%s: %s" % (type(exc).__name__, exc),
                                  "detail": None})
                code = 7
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(base, ignore_errors=True)
    return collected, code
