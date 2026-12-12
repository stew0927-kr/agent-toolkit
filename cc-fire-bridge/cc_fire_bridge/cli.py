"""argparse·봉투·main — 11개 명령 (L10)."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import doctor as doctor_mod
from . import selftest as selftest_mod
from .budget import BudgetClient, reservation_ttl
from .collect import (collect, hash_targets, write_blocked_evidence)
from .config import Config, load_config
from .errors import (CfbError, UsageError, exit_for)
from .executor import capture_paths, fire_cloud, run_local
from .gate import (approval_digest, budget_idem_key, evaluate_gates,
                   journal_step_key, make_approval, record_refusal)
from .journal import JournalClient
from .ledger import Ledger
from .models import (CLI_SCHEMA, PLAN_SCHEMA, TOOL_NAME, TOOL_VERSION,
                     Approval, Attempt, GateResult, RepoInfo, Task,
                     from_iso, now_ms, to_iso)
from .paths import check_input_file, check_out_path, resolve_repo, resolve_repo_head
from .prompt import assemble
from .reconcile import reconcile as reconcile_fn
from .reconcile import resolve as resolve_fn
from .report import build_report, build_status, render_markdown
from .task import load_task, task_from_snapshot, task_summary
from .text import (SECRET_PATTERNS, canonical_json, neutralize_escapes, redact,
                   redact_env, sanitize_controls, sanitize_preview)


# ── argparse ────────────────────────────────────────────────────────
class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # noqa: D401
        if "invalid choice" in message:
            raise UsageError("CFB-U003", detail=message)
        raise UsageError("CFB-U001", detail=message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="cc-fire-bridge",
                     description="control-room 작업 → Claude Code 실행기 어댑터")
    parser.add_argument("--config", default=None, help="bridge.toml 경로")
    parser.add_argument("--json", action="store_true", help="JSON 봉투만 출력")
    parser.add_argument("--verbose", action="store_true", help="오류 시 traceback")
    parser.add_argument("--actor", default=None, help="감사 기록자")
    parser.add_argument("--version", action="store_true", help="버전 출력")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, **kwargs) -> argparse.ArgumentParser:
        return sub.add_parser(name, **kwargs)

    p = add("init", help="원장 초기화")
    p.add_argument("--actor", default=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("plan", help="실행 계획(dry-run)")
    p.add_argument("--task", required=True)
    p.add_argument("--mode", default=None, choices=("local", "cloud"))
    p.add_argument("--approval-hash", default=None)
    p.add_argument("--allow-preview", action="store_true")
    p.add_argument("--show-prompt", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("fire", help="실행기 호출")
    p.add_argument("--task", required=True)
    p.add_argument("--mode", default=None, choices=("local", "cloud"))
    p.add_argument("--approval-hash", default=None)
    p.add_argument("--allow-preview", action="store_true")
    p.add_argument("--again", action="store_true")
    p.add_argument("--reason", default=None)
    p.add_argument("--wait", action="store_true")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("collect", help="증거 수집·판정")
    p.add_argument("--attempt", required=True)
    p.add_argument("--from-file", default=None)
    p.add_argument("--fetch", action="store_true")
    p.add_argument("--no-settle", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("reconcile", help="미확인 전이·해석")
    p.add_argument("--after-min", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--resolve", default=None)
    p.add_argument("--as", dest="as_status", default=None)
    p.add_argument("--reason", default=None)
    p.add_argument("--from-file", default=None)
    p.add_argument("--no-settle", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("approve", help="금지 태그 승인 해시 발급")
    p.add_argument("--task", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--expires-min", type=int, default=60)
    p.add_argument("--note", default=None)
    p.add_argument("--mode", default=None, choices=("local", "cloud"))
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("report", help="원장 보고")
    p.add_argument("--since", default="7d")
    p.add_argument("--task", default=None)
    p.add_argument("--format", default=None, choices=("md", "json"))
    p.add_argument("--record", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("status", help="짧은 상태")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("doctor", help="자가 진단")
    p.add_argument("--assumptions", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("selftest", help="자기 증명(네트워크 0)")
    p.add_argument("--keep", action="store_true")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = add("version", help="버전 출력")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return parser


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError, io.UnsupportedOperation):
            pass


# ── 출력 ────────────────────────────────────────────────────────────
class _Ctx:
    def __init__(self, args, config: Config | None, env: Mapping[str, str],
                 actor: str) -> None:
        self.args = args
        self.config = config
        self.env = env
        self.actor = actor


def _env_values(config: Config | None, env: Mapping[str, str]) -> list[str]:
    values: list[str] = []
    if config is not None:
        token = env.get(config.cloud.token_env)
        if token and len(token) >= 8:
            values.append(token)
    for name, value in env.items():
        if name.startswith("CFB_SECRET_") and value and len(value) >= 8:
            values.append(value)
    return values


def _clean_text(text: str, config: Config | None, env: Mapping[str, str]) -> str:
    text, _ = neutralize_escapes(text)
    text, _ = sanitize_controls(text)
    from .text import SECRET_PATTERNS
    patterns = tuple(SECRET_PATTERNS)
    if config is not None:
        patterns += tuple(config.patterns())
    text, _ = redact(text, patterns)
    text, _ = redact_env(text, _env_values(config, env))
    return text


def _emit(command: str, data: Any, warnings: Sequence[str], error: CfbError | None,
          *, json_mode: bool, human: Sequence[str], config: Config | None,
          env: Mapping[str, str]) -> int:
    exit_code = exit_for(error) if error is not None else _status_exit(data)
    if isinstance(data, Mapping) and "__exit__" in data:
        data = {key: value for key, value in data.items() if key != "__exit__"}
    envelope = {
        "schema": CLI_SCHEMA,
        "ok": error is None,
        "command": command,
        "at": to_iso(now_ms()),
        "data": data,
        "error": error.as_dict() if error is not None else None,
        "warnings": list(dict.fromkeys(warnings)),
    }
    if json_mode:
        text = canonical_json(envelope)
        sys.stdout.write(_clean_text(text, config, env) + "\n")
        sys.stdout.flush()
    else:
        if error is not None:
            sys.stderr.write(_clean_text(f"{error.code}: {error.message}",
                                         config, env) + "\n")
            if error.hint:
                sys.stderr.write(_clean_text(f"힌트: {error.hint}", config, env) + "\n")
        for line in human:
            sys.stdout.write(_clean_text(line, config, env) + "\n")
        for warning in envelope["warnings"]:
            sys.stderr.write(f"경고: {warning}\n")
        sys.stdout.flush()
    return exit_code


def _status_exit(data: Any) -> int:
    if not isinstance(data, Mapping):
        return 0
    if data.get("__exit__") is not None:
        return int(data["__exit__"])
    return 0


# ── 공통 ────────────────────────────────────────────────────────────
def _resolve_mode(args_mode: str | None, task: Task, config: Config) -> str:
    return args_mode or task.mode or config.bridge.default_mode


def _repo_or_empty(config: Config, warnings: list[str]) -> RepoInfo:
    try:
        return resolve_repo(config.repo.path)
    except CfbError as exc:
        if exc.code == "CFB-E106":
            warnings.append("CFB-W017")
            return RepoInfo(path=config.repo.path, real="", root_id="", head="",
                            dirty=None, head_source="none")
        raise


def _open_ledger(config: Config, *, readonly: bool = False) -> Ledger:
    return Ledger.open(config, readonly=readonly)


def _load_task(path: str, config: Config, *, repo_root: Path | None = None) -> Task:
    """CLI 입력 task.json — 링크/정션을 따라 읽지 않는다(§16.1)."""
    sealed = check_input_file(path)
    return load_task(sealed, repo_root=repo_root,
                     max_cost_micros=config.budget.hard_cap_micros)


def _budget_client(config: Config) -> BudgetClient | None:
    return BudgetClient(config) if config.budget.enabled else None


def _denial_error(gates: GateResult) -> CfbError:
    denial = gates.denials[0]
    return CfbError(denial.code, detail=denial.reason)


def _blocked_attempt(config: Config, ledger: Ledger, task: Task, *, mode: str,
                     idem_key: str, error: CfbError, actor: str, now: int,
                     env: Mapping[str, str], warnings: Sequence[str] = ()
                     ) -> Attempt:
    attempt_id = ledger.new_attempt_id()
    seq = ledger.next_attempt_seq(task.task_id)
    path, sha = write_blocked_evidence(
        config, task, attempt_id=attempt_id, attempt_seq=seq, mode=mode,
        idem_key=idem_key, pre_hashes={}, error=error,
        warnings=warnings, env=env, now=now)
    return ledger.insert_blocked(task=task, mode=mode, idem_key=idem_key,
                                 error=error, actor=actor, now=now,
                                 attempt_id=attempt_id, attempt_seq=seq,
                                 evidence_path=str(path), evidence_sha256=sha)


# ── 명령 ────────────────────────────────────────────────────────────
def cmd_init(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    data = Ledger.init(config, actor=ctx.actor)
    human = [f"원장 초기화: {data['db']}",
             f"root_id: {data['root_id']} · events {data['chain']['events']}",
             f"체인: {'정상' if data['chain']['ok'] else '손상'}"]
    return data, list(data.get("warnings") or []), {"human": human}


def cmd_plan(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    args = ctx.args
    task = _load_task(args.task, config)
    warnings: list[str] = []
    repo = _repo_or_empty(config, warnings)
    mode = _resolve_mode(args.mode, task, config)
    ledger = _open_ledger(config)
    try:
        assembled = assemble(task, head=repo.head, config=config, mode=mode)
        gates = evaluate_gates(config, task, ledger, repo, mode=mode,
                               approval_hash=args.approval_hash,
                               allow_preview=args.allow_preview,
                               now=now_ms(), env=ctx.env,
                               budget=_budget_client(config), reserve=False)
        warnings.extend(gates.warnings)
        prompt_data: dict[str, Any] = {
            "sha256": assembled.sha256, "bytes": assembled.bytes,
            "preview": sanitize_preview(assembled.text, max_chars=120)}
        if args.show_prompt:
            prompt_data["text"] = assembled.text
        data = {
            "schema": PLAN_SCHEMA,
            "task": task_summary(task),
            "prompt": prompt_data,
            "mode": mode,
            "idem_key": gates.idem_key,
            "checks": list(gates.checks),
            "denials": [{"code": d.code, "reason": d.reason} for d in gates.denials],
            "warnings": list(dict.fromkeys(warnings)),
            "est_micros": gates.est_micros,
            "est_usd": _usd(gates.est_micros),
            "budget": {"preflight": True, "enabled": config.budget.enabled},
            "__exit__": 0 if gates.allowed else 2,
        }
        human = [f"작업 {task.task_id}: {task.title}",
                 f"모드 {mode} · 예상 상한 ${_usd(gates.est_micros)}",
                 f"프롬프트 {assembled.bytes} B sha256 {assembled.sha256[:12]}",
                 f"멱등키 {gates.idem_key[:12]}"]
        for check in gates.checks:
            human.append(f"  {check['id']}: {'ok' if check['ok'] else 'DENY'} "
                         f"{check['detail']}")
        for denial in gates.denials:
            human.append(f"거절 {denial.code}: {denial.reason}")
        if args.show_prompt:
            human.append("")
            human.append(assembled.text)
        return data, list(dict.fromkeys(warnings)), {"human": human}
    finally:
        ledger.close()


def cmd_fire(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    args = ctx.args
    if args.wait and args.no_wait:
        raise UsageError("CFB-U002", detail="--wait / --no-wait")
    if args.again and not args.reason:
        raise UsageError("CFB-U009", detail="--again에는 --reason이 필요합니다")
    if args.reason and not args.again:
        raise UsageError("CFB-U002", detail="--reason은 --again과 함께만")
    if args.reason is not None and len(args.reason.strip()) < 8:
        raise UsageError("CFB-U009", detail=args.reason)
    task = _load_task(args.task, config)
    repo = resolve_repo(config.repo.path)
    if not repo.head:
        raise CfbError("CFB-E108", detail="저장소 HEAD를 해석할 수 없습니다")
    mode = _resolve_mode(args.mode, task, config)
    ledger = _open_ledger(config)
    warnings: list[str] = []
    try:
        regime = evaluate_gates(config, task, ledger, repo, mode=mode,
                                approval_hash=args.approval_hash,
                                allow_preview=args.allow_preview,
                                again=args.again, reason=args.reason or "",
                                now=now_ms(), env=ctx.env,
                                budget=_budget_client(config), reserve=True)
        warnings.extend(regime.warnings)
        now = now_ms()
        if not regime.allowed:
            error = _denial_error(regime)
            ledger.record_call(task_id=task.task_id, attempt_id=None, mode=mode,
                               outcome="refused", now=now)
            attempt = _blocked_attempt(config, ledger, task, mode=mode,
                                       idem_key=regime.idem_key, error=error,
                                       actor=ctx.actor, now=now, env=ctx.env,
                                       warnings=warnings)
            data = _fire_data(attempt, attempt.evidence_path, None)
            return data, warnings, {"human": _fire_human(attempt, error),
                                    "error": error}
        assembled = assemble(task, head=repo.head, config=config, mode=mode)
        idem = regime.idem_key
        attempt_id = ledger.new_attempt_id()
        seq = ledger.next_attempt_seq(task.task_id)
        pre = hash_targets(task, repo)
        journal_client = JournalClient(config) if config.journal.enabled else None
        run_name = f"{config.journal.run_prefix}:{task.task_id}:{seq}"
        lease_token: str | None = None
        journal_ready = False
        if journal_client is not None:
            try:
                rc, _ = journal_client.start(run_name)
                if rc in (0,):
                    journal_ready = True
                elif config.journal.required:
                    raise CfbError("CFB-G014", detail=f"journal start exit {rc}")
                else:
                    warnings.append("CFB-W029")
            except CfbError:
                if config.journal.required:
                    raise
                warnings.append("CFB-W029")
        budget_client = _budget_client(config)
        reservation_id = None
        ttl = reservation_ttl(config, mode)
        if budget_client is not None:
            decision = budget_client.gate(
                task_id=task.task_id, est_micros=int(task.max_cost_micros),
                idem_key=idem,
                budget_idem_key=budget_idem_key(idem, attempt_id), ttl_sec=ttl)
            if not decision.allowed:
                error = CfbError(decision.code, detail=decision.reason)
                attempt = _blocked_attempt(config, ledger, task, mode=mode,
                                           idem_key=idem, error=error,
                                           actor=ctx.actor, now=now, env=ctx.env,
                                           warnings=warnings)
                data = _fire_data(attempt, attempt.evidence_path, None)
                return data, warnings, {"human": _fire_human(attempt, error),
                                        "error": error}
            reservation_id = decision.reservation_id
            if decision.raw.get("idempotent_hit"):
                warnings.append("CFB-W037")
        if journal_client is not None and journal_ready:
            lease_ttl = min(86400, int(
                config.local.timeout_sec if mode == "local"
                else config.cloud.timeout_sec) + 120)
            rc, data_step = journal_client.step(
                run_name, journal_step_key(idem, attempt_id), lease_ttl)
            if rc != 0:
                _void(budget_client, reservation_id, warnings)
                error = CfbError("CFB-G014", detail=f"journal step exit {rc}")
                attempt = _blocked_attempt(config, ledger, task, mode=mode,
                                           idem_key=idem, error=error,
                                           actor=ctx.actor, now=now, env=ctx.env,
                                           warnings=warnings)
                data = _fire_data(attempt, attempt.evidence_path, None)
                return data, warnings, {"human": _fire_human(attempt, error),
                                        "error": error}
            lease_token = str((data_step or {}).get("lease_token") or "")
            rc2, _ = journal_client.intent(run_name, lease_token, idem)
            if rc2 != 0:
                _void(budget_client, reservation_id, warnings)
                error = CfbError("CFB-G014", detail=f"journal intent exit {rc2}")
                attempt = _blocked_attempt(config, ledger, task, mode=mode,
                                           idem_key=idem, error=error,
                                           actor=ctx.actor, now=now, env=ctx.env,
                                           warnings=warnings)
                data = _fire_data(attempt, attempt.evidence_path, None)
                return data, warnings, {"human": _fire_human(attempt, error),
                                        "error": error}
        try:
            attempt = ledger.insert_planned(
                task=task, attempt_id=attempt_id, mode=mode, idem_key=idem,
                est_micros=int(task.max_cost_micros), approval=regime.approval,
                pre_hashes=pre, reservation_id=reservation_id,
                actor=ctx.actor, now=now)
        except CfbError as exc:
            _void(budget_client, reservation_id, warnings)
            if journal_client is not None and journal_ready and lease_token:
                try:
                    journal_client.complete(run_name, lease_token, "none",
                                            attempt_id)
                except CfbError:
                    warnings.append("CFB-W029")
            if exc.code in ("CFB-G011", "CFB-G007"):
                data = {"attempt": None, "status": "blocked",
                        "evidence_path": None, "cost": None,
                        "session": {"id": None, "url": None}}
                return data, warnings, {"human": [f"거절 {exc.code}: {exc.message}"],
                                        "error": exc}
            raise
        ledger.record_call(task_id=task.task_id, attempt_id=attempt.attempt_id,
                           mode=mode, outcome="fired", now=now)
        if regime.override is not None:
            ledger.add_event("override", task_id=task.task_id,
                             attempt_id=attempt.attempt_id, actor=ctx.actor,
                             payload={**regime.override, "reason": args.reason or ""},
                             now=now)
        patterns = tuple(config.patterns())
        if mode == "local":
            capture = capture_paths(config.attempts_dir() / attempt.attempt_id)
            check_out_path(capture.stdout.parent, allow_dir=True)
            capture.make()

            def on_spawn(pid: int) -> None:
                ledger.transition(attempt.attempt_id, "fired", actor=ctx.actor,
                                  now=now_ms(), stdout_path=str(capture.stdout),
                                  stderr_path=str(capture.stderr),
                                  warnings=warnings)

            outcome = run_local(config, assembled.text, cwd=Path(repo.real),
                                capture=capture, patterns=patterns,
                                on_spawn=on_spawn, env=ctx.env)
            if outcome.kind == "failed":
                error = CfbError("CFB-X002", detail=outcome.error_code or "spawn 실패")
                evidence_path = _write_local_failure_evidence(
                    config, ledger, task, attempt, error=error, env=ctx.env,
                    warnings=warnings)
                _void(budget_client, reservation_id, warnings)
                attempt = ledger.transition(
                    attempt.attempt_id, "failed", actor=ctx.actor,
                    finished_ms=now_ms(), now=now_ms(), error=error,
                    evidence_path=str(evidence_path) if evidence_path else None,
                    warnings=warnings, cost_source="none", budget_settled=True)
                data = _fire_data(attempt, str(evidence_path) if evidence_path else None,
                                  None)
                data["__exit__"] = 1
                return data, warnings, {"human": _fire_human(attempt, error)}
            attempt = ledger.get_attempt(attempt.attempt_id)
            if args.wait or (not args.no_wait):
                attempt, evidence = collect(
                    ledger, config, attempt, task, source="local",
                    patterns=patterns, env=ctx.env, budget_client=budget_client,
                    journal=None, settle=not _no_settle(args))
                warnings = list(attempt.warnings)
                data = _fire_data(attempt, attempt.evidence_path, evidence)
                data["__exit__"] = 0 if attempt.status == "collected" else 1
                if journal_client is not None and journal_ready and lease_token:
                    _journal_complete(journal_client, run_name, lease_token,
                                      attempt, warnings, ctx.actor, ledger)
                return data, warnings, {"human": _fire_human(attempt, None)}
            data = _fire_data(attempt, None, None)
            data["__exit__"] = 0
            return data, warnings, {"human": _fire_human(attempt, None)}
        # cloud
        cloud = fire_cloud(config, assembled.text, attempt_id=attempt.attempt_id,
                           task_id=task.task_id, idem_key=idem, patterns=patterns,
                           env=ctx.env)
        warnings.extend(cloud.warnings)
        if cloud.kind == "fired":
            attempt = ledger.transition(
                attempt.attempt_id, "fired", actor=ctx.actor, now=now_ms(),
                session_id=cloud.session_id, session_url=cloud.session_url,
                warnings=warnings)
            if journal_client is not None and journal_ready and lease_token:
                _journal_complete(journal_client, run_name, lease_token, attempt,
                                  warnings, ctx.actor, ledger)
            data = _fire_data(attempt, None, None)
            data["__exit__"] = 0
            return data, warnings, {"human": _fire_human(attempt, None)}
        if cloud.kind == "blocked":
            error = CfbError(cloud.error_code or "CFB-X007", detail=cloud.detail)
            evidence_path = _write_cloud_evidence(config, ledger, task, attempt,
                                                  status="blocked", error=error,
                                                  cloud=cloud, env=ctx.env,
                                                  warnings=warnings)
            _void(budget_client, reservation_id, warnings)
            attempt = ledger.transition(
                attempt.attempt_id, "blocked", actor=ctx.actor, now=now_ms(),
                finished_ms=now_ms(), error=error,
                evidence_path=str(evidence_path) if evidence_path else None,
                warnings=warnings, budget_settled=True,
                payload_extra={"retry_after": cloud.retry_after})
            data = _fire_data(attempt, str(evidence_path) if evidence_path else None,
                              None)
            return data, warnings, {"human": _fire_human(attempt, error),
                                    "error": error}
        # unconfirmed
        error = CfbError(cloud.error_code or "CFB-X008", detail=cloud.detail)
        evidence_path = _write_cloud_evidence(config, ledger, task, attempt,
                                              status="unconfirmed", error=error,
                                              cloud=cloud, env=ctx.env,
                                              warnings=warnings)
        attempt = ledger.transition(
            attempt.attempt_id, "unconfirmed", actor=ctx.actor, now=now_ms(),
            error=error, evidence_path=str(evidence_path) if evidence_path else None,
            warnings=warnings)
        data = _fire_data(attempt, str(evidence_path) if evidence_path else None, None)
        return data, warnings, {"human": _fire_human(attempt, error),
                                "error": error}
    finally:
        ledger.close()


def _no_settle(args) -> bool:
    return bool(getattr(args, "no_settle", False))


def _void(budget_client: BudgetClient | None, reservation_id: str | None,
          warnings: list[str]) -> None:
    if budget_client is None or reservation_id is None:
        return
    result = budget_client.void(reservation_id)
    if not result.ok:
        warnings.append("CFB-W005")


def _journal_complete(journal: JournalClient, run_name: str, token: str,
                      attempt: Attempt, warnings: list[str], actor: str,
                      ledger: Ledger) -> None:
    effect = {"collected": "applied", "blocked": "none", "failed": "none"}.get(
        attempt.status, "unknown")
    if attempt.status == "failed" and attempt.exit_code is not None:
        effect = "unknown"
    try:
        rc, _ = journal.complete(run_name, token, effect, attempt.attempt_id)
        if rc != 0:
            warnings.append("CFB-W029")
    except CfbError:
        warnings.append("CFB-W029")


def _usd(micros: int) -> str:
    from .money import format_micros
    return format_micros(int(micros))


def _fire_data(attempt: Attempt | None, evidence_path: str | None,
               evidence: Mapping[str, Any] | None) -> dict[str, Any]:
    if attempt is None:
        return {"attempt": None, "evidence_path": evidence_path, "cost": None,
                "status": "blocked", "session": {"id": None, "url": None}}
    cost = None
    if evidence and isinstance(evidence.get("cost"), Mapping):
        cost = dict(evidence["cost"])
    return {
        "attempt": _attempt_dict(attempt),
        "evidence_path": evidence_path,
        "cost": cost or {"total_micros": int(attempt.cost_micros or 0),
                         "usd": _usd(attempt.cost_micros or 0),
                         "source": attempt.cost_source or "unknown"},
        "status": attempt.status,
        "session": {"id": attempt.session_id, "url": attempt.session_url},
    }


def _attempt_dict(attempt: Attempt) -> dict[str, Any]:
    return {
        "attempt_id": attempt.attempt_id, "task_id": attempt.task_id,
        "attempt_seq": attempt.attempt_seq, "mode": attempt.mode,
        "status": attempt.status, "idem_key": attempt.idem_key,
        "cost_micros": attempt.cost_micros, "cost_usd": _usd(attempt.cost_micros or 0),
        "cost_source": attempt.cost_source, "exit_code": attempt.exit_code,
        "error_code": attempt.error_code, "warnings": list(attempt.warnings),
        "created_at": to_iso(attempt.created_ms),
        "updated_at": to_iso(attempt.updated_ms),
        "finished_at": to_iso(attempt.finished_ms),
        "budget": {"reservation_id": attempt.budget_reservation_id,
                   "settled": attempt.budget_settled,
                   "est_micros": attempt.budget_est_micros},
        "session": {"id": attempt.session_id, "url": attempt.session_url},
    }


def _fire_human(attempt: Attempt, error: CfbError | None) -> list[str]:
    lines = [f"시도 {attempt.attempt_id} → {attempt.status}"]
    lines.append(f"비용 ${_usd(attempt.cost_micros or 0)} "
                 f"({attempt.cost_source or 'unknown'})")
    if attempt.error_code:
        lines.append(f"오류 {attempt.error_code}")
    if error is not None and error.hint:
        lines.append(f"힌트: {error.hint}")
    return lines


def _write_local_failure_evidence(config: Config, ledger: Ledger, task: Task,
                                  attempt: Attempt, *, error: CfbError,
                                  env: Mapping[str, str],
                                  warnings: Sequence[str]) -> Path | None:
    from .collect import _prepare
    attempt = replace(attempt, error_code=error.code)
    from .collect import build_evidence
    from .models import Acceptance
    evidence = build_evidence(ledger, config, attempt, task,
                              acceptance=Acceptance(overall="not_run", results=()),
                              headless=None, result_excerpt="",
                              warnings=tuple(warnings) + ("CFB-W005",),
                              error=error, now=now_ms())
    evidence["status"] = "failed"
    from .collect import write_evidence
    path, sha = write_evidence(config, evidence, task_id=task.task_id,
                               attempt_id=attempt.attempt_id)
    return path


def _write_cloud_evidence(config: Config, ledger: Ledger, task: Task,
                          attempt: Attempt, *, status: str, error: CfbError,
                          cloud, env: Mapping[str, str],
                          warnings: Sequence[str]) -> Path | None:
    from .collect import build_evidence, write_evidence
    from .models import Acceptance
    temp = replace(attempt, session_id=cloud.session_id,
                   session_url=cloud.session_url,
                   error_code=error.code, status=status)
    evidence = build_evidence(ledger, config, temp, task,
                              acceptance=Acceptance(overall="not_run", results=()),
                              headless=None, result_excerpt="",
                              warnings=tuple(warnings), error=error, now=now_ms())
    evidence["status"] = status
    evidence["executor"] = dict(evidence["executor"])
    evidence["executor"].update({"command": "cloud", "session_id": cloud.session_id,
                                 "session_url": cloud.session_url,
                                 "exit_code": None})
    if status == "blocked":
        evidence["budget"] = {"reservation_id": attempt.budget_reservation_id,
                              "est_micros": attempt.budget_est_micros,
                              "settled": True, "settled_micros": None}
    path, sha = write_evidence(config, evidence, task_id=task.task_id,
                               attempt_id=attempt.attempt_id)
    return path


def cmd_collect(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    if ctx.args.from_file and ctx.args.fetch:
        raise UsageError("CFB-U007", detail="--from-file / --fetch")
    config = ctx.config
    args = ctx.args
    ledger = _open_ledger(config)
    try:
        attempt = ledger.get_attempt(args.attempt)
        task = task_from_snapshot(ledger.task_snapshot(attempt.task_fp))
        if args.fetch:
            source = "fetch"
        elif args.from_file:
            source = "file"
        else:
            source = "local"
        budget_client = _budget_client(config)
        new_attempt, evidence = collect(
            ledger, config, attempt, task, source=source,
            path=Path(args.from_file) if args.from_file else None,
            patterns=tuple(config.patterns()), env=ctx.env,
            budget_client=budget_client, settle=not args.no_settle)
        data = {
            "attempt": _attempt_dict(new_attempt),
            "acceptance": evidence.get("acceptance"),
            "cost": evidence.get("cost"),
            "evidence_path": new_attempt.evidence_path,
            "budget": evidence.get("budget"),
            "__exit__": 0 if new_attempt.status == "collected" else 1,
        }
        human = [f"시도 {new_attempt.attempt_id} → {new_attempt.status}",
                 f"수용 {evidence.get('acceptance', {}).get('overall')} · "
                 f"비용 ${(evidence.get('cost') or {}).get('usd', '0.00')}",
                 f"증거 {new_attempt.evidence_path}"]
        return data, list(new_attempt.warnings), {"human": human}
    finally:
        ledger.close()


def cmd_reconcile(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    args = ctx.args
    if args.resolve and args.dry_run:
        # --dry-run은 쓰지 않는다는 약속이다. resolve와 함께 오면 약속이 깨진다.
        raise UsageError("CFB-U002", detail="--resolve / --dry-run")
    if args.after_min is not None and args.after_min < 5:
        raise UsageError("CFB-U008", detail="--after-min >= 5")
    ledger = _open_ledger(config)
    try:
        budget_client = _budget_client(config)
        if args.resolve:
            if not args.as_status:
                raise UsageError("CFB-U009", detail="--as가 필요합니다")
            if not args.reason:
                raise UsageError("CFB-U009", detail="--reason이 필요합니다")
            attempt, latest = resolve_fn(
                ledger, config, attempt_id=args.resolve, as_status=args.as_status,
                reason=args.reason, actor=ctx.actor, env=ctx.env,
                from_file=Path(args.from_file) if args.from_file else None,
                settle=not args.no_settle, budget_client=budget_client)
            data = {"stale": [], "transitioned": [],
                    "resolved": [{"attempt_id": attempt.attempt_id,
                                  "status": attempt.status,
                                  "latest": str(latest)}],
                    "dry_run": False, "attempt": _attempt_dict(attempt),
                    "__exit__": 0}
            human = [f"해석 완료: {attempt.attempt_id} → {attempt.status}",
                     f"latest {latest}"]
            return data, list(attempt.warnings), {"human": human}
        result = reconcile_fn(ledger, config, after_min=args.after_min,
                              dry_run=args.dry_run, patterns=tuple(config.patterns()),
                              env=ctx.env)
        data = {**result, "__exit__": 1 if result["transitioned"] else 0}
        human = [f"미확인 전이 {len(result['transitioned'])}건 "
                 f"(대상 {len(result['stale'])}건)"]
        for item in result["stale"]:
            human.append(f"  {item['attempt_id']} {item['status']} "
                         f"{item['age_min']}분")
        return data, [], {"human": human}
    finally:
        ledger.close()


def cmd_approve(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    args = ctx.args
    reason = sanitize_controls(str(args.reason))[0]
    reason, _ = redact(reason, tuple(SECRET_PATTERNS) + tuple(config.patterns()))
    if len(reason.strip()) < 8:
        raise UsageError("CFB-U009", detail=args.reason)
    if not 5 <= args.expires_min <= 1440:
        raise UsageError("CFB-U008", detail=f"--expires-min {args.expires_min}")
    task = _load_task(args.task, config)
    if not task.forbidden_tags:
        raise UsageError("CFB-U010", detail="이 작업에는 금지 태그가 없습니다")
    warnings: list[str] = []
    repo = _repo_or_empty(config, warnings)
    mode = _resolve_mode(args.mode, task, config)
    assembled = assemble(task, head=repo.head, config=config, mode=mode)
    approval = make_approval(task, assembled.sha256, repo.head, mode=mode,
                             reason=reason, expires_min=args.expires_min,
                             actor=ctx.actor, now=now_ms())
    ledger = _open_ledger(config)
    try:
        ledger.add_approval(approval)
    finally:
        ledger.close()
    data = {"approval_hash": approval.hash, "task_id": task.task_id,
            "expires_at": to_iso(approval.expires_ms),
            "tags": list(task.forbidden_tags), "mode": mode, "__exit__": 0}
    human = [f"승인 해시: {approval.hash}",
             f"이 해시를 fire --approval-hash에 넣으세요. 만료 {to_iso(approval.expires_ms)}",
             f"모드 {mode} · 태그 {','.join(task.forbidden_tags)}"]
    return data, warnings, {"human": human}


def _parse_since(text: str, now: int) -> int:
    if text is None:
        text = "7d"
    value = str(text).strip()
    if len(value) > 1 and value[-1] in ("d", "h"):
        try:
            number = int(value[:-1])
        except ValueError:
            raise UsageError("CFB-U011", detail=text)
        if number <= 0:
            raise UsageError("CFB-U011", detail=text)
        if value[-1] == "h":
            return now - number * 3600 * 1000
        base = datetime.fromtimestamp(now / 1000, tz=timezone.utc)
        start = base - timedelta(days=number)
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        return int(start.timestamp() * 1000)
    try:
        return from_iso(value)
    except CfbError:
        raise UsageError("CFB-U011", detail=text)


def cmd_report(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    args = ctx.args
    now = now_ms()
    since = _parse_since(args.since, now)
    ledger_mode_write = bool(args.record)
    ledger = Ledger.open(config, readonly=not ledger_mode_write)
    try:
        report = build_report(ledger, since_ms=since, task_id=args.task, now=now)
        warnings = list(report.get("warnings") or [])
        if args.record:
            ledger.add_event("report", task_id=args.task, attempt_id=None,
                             actor=ctx.actor,
                             payload={"since": since, "task": args.task}, now=now)
        markdown = render_markdown(report)
        data = {"report": report, "__exit__": 0}
        human = markdown.rstrip("\n").split("\n")
        if warnings or not report["chain"]["ok"]:
            data["__exit__"] = 1
        return data, warnings, {"human": human, "markdown": markdown}
    finally:
        ledger.close()


def cmd_status(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    config = ctx.config
    ledger = Ledger.open(config, readonly=True)
    try:
        status = build_status(ledger, config)
        warnings = list(status.get("warnings") or [])
        human = [f"원장 {status['ledger']['db']}",
                 "상태 " + ", ".join(f"{k} {v}" for k, v in
                                      status["counts"].items() if v),
                 f"체인 {'정상' if status['ledger']['chain_ok'] else '손상'} · "
                 f"이벤트 {status['ledger']['events']}",
                 f"다음: {status['next_action']}"]
        data = {**status, "__exit__": 1 if warnings else 0}
        return data, warnings, {"human": human}
    finally:
        ledger.close()


def cmd_doctor(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    checks, exit_code = doctor_mod.run(ctx.config, ctx.env,
                                       assumptions=ctx.args.assumptions,
                                       error=getattr(ctx, "config_error", None))
    data = {"schema": "cfb-doctor/1", "checks": checks,
            "ok": sum(1 for c in checks if c["status"] == "OK"),
            "warn": sum(1 for c in checks if c["status"] == "WARN"),
            "fail": sum(1 for c in checks if c["status"] == "FAIL"),
            "__exit__": exit_code}
    human = [f"{c['id']} {c['status']:4s} {c['name']}: {c['detail']}"
             for c in checks]
    return data, [], {"human": human}


def cmd_selftest(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    data = selftest_mod.run(keep=ctx.args.keep)
    human = [f"{c['id']} {c['status']:4s} {c['name']}: {c['detail']}"
             for c in data["cases"]]
    human.append(f"통과 {data['passed']} / 실패 {data['failed']}")
    return data, [], {"human": human}


def cmd_version(ctx: _Ctx) -> tuple[Any, list[str], dict[str, Any]]:
    return {"version": TOOL_VERSION}, [], {"human": [f"{TOOL_NAME} {TOOL_VERSION}"]}


_HANDLERS = {
    "init": cmd_init, "plan": cmd_plan, "fire": cmd_fire, "collect": cmd_collect,
    "reconcile": cmd_reconcile, "approve": cmd_approve, "report": cmd_report,
    "status": cmd_status, "doctor": cmd_doctor, "selftest": cmd_selftest,
    "version": cmd_version,
}


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    env = dict(os.environ)
    if "--version" in argv:
        sys.stdout.write(f"{TOOL_NAME} {TOOL_VERSION}\n")
        return 0
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    except UsageError as exc:
        return _emit("cli", None, [], exc, json_mode="--json" in argv or
                     env.get("CFB_JSON") == "1", human=[], config=None, env=env)
    json_mode = bool(getattr(args, "json", False) or env.get("CFB_JSON") == "1"
                     or (getattr(args, "command", "") == "report"
                         and getattr(args, "format", None) == "json"))
    command = args.command
    if command == "version":
        sys.stdout.write(f"{TOOL_NAME} {TOOL_VERSION}\n") if not json_mode else None
    config: Config | None = None
    config_error: CfbError | None = None
    if command not in ("selftest", "version"):
        try:
            config = load_config(args.config, env=env)
        except CfbError as exc:
            config_error = exc
            if command != "doctor":
                return _emit(command, None, [], exc, json_mode=json_mode,
                             human=[], config=None, env=env)
    actor = "local-user"
    if getattr(args, "actor", None):
        actor = args.actor
    elif env.get("CFB_ACTOR"):
        actor = env["CFB_ACTOR"]
    elif config is not None:
        actor = config.actor(env)
    # 기록자 이름도 제어문자를 남기지 않는다(§15.2) — 원장 actor 열은 날것으로 쓰인다.
    actor = sanitize_controls(str(actor))[0][:64].strip() or "local-user"
    ctx = _Ctx(args, config, env, actor)
    ctx.config_error = config_error
    handler = _HANDLERS[command]
    try:
        data, warnings, extra = handler(ctx)
        human = list(extra.get("human") or [])
        if command == "version" and not json_mode:
            return 0
        return _emit(command, data, warnings, extra.get("error"),
                     json_mode=json_mode, human=human, config=config, env=env)
    except UsageError as exc:
        return _emit(command, None, [], exc, json_mode=json_mode, human=[],
                     config=config, env=env)
    except CfbError as exc:
        if getattr(args, "verbose", False):
            import traceback
            sys.stderr.write(_clean_text(traceback.format_exc(), config, env))
        return _emit(command, None, [], exc, json_mode=json_mode, human=[],
                     config=config, env=env)
    except KeyboardInterrupt:
        exc = CfbError("CFB-U012", detail="중단됨")
        code = _emit(command, None, [], exc, json_mode=json_mode, human=[],
                     config=config, env=env)
        return 130
    except Exception as exc:  # noqa: BLE001
        if getattr(args, "verbose", False):
            import traceback
            sys.stderr.write(_clean_text(traceback.format_exc(), config, env))
        err = CfbError("CFB-X001", detail=f"{type(exc).__name__}: {exc}")
        return _emit(command, None, [], err, json_mode=json_mode, human=[],
                     config=config, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
