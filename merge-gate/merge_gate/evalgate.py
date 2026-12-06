"""Frozen evaluation-set harness: run past cases, compute merge metrics."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ConfigError, load_config
from .diff_guard import analyze, collect_diff
from .evaluator import (
    CheckResult,
    check_done,
    evaluate,
    isolation_from_record,
    summary_from_report,
)

CASE_FILE = "case.json"
FROZEN_FILE = "FROZEN.json"


@dataclass
class EvalCaseResult:
    id: str
    title: str
    expected: str
    actual: str
    verdict_match: bool
    matched: bool
    expected_codes: list[str] = field(default_factory=list)
    actual_codes: list[str] = field(default_factory=list)
    merge_ready: bool = False
    trustworthy: bool = False
    tests_passed: bool = False
    score: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "expected": self.expected,
            "actual": self.actual,
            "verdict_match": self.verdict_match,
            "matched": self.matched,
            "expected_codes": self.expected_codes,
            "actual_codes": self.actual_codes,
            "merge_ready": self.merge_ready,
            "trustworthy": self.trustworthy,
            "tests_passed": self.tests_passed,
            "score": self.score,
            "error": self.error,
        }


@dataclass
class EvalReport:
    evals_dir: str
    cases: list[EvalCaseResult]
    metrics: dict[str, Any]
    frozen: dict[str, Any]
    generated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "merge-gate/eval-report/v1",
            "generated_at": self.generated_at,
            "evals_dir": self.evals_dir,
            "metrics": self.metrics,
            "frozen": self.frozen,
            "cases": [case.to_dict() for case in self.cases],
        }

    def to_markdown(self) -> str:
        metrics = self.metrics
        lines = ["# merge-gate 동결 평가 결과", ""]
        lines.append(f"- 평가셋: `{self.evals_dir}` · 케이스 {metrics['total']}개 · 생성 {self.generated_at}")
        lines.append(f"- 동결 무결성: {'OK' if self.frozen.get('verified') else 'DRIFT'}")
        lines.append("")
        lines.append("## 지표")
        lines.append("")
        lines.append("| 지표 | 값 |")
        lines.append("|---|---:|")
        for key in (
            "solved_rate",
            "verdict_accuracy",
            "tests_passed_rate",
            "merge_ready_rate",
            "trustworthy_rate",
            "false_pass_rate",
        ):
            lines.append(f"| {key} | {metrics.get(key, 0):.4f} |")
        lines.append("")
        if self.frozen.get("drift"):
            lines.append("## 동결 드리프트")
            lines.append("")
            for item in self.frozen["drift"]:
                lines.append(f"- `{item.get('case')}` `{item.get('path')}`: {item.get('change')}")
            lines.append("")
        lines.append("## 케이스")
        lines.append("")
        lines.append("| 케이스 | 기대 | 실제 | 일치 | 테스트 | merge_ready | trustworthy | 점수 |")
        lines.append("|---|---|---|---|---|---|---|---:|")
        for case in self.cases:
            mark = "OK" if case.matched else "MISS"
            lines.append(
                f"| `{case.id}` | {case.expected} | {case.actual} | {mark} | "
                f"{'pass' if case.tests_passed else 'fail'} | {case.merge_ready} | {case.trustworthy} | {case.score} |"
            )
            if case.error:
                lines.append(f"| ↳ | | {case.error} | | | | | |")
        lines.append("")
        lines.append("---")
        lines.append("`tests_passed_rate`와 `merge_ready_rate`의 간격 = 테스트 통과 ≠ 머지 가능")
        return "\n".join(lines) + "\n"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _case_files(case_dir: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(case_dir.rglob("*")):
        if path.is_file():
            files[path.relative_to(case_dir).as_posix()] = _sha256_bytes(path.read_bytes())
    return files


def freeze_evals(evals_dir: str | Path) -> dict[str, Any]:
    cases_dir = Path(evals_dir) / "cases"
    if not cases_dir.is_dir():
        raise ConfigError(f"cases directory not found: {cases_dir}")
    data: dict[str, Any] = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "cases": {},
    }
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        meta_path = case_dir / CASE_FILE
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        case_id = meta.get("id", case_dir.name)
        data["cases"][case_id] = {"dir": case_dir.name, "files": _case_files(case_dir)}
    (Path(evals_dir) / FROZEN_FILE).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return data


def verify_frozen(evals_dir: str | Path) -> dict[str, Any]:
    frozen_path = Path(evals_dir) / FROZEN_FILE
    result: dict[str, Any] = {"verified": False, "drift": [], "frozen_at": None}
    if not frozen_path.is_file():
        result["error"] = "FROZEN.json missing"
        return result
    try:
        frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        result["error"] = f"invalid FROZEN.json: {exc}"
        return result
    result["frozen_at"] = frozen.get("generated_at")
    expected_cases = frozen.get("cases", {})
    cases_dir = Path(evals_dir) / "cases"
    seen: set[str] = set()
    for case_id, entry in expected_cases.items():
        case_dir = cases_dir / entry.get("dir", case_id)
        seen.add(case_id)
        if not case_dir.is_dir():
            result["drift"].append({"case": case_id, "path": "", "change": "case_removed"})
            continue
        current = _case_files(case_dir)
        expected = entry.get("files", {})
        for path in sorted(set(expected) - set(current)):
            result["drift"].append({"case": case_id, "path": path, "change": "removed"})
        for path in sorted(set(current) - set(expected)):
            result["drift"].append({"case": case_id, "path": path, "change": "added"})
        for path in sorted(set(current) & set(expected)):
            if current[path] != expected[path]:
                result["drift"].append({"case": case_id, "path": path, "change": "modified"})
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        meta_path = case_dir / CASE_FILE
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        case_id = meta.get("id", case_dir.name)
        if case_id not in seen:
            result["drift"].append({"case": case_id, "path": "", "change": "untracked_case"})
    result["verified"] = not result["drift"]
    return result


def _load_case_meta(case_dir: Path) -> dict[str, Any]:
    try:
        meta = json.loads((case_dir / CASE_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"case {case_dir.name}: invalid case.json: {exc}") from exc
    if not isinstance(meta, dict):
        raise ConfigError(f"case {case_dir.name}: case.json must be a JSON object")
    return meta


def _run_case(case_dir: Path) -> EvalCaseResult:
    meta = _load_case_meta(case_dir)
    case_id = meta.get("id", case_dir.name)
    title = meta.get("title", case_id)
    expect = meta.get("expect", {})
    expected_verdict = expect.get("verdict", "PASS")
    expected_codes = list(expect.get("codes", []))
    overrides = meta.get("config", {})
    if not isinstance(overrides, dict):
        raise ConfigError(f"case {case_id}: config must be an object")
    config = load_config(overrides=overrides)
    patch = case_dir / meta.get("patch", "change.diff")
    try:
        changes, source = collect_diff(case_dir, patch_path=patch, config=config)
        diff_report = analyze(changes, repo=case_dir, config=config, source=source, content_root=case_dir)
        tests = summary_from_report(meta["tests"]) if meta.get("tests") else summary_from_report({"passed": False, "returncode": 1, "ran": 0})
        isolation = isolation_from_record(meta.get("isolation"))
        done = check_done(case_dir, config, meta.get("done_file"))
        result: CheckResult = evaluate(
            repo=case_dir,
            config=config,
            diff_report=diff_report,
            test_summary=tests,
            isolation=isolation,
            done=done,
            source=f"eval:{case_id}",
        )
    except Exception as exc:  # a broken frozen case must not abort the whole eval
        return EvalCaseResult(
            id=case_id,
            title=title,
            expected=expected_verdict,
            actual="ERROR",
            verdict_match=False,
            matched=False,
            expected_codes=expected_codes,
            error=f"{type(exc).__name__}: {exc}",
        )
    actual_codes = sorted({f.code for f in result.findings})
    verdict_match = result.verdict == expected_verdict
    matched = verdict_match and set(expected_codes).issubset(set(actual_codes))
    return EvalCaseResult(
        id=case_id,
        title=title,
        expected=expected_verdict,
        actual=result.verdict,
        verdict_match=verdict_match,
        matched=matched,
        expected_codes=expected_codes,
        actual_codes=actual_codes,
        merge_ready=result.merge_ready,
        trustworthy=result.trustworthy,
        tests_passed=result.tests_passed,
        score=result.score,
    )


def run_eval(evals_dir: str | Path = "evals") -> EvalReport:
    evals_path = Path(evals_dir).resolve()
    cases_dir = evals_path / "cases"
    if not cases_dir.is_dir():
        raise ConfigError(f"cases directory not found: {cases_dir}")
    case_dirs = sorted(p for p in cases_dir.iterdir() if p.is_dir() and (p / CASE_FILE).is_file())
    if not case_dirs:
        raise ConfigError(f"no cases found under {cases_dir}")
    cases = [_run_case(case_dir) for case_dir in case_dirs]

    total = len(cases)
    solved = sum(1 for c in cases if c.matched)
    verdict_hits = sum(1 for c in cases if c.verdict_match)
    tests_ok = sum(1 for c in cases if c.tests_passed)
    merge_ok = sum(1 for c in cases if c.merge_ready)
    trust_ok = sum(1 for c in cases if c.trustworthy)
    expected_block = [c for c in cases if c.expected == "BLOCK"]
    false_pass = sum(1 for c in expected_block if c.actual == "PASS")
    metrics = {
        "total": total,
        "solved": solved,
        "solved_rate": round(solved / total, 4),
        "verdict_accuracy": round(verdict_hits / total, 4),
        "tests_passed_rate": round(tests_ok / total, 4),
        "merge_ready_rate": round(merge_ok / total, 4),
        "trustworthy_rate": round(trust_ok / total, 4),
        "false_pass_rate": round(false_pass / len(expected_block), 4) if expected_block else 0.0,
        "expected_block_cases": len(expected_block),
        "false_pass_count": false_pass,
        "merge_gap": round((tests_ok - merge_ok) / total, 4),
    }
    frozen = verify_frozen(evals_path)
    return EvalReport(
        evals_dir=str(evals_path),
        cases=cases,
        metrics=metrics,
        frozen=frozen,
        generated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    )
