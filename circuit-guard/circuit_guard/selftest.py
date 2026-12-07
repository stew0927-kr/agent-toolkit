"""selftest — 내장 결정론 시나리오 40. 임시 DB, 실제 네트워크·슬립 없음."""

from __future__ import annotations

import os
import random
import sys
import tempfile
import threading
import traceback
from typing import Any, Callable

from .clock import ManualClock, Session
from .guard import Guard
from .outcome import Outcome, classify_status
from .policy import BreakerPolicy, GuardConfig, RetryPolicy
from .retry import backoff_delay, parse_retry_after
from .store.memory import MemoryStore
from .store.sqlite import SqliteStore


def _check(condition: Any, detail: str) -> None:
    if not condition:
        raise RuntimeError(detail)


def _guard(policy: BreakerPolicy | None = None, **kwargs: Any) -> Guard:
    clock = ManualClock()
    store = kwargs.pop("store", None) or MemoryStore(clock=clock)
    config = GuardConfig(breakers={"s": policy or BreakerPolicy()}, **kwargs)
    guard = Guard(config, store, clock, random.Random(7), Session.new(clock))
    # Every guard a scenario makes is closed when that scenario ends, so 40
    # scenarios cannot exhaust the process thread limit (audit G-1/CIG-02).
    _CREATED_GUARDS.append(guard)
    return guard


_CREATED_GUARDS: list[Guard] = []


def _close_scenario_guards() -> None:
    """Close every guard created by the scenario that just ran."""
    while _CREATED_GUARDS:
        guard = _CREATED_GUARDS.pop()
        try:
            guard.close(wait=False)
        except Exception:  # noqa: BLE001 - cleanup must not mask a result
            pass


#: One scenario may take milliseconds; 60 s means "blocked", not "slow".
SCENARIO_TIMEOUT_S = 60.0

#: exit code of `selftest` when a scenario blocks (cli.EXIT_SELFTEST).
STUCK_EXIT_CODE = 8

_WATCHDOG: dict[str, Any] = {}


def _progress(text: str) -> None:
    """Diagnostics go to stderr so `--json` stays pure (contract)."""
    try:
        sys.stderr.write(text.rstrip("\n") + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - logging must never break the run
        pass


def _watchdog_begin(label: str, timeout: float | None = None) -> None:
    """Guard the scenario that is about to run in *this* (main) thread.

    Scenarios run where the caller runs them, so they cannot change their own
    behaviour just to satisfy the watchdog. The monitor only reports: when the
    deadline passes it prints the label and every thread's stack, flushes, and
    ends the process with the selftest exit code. Before this, a blocked
    scenario hung the whole CI step for 30 minutes and the buffered output —
    including which scenario it was — was lost with it.
    """
    limit = SCENARIO_TIMEOUT_S if timeout is None else float(timeout)
    done = threading.Event()

    def monitor() -> None:
        if done.wait(max(0.001, limit)):
            return
        _progress(f"selftest: {label} — {limit:g}초 안에 끝나지 않았습니다(교착·무한 대기 의심)")
        _progress(_thread_stacks())
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(STUCK_EXIT_CODE)

    thread = threading.Thread(target=monitor, name="cg-selftest-watchdog", daemon=True)
    thread.start()
    _WATCHDOG["done"] = done
    _WATCHDOG["thread"] = thread


def _watchdog_end() -> None:
    done = _WATCHDOG.pop("done", None)
    thread = _WATCHDOG.pop("thread", None)
    if done is not None:
        done.set()
    if thread is not None:
        thread.join(timeout=5.0)



def _thread_stacks() -> str:
    """Every live thread's stack, for a hang nobody can reproduce locally."""
    frames = sys._current_frames()
    lines = ["--- 남은 스레드 덤프 ---"]
    for thread in threading.enumerate():
        frame = frames.get(thread.ident)
        if frame is None:
            continue
        lines.append(f"--- thread {thread.name} (daemon={thread.daemon})")
        lines.extend(line.rstrip("\n") for line in traceback.format_stack(frame))
    return "\n".join(lines)


def _fail(guard: Guard, times: int = 1, name: str = "s", duration: float = 0.1) -> None:
    def boom() -> None:
        raise RuntimeError("downstream")
    for _ in range(times):
        guard.invoke(boom, name=name)


# ---------------------------------------------------------------- 전이 (12)
def s01_closed_allows() -> None:
    guard = _guard()
    result = guard.invoke(lambda: 1, name="s")
    _check(result.outcome is Outcome.SUCCESS and result.value == 1, "closed must allow")


def s02_open_rejects() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
    _fail(guard, 2)
    result = guard.invoke(lambda: 1, name="s")
    _check(result.outcome is Outcome.REJECTED_OPEN, f"expected rejected_open, got {result.outcome}")


def s03_open_retry_after() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
    _fail(guard, 2)
    result = guard.invoke(lambda: 1, name="s")
    _check(result.retry_after is not None and 0 < result.retry_after <= 30.1, "retry_after")


def s04_open_to_half_open() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    result = guard.invoke(lambda: 1, name="s")
    _check(result.outcome is Outcome.SUCCESS, "probe must be allowed")


def s05_second_probe_rejected() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    first = guard.before_call("s")
    second = guard.before_call("s")
    _check(first.allowed and not second.allowed, "only one probe")
    _check(second.reason == "probe_in_flight", second.reason)


def s06_probe_success_closes() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    result = guard.invoke(lambda: 1, name="s")
    _check(result.state == "closed", result.state)
    _check(guard.status("s")[0].window.calls == 0, "window cleared")


def s07_probe_failure_reopens() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    _fail(guard, 1)
    status = guard.status("s")[0]
    _check(status.state == "open", status.state)
    _check(status.row.trip_count == 2, f"trip_count={status.row.trip_count}")


def s08_backoff_grows() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0,
                                 open_jitter=0.0, open_multiplier=2.0))
    _fail(guard, 2)
    first = guard.status("s")[0].open_remaining or 0
    guard.clock.advance(31)
    _fail(guard, 1)
    second = guard.status("s")[0].open_remaining or 0
    guard.clock.advance(61)
    _fail(guard, 1)
    third = guard.status("s")[0].open_remaining or 0
    _check(28 <= first <= 32 and 58 <= second <= 62 and 118 <= third <= 122,
           f"{first}/{second}/{third}")


def s09_abandon_returns_probe() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    decision = guard.before_call("s")
    _check(decision.allowed and decision.permit is not None, "probe")
    before = guard.status("s")[0].window.calls
    guard.abandon("s", decision.permit, "bulkhead_full")
    status = guard.status("s")[0]
    _check(status.state == "open" and status.row.trip_count == 1, "trip unchanged, open")
    _check(status.window.calls == before, "no sample")
    again = guard.before_call("s")
    _check(again.allowed, "immediate re-probe")


def s10_trip_duration() -> None:
    guard = _guard()
    guard.trip("s", duration=60.0)
    _check(guard.before_call("s").allowed is False, "trip rejects")
    guard.clock.advance(61)
    _check(guard.before_call("s").allowed, "expires into probe")


def s11_reset() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
    _fail(guard, 2)
    row = guard.reset("s")
    _check(row.state == "closed" and row.trip_count == 0, "reset")
    _check(guard.status("s")[0].window.calls == 0, "window cleared")


def s12_disable_enable() -> None:
    guard = _guard()
    guard.disable("s")
    _check(guard.before_call("s").allowed, "disabled allows")
    guard.reset("s")
    _check(guard.before_call("s").state == "closed", "reset closes")


# ------------------------------------------------------- 프로브 경쟁 (4)
def s13_probe_single_flight() -> None:
    import threading
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=1.0))
    _fail(guard, 2)
    guard.clock.advance(2)
    allowed: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        decision = guard.before_call("s")
        with lock:
            allowed.append(decision.allowed)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    _check(sum(1 for a in allowed if a) == 1, f"allowed={allowed}")


def s14_expired_probe_sweep() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0,
                                 probe_ttl=40.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    _check(guard.before_call("s").allowed, "probe")
    guard.clock.advance(41)
    result = guard.before_call("s")
    _check(not result.allowed and result.reason == "probe_abandoned", result.reason)
    _check(guard.status("s")[0].row.trip_count == 2, "trip increment")


def s15_late_probe_ignored() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    decision = guard.before_call("s")
    guard.clock.advance(41)
    guard.before_call("s")     # sweep → 회수
    if decision.permit is not None:
        guard.record("s", decision.permit, Outcome.SUCCESS, 0.1)
    _check(guard.status("s")[0].state == "open", "late result must not close")


def s16_abandon_then_failure_no_sample() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=10.0))
    _fail(guard, 2)
    guard.clock.advance(11)
    decision = guard.before_call("s")
    before = guard.status("s")[0].window.calls
    guard.abandon("s", decision.permit, "budget")
    for _ in range(2):
        guard.before_call("s")
    _check(guard.status("s")[0].window.calls == before, "abandon makes no sample")


# --------------------------------------------------------------- 재시도 (8)
def s17_full_jitter_bounds() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=8.0, jitter="full")
    rng = random.Random(3)
    for attempt in range(1, 6):
        cap = min(8.0, 1.0 * 2 ** (attempt - 1))
        value = backoff_delay(policy, attempt, rng)
        _check(0.01 <= value <= cap, f"{value} not in [0,{cap}]")


def s18_equal_jitter_bounds() -> None:
    policy = RetryPolicy(base_delay=2.0, max_delay=16.0, jitter="equal")
    rng = random.Random(4)
    for attempt in range(1, 4):
        cap = min(16.0, 2.0 * 2 ** (attempt - 1))
        value = backoff_delay(policy, attempt, rng)
        _check(cap / 2 <= value <= cap, f"{value}")


def s19_decorrelated_cap() -> None:
    policy = RetryPolicy(base_delay=0.5, max_delay=5.0, jitter="decorrelated")
    rng = random.Random(5)
    prev = None
    for _ in range(8):
        value = backoff_delay(policy, 1, rng, prev=prev)
        _check(value <= 5.0, f"{value}")
        prev = value


def s20_retry_after_parse() -> None:
    _check(parse_retry_after("5", 0.0) == 5.0, "delta")
    _check(parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", 1_800_000_000.0) == 0.0, "past date")
    _check(parse_retry_after("abc", 0.0) is None, "garbage")


def s21_retry_after_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, retry_after_max=30.0)
    _check(backoff_delay(policy, 1, random.Random(1), retry_after=120.0) == 30.0, "cap")


def s22_budget_take() -> None:
    clock = ManualClock()
    store = MemoryStore(clock=clock)
    allowed = sum(1 for _ in range(20) if store.budget_take("s", 0.2, 10, clock.wall()))
    _check(allowed <= 14, f"burst exceeded: {allowed}")   # burst 10 + 20*0.2
    _check(allowed >= 1, "budget must allow at least one")


def s23_ignored_not_retried() -> None:
    guard = _guard()
    guard.config = GuardConfig(retry_overrides={"s": RetryPolicy(max_attempts=3, idempotent=True)})
    calls = {"n": 0}

    def four_oh_four() -> Any:
        calls["n"] += 1
        raise _http_error(404)

    result = guard.invoke(four_oh_four, name="s")
    _check(result.outcome is Outcome.IGNORED and calls["n"] == 1, f"{result.outcome}/{calls}")


def s24_budget_exhausted_timeout() -> None:
    guard = _guard()
    guard.config = GuardConfig(retry_overrides={"s": RetryPolicy(
        max_attempts=3, idempotent=True, base_delay=5.0, jitter="none")})
    result = guard.invoke(_net_failure, name="s", timeout=0.1, max_elapsed=0.2,
                          slow_after=0.05, retry=RetryPolicy(max_attempts=3, idempotent=True,
                                                             base_delay=5.0, jitter="none"))
    _check(result.outcome is Outcome.TIMEOUT, result.outcome)
    _check(result.reason == "budget_exhausted", result.reason)


# ------------------------------------------------------------- 벌크헤드 (4)
def s25_bulkhead_limit() -> None:
    from .bulkhead import BoundedWorkerPool
    clock = ManualClock()
    pool = BoundedWorkerPool("s", 2, 0, clock)
    first = pool.admit(0.0)
    second = pool.admit(0.0)
    third = pool.admit(0.0)
    _check(first is not None and second is not None and third is None, "limit+queue")
    first.release()
    second.release()
    pool.close()


def s26_bulkhead_queue_wait() -> None:
    from .bulkhead import BoundedWorkerPool
    clock = ManualClock()
    pool = BoundedWorkerPool("s", 1, 1, clock)
    first = pool.admit(0.0)
    second = pool.admit(0.0)
    third = pool.admit(0.0)
    _check(first is not None and second is not None and third is None, "limit+queue=2")
    first.release()
    fourth = pool.admit(0.0)
    _check(fourth is not None, "slot reused")
    pool.close()


def s27_release_idempotent() -> None:
    from .bulkhead import BoundedWorkerPool
    clock = ManualClock()
    pool = BoundedWorkerPool("s", 1, 0, clock)
    admission = pool.admit(0.0)
    admission.release()
    admission.release()
    _check(pool.in_use() == 0, "in_use")
    pool.close()


def s28_no_leak_after_mixed() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=10 ** 9))
    for i in range(300):
        if i % 3 == 1:
            guard.invoke(_raise_failure, name="s")
        else:
            guard.invoke(lambda: 1, name="s")
    pool = guard._pools.get("s")
    _check(pool is not None and pool.in_use() == 0, "leak")
    guard.close()


# --------------------------------------------------------------- 분류 (6)
def s29_404_ignored() -> None:
    _check(classify_status(404).outcome is Outcome.IGNORED, "404")


def s30_500_failure() -> None:
    _check(classify_status(500).outcome is Outcome.FAILURE, "500")


def s31_429_retry_after() -> None:
    result = classify_status(429, {"Retry-After": "7"})
    _check(result.outcome is Outcome.FAILURE and result.retry_after == 7.0, "429")


def s32_timeout_error() -> None:
    from .outcome import classify_exception
    _check(classify_exception(TimeoutError()).outcome is Outcome.TIMEOUT, "timeout")


def s33_connection_error() -> None:
    import urllib.error
    from .outcome import classify_exception
    exc = urllib.error.URLError(ConnectionResetError("reset"))
    _check(classify_exception(exc).outcome is Outcome.FAILURE, "connection")


def s34_redirect_loop() -> None:
    from .outcome import classify_exception
    _check(classify_exception(_http_error(302)).outcome is Outcome.FAILURE, "302 loop")
    _check(classify_status(302).outcome is Outcome.SUCCESS, "returned 302")


# --------------------------------------------------------------- 저장소 (3)
def s35_restart_persistence() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/guard.db"
        clock = ManualClock()
        first = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5)}),
                      SqliteStore(path, clock=clock), clock, random.Random(7), Session.new(clock))
        _fail(first, 2)
        first.close()
        second = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5)}),
                       SqliteStore(path, clock=clock), clock, random.Random(7), Session.new(clock))
        _check(second.before_call("s").allowed is False, "open must survive restart")
        second.close()


def s36_concurrent_record() -> None:
    import threading
    clock = ManualClock()
    store = MemoryStore(clock=clock)
    guard = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=10 ** 9)}), store, clock,
                  random.Random(7), Session.new(clock))

    def worker() -> None:
        for _ in range(50):
            decision = guard.before_call("s")
            guard.record("s", decision.permit, Outcome.SUCCESS, 0.001)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    _check(guard.status("s")[0].row.total_calls == 200, "lost update")


def s37_integrity() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SqliteStore(f"{tmp}/guard.db", clock=ManualClock())
        _check(store.integrity_check() == "ok", "integrity")
        _check(store.user_version() == 1, "version")
        store.close()


# ----------------------------------------------------------------- 시계 (2)
def s38_backward_jump() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0))
    _fail(guard, 2)
    before = guard.status("s")[0].open_remaining or 0
    guard.clock.jump_wall(-300.0)
    guard.before_call("s")
    after = guard.status("s")[0].open_remaining or 0
    _check(after >= before, f"backward jump shortened open: {before}->{after}")


def s39_forward_jump_capped() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0,
                                 open_duration_max=600.0))
    _fail(guard, 2)
    guard.clock.jump_wall(7200.0)
    guard.before_call("s")
    row = guard.status("s")[0].row
    if row.state == "open" and row.open_until is not None and row.opened_at is not None:
        _check(row.open_until <= row.opened_at + 600.0 + 1e-6, "cap")


# --------------------------------------------------------------- 윈도우 (1)
def s40_slow_only_opens() -> None:
    guard = _guard(BreakerPolicy(minimum_calls=5, failure_rate=0.9, slow_rate=0.5,
                                 slow_after=0.2, timeout=1.0))
    for _ in range(5):
        guard.invoke(lambda: guard.clock.advance(0.3) or 1, name="s")
    _check(guard.status("s")[0].state == "open", "slow only must open")


def _raise_failure() -> None:
    raise RuntimeError("downstream")


def _net_failure() -> None:
    import urllib.error
    raise urllib.error.URLError(ConnectionResetError("reset"))


def _http_error(code: int):
    import urllib.error
    import io
    return urllib.error.HTTPError("http://example.invalid", code, "err", {}, io.BytesIO(b""))


SCENARIOS: list[tuple[str, str, Callable[[], None]]] = [
    ("S01", "closed는 허용한다", s01_closed_allows),
    ("S02", "open은 거절한다", s02_open_rejects),
    ("S03", "거절에 retry_after를 준다", s03_open_retry_after),
    ("S04", "open 만료 후 프로브 허용", s04_open_to_half_open),
    ("S05", "두 번째 프로브 거절", s05_second_probe_rejected),
    ("S06", "프로브 성공 → closed", s06_probe_success_closes),
    ("S07", "프로브 실패 → open", s07_probe_failure_reopens),
    ("S08", "백오프 증가 30→60→120", s08_backoff_grows),
    ("S09", "abandon은 프로브를 반납한다", s09_abandon_returns_probe),
    ("S10", "trip 기간 open", s10_trip_duration),
    ("S11", "reset", s11_reset),
    ("S12", "disable→reset", s12_disable_enable),
    ("S13", "프로브 단일 비행", s13_probe_single_flight),
    ("S14", "만료 프로브 회수", s14_expired_probe_sweep),
    ("S15", "늦은 프로브 결과 무시", s15_late_probe_ignored),
    ("S16", "abandon은 표본을 남기지 않는다", s16_abandon_then_failure_no_sample),
    ("S17", "full jitter 범위", s17_full_jitter_bounds),
    ("S18", "equal jitter 범위", s18_equal_jitter_bounds),
    ("S19", "decorrelated 상한", s19_decorrelated_cap),
    ("S20", "Retry-After 파싱", s20_retry_after_parse),
    ("S21", "Retry-After 상한", s21_retry_after_capped),
    ("S22", "토큰 버킷", s22_budget_take),
    ("S23", "4xx는 재시도하지 않는다", s23_ignored_not_retried),
    ("S24", "예산 소진은 TIMEOUT", s24_budget_exhausted_timeout),
    ("S25", "벌크헤드 상한", s25_bulkhead_limit),
    ("S26", "벌크헤드 큐 재사용", s26_bulkhead_queue_wait),
    ("S27", "release 멱등", s27_release_idempotent),
    ("S28", "혼합 300회 누수 0", s28_no_leak_after_mixed),
    ("S29", "404 ignored", s29_404_ignored),
    ("S30", "500 failure", s30_500_failure),
    ("S31", "429 Retry-After", s31_429_retry_after),
    ("S32", "TimeoutError", s32_timeout_error),
    ("S33", "연결 오류", s33_connection_error),
    ("S34", "리다이렉트 루프", s34_redirect_loop),
    ("S35", "재시작 영속", s35_restart_persistence),
    ("S36", "동시 기록 손실 0", s36_concurrent_record),
    ("S37", "무결성", s37_integrity),
    ("S38", "벽시계 뒤로 점프", s38_backward_jump),
    ("S39", "앞으로 점프 상한", s39_forward_jump_capped),
    ("S40", "느린 호출만으로 open", s40_slow_only_opens),
]


def run_selftest(only: str | None = None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for scenario_id, name, fn in SCENARIOS:
        if only and only.upper() not in (scenario_id.upper(),):
            continue
        _progress(f"selftest: {scenario_id} {name}")
        _watchdog_begin(f"{scenario_id} {name}")
        try:
            fn()
            ok, detail = True, ""
        except Exception as exc:   # noqa: BLE001 - 실패 사유를 남긴다
            ok, detail = False, repr(exc)
        finally:
            _watchdog_end()
            _close_scenario_guards()
        results.append({"id": scenario_id, "name": name, "ok": ok, "detail": detail})
    passed = sum(1 for r in results if r["ok"])
    return {
        "schema": "circuit-guard.selftest/1",
        "passed": passed,
        "failed": len(results) - passed,
        "total": len(results),
        "scenarios": results,
    }
