"""경로 봉인·열거·텍스트 읽기 (§3.4)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator, Sequence

from . import text as text_mod
from .errors import InputError
from .models import Limits, Skip, SkipReason, TextDoc

DEFAULT_EXCLUDE_NAMES = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".idea", ".vscode",
    ".duet-skill-sync", "duet-bundle", "reports",
})
DEFAULT_EXCLUDE_DIRS_IN_TESTS = frozenset({"tests", "fixtures", "evals", "examples"})
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
MAX_REL_PATH = 1024


def canonical_root(raw: str | Path) -> Path:
    try:
        path = Path(os.path.expanduser(str(raw)))
        path = Path(os.path.abspath(str(path)))
        path = Path(os.path.realpath(str(path)))
    except (OSError, ValueError) as exc:
        raise InputError("DSS-E001", detail=str(exc)) from exc
    return path


def root_id(root: Path) -> str:
    key = os.path.normcase(str(canonical_root(root)))
    return text_mod.sha256_hex(key.encode("utf-8"))[:16]


def norm_key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def is_reparse_point(st: os.stat_result) -> bool:
    if os.name != "nt":
        return False
    return bool((getattr(st, "st_file_attributes", 0) or 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def is_within(root: Path, target: Path) -> bool:
    try:
        root_key = norm_key(root)
        target_key = norm_key(target)
    except (OSError, ValueError):
        return False
    try:
        common = os.path.commonpath([root_key, target_key])
    except ValueError:
        return False
    return common == root_key


def rel_posix(root: Path, target: Path) -> str:
    if not is_within(root, target):
        raise InputError("DSS-E002", detail=str(target))
    # 판정은 norm_key(대소문자 무시)로, 표기는 **원문 그대로** 만든다(§5.1).
    # Windows 8.3 short path(RUNNER~1 vs runneradmin) 통일을 위해 realpath를 사용한다.
    root_real = os.path.realpath(os.path.abspath(str(root)))
    target_real = os.path.realpath(os.path.abspath(str(target)))
    try:
        rel = os.path.relpath(target_real, root_real)
    except ValueError as exc:  # 다른 드라이브
        raise InputError("DSS-E002", detail=str(target)) from exc
    rel = rel.replace(os.sep, "/").replace("\\", "/")
    if rel.startswith("/") or rel == "." or rel.startswith("../"):
        raise InputError("DSS-E002", detail=str(target))
    # POSIX에서 역슬래시는 **파일 이름의 일부**다. 위에서 구분자로 바꿨기 때문에
    # `a\..\..\x` 같은 이름이 상대 경로의 `..` 구간으로 둔갑할 수 있다 → 여기서 다시 막는다.
    if any(part in ("", ".", "..") for part in rel.split("/")):
        raise InputError("DSS-E002", detail=str(target))
    if len(rel) > MAX_REL_PATH:
        raise InputError("DSS-E010", detail=f"{len(rel)} chars")
    return rel


def resolve_input(root: Path, raw: str | Path, *, must_exist: bool = True) -> Path:
    try:
        candidate = Path(os.path.expanduser(str(raw)))
        if not candidate.is_absolute():
            candidate = Path(root) / candidate
        candidate = Path(os.path.realpath(os.path.abspath(str(candidate))))
    except (OSError, ValueError) as exc:
        raise InputError("DSS-E002", detail=str(exc)) from exc
    # 봉인이 먼저다: 루트 밖으로 나가는 경로는 존재 여부와 상관없이 E002다
    # (T1: `--scope ../../.ssh/id_rsa`처럼 없는 파일을 가리키는 탈출도 같게 다룬다).
    if not is_within(root, candidate):
        raise InputError("DSS-E002", detail=str(candidate))
    if must_exist and not candidate.exists():
        raise InputError("DSS-E001", detail=str(candidate))
    return candidate


def _is_link(path: Path) -> bool:
    try:
        st = os.lstat(str(path))
    except OSError:
        return False
    return path.is_symlink() or is_reparse_point(st)


def link_reason(path: Path) -> SkipReason:
    if path.is_symlink():
        return SkipReason.SYMLINK_OUT
    try:
        st = os.lstat(str(path))
    except OSError:
        return SkipReason.UNREADABLE
    if is_reparse_point(st):
        return SkipReason.REPARSE
    return SkipReason.SYMLINK_OUT


def check_out_path(path: Path, *, allow_dir: bool = False) -> Path:
    """사용자가 명시한 쓰기 경로(§13.2-6).

    루트 밖도 정상이다. 그러나 ① 대상이나 그 조상이 심볼릭 링크/정션이면 `DSS-E008`
    ② 기존 대상이 디렉터리인데 파일을 쓰려 하면 `DSS-E011`이다. 원자적 쓰기(`os.replace`)가
    링크를 따라가 남의 파일을 덮어쓰는 사고를 여기서 막는다.
    """
    try:
        target = Path(os.path.abspath(os.path.expanduser(str(path))))
    except (OSError, ValueError) as exc:
        raise InputError("DSS-E002", detail=str(exc)) from exc
    try:
        if target.exists() or target.is_symlink():
            if _is_link(target):
                raise InputError("DSS-E008", detail=str(target))
            if target.is_dir() and not allow_dir:
                raise InputError("DSS-E011", detail=str(target))
    except OSError as exc:  # pragma: no cover - 권한 없는 조상
        raise InputError("DSS-E009", detail=str(exc)) from exc
    probe = target if allow_dir else target.parent
    while True:
        try:
            if probe.exists() and _is_link(probe):
                raise InputError("DSS-E008", detail=str(probe))
        except OSError:  # pragma: no cover
            break
        if probe.parent == probe or probe == Path(probe.anchor):
            break
        probe = probe.parent
    return target


def check_db_path(db: Path) -> Path:
    db = Path(os.path.abspath(os.path.expanduser(str(db))))
    if db.exists():
        if _is_link(db):
            raise InputError("DSS-E008", detail=str(db))
        if db.is_dir():
            raise InputError("DSS-E011", detail=str(db))
    parent = db.parent
    probe = parent
    while True:
        if probe.exists() and _is_link(probe):
            raise InputError("DSS-E008", detail=str(probe))
        if probe.parent == probe or probe == Path(probe.anchor):
            break
        probe = probe.parent
    return db


def read_bytes_limited(path: Path, *, max_bytes: int) -> tuple[bytes, bool]:
    with open(path, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        return data[:max_bytes], True
    return data, False


def _excluded_name(name: str, *, include_tests: bool, is_dir: bool) -> bool:
    if name in DEFAULT_EXCLUDE_NAMES:
        return True
    if is_dir and not include_tests and name in DEFAULT_EXCLUDE_DIRS_IN_TESTS:
        return True
    return False


def iter_files(root: Path, *, include: Sequence[str] = (), exclude: Sequence[str] = (),
               limits: Limits = Limits(), follow_symlinks: bool = False
               ) -> Iterator[tuple[Path, str] | Skip]:
    """BFS(깊이 오름차순, 이름 casefold 정렬). (dev,ino) 방문 집합으로 순환 차단."""
    root = canonical_root(root)
    seen: set[tuple[int, int]] = set()
    queue: list[tuple[Path, int]] = [(root, 0)]
    produced = 0
    total = 0
    import fnmatch

    while queue:
        cur, depth = queue.pop(0)
        if depth > limits.max_depth:
            yield Skip(_safe_rel(root, cur), SkipReason.DEPTH, detail=str(depth))
            continue
        try:
            st = os.lstat(str(cur))
        except OSError:
            yield Skip(_safe_rel(root, cur), SkipReason.UNREADABLE)
            continue
        is_sym = cur.is_symlink()
        if (is_sym and (not follow_symlinks or not is_within(root, cur))) or (
            not is_sym and is_reparse_point(st)
        ):
            yield Skip(_safe_rel(root, cur), link_reason(cur))
            continue
        key = (st.st_dev, st.st_ino)
        if key in seen:
            continue
        seen.add(key)
        if cur.is_dir():
            try:
                entries = sorted(cur.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                yield Skip(_safe_rel(root, cur), SkipReason.UNREADABLE)
                continue
            for entry in entries:
                if _excluded_name(entry.name, include_tests=limits.include_tests,
                                  is_dir=entry.is_dir()):
                    continue
                queue.append((entry, depth + 1))
            continue
        rel = _safe_rel(root, cur)
        if include:
            hit = any(fnmatch.fnmatchcase(rel.casefold(), pat.casefold()) for pat in include)
            if not hit:
                continue
        if exclude:
            if any(fnmatch.fnmatchcase(rel.casefold(), pat.casefold()) for pat in exclude):
                continue
        produced += 1
        if produced > limits.max_files:
            yield Skip(rel, SkipReason.COUNT, detail=str(produced))
            continue
        total += st.st_size
        if st.st_size > limits.max_file_bytes:
            yield Skip(rel, SkipReason.SIZE, detail=str(st.st_size))
            continue
        if total > limits.max_total_bytes:
            yield Skip(rel, SkipReason.SIZE, detail="total")
            continue
        yield cur, rel


def _safe_rel(root: Path, path: Path) -> str:
    try:
        return rel_posix(root, path)
    except InputError:
        try:
            return path.name
        except OSError:  # pragma: no cover
            return "?"


def surface_candidates(root: Path, *, limits: Limits) -> list[Path]:
    root = canonical_root(root)
    out: list[Path] = []
    for name in ("CLAUDE.md", "AGENTS.md", "duet.yaml"):
        p = root / name
        if p.is_file():
            out.append(p)
    rules_dir = root / "rules"
    if rules_dir.is_dir():
        try:
            rule_files = sorted(rules_dir.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            rule_files = []
        n = 0
        for p in rule_files:
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            n += 1
            if n > limits.max_rule_files:
                break
            out.append(p)
    skills_root = root / ".claude" / "skills"
    if skills_root.is_dir():
        _collect_skills(skills_root, 1, out)
    return out


def _collect_skills(cur: Path, depth: int, out: list[Path]) -> None:
    if depth > 3:
        return
    try:
        entries = sorted(cur.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return
    for entry in entries:
        if entry.name in DEFAULT_EXCLUDE_NAMES:
            continue
        if entry.is_dir():
            skill_md = entry / "SKILL.md"
            if skill_md.is_file():
                out.append(skill_md)
            _collect_skills(entry, depth + 1, out)


def iter_surface(root: Path, *, limits: Limits, include: Sequence[str] = (),
                 scope: Sequence[str] = ()
                 ) -> tuple[tuple[TextDoc, ...], tuple[Skip, ...]]:
    """CLAUDE.md·AGENTS.md·.claude/skills/**/SKILL.md·rules/*.md·duet.yaml 만 읽는다.

    `scope`는 읽을 대상을 좁힌다. 각 값은 `resolve_input`을 거쳐 **루트 안으로 봉인**된다
    (T1: `--scope ../../.ssh/id_rsa` → `DSS-E002`). 범위 밖 파일은 **열지 않는다**.
    """
    root = canonical_root(root)
    if not root.exists() or not root.is_dir():
        raise InputError("DSS-E001", detail=str(root))
    docs: list[TextDoc] = []
    skips: list[Skip] = []
    seen_keys: dict[str, str] = {}
    total = 0
    max_skills = 0
    scan = surface_candidates(root, limits=limits)
    if scope:
        allowed = [resolve_input(root, raw) for raw in scope]
        scoped = [path for path in scan if any(is_within(item, path) for item in allowed)]
        scan = scoped
        if not scan:
            raise InputError("DSS-E012",
                             detail="scope: " + ", ".join(str(s)[:80] for s in scope))
    if include:
        seen = {norm_key(p) for p in scan}
        for pat in include:
            import fnmatch
            for path, rel in _iter_matching(root, pat, limits=limits):
                if norm_key(path) not in seen:
                    seen.add(norm_key(path))
                    scan.append(path)
    for path in scan:
        rel = _safe_rel(root, path)
        if len(rel) > MAX_REL_PATH:
            skips.append(Skip(rel, SkipReason.LONG_PATH, detail=str(len(rel))))
            continue
        if _is_link(path):
            skips.append(Skip(rel, link_reason(path)))
            continue
        if not is_within(root, path):
            skips.append(Skip(rel, SkipReason.SYMLINK_OUT))
            continue
        key = os.path.normcase(os.path.abspath(str(path)))
        if key in seen_keys:
            skips.append(Skip(rel, SkipReason.DUPLICATE_NAME, detail=seen_keys[key]))
            continue
        seen_keys[key] = rel
        try:
            data, truncated = read_bytes_limited(path, max_bytes=limits.max_file_bytes)
        except OSError:
            skips.append(Skip(rel, SkipReason.UNREADABLE))
            continue
        if truncated:
            skips.append(Skip(rel, SkipReason.SIZE, detail="truncated"))
            continue
        if b"\x00" in data[:8192]:
            skips.append(Skip(rel, SkipReason.BINARY))
            continue
        total += len(data)
        if total > limits.max_total_bytes:
            skips.append(Skip(rel, SkipReason.SIZE, detail="total"))
            continue
        if rel.startswith(".claude/skills/"):
            max_skills += 1
            if max_skills > limits.max_skills:
                skips.append(Skip(rel, SkipReason.COUNT, detail="skills"))
                continue
        try:
            doc = build_text_doc(rel, data, limits=limits)
        except InputError:
            skips.append(Skip(rel, SkipReason.ENCODING))
            continue
        if re_truncated(doc):
            skips.append(Skip(rel, SkipReason.LINE_TOO_LONG))
        docs.append(doc)
    docs.sort(key=lambda d: d.rel_path)
    skips.sort(key=lambda s: (str(s.reason), s.rel_path))
    return tuple(docs), tuple(skips)


def re_truncated(doc: TextDoc) -> bool:
    return any(line.endswith("…[truncated]") for line in doc.lines)


def _iter_matching(root: Path, pattern: str, *, limits: Limits | None = None
                   ) -> Iterator[tuple[Path, str]]:
    import fnmatch
    # `--include`도 자원 상한·`--include-tests`와 같은 열거 규칙을 써야 한다.
    for item in iter_files(root, limits=limits or Limits()):
        if isinstance(item, Skip):
            continue
        path, rel = item
        if fnmatch.fnmatchcase(rel.casefold(), pattern.casefold()):
            yield path, rel


def build_text_doc(rel: str, data: bytes, *, limits: Limits) -> TextDoc:
    text, encoding, had_bom = text_mod.decode_bytes(
        data, allow_cp949=limits.allow_cp949)
    eol = text_mod.detect_eol(text)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = text_mod.normalize_text(normalized)
    parts = normalized.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    lines: list[str] = []
    for line in parts:
        if len(line) > limits.max_line_chars:
            lines.append(line[: limits.max_line_chars] + "…[truncated]")
        else:
            lines.append(line)
    body = "\n".join(lines)
    return TextDoc(
        rel_path=rel,
        data=data,
        text=body,
        sha256=text_mod.sha256_hex(data),
        norm_sha256=text_mod.sha256_hex(body),
        encoding=encoding,
        had_bom=had_bom,
        eol=eol,
        bytes_len=len(data),
        lines=tuple(lines),
    )
