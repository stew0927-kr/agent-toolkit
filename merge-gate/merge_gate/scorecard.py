"""JSON and Markdown renderers for check results."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TextIO

from .evaluator import CheckResult

STATUS_LABEL = {"pass": "PASS", "warn": "WARN", "block": "BLOCK", "skipped": "SKIP"}
VERDICT_COLOR = {"PASS": "\033[32m", "WARN": "\033[33m", "BLOCK": "\033[31m"}
RESET = "\033[0m"


def to_json(result: CheckResult) -> str:
    return json.dumps(result.to_dict(), ensure_ascii=False, indent=2, sort_keys=False)


def _escape(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def to_markdown(result: CheckResult) -> str:
    data = result.to_dict()
    lines: list[str] = []
    lines.append(f"# merge-gate report — {result.verdict}")
    lines.append("")
    lines.append(f"- 저장소: `{result.repo}`")
    lines.append(f"- 변경 소스: `{result.source}`")
    lines.append(f"- 생성: {result.generated_at}")
    lines.append(f"- 점수: **{result.score}/100** · tests_passed=`{str(result.tests_passed).lower()}` · "
                 f"merge_ready=`{str(result.merge_ready).lower()}` · trustworthy=`{str(result.trustworthy).lower()}`")
    if result.reasons:
        lines.append("")
        lines.append("**사유**")
        for reason in result.reasons:
            lines.append(f"- {reason}")
    lines.append("")

    lines.append("## 게이트")
    lines.append("")
    lines.append("| 게이트 | 상태 | 발견 | 비고 |")
    lines.append("|---|---|---:|---|")
    for name, gate in result.gates.items():
        note = gate.note or ""
        lines.append(f"| {name} | **{STATUS_LABEL.get(gate.status, gate.status)}** | {len(gate.findings)} | {_escape(note)} |")
    lines.append("")

    lines.append("## 발견")
    lines.append("")
    if result.findings:
        lines.append("| 코드 | 심각도 | 위치 | 설명 | 증거 |")
        lines.append("|---|---|---|---|---|")
        for finding in result.findings:
            location = finding.path or ""
            if finding.line:
                location += f":{finding.line}"
            evidence = finding.evidence or ""
            lines.append(
                f"| `{finding.code}` | {finding.severity} | {_escape(location)} | {_escape(finding.message)} | {_escape(evidence)} |"
            )
    else:
        lines.append("발견 없음.")
    lines.append("")

    stats = result.diff.stats
    lines.append("## diff")
    lines.append("")
    lines.append(f"- 파일 {stats.get('files', 0)}개 · 추가 {stats.get('added', 0)}줄 · 삭제 {stats.get('deleted', 0)}줄 · "
                 f"바이너리 {stats.get('binary', 0)}개 · 삭제 비율 {stats.get('deletion_ratio', 0):.1%}")
    largest = stats.get("largest")
    if largest:
        lines.append(f"- 최대 파일: `{largest['path']}` ({largest['bytes']} bytes)")
    if result.diff.changes:
        lines.append("")
        lines.append("| 파일 | 상태 | + | - |")
        lines.append("|---|---|---:|---:|")
        for change in result.diff.changes[:50]:
            lines.append(f"| `{_escape(change.path)}` | {change.status} | {change.added} | {change.deleted} |")
        if len(result.diff.changes) > 50:
            lines.append(f"| … 외 {len(result.diff.changes) - 50}개 | | | |")
    lines.append("")

    lines.append("## 테스트")
    lines.append("")
    tests = result.tests
    if tests.executed:
        lines.append(f"- 실행: 예 (격리={str(tests.isolated).lower()}) · 통과={str(tests.passed).lower()} · "
                     f"returncode={tests.returncode} · ran={tests.ran} · failed={tests.failed} · errors={tests.errors}")
    else:
        lines.append("- 실행: 아니오")
    lines.append("")

    lines.append("## 4겹 격리")
    lines.append("")
    if result.isolation:
        layers = result.isolation.layers
        lines.append("| 레이어 | 검증 |")
        lines.append("|---|---|")
        for name, label in (("workdir", "L1 임시 작업 디렉터리"), ("env", "L2 환경변수 화이트리스트"),
                            ("readonly", "L3 원본 변조 감시"), ("state", "L4 메모리·외부 상태 차단")):
            lines.append(f"| {label} | {'OK' if layers.get(name) else 'FAIL'} |")
        if result.isolation.violations:
            lines.append("")
            lines.append("위반:")
            for violation in result.isolation.violations:
                lines.append(f"- `{violation.get('code')}` {violation.get('path', '')}")
    else:
        lines.append("실행되지 않음.")
    lines.append("")

    lines.append("## 완료 기준")
    lines.append("")
    done = result.done
    lines.append(f"- 파일: `{done.file}` · 선언={str(done.declared).lower()} · 상태={done.status} · 증빙검증={str(done.evidence_verified).lower()}")
    if done.line:
        lines.append(f"- 선언: {_escape(done.line)}")
    if done.evidence:
        lines.append("")
        lines.append("| 증빙 | 존재 | 종류 |")
        lines.append("|---|---|---|")
        for item in done.evidence:
            lines.append(f"| `{_escape(item.get('path', ''))}` | {'OK' if item.get('exists') else 'MISSING'} | {item.get('kind', '')} |")
    lines.append("")
    lines.append("---")
    lines.append("`merge-gate` — 테스트 통과 ≠ 머지 가능")
    return "\n".join(lines) + "\n"


def write_reports(result: CheckResult, json_path: str | Path | None, markdown_path: str | Path | None) -> None:
    if json_path:
        path = Path(json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(to_json(result), encoding="utf-8")
    if markdown_path:
        path = Path(markdown_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(to_markdown(result), encoding="utf-8")


def _supports_color(stream: TextIO) -> bool:
    import os

    if os.environ.get("NO_COLOR"):
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def render_console(result: CheckResult, stream: TextIO | None = None) -> None:
    stream = stream or sys.stdout
    color = _supports_color(stream)
    verdict = result.verdict
    painted = f"{VERDICT_COLOR.get(verdict, '')}{verdict}{RESET}" if color else verdict
    stats = result.diff.stats
    stream.write(
        f"merge-gate v1.0.0  {result.source}  {stats.get('files', 0)} files  "
        f"+{stats.get('added', 0)}/-{stats.get('deleted', 0)}\n"
    )
    for name, gate in result.gates.items():
        label = STATUS_LABEL.get(gate.status, gate.status)
        note = f"  {gate.note}" if gate.note else ""
        stream.write(f"  {name:<10} {label:<6} findings={len(gate.findings)}{note}\n")
    stream.write(
        f"  verdict    {painted}  score {result.score}  "
        f"merge_ready={str(result.merge_ready).lower()} trustworthy={str(result.trustworthy).lower()}\n"
    )
    for reason in result.reasons[:8]:
        stream.write(f"  - {reason}\n")
