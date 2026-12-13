"""동결 체크리스트 — 정확한 명령 줄만 만든다(실행하지 않는다) (`docs/PLAN.md` §8.3)."""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .models import FreezeEffect, Hold, JobRow
from .timeutil import iso_z


def _expires(hold: Hold) -> str:
    return iso_z(hold.expires_at)


def _cron_command(hold: Hold, job_id: str, cron_guard_db: str | None) -> str:
    prefix = "cron-guard"
    if cron_guard_db:
        prefix = f"cron-guard --db {cron_guard_db}"
    return (
        f'{prefix} disable {job_id} --reason "QPG hold {hold.hold_id} until {_expires(hold)}"'
    )


def _cron_enable_command(job_id: str, cron_guard_db: str | None) -> str:
    prefix = "cron-guard"
    if cron_guard_db:
        prefix = f"cron-guard --db {cron_guard_db}"
    return f"{prefix} enable {job_id}"


def _duet_command(hold: Hold) -> str:
    return (
        "duet: 앱에서 Settings → Scheduled tasks → Pause all "
        f"(hold {hold.hold_id} until {_expires(hold)})"
    )


def _headless_command(hold: Hold, qpg_cmd: str) -> str:
    """인쇄된 명령이 그대로 실행 가능해야 한다(실행 파일 이름은 `qpg_cmd` 하나로 통일)."""
    return (
        f"{qpg_cmd} check --pool cc-headless  # exit 3 이면 이 호출은 실행하지 않는다 "
        f"(hold {hold.hold_id})"
    )


def _breaker_command(hold: Hold, breaker: str, circuit_db: str | None) -> str:
    prefix = "circuit-guard"
    if circuit_db:
        prefix = f"circuit-guard --db {circuit_db}"
    return f'{prefix} trip {breaker} --reason "QPG hold {hold.hold_id}"'


def build(
    hold: Hold,
    bindings: Sequence[Any],
    *,
    qpg_cmd: str = "quota-pool-guard",
    cron_guard_db: str | None = None,
    breaker: str | None = None,
    circuit_db: str | None = None,
    jobs: Iterable[JobRow] | None = None,
) -> tuple[FreezeEffect, ...]:
    """풀에 매핑된 routine마다 정확한 명령 줄 1개(§8.3)."""
    job_list = list(jobs) if jobs is not None else []
    known_jobs = {job.job_id: job for job in job_list}
    ledger_available = bool(job_list)
    effects: list[FreezeEffect] = []
    seen: set[tuple[str, str, str]] = set()
    for binding in bindings:
        tool = getattr(binding, "tool", None)
        routine_id = getattr(binding, "id", "")
        job_id = getattr(binding, "job_id", None)
        if tool == "duet":
            effect = FreezeEffect("duet", routine_id, "pause", _duet_command(hold))
        elif tool == "cron-guard" and job_id:
            job = known_jobs.get(job_id)
            if ledger_available and job is None:
                continue          # 원장에 없는 job은 명령을 만들지 않는다(QPG-W019)
            if job is not None and not job.enabled:
                continue          # 이미 꺼져 있다
            effect = FreezeEffect(
                "cron-guard", job_id, "disable", _cron_command(hold, job_id, cron_guard_db)
            )
        elif tool == "cc-headless":
            effect = FreezeEffect(
                "cc-headless", hold.pool, "pause", _headless_command(hold, qpg_cmd)
            )
        elif tool == "manual":
            step = journal_lines(hold)[0]
            effect = FreezeEffect("run-journal", routine_id, "journal", step)
        else:
            continue
        key = (effect.target_tool, effect.target_id, effect.action)
        if key in seen:
            continue
        seen.add(key)
        effects.append(effect)
    if breaker:
        effects.append(
            FreezeEffect(
                "circuit-guard", breaker, "trip", _breaker_command(hold, breaker, circuit_db)
            )
        )
    effects.sort(key=lambda effect: (effect.target_tool, effect.target_id, effect.action))
    return tuple(effects)


def build_release(
    hold: Hold,
    bindings: Sequence[Any],
    *,
    cron_guard_db: str | None = None,
    disable_breaker: str | None = None,
    circuit_db: str | None = None,
) -> tuple[FreezeEffect, ...]:
    """해제 체크리스트 — `cron-guard enable`·`duet: Pause all 해제`(§8.4)."""
    effects: list[FreezeEffect] = []
    for binding in bindings:
        tool = getattr(binding, "tool", None)
        routine_id = getattr(binding, "id", "")
        job_id = getattr(binding, "job_id", None)
        if tool == "cron-guard" and job_id:
            effects.append(
                FreezeEffect("cron-guard", job_id, "disable", _cron_enable_command(job_id, cron_guard_db))
            )
        elif tool == "duet":
            effects.append(
                FreezeEffect(
                    "duet",
                    routine_id,
                    "pause",
                    f"duet: 앱에서 Settings → Scheduled tasks → Pause all 해제 (hold {hold.hold_id} 해제)",
                )
            )
    if disable_breaker:
        prefix = "circuit-guard"
        if circuit_db:
            prefix = f"circuit-guard --db {circuit_db}"
        # circuit-guard `reset`는 `--reason`을 받지 않는다(실측: unrecognized arguments).
        # `freeze_effects.action`의 허용값에 reset이 없어 action은 trip으로 남긴다.
        effects.append(
            FreezeEffect("circuit-guard", disable_breaker, "trip",
                         f"{prefix} reset {disable_breaker}")
        )
    effects.sort(key=lambda effect: (effect.target_tool, effect.target_id, effect.action))
    return tuple(effects)


def journal_lines(hold: Hold, *, run_prefix: str = "freeze") -> tuple[str, str, str, str]:
    """run-journal 4줄(출력만 — §8.5).

    실측(run-journal README·CLI): `step`은 **`start`가 만든 run**에서만 동작하고
    (`start` 없이 `step` → exit 5 NOT_FOUND), `<T>`는 `intent`가 아니라 **`step` 출력의
    token**이다. 그래서 첫 줄이 `start`다(v1.1의 "3줄"은 실행되지 않았다).
    """
    run = f"{run_prefix}-{hold.hold_id}"
    step = f"{run_prefix}:{hold.pool}"
    key = f"qpg:{hold.hold_id}"
    return (
        f"run-journal start    --run {run} --steps {step}",
        f'run-journal step     --run {run} --step {step} --key "{key}"',
        f'run-journal intent   --run {run} --step {step} --token <T> --external-key "{key}"',
        f'run-journal complete --run {run} --step {step} --token <T> --effect applied'
        f' --ref "{hold.hold_id}"',
    )


def scope_for(
    hold: Hold,
    bindings: Sequence[Any],
    *,
    qpg_cmd: str = "quota-pool-guard",
    note: str | None = None,
) -> dict[str, Any]:
    """`scope_json`의 정확한 모양(§8.2)."""
    routines = [
        {
            "id": getattr(binding, "id", ""),
            "tool": getattr(binding, "tool", ""),
            "job_id": getattr(binding, "job_id", None),
        }
        for binding in bindings
    ]
    steps: list[str] = []
    if any(routine["tool"] == "duet" for routine in routines):
        steps.append("duet: Pause all scheduled tasks")
    cron_count = sum(1 for routine in routines if routine["tool"] == "cron-guard")
    if cron_count:
        steps.append(f"cron-guard: disable {cron_count} job")
    if any(routine["tool"] == "cc-headless" for routine in routines):
        steps.append("cc-headless: check exit 3 후 실행 보류")
    scope: dict[str, Any] = {
        "pool": hold.pool,
        "routines": routines,
        "pools_affected": [hold.pool],
        "steps": steps,
        "check_after": f"{qpg_cmd} check --pool {hold.pool}",
    }
    if note is not None:
        scope["note"] = note
    return scope
