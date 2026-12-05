# run-journal 구현 계획 (v3.1 계약)

> **한 줄**: 무인 실행이 중간에 죽어도 **어디까지 했는지**를 SQLite 한 파일에 남기고, 재시작한 프로세스가 **이미 끝난 단계는 건너뛰고**, 끝났는지 모르는 단계는 **다시 실행하지 않고 먼저 확인하게** 만드는 표준 라이브러리 전용 실행 원장(`run-journal`). 워치독이 만료된 리스와 승인 대기를 걷어내고, 상태 변화는 **이벤트 체인**으로, 꼬리 절단·스냅샷 롤백은 **저널 밖 앵커**로 탐지한다.
>
> 근거: `repos/tech-archive/00-threads-automation-inbox/2026-12-05-unattended-run-journal.md`(`5-#5`), `2026-12-04-sqlite-durable-workflow-state.md`, `2026-12-03-silent-queue-deadmans-switch.md`, `2026-12-05-circuit-breaker-bulkhead.md`, **`handoffs/🔎-검증-5-run-journal-감사/AUDIT-CHECKLIST.md` v1(87건 실측)** 과 그 심사 결과 **`AUDIT-REPORT.md`(v2 심사: 치명 0·중대 5·경미 11)**.
>
> **문서 선행 원칙**: 이 커밋에는 **계획만** 있다. 패키지 코드·테스트 코드는 P1부터 별도 커밋으로 넣는다.

---

## 0. 문서 상태

### 0.1 상태

| 항목 | 값 |
|---|---|
| 단계 | **계약 v3.1 — `AUDIT-REPORT.md` 중대 5·경미 11 + Verifier 재심사 R-1을 반영 → 구현 P1 착수** |
| 버전 | v3.1 (2026-12-05) |
| 작성 | Builder 에이전트 |
| 심사 | `AUDIT-CHECKLIST.md` v1 → v2 선제 반영 → **`AUDIT-REPORT.md`(v2 심사) M-1~M-5·N-1~N-11을 v3에서 전부 닫음** |
| 담는 것 | 문제 정의, 보증 범위, 아키텍처, SQLite DDL(세대 행·의도·앵커), 상태 머신, 원자적 claim SQL, INTENT/UNCERTAIN 2단 확정, 승인 CAS 3경로, 워치독 스윕 SQL, 해시 체인+앵커, 경쟁 방어표, 시계 정책, 함수 시그니처, CLI 15명령·종료 코드·JSON, 실패 코드, 테스트 168, P1~P5 |
| 담지 않는 것 | 구현 코드, 분산(다중 호스트) 원장, 외부 API의 exactly-once, 인증·권한, GUI, 단계 의존성(DAG), 이벤트 pruning |

**v1 → v2에서 구조가 바뀐 곳** (감사 실측이 요구한 것)

| # | v1 | v2 | 근거 |
|---|---|---|---|
| 1 | `steps` 한 행을 계속 덮어씀 | **세대(generation)마다 새 행**. PK `(run_id, step_id, generation)`, 현재 세대 = `MAX(generation)`. 단말 행 불변 | WD-05(옛 세대 완료가 새 세대를 COMPLETED로), SQ-17(단순 `fetchone()`이 옛 세대를 반환) |
| 2 | `effect` 컬럼(3값) | **`intents` 테이블**(키 PK, `INTENT`/`CONFIRMED`/`VOID`) + 파생 `UNCERTAIN`. 발신 **전에** 의도 예약 | E2E-01(2회 발신), E2E-03(0회 발신·성공), ID-02 |
| 3 | 승인 만료 판정을 파이썬에서 | **SQL 한 문장의 조건부 UPDATE** — `approval_deadline > ? AND state='WAITING_APPROVAL' AND generation=?` | AP-01(200/200) → AP-02(0/200) |
| 4 | 워치독 UPDATE에 상태 조건만 | **`lease_expires_at <= ?` + `generation=?`** 를 쓰기 SQL에 재확인 | WD-08(살아 있는 워커) → WD-09, WD-06(gen 3) |
| 5 | `inspect --head` 출력만 | **저널 밖 앵커 파일**(`<db>.anchor`)을 매 커밋 뒤 원자적으로 갱신, 검증 시 대조 | CH-03(꼬리 2건 삭제 통과), CH-08(스냅샷 롤백 통과), CH-07(같은 파일 앵커는 함께 사라짐) |
| 6 | `busy_timeout` 기본값 의존 | **명시 설정 + 호출 데드라인으로 상한** | SQ-04, SQ-10(240 lock 오류) |
| 7 | µs 정수 | **REAL 초(`time.time()`)** — 영속은 벽시계, 구간만 monotonic | G-01, CK-03(재부팅 후 10시간) |
| 8 | (언급 없음) | **Windows에서 `os.kill(pid, 0)` 금지** — liveness는 리스로만 | H-01 (Windows에서 `os.kill(pid,0)`은 프로세스를 죽인다) |

**v2 → v3에서 바뀐 곳** (`AUDIT-REPORT.md` M-1~M-5·N-1~N-11)

| # | v2 | v3 | 근거 |
|---|---|---|---|
| 9 | `pure=0` + `intents` 행 없음 → 파생 `effect=NONE`(안전 재큐) | **`UNCERTAIN`**(`may_have_run=1`). `intent_free=1`, 즉 `step --no-intent`로 **명시한 세대**만 `NONE` | M-1 (SIM2-01 이중 발신) |
| 10 | `PENDING` + `intent=CONFIRMED`가 클레임됨 | `step` 표에 **`PENDING`+CONFIRMED → 14** 행 신설. `fail --retryable`+`--effect applied`는 **`E109` 배타**(재시도 세대를 만들지 않는다) | M-2 (SIM2-02 재클레임) |
| 11 | `approval_digest IS NOT NULL`이어도 `--digest` 생략 승인 통과 | **digest 필수**(`E305`). `W005`는 **요청 본문이 없던** 승인에만 남긴다 | M-3 (SIM2-03 옛 승인 부활) |
| 12 | `E203`의 종료 코드가 표 두 곳에서 3/4 | **`E410`·`E411`(exit 4)** 로 이동, `E2xx` 표에서 삭제 | M-4 |
| 13 | 종료 run의 단계를 requeue하면 run이 닫힌 채 → `start`가 10 | 재개 전이가 **run을 `ACTIVE`로 되돌리고 `run_state_repaired`** 를 남긴다. `start`는 재개된 run을 **0(resumed)** 으로 처리 | M-5 (SIM2-04) |
| 14 | `recover --effect none`(S21)은 `max_attempts`를 안 올림 | S21도 S22처럼 **상향**, `--max-attempts` 적용 | N-1 (SIM2-05-1) |
| 15 | 커밋마다 앵커 파일을 무조건 다시 씀 | **현재 앵커 `seq`보다 클 때만** 갱신. 하트비트 커밋은 앵커를 갱신하지 않는다 | N-2 |
| 16 | `run_state_repaired`가 정의만 됨 | M-5의 재개 이벤트로 사용(N-3) | N-3 |
| 17 | `intents.idempotency_key` 전역 유일 위반의 실패 코드 없음 | **`E313`**(다른 단계가 쓰는 키, exit 1) | N-5 |
| 18 | `complete --effect applied`의 `--ref` 선택 | `pure=0`에서 `--ref` 없으면 **`W021`** | N-6 |
| 19 | `E311`이 `E1xx` 표에 있음(번호는 3xx) | **`E3xx` 표(exit 1)** 로 이동 — 코드·표 정합 | N-7 |
| 20 | 경고 번호 빈칸(`W002`·`W010`~`W012`) | **예약**으로 명시 | N-8 |
| 21 | lock 경합 시 명령 하나가 최악 ~30초 | 상한 문서화 + 전역 **`--busy-ms`** | N-9 |
| 22 | `--effect none`이 사유 없이 `VOID`를 남김 | **`--reason` 필수** + `inspect`에 `human-void` 표시 | N-10 |
| 23 | S28 `from` 표기가 `(step 없음)/PENDING, pure=0` | 표기 통일 | N-11 |

### 0.2 확정 결정 (ADR-lite)

| # | 결정 | 이유 |
|---|---|---|
| D1 | 상태는 **SQLite 한 파일**(WAL)에 두고, 모든 쓰기는 **짧은 `BEGIN IMMEDIATE` 트랜잭션 1개** 안에서 끝낸다 | cron은 실행마다 프로세스가 새로 뜬다. 암묵 DEFERRED는 300건 중 240건을 조용히 잃고 lock 오류도 0건이었다(SQ-09). IMMEDIATE+5000ms는 300/300(SQ-11) |
| D2 | `synchronous=FULL` 기본, `--synchronous normal`은 명시적 선택 | 완료 기록의 내구성이 상품. 실측 커밋 비용 9.11ms(작업 FS, CO-02), fsync 4.36ms(TL-08). 단계 전이는 분당 수 건이라 감당된다 |
| D3 | 단계 상태는 **brief가 정한 8개**만. 실행(run) 상태는 파생값 7개(`ACTIVE`·`PAUSED_FOR_APPROVAL`·`COMPLETED`·`PARTIAL`·`FAILED`·`CANCELED`·`INCOMPLETE`) | 상태를 늘리면 전이표가 곱해진다. "보냈는지 모름"은 상태가 아니라 **의도(intent) + 파생 `UNCERTAIN` + 종료 코드 14**로 표현 |
| D4 | 영속 시각은 **`time.time()` REAL 초(UTC)**, 프로세스 안 대기는 **`time.monotonic()`**. `Clock` 하나로만 접근 | monotonic 원점은 부팅 시각이다. 재부팅 전 저장한 "+60초"는 재부팅 뒤 10.1시간 뒤로 보였다(CK-03) |
| D5 | 재시도·재큐는 **같은 `step_id`의 새 행(`generation+1`)**. 현재 세대는 `MAX(generation)` 뷰로만 조회하고, 단순 `fetchone()`을 금지한다 | 옛 세대 워커의 완료가 새 세대를 `COMPLETED`로 만들면 **실행되지 않은 재시도가 성공으로 보고**된다(WD-05). 단순 조회는 옛 세대를 돌려준다(SQ-17) |
| D6 | 부작용은 **2단 확정**: `intent`(발신 전 커밋, 외부 멱등 키) → 외부 호출 → `complete --effect applied`(확정). 예약만 남고 끝난 단계는 **`UNCERTAIN`** 으로 보고하며 자동 재실행을 거부한다. **`pure=0`인데 예약 행이 없는 것도 "효과 없음"이 아니라 "모름"이다**(M-1) — `intent_free=1`로 명시한 세대만 예외 | 저널만으로는 "발신 후 완료 기록 전 사망"(E2E-01, 2회)과 "완료 먼저 기록 후 발신 전 사망"(E2E-03, 0회·성공)을 둘 다 막지 못한다. 외부 멱등 키 + 예약이 있어야 1회가 된다(E2E-02) |
| D7 | 단말 상태는 **불변**. 단말에서 나가는 유일한 길은 **새 세대 행**(`recover --requeue`, `step`의 안전 재큐) | 조건 없는 UPDATE는 `COMPLETED`를 `TIMED_OUT`으로(WD-01), `TIMED_OUT`을 `COMPLETED`로(WD-03) 조용히 덮는다 |
| D8 | 승인 TTL 만료는 기본 **에스컬레이션**(`DEAD_LETTER`). `--on-expire deny`면 `CANCELED`. 늦은 승인은 **거절 + 기록** | 지난 승인이 되살아나면 아무도 보지 않은 결제가 나간다(AP-04). 자동 승인은 절대 없다 |
| D9 | 승인은 단계를 **`PENDING`** 으로 되돌린다(승인자는 효과를 실행하지 않는다) | "누가 실제로 보냈나"를 흐리지 않는다 |
| D10 | 모든 상태 변화는 **같은 트랜잭션 안에서 해시 체인 이벤트 ≥1건**. append는 `BEGIN IMMEDIATE`가 직렬화한다 | 상태와 저널이 두 저장소면 그 사이 창이 생긴다(F-08). 한 트랜잭션이면 둘 다 롤백된다(SQ-19) |
| D21 | **`--no-intent`는 세대의 선언**이다: `step --no-intent`가 `intent_free=1`을 세대 행에 새긴다. 그 세대만 만료 시 `effect=NONE`으로 파생된다 | 도구가 재실행 여부를 정하는 유일한 예외를 **명시적·감사 가능한 플래그**로 만든다(M-1). `--pure`는 효과가 없는 단계, `--no-intent`는 효과가 있지만 예약 없이 돌리는 단계 |
| D22 | **종료 run의 단계가 다시 열리면 run도 다시 연다**(`run_state_repaired`) | requeue했는데 run이 `PARTIAL`로 남으면 `start`가 10을 돌려주고 스크립트가 재개 단계를 실행하지 않는다(M-5) |
| D11 | **현재 상태 = `steps`의 현재 세대 행, 이력 = 과거 세대 행 + `events`** | 상태를 두 곳에 두지 않는다. 과거 세대는 지우지 않는다(감사·재개 판단의 재료) |
| D12 | 계획 단계는 **선언만**, 행을 미리 만들지 않는다. 종료 시 계획 대비 행이 없는 단계가 있으면 run `INCOMPLETE` | "0건 수집"처럼 조용히 건너뛴 단계를 성공으로 닫지 않는다 |
| D13 | 설정 파일 없음. 값은 **플래그 + 환경변수**(`RUN_JOURNAL_DB`, `RUN_JOURNAL_UNATTENDED`) | 설정 파일은 오타·우선순위·검증 표면을 늘린다 |
| D14 | `:memory:` DB 거부 | 이 도구의 보증은 프로세스 간 공유다. 메모리 DB는 WAL을 조용히 무시한다(SQ-06) |
| D15 | **게이트 명령**(`start`·`step`)만 의미 코드(10·11·12·13·14·16)를 돌려주고, **보고 명령**은 기록 성공 시 0 | 스크립트 분기를 한 곳에 모은다 |
| D16 | 표준 라이브러리만, `assert` 금지, Python 3.10+, **`RETURNING`/`ON CONFLICT DO UPDATE` 미사용** | 3.10 배포판 SQLite(3.37~3.40)에서도 같은 SQL이 돈다(E-12). `-O`에서도 불변식이 살아 있어야 한다(PX-01) |
| D17 | DB는 XDG/`%LOCALAPPDATA%`, POSIX `0600`. 앵커는 **DB 밖 별도 파일** | 실행 원장에는 결과 참조·승인자 이름이 들어간다 |
| D18 | 이벤트 pruning 없음(v1) | 체인을 자르면 무결성 검증이 깨진다. 보존 정책이 필요해지면 세그먼트 앵커가 먼저다(F-06) |
| D19 | Windows에서 프로세스 생존을 **`os.kill(pid, 0)`로 확인하지 않는다**. 생존은 리스/하트비트로만 판정 | Windows의 `os.kill`은 `sig=0`이어도 **TerminateProcess로 대상을 죽인다**(H-01). `owner`는 표시용 |
| D20 | 무인 모드(`--unattended`)에서 **부작용 단계는 실행하지 않고 승인 대기로 라우팅**한다 | 아카이브 (C): "무인 실행에서는 발송·게시·결제를 하지 않는다. 초안과 승인 요청만" |

### 0.3 brief 대응표

| brief 요구 | 어디서 닫나 |
|---|---|
| Python 3.10+ 표준 라이브러리만, 외부 의존성 0, `assert` 금지 | D16 · §16.14 T144~T145 · §19 A1 |
| Windows + Linux 호환 | §4.1 · D19 · T149~T151 · CI(ubuntu/windows) |
| SQLite WAL + `BEGIN IMMEDIATE` + lease/heartbeat | §4.2~§4.3 · T13~T26 · T121~T124 |
| `pure=0` + 예약 없음 = 모름(M-1), `PENDING`+CONFIRMED 격리(M-2), digest 필수(M-3), 종료 코드 정본(M-4), 재개가 run을 연다(M-5) | §5.2 · §6.3 · §6.4 · §8.2 · §15 · T159~T168 |
| `run_id`, `step_id`, `idempotency_key` | §5.1 DDL · §5.2 의도 · T49~T52 |
| `PENDING → RUNNING → WAITING_APPROVAL → COMPLETED/FAILED/TIMED_OUT/CANCELED/DEAD_LETTER` | §6.1~§6.4 전이표 S1~S28 |
| 워치독(heartbeat 만료·스턱 감지·재시작 고아 복구/격리) | §7.6 · §9.5 · §14.11~§14.12 |
| 승인 대기 상한(TTL, 에스컬레이션, 중복·지연 승인 거절) | §8 · §14.6~§14.8 |
| 해시 체인/append-only로 변조·누락 탐지 | §10 — 이벤트 체인(변조·중간 삭제) + 저널 밖 앵커(꼬리 절단·롤백) · §14.13 |
| CLI 14명령 | §14.1~§14.15 (+감사 요구로 `intent` 1개 추가 = 15) |
| Opus급 PLAN | 전문 |

### 0.4 이웃 프로젝트와의 경계

| 프로젝트 | 맡는 것 | run-journal과 겹치지 않는 이유 |
|---|---|---|
| `circuit-guard` (`5-#3`) | 외부 호출의 **시간·동시성** 보호 | 저쪽은 "이번 호출이 언제 끝나나", 여기는 "이 작업이 어디까지 갔나" |
| `cron-guard` | 스케줄 정의·실행 증거 | 저쪽은 "언제 돌았나", 여기는 "그 실행이 끝났나·무엇을 했나" |
| dead man's switch | 마지막 성공 시각 ping | 저쪽은 "돌았나", 여기는 **"끝났나 + 어디까지 했나"** |
| `litellm-budget-gate` | 지출 상한 | 여기는 돈을 세지 않는다. 발송·결제 **전에** 사람 승인을 걸 뿐이다 |

### 0.5 감사 치명 함정 8개 ↔ 이 계획의 닫는 곳

| # | 함정(실측) | 닫는 곳 | 검증 |
|---|---|---|---|
| 1 | 완료 기록 전 사망 → 재실행 → **2회 발신**(E2E-01) / 완료 먼저 → **0회·성공**(E2E-03) | §5.2 `intents`, §9.1~§9.4 2단 확정, §14.5 `intent` | T49~T60, T152~T154 |
| 2 | 옛 세대 완료가 새 세대를 닫음(WD-05), 단순 조회가 옛 세대(SQ-17) | §5.1 세대 행·`MAX(generation)` 뷰, §6.2 PK, §13.4 `current_step()` | T40, T41, T44 |
| 3 | 만료 뒤 지연 승인 **200/200 수락**(AP-01) | §8.2 SQL 조건부 UPDATE 3문장(승인·거절·만료) | T71~T80 |
| 4 | 워치독이 살아 있는 워커를 `TIMED_OUT`(WD-08), 워치독 2개가 세대 2회 증가(WD-06) | §7.6 스윕 SQL(`generation=?`, `lease_expires_at<=?`) | T87~T92 |
| 5 | 꼬리 2건 삭제·스냅샷 롤백 **탐지 실패**(CH-03·CH-08) | §10.3 저널 밖 앵커 + `inspect --verify` | T111~T115 |
| 6 | 암묵 DEFERRED가 240/300 손실, lock 오류 0(SQ-09) | §4.3 `BEGIN IMMEDIATE` + busy 5000 명시 + lock≠실패 | T13~T18, T123~T124 |
| 7 | monotonic 저장 → 재부팅 후 **10시간 정지**(CK-03) | §12 wall/mono 분리, `ManualClock` 재부팅 테스트 | T07~T11 |
| 8 | Windows `os.kill(pid,0)`이 **프로세스를 죽임**(H-01) | §7.1·§13.2 `owner`는 표시용, liveness는 리스만, 소스 스캔 | T144 |
| 9 | `pure=0` + 예약 없음이 "효과 없음"으로 오판 → **자동 재실행**(M-1) | §5.2 파생 표, §6.3, §7.6, §9.1 | T101, T159, T160 |
| 10 | `fail --retryable --effect applied` → CONFIRMED + PENDING (**M-2**) | §6.3 `PENDING`+CONFIRMED 행, §14.10 `E109` | T161 |
| 11 | digest 생략 승인이 **옛 요청**을 통과(M-3) | §8.2 `--digest` 필수 | T162 |
| 12 | `E203` 종료 코드 불일치(M-4) | §15.2·§15.4 | T163 |
| 13 | requeue 후 run이 안 열려 `start`가 10(M-5) | §6.4 재개, §14.4 | T164 |

---

## 1. 문제 정의와 원칙

### 1.1 무엇을 막는가

| # | 실패 | 실제 모습(실측) | 이 도구의 대응 |
|---|---|---|---|
| F1 | **재시작 재실행** | 발신 성공 → 완료 기록 전 사망 → 재시작이 처음부터 다시 → **2회 발신**(E2E-01) | `COMPLETED` 세대 건너뛰기 + 부작용은 **INTENT 예약 후에만** + `UNCERTAIN`은 자동 재실행 금지 |
| F2 | **조용한 미발신** | 완료를 먼저 기록하고 발신 전 사망 → **0회 발신·성공 보고**(E2E-03) | `COMPLETED`는 발신 **뒤** 확정만. `intent` 없는 `--effect applied` 거부 |
| F3 | **승인 무한 대기·부활** | 만료된 승인이 되살아나 결제(AP-04), 또는 영원히 대기 | 승인 TTL + SQL 쓰기 시점 재확인 + 늦은 승인 거절 |
| F4 | **고아 실행** | 워커가 사라지고 `RUNNING`만 남는다 | 리스 만료 → 워치독 `TIMED_OUT`, `inspect`가 "확인 필요" |
| F5 | **조용한 누락** | 계획한 3단계 중 2단계만 돌고 성공으로 닫힘 | 계획 누락 → run `INCOMPLETE` |
| F6 | **사후 변조·절단** | 이벤트를 지우거나 120건 시점으로 되돌림(CH-08) | 해시 체인 + 저널 밖 앵커 |

### 1.2 만드는 증거

1. **어디까지 했나** — 현재 세대, 상태, 시도, 마지막 이벤트.
2. **무엇을 하려 했나** — `intents`(외부 멱등 키, payload digest, 예약/확정/무효).
3. **누가 했나** — `owner`, 승인자, 복구자, 각 명령의 `actor`.
4. **변조되지 않았나** — `prev_hash` 체인 + `meta.chain_head/len` + **저널 밖 앵커**.

### 1.3 원칙

- **모르면 멈춘다(fail-closed).** `UNCERTAIN`은 다시 실행하지 않는다.
- **한 세대의 전이는 한 트랜잭션.** 늦게 도착한 쪽은 state를 덮지 못한다.
- **현재 상태는 `MAX(generation)` 행 하나.** 조회는 뷰로만.
- **읽기 명령은 쓰지 않는다.** `inspect`·`doctor`는 만료를 "보여주기"만 한다.
- **시계가 틀려도 중복 효과는 없다.** 시계는 생존 판정에만, 안전은 `generation`+`intents`가 담보한다.

---

## 2. 보증 범위와 신뢰 경계

### 2.1 TCB (신뢰하는 것)

| 대상 | 신뢰 내용 |
|---|---|
| 로컬 FS + SQLite | 커밋된 트랜잭션은 원자적이고 WAL 복구는 SQLite가 한다(SQ-16: kill -9 뒤 integrity ok) |
| 단일 호스트 | 같은 DB를 쓰는 프로세스가 같은 벽시계를 본다(오차 수 초) |
| 호출 스크립트 | `idempotency_key`가 같은 작업을 가리키고, **발신 전에 `intent`를 부르고**, 발신 결과를 안다 |
| 외부 시스템 | `external_key`를 멱등 키로 받아 중복 호출을 흡수한다(없으면 `UNCERTAIN`은 영구히 사람 몫) |
| DB 파일 권한 | `0600` |

### 2.2 보증하는 것

| # | 보증 |
|---|---|
| G1 | 같은 `(run_id, step_id)`의 **현재 세대**는 항상 하나(`MAX(generation)`)이고, 동시에 하나의 유효 리스만 있다 |
| G2 | 한 세대의 상태 전이는 **기대 상태 + 세대 + 토큰**이 일치하는 쪽 하나만 성공한다. 워치독이 `TIMED_OUT`을 찍은 뒤 워커의 `complete`는 **덮어쓰지 못한다**(세대 불변·상태 조건) |
| G3 | 옛 세대 워커의 완료는 **새 세대에 닿지 못한다**(행이 다르다) |
| G4 | 부작용 단계는 `intent` 예약 없이 "적용됨"으로 확정할 수 없다 |
| G5 | `INTENT`로 남은 단계는 **자동 재실행되지 않는다**(`UNCERTAIN`, exit 14) |
| G6 | 승인 TTL이 지난 뒤 도착한 승인은 **승인으로 처리되지 않는다**(SQL 재확인 + 거절 이벤트) |
| G7 | 같은 승인에 대한 중복 승인은 **한 번만** 유효하다(상태+세대 CAS) |
| G8 | 상태 변화와 이벤트는 **함께 커밋되거나 함께 사라진다** |
| G9 | 커밋된 이벤트의 **중간 변조·중간 삭제**는 체인이, **꼬리 절단·스냅샷 롤백**은 앵커가 탐지한다 |
| G10 | 계획한 단계가 실행되지 않은 run은 `COMPLETED`로 닫히지 않는다 |
| G11 | 무인 모드에서 부작용 단계는 **실행되지 않는다**(승인 대기로 라우팅) |

### 2.3 보증하지 못하는 것 (결과·문서에 항상 기록)

| # | 못 하는 것 | 이유 / 대안 |
|---|---|---|
| N1 | **외부 효과의 exactly-once** | 원장은 "다시 실행하지 않을 근거"를 줄 뿐, 외부 API의 중복을 막지 못한다. **외부 멱등 키**(예: 메일 `Message-ID`)를 실제 호출에 넘겨야 한다(E2E-02) |
| N2 | **DB 쓰기 권한자의 완전 변조** | 해시 체인은 비밀 키 없는 무결성이다. 체인 전체 재계산 + 앵커 파일 수정은 탐지되지 않는다. 앵커를 **다른 저장소**(모니터 로그·상위 저장소)에 복사하면 그 시점 이후는 잡힌다 |
| N3 | **승인자 인증** | `--by`는 주장일 뿐이다. `--digest`로 내용 결속만 한다 |
| N4 | **다중 호스트 공유** | SQLite 파일 공유는 NFS/SMB에서 잠금이 깨진다. 미지원 |
| N5 | **단계 의존성·병렬 스케줄링** | 단계는 독립 키. 순서는 호출 스크립트가 정한다 |
| N6 | **재시도 백오프·타이머** | 이 도구는 재시도를 "허용/거부"만 판정한다 |
| N7 | **외부 조회 API가 없는 부작용의 판정** | `UNCERTAIN`은 사람 또는 `recover --check`(호출자 명령)만 푼다 |
| N8 | **앵커 파일과 DB의 원자적 동시 갱신** | 커밋 직후 앵커 쓰기 사이에 크래시하면 `anchor_stale`(정상)로 보인다. 꼬리 절단과 구분하기 위해 DB seq < anchor seq만 절단으로 판정한다 |

> **N1이 이 설계의 중심이다.** `run-journal`은 "중복 발송을 막는 도구"가 아니라 **"중복 발송을 하지 않을 근거를 남기는 도구"**다. README·`--help`·`inspect`가 이 문장을 반복한다.

---

## 3. 아키텍처

### 3.1 두 가지 사용 모드

| 모드 | 쓰는 법 | 특징 |
|---|---|---|
| **게이트(CLI)** — 기본 | 스크립트 단계 앞뒤에 `step`/`intent`/`complete` 세 줄 | 기존 스크립트를 고치지 않고 감싼다. 종료 코드로 분기 |
| **라이브러리(API)** | `from run_journal import Journal` | 같은 프로세스에서 `Lease`를 들고 다닌다. CLI는 얇은 껍데기 |

### 3.2 계층

```
cli.py            argparse, 종료 코드, 사람/JSON 렌더링
journal.py        공개 API(Journal) — 전이·검증·이벤트 조합
sweep.py          워치독/복구 엔진(만료 리스·승인, run 상태 재계산)
store.py          연결·PRAGMA·트랜잭션·스키마·이벤트 append·앵커
hashchain.py      canonical bytes, event hash, chain verify + anchor compare
canonical.py      JSON 정규화(정렬·구분자·NaN 금지)
models.py         dataclass/enum (Run, Step, Intent, Lease, Event)
clock.py          Clock(wall, monotonic), RealClock, ManualClock
errors.py         예외 ↔ 실패 코드 ↔ 종료 코드
doctor.py         읽기 전용 점검(+ 제한적 --fix)
selftest.py       내장 30 시나리오
```

### 3.3 한 번의 실행 흐름 (부작용 단계 포함)

```text
[02:00 cron]
  start  --run daily-digest-20261205 --steps fetch,summarize,send_mail
  step   --run … --step fetch --key-input inputs/fetch.json      # 0 실행 / 10 완료 / 11 승인 / 14 확인
      … 작업 …
  complete --run … --step fetch --token $T --result '{"items":12}'

  step   --run … --step send_mail --key-input inputs/mail.json   # 0
  intent --run … --step send_mail --token $T \
         --external-key "daily-20261205-mail" --payload-digest sha256:ab12…   # 발신 전 예약
      … 외부 API 호출 (external_key 를 멱등 키로 전달) …
  complete --run … --step send_mail --token $T --effect applied --ref "msg:1234"

[발신 직후 사망]
[02:05 다음 cron]
  step send_mail → 14 (intent=INTENT → UNCERTAIN, may_have_run=1)
      → 스크립트는 멈추고 "확인 필요"를 보고한다
[사람/조회 스크립트]
  recover --run … --step send_mail --effect applied --ref "msg:1234"   # 발신 1회, 재실행 없음
  # 또는 recover --effect none → 새 세대 PENDING → 재실행
```

### 3.4 파일 레이아웃 (구현 시)

```
run-journal/
  README.md                 (P5)
  docs/PLAN.md              (이 문서)
  docs/ARCHITECTURE.md      (P5)
  docs/RUNBOOK.md           (P4)
  run_journal/
    __init__.py  __main__.py  errors.py  clock.py  canonical.py
    hashchain.py  models.py  store.py  journal.py  sweep.py
    doctor.py  selftest.py  render.py  cli.py
  bin/run-journal           (POSIX sh)
  bin/run-journal.cmd       (Windows)
  scripts/bench.py          (P5: 처리량·검증 비용 측정)
  tests/test_*.py           (15 파일)
  .github/workflows/ci.yml  (P5)
```

---

## 4. 저장소

### 4.1 DB·앵커 경로

| 항목 | 값 |
|---|---|
| Linux | `$XDG_STATE_HOME/run-journal/journal.db` (없으면 `~/.local/state/run-journal/journal.db`) |
| Windows | `%LOCALAPPDATA%\run-journal\journal.db` |
| macOS | `~/Library/Application Support/run-journal/journal.db` |
| 덮어쓰기 | `--db PATH` > `RUN_JOURNAL_DB` > 기본값 |
| 앵커 | 기본 `<db>.anchor`, `--anchor PATH`로 변경, `--no-anchor`로 끔(경고 `W015`) |
| 디렉터리 | 없으면 `mkdir(parents=True)`, POSIX `0700` |
| 파일 | 생성 시 `0600`(DB·앵커·토큰). 원자 교체는 같은 디렉터리 temp + `os.replace` |
| `:memory:` | **거부**(`RJ-E104`) — WAL이 조용히 무시된다(SQ-06) |
| 네트워크 FS | 미지원. 경로가 `//`·`\\\\`면 `doctor` 경고(`W012`) |
| 한글·공백 경로 | 지원(pathlib). T149 |

### 4.2 연결·PRAGMA

```python
conn = sqlite3.connect(str(path), timeout=busy_s, isolation_level=None,
                       check_same_thread=False)
conn.execute("PRAGMA journal_mode=WAL")      # 트랜잭션 밖에서 1회. 결과가 'wal'인지 확인
conn.execute("PRAGMA synchronous=FULL")      # --synchronous normal 로 낮출 수 있다
conn.execute("PRAGMA busy_timeout=%d" % busy_ms)
conn.execute("PRAGMA foreign_keys=ON")
conn.execute("PRAGMA wal_autocheckpoint=1000")
```

- **스레드당 연결 1개**(`threading.local()`). 연결을 만든 스레드만 쓴다(다른 스레드 사용은 `ProgrammingError`, SQ-15).
- `busy_ms = min(5000, max(100, int(timeout_s*1000) - 100))` — 호출 데드라인보다 길지 않게(E-02). 기본 `timeout_s=30`.
- `BEGIN IMMEDIATE`는 `isolation_level=None`에서 **명시적으로** 실행한다. 암묵 DEFERRED 금지.
- `PRAGMA journal_mode=WAL`은 **트랜잭션 안에서 실행 금지**(SQ-07: `cannot change into wal mode from within a transaction`).
- `RETURNING`·`ON CONFLICT DO UPDATE`·`STRICT` 테이블 미사용(E-12).

### 4.3 트랜잭션 규칙

| 규칙 | 내용 |
|---|---|
| TX-1 | 상태를 읽고→판정하고→쓰는 모든 경로는 **하나의 `BEGIN IMMEDIATE`** 안에서 |
| TX-2 | 트랜잭션 안에서 `sleep`·네트워크·콜백·서브프로세스 금지 |
| TX-3 | `SQLITE_BUSY`/`database is locked`는 **지터 백오프로 최대 5회** 재시도. 소진 시 `StoreBusy` → exit 3, **상태 변경 없음**. 잠금 오류는 재시도·판정 불가 대상이며, 단계 상태를 바꾸지 않는다 |
| TX-4 | 예외 시 `ROLLBACK` 보장. 부분 커밋 금지 |
| TX-5 | 스키마 생성은 `user_version=0`일 때만, `IMMEDIATE` 안에서 1회 |
| TX-6 | `user_version != 1`이면 거부(`RJ-E204`, exit 4). 자동 마이그레이션 없음 |
| TX-7 | 동시 초기화 경쟁은 `CREATE TABLE IF NOT EXISTS` + `IMMEDIATE` + `user_version` 재확인 |
| TX-8 | 시각은 **파이썬에서 계산해 REAL로 바인딩**. `strftime('%s','now')`(문자열·초 절단)·`julianday` 금지 |
| TX-9 | CAS 성공은 **커밋 전 `rowcount`**로 확인. 0이면 재조회 후 재판정(최대 1회) |
| TX-10 | 이벤트 append + `meta.chain_head/len` + 앵커 갱신은 **상태 변경과 같은 트랜잭션**(앵커 파일 쓰기는 커밋 뒤) |
| TX-11 | 새 세대 생성은 **현재 세대가 단말일 때만**, 같은 트랜잭션에서. 두 세대가 동시에 비종료가 될 수 없다 |

### 4.4 `synchronous`와 처리량 (실측 근거)

| 항목 | 값 | 출처 |
|---|---|---|
| WAL + `synchronous=FULL` 개별 커밋(작업 FS) | **9.11ms/건(110 tx/s)** | CO-02 |
| 레코드당 fsync | **4.36ms** | TL-08 |
| tmpfs | 119,912 tx/s | CO-01 |
| 5프로세스 × 60건, IMMEDIATE + busy 5000 | **300/300, 손실 0, 오류 0** | SQ-11 |
| 같은 조건, 암묵 DEFERRED | 60/300, 손실 240, 오류 0 | SQ-09 |

- **정책**: 명령 1회 = 커밋 1회. 상태 전이는 즉시 커밋한다(배치 없음 — F-08).
- 빈번한 쓰기는 하트비트뿐이다. 호출자는 `ttl`의 1/3 간격으로 보내고, 그보다 잦은 진행 로그는 이벤트(`note`)로 남기지 않는다.
- 수천 단계 배치는 `--synchronous normal`을 명시하고, `doctor`가 `W008`로 표시한다.

### 4.5 WAL 부산물·백업

- `journal.db-wal`, `journal.db-shm`를 함께 다룬다. 실행 중 복사 금지.
- 백업은 `sqlite3.Connection.backup()`(stdlib) 또는 `VACUUM INTO`. 종료 시 `wal_checkpoint(TRUNCATE)` 시도(실패 무시).
- **앵커 파일도 함께 백업**해야 복원 후 검증이 성립한다. 다만 앵커를 DB와 같은 스냅샷으로 되돌리면 CH-08(통째 롤백) 탐지가 약해진다 → 앵커는 **다른 주기·다른 위치**에 복사할 것을 권장.

---

## 5. 데이터 모델

### 5.1 DDL (schema v1)

```sql
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- schema_version='1', db_id(uuid4 hex), created_at(REAL),
-- chain_head(64 hex), chain_len(INT), clock_last_wall(REAL)

CREATE TABLE IF NOT EXISTS runs (
  run_id        TEXT PRIMARY KEY,
  title         TEXT,
  state         TEXT NOT NULL
                CHECK (state IN ('ACTIVE','PAUSED_FOR_APPROVAL','COMPLETED',
                                 'PARTIAL','FAILED','CANCELED','INCOMPLETE')),
  plan_steps    TEXT,                      -- 정규 JSON 배열, 최대 200
  meta_json     TEXT,                      -- 정규 JSON 객체, 8 KiB 상한
  created_by    TEXT,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL,
  closed_at     REAL
);
CREATE INDEX IF NOT EXISTS ix_runs_state_updated ON runs(state, updated_at);

-- 세대마다 한 행. 현재 세대 = MAX(generation). 단말 행은 불변.
CREATE TABLE IF NOT EXISTS steps (
  run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
  step_id              TEXT NOT NULL,
  generation           INTEGER NOT NULL CHECK (generation >= 1),
  state                TEXT NOT NULL
                       CHECK (state IN ('PENDING','RUNNING','WAITING_APPROVAL','COMPLETED',
                                        'FAILED','TIMED_OUT','CANCELED','DEAD_LETTER')),
  idempotency_key      TEXT NOT NULL,
  key_changed_at       REAL,
  attempt              INTEGER NOT NULL CHECK (attempt >= 1),
  max_attempts         INTEGER NOT NULL DEFAULT 2,
  pure                 INTEGER NOT NULL DEFAULT 0 CHECK (pure IN (0,1)),
  intent_free          INTEGER NOT NULL DEFAULT 0 CHECK (intent_free IN (0,1)),
                                     -- 1 = 이 세대는 부작용 예약을 하지 않겠다고 명시했다(M-1/D21).
                                     --        `--pure`와 함께 만료 시 `effect=NONE`을 허용하는 유일한 근거.
  owner                TEXT,                       -- 표시용. 생존 판정에 쓰지 않는다
  lease_token          TEXT,                       -- 32 hex, 세대마다 발급
  lease_ttl            REAL,
  lease_expires_at     REAL,
  max_step             REAL,                       -- 선택: 리스 연장 상한(초)
  hard_deadline        REAL,
  last_heartbeat_at    REAL,
  heartbeat_count      INTEGER NOT NULL DEFAULT 0,
  may_have_run         INTEGER NOT NULL DEFAULT 0 CHECK (may_have_run IN (0,1)),
  approval_state       TEXT NOT NULL DEFAULT 'NONE'
                       CHECK (approval_state IN ('NONE','PENDING','APPROVED','DENIED','EXPIRED')),
  approval_on_expire   TEXT NOT NULL DEFAULT 'escalate'
                       CHECK (approval_on_expire IN ('escalate','deny')),
  approval_reason      TEXT,
  approval_digest      TEXT,
  approval_requested_at REAL,
  approval_deadline    REAL,
  approval_decided_at  REAL,
  approval_actor       TEXT,
  approval_note        TEXT,
  planned              INTEGER NOT NULL DEFAULT 0 CHECK (planned IN (0,1)),
  started_at           REAL,
  finished_at          REAL,
  result_json          TEXT,
  result_hash          TEXT,
  result_ref           TEXT,                       -- 외부 id/url. 비밀값 금지
  error_code           TEXT,
  error_kind           TEXT CHECK (error_kind IS NULL OR error_kind IN
                       ('work','timeout','approval','orphan','policy','retry_exhausted')),
  error_text           TEXT,
  last_event_seq       INTEGER,
  last_event_hash      TEXT,
  created_at           REAL NOT NULL,
  updated_at           REAL NOT NULL,
  PRIMARY KEY (run_id, step_id, generation)
);
CREATE INDEX IF NOT EXISTS ix_steps_state_lease ON steps(state, lease_expires_at);
CREATE INDEX IF NOT EXISTS ix_steps_state_approval ON steps(state, approval_deadline);
CREATE INDEX IF NOT EXISTS ix_steps_run ON steps(run_id, step_id, generation DESC);
-- 같은 작업이 두 번 "완료"될 수 없다(재시도 행은 제외). A-05의 유니크 요구를 완료 행에 건다.
CREATE UNIQUE INDEX IF NOT EXISTS ux_steps_completed_key
  ON steps(run_id, step_id, idempotency_key) WHERE state='COMPLETED';

-- 현재 세대만. 모든 읽기·판정은 이 뷰를 쓴다(단순 fetchone 금지).
CREATE VIEW IF NOT EXISTS v_current_steps AS
SELECT s.* FROM steps s
WHERE s.generation = (SELECT MAX(s2.generation) FROM steps s2
                      WHERE s2.run_id = s.run_id AND s2.step_id = s.step_id);

-- 부작용 예약. 멱등 키당 한 행(전역 유일). 재시도 세대는 같은 행을 재사용한다.
CREATE TABLE IF NOT EXISTS intents (
  idempotency_key TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL,
  step_id         TEXT NOT NULL,
  generation      INTEGER NOT NULL,            -- 마지막으로 예약한 세대
  external_key    TEXT NOT NULL,               -- 외부 API에 넘기는 멱등 키
  payload_digest  TEXT,                        -- 의도한 본문 hash
  state           TEXT NOT NULL CHECK (state IN ('INTENT','CONFIRMED','VOID')),
  revision        INTEGER NOT NULL DEFAULT 1,
  created_at      REAL NOT NULL,
  updated_at      REAL NOT NULL,
  confirmed_at    REAL,
  result_ref      TEXT,
  resolved_at     REAL,
  resolved_by     TEXT,
  note            TEXT
);
CREATE INDEX IF NOT EXISTS ix_intents_state ON intents(state);
CREATE INDEX IF NOT EXISTS ix_intents_step ON intents(run_id, step_id, generation);

CREATE TABLE IF NOT EXISTS events (
  seq         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          REAL NOT NULL,
  run_id      TEXT,
  step_id     TEXT,
  generation  INTEGER,
  kind        TEXT NOT NULL,
  from_state  TEXT,
  to_state    TEXT,
  actor       TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}',       -- 정규 JSON 문자열
  prev_hash   TEXT NOT NULL,                    -- 첫 이벤트는 64개의 '0'
  hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_run_seq  ON events(run_id, seq);
CREATE INDEX IF NOT EXISTS ix_events_step_seq ON events(run_id, step_id, seq);
```

**저장 금지**: `meta_json`·`result_json`·`error_text`·`note`에 비밀번호·API 키·카드번호·세션 토큰을 넣지 않는다. 원장은 **참조**(`result_ref`)와 판정만 담는다. `--result`는 8 KiB 상한이고, 큰 본문은 파일·외부 저장소에 두고 경로/ID만 남긴다.

**이벤트 종류** — `run_created`, `run_closed`, `run_state_repaired`, `step_created`, `step_claimed`, `heartbeat`, `heartbeat_rejected`, `step_completed`, `step_failed`, `retry_scheduled`, `step_timed_out`, `step_stuck_warned`, `step_requeued`, `intent_reserved`, `intent_confirmed`, `intent_voided`, `approval_requested`, `approval_granted`, `approval_denied`, `approval_expired`, `late_approval_rejected`, `duplicate_decision`, `digest_mismatch`, `late_result_rejected`, `key_mismatch`, `effect_resolved`, `recover_force_expire`, `doctor_fix`, `note`.

**`steps.idempotency_key`에 전체 유니크 인덱스를 걸지 않는 이유**: 재시도·재큐 세대는 **같은 키를 재사용**하기 때문이다(같은 작업의 새 시도). 대신 ① **`intents.idempotency_key`가 PK**라서 "같은 키로 부작용 예약은 하나"가 DB 수준에서 보장되고, ② **완료 행 부분 유니크 인덱스**(`ux_steps_completed_key … WHERE state='COMPLETED'`)가 "같은 키로 두 번 완료"를 막는다(A-05·ID-01의 의도를 충족). `COMPLETED` 세대에 다른 키가 오면 16으로 거부하고, 종료 세대에 새 키가 오면 새 세대를 만든다(§6.3).

### 5.2 `intents` — 왜 별도 테이블인가

| 필드 | 없으면 생기는 일 |
|---|---|
| `idempotency_key` PK | 같은 부작용을 두 번 예약한다(ID-01). 전역 유일이라 "이 효과는 한 번만"이 DB 수준이 된다 |
| `external_key` | 외부 API에 넘길 키와 내부 키를 분리할 수 없다 |
| `payload_digest` | 승인자가 본 내용과 실제 발신 내용이 달라진다 |
| `state='INTENT'` | 발신 전 사망을 "아무 일 없음"으로 오판해 재실행한다(E2E-01) |
| `state='CONFIRMED'` | 발신 후 완료 기록 전 사망을 "완료"로 확정할 근거가 없다(E2E-02) |
| `state='VOID'` | 확실히 실패한 발신을 재시도할 수 없다 |

**상태 의미**

| 상태 | 뜻 | 파생 `effect` |
|---|---|---|
| 행 없음 + `pure=1` | 읽기·계산 단계. 부작용이 없다 | `NONE` |
| 행 없음 + `intent_free=1` | `step --no-intent`로 **예약 없이 실행한다고 명시한** 세대 | `NONE` |
| 행 없음 + `pure=0` + `intent_free=0` + 아직 `PENDING` | 실행 전. 아직 아무것도 하지 않았다 | `NONE` |
| 행 없음 + `pure=0` + `intent_free=0` + 실행 시작됨(`RUNNING`) | 예약 없이 실행 중 — **모름** | 조건부 `IN_FLIGHT`(리스 유효) / `UNCERTAIN`(리스 만료) |
| 행 없음 + `pure=0` + `intent_free=0` + 단말 | **보냈는지 모름**. 예약을 빠뜨린 스크립트·예외 경로·기존 코드 | **`UNCERTAIN`** (M-1) |
| `INTENT` + 현재 세대 `RUNNING` + 리스 유효 | 발신 진행 중 | `IN_FLIGHT` |
| `INTENT` + 그 외(단말·리스 만료·옛 세대) | **보냈는지 모름** | **`UNCERTAIN`** |
| `CONFIRMED` | 발신됨(외부 참조 있음) | `APPLIED` |
| `VOID` | 발신 안 됨(확정) | `NONE` |

- **핵심(M-1)**: `pure=0`에서 "예약 행이 없다"는 **"효과가 없었다"가 아니라 "효과 여부를 모른다"** 이다(§1.3 fail-closed). 그래서 만료·격리·재개 판정에서 `NONE`으로 취급하지 않고 `UNCERTAIN`으로 파생하며 `may_have_run=1`을 남긴다. `NONE`을 허용하는 세 근거는 **`pure=1`**, **`intent_free=1`**, 그리고 **`intents.state='VOID'`** 뿐이다.
- `intent` 재예약은 `VOID → INTENT`만 허용(`revision+1`, `generation` 갱신). `CONFIRMED`/`INTENT`는 거부.
- 재시도 세대는 **같은 키·같은 행**을 쓴다. 그래서 "같은 키로 새 예약"이 만들어지지 않는다.
- `intent_free`는 **세대에 새겨지고 줄어들지 않는다**. 새 세대는 이전 세대의 값을 그대로 받는다(§5.4). `complete --no-intent`는 아직 선언하지 않은 현재 세대에 이 값을 세우고 `W017`을 남긴다.

### 5.3 왜 세대마다 새 행인가 (v1과의 차이)

| 사건 | 한 행 + `generation` 컬럼 | **세대 행** |
|---|---|---|
| 옛 워커(gen1) 완료 | `WHERE step_id=?`면 gen2 행을 `COMPLETED`로 덮는다(WD-05 재현) | gen1 행만 대상. gen2는 그대로 `PENDING` |
| 현재 세대 조회 | `ORDER BY generation DESC`를 잊으면 옛 세대(SQ-17) | `MAX(generation)` 뷰 하나만 쓴다 |
| 재시도 이력 | 이벤트에만 남는다 | 행 자체가 남는다(결과·오류·종료 시각) |
| 단말 불변 | 컬럼을 덮어쓴다 | 새 행을 추가한다 |

### 5.4 컬럼 초기화 규칙 (새 세대)

| 컬럼 | 새 세대 값 | 근거 |
|---|---|---|
| `state` | `PENDING` | 아직 실행 전 |
| `attempt` | 재시도·재큐는 이전 + 1, **효과 확정 세대는 이전 값**(실행이 아니다) | 정책 판정 |
| `owner`/`lease_token`/`lease_expires_at`/`lease_ttl`/`hard_deadline` | `NULL` | 미초기화면 새 세대가 즉시 만료로 보인다(WD-06) |
| `last_heartbeat_at`/`heartbeat_count` | `NULL`/`0` | — |
| `started_at`/`finished_at` | `NULL` | 클레임/완료 시 설정 |
| `result_json`/`result_hash`/`result_ref` | `NULL` | 새 시도의 결과 |
| `error_code`/`error_kind`/`error_text` | `NULL` | — |
| `may_have_run` | `0` | 이전 세대의 값은 이전 행에 남는다 |
| `approval_state` | `APPROVED` 유지(같은 키) / `NONE`(키 변경) | 승인은 같은 작업에 유효 |
| `pure` | 이전 값 유지(효과 단계는 되돌릴 수 없다) | 안전 |
| `intent_free` | 이전 값 유지(D21 — 선언은 세대를 넘어 유지된다) | 재실행 판정의 근거를 새 세대에서도 같게 |
| `max_attempts` | 이전 값(단, `recover --max-attempts`·`recover --effect none`·`--requeue`가 상향 — N-1) | — |

### 5.5 보존·정리

| 데이터 | 보존 | 정리 |
|---|---|---|
| `steps` 과거 세대 | 영구 | 삭제 없음(v1). `inspect --generations`로 조회 |
| `intents` | 영구 | 삭제 없음. `VOID`도 감사 대상 |
| `events` | 영구 | pruning 없음(D18) |
| WAL | 자동 체크포인트 | 종료 시 `wal_checkpoint(TRUNCATE)` 시도 |

### 5.6 스키마 버전·손상

- v1만. `user_version=0` → 생성, `1` → 통과, 그 외 `RJ-E204`(exit 4).
- `integrity_check` 실패 시 **새 DB를 만들지 않는다.** `doctor`가 보고하고, 사용자가 원본을 `journal.db.corrupt-<ts>`로 옮긴 뒤 `init`한다(자동 rename 없음).
- 손상 전 백업이 있으면 `Connection.backup()`으로 복원하고 앵커를 대조한다.

---

## 6. 상태 머신

### 6.1 상태

| 상태 | 뜻 | 리스 | 다음 |
|---|---|---|---|
| `PENDING` | 실행 대기(신규·승인 후·재큐) | 없음 | `step` 클레임 |
| `RUNNING` | 한 소유자가 실행 중 | 있음 | 하트비트·완료/실패 |
| `WAITING_APPROVAL` | 승인 대기 | **없음**(고아 스윕 제외) | `approve`/`deny`/만료 |
| `COMPLETED` | 완료(결과 hash) | 없음 | `step` → 10 |
| `FAILED` | 실패(재시도 없음/포기) | 없음 | `recover --requeue`(새 세대) |
| `TIMED_OUT` | 보고 없이 시간 초과 | 없음 | **효과 확인** 또는 새 세대 |
| `CANCELED` | 사람이 거부·취소 | 없음 | `recover --requeue` |
| `DEAD_LETTER` | 자동 진행 불가, 사람 대기 | 없음 | `inspect` → `recover` |

### 6.2 전이표

`now`는 `clock.wall()`, `G`는 현재 세대. 모든 전이는 **`WHERE state=? AND generation=?`**(워커는 `+ lease_token=?`) CAS이며 `rowcount=1`만 성공한다.

| # | from(현재 세대) | 사건 | 가드 | to | 부수 효과 | 이벤트 |
|---|---|---|---|---|---|---|
| S1 | (run 없음) | `start` | — | run `ACTIVE` | `plan_steps` 저장 | `run_created` |
| S2 | (step 없음) | `claim` | run 존재 | `PENDING`→`RUNNING` | gen 1, attempt 1, `step_created`+`step_claimed` | 2건 |
| S3 | `PENDING` | `claim` | 토큰 새로 발급 | `RUNNING` | 새 토큰, 리스, `effect` 파생 | `step_claimed` |
| S4 | `RUNNING` | `claim` | 리스 유효 | 변경 없음 | — | — (exit 13) |
| S5 | `RUNNING` | `claim`/`watchdog` | `lease_expires_at <= now` | `TIMED_OUT` | 토큰 삭제, `may_have_run` = `intent=INTENT` **또는 (`pure=0` AND `intent_free=0` AND 예약 행 없음)**(M-1), `error_kind='timeout'` | `step_timed_out` |
| S5a | `TIMED_OUT` | `claim` 후속 | `effect` 파생 `NONE`·시도 여유 | 새 세대 `PENDING`→`RUNNING` | S7 + S3 | `step_requeued`, `step_claimed` |
| S5b | `PENDING` | `claim` | **키에 `intent IN ('INTENT','CONFIRMED')`**(R-1) | `DEAD_LETTER`(CONFIRMED) / 변경 없음(INTENT) | `error_code='effect_applied_unrecorded'`, `may_have_run=1` (CONFIRMED에만) | `step_failed` |
| S6 | `RUNNING` | `heartbeat` | 토큰 일치·리스 유효·하드 데드라인 미도달 | `RUNNING` | `lease=MIN(now+extend, hard_deadline)`, `count+1` | `heartbeat` |
| S7 | 단말 | `requeue` | 새 세대 생성 | `PENDING` | `generation+1`, `attempt+1`, 초기화 표(§5.4) | `step_requeued` |
| S8 | `RUNNING` | `intent` | 토큰 일치, 키에 `CONFIRMED`/`INTENT` 없음 | `RUNNING`(변경 없음) | `intents` INSERT 또는 `VOID→INTENT` | `intent_reserved` |
| S9 | `RUNNING` | `request_approval` | 토큰 일치 | `WAITING_APPROVAL` | 리스 삭제, `approval_state='PENDING'`, deadline, digest, on_expire | `approval_requested` |
| S10 | `RUNNING` | `request_approval` | `approval_state='APPROVED'` | 변경 없음 | — | — (exit 0) |
| S11 | `WAITING_APPROVAL` | `approve` | **SQL**: `deadline > now` + `generation=?` + digest | `PENDING` | `APPROVED`, `decided_at`, `actor` | `approval_granted` |
| S12 | `WAITING_APPROVAL` | `approve`/`deny`/`watchdog` | **SQL**: `deadline <= now` | `DEAD_LETTER`(escalate) / `CANCELED`(deny) | `EXPIRED`, `error_kind='approval'` | `approval_expired`, `late_approval_rejected` |
| S13 | `WAITING_APPROVAL` | `deny` | `deadline > now` | `CANCELED` | `DENIED`, `decided_at`, `actor` | `approval_denied` |
| S14 | `RUNNING` | `complete` | 토큰·세대 일치 | `COMPLETED` | 결과 hash/ref; `--effect applied`면 `intents→CONFIRMED` | `step_completed`, `intent_confirmed` |
| S15 | `RUNNING` | `complete`/`fail` | 토큰·세대 불일치 | 변경 없음 | — | `late_result_rejected` (exit 13) |
| S16 | `RUNNING` | `fail` | 토큰·세대 일치, `retryable`·시도 여유 | `FAILED` + 새 세대 `PENDING` | `error`, `may_have_run`, `intents` 상태 유지 | `step_failed`, `retry_scheduled` |
| S17 | `RUNNING` | `fail` | 그 외 | `FAILED` / `DEAD_LETTER` | `error_kind`, `may_have_run` | `step_failed` |
| S18 | `RUNNING` | `watchdog` | `lease_expires_at <= now` **쓰기 SQL에서 재확인** | `TIMED_OUT` | S5와 동일(`may_have_run` 규칙 포함) | `step_timed_out` |
| S19 | `RUNNING` | `recover --policy quarantine` | 리스 만료 | `DEAD_LETTER(orphaned)` | `may_have_run` = S5와 동일 | `step_timed_out`, `run_closed?` |
| S20 | 단말 + `intent=INTENT` | `recover --effect applied` | `ref` 필수 | **새 세대 `COMPLETED`** | `gen+1`, `intents→CONFIRMED`, `result_ref`, `finished_at`(실행 없음) | `intent_confirmed`, `effect_resolved` |
| S21 | 단말 + `intent=INTENT` | `recover --effect none` | `reason` 필수(N-10) | 새 세대 `PENDING` | `intents→VOID`(+`resolved_by`·`note`), `revision+1`, **`max_attempts` 상향**(N-1, `--max-attempts`) | `intent_voided`, `step_requeued` |
| S22 | 단말 | `recover --requeue` | `intent != INTENT` | 새 세대 `PENDING` | `max_attempts` 상향 | `step_requeued` |
| S23 | (임의) | run 상태 재계산 | 모든 현재 세대 종료 | run 상태·`closed_at` | — | `run_closed` |
| S24 | `RUNNING` | 스턱 경고 | 리스 유효·하트비트 지연 | 변경 없음 | 세대당 1회 | `step_stuck_warned` |
| S25 | `RUNNING` | `recover --force-expire-running` | `--reason` | `TIMED_OUT` | `recover_force_expire` | `step_timed_out` |
| S26 | `PENDING` | `claim` | `attempt > max_attempts`(불변식 위반) | `DEAD_LETTER` | `retry_exhausted` | `step_failed` |
| S27 | `WAITING_APPROVAL` | `deny` | `deadline <= now` | S12 | — | `approval_expired`, `late_approval_rejected` |
| S28 | (step 없음) 또는 `PENDING`, `pure=0`, 미승인 | `step --unattended` | **클레임하지 않음** | 새 세대(또는 현재 행) `WAITING_APPROVAL` | 이유·digest, `ttl`, 리스 없음 | `step_created`(새 세대일 때), `approval_requested` |
| S29 | (임의) | 재개 전이(S7·S20·S21·S22, `step`의 새 세대) | run이 종료 상태 | run `ACTIVE` | `closed_at=NULL`, `run_state_repaired` 이벤트(M-5) | `run_state_repaired` |

> S28의 `from`은 **step 행이 없거나 `PENDING`인 경우**이며(클레임 전), `pure=0`이고 `approval_state != 'APPROVED'`일 때만 발생한다(N-11 — 모든 행은 현재 세대 행 기준).

**규칙**

- **단말 불변**: `COMPLETED`/`FAILED`/`TIMED_OUT`/`CANCELED`/`DEAD_LETTER` 행의 `state`는 **다시 쓰지 않는다**. 단말에서 나가는 모든 길은 **새 세대 행**이다(`recover --effect applied`는 `COMPLETED` 새 세대, `--effect none`·`--requeue`는 `PENDING` 새 세대). 워커의 완료/실패는 오직 `RUNNING` 행에서만 일어난다.
- 새 세대는 **현재 세대가 단말일 때만** 만든다(TX-11).
- `WAITING_APPROVAL`에는 리스가 없다. 워치독의 고아 스윕 대상이 아니다(B-07).

### 6.3 `step`(게이트) 판정 — 종료 코드의 정본

`step`은 "이 단계를 지금 실행해도 되나"에만 답한다. 후보는 **현재 세대 하나**다.

| 현재 세대 상태 | 조건 | 동작 | exit |
|---|---|---|---|
| 행 없음 | run 존재 | gen1 생성 + 클레임 | **0** |
| `PENDING` | **키에 `intent IN ('INTENT','CONFIRMED')`** | `CONFIRMED` → `DEAD_LETTER`(`effect_applied_unrecorded`, M-2/S5b) / `INTENT` → 변경 없음 — 보냈는지 모름(R-1, T70) | **14** |
| `PENDING` | `attempt <= max_attempts` | 클레임 | **0** |
| `PENDING` | 불변식 위반(시도 초과) | `DEAD_LETTER` | **14** |
| `PENDING` | 키 다름 | `key_mismatch` | **16** |
| `RUNNING` | 리스 유효 | 변경 없음 | **13** |
| `RUNNING` | 리스 만료 | `TIMED_OUT`(S5) 후 아래 판정 | ↓ |
| `WAITING_APPROVAL` | `deadline > now` | 변경 없음 | **11** |
| `WAITING_APPROVAL` | `deadline <= now` | S12(에스컬레이션/취소) | **14** / **12** |
| `COMPLETED` | 키 동일 | 변경 없음 | **10** |
| `COMPLETED` | 키 다름 | `key_mismatch` | **16** |
| 단말 | `effect=UNCERTAIN` | 변경 없음, `may_have_run` 표시 | **14** |
| 단말 | `effect=APPLIED`(단계 미완료) | 변경 없음, `recover --effect applied` 안내 | **14** |
| `DEAD_LETTER` | — | 변경 없음 | **14** |
| `FAILED` | **키 다름** + 효과 안전 | 새 세대(새 키) + 클레임 | **0** |
| `FAILED` | — | 변경 없음(재시도는 `fail --retryable`이 이미 새 세대를 만든다) | **2** |
| `TIMED_OUT` | `effect` 안전(**`NONE`**: `pure=1`·`intent_free=1`·`VOID`)·시도 여유 | 새 세대 + 클레임 | **0** |
| `TIMED_OUT` | 시도 소진 | `DEAD_LETTER` | **14** |
| `CANCELED` | — | 변경 없음(사람의 거부는 자동 재개하지 않는다) | **12** |

- run이 이미 종료 상태(`COMPLETED`/`FAILED`/`CANCELED`/`PARTIAL`/`INCOMPLETE`)인데 그 run에 **없던 `step_id`**를 `step`하면 **10**(`run_finished`)이다. 끝난 실행에 새 단계를 조용히 붙이지 않는다. 새 작업은 새 `run_id`로 `start`한다.
- **예외(M-5)**: 그 run에 **현재 세대가 비종료인 단계가 하나라도 있으면**(직전 `recover --requeue`·`--effect none`으로 재개된 경우) run은 **닫힌 것이 아니다**. `step`은 그 run을 먼저 `ACTIVE`로 복구(S29, `run_state_repaired`)하고 정상 판정을 계속한다. `inspect`·`doctor`도 같은 규칙으로 본다.
- **`effect`가 "안전"한 경우는 `NONE` 하나뿐**이며, `NONE`의 근거는 `pure=1`·`intent_free=1`·`intents.state='VOID'`다. `pure=0`에 예약 행이 없으면 안전이 아니라 **`UNCERTAIN`** 이다(M-1).
- **가드(R-1)**: `PENDING` 클레임은 **`intent IN ('INTENT','CONFIRMED')`이면 일어나지 않는다**. `CONFIRMED` → §6.3의 `DEAD_LETTER` 행(14), `INTENT` → 변경 없이 14(`UNCERTAIN`). `fail --retryable`이 `INTENT`를 남기고 새 세대를 만드는 경로(T70)도 이 가드가 막는다.

- 키가 다른 `PENDING`(재시도·승인 후) → **16**. 입력이 바뀌면 새 `step_id`를 쓴다.
- `FAILED`/`TIMED_OUT`에서 키가 바뀌면 **새 세대를 새 키로** 만들 수 있다(입력 변경, B-10). `key_changed_at`과 `key_mismatch` 이벤트를 남긴다. `COMPLETED`에서는 불가(16).
- `step`은 **부작용을 실행하지 않는다.** `intent`도 대신 부르지 않는다.

### 6.4 run 상태 계산 (S23) — 현재 세대만 센다

```text
현재 세대 중 PENDING/RUNNING이 하나라도 있으면                → ACTIVE
아니면 WAITING_APPROVAL이 하나라도 있으면                     → PAUSED_FOR_APPROVAL
아니면 plan_steps 중 현재 행이 없는 단계가 있으면             → INCOMPLETE
아니면 모든 현재 세대가 COMPLETED                             → COMPLETED
아니면 모든 현재 세대가 CANCELED                              → CANCELED
아니면 COMPLETED가 하나도 없으면                              → FAILED
그 외                                                          → PARTIAL
```

- 옛 세대는 세지 않는다(SQ-18: 옛 세대 미완료를 세면 run이 영원히 안 끝난다).
- 상태가 바뀔 때만 `runs.state`/`closed_at`을 갱신하고 `run_closed`를 남긴다.
- **`INCOMPLETE`가 `COMPLETED`보다 먼저**다(G10).
- **재개는 run을 다시 연다(M-5 / S29)**. 어떤 경로든 종료 run의 단계에 **비종료 현재 세대**를 만들면(=`recover --requeue`, `recover --effect none`, `recover --effect applied`는 `COMPLETED` 세대라 해당 없음, `step`의 안전 재큐) 그 트랜잭션 안에서 `runs.state='ACTIVE'`, `closed_at=NULL`, `run_state_repaired` 이벤트(`detail_json`에 `previous_state`·`reason`)를 남긴다. 그 결과 `start`는 0(`resumed=true`)을 돌려주고 스크립트가 재개된 단계를 실행한다.
- `run_state_repaired`는 **닫힌 run이 다시 열릴 때만** 쓴다(닫는 순간은 `run_closed`). N-3의 "정의만 되고 미사용"을 이 규칙이 닫는다.
- `보류(held)` 수 = `WAITING_APPROVAL` + `DEAD_LETTER` + `UNCERTAIN` (현재 세대). `inspect` 요약에 "held N"으로 표시(I-02).

### 6.5 불변식

| # | 불변식 |
|---|---|
| I1 | 모든 상태 변화에는 같은 트랜잭션의 이벤트가 있고, 마지막 이벤트의 `to_state`가 현재 상태와 같다 |
| I2 | `events.seq`는 1부터 빈틈없고, `hash`가 `prev_hash` 체인과 맞으며, `meta.chain_len = max(seq)`, `meta.chain_head`가 마지막 hash다 |
| I3 | `(run_id, step_id)`의 세대는 1..N 연속이고, **비종료 세대는 최대 하나**(=MAX)다. 단말 행의 `state`는 변하지 않는다 |
| I4 | `state='RUNNING'` ⇒ `lease_token`·`owner`·`lease_expires_at` NOT NULL |
| I5 | `state='WAITING_APPROVAL'` ⇒ `approval_deadline` NOT NULL, `approval_state='PENDING'`, 리스 필드 NULL |
| I6 | `state='COMPLETED'` ⇒ `finished_at`·`result_hash` NOT NULL |
| I7 | `state IN ('FAILED','DEAD_LETTER')` ⇒ `error_code` NOT NULL |
| I8 | `intents.state='CONFIRMED'`인 키의 현재 세대가 있으면 그 세대는 `COMPLETED`이거나 "확인 필요"다. `intents.state='INTENT'` + 단말 세대 ⇒ `may_have_run=1`. **`pure=0` + `intent_free=0` + 예약 행 없음 + 단말 세대 ⇒ `may_have_run=1`**(M-1) |
| I9 | `runs.state='COMPLETED'` ⇒ 계획 누락 없음, 모든 현재 세대 `COMPLETED` |
| I10 | `approval_state='EXPIRED'` ⇒ `state IN ('DEAD_LETTER','CANCELED')` |
| I11 | 앵커의 `seq <= meta.chain_len`이고, `seq`가 같으면 `hash`가 같다(정상 커밋 후) |

### 6.6 핵심 SQL (원자적 인수·보고)

모두 `BEGIN IMMEDIATE` 안에서 실행하고, **커밋 전 `rowcount`를 확인**한다.

```sql
-- [1] 인수: 이 한 문장의 rowcount==1 인 프로세스만 실행한다.
--     (새 세대는 같은 트랜잭션에서 먼저 PENDING 으로 INSERT 해 둔다)
UPDATE steps
   SET state='RUNNING',
       owner=:owner, lease_token=:token, lease_ttl=:ttl,
       lease_expires_at=:now + :ttl,
       hard_deadline=CASE WHEN :max_step IS NULL THEN NULL ELSE :now + :max_step END,
       last_heartbeat_at=:now, heartbeat_count=0, may_have_run=0,
       started_at=COALESCE(started_at,:now), updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='PENDING';

-- [2] 완료: 세대·토큰 조건. 워치독이 먼저 찍었으면 0행.
UPDATE steps
   SET state='COMPLETED', result_json=:res, result_hash=:rh, result_ref=:ref,
       finished_at=:now, owner=NULL, lease_token=NULL, lease_expires_at=NULL,
       updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='RUNNING' AND lease_token=:token;

-- [3] 실패(효과 보고 포함)
UPDATE steps
   SET state=:target, error_code=:ec, error_kind=:ek, error_text=:et,
       may_have_run=:mhr, finished_at=:now,
       owner=NULL, lease_token=NULL, lease_expires_at=NULL, updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='RUNNING' AND lease_token=:token;

-- [4] 새 세대: **현재 세대(MAX)가 단말일 때만**. 동시에 두 프로세스가 와도 하나만 성공.
INSERT INTO steps (run_id, step_id, generation, state, idempotency_key,
                   attempt, max_attempts, pure, created_at, updated_at)
SELECT :r, :s, s.generation + 1, 'PENDING', :key,
       s.attempt + :attempt_delta, s.max_attempts, s.pure, :now, :now
  FROM steps s
 WHERE s.run_id=:r AND s.step_id=:s AND s.generation=:g
   AND s.state IN ('FAILED','TIMED_OUT','CANCELED','DEAD_LETTER')
   AND s.generation = (SELECT MAX(s2.generation) FROM steps s2
                       WHERE s2.run_id=:r AND s2.step_id=:s);
-- rowcount==1 일 때만 새 세대가 생겼다(다른 프로세스가 먼저 만들면 MAX 조건이 막아 0행).
-- 방어적으로 UNIQUE 위반(IntegrityError)도 0행과 같이 취급해 재조회한다.
```

- `[4]`의 `MAX(generation)` 조건과 PK가 **동시 재큐**를 하나로 막는다. 두 프로세스가 동시에 재큐를 시도하면 하나만 `rowcount=1`을 받는다(WD-06/07).
- **조건은 한 문장에 있어야 한다(감사 §6 권고6).** 구현의 `store.cas_step()`은 `expect_state`·`expect_token`·`require_lease_expired`·`require_lease_alive`·`require_intent_state`·`require_deadline_after/before`·`require_digest`를 **한 UPDATE의 WHERE에 함께** 넣는다. 호출부는 조건을 따로 읽고 따로 쓰지 않는다.
- **`PENDING` 클레임의 추가 가드(R-1·M-2)**: `UPDATE … WHERE state='PENDING' AND NOT EXISTS (SELECT 1 FROM intents i WHERE i.idempotency_key=steps.idempotency_key AND i.state IN ('INTENT','CONFIRMED'))`. 0행이면 §6.3의 가드 행으로 가서 `CONFIRMED`는 `DEAD_LETTER`+14, `INTENT`는 변경 없이 14가 된다.
- **워치독은 재시도 세대를 만들지 않는다** — 관찰·만료 전이만 한다. 재시도는 `step`/`recover`만 만들고, 위 `[4]`의 조건으로 한 번만 생긴다(D-03).
- `attempt_delta`는 재시도·재큐=1, 효과 확정 세대=0.
- 세대 번호는 `generation+1`이며, PK `(run_id, step_id, generation)`이 중복을 막는다.

---

## 7. 리스·하트비트·펜싱

### 7.1 리스의 뜻

- 리스는 **"이 세대를 지금 내가 실행 중이다"라는 청구권**이다.
- 만료는 **다른 프로세스가 새 세대를 만들 수 있는 시각**을 정한다. 소유자의 **보고 권리**는 `generation`이 바뀌기 전까지 남는다(D5).
- `owner`는 **표시용**이다. 프로세스 생존 확인에 쓰지 않는다(특히 Windows, D19).

### 7.2 규칙

| 사건 | 규칙 |
|---|---|
| 121초에 완료 보고(ttl 120) | 워치독이 아직 안 걷어갔으면 **받는다**(먼저 커밋한 쪽이 이긴다) |
| 워치독이 먼저 `TIMED_OUT` | 워커의 완료는 `state='RUNNING'` 조건에서 0행 → **거부 + 기록**(S15) |
| 재시도 세대 생성 | 새 행. 옛 워커의 UPDATE는 **행이 달라** 닿지 못한다(WD-05) |
| 워치독 2개 동시 | `generation=?` 조건으로 **한 번만** 새 세대를 만든다(WD-06 → WD-07) |
| 느린 워커 | 하트비트로 연장. `hard_deadline`을 넘기면 연장 불가 |

### 7.3 하트비트

```sql
UPDATE steps
   SET lease_expires_at = MIN(:now + :extend, COALESCE(hard_deadline, :now + :extend)),
       last_heartbeat_at = :now,
       heartbeat_count = heartbeat_count + 1,
       updated_at = :now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='RUNNING' AND lease_token=:token
   AND lease_expires_at > :now;
```

- `rowcount=0` → 만료·펜싱·상태 불일치(exit 13, `heartbeat_rejected`).
- **만료된 리스는 연장할 수 없다.** 살아 있는 워커가 만료 직후 하트비트하면 거부되고, 그 세대는 워치독/`step`이 정리한다.
- `ttl > 2 × heartbeat_interval`을 권장(D-06). 블로킹 호출이 길면 별도 스레드에서 하트비트하거나 `--max-step`을 크게 준다. LS-05: ttl 0.3초인데 0.45초 블로킹이면 **프로세스는 살아 있어도 리스는 만료**된다.

### 7.4 토큰·소유자

| 항목 | 값 |
|---|---|
| `owner` | `--owner` 또는 기본 `hostname:pid` (표시용) |
| `lease_token` | `secrets.token_hex(16)`. **클레임마다 새로 발급** |
| 전달 | `--json`의 `lease_token`, 사람 출력 `token=<hex>`, `--token-out FILE`(0600 원자 쓰기) |
| 분실 | 그 세대는 보고 불가 → 리스 만료 후 `recover` |

### 7.5 만료 판정과 시계

- 만료는 **저장된 벽시계 REAL**과 현재 벽시계의 비교로만 판정한다.
- 뒤로 점프: 만료가 **늦게** 온다(생존성 손해). 앞으로 점프: 만료가 **일찍** 온다 → `TIMED_OUT` + `UNCERTAIN` → 확인 필요(안전한 실패).
- **시계 오차는 "확인 필요"를 늘릴 뿐 "두 번 실행"을 만들지 않는다.** 안전은 세대·의도가 담보한다(§12).
- 앞으로 점프가 `lease_ttl`보다 크면 워치독은 **한 스윕을 건너뛰고**(`W001`, 전이 없음) `clock_last_wall`만 갱신한다. 다음 스윕에서 살아 있는 워커가 하트비트할 기회를 준다(G-05).

### 7.6 워치독 스윕 — 조건부 UPDATE (핵심)

```sql
-- 후보(읽기): 현재 세대가 RUNNING이고 리스가 만료된 것
SELECT run_id, step_id, generation FROM v_current_steps
 WHERE state='RUNNING' AND lease_expires_at <= :now
 ORDER BY lease_expires_at LIMIT :limit;

-- 전이(쓰기): 후보 SELECT와 쓰기 사이에 하트비트가 연장했을 수 있으므로 다시 확인한다.
UPDATE steps
   SET state='TIMED_OUT',
       owner=NULL, lease_token=NULL, lease_expires_at=NULL,
       finished_at=:now,
       error_code='lease_expired', error_kind='timeout',
       may_have_run=CASE WHEN EXISTS (
           SELECT 1 FROM intents i
            WHERE i.idempotency_key = steps.idempotency_key AND i.state IN ('INTENT','CONFIRMED')
       ) OR (steps.pure = 0 AND steps.intent_free = 0 AND NOT EXISTS (
           SELECT 1 FROM intents i2
            WHERE i2.idempotency_key = steps.idempotency_key
       )) THEN 1 ELSE 0 END,
       updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='RUNNING'
   AND lease_expires_at <= :now;
-- rowcount=0 → 다른 누군가 먼저 전이했거나 하트비트로 연장됐다. 아무것도 하지 않는다.
```

| 대상 | 조건 | 조치 |
|---|---|---|
| 만료 리스 | 위 SQL | `TIMED_OUT` ("예약 없음 + `pure=0`"도 `may_have_run=1` — M-1) |
| 만료 승인 | `generation=? AND state='WAITING_APPROVAL' AND approval_deadline <= :now` 조건부 UPDATE | `on_expire`에 따라 `DEAD_LETTER`/`CANCELED` |
| 스턱(경고) | 리스 유효 + `now - last_heartbeat_at > --stuck-after` | `step_stuck_warned` 1회. 상태 변경 없음 |
| 스턱(강제) | 위 + `--enforce-stuck` | `TIMED_OUT`(쓰기 SQL에서 `last_heartbeat_at <= :now - :stuck_after` 재확인) |
| run 재계산 | 현재 세대 모두 종료 + run `ACTIVE`/`PAUSED` | S23 |
| DB 잠김 | `StoreBusy` | **이번 스윕 건너뜀**(전이 없음), `unknown` 건수 보고 |

- 기본 `--stuck-after 300`, 강제 없음. **살아 있는 워커를 시간만으로 죽이지 않는다.**
- `--limit` 기본 1000. `remaining`을 보고한다.
- 워치독은 자기 리스를 두지 않는다. 두 워치독이 동시에 돌아도 CAS가 중복 전이를 막는다(D-08·D-11).
- **연속 실패**: 스윕이 `StoreBusy`로 끝나면 `W020`을 남기고, `--loop`에서 3회 연속이면 stderr에 경고한다(상태 불변). 알림 전송은 이 도구의 일이 아니다 — dead man's switch가 "돌았나", 여기는 "끝났나"다.
- `recover`(재시작 직후·수동)와 `watchdog`(주기)는 **같은 `sweep()` 엔진**을 쓴다.

---

## 8. 승인 대기 상한

### 8.1 요청

```
await-approval --run R --step S --token T --reason "12명에게 발송"
               --ttl 900 [--request '{"count":12}' | --request-file req.json]
               [--on-expire escalate|deny] [--by jun]
```

- `RUNNING`+토큰 일치 → `WAITING_APPROVAL`(S9). 리스 반납.
- `approval_digest` = `sha256(canonical_bytes(request))`. 없으면 `null`.
- `--ttl` 기본 900(1~604800).
- 이미 `APPROVED`인 `RUNNING`에서 다시 부르면 **0**(`already_approved`, S10).
- 이미 `WAITING_APPROVAL`이고 digest가 같으면 **11**(재사용, 이벤트 없음). 다르면 **13**.

### 8.2 승인·거절·만료 — SQL 3문장

```sql
-- (0) 사전 조건(파이썬, 같은 트랜잭션): 현재 세대의 approval_digest 와 요청 digest 를 읽는다.
--     approval_digest IS NOT NULL 인데 --digest 가 없으면 E305(exit 17) 로 끝낸다(M-3).

-- (1) 승인: 만료 재확인을 SQL에서. generation 조건 필수. digest 필수(M-3).
UPDATE steps
   SET state='PENDING',
       approval_state='APPROVED',
       approval_decided_at=:now,
       approval_actor=:actor,
       approval_note=:note,
       updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='WAITING_APPROVAL'
   AND approval_deadline > :now
   AND approval_digest IS :digest;            -- NULL = NULL (요청 본문이 없던 승인만)
-- rowcount=1 이면 승인. 0이면 (2)로.

-- (2) 만료: 이미 지났다면 여기서 확정한다(승인 부활 금지).
UPDATE steps
   SET state = CASE WHEN approval_on_expire='deny' THEN 'CANCELED' ELSE 'DEAD_LETTER' END,
       approval_state='EXPIRED',
       error_code='approval_expired', error_kind='approval',
       finished_at=:now, updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='WAITING_APPROVAL'
   AND approval_deadline <= :now;
-- rowcount=1 이면 exit 12 (+ late_approval_rejected 이벤트).

-- (3) 거절도 같은 형태
UPDATE steps
   SET state='CANCELED', approval_state='DENIED', approval_decided_at=:now,
       approval_actor=:actor, approval_note=:note, error_code='approval_denied',
       error_kind='approval', finished_at=:now, updated_at=:now
 WHERE run_id=:r AND step_id=:s AND generation=:g
   AND state='WAITING_APPROVAL'
   AND approval_deadline > :now;
```

| 명령 | 결과 | exit |
|---|---|---|
| `approve` (1) 성공 | `PENDING`, `APPROVED` | 0 |
| `approve` (1) 실패·(2) 성공 | `DEAD_LETTER`/`CANCELED`, `EXPIRED` + `late_approval_rejected` | 12 |
| `approve` (1)(2) 실패, 재조회 `WAITING`·digest 불일치 | 변경 없음, `digest_mismatch` | 17 |
| `approve` 본문 있는데 `--digest` 없음 | 변경 없음, `E305`(M-3) | 17 |
| `approve` (1)(2) 실패, `PENDING`/`RUNNING`/`COMPLETED`에 `APPROVED` | 변경 없음, `duplicate_decision` | 15 |
| `approve` (1)(2) 실패, 그 외 | 변경 없음 | 13 |
| `deny` (3) 성공 | `CANCELED`, `DENIED` | 0 |
| `deny` (3) 실패·(2) 성공 | 만료 처리 | 12 |
| `deny` (3)(2) 실패, 이미 결정 | 변경 없음 | 15 |

- **`--by` 필수**(감사 추적). `--note` 선택.
- **digest 규칙(M-3)**: `approval_digest IS NOT NULL`이면 `--digest`가 **필수**다(생략 시 `E305` exit 17). 승인자는 **본문에 결속된다**. `W005`(digest 없이 승인)는 **요청 본문 자체가 없던(`approval_digest IS NULL`) 승인**에만 남린다.
- SQL의 `approval_digest IS :digest`는 SQLite의 `IS` 연산자로 `NULL IS NULL`을 참으로 만든다 — 본문이 없던 승인은 digest 없이도 통과하고, 본문이 있는 승인은 정확한 digest 만 통과한다.
- **승인은 효과를 실행하지 않는다**(D9).
- 1회용성은 `state='WAITING_APPROVAL' AND generation=?` CAS가 담보한다(C-04). 두 번째 승인은 `APPROVED` 상태에서 0행 → 15.

### 8.3 만료 정책

| `on_expire` | 결과 | 다음 |
|---|---|---|
| `escalate`(기본) | `DEAD_LETTER`, `EXPIRED` | 사람이 `recover --requeue`(새 세대, 새 승인 요청) 또는 포기 |
| `deny` | `CANCELED`, `EXPIRED` | run은 `CANCELED`/`PARTIAL` |

- 만료 3경로(`approve`, `deny`, `watchdog`)가 **같은 SQL 조건**(`deadline <= now`)을 쓴다 → 정확히 하나만 성공.
- **자동 승인·자동 재요청은 없다.** 재요청은 사람이 `recover --requeue`로 새 세대를 만든 뒤 스크립트가 다시 `await-approval`을 부르는 것이다.
- 늦은 승인은 **절대 되살리지 않는다**. `late_approval_rejected`에 누가·언제·사유를 남긴다(C-06).
- 승인 결정은 같은 키의 재시도 세대에 유지된다. 키가 바뀌면 `--reset-approval`로 초기화한다.

---

## 9. 재시작 복구와 효과 프로토콜

### 9.1 2단 확정 (INTENT → 외부 호출 → CONFIRMED)

| 단계 | 명령 | 원장에 남는 것 | 사망하면 |
|---|---|---|---|
| ① 실행 시작 | `step` (`--pure` / `--no-intent`) | 세대·리스·토큰, `pure`·`intent_free` 선언 | 리스 만료 → `TIMED_OUT`; `pure=1`·`intent_free=1`이면 효과 `NONE` → 안전 재큐, **아니면 `UNCERTAIN`** |
| ② 발신 전 예약 | `intent --external-key K` | `intents(K, INTENT)` | `INTENT` → **`UNCERTAIN`** → 확인 필요 |
| ③ 외부 호출 | (호출자) | — | ②와 같음 |
| ④ 확정 | `complete --effect applied --ref R` | `steps(COMPLETED)`, `intents(CONFIRMED)` | `INTENT` → `UNCERTAIN` |
| ④' 실패 확정 | `fail --effect none` | `steps(FAILED)`, `intents(VOID)` | 안전 재시도 가능 |
| ④'' 결과 모름 | `fail --effect unknown` | `steps(FAILED)`, `may_have_run=1` | `UNCERTAIN` |

- **`complete --effect applied`는 `pure=0` 단계에서 `intents` 행이 `INTENT`일 때만 성공**한다(아니면 `RJ-E311`, exit 1). `--no-intent`는 `step`에서 **미리 선언한 세대**(`intent_free=1`)에만 허용되고 `W017`을 남린다(M-1).
- **`intent_free`는 실행 전 선언이다.** `step --no-intent`는 "이 세대는 외부 멱등 키를 쓰지 않는다"를 기록한다. 그러면 만료 시 효과를 `NONE`으로 파생해도 되는 유일한 예외가 된다. `complete --no-intent`는 아직 선언하지 않은 현재 세대에 같은 값을 세우고 `W017`을 남린다(이미 완료 중이므로 만료 판정을 앞두지 않는다).
- **`fail --retryable`과 `--effect applied`는 함께 쓸 수 없다**(`E109`). 효과가 나갔는데 재시도 세대를 만들면 그 세대가 다시 발송한다(M-2). 효과가 APPLIED면 `FAILED`로만 남고, 재개는 `recover --effect applied`(S20)로 한다.
- `intent` 없이 부작용을 실행한 호출자는 원장의 보호를 받지 못한다. README 첫 문단이 이 문장을 말한다.

**부작용별 재시도 정책 (B-06)**

| 부작용 | 멱등 키 없음 | 멱등 키 있음 |
|---|---|---|
| 발신·게시·결제·삭제 | **재시도 금지**(`DEAD_LETTER`). 무인 모드는 승인 대기로만 | 같은 `external_key`로만 재시도. `UNCERTAIN`은 외부 확인 후 |
| 읽기·계산(`pure`) | 자동 재시도 허용 | — |
| 로컬 파일 쓰기(멱등이면) | `--pure`로 선언한 경우만 자동 | — |

### 9.2 크래시 시나리오

```text
[02:00:00] step send_mail → RUNNING gen1, 토큰 T1
[02:00:01] intent --external-key daily-20261205-mail → intents(INTENT)
[02:00:03] 외부 API 성공 (메일 12통) — external_key 로 멱등 처리됨
[02:00:03] SIGKILL  ← complete 전
[02:01:01] 리스 만료
[02:05:00] 다음 cron: step send_mail
           → 현재 세대 RUNNING·리스 만료 → TIMED_OUT, may_have_run=1
           → intent=INTENT → UNCERTAIN → exit 14
[사람/조회]
  메일함 확인 → 나갔다:  recover --effect applied --ref msg:1234   (재발송 0)
              → 안 나갔다: recover --effect none                  (새 세대에서 재실행)
```

- **자동 재실행은 없다.** `UNCERTAIN`은 사람(또는 `recover --check`)이 푼다(G5).
- **`pure=0`인데 `intent`를 부르지 않은 단계**도 같은 자리에 온다(M-1). 리스가 만료되면 `TIMED_OUT` + `may_have_run=1` + `UNCERTAIN`(14)이며, 자동 재큐되지 않는다. `--pure`나 `step --no-intent`로 **선언한 세대만** 효과 `NONE`으로 재큐된다. 이미 돌고 있는 옛 스크립트(`--pure` 없음, `intent` 없음)는 v3에서 **자동으로 다시 돌지 않고 14로 멈춘다** — 이것이 의도된 안전 측이다.
- `pure` 단계는 의도가 없으므로 만료 후 자동 재큐된다(효과가 없기 때문). 기본 `max_attempts=2`가 크래시 1회 재개를 허용한다.

### 9.3 재개 순서 (B-08)

| 순서 | 현재 세대 상태 | 판단 | 조치 |
|---|---|---|---|
| 1 | `COMPLETED` + 같은 키 | 이미 끝났다 | **skip**(exit 10) |
| 2 | `COMPLETED` + 다른 키 | 입력이 바뀌었다 | 새 `step_id`(16) |
| 3 | `intent=INTENT`(현재 세대가 만료 `RUNNING` 또는 단말) | 보냈는지 모름 | **격리**(14) → `recover --effect …` |
| 3' | **예약 행 없음 + `pure=0` + `intent_free=0`** + 단말 | **보냈는지 모름**(M-1) | **격리**(14) → `recover --effect applied|none --reason` |
| 4 | `intent=CONFIRMED` + 미완료 | 발신됐는데 기록 없음 | `recover --effect applied`(14 안내) |
| 5 | `RUNNING` 리스 유효 | 다른 워커가 실행 중 | 기다림(13) 또는 `--wait` |
| 6 | `RUNNING` 리스 만료 | 죽었을 수 있다 | `TIMED_OUT` 후 3·4·7로 |
| 7 | `WAITING_APPROVAL` | 사람 결정 대기 | 11 |
| 8 | `PENDING` | 실행 대기. **단 `intent IN ('INTENT','CONFIRMED')`면 14**(R-1: CONFIRMED→DEAD_LETTER, INTENT→불변) | 클레임(0) / 격리(14) |
| 9 | `TIMED_OUT` + 효과 안전(`NONE`) | 재시도 가능 | 새 세대(0) 또는 14(소진) |
| 9' | `FAILED`/`CANCELED` | 자동 재개 없음 | 2 / 12 (`recover --requeue`로만) |
| 10 | `DEAD_LETTER` | 사람이 봐야 한다 | 14 |

### 9.4 `recover`

```
recover [--run R [--step S]]
        [--policy quarantine|resume|timeout]   # sweep 모드
        [--effect none|applied] [--ref R] [--reason TEXT]   # 단일 세대 판정
        [--check CMD...]                        # 외부 조회 자동화(선택)
        [--requeue] [--max-attempts N] [--reset-approval]
        [--force-expire-running --reason TEXT] [--dry-run] [--by ACTOR]
```

| 모드 | 동작 | exit |
|---|---|---|
| sweep `quarantine`(기본) | 만료 리스 → `DEAD_LETTER(orphaned)`, 만료 승인 처리, run 재계산 | 0 |
| sweep `timeout` | 만료 리스 → `TIMED_OUT`(워치독과 동일) | 0 |
| sweep `resume` | `TIMED_OUT` + 효과 안전 + 시도 여유 → 새 세대 `PENDING` | 0 |
| `--effect applied --ref` | `intents(INTENT→CONFIRMED)`, **새 세대 `COMPLETED`** (재실행 없음). run이 닫혀 있으면 `run_state_repaired`로 다시 연다 | 0 |
| `--effect none --reason` | `intents(INTENT→VOID)`+`resolved_by`·`note`, 새 세대 `PENDING`, **`max_attempts` 상향**(N-1). 사유 없으면 `E110`(N-10) | 0 |
| `--requeue` | 단말 → 새 세대 `PENDING` (`intent=INTENT`면 거부) | 0 / 13 |
| `--check CMD` | CMD를 실행해 효과를 조회하고 **그 자리에서 확정**: exit 0→`applied`(S20), 10→`none`(S21), 그 외→변경 없음 | 0 / 14 |
| `--force-expire-running --reason` | 리스가 살아 있어도 만료 처리. `UNSAFE` 표시 | 0 / 1 |
| `--dry-run` | 출력만, **쓰기 0** | 0 |

- `--check`는 `subprocess.run(argv, shell=False, timeout=…)`로 실행하고 `RJ_EXTERNAL_KEY`·`RJ_RUN_ID`·`RJ_STEP_ID`·`RJ_GENERATION`을 환경으로 준다. 종료 코드로 효과를 판정해 `--effect`와 같은 전이를 수행하며, stdout 첫 줄을 `--ref`로 쓴다(`--ref`가 없을 때). 판정 불가는 exit 14(상태 불변).
- `--effect applied`는 `intents.state='INTENT'`일 때만(없으면 `W019`와 함께 허용 — 사람의 판정이 근거). **`--ref` 필수**(적용 증거). `--effect none`은 `CONFIRMED`에 거부(`E306`, 이미 나간 효과를 무효화할 수 없다). **`--effect none`은 `--reason` 필수**(N-10)이며 `VOID` 행의 `resolved_by`·`note`에 남린다 — `inspect`가 `human-void`로 표시한다.
- `--force-expire-running`은 **위험**하다. 다른 호스트/프로세스가 살아 있을 수 있다. `--by`·`--reason` 필수, 이벤트에 남긴다.

### 9.5 정책 비교 (고아 `RUNNING`)

| 정책 | 결과 | 장점 | 단점 |
|---|---|---|---|
| `quarantine`(recover 기본) | `DEAD_LETTER(orphaned)` | 아무것도 자동으로 안 돈다 | 매번 손이 간다 |
| `timeout`(watchdog) | `TIMED_OUT` + `UNCERTAIN`/`NONE` | 상태가 "시간 초과"를 말한다. 순수 단계는 다음 `step`이 재큐 | 효과 단계는 확인 필요 |
| `resume` | 위 + 안전한 것만 `PENDING` | 순수 단계 자동화 | 효과 단계는 여전히 막힌다(올바름) |

### 9.6 무인 모드

- `--unattended`(또는 `RUN_JOURNAL_UNATTENDED=1`)에서 `step`이 `pure=0` 단계를 만나면 **실행하지 않고** `WAITING_APPROVAL`로 라우팅한다(S28). `--approval-ttl`(기본 900), `--reason`(기본 "unattended: effectful step requires approval"), digest = 키 해시.
- 이미 `APPROVED`인 세대는 클레임한다(사람이 승인한 작업은 실행).
- 무인 실행의 성공 조건은 "보냈다"가 아니라 **"초안 N건 + 보류 M건"**이다(I-06). `watchdog`/`inspect`가 held 수를 보고한다.

---

## 10. 해시 체인·앵커·무결성

### 10.1 정규화

```python
def canonical_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
```

- dict 순서·공백·플랫폼 무관. `NaN`/`Infinity` 거부(`RJ-E111`).
- `detail_json`은 정규 문자열로 저장하고 **그 문자열**을 해시 입력으로 쓴다(이중 인코딩 금지).
- REAL 시각은 payload에 넣을 때 `round(x, 6)`으로 고정한다(플랫폼 float 표현 차이 방지). DB 컬럼은 그대로.

### 10.2 이벤트 해시

```text
GENESIS = "0" * 64
payload = {
  "seq": seq, "ts": round(ts, 6), "run_id": run_id, "step_id": step_id,
  "generation": generation, "kind": kind, "from_state": from_state,
  "to_state": to_state, "actor": actor, "detail_json": detail_json,
  "prev_hash": prev_hash
}
hash = sha256(canonical_bytes(payload)).hexdigest()
```

- `seq` 포함 → 행 재정렬 탐지.
- append는 `BEGIN IMMEDIATE` 안에서 `meta.chain_head`를 읽고 → 계산 → INSERT → `meta` 갱신. 커밋 후 앵커 파일을 갱신한다.

### 10.3 저널 밖 앵커 (F-01)

**왜 필요한가**: 체인만으로는 꼬리 2건 삭제가 **통과**하고(CH-03), 120건 스냅샷으로 되돌려도 **통과**한다(CH-08). 같은 파일 끝에 앵커를 두면 함께 사라져 대조 불가(CH-07).

**형식** — `<db>.anchor` (별도 파일, 0600, 같은 디렉터리 temp + `os.replace`):

```json
{"schema":1,"db_id":"9f1c…","seq":214,"hash":"3c9d…","at":"2026-12-05T06:12:40.912Z"}
```

**갱신 시점**: 쓰기 트랜잭션 **커밋 직후**. 실패하면 `W014` 경고(명령은 성공 — 상태 기록이 우선).

**갱신 규칙(N-2)**

| 항목 | 규칙 |
|---|---|
| 단조성 | 파일을 읽어 **현재 `seq`보다 큰 경우에만** 쓴다. 동시 writer A(100)·B(101)가 순서가 뒤집혀도 앵커는 뒤로 가지 않는다 |
| 하트비트 | 하트비트 커밋은 앵커를 **갱신하지 않는다**(`anchor_every_write=False`). 체인 head는 DB의 `meta`에 있으므로 앵커를 안 써도 무결성은 유지되고, 분당 수십 번의 fsync를 아낀다 |
| 다른 쓰기 | `--anchor-every-write`로 전 쓰기 갱신(기본 off). 기본은 **`seq`가 현재 앵커 `seq`보다 앞설 때** 갱신한다 |
| 크래시 | 갱신 전 크래시 → `max(seq) > anchor.seq`(`W016`, 정상 범위). 다음 쓰기가 따라잡는다 |

- 빈 DB는 `chain_head = GENESIS(64개의 '0')`, `chain_len = 0`, 앵커 `seq=0`·`hash=GENESIS`로 시작한다.

**검증** (`inspect --verify`, `doctor`):

| 조건 | 판정 | 코드 |
|---|---|---|
| 앵커 없음 + 이벤트 있음 | 탐지 범위 제한 경고 | `W015` |
| `max(seq) < anchor.seq` | **꼬리 절단·스냅샷 롤백** | `E405` |
| `event[anchor.seq].hash != anchor.hash` | **이력 재작성** | `E406` |
| `max(seq) > anchor.seq` | 앵커 지연(커밋-앵커 사이 크래시) 경고 | `W016` |
| 위 전부 정상 | ok | — |

- `max(seq) > anchor.seq`는 **실패가 아니다**(N8). 다음 쓰기가 앵커를 따라잡는다.
- `inspect --head`는 현재 `seq`·`hash`를 한 줄로 출력한다. 모니터가 이 값을 보관하면 앵커 파일까지 변조된 경우도 그 시점 이후는 잡힌다.
- `--no-anchor`는 읽기 전용 FS용 탈출구다. `doctor`가 `W015`로 "절단 탐지 꺼짐"을 표시한다.

### 10.4 검증 절차

1. `meta.chain_head/len`과 앵커를 읽는다.
2. `events`를 `seq` 오름차순 **스트리밍**하며 `seq` 연속성(`seq_gap`), `prev_hash`(`prev_mismatch`), 재계산 `hash`(`hash_mismatch`)를 확인한다.
3. 마지막에서 `count == chain_len`, `hash == chain_head`.
4. 앵커 대조(§10.3).
5. 각 현재 세대의 `last_event_hash/seq`가 그 세대의 마지막 이벤트와 같은지(`step_mismatch`).
6. 첫 실패 `first_bad_seq`와 사유를 보고. **읽기 전용**.

- 이벤트는 **SQLite 행**이므로 JSONL 같은 부분 레코드(중간 줄 절단)가 존재하지 않는다. 트랜잭션 롤백이 미완성 레코드를 남기지 않는다(SQ-16·SQ-19). `seq` 빈틈은 **삭제·손상**으로만 생긴다(F-02·TL-03의 SQLite 대응).

### 10.5 탐지 범위 (정직하게)

| 사건 | 탐지 | 근거 |
|---|---|---|
| 이벤트 1건 변조 | ✅ | `hash_mismatch` |
| 중간 이벤트 삭제 | ✅ | `seq_gap` |
| 꼬리 2건 삭제 | ✅ **앵커 있을 때만** | CH-03 vs CH-06 |
| 120건 스냅샷 롤백 | ✅ **앵커 있을 때만** | CH-08 |
| 상태 행만 수정 | ✅ | `step_mismatch`, I1 |
| 상태+이벤트 함께 수정 | ✅ | `hash_mismatch` |
| 체인 전체 재계산 + 앵커 수정 | ❌ | N2 |
| DB+앵커 동시 교체 | ❌ | 신뢰 경계 밖 |

### 10.6 비용

- 이벤트 1건당 SHA-256 1회. 10,000건 재검증 < 2초(T152), 스트리밍으로 메모리 < 100MB.
- 검증 시점: `inspect --verify`(수동), `doctor`, `recover` 시작 시(옵션 `--verify`).

---

## 11. 동시성·경쟁 조건 방어표

| # | 경쟁 | 나쁜 결과(실측) | 방어 SQL | 테스트 |
|---|---|---|---|---|
| R1 | 8프로세스가 만료 `RUNNING` 인수 | 8/8 실행(LS-01) | 단일 `UPDATE … WHERE generation=? AND state='RUNNING' AND lease_expires_at<=?` → 1/8(LS-02) | T119 |
| R2 | 두 프로세스가 `PENDING` 클레임 | 둘 다 실행 | `UPDATE … WHERE generation=? AND state='PENDING'` + `rowcount` | T35, T120 |
| R3 | `complete` vs 워치독 | `TIMED_OUT` 뒤 `COMPLETED`(WD-03) | `WHERE state='RUNNING' AND generation=? AND lease_token=?` | T88, T89 |
| R4 | 워치독 vs 하트비트 | 살아 있는 워커 `TIMED_OUT`(WD-08) | 쓰기 SQL에서 `lease_expires_at <= :now` 재확인(WD-09) | T90 |
| R5 | 워치독 2개 | 세대 2회 증가(WD-06) | `WHERE generation=?` (WD-07) | T91 |
| R6 | `approve` vs 만료 | 200/200 수락(AP-01) | SQL에서 `approval_deadline > :now` 재확인(AP-02) | T76 |
| R7 | `approve` vs `approve` | 이중 승인(AP-03) | `state='WAITING_APPROVAL' AND generation=?` | T74 |
| R8 | 옛 세대 `approve` | 두 행 APPROVED(AP-06) | `generation=?` | T77 |
| R9 | 옛 워커 `complete` | 새 세대 COMPLETED(WD-05) | 새 세대는 **다른 행**, 옛 행만 갱신 | T40, T41 |
| R10 | 늦은 `approve` | 만료 부활(AP-04) | (2) 만료 문장 + `late_approval_rejected` | T75 |
| R11 | 4 프로세스 append | 체인 분기 | `BEGIN IMMEDIATE`가 직렬화 | T121 |
| R12 | 동시 하트비트 | 카운터 손실 | `count=count+1` 단일 SQL | T122 |
| R13 | run 이중 닫기 | 중복 이벤트 | run 상태 CAS(`WHERE state=?`) | T98 |
| R14 | 실패한 INSERT 뒤 seq | 빈틈 | `AUTOINCREMENT` + 롤백 | T16, T109 |
| R15 | 크래시 중 트랜잭션 | 부분 상태 | 원자 커밋(SQ-16) | T21 |
| R16 | 앵커 쓰기 실패 | 탐지 공백 | `W014` 경고, 다음 쓰기가 갱신 | T113 |

### 11.1 남는 위험

| 위험 | 조건 | 완화 |
|---|---|---|
| 운영자가 `--effect none`을 틀리게 단정 | 실제로는 발송됨 | `--reason`·`actor` 기록, `inspect`가 "사람 판정"으로 표시, 외부 멱등 키 권장 |
| 외부 API가 멱등 키를 무시 | 서비스가 중복을 흡수하지 않음 | `UNCERTAIN`은 사람 확인. `--ref`로 결과 참조 |
| 두 호스트가 같은 파일 공유 | NFS/SMB | 미지원 |
| `max_step` 없이 오래 사는 워커 | 하트비트로 계속 연장 | `--max-step` 권장, `doctor` D07 경고 |
| 같은 `run_id` 재사용 | 이전 run `COMPLETED` → 10 | `run_id`에 날짜 포함 규약 |

---

## 12. 시계

### 12.1 인터페이스

```python
class Clock(Protocol):
    def wall(self) -> float: ...        # time.time(), UTC epoch seconds, 영속
    def monotonic(self) -> float: ...   # time.monotonic(), 프로세스 안 대기
```

`RealClock` = `time.time()` / `time.monotonic()`. `ManualClock(wall0, mono0)`은 둘을 따로 주입하고, `reboot()`(monotonic만 0으로)을 제공한다.

### 12.2 규칙

1. **영속 컬럼은 전부 REAL 초(벽시계)**. `time.monotonic()` 저장 금지(G-01).
2. `monotonic`은 **어떤 컬럼에도 저장하지 않는다**. 재부팅을 넘으면 의미가 없다(CK-03: 10.1시간).
3. `--loop --interval`, `--wait --poll`, 재시도 백오프, `selftest` 대기만 `monotonic`.
4. `now`는 파이썬에서 계산해 바인딩. SQL 함수 금지(`strftime('%s','now')`는 텍스트·초 절단, CK-08).
5. `remaining = max(0.0, deadline - now)` — 음수 clamp(C-09·G-05).
6. naive/aware 혼용 금지: 저장은 epoch float 하나(CK-07).

### 12.3 점프 정책

| 상황 | 탐지 | 결과 |
|---|---|---|
| 뒤로 점프 | 쓰기 시 `now < clock_last_wall - 5s` → `W001` | 만료가 늦어진다(생존성 손해). 안전 손해 없음 |
| 앞으로 점프(> `lease_ttl`) | `now - clock_last_wall > lease_ttl` → `W001` | 워치독은 **한 스윕 건너뜀**(전이 없음), `clock_last_wall=now` 갱신. 다음 스윕에서 정상 |
| 프로세스 내 | `wall_delta` vs `mono_delta` 2초 이상 | stderr 경고, 계속 |

- `meta.clock_last_wall`은 **쓰기 트랜잭션에서만** 갱신한다. 읽기 명령은 쓰지 않는다.
- `inspect`/`doctor`는 이 값과 `now`를 비교해 `W001`을 보여준다.

### 12.4 왜 안전한가

- **안전(중복 효과 없음)** = 세대 펜싱 + `intents`가 담보. 시계와 무관.
- **생존(멈춘 것을 알아챔)** = 벽시계 만료 + 워치독. 시계가 틀리면 늦거나 빠를 뿐이다.
- 이 분리가 D4·D5의 이유다.

---

## 13. 공개 API 시그니처

`from __future__ import annotations`(3.10). 모든 예외는 `RunJournalError` 하위이며 `.exit_code`·`.code`.

### 13.1 예외 ↔ 종료 코드

| 예외 | 코드 | exit |
|---|---|---|
| `UsageError` | `RJ-E1xx`, `RJ-E311`, `RJ-E313` | 1 |
| `StoreBusy` / `StoreError` | `RJ-E2xx` | 3 |
| `IntegrityFailure` | `RJ-E4xx` (E204 포함) | 4 |
| `NotFound` | `RJ-E309` | 5 |
| `InternalError` | `RJ-E6xx` | 6 |
| `StateConflict` | `RJ-E312` | 13 |
| `AlreadyDone` | `RJ-E308` | 10 |
| `WaitingApproval` | `RJ-E310` | 11 |
| `NotApproved` | `RJ-E307` | 12 |
| `Fenced` | `RJ-E301` | 13 |
| `NeedsResolution` | `RJ-E306` | 14 |
| `DuplicateDecision` | `RJ-E304` | 15 |
| `KeyMismatch` | `RJ-E303` | 16 |
| `DigestMismatch` | `RJ-E305` | 17 |

### 13.2 `Journal`

```python
class Journal:
    def __init__(self, db_path: str | Path, *, clock: Clock = RealClock(),
                 busy_timeout_ms: int = 5000, synchronous: Literal["FULL","NORMAL"] = "FULL",
                 anchor_path: str | Path | None = None) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> "Journal": ...
    def __exit__(self, *exc) -> None: ...

    # 스키마
    def init(self) -> InitInfo: ...

    # run
    def start_run(self, run_id: str, *, title: str | None = None,
                  planned_steps: Sequence[str] = (),
                  meta: Mapping[str, Any] | None = None,
                  actor: str | None = None) -> StartInfo: ...

    # 게이트
    def claim_step(self, run_id: str, step_id: str, *, key: str,
                   owner: str | None = None, ttl_s: float = 120.0,
                   pure: bool = False, max_attempts: int = 2,
                   max_step_s: float | None = None,
                   unattended: bool = False,
                   approval_ttl_s: float = 900.0,
                   approval_reason: str | None = None) -> Lease: ...

    # 부작용 예약
    def reserve_intent(self, run_id: str, step_id: str, *, token: str,
                       external_key: str | None = None,
                       payload_digest: str | None = None) -> Intent: ...

    # 리스
    def heartbeat(self, run_id: str, step_id: str, *, token: str,
                  extend_s: float | None = None) -> LeaseState: ...

    # 승인
    def request_approval(self, run_id: str, step_id: str, *, token: str,
                         ttl_s: float = 900.0, reason: str,
                         request: Any = None,
                         on_expire: Literal["escalate","deny"] = "escalate",
                         actor: str | None = None) -> ApprovalInfo: ...
    def approve(self, run_id: str, step_id: str, *, actor: str,
                digest: str | None = None, note: str | None = None) -> Decision: ...
    def deny(self, run_id: str, step_id: str, *, actor: str, reason: str) -> Decision: ...

    # 보고
    def complete(self, run_id: str, step_id: str, *, token: str, result: Any = None,
                 effect: Literal["none","applied"] | None = None,
                 ref: str | None = None, no_intent: bool = False) -> Step: ...
    def fail(self, run_id: str, step_id: str, *, token: str, error: str,
             error_code: str | None = None, retryable: bool = False,
             effect: Literal["none","unknown","applied"] | None = None,
             ref: str | None = None) -> Step: ...

    # 유지보수
    def sweep(self, *, policy: Literal["timeout","quarantine","resume"] = "timeout",
              scope: tuple[str, str] | None = None, now: float | None = None,
              stuck_after_s: float | None = 300.0, enforce_stuck: bool = False,
              limit: int = 1000, actor: str | None = None) -> SweepReport: ...
    def resolve_effect(self, run_id: str, step_id: str, *, actor: str,
                       effect: Literal["none","applied"], ref: str | None = None,
                       result: Any = None, reason: str) -> Step: ...
    def requeue(self, run_id: str, step_id: str, *, actor: str, reason: str,
                max_attempts: int | None = None, reset_approval: bool = False) -> Step: ...
    def force_expire_running(self, *, actor: str, reason: str) -> SweepReport: ...

    # 읽기
    def current_step(self, run_id: str, step_id: str) -> Step | None: ...
    def get_run(self, run_id: str) -> RunView: ...
    def list_runs(self, limit: int = 20) -> list[RunSummary]: ...
    def inspect_chain(self) -> ChainReport: ...
    def doctor(self, *, fix: bool = False) -> DoctorReport: ...
```

### 13.3 `store.py`

```python
class Store:
    def __init__(self, path: Path, *, busy_timeout_ms: int, synchronous: str,
                 clock: Clock, anchor: Anchor | None) -> None: ...
    def transaction(self) -> ContextManager[sqlite3.Connection]: ...      # BEGIN IMMEDIATE
    def current_step(self, conn, run_id: str, step_id: str) -> sqlite3.Row | None: ...
    def append_event(self, conn, *, ts: float, run_id, step_id, generation,
                     kind, from_state, to_state, actor, detail) -> tuple[int, str]: ...
    def cas_step(self, conn, *, run_id: str, step_id: str, generation: int,
                 expect_state: str, expect_token: str | None,
                 require_lease_expired: bool = False,
                 require_lease_alive: bool = False,
                 require_intent_state: str | None = None,
                 require_deadline_after: float | None = None,
                 require_deadline_before: float | None = None,
                 require_digest: str | None = None,
                 sets: Mapping[str, Any]) -> int: ...                   # rowcount
    # cas_step은 호출부가 조건을 "잊을 수 없게" 만든다(감사 §6 권고6):
    #   lease·intent·deadline·digest 조건이 하나의 UPDATE 에 함께 들어간다.
    def new_generation(self, conn, *, prev: sqlite3.Row, key: str | None,
                       reason: str, attempt_delta: int = 1,
                       max_attempts: int | None = None) -> bool: ...
    def chain_head(self, conn) -> tuple[str, int]: ...
    def verify_chain(self, conn, anchor: Anchor | None) -> ChainReport: ...
```

### 13.4 `current_step` 규칙 (A-03)

```python
def current_step(self, conn, run_id, step_id):
    # 반드시 MAX(generation). SELECT ... fetchone() 금지.
    return conn.execute(
        "SELECT * FROM v_current_steps WHERE run_id=? AND step_id=?",
        (run_id, step_id)).fetchone()
```

- 코드 리뷰·정적 스캔 규칙: `FROM steps`를 직접 쓰는 곳은 `store.py`의 명시 함수뿐이고, 모든 조회는 `v_current_steps` 또는 `generation`을 ORDER BY DESC LIMIT 1로 명시한다. T42가 소스 스캔으로 확인한다.

---

## 14. CLI 명세

### 14.1 실행 형태

```
run-journal [전역옵션] <명령> [명령옵션]

전역: --db PATH  --anchor PATH  --no-anchor  --json  --quiet  --no-color
      --synchronous full|normal  --busy-ms N  --timeout S  --unattended  --version  --help
```

- `--busy-ms`(기본 5000, 100~60000)는 SQLite `busy_timeout`이고, 명령 하나의 lock 대기 **상한**이다: 재시도 5회 × 백오프 지터 50~250ms를 더해도 **최악 ~30초**(N-9). 그보다 큰 상한은 `--timeout`으로 늘린다.

- `python -m run_journal`과 동일. `bin/run-journal`(POSIX sh), `bin/run-journal.cmd`(Windows, `py`→`python` 폴백).
- 출력 인코딩: `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` 시도. 사람 출력은 ASCII 위주(cp949 콘솔, PX-05).
- 사람 출력은 로컬 시간(`YYYY-MM-DD HH:MM:SS`), JSON은 UTC ISO ms.

### 14.2 종료 코드 (정본)

| 코드 | 이름 | 뜻 | 호출자 행동 |
|---|---|---|---|
| 0 | OK | 성공·기록됨 | 계속 |
| 1 | USAGE | 사용법·설정·프로토콜 오류(`intent` 없이 `--effect applied` 등) | 고친다 |
| 2 | STEP_FAILED | 현재 세대가 `FAILED`(효과 판정 완료) | run 실패 처리 |
| 3 | STORE_UNKNOWN | DB 잠김·IO — **상태 미확정** | 가정 금지, `inspect` 후 재시도 |
| 4 | INTEGRITY | 스키마·체인·앵커·`integrity_check` 실패 | `doctor` |
| 5 | NOT_FOUND | run/step 없음 | id 확인 |
| 6 | INTERNAL | 예상 밖 예외 | 보고 |
| 8 | SELFTEST_FAILED | `selftest` 실패 | 구현 수정 |
| 10 | ALREADY_DONE | 완료·이미 확정 — **건너뛴다** | skip |
| 11 | WAITING_APPROVAL | 승인 대기 | 승인 작업으로 넘김 |
| 12 | NOT_APPROVED | 거부·취소·승인 만료 | 멈춤 |
| 13 | FENCED | 다른 소유자·최신 세대·이미 실행 중 | 재검사, 효과 재시도 금지 |
| 14 | NEEDS_RESOLUTION | `UNCERTAIN`·`DEAD_LETTER`·발신됨/미완료 | `inspect` → `recover` |
| 15 | DUPLICATE_DECISION | 이미 승인/거부됨 | 무시 |
| 16 | KEY_MISMATCH | 같은 step, 다른 입력 키 | 새 step id |
| 17 | DIGEST_MISMATCH | 승인 digest 불일치 | 요청 재확인 |

> **규약 차이**: 검증 체크리스트 I-10은 "0 성공 / 1 실패 / 2 사용 오류 / 3 보류 / 6 판정 불가"를 *예시*로 들었다. 이 프로젝트는 **"건너뜀(10)·대기(11)·거부(12)·펜싱(13)·확인 필요(14)·중복(15)·키 불일치(16)"를 스크립트가 구분**해야 하므로 더 세분화했다. 같은 코드가 두 뜻을 갖지 않으며, 표가 정본이다(I-01).

**명령별 발생 가능 코드**

| 명령 | 코드 |
|---|---|
| `init` | 0·1·3·4·6 |
| `start` | 0·10·1·3·4·6 |
| `step` | 0·2·10·11·12·13·14·16·1·3·4·6 |
| `intent` | 0·1·3·4·13·14 |
| `heartbeat` | 0·13·1·3·4·6 |
| `await-approval` | 0·11·13·1·3·4·6 |
| `approve` | 0·12·13·15·17·1·3·4·6 |
| `deny` | 0·12·13·15·1·3·4·6 |
| `complete` | 0·1·3·4·6·10·13 |
| `fail` | 0·1·3·4·6·13 |
| `watchdog` | 0·1·3·4·6 |
| `recover` | 0·1·3·4·6·13 |
| `inspect` | 0·1·3·4·6 |
| `doctor` | 0·1·3·4·6 |
| `selftest` | 0·8·1·6 |

### 14.3 `init`

```
run-journal init [--db PATH] [--anchor PATH]
```

- 디렉터리·DB·스키마 v1·WAL·앵커 초기화. `created` 여부 출력.
- 이미 있고 버전이 같으면 exit 0(`created=false`). 버전 다르면 4.
- `:memory:`·디렉터리 실패 → 1.
- JSON: `{"schema":"run-journal.init/1","db":"…","anchor":"…","created":true,"schema_version":1,"chain_len":0}`

### 14.4 `start`

```
run-journal start --run ID [--title T] [--steps a,b,c] [--meta JSON|@FILE] [--by ACTOR]
```

- `--run` 패턴 `[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}`, 계획 ≤200·중복 불가, meta ≤8 KiB.
- 새 run → `ACTIVE`, `run_created`. 기존 `ACTIVE`/`PAUSED` → `resumed=true`, 새 이벤트 0. 종료 → 10.
- **예외(M-5)**: run이 종료 상태여도 **비종료 현재 세대가 하나라도 있으면** `ACTIVE`로 복구하고 `run_state_repaired`를 남기며 **0(resumed=true)** 을 돌려준다. requeue된 단계를 스크립트가 실행할 수 있어야 한다. `inspect`/`doctor`도 같은 판정을 쓴다.
- 계획이 저장된 것과 다르면 `W004` 이벤트 + 경고, **원 계획 유지**.

### 14.5 `step`

```
run-journal step --run R --step S (--key K | --key-input PATH|-)
                 [--owner O] [--ttl S] [--pure] [--no-intent] [--max-attempts N]
                 [--max-step S] [--token-out FILE]
                 [--unattended] [--approval-ttl S] [--reason TEXT]
                 [--wait S] [--poll S]
```

| 옵션 | 기본 | 설명 |
|---|---|---|
| `--key` | — | 멱등 키(≤128, 제어문자 금지). **실행 시각·PID·랜덤 금지** |
| `--key-input` | — | 파일(또는 `-` stdin) 바이트의 `sha256`. `--key`와 배타. **결정론적 키의 권장 방법** |
| `--ttl` | 120 | 리스 TTL(5~86400) |
| `--pure` | off | 외부 효과 없는 단계. 한 번 효과 단계면 되돌릴 수 없다 |
| `--no-intent` | off | **이 세대는 예약 없이 실행한다는 선언**(`intent_free=1`, M-1). 만료 시 `effect=NONE`을 허용하는 유일한 근거 |
| `--max-attempts` | 2 | 1~20. 계보에서 **상향만** 가능(줄이려면 새 `step_id`). 크래시 후 재개를 위해 기본 2 |
| `--max-step` | 없음 | 리스 연장 상한(초) |
| `--token-out` | 없음 | 토큰 0600 원자 쓰기 |
| `--unattended` | 전역 | 부작용 단계를 `WAITING_APPROVAL`로 라우팅 |
| `--wait`/`--poll` | 0/5 | 승인 대기를 조건 재확인으로 기다림(monotonic). `--wait` 초과 시 11 |

```
NEW   daily-digest/send_mail  attempt 1/1  gen 1  lease 120s  approved=no
token 4f2a9c0d1e8b7a63f5d2c4b1a09e8f7d
SKIP  …/fetch        already COMPLETED (key matched)
WAIT  …/send_mail    approval until 15:15:00 (853s left)
HOLD  …/send_mail    UNCERTAIN: intent reserved, outcome unknown (recover --effect none|applied)
BUSY  …/fetch        lease held by host:4242 until 15:02:10
```

### 14.6 `intent`

```
run-journal intent --run R --step S --token T
                   [--external-key K] [--payload-digest HEX|--payload FILE]
```

- `RUNNING`+토큰 일치에서 `intents` 예약(`INTENT`). **외부 호출 전에** 부른다. `pure=1` 단계에서는 `RJ-E311`(효과 단계가 아니다).
- 키의 상태가 `INTENT`(다른 세대) → exit 14(`UNCERTAIN`). `CONFIRMED` → exit 14(`이미 적용됨` → `recover --effect applied`). `VOID` → 재예약(`revision+1`) 0.
- `--external-key` 기본 = 단계의 멱등 키.
- 이미 이 세대에서 예약했고 같은 외부 키면 **0**(재사용, 새 이벤트 0).

### 14.7 `heartbeat`

```
run-journal heartbeat --run R --step S --token T [--extend S]
```

- 성공 시 남은 리스·하드 데드라인. `extend` 기본 = 클레임 ttl.
- 만료·토큰 불일치·세대 불일치 → 13 + `heartbeat_rejected`.

### 14.8 `await-approval` / `approve` / `deny`

```
run-journal await-approval --run R --step S --token T --reason TEXT
                           [--ttl S] [--request JSON|@FILE]
                           [--on-expire escalate|deny] [--by ACTOR]
run-journal approve --run R --step S --by ACTOR [--digest HEX] [--note TEXT]
run-journal deny    --run R --step S --by ACTOR --reason TEXT
```

- `await-approval`: 0(이미 승인) / 11(대기) / 13(다른 digest·상태).
- `approve`: 0 / 12(만료) / 15(중복) / 17(digest 불일치) / 13.
- `deny`: 0 / 12 / 15 / 13.

```
WAIT  …/send_mail  approval requested  ttl 900s  deadline 15:15:00
      reason 12명에게 발송      digest sha256:ab12…
OK    …/send_mail  approved by jun  → PENDING (step to run)
LATE  …/send_mail  approval deadline passed  → DEAD_LETTER  (recorded: late_approval_rejected)
```

### 14.9 `complete`

```
run-journal complete --run R --step S --token T
                     [--result JSON|@FILE] [--ref REF] [--effect none|applied] [--no-intent]
```

- `RUNNING`+토큰·세대 일치 → `COMPLETED`.
- `--effect applied`(기본: `pure`면 `none`, 아니면 `applied`)는 `intents.state='INTENT'` 필요(`RJ-E311`, exit 1). 성공 시 `CONFIRMED` + `result_ref`.
- **`pure=0` + `--effect applied`에 `--ref`가 없으면 `W021`**(N-6). 결과 참조는 "무엇이 나갔나"의 확인 재료다.
- `--effect none`: 효과 없음 확정. `intents`가 `INTENT`면 `VOID` + `W018`.
- `pure=1` 단계에 `--effect applied` → `W013` 후 `none`으로 처리.
- `COMPLETED` → 10(멱등). 그 외 상태·토큰 불일치 → 13.
- `result` ≤ 8 KiB, `result_hash = sha256(canonical_bytes(result))`, **비밀값 저장 금지**(참조만).

### 14.10 `fail`

```
run-journal fail --run R --step S --token T [--error TEXT] [--code CODE]
                 [--retryable] [--effect none|unknown|applied] [--ref REF]
```

- `effect` 기본: `pure`면 `none`, 아니면 `unknown`(fail-closed).
  - `none`: `intents→VOID`(재실행 가능).
  - `unknown`: `INTENT` 유지, `may_have_run=1` → `UNCERTAIN`(확인 필요).
  - `applied`: `intents→CONFIRMED`, `may_have_run=1`. 효과는 나갔는데 단계는 실패 → `recover --effect applied`로 `COMPLETED` 세대를 만든다.
- **`--retryable`과 `--effect applied`는 배타**(`E109`, exit 1). applied면 `FAILED`로만 남고 재시도 세대를 만들지 않는다(M-2).
- `--retryable` + 시도 여유 → `FAILED` + **새 세대 `PENDING`**(`retry_scheduled`), exit 0. 새 세대는 `intent_free`를 이어받는다. **키에 `intent IN ('INTENT','CONFIRMED')`가 남아 있으면 새 세대를 만들지 않는다**(R-1) — `INTENT`면 `FAILED`만 남기고(재개는 `recover --effect none|applied`), `CONFIRMED`면 §6.3/S5b가 잡는다.
- `--retryable` + 소진 → `DEAD_LETTER(retries_exhausted)`, exit 0.
- 그 외 → `FAILED`, exit 0.
- `intent=INTENT`를 남기면 `may_have_run=1`.
- 이미 `FAILED`/`DEAD_LETTER` → 0(`duplicate=true`). `COMPLETED` → 13.

### 14.11 `watchdog`

```
run-journal watchdog [--once|--loop] [--interval S]
                     [--stuck-after S] [--enforce-stuck]
                     [--limit N] [--skip-on-clock-jump] [--by ACTOR]
```

- 기본 `--once`. `--loop`은 monotonic 간격.
- 출력: `scanned / timed_out / approvals_expired / stuck / runs_repaired / unknown(잠김) / remaining`.
- DB 잠김 → 이번 스윕 건너뜀(상태 불변), `unknown` 건수 보고(D-10).

```
sweep  scanned 6  timed_out 1  approvals_expired 1  stuck 0  runs_repaired 1  unknown 0
  timed_out         daily-digest/summarize     gen1  lease expired 14s  UNCERTAIN
  approval_expired  daily-digest/send_mail     gen1  deadline passed    -> DEAD_LETTER
```

### 14.12 `recover`

```
run-journal recover [--run R [--step S]] [--policy quarantine|resume|timeout]
                    [--effect none|applied] [--ref REF] [--reason TEXT]
                    [--check CMD...]
                    [--requeue] [--max-attempts N] [--reset-approval]
                    [--force-expire-running --reason TEXT]
                    [--dry-run] [--by ACTOR] [--verify]
```

- `--effect`/`--requeue`는 `--run`+`--step` 필수, 서로 배타.
- `--dry-run`은 쓰기 0.
- `--force-expire-running`은 `--reason` 필수, `UNSAFE` 표시.
- `--verify`는 시작 전 체인·앵커 검증(실패 시 4).
- exit: 0, 13(효과 미확정에서 `--requeue`), 5, 1.

### 14.13 `inspect`

```
run-journal inspect [RUN] [--step S] [--events N] [--generations]
                    [--verify] [--head] [--uncertain] [--held] [--limit N]
```

- 인자 없음 → run 목록(최근 `--limit` 20).
- `RUN` → 요약(상태·계획·완료·**held**), 현재 세대 표(상태·gen·attempt·effect·approval·lease·결과/오류), 경고, (옵션) 이벤트.
- `--generations` → 과거 세대 포함 전체 행(세대별 결과·오류·시각).
- `--uncertain` → `UNCERTAIN` 단계만. `--held` → `WAITING_APPROVAL`+`DEAD_LETTER`+`UNCERTAIN`.
- `--verify` → 체인+앵커 검증(읽기 전용). `--head` → `seq`·`hash` 한 줄.

```
run   daily-digest-20261205  PARTIAL  planned 3  done 2  held 1
      created 15:00:01  updated 15:21:40

STEP        GEN  STATE        ATT  EFFECT     APPROVAL   LEASE      RESULT / ERROR
fetch       1    COMPLETED    1    APPLIED    -          -          sha256:77d2…
summarize   1    COMPLETED    1    APPLIED    -          -          sha256:4ab0…
send_mail   1    DEAD_LETTER  1    UNCERTAIN  EXPIRED    -          approval_expired  MAY-HAVE-RUN

W006 planned step never started: (none)
W009 1 approval expired without decision (send_mail)
chain ok  events 14  head 3c9d5e…  anchor seq 14  ok
```

- **읽기 전용**. 만료됐지만 미스윕인 행은 `RUNNING (lease expired, pending sweep)`처럼 **표시만** 한다. 각 세대의 `last_event_hash` 앞 8자를 함께 보여 재개 판단의 재료를 준다(I-03).
- **`human-void` 표시(N-10)**: `intents.state='VOID'`이고 `resolved_by` 가 있으면 `EFFECT NONE (human-void by <actor>: <note>)`로 보여 준다. 사람이 "아니 나갔다"고 단정한 자리임을 숨기지 않는다.
- **`intent_free` 표시(M-1)**: `pure=0`에 `intent_free=1`인 세대는 `EFFECT NONE (no-intent declared)`로 표시한다. "모름"과 "선언된 예약 없음"을 표에서 구분한다.

### 14.14 `doctor`

```
run-journal doctor [--fix] [--json]
```

- D01~D20(§17.2). 문제 있으면 exit 4.
- `--fix`는 **run 상태 재계산(S23)만**. 단계·리스·승인·의도는 건드리지 않는다.

### 14.15 `selftest`

```
run-journal selftest [--scenario S01] [--list] [--json]
```

- 임시 **파일 DB**에서 30 시나리오. 실제 수면 없음(ManualClock), 네트워크 없음, `assert` 없음. 실패 시 8.

### 14.16 JSON 스키마

정규 JSON: 키 정렬, `ensure_ascii=false`, float 6자리, `NaN` 금지.

```json
{"schema":"run-journal.step/1","ok":true,"outcome":"claimed",
 "run_id":"daily-digest-20261205","step_id":"fetch","generation":1,"state":"RUNNING",
 "attempt":1,"max_attempts":2,"owner":"host:4242","lease_token":"4f2a…",
 "lease_expires_at":"2026-12-05T15:02:01.000Z","pure":false,
 "effect":"NONE","approval_state":"NONE","may_have_run":false,"warnings":[]}
```

| 스키마 | 필수 필드 |
|---|---|
| `run-journal.init/1` | `db`, `anchor`, `created`, `schema_version`, `chain_len` |
| `run-journal.start/1` | `run_id`, `state`, `resumed`, `plan_steps`, `steps[{step_id,generation,state,attempt}]`, `warnings` |
| `run-journal.step/1` | 위 + `outcome`(`claimed`·`skip`·`waiting`·`needs_resolution`·`failed`·`not_approved`·`fenced`·`key_mismatch`), `reason` |
| `run-journal.intent/1` | `idempotency_key`, `external_key`, `intent_state`, `revision` |
| `run-journal.heartbeat/1` | `lease_expires_at`, `remaining_s`, `heartbeat_count`, `hard_deadline` |
| `run-journal.approval/1` | `approval_state`, `deadline`, `digest`, `approved` / `denied`, `by` |
| `run-journal.complete/1` | `state`, `effect`, `result_hash`, `result_ref`, `finished_at` |
| `run-journal.fail/1` | `state`, `error_code`, `retryable`, `effect`, `may_have_run` |
| `run-journal.watchdog/1` | `scanned`, `timed_out`, `approvals_expired`, `stuck`, `runs_repaired`, `unknown`, `remaining`, `actions[]` |
| `run-journal.recover/1` | `policy`, `actions[]`, `dry_run`, `chain_ok` |
| `run-journal.inspect/1` | `run{…}`, `steps[]`, `warnings[]`, `chain{ok,events,head,anchor,first_bad_seq}` |
| `run-journal.doctor/1` | `ok`, `checks[{id,name,ok,detail}]`, `warnings[]`, `fixed[]` |
| `run-journal.selftest/1` | `passed`, `failed`, `total`, `scenarios[{id,name,ok,detail}]` |
| `run-journal.error/1` | `code`, `message`, `exit_code`, `details[]` |

---

## 15. 실패 코드 카탈로그

### 15.1 사용법·설정 (`RJ-E1xx`) → exit 1

| 코드 | 의미 |
|---|---|
| `E101` | 알 수 없는 명령·옵션 |
| `E102` | `run_id`/`step_id` 형식·길이, 계획 중복·과다 |
| `E103` | 멱등 키 누락·형식 위반 |
| `E104` | `:memory:` 거부 |
| `E105` | DB·앵커 경로 생성·쓰기 불가 |
| `E106` | TTL/간격 범위 위반(0·음수 포함) |
| `E107` | `max_attempts` 범위(1~20) |
| `E108` | 결과/메타 상한 초과 |
| `E109` | 배타 플래그 조합 |
| `E110` | 필수 값 누락(`--token`, `--by`, `--reason`) |
| `E111` | JSON 파싱·정규화 실패(`NaN` 포함) |

> `E311`·`E313`은 사용법 오류(exit 1)지만 번호가 3xx라 분류가 헷갈리지 않도록 **§15.3 표**에 모아 두었다(N-7·N-5 — 코드 표는 한 곳만 정본).

### 15.2 저장소 (`RJ-E2xx`) → exit 3 (E204는 4)

| 코드 | 의미 |
|---|---|
| `E201` | `SQLITE_BUSY` 재시도 소진 — 상태 미확정 |
| `E202` | 열기·쓰기 IO 실패 |
| `E204` | `user_version` 불일치(exit 4) |
| `E205` | 스키마 생성 실패 |

### 15.3 상태 (`RJ-E3xx`)

| 코드 | exit | 의미 |
|---|---|---|
| `E301` | 13 | 세대·토큰 불일치(펜싱) |
| `E302` | 13 | 리스 보유 중 |
| `E303` | 16 | 같은 step, 다른 멱등 키 |
| `E304` | 15 | 중복 승인·거부 |
| `E305` | 17 | 승인 digest 불일치 |
| `E306` | 14 | 사람 판정 필요(`UNCERTAIN`·`DEAD_LETTER`·발신됨/미완료) |
| `E307` | 12 | 거부·취소·승인 만료 |
| `E308` | 10 | 이미 완료·이미 확정 |
| `E309` | 5 | run/step 없음 |
| `E310` | 11 | 승인 대기 |
| `E311` | **1** | `intent` 없이 `--effect applied`(프로토콜 위반). **번호가 3xx지만 사용법 오류**다(N-7 — 표와 코드를 맞추기 위해 여기 둔다) |
| `E312` | 13 | 현재 상태에서 허용 불가 |
| `E313` | 1 | 다른 단계가 쓰는 멱등 키(N-5) |

### 15.4 무결성 (`RJ-E4xx`) → exit 4

| 코드 | 의미 |
|---|---|
| `E401` | 해시 불일치 |
| `E402` | 체인 길이·머리 불일치 |
| `E403` | `seq` 빈틈 |
| `E404` | 세대 마지막 이벤트 불일치 |
| `E405` | 앵커 대비 **꼬리 절단·롤백** |
| `E406` | 앵커 대비 **이력 재작성** |
| `E410` | **`integrity_check` 실패**(M-4 — 재시도 불가이므로 exit 4) |
| `E411` | **`foreign_key_check` 실패**(M-4) |

### 15.5 경고 (`RJ-W0xx`)

| 코드 | 의미 |
|---|---|
| `W001` | 벽시계 점프 |
| `W002` | (예약 — N-8) |
| `W003` | 계획에 없는 단계 |
| `W004` | run 계획과 다른 `--steps` |
| `W005` | **본문 없는** 승인에 digest 없이 승인(M-3: 본문이 있으면 `E305`) |
| `W006` | 계획 단계 누락(`INCOMPLETE`) |
| `W007` | 스턱 의심 |
| `W008` | `synchronous=normal` |
| `W009` | 만료됐지만 미스윕 승인 |
| `W010`~`W012` | (예약 — N-8. `W012`은 네트워크 FS 경로 경고로 쓸 자리) |
| `W013` | `pure` 단계에 `--effect applied` |
| `W014` | 앵커 쓰기 실패 |
| `W015` | 앵커 없음(절단 탐지 꺼짐) |
| `W016` | 앵커 지연(정상 범위) |
| `W017` | `--no-intent`로 확정(`intent_free` 선언) |
| `W018` | `intent`가 있는데 `--effect none` |
| `W019` | 예약 없이 `--effect applied`(사람 판정) |
| `W020` | 스윕이 DB 잠김으로 끝남(연속 3회면 경고) |
| `W021` | **`pure=0` `--effect applied`에 `--ref` 없음**(N-6) |
| `W022` | 같은 실패를 다시 보고함(`fail` 중복, 정보) |

---

## 16. 테스트 목록 (unittest 168 = T01~T168)

- 실행: `python -m unittest discover -s tests -v`
- **결정론**: 모든 시간은 `ManualClock`, 난수는 `random.Random(seed)`. 실제 수면은 `--loop` 테스트 하나(T97)뿐.
- `assert` 문 금지. 경쟁은 **파일 DB + 별 프로세스**(`multiprocessing`/`subprocess`). `:memory:` 금지(SQ-06).
- 크래시 주입은 3종(J-04): ① `COMPLETED` 전 사망 ② `intent` 후 사망 ③ 발신 전 사망.
- 무결성 4종(J-05): 꼬리 절단·중간 변조·재생·스냅샷 롤백.

### 16.1 정규화·해시 (`test_canonical.py`, `test_hashchain.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T01 | 같은 dict, 다른 삽입 순서 / 공백 | `canonical_bytes` 동일, 한글 보존 |
| T02 | `NaN`/`Infinity` | `RJ-E111` |
| T03 | 고정 이벤트 벡터 3건 | 알려진 sha256 3개(플랫폼 무관) |
| T04 | REAL 시각 `round(6)` | 같은 초 → 같은 해시 |
| T05 | `detail` 1건 변조 | `hash_mismatch`, `first_bad_seq` 정확 |
| T06 | 중간 삭제 / 꼬리 삭제(앵커 없음/있음) | `seq_gap` / `length_mismatch`·`E405` |

### 16.2 시계 (`test_clock.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T07 | `RealClock.wall()` 100회 | float, 감소 없음 |
| T08 | `1_700_000_000.123456` → ISO | `2023-11-14T22:13:20.123Z` |
| T09 | `ManualClock.reboot()`(monotonic 0) | 영속 만료 판정 **불변** — 재부팅이 고아 복구를 멈추지 않는다(CK-03) |
| T10 | 벽시계 −1h | `W001`, 전이 정상 |
| T11 | 벽시계 +1h (> ttl), 워치독 | 한 스윕 건너뜀, 전이 0, 다음 스윕 정상 |
| T12 | `remaining` 음수 | 0으로 clamp, 예외 없음 |

### 16.3 스키마·저장소 (`test_store.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T13 | `init` | DB·스키마·WAL·앵커, POSIX `0600` |
| T14 | `init` 두 번 | exit 0, `created=false` |
| T15 | `user_version=2` | `E204`, exit 4, 변경 없음 |
| T16 | 예외 중 상태+이벤트 | 둘 다 롤백, 체인·앵커 불변 |
| T17 | `BEGIN` 문 스캔 | 암묵 트랜잭션 없음, 모든 `BEGIN`이 `IMMEDIATE` |
| T18 | 다른 연결이 쓰기 tx 보유 | busy 후 exit 3, 변경 없음, lock≠FAILED |
| T19 | `:memory:` | `E104` |
| T20 | `PRAGMA journal_mode`을 tx 안에서 | `cannot change into wal mode` 재현, 코드가 tx 밖에서만 실행 |
| T21 | `BEGIN IMMEDIATE` 중 kill -9 | 미커밋 롤백, `integrity_check ok`(SQ-16) |
| T22 | 5프로세스 × 60건 IMMEDIATE | **300/300, 손실 0**(SQ-11) |
| T23 | 5프로세스 × 60건 암묵 DEFERRED(대조) | 손실 재현(테스트가 규칙을 문서화) |
| T24 | `v_current_steps` | 옛 세대·새 세대 중 MAX만 반환 |
| T25 | 스레드 간 연결 공유 | `ProgrammingError`(SQ-15) |
| T26 | 앵커 원자 교체(temp+replace) | 읽는 쪽이 깨진 앵커를 보지 않음(TL-06) |

### 16.4 run (`test_run.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T27 | `start` 새 run | `ACTIVE`, 계획 저장, `run_created` |
| T28 | `start` 기존 `ACTIVE`/`PAUSED` | `resumed=true`, 새 이벤트 0 |
| T29 | `start` 종료 run | 10 |
| T30 | run_id 형식 4종 | `E102` |
| T31 | 계획 중복·201개 | `E102` |
| T32 | meta 8 KiB 초과 | `E108` |
| T33 | 다른 `--steps` | `W004`, 원 계획 유지 |
| T34 | 계획에 없는 단계 | `planned=0`, `W003` |

### 16.5 세대·클레임 (`test_generation.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T35 | 새 단계 클레임 | gen1, attempt1, 토큰 32hex, `RUNNING` |
| T36 | 리스 유효 재클레임 | 13, 상태 불변 |
| T37 | `PENDING` 클레임 | 같은 세대, `RUNNING` |
| T38 | `fail --retryable`(같은 키) / 종료 후 **키를 바꾼** `step` | `FAILED` + gen2 `PENDING` / gen2 `PENDING`(새 키, `key_mismatch` 이벤트) |
| T39 | gen2 클레임 | gen2 `RUNNING`, gen1 `FAILED` 유지 |
| T40 | 옛 워커(gen1) 완료 | gen1 0행(이미 단말), gen2 불변(WD-05 차단) |
| T41 | 옛 워커(gen1) 하트비트 | 0행, 13 |
| T42 | 소스 스캔: `FROM steps` 직접 조회 | `store.py` 외 0, 모든 조회가 MAX/뷰 |
| T43 | `inspect --generations` | 모든 세대·결과·오류 표시 |
| T44 | run 완료 판정 / 완료 세대 재클레임 / 같은 키 두 번 완료 | 옛 세대 미완료가 있어도 현재 세대 모두 종료면 완료(SQ-18) / 같은 키 `step` → 10 / 두 번째 `COMPLETED`는 UNIQUE 위반 |
| T45 | 비종료 세대 2개 시도(불변식) | `I3` 위반 → `E404`/`doctor` |
| T46 | gen 번호 연속성 | 1..N, 빈틈 없음 |
| T47 | 새 세대 초기화 표(§5.4) | owner/lease/result/error가 NULL/0 |
| T48 | 단말 행 UPDATE 시도 | `WHERE state` 불일치로 0행, 상태 불변 |

### 16.6 의도·효과 (`test_intent.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T49 | `intent` 예약 | `INTENT`, `revision=1`, `intent_reserved` |
| T50 | 같은 세대 같은 외부 키 재예약 | 0, 새 이벤트 0 |
| T51 | 다른 세대에서 같은 키(`INTENT`) | 14 `UNCERTAIN` |
| T52 | `CONFIRMED` 키로 `intent` | 14(이미 적용) → `recover --effect applied` 안내 |
| T53 | `complete --effect applied` | `CONFIRMED` + `result_ref`, `intent_confirmed` |
| T54 | `intent` 없이 `--effect applied` | `E311`, 상태 불변 |
| T55 | `--no-intent` | 0, `W017` |
| T56 | `fail --effect none` | `intents(VOID)`, 재실행 가능 |
| T57 | `fail --effect unknown` / `--effect applied` | `INTENT` 유지·`may_have_run=1` / `CONFIRMED`·`may_have_run=1` |
| T58 | `VOID` 재예약 | `INTENT`, `revision=2` |
| T59 | `complete --effect none` + `INTENT` | `VOID`, `W018` |
| T60 | 효과 파생 표(5상태) | `NONE`/`IN_FLIGHT`/`UNCERTAIN`/`APPLIED`/`NONE` |

### 16.7 하트비트·실패·재시도 (`test_lease.py`, `test_fail.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T61 | 하트비트 | 리스 연장, `count+1`, `heartbeat` |
| T62 | 잘못된 토큰 | 13, `heartbeat_rejected` |
| T63 | 만료 후 하트비트 | 13, 연장 없음 |
| T64 | `--max-step` 상한 | `MIN(now+extend, hard_deadline)` |
| T65 | `fail` 기본 | `FAILED`, `effect=UNCERTAIN`(intent 유지), `may_have_run=1` |
| T66 | `fail --effect none` | `FAILED`, `VOID` |
| T67 | 재시도 소진 | `DEAD_LETTER(retries_exhausted)` |
| T68 | `fail` 중복 | 0, `duplicate=true`, 새 이벤트 0 |
| T69 | `complete` 뒤 `fail` | 13 |
| T70 | `fail --retryable` + `INTENT` | 새 세대 생성, `step`은 14(`UNCERTAIN`) |

### 16.8 승인 (`test_approval.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T71 | 요청 | `WAITING_APPROVAL`, 리스 NULL, deadline, digest, 11 |
| T72 | 같은 digest 재요청 | 11, 새 이벤트 0 |
| T73 | 승인 뒤 `await-approval` | 0 `already_approved` |
| T74 | 승인 | `PENDING`, `APPROVED`, 0 |
| T75 | 두 번째 승인 | 15(AP-03 차단) |
| T76 | **만료 8ms 뒤 승인**(SQL 재확인) | 12, `DEAD_LETTER`/`CANCELED`, 0/200 수락 금지(AP-02) |
| T77 | 옛 세대 승인(gen1 만료, gen2 대기) | gen2만 승인(AP-06) |
| T78 | digest 불일치 | 17, 상태 불변 |
| T79 | digest 없이 승인 | 0, `W005` |
| T80 | `deny` | `CANCELED`, 0 |
| T81 | `deny` 뒤 `step` | 12 |
| T82 | `on_expire=deny` 만료 | `CANCELED` |
| T83 | 만료 뒤 `approve`(워치독 미실행) | 12 + `late_approval_rejected` |
| T84 | 승인 vs 워치독 동시(2연결) | 정확히 하나만 전이 |
| T85 | 승인 vs 거부 동시 | 하나만 |
| T86 | `WAITING_APPROVAL`은 고아 스윕 제외 | 워치독이 건드리지 않음(B-07) |

### 16.9 워치독 (`test_watchdog.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T87 | 만료 리스 | `TIMED_OUT`, `may_have_run`(의도 있으면 1) |
| T88 | `complete` 먼저 → 워치독 | 워치독 0행, `COMPLETED` 유지(WD-02) |
| T89 | 워치독 먼저 → `complete` | 13, `TIMED_OUT` 유지(WD-04) |
| T90 | 후보 SELECT 후 하트비트 → 스윕 | 0행, `RUNNING` 유지(WD-08/09) |
| T91 | 워치독 2개 동시 | 세대 증가 1회(WD-06/07) |
| T92 | 8스레드 완료/워치독 | 최종 상태 1개, 전이 1건 |
| T93 | 스턱 경고 | 세대당 1회, 상태 불변 |
| T94 | `--enforce-stuck` | `TIMED_OUT` |
| T95 | 같은 스윕 2회 | 두 번째 0건 |
| T96 | 종료 세대 + 열린 run | run 재계산(`COMPLETED`/`PARTIAL`/`INCOMPLETE`) |
| T97 | `--loop` 2회 | 실제 수면 1곳, 중복 전이 0 |
| T98 | run 이중 닫기 경쟁 | 이벤트 1건 |
| T99 | DB 잠김 중 스윕 | 건너뜀, `unknown` 보고, 상태 불변 |
| T100 | `--limit` | 상한 처리, `remaining` |

### 16.10 복구 (`test_recover.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T101 | `UNCERTAIN` `step` | 14, 자동 실행 없음 |
| T102 | `--effect none` | `VOID`, 새 세대 `PENDING`, 재실행 |
| T103 | `--effect applied --ref` | `CONFIRMED`, **새 세대 `COMPLETED`**, 재실행 0 |
| T104 | `intent` 없는 `--effect applied` | 허용 + `W019`(사람 판정) |
| T105 | `INTENT`에 `--requeue` | 13 |
| T106 | `DEAD_LETTER` `--requeue` | 새 세대, `max_attempts` 상향 |
| T107 | `--check` exit 0/10/그 외 | applied/none/unknown |
| T108 | `--force-expire-running` | `--reason` 필수, `UNSAFE`, 이벤트 |
| T109 | `--dry-run` | 쓰기 0 |
| T110 | `--policy quarantine/resume/timeout` | 세 정책 결과 |

### 16.11 앵커·무결성 (`test_anchor.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T111 | 정상 200건 | 체인 ok, 앵커 ok |
| T112 | 꼬리 2건 삭제 | 앵커 대조로 `E405`(CH-03/06) |
| T113 | 120건 스냅샷 롤백 | `E405`(CH-08) |
| T114 | 중간 변조 | `E401` |
| T115 | 옛 레코드 재생 | `prev_mismatch` |
| T116 | 앵커 없음 | `W015`, 체인만 검증 |
| T117 | `max(seq) > anchor.seq` | `W016`(실패 아님) |
| T118 | 앵커 쓰기 실패 | `W014`, 명령은 성공 |
| T119 | `inspect --head` | 외부 보관용 `seq`·`hash` |
| T120 | 10,000건 검증 | 2초 이내, 스트리밍 |

### 16.12 다중 프로세스 (`test_multiprocess.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T121 | 8프로세스 만료 리스 인수 | **1/8**(LS-02) |
| T122 | 4프로세스 × 25 하트비트 | `count=100`, 손실 0 |
| T123 | 4프로세스 × 50 이벤트 | 체인 유효, 분기 없음, seq 연속 |
| T124 | 4프로세스 busy 경합 | 재시도 후 성공/3, 손상 0, 이벤트 수 = 성공 수 |
| T125 | POSIX `kill -9` 워커 | 만료 → `TIMED_OUT` → 복구 경로(Windows skip) |
| T126 | 서로 다른 run 2개 교차 | 독립 상태, 하나의 체인 |
| T127 | 2워치독 + 워커 | 중복 전이 0 |
| T128 | 200 이벤트 검증 | 1초 이내 |

### 16.13 CLI·종료 코드·JSON (`test_cli.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T129 | `step` 8가지 결과 | 0·2·10·11·12·13·14·16 |
| T130 | `start` | 0(새/재개)·10 |
| T131 | `complete`·`fail`·`heartbeat` | 0·10·13 |
| T132 | `intent` | 0·10·13·14 |
| T133 | `approve`·`deny` | 0·12·15·17 |
| T134 | `--json` 오류 | stdout JSON 1개, exit 1, stderr 진단 |
| T135 | 14개 JSON 스키마 | 필수 키 전부 |
| T136 | `--token-out` | 0600, JSON 토큰 일치 |
| T137 | `--key-input` 파일·stdin | sha256 키, `--key` 동시 `E109` |
| T138 | `inspect` 목록·`--uncertain`·`--held` | 표·필터 정확 |
| T139 | `inspect --verify` / 실패 | 0 / 4 |
| T140 | `doctor` 정상/변조/`--fix` | 0 / 4 / 0 |
| T141 | `selftest` | 30/30, 실패 주입 8, 모르는 시나리오 1 |
| T142 | `--version`·`--help`·미지 명령 | 0·0·1 |
| T143 | `--unattended` 부작용 단계 | 11, 효과 0, 승인 요청 생성 |

### 16.14 정적·이식성 (`test_static.py`, `test_portability.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T144 | `run_journal/` 소스 스캔 | `assert ` 0, `os.kill` **0**(H-01) |
| T145 | import 스캔 | stdlib 밖 0, `fcntl`·`msvcrt`·`signal` 0 |
| T146 | 3.10 API | `tomllib`·`datetime.UTC`·`Self`·`except*`·`RETURNING` 0 |
| T147 | 시계 호출 위치 | `time.time`/`monotonic`이 `clock.py` 밖 0 |
| T148 | `PYTHONHASHSEED` 0/1/2 | 같은 해시 벡터 |
| T149 | 한글·공백·긴 경로 | 동작(`pathlib`) |
| T150 | cp949 콘솔 | 크래시 없이 `?` 대체 |
| T151 | Windows 런처·경로 | `.cmd`로 실행, 공백 경로(플랫폼 분기 커버) |

### 16.15 끝-끝·혼돈 (`test_e2e.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T152 | **발신 성공 후 `complete` 전 사망** → 재개 | `UNCERTAIN`(14) → `--effect applied` → **발신 1회**(E2E-02) |
| T153 | **완료 선기록 후 발신 전 사망**(금지 순서) | 그 순서를 코드가 거부(`intent` 없이 applied 불가) — 0회·성공 재현 금지(E2E-03) |
| T154 | `intent` 후 발신 전 사망 | `UNCERTAIN`, 재실행 0, `--effect none`으로 재실행 |
| T155 | 밤샘 승인 | 만료 → `DEAD_LETTER`, 늦은 승인 12, 두 이벤트 |
| T156 | 재시작 복구 | 격리 → `inspect` 안내 → `recover` |
| T157 | run 상태 표(12조합, 옛 세대 포함) | §6.4 일치 |
| T158 | 혼돈 3,000 op(2연결) + 같은 시드 | 불변식 I1~I11, 재실행 결정성 |

### 16.16 v3 감사 반영 (`test_audit_v3.py`) — M-1~M-5·N-1·N-2·N-4·N-5

| ID | 시나리오 | 기대 |
|---|---|---|
| T159 | **`pure=0` + `intent` 없음**으로 클레임 → 리스 만료 → `step` | `TIMED_OUT`, `may_have_run=1`, 파생 `UNCERTAIN`, **14**, 새 세대 0건(M-1) |
| T160 | `step --no-intent`(`pure=0`) + 만료 → `step` | `effect=NONE`, 새 세대 클레임 **0**(M-1의 유일한 예외) |
| T161 | `fail --retryable --effect applied` / `PENDING`+`intent=CONFIRMED` / `PENDING`+`intent=INTENT` `step` | `E109`(상태 불변) / `DEAD_LETTER`+14 / **변경 없이 14**(R-1) |
| T162 | `approval_digest` 있는 승인: `--digest` 생략 / 옛 digest | `E305`·17, 상태 불변 / 17(M-3) |
| T163 | `integrity_check`·`foreign_key_check` 실패 코드 | `E410`·`E411`, **exit 4**(M-4) |
| T164 | `PARTIAL` run의 단계 `recover --requeue` → `start` | run `ACTIVE`, `run_state_repaired`, `start` **0(resumed)**(M-5) |
| T165 | `recover --effect none` | `max_attempts` 상향, 새 세대가 `attempts_exhausted`로 죽지 않음(N-1) |
| T166 | 앵커 단조성·하트비트 | 뒤진 seq로 앵커를 덮지 않음, 하트비트 커밋은 앵커 파일을 쓰지 않음(N-2) |
| T167 | 승인 뒤 `step`(T74b) | **0**, `RUNNING`(승인이 실행을 막지 않는다)(N-4) |
| T168 | 같은 `idempotency_key`를 다른 `step_id`에서 `intent` | `E313`, exit 1, 상태 불변(N-5) |

---

## 17. selftest·doctor

### 17.1 `selftest` 시나리오 30

| ID | 이름 |
|---|---|
| S01 | happy path 3단계(부작용 포함) |
| S02 | 완료 세대 건너뛰기(10) |
| S03 | 키 불일치(16) |
| S04 | 리스 보유(13) |
| S05 | 리스 만료 → `TIMED_OUT` |
| S06 | 하트비트 연장·만료 후 거부 |
| S07 | 워치독 먼저 → 완료 13 |
| S08 | 완료 먼저 → 워치독 0행 |
| S09 | `intent` → `complete` 확정 |
| S10 | `intent` 없이 `--effect applied` 거부(E311) |
| S11 | `intent` 후 사망 → `UNCERTAIN`(14) |
| S12 | `--effect applied` 복구(재실행 0) |
| S13 | `--effect none` 복구 → 새 세대 재실행 |
| S14 | 승인 → 클레임 |
| S15 | 거부 → `CANCELED`(12) |
| S16 | 승인 만료 → `DEAD_LETTER` |
| S17 | 늦은 승인 12 + 이벤트 |
| S18 | 중복 승인 15 |
| S19 | digest 불일치 17 |
| S20 | 재시도 세대(gen2) |
| S21 | 데드레터 재큐 |
| S22 | 옛 세대 완료 차단(WD-05) |
| S23 | 워치독 2개 세대 증가 1회 |
| S24 | 계획 누락 → `INCOMPLETE` |
| S25 | 체인 변조 탐지 |
| S26 | 꼬리 절단 앵커 탐지 |
| S27 | 스냅샷 롤백 앵커 탐지 |
| S28 | run 상태 표 |
| S29 | 시계 뒤로/앞으로(`W001`, 스윕 유예) |
| S30 | 100 op 불변식 I1~I11 |

### 17.2 `doctor` 점검 20

| ID | 점검 | 문제 시 |
|---|---|---|
| D01 | `user_version` | E204 |
| D02 | `integrity_check` | `E410`(exit 4) |
| D03 | `foreign_key_check` | `E411`(exit 4) |
| D04 | `journal_mode=wal` | 경고 |
| D05 | 체인(길이·머리·해시) | E401·E402 |
| D06 | 앵커 대조(절단·재작성·지연) | E405·E406·W016 |
| D07 | 앵커 존재/쓰기 가능 | W015·W014 |
| D08 | 세대 불변식(I3·I4) | E404 |
| D09 | 승인 불변식(I5·I10) | E404 |
| D10 | `intents` ↔ `steps` 일치(I8) | E404 |
| D11 | `last_event_hash/seq` | E404 |
| D12 | 만료 리스 건수 | 정보 |
| D13 | 만료됐지만 미스윕 승인 | W009 |
| D14 | 종료 세대인데 열린 run | `--fix`(S23) |
| D15 | `INCOMPLETE` run | W006 |
| D16 | `UNCERTAIN`/`may_have_run` 세대 | 목록 + 명령 안내 |
| D17 | `DEAD_LETTER` 세대 | 목록 + 사유 |
| D18 | 시계 점프 | W001 |
| D19 | DB·WAL 크기 | >100MB 경고 |
| D20 | 단계 없는 run / 오래된 `RUNNING`(`hard_deadline` 없음) | 경고 |

- `doctor`는 **읽기 전용**. `--fix`는 D14만 고치고 `doctor_fix` 이벤트를 남긴다.

### 17.3 체크리스트 ID ↔ 테스트 매핑 (J-01)

| 체크리스트 | 닫는 절 | 테스트 |
|---|---|---|
| A-01 전이표·기대 상태 조건 | §6.2, §6.3 | T35, T48, T88, T89 |
| A-02 단말 불변 | §6.2 규칙, §5.1 | T40, T48, T103 |
| A-03 세대·현재 세대 판정 | §5.1 뷰, §13.4 | T24, T42, T44 |
| A-04 run 완료는 현재 세대만 | §6.4 | T44, T157 |
| A-05 PK·키 유일 | §5.1(PK·intents PK) | T49, T51, T58 |
| A-06 재시도 초기화 | §5.4 | T47 |
| A-07 run 상태·보류 | §6.4 | T96, T157 |
| A-08 error/result_ref/비밀값 | §5.1, §14.9 | T135 |
| A-09 버전·손상 | §5.6 | T15, T115 |
| A-10 이름·코드 정본 | §14.2, §15 | T129~T133 |
| B-01 원자적 claim | §6.2 S3, §7.6 | T35, T121 |
| B-02 `RUNNING` 재실행 금지 | §9.2, §9.3 | T152, T154 |
| B-03 결정론 키 | §14.5 | T137 |
| B-04 2단 확정 | §9.1, §5.2 | T49~T55, T152 |
| B-05 완료 먼저 금지 | §9.1, §14.9 | T54, T153 |
| B-06 부작용 재시도 표 | §9.1, §20 | T65, T70, T143 |
| B-07 승인 대기·리스 | §6.1, §8.1 | T71, T86 |
| B-08 재개 순서 | §9.3 | T101~T106 |
| B-09 FAILED/TIMED_OUT 정책 | §6.3, §9.3 | T38, T67 |
| B-10 입력 해시 변경 | §6.3 | T38, T129 |
| B-11 dry-run | §14.12 | T109 |
| C-01 SQL 시점 재확인 | §8.2 | T76 |
| C-02 상태 조건 | §8.2 | T83, T84 |
| C-03 세대 조건 | §8.2 | T77 |
| C-04 1회용 승인 | §8.2 | T75 |
| C-05 TTL 정책·자동 승인 없음 | §8.3 | T82 |
| C-06 늦은 승인 감사 | §8.3 | T83, T155 |
| C-07 승인 대기 상한 | §8.1, §14.5 | T71, T73 |
| C-08 actor·시각·사유 | §8.2 | T74, T80 |
| C-09 TTL 검증·clamp | §12.2 | T12, T71 |
| C-10 승인 문장 | §14.8 | T71 |
| D-01 모든 전이 조건부 | §6.2, §7.6 | T88, T89 |
| D-02 워커 세대 조건 | §6.2 S14/S15 | T40, T41 |
| D-03 워치독 세대 조건 | §7.6 | T91 |
| D-04 스윕 재확인 | §7.6 | T90 |
| D-05 스턱은 wall clock | §7.6, §12 | T09, T93 |
| D-06 하트비트 관계식 | §7.3 | T64 |
| D-07 may_have_run | §5.1, §9.1 | T57, T87 |
| D-08 스윕 상한 | §7.6 | T100 |
| D-09 dead man's switch 구분 | §0.4 | 문서 |
| D-10 DB 잠김 시 건너뜀 | §7.6 | T99 |
| D-11 recover/watchdog 분리 | §7.6, §9.4 | T110 |
| D-12 스윕 출력 | §14.11 | T100 |
| E-01 IMMEDIATE | §4.3 | T17, T22 |
| E-02 busy 상한 | §4.2 | T18 |
| E-03 lock≠실패 | §4.3 TX-3 | T18, T124 |
| E-04 단일 SQL/한 tx | §4.3, §7.6 | T22, T123 |
| E-05 스레드별 연결 | §4.2 | T25 |
| E-06 내구성 등급 | §4.4 | 문서·T22 |
| E-07 WAL·checkpoint | §4.5 | T13 |
| E-08 경로·네트워크 경고 | §4.1 | T149 |
| E-09 초기화 경쟁 | §4.3 TX-7 | T14 |
| E-10 파일 DB 경쟁 테스트 | §16 | T121~T127 |
| E-11 tx 안 WAL 금지 | §4.2 | T20 |
| E-12 RETURNING 미사용 | §4.2, §16.14 | T146 |
| E-13 락 파일 없음 | §4.3 | T17 |
| F-01 앵커 | §10.3 | T112, T113, T116 |
| F-02 seq·공백 | §10.4 | T06, T114 |
| F-03 레코드 형식(SQLite 행) | §10.4 | T21 |
| F-04 정규 직렬화 | §10.1 | T01~T04 |
| F-05 sha256·prev | §10.2 | T03, T05 |
| F-06 보존·로테이션 | §5.5, D18 | 문서 |
| F-07 검증 코드 | §10.3, §15.4 | T139, T140 |
| F-08 한 저장소·원자성 | §4.4, §10 | T16, T21 |
| F-09 검증 비용 | §10.6 | T120 |
| F-10 탐지 범위 문서화 | §10.5 | 문서 |
| G-01 wall만 영속 | §12.2 | T09, T147 |
| G-02 monotonic 구간 | §12.2 | T97 |
| G-03 SQL now 금지 | §12.2 TX-8 | T17 |
| G-04 epoch float 하나 | §12.2 | T08 |
| G-05 clamp·점프 | §12.3 | T10~T12 |
| G-06 조건 재확인 | §14.5 `--wait` | T73 |
| G-07 두 시간원 주입 | §12.1 | T09 |
| G-08 TTL 검증 | §15.1 | T12 |
| H-01 os.kill 금지 | §7.1, D19 | T144 |
| H-02 assert 0 | §16 | T144 |
| H-03 stdlib only | §16.14 | T145 |
| H-04 잠금은 SQLite만 | §4.3 | T17, T145 |
| H-05 시그널 금지 | §16.14 | T145 |
| H-06 원자 교체 | §4.1 | T26, T136 |
| H-07 UTF-8·cp949 | §14.1 | T150 |
| H-08 3.10 API | §16.14 | T146 |
| H-09 경로 | §4.1 | T149, T151 |
| H-10 subprocess argv | §9.4 | T107 |
| H-11 sleep 해상도 | §12.2 | T97 |
| H-12 플랫폼 분기 | §16.14 | T151 |
| I-01 CLI/exit 표 | §14.2 | T129~T133 |
| I-02 성공/실패/보류/불가 | §6.4, §14.13 | T138 |
| I-03 inspect 재료 | §14.13 | T138 |
| I-04 JSON stdout | §14.16 | T134 |
| I-05 파괴적 조작 플래그 | §9.4 | T108 |
| I-06 무인 모드 | §9.6 | T143 |
| I-07 selftest 파일 DB | §17.1 | T141 |
| I-08 doctor 점검 | §17.2 | T140 |
| I-09 다음 행동 안내 | §14.5 | T129 |
| I-10 종료 코드 규약 | §14.2 | T129~T133 |
| J-01 매핑 | 이 표 | — |
| **M-1** (pure=0 예약 없음) | §5.2, §6.3, §7.6, §9.1 | T159, T160, T101 |
| **M-2** (PENDING+CONFIRMED) | §6.3, §14.10 | T161, T70 |
| **M-3** (digest 필수) | §8.2 | T162, T78, T79 |
| **M-4** (E410/E411) | §15.2, §15.4 | T163, T140 |
| **M-5** (재개가 run을 연다) | §6.4 S29, §14.4 | T164, T106 |
| **N-1** (재개 상향) | §5.4, S21 | T165 |
| **N-2** (앵커 단조) | §10.3 | T166, T113 |
| **N-4** (승인 후 step) | §6.3 | T167 |
| **N-5** (`E313`) | §15.1 | T168 |
| J-02 파일 DB·프로세스 | §16 | T121~T127 |
| J-03 시계 주입 | §12.1 | T09~T12 |
| J-04 크래시 3종 | §16 | T152~T154 |
| J-05 무결성 4종 | §16.11 | T112~T115 |
| J-06 Windows skip 사유 | §16.14 | T151 |
| J-07 P1~P5 완료 조건 | §18.1 | — |
| J-08 성능 목표 | §18.2 | T120, T158, `scripts/bench.py` |

---

## 18. 마일스톤 P1~P5

| 단계 | 범위 | 산출물 | 테스트 | 예상 LOC |
|---|---|---|---|---|
| **P1** 코어(세대·단일 프로세스) | `errors`·`clock`·`canonical`·`hashchain`·`models`·`store`(DDL·IMMEDIATE·뷰)·`journal`(`init`/`start`/`claim`/`complete`/`fail`) | 패키지 8모듈, 테스트 6파일 | T01~T10, T13~T48, T65~T69 | 1,200 |
| **P2** 의도·리스·펜싱 | `intent`·`heartbeat`·`sweep.py`(만료·run 재계산)·세대 CAS·`may_have_run` | `sweep.py` | T49~T64, T70~T100, T121~T123 | 900 |
| **P3** 승인 상한 | `await-approval`·`approve`·`deny`·SQL 3문장·digest·`on_expire`·늦은 승인 | `journal.py` 확장 | T71~T86, T155 | 700 |
| **P4** 복구·운영·앵커 | `recover`·`resolve_effect`·`requeue`·앵커·`inspect`·`doctor`·`render`·CLI 15명령·JSON·종료 코드 | `cli.py`, `doctor.py`, `render.py`, `anchor.py` | T101~T120, T129~T143, T152~T156 | 1,200 |
| **P5** 경화 | 다중 프로세스·혼돈·정적 검사·`selftest`·Windows CI·README·ARCHITECTURE·RUNBOOK·성능 측정 | 문서·CI·테스트 3파일 | T124~T128, T144~T151, T157~T158 | 900 |

**합계 약 4,900 LOC**(구현 2,100 + 테스트 2,800), 파일 30개 안팎.

### 18.1 단계별 완료 조건

| 단계 | 완료 조건 |
|---|---|
| P1 | 세대 행·현재 세대 뷰·단말 불변, 상태+이벤트 원자성, 체인 검증, 크래시 롤백(SQ-16) |
| P2 | **파일 DB + 8프로세스** 만료 리스 인수 → **1/8**, 워치독/완료 경쟁 상태 1개, `intent` 2단 확정 |
| P3 | 승인 3경로(승인·거절·만료)와 늦은 승인 거절, SQL 재확인으로 0/200 수락 |
| P4 | 15명령 종료 코드 표 전부 재현, **크래시 3종에서 발신 1회**, `inspect`만으로 "어디서 멈췄나" 설명, 앵커가 절단·롤백 탐지 |
| P5 | Windows CI 포함 전체 통과, `selftest` 30/30, 혼돈 I1~I11, `doctor` 정상, 성능 목표 |

### 18.2 성능 목표

| 항목 | 목표 | 근거 |
|---|---|---|
| 명령 1회(전이 1건) | 15ms 이하(작업 FS) | CO-02 9.11ms + 이벤트/앵커 |
| 하트비트 1회 | 12ms 이하 | fsync 4.36ms × 2(DB+앵커) |
| 스윕 1회(1,000 후보) | 2초 이하 | 후보당 1 tx |
| 1,000단계 클레임+완료 | 60초 이하(작업 FS) | 9~10ms × 2,000, P5 `scripts/bench.py` |
| 10,000 이벤트 검증 | 2초 이하 | SHA-256 1회/건, 스트리밍 |

---

## 19. 수용 기준 (v1 완료)

| # | 기준 | 검증 |
|---|---|---|
| A1 | 외부 의존성 0, `assert` 0, `os.kill` 0, Python 3.10/3.12, Windows/Linux | T144~T147, T151, CI |
| A2 | **발신 후 완료 전 사망 → 발신 1회** | T152 |
| A3 | 완료 먼저 기록하는 순서가 **불가능**(intent 없는 applied 거부) | T54, T153 |
| A4 | 옛 세대 완료가 새 세대를 닫지 못한다 | T40, T41 |
| A5 | 워치독 `TIMED_OUT` 뒤 워커 `COMPLETED` 덮어쓰기 불가 | T89, T92 |
| A6 | 만료 뒤 늦은 승인 거절 + 기록 | T76, T83 |
| A7 | 중복 승인 1회만 유효 | T75, T84 |
| A8 | 재시작 후 `COMPLETED` 세대는 건너뛴다 | T44, T152 |
| A9 | 계획 누락 run은 `COMPLETED`가 아니다 | T157 |
| A10 | 체인 중간 변조·삭제 + 앵커로 꼬리 절단·롤백 탐지 | T112~T115 |
| A11 | `SQLITE_BUSY`에서 상태 미확정 + 변경 없음 | T18, T124 |
| A12 | 8프로세스 인수 1승, 카운터 손실 0, 체인 분기 0 | T121~T124 |
| A13 | 시계 점프·재부팅이 중복 효과를 만들지 않는다 | T09~T11 |
| A14 | 모든 명령의 종료 코드가 표와 일치 | T129~T133 |
| A15 | `inspect`만 보고 "어디까지 했고 왜 멈췄나"를 말할 수 있다 | T138, T156 |
| A16 | 무인 모드에서 부작용이 실행되지 않는다 | T143 |
| A17 | 보증 못 하는 것(§2.3)이 README·`--help`·`inspect`에 드러난다 | 문서 리뷰 |

---

## 20. 위험과 대응

| 위험 | 가능성 | 영향 | 대응 |
|---|---|---|---|
| 원장이 exactly-once로 오해됨 | 높음 | 이중 발송 | §2.3 N1을 README 첫 문단·`intent --help`·`inspect`에 반복 |
| 외부 API가 멱등 키를 무시 | 중간 | 이중 발송 | `UNCERTAIN`은 사람 확인, `--ref` 대조 |
| `--effect none` 오판 | 중간 | 이중 발송 | `--reason` 필수, `actor`·`at`, `may_have_run` 표시 |
| 워커가 하트비트를 안 보냄 | 높음 | 정상 작업 `TIMED_OUT` | `ttl > 2×interval`, `--max-step`, RUNBOOK 패턴 |
| `UNCERTAIN`/`DEAD_LETTER` 누적 | 중간 | 아무도 안 봄 | `inspect --held`, `doctor` 목록, held 수 요약 |
| `synchronous=FULL` 지연 | 낮음 | 처리량 | 9~10ms/건(CO-02). `--synchronous normal` 탈출구 |
| 시계 점프 | 중간 | 늦은/이른 만료 | 안전은 세대·의도, `W001`, 스윕 1회 유예 |
| 앵커 파일까지 변조 | 낮음 | 절단 은폐 | `inspect --head` 외부 보관 |
| 앵커 쓰기 실패 | 낮음 | 탐지 공백 | `W014`, 다음 쓰기가 갱신 |
| 계획을 크게 잡아 `INCOMPLETE` 남발 | 중간 | 경고 피로 | 계획은 실제 단계만 |
| 승인자 부재 | 높음 | `DEAD_LETTER` | `on_expire=deny`, 승인 작업 분리 |
| DB 파일 권한 | 낮음 | 정보 노출 | 0600·0700 |
| SQLite 네트워크 FS | 낮음 | 잠금 깨짐 | 미지원, `W012` |

---

## 21. 범위 밖 (v1)

| 항목 | 이유 |
|---|---|
| 외부 API 멱등 키 발급·조회 구현 | 서비스마다 다르다. `intent`/`recover --check`로 연결점만 제공(N1) |
| 다중 호스트 공유 | SQLite 제약(N4) |
| 승인자 인증·RBAC | `--by`는 주장(N3) |
| 단계 의존성(DAG)·병렬 실행 | 순서는 스크립트가 정한다 |
| 재시도 백오프·스케줄링 | `circuit-guard`·cron의 일 |
| 이벤트 보관·아카이빙 | 체인 무결성(D18) |
| GUI/TUI | CLI·JSON으로 충분 |
| 자동 스키마 마이그레이션 | v1은 생성만 |
| 효과 본문 암호화 | 파일 권한으로 대체, 참조만 저장 |

---

## 22. 운영 절차 (RUNBOOK 초안)

### 22.1 스크립트에 붙이는 최소 형태

```bash
#!/usr/bin/env bash
set -u
DB=${RUN_JOURNAL_DB:-$HOME/.local/state/run-journal/journal.db}
R="daily-digest-$(date +%Y%m%d)"
J="run-journal --db $DB"

$J start --run "$R" --steps fetch,summarize,send_mail >/dev/null

run_step() {           # $1=step  $2=key-input
  $J step --run "$R" --step "$1" --key-input "$2" --token-out /tmp/rj.token
  case $? in
    0)  return 0 ;;
    10) echo "skip $1 (already done)"; return 3 ;;   # 3 = 스크립트 내부 '건너뜀'
    11) echo "waiting approval for $1"; exit 11 ;;
    14) echo "needs resolution for $1"; exit 14 ;;
    *)  exit $? ;;
  esac
}

# 읽기 단계(pure)
run_step fetch inputs/fetch.json \
  && $J complete --run "$R" --step fetch --token "$(cat /tmp/rj.token)" --result '{"items":12}'

# 부작용 단계: 예약 → 호출 → 확정
if run_step send_mail inputs/mail.json; then
  $J intent --run "$R" --step send_mail --token "$(cat /tmp/rj.token)" \
            --external-key "daily-$(date +%Y%m%d)-mail"
  ./send_mail.sh --idempotency-key "daily-$(date +%Y%m%d)-mail" --ref-out /tmp/msgid
  $J complete --run "$R" --step send_mail --token "$(cat /tmp/rj.token)" \
              --effect applied --ref "$(cat /tmp/msgid)"
fi
```

- 무인 실행이면 `--unattended`를 붙인다. 부작용 단계는 11로 끝나고 승인 큐에 쌓인다.

### 22.2 "멈췄을 때" 보는 순서

1. `run-journal inspect <run>` — 상태·세대·effect·held.
2. `W007`/`W009`/`W006`/`W016` — 스턱·미스윕 승인·계획 누락·앵커 지연.
3. `EFFECT=UNCERTAIN` / `MAY-HAVE-RUN` — **외부 시스템에서 실제 효과를 확인**.
4. `recover --effect applied|none` — 판정을 기록.
5. `DEAD_LETTER` — `recover --requeue`(새 세대) 또는 포기.
6. `doctor` — 체인·앵커·불변식·크기.

### 22.3 cron

```cron
*/1 * * * *  run-journal watchdog --once --db "$DB" >>"$LOG" 2>&1
30 6 * * *   run-journal recover --policy quarantine --db "$DB" >>"$LOG" 2>&1
```

- 워치독은 **전이만** 한다. 발송·결제는 하지 않는다.
- `recover` 기본은 격리다. 아무것도 자동 실행하지 않는다.

---

## 23. 검증 쟁점 (감사·사용자 확인 요청)

| # | 쟁점 | 제안 | 이유 |
|---|---|---|---|
| Q1 | 승인 만료 기본 | **`DEAD_LETTER`(에스컬레이션)** | 무인 진행보다 안전. `--on-expire deny`로 취소 |
| Q2 | 고아 효과 단계 기본 | **자동 재실행 금지(`UNCERTAIN`, 14)** | E2E-01의 재현을 막는 핵심 |
| Q3 | `TIMED_OUT`+효과 안전+시도 여유의 자동 재큐 | **허용**(새 세대) | 순수 단계까지 사람이 개입하면 자동화가 멈춘다 |
| Q4 | `intent` 명령 추가(15번째) | **추가** | brief의 14개로는 B-04(2단 확정)를 닫을 수 없다 |
| Q5 | `complete --effect applied`에 `intent` 강제 | **강제**(예외 `--no-intent`+`W017`) | E2E-03(0회·성공) 차단 |
| Q6 | REAL 초 타임스탬프 | **채택** | G-01·A-08. µs 정수와 성능 차이 없음 |
| Q7 | 앵커를 별도 파일로 | **채택** | CH-07(같은 파일은 함께 사라짐) |
| Q8 | run 상태 `PAUSED_FOR_APPROVAL` 추가 | **채택** | A-07 "보류 N건이 run 상태에 어떻게 반영되나" |
| Q9 | 시계 앞점프 시 스윕 1회 유예 | **채택** | G-05 "살아 있는 워커의 리스를 죽이지 않도록" |
| Q10 | 종료 코드 17개 | **유지** | 스크립트 분기의 전부(I-01) |

### 23.1 v3.1에서 닫은 것 (Verifier 재심사 R-1)

| 항목 | v3.1의 답 | 닫는 곳 |
|---|---|---|
| R-1 (1) `PENDING` 가드가 `CONFIRMED`만 막아 `INTENT`가 재클레임됨 | 가드와 클레임 SQL을 **`intent IN ('INTENT','CONFIRMED')`** 로 확장. `CONFIRMED`→`DEAD_LETTER`, `INTENT`→변경 없이 14 | §6.2 S5b, §6.3, §6.6 |
| R-1 (2) `--retryable`이 `INTENT`를 남기고 새 세대를 만듬 | “**`INTENT`가 남아 있으면 새 세대를 만들지 않는다**”를 §14.10에 명시, T161에 케이스 추가 | §14.10, §16.16 |
| 경미 | `W020`(스윕 잠김) / `W021`(`--ref` 없음) / `W022`(`fail` 중복) 분리, `E313` 중복 표기 제거 | §15.3·§15.5 |

### 23.1 v3에서 답한 것 (`AUDIT-REPORT.md` 반영)

| 항목 | v3의 답 | 닫는 곳 |
|---|---|---|
| M-1 `pure=0`+예약 없음 | "모름"으로 판정(`UNCERTAIN`, 14). 예외는 `pure=1`·`intent_free=1`·`VOID` | §5.2, §6.3, §7.6, §9.1 |
| M-2 `fail --retryable --effect applied` | 조합 금지(`E109`) + `PENDING`+`CONFIRMED` → 14 | §6.3 S5b, §14.10 |
| M-3 digest 생략 | `approval_digest IS NOT NULL`이면 `--digest` 필수(`E305`) | §8.2 |
| M-4 `E203` | `E410`·`E411`(exit 4)로 이동, `E2xx`에서 삭제 | §15.2·§15.4 |
| M-5 requeue 후 run | 재개가 run을 `ACTIVE`로 열고 `run_state_repaired`, `start`는 0 | §6.4, §14.4 |
| N-1 | S21도 `max_attempts`·`--max-attempts` 적용 | §5.4, S21 |
| N-2 | 앵커는 **seq가 앞설 때만**, 하트비트는 앵커 미갱신 | §10.3 |
| N-3 | `run_state_repaired`를 M-5에서 사용 | §6.4 |
| N-4 | T167(승인 후 `step` → 0) | §16.16 |
| N-5 | `E313`(다른 단계가 쓰는 키) | §15.1 |
| **N-6** | `pure=0` `--ref` 없으면 `W021` | §14.9 |
| N-7 | `E311`을 `E3xx` 표(exit 1)로 이동 | §15.3 |
| N-8 | `W002`·`W010`~`W012` 예약 표기 | §15.5 |
| N-9 | lock 상한 문서화 + `--busy-ms` | §14.1 |
| N-10 | `--effect none` `--reason` 필수, `human-void` 표시 | §9.4, §14.13 |
| N-11 | S28 `from` 표기 통일 | §6.2 |
| §6 권고6 | `store.cas_step`이 **lease·intent 조건까지 인자로** 받는다 | §13.3 |
| §6 권고7 | N-1·N-4를 같은 커밋에서 | P4 |

**감사에서 특히 봐 주었으면 하는 곳**

1. §5.1 세대 행 + `MAX(generation)` 뷰가 SQ-17·WD-05를 정말 닫는지(옛 세대가 새 세대에 닿을 경로가 하나도 없는지).
2. §6.2 S14/S20: `TIMED_OUT→COMPLETED`가 **사람의 `--effect applied`**로만 일어나고, 워커 경로에는 없는지.
3. §8.2 SQL 3문장의 조건이 `deadline`·`state`·`generation`을 모두 포함하는지.
4. §7.6 스윕 SQL이 후보 SELECT와 쓰기 사이의 하트비트를 배제하는지.
5. §9.1 `intent`→`complete` 순서가 강제되는지(`E311`), `UNCERTAIN`이 자동 재실행을 막는지.
6. §10.3 앵커가 **DB 밖**에 있고, `E405`/`E406` 구분이 CH-03·CH-08을 잡는지.
7. §12가 "시계 오차 → 중복 효과 없음"을 세대·의도에 근거해 말하는지.
8. §17.3 매핑에 대응 없는 체크리스트 ID가 없는지.

---

## 24. 참고

| 표기 | 문서 |
|---|---|
| [TA] | `repos/tech-archive/00-threads-automation-inbox/2026-12-05-unattended-run-journal.md` (`5-#5`) |
| [AUDIT] | `handoffs/🔎-검증-5-run-journal-감사/AUDIT-CHECKLIST.md` v1 (87건 실측) |
| [MEASURED] | `handoffs/🔎-검증-5-run-journal-감사/fixtures/measured.json` |
| [CHG] | Claude Code CHANGELOG 2.1.305 / 2.1.336 — https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md |
| [SQ] | `repos/tech-archive/00-threads-automation-inbox/2026-12-04-sqlite-durable-workflow-state.md` |
| [DM] | `repos/tech-archive/00-threads-automation-inbox/2026-12-03-silent-queue-deadmans-switch.md` |
| [CB] | `repos/tech-archive/00-threads-automation-inbox/2026-12-05-circuit-breaker-bulkhead.md` |
| [IDX] | `repos/tech-archive/00-threads-automation-inbox/2026-12-05-threads-automation-overview.md` |
| [SQLITE] | https://www.sqlite.org/wal.html · https://www.sqlite.org/lang_transaction.html · https://www.sqlite.org/pragma.html |
| [PY] | https://docs.python.org/3/library/time.html · https://docs.python.org/3/library/os.html#os.kill (Windows 절) |

**원문**: `@tripleh.ai` · 2026-10-20 · https://www.threads.com/@tripleh.ai/post/DevNTfVH_mt
**선정 근거**: `downloads/rank_2.md` 1위(무인 운영 안정성 95/100)
**사용자 지시**: 2026-12-05 TOP 5 중 5번 — run journal·워치독·승인 대기 상한·상태 영속화·재시작 복구

---

## 25. 변경 이력

| 버전 | 날짜 | 내용 |
|---|---|---|
| v1 | 2026-12-05 | 최초 계약: 단일 행 + `generation` 컬럼, `effect` 3값, 승인 TTL, 해시 체인, CLI 14, 테스트 130 |
| **v2** | 2026-12-05 | **`AUDIT-CHECKLIST.md`(87건 실측) 선제 반영 — 치명 8개 전부 닫음**: ① 세대 행 + `MAX(generation)` 뷰(Wd-05·SQ-17) ② `intents` 테이블·`INTENT`→`CONFIRMED` 2단 확정·`UNCERTAIN`(E2E-01/02/03) ③ 승인 SQL 3문장(`deadline`·`state`·`generation`)(AP-01/02/04/06) ④ 워치독 스윕 SQL 재확인(WD-08/09/06) ⑤ 저널 밖 앵커 파일(CH-03/08) ⑥ `BEGIN IMMEDIATE`+busy 5000 명시(SQ-09/10/11) ⑦ REAL 초 wall/mono 분리(CK-03) ⑧ `os.kill` 금지(H-01). 추가: `intent` 명령(15), `--unattended`, `may_have_run`, run `PAUSED_FOR_APPROVAL`, 테스트 158, 체크리스트 매핑(§17.3), selftest 30, doctor 20 |
| **v3** | 2026-12-05 | **`AUDIT-REPORT.md`(치명 0·중대 5·경미 11) 전부 반영**: M-1 `pure=0`+예약 없음 → `UNCERTAIN`(`intent_free` 선언 예외) · M-2 `PENDING`+`CONFIRMED` → 14 + `--retryable`+`--effect applied` → `E109` · M-3 `approval_digest` 있으면 `--digest` 필수(`E305`) · M-4 `E410`·`E411`(exit 4) · M-5 재개가 run을 다시 연다(`run_state_repaired`, `start` 0). 경미: N-1~N-11. 테스트 168, `--no-intent`/`--busy-ms`/`--anchor-every-write` |
| v3(예정) | — | ~~`AUDIT-REPORT.md` 반영~~ → v3에서 완료 |
| **v3.1** | 2026-12-05 | **Verifier 재심사 R-1(2줄)**: `PENDING` 클레임 가드·SQL을 `intent IN ('INTENT','CONFIRMED')`로 확장(CONFIRMED→`DEAD_LETTER`, INTENT→불변 14), `fail --retryable`은 `INTENT`가 남아 있으면 새 세대를 만들지 않는다(+T161 케이스). 경미: `W020`/`W021`/`W022` 분리, `E313` 중복 표기 제거 |
