"""CLI (PLAN §8). Exit codes: 0 PASS · 11 REVIEW · 10 content · 20 format · 30 schema · 40 usage · 50 internal."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .codes import explain
from .errors import OutputGuardError, Severity, Stage
from .gate import check
from .jsonio import dumps, load_json_file, read_text, sha256_bytes, sha256_text
from .options import DEFAULTS
from .report import build_report, render_markdown, render_table
from .schemacompile import audit_schema, compile_schema


def _add_common(parser):
    parser.add_argument("--config", help="output-guard.json 옵션 파일")
    parser.add_argument("--json", dest="json_path", help="JSON 리포트 저장 경로")
    parser.add_argument("--markdown", help="Markdown 리포트 저장 경로")
    parser.add_argument("--no-timestamp", action="store_true", default=None)
    parser.add_argument("--format", dest="output_format", choices=["table", "json"], default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="output-guard", description="모델 출력 JSON 게이트")
    parser.add_argument("--version", action="version", version=f"output-guard {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_check = sub.add_parser("check", help="1·2·3단 통합 게이트")
    p_check.add_argument("--schema", required=True)
    p_check.add_argument("--input", dest="input_path", required=True)
    p_check.add_argument("--source", action="append", default=None)
    p_check.add_argument("--encoding", default=None)
    p_check.add_argument("--source-format", choices=["text", "html", "markdown"], default=None)
    p_check.add_argument("--claims", default=None)
    p_check.add_argument("--contract", default=None)
    p_check.add_argument("--strict", action="store_true", default=None)
    p_check.add_argument("--fail-on", choices=["error", "warn"], default=None)
    p_check.add_argument("--no-crosscheck", action="store_true", default=None)
    p_check.add_argument("--no-contract", action="store_true", default=None)
    p_check.add_argument("--allow-incomplete", action="store_true", default=None)
    p_check.add_argument("--require-contract", action="store_true", default=None)
    p_check.add_argument("--require-claims", action="store_true", default=None)
    p_check.add_argument("--stop-on-first", action="store_true", default=None)
    p_check.add_argument("--max-issues", type=int, default=None)
    p_check.add_argument("--now", default=None)
    p_check.add_argument("--tz", default=None)
    p_check.add_argument("--amount-tolerance", default=None)
    p_check.add_argument("--rounding", choices=["none", "half-up", "half-even"], default=None)
    p_check.add_argument("--precision", type=int, default=None)
    p_check.add_argument("--date-granularity", choices=["day", "minute", "month"], default=None)
    p_check.add_argument("--date-order", choices=["mdy", "dmy"], default=None)
    p_check.add_argument("--century-pivot", type=int, default=None)
    p_check.add_argument("--range-policy", choices=["endpoint", "within", "reject"], default=None)
    p_check.add_argument("--negation-window", type=int, default=None)
    p_check.add_argument("--lenient", action="store_true", default=None)
    p_check.add_argument("--compat", choices=["none", "openapi"], default=None)
    p_check.add_argument("--allow-risky-pattern", action="store_true", default=None)
    p_check.add_argument("--max-pattern-input", type=int, default=None)
    p_check.add_argument("--format-check", action="store_true", default=None)
    p_check.add_argument("--check-weekday", action="store_true", default=None)
    p_check.add_argument("--report-unused", action="store_true", default=None)
    p_check.add_argument("--ignore-unknown-keywords", action="store_true", default=None)
    p_check.add_argument("--max-source-bytes", type=int, default=None)
    _add_common(p_check)

    p_validate = sub.add_parser("validate", help="1단만")
    p_validate.add_argument("--schema", required=True)
    p_validate.add_argument("--input", dest="input_path", required=True)
    p_validate.add_argument("--lenient", action="store_true", default=None)
    p_validate.add_argument("--compat", choices=["none", "openapi"], default=None)
    p_validate.add_argument("--format-check", action="store_true", default=None)
    _add_common(p_validate)

    p_cross = sub.add_parser("crosscheck", help="2단만")
    p_cross.add_argument("--source", action="append", required=True)
    p_cross.add_argument("--input", dest="input_path", required=True)
    p_cross.add_argument("--schema", default=None)
    p_cross.add_argument("--claims", default="auto")
    p_cross.add_argument("--encoding", default=None)
    p_cross.add_argument("--source-format", choices=["text", "html", "markdown"], default=None)
    p_cross.add_argument("--now", default=None)
    p_cross.add_argument("--tz", default=None)
    p_cross.add_argument("--date-granularity", choices=["day", "minute", "month"], default=None)
    p_cross.add_argument("--negation-window", type=int, default=None)
    _add_common(p_cross)

    p_contract = sub.add_parser("contract", help="3단만")
    p_contract.add_argument("--contract", required=True)
    p_contract.add_argument("--input", dest="input_path", required=True)
    _add_common(p_contract)

    p_audit = sub.add_parser("schema-audit", help="provider가 버리는 제약 감사")
    p_audit.add_argument("--schema", required=True)
    p_audit.add_argument("--provider", choices=["gemini", "openai", "none"], default="none")
    p_audit.add_argument("--compat", choices=["none", "openapi"], default=None)
    _add_common(p_audit)

    p_explain = sub.add_parser("explain", help="실패 코드 설명")
    p_explain.add_argument("code")
    p_explain.add_argument("--json", dest="json_path", default=None)

    p_selftest = sub.add_parser("selftest", help="동결 코퍼스 실행")
    p_selftest.add_argument("--evals", default="evals/cases")
    p_selftest.add_argument("--frozen", default=None)
    p_selftest.add_argument("--json", dest="json_path", default=None)
    p_selftest.add_argument("--verbose", action="store_true")
    p_selftest.add_argument("--no-timestamp", action="store_true", default=None)

    sub.add_parser("version", help="버전")
    return parser


def _read_input(path: str, encoding: str = "auto", *, used: list | None = None):
    if path == "-":
        from .jsonio import MAX_INPUT_BYTES, decode_bytes, loads_strict

        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise OutputGuardError("OG406", f"stdin이 상한({MAX_INPUT_BYTES} bytes)을 넘었습니다")
        text, decoded = decode_bytes(data, encoding)
        if used is not None:
            used.append(decoded)
        return loads_strict(text, name="stdin")
    if used is not None:
        text, decoded = read_text(path, encoding=encoding)
        used.append(decoded)
        from .jsonio import loads_strict

        return loads_strict(text, name=path)
    return load_json_file(path, encoding=encoding)


def _read_sources(paths, encoding: str = "auto", *, used: list | None = None):
    out = []
    for path in paths or []:
        text, decoded = read_text(path, encoding=encoding)
        if used is not None:
            used.append(decoded)
        out.append(text)
    return out


def _load_config(path: str | None) -> dict:
    if not path:
        return {}
    data = load_json_file(path)
    if isinstance(data, dict) and isinstance(data.get("options"), dict):
        return dict(data["options"])
    if isinstance(data, dict):
        return dict(data)
    raise OutputGuardError("OG407", "설정 파일은 객체여야 합니다")


def _options_from_args(args, config: dict) -> dict:
    options = dict(config)
    for key, value in vars(args).items():
        if key in DEFAULTS and value is not None:
            options[key] = value
    return options


def _meta_from_paths(schema_path=None, input_path=None, source_paths=None, options=None):
    options = options or {}
    inputs = {}
    if schema_path:
        try:
            with open(schema_path, "rb") as fh:
                data = fh.read()
            inputs["schema"] = {"path": schema_path, "sha256": sha256_bytes(data), "bytes": len(data)}
        except OSError:
            inputs["schema"] = {"path": schema_path}
    if input_path and input_path != "-":
        try:
            with open(input_path, "rb") as fh:
                data = fh.read()
            inputs["input"] = {"path": input_path, "sha256": sha256_bytes(data), "bytes": len(data)}
        except OSError:
            inputs["input"] = {"path": input_path}
    if source_paths:
        entries = []
        for path in source_paths:
            try:
                text, used = read_text(path, encoding=(options.get("encoding") or "auto"))
                entries.append({"path": path, "sha256": sha256_text(text),
                                "bytes": len(text.encode("utf-8")), "encoding": used})
            except OutputGuardError:
                entries.append({"path": path})
        inputs["sources"] = entries
    return {"inputs": inputs}


def _emit(verdict, args, meta, options, claims_source=None):
    report = build_report(verdict, meta=meta, options=options, claims_source=claims_source)
    output_format = getattr(args, "output_format", None) or "table"
    if output_format == "json":
        print(dumps(report))
    else:
        print(render_table(verdict, meta=meta, report=report,
                           max_issues=int(options.get("max_issues", 200))))
    # A report path that cannot be written must not turn a BLOCKED verdict
    # into "internal error" (exit 50): keep the verdict's exit code.
    for target, payload in (
        (getattr(args, "json_path", None), dumps(report)),
        (getattr(args, "markdown", None), render_markdown(verdict, meta=meta, report=report)),
    ):
        if not target:
            continue
        try:
            with open(target, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
        except OSError as exc:
            sys.stderr.write(f"output-guard: 리포트를 저장하지 못했습니다: {target} ({exc})\n")
    return verdict.exit_code


def _cmd_check(args) -> int:
    config = _load_config(args.config)
    options = _options_from_args(args, config)
    # 옵션 값 검증(OG407)을 파일 읽기 전에: 잘못된 --encoding이 OG401로 둔갑하지 않게.
    from .options import normalize as _normalize_options
    _normalize_options(options)
    if options.get("no_contract"):
        contract = None
    else:
        contract = load_json_file(args.contract) if args.contract else None
    claims = None
    if args.claims and args.claims not in ("auto", "none"):
        claims = load_json_file(args.claims)
        options["require_claims"] = True
    elif args.claims == "auto":
        options["claims"] = "auto"
    elif args.claims == "none":
        options["claims"] = "none"
    encoding_used: list = []
    sources = _read_sources(args.source, options.get("encoding") or "auto", used=encoding_used)
    meta = _meta_from_paths(args.schema, args.input_path, args.source, options)
    document = _read_input(args.input_path, options.get("encoding") or "auto", used=encoding_used)
    if (options.get("encoding") in (None, "auto")) and encoding_used:
        options["_encoding_used"] = sorted(set(encoding_used))
    verdict = check(schema=load_json_file(args.schema), document=document,
                    source_text=(sources if sources else None),
                    claims=claims, contract=contract, options=options)
    claims_source = None
    values = verdict.stages.get(Stage.VALUES)
    if values is not None:
        claims_source = values.stats.get("claims_source")
    return _emit(verdict, args, meta, options, claims_source)


def _cmd_validate(args) -> int:
    config = _load_config(args.config)
    options = _options_from_args(args, config)
    from .schema import validate_document
    from .schemacompile import compile_schema

    schema = load_json_file(args.schema)
    document = _read_input(args.input_path, options.get("encoding") or "auto")
    compiled = compile_schema(schema, options)
    issues = list(compiled.issues)
    if compiled.ok:
        issues.extend(validate_document(compiled, document, options).issues)
    from .errors import StageResult, Verdict

    result = StageResult.make(Stage.SCHEMA, issues, compiled.stats)
    decision, exit_code = ("BLOCKED", 30) if any(
        i.code in ("OG140", "OG141", "OG142", "OG143") for i in issues) else (
        ("BLOCKED", 20) if result.status == "fail" else ("PASS", 0))
    verdict = Verdict(decision=decision, exit_code=exit_code,
                      stages={Stage.SCHEMA: result,
                              Stage.VALUES: StageResult.skipped(Stage.VALUES, "validate"),
                              Stage.CONTRACT: StageResult.skipped(Stage.CONTRACT, "validate")})
    return _emit(verdict, args, _meta_from_paths(args.schema, args.input_path), options)


def _cmd_crosscheck(args) -> int:
    config = _load_config(args.config)
    options = _options_from_args(args, config)
    from .claims import Claim, infer_claims, parse_claims
    from .crosscheck import build_sources, crosscheck_document
    from .errors import StageResult, Verdict
    from .options import normalize as normalize_options

    opts = normalize_options(options)
    document = _read_input(args.input_path, opts.get("encoding") or "auto")
    schema = load_json_file(args.schema) if args.schema else None
    if args.claims == "auto":
        claims = infer_claims(document, schema, opts)
        claim_source = "auto"
    elif args.claims == "none":
        claims = []
        claim_source = "none"
    else:
        claims = parse_claims(load_json_file(args.claims), origin="file")
        claim_source = "file"
    sources = build_sources(_read_sources(args.source, opts.get("encoding") or "auto"), opts)
    if not sources:
        raise OutputGuardError("OG404", "원문이 비었습니다")
    result = crosscheck_document(document, claims, sources, opts)
    result.stats["claims_source"] = claim_source
    review = [i.code for i in result.issues if i.severity is Severity.REVIEW]
    if result.status == "fail":
        decision, exit_code = "BLOCKED", 10
    elif result.status == "review":
        decision, exit_code = "REVIEW", 11
    elif opts.get("fail_on") == "warn" and result.status == "warn":
        decision, exit_code = "BLOCKED", 10
    else:
        decision, exit_code = "PASS", 0
    verdict = Verdict(decision=decision, exit_code=exit_code,
                      stages={Stage.SCHEMA: StageResult.skipped(Stage.SCHEMA, "crosscheck"),
                              Stage.VALUES: result,
                              Stage.CONTRACT: StageResult.skipped(Stage.CONTRACT, "crosscheck")},
                      review={"required": decision == "REVIEW", "reasons": sorted(set(review))})
    return _emit(verdict, args, _meta_from_paths(None, args.input_path, args.source), opts, claim_source)


def _cmd_contract(args) -> int:
    config = _load_config(args.config)
    options = _options_from_args(args, config)
    from .contract import contract_check
    from .errors import StageResult, Verdict
    from .options import normalize as normalize_options

    opts = normalize_options(options)
    document = _read_input(args.input_path)
    result = contract_check(document=document, contract=load_json_file(args.contract), options=opts)
    decision, exit_code = ("BLOCKED", 10) if result.status == "fail" else (
        ("REVIEW", 11) if result.status == "review" else ("PASS", 0))
    verdict = Verdict(decision=decision, exit_code=exit_code,
                      stages={Stage.SCHEMA: StageResult.skipped(Stage.SCHEMA, "contract"),
                              Stage.VALUES: StageResult.skipped(Stage.VALUES, "contract"),
                              Stage.CONTRACT: result})
    return _emit(verdict, args, _meta_from_paths(None, args.input_path), opts)


def _cmd_schema_audit(args) -> int:
    config = _load_config(args.config)
    options = _options_from_args(args, config)
    schema = load_json_file(args.schema)
    compiled = compile_schema(schema, options)
    audit = audit_schema(compiled, args.provider or "none")
    lines = [f"{args.provider} 제약 감사 — {args.schema}"]
    lines.append("  강제됨        " + ", ".join(sorted(audit["enforced"])) or "  강제됨        (없음)")
    dropped = audit["dropped"]
    if dropped:
        lines.append(f"  버려짐(위험)  " + ", ".join(f"{k} ×{len(v)}" for k, v in sorted(dropped.items())))
        for keyword, locations in sorted(dropped.items()):
            for location in locations:
                lines.append(f"               {keyword} {location}")
    rejected = audit["rejected"]
    if rejected:
        lines.append("  거부됨        " + ", ".join(f"{k} ×{len(v)}" for k, v in sorted(rejected.items())))
    if dropped:
        lines.append(f"  → {audit['dropped_total']}개 제약이 API에서 조용히 사라집니다. 로컬 1단 검증을 반드시 함께 쓰세요.")
    for issue in compiled.issues:
        lines.append(f"  [{issue.severity.value}] {issue.code} {issue.pointer} {issue.message}")
    text = "\n".join(lines)
    if getattr(args, "output_format", None) == "json" or getattr(args, "json_path", None):
        payload = {"schema": args.schema, **{k: audit[k] for k in ("provider", "enforced", "dropped", "rejected", "dropped_total")},
                   "issues": [i.to_dict() for i in compiled.issues]}
        if getattr(args, "json_path", None):
            with open(args.json_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(dumps(payload))
        if getattr(args, "output_format", None) == "json":
            print(dumps(payload))
            return 0
    print(text)
    return 30 if not compiled.ok else 0


def _cmd_explain(args) -> int:
    info = explain(args.code)
    if info["title"] == args.code:
        print(f"{args.code}: 등록되지 않은 코드입니다.", file=sys.stderr)
        return 40
    text = (f"{info['code']} [{info['stage']}/{info['severity']}] {info['title']}\n"
            f"  왜: {info['why']}\n  처방: {info['fix']}")
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(dumps(info))
    print(text)
    return 0


def _cmd_selftest(args) -> int:
    from .selftest import run_corpus

    report = run_corpus(args.evals, args.frozen, verbose=args.verbose)
    print(report["summary_text"])
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(dumps(report["report"]))
    return 0 if report["ok"] else 10


def main(argv=None) -> int:
    # Windows 기본 파이프 인코딩(cp1252 등)에서 한글 리포트가 죽지 않게 한다.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help/--version
        return int(exc.code or 0)
    if not args.command:
        parser.print_help()
        return 0
    try:
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "crosscheck":
            return _cmd_crosscheck(args)
        if args.command == "contract":
            return _cmd_contract(args)
        if args.command == "schema-audit":
            return _cmd_schema_audit(args)
        if args.command == "explain":
            return _cmd_explain(args)
        if args.command == "selftest":
            return _cmd_selftest(args)
        if args.command == "version":
            print(f"output-guard {__version__}")
            return 0
        parser.print_help()
        return 0
    except OutputGuardError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"OG501: 내부 예외: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 50


if __name__ == "__main__":
    sys.exit(main())
