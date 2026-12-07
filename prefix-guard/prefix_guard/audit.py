"""감사 로그 (§10) — append-only JSONL 4종 레코드. 원문을 담지 않는다."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .canon import canon
from .errors import StoreError

RECORD_TYPES = ("run", "request", "session", "run_end")
FORBIDDEN_KEYS = ("system", "messages", "content", "snippet")

ARGS_KEYS: tuple[str, ...] = (
    "session", "from", "to", "on_invalid", "min_tokens", "min_tokens_model", "ttl",
    "chars_per_token", "assume_tz", "usage_format", "prices", "prices_sha256",
    "include_snippets", "repair_order", "allow_empty", "strict_schema", "allow_large",
    "normalize_nfc", "collect_verdicts", "verify_every", "max_line_bytes", "max_tools",
    "max_messages", "max_sessions", "max_session_bytes", "max_skip", "disable", "enable",
    "severity", "max_findings_per_rule", "min_severity", "rules_file", "rules_file_sha256",
    "fail_on", "max_loss_usd", "min_hit_rate",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hex16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def args_fingerprint(args: Mapping[str, Any], *, tool_version: str,
                     render_version: str, prices_sha256: str | None,
                     rules_file_sha256: str | None) -> str:
    """유효 설정 **전체** + 버전 + 파일 해시의 지문(감사 M11).

    `rules_file`은 경로 문자열을 지문에 넣지 않는다 — 같은 내용·다른 경로가 같은
    `run_id`를 받아야 중복 집계가 정확하다(감사 A-10, W15).
    """
    stable = {k: v for k, v in dict(args).items() if k != "rules_file"}
    payload = {"args": stable, "tool_version": tool_version,
               "render_version": render_version,
               "prices_sha256": prices_sha256,
               "rules_file_sha256": rules_file_sha256}
    return hex16(canon(payload))


def run_id(input_sha256: str, args_fp: str) -> str:
    return hex16(input_sha256 + "\n" + canon(args_fp))


def _dumps(record: Mapping[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def _open_append(path: str | os.PathLike[str]):
    """append 전용으로 연다. 심링크는 플랫폼이 지원하면 열지 않는다(감사 A-11)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o666)
    return os.fdopen(fd, "a", encoding="utf-8", newline="\n")


def _assert_clean(record: Mapping[str, Any]) -> None:
    for key in FORBIDDEN_KEYS:
        if key in record:
            raise StoreError("감사 레코드에 원문 키가 있습니다: %s" % key, code="PG-S002")


class AuditWriter:
    """한 번에 한 프로세스가 한 파일에 쓴다(작성자 1명 계약)."""

    def __init__(self, path: str | os.PathLike[str], header: Mapping[str, Any], *,
                 clock=utcnow) -> None:
        self.path = Path(path)
        self.header = dict(header)
        self.clock = clock
        self.run_id = str(self.header.get("run_id", ""))
        self.fh = None
        self.finished = False
        self.records = 0
        self.skipped = 0
        self.invalid_usage = 0
        self.findings_suppressed = 0

    # ---- 수명

    def __enter__(self) -> "AuditWriter":
        parent = self.path.parent
        if str(parent) and not parent.exists():
            raise StoreError("감사 로그의 부모 디렉터리가 없습니다: %s" % parent,
                             code="PG-S001")
        try:
            self.fh = _open_append(self.path)
        except OSError as exc:
            raise StoreError("감사 로그를 열 수 없습니다: %s (%s)" % (self.path, exc),
                             code="PG-S002")
        self._write(self.header)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if not self.finished:
                status = "aborted" if exc_type is not None else "ok"
                reason = getattr(exc, "code", None) if exc is not None else None
                exit_code = getattr(exc, "exit_code", 1) if exc is not None else 0
                totals = {"sessions": 0, "breaks": 0, "lost": 0,
                          "lost_nano": None, "saved_nano": None,
                          "never_formed": 0, "never_formed_nano": None}
                self.finish(status=status, totals=totals, exit_code=exit_code,
                            error=reason)
        finally:
            if self.fh is not None:
                self.fh.close()
                self.fh = None

    # ---- 쓰기

    def _write(self, record: Mapping[str, Any]) -> None:
        _assert_clean(record)
        if self.fh is None:
            raise StoreError("감사 로그가 열려 있지 않습니다", code="PG-S002")
        try:
            self.fh.write(_dumps(record) + "\n")
            self.fh.flush()
        except OSError as exc:
            raise StoreError("감사 로그 쓰기 실패: %s" % exc, code="PG-S002")

    def write_request(self, record: Mapping[str, Any]) -> None:
        payload = {"type": "request", "v": 1, "run_id": self.run_id}
        payload.update(record)
        self._write(payload)
        self.records += 1

    def write_session(self, record: Mapping[str, Any]) -> None:
        payload = {"type": "session", "v": 1, "run_id": self.run_id}
        payload.update(record)
        self._write(payload)

    def finish(self, *, status: str, totals: Mapping[str, Any], exit_code: int,
               error: str | None = None) -> None:
        record = {"type": "run_end", "v": 1, "run_id": self.run_id,
                  "finished_at": iso_z(self.clock()), "status": status,
                  "records": self.records, "skipped": self.skipped,
                  "invalid_usage": self.invalid_usage,
                  "findings_suppressed": self.findings_suppressed,
                  "totals": dict(totals), "exit_code": int(exit_code)}
        if error:
            record["error"] = error
        self._write(record)
        self.finished = True


class AuditReader:
    """감사 로그를 읽는다. 손상 줄은 기본 중단(PG-S004)."""

    def __init__(self, *, skip_corrupt: bool = False, max_skip: int = 10) -> None:
        self.skip_corrupt = skip_corrupt
        self.max_skip = max_skip
        self.skipped = 0

    def iter_records(self, path: str | os.PathLike[str]) -> Iterator[dict[str, Any]]:
        try:
            fh = open(path, "r", encoding="utf-8", newline="")
        except OSError as exc:
            raise StoreError("감사 로그를 읽을 수 없습니다: %s (%s)" % (path, exc),
                             code="PG-S001")
        with fh:
            for line_no, line in enumerate(fh, start=1):
                text = line.rstrip("\n").rstrip("\r")
                if not text.strip():
                    continue
                try:
                    record = json.loads(text)
                except json.JSONDecodeError as exc:
                    if self.skip_corrupt:
                        self.skipped += 1
                        if self.skipped > self.max_skip:
                            raise StoreError("감사 로그 손상 줄이 --max-skip을 넘었습니다",
                                             code="PG-S004")
                        continue
                    raise StoreError("감사 로그 %s:%d 손상: %s" % (path, line_no, exc.msg),
                                     code="PG-S004")
                if not isinstance(record, dict):
                    raise StoreError("감사 레코드가 객체가 아닙니다: %s:%d" % (path, line_no),
                                     code="PG-S004")
                yield record

    def read_runs(self, paths: Iterable[str | os.PathLike[str]]) -> list["RunBundle"]:
        """런 단위로 묶는다(같은 `run_id`도 **런마다** 별개다). `run_end`가 없으면 incomplete."""
        bundles: list[RunBundle] = []
        for path in paths:
            current: RunBundle | None = None
            for record in self.iter_records(path):
                kind = record.get("type")
                rid = str(record.get("run_id", ""))
                if kind == "run":
                    current = RunBundle(run_id=rid, run=record, source=str(path))
                    bundles.append(current)
                    continue
                target = None
                if current is not None and current.run_id == rid:
                    target = current
                else:
                    for bundle in reversed(bundles):
                        if bundle.run_id == rid and bundle.end is None:
                            target = bundle
                            break
                if target is None:
                    target = RunBundle(run_id=rid, run=None, source=str(path))
                    bundles.append(target)
                current = target
                if kind == "request":
                    target.requests.append(record)
                elif kind == "session":
                    target.sessions.append(record)
                elif kind == "run_end":
                    target.end = record
        return bundles


class RunBundle:
    def __init__(self, run_id: str, run: Mapping[str, Any] | None, source: str,
                 end: Mapping[str, Any] | None = None) -> None:
        self.run_id = run_id
        self.run = dict(run) if run else None
        self.source = source
        self.end = dict(end) if end else None
        self.requests: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []

    @property
    def incomplete(self) -> bool:
        return self.end is None

    @property
    def finished_at(self) -> str:
        if self.end and self.end.get("finished_at"):
            return str(self.end["finished_at"])
        if self.run and self.run.get("started_at"):
            return str(self.run["started_at"])
        return ""
