"""CLI — argparse 10개 명령 + `--version` + 봉투 (`docs/PLAN.md` §10)."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from . import doctor as doctor_module
from . import report as report_module
from . import selftest as selftest_module
from .clock import Clock, SystemClock
from .config import Config, load_config, resolve_actor, resolve_db_path
from .errors import (
    ConfigError,
    ExitCode,
    QpgError,
    StoreError,
    UsageError,
    exit_for,
)
from .ingest import seal, source_name
from .jsonio import (
    dumps_pretty,
    emit_envelope,
    ensure_utf8_stdio,
    envelope,
    normalize_warnings,
    one_line,
    redact,
    sanitize,
    write_line,
)
from .ledger import QpgLedger
from .models import Pool, SnapshotInput
from .store import Store
from .timeutil import human_age, iso_parse, iso_z
from .units import (
    format_pct,
    format_usd_micro,
    parse_pct,
    parse_ppm,
    parse_usd_micro,
)

VERSION = "0.1.0"
PROG = "quota-pool-guard"

Handler = Callable[["_Context", argparse.Namespace], tuple[Any, int]]


class _Deadline:
    """긴 루프의 소프트 데드라인 — `time.monotonic`은 여기서만 쓴다(§2.4)."""

    def __init__(self, seconds: float | None) -> None:
        self.limit = None if seconds is None else float(seconds)
        self.started = time.monotonic() if self.limit is not None else None

    def check(self, stage: str = "") -> None:
        if self.limit is None or self.started is None:
            return
        if time.monotonic() - self.started >= self.limit:
            raise QpgError(code="QPG-E705", detail=stage or f"{self.limit}초")


class _Parser(argparse.ArgumentParser):
    """argparse의 `exit 2`를 우리 `QPG-E101`(exit 1)로 바꾼다(§10.5)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        code = "QPG-E102" if "invalid choice" in message and "command" in message else "QPG-E101"
        raise UsageError(code=code, detail=message)


class _Context:
    def __init__(self, args: argparse.Namespace, config: Config, actor: str, db_path: Path,
                 deadline: _Deadline, json_mode: bool, clock: Clock) -> None:
        self.args = args
        self.config = config
        self.actor = actor
        self.db_path = db_path
        self.deadline = deadline
        self.json_mode = json_mode
        self.clock = clock

    def ledger(self, *, create: bool = False, read_only: bool = False) -> QpgLedger:
        config = self.config if self.config.actor == self.actor else self.config.with_overrides(
            actor=self.actor
        )
        return QpgLedger.open(
            self.db_path, config=config, clock=self.clock, create=create, read_only=read_only
        )

    @property
    def now(self) -> int:
        return int(self.clock.now())


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, description="5시간·주간 한도를 4개 풀로 나눠 쓰는 판정기")
    parser.add_argument("--config", help="설정 파일 경로")
    parser.add_argument("--db", help="원장 경로")
    parser.add_argument("--json", action="store_true", help="stdout에 봉투 1개만")
    parser.add_argument("--verbose", action="store_true", help="예외 시 traceback")
    parser.add_argument("--actor", help="감사 기록자")
    parser.add_argument("--deadline", type=float, default=None, help="긴 루프 소프트 데드라인(초)")
    parser.add_argument("--version", action="store_true", help="버전 출력 후 종료")
    sub = parser.add_subparsers(dest="command")

    init_parser = sub.add_parser("init", help="원장 생성/확인")
    _add_json(init_parser)

    snapshot = sub.add_parser("snapshot", help="측정값 기록·수집·목록")
    snapshot.add_argument("--weekly", help="주간 사용 %% (예: 42.5)")
    snapshot.add_argument("--weekly-ppm", type=int, help="주간 사용 ppm")
    snapshot.add_argument("--session", help="세션(5h) 사용 %%")
    snapshot.add_argument("--session-ppm", type=int, help="세션(5h) 사용 ppm")
    snapshot.add_argument("--weekly-reset", help="주간 리셋 ISO8601")
    snapshot.add_argument("--session-reset", help="세션 리셋 ISO8601")
    snapshot.add_argument("--promo-credit-usd", help="프로모션 크레딧 USD")
    snapshot.add_argument("--plan-limit-usd", help="플랜 한도 USD")
    snapshot.add_argument("--paid-credit-usd", help="유료 크레딧 USD")
    snapshot.add_argument("--at", help="측정 시각 ISO8601/epoch")
    snapshot.add_argument("--source", default="manual", help="manual|import")
    snapshot.add_argument("--note", help="한 줄 메모(≤200자)")
    snapshot.add_argument("--ingest", help="budgetctl|headless|prefix-guard|cron-guard")
    snapshot.add_argument("--path", help="수집 입력 경로")
    snapshot.add_argument("--pool", help="수집 이벤트의 풀 강제")
    snapshot.add_argument("--limit", type=int, help="행 수 상한")
    snapshot.add_argument("--dry-run", action="store_true", help="쓰지 않고 세기만")
    snapshot.add_argument("--list", action="store_true", help="최근 스냅샷 목록")
    _add_json(snapshot)

    burn = sub.add_parser("burn", help="소모율·예측")
    burn.add_argument("--days", type=int, default=14, help="창(일)")
    burn.add_argument("--format", default="md", help="md|json")
    burn.add_argument("--out", help="파일로 쓰기")
    _add_json(burn)

    plan = sub.add_parser("plan", help="풀 배분 계획")
    plan.add_argument("--horizon-days", type=int, default=7, help="1..14")
    plan.add_argument("--dry-run", action="store_true", help="쓰지 않음")
    _add_json(plan)

    check = sub.add_parser("check", help="호출 전 판정")
    check.add_argument("--pool", required=True, help="cc-interactive|cc-headless|duet-brief|duet-routine")
    check.add_argument("--est-ppm", type=int, help="예상 소모 ppm")
    check.add_argument("--est-pct", help="예상 소모 %%")
    check.add_argument("--no-write", action="store_true", help="결정을 저장하지 않음")
    check.add_argument("--allow-stale", action="store_true", help="오래된 스냅샷 허용")
    check.add_argument("--explain", action="store_true", help="모든 계산 단계")
    _add_json(check)

    freeze = sub.add_parser("freeze", help="시한부 동결")
    freeze.add_argument("--pool", required=True)
    freeze.add_argument("--minutes", type=int)
    freeze.add_argument("--until")
    freeze.add_argument("--reason", required=True)
    freeze.add_argument("--with-breaker")
    freeze.add_argument("--dry-run", action="store_true")
    _add_json(freeze)

    unfreeze = sub.add_parser("unfreeze", help="동결 해제")
    unfreeze.add_argument("--pool")
    unfreeze.add_argument("--hold")
    unfreeze.add_argument("--all", action="store_true", dest="all_holds")
    unfreeze.add_argument("--reason", required=True)
    unfreeze.add_argument("--dry-run", action="store_true")
    _add_json(unfreeze)

    report = sub.add_parser("report", help="리포트")
    report.add_argument("--since", default="7d", help="7d|24h|ISO")
    report.add_argument("--format", default="md", help="md|json")
    report.add_argument("--out", help="파일로 쓰기")
    report.add_argument("--record", action="store_true", help="이상을 기록")
    _add_json(report)

    doctor = sub.add_parser("doctor", help="자기 점검 D01~D22")
    _add_json(doctor)

    selftest = sub.add_parser("selftest", help="자기 검증 S01~S12")
    selftest.add_argument("--keep", action="store_true", help="임시 디렉터리 유지")
    _add_json(selftest)

    return parser


def _add_json(parser: argparse.ArgumentParser) -> None:
    """전역 옵션을 하위 명령에서도 받는다(순서 무관, `default=SUPPRESS`)."""
    parser.add_argument("--config", default=argparse.SUPPRESS, help="설정 파일 경로")
    parser.add_argument("--db", default=argparse.SUPPRESS, help="원장 경로")
    parser.add_argument("--actor", default=argparse.SUPPRESS, help="감사 기록자")
    parser.add_argument("--deadline", type=float, default=argparse.SUPPRESS,
                        help="긴 루프 소프트 데드라인(초)")
    parser.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="봉투 출력")


# --- 공통 도우미 ------------------------------------------------------


def _need(args: argparse.Namespace, name: str) -> Any:
    value = getattr(args, name, None)
    if value is None:
        raise UsageError(code="QPG-E103", detail=f"--{name.replace('_', '-')}")
    return value


def _pct_or_ppm(pct_value: Any, ppm_value: Any, *, field: str) -> int | None:
    if pct_value is not None and ppm_value is not None:
        raise UsageError(code="QPG-E112", detail=f"--{field} + --{field}-ppm")
    if pct_value is not None:
        return parse_pct(pct_value, field=f"--{field}")
    if ppm_value is not None:
        return parse_ppm(int(ppm_value), field=f"--{field}-ppm")
    return None


def _parse_iso(value: str | None, config: Config, *, field: str = "time") -> int | None:
    if value is None:
        return None
    return iso_parse(value, config.tz, field=field)


def _guard_out_path(out: str | None, *, config: Config, db_path: Path,
                    forbidden: Sequence[Path | str] = ()) -> Path | None:
    """`--out`이 원장·수집 입력을 덮지 않는지, 허용 루트 안인지(§10.3·§12.4)."""
    if out is None:
        return None
    target = Path(out).expanduser()
    resolved = Path(os.path.realpath(target if target.is_absolute() else Path.cwd() / target))
    resolved_inputs = {Path(os.path.realpath(path)) for path in forbidden}
    protected = resolved_inputs | {Path(os.path.realpath(db_path))}
    if config.config_path is not None:
        protected.add(Path(os.path.realpath(config.config_path)))
    if resolved in protected:
        raise UsageError(code="QPG-E105", detail=f"--out {out} (입력·원장 경로)")
    roots = [Path(os.path.realpath(Path.cwd())), Path(os.path.realpath(db_path)).parent]
    if config.config_path is not None:
        roots.append(Path(os.path.realpath(config.config_path)).parent)
    if not any(root == resolved.parent or root in resolved.parents for root in roots):
        raise UsageError(code="QPG-E212", detail=str(resolved))
    return resolved


def _write_out(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sanitize(text), encoding="utf-8", newline="\n")


# --- 명령 구현 --------------------------------------------------------


def _cmd_init(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    with ctx.ledger(create=True) as ledger:
        result = ledger.init()
    if ctx.json_mode:
        return result.to_dict(), 0
    state = "생성" if result.created else "확인"
    write_line(
        f"init {state}: {result.db} · 표 {result.tables} · 뷰 {result.views} · "
        f"트리거 {result.triggers} · chain #{result.chain_seq}"
    )
    return result.to_dict(), 0


def _cmd_snapshot(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    manual_present = any(
        getattr(args, name, None) is not None
        for name in ("weekly", "weekly_ppm", "session", "session_ppm")
    )
    if args.list and (args.ingest or manual_present):
        raise UsageError(code="QPG-E116")
    if args.list:
        return _snapshot_list(ctx, args)
    if args.ingest and manual_present:
        raise UsageError(code="QPG-E114")
    if args.ingest:
        return _snapshot_ingest(ctx, args)
    if not manual_present:
        raise UsageError(code="QPG-E113")

    weekly = _pct_or_ppm(args.weekly, args.weekly_ppm, field="weekly")
    session = _pct_or_ppm(args.session, args.session_ppm, field="session")
    captured_at = _parse_iso(args.at, ctx.config) or ctx.now
    if args.source not in ("manual", "import"):
        raise UsageError(code="QPG-E105", detail=f"--source {args.source}")
    inp = SnapshotInput(
        captured_at=captured_at,
        weekly_used_ppm=weekly,
        session_used_ppm=session,
        weekly_reset_at=_parse_iso(args.weekly_reset, ctx.config),
        session_reset_at=_parse_iso(args.session_reset, ctx.config),
        promo_credit_micro=None if args.promo_credit_usd is None
        else parse_usd_micro(args.promo_credit_usd, field="--promo-credit-usd"),
        plan_limit_micro=None if args.plan_limit_usd is None
        else parse_usd_micro(args.plan_limit_usd, field="--plan-limit-usd"),
        paid_credit_micro=None if args.paid_credit_usd is None
        else parse_usd_micro(args.paid_credit_usd, field="--paid-credit-usd"),
        source=args.source,
        note=args.note,
    )
    with ctx.ledger() as ledger:
        result = ledger.record_snapshot(inp)
    data = result.to_dict()
    if ctx.json_mode:
        return data, 0
    snapshot = result.snapshot
    weekly_text = "-" if snapshot.weekly_used_ppm is None else format_pct(snapshot.weekly_used_ppm)
    session_text = "-" if snapshot.session_used_ppm is None else format_pct(snapshot.session_used_ppm)
    suffix = " (dedupe)" if result.deduplicated else ""
    write_line(
        f"snapshot {snapshot.snapshot_id[:8]}… 주간 {weekly_text} / 세션 {session_text} "
        f"({iso_z(snapshot.captured_at)}){suffix}"
        + ("" if result.chain_seq is None else f" · chain #{result.chain_seq}")
    )
    for warning in result.warnings:
        write_line(f"  ! {warning}", sys.stderr)
    return data, 0


def _snapshot_list(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    limit = 20 if args.limit is None else int(args.limit)
    if limit < 1:
        raise UsageError(code="QPG-E106", detail="--limit")
    with ctx.ledger(read_only=True) as ledger:
        snapshots = ledger.list_snapshots(limit=limit)
    data = {"snapshots": [snapshot.to_dict() for snapshot in snapshots], "count": len(snapshots)}
    if ctx.json_mode:
        return data, 0
    if not snapshots:
        write_line("스냅샷 없음")
    for snapshot in snapshots:
        weekly = "-" if snapshot.weekly_used_ppm is None else format_pct(snapshot.weekly_used_ppm)
        session = "-" if snapshot.session_used_ppm is None else format_pct(snapshot.session_used_ppm)
        write_line(
            f"{iso_z(snapshot.captured_at)}  {snapshot.snapshot_id[:8]}…  "
            f"주간 {weekly} / 세션 {session}  {snapshot.source}"
        )
    return data, 0


def _snapshot_ingest(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    name = source_name(args.ingest)
    if name not in ("budgetctl", "headless", "prefix_guard", "cron_guard"):
        raise UsageError(code="QPG-E115", detail=args.ingest)
    ctx.deadline.check("ingest")
    pool = Pool.parse(args.pool) if args.pool else None
    with ctx.ledger() as ledger:
        result = ledger.ingest(
            name, path=args.path, limit=args.limit, dry_run=bool(args.dry_run), pool=pool
        )
    data = result.to_dict()
    if ctx.json_mode:
        return data, 0
    counts = result.counts
    write_line(
        f"ingest {counts.source}: {counts.lines_seen}줄 / 수락 {counts.accepted} / "
        f"중복 {result.events_skipped_duplicate} / 건너뜀 {counts.skipped}"
        + (" (dry-run)" if result.dry_run else "")
    )
    for warning in result.warnings:
        write_line(f"  ! {warning}", sys.stderr)
    return data, 0


def _cmd_burn(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    if args.format not in ("md", "json"):
        raise UsageError(code="QPG-E109", detail=f"--format {args.format}")
    days = int(args.days)
    if days < 1 or days > 60:
        raise UsageError(code="QPG-E106", detail=f"--days {days}")
    ctx.deadline.check("burn")
    with ctx.ledger() as ledger:
        summary = ledger.burn(days=days)
    data = {"burn": summary.to_dict(), "spikes": [], "warnings": list(summary.warnings)}
    out_path = _guard_out_path(args.out, config=ctx.config, db_path=ctx.db_path)
    if out_path is not None:
        text = (
            dumps_pretty(data) if args.format == "json"
            else _render_burn_text(summary)
        )
        _write_out(out_path, text)
        if not ctx.json_mode:
            write_line(str(out_path))
            return data, 0
    if ctx.json_mode:
        return data, 0
    if args.format == "json":
        write_line(dumps_pretty(data))
    else:
        for line in _render_burn_text(summary).splitlines():
            write_line(line)
    return data, 0


def _render_burn_text(summary: Any) -> str:
    lines = [
        f"창 {summary.window} · {summary.days}일",
        f"최근 24h {format_pct(summary.last24h_ppm)} · 최근 완결일 {format_pct(summary.last_day_ppm)}",
    ]
    if summary.baseline_ppm is None:
        lines.append("기저 없음(데이터 부족, QPG-W005)")
    else:
        lines.append(
            f"기저 {format_pct(summary.baseline_ppm)} ({summary.baseline_days}일, "
            f"{summary.baseline_ppm}ppm)"
        )
    if summary.projection_exhaustion_at is None:
        lines.append("예측 없음(소모 0)")
    else:
        days = (summary.projection_days_x1000 or 0) / 1000
        lines.append(f"예측 {days:.2f}일 뒤 소진 ({iso_z(summary.projection_exhaustion_at)})")
    lines.append(f"잔여 {format_pct(summary.remaining_ppm)} · 리셋 {summary.resets}회")
    for point in summary.points:
        lines.append(
            f"  {point.day}  {format_pct(point.delta_ppm)}  (샘플 {point.samples}, "
            f"{human_age(point.span_sec)}, 리셋 {point.resets})"
        )
    return "\n".join(lines)


def _cmd_plan(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    horizon = int(args.horizon_days)
    with ctx.ledger() as ledger:
        plan = ledger.plan(horizon_days=horizon, dry_run=bool(args.dry_run))
    data = {"plan": plan.to_dict(), "dry_run": bool(args.dry_run)}
    if ctx.json_mode:
        return data, 0
    write_line(
        f"plan {plan.plan_id[:8]}… 사다리 {plan.ladder} · 잔여 {format_pct(plan.weekly_remaining_ppm or 0)}"
        + (" (dry-run)" if args.dry_run else "")
    )
    for allocation in plan.allocations:
        write_line(
            f"  {allocation.pool:<15} 예산 {format_pct(allocation.budget_ppm):>8}  "
            f"바닥 {allocation.floor_ppm}  천장 {allocation.cap_ppm}  {allocation.rationale}"
        )
    return data, 0


def _cmd_check(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    pool = Pool.parse(args.pool)
    if args.est_ppm is not None and args.est_pct is not None:
        raise UsageError(code="QPG-E112")
    est: int | None = None
    if args.est_ppm is not None:
        est = int(args.est_ppm)
        if est < 0 or est > 100_000:
            raise UsageError(code="QPG-E409", detail=f"--est-ppm {est}")
    elif args.est_pct is not None:
        est = parse_pct(args.est_pct, field="--est-pct")
        if est > 100_000:
            raise UsageError(code="QPG-E409", detail=f"--est-pct {args.est_pct}")
    with ctx.ledger() as ledger:
        decision = ledger.check(
            pool=pool,
            est_ppm=est,
            write=not bool(args.no_write),
            allow_stale=bool(args.allow_stale),
            explain=bool(args.explain),
        )
    data = decision.to_dict()
    data["snapshot"] = None if decision.snapshot_id is None else {
        "snapshot_id": decision.snapshot_id,
        "age_sec": None,
    }
    if ctx.json_mode:
        return data, decision.exit_code()
    write_line(
        f"{decision.verdict.upper().replace('_', '-')}  {decision.pool}  {decision.rule}  "
        f"{one_line(decision.reasons[-1].detail) if decision.reasons else ''}"
    )
    write_line(
        f"  snapshot {decision.snapshot_id[:8] if decision.snapshot_id else '-'} · "
        f"plan {decision.plan_id[:8] if decision.plan_id else '-'} · "
        f"잔여 {format_pct(decision.weekly_remaining_ppm or 0)}"
    )
    if args.explain:
        for reason in decision.reasons:
            write_line(f"  · {reason.code}: {one_line(reason.detail, limit=160)}")
    if decision.expires_at is not None:
        write_line(
            f"  만료 {iso_z(decision.expires_at)}"
            + (
                " · 다음 행동: quota-pool-guard freeze --pool "
                f"{decision.pool} --reason \"...\""
                if decision.verdict == "hold" else ""
            )
        )
    for warning in decision.warnings:
        write_line(f"  ! {warning}", sys.stderr)
    return data, decision.exit_code()


def _cmd_freeze(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    pool = Pool.parse(args.pool)
    if args.minutes is not None and args.until is not None:
        raise UsageError(code="QPG-E108")
    minutes = None
    if args.minutes is not None:
        minutes = int(args.minutes)
        if minutes < 1 or minutes > ctx.config.policy.max_hold_minutes:
            raise UsageError(code="QPG-E106", detail=f"--minutes {minutes}")
    until = _parse_iso(args.until, ctx.config, field="--until")
    with ctx.ledger() as ledger:
        result = ledger.freeze(
            pool=pool,
            reason=args.reason,
            minutes=minutes,
            until=until,
            dry_run=bool(args.dry_run),
            with_breaker=args.with_breaker,
        )
    data = result.to_dict()
    if ctx.json_mode:
        return data, 0
    hold = result.hold
    state = "기존 홀드" if not result.created else "hold"
    write_line(
        f"{state} {hold.hold_id[:8]}… {hold.pool} "
        f"({iso_z(hold.expires_at)}까지){' (dry-run)' if result.dry_run else ''}"
    )
    for index, effect in enumerate(result.effects, start=1):
        write_line(f"  [{index}] {effect.command}")
    for line in result.journal:
        write_line(f"  journal: {line}")
    for warning in result.warnings:
        write_line(f"  ! {warning}", sys.stderr)
    return data, 0


def _cmd_unfreeze(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    selectors = [args.pool is not None, args.hold is not None, bool(args.all_holds)]
    if sum(1 for item in selectors if item) == 0:
        raise UsageError(code="QPG-E103", detail="--pool·--hold·--all 중 하나")
    if sum(1 for item in selectors if item) > 1:
        raise UsageError(code="QPG-E104", detail="해제 선택자가 둘 이상")
    pool = Pool.parse(args.pool) if args.pool else None
    with ctx.ledger() as ledger:
        result = ledger.unfreeze(
            reason=args.reason,
            pool=pool,
            hold_id=args.hold,
            all_holds=bool(args.all_holds),
            dry_run=bool(args.dry_run),
        )
    data = result.to_dict()
    if ctx.json_mode:
        return data, 0
    if not result.released:
        write_line("해제할 유효 홀드가 없습니다")
    for hold_id, at in result.released:
        write_line(f"released {hold_id[:8]}… ({iso_z(at)}){' (dry-run)' if result.dry_run else ''}")
    for effect in result.effects:
        write_line(f"  {effect.command}")
    for warning in result.warnings:
        write_line(f"  ! {warning}", sys.stderr)
    return data, 0


def _cmd_report(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    if args.format not in ("md", "json"):
        raise UsageError(code="QPG-E109", detail=f"--format {args.format}")
    ctx.deadline.check("report")
    forbidden: list[Path | str] = []
    for name in ("budgetctl", "headless", "prefix_guard", "cron_guard", "circuit_guard"):
        source = ctx.config.ingest.source(name)
        if source.path:
            forbidden.append(Path(str(source.path)).expanduser())
    out_path = _guard_out_path(args.out, config=ctx.config, db_path=ctx.db_path,
                              forbidden=forbidden)
    with ctx.ledger() as ledger:
        report = ledger.report(since=args.since, record=bool(args.record))
    data = report.to_dict()
    text = report_module.render_markdown(report, max_rows=ctx.config.report.max_rows)
    if out_path is not None:
        payload = dumps_pretty(data) if args.format == "json" else text
        _write_out(out_path, payload)
        if not ctx.json_mode:
            write_line(str(out_path))
            return data, 0
    if ctx.json_mode:
        if args.format == "md":
            data = dict(data)
            data["text"] = text
        return data, 0
    if args.format == "json":
        write_line(dumps_pretty(data))
    else:
        for line in text.splitlines():
            write_line(line)
    return data, 0


def _cmd_doctor(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    report = _run_doctor(ctx)
    data = report.to_dict()
    if ctx.json_mode:
        return data, report.exit_code()
    for check in report.checks:
        marker = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}[check.status]
        write_line(f"{marker} {check.check_id} {check.name}: {one_line(check.detail, limit=160)}")
        if check.fix_hint and check.status in ("warn", "fail"):
            write_line(f"     → {check.fix_hint}")
    write_line(
        f"doctor: ok {report.ok} · warn {report.warn} · fail {report.fail} · skip {report.skip}"
    )
    return data, report.exit_code()


def _run_doctor(ctx: _Context) -> Any:
    config_error = getattr(ctx, "config_error", None)
    db_path = ctx.db_path
    if not Path(db_path).exists():
        return _doctor_without_db(ctx, config_error)
    store = Store.open_raw(db_path, busy_timeout_ms=ctx.config.busy_timeout_ms)
    try:
        return doctor_module.run(store=store, config=ctx.config, now=ctx.now,
                                 config_error=config_error)
    finally:
        store.close()


def _doctor_without_db(ctx: _Context, config_error: QpgError | None) -> Any:
    from .models import DoctorCheck, DoctorReport

    checks: list[DoctorCheck] = []
    checks.append(DoctorCheck("D01", "파이썬 버전", "ok", sys.version.split()[0]))
    if config_error is not None:
        checks.append(DoctorCheck("D02", "설정 파일 로드", "fail",
                                  f"{config_error.code} {config_error.message}",
                                  "examples/qpg.example.json"))
    else:
        checks.append(DoctorCheck("D02", "설정 파일 로드", "ok", "정상"))
    checks.append(DoctorCheck("D03", "DB 파일 존재·열기", "fail", str(ctx.db_path), "qpg init"))
    for index in range(4, 23):
        checks.append(DoctorCheck(f"D{index:02d}", "확인 불가", "skip", "원장 없음"))
    ok = sum(1 for check in checks if check.status == "ok")
    warn = sum(1 for check in checks if check.status == "warn")
    fail = sum(1 for check in checks if check.status == "fail")
    skip = sum(1 for check in checks if check.status == "skip")
    return DoctorReport(checks=tuple(checks), ok=ok, warn=warn, fail=fail, skip=skip)


def _cmd_selftest(ctx: _Context, args: argparse.Namespace) -> tuple[Any, int]:
    report = selftest_module.run(keep=bool(args.keep))
    data = report.to_dict()
    if args.keep:
        data["root"] = report.root
    if ctx.json_mode:
        return data, 0 if report.failed == 0 else 7
    for case in report.cases:
        marker = "PASS" if case.status == "pass" else ("FAIL" if case.status == "fail" else "SKIP")
        write_line(f"{marker} {case.case_id} {case.name} ({case.ms}ms) {case.detail}")
    if args.keep:
        write_line(f"임시 경로: {report.root}")
    write_line(f"selftest: pass {report.passed} · fail {report.failed} · skip {report.skipped}")
    return data, 0 if report.failed == 0 else 7


HANDLERS: dict[str, Handler] = {
    "init": _cmd_init,
    "snapshot": _cmd_snapshot,
    "burn": _cmd_burn,
    "plan": _cmd_plan,
    "check": _cmd_check,
    "freeze": _cmd_freeze,
    "unfreeze": _cmd_unfreeze,
    "report": _cmd_report,
    "doctor": _cmd_doctor,
    "selftest": _cmd_selftest,
}


# --- main -------------------------------------------------------------


def _fallback_config() -> Config:
    import tempfile

    tmp = Path(tempfile.gettempdir())
    return load_config(None, environ={"HOME": str(tmp / "qpg-doctor")}, cwd=tmp)


def main(argv: Sequence[str] | None = None) -> int:
    ensure_utf8_stdio()
    args_list = list(sys.argv[1:] if argv is None else argv)
    command: str | None = None
    json_mode = os.environ.get("QPG_JSON") == "1"
    verbose = "--verbose" in args_list
    try:
        if "--version" in args_list or "-V" in args_list:
            write_line(f"{PROG} {VERSION}")
            return 0
        parser = build_parser()
        args = parser.parse_args(args_list)
        command = args.command
        if command is None:
            raise UsageError(code="QPG-E102", detail="명령이 없습니다")
        json_mode = bool(getattr(args, "json", False)) or json_mode
        clock: Clock = SystemClock()
        config_error: QpgError | None = None
        if command == "selftest":
            config = _fallback_config()
        else:
            try:
                config = load_config(args.config)
            except QpgError as exc:
                if command != "doctor":
                    raise
                config_error = exc
                config = _fallback_config()
        actor = resolve_actor(config, args.actor)
        db_path = resolve_db_path(config, args.db)
        deadline = _Deadline(args.deadline)
        ctx = _Context(args, config, actor, db_path, deadline, json_mode, clock)
        setattr(ctx, "config_error", config_error)
        handler = HANDLERS[command]
        data, exit_code = handler(ctx, args)
        if json_mode:
            emit_envelope(
                envelope(command, data=data, warnings=_collect_warnings(data),
                         at=iso_z(ctx.now))
            )
        return exit_code
    except BrokenPipeError:
        # `| head` 같은 파이프가 닫혀도 오류로 만들지 않는다.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        return 0
    except KeyboardInterrupt:
        payload = {"code": "QPG-E704", "message": "중단되었습니다", "hint": None, "detail": None}
        if json_mode:
            emit_envelope(envelope(command or "", data=None, error=payload, ok=False))
        else:
            write_line("QPG-E704: 중단되었습니다", sys.stderr)
        return int(ExitCode.INTERRUPTED)
    except QpgError as exc:
        if verbose:
            import traceback

            traceback.print_exc()
        if json_mode:
            emit_envelope(
                envelope(command or "", data=None, error=_error_payload(exc), ok=False,
                         warnings=[w for w in [exc.code] if w.startswith("QPG-W")])
            )
        else:
            write_line(redact(one_line(str(exc))), sys.stderr)
        return exit_code_of(exc)
    except Exception as exc:  # 예상하지 못한 오류
        if verbose:
            import traceback

            traceback.print_exc()
        error = QpgError(code="QPG-E703", detail=f"{type(exc).__name__}: {exc}")
        if json_mode:
            emit_envelope(envelope(command or "", data=None, error=_error_payload(error), ok=False))
        else:
            write_line(redact(one_line(str(error))), sys.stderr)
        return int(ExitCode.INTERNAL)


def exit_code_of(exc: QpgError) -> int:
    code = getattr(exc, "exit_code", None)
    if isinstance(code, int) and code >= 0:
        return code
    return exit_for(exc.code)


def _error_payload(exc: QpgError) -> dict[str, Any]:
    """§11: `{detail}`은 리다크션·제어문자 정리 후 값."""
    payload = exc.to_dict()
    for key, value in list(payload.items()):
        if isinstance(value, str):
            payload[key] = redact(one_line(value, limit=1000))
    return payload


def _collect_warnings(data: Any) -> list[str]:
    if isinstance(data, dict):
        warnings = data.get("warnings")
        if isinstance(warnings, list):
            return normalize_warnings([str(item) for item in warnings])
    return []


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
