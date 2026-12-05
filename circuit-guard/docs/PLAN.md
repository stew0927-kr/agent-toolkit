# circuit-guard 구현 계획 (v2 계약)

> **한 줄**: 외부 호출(같은 박스의 프로세스 포함)을 **타임아웃 → 벌크헤드 → 서킷 브레이커 → 재시도(백오프+지터)** 순서로 감싸고, 서킷 상태를 **SQLite에 영속화**해 cron처럼 매번 새 프로세스가 뜨는 구조에서도 "오류 없이 느리기만 한" 다운스트림이 전체를 죽이지 못하게 막는 표준 라이브러리 전용 보호 레이어(`circuit-guard`).
>
> 근거: AWS Builders' Library 「Timeouts, retries, and backoff with jitter」, resilience4j CircuitBreaker 문서, 그리고 이 아카이브의 `2026-12-05-circuit-breaker-bulkhead.md`(`5-#3`). 수치·기본값은 §27의 1차 문서에서 확인한 값만 쓴다.
>
> **문서 선행 원칙**: 이 커밋에는 **계획만** 있다. 구현 코드·테스트 코드는 P1부터 별도 커밋으로 넣는다.

---

## 0. 문서 상태

### 0.1 상태

| 항목 | 값 |
|---|---|
| 단계 | **계약 v2(`AUDIT-REPORT.md` 치명 1·중대 8·경미 13 반영) → 구현 P1~P5** |
| 버전 | **v2** (2026-12-05) |
| 작성 | Builder 에이전트 |
| 심사 | `AUDIT-CHECKLIST.md` v1(83건 실측) → v1.1 → `AUDIT-REPORT.md`(치명 CR-1·중대 MJ-1~8·경미 MN-1~13) → **v2에서 전건 반영**(§26.3) |
| 담는 것 | 아키텍처, 상태 머신 전이표, SQLite DDL, 판정 규칙, 분류표, 타임아웃·데드라인, 재시도·지터·`Retry-After`, 벌크헤드(로컬·프로세스 간), 경쟁 조건 방어표, 시계 정책, 함수 시그니처, CLI·설정·JSON·실패 코드, 테스트 132, P1~P5 |
| v2의 성격 | **새 구조가 아니라 조항 사이 모순의 봉합**이다. 전이표·DDL·시그니처·CLI·테스트 ID는 그대로 두고, 서로 반대되던 문장 9곳을 한쪽으로 확정했다 |
| 담지 않는 것 | 구현 코드, 분산(다중 호스트) 서킷, HTTP 클라이언트 자체, 프록시 데몬, GUI |

### 0.2 확정 결정 (ADR-lite)

| # | 결정 | 이유 |
|---|---|---|
| D1 | 상태를 **SQLite에 영속화**하고, 판정·전이는 **짧은 `BEGIN IMMEDIATE` 트랜잭션 1개** 안에서 끝낸다 | cron은 실행마다 프로세스가 새로 뜬다. 프로세스 로컬 상태는 아무것도 막지 못한다 [TA][R4J-LIMIT] |
| D2 | 상태는 `closed / open / half_open` + 운영용 `forced_open / disabled / metrics_only` **6개** | resilience4j와 같은 어휘를 쓰면 운영자가 문서를 옮겨 읽을 필요가 없다 [R4J] |
| D3 | 여는 조건은 **실패율 OR 느린 호출 비율**, 둘 다 `minimum_calls`를 채운 뒤에만 계산 | "오류 없이 5초씩 걸리는" 사례는 실패율만으로 못 잡는다 [TA][R4J] |
| D4 | `OPEN`은 **호출하지 않고 즉시 실패**를 돌려주고, CLI 종료 코드로 `2(실패)`와 `3(열림=안 부름)`을 **분리**한다 | "실패 0건 vs 보류 N건"을 구분해 보고하는 것이 이 장치의 목적이다 [TA] |
| D5 | `OPEN` 상태에서는 **재시도하지 않는다**. 재시도 루프의 각 시도가 다시 `permit()`을 받는다 | 열린 서킷에 재시도가 몰리는 조합을 구조적으로 불가능하게 만든다 [TA][R4J-LIMIT] |
| D6 | 호출 순서는 **서킷 판정 → 벌크헤드 → 실행**. 벌크헤드에서 거절되면 프로브 권한을 **반납(`abandon`)** 한다 | 열린 서킷은 큐에서 기다리지 않고 즉시 거절해야 한다. 프로브 낭비는 반납으로 해결한다 |
| D7 | half-open 프로브는 **단일 비행(single-flight)** — SQLite CAS + 소유자 lease + `generation` 펜싱 토큰 | 프로세스 8개가 동시에 프로브를 쏘면 죽은 다운스트림에 부하가 8배로 간다 |
| D8 | 지속 시간은 `time.monotonic()`, **영속 만료 시각만 `time.time()`**. 두 값을 섞지 않고 `Clock` 하나로만 접근 | 프로세스를 넘는 monotonic은 존재하지 않고, 벽시계는 점프한다 |
| D9 | 재시도는 **전체 데드라인 예산** 안에서만. 시도 타임아웃·백오프 수면 모두 남은 예산으로 clamp | `타임아웃 × 재시도 + 백오프`가 곱해져 cron 주기를 넘기는 폭발을 막는다 [AWS] |
| D10 | 지터 기본값은 **full jitter**, `Retry-After`는 상한(`retry_after_max`)과 남은 예산 **둘 다**로 자른다 | cron·재시작이 만드는 동시 버스트가 재시도 폭주의 원인이다 [AWS] |
| D11 | 재시도 `max_attempts > 1`은 **멱등 선언(`--idempotent`/`retry.idempotent=true`) 없이는 거부** | "타임아웃 = 미실행"이 아니다. 부작용 호출의 중복 실행은 사용자 돈·데이터에 남는다 [AWS] |
| D12 | 인프로세스 타임아웃은 **soft**(호출자만 해제, 작업은 계속)임을 문서·결과에 명시. 하드 타임아웃은 **CLI 자식 프로세스 킬**로만 보장. **벌크헤드 슬롯은 작업이 실제로 끝날 때 반납** | CPython은 블로킹 스레드를 강제 종료할 수 없다. 타임아웃에 슬롯을 반납하면 상한 2에서 동시 6건이 흐른다(실측 BH-01) |
| D13 | 벌크헤드는 로컬(스레드) 기본 + **SQLite lease 방식 프로세스 간** 선택. lease TTL은 호출 최대 시간보다 길게 **검증** | 슬롯 누수와 과구독을 둘 다 막는다. TTL < 호출 시간이면 격리가 깨진다 |
| D14 | 4xx는 기본 **무시(ignored)** — 단 408·425·429는 실패·재시도 대상. 5xx는 실패·재시도 | 우리 요청 버그(400·401) 하나가 모두의 서킷을 열면 안 된다. 단 429는 우리가 과호출한 신호다 [R4J] |
| D15 | 설정은 **JSON**(`json` 모듈). TOML은 3.10에 없다 | Python 3.10+ stdlib 제약 |
| D16 | `assert` 문 금지, 외부 의존성 0, `sys.stdlib_module_names`로 자체 검사 | 배포 환경·최적화 플래그(`-O`)와 무관하게 같은 판정을 내야 한다 |

### 0.3 감사 대응표

| 지적 | 등급 | 반영 위치 |
|---|---|---|
| **A-01** 소켓 타임아웃 ≠ 총 시간 상한 | 치명 | §10.1 · §10.3 · §10.4 · §10.6 · T102 |
| **B-01/B-02** `HTTPError`·`TimeoutError`·`URLError` 분류 순서 | 치명 | §9.1 · §9.2 · T104·T105 |
| **C-01/C-02/C-03** 원자 프로브 claim + TTL 회수 | 치명 | §7.2 · §7.5 · T48·T52·T40 |
| **E-01/E-03** 슬롯 완료 시 반납 · admission 상한 | 치명 | §12.1 · §12.2 · T107·T108 |
| **D-01/D-03/D-12** IMMEDIATE · busy=판정불가 · rowcount | 치명 | §5.3 · §7.2 · T122·T115 |
| **AUDIT-CHECKLIST** 나머지 (총 83측정) | — | §20.13 매핑표 |

### 0.4 `AUDIT-REPORT.md` 대응표 (v2)

치명·중대·경미 전건의 반영 위치. 각 행의 "고친 문장"은 §26.3에 원문으로 있다.

| 지적 | 등급 | 요지 | 반영 위치 |
|---|---|---|---|
| **NR-1** | 중대(v2 재심) | `UNKNOWN`이 "부르지 않음"과 "불렀지만 결과 미확정"을 섬는다 — 운영자 중단·heartbeat 실패 경로 | §11.5 · §11.6 · §12.3 · §16.2 · §16.5 · T128 확장 · T133 |
| **CR-1** | 치명 | 재시도 중 자기 실패로 회로가 열리면 결과가 "안 부름"(exit 3)으로 뒤집힌다 | §4.3 · §11.6 (attempt>1 거절 시 직전 결과 + `CG-W019`), T65 확장 |
| **MJ-1** | 중대 | `abandon()`과 sweep이 같은 조건 → 벌크헤드 거절이 회로를 열고 `trip_count`를 배증 | §7.2 sweep SQL(`probe_expires_at IS NOT NULL`) · §7.3 S10/S15 · T41 |
| **MJ-2** | 중대 | lease TTL 검증이 `timeout`만 봄 → 재시도 중 lease 만료로 과구독 | §12.3 (`lease_ttl > max_elapsed` 검증 + 자동 heartbeat) · §17.3 `CG-E105` |
| **MJ-3** | 중대 | 시간 윈도 보존이 "행 수"라 윈도가 조용히 짧아진다 | §6.3 · §8.1 (`kind="time"`은 `ts` 기준 프루닝, `max_rows`는 안전장치) |
| **MJ-4** | 중대 | `retry_budget` 보충 규칙이 "시간 기반"과 "호출 기반" 두 절로 갈림 | §6.3 · §11.3 (호출 기반 + 1시간 최소 리필) |
| **MJ-5** | 중대 | `budget_take`의 원자성 미명시 → 다중 프로세스에서 토큰 감소 유실 | §11.3 (단일 `UPDATE ... WHERE`) · §15.5 · T64 다중 프로세스 |
| **MJ-6** | 중대 | 하드 타임아웃의 `grace 2s`가 예산 밖 → `max_elapsed` 초과 | §10.3 · §10.7 (`harvest = grace + 0.1` 예약, grace clamp, P3/A5 재계산) |
| **MJ-7** | 중대 | `invoke(name=None)`의 이름 규칙이 없다 | §15.3 (이름 필수 + 정규화 규칙 확정, `CG-E111`은 CLI 인자에만) |
| **MJ-8** | 중대 | 302가 표에서 `success`와 `failure` 두 행에 걸리고 안내 문구가 엉뚱한 행을 가리킴 | §9.3 (진입점 열 추가, `HTTPError` 3xx = failure 고정) |
| MN-1 | 경미 | §16.5가 §16.4보다 앞 | §16.4·§16.5 순서 교체 |
| MN-2 | 경미 | 파일 레이아웃이 `tests/ unittest 90` | §4.4 → 133 (T01~T130 + T131~T133) |
| MN-3 | 경미 | `--allow-unsafe-retry`·`CG-W012`가 CLI·설정에 없음 | §16.2 옵션표 · §17.1 설정 키 |
| MN-4 | 경미 | "실제 `sleep` 0회" vs `Event.wait` 실시간 | §10.5 · §20 머리말 (러너 대기만 실시간, 여유 10×) |
| MN-5 | 경미 | `trip_count` 증가 전/후 값 불명 | §7.2 · §7.3 (`B(trip_count_new)`) |
| MN-6 | 경미 | `max_total_threads = Σlimit + 4`의 Σ 정의 없음 | §12.2 (설정에 선언된 이름의 합 + 4) |
| MN-7 | 경미 | I1 문구가 `forced_open`을 `open`으로 오해 | §7.6 I1 (`state='open'`이면 `open_until` NOT NULL) |
| MN-8 | 경미 | `limit=0` 허용 여부 미확정 | §17.3 (limit=0 허용 = 부가 호출 금지, `CG-E112`는 `limit+queue<1`) |
| MN-9 | 경미 | 의사코드가 `Classification`에 `with_reason` 호출 | §11.6 (`result_of(r)` 타입 정정) |
| MN-10 | 경미 | 4개 매핑이 그 요구를 검사하지 않음 | §20.5 T33 `rowcount`, T69·T70, 새 T131(F-11) |
| MN-11 | 경미 | `a.submit()` 예외 시 슬롯 반납 경로 없음 | §11.6 `try/except: a.release()` |
| MN-12 | 경미 | 벽시계 점프 처리가 `open_until`만 다룸 | §14.3 (`probe_expires_at`·lease `expires_at` 보정) |
| MN-13 | 경미 | 예산 소진 결과가 `failure(exit 2)`와 `timeout(exit 5)`로 갈림 | §11.6 (항상 `TIMEOUT`+`budget_exhausted`, 직전 오류 보존) |

---

## 1. 문제 정의와 원칙

### 1.1 무엇을 막는가

| 관찰 | 결과 | 출처 |
|---|---|---|
| 외부 API가 오류를 반환하지 않고 연결만 유지한 채 응답하지 않음 | 약 30분 뒤 **무관한 핵심 기능까지** 마비 | 원문 `@tech_pm_kimpm` (2026-07-26) |
| 타임아웃이 없으면 요청이 스레드·커넥션·ephemeral port를 계속 점유 | 자원 고갈 → 전체 장애 | AWS Builders' Library |
| 실패율만 보는 서킷은 "느리기만 한" 다운스트림을 열지 않는다 | 위 사례를 못 잡는다 | resilience4j slow call rate |
| 서킷 상태가 프로세스 로컬이면 cron 재시작마다 리셋 | 아무것도 막지 못한다 | 아카이브 한계 #1 |
| 재시도는 과부하 중인 시스템에 부하를 더한다 | 재시도 폭주가 장애를 증폭 | AWS |

### 1.2 만드는 증거

| 흔한 증거 | circuit-guard의 증거 |
|---|---|
| "이번 실행은 실패했다" | "**부르지 않았다**(exit 3) — 서킷이 열려 있었고 27.4초 뒤 재시도 가능" |
| "API가 느리다" | "최근 20건 중 11건이 `slow_after=5s` 초과 → **느린 호출 비율 55%**로 열림" |
| "타임아웃 걸었다" | "시도 타임아웃 3s × 3회 + 백오프가 **총 11.8s** 안에서 끝났고 예산 30s를 넘지 않았다" |
| "동시성 제한했다" | "벌크헤드 슬롯 2개, 3번째는 0.25s 대기 후 **거절** · 1,000회 후 누수 0" |

### 1.3 원칙

fail-closed · 결정론(시계·난수 주입) · 상태는 프로세스 밖 · 정직한 구멍(§3.3) · 표준 라이브러리만 · `assert` 금지.

---

## 2. 경계 — 이웃 프로젝트와 무엇이 다른가

| 축 | `cron-guard` | `exec-critic` | `circuit-guard` |
|---|---|---|---|
| 질문 | "이 cron이 돌았나/겹쳤나" | "이 수정이 동결 시험을 통과했나" | "**지금 이 외부 호출을 해도 되나**" |
| 대상 | 스케줄·실행 원장 | 테스트 번들·수정 라운드 | 호출 한 건과 그 다운스트림 이름 |
| 장치 | 실행 락·원장 | 동결·격리·판정 | 타임아웃·서킷·벌크헤드·재시도 |
| 시간축 | 실행 1회 | 라운드 여러 번 | 호출 여러 건(윈도우) + 프로세스 여러 개 |
| 산출물 | 실행 기록 | verdict·junit | `CallResult`, `breaker` 행, 종료 코드 |
| 단독 사용 | cron 래퍼 | 에이전트 루프 종료 조건 | 어떤 스크립트든 감싸는 래퍼/라이브러리 |

- `cron-guard`가 "**돌았나**"를 보고, `circuit-guard`는 "**불러도 되나**"를 본다. 둘은 같은 실행에서 같이 쓰인다(`cron-guard run -- circuit-guard run -- ...`).
- `morning-radar`는 이미 타임아웃·재시도가 있다. 이 라이브러리가 더하는 것은 ① 실행 간 유지되는 서킷 ② 느린 호출 비율 ③ 벌크헤드 ④ "안 부름"의 구분이다.
- `control-room`의 외부 호출(Hermes·LMS CDP·agy)은 이름별 서킷으로 감싼다.

> **merge-gate가 변경의 위생을, exec-critic이 판정의 권한을, circuit-guard가 호출의 지속가능성을 본다.**

---

## 3. 보증 범위와 신뢰 경계

### 3.1 TCB (신뢰하는 것)

CPython 3.10+ · `sqlite3`(WAL) · OS 스레드·프로세스 · 파일 시스템 · 로컬 벽시계.

### 3.2 보증하는 것

| 보증 | 방법 |
|---|---|
| 열린 서킷은 호출하지 않는다 | `permit()`이 `allowed=False`를 반환하고 호출 경로가 존재하지 않음 |
| half-open 프로브는 **동시에 1개**(설정 시 N개) | SQLite CAS + lease + `generation` 펜싱 |
| 총 대기 시간이 예산을 넘지 않는다 | `Deadline`이 시도 타임아웃·수면을 모두 clamp |
| 타임아웃된 호출이 동시성 상한을 무너뜨리지 않는다 | 슬롯은 작업 완료 시 반납(`finally` + 멱등 `release()`) |
| 상태가 프로세스 재시작 후에도 같다 | SQLite 영속 + `PRAGMA user_version` |
| 모든 판정이 결정론적이다 | `Clock`·`Random` 주입. 판정에 쓰는 시간은 실수면 0회 — 실시간 대기는 러너의 작업 대기(`Event.wait`)뿐이다(§10.5) |

### 3.3 보증하지 못하는 것 (결과·문서에 항상 기록)

| 한계 | 내용 | 완화 |
|---|---|---|
| **soft timeout** | 인프로세스 타임아웃은 호출자를 풀어줄 뿐, 실행 중인 스레드를 죽이지 못한다 | 하드 타임아웃이 필요하면 `run`(자식 프로세스) 사용. 슬롯은 작업이 **끝날 때까지** 반납하지 않고(§12), `stuck >= limit`이면 신규 호출을 거절 |
| **DNS 해석** | `socket.getaddrinfo`에는 timeout 인자가 없다. 해석이 멈추면 데드라인도 못 지킨다 | 데드라인은 별도 스레드(호출자)에서 강제하고, 해석 지연은 `CG-W013`으로 기록. 완전한 차단은 `run`(프로세스 킬)만 |
| **소켓 타임아웃의 의미** | `urlopen(timeout=N)`은 **연산별**(connect/recv) 상한이지 호출 전체 상한이 아니다. 0.4초마다 1바이트를 흘리면 `timeout=0.5`로도 1.21초에 성공한다(실측 TO-01) | 총 시간은 `Deadline`이 강제하고, 참조 HTTP 어댑터는 매 소켓 연산에 남은 시간을 재적용한다(§10.6) |
| **다중 호스트** | SQLite는 한 호스트 안에서만 일관적이다. 여러 호스트가 같은 서킷을 공유하지 않는다 | 범위 밖(v2 후보: Redis 백엔드) |
| **네트워크 파일시스템** | WAL은 NFS/SMB에서 잠금이 깨질 수 있다 | `doctor` 경고 + 문서. 로컬 디스크만 지원 |
| **부작용 중복** | 재시도는 멱등일 때만 안전하다. 선언은 사용자의 몫 | `max_attempts>1`에 멱등 선언 강제(D11) |
| **프로세스 강제 종료** | 프로브 중 `kill -9`되면 lease가 만료될 때까지 half-open이 잠긴다 | `probe_ttl`(기본 30s) 후 fail-closed로 회수, `doctor --fix` |
| **시계 점프** | NTP 보정·수동 변경은 벽시계 만료를 흔든다 | 뒤로 점프 시 서킷을 **더 오래** 열고 경고, 앞으로 점프는 `max_open_duration`으로 상한 |
| **C 확장 블로킹** | `socket` 타임아웃을 무시하는 C 호출은 못 끊는다 | `run` 모드(프로세스 킬)가 유일한 보장 |
| **429의 의미** | 429는 "지금 과하다"는 신호일 뿐, 이전 시도의 부작용 여부를 알려주지 않는다 | 재시도는 멱등 선언 + `Retry-After` 준수 |

---

## 4. 아키텍처

### 4.1 두 가지 사용 모드

```
(A) CLI 래퍼 — 코드 변경 0, 하드 타임아웃
    circuit-guard run --name rss_feed_a --timeout 10 --max-elapsed 30 --retry 2 --idempotent \
        -- python fetch.py --date 2026-12-05
    └ 자식 프로세스 트리 킬 · 종료 코드로 성공/실패/느림 판정 · exit 0/2/3/4/5

(B) 라이브러리 — 인프로세스, soft 타임아웃
    from circuit_guard import Guard, BreakerPolicy, RetryPolicy
    guard = Guard.open("guard.json")
    res = guard.invoke(fetch_json, url, name="rss_feed_a", timeout=10, retry=RetryPolicy(max_attempts=2, idempotent=True))
    if res.outcome is Outcome.REJECTED_OPEN: ...
```

두 모드는 같은 `Breaker`·`Store`·`Clock`을 쓴다. 차이는 `Runner`뿐이다(`BoundedWorkerPool`(soft) ↔ `ProcessRunner`(hard)).

### 4.2 계층

```
cli.py  run | status | list | trip | reset | disable | enable | doctor | bench | selftest | export | prune | config
├─ guard.py      Guard — invoke()/call()/before_call()/record(), 정책 해석, 통계
├─ breaker.py    Breaker — permit()/record()/abandon(), 전이 판정 (§7)
├─ window.py     WindowSpec · WindowSnapshot — 순수 집계(카운트/시간)
├─ store/
│   ├─ base.py   Store 프로토콜 + BreakerRow/Permit/Sample/Decision
│   ├─ memory.py MemoryStore (RLock, 테스트·bench)
│   └─ sqlite.py SqliteStore (WAL, BEGIN IMMEDIATE, per-thread conn)
├─ retry.py      RetryPolicy · backoff_delay() · parse_retry_after() · RetryBudget
├─ deadline.py   Deadline — remaining(), attempt_timeout(), can_sleep()
├─ bulkhead.py   BoundedWorkerPool(admission+데몬 워커) · LeaseBulkhead(SQLite lease)
├─ runner.py     Task(soft 대기·상태 CAS) · ProcessRunner(hard kill)
├─ http_adapter.py  참조 HTTP GET — 매 소켓 연산에 남은 데드라인 재적용(§10.6)
├─ classify.py   classify_status() · classify_exception() · Classification
├─ clock.py      Clock · RealClock · ManualClock
├─ policy.py     BreakerPolicy/RetryPolicy/BulkheadPolicy/GuardConfig + 검증
├─ doctor.py     무결성·stale·시계·설정 점검
├─ bench.py      오버헤드 측정
├─ selftest.py   내장 결정론 시나리오 40
├─ errors.py     GuardError 계층 + 실패 코드
└─ jsonio.py     정규 JSON 출력(키 정렬·float 포맷)
```

### 4.3 한 번의 호출 흐름 (`Guard.invoke`)

```
invoke(fn, name, policy, retry, deadline)
 │
 ├─ dl = Deadline(max_elapsed, clock)                  # 총 예산(wall-clock 강제)
 ├─ attempt = 0
 ├─ last = None            # 마지막 **실행** 결과(CallResult). attempt>1 거절 시 이 값을 쓴다(CR-1)
 └─ loop:
     ├─ attempt += 1
     ├─ d = breaker.permit(name, deadline=dl)              # §7.2  (BEGIN IMMEDIATE)
     │    ├ d.unknown → UNKNOWN(exit 6) — 판정 불가, 부르지 않음
     │    ├ not allowed and attempt == 1 → REJECTED_OPEN(exit 3), retry_after 기록
     │    └ not allowed and attempt > 1  → **재시도 중단**, `last`(직전 실행 결과)를 그대로 반환.
     │       `reason="stopped_by_open"`, `warnings += ["CG-W019"]`, `retry_after` 기록 (CR-1)
     ├─ t = dl.attempt_timeout(policy.timeout)          # §10 (하드 모드는 harvest 예약, MJ-6)
     │    └ None → TIMEOUT(budget_exhausted) + breaker.abandon(d.permit)
     ├─ a = pool.admit(wait=min(queue_wait, dl.remaining()))
     │    └ None → REJECTED_BULKHEAD(exit 4) + breaker.abandon(d.permit)
     ├─ try: task = a.submit(fn, deadline=dl, attempt_timeout=t)
     │  except BaseException: a.release(); breaker.abandon(d.permit); raise   # MN-11
     ├─ r = task.wait(t)                                # True=완료 / False=타임아웃
     ├─ if not r:
     │    ├ task.claim_timeout() 성공 → breaker.record(TIMEOUT, duration=t, slow=True)
     │    │                              (작업은 계속, 슬롯은 끝날 때 반납)
     │    ├ 실패(이미 완료) → 아래 완료 경로의 결과를 쓴다
     │    └ cls = Classification(TIMEOUT, retryable=True); duration = t
     ├─ else:
     │    duration = task.duration
     │    cls = classify_result(task.raw, duration, policy)  # §9
     │    breaker.record(d.permit, Sample(cls, duration, slow, attempt))   # DB tx (1회)
     ├─ last = result_of(cls, duration, attempt)        # call_result로 승격(MN-9)
     └─ retry? → delay = retry_delay(...)               # §11 (타임아웃도 재시도 대상)
          ├─ not retryable / attempt >= max → return last
          ├─ dl.can_sleep(delay) is None → return TIMEOUT(budget_exhausted), 직전 오류는 `error`/`warnings`에 보존 (MN-13)
          └─ clock.sleep(delay); continue
```

- **각 시도가 `permit()`을 새로 받는다** → 도중에 서킷이 열리면 재시도가 즉시 멈춘다(D5).
- **단, 이미 실행한 시도가 있으면 그 사실을 숨기지 않는다(CR-1).** `attempt > 1`에서 `permit()`이 거절하면 `REJECTED_OPEN`(exit 3, "부르지 않음")이 아니라 **직전 실행의 결과와 exit code(2 또는 5)** 를 반환하고 `reason="stopped_by_open"`, `CG-W019`를 붙인다. exit 3은 **한 번도 실행하지 않은 경우에만** 나간다 — 이 구분이 이 장치의 존재 이유다.
- `record()`는 **정확히 한 번**. `Task`의 상태(`pending → done | timed_out`)를 CAS로 바꾼 쪽만 기록한다. 타임아웃으로 호출자가 떠난 뒤 작업이 끝나도 윈도우에는 다시 넣지 않고 `event_log`에 `late`만 남긴다(H5).
- **슬롯은 작업이 실제로 끝날 때 반납**한다(E-01). 타임아웃 시점에 반납하면 상한 2인 벌크헤드에서 동시 6건이 흐른다(실측 BH-01).
- 타임아웃된 작업이 슬롯을 쥐고 있으므로 **그 호출의 재시도는 새 슬롯을 요구**한다. 슬롯이 없으면 재시도 대신 `REJECTED_BULKHEAD`로 끝난다(상한 유지가 우선).
- 벌크헤드 거절은 **호출 실패가 아니다** → 윈도우에 넣지 않고, 프로브 권한만 반납한다.

### 4.4 파일 레이아웃 (구현 시)

```
circuit-guard/
├─ README.md                 # 5분 사용법·cron 패턴·한계
├─ docs/PLAN.md              # 이 문서
├─ docs/ARCHITECTURE.md      # P5에서 구현 기준으로 갱신
├─ bin/circuit-guard         # POSIX launcher
├─ bin/circuit-guard.cmd     # Windows launcher
├─ circuit_guard/            # 패키지(위 4.2)
├─ tests/                    # unittest 133 (assert 문 없음)
└─ .github/workflows/ci.yml  # ubuntu+windows × 3.10/3.12 (P5)
```
---

## 5. 저장소·상태 구조

### 5.1 DB 경로와 파일

| 항목 | 값 |
|---|---|
| 기본 경로 (Linux) | `$XDG_STATE_HOME/circuit-guard/guard.db` (미설정 시 `~/.local/state/circuit-guard/guard.db`) |
| 기본 경로 (Windows) | `%LOCALAPPDATA%\circuit-guard\guard.db` |
| 덮어쓰기 | `--db PATH`, `CIRCUIT_GUARD_DB`, 설정 `storage.path` (우선순위: 플래그 > 환경변수 > 설정 > 기본) |
| 부속 파일 | `guard.db-wal`, `guard.db-shm` (WAL). 삭제·이동 시 셋을 함께 다룬다 |
| 디렉터리 | 없으면 `mkdir(parents=True, exist_ok=True)`. 실패 시 `CG-E107` |
| 파일 쓰기 | 설정·export·임시 DB는 같은 디렉터리 임시 파일 + `os.replace`(원자 교체). 텍스트는 `encoding="utf-8"` 명시(I-06·I-07) |
| 잠금 | **SQLite 트랜잭션만** 쓴다. `fcntl`/`msvcrt` 파일 잠금 없음(I-03) |
| 네트워크 FS | WAL은 NFS/SMB에서 잠금이 깨질 수 있다 → 지원하지 않음, `doctor` 경고(`CG-W007`) |
| `:memory:` | **지원하지 않는다**(프로세스 간 공유 불가, WAL 무시 — 실측 SQ-04). 테스트용 `MemoryStore`는 별도 클래스 |

### 5.2 연결·PRAGMA

```python
conn = sqlite3.connect(str(path), timeout=busy_timeout_s, isolation_level=None,
                       check_same_thread=False)
conn.execute("PRAGMA journal_mode=WAL")        # 최초 1회(쓰기). 결과가 'wal'인지 확인
conn.execute("PRAGMA synchronous=NORMAL")
conn.execute("PRAGMA busy_timeout=5000")       # 설정값, 아래 D-11 규칙으로 tx마다 축소
conn.execute("PRAGMA foreign_keys=ON")
conn.execute("PRAGMA wal_autocheckpoint=1000")
```

- **스레드당 연결 1개**(`threading.local()` + 생성 락). 연결 객체는 **그 스레드만** 쓴다. `check_same_thread=False`는 연결을 만든 스레드와 쓰는 스레드가 다른 경우(지연 생성·풀 재사용)를 허용하되, 동시 사용은 하지 않는다는 규칙을 코드로 강제한다(I-06·D-06).
- `isolation_level=None` + 명시적 `BEGIN IMMEDIATE`. 암묵 DEFERRED 금지(D-01).
- `busy_timeout`은 **커넥션 생성 1곳**에서만 설정(D-02).
- **`busy_timeout`은 호출 데드라인을 넘지 않는다**(D-11): 트랜잭션 시작 시 `effective = min(configured_ms, remaining_ms - 50)`로 낮춘다. 남은 시간이 50ms 미만이면 트랜잭션을 시작하지 않고 `StoreBusy`.
- 종료 시 `PRAGMA wal_checkpoint(TRUNCATE)` 시도(실패는 무시), `conn.close()`(D-07).

### 5.3 트랜잭션 규칙

| 규칙 | 내용 |
|---|---|
| TX-1 | 상태를 읽고→판정→쓰는 모든 경로는 **하나의 `BEGIN IMMEDIATE`** 안에서(D-01·D-04) |
| TX-2 | 트랜잭션 안에서 네트워크·슬립·콜백 실행 금지(짧게 유지). 실행은 트랜잭션 밖 |
| TX-3 | `SQLITE_BUSY`/`database is locked`는 **지터 백오프로 최대 5회** 재시도. 소진 시 `StoreBusy` → **판정 불가(UNKNOWN)** 로 처리하며, **실패로 집계하지 않는다**(D-03). `BEGIN` 승격 교착은 `busy_timeout`이 구제하지 못하므로(실측 SQ-06: 0.0초에 locked) 처음부터 IMMEDIATE로 잡는다. `record()`가 소진되면 결과는 유지하고 `CG-W018` + `event_log(store_error)`를 남긴다(표본 유실을 숨기지 않는다) |
| TX-4 | 예외 시 `ROLLBACK` 보장(`try/except/finally`), 부분 커밋 금지 |
| TX-5 | 스키마 초기화는 `user_version=0`일 때만, `BEGIN IMMEDIATE` 안에서 1회(D-13) |
| TX-6 | `PRAGMA user_version != SCHEMA_VERSION`이면 **거부**(`CG-E202`) 후 `doctor --fix` 안내. 자동 마이그레이션은 v1에 없음 |
| TX-7 | 동시 프로세스의 초기화 경쟁은 `CREATE TABLE IF NOT EXISTS` + `BEGIN IMMEDIATE` + `user_version` 재확인으로 막는다 |
| TX-8 | `now`는 **파이썬에서 계산해 바인딩**한다. `strftime('%s','now')`(문자열·초 절단)나 `julianday('now')`(일 단위 float)를 쓰지 않는다(G-03) |
| TX-9 | 원자적 claim의 성공은 **커밋 전 `cursor.rowcount`**로 확인한다(D-12) |

### 5.4 메모리 저장소

`MemoryStore`는 같은 `Store` 프로토콜을 `RLock` 하나로 구현한다. `transaction()`은 락 획득, 커밋은 no-op. 테스트·`bench --store memory`·`--dry-run`에서 쓴다. **경쟁 테스트는 파일 DB + 별 프로세스**로만 한다(D-05).

---

## 6. 데이터 모델

### 6.1 DDL (schema v1)

```sql
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- meta: schema_version, created_at, last_boot_id, clock_epoch, clock_last_wall

CREATE TABLE IF NOT EXISTS breaker (
  name                 TEXT PRIMARY KEY,
  state                TEXT NOT NULL DEFAULT 'closed'
                       CHECK (state IN ('closed','open','half_open','forced_open','disabled','metrics_only')),
  generation           INTEGER NOT NULL DEFAULT 0,   -- 프로브 펜싱 토큰(단조 증가)
  trip_count           INTEGER NOT NULL DEFAULT 0,   -- 연속 OPEN 횟수(백오프 지수)
  opened_at            REAL,                         -- 마지막 OPEN 진입 벽시계
  open_until           REAL,                         -- 이 시각 이후 프로브 허용(벽시계)
  probe_owner          TEXT,                         -- half-open 프로브 소유 세션 id
  probe_expires_at     REAL,                         -- 프로브 lease 만료(벽시계)
  half_open_success    INTEGER NOT NULL DEFAULT 0,
  closed_at            REAL,                         -- 마지막 closed 복귀(플래핑 완충 S22 기준)
  reason               TEXT,                         -- open/forced 사유(운영자 문구)
  last_outcome         TEXT,
  last_duration        REAL,
  last_wall            REAL NOT NULL,                -- 마지막으로 관측한 벽시계(점프 감지)
  created_at           REAL NOT NULL,
  updated_at           REAL NOT NULL,
  total_calls          INTEGER NOT NULL DEFAULT 0,
  total_failures       INTEGER NOT NULL DEFAULT 0,
  total_slow           INTEGER NOT NULL DEFAULT 0,
  total_timeouts       INTEGER NOT NULL DEFAULT 0,
  total_rejected       INTEGER NOT NULL DEFAULT 0,
  total_ignored        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS window_sample (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  name     TEXT NOT NULL REFERENCES breaker(name) ON DELETE CASCADE,
  ts       REAL NOT NULL,          -- 벽시계(시간 윈도우용)
  duration REAL NOT NULL,
  outcome  TEXT NOT NULL CHECK (outcome IN ('success','failure','timeout')),
  slow     INTEGER NOT NULL DEFAULT 0 CHECK (slow IN (0,1)),
  attempt  INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ix_sample_name_id ON window_sample(name, id DESC);
CREATE INDEX IF NOT EXISTS ix_sample_name_ts ON window_sample(name, ts);

CREATE TABLE IF NOT EXISTS bulkhead_lease (
  name        TEXT NOT NULL,
  slot        INTEGER NOT NULL,
  owner       TEXT NOT NULL,
  acquired_at REAL NOT NULL,
  expires_at  REAL NOT NULL,
  PRIMARY KEY (name, slot)
);
CREATE INDEX IF NOT EXISTS ix_lease_expires ON bulkhead_lease(name, expires_at);

CREATE TABLE IF NOT EXISTS retry_budget (
  name       TEXT PRIMARY KEY,
  tokens     REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS event_log (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         REAL NOT NULL,
  name       TEXT,
  kind       TEXT NOT NULL,   -- transition|probe|reject|abandon|late|clock|doctor|manual
  from_state TEXT,
  to_state   TEXT,
  detail     TEXT,
  code       TEXT             -- CG-Wxxx / CG-Exxx
);
CREATE INDEX IF NOT EXISTS ix_event_name_id ON event_log(name, id DESC);
CREATE INDEX IF NOT EXISTS ix_event_ts ON event_log(ts);
```

### 6.2 왜 이 컬럼들인가

| 컬럼 | 없으면 생기는 일 |
|---|---|
| `generation` | 프로브를 빼앗긴 프로세스의 늦은 결과가 현재 상태를 덮어쓴다(H3) |
| `probe_expires_at` | 프로브 프로세스가 죽으면 half-open이 영원히 잠긴다(실측 HO-06: 프로브 0건) |
| `open_until` (절대 시각) | 남은 시간을 매번 다시 계산하면 프로세스마다 값이 달라진다 |
| `trip_count` | 연속 장애에서 30초마다 영원히 재시도(백오프 없음) |
| `closed_at` | `updated_at`은 매 기록마다 바뀌어 "건강한 기간"을 잴 수 없다 |
| `last_wall` | 벽시계가 뒤로 점프했는지 판정할 기준이 없다(H11) |
| `total_*` | 윈도우에서 밀려난 장기 추세를 `status`에서 볼 수 없다 |
| `window_sample.id` | 카운트 윈도우에서 "마지막 N건"을 정확히 자를 수 없다(누적 카운터만 쓰면 실측 WN-01처럼 윈도가 안 미끄러진다) |

### 6.3 보존·정리

| 데이터 | 보존 | 정리 시점 |
|---|---|---|
| `window_sample` — `kind="count"` | 이름별 `max(2 × window.size, 200)`행 | `record()` 트랜잭션 끝에 1회(`id` 기준 오래된 행 삭제) |
| `window_sample` — `kind="time"` | **시각 기준**: `ts < now - window.size - guard`(guard=60s) 행을 삭제. `max_rows`(기본 `max(20×size, 2000)`)는 안전장치이며 초과 시 `CG-W011`을 남긴다 | `record()` 트랜잭션 끝에 1회 |
| `event_log` | 이름별 최근 500건, 전체 90일 | `prune`, `doctor --fix` |
| `bulkhead_lease` | `expires_at <= now` | `acquire()` 시작 시 + `doctor --fix` |
| `retry_budget` | 이름별 1행. 토큰은 **호출 1건(`record()`)마다** `ratio`만큼 보충하고(`min(burst, tokens+ratio)`), `updated_at` 기준 **최소 1토큰/1시간** 안전 리필을 둔다(뜸한 cron도 영원히 0에 갇히지 않게). 시간에 따른 연속 리필(버스트)은 없다(MJ-4) | — |

### 6.4 스키마 버전과 마이그레이션

- v1만 존재. `user_version=0` → 생성, `>1` 또는 예상 밖 → `CG-E202`로 거부.
- 손상(`integrity_check` 실패) 시 **전부 초기화하지 않는다**. `guard.db.corrupt-<ts>`로 이름을 바꾸고 새 DB를 만들지, 사용자가 정한다(`doctor`는 안내만, `--fix`는 rename까지 하지 않음).
- 향후 마이그레이션은 `migrations/0002_*.sql` + `PRAGMA user_version` 증가. 삭제 컬럼은 만들지 않는다.

---

## 7. 상태 머신

### 7.1 상태

| 상태 | 호출 허용 | 윈도우 기록 | 전이 |
|---|---|---|---|
| `closed` | 예 | 예 | 임계 도달 → `open` |
| `open` | **아니오**(즉시 거절) | 아니오 | `now >= open_until` + 프로브 획득 → `half_open` |
| `half_open` | 프로브 1건만 | 프로브 결과만 | 성공 → `closed` / 실패 → `open` |
| `forced_open` | 아니오 | 아니오 | `reset`만 |
| `disabled` | 예(추적 없음) | 아니오 | `enable`/`reset` → `closed` |
| `metrics_only` | 예 | 예(단, **절대 열지 않음**) | `enable`/`reset` → `closed` |

### 7.2 원자적 프로브 claim (치명 항목 C-01·C-02·D-12)

**읽고-판단하고-쓰기(check-then-act) 금지.** 만료 직후 8개 프로세스가 동시에 오면 naive 구현은 8건 모두 프로브를 보냈고(실측 HO-01), 인위 지연 없이도 2건이 샜다(HO-05). 아래 **단일 `UPDATE ... WHERE`**만이 1건을 보장한다(HO-02).

```sql
-- open → half_open: 프로브 소유권 원자 획득
UPDATE breaker
   SET state = 'half_open',
       generation = generation + 1,
       probe_owner = :owner,
       probe_expires_at = :probe_expires,
       half_open_success = 0,
       last_wall = :now,
       updated_at = :now
 WHERE name = :name
   AND state = 'open'
   AND (open_until IS NULL OR open_until <= :now);
-- rowcount == 1 인 프로세스만 호출한다. 0이면 재조회 후 거절(open 또는 probe_in_flight).
```

```sql
-- half_open: 죽은 프로브 회수(sweep). **lease 만료만** 대상이다(MJ-1).
-- `probe_expires_at IS NULL`은 sweep 대상이 아니다. NULL은 `abandon()`(S15, 의도적 반납)이나
-- 손상이며, 전자는 상태를 스스로 open(open_until=now)으로 되돌렸고 후자는 `doctor`가 고친다.
UPDATE breaker
   SET state = 'open',
       trip_count = trip_count + 1,
       opened_at = :now,
       open_until = :now + :backoff,      -- :backoff = B(trip_count + 1) = 증가 **후** 값(MN-5)
       probe_owner = NULL,
       probe_expires_at = NULL,
       reason = 'probe_abandoned',
       last_wall = :now,
       updated_at = :now
 WHERE name = :name
   AND state = 'half_open'
   AND probe_expires_at IS NOT NULL
   AND probe_expires_at <= :now;
-- rowcount == 1 이면 호출자는 CG-W002를 남기고 rejected_open(probe_abandoned)을 받는다.
-- trip_count 증가는 "소유자가 죽어 결과를 모른다"는 뜻으로만 1회 일어나며,
-- 우리 쪽 벌크헤드 거절(abandon)로는 절대 일어나지 않는다(MJ-1).
```

| 규칙 | 내용 |
|---|---|
| P-1 | 두 claim 모두 `BEGIN IMMEDIATE` 안에서 실행하고 **커밋 전에 `rowcount`를 확인**한다 |
| P-2 | claim 실패 시 상태를 바꾸지 않았음을 보장하고, 같은 트랜잭션에서 행을 다시 읽어 `retry_after`/`probe_in_flight`를 만든다 |
| P-3 | 인프로세스 스레드도 **같은 코드 경로**를 쓴다(`MemoryStore`는 `RLock`이 같은 역할). 별도 락 구현을 두지 않는다(C-05) |
| P-4 | 프로브에도 데드라인을 건다. 결과를 못 내면 위 sweep이 회수하고 **open으로 되돌린다**(C-04) — half_open에 방치하지 않는다 |

### 7.3 전이표

`B(n) = backoff(n)` (§7.4), `now = clock.wall()`, `P = policy`.

| # | from | 사건 | 가드 | to | 부수 효과 | 기록 |
|---|---|---|---|---|---|---|
| S1 | closed | `record()` | `calls >= P.minimum_calls` 이고 (`fail_rate >= P.failure_rate` 또는 `slow_rate >= P.slow_rate`) | open | `opened_at=now`, `open_until=now+B(1)`, `trip_count=1`, `closed_at=NULL`, 프로브 필드 NULL | `transition` |
| S2 | closed | `permit()` | — | closed | 허용 | — |
| S3 | metrics_only | `permit()` | — | metrics_only | 허용(기록은 함, 열지 않음) | — |
| S4 | disabled | `permit()` | — | disabled | 허용, 기록 없음 | — |
| S5 | open | `permit()` | `now < open_until` | open | 거절, `retry_after = open_until - now` | `reject` |
| S6 | open | `permit()` | `now >= open_until` + claim SQL rowcount=1 | half_open | `generation+1`, `probe_owner=세션`, `probe_expires_at=now+P.probe_ttl`, `half_open_success=0` | `probe` |
| S7 | open | `permit()` | claim 실패 | open | 재조회 후 거절(`retry_after` 또는 `probe_in_flight`) | `reject` |
| S8 | forced_open | `permit()` | — | forced_open | 거절 | `reject` |
| S9 | half_open | `permit()` | `probe_expires_at > now` | half_open | 거절(`probe_in_flight`) | `reject` |
| S10 | half_open | `permit()` | `probe_expires_at IS NOT NULL AND probe_expires_at <= now` + sweep rowcount=1 | **open** | `trip_count+1`, `open_until=now+B(trip_count_new)`, 프로브 NULL, 만료 프로브를 `timeout` 표본으로 기록, `CG-W002` | `abandon` + `transition` |
| S11 | half_open | `record()` | 세대·소유자 일치 + 성공, `half_open_success+1 >= P.half_open_successes` | closed | 윈도우 삭제, 프로브 필드 NULL, `closed_at=now`(`trip_count`는 유지 → 재발 시 더 길게 연다) | `transition` |
| S12 | half_open | `record()` | 세대 일치 + 성공, 아직 부족 | half_open | `half_open_success+1`, 프로브 해제 | `probe` |
| S13 | half_open | `record()` | 세대 일치 + (실패 또는 타임아웃 또는 느림) | open | `trip_count+1`, `opened_at=now`, `open_until=now+B(trip_count_new)`, 프로브 해제 | `transition` |
| S14 | half_open | `record()` | `generation`/`probe_owner` 불일치(늦은 결과) | (변경 없음) | 상태·카운터 무시 | `late` (`CG-W003`) |
| S15 | half_open | `abandon()` | 세대 일치(벌크헤드 거절·예산 소진) | **open** | 프로브 필드 NULL, **`open_until=now`**, **`opened_at=now`**, **`trip_count` 불변**, **표본 기록 없음**, `reason='probe_returned'`. 다음 `permit()`이 S6 claim을 다시 얻는다. **`half_open`이 아니면 no-op**(M-8) | `abandon` (`CG-W020`) |
| S16 | any | `trip(duration)` | 운영자 | open | `opened_at=now`, `open_until=now+duration`, `reason`, 프로브 NULL | `manual` |
| S17 | any | `trip(force=True)` | 운영자 | forced_open | `open_until=NULL`, `reason` | `manual` |
| S18 | any | `reset()` | 운영자 | closed | 윈도우 삭제, `trip_count=0`, `closed_at=now`, 프로브 NULL | `manual` |
| S19 | any | `disable()` | 운영자 | disabled | 프로브 NULL | `manual` |
| S20 | disabled/metrics_only/forced_open | `enable()` | 운영자 | closed | `trip_count=0`, `closed_at=now`(윈도우 유지) | `manual` |
| S21 | open | `record()` | 프로브 아닌 기록 | open | 상태·윈도우에 영향 없음 | — |
| S22 | closed | `record()` | `trip_count > 0` 이고 `now - closed_at >= P.reset_after` | closed | `trip_count=0` | `transition`(decay) |

**S10과 S15는 서로 다른 사건이다(MJ-1).**

| 사건 | 누가 | `trip_count` | 표본 | 결과 상태 |
|---|---|---|---|---|
| S10 lease 만료 | 소유자 프로세스가 죽었다(결과를 모름) | +1 | `timeout` 1건 | `open`, `open_until=now+B(new)` |
| S15 `abandon()` | **우리 쪽 벌크헤드 거절·예산 소진**. 다운스트림은 한 번도 불리지 않았다 | 불변 | **없음** | `open`, `open_until=now`(즉시 재프로브) |

S15가 상태를 `open`으로 두는 이유는 스키마 불변식(`half_open`은 프로브 소유자와 함께만 존재)과 `permit()` 경로를 하나로 유지하기 위해서다. `open_until=now`이므로 **다음 `permit()`이 같은 트랜잭션 시각에 곧바로 S6 claim을 얻는다** — 기다리는 시간은 0이고, 백오프는 늘지 않는다.

**전이 규칙**

- 모든 전이는 **CAS**: `UPDATE ... WHERE name=? AND state=? AND generation=?` (또는 claim SQL). `rowcount=0`이면 다시 읽고 재판정(최대 1회).
- `open → half_open`은 **호출이 와야** 일어난다(백그라운드 타이머 없음). 상시 스레드가 필요 없다 [R4J].
- `OPEN` 진입 시 윈도우를 **지우지 않는다**. `half_open → closed`에서만 지운다(S11). 열린 직후 `status`가 "왜 열렸는지"를 보여줘야 한다.
- `trip_count`는 `closed` 복귀(S11)에서 지우지 않는다. `reset_after=300s` 안에 다시 열리면 30→60→120s로 더 길게 연다(플래핑 완충). 건강한 상태가 유지되면 `record()`가 lazy하게 0으로 되돌린다(S22, 기준은 `closed_at`).

### 7.4 백오프(열림 지속시간)

```
base     = P.open_duration                 # 기본 30s
raw      = base * (P.open_multiplier ** (trip_count - 1))     # 2배씩
capped   = min(P.open_duration_max, raw)                      # 기본 600s
jittered = capped * (1 + uniform(-P.open_jitter, +P.open_jitter))   # 기본 ±20%
open_until = now + max(P.open_duration * 0.5, jittered)
```

- 지터를 넣는 이유: 만료 시각이 같으면 프로브 herd가 재발한다(실측 HO-01). cron 워커가 같은 시각에 열리고 같은 시각에 몰리지 않게 흩는다(C-06).
- `open_until`은 **절대 벽시계**. `status`는 `remaining = max(0, open_until - now)`.
- 상한이 없으면 장애가 길어질수록 서킷이 영원히 닫히지 않는다.

### 7.5 프로브 lease

| 항목 | 값/규칙 |
|---|---|
| `probe_ttl` | 기본 `max(max_elapsed + 5, 30)`초. **`max_elapsed`보다 반드시 커야** 한다(`CG-E104`). 프로브의 실제 수명은 보통 `timeout` 이하지만(실패하면 S13으로 즉시 open), 회수 지연을 줄이기 위해 **보수적으로 `max_elapsed` 기준**을 둔다(M-7) |
| 소유자 | 세션 id = `uuid.uuid4().hex` (프로세스마다 1개) |
| 만료 시 | 다음 `permit()`의 sweep이 **open으로 되돌리고** 만료 프로브를 실패로 계상(S10). half_open에 남기지 않는다 |
| 결과 펜싱 | `record()`는 `generation`과 `probe_owner`가 모두 일치할 때만 상태를 바꾼다(S14) |
| 프로브 수 | v1은 **항상 1**(`half_open_probes != 1`은 `CG-E102`). N개는 v2 |

### 7.6 불변식 (테스트·`selftest`가 검사)

| ID | 불변식 |
|---|---|
| I1 | `state='open'`이면 `open_until`은 **NOT NULL**이다. `open_until IS NULL`인 행은 `forced_open`뿐이다(MN-7) |
| I2 | `half_open`에서 `probe_owner`가 NULL이면 `probe_expires_at`도 NULL이다 |
| I3 | `generation`은 감소하지 않는다 |
| I4 | `trip_count >= 0`, 모든 `total_* >= 0`, `failures <= calls`(윈도우) |
| I5 | `closed` 진입 시 `half_open_success = 0`, 프로브 필드 NULL |
| I6 | 활성 `bulkhead_lease` 수 ≤ `limit` (만료 행 제외) |
| I7 | `window_sample.outcome`은 `success`·`failure`·`timeout`뿐(`ignored`·거절·unknown은 저장하지 않음) |
| I8 | `half_open` 행은 프로브 소유자 없이 `probe_ttl` 이상 남지 않는다(다음 호출이 회수). `abandon()`은 이 상태를 만들지 않는다(S15가 open으로 되돌린다) |

---

## 8. 슬라이딩 윈도우와 판정

### 8.1 윈도우 종류

```python
@dataclass(frozen=True)
class WindowSpec:
    kind: str = "count"      # "count" | "time"
    size: int = 20           # count: 건수 / time: 초
    min_calls: int = 10
```

| 종류 | 집계 | 저장 | 쓰는 때 |
|---|---|---|---|
| `count` (기본) | 마지막 `size`건 | `window_sample` 최근 N행 | 호출량이 적은 개인 자동화(cron 5분 = 하루 288건) |
| `time` | 최근 `size`초 | `window_sample`의 `ts` 범위 | 호출이 몰리는 배치·API 서버 |

- **누적 카운터(`calls/failures`)만 두면 윈도가 미끄러지지 않는다.** 실측 WN-01: 누적 1,000건 중 최근 100건 전패 → 실패율 10%로 판정해 열리지 않았다. 개수 윈도 20건이면 같은 이력이 100%로 열린다(WN-02). 아카이브의 SQLite 예시는 이 점에서 불완전하므로 `window_sample`을 추가한다.
- **보존은 종류별로 다르다(MJ-3).** `count`는 행 수(`max(2×size, 200)`)로, `time`은 **시각**(`ts < now - size - guard`)으로 정리한다. 시간 윈도에 행 수 상한을 적용하면 호출이 몰릴 때 윈도가 조용히 짧아져 실패율이 과대 계산된다(초당 10건 × 240행 = 24초).

```python
# Store.append_sample(name, sample, retention)
#   retention = SampleRetention(kind="count", rows=240)                 # count 윈도
#   retention = SampleRetention(kind="time", seconds=120, guard=60,
#                               max_rows=2000)                          # time 윈도
# count: DELETE ... WHERE id NOT IN (SELECT id ... ORDER BY id DESC LIMIT rows)
# time : DELETE ... WHERE ts < now - seconds - guard
#        + 남은 행 > max_rows 이면 가장 오래된 행부터 삭제하고 CG-W011
```
- `count` 기본 20 / `min_calls` 10: resilience4j 기본(100/100)은 개인 자동화에서 하루 종일 안 열린다. 10건 중 5건 실패면 충분히 이상 신호다.
- `time` 기본 60초. `ts`는 **파이썬이 계산한 벽시계 float**. 집계는 `WHERE ts >= now - size`이고, 보존은 `ts < now - size - guard`다. 두 경계가 다른 이유는 윈도 가장자리의 시계 skew로 최근 표본을 잘라먹지 않기 위해서다.
- 집계는 `record()`와 같은 트랜잭션에서 `SELECT COUNT(*), SUM(...) FROM window_sample WHERE name=? ...`로 읽는다(사전 집계 캐시 없음 → 정합성 우선).

### 8.2 판정식

```
calls     = 윈도우 내 표본 수
failures  = outcome in (failure, timeout)
slows     = slow == 1
fail_rate = failures / calls          (calls == 0 → 0.0)
slow_rate = slows / calls
open  ⟺ calls >= min_calls AND (fail_rate >= failure_rate OR slow_rate >= slow_rate)
```

| 값 | 기본 | 검증 |
|---|---|---|
| `failure_rate` | 0.50 | `0 < x <= 1` |
| `slow_rate` | 0.50 | `0 < x <= 1` |
| `slow_after` | 5.0s | `0 < x < timeout` (`CG-E103`) — 아니면 영원히 안 열린다(J-02) |
| `minimum_calls` | 10 | `1 <= x <= window.size`(count) / `>= 1`(time) |

- `slow`는 **호출 시간 > `slow_after`**(엄격 초과, resilience4j의 "greater than"과 일치).
- 타임아웃된 호출은 `outcome=timeout`, `slow=1`로 기록된다(시간이 `timeout > slow_after`이므로). 즉 **실패율과 느림 비율 양쪽에 들어간다**(A-07).
- `ignored`(4xx)는 **표본에 넣지 않는다**. 실패율의 분모를 희석하지 않기 위해서다 [R4J].
- 거절(`REJECTED_OPEN`/`REJECTED_BULKHEAD`)과 `UNKNOWN`은 표본이 아니다.

### 8.3 왜 두 조건인가

| 사례 | 실패율만 | 실패율 + 느린 비율 |
|---|---|---|
| 5xx 폭발 | 열림 ✅ | 열림 ✅ |
| 응답은 200인데 5초씩 걸림 | **안 열림** ❌ | 열림 ✅ |
| 4xx만 폭발(우리 버그) | 열림(오탐) ❌ | 열림(오탐) — 단 기본 `ignored`로 막음 |
| 9건 실패(최소 호출 미달) | 안 열림 ✅ | 안 열림 ✅ |

> 이 라이브러리의 존재 이유가 두 번째 줄과 첫 번째 줄이다.

---

## 9. 결과 분류

### 9.1 예외 계층 (실측, CPython 3.12)

| 사건 | 실제 예외 | `.code` | `URLError`? | 출처 |
|---|---|---|---|---|
| 400·404·429·500·503 | `HTTPError` | 있음 | ✅ | HC-400…HC-503 |
| 연결 거부 | `URLError` (`reason=ConnectionRefusedError`) | 없음 | ✅ | HC-CONN |
| DNS 실패 | `URLError` (`reason=gaierror`) | 없음 | ✅ | HC-DNS |
| 응답 헤더 없음 / read 정지 | **`TimeoutError`** | 없음 | **❌** | TO-02·TO-03 |
| MRO | `HTTPError ⊂ URLError ⊂ OSError` | — | ✅ | HC-HIER |

**따라서 `except URLError`나 `except OSError` 하나로 잡으면 404가 실패로, 타임아웃이 미분류로 떨어진다**(B-01·B-02).

### 9.2 분류 함수 (순서 고정)

```python
@dataclass(frozen=True)
class Classification:
    outcome: Outcome
    retryable: bool
    retry_after: float | None = None
    detail: str = ""

def classify_exception(exc: BaseException, policy: BreakerPolicy) -> Classification:
    # 1) HTTPError 먼저 — .code로 상태 분류 (B-01)
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read(65536)     # 본문을 읽어 커넥션 회수 (B-07)
        finally:
            exc.close()
        if 300 <= exc.code < 400:      # MJ-8: HTTPError의 3xx는 리다이렉트 루프뿐
            return Classification(Outcome.FAILURE, retryable=False,
                                  detail=f"redirect_loop http={exc.code}")
        return classify_status(exc.code, exc.headers, policy, body=body)
    # 2) 내장 TimeoutError (socket.timeout은 3.10+에서 이 별칭) (B-02)
    if isinstance(exc, TimeoutError):
        return Classification(Outcome.TIMEOUT, retryable=True)
    # 3) URLError.reason 의 타입으로 네트워크 오류 분류 (B-05)
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return Classification(Outcome.TIMEOUT, retryable=True)
        if isinstance(reason, ConnectionError):
            return Classification(Outcome.FAILURE, retryable=True)
        if isinstance(reason, socket.gaierror):
            return Classification(Outcome.FAILURE, retryable=True)   # DNS
        return Classification(Outcome.FAILURE, retryable=True)
    # 4) 명시적 무시 타입
    if policy.ignore_exceptions and isinstance(exc, policy.ignore_exceptions):
        return Classification(Outcome.IGNORED, retryable=False)
    # 5) 알 수 없음 → 실패·재시도 없음·원문 보존 (B-10)
    return Classification(Outcome.FAILURE, retryable=False, detail=repr(exc))
```

**금지 패턴**: `except (URLError, HTTPError)`로 뭉뚱그리기, `except OSError`로 4xx까지 삼키기, 예외 문자열 파싱.

### 9.3 HTTP 상태 분류표 (진입점 열 포함, B-06·B-08)

분류는 **"호출부가 넘긴 상태"인지 "`HTTPError`로 올라온 상태"인지**에 따라 달라진다. 같은 302라도 의미가 다르기 때문이다.

| 진입점 | 상태 | 재시도? | 서킷 실패 집계? | 호출부 결과 |
|---|---|---|---|---|
| 반환값(`classify_status(code)`) | 200–299 | 아니오 | 아니오(성공) | `success` |
| 반환값 | 300–399 | 아니오 | 아니오(성공) | `success` (리다이렉트는 호출자가 추적) |
| 반환값·`HTTPError` | 400,401,403,404,405,409,410,422 | 아니오 | **아니오** | `ignored` |
| 반환값·`HTTPError` | 408 | 예 | 예 | `failure` |
| 반환값·`HTTPError` | 425 | 예 | 예 | `failure` |
| 반환값·`HTTPError` | 429 | 예(`Retry-After` 우선) | **예** | `failure` |
| 반환값·`HTTPError` | 501 | 아니오 | 예 | `failure` |
| 반환값·`HTTPError` | 그 외 5xx | 예 | 예 | `failure` |
| 반환값·`HTTPError` | 0·비정상 | 예 | 예 | `failure` |
| **`HTTPError`** | **300–399** | 아니오 | 예 | `failure` — `urllib`은 정상 3xx를 자동 추적하므로 **`HTTPError` 3xx는 리다이렉트 루프뿐**이다 |

- **순서 규칙(MJ-8)**: `classify_exception()`은 `HTTPError`를 만나면 ① `300 <= code < 400`을 **가장 먼저** 리다이렉트 루프(`failure`, not retryable)로 보내고 ② 그 다음 `classify_status(code)`의 나머지를 적용한다. 범위 검사(`300<=code<400 → success`)를 먼저 두면 **루프를 성공으로 보고**해 서킷도 안 열리고 사용자는 정상으로 본다(T119).
- `classify_status(code)` 단독 호출(호출자가 서버 응답을 직접 본 경우)에서만 3xx가 `success`다. 문서·테스트는 두 진입점을 구분한다.

- `policy.client_error = "ignore" | "failure"` (기본 `ignore`). `failure`는 진단용.
- **429 정책(B-09)**: 429는 실패로 계상하되, 그것만으로 즉시 open하지 않는다(윈도·최소 호출 규칙을 그대로 따른다). `Retry-After`는 재시도 간격에만 쓰고 서킷 판정 시각을 바꾸지 않는다.
- `Retry-After`는 **429·503에서만** 읽는다(§11.4).
- 리다이렉트 상한은 `urllib` 기본 10회. 초과 시 `HTTPError` 302가 올라오므로 **위 표의 `HTTPError` 3xx 행**으로 분류한다(B-08).

### 9.4 CLI(프로세스) 결과

| 관찰 | outcome | retryable |
|---|---|---|
| exit 0 | success | 아니오 |
| exit != 0 (기본) | failure | 예 (5xx 상당) |
| `--expect-exit 0,2`에 포함 | success | 아니오 |
| `--ignore-exit 4` | ignored | 아니오 |
| `--timeout`으로 킬 | timeout | 예 |
| 실행 파일 없음(`FileNotFoundError`) | failure | 아니오 (`CG-E307`) |
| 우리가 SIGINT/SIGTERM으로 중단 | 기록 안 함 | — |

### 9.5 `slow` 판정

- 프로세스·스레드 모두 `duration = clock.monotonic()` 차이(자식 spawn·회수 포함).
- `slow = duration > policy.slow_after`.
- 타임아웃으로 끝난 호출의 `duration`은 **타임아웃 값**(실제 실행 시간이 아님). 그 자체로 `slow=1`.

---

## 10. 타임아웃과 전체 데드라인

### 10.1 소켓 타임아웃 ≠ 총 시간 상한 (치명 A-01)

**실측 TO-01**: `urlopen(timeout=0.5)`에 0.4초마다 1바이트를 흘리는 서버를 상대하면 **1.21초에 성공**했다. `timeout`은 connect/recv 같은 **소켓 연산 하나**의 상한이지 호출 전체의 상한이 아니다. 아카이브 문서의 "urlopen의 timeout은 연결+응답 전체에 걸린다"는 주석은 이 실측으로 반박된다(§27 원자료 정정).

따라서 이 라이브러리는 **세 층**으로 시간을 제한한다.

| 층 | 장치 | 보장 |
|---|---|---|
| 호출 전체 | `Deadline`(monotonic 기반) + 호출자 스레드/프로세스 | `max_elapsed`가 지나면 **호출자는 무조건 돌아온다** |
| 개별 소켓 연산 | 참조 어댑터가 매 연산에 `min(남은 시간, 슬라이스)`를 `settimeout` | slow drip도 남은 데드라인에서 끊긴다 |
| 하드 중단 | `run`(자식 프로세스 킬) | 스레드·C 확장·DNS까지 실제로 끊는다 |

**한계(A-06)**: `socket.getaddrinfo`에는 timeout 인자가 없어 DNS 해석이 멈추면 그 스레드는 데드라인을 넘겨 계속 산다. 호출자는 데드라인에 돌아오지만(별도 스레드), 작업 스레드는 남는다. `CG-W013`으로 기록하고, 완전한 차단은 프로세스 모드만 가능하다.

### 10.2 세 개의 시간

| 이름 | 의미 | 기본 | 강제 수단 |
|---|---|---|---|
| `timeout` (시도) | **한 번의 시도**가 기다리는 최대 시간 | 10s | 스레드(soft) / 자식 프로세스(hard) |
| `max_elapsed` (예산) | 호출 하나(재시도 포함)가 쓰는 **전체** 시간 | 30s | `Deadline` |
| `slow_after` | 이 시간 **초과**면 느린 호출 | 5s | 판정만 |

검증: `0 < slow_after < timeout <= max_elapsed` (`CG-E103`, `CG-E110`).

### 10.3 `Deadline`

```python
class Deadline:
    def __init__(self, budget: float, clock: Clock, started: float | None = None) -> None: ...
    def elapsed(self) -> float: ...                 # clock.monotonic() - started
    def remaining(self) -> float: ...               # max(0.0, budget - elapsed)
    def reserve(self) -> float: ...                 # min(0.5, max(0.05, 0.02 * budget))
    def attempt_timeout(self, request: float, harvest: float = 0.0) -> float | None: ...
    def can_sleep(self, seconds: float) -> float | None: ...
    def busy_timeout_ms(self, configured_ms: int) -> int: ...
```

```
MIN_ATTEMPT = 0.05

default_harvest = 0.0                  # soft(라이브러리) 모드
default_harvest = grace + 0.1          # hard(자식 프로세스 킬) 모드, grace 기본 2.0 → 2.1

attempt_timeout(req, harvest):
    usable = remaining() - reserve() - harvest        # MJ-6
    if usable < MIN_ATTEMPT: return None
    return min(req, usable)

can_sleep(s):
    usable = remaining() - reserve() - MIN_ATTEMPT
    if usable <= 0: return None
    return min(s, usable)

busy_timeout_ms(configured):
    return max(0, min(configured, int((remaining() - reserve()) * 1000)))
```

**하드 모드의 `harvest`(MJ-6).** CLI는 시도가 타임아웃되면 `SIGTERM → grace 대기 → SIGKILL → communicate() 회수`를 수행한다. 이 꼬리는 **예산 밖**이면 안 된다. 따라서

1. `attempt_timeout(req, harvest=grace+0.1)`로 **grace를 미리 떼어 둔다** — `--max-elapsed 11 --timeout 10`이면 시도는 `11 − 0.22(reserve) − 2.1(harvest) = 8.68`초에 끊기고 2.1초가 회수에 남는다(M-9).
2. `grace` 자체도 남은 예산으로 clamp한다. `grace_effective = min(grace, remaining() - 0.2)`; 결과가 **0.2초 미만이면 SIGKILL 즉시**(SIGTERM 없이).
3. 재시도가 있어도 각 시도가 같은 규칙을 쓰므로 grace가 누적되지 않는다(시도마다 자기 몫을 예약한다).

P3 완료 조건과 A5는 이 규칙 뒤의 수치로 다시 쓴다(§22.1·§23): 총 소요 ≤ `max_elapsed + 0.05`(soft·hard 모두).

### 10.4 우선순위 — 데드라인이 재시도 횟수보다 우선

| 상황 | 결정 | 실측 근거 |
|---|---|---|
| 남은 시간 < `MIN_ATTEMPT` | **시도 0회**로 종료(`TIMEOUT`, `budget_exhausted`) | DL-05: 예산 1.5s < 시도 2s → 0회 |
| 남은 시간 < 요청한 `timeout` | 남은 시간으로 **축소**(새 시도는 함) | DL-03: 10s 예산·5s×3 → 1회 |
| 백오프 수면 > 남은 시간 | 수면을 자르고 **그 시도로 종료** | DL-01: 5s 예산인데 5.5s 대기(틀린 구현) |
| 모든 시도가 예산 안 | 정상 재시도 | DL-02: 30s 예산·4×2s+3.5s = 11.5s |

**"0.5초 × 3회 = 1.5초"라고 쓰면 틀린다.** 실측 TO-04: 시도 타임아웃 0.5s × 3회 + 백오프가 **3.605초** 걸렸다. 마지막 시도 뒤의 백오프까지 예산 안에 넣어야 한다(A-02).

### 10.5 soft 타임아웃 — `Task` 상태 CAS

```python
class Task(Generic[T]):
    state: str          # pending | done | timed_out
    def wait(self, timeout: float) -> bool: ...      # True=완료
    def claim_timeout(self) -> bool: ...             # CAS pending→timed_out
    def complete(self, result) -> bool: ...          # CAS pending→done
```

| 경로 | 동작 |
|---|---|
| 작업이 먼저 완료 | `complete()` 성공 → 호출자가 `record()` 1회 |
| 호출자가 먼저 데드라인 | `claim_timeout()` 성공 → 호출자가 `TIMEOUT` 기록, 작업은 계속 |
| 경합(동시) | CAS가 한쪽만 이김 → **기록은 정확히 1회** |
| 늦은 완료 | `complete()` 실패 → `event_log(late, CG-W004)`, **기록·상태 변경 없음** |
| 큐에서 대기 중 취소 | `state=pending`이고 아직 시작 전이면 `cancelled` 플래그로 실행 생략, 슬롯 반납(작업이 시작되지 않았으므로 상한 위반이 아니다) |

- `wait()`는 `threading.Event.wait(timeout)`(monotonic 기반)로 구현한다. `future.result()`를 쓰지 않는다.
- **결정론의 범위(MN-4)**: 시계·지터·백오프 수면은 전부 주입된 `Clock`/`Random`으로 0회 실수면이다. 예외는 `Event.wait()` 하나로, 이것은 **러너의 실제 대기**(작업 스레드가 결과를 낼 때까지 호출자가 기다리는 시간)다. 테스트는 이 대기를 `timeout × 10` 여유로 잡고, 검사는 "값이 정확한가"가 아니라 "타임아웃 경로로 갔는가"만 본다. 달력 시간·난수에 의존하는 판정은 없다.
- **타임아웃은 취소가 아니다.** 실측 PL-01: `result(timeout=0.1)` 후에도 워커는 계속 실행됐고 `cancel()`은 False였다(E-02).

### 10.6 참조 HTTP 어댑터 (`http_adapter.py`) — slow drip 방어

```python
@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool

def http_get(url: str, *, deadline: Deadline, connect_timeout: float = 5.0,
             read_slice: float = 5.0, max_bytes: int = 1 << 20,
             headers: dict[str, str] | None = None) -> HttpResult: ...
```

| 단계 | 남은 시간 적용 |
|---|---|
| DNS | **불가**(한계) — `getaddrinfo` 호출 전 `CG-W013` 예약 |
| connect | `socket.create_connection(addr, timeout=min(connect_timeout, remaining))` |
| TLS handshake | `ctx.wrap_socket(sock)` 후 `sock.settimeout(min(remaining, ...))` |
| send | 남은 시간 확인 후 전송, 부분 전송 루프 |
| **recv 루프** | 매 반복마다 `if deadline.remaining() <= 0: raise DeadlineExceeded` + `sock.settimeout(min(read_slice, remaining))` |
| 본문 상한 | `max_bytes` 초과 시 `truncated=True`로 중단(무한 응답 방어) |
| 헤더 | 상태줄·헤더 파싱은 `http.client.parse_headers` 재사용(직접 파싱 금지) |

- 이 어댑터는 **참조 구현**이다. 사용자가 `urllib`을 그대로 `Guard.invoke`에 넣어도 **호출자**는 데드라인에 돌아오지만, 작업 스레드는 slow drip을 계속 읽을 수 있다. 적대적 서버에는 어댑터나 `run`을 쓴다.
- connect/read 타임아웃을 따로 줄 수 없는 `urlopen`의 제약은 문서화한다(A-08).

### 10.7 하드 타임아웃 — `ProcessRunner` (CLI)

```python
class ProcessRunner:
    def run(self, argv: list[str], timeout: float, *, capture: bool = False,
            capture_limit: int = 65536, grace: float = 2.0) -> ProcessResult: ...
```

| 항목 | POSIX | Windows |
|---|---|---|
| 새 세션 | `start_new_session=True` | `creationflags=CREATE_NEW_PROCESS_GROUP` |
| 1차 종료 | `os.killpg(pid, SIGTERM)` | `proc.terminate()` |
| 2차 종료 | 2s 후 `os.killpg(pid, SIGKILL)` | `taskkill /F /T /PID <pid>` |
| 출력 | **`communicate(timeout=)`로 읽으면서 대기** | 동일 |
| 손자 | 프로세스 그룹 전체 종료 | `/T`로 트리 종료 |

- **`wait(timeout=)` 단독 금지**: 자식이 2MB를 출력하면 파이프 버퍼가 차서 교착된다(실측 WR-01: 2.0초에 멈춤 → WR-02: `communicate` 0.023초)(H-01).
- **grace는 예산 안에 있다(MJ-6)**: 호출자는 `attempt_timeout(req, harvest=grace+0.1)`로 시도 시간을 먼저 줄이고, `grace`도 남은 예산으로 clamp한다(clamp 결과 < 0.2s면 SIGKILL 즉시). `ProcessRunner.run()`에 전달되는 `grace`는 이 clamp된 값이다.
- `p.kill()`만으로는 손자가 살아남는다(WR-03). 그룹/트리 킬 필수(H-02).
- `shell=False`, argv 리스트만. `cwd`·`env`·`stdin` 정책: cwd=현재, env 상속 + `CIRCUIT_GUARD_*`, stdin=DEVNULL.
- 캡처는 앞 `limit/2` + 뒤 `limit/2`, `truncated` 표시.
- 자식이 시그널로 죽으면 `exit_code=-N`/Windows 코드와 `signal` 필드를 함께 기록하고 "중단"(`CG-E306`)으로 분류한다(H-09).

---

## 11. 재시도

### 11.1 정책

```python
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 1            # 총 시도 횟수(1 = 재시도 없음)
    base_delay: float = 0.25
    max_delay: float = 5.0
    jitter: str = "full"             # none | full | equal | decorrelated
    retry_on: frozenset[Outcome] = frozenset({Outcome.FAILURE, Outcome.TIMEOUT})
    retry_status: frozenset[int] | None = None      # None = §9.3 기본
    respect_retry_after: bool = True
    retry_after_max: float = 30.0
    idempotent: bool = False
    budget_ratio: float = 0.2
    budget_burst: int = 10
    min_retry_delay: float = 0.01
```

| 규칙 | 내용 |
|---|---|
| R1 | `OPEN`이면 재시도하지 않는다 — 각 시도가 `permit()`을 새로 받으므로 구조적으로 보장(F-01) |
| R2 | `ignored`(4xx)는 재시도하지 않는다(F-07) |
| R3 | 재시도 가능 판정은 §9의 `retryable`만 따른다 |
| R4 | `max_attempts > 1` && `idempotent=False` → `CG-E109` (`--allow-unsafe-retry`로만 우회)(F-08) |
| R5 | 수면은 `Deadline.can_sleep()`을 통과한 값만. `None`이면 재시도 중단 |
| R6 | `Retry-After`가 있으면 **그 값을 우선**하되 `retry_after_max`와 남은 예산으로 자른다 |
| R7 | 재시도 토큰 버킷이 비면 재시도하지 않는다(`CG-W005`) |
| R8 | **시도마다 표본 1건**으로 기록한다(재시도가 많으면 실패율도 빨리 오른다 — 정상 동작) |

### 11.2 지터 공식

`attempt`는 1부터(첫 재시도 = 1).

```
cap   = min(max_delay, base_delay * 2 ** (attempt - 1))

none:          cap
full:          uniform(0, cap)
equal:         cap/2 + uniform(0, cap/2)
decorrelated:  min(max_delay, uniform(base_delay, prev * 3))     # prev = 직전 수면(첫 회 base)
```

- `full` 기본. 실측 JT-01(지터 없음: 200건이 1개 버킷) → JT-02(full: 최대 6건/90버킷)로 버스트가 흩어진다.
- **decorrelated는 단조 증가가 아니다**(JT-04: 0.188 → 2.212 → 0.399). "매번 2배"로 문서화하면 틀린다(F-03).
- `random.Random(seed)`을 주입해 테스트에서 값을 고정한다(F-10).
- 지터 결과가 `0`이면 `min_retry_delay`(0.01s)로 하한.

### 11.3 재시도 토큰 버킷 (MJ-4·MJ-5 확정)

```
capacity = budget_burst (10)
refill   = budget_ratio (0.2) token / 호출 1건
최소 리필 = 1 token / 3600s  (updated_at 기준, 뜸한 cron의 영구 고갈 방지)
```

**충전 규칙은 하나다(MJ-4).** 토큰은 **호출 1건의 `record()` 때** `min(burst, tokens + ratio)`만큼만 늘어난다. "시간에 따라 계속 보충"하면 호출이 없는 동안 토큰이 차서 장애 후 첫 실행이 과거에 쓰지 않은 재시도 권한을 한꺼번에 쓴다(버스트 10 + 무제한 리필). 시간 기반은 **1시간에 최소 1토큰** 안전 리필뿐이다.

**차감은 단일 SQL 문이다(MJ-5).** read-modify-write를 파이썬에서 하면 다중 프로세스에서 감소가 유실된다(실측 SQ-10: 300→61, lock 오류 0건). `budget_take()`는 다음 한 문장을 `BEGIN IMMEDIATE` 안에서 실행하고 `rowcount`로 판정한다.

```sql
UPDATE retry_budget
   SET tokens = min(:burst, tokens + :ratio_grown) - 1,
       updated_at = :now
 WHERE name = :name
   AND min(:burst, tokens + :ratio_grown) >= 1;
-- :ratio_grown = tokens 증가분 = ratio + (now - updated_at >= 3600 ? 1 : 0)
-- :ratio_grown을 만들기 위한 `updated_at` 읽기와 위 UPDATE는 **같은 `BEGIN IMMEDIATE` 트랜잭션 안**에서 한다.
-- (밖에서 읽으면 같은 1시간 토큰이 프로세스 수만큼 중복 지급된다 — M-10)
-- rowcount == 1 이면 재시도 허용. 행이 없으면 INSERT ... ON CONFLICT(name) DO NOTHING 후 같은 문을 1회 재시도.
```

- 재시도 1회마다 1개를 쓴다. 즉 5번 중 1번까지 재시도 허용.
- 이름별로 SQLite에 저장 → cron 프로세스가 여러 개여도 합산된다.
- 기본 켜짐. `--no-retry-budget`으로 해제.
- 검사: **T64는 파일 DB + 서브프로세스 4개**로 확장한다(단일 프로세스 테스트는 이 결함을 통과시킨다).

### 11.4 `Retry-After` 파싱

```python
def parse_retry_after(value: str | None, now_wall: float) -> float | None: ...
```

| 형식 | 처리 | 실측 |
|---|---|---|
| `"120"` (delta-seconds) | 120.0 | JT-05 delta=5 |
| `"Fri, 05 Dec 2026 06:00:00 GMT"` | `parsedate_to_datetime` → `epoch - now` | JT-05 |
| **과거 날짜** | **0.0으로 clamp** | JT-05: 2015년 날짜 → **−351,004,254초** |
| 음수 | 0.0 | JT-05 negative=−3 |
| `"0"` | 0.0 | JT-05 |
| 파싱 불가 | `None` + `CG-W010` | JT-05 garbage → `ValueError` |
| `inf`/`NaN`/거대값 | `retry_after_max`로 상한 | JT-06: 86,400 → 30 |

- 최종 대기 = `min(retry_after, retry_after_max, 남은 예산)`. **상한 없이 `sleep(retry_after)` 금지**(JT-06: 86,400초).
- `Retry-After`가 남은 예산보다 크면 **재시도하지 않고** `TIMEOUT(budget_exhausted)`로 끝낸다.

### 11.5 수면은 중단 가능해야 한다 (F-09)

```python
def sleep_interruptible(clock: Clock, seconds: float, stop_event: threading.Event | None) -> bool:
    """True=완료, False=중단됨. 50ms 청크로 나눠 이벤트를 확인한다."""
```

- `Guard(stop_event=...)` 또는 `guard.stop()`이 설정되면 수면을 즉시 끝내고 `REJECTED_OPEN`이 아닌 `UNKNOWN(reason=stopped)`으로 반환한다.
- 24시간 `Retry-After`가 프로세스를 붙잡지 않게 한다.

### 11.6 재시도 루프 의사코드 (CR-1·MN-9·MN-11·MN-13 반영)

```
last = None                                   # 마지막 **실행** 결과(result_of(cls))
for attempt in 1..max_attempts:
    d = breaker.permit(deadline=dl)
    if d.unknown:
        if attempt == 1: return UNKNOWN(storage)
        return last.mark(reason="stopped_by_unknown", warn="CG-W019")
    if not d.allowed:
        if attempt == 1: return REJECTED_OPEN(retry_after=d.retry_after)
        return last.mark(reason="stopped_by_open", warn="CG-W019",
                         retry_after=d.retry_after)      # CR-1: exit 3이 아니다
    t = dl.attempt_timeout(timeout, harvest=harvest)
    if t is None:
        breaker.abandon(d.permit); return TIMEOUT(budget_exhausted)
    a = pool.admit(wait=min(queue_wait, dl.remaining()))
    if a is None:
        if attempt > 1: return last.mark(reason="stopped_by_bulkhead", warn="CG-W019")
        breaker.abandon(d.permit); return REJECTED_BULKHEAD
    try:
        task = a.submit(fn, deadline=dl, attempt_timeout=t)
    except BaseException:
        a.release(); breaker.abandon(d.permit); raise          # MN-11
    if not task.wait(t):
        if task.claim_timeout():
            breaker.record(d.permit, TIMEOUT, duration=t, slow=True)
            r = Classification(Outcome.TIMEOUT, retryable=True)
        else:                                  # 경합: 작업이 먼저 끝났다
            r = classify(task.result, task.duration)
            breaker.record(d.permit, sample(r))
    else:
        r = classify(task.result, task.duration)
        breaker.record(d.permit, sample(r))
    last = result_of(r, attempt)               # Classification → CallResult (MN-9)
    if not r.retryable or attempt == max_attempts: return last
    if not budget.take(): return last.add_warning("CG-W005")
    delay = backoff(attempt, r.retry_after)
    s = dl.can_sleep(delay)
    if s is None:
        return last.as_budget_exhausted()      # MN-13: exit 5, reason="budget_exhausted"
    if not sleep_interruptible(clock, s, stop_event):
        if last is None: return UNKNOWN(stopped)
        return last.mark(reason="stopped", warn="CG-W019")   # NR-1: 실행한 시도가 있으면 그 결과
```

**반환값 선택 규칙(CR-1)**

| attempt | `permit()` 결과 | 반환 | exit | `attempts` | `warnings` |
|---|---|---|---|---|---|
| 1 | 거절 | `REJECTED_OPEN` | 3 | 0 | — |
| 1 | 판정 불가 | `UNKNOWN` | 6 | 0 | `CG-W018`(표본 유실 시) |
| 1 | 벌크헤드 가득 | `REJECTED_BULKHEAD` | 4 | 0 | — |
| **>1** | 거절 | **직전 실행 결과**(`failure`/`timeout`) | **2/5** | **attempt − 1** | **`CG-W019`**, `reason="stopped_by_open"` |
| **>1** | 판정 불가 | 직전 실행 결과 | 2/5 | attempt − 1 | `CG-W019`, `reason="stopped_by_unknown"` |
| **>1** | 벌크헤드 가득 | 직전 실행 결과 | 2/5 | attempt − 1 | `CG-W019`, `reason="stopped_by_bulkhead"` |

- `attempts`는 **실제로 실행한 시도 수**다. 2번째 시도가 거절되면 1이다(실행한 것은 1회).
- `last`의 `value`/`error`/`exit_code`/`child`는 그대로 보존한다. `retry_after`만 덧붙는다.
- **예산 소진은 항상 `TIMEOUT` + `reason="budget_exhausted"`(exit 5)** 다(MN-13). 직전 시도가 `failure`였더라도 마지막 원인은 "시간이 없어 더 못 했다"이며, 직전 오류는 `error`/`warnings`에 남는다. 같은 사건이 두 exit code로 나가지 않게 한다.

```python
@dataclass(frozen=True)
class CallResult(Generic[T]):
    ...
    def mark(self, *, reason: str, warn: str | None = None,
             retry_after: float | None = None) -> "CallResult[T]": ...
    def as_budget_exhausted(self) -> "CallResult[T]": ...   # outcome=TIMEOUT, reason=budget_exhausted
```

---

## 12. 벌크헤드

### 12.1 슬롯은 **작업이 끝날 때** 반납한다 (치명 E-01)

**실측 BH-01**: 타임아웃 시점에 슬롯을 반납하는 구현은 상한 2인데 **동시 6건**이 흘렀다. BH-02: 실제 완료 시 반납하면 peak 2로 유지된다. 타임아웃은 호출부에만 알리고, 슬롯은 워커가 `finally`에서 반납한다.

```
호출자: admit() → 작업 제출 → wait(timeout) → (타임아웃이면 결과만 반환)
워커:   작업 실행 → finally: slot.release()   ← 여기서만 반납
```

| 결과 | 의미 |
|---|---|
| 호출자가 타임아웃 | 슬롯은 계속 점유, `stuck`으로 계수(반납 없음) |
| 작업이 나중에 완료 | 슬롯 반납, `CG-W004` |
| 작업이 영원히 안 끝남 | 슬롯 영구 점유 → 결국 `limit`개가 모두 막혀 신규 거절(`bulkhead_full`, reason=`stuck`). **정직한 실패**이며, `run` 모드만이 실제로 끊는다 |

### 12.2 로컬 벌크헤드 — 상한 있는 admission

```python
class BoundedWorkerPool:
    def __init__(self, name: str, limit: int, queue: int, clock: Clock,
                 max_total_threads: int | None = None) -> None: ...
    def admit(self, wait: float | None) -> Admission | None: ...   # limit+queue 상한
    def in_use(self) -> int: ...        # 실행 중 + 큐 대기
    def running(self) -> int: ...
    def queued(self) -> int: ...
    def stuck(self) -> int: ...
    def close(self, wait: bool = False, timeout: float | None = None) -> None: ...

class Admission:
    cancelled: bool
    def submit(self, fn, *, deadline: Deadline, attempt_timeout: float) -> Task: ...
    def cancel(self) -> None: ...       # 시작 전이면 실행 생략
    def release(self) -> None: ...      # 멱등, 워커 finally에서만
```

| 파라미터 | 기본 | 의미 |
|---|---|---|
| `limit` | 4 | 동시에 **실행**되는 워커(데몬 스레드) 수 |
| `queue` | 2 | 실행을 기다릴 수 있는 추가 admission 수(총 상한 = limit+queue) |
| `queue_wait` | 0.25s | admission 대기 최대 시간(데드라인과 `min`) |
| `max_total_threads` | `Σlimit + 4` | 프로세스 전체 스레드 상한(벌크헤드별 상한과 별개, E-06). **Σ는 설정·코드에서 이미 선언된 벌크헤드 이름의 `limit` 합**이다(같은 이름은 1회). 선언되지 않은 이름이 런타임에 나타나면 그 이름은 `BulkheadPolicy.limit`(기본 4)을 쓰고, 합계는 프로세스 생성 시 확정한다(MN-6) |

- **`ThreadPoolExecutor`를 쓰지 않는다**(E-03·PL-02: `max_workers=1`에 4,994건이 큐에 쌓였다). 자체 `queue.Queue` + **데몬 워커**를 쓴다. 데몬이므로 CLI가 작업을 기다리며 종료가 막히지 않는다(PL-03: 2.04초 지연 회피, E-05).
- admission은 **제출 전에** 획득한다(backpressure). 상한을 넘으면 즉시 `None` → `REJECTED_BULKHEAD`.
- `in_use()`는 실행 중 + 큐 대기를 합친 값이다. `status`에 `running/queued/stuck`을 보여준다.
- `stuck()`: 시작 후 `attempt_timeout + grace(2s)`를 넘긴 작업 수. `stuck >= limit`이면 새 호출은 `bulkhead_full(stuck)`.
- 워커는 작업 시작 전 `admission.cancelled`를 확인해, 이미 떠난 호출의 작업을 실행하지 않는다(낭비 방지).
- **전역 상한**: 프로세스의 총 스레드가 `max_total_threads`를 넘으면 admission 거절(`CG-W006`).

### 12.3 프로세스 간 벌크헤드 (선택, P4)

```python
class LeaseBulkhead:
    def __init__(self, store: Store, name: str, limit: int, ttl: float,
                 clock: Clock, *, heartbeat: bool = True) -> None: ...
    def admit(self, wait: float | None) -> Admission | None: ...
    def heartbeat(self, admission: Admission, ttl: float | None = None) -> bool: ...
```

- `bulkhead_lease`의 슬롯 0..limit-1을 `BEGIN IMMEDIATE` 안에서 선점. 만료 행을 먼저 삭제한다.
- `expires_at = now + ttl` (기본 `max(max_elapsed + 5, 30)`), **`ttl > max_elapsed` 검증**(`CG-E105`). `timeout`이 아니라 `max_elapsed`를 보는 이유: 호출 하나는 재시도를 포함해 `max_elapsed`까지 슬롯을 쥔다(MJ-2).
- **자동 heartbeat가 기본(MJ-2)**: `admit()`이 작업을 제출할 때 `heartbeat=True`이면 `TTL/3` 주기의 데몬 스레드가 `lease_heartbeat()`를 돌린다.
  **heartbeat 실패(NR-1)**: 실행 결과를 버리지 않는다. 작업이 끝나면 그 결과(`success`/`failure`)를 그대로 반환하고 `CG-W015`를 붙인다. 작업이 끝나지 않았으면 `UNKNOWN(reason="lease_lost")`이고 `attempts`는 유지한다(불렀을 수 있음을 숨기지 않는다).
- **반납 시점은 로컬과 동일**: 작업 완료 시(heartbeat 스레드도 이때 멈춘다). 호출자 타임아웃은 반납하지 않는다.
- 하트비트도 `expires_at`도 실패하면 다른 프로세스가 같은 슬롯을 쓴다(과구독) → `CG-W015`, 문서·`assurance`에 명시.
- 크래시 시 TTL 만료로 회수.

### 12.4 슬롯 누수·상한 붕괴 방어

| 경로 | 방어 | 검증 |
|---|---|---|
| 정상·예외 반환 | 워커 `finally: release()` | T71 |
| 호출자 타임아웃 | **반납하지 않음**(BH-01 재현 방지) | T107 |
| 작업 취소(시작 전) | 워커가 `cancelled` 확인 후 반납 | T72 |
| `release()` 중복 | 멱등 플래그 | T72 |
| 프로세스 강제 종료 | 로컬: OS 정리 / lease: TTL | T74 |
| 재시도로 호출이 길어짐 | lease `ttl > max_elapsed` 검증 + 자동 heartbeat(TTL/3) | T75·T132 |
| 큐 무제한 | admission 상한(limit+queue) | T108 |
| `selftest` | 1,000회 성공·실패·타임아웃 혼합 후 `in_use()==0` | T72 |

---

## 13. 동시성·경쟁 조건 방어표

| # | 위험 | 방어 | 검증 |
|---|---|---|---|
| H1 | half-open 동시 프로브(thundering herd) | 단일 `UPDATE ... WHERE` claim + `rowcount` + `probe_in_flight` 거절 | T33, T48, T52 |
| H2 | 프로브 프로세스 사망 → half-open 고착 | `probe_expires_at` sweep → **open 복귀**(실측 HO-06→HO-07) | T40, T53 |
| H3 | 빼앗긴 프로브의 늦은 결과가 상태를 덮음 | `generation`+`probe_owner` 일치 시에만 전이 | T54 |
| H4 | 프로브 권한을 받고 벌크헤드 거절 → 프로브 낭비 | `abandon()`으로 lease만 해제 | T41 |
| H5 | 타임아웃 기록 + 늦은 완료 이중 계상 | `Task` 상태 CAS, 기록 1회 | T76 |
| H6 | 재시도 폭주(여러 cron 프로세스) | 지터 + 재시도 토큰 버킷 + OPEN 시 즉시 중단 | T57, T61~T66 |
| H7 | 백오프 수면이 예산 초과 | `can_sleep` clamp | T58, T60 |
| H8 | 타임아웃 시 슬롯 반납 → 상한 붕괴 | **완료 시 반납** | T107 (BH-01/02) |
| H9 | 카운터 lost update | `BEGIN IMMEDIATE`(DEFERRED는 300→60 손실, SQ-10) | T50 |
| H10 | `SQLITE_BUSY` 폭풍 | busy_timeout + 짧은 tx + 지터 재시도 5회 | T51 |
| H11 | `busy_timeout`이 호출 데드라인을 넘김 | `Deadline.busy_timeout_ms()`로 축소 | T109 |
| H12 | 벽시계 뒤로 점프 → 열린 서킷 조기 종료 | 점프 감지 시 만료를 **줄이지 않음** + `CG-W001` | T100 |
| H13 | 벽시계 앞으로 점프 → 영구 열림 | `open_until <= opened_at + max` | T101 |
| H14 | monotonic/wall 혼용 | `Clock` 외 접근 금지, 정적 스캔 | T97 |
| H15 | SQLite에서 `now` 계산(strftime 문자열·초 절단) | 파이썬 계산 후 바인딩 | T110 |
| H16 | 윈도우·이벤트 무한 증가 | 보존 상한 + `prune` | T93 |
| H17 | 설정 오타가 조용히 무시 | 미지 키 = 오류 | T24 |
| H18 | Windows에 POSIX 신호 없음 | `taskkill /T /F`, `.cmd`, 사유 있는 skip | T80 |
| H19 | 비멱등 재시도 중복 실행 | `idempotent` 강제 | T67 |
| H20 | `-O`에서 `assert` 소실 | `assert` 금지 + `raise` | T96 |
| H21 | 워커 큐 무제한(4,994건) | admission 상한(limit+queue) | T108 |
| H22 | 자식 출력 미배수 → 파이프 교착(2MB) | `communicate` | T113 |
| H23 | 자식만 킬 → 손자 생존 | 프로세스 그룹/트리 킬 | T79, T80 |
| H24 | 인터프리터 종료가 워커를 기다림(2.04s) | 데몬 워커 + `close(wait=False)` | T111 |
| H25 | cp949 콘솔에서 출력 크래시 | UTF-8 재설정 + `errors="replace"` | T114 |
| H26 | DNS 해석이 데드라인 밖 | 호출자 스레드는 데드라인에 복귀, 한계 명시 | T103 |
| H27 | 느린 임계 ≥ 타임아웃 → 영원히 안 열림 | 설정 검증 | T20 |

---

## 14. 시계와 시간

### 14.1 인터페이스

```python
class Clock(Protocol):
    def monotonic(self) -> float: ...
    def wall(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...

class RealClock:
    def monotonic(self): return time.monotonic()
    def wall(self):      return time.time()
    def sleep(self, s):  time.sleep(s)

@dataclass
class ManualClock:
    mono: float = 1000.0
    wall_time: float = 1_800_000_000.0
    sleeps: list[float] = field(default_factory=list)
    def advance(self, seconds: float) -> None          # mono += s, wall += s
    def jump_wall(self, delta: float) -> None          # 벽시계만 점프(skew 테스트)
    def sleep(self, s): self.sleeps.append(s); self.advance(s)
```

### 14.2 규칙

| 규칙 | 내용 |
|---|---|
| C1 | **지속 시간·타임아웃·백오프·수면**은 `clock.monotonic()`만 |
| C2 | **영속 만료 시각**(`open_until`, `probe_expires_at`, lease `expires_at`, 윈도우 `ts`)은 `clock.wall()`을 **에포크 초 REAL**로 저장(G-01) |
| C3 | `time.time()`·`time.monotonic()` 직접 호출은 `clock.py` 밖에서 금지(정적 스캔) |
| C4 | 프로세스 간에 monotonic 값을 주고받지 않는다(실측 PF-07: `time.time` 1.796e9 vs monotonic 34,049) |
| C5 | `now`는 **파이썬에서 계산**해 바인딩. `strftime('%s','now')`는 문자열 `"1796416734"`(초 절단), `julianday`는 일 단위 float이라 비교가 깨진다(G-03) |
| C6 | naive/aware 혼용 금지 — 에포크 float 하나만 쓴다(G-04) |
| C7 | 테스트는 `ManualClock` + 고정 `random.Random(seed)`. 실시간 대기는 러너의 작업 대기(`Event.wait`)뿐이다(§10.5) |

### 14.3 벽시계 점프 처리

`permit()`/`record()`가 `last_wall`과 현재 벽시계를 비교한다.

```
drift = now - last_wall
if drift < -P.clock_drift_tolerance:          # 뒤로 점프
    clock_epoch += 1 (meta)
    if state == 'open':
        open_until = now + max(P.open_duration, open_until - last_wall)   # 줄이지 않는다
    if probe_expires_at is not None:
        probe_expires_at = now + max(P.probe_ttl, probe_expires_at - last_wall)   # MN-12
    # lease 만료는 다음 heartbeat가 `now + ttl`로 다시 잡는다(뒤로 점프 시 더 오래 유지 = 안전)
    event_log(clock, CG-W001, detail=f"backward {drift:.3f}")
elif drift > P.clock_drift_large:              # 큰 앞 점프(기본 3600s)
    if state == 'open': open_until = min(open_until, opened_at + P.open_duration_max)
    meta.clock_skip_sweep_at = now             # 이 시각 1회는 프로브/lease sweep 금지(MN-12)
    event_log(clock, CG-W001, detail="forward")
last_wall = now
remaining = max(0.0, open_until - now)         # 음수는 0으로 clamp(G-07)
```

- **앞 점프 직후 1회 sweep 금지**: 앞으로 점프하면 `probe_expires_at`·lease `expires_at`이 즉시 "만료"로 보인다. 죽지 않은 프로브를 죽었다고 계상해 가짜 `timeout` 표본과 `trip_count` 증가를 만들지 않도록, 점프 직후 1회는 S10 sweep을 건너뛰고 다음 호출에서 다시 계산한다(`meta.clock_skip_sweep_at`).

| 상황 | 결과 |
|---|---|
| NTP 소폭 보정(−2s) | 허용 오차 안 → 무시 |
| 뒤로 5분 | 서킷을 **닫지 않는다**. 열린 시간이 늘어날 뿐(안전한 방향). 프로브 만료도 같은 비율로 늦춘다 |
| 앞으로 1시간 | `open_until`이 지나 half-open이 되지만, 상한으로 무한 열림 방지. 프로브·lease 만료는 그 시각 1회 sweep하지 않음 |
| lease 만료 | 뒤로 점프 시 더 오래 유지(과소 사용, 안전) / 앞으로 점프 시 조기 만료(과구독, `CG-W001`로 관측) |

### 14.4 세션

```python
@dataclass(frozen=True)
class Session:
    boot_id: str          # uuid4().hex, 프로세스마다
    started_wall: float
    started_mono: float
```

- `probe_owner`, `bulkhead_lease.owner`는 `session.boot_id`.
- `meta.last_boot_id`는 참고용(디버깅).

---

## 15. 공개 API 시그니처

### 15.1 패키지 최상위

```python
# circuit_guard/__init__.py
__version__ = "1.0.0"

from .breaker import Breaker, Decision, Permit
from .bulkhead import Admission, BoundedWorkerPool, LeaseBulkhead
from .clock import Clock, ManualClock, RealClock, Session
from .errors import (BulkheadFullError, CallFailedError, CallTimeoutError,
                     CircuitOpenError, ConfigError, GuardError, StoreError, UnknownStateError)
from .guard import CallResult, Guard, ProcessResult
from .policy import BreakerPolicy, BulkheadPolicy, GuardConfig, RetryPolicy, WindowSpec
from .store import BreakerRow, BreakerStatus, MemoryStore, SqliteStore, Store
from .outcome import Classification, Outcome, classify_exception, classify_status
```

### 15.2 `Policy`

```python
@dataclass(frozen=True)
class WindowSpec:
    kind: str = "count"                 # count | time
    size: int = 20                      # 건수 또는 초
    min_calls: int = 10

@dataclass(frozen=True)
class BreakerPolicy:
    failure_rate: float = 0.5           # 0 < x <= 1
    slow_rate: float = 0.5
    slow_after: float = 5.0
    minimum_calls: int = 10
    window: WindowSpec = WindowSpec()
    open_duration: float = 30.0
    open_duration_max: float = 600.0
    open_multiplier: float = 2.0
    open_jitter: float = 0.2
    half_open_successes: int = 1
    probe_ttl: float | None = None      # None → max(max_elapsed+5, 30)
    reset_after: float = 300.0
    clock_drift_tolerance: float = 2.0
    clock_drift_large: float = 3600.0
    client_error: str = "ignore"        # ignore | failure
    permanent_status: frozenset[int] = frozenset({501})
    ignore_exceptions: tuple[type[BaseException], ...] = ()
    timeout: float = 10.0
    max_elapsed: float = 30.0

@dataclass(frozen=True)
class BulkheadPolicy:
    limit: int = 4
    queue: int = 2
    queue_wait: float = 0.25
    mode: str = "local"                 # local | lease
    lease_ttl: float | None = None      # None → max(max_elapsed+5, 30)

@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 1
    base_delay: float = 0.25
    max_delay: float = 5.0
    jitter: str = "full"                # none | full | equal | decorrelated
    retry_on: frozenset[Outcome] = frozenset({Outcome.FAILURE, Outcome.TIMEOUT})
    retry_status: frozenset[int] | None = None
    respect_retry_after: bool = True
    retry_after_max: float = 30.0
    idempotent: bool = False
    budget_ratio: float = 0.2
    budget_burst: int = 10
    min_retry_delay: float = 0.01
```

### 15.3 `Guard`

```python
class Guard:
    @classmethod
    def open(cls, config: str | os.PathLike | GuardConfig | None = None, *,
             db: str | os.PathLike | None = None,
             clock: Clock | None = None,
             rng: random.Random | None = None,
             store: Store | None = None,
             stop_event: threading.Event | None = None,
             on_transition: Callable[[TransitionEvent], None] | None = None,
             max_total_threads: int | None = None) -> "Guard": ...

    def close(self, wait: bool = False, timeout: float | None = None) -> None: ...
    def stop(self) -> None: ...                          # stop_event 설정
    def __enter__(self) -> "Guard": ...
    def __exit__(self, *exc) -> None: ...

    # --- 호출 ---
    def invoke(self, fn: Callable[..., T], /, *args: Any,
               name: str | None = None,
               timeout: float | None = None,
               slow_after: float | None = None,
               max_elapsed: float | None = None,
               retry: RetryPolicy | None = None,
               bulkhead: BulkheadPolicy | None = None,
               should_abort: Callable[[], bool] | None = None,
               **kwargs: Any) -> CallResult[T]: ...

    def call(self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        """invoke() 후 실패면 타입 예외를 던진다."""

    # --- 저수준(운영·통합용) ---
    def before_call(self, name: str) -> Decision: ...
    def record(self, name: str, permit: Permit, outcome: Outcome,
               duration: float, *, slow: bool | None = None,
               attempt: int = 1) -> BreakerRow: ...
    def abandon(self, name: str, permit: Permit, reason: str = "") -> None: ...

    # --- 상태 ---
    def status(self, name: str | None = None) -> list[BreakerStatus]: ...
    def trip(self, name: str, *, duration: float | None = None,
             force: bool = False, reason: str = "") -> BreakerRow: ...
    def reset(self, name: str, *, keep_window: bool = False) -> BreakerRow: ...
    def disable(self, name: str) -> BreakerRow: ...
    def enable(self, name: str) -> BreakerRow: ...

    # --- 프로세스 모드(CLI와 동일 경로) ---
    def run_process(self, name: str, argv: Sequence[str], *,
                    timeout: float | None = None,
                    max_elapsed: float | None = None,
                    retry: RetryPolicy | None = None,
                    capture: bool = False,
                    expect_exit: frozenset[int] = frozenset({0}),
                    ignore_exit: frozenset[int] = frozenset()) -> CallResult: ...
```

- `on_transition`은 **전이 1회당 1번** 호출한다(OPEN 진입·복구). 트랜잭션 **밖**에서 호출하며, 콜백 예외는 상태를 바꾸지 않고 `CG-W016`으로 기록한다(J-07).
- `stop_event`가 설정되면 수면·admission 대기가 즉시 깨어 `UNKNOWN(stopped)`으로 반환한다.
- **`name` 생략 규칙(MJ-7) — 확정**: 생략하면 `fn`에서 유도한다. `f"{fn.__module__}.{fn.__qualname__}"`를 소문자화하고 `[a-z0-9_.:-]` 이외 문자를 `_`로 치환한 뒤 앞뒤 `_`를 정리한다. 64자를 넘으면 `sha256(원문).hexdigest()[:8]`을 붙여 자른다. `__module__`/`__qualname__`이 없는 객체(`functools.partial`, 일부 C 함수)는 `"default"`를 쓰고 `CG-W021`을 남긴다. **`CG-E111`(이름 형식)은 CLI 인자에만 적용한다** — 유도 이름은 항상 유효하다.
- 이름이 서킷 단위이므로 **같은 모듈·함수는 같은 서킷을 공유**한다. 호출별로 나누려면 `name="fetch.rss_a"`처럼 명시한다(README에 기재).

### 15.4 결과·예외

```python
class Outcome(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    REJECTED_OPEN = "rejected_open"
    REJECTED_BULKHEAD = "rejected_bulkhead"
    UNKNOWN = "unknown"          # 판정 불가(DB busy 등) — 부르지 않음, 실패 아님
    IGNORED = "ignored"

@dataclass(frozen=True)
class CallResult(Generic[T]):
    name: str
    outcome: Outcome
    value: T | None = None
    error: BaseException | None = None
    attempts: int = 1
    duration: float = 0.0
    slow: bool = False
    state: str = "closed"
    retry_after: float | None = None
    exit_code: int = 0
    child: "ProcessResult | None" = None
    window: "WindowSnapshot | None" = None
    warnings: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def called(self) -> bool: ...          # attempts >= 1 — "불렀을 수 있음"(NR-1)
    @property
    def ok(self) -> bool: ...            # SUCCESS 또는 IGNORED
    def raise_for_status(self) -> T: ...  # 실패·거절·판정불가 시 타입 예외

class GuardError(Exception):
    code: str
class CircuitOpenError(GuardError):      retry_after: float | None; state: str
class BulkheadFullError(GuardError):     name: str; in_use: int
class CallTimeoutError(GuardError):      duration: float
class CallFailedError(GuardError):       cause: BaseException | None; exit_code: int
class UnknownStateError(GuardError):     cause: str
class ConfigError(GuardError):           issues: list[ConfigIssue]
class StoreError(GuardError):            sqlite_code: str | None
```

### 15.5 `Store` 프로토콜

```python
class Store(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    @contextmanager
    def transaction(self, busy_timeout_ms: int | None = None) -> Iterator[None]: ...

    def read_breaker(self, name: str) -> BreakerRow | None: ...
    def insert_breaker(self, name: str, now: float) -> BreakerRow: ...
    def update_breaker(self, name: str, expect: tuple[str, int], fields: dict[str, Any]) -> bool: ...
    def claim_probe(self, name: str, owner: str, expires: float, now: float) -> bool: ...
    def sweep_probe(self, name: str, now: float, backoff: float) -> bool: ...
    def list_breakers(self) -> list[BreakerRow]: ...

    def append_sample(self, name: str, sample: Sample, retention: SampleRetention,
                      now: float) -> bool: ...
    def window(self, name: str, spec: WindowSpec, now: float) -> WindowSnapshot: ...
    def clear_window(self, name: str) -> None: ...

    def append_event(self, event: Event) -> None: ...
    def events(self, name: str | None, limit: int) -> list[Event]: ...

    def lease_acquire(self, name: str, limit: int, owner: str,
                      ttl: float, now: float) -> int | None: ...
    def lease_heartbeat(self, name: str, slot: int, owner: str,
                        ttl: float, now: float) -> bool: ...
    def lease_release(self, name: str, slot: int, owner: str) -> None: ...
    def lease_count(self, name: str, now: float) -> int: ...

    def budget_take(self, name: str, ratio: float, burst: int, now: float) -> bool: ...
    # 단일 UPDATE ... WHERE, BEGIN IMMEDIATE 안, rowcount로 판정(§11.3, MJ-5)
```

> **Store는 판정을 모른다.** 전이·임계 판정은 `Breaker`가 하고, Store는 트랜잭션·원자 claim·집계만 제공한다. Memory/SQLite가 같은 로직을 공유한다.

### 15.6 `Breaker`

```python
class Breaker:
    def __init__(self, store: Store, clock: Clock,
                 policy_for: Callable[[str], BreakerPolicy], session: Session) -> None: ...
    def permit(self, name: str, deadline: Deadline | None = None) -> Decision: ...
    def record(self, name: str, permit: Permit, sample: Sample) -> BreakerRow: ...
    def abandon(self, name: str, permit: Permit, reason: str) -> None: ...
    def trip(self, name: str, until: float | None, *, force: bool, reason: str) -> BreakerRow: ...
    def reset(self, name: str, *, keep_window: bool) -> BreakerRow: ...
    def set_state(self, name: str, state: str, reason: str) -> BreakerRow: ...

@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str          # closed|half_open_probe|metrics_only|disabled|open|probe_in_flight|probe_abandoned|forced_open|unknown
    permit: Permit | None
    retry_after: float | None
    state: str
    unknown: bool = False
```

`permit()`은 `deadline`이 주어지면 `busy_timeout`을 남은 시간으로 줄인다(D-11). 잠금 재시도가 소진되면 `Decision(unknown=True, reason="storage_busy")`를 반환한다 — **호출은 허용하지 않는다**(fail-closed).

---

## 16. CLI 명세

### 16.1 실행 형태

```
circuit-guard [전역옵션] <명령> [명령옵션]

전역: --db PATH  --config PATH  --json  --quiet  --no-color  --version  --help
```

`python -m circuit_guard`와 동일. `bin/circuit-guard`(POSIX), `bin/circuit-guard.cmd`(Windows).

**출력 안전(H-07)**: 시작 시 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`를 시도하고(실패 무시), 사람용 출력은 이모지·비BMP 문자를 쓰지 않는다. cp949 콘솔에서 이모지 출력은 `UnicodeEncodeError`로 exit 1이 된다(실측 PF-05).

### 16.2 `run` — 기존 스크립트 감싸기 (핵심)

```
circuit-guard run --name NAME [--timeout S] [--slow-after S] [--max-elapsed S]
                  [--retry N] [--retry-base S] [--retry-max S] [--jitter MODE]
                  [--retry-after-max S] [--idempotent] [--allow-unsafe-retry] [--no-retry-budget]
                  [--bulkhead N] [--queue N] [--queue-wait S] [--bulkhead-mode local|lease]
                  [--lease-ttl S]
                  [--expect-exit LIST] [--ignore-exit LIST]
                  [--if-open skip|fail] [--if-unknown deny|allow]
                  [--capture] [--capture-limit BYTES]
                  [--dry-run] [--] CMD [ARG...]
```

| 옵션 | 기본 | 설명 |
|---|---|---|
| `--name` | **필수** | 서킷 이름(수집 대상별). `[a-z0-9_.:-]{1,64}` (`CG-E111`) |
| `--timeout` | 정책/10s | 시도 타임아웃 |
| `--max-elapsed` | 정책/30s | 전체 예산 |
| `--slow-after` | 정책/5s | 느린 호출 기준 |
| `--retry` | 1 | 총 시도 횟수. `>1`이면 `--idempotent` 필요 |
| `--retry-base` / `--retry-max` / `--jitter` | 0.25 / 5.0 / `full` | 백오프·지터(`none`·`full`·`equal`·`decorrelated`) |
| `--retry-after-max` | 30 | `Retry-After` 상한(초) |
| `--idempotent` | off | 재시도 허용 선언(D11) |
| **`--allow-unsafe-retry`** | off | `--idempotent` 없이 재시도를 강제한다. **위험 표시**: 결과에 `CG-W012`, 사람 출력에 `UNSAFE` |
| `--no-retry-budget` | off | 재시도 토큰 버킷 해제 |
| `--bulkhead` / `--queue` / `--queue-wait` | 4 / 2 / 0.25 | 동시 실행·대기 상한 |
| `--bulkhead-mode` | `local` | `local` \| `lease`(프로세스 간) |
| `--lease-ttl` | `max(max_elapsed+5, 30)` | lease 모드 TTL. `<= max_elapsed`면 `CG-E105` |
| `--expect-exit` / `--ignore-exit` | `0` / — | 자식 종료 코드 해석(§9.4) |
| `--if-open` | `skip` | `skip`: exit 3 / `fail`: exit 2 |
| `--if-unknown` | `deny` | `deny`: exit 6 / `allow`: 부르되 `CG-W017` |
| `--capture` / `--capture-limit` | off / 65536 | 자식 출력 보관(앞·뒤 절반) |
| `--dry-run` | off | 판정만 하고 실행하지 않음(프로브 소모 없음, 기록 없음) |
| `--` | — | 이후는 전부 자식 argv. 없으면 사용법 오류(exit 1) |

**출력(사람)**

```
OK    fetch_api  0.42s  attempt 1/1  state=closed  calls=12 fail=1 slow=0
SLOW  fetch_api  6.10s  attempt 1/1  state=open    (slow_after=5.0) opened for 30.0s
OPEN  fetch_api  failure_rate 55% >= 50%  (calls=20 fail=11 slow=9)
SKIP  fetch_api  circuit open        retry in 27.4s
FULL  fetch_api  bulkhead full       running=2 queued=2 stuck=0
HOLD  fetch_api  state unknown (db busy) — not called
FAIL  fetch_api  exit 1              attempt 2/2  state=closed
```

**종료 코드**

| 코드 | 의미 | `--json`의 `outcome` |
|---|---|---|
| 0 | 성공 | `success` / `ignored` |
| 1 | 사용법·설정 오류 | `error` |
| 2 | 호출 실패(재시도 소진·자식 비정상 종료) | `failure` |
| 3 | 서킷 열림 — **부르지 않음** | `rejected_open` |
| 4 | 벌크헤드 가득 — **부르지 않음** | `rejected_bulkhead` |
| 5 | 타임아웃·예산 소진 | `timeout` |
| 6 | 저장소 오류·**판정 불가(호출 여부·결과 미확정)** | `unknown` |
| 7 | 내부 오류 | `error` |
| 8 | `selftest` 실패 | — |

- `KeyboardInterrupt`(우리가 SIGINT) → 자식 킬 후 **기록하지 않고** exit 130.
- 자식이 신호로 죽으면 exit 2 + `child.signal`.
- **exit 3·4·6은 "실패"가 아니다.** cron 스크립트는 `2·5`만 실패로 세고 `3·4·6`은 보류로 센다(J-06). 단 **6은 "불렀을 수 있음"** 을 포함한다(NR-1): `attempts >= 1`이면 재개 전에 중복 부작용을 확인해야 한다.
- **재시도 중 거절은 3·4·6이 아니다(CR-1).** 이미 한 번이라도 실행했으면 `--if-open skip`이어도 **실행 결과의 exit(2/5)** 로 나가고 `reason="stopped_by_open"`, `warnings=["CG-W019"]`를 남긴다. `--if-open fail`과 결과가 같지만 경고로 구분된다.

### 16.3 상태·운영 명령

```
circuit-guard status [NAME...] [--json] [--history N]
circuit-guard list [--json]
circuit-guard trip NAME [--duration S] [--force] [--reason TEXT]
circuit-guard reset NAME [--keep-window]
circuit-guard disable NAME
circuit-guard enable NAME
circuit-guard events [NAME] [--limit N] [--kind K] [--json]
circuit-guard doctor [--fix] [--json]
circuit-guard bench [--store memory|sqlite] [--mode permit|record|invoke] [--calls N] [--workers N] [--json]
circuit-guard selftest [--scenario ID] [--json]
circuit-guard export [--format json|jsonl|csv] [--out PATH|-] [--since ISO]
circuit-guard prune [--older-than DAYS] [--vacuum]
circuit-guard config show|validate [--config PATH] [--json]
```

**`status` 출력 예**

```
NAME        STATE   CALLS  FAIL  SLOW  FAIL%  SLOW%  OPEN-FOR  TRIPS  RUN/QUEUE/STUCK  LAST
fetch_api   open       20    11     9  55.0%  45.0%     27.4s      2  2/2/0            failure 6.02s
rss_feed_a  closed     12     1     0   8.3%   0.0%         -      0  0/0/0            success 0.31s
lms_login   forced_open 5     0     0   0.0%   0.0%         -      1  -                (manual) 2m ago
```

**`trip`** 기본은 **기간 open**(`--duration`, 기본 `open_duration`)이며, 지나면 자동 half-open. `--force`는 `forced_open`(reset 전까지 거절).

**`doctor` 점검 항목**: `user_version`, `integrity_check`, `foreign_key_check`, WAL 여부, DB 쓰기 가능, 만료 프로브·lease, `CG-W001` 시계 경고, 열린 서킷, `stuck` 작업, DB 크기. `--fix`는 만료 lease/probe 정리와 오래된 이벤트 pruning만 한다(서킷 상태는 건드리지 않음).

### 16.4 종료 코드 일관성 (MN-1: 16.5보다 앞)

- 모든 명령이 같은 코드 표를 쓴다. `trip/reset` 성공은 0, 없는 이름은 1, 저장소 오류 6.
- `--json`이면 실패도 **stdout에 JSON만** 쓰고 진단은 stderr로 보낸다(파이프 소비자 보호, H-06).

### 16.5 부분 실패 보고 (E-07)

한 실행이 여러 외부 호출을 감쌀 때는 이름별 결과를 그대로 세고, **"실패"와 "보류"를 따로** 보고한다.

```bash
ok=0; failed=0; held=0
for url in "${URLS[@]}"; do
  circuit-guard run --name "rss_${url##*/}" --timeout 10 --max-elapsed 25 \
      --retry 2 --idempotent -- python fetch.py "$url"
  case $? in
    0) ok=$((ok+1)) ;;
    2|5) failed=$((failed+1)) ;;
    3|4|6) held=$((held+1)) ;;
    *) failed=$((failed+1)) ;;
  esac
done
echo "ok=$ok failed=$failed held=$held"
```

- `held`(서킷 열림·벌크헤드 가득·판정 불가)는 **다음 실행에서 재개할 일**이지 장애 건수가 아니다. 단 **`held` 중 `attempts>=1`은 '불렀을 수 있음'** 이다(NR-1) — 재개 전에 중복 부작용을 확인한다(`called` 필드 또는 `attempts`).
- 부가 호출(추천·요약)은 빈 결과로 대체하되, `held` 수를 로그·브리핑에 남긴다(침묵 금지).
- **CR-1과의 관계**: 재시도 도중 회로가 열려 중단된 실행은 `failed`(2·5)로 센다. 이미 다운스트림을 불렀기 때문이다. `CG-W019`를 로그에 남기면 "보류가 아니라 실패였다"는 사실이 사후에도 남는다.

---

## 17. 설정 파일

### 17.1 형식 (JSON, `version: 1`)

```json
{
  "version": 1,
  "storage": {"path": null, "busy_timeout_ms": 5000},
  "runtime": {"unknown": "deny", "max_total_threads": null,
               "allow_unsafe_retry": false, "heartbeat": true},
  "defaults": {
    "timeout": 10.0, "slow_after": 5.0, "max_elapsed": 30.0,
    "retry": {"max_attempts": 1, "base_delay": 0.25, "max_delay": 5.0, "jitter": "full"},
    "bulkhead": {"limit": 4, "queue": 2, "queue_wait": 0.25, "mode": "local"}
  },
  "breakers": {
    "gmail_api": {
      "failure_rate": 0.5, "slow_rate": 0.5, "slow_after": 3.0,
      "minimum_calls": 10, "window": {"kind": "count", "size": 20},
      "open_duration": 30.0, "open_duration_max": 600.0,
      "timeout": 10.0, "max_elapsed": 30.0
    },
    "lms_cdp": {
      "window": {"kind": "time", "size": 120},
      "slow_after": 20.0, "timeout": 30.0, "open_duration": 120.0
    }
  },
  "bulkheads": {"gmail_api": {"limit": 2, "queue": 1}},
  "retry_overrides": {"lms_cdp": {"max_attempts": 2, "idempotent": true}},
  "retry": {"budget": {"enabled": true, "ratio": 0.2, "burst": 10}}
}
```

### 17.2 우선순위

```
명령줄 플래그 > 환경변수(CIRCUIT_GUARD_DB) > 설정 파일(이름별) > 설정 파일(defaults) > 내장 기본값
```

- 설정 파일은 `--config` 또는 `CIRCUIT_GUARD_CONFIG`. 없으면 내장 기본값(오류 아님).
- `config validate`는 **모든** 문제를 모아 보고한다(첫 오류에서 멈추지 않음).

### 17.3 검증 규칙

| 코드 | 조건 |
|---|---|
| `CG-E101` | 알 수 없는 키(오타 방지) |
| `CG-E102` | 타입·범위 오류(예: `half_open_probes != 1`, `limit < 0`, `queue < 0`) |
| `CG-E103` | `slow_after >= timeout` |
| `CG-E104` | `probe_ttl <= max_elapsed` |
| `CG-E105` | `lease_ttl <= max_elapsed` (재시도를 포함한 호출이 lease보다 길어지면 과구독, MJ-2) |
| `CG-E106` | `max_attempts < 1` |
| `CG-E107` | DB 경로 생성·쓰기 불가 |
| `CG-E108` | `window.kind`/`size`/`min_calls` 조합 오류 |
| `CG-E109` | `max_attempts > 1`인데 `idempotent` 미선언 |
| `CG-E110` | `timeout > max_elapsed` |
| `CG-E111` | 이름 형식 위반 |
| `CG-E112` | `max_total_threads < 1`, 또는 **`limit=0`인데 `queue>0`**. `limit=0, queue=0`은 허용(부가 호출 금지, 그 이름은 항상 `REJECTED_BULKHEAD`). 그 외에는 `limit+queue>=1`이면 된다(M-4) |

---

## 18. JSON 출력 스키마

정규 JSON: 키 정렬, `ensure_ascii=False`, float는 소수 6자리 반올림, `NaN`/`Infinity` 금지.

### 18.1 `circuit-guard.run/1`

```json
{
  "schema": "circuit-guard.run/1",
  "name": "fetch_api",
  "outcome": "success",
  "ok": true,
  "called": true,
  "attempts": 1,
  "duration_s": 0.421377,
  "slow": false,
  "reason": null,
  "state": "closed",
  "retry_after_s": null,
  "exit_code": 0,
  "window": {"calls": 12, "failures": 1, "slows": 0, "fail_rate": 0.083333, "slow_rate": 0.0},
  "deadline": {"budget_s": 30.0, "elapsed_s": 0.431, "remaining_s": 29.569},
  "bulkhead": {"running": 0, "queued": 0, "stuck": 0},
  "child": {"argv": ["python", "fetch.py"], "exit_code": 0, "signal": null, "timed_out": false},
  "warnings": []
}
```

### 18.2 `circuit-guard.status/1`

```json
{
  "schema": "circuit-guard.status/1",
  "db": "/home/u/.local/state/circuit-guard/guard.db",
  "now": 1796000000.0,
  "breakers": [
    {"name": "fetch_api", "state": "open", "generation": 3, "trip_count": 2,
     "opened_at": 1795999972.6, "open_until": 1796000032.6, "open_remaining_s": 27.4,
     "probe_owner": null, "probe_expires_at": null,
     "window": {"calls": 20, "failures": 11, "slows": 9, "fail_rate": 0.55, "slow_rate": 0.45},
     "totals": {"calls": 312, "failures": 40, "slows": 12, "timeouts": 3, "rejected": 7, "ignored": 21},
     "last": {"outcome": "failure", "duration_s": 6.02, "at": 1795999972.6},
     "reason": "failure_rate 55% >= 50%"}
  ]
}
```

### 18.3 그 외

| 스키마 | 필드 |
|---|---|
| `circuit-guard.selftest/1` | `passed`, `failed`, `total`, `scenarios[{id,name,ok,detail}]` |
| `circuit-guard.bench/1` | `store`, `mode`, `calls`, `workers`, `p50_us`, `p95_us`, `p99_us`, `ops_per_s` |
| `circuit-guard.doctor/1` | `ok`, `checks[{name,ok,detail}]`, `warnings[]`, `fixed[]` |
| `circuit-guard.error/1` | `schema`, `code`, `message`, `issues[]` |

---

## 19. 실패 코드 카탈로그

### 19.1 설정 (`CG-E1xx`) → exit 1

| 코드 | 의미 |
|---|---|
| `CG-E101` | 알 수 없는 설정 키 |
| `CG-E102` | 값 타입·범위 오류 |
| `CG-E103` | `slow_after >= timeout` |
| `CG-E104` | `probe_ttl <= max_elapsed` |
| `CG-E105` | `lease_ttl <= max_elapsed` |
| `CG-E106` | `max_attempts < 1` |
| `CG-E107` | DB 경로 접근 불가 |
| `CG-E108` | 윈도우 설정 오류 |
| `CG-E109` | 멱등 선언 없는 재시도 |
| `CG-E110` | `timeout > max_elapsed` |
| `CG-E111` | 이름 형식 오류 |
| `CG-E112` | 동시성 상한 설정 오류 |

### 19.2 저장소 (`CG-E2xx`) → exit 6

| 코드 | 의미 |
|---|---|
| `CG-E201` | `SQLITE_BUSY` 재시도 소진 |
| `CG-E202` | 스키마 버전 불일치 |
| `CG-E203` | `integrity_check` 실패 |
| `CG-E204` | 디스크·IO 오류 |
| `CG-E205` | **판정 불가**(저장소 잠김·응답 없음) — 부르지 않음 |

### 19.3 런타임 (`CG-E3xx`)

| 코드 | 의미 | exit |
|---|---|---|
| `CG-E301` | 서킷 열림(호출 안 함) | 3 |
| `CG-E302` | 벌크헤드 가득(호출 안 함) | 4 |
| `CG-E303` | 데드라인 예산 소진 | 5 |
| `CG-E304` | 시도 타임아웃 | 5 |
| `CG-E305` | 호출 실패(재시도 소진·자식 비정상) | 2 |
| `CG-E306` | 자식이 신호로 종료 | 2 |
| `CG-E307` | 자식 실행 실패(파일 없음·권한) | 2 |
| `CG-E308` | 운영자 중단(stop_event) — 기록 보류 | 6 |
| `CG-E900` | 내부 오류 | 7 |

### 19.4 경고 (`CG-W0xx`) — 결과 `warnings[]`와 `event_log`

| 코드 | 의미 |
|---|---|
| `CG-W001` | 벽시계 점프 감지(앞/뒤) |
| `CG-W002` | 프로브 lease 만료(소유자 사망 추정) |
| `CG-W003` | 세대 불일치 늦은 프로브 결과 무시 |
| `CG-W004` | soft 타임아웃 후 작업이 늦게 완료됨 |
| `CG-W005` | 재시도 토큰 버킷 소진 |
| `CG-W006` | 전역 스레드 상한 도달 |
| `CG-W007` | DB가 네트워크 경로로 의심됨(advisory) |
| `CG-W008` | `open_until`이 과거인 채 발견 |
| `CG-W009` | 알 수 없는 예외를 실패로 계량 |
| `CG-W010` | `Retry-After` 파싱 실패 |
| `CG-W011` | 윈도우 표본 보존 상한 도달 |
| `CG-W012` | 멱등 미선언 재시도를 강제 허용 |
| `CG-W013` | DNS 해석이 데드라인을 넘김 |
| `CG-W014` | 작업이 데드라인을 크게 초과해 완료됨 |
| `CG-W015` | lease TTL 초과(과구독 위험) |
| `CG-W016` | 전이 콜백 실패 |
| `CG-W017` | 판정 불가 상태에서 `--if-unknown allow`로 호출 |
| `CG-W018` | 표본 기록 실패(DB busy 소진) — 결과는 유지, 표본 유실 경고 |
| `CG-W019` | **재시도 중 회로·벌크헤드·저장소 때문에 중단됨** — 직전 실행 결과를 반환했다(CR-1) |
| `CG-W020` | 프로브를 의도적으로 반납(`abandon`)해 `open_until=now`로 되돌렸다 — 실패 계상 아님 |
| `CG-W021` | `invoke(name=None)`의 유도 이름이 불가능해 `"default"`를 썼다 |

---

## 20. 테스트 목록 (unittest 133 = T01~T130 + T131~T133)

- 실행: `python -m unittest discover -s tests -v`
- **결정론**: 판정에 쓰는 시간은 전부 `ManualClock`, 난수는 `random.Random(seed)`다. 실제 수면은 **러너의 `Event.wait`(작업 스레드 대기)** 하나뿐이며, 테스트는 그 대기를 `timeout × 10` 여유로 잡고 "값"이 아니라 "경로"를 검사한다(§10.5).
- `assert` 문 금지: `self.assertEqual` 등 unittest 단정만.
- SQLite 테스트는 `tempfile.TemporaryDirectory()` 사용. **경쟁 테스트는 파일 DB + 별 프로세스**(`:memory:` 금지).
- 감사 실측(`fixtures/measured.json`)의 ID를 근거로 삼는다.

### 20.1 시계·기본 (`test_clock.py`, `test_outcome.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T01 | `ManualClock.advance/sleep` | `monotonic`·`wall` 같이 증가, `sleeps` 기록 |
| T02 | `RealClock.monotonic()` 2회 | 감소하지 않음 |
| T03 | `Outcome`/`CallResult.ok` | `IGNORED`만 ok=True, 거절·unknown은 False |
| T04 | `classify_status(200)` | success, not retryable |
| T05 | `classify_status(204/304)` | success |

### 20.2 분류 (`test_classify.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T06 | 400 | ignored, not retryable |
| T07 | 401/403/404/410/422 | ignored(서킷 영향 0) |
| T08 | 404 + `client_error="failure"` | failure, not retryable |
| T09 | 408 | failure, retryable |
| T10 | 429 + `Retry-After: 7` | failure, retryable, `retry_after=7` |
| T11 | 425 | failure, retryable |
| T12 | 500/502/503/504 | failure, retryable |
| T13 | 501 | failure, not retryable(`permanent_status`) |
| T14 | status 0/999 | failure, retryable |
| T15 | `TimeoutError`(내장) | timeout, retryable |
| T16 | `URLError(reason=ConnectionResetError)` / `gaierror` | failure, retryable, reason 타입으로 분류 |
| T17 | `ValueError` 기본 / `ignore_exceptions=(ValueError,)` | failure / ignored |
| T18 | duration == `slow_after` / +0.001 | False / True (엄격 초과) |
| T19 | `KeyboardInterrupt` | 전파, 기록 없음 |

### 20.3 정책 검증 (`test_policy.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T20 | `slow_after >= timeout` | `CG-E103` |
| T21 | `max_attempts=2, idempotent=False` | `CG-E109` |
| T22 | `--allow-unsafe-retry` 상당 | 통과 + `CG-W012` |
| T23 | `probe_ttl <= max_elapsed` | `CG-E104` |
| T24 | 미지 키 / 잘못된 타입 | `CG-E101` / `CG-E102`, 모든 이슈 수집 |

### 20.4 윈도우·판정 (`test_window.py`, `test_breaker_open.py`) — Memory+SQLite 동일 실행

| ID | 시나리오 | 기대 |
|---|---|---|
| T25 | count 20, 25건 기록 | 최근 20건만 집계 |
| T26 | 9건 실패 → 10번째 | 9: closed 유지 |
| T27 | 10번째 실패 | open, `opened_at`/`open_until=B(1)` |
| T28 | 실패 0, 6건 slow(5s) | slow_rate 0.6 → open |
| T29 | ignored 8건 + 실패 2건 | calls=2(ignored 제외), `min_calls` 미달로 closed |
| T30 | time window 60s, 61s 경과 | 오래된 표본 제외 |
| T31 | 거절·unknown은 표본 아님 | 호출 20회 후 거절 100회 → calls=20 |
| T32 | `total_*` | 윈도우 이탈 후에도 누적 유지 |

### 20.5 전이 (`test_transitions.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T33 | closed→open→(대기 전 permit) | rejected_open, `retry_after>0`, claim 후 **`rowcount` 확인**(D-12) |
| T34 | `open_until` 경과 후 permit | allowed, state=half_open, `generation+1` |
| T35 | half_open에서 두 번째 permit | rejected(`probe_in_flight`) |
| T36 | 프로브 성공 | closed, 윈도우 0, `trip_count` 유지 |
| T37 | 프로브 실패·타임아웃·느림 | open, `trip_count+1`, `open_until=B(2)` |
| T38 | 3회 연속 실패 | 30→60→120s, `open_duration_max`에서 상한 |
| T39 | `open_until` 지터 | `0.5*base <= 지속 <= base*multiplier*(1+jitter)` |
| T40 | 프로브 lease 만료 후 permit | **open 복귀**, `trip_count+1`, 만료 프로브 timeout 표본, `CG-W002` |
| T41 | `abandon()` 후 permit | **`open`(open_until=now) → 다음 permit이 곧 프로브 획득**, `trip_count` 불변, 표본 0, `CG-W020` (MJ-1) |
| T42 | `trip(duration=60)` | open, 60s 후 half_open 가능 |
| T43 | `trip(force=True)` | forced_open, 모든 permit 거절, half_open 전이 없음 |
| T44 | `reset(keep_window=False)` | closed, 윈도우 0, trip_count 0 |
| T45 | `disable` | 허용, 윈도우 기록 없음 |
| T46 | `enable` | closed |
| T47 | `metrics_only`에서 임계 초과 | 허용·기록, **열리지 않음** |

### 20.6 동시성·프로브 (`test_concurrency.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T48 | 8스레드 동시 permit(open 만료 직후) | 정확히 1개 allowed, 7 rejected |
| T49 | 8스레드 × 50 record | calls=400, failures 정확 |
| T50 | 두 연결(프로세스 흉내) 동시 record | lost update 0 (DEFERRED면 300→60 손실 재현) |
| T51 | 50ms `busy_timeout` + 경합 | 재시도 후 성공 또는 `CG-E201`, 데이터 손상 없음 |
| T52 | **파일 DB + 서브프로세스 4개** × 20회 permit | 프로브 정확히 1개(합산) |
| T53 | 프로브 중 프로세스 kill → 새 프로세스 | `probe_ttl` 후 회수, `CG-W002`, open 복귀 |
| T54 | 늦은 프로브 결과(`generation` 불일치) | 상태 불변, `CG-W003` |

### 20.7 데드라인·재시도 (`test_deadline.py`, `test_retry.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T55 | `attempt_timeout(10)` with remaining 3s | `3 − reserve` |
| T56 | 예산 소진 상태 | `None` → 시도 0회 |
| T57 | 타임아웃 3s × 3 + 백오프 | 총 ≤ `max_elapsed`+0.01 (TO-04의 3.605s 재현 금지) |
| T58 | 수면이 남은 예산보다 큼 | `can_sleep` 축소, 마지막 시도 뒤 수면 없음 |
| T59 | `Retry-After: 120`, `retry_after_max=30` | 30 |
| T60 | `Retry-After: 120`, 남은 예산 5 | 재시도 안 함 |
| T61 | full jitter 1000표본(seed) | 0 ≤ x ≤ cap, 버킷 분산 |
| T62 | equal jitter | cap/2 ≤ x ≤ cap |
| T63 | decorrelated 8회 | ≤ `max_delay`, **단조 아님**(JT-04 형태) |
| T64 | 토큰 버킷 ratio 0.2, **파일 DB + 서브프로세스 4개** | 100호출 후 재시도 ≤ 20+burst, 토큰 감소 유실 0(MJ-5) |
| T65 | 재시도 중 서킷 open (확장, CR-1) | `outcome=failure`(또는 `timeout`), `attempts=1`(실행 횟수), exit 2/5, `warnings`에 `CG-W019`, `reason=stopped_by_open`, **exit 3 아님** |
| T66 | 4xx(ignored) | 재시도 0 |
| T67 | `idempotent=False, max_attempts=3` | `CG-E109` |
| T68 | 예산 소진 결과 | `TIMEOUT`, reason=`budget_exhausted` |

### 20.8 벌크헤드 (`test_bulkhead.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T69 | limit=2, queue=0, 3번째 | 즉시 `None` (`E-04`) |
| T70 | limit=2, queue=2, 대기 중 반납 | 대기자가 획득, 대기 시간 ≤ `queue_wait` (`E-04`) |
| T71 | 예외 경로 | `in_use()==0` |
| T72 | 1,000회 혼합(성공·실패·타임아웃) | 종료 후 누수 0, `release` 멱등 |
| T73 | lease limit=2, 2프로세스 × 3슬롯 | 활성 lease ≤ 2 |
| T74 | lease 소유자 크래시 | TTL 후 회수 |
| T75 | `lease_ttl <= max_elapsed` | `CG-E105` |

### 20.9 실행기 (`test_runner.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T76 | 0.1s 작업, timeout=0.05 | `timeout` 반환, 작업은 완료, `CG-W004`, 기록 1회 |
| T77 | 작업 예외 | failure + 원 예외 보존 |
| T78 | soft 타임아웃 누적 | `stuck >= limit`이면 `rejected_bulkhead(reason=stuck)` |
| T79 | POSIX: 자식+손자 sleep, timeout | 둘 다 종료(SIGKILL), `timed_out=True` |
| T80 | Windows: 동일 | `taskkill /T`로 종료, 불가 환경은 사유 있는 skip |
| T81 | 자식 exit 3 | failure(`CG-E305`), `child.exit_code=3` |
| T82 | 없는 실행 파일 | `CG-E307` |
| T83 | `--capture` 100KB 출력 | 64KB로 절단, `truncated` |

### 20.10 CLI (`test_cli.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T84 | `run` 성공 | exit 0, JSON 스키마 `run/1` |
| T85 | 서킷 열림 `--if-open skip` | exit 3, `outcome=rejected_open` |
| T86 | 서킷 열림 `--if-open fail` | exit 2 |
| T87 | 벌크헤드 가득 | exit 4 |
| T88 | 타임아웃 | exit 5 |
| T89 | `status --json` | 필수 키 전부, `window`/`totals`/`bulkhead` |
| T90 | `trip → status → reset` | 상태 왕복, exit 0 |
| T91 | `--dry-run` | 실행 0회, 프로브 미소모, 기록 0 |
| T92 | 설정 우선순위(플래그>설정>기본) | 값 확인 |
| T93 | `prune`/`export` | 오래된 표본 삭제, JSONL 1줄 1이벤트 |

### 20.11 결정론·정적 검사 (`test_determinism.py`, `test_static.py`)

| ID | 시나리오 | 기대 |
|---|---|---|
| T94 | 같은 시드·같은 이벤트 열 2회 | 동일한 상태 시퀀스 |
| T95 | 무작위 5,000 이벤트 vs 참조 모델 | 불변식 I1~I8 전부 |
| T96 | 패키지 소스 스캔 | `assert ` 문 0, stdlib 외 import 0 |
| T97 | `time.time()`/`time.monotonic()` 직접 호출 | `clock.py` 밖 0 |
| T98 | `selftest` 40 시나리오 | 전부 통과, exit 0 |
| T99 | `doctor` 깨진 DB | `CG-E203` 보고, exit 6 |
| T100 | 시계 뒤로 점프 | open 유지·연장, `CG-W001`, remaining 음수 0 clamp |
| T101 | 시계 앞으로 점프 | `open_until ≤ opened_at + max` |

### 20.12 감사 실측 대응 테스트 (P3~P5)

| ID | 시나리오 | 기대 | 감사 ID |
|---|---|---|---|
| T102 | trickle 서버(0.4s/1B) + `Deadline` 0.5s, 참조 어댑터 | 0.5s±0.1에 종료(TO-01의 1.21s 성공 재현 금지) | A-01 |
| T103 | `getaddrinfo` 지연 monkeypatch | 호출자는 데드라인 복귀, `CG-W013`, 한계 문서 확인 | A-06 |
| T104 | `HTTPError` 404 vs 500 판정 | 404 ignored / 500 failure (같은 클래스, `.code`로 분리) | B-01 |
| T105 | `URLError(reason=TimeoutError)` | timeout으로 분류 | B-02 |
| T106 | `HTTPError` 본문 8바이트 | `read()` 후 닫힘, 커넥션 회수 | B-07 |
| T107 | limit=2, 6요청, 0.5s 작업·0.1s 타임아웃 | **peak in-flight == 2** (BH-02), 타임아웃 반납이면 6 | E-01 |
| T108 | 10,000건 submit 시도 | 큐 대기 ≤ limit+queue, 4,994건 무제한 큐 없음 | E-03 |
| T109 | 남은 예산 0.2s + `busy_timeout` 5000ms | 실제 대기 ≤ 0.2s | D-11 |
| T110 | 소스 정적 스캔 | `strftime('%s','now')`/`julianday` 0, `now` 바인딩만 | G-03 |
| T111 | stuck 워커 1개 남기고 CLI 종료 | 종료 ≤ 1s(데몬), 결과에 `stuck=1` | E-05 |
| T112 | `Retry-After: Wed, 21 Oct 2015 07:28:00 GMT` / `"abc"` | 0으로 clamp / `None`+`CG-W010` | F-04 |
| T113 | 자식 2MB stdout | 교착 없이 완료(≤2s), 출력 상한 유지 | H-01 |
| T114 | cp949 stdout 시뮬레이션 | 크래시 없이 `?` 대체, exit 0 | H-07 |
| T115 | DB busy 소진 | `UNKNOWN`, exit 6, **표본에 안 들어감**, 호출 0회 | D-03 |
| T116 | 소스 정적 스캔 | `fcntl`/`msvcrt`/`signal.alarm`/`SIGALRM` 0 | I-03·I-04 |
| T117 | 3.10 금지 API 스캔 | `tomllib`·`datetime.UTC`·`Self`·`except*` 0 | I-08 |
| T118 | OPEN 진입·복구 | `on_transition` 정확히 2회(호출마다 아님), 콜백 예외가 상태를 안 바꿈 | J-07 |
| T119 | 302 루프(11회) | `HTTPError` 302 → failure, 재시도 없음 | B-08 |
| T120 | 429 10건(성공 0) | 실패율 100%, `min_calls` 도달 시 open, `Retry-After`는 대기만 | B-09 |
| T121 | open 만료 지터 1000회 | 만료 시각 분산(동일 시각 0) | C-06 |
| T122 | 5프로세스 × 60회 IMMEDIATE | 300/300, lock 오류 0 (SQ-11) | D-01 |
| T123 | busy 소진 시 판정 | UNKNOWN, 실패율 불변 | D-03 |
| T124 | `close()` | `wal_checkpoint(TRUNCATE)` 호출, `-wal` 크기 0 | D-07 |
| T125 | 8프로세스 동시 최초 open | 스키마 1회 생성, 오류 0 | D-13 |
| T126 | 전역 스레드 상한 | 초과 시 `CG-W006` + 거절 | E-06 |
| T127 | `revive`(async 어댑터, P5) | 완료 시 반납, 타임아웃 시 미반납 | E-08 |
| T128 | attempt 1 실패 후 백오프 중 `stop_event` | `outcome=failure`, `attempts=1`, exit 2, `CG-W019`(UNKNOWN 아님). 실행 전 중단이면 `UNKNOWN(stopped)` (NR-1) | F-09 |
| T129 | DB에 저장된 시각 | 전부 `REAL` 에포크(문자열·julianday 없음) | G-01·G-04 |
| T130 | `run` 명령 | `shell=False`, argv 리스트, `cwd/env/stdin` 정책 | H-05 |
| **T131** | `invoke()`가 마지막 시도에서 **예산 소진** | `outcome=TIMEOUT`, `reason="budget_exhausted"`, exit 5, 직전 오류 보존 (F-11·MN-13) | F-11 |
| **T132** | lease bulkhead + `max_elapsed` 120s·`lease_ttl` 130s + 자동 heartbeat | 실행 중 `expires_at` 갱신, 종료 후 `lease_count==0` (MJ-2) | E-01 |
| **T133** | heartbeat 강제 실패 + 작업 완료 / 미완료 | 완료: 실제 결과 + `CG-W015`(버리지 않음). 미완료: `UNKNOWN(reason="lease_lost")` + `attempts` 유지 (NR-1) | E-01 |

### 20.13 감사 체크리스트 ID ↔ 테스트 매핑 (J-10)

| 감사 ID | 테스트 | 감사 ID | 테스트 |
|---|---|---|---|
| A-01 | T102 | D-11 | T109 |
| A-02 | T57 | D-12 | T33 (rowcount) |
| A-03 | T58 | D-13 | T125 |
| A-04 | T55·T56 | E-01 | T107 |
| A-05 | T20·T23 | E-02 | T76 |
| A-06 | T103 | E-03 | T108 |
| A-07 | T15·T18 | E-04 | T69·T70 |
| A-08 | T102·§10.6 | E-05 | T111 |
| B-01 | T104 | E-06 | T126 |
| B-02 | T105 | E-07 | §16.2 |
| B-03 | T06·T07 | E-08 | T127 |
| B-04 | T09–T12 | E-09 | T24 |
| B-05 | T16 | F-01 | T65 |
| B-06 | §9.3·T06 | F-02 | T61–T63 |
| B-07 | T106 | F-03 | T63 |
| B-08 | T119 | F-04 | T112 |
| B-09 | T120 | F-05 | T59·T60 |
| B-10 | T17 | F-06 | T24 |
| C-01 | T33·T48·T52 | F-07 | T66 |
| C-02 | T35·T48 | F-08 | T67 |
| C-03 | T40·T53 | F-09 | T128 |
| C-04 | T40 | F-10 | T94 |
| C-05 | T48 | F-11 | T131 |
| C-06 | T39·T121 | G-01 | T129 |
| C-07 | T36·T37 | G-02 | T97 |
| C-08 | T35 | G-03 | T110 |
| C-09 | T37 | G-04 | T129 |
| C-10 | T43 | G-05 | §14.2 |
| D-01 | T122 | G-06 | T01 |
| D-02 | T51 | G-07 | T100 |
| D-03 | T115·T123 | H-01 | T113 |
| D-04 | T50 | H-02 | T79·T80 |
| D-05 | §20·T52 | H-03 | §16.2 |
| D-06 | T49 | H-04 | T18·T84 |
| D-07 | T124 | H-05 | T130 |
| D-08 | §5.1 | H-06 | T113 |
| D-09 | T48·T99 | H-07 | T114 |
| D-10 | T129 | H-08 | T89·T90 |
| — | — | H-09 | T81 |
| I-01 | T96 | J-01 | T33–T47 |
| I-02 | T96 | J-02 | T20 |
| I-03 | T116 | J-03 | T25·T27 |
| I-04 | T116 | J-04 | T26 |
| I-05 | T80 | J-05 | T21 |
| I-06 | §5.2 | J-06 | T85 |
| I-07 | T114 | J-07 | T118 |
| I-08 | T117 | J-08 | T89 |
| I-09 | §14.2 | J-09 | §3.3 |
| I-10 | §5.2 | J-10 | §20.13 |

---

## 21. 벤치마크·selftest·doctor

### 21.1 `bench`

```
circuit-guard bench --mode permit --store sqlite --calls 20000 --workers 1 --json
circuit-guard bench --mode invoke --store memory --calls 50000
```

| 모드 | 측정 |
|---|---|
| `permit` | `permit()` 1회(거절 없음) 오버헤드 |
| `record` | 표본 1건 기록(집계·pruning 포함) |
| `invoke` | no-op 호출 1건 전체(판정+admission+기록) |
| `guard` | bare 호출 대비 배율 |

- `time.perf_counter_ns()`로 표본 수집, p50/p95/p99와 ops/s 출력.
- 목표(로컬 SSD, Python 3.12): `permit` p95 ≤ 1ms(sqlite), `invoke` p95 ≤ 2ms, memory p95 ≤ 150µs.
- CI에서는 단정하지 않는다(환경 편차). `bench`는 정보 제공용.

### 21.2 `selftest` (내장 40 시나리오)

| 묶음 | 수 | 내용 |
|---|---|---|
| 전이 | 12 | T33~T44 대표 경로 |
| 프로브 경쟁 | 4 | 단일 비행·만료·펜싱 |
| 재시도 | 8 | 지터 범위·`Retry-After`·예산·토큰 |
| 벌크헤드 | 4 | 거절·대기·완료 반납·누수 |
| 분류 | 6 | 4xx/429/5xx/예외·`HTTPError` 순서 |
| 저장소 | 3 | 재시작 영속·동시 기록·무결성 |
| 시계 | 2 | 뒤/앞 점프 |
| 윈도우 | 1 | 느린 호출만으로 open |

- 임시 DB(`tempfile`)에서 돌고 실제 네트워크·슬립을 쓰지 않는다.
- 실패 시 `scenarios[]`에 `detail`을 남기고 exit 8.

### 21.3 `doctor`

| 검사 | 실패 시 |
|---|---|
| 파일 존재·쓰기 | `CG-E107` |
| `user_version` | `CG-E202` |
| `PRAGMA integrity_check` | `CG-E203` |
| `foreign_key_check` | `CG-E203` |
| `journal_mode == wal` | 경고(읽기 전용 FS) |
| 만료 프로브 | `CG-W002` 목록, `--fix`로 회수(open 복귀) |
| 만료 lease | `--fix`로 삭제 |
| `CG-W001` 이력 | 최근 1건 표시 |
| 열린 서킷 / stuck 작업 | 목록 + 남은 시간 |
| DB·WAL 크기 | 표시(>100MB 경고) |

---

## 22. 마일스톤 P1~P5

각 단계는 **테스트가 통과한 상태로 커밋**한다.

| 단계 | 범위 | 산출물 | 테스트 | 예상 LOC |
|---|---|---|---|---|
| **P1** 핵심(메모리) | `errors`·`clock`·`outcome`·`classify`·`policy`·`window`·`MemoryStore`·`Breaker` 전이·`Guard.invoke`(재시도 1회) | `circuit_guard/` 9모듈, `tests/` 5파일 | T01~T47, T104·T105·T119 | 1,200 |
| **P2** 영속 | `SqliteStore`(DDL·IMMEDIATE·CAS claim·lease·예산)·재시작 영속·`status/list/trip/reset/disable/enable`·`events` | `store/`, `cli.py`(상태 명령) | T25~T54, T89, T90, T110·T122~T125 | 1,100 |
| **P3** 재시도·타임아웃 | `Deadline`·`retry`·지터·`Retry-After`·토큰 버킷·`BoundedWorkerPool`·`http_adapter`·`ProcessRunner`·`run` CLI·종료 코드 | `deadline.py`, `retry.py`, `runner.py`, `http_adapter.py` | T55~T88, T102~T103, T109, T112·T113 | 1,200 |
| **P4** 벌크헤드·운영 | `LeaseBulkhead`·`doctor`·`bench`·`selftest`·`export`·`prune`·JSON 스키마 | `bulkhead.py`, `doctor.py`, `bench.py`, `selftest.py` | T69~T75, T91~T93, T98·T99, T107·T108, T111 | 900 |
| **P5** 경화 | 무작위 모델 테스트·정적 스캔·성능 측정·README·ARCHITECTURE·CI(ubuntu/windows × 3.10/3.12)·async 어댑터 | 문서·CI·`tests/test_determinism.py` | T94~T101, T114~T118, T126~T130 | 700 |

**합계 약 5,100 LOC**(구현 2,500 + 테스트 2,600), 파일 22개 안팎.

### 22.1 단계별 완료 조건

| 단계 | 완료 조건 |
|---|---|
| P1 | 전체 통과, `MemoryStore`로 전이 12종 재현, 실제 `sleep` 0 |
| P2 | **파일 DB + 서브프로세스 4개** 프로브 경쟁 → 1개만 허용, 재시작 후 `open` 유지, 5프로세스 300/300 |
| P3 | `run` 종료 코드 0/2/3/4/5/6 재현, 총 대기 ≤ `max_elapsed`+0.05(soft·hard 모두, **grace를 harvest로 예약한 뒤**, MJ-6), trickle 서버에서 데드라인 준수 |
| P4 | 벌크헤드 limit=2·6요청 peak 2, 1,000회 누수 0, `selftest` 40/40 |
| P5 | Windows CI 포함 전체 통과, `doctor` 정상, README의 cron 예제 동작 |

---

## 23. 수용 기준 (v1 완료)

| # | 기준 | 검증 |
|---|---|---|
| A1 | 외부 의존성 0, `assert` 0, Python 3.10/3.12 통과 | T96, T117, CI |
| A2 | cron 재시작 후에도 열린 서킷이 유지된다 | T53, P2 완료 조건 |
| A3 | half-open 프로브는 프로세스가 몇 개든 1개 | T48, T52 |
| A4 | **소켓 타임아웃이 아니라 데드라인**이 총 시간을 제한한다 | T57, T102 |
| A5 | `timeout × retry + backoff`가 `max_elapsed`를 넘지 않는다(하드 모드의 `grace` 회수 시간 포함) | T57, T58, T132 |
| A6 | 타임아웃·예외 후에도 벌크헤드 동시 실행이 상한을 넘지 않는다 | T107 |
| A7 | 4xx(기본)는 서킷을 열지 않고, 5xx·429·타임아웃은 연다 | T06, T07, T12, T120 |
| A8 | 느린 호출만으로 서킷이 열린다 | T28 |
| A9 | "안 부름"(3,4,6)과 "실패"(2,5)가 종료 코드로 구분된다 | T85~T88, T115 |
| A10 | 모든 판정이 `ManualClock`으로 결정론적으로 재현된다 | T94, T95 |
| A11 | `status`만 보고 "왜 열렸는지"를 알 수 있다 | T89 |
| A12 | Windows에서 설치·실행·상태 조회가 된다 | CI, T80 |
| A13 | 판정 불가(DB 잠김)일 때 **부르지 않는다**(fail-closed) | T115 |
| A14 | 보증 못 하는 것(§3.3)이 README와 `CallResult`에 드러난다 | 문서 리뷰 |

---

## 24. 위험과 대응

| 위험 | 가능성 | 영향 | 대응 |
|---|---|---|---|
| soft 타임아웃을 하드로 오해 | 높음 | 스레드·슬롯 점유 | 결과·README·`CG-W004`, `stuck` 표시, `run` 권장 |
| 느린 다운스트림에서 워커가 슬롯을 오래 잡음 | 높음 | 신규 호출 거절 | **의도된 동작**(격리). `status`의 `running/queued/stuck`으로 보이게 함 |
| SQLite 쓰기 지연이 호출 지연에 더해짐 | 중간 | 처리량 저하 | 짧은 tx, WAL, `synchronous=NORMAL`, bench 목표 |
| 다중 호스트에서 서킷이 따로 논다 | 중간 | 과소 차단 | 문서 명시, v2 Redis 후보 |
| 설정 복잡도 | 높음 | 잘못된 값으로 오작동 | 엄격 검증·`config validate`·기본값 최소화 |
| 프로브 lease TTL 부족 | 중간 | 과구독 | `probe_ttl > timeout` 검증, `doctor` |
| 재시도가 부작용 중복 | 중간 | 데이터·돈 | 멱등 선언 강제(D11), 기본 재시도 0 |
| DNS 해석 지연 | 낮음 | 데드라인 초과 스레드 | `CG-W013`, `run` 모드 |
| `metrics_only`/`disabled` 방치 | 중간 | 장애 은폐 | `status`에 상태 노출, 문서 경고 |
| 창 크기 오설정(2건 중 1건 실패로 open) | 중간 | 과민 차단 | `min_calls` 기본 10, 검증 경고 |
| 이벤트/표본 DB 증가 | 낮음 | 디스크 | 보존 상한, `prune`, `doctor` 크기 표시 |

---

## 25. 범위 밖 (v1)

| 항목 | 이유 |
|---|---|
| 다중 호스트 공유 서킷(Redis 등) | stdlib·SQLite 제약. v2 후보 |
| HTTP 클라이언트 자체(리다이렉트·압축·쿠키) | 참조 어댑터는 GET 최소만. 나머지는 호출자 몫 |
| 서비스 메시·프록시 데몬 | 개인 자동화에 과함 |
| `half_open_probes > 1` | 단일 비행이 이 사고의 핵심 방어 |
| 완전한 취소(스레드 강제 종료) | CPython 한계. 프로세스 모드로 대체 |
| 분산 rate limiter | `litellm-budget-gate`/`budgetctl` 계열의 일 |
| GUI/TUI 대시보드 | CLI·JSON으로 충분 |
| 자동 스키마 마이그레이션 | v1은 생성만. 파괴적 변경 금지 |

---

## 26. 감사 대응

### 26.1 `AUDIT-CHECKLIST.md` v1 반영 (치명 3건)

| # | 감사 지적 | PLAN에서 닫은 위치 | 근거(실측) |
|---|---|---|---|
| 1 | `urlopen(timeout=N)`은 호출 전체 상한이 아니다(3회 재시도 3.6초, slow drip 1.21초) | §10.1 소켓 타임아웃≠총 시간 · §10.3 `Deadline` · §10.4 데드라인 우선순위 · §10.6 소켓 연산별 재적용 · T102 | TO-01(1.21s), TO-04(3.605s), DL-01(5.5s) |
| 2 | 타임아웃은 `TimeoutError`이고 `HTTPError ⊂ URLError ⊂ OSError` — `.code`로 4xx/429/5xx를 분리해야 한다 | §9.1 예외 계층 · §9.2 분류 순서(HTTPError→TimeoutError→URLError.reason) · §9.3 4열 표 · T104·T105 | TO-02·TO-03(`is_urlerror: false`), HC-400…503, HC-HIER |
| 3 | half-open 프로브는 `BEGIN IMMEDIATE` + 원자 `UPDATE ... WHERE` + TTL 회수가 필수 | §7.2 claim SQL 2개(rowcount) · §5.3 TX-1/TX-9 · §7.5 TTL · T48·T52·T40 | HO-01(8/8)→HO-02(1/8), HO-06(0건)→HO-07(1건) |

**추가로 감사에서 드러나 설계를 바꾼 것**

| 항목 | 이전(v1.0 초안) | 확정(v1.1) | 근거 |
|---|---|---|---|
| 벌크헤드 슬롯 반납 | 호출자 타임아웃 시 반납 | **작업 완료 시** 반납(BH-01→BH-02) | BH-01: peak 6/limit 2 |
| 워커 풀 | `ThreadPoolExecutor` | 자체 데몬 풀 + admission 상한 | PL-02(4,994 queued), PL-03(2.04s 종료) |
| DB 잠금 오류 | 저장소 오류(실패 계열) | **판정 불가(UNKNOWN) → 부르지 않음, 실패 아님** | SQ-10(240/300 손실, 오류 0), SQ-06(즉시 locked) |
| 커서 확인 | 없음 | claim 후 **커밋 전 `rowcount`** | D-12 |
| 느림 판정 | `>=` | **`>`** | H-04 |
| 프로브 만료 | half_open 유지 + 재프로브 | **open 복귀 + 실패 계상** | C-04 |
| `now` 계산 | SQL 가능 | **파이썬에서만** | PF-08(strftime 문자열) |

### 26.2 남은 쟁점 (감사·사용자 확인 요청)

| # | 쟁점 | 제안 | 이유 |
|---|---|---|---|
| Q1 | 4xx 기본 `ignore` | 유지 | 404 하나로 모두의 서킷이 열리면 안 된다(B-03). `client_error="failure"` 옵션 |
| Q2 | 429를 서킷 실패로 계상 | 유지(즉시 open은 아님) | 과호출 신호. `Retry-After`는 재시도 간격만 |
| Q3 | half-open의 **느린 프로브**를 실패로 | 유지 | 느린 채 복구 판정하면 원 사례 재발(C-09) |
| Q4 | `trip` 기본 = 기간 open | 유지 | 운영자가 잊어도 자동 복구. `--force`는 명시적 |
| Q5 | 재시도 토큰 버킷 기본 ON | 유지(ratio 0.2, burst 10) — **MJ-4·MJ-5를 v2에서 닫음**(호출 기반 보충·단일 SQL·다중 프로세스 테스트) | cron 다중 프로세스 폭주 방지 |
| Q6 | `ignored`를 윈도우 분모에서 제외 | 유지 | resilience4j 의미와 일치 |
| Q7 | 프로브 만료 = 실패(fail-closed) | 유지. **`trip_count` 배증은 lease 만료(소유자 사망)에만**, `abandon()`(우리 벌크헤드 거절)은 불변(MJ-1) | 소유자 사망은 "모른다" → 통과 금지 |
| Q8 | `open_until` 지터 기본 ±20% | 유지 | 동기화 재진입 흩기(C-06) |
| Q9 | 벽시계 뒤로 점프 시 open 연장 | 유지 | 일찍 닫는 것보다 늦게 닫는 것이 안전 |
| Q10 | exit 3/4/6을 2·5와 분리 | 유지 | "실패 0건 vs 보류 N건"의 전제 |
| Q11 | `max_attempts>1` 멱등 선언 강제 | 유지 | 부작용 중복은 되돌릴 수 없다 |
| Q12 | soft 타임아웃 기본 제공 | 유지 + 경고 | 편의와 정직성의 균형. 하드는 `run` |

### 26.3 `AUDIT-REPORT.md` 대응표 (v2에서 전건 반영)

| 지적 | 등급 | 고친 문장(요지) | 반영 위치 | 상태 |
|---|---|---|---|---|
| CR-1 | 치명 | "`attempt > 1`에서 `permit()`이 거절하면 **마지막 실행 결과**를 반환하고 `reason=stopped_by_open`, `CG-W019`. `REJECTED_OPEN`은 attempt==1에서만" | §4.3 · §11.6 · §16.2 · T65 확장 | 닫힘 |
| MJ-1 | 중대 | "`abandon()`은 `open_until=now`·`trip_count` 불변·표본 없음(`CG-W020`). sweep은 `probe_expires_at IS NOT NULL AND <= now`만" | §7.2 · §7.3 S10/S15 표 | 닫힘 |
| MJ-2 | 중대 | "`lease_ttl`은 `max_elapsed+margin` 이상(`CG-E105` 강화) + 워커 자동 heartbeat(TTL/3), 실패 시 `CG-W015`+`UNKNOWN`" | §12.3 · §17.3 · T75·T132 | 닫힘 |
| MJ-3 | 중대 | "`kind=time`의 보존은 시각: `ts < now - size - guard`. 행 수 상한은 `max_rows` 안전장치" | §6.3 · §8.1 | 닫힘 |
| MJ-4 | 중대 | "호출 기반 보충(`record()` 성공 시 `min(cap, tokens+ratio)`) + `updated_at` 기준 최소 1토큰/1시간" | §6.3 · §11.3 | 닫힘 |
| MJ-5 | 중대 | "`budget_take`는 단일 `UPDATE ... WHERE`, `rowcount`로 허용. T64를 다중 프로세스로 확장" | §11.3 · §15.5 · T64 | 닫힘 |
| MJ-6 | 중대 | "하드 모드 `attempt_timeout`은 `remaining - reserve - harvest`(`harvest=grace+0.1`), grace clamp < 0.2s면 SIGKILL 즉시" | §10.3 · §10.7 · §22.1 · A5 | 닫힘 |
| MJ-7 | 중대 | "`name` 생략 시 `module.qualname` 정규화(소문자·치환·64자 sha8), 불가 시 `default`+`CG-W021`. `CG-E111`은 CLI 인자에만" | §15.3 | 닫힘 |
| MJ-8 | 중대 | "표에 진입점 열 추가. `HTTPError` 3xx는 항상 리다이렉트 루프 → `failure`(not retryable). '마지막 행' 문구 삭제" | §9.2 · §9.3 | 닫힘 |
| MN-1 | 경미 | §16.4 ↔ §16.5 순서 교체 | §16.4·§16.5 | 닫힘 |
| MN-2 | 경미 | 테스트 수 132로 통일(130 + T131·T132) | §4.4 · §20 | 닫힘 |
| MN-3 | 경미 | `--allow-unsafe-retry`·`--lease-ttl` 옵션표 추가, `runtime.allow_unsafe_retry`·`retry.budget` 설정 키 추가 | §16.2 · §17.1 | 닫힘 |
| MN-4 | 경미 | "러너 대기(`Event.wait`)만 실시간, 테스트는 10× 여유·경로만 검사"로 한정 | §10.5 | 닫힘 |
| MN-5 | 경미 | `open_until=B(trip_count_new)`(증가 후 값) 명시 | §7.2 · §7.3 | 닫힘 |
| MN-6 | 경미 | `max_total_threads = (설정에 선언된 이름의 limit 합) + 4`, 미선언 이름은 기본 limit | §12.2 | 닫힘 |
| MN-7 | 경미 | I1을 "`state='open'`이면 `open_until` NOT NULL"로 재작성 | §7.6 | 닫힘 |
| MN-8 | 경미 | `limit=0` 허용(부가 호출 금지), `CG-E112`는 `limit+queue<1`·`limit=0`이면 `queue=0` | §17.3 | 닫힘 |
| MN-9 | 경미 | 의사코드에 `result_of()`·`CallResult.mark()` 도입 | §11.6 | 닫힘 |
| MN-10 | 경미 | T33 `rowcount`, T69·T70, F-11 전용 T131 | §20 | 닫힘 |
| MN-11 | 경미 | `a.submit()` 예외 시 `a.release(); breaker.abandon(); raise` | §11.6 | 닫힘 |
| MN-12 | 경미 | 점프 처리에 `probe_expires_at`·lease 보정 + 앞 점프 직후 1회 sweep 금지 | §14.3 | 닫힘 |
| MN-13 | 경미 | 예산 소진은 항상 `TIMEOUT`+`budget_exhausted`, 직전 오류는 `error`에 보존 | §11.6 · T131 | 닫힘 |
| **NR-1** | 중대(v2 재심) | 운영자 중단·heartbeat 실패에서 `UNKNOWN`이 "부르지 않음"으로 읽혔다 | §11.6 `last.mark(reason="stopped", CG-W019)` · §12.3 결과 보존/`lease_lost` · §16.2 exit 6 정의 · §16.5 `called` 지시 · T128·T133 | 닫힘 |
| M-1~M-10 | 경미(v2 재심) | attempts 표기·§14.3 본문·`SampleRetention`·`limit=0,queue=0`·T132 TTL·수면 문구·`probe_ttl` 근거·S15 `opened_at`·8.68초·같은 tx 토큰 읽기 | 해당 절 | 닫힘 |

> **심사 요청(§6)**: ① CR-1의 반환 규칙·exit·warnings ② S10/S15/T41의 일치와 `trip_count` 불변 ③ `lease_ttl > max_elapsed` ④ time 프루닝 ⑤ 토큰 규칙 단일화 + 단일 SQL ⑥ `grace` 예약과 P3 수치 ⑦ `name` 규칙 ⑧ 3xx 진입점 열 — 이 8개만 재심하면 된다.

---

## 27. 참고

| 표기 | 문서 |
|---|---|
| [TA] | `repos/tech-archive/00-threads-automation-inbox/2026-12-05-circuit-breaker-bulkhead.md` (`5-#3`) |
| [IDX] | `repos/tech-archive/00-threads-automation-inbox/2026-12-05-threads-automation-overview.md` |
| [AUDIT] | `handoffs/🔎-검증-4-circuit-guard-감사/AUDIT-CHECKLIST.md` (v1, 83건 실측) |
| [MEASURED] | `handoffs/🔎-검증-4-circuit-guard-감사/fixtures/measured.json` (`measure.py`로 재현) |
| [AWS] | AWS Builders' Library — Timeouts, retries, and backoff with jitter — https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/ |
| [AWS-JITTER] | AWS Architecture Blog — Exponential Backoff And Jitter — https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/ |
| [R4J] | resilience4j CircuitBreaker — https://resilience4j.readme.io/docs/circuitbreaker (기본값: failureRate 50%, slowCallRate 100%, slowCallDuration 60s, permittedHalfOpen 10, count window 100, minCalls 100, wait 60s, automatic transition false) |
| [RFC9110] | HTTP Semantics §10.2.3 `Retry-After` (delta-seconds 또는 HTTP-date) |

**원문**: `@tech_pm_kimpm` · 2026-07-26 · https://www.threads.com/@tech_pm_kimpm/post/DbRd_y_E4RQ
**보조**: `@fajarhide` · 2024-12-30 · https://www.threads.com/@fajarhide/post/DEO5vbrP_el

### 27.1 원자료 정정 (감사 §14)

- 아카이브 문서 `2026-12-05-circuit-breaker-bulkhead.md`의 주석 **"urlopen의 timeout은 '연결+응답' 전체에 걸린다"** 는 실측 TO-01과 다르다. `timeout=0.5`로 0.4초 간격 trickle 응답을 받으면 **1.21초에 성공**한다. 정확히는 **소켓 연산(connect/recv)별 상한**이다. 이 PLAN은 실측을 따른다.
- 같은 문서의 SQLite 예시(`calls/failures/slow` 누적 컬럼)는 그대로 쓰면 **윈도가 미끄러지지 않는다**(WN-01: 누적 1,000건 중 최근 100건 전패 → 10%로 판정, 안 열림). `window_sample` 테이블을 추가한다(§8.1).
- 아카이브 문서는 사용자 소유이므로 이 작업에서 수정하지 않는다. 별도 수정 제안 대상.

---

## 28. 변경 이력

| 버전 | 날짜 | 내용 |
|---|---|---|
| v1.0 | 2026-12-05 | 최초 계약: 상태 6종·전이 22개·SQLite schema v1·분류표·데드라인·재시도·벌크헤드 2종·경쟁 조건·CLI 12명령·실패 코드·테스트 90·P1~P5 |
| v1.1 | 2026-12-05 | `AUDIT-CHECKLIST.md` v1(83건 실측) 반영: ① 소켓 타임아웃≠총 시간 → wall-clock 데드라인·참조 HTTP 어댑터 ② `HTTPError`/`TimeoutError`/`URLError.reason` 분류 순서 고정 ③ 원자 claim SQL·`rowcount`·프로브 TTL 회수 ④ **슬롯은 완료 시 반납**(BH-01/BH-02) ⑤ 데몬 워커·admission 상한 ⑥ DB busy=UNKNOWN(fail-closed) ⑦ `now` 파이썬 계산 ⑧ 테스트 130·감사 ID 매핑 |
| **v2** | 2026-12-05 | `AUDIT-REPORT.md`(치명 1·중대 8·경미 13) 반영 — 조항 사이 모순 봉합: ① **CR-1** 재시도 중 거절은 직전 결과 반환(exit 3 금지, `CG-W019`) ② **MJ-1** `abandon`과 sweep 분리(`trip_count` 불변·표본 없음·`open_until=now`) ③ **MJ-2** `lease_ttl > max_elapsed` + 자동 heartbeat ④ **MJ-3** time 윈도는 `ts` 기준 보존 ⑤ **MJ-4·MJ-5** 토큰은 호출 기반·단일 SQL·다중 프로세스 테스트 ⑥ **MJ-6** `grace`를 예산 안으로(`harvest`) ⑦ **MJ-7** `name` 정규화 규칙 ⑧ **MJ-8** 3xx 분류에 진입점 열 ⑨ 경미 13건(절 순서·테스트 수·옵션·문구) 전건 |
| **v2.1** | 2026-12-05 | `AUDIT-REPORT-v2.md` 재심(치명 0·중대 1·경미 10) 반영: ① **NR-1** 운영자 중단·heartbeat 실패도 "실행한 시도가 있으면 그 결과"(`last.mark` + `CG-W019`) ② exit 6의 뜻을 "호출 여부·결과 미확정"으로 정정 + `CallResult.called` ③ `held` 중 `attempts>=1` 재개 전 중복 확인 지시 ④ M-1~M-10 정리(`attempts=attempt−1`, §14.3 본문 보정, `SampleRetention`, `limit=0,queue=0` 허용, T132 `lease_ttl` 130s, 수면 문구 통일, `probe_ttl` 근거, S15 `opened_at`, 8.68초, 같은 tx 토큰 읽기) ⑤ T133 추가(테스트 133) |
