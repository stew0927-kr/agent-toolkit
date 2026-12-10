"""Scope, encoding, secret, and anomaly guard over a unified diff."""

from __future__ import annotations

import codecs
import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigError, GATE_CONFIG_FILE
from .gitutils import GitError, cat_blob, run_git, split_range, staged_blob, symlink_paths
from .globmatch import match_any, normalize_path
from .model import Finding

DIFF_FLAGS = ["--no-color", "--no-ext-diff", "-M"]

# ---------------------------------------------------------------------------
# Secret patterns
# ---------------------------------------------------------------------------

SECRET_PATTERNS: list[tuple[str, str, re.Pattern[str], str]] = [
    ("SECRET_OPENAI", "critical", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"), "OpenAI API key"),
    ("SECRET_GITHUB", "critical", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b"), "GitHub token"),
    ("SECRET_GITHUB", "critical", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"), "GitHub fine-grained token"),
    ("SECRET_AWS", "critical", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "AWS access key id"),
    ("SECRET_PRIVATE_KEY", "critical", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), "Private key block"),
    ("SECRET_GOOGLE", "critical", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "Google API key"),
    ("SECRET_SLACK", "critical", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"), "Slack token"),
    ("SECRET_STRIPE", "critical", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"), "Stripe live key"),
    ("SECRET_JWT", "major", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "JSON Web Token"),
    (
        "SECRET_GENERIC",
        "major",
        re.compile(
            # `\b` fails before `POSTGRES_PASSWORD` (underscore is a word char),
            # so the boundary is "not alphanumeric" instead.
            r"(?i)(?<![A-Za-z0-9])(?:api[_-]?key|apikey|secret(?:[_-]?key)?|passwd|password|pwd|token|"
            r"access[_-]?key|client[_-]?secret|private[_-]?key|auth[_-]?token|"
            r"db[_-]?password|database[_-]?password)(?![A-Za-z0-9])"
            r"\s*[:=]\s*(?P<quote>[\"']?)(?P<value>[^\s\"'#;,]{8,})(?P=quote)"
        ),
        "credential-like assignment",
    ),
]

#: `# pragma: allowlist secret` may hide a low-confidence generic hit, never a
#: provider-specific pattern. An allowlist that silences `AKIA…` is a bypass.
ALLOWLIST_MARKER = "pragma: allowlist secret"

#: Values that are references, calls, placeholders, or bare constant names
#: rather than literals.
_REFERENCE_PREFIXES = (
    "self.",
    "cls.",
    "this.",
    "os.",
    "sys.",
    "config.",
    "settings.",
    "env.",
    "app.",
    "args.",
    "kwargs.",
    "request.",
    "user.",
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def generic_value_is_secret(value: str) -> bool:
    """Decide whether a generic credential assignment holds a real literal."""
    low = value.lower()
    if any(marker in low for marker in PLACEHOLDERS):
        return False
    if any(ch in value for ch in "()[]{}"):
        return False
    if value.startswith(("$", "%", "<", "*", "/")):
        return False
    if value.lower().startswith(_REFERENCE_PREFIXES):
        return False
    if _IDENTIFIER_RE.match(value):
        # Assigning a constant name or an attribute (`config.secret`) is a
        # reference, not a literal. A bare ALLCAPS or dotted name is a symbol.
        if value.isupper() or "." in value:
            return False
    return True

def _has_utf16_or_32_bom(data: bytes) -> bool:
    return data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE))


def decode_text(data: bytes) -> str | None:
    """Decode a file for scanning, honouring UTF-16/32 BOMs.

    Returns None for content that is genuinely binary or not decodable as text.
    """
    if not data:
        return ""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        try:
            return data.decode("utf-32")
        except UnicodeDecodeError:
            return None
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None

PLACEHOLDERS = (
    "example",
    "dummy",
    "fake",
    "placeholder",
    "redacted",
    "changeme",
    "xxxx",
    "your_",
    "${",
    "<",
    "os.environ",
    "getenv",
    "process.env",
    "***",
    "...",
)

CONFLICT_START = re.compile(r"^<{7}(?: |$)")
CONFLICT_END = re.compile(r"^>{7}(?: |$)")


@dataclass
class FileChange:
    path: str
    status: str = "modified"  # added | modified | deleted | renamed | copied
    old_path: str | None = None
    added: int = 0
    deleted: int = 0
    binary: bool = False
    added_lines: list[tuple[int, str]] = field(default_factory=list)
    size: int | None = None
    symlink: bool = False
    symlink_target: str | None = None
    content: bytes | None = field(default=None, repr=False)
    content_loaded: bool = field(default=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "path": self.path,
            "status": self.status,
            "added": self.added,
            "deleted": self.deleted,
            "binary": self.binary,
        }
        if self.old_path and self.old_path != self.path:
            data["old_path"] = self.old_path
        if self.size is not None:
            data["size"] = self.size
        if self.symlink:
            data["symlink"] = self.symlink_target or ""
        return data


@dataclass
class DiffReport:
    source: str
    changes: list[FileChange]
    findings: list[Finding]
    stats: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "stats": self.stats,
            "detail": [c.to_dict() for c in self.changes],
        }


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _unquote_git_path(value: str) -> str:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        body = value[1:-1]
        out = bytearray()
        i = 0
        mapping = {"n": 10, "t": 9, "r": 13, '"': 34, "\\": 92, "a": 7, "b": 8, "f": 12, "v": 11}
        while i < len(body):
            char = body[i]
            if char == "\\" and i + 1 < len(body):
                nxt = body[i + 1]
                if nxt in mapping:
                    out.append(mapping[nxt])
                    i += 2
                    continue
                if nxt.isdigit():
                    octal = body[i + 1 : i + 4]
                    try:
                        out.append(int(octal, 8))
                        i += 4
                        continue
                    except ValueError:
                        pass
            out.extend(char.encode("utf-8"))
            i += 1
        return out.decode("utf-8", "replace")
    return value


def _strip_prefix(path: str) -> str:
    path = _unquote_git_path(path.strip())
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(data: bytes) -> list[FileChange]:
    """Parse a git-style unified diff into FileChange entries.

    The parser is deliberately tolerant: it keys file boundaries off
    ``diff --git``/``---``/``+++`` and header markers, so renamed paths, spaces
    and non-ASCII names survive.

    Hunk line counts from ``@@ -a,b +c,d @@`` decide where a hunk ends, because
    a *content* line can look exactly like a header: an added line whose text
    starts with ``++`` is rendered as ``+++ …`` in the diff. Treating it as a
    file header renamed the file mid-hunk and dropped later findings.
    """
    text = data.decode("utf-8", "surrogateescape")
    changes: list[FileChange] = []
    current: FileChange | None = None
    in_hunk = False
    new_lineno = 0
    old_remaining = 0
    new_remaining = 0
    # `diff --git`로 시작한 파일 구역인지. 순수 patch에서는 다음 파일이 `--- `만으로 시작한다.
    from_git_header = False

    def _content_line(raw_line: str) -> bool:
        nonlocal in_hunk, old_remaining, new_remaining
        return in_hunk or (
            raw_line.startswith("+")
            and not raw_line.startswith("+++ ")
            and current is not None
            and bool(current.path or current.old_path)
        )

    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            current = FileChange(path="")
            changes.append(current)
            in_hunk = False
            from_git_header = True
            match = re.match(r"diff --git (?:\"a/(.+?)\"|a/(\S+)) (?:\"b/(.+?)\"|b/(\S+))$", raw)
            if match:
                left = match.group(1) or match.group(2) or ""
                right = match.group(3) or match.group(4) or ""
                current.old_path = _unquote_git_path(left)
                current.path = _unquote_git_path(right)
            continue
        if current is None:
            if raw.startswith("--- "):
                current = FileChange(path="")
                changes.append(current)
                in_hunk = False
                from_git_header = False
            else:
                continue
        if raw.startswith("new file mode"):
            current.status = "added"
            in_hunk = False
        elif raw.startswith("deleted file mode"):
            current.status = "deleted"
            in_hunk = False
        elif raw.startswith("rename from "):
            current.old_path = _unquote_git_path(raw[len("rename from ") :])
            current.status = "renamed"
        elif raw.startswith("rename to "):
            current.path = _unquote_git_path(raw[len("rename to ") :])
            current.status = "renamed"
        elif raw.startswith("copy from "):
            current.old_path = _unquote_git_path(raw[len("copy from ") :])
            current.status = "copied"
        elif raw.startswith("copy to "):
            current.path = _unquote_git_path(raw[len("copy to ") :])
            current.status = "copied"
        elif not in_hunk and raw.startswith("--- "):
            if not from_git_header and (current.path or current.old_path):
                # `git diff` 헤더 없는 순수 patch: `--- `가 다음 파일의 시작이다.
                current = FileChange(path="")
                changes.append(current)
            target = raw[4:].strip()
            if target == "/dev/null":
                if current.status == "modified":
                    current.status = "added"
            else:
                current.old_path = _strip_prefix(target)
                if not current.path:
                    current.path = current.old_path
        elif not in_hunk and raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                current.status = "deleted"
            else:
                current.path = _strip_prefix(target)
        elif raw.startswith("Binary files ") or raw == "GIT binary patch":
            current.binary = True
            in_hunk = False
        elif raw.startswith("@@"):
            match = _HUNK_RE.match(raw)
            if match:
                old_remaining = int(match.group(2)) if match.group(2) is not None else 1
                new_remaining = int(match.group(4)) if match.group(4) is not None else 1
                new_lineno = int(match.group(3))
            in_hunk = True
        elif _content_line(raw):
            if raw.startswith("+"):
                if not in_hunk:
                    new_lineno = max(1, new_lineno)
                current.added += 1
                current.added_lines.append((new_lineno, raw[1:]))
                new_lineno += 1
                new_remaining -= 1
            elif raw.startswith("-"):
                current.deleted += 1
                old_remaining -= 1
            elif raw.startswith(" "):
                new_lineno += 1
                old_remaining -= 1
                new_remaining -= 1
            # "\ No newline at end of file" and anything else: ignore
            if in_hunk and old_remaining <= 0 and new_remaining <= 0:
                # @@ 헤더의 줄 수만큼 소모했으면 다음 줄은 파일 헤더일 수 있다.
                in_hunk = False

    for change in changes:
        if not change.path and change.old_path:
            change.path = change.old_path
    return [c for c in changes if c.path or c.old_path]


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------


def _mark_symlinks(changes: list[FileChange], repo: Path) -> None:
    """Flag changes whose repository entry is a symlink (git mode 120000)."""
    committed = symlink_paths(repo)
    if not committed:
        return
    for change in changes:
        candidates = [change.path, change.old_path]
        if any(c in committed for c in candidates if c):
            change.symlink = True
            target = repo / change.path
            try:
                if target.is_symlink():
                    change.symlink_target = os.readlink(target)
            except OSError:
                change.symlink_target = None


def _too_large(byte_count: int, limit: int, label: str) -> ConfigError:
    return ConfigError(f"{label} too large ({byte_count} bytes, limit {limit}); pass a narrower range")


def collect_diff(
    repo: str | Path,
    *,
    staged: bool = False,
    range_spec: str | None = None,
    patch_path: str | Path | None = None,
    paths: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[list[FileChange], str]:
    """Collect changes and return (changes, source label)."""
    modes = [bool(staged), bool(range_spec), bool(patch_path), bool(paths)]
    if sum(modes) != 1:
        raise ConfigError("choose exactly one diff source: --staged, --range, --patch, or --paths")
    repo_path = Path(repo)
    max_patch = int((config or {}).get("max_patch_bytes", 50 * 1024 * 1024))

    if staged:
        proc = run_git(["diff", "--cached", *DIFF_FLAGS], repo_path)
        if len(proc.stdout) > max_patch:
            raise _too_large(len(proc.stdout), max_patch, "staged diff")
        changes = parse_unified_diff(proc.stdout)
        _mark_symlinks(changes, repo_path)
        return changes, "staged"

    if range_spec:
        left, right, three = split_range(range_spec)
        spec = f"{left}...{right}" if three else f"{left}..{right}"
        proc = run_git(["diff", *DIFF_FLAGS, spec], repo_path)
        if len(proc.stdout) > max_patch:
            raise _too_large(len(proc.stdout), max_patch, f"diff {spec}")
        changes = parse_unified_diff(proc.stdout)
        _mark_symlinks(changes, repo_path)
        return changes, f"range:{spec}"

    if patch_path:
        patch_file = Path(patch_path)
        if not patch_file.is_file():
            raise ConfigError(f"patch file not found: {patch_file}")
        if patch_file.stat().st_size > max_patch:
            raise ConfigError(f"patch file too large ({patch_file.stat().st_size} bytes): {patch_file}")
        changes = parse_unified_diff(patch_file.read_bytes())
        _mark_symlinks(changes, repo_path)
        return changes, f"patch:{patch_file}"

    assert paths is not None
    changes: list[FileChange] = []
    root = repo_path.resolve()
    for item in paths:
        candidate = Path(item)
        if candidate.is_absolute():
            try:
                rel = candidate.resolve().relative_to(root)
            except ValueError:
                rel = Path(normalize_path(str(candidate)))
        else:
            rel = Path(normalize_path(item))
        target = root / rel
        change = FileChange(path=rel.as_posix())
        if target.is_symlink():
            change.symlink = True
            try:
                change.symlink_target = os.readlink(target)
            except OSError:
                change.symlink_target = None
            change.size = 0
            tracked = run_git(["ls-files", "--error-unmatch", "--", rel.as_posix()], root, check=False)
            change.status = "modified" if tracked.returncode == 0 else "added"
            changes.append(change)
            continue
        if not target.exists():
            change.status = "deleted"
            changes.append(change)
            continue
        tracked = run_git(["ls-files", "--error-unmatch", "--", rel.as_posix()], root, check=False)
        change.status = "modified" if tracked.returncode == 0 else "added"
        try:
            size = target.stat().st_size
        except OSError:
            size = None
        change.size = size
        block_bytes = int((config or {}).get("max_file_bytes_block", 5_242_880))
        if size is not None and size >= block_bytes:
            # Do not pull a huge file into memory: the size finding is enough.
            changes.append(change)
            continue
        try:
            data = target.read_bytes()
        except OSError:
            data = b""
        change.size = len(data)
        change.content = data
        change.content_loaded = True
        decoded = decode_text(data) if _has_utf16_or_32_bom(data) else None
        if decoded is None and b"\x00" in data[:8192]:
            change.binary = True
        else:
            text = decoded if decoded is not None else data.decode("utf-8", "surrogateescape")
            for number, line in enumerate(text.splitlines(), start=1):
                change.added += 1
                change.added_lines.append((number, line))
        changes.append(change)
    return changes, f"paths:{len(changes)}"


def read_content(
    change: FileChange,
    repo: str | Path,
    source: str,
    *,
    content_root: str | Path | None = None,
) -> bytes | None:
    if change.content_loaded:
        return change.content
    if change.status == "deleted" or change.symlink:
        return None
    data: bytes | None = None
    if source == "staged":
        data = staged_blob(repo, change.path)
    elif source.startswith("range:"):
        _, right, _three = split_range(source[len("range:") :])
        data = cat_blob(repo, right, change.path)
    elif source.startswith("patch:"):
        root = Path(content_root or Path(repo)).resolve()
        target = (root / change.path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            data = None
        else:
            data = target.read_bytes() if target.is_file() and not target.is_symlink() else None
    elif source.startswith("paths:"):
        target = Path(repo) / change.path
        data = target.read_bytes() if target.is_file() and not target.is_symlink() else None
    change.content = data
    change.content_loaded = True
    return data


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _mask(secret: str) -> str:
    if len(secret) <= 8:
        return secret[:2] + "…"
    return f"{secret[:4]}…({len(secret)}자)"


def scan_secrets(text: str, path: str, lineno: int) -> list[Finding]:
    """Scan one line for provider tokens and credential-like assignments.

    ``# pragma: allowlist secret`` only silences the low-confidence generic
    rule. Provider-specific hits (AWS, GitHub, private key, …) always surface,
    because the marker travels with the diff that leaks the key.
    """
    findings: list[Finding] = []
    allowlisted = ALLOWLIST_MARKER in text
    specific_matched = False
    for code, severity, pattern, label in SECRET_PATTERNS:
        if code == "SECRET_GENERIC":
            continue
        for match in pattern.finditer(text):
            value = match.group(0)
            if any(marker in value.lower() for marker in PLACEHOLDERS):
                continue
            specific_matched = True
            findings.append(
                Finding(
                    code=code,
                    severity=severity,
                    gate="secrets",
                    path=path,
                    line=lineno,
                    message=f"{label} detected",
                    evidence=_mask(value),
                )
            )
    if allowlisted or specific_matched:
        return findings
    for code, severity, pattern, label in SECRET_PATTERNS:
        if code != "SECRET_GENERIC":
            continue
        for match in pattern.finditer(text):
            value = match.group("value")
            if not generic_value_is_secret(value):
                continue
            findings.append(
                Finding(
                    code=code,
                    severity=severity,
                    gate="secrets",
                    path=path,
                    line=lineno,
                    message=f"{label} detected",
                    evidence=_mask(value),
                )
            )
    return findings


def check_encoding(data: bytes, path: str, config: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    if not data:
        return findings
    if data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
        findings.append(Finding("ENCODING_UTF16", "UTF-32 BOM: repo files must be UTF-8", "major", "encoding", path, 1))
        return findings
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        findings.append(Finding("ENCODING_UTF16", "UTF-16 BOM: repo files must be UTF-8", "major", "encoding", path, 1))
        return findings
    if b"\x00" in data[:8192]:
        findings.append(Finding("ENCODING_NUL", "NUL byte in text file", "critical", "encoding", path, 1))
        return findings
    if data.startswith(codecs.BOM_UTF8):
        findings.append(
            Finding("ENCODING_BOM", "UTF-8 BOM present (strip it)", "minor", "encoding", path, 1, "EF BB BF")
        )
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = data[: exc.start].count(b"\n") + 1
        findings.append(
            Finding(
                "ENCODING_INVALID_UTF8",
                f"invalid UTF-8 at byte {exc.start}",
                "critical",
                "encoding",
                path,
                line,
                str(exc.reason),
            )
        )
        return findings
    crlf = data.count(b"\r\n")
    lone_lf = data.replace(b"\r\n", b"").count(b"\n")
    if crlf and lone_lf:
        findings.append(
            Finding(
                "ENCODING_MIXED_EOL",
                f"mixed line endings ({crlf} CRLF, {lone_lf} LF)",
                "minor",
                "encoding",
                path,
                None,
            )
        )
    return findings


def check_path(path: str, allow_paths: list[str], deny_paths: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    normalized = normalize_path(path)
    drive, _rest = os.path.splitdrive(str(path))
    if (
        re.match(r"^[A-Za-z]:", normalized)
        or drive
        or normalized.startswith("/")
        or ".." in normalized.split("/")
    ):
        findings.append(
            Finding("PATH_ESCAPE", "path escapes the repository", "critical", "scope", normalized)
        )
        return findings
    denied = match_any(normalized, deny_paths)
    if denied:
        findings.append(
            Finding("PATH_DENIED", f"matches deny pattern {denied!r}", "critical", "scope", normalized, evidence=denied)
        )
    allowed = match_any(normalized, allow_paths)
    if not allowed:
        findings.append(
            Finding("PATH_NOT_ALLOWED", "outside allow_paths", "critical", "scope", normalized)
        )
    return findings


def _check_added_lines(change: FileChange, config: dict[str, Any], *, secrets_only: bool = False) -> list[Finding]:
    findings: list[Finding] = []
    trailing = 0
    has_start = any(CONFLICT_START.match(line) for _, line in change.added_lines)
    has_end = any(CONFLICT_END.match(line) for _, line in change.added_lines)
    for lineno, line in change.added_lines:
        findings.extend(scan_secrets(line, change.path, lineno))
        if secrets_only:
            continue
        if has_start and has_end and (CONFLICT_START.match(line) or CONFLICT_END.match(line)):
            findings.append(
                Finding("MERGE_CONFLICT_MARKER", "merge conflict marker committed", "critical", "scope", change.path, lineno, line[:20])
            )
        if trailing < 3 and line != line.rstrip(" \t") and line.strip():
            trailing += 1
            findings.append(
                Finding("TRAILING_WHITESPACE", "trailing whitespace", "minor", "anomaly", change.path, lineno)
            )
    return findings


def analyze(
    changes: list[FileChange],
    *,
    repo: str | Path,
    config: dict[str, Any],
    source: str,
    content_root: str | Path | None = None,
) -> DiffReport:
    findings: list[Finding] = []
    allow_paths = list(config.get("allow_paths", ["**"]))
    deny_paths = list(config.get("deny_paths", []))
    fixture_paths = list(config.get("fixture_paths", []))

    if not changes:
        findings.append(Finding("NO_CHANGES", "no changes to check", "major", "scope"))

    total_added = 0
    total_deleted = 0
    deleted_files = 0
    binary_files = 0
    fixture_files = 0
    largest = ("", 0)

    # The gate's own inputs are written by whoever is being checked, so they
    # can never be exempted as "fixtures": a single line in merge-gate.json
    # must not be able to silence the gate that reads it.
    config_file = normalize_path(str(config.get("_gate_config_file") or GATE_CONFIG_FILE))
    done_file = normalize_path(str(config.get("_gate_done_file") or config.get("done_line_file", "DONE.md")))
    protected = {config_file, GATE_CONFIG_FILE, done_file}

    for change in changes:
        total_added += change.added
        total_deleted += change.deleted
        if change.status == "deleted":
            deleted_files += 1
        if change.binary:
            binary_files += 1
        path_keys = {normalize_path(c) for c in (change.path, change.old_path or change.path) if c}
        if config_file in path_keys or GATE_CONFIG_FILE in path_keys:
            findings.append(
                Finding(
                    "GATE_CONFIG_CHANGED",
                    "gate configuration changed in this diff; a human must review the weaker gate",
                    "major",
                    "scope",
                    change.path,
                )
            )
        is_fixture = bool(
            fixture_paths
            and not (path_keys & protected)
            and match_any(change.path, fixture_paths)
            and match_any(change.path, allow_paths)
        )
        if is_fixture:
            fixture_files += 1
        else:
            for candidate in {change.path, change.old_path or change.path}:
                if candidate:
                    findings.extend(check_path(candidate, allow_paths, deny_paths))

        # Fixtures keep their intentional bad bytes, but secret scanning is
        # never switched off: a leaked key is a leaked key wherever it lives.
        findings.extend(_check_added_lines(change, config, secrets_only=is_fixture))

        if change.symlink:
            target = change.symlink_target or ""
            escapes = False
            if target:
                if os.path.isabs(target) or re.match(r"^[A-Za-z]:", target):
                    escapes = True
                else:
                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(change.path), target))
                    escapes = resolved == ".." or resolved.startswith("../")
            findings.append(
                Finding(
                    "SYMLINK_COMMITTED",
                    "symlink committed" + (" pointing outside the repository" if escapes else ""),
                    "critical" if escapes else "major",
                    "scope",
                    change.path,
                    evidence=target or None,
                )
            )
            continue

        data = read_content(change, repo, source, content_root=content_root)
        if data is not None:
            change.size = len(data)
            if b"\x00" in data[:8192] and not _has_utf16_or_32_bom(data):
                change.binary = True
            # Encoding is judged before "binary" can short-circuit it, so a
            # UTF-16 file reports ENCODING_UTF16 instead of BINARY_ADDED.
            findings.extend(check_encoding(data, change.path, config))
            if change.binary and _has_utf16_or_32_bom(data):
                decoded = decode_text(data)
                if decoded is not None:
                    for number, line in enumerate(decoded.splitlines(), start=1):
                        findings.extend(scan_secrets(line, change.path, number))
        if change.size is not None and change.size > largest[1]:
            largest = (change.path, change.size)
        if data is not None and change.binary and change.status in ("added", "modified"):
            findings.append(Finding("BINARY_ADDED", "binary file changed", "info", "anomaly", change.path, evidence=f"{change.size}B"))
        if change.size is not None:
            max_bytes = int(config.get("max_file_bytes", 1_048_576))
            block_bytes = int(config.get("max_file_bytes_block", 5_242_880))
            if change.size >= block_bytes:
                findings.append(
                    Finding("FILE_TOO_LARGE_BLOCK", f"file is {change.size} bytes (block limit {block_bytes})", "critical", "anomaly", change.path, evidence=str(change.size))
                )
            elif change.size >= max_bytes:
                findings.append(
                    Finding("FILE_TOO_LARGE", f"file is {change.size} bytes (warn limit {max_bytes})", "major", "anomaly", change.path, evidence=str(change.size))
                )

    changed_lines = total_added + total_deleted
    min_lines = int(config.get("deletion_ratio_min_lines", 40))
    ratio = float(config.get("deletion_ratio_warn", 0.6))
    if changed_lines >= min_lines and total_deleted / max(changed_lines, 1) >= ratio:
        findings.append(
            Finding(
                "DELETION_RATIO",
                f"deleted {total_deleted}/{changed_lines} changed lines ({total_deleted / changed_lines:.0%})",
                "major",
                "anomaly",
            )
        )
    total_files = len(changes)
    min_files = int(config.get("deleted_files_min_count", 3))
    files_ratio = float(config.get("deleted_files_ratio_warn", 0.4))
    if total_files >= min_files and deleted_files / max(total_files, 1) >= files_ratio:
        findings.append(
            Finding(
                "DELETED_FILES_RATIO",
                f"deleted {deleted_files}/{total_files} files ({deleted_files / total_files:.0%})",
                "major",
                "anomaly",
            )
        )
    max_added = int(config.get("max_added_lines", 5000))
    if total_added >= max_added:
        findings.append(
            Finding("ADDED_LINES_LARGE", f"{total_added} lines added (limit {max_added})", "major", "anomaly")
        )

    deduped: dict[tuple, Finding] = {}
    for finding in findings:
        key = (finding.code, finding.path, finding.line, finding.message, finding.evidence)
        deduped.setdefault(key, finding)

    stats = {
        "files": total_files,
        "added": total_added,
        "deleted": total_deleted,
        "deleted_files": deleted_files,
        "binary": binary_files,
        "fixtures": fixture_files,
        "largest": {"path": largest[0], "bytes": largest[1]} if largest[0] else None,
        "deletion_ratio": round(total_deleted / changed_lines, 4) if changed_lines else 0.0,
    }
    return DiffReport(source=source, changes=changes, findings=list(deduped.values()), stats=stats)
