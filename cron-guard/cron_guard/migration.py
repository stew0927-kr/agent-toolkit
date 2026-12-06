"""이관 대조와 작업 건강 판정.

이관 갭 4종
- ``DISABLED_NOT_MIGRATED``  구환경에서 껐는데 신환경에 없음
- ``REGISTERED_NEVER_RAN``    등록·활성화됐지만 첫 실행 0회
- ``STALE_OR_SILENT``         마지막 성공이 주기+유예를 넘김
- ``CONSECUTIVE_FAILURES``    연속 실패가 임계 이상

확장 2종
- ``MISSING_ACTIVE_LEGACY``   구환경에서 켜져 있었는데 신환경에 없음
- ``RUN_STUCK``               running 상태로 기한을 넘긴 실행이 있음
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from .errors import ConfigError, NotFoundError
from .ledger import Ledger
from .timeutil import humanize_sec, iso, parse_ts, sha256_text, utcnow

SEVERITIES = ("ok", "info", "warn", "critical")
SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}

#: 종료 코드 계약
EXIT_OK = 0
EXIT_WARN = 10
EXIT_CRITICAL = 20
EXIT_CONFIG = 2
EXIT_INTERNAL = 3

VERDICT_BY_SEVERITY = {
    "ok": ("OK", EXIT_OK),
    "info": ("OK", EXIT_OK),
    "warn": ("WARN_STALE", EXIT_WARN),
    "critical": ("CRITICAL_MISSING", EXIT_CRITICAL),
}

GAP_CODES = (
    "DISABLED_NOT_MIGRATED",
    "MISSING_ACTIVE_LEGACY",
    "REGISTERED_NEVER_RAN",
    "STALE_OR_SILENT",
    "CONSECUTIVE_FAILURES",
    "RUN_STUCK",
    "NEW_JOB_DISABLED",
    "W_ID_REUSED",
)
PENDING_CODE = "FIRST_RUN_PENDING"


@dataclass(frozen=True)
class Policy:
    """판정 임계값. config에서 만들거나 기본값으로 쓴다."""

    failure_threshold: int = 3
    critical_failure_threshold: int = 5
    stale_critical_multiplier: float = 3.0
    default_grace_sec: int = 300

    @classmethod
    def from_config(cls, config: Any) -> "Policy":
        return cls(
            failure_threshold=int(getattr(config, "failure_threshold", 3)),
            critical_failure_threshold=int(
                getattr(config, "critical_failure_threshold", 5)
            ),
            stale_critical_multiplier=float(
                getattr(config, "stale_critical_multiplier", 3.0)
            ),
            default_grace_sec=int(getattr(config, "default_grace_sec", 300)),
        )


@dataclass
class Issue:
    code: str
    severity: str
    job_id: Optional[str]
    detail: str
    data: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "job_id": self.job_id,
            "detail": self.detail,
            **({"data": self.data} if self.data else {}),
        }


@dataclass
class JobHealth:
    job_id: str
    enabled: bool
    state: str
    severity: str
    deadline_sec: int
    silence_sec: Optional[float]
    consecutive_failures: int
    issues: list[Issue] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "enabled": bool(self.enabled),
            "state": self.state,
            "severity": self.severity,
            "deadline_sec": self.deadline_sec,
            "silence_sec": self.silence_sec,
            "consecutive_failures": self.consecutive_failures,
            "issues": [issue.as_dict() for issue in self.issues],
        }


@dataclass
class BeforeJob:
    id: str
    name: Optional[str]
    schedule: Optional[str]
    enabled: bool
    last_success_at: Optional[str]
    disabled_at: Optional[str]
    raw: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "schedule": self.schedule,
            "enabled": self.enabled,
            "last_success_at": self.last_success_at,
            "disabled_at": self.disabled_at,
        }


@dataclass
class BeforeSnapshot:
    source: Optional[str]
    captured_at: Optional[str]
    jobs: list[BeforeJob]
    sha256: str
    raw_json: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "captured_at": self.captured_at,
            "jobs": [job.as_dict() for job in self.jobs],
            "sha256": self.sha256,
        }


@dataclass
class AuditResult:
    plan_name: Optional[str]
    source: Optional[str]
    captured_at: Optional[str]
    checked_legacy: int
    retired: list[str]
    issues: list[Issue]
    items: list[dict[str, Any]]
    jobs: list[JobHealth]
    generated_at: str = ""

    @property
    def severity(self) -> str:
        return worst_severity(issue.severity for issue in self.issues)

    @property
    def verdict(self) -> str:
        return VERDICT_BY_SEVERITY[self.severity][0]

    @property
    def exit_code(self) -> int:
        return VERDICT_BY_SEVERITY[self.severity][1]

    def count_by_code(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for issue in self.issues:
            counts[issue.code] = counts.get(issue.code, 0) + 1
        return counts

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "cron-guard/migration-audit/v1",
            "generated_at": self.generated_at or iso(utcnow()),
            "plan": self.plan_name,
            "source": self.source,
            "captured_at": self.captured_at,
            "checked_legacy": self.checked_legacy,
            "retired": self.retired,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "counts": self.count_by_code(),
            "issues": [issue.as_dict() for issue in self.issues],
            "items": self.items,
            "jobs": [job.as_dict() for job in self.jobs],
        }


def worst_severity(severities: Iterable[str]) -> str:
    worst = "ok"
    for severity in severities:
        if severity not in SEVERITY_RANK:
            raise ConfigError(f"알 수 없는 심각도: {severity!r}")
        if SEVERITY_RANK[severity] > SEVERITY_RANK[worst]:
            worst = severity
    return worst


def _parse_bool(value: Any, *, field_name: str, job_hint: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "y", "1", "on"):
            return True
        if lowered in ("false", "no", "n", "0", "off"):
            return False
    raise ConfigError(f"{job_hint}: {field_name}는 true/false여야 합니다 (받은 값 {value!r})")


def _string_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _check_ts(value: Any, *, field_name: str, job_hint: str) -> Optional[str]:
    text = _string_or_none(value)
    if text is None:
        return None
    try:
        parse_ts(text)
    except ValueError as exc:
        raise ConfigError(f"{job_hint}: {field_name} 시각 형식 오류 — {text!r}") from exc
    return text


def load_before(path: str | Path, *, default_tz: Any = None) -> BeforeSnapshot:
    """before.json을 읽어 검증한다. dict({"jobs": [...]})와 배열 둘 다 받는다."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"before.json이 없습니다: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"before.json이 UTF-8이 아닙니다: {path}") from exc
    return parse_before(text, source_hint=path.name, default_tz=default_tz)


def parse_before(
    text: str, *, source_hint: str = "before.json", default_tz: Any = None
) -> BeforeSnapshot:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{source_hint}: JSON 문법 오류 — line {exc.lineno} col {exc.colno}: {exc.msg}"
        ) from exc

    if isinstance(data, dict):
        raw_jobs = data.get("jobs")
        source = _string_or_none(data.get("source"))
        captured = _check_ts(
            data.get("captured_at"), field_name="captured_at", job_hint=source_hint
        )
        if captured is not None:
            # 저장은 UTC로 정규화하되, 사용자가 준 표기는 감사용으로 유지한다.
            captured = str(data.get("captured_at"))
    elif isinstance(data, list):
        raw_jobs = data
        source = None
        captured = None
        data = {"jobs": data}
    else:
        raise ConfigError(f"{source_hint}: 최상위가 객체 또는 배열이어야 합니다")

    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise ConfigError(f"{source_hint}: jobs가 비어 있거나 배열이 아닙니다")

    jobs: list[BeforeJob] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw_jobs):
        hint = f"{source_hint}: jobs[{index}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{hint}가 객체가 아닙니다")
        job_id = _string_or_none(entry.get("id") or entry.get("job_id"))
        if not job_id:
            raise ConfigError(f"{hint}: id가 없습니다")
        if job_id in seen:
            raise ConfigError(f"{hint}: id 중복 — {job_id}")
        seen.add(job_id)
        enabled = _parse_bool(entry.get("enabled", True), field_name="enabled", job_hint=hint)
        jobs.append(
            BeforeJob(
                id=job_id,
                name=_string_or_none(entry.get("name")) or job_id,
                schedule=_string_or_none(entry.get("schedule") or entry.get("cron")),
                enabled=enabled,
                last_success_at=_check_ts(
                    entry.get("last_success_at"),
                    field_name="last_success_at",
                    job_hint=hint,
                ),
                disabled_at=_check_ts(
                    entry.get("disabled_at"), field_name="disabled_at", job_hint=hint
                ),
                raw=dict(entry),
            )
        )

    normalized = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return BeforeSnapshot(
        source=source,
        captured_at=captured,
        jobs=jobs,
        sha256=sha256_text(normalized),
        raw_json=json.dumps(
            {"source": source, "captured_at": captured, "jobs": raw_jobs},
            ensure_ascii=False,
            sort_keys=True,
        ),
    )


def evaluate_job(
    job: dict[str, Any],
    *,
    now: Optional[datetime] = None,
    policy: Optional[Policy] = None,
    expected_first_run_at: Optional[str] = None,
    running_since: Optional[str] = None,
) -> JobHealth:
    """작업 하나의 지연·침묵·실패 상태. check와 migration-audit이 공유한다."""
    policy = policy or Policy()
    moment = now or utcnow()
    deadline = int(job["expected_interval_sec"]) + int(job["grace_sec"])
    failures = int(job["consecutive_failures"])
    issues: list[Issue] = []
    silence: Optional[float] = None

    if not job["enabled"]:
        return JobHealth(
            job_id=job["job_id"],
            enabled=False,
            state="DISABLED",
            severity="ok",
            deadline_sec=deadline,
            silence_sec=None,
            consecutive_failures=failures,
        )

    first_run = parse_ts(job["first_run_at"])
    if first_run is None:
        expected = parse_ts(expected_first_run_at)
        if expected is not None and expected > moment:
            issues.append(
                Issue(
                    PENDING_CODE,
                    "info",
                    job["job_id"],
                    f"첫 실행 예정 {iso(expected)} — 아직 기한 전",
                    {"expected_first_run_at": iso(expected)},
                )
            )
        else:
            detail = "활성화됐지만 실행 시작 0회"
            if expected is not None:
                detail += f" (첫 실행 예정 {iso(expected)}이 지남)"
            issues.append(
                Issue(
                    "REGISTERED_NEVER_RAN",
                    "critical",
                    job["job_id"],
                    detail,
                    {"expected_first_run_at": iso(expected) if expected else None},
                )
            )
    else:
        last_success = parse_ts(job["last_success_at"])
        reference = last_success or first_run
        silence = max(0.0, (moment - reference).total_seconds())
        multiplier = max(1.0, float(policy.stale_critical_multiplier))

        if silence > deadline:
            severity = "critical" if silence >= deadline * multiplier else "warn"
            if last_success is None:
                detail = f"성공 0회 — 첫 실행 후 {humanize_sec(silence)} 경과 (기한 {humanize_sec(deadline)})"
                severity = "critical"
            else:
                detail = (
                    f"마지막 성공 {humanize_sec(silence)} 전 "
                    f"(기한 {humanize_sec(deadline)} = 주기 {humanize_sec(job['expected_interval_sec'])}"
                    f" + 유예 {humanize_sec(job['grace_sec'])})"
                )
            issues.append(
                Issue(
                    "STALE_OR_SILENT",
                    severity,
                    job["job_id"],
                    detail,
                    {
                        "silence_sec": silence,
                        "deadline_sec": deadline,
                        "last_success_at": iso(last_success) if last_success else None,
                    },
                )
            )

    if failures >= policy.failure_threshold:
        severity = (
            "critical" if failures >= policy.critical_failure_threshold else "warn"
        )
        issues.append(
            Issue(
                "CONSECUTIVE_FAILURES",
                severity,
                job["job_id"],
                f"연속 실패 {failures}회 (임계 {policy.failure_threshold})",
                {"consecutive_failures": failures},
            )
        )

    started = parse_ts(running_since)
    if started is not None:
        running_for = max(0.0, (moment - started).total_seconds())
        if running_for > deadline:
            issues.append(
                Issue(
                    "RUN_STUCK",
                    # Running past its own deadline means the job is not
                    # producing results; a warn was hidden in the board.
                    "critical",
                    job["job_id"],
                    f"running 상태가 {humanize_sec(running_for)}째 (기한 {humanize_sec(deadline)})",
                    {"running_since": iso(started), "running_sec": running_for},
                )
            )

    severity = worst_severity(issue.severity for issue in issues)
    state = "OK"
    for candidate in ("critical", "warn", "info"):
        match = next((issue for issue in issues if issue.severity == candidate), None)
        if match is not None:
            state = match.code
            break

    return JobHealth(
        job_id=job["job_id"],
        enabled=True,
        state=state,
        severity=severity,
        deadline_sec=deadline,
        silence_sec=silence,
        consecutive_failures=failures,
        issues=issues,
    )


def check_jobs(
    ledger: Ledger,
    *,
    now: Optional[datetime] = None,
    policy: Optional[Policy] = None,
    include_disabled: bool = False,
) -> list[JobHealth]:
    moment = now or utcnow()
    health: list[JobHealth] = []
    for job in ledger.list_jobs():
        if not job["enabled"] and not include_disabled:
            continue
        health.append(
            evaluate_job(
                job,
                now=moment,
                policy=policy,
                running_since=ledger.running_since(job["job_id"]),
            )
        )
    return health


def _similar(a: Optional[str], b: Optional[str]) -> bool:
    left = (a or "").strip().lower()
    right = (b or "").strip().lower()
    if not left or not right:
        return True
    return left == right or left in right or right in left


def _find_new_job(
    ledger: Ledger, legacy: BeforeJob, item: Optional[dict[str, Any]]
) -> tuple[Optional[dict[str, Any]], str]:
    """legacy job에 대응하는 신환경 작업과 매칭 근거를 돌려준다."""
    if item and item.get("new_job_id"):
        job = ledger.get_job(item["new_job_id"])
        if job is not None:
            return job, "plan-item"
    job = ledger.get_job(legacy.id)
    if job is not None:
        # 같은 id라도 이름과 스케줄이 모두 다르면 다른 작업이 id를 재사용한
        # 것일 수 있다 — "이관됨"으로 조용히 넘기면 안 된다.
        if not _similar(job.get("name"), legacy.name) and not _similar(job.get("schedule"), legacy.schedule):
            return job, "same-id-reused"
        return job, "same-id"
    for candidate in ledger.list_jobs():
        if candidate.get("migrated_from") == legacy.id:
            return candidate, "migrated-from"
    return None, "none"


def audit(
    ledger: Ledger,
    snapshot: BeforeSnapshot,
    *,
    plan_name: Optional[str] = None,
    items: Optional[Sequence[dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    policy: Optional[Policy] = None,
) -> AuditResult:
    """before.json과 현재 원장을 대조해 갭을 낸다."""
    moment = now or utcnow()
    policy = policy or Policy()
    if items is None:
        items = []
        if plan_name:
            plan = ledger.get_plan(plan_name)
            if plan is None:
                raise NotFoundError(f"이관 플랜이 없습니다: {plan_name}")
            items = ledger.get_items(int(plan["plan_id"]))
    item_map = {item["legacy_id"]: item for item in items}

    issues: list[Issue] = []
    retired: list[str] = []
    jobs: list[JobHealth] = []
    item_dicts: list[dict[str, Any]] = []
    seen_jobs: set[str] = set()
    issue_index: dict[tuple[str, Optional[str]], Issue] = {}

    for legacy in snapshot.jobs:
        item = item_map.get(legacy.id)
        if item and item.get("retired"):
            retired.append(legacy.id)
            item_dicts.append({**item, "status": "retired"})
            continue

        job, match = _find_new_job(ledger, legacy, item)
        expected_first = item.get("expected_first_run_at") if item else None
        item_status = "matched" if job is not None else "missing"

        if job is not None and match == "same-id-reused":
            issues.append(
                Issue(
                    "W_ID_REUSED",
                    "warn",
                    job["job_id"],
                    f"'{legacy.id}'와 같은 id의 작업이 있지만 이름·스케줄이 모두 다릅니다 "
                    f"(legacy: {legacy.name!r}/{legacy.schedule!r}, "
                    f"new: {job.get('name')!r}/{job.get('schedule')!r}) — id 재사용인지 확인하세요",
                    {
                        "legacy_id": legacy.id,
                        "new_job_id": job["job_id"],
                        "legacy_name": legacy.name,
                        "new_name": job.get("name"),
                        "match": match,
                    },
                )
            )

        if job is None:
            if legacy.enabled:
                issues.append(
                    Issue(
                        "MISSING_ACTIVE_LEGACY",
                        "critical",
                        None,
                        f"구환경에서 켜져 있던 '{legacy.id}'가 신환경에 없음",
                        {
                            "legacy_id": legacy.id,
                            "legacy_name": legacy.name,
                            "schedule": legacy.schedule,
                            "last_success_at": legacy.last_success_at,
                            "match": match,
                        },
                    )
                )
            else:
                when = f"{legacy.disabled_at}에 " if legacy.disabled_at else ""
                issues.append(
                    Issue(
                        "DISABLED_NOT_MIGRATED",
                        "critical",
                        None,
                        f"구환경에서 '{legacy.id}'를 {when}껐지만 신환경에 등록이 없음",
                        {
                            "legacy_id": legacy.id,
                            "legacy_name": legacy.name,
                            "schedule": legacy.schedule,
                            "disabled_at": legacy.disabled_at,
                            "last_success_at": legacy.last_success_at,
                            "match": match,
                        },
                    )
                )
            item_dicts.append(
                {
                    **(item or {}),
                    "legacy_id": legacy.id,
                    "legacy_enabled": 1 if legacy.enabled else 0,
                    "new_job_id": None,
                    "match": match,
                    "status": item_status,
                }
            )
            continue

        if not job["enabled"]:
            if legacy.enabled:
                issues.append(
                    Issue(
                        "NEW_JOB_DISABLED",
                        "critical",
                        job["job_id"],
                        f"'{legacy.id}'를 이관했지만 신환경 작업 '{job['job_id']}'가 비활성",
                        {"legacy_id": legacy.id, "new_job_id": job["job_id"], "match": match},
                    )
                )
            item_dicts.append(
                {
                    **(item or {}),
                    "legacy_id": legacy.id,
                    "new_job_id": job["job_id"],
                    "match": match,
                    "status": "migrated-disabled",
                }
            )
            continue

        health = evaluate_job(
            job,
            now=moment,
            policy=policy,
            expected_first_run_at=expected_first,
            running_since=ledger.running_since(job["job_id"]),
        )
        jobs.append(health)
        seen_jobs.add(job["job_id"])
        for issue in health.issues:
            if issue.code == PENDING_CODE:
                continue
            issue.data.setdefault("legacy_id", legacy.id)
            issue.data.setdefault("new_job_id", job["job_id"])
            issue.data.setdefault("match", match)
            # 여러 legacy가 같은 신환경 작업을 가리키면 이슈는 한 번만 낸다.
            # 같은 id로 매칭된 legacy가 있으면 그쪽에 귀속시키는 편이 읽기 좋다.
            key = (issue.code, issue.job_id)
            existing = issue_index.get(key)
            if existing is not None:
                if job["job_id"] == legacy.id:
                    existing.data["legacy_id"] = legacy.id
                continue
            issue_index[key] = issue
            issues.append(issue)
        item_status = "pending-first-run" if health.state == PENDING_CODE else health.state
        item_dicts.append(
            {
                **(item or {}),
                "legacy_id": legacy.id,
                "new_job_id": job["job_id"],
                "match": match,
                "expected_first_run_at": expected_first,
                "status": item_status,
                "new_job_enabled": bool(job["enabled"]),
                "new_job_first_run_at": job["first_run_at"],
                "new_job_last_success_at": job["last_success_at"],
                "state": health.state,
                "severity": health.severity,
            }
        )

    return AuditResult(
        plan_name=plan_name,
        source=snapshot.source,
        captured_at=snapshot.captured_at,
        checked_legacy=len(snapshot.jobs),
        retired=retired,
        issues=issues,
        items=item_dicts,
        jobs=jobs,
        generated_at=iso(moment),
    )


def enqueue_issues(
    ledger: Ledger,
    issues: Sequence[Issue],
    *,
    now: Optional[datetime] = None,
    topic: str = "check.alert",
    source: Optional[str] = None,
) -> dict[str, int]:
    """이슈를 아웃박스에 적재한다. 같은 코드·대상·날짜는 하루 한 번만.

    트랜잭셔널 아웃박스이므로 이 적재는 호출자의 상태 기록과 같은 DB에 남는다.
    """
    moment = now or utcnow()
    stamp = iso(moment)
    day = moment.strftime("%Y-%m-%d")
    enqueued = 0
    duplicates = 0
    for issue in issues:
        if issue.severity in ("ok", "info"):
            continue
        target = issue.job_id or issue.data.get("legacy_id") or "unknown"
        dedupe = f"{issue.code}:{target}:{day}"
        payload = {
            "event": issue.code,
            "severity": issue.severity,
            "job_id": issue.job_id,
            "target": target,
            "detail": issue.detail,
            "detected_at": stamp,
            "source": source,
            "data": issue.data,
        }
        if topic == "migration.gap":
            payload["event"] = "migration.gap"
            payload["gap"] = issue.code
        result = ledger.enqueue_outbox(
            topic, payload, dedupe_key=dedupe, now=stamp
        )
        if result is None:
            duplicates += 1
        else:
            enqueued += 1
    return {"enqueued": enqueued, "skipped_duplicates": duplicates}


def next_deadline_hint(job: dict[str, Any], health: JobHealth) -> Optional[str]:
    """현황판에 쓸 '다음 기한' 문자열."""
    if not health.enabled:
        return None
    deadline = health.deadline_sec
    return humanize_sec(deadline)


def summarize(health: Sequence[JobHealth]) -> dict[str, int]:
    counts = {"ok": 0, "info": 0, "warn": 0, "critical": 0, "disabled": 0}
    for item in health:
        if not item.enabled:
            counts["disabled"] += 1
        else:
            counts[item.severity] = counts.get(item.severity, 0) + 1
    return counts
