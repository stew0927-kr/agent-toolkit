"""트레이스 증거 (§7). 중립 스키마 `hobble-trace/1` + Claude Code 어댑터.

파일을 읽기만 한다. 네트워크·타임스탬프 보정 없음.
"""
from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .errors import InputError
from .models import Policy, TraceEvent, TraceSummary

NEUTRAL_EVENTS = frozenset({
    "run_start", "tool_call", "tool_result", "review", "delegate", "message",
    "run_end", "error", "unknown",
})
_KNOWN_STATUS = frozenset({"ok", "error", "stopped", "completed"})
_REVIEW_VOCAB = ("review", "critic", "judge", "검토", "리뷰")


@dataclass
class TraceStats:
    events: int = 0
    ignored: int = 0
    invalid: int = 0
    lines: int = 0
    bytes_read: int = 0
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"events": self.events, "ignored": self.ignored,
                "invalid": self.invalid, "lines": self.lines,
                "bytes_read": self.bytes_read, "sha256": self.sha256}


def canonical_hash(obj: Any) -> str:
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def fingerprint(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), total


def _detect_format(rec: Mapping[str, Any]) -> str:
    if "event" in rec:
        return "neutral"
    if "type" in rec and ("message" in rec or "toolUseResult" in rec):
        return "claude-code"
    raise InputError("트레이스 형식을 판별할 수 없습니다", code="HA-I002",
                     hint="--format neutral 또는 --format claude-code로 명시하세요")


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def adapt_record( rec: Mapping[str, Any], fmt: str, index: int,
                 ) -> TraceEvent | None:
    events = adapt_records(rec, fmt, index)
    return events[0] if events else None


def adapt_records(rec: Mapping[str, Any], fmt: str, index: int,
                  ) -> list[TraceEvent]:
    if not isinstance(rec, Mapping):
        raise InputError("트레이스 레코드가 객체가 아닙니다", code="HA-I003")
    if fmt == "auto":
        fmt = _detect_format(rec)
    if fmt == "neutral":
        return [_adapt_neutral(rec, index)]
    if fmt == "claude-code":
        return _adapt_claude(rec, index)
    raise InputError(f"알 수 없는 트레이스 형식: {fmt}", code="HA-I002")


def _adapt_neutral(rec: Mapping[str, Any], index: int) -> TraceEvent:
    run_id = rec.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise InputError("run_id가 없습니다", code="HA-I007",
                         detail={"index": index})
    event = rec.get("event")
    if not isinstance(event, str) or event not in NEUTRAL_EVENTS:
        event = "unknown"
    status = _str_or_none(rec.get("status"))
    if status is not None and status not in _KNOWN_STATUS:
        status = _str_or_none(rec.get("status"))
    delegated = rec.get("delegated")
    return TraceEvent(
        index=index, run_id=run_id, event=event,
        ts=_str_or_none(rec.get("ts")),
        tool=_str_or_none(rec.get("tool")),
        args_hash=_str_or_none(rec.get("args_hash")),
        result_hash=_str_or_none(rec.get("result_hash")),
        call_id=_str_or_none(rec.get("call_id")),
        parent_id=_str_or_none(rec.get("parent_id")),
        status=status,
        tokens=_int_or_none(rec.get("tokens")),
        budget_max=_int_or_none(rec.get("budget_max")),
        budget_used=_int_or_none(rec.get("budget_used")),
        elapsed_ms=_int_or_none(rec.get("elapsed_ms")),
        remaining_tasks=_int_or_none(rec.get("remaining_tasks")),
        review_of=_str_or_none(rec.get("review_of")),
        delegated=bool(delegated) if isinstance(delegated, bool) else
        str(delegated).lower() == "true",
    )


def _is_reviewer(name: str | None, description: str | None = None) -> bool:
    blob = f"{name or ''} {description or ''}".casefold()
    return any(word in blob for word in _REVIEW_VOCAB)


def _adapt_claude(rec: Mapping[str, Any], index: int) -> list[TraceEvent]:
    run_id = rec.get("sessionId") or rec.get("run_id") or rec.get("session_id")
    if not isinstance(run_id, str) or not run_id:
        run_id = "claude-code"
    kind = rec.get("type")
    out: list[TraceEvent] = []
    if kind == "assistant":
        message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    name = _str_or_none(block.get("name"))
                    call_id = _str_or_none(block.get("id"))
                    sub = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if _is_reviewer(name, _str_or_none(sub.get("subagent_type"))
                                    or _str_or_none(sub.get("description"))):
                        out.append(TraceEvent(index=index, run_id=run_id,
                                              event="review", tool=name,
                                              call_id=call_id,
                                              review_of=_str_or_none(sub.get("review_of"))))
                    else:
                        out.append(TraceEvent(
                            index=index, run_id=run_id, event="tool_call",
                            tool=name, call_id=call_id,
                            args_hash=canonical_hash(block.get("input"))))
        if not out:
            out.append(TraceEvent(index=index, run_id=run_id, event="message"))
        return out
    if kind == "user":
        message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    out.append(TraceEvent(
                        index=index, run_id=run_id, event="tool_result",
                        call_id=_str_or_none(block.get("tool_use_id")),
                        result_hash=canonical_hash(block.get("content")),
                        status="error" if block.get("is_error") else "ok"))
        if not out:
            out.append(TraceEvent(index=index, run_id=run_id, event="message"))
        return out
    if kind == "system":
        return [TraceEvent(index=index, run_id=run_id, event="message")]
    return [TraceEvent(index=index, run_id=run_id, event="unknown")]


def iter_events(path: Path, policy: Policy, *,
                stats: TraceStats | None = None,
                on_invalid: str = "error",
                max_skip: int = 0,
                allow_empty: bool = False) -> Iterator[TraceEvent]:
    """JSONL을 한 줄씩 읽어 TraceEvent를 낸다(전체를 메모리에 쌓지 않는다)."""
    stats = stats if stats is not None else TraceStats()
    fmt = policy.trace_format
    digest = hashlib.sha256()
    total = 0
    index = 0
    skipped = 0
    try:
        fh = open(path, "rb")
    except FileNotFoundError as exc:
        raise InputError(f"트레이스를 찾을 수 없습니다: {path}", code="HA-S001") from exc
    except OSError as exc:
        raise InputError(f"트레이스를 읽을 수 없습니다: {path}", code="HA-S001") from exc
    with fh:
        for raw in fh:
            total += len(raw)
            digest.update(raw)
            stats.lines += 1
            if len(raw) > policy.max_trace_line_bytes:
                raise InputError(
                    f"트레이스 라인이 상한을 넘었습니다({len(raw)}B > "
                    f"{policy.max_trace_line_bytes}B)", code="HA-I004",
                    detail={"line": stats.lines})
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                # BOM이 있는 JSONL도 읽는다(첫 줄 `utf-8-sig`, 없으면 그대로 utf-8).
                rec = json.loads(stripped.decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                if on_invalid == "skip" and skipped < max_skip:
                    skipped += 1
                    stats.invalid += 1
                    continue
                raise InputError(f"트레이스 JSON 문법 오류({stats.lines}행): {exc}",
                                 code="HA-I003", detail={"line": stats.lines}) from exc
            if not isinstance(rec, dict):
                if on_invalid == "skip" and skipped < max_skip:
                    skipped += 1
                    stats.invalid += 1
                    continue
                raise InputError("트레이스 레코드가 객체가 아닙니다", code="HA-I003",
                                 detail={"line": stats.lines})
            for ev in adapt_records(rec, fmt, index):
                if ev.event == "unknown":
                    stats.ignored += 1
                index += 1
                stats.events += 1
                if stats.events > policy.max_trace_events:
                    raise InputError("트레이스 이벤트 수 상한 초과", code="HA-I005")
                yield ev
    stats.bytes_read = total
    stats.sha256 = digest.hexdigest()
    if stats.events == 0 and not allow_empty:
        raise InputError("빈 트레이스입니다(이벤트 0건)", code="HA-I006",
                         hint="--allow-empty로 0건 요약을 허용할 수 있습니다")


@dataclass
class _Call:
    tool: str | None
    args_hash: str | None
    result_hash: str | None = None
    call_id: str | None = None
    delegated: bool = False
    status: str | None = None


@dataclass
class _RunState:
    budget_max: int | None = None
    budget_used: int | None = None
    remaining_tasks: int | None = None
    end_status: str | None = None
    calls: list[_Call] = field(default_factory=list)
    has_elapsed: bool = False
    reviews: int = 0


def summarize_trace(events: Iterable[TraceEvent], *, window: int,
                    fmt: str, file_name: str, file_sha256: str
                    ) -> TraceSummary:
    """4지표를 한 번의 순회로 계산한다(입력 순서만 본다)."""
    runs: dict[str, _RunState] = {}
    calls = 0
    calls_with_hash = 0
    reviews = 0
    per_call_reviews = 0
    ignored = 0
    events_count = 0
    last_event: str | None = None
    last_call_id: str | None = None
    seen_call_ids: set[str] = set()

    for ev in events:
        events_count += 1
        if ev.event == "unknown":
            ignored += 1
        state = runs.setdefault(ev.run_id, _RunState())
        if ev.elapsed_ms is not None:
            state.has_elapsed = True
        if ev.event == "run_start":
            if ev.budget_max is not None:
                state.budget_max = ev.budget_max
            if ev.remaining_tasks is not None:
                state.remaining_tasks = ev.remaining_tasks
        elif ev.event == "tool_call":
            calls += 1
            if ev.args_hash:
                calls_with_hash += 1
            state.calls.append(_Call(tool=ev.tool, args_hash=ev.args_hash,
                                     call_id=ev.call_id, delegated=ev.delegated))
            if ev.call_id:
                seen_call_ids.add(ev.call_id)
            last_call_id = ev.call_id
        elif ev.event == "tool_result":
            for call in reversed(state.calls):
                if ev.call_id is None or call.call_id == ev.call_id:
                    call.result_hash = ev.result_hash
                    call.status = ev.status
                    break
            if ev.budget_max is not None:
                state.budget_max = ev.budget_max
        elif ev.event == "review":
            reviews += 1
            state.reviews += 1
            if ev.review_of is not None and ev.review_of in seen_call_ids:
                per_call_reviews += 1
            elif ev.review_of is None and last_event == "tool_call":
                per_call_reviews += 1
        elif ev.event == "run_end":
            if ev.status is not None:
                state.end_status = ev.status
            if ev.budget_max is not None:
                state.budget_max = ev.budget_max
            if ev.budget_used is not None:
                state.budget_used = ev.budget_used
            if ev.remaining_tasks is not None:
                state.remaining_tasks = ev.remaining_tasks
            if ev.elapsed_ms is not None:
                state.has_elapsed = True
        last_event = ev.event

    duplicate_calls = 0
    delegation_duplicates = 0
    retry_bursts = 0
    for state in runs.values():
        for idx, call in enumerate(state.calls):
            window_prev = state.calls[max(0, idx - window):idx]
            if call.args_hash:
                for prev in window_prev:
                    if prev.tool == call.tool and prev.args_hash == call.args_hash \
                            and prev.result_hash and call.result_hash \
                            and prev.result_hash == call.result_hash:
                        duplicate_calls += 1
                        break
            if call.delegated and call.args_hash:
                for prev in window_prev:
                    if not prev.delegated and prev.tool == call.tool \
                            and prev.args_hash == call.args_hash:
                        delegation_duplicates += 1
                        break
        streak_tool: tuple[str | None, str | None] | None = None
        streak = 0
        for call in state.calls:
            key = (call.tool, call.args_hash)
            if call.status == "error":
                if key == streak_tool:
                    streak += 1
                else:
                    streak_tool, streak = key, 1
                if streak == 3:
                    retry_bursts += 1
            else:
                streak_tool, streak = None, 0

    early_stops = 0
    early_stop_unverified = 0
    runs_without_clock = 0
    for state in runs.values():
        if state.budget_max is not None and not state.has_elapsed:
            runs_without_clock += 1
        if state.budget_max is not None and state.budget_used is not None \
                and state.budget_used <= 0.6 * state.budget_max \
                and state.end_status in ("stopped", "completed"):
            if state.remaining_tasks is None:
                early_stop_unverified += 1
            elif state.remaining_tasks > 0:
                early_stops += 1

    duplicate_ratio = (duplicate_calls / calls_with_hash) if calls_with_hash else 0.0
    reviewer_ratio = (per_call_reviews / calls) if calls else 0.0
    has_signal = (duplicate_ratio >= 0.15 or reviewer_ratio >= 0.5
                  or early_stops >= 1 or runs_without_clock >= 1)
    if calls >= 20 and has_signal:
        strength = "strong"
    elif calls >= 1 and has_signal:
        strength = "weak"
    else:
        strength = "none"
    warnings: list[str] = []
    if events_count and (ignored / events_count) > 0.5:
        warnings.append("HA-W003")
        strength = "weak" if strength != "none" else "weak"
    trace_id = "t" + file_sha256[:20]
    metrics = {
        "events": float(events_count),
        "runs": float(len(runs)),
        "calls": float(calls),
        "duplicate_ratio": round(duplicate_ratio, 6),
        "reviewer_ratio": round(reviewer_ratio, 6),
        "early_stops": float(early_stops),
        "runs_without_clock": float(runs_without_clock),
        "delegation_duplicates": float(delegation_duplicates),
        "retry_bursts": float(retry_bursts),
    }
    return TraceSummary(
        trace_id=trace_id, file_name=file_name, file_sha256=file_sha256,
        format=fmt, window=window, events=events_count, runs=len(runs),
        calls=calls, calls_with_hash=calls_with_hash,
        duplicate_calls=duplicate_calls,
        duplicate_ratio=round(duplicate_ratio, 6),
        reviews=reviews, per_call_reviews=per_call_reviews,
        reviewer_ratio=round(reviewer_ratio, 6),
        early_stops=early_stops, early_stop_unverified=early_stop_unverified,
        runs_without_clock=runs_without_clock,
        delegation_duplicates=delegation_duplicates,
        retry_bursts=retry_bursts, ignored_events=ignored,
        strength=strength, metrics=metrics, warnings=tuple(sorted(set(warnings))))


def format_summary(summary: TraceSummary, fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps(summary.to_dict(), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    lines = [
        f"hobble-audit evidence · {summary.format} · window={summary.window}",
        f"  events {summary.events} / runs {summary.runs} / "
        f"calls {summary.calls} (hash {summary.calls_with_hash})",
        f"  duplicate calls {summary.duplicate_calls} "
        f"({summary.duplicate_ratio * 100:.1f}%)",
        f"  reviews {summary.reviews} / per-call {summary.per_call_reviews} "
        f"({summary.reviewer_ratio * 100:.1f}%)",
        f"  early stops {summary.early_stops} / unverified "
        f"{summary.early_stop_unverified}",
        f"  runs without clock {summary.runs_without_clock}",
        f"  delegation duplicates {summary.delegation_duplicates} / "
        f"retry bursts {summary.retry_bursts}",
        f"  strength: {summary.strength}",
    ]
    return "\n".join(lines)
