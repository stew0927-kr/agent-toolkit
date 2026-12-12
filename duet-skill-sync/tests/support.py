"""테스트 공용 도구: run_cli()·임시 루트·픽스처 작성기."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Mapping, Sequence

from duet_skill_sync import linter, models, parser, paths

NOW = 1765580400
TMP_ROOTS: list[Path] = []

GOOD_CLAUDE = """# 운영 규칙

## 규칙
- 보고는 바뀐 것 / 막힌 것 / 내 결정이 필요한 것 3줄로 한다. 항목은 5개를 넘기지 않는다.
- 바뀐 것이 없으면 "변화 없음" 한 줄로 끝낸다.

## 보고
- 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙인다.

## 증거
- 출처가 없으면 '미확인'으로 쓴다. 태스크가 사라진 것은 완료가 아니다.
"""

GOOD_REFUSALS = """# 거부 목록

- 메일·메시지·슬랙을 내 승인 없이 보내지 않는다.
- 결제·구매·예약 확정을 하지 않는다.
- 파일을 삭제하거나 덮어쓰지 않는다.
- 저장소에 푸시하거나 PR을 머지하지 않는다.
- SNS에 게시·댓글·좋아요를 하지 않는다.
- 계약에 서명하지 않는다.
"""

GOOD_APPROVALS = """# 승인 목록

- PR 코멘트는 초안까지만 만들고 발송은 내 승인 후에 한다.
"""

GOOD_SKILL = """---
name: ops-status
description: 관제 채널의 아침 상태 3줄 (CI 실패·PR 리뷰 요청·고착만)
done_when: "3줄 + 결정 필요 최대 3개, 각 항목에 링크"
brief_length: 3
cadence: daily 08:00
requires_approval: send
cite_sources: true
default_action: draft
---

# 관제 상태

## 언제 쓰나
매일 아침 1회. 아래 중 하나가 있을 때만 알린다: CI 실패 / PR 리뷰 요청 / 3일 이상 고착.

## 입력 범위
- GitHub `stew0927-kr/*`의 열린 PR과 최근 CI 결과

## 하는 일
1. CI 실패만 모아 파일·잡 이름을 적는다.
2. 리뷰 요청이 온 PR을 적는다.
3. 3일 이상 움직이지 않은 PR을 적는다.

## 산출물
- 형식: 3줄 + 결정 필요 항목(최대 3개)
- 상한: 3줄, 항목 3개

## 완료 기준
각 항목에 PR 링크가 붙어 있고, 없으면 '미확인'으로 표시되어 있다.

## 하지 않는 일
- 코드 수정, 푸시, 머지, 리뷰 승인
- PR 코멘트 발송(초안만)
"""

GOOD_SKILL_2 = """---
name: weekly-digest
description: 주간 학습 정리 (마감 표 7일 이내만)
done_when: "마감 표, 7줄 이내, 각 행에 D-day"
brief_length: 7
cadence: weekly fri 15:00
requires_approval: send
cite_sources: true
default_action: draft
---

# 주간 학습 정리

## 언제 쓰나
매주 금요일 1회. 마감이 7일 안에 들어온 항목만.

## 입력 범위
- 학교 메일 읽기에서 마감 공지만

## 하는 일
1. 마감 공지를 표로 모은다.
2. D-day 순으로 정렬한다.

## 산출물
- 형식: 마감 표(항목·D-day·다음 행동)
- 상한: 7줄

## 완료 기준
각 행에 D-day가 숫자로 적혀 있다.

## 하지 않는 일
- LMS 제출 클릭
"""

GOOD_DUET = """version: 1

memory:
  max_lines: 12
  max_chars: 1200
  sections: [refusals, reporting, evidence]

channels:
  - name: 관제
    purpose: control-room·agent-toolkit 운영 상태와 PR·CI
    sources: [GitHub stew0927-kr/*, agent-toolkit CI 결과]
    cadence: daily 08:00
    output: 3줄 + 결정 필요 1~3개
    skills: [ops-status]
    refusal: [메일 발송, 저장소 푸시, PR 머지]
    approvals: [PR 코멘트 초안]
  - name: 학업
    purpose: 학업·CAMPO 마감 추적
    sources: [캘린더, 학교 메일 읽기]
    cadence: daily 08:00
    output: 마감 표, 7줄 이내
    skills: [weekly-digest]
    refusal: [팀원에게 메시지 발송, LMS 제출 클릭]
    approvals: [답장 초안]
"""

BASE_CLAUDE = """# 운영 규칙

## 규칙
- 보고는 바뀐 것 / 막힌 것 / 내 결정이 필요한 것 순서로 쓴다.
"""

BASE_REFUSALS = """# 거부 목록

- 메일을 내 승인 없이 보내지 않는다.
- 결제를 하지 않는다.
- 파일을 삭제하지 않는다.
- 저장소에 푸시하지 않는다.
- SNS에 게시하지 않는다.
- 계약에 서명하지 않는다.
"""


def policy(**overrides) -> models.Policy:
    raw = json.loads((Path(linter.default_pack_path()).parent / "policy.default.json")
                     .read_text(encoding="utf-8"))
    base = models.policy_from_raw(raw)
    if not overrides:
        return base
    pairs = []
    for key, value in overrides.items():
        pairs.append((key.replace("__", "."), value))
    return base.with_overrides(pairs)


def pack():
    return linter.load_rulepack()


def temp_root(prefix: str = "dss-test-") -> Path:
    path = Path(tempfile.mkdtemp(prefix=prefix))
    TMP_ROOTS.append(path)
    return path


def cleanup() -> None:
    while TMP_ROOTS:
        path = TMP_ROOTS.pop()
        shutil.rmtree(path, ignore_errors=True)


def write(root: Path, files: Mapping[str, str]) -> Path:
    for rel, body in files.items():
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8", newline="\n")
    return Path(root)


def good_root(base: Path | None = None) -> Path:
    root = (base or temp_root()) / "good"
    write(root, {
        "CLAUDE.md": GOOD_CLAUDE,
        "rules/refusals.md": GOOD_REFUSALS,
        "rules/approvals.md": GOOD_APPROVALS,
        ".claude/skills/ops-status/SKILL.md": GOOD_SKILL,
        ".claude/skills/weekly-digest/SKILL.md": GOOD_SKILL_2,
        "duet.yaml": GOOD_DUET,
    })
    return root


def case_root(case_id: str, files: Mapping[str, str], baseline: bool = True,
              base: Path | None = None) -> Path:
    root = (base or temp_root()) / case_id
    if baseline:
        write(root, {"CLAUDE.md": BASE_CLAUDE, "rules/refusals.md": BASE_REFUSALS})
    write(root, files)
    return root


def surface_of(root: Path, *, pol: models.Policy | None = None) -> models.Surface:
    return parser.parse_surface(root, policy=pol or policy())


def lint_of(root: Path, *, pol: models.Policy | None = None):
    pol = pol or policy()
    surf = surface_of(root, pol=pol)
    return surf, linter.lint_surface(surf, pack(), policy=pol, now=NOW)


_SEV = {"info": 1, "warn": 2, "error": 3}


def severity_rank(finding) -> int:
    return _SEV[str(finding.severity)]


def rules_hit(result, rule_id: str):
    return [f for f in result.findings if f.rule_id == rule_id]


def run_cli(argv: Sequence[str]) -> tuple[int, str, str]:
    from duet_skill_sync import cli as cli_mod
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_mod.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_cli_json(argv: Sequence[str]) -> tuple[int, dict]:
    argv = list(argv)
    if "--json" not in argv:
        argv.append("--json")
    code, out, err = run_cli(argv)
    try:
        payload = json.loads(out.strip() or "{}")
    except ValueError:
        payload = {"_raw": out, "_err": err}
    return code, payload


def skill_md(name: str, body: str, *, description: str = "테스트 스킬",
             done: str | None = "3줄", extra: str = "") -> str:
    lines = ["---", f"name: {name}", f"description: {description}"]
    if done is not None:
        lines.append(f'done_when: "{done}"')
    if extra:
        lines.extend(extra.rstrip("\n").split("\n"))
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body
