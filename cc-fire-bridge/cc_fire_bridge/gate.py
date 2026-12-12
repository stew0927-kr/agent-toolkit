"""실행 전 게이트 12단계·승인·상한·멱등키 (L5)."""

from __future__ import annotations

import os
import re
from typing import Any, Mapping, Sequence

from . import prompt as prompt_mod
from .budget import BudgetClient, reservation_ttl
from .config import Config
from .errors import CfbError
from .journal import JournalClient
from .ledger import Ledger
from .models import (BUDGET_TTL_MAX, BUDGET_KEY_VERSION, JOURNAL_KEY_VERSION,
                     Approval, GateDenial, GateResult, RepoInfo, Task,
                     now_ms)
from .prompt import forbidden_scan  # noqa: F401  (경고용 어휘 스캔 재수출)
from .task import task_fingerprint  # noqa: F401
from .text import canonical_json, sha256_hex

_RE_HASH = re.compile(r"^[0-9a-f]{64}$")
_REPO_HEAD_WARNING = "CFB-W017"

GATE_IDS = ("config", "task", "repo", "dirty", "preview", "tags", "mode",
            "cost", "dup", "rate", "budget", "journal")


def idem_material(task: Task, prompt_sha256: str, head: str, mode: str) -> dict[str, Any]:
    return {
        "v": 1,
        "task_id": task.task_id,
        "prompt_sha256": prompt_sha256,
        "repo_head": head,
        "mode": mode,
        "max_cost_micros": int(task.max_cost_micros),
        "forbidden_tags": sorted(task.forbidden_tags),
    }


def idem_key(task: Task, prompt_sha256: str, head: str, mode: str) -> str:
    return sha256_hex(canonical_json(idem_material(task, prompt_sha256, head, mode)))


def approval_digest(task_id: str, prompt_sha256: str, head: str, mode: str,
                    forbidden_tags: Sequence[str], expires_ms: int) -> str:
    return sha256_hex(canonical_json({
        "v": 2,
        "task_id": task_id,
        "prompt_sha256": prompt_sha256,
        "repo_head": head,
        "mode": mode,
        "forbidden_tags": sorted(forbidden_tags),
        "expires_ms": int(expires_ms),
    }))


def budget_idem_key(idem_key_value: str, attempt_id: str) -> str:
    return sha256_hex(f"{BUDGET_KEY_VERSION}{idem_key_value}:{attempt_id}")


def journal_step_key(idem_key_value: str, attempt_id: str) -> str:
    return sha256_hex(f"{JOURNAL_KEY_VERSION}{idem_key_value}:{attempt_id}")


def make_approval(task: Task, prompt_sha256: str, head: str, *, mode: str,
                  reason: str, expires_min: int, actor: str,
                  now: int) -> Approval:
    expires_ms = int(now) + int(expires_min) * 60_000
    digest = approval_digest(task.task_id, prompt_sha256, head, mode,
                             task.forbidden_tags, expires_ms)
    return Approval(hash=digest, task_id=task.task_id,
                    prompt_sha256=prompt_sha256, repo_head=head,
                    forbidden_tags=tuple(task.forbidden_tags), reason=reason,
                    actor=actor, granted_ms=int(now), expires_ms=expires_ms,
                    mode=mode)


def rate_usage(ledger: Ledger, *, task_id: str, window_sec: int,
               now: int) -> tuple[int, int]:
    since = int(now) - int(window_sec) * 1000
    return ledger.count_calls(task_id=task_id, since_ms=since)


def _max_lease_sec(config: Config, mode: str) -> int:
    timeout = config.local.timeout_sec if mode == "local" else config.cloud.timeout_sec
    return min(BUDGET_TTL_MAX, int(timeout) + 120)


def evaluate_gates(config: Config, task: Task, ledger: Ledger, repo: RepoInfo,
                   *, mode: str, approval_hash: str | None = None,
                   allow_preview: bool = False, again: bool = False,
                   reason: str = "", now: int | None = None,
                   env: Mapping[str, str] | None = None,
                   budget: BudgetClient | None = None,
                   journal: JournalClient | None = None,
                   reserve: bool = True) -> GateResult:
    now = now_ms() if now is None else int(now)
    env = dict(os.environ) if env is None else dict(env)
    denials: list[GateDenial] = []
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []

    def check(step_id: str, ok: bool, detail: str = "") -> None:
        checks.append({"id": step_id, "ok": ok, "detail": detail})

    # G0 config — 봉인 검사(실패는 입력 오류로 올린다)
    config.ledger_dir()
    check("config", True, "sealed")

    # G1 task + 프롬프트
    head = repo.head or task.repo_head
    assembled = prompt_mod.assemble(task, head=head, config=config, mode=mode)
    if config.local.prompt_arg and assembled.bytes > 8192:
        raise CfbError("CFB-E111",
                       detail=f"prompt_arg=true: 프롬프트 {assembled.bytes} > 8192 바이트")
    warnings.extend(assembled.warnings)
    check("task", True, f"prompt {assembled.bytes} bytes")

    # G2 repo
    if task.repo_head and repo.head and task.repo_head != repo.head:
        raise CfbError("CFB-E108",
                       detail=f"task.repo_head {task.repo_head[:12]} != HEAD {repo.head[:12]}")
    if not repo.head:
        warnings.append(_REPO_HEAD_WARNING)
        check("repo", True, "HEAD 미해석(W017)")
    else:
        check("repo", True, repo.head[:12])

    # G3 dirty
    if repo.dirty:
        warnings.append("CFB-W001")
        check("dirty", True, "dirty")
    else:
        check("dirty", True, "clean" if repo.dirty is False else "unknown")

    # G4 preview
    if mode == "cloud" and config.cloud.research_preview and not allow_preview:
        denials.append(GateDenial("CFB-G008",
                                  "research preview 실행에는 --allow-preview가 필요합니다"))
        check("preview", False, "allow_preview 없음")
    else:
        check("preview", True, "skipped")

    # G5 tags + approval
    approval: Approval | None = None
    if not task.forbidden_tags:
        if approval_hash:
            warnings.append("CFB-W024")
        check("tags", True, "태그 없음")
    elif not approval_hash:
        denials.append(GateDenial("CFB-G006",
                                  f"금지 태그 {','.join(task.forbidden_tags)}에 승인이 필요합니다"))
        check("tags", False, "approval_hash 없음")
    elif not _RE_HASH.match(approval_hash):
        denials.append(GateDenial("CFB-G007", "승인 해시 형식이 아닙니다"))
        check("tags", False, "형식")
    else:
        denial, approval, extra = _verify_approval(ledger, task, assembled.sha256,
                                                   repo.head, mode, approval_hash, now)
        warnings.extend(extra)
        if denial is not None:
            denials.append(denial)
            check("tags", False, denial.code)
        else:
            check("tags", True, "승인 확인")

    # G6 mode
    if mode == "cloud":
        if not config.cloud.routine_id:
            denials.append(GateDenial("CFB-G013", "routine_id가 비어 있습니다"))
        token = env.get(config.cloud.token_env)
        if not token:
            if reserve:
                denials.append(GateDenial("CFB-G012",
                                          f"환경변수 {config.cloud.token_env}가 없습니다"))
            else:
                warnings.append("CFB-W023")
        check("mode", not any(d.code in ("CFB-G012", "CFB-G013") for d in denials),
              "cloud")
    else:
        check("mode", True, "local")

    # G7 cost
    if task.max_cost_micros > config.budget.hard_cap_micros:
        denials.append(GateDenial(
            "CFB-G003",
            f"task.max_cost {task.max_cost_micros} > hard_cap {config.budget.hard_cap_micros}"))
        check("cost", False, "상한 초과")
    else:
        check("cost", True, "ok")

    # G8 dup
    base_material = idem_material(task, assembled.sha256, repo.head, mode)
    key = sha256_hex(canonical_json(base_material))
    prior = ledger.find_live_by_idem(key)
    override: dict[str, Any] | None = None
    if again and prior is not None and prior.status == "unconfirmed":
        denials.append(GateDenial("CFB-G011",
                                  "결과를 모르는 호출입니다. reconcile로 먼저 종결하세요"))
        check("dup", False, "unconfirmed --again")
    elif prior is not None:
        if prior.status == "collected" and again:
            # collected 뒤 --again은 새 키(§8.2)
            material = dict(base_material)
            material["again"] = int(prior.attempt_seq)
            material["reason_sha256"] = sha256_hex(reason or "again")
            key = sha256_hex(canonical_json(material))
            warnings.append("CFB-W013")
            override = {"prior_attempt_id": prior.attempt_id,
                        "salt": int(prior.attempt_seq), "new_key": True}
            check("dup", True, "again(새 키)")
        else:
            denials.append(GateDenial(
                "CFB-G011",
                f"같은 멱등키가 {prior.status} 상태입니다 ({prior.attempt_id})"))
            check("dup", False, prior.status)
    else:
        check("dup", True, "신규")
    if again and override is None:
        # failed/blocked 뒤의 재실행은 같은 키 — 강제 재실행 사실은 override 이벤트로 남긴다.
        previous = ledger.latest_attempt(task.task_id)
        if previous is not None:
            override = {"prior_attempt_id": previous.attempt_id, "salt": 0,
                        "new_key": False}
    other_mode = "cloud" if mode == "local" else "local"
    other_key = idem_key(task, assembled.sha256, repo.head, other_mode)
    if other_key != key and ledger.find_live_by_idem(other_key) is not None:
        warnings.append("CFB-W012")

    # G9 rate
    window = config.limits.window_sec
    last_seen = ledger.meta("last_seen_ms")
    if last_seen is not None and int(last_seen) > now:
        warnings.append("CFB-W016")
    task_calls, acct_calls = rate_usage(ledger, task_id=task.task_id,
                                        window_sec=window, now=now)
    if task_calls >= config.limits.per_task_per_hour:
        denials.append(GateDenial("CFB-G009",
                                  f"{window}s 안 {task_calls}회 (상한 "
                                  f"{config.limits.per_task_per_hour})"))
    if acct_calls >= config.limits.per_account_per_hour:
        denials.append(GateDenial("CFB-G010",
                                  f"{window}s 안 {acct_calls}회 (상한 "
                                  f"{config.limits.per_account_per_hour})"))
    if (task_calls >= config.limits.per_task_per_hour * 9 // 10
            or acct_calls >= config.limits.per_account_per_hour * 9 // 10):
        warnings.append("CFB-W007")
    check("rate", not any(d.code in ("CFB-G009", "CFB-G010") for d in denials),
          f"task {task_calls}/{config.limits.per_task_per_hour}, "
          f"acct {acct_calls}/{config.limits.per_account_per_hour}")

    # G10 budget — 예약은 fire가 따로 한다
    if not config.budget.enabled:
        check("budget", True, "budget disabled")
    elif budget is None:
        check("budget", True, "skipped")
    else:
        ok, version = budget.available()
        if not ok:
            warnings.append("CFB-W026")
            check("budget", True, f"preflight 불가: {version}")
        else:
            models = budget.price_models()
            if models and config.budget.model not in models:
                warnings.append("CFB-W035")
            try:
                status = budget.status()
                switches = status.get("kill_switches") or {}
                cooldowns = status.get("active_cooldowns") or {}
                if (isinstance(switches, dict) and any(switches.values())) or cooldowns:
                    warnings.append("CFB-W036")
            except CfbError:
                warnings.append("CFB-W026")
            check("budget", True, "preflight only; fire reserves")

    # G11 journal (선택)
    if config.journal.enabled:
        if not config.journal.command:
            if config.journal.required:
                denials.append(GateDenial("CFB-G014", "journal.command가 없습니다"))
                check("journal", False, "command 없음")
            else:
                warnings.append("CFB-W029")
                check("journal", True, "command 없음(W029)")
        else:
            check("journal", True, "fire가 4단계를 수행")
    else:
        check("journal", True, "skipped")

    # 마지막: 예산 예약을 fire가 할지 여부(정보)
    if reserve and config.budget.enabled and budget is not None:
        pass

    warnings = _dedupe(warnings)
    return GateResult(allowed=not denials, denials=tuple(denials),
                      warnings=tuple(warnings), idem_key=key,
                      est_micros=int(task.max_cost_micros), mode=mode,
                      approval=approval, checks=tuple(checks),
                      override=override)


def _verify_approval(ledger: Ledger, task: Task, prompt_sha256: str, head: str,
                     mode: str, approval_hash: str, now: int
                     ) -> tuple[GateDenial | None, Approval | None, list[str]]:
    warnings: list[str] = []
    row = ledger.get_approval(approval_hash)
    if row is None:
        return GateDenial("CFB-G007", "그 해시의 승인이 없습니다"), None, warnings
    if row.task_id != task.task_id:
        return GateDenial("CFB-G007", "승인 후 task_id가 바뀌었습니다"), None, warnings
    if row.prompt_sha256 != prompt_sha256:
        return GateDenial("CFB-G007", "승인 후 프롬프트가 바뀌었습니다"), None, warnings
    if row.repo_head != head:
        return GateDenial("CFB-G007", "승인 후 저장소 HEAD가 바뀌었습니다"), None, warnings
    if tuple(row.forbidden_tags) != tuple(task.forbidden_tags):
        return GateDenial("CFB-G007", "승인 후 금지 태그가 바뀌었습니다"), None, warnings
    if now >= row.expires_ms:
        return GateDenial("CFB-G007", "승인이 만료되었습니다"), None, warnings
    if row.used_attempt_id is not None:
        return GateDenial("CFB-G007",
                          f"이미 사용된 승인입니다 ({row.used_attempt_id})"), None, warnings
    recomputed = approval_digest(row.task_id, row.prompt_sha256, row.repo_head,
                                 mode, row.forbidden_tags, row.expires_ms)
    if recomputed != row.hash:
        return GateDenial("CFB-G007", "승인 행이 변조되었습니다"), None, warnings
    if row.expires_ms - now < 86_400_000:
        warnings.append("CFB-W006")
    approval = Approval(hash=row.hash, task_id=row.task_id,
                        prompt_sha256=row.prompt_sha256, repo_head=row.repo_head,
                        forbidden_tags=tuple(row.forbidden_tags), reason=row.reason,
                        actor=row.actor, granted_ms=row.granted_ms,
                        expires_ms=row.expires_ms, mode=mode,
                        used_attempt_id=row.used_attempt_id)
    return None, approval, warnings


def record_refusal(ledger: Ledger, task: Task, result: GateResult, *,
                   mode: str, config: Config, actor: str,
                   now: int) -> Any:
    denial = result.denials[0] if result.denials else GateDenial("CFB-G001", "거절")
    error = CfbError(denial.code, detail=denial.reason)
    return ledger.insert_blocked(task=task, mode=mode, idem_key=result.idem_key,
                                 error=error, actor=actor, now=now,
                                 approval_hash=None)


def _dedupe(items: Sequence[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out
