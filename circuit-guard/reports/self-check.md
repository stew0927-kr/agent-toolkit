# circuit-guard self-check (P1~P5 + 최종 감사 수정)

> 측정 환경: Python **3.12.16** · SQLite **3.46.1** · `Linux-6.12.118-guest-1.2-x86_64-with-glibc2.41`
> 계약: `docs/PLAN.md` **v2.1**(`9bdbadc`) · 감사: `handoffs/🔎-검증-4-circuit-guard-최종감사/FINAL-AUDIT.md`
> 측정일: 2026-12-05 (최종 감사 수정 후 재측정)

## 1. `python -m unittest discover -s tests -t .`

```
Ran 153 tests in 26.5s
OK (skipped=1)
```

- 최종 감사 회귀 14건(`tests/test_regressions.py`: F-1·M-1~M-4·N-1~N-5)이 추가되어 139 → **153**건.

- skip 1건은 `T80`(Windows `taskkill /T`)이다. POSIX 환경에서 사유를 남기고 건너뛴다.
- 테스트 ID는 `docs/PLAN.md` §20의 T01~T133에 1:1 대응하며, 보강 6건(T24b·T99b·T99c·T101b·T118b·T133b)이 더 있다.
- 반복 실행 3회 연속 동일 결과(OK). 시간 의존 테스트는 `ManualClock` + 여유 10× 규칙만 쓴다.

### 계약 항목별 확인

| 계약 | 검사 | 결과 |
|---|---|---|
| A1 `assert` 0, 외부 의존성 0, 3.10 호환 API | T96·T117 | 통과 |
| A2 재시작 후 open 유지 | T53·S35 | 통과 |
| A3 프로세스 4개에서도 프로브 1개 | T48·T52 | 통과 |
| A4 소켓이 아니라 데드라인이 총 시간을 제한 | T57·T102 | 통과(1.21초 trickle 재현 안 됨) |
| A5 시도×재시도+백오프 ≤ `max_elapsed`(+grace 회수) | T57·T68·T131 | 통과 |
| A6 타임아웃 후에도 동시 실행 상한 유지 | T107 (peak == 2) | 통과 |
| A7 4xx는 안 열고 5xx·429·타임아웃은 연다 | T06·T07·T12·T120 | 통과 |
| A8 느린 호출만으로 열린다 | T28·S40 | 통과 |
| A9 "안 부름"(3·4·6)과 "실패"(2·5) 구분 | T85~T88·T115 | 통과 |
| A10 결정론 재현 | T94·T95(무작위 5,000 이벤트, 불변식 I1~I8) | 통과 |
| A11 `status`로 이유를 알 수 있다 | T89 | 통과 |
| A13 판정 불가면 부르지 않는다 | T115·T123 | 통과 |
| CR-1 재시도 중 거절은 직전 결과 | T65 (`attempts=1`, exit 2, `CG-W019`) | 통과 |
| NR-1 중단·heartbeat 실패도 결과 보존 | T128·T133·T133b | 통과 |

## 2. `circuit-guard selftest`

```
PASS  S01 … S40
40/40 통과
```

## 3. `circuit-guard doctor`

```
ok  path_writable     /tmp/cg_ci.db
ok  user_version      user_version=1
ok  integrity_check   ok
ok  foreign_key_check 0 rows
ok  journal_mode      wal
ok  expired_probes
ok  expired_leases    0
ok  clock_events      0 recent
ok  open_circuits     none
ok  stuck_tasks       0
ok  db_size           106936 bytes
exit=0
```

손상 DB는 `CG-E203` + exit 6(T99), 만료 lease는 `--fix`로 정리(T99c).

## 3-1. 최종 감사 수정 검증 (`FINAL-AUDIT.md`)

`handoffs/🔎-검증-4-circuit-guard-최종감사/probes/run_all.py`를 수정 전/후로 실행했다(저장소 무접촉, 임시 DB만 사용).

| 등급 | ID | 수정 | 수정 후 실측 |
|---|---|---|---|
| 치명 | F-1 | lease 반납을 `task.complete` **앞**의 `finally`로 이동(`_LeaseAdmission.submit`), 반납 멱등화, `Guard.close`가 워커/heartbeat를 정지·대기 후 DB close, `SqliteStore.close`가 살아 있는 스레드의 연결을 닫지 않음 | `lease_leak` 4/4·`bulkhead` 5/5·`close_race` 3/3 통과. `invoke` 3회 success/lease 0, CLI `run` 3회 exit 0, `cg-hb-` 0 |
| 중대 | M-1 | `_classify`가 경고를 반환하도록 시그니처 변경(`CG-W010`) | `classify` 13/13 통과 |
| 중대 | M-2 | `store.transaction(deadline=…)` — 재시도마다 남은 예산으로 `busy_timeout` 재계산, 실패 경로에서도 원래 값 복구. `permit`·`record`가 호출 데드라인을 넘김 | `busy` 2/2 통과 (permit 0.955s/1.0, record 2.152s/2.0) |
| 중대 | M-3 | `record` 오류 경로의 진단 이벤트를 `busy_timeout=0`으로 쓰고 `except Exception`, `OperationalError`를 `StoreBusy`로 정규화 | `busy2` 2/2 통과 (원 예외 없음, `CG-W018`) |
| 중대 | M-4 | `Transfer-Encoding: chunked` 디코딩(중간 절단 시 `truncated`) | `adversarial` 9/9 통과 (`b'hello world'`) |
| 경미 | N-1 | `UNKNOWN(storage_busy)`에 `exit_code=6` + `CG-W018` | `busy2` JSON/proc 6 일치 |
| 경미 | N-2 | `run/1`에 `deadline`·`bulkhead` 스냅샷(`Guard.last_run_meta`) | `run --json` 두 키 확인 |
| 경미 | N-3 | `invoke(fn, deadline=…)`/`attempt_timeout=…` 이름 충돌 제거 | 회귀 테스트 T-N3 |
| 경미 | N-4 | `validate_config`가 breaker별 `max_elapsed`와 비교, `run_process`가 벌크헤드 정책 검증 | 회귀 테스트 T-N4 2건 |
| 경미 | N-5 | `_classify` IGNORED 중복 `Sample` 제거 | 코드 정리(동작 동일) |
| 경미 | N-6 | PLAN §11.6 표의 attempt=1 거절 `attempts`를 구현(0)에 맞춤 | 문서 |

전체 프로브: **88검사 중 85 통과**. 남은 3건은 결함의 **존재를 단정하던 검사**라 수정 후 뒤집힌 것이다.

- `misc:nameerror_leaves_probe_owned` — `NameError`가 나야 통과. 수정 후 예외 없음(의도).
- `misc:doctor_sees_leaked_lease` — `leaked_leases == 1`이어야 통과. 수정 후 0(의도).
- `patch_check:patch_target_found` — 한 줄 패치 대상(`_LeaseAdmission.submit` 원문)이 정식 수정으로 바뀌어 대상 없음.

즉 수정 전 실패 12건(F-1 5·M-1 1·M-2 2+M-3 1·M-4 1·N-1 1 + `fail_closed_on_store_busy`)은 **전부 통과**로 바뀌었고, 새로 실패한 3건은 "버그가 있다"를 확인하던 프로브다.

## 4. `bench` (정보 제공용, CI에서 단정하지 않음)

| 모드 | 저장소 | calls | p50 | p95 | p99 | ops/s |
|---|---|---|---|---|---|---|
| permit | sqlite | 5,000 | 27.3µs | 63.6µs | 148.2µs | 25,923 |
| permit | memory | 20,000 | 27.3µs | 59.1µs | 91.4µs | 29,453 |
| invoke | sqlite | 2,000 | 309.2µs | 566.9µs | 2,198.8µs | 2,547 |
| invoke | memory | 20,000 | 376.4µs | 715.2µs | 1,379.2µs | 2,302 |

- `permit` p95 ≤ 1ms 목표 충족. `invoke`는 스레드 왕복(작업 스레드 + `Event.wait`)이 지배해 p95 ≈ 0.6ms —
  계약의 2ms 목표 안이다. `record` 모드는 `permit`과 같은 트랜잭션 비용대다.

## 5. 종료 코드 스모크 (`circuit-guard run`)

| 상황 | 명령 | exit | 확인 |
|---|---|---|---|
| 성공 | `run --name s -- python -c "print(1)"` | 0 | `outcome=success`, `called=true` |
| 서킷 열림(건너뜀) | `trip s --force` 후 `run --if-open skip` | 3 | 자식 미실행, `called=false` |
| 서킷 열림(실패 처리) | `run --if-open fail` | 2 | — |
| 벌크헤드 가득 | `run --bulkhead 0 --queue 0` | 4 | 자식 미실행 |
| 타임아웃 | `run --timeout 0.2 -- python -c "time.sleep(2)"` | 5 | `child.timed_out=true` |
| 판정 불가 | DB 쓰기 잠금 + `storage.busy_timeout_ms=0` | 6 | 자식 미실행, `called=false` |
| 사용법·설정 오류 | `run --retry 2`(멱등 미선언) | 1 | `CG-E109` |

## 6. 남은 한계(문서화된 것)

- soft 타임아웃은 스레드를 죽이지 못한다 → `run`(프로세스 킬)만 하드 보장. `stuck`으로 가시화.
- DNS 해석은 데드라인을 넘길 수 있다 → `CG-W013`, `run`만 차단.
- 다중 호스트 공유 서킷은 범위 밖(v2 Redis 후보).
- Windows 전용 경로(`taskkill /T`, `CREATE_NEW_PROCESS_GROUP`)는 CI 매트릭스에서만 검증한다(이 환경은 POSIX).
