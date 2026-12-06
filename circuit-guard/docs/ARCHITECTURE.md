# circuit-guard 아키텍처 (구현 지도)

> 계약은 `docs/PLAN.md` v2.1(`9bdbadc`). 이 문서는 **코드가 어디에 무엇을 두었는지**만 적는다.
> 파일 경로는 모두 `circuit_guard/` 기준.

## 1. 한 번의 호출

```
Guard.invoke(fn, name=...)
 ├ Deadline(policy.max_elapsed, clock)              deadline.py
 ├ loop attempt = 1..max_attempts
 │   ├ Breaker.permit(name, deadline)               breaker.py  → BEGIN IMMEDIATE 안에서 판정·claim
 │   ├ Deadline.attempt_timeout(timeout, harvest)   deadline.py
 │   ├ BoundedWorkerPool.admit(queue_wait)          bulkhead.py  → limit+queue 상한
 │   ├ Admission.submit(fn) → Task                  bulkhead.py  → 데몬 워커가 슬롯 소유
 │   ├ Task.wait(t) → 성공 | soft 타임아웃          bulkhead.py  → CAS로 기록 1회 보장
 │   ├ classify_exception / classify_value          outcome.py
 │   ├ Breaker.record(permit, sample)                breaker.py   → 표본·총계·전이
 │   └ backoff_delay → sleep_interruptible           retry.py
 └ CallResult(outcome, called, attempts, warnings...) guard.py
```

| 결정 | 코드 |
|---|---|
| 판정·전이는 트랜잭션 1개 | `Store.transaction()` + `Breaker`의 모든 메서드 |
| 원자 프로브 claim | `SqliteStore.claim_probe` / `claim_probe_half_open` (`rowcount`) |
| 죽은 프로브 회수 | `SqliteStore.sweep_probe` (`probe_expires_at IS NOT NULL`) |
| `abandon`은 실패가 아니다 | `Breaker.abandon` → `state=open`, `open_until=now`, 표본 없음, `CG-W020` |
| CR-1/NR-1 | `Guard.invoke`의 `last` 변수 · `CallResult.mark()` |
| 하드 타임아웃 | `runner.ProcessRunner` (그룹/트리 킬, `communicate`) |
| 참조 HTTP | `http_adapter.http_get` (recv마다 `settimeout(남은 시간)`) |

## 2. 모듈

| 파일 | 역할 |
|---|---|
| `errors.py` | `GuardError` 계층, `ConfigIssue`, 실패 코드·exit code |
| `clock.py` | `Clock`/`RealClock`/`ManualClock`/`Session`. 실제 시각 접근은 여기서만 |
| `outcome.py` | `Outcome`, `Classification`, `classify_status`, `classify_exception`(순서 고정) |
| `classify.py` | 위 함수들의 별칭 모듈 |
| `policy.py` | `BreakerPolicy`/`BulkheadPolicy`/`RetryPolicy`/`GuardConfig`, JSON 로딩·검증(`CG-E1xx`) |
| `window.py` | `WindowSnapshot`, `SampleRetention`, `should_open` |
| `store/base.py` | `BreakerRow`/`Sample`/`Event`/`Permit`/`Decision`/`Transition`/`BreakerStatus`, `Store` |
| `store/sqlite.py` | WAL, `BEGIN IMMEDIATE`, CAS claim, lease, `budget_take` 단일 SQL, 스키마 v1 |
| `store/memory.py` | `SqliteStore`를 `:memory:` + `RLock`으로 — 같은 SQL·같은 경로(P-3) |
| `breaker.py` | 전이 S1~S22, 시계 점프 보정, 펜싱, `metrics_only` 등 |
| `deadline.py` | `remaining/reserve/attempt_timeout/can_sleep/busy_timeout/grace/harvest` |
| `retry.py` | `parse_retry_after(_checked)`, `backoff_delay`(none/full/equal/decorrelated), `sleep_interruptible`, `RetryBudget` |
| `bulkhead.py` | `BoundedWorkerPool`(admission+데몬 워커), `Task` CAS, `LeaseBulkhead`(heartbeat) |
| `runner.py` | `ProcessRunner`, `ProcessResult` |
| `guard.py` | `Guard`, `CallResult`, `derive_name`(MJ-7), 풀·예산·전이 콜백 |
| `http_adapter.py` | 참조 GET, `HttpResult` |
| `doctor.py` | 무결성·stale·시계·크기 점검, `--fix` 최소 수정 |
| `bench.py` | permit/record/invoke 오버헤드 |
| `selftest.py` | 결정론 시나리오 40 |
| `cli.py` | 14 명령, 종료 코드 |
| `jsonio.py` | 정규 JSON |
| `aio.py` | `invoke_async` (스레드 위임) |

## 3. 저장소 스키마

`PRAGMA user_version = 1`. `breaker`(상태·세대·프로브·총계), `window_sample`(표본),
`bulkhead_lease`(슬롯), `retry_budget`(토큰), `event_log`(전이·거절·경고), `meta`(schema·시계 epoch).

- 스키마 생성은 `user_version=0`일 때 `BEGIN IMMEDIATE` 안에서 1회(8프로세스 동시 최초 실행 대비).
- `now`는 파이썬에서 계산해 바인딩한다. SQL의 `strftime`/`julianday`를 쓰지 않는다(T110).
- 손상(`DatabaseError`)은 `CG-E203`으로 올리고 `doctor`가 안내한다. 자동 rename·초기화 없음.

## 4. 시간

| 대상 | 함수 |
|---|---|
| 시도 타이머·백오프 수면·stuck | `clock.monotonic()` |
| `open_until`·`probe_expires_at`·lease `expires_at`·표본 `ts` | `clock.wall()` (epoch REAL) |
| 벽시계 점프 | `Breaker._clock_jump` — 뒤로: `open_until`·`probe_expires_at` 연장, 앞으로: 상한 + 1회 sweep 금지 |

## 5. 경쟁 조건 대응

| 위험 | 방어 | 테스트 |
|---|---|---|
| 프로브 herd | 단일 `UPDATE ... WHERE` + `rowcount` + `probe_in_flight` | T48, T52 |
| 프로세스 사망 | `probe_expires_at` sweep → open | T40, T53 |
| 늦은 결과 | `generation`+`probe_owner` 펜싱 (`CG-W003`) | T54 |
| 프로브 낭비 | `abandon` → `open_until=now` (trip_count 불변) | T41 |
| 카운터 유실 | `BEGIN IMMEDIATE` + SQL 증분 | T50, T122 |
| BUSY 폭풍 | `busy_timeout` clamp + 5회 지터 재시도 → `UNKNOWN` | T51, T115 |
| 토큰 유실 | 단일 `UPDATE ... WHERE` | T64 |
| 슬롯 붕괴 | 완료 시 반납 + admission 상한 | T107, T108 |
| 전역 스레드 | `ThreadBudget` (`CG-W006`) | T126 |

## 6. 의도적으로 하지 않은 것

- `ThreadPoolExecutor`(무제한 큐), `fcntl`/`msvcrt` 파일 잠금, `signal.alarm`,
  SQL의 `now` 계산, `assert`, 외부 패키지, 자동 스키마 마이그레이션.
- 테스트가 이 목록을 정적으로 검사한다: `tests/test_static.py`.

## 7. 1차 교차검증(G-1~G-4, CIG-01~CIG-07) 반영

| 항목 | 내용 |
|---|---|
| 활성 풀 추적 (G-1) | `bulkhead._OPEN_POOLS`(WeakSet) + `atexit`로 살아 있는 풀을 프로세스 종료 때 닫는다. `bulkhead.open_pool_count()`가 남은 수를 보여준다. |
| Guard finalizer (G-1) | `Guard._pool()`은 풀을 만들 때 `weakref.finalize(self, _safe_close_pool, pool)`을 등록한다. 풀 콜백(`on_late`/`on_warning`)은 `weakref.WeakMethod`로 감싸 Guard를 붙잡지 않는다 — 붙잡으면 Guard가 GC되지 않아 finalizer가 영원히 안 돈다. |
| selftest 정리 (CIG-02) | `_guard()`가 만든 Guard를 모아 `run_selftest`가 시나리오마다 `close()`한다. 40개 시나리오 후 스레드 증가 0, 열린 풀 0. |
| 타임아웃 드레인 (G-2) | SIGKILL 뒤 두 번째 `communicate` 대기는 `min(grace, 5s)`이다(예전엔 경과+1초). |
| prune 경계 (CIG-01) | `--older-than` 음수는 argparse에서 거부하고, `0`(전부 삭제)은 `--yes`가 있어야 실행한다. |
| export 경로 (CIG-03) | 부모 디렉터리를 만들고, 실패는 `CG-E100`(exit 1)이다. `CG-E900`(내부 오류 7)은 예상 못 한 예외만 받는다. |
| 짧은 timeout (CIG-04) | `--timeout`만 주고 `--slow-after`를 생략하면 `slow_after = timeout/2` + `CG-W103`. 명시한 `--slow-after`는 그대로 검증한다. |
| 자식 출력 (CIG-05) | 기본은 passthrough(부모 스트림 상속). `--quiet-child`로 끄고, `--json`에서는 JSON 순도를 위해 자동으로 끈다. |
| 숫자 경계 (CIG-06) | `--calls`/`--workers` ≥ 1, `--limit` ≥ 0(0=전체), `--if-open fail`은 `FAIL … (not called)`로 표시. argparse 사용법 오류는 `_Parser`가 `UsageError`로 바꿔 exit 1. |
| 원자 교체 (X-04) | `jsonio.atomic_replace`가 Windows 공유 위반 `PermissionError`를 약 0.2초 재시도한다. |
