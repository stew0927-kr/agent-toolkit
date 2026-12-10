"""git 호출 모음. 실패는 `GitFailure`로 올려 collect가 판정 ERROR로 옮긴다."""

from __future__ import annotations

from pathlib import Path

from . import procs
from .units import Change, GITLINK, NO_MODE


class GitFailure(Exception):
    def __init__(self, message: str, *, code: str = "DG-T011") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def git(repo, *args, timeout: float = 120.0) -> procs.ProcResult:
    return procs.run(["git"] + [str(a) for a in args], cwd=str(repo), timeout=timeout)


def git_out(repo, *args, timeout: float = 120.0) -> str:
    result = git(repo, *args, timeout=timeout)
    if result.returncode != 0:
        raise GitFailure("git %s 실패: %s" % (" ".join(str(a) for a in args), result.stderr.strip()))
    return result.stdout


def toplevel(repo) -> str:
    result = git(repo, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        raise GitFailure("git 저장소가 아니다: %s (%s)" % (repo, result.stderr.strip()), code="DG-T011")
    return result.stdout.strip()


def head(repo) -> str:
    out = git_out(repo, "rev-parse", "HEAD")
    return out.strip()


def merge_base(repo, base_ref: str) -> str:
    result = git(repo, "merge-base", base_ref, "HEAD")
    if result.returncode != 0 or not result.stdout.strip():
        raise GitFailure(
            "merge-base를 찾을 수 없다: %s (%s)" % (base_ref, result.stderr.strip()), code="DG-T010"
        )
    return result.stdout.strip()


def is_ancestor(repo, ancestor: str, descendant: str = "HEAD") -> bool:
    result = git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    return result.returncode == 0


def _parse_raw(text: str) -> list:
    changes: list = []
    parts = [p for p in text.split("\x00")]
    index = 0
    while index < len(parts):
        header = parts[index]
        if not header.startswith(":"):
            index += 1
            continue
        fields = header[1:].split(" ")
        path = parts[index + 1] if index + 1 < len(parts) else ""
        index += 2
        if not path:
            continue
        old_mode, new_mode = fields[0], fields[1]
        status = fields[4] if len(fields) > 4 else "M"
        changes.append(Change(path=path, status=status[:1], old_mode=old_mode, new_mode=new_mode))
    return changes


def changed(repo, spec: str) -> list:
    """`git diff --raw --no-renames -z <spec>` → Change 목록(이름 변경은 삭제+추가)."""
    text = git_out(repo, "diff", "--raw", "--no-renames", "-z", spec)
    return _parse_raw(text)


def untracked(repo) -> list:
    text = git_out(repo, "ls-files", "-o", "--exclude-standard", "-z")
    return [Change(path=path, status="A", new_mode="100644") for path in text.split("\x00") if path]


def worktree_changes(repo) -> list:
    """fast 모드: `git diff HEAD` + 추적 안 된 파일."""
    return changed(repo, "HEAD") + untracked(repo)


def numstat(repo, spec: str) -> dict:
    """경로 → (추가, 삭제). 바이너리(`-`)는 0으로 센다."""
    text = git_out(repo, "diff", "--numstat", "--no-renames", "-z", spec)
    stats: dict = {}
    for part in text.split("\x00"):
        if not part.strip():
            continue
        fields = part.split("\t")
        if len(fields) < 3:
            continue
        added, deleted, path = fields[0], fields[1], fields[2]
        try:
            a = int(added)
        except ValueError:
            a = 0
        try:
            d = int(deleted)
        except ValueError:
            d = 0
        stats[path] = (a, d)
    return stats


def commits_touching(repo, spec: str, paths) -> list:
    args = ["log", "--format=%H", "--reverse", spec, "--"] + list(paths)
    result = git(repo, *args)
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def first_commit(repo, spec: str) -> str | None:
    result = git(repo, "rev-list", "--reverse", spec)
    if result.returncode != 0:
        return None
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return lines[0] if lines else None


def changed_paths_in_commit(repo, commit: str) -> list:
    text = git_out(repo, "show", "--name-only", "--format=", "-z", commit)
    return [p for p in text.split("\x00") if p.strip()]


def show_file(repo, commit: str, path: str) -> str | None:
    result = git(repo, "show", "%s:%s" % (commit, path))
    if result.returncode != 0:
        return None
    return result.stdout


def file_exists_at(repo, commit: str, path: str) -> bool:
    result = git(repo, "cat-file", "-e", "%s:%s" % (commit, path))
    return result.returncode == 0


def default_branch_ref(repo) -> str:
    result = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "origin/main"
