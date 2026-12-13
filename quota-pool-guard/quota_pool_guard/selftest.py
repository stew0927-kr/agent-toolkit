"""`selftest` — S01~S12 (`docs/PLAN.md` §9.4). 임시 디렉터리, 네트워크 0."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import schema
from .clock import ManualClock
from .config import Config, load_config
from .ledger import QpgLedger
from .models import Allocation, Plan, Pool, SelftestCase, SelftestReport, WindowReading
from .params import Thresholds
from .policy import allocate, decide, ladder_for
from .report import render_markdown
from .store import Store
from .timeutil import iso_z
from .units import PPM_FULL

BASE_NOW = 1_797_217_842
DAY = 86_400


class _Ctx:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.index = 0

    def ledger(self, *, now: int = BASE_NOW) -> QpgLedger:
        self.index += 1
        folder = self.root / f"case{self.index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        cfg = self._config(folder)
        ledger = QpgLedger.open(cfg.db_path, config=cfg, clock=ManualClock(now), create=True)
        ledger.init()
        return ledger

    def _config(self, folder: Path) -> Config:
        cfg = load_config(None, environ={"HOME": str(folder)}, cwd=folder)
        return cfg.with_overrides(db_path=folder / "qpg.db")


def _fail(message: str) -> None:
    raise AssertionError(message)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _case_s01(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    store = ledger.store
    _require(len(store.table_names() & set(schema.TABLE_NAMES)) == 14, "표 14개")
    _require(len(store.view_names() & set(schema.VIEW_NAMES)) == 7, "뷰 7개")
    _require(len(store.trigger_names() & set(schema.TRIGGER_NAMES)) == 58, "트리거 58개")
    _require(store.application_id() == schema.APPLICATION_ID, "application_id")
    _require(store.user_version() == 1, "user_version")
    _require(store.journal_mode() == "wal", "journal_mode")
    ledger.close()
    return "14표·7뷰·58트리거·QPG1·wal"


def _case_s02(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    before = ledger.store.chain_tip()[0]
    result = ledger.record_snapshot(
        _snapshot_input(weekly=425_000, session=120_000, at=BASE_NOW)
    )
    _require(result.snapshot.weekly_used_ppm == 425_000, "weekly ppm")
    _require(result.snapshot.session_used_ppm == 120_000, "session ppm")
    after = ledger.store.chain_tip()[0]
    _require(after == before + 1, "chain +1")
    ledger.close()
    return "425000ppm/120000ppm·체인 +1"


def _case_s03(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    first = ledger.record_snapshot(_snapshot_input(weekly=425_000, at=BASE_NOW))
    rows_before = ledger.store.count("snapshots")
    second = ledger.record_snapshot(_snapshot_input(weekly=425_000, at=BASE_NOW))
    rows_after = ledger.store.count("snapshots")
    _require(not first.deduplicated, "첫 입력은 dedupe 아님")
    _require(second.deduplicated, "두 번째는 dedupe")
    _require(rows_before == rows_after == 1, "행 수 불변")
    ledger.close()
    return "dedupe=true·행 1"


def _case_s04(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    used = 400_000
    for day in range(5):
        ledger.record_snapshot(
            _snapshot_input(weekly=used + day * 30_000, at=BASE_NOW - (5 - day) * DAY)
        )
    summary = ledger.burn(days=14, now=BASE_NOW)
    _require(summary.points, "포인트가 있어야 한다")
    _require(summary.last24h_ppm > 0, "최근 24h 델타")
    _require(summary.projection_exhaustion_at is not None, "예측")
    ledger.close()
    return f"points={len(summary.points)} last24h={summary.last24h_ppm}ppm"


def _case_s05(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    used = 400_000
    for day in range(8):
        step = 21_000 if day < 7 else 67_000
        used += step
        ledger.record_snapshot(_snapshot_input(weekly=used, at=BASE_NOW - (8 - day) * DAY))
    anomaly = ledger.detect_anomaly(now=BASE_NOW, record=True)
    _require(anomaly is not None, "급증을 찾아야 한다")
    _require(len(anomaly.causes) == 5, "원인 후보 5개")
    _require(ledger.store.count("anomalies") == 1, "이상 1행")
    ledger.close()
    return f"spike ratio={anomaly.ratio_ppm}ppm causes=5"


def _case_s06(ctx: _Ctx) -> str:
    thresholds = Thresholds()
    rows = load_config(None, environ={"HOME": str(ctx.root)}, cwd=ctx.root).pools
    for remaining, expected_ladder in (
        (1_000_000, "normal"),
        (250_000, "guarded"),
        (120_000, "tight"),
        (40_000, "critical"),
    ):
        ladder = ladder_for(remaining, thresholds)
        _require(ladder.value == expected_ladder, f"{remaining} → {ladder.value}")
        distributable, allocations = allocate(
            weekly_remaining_ppm=remaining, ladder=ladder, pools=rows,
            thresholds=thresholds, horizon_days=7,
        )
        total = sum(allocation.budget_ppm for allocation in allocations)
        _require(total == remaining, f"합 {total} != {remaining}")
        for allocation in allocations:
            _require(allocation.floor_ppm <= allocation.budget_ppm <= allocation.cap_ppm,
                     "floor<=budget<=cap")
            if allocation.budget_ppm == 0:
                _require(allocation.floor_ppm == 0, "factor 0이면 floor 0")
    return "4사다리 합==R·불변식"


def _case_s07(ctx: _Ctx) -> str:
    """4풀 × 4사다리 판정 기대표(순수 함수)."""
    thresholds = Thresholds()
    plan = Plan(
        plan_id="a" * 32, created_at=BASE_NOW, snapshot_id="b" * 32,
        policy_version="qpg-policy/1", ladder="normal", weekly_used_ppm=100_000,
        weekly_remaining_ppm=900_000, session_used_ppm=None, burn_day_ppm=0,
        horizon_days=7, distributable_ppm=850_000,
        allocations=tuple(
            Allocation(pool.value, 100_000, 0, 100_000, index + 1, "selftest")
            for index, pool in enumerate(Pool)
        ),
        created_by="selftest",
    )
    expectations = {
        (900_000, "duet-routine"): "allow",
        (299_999, "duet-routine"): "hold",
        (149_999, "duet-brief"): "hold",
        (49_999, "cc-headless"): "hold",
        (49_999, "cc-interactive"): "allow",
        (900_000, "cc-interactive"): "allow",
    }
    for (remaining, pool_name), expected in expectations.items():
        weekly = WindowReading(
            window="weekly", used_ppm=PPM_FULL - remaining, captured_at=BASE_NOW,
            reset_at=None, snapshot_id="b" * 32, source="manual",
        )
        core = decide(
            pool=Pool.parse(pool_name), now=BASE_NOW, weekly=weekly, session=None,
            thresholds=thresholds,
            freshness=load_config(None, environ={"HOME": str(ctx.root)}, cwd=ctx.root).freshness,
            plan=plan, active_holds=(), pool_enabled=True, pool_used_ppm=0,
            est_ppm=1_000, anomaly=None,
        )
        _require(core.verdict == expected,
                 f"{remaining}/{pool_name} → {core.verdict}({core.rule})")
    _require(expectations, "표")
    return "4사다리×4풀 기대표 일치"


def _case_s08(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    ledger.record_snapshot(_snapshot_input(weekly=500_000, at=BASE_NOW))
    freeze = ledger.freeze(pool=Pool.parse("duet-routine"), reason="selftest freeze",
                           minutes=60, now=BASE_NOW)
    _require(freeze.hold.expires_at - freeze.hold.created_at == 3_600, "60분")
    decision = ledger.check(pool=Pool.parse("duet-routine"), now=BASE_NOW + 1)
    _require(decision.verdict == "hold" and decision.rule == "QPG-R07",
             f"{decision.verdict}/{decision.rule}")
    _require(decision.expires_at == freeze.hold.expires_at, "만료 시각 일치")
    ledger.close()
    return "R07 hold·만료 일치"


def _case_s09(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    ledger.record_snapshot(_snapshot_input(weekly=500_000, at=BASE_NOW))
    ledger.freeze(pool=Pool.parse("duet-routine"), reason="selftest freeze",
                  minutes=60, now=BASE_NOW)
    released = ledger.unfreeze(reason="selftest release", pool=Pool.parse("duet-routine"),
                               now=BASE_NOW + 60)
    _require(released.released, "해제 1건")
    decision = ledger.check(pool=Pool.parse("duet-routine"), now=BASE_NOW + 120)
    _require(decision.verdict != "hold" or decision.rule != "QPG-R07",
             f"{decision.verdict}/{decision.rule}")
    ledger.close()
    return f"해제 후 {decision.verdict}"


def _case_s10(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    ledger.record_snapshot(_snapshot_input(weekly=500_000, at=BASE_NOW))
    before = (
        ledger.store.count("holds"),
        ledger.store.count("freeze_effects"),
        ledger.store.chain_tip()[0],
    )
    result = ledger.freeze(pool=Pool.parse("duet-routine"), reason="selftest dry run",
                           minutes=60, now=BASE_NOW, dry_run=True)
    after = (
        ledger.store.count("holds"),
        ledger.store.count("freeze_effects"),
        ledger.store.chain_tip()[0],
    )
    _require(result.dry_run, "dry_run")
    _require(before == after, f"{before} != {after}")
    ledger.close()
    return "dry-run 행 불변"


def _case_s11(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    ledger.record_snapshot(_snapshot_input(weekly=500_000, at=BASE_NOW))
    snapshot_id = ledger.list_snapshots(limit=1)[0].snapshot_id
    con = ledger.store.raw
    blocked = 0
    attempts = (
        f"UPDATE snapshots SET weekly_used_ppm = 1 WHERE snapshot_id = '{snapshot_id}'",
        f"DELETE FROM snapshots WHERE snapshot_id = '{snapshot_id}'",
        "INSERT OR REPLACE INTO snapshots (snapshot_id, captured_at, weekly_used_ppm,"
        " session_used_ppm, weekly_reset_at, session_reset_at, promo_credit_micro,"
        " plan_limit_micro, paid_credit_micro, source, source_ref, note, origin_sha256,"
        " created_ms) VALUES ('%s', %d, 1, NULL, NULL, NULL, NULL, NULL, NULL, 'manual',"
        " NULL, NULL, '%s', %d)"
        % (snapshot_id, BASE_NOW, "f" * 64, BASE_NOW * 1000),
    )
    for statement in attempts:
        try:
            con.execute(statement)
        except sqlite3.IntegrityError:
            blocked += 1
    _require(blocked == len(attempts), f"차단 {blocked}/{len(attempts)}")
    _require(ledger.store.count("snapshots") == 1, "행 보존")
    ledger.close()
    return f"{blocked}/{len(attempts)} 차단·행 보존"


def _case_s12(ctx: _Ctx) -> str:
    ledger = ctx.ledger()
    ledger.record_snapshot(_snapshot_input(weekly=640_000, session=120_000, at=BASE_NOW))
    report = ledger.report(since="7d", now=BASE_NOW)
    text = render_markdown(report)
    for number in range(1, 10):
        _require(f"## {number}." in text, f"절 {number}")
    data = report.to_dict()
    for key in ("generated_at", "weekly", "session", "burn", "ladder", "pools", "holds",
                "anomalies", "ingestion", "chain", "warnings"):
        _require(key in data, f"키 {key}")
    _require(data["chain"]["verified"] is True, "체인 검증")
    ledger.close()
    return "절 9개·키 집합 일치"


def _snapshot_input(*, weekly: int | None = None, session: int | None = None,
                    at: int = BASE_NOW) -> Any:
    from .models import SnapshotInput

    return SnapshotInput(captured_at=at, weekly_used_ppm=weekly, session_used_ppm=session)


CASES: tuple[tuple[str, str, Callable[[_Ctx], str]], ...] = (
    ("S01", "init → 표·뷰·트리거·PRAGMA", _case_s01),
    ("S02", "snapshot --weekly --session", _case_s02),
    ("S03", "같은 스냅샷 재입력(dedupe)", _case_s03),
    ("S04", "5일 스냅샷 → burn", _case_s04),
    ("S05", "급증 픽스처 → detect_anomaly", _case_s05),
    ("S06", "plan 4사다리 배분", _case_s06),
    ("S07", "check 4풀 × 4사다리", _case_s07),
    ("S08", "freeze → check R07", _case_s08),
    ("S09", "unfreeze → check 복귀", _case_s09),
    ("S10", "freeze --dry-run", _case_s10),
    ("S11", "append-only 프로브", _case_s11),
    ("S12", "report md/json", _case_s12),
)


def run(*, keep: bool = False) -> SelftestReport:
    root = Path(tempfile.mkdtemp(prefix="qpg-selftest-"))
    ctx = _Ctx(root)
    cases: list[SelftestCase] = []
    try:
        for case_id, name, func in CASES:
            started = time.perf_counter()
            try:
                detail = func(ctx)
                status = "pass"
            except Exception as exc:  # selftest는 실패를 모아 보고한다
                status = "fail"
                detail = f"{type(exc).__name__}: {exc}"[:200]
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            cases.append(
                SelftestCase(case_id=case_id, name=name, status=status, ms=elapsed_ms, detail=detail)
            )
    finally:
        if not keep:
            shutil.rmtree(root, ignore_errors=True)
    passed = sum(1 for case in cases if case.status == "pass")
    failed = sum(1 for case in cases if case.status == "fail")
    skipped = sum(1 for case in cases if case.status == "skip")
    return SelftestReport(
        cases=tuple(cases), passed=passed, failed=failed, skipped=skipped,
        root=str(root) if keep else "",
    )
