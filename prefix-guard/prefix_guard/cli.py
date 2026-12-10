"""CLI (§11) — argparse·7개 서브커맨드·종료 코드."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import __version__
from .audit import ARGS_KEYS, AuditReader, AuditWriter, args_fingerprint, iso_z, run_id, utcnow
from .canon import fingerprints, render
from .compare import compare_pair, locate
from .errors import (EXIT_GATE, EXIT_OK, EXIT_SIGINT, InputError, InternalError,
                     PrefixGuardError, StoreError, UsageError, exit_code_for)
from .lint import (RECORD_RULES, RULES, RuleConfig, apply_rules, compile_extra_patterns,
                   filter_for_display, lint_pair, lint_snapshot)
from .loss import estimate_loss
from .models import (AnalysisResult, Cause, Gate, InputStats, PairVerdict, Policy,
                     Provider, RENDER_VERSION, Reconciliation, Severity, Snapshot,
                     SourceRef, Totals, gate_reasons)
from .pricing import NANO_PER_USD, PriceTable, nano_to_usd_text
from .report import (analysis_to_dict, render_analysis_md, render_analysis_text,
                     render_report_md, render_report_text, summarize)
from .snapshot import (LineReader, ParseLimits, StreamStats, hash_stream,
                       iter_snapshots, open_binary, parse_line, parse_ts)
from .textsafe import escape_control
from .tokens import counts as count_chars, estimate_from_counts, estimate_tokens

GLOBAL = (
    ("--json", dict(action="store_true")),
    ("--quiet", dict(action="store_true")),
    ("--no-color", dict(action="store_true")),
    ("--include-snippets", dict(action="store_true")),
    ("--debug", dict(action="store_true")),
)

WARNING_LABELS = {
    "PG-W001": "프로바이더를 판정하지 못한 요청",
    "PG-W002": "naive ts를 시간대 가정으로 해석",
    "PG-W003": "세션을 재정렬",
    "PG-W004": "손상/무효 레코드를 건너뜀",
    "PG-W005": "단가 없는 모델",
    "PG-W006": "finding 억제",
    "PG-W007": "최소 토큰 기본값(1,024)을 가정",
    "PG-W008": "JSON 중복 키",
    "PG-W009": "role 없는 메시지",
    "PG-W010": "input을 메시지 배열로 볼 수 없음",
    "PG-W011": "usage 불일치(집계 제외)",
    "PG-W012": "미지 최상위 키를 무시함",
}


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is None:
            continue
        try:
            if stream is sys.stdin:
                reconf(encoding="utf-8", errors="replace")
            else:
                reconf(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:      # argparse 오류를 exit 1로 통일
        raise UsageError("%s (도움말: %s --help)" % (message, self.prog), code="PG-U001")


def _add_global(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    for flag, kw in GLOBAL:
        parser.add_argument(flag, default=argparse.SUPPRESS if suppress else False, **kw)


def _comma(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or ():
        for item in str(value).split(","):
            item = item.strip()
            if item:
                out.append(item)
    return out


def _pairs(values: Sequence[str] | None, *, name: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for value in values or ():
        if "=" not in str(value):
            raise UsageError("%s는 NAME=VALUE 형식입니다: %s" % (name, value), code="PG-U004")
        key, raw = str(value).split("=", 1)
        key = key.strip()
        if not key:
            raise UsageError("%s의 키가 비어 있습니다" % name, code="PG-U004")
        out[key] = raw.strip()
    return out


def _num(value: Any, *, name: str, minimum: float | None = None,
         integer: bool = True) -> Any:
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise UsageError("%s가 숫자가 아닙니다: %r" % (name, value), code="PG-U004")
    if minimum is not None and number < minimum:
        raise UsageError("%s는 %s 이상이어야 합니다" % (name, minimum), code="PG-U004")
    return number


def _validate_numbers(ns: argparse.Namespace) -> None:
    """수치 인자를 한 곳에서 검증한다(감사 N7) — NaN/inf/음수를 사용 오류(exit 1)로."""
    def finite(name: str, *, minimum: float | None = None,
               maximum: float | None = None, strict: bool = False) -> None:
        value = getattr(ns, name, None)
        if value is None:
            return
        label = "--" + name.replace("_", "-")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise UsageError("%s가 숫자가 아닙니다: %r" % (label, value), code="PG-U004")
        if not math.isfinite(number):
            raise UsageError("%s는 유한수여야 합니다: %r" % (label, value), code="PG-U004")
        if minimum is not None:
            if strict and number <= minimum:
                raise UsageError("%s는 %s보다 커야 합니다" % (label, minimum), code="PG-U004")
            if not strict and number < minimum:
                raise UsageError("%s는 %s 이상이어야 합니다" % (label, minimum), code="PG-U004")
        if maximum is not None and number > maximum:
            raise UsageError("%s는 %s 이하여야 합니다" % (label, maximum), code="PG-U004")

    finite("chars_per_token", minimum=0.0, strict=True)
    finite("min_hit_rate", minimum=0.0, maximum=1.0)
    for name in ("ttl", "max_skip", "verify_every", "a_index", "b_index", "unified"):
        finite(name, minimum=0.0)
    for name in ("min_tokens", "max_findings_per_rule", "top", "max_records",
                 "max_line_bytes", "max_tools", "max_messages", "max_sessions",
                 "max_session_bytes"):
        finite(name, minimum=1.0)


# ------------------------------------------------------------------ 파서

def build_parser() -> _ArgumentParser:
    parser = _ArgumentParser(prog="prefix-guard",
                             description="프롬프트 캐시 접두사 지문·분기·손실 분석기 (offline)")
    _add_global(parser, suppress=False)
    parser.add_argument("--format", choices=("text", "md", "json"), default="text")
    parser.add_argument("--version", action="store_true", dest="show_version")
    sub = parser.add_subparsers(dest="command")

    # ---- analyze
    an = sub.add_parser("analyze", help="스냅샷 JSONL을 분석한다")
    _add_global(an, suppress=True)
    an.add_argument("input")
    an.add_argument("--format", choices=("text", "md", "json"), default=argparse.SUPPRESS)
    an.add_argument("--audit")
    an.add_argument("--out")
    an.add_argument("--session")
    an.add_argument("--from", dest="from_ts")
    an.add_argument("--to", dest="to_ts")
    an.add_argument("--default-session")
    an.add_argument("--repair-order", action="store_true")
    an.add_argument("--allow-empty", action="store_true")
    an.add_argument("--strict-schema", action="store_true")
    an.add_argument("--allow-large", action="store_true")
    an.add_argument("--allow-symlink-out", action="store_true")
    an.add_argument("--normalize-nfc", action="store_true")
    an.add_argument("--on-invalid", choices=("fail", "skip"), default="fail")
    an.add_argument("--max-skip", type=int)
    an.add_argument("--max-line-bytes", type=int, default=8 * 1024 * 1024)
    an.add_argument("--max-tools", type=int, default=512)
    an.add_argument("--max-messages", type=int, default=10_000)
    an.add_argument("--max-sessions", type=int, default=20_000)
    an.add_argument("--max-session-bytes", type=int, default=64 * 1024 * 1024)
    an.add_argument("--assume-tz", default="UTC")
    an.add_argument("--usage-format", choices=("auto", "openai", "anthropic"), default="auto")
    an.add_argument("--prices")
    an.add_argument("--strict-prices", action="store_true")
    an.add_argument("--chars-per-token", type=float)
    an.add_argument("--min-tokens", type=int)
    an.add_argument("--min-tokens-model", action="append")
    an.add_argument("--ttl", type=int)
    an.add_argument("--settings-ignore", action="append")
    an.add_argument("--verify-every", type=int, default=50)
    an.add_argument("--collect-verdicts", action="store_true")
    an.add_argument("--no-report", action="store_true")
    an.add_argument("--disable", action="append")
    an.add_argument("--enable", action="append")
    an.add_argument("--severity", dest="severity", action="append")
    an.add_argument("--max-findings-per-rule", type=int, default=50)
    an.add_argument("--min-severity", choices=("error", "warning", "info"), default="info")
    an.add_argument("--rules-file")
    an.add_argument("--fail-on", choices=("error", "warning", "info", "never"), default="error")
    an.add_argument("--max-loss-usd")
    an.add_argument("--min-hit-rate", type=float)

    # ---- lint
    li = sub.add_parser("lint", help="요청 조립을 린트한다")
    _add_global(li, suppress=True)
    li.add_argument("input", nargs="?")
    li.add_argument("--list-rules", action="store_true")
    li.add_argument("--rule", action="append")
    li.add_argument("--on-invalid", choices=("fail", "skip"), default="fail")
    li.add_argument("--max-skip", type=int)
    li.add_argument("--max-line-bytes", type=int, default=8 * 1024 * 1024)
    li.add_argument("--max-tools", type=int, default=512)
    li.add_argument("--max-messages", type=int, default=10_000)
    li.add_argument("--allow-large", action="store_true")
    li.add_argument("--strict-schema", action="store_true")
    li.add_argument("--normalize-nfc", action="store_true")
    li.add_argument("--prices")
    li.add_argument("--chars-per-token", type=float)
    li.add_argument("--min-tokens", type=int)
    li.add_argument("--min-tokens-model", action="append")
    li.add_argument("--assume-tz", default="UTC")
    li.add_argument("--usage-format", choices=("auto", "openai", "anthropic"), default="auto")
    li.add_argument("--disable", action="append")
    li.add_argument("--enable", action="append")
    li.add_argument("--severity", dest="severity", action="append")
    li.add_argument("--max-findings-per-rule", type=int, default=50)
    li.add_argument("--min-severity", choices=("error", "warning", "info"), default="info")
    li.add_argument("--rules-file")
    li.add_argument("--fail-on", choices=("error", "warning", "info", "never"), default="error")
    li.add_argument("--max-loss-usd")
    li.add_argument("--min-hit-rate", type=float)

    # ---- diff
    di = sub.add_parser("diff", help="두 요청의 접두를 비교한다(깨지면 exit 3)")
    _add_global(di, suppress=True)
    di.add_argument("a")
    di.add_argument("b")
    di.add_argument("--a-index", type=int, default=1)
    di.add_argument("--b-index", type=int, default=1)
    di.add_argument("--unified", type=int, nargs="?", const=3, default=None)
    di.add_argument("--raw", action="store_true")
    di.add_argument("--no-gate", action="store_true")
    di.add_argument("--prices")
    di.add_argument("--chars-per-token", type=float)
    di.add_argument("--min-tokens", type=int)
    di.add_argument("--min-tokens-model", action="append")
    di.add_argument("--ttl", type=int)
    di.add_argument("--settings-ignore", action="append")
    di.add_argument("--assume-tz", default="UTC")
    di.add_argument("--normalize-nfc", action="store_true")
    di.add_argument("--strict-schema", action="store_true")

    # ---- report
    re_ = sub.add_parser("report", help="감사 로그를 집계한다")
    _add_global(re_, suppress=True)
    re_.add_argument("audits", nargs="+")
    re_.add_argument("--format", choices=("text", "md", "json"), default=argparse.SUPPRESS)
    re_.add_argument("--out")
    re_.add_argument("--since")
    re_.add_argument("--until")
    re_.add_argument("--by", choices=("cause", "session", "model", "day"))
    re_.add_argument("--top", type=int, default=10)
    re_.add_argument("--include-partial", action="store_true")
    re_.add_argument("--no-dedupe", action="store_true")
    re_.add_argument("--max-records", type=int, default=2_000_000)
    re_.add_argument("--skip-corrupt", action="store_true")
    re_.add_argument("--max-skip", type=int)
    re_.add_argument("--allow-symlink-out", action="store_true")

    # ---- selftest / doctor / version
    st = sub.add_parser("selftest", help="S01~S05 자기검사")
    _add_global(st, suppress=True)
    st.add_argument("--verbose", action="store_true")
    st.add_argument("--tmp-dir")

    dr = sub.add_parser("doctor", help="D01~D14 환경·계약 검사")
    _add_global(dr, suppress=True)
    dr.add_argument("--tmp-dir")
    dr.add_argument("--prices")

    sub.add_parser("version", help="버전을 출력한다")
    return parser


# ------------------------------------------------------------------ 정책

def default_namespace() -> argparse.Namespace:
    """테스트·selftest가 쓰는 기본 Namespace(analyze 기본값과 같다)."""
    ns = build_parser().parse_args(["analyze", "-"])
    return ns


def _policy(ns: argparse.Namespace) -> Policy:
    extra_ignored = frozenset(_comma(getattr(ns, "settings_ignore", None)))
    base = Policy()
    min_model: dict[str, int] = {}
    for key, raw in _pairs(getattr(ns, "min_tokens_model", None),
                          name="--min-tokens-model").items():
        min_model[key] = int(_num(raw, name="--min-tokens-model", minimum=1))
    return replace(base,
                   min_tokens=getattr(ns, "min_tokens", None),
                   min_tokens_model=min_model,
                   chars_per_token=getattr(ns, "chars_per_token", None),
                   ttl_sec=getattr(ns, "ttl", None),
                   settings_ignored=base.settings_ignored | extra_ignored,
                   assume_tz=getattr(ns, "assume_tz", "UTC") or "UTC",
                   normalize_nfc=bool(getattr(ns, "normalize_nfc", False)))


def _gate(ns: argparse.Namespace) -> Gate:
    fail_on_raw = getattr(ns, "fail_on", "error") or "error"
    fail_on = None if fail_on_raw == "never" else Severity(fail_on_raw)
    max_loss = getattr(ns, "max_loss_usd", None)
    max_loss_nano = None
    if max_loss not in (None, ""):
        try:
            from decimal import Decimal
            max_loss_nano = int((Decimal(str(max_loss)) * Decimal(NANO_PER_USD))
                                .to_integral_value())
        except Exception:
            raise UsageError("--max-loss-usd가 숫자가 아닙니다: %r" % (max_loss,),
                             code="PG-U004")
        if max_loss_nano < 0:
            raise UsageError("--max-loss-usd는 0 이상이어야 합니다", code="PG-U004")
    return Gate(fail_on=fail_on, max_loss_nano=max_loss_nano,
                min_hit_rate=getattr(ns, "min_hit_rate", None))


def _rule_config(ns: argparse.Namespace) -> RuleConfig:
    disabled = frozenset(_comma(getattr(ns, "disable", None)))
    enabled = frozenset(_comma(getattr(ns, "enable", None)))
    severity: dict[str, Severity] = {}
    for key, raw in _pairs(getattr(ns, "severity", None), name="--severity").items():
        if key not in RULES:
            raise UsageError("알 수 없는 규칙입니다: %s" % key, code="PG-U001")
        if raw not in ("error", "warning", "info"):
            raise UsageError("--severity 레벨은 error/warning/info입니다", code="PG-U004")
        severity[key] = Severity(raw)
    patterns: tuple[tuple[str, str, str], ...] = ()
    rules_file = getattr(ns, "rules_file", None)
    if rules_file:
        try:
            data = json.loads(Path(rules_file).read_text(encoding="utf-8"))
        except OSError:
            raise UsageError("--rules-file을 읽을 수 없습니다: %s" % rules_file, code="PG-U006")
        except json.JSONDecodeError as exc:
            raise UsageError("--rules-file이 JSON이 아닙니다: %s" % exc.msg, code="PG-U006")
        if not isinstance(data, list):
            raise UsageError("--rules-file은 배열이어야 합니다", code="PG-U006")
        patterns = compile_extra_patterns([x for x in data if isinstance(x, Mapping)])
    min_severity = Severity(getattr(ns, "min_severity", "info") or "info")
    return RuleConfig(disabled=disabled, enabled=enabled, severity=severity,
                      max_per_rule=int(getattr(ns, "max_findings_per_rule", 50) or 50),
                      min_severity=min_severity, rules_file=rules_file,
                      patterns=patterns)


def _limits(ns: argparse.Namespace) -> ParseLimits:
    return ParseLimits(
        max_line_bytes=_num(getattr(ns, "max_line_bytes", 8 * 1024 * 1024),
                            name="--max-line-bytes", minimum=1),
        max_tools=_num(getattr(ns, "max_tools", 512), name="--max-tools", minimum=1),
        max_messages=_num(getattr(ns, "max_messages", 10_000),
                          name="--max-messages", minimum=1),
        max_sessions=_num(getattr(ns, "max_sessions", 20_000),
                          name="--max-sessions", minimum=1),
        max_session_bytes=_num(getattr(ns, "max_session_bytes", 64 * 1024 * 1024),
                               name="--max-session-bytes", minimum=1),
        allow_large=bool(getattr(ns, "allow_large", False)))


# ------------------------------------------------------------------ 입출력

def _check_input(path: str) -> None:
    if path == "-":
        return
    if not os.path.exists(path):
        raise UsageError("입력 경로가 없습니다: %s" % path, code="PG-U002")
    if os.path.isdir(path):
        raise UsageError("입력이 디렉터리입니다: %s" % path, code="PG-U002")
    if not os.access(path, os.R_OK):
        raise UsageError("입력 읽기 권한이 없습니다: %s" % path, code="PG-U002")


def _same_file(a: str, b: str | None) -> bool:
    if not b or a == "-" or b == "-":
        return False
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
            os.path.realpath(b))
    except OSError:
        return False


def _check_audit(ns: argparse.Namespace, input_path: str | None = None) -> None:
    """`--audit`도 출력이다 — 입력·`--out`·심링크와 겹치면 즉시 거부한다(감사 A-08/A-11)."""
    audit = getattr(ns, "audit", None)
    if not audit:
        return
    if input_path and _same_file(input_path, audit):
        raise UsageError("--audit이 입력 파일과 같은 파일입니다: %s" % audit, code="PG-U003")
    out = getattr(ns, "out", None)
    if out and _same_file(out, audit):
        raise UsageError("--audit이 --out과 같은 파일입니다: %s" % audit, code="PG-U003")
    if os.path.islink(audit) and not getattr(ns, "allow_symlink_out", False):
        raise UsageError("--audit이 심링크입니다(--allow-symlink-out으로 허용)", code="PG-U003")
    if os.path.isdir(audit):
        raise UsageError("--audit이 디렉터리입니다: %s" % audit, code="PG-U003")


def _check_out(ns: argparse.Namespace, input_path: str | None = None) -> None:
    out = getattr(ns, "out", None)
    if not out:
        return
    if input_path and _same_file(input_path, out):
        raise UsageError("--out이 입력과 같은 파일입니다", code="PG-U003")
    if os.path.islink(out) and not getattr(ns, "allow_symlink_out", False):
        raise UsageError("--out이 심링크입니다(--allow-symlink-out으로 허용)", code="PG-U003")


def _atomic_write(path: str, text: str) -> None:
    target = Path(path)
    parent = target.parent if str(target.parent) else Path(".")
    fd = None
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=".pg-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fd = None
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        last: OSError | None = None
        for attempt in range(3):
            try:
                os.replace(tmp_name, str(target))
                tmp_name = None
                return
            except OSError as exc:      # WinError 17/32/5, PermissionError
                last = exc
                time.sleep(0.05 * (attempt + 1))
        raise StoreError("--out 원자적 쓰기 실패: %s (%s)" % (path, last), code="PG-S003")
    except OSError as exc:
        if isinstance(exc, StoreError):
            raise
        raise StoreError("--out 쓰기 실패: %s (%s)" % (path, exc), code="PG-S003")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _emit(ns: argparse.Namespace, text: str) -> None:
    out = getattr(ns, "out", None)
    if out:
        _atomic_write(out, text)
        return
    sys.stdout.write(text)


# ------------------------------------------------------------------ 감사/인자

def _basename(path: str | None) -> str | None:
    """감사 로그에는 경로가 아니라 파일명만 남긴다(경로 노출 최소화, W15)."""
    if not path:
        return None
    return Path(path).name


def _args_for_audit(ns: argparse.Namespace, prices: PriceTable,
                    rules_sha: str | None = None,
                    prices_label: str = "default") -> dict[str, Any]:
    values = {
        "session": getattr(ns, "session", None),
        "from": getattr(ns, "from_ts", None),
        "to": getattr(ns, "to_ts", None),
        "on_invalid": getattr(ns, "on_invalid", "fail"),
        "min_tokens": getattr(ns, "min_tokens", None),
        "min_tokens_model": {k: int(v) for k, v in _pairs(
            getattr(ns, "min_tokens_model", None), name="--min-tokens-model").items()},
        "ttl": getattr(ns, "ttl", None),
        "chars_per_token": getattr(ns, "chars_per_token", None),
        "assume_tz": getattr(ns, "assume_tz", "UTC"),
        "usage_format": getattr(ns, "usage_format", "auto"),
        "prices": prices_label,
        "prices_sha256": prices.sha256(),
        "include_snippets": bool(getattr(ns, "include_snippets", False)),
        "repair_order": bool(getattr(ns, "repair_order", False)),
        "allow_empty": bool(getattr(ns, "allow_empty", False)),
        "strict_schema": bool(getattr(ns, "strict_schema", False)),
        "allow_large": bool(getattr(ns, "allow_large", False)),
        "normalize_nfc": bool(getattr(ns, "normalize_nfc", False)),
        "collect_verdicts": bool(getattr(ns, "collect_verdicts", False)),
        "verify_every": int(getattr(ns, "verify_every", 50) or 50),
        "max_line_bytes": int(getattr(ns, "max_line_bytes", 8 * 1024 * 1024)),
        "max_tools": int(getattr(ns, "max_tools", 512)),
        "max_messages": int(getattr(ns, "max_messages", 10_000)),
        "max_sessions": int(getattr(ns, "max_sessions", 20_000)),
        "max_session_bytes": int(getattr(ns, "max_session_bytes", 64 * 1024 * 1024)),
        "max_skip": getattr(ns, "max_skip", None),
        "disable": sorted(_comma(getattr(ns, "disable", None))),
        "enable": sorted(_comma(getattr(ns, "enable", None))),
        "severity": {k: str(v) for k, v in _pairs(
            getattr(ns, "severity", None), name="--severity").items()},
        "max_findings_per_rule": int(getattr(ns, "max_findings_per_rule", 50) or 50),
        "min_severity": getattr(ns, "min_severity", "info"),
        "rules_file": _basename(getattr(ns, "rules_file", None)),
        "rules_file_sha256": rules_sha,
        "fail_on": getattr(ns, "fail_on", "error"),
        "max_loss_usd": getattr(ns, "max_loss_usd", None),
        "min_hit_rate": getattr(ns, "min_hit_rate", None),
    }
    ordered = {key: values[key] for key in ARGS_KEYS}
    return ordered


def _input_identity(path: str) -> tuple[str, str, int]:
    if path == "-":
        return "<stdin>", "", 0
    try:
        with open(path, "rb") as fh:
            sha, size = hash_stream(fh)
        return Path(path).name, sha, size
    except OSError as exc:
        raise StoreError("입력 해시 계산 실패: %s" % exc, code="PG-S001")


# ------------------------------------------------------------------ analyze

class _SessionState:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.requests = 0
        self.pairs = 0
        self.breaks = 0
        self.by_cause: dict[str, int] = {}
        self.models: list[str] = []
        self.first_ts: datetime | None = None
        self.last_ts: datetime | None = None
        self.prev_prefix_tokens_max = 0
        self.input_total = 0
        self.cached_read = 0
        self.lost_tokens = 0
        self.lost_nano: int | None = 0
        self.saved_nano: int | None = 0
        self.never_formed_tokens = 0
        self.never_formed_nano: int | None = 0
        self.finding_count = 0
        self.incomplete = False
        self.skipped_in_session = 0
        self.counts = None
        self.append_count = 0
        self.prev: Snapshot | None = None
        self.prev_r = None
        self.prev_fp = None


def run_analysis(ns: argparse.Namespace, *,
                 finalize_sink: list | None = None) -> AnalysisResult:
    """analyze 파이프라인(출력 없음). selftest·테스트가 재사용한다.

    `finalize_sink`를 주면 `run_end` 기록을 호출자가 맡긴다 — 렌더·`--out`·게이트까지
    끝난 뒤에 기록해야 감사 `status`/`exit_code`가 실제 종료와 일치한다(감사 A-05/N10).
    """
    policy = _policy(ns)
    config = _rule_config(ns)
    gate = _gate(ns)
    prices = PriceTable.load(getattr(ns, "prices", None))
    path = ns.input
    _check_input(path)
    if getattr(ns, "repair_order", False) and path == "-":
        raise UsageError("--repair-order는 stdin과 함께 쓸 수 없습니다", code="PG-U003")
    _check_out(ns, path)
    _check_audit(ns, path)
    limits = _limits(ns)
    if limits.max_line_bytes > 256 * 1024 * 1024:
        raise UsageError("--max-line-bytes가 최대(256MiB)를 넘습니다", code="PG-U004")
    if getattr(ns, "ttl", None) is not None and getattr(ns, "ttl") < 0:
        raise UsageError("--ttl은 0 이상이어야 합니다", code="PG-U004")
    if getattr(ns, "chars_per_token", None) is not None and getattr(ns, "chars_per_token") <= 0:
        raise UsageError("--chars-per-token은 0보다 커야 합니다", code="PG-U004")

    name, sha, size = _input_identity(path)
    rules_sha = None
    rules_file = getattr(ns, "rules_file", None)
    if rules_file:
        try:
            with open(rules_file, "rb") as fh:
                rules_sha = hash_stream(fh)[0]
        except OSError:
            raise UsageError("--rules-file을 읽을 수 없습니다: %s" % rules_file, code="PG-U006")
    prices_label = "default" if getattr(ns, "prices", None) is None \
        else "file:" + prices.sha256()[:8]
    args_map = _args_for_audit(ns, prices, rules_sha, prices_label=prices_label)
    fp = args_fingerprint(args_map, tool_version=__version__, render_version=RENDER_VERSION,
                          prices_sha256=prices.sha256(), rules_file_sha256=rules_sha)
    rid = run_id(sha, fp)
    started = utcnow()

    since = _parse_iso(getattr(ns, "from_ts", None), "--from")
    until = _parse_iso(getattr(ns, "to_ts", None), "--to")
    stats = StreamStats()
    totals = Totals()
    sessions: dict[str, _SessionState] = {}
    all_findings: list = []
    verdicts: list[PairVerdict] = []
    warnings: dict[str, list[str]] = {}

    audit_ns = getattr(ns, "audit", None)
    writer = None
    if audit_ns:
        header = {"type": "run", "v": 1, "run_id": rid, "started_at": iso_z(started),
                  "tool_version": __version__, "render_version": RENDER_VERSION,
                  "input": {"name": name, "sha256": sha, "bytes": size},
                  "args_fingerprint": fp, "args": args_map,
                  "policy": {"min_tokens": policy.min_tokens,
                             "ttl_sec": policy.ttl_sec,
                             "hit_tolerance": policy.hit_tolerance,
                             "settings_ignored": sorted(policy.settings_ignored)},
                  "disabled_rules": sorted(config.disabled)}
        writer = AuditWriter(os.path.realpath(audit_ns) if os.path.islink(audit_ns)
                             else audit_ns, header)
        writer.__enter__()

    inserted = False
    try:
        for snap in iter_snapshots(
                path, policy=policy, limits=limits,
                on_invalid=getattr(ns, "on_invalid", "fail"),
                max_skip=getattr(ns, "max_skip", None),
                default_session=getattr(ns, "default_session", None),
                strict_schema=bool(getattr(ns, "strict_schema", False)),
                usage_format=getattr(ns, "usage_format", "auto"),
                repair_order=bool(getattr(ns, "repair_order", False)),
                since=since, until=until,
                only_session=getattr(ns, "session", None),
                stats=stats):
            state = sessions.get(snap.session_id)
            if state is None:
                if len(sessions) >= limits.max_sessions:
                    raise InputError("세션 수 상한(%d) 초과" % limits.max_sessions,
                                     code="PG-I011")
                state = _SessionState(snap.session_id)
                sessions[snap.session_id] = state
                totals.sessions += 1
            state.requests += 1
            snap = replace(snap, seq=state.requests)
            rendered = render(snap)
            fp_now = fingerprints(snap, rendered, policy)
            est = _token_estimate(state, rendered.aligned, policy,
                                  int(getattr(ns, "verify_every", 50) or 0))
            price = prices.resolve(snap.model)
            if price is None:
                if getattr(ns, "strict_prices", False):
                    raise UsageError("단가가 없는 모델입니다: %s" % snap.model, code="PG-U008")
                totals.unknown_models[snap.model] = totals.unknown_models.get(snap.model, 0) + 1
                _note(warnings, "PG-W005")
            if state.first_ts is None:
                state.first_ts = snap.ts
            state.last_ts = snap.ts
            if snap.model not in state.models:
                state.models.append(snap.model)
            totals.requests += 1
            if snap.usage is not None and snap.usage.valid:
                totals.input_total += snap.usage.input_total
                totals.cached_read += snap.usage.cached_read
                state.input_total += snap.usage.input_total
                state.cached_read += snap.usage.cached_read
            else:
                totals.invalid_usage += 1
            for code in snap.warnings:
                _note(warnings, code)

            record_findings = lint_snapshot(
                snap, policy=policy, rendered=rendered, fingerprints=fp_now,
                config=config, include_snippets=bool(getattr(ns, "include_snippets", False)))
            all_findings.extend(record_findings)
            state.finding_count += len(record_findings)

            verdict: PairVerdict | None = None
            if state.prev is None:
                first_record = {
                    "session": snap.session_id, "seq": snap.seq,
                    "ts": iso_z(snap.ts), "model": snap.model,
                    "prefix": fp_now.prefix, "cache_key": fp_now.cache_key,
                    "tokens": {"prefix": est.point, "lower": est.lower, "upper": est.upper},
                    "usage": _usage_record(snap),
                    "cause": None, "kind": None, "block": None, "offset": None,
                    "matched": None, "lost": None, "never_formed": 0,
                    "lost_nano": None, "saved_nano": None, "never_formed_nano": 0,
                    "reconciliation": None,
                    "findings": [f.rule_id for f in record_findings],
                }
                if writer is not None:
                    writer.write_request(first_record)
            else:
                verdict = compare_pair(state.prev, snap, policy, state.prev_r, rendered,
                                       state.prev_fp, fp_now, price=price,
                                       ttl_sec=policy.ttl_sec)
                pair_findings = lint_pair(verdict)
                all_findings.extend(pair_findings)
                state.finding_count += len(pair_findings)
                verdict = replace(verdict, findings=tuple(record_findings + pair_findings))
                state.pairs += 1
                totals.pairs += 1
                totals.by_cause[verdict.cause.value] = totals.by_cause.get(
                    verdict.cause.value, 0) + 1
                totals.by_cause_lost[verdict.cause.value] = \
                    totals.by_cause_lost.get(verdict.cause.value, 0) + verdict.lost_tokens
                state.by_cause[verdict.cause.value] = state.by_cause.get(
                    verdict.cause.value, 0) + 1
                if verdict.cause is not Cause.OK:
                    totals.breaks += 1
                    state.breaks += 1
                totals.lost_tokens += verdict.lost_tokens
                state.lost_tokens += verdict.lost_tokens
                never_formed = verdict.never_formed_tokens
                totals.never_formed_tokens += never_formed
                state.never_formed_tokens += never_formed
                totals.never_formed_nano = _add_nano(totals.never_formed_nano,
                                                     verdict.never_formed_nano)
                state.never_formed_nano = _add_nano(state.never_formed_nano,
                                                    verdict.never_formed_nano)
                totals.lost_nano = _add_nano(totals.lost_nano, verdict.lost_nano)
                state.lost_nano = _add_nano(state.lost_nano, verdict.lost_nano)
                totals.saved_nano = _add_nano(totals.saved_nano, verdict.saved_nano)
                state.saved_nano = _add_nano(state.saved_nano, verdict.saved_nano)
                totals.reconciliation[verdict.reconciliation.value] = \
                    totals.reconciliation.get(verdict.reconciliation.value, 0) + 1
                if getattr(ns, "collect_verdicts", False):
                    verdicts.append(verdict)
                if writer is not None:
                    writer.write_request({
                        "session": snap.session_id, "seq": snap.seq,
                        "ts": iso_z(snap.ts), "model": snap.model,
                        "prefix": fp_now.prefix, "cache_key": fp_now.cache_key,
                        "tokens": {"prefix": est.point, "lower": est.lower,
                                   "upper": est.upper},
                        "usage": _usage_record(snap),
                        "cause": verdict.cause.value, "kind": verdict.kind,
                        "block": verdict.block, "offset": verdict.divergence.offset,
                        "matched": verdict.matched_tokens, "lost": verdict.lost_tokens,
                        "never_formed": verdict.never_formed_tokens,
                        "lost_nano": verdict.lost_nano, "saved_nano": verdict.saved_nano,
                        "never_formed_nano": verdict.never_formed_nano,
                        "reconciliation": verdict.reconciliation.value,
                        "findings": [f.rule_id for f in verdict.findings],
                    })
            state.prev_prefix_tokens_max = max(state.prev_prefix_tokens_max, est.point)
            state.prev, state.prev_r, state.prev_fp = snap, rendered, fp_now
            inserted = True

        if not inserted and not getattr(ns, "allow_empty", False):
            raise InputError("입력에 유효한 레코드가 없습니다", code="PG-I006",
                             hint="--allow-empty")
        stats.blank_lines = stats.blank_lines or 0
    except BaseException as exc:
        if writer is not None:
            writer.__exit__(type(exc), exc, exc.__traceback__)
        raise
    finally:
        pass

    finished = utcnow()
    by_session: dict[str, Any] = {}
    for sid, state in sessions.items():
        if stats.window_skipped.get(sid):
            state.incomplete = True
            state.skipped_in_session = stats.window_skipped[sid]
        summary = _session_summary(state)
        by_session[sid] = summary
        if writer is not None:
            writer.write_session({
                "session": summary.session_id, "requests": summary.requests,
                "pairs": summary.pairs, "breaks": summary.breaks,
                "by_cause": dict(summary.by_cause), "first_ts": iso_z(summary.first_ts),
                "last_ts": iso_z(summary.last_ts), "models": list(summary.models),
                "input_total": summary.input_total, "cached_read": summary.cached_read,
                "hit_rate": summary.hit_rate, "lost": summary.lost_tokens,
                "lost_nano": summary.lost_nano, "saved_nano": summary.saved_nano,
                "never_formed_tokens": summary.never_formed_tokens,
                "never_formed_nano": state.never_formed_nano,
                "findings": summary.finding_count,
                "skipped_in_session": summary.skipped_in_session,
                "incomplete": summary.incomplete})

    # 규칙 적용(억제·severity 덮기)과 출력 필터
    kept, suppressed = apply_rules(all_findings, config)
    displayed, hidden = filter_for_display(kept, config)
    totals.findings_suppressed = suppressed
    totals.findings_hidden = hidden
    for item in kept:
        key = item.severity.value
        totals.findings_by_severity[key] = totals.findings_by_severity.get(key, 0) + 1
    rates = []
    for summary in by_session.values():
        if summary.hit_rate is not None:
            rates.append(summary.hit_rate)
    totals.hit_rate_mean = (sum(rates) / len(rates)) if rates else None
    totals.hit_rate_p50 = None
    totals.skipped = stats.skipped
    totals.invalid_usage = max(totals.invalid_usage, stats.invalid_usage)
    for code in stats.warnings:
        _note(warnings, code)

    result = AnalysisResult(
        run_id=rid, started_at=started, finished_at=finished, by_session=by_session,
        findings=kept, totals=totals,
        input=InputStats(name=name, sha256=sha, bytes=size, records=totals.requests,
                         skipped=stats.skipped, blank_lines=stats.blank_lines,
                         invalid_usage=totals.invalid_usage),
        warnings=_warning_messages(warnings),
        verdicts=verdicts)

    if writer is not None:
        writer.records = totals.requests
        writer.skipped = stats.skipped
        writer.invalid_usage = totals.invalid_usage
        writer.findings_suppressed = suppressed
        failed, _reasons = gate_reasons(result, gate)

        def _finalize(status: str = "ok", exit_code: int = (3 if failed else 0),
                      error: str | None = None) -> None:
            if writer.finished:
                return
            writer.finish(status=status, totals={
                "sessions": totals.sessions, "breaks": totals.breaks,
                "lost": totals.lost_tokens, "lost_nano": totals.lost_nano,
                "saved_nano": totals.saved_nano,
                "never_formed": totals.never_formed_tokens,
                "never_formed_nano": totals.never_formed_nano}, exit_code=int(exit_code),
                error=error)
            if writer.fh is not None:
                writer.fh.close()
                writer.fh = None

        if finalize_sink is not None:
            finalize_sink.append(_finalize)
        else:
            _finalize()
    return result



def _token_estimate(state: _SessionState, aligned: str, policy: Policy,
                    verify_every: int):
    """append가 확인되면 델타만 세고 더한다(§5.4). `--verify-every`마다 전체와 대조."""
    if state.counts is not None and state.prev_r is not None \
            and aligned.startswith(state.prev_r.aligned):
        delta = aligned[len(state.prev_r.aligned):]
        current = state.counts + count_chars(delta)
        state.append_count += 1
        if verify_every and state.append_count % verify_every == 0:
            if current != count_chars(aligned):
                raise InternalError("증분 토큰 검증 불일치", code="PG-X003")
    else:
        current = count_chars(aligned)
    state.counts = current
    return estimate_from_counts(current, policy.chars_per_token)


def _add_nano(current: int | None, value: int | None) -> int | None:
    if current is None or value is None:
        return None
    return current + value


def _note(warnings: dict[str, list[str]], code: str) -> None:
    warnings.setdefault(code, [])


def _warning_messages(warnings: Mapping[str, Sequence[str]]) -> list[str]:
    out = []
    for code in sorted(warnings):
        label = WARNING_LABELS.get(code, code)
        out.append("%s: %s" % (code, label))
    return out


def _usage_record(snap: Snapshot) -> dict[str, Any] | None:
    usage = snap.usage
    if usage is None:
        return None
    return {"provider": usage.provider.value, "input_total": usage.input_total,
            "cached_read": usage.cached_read, "cache_write": usage.cache_write,
            "output": usage.output, "valid": usage.valid}


def _session_summary(state: _SessionState):
    from .models import SessionSummary
    return SessionSummary(
        session_id=state.session_id, requests=state.requests, pairs=state.pairs,
        breaks=state.breaks, by_cause=dict(state.by_cause),
        models=tuple(state.models), first_ts=state.first_ts or utcnow(),
        last_ts=state.last_ts or utcnow(),
        prev_prefix_tokens_max=state.prev_prefix_tokens_max,
        input_total=state.input_total, cached_read=state.cached_read,
        lost_tokens=state.lost_tokens, lost_nano=state.lost_nano,
        saved_nano=state.saved_nano, never_formed_tokens=state.never_formed_tokens,
        finding_count=state.finding_count, incomplete=state.incomplete,
        skipped_in_session=state.skipped_in_session)


def _parse_iso(value: str | None, name: str) -> datetime | None:
    if not value:
        return None
    try:
        dt, _warn = parse_ts(value)
        return dt
    except PrefixGuardError:
        raise UsageError("%s가 ISO8601이 아닙니다: %s" % (name, value), code="PG-U004")


def cmd_analyze(ns: argparse.Namespace) -> int:
    finalize: list = []
    result = run_analysis(ns, finalize_sink=finalize)
    try:
        gate = _gate(ns)
        failed, reasons = gate_reasons(result, gate)
        if "prices_missing:1:0" in reasons:
            raise UsageError("--max-loss-usd에는 모든 모델의 단가가 필요합니다", code="PG-U009")
        if getattr(ns, "no_report", False):
            code = result.exit_code(gate)
        else:
            fmt = _format_of(ns)
            if fmt == "json":
                payload = analysis_to_dict(result, gate, min_severity=Severity(
                    getattr(ns, "min_severity", "info") or "info"))
                _emit(ns, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            elif fmt == "md":
                _emit(ns, render_analysis_md(result, gate, min_severity=Severity(
                    getattr(ns, "min_severity", "info") or "info")))
            else:
                _emit(ns, render_analysis_text(result, gate, min_severity=Severity(
                    getattr(ns, "min_severity", "info") or "info")))
            code = EXIT_GATE if failed else EXIT_OK
    except BrokenPipeError:
        for finish in finalize:
            finish(status="ok", exit_code=EXIT_OK)
        raise
    except BaseException as exc:
        for finish in finalize:
            finish(status="aborted", exit_code=getattr(exc, "exit_code", 1),
                   error=getattr(exc, "code", None) or "PG-X001")
        raise
    for finish in finalize:
        finish(status="ok", exit_code=code)
    return code


def _format_of(ns: argparse.Namespace) -> str:
    if getattr(ns, "json", False):
        return "json"
    return getattr(ns, "format", "text") or "text"


# ------------------------------------------------------------------ lint

def _load_records(path: str) -> list[tuple[SourceRef, bytes]]:
    """단일 JSON 객체 파일 또는 JSONL을 (SourceRef, bytes) 목록으로."""
    fh = open_binary(path)
    try:
        data = fh.read()
    finally:
        if path != "-":
            fh.close()
    text = data.decode("utf-8-sig", errors="strict") if data else ""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            json.loads(stripped)
        except json.JSONDecodeError:
            pass
        else:
            payload = stripped.encode("utf-8")
            return [(SourceRef(origin=path, line_no=1, byte_offset=0,
                               line_sha256=_sha(payload)), payload)]
    out: list[tuple[SourceRef, bytes]] = []
    reader = LineReader(_BytesReader(data), origin=path)
    for line_no, offset, raw in reader:
        out.append((SourceRef(origin=path, line_no=line_no, byte_offset=offset,
                              line_sha256=_sha(raw)), raw))
    return out


def _sha(raw: bytes) -> str:
    import hashlib
    return hashlib.sha256(raw).hexdigest()


class _BytesReader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self.data[self.pos:]
            self.pos = len(self.data)
            return chunk
        chunk = self.data[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk


def cmd_lint(ns: argparse.Namespace) -> int:
    if getattr(ns, "list_rules", False):
        lines = ["%s  %-26s %-8s %s" % (r.rule_id, r.name, r.severity.value, r.scope)
                 for r in sorted(RULES.values(), key=lambda x: x.rule_id)]
        sys.stdout.write("\n".join(lines) + "\n")
        return EXIT_OK
    path = getattr(ns, "input", None)
    if not path:
        raise UsageError("lint에는 입력이 필요합니다", code="PG-U001")
    _check_input(path)
    policy = _policy(ns)
    config = _rule_config(ns)
    gate = _gate(ns)
    if getattr(ns, "max_loss_usd", None) not in (None, "") \
            or getattr(ns, "min_hit_rate", None) is not None:
        raise UsageError("lint는 손실·히트율 데이터를 만들지 않습니다"
                         "(--max-loss-usd·--min-hit-rate는 analyze 전용)", code="PG-U004")
    limits = _limits(ns)
    wanted = frozenset(_comma(getattr(ns, "rule", None)))
    records = _load_records(path)
    findings = []
    skipped = 0
    max_skip = getattr(ns, "max_skip", None)
    if max_skip is None:
        max_skip = 10 if getattr(ns, "on_invalid", "fail") == "skip" else 0
    for index, (source, raw) in enumerate(records, start=1):
        try:
            snap = parse_line(raw, source=source, policy=policy, limits=limits,
                              strict_schema=bool(getattr(ns, "strict_schema", False)),
                              usage_format=getattr(ns, "usage_format", "auto"))
        except InputError as exc:
            if getattr(ns, "on_invalid", "fail") == "skip" and exc.code in (
                    "PG-I001", "PG-I002", "PG-I003", "PG-I005", "PG-I016"):
                skipped += 1
                if skipped > max_skip:
                    raise InputError("--max-skip 초과", code="PG-I009")
                continue
            raise
        snap = replace(snap, seq=index - skipped)
        found = lint_snapshot(snap, policy=policy, config=config,
                              include_snippets=bool(getattr(ns, "include_snippets", False)))
        if wanted:
            found = [f for f in found if f.rule_id in wanted]
        findings.extend(found)
    kept, suppressed = apply_rules(findings, config)
    displayed, hidden = filter_for_display(kept, config)
    counts = {level.value: sum(1 for f in kept if f.severity is level)
              for level in (Severity.ERROR, Severity.WARNING, Severity.INFO)}
    from .models import AnalysisResult, InputStats, Totals
    shell = AnalysisResult(run_id="", started_at=utcnow(), finished_at=utcnow(),
                           by_session={}, findings=kept, totals=Totals(
                               requests=len(records), skipped=skipped,
                               findings_suppressed=suppressed, findings_hidden=hidden))
    failed, reasons = gate_reasons(shell, gate)
    if getattr(ns, "json", False):
        payload = {"tool": "prefix-guard", "version": __version__,
                   "records": len(records) - skipped,
                   "findings": [f.to_dict() for f in displayed],
                   "by_severity": counts, "suppressed": suppressed, "hidden": hidden,
                   "gate": {"fail_on": gate.fail_on.value if gate.fail_on else None,
                            "failed": failed, "reasons": reasons}}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for item in displayed:
            sys.stdout.write("%-9s %-7s %s\n" % (item.rule_id, item.severity.value,
                                                item.message))
            if item.hint:
                sys.stdout.write("          hint: %s\n" % item.hint)
        sys.stdout.write("findings %d (error %d · warning %d · info %d) · suppressed %d · hidden %d\n"
                         % (len(displayed), counts["error"], counts["warning"],
                            counts["info"], suppressed, hidden))
        sys.stdout.write("gate: %s\n" % ("실패" if failed else "통과"))
    return EXIT_GATE if failed else EXIT_OK


PAIR_RULES_SET = frozenset(k for k, v in RULES.items() if v.scope == "pair")


# ------------------------------------------------------------------ diff

def _load_one(path: str, index: int) -> tuple[SourceRef, bytes]:
    records = _load_records(path)
    if not records:
        raise InputError("입력에 레코드가 없습니다: %s" % path, code="PG-I006")
    if index < 1 or index > len(records):
        raise UsageError("--a-index/--b-index가 범위 밖입니다(1..%d)" % len(records),
                         code="PG-U005")
    return records[index - 1]


def cmd_diff(ns: argparse.Namespace) -> int:
    for path in (ns.a, ns.b):
        _check_input(path)
    if getattr(ns, "raw", False):
        if not getattr(ns, "include_snippets", False):
            raise UsageError("--raw는 --include-snippets가 필요합니다", code="PG-U003")
        if not sys.stdout.isatty():
            raise UsageError("--raw는 tty에서만 쓸 수 있습니다", code="PG-U003")
    policy = _policy(ns)
    prices = PriceTable.load(getattr(ns, "prices", None))
    limits = _limits(ns)
    src_a, raw_a = _load_one(ns.a, int(getattr(ns, "a_index", 1) or 1))
    src_b, raw_b = _load_one(ns.b, int(getattr(ns, "b_index", 1) or 1))
    prev = parse_line(raw_a, source=src_a, policy=policy, limits=limits,
                      strict_schema=bool(getattr(ns, "strict_schema", False)))
    cur = parse_line(raw_b, source=src_b, policy=policy, limits=limits,
                     strict_schema=bool(getattr(ns, "strict_schema", False)))
    prev, cur = replace(prev, seq=1), replace(cur, seq=1)
    prev_r, cur_r = render(prev), render(cur)
    prev_fp = fingerprints(prev, prev_r, policy)
    cur_fp = fingerprints(cur, cur_r, policy)
    price = prices.resolve(cur.model)
    verdict = compare_pair(prev, cur, policy, prev_r, cur_r, prev_fp, cur_fp, price=price,
                           ttl_sec=policy.ttl_sec)
    identical = prev_fp.prefix == cur_fp.prefix and prev_fp.cache_key == cur_fp.cache_key
    cache_equal = prev_fp.cache_key == cur_fp.cache_key
    blocks = {"model": prev.model != cur.model,
              "tools": prev_fp.tools != cur_fp.tools,
              "system": prev_fp.system != cur_fp.system,
              "messages": prev_fp.messages != cur_fp.messages,
              "settings": prev_fp.settings != cur_fp.settings}
    unified = None
    if getattr(ns, "unified", None) is not None:
        unified = _unified(prev_r.aligned, cur_r.aligned,
                           context=int(getattr(ns, "unified") or 3),
                           raw=bool(getattr(ns, "raw", False)))

    payload = {
        "tool": "prefix-guard", "version": __version__, "a": Path(ns.a).name,
        "b": Path(ns.b).name, "identical_prefix": identical,
        "cache_key_equal": cache_equal, "cause": verdict.cause.value,
        "kind": verdict.kind, "block": verdict.block,
        "offset": verdict.divergence.offset, "line": verdict.divergence.line,
        "opcode": verdict.divergence.opcode, "op_size": verdict.divergence.op_size,
        "approximate_opcode": verdict.divergence.approximate_opcode,
        "prev_prefix_tokens": verdict.prev_prefix_tokens,
        "matched_tokens": verdict.matched_tokens, "lost_tokens": verdict.lost_tokens,
        "lost_usd": nano_to_usd_text(verdict.lost_nano),
        "blocks": blocks,
        "left": {"prefix": prev_fp.prefix, "cache_key": prev_fp.cache_key},
        "right": {"prefix": cur_fp.prefix, "cache_key": cur_fp.cache_key},
        "unified": unified,
    }
    if getattr(ns, "json", False):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        lines = ["%s vs %s" % (escape_control(Path(ns.a).name, 80),
                               escape_control(Path(ns.b).name, 80)),
                 "  cache key   %s" % ("SAME" if cache_equal else "DIFFERENT"),
                 "  cause       %s / %s" % (verdict.cause.value, verdict.kind or "-"),
                 "  first diff  block=%s offset=%d line=%d opcode=%s size=%d%s"
                 % (verdict.block or "-", verdict.divergence.offset,
                    verdict.divergence.line, verdict.divergence.opcode,
                    verdict.divergence.op_size,
                    " (approximate)" if verdict.divergence.approximate_opcode else ""),
                 "  tokens      prev %d · matched %d · lost %d (%s)"
                 % (verdict.prev_prefix_tokens, verdict.matched_tokens,
                    verdict.lost_tokens,
                    "$" + nano_to_usd_text(verdict.lost_nano)
                    if verdict.lost_nano is not None else "n/a"),
                 "",
                 "  blocks      " + " ".join(
                     "%s=%s" % (k, "CHANGED" if v else "same") for k, v in blocks.items()),
                 "  left        prefix %s" % prev_fp.prefix,
                 "  right       prefix %s" % cur_fp.prefix]
        if unified:
            lines.append("")
            lines.append(unified.rstrip("\n"))
        sys.stdout.write("\n".join(lines) + "\n")
    if identical or getattr(ns, "no_gate", False):
        return EXIT_OK
    return EXIT_GATE


def _unified(a: str, b: str, *, context: int, raw: bool) -> str:
    import difflib
    from .lint import mask
    window = 4096
    a_lines = [ln + "\n" for ln in a[:window].split("\n")]
    b_lines = [ln + "\n" for ln in b[:window].split("\n")]
    diff = list(difflib.unified_diff(a_lines, b_lines, fromfile="a", tofile="b", n=context))
    text = "".join(diff)
    return text if raw else mask(text, limit=4000)


# ------------------------------------------------------------------ report

def cmd_report(ns: argparse.Namespace) -> int:
    for path in ns.audits:
        _check_input(path)
    for path in ns.audits:
        _check_out(ns, path)
    since = _parse_iso(getattr(ns, "since", None), "--since")
    until = _parse_iso(getattr(ns, "until", None), "--until")
    max_skip = getattr(ns, "max_skip", None)
    if max_skip is None:
        max_skip = 10 if getattr(ns, "skip_corrupt", False) else 0
    reader = AuditReader(skip_corrupt=bool(getattr(ns, "skip_corrupt", False)),
                         max_skip=max_skip)
    bundles = reader.read_runs(ns.audits)
    data = summarize(bundles, since=since, until=until, by=getattr(ns, "by", None),
                     top=int(getattr(ns, "top", 10) or 10),
                     dedupe=not bool(getattr(ns, "no_dedupe", False)),
                     max_records=int(getattr(ns, "max_records", 2_000_000) or 2_000_000),
                     include_partial=bool(getattr(ns, "include_partial", False)))
    fmt = _format_of(ns)
    if fmt == "json":
        _emit(ns, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    elif fmt == "md":
        _emit(ns, render_report_md(data))
    else:
        _emit(ns, render_report_text(data))
    return EXIT_OK


# ------------------------------------------------------------------ selftest / doctor

def cmd_selftest(ns: argparse.Namespace) -> int:
    from .selftest import run_selftest
    results, code = run_selftest(tmp_dir=getattr(ns, "tmp_dir", None),
                                 verbose=bool(getattr(ns, "verbose", False)))
    if getattr(ns, "json", False):
        sys.stdout.write(json.dumps({"tool": "prefix-guard", "version": __version__,
                                     "checks": results, "passed": code == 0},
                                    ensure_ascii=False, indent=2) + "\n")
    else:
        for item in results:
            sys.stdout.write("%-3s %-4s %s\n" % (item["id"], item["status"],
                                                 item["message"]))
        sys.stdout.write("%d/%d 통과\n" % (sum(1 for r in results if r["status"] == "PASS"),
                                          len(results)))
    return code


def cmd_doctor(ns: argparse.Namespace) -> int:
    from .doctor import run_doctor
    payload, code = run_doctor(tmp_dir=getattr(ns, "tmp_dir", None),
                               prices=getattr(ns, "prices", None))
    if getattr(ns, "json", False):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for check in payload["checks"]:
            sys.stdout.write("%-3s %-4s %s\n" % (check["id"], check["status"],
                                                 check["message"]))
            for note in check.get("notes") or ():
                sys.stdout.write("        %s\n" % note)
        sys.stdout.write("status %s\n" % payload["status"])
    return code


# ------------------------------------------------------------------ main

def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        ns = build_parser().parse_args(argv)
        if getattr(ns, "show_version", False) or ns.command == "version":
            sys.stdout.write("prefix-guard %s (render %s)\n" % (__version__, RENDER_VERSION))
            return EXIT_OK
        if not ns.command:
            build_parser().print_help(sys.stdout)
            return EXIT_OK
        _validate_numbers(ns)
        if ns.command == "analyze":
            return cmd_analyze(ns)
        if ns.command == "lint":
            return cmd_lint(ns)
        if ns.command == "diff":
            return cmd_diff(ns)
        if ns.command == "report":
            return cmd_report(ns)
        if ns.command == "selftest":
            return cmd_selftest(ns)
        if ns.command == "doctor":
            return cmd_doctor(ns)
        raise UsageError("알 수 없는 명령입니다: %s" % ns.command, code="PG-U001")
    except KeyboardInterrupt:
        try:
            sys.stderr.write("PG-C001: 중단되었습니다\n")
        except Exception:
            pass
        return EXIT_SIGINT
    except SystemExit as exc:                    # argparse --help/--version
        try:
            return int(exc.code or 0)
        except (TypeError, ValueError):
            return EXIT_OK
    except BrokenPipeError:
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except Exception:
            pass
        return EXIT_OK
    except PrefixGuardError as exc:
        _report_error(exc, json_mode=_json_requested(argv))
        return exc.exit_code
    except Exception as exc:                     # PG-X001
        if "--debug" in argv:
            import traceback
            traceback.print_exc()
        _report_error(InternalError("예기치 못한 오류: %s" % exc), json_mode=_json_requested(argv))
        return 2


def _json_requested(argv: Sequence[str]) -> bool:
    return "--json" in argv


def _report_error(exc: PrefixGuardError, *, json_mode: bool) -> None:
    if json_mode:
        payload = {"error": {"code": exc.code, "message": exc.message,
                             "hint": exc.hint}}
        sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        sys.stderr.write("%s: %s\n" % (exc.code, escape_control(exc.message)))
        if exc.hint:
            sys.stderr.write("  hint: %s\n" % escape_control(exc.hint))


if __name__ == "__main__":
    raise SystemExit(main())
