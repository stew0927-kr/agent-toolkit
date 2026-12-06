"""Repository diff/status scanning (§11.3)."""

import os

from . import canon, paths, proc
from .errors import ECError

HARNESS_OWNED_PREFIXES = (".exec-critic/FROZEN_BUNDLE.json", ".exec-critic/FROZEN_BUNDLE.sha256",
                          ".exec-critic/runs")


def resolve_commit(repo, rev):
    result = proc.git(repo, "rev-parse", "--verify", "%s^{commit}" % rev)
    if result.rc != 0:
        raise ECError("Q_BASE_UNKNOWN", "cannot resolve %s: %s" % (rev, result.stderr_text[-300:]))
    return result.stdout_text.strip()


def head_commit(repo):
    return resolve_commit(repo, "HEAD")


def is_ancestor(repo, ancestor, descendant="HEAD"):
    result = proc.git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    return result.rc == 0


def short(sha):
    return sha[:7]


def _decode(data):
    return [part.decode("utf-8", "surrogateescape") for part in data.split(b"\0")]


def parse_status_z(data):
    """Parse ``git status --porcelain -z`` into entries."""
    parts = _decode(data)
    entries = []
    index = 0
    while index < len(parts):
        chunk = parts[index]
        index += 1
        if not chunk:
            continue
        status = chunk[:2]
        path = chunk[3:] if len(chunk) > 3 else ""
        entry = {"status": status, "path": paths.nfc(path.replace("\\", "/"))}
        if status[:1] in ("R", "C") or status[1:2] in ("R", "C"):
            if index < len(parts):
                entry["orig"] = paths.nfc(parts[index].replace("\\", "/"))
                index += 1
        entries.append(entry)
    return entries


def git_status(repo):
    result = proc.git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    if result.rc != 0:
        raise ECError("E_GIT", "git status failed: %s" % result.stderr_text[-300:])
    return parse_status_z(result.stdout)


def parse_name_status_z(data):
    parts = _decode(data)
    entries = []
    index = 0
    while index < len(parts):
        chunk = parts[index]
        index += 1
        if not chunk:
            continue
        status = chunk
        if index >= len(parts):
            break
        path = paths.nfc(parts[index].replace("\\", "/"))
        index += 1
        entry = {"status": status, "path": path}
        if status.startswith("R") or status.startswith("C"):
            if index < len(parts):
                entry["orig"] = paths.nfc(parts[index].replace("\\", "/"))
                index += 1
        entries.append(entry)
    return entries


def diff_name_status(repo, base):
    result = proc.git(repo, "diff", "--name-status", "-z", "--find-renames", base, "--", ".")
    if result.rc != 0:
        raise ECError("E_GIT", "git diff failed: %s" % result.stderr_text[-300:])
    return parse_name_status_z(result.stdout)


def changed_paths(repo, base):
    """Union of working-tree status and diff against base.

    Returns ``{"paths": {path: set(states)}, "renames": [(orig, new)], "deleted": set()}``.
    """
    states = {}
    renames = []
    deleted = set()
    for entry in git_status(repo):
        status = entry["status"]
        path = entry["path"]
        if status == "??":
            states.setdefault(path, set()).add("untracked")
            continue
        if "R" in status or "C" in status:
            orig = entry.get("orig")
            renames.append((orig, path))
            states.setdefault(path, set()).add("renamed")
            if orig:
                deleted.add(orig)
            continue
        if "D" in status:
            deleted.add(path)
            states.setdefault(path, set()).add("deleted")
            continue
        if "A" in status:
            states.setdefault(path, set()).add("added")
        else:
            states.setdefault(path, set()).add("modified")
    for entry in diff_name_status(repo, base):
        status = entry["status"]
        path = entry["path"]
        if status.startswith("R"):
            orig = entry.get("orig")
            renames.append((orig, path))
            states.setdefault(path, set()).add("renamed")
            if orig:
                deleted.add(orig)
            continue
        if status.startswith("D"):
            deleted.add(path)
            states.setdefault(path, set()).add("deleted")
        elif status.startswith("A"):
            states.setdefault(path, set()).add("added")
        else:
            states.setdefault(path, set()).add("modified")
    return {"paths": states, "renames": renames, "deleted": deleted}


def parse_patch_paths(patch_bytes):
    """Return repository-relative paths touched by a unified diff."""
    found = set()
    for raw in patch_bytes.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if line.startswith("+++ ") or line.startswith("--- "):
            value = line[4:].strip().split("\t")[0]
            if value == "/dev/null":
                continue
            if value.startswith("b/") or value.startswith("a/"):
                value = value[2:]
            found.add(paths.nfc(value))
        elif line.startswith("diff --git "):
            parts = line.split()
            for token in parts[2:4]:
                if token.startswith("b/") or token.startswith("a/"):
                    found.add(paths.nfc(token[2:]))
    return sorted(found)


def parse_patch_changes(patch_bytes):
    """Return ``(states, deleted)`` for a unified diff.

    ``states`` maps a repository-relative path to ``{"added"}`` when the patch
    creates it (old side ``/dev/null``) and ``{"modified"}`` otherwise, so the
    "new test file" exemption cannot be used to rewrite an existing file.
    """
    states = {}
    deleted = set()
    current = None
    for raw in patch_bytes.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if line.startswith("--- "):
            value = line[4:].strip().split("\t")[0]
            current = value
        elif line.startswith("+++ "):
            value = line[4:].strip().split("\t")[0]
            if value == "/dev/null":
                if current and current != "/dev/null":
                    name = paths.nfc(current[2:] if current[:2] in ("a/", "b/") else current)
                    deleted.add(name)
                continue
            name = value[2:] if value[:2] in ("a/", "b/") else value
            name = paths.nfc(name)
            added = current == "/dev/null"
            bucket = states.setdefault(name, set())
            bucket.add("added" if added else "modified")
    for name in deleted:
        states.pop(name, None)
    return {name: sorted(values) for name, values in states.items()}, deleted


def parse_patch_deletions(patch_bytes):
    """Return repository-relative paths a unified diff deletes."""
    found = set()
    current = None
    for raw in patch_bytes.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if line.startswith("--- "):
            value = line[4:].strip().split("\t")[0]
            current = None if value == "/dev/null" else value
            if current and (current.startswith("a/") or current.startswith("b/")):
                current = current[2:]
        elif line.startswith("+++ "):
            value = line[4:].strip().split("\t")[0]
            if value == "/dev/null" and current:
                found.add(paths.nfc(current))
    return sorted(found)


def apply_patch(directory, patch_path):
    # 작업 트리는 git 저장소가 아니므로 .gitattributes를 읽지 않는다. Windows 기본
    # core.autocrlf=true면 git apply가 LF 패치를 CRLF로 써서 내용·해시가 어긋난다.
    # 패치는 바이트 계약이므로 이 호출에서만 변환을 끈다.
    result = proc.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                       "apply", "--whitespace=nowarn", patch_path], cwd=directory)
    if result.rc != 0:
        raise ECError("E_GIT", "git apply failed: %s" % result.stderr_text[-500:])
    return result


def original_tree_digest(repo):
    from . import sandbox

    return sandbox.tree_digest(repo, exclude_prefixes=(".git", ".exec-critic"))


def is_harness_owned(rel):
    return any(rel == prefix or rel.startswith(prefix + "/") for prefix in HARNESS_OWNED_PREFIXES)


def path_state(paths_map, rel):
    return paths_map.get(rel, set())
