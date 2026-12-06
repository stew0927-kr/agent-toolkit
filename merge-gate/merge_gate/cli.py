"""Command line interface: check / isolate / eval."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import ConfigError, load_config
from .diff_guard import analyze, collect_diff
from .evalgate import freeze_evals, run_eval
from .evaluator import (
    TestSummary,
    check_done,
    evaluate,
    isolation_from_record,
    load_test_report,
    parse_test_output,
    summary_from_isolation,
)
from .gitutils import GitError
from .isolation import IsolationResult, run_in_place, run_isolated
from .scorecard import render_console, write_reports

EXIT_CODES = {"PASS": 0, "WARN": 10, "BLOCK": 20}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="merge-gate",
        description="테스트 통과가 아니라 '머지 가능성'을 판정하는 4겹 격리 검증 게이트",
    )
    parser.add_argument("--version", action="version", version="merge-gate 1.0.0")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="diff + 테스트 + 격리 + 완료 기준 종합 판정")
    check.add_argument("--repo", default=".", help="저장소 경로 (기본: 현재 디렉터리)")
    source = check.add_mutually_exclusive_group()
    source.add_argument("--staged", action="store_true", help="git diff --cached")
    source.add_argument("--range", dest="range_spec", help="git diff A..B")
    source.add_argument("--patch", dest="patch_path", help="저장된 unified diff 파일")
    source.add_argument("--paths", nargs="+", help="변경 파일 경로를 직접 지정")
    check.add_argument("--config", help="merge-gate.json 경로")
    check.add_argument("--content-root", help="--patch/--paths 파일 내용을 읽을 루트")
    check.add_argument("--test-command", help="격리 안에서 실행할 테스트 명령")
    check.add_argument("--test-report", help="외부에서 만든 테스트 결과 JSON")
    check.add_argument("--no-isolation", action="store_true", help="격리 없이 테스트 실행 (trustworthy=false)")
    check.add_argument("--isolation-report", help="기록된 격리 결과 JSON")
    check.add_argument(
        "--trust-report",
        action="store_true",
        help="--test-report/--isolation-report 파일을 신뢰해 trustworthy 산정에 포함 (기본: 판정만 반영)",
    )
    check.add_argument("--done-file", help="완료 선언 파일 (기본: DONE.md)")
    check.add_argument("--json", dest="json_path", help="JSON 리포트 저장 경로")
    check.add_argument("--markdown", dest="markdown_path", help="Markdown 리포트 저장 경로")
    check.add_argument("--quiet", action="store_true", help="콘솔 요약 출력 안 함")

    isolate = sub.add_parser("isolate", help="테스트 명령만 4겹 격리에서 실행")
    isolate.add_argument("--repo", default=".")
    isolate.add_argument("--test-command", required=True, help="실행할 명령")
    isolate.add_argument("--config")
    isolate.add_argument("--timeout", type=int, help="초 단위 제한 (기본 600)")
    isolate.add_argument("--watch", nargs="+", default=[], help="원본 변조 감시에 추가할 경로")
    isolate.add_argument("--keep-workdir", action="store_true", help="임시 작업 디렉터리 보존")
    isolate.add_argument("--json", dest="json_path")
    isolate.add_argument("--markdown", dest="markdown_path")
    isolate.add_argument("--quiet", action="store_true")

    ev = sub.add_parser("eval", help="동결 평가셋 일괄 평가")
    ev.add_argument("--evals", default="evals", help="평가셋 디렉터리 (기본: evals)")
    ev.add_argument("--json", dest="json_path")
    ev.add_argument("--markdown", dest="markdown_path")
    ev.add_argument("--freeze", action="store_true", help="FROZEN.json 재생성 (의도적 변경 시)")
    ev.add_argument("--strict", action="store_true", help="미해결 케이스가 있으면 exit 20")
    ev.add_argument("--quiet", action="store_true")

    sub.add_parser("version", help="버전 출력")
    return parser


def _error(message: str) -> None:
    print(f"merge-gate: {message}", file=sys.stderr)


def _load_isolation_report(path: str | Path, *, trusted: bool = False) -> IsolationResult | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read isolation report {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(
            f"isolation report must be a JSON object, got {type(data).__name__}: {path}"
        )
    if "executed" in data and not _truthy(data.get("executed")):
        return None
    if "status" in data and "executed" not in data:
        result = isolation_from_record(data)
        if result is not None:
            result.trusted = trusted
        return result
    record = {
        "status": "ok" if _truthy(data.get("ok")) else "contaminated",
        "layers": data.get("layers", {}),
        "violations": data.get("violations", []),
        "notes": data.get("notes", []),
    }
    result = isolation_from_record(record)
    if result is not None:
        result.returncode = data.get("returncode")
        result.stdout_tail = str(data.get("stdout_tail", ""))
        result.stderr_tail = str(data.get("stderr_tail", ""))
        command = data.get("command", [])
        result.command = [str(c) for c in command] if isinstance(command, list) else []
        result.trusted = trusted
    return result


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "ok"}
    return bool(value)


def cmd_check(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    config = load_config(args.config, repo)
    staged = args.staged or not any([args.staged, args.range_spec, args.patch_path, args.paths])
    changes, source = collect_diff(
        repo,
        staged=staged,
        range_spec=args.range_spec,
        patch_path=args.patch_path,
        paths=args.paths,
        config=config,
    )
    diff_report = analyze(
        changes,
        repo=repo,
        config=config,
        source=source,
        content_root=args.content_root,
    )

    trusted_reports = bool(args.trust_report)
    isolation: IsolationResult | None = None
    if args.test_report:
        tests = load_test_report(args.test_report, trusted=trusted_reports)
        if args.isolation_report:
            isolation = _load_isolation_report(args.isolation_report, trusted=trusted_reports)
        elif args.test_command:
            isolation = run_in_place(repo, args.test_command, config) if args.no_isolation else run_isolated(repo, args.test_command, config)
    elif args.test_command:
        isolation = run_in_place(repo, args.test_command, config) if args.no_isolation else run_isolated(repo, args.test_command, config)
        tests = summary_from_isolation(isolation)
    elif args.isolation_report:
        isolation = _load_isolation_report(args.isolation_report, trusted=trusted_reports)
        if isolation and isolation.returncode is not None:
            tests = parse_test_output(isolation.returncode, isolation.stdout_tail, isolation.stderr_tail)
            tests.trusted = trusted_reports
        else:
            tests = TestSummary(executed=False)
    else:
        tests = TestSummary(executed=False)

    done = check_done(repo, config, args.done_file)
    result = evaluate(
        repo=repo,
        config=config,
        diff_report=diff_report,
        test_summary=tests,
        isolation=isolation,
        done=done,
        source=source,
    )
    write_reports(result, args.json_path, args.markdown_path)
    if not args.quiet:
        render_console(result)
    return EXIT_CODES[result.verdict]


def _isolation_markdown(result: IsolationResult) -> str:
    lines = ["# merge-gate isolate", ""]
    lines.append(f"- 명령: `{' '.join(result.command)}`")
    lines.append(f"- returncode: {result.returncode} · 소요: {result.duration_s:.2f}s · ok: {result.ok}")
    lines.append(f"- 레이어: " + ", ".join(f"{k}={'OK' if v else 'FAIL'}" for k, v in result.layers.items()))
    if result.violations:
        lines.append("")
        lines.append("## 위반")
        for violation in result.violations:
            lines.append(f"- `{violation.get('code')}` {violation.get('path', '')}")
    if result.notes:
        lines.append("")
        lines.append("## 참고")
        for note in result.notes:
            lines.append(f"- {note}")
    return "\n".join(lines) + "\n"


def cmd_isolate(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    config = load_config(args.config, repo)
    result = run_isolated(
        repo,
        args.test_command,
        config,
        watch_paths=args.watch,
        keep_workdir=args.keep_workdir,
        timeout=args.timeout,
    )
    if args.json_path:
        path = Path(args.json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema": "merge-gate/isolation/v1", **result.to_dict()}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.markdown_path:
        path = Path(args.markdown_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_isolation_markdown(result), encoding="utf-8")
    if not args.quiet:
        print(f"merge-gate isolate  rc={result.returncode}  ok={str(result.ok).lower()}  layers={result.layers_verified}/4")
        for name, value in result.layers.items():
            print(f"  {name:<10} {'OK' if value else 'FAIL'}")
        for finding in result.findings:
            print(f"  - [{finding.severity}] {finding.code}: {finding.message} {finding.path or ''}")
    if result.returncode != 0 or not result.ok:
        return 20
    return 0 if result.all_layers_ok else 10


def cmd_eval(args: argparse.Namespace) -> int:
    if args.freeze:
        data = freeze_evals(args.evals)
        print(f"FROZEN.json updated: {len(data['cases'])} cases")
        return 0
    report = run_eval(args.evals)
    if args.json_path:
        path = Path(args.json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    if args.markdown_path:
        path = Path(args.markdown_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report.to_markdown(), encoding="utf-8")
    metrics = report.metrics
    if not args.quiet:
        print(
            f"merge-gate eval  cases={metrics['total']}  solved={metrics['solved_rate']:.0%}  "
            f"tests_passed={metrics['tests_passed_rate']:.0%}  merge_ready={metrics['merge_ready_rate']:.0%}  "
            f"trustworthy={metrics['trustworthy_rate']:.0%}  false_pass={metrics['false_pass_rate']:.0%}"
        )
        for case in report.cases:
            if not case.matched:
                print(f"  MISMATCH {case.id}: expected {case.expected}, got {case.actual} ({case.actual_codes})")
        if not report.frozen.get("verified"):
            print(f"  frozen: DRIFT ({len(report.frozen.get('drift', []))} items)")
    accuracy = metrics["verdict_accuracy"]
    all_solved = metrics["solved"] == metrics["total"]
    if args.strict and not all_solved:
        return 20
    if accuracy >= 0.9999 and all_solved and report.frozen.get("verified"):
        return 0
    if accuracy >= 0.8:
        return 10
    return 20


def main(argv: list[str] | None = None) -> int:
    # Windows 기본 파이프 인코딩(cp1252 등)에서 한글 도움말·리포트가 죽지 않게 한다.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "version":
            print("merge-gate 1.0.0")
            return 0
        if args.command == "check":
            return cmd_check(args)
        if args.command == "isolate":
            return cmd_isolate(args)
        if args.command == "eval":
            return cmd_eval(args)
        parser.error(f"unknown command: {args.command}")
        return 2
    except ConfigError as exc:
        _error(str(exc))
        return 2
    except GitError as exc:
        _error(str(exc))
        return 3
    except OSError as exc:
        _error(str(exc))
        return 3
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        # A malformed report or eval fixture must end with a clean code, not a
        # traceback that looks like a gate crash.
        _error(f"internal error: {type(exc).__name__}: {exc}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
