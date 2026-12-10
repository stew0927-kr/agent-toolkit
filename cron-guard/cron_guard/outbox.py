"""트랜잭셔널 아웃박스 발송.

원장에 적재된 경고를 HTTP webhook으로 보낸다. 발송 실패는 백오프 재시도,
``max_attempts``를 넘으면 ``dead``. ``--dry-run``은 상태를 바꾸지 않는다.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from . import __version__
from .errors import ConfigError
from .ledger import Ledger
from .timeutil import iso, utcnow


@dataclass
class SendResult:
    ok: bool
    status_code: Optional[int] = None
    error: Optional[str] = None
    body: str = ""
    #: 4xx(단, 408/429 제외)는 같은 요청을 다시 보내도 결과가 같다 — 재시도 대기줄에
    #: 넣으면 설정 오류가 최대 max_attempts번·최대 1시간 동안 숨는다.
    permanent: bool = False


@dataclass
class FlushResult:
    dry_run: bool
    due: int = 0
    sent: int = 0
    failed: int = 0
    dead: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "due": self.due,
            "sent": self.sent,
            "failed": self.failed,
            "dead": self.dead,
            "items": self.items,
        }


class HttpSender:
    """stdin 없이 표준 라이브러리만으로 JSON POST를 보낸다."""

    def __init__(self, url: str, *, timeout_sec: float = 10) -> None:
        if not url.lower().startswith(("http://", "https://")):
            raise ConfigError(f"webhook URL은 http(s)여야 합니다: {url!r}")
        self.url = url
        self.timeout_sec = timeout_sec

    def send(self, envelope: dict[str, Any]) -> SendResult:
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": f"cron-guard/{__version__}",
                "X-Cron-Guard-Event": str(envelope.get("topic", "")),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
                status = int(getattr(response, "status", 200))
                text = response.read(2048).decode("utf-8", errors="replace")
                return SendResult(True, status, None, text)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(512).decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - 응답 본문은 best-effort
                detail = ""
            permanent = 400 <= int(exc.code) < 500 and exc.code not in (408, 429)
            return SendResult(
                False,
                exc.code,
                f"HTTP {exc.code}: {exc.reason} {detail}".strip(),
                permanent=permanent,
            )
        except urllib.error.URLError as exc:
            return SendResult(False, None, f"URLError: {exc.reason}")
        except (TimeoutError, OSError) as exc:
            return SendResult(False, None, f"{type(exc).__name__}: {exc}")


def _envelope(row: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        payload = {"raw": row["payload"]}
    return {
        "topic": row["topic"],
        "id": row["id"],
        "created_at": row["created_at"],
        "attempt": row["attempts"],
        "payload": payload,
    }


def due_items(
    ledger: Ledger, *, now: Optional[str] = None, limit: int = 20
) -> list[dict[str, Any]]:
    """발송 대기(또는 재시도 시각이 된) 항목. 상태는 바꾸지 않는다."""
    stamp = now or iso(utcnow())
    return ledger.list_due_outbox(now=stamp, limit=int(limit))


def flush(
    ledger: Ledger,
    *,
    url: Optional[str] = None,
    dry_run: bool = False,
    limit: int = 20,
    now: Optional[datetime] = None,
    max_attempts: int = 8,
    base_backoff_sec: int = 30,
    max_backoff_sec: int = 3600,
    claim_ttl_sec: int = 300,
    timeout_sec: float = 10,
    sender: Optional[HttpSender] = None,
) -> FlushResult:
    """아웃박스를 발송한다. URL이 없으면 dry-run만 허용한다."""
    if limit <= 0:
        raise ConfigError("limit은 1 이상이어야 합니다")
    moment = now or utcnow()
    stamp = iso(moment)

    if dry_run:
        rows = due_items(ledger, now=stamp, limit=limit)
        result = FlushResult(dry_run=True, due=len(rows))
        result.items = [
            {
                "id": row["id"],
                "topic": row["topic"],
                "status": row["status"],
                "attempts": row["attempts"],
                "next_attempt_at": row["next_attempt_at"],
                "envelope": _envelope(row),
            }
            for row in rows
        ]
        return result

    if url is None and sender is None:
        raise ConfigError(
            "webhook URL이 없습니다. --url 또는 설정의 outbox.webhook_url을 주세요 "
            "(발송 없이 보려면 --dry-run)"
        )
    sender = sender or HttpSender(url or "", timeout_sec=timeout_sec)

    claimed = ledger.claim_outbox(limit=limit, now=stamp, claim_ttl_sec=claim_ttl_sec)
    result = FlushResult(dry_run=False, due=len(claimed))
    for row in claimed:
        envelope = _envelope(row)
        outcome = sender.send(envelope)
        if outcome.ok:
            ledger.complete_outbox(row["id"], http_status=outcome.status_code, now=stamp)
            result.sent += 1
            result.items.append(
                {"id": row["id"], "topic": row["topic"], "result": "sent", "http_status": outcome.status_code}
            )
        else:
            updated = ledger.fail_outbox(
                row["id"],
                error=outcome.error or "unknown",
                now=stamp,
                max_attempts=max_attempts,
                base_backoff_sec=base_backoff_sec,
                max_backoff_sec=max_backoff_sec,
                http_status=outcome.status_code,
                permanent=outcome.permanent,
            )
            state = updated["status"] if updated else "failed"
            if state == "dead":
                result.dead += 1
            else:
                result.failed += 1
            result.items.append(
                {
                    "id": row["id"],
                    "topic": row["topic"],
                    "result": state,
                    "error": outcome.error,
                    "attempts": updated["attempts"] if updated else row["attempts"],
                    "next_attempt_at": updated["next_attempt_at"] if updated else None,
                }
            )
    return result


def format_flush(result: FlushResult) -> str:
    if result.dry_run:
        lines = [f"[cron-guard] 아웃박스 dry-run — 발송 대상 {result.due}건 (상태 변경 없음)"]
        for item in result.items:
            envelope = item["envelope"]
            payload = envelope.get("payload", {})
            summary = payload.get("detail") or payload.get("event") or ""
            lines.append(
                f"  #{item['id']} {item['topic']} attempt {item['attempts']} "
                f"→ {summary}"
            )
        return "\n".join(lines)
    lines = [
        f"[cron-guard] 아웃박스 flush — 대상 {result.due} · 성공 {result.sent} · "
        f"재시도 {result.failed} · dead {result.dead}"
    ]
    for item in result.items:
        if item["result"] == "sent":
            lines.append(f"  #{item['id']} {item['topic']} sent ({item.get('http_status')})")
        else:
            lines.append(
                f"  #{item['id']} {item['topic']} {item['result']} — {item.get('error')} "
                f"(attempt {item.get('attempts')})"
            )
    return "\n".join(lines)
