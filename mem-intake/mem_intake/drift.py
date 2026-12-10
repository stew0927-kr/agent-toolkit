"""drift.py — 경로 봉인, 원문 읽기·해시, 인용 재탐색, 드리프트 판정, 고칠 목록."""
from __future__ import annotations

import hashlib
import stat
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Sequence

from .models import (
    FactView, Severity, SourceText, StoreError, add_days, canonical_json,
    normalize_for_quote, quote_in_text as _quote_in_text, to_kst,
)

DRIVE_RE = __import__("re").compile(r"^[A-Za-z]:")
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
CODES = ("DR701", "DR702", "DR703", "DR704", "DR705")


def is_reparse_point(p: Path) -> bool:
    try:
        st = p.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def resolve_root(root: Path | None) -> Path:
    p = Path(root or Path.cwd()).expanduser()
    if not p.exists():
        raise StoreError("MI-S001", f"root 없음: {p.name}")
    if not p.is_dir():
        raise StoreError("MI-S001", f"root가 디렉터리가 아닙니다: {p.name}")
    return p.resolve()


def _is_relative_to(child: Path, root: Path) -> bool:
    import os as _os
    try:
        return _os.path.commonpath([str(child), str(root)]) == str(root)
    except ValueError:
        return False


def resolve_input(root: Path, rel: str) -> Path:
    """후보가 준 출처 경로를 root 상대로 해석하고 봉인한다."""
    if isinstance(rel, str):
        rel = unicodedata.normalize("NFC", rel)
    if not rel or "\x00" in rel:
        raise StoreError("MI-S002", "빈 경로 또는 NUL", detail={"kind": "sealed"})
    if rel.startswith(("/", "\\")):
        raise StoreError("MI-S002", f"절대경로 거부: {rel}", detail={"kind": "sealed"})
    if DRIVE_RE.match(rel):
        raise StoreError("MI-S002", f"드라이브 경로 거부: {rel}", detail={"kind": "sealed"})
    if "://" in rel:
        raise StoreError("MI-S002", f"URL 거부: {rel}", detail={"kind": "sealed"})
    cur = root
    for part in PurePosixPath(rel.replace("\\", "/")).parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise StoreError("MI-S002", f"'..' 거부: {rel}", detail={"kind": "sealed"})
        cur = cur / part
        if is_reparse_point(cur):
            raise StoreError("MI-S003", f"심볼릭 링크/정션 거부: {rel}",
                             detail={"kind": "sealed"})
    target = cur
    if not _is_relative_to(target.resolve(), root.resolve()):
        raise StoreError("MI-S002", f"root 밖: {rel}", detail={"kind": "sealed"})
    if not target.exists():
        raise StoreError("MI-S002", f"없음: {rel}", detail={"kind": "missing"})
    try:
        st = target.lstat()
    except OSError as exc:
        raise StoreError("MI-S002", f"없음: {rel}", detail={"kind": "missing"}) from exc
    if stat.S_ISLNK(st.st_mode):
        raise StoreError("MI-S003", f"심볼릭 링크/정션 거부: {rel}",
                         detail={"kind": "sealed"})
    if stat.S_ISDIR(st.st_mode):
        raise StoreError("MI-S001", f"디렉터리: {rel}", detail={"kind": "not_a_file"})
    if not stat.S_ISREG(st.st_mode):
        # FIFO·소켓·장치 파일은 열면 블록되거나 무한 스트림이 된다(read_source 무한 대기).
        raise StoreError("MI-S002", f"일반 파일이 아닙니다: {rel}",
                         detail={"kind": "not_a_file"})
    return target


def canonical_source_bytes(raw: bytes, *, allow_cp949: bool = False) -> tuple[bytes, str]:
    """BOM 제거 → 디코딩 → 개행 통일 → NFC → UTF-8 재인코딩."""
    data = raw
    encoding = "utf-8"
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
        encoding = "utf-8-sig"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        if allow_cp949:
            try:
                text = data.decode("cp949")
                encoding = "cp949"
            except UnicodeDecodeError as exc:
                raise StoreError("MI-S002", "원문을 디코딩할 수 없습니다",
                                 detail={"kind": "unreadable"}) from exc
        else:
            raise StoreError("MI-S002", "원문이 UTF-8이 아닙니다",
                             detail={"kind": "unreadable"}) from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    return text.encode("utf-8"), encoding


def read_source(root: Path, rel: str, *, max_bytes: int,
                allow_cp949: bool = False) -> SourceText:
    root = Path(root)
    target = resolve_input(root, rel)
    try:
        st = target.lstat()
        size = st.st_size
        # TOCTOU(§10.10): 검증 후 링크·특수 파일로 바뀌지 않았는지 읽기 직전에 한 번 더 본다.
        if not stat.S_ISREG(st.st_mode) or is_reparse_point(target):
            raise StoreError("MI-S003", f"일반 파일이 아닙니다: {rel}",
                             detail={"kind": "sealed"})
    except StoreError:
        raise
    except OSError as exc:
        raise StoreError("MI-S002", f"원문을 읽을 수 없습니다: {rel}",
                         detail={"kind": "unreadable"}) from exc
    if size > int(max_bytes):
        raise StoreError("MI-S002", f"원문 {size:,}바이트 (상한 {int(max_bytes):,})",
                         detail={"kind": "too_large"})
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise StoreError("MI-S002", f"원문을 읽을 수 없습니다: {rel}",
                         detail={"kind": "unreadable"}) from exc
    data, encoding = canonical_source_bytes(raw, allow_cp949=allow_cp949)
    text = data.decode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    rel_posix = str(rel).replace("\\", "/")
    while rel_posix.startswith("./"):
        rel_posix = rel_posix[2:]
    return SourceText(path=unicodedata.normalize("NFC", rel_posix), text=text,
                      sha256=sha, bytes_=len(data),
                      line_count=len(text.splitlines()), encoding=encoding)


def quote_in_text(text: str, quote: str) -> bool:
    return _quote_in_text(text, quote)


def _line_offsets(text: str) -> tuple[list[str], list[int]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    norms = []
    offsets = []
    pos = 0
    for line in lines:
        norm = normalize_for_quote(line)
        offsets.append(pos)
        norms.append(norm)
        pos += len(norm) + 1
    return norms, offsets


def _fast_norm(text: str) -> str:
    """줄 수가 많은 원문의 **존재 여부만** 보는 값싼 정규화(C 속도).

    모든 공백 실행을 한 칸으로 접고 casefold한다 — `normalize_for_quote` 보다 약간
    **관대할 뿐**(유니코드 공백도 접는다) 거짓 음성을 만들지 않는다.
    """
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def locate_quote(text: str, quote: str, *, hint_line: int | None = None,
                 max_lines: int | None = None) -> tuple[bool, int | None]:
    """인용이 원문에 있는가 + 현재 줄 번호(1-based). 없으면 (False, None).

    줄 수가 `max_lines`를 넘는 원문은 줄마다 정규화 사본을 만들지 않는다(4M 빈 줄 =
    수백 MB·수 초). 그때는 **존재 여부만** 전체 정규화 문자열로 판정하고 줄 번호는
    생략한다 — 존재 판정은 더 관대해질 뿐(빈 줄을 건너뛰는 인용도 찾는다) 거짓
    `DR702`(BLOCK)를 만들지 않는다.
    """
    if not quote:
        return False, None
    if max_lines is not None and int(max_lines) > 0:
        if text.count("\n") + 1 > int(max_lines):
            return _fast_norm(quote) in _fast_norm(text), None
    norms, offsets = _line_offsets(text)
    joined = " ".join(norms)
    target = normalize_for_quote(quote)
    idx = joined.find(target)
    if idx < 0 and hint_line:
        lo = max(0, int(hint_line) - 21)
        hi = min(len(norms), int(hint_line) + 20)
        window_norms = norms[lo:hi]
        window = " ".join(window_norms)
        widx = window.find(target)
        if widx >= 0:
            base = len(" ".join(norms[:lo])) + (1 if lo else 0)
            idx = base + widx
    if idx < 0:
        return False, None
    line_no = 1
    for i, off in enumerate(offsets):
        if off <= idx:
            line_no = i + 1
        else:
            break
    return True, line_no


@dataclass(frozen=True, slots=True)
class DriftFinding:
    fact_id: str
    subject: str
    kind: str
    claim: str
    source_path: str
    recorded_sha: str
    current_sha: str | None
    code: str
    severity: Severity
    detail: str
    quote_present: bool | None
    action: str
    current_line: int | None = None
    declared_line: int | None = None

    def to_json(self) -> dict:
        return {"fact_id": self.fact_id, "subject": self.subject, "kind": self.kind,
                "claim": self.claim[:160], "source_path": self.source_path,
                "recorded_sha": self.recorded_sha, "current_sha": self.current_sha,
                "code": self.code, "severity": str(self.severity),
                "detail": self.detail, "quote_present": self.quote_present,
                "action": self.action, "current_line": self.current_line,
                "declared_line": self.declared_line}


_ACTION = {"DR701": "reverify", "DR702": "rewrite", "DR703": "restore",
           "DR704": "restore", "DR705": "reverify"}


def _severity(policy, code: str) -> Severity:
    mapping = {
        "DR701": policy.drift.changed_severity,
        "DR702": policy.drift.quote_gone_severity,
        "DR703": policy.drift.missing_severity,
        "DR704": policy.drift.unreadable_severity,
        "DR705": policy.drift.no_sha_severity,
    }
    return Severity(mapping[code])


def _make(fact: FactView, code: str, policy, *, current_sha: str | None,
          detail: str, quote_present: bool | None,
          current_line: int | None = None) -> DriftFinding:
    return DriftFinding(
        fact_id=fact.id, subject=fact.subject, kind=fact.kind,
        claim=fact.claim[:160], source_path=fact.source_path or "",
        recorded_sha=fact.source_sha256 or "", current_sha=current_sha,
        code=code, severity=_severity(policy, code), detail=detail,
        quote_present=quote_present, action=_ACTION[code],
        current_line=current_line, declared_line=fact.source_line)


def scan(facts: Sequence[FactView], *, root: Path, reader: Callable[[str], SourceText],
         policy, now: str, only: Sequence[str] = ()) -> tuple[DriftFinding, ...]:
    """fact 단위 판정. 같은 원문은 LRU 4개로 캐시한다."""
    only_set = {c for c in only if c}
    cache: OrderedDict[str, tuple[SourceText | None, StoreError | None]] = OrderedDict()

    def get(path: str):
        if path in cache:
            cache.move_to_end(path)
            return cache[path]
        try:
            value = (reader(path), None)
        except StoreError as exc:
            value = (None, exc)
        cache[path] = value
        if len(cache) > 4:
            cache.popitem(last=False)
        return value

    out: list[DriftFinding] = []
    for fact in facts:
        if not fact.source_path:
            continue
        if fact.source_sha256 is None:
            if only_set and "DR705" not in only_set:
                continue
            out.append(_make(fact, "DR705", policy, current_sha=None,
                             detail="사실에 source_sha256이 없습니다", quote_present=None))
            continue
        src, exc = get(fact.source_path)
        if exc is not None:
            kind = str(exc.detail.get("kind", "missing"))
            code = "DR704" if kind in ("unreadable", "too_large") else "DR703"
            if only_set and code not in only_set:
                continue
            out.append(_make(fact, code, policy, current_sha=None,
                             detail=f"원문을 읽을 수 없습니다 ({kind})", quote_present=None))
            continue
        if src is None:                              # pragma: no cover - 방어
            continue
        if src.sha256 == fact.source_sha256:
            continue
        present, line = (False, None)
        if fact.source_quote:
            present, line = locate_quote(src.text, fact.source_quote,
                                         hint_line=fact.source_line,
                                         max_lines=int(policy.drift.max_quote_scan_lines))
        code = "DR701" if (present or not fact.source_quote) else "DR702"
        if only_set and code not in only_set:
            continue
        detail = ("원문이 바뀌었지만 인용은 남아 있습니다" if code == "DR701"
                  else "원문이 바뀌었고 인용이 사라졌습니다")
        out.append(_make(fact, code, policy, current_sha=src.sha256,
                         detail=detail, quote_present=present, current_line=line))
    order = {"DR702": 0, "DR705": 1, "DR703": 2, "DR704": 3, "DR701": 4}
    out.sort(key=lambda f: (order.get(f.code, 9), f.source_path, f.fact_id))
    return tuple(out)


def render_fix_list(findings: Sequence[DriftFinding], *, now: str, policy,
                    truncated: bool, source_facts: int = 0) -> str:
    lines = ["# mem-intake drift — 고칠 목록", ""]
    lines.append(f"생성 {to_kst(now)} · 사실 {source_facts:,}건 중 {len(findings):,}건 · "
                 f"정책 {policy.name}@{policy.sha256[:8]}")
    lines.append("")
    lines.append("| # | 사실 | 주어 | 코드 | 심각도 | 원문 | 할 일 |")
    lines.append("|---|---|---|---|---|---|---|")
    acts = {"DR701": "다시 확인 → `intake --supersedes {id}`",
            "DR702": "인용이 사라짐 → 새 claim으로 대체하거나 `--retire`",
            "DR703": "원문 복원 → `drift --retire` 또는 파일 복구",
            "DR704": "읽기 문제 해결 → 권한·크기 확인",
            "DR705": "해시 없음 → `doctor` 확인 후 재입수"}
    for i, f in enumerate(findings, 1):
        where = f.source_path
        if f.declared_line:
            where += f" (L{f.declared_line}"
            where += f"→L{f.current_line})" if f.current_line else ")"
        elif f.current_line:
            where += f" (L{f.current_line})"
        lines.append(f"| {i} | {f.fact_id} | {f.subject} | {f.code} | {f.severity} | "
                     f"{where} | {acts[f.code].format(id=f.fact_id)} |")
    if truncated:
        lines.append("")
        lines.append("… 외 N건 (상한에 잘렸습니다)")
    for i, f in enumerate(findings[:10], 1):
        if f.code != "DR702":
            continue
        lines.append("")
        lines.append(f"## {i}번 상세 (DR702)")
        lines.append(f"- 기록 해시 `{(f.recorded_sha or '')[:8]}…` · "
                     f"현재 해시 `{(f.current_sha or '')[:8]}…`")
        if f.declared_line and f.current_line:
            lines.append(f"- 줄: 선언 L{f.declared_line} → 현재 L{f.current_line}")
        lines.append(f"- 인용 (원문에서 사라짐): {f.claim}")
        lines.append(f"- 제안: ① 지금 문장으로 새 사실을 넣고 `--supersedes {f.fact_id}` "
                     f"② 마감이 지났으면 `drift --retire`")
    lines.append("")
    return "\n".join(lines)


def reader_for(root: Path, *, max_bytes: int, allow_cp949: bool = False):
    root_p = Path(root)

    def read(rel: str) -> SourceText:
        return read_source(root_p, rel, max_bytes=max_bytes, allow_cp949=allow_cp949)
    return read
