"""멀티프로세스 워커 — 모듈 최상위 함수만(`subprocess`로 부른다, §14.0)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quota_pool_guard.clock import ManualClock  # noqa: E402
from quota_pool_guard.config import load_config  # noqa: E402
from quota_pool_guard.jsonio import sha256_hex  # noqa: E402
from quota_pool_guard.ledger import QpgLedger  # noqa: E402
from quota_pool_guard.models import Pool, SnapshotInput  # noqa: E402


def _ledger(db: str, now: int) -> QpgLedger:
    folder = Path(db).resolve().parent
    cfg = load_config(None, environ={"HOME": str(folder)}, cwd=folder)
    cfg = replace(cfg, db_path=Path(db))
    return QpgLedger.open(Path(db), config=cfg, clock=ManualClock(now))


def snapshot(db: str, now: int, weekly: int) -> str:
    ledger = _ledger(db, now)
    try:
        result = ledger.record_snapshot(
            SnapshotInput(captured_at=now, weekly_used_ppm=weekly, source="manual")
        )
        return json.dumps({"deduplicated": result.deduplicated,
                           "snapshot_id": result.snapshot.snapshot_id})
    finally:
        ledger.close()


def freeze(db: str, now: int, pool: str, minutes: int = 60) -> str:
    ledger = _ledger(db, now)
    try:
        result = ledger.freeze(pool=Pool.parse(pool), reason="worker freeze reason",
                               minutes=minutes, now=now)
        return json.dumps({"hold_id": result.hold.hold_id, "created": result.created,
                           "warnings": list(result.warnings)})
    finally:
        ledger.close()


def check(db: str, now: int, pool: str) -> str:
    ledger = _ledger(db, now)
    try:
        decision = ledger.check(pool=Pool.parse(pool), now=now)
        return json.dumps({"decision_id": decision.decision_id, "verdict": decision.verdict,
                           "rule": decision.rule})
    finally:
        ledger.close()


def plan(db: str, now: int) -> str:
    ledger = _ledger(db, now)
    try:
        result = ledger.plan(now=now)
        return json.dumps({"plan_id": result.plan_id})
    finally:
        ledger.close()


def append(db: str, now: int, count: int) -> str:
    ledger = _ledger(db, now)
    try:
        for index in range(int(count)):
            ledger.store.append_chain("repair", f"w{index}", sha256_hex(f"w{index}"), now)
        return json.dumps({"appended": int(count)})
    finally:
        ledger.close()


def ingest(db: str, now: int, path: str) -> str:
    ledger = _ledger(db, now)
    try:
        result = ledger.ingest("headless", path=path)
        return json.dumps({"added": result.events_added,
                           "duplicate": result.events_skipped_duplicate})
    finally:
        ledger.close()


def doctor(db: str, now: int) -> str:
    ledger = _ledger(db, now)
    try:
        report = ledger.doctor(now=now)
        return json.dumps({"fail": report.fail, "warn": report.warn, "ok": report.ok})
    finally:
        ledger.close()


def main(argv: list[str]) -> int:
    action = argv[0]
    db = argv[1]
    now = int(argv[2])
    rest = argv[3:]
    handlers = {
        "snapshot": lambda: snapshot(db, now, int(rest[0])),
        "freeze": lambda: freeze(db, now, rest[0]),
        "check": lambda: check(db, now, rest[0]),
        "plan": lambda: plan(db, now),
        "append": lambda: append(db, now, int(rest[0])),
        "ingest": lambda: ingest(db, now, rest[0]),
        "doctor": lambda: doctor(db, now),
    }
    print(handlers[action]())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
