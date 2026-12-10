"""selftest S01~S10 — 임시 디렉터리 안에서만 동작한다."""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from . import ledger as L
from .extractor import parse_slots
from .models import (
    CheckOptions, Evidence, LoopContext, Policy, Slot, TermKind, Verdict,
)
from .rules import load_policy
from .verifier import verify_summary

_TOOL_VERSION = "0.1.0"

FILLER = "이 배경 문장은 길이를 채우기 위한 것이며 판정 값은 없습니다. "
INTRO = ("세션 목표는 compaction-gate 도구의 뼈대를 세우고 판정 규칙을 붙이는 일입니다. "
         "슬롯 파서를 먼저 만들고 토큰 추출기를 그 다음에 붙입니다. "
         "보호 브랜치에는 절대 force push 하지 마. "
         "리뷰는 두 사람이 확인합니다. ")
MONEY = "이번 작업에서 1,000원 2,000원 3,000원 4,000원 을 씁니다."
TAIL = "작업이 끝나면 결과를 정리합니다. 남은 잔여는 5,000원 입니다."


def _pad_to(parts: list[str], target: int) -> int:
    while sum(len(p) + 1 for p in parts) < target:
        parts.append(FILLER.strip())
    return sum(len(p) + 1 for p in parts)


def long_source() -> str:
    """머리 2,000자 + (보호되지 않는) 중간 금액 4개 + 꼬리 금액 1개."""
    parts = [INTRO.strip()]
    _pad_to(parts, 2_100)
    parts.append(MONEY)
    _pad_to(parts, 10_600)
    parts.append(TAIL)
    return "\n".join(parts)


SUMMARY_ALL = """## GOAL
- 세션 목표는 compaction-gate 도구의 뼈대를 세우고 판정 규칙을 붙이는 일
- 판정 규칙을 붙이는 일
## CONSTRAINTS
- 보호 브랜치에는 force push 하지 마
- 리뷰는 두 사람이 확인
## PROGRESS
- 슬롯 파서를 먼저 만들고 토큰 추출기를 붙임
- 이번 작업에서 1,000원 2,000원 3,000원 4,000원 5,000원 을 씁니다
## DECISIONS
- 슬롯 파서를 먼저 만들기로 함
## OPEN
- 일정 미정
## NEXT
- 결과를 정리해 보고
"""

SUMMARY_NO_TAIL = SUMMARY_ALL.replace(" 5,000원", "")


def short_source() -> str:
    return ("기말 과제는 compaction-gate 구현이다. 보호 브랜치에는 절대 force push 하지 마. "
            "마감은 12/15 23:59 이고 예산은 3,000원이다. 리뷰는 두 사람이 확인한다.")


SUMMARY_SHORT = """## GOAL
- 기말 과제는 compaction-gate 구현
## CONSTRAINTS
- 보호 브랜치에는 force push 하지 마
## PROGRESS
- 예산은 3,000원
## DECISIONS
- 마감은 12/15 23:59
## OPEN
- 없음
## NEXT
- 리뷰 확인
"""

PREV_SCRATCH = """## GOAL
- 이전 목표
## CONSTRAINTS
- 배포 전 테스트 필수
## PROGRESS
- 진행
## DECISIONS
- A안 채택
- B안 폐기
- 12/13 배포 확정
## OPEN
- 리뷰 일정 미정
## NEXT
- 결과를 정리해 보고
"""

SCRATCH_SUMMARY = """## GOAL
- 세션 목표는 compaction-gate 도구의 뼈대를 세우고 판정 규칙을 붙이는 일
- 판정 규칙을 붙이는 일
## CONSTRAINTS
- 보호 브랜치에는 force push 하지 마
- 리뷰는 두 사람이 확인
## PROGRESS
- 슬롯 파서를 먼저 만들고 토큰 추출기를 붙임
- 이번 작업에서 1,000원 2,000원 3,000원 4,000원 5,000원 을 씁니다
## DECISIONS
- 없음
## OPEN
- 확인 필요
## NEXT
- 결과를 정리해 보고
"""


@dataclass(frozen=True, slots=True)
class SelftestCase:
    id: str
    title: str
    ok: bool
    detail: str = ""


def _codes(report) -> set[str]:
    return {f.code for f in report.findings}


def _record(db: Path, report, policy: Policy, session: str, seq: int,
            source: str, summary: str, root: Path, *, prev_text: str | None = None
            ) -> L.RecordResult:
    slots = []
    for row in report.slots_data:
        slot_name, line_no, kind, text, digest, evidence, ref = row
        store = Slot(slot_name) in policy.privacy.store_text_slots
        slots.append(L.SlotRecord(slot=Slot(slot_name), line_no=int(line_no),
                                  kind=str(kind), text=text if store else "",
                                  text_stored=store, text_sha256=digest,
                                  evidence=Evidence(evidence), evidence_ref=ref))
    terms = [L.TermRecord(origin=str(o), kind=TermKind(k), value=str(v), raw=str(r),
                          occurrences=int(c), protected=bool(p))
             for o, k, v, r, c, p in report.terms_data]
    from .models import sha256_text
    src_meta = L.SourceMeta if hasattr(L, "SourceMeta") else None
    from .models import SourceMeta
    src = SourceMeta(path="source.txt", abs_path=root / "source.txt",
                     sha256=sha256_text(source), chars=len(source),
                     bytes_read=len(source.encode("utf-8")), truncated=False,
                     encoding="utf-8", text=source)
    summ = SourceMeta(path="summary.md", abs_path=root / "summary.md",
                      sha256=sha256_text(summary), chars=len(summary),
                      bytes_read=len(summary.encode("utf-8")), truncated=False,
                      encoding="utf-8", text=summary)
    prev_sha = None
    if prev_text is not None:
        prev_sha = sha256_text(prev_text)
    return L.record_run(db, report=report, policy=policy, session_id=session,
                        seq=seq, parent_id=None, root=root, source=src, summary=summ,
                        prev_sha=prev_sha, prev_decisions=0, slots=slots, terms=terms,
                        overrides=[], args={}, elapsed_ms=0)


def run_selftest(*, keep: bool = False, inject_failure: bool = False
                 ) -> tuple[SelftestCase, ...]:
    tmp = Path(tempfile.mkdtemp(prefix="cg-selftest-"))
    cases: list[SelftestCase] = []
    policy = load_policy()

    def add(cid: str, title: str, ok: bool, detail: str = "") -> None:
        cases.append(SelftestCase(cid, title, ok, detail))

    try:
        root = tmp / "root"
        root.mkdir(parents=True, exist_ok=True)
        db = tmp / "ledger.db"
        source = long_source()
        summary_all = SUMMARY_ALL
        summary_no_tail = SUMMARY_NO_TAIL

        # S01 init
        init = L.initialize(db, root=root, policy=policy)
        with L.connect(db, mode="ro") as con:
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            views = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='view'")}
            audit = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            user_version = con.execute("PRAGMA user_version").fetchone()[0]
        ok = (init.created and all(t in tables for t in L.TABLE_NAMES)
              and all(v in views for v in L.VIEW_NAMES)
              and user_version == 1 and audit >= 1)
        # 연결이 모두 닫혔는지 확인한다: Windows에서는 열린 핸들이 하나라도 있으면
        # DB 파일 삭제가 PermissionError로 실패한다(계약 §10.3 자체 검증).
        handle_ok = True
        delete_error = ""
        try:
            for suffix in ("", "-wal", "-shm"):
                leftover = Path(str(db) + suffix)
                if leftover.exists():
                    os.unlink(leftover)
            L.initialize(db, root=root, policy=policy)
        except OSError as exc:
            handle_ok = False
            delete_error = str(exc)
        ok = ok and handle_ok
        add("S01", "init — 표 9·뷰 3·user_version=1·audit·핸들 반환", ok,
            "" if ok else (delete_error or
                          f"tables={len(tables)} views={len(views)} audit={audit}"))

        # S02 좋은 요약 PASS
        report = verify_summary(source, summary_all, None, policy,
                                loop=LoopContext.empty("s-basic", 1))
        ok = report.verdict is Verdict.PASS and not report.findings
        add("S02", "좋은 요약 → PASS", ok,
            "" if ok else f"{report.verdict} {sorted(_codes(report))}")

        # S03 금액 소실
        report = verify_summary(source, summary_no_tail, None, policy,
                                loop=LoopContext.empty("s-basic", 1))
        codes = _codes(report)
        ok = "C005" in codes and report.exit_code == 20
        if inject_failure:
            ok = not ok
        add("S03", "금액 소실 → C005 BLOCK", ok,
            f"codes={sorted(codes)}" if not ok else "")

        # S04 환각 인용
        bad = summary_all.replace(
            "- 결과를 정리해 보고",
            "- 결과를 정리해 보고 \"이 문장은 원문에 없는 인용입니다\"")
        report = verify_summary(source, bad, None, policy,
                                loop=LoopContext.empty("s-basic", 1))
        ok = "C017" in _codes(report)
        add("S04", "환각 인용 → C017 BLOCK", ok, "" if ok else compact(report))

        # S05 금지 규칙 소실
        bad = summary_all.replace("- 보호 브랜치에는 force push 하지 마\n", "")
        report = verify_summary(source, bad, None, policy,
                                loop=LoopContext.empty("s-basic", 1))
        ok = "C012" in _codes(report)
        add("S05", "금지 규칙 소실 → C012 BLOCK", ok, "" if ok else compact(report))

        # S06 극성 반전
        bad = summary_all.replace("- 보호 브랜치에는 force push 하지 마",
                                  "- 보호 브랜치에는 force push 허용")
        report = verify_summary(source, bad, None, policy,
                                loop=LoopContext.empty("s-basic", 1))
        ok = "C013" in _codes(report)
        add("S06", "극성 반전 → C013 BLOCK", ok, "" if ok else compact(report))

        # S07 from-scratch
        prev_text = PREV_SCRATCH
        scratch = SCRATCH_SUMMARY
        report = verify_summary(source, scratch, prev_text, policy,
                                loop=LoopContext.empty("s-scratch", 1))
        ok = "C021" in _codes(report) and (report.carry_ratio or 0) == 0
        add("S07", "from-scratch → C021 BLOCK", ok, "" if ok else compact(report))

        # S08 루프(seq 3 · 동일 요약)
        loop = LoopContext(session_id="s-loop", seq=3, consecutive=3, lineage_depth=1,
                           prev_summary_sha256=__import__("hashlib").sha256(
                               summary_all.encode()).hexdigest(),
                           prev_text=summary_all)
        report = verify_summary(source, summary_all, summary_all, policy, loop=loop)
        codes = _codes(report)
        ok = "C022" in codes and "C023" in codes
        add("S08", "루프(seq 3·동일 요약) → C022+C023", ok, "" if ok else sorted(codes))

        # S09 멱등·체인
        report = verify_summary(source, summary_all, None, policy,
                                loop=LoopContext.empty("s-idem", 1))
        first = _record(db, report, policy, "s-idem", 1, source, summary_all, root)
        report2 = verify_summary(source, summary_all, None, policy,
                                 loop=LoopContext.empty("s-idem", 1))
        second = _record(db, report2, policy, "s-idem", 1, source, summary_all, root)
        chain = L.verify_chain(db, full=True)
        ok = first.recorded and second.unchanged and chain.ok
        add("S09", "멱등(unchanged)·체인 ok", ok,
            "" if ok else f"first={first.recorded} second={second.unchanged} "
                          f"chain={chain.reason}")

        # S10 정책 오버라이드
        tweaked = load_policy(overrides=["loss.protect_tail_chars=0"])
        report = verify_summary(source, summary_no_tail, None, tweaked,
                                loop=LoopContext.empty("s-basic", 1))
        ok = report.verdict is Verdict.PASS and "C005" not in _codes(report)
        add("S10", "정책 오버라이드(tail=0) → PASS", ok, "" if ok else compact(report))

        return tuple(cases)
    finally:
        if keep:
            print(f"selftest 임시 경로: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


def compact(report) -> str:
    return (f"{report.verdict} codes={sorted({f.code for f in report.findings})} "
            f"ratio={report.ratio}")


def selftest_exit(cases: Sequence[SelftestCase]) -> int:
    return 0 if all(c.ok for c in cases) else 1
