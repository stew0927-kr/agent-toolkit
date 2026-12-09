"""eval 비교 (§8): `hobble-eval/1` 스키마·delta·verdict.

이 도구는 eval을 실행하지 않는다. 이미 만든 두 측정을 **비교만** 한다.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping

from .errors import ValidationError
from .models import EvalComparison, EvalDelta, EvalMetric, EvalReport, EvalVerdict

EVAL_SCHEMA = "hobble-eval/1"
MAX_EVAL_BYTES = 1024 * 1024
MAX_METRICS = 20
METRIC_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
UNITS = frozenset({"ratio", "usd", "tokens", "ms", "count", "points"})
DIRECTIONS = frozenset({"higher", "lower"})
DEFAULT_ABS = 0.005
DEFAULT_REL_PCT = 5.0


def _fail(message: str, *, detail: Any = None, hint: str | None = None) -> None:
    raise ValidationError(message, code="HA-V010", detail=detail, hint=hint)


def parse_tolerance(spec: str) -> tuple[str, float]:
    m = re.fullmatch(r"\s*(abs|rel)\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*(%?)\s*", spec)
    if not m:
        _fail(f"tolerance 형식 오류: {spec}",
              hint="METRIC=abs:0.01 또는 METRIC=rel:2%")
    kind = m.group(1)
    value = float(m.group(2))
    if kind == "rel" and m.group(3) != "%":
        _fail(f"rel tolerance에는 %가 필요합니다: {spec}")
    if kind == "rel" and value < 0:
        _fail("tolerance는 음수일 수 없습니다")
    return kind, value


def parse_tolerance_map(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            _fail(f"--tolerance 형식 오류: {item}", hint="METRIC=abs:0.01")
        metric, spec = item.split("=", 1)
        if not METRIC_KEY.match(metric.strip()):
            _fail(f"tolerance 지표 이름 오류: {metric}")
        kind, value = parse_tolerance(spec)
        suffix = "%" if kind == "rel" else ""
        out[metric.strip()] = f"{kind}:{value:g}{suffix}"
    return out


def _validate_metric(name: str, raw: Any) -> EvalMetric:
    if not METRIC_KEY.match(name):
        _fail(f"지표 이름이 규칙에 맞지 않습니다: {name!r}")
    if not isinstance(raw, Mapping):
        _fail(f"지표 {name}는 객체여야 합니다")
    unknown = set(raw) - {"value", "direction", "unit"}
    if unknown:
        _fail(f"지표 {name}에 알 수 없는 키: {sorted(unknown)}")
    value = raw.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(f"지표 {name}.value는 숫자여야 합니다(bool 금지)", detail={"value": value})
    value = float(value)
    if not math.isfinite(value):
        _fail(f"지표 {name}.value가 유한하지 않습니다")
    direction = raw.get("direction")
    if direction not in DIRECTIONS:
        _fail(f"지표 {name}.direction은 higher|lower여야 합니다")
    unit = raw.get("unit")
    if unit is not None and unit not in UNITS:
        _fail(f"지표 {name}.unit 값 오류: {unit!r}")
    return EvalMetric(name=name, value=round(value, 6), direction=str(direction),
                      unit=None if unit is None else str(unit))


def _validate_bytes(raw_bytes: bytes, *, path: Path, sha: str | None = None) -> EvalReport:
    if len(raw_bytes) > MAX_EVAL_BYTES:
        _fail(f"eval 파일이 1MiB를 넘습니다: {path}")
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _fail(f"eval JSON 문법 오류: {exc}")
    except ValueError as exc:
        # 5000자리 정수처럼 파이썬이 숫자로 바꿀 수 없는 리터럴(3.11+ 자릿수 상한).
        # 그대로 두면 종료 1(내부 오류)로 새므로 호출자 데이터 오류(2)로 돌린다.
        raise ValidationError(f"eval JSON 숫자 변환 실패: {exc}", code="HA-V016",
                              detail={"path": str(path)},
                              hint="숫자 리터럴이 너무 깁니다 — 값을 줄이세요") from exc
    return load_eval_dict(obj, sha256=sha or hashlib.sha256(raw_bytes).hexdigest(),
                          path=path)


def load_eval_dict(obj: Any, *, sha256: str | None = None,
                   path: Path | None = None) -> EvalReport:
    if not isinstance(obj, Mapping):
        _fail("eval 최상위는 객체여야 합니다")
    unknown = set(obj) - {"schema", "suite", "cases", "metrics", "case_results", "sha256"}
    if unknown:
        _fail(f"eval 알 수 없는 키: {sorted(unknown)}")
    if obj.get("schema") != EVAL_SCHEMA:
        _fail(f"schema는 {EVAL_SCHEMA}여야 합니다", detail={"schema": obj.get("schema")})
    suite = obj.get("suite")
    if not isinstance(suite, str) or not (1 <= len(suite) <= 128):
        _fail("suite는 1~128자 문자열이어야 합니다")
    cases = obj.get("cases")
    if cases is not None:
        if isinstance(cases, bool) or not isinstance(cases, int) or cases < 0:
            _fail("cases는 0 이상 정수여야 합니다")
    metrics_raw = obj.get("metrics")
    if not isinstance(metrics_raw, Mapping) or not metrics_raw:
        _fail("metrics는 1개 이상이어야 합니다")
    if len(metrics_raw) > MAX_METRICS:
        _fail(f"metrics는 최대 {MAX_METRICS}개입니다")
    metrics = {name: _validate_metric(name, raw) for name, raw in metrics_raw.items()}
    results = obj.get("case_results")
    if results is not None:
        if not isinstance(results, list):
            _fail("case_results는 배열이어야 합니다")
        for item in results:
            if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) \
                    or not isinstance(item.get("pass"), bool):
                _fail("case_results 항목은 {id: str, pass: bool}이어야 합니다")
    digest = sha256 if sha256 is not None else str(obj.get("sha256") or "")
    return EvalReport(schema=EVAL_SCHEMA, suite=suite, cases=cases,
                      metrics=metrics, sha256=digest,
                      path=Path(path) if path is not None else Path("<stored>"))


def load_eval(path: Path) -> EvalReport:
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError:
        _fail(f"eval 파일을 읽을 수 없습니다: {path}", detail={"path": str(path)})
    return _validate_bytes(raw, path=path)


def _tolerance_for(metric: EvalMetric, tolerances: Mapping[str, str]) -> tuple[str, float]:
    if metric.name in tolerances:
        kind, value = parse_tolerance(tolerances[metric.name])
        return kind, value
    if metric.unit in ("ratio", "points"):
        return "abs", DEFAULT_ABS
    return "rel", DEFAULT_REL_PCT


def _judge_metric(metric_before: EvalMetric, metric_after: EvalMetric,
                  tolerances: Mapping[str, str]) -> EvalDelta:
    kind, tol = _tolerance_for(metric_before, tolerances)
    before = metric_before.value
    after = metric_after.value
    delta = round(after - before, 6)
    pct = None if before == 0 else round(delta / abs(before) * 100.0, 6)
    if kind == "abs":
        abs_tol = tol
    else:
        abs_tol = abs(before) * tol / 100.0
    direction = metric_before.direction
    if direction == "higher":
        if after > before + abs_tol:
            verdict = "improved"
        elif after < before - abs_tol:
            verdict = "regressed"
        else:
            verdict = "equivalent"
    else:
        if after < before - abs_tol:
            verdict = "improved"
        elif after > before + abs_tol:
            verdict = "regressed"
        else:
            verdict = "equivalent"
    label = f"{kind}:{tol:g}" + ("%" if kind == "rel" else "")
    return EvalDelta(metric=metric_before.name, before=round(before, 6),
                     after=round(after, 6), delta=delta, pct=pct,
                     direction=direction, tolerance=label, verdict=verdict)


def identical_metrics(before: EvalReport, after: EvalReport) -> bool:
    """두 eval이 suite·cases가 같고 **공통 지표 값이 전부 동일**한가(A C-2).

    sha256만 다르고 수치가 같다면 같은 러너를 한 번 돌려 파일만 둘로 나춘 것이다 —
    “동등”으로 통과시키면 측정 없는 제거가 다시 가능해진다. 지표를 하나 더 붙여
    피하는 경우를 막으려고 **공통 지표가 모두 같으면** 같은 측정으로 본다
    (하나라도 달라지면 측정이 있는 것이다).
    """
    if before.suite != after.suite or before.cases != after.cases:
        return False
    common = set(before.metrics) & set(after.metrics)
    if not common:
        return False
    for name in common:
        metric = before.metrics[name]
        other = after.metrics[name]
        if (round(metric.value, 6), metric.direction, metric.unit) != (
                round(other.value, 6), other.direction, other.unit):
            return False
    return True


def is_same_measurement(before: EvalReport, after: EvalReport) -> bool:
    """sha256이 같거나 지표 값이 완전히 같으면 같은 측정이다."""
    if before.sha256 and after.sha256 and before.sha256 == after.sha256:
        return True
    return identical_metrics(before, after)


def compare_evals(before: EvalReport, after: EvalReport, *,
                  tolerances: Mapping[str, str] | None = None,
                  require_same_suite: bool = True) -> EvalComparison:
    tolerances = tolerances or {}
    if before.sha256 and after.sha256 and before.sha256 == after.sha256:
        return EvalComparison(
            verdict=EvalVerdict.INCOMPARABLE,
            suite_before=before.suite, suite_after=after.suite, deltas=(),
            reasons=("before와 after의 sha256이 같다 — 두 측정이 아니다",),
            before_sha256=before.sha256, after_sha256=after.sha256)
    if identical_metrics(before, after):
        return EvalComparison(
            verdict=EvalVerdict.INCOMPARABLE,
            suite_before=before.suite, suite_after=after.suite, deltas=(),
            reasons=("before와 after의 지표 값이 완전히 같다 — 두 측정이 아니다",),
            before_sha256=before.sha256, after_sha256=after.sha256)
    if require_same_suite and before.suite != after.suite:
        return EvalComparison(
            verdict=EvalVerdict.INCOMPARABLE,
            suite_before=before.suite, suite_after=after.suite, deltas=(),
            reasons=(f"suite 불일치: {before.suite} vs {after.suite}",),
            before_sha256=before.sha256, after_sha256=after.sha256)
    deltas: list[EvalDelta] = []
    reasons: list[str] = []
    for name in sorted(before.metrics):
        metric_before = before.metrics[name]
        metric_after = after.metrics.get(name)
        if metric_after is None:
            reasons.append(f"missing:{name}")
            continue
        if metric_before.direction != metric_after.direction:
            reasons.append(f"direction-changed:{name}")
            continue
        delta = _judge_metric(metric_before, metric_after, tolerances)
        deltas.append(delta)
        pct = "" if delta.pct is None else f", {delta.pct:+.1f}%"
        reasons.append(
            f"{name}: {delta.before:g} → {delta.after:g} "
            f"({delta.delta:+g}{pct}, tol {delta.tolerance}) {delta.verdict}")
    if not deltas:
        return EvalComparison(
            verdict=EvalVerdict.INCOMPARABLE,
            suite_before=before.suite, suite_after=after.suite, deltas=(),
            reasons=tuple(reasons) or ("비교 가능한 지표가 없습니다",),
            before_sha256=before.sha256, after_sha256=after.sha256)
    verdicts = [d.verdict for d in deltas]
    if "regressed" in verdicts:
        overall = EvalVerdict.REGRESSED
    elif "improved" in verdicts:
        overall = EvalVerdict.IMPROVED
    else:
        overall = EvalVerdict.EQUIVALENT
    return EvalComparison(verdict=overall, suite_before=before.suite,
                          suite_after=after.suite, deltas=tuple(deltas),
                          reasons=tuple(reasons),
                          before_sha256=before.sha256, after_sha256=after.sha256)


def comparison_json(comparison: EvalComparison) -> str:
    """저장·재계산 대조용 정규화 JSON(§3.8 바이트 결정성)."""
    return json.dumps(comparison.to_dict(), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def report_json(report: EvalReport) -> str:
    return json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
