"""Small git and filesystem helpers (no external dependencies)."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    ".tox",
}


class GitError(RuntimeError):
    """Raised when git cannot be executed or returns an unexpected failure."""


def run_git(
    args: list[str],
    cwd: str | Path,
    *,
    check: bool = True,
    timeout: int = 120,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    if not Path(cwd).is_dir():
        raise GitError(f"repository path not found: {cwd}")
    command = ["git", "-c", "core.quotepath=false", "--no-pager", *args]
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd),
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        if getattr(exc, "filename", None) not in (None, "git", "git.exe"):
            raise GitError(f"path not found: {exc.filename}") from exc
        raise GitError("git executable not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git timed out: {' '.join(args)}") from exc
    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {stderr}")
    return proc


def repo_root(path: str | Path) -> Path:
    proc = run_git(["rev-parse", "--show-toplevel"], path)
    root = proc.stdout.decode("utf-8", "replace").strip()
    if not root:
        raise GitError(f"not a git repository: {path}")
    return Path(root)


def is_git_repo(path: str | Path) -> bool:
    try:
        run_git(["rev-parse", "--git-dir"], path)
        return True
    except GitError:
        return False


def split_range(spec: str) -> tuple[str, str, bool]:
    """Split ``A..B`` / ``A...B`` into (left, right, three_dot)."""
    if "..." in spec:
        left, right = spec.split("...", 1)
        return left or "HEAD", right or "HEAD", True
    if ".." in spec:
        left, right = spec.split("..", 1)
        return left or "HEAD", right or "HEAD", False
    return f"{spec}^", spec, False


def cat_blob(repo: str | Path, rev: str, path: str) -> bytes | None:
    """Return blob bytes for ``rev:path`` or None when it does not exist."""
    proc = run_git(["cat-file", "blob", f"{rev}:{path}"], repo, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def staged_blob(repo: str | Path, path: str) -> bytes | None:
    proc = run_git(["cat-file", "blob", f":{path}"], repo, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def symlink_paths(repo: str | Path) -> set[str]:
    """Repository-relative paths committed with git mode 120000 (symlinks)."""
    try:
        proc = run_git(["ls-files", "-s", "-z"], repo, check=False)
    except GitError:
        return set()
    if proc.returncode != 0:
        return set()
    found: set[str] = set()
    for record in proc.stdout.split(b"\x00"):
        if not record:
            continue
        try:
            meta, path = record.split(b"\t", 1)
            mode = meta.split(b" ", 1)[0]
        except ValueError:
            continue
        if mode == b"120000":
            found.add(path.decode("utf-8", "surrogateescape"))
    return found


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_entry(path: Path) -> dict[str, object]:
    if path.is_symlink():
        target = os.readlink(path)
        return {"size": 0, "sha256": hashlib.sha256(target.encode("utf-8", "surrogateescape")).hexdigest()}
    stat = path.stat()
    return {"size": stat.st_size, "sha256": _sha256_file(path)}


def tree_manifest(root: str | Path, extra_paths: list[str] | tuple[str, ...] = ()) -> dict[str, dict[str, object]]:
    """Hash every regular file under *root* (and extra paths).

    The result maps a stable label to ``{"size", "sha256"}``. Content hashes are
    used rather than mtimes so a rewrite with identical bytes is not reported
    as tampering.
    """
    base = Path(root).resolve()
    manifest: dict[str, dict[str, object]] = {}
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".git"))
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(base).as_posix()
            try:
                manifest[rel] = _manifest_entry(full)
            except OSError as exc:  # unreadable file: record so a later read failure is visible
                manifest[rel] = {"size": -1, "sha256": f"error:{exc.errno}"}
    for extra in extra_paths:
        extra_path = Path(extra)
        if not extra_path.is_absolute():
            extra_path = (Path.cwd() / extra_path) if not extra_path.exists() else extra_path
        extra_path = extra_path.resolve()
        if not extra_path.exists():
            continue
        if extra_path.is_file():
            try:
                manifest[f"@{extra_path}"] = _manifest_entry(extra_path)
            except OSError as exc:
                manifest[f"@{extra_path}"] = {"size": -1, "sha256": f"error:{exc.errno}"}
            continue
        for dirpath, dirnames, filenames in os.walk(extra_path, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
            for name in sorted(filenames):
                full = Path(dirpath) / name
                label = f"@{extra_path}::{full.relative_to(extra_path).as_posix()}"
                try:
                    manifest[label] = _manifest_entry(full)
                except OSError as exc:
                    manifest[label] = {"size": -1, "sha256": f"error:{exc.errno}"}
    return manifest


def compare_manifests(
    before: dict[str, dict[str, object]], after: dict[str, dict[str, object]]
) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []
    for path in sorted(set(after) - set(before)):
        changes.append({"path": path, "change": "added"})
    for path in sorted(set(before) - set(after)):
        changes.append({"path": path, "change": "removed"})
    for path in sorted(set(before) & set(after)):
        if before[path] != after[path]:
            changes.append({"path": path, "change": "modified"})
    return changes
