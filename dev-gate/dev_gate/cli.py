"""argparse CLI(§7). `python dev-gate/dg.py <명령>` 또는 `python -m dev_gate <명령>`."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .errors import DGError
from .errors import default_exit_style


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dev-gate",
        description="동결-격리 개발 루프 게이트 — py-codegraph·exec-critic·merge-gate를 하나의 판정으로",
    )
    parser.add_argument("--version", action="version", version="dev-gate " + __version__)
    parser.add_argument("--config", help="dev-gate.json 경로(기본 ./dev-gate.json, 없으면 기본값)")
    parser.add_argument("--tool", action="append", default=[], metavar="NAME=PATH",
                        help="도구 경로 지정(반복 가능)")
    parser.add_argument("--verbose", action="store_true", help="하위 호출을 stderr로 남긴다")
    sub = parser.add_subparsers(dest="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS,
                        help="dev-gate.json 경로(명령 뒤에 와도 된다)")
    common.add_argument("--tool", action="append", default=argparse.SUPPRESS,
                        metavar="NAME=PATH", help="도구 경로 지정(명령 뒤에 와도 된다)")
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS,
                        help="하위 호출을 stderr로 남긴다")
    common.add_argument("--repo", default=argparse.SUPPRESS, help="저장소 루트(기본 .)")

    check = sub.add_parser("check", help="변경 하나를 판정한다", parents=[common])
    check.add_argument("--mode", choices=["full", "ci", "fast"], required=True)
    check.add_argument("--base")
    check.add_argument("--bundle")
    check.add_argument("--attempt")
    check.add_argument("--exit-style", choices=["plain", "ci", "hook"])
    check.add_argument("--max-lines", type=int)
    check.add_argument("--pr-branch")
    check.add_argument("--pr-labels")
    check.add_argument("--json", dest="json_path")
    check.add_argument("--markdown", dest="markdown_path")
    check.add_argument("--out-dir", default="dg-out")
    check.add_argument("--deadline", type=float, dest="deadline_s")
    check.add_argument("--state-dir")


    doctor = sub.add_parser("doctor", help="환경·설정·도구 배선을 점검한다", parents=[common])
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--strict", action="store_true")


    selftest = sub.add_parser("selftest", help="내장 가짜 도구로 S01~S12를 확인한다", parents=[common])
    selftest.add_argument("--only", action="append", default=[])
    selftest.add_argument("--keep", action="store_true")
    selftest.add_argument("--json", action="store_true")

    explain = sub.add_parser("explain", help="지난 판정의 근거를 사람 말로 보여 준다", parents=[common])
    explain.add_argument("--report")
    explain.add_argument("--check")
    explain.add_argument("--aggregate")
    explain.add_argument("--markdown")

    return parser


def _tool_overrides(values) -> dict:
    overrides = {}
    for item in values or []:
        name, sep, path = str(item).partition("=")
        if not sep or not name or not path:
            raise DGError("--tool은 NAME=PATH 형식이어야 한다: %r" % (item,), code="DG-U030")
        overrides[name] = path
    return overrides


def main(argv=None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    for name, fallback in (("repo", "."), ("config", None), ("tool", []), ("verbose", False)):
        if not hasattr(args, name):
            setattr(args, name, fallback)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    try:
        if args.command == "check":
            from .collect import run_check

            result = run_check(
                repo=args.repo,
                mode=args.mode,
                base=args.base,
                bundle=args.bundle,
                attempt=args.attempt,
                exit_style=args.exit_style or default_exit_style(args.mode),
                json_path=args.json_path,
                markdown_path=args.markdown_path,
                out_dir=args.out_dir,
                deadline_s=args.deadline_s,
                max_lines=args.max_lines,
                pr_branch=args.pr_branch,
                pr_labels=args.pr_labels,
                tools_overrides=_tool_overrides(args.tool),
                config_path=args.config,
                state_dir=args.state_dir,
                verbose=args.verbose,
            )
            if args.json_path == "-":
                # `--json -`는 stdout 한 줄 JSON이 결과다.
                pass
            return result.exit_code
        if args.command == "doctor":
            from .doctor import run_doctor

            return run_doctor(repo=args.repo, as_json=args.json, strict=args.strict,
                              config_path=args.config,
                              tools_overrides=_tool_overrides(args.tool), verbose=args.verbose)
        if args.command == "selftest":
            from .selftest import run_selftest

            return run_selftest(only=args.only, keep=args.keep, as_json=args.json)
        if args.command == "explain":
            from .explain import run_explain

            return run_explain(report=args.report, check=args.check,
                               aggregate=args.aggregate, markdown=args.markdown)
    except DGError as exc:
        sys.stderr.write("error [%s]: %s\n" % (exc.code, exc.message))
        return 2
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    parser.error("unknown command: %s" % args.command)
    return 2
