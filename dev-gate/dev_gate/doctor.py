"""환경·설정·도구 배선 점검(D01~D12, §6.7).

종료: 0 OK · 10 WARN · 20 FAIL · 2 사용법.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import __version__, globs, procs, tools
from .config import agent_hooks_check_timeout, load_config
from .errors import DGError

FAIL = "FAIL"
WARN = "WARN"
OK = "PASS"
SKIP = "SKIP"

MIN_GIT = (2, 30)


def _row(check_id, name, status, detail) -> dict:
    return {"id": check_id, "name": name, "status": status, "detail": detail}


def _git_version() -> tuple | None:
    result = procs.run(["git", "--version"], timeout=10)
    if result.returncode != 0:
        return None
    text = result.stdout.strip().split()
    for token in text:
        if token[:1].isdigit():
            parts = token.split(".")
            try:
                return tuple(int(p) for p in parts[:3])
            except ValueError:
                return None
    return None


def run_doctor(*, repo=".", as_json=False, strict=False, config_path=None,
               tools_overrides=None, verbose=False) -> int:
    checks: list = []
    repo_path = Path(repo)

    version = sys.version_info
    checks.append(_row("D01", "python/git", OK if version >= (3, 10) else FAIL,
                       "python %d.%d.%d" % version[:3]))

    git_version = _git_version()
    if git_version is None:
        checks.append(_row("D01", "git", FAIL, "git을 실행할 수 없다"))
    elif git_version < MIN_GIT:
        checks.append(_row("D01", "git", FAIL, "git %s < 2.30 (worktree add --detach)"
                           % ".".join(str(p) for p in git_version)))
    else:
        checks.append(_row("D01", "git", OK, "git " + ".".join(str(p) for p in git_version)))

    cfg = None
    try:
        cfg = load_config(config_path, repo_path)
        checks.append(_row("D02", "config", OK,
                           "loaded %s" % (cfg.path or "(defaults)")))
    except DGError as exc:
        checks.append(_row("D02", "config", FAIL, "%s: %s" % (exc.code, exc.message)))

    resolved = tools.resolve_all(repo=repo_path, overrides=tools_overrides or {},
                                 cfg_tools=(cfg.tools if cfg else {}))
    for check_id, name in (("D03", "py-codegraph"), ("D04", "exec-critic"), ("D05", "merge-gate")):
        spec = resolved.get(name)
        if spec is None:
            checks.append(_row(check_id, name, FAIL,
                               "찾을 수 없다 (env/option/sibling/PATH)"))
            continue
        value = tools.version_of(spec)
        if value is None:
            checks.append(_row(check_id, name, WARN, "발견(%s) · 버전 응답 없음" % spec.origin))
        else:
            checks.append(_row(check_id, name, OK, "%s · %s" % (value, spec.origin)))

    hooks_spec = resolved.get("agent-hooks")
    hooked = (repo_path / ".claude" / "agent-hooks.json").is_file()
    if hooks_spec is None:
        checks.append(_row("D06", "agent-hooks", SKIP if not hooked else FAIL,
                           "훅 설정 없음" if not hooked else "훅 설정이 있는데 도구를 못 찾음"))
    else:
        checks.append(_row("D06", "agent-hooks", OK, resolved["agent-hooks"].origin))

    merge_spec = resolved.get("merge-gate")
    if cfg is None or merge_spec is None:
        checks.append(_row("D07", "merge-gate config", SKIP, "선행 검사 실패"))
    else:
        candidate = repo_path / "dev-gate" / "README.md"
        if not candidate.is_file():
            candidate = repo_path / "README.md"
        rel = str(candidate.relative_to(repo_path)) if candidate.is_file() else "README.md"
        config_arg = Path(cfg.merge_gate.config)
        if not config_arg.is_absolute():
            # cwd가 저장소 루트가 아닐 수 있으므로 절대 경로로 넘긴다.
            config_arg = (repo_path.resolve() / config_arg)
        result = procs.run(
            merge_spec.argv("check", "--repo", str(repo_path.resolve()), "--paths", rel,
                            "--config", str(config_arg), "--quiet"),
            cwd=str(repo_path.resolve()),
            env=procs.child_env(tool="merge-gate", pythonpath=list(merge_spec.pythonpath)),
            timeout=120,
        )
        if result.returncode == 2:
            checks.append(_row("D07", "merge-gate config", FAIL,
                               "설정 오류(exit 2): %s" % (result.stderr.strip()[:200] or result.stdout.strip()[:200])))
        elif result.returncode in (0, 10, 20):
            checks.append(_row("D07", "merge-gate config", OK, "설정 유효(exit %d)" % result.returncode))
        else:
            checks.append(_row("D07", "merge-gate config", WARN, "예상 밖 종료 %d" % result.returncode))

    try:
        gitignore = (repo_path / ".gitignore").read_text(encoding="utf-8")
    except OSError:
        gitignore = ""
    missing = [name for name in (".codegraph", ".exec-critic") if name not in gitignore]
    checks.append(_row("D08", ".gitignore", OK if not missing else WARN,
                       "인덱스·미러 무시" if not missing else "없음: " + ", ".join(missing)))

    pcg = resolved.get("py-codegraph")
    if pcg is None:
        checks.append(_row("D09", "index status", SKIP, "py-codegraph 없음"))
    else:
        statuses = []
        worst = OK
        candidates = sorted(
            p for p in repo_path.iterdir() if p.is_dir() and (p / "tests").is_dir()
        )
        for folder in candidates:
            result = procs.run(pcg.argv("status", "--root", str(folder.resolve()), "--json"),
                               cwd=str(repo_path.resolve()),
                               env=procs.child_env(tool="py-codegraph", pythonpath=list(pcg.pythonpath)),
                               timeout=60)
            if result.returncode == 4:
                statuses.append("%s: no index" % folder.name)
                worst = WARN if worst == OK else worst
            elif result.returncode in (0, 1):
                statuses.append("%s: ok" % folder.name)
            else:
                statuses.append("%s: exit %d" % (folder.name, result.returncode))
                worst = WARN if worst == OK else worst
        if not statuses:
            statuses = ["도구 폴더 없음"]
        checks.append(_row("D09", "index status", worst, "; ".join(statuses[:6])))

    if cfg is None:
        checks.append(_row("D10", "hook deadline", SKIP, "설정 로드 실패"))
    else:
        limit = agent_hooks_check_timeout(repo_path)
        if cfg.hook.deadline_s + 10 > limit:
            checks.append(_row("D10", "hook deadline", FAIL,
                               "deadline_s %d + 10 > 훅 체크 타임아웃 %d"
                               % (cfg.hook.deadline_s, limit)))
        else:
            checks.append(_row("D10", "hook deadline", OK,
                               "deadline_s %d ≤ 훅 타임아웃 %d - 10" % (cfg.hook.deadline_s, limit)))

    if hooks_spec is None:
        checks.append(_row("D11", "agent-hooks doctor", SKIP, "agent-hooks 없음"))
    elif not hooked:
        checks.append(_row("D11", "agent-hooks doctor", SKIP, "이 저장소에 훅이 설치되지 않았다"))
    else:
        result = procs.run(hooks_spec.argv("doctor", str(repo_path)), cwd=str(repo_path),
                           env=procs.child_env(tool="agent-hooks", pythonpath=list(hooks_spec.pythonpath)),
                           timeout=120)
        if result.returncode == 0:
            checks.append(_row("D11", "agent-hooks doctor", OK, "OK"))
        elif result.returncode == 10:
            checks.append(_row("D11", "agent-hooks doctor", WARN, result.stdout.strip()[:200]))
        else:
            checks.append(_row("D11", "agent-hooks doctor", FAIL,
                               "exit %d: %s" % (result.returncode, (result.stdout or result.stderr).strip()[:200])))

    bundle_dir = repo_path / "bundles"
    unpaired = []
    if bundle_dir.is_dir():
        for path in sorted(bundle_dir.glob("*.json")):
            if path.name.endswith(".frozen.json"):
                continue
            pair = bundle_dir / (path.name[: -len(".json")] + ".frozen.json")
            if not pair.is_file():
                unpaired.append(path.name)
    checks.append(_row("D12", "bundle copies", OK if not unpaired else WARN,
                       "짝 없음: " + ", ".join(unpaired) if unpaired else "모든 번들에 동결 사본이 있다"))

    failed = [c for c in checks if c["status"] == FAIL]
    warned = [c for c in checks if c["status"] == WARN]
    exit_code = 20 if failed else (10 if warned else 0)
    if strict and warned and not failed:
        exit_code = 20

    if as_json:
        payload = {"schema": "dev-gate.doctor/1", "version": __version__,
                   "status": "FAIL" if failed else ("WARN" if warned else "OK"),
                   "checks": checks}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write("dev-gate doctor %s\n" % ("FAIL" if failed else ("WARN" if warned else "OK")))
        for check in checks:
            sys.stdout.write("  %-4s %-4s %-22s %s\n"
                             % (check["status"], check["id"], check["name"], check["detail"]))
    return exit_code
