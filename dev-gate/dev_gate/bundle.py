"""번들 탐색·동결 커밋 규칙·미러 복원·exec-critic 인자(§6.4).

exec-critic의 상태·미러·토큰 위치 규칙이 CI와 로컬에서 다르다:
- `.exec-critic/`는 gitignore라 체크아웃에 없다 → 번들의 동결 사본을 미러 자리로 복사
- 원장·앵커는 작업 트리 밖 상태 디렉터리에만 둔다
- 토큰은 `freeze`에만 필요하고 dev-gate는 읽지도 넘기지도 않는다
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import gitutil, globs
from .errors import DGError
from .judge import Check

MIRROR_DIR = ".exec-critic"
MIRROR_NAME = "FROZEN_BUNDLE.json"


@dataclass(frozen=True)
class BundleInfo:
    issue: str
    attempt: str | None
    path: str | None
    frozen_copy: str | None
    base_commit: str | None
    test_ids: tuple = ()
    p2p: tuple = ()
    frozen_paths: tuple = ()
    target_paths: tuple = ()
    paths: tuple = ()
    from_changes: bool = False
    rule_ok: bool = True
    freeze_commit: str | None = None

    def to_dict(self) -> dict:
        return {
            "issue": self.issue,
            "attempt": self.attempt,
            "path": self.path,
            "frozen_copy": self.frozen_copy,
            "freeze_commit": self.freeze_commit,
            "rule_ok": self.rule_ok,
        }


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DGError("번들을 읽을 수 없다: %s (%s)" % (path, exc), code="DG-U020")
    if not isinstance(data, dict):
        raise DGError("번들은 JSON 객체여야 한다: %s" % path, code="DG-U020")
    return data


def _test_ids(data: dict) -> tuple:
    command = data.get("test_command")
    if isinstance(command, list):
        items = [str(value) for value in command]
    elif isinstance(command, str):
        items = command.split()
    else:
        return ()
    ids = []
    skip = True
    for item in items:
        if skip:
            if item in ("-m", "unittest", "pytest", "python", "python3", "py") or item.endswith("python"):
                continue
            if item.startswith("-"):
                continue
            skip = False
        if not item.startswith("-"):
            ids.append(item)
    return tuple(ids)


def _contract(data: dict) -> tuple:
    contract = data.get("behavior_contract")
    if not isinstance(contract, dict):
        return ()
    p2p = contract.get("p2p")
    if isinstance(p2p, list):
        return tuple(str(item) for item in p2p)
    return ()


def load(repo: Path, relative: str, *, from_changes: bool, suffix: str = ".frozen.json") -> BundleInfo:
    path = Path(repo) / relative
    data = _load_json(path)
    issue = str(data.get("issue_id") or "").strip()
    if not issue:
        raise DGError("번들에 issue_id가 없다: %s" % relative, code="DG-U020")
    copy_rel = relative[: -len(".json")] + suffix if relative.endswith(".json") else None
    paths = []
    for key in ("frozen_paths", "editable_paths", "under_test"):
        values = data.get(key)
        if isinstance(values, list):
            paths.extend(str(value) for value in values)
    frozen_paths = tuple(str(v) for v in (data.get("frozen_paths") or ()))
    target_paths = tuple(str(v) for v in (data.get("under_test") or ()))
    return BundleInfo(
        issue=issue,
        attempt=(str(data.get("attempt_id")) if data.get("attempt_id") else None),
        path=relative,
        frozen_copy=copy_rel if copy_rel and (Path(repo) / copy_rel).is_file() else None,
        base_commit=(str(data.get("base_commit")) if data.get("base_commit") else None),
        test_ids=_test_ids(data),
        p2p=_contract(data),
        frozen_paths=frozen_paths,
        target_paths=target_paths,
        paths=tuple(dict.fromkeys(paths)),
        from_changes=from_changes,
        rule_ok=True,
        freeze_commit=None,
    )


def _mirror(repo: Path) -> Path:
    return Path(repo) / MIRROR_DIR / MIRROR_NAME


def _from_mirror(repo: Path) -> BundleInfo | None:
    mirror = _mirror(repo)
    if not mirror.is_file():
        return None
    try:
        data = json.loads(mirror.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return BundleInfo(
        issue=str(data.get("issue_id") or "unknown"),
        attempt=(str(data.get("attempt_id")) if data.get("attempt_id") else None),
        path=None,
        frozen_copy=None,
        base_commit=(str((data.get("base") or {}).get("commit")) if isinstance(data.get("base"), dict) else None),
        test_ids=tuple(str(item) for item in (data.get("test") or {}).get("expected_tests") or ()),
        p2p=_contract(data),
        paths=(),
        from_changes=False,
        rule_ok=True,
    )


def discover(
    repo: Path,
    cfg,
    changes: list,
    *,
    bundle_arg: str | None,
    mb: str,
    mode: str,
) -> tuple[BundleInfo | None, list]:
    """번들을 찾고 동결 커밋 규칙(C21)을 검사한다."""
    repo = Path(repo)
    checks: list = []
    prefix = globs.normalize(cfg.bundle.dir) + "/"

    if bundle_arg:
        relative = globs.normalize(bundle_arg)
        if Path(relative).is_absolute():
            try:
                relative = Path(relative).resolve().relative_to(repo.resolve()).as_posix()
            except ValueError:
                relative = globs.normalize(bundle_arg)
        if not (repo / relative).is_file():
            raise DGError("--bundle 경로가 없다: %s" % bundle_arg, code="DG-U030")
        info = load(repo, relative, from_changes=True, suffix=cfg.bundle.frozen_copy_suffix)
    else:
        candidates = []
        for change in changes:
            path = globs.normalize(change.path)
            if not path.startswith(prefix) or not path.endswith(".json") or change.deleted:
                continue
            if path.endswith(cfg.bundle.frozen_copy_suffix):
                continue
            candidates.append(path)
        candidates = list(dict.fromkeys(candidates))
        if len(candidates) > 1:
            raise DGError(
                "이 범위에 번들이 2개 이상 있다: %s. --bundle로 지정하라" % ", ".join(candidates),
                code="DG-U020",
            )
        if candidates:
            info = load(repo, candidates[0], from_changes=True, suffix=cfg.bundle.frozen_copy_suffix)
        elif mode != "fast":
            info = _from_mirror(repo)
        else:
            info = _from_mirror(repo)

    if info is None:
        checks.append(
            Check("DG-C20", "dev-gate", "warn", "NO_BUNDLE", "동결 증거 없음 — PASS 상한 WARN", cap="warn")
        )
        return None, checks

    checks.append(
        Check("DG-C20", "dev-gate", "pass", None, "bundle %s (attempt %s)" % (info.issue, info.attempt or "-"))
    )
    if info.from_changes:
        info, c21 = _check_freeze_commit(repo, info, mb)
        checks.append(c21)
    elif info.frozen_copy:
        checks.append(Check("DG-C21", "dev-gate", "pass", None, "bundle unchanged in range"))
    else:
        checks.append(
            Check("DG-C21", "dev-gate", "warn", "NO_FROZEN_COPY",
                  "번들 사본(bundles/<ISSUE>.frozen.json)이 없다 — CI에서 audit 불가", cap="warn")
        )
    return info, checks


def _check_freeze_commit(repo: Path, info: BundleInfo, mb: str) -> tuple[BundleInfo, Check]:
    tracked = [p for p in (info.path, info.frozen_copy) if p]
    commits = gitutil.commits_touching(repo, "%s..HEAD" % mb, tracked)
    first = gitutil.first_commit(repo, "%s..HEAD" % mb)
    problems = []
    if not commits:
        # base에 이미 있던 번들이 범위 안에서 바뀌지 않았다 — 규칙 검사 없이 통과.
        return info, Check("DG-C21", "dev-gate", "pass", None, "bundle unchanged in range")
    if len(commits) != 1:
        problems.append("규칙1: 번들이 %d개 커밋에서 바뀜" % len(commits))
    elif first and commits[0] != first:
        problems.append("규칙2: 동결 커밋이 첫 커밋이 아님")
    if len(commits) == 1:
        touched = [globs.normalize(p) for p in gitutil.changed_paths_in_commit(repo, commits[0])]
        allowed = set(tracked)
        extra = [p for p in touched if p not in allowed]
        if extra:
            problems.append("규칙3: 동결 커밋이 다른 파일도 바꿈(%s)" % ", ".join(extra[:3]))
    if info.base_commit and not gitutil.is_ancestor(repo, info.base_commit, mb):
        problems.append("규칙4: 번들 base_commit이 merge-base의 조상이 아님(재자격 필요)")
    # 규칙5는 "이슈 하나 = 도구 폴더 하나"를 본다. 대상·동결 경로만 센다.
    # (DONE.md·evidence/·bundles/ 같은 저장소 공통 경로까지 세면 정상 번들이 위반이 된다)
    folders = {p.split("/")[0] for p in list(info.target_paths or ()) + list(info.frozen_paths or ())
               if "/" in p}
    if len(folders) > 1:
        problems.append("규칙5: 번들 경로가 두 도구 폴더에 걸침(%s)" % ", ".join(sorted(folders)))
    freeze_commit = commits[0] if len(commits) == 1 else None
    updated = BundleInfo(
        issue=info.issue,
        attempt=info.attempt,
        path=info.path,
        frozen_copy=info.frozen_copy,
        base_commit=info.base_commit,
        test_ids=info.test_ids,
        p2p=info.p2p,
        frozen_paths=info.frozen_paths,
        target_paths=info.target_paths,
        paths=info.paths,
        from_changes=True,
        rule_ok=not problems,
        freeze_commit=freeze_commit,
    )
    if problems:
        return updated, Check(
            "DG-C21", "dev-gate", "human", "BUNDLE_CHANGED_WITH_FIX",
            "번들이 수정과 함께 바뀜 — 사람이 동결 커밋을 확인: " + "; ".join(problems),
        )
    return updated, Check("DG-C21", "dev-gate", "pass", None, "동결 커밋 규칙 통과")


def restore_mirror(repo: Path, info: BundleInfo) -> Check | None:
    """CI: `bundles/<ISSUE>.frozen.json` → `.exec-critic/FROZEN_BUNDLE.json`."""
    if not info.frozen_copy:
        return Check("DG-C21", "dev-gate", "warn", "NO_FROZEN_COPY",
                     "동결 사본이 없어 audit할 수 없다", cap="warn")
    source = Path(repo) / info.frozen_copy
    if not source.is_file():
        return Check("DG-C21", "dev-gate", "warn", "NO_FROZEN_COPY",
                     "동결 사본이 없다: %s" % info.frozen_copy, cap="warn")
    target = _mirror(Path(repo))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    except OSError as exc:
        return Check("DG-C21", "dev-gate", "error", "MIRROR_WRITE", "미러 복사 실패: %s" % exc)
    return None


def mirror_matches(repo: Path, info: BundleInfo) -> bool:
    if not info.frozen_copy:
        return False
    source = Path(repo) / info.frozen_copy
    mirror = _mirror(Path(repo))
    if not source.is_file() or not mirror.is_file():
        return False
    try:
        return source.read_bytes() == mirror.read_bytes()
    except OSError:
        return False


def ec_args(cmd: str, info: BundleInfo, *, state_dir: str | None) -> list:
    """exec-critic 인자 조립(§6.4 표). 토큰은 절대 넘기지 않는다."""
    args = [cmd, "--repo", ".", "--json", "-"]
    if cmd in ("verify", "status", "ledger"):
        if info.attempt:
            args += ["--attempt", info.attempt]
    elif cmd in ("qualify", "audit", "freeze"):
        if info.path:
            args += ["--bundle", info.path]
    if cmd in ("verify", "qualify", "status", "freeze") and state_dir:
        args += ["--state-dir", state_dir]
    return args
