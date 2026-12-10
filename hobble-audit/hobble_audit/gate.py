"""게이트 (§9): 원장만 읽어 0/10/20을 낸다(D8).

`scanner`·`paths`를 import하지 않는다. 파일을 다시 스캔하지 않는다.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from . import eval_cmp, ledger
from .errors import gate_exit
from .models import (
    DEFAULT_MAX_SCAN_AGE_DAYS, DEFAULT_MEASURE_MAX_DAYS, Action, Confidence,
    Decision, EvalVerdict, FindingRow, GateReason, GateResult, Verdict,
    parse_iso,
)

SEVERITY_RANK = {"notice": 0, "warn": 1, "block": 2}
STRICT_PROMOTE = frozenset({
    "HOB-G002", "HOB-G005", "HOB-G006", "HOB-G012", "HOB-G020",
    "HOB-G022", "HOB-G023", "HOB-G024", "HOB-G025", "HOB-G026", "HOB-G027",
})


@dataclass(frozen=True)
class GatePolicy:
    strict: bool = False
    max_scan_age_days: int = DEFAULT_MAX_SCAN_AGE_DAYS
    measure_max_days: int = DEFAULT_MEASURE_MAX_DAYS
    enforce_measure_age: bool = False
    full_chain: bool = False
    rules_hash: str | None = None
    expect_head: str | None = None
    ignore_hash: str | None = None
    custom_rules: bool = False


def _reason(code: str, severity: str, message: str, *,
            finding_id: str | None = None, hint: str = "") -> GateReason:
    return GateReason(code=code, severity=severity, finding_id=finding_id,
                      message=message, hint=hint)


def _remove_integrity_reasons(decision: Decision, *,
                              finding_id: str | None = None) -> list[GateReason]:
    reasons: list[GateReason] = []
    missing = (decision.eval_before_json is None or decision.eval_after_json is None
               or decision.eval_delta_json is None or decision.eval_verdict is None)
    if missing:
        reasons.append(_reason(
            "HOB-G003", "block", "remove 결정에 eval before/after/delta/verdict가 없습니다",
            finding_id=finding_id, hint="eval 없이 지울 수 없습니다"))
        return reasons
    if decision.eval_verdict in (EvalVerdict.REGRESSED, EvalVerdict.INCOMPARABLE):
        reasons.append(_reason(
            "HOB-G004", "block",
            f"remove 결정의 eval verdict가 {decision.eval_verdict.value}입니다",
            finding_id=finding_id, hint="측정이 나쁘거나 비교 불가"))
    try:
        before_obj = json.loads(decision.eval_before_json or "{}")
        after_obj = json.loads(decision.eval_after_json or "{}")
    except json.JSONDecodeError:
        reasons.append(_reason("HOB-G003", "block", "저장된 eval JSON이 손상됐습니다",
                               finding_id=finding_id))
        return reasons
    before = eval_cmp.load_eval_dict(before_obj)
    after = eval_cmp.load_eval_dict(after_obj)
    if not before.sha256 or not after.sha256:
        reasons.append(_reason(
            "HOB-G019", "block", "eval before/after에 sha256이 없습니다(같은 측정인지 구분 불가)",
            finding_id=finding_id, hint="eval 파일을 --eval-before/--eval-after로 다시 만드세요"))
    elif before.sha256 == after.sha256:
        reasons.append(_reason(
            "HOB-G019", "block", "eval before와 after가 같은 측정(sha256 동일)입니다",
            finding_id=finding_id, hint="서로 다른 두 측정이 필요합니다"))
    elif eval_cmp.identical_metrics(before, after):
        reasons.append(_reason(
            "HOB-G019", "block", "eval before와 after의 지표 값이 완전히 같습니다(같은 측정)",
            finding_id=finding_id, hint="서로 다른 두 측정이 필요합니다"))
    try:
        recomputed = eval_cmp.comparison_json(
            eval_cmp.compare_evals(before, after))
    except Exception:  # pragma: no cover - 손상 방어
        recomputed = None
    if recomputed is not None and recomputed != (decision.eval_delta_json or ""):
        reasons.append(_reason(
            "HOB-G018", "block", "eval_delta_json이 before/after 재계산과 다릅니다",
            finding_id=finding_id, hint="eval 기록이 서로 맞지 않습니다"))
    return reasons


def reason_for(finding: FindingRow, decision: Decision | None, *,
               present: bool, today: str, policy: GatePolicy,
               now: str | None = None) -> GateReason | None:
    now = now or ""
    if decision is None:
        if finding.confidence is Confidence.HIGH:
            return _reason("HOB-G001", "block",
                           "high 후보에 결정이 없습니다", finding_id=finding.finding_id,
                           hint="decide <id> --action keep|remove|measure|defer")
        if finding.confidence is Confidence.MEDIUM:
            return _reason("HOB-G002", "warn",
                           "medium 후보에 결정이 없습니다", finding_id=finding.finding_id,
                           hint="decide <id> --action keep|measure|defer")
        return _reason("HOB-G014", "notice", "low 후보에 결정이 없습니다",
                       finding_id=finding.finding_id)
    action = decision.action
    if action is Action.KEEP:
        if len(decision.reason.strip()) < 8:
            return _reason("HOB-G016", "block", "keep 결정의 사유가 8자 미만입니다(원장 손상)",
                           finding_id=finding.finding_id,
                           hint="결정을 다시 남기세요")
        return None
    if action is Action.MEASURE:
        if policy.enforce_measure_age and now:
            age = _age_days(decision.decided_at, now)
            if age is not None and age > policy.measure_max_days:
                return _reason("HOB-G015", "block",
                               f"측정이 {age}일째 끝나지 않았습니다",
                               finding_id=finding.finding_id,
                               hint="측정을 끝내세요")
        return _reason("HOB-G006", "warn", "measure 대기 중입니다",
                       finding_id=finding.finding_id,
                       hint="evidence/eval을 실행하세요")
    if action is Action.DEFER:
        until = decision.defer_until or ""
        try:
            expire = (datetime.fromisoformat(until) + timedelta(days=1)).strftime(
                "%Y-%m-%dT00:00:00.000Z")
        except ValueError:
            return _reason("HOB-G007", "block", "defer 기한 형식이 손상됐습니다",
                           finding_id=finding.finding_id)
        if now and now >= expire:
            return _reason("HOB-G007", "block",
                           f"defer 기한({until} UTC)이 지났습니다",
                           finding_id=finding.finding_id,
                           hint="다시 결정하세요(날짜 경계는 UTC입니다)")
        return _reason("HOB-G008", "warn", f"defer 유효({until} UTC까지)",
                       finding_id=finding.finding_id)
    if action is Action.REMOVE:
        integrity = _remove_integrity_reasons(decision, finding_id=finding.finding_id)
        if integrity:
            return integrity[0]
        if present:
            return _reason("HOB-G005", "warn", "remove 결정이지만 파일에 아직 남아 있습니다",
                           finding_id=finding.finding_id, hint="제거를 적용하세요")
        return None
    return None


def _age_days(started: str, now: str) -> int | None:
    try:
        return (parse_iso(now) - parse_iso(started)).days
    except ValueError:
        return None


def summarize_counts(rows: Sequence[FindingRow]) -> dict[str, int]:
    counts = {"open": 0, "kept": 0, "measuring": 0, "removed": 0,
              "deferred": 0, "stale": 0, "total": 0}
    for row in rows:
        counts["total"] += 1
        if row.stale_since is not None:
            counts["stale"] += 1
            continue
        key = row.status.value
        counts[key] = counts.get(key, 0) + 1
    return counts


def _pluck(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def evaluate_gate(con: sqlite3.Connection, *, policy: GatePolicy,
                  now: str) -> GateResult:
    rows_all = ledger.current_findings(con, include_stale=True)
    present_rows = [r for r in rows_all if r.stale_since is None]
    latest = ledger.latest_decisions(con, finding_ids=[r.finding_id for r in present_rows])
    reasons: list[GateReason] = []
    seen_codes: set[tuple[str, str | None]] = set()

    def add(reason: GateReason) -> None:
        key = (reason.code, reason.finding_id)
        if key in seen_codes:
            return
        seen_codes.add(key)
        reasons.append(reason)

    today = now[:10]

    for row in present_rows:
        decision = latest.get(row.finding_id)
        primary = reason_for(row, decision, present=True, today=today,
                            policy=policy, now=now)
        if primary is not None:
            add(primary)
        if decision is not None and decision.action is Action.REMOVE:
            for extra in _remove_integrity_reasons(decision,
                                                   finding_id=row.finding_id):
                add(extra)
        if decision is not None:
            audit_row = con.execute(
                "SELECT payload_json FROM audit_events WHERE event_type='decision' "
                "AND subject_id=? ORDER BY id DESC LIMIT 1",
                (decision.decision_id,)).fetchone()
            if audit_row is None:
                add(_reason(
                    "HOB-G017", "block", "결정의 감사 기록이 없습니다(원장 손상)",
                    finding_id=row.finding_id, hint="export-ledger --verify/백업 복원"))
            else:
                try:
                    payload = json.loads(audit_row["payload_json"])
                except (TypeError, json.JSONDecodeError):
                    # 원장 손상을 "게이트 예외"로 터뜨리면 판정 자체가 사라진다 — 차단 사유로 낸다.
                    payload = None
                expected = ledger.digest_for_decision(decision)
                if not isinstance(payload, dict) or payload.get("decision_digest") != expected:
                    add(_reason(
                        "HOB-G017", "block",
                        "결정 다이제스트가 감사 기록과 다릅니다(변조 의심)",
                        finding_id=row.finding_id,
                        hint="export-ledger --verify/백업 복원"))

    # 결정 없이 사라진 high 후보(stale) — 파일 수정·삭제 또는 .hobbleignore 추가로
    # 원장에서 조용히 빠지는 우회를 막는다(A C-1). 측정 있는 remove는 해소로 본다.
    stale_rows = [r for r in rows_all if r.stale_since is not None]
    if stale_rows:
        stale_decisions = ledger.latest_decisions(
            con, finding_ids=[r.finding_id for r in stale_rows])
        for row in stale_rows:
            if row.confidence is not Confidence.HIGH:
                continue
            decision = stale_decisions.get(row.finding_id)
            resolved = False
            if decision is not None and decision.action is Action.REMOVE:
                try:
                    resolved = not _remove_integrity_reasons(
                        decision, finding_id=row.finding_id)
                except Exception:  # pragma: no cover - 손상된 저장 eval
                    resolved = False
            if resolved:
                continue
            add(_reason(
                "HOB-G026", "warn",
                "high 후보가 결정 없이 사라졌습니다(stale)",
                finding_id=row.finding_id,
                hint="파일 수정·삭제나 .hobbleignore 변경으로 stale이 됐습니다 — "
                     "remove 결정과 before/after eval을 남기거나 keep으로 되돌리세요"))

    # 스캔 신선도·완전성
    scan_row = con.execute(
        "SELECT * FROM runs WHERE command='scan' AND status='completed' "
        "ORDER BY finished_at DESC, started_at DESC LIMIT 1").fetchone()
    stats: Mapping[str, Any] = {}
    if scan_row is None:
        add(_reason("HOB-G010", "warn", "완료된 스캔이 없습니다",
                    hint="hobble-audit scan"))
    else:
        try:
            stats = json.loads(scan_row["stats_json"] or "{}")
        except json.JSONDecodeError:
            stats = {}
        finished = scan_row["finished_at"] or scan_row["started_at"]
        age = _age_days(finished, now)
        if age is not None and age > policy.max_scan_age_days:
            add(_reason(
                "HOB-G011", "warn",
                f"마지막 스캔이 {age}일 전입니다(허용 {policy.max_scan_age_days}일)",
                hint="다시 스캔하세요"))
        unexpected = stats.get("unexpected_skips")
        if unexpected is None:
            keys = ("size", "depth", "count", "binary", "encoding",
                    "symlink_out", "unreadable", "long_path", "unparsed")
            unexpected = sum(int((stats.get("skip_reasons") or {}).get(k, 0)) for k in keys)
        pairs_skipped = int(stats.get("pairs_skipped", 0) or 0)
        if unexpected or pairs_skipped:
            add(_reason(
                "HOB-G012", "warn",
                f"스캔이 일부를 건너뛰었습니다(skip {unexpected}건, "
                f"유사도 비교 {pairs_skipped}쌍 생략)",
                hint="--verbose로 건너뛴 파일을 확인하세요"))
        if stats.get("partial_scan"):
            unseen_row = con.execute(
                "SELECT count(*) FROM findings WHERE stale_since IS NULL "
                "AND last_run_id <> ?", (scan_row["run_id"],)).fetchone()
            unseen = int(unseen_row[0]) if unseen_row else 0
            if unseen:
                add(_reason(
                    "HOB-G020", "warn",
                    f"부분 스캔이라 {unseen}건을 판정하지 않았습니다",
                    hint="루트 전체를 스캔하세요"))
        ignored = int((stats.get("skip_reasons") or {}).get("ignored", 0))
        observed_count = int(stats.get("files_observed", 0) or 0)
        if ignored and (ignored / max(1, ignored + observed_count)) >= 0.5:
            add(_reason(
                "HOB-G023", "warn",
                f"하네스 표면의 절반 이상이 .hobbleignore로 빠졌습니다"
                f"({ignored} ignored / {observed_count} observed)",
                hint=".hobbleignore를 검토하세요"))
        surface = stats.get("surface_files")
        if surface is None:
            surface = stats.get("files_scanned", 0)
        if int(surface or 0) == 0:
            add(_reason(
                "HOB-G025", "warn",
                "스캔에서 하네스 표면 파일을 0개 찾았습니다",
                hint="--root가 하네스 표면이 있는 디렉터리인지 확인하세요(조용한 PASS 방지)"))
    stored_rules = ledger.read_meta(con, "rules_hash")
    if policy.rules_hash and stored_rules and policy.rules_hash != stored_rules:
        add(_reason("HOB-G013", "warn", "규칙 팩이 바뀌었습니다",
                    hint="다시 스캔하세요"))
    if policy.custom_rules:
        add(_reason(
            "HOB-G027", "warn",
            "<root>/rules/patterns.json 오버라이드를 사용했습니다",
            hint="사용자 규칙은 탐지 범위를 바꿉니다 — 배포 규칙과 대조하세요"))
    stored_ignore = ledger.read_meta(con, "ignore_hash")
    if policy.ignore_hash is not None and stored_ignore is not None \
            and policy.ignore_hash != stored_ignore:
        add(_reason("HOB-G022", "warn", ".hobbleignore가 바뀌었습니다",
                    hint="다시 스캔하세요"))
    # 감사 체인
    chain = ledger.verify_chain(con, limit=None if policy.full_chain else 10_000)
    if chain.state == "broken":
        add(_reason("HOB-G009", "block",
                    f"감사 체인이 깨졌습니다(audit id {chain.broken_at})",
                    hint="export-ledger --verify 또는 백업 복원"))
    elif chain.state == "partial":
        add(_reason(
            "HOB-G024", "notice",
            f"체인 검증이 최근 {chain.checked}행만 확인했습니다",
            hint="--full-chain 또는 --expect-head"))
    if policy.expect_head:
        if not chain.head:
            add(_reason(
                "HOB-G021", "block",
                "원장 머리가 없습니다(감사 기록 0행) — --expect-head와 대조할 수 없습니다",
                hint="교체·삭제 의심 — 백업과 대조하세요"))
        elif chain.head != policy.expect_head:
            add(_reason("HOB-G021", "block", "원장 머리가 기대값과 다릅니다",
                        hint="교체·삭제 의심 — 백업과 대조하세요"))

    if policy.strict:
        promoted: list[GateReason] = []
        for reason in reasons:
            if reason.code in STRICT_PROMOTE and reason.severity != "block":
                promoted.append(GateReason(code=reason.code, severity="block",
                                           finding_id=reason.finding_id,
                                           message=reason.message, hint=reason.hint))
            else:
                promoted.append(reason)
        reasons = promoted

    severities = {r.severity for r in reasons}
    if "block" in severities:
        verdict = Verdict.BLOCK
    elif "warn" in severities:
        verdict = Verdict.WARN
    else:
        verdict = Verdict.PASS
    counts = summarize_counts(rows_all)
    ordered = sorted(reasons, key=lambda r: (r.code, r.finding_id or ""))
    return GateResult(verdict=verdict, exit_code=gate_exit(verdict),
                      reasons=tuple(ordered), counts=counts,
                      chain=chain.state, checked_at=now)
