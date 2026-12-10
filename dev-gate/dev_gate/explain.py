"""지난 판정의 근거를 사람 말로, 또는 여러 리포트를 도그푸딩 지표로 집계(§7.1, §14 Q8).

하위 도구를 **부르지 않는다** — 이미 저장된 JSON만 읽는다.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from .errors import DGError

SCHEMA = "dev-gate.check/1"

STATUS_ORDER = {"block": 0, "human": 1, "error": 2, "warn": 3, "pass": 4, "skip": 5, "info": 6}


def _load(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DGError("리포트를 읽을 수 없다: %s (%s)" % (path, exc), code="DG-U040")
    if not isinstance(data, dict) or not str(data.get("schema", "")).startswith("dev-gate.check/"):
        raise DGError("dev-gate.check/1 리포트가 아니다: %s" % path, code="DG-U040")
    return data


def explain_report(payload: dict, *, check_id: str | None = None) -> str:
    checks = payload.get("checks") or []
    rows = ["dev-gate %s  mode=%s" % (payload.get("verdict"), payload.get("mode")), ""]
    if check_id:
        checks = [c for c in checks if c.get("id") == check_id]
        if not checks:
            rows.append("체크 %s를 찾을 수 없다" % check_id)
    checks = sorted(checks, key=lambda c: STATUS_ORDER.get(c.get("status"), 9))
    for item in checks:
        rows.append(
            "%-6s %-8s %-12s %s"
            % (str(item.get("status")).upper(), item.get("id"), item.get("tool"),
               (str(item.get("code")) + " " if item.get("code") else "") + str(item.get("detail") or ""))
        )
    caught = payload.get("caught_by") or []
    if caught:
        rows.append("")
        rows.append("막은 도구: " + ", ".join(sorted({c.get("tool", "?") for c in caught})))
    standalone = payload.get("standalone") or {}
    if standalone:
        rows.append("단독 실행: merge-gate=%s exec-critic=%s"
                    % (standalone.get("merge_gate"), standalone.get("exec_critic")))
    if any(item.get("id") == "DG-C33" and item.get("status") == "block" for item in payload.get("checks") or []):
        rows.append("")
        rows.append("DG-C33: exec-critic verify와 merge-gate 격리 테스트 결과가 갈렸다.")
        rows.append("  두 실행의 차이: exec-critic은 git archive 사본 + env 화이트리스트,")
        rows.append("  merge-gate는 작업 트리 사본 + 감사 훅(sitecustomize) + 격리 홈이다.")
        rows.append("  네트워크·홈 경로·타임아웃을 먼저 확인하라.")
    bundle = payload.get("bundle") or {}
    if bundle:
        rows.append("")
        rows.append("번들: %s (attempt %s, 동결 커밋 %s, 규칙 %s)"
                    % (bundle.get("issue"), bundle.get("attempt"),
                       str(bundle.get("freeze_commit"))[:7], "ok" if bundle.get("rule_ok") else "위반"))
    base = payload.get("base") or {}
    rows.append("")
    rows.append("재현: python -m dev_gate check --mode %s --base %s"
                % (payload.get("mode"), base.get("merge_base") or base.get("ref")))
    return "\n".join(rows) + "\n"


def aggregate(directory: Path) -> dict:
    files = sorted(Path(directory).rglob("*.json"))
    payloads = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and str(data.get("schema", "")).startswith("dev-gate.check/"):
            payloads.append(data)
    verdicts = {}
    caught = {}
    missed = {}
    needs_human = {}
    bundles = 0
    agent_prs = 0
    timings = []
    for payload in payloads:
        verdicts[payload.get("verdict")] = verdicts.get(payload.get("verdict"), 0) + 1
        for item in payload.get("caught_by") or []:
            tool = item.get("tool", "?")
            caught[tool] = caught.get(tool, 0) + 1
        standalone = payload.get("standalone") or {}
        if payload.get("verdict") == "BLOCK":
            for tool, verdict in standalone.items():
                if verdict == "PASS":
                    missed[tool] = missed.get(tool, 0) + 1
        if payload.get("verdict") == "NEEDS_HUMAN":
            for item in payload.get("caught_by") or []:
                code = str(item.get("code") or "?")
                needs_human[code] = needs_human.get(code, 0) + 1
        if payload.get("bundle"):
            bundles += 1
        if payload.get("agent_pr"):
            agent_prs += 1
        total = (payload.get("timings_ms") or {}).get("total")
        if isinstance(total, int):
            timings.append(total)
    timings.sort()

    def percentile(values, ratio):
        if not values:
            return None
        index = min(len(values) - 1, max(0, int(round(ratio * (len(values) - 1)))))
        return values[index]

    return {
        "reports": len(payloads),
        "verdicts": verdicts,
        "caught_by": caught,
        "missed_by_single_tool": missed,
        "needs_human_reasons": needs_human,
        "bundle_ratio": (bundles / len(payloads)) if payloads else 0.0,
        "agent_pr_ratio": (agent_prs / len(payloads)) if payloads else 0.0,
        "duration_ms": {
            "p50": percentile(timings, 0.5),
            "p95": percentile(timings, 0.95),
            "mean": int(statistics.mean(timings)) if timings else None,
        },
    }


def render_aggregate(data: dict) -> str:
    rows = ["# dev-gate 도그푸딩 집계", ""]
    rows.append("| 지표 | 값 |")
    rows.append("|---|---|")
    rows.append("| 리포트 수 | %d |" % data.get("reports", 0))
    for verdict, count in sorted((data.get("verdicts") or {}).items()):
        rows.append("| 판정 %s | %d |" % (verdict, count))
    rows.append("| 번들 있는 비율 | %.0f%% |" % (100 * data.get("bundle_ratio", 0.0)))
    rows.append("| 에이전트 PR 비율 | %.0f%% |" % (100 * data.get("agent_pr_ratio", 0.0)))
    duration = data.get("duration_ms") or {}
    rows.append("| 소요 p50 / p95 | %s / %s ms |" % (duration.get("p50"), duration.get("p95")))
    rows.append("")
    rows.append("## caught_by")
    rows.append("")
    rows.append("| 도구 | 건수 |")
    rows.append("|---|---|")
    for tool, count in sorted((data.get("caught_by") or {}).items()):
        rows.append("| `%s` | %d |" % (tool, count))
    rows.append("")
    rows.append("## 단독이었으면 놓쳤을 건수")
    rows.append("")
    rows.append("| 도구 | BLOCK인데 단독은 PASS |")
    rows.append("|---|---|")
    for tool, count in sorted((data.get("missed_by_single_tool") or {}).items()):
        rows.append("| `%s` | %d |" % (tool, count))
    if not data.get("missed_by_single_tool"):
        rows.append("| (없음) | 0 |")
    rows.append("")
    rows.append("## NEEDS_HUMAN 사유")
    rows.append("")
    rows.append("| 코드 | 건수 |")
    rows.append("|---|---|")
    for code, count in sorted((data.get("needs_human_reasons") or {}).items()):
        rows.append("| `%s` | %d |" % (code, count))
    return "\n".join(rows) + "\n"


def run_explain(*, report=None, check=None, aggregate_dir=None, markdown=None) -> int:
    if aggregate_dir:
        data = aggregate(Path(aggregate_dir))
        text = render_aggregate(data)
        if markdown:
            Path(markdown).parent.mkdir(parents=True, exist_ok=True)
            Path(markdown).write_text(text, encoding="utf-8")
        else:
            Path(aggregate_dir)
            sys.stdout.write(text)
        return 0
    if not report:
        raise DGError("--report 또는 --aggregate가 필요하다", code="DG-U040")
    payload = _load(Path(report))
    sys.stdout.write(explain_report(payload, check_id=check))
    return 0
