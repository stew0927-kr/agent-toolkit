# budgetctl

SQLite WAL + 정수 나노달러(`1 USD = 1,000,000,000 nanoUSD`) 기반의 AI 호출 예산 원장 및 게이트입니다.

## 기능
- **원자적 `BEGIN IMMEDIATE` 예약·정산**: 동시 호출에서도 예약(`reserved`)·정산(`settled`)·무효(`void`) 3단계로 예산 초과를 차단합니다.
- **정수 나노달러 금액 모델**: `float`·단위 없는 `int`를 거절하고, `Decimal`/`str`만 받아 부동소수점 오차를 없앱니다. `1_000`·`+1`·`1e3`·유니코드 숫자는 거부합니다.
- **다중 스코프·창**: `global` / `job` / `model` / `session` × `day` / `month` / `rolling` / `total` (금액 및 호출 횟수 상한).
- **만료 회수(`reap`)·연속 실패 쿨다운·킬 스위치·`drift` p50/p90**.
- **DB 신원 보호**: `application_id=0x42554354`(`BUCT`) + `user_version=1` + 필수 표/열을 함께 확인해 다른 도구의 SQLite DB에는 표를 심지 않습니다.
- **시간대 기반 일/월 창**: 기본 `Asia/Seoul`의 벽시계 자정(00:00 KST)에 리셋됩니다(`--timezone`으로 변경, IANA DB가 없으면 시스템 로컬 오프셋).

## 설치 없이 실행
```bash
cd budgetctl
PYTHONPATH=. python -m budgetctl selftest
PYTHONPATH=. python -m budgetctl --db ./ledger.db init
PYTHONPATH=. python -m budgetctl --db ./ledger.db doctor
PYTHONPATH=. python -m unittest discover -s tests -v
```

## 명령

전역 옵션(서브커맨드 앞뒤 어디에나 쓸 수 있음):

| 옵션 | 기본값 | 의미 |
|---|---|---|
| `--db PATH` | `~/.budgetctl/ledger.db` | SQLite 원장 경로 |
| `--json` | off | 결과를 JSON 한 줄로 출력 |
| `--timezone NAME` | `Asia/Seoul` | `day`/`month` 창의 기준 시간대(IANA 이름) |

| 명령 | 설명 |
|---|---|
| `init` | 빈/신규 DB에 스키마를 원자적으로 만든다. 이미 초기화된 DB는 `already initialized`로 exit 0. |
| `status [--json]` | 한도·킬 스위치·활성 쿨다운·예약 상태별 건수. DB를 수정하지 않는다. |
| `doctor [--json]` | `--db`의 존재·무결성(`integrity_check`)·`application_id`·`user_version`·필수 표/열·`journal_mode`·단가표·쓰기 가능 여부를 실제로 점검. FAIL이면 exit 6. |
| `limit --scope S --key K --window W [옵션]` | 한도 upsert. 생략한 상한은 **기존 값 유지**. |
| `price set MODEL --in USD --out USD` | 모델 단가(100만 토큰당 USD)를 DB 단가표에 저장. |
| `price list [--json]` | 내장 시드 + DB 단가표를 출처(`default`/`db`)와 함께 표시. |
| `gate --job J --model M [--est-usd U \| --est-nano N] [--input-tokens T] [--output-tokens T] [--session S] [--idem-key K] [--ttl SEC]` | 예산 게이트. 허용이면 예약 ID 발급(exit 0), 거절이면 exit 3. |
| `settle RID (--actual-usd U \| --actual-nano N)` | 실측 정산. |
| `void RID` | 아직 지출이 확정되지 않은 예약을 닫는다. |
| `fail --job J [--model M] [--threshold N] [--cooldown-sec S] [--error E]` | 연속 실패 기록. `threshold` 도달 시 `cooldown_sec` 동안 게이트 차단. |
| `ok --job J [--model M]` | 실패 스트릭/쿨다운 리셋. |
| `kill [--scope KEY] [--reason R]` / `unkill [--scope KEY]` | 킬 스위치 켜기/끄기. `gate`는 `global`, `job:<job>`, `model:<model>`, `session:<session>` 키를 검사. |
| `drift [--job J] [--model M]` | 정산된 예약의 실측/추정 비율 p50·p90. 아직 실측으로 교체되지 않은 만료 추정 행은 표본에서 제외. |
| `selftest` | 내장 3개 시나리오. 실패 시 exit 7. |
| `version` | 버전 출력. |

`limit` 세부:

```bash
budgetctl limit --scope global --key global --window day --max-usd 5.00 --max-calls 100
budgetctl limit --scope model --key gpt-4o-mini --window day --max-usd 1.00   # max_calls는 보존
budgetctl limit --scope job    --key nightly --window rolling --window-sec 3600 --max-usd 0.50
budgetctl limit --scope global --key global --window day --clear-max-usd      # 금액 상한만 해제
```

- `rolling`은 `--window-sec >= 1`이 필수입니다. `day`/`month`/`total`에 `--window-sec`를 주면 오류(`BC-E104`).
- `--max-calls`는 1 이상. `0`은 "전부 차단"이 아니라 거부됩니다.
- `global` 스코프의 키는 `global`이어야 하며, 다른 스코프에 `global` 키를 쓸 수 없습니다(도달 불가 한도 방지).
- `void`된 예약은 금액 사용량에서 빠지지만 **호출 횟수에는 포함**됩니다(크래시 루프가 호출 상한을 우회하지 못하게).

## 종료 코드

| 코드 | 의미 |
|---:|---|
| 0 | 성공(게이트 허용 포함) |
| 1 | 사용법·설정·금액·단가 오류(`BC-U*`, `BC-E1*`, `BC-E2*`) |
| 2 | 내부 오류(`BC-X001`) |
| 3 | 게이트 거절(`BC-D001` 킬, `D002` 쿨다운, `D003` 금액, `D004` 호출 수, `D005` 이미 정산된 멱등키) |
| 4 | 예약 오류(없음/상태 충돌) |
| 5 | 저장소 일시 오류(`BC-S500`, 락 경합 `BC-S501`, 스키마 버전 `BC-S503`) |
| 6 | DB 신원/무결성(`BC-S404` 미초기화·남의 DB, `BC-S502` 권한, `BC-S504` 손상), `doctor` FAIL |
| 7 | `selftest` 실패 |
| 130 | SIGINT |

argparse 오류는 내부 오류(2)와 섞이지 않도록 **exit 1**로 통일했습니다. 모든 오류는 `--json`에서 `{"error": {"code", "message"}}`로 나가며 traceback을 내보내지 않습니다. 입출력은 UTF-8로 재설정합니다.

## DB 신원과 초기화

- 정상 판정: `application_id == 0x42554354` **그리고** `user_version == 1` **그리고** `limits`·`reservations`·`cooldowns`·`kill_switches`·`pricing` 표와 각 필수 열이 모두 존재.
- `init`은 `user_version == 0`이고 `application_id`가 `0` 또는 `BUCT`이며 사용자 표가 하나도 없을 때만 스키마를 적용합니다.
- `application_id=0`+`user_version=1`(예: run-journal 형식)은 **남의 DB**로 보고 `BC-S404`로 거절합니다. 다른 도구 DB에 표를 심거나 `application_id`를 덮어쓰지 않습니다.
- `init`은 `executescript`(암묵 COMMIT)를 쓰지 않고 `BEGIN IMMEDIATE` 안에서 문장별 DDL을 실행한 뒤 마지막에 `application_id`/`user_version`을 씁니다. 중간 실패 시 반쪽 스키마가 남지 않습니다.
- 읽기 명령(`status`/`drift`/`price list`)은 `mode=ro`로 열어 **없는 DB 파일을 만들지 않습니다**. 쓰기 명령도 초기화되지 않은 DB에서는 `BC-S404`로 끝납니다.
- 락/경합은 `BC-S501`(exit 5), 읽기 전용/권한은 `BC-S502`(exit 6), 손상 파일은 `BC-S504`(exit 6)로 구분합니다.

## 게이트·정산 규칙

- `ttl_sec`는 **1~86400초**(기본 300초). `0`·음수·`NaN`·`Infinity`는 `BC-U005`로 거절합니다.
- 단가표에 없는 모델은 `--est-usd`/`--est-nano`를 줘도 `BC-E201`로 거절합니다(0원 취급 금지). 모델명은 앞뒤 공백을 제거해 스코프를 계산합니다.
- 금액 상한은 단일 금액 $1,000,000(`MAX_AMOUNT_NANO`)을 넘을 수 없고, 토큰 수는 0~10억 범위만 받습니다.
- `reap_policy="settle_est"`(기본): 만료된 예약은 추정액으로 정산(`estimated`)되고, 이후 실제 `settle`이 오면 `--force` 없이 실측값으로 **교체**하며 `BC-W030` 경고와 `reconciled=true`를 돌려줍니다. `drift`는 실측으로 교체된 행만 표본으로 씁니다.
- `reap_policy="void"`: 만료 예약을 무효화합니다(크래시 루프 대응). 이 정책에서는 만료된 작업의 추정 지출이 사용량에서 빠지므로, 예산은 `settle_est`가 더 보수적입니다.
- 멱등키: 진행 중(`reserved`)이고 만료 전인 같은 키는 **같은 예약 ID**를 돌려주고 추가 과금하지 않습니다. 이미 `settled`된 키(만료 추정 정산 포함)의 재사용은 `BC-D005`로 거절해 무과금 반복 호출을 막습니다. `void`된 키는 새 예약을 만들 수 있습니다.

## 단가표

내장 시드(`free-local`, `test-model-a`, `gpt-4o-mini`, `claude-3-5-haiku`)는 **구조 검증용**이며 실제 청구 단가와 다를 수 있습니다. 운영 전에 반드시 갱신하세요.

```bash
budgetctl price set gpt-4o-mini --in 0.15 --out 0.60
budgetctl price list
```

DB 단가표가 비어 있으면 `doctor`가 WARN(`D08`)으로 알립니다.

## 알려진 한계

- `est_nano`/`actual_nano`는 호출자가 보고하는 **협조적 신뢰 모델**입니다. 과소 보고는 `drift`로만 사후에 드러납니다.
- `settle`은 한도를 재검사하지 않습니다. 실측이 추정을 크게 넘으면 그 창의 지출이 한도를 넘을 수 있습니다(사후 기록).
- `reap_policy="void"`는 실패한 호출의 추정 지출을 되돌리므로, 예산을 최대한 보수적으로 지키려면 기본값 `settle_est`를 쓰세요.
- DST가 있는 시간대에서 `day` 창은 23/25시간일 수 있습니다. `day`/`month` 경계는 벽시계 자정입니다.
- `--max-calls` 상한에는 `void`된 예약도 포함되지만, `status`의 예약 건수는 상태별로 따로 보여 줍니다.

## 최근 수정 (2026-12-11)

- 창 합산에서 **미래 `started_at` 행**(시계 역행·스큐)을 제외한다. 0초로 자르면 동시 호출이 서로의 예약을 놓쳐 상한이 뚫리므로 60초 오차까지는 포함한다(PLAN §17.3).
- `--db`가 디렉터리면 SQLite의 "unable to open" 대신 사용법 오류(`BC-U012`, exit 1)로 알린다.
