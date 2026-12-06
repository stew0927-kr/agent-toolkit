"""cron-guard CLI.

종료 코드
- 0  OK
- 10 WARN_STALE      (check / migration-audit / flush-outbox 일부 실패)
- 20 CRITICAL_MISSING
- 2  설정·사용법 오류
- 3  내부 오류
- wrap은 감싼 명령의 종료 코드를 그대로 전달한다.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .board import build_board, render_json as render_board_json, render_markdown
from .config import Config, load_config
from .cronexpr import interval_warning
from .errors import ConfigError, CronGuardError, JobExistsError, NotFoundError, StateError
from .ledger import Ledger
from .migration import (
    EXIT_OK,
    EXIT_WARN,
    VERDICT_BY_SEVERITY,
    audit,
    check_jobs,
    enqueue_issues,
    load_before,
    summarize,
    worst_severity,
)
from .outbox import flush, format_flush
from .runner import format_outcome, run_wrapped
from .timeutil import display, humanize_sec, iso, parse_duration, parse_ts, utcnow


# --------------------------------------------------------------------- 공통
def _add_common(parser: argparse.ArgumentParser, *, suppressed: bool = False) -> None:
    default = argparse.SUPPRESS if suppressed else None
    parser.add_argument("--db", default=default, help="SQLite 원장 경로")
    parser.add_argument("--config", default=default, help="설정 파일 경로")


def _config(args: argparse.Namespace) -> Config:
    return load_config(getattr(args, "config", None), db_override=getattr(args, "db", None))


def _ledger(config: Config) -> Ledger:
    return Ledger(config.db_path, busy_timeout_ms=config.busy_timeout_ms)


def _now(args: argparse.Namespace, config: Config) -> datetime:
    try:
        parsed = parse_ts(getattr(args, "now", None), config.tz())
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return parsed or utcnow()


def _duration(value: str, name: str, *, allow_zero: bool = False) -> int:
    if allow_zero and str(value).strip() in ("0", "0s", "0m", "0h"):
        return 0
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise ConfigError(f"{name}: {exc}") from exc


def _seconds(value: str, name: str) -> float:
    """소수 초(0.5)와 단위 표기(30s, 5m)를 모두 받는다."""
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            return float(parse_duration(text))
        except ValueError as exc:
            raise ConfigError(f"{name}: {exc}") from exc
    if seconds <= 0:
        raise ConfigError(f"{name}은 0보다 커야 합니다: {value!r}")
    return seconds


def _emit_json(data: Any, target: Optional[str]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if target in (None, "-"):
        print(text)
        return
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    print(f"[cron-guard] JSON 저장: {path}")


def _severity_line(severity: str, code: str, target: str, detail: str) -> str:
    return f"  {severity.upper():<8} {code:<24} {target} — {detail}"


# ------------------------------------------------------------------ 서브커맨드
def cmd_init(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    print(
        f"[cron-guard] 원장 준비 완료: {config.db_path} "
        f"(schema {ledger.schema_version()}, journal {ledger.journal_mode()})"
    )
    return EXIT_OK


def cmd_register(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    interval = _duration(args.interval, "--interval")
    grace = (
        config.default_grace_sec
        if args.grace is None
        else _duration(args.grace, "--grace", allow_zero=True)
    )

    fields: dict[str, Any] = {"expected_interval_sec": interval, "grace_sec": grace}
    for name in ("name", "command", "schedule", "owner", "done_line", "migrated_from"):
        value = getattr(args, name, None)
        if value is not None:
            fields[name] = value

    existing = ledger.get_job(args.id)
    if existing is not None and args.update:
        job = ledger.update_job(args.id, **fields)
        if args.disabled:
            job = ledger.disable_job(args.id, reason="register --update --disabled")
        action = "갱신"
    else:
        job = ledger.register_job(
            args.id,
            name=args.name or args.id,
            command=args.command or "",
            schedule=args.schedule,
            expected_interval_sec=interval,
            grace_sec=grace,
            enabled=not args.disabled,
            owner=args.owner,
            done_line=args.done_line,
            migrated_from=args.migrated_from,
        )
        action = "등록"

    print(
        f"[cron-guard] {action}: {job['job_id']} 주기 {humanize_sec(job['expected_interval_sec'])}"
        f" + 유예 {humanize_sec(job['grace_sec'])}"
        f" · {'활성' if job['enabled'] else '비활성'}"
    )
    schedule = job.get("schedule")
    if schedule:
        warning = interval_warning(str(schedule), int(job["expected_interval_sec"]))
        if warning:
            print(f"  경고: {warning}")
    return EXIT_OK


def cmd_enable(args: argparse.Namespace) -> int:
    ledger = _ledger(_config(args))
    job = ledger.enable_job(args.job)
    print(f"[cron-guard] 활성화: {job['job_id']}")
    return EXIT_OK


def cmd_disable(args: argparse.Namespace) -> int:
    ledger = _ledger(_config(args))
    job = ledger.disable_job(args.job, reason=args.reason)
    print(f"[cron-guard] 비활성화: {job['job_id']} (이력은 보존됩니다)")
    return EXIT_OK


def cmd_unregister(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    ledger.require_job(args.job)
    if not args.yes:
        raise ConfigError(
            f"'{args.job}'의 실행 이력까지 삭제됩니다. 정말이면 --yes를 붙이세요 "
            "(되돌리려면 disable을 쓰세요)"
        )
    ledger.delete_job(args.job)
    print(f"[cron-guard] 삭제: {args.job}")
    return EXIT_OK


def cmd_wrap(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    raw = list(args.command or [])
    if "--" in raw:
        separator = raw.index("--")
        head = raw[:separator]
        if any(token.startswith("-") for token in head):
            raise ConfigError(
                "옵션은 JOB 앞에 두세요: cron-guard wrap [OPTIONS] JOB -- COMMAND [ARG...]"
            )
        argv = raw[separator + 1 :]
    else:
        if raw and raw[0].startswith("-"):
            raise ConfigError(
                "옵션은 JOB 앞에 두세요: cron-guard wrap [OPTIONS] JOB -- COMMAND [ARG...]"
            )
        argv = raw
    timeout = _seconds(args.timeout, "--timeout") if args.timeout else None
    outcome = run_wrapped(
        ledger,
        args.job,
        argv or None,
        shell=args.shell,
        cwd=args.cwd,
        timeout=timeout,
        done_line=args.done_line,
        artifact_patterns=args.artifact,
        trigger=args.trigger,
        stdout_tail_bytes=config.stdout_tail_bytes,
        stderr_tail_bytes=config.stderr_tail_bytes,
        allow_overlap=args.allow_overlap,
        reclaim_after_sec=config.run_stale_sec,
    )
    if args.json is not None:
        _emit_json(outcome.as_dict(), args.json)
    else:
        print(format_outcome(outcome))
    return outcome.exit_code


def cmd_check(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    moment = _now(args, config)

    # A run whose process died stays `running` forever unless it is reclaimed;
    # reclaim before judging so the check reports it as a failure (and queues
    # the usual run.failed alert) instead of a silent stale run.
    reclaimed = ledger.reclaim_orphan_runs(
        now=iso(moment), max_age_sec=config.run_stale_sec
    )

    health = check_jobs(ledger, now=moment, policy=config.policy())
    issues = [issue for item in health for issue in item.issues]
    if args.no_enqueue:
        enqueue = {"enqueued": 0, "skipped_duplicates": 0, "disabled": True}
    else:
        enqueue = dict(
            enqueue_issues(ledger, issues, now=moment, topic="check.alert", source=config.db_path)
        )

    severity = worst_severity(issue.severity for issue in issues)
    verdict, exit_code = VERDICT_BY_SEVERITY[severity]
    counts = summarize(health)
    counts["pending"] = len([issue for issue in issues if issue.severity == "info"])
    outbox_counts = ledger.count_outbox()

    report = {
        "schema": "cron-guard/check/v1",
        "generated_at": iso(moment),
        "db_path": config.db_path,
        "verdict": verdict,
        "exit_code": exit_code,
        "reclaimed_runs": [
            {"run_id": row["run_id"], "job_id": row["job_id"], "started_at": row["started_at"]}
            for row in reclaimed
        ],
        "counts": counts,
        "jobs": [item.as_dict() for item in health],
        "issues": [issue.as_dict() for issue in issues],
        "outbox": {
            "enqueued": enqueue["enqueued"],
            "skipped_duplicates": enqueue["skipped_duplicates"],
            "pending": outbox_counts["pending"] + outbox_counts["failed"],
            "dead": outbox_counts["dead"],
        },
    }

    if args.json is not None:
        _emit_json(report, args.json)
        return exit_code

    print(
        f"cron-guard {__version__}  {display(moment, config.tz())}  db={config.db_path}"
    )
    print(
        f"jobs {len(health)}  정상 {counts['ok']} · 경고 {counts['warn']} · "
        f"심각 {counts['critical']} · 대기 {counts['pending']}"
    )
    for item in health:
        if item.state == "OK":
            detail = (
                f"마지막 성공 {humanize_sec(item.silence_sec)} 전 "
                f"(기한 {humanize_sec(item.deadline_sec)})"
            )
            print(f"  {'OK':<8} {'-':<24} {item.job_id} — {detail}")
        else:
            issue = item.issues[0]
            print(
                _severity_line(
                    item.severity, item.state, item.job_id, issue.detail
                )
            )
            for extra in item.issues[1:]:
                print(f"           + {extra.code}: {extra.detail}")
    for issue in issues:
        if issue.job_id is None:
            print(_severity_line(issue.severity, issue.code, "-", issue.detail))
    print(
        f"verdict {verdict} ({exit_code}) · issues {len(issues)} · "
        f"outbox enqueued {enqueue['enqueued']} / 중복 {enqueue['skipped_duplicates']} / "
        f"pending {outbox_counts['pending']}"
    )
    return exit_code


def cmd_migration_audit(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    moment = _now(args, config)
    snapshot = load_before(args.before, default_tz=config.tz())

    plan_name = args.plan
    if args.apply:
        plan_name = plan_name or Path(args.before).stem
        cutover = None
        if args.cutover:
            try:
                cutover = iso(parse_ts(args.cutover, config.tz()))
            except ValueError as exc:
                raise ConfigError(f"--cutover: {exc}") from exc
        plan_id = ledger.upsert_plan(
            plan_name,
            before_json=snapshot.raw_json,
            before_sha256=snapshot.sha256,
            source_label=snapshot.source,
            status="applied",
            cutover_at=cutover,
            now=iso(moment),
        )
        ledger.sync_items(
            plan_id, [job.as_dict() for job in snapshot.jobs], now=iso(moment)
        )

    result = audit(
        ledger,
        snapshot,
        plan_name=plan_name,
        now=moment,
        policy=config.policy(),
    )
    if args.no_enqueue:
        enqueue = {"enqueued": 0, "skipped_duplicates": 0, "disabled": True}
    else:
        enqueue = dict(
            enqueue_issues(
                ledger, result.issues, now=moment, topic="migration.gap", source=config.db_path
            )
        )

    if args.json is not None:
        payload = result.as_dict()
        payload["outbox"] = {
            "enqueued": enqueue["enqueued"],
            "skipped_duplicates": enqueue["skipped_duplicates"],
        }
        _emit_json(payload, args.json)
        return result.exit_code

    print(
        f"migration-audit  plan={result.plan_name or '-'}  source={result.source or '-'}  "
        f"대조 {result.checked_legacy}건 · retired {len(result.retired)}"
    )
    if result.retired:
        print(f"  의도적 폐기: {', '.join(result.retired)}")
    for issue in result.issues:
        target = issue.data.get("legacy_id") or issue.job_id or "-"
        print(_severity_line(issue.severity, issue.code, target, issue.detail))
    print(
        f"verdict {result.verdict} ({result.exit_code}) · gaps {len(result.issues)} · "
        f"outbox enqueued {enqueue['enqueued']} / 중복 {enqueue['skipped_duplicates']}"
    )
    return result.exit_code


def cmd_migration_verify(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    moment = _now(args, config)
    plan = ledger.get_plan(args.plan)
    if plan is None:
        raise NotFoundError(f"이관 플랜이 없습니다: {args.plan}")
    plan_id = int(plan["plan_id"])

    fields: dict[str, Any] = {}
    if args.new_job:
        fields["new_job_id"] = args.new_job
    if args.expected_first_run:
        try:
            fields["expected_first_run_at"] = iso(parse_ts(args.expected_first_run, config.tz()))
        except ValueError as exc:
            raise ConfigError(f"--expected-first-run: {exc}") from exc
    if args.verified_by:
        fields["verified_by"] = args.verified_by
    if args.note:
        fields["note"] = args.note
    if args.mark_verified:
        fields["verified_at"] = iso(moment)
    if not fields:
        raise ConfigError("기록할 항목이 없습니다 — --new-job/--expected-first-run/--verified-by 중 하나")

    item = ledger.set_item(plan_id, args.legacy, now=iso(moment), **fields)
    if args.mark_verified:
        ledger.set_plan_status(args.plan, "verified", now=iso(moment))

    print(
        f"[cron-guard] 이관 확인: {args.legacy} → {item['new_job_id'] or '(미지정)'} "
        f"· 첫 실행 예정 {display(item['expected_first_run_at'], config.tz())} "
        f"· 확인자 {item['verified_by'] or '-'} {display(item['verified_at'], config.tz())}"
    )
    return EXIT_OK


def cmd_migration_ack(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    plan = ledger.get_plan(args.plan)
    if plan is None:
        raise NotFoundError(f"이관 플랜이 없습니다: {args.plan}")
    item = ledger.set_item(
        int(plan["plan_id"]),
        args.legacy,
        retired=1 if args.retire else 0,
        note=args.note,
        now=iso(_now(args, config)),
    )
    state = "의도적 폐기로 표시" if item["retired"] else "메모만 기록"
    print(f"[cron-guard] {args.legacy}: {state} — {args.note}")
    return EXIT_OK


def cmd_board(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    moment = _now(args, config)
    board = build_board(
        ledger,
        now=moment,
        tz_name=config.display_tz,
        policy=config.policy(),
        plan_name=args.plan,
        before_path=args.before,
        recent=args.recent or config.board_recent_runs,
    )
    if args.format == "json":
        text = render_board_json(board)
    else:
        text = render_markdown(board, tz_name=config.display_tz)
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + ("" if text.endswith("\n") else "\n"), encoding="utf-8")
        print(f"[cron-guard] 현황판 저장: {path}")
    else:
        print(text)
    return EXIT_OK


def cmd_outbox(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    if args.limit <= 0:
        raise ConfigError("--limit은 1 이상이어야 합니다")
    rows = ledger.list_outbox(status=args.status, limit=args.limit)
    if args.json is not None:
        _emit_json(
            [
                {
                    "id": row["id"],
                    "topic": row["topic"],
                    "status": row["status"],
                    "attempts": row["attempts"],
                    "created_at": row["created_at"],
                    "next_attempt_at": row["next_attempt_at"],
                    "last_error": row["last_error"],
                    "payload": json.loads(row["payload"]),
                }
                for row in rows
            ],
            args.json,
        )
        return EXIT_OK
    counts = ledger.count_outbox()
    print(
        " · ".join(
            f"{name} {counts[name]}" for name in ("pending", "sending", "sent", "failed", "dead")
        )
    )
    for row in rows:
        print(
            f"  #{row['id']:<4} {row['status']:<8} {row['topic']:<16} "
            f"attempt {row['attempts']}  {display(row['created_at'], config.tz())}"
            + (f"  err={row['last_error']}" if row["last_error"] else "")
        )
    return EXIT_OK


def cmd_flush_outbox(args: argparse.Namespace) -> int:
    config = _config(args)
    ledger = _ledger(config)
    moment = _now(args, config)
    outbox_config = config.outbox
    result = flush(
        ledger,
        url=args.url or outbox_config.webhook_url,
        dry_run=args.dry_run,
        limit=args.limit,
        now=moment,
        max_attempts=outbox_config.max_attempts,
        base_backoff_sec=outbox_config.base_backoff_sec,
        max_backoff_sec=outbox_config.max_backoff_sec,
        claim_ttl_sec=outbox_config.claim_ttl_sec,
        timeout_sec=outbox_config.timeout_sec,
    )
    if args.json is not None:
        _emit_json(result.as_dict(), args.json)
    else:
        print(format_flush(result))
    if result.failed or result.dead:
        return EXIT_WARN
    return EXIT_OK


def cmd_version(args: argparse.Namespace) -> int:
    print(f"cron-guard {__version__}")
    return EXIT_OK


# --------------------------------------------------------------------- 파서
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cron-guard",
        description="무인 자동화 등록·이관 체크 & SQLite WAL 실행 원장",
        epilog="종료 코드: 0 OK · 10 WARN_STALE · 20 CRITICAL_MISSING · 2 설정오류 · 3 내부오류",
    )
    parser.add_argument("--version", action="version", version=f"cron-guard {__version__}")
    _add_common(parser)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def child(name: str, help_text: str, func) -> argparse.ArgumentParser:
        child_parser = sub.add_parser(name, help=help_text, description=help_text)
        _add_common(child_parser, suppressed=True)
        child_parser.set_defaults(func=func)
        return child_parser

    child("init", "원장(SQLite) 초기화 — 멱등", cmd_init)

    register = child("register", "감시할 작업 등록", cmd_register)
    register.add_argument("--id", required=True, help="job id (공백 불가)")
    register.add_argument("--name", help="사람이 읽는 이름")
    register.add_argument("--command", help="wrap에서 쓸 기본 명령(문자열)")
    register.add_argument("--schedule", help="cron 식 또는 설명 문자열")
    register.add_argument("--interval", required=True, help="예상 주기: 1800, 30m, 1h30m")
    register.add_argument("--grace", help="유예 시간(기본 설정값)")
    register.add_argument("--owner", help="소유자")
    register.add_argument("--done-line", dest="done_line", help="'이 조건이면 끝' 한 줄")
    register.add_argument("--disabled", action="store_true", help="비활성 상태로 등록")
    register.add_argument("--migrated-from", dest="migrated_from", help="before.json의 legacy id")
    register.add_argument("--update", action="store_true", help="이미 있으면 필드 갱신")

    enable = child("enable", "작업 활성화", cmd_enable)
    enable.add_argument("job")
    disable = child("disable", "작업 비활성화(이력 보존)", cmd_disable)
    disable.add_argument("job")
    disable.add_argument("--reason", help="비활성 사유")

    unregister = child("unregister", "작업 삭제(실행 이력도 삭제)", cmd_unregister)
    unregister.add_argument("job")
    unregister.add_argument("--yes", action="store_true", help="삭제 확인")

    wrap = child("wrap", "명령을 감싸 실행하고 원장에 기록", cmd_wrap)
    wrap.usage = "cron-guard wrap [OPTIONS] JOB -- COMMAND [ARG...]"
    wrap.add_argument("job")
    wrap.add_argument("command", nargs=argparse.REMAINDER, help="-- 뒤에 실행할 명령")
    wrap.add_argument("--shell", action="store_true", help="셸로 실행(문자열 명령)")
    wrap.add_argument("--timeout", help="최대 실행 시간(초 또는 30s/5m)")
    wrap.add_argument("--cwd", help="실행 디렉터리")
    wrap.add_argument("--artifact", action="append", default=[], help="산출물 glob(반복)")
    wrap.add_argument("--done-line", dest="done_line", help="이 실행의 완료 조건")
    wrap.add_argument("--trigger", default="scheduled", choices=("manual", "scheduled", "test"))
    wrap.add_argument(
        "--allow-overlap",
        action="store_true",
        help="이미 running인 실행이 있어도 시작(기본: 같은 job 동시 실행 거부)",
    )
    wrap.add_argument("--json", nargs="?", const="-", help="결과를 JSON으로 (경로 또는 -)")

    check = child("check", "활성 작업 전체 상태 점검", cmd_check)
    check.add_argument("--json", nargs="?", const="-", help="리포트 JSON (경로 또는 -)")
    check.add_argument("--now", help="기준 시각 (ISO-8601, 없으면 현재)")
    check.add_argument("--no-enqueue", action="store_true", help="아웃박스 적재 생략")

    ma = child("migration-audit", "before.json과 원장 대조(갭 4종)", cmd_migration_audit)
    ma.add_argument("--before", required=True, help="구환경 job 목록 JSON")
    ma.add_argument("--plan", help="이관 플랜 이름")
    ma.add_argument("--apply", action="store_true", help="플랜과 항목을 원장에 기록")
    ma.add_argument("--cutover", help="구환경을 끈 시각 (ISO-8601)")
    ma.add_argument("--json", nargs="?", const="-", help="결과 JSON (경로 또는 -)")
    ma.add_argument("--now", help="기준 시각")
    ma.add_argument("--no-enqueue", action="store_true", help="아웃박스 적재 생략")

    mv = child("migration-verify", "이관 4줄(새 작업·첫 실행 예정·확인자) 기록", cmd_migration_verify)
    mv.add_argument("--plan", required=True)
    mv.add_argument("--legacy", required=True)
    mv.add_argument("--new-job", dest="new_job", help="신환경 job id")
    mv.add_argument("--expected-first-run", dest="expected_first_run", help="첫 실행 예정 시각")
    mv.add_argument("--verified-by", dest="verified_by", help="첫 실행을 확인한 사람")
    mv.add_argument("--mark-verified", action="store_true", help="지금 확인 완료로 표시")
    mv.add_argument("--note")

    ma2 = child("migration-ack", "의도적 폐기·확인 완료 표시", cmd_migration_ack)
    ma2.add_argument("--plan", required=True)
    ma2.add_argument("--legacy", required=True)
    ma2.add_argument("--note", required=True)
    ma2.add_argument("--retired", dest="retire", action="store_true", help="갭에서 내림(기본)")
    ma2.add_argument("--no-retire", dest="retire", action="store_false", help="갭에서 내리지 않음")
    ma2.set_defaults(retire=True)

    board = child("board", "현황판 출력", cmd_board)
    board.add_argument("--format", choices=("md", "json"), default="md")
    board.add_argument("--out", help="파일로 저장")
    board.add_argument("--recent", type=int, help="작업별 최근 실행 수")
    board.add_argument("--now", help="기준 시각")
    board.add_argument("--before", help="before.json (없으면 최근 플랜)")
    board.add_argument("--plan", help="이관 플랜 이름")

    ob = child("outbox", "아웃박스 목록", cmd_outbox)
    ob.add_argument("--status", choices=("pending", "sending", "sent", "failed", "dead"))
    ob.add_argument("--limit", type=int, default=20)
    ob.add_argument("--json", nargs="?", const="-")

    fo = child("flush-outbox", "아웃박스 발송(dry-run 가능)", cmd_flush_outbox)
    fo.add_argument("--dry-run", action="store_true")
    fo.add_argument("--url", help="webhook URL (없으면 설정값)")
    fo.add_argument("--limit", type=int, default=20)
    fo.add_argument("--now", help="기준 시각")
    fo.add_argument("--json", nargs="?", const="-")

    child("version", "버전 출력", cmd_version)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:  # Windows 콘솔/파이프 인코딩에서 한글 때문에 죽거나 '?'로 깨지지 않게
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"cron-guard: 설정 오류: {exc}", file=sys.stderr)
        return 2
    except (NotFoundError, JobExistsError, StateError) as exc:
        print(f"cron-guard: {exc}", file=sys.stderr)
        return 2
    except CronGuardError as exc:
        print(f"cron-guard: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("cron-guard: 중단됨", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001 - 내부 오류는 3으로 구분
        print(f"cron-guard: 내부 오류: {type(exc).__name__}: {exc}", file=sys.stderr)
        if __import__("os").environ.get("CRON_GUARD_DEBUG"):
            traceback.print_exc()
        return 3
