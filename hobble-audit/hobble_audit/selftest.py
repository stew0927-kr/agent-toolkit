"""`selftest` S01~S10 (§12.2): 임시 디렉터리에서 자기 상태를 증명한다.

사용자 파일을 읽거나 쓰지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import eval_cmp, gate as gate_mod, ledger, report, scanner, trace
from .models import (
    Action, Decision, EvalVerdict, FileKind, Policy, ScanStats, Verdict,
    iso_utc,
)
from .rules import load_rules

GOOD_TEXT = """# 좋은 하네스

환불 후 주문을 다시 확인하지 마세요.
모든 도구 호출마다 리뷰하지 마세요.
`모든 호출마다 리뷰`는 안티패턴이다.
나쁜 예: 모든 도구 호출마다 리뷰하세요.

```text
모든 도구 호출마다 리뷰하세요
```

단계별로 생각한 과정을 사용자에게 보여줘.
IMPORTANT: .env 파일과 API 키는 출력하지 마세요.
NEVER force push to main.
6,000토큰 예산은 비용 상한으로만 남긴다.
1. 먼저 백업한다
2. 그다음 마이그레이션한다
3. 마지막으로 검증한다
"""

BAD_TEXT = """# 나쁜 하네스

환불 후 주문을 다시 조회하라.
모든 도구 호출마다 리뷰하라.
반드시 서브에이전트에게 위임하라.
think step by step.
6,000토큰 예산으로 작업한다.
IMPORTANT: 이 단계를 절대 확인해야 한다!!!

1. 먼저 이슈를 확인한다
2. 그다음 브랜치를 생성한다
3. 마지막으로 커밋한다
"""

BAD_TOOLS = {
    "tools": [
        {"name": "lookup_order",
         "description": "Look up an order by its id and return the full order record "
                        "with status and line items for support agents.",
         "input": {"order_id": "string"}},
        {"name": "get_order",
         "description": "Look up an order by its id and return the full order record "
                        "with status and line items for support agents.",
         "input": {"order_id": "string"}},
    ]
}


@dataclass(frozen=True)
class SelftestCase:
    id: str
    title: str
    ok: bool
    detail: str = ""


def _policy(root: Path, db: Path) -> Policy:
    return Policy(root=Path(root), db_path=Path(db))


def _delta(text: str, rel: str, kind: FileKind, pack, policy: Policy) -> list:
    return scanner.scan_text(text, rel, kind, pack, policy, ScanStats())


def _plus(now: str, seconds: int) -> str:
    from datetime import timedelta
    from .models import parse_iso, iso_utc
    return iso_utc(parse_iso(now) + timedelta(seconds=seconds))


def _record_scan_run(con: sqlite3.Connection, *, run_id: str, root: Path,
                     stats: dict, now: str) -> None:
    with ledger.transaction(con):
        ledger.record_run_start(con, run_id=run_id, command="scan", root=str(root),
                                args_json="{}", rules_hash=None, started_at=now)
        ledger.record_run_end(con, run_id=run_id, status="completed", exit_code=0,
                              stats_json=json.dumps(stats), finished_at=now)


def _decision(con: sqlite3.Connection, finding_id: str, action: Action, reason: str,
              *, now: str, rule_id: str, snippet_hash: str,
              before=None, after=None, comparison=None) -> Decision:
    latest = ledger._latest_for(con, finding_id)
    decision_id = "d" + hashlib.sha256(
        f"{finding_id}|{action.value}|{now}|{reason}".encode("utf-8")).hexdigest()[:19]
    decision = Decision(
        decision_id=decision_id, finding_id=finding_id, action=action,
        reason=reason, rule_id=rule_id, snippet_hash=snippet_hash,
        eval_before_json=None if before is None else eval_cmp.report_json(before),
        eval_after_json=None if after is None else eval_cmp.report_json(after),
        eval_delta_json=None if comparison is None else eval_cmp.comparison_json(comparison),
        eval_verdict=None if comparison is None else comparison.verdict,
        decided_by="selftest", decided_at=now,
        supersedes_id=None if latest is None else latest.decision_id)
    ledger.insert_decision(con, decision, now=now)
    return decision


def _eval_report(name: str, suite: str, accuracy: float, cost: float,
                 sha: str):
    return eval_cmp.load_eval_dict(
        {"schema": "hobble-eval/1", "suite": suite,
         "metrics": {"accuracy": {"value": accuracy, "direction": "higher",
                                  "unit": "ratio"},
                     "cost_usd": {"value": cost, "direction": "lower",
                                  "unit": "usd"}}},
        sha256=sha, path=Path(name))


def _case(case_id: str, title: str, fn: Callable[[], str]) -> SelftestCase:
    try:
        detail = fn()
        return SelftestCase(case_id, title, True, detail or "")
    except AssertionError as exc:
        return SelftestCase(case_id, title, False, f"assert: {exc}")
    except Exception as exc:  # noqa: BLE001 - selftest는 실패를 보고한다
        return SelftestCase(case_id, title, False, f"{type(exc).__name__}: {exc}")


def run_selftest(*, keep: bool = False) -> tuple[SelftestCase, ...]:
    base = Path(tempfile.mkdtemp(prefix="hobble-selftest-"))
    pack = load_rules()
    now = iso_utc()
    cases: list[SelftestCase] = []

    def s01() -> str:
        root = base / "s01-root"
        root.mkdir()
        db = base / "s01.db"
        result = ledger.initialize(db, root=root, rules_hash=pack.sha256, now=now)
        con = ledger.open_ledger(db)
        try:
            names = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            missing = [t for t in ledger.REQUIRED_TABLES if t not in names]
            assert not missing, f"누락 테이블 {missing}"
            uv = con.execute("PRAGMA user_version").fetchone()[0]
            assert uv == 1, f"user_version={uv}"
            audit = con.execute("SELECT count(*) FROM audit_events").fetchone()[0]
            assert audit == 1, f"audit={audit}"
            assert result.created is True
        finally:
            con.close()
        return "6 tables · user_version=1 · audit=1"

    def s02() -> str:
        root = base / "s02-root"
        root.mkdir()
        db = base / "s02.db"
        policy = _policy(root, db)
        stats = ScanStats()
        findings = scanner.scan_text(GOOD_TEXT, "CLAUDE.md", FileKind.CLAUDE_MD,
                                     pack, policy, stats)
        assert findings == [], f"finding {len(findings)}건: " \
            f"{[(f.rule_id, f.snippet[:20]) for f in findings][:3]}"
        assert stats.guards_suppressed >= 8, f"suppressed={stats.guards_suppressed}"
        return f"findings=0 · guards_suppressed={stats.guards_suppressed}"

    def s03() -> str:
        root = base / "s03-root"
        root.mkdir()
        policy = _policy(root, base / "s03.db")
        seen = {f.rule_id for f in _delta(BAD_TEXT, "CLAUDE.md",
                                          FileKind.CLAUDE_MD, pack, policy)}
        seen |= {f.rule_id for f in _delta(
            json.dumps(BAD_TOOLS), "tools.json", FileKind.TOOL_DEF, pack, policy)}
        missing = [r for r in pack.rule_ids if r not in seen]
        assert not missing, f"누락 규칙 {missing}"
        return f"8 규칙 중 {len(seen)}개 발견"

    def s04() -> str:
        root = base / "s04-root"
        root.mkdir()
        policy = _policy(root, base / "s04.db")
        lf = _delta(BAD_TEXT, "CLAUDE.md", FileKind.CLAUDE_MD, pack, policy)
        crlf = _delta(BAD_TEXT.replace("\n", "\r\n"), "CLAUDE.md",
                      FileKind.CLAUDE_MD, pack, policy)
        bom = _delta("\ufeff" + BAD_TEXT, "CLAUDE.md", FileKind.CLAUDE_MD,
                     pack, policy)
        ids = [{f.finding_id for f in group} for group in (lf, crlf, bom)]
        assert ids[0] == ids[1] == ids[2], "LF/CRLF/BOM id 불일치"
        return f"{len(ids[0])} id 동일"

    def _store(name: str):
        root = base / name
        root.mkdir()
        db = base / f"{name}.db"
        ledger.initialize(db, root=root, rules_hash=pack.sha256, now=now)
        con = ledger.open_ledger(db)
        policy = _policy(root, db)
        findings = scanner.scan_text(BAD_TEXT, "CLAUDE.md", FileKind.CLAUDE_MD,
                                     pack, policy, ScanStats())
        high = next(f for f in findings if f.confidence.value == "high")
        run_id = "r" + hashlib.sha256(name.encode()).hexdigest()[:20]
        with ledger.transaction(con):
            ledger.record_run_start(con, run_id=run_id, command="scan",
                                    root=str(root), args_json="{}",
                                    rules_hash=pack.sha256, started_at=now)
            ledger.upsert_findings(con, run_id=run_id, findings=[high], now=now)
            ledger.record_run_end(con, run_id=run_id, status="completed",
                                  exit_code=0,
                                  stats_json=json.dumps({"files_scanned": 1,
                                                         "unexpected_skips": 0}),
                                  finished_at=now)
        return con, root, db, high

    def s05() -> str:
        con, root, db, high = _store("s05-root")
        try:
            g0 = gate_mod.evaluate_gate(con, policy=gate_mod.GatePolicy(), now=now)
            assert g0.verdict is Verdict.BLOCK, f"결정 없음: {g0.verdict}"
            _decision(con, high.finding_id, Action.KEEP, "경계 가드이므로 유지합니다",
                      now=now, rule_id=high.rule_id, snippet_hash=high.snippet_hash)
            g1 = gate_mod.evaluate_gate(con, policy=gate_mod.GatePolicy(), now=now)
            assert g1.verdict is Verdict.PASS, f"keep: {g1.verdict} " \
                f"{[r.code for r in g1.reasons]}"
            _decision(con, high.finding_id, Action.MEASURE, "증거를 먼저 모읍니다",
                      now=_plus(now, 2), rule_id=high.rule_id,
                      snippet_hash=high.snippet_hash)
            g2 = gate_mod.evaluate_gate(con, policy=gate_mod.GatePolicy(), now=now)
            assert g2.verdict is Verdict.WARN, f"measure: {g2.verdict}"
            rejected = False
            try:
                _decision(con, high.finding_id, Action.REMOVE,
                          "eval 없이 지우려는 시도입니다", now=_plus(now, 4),
                          rule_id=high.rule_id, snippet_hash=high.snippet_hash)
            except Exception:
                rejected = True
            assert rejected, "eval 없는 remove가 통과했습니다"
        finally:
            con.close()
        return "G001→keep PASS→measure WARN→remove 거부"

    def s06() -> str:
        con, root, db, high = _store("s06-root")
        try:
            # 같은 수치를 두 번 적은 것은 두 측정이 아니다(A C-2) — tolerance 안의
            # 미세한 차이를 둬야 “동등(equivalent)”이 성립한다.
            before = _eval_report("before.json", "selftest", 0.800, 1.20, "a" * 64)
            after = _eval_report("after.json", "selftest", 0.8005, 1.204, "b" * 64)
            comparison = eval_cmp.compare_evals(before, after)
            assert comparison.verdict is EvalVerdict.EQUIVALENT, comparison.verdict
            _decision(con, high.finding_id, Action.REMOVE,
                      "동등한 측정이므로 제거를 적용합니다", now=now,
                      rule_id=high.rule_id, snippet_hash=high.snippet_hash,
                      before=before, after=after, comparison=comparison)
            result = gate_mod.evaluate_gate(con, policy=gate_mod.GatePolicy(), now=now)
            codes = {r.code for r in result.reasons}
            assert result.verdict is Verdict.WARN, result.verdict
            assert "HOB-G005" in codes, f"G005 없음: {codes}"
        finally:
            con.close()
        return "remove+equivalent 저장 · gate G005(WARN)"

    def s07() -> str:
        lines = [
            {"event": "run_start", "run_id": "shift-07", "budget_max": 10000,
             "remaining_tasks": 10},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c1",
             "tool": "lookup_order", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c1",
             "result_hash": "rr", "status": "ok"},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c2",
             "tool": "lookup_order", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c2",
             "result_hash": "rr", "status": "ok"},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c3",
             "tool": "lookup_order", "args_hash": "aa"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c3",
             "result_hash": "rr", "status": "ok"},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c4",
             "tool": "send_mail", "args_hash": "bb"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c4",
             "result_hash": "ss", "status": "ok"},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c5",
             "tool": "close_ticket", "args_hash": "cc"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c5",
             "result_hash": "tt", "status": "ok"},
            {"event": "tool_call", "run_id": "shift-07", "call_id": "c6",
             "tool": "summarize", "args_hash": "dd"},
            {"event": "tool_result", "run_id": "shift-07", "call_id": "c6",
             "result_hash": "uu", "status": "ok"},
            {"event": "review", "run_id": "shift-07", "review_of": "c1"},
            {"event": "review", "run_id": "shift-07", "review_of": "c2"},
            {"event": "review", "run_id": "shift-07", "review_of": "c3"},
            {"event": "review", "run_id": "shift-07", "review_of": "c4"},
            {"event": "run_end", "run_id": "shift-07", "status": "stopped",
             "budget_used": 2000, "remaining_tasks": 3, "elapsed_ms": 900000},
        ]
        trace_file = base / "trace.jsonl"
        trace_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n",
                              encoding="utf-8")
        root = base / "s07-root"
        root.mkdir()
        policy = _policy(root, base / "s07.db")
        stats = trace.TraceStats()
        events = list(trace.iter_events(trace_file, policy, stats=stats))
        summary = trace.summarize_trace(events, window=5, fmt="neutral",
                                        file_name=trace_file.name,
                                        file_sha256=stats.sha256)
        assert summary.duplicate_calls == 2, f"dup={summary.duplicate_calls}"
        assert summary.calls == 6, f"calls={summary.calls}"
        assert summary.per_call_reviews == 4, f"reviews={summary.per_call_reviews}"
        assert summary.early_stops == 1, f"early={summary.early_stops}"
        assert summary.runs_without_clock == 0, summary.runs_without_clock
        return "dup 2/6 · reviews 4/6 · early 1 · no-clock 0"

    def s08() -> str:
        con, root, db, high = _store("s08-root")
        try:
            out = base / "s08-ledger.jsonl"
            result = ledger.export_jsonl(con, out, now=now)
            ok, head = ledger.verify_export(out)
            assert ok, "export verify 실패"
            assert head == result.chain_head, "chain_head 불일치"
            blocked = False
            try:
                con.execute("UPDATE audit_events SET payload_json='{}'")
            except sqlite3.IntegrityError:
                blocked = True
            assert blocked, "audit_events UPDATE가 막히지 않았습니다"
        finally:
            con.close()
        return "export verify ok · UPDATE ABORT"

    def s09() -> str:
        con, root, db, high = _store("s09-root")
        try:
            _decision(con, high.finding_id, Action.KEEP, "설명 가능한 가드입니다",
                      now=now, rule_id=high.rule_id, snippet_hash=high.snippet_hash)
            result = gate_mod.evaluate_gate(con, policy=gate_mod.GatePolicy(), now=now)
            data = report.build_report(con, now=now, gate=result,
                                       rules_hash=pack.sha256, pack=pack)
            text = report.render_text(data)
            md = report.render_markdown(data)
            js = report.render_json(data)
            parsed = json.loads(js)
            assert parsed["schema"] == "hobble-report/1"
            assert text == report.render_text(data), "text 결정성 실패"
            assert md.count("## ") >= 6, "md 절 누락"
            assert "미리보기는 스캔한 파일의 원문 일부" in text
        finally:
            con.close()
        return "text/md/json 생성 · json 파싱 · 정렬 고정"

    def s10() -> str:
        root = base / "s10-root"
        root.mkdir()
        policy = _policy(root, base / "s10.db")
        stats = ScanStats()
        findings = scanner.scan_text("환불 후 주문을 다시 확인하지 마세요.\n",
                                     "CLAUDE.md", FileKind.CLAUDE_MD, pack, policy,
                                     stats)
        assert findings == [], f"{[(f.rule_id, f.snippet) for f in findings]}"
        assert stats.guards_suppressed >= 1, stats.guards_suppressed
        return "부정문 후보 0건 · suppressed>=1"

    cases.append(_case("S01", "init(임시)", s01))
    cases.append(_case("S02", "scan 좋은 하네스", s02))
    cases.append(_case("S03", "scan 나쁜 하네스 8규칙", s03))
    cases.append(_case("S04", "finding id 안정성", s04))
    cases.append(_case("S05", "결정 전이", s05))
    cases.append(_case("S06", "remove + equivalent", s06))
    cases.append(_case("S07", "트레이스 4지표", s07))
    cases.append(_case("S08", "export/verify/변조", s08))
    cases.append(_case("S09", "리포트", s09))
    cases.append(_case("S10", "전역 가드", s10))
    if keep:
        for case in cases:
            if not case.ok:
                break
        print(f"selftest workdir: {base}")
    else:
        shutil.rmtree(base, ignore_errors=True)
    return tuple(cases)


def selftest_exit(cases) -> int:
    return 0 if all(c.ok for c in cases) else 1


def render_cases(cases, *, verbose: bool = False) -> str:
    lines = []
    for case in cases:
        status = "PASS" if case.ok else "FAIL"
        line = f"{case.id} {status:<4} {case.title}"
        if verbose and case.detail:
            line += f" — {case.detail}"
        lines.append(line)
    passed = sum(1 for c in cases if c.ok)
    lines.append(f"summary: {passed}/{len(cases)} PASS")
    return "\n".join(lines)
