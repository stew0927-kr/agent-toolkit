"""⓪~⑥ 실행 순서·단락 규칙·base 순환 비교(§6.2).

단락은 네 군데뿐이다:
  S1 입력(git) 실패 → ERROR로 끝
  S2 번들을 믿을 수 없음(C21 human) → exec-critic 호출만 생략(merge-gate는 돈다)
  S3 그래프가 낡음(C10 block) → 그 단위의 cycles·affected 생략, 테스트 후보는 전체
  S4 마감(fast) → 남은 단계 생략 + C90 warn
BLOCK을 만나도 멈추지 않는다 — 다른 도구의 결과가 시너지 증거이자 도그푸딩 지표다.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import bundle as bundle_mod
from . import gitutil, globs, procs, testrun, tools, translate
from .config import Config, check_hook_deadline, load_config
from .errors import DGError, ERROR, exit_for
from .judge import Check, Verdict, judge, judge_tool
from .report import build_payload, render_markdown, render_text, write_json, write_markdown
from .units import split_units

CODEGRAPH_EXCLUDE = ("**/.codegraph/**",)


@dataclass
class Timing:
    collect: float = 0.0
    py_codegraph: float = 0.0
    exec_critic: float = 0.0
    merge_gate: float = 0.0
    total: float = 0.0

    def to_dict(self) -> dict:
        return {
            "collect": int(self.collect * 1000),
            "py_codegraph": int(self.py_codegraph * 1000),
            "exec_critic": int(self.exec_critic * 1000),
            "merge_gate": int(self.merge_gate * 1000),
            "total": int(self.total * 1000),
        }


@dataclass
class Evidence:
    checks: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    units: list = field(default_factory=list)
    root_files: list = field(default_factory=list)
    new_cycles: list = field(default_factory=list)
    preexisting: int = 0
    uncovered: list = field(default_factory=list)
    merge_gate: dict = field(default_factory=dict)
    py_codegraph: dict = field(default_factory=dict)
    exec_critic: dict = field(default_factory=dict)
    bundle: dict | None = None
    lines: dict = field(default_factory=dict)
    skipped: list = field(default_factory=list)


def cache_root(cfg: Config) -> Path:
    value = os.environ.get("DG_CACHE") or cfg.ci.cache_dir
    if value:
        return Path(value)
    if os.name == "nt":  # pragma: no cover - Windows 전용
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "dev-gate" / "cache"
    return Path.home() / ".cache" / "dev-gate"


def _canon(cycle) -> tuple:
    if isinstance(cycle, dict):
        modules = cycle.get("modules") or []
    elif isinstance(cycle, (list, tuple)):
        modules = list(cycle)
    else:
        modules = [str(cycle)]
    names = sorted(str(m) for m in modules)
    if not names:
        return ()
    pivot = names.index(min(names))
    return tuple(names[pivot:] + names[:pivot])


def _cycle_list(payload) -> list:
    if not isinstance(payload, dict):
        return []
    cycles = payload.get("cycles")
    return cycles if isinstance(cycles, list) else []


def _truncated(payload) -> bool:
    return bool(isinstance(payload, dict) and payload.get("truncated"))


def _json_tail(result) -> dict | None:
    text = (result.stdout or "").strip()
    if not text:
        return None
    candidate = text
    if not candidate.startswith("{"):
        lines = [line for line in text.splitlines() if line.strip().startswith("{")]
        if not lines:
            return None
        candidate = lines[-1]
    try:
        value = json.loads(candidate)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class Runner:
    """하위 도구 호출 하나를 기록하며 실행한다."""

    def __init__(self, spec, *, cwd, deadline, call_timeout, verbose=False, log=None):
        self.spec = spec
        self.cwd = str(cwd)
        self.deadline = deadline
        self.call_timeout = call_timeout
        self.verbose = verbose
        self.log = log or sys.stderr
        self.calls: list = []

    def call(self, *args) -> procs.ProcResult:
        argv = self.spec.argv(*args)
        env = procs.child_env(tool=self.spec.name, pythonpath=list(self.spec.pythonpath))
        started = time.monotonic()
        result = procs.run(argv, cwd=self.cwd, env=env, timeout=self.call_timeout,
                           deadline=self.deadline)
        payload = _json_tail(result)
        code = translate._payload_code(payload)
        self.calls.append(
            {
                "tool": self.spec.name,
                "cmd": args[0] if args else "",
                "exit": result.returncode,
                "code": code,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "timed_out": result.timed_out,
            }
        )
        if self.verbose:
            self.log.write(
                "[dg] %s %s → %d%s\n"
                % (self.spec.name, " ".join(args), result.returncode,
                   " (timeout)" if result.timed_out else "")
            )
        result.extra["payload"] = payload
        return result


def _check_from(tool: str, call: str, result, *, detail: str = "") -> list:
    payload = result.extra.get("payload")
    if result.timed_out:
        return [Check(translate.check_for(tool, call), tool, "error", "DG-T002",
                      "%s %s 시간 초과" % (tool, call))]
    return translate.translate(tool, call, result.returncode, payload, detail=detail)


def _tool_missing(tool: str, check_id: str) -> Check:
    return Check(check_id, tool, "error", "DG-T001",
                 "tool not found (searched: env, option, sibling, PATH)")


def run_check(
    *,
    repo=".",
    mode="ci",
    base=None,
    bundle=None,
    attempt=None,
    exit_style=None,
    json_path=None,
    markdown_path=None,
    out_dir="dg-out",
    deadline_s=None,
    max_lines=None,
    pr_branch=None,
    pr_labels=None,
    tools_overrides=None,
    config_path=None,
    state_dir=None,
    verbose=False,
    stream=None,
):
    """변경 하나를 판정하고 리포트를 쓴다(CLI·라이브러리 공용)."""
    from . import __version__

    if mode not in ("full", "ci", "fast"):
        raise DGError("mode는 full/ci/fast: %r" % (mode,), code="DG-E104")
    style = exit_style or {"full": "plain", "ci": "ci", "fast": "hook"}[mode]
    out = stream if stream is not None else sys.stdout
    started = time.monotonic()
    timing = Timing()
    checks: list = []
    deadline = started + float(
        deadline_s if deadline_s is not None else (
            load_deadline(config_path, repo, mode)
        )
    )

    repo_path = Path(repo)
    try:
        cfg = load_config(config_path, repo_path)
        if mode == "fast":
            check_hook_deadline(cfg)
        root = Path(gitutil.toplevel(cfg.repo))
    except (DGError, gitutil.GitFailure) as exc:
        return _error_result(exc, mode=mode, style=style, repo=str(repo), out=out,
                             json_path=json_path, markdown_path=markdown_path)

    base_ref = base or cfg.base_ref
    head = None
    try:
        head = gitutil.head(root)
    except gitutil.GitFailure as exc:
        return _error_result(exc, mode=mode, style=style, repo=str(root), out=out,
                             json_path=json_path, markdown_path=markdown_path)
    try:
        mb = gitutil.merge_base(root, base_ref)
    except gitutil.GitFailure as exc:
        if mode != "fast":
            return _error_result(exc, mode=mode, style=style, repo=str(root), out=out,
                                 json_path=json_path, markdown_path=markdown_path)
        # fast(Stop 훅)는 작업 트리만 본다. base가 없어도(로컬 클론의 origin/main 미설정)
        # 결정적으로 막을 수 있는 검사는 그대로 한다 — 판정 권위는 CI다.
        mb = head

    evidence = Evidence()
    changes, source = _collect_changes(root, cfg, mode, mb, checks)
    timing.collect = time.monotonic() - started

    checks = [c for c in checks if c.id != "DG-C00"]
    if not changes:
        checks.append(Check("DG-C00", "dev-gate", "info", "EMPTY_DIFF",
                            "검사할 변경 없음 (base와 HEAD가 같다)", cap="warn"))

    if globs.any_match([c.path for c in changes], CODEGRAPH_EXCLUDE):
        checks.append(Check("DG-C41", "dev-gate", "block", "INDEX_COMMITTED",
                            "인덱스(.codegraph/)를 커밋했다 — .gitignore로 막아야 한다"))
    else:
        checks.append(Check("DG-C41", "dev-gate", "pass", None, "no index committed"))

    limit = int(max_lines if max_lines is not None else cfg.policy.max_lines)
    if mode == "fast":
        checks.append(Check("DG-C40", "dev-gate", "skip", None, "fast mode: review size skipped"))
        evidence.lines = {"counted": None, "limit": limit}
    else:
        size_check, size_counts = _review_size(root, cfg, mb, limit, mode)
        checks.append(size_check)
        size_counts["limit"] = limit
        evidence.lines = size_counts

    units, root_files = split_units(root, changes, exclude=cfg.changed.exclude)
    evidence.units = units
    evidence.root_files = root_files

    bundle_info = None
    bundle_checks: list = []
    try:
        bundle_info, bundle_checks = bundle_mod.discover(
            root, cfg, changes, bundle_arg=bundle, mb=mb, mode=mode
        )
    except DGError:
        raise
    checks.extend(bundle_checks)
    if bundle_info is not None:
        evidence.bundle = bundle_info.to_dict()

    distrust_bundle = any(c.id == "DG-C21" and c.status == "human" for c in bundle_checks)

    specs = tools.resolve_all(repo=root, overrides=tools_overrides or {}, cfg_tools=cfg.tools)

    expired = {"hit": False}

    def over() -> bool:
        """마감 확인(S4). 남은 단계를 생략하고 C90으로 남긴다."""
        if time.monotonic() >= deadline:
            expired["hit"] = True
            return True
        return False

    pcg_started = time.monotonic()
    stale: dict = {}
    affected: dict = {}
    if over():
        _skip_stage(checks, "py-codegraph")
    elif units and any(unit.has_python for unit in units):
        _run_codegraph(root, cfg, units, mode, specs, evidence, checks, stale, affected,
                       mb=mb, deadline=deadline, verbose=verbose, bundle_info=bundle_info)
    elif units:
        checks.append(Check("DG-C10", "py-codegraph", "skip", None,
                            "영향 범위 미산출(파이썬 변경 없음)"))
        for unit in units:
            if unit.nonpy:
                stale[unit.tool] = True
    else:
        checks.append(Check("DG-C10", "py-codegraph", "skip", None,
                            "도구 단위 변경 없음 — py-codegraph 생략"))
    timing.py_codegraph = time.monotonic() - pcg_started

    ec_started = time.monotonic()
    if over():
        _skip_stage(checks, "exec-critic")
    else:
        _run_exec_critic(root, cfg, bundle_info, mode, specs, evidence, checks,
                         distrust=distrust_bundle, attempt=attempt, deadline=deadline,
                         state_dir=state_dir, verbose=verbose)
    timing.exec_critic = time.monotonic() - ec_started

    mg_started = time.monotonic()
    if over():
        _skip_stage(checks, "merge-gate")
    else:
        _run_merge_gate(root, cfg, units, mode, specs, evidence, checks,
                        bundle_info=bundle_info, affected=affected, stale=stale,
                        mb=mb, out_dir=out_dir, deadline=deadline, verbose=verbose,
                        extra_paths=[c.path for c in changes])
    timing.merge_gate = time.monotonic() - mg_started

    _check_divergence(mode, evidence, checks)

    if (expired["hit"] or time.monotonic() >= deadline) and not any(
            c.id == "DG-C90" for c in checks):
        checks.append(Check("DG-C90", "dev-gate", "warn", "DEADLINE",
                            "마감 초과 — 남은 단계를 생략했다", cap="warn"))

    verdict = _final_judge(checks, style)
    timing.total = time.monotonic() - started

    payload = build_payload(
        schema="dev-gate.check/1",
        verdict=verdict,
        mode=mode,
        repo=str(root),
        base={"ref": base_ref, "merge_base": mb},
        head=head,
        changes=changes,
        source=source,
        evidence=evidence,
        checks=checks,
        cfg=cfg,
        lines={"limit": limit},
        agent_pr=_is_agent_pr(cfg, pr_branch, pr_labels),
        timings=timing.to_dict(),
        version=__version__,
    )

    text = render_text(payload, checks, style=style)
    out.write(text)
    out.flush()
    if markdown_path:
        write_markdown(markdown_path, render_markdown(payload, checks))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(render_markdown(payload, checks) + "\n")
        except OSError:
            pass
    if json_path:
        write_json(json_path, payload)

    from . import CheckResult

    return CheckResult(verdict.verdict, verdict.exit, payload)


def load_deadline(config_path, repo, mode) -> float:
    try:
        cfg = load_config(config_path, Path(repo))
    except DGError:
        return 1800.0
    return float(cfg.hook.deadline_s if mode == "fast" else cfg.timeouts.full_total_s)


def _error_result(exc, *, mode, style, repo, out, json_path=None, markdown_path=None) -> "object":
    from . import CheckResult

    code = getattr(exc, "code", "DG-E000")
    message = getattr(exc, "message", str(exc))
    if style == "hook":
        sys.stderr.write("dev-gate: ERROR [%s] %s\n" % (code, message))
    verdict = Verdict(
        verdict=ERROR,
        exit=exit_for(ERROR, style),
        caught_by=[],
        capped_by=[],
        reasons=["%s: %s" % (code, message)],
    )
    payload = {
        "schema": "dev-gate.check/1",
        "verdict": ERROR,
        "exit": verdict.exit,
        "mode": mode,
        "repo": str(repo),
        "error": {"code": code, "detail": message},
        "checks": [{"id": "DG-T000", "tool": "dev-gate", "status": "error", "code": code,
                    "detail": message, "cap": None}],
        "caught_by": [],
    }
    if style == "hook":
        out.write("dev-gate fast — not a merge verdict\n")
        out.write("dev-gate: verdict=ERROR exit=0 [%s] %s\n" % (code, message))
    else:
        out.write("dev-gate ERROR  mode=%s\n" % mode)
        out.write("  error  DG-T000 dev-gate  %s %s\n" % (code, message))
        out.write("dev-gate: verdict=ERROR exit=%d caught_by=-\n" % verdict.exit)
    out.flush()
    if json_path:
        write_json(json_path, payload)
    if markdown_path:
        write_markdown(markdown_path, "# dev-gate\n\n- verdict: ERROR\n- %s: %s\n" % (code, message))
    return CheckResult(ERROR, verdict.exit, payload)


def _collect_changes(root, cfg, mode, mb, checks) -> tuple:
    source = cfg.changed.source or ("worktree" if mode == "fast" else "range")
    try:
        if source == "worktree":
            changes = gitutil.worktree_changes(root)
            label = "worktree"
        elif source == "staged":
            changes = gitutil.changed(root, "--cached")
            label = "staged"
        else:
            changes = gitutil.changed(root, "%s...HEAD" % mb)
            label = "range"
    except gitutil.GitFailure as exc:
        raise DGError(exc.message, code=exc.code)
    if source == "range":
        checks.append(Check("DG-C00", "dev-gate", "pass", None,
                            "%d files changed (%s...HEAD)" % (len(changes), mb[:12])))
    else:
        checks.append(Check("DG-C00", "dev-gate", "pass", None,
                            "%d files changed (%s)" % (len(changes), label)))
    return changes, label


def _review_size(root, cfg, mb, limit, mode):
    """리뷰 용량(추가+삭제). 픽스처·lock은 `size_exclude`로 뺀다(§14 Q7)."""
    try:
        stats = gitutil.numstat(root, "%s...HEAD" % mb)
    except gitutil.GitFailure:
        return Check("DG-C40", "dev-gate", "error", "DG-T011", "numstat 실패"), {
            "added": None, "deleted": None, "counted": None}
    exclude = list(cfg.policy.size_exclude) + list(cfg.merge_gate_fixture_paths())
    added_total = 0
    deleted_total = 0
    counted = 0
    for path, (added, deleted) in stats.items():
        added_total += added
        deleted_total += deleted
        normalized = globs.normalize(path)
        if exclude and globs.match_any(normalized, exclude, casefold=(os.name == "nt")):
            continue
        counted += added + deleted
    counts = {"added": added_total, "deleted": deleted_total, "counted": counted}
    if counted > limit:
        return Check("DG-C40", "dev-gate", "warn", "REVIEW_SIZE",
                     "리뷰 용량 %d줄 > %d줄" % (counted, limit)), counts
    return Check("DG-C40", "dev-gate", "pass", None,
                 "review size %d/%d" % (counted, limit)), counts


def _codes(db_root: Path, db: Path | None = None) -> list:
    args = ["--root", str(db_root)]
    if db is not None:
        args += ["--db", str(db)]
    return args


def _run_codegraph(root, cfg, units, mode, specs, evidence, checks, stale, affected,
                   *, mb, deadline, verbose, bundle_info=None) -> None:
    spec = specs.get("py-codegraph")
    if spec is None:
        checks.append(_tool_missing("py-codegraph", "DG-C10"))
        for unit in units:
            if unit.py_files:
                stale[unit.tool] = True
        return
    runner = Runner(spec, cwd=root, deadline=deadline, call_timeout=cfg.timeouts.tool_call_s,
                    verbose=verbose)
    base_root = None
    created_worktree = False
    base_unavailable = False
    head_cycles_map: dict = {}
    base_cycles_map: dict = {}
    try:
        for unit in units:
            if not unit.py_files:
                continue
            unit_dir = unit.root
            result = runner.call("update", "--root", str(unit_dir), "--json")
            if result.returncode == 4:
                runner.call("init", "--root", str(unit_dir), "--force", "--json")
                result = runner.call("update", "--root", str(unit_dir), "--json")
            checks.extend(_check_from("py-codegraph", "update", result))
            if result.returncode != 0:
                stale[unit.tool] = True
                continue
            status = runner.call("status", "--root", str(unit_dir), "--strict", "--json")
            payload = status.extra.get("payload") or {}
            if status.returncode in (0, 1):
                state, detail = translate.classify_status(payload.get("problems"))
                checks.append(Check("DG-C10", "py-codegraph", state,
                                    "S_INDEX_PROBLEM" if state == "block" else None, detail))
                if state == "block":
                    stale[unit.tool] = True
            else:
                checks.extend(_check_from("py-codegraph", "status", status))
                stale[unit.tool] = True
                if status.returncode == 2:
                    continue
            if stale.get(unit.tool):
                checks.append(Check("DG-C11", "py-codegraph", "skip", None,
                                    "index stale — cycles skipped (%s)" % unit.tool))
                checks.append(Check("DG-C14", "py-codegraph", "skip", None,
                                    "index stale — affected skipped (%s)" % unit.tool))
                continue

            head = runner.call("cycles", "--root", str(unit_dir), "--json",
                               "--max-report", str(cfg.policy.cycle_max_report))
            head_payload = head.extra.get("payload")
            if head.returncode not in (0, 1) or head_payload is None:
                checks.extend(_check_from("py-codegraph", "cycles", head))
                continue
            head_cycles = _cycle_list(head_payload)

            base_payload = None
            if mode != "fast" and not base_unavailable:
                if base_root is None:
                    base_root, created_worktree = _base_worktree(root, mb)
                    if base_root is None:
                        # base 체크아웃을 만들 수 없으면 비교를 포기한다(캐시가 없을 때와 같다).
                        base_unavailable = True
                        checks.append(Check("DG-C12", "py-codegraph", "warn",
                                            "CYCLE_COMPARE_INCOMPLETE",
                                            "base 체크아웃 실패 — 순환 비교 불가", cap="warn"))
                if base_root is not None:
                    base_payload = _base_cycles(runner, cfg, unit, base_root, mb, head_payload,
                                                verbose=verbose)
            else:
                checks.append(Check("DG-C11", "py-codegraph", "skip", None,
                                    "fast mode: base cycle comparison skipped"))

            _judge_cycles(checks, cfg, unit, head_cycles, base_payload,
                          head_truncated=_truncated(head_payload),
                          base_truncated=_truncated(base_payload) if base_payload else False,
                          fast=(mode == "fast"), evidence=evidence)

            if mode == "fast":
                checks.append(Check("DG-C14", "py-codegraph", "skip", None,
                                    "fast mode: affected 생략"))
                continue
            affected_result = runner.call(
                "affected", *[unit_relative(unit, path) for path in unit.py_files],
                "--root", str(unit_dir), "--strict", "--json", "--tests-only"
            )
            payload = affected_result.extra.get("payload") or {}
            tests = _test_ids(payload)
            if affected_result.returncode == 0:
                checks.append(Check("DG-C14", "py-codegraph", "pass", None,
                                    "affected %d tests" % len(tests)))
            elif affected_result.returncode == 1:
                checks.append(Check("DG-C14", "py-codegraph", "warn", "W_RESOLVE_DEGRADED",
                                    "impact set degraded/truncated — 결과는 그대로 쓴다", cap="warn"))
            else:
                checks.extend(_check_from("py-codegraph", "affected", affected_result))
            affected[unit.tool] = tests

        _uncovered(checks, evidence, units, affected,
                   bundle_paths=(list(bundle_info.test_ids) + list(bundle_info.p2p)) if bundle_info else None)
        evidence.py_codegraph = {"units": [u.to_dict() for u in units]}
    finally:
        if created_worktree and base_root is not None:
            gitutil.git(root, "worktree", "remove", "--force", str(base_root))
            gitutil.git(root, "worktree", "prune")


def _skip_stage(checks, tool: str) -> None:
    """마감으로 생략한 단계를 skip 체크로 남긴다(조용한 생략 금지)."""
    ids = {
        "py-codegraph": ("DG-C10", "DG-C11", "DG-C14"),
        "exec-critic": ("DG-C22", "DG-C23", "DG-C24"),
        "merge-gate": ("DG-C30",),
    }[tool]
    for check_id in ids:
        checks.append(Check(check_id, tool, "skip", None, "마감 초과 — 생략"))


def _test_ids(payload) -> list:
    """`affected --json`의 tests[]는 파일 경로다 → 점 표기 모듈 이름으로 옮긴다."""
    values = []
    for item in payload.get("tests") or []:
        value = item.get("file") if isinstance(item, dict) else item
        if not value:
            continue
        text = str(value).replace("\\", "/")
        if text.endswith(".py"):
            text = text[:-3].replace("/", ".")
        values.append(text)
    return sorted(dict.fromkeys(values))


def unit_relative(unit, path: str) -> str:
    prefix = unit.tool + "/"
    return path[len(prefix):] if path.startswith(prefix) else path


def _base_worktree(root, mb) -> tuple:
    base = Path(tempfile.mkdtemp(prefix="dg-base-"))
    target = base / ("base-%s-%d" % (mb[:12], os.getpid()))
    result = gitutil.git(root, "worktree", "add", "--detach", str(target), mb)
    if result.returncode != 0:
        return None, False
    return target, True


def _base_cycles(runner, cfg, unit, base_root, mb, head_payload, *, verbose=False):
    version = str((head_payload or {}).get("engine_version") or "v1")
    safe_version = "".join(ch for ch in version if ch.isalnum() or ch in ".-_")[:32] or "v1"
    cache_dir = cache_root(cfg) / "codegraph" / unit.tool / ("%s-%s" % (mb[:12], safe_version))
    cache_file = cache_dir / "cycles.json"
    if cache_file.is_file():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    base_unit = Path(base_root) / unit.tool
    if not base_unit.is_dir():
        return None
    db = cache_dir / "graph.db"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    init = runner.call("init", "--root", str(base_unit), "--db", str(db), "--json")
    if init.returncode != 0:
        return None
    cycles = runner.call("cycles", "--root", str(base_unit), "--db", str(db), "--json",
                         "--max-report", str(cfg.policy.cycle_max_report))
    payload = cycles.extra.get("payload")
    if cycles.returncode not in (0, 1) or payload is None:
        return None
    temp = cache_file.with_suffix(".tmp%d" % os.getpid())
    try:
        temp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temp, cache_file)
    except OSError:
        pass
    return payload


def _judge_cycles(checks, cfg, unit, head_cycles, base_payload, *, head_truncated,
                  base_truncated, fast, evidence) -> None:
    head_set = {_canon(cycle) for cycle in head_cycles}
    if base_payload is not None:
        base_set = {_canon(cycle) for cycle in _cycle_list(base_payload)}
        new = sorted(head_set - base_set)
        preexisting = head_set & base_set
    else:
        new, preexisting = [], set()
    if new:
        sample = new[0]
        checks.append(Check("DG-C11", "py-codegraph", "block", "NEW_CYCLE",
                            "새 순환 %d개 (%s): %s" % (len(new), unit.tool, " → ".join(sample[:6]))))
        evidence.new_cycles.append({"tool": unit.tool, "modules": list(sample)})
    elif fast and base_payload is None and head_cycles:
        checks.append(Check("DG-C11", "py-codegraph", "info", "CYCLES_INFO",
                            "fast 모드: base 비교 생략, 순환 %d개는 CI가 판정" % len(head_cycles)))
        evidence.preexisting += len(head_cycles)
    elif head_cycles:
        state = "warn" if cfg.policy.cycles_preexisting == "warn" else "info"
        checks.append(Check("DG-C13", "py-codegraph", state, "PREEXISTING_CYCLE",
                            "기존 순환 %d개 (base에도 있음)" % len(preexisting)))
        evidence.preexisting += len(preexisting)
    else:
        checks.append(Check("DG-C11", "py-codegraph", "pass", None, "new cycles 0 (%s)" % unit.tool))

    if head_truncated or base_truncated:
        checks.append(Check("DG-C12", "py-codegraph", "warn", "CYCLE_COMPARE_INCOMPLETE",
                            "순환 보고가 잘렸다 — 비교 불완전", cap="warn"))


def _uncovered(checks, evidence, units, affected, bundle_paths=None) -> None:
    # 번들의 테스트 ID는 `tests.test_x.Class.test_y` 꼴이고 affected는 모듈 이름이다.
    # 모듈 단위로 비교한다(한 모듈의 테스트 하나라도 동결됐으면 그 모듈은 덮인 것으로 본다).
    covered = set()
    for name in bundle_paths or ():
        covered.add(name)
        covered.add(testrun.module_of(name))
    uncovered = []
    for unit in units:
        for name in affected.get(unit.tool, ()):
            if name in covered:
                continue
            uncovered.append(name)
    if uncovered and bundle_paths:
        evidence.uncovered = sorted(set(uncovered))
        checks.append(Check("DG-C15", "py-codegraph", "warn", "UNCOVERED_TESTS",
                            "affected지만 동결·p2p에 없음: %s" % ", ".join(sorted(set(uncovered))[:6])))
    else:
        checks.append(Check("DG-C15", "py-codegraph", "pass", None, "affected tests all covered"))


def _run_exec_critic(root, cfg, info, mode, specs, evidence, checks, *, distrust,
                     attempt, deadline, state_dir, verbose) -> None:
    if info is None:
        checks.append(Check("DG-C22", "exec-critic", "skip", None, "번들 없음 — qualify 생략"))
        checks.append(Check("DG-C23", "exec-critic", "skip", None, "번들 없음 — audit 생략"))
        checks.append(Check("DG-C24", "exec-critic", "skip", None, "번들 없음 — verify 생략"))
        return
    if distrust:
        checks.append(Check("DG-C22", "exec-critic", "skip", None, "동결 커밋 규칙 위반 — 호출 생략(S2)"))
        checks.append(Check("DG-C23", "exec-critic", "skip", None, "동결 커밋 규칙 위반 — 호출 생략(S2)"))
        checks.append(Check("DG-C24", "exec-critic", "skip", None, "동결 커밋 규칙 위반 — 호출 생략(S2)"))
        return
    spec = specs.get("exec-critic")
    if spec is None:
        checks.append(_tool_missing("exec-critic", "DG-C22"))
        return
    runner = Runner(spec, cwd=root, deadline=deadline, call_timeout=cfg.timeouts.tool_call_s,
                    verbose=verbose)
    chosen = attempt or info.attempt
    if chosen and chosen != info.attempt:
        info = bundle_mod.BundleInfo(
            issue=info.issue, attempt=chosen, path=info.path, frozen_copy=info.frozen_copy,
            base_commit=info.base_commit, test_ids=info.test_ids, p2p=info.p2p,
            frozen_paths=info.frozen_paths, target_paths=info.target_paths,
            paths=info.paths, from_changes=info.from_changes, rule_ok=info.rule_ok,
            freeze_commit=info.freeze_commit,
        )
    resolved_state = state_dir or cfg.bundle.state_dir or None
    runner_temp = os.environ.get("RUNNER_TEMP")
    if resolved_state is None and runner_temp:
        resolved_state = str(Path(runner_temp) / "ec-state")
    calls: list = []
    try:
        if mode == "full":
            status = runner.call("status", "--repo", ".", "--json", "-")
            payload = status.extra.get("payload") or {}
            rounds = payload.get("rounds")
            max_rounds = payload.get("max_rounds")
            remaining = None
            if isinstance(rounds, int) and isinstance(max_rounds, int):
                remaining = max_rounds - rounds
            calls += runner.calls
            if status.returncode == 2 and translate._payload_code(payload) == "E_NOT_FROZEN":
                checks.append(Check("DG-C24", "exec-critic", "skip", None, "동결 미러 없음 — verify 생략"))
            elif remaining is not None and remaining <= cfg.bundle.max_rounds_guard:
                checks.append(Check("DG-C24", "exec-critic", "human", "ROUNDS_GUARD",
                                    "남은 라운드 %d ≤ guard %d — verify를 부르지 않는다"
                                    % (remaining, cfg.bundle.max_rounds_guard)))
            else:
                args = bundle_mod.ec_args("verify", info, state_dir=resolved_state)
                verify = runner.call(*args)
                calls.append(runner.calls[-1])
                checks.extend(_check_from("exec-critic", "verify", verify))
                evidence.exec_critic["verify"] = {
                    "exit": verify.returncode,
                    "code": translate._payload_code(verify.extra.get("payload")),
                    "payload": verify.extra.get("payload"),
                }
        elif mode == "ci":
            if info.path:
                # qualify는 번들 파일만 있으면 된다(미러는 audit용).
                qualify = runner.call(*bundle_mod.ec_args("qualify", info,
                                                          state_dir=resolved_state))
                calls.append(runner.calls[-1])
                checks.extend(_check_from("exec-critic", "qualify", qualify))
            else:
                checks.append(Check("DG-C22", "exec-critic", "skip", None,
                                    "번들 파일 없음(미러만) — qualify 생략"))
            checks.append(Check("DG-C22", "exec-critic", "skip", None,
                                "fast mode: qualify 생략(라운드·시간)"))
            _audit_stage(runner, checks, evidence, calls, info, resolved_state, root)
        else:
            # fast: 미러가 있으면 audit만(라운드 미소모)
            checks.append(Check("DG-C22", "exec-critic", "skip", None,
                                "fast mode: qualify 생략"))
            _audit_stage(runner, checks, evidence, calls, info, resolved_state, root)
    finally:
        evidence.exec_critic["calls"] = calls


def _audit_stage(runner, checks, evidence, calls, info, resolved_state, root) -> None:
    """audit은 라운드를 쓰지 않는다 — fast에서도 부를 수 있는 유일한 exec-critic 명령."""
    mirror_check = bundle_mod.restore_mirror(root, info)
    if mirror_check is not None:
        checks.append(mirror_check)
        checks.append(Check("DG-C23", "exec-critic", "skip", None,
                            "동결 사본 없음 — audit 생략(S2)"))
        return
    audit = runner.call(*bundle_mod.ec_args("audit", info, state_dir=resolved_state))
    calls.append(runner.calls[-1])
    checks.extend(_check_from("exec-critic", "audit", audit))
    evidence.exec_critic["audit"] = {
        "exit": audit.returncode,
        "code": translate._payload_code(audit.extra.get("payload")),
    }


def _run_merge_gate(root, cfg, units, mode, specs, evidence, checks, *, bundle_info,
                    affected, stale, mb, out_dir, deadline, verbose, extra_paths) -> None:
    spec = specs.get("merge-gate")
    if spec is None:
        checks.append(_tool_missing("merge-gate", "DG-C30"))
        return
    out = Path(out_dir)
    if not out.is_absolute():
        out = root / out
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    json_out = out / "merge-gate.json"
    md_out = out / "merge-gate.md"
    runner = Runner(spec, cwd=root, deadline=deadline, call_timeout=max(
        cfg.timeouts.tool_call_s, 900) if mode != "fast" else cfg.timeouts.tool_call_s,
        verbose=verbose)
    base_args = ["check", "--repo", ".", "--config", cfg.merge_gate.config,
                 "--done-file", cfg.merge_gate.done_file,
                 "--json", str(json_out), "--markdown", str(md_out), "--quiet"]
    if mode == "fast":
        paths = [p for p in extra_paths if (Path(root) / p).exists()]
        if not paths:
            checks.append(Check("DG-C30", "merge-gate", "skip", None, "변경 파일 없음 — diff 가드 생략"))
            return
        result = runner.call("check", "--repo", ".", "--paths", *paths,
                             "--config", cfg.merge_gate.config,
                             "--done-file", cfg.merge_gate.done_file,
                             "--json", str(json_out), "--quiet")
    else:
        plan = testrun.build_plan(units, bundle=bundle_info, affected=affected, stale=stale,
                                  nonpy_all=cfg.units.nonpy_change_tests == "all")
        command = testrun.plan_command(plan, python="python")
        args = list(base_args) + ["--range", "%s..HEAD" % mb]
        if command:
            args += ["--test-command", command]
        evidence.merge_gate["plan"] = [
            {"tool": tool, "tests": tests} for tool, tests in plan
        ]
        evidence.merge_gate["test_command"] = command
        result = runner.call(*args)
    payload = _read_json(json_out)
    checks.extend(_check_from("merge-gate", "check", result))

    if payload is None:
        if result.returncode in (0, 10, 20):
            checks.append(Check("DG-C30", "merge-gate", "error", "DG-XJSON",
                                "merge-gate JSON 리포트를 읽을 수 없다(J4)"))
    else:
        checks.append(_trust_check(payload, result.returncode))
        evidence.merge_gate.update(
            {
                "exit": result.returncode,
                "verdict": payload.get("verdict"),
                "merge_ready": payload.get("merge_ready"),
                "trustworthy": payload.get("trustworthy"),
                "report": str(json_out),
                "findings": [f.get("code") for f in payload.get("findings") or []
                             if isinstance(f, dict)][:10],
            }
        )


def _trust_check(payload, exit_code) -> Check:
    trustworthy = bool(payload.get("trustworthy"))
    merge_ready = bool(payload.get("merge_ready"))
    reasons = payload.get("reasons") or []
    if not trustworthy:
        return Check("DG-C31", "merge-gate", "warn", "NOT_TRUSTWORTHY",
                     "trustworthy=false (merge_ready=%s): %s"
                     % (str(merge_ready).lower(), "; ".join(str(r) for r in reasons[:3])),
                     cap="warn")
    if not merge_ready:
        return Check("DG-C31", "merge-gate", "warn", "NOT_MERGE_READY",
                     "merge_ready=false: %s" % "; ".join(str(r) for r in reasons[:3]), cap="warn")
    return Check("DG-C31", "merge-gate", "pass", None, "merge_ready=true trustworthy=true")


def _read_json(path: Path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _check_divergence(mode, evidence, checks) -> None:
    if mode != "full":
        return
    verify = evidence.exec_critic.get("verify")
    mg = evidence.merge_gate
    if not verify or not mg:
        return
    if verify.get("exit") != 0:
        return
    findings = mg.get("findings") or []
    if any(code in ("TESTS_FAILED", "TESTS_NOT_RUN") for code in findings):
        checks.append(Check("DG-C33", "dev-gate", "block", "RESULT_DIVERGENCE",
                            "exec-critic verify는 PASS인데 merge-gate 격리 테스트는 실패/미실행"
                            " — 두 실행의 env·명령 차이를 explain으로 확인"))


def _is_agent_pr(cfg, branch, labels) -> bool:
    if branch:
        for prefix in cfg.policy.agent_branch_prefixes:
            if branch.startswith(prefix):
                return True
    if labels:
        tokens = [token.strip() for token in str(labels).split(",") if token.strip()]
        for label in cfg.policy.agent_labels:
            if label in tokens:
                return True
    return False


def _final_judge(checks, style) -> Verdict:
    verdict = judge(checks, exit_style=style)
    standalone = {
        "merge_gate": judge_tool(checks, "merge-gate", exit_style="plain").verdict,
        "exec_critic": judge_tool(checks, "exec-critic", exit_style="plain").verdict,
    }
    verdict.standalone = standalone
    return verdict
