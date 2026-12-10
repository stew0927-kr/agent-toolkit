"""argparse front end: run / status / doctor / selftest / replay / _exec."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

from . import __version__
from .errors import GSError, UsageError, verdict_of

COMMANDS = ("run", "status", "doctor", "selftest", "replay", "_exec")


class Parser(argparse.ArgumentParser):
    def error(self, message: str):  # argparse contract
        raise UsageError(message, code="GS-U001")


def _common(parser) -> None:
    parser.add_argument("--config", default=None, help="설정 파일 (기본 $GS_CONFIG 또는 ./guarded-step.json)")
    parser.add_argument("--home", default=None, help="상태 루트 GS_HOME")
    parser.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                        help="도구 위치 (예: --tool run-journal=../run-journal)")
    parser.add_argument("--json", action="store_true", help="stdout을 JSON 한 줄로")
    parser.add_argument("--verbose", action="store_true", help="하위 호출·traceback 표시")
    parser.add_argument("--version", action="version", version=f"guarded-step {__version__}")




def _sub_flags(parser) -> None:
    """Accept --json after the command too (common options stay authoritative)."""
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="stdout을 JSON 한 줄로")
def build_parser() -> Parser:
    parser = Parser(prog="guarded-step",
                    description="무인 외부 호출 한 단계를 회로·예산·저널로 감싼다")
    _common(parser)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("run", help="단계 하나 실행")
    _sub_flags(p)
    p.add_argument("--run", required=True, help="run id (<job>-<YYYYMMDD> 권장)")
    p.add_argument("--step", required=True, help="설정의 단계 id")
    p.add_argument("--key-input", default=None, help="입력 해시 파일 (run-journal --key-input)")
    p.add_argument("--no-precheck", action="store_true", help="P1 사전 조회 생략")
    p.add_argument("--timing", action="store_true", help="결과 JSON에 timings_ms 포함")
    p.add_argument("--tee", action="store_true", help="자식 출력을 stderr로도 흘림")

    p = sub.add_parser("status", help="최근 실행 요약 (읽기 전용)")
    _sub_flags(p)
    p.add_argument("--run", default=None)
    p.add_argument("--step", default=None)
    p.add_argument("--since", default="24h", help="30m / 24h / 7d")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("doctor", help="도구·설정·DB 점검")
    _sub_flags(p)
    p.add_argument("--strict", action="store_true", help="WARN도 exit 20")

    p = sub.add_parser("selftest", help="가짜 도구로 계약 검증")
    _sub_flags(p)
    p.add_argument("--keep", action="store_true")
    p.add_argument("--only", default=None)

    p = sub.add_parser("replay", help="저장된 판정을 현재 번역표로 재계산")
    _sub_flags(p)
    p.add_argument("--run", default=None)
    p.add_argument("--step", default=None)
    p.add_argument("--gen", type=int, default=None)
    p.add_argument("--ctx", default=None)

    p = sub.add_parser("_exec", help=argparse.SUPPRESS)
    p.add_argument("--ctx", required=True)
    return parser


def _parse_tools(values: list) -> dict:
    tools = {}
    for item in values:
        if "=" not in item:
            raise UsageError(f"--tool 은 NAME=PATH 형식이다: {item!r}", code="GS-U002")
        name, path = item.split("=", 1)
        if name not in ("run-journal", "budgetctl", "circuit-guard", "stream-guard"):
            raise UsageError(f"모르는 도구 이름: {name!r}", code="GS-U002")
        if not path:
            raise UsageError(f"--tool {name}=PATH 경로가 비었다", code="GS-U002")
        tools[name] = path
    return tools


def _emit_error(exc: GSError, *, as_json: bool) -> int:
    if as_json:
        sys.stdout.write(json.dumps(exc.as_payload(), ensure_ascii=False,
                                    sort_keys=True) + "\n")
    else:
        sys.stderr.write(f"error [{exc.code}]: {exc.message}\n")
    return exc.exit_code


def _human_run(payload: dict) -> str:
    run = payload.get("run")
    step = payload.get("step")
    gen = payload.get("generation")
    head = f"{payload.get('verdict'):<8} {run}/{step}"
    if gen:
        head += f"  g{gen}"
    if payload.get("effect"):
        head += f"  {payload['effect']}"
    if payload.get("ref"):
        head += f"  ref={payload['ref']}"
    reason = payload.get("reason") or ""
    line = f"{head}  {reason}".rstrip()
    if payload.get("exit") == 40:
        db = payload.get("journal_db") or "journal.db"
        line += (f"\n         확인: run-journal --db {db} inspect {run} --step {step} --generations"
                 f"\n         정리: run-journal --db {db} recover --run {run} --step {step}"
                 " --effect none|applied")
    warnings = payload.get("warnings") or []
    if warnings:
        line += f"\n         warnings: {', '.join(warnings)}"
    return line


def _fill_journal_db(payload: dict, cfg) -> None:
    from pathlib import Path
    home = Path(cfg.home)
    payload.setdefault("journal_db", str(home / "journal.db"))


def cmd_run(args, cmd: list) -> int:
    from .api import run_with_config
    from .config import load_config, resolve_home
    from dataclasses import replace

    cfg = load_config(args.config)
    if args.home:
        cfg = replace(cfg, home=str(resolve_home(args.home, cfg.home)))
    result = run_with_config(cfg, args.run, args.step, cmd,
                             key_input=args.key_input,
                             tools=_parse_tools(args.tool), timing=args.timing,
                             no_precheck=args.no_precheck)
    payload = dict(result.payload)
    _fill_journal_db(payload, cfg)
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write(_human_run(payload) + "\n")
    if args.tee:
        for key in ("stdout", "stderr"):
            path = (payload.get("logs") or {}).get(key)
            if not path or not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    data = handle.read()
            except OSError:
                continue
            sys.stderr.write(f"--- child {key}: {path}\n{data}")
    return result.exit_code


def main(argv: list | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    tail: list = []
    if "--" in argv:
        split = argv.index("--")
        argv, tail = argv[:split], argv[split + 1:]
    as_json = "--json" in argv
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if not args.command:
            raise UsageError("명령이 필요하다: run|status|doctor|selftest|replay",
                             code="GS-U001")
        if args.command == "_exec":
            from .shim import exec_main
            return exec_main(args.ctx)
        if args.command == "run":
            return cmd_run(args, tail)
        if args.command == "status":
            from .status import run_status
            args.tool_options = _parse_tools(args.tool)
            return run_status(args)
        if args.command == "doctor":
            from .doctor import run_doctor_cli
            args.tool_options = _parse_tools(args.tool)
            return run_doctor_cli(args)
        if args.command == "selftest":
            from .selftest import run_selftest
            return run_selftest(keep=args.keep, only=args.only, as_json=args.json)
        if args.command == "replay":
            from .replay import run_replay
            return run_replay(args)
        raise UsageError(f"모르는 명령: {args.command}", code="GS-U001")
    except GSError as exc:
        return _emit_error(exc, as_json=as_json)
    except KeyboardInterrupt:
        sys.stderr.write("error [GS-U003]: 중단됨\n")
        return 2
    except Exception as exc:  # noqa: BLE001 - never leak a traceback by default
        if "--verbose" in argv:
            traceback.print_exc()
        return _emit_error(GSError(f"내부 오류: {exc}", code="GS-X001"), as_json=as_json)
