"""경로 봉인·파일 열거·텍스트 정규화 (§6.3~§6.5, §13.9).

파일을 쓰지 않는다. 스캔 대상 트리에 쓰기 API가 없다.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import stat as stat_mod
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping, Sequence

from .errors import StoreError, ValidationError
from .models import (
    DEFAULT_MAX_DEPTH, DEFAULT_MAX_FILE_BYTES, DEFAULT_MAX_LINE_CHARS,
    ENV_DB, MAX_IGNORE_PATTERN_CHARS, MAX_IGNORE_PATTERNS, MAX_PATH_CHARS,
    FileKind, Line, Policy, ScanStats,
)

# --------------------------------------------------------------------------
# 제외 목록 (§6.2)
# --------------------------------------------------------------------------
EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", ".idea", ".vscode", "node_modules", "vendor",
    "third_party", "dist", "build", "__pycache__", ".venv", "venv", ".tox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".hobble",
})
TEST_DIRS = frozenset({"tests", "test", "evals", "fixtures", "examples", "testdata"})
SECRET_PATTERNS = (
    ".env", ".env.*", "*secret*", "*credential*", "*.pem", "*.key", "*.p12",
    "*.pfx", "id_rsa*", "id_ed25519*", "*.keystore", "*.jks", ".netrc",
    ".npmrc", ".pypirc", "credentials*.json", "service-account*.json",
    "*.db", "*.db-wal", "*.db-shm",
)
ALLOWED_EXTENSIONS = frozenset({
    ".md", ".markdown", ".mdc", ".txt", ".json", ".yaml", ".yml", ".toml",
})
SCRIPT_EXTENSIONS = frozenset({".py", ".sh", ".ps1", ".cmd", ".bat"})
CLAUDE_NAMES = frozenset({"claude.md", "agents.md", "gemini.md",
                          ".cursorrules", ".windsurfrules"})
CONFIG_EXTENSIONS = frozenset({".json", ".yaml", ".yml", ".toml"})
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


# --------------------------------------------------------------------------
# 봉인
# --------------------------------------------------------------------------
def resolve_root(raw: str | Path) -> Path:
    """expanduser → realpath → 존재/디렉터리 확인. 실패는 StoreError HA-S001."""
    path = Path(os.path.expanduser(str(raw)))
    try:
        real = Path(os.path.realpath(path))
    except OSError as exc:  # pragma: no cover - 방어
        raise StoreError(f"루트 경로를 해석할 수 없습니다: {path}", code="HA-S001") from exc
    if not real.exists():
        raise StoreError(f"루트가 없습니다: {real}", code="HA-S001",
                         hint="--root 경로를 확인하세요")
    if not real.is_dir():
        raise StoreError(f"루트가 디렉터리가 아닙니다: {real}", code="HA-S001")
    if not os.access(real, os.R_OK | os.X_OK):
        raise StoreError(f"루트에 접근할 수 없습니다: {real}", code="HA-S001")
    return real


def is_reparse(path: Path) -> bool:
    """심볼릭 링크 또는 Windows reparse point(정션 포함)인가."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except OSError:
        return False
    if os.name == "nt":
        return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def resolve_db_path(raw: str | None, root: Path, *,
                    env: Mapping[str, str] | None = None) -> Path:
    """원장 경로. 링크·reparse·비정규 파일은 거부한다(HA-S005)."""
    if raw:
        candidate = Path(os.path.expanduser(raw))
    else:
        env = env if env is not None else {}
        if env.get(ENV_DB):
            candidate = Path(os.path.expanduser(env[ENV_DB]))
        else:
            candidate = Path(root) / ".hobble" / "ledger.db"
    if not candidate.is_absolute():
        candidate = Path(os.path.abspath(candidate))
    # 부모가 링크면 realpath를 쓴다(HA-W009 경고 대상).
    parent = candidate.parent
    if parent.exists() and is_reparse(parent):
        try:
            candidate = Path(os.path.realpath(parent)) / candidate.name
        except OSError as exc:  # pragma: no cover
            raise StoreError(f"원장 부모 경로를 해석할 수 없습니다: {parent}",
                             code="HA-S005") from exc
    # `os.path.islink`를 먼저 본다: 끊어진(dangling) 링크는 `exists()`가 False라
    # 존재 검사 뒤에 끼워 넣으면 그대로 통과해 다른 파일로 쓰게 된다(HA-S005).
    if os.path.islink(candidate):
        raise StoreError(f"원장 경로가 링크입니다(끊어진 링크 포함): {candidate}",
                         code="HA-S005",
                         hint="링크가 아닌 경로를 --db로 지정하세요(우회 플래그 없음)")
    if candidate.exists():
        if is_reparse(candidate):
            raise StoreError(f"원장 경로가 링크/reparse point입니다: {candidate}",
                             code="HA-S005",
                             hint="링크가 아닌 경로를 --db로 지정하세요(우회 플래그 없음)")
        try:
            st = candidate.stat()
        except OSError as exc:
            raise StoreError(f"원장 경로를 볼 수 없습니다: {candidate}",
                             code="HA-S005") from exc
        if not stat_mod.S_ISREG(st.st_mode):
            raise StoreError(f"원장 경로가 일반 파일이 아닙니다: {candidate}",
                             code="HA-S005")
    return candidate


def is_within(path: Path, root: Path) -> bool:
    p = os.path.normcase(os.path.realpath(str(path)))
    r = os.path.normcase(os.path.realpath(str(root)))
    return p == r or p.startswith(r + os.sep)


def rel_posix(path: Path, root: Path) -> str:
    """root 기준 상대경로를 '/' 구분자로. '..'·절대·드라이브·'\\\\'는 ValueError."""
    try:
        rel = os.path.relpath(str(path), str(root))
    except ValueError as exc:
        raise ValueError(f"상대경로를 만들 수 없습니다: {path}") from exc
    rel = rel.replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        raise ValueError(f"루트 밖 경로: {rel}")
    if rel.startswith("/"):
        raise ValueError(f"절대경로: {rel}")
    if "\\" in rel:
        raise ValueError(f"역슬래시가 있는 경로: {rel}")
    if len(rel) >= 2 and rel[1] == ":":
        raise ValueError(f"드라이브 경로: {rel}")
    return rel


# --------------------------------------------------------------------------
# 분류·제외
# --------------------------------------------------------------------------
def classify(rel: str, name: str) -> FileKind:
    low_rel = "/" + rel.casefold().replace("\\", "/")
    low_name = name.casefold()
    ext = os.path.splitext(low_name)[1]
    if low_name in CLAUDE_NAMES or low_rel.endswith("/.github/copilot-instructions.md"):
        return FileKind.CLAUDE_MD
    if "/.claude/rules/" in low_rel or "/.cursor/rules/" in low_rel:
        if ext in (".md", ".mdc"):
            return FileKind.RULE
    if low_name == "skill.md":
        return FileKind.SKILL
    if "/.claude/agents/" in low_rel and ext == ".md":
        return FileKind.AGENT
    if low_name in ("settings.json", "settings.local.json") and "/.claude/" in low_rel:
        return FileKind.SETTINGS
    if low_name == "mcp.json":
        return FileKind.SETTINGS
    if any(tag in low_name for tag in ("agent", "harness", "workflow", "loop")) \
            and ext in CONFIG_EXTENSIONS:
        return FileKind.HARNESS_CFG
    if low_name in ("tools.json",) or (low_name.startswith("openapi") and ext == ".json"):
        return FileKind.TOOL_DEF
    if ext in SCRIPT_EXTENSIONS:
        return FileKind.SCRIPT
    return FileKind.OTHER


def guess_kind(rel: str) -> FileKind:
    return classify(rel, rel.rsplit("/", 1)[-1])


def _secret_match(name: str) -> bool:
    low = name.casefold()
    return any(fnmatch.fnmatchcase(low, pat.casefold()) for pat in SECRET_PATTERNS)


def exclusion_reason(rel: str, name: str, *, include_tests: bool = False) -> str | None:
    parts = rel.split("/")
    dirs = parts[:-1]
    for part in dirs:
        low = part.casefold()
        if low in EXCLUDED_DIRS:
            return "excluded"
        if low in TEST_DIRS and not include_tests:
            return "excluded"
    if _secret_match(name):
        return "excluded"
    return None


def load_ignore(root: Path, name: str = ".hobbleignore") -> tuple[str, ...]:
    path = Path(root) / name
    if not path.is_file():
        return ()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValidationError(f".hobbleignore를 읽을 수 없습니다: {path}",
                              code="HA-V007") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(".hobbleignore가 UTF-8이 아닙니다", code="HA-V007") from exc
    lines = text.splitlines()
    if len(lines) > MAX_IGNORE_PATTERNS:
        raise ValidationError(
            f".hobbleignore는 최대 {MAX_IGNORE_PATTERNS}줄입니다(현재 {len(lines)}줄)",
            code="HA-V007", hint="패턴을 줄이세요")
    patterns: list[str] = []
    for lineno, line in enumerate(lines, 1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if len(entry) > MAX_IGNORE_PATTERN_CHARS:
            raise ValidationError(f".hobbleignore {lineno}행이 너무 깁니다",
                                  code="HA-V007")
        if entry.startswith("/"):
            raise ValidationError(f".hobbleignore {lineno}행: 절대경로 패턴 금지",
                                  code="HA-V007")
        if ".." in entry:
            raise ValidationError(f".hobbleignore {lineno}행: '..' 금지",
                                  code="HA-V007")
        if "\\" in entry:
            raise ValidationError(f".hobbleignore {lineno}행: 역슬래시 금지",
                                  code="HA-V007")
        if len(entry) >= 2 and entry[1] == ":":
            raise ValidationError(f".hobbleignore {lineno}행: 드라이브 경로 금지",
                                  code="HA-V007")
        if entry.count("*") > 4:
            raise ValidationError(f".hobbleignore {lineno}행: '*'는 최대 4개입니다",
                                  code="HA-V007")
        patterns.append(entry)
    return tuple(patterns)


def ignore_hash(root: Path, name: str = ".hobbleignore") -> str:
    path = Path(root) / name
    if not path.is_file():
        return hashlib.sha256(b"").hexdigest()
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return hashlib.sha256(b"").hexdigest()


def is_ignored(rel: str, patterns: Sequence[str]) -> bool:
    low = rel.casefold()
    return any(fnmatch.fnmatchcase(low, pat.casefold()) for pat in patterns)


# --------------------------------------------------------------------------
# 열거
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ScannedFile:
    path: Path
    rel: str
    name: str
    kind: FileKind
    size: int
    dev: int
    ino: int


def _scope_match(rel: str, scope: Sequence[str]) -> bool:
    if not scope:
        return True
    low = rel.casefold()
    for pat in scope:
        p = pat.casefold().rstrip("/")
        if fnmatch.fnmatchcase(low, p) or low == p or low.startswith(p + "/"):
            return True
    return False


def _include_match(rel: str, include: Sequence[str]) -> bool:
    low = rel.casefold()
    return any(fnmatch.fnmatchcase(low, p.casefold()) for p in include)


def iter_files(root: Path, policy: Policy,
               stats: ScanStats) -> Iterator[ScannedFile]:
    root = Path(root)
    patterns = load_ignore(root, policy.ignore_file)
    stats.ignore_patterns = len(patterns)
    scope = tuple(policy.scope)
    include = tuple(policy.include)
    stats.partial_scan = bool(scope or include)
    visited: set[tuple[int, int]] = set()
    try:
        rstat = os.stat(root)
        visited.add((getattr(rstat, "st_dev", 0), getattr(rstat, "st_ino", 0)))
    except OSError as exc:
        raise StoreError(f"루트를 볼 수 없습니다: {root}", code="HA-S001") from exc

    def walk(directory: Path, depth: int) -> Iterator[ScannedFile]:
        if depth > policy.max_depth:
            stats.skip("depth")
            return
        try:
            entries = sorted(os.scandir(directory), key=lambda e: (e.name.casefold(), e.name))
        except OSError:
            stats.skip("unreadable")
            return
        for entry in entries:
            if stats.files_seen >= policy.max_files:
                stats.skip("count")
                return
            path = Path(entry.path)
            name = entry.name
            link = is_reparse(path)
            follow = policy.follow_symlinks
            try:
                is_dir = entry.is_dir(follow_symlinks=follow)
                is_file = entry.is_file(follow_symlinks=follow)
            except OSError:
                stats.skip("unreadable")
                continue
            if link and not follow:
                stats.files_seen += 1
                stats.skip("symlink_out")
                continue
            if link:
                if not is_within(path, root):
                    stats.files_seen += 1
                    stats.skip("symlink_out")
                    continue
            if is_dir:
                try:
                    st = os.stat(path)
                except OSError:
                    stats.skip("unreadable")
                    continue
                key = (getattr(st, "st_dev", 0), getattr(st, "st_ino", 0))
                if key in visited:
                    stats.skip("symlink_out")
                    continue
                visited.add(key)
                try:
                    rel_dir = rel_posix(path, root)
                except ValueError:
                    stats.skip("symlink_out")
                    continue
                if exclusion_reason(rel_dir + "/x", name,
                                    include_tests=policy.include_tests) is not None \
                        and not _include_match(rel_dir + "/", include):
                    stats.skip("excluded")
                    continue
                yield from walk(path, depth + 1)
                continue
            if not is_file:
                continue
            stats.files_seen += 1
            try:
                rel = rel_posix(path, root)
            except ValueError:
                stats.skip("symlink_out")
                continue
            if len(rel) > MAX_PATH_CHARS:
                stats.skip("long_path")
                continue
            if not _scope_match(rel, scope):
                stats.skip("scope")
                continue
            stats.files_observed += 1
            acc = getattr(stats, "_observed_acc", None)
            if acc is None:
                acc = set()
                setattr(stats, "_observed_acc", acc)
            acc.add(rel)
            if is_ignored(rel, patterns):
                stats.skip("ignored")
                continue
            kind = classify(rel, name)
            included = _include_match(rel, include)
            if exclusion_reason(rel, name, include_tests=policy.include_tests) is not None \
                    and not included:
                stats.skip("excluded")
                continue
            if kind in (FileKind.SCRIPT, FileKind.OTHER):
                if included and os.path.splitext(name.casefold())[1] in ALLOWED_EXTENSIONS:
                    kind = FileKind.CLAUDE_MD
                else:
                    stats.skip("not_surface")
                    continue
            ext = os.path.splitext(name.casefold())[1]
            if ext not in ALLOWED_EXTENSIONS:
                stats.skip("not_surface")
                continue
            try:
                st = os.stat(path)
            except OSError:
                stats.skip("unreadable")
                continue
            if st.st_size > policy.max_file_bytes:
                stats.skip("size")
                continue
            stats.surface_files += 1
            yield ScannedFile(path=path, rel=rel, name=name, kind=kind,
                              size=st.st_size,
                              dev=getattr(st, "st_dev", 0),
                              ino=getattr(st, "st_ino", 0))

    yield from walk(root, 0)


# --------------------------------------------------------------------------
# 읽기·정규화
# --------------------------------------------------------------------------
def normalize_text(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", text)


def read_text(path: Path, policy: Policy, stats: ScanStats,
              *, expected: tuple[int, int] | None = None) -> str | None:
    """파일을 읽어 정규화한다. 실패·skip은 stats에 계상하고 None을 돌려준다."""
    data: bytes | None = None
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        stats.skip("unreadable")
        return None
    except OSError:
        stats.skip("unreadable")
        return None
    try:
        st = os.fstat(fd)
        if expected is not None and (getattr(st, "st_dev", 0), getattr(st, "st_ino", 0)) != expected:
            stats.skip("unreadable")
            return None
        if st.st_size > policy.max_file_bytes:
            stats.skip("size")
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > policy.max_file_bytes:
                stats.skip("size")
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
    except OSError:
        stats.skip("unreadable")
        return None
    finally:
        os.close(fd)
    stats.bytes_read += len(data)
    if b"\x00" in data[:8192]:
        stats.skip("binary")
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if policy.allow_cp949:
            try:
                text = data.decode("cp949")
            except UnicodeDecodeError:
                stats.skip("encoding")
                return None
            stats.skip_reasons.setdefault("cp949", 0)
            stats.skip_reasons["cp949"] += 1
        else:
            stats.skip("encoding")
            return None
    return normalize_text(text)


def split_lines(text: str, max_line_chars: int, stats: ScanStats) -> list[Line]:
    raw = text.split("\n")
    if raw and raw[-1] == "":
        raw = raw[:-1]
    out: list[Line] = []
    for idx, line in enumerate(raw, 1):
        if len(line) > max_line_chars:
            out.append(Line(idx, line[:max_line_chars], True))
            stats.long_lines += 1
        else:
            out.append(Line(idx, line, False))
    return out
