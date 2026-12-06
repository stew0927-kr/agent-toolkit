"""agent-hooks CLI.

종료 코드
- 0   정상
- 10  경고 (doctor의 WARN, simulate의 일부 실패 아님)
- 2   사용법·설정·설치 오류, 시뮬레이션 실패, 훅 차단
- 3   내부 오류
- `run`은 훅 계약(0 허용 / 2 차단 / 10 경고)을 그대로 따른다.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from . import __version__
from .config import PROFILES
from .console import ensure_utf8_io
from .errors import AgentHooksError, ConfigError, InstallError
from .installer import (
    doctor,
    doctor_exit,
    format_checks,
    install,
    settings_path,
    uninstall,
)
from .runner import HOOK_ORDER, HOOKS
from .simulator import format_report, simulate

EXIT_OK = 0
EXIT_WARN = 10
EXIT_ERROR = 2
EXIT_INTERNAL = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-hooks",
        description="Claude Code 훅 기반 에이전트 가드레일 생성·설치·검증 툴킷",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "예시:\n"
            "  agent-hooks install ./my-project --profile strict-dev\n"
            "  agent-hooks doctor ./my-project\n"
            "  agent-hooks simulate --out reports/self-demo.md --json-out reports/self-demo.json\n"
            "  agent-hooks uninstall ./my-project --restore-backup\n"
            "  echo '{\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"rm -rf /\"}}' | agent-hooks run pre-bash\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"agent-hooks {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    run_p = sub.add_parser("run", help="훅 모드: stdin 이벤트 JSON → 규격 JSON·exit code")
    run_p.add_argument("hook", nargs="?", help="훅 이름: " + ", ".join(HOOK_ORDER))
    run_p.add_argument("--config", help="설정 파일 경로(기본: .claude/agent-hooks.json 탐색)")
    run_p.set_defaults(func=cmd_run)

    install_p = sub.add_parser("install", help="대상 프로젝트에 훅 설치(settings.json 병합·백업)")
    install_p.add_argument("target", help="대상 프로젝트 디렉터리")
    install_p.add_argument("--profile", default="strict-dev", choices=sorted(PROFILES), help="가드 프로필")
    install_p.add_argument("--python", help="훅이 쓸 인터프리터 절대 경로(기본: 현재 파이썬)")
    install_p.add_argument("--force", action="store_true", help="기존 agent-hooks.json을 덮어쓴다")
    install_p.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않고 계획만 출력")
    install_p.add_argument("--json", action="store_true", help="JSON으로 출력")
    install_p.set_defaults(func=cmd_install)

    uninstall_p = sub.add_parser("uninstall", help="우리 훅 항목만 제거")
    uninstall_p.add_argument("target")
    uninstall_p.add_argument("--restore-backup", action="store_true", help="settings.json.bak으로 복원")
    uninstall_p.add_argument("--purge", action="store_true", help="설정·상태·감사 로그까지 삭제")
    uninstall_p.add_argument("--json", action="store_true")
    uninstall_p.set_defaults(func=cmd_uninstall)

    doctor_p = sub.add_parser("doctor", help="설치 점검(경로·권한·문법·JSON 계약 실측)")
    doctor_p.add_argument("target")
    doctor_p.add_argument("--json", action="store_true")
    doctor_p.set_defaults(func=cmd_doctor)

    sim_p = sub.add_parser("simulate", help="격리 디렉터리에서 훅 시나리오 리플레이")
    sim_p.add_argument("--out", help="Markdown 리포트 경로")
    sim_p.add_argument("--json-out", dest="json_out", help="JSON 리포트 경로")
    sim_p.add_argument("--only", action="append", default=[], help="시나리오 이름(여러 번 가능, 쉼표 구분)")
    sim_p.add_argument("--keep", action="store_true", help="임시 디렉터리를 보존")
    sim_p.add_argument("--base", help="임시 디렉터리 대신 쓸 경로")
    sim_p.set_defaults(func=cmd_simulate)

    events_p = sub.add_parser("events", help="훅 이름·이벤트·matcher·계약 표")
    events_p.add_argument("--json", action="store_true")
    events_p.set_defaults(func=cmd_events)

    version_p = sub.add_parser("version", help="버전 출력")
    version_p.set_defaults(func=cmd_version)
    return parser


# ---------------------------------------------------------------------------
# 명령
# ---------------------------------------------------------------------------
def cmd_run(args: argparse.Namespace) -> int:
    from .runner import main_run

    argv = []
    if args.hook:
        argv.append(args.hook)
    if args.config:
        argv += ["--config", args.config]
    return main_run(argv)


def cmd_install(args: argparse.Namespace) -> int:
    report = install(
        args.target,
        profile=args.profile,
        python=args.python,
        force=args.force,
        dry_run=args.dry_run,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "target": report.target,
                    "profile": report.profile,
                    "settings": report.settings,
                    "backup": report.backup,
                    "entrypoint": report.entrypoint,
                    "config": report.config,
                    "created_settings": report.created_settings,
                    "config_status": report.config_status,
                    "events": report.events,
                    "warnings": report.warnings,
                    "dry_run": report.dry_run,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(report.summary())
    if report.warnings:
        return EXIT_WARN
    return EXIT_OK


def cmd_uninstall(args: argparse.Namespace) -> int:
    report = uninstall(args.target, restore_backup=args.restore_backup, purge=args.purge)
    if args.json:
        print(
            json.dumps(
                {
                    "target": report.target,
                    "removed_groups": report.removed_groups,
                    "settings": report.settings,
                    "settings_missing": report.settings_missing,
                    "restored": report.restored,
                    "purged": report.purged,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(report.summary())
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = doctor(args.target)
    code = doctor_exit(checks)
    if args.json:
        print(
            json.dumps(
                {
                    "target": args.target,
                    "exit": code,
                    "checks": [{"name": c.name, "status": c.status, "detail": c.detail} for c in checks],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        target = args.target
        print(f"agent-hooks doctor  target={target}  exit={code}")
        print(format_checks(checks))
    return code


def cmd_simulate(args: argparse.Namespace) -> int:
    only: list[str] = []
    for item in args.only:
        only.extend(part.strip() for part in item.split(",") if part.strip())
    try:
        report = simulate(
            base_dir=args.base,
            out=args.out,
            json_out=args.json_out,
            keep=args.keep,
            only=only or None,
        )
    except ValueError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(format_report(report))
    if args.out:
        print(f"  리포트: {args.out}")
    if args.json_out:
        print(f"  JSON: {args.json_out}")
    return EXIT_OK if report.failed == 0 else EXIT_ERROR


def cmd_events(args: argparse.Namespace) -> int:
    rows = [
        {
            "name": name,
            "event": HOOKS[name].event,
            "matcher": HOOKS[name].matcher,
            "timeout": HOOKS[name].timeout,
            "kind": HOOKS[name].kind,
            "description": HOOKS[name].description,
        }
        for name in HOOK_ORDER
    ]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"agent-hooks {__version__} — 훅 {len(rows)}개")
    print(f"  {'name':<14} {'event':<12} {'matcher':<38} {'timeout':>7}  설명")
    for row in rows:
        print(
            f"  {row['name']:<14} {row['event']:<12} {row['matcher'] or '(all)':<38} "
            f"{row['timeout']:>7}s  {row['description']}"
        )
    print("  출력 계약: 허용 exit 0 / 경고 exit 10 + systemMessage / 차단 exit 2 + 이벤트별 JSON")
    return EXIT_OK


def cmd_version(args: argparse.Namespace) -> int:
    print(f"agent-hooks {__version__}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# 진입
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ensure_utf8_io()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help, 잘못된 인자
        return int(exc.code or 0)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_OK
    try:
        return int(args.func(args))
    except (ConfigError, InstallError, AgentHooksError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("중단되었습니다.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"내부 오류: {type(exc).__name__}: {exc}", file=sys.stderr)
        if __import__("os").environ.get("AGENT_HOOKS_DEBUG"):
            traceback.print_exc()
        return EXIT_INTERNAL


__all__ = ["main", "build_parser", "EXIT_OK", "EXIT_WARN", "EXIT_ERROR", "EXIT_INTERNAL"]
