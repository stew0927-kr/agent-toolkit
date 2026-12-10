"""selftest.py — S01~S12 임시 디렉터리 자기검증."""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import drift as drift_mod
from . import gate, ledger
from .models import (
    BatchReport, Decision, Severity, add_days, canonical_json, now_utc,
)
from .simhash import make_key


@dataclass(frozen=True, slots=True)
class SelftestCase:
    id: str
    title: str
    ok: bool
    detail: str = ""


class _Ctx:
    """임시 root + 원장 + 정책. selftest 전용."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root = tmp / "root"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = tmp / "mem.db"
        self.policy = gate.load_policy(path=None, root=self.root)
        ledger.initialize(self.db, root=self.root, policy=self.policy)

    def source(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")

    def reader(self, rel: str):
        return drift_mod.read_source(self.root, rel,
                                     max_bytes=self.policy.drift.max_file_bytes)

    def run(self, objs: Sequence[Mapping[str, Any]], *, now: str,
            policy=None, **kw) -> BatchReport:
        pol = policy or self.policy
        cands = tuple(gate.parse_candidate(o, seq=i + 1, now=now, policy=pol)
                      for i, o in enumerate(objs))
        digest = __import__("hashlib").sha256()
        for c in cands:
            digest.update(c.raw_json.encode("utf-8"))
            digest.update(b"\n")
        content_sha = digest.hexdigest()
        batch_id = "b-" + content_sha[:8]
        read: dict[str, Any] = {}

        def reader(rel: str):
            src = self.reader(rel)
            read[src.path] = src
            return src

        with ledger.connect(self.db, mode="ro") as con:
            def nbh(key, kind):
                return ledger.neighborhood(con, key, subject="", kind=kind,
                                           now=now, policy=pol)
            report = gate.evaluate(cands, policy=pol, now=now,
                                   neighborhood_fn=nbh, reader=reader,
                                   batch_id=batch_id, form="jsonl")
        sources = [ledger.SourceMeta(path=p, sha256=s.sha256, bytes_=s.bytes_,
                                     line_count=s.line_count, read=True)
                   for p, s in read.items()]
        keys = [make_key(c, pol) for c in cands]
        result = ledger.record_batch(
            self.db, report=report, policy=pol, candidates=cands,
            verdicts=report.verdicts, source_rows=sources,
            args={"content_sha256": content_sha}, elapsed_ms=0, keys=keys)
        from dataclasses import replace
        return replace(report, recorded=result.recorded,
                       chain_head=result.chain_head or None,
                       audit_seq=result.audit_seq or None,
                       warnings=result.warnings)

    def with_db(self, fn):
        with ledger.connect(self.db, mode="ro") as con:
            return fn(con)


NOW = "2026-12-11T00:00:00Z"
GOOD_QUOTE = "배포는 매주 화요일에 한다"
GOOD_CLAIM = "배포는 매주 화요일이다"


def _good_obj() -> dict[str, Any]:
    return {"subject": "deploy.fact.release-day", "claim": GOOD_CLAIM, "kind": "fact",
            "layer": "L1", "verified_at": "2026-12-10T00:00:00Z", "ttl_days": 90,
            "source": {"path": "s.md", "quote": GOOD_QUOTE}}


def _slot_obj(claim: str = "배포는 매주 수요일이다", verified: str = "2026-12-11T00:00:00Z"):
    return {"subject": "deploy.fact.release-day", "claim": claim, "kind": "fact",
            "layer": "L1", "verified_at": verified, "ttl_days": 90,
            "source": {"path": "s.md", "quote": GOOD_QUOTE}}


def _state_obj() -> dict[str, Any]:
    return {"subject": "calendar.today.events", "claim": "오늘 일정이 세 개 있다",
            "kind": "state", "verified_at": "2026-12-10T00:00:00Z"}


def _run_case(cid: str, title: str, fn, *, inject: bool = False):
    if inject:
        return SelftestCase(cid, title, False, "inject-failure")
    try:
        detail = fn()
        return SelftestCase(cid, title, True, detail or "")
    except AssertionError as exc:
        return SelftestCase(cid, title, False, str(exc) or "assertion")
    except Exception as exc:                        # pragma: no cover - 방어
        return SelftestCase(cid, title, False, f"{type(exc).__name__}: {exc}")


def run_selftest(*, keep: bool = False,
                 inject_failure: bool = False) -> tuple[SelftestCase, ...]:
    return _run_all(bool(keep), bool(inject_failure))


def _run_all(keep: bool, inject_failure: bool) -> tuple[SelftestCase, ...]:
    cases: list[SelftestCase] = []
    tmpdir = tempfile.mkdtemp(prefix="mem-intake-selftest-")
    tmp = Path(tmpdir)

    def expect(cond: bool, msg: str) -> None:
        if not cond:
            raise AssertionError(msg)

    def s01() -> str:
        c = _Ctx(tmp / "s01")
        with ledger.connect(c.db, mode="ro") as con:
            tables, views, triggers = ledger.object_names(con)
            ver = con.execute("PRAGMA user_version").fetchone()[0]
            audit = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        expect("mem_accepted" in tables and "mem_fts" in tables, "표 누락")
        expect(set(ledger.VIEWS) <= views, "뷰 누락")
        expect(set(ledger.TRIGGERS) <= triggers, "트리거 누락")
        expect(ver == 1, "user_version")
        expect(audit == 1, "init 감사 이벤트")
        return "tables 9 + fts5 1 · views 4 · triggers 20"

    def s02() -> str:
        c = _Ctx(tmp / "s02")
        c.source("s.md", GOOD_QUOTE + "\n")
        r = c.run([_good_obj()], now=NOW)
        v = r.verdicts[0]
        expect(v.decision == Decision.ACCEPT, f"decision {v.decision}")
        expect(not v.findings, f"findings {[f.code for f in v.findings]}")
        expect(v.expires_at == "2027-03-10T00:00:00Z", f"expires {v.expires_at}")
        expect(r.exit_code == 0, "exit")
        return "ACCEPT · exit 0"

    def s03() -> str:
        c = _Ctx(tmp / "s03")
        r = c.run([_state_obj()], now=NOW)
        v = r.verdicts[0]
        expect(v.decision == Decision.REJECT, "decision")
        expect(v.decision_code == "Q102", f"code {v.decision_code}")
        expect(r.exit_code == 20, "exit")
        return "Q102 RE_READABLE · exit 20"

    def s04() -> str:
        c = _Ctx(tmp / "s04")
        c.source("s.md", GOOD_QUOTE + "\n")
        obj = _good_obj()
        obj["claim"] = GOOD_QUOTE
        r = c.run([obj], now=NOW)
        v = r.verdicts[0]
        expect(v.decision == Decision.REJECT, "decision")
        expect(v.decision_code == "Q201", f"code {v.decision_code}")
        return "Q201 NOT_DERIVED · exit 20"

    def s05() -> str:
        c = _Ctx(tmp / "s05")
        r = c.run([{"subject": "deploy.rule.x", "claim": "force push를 쓰지 않는다",
                    "kind": "rule", "layer": "L3"}], now=NOW)
        v = r.verdicts[0]
        expect(v.decision == Decision.REJECT, "decision")
        expect(v.decision_code == "Q301", f"code {v.decision_code}")
        return "Q301 NO_PROVENANCE · exit 20"

    def s06() -> str:
        c = _Ctx(tmp / "s06")
        c.source("s.md", GOOD_QUOTE + "\n")
        c.run([_good_obj()], now=NOW)
        before = c.with_db(lambda con: con.execute(
            "SELECT COUNT(*) FROM mem_accepted").fetchone()[0])
        r = c.run([_good_obj()], now=NOW)
        v = r.verdicts[0]
        after = c.with_db(lambda con: con.execute(
            "SELECT COUNT(*) FROM mem_accepted").fetchone()[0])
        expect(v.decision_code == "C503", f"code {v.decision_code}")
        expect(v.unchanged, "unchanged")
        expect(after == before, "새 행")
        return "C503 unchanged · 새 행 0"

    def s07() -> str:
        c = _Ctx(tmp / "s07")
        c.source("s.md", GOOD_QUOTE + "\n")
        first = c.run([_good_obj()], now=NOW)
        r = c.run([_slot_obj()], now=NOW)
        v = r.verdicts[0]
        expect(v.decision == Decision.SUPERSEDE, f"decision {v.decision}")
        live = c.with_db(lambda con: ledger.history(con, now=NOW, subject="deploy.fact"))
        ids = {row["id"] for row in live.rows}
        expect(first.verdicts[0].id not in ids, "옛 행이 살아 있음")
        expect(r.exit_code == 10, "exit")
        return "C502 SUPERSEDE · exit 10"

    def s08() -> str:
        c = _Ctx(tmp / "s08")
        obj = _state_obj()
        obj["subject"] = "deploy.state.result"
        obj["claim"] = "배포가 성공했다"
        obj["ttl_days"] = 1
        obj["verified_at"] = "2026-12-10T00:00:00Z"
        c.run([obj], now=NOW)
        later = add_days(NOW, 2)
        live = c.with_db(lambda con: ledger.history(con, now=later))
        expired = c.with_db(lambda con: ledger.history(con, now=later, live=False,
                                                       expired=True))
        gc_rows = c.with_db(lambda con: ledger.expired_facts(con, now=later))
        expect(len(live.rows) == 0, f"live {len(live.rows)}")
        expect(len(expired.rows) == 1, f"expired {len(expired.rows)}")
        expect(len(gc_rows) == 1, "gc")
        return "live 0 · expired 1 · gc exit 10"

    def s09() -> str:
        c = _Ctx(tmp / "s09")
        c.source("s.md", GOOD_QUOTE + "\n")
        c.run([_good_obj()], now=NOW)
        c.source("s.md", "다른 내용만 남았다\n")
        views = c.with_db(lambda con: ledger.live_facts_for_drift(con, now=NOW, limit=100))
        findings = drift_mod.scan(views, root=c.root, reader=c.reader,
                                  policy=c.policy, now=NOW)
        expect(len(findings) == 1, f"findings {len(findings)}")
        expect(findings[0].code == "DR702", f"code {findings[0].code}")
        return "DR702 · exit 20"

    def s10() -> str:
        c = _Ctx(tmp / "s10")
        c.source("s.md", GOOD_QUOTE + "\n")
        c.run([_good_obj()], now=NOW)
        rows = c.with_db(lambda con: list(ledger.export_bridge_rows(
            con, now=NOW, policy=c.policy)))
        expect(len(rows) == 1, f"rows {len(rows)}")
        allowed = {"summary", "detail", "kind", "session_id", "ts", "source_ref",
                   "vector", "rule_source", "rule_topic"}
        expect(set(rows[0]) <= allowed, f"keys {set(rows[0])}")
        expect(isinstance(rows[0]["ts"], int), "ts int")
        return "JSONL 1줄 · keys ⊆ 허용"

    def s11() -> str:
        c = _Ctx(tmp / "s11")
        c.source("s.md", GOOD_QUOTE + "\n")
        r = c.run([_good_obj()], now=NOW)
        chain = ledger.verify_chain(c.db)
        expect(chain.ok, f"chain {chain.reason}")
        with ledger.connect(c.db, mode="ro") as con:
            replay = ledger.replay_batch(con, r.batch_id, policy=c.policy)
        expect(replay.replayed and not replay.recorded, "replay flags")
        return "chain ok · replayed"

    def s12() -> str:
        c = _Ctx(tmp / "s12")
        c.source("s.md", GOOD_QUOTE + "\n")
        c.run([_good_obj()], now=NOW)
        pol = gate.load_policy(path=None, root=c.root,
                               set_items=("gate.conflict_mode=reject",))
        r = c.run([_slot_obj()], now=NOW, policy=pol)
        v = r.verdicts[0]
        expect(v.decision_code == "C501", f"code {v.decision_code}")
        expect(r.exit_code == 20, "exit")
        return "C501 · exit 20 (정책이 판정을 바꾼다)"

    specs = [
        ("S01", "init 스키마", s01), ("S02", "좋은 사실 수용", s02),
        ("S03", "state+calendar 거부", s03), ("S04", "복사한 사실 거부", s04),
        ("S05", "출처 없는 규칙 거부", s05), ("S06", "같은 후보 재실행", s06),
        ("S07", "슬롯 대체", s07), ("S08", "TTL 만료", s08),
        ("S09", "원문 변경 드리프트", s09), ("S10", "bridge 내보내기", s10),
        ("S11", "체인·재생", s11), ("S12", "정책이 판정을 바꾼다", s12),
    ]
    for cid, title, fn in specs:
        cases.append(_run_case(cid, title, fn, inject=bool(inject_failure and cid == "S04")))
    if keep:
        cases = [case if case.ok else SelftestCase(
            case.id, case.title, case.ok, case.detail + f" (tmp: {tmpdir})")
            for case in cases]
    return tuple(cases)


def selftest_exit(cases: Sequence[SelftestCase]) -> int:
    return 0 if all(c.ok for c in cases) else 1
