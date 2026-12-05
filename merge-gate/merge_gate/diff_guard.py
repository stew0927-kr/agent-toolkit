"""Scope, encoding, secret, and anomaly guard over a unified diff."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigError
from .gitutils import GitError, cat_blob, run_git, split_range, staged_blob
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
            r"(?i)(?:api[_-]?key|apikey|secret|passwd|password|token|access[_-]?key)\b"
            r"\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"
        ),
        "credential-like assignment",
    ),
]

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
    """
    text = data.decode("utf-8", "surrogateescape")
    changes: list[FileChange] = []
    current: FileChange | None = None
    in_hunk = False
    new_lineno = 0

    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            current = FileChange(path="")
            changes.append(current)
            in_hunk = False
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
        elif raw.startswith("--- "):
            target = raw[4:].strip()
            if target == "/dev/null":
                if current.status == "modified":
                    current.status = "added"
            else:
                current.old_path = _strip_prefix(target)
                if not current.path:
                    current.path = current.old_path
            in_hunk = False
        elif raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                current.status = "deleted"
            else:
                current.path = _strip_prefix(target)
            in_hunk = False
        elif raw.startswith("Binary files ") or raw == "GIT binary patch":
            current.binary = True
            in_hunk = False
        elif raw.startswith("@@"):
            match = _HUNK_RE.match(raw)
            if match:
                new_lineno = int(match.group(3))
            in_hunk = True
        elif in_hunk:
            if raw.startswith("+"):
                current.added += 1
                current.added_lines.append((new_lineno, raw[1:]))
                new_lineno += 1
            elif raw.startswith("-"):
                current.deleted += 1
            elif raw.startswith(" "):
                new_lineno += 1
            # "\ No newline at end of file" and anything else: ignore

    for change in changes:
        if not change.path and change.old_path:
            change.path = change.old_path
    return [c for c in changes if c.path or c.old_path]


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------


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
        return parse_unified_diff(proc.stdout), "staged"

    if range_spec:
        left, right, three = split_range(range_spec)
        spec = f"{left}...{right}" if three else f"{left}..{right}"
        proc = run_git(["diff", *DIFF_FLAGS, spec], repo_path)
        return parse_unified_diff(proc.stdout), f"range:{spec}"

    if patch_path:
        patch_file = Path(patch_path)
        if not patch_file.is_file():
            raise ConfigError(f"patch file not found: {patch_file}")
        if patch_file.stat().st_size > max_patch:
            raise ConfigError(f"patch file too large ({patch_file.stat().st_size} bytes): {patch_file}")
        return parse_unified_diff(patch_file.read_bytes()), f"patch:{patch_file}"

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
        if not target.exists():
            change.status = "deleted"
            changes.append(change)
            continue
        tracked = run_git(["ls-files", "--error-unmatch", "--", rel.as_posix()], root, check=False)
        change.status = "modified" if tracked.returncode == 0 else "added"
        try:
            data = target.read_bytes()
        except OSError:
            data = b""
        change.size = len(data)
        if b"\x00" in data[:8192]:
            change.binary = True
        else:
            text = data.decode("utf-8", "surrogateescape")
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
    if change.status == "deleted":
        return None
    if source == "staged":
        return staged_blob(repo, change.path)
    if source.startswith("range:"):
        _, right, _three = split_range(source[len("range:") :])
        return cat_blob(repo, right, change.path)
    if source.startswith("patch:"):
        root = Path(content_root or Path(repo)).resolve()
        target = (root / change.path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return None
        return target.read_bytes() if target.is_file() else None
    if source.startswith("paths:"):
        target = Path(repo) / change.path
        return target.read_bytes() if target.is_file() else None
    return None


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _mask(secret: str) -> str:
    if len(secret) <= 8:
        return secret[:2] + "…"
    return f"{secret[:4]}…({len(secret)}자)"


def scan_secrets(text: str, path: str, lineno: int) -> list[Finding]:
    findings: list[Finding] = []
    if "pragma: allowlist secret" in text:
        return findings
    lower = text.lower()
    specific_matched = False
    findings: list[Finding] = []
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
    if not specific_matched:
        for code, severity, pattern, label in SECRET_PATTERNS:
            if code != "SECRET_GENERIC":
                continue
            for match in pattern.finditer(text):
                value = match.group(1)
                if any(marker in value.lower() for marker in PLACEHOLDERS):
                    continue
                if any(marker in lower for marker in PLACEHOLDERS):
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
    if normalized.startswith("/") or ".." in normalized.split("/"):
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


def _check_added_lines(change: FileChange, config: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    trailing = 0
    has_start = any(CONFLICT_START.match(line) for _, line in change.added_lines)
    has_end = any(CONFLICT_END.match(line) for _, line in change.added_lines)
    for lineno, line in change.added_lines:
        findings.extend(scan_secrets(line, change.path, lineno))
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

    for change in changes:
        total_added += change.added
        total_deleted += change.deleted
        if change.status == "deleted":
            deleted_files += 1
        if fixture_paths and match_any(change.path, fixture_paths):
            fixture_files += 1
            continue
        for candidate in {change.path, change.old_path or change.path}:
            if candidate:
                findings.extend(check_path(candidate, allow_paths, deny_paths))
        if change.binary:
            binary_files += 1
        findings.extend(_check_added_lines(change, config))

        data = read_content(change, repo, source, content_root=content_root)
        if data is not None:
            change.size = len(data)
            if b"\x00" in data[:8192]:
                change.binary = True
            else:
                findings.extend(check_encoding(data, change.path, config))
            if change.size > largest[1]:
                largest = (change.path, change.size)
            if change.binary and change.status in ("added", "modified"):
                findings.append(Finding("BINARY_ADDED", "binary file changed", "info", "anomaly", change.path, evidence=f"{change.size}B"))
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
