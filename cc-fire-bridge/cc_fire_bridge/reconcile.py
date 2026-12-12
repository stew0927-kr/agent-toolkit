"""unconfirmed 전이·사람 해석 (L8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import collect as collect_mod
from .config import Config
from .errors import CfbError
from .ledger import Ledger
from .models import Acceptance, Attempt, EVIDENCE_SCHEMA, now_ms, to_iso
from .text import canonical_json, sha256_hex


def stale_attempts(ledger: Ledger, *, after_min: int, now: int) -> list[Attempt]:
    fired_threshold = max(120_000, int(after_min) * 60_000 // 2)
    fired_ms = int(after_min) * 60_000
    out: list[Attempt] = []
    for attempt in ledger.list_attempts(status=["planned", "fired"], limit=10000):
        if attempt.created_ms > now:
            continue
        age = now - attempt.updated_ms
        if attempt.status == "planned":
            if now - attempt.created_ms >= fired_threshold:
                out.append(attempt)
        elif attempt.status == "fired":
            if age >= fired_ms:
                out.append(attempt)
    return out


def reconcile(ledger: Ledger, config: Config, *, after_min: int | None = None,
              now: int | None = None, dry_run: bool = False,
              patterns: Sequence[tuple[str, str]] = (),
              env: Mapping[str, str] | None = None) -> dict[str, Any]:
    now = now_ms() if now is None else int(now)
    after = int(after_min if after_min is not None
                else config.bridge.reconcile_after_min)
    stale = stale_attempts(ledger, after_min=after, now=now)
    stale_list = [{"attempt_id": a.attempt_id, "task_id": a.task_id,
                   "status": a.status,
                   "age_min": (now - a.updated_ms) // 60_000} for a in stale]
    if dry_run:
        return {"stale": stale_list, "transitioned": [], "resolved": [],
                "dry_run": True}
    transitioned = []
    for attempt in stale:
        from .task import task_from_snapshot
        task = task_from_snapshot(ledger.task_snapshot(attempt.task_fp))
        acceptance = Acceptance(overall="not_run", results=())
        evidence = collect_mod.build_evidence(
            ledger, config, attempt, task, acceptance=acceptance, headless=None,
            result_excerpt="", warnings=("CFB-W021",),
            error=CfbError("CFB-X006", detail="N분 안에 증거가 없습니다"), now=now)
        evidence["status"] = "unconfirmed"
        evidence["cost"] = {"total_micros": 0,
                            "usd": "0.00", "source": "unknown"}
        evidence["budget"] = collect_mod._empty_budget(
            attempt.budget_reservation_id, attempt.budget_est_micros, False, None)
        path, sha = collect_mod.write_evidence(
            config, evidence, task_id=attempt.task_id,
            attempt_id=attempt.attempt_id)
        updated = ledger.transition(
            attempt.attempt_id, "unconfirmed", actor="reconcile", now=now,
            error=CfbError("CFB-X006", detail="N분 안에 증거가 없습니다"),
            evidence_path=str(path), evidence_sha256=sha,
            warnings=("CFB-W021",), event_type="reconcile",
            payload_extra={"age_ms": now - attempt.updated_ms,
                           "threshold_ms": int(after) * 60_000})
        transitioned.append({"attempt_id": attempt.attempt_id,
                             "task_id": attempt.task_id,
                             "status": updated.status})
    return {"stale": stale_list, "transitioned": transitioned, "resolved": [],
            "dry_run": False}


def resolve(ledger: Ledger, config: Config, *, attempt_id: str, as_status: str,
            reason: str, actor: str, now: int | None = None,
            patterns: Sequence[tuple[str, str]] = (),
            env: Mapping[str, str] | None = None,
            from_file: Path | None = None,
            settle: bool = True,
            budget_client: Any = None) -> tuple[Attempt, Path]:
    now = now_ms() if now is None else int(now)
    if as_status not in ("collected", "failed"):
        raise CfbError("CFB-U006", detail=as_status)
    if not isinstance(reason, str) or len(reason.strip()) < 8:
        raise CfbError("CFB-U009", detail="사람 판단 사유가 필요합니다")
    attempt = ledger.get_attempt(attempt_id)
    if attempt.status not in ("unconfirmed", "fired"):
        raise CfbError("CFB-E118",
                       detail=f"{attempt.status} 시도는 resolve 대상이 아닙니다")
    from .task import task_from_snapshot
    task = task_from_snapshot(ledger.task_snapshot(attempt.task_fp))
    if as_status == "collected":
        if from_file is None:
            raise CfbError("CFB-E118",
                           detail="--as collected에는 증거 파일(--from-file)이 필요합니다")
        updated, _evidence = collect_mod.collect(
            ledger, config, attempt, task, source="file", path=from_file,
            patterns=patterns, env=env, budget_client=budget_client,
            settle=settle, now=now)
        ledger.add_event("resolve", task_id=attempt.task_id,
                         attempt_id=attempt.attempt_id, actor=actor,
                         payload={"as": "collected", "reason": reason,
                                  "settle": bool(settle)}, now=now)
        latest = _rewrite_latest(ledger, config, updated, task, now, warnings=[])
        return ledger.get_attempt(attempt_id), latest
    settled = False
    warnings: list[str] = []
    if settle and attempt.budget_reservation_id and budget_client is not None:
        result = budget_client.settle(attempt.budget_reservation_id,
                                      attempt.budget_est_micros)
        settled = result.ok
        if not result.ok:
            warnings.append("CFB-W005")
    elif not settle:
        settled = False
    error = CfbError("CFB-X006", detail="사람이 실패로 종결: " + reason)
    updated = ledger.transition(
        attempt.attempt_id, "failed", actor=actor, now=now, finished_ms=now,
        error=error, cost_micros=attempt.cost_micros,
        cost_source=attempt.cost_source or "unknown",
        budget_settled=settled, warnings=warnings, event_type="resolve",
        payload_extra={"as": "failed", "reason": reason,
                       "settle": bool(settle)})
    latest = _rewrite_latest(ledger, config, updated, task, now,
                             warnings=warnings)
    return updated, latest


def _rewrite_latest(ledger: Ledger, config: Config, attempt: Attempt, task,
                    now: int, *, warnings: Sequence[str]) -> Path:
    """latest.json = 그 시도 증거 사본 + 원장 오버레이(없으면 W033)."""
    evidence_path = Path(attempt.evidence_path) if attempt.evidence_path else None
    evidence: dict[str, Any] | None = None
    if evidence_path is not None and evidence_path.is_file():
        try:
            with open(evidence_path, "r", encoding="utf-8") as fh:
                evidence = json.load(fh)
        except (OSError, json.JSONDecodeError):
            evidence = None
    if evidence is None:
        from .task import task_from_snapshot
        acceptance = ledger.acceptance_of(attempt.attempt_id)
        evidence = collect_mod.build_evidence(
            ledger, config, attempt, task, acceptance=acceptance, headless=None,
            result_excerpt="", warnings=tuple(warnings) + ("CFB-W033",),
            error=(CfbError(attempt.error_code) if attempt.error_code else None),
            now=now)
    evidence["status"] = attempt.status
    evidence["generated_at"] = to_iso(now)
    evidence["timing"] = dict(evidence.get("timing") or {})
    evidence["timing"]["finished_at"] = (
        None if attempt.finished_ms is None else to_iso(attempt.finished_ms))
    evidence["budget"] = collect_mod._empty_budget(
        attempt.budget_reservation_id, attempt.budget_est_micros,
        attempt.budget_settled, attempt.cost_micros if attempt.budget_settled else None)
    evidence["error"] = (None if attempt.error_code is None else
                         {"code": attempt.error_code,
                          "message": (attempt.error_code)})
    return collect_mod.write_latest(config, evidence, task_id=attempt.task_id)
