"""테스트 지원 (top-level `import support`).

`python -m unittest discover -s tests`의 top-level이 `tests/`이므로 `from tests.support`를 쓰지 않는다.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Sequence

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from compaction_gate import cli, ledger as L, rules, verifier  # noqa: E402
from compaction_gate.models import (  # noqa: E402
    CheckOptions, LoopContext, Policy, Report, Severity, Slot, TermKind, Verdict,
    sha256_text,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture(*parts: str) -> Path:
    return FIXTURES.joinpath(*parts)


FILLER = "이 배경 문장은 길이를 채우기 위한 것이며 판정 값은 없습니다. "
INTRO = ("세션 목표는 compaction-gate 도구의 뼈대를 세우고 판정 규칙을 붙이는 일입니다. "
         "슬롯 파서를 먼저 만들고 토큰 추출기를 그 다음에 붙입니다. "
         "보호 브랜치에는 절대 force push 하지 마. "
         "리뷰는 두 사람이 확인합니다. ")
MONEY = "이번 작업에서 1,000원 2,000원 3,000원 4,000원 을 씁니다."
TAIL = "작업이 끝나면 결과를 정리합니다. 남은 잔여는 5,000원 입니다."


def _pad_to(parts: list[str], target: int) -> None:
    while sum(len(p) + 1 for p in parts) < target:
        parts.append(FILLER.strip())


def long_source() -> str:
    path = FIXTURES / "sources" / "long.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    parts = [INTRO.strip()]
    _pad_to(parts, 2_100)
    parts.append(MONEY)
    _pad_to(parts, 10_600)
    parts.append(TAIL)
    return "\n".join(parts)


GOOD_SUMMARY = """## GOAL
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

NO_TAIL_SUMMARY = GOOD_SUMMARY.replace(" 5,000원", "")


def _load_summary(name: str, fallback: str) -> str:
    path = FIXTURES / "summaries" / name
    return path.read_text(encoding="utf-8") if path.is_file() else fallback

def short_source() -> str:
    return (FIXTURES / "sources" / "short.txt").read_text(encoding="utf-8")


SHORT_SOURCE = ("기말 과제는 compaction-gate 구현이다. 보호 브랜치에는 절대 force push 하지 마. "
                "마감은 12/15 23:59 이고 예산은 3,000원이다. 리뷰는 두 사람이 확인한다.")

SHORT_SUMMARY = """## GOAL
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

# 픽스처 파일이 있으면 그것을 정본으로 읽는다(§12.3).
GOOD_SUMMARY = _load_summary("good-ko.md", GOOD_SUMMARY)
NO_TAIL_SUMMARY = GOOD_SUMMARY.replace(" 5,000원", "")
SHORT_SUMMARY = _load_summary("short.md", SHORT_SUMMARY)
SHORT_SOURCE = short_source()


class CliResult:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code = code
        self.out = out
        self.err = err

    @property
    def json(self) -> dict[str, Any]:
        return json.loads(self.out)

    def __repr__(self) -> str:  # pragma: no cover
        return f"CliResult(code={self.code}, out={self.out[:200]!r}, err={self.err[:200]!r})"


def run_cli(*argv: Any) -> CliResult:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as exc:  # pragma: no cover
            code = int(exc.code or 0)
    return CliResult(int(code), out.getvalue(), err.getvalue())


def write(path: Path, text: str, *, encoding: str = "utf-8",
          newline: str | None = "\n") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding=encoding, newline=newline) as fh:
        fh.write(text)
    return path


def write_bytes(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TempDir(unittest.TestCase):
    """각 테스트에 임시 디렉터리와 기본 정책을 준다."""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="cg-test-"))
        self.root = self._tmp
        self.policy = rules.load_policy()
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def path(self, name: str) -> Path:
        return self._tmp / name

    def files(self, source: str = SHORT_SOURCE, summary: str = SHORT_SUMMARY,
              prev: str | None = None) -> tuple[Path, Path, Path | None]:
        src = write(self._tmp / "source.txt", source)
        summ = write(self._tmp / "summary.md", summary)
        prv = write(self._tmp / "prev.md", prev) if prev is not None else None
        return src, summ, prv

    def report(self, source: str | None = None, summary: str | None = None,
               prev: str | None = None, *, policy: Policy | None = None,
               loop: LoopContext | None = None,
               options: CheckOptions | None = None) -> Report:
        return verifier.verify_summary(
            source if source is not None else SHORT_SOURCE,
            summary if summary is not None else SHORT_SUMMARY,
            prev, policy or self.policy,
            loop=loop or LoopContext.empty("t-session", 1), options=options,
            now="2026-12-11T00:00:00+09:00")

    def codes(self, report: Report) -> set[str]:
        return {f.code for f in report.findings}

    def ledger(self, name: str = "ledger.db") -> Path:
        db = self._tmp / name
        L.initialize(db, root=self._tmp, policy=self.policy,
                     now="2026-12-11T00:00:00+09:00")
        return db

    def check_cli(self, *extra: Any, source: str = SHORT_SOURCE,
                  summary: str = SHORT_SUMMARY, session: str = "t-cli") -> CliResult:
        src, summ, _ = self.files(source, summary)
        return run_cli("--root", self._tmp, "check", "--source", src,
                       "--summary", summ, "--session", session, *extra)


def summary_with(**slots: str) -> str:
    """슬롯 이름을 소문자 키로 받아 6슬롯 텍스트를 만든다. None이면 그 슬롯을 뺀다."""
    lines = []
    for name in ("goal", "constraints", "progress", "decisions", "open", "next"):
        body = slots.get(name, "")
        if body is None:
            continue
        lines.append(f"## {name.upper()}")
        for item in body.split("\n") if body else []:
            if item.strip():
                lines.append(f"- {item.strip()}")
    return "\n".join(lines) + "\n"


def block(codes: Sequence[str]) -> set[str]:
    return {c for c in codes}


def policy_with(patch: dict[str, Any]) -> Policy:
    base = rules.default_policy_data()
    merged = rules.merge_policy(base, patch)
    return rules.policy_from_mapping(merged, source="test")


def _meta(text: str, name: str, *, truncated: bool = False) -> Any:
    from compaction_gate.models import SourceMeta
    from compaction_gate.extractor import normalize
    return SourceMeta(path=name, abs_path=Path("/nonexistent") / name,
                      sha256=sha256_text(normalize(text)), chars=len(normalize(text)),
                      bytes_read=len(text.encode("utf-8")), truncated=truncated,
                      encoding="utf-8", warnings=(),
                      text=normalize(text), raw_text=text)


def run_check(source: str, summary: str, policy: Policy, *, prev: str | None = None,
              loop: LoopContext | None = None, options: CheckOptions | None = None,
              source_truncated: bool = False, session: str = "t-evid",
              seq: int = 1) -> Report:
    from compaction_gate.models import CheckInput
    inp = CheckInput(source=_meta(source, "source.txt", truncated=source_truncated),
                     summary=_meta(summary, "summary.md"),
                     prev=_meta(prev, "prev.md") if prev is not None else None,
                     policy=policy, loop=loop or LoopContext.empty(session, seq),
                     options=options or CheckOptions(),
                     now="2026-12-11T00:00:00+09:00")
    return verifier.check(inp)


def many_lines(total: int, unevidenced: int, filler_quote: str) -> str:
    """PROGRESS에 total줄(그중 unevidenced줄은 무관한 문장)을 만든다."""
    garble = "화성 기지 산소 농축 장치 가동 상태"
    lines = [filler_quote for _ in range(total - unevidenced)] + \
            [garble for _ in range(unevidenced)]
    return summary_with(goal="가", constraints="나",
                        progress="\n".join(lines), decisions="라",
                        open="마", next="바")
