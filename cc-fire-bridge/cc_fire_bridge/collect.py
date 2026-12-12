"""수집·수용 기준 판정·증거 작성 (L7)."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import money
from .config import Config
from .errors import CfbError
from .executor import env_values
from .journal import JournalClient
from .ledger import Ledger
from .models import (CHECK_KINDS, EVIDENCE_SCHEMA, MAX_CRITERIA_LOG_FILES,
                     MAX_CRIT_FILE_BYTES, MAX_FILE_READ_BYTES, MAX_LINE_BYTES,
                     MAX_LOG_BYTES, MAX_RESULT_EXCERPT, REGEX_FILE_BUDGET_SEC,
                     REGEX_TOTAL_BUDGET_SEC, SCHEMA_VERSION, TOOL_NAME,
                     TOOL_VERSION, Acceptance, Attempt, CheckKind,
                     CriterionResult, HeadlessResult, RepoInfo, Task, now_ms,
                     to_iso)
from .paths import check_out_path, link_reason, resolve_input
from .task import task_from_snapshot
from .text import (assert_redacted, canonical_json, clip, neutralize_escapes,
                   redact, redact_env, sanitize_controls, sha256_hex)
from . import text as text_mod


class _BadJson(Exception):
    pass


def _reject_constant(value: str):
    raise _BadJson(value)


def _loads(text: str) -> Any:
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant)
    except (_BadJson, json.JSONDecodeError, ValueError) as exc:
        raise _BadJson(str(exc))


def parse_headless_json(text: str, *,
                        patterns: Sequence[tuple[str, str]] = ()) -> HeadlessResult:
    warnings: list[str] = []
    if not isinstance(text, str):
        return HeadlessResult(found=False)
    if len(text) > MAX_LOG_BYTES:
        text = text[-MAX_LOG_BYTES:]
    lines = text.splitlines()
    payload: dict[str, Any] | None = None
    for line in reversed(lines[-200:]):
        candidate = line.strip()
        if not (candidate.startswith("{") and candidate.endswith("}")):
            continue
        try:
            value = _loads(candidate)
        except _BadJson:
            continue
        if isinstance(value, dict):
            payload = value
            break
    if payload is None:
        whole = text.strip()
        if whole.startswith("{") and whole.endswith("}"):
            try:
                value = _loads(whole)
            except _BadJson:
                value = None
            if isinstance(value, dict):
                payload = value
    if payload is None:
        return HeadlessResult(found=False)

    type_ = payload.get("type") if isinstance(payload.get("type"), str) else ""
    subtype = payload.get("subtype") if isinstance(payload.get("subtype"), str) else ""
    is_error = payload.get("is_error") if isinstance(payload.get("is_error"), bool) else None
    result_text = payload.get("result") if isinstance(payload.get("result"), str) else ""
    session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else None
    num_turns = payload.get("num_turns") if isinstance(payload.get("num_turns"), int) else None
    duration_ms = payload.get("duration_ms") if isinstance(payload.get("duration_ms"), int) else None
    if type_ and type_ != "result":
        warnings.append("CFB-W020")
    total_micros: int | None = None
    cost_source = "unknown"
    raw_cost = payload.get("total_cost_usd")
    if raw_cost is not None:
        value: Decimal | None = None
        if isinstance(raw_cost, Decimal):
            value = raw_cost
        elif isinstance(raw_cost, int) and not isinstance(raw_cost, bool):
            value = Decimal(raw_cost)
        elif isinstance(raw_cost, str):
            try:
                value = Decimal(raw_cost.strip())
            except InvalidOperation:
                value = None
        if value is not None:
            try:
                total_micros, rounded = money.from_json_number(value)
                cost_source = "headless_json"
                if rounded:
                    warnings.append("CFB-W018")
            except CfbError:
                total_micros = None
                cost_source = "unknown"
    if total_micros is None:
        if "CFB-W003" not in warnings:
            warnings.append("CFB-W003")
        cost_source = "unknown" if raw_cost is not None else "unknown"
    return HeadlessResult(found=True, type=type_, subtype=subtype, is_error=is_error,
                          result_text=result_text, session_id=session_id,
                          total_micros=total_micros, cost_source=cost_source,
                          num_turns=num_turns, duration_ms=duration_ms,
                          warnings=tuple(dict.fromkeys(warnings)))


def _file_sha(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_CRIT_FILE_BYTES)
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{path}: {exc}")
    return sha256_hex(data)


def hash_targets(task: Task, repo: RepoInfo) -> dict[str, str]:
    root = Path(repo.real)
    out: dict[str, str] = {}
    for crit in task.acceptance:
        path_text = crit.check.path
        if not path_text:
            continue
        try:
            resolved = resolve_input(root, path_text, must_exist=True)
        except CfbError:
            continue
        try:
            if resolved.is_file() and link_reason(resolved) == "none":
                if resolved.stat().st_size <= MAX_CRIT_FILE_BYTES:
                    out[path_text] = _file_sha(resolved)
        except OSError:
            continue
    return out


def load_pre_hashes(ledger: Ledger, attempt: Attempt) -> dict[str, str]:
    if attempt.pre_hashes:
        return dict(attempt.pre_hashes)
    meta_path = None
    if attempt.stdout_path:
        meta_path = Path(attempt.stdout_path).with_name("meta.json")
    if meta_path is not None and meta_path.exists():
        try:
            with open(meta_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            pre = data.get("pre_hashes")
            if isinstance(pre, dict):
                return {str(k): str(v) for k, v in pre.items()}
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def _grep_file(path: Path, pattern, min_matches: int, deadline: float,
               file_deadline: float) -> tuple[int, bool]:
    matches = 0
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                if time.monotonic() >= file_deadline or time.monotonic() >= deadline:
                    return matches, True
                line = raw[:MAX_LINE_BYTES].decode("utf-8", errors="replace")
                if pattern.search(line):
                    matches += 1
                    if matches >= min_matches:
                        return matches, False
    except OSError:
        return matches, False
    return matches, False


def _check_grep(root: Path, check, result: dict) -> CriterionResult:
    try:
        import re
        pattern = re.compile(check.pattern)
    except re.error:
        return CriterionResult("", "unverified", "정규식 오류")
    try:
        target = resolve_input(root, check.path, must_exist=True)
    except CfbError as exc:
        return CriterionResult("", "fail", clip(exc.message, 200))
    deadline = time.monotonic() + REGEX_TOTAL_BUDGET_SEC
    if target.is_file():
        files = [target]
    else:
        files = []
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in sorted(dirnames)
                           if link_reason(Path(dirpath) / d) == "none"]
            for name in sorted(filenames):
                candidate = Path(dirpath) / name
                if link_reason(candidate) != "none":
                    continue
                files.append(candidate)
                if len(files) >= check.max_files:
                    break
            if len(files) >= check.max_files:
                break
    matches = 0
    scanned = 0
    truncated = False
    for file_path in files:
        if time.monotonic() >= deadline:
            truncated = True
            break
        try:
            if file_path.stat().st_size > MAX_CRIT_FILE_BYTES:
                continue
        except OSError:
            continue
        file_deadline = time.monotonic() + REGEX_FILE_BUDGET_SEC
        found, over = _grep_file(file_path, pattern, check.min_matches,
                                 deadline, file_deadline)
        scanned += 1
        matches += found
        if over:
            truncated = True
            break
        if matches >= check.min_matches:
            break
    if truncated and matches < check.min_matches:
        return CriterionResult("", "unverified",
                               f"정규식 시간 예산 초과: {scanned}파일째")
    if len(files) >= check.max_files and matches < check.min_matches:
        return CriterionResult("", "unverified",
                               f"파일 상한 {check.max_files}개에서 멈춤")
    if matches >= check.min_matches:
        return CriterionResult("", "pass", f"{matches}곳 일치")
    return CriterionResult("", "fail", f"{matches}곳 일치(< {check.min_matches})")


def evaluate_acceptance(task: Task, repo: RepoInfo, *,
                        pre_hashes: Mapping[str, str],
                        result_text: str) -> Acceptance:
    root = Path(repo.real) if repo and repo.real else None
    results: list[CriterionResult] = []
    for crit in task.acceptance:
        check = crit.check
        try:
            if check.kind == CheckKind.FILE_EXISTS:
                if root is None:
                    results.append(CriterionResult(crit.id, "unverified", "저장소 없음"))
                    continue
                try:
                    resolved = resolve_input(root, check.path, must_exist=True,
                                             must_be_file=True)
                except CfbError as exc:
                    if exc.code == "CFB-E119":
                        results.append(CriterionResult(crit.id, "fail", "링크 파일"))
                    else:
                        results.append(CriterionResult(crit.id, "fail",
                                                       clip(exc.message, 200)))
                    continue
                results.append(CriterionResult(crit.id, "pass", "파일 있음"))
            elif check.kind == CheckKind.FILE_CHANGED:
                if root is None:
                    results.append(CriterionResult(crit.id, "unverified", "저장소 없음"))
                    continue
                if not pre_hashes:
                    results.append(CriterionResult(crit.id, "unverified",
                                                   "기준 해시 없음"))
                    continue
                try:
                    resolved = resolve_input(root, check.path, must_exist=True,
                                             must_be_file=True)
                except CfbError as exc:
                    results.append(CriterionResult(crit.id, "fail",
                                                   clip(exc.message, 200)))
                    continue
                current = _file_sha(resolved)
                before = pre_hashes.get(check.path)
                if before is None:
                    results.append(CriterionResult(crit.id, "pass",
                                                   "새로 생성됨"))
                elif before != current:
                    results.append(CriterionResult(
                        crit.id, "pass", f"sha256 {before[:6]}→{current[:6]}"))
                else:
                    results.append(CriterionResult(crit.id, "fail", "변경 없음"))
            elif check.kind == CheckKind.GREP:
                if root is None:
                    results.append(CriterionResult(crit.id, "unverified", "저장소 없음"))
                    continue
                partial = _check_grep(root, check, {})
                results.append(CriterionResult(crit.id, partial.verdict,
                                               partial.detail))
            elif check.kind == CheckKind.RESULT_CONTAINS:
                if not result_text:
                    results.append(CriterionResult(crit.id, "unverified",
                                                   "결과 텍스트 없음"))
                elif check.value in result_text:
                    results.append(CriterionResult(crit.id, "pass",
                                                   f"'{check.value}' 있음"))
                else:
                    results.append(CriterionResult(crit.id, "fail",
                                                   f"'{check.value}' 없음"))
            else:
                results.append(CriterionResult(crit.id, "unverified", "수동 확인 항목"))
        except CfbError as exc:
            results.append(CriterionResult(crit.id, "unverified",
                                           clip(exc.message, 200)))
        except OSError as exc:
            results.append(CriterionResult(crit.id, "unverified", clip(str(exc), 200)))
    verdicts = [r.verdict for r in results]
    if not verdicts:
        overall = "not_run"
    elif "fail" in verdicts:
        overall = "fail"
    elif "unverified" in verdicts:
        overall = "unverified"
    else:
        overall = "pass"
    return Acceptance(overall=overall, results=tuple(results))


# ── 증거 ────────────────────────────────────────────────────────────
def _empty_budget(reservation_id: str | None, est: int, settled: bool,
                  settled_micros: int | None) -> dict[str, Any]:
    return {"reservation_id": reservation_id, "est_micros": int(est),
            "settled": bool(settled), "settled_micros": settled_micros}


def _artifact_hashes(attempt: Attempt) -> dict[str, Any]:
    out = {"stdout_sha256": "", "stderr_sha256": "", "stdout_bytes": 0,
           "stderr_bytes": 0}
    for key, path in (("stdout", attempt.stdout_path), ("stderr", attempt.stderr_path)):
        if not path:
            continue
        p = Path(path)
        try:
            if p.is_file():
                data = p.read_bytes()
                out[f"{key}_sha256"] = sha256_hex(data)
                out[f"{key}_bytes"] = len(data)
        except OSError:
            pass
    return out


def _read_meta(attempt: Attempt) -> dict[str, Any]:
    if not attempt.stdout_path:
        return {}
    meta_path = Path(attempt.stdout_path).with_name("meta.json")
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _meta_flag(attempt: Attempt, key: str) -> bool:
    if not attempt.stdout_path:
        return False
    meta_path = Path(attempt.stdout_path).with_name("meta.json")
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return False
    return bool(data.get(key))


def _meta_stats(attempt: Attempt) -> dict[str, int]:
    stats = {"redactions": 0, "controls_removed": 0, "osc_neutralized": 0,
             "env_secret_matches": 0}
    if not attempt.stdout_path:
        return stats
    meta_path = Path(attempt.stdout_path).with_name("meta.json")
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return stats
    for key in ("redactions", "controls_removed", "osc_neutralized",
                "env_secret_matches"):
        if isinstance(data.get(key), int):
            stats[key] = int(data[key])
    return stats


def build_evidence(ledger: Ledger, config: Config, attempt: Attempt, task: Task,
                   *, acceptance: Acceptance, headless: HeadlessResult | None,
                   result_excerpt: str, warnings: Sequence[str],
                   error: CfbError | None, now: int) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    try:
        snapshot = ledger.task_snapshot(attempt.task_fp)
    except CfbError:
        snapshot = {}
    prompt_sha = snapshot.get("prompt_sha256", "") or ""
    artifacts = _artifact_hashes(attempt)
    stats = _meta_stats(attempt)
    meta_started = None
    meta_argv = None
    if attempt.stdout_path:
        meta_path = Path(attempt.stdout_path).with_name("meta.json")
        try:
            with open(meta_path, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            meta_started = meta.get("started_ms")
            meta_argv = meta.get("argv_sha256")
        except (OSError, json.JSONDecodeError):
            pass
    if not meta_argv:
        meta_argv = sha256_hex(canonical_json({"argv": []}))
    if attempt.mode == "cloud":
        command = "cloud"
    elif attempt.status == "blocked" or attempt.exit_code is None:
        command = "none"
    else:
        command = config.local.command
    cost_micros = attempt.cost_micros if attempt.cost_micros is not None else 0
    source = attempt.cost_source or ("unknown" if attempt.cost_micros is None else "headless_json")
    if attempt.budget_reservation_id is None and not config.budget.enabled:
        budget = _empty_budget(None, 0, True, None)
    else:
        budget = _empty_budget(attempt.budget_reservation_id,
                               attempt.budget_est_micros, attempt.budget_settled,
                               attempt.cost_micros if attempt.budget_settled else None)
    safe_excerpt = clip(result_excerpt or "", MAX_RESULT_EXCERPT)
    return {
        "schema": EVIDENCE_SCHEMA,
        "generated_at": to_iso(now),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION,
                 "schema_version": SCHEMA_VERSION},
        "attempt_id": attempt.attempt_id,
        "attempt_seq": int(attempt.attempt_seq),
        "task_id": attempt.task_id,
        "task_title": (snapshot.get("title") or task.title)[:200],
        "mode": attempt.mode,
        "status": attempt.status,
        "idem_key": attempt.idem_key,
        "repo": {"root_id": _root_id_of(config), "path": config.repo.path,
                 "head": _snapshot_head(snapshot), "dirty": _dirty_of(config)},
        "approval": {"present": attempt.approval_hash is not None,
                     "hash": attempt.approval_hash,
                     "expires_at": _approval_expiry(ledger, attempt)},
        "timing": {"created_at": to_iso(attempt.created_ms),
                   "started_at": to_iso(meta_started),
                   "finished_at": to_iso(attempt.finished_ms),
                   "duration_ms": (int(attempt.finished_ms) - int(meta_started)
                                   if attempt.finished_ms and meta_started else None)},
        "executor": {"command": command, "argv_sha256": meta_argv,
                     "exit_code": attempt.exit_code,
                     "session_id": attempt.session_id,
                     "session_url": attempt.session_url,
                     "timed_out": bool(_meta_flag(attempt, "timed_out")),
                     "killed": bool(_meta_flag(attempt, "killed"))},
        "cost": {"total_micros": cost_micros, "usd": money.format_micros(cost_micros),
                 "source": source},
        "acceptance": {"overall": acceptance.overall,
                       "results": [{"id": r.id, "verdict": r.verdict,
                                    "detail": r.detail} for r in acceptance.results]},
        "budget": budget,
        "artifacts": {"prompt_sha256": prompt_sha,
                      "stdout_sha256": artifacts["stdout_sha256"],
                      "stderr_sha256": artifacts["stderr_sha256"],
                      "stdout_bytes": artifacts["stdout_bytes"],
                      "stderr_bytes": artifacts["stderr_bytes"],
                      "result_excerpt": safe_excerpt},
        "safety": stats,
        "warnings": list(dict.fromkeys(warnings)),
        "error": None if error is None else {"code": error.code,
                                             "message": error.message},
    }


def _root_id_of(config: Config) -> str:
    from .paths import root_id as _rid
    repo = config.repo_real()
    return _rid(repo) if repo is not None else ""


def _snapshot_head(snapshot: Mapping[str, Any]) -> str:
    return str(snapshot.get("repo_head") or "")


def _dirty_of(config: Config) -> bool | None:
    try:
        from .paths import resolve_repo_head
        repo = config.repo_real()
        if repo is None:
            return None
        return resolve_repo_head(repo)[2]
    except CfbError:
        return None


def _approval_expiry(ledger: Ledger, attempt: Attempt) -> str | None:
    if not attempt.approval_hash:
        return None
    row = ledger.get_approval(attempt.approval_hash)
    return to_iso(row.expires_ms) if row else None


def _prepare(evidence: Mapping[str, Any], config: Config) -> str:
    assert_redacted(evidence, patterns=config.patterns())
    text = canonical_json(evidence)
    if len(text.encode("utf-8")) > 262144:
        raise CfbError("CFB-E111", detail="evidence 256 KiB 초과")
    return text + "\n"


def write_evidence(config: Config, evidence: Mapping[str, Any],
                   *, task_id: str, attempt_id: str,
                   latest: bool = True) -> tuple[Path, str]:
    text = _prepare(evidence, config)
    directory = config.evidence_dir() / task_id
    path = directory / f"{attempt_id}.json"
    # 출력 봉인(§15.4): evidence/<task>가 링크로 바뀌었으면 그 너머에 쓰지 않는다.
    check_out_path(directory, allow_dir=True)
    check_out_path(path)
    if path.exists():
        try:
            data = path.read_bytes()
        except OSError:
            data = None
        if data is not None:
            # 시도별 파일은 불변, latest.json은 현재 뷰라 다시 쓴다(§10.3).
            if latest:
                try:
                    text_mod.atomic_write_text(directory / "latest.json", text)
                except CfbError as exc:
                    raise CfbError("CFB-X012", detail=exc.detail)
            return path, sha256_hex(data)
    try:
        text_mod.atomic_write_text(path, text)
        if latest:
            text_mod.atomic_write_text(directory / "latest.json", text)
    except CfbError as exc:
        raise CfbError("CFB-X012", detail=exc.detail)
    return path, sha256_hex(text.encode("utf-8"))


def write_latest(config: Config, evidence: Mapping[str, Any], *,
                 task_id: str) -> Path:
    text = _prepare(evidence, config)
    path = config.evidence_dir() / task_id / "latest.json"
    check_out_path(path.parent, allow_dir=True)
    check_out_path(path)
    try:
        text_mod.atomic_write_text(path, text)
    except CfbError as exc:
        raise CfbError("CFB-X012", detail=exc.detail)
    return path


def write_blocked_evidence(config: Config, task: Task, *,
                           attempt_id: str, attempt_seq: int, mode: str,
                           idem_key: str, pre_hashes: Mapping[str, str],
                           error: CfbError, warnings: Sequence[str] = (),
                           patterns: Sequence[tuple[str, str]] = (),
                           env: Mapping[str, str] | None = None,
                           now: int | None = None) -> tuple[Path, str]:
    now = now_ms() if now is None else int(now)
    text = error.message
    if env:
        safe, _ = redact_env(text, env_values(config, env))
        text = safe
    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "generated_at": to_iso(now),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION,
                 "schema_version": SCHEMA_VERSION},
        "attempt_id": attempt_id,
        "attempt_seq": int(attempt_seq),
        "task_id": task.task_id,
        "task_title": task.title[:200],
        "mode": mode,
        "status": "blocked",
        "idem_key": idem_key,
        "repo": {"root_id": _root_id_of(config), "path": config.repo.path,
                 "head": task.repo_head, "dirty": _dirty_of(config)},
        "approval": {"present": False, "hash": None, "expires_at": None},
        "timing": {"created_at": to_iso(now), "started_at": None,
                   "finished_at": to_iso(now), "duration_ms": 0},
        "executor": {"command": "none",
                     "argv_sha256": sha256_hex(canonical_json({"argv": []})),
                     "exit_code": None, "session_id": None, "session_url": None,
                     "timed_out": False, "killed": False},
        "cost": {"total_micros": 0, "usd": money.format_micros(0),
                 "source": "none"},
        "acceptance": {"overall": "not_run", "results": []},
        "budget": _empty_budget(None, 0, True, None),
        "artifacts": {"prompt_sha256": sha256_hex(task.prompt),
                      "stdout_sha256": "", "stderr_sha256": "",
                      "stdout_bytes": 0, "stderr_bytes": 0,
                      "result_excerpt": ""},
        "safety": {"redactions": 0, "controls_removed": 0,
                   "osc_neutralized": 0, "env_secret_matches": 0},
        "warnings": list(dict.fromkeys(warnings)),
        "error": {"code": error.code, "message": text},
    }
    return write_evidence(config, evidence, task_id=task.task_id,
                          attempt_id=attempt_id, latest=True)


# ── collect 본체 ────────────────────────────────────────────────────
def _read_source_file(path: Path) -> str:
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            raw = fh.read(MAX_FILE_READ_BYTES + 1)
    except FileNotFoundError:
        raise CfbError("CFB-E101", detail=str(p))
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{p}: {exc}")
    if len(raw) > MAX_FILE_READ_BYTES:
        raise CfbError("CFB-E111", detail=f"--from-file 4 MiB 초과: {p}")
    return raw.decode("utf-8", errors="replace")


def collect(ledger: Ledger, config: Config, attempt: Attempt, task: Task, *,
            source: str, path: Path | None = None,
            patterns: Sequence[tuple[str, str]] = (),
            env: Mapping[str, str] | None = None,
            journal: JournalClient | None = None,
            budget_client: Any = None,
            journal_run: str | None = None,
            journal_token: str | None = None,
            settle: bool = True,
            now: int | None = None) -> tuple[Attempt, dict[str, Any]]:
    now = now_ms() if now is None else int(now)
    env = dict(os.environ) if env is None else dict(env)
    # 게이트에서 올린 경고(W001·W006·W012·W013·W024…)도 이 시도의 기록이다.
    warnings: list[str] = [w for w in attempt.warnings]
    repo = _repo_info(config)

    if attempt.status == "collected":
        acceptance = evaluate_acceptance(task, repo,
                                         pre_hashes=load_pre_hashes(ledger, attempt),
                                         result_text="")
        revision = ledger.add_acceptance(attempt.attempt_id, acceptance, now=now)
        evidence = build_evidence(ledger, config, attempt, task,
                                  acceptance=acceptance, headless=None,
                                  result_excerpt="", warnings=warnings,
                                  error=None, now=now)
        write_evidence(config, evidence, task_id=attempt.task_id,
                       attempt_id=attempt.attempt_id)
        return attempt, evidence
    if attempt.status in ("failed", "blocked"):
        raise CfbError("CFB-E118",
                       detail=f"{attempt.status} 시도는 수집할 수 없습니다")
    if attempt.status == "planned":
        raise CfbError("CFB-E118", detail="아직 실행 전입니다(planned)")

    headless: HeadlessResult | None = None
    exit_code = attempt.exit_code
    result_text = ""
    error: CfbError | None = None
    late = attempt.status == "unconfirmed"
    if late:
        warnings.append("CFB-W011")

    if source == "local":
        meta = _read_meta(attempt)
        if exit_code is None and isinstance(meta.get("exit_code"), int):
            exit_code = int(meta["exit_code"])
        if attempt.stdout_path:
            try:
                out_text, _ = text_mod.read_text_limited(
                    Path(attempt.stdout_path), max_bytes=MAX_LOG_BYTES)
            except CfbError:
                out_text = ""
            headless = parse_headless_json(out_text, patterns=patterns)
        if meta.get("timed_out"):
            error = CfbError("CFB-X003", detail="시간 초과")
        if not headless or not headless.found:
            error = error or CfbError("CFB-X005", detail="headless JSON 없음")
    elif source == "file":
        if path is None:
            raise CfbError("CFB-E101", detail="--from-file 경로가 필요합니다")
        raw = resolve_input(Path.cwd(), path, must_exist=True, must_be_file=True)
        text_in = _read_source_file(raw)
        parsed = None
        try:
            parsed = _loads(text_in.strip())
        except _BadJson:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("schema") == EVIDENCE_SCHEMA:
            if parsed.get("attempt_id") != attempt.attempt_id:
                raise CfbError("CFB-E118", detail="다른 시도의 증거 파일입니다")
            if parsed.get("task_id") != attempt.task_id:
                raise CfbError("CFB-E118", detail="다른 작업의 증거 파일입니다")
            executor = parsed.get("executor") or {}
            cost = parsed.get("cost") or {}
            exit_code = executor.get("exit_code")
            err = parsed.get("error") or {}
            headless = HeadlessResult(
                found=True, type="result",
                is_error=bool(err.get("code")),
                result_text=str((parsed.get("artifacts") or {}).get("result_excerpt") or ""),
                session_id=executor.get("session_id"),
                total_micros=int(cost.get("total_micros") or 0)
                if cost.get("source") in ("headless_json", "estimate") else None,
                cost_source=str(cost.get("source") or "unknown"),
            )
            if err.get("code"):
                error = CfbError(str(err["code"]), detail=str(err.get("message") or ""))
        else:
            headless = parse_headless_json(text_in, patterns=patterns)
        if headless and headless.found:
            result_text = headless.result_text
        elif not headless or not headless.found:
            error = error or CfbError("CFB-X005", detail="headless JSON 없음")
    elif source == "fetch":
        raise CfbError("CFB-X009", detail="--fetch는 미검증 엔드포인트입니다(가정 A2)")
    else:
        raise CfbError("CFB-E104", detail=f"알 수 없는 source: {source}")

    cost_micros: int | None = None
    cost_source = "unknown"
    if headless is not None and headless.found:
        warnings.extend(headless.warnings)
        result_text = result_text or headless.result_text
        cost_micros = headless.total_micros
        cost_source = headless.cost_source
    if error is None and attempt.error_code in ("CFB-X003", "CFB-X002"):
        code = attempt.error_code
        error = CfbError(code, detail="실행기가 정상 종료하지 않았습니다")

    if source == "file" and exit_code is None and headless is not None \
            and headless.found and error is None:
        exit_code = 0
    ok = (exit_code == 0 and error is None
          and headless is not None and headless.found
          and not (headless.is_error is True))
    outcome = "collected" if ok else "failed"
    if not ok and error is None:
        if exit_code not in (0, None):
            error = CfbError("CFB-X004" if (exit_code or 0) < 0 else "CFB-X003",
                             detail=f"exit {exit_code}")
        else:
            error = CfbError("CFB-X005", detail="headless JSON 없음")

    acceptance = evaluate_acceptance(task, repo,
                                     pre_hashes=load_pre_hashes(ledger, attempt),
                                     result_text=result_text)
    if any("수동 확인" in r.detail for r in acceptance.results):
        warnings.append("CFB-W008")
    if any("시간 예산" in r.detail for r in acceptance.results):
        warnings.append("CFB-W032")

    if outcome == "collected":
        settled, extra = _settle_with(budget_client, config, attempt,
                                      outcome="settle", cost_micros=cost_micros)
    else:
        kind = "void" if (attempt.exit_code is None
                          and attempt.error_code == "CFB-X002") else "settle"
        settled, extra = _settle_with(budget_client, config, attempt, outcome=kind,
                                      cost_micros=cost_micros)
    warnings.extend(extra)
    if not settle:
        settled = False

    finished = now
    if source == "local":
        meta = _read_meta(attempt)
        if isinstance(meta.get("finished_ms"), int):
            finished = int(meta["finished_ms"])
    view = replace(attempt, cost_micros=cost_micros, cost_source=cost_source,
                   exit_code=exit_code, status=outcome, finished_ms=finished,
                   session_id=(headless.session_id if headless and headless.session_id
                               else attempt.session_id))
    evidence = build_evidence(ledger, config, view, task,
                              acceptance=acceptance, headless=headless,
                              result_excerpt=result_text, warnings=warnings,
                              error=error, now=now)
    evidence["status"] = outcome
    ev_path, ev_sha = write_evidence(config, evidence, task_id=attempt.task_id,
                                     attempt_id=attempt.attempt_id)
    new_attempt = ledger.transition(
        attempt.attempt_id, outcome, actor="collect", now=now,
        finished_ms=finished, error=error, cost_micros=cost_micros,
        cost_source=cost_source, exit_code=exit_code,
        session_id=(headless.session_id if headless else None),
        evidence_path=str(ev_path), evidence_sha256=ev_sha,
        budget_settled=settled, warnings=warnings,
        payload_extra={"acceptance": acceptance.overall, "late": late})
    ledger.add_acceptance(attempt.attempt_id, acceptance, now=now)
    if journal is not None and journal_run and journal_token:
        effect = "applied" if outcome == "collected" else "unknown"
        try:
            rc, _ = journal.complete(journal_run, journal_token, effect,
                                     attempt.attempt_id)
            if rc != 0:
                warnings.append("CFB-W029")
        except CfbError:
            warnings.append("CFB-W029")
    return new_attempt, evidence


def _settle_with(budget_client: Any, config: Config, attempt: Attempt, *,
                 outcome: str, cost_micros: int | None) -> tuple[bool, list[str]]:
    warnings: list[str] = []
    rid = attempt.budget_reservation_id
    if budget_client is None or rid is None:
        return (not config.budget.enabled), warnings
    if outcome == "void":
        result = budget_client.void(rid)
    else:
        actual = cost_micros
        if actual is None:
            if config.budget.settle_estimate:
                actual = attempt.budget_est_micros
                warnings.append("CFB-W003")
            else:
                actual = 0
                warnings.append("CFB-W025")
        result = budget_client.settle(rid, actual)
    if result.ok:
        return True, warnings
    warnings.append("CFB-W005")
    return False, warnings


def _journal_complete(journal: JournalClient, attempt: Attempt, outcome: str,
                      warnings: list[str]) -> None:
    try:
        run = getattr(attempt, "journal_run", None)
        token = getattr(attempt, "journal_token", None)
        if not run or not token:
            return
        effect = "applied" if outcome == "collected" else "unknown"
        rc, _ = journal.complete(run, token, effect, attempt.attempt_id)
        if rc != 0 and "CFB-W029" not in warnings:
            warnings.append("CFB-W029")
    except CfbError:
        if "CFB-W029" not in warnings:
            warnings.append("CFB-W029")


def _repo_info(config: Config) -> RepoInfo:
    from .paths import resolve_repo, resolve_repo_head
    from .models import RepoInfo
    repo = config.repo_real()
    if repo is None:
        return RepoInfo(path=config.repo.path, real="", root_id="", head="",
                        dirty=None, head_source="none")
    head, source, dirty = resolve_repo_head(repo)
    from .paths import root_id as _rid
    return RepoInfo(path=config.repo.path, real=str(repo), root_id=_rid(repo),
                    head=head, dirty=dirty, head_source=source)


def collect_task_from_ledger(ledger: Ledger, attempt: Attempt) -> Task:
    return task_from_snapshot(ledger.task_snapshot(attempt.task_fp))
