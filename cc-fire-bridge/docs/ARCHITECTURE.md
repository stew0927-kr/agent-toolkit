# cc-fire-bridge 구조 (요약)

정본은 `docs/PLAN.md`(v1.1)다. 이 문서는 데이터 흐름과 결정만 한 장으로 옮긴 것이다.

## 데이터 흐름

```
bridge.toml ─┐
task.json  ──┼─▶ plan ───────────▶ (원장 쓰기 0) 프롬프트·멱등키·게이트 예행
repo HEAD  ──┘        │
                      ▼
                   fire ── G0~G11 게이트 ── 거절 ──▶ evidence(blocked) → attempts(blocked)
                      │  통과
                      │  journal J0 → budget.gate → J1 → J2 → attempts(planned)
                      │  → calls(fired) → 실행기
                      ▼
              local: claude -p        cloud: POST /fire
                      │                        │
              attempts(fired)          fired / blocked / unconfirmed
                      ▼
                  collect ── headless JSON 파싱 → exit·비용 → 수용 기준 판정
                      │        → budget settle/void → evidence(attempt+latest)
                      ▼
              attempts(collected|failed)
                      │
                      ▼
             reconcile ── N분 경과 → evidence → attempts(unconfirmed)
                      └─ --resolve (사람) → collected|failed
                      ▼
                report/status ── 원장에서만 계산
```

## 상태 6개

`planned → fired → collected | failed | unconfirmed`, 게이트 거절은 `blocked`.
전이표는 `models.ALLOWED_TRANSITIONS`와 DB 트리거(`attempts_state_guard`)가 **둘 다**
강제한다. 종결 상태는 `finished_ms`가 필수다.

## 파일 계약 3개

| 파일 | 누가 쓰나 | 누가 읽나 |
|---|---|---|
| `bridge.toml` | 사람 | 브리지 |
| `task.json` | control-room | 브리지 |
| `evidence.json` | 브리지 | control-room |

프롬프트 원문은 저장하지 않는다(해시만). `latest.json`은 불변 증거 사본 + 원장 오버레이다.
입력 봉인: `--task`는 링크를 따라 읽지 않고(`paths.check_input_file`), `--from-file`은 cwd
안으로 제한하며(`resolve_input`), 출력은 `ledger.db`·`evidence/<task>`·`attempts/<att>`
까지 `check_out_path`로 링크 탈출을 막는다.

## 모듈 층

```
L0 models, errors
L1 text, money, tomlsubset
L2 paths, config, task
L3 prompt, _ddl, ledger
L4 budget, journal
L5 gate
L6 executor
L7 collect
L8 reconcile → collect (유일한 상향)
L9 report
L10 cli, doctor, selftest
```

`tests/test_portability.py::test_pp01_import_layers`가 `ast`로 역방향 import를 막는다.

## 확정 결정 요약 (D1~D29)

| # | 결정 |
|---|---|
| D1 | `plan`은 부작용 0, `planned`는 fire가 쓴다 |
| D2 | 승인은 `approve` 서브커맨드(사람이 실행) |
| D3 | 멱등키에 mode 포함, 다른 모드 중복은 `W012` 경고 |
| D4 | 화폐는 microUSD 정수, 파싱은 `Decimal` |
| D5 | `budgetctl`은 subprocess+`--json`으로만 |
| D6 | 클라우드 수집 기본 `--from-file`, `--fetch`는 실험 |
| D7 | `unconfirmed` 자동 종결 금지 |
| D8 | 정책 거절은 `blocked` 행, 중복·입력오류는 행 없음 |
| D9 | TOML 자체 부분집합 파서(3.10) |
| D10 | 모든 종결은 `evidence.json`을 갖는다(증거 먼저 → 상태) |
| D11 | 시각은 정수 epoch ms(UTC), 표시는 ISO |
| D12 | stdout은 JSON 봉투 1개 |
| D13 | 클라우드는 https만(loopback http 예외) |
| D14 | `--again`은 `--reason` 필수, `unconfirmed` 불가 |
| D15 | 종결 전이는 `finished_ms` 명시 |
| D16 | REPLACE 차단은 `immutability_guard` 표(연결 PRAGMA 무관) |
| D17 | 예산 멱등키는 시도별 salt |
| D18 | budgetctl exit 전수 매핑 + TTL 86400 클램프 |
| D19 | 승인 digest에 mode 포함 |
| D20 | run-journal 4단계(start→step→intent→complete), 시도별 키 |
| D21 | `pre_hashes`는 원장(`attempts.pre_hashes_json`) |
| D22 | X* 코드의 exit는 단독일 때 값, 시도가 있으면 상태 기반 |
| D23 | grep에 시간 예산(파일 2초·전체 30초) |
| D24 | `latest.json` = 증거 사본 + 원장 오버레이 |
| D25 | config → actor → 디스패치, doctor는 설정 실패에도 실행 |
| D26 | `session_url`은 scheme+host+path만, 리다크션 어휘 확장 |
| D27 | `init`은 `BEGIN IMMEDIATE` 안 문장별 실행(`executescript` 금지) |
| D28 | `--again`/`--reason` 규칙은 `U002`·`U009` 둘로 고정 |
| D29 | 감사 기록은 부록 F |

## 원장 불변식

- append-only: `audit_events`·`acceptance_results`·`calls`·`immutability_guard` (트리거)
- 1회용 승인, 삭제 금지 `attempts`/`approvals`/`tasks`/`immutability_guard`
- 해시 체인 `cfb-chain/1` + 원장 밖 `chain.anchor`
- 살아 있는 멱등키 유일(부분 유니크 인덱스)
- `attempt_seq` 작업별 1..N 연속
- 외부 유래 식별자(`session_id`·`session_url`·`actor`·승인 `reason`)는 원장에 쓰기 전에 제어문자·비밀값을 걷어낸다

## 이웃 도구 경계

`budgetctl`(예산) · `run-journal`(일지, 선택) · `circuit-guard`(재시도, 안 부름) ·
`cron-guard`(예약, 안 부름) · `control-room`(파일 계약만).
브리지는 "무엇이 돌았고 얼마 들었나"까지만 책임진다.
