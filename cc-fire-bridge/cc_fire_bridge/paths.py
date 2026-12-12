"""경로 봉인·루트 신원·저장소 HEAD (L2)."""

from __future__ import annotations

import os
import stat as _stat
import subprocess
from pathlib import Path

from .errors import CfbError
from .models import RepoInfo
from .text import sha256_hex

MAX_REL_PATH = 1024
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_IO_REPARSE_TAG_MOUNT_POINT = 0xA000000C
_HEX40 = set("0123456789abcdef")

# 테스트가 목킹할 수 있게 한 곳에 모은다.
_lstat = os.lstat


def canonical_root(raw: str | Path, *, base: Path | None = None) -> Path:
    p = Path(os.path.expanduser(str(raw)))
    if not p.is_absolute():
        p = (Path(base) if base is not None else Path.cwd()) / p
    return Path(os.path.realpath(os.path.abspath(str(p))))


def norm_key(path: Path | str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def root_id(root: Path) -> str:
    return sha256_hex(norm_key(root).encode("utf-8", "surrogateescape"))[:16]


def is_reparse_point(st: os.stat_result) -> bool:
    value = getattr(st, "st_file_attributes", 0)
    return bool((value or 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def is_junction(path: Path) -> bool:
    if hasattr(Path, "is_junction") and os.name == "nt":
        try:
            if Path(path).is_junction():
                return True
        except OSError:
            pass
    try:
        st = _lstat(path)
    except OSError:
        return False
    tag = getattr(st, "st_reparse_tag", 0) or 0
    if tag == _IO_REPARSE_TAG_MOUNT_POINT:
        return True
    return False


def is_link(path: Path) -> bool:
    try:
        st = _lstat(path)
    except OSError:
        return False
    if _stat.S_ISLNK(st.st_mode):
        return True
    if is_reparse_point(st):
        # 재분석 지점이면 정션 여부를 한 번 더 본다(파일 링크도 재분석 지점이다).
        return True
    return is_junction(path)


def link_reason(path: Path) -> str:
    try:
        st = _lstat(path)
    except OSError:
        return "none"
    if _stat.S_ISLNK(st.st_mode):
        return "symlink"
    if is_reparse_point(st) or is_junction(path):
        return "reparse"
    return "none"


def is_within(root: Path, target: Path) -> bool:
    rk = norm_key(root)
    tk = norm_key(target)
    if tk == rk:
        return True
    return tk.startswith(rk + os.sep)


def rel_posix(root: Path, target: Path) -> str:
    if not is_within(root, target):
        raise CfbError("CFB-E123", detail=f"{target} not within {root}")
    rel = os.path.relpath(norm_key(target), norm_key(root))
    return rel.replace(os.sep, "/") if os.sep != "/" else rel


def _ancestors(path: Path, stop: Path | None) -> list[Path]:
    out = []
    p = path
    stop_key = norm_key(stop) if stop is not None else None
    while True:
        out.append(p)
        parent = p.parent
        if parent == p:
            break
        if stop_key is not None and norm_key(parent) == stop_key:
            out.append(parent)
            break
        p = parent
    return out


def resolve_input(root: Path, raw: str | Path, *, must_exist: bool = True,
                  must_be_file: bool = False) -> Path:
    text = str(raw)
    if not text:
        raise CfbError("CFB-E101", detail="빈 경로")
    if len(text) > MAX_REL_PATH:
        raise CfbError("CFB-E110", detail=text[:80])
    if "\\" in text:
        raise CfbError("CFB-E123", detail=f"역슬래시 경로: {text[:80]}")
    if "\x00" in text:
        raise CfbError("CFB-E123", detail="NUL 포함 경로")
    p = Path(os.path.expanduser(text))
    if not p.is_absolute():
        p = Path(root) / p
    lexical = Path(os.path.abspath(str(p)))
    root_abs = Path(os.path.abspath(str(root)))
    # 봉인 먼저(존재 여부와 무관). 링크 해석 전 표기 기준으로 비교해,
    # 루트 안의 링크는 E119(링크 거절)로 돌려준다.
    lex_key = os.path.normcase(str(lexical))
    root_key = os.path.normcase(str(root_abs))
    if not (lex_key == root_key or lex_key.startswith(root_key + os.sep)):
        raise CfbError("CFB-E123", detail=text[:120])
    for anc in _ancestors(lexical, root_abs):
        if anc.exists() or anc.is_symlink():
            if link_reason(anc) != "none":
                raise CfbError("CFB-E119", detail=f"{anc}")
    if must_exist and not lexical.exists():
        raise CfbError("CFB-E101", detail=text[:120])
    if lexical.exists():
        if link_reason(lexical) != "none":
            raise CfbError("CFB-E119", detail=f"{lexical}")
        if must_be_file and not lexical.is_file():
            raise CfbError("CFB-E104", detail=f"파일이 아닙니다: {text[:120]}")
    return Path(os.path.normpath(str(lexical)))


def check_out_path(path: Path, *, allow_dir: bool = False,
                   forbid_within: Path | None = None) -> Path:
    p = Path(os.path.expanduser(str(path)))
    p = Path(os.path.abspath(str(p)))
    if len(str(p)) > MAX_REL_PATH:
        raise CfbError("CFB-E110", detail=str(p)[:80])
    if forbid_within is not None and is_within(forbid_within, p):
        raise CfbError("CFB-E109",
                       detail=f"저장소 안에 쓸 수 없습니다: {p} (저장소 밖 경로를 쓰세요)")
    for anc in _ancestors(p, None):
        if anc.exists() or anc.is_symlink():
            if link_reason(anc) != "none":
                raise CfbError("CFB-E119", detail=f"{anc}")
    if p.exists():
        if link_reason(p) != "none":
            raise CfbError("CFB-E119", detail=str(p))
        if p.is_dir() and not allow_dir:
            raise CfbError("CFB-E104", detail=f"파일 자리에 디렉터리: {p}")
        if not p.is_dir() and allow_dir:
            raise CfbError("CFB-E104", detail=f"디렉터리 자리에 파일: {p}")
    return p


def check_db_path(db: Path) -> Path:
    p = check_out_path(db)
    return p


def check_input_file(path: Path | str, *, must_exist: bool = True) -> Path:
    """파일 입력(--task) 봉인 — 경로 자체와 조상에 링크/정션이 있으면 거절한다.

    `--task`는 저장소 안 파일이 아니라 사용자가 건네는 계약 파일이라 루트
    포함 검사는 하지 않는다(절대 경로 사용을 막지 않는다). 대신 링크를 따라
    읽지 않는다(§15.4·§16.1). 판정은 `_lstat` 기준이다.
    """
    text = str(path)
    if not text:
        raise CfbError("CFB-E101", detail="빈 경로")
    if len(text) > MAX_REL_PATH:
        raise CfbError("CFB-E110", detail=text[:80])
    if "\x00" in text:
        raise CfbError("CFB-E123", detail="NUL 포함 경로")
    p = Path(os.path.abspath(os.path.expanduser(text)))
    for anc in _ancestors(p, None):
        if anc.exists() or anc.is_symlink():
            if link_reason(anc) != "none":
                raise CfbError("CFB-E119", detail=f"{anc}")
    if must_exist and not p.exists():
        raise CfbError("CFB-E101", detail=text[:120])
    if p.exists() and not p.is_file():
        raise CfbError("CFB-E104", detail=f"파일이 아닙니다: {text[:120]}")
    return p


def ensure_dir(path: Path) -> Path:
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{p}: {exc}")
    return p


def resolve_repo(raw: str | Path) -> RepoInfo:
    text = str(raw)
    p = Path(os.path.expanduser(text))
    p = Path(os.path.abspath(str(p)))
    if not p.exists():
        raise CfbError("CFB-E106", detail=text)
    if not p.is_dir():
        raise CfbError("CFB-E106", detail=f"디렉터리가 아닙니다: {text}")
    if link_reason(p) != "none":
        raise CfbError("CFB-E107", detail=text)
    real = Path(os.path.realpath(str(p)))
    head, source, dirty = resolve_repo_head(real)
    return RepoInfo(path=text, real=str(real), root_id=root_id(real),
                    head=head, dirty=dirty, head_source=source)


def resolve_repo_head(repo: Path) -> tuple[str, str, bool | None]:
    head = _head_via_git(repo)
    source = "git" if head else "none"
    if head is None:
        head = _head_via_files(repo)
        source = "files" if head else "none"
    dirty = _dirty_via_git(repo)
    return (head or ""), source, dirty


def _valid_hash(text: str) -> bool:
    text = text.strip().lower()
    return len(text) in (40, 64) and all(c in _HEX40 for c in text)


def _head_via_git(repo: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, timeout=10, check=False,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout[:200].decode("utf-8", errors="replace").strip()
    return out.lower() if _valid_hash(out) else None


def _dirty_via_git(repo: Path) -> bool | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True, timeout=10, check=False,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return bool(proc.stdout.strip())


def _read_text(path: Path, limit: int = 4096) -> str | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return None


def _resolve_ref(gitdir: Path, ref: str) -> str | None:
    ref_path = gitdir / ref.replace("/", os.sep)
    text = _read_text(ref_path)
    if text is not None:
        value = text.strip().lower()
        if _valid_hash(value):
            return value
    packed = _read_text(gitdir / "packed-refs")
    if packed:
        for line in packed.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("^"):
                continue
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref:
                value = parts[0].strip().lower()
                if _valid_hash(value):
                    return value
    return None


def _head_via_files(repo: Path) -> str | None:
    dotgit = repo / ".git"
    if dotgit.is_dir():
        gitdir = dotgit
    elif dotgit.is_file():
        text = _read_text(dotgit)
        if not text:
            return None
        first = text.splitlines()[0].strip()
        if not first.lower().startswith("gitdir:"):
            return None
        target = first[len("gitdir:"):].strip()
        gitdir = Path(os.path.expanduser(target))
        if not gitdir.is_absolute():
            gitdir = repo / gitdir
        gitdir = Path(os.path.abspath(str(gitdir)))
    else:
        return None
    head_text = _read_text(gitdir / "HEAD")
    if not head_text:
        return None
    line = head_text.splitlines()[0].strip()
    if line.startswith("ref:"):
        ref = line[4:].strip()
        return _resolve_ref(gitdir, ref)
    value = line.lower()
    return value if _valid_hash(value) else None
