# 코딩 Plan — B1 `guarded-step` (무인 외부 호출 신뢰 파이프라인)

- 작성일: 2026-12-11
- 입력: `docs/integration-blocks-design.md` §1 B1, §3.1, §4.1
- 기준 커밋: `agent-toolkit` `refactor/audit-polish-all-13-tools` (`1efcec8`)

## 목차

| § | 제목 | 핵심 산출 |
|---|---|---|
| 0 | 한 장 요약 | 보장 3개, 코드로 확인한 사실 2개, 2주 마일스톤 |
| 1 | 범위 | 하는 것·하지 않는 것, 무수정 계약과 예외 3개, 지원 환경 |
| 2 | 아키텍처 개요 | 프로세스 경계, 어댑터 + 도구별 DB를 고른 이유, 실패 전파 경로 |
| 3 | 디렉터리 구조 | 파일별 역할·LOC |
| 4 | 결합 방식 결정 | 설계서 §4.1 Q1~Q8 답(4.0~4.7) |
| 5 | 데이터 모델과 계약 | 설정 스키마, 상관 키, 종료 코드 번역 행렬, 출력, 자식 env |
| 6 | 모듈별 상세 설계 | errors·contract·config·translate·runner·shim·procs·tools·doctor·selftest·cli |
| 7 | CLI/라이브러리 API | 공통 옵션, 명령 표, `run` 예시 3개, `guarded_step.run()` |
| 8 | 에지케이스 | E01~E29 + E05b (30개) |
| 9 | 테스트 전략 | 전수 DFS·불변식 I1~I6, 통합 5시나리오, 실패 주입 F01~F13, selftest S01~S12, CI 의존 규칙 |
| 10 | 구현 순서 | M0~M4 산출물·검증 명령·LOC·종료 게이트 |
| 11 | 수용 기준 | AC01~AC22 (명령으로 판정) |
| 12 | 위험·미확인 | R01~R15, U01~U12 |
| 13 | tech-archive 문서 → 모듈 매핑 | 문서 11건 → 모듈·테스트·적용 차이 |
| 14 | 자체 점검 | 설계서 §4.1 질문 8개 답변 여부 |

## 0. 한 장 요약

**무엇을 만드는가.** 새 폴더 `guarded-step/`에 표준 라이브러리만 쓰는 어댑터 CLI 하나를 만든다. 이 CLI는 무인 작업의 "외부 호출 한 단계"를 받아 `circuit-guard`(서킷 사전 조회·실행 감싸기), `run-journal`(선점·의도 기록·완료), `budgetctl`(예산 예약·정산·연속 실패), 선택적으로 `stream-guard`(SSE 소비)를 **서브프로세스로** 차례대로 부른다. 하위 도구의 서로 다른 종료 코드를 블록 코드 `0/10/20/30/40/1/2` 하나로 번역한다. 보장은 세 가지다. ① "안 불렀다(HELD)"일 때 자식은 한 번도 실행되지 않는다. ② "결과 모름(NEEDS_HUMAN)" 이후 같은 단계는 자동 재실행되지 않는다. ③ 하위 도구의 예상 밖 응답은 절대 성공(0)이 되지 않는다. 기존 13개 도구 코드는 한 줄도 바꾸지 않는다.

**이 Plan에서 코드로 확인해 설계를 바꾼 사실 2개**(설계서 §4.1 Q3의 답)

1. `run-journal fail --retryable`은 **시도 횟수를 소모한다**. `attempt < max_attempts`면 새 세대(PENDING)를 만들고, 아니면 `DEAD_LETTER`로 보낸다(`run_journal/journal.py` `fail()` 1130~1136행).
2. intent가 `INTENT` 상태일 때 `fail --effect none`을 부르면 intent는 `VOID`가 된다. 그러나 함수 앞부분에서 읽어 둔 `intent_state`(=`"INTENT"`) 때문에 **재시도 세대가 만들어지지 않는다**(1137~1140행 R-1 분기). 결과적으로 단계는 FAILED로 남고, 같은 키로 다시 `step`을 부르면 **exit 2("step FAILED")**가 된다(`claim_step` 453행). → 설계서의 "intent 예약 → circuit-guard run" 순서는 서킷 경쟁(3·4)에서 단계를 영구 FAILED로 만든다. **이 Plan은 intent 예약을 circuit-guard의 자식(shim) 안으로 옮긴다**(§2, §6.4). circuit-guard가 자식을 띄우지 않으면(3·4) intent도 없으므로 `fail --effect none --retryable`이 정상적으로 다음 세대를 만든다.

**2주 마일스톤**

| M | 기간 | 산출물 | 검증 명령 | 끝났다고 말할 수 있는 증거 |
|---|---|---|---|---|
| M0 | D1~D2 | 패키지 골격, `config.py`·`contract.py`(상관 키)·`translate.py`(번역 행렬 데이터 테이블)·`errors.py` | `cd guarded-step && python -m unittest tests.test_translate tests.test_config tests.test_contract -v` | 번역 행렬의 **모든 칸**(§5.3)에 테스트 1개 이상. "예상 밖 코드 → 2 또는 40" 속성 테스트(0~255 전수) 통과 |
| M1 | D3~D5 | `procs.py`·`shim.py`·`runner.py` + 가짜 도구(`tests/fakes/fake_tool.py`) | `python -m unittest tests.test_procs tests.test_shim tests.test_runner_fake -v` | 가짜 도구 시나리오 20개 통과. 특히 HELD 6경로에서 **자식 마커 파일이 생기지 않음** |
| M2 | D6~D8 | 실제 3도구 통합 테스트(형제 폴더 사용) | `GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest tests.test_integration_real -v` | 설계서 §1 B1 통합 ①~⑤ + 이 Plan §8의 실도구 에지케이스 통과. 실패 시 각 도구 원장(`steps`·`reservations`·`breaker`) 상태를 단언 |
| M3 | D9~D10 | `doctor.py`·`selftest.py`, Windows 대응(`taskkill`·cp949) | `python -m guarded_step doctor --json` / `python -m guarded_step selftest` (ubuntu·windows) | 두 OS에서 selftest exit 0. doctor가 도구 누락·버전 불일치·DB 남의 것을 각각 FAIL로 보고 |
| M4 | D11~D14 | `README.md`·`docs/ARCHITECTURE.md`·`reports/timing.md`, 루트 `ci.yml`·루트 `README.md` 각 1행 | 루트 CI 전체 green + `python -m guarded_step run --timing …` 50회 측정 | CI 매트릭스에 `guarded-step`이 돌고, 단계당 오버헤드 p50·p95가 리포트에 숫자로 남음 |

## 1. 범위

### 1.1 하는 것

- 단계 1개를 감싸는 `guarded-step run`(종료 코드 번역·불변식 보장).
- 설정 파일 `guarded-step.json`(단계별 서킷·예산·타임아웃·pure 선언).
- 도구 탐색·검사 `doctor`, 가짜 도구로 도는 `selftest`, 최근 실행 요약 `status`(읽기 전용).
- 자식에게 주는 env 계약 5개와 결과 파일 2개(`GS_USAGE_OUT`·`GS_RESULT_OUT`) 처리.
- SSE 단계(`kind: "sse"`)일 때 `stream-guard fetch` 명령을 조립하고 `--resume`을 판단.

### 1.2 하지 않는 것(비목표)

- **기존 13개 도구 수정.** 위 §0의 run-journal 동작(사실 2)도 고치지 않고 우회한다. 고쳐야 한다고 판단되면 별도 PR·별도 Plan으로 다룬다.
- 스케줄러 기능. 언제 돌릴지는 cron·systemd·Windows 작업 스케줄러·`cron-guard wrap`이 정한다.
- 여러 단계를 묶는 워크플로 엔진(DAG·분기). 단계 순서는 호출 스크립트가 정한다.
- 외부 효과의 정확히 한 번(exactly-once) 보장. run-journal README "What this is not"과 같은 한계를 그대로 물려받는다.
- 알림 발송. NEEDS_HUMAN 수거는 B5(`ops-board`)나 `cron-guard`의 몫이다.
- 다른 도구 DB를 직접 읽거나 쓰는 일(설계서 P3). 상태는 오직 각 도구 CLI로 묻는다.
- 예산 단가 결정. `budgetctl price set`은 운영자가 한다.

### 1.3 "기존 도구 무수정" 계약과 예외 규칙

| 규칙 | 내용 |
|---|---|
| 계약 | `agent-hooks/`·`bridge-mem/`·…·`stream-guard/` 13개 폴더 아래 파일은 이 작업의 diff에 **0줄**이어야 한다. PR 검사: `git diff --stat main... -- $(ls -d */ \| grep -v guarded-step)`가 비어 있음(경로 목록은 CI 스크립트에서 고정 배열로 둔다) |
| 예외 1 | 루트 `README.md`의 "이미 이관된 도구" 표에 **1행 추가** |
| 예외 2 | 루트 `.github/workflows/ci.yml`의 도구 목록에 `guarded-step` **1행 추가** + 의존 트리거(§4.5) **1블록 추가**. 기존 13개 도구의 매트릭스 동작은 바꾸지 않는다 |
| 예외 3 | 루트 `docs/WINDOWS.md`에 Windows에서 실제로 고친 문제가 있을 때만 절 1개 추가 |
| 위반 시 | 하위 도구 버그를 발견하면 이 PR에서 고치지 않고 `guarded-step/docs/UPSTREAM.md`에 재현 절차를 적은 뒤 별도 이슈로 낸다 |

### 1.4 지원 환경

| 항목 | 값 |
|---|---|
| 파이썬 | 3.10+. 루트 CI는 3.12 하나이므로 3.10 하한은 코드 규칙으로 지킨다: 3.11+ 전용 API(`tomllib`, `ExceptionGroup`, `datetime.UTC`, `asyncio.TaskGroup`) 금지, `X \| None` 타입힌트는 3.10에서 동작하므로 허용 |
| OS | Linux(오라클 Ubuntu 24.04 예정), Windows 10/11(PowerShell·Git Bash), macOS는 테스트만 |
| 외부 패키지 | 0 (`subprocess`·`json`·`hashlib`·`pathlib`·`tempfile`·`argparse`·`time`·`os`·`shutil`·`dataclasses`) |
| 네트워크 | 0. 자식 명령이 네트워크를 쓰는 것은 자식의 일이며, 테스트는 스텁 자식과 로컬 `http.server`만 쓴다 |
| 하위 도구 | 같은 모노레포의 `run-journal`·`budgetctl`·`circuit-guard`·`stream-guard`(선택). 최소 버전은 `doctor`가 `--version` 응답으로 검사 |

## 2. 아키텍처 개요

### 2.1 프로세스 경계

```text
                      cron / 작업 스케줄러 / cron-guard wrap
                                     │ argv
                                     ▼
 ┌─────────────────────── guarded-step run (어댑터 프로세스) ────────────────────────┐
 │ config.py → contract.py(상관 키) → runner.py(순서) → translate.py(번역) → stdout │
 └──┬───────────────┬────────────────┬──────────────────────┬────────────────────────┘
    │ (S) subprocess│                │                      │
    ▼               ▼                ▼                      ▼
 circuit-guard   run-journal      budgetctl          circuit-guard run --json -- \
 run --dry-run   step/fail/       status/gate/          python -m guarded_step _exec --ctx C
 (사전 조회)      complete         settle/void/ok/fail          │ (shim 프로세스)
    │               │                │                         ├─► run-journal intent (pure가 아니면)
    ▼               ▼                ▼                         └─► 실제 자식 명령
 circuit.db      journal.db       budget.db                          (또는 stream-guard fetch …)
 (breaker,       (runs, steps,    (reservations,                      │
  window_sample, intents,events)   cooldowns,                         ▼
  event_log)     + anchor          kill_switches)             logs/, GS_USAGE_OUT, GS_RESULT_OUT
                                                              stream/<R.S>/partial.json …

 모든 상태 파일은 하나의 상태 루트 GS_HOME 아래에 도구별로 따로 놓인다(§4.4).
```

### 2.2 왜 "어댑터 + 도구별 DB"인가 (한 프로세스·한 DB가 아닌 이유)

1. **DB 신원 검사가 공유를 거부한다.** `budgetctl`은 `application_id=0x42554354`·`user_version=1`·필수 표를 함께 확인해 다른 도구 DB를 `BC-S404`로 거절하고, README가 "`application_id=0`+`user_version=1`(예: run-journal 형식)은 남의 DB"라고 명시한다. 한 파일에 세 도구 표를 넣는 순간 하나 이상의 도구가 열기를 거부한다.
2. **각 도구의 무결성 장치가 파일 단위다.** run-journal의 해시 체인 + 외부 앵커, circuit-guard의 `doctor --fix`, budgetctl의 `integrity_check`는 모두 "이 파일은 내 것"을 전제로 한다.
3. **폴더 = 도구 원칙.** 라이브러리 import로 한 프로세스에 합치면 네 도구의 내부 API가 어댑터의 공개 계약이 된다. 그러면 도구 하나를 리팩터링할 때마다 어댑터가 깨진다. CLI·종료 코드·`--json`은 README에 고정된 공개 계약이다.
4. **실패 격리.** 하위 도구 하나가 예외로 죽어도 어댑터는 종료 코드로 받아 번역한다(P5 fail-closed). 같은 프로세스였다면 예외 처리 범위를 어댑터가 모두 떠안는다.

대가는 **상관 키가 세 파일에 걸친다**는 것이다(§4.4 백업 규칙, §8 에지케이스 E05·E06).

### 2.3 실패 전파 경로 (한 그림)

```text
단계          성공 시 다음         실패·거절 시 (하위 코드 → 블록 코드, 남기는 흔적)
─────────────────────────────────────────────────────────────────────────────────────────
P0 설정       P1                  설정 오류 → 1 (흔적 없음)
P1 사전조회   P2                  서킷 open/벌크헤드 → 20 HELD  | 킬·쿨다운 → 20 HELD  (흔적 없음)
                                  조회 실패(도구 없음·JSON 깨짐) → 2 (흔적 없음)
P2 선점       P3                  10→10 | 13→20 | 11·12·14·16→40 | 2→30 | 3·4·6·1→2 (흔적 없음)
                                  5(run 없음)→ start 후 1회 재시도
P3 게이트     P4                  D001~D004·5 → journal fail none --retryable → 20
                                  D005 → journal fail unknown → 40 | 1·2·6 → fail none --retryable → 2
P4 실행       P5                  circuit 3·4 → budget void + journal fail none --retryable → 20
 (shim:                           circuit 2·5 → budget fail(+settle) + journal fail none|unknown → 30
  intent→자식)                    circuit 6·기타 → 예약 유지 + journal fail unknown → 40
                                  shim의 intent 실패 → budget void + journal fail none → 2
P5 마무리     0 OK                budget ok/settle 실패 → 경고만(판정은 0 유지)
                                  journal complete 실패 → 40 (효과는 났는데 기록 실패)
```

## 3. 디렉터리 구조

```text
guarded-step/
├── README.md                    사용법·명령·종료 코드·한계 (다른 도구 README 형식)        ~200줄
├── guarded-step.json            기본 설정 예시(단계 2개: pure 수집·부작용 발송)          ~60줄
├── bin/
│   ├── guarded-step             POSIX 래퍼(python3 -m guarded_step "$@")                    ~10
│   └── guarded-step.cmd         Windows 래퍼(py -3 → python 폴백, 다른 도구와 동일)         ~15
├── guarded_step/
│   ├── __init__.py              __version__, 공개 진입 함수 run_step 재노출                  ~15
│   ├── __main__.py              python -m guarded_step                                        ~5
│   ├── cli.py                   argparse: run/status/doctor/selftest/replay, 출력·exit      ~180
│   ├── config.py                guarded-step.json 로드·검증(모르는 키 오류, NaN 거부)       ~220
│   ├── contract.py              상관 키 생성, env 계약, 결과 JSON 스키마 조립               ~140
│   ├── translate.py             번역 행렬(데이터 테이블) + 기본값 규칙                      ~170
│   ├── procs.py                 서브프로세스 실행: 타임아웃·출력 상한·env 화이트리스트·UTF-8 ~230
│   ├── tools.py                 도구 탐색(환경변수→옵션→형제 폴더→PATH), argv 조립          ~150
│   ├── runner.py                P0~P5 단계 순서, 분기, 마무리 호출                           ~330
│   ├── shim.py                  `_exec` 내부 명령: intent 예약 → 자식 실행 → child.json      ~160
│   ├── errors.py                GSError 계층, 블록 종료 코드 상수                            ~60
│   ├── doctor.py                D01~D14 진단                                                 ~180
│   └── selftest.py              가짜 도구로 S01~S12                                          ~200
├── tests/
│   ├── fakes/fake_tool.py       시나리오 JSON대로 exit·stdout을 내는 가짜 도구               ~120
│   ├── test_translate.py        행렬 전 칸 + 0~255 전수 속성 테스트                          ~200
│   ├── test_config.py           스키마·기본값·오류 코드                                      ~180
│   ├── test_contract.py         키 형식·길이·문자 제한                                       ~100
│   ├── test_procs.py            타임아웃·상한·인코딩·시그널                                  ~180
│   ├── test_shim.py             intent 순서·pure·재시도 중복 호출                            ~150
│   ├── test_runner_fake.py      가짜 도구 시나리오 20개                                      ~400
│   ├── test_integration_real.py 실제 도구 통합(형제 폴더)                                    ~350
│   └── test_cli_doctor.py       CLI 계약·doctor                                              ~150
├── docs/
│   ├── ARCHITECTURE.md          이 Plan §2·§5·§6의 구현 확정본                               ~200
│   └── UPSTREAM.md              하위 도구에서 발견한 동작·버그 기록(사실 2부터)               ~60
└── reports/
    └── timing.md                M4 측정 결과(단계당 오버헤드 p50·p95, OS별)
```

| 파일 | 왜 필요한가(한 줄) |
|---|---|
| `cli.py` | 사용자 계약(argv·stdout·exit)을 한곳에 모아 runner를 I/O에서 분리한다 |
| `config.py` | 단계 정의를 코드 밖으로 빼서 같은 스크립트가 여러 단계를 부를 수 있게 하고, circuit-guard처럼 모르는 키를 오류로 만든다(오타 방지) |
| `contract.py` | 상관 키 형식이 바뀌면 세 원장의 연결이 끊기므로 키 생성을 한 모듈에 고정한다 |
| `translate.py` | 번역 규칙을 if 사슬이 아니라 **데이터**로 두어 표(§5.3)와 코드가 1:1로 대조되게 한다 |
| `procs.py` | 하위 호출 9회가 같은 타임아웃·인코딩·env 규칙을 따르게 한다 |
| `tools.py` | 탐색 순서와 argv 조립을 runner에서 분리해 가짜 도구로 바꿔 끼울 수 있게 한다 |
| `runner.py` | 블록의 유일한 상태 기계. 불변식 3개는 여기서 지킨다 |
| `shim.py` | intent를 "circuit-guard가 실제로 자식을 띄운 뒤"에만 예약하기 위한 내부 진입점(§0 사실 2) |
| `errors.py` | 어댑터 자신의 오류를 블록 코드 1·2로만 내보내고 traceback을 막는다 |
| `doctor.py` | 무인 실행 전에 "도구가 있는가·DB가 내 것인가"를 확인한다. 하위 도구의 `doctor --json`을 호출해 DB를 직접 열지 않는다 |
| `selftest.py` | CI와 사용자가 네트워크·실제 DB 없이 계약을 확인한다(루트 CI 관례) |
| `fakes/fake_tool.py` | 하위 도구의 모든 종료 코드를 재현 가능한 입력으로 만든다 |
| `UPSTREAM.md` | "무수정" 계약 때문에 고치지 못한 하위 도구 동작의 기록처 |

**LOC 추정**: 패키지 약 2,040줄, 테스트 약 1,830줄. 설계서 §1 B1의 "어댑터 500~700 LOC"는 runner·translate·procs·shim 핵심(약 890줄)만 센 값이었다. doctor·selftest·config 검증을 넣으면 위와 같이 늘어난다. 2주 일정은 이 수치 기준이다.

## 4. 결합 방식 결정 (설계서 §4.1 Q1~Q8 답)

### 4.0 설계서 §4.1 질문 8개 — 답 한눈에

| Q | 질문(요약) | 결정 | 상세 |
|---|---|---|---|
| Q1 | 서브프로세스 vs import | **서브프로세스만.** import 0. 단계당 파이썬 기동 최대 10회를 측정하고 상한을 둔다 | §4.1 |
| Q2 | 도구 위치 해석 | **환경변수 → CLI 옵션(설정 파일 포함) → 모노레포 형제 폴더 → PATH**. `doctor`가 존재·버전·각 도구 `doctor`를 검사. 루트 README "하나만 받아 써도 된다"와의 관계는 §4.7 | §4.2·§4.3·§4.7 |
| Q3 | run-journal 계약 확인 | 코드 확인 완료: `step --json`은 `generation`·`lease_token`·`attempt`·`max_attempts`·`effect`·`intent_state`를 낸다. `fail --retryable`은 시도를 소모한다. intent가 열린 채 `fail --effect none`이면 VOID는 되지만 재시도 세대가 없다 → **intent를 shim으로 이동** | §0, §5.2, §6.4 |
| Q4 | DB 배치 | **상태 루트 `GS_HOME` 한 디렉터리에 도구별 파일 3개 + 스트림 폴더**. 모든 경로는 하위 도구에 명시 인자로 넘긴다. 백업·복원은 디렉터리 단위. 오라클·PC 실제 경로와 Litestream 사용 조건은 §4.7 | §4.4·§4.7 |
| Q5 | usage 없을 때 정산 | **즉시 정산하지 않고 TTL 만료 후 budgetctl의 reap(`settle_est`)에 맡긴다.** 예약 TTL = `max_elapsed + 120초` | §6.3 P5 |
| Q6 | effect 기본값 | 비-pure 단계의 실패는 **기본 `unknown`**. 자식이 `GS_RESULT_OUT`에 `"effect":"none"`을 쓰면 `none --retryable`. NEEDS_HUMAN 빈도 **상한 수치**와 `GS_RESULT_OUT` 엄격 형식은 §4.6 | §4.6, §5.5, §6.3 |
| Q7 | CI·selftest | selftest = **가짜 도구만**(외부 도구 무관하게 항상 실행). 실제 도구 통합은 unittest의 `test_integration_real`로 분리하고 CI에서는 `GUARDED_STEP_REQUIRE_TOOLS=1`로 **skip을 실패로** 바꾼다. 하위 4도구가 바뀌어도 guarded-step이 돌도록 의존 트리거 1블록 추가 | §4.5, §9.4, §9.5 |
| Q8 | Windows | SIGKILL 시나리오는 자식이 남긴 PID 파일로 `os.kill(pid, SIGTERM)`(Windows에서는 `TerminateProcess`, 코드 1)을 불러 shim의 자식만 죽여 대체한다. 판정은 종료 코드가 아니라 shim 마커·`child.json`으로 한다. circuit-guard가 이미 `taskkill /F /T`로 트리를 죽인다(`circuit_guard/runner.py`). 하위 출력은 UTF-8로 강제하고 cp949 폴백을 둔다. 경로·개행은 루트 `.gitattributes`와 `docs/WINDOWS.md` 규칙을 따른다 | §6.5, §8 E14·E15 |

### 4.1 서브프로세스 vs 라이브러리 import — **결정: 서브프로세스만**

**근거**

1. 설계서 P1·루트 README "도구끼리 코드를 공유하지 않는다". import하는 순간 `run_journal.journal.Journal.claim_step` 같은 **내부 시그니처**가 어댑터의 의존이 된다. CLI·`--json`·종료 코드는 각 README가 계약으로 고정한 표면이다.
2. 하위 도구는 전역 상태를 가진다. 예를 들어 circuit-guard의 `Guard`는 워커 풀을 `atexit`에서 정리하고, budgetctl은 stdout을 UTF-8로 재설정한다. 한 프로세스에 넣으면 이런 부작용이 섞인다.
3. 하위 도구의 예외·`sys.exit`·시그널 처리를 어댑터가 떠안지 않고, 종료 코드 하나로 받는다(fail-closed가 단순해짐).

**비용 — 단계당 파이썬 기동 횟수**(성공·비-pure·usage 보고 경로, 최대치)

| # | 호출 | 단계 |
|---:|---|---|
| 1 | `circuit-guard run --name B --dry-run --json -- <noop>` | P1 사전 조회 |
| 2 | `budgetctl --json status` | P1 사전 조회(킬·쿨다운) |
| 3 | `run-journal --json step …` | P2 선점 |
| 4 | `budgetctl --json gate …` | P3 게이트 |
| 5 | `circuit-guard run … --json -- python -m guarded_step _exec` | P4 실행 |
| 6 | shim 프로세스(`_exec`) | P4 |
| 7 | `run-journal --json intent …`(shim 안) | P4 |
| 8 | `budgetctl ok --job J` | P5 |
| 9 | `budgetctl settle RID --actual-usd …`(usage 있을 때) | P5 |
| 10 | `run-journal --json complete …` | P5 |

`run-journal start`는 `step`이 exit 5(run 없음)를 낼 때만 1회 추가한다(지연 시작). pure 단계는 7번이 빠진다.

**예상 지연**: agent-hooks README가 적은 파이썬 기동 40~120ms × 10 = **0.4~1.2초** + run-journal 기본 `--synchronous full`의 fsync. 무인 cron 단계(분 단위 주기, 외부 호출 자체가 초 단위)에서는 허용 가능하다고 판단한다. **판단 기준을 수치로 둔다**: 오라클 A1(확보 후)과 Windows PC에서 단계당 오버헤드 **p95 ≤ 3초**. 넘으면 ① `precheck: false`(1·2번 제거, 서킷 경쟁은 P4의 3·4가 흡수) ② `cooldown: false` 단계는 8번 생략 순으로 줄인다.

**측정 계획**: `run --timing`이면 결과 JSON에 `timings_ms: {"precheck_circuit": 83, …, "child": 1520, "overhead_total": 912}`를 넣는다. M4에서 OS 2종 × 경로 3종(OK·HELD·FAILED) × 50회를 돌려 `reports/timing.md`에 p50·p95를 남긴다. 측정값이 없으면 "허용 가능"을 주장하지 않는다.

**호출 형태**: 형제 폴더 도구는 `[sys.executable, "-m", "run_journal", …]`에 env `PYTHONPATH=<도구 폴더>`로 부른다. 각 도구 README의 "설치 없이 실행"(`PYTHONPATH=. python -m …`)과 같은 방식이다. PATH 도구는 `shutil.which` 결과 실행 파일을 그대로 부른다. `python -I`는 쓰지 않는다(`-I`는 `PYTHONPATH`를 무시해 형제 폴더 방식이 깨짐). 대신 env 화이트리스트로 오염을 막는다(§6.2).

### 4.2 도구 탐색 순서 — **결정: 환경변수 → CLI 옵션 → 형제 폴더 → PATH**

| 순위 | 출처 | 형식 | 예 |
|---:|---|---|---|
| 1 | 환경변수 | `GS_TOOL_RUN_JOURNAL`, `GS_TOOL_BUDGETCTL`, `GS_TOOL_CIRCUIT_GUARD`, `GS_TOOL_STREAM_GUARD` = 도구 **폴더** 또는 **실행 파일** 경로 | `GS_TOOL_BUDGETCTL=/opt/agent-toolkit/budgetctl` |
| 2 | CLI 옵션(설정 파일 `tools` 포함) | `--tool run-journal=PATH`(반복 가능). `--config`로 준 파일의 `tools` 객체는 이 순위에 속하고, 같은 도구에 CLI 옵션이 있으면 CLI 옵션이 이긴다 | `--tool circuit-guard=../circuit-guard` |
| 3 | 모노레포 형제 폴더 | `<guarded-step 폴더>/../<tool>/<pkg>/__init__.py`가 있으면 그 폴더 | `../run-journal/run_journal/` |
| 4 | PATH | `shutil.which("run-journal")` 등(각 도구 `bin/` 래퍼를 PATH에 둔 경우) | `/usr/local/bin/run-journal` |

- 경로가 **폴더**면 `<폴더>/<pkg>/__init__.py` 존재를 확인하고 `python -m <pkg>` + `PYTHONPATH=<폴더>`로 부른다. **파일**이면 실행 파일로 부른다(Windows에서 `.cmd`면 `cmd /c` 없이 `subprocess`에 리스트로 넘긴다. `shell=False` 유지).
- 순위 1·2에서 지정한 경로가 **존재하지 않으면 다음 순위로 넘어가지 않고** 오류(exit 1, `GS-U020`)를 낸다. 운영자가 명시한 경로가 조용히 다른 도구로 대체되는 것을 막는다.
- 결정된 출처는 매 실행 결과 JSON `tools.{name}.source`(`env`/`option`/`sibling`/`path`)와 `doctor`에 남는다.

### 4.3 `doctor` 검사 항목과 출력 형식

원칙: **다른 도구의 DB 파일을 guarded-step이 직접 열지 않는다**(P3). DB 신원·스키마(`application_id`·`user_version`·필수 표)는 각 도구의 `doctor`가 이미 검사하므로 그것을 호출해 결과를 옮겨 적는다.

| ID | 검사 | FAIL 조건 | 비고 |
|---|---|---|---|
| D01 | 파이썬 버전 | < 3.10 | |
| D02 | 설정 파일 로드·검증 | 스키마 오류 | §5.1 |
| D03 | `run-journal` 탐색 | 못 찾음 | 출처 표시 |
| D04 | `budgetctl` 탐색 | 못 찾음 | |
| D05 | `circuit-guard` 탐색 | 못 찾음 | |
| D06 | `stream-guard` 탐색 | `kind: "sse"` 단계가 있는데 못 찾음 | 없으면 SKIP |
| D07 | 버전 응답 | 10초 안에 응답 없음 또는 최소 버전 미만 | `run-journal --version`, `circuit-guard --version`, `budgetctl --json version`(→`{"version":"0.1.0"}`), `stream-guard --version`. 최소 버전 표는 `tools.py` 상수 |
| D08 | `run-journal --db <J> --json doctor` | exit ≠ 0 | 20개 점검(README) |
| D09 | `budgetctl --db <B> --json doctor` | exit 6 | `application_id`·`user_version=1`·필수 표·`journal_mode` 포함 |
| D10 | `circuit-guard doctor --json` (env `CIRCUIT_GUARD_DB=<C>`) | exit ≠ 0 | |
| D11 | `stream-guard doctor --state-dir <S>` | exit ≠ 0 | sse 단계 있을 때만 |
| D12 | `GS_HOME` 쓰기 가능, `tokens/`·`logs/` 권한 | 쓰기 불가 | POSIX 0700 시도, Windows는 WARN만 |
| D13 | 세 DB 경로가 **서로 다른 파일** | 같은 파일 2개 이상 | P3 위반 방지(`os.path.samefile`) |
| D14 | 설정 교차 검사 | 리스 TTL < `max_elapsed`+60, 예산 TTL 범위 밖(1~86400), 단가표에 없는 모델(`budgetctl --json price list`로 확인) | 모델 누락은 `BC-E201`로 실행 시 거절되므로 미리 FAIL |

출력: 텍스트는 `ID  STATUS  NAME  DETAIL` 한 줄씩, 마지막 줄 `doctor: OK|WARN n|FAIL n`. `--json`이면 `{"schema":"guarded-step.doctor/1","ok":false,"checks":[{"id":"D09","status":"FAIL","name":"budgetctl doctor","detail":"BC-S404 다른 도구의 SQLite DB","fix":"--db 경로를 확인"}]}`. 종료 코드: **0 OK · 10 WARN만 · 20 FAIL 1개 이상** · 1 사용법.

### 4.4 세 원장의 DB 배치 — **결정: `GS_HOME` 한 디렉터리, 도구별 파일**

```text
GS_HOME/                       기본: Linux $XDG_STATE_HOME/guarded-step (없으면 ~/.local/state/guarded-step)
│                              Windows %LOCALAPPDATA%\guarded-step, 재정의: --home 또는 GS_HOME
├── journal.db (+ -wal, -shm)  → run-journal --db
├── journal.anchor             → run-journal --anchor (해시 체인 외부 앵커)
├── budget.db  (+ -wal, -shm)  → budgetctl --db
├── circuit.db (+ -wal, -shm)  → env CIRCUIT_GUARD_DB (circuit-guard 우선순위: 플래그 > 환경변수 > 설정)
├── stream/                    → stream-guard --state-dir
├── tokens/<run>/<step>.g<gen> → run-journal --token-out (0600)
├── ctx/<run>/<step>.g<gen>.json   runner→shim 컨텍스트, shim→runner 결과(child.json)
└── logs/<run>/<step>.g<gen>.{out,err}  자식 출력(각 1 MiB 상한)
```

**왜 같은 디렉터리인가**: 세 파일은 상관 키(§5.2)로 묶인 **한 세트**다. 기본 경로(XDG·`~/.budgetctl/ledger.db`·circuit-guard 설정)가 제각각이면 백업·복원·디스크 이동 때 한 파일만 빠지는 사고가 쉽다. 같은 디렉터리여도 **파일은 분리**하므로 각 도구의 DB 신원 검사는 그대로 통과한다.

**왜 명시 인자인가**: 하위 도구가 각자 기본 경로를 쓰게 두면, 사용자가 같은 도구를 수동으로 부를 때 다른 원장을 보게 된다. guarded-step은 매 호출에 경로를 명시하고, `status`가 "수동으로 보려면 이 명령"(`run-journal --db … inspect …`)을 출력한다.

**백업·복원 규칙**

| 규칙 | 이유 |
|---|---|
| 백업 전 정지: 이 GS_HOME을 쓰는 cron을 끄거나 `budgetctl --db … kill --scope global --reason backup` 후 리스 만료(최대 `max_elapsed+60초`)를 기다린다 | WAL 파일이 진행 중이면 세 파일의 시점이 어긋난다 |
| 디렉터리 **통째로** 복사(`-wal`·`-shm`·`journal.anchor` 포함) | 앵커가 빠지면 run-journal이 체인 재작성으로 본다(README 최근 수정 `W014`) |
| **한 파일만 복원 금지** | 아래 모순 표 |
| 복원 후 `guarded-step doctor` → `run-journal inspect --uncertain` 순으로 확인 | |

**한 파일만 복원하면 생기는 모순**

| 복원한 것 | 모순 | guarded-step의 동작 | 남는 위험 |
|---|---|---|---|
| `journal.db`만(과거 시점) | 이미 완료된 단계가 PENDING으로 돌아감. 같은 세대의 `idem_key`는 budget에 `settled`로 남음 | P3 게이트가 `BC-D005` → **40 NEEDS_HUMAN**, 자식 미실행(§5.3) | 그 단계가 usage 없이 끝나 예약이 아직 `reserved`였다면 D005가 아니라 같은 예약 ID가 돌아온다(멱등 적중 `idempotent_hit:true`) → runner는 **`idempotent_hit`이면 40**으로 처리(§6.3 P3) |
| `budget.db`만(과거 시점) | 지출 기록이 사라져 한도가 실제보다 여유 | 중복 실행은 journal이 막음(10 SKIPPED) | 그 창(일·월)이 끝날 때까지 **한도 초과 가능**. 복원 후 그 창의 한도를 임시로 낮추라는 안내를 `doctor` WARN으로 표시할 근거는 없다(파일 시점을 모름) → README 운영 절차로만 명시 |
| `circuit.db`만 | 서킷 상태가 과거로 돌아감 | 실패율을 다시 학습 | 이미 죽은 다운스트림을 몇 번 더 두드림(최대 창 크기만큼). 무해에 가깝다 |

### 4.5 CI 연결 (Q7 요약 — 상세는 §9.4·§9.5)

- 루트 `ci.yml` 도구 목록에 `guarded-step` 1행. 명령: `python -m unittest discover -s tests` + `python -m guarded_step selftest` + `python -m guarded_step doctor --json`(형제 폴더 도구 기준).
- **의존 트리거 1블록**: 변경 경로가 `run-journal/`·`budgetctl/`·`circuit-guard/`·`stream-guard/`이면 `guarded-step`도 매트릭스에 넣는다. 하위 도구의 CLI 계약이 바뀌었을 때 어댑터가 깨지는 것을 같은 PR에서 잡기 위함이다.
- `test_integration_real`은 형제 폴더가 없으면 skip하지만, CI는 `GUARDED_STEP_REQUIRE_TOOLS=1`을 주어 **skip을 실패로** 만든다. 조용한 skip이 "통과"로 보이는 것을 막는다(output-guard `W2_NOTHING_CHECKED`와 같은 원리).

### 4.6 NEEDS_HUMAN 빈도 상한과 `GS_RESULT_OUT` 형식 (Q6 보강)

`unknown` 기본값은 안전하지만 사람 일감을 만든다. 일감이 쌓이면 아무도 안 본다(unattended-run-recovery "네 가지만 울리게"). 그래서 **상한을 숫자로 두고 넘으면 `status`가 경보를 낸다**. 경보는 판정을 바꾸지 않는다(사람에게 "이 단계는 `pure`나 `effect:none` 신고가 필요하다"는 신호일 뿐).

| ID | 경보 조건(`status --since 7d` 기본 창, `verdict.json` 집계) | 의미 | 권장 조치(경보 문구에 그대로) |
|---|---|---|---|
| `GS-A001` | 한 단계의 NEEDS_HUMAN이 창 안에서 **2건 이상** | "같은 방법 2회 실패 → 정지 + 알림" 규칙의 단계 단위 적용 | 자식이 외부 호출 전에 판단 가능한 실패를 `{"effect":"none"}`으로 신고하도록 수정, 또는 그 단계가 실제로 pure면 `pure: true` |
| `GS-A002` | 전체 실행 대비 NEEDS_HUMAN 비율 **> 10%**(분모 20건 미만이면 계산하지 않음 — 서킷의 최소 호출 수와 같은 이유) | 사람 처리량을 넘을 위험 | 단계별 내역(`status --json` `counts`)으로 원인 단계를 찾음 |
| `GS-A003` | 한 단계의 HELD가 창 안에서 **연속 12건 이상**이고 OK 0건 | 서킷·예산이 장기간 막고 있음(조용한 0건) | `circuit-guard status`·`budgetctl status` 확인 |
| `GS-A004` | 한 단계가 DEAD_LETTER(§8 E04) | 시도 소진 | `run-journal recover` |

- `status`의 종료 코드는 §7.2 그대로(40 > 20 > 0)이고, 경보는 `alerts[]`와 텍스트 출력 맨 아래 `alerts: GS-A001 send_mail(2), …` 한 줄로만 나온다. 임계값은 설정 `status.alert_needs_human_per_step`(기본 2)·`status.alert_needs_human_ratio`(기본 0.10)·`status.alert_held_streak`(기본 12)로 바꿀 수 있다(§5.1 표에 추가하는 키 3개, 모르는 키 오류 규칙은 그대로).

**`GS_RESULT_OUT` 엄격 형식**

| 항목 | 규칙 | 위반 시 |
|---|---|---|
| 크기 | 64 KiB 이하 | 파일 없음으로 취급 + `GS-W021` |
| 형식 | JSON 객체 하나(UTF-8, BOM 허용) | 파일 없음으로 취급 + `GS-W021` |
| `effect` | `"applied"` 또는 `"none"`만. 대소문자 구분 | 키 없음으로 취급 + `GS-W022`. **절대 `none`으로 추정하지 않는다** |
| `ref` | 문자열, 1~200자, 제어문자 없음 | `ref` 생략 + `GS-W023`(run-journal `--ref`에 넘기지 않음) |
| 그 밖의 키 | 무시(자식 쪽 확장 여지). 결과 JSON `child.result_extra_keys`에 이름만 기록 | — |
| 성공(circuit 0)인데 `effect:"none"` | `complete --effect none`(비-pure 단계에서도 허용 — run-journal `complete`가 `none|applied`를 받음, `journal.py` 981행) | — |
| 실패(circuit 2·5)인데 `effect:"applied"` | `fail --effect applied`(재시도 없음 — 이미 효과가 났다) → 블록 30 | — |

### 4.7 도구 독립성과 실제 배치 경로 (Q2·Q4 보강)

**"하나만 받아 써도 된다"(루트 README)와의 관계.** 그 문장은 **13개 도구 각각**의 성질이다. guarded-step은 14번째 도구가 아니라 **블록**이고, 블록은 정의상 하위 도구 3개(+선택 1)를 요구한다. 그래서 규칙을 이렇게 나눈다.

| 규칙 | 내용 |
|---|---|
| 하위 도구 쪽 | 여전히 단독 사용 가능. guarded-step이 생겼다고 run-journal·budgetctl·circuit-guard README에 의존 문구를 넣지 않는다(§1.3 무수정) |
| guarded-step 쪽 | README 첫 화면에 "필요한 도구 3개 + 선택 1개"와 탐색 순서(§4.2)를 적는다. 하나라도 없으면 `run`은 시작하지 않고 `GS-T001`(exit 2, 흔적 없음), `doctor`는 D03~D05 FAIL |
| 부분 사용 | `budget: null` 단계는 budgetctl 없이도 돈다 — 탐색은 **설정에 budget 단계가 하나라도 있을 때만** budgetctl을 필수로 본다. stream-guard는 `kind: "sse"` 단계가 있을 때만. run-journal·circuit-guard는 항상 필수(불변식 ①②의 근거이므로) |
| 따로 받기 | 모노레포를 받지 않은 사용자는 각 도구 폴더를 따로 받아 `GS_TOOL_*`로 가리킨다. 이 경로는 `test_cli_doctor.test_env_tool_paths_outside_repo`가 임시 디렉터리에 도구 폴더를 복사해 확인한다 |

**OS별 실제 경로(기본값, `--home`·`GS_HOME`으로 재정의)**

| 환경 | `GS_HOME` | 백업 대상 | 비고 |
|---|---|---|---|
| 오라클 A1(Ubuntu 24.04, 미확보) | `/home/ubuntu/.local/state/guarded-step` | 디렉터리 전체 | systemd timer나 cron 사용자와 같은 계정. root cron이면 `/root/...`가 되므로 **설정 `home`을 명시**하라고 README에 적는다 |
| Windows PC | `%LOCALAPPDATA%\guarded-step` | 디렉터리 전체 | OneDrive 동기화 폴더 밖(SQLite WAL과 동기화 클라이언트의 파일 잠금 충돌을 피함). `doctor` D12가 경로에 `OneDrive`가 들어 있으면 WARN |
| CI | `$RUNNER_TEMP/gs-home` | 없음 | 매 job 새 디렉터리 |

**Litestream(외부 도구) 사용 조건.** Litestream은 **파일마다 따로·비동기로** WAL을 복제한다. 그래서 세 DB를 각각 복제하면 복원 시점이 파일마다 몇 초씩 어긋나고, 이는 §4.4 "한 파일만 복원"의 약한 형태다. 결정: ① 기본 백업은 §4.4의 "정지 후 디렉터리 복사"(하루 1회, 무인 작업이 없는 시각). ② Litestream을 쓰려면 세 파일을 **같은 시각으로 복원**(`-timestamp` 같은 값)하고, 복원 직후 `guarded-step doctor` → `run-journal inspect --uncertain`을 반드시 돈다. 남는 어긋남(수 초)은 §4.4 모순 표의 안전한 쪽(40 또는 10)으로 떨어진다는 것을 §8 E05·E06이 테스트로 고정한다. ③ `journal.anchor`는 Litestream 대상이 아니므로(SQLite가 아님) 별도 복사가 필요하다 — README 운영 절차에 적는다.

## 5. 데이터 모델과 계약

### 5.1 설정 파일 `guarded-step.json`

```json
{
  "version": 1,
  "home": null,
  "tools": {
    "run-journal": null,
    "budgetctl": null,
    "circuit-guard": null,
    "stream-guard": null
  },
  "defaults": {
    "timeout": 10.0,
    "max_elapsed": 30.0,
    "retry": 1,
    "idempotent": false,
    "pure": false,
    "max_attempts": 3,
    "precheck": true,
    "lease_margin_s": 60,
    "budget_ttl_margin_s": 120,
    "cooldown": {"threshold": 3, "cooldown_sec": 600},
    "log_limit_bytes": 1048576,
    "subprocess_timeout_s": 30
  },
  "steps": {
    "fetch_feed": {
      "breaker": "rss_feed_a",
      "pure": true,
      "timeout": 10,
      "max_elapsed": 25,
      "retry": 2,
      "idempotent": true,
      "budget": null
    },
    "summarize": {
      "kind": "sse",
      "breaker": "llm_haiku",
      "pure": true,
      "max_elapsed": 120,
      "budget": {"job": "daily-digest", "model": "claude-3-5-haiku", "est_usd": "0.02"},
      "sse": {
        "url": "https://api.example.invalid/v1/messages",
        "method": "POST",
        "headers_env": {"x-api-key": "ANTHROPIC_API_KEY"},
        "data_file": "requests/summarize.json",
        "text_path": "delta.text",
        "require_done": true
      }
    },
    "send_mail": {
      "breaker": "gmail_api",
      "pure": false,
      "timeout": 15,
      "max_elapsed": 40,
      "retry": 1,
      "max_attempts": 2,
      "budget": null,
      "key_input_required": true
    }
  }
}
```

| 경로 | 타입 | 기본값 | 의미·검증 |
|---|---|---|---|
| `version` | int | 필수 `1` | 다른 값이면 `GS-E101` |
| `home` | str/null | null → `GS_HOME` 환경변수 → OS 기본 | 상태 루트(§4.4) |
| `tools.<name>` | str/null | null | 탐색 순위 2(§4.2). 경로가 없으면 오류(다음 순위로 넘어가지 않음) |
| `defaults.timeout` | float > 0 | 10.0 | circuit-guard `--timeout`(한 번 시도의 상한, 초). NaN·Infinity 거부(circuit-guard 최근 수정과 같은 이유) |
| `defaults.max_elapsed` | float > 0 | 30.0 | circuit-guard `--max-elapsed`(재시도 포함 전체 상한) |
| `defaults.retry` | int 1~5 | 1 | circuit-guard `--retry`. 2 이상이면 `idempotent: true` 필수(circuit-guard 규칙과 같게 설정 단계에서 거부) |
| `defaults.idempotent` | bool | false | circuit-guard `--idempotent` |
| `defaults.pure` | bool | false | run-journal `step --pure`. true면 intent 생략, 실패 effect 기본 `none` |
| `defaults.max_attempts` | int 1~20 | 3 | run-journal `step --max-attempts`(run-journal 범위 1~20, `RJ-E107`). 기본 2가 아닌 3인 이유: HELD 경쟁 경로(§0 사실 1)가 시도를 1회 소모할 수 있음 |
| `defaults.precheck` | bool | true | P1 사전 조회 사용 여부(§4.1 지연 절감 옵션) |
| `defaults.lease_margin_s` | int ≥ 10 | 60 | run-journal 리스 TTL = `max_elapsed + lease_margin_s`. 리스가 실행 중 만료되면 단계가 TIMED_OUT이 되고 늦은 `complete`는 13으로 거절된다(→ 40, §8 E09) |
| `defaults.budget_ttl_margin_s` | int ≥ 10 | 120 | budgetctl 예약 TTL = `max_elapsed + margin`, 1~86400으로 잘라 검증(`BC-U005`) |
| `defaults.cooldown` | obj/null | `{3, 600}` | 실패 시 `budgetctl fail --threshold --cooldown-sec`. null이면 `fail`·`ok` 호출 생략 |
| `defaults.log_limit_bytes` | int | 1 MiB | 자식 stdout/stderr 각각의 파일 상한 |
| `defaults.subprocess_timeout_s` | float | 30 | 하위 **도구** 호출 하나의 상한(자식 명령 제외) |
| `steps.<id>` | obj | — | 키가 곧 `step_id`. 위 `defaults` 키를 모두 덮어쓸 수 있음 |
| `steps.<id>.breaker` | str | 필수 | circuit-guard `--name` |
| `steps.<id>.kind` | `"cmd"`/`"sse"` | `"cmd"` | `sse`면 argv 대신 `sse` 객체로 stream-guard 명령을 조립 |
| `steps.<id>.budget` | obj/null | null | null이면 P1 budget 조회·P3·P5 budget 호출을 모두 생략 |
| `steps.<id>.budget.job` / `.model` / `.est_usd` | str / str / 십진 문자열 | 필수 | budgetctl `gate --job --model --est-usd`. `est_usd`는 **문자열만**(budgetctl이 float를 거절하는 것과 같은 이유) |
| `steps.<id>.key_input_required` | bool | false | true면 `--key-input` 없는 호출을 `GS-U011`로 거부(부작용 단계에서 입력 해시 없이 돌리는 실수 방지) |
| `steps.<id>.sse.*` | obj | — | `url`·`method`·`headers_env`(헤더 이름 → **환경변수 이름**, 값은 설정에 쓰지 않음)·`data_file`·`text_path`·`require_done` |
| `status.alert_needs_human_per_step` / `.alert_needs_human_ratio` / `.alert_held_streak` | int / float 0~1 / int | 2 / 0.10 / 12 | `status` 경보 임계값(§4.6). 판정에는 영향 없음 |

모르는 키는 오류(`GS-E102`, 오타 방지 — circuit-guard `CG-E101`과 같은 정책).

### 5.2 상관 키 규칙

| 키 | 형식 | 만드는 곳 | 흘리는 곳(도구·인자) |
|---|---|---|---|
| `run_id` | 호출자 `--run`. `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`(권장 `<job>-<YYYYMMDD>`) | 호출자 | run-journal `--run`, budgetctl `--session`, 아래 키들의 접두 |
| `step_id` | 설정의 단계 키, 같은 정규식 | 설정 | run-journal `--step` |
| `journal_key` | `--key-input` 있으면 run-journal이 계산한 `sha256:<hex>`(파일 바이트), 없으면 `gs:<run>/<step>` | run-journal(`_key_from`) / contract.py | run-journal `step --key-input` 또는 `--key` |
| `generation` | 정수 ≥ 1 | run-journal `step --json`의 `generation` | 아래 `idem_key`, 토큰 파일 이름, ctx·log 경로 |
| `lease_token` | 32 hex | run-journal `step --json`의 `lease_token`(+ `--token-out` 파일) | run-journal `intent`·`complete`·`fail --token` |
| `external_key` | `gs/<run>/<step>` — **세대와 무관하게 고정** | contract.py | run-journal `intent --external-key`, 자식 env `GS_EXTERNAL_KEY`(공급자 멱등 키) |
| `idem_key` | `gs/<run>/<step>/g<generation>` — **세대마다 다름** | contract.py | budgetctl `gate --idem-key` |
| `breaker` | 설정 `breaker` | 설정 | circuit-guard `--name` |
| `stream_run_id` | `<run>.<step>` | contract.py | stream-guard `--run-id`(디렉터리가 있으면 `--resume`) |

- **왜 `external_key`는 고정이고 `idem_key`는 세대별인가**: 외부 공급자 쪽 중복 제거는 재시도 세대를 가로질러야 한다(1세대가 보냈는데 기록만 실패한 경우 2세대 발송을 공급자가 흡수). 예산 예약은 세대마다 새로 잡아야 한다. 고정 키를 쓰면 1세대의 `settled` 키 때문에 2세대가 `BC-D005`로 영원히 거절된다.
- **세대가 늘어나는 조건**(run-journal 코드 기준): ① `fail --retryable`이고 `attempt < max_attempts`이며 열린 intent(`INTENT`/`CONFIRMED`)가 없을 때(`fail()` 1130~1140행) ② 현재 세대가 FAILED/TIMED_OUT이고 effect가 NONE인데 **다른 `journal_key`**로 `step`을 부를 때(`claim_step` 432~452행, 입력 변경 재큐) ③ 운영자의 `run-journal recover --requeue`. 리스 만료는 세대를 늘리지 않고 TIMED_OUT으로 만든다(`_expire_lease`). 이때 비-pure이고 intent가 없으면 `may_have_run=1`(M-1)이라 다음 `step`은 14다.
- **길이 상한(코드 확인 완료)**: run-journal은 id를 `RUN_ID_RE = ^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$`(`journal.py` 24행, 위반 `RJ-E102`)로, 멱등 키를 **128자 이하·제어문자 금지**(`_check_key` 115~121행, 위반 `RJ-E103`)로 검증한다. 위 `run_id`·`step_id` 정규식(64자, `._-`)은 그 부분집합이다. 그러나 `gs:<run>/<step>`은 최대 3+64+1+64 = **132자**라 128을 넘을 수 있다 → `contract.make_ids`는 `len(run_id) + len(step_id) ≤ 120`을 강제하고 위반은 `GS-U013`(exit 1, 흔적 없음, §8 E20). budgetctl `--idem-key`와 stream-guard `--run-id`의 상한은 아직 읽지 않았다(§12 U02).

### 5.3 종료 코드 번역 행렬

블록 코드: **0** OK · **10** SKIPPED · **20** HELD(자식 미실행) · **30** FAILED(실행했고 실패) · **40** NEEDS_HUMAN · **1** 사용법·설정 · **2** 내부·판정 불가(자식 미실행이 확실할 때만). 하위 코드의 정본은 각 도구의 `errors.py`(run-journal `EXIT_NAMES`, budgetctl `EXIT_*`, circuit-guard 예외 클래스의 `exit_code`, stream-guard `EXIT_*`)다.

**(a) run-journal `step` (P2 선점)**

| rj | 이름(`EXIT_NAMES`) | 블록 | 이유 / 함께 하는 일 |
|---:|---|---:|---|
| 0 | OK(claimed) | → P3 | 리스·토큰·세대 획득 |
| 1 | USAGE | 1 | id·키 형식 오류는 설정·호출 문제 |
| 2 | STEP_FAILED | 30 | 같은 키의 FAILED 세대(재시도 없음). 새 입력(`--key-input`)이나 `recover`가 필요 |
| 3 | STORE_UNKNOWN | 2 | 커밋 여부를 모름 → 리스를 가졌는지 모르므로 자식을 부르지 않는다 |
| 4 | INTEGRITY | 2 | 체인·앵커 손상. `run-journal doctor`로 |
| 5 | NOT_FOUND | (재시도) | run 없음 → `start --run R --steps <설정의 단계 목록>` 후 1회 재시도. 두 번째도 5면 2 |
| 6 | INTERNAL | 2 | |
| 10 | ALREADY_DONE | 10 | 같은 키로 COMPLETED |
| 11 | WAITING_APPROVAL | 40 | 이 블록은 승인을 요청하지 않지만 다른 경로(B7·운영자)가 건 승인 대기를 존중 |
| 12 | NOT_APPROVED | 40 | 거절·취소 |
| 13 | FENCED | 20 | 다른 워커가 리스 보유 — 다음 주기 |
| 14 | NEEDS_RESOLUTION | 40 | 결과 모름·DEAD_LETTER — **자동 재실행 금지** |
| 15 | DUPLICATE_DECISION | 2 | `step`에서는 나오지 않아야 함 |
| 16 | KEY_MISMATCH | 40 | 같은 단계에 다른 입력. 새 `step_id`가 필요한지 사람이 판단 |
| 17 | DIGEST_MISMATCH | 2 | `step`에서는 나오지 않아야 함 |
| 그 밖 | — | 2 | 리스를 확실히 못 얻었으므로 자식 미실행 |

**(b) run-journal 마무리 호출(`intent`·`complete`·`fail`)**

| 호출 | rj 0 | rj ≠ 0 |
|---|---|---|
| `intent`(shim 안, 자식 실행 **전**) | 자식 실행 | shim이 자식을 띄우지 않고 `child.json.phase="intent_failed"` → 블록 **2**(rj 14면 **40**) |
| `complete`(P5) | 판정 유지 | **40** — 효과는 났는데 기록 실패. 다음 `step`이 14를 낼 것이므로 사람이 `recover --effect applied` |
| `fail`(어느 경로든) | 판정 유지 | **40** — 결과를 원장에 남기지 못함(rj 13 FENCED 포함) |

**(c) budgetctl**

| 호출 | bc | 코드(`BC-…`) | 블록 | 이유 / 함께 하는 일 |
|---|---:|---|---:|---|
| `status`(P1) | 0 | — | → P2 또는 20 | JSON에서 `global`·`job:<job>`·`model:<model>`·`session:<run>` 킬, 이 job의 활성 쿨다운이 있으면 20 |
| `status` | 5 | S500·S501 | 20 | 예산을 확인할 수 없으면 부르지 않는다(fail-closed, 자식 미실행) |
| `status` | 6 | S404·S502·S504 | 2 | 원장 신원·권한·손상 |
| `status` | 1·2·그 밖 | — | 2 | |
| `gate`(P3) | 0 | `idempotent_hit:false` | → P4 | 예약 ID 확보 |
| `gate` | 0 | `idempotent_hit:true` | 40 | 같은 세대에 이미 살아 있는 예약 = journal이 과거로 복원됐거나 다른 프로세스가 같은 세대를 진행 중(§4.4 모순 표). journal `fail --effect unknown` |
| `gate` | 3 | D001 킬 · D002 쿨다운 · D003 금액 · D004 호출 수 | 20 | journal `fail --effect none --retryable --code BC-D00x`(시도 1회 소모, §0 사실 1) |
| `gate` | 3 | D005 이미 정산된 멱등키 | 40 | 같은 세대가 이미 돈을 썼다 = 이미 실행됐을 수 있음. journal `fail --effect unknown` |
| `gate` | 1 | U*·E1*·E2*(예: E201 단가표에 없는 모델) | 1 | 설정 오류. journal `fail --effect none --retryable` |
| `gate` | 2 | X001 | 2 | journal `fail --effect none --retryable` |
| `gate` | 4 | 예약 오류 | 2 | gate에서는 예상 밖. 같은 처리 |
| `gate` | 5 | S500·S501·S503 | 20 | 락 경합·스키마 버전 — 부르지 않음. journal `fail --effect none --retryable` |
| `gate` | 6 | S404·S502·S504 | 2 | journal `fail --effect none --retryable` |
| `gate` | 그 밖 | — | 2 | 같은 처리 |
| `ok`·`fail`·`settle`·`void`(P5·정리) | ≠ 0 | — | 판정 유지 | 결과 JSON `warnings`에 `GS-W03x`로 기록. 예산 기록 실패가 실행 판정을 바꾸지 않는다(이미 일어난 일) |

**(d) circuit-guard**

| 호출 | cg | 예외 클래스 | 블록 | 이유 / 함께 하는 일 |
|---|---:|---|---:|---|
| `run --dry-run`(P1) | 0 | — | → 다음 | closed 또는 half-open 시도 가능 |
| `run --dry-run` | 3 | CircuitOpenError | 20 | 원장 무접촉 |
| `run --dry-run` | 4 | BulkheadFullError | 20 | 원장 무접촉 |
| `run --dry-run` | 1 | ConfigError·UsageError·NameError_ | 1 | 서킷 이름·설정 오류 |
| `run --dry-run` | 6·7·그 밖 | StoreError·UnknownStateError / InternalError | 2 | 판정 불가 — 부르지 않는다 |
| `run`(P4) | 0 | — | 0 경로 | `child.json` 필수. 없으면 40(성공 응답인데 shim 흔적 없음 = 모순) |
| `run` | 2 | CallFailedError | 30 | 불렀고 실패. effect: pure/자식 선언 none → `none --retryable`, 그 외 `unknown`. budget `fail` + usage 있으면 `settle` |
| `run` | 5 | CallTimeoutError | 30 | 위와 같음. 재시도 중 서킷이 열려 멈춘 실행도 2/5로 나온다(README `CG-W019`) |
| `run` | 3 | CircuitOpenError | 20 | 자식을 띄우지 않았다 → intent 없음 → budget `void` + journal `fail --effect none --retryable` |
| `run` | 4 | BulkheadFullError | 20 | 위와 같음 |
| `run` | 1 | ConfigError·UsageError | 2 | 호출 전 거부. shim 마커가 없음을 확인하고 budget `void` + journal `fail none --retryable` |
| `run` | 6 | StoreError·UnknownStateError | 2 또는 40 | **shim 시작 마커가 없고** JSON `called:false`면 2(void + fail none). 그 밖은 40(예약 유지, journal `fail --effect unknown`) |
| `run` | 7 | InternalError | 2 또는 40 | 6과 같은 규칙 |
| `run` | 130·그 밖 | — | 2 또는 40 | 6과 같은 규칙 |

**(e) stream-guard (`kind: "sse"` 단계에서 shim의 자식, `child.json.child_exit`)**

circuit-guard는 stream-guard의 0 아닌 종료를 "자식 비정상"으로 보고 2를(데드라인이면 5를) 낸다. 블록 판정 클래스(30 등)는 (d)가 정하고, (e)는 **재시도 가능 여부와 사유 코드**를 정한다.

| sg | `errors.py` 이름 | 블록 | 재시도(`--retryable`) | 이유 |
|---:|---|---:|---|---|
| 0 | EXIT_OK | 0 | — | `complete=true` |
| 2 | EXIT_EOF | 30 | 예 | `[DONE]` 없는 EOF·미완성 꼬리. 다음 세대가 같은 `stream_run_id`로 `--resume` |
| 3 | EXIT_TRANSPORT | 30 | 예 | 연결·HTTP 오류(4xx는 429만 stream-guard가 재연결) |
| 4 | EXIT_CANCELLED | 30 | 예 | circuit-guard 타임아웃의 SIGTERM이 전파된 경우 포함. 도착분은 저장됨 |
| 5 | EXIT_DEADLINE | 30 | 예 | |
| 6 | EXIT_PARTIAL_JSON | 30 | **아니오** | `SG-J002/J003/J004`(텍스트 경로 전량 미스 등) — 형식 문제라 재시도해도 같다 |
| 7 | EXIT_STORE | 2 | 아니오 | run-id 재사용·resume 대상 없음·fingerprint 불일치 — 설정·상태 문제 |
| 1 | EXIT_USAGE | 2 | 아니오 | 조립한 인자 오류 = guarded-step 버그 |
| 9 | EXIT_INTERNAL | 2 | 아니오 | |
| 10 | EXIT_PROTOCOL | 30 | 아니오 | 이벤트 상한·디코딩 상한 |
| 130 | EXIT_SIGINT | 30 | 예 | 중단. SSE 단계는 pure이므로 effect none |
| 그 밖 | — | 30 | 아니오 | 불렀으므로 2가 아니라 30, pure라 40이 아님 |

`kind: "sse"`는 **`pure: true`만 허용**한다(설정 검증 `GS-E120`). LLM 스트림 호출의 부작용은 비용뿐이고, 비용은 budgetctl이 따로 기록하기 때문이다. 외부 효과가 있는 SSE 호출은 `kind: "cmd"`로 감싸 직접 책임진다.

**보장 규칙(코드로 강제)**: `translate.py`는 위 표에 없는 (호출, 코드) 조합을 받으면 "자식이 시작됐을 가능성"(shim 시작 마커 존재)이 있을 때 **40**, 없을 때 **2**를 돌려준다. 어떤 경로에서도 표에 없는 조합이 0·10·20을 내지 않는다(§6.2 속성 테스트).

### 5.4 출력 계약

**`--json`(한 줄, 키 정렬)**

```json
{
  "schema": "guarded-step.run/1",
  "verdict": "OK",
  "exit": 0,
  "run": "daily-mail-20261212",
  "step": "send_mail",
  "generation": 1,
  "attempt": 1,
  "journal_key": "sha256:9f1c…",
  "external_key": "gs/daily-mail-20261212/send_mail",
  "idem_key": null,
  "reservation_id": null,
  "breaker": "gmail_api",
  "effect": "applied",
  "ref": "msg-18c2…",
  "reason": "ok",
  "sub": {
    "precheck_circuit": {"exit": 0, "state": "closed"},
    "precheck_budget": null,
    "journal_step": {"exit": 0, "outcome": "claimed"},
    "budget_gate": null,
    "circuit_run": {"exit": 0, "called": true},
    "child": {"exit": 0, "signal": null, "phase": "done", "usage_usd": null},
    "journal_finish": {"cmd": "complete", "exit": 0},
    "budget_finish": []
  },
  "tools": {"run-journal": {"source": "sibling", "version": "…"}},
  "logs": {"stdout": "…/logs/daily-mail-20261212/send_mail.g1.out", "stderr": "…err"},
  "warnings": [],
  "timings_ms": null
}
```

- `verdict` ∈ `OK`/`SKIPPED`/`HELD`/`FAILED`/`NEEDS_HUMAN`/`USAGE`/`ERROR`, `exit`는 블록 코드.
- 실행하지 않은 하위 단계는 `null`. 하위 도구의 stdout 원문은 넣지 않는다(크기·민감 정보). 오류 코드와 핵심 필드만 옮긴다.
- **사람용 텍스트**(기본):

```text
OK       daily-mail-20261212/send_mail  g1  applied  ref=msg-18c2…  (2.41s, overhead 0.88s)
HELD     morning-radar-20261212/fetch_feed  circuit rss_feed_a open (retry in 41s) — 자식 미실행
NEEDS    daily-mail-20261212/send_mail  g1  결과 모름(intent 예약 후 자식 SIGKILL)
         확인: run-journal --db ~/.local/state/guarded-step/journal.db inspect daily-mail-20261212 --step send_mail
         정리: run-journal --db … recover --run daily-mail-20261212 --step send_mail --effect none|applied
```

stdout은 결과만, 진단·경고는 stderr(다른 도구와 같은 관례). 자식의 출력은 stdout에 섞지 않고 `logs/`로만 보낸다(`--tee`를 주면 stderr로도 흘림).

### 5.5 자식에게 넘기는 env 5개

| 변수 | 값 | 자식의 의무 |
|---|---|---|
| `GS_RUN` | `run_id` | 로그 상관용(의무 없음) |
| `GS_STEP` | `step_id` | 로그 상관용(의무 없음) |
| `GS_EXTERNAL_KEY` | `gs/<run>/<step>` | 외부 API에 **멱등 키로 전달**(예: 메일 API `Idempotency-Key` 헤더, 결제 `idempotency_key`). 공급자가 지원하지 않으면 자식이 자기 쪽 중복 확인 키로 사용 |
| `GS_USAGE_OUT` | `GS_HOME/ctx/<run>/<step>.g<gen>.usage.jsonl` | 과금 호출마다 `{"actual_usd":"0.0123"}` 한 줄 **append**(circuit-guard 재시도로 여러 번 실행될 수 있음). 금액은 **문자열 십진수** |
| `GS_RESULT_OUT` | `GS_HOME/ctx/<run>/<step>.g<gen>.result.json` | 성공 시 `{"ref":"<공급자 ID>","effect":"applied"}`, 아무 효과도 안 냈으면 `{"effect":"none"}`. 원자적 쓰기(임시 파일 → rename) 권장 |

**강제할 수 없는 한계(문서에 그대로 적는다)**

1. 자식이 `GS_EXTERNAL_KEY`를 공급자에 넘겼는지 guarded-step은 확인할 수 없다. 넘기지 않으면 "결과 모름(40)" 이후 사람이 공급자 콘솔에서 직접 확인해야 한다.
2. `GS_USAGE_OUT`을 쓰지 않거나 과소 보고하면 예산은 추정액(`settle_est`)으로 잡히고, 과소 보고는 budgetctl `drift`로만 사후에 드러난다(budgetctl README "협조적 신뢰 모델").
3. `GS_RESULT_OUT`의 `"effect":"none"`은 **자식의 자기 신고**다. 거짓 신고(실제로는 보냈는데 none)는 재시도 세대가 다시 보내게 만든다. 그래서 none 신고는 **자식이 외부 호출을 시작하기 전**에 판단할 수 있는 경우(보낼 대상 0건 등)에만 쓰라고 계약에 명시한다.
4. 손자 프로세스가 분리(daemonize)하면 circuit-guard의 프로세스 그룹 종료로도 죽지 않을 수 있다. 범위 밖.
5. env 이름 충돌: 자식 명령이 이미 `GS_*`를 쓰면 덮어쓴다. 접두 `GS_`는 예약어로 문서화한다.

## 6. 모듈별 상세 설계

### 6.1 `errors.py` · `contract.py` · `config.py`

```python
# errors.py
EXIT_OK, EXIT_SKIPPED, EXIT_HELD, EXIT_FAILED, EXIT_NEEDS_HUMAN = 0, 10, 20, 30, 40
EXIT_USAGE, EXIT_ERROR = 1, 2
VERDICT = {0: "OK", 10: "SKIPPED", 20: "HELD", 30: "FAILED", 40: "NEEDS_HUMAN",
           1: "USAGE", 2: "ERROR"}

class GSError(Exception):
    exit_code: int = EXIT_ERROR
    def __init__(self, message: str, *, code: str) -> None: ...   # code 예: "GS-E102"
class UsageError(GSError):  exit_code = EXIT_USAGE      # GS-U0xx
class ConfigError(GSError): exit_code = EXIT_USAGE      # GS-E1xx
class ToolError(GSError):   exit_code = EXIT_ERROR      # GS-T0xx (도구 없음·응답 깨짐)

# contract.py
@dataclass(frozen=True)
class Ids:
    run: str; step: str; journal_key_arg: list[str]      # ["--key-input", p] 또는 ["--key", "gs:R/S"]
    external_key: str; stream_run_id: str
    def idem_key(self, generation: int) -> str: ...      # "gs/R/S/g<gen>"
def make_ids(run: str, step: str, key_input: str | None) -> Ids: ...     # 정규식·200자 검증
def child_env(ids: Ids, generation: int, paths: "CtxPaths") -> dict[str, str]: ...  # §5.5의 5개
def result_payload(**fields) -> dict: ...                # §5.4 스키마, 키 고정 순서

# config.py
@dataclass(frozen=True)
class StepCfg:
    step_id: str; kind: str; breaker: str; pure: bool; timeout: float; max_elapsed: float
    retry: int; idempotent: bool; max_attempts: int; precheck: bool
    lease_ttl_s: float; budget: "BudgetCfg | None"; budget_ttl_s: int
    cooldown: "CooldownCfg | None"; log_limit_bytes: int; subprocess_timeout_s: float
    key_input_required: bool; sse: "SseCfg | None"
def load_config(path: str | None) -> "Config": ...       # 없으면 GS-E100, 모르는 키 GS-E102
```

- `load_config` 알고리즘: `json.load`(파일 상한 1 MiB, `parse_constant`로 NaN·Infinity 거부) → `version==1` → `defaults`와 `steps.<id>`를 병합 → 필드별 검증(§5.1 표) → 파생값 계산(`lease_ttl_s = max_elapsed + lease_margin_s`, `budget_ttl_s = clamp(max_elapsed + margin, 1, 86400)`) → 교차 검증(`retry>1`이면 `idempotent` 필수 `GS-E110`, `kind=="sse"`면 `pure` 필수 `GS-E120`, `sse.headers_env` 값이 환경변수 **이름** 형식인지 `GS-E121`).
- 단위 테스트 포인트: 모르는 키 1개, `"timeout": NaN`, `retry: 2` + `idempotent: false`, `est_usd: 0.02`(float) 거부, `est_usd: "1e3"` 거부(budgetctl이 거부하는 형식과 같게), 기본값 병합 우선순위, `lease_ttl_s` 계산.

### 6.2 `translate.py` — 번역 행렬

**구현 방식: 데이터 테이블.** if 사슬은 §5.3 표와 1:1로 대조할 수 없고, 분기 하나를 빠뜨려도 테스트가 잡지 못한다. 테이블은 표의 행과 같은 모양이라 리뷰와 속성 테스트가 쉽다.

```python
@dataclass(frozen=True)
class Rule:
    block: int                      # 0/10/20/30/40/1/2, 또는 NEXT(-1)=다음 단계로
    journal: str | None = None      # None | "fail_none_retry" | "fail_none" | "fail_unknown" | "start_retry"
    budget: str | None = None       # None | "void" | "fail" | "fail_settle"
    reason: str = ""

NEXT = -1
TABLE: dict[tuple[str, int], Rule] = {
    ("rj_step", 0):  Rule(NEXT, reason="claimed"),
    ("rj_step", 2):  Rule(30, reason="step FAILED (same key, no retry generation)"),
    ("rj_step", 5):  Rule(NEXT, journal="start_retry", reason="run not found"),
    ("rj_step", 10): Rule(10, reason="already completed"),
    ("rj_step", 13): Rule(20, reason="fenced: lease held by another worker"),
    ("rj_step", 14): Rule(40, reason="needs resolution"),
    # … §5.3 (a)~(e)의 모든 행
    ("cg_run", 3):   Rule(20, journal="fail_none_retry", budget="void", reason="circuit open"),
    ("cg_run", 2):   Rule(30, journal="__effect__", budget="fail_settle", reason="call failed"),
}
# 세부 코드가 필요한 호출은 2차 키를 쓴다: ("bc_gate", 3, "BC-D005"), ("bc_gate", 0, "idempotent_hit")

def translate(call: str, code: int, *, detail: str | None = None,
              child_may_have_started: bool) -> Rule:
    rule = TABLE.get((call, code, detail)) or TABLE.get((call, code))
    if rule is not None:
        return rule
    # 표에 없는 조합: 절대 0/10/20이 아니다
    if child_may_have_started:
        return Rule(40, journal="fail_unknown", reason=f"unexpected {call} exit {code}")
    return Rule(2, journal="fail_none_retry", budget="void",
                reason=f"unexpected {call} exit {code}")

def effect_for_failure(step: StepCfg, child: "ChildResult | None") -> str:
    """'__effect__' 자리표시자를 푼다: pure → none / 자식 선언 none → none / 그 외 unknown."""
```

- **보장 테스트(속성 테스트)**: 모든 `call` 종류 × 코드 0~255 × `child_may_have_started` ∈ {T, F}를 돌려 ① 결과 `block`이 허용 집합 안 ② 표에 없는 조합은 `{2, 40}` ③ `child_may_have_started=True`인 조합 중 표에 없는 것은 항상 40 ④ `block==20`인 모든 행은 `budget ∈ {None, "void"}`이고 `journal ∈ {None, "fail_none_retry"}`(HELD는 효과가 없었다는 선언과 일치).
- 표와 문서의 동기화: 테스트가 `docs/ARCHITECTURE.md`의 행렬 표를 파싱해 `TABLE`과 같은지 비교한다(문서가 코드와 따로 놀지 않게. output-guard·run-journal의 "코드 표 하나가 정본" 방식).

### 6.3 `runner.py` — 단계 순서(의사코드)

```python
def run_step(cfg: Config, step_id: str, run_id: str, *, key_input: str | None,
             argv: list[str], tools: Tools, timing: bool = False) -> dict:
    sc = cfg.step(step_id)                       # GS-U010: 설정에 없는 단계
    ids = make_ids(run_id, step_id, key_input)   # GS-U011: key_input_required인데 없음
    res = Result(ids)                            # §5.4 조립기, 모든 하위 결과를 담는다

    # ── P1 사전 조회 (원장에 아무 흔적도 남기지 않는다) ───────────────────────────
    if sc.precheck:
        r = tools.circuit(["run", "--name", sc.breaker, "--dry-run", "--json", "--", NOOP])
        rule = translate("cg_dry", r.code, child_may_have_started=False)
        if rule.block != NEXT: return res.finish(rule)              # 20 / 1 / 2
        if sc.budget:
            r = tools.budget(["--json", "status"])
            if r.code != 0: return res.finish(translate("bc_status", r.code, child_may_have_started=False))
            if blocked_by(r.json, sc.budget, run_id):               # kill_switches[].scope_key ∈
                return res.finish(Rule(20, reason="budget kill/cooldown"))  # {global, job:J, model:M,
                                                                     #  session:R}, active_cooldowns[] 중 job:J
    # ── P2 선점 ─────────────────────────────────────────────────────────────────
    step_args = ["--json", "step", "--run", run_id, "--step", step_id, *ids.journal_key_arg,
                 "--ttl", str(sc.lease_ttl_s), "--max-attempts", str(sc.max_attempts),
                 "--token-out", paths.token(gen="pending")]
    if sc.pure: step_args.append("--pure")
    r = tools.journal(step_args)                                    # env에서 RUN_JOURNAL_UNATTENDED 제거
    rule = translate("rj_step", r.code, child_may_have_started=False)
    if rule.journal == "start_retry":
        tools.journal(["--json", "start", "--run", run_id, "--steps", ",".join(cfg.step_ids)])
        r = tools.journal(step_args); rule = translate("rj_step", r.code, child_may_have_started=False)
        if rule.journal == "start_retry": rule = Rule(2, reason="run still not found")
    if rule.block != NEXT: return res.finish(rule)                  # 10 / 20 / 30 / 40 / 1 / 2
    gen, token = r.json["generation"], r.json["lease_token"]        # 없으면 ToolError → 40(리스는 잡혔을 수 있음)
    lease = Lease(run_id, step_id, gen, token)

    # ── P3 예산 게이트 ───────────────────────────────────────────────────────────
    rid = None
    if sc.budget:
        r = tools.budget(["--json", "gate", "--job", sc.budget.job, "--model", sc.budget.model,
                          "--est-usd", sc.budget.est_usd, "--session", run_id,
                          "--idem-key", ids.idem_key(gen), "--ttl", str(sc.budget_ttl_s)])
        detail = r.json.get("code") if r.json else None
        if r.code == 0 and r.json.get("idempotent_hit"): detail = "idempotent_hit"
        rule = translate("bc_gate", r.code, detail=detail, child_may_have_started=False)
        if rule.block != NEXT:
            return res.finish(rule, cleanup=journal_cleanup(lease, rule))   # fail_none_retry | fail_unknown
        rid = r.json["reservation_id"]

    # ── P4 실행: circuit-guard → shim(_exec) → intent → 자식 ───────────────────────
    ctx = write_ctx(paths.ctx(gen), lease=lease, step=sc, ids=ids, argv=argv_or_sse(sc, argv, ids))
    cg = ["run", "--name", sc.breaker, "--timeout", str(sc.timeout),
          "--max-elapsed", str(sc.max_elapsed), "--retry", str(sc.retry), "--json"]
    if sc.idempotent: cg.append("--idempotent")
    r = tools.circuit([*cg, "--", sys.executable, "-m", "guarded_step", "_exec", "--ctx", ctx.path],
                      timeout=sc.max_elapsed + 30)                  # 어댑터 쪽 안전 상한
    child = read_child_json(ctx)                                    # 없을 수 있음
    started = ctx.marker_exists()                                   # shim이 시작했는가
    if child and child.phase == "intent_failed":
        rule = Rule(40 if child.rj_code == 14 else 2, journal="fail_none", budget="void")
    else:
        rule = translate("cg_run", r.code, child_may_have_started=started)
        if rule.block == 0 and child is None:
            rule = Rule(40, journal="fail_unknown", reason="circuit ok but no shim trace")
    if rule.journal == "__effect__":
        eff = effect_for_failure(sc, child)
        rule = replace(rule, journal="fail_none_retry" if eff == "none" else "fail_unknown")
        if sc.kind == "sse" and child and not SSE_RETRYABLE.get(child.child_exit, False):
            rule = replace(rule, journal="fail_none")                 # §5.3 (e) 재시도 아님

    # ── P5 마무리 ───────────────────────────────────────────────────────────────
    usage = sum_usage(ctx.usage_path)                               # Decimal, 없으면 None
    if rule.block == 0:
        if sc.budget:
            if sc.cooldown: res.warn_if(tools.budget(["ok", "--job", sc.budget.job]))
            if usage is not None: res.warn_if(tools.budget(["settle", rid, "--actual-usd", str(usage)]))
            # usage 없음: 정산하지 않는다 → TTL 뒤 다른 gate 호출의 reap(settle_est)이 추정액으로 정산 (Q5)
        eff = (child.result or {}).get("effect", "none" if sc.pure else "applied")
        args = ["--json", "complete", "--run", run_id, "--step", step_id, "--token", token]
        if not sc.pure: args += ["--effect", eff]
        if child.result and child.result.get("ref"): args += ["--ref", child.result["ref"]]
        r = tools.journal(args)
        if r.code != 0: rule = Rule(40, reason="effect done but complete failed")
        return res.finish(rule)
    # 실패·보류 경로
    if sc.budget:
        if rule.budget == "void": res.warn_if(tools.budget(["void", rid]))
        if rule.budget in ("fail", "fail_settle") and sc.cooldown:
            res.warn_if(tools.budget(["fail", "--job", sc.budget.job, "--threshold", …, "--cooldown-sec", …,
                                      "--error", rule.reason[:200]]))
        if rule.budget == "fail_settle" and usage is not None:
            res.warn_if(tools.budget(["settle", rid, "--actual-usd", str(usage)]))
    return res.finish(rule, cleanup=journal_cleanup(lease, rule))

def journal_cleanup(lease: Lease, rule: Rule) -> list[str] | None:
    # fail_none_retry → fail --effect none --retryable --code GS-<사유>
    # fail_none       → fail --effect none            (재시도 없음: 형식 문제 등)
    # fail_unknown    → fail --effect unknown         (다음 step은 14)
    # 호출 결과 ≠ 0  → 판정을 40으로 올린다(§5.3 (b))
```

- **불변식이 지켜지는 자리**: ① HELD(20)는 P1·P2·P3에서는 shim을 띄우기 전이고, P4에서는 circuit-guard가 3·4(자식 미기동)를 낸 경우뿐이다. `translate`의 속성 테스트 ④가 이를 고정한다. ② 40 이후의 재실행 금지는 run-journal이 보장한다(`fail --effect unknown` → 다음 `step`은 14). runner는 40에서 절대 `--retryable`을 붙이지 않는다. ③ 예상 밖 응답은 `translate`의 기본 규칙으로 2/40.
- **`--retryable`과 시도 소모**: P3의 20, P4의 20(서킷 경쟁)은 `fail --effect none --retryable`로 시도를 1회 쓴다(§0 사실 1). `max_attempts` 기본 3은 이 소모를 견디기 위한 값이다. 장기 장애는 P1 사전 조회가 원장 접촉 없이 걸러 시도를 쓰지 않는다.
- **usage 없을 때(Q5)**: 즉시 `settle --actual-usd <추정액>`을 하면 `drift`의 실측/추정 비율 표본이 1.0으로 오염된다. 예약을 `reserved`로 두면 TTL(`budget_ttl_s`) 만료 뒤 아무 `gate` 호출이 `_reap_locked`로 `settle_est` 정산한다. `drift`는 실측으로 교체되지 않은 만료 추정 행을 표본에서 뺀다(budgetctl README).
- **실패 경로 테스트 포인트**: P2에서 JSON은 0인데 `lease_token` 없음 → 40. P3 `idempotent_hit` → 40 + `fail --effect unknown`. P4에서 circuit 0인데 `child.json` 없음 → 40. P5 `complete` 실패 → 40. budget `void` 실패 → 판정 유지 + 경고.

### 6.4 `shim.py` — `_exec` 내부 명령

```python
def exec_main(ctx_path: str) -> int:
    ctx = load_ctx(ctx_path)                       # lease, ids, step, argv, paths
    touch(ctx.marker)                              # "shim 시작" 마커 — 이후 실패는 child_may_have_started=True
    if not ctx.step.pure:
        r = journal(["--json", "intent", "--run", ctx.run, "--step", ctx.step_id,
                     "--token", ctx.token, "--external-key", ctx.external_key])
        if r.code != 0:
            write_child(ctx, phase="intent_failed", rj_code=r.code)
            return 86                              # circuit-guard에는 실패 1건으로 보인다(감수, 아래)
    env = child_env_whitelist(os.environ) | child_env(ctx.ids, ctx.gen, ctx.paths)
    rc, sig = procs.run_child(ctx.argv, env=env, stdout=ctx.log_out, stderr=ctx.log_err,
                              limit=ctx.step.log_limit_bytes)
    write_child(ctx, phase="done", child_exit=rc, signal=sig,
                result=read_json_opt(ctx.result_path))
    return rc
```

- **왜 shim인가**: §0 사실 2. circuit-guard가 자식을 띄웠다는 사실(=shim이 시작됨)과 intent 예약을 같은 프로세스 경계 안에 둔다. circuit-guard가 3·4로 자식을 띄우지 않으면 intent가 없으므로, runner의 `fail --effect none --retryable`이 정상적으로 다음 세대를 만든다.
- **circuit-guard 재시도(`--retry ≥ 2`)와의 상호작용**: shim이 시도마다 다시 실행된다. 두 번째 `intent`는 같은 세대·같은 `external_key`이면 기존 예약을 그대로 돌려준다(`reserve_intent` 676~682행) — 안전. usage는 append이므로 시도별 지출이 합산된다.
- **감수하는 비용**: intent 실패(드묾: journal 락·손상)가 circuit-guard 창에 실패 1건으로 기록된다. 서킷 판정을 약간 왜곡하지만 intent 없이 자식을 실행하는 것보다 낫다.
- **시그널**: shim은 SIGTERM을 받으면 자식에게 전달하고 기다린다. circuit-guard는 POSIX에서 `killpg`(SIGTERM → SIGKILL), Windows에서 `taskkill /F /T`로 **트리 전체**를 죽인다(`circuit_guard/runner.py` 145~170행). 그래서 shim이 `child.json`을 못 쓰고 죽을 수 있고, runner는 그때 `started=True`·`child=None`으로 판단한다(→ circuit 5 → 30, effect unknown).
- 단위 테스트: pure면 intent 호출 0회, 비-pure면 자식보다 intent가 먼저(가짜 journal이 호출 순서를 파일에 기록), intent 실패 시 자식 마커 없음, 재시도 2회 시 intent 2회·같은 응답.

### 6.5 `procs.py` — 서브프로세스 실행

```python
@dataclass
class ProcResult:
    code: int                  # 시그널 종료면 128+signum (POSIX), Windows는 원래 코드
    signal: int | None
    stdout: str                # 상한까지, UTF-8(실패 시 cp949 → replace)
    stderr: str
    json: dict | None          # --json 호출이면 마지막 비어 있지 않은 줄을 파싱
    timed_out: bool
    duration_ms: int

def run_tool(argv: list[str], *, env: dict[str, str], timeout: float,
             expect_json: bool, limit: int = 1 << 20) -> ProcResult: ...
def run_child(argv: list[str], *, env: dict[str, str], stdout: Path, stderr: Path,
              limit: int) -> tuple[int, int | None]: ...
```

| 관심사 | 규칙 |
|---|---|
| 타임아웃 | 하위 **도구** 호출: `subprocess_timeout_s`(기본 30초). 넘으면 프로세스 그룹 종료 후 `timed_out=True`, 코드 `-1`로 표시 → `translate`는 표에 없는 코드로 보고 2/40. 자식 명령의 타임아웃은 circuit-guard 몫이고, 어댑터는 circuit 호출에 `max_elapsed + 30`초 안전 상한만 건다 |
| 프로세스 그룹 | POSIX `start_new_session=True`, Windows `CREATE_NEW_PROCESS_GROUP` + 종료 시 `taskkill /F /T /PID`(circuit-guard와 같은 방식) |
| 출력 상한 | 도구 호출: stdout·stderr 각 1 MiB까지 읽고 나머지는 버림(`--json` 한 줄은 그보다 훨씬 작음). 자식: 파일로 직접 기록하고 `limit` 바이트에서 자른 뒤 `\n[gs: truncated at N bytes]`. circuit-guard·cron-guard가 "메모리에 모은 뒤 자른다"고 한계로 적은 문제를 피하려고 **스트리밍 복사**로 구현 |
| env 화이트리스트 | 도구 호출: `PATH`, `SYSTEMROOT`, `TEMP`, `TMP`, `HOME`, `USERPROFILE`, `LOCALAPPDATA`, `APPDATA`, `XDG_*`, `LANG`, `LC_*`, `TZ`, `PYTHONPATH`(형제 폴더 방식일 때만 우리가 설정), `CIRCUIT_GUARD_DB`(우리가 설정), `PYTHONIOENCODING=utf-8`, `PYTHONUTF8=1`. **제거**: `RUN_JOURNAL_UNATTENDED`(run-journal이 비-pure 단계를 승인 대기로 보냄, `claim_step` 344행), `RUN_JOURNAL_DB`·`CRON_GUARD_DB`·`HOBBLE_*`(다른 원장 오지정 방지). 자식 명령: 운영자 env 전체 + `GS_*` 5개(자식은 API 키 등이 필요하므로 화이트리스트를 강제하지 않음), 단 `GS_*` 이외의 `GUARDED_STEP_*`는 제거 |
| 인코딩 | `text=False`로 바이트를 받아 `bytes.decode("utf-8")` → 실패하면 `cp949` → 그래도 실패하면 `utf-8, errors="replace"` + 경고 `GS-W010`. 하위 도구는 모두 UTF-8로 재설정하지만(budgetctl·circuit-guard README) Windows 콘솔 기본 cp949 환경에서 자식 출력이 섞일 수 있음 |
| 종료 코드 없음 | POSIX `returncode < 0`이면 `signal = -rc`, `code = 128 + signal`(cron-guard와 같은 표기, SIGKILL=137). Windows `TerminateProcess`는 코드 1 → `signal=None`, `code=1` 그대로. 판정은 코드 숫자가 아니라 **누가 죽였는지**(circuit-guard JSON·shim 마커)로 한다 |
| JSON 파싱 | `--json` 호출은 stdout의 **마지막 비어 있지 않은 줄**만 `json.loads`. 실패하면 `json=None` + 경고 `GS-W011`. runner는 필요한 필드가 없으면 그 호출을 "표에 없는 조합"으로 처리 |
| 경로 | 모든 인자는 `str(Path)`로 넘기고 `shell=False`. Windows 드라이브 경로·공백 경로 테스트 포함 |

- 단위 테스트: 30초 대신 0.5초 타임아웃으로 `sleep` 스텁, 2 MiB 출력 스텁, cp949 바이트를 내는 스텁, `os.kill(SIGKILL)` 자기 종료 스텁(POSIX만, Windows는 `Popen.kill()`), 마지막 줄이 JSON이 아닌 스텁.

### 6.6 `tools.py` · `doctor.py` · `selftest.py` · `cli.py`

```python
# tools.py
@dataclass(frozen=True)
class ToolSpec:
    name: str; argv_prefix: list[str]; env: dict[str, str]
    source: str                      # env | option | sibling | path
def resolve(name: str, *, cli_overrides: dict[str, str], cfg_tools: dict[str, str | None]) -> ToolSpec: ...
class Tools:
    def __init__(self, specs: dict[str, ToolSpec], home: Path, timeout: float) -> None: ...
    def journal(self, args: list[str]) -> ProcResult: ...   # --db, --anchor 자동 삽입
    def budget(self, args: list[str]) -> ProcResult: ...    # --db 자동 삽입
    def circuit(self, args: list[str], timeout: float | None = None) -> ProcResult: ...  # env CIRCUIT_GUARD_DB
    def stream_argv(self, sse: SseCfg, ids: Ids, resume: bool) -> list[str]: ...

# doctor.py
def run_doctor(cfg: Config, tools: Tools) -> list[Check]: ...      # §4.3 D01~D14
# selftest.py — 가짜 도구(tests/fakes/fake_tool.py와 같은 코드를 패키지 안 _fakes로 내장)
SCENARIOS: list[Scenario]          # S01 성공, S02 서킷 열림 HELD(자식 마커 없음), S03 킬 스위치 HELD,
                                   # S04 이미 완료 SKIPPED, S05 intent 후 자식 실패 → 30·unknown,
                                   # S06 결과 모름 14 → 40, S07 D005 → 40, S08 idempotent_hit → 40,
                                   # S09 circuit 6 + 마커 없음 → 2, S10 circuit 6 + 마커 있음 → 40,
                                   # S11 complete 실패 → 40, S12 표에 없는 코드 → 2/40
def run_selftest() -> int: ...      # 0 전부 통과, 7 불일치(다른 도구 selftest 관례)
```

`cli.py`는 argparse 오류를 exit 1로 통일(budgetctl·stream-guard와 같은 이유: 내부 오류 2와 섞지 않음)하고, `GSError`를 `error [GS-xxxx]: …`(stderr) 또는 `{"error":{"code","message"}}`(stdout, `--json`)로 바꾼다. traceback은 `--verbose`일 때만 stderr에 낸다.

## 7. CLI/라이브러리 API

### 7.1 공통 옵션

`guarded-step [공통 옵션] <명령> [명령 옵션]`. 공통 옵션은 명령 **앞**에만 온다(run-journal·budgetctl의 `--db`·`--json` 위치 규칙과 같음).

| 옵션 | 값 | 기본 | 비고 |
|---|---|---|---|
| `--config PATH` | 설정 파일 | env `GS_CONFIG` → `./guarded-step.json` | 없으면 `GS-E100`(exit 1). `doctor`·`selftest`는 설정 없이도 돈다 |
| `--home DIR` | 상태 루트 | 설정 `home` → env `GS_HOME` → OS 기본(§4.4) | |
| `--tool NAME=PATH` | 도구 위치(반복) | — | 탐색 순위 2(§4.2) |
| `--json` | — | 끔 | stdout을 JSON 한 줄로 |
| `--verbose` | — | 끔 | 하위 호출 argv·소요 시간을 stderr로, 내부 오류 traceback 허용 |
| `--version` | — | — | `guarded-step 0.1.0`, exit 0 |

### 7.2 명령 표

| 명령 | 인자 | 종료 코드 | stdout 계약 |
|---|---|---|---|
| `run` | `--run R`(필수) `--step S`(필수) `[--key-input FILE]` `[--no-precheck]` `[--timing]` `[--tee]` `-- CMD [ARG…]`(`kind: "cmd"`면 필수, `kind: "sse"`면 금지 `GS-U012`) | **0** OK · **10** SKIPPED · **20** HELD · **30** FAILED · **40** NEEDS_HUMAN · **1** 사용법·설정 · **2** 내부·판정 불가 | `--json`: §5.4 `guarded-step.run/1` 한 줄. 텍스트: 판정 1줄 + (40일 때) 확인·정리 명령 2줄. 자식 출력은 섞지 않음(`logs/`, `--tee`면 stderr) |
| `status` | `[--run R]` `[--step S]` `[--since 24h]`(`30m`·`24h`·`7d`) `[--limit 50]` | **0** 주의할 것 없음 · **20** 열린 서킷 또는 활성 킬·쿨다운 있음 · **40** NEEDS_HUMAN·승인 대기·DEAD_LETTER 단계 있음(20보다 우선) · **1** · **2** 하위 도구 조회 실패 | 읽기 전용. 하위 호출 3개: `run-journal --db J --json inspect [R] --uncertain --held --limit N`, `circuit-guard status --json`(env `CIRCUIT_GUARD_DB`), `budgetctl --db B --json status`. 그리고 `GS_HOME/ctx/*/*.verdict.json`에서 `--since` 안의 판정 집계(단계별 OK/HELD/FAILED/NEEDS_HUMAN 건수, §4.6 상한 경보). `--json`: `{"schema":"guarded-step.status/1","needs_human":[…],"held":[…],"breakers_open":[…],"kills":[…],"counts":{…},"alerts":[…]}` |
| `doctor` | `[--strict]`(WARN도 20으로) | **0** OK · **10** WARN만 · **20** FAIL 1개 이상 · **1** | §4.3 D01~D14. 결과를 `GS_HOME/tools.json`(도구 출처·버전·시각)에 캐시 — `run`은 이 캐시로 결과 JSON의 `tools.*.version`을 채운다(추가 기동 0) |
| `selftest` | `[--keep]`(임시 디렉터리 보존) `[--only S05]` | **0** 전부 통과 · **7** 하나 이상 불일치 · **1** | 시나리오별 `PASS S01 성공 경로` 한 줄, 마지막 `selftest: 12/12`. `--json`: `{"schema":"guarded-step.selftest/1","passed":12,"failed":[]}`. 가짜 도구만 사용(§9.4) |
| `replay`(선택, M4) | `--run R --step S --gen G` 또는 `--ctx PATH` | **0** 저장된 판정과 재계산 판정 일치 · **7** 불일치 · **1** · **2** 기록 파일 없음·손상 | 하위 도구와 자식을 **부르지 않는다**. `ctx/<R>/<S>.g<G>.verdict.json`의 `sub`(하위 호출별 exit·detail)과 `child.json`을 현재 버전의 `translate`에 다시 넣는다. 번역표를 바꾼 뒤 과거 판정이 어떻게 달라지는지 회귀 확인용. `--json`: `{"schema":"guarded-step.replay/1","recorded":40,"recomputed":40,"diff":[]}` |
| `_exec`(내부) | `--ctx PATH` | 자식의 종료 코드, intent 실패 시 86 | 사용자용 아님. `--help`에 숨김. circuit-guard만 부른다(§6.4) |

- `run`은 끝날 때 결과 JSON 사본을 `ctx/<R>/<S>.g<gen>.verdict.json`에 원자적으로 쓴다(임시 파일 → `os.replace`). 세대를 얻기 전에 끝난 실행(P1 HELD, P2의 10·13 등)은 `ctx/<R>/<S>.pre-<UTC 타임스탬프>.verdict.json`에 쓴다. `status` 집계와 `replay`의 입력이다. 보존 기간은 `status`가 정하지 않는다. 정리는 운영자 몫(§12 R09).
- 오류 출력 형식은 §6.6 `cli.py` 규칙: 텍스트 `error [GS-U011]: send_mail 단계는 --key-input이 필요하다`(stderr), `--json`이면 `{"error":{"code":"GS-U011","message":"…"},"exit":1}`(stdout).

### 7.3 `run` 예시 3개 (실제 인자 형태)

설정은 §5.1 예시, `GS_HOME=/home/ops/.local/state/guarded-step`, 도구는 형제 폴더에서 찾았다고 가정한다. 각 예시 아래에 guarded-step이 실제로 실행한 하위 호출(`--verbose`의 stderr)을 함께 적는다. 경로 `J`·`B`·`C`는 각각 `$GS_HOME/journal.db`·`budget.db`·`circuit.db`이다.

**① 성공 — 비-pure 메일 발송 (exit 0)**

```console
$ guarded-step --config guarded-step.json --json run \
    --run daily-mail-20261212 --step send_mail \
    --key-input inputs/mail-20261212.json \
    -- python scripts/send_mail.py --list inputs/mail-20261212.json
{"breaker":"gmail_api","effect":"applied","exit":0,"external_key":"gs/daily-mail-20261212/send_mail","generation":1,"journal_key":"sha256:9f1c…","ref":"msg-18c2…","run":"daily-mail-20261212","schema":"guarded-step.run/1","step":"send_mail","verdict":"OK",…}
$ echo $?
0
```

```text
[gs] circuit-guard run --name gmail_api --dry-run --json -- /usr/bin/python3 -c pass        → 0
[gs] run-journal --db J --anchor $GS_HOME/journal.anchor --json step --run daily-mail-20261212 --step send_mail
       --key-input inputs/mail-20261212.json --ttl 100 --max-attempts 2
       --token-out $GS_HOME/tokens/daily-mail-20261212/send_mail.pending                         → 5 (run 없음)
[gs] run-journal … --json start --run daily-mail-20261212 --steps fetch_feed,summarize,send_mail → 0
[gs] run-journal … --json step … (같은 인자)                                                      → 0 generation=1
[gs] circuit-guard run --name gmail_api --timeout 15 --max-elapsed 40 --retry 1 --json
       -- /usr/bin/python3 -m guarded_step _exec --ctx $GS_HOME/ctx/daily-mail-20261212/send_mail.g1.json → 0
[gs]   (shim) run-journal … --json intent --run daily-mail-20261212 --step send_mail
              --token <32hex> --external-key gs/daily-mail-20261212/send_mail                     → 0
[gs]   (shim) python scripts/send_mail.py --list inputs/mail-20261212.json                        → 0
[gs] run-journal … --json complete --run daily-mail-20261212 --step send_mail --token <32hex>
       --effect applied --ref msg-18c2…                                                           → 0
```

`send_mail`은 `budget: null`이므로 budgetctl 호출이 하나도 없다. 리스 TTL 100 = `max_elapsed` 40 + `lease_margin_s` 60. `max_attempts` 2는 단계 설정값이다.

**② HELD — 서킷 열림, 자식 미실행 (exit 20)**

```console
$ guarded-step --config guarded-step.json run \
    --run morning-radar-20261212 --step fetch_feed \
    -- python scripts/fetch_rss.py --feed https://feeds.example.invalid/a.xml --out data/feed-a.json
HELD     morning-radar-20261212/fetch_feed  circuit rss_feed_a open (retry in 41s) — 자식 미실행
$ echo $?
20
```

```text
[gs] circuit-guard run --name rss_feed_a --dry-run --json -- /usr/bin/python3 -c pass        → 3 (CircuitOpenError)
```

하위 호출은 이것 하나뿐이다. run-journal에는 run·step 행이 생기지 않고(시도 미소모), `ctx/morning-radar-20261212/fetch_feed.pre-20261212T060001Z.verdict.json`만 남는다. `--no-precheck`였다면 P2 선점 뒤 P4의 circuit-guard가 3을 내고, runner가 `run-journal fail --effect none --retryable --code GS-H003`으로 다음 세대를 만든다(시도 1회 소모).

**③ NEEDS_HUMAN — 직전 실행이 intent 뒤 강제 종료된 단계의 재실행 (exit 40)**

```console
$ guarded-step --config guarded-step.json run \
    --run daily-mail-20261212 --step send_mail \
    --key-input inputs/mail-20261212.json \
    -- python scripts/send_mail.py --list inputs/mail-20261212.json
NEEDS    daily-mail-20261212/send_mail  g1  결과 모름(직전 세대 intent 예약 후 종료 — 자동 재실행 금지)
         확인: run-journal --db /home/ops/.local/state/guarded-step/journal.db inspect daily-mail-20261212 --step send_mail --generations
         정리: run-journal --db /home/ops/.local/state/guarded-step/journal.db recover --run daily-mail-20261212 --step send_mail --effect none --requeue
               (공급자 콘솔에서 gs/daily-mail-20261212/send_mail 발송을 확인했다면 --effect applied --ref <메시지 ID>)
$ echo $?
40
```

```text
[gs] circuit-guard run --name gmail_api --dry-run --json -- /usr/bin/python3 -c pass        → 0
[gs] run-journal … --json step --run daily-mail-20261212 --step send_mail --key-input … --ttl 100 --max-attempts 2 … → 14
```

직전 실행에서 자식이 SIGKILL을 받아 circuit-guard가 2를 냈고, runner는 `fail --effect unknown`(블록 30)을 기록했다. 그래서 이번 `step`이 14(NEEDS_RESOLUTION)를 낸다. 자식·intent·budget 호출은 없다. 직전 실행의 runner 자체가 죽었다면(리스 만료 → TIMED_OUT, intent `INTENT`) 이번 결과도 같은 14다.

### 7.4 라이브러리 진입 함수

같은 프로세스의 파이썬 스크립트(예: `morning-radar`의 오케스트레이션 스크립트)가 결과를 dict로 받고 싶을 때 쓴다. **다른 13개 도구는 이 함수를 import하지 않는다**(P1). 이 함수도 하위 도구는 여전히 서브프로세스로 부른다.

```python
# guarded_step/__init__.py
from .api import StepResult, run

@dataclass(frozen=True)
class StepResult:
    exit_code: int            # 0/10/20/30/40/1/2 — CLI와 같은 값
    verdict: str              # "OK" | "SKIPPED" | "HELD" | "FAILED" | "NEEDS_HUMAN" | "USAGE" | "ERROR"
    payload: dict             # §5.4 guarded-step.run/1 그대로

def run(run_id: str, step_id: str, argv: Sequence[str] = (), *,
        config: str | os.PathLike | None = None,
        key_input: str | os.PathLike | None = None,
        home: str | os.PathLike | None = None,
        tools: Mapping[str, str] | None = None,
        timing: bool = False) -> StepResult:
    """CLI `run`과 같은 판정. 블록 판정(0~40)과 GSError(1·2)는 예외가 아니라 StepResult로 돌려준다.
    호출자 실수(인자 타입 오류)만 TypeError를 낸다. stdout·stderr에 아무것도 쓰지 않는다."""
```

```python
import guarded_step
r = guarded_step.run("daily-mail-20261212", "send_mail",
                     ["python", "scripts/send_mail.py", "--list", "inputs/mail-20261212.json"],
                     config="guarded-step.json", key_input="inputs/mail-20261212.json")
if r.exit_code == 40:
    notify_operator(r.payload["reason"])      # 호출자 몫(알림은 비목표, §1.2)
```

`cli.py`의 `run` 처리기는 이 함수를 부르고 결과를 출력만 한다. CLI와 라이브러리 판정이 갈라질 수 없게 하기 위해서다. 테스트 `test_cli_doctor.test_cli_and_api_same_verdict`가 같은 시나리오를 두 경로로 돌려 `payload`가 같은지 비교한다.

## 8. 에지케이스

표기: 테스트 이름은 `파일.테스트명`. `(R)`은 실제 도구 통합 테스트(`test_integration_real`), 표시가 없으면 가짜 도구 단위 테스트. "흔적"은 각 원장에 남는 상태다. 모든 행은 §9.1의 불변식 I1~I6 검사도 함께 통과해야 한다.

### 8.1 경쟁·동시성

| ID | 상황 | 기대 동작(블록 코드 · 흔적) | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E01 | P1 사전 조회는 closed였는데 P4 직전에 다른 프로세스의 실패로 서킷이 열림 | circuit `run` 3 → **20**. shim 마커·자식 마커 없음. budget `void`, journal `fail --effect none --retryable --code GS-H003`(시도 1회 소모, 새 세대 PENDING) | §0 사실 1·2, §5.3 (d) | `test_runner_fake.test_e01_circuit_race_held_no_child`, `(R) test_integration_real.test_e01_circuit_opened_between_precheck_and_run` |
| E02 | 같은 run의 첫 단계를 두 워커가 동시에 시작 → 둘 다 `step` 5 → 둘 다 `start` | 늦은 `start`는 기존 run을 이어받아(`resumed=True`) 0. 이어서 `step` 재시도 — 한쪽 0, 다른 쪽 13 → **20** | `journal.py` `start_run` 160~200행(기존 run이면 INSERT 없이 이어받음) | `test_runner_fake.test_e02_start_race_second_worker_fenced`, `(R) test_integration_real.test_e02_parallel_first_step` |
| E03 | cron 주기가 겹쳐 같은 단계를 두 프로세스가 실행(앞 실행이 아직 RUNNING) | 뒤 실행 `step` 13 → **20**. 뒤 실행은 budget·circuit을 전혀 부르지 않음 | §5.3 (a) 13 | `test_runner_fake.test_e03_overlapping_cron_fenced`, `(R) test_integration_real.test_e03_two_processes_same_step` |
| E04 | 서킷 경쟁(E01)이나 예산 거절(P3 20)이 연달아 일어나 `fail --retryable`이 시도를 모두 소진 | 마지막 시도의 `fail --retryable`이 `DEAD_LETTER`로 보냄 → 그 실행은 **20**, 다음 `step`은 14 → **40**. `status` 경보 `GS-A004` | `fail()` 1130~1136행(§0 사실 1), `claim_step` 413~415행 | `test_runner_fake.test_e04_repeated_holds_exhaust_attempts`, `test_cli_doctor.test_status_alert_dead_letter` |

### 8.2 상태 유실·복원 (상관 키가 세 파일에 걸친 결과)

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E05 | `journal.db`와 `journal.anchor`를 함께 지움(또는 둘 다 과거 시점으로 복원) 후 이미 완료된 단계를 재실행 | 새 저널에서 같은 세대 1로 선점 → `gate --idem-key gs/R/S/g1`이 이미 `settled`면 `BC-D005` → **40**, 아직 `reserved`(usage 미보고)면 `idempotent_hit:true` → **40**. 두 경우 모두 자식 미실행, journal `fail --effect unknown` | §4.4 모순 표, §5.3 (c), 설계서 F4 | `test_runner_fake.test_e05_gate_d005_needs_human`, `test_runner_fake.test_e05_gate_idempotent_hit_needs_human`, `(R) test_integration_real.test_s5a_journal_lost_budget_blocks` |
| E05b | `journal.db`만 지우고 `journal.anchor`는 남김 | run-journal이 앵커 불일치로 4(INTEGRITY)를 낼 것으로 **예상** → **2**, 자식 미실행. 4가 아니라 새 체인으로 받아들이면 E05와 같은 40 경로 — 둘 다 0이 아님을 단언 | §5.3 (a) 4, run-journal README `W014`. 실제 코드는 §12 U03 | `(R) test_integration_real.test_s5b_journal_db_only_lost` |
| E06 | `budget.db`만 과거 시점으로 복원 | 완료된 단계는 journal이 10 → **10**. 아직 안 돈 단계는 정상 실행(한도가 실제보다 여유 — 창이 끝날 때까지 초과 가능). guarded-step은 감지 못 함 → README 운영 절차로만 | §4.4 모순 표 | `(R) test_integration_real.test_e06_budget_restored_completed_steps_skip` |

### 8.3 자식·결과 파일

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E07 | `GS_USAGE_OUT`에 깨진 줄·float(`0.01`)·음수·지수 표기(`1e-3`)·빈 파일 | 유효한 줄만 `Decimal`로 합산, 무효 줄마다 `GS-W020`. 유효 줄이 0이면 usage 없음 → 정산하지 않고 reap에 맡김(Q5). 판정은 바뀌지 않음 | §5.5, §6.3 Q5, budgetctl의 float 거절 규칙 | `test_runner_fake.test_e07_usage_file_malformed_lines` |
| E08 | `GS_RESULT_OUT`이 64 KiB 초과·JSON 아님·`effect:"None"`(대소문자)·`ref` 300자 | §4.6 형식표대로: 파일/키 없음 취급 + `GS-W021~W023`. 실패 경로에서 `effect`를 `none`으로 **추정하지 않음** → 비-pure면 `fail --effect unknown` → **30**(다음 실행 40) | §4.6 | `test_runner_fake.test_e08_result_file_malformed_never_none`, `test_contract.test_result_out_schema` |
| E09 | 노트북 절전·VM 일시정지로 실행 중 리스(`max_elapsed + 60`초)가 만료 → TIMED_OUT, 리스 토큰 무효 | 깨어난 runner의 `complete`가 13(FENCED) → **40**("효과는 났는데 기록 실패"). 다음 `step`은 intent `INTENT` 때문에 14 → 40 유지(자동 재실행 없음) | §5.3 (b), `_expire_lease` 564~612행 | `test_runner_fake.test_e09_lease_expired_complete_fenced` |
| E10 | P4 도중 guarded-step 프로세스 자체가 죽음(OOM·`kill -9`) — fail/complete를 아무도 부르지 않음 | 리스 만료 후: 비-pure는 intent `INTENT` → 다음 `step` 14 → **40**. pure는 effect NONE이고 시도가 남았으면 run-journal이 `safe_retry` 새 세대를 만듦 → 다음 실행이 정상 재실행. 예약은 TTL 뒤 reap(`settle_est`) | `claim_step` 455~493행, budgetctl `_reap_locked` | `(R) test_integration_real.test_e10_adapter_killed_nonpure_needs_human`, `(R) test_integration_real.test_e10_adapter_killed_pure_retries` |
| E11 | intent 예약 뒤 자식이 SIGKILL로 죽음(통합 ③) | circuit 2 → **30**, journal `fail --effect unknown`. 다음 실행 `step` 14 → **40**, 자식 마커 증가 없음 | 설계서 F1, §7.3 ③ | `test_runner_fake.test_e11_child_killed_after_intent`, `(R) test_integration_real.test_s3_sigkill_after_intent_blocks_rerun` |
| E12 | `retry: 2` + `idempotent: true`라 circuit-guard가 shim을 2번 띄움 | `intent` 2회(두 번째는 같은 예약을 돌려줌), usage 줄은 append라 두 시도 지출이 합산, 결과 JSON `sub.circuit_run.attempts=2` | `reserve_intent` 676~682행, §6.4 | `test_shim.test_e12_retry_twice_intent_idempotent`, `test_runner_fake.test_e12_usage_summed_across_attempts` |
| E13 | circuit 0인데 `child.json`이 없음(shim이 쓰기 전에 다른 이유로 0 종료 — 원래 불가능) | **40**, `fail --effect unknown`, 사유 "circuit ok but no shim trace" | §6.3 P4 | `test_runner_fake.test_e13_circuit_ok_without_child_json` |

### 8.4 Windows·인코딩·경로

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E14 | Windows에서 통합 ③(SIGKILL) — 시그널이 없음 | 테스트가 자식 PID 파일을 읽어 `Popen`이 아닌 `os.kill(pid, signal.SIGTERM)`(Windows에서는 `TerminateProcess`, 코드 1)로 자식만 죽임 → circuit 2 → **30**, 다음 실행 **40**. 판정은 코드 숫자가 아니라 shim 마커·`child.json`으로 함 | §4.0 Q8, §6.5 "종료 코드 없음" | `(R) test_integration_real.test_s3_sigkill_after_intent_blocks_rerun`(OS별 분기 1곳), `test_procs.test_windows_terminate_code_is_not_signal` |
| E15 | Windows 콘솔 cp949에서 자식이 한글을 cp949로 출력, `GS_HOME`에 공백·한글(`C:\Users\홍 길동\AppData\Local\guarded-step`), OneDrive 경로 | 도구 응답은 UTF-8 강제(`PYTHONUTF8=1`), 자식 로그는 바이트 그대로 파일에 저장, 사람용 출력 디코드는 UTF-8 → cp949 → replace + `GS-W010`. 경로는 리스트 인자(`shell=False`)라 깨지지 않음. OneDrive면 doctor D12 WARN | §6.5 인코딩·경로, §4.7 | `test_procs.test_decode_cp949_fallback`, `test_procs.test_home_with_space_and_hangul`, `test_cli_doctor.test_d12_onedrive_warn` |

### 8.5 하위 도구 이상·설정 오류

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E16 | 하위 도구가 없음: ① `GS_TOOL_BUDGETCTL`이 없는 경로 ② 어디서도 못 찾음 | ① `GS-U020` → **1**(다음 순위로 넘어가지 않음) ② `GS-T001` → **2**. 둘 다 원장 흔적 없음 | §4.2, §4.7 | `test_cli_doctor.test_e16_explicit_tool_path_missing`, `test_cli_doctor.test_e16_tool_not_found` |
| E17 | `--json` 출력 깨짐: ① `step` 0인데 마지막 줄이 JSON 아님(토큰 없음) ② `gate` 0인데 `reservation_id` 없음 | ① 리스를 잡았을 수 있으나 토큰이 없어 정리 불가 → **40**(리스 만료 후 다음 `step`이 14) ② 자식 미실행 → **2**, journal `fail none --retryable`, 예약 ID를 모르므로 `void` 불가 → 예약은 TTL 뒤 reap가 **추정액으로 정산**(§12 R10) | §5.3 보장 규칙, §6.5 JSON 파싱 | `test_runner_fake.test_e17_step_ok_without_token`, `test_runner_fake.test_e17_gate_ok_without_reservation` |
| E18 | DB 락·커밋 불명: budgetctl `gate` 5(S500 락 경합), run-journal `step` 3(STORE_UNKNOWN) | `gate` 5 → **20**(부르지 않음, journal `fail none --retryable`), `step` 3 → **2**. 설계서 실패 주입은 "모두 2 또는 40"이라 했으나 `gate` 5는 자식 미실행이 확실하므로 20으로 바꿨다(§9.3) | §5.3 (a)(c) | `test_runner_fake.test_e18_budget_locked_held`, `test_runner_fake.test_e18_journal_store_unknown_error` |
| E19 | 하위 도구가 멈춤(`subprocess_timeout_s` 초과) — 예: `step` 호출이 30초 응답 없음 | 프로세스 그룹 종료, 코드 −1 → 표에 없는 조합 → **2**(자식 미시작). 단 `step`이 커밋 후 멈췄다면 리스가 남아 있어 만료 후 비-pure는 `may_have_run=1` → 다음 실행 **40**(보수적, §12 R13) | §6.5 타임아웃, §5.2 세대 규칙 | `test_procs.test_tool_timeout_kills_group`, `test_runner_fake.test_e19_step_hang_unexpected` |
| E20 | `len(run_id)+len(step_id) > 120`(키 `gs:R/S`가 run-journal 128자 상한 초과) | `GS-U013` → **1**, 하위 호출 0회 | `_check_key` 115~121행, §5.2 | `test_contract.test_e20_key_length_budget` |
| E21 | `--key-input` 파일 내용이 바뀜: ① 직전 세대 FAILED(effect none) ② 직전 세대 COMPLETED | ① run-journal이 새 키로 새 세대 → 정상 실행 ② 16(KEY_MISMATCH) → **40**("새 step_id가 필요한지 사람이 판단") | `claim_step` 403~409·431~452행 | `(R) test_integration_real.test_e21_input_changed_after_failed`, `test_runner_fake.test_e21_input_changed_after_completed` |
| E22 | 운영자 셸에 `RUN_JOURNAL_UNATTENDED=1`·`RUN_JOURNAL_DB=…`이 남아 있음 | 도구 호출 env에서 제거 → 비-pure 단계가 승인 대기(11)로 빠지지 않고, 다른 원장을 가리키지 않음. 자식 env에는 그대로 전달 | §6.5 env 화이트리스트, `claim_step` 344행 | `test_procs.test_e22_env_whitelist_strips_journal_vars` |
| E23 | `retry: 2`인데 `idempotent: false`, `kind:"sse"`인데 `pure:false`, `"timeout": NaN`, 모르는 키 | 각각 `GS-E110`·`GS-E120`·`GS-E103`·`GS-E102` → **1**, 하위 호출 0회 | §5.1, §6.1 | `test_config.test_e23_cross_validation_errors` |

### 8.6 SSE·파일시스템·마무리

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E24 | SSE 1세대가 `[DONE]` 없이 끊김(sg 2) → 2세대 실행 | 1세대 **30**, `fail --effect none --retryable`. 2세대는 `stream/<R.S>/`가 있으므로 `--resume` 조립 → 이어 받아 완료 → **0** | §5.3 (e), stream-guard README 74행 | `(R) test_integration_real.test_e24_sse_eof_then_resume`(로컬 `http.server`) |
| E25 | SSE 2세대 전에 `data_file`(요청 본문)이 바뀌어 fingerprint 불일치 | sg 7(`SG-S005`) → **2**, `fail --effect none`(재시도 아님). 안내: 스트림 폴더를 지우거나 새 run | §5.3 (e) 7, stream-guard README 64행 | `test_runner_fake.test_e25_sse_fingerprint_mismatch_no_retry` |
| E26 | `ctx/`·`logs/` 쓰기 실패(디스크 가득·권한) — P3 이후, P4 직전 | ctx를 못 쓰면 shim을 띄우지 않음 → **2**, budget `void`, journal `fail --effect none --retryable` | §6.3 P4, P5 fail-closed | `test_runner_fake.test_e26_ctx_write_fails_before_exec` |
| E27 | 성공 뒤 `complete`가 실패(저널 락) | **40**(효과는 났는데 기록 실패). 다음 `step`은 14. 안내 문구는 `recover --effect applied --ref …` | §5.3 (b) | `test_runner_fake.test_e27_complete_fails_needs_human` |
| E28 | 성공 뒤 budget `ok`·`settle` 실패 | 판정 **0** 유지, `warnings`에 `GS-W031`/`GS-W032` | §5.3 (c) 마지막 행 | `test_runner_fake.test_e28_budget_finish_failure_keeps_ok` |
| E29 | 같은 초에 같은 단계가 P1에서 두 번 HELD → `pre-<UTC>.verdict.json` 이름 충돌 | 파일 이름을 `pre-<UTC 밀리초>-<pid>`로 만들고 `O_EXCL`로 생성. 충돌하면 접미사 `-1`. 판정 파일이 덮이지 않음 | §7.2 verdict 파일 | `test_cli_doctor.test_e29_pre_verdict_name_unique` |

**에지케이스 수: 30개**(E01~E29 + E05b).

## 9. 테스트 전략

| 층 | 무엇을 증명하나 | 하위 도구 | 자식 | 위치 | 대략 시간 |
|---|---|---|---|---|---|
| 단위·전수(§9.1) | 번역 행렬의 **모든 도달 가능 경로**에서 불변식 I1~I6 | 프로세스 안 `FakeTools`(서브프로세스 없음) | 가짜 | `test_translate`·`test_runner_fake.MatrixExhaustive` | < 20초 |
| 단위·프로세스(§9.1) | 실제 `subprocess`·shim·env·인코딩 경로 | `tests/fakes/fake_tool.py`(서브프로세스) | 스텁 스크립트 | `test_procs`·`test_shim`·`test_runner_fake` 시나리오 20개 | < 60초 |
| 통합(§9.2) | 실제 3도구 원장에 남는 상태 | 형제 폴더의 실제 도구 | 스텁 스크립트 | `test_integration_real` | < 5분(Windows 포함) |
| 실패 주입(§9.3) | 이상 응답이 0·10·20으로 새지 않음 | 가짜 + 실제 | 스텁 | 위 파일들에 분산 | — |
| selftest(§9.4) | 설치한 사용자가 네트워크·실제 DB 없이 계약 확인 | 패키지 내장 `_fakes` | 내장 스텁 | `python -m guarded_step selftest` | < 15초 |

### 9.1 단위 — 스텁 도구로 번역 행렬 전 조합

**두 종류의 가짜 도구**

| 가짜 | 형태 | 쓰는 곳 | 이유 |
|---|---|---|---|
| `FakeTools` | `Tools`와 같은 인터페이스(`journal`·`budget`·`circuit`)를 가진 파이썬 객체. 각본대로 `ProcResult`를 돌려주고 호출을 리스트에 기록. `circuit(run …)` 각본에 `spawn: true`면 shim의 `exec_main`을 **같은 프로세스에서** 직접 호출 | 전수 행렬 | 잎 수천 개를 서브프로세스로 돌리면 Windows에서 수십 분. 판정 로직만 검사 |
| `tests/fakes/fake_tool.py` | 실행 파일 하나가 `--as run-journal\|budgetctl\|circuit-guard\|stream-guard`로 네 도구를 흉내. 각본은 env `GS_FAKE_PLAN`(JSON 파일): `{"run-journal":{"step":[{"exit":0,"json":{…}}],"complete":[…]}, …}` 하위 명령별 **순서 큐**. 큐가 비면 exit 99(예상 밖). 모든 호출을 `GS_FAKE_LOG`(JSONL: 도구·argv·env 일부·시각)에 append. `circuit-guard run`은 각본이 `spawn:true`면 `--` 뒤 명령을 **실제로 실행**(shim이 진짜로 돈다) | 시나리오 20개, selftest | `procs`·`shim`·env 화이트리스트·마커 파일을 실제 프로세스 경계에서 확인 |

**전수 축(도달 가능한 경로만 DFS)**

| 축 | 값 | 개수 |
|---|---|---:|
| A 설정 프로필 | 비-pure·예산 없음 / 비-pure·예산 / pure·예산 / pure·예산 없음 / sse(pure)·예산 / `precheck:false` | 6 |
| B1 `cg_dry` | 0, 1, 3, 4, 6, 7, 99 | 7 |
| B2 `bc_status` | 0 깨끗, 0 global 킬, 0 job 킬, 0 model 킬, 0 session 킬, 0 쿨다운, 5, 6, 1, 99, 0+JSON 깨짐 | 11 |
| C `rj_step` | 0, 0+토큰 없음, 1, 2, 3, 4, 5→0, 5→5, 6, 10, 11, 12, 13, 14, 15, 16, 17, 99 | 18 |
| D `bc_gate` | 0, 0+`idempotent_hit`, 0+JSON 깨짐, 3×{D001, D002, D003, D004, D005}, 1, 2, 4, 5, 6, 99 | 16 |
| E `cg_run`+shim | 0(child 정상), 0(child.json 없음), 2, 5, 3, 4, 1, 6±마커, 7±마커, 130±마커, 99±마커, intent 실패(rj 3), intent 실패(rj 14) | 17 |
| E' 자식 결과 | `GS_RESULT_OUT` 없음 / applied+ref / none / 깨짐, `GS_USAGE_OUT` 없음 / 유효 / 일부 깨짐 | 4×3 |
| F 마무리 | `complete` 0/13/3, journal `fail` 0/≠0, budget `ok`·`settle`·`void`·`fail` 0/≠0 | 경로별 |

- DFS는 각 단계에서 `rule.block != NEXT`면 잎으로 끝낸다. 잎마다 아래 불변식을 검사한다.
- 잎 수는 테스트가 계산해 출력하고, 상수 `EXPECTED_LEAVES`(M1 끝에 실제 값으로 고정)와 **정확히 같아야** 통과한다. 줄어들면 축이 조용히 빠진 것이고, 늘면 번역표가 바뀐 것이므로 둘 다 사람이 상수를 의식적으로 고치게 한다.

**불변식(모든 잎·모든 시나리오·모든 통합 테스트 공통 검사 함수 `assert_invariants`)**

| ID | 불변식 | 검사 방법 |
|---|---|---|
| I1 | 블록 20이면 shim 마커·자식 마커가 **없다** | `ctx/*.started` 없음, 스텁 자식의 `markers/` 개수 불변 |
| I2 | 블록 40이면 그 실행의 어떤 journal 호출에도 `--retryable`이 없다 | 호출 로그 검사 |
| I3 | 표에 없는 (호출, 코드)는 블록 0·10·20을 내지 않는다 | `translate` 0~255 속성 테스트 + DFS의 99 값 |
| I4 | 블록 0이면 `complete`가 정확히 1회 호출됐고 0을 받았다 | 호출 로그 |
| I5 | `step` 0으로 리스를 잡은 실행은 `complete` 또는 `fail` 중 **정확히 하나**를 부른다(그 호출이 실패하면 블록 40) — 리스 누수 없음. 예외: 토큰을 못 읽은 E17① | 호출 로그 |
| I6 | 예약 ID를 얻은 실행은 shim 시작 후 `void`를 부르지 않는다(이미 불렀을 수 있는 지출을 지우지 않음) | 호출 로그 + 마커 |

**시나리오 20개(`test_runner_fake`, 서브프로세스 가짜 도구)** — §6.6 S01~S12 + E01·E04·E09·E12·E17·E22·E25·E26. 각 시나리오는 각본 JSON 파일(`tests/fakes/plans/*.json`) 하나로 정의해 selftest와 공유한다.

### 9.2 통합 — 실제 3도구, 임시 디렉터리 5시나리오

**공통 픽스처** (`test_integration_real.RealToolsCase.setUp`)

| 항목 | 값 |
|---|---|
| 도구 | 형제 폴더 `../run-journal`·`../budgetctl`·`../circuit-guard`·`../stream-guard`. 없으면 skip, `GUARDED_STEP_REQUIRE_TOOLS=1`이면 실패 |
| `GS_HOME` | `tempfile.mkdtemp()`, 테스트마다 새로. `tearDown`에서 삭제(실패 시 `GS_KEEP_HOME=1`이면 보존 경로 출력) |
| 자식 | `tests/fixtures/child_stub.py --mode ok\|fail\|sleep N\|wait-kill --markers DIR --pid-file F --usage USD --result-effect applied\|none` — 실행될 때마다 `markers/<uuid>` 파일 1개를 만든다(실행 횟수의 증거) |
| 단언 방법 | **원장 파일을 직접 열지 않는다**(P3). 각 도구 CLI로 묻는다: `run-journal --db J --json inspect R --step S --generations`, `budgetctl --db B --json status`(지출 합계), `circuit-guard status --json`(env `CIRCUIT_GUARD_DB`). 예약 행 상태를 묻는 CLI는 §12 U06 |
| 서킷 설정 | 시나리오 ②용으로 최소 호출 수 2·실패율 50%의 circuit-guard 설정 파일을 임시 디렉터리에 쓴다(키 이름은 §12 U05) |
| 예산 설정 | `budgetctl --db B price set stub-model --in 1 --out 1`, 시나리오 ④는 `budgetctl --db B limit --scope job --key it-job --window day --max-usd 0.10` |

| # | 시나리오 | 절차 | 단언 | 설계서 §1 B1 대비 |
|---|---|---|---|---|
| ① | 성공 | 비-pure·예산 단계, 자식 `--mode ok --usage 0.0100 --result-effect applied` | exit 0. journal: 세대 1 `COMPLETED`, effect applied, ref 일치. budget: 지출 0.0100(추정 0.05가 아님). circuit: closed. 마커 1 | 같음 |
| ② | 연속 실패 → 서킷 open → HELD | 자식 `--mode fail`로 run R1·R2(서로 다른 run) 실행 → 둘 다 30. 이어 R3 실행 | R3 exit **20**, 마커 수 2 그대로(**R3의 자식 미실행**). R3의 journal에는 run이 없음(P1에서 멈춤 — 시도 미소모). `--no-precheck`로 R4 실행 시에도 20이고 R4 세대 1은 `fail none --retryable`로 세대 2 PENDING | 같음 + `--no-precheck` 변형 추가 |
| ③ | intent 뒤 자식 강제 종료 → 재실행 차단 | 비-pure, 자식 `--mode wait-kill`(PID 파일을 쓰고 대기). 테스트가 PID 파일을 보고 POSIX `SIGKILL` / Windows `os.kill(pid, SIGTERM)`(=`TerminateProcess`) | 1회차 exit **30**, journal effect `UNCERTAIN`. 2회차 같은 명령 exit **40**, 마커 수 1 그대로 | 같음. Windows 대체 방식 명시(Q8) |
| ④ | 예산 한도 | job 한도 $0.10, 추정 $0.05, 자식 usage 미보고. run R1·R2·R3 차례 실행 | R1·R2 exit 0, R3 exit **20**(`BC-D003`), R3 마커 없음. R3 journal: 세대 1 `fail none --retryable` → 세대 2 PENDING | 같음 |
| ⑤a | 저널 유실 → 같은 세대 재실행 | ① 실행 후 `journal.db*`·`journal.anchor` 삭제, 같은 명령 재실행 | exit **40**(`idempotent_hit` 또는 `BC-D005`), 마커 수 1 그대로 | **차이**: 설계서는 "BC-D005로 20". 이 Plan은 D005를 "이미 실행됐을 수 있음"으로 보고 40(§5.3 (c)). 자식 미실행이라는 핵심 단언은 같다 |
| ⑤b | 저널 DB만 유실(앵커 유지) | ⑤a에서 `journal.anchor`는 남김 | exit ∈ {2, 40}, 마커 수 1 그대로. 실제 코드는 §12 U03에서 확정 후 하나로 고정 | 추가 |

§8의 `(R)` 표시 에지케이스(E01·E02·E03·E06·E10·E21·E24)도 같은 픽스처로 돈다. 통합 테스트 총수: 6(①~⑤b) + 8 = **14개**.

### 9.3 실패 주입 목록

| ID | 주입 | 방법 | 기대 블록 | 층 |
|---|---|---|---|---|
| F01 | 도구 미설치(3도구 각각) | `GS_TOOL_*`를 빈 임시 디렉터리로 + 형제 탐색 끄기(`GS_NO_SIBLING=1`, 테스트 전용 아님: 운영에서도 탐색 범위를 좁힐 때 씀) | 2(`GS-T001`), 명시 경로가 없으면 1(`GS-U020`) | 단위·통합 |
| F02 | `--json` 출력 깨짐 — 호출 6곳(`cg_dry`·`bc_status`·`rj_step`·`bc_gate`·`cg_run`·`complete`) 각각 | `fake_tool` 각본 `"stdout_raw": "not json"` | `cg_dry`·`bc_status`·`rj_step` 이전: 2 / `rj_step` 0 이후: 40(E17) / `bc_gate`: 2 / `cg_run`: 마커 있으면 40 / `complete`: 40 | 단위 |
| F03 | DB 락 | 실제: 다른 프로세스가 `budget.db`에 `BEGIN EXCLUSIVE`를 잡고 대기 / 가짜: `gate` exit 5, `step` exit 3 | `gate` 5 → **20**, `step` 3 → 2. **설계서("모두 2 또는 40")와 차이**: `gate` 5는 자식 미실행이 확실하므로 HELD가 정확하다 | 단위·통합 |
| F04 | 하위 도구 멈춤 | `fake_tool` 각본 `"sleep": 5`, `subprocess_timeout_s: 0.5` | 2(자식 미시작) / P4 이후면 40 | 단위 |
| F05 | 하위 도구 stdout 2 MiB | 각본 `"stdout_bytes": 2097152` | 1 MiB에서 자름, 마지막 줄 JSON 파싱 실패 → F02와 같은 블록 | 단위 |
| F06 | 남의 DB | `budget.db` 자리에 run-journal이 만든 DB | `run`: budgetctl 6(`BC-S404`) → 2. `doctor`: D09 FAIL → 20 | 통합 |
| F07 | 세 DB 경로가 같은 파일 | `--tool` 대신 설정으로 같은 경로 강제(테스트 전용 env 없이 `GS_HOME`에 하드링크) | `doctor` D13 FAIL → 20 | 단위 |
| F08 | `GS_HOME` 읽기 전용 | POSIX `chmod 0500`, Windows는 skip(ACL 조작은 CI 권한 밖) | `run` 2(흔적 없음), `doctor` D12 FAIL | 단위 |
| F09 | 자식 실행 파일 없음 | `-- no-such-binary` | shim이 **intent 전에** `shutil.which`로 확인 → `phase:"exec_not_found"`, shim exit 87 → 블록 **1**, budget `void`, journal `fail none --retryable`. intent를 잡은 뒤 실패해서 40이 되는 것을 막는다 | 단위·selftest |
| F10 | cron이 guarded-step에 SIGTERM(P4 도중) | 테스트가 `run`을 띄우고 shim 마커를 본 뒤 SIGTERM(Windows: `CTRL_BREAK_EVENT`) | runner는 circuit-guard 프로세스 그룹에 전달하고 최대 10초 기다린 뒤 정상 번역 → 30 또는 40. 0은 금지 | 단위 |
| F11 | 자식 로그 폭주 | 스텁이 stdout 10 MiB | 로그 파일 1 MiB + 잘림 표시, 판정 불변 | 단위 |
| F12 | 저널 무결성 손상 | 실제 `journal.anchor` 내용 변조 | `step` 4 → 2, 자식 미실행 | 통합 |
| F13 | 하위 도구 예상 밖 코드 99·255·−1 | 각본 | 속성 테스트와 같음: 2 또는 40 | 단위 |

### 9.4 selftest S01~S12

`python -m guarded_step selftest`는 `GS_HOME`을 새 임시 디렉터리로 만들고, 패키지 내장 `guarded_step/_fakes/`(= `tests/fakes/fake_tool.py`와 같은 코드, 각본 12개 내장)를 도구 경로로 지정해 **실제 서브프로세스로** `run`을 돌린다. 네트워크·실제 DB·형제 폴더를 쓰지 않으므로 하위 도구가 깨져 있어도 결과가 같다.

| ID | 시나리오 | 각본 요약 | 기대 exit | 추가 단언 |
|---|---|---|---:|---|
| S01 | 성공 | 모두 0, shim 실제 실행, 스텁 자식이 result·usage 기록 | 0 | `complete --effect applied --ref` 호출, `settle` 호출, I4 |
| S02 | 서킷 열림 | `cg_dry` 3 | 20 | 하위 호출 1회뿐, 자식 마커 없음(I1) |
| S03 | 킬 스위치 | `bc_status` 0 + `kill_switches:[{"scope_key":"job:J"}]` | 20 | journal 호출 0회 |
| S04 | 이미 완료 | `rj_step` 10 | 10 | budget·circuit 호출 0회 |
| S05 | intent 후 자식 실패 | `cg_run` 2, shim이 intent 0 뒤 자식 exit 1 | 30 | `fail --effect unknown`(재시도 없음), budget `fail` |
| S06 | 결과 모름 | `rj_step` 14 | 40 | 텍스트 출력에 `확인:`·`정리:` 두 줄 |
| S07 | 이미 정산된 예약 | `bc_gate` 3 + `BC-D005` | 40 | `fail --effect unknown`, 자식 마커 없음 |
| S08 | 멱등 적중 | `bc_gate` 0 + `idempotent_hit:true` | 40 | 위와 같음 |
| S09 | circuit 판정 불가·shim 미시작 | `cg_run` 6, `spawn:false` | 2 | `void` + `fail none --retryable` |
| S10 | circuit 판정 불가·shim 시작 | `cg_run` 6, `spawn:true` | 40 | `void` 없음(I6), `fail --effect unknown` |
| S11 | 기록 실패 | 성공 경로 + `complete` 3 | 40 | 사유 "effect done but complete failed" |
| S12 | 예상 밖 코드 | `rj_step` 99 / `cg_run` 99+마커 | 2 / 40 | 두 하위 케이스 모두 0·10·20이 아님(I3) |

출력: `PASS S01 성공 경로` 형식 12줄 + `selftest: 12/12`. 하나라도 다르면 `FAIL S07 expected 40 got 20 (calls: …)`와 exit 7.

### 9.5 CI 매트릭스 의존 규칙

루트 `ci.yml`의 변경은 §1.3 예외 2의 두 군데뿐이다.

**① `TOOLS`에 1행 + 의존 블록 1개** (`select` job의 파이썬 안)

```python
TOOLS = [ …기존 13개…, "guarded-step" ]

# 블록 → 그 블록이 서브프로세스로 부르는 도구. 이 도구가 바뀌면 블록도 돌린다.
DEPENDENTS = {
    "guarded-step": {"run-journal", "budgetctl", "circuit-guard", "stream-guard"},
}
# emit(selected, …) 직전에:
for block, deps in DEPENDENTS.items():
    hit = sorted(deps.intersection(selected))
    if hit and block not in selected:
        selected.append(block)
        extra.append(f"{block}(의존: {', '.join(hit)})")
```

| 바뀐 경로 | 돌리는 도구 | 이유 |
|---|---|---|
| `guarded-step/**`만 | `guarded-step` | 어댑터만 바뀜. 통합 테스트가 형제 폴더의 현재 도구로 돈다 |
| `run-journal/**`(또는 budgetctl·circuit-guard·stream-guard) | 그 도구 + `guarded-step` | 하위 CLI 계약 변경을 같은 PR에서 잡음(§4.5) |
| 그 밖의 도구만(예: `merge-gate/**`) | 그 도구만 | guarded-step과 무관 |
| 도구 밖 경로·`workflow_dispatch` | 전체(14개) | 기존 규칙 그대로. `TOOLS`에 들어갔으므로 자동 포함 |

**② `test` job의 `case` 두 곳에 `guarded-step)` 분기**

```bash
# Unit tests
guarded-step) GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest discover -s tests ;;

# Selftest / doctor
guarded-step)
  python -m guarded_step selftest
  # 설정 없이 도는 doctor: D02 SKIP, D12는 Windows에서 WARN(10)일 수 있다 → 0과 10만 통과
  rc=0; python -m guarded_step --home "$RUNNER_TEMP/gs-home" doctor --json || rc=$?
  test "$rc" -eq 0 -o "$rc" -eq 10
  ;;
```

- 매트릭스는 기존과 같이 `ubuntu-latest` × `windows-latest`. Windows에서 통합 ③은 §9.2의 대체 방식으로 돈다. skip을 실패로 바꾸는 env 때문에 Windows에서 "형제 폴더가 안 보여서 조용히 통과"할 수 없다.
- `reason` 문자열의 "전체 13개 도구"는 고치지 않는다(동작이 아닌 문구, §1.3 예외 범위를 넓히지 않음). 대신 의존 추가 사유를 `reason`에 덧붙인다.
- §1.3의 "기존 도구 diff 0줄" 검사는 **CI에 넣지 않는다**. 이후 PR은 하위 도구를 정당하게 고칠 수 있으므로, 이 PR의 수용 기준(§11 AC09)으로만 확인한다.

## 10. 구현 순서

§0 마일스톤 표의 상세판이다. 모든 명령은 `guarded-step/` 안에서, `PYTHONPATH=.`로 실행한다. LOC는 §3 파일별 추정의 합이다(패키지 2,040 / 테스트 1,830).

| M | 기간 | 산출물(파일) | 검증 명령 | 예상 LOC(패키지 / 테스트) | 종료 게이트(다음 M으로 넘어가는 조건) |
|---|---|---|---|---|---|
| M0 | D1~D2 | `errors.py`·`contract.py`·`config.py`·`translate.py`·`__init__.py`·`__main__.py` / `test_translate.py`·`test_config.py`·`test_contract.py`. **먼저 할 일**: §12 U02(budgetctl `--idem-key`·stream-guard `--run-id` 상한)를 코드에서 읽고 `contract.py` 정규식에 반영 | `python -m unittest tests.test_translate tests.test_config tests.test_contract -v` | 610 / 480 | §5.3 표의 모든 행이 `TABLE`에 있고 행마다 테스트 1개 이상. 0~255 속성 테스트(I3) 통과. `test_doc_table_in_sync`는 이 시점엔 Plan §5.3을 파싱(ARCHITECTURE.md는 M4) |
| M1 | D3~D5 | `procs.py`·`tools.py`·`shim.py`·`runner.py`·`cli.py`(`run`만) / `fakes/fake_tool.py`·`fakes/plans/*.json`(20개)·`test_procs.py`·`test_shim.py`·`test_runner_fake.py`(전수 DFS + 시나리오 20) | `python -m unittest tests.test_procs tests.test_shim tests.test_runner_fake -v` | 1,050 / 850 | 전수 DFS 잎 수를 `EXPECTED_LEAVES`로 고정하고 모든 잎에서 I1~I6 통과. 시나리오 20개 통과. ubuntu·Windows 로컬(또는 임시 CI 브랜치)에서 `test_procs` 통과 |
| M2 | D6~D8 | `test_integration_real.py`(14개) + `tests/fixtures/child_stub.py`. runner 수정은 통합에서 드러난 것만(~50줄, 위 1,050에 포함). `docs/UPSTREAM.md`에 사실 2와 U03·U05·U06·U07 결과 기록 | `GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest tests.test_integration_real -v` | 0(+수정) / 350 | §9.2 ①~⑤b 6개 + `(R)` 에지케이스 8개 통과. ⑤b 기대값을 하나로 고정. 실패 시 원장 상태를 CLI로 단언하는 헬퍼가 모든 테스트에서 쓰임 |
| M3 | D9~D10 | `doctor.py`(D01~D14)·`selftest.py`·`_fakes/`·`cli.py`(`status`·`doctor`·`selftest`) / `test_cli_doctor.py`. Windows 대응(`taskkill`, cp949, `CTRL_BREAK_EVENT`) 마무리 | `python -m guarded_step selftest` · `python -m guarded_step --home "$T" doctor --json` · `python -m unittest tests.test_cli_doctor -v` (ubuntu·windows) | 380 / 150 | 두 OS에서 selftest `12/12`. doctor가 F01·F06·F07·F08 주입을 각각 FAIL로 보고. `status` 경보 GS-A001~A004 테스트 통과 |
| M4 | D11~D14 | `README.md`·`docs/ARCHITECTURE.md`(§5.3 행렬·§8 표 정본)·`reports/timing.md`·`guarded-step.json` 예시·`bin/` 래퍼 / 루트 `ci.yml`(§9.5)·루트 `README.md` 1행. 선택: `replay`(~80줄, 시간이 남을 때만) | 루트 CI 전체 green + `for i in $(seq 50); do python -m guarded_step --json run --timing …; done` OS 2 × 경로 3(OK·HELD·FAILED) | 0(+replay 80) / 0 | §11 수용 기준 전부 체크. `reports/timing.md`에 p50·p95 6행 |

**순서를 이렇게 둔 이유**

1. **M0에 번역표부터**: 블록의 정확성은 "표가 맞는가"와 "표대로 부르는가" 두 가지다. 표를 데이터로 먼저 고정하면 M1의 runner는 표를 따르기만 하면 되고, 속성 테스트(I3)가 M1 이후 모든 변경을 감시한다.
2. **M1에서 실제 도구 전에 가짜 도구**: 실제 도구로는 `rj_step` 15·17, `cg_run` 7 같은 "나오면 안 되는" 코드를 재현할 수 없다. 전수 DFS가 먼저 있어야 M2 통합에서 실패했을 때 "번역 문제"와 "도구 계약 오해"를 가를 수 있다.
3. **M2를 M3(doctor·selftest)보다 먼저**: 통합 테스트가 §12의 미확인 4건(U03·U05·U06·U07)을 확정한다. doctor의 검사 항목(D07 최소 버전, D14 교차 검사)은 그 결과에 의존한다.
4. **M4는 문서·측정만**: 코드 기능을 M4에 남기지 않는다. 일정이 밀리면 `replay`를 빼고, 그래도 밀리면 doctor D14 → D11 순으로 WARN 수준 구현으로 낮춘다(§12 R15).

**일정 버퍼**: M0~M3 합계 10일 중 실제 코딩 추정은 8일. 남는 2일은 M2의 미확인 확정(하위 도구 코드 읽기)에 쓴다.

## 11. 수용 기준

모든 항목은 아래 명령의 종료 코드·출력으로 판정한다. `T`는 새 임시 디렉터리, 작업 디렉터리는 따로 적지 않으면 `guarded-step/`이다. "기대"가 맞지 않으면 미완료다.

**기능·불변식**

- [ ] **AC01** 전체 단위·통합 테스트가 skip 없이 통과 — `GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest discover -s tests -v 2>&1 | tee /tmp/gs-ut.log; echo $?` → `0`, 그리고 `grep -cE 'skipped|expected failure' /tmp/gs-ut.log` → `0`
- [ ] **AC02** 번역 행렬 전수 DFS — `python -m unittest tests.test_runner_fake.MatrixExhaustive -v` → exit 0, 출력에 `leaves=<EXPECTED_LEAVES>`와 `invariants I1-I6 ok`
- [ ] **AC03** 예상 밖 코드가 0·10·20으로 새지 않음 — `python -m unittest tests.test_translate.TranslateProperty -v` → exit 0(호출 종류 전부 × 0~255 × 마커 유무)
- [ ] **AC04** 통합 5시나리오 — `GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest -v -k test_s1_ -k test_s2_ -k test_s3_ -k test_s4_ -k test_s5 tests.test_integration_real` → exit 0, `Ran 6 tests`
- [ ] **AC05** HELD에서 자식 미실행(불변식 ①)을 실제 도구로 — AC04의 `test_s2_*`·`test_s4_*` 로그에 `markers before=N after=N`(같은 값) 출력
- [ ] **AC06** NEEDS_HUMAN 뒤 자동 재실행 없음(불변식 ②) — `test_s3_*`가 2회차 exit `40`과 `markers=1`을 단언(AC04에 포함, 로그로 확인)
- [ ] **AC07** §8 에지케이스 30개의 테스트가 모두 존재하고 통과 — `python -m unittest tests.test_cli_doctor.TestPlanCoverage -v` → exit 0(`docs/ARCHITECTURE.md` 에지케이스 표의 테스트 이름을 읽어 `unittest` 로더로 각각 찾고 실행)
- [ ] **AC08** CLI와 라이브러리 판정 일치 — `python -m unittest tests.test_cli_doctor.CliApi.test_cli_and_api_same_verdict -v` → exit 0

**무수정 계약**

- [ ] **AC09** 기존 13개 도구 무수정 — 저장소 루트에서 `git diff --stat main...HEAD -- agent-hooks bridge-mem budgetctl circuit-guard cron-guard exec-critic hobble-audit merge-gate output-guard prefix-guard py-codegraph run-journal stream-guard` → 출력 없음
- [ ] **AC10** 루트 변경이 예외 범위 안 — `git diff --name-only main...HEAD | grep -v '^guarded-step/'` → `.github/workflows/ci.yml`, `README.md`, `docs/` 아래 파일(`WINDOWS.md`·이 Plan·설계서)만

**selftest·doctor·status**

- [ ] **AC11** selftest — `python -m guarded_step selftest --json` → exit 0, `"passed":12`, `"failed":[]`
- [ ] **AC12** doctor 정상 — `python -m guarded_step --home "$T" doctor --json; echo $?` → `0` 또는 `10`, JSON `"ok":true`
- [ ] **AC13** doctor가 남의 DB를 잡음 — `PYTHONPATH=../run-journal python -m run_journal --db "$T/budget.db" init && python -m guarded_step --home "$T" --config tests/fixtures/budget-step.json doctor --json; echo $?` → `20`, `checks[]`에 `{"id":"D09","status":"FAIL"}`
- [ ] **AC14** status 경보 — `python -m unittest tests.test_cli_doctor.StatusAlerts -v` → exit 0(GS-A001~A004 각각 발생·미발생 경계값)

**계약·이식성**

- [ ] **AC15** 표준 라이브러리만 — `python -m unittest tests.test_cli_doctor.TestStdlibOnly -v` → exit 0(`ast`로 `guarded_step/` 전 import를 모아 `sys.stdlib_module_names`와 패키지 자신 외에 없음)
- [ ] **AC16** 3.10 하한 — `grep -rnE 'tomllib|ExceptionGroup|datetime\.UTC|TaskGroup' guarded_step/` → 출력 없음, 그리고 `python3.10 -m compileall -q guarded_step`(설치돼 있을 때) → exit 0
- [ ] **AC17** 번역표 문서·코드 동기화 — `python -m unittest tests.test_translate.test_doc_table_in_sync -v` → exit 0
- [ ] **AC18** 사용법 오류는 1, traceback 없음(argparse 오류도 `cli.py`가 `error [GS-U001]: …`로 감쌈) — `python -m guarded_step run 2>err.txt; echo $?` → `1`, `grep -c Traceback err.txt` → `0`, `grep -c 'error \[GS-' err.txt` → `1`

**CI·측정·문서**

- [ ] **AC19** 루트 CI에서 두 OS 통과 — `B=$(git branch --show-current); RID=$(gh run list --workflow ci --branch "$B" --limit 1 --json databaseId --jq '.[0].databaseId'); gh run view "$RID" --json conclusion --jq .conclusion` → `success`, `gh run view "$RID" --json jobs --jq '[.jobs[].name | select(startswith("guarded-step"))] | length'` → `2`
- [ ] **AC20** 의존 트리거 — 검증용 브랜치 `ci-probe/guarded-step-deps`에서 `run-journal/README.md` 끝에 빈 줄 1개만 추가해 PR을 연 뒤 `RID=$(gh run list --workflow ci --branch ci-probe/guarded-step-deps --limit 1 --json databaseId --jq '.[0].databaseId'); gh run view "$RID" --log | grep -cE 'tools:.*run-journal.*guarded-step'` → 1 이상. 확인 후 PR 닫고 브랜치 삭제
- [ ] **AC21** 오버헤드 측정 — `grep -cE '^\| (linux|windows) \| (OK|HELD|FAILED) \|' reports/timing.md` → `6`, 각 행 p95 ≤ 3000ms. 넘는 행이 있으면 같은 파일에 §4.1 완화 조치를 적용한 재측정 행이 있음
- [ ] **AC22** README 필수 절 — `grep -cE '^## (설치 없이 실행|명령|종료 코드|자식 계약|상태 디렉터리와 백업|한계)' README.md` → `6`

**수용 기준 수: 22개**(AC01~AC22).

**수용 기준에 넣지 않은 것과 이유**

| 항목 | 이유 |
|---|---|
| `replay` 명령 | M4 선택 기능(§10). 구현하면 `python -m guarded_step replay --ctx … --json` → `"diff":[]`를 AC23으로 추가 |
| 오라클 A1 실측 | 서버 미확보(§12 U09). Linux 수치는 CI `ubuntu-latest` 러너 값으로 대신하고, 확보 후 `reports/timing.md`에 행만 추가 |
| 실제 외부 API(메일·LLM) 호출 | 네트워크 0 원칙(§1.4). 자식 계약 준수는 guarded-step이 강제할 수 없는 영역(§5.5 한계) |

## 12. 위험·미확인

### 12.1 위험

| ID | 위험 | 영향 | 가능성 | 완화 | 확인 시점 |
|---|---|---|---|---|---|
| R01 | 단계당 오버헤드 p95가 3초를 넘음(Windows는 파이썬 기동이 더 느림) | 짧은 주기 cron에서 지연 누적 | 중 | §4.1 순서대로 `precheck:false` → `cooldown:null`. 그래도 넘으면 측정값과 함께 README 한계에 적고, import 전환은 하지 않음(P1) | M4 |
| R02 | HELD 경쟁(E01)·예산 거절이 시도를 소모해 DEAD_LETTER로 승격(E04) | 일시 장애가 사람 일감이 됨(설계서 F2가 막으려던 것) | 중 | `max_attempts` 기본 3, P1 사전 조회로 장기 장애는 시도 미소모, `GS-A004` 경보 | M1(DFS), M2 |
| R03 | `unknown` 기본값 때문에 NEEDS_HUMAN이 쌓여 아무도 안 봄 | 진짜 결과 모름이 묻힘 | 중 | §4.6 상한 경보(GS-A001·A002), `effect:"none"` 신고 경로 | M3 |
| R04 | 자식이 `GS_EXTERNAL_KEY`를 공급자에 넘기지 않음 | 40 이후 사람이 공급자 콘솔에서 직접 확인해야 함 | 높음(계약을 강제할 수 없음) | README 자식 계약 절 맨 앞에 의무로, 예시 스크립트(`examples/send_mail.py`)가 헤더로 넘기는 모양 제시. 미지원 공급자용 선조회 훅은 범위 밖(§13 1행) | M4 |
| R05 | 자식이 실제로는 보냈는데 `effect:"none"`을 거짓 신고 | 재시도 세대가 다시 보냄(중복 발송) | 낮음 | 계약에 "외부 호출 시작 전 판단 가능한 경우만"(§5.5 한계 3). 실패 경로에서 `none`을 **추정하지 않음**(§4.6) | M4 문서 |
| R06 | 하위 도구의 CLI·종료 코드·`--json` 필드가 바뀜 | 어댑터가 조용히 잘못 번역 | 중 | CI 의존 트리거(§9.5), `doctor` D07 최소 버전, 필드 누락은 "표에 없는 조합"으로 2/40(P5) | M3, 상시 |
| R07 | 설계서와 다른 판정 2건: 통합 ⑤(설계서 20 → 이 Plan 40), DB 락 `gate` 5(설계서 "2 또는 40" → 이 Plan 20) | 리뷰어가 설계서 기준으로 테스트를 "틀렸다"고 볼 수 있음 | — | §9.2·§9.3에 차이와 근거 명시. 구현 PR 설명에 같은 2줄. 설계서 개정은 이 PR 범위 밖(설계서는 기록 문서로 둠) | M2 |
| R08 | run-journal이 나중에 사실 2(열린 intent의 `fail --effect none`)를 고치면 shim 우회가 불필요해지거나 동작이 바뀜 | 통합 테스트 실패 또는 설계 부채 | 낮음 | `docs/UPSTREAM.md`에 사실 2와 재현 절차, 통합 E01이 회귀 감시. 고쳐져도 shim 방식은 여전히 옳음(intent가 실제 기동과 같은 경계) | M2 |
| R09 | `ctx/`·`logs/`·`verdict.json`이 무한히 쌓임(보존 정책 없음, §7.2) | 디스크 사용 증가, `status` 집계 느려짐 | 높음(장기) | README에 정리 명령(`find "$GS_HOME/ctx" "$GS_HOME/logs" -mtime +30 -delete`, Windows `forfiles` 예)을 적고, `doctor` D12가 `ctx/` 파일 1만 개 이상이면 WARN. `status`는 `--since` 창 밖 파일을 열지 않음(파일 이름의 시각으로 거름) | M3 |
| R10 | `gate` 0인데 `reservation_id`를 못 읽음(E17②) → 예약을 `void`할 수 없음 | 부르지 않은 호출의 추정액이 TTL 뒤 `settle_est`로 지출에 잡힘 | 낮음 | 경고 `GS-W012`에 `idem_key`를 남겨 운영자가 `budgetctl` 쪽에서 찾을 수 있게 함. 손실 상한 = 그 단계 `est_usd` | M1 |
| R11 | Windows `taskkill /F /T`가 shim의 `child.json` 쓰기 도중 트리를 죽임 | 결과 파일 없음 | 중 | 임시 파일 → `os.replace` 원자적 쓰기라 부분 파일은 없음. 없음은 `started=True`·`child=None` → 30(unknown) 또는 40으로 보수 처리 | M3 |
| R12 | shim의 intent 실패가 circuit-guard 창에 실패 1건으로 집계됨(§6.4 감수) | 서킷이 저널 문제로 열릴 수 있음 | 낮음 | intent 실패는 저널 락·손상 때만. 결과 JSON `phase:"intent_failed"`로 구분해 `status`에 따로 셈 | M1 |
| R13 | `step` 호출이 커밋 후 멈춰 타임아웃(E19) → 리스가 남아 비-pure 단계는 다음 실행이 40 | 하위 도구 지연 하나가 사람 일감이 됨 | 낮음 | `subprocess_timeout_s` 기본 30초(저널 호출은 보통 수십 ms). 경고에 "리스 만료 후 `run-journal inspect`" 안내 | M1 |
| R14 | `budget.db` 단독 복원 시 한도 초과(E06) — guarded-step이 감지 불가 | 그 창의 지출 상한 무력화 | 낮음 | §4.4·§4.7 "디렉터리 통째로 복원" 규칙, README 운영 절차 | M4 문서 |
| R15 | 2주 일정 초과 — 추정 LOC 3,870(패키지 2,040 + 테스트 1,830)이 설계서 추정(약 1,300)의 3배 | M4 지연 | 중 | §10 축소 순서: `replay` 제외 → doctor D14 → D11을 WARN 수준으로. 불변식·통합 5시나리오·selftest는 축소 대상이 아님 | M2 끝에 판단 |

### 12.2 미확인(코드·문서로 확인할 것)

| ID | 미확인 | 왜 중요한가 | 확인 방법 | 확인 시점 | 상태 |
|---|---|---|---|---|---|
| U01 | run-journal id·멱등 키 상한 | `gs:R/S` 길이 검증 | `journal.py` 24행 `RUN_ID_RE`, 115~121행 `_check_key` | — | **확인 완료**: id 128자, 키 128자 → `len(run)+len(step) ≤ 120`(§5.2, E20) |
| U02 | budgetctl `--idem-key`, stream-guard `--run-id`의 길이·문자 상한 | `gs/R/S/g<gen>`(최대 약 130자)·`R.S`가 거절되면 2/1로 끝남 | `budgetctl/budgetctl/` 인자 검증 함수, `stream_guard` run-id 정규식 읽기 | M0 첫날 | 미확인 |
| U03 | `journal.db`만 지우고 `journal.anchor`를 남겼을 때 run-journal 동작(4인가, 새 체인 수용인가) | 통합 ⑤b 기대값 | 실제 도구로 재현 + `store.py` 앵커 검사 읽기 | M2 | 미확인(테스트는 {2, 40} 집합으로 단언 중) |
| U04 | 각 도구 `--version` 출력 형식, 최소 버전 | doctor D07 | run-journal은 `run-journal <ver>`(`cli.py` 75~76행) 확인. 나머지 3개는 `--version` 실행 | M3 | 일부 확인 |
| U05 | circuit-guard 브레이커 임계값 설정 방법(설정 파일 키, 최소 호출 수) | 통합 ② 픽스처 | circuit-guard README 설정 절과 `config.py` | M2 | 미확인 |
| U06 | budgetctl에서 예약 한 건의 상태(`reserved`/`settled`/`void`)를 묻는 CLI | 통합 단언(P3 때문에 DB 직접 조회 금지) | budgetctl `cli.py` 하위 명령 목록 | M2 | 미확인. 없으면 `--json status`의 지출 합계로 단언하고 `UPSTREAM.md`에 기록 |
| U07 | stream-guard fingerprint 구성 요소(URL·메서드·본문 바이트 포함 여부) | E25 재현, `--resume` 판단 | `stream_guard` 저장소 코드 | M2 | 미확인 |
| U08 | circuit-guard `run --dry-run --json` 출력 필드 | P1 HELD 판정·`retry in Ns` 문구 | `circuit_guard/cli.py` 86·260·293~297행 | — | **확인 완료**: `dry_run`·`state`·`called:false`·`attempts:0`·`outcome:"dry_run"`·`exit_code`. `retry_after`는 `_dry_run` 반환값에 있음 |
| U09 | 오라클 A1 서버 확보 | Linux 실측 | — | 확보 시 | 미확보. CI 러너로 대체(§11) |
| U10 | `run-journal inspect`의 `--uncertain`·`--held`·`--limit`·`--generations` 옵션 존재·조합 | `status`·NEEDS_HUMAN 안내 문구 | `run_journal/cli.py` inspect 파서 | M3 | 미확인(`--uncertain --json`은 설계서에서 사용 확인) |
| U11 | half-open 상태에서 프로브 슬롯이 이미 잡혀 있을 때 `--dry-run`의 종료 코드(0인가 4인가) | P1이 통과시켰는데 P4에서 4 → 서킷 경쟁 경로(E01)로 흡수되는지 | `_dry_run` 260행 이후 읽기 | M1 | 미확인. 어느 쪽이든 P4의 3·4가 흡수하므로 불변식에는 영향 없음 |
| U12 | run-journal `start`가 종료(TERMINAL) 상태 run에 대해 무엇을 하는지 | 하루 지난 `run_id` 재사용 시 동작 | `start_run` 191행 이후 | M1 | 미확인 |

## 13. tech-archive 문서 → 모듈 매핑

경로는 `tech-archive/00-threads-automation-inbox/` 기준. "적용 차이"는 문서의 제안과 이 Plan의 결정이 다른 곳이다.

| 문서 | 가져온 개념 | 모듈·파일 | 구현 지점 | 검증 테스트 | 적용 차이 |
|---|---|---|---|---|---|
| `2026-12-05-unattended-run-recovery.md` | ① `started` 단계는 "결과를 먼저 조회한 뒤에만" 재실행 | `translate.py`·`cli.py` | rj 14 → 40, 사람용 출력의 `확인:`·`정리:` 두 줄(§5.4) | S06, E11 | 조회 자체(공급자 확인)는 사람 몫. 문서 §5의 선조회 훅(verify-hook)은 범위 밖(R04) |
| 〃 | ② "같은 방법 2회 실패 → 정지 + 알림" | `config.py`(cooldown)·`cli.py`(`status` 경보) | budgetctl `fail --threshold`, `GS-A001`(단계당 NEEDS_HUMAN 2건) | `StatusAlerts` | 쿨다운 기본 임계값은 **3**: 서킷이 앞에서 먼저 멈추고 예산 쿨다운은 백스톱이라서. "2회"는 사람 경보 쪽(GS-A001)에 적용 |
| 〃 | ③ "보내기 전 예약 기록 → 보낸 뒤 확정" 2단계 | `shim.py` | `intent` → 자식 → `complete` | `test_shim`, 통합 ③ | intent를 circuit-guard 안쪽으로 옮김(§0 사실 2) |
| 〃 | ④ 알림은 "0건·2회 연속 실패·건수 불일치·끝나지 않은 실행" 네 가지만 | `cli.py`(`status`) | GS-A001~A004만 둠 | `StatusAlerts` | "0건"은 자식만 알 수 있어 GS-A003(HELD 연속)으로 대신 |
| `2026-12-05-circuit-breaker-bulkhead.md` | ① cron 구조에서는 서킷 상태를 SQLite에 | `tools.py` | `CIRCUIT_GUARD_DB=$GS_HOME/circuit.db` | 통합 ② | — |
| 〃 | ② "실패 0건 vs 보류 N건" 구분 보고 | `errors.py`·`translate.py` | HELD(20)와 FAILED(30)를 다른 코드로, README의 cron 집계 줄 `ok=N failed=F held=H` | DFS I1, 통합 ② | — |
| 〃 | ③ OPEN일 때는 재시도하지 않고 즉시 실패 | `runner.py` P1 | `cg_dry` 3·4 → 20, 원장 무접촉·시도 미소모 | S02 | 재시도 자체는 circuit-guard `--retry` 몫 |
| `2026-12-05-litellm-budget-gate.md` | ① 예산은 "쓰기 전에 거절" | `runner.py` P3 | `gate`가 P4보다 먼저 | 통합 ④ | — |
| 〃 | ② 토큰은 응답 후에만 안다 → "다음 실행 차단"까지만 | `runner.py` P5, `contract.py` | `GS_USAGE_OUT` 사후 `settle`, 없으면 reap(Q5) | E07, 통합 ① | — |
| 〃 | ③ DB 없는 배포는 fail-open | `translate.py` | `bc_status` 5 → 20, 6 → 2(조회 불가 = 부르지 않음) | DFS B2 축 | 반대로 fail-closed |
| `2026-12-05-sse-stream-cancel.md` | ① 미완성 꼬리 보존 | (stream-guard 몫) `tools.stream_argv` | `--require-done`, 세대 간 `--resume` | E24 | 어댑터는 재개 여부만 판단 |
| 〃 | ② 취소를 업스트림까지 전파(Stop 뒤 과금 방지) | `procs.py`·`shim.py` | circuit-guard 타임아웃 SIGTERM → shim이 자식에 전달 → sg 4 → 30(재시도 가능) | F10, `test_shim` | — |
| `2026-12-04-sqlite-durable-workflow-state.md` | ① "오래 남아야 하는 건 컴퓨트가 아니라 워크플로 상태" | `config.py`·`tools.py` | `GS_HOME` 한 디렉터리(§4.4), 어댑터 프로세스는 상태 없음 | E10 | 한 파일이 아니라 도구별 파일 3개(DB 신원 검사, §2.2) |
| 〃 | ② 단일 writer 제약 | `translate.py` | 겹친 실행은 rj 13 → 20 | E03 | — |
| 〃 | ③ Litestream 비동기 복제 | 문서(§4.7) | 세 파일 같은 시각 복원 규칙 | E05·E06 | 기본 백업은 정지 후 디렉터리 복사 |
| `2026-12-03-notion-batch-personal-mail.md` | 발송 플래그로 멱등, 실패 행 플래그 되돌리기 | `contract.py` | 세대 무관 고정 `external_key`, `--key-input` 입력 해시 | `test_contract`, E21 | 플래그 대신 run-journal 원장 |
| `2026-12-03-morning-topic-rss-pipeline.md` | RSS 수집 단계(API 키 0) | `guarded-step.json` 예시 | `fetch_feed`: `pure:true`·`retry:2`·`idempotent:true` | selftest 각본 | "0건 수집 = 실패" 판정은 자식 책임(guarded-step은 내용을 모름) |
| `2026-12-04-done-line-rollback.md` | "이러면 끝났다" 기준을 한 줄로 | 이 Plan §11 | 수용 기준을 전부 명령·기대 출력으로 | AC01~AC22 | — |
| `2026-12-04-migration-schedule-gap.md` | 감시자는 감시 대상이 등록됐는지 모른다 | (범위 밖) | `status`는 "실행된 것"만 집계 | — | 스케줄 누락은 `cron-guard` 몫(§1.2) |
| `2026-12-05-threads-automation-overview.md` | 4주 순서 2주차 "런타임 가드 3종" | 블록 전체 | 결합 대상 3도구 선정 | — | — |
| `2026-12-10-unhobbling-agent-harnesses.md` | 무인 하네스에 "문제 보고" 경로를 두면 조용한 실패가 신고로 올라온다 | `cli.py`(`status --json`) | `needs_human[]`·`alerts[]`를 기계가 읽는 보고로 | `StatusAlerts` | 알림 발송은 B5 몫(§1.2) |

## 14. 자체 점검 — 설계서 §4.1 질문 8개

| Q | 질문 | 답한 곳 | 판정 | 이번에 보강한 것 |
|---|---|---|---|---|
| Q1 | 서브프로세스 vs import, 근거와 측정 지연 | §4.1 | 답함 | — (측정은 AC21) |
| Q2 | 도구 위치 해석, "하나만 받아 써도 된다"와의 충돌, doctor 검사 방식 | §4.2·§4.3·§4.7 | 답함 | §4.7 도구 독립성 규칙(부분 사용·따로 받기) |
| Q3 | run-journal `step --json` 필드, `fail --retryable`의 시도 소모, `fail --effect none`의 VOID | §0·§5.2·§6.4 | 답함 | §5.2 길이 상한 코드 확인(U01), TIMED_OUT 재시도 조건(E10) |
| Q4 | DB 배치, 오라클·PC 경로, 백업(Litestream) | §4.4·§4.7 | 답함 | §4.7 OS별 실제 경로, Litestream 사용 조건 |
| Q5 | usage 없을 때 reap vs 즉시 settle | §4.0·§6.3 | 답함 | — |
| Q6 | effect 기본값, NEEDS_HUMAN 빈도 상한, `GS_RESULT_OUT` 형식 | §4.6·§5.5·§6.3 | 답함 | §4.6 상한 수치(GS-A001~A004), 결과 파일 엄격 형식 |
| Q7 | selftest를 가짜로만 vs 실제 도구까지, 매트릭스 의존 규칙 | §4.5·§9.4·§9.5 | 답함 | §9.5 의존 블록 코드와 경로별 표 |
| Q8 | Windows SIGKILL 대체, 경로·인코딩 규칙 | §4.0·§6.5·§8 E14·E15·§9.2 ③ | 답함 | §4.0 Q8 행을 PID 파일 + `os.kill` 방식으로 정정 |
