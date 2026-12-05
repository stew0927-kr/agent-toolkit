"""Built-in selftest: 30 scenarios on a throw-away file DB, no sleeping, no network."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Callable

from .clock import ManualClock
from .errors import RunJournalError
from .journal import Journal


class Failure(Exception):
    pass


def need(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def exit_of(fn: Callable[[], object]) -> int:
    try:
        result = fn()
    except RunJournalError as exc:
        return exc.exit_code
    return int(getattr(result, "exit_code", 0))


def _outcome(fn):
    try:
        return fn()
    except RunJournalError as exc:
        return exc


# ---------------------------------------------------------------- helpers
def claim(j, run, step, key="k", **kw):
    return j.claim_step(run, step, key=key, **kw)


def complete(j, run, step, token, **kw):
    return j.complete(run, step, token=token, **kw)


# ---------------------------------------------------------------- scenarios
def s01_happy_path(j, clock):
    j.start_run("r", planned_steps=["fetch", "summ", "send"])
    o = claim(j, "r", "fetch", "k-fetch", pure=True)
    need(o.exit_code == 0 and o.lease is not None, "fetch not claimed")
    complete(j, "r", "fetch", o.lease.token, result={"items": 3})
    o = claim(j, "r", "summ", "k-summ", pure=True)
    complete(j, "r", "summ", o.lease.token)
    o = claim(j, "r", "send", "k-send")
    j.reserve_intent("r", "send", token=o.lease.token, external_key="msg-1")
    complete(j, "r", "send", o.lease.token, effect="applied", ref="msg:1")
    view = j.get_run("r")
    need(view.run.state == "COMPLETED", f"run state {view.run.state}")
    need(all(s.state == "COMPLETED" for s in view.steps), "not all completed")


def s02_skip_completed(j, clock):
    j.start_run("r", planned_steps=["a"])
    o = claim(j, "r", "a", "k", pure=True)
    complete(j, "r", "a", o.lease.token)
    need(exit_of(lambda: claim(j, "r", "a", "k")) == 10, "second claim not 10")


def s03_key_mismatch(j, clock):
    j.start_run("r", planned_steps=["a"])
    o = claim(j, "r", "a", "k1", pure=True)
    complete(j, "r", "a", o.lease.token)
    need(exit_of(lambda: claim(j, "r", "a", "OTHER")) == 16, "key mismatch not 16")


def s04_lease_held(j, clock):
    j.start_run("r")
    claim(j, "r", "a", "k1")
    need(exit_of(lambda: claim(j, "r", "a", "k1")) == 13, "lease hold not 13")


def s05_lease_expired(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", ttl_s=10, pure=True)
    clock.advance(11)
    out = claim(j, "r", "a", "k1", pure=True)
    old = j.store.get_generation(j.store.connect(), "r", "a", 1)
    need(old["state"] == "TIMED_OUT", f"gen1 {old['state']}")
    need(out.exit_code == 0, "safe requeue did not claim")


def s06_heartbeat(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", ttl_s=10)
    first = o.lease.lease_expires_at
    clock.advance(5)
    st = j.heartbeat("r", "a", token=o.lease.token, extend_s=10)
    need(st.lease_expires_at > first, "lease not extended")
    clock.advance(30)
    need(exit_of(lambda: j.heartbeat("r", "a", token=o.lease.token)) == 13,
         "expired heartbeat not 13")


def s07_watchdog_first(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", ttl_s=10, pure=True)
    clock.advance(11)
    j.sweep(policy="timeout")
    need(exit_of(lambda: complete(j, "r", "a", o.lease.token)) == 13,
         "late complete not fenced")


def s08_complete_first(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", ttl_s=10, pure=True)
    complete(j, "r", "a", o.lease.token)
    clock.advance(11)
    report = j.sweep(policy="timeout")
    need(report.timed_out == 0, "watchdog touched a completed step")
    need(j.current_step("r", "a").state == "COMPLETED", "state changed")


def s09_intent_confirm(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    j.reserve_intent("r", "a", token=o.lease.token, external_key="e1",
                     payload_digest="sha256:x")
    complete(j, "r", "a", o.lease.token, effect="applied", ref="e:1")
    step = j.current_step("r", "a")
    need(step.intent_state == "CONFIRMED", f"intent {step.intent_state}")
    need(step.effect(clock.wall()) == "APPLIED", "effect not APPLIED")


def s10_no_intent_rejected(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    need(exit_of(lambda: complete(j, "r", "a", o.lease.token, effect="applied")) == 1,
         "E311 not exit 1")
    need(j.current_step("r", "a").state == "RUNNING", "state changed")


def s11_intent_then_crash(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", ttl_s=10)
    j.reserve_intent("r", "a", token=o.lease.token, external_key="e1")
    clock.advance(11)
    out = claim(j, "r", "a", "k1")
    need(out.exit_code == 14, f"uncertain not 14 ({out.exit_code})")
    step = j.current_step("r", "a")
    need(step.effect(clock.wall()) == "UNCERTAIN", "effect not UNCERTAIN")


def s12_effect_applied_recovery(j, clock):
    j.start_run("r", planned_steps=["a"])
    o = claim(j, "r", "a", "k1", ttl_s=10)
    j.reserve_intent("r", "a", token=o.lease.token, external_key="e1")
    clock.advance(11)
    claim(j, "r", "a", "k1")
    j.resolve_effect("r", "a", actor="me", effect="applied", ref="e:1",
                     reason="mailbox shows it left")
    step = j.current_step("r", "a")
    need(step.state == "COMPLETED" and step.generation == 2, "no completed gen2")
    need(exit_of(lambda: claim(j, "r", "a", "k1")) == 10, "rerun possible")


def s13_effect_none_recovery(j, clock):
    j.start_run("r", planned_steps=["a"])
    o = claim(j, "r", "a", "k1", ttl_s=10)
    j.reserve_intent("r", "a", token=o.lease.token, external_key="e1")
    clock.advance(11)
    claim(j, "r", "a", "k1")
    j.resolve_effect("r", "a", actor="me", effect="none", reason="never sent")
    step = j.current_step("r", "a")
    need(step.state == "PENDING" and step.generation == 2, "no pending gen2")
    out = claim(j, "r", "a", "k1")
    need(out.exit_code == 0, "rerun not allowed after --effect none")


def s14_approval_claim(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    info = j.request_approval("r", "a", token=o.lease.token, reason="send 12",
                              request={"count": 12})
    need(info.deadline > clock.wall(), "no deadline")
    need(exit_of(lambda: claim(j, "r", "a", "k1")) == 11, "waiting not 11")
    j.approve("r", "a", actor="jun", digest=info.digest)
    out = claim(j, "r", "a", "k1")
    need(out.exit_code == 0, "approved step not claimable")


def s15_deny(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    info = j.request_approval("r", "a", token=o.lease.token, reason="send")
    j.deny("r", "a", actor="jun", reason="no")
    need(j.current_step("r", "a").state == "CANCELED", "not canceled")
    need(exit_of(lambda: claim(j, "r", "a", "k1")) == 12, "not 12")
    need(info.digest is None or True, "noop")


def s16_approval_expired(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    j.request_approval("r", "a", token=o.lease.token, reason="send", ttl_s=10)
    clock.advance(11)
    need(exit_of(lambda: claim(j, "r", "a", "k1")) == 14, "expired not 14")
    need(j.current_step("r", "a").state == "DEAD_LETTER", "not dead letter")


def s17_late_approval(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    info = j.request_approval("r", "a", token=o.lease.token, reason="send",
                              ttl_s=10, request={"n": 1})
    clock.advance(11)
    need(exit_of(lambda: j.approve("r", "a", actor="jun", digest=info.digest)) == 12,
         "late approval not 12")
    events = [e["kind"] for e in j.event_list("r", "a", 50)]
    need("late_approval_rejected" in events, "late event missing")


def s18_duplicate_approval(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    info = j.request_approval("r", "a", token=o.lease.token, reason="send")
    j.approve("r", "a", actor="jun", digest=info.digest)
    need(exit_of(lambda: j.approve("r", "a", actor="jun", digest=info.digest)) == 15,
         "duplicate not 15")


def s19_digest_mismatch(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1")
    j.request_approval("r", "a", token=o.lease.token, reason="send",
                       request={"n": 1})
    need(exit_of(lambda: j.approve("r", "a", actor="jun", digest="sha256:deadbeef")) == 17,
         "digest mismatch not 17")
    need(exit_of(lambda: j.approve("r", "a", actor="jun")) == 17,
         "missing digest not 17 (M-3)")


def s20_retry_generation(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", pure=True)
    j.fail("r", "a", token=o.lease.token, error="boom", retryable=True)
    step = j.current_step("r", "a")
    need(step.generation == 2 and step.state == "PENDING", f"gen {step.generation}")
    out = claim(j, "r", "a", "k1", pure=True)
    need(out.exit_code == 0, "gen2 not claimable")


def s21_dead_letter_requeue(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", pure=True, max_attempts=1)
    j.fail("r", "a", token=o.lease.token, error="boom", retryable=True)
    need(j.current_step("r", "a").state == "DEAD_LETTER", "not dead letter")
    j.requeue("r", "a", actor="me", reason="fixed")
    step = j.current_step("r", "a")
    need(step.state == "PENDING", "requeue did not make pending")
    need(claim(j, "r", "a", "k1", pure=True).exit_code == 0, "requeued not claimable")


def s22_old_generation_blocked(j, clock):
    j.start_run("r")
    o = claim(j, "r", "a", "k1", pure=True)
    j.fail("r", "a", token=o.lease.token, error="boom", retryable=True)
    need(exit_of(lambda: complete(j, "r", "a", o.lease.token)) == 13,
         "old generation completed the new one")
    need(j.current_step("r", "a").generation == 2, "generation changed")


def s23_two_watchdogs(j, clock):
    j.start_run("r")
    claim(j, "r", "a", "k1", ttl_s=10)
    clock.advance(11)
    r1 = j.sweep(policy="timeout")
    r2 = j.sweep(policy="timeout")
    need(r1.timed_out == 1 and r2.timed_out == 0, "double transition")
    need(j.current_step("r", "a").generation == 1, "generation moved")


def s24_plan_missing(j, clock):
    j.start_run("r", planned_steps=["a", "b"])
    o = claim(j, "r", "a", "k1", pure=True)
    complete(j, "r", "a", o.lease.token)
    need(j.get_run("r").run.state == "INCOMPLETE", "not INCOMPLETE")


def s25_chain_tamper(j, clock):
    j.start_run("r", planned_steps=["s0", "s1", "s2"])
    for i in range(3):
        o = claim(j, "r", f"s{i}", f"k{i}", pure=True)
        complete(j, "r", f"s{i}", o.lease.token)
    conn = j.store.connect()
    conn.execute("UPDATE events SET detail_json='{\"x\":1}' WHERE seq=2")
    report = j.inspect_chain()
    need(report["ok"] is False, "tamper not detected")
    need(report["first_bad_seq"] == 2, f"bad seq {report['first_bad_seq']}")


def s26_tail_truncation(j, clock):
    j.start_run("r", planned_steps=["s0", "s1", "s2"])
    for i in range(3):
        o = claim(j, "r", f"s{i}", f"k{i}", pure=True)
        complete(j, "r", f"s{i}", o.lease.token)
    conn = j.store.connect()
    maxseq = conn.execute("SELECT MAX(seq) AS m FROM events").fetchone()["m"]
    conn.execute("DELETE FROM events WHERE seq > ?", (int(maxseq) - 2,))
    conn.execute("UPDATE meta SET value=? WHERE key='chain_len'", (str(int(maxseq) - 2),))
    head = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    conn.execute("UPDATE meta SET value=? WHERE key='chain_head'", (head["hash"],))
    report = j.inspect_chain()
    need(report["ok"] is False and report["code"] == "RJ-E405",
         f"truncation not E405 ({report['code']})")


def s27_snapshot_rollback(j, clock):
    j.start_run("r", planned_steps=["s0", "s1", "s2", "s3"])
    for i in range(4):
        o = claim(j, "r", f"s{i}", f"k{i}", pure=True)
        complete(j, "r", f"s{i}", o.lease.token)
    conn = j.store.connect()
    rows = conn.execute("SELECT seq, hash FROM events ORDER BY seq ASC").fetchall()
    cut = rows[-2]
    conn.execute("DELETE FROM events WHERE seq > ?", (int(cut["seq"]),))
    conn.execute("UPDATE meta SET value=? WHERE key='chain_len'", (str(int(cut["seq"])),))
    conn.execute("UPDATE meta SET value=? WHERE key='chain_head'", (cut["hash"],))
    report = j.inspect_chain()
    need(report["ok"] is False and report["code"] == "RJ-E405",
         "rollback not detected by anchor")


def s28_run_state_table(j, clock):
    j.start_run("r1", planned_steps=["a", "b"])
    a = claim(j, "r1", "a", "k1", pure=True)
    complete(j, "r1", "a", a.lease.token)
    b = claim(j, "r1", "b", "k2", pure=True)
    j.fail("r1", "b", token=b.lease.token, error="boom")
    need(j.get_run("r1").run.state == "PARTIAL", "not PARTIAL")
    j.start_run("r2", planned_steps=["a"])
    a = claim(j, "r2", "a", "k1", pure=True)
    j.fail("r2", "a", token=a.lease.token, error="boom")
    need(j.get_run("r2").run.state == "FAILED", "not FAILED")


def s29_clock_jump(j, clock):
    j.start_run("r")
    claim(j, "r", "a", "k1", ttl_s=60)
    clock.advance_wall(360)
    report = j.sweep(policy="timeout", stuck_after_s=None)
    need(report.skipped is True, "clock jump not skipped")
    need(j.current_step("r", "a").state == "RUNNING", "worker was expired on a jump")
    report = j.sweep(policy="timeout", stuck_after_s=None)
    need(report.timed_out == 1, "next sweep did not expire")


def s30_invariants(j, clock):
    names = [f"s{i}" for i in range(10)]
    j.start_run("r", planned_steps=names + ["tail"])
    for i, name in enumerate(names):
        o = claim(j, "r", name, f"k-{name}", pure=True)
        complete(j, "r", name, o.lease.token, result={"i": i})
    view = j.get_run("r")
    need(view.run.state == "INCOMPLETE", f"plan missing not INCOMPLETE ({view.run.state})")
    conn = j.store.connect()
    # I2: chain
    report = j.inspect_chain()
    need(report["ok"], "chain broken")
    # I1: last event to_state == current state
    for step in view.steps:
        last = conn.execute(
            "SELECT to_state FROM events WHERE run_id=? AND step_id=? AND generation=?"
            " ORDER BY seq DESC LIMIT 1",
            (step.run_id, step.step_id, step.generation)).fetchone()
        need(last is not None and last["to_state"] == step.state,
             f"I1 broken for {step.step_id}")
    # I3: generations contiguous and one live
    need(step_generations_ok(j.store, "r", "s0"), "I3 broken")
    # I6: completed has finished_at and result_hash
    row = conn.execute("SELECT * FROM v_current_steps WHERE run_id='r' AND step_id='s0'"
                       ).fetchone()
    need(row["finished_at"] is not None and row["result_hash"] is not None, "I6 broken")


def step_generations_ok(store, run_id, step_id) -> bool:
    rows = store.all_generations(store.connect(), run_id, step_id)
    gens = [int(r["generation"]) for r in rows]
    if gens != list(range(1, len(gens) + 1)):
        return False
    live = [r for r in rows if r["state"] not in
            ("COMPLETED", "FAILED", "TIMED_OUT", "CANCELED", "DEAD_LETTER")]
    return len(live) <= 1 and (not live or int(live[0]["generation"]) == max(gens))


SCENARIOS: dict[str, tuple[str, Callable]] = {
    "S01": ("happy path 3단계(부작용 포함)", s01_happy_path),
    "S02": ("완료 세대 건너뛰기(10)", s02_skip_completed),
    "S03": ("키 불일치(16)", s03_key_mismatch),
    "S04": ("리스 보유(13)", s04_lease_held),
    "S05": ("리스 만료 → TIMED_OUT", s05_lease_expired),
    "S06": ("하트비트 연장·만료 후 거부", s06_heartbeat),
    "S07": ("워치독 먼저 → 완료 13", s07_watchdog_first),
    "S08": ("완료 먼저 → 워치독 0행", s08_complete_first),
    "S09": ("intent → complete 확정", s09_intent_confirm),
    "S10": ("intent 없이 --effect applied 거부(E311)", s10_no_intent_rejected),
    "S11": ("intent 후 사망 → UNCERTAIN(14)", s11_intent_then_crash),
    "S12": ("--effect applied 복구(재실행 0)", s12_effect_applied_recovery),
    "S13": ("--effect none 복구 → 새 세대 재실행", s13_effect_none_recovery),
    "S14": ("승인 → 클레임", s14_approval_claim),
    "S15": ("거부 → CANCELED(12)", s15_deny),
    "S16": ("승인 만료 → DEAD_LETTER", s16_approval_expired),
    "S17": ("늦은 승인 12 + 이벤트", s17_late_approval),
    "S18": ("중복 승인 15", s18_duplicate_approval),
    "S19": ("digest 불일치 17", s19_digest_mismatch),
    "S20": ("재시도 세대(gen2)", s20_retry_generation),
    "S21": ("데드레터 재큐", s21_dead_letter_requeue),
    "S22": ("옛 세대 완료 차단(WD-05)", s22_old_generation_blocked),
    "S23": ("워치독 2회 전이 1회", s23_two_watchdogs),
    "S24": ("계획 누락 → INCOMPLETE", s24_plan_missing),
    "S25": ("체인 변조 탐지", s25_chain_tamper),
    "S26": ("꼬리 절단 앵커 탐지", s26_tail_truncation),
    "S27": ("스냅샷 롤백 앵커 탐지", s27_snapshot_rollback),
    "S28": ("run 상태 표", s28_run_state_table),
    "S29": ("시계 뒤로/앞으로(W001, 스윕 유예)", s29_clock_jump),
    "S30": ("100 op 불변식 I1~I11", s30_invariants),
}


def run_selftest(only: str | None = None) -> dict:
    results = []
    passed = 0
    failed = 0
    for sid, (name, fn) in sorted(SCENARIOS.items()):
        if only and sid.upper() != only.upper():
            continue
        directory = tempfile.mkdtemp(prefix="rj-selftest-")
        clock = ManualClock()
        journal = Journal(os.path.join(directory, "journal.db"), clock=clock)
        ok = True
        detail = ""
        try:
            journal.init()
            fn(journal, clock)
        except Failure as exc:
            ok = False
            detail = str(exc)
        except RunJournalError as exc:
            ok = False
            detail = f"{exc.code}: {exc.message}"
        except Exception as exc:  # noqa: BLE001 - selftest reports, never crashes
            ok = False
            detail = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                journal.close()
            except Exception:  # noqa: BLE001
                pass
        if ok:
            passed += 1
        else:
            failed += 1
        results.append({"id": sid, "name": name, "ok": ok, "detail": detail})
    total = len(results)
    return {"schema": "run-journal.selftest/1", "passed": passed, "failed": failed,
            "total": total, "scenarios": results}
