"""자기 증명 S01~S12 (§12.2). 임시 디렉터리에서만 쓴다."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import bundler, cli as cli_mod, drift as drift_mod, exporter, ledger, linter
from . import models, parser, paths
from . import text as text_mod
from .errors import DssError, PolicyError
from .models import (
    ExportFormat, ExportOptions, GateMode, Policy, Severity, Target, UnitKind,
)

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

# 규칙별 최소 양성 1건(S02). (rule_id, {rel: body}, baseline 사용 여부)
BAD_CASES: tuple[tuple[str, Mapping[str, str], bool], ...] = (
    ("DSS-L001", {"rules/b.md": "# 부스터\nMUST cite sources. MUST reply in Korean. IMPORTANT: quote the source.\n"}, True),
    ("DSS-L002", {"rules/b.md": "# 검증\n다시 확인해.\n"}, True),
    ("DSS-L003", {"rules/b.md": "# 주기\n매시간 받은편지함을 확인한다.\n"}, True),
    ("DSS-L004", {"rules/b.md": "# 모호\n중요한 거 다 알려줘.\n"}, True),
    ("DSS-L005", {"rules/b.md": "# 범위\n내 메일 확인해.\n"}, True),
    ("DSS-L006", {".claude/skills/no-done/SKILL.md": "---\nname: no-done\ndescription: 테스트\n---\n\n## 하는 일\n- 메일을 정리한다.\n"}, True),
    ("DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 3줄로 쓴다.\n"}, False),
    ("DSS-L008", {"rules/b.md": "# 발송 규칙\n받은 메일을 정리해 보낸다.\n"}, True),
    ("DSS-L009", {".claude/skills/long/SKILL.md": "---\nname: long\ndescription: 긴 스킬\ndone_when: \"3줄\"\n---\n\n## 하는 일\n" + "\n".join("- 정리한다. " + "가" * 60 for _ in range(80)) + "\n"}, True),
    ("DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 매일 아침 8시에 브리핑한다.\n"}, True),
    ("DSS-L011", {"rules/b.md": "# 위임\n각 단계마다 서브에이전트에게 위임한다.\n"}, True),
    ("DSS-L012", {".claude/skills/dup-a/SKILL.md": "---\nname: dup-a\ndescription: 중복 A\ndone_when: \"3줄\"\n---\n\n## 하는 일\n" + ("같은 내용을 정리해서 표로 만든다. " * 6) + "\n",
                 ".claude/skills/dup-b/SKILL.md": "---\nname: dup-b\ndescription: 중복 B\ndone_when: \"3줄\"\n---\n\n## 하는 일\n" + ("같은 내용을 정리해서 표로 만든다. " * 6) + "\n"}, True),
    ("DSS-L013", {"duet.yaml": "version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트 A\n    rules_text: [\"게시는 해도 돼.\"]\n    refusal: [메일 발송]\n  - name: B\n    purpose: 테스트 B\n    rules_text: [\"게시하지 마.\"]\n    refusal: [메일 발송]\n"}, True),
    ("DSS-L014", {"rules/b.md": "# 반복\n매일 아침 브리핑을 보낸다.\n"}, True),
    ("DSS-L015", {".claude/skills/local/SKILL.md": "---\nname: local\ndescription: 로컬\ndone_when: \"3줄\"\n---\n\n## 하는 일\n- Bash: git status 실행\n"}, True),
    ("DSS-L016", {"rules/b.md": "# 비밀\napi_key: sk-" + "a" * 32 + "\n"}, True),
    ("DSS-L017", {"rules/b.md": "# 완료\n설정했다고 보고한다.\n"}, True),
    ("DSS-L018", {"duet.yaml": "version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트 A\n    rules_text: [\"항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.\"]\n    refusal: [메일 발송]\n  - name: B\n    purpose: 테스트 B\n    rules_text: [\"항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.\"]\n    refusal: [메일 발송]\n"}, True),
)


@dataclass(frozen=True)
class SelftestResult:
    cases: list[dict[str, Any]]
    summary: Mapping[str, int]
    exit_code: int
    kept_path: str | None = None


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="\n")


def _good_root(base: Path) -> Path:
    root = base / "good"
    _write(root, "CLAUDE.md", GOOD_CLAUDE)
    _write(root, "rules/refusals.md", GOOD_REFUSALS)
    _write(root, "rules/approvals.md", GOOD_APPROVALS)
    _write(root, ".claude/skills/ops-status/SKILL.md", GOOD_SKILL)
    _write(root, ".claude/skills/weekly-digest/SKILL.md", GOOD_SKILL_2)
    _write(root, "duet.yaml", GOOD_DUET)
    return root


def _case_root(base: Path, name: str, files: Mapping[str, str], baseline: bool) -> Path:
    root = base / name
    if baseline:
        _write(root, "CLAUDE.md", BASE_CLAUDE)
        _write(root, "rules/refusals.md", BASE_REFUSALS)
    for rel, body in files.items():
        _write(root, rel, body)
    return root


def _lint(root: Path, policy: Policy, pack) -> "linter.LintResult":
    surface = parser.parse_surface(root, policy=policy)
    result = linter.lint_surface(surface, pack, policy=policy, now=1_765_580_400)
    return surface, result


def run_selftest(*, policy: Policy, keep: bool = False, now: int = 0) -> SelftestResult:
    pack = linter.load_rulepack()
    now = int(now or 1_765_580_400)
    base = Path(tempfile.mkdtemp(prefix="dss-selftest-"))
    cases: list[dict[str, Any]] = []

    def record(cid: str, ok: bool, detail: str) -> None:
        cases.append({"id": cid, "status": "pass" if ok else "fail", "detail": detail})

    try:
        # S01
        try:
            surface, result = _lint(_good_root(base), policy, pack)
            ok = not result.findings and not result.partial
            record("S01", ok, f"findings {len(result.findings)}")
        except DssError as exc:
            record("S01", False, exc.code)
        # S02
        try:
            found: set[str] = set()
            for rule_id, files, baseline in BAD_CASES:
                root = _case_root(base, rule_id, files, baseline)
                try:
                    _surface, result = _lint(root, policy, pack)
                except DssError:
                    continue
                found.update(f.rule_id for f in result.findings)
            missing = [rid for rid, _f, _b in BAD_CASES if rid not in found]
            record("S02", not missing, "18 rules" if not missing else "missing " + ",".join(missing))
        except DssError as exc:  # pragma: no cover
            record("S02", False, exc.code)
        # S03
        try:
            root = _case_root(base, "guards", {
                "rules/g.md": "# 가드\n"
                              "- 반드시 보내지 않는다.\n"
                              "- `MUST`는 강조어다.\n"
                              "- 다시 확인하지 마.\n"
                              "- 매시간 돌리지 마.\n"
                              "\n## 거부\n- 절대 결제하지 않는다.\n"}, True)
            _surface, result = _lint(root, policy, pack)
            relevant = [f for f in result.findings if f.rule_id in
                        ("DSS-L001", "DSS-L002", "DSS-L003")]
            ok = not relevant and result.summary.guards_suppressed > 0
            record("S03", ok, f"findings {len(relevant)} suppressed {result.summary.guards_suppressed}")
        except DssError as exc:  # pragma: no cover
            record("S03", False, exc.code)
        # S04
        try:
            surface, result = _lint(_good_root(base), policy, pack)
            options = ExportOptions(target=Target.CLAUDE_AI, lint_gate=GateMode.OFF,
                                    no_timestamp=True)
            first = exporter.export(surface, options, policy=policy, lint=result,
                                    now=now, run_id="run-a")
            second = exporter.export(surface, options, policy=policy, lint=result,
                                     now=now, run_id="run-b")
            record("S04", first.text_sha256 == second.text_sha256,
                   first.text_sha256[:12])
        except DssError as exc:
            record("S04", False, exc.code)
        # S05
        try:
            root = _case_root(base, "budget", {
                "CLAUDE.md": "# 운영 규칙\n\n## 규칙\n" + "\n".join(
                    f"- {i}번째 규칙은 이렇게 길게 쓴다. " + "가" * 40
                    for i in range(40)) + "\n"}, True)
            surface = parser.parse_surface(root, policy=policy)
            try:
                exporter.render_memory_block(surface, Target.CLAUDE_AI, policy=policy)
                record("S05", False, "거부되지 않음")
            except PolicyError as exc:
                record("S05", exc.code == "DSS-P002", exc.code)
        except DssError as exc:  # pragma: no cover
            record("S05", False, exc.code)
        # S06
        try:
            secret = "sk-" + "a" * 32
            root = _case_root(base, "secret", {
                "rules/s.md": "# 비밀\napi_key: " + secret + "\n",
                ".claude/skills/secret-skill/SKILL.md":
                    "---\nname: secret-skill\ndescription: 비밀 테스트\n"
                    "done_when: \"3줄\"\n---\n\n## 하는 일\n"
                    "1. api_key: " + secret + "\n"}, True)
            surface, result = _lint(root, policy, pack)
            has_l016 = any(f.rule_id == "DSS-L016" for f in result.findings)
            options = ExportOptions(target=Target.CLAUDE_AI, lint_gate=GateMode.OFF,
                                    no_timestamp=True)
            exported = exporter.export(surface, options, policy=policy, lint=result,
                                       now=now, run_id="run-secret")
            ok = has_l016 and secret not in exported.text and exported.redactions >= 1
            record("S06", ok, f"L016 {has_l016} redactions {exported.redactions}")
        except DssError as exc:
            record("S06", False, exc.code)
        # S07
        try:
            surface, result = _lint(_good_root(base), policy, pack)
            out = base / "bundle-out"
            plan = bundler.plan_bundle(surface, policy=policy, lint=result)
            built = bundler.build_bundle(surface, out, plan=plan, lint=result,
                                         policy=policy, now=now)
            verified = bundler.verify_bundle(out)
            target = out / "skills" / plan.keep[0][0] / "SKILL.md"
            target.write_text(target.read_text(encoding="utf-8") + "\nbitten\n",
                              encoding="utf-8", newline="\n")
            tampered = bundler.verify_bundle(out)
            ok = verified.ok and len(tampered.changed) >= 1
            record("S07", ok, f"ok {verified.ok} changed {len(tampered.changed)}")
        except (DssError, IndexError) as exc:
            record("S07", False, str(exc)[:80])
        # S08
        try:
            root = _good_root(base / "drift")
            surface, result = _lint(root, policy, pack)
            db = base / "drift" / "ledger.db"
            ledger.initialize(db, root=root, rulepack_hash=pack.sha256,
                              policy_hash=policy.sha256, now=now)
            con = ledger.connect(db)
            try:
                run_id = "run-1765580400-drift0000001"
                ledger.record_run_start(con, run_id=run_id, command="export",
                                        root=str(surface.root), args_json="{}",
                                        tool_version=models.TOOL_VERSION, now=now)
                snapshot_id = ledger.record_snapshot(con, surface, run_id=run_id, now=now,
                                                     rulepack_hash=pack.sha256,
                                                     policy_hash=policy.sha256)
                ledger.upsert_sources(con, surface, snapshot_id=snapshot_id, now=now)
                options = ExportOptions(target=Target.CLAUDE_AI, lint_gate=GateMode.OFF)
                exported = exporter.export(surface, options, policy=policy, lint=result,
                                           now=now, run_id=run_id)
                ledger.record_export(con, exported, snapshot_id=snapshot_id, run_id=run_id,
                                     now=now, fmt="text", out_path=None)
                first = drift_mod.evaluate_drift(
                    surface, ledger.tracked_units(con, targets=[Target.CLAUDE_AI]),
                    now=now, policy=policy, targets=[Target.CLAUDE_AI])
                skill_path = root / ".claude/skills/ops-status/SKILL.md"
                skill_path.write_text(skill_path.read_text(encoding="utf-8") + "\n추가.\n",
                                      encoding="utf-8", newline="\n")
                surface2 = parser.parse_surface(root, policy=policy)
                second = drift_mod.evaluate_drift(
                    surface2, ledger.tracked_units(con, targets=[Target.CLAUDE_AI]),
                    now=now, policy=policy, targets=[Target.CLAUDE_AI])
                run2 = "run-1765580400-drift0000002"
                ledger.record_run_start(con, run_id=run2, command="export",
                                        root=str(surface2.root), args_json="{}",
                                        tool_version=models.TOOL_VERSION, now=now)
                sid2 = ledger.record_snapshot(con, surface2, run_id=run2, now=now,
                                              rulepack_hash=pack.sha256,
                                              policy_hash=policy.sha256)
                exported2 = exporter.export(surface2, options, policy=policy, lint=result,
                                            now=now, run_id=run2)
                ledger.record_export(con, exported2, snapshot_id=sid2, run_id=run2,
                                     now=now, fmt="text", out_path=None)
                third = drift_mod.evaluate_drift(
                    surface2, ledger.tracked_units(con, targets=[Target.CLAUDE_AI]),
                    now=now, policy=policy, targets=[Target.CLAUDE_AI])
                ok = (first.counts.get("changed", 0) == 0
                      and second.counts.get("changed", 0) >= 1
                      and third.counts.get("changed", 0) == 0)
                record("S08", ok, f"t{first.counts.get('changed')} c{second.counts.get('changed')} "
                                  f"t{third.counts.get('changed')}")
            finally:
                con.close()
        except DssError as exc:
            record("S08", False, exc.code)
        # S09
        try:
            db = base / "chain" / "ledger.db"
            root = _good_root(base / "chain")
            ledger.initialize(db, root=root, rulepack_hash=pack.sha256,
                              policy_hash=policy.sha256, now=now)
            con = ledger.connect(db)
            try:
                status = ledger.verify_chain(con)
                blocked = False
                try:
                    con.execute("UPDATE audit_events SET subject_id='x'")
                except sqlite3.IntegrityError:
                    blocked = True
                ok = status.state == "ok" and blocked
                record("S09", ok, f"{status.state} blocked {blocked}")
            finally:
                con.close()
        except DssError as exc:
            record("S09", False, exc.code)
        # S10
        try:
            db = base / "status" / "ledger.db"
            root = _good_root(base / "status")
            ledger.initialize(db, root=root, rulepack_hash=pack.sha256,
                              policy_hash=policy.sha256, now=now)
            con = ledger.connect(db, readonly=True)
            try:
                snapshot = ledger.status_snapshot(con, targets=[Target(t) for t in Target])
            finally:
                con.close()
            expected = {"root", "root_id", "db_path", "schema_version", "tool_version",
                        "rulepack_hash", "sources", "chain", "last_snapshot", "last_lint",
                        "finding_delta", "last_export", "last_bundle", "drift"}
            ok = expected.issubset(set(snapshot)) and snapshot["chain"]["state"] == "ok"
            record("S10", ok, f"{len(snapshot)} keys")
        except DssError as exc:
            record("S10", False, exc.code)
        # S11
        try:
            root = _good_root(base / "codes")
            db = base / "codes" / "ledger.db"
            argv_common = ["--root", str(root), "--db", str(db), "--now", "1765580400",
                           "--json"]
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                code0 = cli_mod.main(argv_common + ["init"])
                code0b = cli_mod.main(argv_common + ["lint"])
                warn_root = _case_root(base, "warn-case",
                                       {"rules/w.md": "# 범위\n내 메일 확인해.\n"}, True)
                code1 = cli_mod.main(["--root", str(warn_root), "--db", str(db),
                                      "--now", "1765580400", "--json", "lint", "--no-db"])
                err_root = _case_root(base, "err-case",
                                      {"rules/e.md": "# 주기\n매시간 확인한다.\n"}, True)
                code2 = cli_mod.main(["--root", str(err_root), "--db", str(db),
                                      "--now", "1765580400", "--json", "lint", "--no-db"])
                code3 = cli_mod.main(["--root", str(root), "--bogus-option"])
            ok = (code0, code0b, code1, code2, code3) == (0, 0, 1, 2, 3)
            record("S11", ok, f"{code0},{code0b},{code1},{code2},{code3}")
        except BaseException as exc:  # noqa: BLE001
            record("S11", False, str(exc)[:80])
        # S12
        try:
            root = _case_root(base, "links", {"rules/r.md": "# 규칙\n- 정리한다.\n"}, True)
            outside = base / "outside.md"
            outside.write_text("# 밖\n", encoding="utf-8")
            link = root / ".claude" / "skills" / "linked" / "SKILL.md"
            link.parent.mkdir(parents=True, exist_ok=True)
            made = False
            try:
                os.symlink(str(outside), str(link))
                made = True
            except (OSError, NotImplementedError, AttributeError):
                made = False
            if not made:
                record("S12", True, "symlink 미지원 — 건너뜀")
            else:
                surface = parser.parse_surface(root, policy=policy)
                skipped = [s for s in surface.skipped if str(s.reason) == "symlink_out"]
                record("S12", bool(skipped), f"skipped {len(skipped)}")
        except DssError as exc:
            record("S12", False, exc.code)
    finally:
        kept_path = None
        if keep:
            kept_path = str(base)
        else:
            shutil.rmtree(base, ignore_errors=True)
    summary = {"pass": sum(1 for c in cases if c["status"] == "pass"),
               "fail": sum(1 for c in cases if c["status"] == "fail")}
    return SelftestResult(cases=cases, summary=summary,
                          exit_code=2 if summary["fail"] else 0, kept_path=kept_path)
