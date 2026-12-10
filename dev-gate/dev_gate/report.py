"""리포트: JSON·Markdown·텍스트(§5.4).

stdout은 결과만, 진단은 stderr. 훅 스타일에서는 이유를 stdout **마지막 20줄**에 몰아
쓴다 — agent-hooks가 출력 꼬리 2000자만 보여 주기 때문(`guards.py` 899행).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

STATUS_LABEL = {
    "pass": "pass",
    "warn": "WARN",
    "block": "BLOCK",
    "human": "HUMAN",
    "error": "error",
    "skip": "skip",
    "info": "info",
}


def _short(paths, limit=4) -> str:
    values = list(paths or ())
    if not values:
        return "-"
    shown = ", ".join(str(v) for v in values[:limit])
    if len(values) > limit:
        shown += " …(+%d)" % (len(values) - limit)
    return shown


def build_payload(
    *,
    schema,
    verdict,
    mode,
    repo,
    base,
    head,
    changes,
    source,
    evidence,
    checks,
    cfg,
    lines,
    agent_pr,
    timings,
    version,
) -> dict:
    caught = list(verdict.caught_by)
    payload = {
        "schema": schema,
        "dev_gate_version": version,
        "verdict": verdict.verdict,
        "exit": verdict.exit,
        "mode": mode,
        "repo": repo,
        "base": base,
        "head": head,
        "source": source,
        "agent_pr": bool(agent_pr),
        "changes": [
            {"path": c.path, "status": c.status} for c in changes
        ][:200],
        "units": [unit.to_dict() for unit in evidence.units],
        "root_files": list(evidence.root_files),
        "lines": dict(lines),
        "bundle": evidence.bundle,
        "exec_critic": evidence.exec_critic,
        "merge_gate": evidence.merge_gate,
        "py_codegraph": {
            "new_cycles": evidence.new_cycles,
            "preexisting_cycles": evidence.preexisting,
            "uncovered_tests": evidence.uncovered,
            "units": (evidence.py_codegraph or {}).get("units", []),
        },
        "checks": [check.to_dict() for check in checks],
        "caught_by": caught,
        "standalone": getattr(verdict, "standalone", {}) or {},
        "reasons": list(verdict.reasons),
        "warnings": [check.detail for check in checks if check.status == "warn" and check.detail],
        "timings_ms": timings,
    }
    return payload


def _headline(payload) -> str:
    parts = ["dev-gate %s" % payload.get("verdict", "?"), "mode=%s" % payload.get("mode", "?")]
    base = payload.get("base") or {}
    if base.get("merge_base"):
        parts.append("base=%s(%s)" % (base.get("ref", "?"), str(base.get("merge_base"))[:7]))
    units = [unit.get("tool") for unit in payload.get("units") or []]
    parts.append("units=%s" % (",".join(units) if units else "-"))
    lines = payload.get("lines") or {}
    if lines.get("counted") is not None:
        parts.append("lines=%s/%s" % (lines.get("counted"), lines.get("limit")))
    return "  ".join(parts)


def render_text(payload, checks, *, style="plain") -> str:
    """CI 로그·훅 출력용 텍스트. 첫 줄 판정, 마지막 줄 기계용 요약."""
    rows = [_headline(payload)]
    if style == "hook":
        rows.insert(0, "dev-gate fast — not a merge verdict")
    ordered = sorted(
        checks,
        key=lambda c: (0 if c.status in ("block", "human", "error") else 1 if c.status == "warn" else 2),
    )
    for check in ordered:
        if check.status in ("skip", "info") and style == "hook":
            continue
        rows.append(
            "  %-6s %-8s %-12s %s"
            % (
                STATUS_LABEL.get(check.status, check.status),
                check.id,
                check.tool,
                ((check.code + " ") if check.code else "") + (check.detail or ""),
            )
        )
    standalone = payload.get("standalone") or {}
    if standalone:
        mg = standalone.get("merge_gate", "?")
        ec = standalone.get("exec_critic", "?")
        note = "merge-gate 단독이었으면 통과" if mg in ("PASS",) and payload.get("verdict") == "BLOCK" else ""
        rows.append("  standalone: merge-gate=%s exec-critic=%s  %s" % (mg, ec, note))
    caught = payload.get("caught_by") or []
    caught_text = ",".join(sorted({item.get("tool", "?") for item in caught})) or "-"
    rows.append(
        "dev-gate: verdict=%s exit=%d caught_by=%s"
        % (payload.get("verdict"), payload.get("exit", 0), caught_text)
    )
    if style == "hook":
        return "\n".join(rows[-20:]) + "\n"
    return "\n".join(rows) + "\n"


def render_markdown(payload, checks) -> str:
    badge = {"PASS": "✅ PASS", "WARN": "⚠️ WARN", "BLOCK": "⛔ BLOCK",
             "NEEDS_HUMAN": "🙋 NEEDS_HUMAN", "ERROR": "❌ ERROR"}.get(payload.get("verdict"), "?")
    rows = ["# dev-gate — %s" % badge, ""]
    rows.append("| 항목 | 값 |")
    rows.append("|---|---|")
    rows.append("| mode | `%s` |" % payload.get("mode"))
    base = payload.get("base") or {}
    rows.append("| base | `%s` → `%s` |" % (base.get("ref"), str(base.get("merge_base"))[:12]))
    rows.append("| head | `%s` |" % str(payload.get("head"))[:12])
    rows.append("| units | %s |" % _short([u.get("tool") for u in payload.get("units") or []]))
    rows.append("| agent_pr | `%s` |" % payload.get("agent_pr"))
    lines = payload.get("lines") or {}
    rows.append("| review size | %s / %s |" % (lines.get("counted", "-"), lines.get("limit", "-")))
    rows.append("")
    rows.append("## 판정을 막은 도구")
    caught = payload.get("caught_by") or []
    if caught:
        rows.append("| 도구 | 체크 | 코드 |")
        rows.append("|---|---|---|")
        for item in caught:
            rows.append("| `%s` | `%s` | `%s` |" % (item.get("tool"), item.get("check"), item.get("code") or "-"))
    else:
        rows.append("_없음_")
    rows.append("")
    rows.append("## 체크")
    rows.append("| 상태 | ID | 도구 | 코드 | 설명 |")
    rows.append("|---|---|---|---|---|")
    for check in checks:
        if check.status in ("skip", "info") and not check.detail:
            continue
        rows.append(
            "| %s | `%s` | `%s` | %s | %s |"
            % (
                STATUS_LABEL.get(check.status, check.status),
                check.id,
                check.tool,
                ("`%s`" % check.code) if check.code else "-",
                (check.detail or "").replace("|", "\\|")[:160],
            )
        )
    standalone = payload.get("standalone") or {}
    if standalone:
        rows.append("")
        rows.append("## 단독 실행과의 비교")
        rows.append("")
        rows.append("| 도구 단독 | 판정 |")
        rows.append("|---|---|")
        rows.append("| merge-gate | `%s` |" % standalone.get("merge_gate", "?"))
        rows.append("| exec-critic | `%s` |" % standalone.get("exec_critic", "?"))
    base = payload.get("base") or {}
    rows.append("")
    rows.append("## 재현")
    rows.append("")
    rows.append(
        "```bash\npython -m dev_gate check --mode %s --base %s\n```"
        % (payload.get("mode"), base.get("merge_base") or base.get("ref") or "origin/main")
    )
    return "\n".join(rows) + "\n"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=str(path.parent))
    try:
        handle.write(text)
        handle.close()
        os.replace(handle.name, path)
    except OSError:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def write_json(path, payload) -> None:
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    if str(path) == "-":
        import sys

        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        return
    _atomic_write(Path(path), json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n")


def write_markdown(path, text) -> None:
    _atomic_write(Path(path), text)
