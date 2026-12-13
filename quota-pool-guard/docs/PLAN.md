# quota-pool-guard 구현 계획 (v1.1 — Opus급 상세 계약, 적대적 감사 반영)

> **한 줄**: 한도는 **막힌 뒤에 아는 것**이 아니라 **쓰기 전에 나눠 둔 것**에서 지켜진다. `quota-pool-guard`(이하 `qpg`)는 Claude Pro/Max의 **5시간 세션 한도**와 **주간 한도**를 네 개의 풀(`cc-interactive`·`cc-headless`·`duet-brief`·`duet-routine`)로 나눠 쓰기 위해, 사람이 옮겨 적은 사용량 숫자와 이웃 도구의 원장을 **읽어서** 소모율·잔여·이상 급증을 판정하고, 풀별 배분(`plan`)·호출 전 허가 판정(`check`)·만료 시각이 있는 임시 동결(`freeze`/`unfreeze`)·리포트(`report`)를 내는 **측정 없는 판정기**다. 측정은 사람이 `Settings > Usage`의 숫자를 `snapshot`으로 넣거나, `budgetctl`·Claude Code headless JSON·`prefix-guard` 감사 로그에서 **읽기 전용**으로 가져온다. 로그인·브라우저 조작·스크래핑은 하지 않는다.
>
> **정본 명세**: `downloads/claude-duet-and-muse-guide.md` 3.0절(공통 제약) 및 3.3절(`quota-pool-guard`). 근거 사실은 같은 문서 §1.3(한도 공유)·§1.7(프로그래머블 표면)·§2.3(토큰 방어 5원칙)·X20·X21이다.
>
> **문서의 지위**: 이 문서는 구현 **전에** 확정하는 **계약**이다. Sonnet급 구현 에이전트는 여기의 함수 시그니처·SQL·수식·상태 전이·오류 코드·종료 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 코드를 먼저 고치지 말고 이 문서를 고친 뒤 커밋 메시지에 근거를 남긴다.
>
> **이번 작업의 산출물은 이 파일 하나다**: `repos/agent-toolkit/quota-pool-guard/docs/PLAN.md`. `quota_pool_guard/`·`bin/`·`tests/`·`README.md`·`docs/ARCHITECTURE.md`는 **설계 대상**이며 이 문서가 그 내용을 확정한다. 지금 저장소에 만들지 않는다(§0.6).
>
> **절대 금지**: `repos/control-room`의 코드는 **한 줄도** 건드리지 않는다. 이 도구는 툴킷 안의 독립 CLI이고, control-room과 접점이 필요하면 **파일 계약(§9.6)** 만 정의한다. 또한 이 도구는 이웃 도구의 DB에 **쓰지 않는다**(§3.3). 동결은 "무엇을 꺼야 하는지"를 명령 줄로 내놓고, 실행은 사람(또는 각 도구의 소유자)이 한다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| G1 | **측정은 사람이 넣는다.** `Settings > Usage`의 3숫자(주간 사용 %, 세션 사용 %, 크레딧 3종)를 `snapshot`으로 정수(ppm·micro)로 기록한다. 제품 화면을 긁지 않는다 | `units.parse_pct`, `cli snapshot` |
| G2 | **모든 비율·금액은 정수**다. 비율은 ppm(`100% = 1_000_000`), 금액은 nano/micro. 스키마·API·바인딩 어디에도 `REAL`·`float`이 없고, **모든 `INTEGER` 열이 `CHECK(typeof(x) = 'integer' OR x IS NULL)`로 REAL 삽입을 거부한다**(v1.1) | §4.1, §5.1, §5.3, `T-S13` |
| G3 | **풀 배분이 숫자로 남는다.** 잔여 ppm을 가중치·바닥·사다리로 나눠 `plans`+`allocations`에 append-only로 기록한다 | `policy.allocate`, §6.3 |
| G4 | **호출 전 판정이 세 값을 구분한다**: `allow` / `hold` / `fail_closed`. 판정 불가(스냅샷 없음·오래됨·원장 불가)는 **허용이 아니라 fail_closed**다 | `policy.decide`, §6.5 |
| G5 | **`cc-interactive`는 최후 보호.** 다른 풀이 모두 홀드여도 대화형은 잔여 바닥(`reserve_ppm`)까지 허용한다 | 규칙 `QPG-R10`, §6.4 |
| G6 | **주간 잔여 < 30%면 `duet-routine` 홀드** — 브리프·체크인·루틴이 제출물 작업의 한도를 먹지 않게 한다 | 규칙 `QPG-R01` |
| G7 | **이상 급증 탐지**: 하루 소모가 7일 이동평균의 2배를 넘고 절대 하한(기본 2%p)을 넘으면 `anomalies`에 남기고 **원인 후보 5개**를 점수로 제시한다 | `burn.detect_spike`, `burn.score_causes`, §6.6 |
| G8 | **모든 홀드는 만료 시각을 갖는다.** 영구 동결은 스키마·트리거·API 3중으로 불가능하다(최대 7일) | `holds_expiry_required`, `holds` CHECK, §8.1 |
| G9 | **원장은 append-only이고 해시 체인으로 이어진다.** `UPDATE`·`DELETE`·`INSERT OR REPLACE`를 트리거가 막고, **보조 유니크 키(`origin_sha256`·`(source,source_key)`·`(window_kind,day_start)`·`chain.hash`)를 통한 우회까지** `recursive_triggers` 0/1에서 같은 결과로 막는다(v1.1) | §5.4, `test_triggers` |
| G10 | **이웃 도구를 읽기만 한다.** 4종 입력(`budgetctl` DB, headless JSON, `prefix-guard` 감사 JSONL, `cron-guard` DB)은 `mode=ro`로 열거나 줄 단위로 읽는다. 쓰기는 0건 | `ingest`, §7 |
| G11 | **동결은 체크리스트로 나간다.** cron-guard `disable`, run-journal 4줄, circuit-guard `trip`, 듀엣 Pause all 안내를 **정확한 명령 줄**로 만들어 `freeze_effects`에 남긴다. 대신 실행하지 않는다 | `checklist.build`, §8.3 |
| G12 | **멱등**: 같은 스냅샷 재입력은 `origin_sha256`으로 무시(경고), 같은 이벤트 재수집은 `(source, source_key)`로 무시, `unfreeze`는 두 번 해도 한 번만 해제된다 | unique index 3종, §7.4 |
| G13 | **CLI 종료 코드가 뜻을 갖는다**: 0 OK · 1 사용법/설정 · 2 내부 · 3 hold · 4 fail-closed/입력 · 5 저장소 · 6 무결성 · 7 selftest · 130 중단 | §11.1 |
| G14 | **Windows/Linux 동일 판정**: `newline="\n"`, `pathlib`, 8.3 단축 경로 해소, `.cmd` 런처, UTF-8 파이프 | §13 |
| G15 | **설치·의존성·네트워크 0**으로 `selftest`·`doctor`가 자기 상태를 증명한다 | §10.4, §10.5 |

### 0.2 이 도구가 하지 않는 일 (명시적 비범위)

- **측정기가 아니다.** 제품 화면·API·브라우저에서 사용량을 읽지 않는다. `Settings > Usage` 숫자는 **사람이** 옮겨 적는다(정본 §3.3 "하지 않는 것"). 로그인·쿠키·스크래핑·OCR 없음.
- **한도를 강제하지 않는다.** Anthropic이 한도를 강제한다. 이 도구는 "지금 이 풀에 써도 되는가"를 **미리** 판정해 루틴을 멈추게 하는 **정책 레이어**다.
- **호출 게이트웨이가 아니다.** 프록시가 아니고 호출을 가로채지 않는다. 호출자는 `check --pool` → (허용이면) 실행 → 결과 보고 순서를 스스로 지킨다.
- **`budgetctl`을 대체하지 않는다.** `budgetctl`은 **호출 1건의 돈**을 예약·정산하고, `qpg`는 **구독 쿼터의 배분**을 다룬다. 두 원장은 키도 단위도 다르고 서로 import하지 않는다(§3.2).
- **`cron-guard`·`run-journal`·`circuit-guard`의 DB에 쓰지 않는다.** 동결 체크리스트를 **텍스트/JSON으로 내놓고**, 실제 disable·trip은 그 도구의 CLI로 사람이 실행한다(§8.3).
- **토크나이저·단가표가 아니다.** headless JSON의 `total_cost_usd`는 **API 환산 추정치**이고 구독 쿼터의 %가 아니다(cc-fire-bridge README도 같은 단서를 적는다). 그래서 비용은 **귀속·원인 분석**에 쓰고, 잔여 %는 **사람이 넣은 스냅샷**에서만 온다. 예외는 `quota.weekly_nano`를 설정해 비용→ppm 환산을 **명시적으로** 켠 경우이며, 그때는 경고 `QPG-W007`을 붙인다.
- **다중 호스트·클라우드 동기화가 아니다.** SQLite는 한 호스트 안에서만 일관적이다.
- **비밀을 저장하지 않는다.** API 키·토큰·프롬프트 본문은 원장에 들어가지 않는다. `source_ref`는 경로와 해시 앞 16자만 갖는다(§12.2).
- **control-room을 건드리지 않는다.** 코드·스키마·마이그레이션·훅 어느 것도 수정하지 않는다(§9.6).

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **ppm** | 백만분율 정수. `100% = 1_000_000`, `0.0001% = 1`. 비율의 유일한 내부 단위. |
| **micro / nano** | USD 정수 단위. `1 USD = 1_000_000 micro = 1_000_000_000 nano`. |
| **주간 창(weekly)** | Claude 플랜의 **주간 한도**. 듀엣 브리프·체크인은 **5시간 세션이 아니라 이 창**을 먹는다(정본 §1.3). |
| **세션 창(session5h)** | **5시간 세션 한도**. Claude Code 대화형·대량 작업이 주로 먹는다. |
| **풀(pool)** | 한도를 나눠 쓰는 단위 4개: `cc-interactive`(사람이 앉아 있는 Claude Code), `cc-headless`(무인 `claude -p`·서브에이전트), `duet-brief`(아침 브리프·조건부 체크인), `duet-routine`(예약 루틴·지켜보기 감사). |
| **스냅샷(snapshot)** | 어느 시각의 **측정값** 1건. 주간 사용 ppm·세션 사용 ppm·크레딧 3종·리셋 예정 시각. |
| **소모율(burn)** | 단위 시간당 사용 ppm. 내부는 `ppm/day` 정수. |
| **기저(baseline)** | 최근 7일(기본) 일별 소모의 평균. 이상 급증의 비교 대상. |
| **사다리(ladder)** | 주간 잔여에 따른 정책 단계 4개: `normal`·`guarded`·`tight`·`critical`(+`unknown`). |
| **배분(allocation)** | 한 계획에서 풀에 준 상한(`budget_ppm`)·바닥(`floor_ppm`)·천장(`cap_ppm`). |
| **판정(decision)** | `check` 1회의 결과. `allow`/`hold`/`fail_closed` + 규칙 ID + 근거. |
| **홀드(hold)** | 풀 하나에 걸린 **만료 시각이 있는** 임시 동결. 정책 홀드(`kind=weekly_low` 등)와 수동 동결(`kind=manual`)이 같은 표를 쓴다. |
| **동결(freeze)** | 사람이 `freeze`로 만드는 홀드. 체크리스트를 함께 낸다. |
| **해제(release)** | 홀드를 끝내는 append-only 기록. 한 홀드당 1회. |
| **이벤트(event)** | 이웃 도구에서 읽어 온 사용 1건(비용·토큰·풀 귀속). 쿼터 % 가 아니라 **귀속 근거**다. |
| **이상(anomaly)** | 하루 소모가 기저의 2배를 넘는 사건. 원인 후보 5개 점수와 함께 남는다. |
| **귀속(attribution)** | 이벤트를 풀에 매핑하는 것. `routines[].pool`·`job_pool`·`model_pool` 규칙으로 정한다. |
| **fail-closed** | 판정 불가일 때의 답. "모른다"를 "허용"으로 바꾸지 않는다. |

### 0.4 설계 원칙 10개

1. **측정과 판정을 분리한다.** 숫자는 사람/이웃 도구에서, 판정은 이 도구에서. 측정을 흉내 내지 않는다.
2. **비율·금액은 정수 하나, 단위는 이름에.** `*_ppm`·`*_micro`·`*_nano`가 이름에 박힌 곳에만 정수를 쓰고, 공개 API의 비율 인자는 `str`/`Decimal`(%)만 받는다(`int`/`float` 거부). 같은 이름에 두 단위를 배정하지 않는다.
3. **판정은 한 트랜잭션.** 최신 스냅샷 읽기·계획 확정·판정 삽입·체인 추가가 `BEGIN IMMEDIATE` 안에서 끝난다.
4. **읽기는 쓰지 않는다.** `burn`·`report`·`snapshot --list`·`check --no-write`는 어떤 행도 쓰지 않는다(`doctor`도 읽기만).
5. **모든 동결은 시한부.** 만료 시각 없는 홀드는 스키마가 거부한다. 자동 연장도 없다(만료되면 경고 `QPG-W010`).
6. **append-first.** 홀드·판정·해제·이벤트·이상은 지우지 않는다. 정정은 **새 행**으로 한다.
7. **이웃 도구는 읽기만.** 4종 입력 중 하나라도 계약이 다르면 **fail-closed**로 멈추고 어느 파일이 왜 다른지 말한다.
8. **정직한 구멍.** 못 하는 것을 README와 `report`에 그대로 적는다(API 없음, 비용≠쿼터, 근사 귀속).
9. **표준 라이브러리만, `assert` 없이, Python 3.10+, Windows/Linux 동일.**
10. **사람에게 미루는 일은 명령 줄로 만든다.** "cron-guard에서 꺼"가 아니라 `cron-guard disable <job> --reason "..."`를 출력한다.

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 | 뒤집히는 조건 |
|---|---|---|---|
| D1 | 비율은 **ppm 정수** | `REAL`은 IEEE754라 `0.1+0.2`가 한도를 넘나드는 판정을 뒤집는다. 1e-6 해상도면 `Settings > Usage`의 1% 단위 표시보다 1만 배 정밀하다 | 제품이 0.001% 단위를 표시하면 ppm 유지(충분) |
| D2 | 공개 API의 비율 인자는 `str`/`Decimal`(%)만, `int`는 `QPG-E120`, `float`은 `QPG-E121` | `check(est=5)`가 5%인지 5ppm인지 알 수 없다. CLI `--weekly 42.5`는 문자열이라 안전하고, 정수 ppm은 `--weekly-ppm`으로만 | — |
| D3 | **주간 잔여**를 판정의 1차 축으로 | 듀엣 브리프·체크인이 주간만 먹고(정본 §1.3), "CC는 안 막혔는데 주간이 줄었다"의 원인이 여기 있다 | 제품이 한도를 하나로 합치면 축도 합친다 |
| D4 | 세션 창은 **최신 1건**만 본다 | 5시간 창은 리셋이 잦아 누적 계산이 무의미하다. 값의 신선도(기본 60분)만 검사한다 | — |
| D5 | **fail_closed는 exit 4**로 hold(exit 3)와 구분 | 호출자가 "정책이 막았다"와 "판정을 못 했다"를 다르게 처리해야 한다(전자는 기다리면 풀리고, 후자는 사람이 고쳐야 한다) | — |
| D6 | 홀드는 **표 하나**(`holds`) + **해제 표**(`releases`) | 상태 열을 두고 UPDATE하면 append-only가 깨진다. 유효 홀드 = `holds` − `releases` − 만료 | — |
| D7 | 홀드 최대 7일(`604800s`) | 주간 창 길이. 그보다 긴 "동결"은 영구 동결과 구분되지 않는다 | — |
| D8 | 비용은 **쿼터 %가 아니다**. 잔여 %는 스냅샷에서만 | `total_cost_usd`는 API 환산 추정이고, 구독 사용량과 1:1이 아니다(정본 §1.7, cc-fire-bridge README) | `quota.weekly_nano` 설정 시 환산(추정, `QPG-W007`) |
| D9 | 원인 후보 5개는 **점수·근거·신뢰도**로 낸다 | "원인은 X다"라고 단정하면 틀린 진단이 굳는다. 근거(이벤트 수·토큰·손실 토큰)를 함께 낸다 | — |
| D10 | 이웃 도구 입력은 **경로 화이트리스트 + 크기 상한 + 심링크 거부** | 원장에 임의 파일을 먹이면 판정이 조작된다 | — |
| D11 | **해시 체인**(`qpg-chain/1`) + 앵커 파일(선택) | 원장 변조·꼬리 절단을 밖에서 감지한다(cfbd/run-journal 계열과 같은 방식) | — |
| D12 | `pools`는 **가변 표**(가중치 조정), 계획은 **불변 스냅샷** | 배분은 자주 조정하되, 과거 계획의 해석이 바뀌면 안 된다 | — |
| D13 | 시간대는 `zoneinfo` 우선, 실패 시 **고정 오프셋 + 경고** | Windows에 tzdata 패키지가 없을 수 있다. `pip` 의존을 만들지 않는다 | — |
| D14 | 테스트 시계는 **주입**(`ManualClock`). 환경변수 우회는 `meta.testing_clock='manual'`이 함께 있을 때만 | 환경변수 하나로 잔여·신선도 판정을 리셋하는 우회를 막는다 | — |
| D15 | 스키마 버전은 `PRAGMA user_version`, 앱 신원은 `application_id = 0x51504731`(`QPG1`) | 남의 SQLite 파일을 원장으로 오인하지 않는다 | — |
| D16 | `snapshot`의 **중복은 오류가 아니라 dedupe** | 같은 숫자를 두 번 넣는 것이 정상 동작(사람이 헷갈린다) | — |
| D17 | `freeze`의 부수효과는 **표에만** 쓴다(명령 실행 없음) | 동결이 다른 도구를 몰래 끄면 "누가 껐는지"가 사라진다 | — |
| D18 | JSON 봉투는 `qpg-cli/1` 하나, stdout 1개 | 파이프 소비자가 한 번에 읽는다 | — |

### 0.6 원문·brief와 갈라지는 지점 (모두 의도적)

| # | brief·정본 | 이 계획 | 이유 |
|---|---|---|---|
| 1 | 정본 §3.3 "`plan`(풀 배분 … 가중치)" | 가중치 + **바닥(reserve)** + **사다리 상한** 3요소 | 가중치만 있으면 주간 잔여 5%에서도 `duet-brief`가 20%를 받는다. 사다리가 그걸 0으로 만든다 |
| 2 | 정본 §3.3 "`burn`(일별 소모율·주간 소진 예상일·이상 급증 탐지)" | `burn`은 **읽기 전용**이고 이상 탐지 결과를 `report`/`plan`에 넘긴다. `anomalies` 행은 `plan`(쓰기 명령)과 `report --record`만 남긴다 | "읽기는 쓰지 않는다"(원칙 4). 탐지와 기록을 분리 |
| 3 | 정본 §3.3 입력 "`budgetctl` 원장" | `budgetctl` **DB를 직접 읽지 않고**(스키마가 v1.1 PLAN과 구현이 다르다) CLI `--json` 또는 DB 읽기 중 **검증된 하나**를 쓴다: 구현 실측에 맞춰 `reservations` 표를 `mode=ro`로 읽는다(§3.3.1) | 구현된 `budgetctl`은 `ledger`가 아니라 `reservations` 표이고 시각이 `REAL`이다. 문서의 v1.1 DDL을 그대로 읽으면 0건이 된다 |
| 4 | brief "모든 홀드/동결은 만료 시각 필수" | 정책 홀드도 만료를 갖는다(`expires_at = now + policy_hold_minutes`, 기본 720분) | 홀드 종류에 따라 규칙을 나누면 구멍이 생긴다 |
| 5 | brief "해시 체인 또는 무결성 트리거" | **둘 다** | 트리거는 같은 프로세스의 실수를, 체인은 파일 수준 변조를 잡는다 |
| 6 | brief "220개 이상 테스트" | **21개 파일·360 테스트**로 계획(§14) | 하우스 스타일(320~440)과 맞춘다 |

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

| # | 항목 | 지금 상태 | 계획에서의 처리 |
|---|---|---|---|
| A1 | `Settings > Usage` 화면이 **주간 %·세션(5시간) %**를 모두 보여 주는지 | 정본은 "3개 숫자(프로모션 크레딧 / 플랜 한도 / 유료 크레딧)"와 "5시간/주간 한도"를 말하지만, 화면 배치의 정확한 항목명은 확인하지 못했다 | `snapshot`은 `--weekly`·`--session`을 **각각 선택**으로 받고, 하나만 있어도 받는다. 없는 창은 판정에서 `unknown`(fail_closed 아님) + `QPG-W004` |
| A2 | 주간 창의 **리셋 요일·시각** | 가이드에 없다 | `--weekly-reset ISO`(선택). 없으면 `burn`이 **사용량 감소(drop)** 로 리셋을 감지한다(`v_snapshot_pairs.is_reset`) |
| A3 | `claude -p --output-format json`의 정확한 키 집합 | cc-fire-bridge가 로컬 1회 실행으로 `type/subtype/is_error/result/session_id/total_cost_usd/num_turns/duration_ms`를 확인했고, 토큰 사용량 키는 그 도구가 소비하지 않아 미확인 | `total_cost_usd`만 **필수**, 토큰은 별칭(`usage.input_tokens`/`usage.inputTokens`) 시도 후 없으면 `NULL`(+정보성 경고 없음) |
| A4 | `budgetctl` DB 스키마가 v1.1 PLAN(`ledger` 표)으로 바뀔지 | 구현은 `reservations`(시각 `REAL`)이다 | `budgetctl` 입력은 **표 이름을 설정**(`ingest.budgetctl.table`, 기본 `reservations`)으로 두고, 두 스키마를 모두 읽는 어댑터 2종을 둔다(§7.2) |
| A5 | 듀엣의 `Pause all scheduled tasks`가 채널·루틴 전체 정지인지 | 정본 가이드 2.6절 "킬 스위치"로만 확인 | 체크리스트에 **문구 그대로** 넣고 "사용자가 듀엣 앱에서 직접"이라고 적는다 |
| A6 | `prefix-guard` 감사 레코드의 `lost_nano` 단위 | `nano` 정수(코드 `totals`에 `lost_nano`) | `nano`로 읽고, 합계가 음수면 `NULL` 처리(`QPG-E318`) |

### 0.8 brief 8개 요구 대응표

| brief 요구 | 어디에 있는가 |
|---|---|
| 실행 환경·규약(Python 3.10+, stdlib, 폴더 구조, `newline="\n"`, `pathlib`, Windows) | §1, §2, §13 |
| 해결 문제와 경계(4풀, 5시간·주간, 이상 탐지, plan/check/freeze/report, 로그인 없음, budgetctl 보완) | §0.1, §0.2, §3 |
| 데이터베이스·무결성(WAL, `BEGIN IMMEDIATE`, 정수, append-only, 해시 체인, 만료 필수, 자격증명 없음) | §4, §5, §12 |
| 디렉터리·모듈 트리와 책임 | §1.1, §1.2 |
| SQL DDL 전문(표·인덱스·뷰·트리거, 실제 검증) | §5.3 (14표·7뷰·58트리거, `sqlite3` 적용·공격 프로브 0건 실패 — 부록 G) |
| 공개 데이터클래스·함수 시그니처·반환·불변식 | §4.3~§4.10, §6 |
| CLI 11개 명령의 인자·JSON 스키마·종료 코드 | §11.2~§11.6 |
| 판정 로직·수식(2배 탐지, 30% 홀드, 최후 보호, 원인 5개) | §6 |
| 연동 계약 6종 실측 반영 | §3.3 |
| 고유 오류/경고 코드 | §11.7 (`QPG-E*`·`QPG-W*`) |
| 테스트 220개 이상(ID별 입력/기대) | §14 (21파일·360 테스트) + §14.4 규칙·오류코드 → 테스트 대응표 |

---

## 1. 저장소 구조와 책임

### 1.1 디렉터리·모듈 트리 (정확한 내용)

```
quota-pool-guard/
├── README.md                      # 무엇/설치/명령/종료 코드/한계 (§16.3 체크리스트)
├── pyproject.toml                 # setuptools, 의존성 0, entry point
├── .gitignore
├── .gitattributes                 # 루트 규약 사본(LF, *.cmd만 CRLF)
├── bin/
│   ├── quota-pool-guard           # POSIX 런처 (python3)
│   └── quota-pool-guard.cmd       # Windows 런처 (CRLF, -X utf8)
├── quota_pool_guard/
│   ├── __init__.py                # __version__ = "0.1.0", 공개 export
│   ├── __main__.py                # python -m quota_pool_guard
│   ├── errors.py                  # ExitCode · QpgError 계층 · ERROR_TABLE(§11.7)
│   ├── units.py                   # ppm/micro/nano 해석·표기·비율 계산 (정수만)
│   ├── clock.py                   # Clock / SystemClock / ManualClock
│   ├── timeutil.py                # 시간대·일 경계·ISO8601·리셋 판정
│   ├── jsonio.py                  # 정규 JSON 직렬화·제어문자 정리·봉투
│   ├── models.py                  # Enum·dataclass 전부 (to_dict 포함)
│   ├── params.py                  # Thresholds·Freshness·Quota·IngestSpec (설정→검증된 값)
│   ├── config.py                  # qpg.json 로드·화이트리스트 검증·기본값·routines
│   ├── policy.py                  # 사다리·배분·판정 (순수 함수, I/O 없음)
│   ├── burn.py                    # 쌍 델타·일 버킷·기저·급증·원인 점수 (순수 함수)
│   ├── schema.py                  # SCHEMA_STATEMENTS / SCHEMA_SQL (DDL 정본 §5.3)
│   ├── store.py                   # 연결·PRAGMA·트랜잭션·체인·무결성 조회
│   ├── ingest.py                  # 4종 입력 어댑터(budgetctl·headless·prefix-guard·cron-guard)
│   ├── ledger.py                  # QpgLedger: 기록·계획·판정·홀드·해제·조회
│   ├── checklist.py               # 동결 체크리스트 → 4개 도구 명령 줄
│   ├── report.py                  # Markdown/JSON 렌더 (쓰기 없음)
│   ├── doctor.py                  # D01~D22
│   ├── selftest.py                # S01~S12 (임시 디렉터리, 네트워크 0)
│   └── cli.py                     # argparse 11개 명령 + main()
├── docs/
│   ├── PLAN.md                    # 이 문서
│   ├── ARCHITECTURE.md            # 의존 방향·SQL 지도·불변식 한 장
│   └── RUNBOOK.md                 # "주간이 이상하다/막혔다/동결을 풀어야 한다" 5단계
├── examples/
│   ├── qpg.example.json           # 설정 예시 (부록 A)
│   ├── snapshot.example.json      # snapshot --json 출력 예 (부록 B.1)
│   └── freeze.example.json        # freeze --json 출력 예 (부록 B.4)
└── tests/
    ├── __init__.py
    ├── support.py                 # 임시 DB·ManualClock·픽스처·명령 실행기 (§14.1)
    ├── workers.py                 # 멀티프로세스 워커(모듈 최상위 함수)
    └── test_*.py                  # 21개 파일 (§14.2)
```

### 1.2 모듈 책임 (각 모듈이 아는 것 / 모르는 것)

| 모듈 | 책임 | 모르는 것(의도) |
|---|---|---|
| `errors.py` | 예외 계층, `ExitCode`, 오류 표 | 정책·DB |
| `units.py` | %·USD 문자열 → 정수, 정수 → 표기, 비율 산술(half-up) | 시간·정책·DB |
| `clock.py` | `now()` 하나(초) | 그 외 전부 |
| `timeutil.py` | `tz_for`, `day_start`, `iso_parse/iso_z`, `is_reset` | 정책·DB |
| `jsonio.py` | `dumps`(정규)·`emit`·`sanitize`·`one_line`·`redact`·`envelope` | 모델 |
| `models.py` | dataclass/Enum + `to_dict()` | DB·정책 |
| `params.py` | 설정 숫자를 검증된 `Thresholds`/`Freshness`로 | 파일 읽기 |
| `config.py` | `qpg.json` 화이트리스트·기본값·`routines` 매핑 | DB·정책 수식 |
| `policy.py` | `ladder_for`, `allocate`, `decide` — **순수 함수** | DB·파일·시계 |
| `burn.py` | `pair_points`, `day_buckets`, `baseline`, `detect_spike`, `score_causes`, `project` — **순수 함수** | DB·파일 |
| `schema.py` | `CORE_STATEMENTS`(순서 있는 DDL), `SCHEMA_SQL`(파생), `APPLICATION_ID`, `SCHEMA_VERSION` | 연결 |
| `store.py` | 연결·PRAGMA·`BEGIN IMMEDIATE`·재시도·체인 추가·무결성 조회 | 정책·모델 의미 |
| `ingest.py` | 경로 봉인, 4종 리더(제너레이터), 별칭 해석 | DB 쓰기(리더는 값만 낸다) |
| `ledger.py` | 유일하게 쓰기 트랜잭션을 조립(스냅샷·계획·판정·홀드·해제·이벤트) | CLI 인자 |
| `checklist.py` | `Hold` + `RoutineBinding` → `FreezeEffect` 명령 줄 | 실행 |
| `report.py` | `Report`/`BurnSummary` → Markdown·dict | 쓰기 |
| `doctor.py` | 22개 검사(읽기 + savepoint 프로브) | 수정(`--fix` 없음) |
| `selftest.py` | 12 시나리오를 임시 디렉터리에서 실행 | 실제 원장 |
| `cli.py` | argparse·디스패치·봉투·종료 코드 | SQL 직접(금지) |

### 1.3 모듈 의존 방향 (역참조 금지)

```
errors ← units ← timeutil ← params ← policy ← burn ← config
                                            ↘ store ← ledger ← cli
                                                      ↘ ingest ↗
                                            checklist ← (ledger가 Hold를 넘긴다)
                                            report · doctor · selftest ← (ledger·policy·burn)
```

- `units`는 아무것도 import하지 않는다(표준 `decimal`, `re`만).
- `policy`·`burn`은 **순수 함수**다: DB·파일·`time.time()`·환경변수를 모른다. 그래야 수식 테스트가 빠르고 결정적이다.
- `store`는 `schema`·`errors`만 안다(정책을 모른다).
- `ledger`가 유일하게 `store`·`policy`·`burn`·`config`를 조합한다.
- `cli`는 `ledger`·`config`·`report`·`doctor`·`selftest`만 부른다. **SQL 문자열을 직접 쓰지 않는다**(테스트가 `grep`).

### 1.4 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "quota-pool-guard"
version = "0.1.0"
description = "Split a 5-hour/weekly AI quota across pools with expiring holds — stdlib only"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["quota", "budget", "sqlite", "stdlib", "guard"]

[project.scripts]
quota-pool-guard = "quota_pool_guard.cli:main"

[tool.setuptools]
packages = ["quota_pool_guard"]
```

> `pyproject.toml`은 설치를 강제하지 않는다. 저장소 안에서는 `bin/quota-pool-guard`와 `python -m quota_pool_guard`가 `sys.path`로 동작한다(§1.5). 패키지 데이터가 없으므로 `zipapp` 배포도 가능하다(README에 "패키지 데이터 없음"을 적는다).

### 1.5 런처 두 개 (정확한 내용)

`bin/quota-pool-guard` (POSIX, 실행 비트 `100755`):

```python
#!/usr/bin/env python3
"""quota-pool-guard POSIX launcher — 저장소 루트를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path:
    sys.path.insert(0, _root)

from quota_pool_guard.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/quota-pool-guard.cmd` (Windows, CRLF):

```bat
@echo off
rem quota-pool-guard Windows launcher
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "ROOT=%~dp0.."
python -X utf8 "%ROOT%\bin\quota-pool-guard" %*
exit /b %ERRORLEVEL%
```

- `-X utf8`은 Windows 콘솔의 cp949 파이프에서 한글·`—`·`·`가 깨지지 않게 한다.
- `%*`는 인자를 그대로 넘긴다. 경로에 공백이 있어도 `"%~dp0"` 확장이 처리한다.
- `.py` 보조 스크립트를 `python file.py`가 아니라 `python -X utf8 file.py`로 부르는 이유(Windows `WinError 193` 회피)는 §13.2.

### 1.6 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
*.db
*.db-wal
*.db-shm
data/
tmp/
reports/*.json
.DS_Store
Thumbs.db
.idea/
.vscode/
```

`.gitattributes`:

```
* text=auto eol=lf
*.cmd text eol=crlf
*.bat text eol=crlf
*.db binary
*.db-wal binary
*.db-shm binary
*.pyc binary
```

### 1.7 `__init__.py` — 공개 API

```python
"""quota-pool-guard — 5시간·주간 한도를 풀로 나눠 쓰는 판정기 (stdlib only)."""

from __future__ import annotations

__version__ = "0.1.0"

from .config import Config, RoutineBinding, load_config
from .errors import (ConfigError, HoldError, InputError, IntegrityError, PolicyError,
                     QpgError, StoreError, UsageError)
from .ledger import FreezeResult, IngestResult, InitResult, QpgLedger, SnapshotResult, UnfreezeResult
from .models import (Allocation, Anomaly, BurnPoint, BurnSummary, CauseScore, Decision, Hold,
                     Ladder, Plan, Pool, Report, Snapshot, Verdict, WindowReading)
from .units import format_pct, parse_pct, parse_ppm, parse_usd_micro, remaining_ppm

__all__ = [
    "__version__",
    "QpgLedger", "SnapshotResult", "IngestResult", "InitResult", "Decision", "FreezeResult",
    "UnfreezeResult", "Report",
    "Snapshot", "WindowReading", "BurnPoint", "BurnSummary", "CauseScore", "Anomaly",
    "Allocation", "Plan", "Hold", "Pool", "Ladder", "Verdict",
    "Config", "RoutineBinding", "load_config",
    "parse_pct", "parse_ppm", "parse_usd_micro", "format_pct", "remaining_ppm",
    "QpgError", "UsageError", "ConfigError", "InputError", "PolicyError", "HoldError",
    "StoreError", "IntegrityError",
]
```


---

## 2. 실행 규약 (전 도구 공통)

### 2.1 런타임·언어

| 항목 | 규약 |
|---|---|
| Python | 3.10+ (`match` 문 사용 금지 — 3.10에서만 되고 3.9 CI가 없으므로 불필요. 쓰지 않는 것이 단순) |
| 표준 라이브러리 | `argparse`·`sqlite3`·`json`·`hashlib`·`decimal`·`dataclasses`·`enum`·`pathlib`·`datetime`·`zoneinfo`·`os`·`sys`·`time`·`uuid`·`re`·`typing`·`unittest` |
| 외부 패키지 | **0개**. `pytest`·`freezegun`·`tzdata`·`tomli` 없음 |
| 네트워크 | **0회**. `urllib`·`socket`·`requests` import 금지(테스트가 `grep`으로 확인) |
| `assert` | 코드에 금지(`python -O`에서 사라지면 판정이 바뀐다). 검사는 `if …: raise` |
| 파일 쓰기 | `Path.write_text(..., encoding="utf-8", newline="\n")` 또는 `open(..., "w", encoding="utf-8", newline="\n")` |
| 경로 | `pathlib.Path`만. 문자열 연결로 경로를 만들지 않는다 |
| 시각 | 벽시계 초 정수(epoch). 영속 비교에 `time.monotonic()` 쓰지 않는다(§2.4) |
| 출력 | stdout 1줄 JSON(봉투) 또는 사람용 요약. 진행·경고는 stderr |
| 종료 | `main(argv) -> int` 반환값을 `sys.exit` |

### 2.2 표준 입력·출력 인코딩

```python
def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError):     # 이미 감싼 스트림·리다이렉트
            pass
```

- `PYTHONIOENCODING=utf-8`을 **요구하지 않는다**(런처가 `-X utf8`로도 넣는다). 코드가 스스로 reconfigure한다.
- JSON 출력은 `ensure_ascii=False`. 인코딩 실패는 `errors="replace"`로 재시도하고 **성공을 주장하지 않는다**(`QPG-W018`을 붙이지는 않는다 — 출력 경고 코드가 아니다. stderr 한 줄로 알린다).

### 2.3 설정 파일(`qpg.json`) 해석

- JSON만 지원한다. TOML은 파서를 하나 더 만들어야 하므로 넣지 않는다(cc-fire-bridge가 TOML 부분집합을 만든 것과 다른 선택이며, 이 도구는 설정 키가 단순해 JSON으로 충분하다).
- **화이트리스트**: §2.3.1 표에 없는 키는 `QPG-E203`. 오타가 조용히 무시되면 정책이 기본값으로 돌아간다.
- **타입 엄격**: 숫자는 `int`만(JSON `true/false`는 `bool`이고 `int`의 하위형이므로 `isinstance(x, bool)`를 먼저 배제).
- **버전**: `"version": 1` 필수. 다르면 `QPG-E213`.
- **상대 경로**: `db_path`·`ingest.*.path`는 **설정 파일 위치 기준**으로 해석한다(`config_path.parent`).
- **환경변수**: `QPG_CONFIG`(설정 경로), `QPG_DB`(DB 경로), `QPG_JSON=1`(=`--json`), `NO_COLOR`(색 없음). `QPG_DB`는 `--db`보다 약하고 설정보다 세다(`--db` > `QPG_DB` > `config.db_path` > `~/.quota-pool-guard/qpg.db`).
- **탐색 순서**: `--config` > `QPG_CONFIG` > `./qpg.json` > `~/.quota-pool-guard/qpg.json` > 내장 기본값. **찾은 파일이 없어도 동작한다**(기본값) — 단 `doctor`는 "설정 파일 없음"을 INFO로 표시한다.

#### 2.3.1 설정 키 표 (정본)

| 키 | 타입 | 기본값 | 범위·규칙 |
|---|---|---|---|
| `version` | int | (필수) | `1` |
| `db_path` | str | `"qpg.db"` | 파일 경로(설정 파일 기준 상대 가능), 길이 ≤ 512 |
| `display_tz` | str | `"Asia/Seoul"` | `ZoneInfo` 이름. 실패 시 고정 오프셋 + `QPG-W017`. `utc_offset_minutes`도 없으면 `QPG-E211` |
| `utc_offset_minutes` | int \| null | `null` | `-840..840`. tz DB 없을 때만 쓰인다(자동 채움 금지) |
| `actor` | str | `"local-user"` | 1..64자, 제어문자 금지 |
| `busy_timeout_ms` | int | `5000` | 100..60000 |
| `snapshot_max_age_sec` | int | `21600` | 60..604800 (주간 신선도) |
| `session_max_age_sec` | int | `3600` | 60..21600 (세션 신선도) |
| `thresholds.guarded_remaining_ppm` | int | `300000` | 1..1000000 |
| `thresholds.tight_remaining_ppm` | int | `150000` | ≤ guarded |
| `thresholds.critical_remaining_ppm` | int | `50000` | ≤ tight |
| `thresholds.session_high_ppm` | int | `800000` | ≤ session_critical |
| `thresholds.session_critical_ppm` | int | `950000` | 0..1000000 |
| `thresholds.spike_ratio_ppm` | int | `2000000` | 1000000..10000000 (2.0배) |
| `thresholds.spike_min_delta_ppm` | int | `20000` | 0..1000000 (2%p) |
| `thresholds.baseline_days` | int | `7` | 3..14 |
| `thresholds.baseline_min_days` | int | `3` | 1..baseline_days |
| `policy.max_hold_minutes` | int | `10080` | 1..10080 |
| `policy.default_hold_minutes` | int | `120` | 1..max_hold_minutes |
| `policy.policy_hold_minutes` | int | `720` | 1..max_hold_minutes (정책 홀드 만료) |
| `policy.reason_min_len` | int | `8` | 4..200 |
| `policy.hobble_factor_ppm` | int | `1110000` | 1000000..2000000. 브리프·루틴 `est`에만 곱하는 추정 계수(§6.7) |
| `policy.plan_max_age_sec` | int | `21600` | 60..86400. `check`가 이보다 낡은 계획을 새로 만드는 기준 |
| `policy.est_ppm_default.<pool>` | int | 풀별(§2.3.2) | 0..100000 |
| `pools.<pool>.weight_ppm` | int | 풀별 | 0..1000000 |
| `pools.<pool>.reserve_ppm` | int | 풀별 | 0..1000000 |
| `pools.<pool>.priority` | int | 풀별 | 1..4, 서로 달라야 한다 |
| `pools.<pool>.enabled` | bool | `true` | — |
| `quota.weekly_nano` | int \| null | `null` | 1000000000..10**15. 비용→ppm 환산 시에만 |
| `ingest.budgetctl.enabled` | bool | `false` | — |
| `ingest.budgetctl.path` | str \| null | `null` | DB 파일. `enabled=true`면 필수 |
| `ingest.budgetctl.table` | str | `"reservations"` | `reservations` \| `ledger` |
| `ingest.budgetctl.since_days` | int | `30` | 0..365 |
| `ingest.headless.enabled` | bool | `false` | — |
| `ingest.headless.path` | str \| null | `null` | JSONL 파일 또는 디렉터리 |
| `ingest.headless.default_model` | str \| null | `null` | JSONL에 `model`이 없을 때 쓰는 값(귀속용) |
| `ingest.prefix_guard.enabled` | bool | `false` | — |
| `ingest.prefix_guard.path` | str \| null | `null` | 감사 JSONL |
| `ingest.cron_guard.enabled` | bool | `false` | — |
| `ingest.cron_guard.path` | str \| null | `null` | cron-guard DB(읽기 전용) |
| `ingest.circuit_guard.enabled` | bool | `false` | — |
| `ingest.circuit_guard.path` | str \| null | `null` | circuit-guard DB(읽기 전용). 체크리스트의 `--db`와 원인 후보 ⑤에 쓰인다 |
| `ingest.max_bytes` | int | `67108864` | 1MiB..1GiB |
| `ingest.max_skip_ratio_ppm` | int | `100000` | 0..500000 (10% 초과 skip → `QPG-E321`) |
| `routines` | array | `[]` | 각 항목 `{id, pool, tool, job_id, model?}` (§2.3.3) |
| `chain_anchor_path` | str \| null | `null` | 있으면 체인 꼬리 해시를 파일에도 쓴다 |
| `report.default_since` | str | `"7d"` | `Nd`/`Nh`/ISO |
| `report.max_rows` | int | `200` | 1..5000 |

#### 2.3.2 풀 기본값 (초기 시드 = `pools` 표)

| pool | weight_ppm | reserve_ppm | priority | est_ppm_default | 역할 |
|---|---:|---:|---:|---:|---|
| `cc-interactive` | 400000 (40%) | 50000 (5%) | 1 | 5000 (0.5%) | 사람이 앉아 있는 대화형. **최후 보호** |
| `cc-headless` | 300000 (30%) | 0 | 2 | 20000 (2%) | 무인 `claude -p`·서브에이전트 |
| `duet-brief` | 200000 (20%) | 0 | 3 | 2000 (0.2%) | 아침 브리프·조건부 체크인 |
| `duet-routine` | 100000 (10%) | 0 | 4 | 5000 (0.5%) | 예약 루틴·지켜보기 감사 |

- 합 100%. `doctor` D17이 합이 `100%`가 아니면 WARN, `1_000_000`을 넘으면 FAIL로 본다. `priority`는 §9.3 D18이 유일성을 확인하고, 설정 로드도 중복을 `QPG-E214`로 거부한다(배분의 trim이 priority에 의존한다).
- `priority`는 **동점 조정 순서**다: 잔여가 모자라 배분을 깎을 때 priority가 큰 풀부터 깎는다.

#### 2.3.3 `routines` 항목 (동결 체크리스트의 입력)

```json
{
  "id": "morning-brief",
  "pool": "duet-brief",
  "tool": "duet",
  "job_id": "morning-brief-0800",
  "model": "claude-opus-5-5"
}
```

| 필드 | 필수 | 규칙 |
|---|---|---|
| `id` | ✅ | 1..64자, `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, 중복 금지(`QPG-E208`) |
| `pool` | ✅ | 4풀 중 하나 |
| `tool` | ✅ | `duet` \| `cc-headless` \| `cron-guard` \| `manual` |
| `job_id` | `tool="cron-guard"`면 ✅ | 1..128자. cron-guard `jobs.job_id`. `tool`이 다르면 `null` 또는 생략(둘은 같은 뜻) |
| `model` | ⬜ | 1..128자. 귀속(`model_pool`) 우선순위에 쓰인다 |
| `tool`·`pool` 조합 | — | `duet*` 풀은 `duet` 또는 `cron-guard`, `cc-*` 풀은 `cc-headless`·`cron-guard`·`manual`만. 위반은 `QPG-E207` |

### 2.4 시간 규약

| 항목 | 규약 |
|---|---|
| 내부 시각 | `int` epoch **초**(UTC 기준 값). 표시만 `display_tz` |
| API 시각 인자 | `str` ISO8601(`2026-12-14T03:10:42Z`, `+09:00`, 오프셋 없으면 `display_tz`) 또는 `int` epoch |
| 사람 표기 | `iso_z()` = `YYYY-MM-DDTHH:MM:SSZ`(UTC) — JSON 봉투의 `at` |
| 일 경계 | `display_tz`의 자정. **달력 산술**로 다음 날을 구한다(`+86400` 금지 — DST) |
| 시계 주입 | `ManualClock(start)`; 테스트는 env 대신 주입. `QPG_NOW`는 `QPG_TESTING=1` **그리고** `meta.testing_clock='manual'`일 때만 유효 |
| 신선도 | `age = now - captured_at`. `age < 0`(미래)은 경고 `QPG-W018`, `age > max`면 fail_closed |
| 만료 비교 | `expires_at > now`면 유효, `== now`면 만료(경계는 만료 쪽) |
| CLI 데드라인 | `--deadline SEC`가 있으면 `time.monotonic() >= deadline`을 **긴 루프(수집·리포트)에서만** 확인하고 `QPG-E705`(exit 2)로 끝낸다. 판정 경로에는 데드라인을 걸지 않는다(중간에 끊긴 판정은 거짓말이 된다) |

> `time.monotonic()`을 쓰는 유일한 곳이 CLI 데드라인이다. 영속 데이터 비교에는 절대 쓰지 않는다(재부팅하면 0으로 돌아간다).

---

## 3. 해결 문제와 이웃 도구 경계

### 3.1 왜 이 도구가 필요한가 (문제의 구조)

정본 §1.3의 사실을 그대로 옮기면:

1. **한도가 공유된다** — Claude Code와 듀엣이 **같은 5시간/주간 한도**를 쓴다. 한쪽이 먹은 양이 다른 쪽의 "안 막힘"을 설명하지 못한다.
2. **듀엣 브리프·체크인은 주간 한도만 먹는다** — 5시간 세션에는 안 잡힌다. 그래서 "오늘 CC는 안 막혔는데 주간이 줄었다"가 되고, 원인 추적이 안 된다.
3. **하루 5%씩 새는 패턴**이 실측에 있다(주 35%). 원인은 대개 브리프·체크인이다(정본 §2.3, X20⑥).
4. **제품에는 API가 없다** — 사용량을 프로그램으로 읽을 방법이 없어서(정본 §1.7) 사람이 옮겨 적는 수밖에 없다.

이 네 가지가 겹치면 "지금 무엇을 멈춰야 하나"를 사람이 매번 계산해야 한다. `qpg`는 그 계산을 **한 번 정해 두고 매번 기계로** 한다.

### 3.2 이웃 도구와의 경계

| 축 | `budgetctl` | `cron-guard` | `prefix-guard` | `qpg` |
|---|---|---|---|---|
| 질문 | 이 호출에 **돈**을 써도 되나 | 이 예약 작업이 **돌았나/멈췄나** | 이 요청이 **캐시를 깼나** | 이 풀에 **쿼터 %**를 써도 되나 |
| 단위 | nano USD (호출 1건) | 실행 1회 | 요청 1건·토큰 | **ppm of quota** + 풀 |
| 시간축 | 일·월·롤링 창 | 주기·유예 | 세션·요청 쌍 | **주간 창 + 5시간 창** |
| 강제 방식 | 예약·정산·거절 | 기록·판정 | 린트·계측 | **배분·판정·시한부 동결** |
| 산출물 | `GateDecision` | `check` 종료 코드 | 감사 JSONL | `Decision`·`Plan`·`Hold` |

- **`budgetctl`을 대체하지 않는다.** 돈(API 청구)과 구독 쿼터(%)는 다른 축이다. 같은 호출이 `budgetctl`에서는 `$0.03`, `qpg`에서는 "주간의 0.02%"가 될 수 있다. 두 도구가 같은 사고(폭주)를 다른 층에서 막는다.
- **`cron-guard`의 실행 원장과 `qpg`의 동결은 키가 다르다**(`run_id` vs `hold_id`). `qpg`는 `cron-guard`의 `jobs`를 **읽기만** 해서 체크리스트의 대상 이름을 확인한다.
- **`prefix-guard`는 토큰 낭비의 원인을 알려 준다**(캐시 손실 = 같은 토큰을 두 번 지불). `qpg`는 그 손실을 "원인 후보 ⑤ 장문 컨텍스트/캐시 손실"의 근거로만 쓴다.
- **`hobble-audit`의 선행값(prior)** 이 정책 기본값의 근거다: 부스터(IMPORTANT/MUST) `+11%`, 중복 리뷰 단계 `+89%`, 강제 서브에이전트 위임 `+55%`, 검증 리추얼 `+23%`. 단 이 값들은 hobble-audit 자신이 **"illustrative prior — 자체 eval 필요"**로 라벨링한 추정치이고(`quality`=`null`, 실측 아님), qpg는 **대소만 참고**해 `duet-brief`·`duet-routine`의 `est_ppm`을 대화형보다 낮게 잡고, "검증 리추얼이 붙은 브리프"의 추정 배수를 올린다(§6.7).
- **`run-journal`**은 `qpg`의 동결·해제 결정을 3줄로 남기는 곳이다. `qpg`는 **명령 줄만** 낸다(같은 DB를 두 도구가 쓰지 않는다).
- **`circuit-guard`**는 동결 중 재시도 폭주를 막는 층이다. `qpg`는 체크리스트에 `circuit-guard trip`을 넣고, 원인 후보 ⑤(재시도 폭주)의 근거로 `breaker` 상태를 읽는다.

### 3.3 연동 계약 (실측 근거 — 이 저장소에서 확인한 값)

> 아래 값은 2026-12-13~14에 `repos/agent-toolkit`의 **실제 파일과 실행 결과**로 확인했다. 문서(PLAN)와 구현이 다르면 **구현**을 따른다(그 차이를 각 절에 적었다).

#### 3.3.1 `budgetctl` (읽기 전용)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `budgetctl [--db DB] [--json] [--timezone TZ] {init,status,selftest,doctor,version,limit,price,gate,settle,void,fail,ok,kill,unkill,drift}` | `budgetctl/budgetctl/cli.py`, `python -m budgetctl --help` |
| `status --json` 키 | `db, application_id, schema_version, timezone, limits, kill_switches, active_cooldowns, reservations` (실측: `{"db": ..., "application_id": "0x42554354", "schema_version": 1, "timezone": "Asia/Seoul", "limits": [], "kill_switches": [], "active_cooldowns": [], "reservations": {}}`) | `python -m budgetctl --json status` |
| DB 표(구현) | `limits`, `reservations`, `cooldowns`, `kill_switches`, `pricing` | `budgetctl/budgetctl/ledger.py` `SCHEMA_STATEMENTS` |
| `reservations` 열 | `id TEXT PK, job, model, session, idem_key, state IN ('reserved','settled','void'), est_nano, actual_nano, input_tokens, output_tokens, started_at REAL, expires_at REAL, settled_at REAL, meta_json` | 같은 파일 86~101행 |
| 시각 타입 | **`REAL`(초, 소수)** — PLAN v1.1 DDL의 `INTEGER`와 다르다 | 같은 파일 97행 |
| 신원 | `PRAGMA application_id = 0x42554354`(`BUCT`) | `status --json`의 `application_id` |
| 금액 | `*_nano` 정수(1 USD = 1e9) | `budgetctl --help`의 `--est-nano`, `est_nano` 열 |
| 종료 코드 | `0` 성공 · `1` 사용법/설정 · `2` 내부 · `3` **거절**(DENIED) · `4` **예약 오류**(RESERVATION) · `5` **저장소 불가**(UNAVAILABLE) · `6` 무결성 · `7` selftest · `130` SIGINT | `budgetctl/budgetctl/errors.py` 7~15행 |

**`qpg`가 쓰는 방법**: `config.ingest.budgetctl.table`(기본 `reservations`)을 `sqlite3.connect("file:<path>?mode=ro", uri=True)`로 열어 `SELECT id, job, model, session, state, est_nano, actual_nano, input_tokens, output_tokens, started_at FROM <table> WHERE started_at >= ?`만 한다. **한 행도 쓰지 않는다**(`mode=ro` + `PRAGMA query_only=ON` 이중).
`state='void'`는 제외하고, `actual_nano`가 있으면 그것을, 없으면 `est_nano`를 쓴다(budgetctl의 청구 규칙과 같다). `started_at`은 `REAL`이므로 `int(round(x))`로 초를 만든다 — **여기서만** `float`이 등장하며, 즉시 정수로 바꾸고 원장에는 정수만 넣는다.
`table='ledger'`는 **forward-compat 옵션**이다: `budgetctl` 문서(v1.1 PLAN)의 표 이름이고 이 저장소 구현에는 없다. 설정에 넣으면 표 부재로 `QPG-E315`가 나고, 어댑터는 `reservations`만 실측 검증됐다(부록 G).

#### 3.3.2 `cron-guard` (읽기 + 명령 줄 생성)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `init, register, enable, disable, unregister, wrap, check, migration-audit, migration-verify, migration-ack, board, outbox, flush-outbox, version` | `cron-guard/README.md` 표, `python -m cron_guard --help` |
| `disable` | `cron-guard disable <job> [--reason REASON]` — `enabled=0`, `disabled_at`, `disabled_reason` 기록(이력 보존) | `python -m cron_guard disable --help` |
| `enable` | `cron-guard enable <job>` | 같은 README |
| `check` 종료 | `0 OK · 10 WARN_STALE · 20 CRITICAL_MISSING · 2 설정 · 3 내부` | `cron_guard/cli.py`, README |
| `board` | `board [--format {md,json}] [--out OUT] [--recent N] [--now NOW]` | `python -m cron_guard board --help` |
| DB 표 | `schema_meta`, `jobs(job_id PK, name, command, schedule, expected_interval_sec, grace_sec, enabled, owner, done_line, last_run_at, last_success_at, consecutive_failures, disabled_at, disabled_reason, last_exit_code, migrated_from, first_run_at, created_at, updated_at)`, `runs`, `migration_plans`, `migration_items`, `outbox` | `cron_guard/ledger.py` 89~193행 |
| 시각 타입 | `jobs.last_run_at`·`last_success_at`·`disabled_at` 은 **ISO8601 TEXT**다(qpg의 정수 epoch과 다르다). qpg는 이 열들을 **비교에 쓰지 않고**, 체크리스트 문구에만 옮겨 적는다 | 같은 파일 104~112행 |
| DB 경로 | `--db` > `CRON_GUARD_DB` > 설정 `db_path`(설정 파일 기준) | README 설정 절 |

**`qpg`가 쓰는 방법**: `ingest.cron_guard.enabled=true`면 `jobs`를 `mode=ro`로 읽어 **동결 대상 job_id가 실제로 존재하는지** 확인하고(`disabled` 상태면 체크리스트에 "이미 꺼져 있음"으로 표시), 체크리스트에는 다음 줄을 **그대로** 넣는다:

```
cron-guard --db <path> disable <job_id> --reason "QPG hold <hold_id> until <ISO8601>"
cron-guard --db <path> enable  <job_id>
```

#### 3.3.3 `prefix-guard` (읽기 전용 — 감사 JSONL)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `analyze, lint, diff, report, selftest, doctor, version` | `prefix-guard/README.md` |
| 감사 레코드 | append-only JSONL **4종**: `run`(헤더), `request`, `session`, `run_end`. 원문(프롬프트) 미포함 | `prefix_guard/audit.py` `RECORD_TYPES`, `_assert_clean` |
| `session` 레코드 키 | `type, v, run_id, session, requests, pairs, breaks, by_cause{}, first_ts, last_ts, models[], input_total, cached_read, hit_rate, lost`(토큰), `lost_nano`, `saved_nano`, `never_formed_tokens`, `never_formed_nano`, `findings, skipped_in_session, incomplete` — **`model`·`ts`·`cause`·`usage` 는 없다**(모델은 `models[]`, 원인은 `by_cause{}`, 시각은 `first_ts`/`last_ts`) | `prefix_guard/cli.py` 782~796행 |
| `request` 레코드 키 | `type, v, run_id, session, seq, ts, model, prefix, cache_key, tokens{}, usage{provider,input_total,cached_read,cache_write,output,valid}`, `cause, kind, block, offset, matched, lost, never_formed, lost_nano, saved_nano, never_formed_nano, reconciliation, findings[]` | 같은 파일 743~757행, `_usage_record` 890~896행 |
| `run_end` | `run_id, finished_at, status, records, skipped, invalid_usage, findings_suppressed, totals{sessions, breaks, lost, lost_nano, saved_nano, never_formed, never_formed_nano, findings_by_severity, findings_hidden}, exit_code` | `prefix_guard/audit.py` `finish()` |
| 종료 코드 | `0/1/2/3/4/5/6/7/130` | README |
| 계약 | **한 번에 한 작성자**. 읽는 동안 파일이 늘 수 있다(꼬리 절단은 `run_end` 없음으로 보인다) | README "알려진 한계 9" |

**`qpg`가 쓰는 방식**: `type=request` 레코드만 `usage_events(source='prefix_guard')`로 넣는다(`session`은 집계라 `model`·`ts`가 없어 이벤트가 될 수 없다 — v1.1 정정). `lost`·`lost_nano`를 `lost_tokens`에 넣고, `model`·`session`·`ts`를 귀속 키로 쓴다(§7.4). `run`·`run_end`·`session`은 세지 않는다(중복·합계). 손상 줄은 `QPG-W014`로 세고 `max_skip_ratio_ppm`을 넘으면 `QPG-E321`로 실패한다.

#### 3.3.4 `hobble-audit` (정책 근거 — 읽기)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `init, scan, evidence, decide, gate, report, export-ledger, doctor, selftest, version` (`--json`, `--no-previews`) | `python -m hobble_audit --help` |
| finding 키 | `finding_id, rule_id, file_path, line_start/line_end, col_start/col_end, snippet_hash, confidence, recommendation, signals, occurrences, guard_id, target_model, advice, preview?` | `hobble_audit/models.py` `Finding.to_dict(include_preview=…)` |
| 원문 금지 | `preview`만, 원문 `snippet`은 v1.1에서 제거 | 같은 함수 docstring |
| 실측 근거값 | 부스터 `+11%` · 중복 리뷰 단계 `+89%` · 강제 위임 `+55%` · 검증 리추얼 `+23%` — 모두 `hobble_audit/data/patterns.json` 의 `prior.cost_delta_pct` 이고, `prior.label` 은 **"illustrative prior — 자체 eval 필요"**, `quality` 는 `null` 이다 | `patterns.json` · hobble-audit PLAN 1697~1699행 |

**`qpg`가 쓰는 방식**: 설정 `policy.hobble_factor_ppm`(기본 `1110000` = +11%)은 **부스터가 붙은 브리프·루틴 스킬**의 예상 소모에만 곱한다. 이 값의 출처는 hobble-audit `patterns.json` 의 `prior.cost_delta_pct` 이고, 그 레코드의 라벨은 **"illustrative prior — 자체 eval 필요"**이며 `quality` 는 `null` 이다 — 그러므로 README·`report`에는 "**부스터 규칙의 예시 선행값 +11%(자체 eval 전)**"이라고 적는다. "품질 이득 없음"이나 "공식 실측"이라고 쓰지 않는다(v1.1 정정: v1.0 표현은 근거보다 강했다). `qpg`는 hobble-audit DB를 **읽지 않는다** — finding의 유무에 따라 판정이 흔들리면 재현이 안 된다. 근거는 **문서화된 상수**로만 쓴다(§6.7).

#### 3.3.5 `run-journal` (명령 줄 생성)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `init, start, step, intent, heartbeat, await-approval, approve, deny, complete, fail, watchdog, recover, inspect, doctor, selftest` | `python -m run_journal --help` |
| 4줄 | `start --run R --steps S` → `step --run R --step S --key …` → `intent --run R --step S --token …` → `complete --run R --step S --token … --effect applied --ref …`. **`start` 없이 `step`은 exit 5(NOT_FOUND)**이고, 토큰은 `intent`가 아니라 **`step` 출력의 `token …` 줄**에서 나온다(2026-12-14 실행 실측) | `run-journal/README.md` + `python -m run_journal step` 실측 |
| 종료 코드 | `0` 실행 · `10` 이미 완료 · `11` 승인 대기 · `12` 거부 · `13` 남이 실행 중 · `14` 결과 불명(해결 필요) · `15` 중복 결정 · `16` 같은 단계 다른 입력 · `17` digest 불일치 · `1/2/3/4/5/6/8` | README 표 + `run_journal/errors.py` `EXIT_NAMES` |
| 계약 | `complete --effect applied`는 예약(intent) 없이는 `E311`로 거부 | README "Guarantees" |

**`qpg`가 쓰는 방식**: 동결·해제 결정의 4줄을 **출력**한다(`freeze --json`의 `journal` 배열, `report`의 각주). 실행은 사람이 한다(`qpg`는 run-journal DB를 열지 않는다):

```
run-journal start    --run freeze-<hold_id> --steps freeze:<pool>
run-journal step     --run freeze-<hold_id> --step freeze:<pool> --key "qpg:<hold_id>"
run-journal intent   --run freeze-<hold_id> --step freeze:<pool> --token <t> --external-key "qpg:<hold_id>"
run-journal complete --run freeze-<hold_id> --step freeze:<pool> --token <t> --effect applied --ref "<hold_id>"
```

#### 3.3.6 `circuit-guard` (읽기 + 명령 줄 생성)

| 계약 | 확인한 값 | 근거 |
|---|---|---|
| CLI | `run, status, list, trip, reset, disable, enable, events, doctor, bench, selftest, export, prune, config` (`--db`, `--json`) | `python -m circuit_guard --help` |
| `status --json` | `{"breakers": [...], "db": "...", "now": 1797185498.402342, "schema": "circuit-guard.status/1"}` | 실행 실측 |
| DB 표 | `meta`, `breaker(name PK, state IN ('closed','open','half_open','forced_open','disabled','metrics_only'), trip_count, opened_at, open_until, …)`, `window_sample`, `bulkhead_lease`, `retry_budget`, `event_log` | `circuit_guard/store/sqlite.py` 21~91행 |
| 계약 | 서킷 상태는 프로세스가 바뀌어도 이어진다 | README |

**`qpg`가 쓰는 방식**: 원인 후보 ⑤(재시도 폭주)의 근거로 `breaker`의 `state='open'`·`trip_count` 증가를 **읽기만** 한다. 동결 체크리스트의 선택 항목으로 `circuit-guard --db <path> trip <name> --reason "QPG hold <hold_id>"`를 넣는다(사용자가 고른 경우에만 — `freeze --with-breaker NAME`).

### 3.4 연동 실패 시 동작 (fail-closed 표)

| 상황 | 동작 | 코드 |
|---|---|---|
| `budgetctl` DB 없음/열 수 없음 | **그 입력만 건너뛰고** 나머지로 판정. `report`에 "budgetctl 미연결" 표시. `--strict-ingest`면 exit 5 | `QPG-W021`/`QPG-E501` |
| `budgetctl` `application_id` 불일치 | 그 입력 거부(0건), 경고. 판정은 계속(비용은 부가 정보) | `QPG-E314` |
| headless JSON 줄 깨짐 | 그 줄 skip, 비율 초과 시 실패 | `QPG-W014`/`QPG-E321` |
| `prefix-guard` 감사가 자라는 중 | 마지막 불완전 줄 skip(1줄), 경고 없음 | — |
| `cron-guard` job_id 불일치 | 체크리스트에서 "원장에 없는 job"으로 표시, 동결은 계속 | `QPG-W019` |
| 스냅샷 없음 | `check` → `fail_closed` | `QPG-E401` |
| 스냅샷이 신선도 초과 | `check` → `fail_closed`(rule `fail_closed_stale_weekly`, exit 4). `plan` → `QPG-E402` exit 4. `--allow-stale`이면 경고 후 진행 | `QPG-E402` |
| DB 잠김·손상 | `check` → exit 5 (fail-closed) | `QPG-E502`/`QPG-E506` |
| 체인 불연속 | `check` 거부, `doctor` FAIL | `QPG-E601`/`QPG-E602` |

> **원칙**: 부가 입력(비용·토큰)의 실패는 판정을 막지 않는다. **판정의 필수 입력(스냅샷·원장·계획)** 의 실패만 fail_closed다. 이 구분이 없으면 이웃 도구 하나가 죽었을 때 전체가 멈춘다.


---

## 4. 데이터 모델과 공개 시그니처

### 4.1 정수 단위 (`units.py`)

| 항목 | 값 |
|---|---|
| 비율 단위 | **ppm**: `100% = 1_000_000`, `1% = 10_000`, `0.0001% = 1` |
| 표시 정밀도 | `Settings > Usage`는 1% 단위(정수)로 보이지만, 사람이 `42.5`처럼 적을 수 있으므로 **소수 4자리**까지 받는다 |
| 금액 단위 | micro(`1 USD = 1_000_000`)·nano(`1 USD = 1_000_000_000`). `quota.weekly_nano`만 nano |
| 허용 범위 | ppm `0..1_000_000`, micro `0..10**12`(1,000,000 USD), nano `0..10**15` |
| 금지 | 스키마·API·바인딩에 `REAL`, `NUMERIC`, `float`. **모든 `INTEGER` 열이 `CHECK(typeof(x) = 'integer' OR x IS NULL)`로 REAL을 거부**하고(v1.1), 그래도 남은 `real` 행이 있으면 `doctor` D10 FAIL |
| Decimal 사용 | 입력 해석에만. 즉시 정수로 환산하고 보관하지 않는다 |
| 반올림 | **half-up 1회**, 정수 산술로: `(num * 2 + den) // (2 * den)` |

**해석 예 (percent → ppm)**

| 입력 | ppm | 비고 |
|---|---:|---|
| `"0"` | 0 | |
| `"0.0001"` | 1 | 최소 단위 |
| `"1"` | 10_000 | |
| `"30"` | 300_000 | 사다리 경계 |
| `"42.5"` | 425_000 | |
| `"42.55"` | 425_500 | |
| `"100"` | 1_000_000 | |
| `"100.01"` | — | `QPG-E302` |
| `"42.55555"` | — | `QPG-E303`(소수 5자리) |
| `"-1"` / `"1e3"` | — | `QPG-E301`(음수) / `QPG-E302`(1000%) |
| `"nan"` / `"inf"` | — | `QPG-E301`(`is_finite()` 선검사) |
| `42` (int) | — | `QPG-E120` — `--weekly-ppm 420000`처럼 이름에 단위를 박아 쓴다 |
| `42.5` (float) | — | `QPG-E121` |
| `"4.25e1"` | 425_000 | 지수 표기 허용(4자리 이내) |

**함수 시그니처**

```python
PPM_FULL = 1_000_000
MICRO_PER_USD = 1_000_000
NANO_PER_USD = 1_000_000_000
MAX_USD_MICRO = 1_000_000 * MICRO_PER_USD
MAX_PCT_DECIMALS = 4
MAX_USD_DECIMALS = 6


def parse_pct(value: str | Decimal, *, field: str = "pct") -> int:
    """퍼센트 표기를 ppm 정수로 바꾼다.

    str: 앞뒤 공백 제거 → `[0-9.eE+]`만 허용(앞의 `+` 허용, `-`는 QPG-E301)
         → Decimal 파싱(InvalidOperation → QPG-E301) → is_finite() 확인
         → quantize(Decimal("0.0001")) 결과가 다르면 QPG-E303
         → ×10_000 → int → 0..100 범위 확인(QPG-E302)
    Decimal: 같은 검사. int/bool: QPG-E120. float: QPG-E121.
    """


def parse_ppm(value: int, *, field: str = "ppm") -> int:
    """내부 ppm 값을 검증한다(이름이 `*_ppm`인 인자·`--weekly-ppm` 전용).

    bool은 거부(QPG-E120), int 아님(QPG-E120), 0..1_000_000 밖(QPG-E304).
    """


def parse_usd_micro(value: str | Decimal, *, field: str = "usd") -> int:
    """USD 표기를 micro 정수로. 소수 6자리까지(QPG-E303), 0..1,000,000 USD(E305)."""


def format_pct(ppm: int, *, places: int = 2) -> str:
    """'42.50%' — float 없이 정수 산술로 half-up. places=0이면 '43%'."""


def format_ppm(ppm: int) -> str:
    """'425000ppm' — 로그·JSON 보조 표기."""


def format_usd_micro(micro: int) -> str:
    """'120.50' — 통화기호 없음."""


def remaining_ppm(used_ppm: int) -> int:
    """`1_000_000 - used_ppm`, 0..1_000_000으로 clamp."""


def ratio_ppm(part: int, whole: int) -> int:
    """part/whole을 ppm으로. whole<=0이면 0. half-up."""


def mul_ppm(base_ppm: int, factor_ppm: int) -> int:
    """base × factor(ppm) → ppm, half-up. 예: 200000 × 1110000 → 222000."""


def rate_per_day_ppm(delta_ppm: int, dt_sec: int) -> int:
    """delta_ppm / dt_sec × 86400. dt_sec<=0 또는 delta<0은 ValueError(호출자가 리셋을 먼저 거른다)."""
```

**불변식**: `parse_pct("0")==0`, `parse_pct("100")==PPM_FULL`, `format_pct(parse_pct("42.5"))=="42.50%"`, `remaining_ppm(used)+used==1_000_000`(0≤used≤1e6), `mul_ppm`·`ratio_ppm`은 단조 증가.

### 4.2 Enum·상수 (`models.py`)

```python
from __future__ import annotations

import enum
from dataclasses import dataclass, field

POLICY_VERSION = "qpg-policy/1"
CLI_SCHEMA = "qpg-cli/1"
CHAIN_SCHEMA = "qpg-chain/1"


class Pool(str, enum.Enum):
    CC_INTERACTIVE = "cc-interactive"
    CC_HEADLESS = "cc-headless"
    DUET_BRIEF = "duet-brief"
    DUET_ROUTINE = "duet-routine"

    @classmethod
    def parse(cls, value: str) -> "Pool":
        """모르는 값은 UsageError(QPG-E111)."""


class Ladder(str, enum.Enum):
    NORMAL = "normal"
    GUARDED = "guarded"
    TIGHT = "tight"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class Verdict(str, enum.Enum):
    ALLOW = "allow"
    HOLD = "hold"
    FAIL_CLOSED = "fail_closed"


class SessionLevel(str, enum.Enum):
    OK = "ok"
    HIGH = "high"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class HoldKind(str, enum.Enum):
    WEEKLY_LOW = "weekly_low"
    SESSION_HIGH = "session_high"
    ANOMALY = "anomaly"
    MANUAL = "manual"


class AnomalyCause(str, enum.Enum):
    BRIEF_CHECKIN = "brief_checkin"      # ① 브리프·체크인
    WATCH_AUDIT = "watch_audit"          # ② 지켜보기·주기 감사
    MODEL_EFFORT = "model_effort"        # ③ 모델·effort 상향
    LONG_CONTEXT = "long_context"        # ④ 장문 컨텍스트·캐시 손실
    RETRY_STORM = "retry_storm"          # ⑤ 재시도 폭주
    UNKNOWN = "unknown"


class Severity(str, enum.Enum):
    NOTICE = "notice"
    WARNING = "warning"
    CRITICAL = "critical"


class Confidence(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Source(str, enum.Enum):
    MANUAL = "manual"
    BUDGETCTL = "budgetctl"
    HEADLESS = "headless"
    PREFIX_GUARD = "prefix_guard"
    CRON_GUARD = "cron_guard"
    CIRCUIT_GUARD = "circuit_guard"


POOLS: tuple[Pool, ...] = (Pool.CC_INTERACTIVE, Pool.CC_HEADLESS,
                           Pool.DUET_BRIEF, Pool.DUET_ROUTINE)
RULES: tuple[str, ...] = tuple(f"QPG-R{i:02d}" for i in range(1, 11))
FAIL_CLOSED_RULES: tuple[str, ...] = (
    "fail_closed_no_snapshot",
    "fail_closed_stale_weekly",
    "fail_closed_stale_session",
    "fail_closed_no_plan",
)
ALLOW_RULES: tuple[str, ...] = ("allow_ok", "QPG-R10")
```

### 4.3 값 객체 (`models.py` — 전 필드·`to_dict` 키)

> 모든 `to_dict()`는 **키 집합과 순서를 고정**한다. 금액·비율은 정수를 그대로, 사람용 표기는 `pct`/`usd` 보조 키로 함께 둔다. `None`은 키를 빼지 않고 `null`로 둔다.

```python
@dataclass(frozen=True, slots=True)
class Snapshot:
    snapshot_id: str
    captured_at: int
    weekly_used_ppm: int | None
    session_used_ppm: int | None
    weekly_reset_at: int | None
    session_reset_at: int | None
    promo_credit_micro: int | None
    plan_limit_micro: int | None
    paid_credit_micro: int | None
    source: str
    source_ref: str | None
    note: str | None
    origin_sha256: str
    created_ms: int

    def to_dict(self) -> dict[str, object]:
        """{snapshot_id, captured_at, captured_at_iso, weekly:{used_ppm, remaining_ppm, pct},
            session:{...}|null, credits:{promo_micro, plan_limit_micro, paid_micro}|null,
            source, source_ref, note}"""

    def weekly_remaining_ppm(self) -> int | None: ...
    def session_remaining_ppm(self) -> int | None: ...


@dataclass(frozen=True, slots=True)
class SnapshotInput:
    captured_at: int
    weekly_used_ppm: int | None = None
    session_used_ppm: int | None = None
    weekly_reset_at: int | None = None
    session_reset_at: int | None = None
    promo_credit_micro: int | None = None
    plan_limit_micro: int | None = None
    paid_credit_micro: int | None = None
    source: str = "manual"
    source_ref: str | None = None
    note: str | None = None

    def origin_sha256(self) -> str:
        """측정값만의 정규 JSON sha256.

        포함: captured_at, weekly_used_ppm, session_used_ppm, weekly_reset_at,
              session_reset_at, promo/plan_limit/paid micro, source
        제외: note, source_ref (사람 메모가 멱등키를 바꾸면 안 된다)
        """


@dataclass(frozen=True, slots=True)
class WindowReading:
    window: str            # "weekly" | "session5h"
    used_ppm: int
    captured_at: int
    reset_at: int | None
    snapshot_id: str
    source: str

    def age_sec(self, now: int) -> int: ...          # now - captured_at (음수 가능)
    def remaining_ppm(self) -> int: ...
    def to_dict(self) -> dict[str, object]:
        """{window, used_ppm, remaining_ppm, used_pct, captured_at, age_sec|null, reset_at}"""


@dataclass(frozen=True, slots=True)
class BurnPoint:
    day_start: int          # display_tz 자정의 epoch
    day: str                # "2026-12-13"
    delta_ppm: int          # 그 날 마지막 스냅샷까지 소모된 ppm(음수 없음)
    samples: int            # 그 날 델타에 기여한 쌍 수
    span_sec: int           # 그 날 델타가 덮는 시간 폭
    resets: int             # 그 날 감지된 리셋 횟수

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class BurnSummary:
    window: str
    days: int
    points: tuple[BurnPoint, ...]
    last24h_ppm: int
    baseline_ppm: int | None          # 하루 평균 ppm (기준일 제외)
    baseline_days: int                # 실제로 계산에 쓴 일수
    last_day_ppm: int                 # 기저 비교 대상(가장 최근 완결된 날)
    projection_exhaustion_at: int | None
    projection_days_x1000: int | None  # 소진까지 남은 날 ×1000 (7.5일 = 7500)
    remaining_ppm: int
    resets: int
    insufficient: bool                # 기저 계산 불가
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """{window, days, points:[BurnPoint], last24h:{ppm,pct}, baseline:{ppm,pct,days}|null,
            projection:{exhaustion_at, days_left_x1000}|null, remaining:{ppm,pct}, resets,
            insufficient}"""


@dataclass(frozen=True, slots=True)
class Allocation:
    pool: str
    budget_ppm: int
    floor_ppm: int
    cap_ppm: int
    priority: int
    rationale: str     # 짧은 근거 문구(≤200). plan/allocations에 그대로 남는다

    def to_dict(self) -> dict[str, object]:
        """{pool, budget_ppm, budget_pct, floor_ppm, cap_ppm, priority, rationale}"""


@dataclass(frozen=True, slots=True)
class Plan:
    plan_id: str
    created_at: int
    snapshot_id: str | None
    policy_version: str
    ladder: str
    weekly_used_ppm: int | None
    weekly_remaining_ppm: int | None
    session_used_ppm: int | None
    burn_day_ppm: int
    horizon_days: int
    distributable_ppm: int
    allocations: tuple[Allocation, ...]
    created_by: str

    def allocation(self, pool: Pool) -> Allocation | None: ...
    def to_dict(self) -> dict[str, object]:
        """{plan_id, created_at, snapshot_id, policy_version, ladder, weekly:{...}, session:{...},
            burn_day_ppm, horizon_days, distributable_ppm, allocations:[...], created_by}"""


@dataclass(frozen=True, slots=True)
class CauseScore:
    cause: str
    score: int              # 0..100
    confidence: str         # low|medium|high
    evidence: dict[str, object]

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class Anomaly:
    anomaly_id: str
    detected_at: int
    window_kind: str
    day_start: int
    day_ppm: int
    baseline_ppm: int
    ratio_ppm: int
    severity: str
    causes: tuple[CauseScore, ...]
    top_cause: str
    confidence: str
    snapshot_id: str | None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class Hold:
    hold_id: str
    pool: str
    kind: str
    created_at: int
    expires_at: int
    reason: str
    actor: str
    decision_id: str | None
    scope: dict[str, object]

    def is_active(self, now: int) -> bool: ...      # expires_at > now
    def seconds_left(self, now: int) -> int: ...
    def to_dict(self) -> dict[str, object]:
        """{hold_id, pool, kind, created_at, expires_at, expires_iso, seconds_left|null,
            reason, actor, decision_id, scope}"""


@dataclass(frozen=True, slots=True)
class Reason:
    code: str          # "QPG-R01" | "allow_ok" | "fail_closed_no_snapshot" | "QPG-W0xx"
    detail: str        # 한 줄, 200자 이내
    evidence: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class DecisionCore:
    verdict: str
    rule: str
    reasons: tuple[Reason, ...]
    expires_at: int | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Decision:
    decision_id: str
    at: int
    pool: str
    verdict: str
    rule: str
    reasons: tuple[Reason, ...]
    snapshot_id: str | None
    plan_id: str | None
    weekly_remaining_ppm: int | None
    session_used_ppm: int | None
    pool_budget_ppm: int | None
    pool_used_ppm: int | None
    headroom_ppm: int | None
    est_ppm: int | None
    hold_id: str | None
    expires_at: int | None
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """{decision_id, at, at_iso, pool, verdict, rule, reasons:[Reason], snapshot_id, plan_id,
            weekly:{remaining_ppm, remaining_pct}|null, session:{used_ppm, used_pct}|null,
            pool:{budget_ppm, used_ppm, headroom_ppm}|null, est_ppm, hold_id, expires_at}"""


@dataclass(frozen=True, slots=True)
class PoolStatus:
    pool: str
    weight_ppm: int
    budget_ppm: int
    used_ppm: int | None
    headroom_ppm: int | None
    holds: int
    last_verdict: str | None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class IngestCounts:
    source: str
    path: str
    lines_seen: int
    accepted: int
    skipped: int
    failed: int
    by_pool: dict[str, int]
    error_code: str | None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class Report:
    generated_at: int
    since: int
    weekly: WindowReading | None
    session: WindowReading | None
    burn: BurnSummary
    ladder: str
    pools: tuple[PoolStatus, ...]
    holds: tuple[Hold, ...]
    anomalies: tuple[Anomaly, ...]
    ingestion: tuple[IngestCounts, ...]
    chain_seq: int
    chain_verified: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    check_id: str          # "D01"
    name: str
    status: str            # "ok" | "warn" | "fail" | "skip"
    detail: str
    fix_hint: str | None = None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class DoctorReport:
    checks: tuple[DoctorCheck, ...]
    ok: int
    warn: int
    fail: int
    skip: int

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class SelftestCase:
    case_id: str
    name: str
    status: str            # "pass" | "fail" | "skip"
    ms: int
    detail: str = ""

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class SelftestReport:
    cases: tuple[SelftestCase, ...]
    passed: int
    failed: int
    skipped: int

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class ChainRow:
    seq: int
    at: int
    kind: str
    entity_id: str
    payload_sha256: str
    prev_hash: str
    hash: str

    def to_dict(self) -> dict[str, object]: ...
```

**반환 타입 (ledger가 돌려주는 것)**

```python
@dataclass(frozen=True, slots=True)
class InitResult:
    created: bool                 # True = 이번 호출이 스키마를 만들었다
    db: str
    schema_version: int
    tables: int
    views: int
    triggers: int
    pools: int
    chain_seq: int
    chain_hash: str

@dataclass(frozen=True, slots=True)
class SnapshotResult:
    snapshot: Snapshot
    deduplicated: bool
    previous: Snapshot | None        # 직전 스냅샷(있으면)
    warnings: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class IngestResult:
    counts: IngestCounts
    events_added: int
    events_skipped_duplicate: int
    warnings: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class FreezeEffect:
    target_tool: str        # cron-guard|run-journal|circuit-guard|duet|cc-headless
    target_id: str
    action: str             # disable|pause|trip|journal
    command: str

@dataclass(frozen=True, slots=True)
class FreezeResult:
    hold: Hold
    effects: tuple[FreezeEffect, ...]
    journal: tuple[str, str, str]
    dry_run: bool
    warnings: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class UnfreezeResult:
    released: tuple[tuple[str, int], ...]        # (hold_id, released_at)
    effects: tuple[FreezeEffect, ...]            # enable 명령 줄
    dry_run: bool
    warnings: tuple[str, ...]
```

### 4.4 파라미터 (`params.py`)

```python
@dataclass(frozen=True, slots=True)
class Thresholds:
    guarded_remaining_ppm: int = 300_000
    tight_remaining_ppm: int = 150_000
    critical_remaining_ppm: int = 50_000
    session_high_ppm: int = 800_000
    session_critical_ppm: int = 950_000
    spike_ratio_ppm: int = 2_000_000
    spike_min_delta_ppm: int = 20_000
    baseline_days: int = 7
    baseline_min_days: int = 3

    def validate(self) -> None:
        """`guarded >= tight >= critical >= 0`, `session_high <= session_critical`,
        `baseline_min_days <= baseline_days`. 위반은 ConfigError(QPG-E209)."""

    @classmethod
    def from_raw(cls, raw: Mapping[str, object]) -> "Thresholds": ...


@dataclass(frozen=True, slots=True)
class Freshness:
    snapshot_max_age_sec: int = 21_600
    session_max_age_sec: int = 3_600


@dataclass(frozen=True, slots=True)
class PolicyParams:
    max_hold_minutes: int = 10_080
    default_hold_minutes: int = 120
    policy_hold_minutes: int = 720
    reason_min_len: int = 8
    hobble_factor_ppm: int = 1_110_000
    plan_max_age_sec: int = 21_600
    est_ppm_default: Mapping[str, int] = field(default_factory=dict)

    def est_for(self, pool: Pool) -> int: ...


@dataclass(frozen=True, slots=True)
class QuotaParams:
    weekly_nano: int | None = None

    def cost_to_ppm(self, cost_nano: int) -> int | None:
        """`weekly_nano is None`이면 None(환산하지 않는다 — 호출자가 환산을 요구하면 `QPG-E206`).
        아니면 ppm = cost_nano × 1e6 ÷ weekly_nano (half-up), 쓰이면 경고 `QPG-W007`."""


@dataclass(frozen=True, slots=True)
class PoolRow:
    pool: str
    weight_ppm: int
    reserve_ppm: int
    priority: int
    enabled: bool
```

### 4.5 정책 수식 (`policy.py` — 순수 함수)

```python
def ladder_for(weekly_remaining_ppm: int | None, thresholds: Thresholds) -> Ladder:
    """None → UNKNOWN.
    remaining >= guarded → NORMAL
    tight  <= remaining < guarded → GUARDED
    critical <= remaining < tight → TIGHT
    remaining < critical → CRITICAL"""


def session_level(session_used_ppm: int | None, thresholds: Thresholds) -> SessionLevel:
    """None → UNKNOWN. used >= session_critical → CRITICAL.
    used >= session_high → HIGH. 그 외 OK."""


def pool_action(ladder: Ladder, level: SessionLevel, pool: Pool,
                *, anomaly_critical: bool = False) -> tuple[str, str | None]:
    """('allow'|'throttle'|'hold', 규칙ID) — §6.4의 64셀 표 그대로.
    allow는 `'allow_ok'` 또는 `'QPG-R10'`(최후 보호가 작동한 칸), throttle은 `None`, hold는 `QPG-Rxx`."""


def allocate(*, weekly_remaining_ppm: int, ladder: Ladder,
             pools: Sequence[PoolRow], thresholds: Thresholds,
             horizon_days: int) -> tuple[int, tuple[Allocation, ...]]:
    """(distributable_ppm, allocations). §6.3 수식(share → factor → trim → unclaimed →
    대화형). 반올림 초과는 priority 역순으로 깎는다.
    불변식: sum(budget) == R, factor 0인 풀의 budget == 0, floor <= budget <= cap."""


def decide(*, pool: Pool, now: int,
           weekly: WindowReading | None, session: WindowReading | None,
           thresholds: Thresholds, freshness: Freshness,
           plan: Plan | None, active_holds: Sequence[Hold],
           pool_enabled: bool, pool_used_ppm: int | None,
           est_ppm: int, anomaly: Anomaly | None,
           allow_stale: bool = False) -> DecisionCore:
    """§6.5 순서 그대로. I/O 없음. 판정 불가·정책 위반을 예외로 던지지 않는다."""


def hold_expiry(now: int, params: PolicyParams, *, minutes: int | None = None) -> int:
    """now + minutes×60. minutes 기본 `params.policy_hold_minutes`, 상한 `max_hold_minutes`."""


def hold_minutes_ok(minutes: int, params: PolicyParams) -> bool: ...
```

### 4.6 소모율·이상 탐지 (`burn.py` — 순수 함수)

```python
def pair_points(rows: Iterable[SnapshotLike], tz: tzinfo) -> tuple[BurnPoint, ...]:
    """captured_at 오름차순으로 인접 쌍을 만든다.
    dt = t2 - t1 > 0, delta = u2 - u1 >= 0 인 쌍만 델타로 센다.
    u2 < u1 이면 리셋으로 세고 델타를 버린다(그 날 resets += 1).
    델타가 여러 쌍이면 같은 날 버킷에 합산한다."""


def day_buckets(points: Iterable[BurnPoint]) -> dict[int, int]:
    """day_start → delta_ppm 합."""


def baseline(days: Mapping[int, int], *, day_start: int, baseline_days: int,
             min_days: int) -> tuple[int | None, int]:
    """(baseline_ppm, used_days). `day_start`(비교 대상 날)의 **직전** baseline_days일만 본다.
    데이터가 있는 날이 min_days 미만이면 (None, n). 평균은 half-up 정수."""


def detect_spike(day_ppm: int, baseline_ppm: int | None,
                 thresholds: Thresholds) -> tuple[bool, int, str]:
    """(is_spike, ratio_ppm, severity).
    baseline이 None 또는 0이면 (False, 0, 'notice').
    ratio_ppm = ratio_ppm(day_ppm, baseline).
    is_spike = day_ppm >= mul_ppm(baseline, spike_ratio) AND (day_ppm - baseline) >= spike_min_delta_ppm
    severity: ratio >= 3.0 → critical, ratio >= 그 외 spike → warning."""


def project(remaining_ppm: int, burn_day_ppm: int,
            now: int) -> tuple[int | None, int | None]:
    """(exhaustion_at, days_left_x1000). burn_day_ppm<=0이면 (None, None).
    days_left_x1000 = remaining × 1000 // burn_day_ppm (half-up).
    exhaustion_at = now + remaining × 86400 // burn_day_ppm."""


def score_causes(events: Sequence[EventLike], *, day_start: int, day_end: int,
                 prev_day_ppm: int | None, day_ppm: int,
                 breaker_open: bool, thresholds: Thresholds) -> tuple[CauseScore, ...]:
    """원인 후보 5개 점수. §6.6 표. 항상 5개(0점 포함)를 돌려주고 내림차순 정렬한다."""


def pick_top(scores: Sequence[CauseScore]) -> tuple[str, str]:
    """(top_cause, confidence). 최고 점수가 0이면 ('unknown','low')."""
```

### 4.7 저장소 (`store.py`)

```python
SCHEMA_VERSION = 1
APPLICATION_ID = 0x51504731      # 'QPG1'

class Store:
    def __init__(self, con: sqlite3.Connection, path: Path) -> None: ...

    @classmethod
    def connect(cls, path: str | Path, *, create: bool = False,
                busy_timeout_ms: int = 5_000, read_only: bool = False,
                allow_outside_root: bool = False,
                retry: RetryPolicy | None = None) -> "Store": ...

    def close(self) -> None: ...
    def __enter__(self) -> "Store": ...
    def __exit__(self, *exc: object) -> None: ...

    def transaction(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """BEGIN IMMEDIATE → fn → COMMIT. busy/locked는 백오프 재시도 후 QPG-E502."""

    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """BEGIN(지연) → fn → COMMIT. 일관된 읽기(쓰기 0)."""

    def append_chain(self, kind: str, entity_id: str, payload_sha256: str,
                     at: int) -> tuple[int, str]:
        """seq = MAX(seq)+1, prev = 마지막 hash, hash = sha256('qpg-chain/1'|seq|at|kind|
        entity_id|payload|prev). 반환 (seq, hash). 트리거가 연속성을 강제한다."""

    def verify_chain(self, *, limit: int | None = None) -> ChainStatus:
        """(verified, seqs_checked, first_bad_seq, tip_seq). 각 행의 hash와 prev 연결을 재계산."""

    def integrity_check(self) -> str: ...
    def foreign_key_check(self) -> list[tuple]: ...
    def user_version(self) -> int: ...
    def application_id(self) -> int: ...
    def journal_mode(self) -> str: ...
    def table_names(self) -> set[str]: ...
    def trigger_names(self) -> set[str]: ...
    def index_names(self, table: str) -> set[str]: ...
    def meta_get(self, key: str) -> str | None: ...
    def meta_set(self, key: str, value: str, *, now: int) -> None: ...
```

**연결 규칙**

- `create=False`이고 파일이 없으면 **열지 않고** `StoreError(QPG-E501)`("qpg init"). SQLite는 없는 경로를 빈 DB로 만들어 버리므로 `Path.exists()`를 먼저 본다. 경로가 디렉터리면 `QPG-E507`.
- 열기 직후: `PRAGMA busy_timeout=<ms>`, `PRAGMA foreign_keys=ON`, `PRAGMA synchronous=NORMAL`, `PRAGMA journal_mode=WAL`(결과 확인), `PRAGMA recursive_triggers=ON`(가드 트리거가 ON/OFF 모두에서 같은 결과임을 §5.4에서 확인했지만, 명시해 두면 `doctor`의 전제가 고정된다).
- `read_only=True`면 `file:<path>?mode=ro` URI + `PRAGMA query_only=ON`. **모든 쓰기 시도는 `QPG-E508`**.
- 신원 판정(단일 규칙):

```
app_id = PRAGMA application_id, uv = PRAGMA user_version
1) uv == 0 and app_id in (0, APPLICATION_ID)   → 미초기화: init만 허용(다른 명령은 QPG-E505)
2) app_id != APPLICATION_ID                    → QPG-E503 (남의 DB)
3) uv < SCHEMA_VERSION                         → QPG-E505 (init 필요)
4) uv > SCHEMA_VERSION                         → QPG-E504 (더 새 도구)
5) 그 외                                        → 정상
```

- 예외 매핑은 `_as_store_error()` 하나를 통과한다: `locked|busy` → `QPG-E502`(유일한 재시도 대상), `readonly|unable to open|permission` → `QPG-E508`, `disk i/o error|disk full` → `QPG-E509`, `file is not a database|malformed` → `QPG-E506`, `IntegrityError` → `QPG-E500`(doctor는 `QPG-E604`로 재분류).
- `transaction` 안에서 `fn`이 예외를 내면 `ROLLBACK` 후 원 예외를 올린다. `fn` 안에서 `BEGIN`/`COMMIT`을 부르면 `QPG-E702`.

### 4.8 원장 (`ledger.py`)

```python
class QpgLedger:
    """스레드 안전하지 않다. 프로세스·스레드마다 `open()`으로 자기 연결을 연다."""

    def __init__(self, store: Store, config: Config, *,
                 clock: Clock | None = None) -> None: ...

    @classmethod
    def open(cls, path: str | Path | None = None, *, config: Config | None = None,
             clock: Clock | None = None, create: bool = False,
             read_only: bool = False) -> "QpgLedger": ...

    def close(self) -> None: ...
    def __enter__(self) -> "QpgLedger": ...
    def __exit__(self, *exc: object) -> None: ...

    # --- 측정 ---
    def record_snapshot(self, inp: SnapshotInput) -> SnapshotResult: ...
    def list_snapshots(self, *, limit: int = 20) -> tuple[Snapshot, ...]: ...
    def latest_weekly(self) -> WindowReading | None: ...
    def latest_session(self) -> WindowReading | None: ...

    # --- 수집 ---
    def ingest(self, source: str, *, path: str | Path | None = None,
               limit: int | None = None, dry_run: bool = False) -> IngestResult: ...
    def pool_usage(self, *, since: int) -> dict[str, int]: ...

    # --- 계산 ---
    def burn(self, *, days: int = 14, now: int | None = None) -> BurnSummary: ...
    def detect_anomaly(self, *, now: int | None = None,
                       record: bool = False) -> Anomaly | None: ...

    # --- 계획 ---
    def plan(self, *, horizon_days: int = 7, now: int | None = None,
             dry_run: bool = False) -> Plan: ...
    def latest_plan(self, *, max_age_sec: int | None = None,
                    now: int | None = None) -> Plan | None: ...

    # --- 판정 ---
    def check(self, *, pool: Pool, est_ppm: int | None = None,
              now: int | None = None, write: bool = True,
              allow_stale: bool = False) -> Decision: ...

    # --- 동결 ---
    def freeze(self, *, pool: Pool, reason: str, minutes: int | None = None,
               until: int | None = None, now: int | None = None,
               dry_run: bool = False, with_breaker: str | None = None) -> FreezeResult: ...
    def unfreeze(self, *, reason: str, pool: Pool | None = None,
                 hold_id: str | None = None, all_holds: bool = False,
                 now: int | None = None, dry_run: bool = False) -> UnfreezeResult: ...
    def active_holds(self, *, now: int | None = None,
                     pool: Pool | None = None) -> tuple[Hold, ...]: ...

    # --- 보고 ---
    def report(self, *, since: str = "7d", now: int | None = None,
               record: bool = False) -> Report: ...
    def doctor(self, *, now: int | None = None) -> DoctorReport: ...
```

**메서드 계약 요점**

| 메서드 | 쓰기 | 계약 |
|---|---|---|
| `record_snapshot` | 예 | `origin_sha256` 중복이면 **새 행을 만들지 않고** `deduplicated=True` + `QPG-W002` |
| `list_snapshots`/`latest_*` | 아니오 | `read()`만 |
| `ingest` | 예(이벤트) | `(source, source_key)` 중복은 skip. `dry_run`이면 아무것도 쓰지 않고 카운트만 |
| `burn` | 아니오 | 순수 계산 + 읽기. `anomalies`를 쓰지 않는다 |
| `detect_anomaly(record=True)` | 조건부 | `report --record`·`plan`만 `record=True`로 부른다. 같은 날짜(`uq_anomalies_day`)는 최초 1건만 |
| `plan` | 예(`dry_run` 제외) | 계획+배분+체인 1건. `dry_run`이면 계산만 하고 `plan_id`를 `"0"*32`로 돌려준다 |
| `check` | 조건부 | `write=False`(`--no-write`)면 판정 계산만. 기본은 `decisions`+체인 1건 |
| `freeze` | 예(`dry_run` 제외) | 홀드+효과+체인. 만들어진/기존 활성 홀드가 있으면 그 홀드를 돌려준다(중복 동결은 no-op + `QPG-W011`) |
| `unfreeze` | 예(`dry_run` 제외) | `releases` 1행/홀드. 유효 홀드가 없으면 아무것도 쓰지 않고 `QPG-W010`(exit 0) |
| `report` | 조건부 | `record=True`면 이상 1건까지 기록. 기본은 읽기만 |

### 4.9 입력 어댑터 (`ingest.py`)

```python
MAX_DEFAULT_BYTES = 64 * 1024 * 1024

def seal(path: str | Path, *, allow_symlink: bool = False,
         max_bytes: int = MAX_DEFAULT_BYTES, must_exist: bool = True) -> Path:
    """경로 봉인. 순서: expanduser → realpath(8.3 해소) → 존재/파일 확인
    → (심링크 검사, allow_symlink=False면 QPG-E311) → 크기 상한(QPG-E310)."""


def iter_budgetctl(path: Path, *, table: str, since: int,
                   max_rows: int) -> Iterator[EventInput]: ...
def iter_headless(path: Path, *, mapping: PoolMapping) -> Iterator[EventInput]: ...
def iter_prefix_audit(path: Path, *, mapping: PoolMapping) -> Iterator[EventInput]: ...
def iter_cron_guard(path: Path) -> Iterator[JobRow]: ...


@dataclass(frozen=True, slots=True)
class EventInput:
    at: int
    source: str
    source_key: str
    pool: str | None
    cost_nano: int | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    lost_tokens: int | None
    model: str | None
    job: str | None
    window_kind: str          # session5h|weekly|unknown
    raw_ref: str | None

    def origin_sha256(self) -> str: ...


class PoolMapping:
    """job/model → pool 귀속 규칙(설정 `routines` + `job_pool` + `model_pool`)."""
    def resolve(self, *, job: str | None, model: str | None,
                session: str | None = None) -> str | None: ...
```

### 4.10 체크리스트·리포트·자기 검증

```python
# checklist.py
def build(hold: Hold, bindings: Sequence[RoutineBinding], *,
          qpg_cmd: str = "quota-pool-guard",
          cron_guard_db: str | None = None,
          breaker: str | None = None,
          circuit_db: str | None = None) -> tuple[FreezeEffect, ...]: ...

def journal_lines(hold: Hold, *, run_prefix: str = "freeze") -> tuple[str, str, str]: ...

# report.py
def render_markdown(report: Report) -> str: ...
def to_dict(report: Report) -> dict[str, object]: ...

# doctor.py
def run(*, store: Store, config: Config, now: int) -> DoctorReport:
    """D01~D22. 읽기 + savepoint 프로브(즉시 ROLLBACK). 아무것도 고치지 않는다."""

# selftest.py
def run(*, keep: bool = False) -> SelftestReport:
    """S01~S12. 임시 디렉터리에서 init→snapshot→plan→check→freeze→unfreeze→report 를 실행."""
```

### 4.11 전역 불변식 (I1~I16) — `doctor`와 테스트가 확인

| # | 불변식 | 검사 |
|---|---|---|
| I1 | ppm 열은 정수·`0..1_000_000`(또는 NULL) | `SELECT COUNT(*) FROM snapshots WHERE weekly_used_ppm IS NOT NULL AND (typeof(weekly_used_ppm)<>'integer' OR weekly_used_ppm NOT BETWEEN 0 AND 1000000)` = 0 |
| I2 | micro/nano 열은 정수·비음수 | `typeof` + `>= 0` |
| I3 | `plans.weekly_remaining_ppm = 1_000_000 - weekly_used_ppm`(둘 다 있을 때) | 조회 비교 |
| I4 | `SUM(allocations.budget_ppm) == plans.weekly_remaining_ppm`(enabled가 있을 때) 이고 `SUM(비대화형 budget) <= plans.distributable_ppm` | 계획별 조회 |
| I5 | 홀드는 모두 `expires_at > created_at`이고 `<= created_at + 604800` | CHECK + `doctor` |
| I6 | 해제는 홀드당 1행 | unique index |
| I7 | 유효 홀드(`holds` − `releases`) 중 만료 안 된 것이 `check`의 hold 근거다 | 판정 조회 |
| I8 | `decisions.verdict='hold'`는 `expires_at > at` | CHECK + 트리거 |
| I9 | `verdict='fail_closed'`의 `rule`은 `fail_closed_*` | CHECK + 트리거 |
| I10 | 이벤트 `(source, source_key)` 유일 | unique index |
| I11 | 이상은 `(window_kind, day_start)` 유일 | unique index |
| I12 | 체인 `seq`가 1부터 연속, `prev_hash` 연결 | `verify_chain` + 트리거 |
| I13 | append-only 표에 UPDATE/DELETE/REPLACE 흔적 없음 | `doctor` 프로브(§10.4 D11) |
| I14 | `user_version=1`, `application_id='QPG1'`, `journal_mode='wal'` | PRAGMA |
| I15 | 필수 인덱스·트리거·뷰가 전부 존재 | `sqlite_master` 대조 |
| I16 | 어떤 표에도 금액·비율 `REAL` 없음(`typeof` 스캔) — **스키마가 먼저 막고**(열 수준 `typeof` CHECK), `doctor` D10이 백스톱으로 전체를 훑는다 | `doctor` D10 + `T-S13` |


---

## 5. 데이터베이스

### 5.1 스키마 설계 결정

| 결정 | 이유 |
|---|---|
| 표 14개(원장 8·운영 4·가드 2) | 한 표에 상태 열을 몰아넣으면 append-only가 깨진다. **사건마다 표 하나** |
| `snapshots`에 창 2개를 **열로** | 한 화면에서 읽은 두 숫자를 한 행으로 남겨야 "같은 시각의 상태"가 보존된다. 행을 나누면 두 값의 시각이 달라진다 |
| `holds` + `releases` 분리 | 홀드를 UPDATE해 `released=1`로 만들면 원장 변조와 구분이 안 된다. 해제는 **사건**이다 |
| `decisions.expires_at` 필수(홀드일 때) | 판정도 "언제까지 유효한가"를 갖는다. 다음 check가 같은 판정을 반복 계산하지 않게 하는 근거 |
| `plans`+`allocations` 불변 | 과거 계획을 다시 해석할 수 있으면 "왜 그때 그렇게 나눴나"가 사라진다 |
| `usage_events` 별도 | 쿼터 %와 무관한 **부가 증거**(비용·토큰·손실). 판정의 필수 입력이 아니다 |
| `anomalies` 별도 | 이상은 하루 1건(`window_kind`,`day_start` 유일). 같은 날 재계산해도 중복이 안 쌓인다 |
| `immutability_guard` | `INSERT OR REPLACE`가 DELETE 트리거를 우회하는 경로를 막는 **부기장**(§5.4). 표 자체도 `INSERT`·`UPDATE`·`DELETE` 3종에 막힌다 |
| 열 수준 `typeof` CHECK | SQLite의 `INTEGER` affinity는 `4242.5`를 REAL로 보관하므로 `BETWEEN` 검사만으로는 실수가 통과한다. 모든 `INTEGER` 열에 `CHECK(typeof(x) = 'integer' OR x IS NULL)`를 붙여 **쓰기 시점에** 막는다(64열, v1.1) |
| `ingest_runs` 만은 가변 | `started_at`으로 시작해 `finished_at`을 `UPDATE`한다(한 행을 한 번). 그래서 **append-only 가드 대상이 아니다** — 대신 `chain`의 `ingest` 행이 마지막 카운트의 해시를 갖는다(§12.6) |
| `chain` | 파일 수준 변조·꼬리 절단 탐지. seq는 1부터 연속 |
| `ingest_runs` | "언제 무엇을 몇 줄 읽었나" — 수집이 조용히 0건이 된 사고를 잡는다 |
| `freeze_effects` | 동결이 **무엇을 꺼야 하는지**의 정본. 명령 실행은 하지 않는다 |

### 5.2 초기화 (`init`)

```python
def init(store: Store, *, now: int, policy_version: str = POLICY_VERSION) -> InitResult:
    con = store.raw
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA recursive_triggers=ON")
    con.execute("PRAGMA busy_timeout=?", (busy_ms,))
    con.execute("BEGIN IMMEDIATE")
    try:
        for stmt in schema.CORE_STATEMENTS:      # 순서대로, 각각 1문장
            con.execute(stmt)
        con.execute("PRAGMA application_id=%d" % schema.APPLICATION_ID)
        con.execute("PRAGMA user_version=%d" % schema.SCHEMA_VERSION)
        now_ms = now * 1000
        con.execute("INSERT OR IGNORE INTO meta VALUES ('created_at', ?, ?)", (str(now), now_ms))
        con.execute("INSERT OR IGNORE INTO meta VALUES ('policy_version', ?, ?)", (policy_version, now_ms))
        con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', 'qpg-chain/1', ?)", (now_ms,))
        if seeding_pools:
            for pool, weight, reserve, priority in DEFAULT_POOLS:      # §2.3.2
                exists = con.execute("SELECT 1 FROM pools WHERE pool = ?", (pool.value,)).fetchone()
                if exists is None:
                    con.execute("INSERT INTO pools (pool, weight_ppm, reserve_ppm, priority, enabled, updated_at)"
                                " VALUES (?,?,?,?,1,?)", (pool.value, weight, reserve, priority, now))
        seq, digest = _append_chain(con, "init", "db", sha256_of(SQL_SCHEMA_SQL), now)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
```

- **`executescript`를 쓰지 않는다**: `executescript`는 시작 전에 암묵적 `COMMIT`을 하므로 원자성이 깨진다(중간 실패 시 "표 일부 + `user_version=0`"이 남는다). `CORE_STATEMENTS`(문장 튜플)를 하나씩 `execute`한다.
- `pools`는 **`INSERT OR REPLACE`를 쓰지 않는다** — 재실행 시 사용자가 바꾼 가중치를 초기값으로 되돌리면 안 된다. **행이 없을 때만** 넣는다(`SELECT 1` 후 `INSERT`, v1.1에서 코드 예시도 이렇게 고침).
- 재실행은 **멱등**이다: `created=false`를 돌려주고 체인은 늘린다(`init` 재실행도 사건이다).
- `init`은 **기존 DB의 `pools`·`meta`를 덮지 않는다**. `application_id`가 다르면 `QPG-E503`으로 거부한다(스키마를 심지 않는다).
- `--testing-clock` 플래그는 없다(`meta.testing_clock`은 테스트가 직접 쓴다 — CLI 표면을 늘리지 않는다).

**`CORE_STATEMENTS` 규약**
- `SCHEMA_SQL`은 `CORE_STATEMENTS`를 `";\n"`으로 이은 **파생값**이다(테스트가 두 값의 일치를 확인한다).
- 각 문장은 `;`로 끝나지 않는다(`execute`에 넘길 때).
- 순서: `meta → chain → snapshots → pools → plans → allocations → holds → releases → decisions → usage_events → anomalies → ingest_runs → freeze_effects → immutability_guard → 인덱스 → 뷰 → 트리거`. 트리거가 마지막인 이유: `immutability_guard` 표가 먼저 있어야 트리거 본문이 해석된다(SQLite는 트리거 생성 시 본문을 검사한다).

### 5.3 DDL 전문 (정확한 내용 — `schema.py`)

> 아래 블록은 **그대로 `sqlite3.Connection.executescript()`로 실행해 검증**했다(2026-12-14, SQLite 3.46.1 — v1.0 1회, v1.1 수정 후 재실행). v1.1 검증 항목: ① 구문 오류 0 · 두 번 적용(`IF NOT EXISTS`) 오류 0 ② `recursive_triggers=OFF`·`ON` 두 환경에서 같은 결과 ③ append-only 표 10개의 `UPDATE`/`DELETE`/`INSERT OR REPLACE` 차단 ④ **보조 유니크 키 우회 4종**(`snapshots.origin_sha256`, `usage_events.(source,source_key)`, `anomalies.(window_kind,day_start)`, `chain.hash`) 차단—둘 다 모드 ⑤ 모든 `INTEGER` 열의 REAL 삽입 거부 ⑥ 만료 없는 홀드·8일 홀드·모르는 풀 거부 ⑦ 체인 seq 구멍·prev_hash 불일치 거부 ⑧ 해제 중복 거부 ⑨ 비대화형 `reserve_ppm` 거부 ⑩ 뷰(`v_latest_weekly`·`v_snapshot_pairs`·`v_unreleased_holds`) 기대값 일치 ⑪ 정상 삽입·`INSERT OR IGNORE` 중복 거부(ABORT) 동작. 상세 결과와 공격 목록은 **부록 G**.

**객체 수**: 표 **14** · 뷰 **7** · 트리거 **58** · 명시 인덱스 **14**(+SQLite 자동 인덱스 9 = `sqlite_master` index 23). v1.0은 51트리거였고, v1.1이 7개를 더했다(보조 유니크 키 5 + 비대화형 reserve 2).

```sql
-- quota-pool-guard schema v1 (QPG1) — v1.1 (2026-12-14 적대적 감사 후)
-- 정수 단위: ppm = 1/1_000_000 (100% = 1000000), micro = USD 1/1_000_000.
-- 모든 시각은 unix epoch 초(정수). 금액·비율에 REAL을 쓰지 않는다.
-- 모든 INTEGER 열은 열 수준 CHECK(typeof(x) = 'integer' OR x IS NULL)을 갖는다:
--   SQLite의 INTEGER affinity는 4242.5를 REAL로 그대로 보관하므로(affinity는 손실 없이
--   변환될 때만 바꾼다) BETWEEN 검사만으로는 REAL이 통과한다. v1.0의 구멍이었다.

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL CHECK (length(value) <= 4096),
  updated_at INTEGER CHECK (updated_at IS NULL OR typeof(updated_at) = 'integer') NOT NULL CHECK (updated_at >= 0)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS chain (
  seq            INTEGER CHECK (seq IS NULL OR typeof(seq) = 'integer') PRIMARY KEY CHECK (seq >= 1),
  at             INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  kind           TEXT NOT NULL CHECK (kind IN
                   ('init','snapshot','plan','decision','hold','release','event','anomaly','ingest','repair')),
  entity_id      TEXT NOT NULL CHECK (length(entity_id) BETWEEN 1 AND 64),
  payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64
                                      AND payload_sha256 NOT GLOB '*[^0-9a-f]*'),
  prev_hash      TEXT NOT NULL CHECK (length(prev_hash) IN (0, 64)),
  hash           TEXT NOT NULL CHECK (length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*')
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_chain_hash ON chain(hash);

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id        TEXT PRIMARY KEY CHECK (length(snapshot_id) = 32
                                             AND snapshot_id NOT GLOB '*[^0-9a-f]*'),
  captured_at        INTEGER CHECK (captured_at IS NULL OR typeof(captured_at) = 'integer') NOT NULL CHECK (captured_at >= 0),
  weekly_used_ppm    INTEGER CHECK (weekly_used_ppm IS NULL OR typeof(weekly_used_ppm) = 'integer') CHECK (weekly_used_ppm IS NULL
                                    OR weekly_used_ppm BETWEEN 0 AND 1000000),
  session_used_ppm   INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                    OR session_used_ppm BETWEEN 0 AND 1000000),
  weekly_reset_at    INTEGER CHECK (weekly_reset_at IS NULL OR typeof(weekly_reset_at) = 'integer') CHECK (weekly_reset_at IS NULL OR weekly_reset_at > 0),
  session_reset_at   INTEGER CHECK (session_reset_at IS NULL OR typeof(session_reset_at) = 'integer') CHECK (session_reset_at IS NULL OR session_reset_at > 0),
  promo_credit_micro INTEGER CHECK (promo_credit_micro IS NULL OR typeof(promo_credit_micro) = 'integer') CHECK (promo_credit_micro IS NULL OR promo_credit_micro >= 0),
  plan_limit_micro   INTEGER CHECK (plan_limit_micro IS NULL OR typeof(plan_limit_micro) = 'integer') CHECK (plan_limit_micro IS NULL OR plan_limit_micro >= 0),
  paid_credit_micro  INTEGER CHECK (paid_credit_micro IS NULL OR typeof(paid_credit_micro) = 'integer') CHECK (paid_credit_micro IS NULL OR paid_credit_micro >= 0),
  source             TEXT NOT NULL CHECK (source IN
                       ('manual','budgetctl','headless','prefix_guard','import')),
  source_ref         TEXT CHECK (source_ref IS NULL OR length(source_ref) <= 1024),
  note               TEXT CHECK (note IS NULL OR length(note) <= 200),
  origin_sha256      TEXT NOT NULL CHECK (length(origin_sha256) = 64
                                          AND origin_sha256 NOT GLOB '*[^0-9a-f]*'),
  created_ms         INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (weekly_used_ppm IS NOT NULL OR session_used_ppm IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_snapshots_origin ON snapshots(origin_sha256);
CREATE INDEX IF NOT EXISTS idx_snapshots_time ON snapshots(captured_at DESC, snapshot_id);

CREATE TABLE IF NOT EXISTS pools (
  pool       TEXT PRIMARY KEY CHECK (pool IN
               ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  weight_ppm INTEGER CHECK (weight_ppm IS NULL OR typeof(weight_ppm) = 'integer') NOT NULL CHECK (weight_ppm BETWEEN 0 AND 1000000),
  reserve_ppm INTEGER CHECK (reserve_ppm IS NULL OR typeof(reserve_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (reserve_ppm BETWEEN 0 AND 1000000),
  priority   INTEGER CHECK (priority IS NULL OR typeof(priority) = 'integer') NOT NULL CHECK (priority BETWEEN 1 AND 4),
  enabled    INTEGER CHECK (enabled IS NULL OR typeof(enabled) = 'integer') NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  updated_at INTEGER CHECK (updated_at IS NULL OR typeof(updated_at) = 'integer') NOT NULL CHECK (updated_at >= 0)
);

CREATE TABLE IF NOT EXISTS plans (
  plan_id              TEXT PRIMARY KEY CHECK (length(plan_id) = 32
                                               AND plan_id NOT GLOB '*[^0-9a-f]*'),
  created_at           INTEGER CHECK (created_at IS NULL OR typeof(created_at) = 'integer') NOT NULL CHECK (created_at >= 0),
  snapshot_id          TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  policy_version       TEXT NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 32),
  ladder               TEXT NOT NULL CHECK (ladder IN
                         ('normal','guarded','tight','critical','unknown')),
  weekly_used_ppm      INTEGER CHECK (weekly_used_ppm IS NULL OR typeof(weekly_used_ppm) = 'integer') CHECK (weekly_used_ppm IS NULL
                                      OR weekly_used_ppm BETWEEN 0 AND 1000000),
  weekly_remaining_ppm INTEGER CHECK (weekly_remaining_ppm IS NULL OR typeof(weekly_remaining_ppm) = 'integer') CHECK (weekly_remaining_ppm IS NULL
                                      OR weekly_remaining_ppm BETWEEN 0 AND 1000000),
  session_used_ppm     INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                      OR session_used_ppm BETWEEN 0 AND 1000000),
  burn_day_ppm         INTEGER CHECK (burn_day_ppm IS NULL OR typeof(burn_day_ppm) = 'integer') NOT NULL CHECK (burn_day_ppm >= 0),
  horizon_days         INTEGER CHECK (horizon_days IS NULL OR typeof(horizon_days) = 'integer') NOT NULL CHECK (horizon_days BETWEEN 1 AND 14),
  distributable_ppm    INTEGER CHECK (distributable_ppm IS NULL OR typeof(distributable_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (distributable_ppm >= 0),
  payload_json         TEXT NOT NULL CHECK (length(payload_json) BETWEEN 2 AND 16000),
  payload_sha256       TEXT NOT NULL CHECK (length(payload_sha256) = 64
                                            AND payload_sha256 NOT GLOB '*[^0-9a-f]*'),
  created_by           TEXT NOT NULL DEFAULT 'local-user' CHECK (length(created_by) BETWEEN 1 AND 64)
);
CREATE INDEX IF NOT EXISTS idx_plans_time ON plans(created_at DESC, plan_id);

CREATE TABLE IF NOT EXISTS allocations (
  plan_id    TEXT NOT NULL REFERENCES plans(plan_id) ON DELETE RESTRICT,
  pool       TEXT NOT NULL CHECK (pool IN
                ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  budget_ppm INTEGER CHECK (budget_ppm IS NULL OR typeof(budget_ppm) = 'integer') NOT NULL CHECK (budget_ppm BETWEEN 0 AND 1000000),
  floor_ppm  INTEGER CHECK (floor_ppm IS NULL OR typeof(floor_ppm) = 'integer') NOT NULL DEFAULT 0 CHECK (floor_ppm BETWEEN 0 AND 1000000),
  cap_ppm    INTEGER CHECK (cap_ppm IS NULL OR typeof(cap_ppm) = 'integer') NOT NULL CHECK (cap_ppm BETWEEN 0 AND 1000000),
  priority   INTEGER CHECK (priority IS NULL OR typeof(priority) = 'integer') NOT NULL CHECK (priority BETWEEN 1 AND 4),
  rationale  TEXT NOT NULL CHECK (length(rationale) <= 200),
  PRIMARY KEY (plan_id, pool),
  CHECK (floor_ppm <= budget_ppm AND budget_ppm <= cap_ppm)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS holds (
  hold_id     TEXT PRIMARY KEY CHECK (length(hold_id) = 32
                                      AND hold_id NOT GLOB '*[^0-9a-f]*'),
  pool        TEXT NOT NULL CHECK (pool IN
                ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  kind        TEXT NOT NULL CHECK (kind IN ('weekly_low','session_high','anomaly','manual')),
  created_at  INTEGER CHECK (created_at IS NULL OR typeof(created_at) = 'integer') NOT NULL CHECK (created_at >= 0),
  expires_at  INTEGER CHECK (expires_at IS NULL OR typeof(expires_at) = 'integer') NOT NULL,
  reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor       TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  decision_id TEXT CHECK (decision_id IS NULL
                          OR (length(decision_id) = 32
                              AND decision_id NOT GLOB '*[^0-9a-f]*')),
  scope_json  TEXT NOT NULL DEFAULT '{}' CHECK (length(scope_json) <= 8000),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (expires_at > created_at),
  CHECK (expires_at - created_at <= 604800)
);
CREATE INDEX IF NOT EXISTS idx_holds_pool ON holds(pool, expires_at);
CREATE INDEX IF NOT EXISTS idx_holds_expiry ON holds(expires_at);

CREATE TABLE IF NOT EXISTS releases (
  release_id  TEXT PRIMARY KEY CHECK (length(release_id) = 32
                                      AND release_id NOT GLOB '*[^0-9a-f]*'),
  hold_id     TEXT NOT NULL REFERENCES holds(hold_id) ON DELETE RESTRICT,
  released_at INTEGER CHECK (released_at IS NULL OR typeof(released_at) = 'integer') NOT NULL CHECK (released_at >= 0),
  reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor       TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_releases_hold ON releases(hold_id);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id          TEXT PRIMARY KEY CHECK (length(decision_id) = 32
                                               AND decision_id NOT GLOB '*[^0-9a-f]*'),
  at                   INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  pool                 TEXT NOT NULL CHECK (pool IN
                         ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  verdict              TEXT NOT NULL CHECK (verdict IN ('allow','hold','fail_closed')),
  rule                 TEXT NOT NULL CHECK (length(rule) BETWEEN 3 AND 32),
  reasons_json         TEXT NOT NULL CHECK (length(reasons_json) BETWEEN 2 AND 8000),
  snapshot_id          TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  plan_id              TEXT REFERENCES plans(plan_id) ON DELETE RESTRICT,
  weekly_remaining_ppm INTEGER CHECK (weekly_remaining_ppm IS NULL OR typeof(weekly_remaining_ppm) = 'integer') CHECK (weekly_remaining_ppm IS NULL
                                      OR weekly_remaining_ppm BETWEEN 0 AND 1000000),
  session_used_ppm     INTEGER CHECK (session_used_ppm IS NULL OR typeof(session_used_ppm) = 'integer') CHECK (session_used_ppm IS NULL
                                      OR session_used_ppm BETWEEN 0 AND 1000000),
  pool_budget_ppm      INTEGER CHECK (pool_budget_ppm IS NULL OR typeof(pool_budget_ppm) = 'integer') CHECK (pool_budget_ppm IS NULL
                                      OR pool_budget_ppm BETWEEN 0 AND 1000000),
  pool_used_ppm        INTEGER CHECK (pool_used_ppm IS NULL OR typeof(pool_used_ppm) = 'integer') CHECK (pool_used_ppm IS NULL OR pool_used_ppm >= 0),
  headroom_ppm         INTEGER CHECK (headroom_ppm IS NULL OR typeof(headroom_ppm) = 'integer'),
  est_ppm              INTEGER CHECK (est_ppm IS NULL OR typeof(est_ppm) = 'integer') CHECK (est_ppm IS NULL OR est_ppm >= 0),
  hold_id              TEXT CHECK (hold_id IS NULL
                                  OR (length(hold_id) = 32
                                      AND hold_id NOT GLOB '*[^0-9a-f]*')),
  expires_at           INTEGER CHECK (expires_at IS NULL OR typeof(expires_at) = 'integer'),
  actor                TEXT NOT NULL DEFAULT 'local-user'
                       CHECK (length(actor) BETWEEN 1 AND 64),
  note                 TEXT CHECK (note IS NULL OR length(note) <= 200),
  created_ms           INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  CHECK (verdict <> 'hold' OR (expires_at IS NOT NULL AND expires_at > at)),
  CHECK (verdict <> 'fail_closed' OR rule GLOB 'fail_closed_*')
);
CREATE INDEX IF NOT EXISTS idx_decisions_at ON decisions(at DESC);
CREATE INDEX IF NOT EXISTS idx_decisions_pool ON decisions(pool, at DESC);

CREATE TABLE IF NOT EXISTS usage_events (
  event_id      TEXT PRIMARY KEY CHECK (length(event_id) = 32
                                        AND event_id NOT GLOB '*[^0-9a-f]*'),
  at            INTEGER CHECK (at IS NULL OR typeof(at) = 'integer') NOT NULL CHECK (at >= 0),
  source        TEXT NOT NULL CHECK (source IN
                  ('budgetctl','headless','prefix_guard','cron_guard','circuit_guard','manual')),
  source_key    TEXT NOT NULL CHECK (length(source_key) = 64
                                     AND source_key NOT GLOB '*[^0-9a-f]*'),
  pool          TEXT CHECK (pool IS NULL OR pool IN
                   ('cc-interactive','cc-headless','duet-brief','duet-routine')),
  cost_nano     INTEGER CHECK (cost_nano IS NULL OR typeof(cost_nano) = 'integer') CHECK (cost_nano IS NULL OR cost_nano >= 0),
  input_tokens  INTEGER CHECK (input_tokens IS NULL OR typeof(input_tokens) = 'integer') CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens INTEGER CHECK (output_tokens IS NULL OR typeof(output_tokens) = 'integer') CHECK (output_tokens IS NULL OR output_tokens >= 0),
  cached_tokens INTEGER CHECK (cached_tokens IS NULL OR typeof(cached_tokens) = 'integer') CHECK (cached_tokens IS NULL OR cached_tokens >= 0),
  lost_tokens   INTEGER CHECK (lost_tokens IS NULL OR typeof(lost_tokens) = 'integer') CHECK (lost_tokens IS NULL OR lost_tokens >= 0),
  model         TEXT CHECK (model IS NULL OR length(model) <= 128),
  job           TEXT CHECK (job IS NULL OR length(job) <= 128),
  window_kind   TEXT NOT NULL DEFAULT 'unknown'
                CHECK (window_kind IN ('session5h','weekly','unknown')),
  raw_ref       TEXT CHECK (raw_ref IS NULL OR length(raw_ref) <= 1024),
  created_ms    INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_events_source_key ON usage_events(source, source_key);
CREATE INDEX IF NOT EXISTS idx_events_at ON usage_events(at DESC);
CREATE INDEX IF NOT EXISTS idx_events_pool ON usage_events(pool, at DESC);

CREATE TABLE IF NOT EXISTS anomalies (
  anomaly_id   TEXT PRIMARY KEY CHECK (length(anomaly_id) = 32
                                       AND anomaly_id NOT GLOB '*[^0-9a-f]*'),
  detected_at  INTEGER CHECK (detected_at IS NULL OR typeof(detected_at) = 'integer') NOT NULL CHECK (detected_at >= 0),
  window_kind  TEXT NOT NULL CHECK (window_kind IN ('weekly','session5h')),
  day_start    INTEGER CHECK (day_start IS NULL OR typeof(day_start) = 'integer') NOT NULL CHECK (day_start >= 0),
  day_ppm      INTEGER CHECK (day_ppm IS NULL OR typeof(day_ppm) = 'integer') NOT NULL CHECK (day_ppm >= 0),
  baseline_ppm INTEGER CHECK (baseline_ppm IS NULL OR typeof(baseline_ppm) = 'integer') NOT NULL CHECK (baseline_ppm >= 0),
  ratio_ppm    INTEGER CHECK (ratio_ppm IS NULL OR typeof(ratio_ppm) = 'integer') NOT NULL CHECK (ratio_ppm >= 0),
  severity     TEXT NOT NULL CHECK (severity IN ('notice','warning','critical')),
  causes_json  TEXT NOT NULL CHECK (length(causes_json) BETWEEN 2 AND 8000),
  top_cause    TEXT NOT NULL CHECK (top_cause IN
                 ('brief_checkin','watch_audit','model_effort','long_context','retry_storm','unknown')),
  confidence   TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
  snapshot_id  TEXT REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  created_ms   INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_anomalies_day ON anomalies(window_kind, day_start);

CREATE TABLE IF NOT EXISTS ingest_runs (
  run_id      TEXT PRIMARY KEY CHECK (length(run_id) = 32
                                      AND run_id NOT GLOB '*[^0-9a-f]*'),
  started_at  INTEGER CHECK (started_at IS NULL OR typeof(started_at) = 'integer') NOT NULL CHECK (started_at >= 0),
  finished_at INTEGER CHECK (finished_at IS NULL OR typeof(finished_at) = 'integer'),
  source      TEXT NOT NULL CHECK (source IN
                ('budgetctl','headless','prefix_guard','cron_guard','circuit_guard')),
  path        TEXT NOT NULL CHECK (length(path) <= 1024),
  path_sha256 TEXT NOT NULL CHECK (length(path_sha256) = 64
                                   AND path_sha256 NOT GLOB '*[^0-9a-f]*'),
  lines_seen  INTEGER CHECK (lines_seen IS NULL OR typeof(lines_seen) = 'integer') NOT NULL DEFAULT 0 CHECK (lines_seen >= 0),
  accepted    INTEGER CHECK (accepted IS NULL OR typeof(accepted) = 'integer') NOT NULL DEFAULT 0 CHECK (accepted >= 0),
  skipped     INTEGER CHECK (skipped IS NULL OR typeof(skipped) = 'integer') NOT NULL DEFAULT 0 CHECK (skipped >= 0),
  failed      INTEGER CHECK (failed IS NULL OR typeof(failed) = 'integer') NOT NULL DEFAULT 0 CHECK (failed >= 0),
  error_code  TEXT CHECK (error_code IS NULL OR length(error_code) <= 16),
  exit_code   INTEGER CHECK (exit_code IS NULL OR typeof(exit_code) = 'integer') NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ingest_time ON ingest_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS freeze_effects (
  hold_id     TEXT NOT NULL REFERENCES holds(hold_id) ON DELETE RESTRICT,
  target_tool TEXT NOT NULL CHECK (target_tool IN
                ('cron-guard','run-journal','circuit-guard','duet','cc-headless')),
  target_id   TEXT NOT NULL CHECK (length(target_id) BETWEEN 1 AND 128),
  action      TEXT NOT NULL CHECK (action IN ('disable','pause','trip','journal')),
  command     TEXT NOT NULL CHECK (length(command) BETWEEN 1 AND 1024),
  created_ms  INTEGER CHECK (created_ms IS NULL OR typeof(created_ms) = 'integer') NOT NULL CHECK (created_ms >= 0),
  PRIMARY KEY (hold_id, target_tool, target_id, action)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS immutability_guard (
  kind        TEXT NOT NULL CHECK (kind IN
                ('snapshot','plan','allocation','hold','release','decision','event','anomaly',
                 'chain','freeze_effect')),
  guard_key   TEXT NOT NULL CHECK (length(guard_key) BETWEEN 1 AND 128),
  fingerprint TEXT CHECK (fingerprint IS NULL OR length(fingerprint) <= 128),
  recorded_ms INTEGER CHECK (recorded_ms IS NULL OR typeof(recorded_ms) = 'integer') NOT NULL CHECK (recorded_ms >= 0),
  PRIMARY KEY (kind, guard_key)
) WITHOUT ROWID;

CREATE VIEW IF NOT EXISTS v_latest_weekly AS
SELECT snapshot_id, captured_at, weekly_used_ppm, weekly_reset_at,
       (1000000 - weekly_used_ppm) AS weekly_remaining_ppm, source
FROM snapshots
WHERE weekly_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC
LIMIT 1;

CREATE VIEW IF NOT EXISTS v_latest_session AS
SELECT snapshot_id, captured_at, session_used_ppm, session_reset_at,
       (1000000 - session_used_ppm) AS session_remaining_ppm, source
FROM snapshots
WHERE session_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC
LIMIT 1;

CREATE VIEW IF NOT EXISTS v_snapshot_pairs AS
SELECT snapshot_id, captured_at, weekly_used_ppm, prev_at, prev_used,
       CASE WHEN prev_at IS NOT NULL
                 AND captured_at > prev_at
                 AND weekly_used_ppm IS NOT NULL
                 AND prev_used IS NOT NULL
                 AND weekly_used_ppm >= prev_used
            THEN weekly_used_ppm - prev_used
       END AS delta_ppm,
       CASE WHEN prev_at IS NOT NULL
                 AND captured_at > prev_at
                 AND weekly_used_ppm IS NOT NULL
                 AND prev_used IS NOT NULL
                 AND weekly_used_ppm < prev_used
            THEN 1 ELSE 0
       END AS is_reset
FROM (
  SELECT snapshot_id, captured_at, weekly_used_ppm,
         LAG(captured_at) OVER (ORDER BY captured_at, snapshot_id) AS prev_at,
         LAG(weekly_used_ppm) OVER (ORDER BY captured_at, snapshot_id) AS prev_used
  FROM snapshots
  WHERE weekly_used_ppm IS NOT NULL
);

CREATE VIEW IF NOT EXISTS v_unreleased_holds AS
SELECT h.hold_id, h.pool, h.kind, h.created_at, h.expires_at, h.reason, h.actor
FROM holds h
WHERE NOT EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id);

CREATE VIEW IF NOT EXISTS v_pool_usage AS
SELECT COALESCE(pool, 'unattributed') AS pool,
       COUNT(*) AS events,
       COALESCE(SUM(cost_nano), 0) AS cost_nano,
       COALESCE(SUM(input_tokens), 0) AS input_tokens,
       COALESCE(SUM(output_tokens), 0) AS output_tokens,
       COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
       COALESCE(SUM(lost_tokens), 0) AS lost_tokens,
       MAX(at) AS last_at
FROM usage_events
GROUP BY COALESCE(pool, 'unattributed');

CREATE VIEW IF NOT EXISTS v_chain_tip AS
SELECT seq, at, kind, entity_id, hash FROM chain ORDER BY seq DESC LIMIT 1;

CREATE VIEW IF NOT EXISTS v_decisions_daily AS
SELECT (at / 86400) AS day_index, pool, verdict, COUNT(*) AS n
FROM decisions
GROUP BY (at / 86400), pool, verdict;

-- ------------------------------------------------------------------
-- 1) append-only: UPDATE/DELETE 금지 + INSERT OR REPLACE 우회 차단
--    REPLACE는 (a) 충돌행 DELETE (b)INSERT 순서다. recursive_triggers=OFF면
--    (a)에서 DELETE 트리거가 돌지 않으므로, (b)의 BEFORE INSERT에서
--    immutability_guard 기록을 보고 같은 키의 두 번째 삽입을 ABORT한다.
--    문장 전체가 롤백되므로 REPLACE도 막힌다(ON/OFF 결과 동일).
-- ------------------------------------------------------------------

CREATE TRIGGER IF NOT EXISTS snapshots_no_update
BEFORE UPDATE ON snapshots BEGIN
  SELECT RAISE(ABORT, 'snapshots is append-only');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_delete
BEFORE DELETE ON snapshots BEGIN
  SELECT RAISE(ABORT, 'snapshots is append-only');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_replace
BEFORE INSERT ON snapshots
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'snapshot' AND g.guard_key = CAST(NEW.snapshot_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'snapshots: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_guard_record
AFTER INSERT ON snapshots
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('snapshot', CAST(NEW.snapshot_id AS TEXT), substr(NEW.origin_sha256, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS plans_no_update
BEFORE UPDATE ON plans BEGIN
  SELECT RAISE(ABORT, 'plans is append-only');
END;

CREATE TRIGGER IF NOT EXISTS plans_no_delete
BEFORE DELETE ON plans BEGIN
  SELECT RAISE(ABORT, 'plans is append-only');
END;

CREATE TRIGGER IF NOT EXISTS plans_no_replace
BEFORE INSERT ON plans
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'plan' AND g.guard_key = CAST(NEW.plan_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'plans: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS plans_guard_record
AFTER INSERT ON plans
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('plan', CAST(NEW.plan_id AS TEXT), substr(NEW.payload_sha256, 1, 128), NEW.created_at * 1000);
END;
CREATE TRIGGER IF NOT EXISTS holds_no_update
BEFORE UPDATE ON holds BEGIN
  SELECT RAISE(ABORT, 'holds is append-only');
END;

CREATE TRIGGER IF NOT EXISTS holds_no_delete
BEFORE DELETE ON holds BEGIN
  SELECT RAISE(ABORT, 'holds is append-only');
END;

CREATE TRIGGER IF NOT EXISTS holds_no_replace
BEFORE INSERT ON holds
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'hold' AND g.guard_key = CAST(NEW.hold_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'holds: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS holds_guard_record
AFTER INSERT ON holds
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('hold', CAST(NEW.hold_id AS TEXT), substr(NEW.scope_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS releases_no_update
BEFORE UPDATE ON releases BEGIN
  SELECT RAISE(ABORT, 'releases is append-only');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_delete
BEFORE DELETE ON releases BEGIN
  SELECT RAISE(ABORT, 'releases is append-only');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_replace
BEFORE INSERT ON releases
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'release' AND g.guard_key = CAST(NEW.release_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'releases: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS releases_guard_record
AFTER INSERT ON releases
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('release', CAST(NEW.release_id AS TEXT), substr(NEW.hold_id, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS decisions_no_update
BEFORE UPDATE ON decisions BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_delete
BEFORE DELETE ON decisions BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_replace
BEFORE INSERT ON decisions
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'decision' AND g.guard_key = CAST(NEW.decision_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'decisions: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS decisions_guard_record
AFTER INSERT ON decisions
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('decision', CAST(NEW.decision_id AS TEXT), substr(NEW.reasons_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS usage_events_no_update
BEFORE UPDATE ON usage_events BEGIN
  SELECT RAISE(ABORT, 'usage_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_delete
BEFORE DELETE ON usage_events BEGIN
  SELECT RAISE(ABORT, 'usage_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_replace
BEFORE INSERT ON usage_events
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'event' AND g.guard_key = CAST(NEW.event_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'usage_events: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_guard_record
AFTER INSERT ON usage_events
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('event', CAST(NEW.event_id AS TEXT), substr(NEW.source_key, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS anomalies_no_update
BEFORE UPDATE ON anomalies BEGIN
  SELECT RAISE(ABORT, 'anomalies is append-only');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_delete
BEFORE DELETE ON anomalies BEGIN
  SELECT RAISE(ABORT, 'anomalies is append-only');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_replace
BEFORE INSERT ON anomalies
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'anomaly' AND g.guard_key = CAST(NEW.anomaly_id AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'anomalies: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_guard_record
AFTER INSERT ON anomalies
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('anomaly', CAST(NEW.anomaly_id AS TEXT), substr(NEW.causes_json, 1, 128), NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS chain_no_update
BEFORE UPDATE ON chain BEGIN
  SELECT RAISE(ABORT, 'chain is append-only');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_delete
BEFORE DELETE ON chain BEGIN
  SELECT RAISE(ABORT, 'chain is append-only');
END;

CREATE TRIGGER IF NOT EXISTS chain_contiguous
BEFORE INSERT ON chain
WHEN NEW.seq <> (SELECT COALESCE(MAX(seq), 0) + 1 FROM chain)
  OR NEW.prev_hash <> (SELECT COALESCE(hash, '') FROM chain ORDER BY seq DESC LIMIT 1)
BEGIN
  SELECT RAISE(ABORT, 'chain: seq/prev_hash must be contiguous');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_replace
BEFORE INSERT ON chain
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'chain' AND g.guard_key = CAST(NEW.seq AS TEXT))
BEGIN
  SELECT RAISE(ABORT, 'chain: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS chain_guard_record
AFTER INSERT ON chain
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('chain', CAST(NEW.seq AS TEXT), substr(NEW.hash, 1, 128), NEW.at * 1000);
END;
CREATE TRIGGER IF NOT EXISTS allocations_no_update
BEFORE UPDATE ON allocations BEGIN
  SELECT RAISE(ABORT, 'allocations is append-only');
END;

CREATE TRIGGER IF NOT EXISTS allocations_no_delete
BEFORE DELETE ON allocations BEGIN
  SELECT RAISE(ABORT, 'allocations is append-only');
END;

CREATE TRIGGER IF NOT EXISTS allocations_no_replace
BEFORE INSERT ON allocations
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'allocation'
               AND g.guard_key = NEW.plan_id || char(31) || NEW.pool)
BEGIN
  SELECT RAISE(ABORT, 'allocations: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS allocations_guard_record
AFTER INSERT ON allocations
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('allocation', NEW.plan_id || char(31) || NEW.pool,
          CAST(NEW.budget_ppm AS TEXT), CAST(NEW.budget_ppm AS INTEGER));
END;
CREATE TRIGGER IF NOT EXISTS freeze_effects_no_update
BEFORE UPDATE ON freeze_effects BEGIN
  SELECT RAISE(ABORT, 'freeze_effects is append-only');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_no_delete
BEFORE DELETE ON freeze_effects BEGIN
  SELECT RAISE(ABORT, 'freeze_effects is append-only');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_no_replace
BEFORE INSERT ON freeze_effects
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'freeze_effect'
               AND g.guard_key = NEW.hold_id || char(31) || NEW.target_tool
                                 || char(31) || NEW.target_id || char(31) || NEW.action)
BEGIN
  SELECT RAISE(ABORT, 'freeze_effects: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS freeze_effects_guard_record
AFTER INSERT ON freeze_effects
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('freeze_effect',
          NEW.hold_id || char(31) || NEW.target_tool || char(31)
                      || NEW.target_id || char(31) || NEW.action,
          NEW.action, NEW.created_ms);
END;
CREATE TRIGGER IF NOT EXISTS immutability_guard_no_update
BEFORE UPDATE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END;

CREATE TRIGGER IF NOT EXISTS immutability_guard_no_delete
BEFORE DELETE ON immutability_guard BEGIN
  SELECT RAISE(ABORT, 'immutability_guard is append-only');
END;
-- ------------------------------------------------------------------
-- 2) 도메인 불변식 (영구 동결 금지·해제 순서·판정 정합)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS holds_expiry_required
BEFORE INSERT ON holds
WHEN NEW.expires_at IS NULL
  OR NEW.expires_at <= NEW.created_at
  OR (NEW.expires_at - NEW.created_at) > 604800
BEGIN
  SELECT RAISE(ABORT, 'holds: expires_at is required (1s..7d, no permanent freeze)');
END;

CREATE TRIGGER IF NOT EXISTS holds_pool_known
BEFORE INSERT ON holds
WHEN NOT EXISTS (SELECT 1 FROM pools p WHERE p.pool = NEW.pool)
BEGIN
  SELECT RAISE(ABORT, 'holds: unknown pool');
END;

CREATE TRIGGER IF NOT EXISTS releases_after_hold
BEFORE INSERT ON releases
WHEN NEW.released_at < (SELECT h.created_at FROM holds h WHERE h.hold_id = NEW.hold_id)
BEGIN
  SELECT RAISE(ABORT, 'releases: released_at precedes hold created_at');
END;

CREATE TRIGGER IF NOT EXISTS releases_no_double
BEFORE INSERT ON releases
WHEN EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = NEW.hold_id)
BEGIN
  SELECT RAISE(ABORT, 'releases: hold already released');
END;

CREATE TRIGGER IF NOT EXISTS decisions_hold_expiry
BEFORE INSERT ON decisions
WHEN NEW.verdict = 'hold'
 AND (NEW.expires_at IS NULL OR NEW.expires_at <= NEW.at)
BEGIN
  SELECT RAISE(ABORT, 'decisions: hold verdict requires expires_at > at');
END;

CREATE TRIGGER IF NOT EXISTS decisions_rule_prefix
BEFORE INSERT ON decisions
WHEN NEW.verdict = 'fail_closed' AND NEW.rule NOT GLOB 'fail_closed_*'
BEGIN
  SELECT RAISE(ABORT, 'decisions: fail_closed rule must use fail_closed_* prefix');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_severity_ladder
BEFORE INSERT ON anomalies
WHEN NEW.severity = 'critical' AND NEW.ratio_ppm < 3000000
BEGIN
  SELECT RAISE(ABORT, 'anomalies: critical requires ratio >= 3.0');
END;

CREATE TRIGGER IF NOT EXISTS snapshots_no_future
BEFORE INSERT ON snapshots
WHEN NEW.captured_at > (NEW.created_ms / 1000) + 86400
BEGIN
  SELECT RAISE(ABORT, 'snapshots: captured_at is more than 1 day in the future');
END;

-- ------------------------------------------------------------------
-- 3) 보조 유니크 키의 REPLACE 우회 차단 (recursive_triggers=OFF에서
--    충돌행 DELETE가 DELETE 트리거를 발동하지 않는 구멍을 BEFORE INSERT에서 막는다)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS snapshots_no_origin_duplicate
BEFORE INSERT ON snapshots
WHEN EXISTS (SELECT 1 FROM snapshots s WHERE s.origin_sha256 = NEW.origin_sha256)
BEGIN
  SELECT RAISE(ABORT, 'snapshots: origin_sha256 exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS usage_events_no_source_key_duplicate
BEFORE INSERT ON usage_events
WHEN EXISTS (SELECT 1 FROM usage_events u
             WHERE u.source = NEW.source AND u.source_key = NEW.source_key)
BEGIN
  SELECT RAISE(ABORT, 'usage_events: (source, source_key) exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS anomalies_no_day_duplicate
BEFORE INSERT ON anomalies
WHEN EXISTS (SELECT 1 FROM anomalies a
             WHERE a.window_kind = NEW.window_kind AND a.day_start = NEW.day_start)
BEGIN
  SELECT RAISE(ABORT, 'anomalies: (window_kind, day_start) exists (append-only)');
END;

CREATE TRIGGER IF NOT EXISTS chain_no_hash_duplicate
BEFORE INSERT ON chain
WHEN EXISTS (SELECT 1 FROM chain c WHERE c.hash = NEW.hash)
BEGIN
  SELECT RAISE(ABORT, 'chain: hash exists');
END;

CREATE TRIGGER IF NOT EXISTS immutability_guard_no_replace
BEFORE INSERT ON immutability_guard
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = NEW.kind AND g.guard_key = NEW.guard_key)
BEGIN
  SELECT RAISE(ABORT, 'immutability_guard: row exists');
END;

-- ------------------------------------------------------------------
-- 4) 풀 설정 불변식: reserve_ppm은 cc-interactive 전용(아니면 allocate가 QPG-E702)
-- ------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS pools_reserve_only_interactive_insert
BEFORE INSERT ON pools
WHEN NEW.pool <> 'cc-interactive' AND NEW.reserve_ppm <> 0
BEGIN
  SELECT RAISE(ABORT, 'pools: reserve_ppm is only for cc-interactive');
END;

CREATE TRIGGER IF NOT EXISTS pools_reserve_only_interactive_update
BEFORE UPDATE ON pools
WHEN NEW.pool <> 'cc-interactive' AND NEW.reserve_ppm <> 0
BEGIN
  SELECT RAISE(ABORT, 'pools: reserve_ppm is only for cc-interactive');
END;
```

### 5.4 무결성: append-only 트리거와 `INSERT OR REPLACE` 우회 차단 (정확한 원리)

`REPLACE`는 ① 충돌 행을 `DELETE`하고 ② 새 행을 `INSERT`한다. `PRAGMA recursive_triggers=OFF`(기본)이면 ①의 `DELETE`가 **DELETE 트리거를 발동하지 않는다**. 그래서 "DELETE 트리거만 있으면 REPLACE로 append-only를 우회할 수 있다"는 구멍이 생긴다.

우회 차단은 **INSERT 쪽에서** 한다:

1. 모든 가드 표에 `AFTER INSERT` 트리거가 `immutability_guard(kind, guard_key)`에 첫 삽입을 기록한다.
2. 모든 가드 표에 `BEFORE INSERT` 트리거가 그 기록이 이미 있으면 `RAISE(ABORT)`한다.
3. REPLACE가 ①로 행을 지운 뒤 ②에서 같은 키를 삽입하려 하면 2가 `ABORT`를 내고, **문장 전체가 롤백**되어 ①의 삭제도 취소된다.

**v1.0의 구멍(적대적 감사에서 실측)**: 위 3단계는 **가드 키(기본 키) 충돌**만 막는다. `REPLACE`는 **모든 유니크 제약**을 해소하므로, **보조 유니크 인덱스가 충돌하는 삽입**은 `recursive_triggers=OFF`에서 원본 행을 지우고 새 행(다른 기본 키)을 넣는다 — 가드 기록은 새 키가 없으므로 통과한다. 실측한 네 경로:

| 공격 | v1.0 결과(OFF) | v1.1 결과(OFF/ON) |
|---|---|---|
| `INSERT OR REPLACE INTO snapshots` … 같은 `origin_sha256`, **다른 `snapshot_id`** | **통과** — 원본 스냅샷 행이 사라지고 다른 값의 행이 남았다 | 차단 (`snapshots_no_origin_duplicate`) |
| `INSERT OR REPLACE INTO usage_events` … 같은 `(source, source_key)`, 다른 `event_id` | **통과** — 이벤트 비용·시각을 통째로 바꿀 수 있었다 | 차단 (`usage_events_no_source_key_duplicate`) |
| `INSERT OR REPLACE INTO anomalies` … 같은 `(window_kind, day_start)`, 다른 `anomaly_id` | **통과** — 그 날의 이상 기록 교체 | 차단 (`anomalies_no_day_duplicate`) |
| `INSERT OR REPLACE INTO chain` … 기존 `hash` 재사용 | 가드 키가 `seq`라 이론상 가능 | 차단 (`chain_no_hash_duplicate`) |

v1.1의 차단 원리: 충돌행을 지우는 시점보다 **`BEFORE INSERT`가 먼저** 실행된다(SQLite의 REPLACE 순서). 그래서 "같은 유니크 키의 행이 이미 있는가"를 **표 자신에 대해** 물으면 충돌 해소 전에 `ABORT` 할 수 있다(`releases_no_double` 이 원래 쓰던 방식과 같다).

검증 결과(2026-12-14, SQLite 3.46.1, v1.1 DDL을 문서에서 그대로 추출해 실행):
- `recursive_triggers` 0/1 양쪽: `UPDATE`·`DELETE`·기본 키 `REPLACE`·**보조 키 `REPLACE` 4종** 모두 차단, 차단 후 원본 행 보존 — 양 모드 동일
- 모든 `INTEGER` 열에 `4242.5`·`100.7`·`7.5` 같은 REAL 삽입/`UPDATE` 거부(64열 정적 검사 포함)
- 만료 없는 홀드·8일 홀드·모르는 풀·비대화형 `reserve_ppm`: 거부
- 체인 seq 구멍(1 다음 5)·`prev_hash` 불일치: 거부
- `INSERT OR IGNORE` 중복(이벤트/스냅샷): `ABORT` (IGNORE가 삼키지 않는다 — `T-G20`)
- 정상 삽입(새 스냅샷·이벤트·체인·홀드·해제)·DDL 2회 적용: 통과

**가드 표와 kind**

| 표 | kind | guard_key |
|---|---|---|
| `snapshots` | `snapshot` | `snapshot_id` |
| `plans` | `plan` | `plan_id` |
| `allocations` | `allocation` | `plan_id‖US‖pool` |
| `holds` | `hold` | `hold_id` |
| `releases` | `release` | `release_id` |
| `decisions` | `decision` | `decision_id` |
| `usage_events` | `event` | `event_id` |
| `anomalies` | `anomaly` | `anomaly_id` |
| `chain` | `chain` | `seq` |
| `freeze_effects` | `freeze_effect` | `hold_id‖US‖tool‖US‖target→action` |
| `immutability_guard` | — | (한 행당 INSERT 1회 = 가드 기록 자체. UPDATE·DELETE·같은 `(kind, guard_key)` 재삽입은 금지) |

**보조 유니크 키(가드 레코드가 아니라 표 자신을 보는 `BEFORE INSERT` 트리거)**

| 표 | 유니크 키 | 트리거 |
|---|---|---|
| `snapshots` | `origin_sha256` | `snapshots_no_origin_duplicate` |
| `usage_events` | `(source, source_key)` | `usage_events_no_source_key_duplicate` |
| `anomalies` | `(window_kind, day_start)` | `anomalies_no_day_duplicate` |
| `chain` | `hash` | `chain_no_hash_duplicate` |
| `immutability_guard` | `(kind, guard_key)` | `immutability_guard_no_replace` |

`US`는 `char(31)`(unit separator)이다. 이름 검증에서 제어문자를 금지하므로 충돌이 없다.

**중요한 함정(구현자 필독)**: 가드 트리거가 있으므로 **`INSERT OR IGNORE`·`ON CONFLICT DO NOTHING`을 중복 회피에 쓸 수 없다**. `BEFORE INSERT`는 유니크 충돌 판정 **전에** 실행되므로, 같은 키가 이미 있으면 `IGNORE`가 아니라 `ABORT`가 난다. 그래서 중복 회피는 **같은 트랜잭션 안에서 존재 확인 후 삽입**으로 한다:

```python
# 올바른 방법 (BEGIN IMMEDIATE 안)
exists = con.execute("SELECT 1 FROM usage_events WHERE source=? AND source_key=?",
                     (source, key)).fetchone()
if exists is None:
    con.execute(INSERT_EVENT, (...))
else:
    duplicate_count += 1
```

같은 이유로 `snapshots`(origin 해시)와 `anomalies`(하루 1건)도 존재 확인 후 삽입한다. 이 규칙을 어기면 중복 입력이 **오류로 터진다**(테스트 `T-G20`, `T-I12`).

### 5.5 상태·수명

#### 5.5.1 홀드 수명

| 사건 | 결과 |
|---|---|
| `freeze` | `holds` 1행(`kind='manual'`) + `freeze_effects` N행 + 체인 |
| `check`가 정책 위반 판정 | `decisions` 1행(`verdict='hold'`, `expires_at=now+policy_hold_minutes`) — **행을 만들지 않고 판정만** 한다(정책 홀드는 `holds`에 넣지 않는다) |
| `freeze` 재호출(같은 풀에 유효 홀드 존재) | 새 행을 만들지 않고 기존 홀드를 돌려준다(`QPG-W011`) |
| 만료 도달 | 아무 동작 없음. `active_holds`가 제외하고 `report`에 "만료됨(해제 기록 없음)" 표시 + `QPG-W010` |
| `unfreeze` | `releases` 1행. 이미 해제됨이면 `QPG-W012`(no-op, exit 0) |

> **정책 홀드(`holds`)를 만들지 않는 이유**: `check`는 초당 수십 번 불릴 수 있고, 그때마다 행을 만들면 원장이 판정 로그로 가득 찬다. 정책 판정은 `decisions`(역시 append-only)에 남기고, **명시적 동결만** `holds`에 넣는다. `active_holds`는 `holds`만 본다.
>
> **정책 홀드가 자동으로 만들어지지 않는데 어떻게 "꺼지나"**: `qpg`는 게이트웨이가 아니므로 스스로 아무것도 끄지 않는다. 실제로 멈추는 방법은 ① 호출자가 `check --pool`의 exit 3을 보고 멈추거나 ② 사람이 `freeze --pool duet-routine`을 실행해 체크리스트대로 끄는 것이다. `check`의 hold는 **"지금 이 풀은 꺼야 한다"는 판정**이고, `freeze`는 **"꺼라"는 지시와 명령 줄**이다.

#### 5.5.2 계획 수명

| 사건 | 결과 |
|---|---|
| `plan` | `plans` 1행 + `allocations` 4행 + 체인. 이전 계획은 그대로 남는다(최신 = `MAX(created_at)`) |
| `check`가 계획을 찾음 | `latest_plan(max_age_sec=policy.plan_max_age_sec)`(기본 6시간). 없거나 낡으면 `check`가 **내부에서** `plan`을 한 번 만들어 쓴다(쓰기 트랜잭션) |
| `check --no-write` | 계획이 없어도 만들지 않는다. `fail_closed_no_plan`으로 끝난다 |
| 스냅샷이 계획보다 새로움 | 경고 없음(정상 동작) + `check`가 새 계획을 만든다(최신 스냅샷 기준). `QPG-W019`는 `cron-guard` job 전용이다 |

#### 5.5.3 스냅샷 수명

- 입력 → `origin_sha256` 계산 → 같은 해시가 있으면 `deduplicated=True`(새 행 없음).
- 이전 스냅샷보다 `captured_at`이 이르면 **받되** `QPG-W001`(순서 뒤바뀜). `burn`은 `captured_at` 기준으로 정렬하므로 계산은 맞다.
- 사용량이 줄면(리셋) `burn`이 `is_reset`으로 세고 델타를 버린다(`QPG-W008`).
- `captured_at`이 `created_ms/1000 + 86400`보다 미래면 트리거가 거부(`snapshots_no_future`). `--at`로 과거 재입력은 허용.

#### 5.5.4 이벤트 수명

- `(source, source_key)` 중복은 skip(`QPG-W013`).
- `dry_run`이면 어떤 표에도 쓰지 않고 카운트만 낸다.
- 하나라도 파싱 실패가 `max_skip_ratio_ppm`을 넘으면 **아무것도 커밋하지 않고** `QPG-E321`(전부 아니면 전무).

### 5.6 정확한 SQL (상수 이름 고정)

```python
INSERT_SNAPSHOT = """
INSERT INTO snapshots (snapshot_id, captured_at, weekly_used_ppm, session_used_ppm,
                       weekly_reset_at, session_reset_at, promo_credit_micro,
                       plan_limit_micro, paid_credit_micro, source, source_ref, note,
                       origin_sha256, created_ms)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

FIND_SNAPSHOT_ORIGIN = "SELECT snapshot_id FROM snapshots WHERE origin_sha256 = ?"

SELECT_LATEST_WEEKLY = """
SELECT snapshot_id, captured_at, weekly_used_ppm, weekly_reset_at, source
FROM snapshots WHERE weekly_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1
"""

SELECT_LATEST_SESSION = """
SELECT snapshot_id, captured_at, session_used_ppm, session_reset_at, source
FROM snapshots WHERE session_used_ppm IS NOT NULL
ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1
"""

SELECT_SNAPSHOT_PAIRS = """
SELECT snapshot_id, captured_at, weekly_used_ppm, prev_at, prev_used, delta_ppm, is_reset
FROM v_snapshot_pairs ORDER BY captured_at, snapshot_id
"""

INSERT_PLAN = """
INSERT INTO plans (plan_id, created_at, snapshot_id, policy_version, ladder,
                   weekly_used_ppm, weekly_remaining_ppm, session_used_ppm, burn_day_ppm,
                   horizon_days, distributable_ppm, payload_json, payload_sha256, created_by)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

INSERT_ALLOCATION = """
INSERT INTO allocations (plan_id, pool, budget_ppm, floor_ppm, cap_ppm, priority, rationale)
VALUES (?,?,?,?,?,?,?)
"""

SELECT_LATEST_PLAN = """
SELECT plan_id, created_at, snapshot_id, policy_version, ladder, weekly_used_ppm,
       weekly_remaining_ppm, session_used_ppm, burn_day_ppm, horizon_days,
       distributable_ppm, created_by
FROM plans ORDER BY created_at DESC, plan_id DESC LIMIT 1
"""

SELECT_ALLOCATIONS = """
SELECT pool, budget_ppm, floor_ppm, cap_ppm, priority, rationale
FROM allocations WHERE plan_id = ? ORDER BY priority
"""

INSERT_DECISION = """
INSERT INTO decisions (decision_id, at, pool, verdict, rule, reasons_json, snapshot_id,
                       plan_id, weekly_remaining_ppm, session_used_ppm, pool_budget_ppm,
                       pool_used_ppm, headroom_ppm, est_ppm, hold_id, expires_at, actor,
                       note, created_ms)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

-- 이름은 ACTIVE지만 SQL은 **미해제(unreleased)** 홀드를 돌려준다. 만료 필터(expires_at > now)는
-- 호출자(ledger.active_holds)가 파라미터로 건다 — 뷰·SQL에 `now`를 넣으면 테스트가 시계에 묶인다.
SELECT_ACTIVE_HOLDS = """
SELECT hold_id, pool, kind, created_at, expires_at, reason, actor, decision_id, scope_json
FROM holds h
WHERE NOT EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id)
ORDER BY created_at DESC
"""

INSERT_HOLD = """
INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason, actor,
                   decision_id, scope_json, created_ms)
VALUES (?,?,?,?,?,?,?,?,?,?)
"""

INSERT_RELEASE = """
INSERT INTO releases (release_id, hold_id, released_at, reason, actor, created_ms)
VALUES (?,?,?,?,?,?)
"""

INSERT_FREEZE_EFFECT = """
INSERT INTO freeze_effects (hold_id, target_tool, target_id, action, command, created_ms)
VALUES (?,?,?,?,?,?)
"""

INSERT_EVENT = """
INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano, input_tokens,
                          output_tokens, cached_tokens, lost_tokens, model, job, window_kind,
                          raw_ref, created_ms)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

FIND_EVENT = "SELECT event_id FROM usage_events WHERE source = ? AND source_key = ?"

SUM_POOL_COST = """
SELECT COALESCE(pool, 'unattributed') AS pool,
       COUNT(*) AS events,
       COALESCE(SUM(cost_nano), 0) AS cost_nano,
       COALESCE(SUM(input_tokens), 0) AS in_tokens,
       COALESCE(SUM(output_tokens), 0) AS out_tokens,
       COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
       COALESCE(SUM(lost_tokens), 0) AS lost_tokens
FROM usage_events WHERE at >= ? AND at <= ?
GROUP BY COALESCE(pool, 'unattributed')
"""

SELECT_EVENTS_RANGE = """
SELECT at, source, pool, cost_nano, input_tokens, output_tokens, cached_tokens,
       lost_tokens, model, job
FROM usage_events WHERE at >= ? AND at <= ? ORDER BY at
"""

INSERT_ANOMALY = """
INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm, baseline_ppm,
                       ratio_ppm, severity, causes_json, top_cause, confidence, snapshot_id,
                       created_ms)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

FIND_ANOMALY_DAY = "SELECT anomaly_id FROM anomalies WHERE window_kind = ? AND day_start = ?"

INSERT_INGEST_RUN = """
INSERT INTO ingest_runs (run_id, started_at, finished_at, source, path, path_sha256,
                         lines_seen, accepted, skipped, failed, error_code, exit_code)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
"""

UPDATE_INGEST_RUN = """
UPDATE ingest_runs SET finished_at=?, lines_seen=?, accepted=?, skipped=?, failed=?,
                       error_code=?, exit_code=? WHERE run_id=?
"""

COUNT_DECISIONS_TODAY = """
SELECT verdict, COUNT(*) FROM decisions WHERE at >= ? AND at <= ? AND pool = ?
GROUP BY verdict
"""
```

- 스코프·표 이름은 **화이트리스트에서만** 고른다(사용자 값을 SQL 문자열에 붙이지 않는다).
- `usage_events.at`은 초 정수. `budgetctl`의 `REAL`은 리더에서 `int(round(x))` 후 들어온다.
- `SUM`이 64비트를 넘으면 `OperationalError: integer overflow` → `IntegrityError(QPG-E603)`로 바꾼다(`TOTAL()`은 REAL을 내므로 쓰지 않는다).


---

## 6. 판정 로직과 수식 (정확한 규칙)

> 이 장의 함수(`policy.*`·`burn.*`)는 **순수 함수**다. DB·파일·시계를 모르므로 표의 입력/기대를 그대로 테스트로 옮길 수 있다.

### 6.1 두 축: 주간 잔여와 5시간 세션

| 축 | 값의 출처 | 판정에서의 역할 |
|---|---|---|
| **주간(weekly)** | `snapshot --weekly` (사람) | **사다리**(4단계)와 **배분**의 기준. 듀엣 브리프·체크인이 먹는 축 |
| **세션(session5h)** | `snapshot --session` (사람) | **세션 레벨**(3단계). 지금 이 순간의 급한 제동 |

- 두 축이 모두 있으면 **각각 판정하고 더 제한적인 쪽이 이긴다**(hold > throttle > allow).
- 세션 값이 **없으면** 세션 축을 조용히 생략한다(`UNKNOWN`, **`W004` 없음** — 5시간 창은 하루에도 여러 번 리셋되어 손입력이 어렵다, 부록 E Q1). 세션 값이 **있는데 오래되었으면**(`session_max_age_sec` 초과) `UNKNOWN` + `QPG-W004` 1회. 세션 사용량이 **줄면** 새 5시간 창으로 보고 `QPG-W009`. (v1.1 정정: v1.0 문장은 "없거나"까지 W004로 읽혀 §6.8 E23·T-K16과 모순이었다.)
- 주간 값이 없으면 판정 자체가 불가다(`fail_closed_no_snapshot`). **주간은 필수, 세션은 선택**이다.

### 6.2 사다리 (`policy.ladder_for`)

```
rem = weekly_remaining_ppm
rem >= thresholds.guarded_remaining_ppm (기본 300000 = 30%)      → normal
thresholds.tight_remaining_ppm <= rem < guarded                   → guarded   (기본 15% ~ 30%)
thresholds.critical_remaining_ppm <= rem < tight                  → tight     (기본 5% ~ 15%)
rem < thresholds.critical_remaining_ppm                           → critical  (5% 미만)
weekly 없음                                                        → unknown
```

경계는 **아래 단계가 이긴다**(`rem == 300000`이면 `normal`, `rem == 299999`이면 `guarded`). 테스트가 경계값 4개(`300000/299999/150000/50000`)를 고정한다.

### 6.3 배분 (`policy.allocate`)

**입력**: `R = weekly_remaining_ppm`(0..1,000,000), `ladder`, `pools`(4행), `horizon_days`.

**출력**: `(distributable_ppm, allocations)` — `allocations`의 `budget_ppm` 합은 **항상 정확히 `R`**이다(불변식 I4).

```
1) enabled = [p for p in pools if p.enabled]
   if not enabled: return (0, zeros)
2) total_w = sum(weight_ppm of enabled)
   share_i = (R * weight_i + total_w//2) // total_w          # 잔여 전체를 가중치로 나눈 몫
3) factor_i = LADDER_FACTOR[ladder][pool_i]                   # 아래 표
   capped_i = mul_ppm(share_i, factor_i)
4) trim: while sum(capped) > R:                               # 반올림 초과분 정리
        k = enabled 중 priority가 가장 큰 풀 (0 < capped_k)
        capped_k -= min(capped_k, sum(capped) - R)
5) unclaimed = R - sum(capped)
   cc-interactive(있으면) capped += unclaimed                  # 남는 몫은 최후 보호 풀로
6) floor_i    = min(reserve_i, R)
   budget_i   = capped_i                                      # 5)까지 반영된 값
   if budget_i < floor_i: raise InternalError(code="QPG-E702")   # `assert` 금지(§2.1)
7) cap_i = R (cc-interactive) | share_i (그 외)
8) interactive_floor = min(reserve of cc-interactive, R) if enabled else 0
   distributable_ppm = R - interactive_floor                  # 비대화형 풀이 나눠 갖는 몫
9) rationale_i = "<ladder>: share <share>×<factor> + unclaimed <n>"
```

- **`distributable_ppm`의 정의**: `R`에서 대화형 바닥을 뺀 값. `plans.distributable_ppm`에 저장하고, 불변식은 `sum(비대화형 budget) <= distributable_ppm`과 `sum(모든 budget) == R` 두 개다.
- **`floor`는 뺄셈이 아니라 보장**이다. 대화형 몫이 바닥보다 작아지면(예: `R`가 아주 작을 때) 다른 풀 몫이 0이 되어 남는 몫이 전부 대화형으로 가므로, 결과적으로 `budget >= floor`가 성립한다. 성립하지 않으면 배분 수식 버그이므로 `QPG-E702`로 즉시 실패한다(조용히 넘어가지 않는다).
- **`reserve_ppm`은 `cc-interactive` 전용이다(v1.1 제약)**: 위 수식은 비대화형 풀이 자기 share보다 큰 바닥을 갖는 경우를 **보장하지 못한다**(예: `cc-headless`에 reserve 200000, R=250000 → `QPG-E702` 내부 오류). 그래서 ① 설정 로드가 `QPG-E215`로 거부하고 ② `pools` 트리거 2종이 DB 레벨에서도 막는다. 비대화형 풀의 `floor_ppm`은 항상 0이다.
- **`cap`의 의미**: 사다리 조정 **전** 가중치 몫(대화형은 잔여 전체). `budget <= cap`이 항상 성립한다.

**`LADDER_FACTOR` (ppm 배수)** — 사다리 × 풀

| ladder | cc-interactive | cc-headless | duet-brief | duet-routine |
|---|---:|---:|---:|---:|
| `normal` | 1_000_000 | 1_000_000 | 1_000_000 | 1_000_000 |
| `guarded` | 1_000_000 | 1_000_000 | **500_000** | **0** |
| `tight` | 1_000_000 | 1_000_000 | **0** | **0** |
| `critical` | 1_000_000 | **0** | **0** | **0** |

- `critical`에서도 대화형은 100%다(최후 보호). 다른 풀 몫이 0이므로 **leftover가 전부 대화형으로** 간다.
- **이상 급증(severity=critical)이 활성**이면 `duet-brief` factor에 0을 한 번 더 곱한다(브리프·체크인이 원인일 때 배분에서 먼저 뺀다). `rationale`에 `anomaly`를 적는다.

**배분 확정 예 (공식으로 검산한 테스트 기대값)**

| 상황 | R | cc-interactive | cc-headless | duet-brief | duet-routine | 합 |
|---|---:|---:|---:|---:|---:|---:|
| normal | 1_000_000 | 400_000 | 300_000 | 200_000 | 100_000 | 1_000_000 |
| guarded | 250_000 | **150_000** | 75_000 | 25_000 | 0 | 250_000 |
| tight | 120_000 | **84_000** | 36_000 | 0 | 0 | 120_000 |
| critical | 40_000 | **40_000** | 0 | 0 | 0 | 40_000 |
| normal(경계) | 300_000 | 120_000 | 90_000 | 60_000 | 30_000 | 300_000 |
| guarded(경계−1) | 299_999 | 179_999 | 90_000 | 30_000 | 0 | 299_999 |
| normal, duet-brief 비활성 | 500_000 | 250_000 | 187_500 | 0 | 62_500 | 500_000 |

검산(각 행):

- **guarded R=250000**: shares `100000/75000/50000/25000`(가중치 40/30/20/10%, 합 250000) → factor `1/1/0.5/0` → capped `100000/75000/25000/0` = 200000 → unclaimed 50000 → 대화형 150000. 합 250000 ✓. `distributable = 250000-50000 = 200000`, 비대화형 합 100000 ≤ 200000 ✓.
- **tight R=120000**: shares `48000/36000/24000/12000` → factor `1/1/0/0` → capped `48000/36000/0/0` = 84000 → unclaimed 36000 → 대화형 84000. 합 120000 ✓.
- **critical R=40000**: shares `16000/12000/8000/4000` → factor `1/0/0/0` → capped 16000 → unclaimed 24000 → 대화형 40000 = R. 합 40000 ✓.
- **normal R=300000(경계)**: 사다리는 `normal`(rem ≥ 300000) → 모든 factor 1 → 배분 = 가중치 그대로. 합 300000 ✓.
- **guarded R=299999(경계−1)**: shares `120000/90000/60000/30000`(합 300000 > R, 반올림 초과) → factor `1/1/0.5/0` → capped `120000/90000/30000/0` = 240000(≤ R이므로 trim 없음) → unclaimed 59999 → 대화형 179999. **합 299999** ✓. trim은 **모든 factor가 1인 normal**에서 반올림 합이 R을 넘을 때 필요하다(예: normal R=299999 → capped 합 300000 → priority 최대인 `duet-routine`에서 1을 깎아 29999).
- **normal, duet-brief 비활성 R=500000**: `total_w = 800000` → shares `250000/187500`/`—`/`62500` → factor 1 → 합 500000, unclaimed 0. 합 500000 ✓.

**불변식**
- `sum(budget) == R` (R>0이고 enabled가 하나 이상일 때)
- `factor == 0`인 풀은 `budget == floor == 0`
- `floor <= budget <= cap`
- `R == 0`이면 모든 budget 0

### 6.4 세션 레벨과 풀 행동표 (`policy.pool_action`)

```
session_used_ppm >= 950_000 (session_critical) → critical
session_used_ppm >= 800_000 (session_high)     → high
그 외                                           → ok
값 없음                                          → unknown (경고 없음)
값이 오래됨(session_max_age_sec 초과)             → unknown + QPG-W004
```

**행동표 (64셀 — `(ladder, session) 16행 × 4풀)`**

셀 값은 `action / rule`이다. `allow_ok`은 "평소대로"(경고 없음), `R10`은 **최후 보호가 실제로 작동한 칸**(다른 풀이 hold되는 상황에서 대화형만 열어 둠) → 경고 `QPG-W020`.

| ladder | session | cc-interactive | cc-headless | duet-brief | duet-routine |
|---|---|---|---|---|---|
| normal | ok | allow / `allow_ok` | allow / `allow_ok` | allow / `allow_ok` | allow / `allow_ok` |
| normal | unknown | allow / `allow_ok` | allow / `allow_ok` | allow / `allow_ok` | allow / `allow_ok` |
| normal | high | allow / `R10` | hold / `R04` | hold / `R04` | hold / `R04` |
| normal | critical | allow / `R10` | hold / `R05` | hold / `R05` | hold / `R05` |
| guarded | ok | allow / `R10` | allow / `allow_ok` | throttle / — | hold / `R01` |
| guarded | unknown | allow / `R10` | allow / `allow_ok` | throttle / — | hold / `R01` |
| guarded | high | allow / `R10` | hold / `R04` | hold / `R04` | hold / `R04` |
| guarded | critical | allow / `R10` | hold / `R05` | hold / `R05` | hold / `R05` |
| tight | ok | allow / `R10` | allow / `allow_ok` | hold / `R02` | hold / `R01` |
| tight | unknown | allow / `R10` | allow / `allow_ok` | hold / `R02` | hold / `R01` |
| tight | high | allow / `R10` | hold / `R04` | hold / `R04` | hold / `R04` |
| tight | critical | allow / `R10` | hold / `R05` | hold / `R05` | hold / `R05` |
| critical | ok | allow / `R10` | hold / `R03` | hold / `R02` | hold / `R01` |
| critical | unknown | allow / `R10` | hold / `R03` | hold / `R02` | hold / `R01` |
| critical | high | allow / `R10` | hold / `R04` | hold / `R04` | hold / `R04` |
| critical | critical | allow / `R10` | hold / `R05` | hold / `R05` | hold / `R05` |

- **`R10`의 정의(v1.1 정정)**: `pool == cc-interactive` 이고 **같은 칸에서 비대화형 풀 하나 이상이 `hold`** 일 때만 `R10`+`W020` 이다. 아무도 hold되지 않는 칸(`normal`+`ok`/`unknown`)은 `allow_ok` 다. v1.0은 표와 본문이 서로 달랐고(표는 맨 `allow`, 본문은 "모든 칸이 R10"), 이 규칙이 둘을 하나로 만든다.
- **규칙 우선순위**(한 칸에 둘이 걸릴 때, 예: `critical`+`high`의 headless는 R03과 R04가 겹친다): `R07`(명시 동결) > `R05`(세션 위기) > `R04`(세션 높음) > `R03`(주간 위기) > `R02`(브리프 홀드) > `R01`(루틴 홀드) > `R06`(풀 여유) > `R09`(이상) > `R08`(비활성). `R07`은 `decide`의 5단계라 표보다 먼저다. 표는 이미 우선순위를 적용한 **정본**이다(구현자는 표를 그대로 옮긴다).
- `anomaly_critical=True` 이면 위 표의 `duet-routine`·`duet-brief` 칸을 `hold / R09` 로 덮는다(이미 hold인 칸은 R09로 바뀌지 않는다 — 우선순위가 더 높은 R01/R02/R04/R05가 이긴다. **allow/throttle 칸만** R09 hold로 바뀐다).
- `throttle`은 **budget에 곱하는 계수** 0.5 이고, 이는 `allocate`가 이미 사다리 factor로 맞춘 `budget_ppm` **위에** 한 번 더 곱해진다. 즉 `guarded`+`ok`의 `duet-brief` 유효 예산은 `share × 0.5(사다리) × 0.5(throttle) = share × 0.25` 이다(v1.1 명시 — v1.0은 "×0.5"만 적어 이중 적용이 드러나지 않았다). 둘은 다른 것을 줄인다: 사다리 factor는 **주간 배분**, throttle은 **호출 1건의 허용치**다.
- `cc-interactive`는 표의 모든 칸에서 `allow`다 — 이 도구가 **대화형을 홀드하지 않는 것**이 "최후 보호"의 구현이다. 예외는 ① 사람이 `freeze --pool cc-interactive`로 **명시** 동결(`R07`), ② `pools.cc-interactive.enabled=false`(`R08`) 둘뿐이다.

### 6.5 `check` 판정 순서 (`policy.decide` — 고정)

```
 0. 검증: est_ppm 0..100000 (넘으면 PolicyError QPG-E409). pool 유효.
 1. weekly 없음                       → fail_closed / fail_closed_no_snapshot  (exit 4)
 2. weekly.age > snapshot_max_age_sec
      and not allow_stale             → fail_closed / fail_closed_stale_weekly  (exit 4)
      and allow_stale                 → warning QPG-W003, 계속
 3. session 있으면:
      age > session_max_age_sec       → level=unknown + warning QPG-W004 (막지 않는다)
      age < 0                         → warning QPG-W018
 4. plan 없음                        → fail_closed / fail_closed_no_plan      (exit 4)
                                       (`--no-write`이거나 내부 plan 생성이 실패한 경우에만 도달한다 —
                                        §5.5.2: 기본은 이 자리에서 plan을 하나 만들어 계속한다)
 5. 활성 명시 홀드(pool)             → hold / QPG-R07, expires_at = hold.expires_at (exit 3)
 6. pool.enabled == False            → hold / QPG-R08, expires_at = now + policy_hold_minutes
 7. ladder = ladder_for(weekly.remaining)
    level  = session_level(session.used)
    (action, rule) = pool_action(ladder, level, pool, anomaly_critical=..)
 8. action == hold                   → hold / rule, expires_at = now + policy_hold_minutes (exit 3)
 9. budget = allocation.budget (throttle이면 ×0.5); pool_used 없으면 warning QPG-W006
    headroom = budget - pool_used (음수 허용)
10. est_ppm > headroom              → hold / QPG-R06, expires_at = 주간 리셋(있으면) 아니면
                                      now + policy_hold_minutes (exit 3)
11. 그 외                            → allow / (`QPG-R10` if §6.4의 R10 정의에 해당 else `allow_ok`) (exit 0)
```

- `throttle`이면 9단계 budget에 0.5를 곱한다(사다리 factor와 **별개로** 한 번 더 — §6.4 주석).
- **첫 실패에서 멈춘다**(`reasons`에는 그 지점까지의 근거가 남는다).
- 판정은 **예외를 던지지 않는다**(`hold`/`fail_closed`는 정상 흐름). 예외는 입력 검증·저장소 오류에만 쓴다.
- `expires_at`은 모든 hold에 반드시 있다(§4.11 I8). `fail_closed`는 `expires_at`이 없다(만료 개념이 아니라 사람의 조치가 필요하다).
- **주간 리셋을 아는 경우**(`weekly_reset_at` 있음) `R06`의 만료는 그 시각이다 — 기다리면 풀린다.
- `check`는 `est_ppm`을 기본값(`policy.est_ppm_default`)으로 채운다. `--est-ppm`을 주면 그 값을 쓴다.

**판정 결과 조각(항상 채우는 것)**: `weekly_remaining_ppm`, `session_used_ppm`, `pool_budget_ppm`, `pool_used_ppm`, `headroom_ppm`, `est_ppm`, `snapshot_id`, `plan_id`, `hold_id`(있으면).

### 6.6 소모율·이상 급증 (`burn`)

#### 6.6.1 쌍 델타

```
스냅샷을 captured_at 오름차순(동시각은 snapshot_id)으로 정렬
for (t1,u1),(t2,u2) in 인접쌍:
    if u1 is None or u2 is None: continue
    dt = t2 - t1
    if dt <= 0: continue
    if u2 < u1:  resets += 1; continue                # 주간 리셋(또는 오입력)
    delta = u2 - u1
    day = day_start(t2, tz)                            # 델타를 **끝점의 날**에 귀속
    bucket[day] += delta; samples[day] += 1; span[day] += dt
```

- 델타를 **끝점**에 귀속하는 이유: 측정은 "그 시점까지 얼마 썼나"이므로 델타는 그 사이에 발생했고, 경계가 걸치면 **나중 날**에 두는 편이 "오늘 쓴 양"을 과소평가하지 않는다.
- `dt > 24h`인 쌍은 델타를 `dt`로 나눠 일할로 환산해 **여러 날에 나눠 넣지 않는다**(정직하게: 그 날 하나에 넣고 `span_sec`에 `dt`를 남겨 `report`가 "긴 공백" 표시). 나누면 없는 정밀도를 꾸며낸다.

#### 6.6.2 기저와 급증

```
day = 어제(display_tz 자정)                 # 완결된 마지막 날
baseline = mean(일별 delta over [day - baseline_days, day))  # 데이터 있는 날만
           데이터 일수 < baseline_min_days → None (QPG-W005, 탐지 생략)
ratio_ppm = ratio_ppm(day_ppm, baseline)
is_spike = baseline not None
           and day_ppm >= mul_ppm(baseline, spike_ratio_ppm)       # 기본 2.0배
           and (day_ppm - baseline) >= spike_min_delta_ppm         # 기본 2%p
severity = critical if ratio_ppm >= 3_000_000 else warning
```

- 절대 하한(`spike_min_delta_ppm`)이 필요한 이유: 기저가 0.01%(100ppm)일 때 0.02%는 "2배"지만 아무 의미가 없다.
- **오늘(진행 중인 날)은 탐지 대상이 아니다**(부분 날을 완결 날과 비교하면 항상 작게 나온다). `report`는 오늘 진행분을 별도로 표시한다.

#### 6.6.3 예측

```
burn_day = baseline if baseline not in (None, 0) else last24h_ppm
if burn_day == 0: exhaustion_at = None; days_left_x1000 = None
else: days_left_x1000 = (remaining * 1000 * 2 + burn_day) // (2 * burn_day)
      exhaustion_at   = now + (remaining * 86400 * 2 + burn_day) // (2 * burn_day)
```

- `remaining = weekly_remaining_ppm`.
- 기저가 있으면 **기저로** 예측한다(하루 변동에 예측이 흔들리지 않게). 없으면 최근 24시간.

#### 6.6.4 검산 예 (문서·테스트 공용)

12월 6일~13일 매일 21:00 스냅샷(주간 %, KST):

| 날 | weekly_used_ppm | 델타 |
|---|---:|---:|
| 12-06 | 420_000 | — |
| 12-07 | 450_000 | 30_000 |
| 12-08 | 481_000 | 31_000 |
| 12-09 | 510_000 | 29_000 |
| 12-10 | 539_000 | 29_000 |
| 12-11 | 568_000 | 29_000 |
| 12-12 | 574_000 | 6_000 |
| 12-13 | 641_000 | 67_000 |

- 12-13(어제)의 기저 = mean(30000,31000,29000,29000,29000,6000) = **154000/6** → `(154000*2+6)//12 = 25667`  *(v1.0은 합을 155000으로, 평균을 25833으로 잘못 적었다 — 항목 합은 154000이다)*
- ratio = `(67000*1_000_000*2 + 25667)//(2*25667)` = **2_610_356** ppm → 2.61배 → **spike**, `severity=warning`(3.0 미만)
- `day_ppm - baseline = 41333 >= 20000` ✓ (배율 하한 `mul_ppm(25667, 2000000) = 51334` ≤ 67000 ✓)
- remaining = `1_000_000-641_000 = 359_000`
- `days_left_x1000 = (359000*1000*2+25667)//(2*25667) = 13_987` → **13.99일**
- `exhaustion_at = now + (359000*86400*2+25667)//(2*25667)` = now + **1_208_462**초

#### 6.6.5 원인 후보 5개 (`burn.score_causes`)

각 후보는 **0..100 점수 + 근거 dict + 신뢰도**를 갖는다. 점수는 "그 원인이 오늘의 소모를 설명하는 정도"이지 확정이 아니다.

| # | 후보 | 신호(당일) | 점수 규칙 | evidence 키 |
|---|---|---|---|---|
| ① | `brief_checkin` 브리프·체크인 | `duet-brief` 이벤트 비용 비중 | ≥50% 80 · ≥30% 60 · ≥15% 40 · 이벤트>0 20 · 0 5 | `share_ppm`, `events`, `cost_nano`, `prev_day_events` |
| ② | `watch_audit` 지켜보기·주기 감사 | `duet-routine` 이벤트 비용 비중 | ①과 같은 사다리 | 같음 |
| ③ | `model_effort` 모델·effort 상향 | 이벤트당 평균 비용 vs 직전 7일 | ≥2.0배 80 · ≥1.5 60 · ≥1.2 40 · 그 외 10 · 데이터 없음 0 | `cost_per_event_nano`, `prior_cost_per_event_nano`, `ratio_ppm`, `models` |
| ④ | `long_context` 장문 컨텍스트·캐시 손실 | `lost_tokens / (input+lost)` | ≥30% 80 · ≥15% 60 · ≥5% 40 · 그 외 10 · 손실 데이터 없음 5 | `lost_tokens`, `input_tokens`, `lost_share_ppm`, `sessions` |
| ⑤ | `retry_storm` 재시도 폭주 | 같은 job의 반복·서킷 열림·중복 이벤트 | 서킷 열림 70 · 같은 job 이벤트 ≥3× 7일 평균 60 · 중복 skip ≥10건 50 · 그 외 5 | `breaker_open`, `max_job_events`, `dup_skipped`, `top_job` |

- `confidence`: `events_in_day >= 20 and prior_days >= 3` → `high`; `>= 5` → `medium`; 그 외 `low`.
- 정렬: 점수 내림차순, 동점은 ①→⑤ 순서(안정 정렬).
- `top_cause` = 1위 후보. 1위 점수가 20 미만이면 `unknown`으로 낮춘다(근거 없는 단정 금지).
- 원인 후보는 **비용·토큰 증거(이벤트)** 만 본다. 스냅샷 델타는 "얼마나"만 말하고 "무엇이"는 말하지 않는다.

### 6.7 예상 소모 기본값과 부스터 근거

| 풀 | `est_ppm_default` | 근거 |
|---|---:|---|
| `cc-interactive` | 5_000 (0.5%) | 사람 1턴 대화형 작업의 보수적 추정(주간의 0.5%) |
| `cc-headless` | 20_000 (2%) | 무인 작업 1건은 문맥이 길고 재시도가 붙는다 |
| `duet-brief` | 2_000 (0.2%) | 브리프 1회. 듀엣은 **주간 한도만** 먹는다(§0.1 문제 2) |
| `duet-routine` | 5_000 (0.5%) | 루틴 1회 + 결과 검증 |

- 이 값은 **추정의 기본값**이고 `policy.est_ppm_default.<pool>`로 바꾼다. 판정의 정확도는 `est` 정확도에 의존하며 README에 그렇게 적는다.
- `policy.hobble_factor_ppm`(기본 1_110_000 = +11%)은 **브리프·루틴 스킬에 부스터(MUST/IMPORTANT)가 있을 때** `est`에 곱한다. 근거는 hobble-audit `patterns.json`의 `prior.cost_delta_pct = 11.0` 이고, 그 라벨은 **"illustrative prior — 자체 eval 필요"**다 — 따라서 README·`report`에는 "**예시 선행값 +11%(자체 eval 전)**"으로 적고, "실측"이나 "품질 이득 없음"이라고 단정하지 않는다(v1.1 정정). 이 곱은 `plan`의 `rationale`에 `hobble=1110000`으로 남기고 **판정 자체를 바꾸지 않는다**(추정만 키운다).
- `duet-brief`를 대화형보다 **낮게** 잡은 이유: 듀엣 브리프는 5시간 세션을 먹지 않고(정본 §1.3) 짧은 출력이 계약이다(정본 §2.2 보고 3줄 규칙). 반대로 `cc-headless`는 길다.

### 6.8 판정 엣지 표 (구현자가 그대로 테스트로 옮긴다)

| # | 상황 | 기대 |
|---|---|---|
| E1 | rem 300_000, session 없음, duet-routine | allow (경계는 `normal`) |
| E2 | rem 299_999, duet-routine | hold `QPG-R01` |
| E3 | rem 299_999, duet-brief, 예산 안 | allow (throttle ×0.5 적용 후 est ≤ headroom) |
| E4 | rem 150_000, duet-brief | hold `QPG-R02` |
| E5 | rem 49_999, cc-headless | hold `QPG-R03` |
| E6 | rem 49_999, cc-interactive | allow `QPG-R10` |
| E7 | rem 49_999, cc-interactive, 명시 동결 있음 | hold `QPG-R07` (동결이 최후 보호보다 먼저) |
| E8 | session 800_000, rem 500_000, duet-brief | hold `QPG-R04` |
| E9 | session 950_000, rem 500_000, cc-interactive | allow `QPG-R10` |
| E10 | 예산 60_000, 사용 55_000, est 5_000 | allow (등호 허용) |
| E11 | 예산 60_000, 사용 55_000, est 5_001 | hold `QPG-R06` |
| E12 | 스냅샷 6시간 1초 전 | fail_closed `fail_closed_stale_weekly` (기본 21600) |
| E13 | 같은 상황 `--allow-stale` | allow + `QPG-W003` |
| E14 | 스냅샷 없음 | fail_closed `fail_closed_no_snapshot` |
| E15 | 계획 없음, `--no-write` | fail_closed `fail_closed_no_plan` |
| E16 | 계획 없음, 기본 | 계획을 만들고 계속 |
| E17 | 풀 비활성 | hold `QPG-R08` |
| E18 | 이상 critical 활성, duet-brief | hold `QPG-R09` |
| E19 | 이상 critical 활성, cc-headless | allow (이상은 duet 계열만 조인다) |
| E20 | `pool_used` 미상 | allow 경로에서 `QPG-W006`, headroom=budget |
| E21 | est 100_000 초과 | exit 1 `QPG-E409` |
| E22 | `--pool DUET`(대문자) | exit 1 `QPG-E111` |
| E23 | weekly만 있고 session 없음 | 정상 판정, `QPG-W004` 없음(세션 축 생략) |
| E24 | weekly만, 세션 값이 2시간 전(만료) | allow/hold 판정 + `QPG-W004` |
| E25 | 리셋 시각을 알고 잔여 부족 | `R06`의 `expires_at` == `weekly_reset_at` |
| E26 | guarded+ok, duet-brief, share 60000 | 유효 예산 `share×0.5(사다리)×0.5(throttle)=15000` |
| E27 | normal, session 800000, cc-interactive | allow `QPG-R10` + `W020`(다른 풀이 hold되는 칸) |
| E28 | tight+ok, cc-interactive | allow `QPG-R10` + `W020`(duet-*가 hold) |
| E29 | normal R=300005, duet-routine | `30000`(trim −1), 합 == R |
| E30 | `INSERT OR REPLACE`로 같은 `origin_sha256`·다른 id | `IntegrityError`(§5.4), 원본 행 보존 |


---

## 7. 입력 수집 (`ingest.py`)

### 7.1 공통 규칙

| 규칙 | 값 |
|---|---|
| 경로 봉인 | `seal()`: `expanduser` → `os.path.realpath`(**8.3 단축 경로 해소**) → 존재·파일 확인 → 심링크 거부(`QPG-E311`) → 크기 상한(`QPG-E310`, 기본 64MiB) |
| 인코딩 | UTF-8. BOM은 무시(`utf-8-sig`로 열지 않고 첫 줄의 `\ufeff`를 벗긴다) |
| 줄 처리 | `\r\n`·`\n`·`\r` 모두 줄바꿈. 빈 줄·`#` 시작 줄은 skip(카운트에 안 넣음) |
| 원자성 | 수집은 **한 트랜잭션**이다. skip 비율이 `max_skip_ratio_ppm`을 넘으면 **전부 롤백**하고 `QPG-E321` |
| 멱등 | `(source, source_key)` 중복은 skip. 같은 파일을 두 번 읽어도 이벤트는 한 번 |
| `dry_run` | 어떤 표에도 쓰지 않는다. `ingest_runs`도 쓰지 않는다 |
| 기록 | 실행 1회 = `ingest_runs` 1행(`started_at`, `finished_at`, `lines_seen`, `accepted`, `skipped`, `failed`, `exit_code`) |
| 쓰기 금지 | 원본 DB·파일은 **열기만** 한다. `budgetctl`·`cron-guard` DB는 `mode=ro` URI + `PRAGMA query_only=ON` |
| 시간 | 모든 이벤트 시각은 **초 정수**. 원본이 `REAL`이면 `int(round(x))`, ISO면 `timeutil.iso_parse` |

### 7.2 `budgetctl` 어댑터

```python
def iter_budgetctl(path: Path, *, table: str, since: int,
                   max_rows: int) -> Iterator[EventInput]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    app_id = con.execute("PRAGMA application_id").fetchone()[0]
    if app_id != 0x42554354:
        raise InputError("budgetctl DB의 application_id가 다릅니다", code="QPG-E314")
    sql = SELECT_BUDGETCTL[table]          # 화이트리스트: reservations | ledger
    for row in con.execute(sql, (since,)):
        ...
```

`SELECT_BUDGETCTL['reservations']`(구현 스키마):

```sql
SELECT id, job, model, session, state, est_nano, actual_nano,
       input_tokens, output_tokens, started_at
FROM reservations
WHERE state <> 'void' AND started_at >= ?
ORDER BY started_at
LIMIT ?
```

`SELECT_BUDGETCTL['ledger']` (forward-compat, 이 저장소 구현에는 없는 표):

```sql
SELECT id, job, model, session, state, est_nano, actual_nano,
       input_tokens, output_tokens, started_at
FROM ledger
WHERE state <> 'void' AND started_at >= ?
ORDER BY started_at
LIMIT ?
```

| 규칙 | 값 |
|---|---|
| 비용 | `actual_nano`가 있으면 그것, 없으면 `est_nano`(budgetctl의 청구 규칙과 같다) |
| 시각 | `int(round(started_at))`. 음수·0은 skip(`QPG-W014`) |
| `source_key` | 예약 id의 해시(정확한 식은 표 아래) |
| `raw_ref` | `"budgetctl:" + table + ":" + id[:12]` |
| `window_kind` | `unknown`(budgetctl은 쿼터 창을 모른다) |
| `job` 귀속 | `reservations.job` → `routines[].job_id` 매칭에 쓴다 |
| 실패 | 표 없음/열 없음 → `QPG-E315`, DB 아님 → `QPG-E313` |
| 연결 없음 | `ingest.budgetctl.enabled=false`면 건너뛴다(경고 없음). `true`인데 경로가 없으면 `QPG-E501`·경고 `QPG-W021` |

`source_key = sha256("budgetctl|" + id)` — 구분자 `|`는 U+007C 한 글자이고, 예약 id가 멱등키다.

> `ledger` 표는 `budgetctl` 문서(v1.1 PLAN)의 이름이고 **이 저장소 구현에는 없다**(구현은 `reservations`). 옵션은 남겨 두되 실측 검증은 `reservations` 만이다.

> **왜 직접 DB를 읽나**: `budgetctl --json`는 `status`·`drift` 요약만 내고 **개별 호출의 시각·비용 목록을 내지 않는다**(§3.3.1의 CLI 목록). 원인 분석에는 호출 단위 이벤트가 필요하므로 DB를 읽되 **읽기 전용**으로만 읽는다.

### 7.3 Claude Code headless JSON 어댑터

입력: `claude -p "..." --output-format json`의 **stdout 마지막 JSON 1개**를 한 줄로 저장한 JSONL(또는 그런 파일들의 디렉터리).

```python
def iter_headless(path: Path, *, mapping: PoolMapping) -> Iterator[EventInput]:
    for line in _lines(path):
        obj = _last_json_object(line)        # 줄에 쓰레기가 섞여도 마지막 { ... }를 쓴다
        if obj is None: skip += 1; continue
        cost = obj.get("total_cost_usd")
        micro_or_nano = _to_nano(cost)       # Decimal 경유, 문자열/숫자 모두
        ...
```

| 필드 | 필수 | 처리 |
|---|---|---|
| `total_cost_usd` | ✅ | `Decimal`로 파싱 → **nano 정수**(`×10^9`, half-up). 없거나 숫자가 아니면 그 줄 skip + `QPG-W014` |
| `session_id` | ⬜ | 귀속·`source_key`에 쓴다 |
| `type`/`subtype`/`is_error` | ⬜ | `is_error=true`면 `job="headless:error"`(원인 후보 ⑤ 근거) |
| `duration_ms` | ⬜ | `raw_ref`에만 |
| `usage.input_tokens` / `usage.inputTokens` | ⬜ | 별칭 순서대로 시도, 없으면 `NULL` |
| `usage.output_tokens` / `usage.outputTokens` | ⬜ | 같음 |
| `usage.cache_read_input_tokens` / `usage.cached_tokens` | ⬜ | `cached_tokens` |
| `at`(시각) | ⬜ | 없으면 **파일 mtime**, 그것도 없으면 `now`. `--at` 없음 |

- `source_key = sha256("headless|" + session_id + "|" + at + "|" + total_cost_usd)`. `session_id`가 없으면 `sha256("headless|anon|" + at + "|" + total + "|" + line_sha[:8])`.
- `model`: `obj.get("model")`이 있으면 쓰고, 없으면 설정의 `ingest.headless.default_model`(선택) → `NULL`.
- `pool`: `mapping.resolve(job=None, model=model)`; 기본은 `cc-headless`(headless는 무인 실행이다).
- **JSON 숫자 정밀도**: `json.loads(..., parse_float=Decimal)`로 읽는다. `float`로 읽으면 `0.0042`가 `0.004199999...`이 되어 nano가 1 어긋난다(cc-fire-bridge가 같은 이유로 `parse_float=Decimal`을 쓴다).

### 7.4 `prefix-guard` 감사 어댑터

입력: `prefix-guard analyze ... --audit cache.audit.jsonl`의 append-only JSONL.

```python
def iter_prefix_audit(path: Path, *, mapping: PoolMapping) -> Iterator[EventInput]:
    for rec in _jsonl(path, skip_corrupt=True, max_skip=10):
        if rec.get("type") != "request":          # run/session/run_end는 세지 않는다
            continue
        ...
```

> **v1.1 정정(실측)**: v1.0은 `type=session` 레코드를 읽겠다고 적었지만, 실제 `session` 레코드에는 **`model`·`ts`·`cause`·`usage`가 없다**(`models[]`·`first_ts`/`last_ts`·`by_cause{}`·`input_total`/`cached_read`, 손실 필드는 `never_formed_tokens`). 그대로 구현하면 모델·시각을 꾸며 내거나 0건이 된다. 개별 요청인 **`request` 레코드**가 모든 귀속 키를 갖는다(`prefix_guard/cli.py` 743~757행).

| 필드 | 처리 |
|---|---|
| `type` | **`request`만** 이벤트로 만든다(`session`은 집계·`run`은 헤더·`run_end`는 합계) |
| `session` | `job = "prefix:" + session[:32]` |
| `model` | 그대로(`request` 레코드에 있다) |
| `ts` | ISO8601 → 초(`request.ts`) |
| `lost` / `lost_nano` | `lost_tokens`에 `lost`(토큰)를 넣는다. `lost_nano`는 `cost_nano`에 넣지 않는다(비용 축은 budgetctl·headless 것과 섞으면 이중 계산 — §0.7 A6) |
| `usage` | `usage.input_total`→`input_tokens`, `usage.cached_read`→`cached_tokens`. `usage.valid=false`면 토큰은 `NULL` |
| `cause` | `raw_ref`에 `cause=<값>`으로 남긴다(원인 후보 ④ 근거) |
| `source_key` | run·session·seq의 해시(정확한 식은 표 아래) |
| `pool` | `mapping.resolve(job="prefix:...", model=model)` → 없으면 `NULL` |
| `cost_nano` | `NULL`(prefix-guard는 USD를 내지 않는다. 손실 토큰만 준다) |

`source_key = sha256("prefix_guard|" + run_id + "|" + session + "|" + str(seq))` — 구분자는 U+007C. `seq`는 `request` 레코드 안에서 유일하다(같은 초에 여러 요청이 와도 충돌하지 않는다 — v1.0의 `ts` 기반 키는 같은 초에 중복될 수 있었다).

- 손상 줄: `QPG-W014`로 세고 10줄까지 넘긴다. 10줄 초과면 `QPG-E318`.
- 파일이 자라는 중이면 마지막 줄이 잘렸을 수 있다 → 마지막 **불완전 JSON 줄 1개**는 조용히 skip(경고 없음).

### 7.5 `cron-guard` 어댑터 (읽기 전용, 존재 확인)

```python
def iter_cron_guard(path: Path) -> Iterator[JobRow]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    for row in con.execute("SELECT job_id, name, enabled, expected_interval_sec, "
                           "last_success_at, disabled_reason FROM jobs ORDER BY job_id"):
        yield JobRow(...)
```

- 이 어댑터는 **이벤트를 만들지 않는다**. `freeze` 체크리스트가 `RoutineBinding.job_id`의 실재와 활성 여부를 확인하는 데만 쓴다(없으면 `QPG-W019` — "동결 대상 job이 원장에 없음").
- `enabled=0`인 job은 체크리스트에 `이미 비활성`으로 표시하고 disable 명령을 넣지 않는다.

### 7.6 풀 귀속 (`PoolMapping`)

우선순위(위가 이긴다):

1. `snapshot --ingest ... --pool X` — 이번 수집의 **모든 이벤트**를 X로
2. `routines[].job_id == job` → 그 풀
3. `routines[].model == model` → 그 풀(같은 모델이 두 풀에 걸리면 모호 → `NULL` + `QPG-W022`)
4. 소스 기본값: `headless` → `cc-headless`, 그 외 → `NULL`
5. `NULL`은 `unattributed`로 집계된다

- `unattributed` 이벤트는 `report`에 "귀속 안 됨 N건"으로 남는다. 귀속이 없으면 `pool_used_ppm`을 계산할 수 없고(`QPG-W006`), `headroom` 판정은 **예산만** 본다(사용량 0으로 가정하지 않는다 — 그건 위험한 낙관이다. `pool_used_ppm=None`).
- 비용을 ppm으로 환산해 사용량을 계산하려면 `quota.weekly_nano`가 필요하다. 설정하지 않았는데 환산을 요구하면 `QPG-E206`이고, 환산을 쓰면 `QPG-W007`이 붙는다.

### 7.7 멱등·재수집 실패 표

| 상황 | 결과 |
|---|---|
| 같은 파일 두 번 | 두 번째 `accepted=0`, `events_skipped_duplicate=N`, exit 0, `QPG-W013` |
| 파일이 부분만 자람 | 자란 만큼만 새 이벤트(멱등키) |
| `budgetctl` 예약이 `reserved` → `settled`로 바뀜 | 비용이 바뀌어도 이벤트는 **처음 값 유지**(append-only). 남은 `reserved` 건수는 `report`의 **`## 7. 수집 상태`** 에 "budgetctl: reserved N건(정산 전)"으로 표시한다(별도 절은 없다) |
| 파일 0줄 | `accepted=0`, `failed=0`, exit 0 (경고 `QPG-W015`) |
| 줄 100개 중 30개 파싱 실패 | skip 비율 30% > 10% → **전부 롤백** + `QPG-E321` |
| 파일 > 64MiB | `QPG-E310` |
| 심링크 | `QPG-E311` |
| 디렉터리 | `QPG-E309`(headless만 디렉터리 허용 — 하위 `*.jsonl`을 정렬해 읽는다) |

---

## 8. 동결 (`freeze`)과 해제 (`unfreeze`)

### 8.1 `freeze` 계약

```
freeze --pool POOL (--minutes N | --until ISO) --reason TEXT [--dry-run]
       [--with-breaker NAME] [--json]
```

| 검증 | 규칙 | 코드 |
|---|---|---|
| `--pool` | 4풀 중 하나 | `QPG-E111` |
| `--minutes` | 1..`policy.max_hold_minutes`(기본 10080 = 7일) | `QPG-E106` |
| `--until` | ISO 또는 epoch. `now+1` .. `now+max` | `QPG-E106` |
| `--minutes` + `--until` | 함께 쓸 수 없다 | `QPG-E108` |
| 둘 다 없음 | `policy.default_hold_minutes`(120) | — |
| `--reason` | `policy.reason_min_len`(8) 이상, 500자 이하, 제어문자 금지 | `QPG-E107` |
| 같은 풀에 유효 홀드 존재 | 새 행을 만들지 않고 기존 홀드 반환(no-op) | `QPG-W011` |
| `--dry-run` | 계산·체크리스트만. 표·체인 쓰기 0 | — |

**쓰기 순서(`BEGIN IMMEDIATE` 한 트랜잭션)**

```
1. 활성 홀드 조회(SELECT_ACTIVE_HOLDS WHERE pool=?)
   있으면 → 그 홀드를 돌려주고 커밋(아무것도 쓰지 않음)
2. hold_id = uuid4().hex, created_at = now, expires_at = now + minutes*60 (또는 --until)
3. scope_json = {"pool":.., "routines":[{"id","tool","job_id"}...], "pools_affected":[..],
                 "created_by":"freeze", "note":..}
4. INSERT_HOLD
5. checklist.build(hold, bindings, ...) → effects; 각각 INSERT_FREEZE_EFFECT
6. append_chain("hold", hold_id, sha256(canonical(hold)), now)
7. COMMIT
```

- **만료 시각 없는 홀드는 만들 수 없다**(트리거 + CHECK). `--until`이 과거면 `QPG-E106`.
- **자동 연장 없음**: 7일이 지나면 그냥 끝난다. 계속 동결하려면 사람이 다시 실행한다(이것이 "영구 동결 금지"의 실질이다).
- **`--with-breaker NAME`**: 체크리스트에 circuit-guard `trip` 줄을 추가한다(없으면 넣지 않는다).

### 8.2 `scope_json` (정확한 모양)

```json
{
  "pool": "duet-routine",
  "routines": [
    {"id": "morning-brief", "tool": "duet", "job_id": null},
    {"id": "weekly-watch", "tool": "cron-guard", "job_id": "weekly-watch-sun"}
  ],
  "pools_affected": ["duet-routine"],
  "steps": ["duet: pause all scheduled tasks", "cron-guard: disable 1 job"],
  "check_after": "quota-pool-guard check --pool duet-routine"
}
```

- `scope_json`은 `holds`의 **불변** 필드다(나중에 바뀌면 "무엇을 껐나"가 사라진다).
- 8,000자 상한. 넘으면 `QPG-E110`.

### 8.3 체크리스트 (`checklist.build`) — 도구별 정확한 명령 줄

동결 대상 풀에 매핑된 `routines` 각각에 대해:

| `tool` | `action` | `command` (문자열 그대로) |
|---|---|---|
| `duet` | `pause` | `duet: 앱에서 Settings → Scheduled tasks → Pause all (hold <hold_id> until <ISO>)` |
| `cron-guard` | `disable` | `cron-guard --db <cron_guard_db> disable <job_id> --reason "QPG hold <hold_id> until <ISO>"` |
| `cc-headless` | `pause` | `quota-pool-guard check --pool cc-headless  # exit 3 이면 이 호출은 실행하지 않는다 (hold <hold_id>)` |
| `manual` | `journal` | (명령 없음 — journal 3줄만 남긴다) |
| (선택) circuit-guard | `trip` | `circuit-guard --db <circuit_db> trip <breaker> --reason "QPG hold <hold_id>"` |

- `cron_guard_db`·`circuit_db`는 설정에서 온다(`ingest.cron_guard.path`, `ingest.circuit_guard.path`). 설정이 없으면 명령에서 `--db`를 빼고 `cron-guard disable <job_id> --reason "..."`로 낸다(기본 경로를 쓰는 경우).
- **`target_id`**: `duet` → `routines[].id`, `cron-guard` → `job_id`, `cc-headless` → `pool`, `circuit-guard` → breaker 이름.
- 정렬은 `target_tool` 사전순 → `target_id` 사전순(결정적 출력).
- **실행하지 않는다**: `qpg`는 이 문자열을 표에 넣고 출력만 한다.

### 8.4 `unfreeze` 계약

```
unfreeze (--pool POOL | --hold HOLD_ID | --all) --reason TEXT [--dry-run] [--json]
```

| 검증 | 규칙 | 코드 |
|---|---|---|
| 선택자 없음 | `--pool`·`--hold`·`--all` 중 하나는 필요 | `QPG-E103` |
| 선택자 둘 이상 | 같은 플래그를 두 개 이상 | `QPG-E104` |
| `--reason` | 8자 이상 | `QPG-E107` |
| 대상 홀드 | 유효 홀드(미해제)만. 만료된 홀드는 해제 대상이 아니다(이미 끝났다) | `QPG-W010`(exit 0) |
| 이미 해제됨 | no-op + `QPG-W012` | exit 0 |
| 대상 없음 | `QPG-W010` + exit 0 | — |
| 해제 | `releases` 1행 + 체인. `enable` 체크리스트(같은 routines) | — |

- `unfreeze --pool X`가 유효 홀드 여러 개를 찾으면 **모두 해제**한다(같은 풀의 중복 홀드는 `freeze`가 막지만, 만료 뒤 재동결로 쌓일 수 있다).
- 해제 체크리스트는 `cron-guard enable <job_id>`(disable한 job만)와 `duet: Pause all 해제`를 낸다.
- **`--all`**은 모든 풀의 유효 홀드를 해제한다(사고 대응용). `--all`에도 `--reason`이 필요하다.

### 8.5 run-journal 4줄 (출력만)

```
run-journal start    --run freeze-<hold_id> --steps freeze:<pool>
run-journal step     --run freeze-<hold_id> --step freeze:<pool> --key "qpg:<hold_id>"
run-journal intent   --run freeze-<hold_id> --step freeze:<pool> --token <T> --external-key "qpg:<hold_id>"
run-journal complete --run freeze-<hold_id> --step freeze:<pool> --token <T> --effect applied --ref "<hold_id>"
```

- `start`가 첫 줄인 이유(v1.1 감독 실측): `run-journal step`은 `start --run … --steps …`가 만든 run에서만 동작한다. **`start` 없이 `step`을 부르면 `RJ-E309` exit 5(NOT_FOUND)**다. v1.1의 "3줄"은 그대로는 실행되지 않았다.
- `<T>`는 사람이 **`step`의 출력**(`token <32 hex>`)에서 받는다. `intent`는 그 토큰을 요구하며 새 토큰을 만들지 않는다. `qpg`는 토큰을 만들지 않는다(그건 run-journal의 몫).
- 해제는 `--run unfreeze-<hold_id> --step unfreeze:<pool>`(이번 범위에서는 출력하지 않는다 — 부록 H GAP-2).
- `journal`은 `freeze --json`의 `journal` 배열(4개 문자열)과 사람용 출력의 `journal:` 줄에 나온다.

### 8.6 동결과 판정의 관계

| 질문 | 답 |
|---|---|
| `freeze`가 `check` 결과를 바꾸나 | 바꾼다. `check`는 5단계에서 활성 홀드를 보고 `QPG-R07` hold를 낸다 |
| `freeze`가 다른 도구를 끄나 | **아니다.** 체크리스트만 낸다 |
| `check`의 정책 hold가 `freeze`를 만들지 않나 | 만들지 않는다(§5.5.1). 정책 hold는 `decisions`에만 남는다 |
| 만료된 홀드가 다시 살아나나 | 아니다. `expires_at > now`일 때만 유효. 연장은 새 `freeze`(새 `hold_id`) |
| 동결 중 `check`가 allow를 낼 수 있나 | **없다**(같은 풀에서는 `R07`이 항상 먼저). 다른 풀은 영향 없다 |

---

## 9. 보고·자기 검증·외부 계약

### 9.1 `report` — Markdown 절 순서 (고정)

```
# quota-pool-guard report — 2026-12-14T03:10:42Z
## 1. 창(window)
  - 주간: 사용 64.10% / 잔여 35.90% (스냅샷 2시간 전, 리셋 2026-12-18T00:00:00+09:00)
  - 세션(5h): 사용 12.00% / 잔여 88.00% (스냅샷 40분 전)
## 2. 소모
  - 최근 24h 6.70% / 기저 2.57%(6일, 25667ppm) / 오늘 진행 0.00%
  - 예측: 13.99일 뒤 소진(2026-12-28T03:04Z)  [기저 기준]
## 3. 사다리
  - normal (잔여 35.90% ≥ 30% → normal)   ← 계산 결과를 그대로 적는다
## 4. 풀
  | pool | 예산 | 사용 | 여유 | 홀드 | 마지막 판정 |
## 5. 동결(활성 홀드)
## 6. 이상 급증 (최근 3건, 없으면 "없음")
## 7. 수집 상태 (소스별 마지막 수집·건수·skip)
## 8. 무결성 (체인 seq·검증 여부)
## 9. 한계·주의 (항상 같은 3줄: API 없음·비용≠쿼터·귀속 근사)
```

- 절 번호와 제목은 고정이다(테스트가 `## 4. 풀`을 찾는다). 값이 없으면 `- 없음`으로 채운다(절을 빼지 않는다).
- **쓰지 않는다**(`--record` 제외).

### 9.2 `report --json` `data` 키

```
{
  "generated_at": 1797217842, "generated_at_iso": "2026-12-14T03:10:42Z", "since": 1796613042,
  "weekly": {window, used_ppm, remaining_ppm, used_pct, captured_at, age_sec, reset_at} | null,
  "session": {...} | null,
  "burn": {window, days, points[], last24h{ppm,pct}, baseline{ppm,pct,days}|null,
           projection{exhaustion_at, days_left_x1000}|null, remaining{ppm,pct}, resets, insufficient},
  "ladder": "normal",
  "pools": [{pool, weight_ppm, budget_ppm, used_ppm, headroom_ppm, holds, last_verdict}],
  "holds": [{hold_id, pool, kind, created_at, expires_at, expires_iso, seconds_left, reason, actor, scope}],
  "anomalies": [{anomaly_id, detected_at, window_kind, day_start, day_ppm, baseline_ppm,
                 ratio_ppm, severity, top_cause, confidence, causes[{cause,score,confidence,evidence}]}],
  "ingestion": [{source, path, lines_seen, accepted, skipped, failed, by_pool, error_code}],
  "chain": {"seq": 41, "verified": true},
  "warnings": ["QPG-W006"]
}
```

### 9.3 `doctor` — D01~D22 (읽기 + savepoint 프로브)

| ID | 검사 | FAIL 조건 | 고치는 법(힌트) |
|---|---|---|---|
| D01 | 파이썬 버전 | `< 3.10` | 3.10+ |
| D02 | 설정 파일 로드 | 파싱 실패(`QPG-E202`) | `examples/qpg.example.json` |
| D03 | DB 파일 존재·열기 | 없음/권한(`QPG-E501`/`E508`) | `qpg init` |
| D04 | `application_id` | `!= 0x51504731`(`QPG-E503`) | 다른 파일을 가리키고 있다 |
| D05 | `user_version` | `!= 1` | `init` 또는 도구 버전 확인 |
| D06 | `journal_mode` | `!= wal` | `init` 재실행 |
| D07 | 표 14개 존재 | 하나라도 없음 | `init` 재실행 |
| D08 | 뷰 7개 존재 | 하나라도 없음 | `init` 재실행 |
| D09 | 트리거 58개 존재(`sqlite_master` 이름 집합 = §5.3) | 하나라도 없거나 이름이 다름(`QPG-E603`) | `init` 재실행(스키마가 손상) |
| D10 | 금액·비율 열에 `REAL` 없음 | `typeof()` 스캔 1건이라도(스키마 CHECK가 먼저 막지만, 옛 파일은 통과했을 수 있다) | 코드 버그 — 보고 |
| D11 | append-only 프로브 | savepoint 안에서 **임시 행 1개를 넣은 뒤** ① `UPDATE` ② `DELETE` ③ 같은 기본 키 `INSERT OR REPLACE` ④ **보조 유니크 키 `INSERT OR REPLACE`**(`snapshots.origin_sha256`·`usage_events.(source,source_key)`·`anomalies.(window_kind,day_start)`·`chain.hash`)를 시도한다. 전부 `IntegrityError`면 `ok`, 하나라도 성공하면 FAIL. 끝나면 `ROLLBACK`(실데이터 불변) | 트리거 누락 |
| D12 | 체인 연속성 | `verify_chain` 불일치(`QPG-E601`/`E602`) | 백업 복원 |
| D13 | 홀드 만료 필수 | `expires_at IS NULL OR expires_at <= created_at` 행 존재 | 데이터 손상 |
| D14 | 해제 중복 | `releases`의 `hold_id` 중복 | unique index 확인 |
| D15 | 고아 참조 | `PRAGMA foreign_key_check` 결과 | — |
| D16 | 풀 시드 | `pools` 행 4개 아님 | `init`(행 추가) |
| D17 | 가중치 합 | `!= 1_000_000` → WARN, `> 1_000_000` → FAIL | 설정 조정 |
| D18 | priority 유일 | 4개가 서로 다르지 않음 | 설정 |
| D19 | 스냅샷 범위 | ppm 밖 값·미래 24h 초과 | 입력 정정(새 행) |
| D20 | 최신 주간 스냅샷 신선도 | `age > snapshot_max_age_sec`(기본 6h) → WARN(FAIL 아님) | `snapshot --weekly` |
| D21 | 수집 경로 접근성 | `enabled=true`인데 경로 없음 → FAIL | 설정 |
| D22 | 체인 앵커(설정 시) | 앵커 파일의 해시 != 체인 tip | 백업 확인 |

- D11 프로브는 **savepoint + ROLLBACK**으로 한다(실제 데이터를 건드리지 않는다). `WHERE 0`으로 0행이어도 **트리거는 실행되지 않는다**는 함정이 있으므로, 프로브는 **실제 행 1개를 임시로 넣고**(같은 savepoint 안) `UPDATE`·`DELETE`·`REPLACE`를 시도한 뒤 `ROLLBACK`한다.
- `doctor`는 **아무것도 고치지 않는다**(`--fix` 없음). 대신 각 FAIL에 `fix_hint`를 준다.
- FAIL은 §11.6의 코드로 보고한다(`D04`→`QPG-E503`, `D09`→`QPG-E603`, `D11`→`QPG-E604`, `D13`→`QPG-E605`, `D14`→`QPG-E606`, `D07`→`QPG-E607`, `D15`→`QPG-E608`, 그 외→`QPG-E609`). WARN은 `QPG-W0xx`로만 표시한다.
- 종료 코드: FAIL 있으면 **6**, WARN만 있으면 1, 전부 OK면 0.

### 9.4 `selftest` — S01~S12 (임시 디렉터리, 네트워크 0)

| ID | 시나리오 | 통과 조건 |
|---|---|---|
| S01 | `init` → 표·뷰·트리거·PRAGMA | 14/7/58/`QPG1`/`wal` |
| S02 | `snapshot --weekly 42.5 --session 12` | ppm `425000`/`120000`, 체인 +1 |
| S03 | 같은 스냅샷 재입력 | `deduplicated=true`, 행 수 불변 |
| S04 | 5일치 스냅샷 → `burn` | 기저·델타·예측 계산 |
| S05 | 급증 픽스처 → `detect_anomaly` | spike + 원인 5개 점수 |
| S06 | `plan` (normal/guarded/tight/critical) | 합 == R, factor 0은 0 |
| S07 | `check` 4풀 × 4사다리 | allow/hold/fail_closed 기대표 |
| S08 | `freeze --minutes 60` → `check` | `R07` hold, 만료 시각 일치 |
| S09 | `unfreeze` → `check` | allow 복귀 |
| S10 | `freeze --dry-run` | 행 수 불변 |
| S11 | append-only 프로브(UPDATE/DELETE/REPLACE) | 전부 `IntegrityError` |
| S12 | `report` md/json | 절 9개·키 집합 일치 |

- `selftest`는 **임시 디렉터리**(`tempfile.mkdtemp`)에서 하고, 끝나면 지운다(`--keep`이면 경로를 출력).
- 종료 코드: 실패 1건이라도 **7**.

### 9.5 종료 코드 매핑 (명령별)

| 명령 | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| `init` | 생성/기존 | 사용법 | 내부 | — | — | 저장소 | 무결성 | — |
| `snapshot` | 기록/dedupe | 사용법·설정 | 내부 | — | 입력 오류 | 저장소 | — | — |
| `burn` | 정상 | 사용법·설정 | 내부 | — | 데이터 부족(`QPG-E405`) | 저장소 | — | — |
| `plan` | 정상 | 사용법·설정 | 내부 | — | 스냅샷 없음(`E401`)·오래됨(`E402`) | 저장소 | — | — |
| `check` | allow | 사용법·설정 | 내부 | **hold** | **fail_closed** | 저장소 | 무결성 | — |
| `freeze` | 생성/기존 | 사용법·설정 | 내부 | — | 입력 오류 | 저장소 | 무결성 | — |
| `unfreeze` | 해제/no-op | 사용법·설정 | 내부 | — | 입력 오류 | 저장소 | 무결성 | — |
| `report` | 정상 | 사용법·설정 | 내부 | — | 입력 오류 | 저장소 | 무결성 | — |
| `doctor` | 전부 OK | WARN 있음 | 내부 | — | — | 저장소 | **FAIL 있음** | — |
| `selftest` | 전부 통과 | — | 내부 | — | — | — | — | **실패** |
| `--version` | 항상 | — | — | — | — | — | — | — |

- `130`: 어디서든 `KeyboardInterrupt`. 봉투에 `{"ok":false,"error":{"code":"QPG-E704","message":"중단되었습니다"}}`.

### 9.6 `control-room` 파일 계약 (읽기 전용 소비자)

> **`repos/control-room`의 코드는 건드리지 않는다.** 필요한 경우 control-room이 **읽을 수 있는 파일**만 정의한다.

`report --out PATH`가 쓰는 **기계 판독 요약**(`qpg-status/1`) — `report --json`의 `data`를 그대로 쓰되 최상위에 `schema`를 둔다:

```json
{
  "schema": "qpg-status/1",
  "generated_at": 1797217842,
  "ladder": "normal",
  "weekly_remaining_ppm": 358900,
  "session_used_ppm": 120000,
  "pools": [{"pool": "duet-routine", "budget_ppm": 35890, "hold": false}],
  "active_holds": 0,
  "top_warning": null
}
```

- 이 파일은 **읽기용**이다. control-room이 이 파일을 어떻게 쓸지는 그 소유자(사용자·담당 에이전트)가 정한다.
- `qpg`는 control-room의 DB·API·코드를 **읽지도 쓰지도 않는다**.


---

## 10. CLI (`cli.py`)

### 10.1 전역 옵션·환경변수

| 옵션 | 의미 | 기본 |
|---|---|---|
| `--config PATH` | 설정 파일 | 탐색 순서(§2.3) |
| `--db PATH` | 원장 경로(`--config`보다 세다) | `QPG_DB` > `config.db_path` > `~/.quota-pool-guard/qpg.db` |
| `--json` | stdout에 봉투 1개만 | off |
| `--verbose` | 예외 시 traceback(stderr). 봉투에는 영향 없음 | off |
| `--actor NAME` | 감사 기록자(1..64자) | `QPG_ACTOR` > `config.actor` > `local-user` |
| `--deadline SEC` | 긴 루프의 소프트 데드라인(`QPG-E705`) | 없음 |
| `--version` | `quota-pool-guard 0.1.0` 출력 후 0 | — |
| `--help` | argparse 도움말 | — |

환경변수: `QPG_CONFIG`, `QPG_DB`, `QPG_ACTOR`, `QPG_JSON=1`, `NO_COLOR`.

### 10.2 명령 시놉시스 (정확)

```
quota-pool-guard init
quota-pool-guard snapshot --weekly PCT [--weekly-ppm N] [--session PCT] [--session-ppm N]
                          [--weekly-reset ISO] [--session-reset ISO]
                          [--promo-credit-usd USD] [--plan-limit-usd USD] [--paid-credit-usd USD]
                          [--at ISO] [--source manual|import] [--note TEXT]
quota-pool-guard snapshot --ingest SOURCE [--path PATH] [--pool POOL] [--limit N] [--dry-run]
quota-pool-guard snapshot --list [--limit N]
quota-pool-guard burn [--days N] [--format md|json] [--out PATH]
quota-pool-guard plan [--horizon-days N] [--dry-run]
quota-pool-guard check --pool POOL [--est-ppm N | --est-pct PCT] [--no-write] [--allow-stale] [--explain]
quota-pool-guard freeze --pool POOL [--minutes N | --until ISO] --reason TEXT
                        [--with-breaker NAME] [--dry-run]
quota-pool-guard unfreeze (--pool POOL | --hold HOLD_ID | --all) --reason TEXT [--dry-run]
quota-pool-guard report [--since 7d|24h|ISO] [--format md|json] [--out PATH] [--record]
quota-pool-guard doctor
quota-pool-guard selftest [--keep]
quota-pool-guard --version
```

- `snapshot`의 세 모드는 **배타**다: ① 수동 값(`--weekly`/`--weekly-ppm`/`--session`/`--session-ppm` 중 1개 이상) ② `--ingest` ③ `--list`. 둘 이상이면 `QPG-E114`/`QPG-E116`.
- `--source`: 수동 입력에서는 `manual`(기본) 또는 `import`(다른 도구가 만든 값을 사람이 옮겨 적은 경우).
- `SOURCE` ∈ `budgetctl` `headless` `prefix-guard` `cron-guard`. 모르는 값은 `QPG-E115`. `circuit-guard`는 수집이 아니라 **읽기·체크리스트**에만 쓴다(§3.3.6).

### 10.3 명령별 동작·`data` 키·쓰기 여부

| 명령 | 종료 | `data` 키 | 쓰기 |
|---|---|---|---|
| `init` | 0 | `created, db, application_id, schema_version, tables, views, triggers, pools, chain{seq,hash}` | 예 |
| `snapshot`(수동) | 0 | `snapshot{...}, deduplicated, previous_snapshot_id, chain_seq, warnings[]` | 예(dedupe면 0) |
| `snapshot --ingest` | 0·4·5 | `ingest{source,path,lines_seen,accepted,skipped,failed,by_pool,error_code}, events_added, events_skipped_duplicate, dry_run, warnings[]` | 예(`dry_run` 제외) |
| `snapshot --list` | 0 | `snapshots[], count` | **아니오** |
| `burn` | 0·4 | `burn{...}, spikes[], warnings[]` (`spikes`는 **계산만**, 기록 없음) | **아니오** |
| `plan` | 0·4 | `plan{...}, dry_run` | 예(`dry_run` 제외) |
| `check` | 0·3·4 | `decision_id, pool, verdict, rule, reasons[], weekly{}, session{}, pool{budget_ppm,used_ppm,headroom_ppm}, est_ppm, hold_id, expires_at, snapshot{id,captured_at,age_sec}, plan_id, warnings[]` | 조건부(`--no-write`면 0) |
| `freeze` | 0 | `hold{...}, effects[], journal[3], dry_run, warnings[]` | 예(`dry_run` 제외) |
| `unfreeze` | 0 | `released[{hold_id, released_at}], effects[], dry_run, warnings[]` | 예(`dry_run` 제외) |
| `report` | 0·4 | §9.2의 키 전체(+ `--format md`면 `text` 대신 사람용 본문) | `--record`만 |
| `doctor` | 0·1·6 | `checks[], ok, warn, fail, skip` | **아니오** |
| `selftest` | 0·7 | `cases[], passed, failed, skipped` | 임시 디렉터리 |
| `--version` | 0 | — | **아니오** |

- `check --explain`: `reasons`에 **모든 계산 단계**를 남긴다(사다리·세션 레벨·예산·headroom·보류 이유). 기본은 최종 근거 1~3개.
- `report --out PATH`: 파일을 쓰고 stdout에는 경로만(또는 `--json`이면 `data.out`). **기존 파일은 덮어쓰되**, 같은 경로가 원장 파일·감사 입력과 같으면 `QPG-E105`로 거부한다(입력 덮어쓰기 사고 방지).
- `burn --out`도 같은 규칙.

### 10.4 JSON 봉투 (`qpg-cli/1`)

```json
{"schema":"qpg-cli/1","ok":true,"command":"check","at":"2026-12-14T03:10:42Z",
 "data":{"...": "..."},"error":null,"warnings":["QPG-W006"]}
```

- 실패: `ok=false`, `error={"code":"QPG-E402","message":"...","hint":"snapshot --weekly ..."}`, `data`는 **부분 결과**(있으면) 또는 `null`.
- stdout은 **봉투 1개**뿐. 진행 메시지는 stderr로만.
- `--json`이 없으면 사람용 요약(§10.7)을 stdout에, 오류는 stderr에 쓴다.
- 봉투 직렬화 직전 `jsonio.sanitize` 1회(제어문자·ANSI/OSC52 제거, §12.3).
- `warnings`는 **중복 제거 + 사전순 정렬**한다(같은 경고가 100번 나도 1개).

### 10.5 argparse 규칙 (정확한 함정 회피)

1. `ArgumentParser` 하위 클래스에서 `error()`를 `UsageError(QPG-E101)`로 바꾼다 — argparse 기본 `exit 2`가 이 도구의 `exit 2`(내부 오류)와 섞이지 않게.
2. 하위 파서는 `dest="command"`, `required=True`. 없으면 `QPG-E102`.
3. 숫자 옵션은 `type=int` **후** 범위 검사(음수·0 → `QPG-E106`). `--est-pct`는 문자열로 받아 `parse_pct`(§4.1).
4. `--minutes`와 `--until`은 함께 쓸 수 없다(`QPG-E108`). 둘 다 없으면 기본값.
5. `--speak` 같은 별칭 금지. 옵션 이름은 §10.2 표에 있는 것만.
6. `--json`은 전역·하위 모두 허용(하위는 `default=argparse.SUPPRESS`).
7. 알 수 없는 옵션·값은 `QPG-E101`/`QPG-E105`(argparse 메시지를 우리 코드로 바꾼다). 한 옵션의 두 의미(`--minutes`+`--until`)는 `QPG-E108`, 모드 충돌(`--weekly`+`--ingest`)은 `QPG-E114`, `--list` 충돌은 `QPG-E116`, 일반 배타는 `QPG-E104`다.
8. `--` 뒤 인자는 받지 않는다(이 도구는 외부 명령을 실행하지 않는다).
9. Windows에서 `%*` 인자 보존은 런처가 처리한다(§1.5).
10. `--version`은 argparse 기본 액션을 쓰지 않고 **직접 처리**한다(하위 명령 없이도 동작, 종료 0).

### 10.6 `main()` 고정 순서

```
1  ensure_utf8_stdio()
2  argv 파싱 (UsageError → 봉투/사람 메시지, exit 1)
3  --version이면 출력 후 0
4  config 로드 (실패 → exit 1). 예외: `doctor`·`selftest`는 설정이 깨져도 진행
   (doctor는 D02 FAIL로 보고, selftest는 자기 설정을 만든다)
5  actor 결정: --actor > QPG_ACTOR > config.actor > "local-user"   (config 로드 뒤)
6  DB 경로 결정: --db > QPG_DB > config.db_path > 기본
7  명령 디스패치(dict[명령] → handler). `init`·`selftest`만 DB 생성 가능
8  handler → (data, warnings, exit_code)
9  봉투 출력(sanitize 후)
10 KeyboardInterrupt → exit 130 + error {code:"QPG-E704"}
11 QpgError → exit_for(code) / 예상 못한 예외 → QPG-E703 exit 2 (--verbose면 traceback)
```

- **사전 스캔 금지**: `qpg --config ./x.json check --pool ...`에서 `./x.json`을 명령으로 오인하지 않도록, 전역 옵션은 argparse가 처리하게 둔다(cc-fire-bridge v1.0이 겪은 함정).
- `check`의 종료 코드는 `handler`가 `decision.verdict`에서 만든다(`allow` 0 · `hold` 3 · `fail_closed` 4). 예외가 아니다.

### 10.7 사람용 출력 예 (정확한 모양)

```
$ quota-pool-guard check --pool duet-routine
HOLD  duet-routine  QPG-R01  주간 잔여 28.00% < 30%
  snapshot 2h 전 (12-14T01:10:42Z) · plan 1h 전 · 잔여 280000ppm
  근거: guarded 사다리에서 duet-routine factor=0 (브리프·체크인이 제출물 한도를 먹지 않게)
  만료: 2026-12-14T15:10:42Z (720분) · 다음 행동: quota-pool-guard freeze --pool duet-routine --reason "..."
```

```
$ quota-pool-guard snapshot --weekly 64.1 --session 12
snapshot 3f2a… 주간 64.10% / 세션 12.00% (12-14T03:10:42Z) · chain #42
```

```
$ quota-pool-guard freeze --pool duet-brief --minutes 240 --reason "주간 22% 이하, 제출물 우선"
hold 9c1d… duet-brief 240분 (2026-12-14T07:10:42Z까지)
  [1] duet: 앱에서 Settings → Scheduled tasks → Pause all (hold 9c1d… until 2026-12-14T07:10:42Z)
  [2] cron-guard --db ~/.cron-guard/cron-guard.db disable morning-brief-0800 --reason "QPG hold 9c1d… until 2026-12-14T07:10:42Z"
  journal: run-journal start    --run freeze-9c1d… --steps freeze:duet-brief
  journal: run-journal step     --run freeze-9c1d… --step freeze:duet-brief --key "qpg:9c1d…"
  journal: run-journal intent   --run freeze-9c1d… --step freeze:duet-brief --token <T> --external-key "qpg:9c1d…"
  journal: run-journal complete --run freeze-9c1d… --step freeze:duet-brief --token <T> --effect applied --ref "9c1d…"
```

- 오류는 stderr: `QPG-E402: 주간 스냅샷이 6시간 넘었습니다 (age 7h12m > 6h) — snapshot --weekly ...`

---

## 11. 오류 코드 (단일 표 — `errors.ERROR_TABLE`)

> `{detail}`은 리다크션·제어문자 정리 후 값. 메시지·`detail`에 비밀값·프롬프트 본문을 넣지 않는다. 코드는 **82개**이고, 경고는 **22개**다(v1.1에서 `E214`·`E215`·`W021`·`W022` 추가).
>
> **번호 규약**: 블록은 `E1xx` 사용법 · `E2xx` 설정 · `E3xx` 입력 · `E4xx` 정책 · `E5xx` 저장소 · `E6xx` 무결성 · `E7xx` 내부. 한 번 배정한 번호는 **재사용하지 않는다**(로그·테스트가 코드로 검색한다). 아래 칸은 **비어 있는 채로 둔다**: `E117–E119`, `E122–E199`, `E214` 이후의 `E2xx` 잔여, `E317`·`E319`·`E320`, `E324–E399`, `E403`·`E404`·`E406`·`E407`, `E410–E499`, `E510–E599`, `E610–E699`, `E706–E799`, `W023` 이후. `T-X23`이 `ERROR_TABLE`의 중복·블록 위반·빈 코드를 검사한다.

### 11.1 사용법 `QPG-E1xx` (exit 1)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `QPG-E101` | 사용법 오류: {detail} | `--help`를 확인하세요 |
| `QPG-E102` | 알 수 없는 명령입니다: {detail} | `init/snapshot/burn/plan/check/freeze/unfreeze/report/doctor/selftest` |
| `QPG-E103` | 필수 옵션이 없습니다: {detail} | `--pool`·`--reason` 등 |
| `QPG-E104` | 함께 쓸 수 없는 옵션입니다: {detail} | 옵션을 분리하세요 |
| `QPG-E105` | 옵션 값이 올바르지 않습니다: {detail} | 값 형식을 확인하세요 |
| `QPG-E106` | 숫자 범위를 벗어났습니다: {detail} | 허용 범위를 확인하세요 |
| `QPG-E107` | `--reason`이 필요합니다({n}자 이상): {detail} | 왜 동결/해제하는지 한 줄로 |
| `QPG-E108` | `--minutes`와 `--until`은 함께 쓸 수 없습니다 | 하나만 고르세요 |
| `QPG-E109` | 지원하지 않는 `--format`/`--since`입니다: {detail} | `md`·`json`, `7d`·`24h`·ISO |
| `QPG-E110` | 길이 상한을 넘었습니다: {detail} | `--note` 200자, scope 8,000자 |
| `QPG-E111` | 알 수 없는 풀입니다: {detail} | `cc-interactive`·`cc-headless`·`duet-brief`·`duet-routine` |
| `QPG-E112` | `--est-ppm`과 `--est-pct`는 함께 쓸 수 없습니다 | 하나만 |
| `QPG-E113` | 창 값이 하나도 없습니다 | `--weekly` 또는 `--session`이 필요합니다 |
| `QPG-E114` | 수동 값과 `--ingest`를 함께 쓸 수 없습니다 | 모드를 하나만 |
| `QPG-E115` | 알 수 없는 `--ingest` 소스입니다: {detail} | `budgetctl`·`headless`·`prefix-guard`·`cron-guard` |
| `QPG-E116` | `--list`는 다른 모드와 함께 쓸 수 없습니다 | `snapshot --list`만 |
| `QPG-E120` | 정수는 받지 않습니다(단위 불명): {detail} | 비율은 `"42.5"`(%), ppm은 `--weekly-ppm 425000` |
| `QPG-E121` | `float`은 받지 않습니다: {detail} | 문자열 또는 `Decimal`로 주세요 |

### 11.2 설정 `QPG-E2xx` (exit 1)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `QPG-E201` | 설정 파일이 없습니다: {detail} | `--config` 경로 확인 |
| `QPG-E202` | 설정 JSON을 해석할 수 없습니다: {detail} | `examples/qpg.example.json` |
| `QPG-E203` | 지원하지 않는 설정 키입니다: {detail} | §2.3.1 표 |
| `QPG-E204` | 설정 값 타입 오류: {detail} | 숫자는 정수, `true/false`만 |
| `QPG-E205` | 설정 값이 범위를 벗어났습니다: {detail} | §2.3.1 표 |
| `QPG-E206` | `quota.weekly_nano` 없이 비용→ppm 환산을 요청했습니다 | `quota.weekly_nano`를 설정하거나 비용을 쓰지 마세요 |
| `QPG-E207` | routine의 tool·pool 조합이 잘못되었습니다: {detail} | `duet*`←`duet`/`cron-guard`, `cc-*`←`cc-headless`/`cron-guard`/`manual` |
| `QPG-E208` | routine 정의 오류: {detail} | `id` 중복·`job_id` 누락 확인 |
| `QPG-E209` | 임계값 순서가 잘못되었습니다: {detail} | `guarded ≥ tight ≥ critical` |
| `QPG-E210` | 가중치 합이 100%를 넘습니다: {detail} | `pools.*.weight_ppm` 합 ≤ 1,000,000 |
| `QPG-E211` | 알 수 없는 시간대입니다: {detail} | `display_tz`·`utc_offset_minutes` |
| `QPG-E212` | 경로가 허용 루트 밖입니다: {detail} | 원장·설정과 같은 트리 안 |
| `QPG-E213` | 지원하지 않는 설정 버전입니다: {detail} | `"version": 1` |
| `QPG-E214` | 풀 `priority`가 중복입니다: {detail} | 4풀이 서로 다른 1..4 |
| `QPG-E215` | `reserve_ppm`은 `cc-interactive`에만 설정할 수 있습니다: {detail} | 다른 풀은 `0` |

### 11.3 입력·데이터 `QPG-E3xx` (exit 1 또는 4)

| 코드 | 메시지 | 힌트 | exit |
|---|---|---|---|
| `QPG-E301` | 퍼센트 형식이 올바르지 않습니다: {detail} | `42.5`처럼 소수 4자리까지 | 1 |
| `QPG-E302` | 퍼센트가 범위를 벗어났습니다: {detail} | 0..100 | 1 |
| `QPG-E303` | 소수 자릿수가 너무 많습니다: {detail} | `%`는 4자리, USD는 6자리 | 1 |
| `QPG-E304` | ppm 값이 범위를 벗어났습니다: {detail} | 0..1,000,000 | 1 |
| `QPG-E305` | USD 금액이 올바르지 않습니다: {detail} | 0..1,000,000 | 1 |
| `QPG-E306` | 시각 형식을 해석할 수 없습니다: {detail} | ISO8601 또는 epoch 초 | 1 |
| `QPG-E307` | 시각이 1일 넘게 미래입니다: {detail} | `--at` 확인 | 1 |
| `QPG-E308` | 수집 경로가 없습니다: {detail} | `--path` 확인 | 4 |
| `QPG-E309` | 수집 경로가 디렉터리이거나 정규 파일이 아닙니다: {detail} | `headless`만 디렉터리 허용 · FIFO·장치는 거부 | 4 |
| `QPG-E310` | 수집 파일이 상한(64MiB)을 넘습니다: {detail} | 파일을 나누세요 | 4 |
| `QPG-E311` | 심링크 경로는 쓸 수 없습니다: {detail} | 실제 경로를 쓰세요 | 4 |
| `QPG-E312` | 인코딩을 해석할 수 없습니다: {detail} | UTF-8로 저장 | 4 |
| `QPG-E313` | SQLite DB가 아닙니다: {detail} | 파일 확인 | 4 |
| `QPG-E314` | `budgetctl` DB 신원이 다릅니다: {detail} | `application_id` 확인 | 4 |
| `QPG-E315` | `budgetctl` 표·열이 없습니다: {detail} | `table`·스키마 버전 | 4 |
| `QPG-E316` | headless JSON에서 `total_cost_usd`를 하나도 찾지 못했습니다: {detail} | `claude -p --output-format json` 출력인지 | 4 |
| `QPG-E318` | `prefix-guard` 감사 손상 줄이 한도(10)를 넘었습니다: {detail} | 파일 확인 | 4 |
| `QPG-E321` | 수집 skip 비율이 상한을 넘어 전부 롤백했습니다: {detail} | `max_skip_ratio_ppm`·입력 확인 | 4 |
| `QPG-E322` | `--note`에 제어문자가 있습니다 | 눈에 보이는 문자만 | 1 |
| `QPG-E323` | 경로·`source_ref`가 너무 깁니다: {detail} | 1024자 이하 | 1 |

### 11.4 정책 `QPG-E4xx` (exit 4 또는 1)

| 코드 | 메시지 | 힌트 | exit |
|---|---|---|---|
| `QPG-E401` | 주간 스냅샷이 없습니다 | `snapshot --weekly ...` | 4 |
| `QPG-E402` | 주간 스냅샷이 오래되었습니다: {detail} | 새 스냅샷 또는 `check --allow-stale` | 4 |
| `QPG-E405` | 소모율을 계산할 스냅샷 쌍이 없습니다: {detail} | 스냅샷을 2개 이상 기록 | 4 |
| `QPG-E408` | `--horizon-days`가 범위를 벗어났습니다: {detail} | 1..14 | 1 |
| `QPG-E409` | `est`가 범위를 벗어났습니다: {detail} | 0..100,000ppm | 1 |

### 11.5 저장소 `QPG-E5xx` (exit 5)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `QPG-E501` | 원장 파일이 없습니다: {detail} | `quota-pool-guard init` |
| `QPG-E500` | 저장소 오류: {detail} | `doctor`로 확인 |
| `QPG-E502` | 원장이 잠겨 있습니다: {detail} | 잠시 뒤 다시 |
| `QPG-E503` | 다른 DB입니다(`application_id` 불일치): {detail} | 경로 확인 |
| `QPG-E504` | 원장 스키마가 더 새롭습니다: {detail} | 도구 업데이트 |
| `QPG-E505` | 원장이 초기화되지 않았습니다: {detail} | `init` |
| `QPG-E506` | 원장 파일이 손상되었습니다: {detail} | 백업 복원 |
| `QPG-E507` | 원장 경로가 디렉터리입니다: {detail} | 파일 경로 |
| `QPG-E508` | 읽기 전용 열기/권한 오류: {detail} | 권한 확인 |
| `QPG-E509` | 쓰기에 실패했습니다: {detail} | 디스크·권한 |

### 11.6 무결성 `QPG-E6xx` (exit 6)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `QPG-E601` | 해시 체인이 끊겼습니다: {detail} | 백업 확인 |
| `QPG-E602` | 체인 seq에 구멍이 있습니다: {detail} | 백업 확인 |
| `QPG-E603` | 무결성 위반(정수 오버플로 포함): {detail} | 원장 백업 |
| `QPG-E604` | append-only 위반이 감지되었습니다: {detail} | 도구 버그 — 보고 |
| `QPG-E605` | 만료 없는 홀드가 있습니다: {detail} | 데이터 손상 |
| `QPG-E606` | 같은 홀드의 해제가 중복입니다: {detail} | unique index 확인 |
| `QPG-E607` | `immutability_guard` 기록이 없습니다: {detail} | `init` 재실행 |
| `QPG-E608` | 외래키 위반: {detail} | `PRAGMA foreign_key_check` |
| `QPG-E609` | `doctor` FAIL: {detail} | `doctor` 출력 확인 |

### 11.7 내부 `QPG-E7xx`

| 코드 | 메시지 | exit |
|---|---|---|
| `QPG-E701` | selftest 실패: {detail} | 7 |
| `QPG-E702` | 내부 불변식 위반: {detail} | 2 |
| `QPG-E703` | 예상하지 못한 오류: {detail} | 2 |
| `QPG-E704` | 중단되었습니다 | 130 |
| `QPG-E705` | 데드라인을 넘었습니다: {detail} | 2 |

### 11.8 경고 `QPG-W0xx` (거절 아님, `warnings[]`에만)

| 코드 | 뜻 | 언제 |
|---|---|---|
| `QPG-W001` | 스냅샷 순서가 뒤바뀌었습니다 | 이전보다 이른 `captured_at` |
| `QPG-W002` | 같은 스냅샷이 이미 있습니다(dedupe) | `origin_sha256` 중복 |
| `QPG-W003` | 오래된 스냅샷으로 판정했습니다(`--allow-stale`) | 신선도 초과 + 플래그 |
| `QPG-W004` | 세션(5h) 값이 없거나 오래되었습니다 | 세션 축 생략 |
| `QPG-W005` | 기저를 계산할 날이 부족합니다(급증 탐지 생략) | `baseline_min_days` 미만 |
| `QPG-W006` | 풀 사용량을 알 수 없습니다(귀속 없음) | `pool_used_ppm=null` |
| `QPG-W021` | 수집 입력을 건너뛰었습니다(경로 없음·열 수 없음) | `ingest.*.enabled=true`인데 입력을 못 열었다 |
| `QPG-W022` | 풀 귀속이 모호합니다(같은 모델이 두 풀) | `PoolMapping.resolve` → `NULL` |
| `QPG-W007` | 비용→ppm 환산을 썼습니다(추정) | `quota.weekly_nano` 사용 |
| `QPG-W008` | 주간 사용량이 줄었습니다(리셋) | 델타 음수 |
| `QPG-W009` | 세션 사용량이 줄었습니다(리셋) | 세션 값 하락 |
| `QPG-W010` | 해제 기록 없는 만료 홀드/대상 홀드 없음 | `unfreeze`·`report` |
| `QPG-W011` | 같은 풀에 이미 유효 홀드가 있습니다 | `freeze` no-op |
| `QPG-W012` | 이미 해제된 홀드입니다 | `unfreeze` no-op |
| `QPG-W013` | 중복 이벤트를 건너뛰었습니다 | `(source, source_key)` 중복 |
| `QPG-W014` | 해석할 수 없는 줄을 건너뛰었습니다 | 파싱 실패 |
| `QPG-W015` | 수집 파일이 비어 있습니다 | 0줄 |
| `QPG-W016` | 설정 기본값을 적용했습니다 | 선택 키 누락 |
| `QPG-W017` | 시간대 DB가 없어 고정 오프셋을 씁니다 | `ZoneInfoNotFoundError` |
| `QPG-W018` | 스냅샷 시각이 미래입니다(1일 이내) | `age < 0` |
| `QPG-W019` | `cron-guard` 원장에 없는/비활성 job입니다 | 체크리스트 |
| `QPG-W020` | 대화형 풀이 최후 보호로 허용되었습니다 | `QPG-R10` |

### 11.9 예외 계층

```python
class QpgError(Exception):
    code: str = "QPG-E703"
    exit_code: int = ExitCode.INTERNAL
    def __init__(self, message="", *, code=None, detail=None, hint=None): ...
    def to_dict(self) -> dict[str, object]: ...      # {code, message, hint, detail}

class UsageError(QpgError):     code="QPG-E101"; exit_code=1
class ConfigError(QpgError):    code="QPG-E202"; exit_code=1      # issues: list[ConfigIssue]
class InputError(QpgError):     code="QPG-E308"; exit_code=4
class PolicyError(QpgError):    code="QPG-E401"; exit_code=4
class HoldError(QpgError):      code="QPG-E107"; exit_code=1
class StoreError(QpgError):     code="QPG-E500"; exit_code=5
class IntegrityError(QpgError): code="QPG-E603"; exit_code=6
class SelftestError(QpgError):  code="QPG-E701"; exit_code=7
```

- **거절은 예외가 아니다**: `check`의 `hold`·`fail_closed`는 정상 반환이다. 예외는 사용법·설정·입력·저장소·무결성에만.
- `except Exception: pass` 금지. 정리 중 예외는 원 예외에 `__context__`로 붙인다.
- 메시지는 한 줄 200자 이내, 제어문자 금지, 비밀 금지.


---

## 12. 보안·경로·자원

### 12.1 위협 모델 (무엇을 막는가)

| # | 위협 | 방어 |
|---|---|---|
| T1 | **판정 조작**: 임의 파일을 수집 입력으로 먹여 이벤트·비용을 부풀림 | 경로 봉인(심링크 거부·크기 상한·realpath), `source` 화이트리스트, `source_key` 해시. 수집은 `usage_events`만 쓰고 **스냅샷·판정에는 영향을 주지 않는다**(D8) |
| T2 | **원장 변조**: 과거 판정·홀드를 고쳐 "막았었다"고 만들기 | append-only 트리거 + 해시 체인 + `doctor` D11/D12 + (선택)앵커 파일 |
| T3 | **영구 동결**: 풀을 영원히 잠가 자동화를 죽임 | `expires_at` 필수(트리거·CHECK·API), 최대 7일, 자동 연장 없음 |
| T4 | **숫자 위조**: 스냅샷에 100%를 넣어 스스로 잠그기 / 0%를 넣어 잠금 해제 | 스냅샷은 **append-only**이고 `report`에 `source`·`actor`가 남는다. 0% 스냅샷은 리셋(`QPG-W008`)으로 보이므로 이력에 남는다 |
| T5 | **경로 탈출**: `--out ../../etc/...` | `--out`이 원장·설정·수집 입력과 같은 파일이면 거부(`QPG-E105`), 허용 루트 검사(선택 `QPG-E212`) |
| T6 | **터미널 주입**: 스냅샷 `note`·job 이름에 ANSI/OSC52 → 터미널 클립보드 탈취 | `jsonio.sanitize`가 모든 출력에서 `\x1b`·`\x9b`·제어문자 제거(§12.3) |
| T7 | **SQL 주입**: `--pool`·표 이름 | 화이트리스트 + 전부 `?` 바인딩(i16) |
| T8 | **비밀 유출**: 토큰·프롬프트가 원장에 | 저장 금지 필드 목록(§12.2) + 테스트가 스키마·출력에서 검사 |

### 12.2 저장 금지·리다크션

- **저장 금지**: API 키, `Authorization` 헤더, 쿠키, 세션 토큰, 프롬프트 본문, 응답 본문, 이메일 주소, 전화번호.
- **저장하는 것**: 경로(≤1024), 파일 해시, `source_key`(해시), `job`·`model`·`session`(이름), `note`(사람 메모, ≤200자), `reason`(≤500자).
- `source_ref`는 `"budgetctl:reservations:<id 앞 12자>"` 형태만(경로 전체는 `ingest_runs.path`에).
- 출력 리다크션: `jsonio.redact()`가 `(?i)(token|secret|password|api[_-]?key)\s*[:=]\s*\S+` 패턴을 `***`로 바꾼다. `--reason`·`--note`는 사용자가 쓴 그대로 두되(그게 감사 근거다) 제어문자만 제거.
- **자격증명 파일을 만들지 않는다.** 이 도구는 자격증명을 쓰지 않는다(로그인 없음). `doctor`가 "이 도구는 비밀을 저장하지 않습니다"를 CHECK로 확인할 필요는 없지만, README에 명시한다.

### 12.3 제어문자·터미널 안전 (`jsonio.sanitize`)

```python
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)")     # OSC 52 포함

def sanitize(text: str) -> str:
    return _CTRL.sub("", _OSC.sub("", text))
```

- 모든 **출력 경로**(사람용 요약·JSON 봉투·Markdown 리포트·`--out` 파일)가 이 함수를 1회 통과한다. 구현상 두 관문이다: `jsonio.write_line`(모든 stdout/stderr 줄)과 `cli._write_out`(`--out` 파일), 여기에 `emit_envelope`의 직렬화 직전 1회. 오류 `detail`은 `redact`까지 거친 뒤 출력한다(§11, 부록 H AH-05).
- `note`·`reason`은 **저장 시점**에도 제어문자를 거부한다(`QPG-E322`). 이중 방어인 이유: 원장에 들어간 제어문자는 나중 출력 경로가 늘면 다시 위험이 된다.
- **저장 검증과 출력 정리는 다른 규칙이다**: `note`·`reason`·`actor`·`job` 이름은 **저장 시점에 모든 C0 제어문자(탭 `\t`·줄바꿈 `\n` 포함)** 를 거부한다(`QPG-E322`/`E107`, 한 줄 계약 — 여러 줄 메모가 필요하면 `note`를 여러 번 쓴다). 반면 `sanitize()`는 `\n`·`\t`를 **남긴다**(Markdown 리포트·JSON 정렬에 필요). 그래서 사람용 한 줄 출력에 값을 넣을 때는 `\n`을 공백으로 접는 `one_line()`을 한 번 더 통과한다(v1.1 추가 — v1.0은 sanitize가 `\n`을 남기는데 "줄바꿈 금지"라고 적어 실제 방어가 비어 있었다).

### 12.4 경로 봉인 (`ingest.seal`)

```
0  len(str(raw)) > 1024 → QPG-E323            # 파일시스템 호출 **전**(2차 감독: ENAMETOOLONG이 E703으로 샜다)
1  p = Path(raw).expanduser()
2  if not p.is_absolute(): p = (cwd / p)
3  if p.is_symlink() and not allow_symlink: QPG-E311   # realpath **전에** 원본 p로 검사
4  real = Path(os.path.realpath(p))        # 8.3 단축명(RUNNER~1) 해소 + 정션/심링크 해소 (OSError → E308)
5  if must_exist and not real.exists(): QPG-E308
6  st = real.stat(): 디렉터리 → allow_dir 아니면 E309
                     정규 파일이 아님(FIFO·소켓·장치) → E309   # 2차 감독: FIFO에서 읽기가 영원히 블록됐다
                     st.st_size > max_bytes → E310
7  if len(str(real)) > 1024: QPG-E323
8  (쓰기 대상일 때) 허용 루트 검사 → QPG-E212
```

- **심링크 검사는 `realpath` 전에** 한다(`realpath` 후에는 `is_symlink()`가 항상 False다 — v1.0은 3단계로 적어 놓고 주석에서 "그 전에"라고 해 순서가 모순이었다. v1.1은 순서를 고쳤다).
- Windows 8.3 단축 경로(`C:\Users\RUNNER~1\...`)와 긴 경로(`\\?\`)는 `realpath`가 정규화한다. `doctor` D21이 "같은 파일이 두 경로로 보이지 않는지"를 확인한다.
- **허용 루트의 기본값(v1.1 명시)**: `--out` 같은 **쓰기 대상**은 DB·설정 파일의 부모 트리 밖이면 `--allow-outside-root` 없이는 거부한다(`QPG-E212`, 기본 **거부**). 반면 **읽기 입력**(감사 로그·headless JSONL)은 어디에나 있을 수 있으므로 기본 **허용**이다. v1.0의 "기본은 허용"은 `--out`에도 적용되는 것처럼 읽혀 플래그와 모순이었다. README에 이 구분을 한 줄로 적는다.

### 12.5 자원 상한

| 자원 | 상한 | 동작 |
|---|---|---|
| 수집 파일 크기 | 64MiB(설정 가능) | `QPG-E310` |
| 수집 줄 수 | `--limit`(기본 무제한, `budgetctl`은 `max_rows` 200,000) | 초과분은 다음 실행 |
| 스냅샷 `note` | 200자 | `QPG-E110` |
| `reason` | 8..500자 | `QPG-E107` |
| `scope_json` | 8,000자 | `QPG-E110` |
| `plan.payload_json` | 16,000자 | `QPG-E110` |
| `report` 행 수 | `report.max_rows`(200) | 잘라서 "N건 생략" 표시 |
| 체인 검증 | `verify_chain(limit=None)` 전체. `report`는 tip 100개만 | — |
| `doctor` 시간 | 10초 목표(행 10만 기준) | 넘으면 `detail`에 소요 시간 |
| 메모리 | 수집은 **스트리밍**(줄 단위). `prefix-guard` 감사 200만 줄 목표 | — |

### 12.6 원장 변조 감지

- 모든 쓰기 명령은 `append_chain`을 **같은 트랜잭션**에서 1회 부른다.
- `report`가 `chain{seq, verified}`를 항상 포함한다. `verified`는 tip 100개 재계산 결과다.
- `doctor` D12는 **전체** 재계산. 불일치면 exit 6.
- 앵커 파일(`chain_anchor_path`)이 설정되면 마지막 `seq:hash`를 파일에 쓰고, D22가 대조한다(꼬리 절단 감지).
- **복구 정책**: 체인이 끊기면 **자동 복구하지 않는다**. `qpg repair`(범위 밖) 대신 백업 복원이 정답이다. `report`는 계속 동작하되 `verified=false`와 `QPG-E601` 경고를 낸다(`check`는 무결성 실패로 막는다 — 판정이 오염된 원장 위에서 나오면 안 된다).

### 12.7 보호하지 않는 것 (정직하게)

- **스냅샷의 진실성**은 보호하지 않는다. 사람이 42%를 24%로 적으면 도구는 24%로 판정한다. append-only 이력이 유일한 대조 수단이다.
- **Anthropic의 실제 한도**를 읽지 않는다. 우리 숫자가 틀리면 판정도 틀린다.
- **다른 프로세스의 악의**는 막지 못한다(같은 계정이 DB 파일을 직접 고치면 트리거를 지울 수 있다). 체인·앵커는 **탐지**이지 방지가 아니다.
- **SQLite 한 호스트** 제약 그대로.

---

## 13. Windows / Linux 이식성

### 13.1 공통 규칙

| 항목 | 규칙 |
|---|---|
| 경로 | `pathlib.Path`만. `os.sep`·`\\` 문자열 조립 금지 |
| 파일 쓰기 | `newline="\n"` 명시(`write_text`/`open`) |
| 읽기 | `newline=""`로 열고 스스로 줄을 나눈다(`\r\n`·`\r` 허용) |
| 인코딩 | UTF-8 고정. BOM은 첫 줄에서 벗긴다 |
| 콘솔 | `ensure_utf8_stdio()` + 런처 `-X utf8` |
| 시각 | `zoneinfo` 우선. Windows tzdata 없으면 고정 오프셋 + `QPG-W017` |
| 잠금 | `busy_timeout` + 백오프 재시도. `database is locked` → `QPG-E502` |
| 종료 | `sys.exit(main())`. `os._exit` 금지 |

### 13.2 Windows에서 실제로 깨졌던 것들 (이 저장소의 CI 이력)

| 함정 | 증상 | 이 도구의 대응 | 확인 |
|---|---|---|---|
| **8.3 단축 경로** | `C:\Users\RUNNER~1\...`와 긴 경로가 **다른 문자열**이라 같은 파일을 다르게 판정 | `os.path.realpath`로 해소한 경로만 비교·저장. 테스트 `T-W02`가 `realpath` 일치를 확인 | `doctor` D21 |
| **`.py` 보조 스크립트 직접 실행** | `WinError 193`(%1 is not a valid Win32 application) | 파이썬 파일은 **항상 `sys.executable`로** 실행한다(`sys.executable, "-X", "utf8", script`). 이 도구는 보조 스크립트가 없지만 `selftest`가 임시 스크립트를 만들면 같은 규칙 | `T-W03` |
| **cp949 파이프** | 한글·`—`가 `UnicodeEncodeError`로 죽음 | `PYTHONIOENCODING=utf-8` + `reconfigure(errors="replace")` + 런처 `-X utf8` | `T-W04` |
| **CRLF 체크아웃** | 파일 바이트 해시가 달라짐 | `.gitattributes` `eol=lf`, `*.cmd`만 CRLF. 파일 쓰기 `newline="\n"` | `T-W05` |
| **NTFS 정션/심링크** | 관리자 권한 없이 만든 정션이 `is_symlink()` False | 경로 비교는 `realpath` 기준(정션은 해소된다). 심링크 거부는 realpath **전** 검사 | `T-W06` |
| **긴 경로(260자)** | `FileNotFoundError` | `\\?\` 접두를 쓰지 않고 경로 길이를 1024로 제한 + `QPG-E323` | `T-W07` |
| **`time.monotonic()` 저해상도** | 15ms 단위라 시간 예산 비교가 흔들림 | `monotonic`은 **CLI 데드라인에만** 쓰고, 판정·만료는 벽시계 초 | `T-W08` |

### 13.3 `.cmd` 런처 함정

- `%*`는 인용을 보존하지 않는다 → 경로에 공백이 있으면 깨질 수 있다. 그래서 런처는 **경로만** 다루고(`"%~dp0.."`), 나머지 인자는 그대로 넘긴다.
- `setlocal`로 환경을 격리한다(`PYTHONUTF8`·`PYTHONIOENCODING`이 셸로 새지 않게).
- `exit /b %ERRORLEVEL%`로 종료 코드를 보존한다(`check`의 exit 3/4가 cmd에서도 유지되어야 한다).
- `chcp 65001`을 부르지 않는다 — 콘솔 코드페이지를 바꾸면 부모 셸이 오염된다. UTF-8은 파이썬 쪽에서 맞춘다.

### 13.4 CI

루트 `.github/workflows/ci.yml`의 `TOOLS` 목록에 `"quota-pool-guard"`를 추가한다(부록 C.1). 각 도구는 `working-directory: quota-pool-guard`에서:

```
python -m unittest discover -s tests
python -m quota_pool_guard selftest
python -m quota_pool_guard doctor
```

`ubuntu-latest`·`windows-latest`, Python 3.12. 외부 패키지 0.


---

## 14. 테스트 계획 (`tests/`, 표준 unittest)

### 14.0 규칙

- `unittest`만. `pytest`·`freezegun`·`responses` 없음. 네트워크 0.
- 임시 디렉터리는 `tempfile.TemporaryDirectory`. **저장소 안에 파일을 만들지 않는다**.
- 시간은 `ManualClock`(주입). 환경변수 우회(`QPG_NOW`)는 `QPG_TESTING=1` + `meta.testing_clock='manual'`일 때만이며, 테스트는 **쓰지 않는다**.
- 멀티프로세스는 `tests/workers.py`의 **모듈 최상위 함수**를 `subprocess`로 부른다(`sys.executable -X utf8`).
- 각 테스트 함수 이름은 `test_<ID소문자>_<요약>`(`test_u01_parse_pct_ok`). 실패하면 ID로 문서를 찾을 수 있게 한다.
- 테스트 1개 = 계약 1개. 한 테스트에서 여러 단언은 허용하되 **같은 계약**에 속해야 한다.

### 14.1 `tests/support.py` (공개 API)

```python
def tmp_ledger(*, config: Config | None = None, clock: ManualClock | None = None) -> QpgLedger
def seeded_ledger(*, days: int = 8, start_ppm: int = 400_000, step_ppm: int = 30_000,
                  clock: ManualClock | None = None) -> QpgLedger
def cli(*args: str, env: dict | None = None, cwd: Path | None = None) -> tuple[int, str, str]
def envelope(stdout: str) -> dict
def make_config(tmp: Path, **overrides) -> Path          # qpg.json 작성
def make_budgetctl_db(path: Path, rows: list[dict]) -> None
def make_headless_jsonl(path: Path, rows: list[dict]) -> None
def make_prefix_audit(path: Path, records: list[dict]) -> None
def drop_triggers(con, table: str) -> None               # 변조 시뮬레이션 전용
def chain_rows(con) -> list[tuple]
def row_count(con, table: str) -> int
```

### 14.2 파일별 테스트 (ID별 입력·기대)

#### 14.2.1 `test_units.py` — 12

| ID | 입력 | 기대 |
|---|---|---|
| T-U01 | `parse_pct("42.5")` | `425000` |
| T-U02 | `parse_pct("0")` / `parse_pct("100")` | `0` / `1000000` |
| T-U03 | `parse_pct("0.0001")` / `parse_pct("4.25e1")` | `1` / `425000` |
| T-U04 | `parse_pct("42.55555")` | `QPG-E303` |
| T-U05 | `parse_pct("100.01")` / `parse_pct("1e3")` | `QPG-E302` 둘 다 |
| T-U06 | `parse_pct("-1")` / `parse_pct("nan")` / `parse_pct("inf")` | `QPG-E301` |
| T-U07 | `parse_pct(42)` / `parse_pct(42.5)` | `QPG-E120` / `QPG-E121` |
| T-U08 | `parse_ppm(-1)` / `parse_ppm(1_000_001)` / `parse_ppm(True)` | `QPG-E304` / `QPG-E304` / `QPG-E120` |
| T-U09 | `parse_usd_micro("120.5")` / `("1.2345678")` / `("1000001")` | `120500000` / `QPG-E303` / `QPG-E305` |
| T-U10 | `format_pct(425000)` / `(1)` / `(999999)` / `(425000, places=0)` | `"42.50%"` / `"0.00%"` / `"100.00%"` / `"43%"` |
| T-U11 | `remaining_ppm(0/425000/1000000)` / `mul_ppm(200000, 1110000)` | `1000000/575000/0` / `222000` |
| T-U12 | `rate_per_day_ppm(60000, 86400)` / `(30000, 43200)` / `(1, 0)` | `60000` / `60000` / `ValueError` |

#### 14.2.2 `test_timeutil.py` — 13

| ID | 입력 | 기대 |
|---|---|---|
| T-T01 | `day_start(2026-12-14 03:10 KST, Asia/Seoul)` | `2026-12-13T15:00:00Z`의 epoch |
| T-T02 | `day_start(2026-12-31 23:59 KST)` | `2026-12-31T15:00:00Z`(월말 유지) |
| T-T03 | `next_day(2026-01-31, Asia/Seoul)` | 2월 1일 자정(달력 산술, `+86400` 아님) |
| T-T04 | `day_start` 두 날의 차이, `America/New_York` 2026-03-08(DST 시작) | `82800`초(23시간) |
| T-T05 | `iso_parse("2026-12-14T03:10:42Z")` / `("…+09:00")` | 같은 epoch |
| T-T06 | `iso_parse("2026-12-14T03:10:42")` (오프셋 없음) | `display_tz` 해석 |
| T-T07 | `iso_parse("2026-12-14")` | 그 날 00:00(`display_tz`) |
| T-T08 | `iso_parse("garbage")` / `iso_parse("")` | `QPG-E306` |
| T-T09 | `iso_z(1797217842)` | `"2026-12-14T03:10:42Z"`(UTC) 형식 일치 |
| T-T10 | `is_reset(prev=500000, cur=120000)` / `(prev=100, cur=100)` | `True` / `False` |
| T-T11 | `tz_for("Asia/Seoul")` / `tz_for("Nowhere/City")` + offset 없음 | `ZoneInfo` / 시스템 로컬 + `QPG-W017` |
| T-T12 | 델타가 자정을 걸칠 때 `day_start(t2)` 귀속 | 끝점의 날 버킷 |
| T-T13 | `tz_for("Nowhere/City")` + `utc_offset_minutes=null` | `QPG-E211` |

#### 14.2.3 `test_config.py` — 17

| ID | 입력 | 기대 |
|---|---|---|
| T-C01 | 설정 파일 없음 | 기본값으로 로드, 경고 없음 |
| T-C02 | `--config /nope.json` | `QPG-E201` |
| T-C03 | `{"version":1,` (깨진 JSON) | `QPG-E202` |
| T-C04 | `{"version":1,"nope":1}` | `QPG-E203` |
| T-C05 | `{"version":1,"busy_timeout_ms":"5000"}` | `QPG-E204` |
| T-C06 | `{"version":1,"pools":{"cc-headless":{"enabled":1}}}` | `QPG-E204`(bool 아님) |
| T-C07 | `snapshot_max_age_sec: 10` | `QPG-E205` |
| T-C08 | `guarded < tight` | `QPG-E209` |
| T-C09 | 가중치 합 1,100,000 | `QPG-E210` |
| T-C10 | `"version": 2` | `QPG-E213` |
| T-C11 | routine `{pool:"duet-brief", tool:"cc-headless"}` | `QPG-E207` |
| T-C12 | 같은 `id` 두 번 | `QPG-E208` |
| T-C13 | `db_path: "data/q.db"`, 설정이 `/tmp/x/qpg.json` | `/tmp/x/data/q.db` |
| T-C14 | `--db A`, `QPG_DB=B`, 설정 `C` | `A` (그리고 `--db` 없으면 `B`, 둘 다 없으면 `C`) |
| T-C15 | `priority` 1,1,2,3(중복) | `QPG-E214` |
| T-C16 | `cc-headless.reserve_ppm=1000` | `QPG-E215` |
| T-C17 | 선택 키 누락(`policy.hobble_factor_ppm` 없음) | 기본값 적용 + `QPG-W016` |

#### 14.2.4 `test_schema.py` — 13

| ID | 입력 | 기대 |
|---|---|---|
| T-S01 | `init` 후 표 목록 | 14개(§5.3 목록과 집합 일치) |
| T-S02 | 뷰 목록 | 7개 |
| T-S03 | 트리거 목록 | 58개(이름 집합까지 §5.3과 일치) |
| T-S04 | 명시 인덱스 | 14개 이름 집합 일치 |
| T-S05 | `SCHEMA_SQL` vs `CORE_STATEMENTS` | `";\n".join` 파생값과 **문자열 동일** |
| T-S06 | `PRAGMA application_id` / `user_version` | `0x51504731` / `1` |
| T-S07 | `PRAGMA journal_mode` | `wal` |
| T-S08 | `pools` 행 | 4개, 가중치 400000/300000/200000/100000 |
| T-S09 | `chain` 첫 행 | `seq=1`, `prev_hash=''`, `kind='init'` |
| T-S10 | `meta` | `created_at`·`policy_version`·`schema` 존재 |
| T-S11 | DDL 두 번 적용 | `IntegrityError` 없음(`IF NOT EXISTS`) |
| T-S12 | DDL 정적 스캔 | `REAL`·`NUMERIC`·`FLOAT` 토큰 0개 |
| T-S13 | `sqlite_master`의 모든 `INTEGER` 열 정의 | 64열 전부 `typeof(` CHECK 포함(정적 스캔) |

#### 14.2.5 `test_triggers.py` — 25

| ID | 입력 | 기대 |
|---|---|---|
| T-G01 | `UPDATE snapshots SET weekly_used_ppm=1` | `IntegrityError` |
| T-G02 | `DELETE FROM snapshots` | `IntegrityError` |
| T-G03 | `INSERT OR REPLACE` 같은 `snapshot_id` | `IntegrityError`, 행 수 1 유지 |
| T-G04 | `INSERT OR REPLACE` 같은 `decision_id` | `IntegrityError` |
| T-G05 | `INSERT OR REPLACE` 같은 `hold_id` | `IntegrityError` |
| T-G06 | `INSERT OR REPLACE` 같은 `event_id` | `IntegrityError` |
| T-G07 | `INSERT OR REPLACE` 같은 `anomaly_id` | `IntegrityError` |
| T-G08 | `INSERT OR REPLACE` 같은 `plan_id` | `IntegrityError` |
| T-G09 | `INSERT OR REPLACE` 같은 `(plan_id, pool)` | `IntegrityError` |
| T-G10 | `INSERT OR REPLACE` 같은 `release_id` | `IntegrityError` |
| T-G11 | `UPDATE chain` / `DELETE FROM chain` | 둘 다 `IntegrityError` |
| T-G12 | `chain` seq 1 다음 5 삽입 | `IntegrityError`(구멍) |
| T-G13 | `chain` seq 2, `prev_hash` 틀림 | `IntegrityError` |
| T-G14 | `UPDATE immutability_guard` / `DELETE` | 둘 다 `IntegrityError` |
| T-G15 | `holds` `expires_at=NULL` | `IntegrityError` |
| T-G16 | `holds` `expires_at == created_at` | `IntegrityError` |
| T-G17 | `holds` 8일(691200s) | `IntegrityError` |
| T-G18 | `decisions` `verdict='hold'`, `expires_at=NULL` | `IntegrityError` |
| T-G19 | `decisions` `fail_closed` + `rule='QPG-R01'` | `IntegrityError` |
| T-G20 | `INSERT OR IGNORE` 같은 `event_id`(가드 행 존재) | `IntegrityError`(ABORT) — **`IGNORE`를 쓰면 안 되는 이유** |
| T-G21 | `PRAGMA recursive_triggers=0` vs `1` | T-G01~G03 결과 동일 |
| T-G22 | `anomalies` `severity='critical'`, `ratio_ppm=2500000` | `IntegrityError` |
| T-G23 | `snapshots.weekly_used_ppm=4242.5` · `captured_at=100.7` · `usage_events.cost_nano=7.5` · `pools` UPDATE `weight_ppm=30.5` | 네 건 모두 `IntegrityError`(열 수준 typeof CHECK) |
| T-G24 | 보조 유니크 키 `INSERT OR REPLACE` 4종(`origin_sha256`·`(source,source_key)`·`(window_kind,day_start)`·`chain.hash`) × `recursive_triggers` 0/1 | 8회 전부 `IntegrityError`, 원본 행 보존(§5.4) |
| T-G25 | `pools` INSERT/UPDATE로 `cc-headless.reserve_ppm=1` | `IntegrityError` |

#### 14.2.6 `test_store.py` — 15

| ID | 입력 | 기대 |
|---|---|---|
| T-D01 | 없는 파일 `connect(create=False)` | `QPG-E501`(파일 생성 안 함) |
| T-D02 | `connect(create=True)` → `init` | 파일 생성, 헤더 정상 |
| T-D03 | `app_id=0, uv=1` 가짜 DB | `QPG-E503` |
| T-D04 | `uv=2` | `QPG-E504` |
| T-D05 | `app_id=0, uv=0`, 표 없음 | `QPG-E505`(init 필요) |
| T-D06 | 텍스트 파일을 DB로 | `QPG-E506` |
| T-D07 | `read_only=True`에서 `transaction` | `QPG-E508` |
| T-D08 | 다른 연결이 `BEGIN IMMEDIATE` 점유, `busy_timeout=100ms` | 재시도 후 `QPG-E502` |
| T-D09 | `transaction` 안에서 예외 | 롤백(행 수 불변), 원 예외 전파 |
| T-D10 | `fn` 안에서 `con.execute("BEGIN")` | `QPG-E702` |
| T-D11 | `append_chain` 2회 | seq 2, `prev_hash` == 1행 hash, hash 재계산 일치 |
| T-D12 | 복사본에서 트리거 제거 후 `chain` 1행 hash 변조 → `verify_chain` | `(False, first_bad_seq=1)` |
| T-D13 | `connect(<디렉터리>)` | `QPG-E507` |
| T-D14 | `sqlite3.OperationalError("disk I/O error")` 주입 | `QPG-E509`(매핑 표) |
| T-D15 | `sqlite3.OperationalError("no such table: x")` 주입 | `QPG-E500` |

#### 14.2.7 `test_snapshot.py` — 19

| ID | 입력 | 기대 |
|---|---|---|
| T-N01 | `snapshot --weekly 42.5` | 행 1, `weekly_used_ppm=425000`, chain +1 |
| T-N02 | 같은 입력 두 번 | 두 번째 `deduplicated=true`, 행 1, chain 불변 |
| T-N03 | 값 같고 `--note` 다름 | `deduplicated=true`(note는 origin 제외) |
| T-N04 | `--session 12`만 | 행 1, `weekly=NULL` |
| T-N05 | 아무 창 값 없음 | `QPG-E113` |
| T-N06 | `--weekly 42.5 --weekly-ppm 425000` | `QPG-E112` |
| T-N07 | `--at`로 이전 시각 입력(최신보다 이름) | 저장 + `QPG-W001` |
| T-N08 | `--at` 1시간 미래 | 저장 + `QPG-W018` |
| T-N09 | `--at` 2일 미래 | `QPG-E307` |
| T-N10 | `--promo-credit-usd 120.5 --plan-limit-usd 500` | `120500000` / `500000000` micro |
| T-N11 | `--note` 201자 | `QPG-E110` |
| T-N12 | `--note "a\x1b[31mb"` | `QPG-E322` |
| T-N13 | 두 스냅샷(이른 값이 나중 입력) → `latest_weekly` | `captured_at` 최대인 행 |
| T-N14 | `weekly=NULL`인 행이 최신 → `latest_weekly` | 그 행을 **건너뛰고** 마지막 주간 값 |
| T-N15 | `snapshot --list --limit 2` | 2건, 최신순 |
| T-N16 | dedupe 2회 후 chain seq | 변화 없음 |
| T-N17 | `--source bogus` | `QPG-E105` |
| T-N18 | `--weekly 100` | `remaining_ppm=0` |
| T-N19 | `quota.weekly_nano` 설정 + budgetctl 수집 → `pool_usage` | 비용이 ppm으로 환산되고 `QPG-W007` |

#### 14.2.8 `test_ingest.py` — 25

| ID | 입력 | 기대 |
|---|---|---|
| T-I01 | `budgetctl` DB 3행(`settled` 2, `reserved` 1) | 이벤트 3 |
| T-I02 | `state='void'` 1행 포함 | 그 행 제외 |
| T-I03 | `actual_nano=7` vs `est_nano=5` | `cost_nano=7` |
| T-I04 | `started_at=1797217842.7` | `at=1797217843`(int(round(x))) |
| T-I05 | `application_id` 다름 | `QPG-E314`, 쓰기 0 |
| T-I06 | `reservations` 표 없음 | `QPG-E315` |
| T-I07 | headless 1줄 `{"total_cost_usd":0.0042}` | `cost_nano=4200000` |
| T-I08 | `prefix text {"total_cost_usd":"0.01"} suffix` | 마지막 JSON 객체 사용, `10000000` nano |
| T-I09 | headless 줄에 `total_cost_usd` 없음 | skip + `QPG-W014` |
| T-I10 | 모든 줄에 없음(2줄 이상) | `QPG-E316` |
| T-I11 | `usage.inputTokens=100, outputTokens=5` | 별칭 해석 성공 |
| T-I12 | 같은 파일 두 번 | 두 번째 `accepted=0`, `events_skipped_duplicate=3`, `QPG-W013` |
| T-I13 | prefix 감사 `run`/`request`/`session`/`run_end` | `session`만 이벤트(1건) |
| T-I14 | `session` 레코드 `lost=1200` | `lost_tokens=1200` |
| T-I15 | 손상 줄 9개 → 통과 / 11개 | 9: `skipped=9` + `QPG-W014` / 11: `QPG-E318` |
| T-I16 | 경로 없음 / 디렉터리(budgetctl) / 심링크 / 65MiB | `E308` / `E309` / `E311` / `E310` |
| T-I17 | 10줄 중 3줄 파싱 실패(30% > 10%) | `QPG-E321`, 이벤트 0(전부 롤백) |
| T-I18 | `--dry-run` | 이벤트 0, `ingest_runs` 0 |
| T-I19 | routine `job_id` 매칭 / 같은 모델 두 풀 | 귀속 성공 / `NULL` + `QPG-W022` |
| T-I20 | cron-guard 어댑터 | jobs 목록 반환, 어떤 표도 쓰지 않음 |
| T-I21 | prefix `request` 레코드(`model`·`ts`·`seq`·`usage`·`cause`·`lost`) | 이벤트 1, `model`·`at` 채워짐, `lost_tokens` 일치 |
| T-I22 | prefix `session` 레코드만 있는 파일 | 이벤트 0(`session`은 집계 — §7.4 v1.1 정정) |
| T-I23 | 같은 초의 `request` 두 건(`seq` 다름) | 이벤트 2(멱등키 충돌 0) |
| T-I24 | 0줄 파일 | `accepted=0`, `QPG-W015`, exit 0 |
| T-I25 | `ingest.budgetctl.enabled=true` + 경로 없음 | 그 입력 skip + `QPG-W021`(판정은 계속) |

#### 14.2.9 `test_burn.py` — 21

| ID | 입력 | 기대 |
|---|---|---|
| T-B01 | 스냅샷 2개(+30000ppm/24h) | 델타 30000 |
| T-B02 | 23:00 → 01:00 델타 | 끝점(다음 날) 버킷 |
| T-B03 | 500000 → 120000 | 리셋 1, 델타 없음 |
| T-B04 | 데이터 2일, `min_days=3` | `baseline=None`, `QPG-W005` |
| T-B05 | 6일 합 155000 | 기저 `25833`(half-up) |
| T-B06 | `day=67000`, `baseline=25833` | spike, `severity=warning` |
| T-B07 | `day=90000`, `baseline=28000` | spike, `critical`(3.2배) |
| T-B08 | `day=38000`, `baseline=25833`(1.47배) | spike 아님 |
| T-B09 | `baseline=0` | spike 아님, `ratio=0` |
| T-B10 | remaining 359000, burn 25833 | `days_left_x1000=13894`, `exhaustion_at≈now+1200690` |
| T-B11 | burn 0 | `(None, None)` |
| T-B12 | 48시간 간격 델타 | 하루 버킷 1개, `span_sec=172800` |
| T-B13 | 같은 날 두 쌍(10000+20000) | 그 날 30000 |
| T-B14 | `last24h` | 24시간 안의 델타 합 |
| T-B15 | 리셋 후 다음 델타 5000 | `resets=1`, 델타 5000 |
| T-B16 | 같은 `captured_at` 두 행 | `snapshot_id` 순서로 정렬(결정적) |
| T-B17 | 스냅샷 1개로 `burn` | `QPG-E405` |
| T-B18 | `burn` 전후 행 수 | 모든 표 불변(읽기 전용) |
| T-B19 | 8일 픽스처 | points가 날짜 오름차순 |
| T-B20 | `--days 3` | 3일 창만 계산 |
| T-B21 | `cost_nano` 두 건의 합이 2**63−1 초과 | `QPG-E603`(SUM 오버플로 매핑) |

#### 14.2.10 `test_policy.py` — 20

| ID | 입력 | 기대 |
|---|---|---|
| T-P01 | rem 300000/299999/150000/149999/50000/49999 | normal/guarded/guarded/tight/tight/critical |
| T-P02 | rem `None` | `unknown` |
| T-P03 | session 799999/800000/949999/950000 | ok/high/high/critical |
| T-P04 | session ok, 4사다리 × 4풀 | §6.4 표의 action 일치 |
| T-P05 | guarded, duet-brief | `('throttle', None)` |
| T-P06 | 모든 사다리 × cc-interactive(session ok) | `allow` |
| T-P07 | `anomaly_critical=True`, duet-brief | `('hold','QPG-R09')` |
| T-P08 | weekly `None` | `fail_closed_no_snapshot` |
| T-P09 | age 21601, `allow_stale=False` / `True` | fail_closed / verdict 진행 + `W003` |
| T-P10 | 활성 홀드 존재, duet-routine | `('hold','QPG-R07')`, `expires_at==hold.expires_at` |
| T-P11 | `pool_enabled=False` | `('hold','QPG-R08')` |
| T-P12 | budget 60000, used 55000, est 5000 | allow |
| T-P13 | budget 60000, used 55000, est 5001 | `('hold','QPG-R06')` |
| T-P14 | `weekly_reset_at` 알려짐 + R06 | `expires_at == weekly_reset_at` |
| T-P15 | est 생략 | 풀별 `est_ppm_default` 적용 |
| T-P16 | `est_ppm=100001` | `QPG-E409` |
| T-P17 | 사유 2개 이상 | `reasons` 순서 고정(사다리 → 세션 → 예산) |
| T-P18 | warnings 중복 | 정렬·중복 제거 |
| T-P19 | session 950000, `duet-routine`/`duet-brief` | `('hold','QPG-R05')` |
| T-P20 | `quota.weekly_nano=None` 상태에서 `cost_to_ppm` | `QPG-E206` |

#### 14.2.11 `test_plan.py` — 16

| ID | 입력 | 기대 |
|---|---|---|
| T-L01 | R=1,000,000 normal | 400000/300000/200000/100000, 합 1,000,000 |
| T-L02 | R=250,000 guarded | 150000/75000/25000/0 |
| T-L03 | R=120,000 tight | 84000/36000/0/0 |
| T-L04 | R=40,000 critical | 40000/0/0/0 |
| T-L05 | R=300,000(경계) | normal 배분(120000/90000/60000/30000) |
| T-L06 | R=299,999 guarded | 179999/90000/30000/0 |
| T-L07 | R=299,999 normal | 120000/90000/60000/29999(trim) |
| T-L08 | duet-brief 비활성 R=500,000 | 250000/187500/0/62500 |
| T-L09 | 모든 행 | `floor <= budget <= cap`, factor 0이면 budget 0 |
| T-L10 | 주간 스냅샷 없음 | `QPG-E401` |
| T-L11 | `--horizon-days 0` / `15` | `QPG-E408` |
| T-L12 | `--dry-run` | 표·체인 쓰기 0, `plan_id == "0"*32` |
| T-L13 | `allocations` UPDATE 시도 | `IntegrityError` |
| T-L14 | `latest_plan(max_age_sec=3600)` 후 새 스냅샷 | 다음 check가 새 계획 생성 |
| T-L15 | 최신 주간 스냅샷이 `snapshot_max_age_sec` 초과 | `QPG-E402`(exit 4, 계획 미생성) |
| T-L16 | R=300005 normal | `120002/90002/60001/30000`(trim −1), 합 == R |

#### 14.2.12 `test_check.py` — 25

| ID | 입력 | 기대 |
|---|---|---|
| T-K01 | 정상 스냅샷·계획, duet-routine, normal | `allow`, rule `allow_ok`, exit 0 |
| T-K02 | 계획 없음(쓰기 허용) | 계획 생성 후 판정, `plan_id != None` |
| T-K03 | 계획 없음 + `--no-write` | `fail_closed_no_plan`, exit 4, 행 수 불변 |
| T-K04 | rem 299999, duet-routine | `hold` `QPG-R01`, exit 3 |
| T-K05 | rem 149999, duet-brief | `hold` `QPG-R02` |
| T-K06 | rem 49999, cc-headless | `hold` `QPG-R03` |
| T-K07 | rem 49999, cc-interactive | `allow` `QPG-R10` + `W020` |
| T-K08 | session 800000, 3풀 | `hold` `QPG-R04` |
| T-K09 | session 950000, cc-interactive | `allow` `QPG-R10` |
| T-K10 | 명시 동결, 그 풀 | `hold` `QPG-R07`, `expires_at` == 홀드 만료 |
| T-K11 | 풀 비활성 | `hold` `QPG-R08` |
| T-K12 | est > headroom | `hold` `QPG-R06` |
| T-K13 | est == headroom | `allow` |
| T-K14 | 스냅샷 6h1s 전 | `fail_closed_stale_weekly`, exit 4 |
| T-K15 | 같은 상황 `--allow-stale` | allow + `W003` |
| T-K16 | 주간만 있고 세션 없음 | `W004` **없음** |
| T-K17 | 세션 2시간 전 | `W004`, 세션 축 생략 |
| T-K18 | `pool_used=None` | `W006`, `headroom == budget` |
| T-K19 | `check` 2회 | `decisions` 2행(append) |
| T-K20 | hold 판정 | `expires_at > at` 저장 |
| T-K21 | `--json` | 봉투 키 `schema/ok/command/at/data/error/warnings` |
| T-K22 | allow/hold/fail_closed | exit 0/3/4 |
| T-K23 | 이상 critical + duet-brief | `hold` `QPG-R09` |
| T-K24 | 판정 1건 | `weekly`/`session`/`pool` 수치가 스냅샷·계획과 일치 |
| T-K25 | 세션 값이 이전 스냅샷보다 작음 | 세션 축 리셋 `QPG-W009`, 판정은 계속 |

#### 14.2.13 `test_freeze.py` — 19

| ID | 입력 | 기대 |
|---|---|---|
| T-F01 | `freeze --pool duet-routine --reason 8자` | `expires_at - created_at == 7200`(기본 120분) |
| T-F02 | `--minutes 240` | 14400초 |
| T-F03 | `--until` ISO | 그 시각 |
| T-F04 | `--minutes` + `--until` | `QPG-E108` |
| T-F05 | `--reason "짧다"`(2자) | `QPG-E107` |
| T-F06 | `--minutes 0` / `10081` | `QPG-E106` |
| T-F07 | 라이브러리 `Hold(expires_at=None)` 유사 입력 | `IntegrityError`(트리거) |
| T-F08 | `--dry-run` | `holds`·`freeze_effects`·`chain` 불변 |
| T-F09 | 같은 풀 두 번 freeze | 두 번째 `QPG-W011`, 같은 `hold_id`, 행 1 |
| T-F10 | duet routine 1 + cron-guard job 1 | effects 2, 명령 문자열 정확 일치 |
| T-F11 | `--with-breaker claude-api` | `circuit-guard ... trip claude-api --reason "QPG hold …"` 1줄 추가 |
| T-F12 | cron job이 원장에 없음 | `QPG-W019`, disable 줄 없음 |
| T-F13 | `unfreeze --hold` | `releases` 1행, `enable` 체크리스트 |
| T-F14 | 같은 홀드 두 번 unfreeze | 두 번째 `QPG-W012`, releases 1행 |
| T-F15 | 만료된 홀드 unfreeze | `QPG-W010`, releases 0 |
| T-F16 | `unfreeze --all` | 유효 홀드 전부 해제 |
| T-F17 | `journal` | 3줄, `step`/`intent`/`complete` 순서 |
| T-F18 | `scope_json` 저장 후 변경 시도 | `IntegrityError`(append-only) |
| T-F19 | `unfreeze` 선택자 없음 / `--pool`+`--all` | `QPG-E103` / `QPG-E104` |

#### 14.2.14 `test_anomaly.py` — 14

| ID | 입력 | 기대 |
|---|---|---|
| T-A01 | 이벤트 아무것도 없음 | 후보 5개 반환(모두 낮은 점수) |
| T-A02 | duet-brief 비용이 전체 60% | `brief_checkin` 점수 80 |
| T-A03 | 이벤트당 비용 2.5배 | `model_effort` 80 |
| T-A04 | `lost/(input+lost)=35%` | `long_context` 80 |
| T-A05 | breaker open | `retry_storm` 70 |
| T-A06 | 모든 점수 < 20 | `top_cause='unknown'`, `confidence='low'` |
| T-A07 | 이벤트 25건 + 직전 3일 | `confidence='high'` |
| T-A08 | 같은 날 두 번 `detect_anomaly(record=True)` | `anomalies` 1행 |
| T-A09 | ratio 3.2배 | `severity='critical'` |
| T-A10 | 오늘만 급증(어제는 보통) | 이상 없음(어제 기준) |
| T-A11 | 데이터 2일 | `baseline=None`, `QPG-W005`, 이상 없음 |
| T-A12 | `causes` 순서 | 점수 내림차순, 동점은 ①→⑤ |
| T-A13 | `record=True` | `chain` +1 |
| T-A14 | 저장된 이상 | `top_cause`가 `causes[0].cause`와 일치 |

#### 14.2.15 `test_report.py` — 10

| ID | 입력 | 기대 |
|---|---|---|
| T-R01 | `report` md | `## 1.`~`## 9.` 절 9개 존재 |
| T-R02 | `report --json` | §9.2 키 집합 일치 |
| T-R03 | 스냅샷 없음 | 절은 있고 `- 없음` |
| T-R04 | `--since 24h` | 이상·수집이 24시간 내만 |
| T-R05 | `--out r.md` | 파일 쓰기, LF만(`b"\r\n" not in data`) |
| T-R06 | `--out` == `--db` 경로 | `QPG-E105` |
| T-R07 | `report` 전후 행 수 | 불변(읽기 전용) |
| T-R08 | 체인 정상 | `chain.verified == True` |
| T-R09 | `pools` 배열 | 4행, 각 `budget/used/headroom` 키 |
| T-R10 | 300 이상 항목, `max_rows=200` | 200행 + "100건 생략" 표시 |

#### 14.2.16 `test_cli.py` — 23

| ID | 입력 | 기대 |
|---|---|---|
| T-X01 | `--version` | `quota-pool-guard 0.1.0`, exit 0 |
| T-X02 | 명령 없음 | exit 1, `QPG-E102` |
| T-X03 | `qpg nope` | exit 1, `QPG-E102` |
| T-X04 | `qpg check --nope` | exit 1, `QPG-E101` |
| T-X05 | `--json check ...` | `schema == "qpg-cli/1"` |
| T-X06 | 사람용 `check` | `HOLD`/`ALLOW`/`FAIL-CLOSED` 첫 줄 |
| T-X07 | 오류 `--json` | `error.code`/`error.hint` 존재 |
| T-X08 | `snapshot --weekly 1 --ingest headless` | `QPG-E114` |
| T-X09 | `snapshot --list --weekly 1` | `QPG-E116` |
| T-X10 | `check --est-ppm 1 --est-pct 1` | `QPG-E112` |
| T-X11 | `report --format xml` | `QPG-E109` |
| T-X12 | `KeyboardInterrupt` 주입 | exit 130, `QPG-E704` 봉투 |
| T-X13 | `bin/quota-pool-guard check ...` 서브프로세스 | 종료 코드 3 보존 |
| T-X14 | `--actor A` / `QPG_ACTOR=B` | `A` / `B` |
| T-X15 | `--db`/`QPG_DB` | 우선순위대로 선택 |
| T-X16 | 깨진 설정 + `doctor` | 디스패치됨, D02 FAIL |
| T-X17 | 깨진 설정 + `selftest` | 정상 실행(설정 무시) |
| T-X18 | `--deadline 0` 긴 수집 | `QPG-E705` exit 2 |
| T-X19 | 경고 3종 | `warnings` 정렬·중복 제거 |
| T-X20 | `--json` stdout | 정확히 1줄, 파싱 성공 |
| T-X21 | `snapshot --ingest bogus` | `QPG-E115` |
| T-X22 | handler가 `RuntimeError`를 던짐 | `QPG-E703`, exit 2 |
| T-X23 | `errors.ERROR_TABLE` 정적 검사 | 코드 중복 0, 블록 규약 위반 0, §11 표와 키 집합 일치(82/22) |

#### 14.2.17 `test_doctor_selftest.py` — 16

| ID | 입력 | 기대 |
|---|---|---|
| T-H01 | 새 원장 `doctor` | FAIL 0, WARN 1(스냅샷이 없어 D20 WARN), exit 1 |
| T-H02 | app_id 다른 DB | D04 FAIL, exit 6 |
| T-H03 | 트리거 1개 삭제 | D09 FAIL |
| T-H04 | 정상 원장 D11 | `ok` |
| T-H05 | `snapshots_no_update` 삭제 후 D11 | FAIL(`QPG-E604`) |
| T-H06 | 트리거 제거 후 만료 없는 홀드 삽입 | D13 FAIL |
| T-H07 | 가중치 합 90% | D17 WARN |
| T-H08 | 스냅샷 7시간 전 | D20 WARN, exit 1 |
| T-H09 | D04+D09 동시 | exit 6 |
| T-H10 | `selftest` | 12 케이스 pass, exit 0 |
| T-H11 | `selftest --keep` | 임시 경로 출력 |
| T-H12 | selftest에 실패 주입(가드 제거) | exit 7 |
| T-H13 | 트리거 제거 후 `releases` 중복 2행 | D14 FAIL, `QPG-E606` |
| T-H14 | `immutability_guard` 행 1개 삭제 | D11 FAIL, `QPG-E607` |
| T-H15 | 트리거 제거 후 FK 위반 행 삽입 | D15 FAIL, `QPG-E608` |
| T-H16 | D01 FAIL(파이썬 버전 시뮬레이션) | `QPG-E609`, exit 6 |

#### 14.2.18 `test_portability.py` — 14

| ID | 입력 | 기대 |
|---|---|---|
| T-W01 | `--out` 파일 | `\r\n` 0개 |
| T-W02 | 8.3 경로와 긴 경로가 같은 파일 | `realpath` 결과 동일(Windows만, POSIX는 skip 사유 출력) |
| T-W03 | `selftest` 임시 스크립트 실행 | `sys.executable` 사용(`argv[0]`가 파이썬) |
| T-W04 | `cp949` 부모에서 `--json` 출력 | 깨지지 않음(`ensure_ascii=False` + reconfigure) |
| T-W05 | `.gitattributes` | `*.cmd text eol=crlf`, `* text=auto eol=lf` |
| T-W06 | 정션/심링크 경로 `seal` | 해소된 실제 경로 반환 / 심링크는 `E311` |
| T-W07 | 300자 경로 | `QPG-E323`(또는 정상 처리) — 두 OS 동일 동작 |
| T-W08 | 정적 grep: `time.monotonic` | `cli.py` 1곳만 |
| T-W09 | 정적 grep: `os.sep`·`"\\\\"` 경로 조립 | 0건 |
| T-W10 | 정적 grep: `time.time` | `clock.py`만 |
| T-W11 | 정적 grep: `urllib`, `socket`, `requests`, `http.client` | 0건 |
| T-W12 | 정적 grep: `\bassert\b` | 0건 |
| T-W13 | 정적 grep: `write_text`·`open(...,"w")` | 전부 `newline="\n"` |
| T-W14 | 풀 이름 대소문자 | `Pool.parse("CC-Interactive")` → `QPG-E111`(소문자 고정) |

#### 14.2.19 `test_hardening.py` — 21

| ID | 입력 | 기대 |
|---|---|---|
| T-Z01 | `--pool "x'; DROP TABLE pools; --"` | `QPG-E111`, 표 존재 |
| T-Z02 | job 이름에 `\x1b[2J` / `"x\nHOLD  가짜"` | 출력에 ESC 0개 / 사람용 한 줄 출력에서 `\n`이 공백으로 접힘(`one_line`) |
| T-Z03 | note에 OSC52(`\x1b]52;c;...`) | `QPG-E322` |
| T-Z04 | note 200자/201자 | 성공/`QPG-E110` |
| T-Z05 | reason에 `\x07` | `QPG-E107` |
| T-Z06 | 심링크 감사 로그 | `QPG-E311` |
| T-Z07 | `--out` = 수집 입력 경로 | `QPG-E105` |
| T-Z08 | 64MiB+1 파일 | `QPG-E310` |
| T-Z09 | 중복 스냅샷 2회 | chain seq 불변 |
| T-Z10 | 체인 1행 변조(복사본, 트리거 제거) | `doctor` exit 6, `QPG-E601` |
| T-Z11 | `INSERT OR REPLACE` 공격 | `IntegrityError`, 원본 보존 |
| T-Z12 | 유효 홀드에 더 긴 freeze | 기존 홀드 유지(연장 없음), `W011` |
| T-Z13 | unfreeze reason 3자 | `QPG-E107` |
| T-Z14 | `--weekly-ppm 1000001` | `QPG-E304` |
| T-Z15 | `--est-ppm 200000` | `QPG-E409` |
| T-Z16 | headless `total_cost_usd=-1` | skip + `W014`(이벤트 0) |
| T-Z17 | 비UTF8 바이트 파일 | `QPG-E312` |
| T-Z18 | 설정에 `NaN` | `QPG-E202` |
| T-Z19 | 8,001자 `scope_json` 유발 | `QPG-E110` |
| T-Z20 | 오류 메시지·`--reason`에 `token=abc123`·프롬프트 문장 | 메시지에 프롬프트 0 / `jsonio.redact`가 `token=***`로 치환 |
| T-Z21 | `--out ../outside/report.md`(DB 트리 밖, `--allow-outside-root` 없음) | `QPG-E212` |

#### 14.2.20 `test_concurrency.py` — 10

| ID | 입력 | 기대 |
|---|---|---|
| T-Q01 | 워커 2개가 같은 스냅샷 동시 입력 | 행 1, dedupe 1건 |
| T-Q02 | 워커 2개가 같은 풀 동시 freeze | `holds` 1행, 나머지 `W011` |
| T-Q03 | freeze와 check 동시 | 둘 다 성공, 체인 연속, 판정 결과는 둘 중 하나 |
| T-Q04 | 워커 4개 check 동시 | `decisions` 4행, `decision_id` 중복 0 |
| T-Q05 | 장시간 `BEGIN IMMEDIATE` 점유 | 상대는 `QPG-E502`(손상 0) |
| T-Q06 | 쓰기 중 다른 연결 읽기(WAL) | 마지막 커밋 상태 보임 |
| T-Q07 | 50회 동시 `append_chain` | seq 1..N 연속, 불일치 0 |
| T-Q08 | plan 2개 동시 | 2행, `latest_plan`이 결정적(created_at 최대) |
| T-Q09 | 같은 파일 ingest 동시 2 | 이벤트 중복 0 |
| T-Q10 | doctor와 쓰기 동시 | doctor가 exit 0/1(손상 보고 없음) |

#### 14.2.21 `test_audit_hardening.py` — 12 (2차 감독 회귀)

| ID | 입력 | 기대 |
|---|---|---|
| T-AH01 | `build_release(..., disable_breaker="claude-api")` | `circuit-guard --db … reset claude-api` — `--reason` 없음 |
| T-AH02 | `journal_lines(hold)` | 4줄, 첫 줄 `run-journal start … --steps …` |
| T-AH03 | `build(hold, cc-headless binding)` | `quota-pool-guard check --pool cc-headless …`(`qpg` 아님) |
| T-AH04 | `seal(<FIFO>)` | `QPG-E309` (읽기 블록 없음) |
| T-AH05 | `seal(/dev/null)` | `QPG-E309` |
| T-AH06 | `seal(<1040자 경로>)` | `QPG-E323` (`E703` 아님) |
| T-AH07 | `seal(<정규 파일>)` | realpath 그대로 |
| T-AH08 | `write_line("a\x1b[2Jb\x07c")` | `"abc\n"`(C0·ANSI 제거) |
| T-AH09 | `--json init --config <…/api_key=sk-…/qpg.json>` | 봉투 `error.detail`에 `api_key=***`, 원문 없음 |
| T-AH10 | 사람용 오류 출력에 ESC 섞인 경로 | stderr에 `\x1b` 없음 |
| T-AH11 | `cli._write_out(<ESC 포함 텍스트>)` | 파일에 ESC 없음 |
| T-AH12 | 1분 홀드 후 10분 뒤 `report` | 활성 홀드 0 + `QPG-W010` |

**테스트 합계: 360** (파일 21). brief의 "220개 이상"을 넘고, v1.1 감사(T-G23/G24/G25·T-S13·T-L16·T-I21/I22 등)와 2차 적대적 감독(부록 H, T-AH01~12)이 찾은 결함마다 회귀 테스트를 붙였다.


### 14.3 테스트 실행

```bash
cd quota-pool-guard
python -m unittest discover -s tests -v
python -m quota_pool_guard selftest
python -m quota_pool_guard doctor
```

- 목표 시간: 전부 `ubuntu-latest`에서 **120초 이내**, Windows에서 **300초 이내**(프로세스 기동이 느리다).
- `test_concurrency`는 워커 프로세스 2~4개만 쓴다(CI 부하).


### 14.4 규칙·오류코드 → 테스트 대응 (전수)

`QPG-R01`~`R10`은 §6.4 표를 그대로 돌리는 **표 주도 테스트**가 전부 덮고(`T-P04`·`T-P05`·`T-P06`·`T-P19`), 판정 경로는 `T-K04`~`T-K13`·`T-K23`·`T-K25`가 덮는다. 오류·경고 코드는 아래 표대로 **모든 코드가 최소 한 테스트**에 걸린다(`T-X23`이 코드 집합을 기계로 대조).

| 블록 | 코드 → 테스트 ID |
|---|---|
| E1xx 사용법 | `QPG-E101` T-X04 · `QPG-E102` T-X02·T-X03 · `QPG-E103` T-F19 · `QPG-E104` T-F19 · `QPG-E105` T-N17·T-R06 · `QPG-E106` T-F06 · `QPG-E107` T-F05·T-Z05 · `QPG-E108` T-F04 · `QPG-E109` T-X11 · `QPG-E110` T-N11·T-Z04 · `QPG-E111` T-Z01·T-W14 · `QPG-E112` T-N06·T-X10 · `QPG-E113` T-N05 · `QPG-E114` T-X08 · `QPG-E115` T-X21 · `QPG-E116` T-X09 · `QPG-E120` T-U07·T-U08 · `QPG-E121` T-U07 |
| E2xx 설정 | `QPG-E201` T-C02 · `QPG-E202` T-C03·T-Z18 · `QPG-E203` T-C04 · `QPG-E204` T-C05·T-C06 · `QPG-E205` T-C07 · `QPG-E206` T-P20 · `QPG-E207` T-C11 · `QPG-E208` T-C12 · `QPG-E209` T-C08 · `QPG-E210` T-C09 · `QPG-E211` T-T13 · `QPG-E212` T-Z21 · `QPG-E213` T-C10 · `QPG-E214` T-C15 · `QPG-E215` T-C16 |
| E3xx 입력 | `QPG-E301` T-U06 · `QPG-E302` T-U05 · `QPG-E303` T-U04·T-U09 · `QPG-E304` T-U08·T-Z14 · `QPG-E305` T-U09 · `QPG-E306` T-T08 · `QPG-E307` T-N09 · `QPG-E308` T-I16 · `QPG-E309` T-I16 · `QPG-E310` T-I16·T-Z08 · `QPG-E311` T-I16·T-Z06 · `QPG-E312` T-Z17 · `QPG-E313` T-I16 · `QPG-E314` T-I05 · `QPG-E315` T-I06 · `QPG-E316` T-I10 · `QPG-E318` T-I15 · `QPG-E321` T-I17 · `QPG-E322` T-N12 · `QPG-E323` T-W07 |
| E4xx 정책 | `QPG-E401` T-L10·T-K03 · `QPG-E402` T-L15 · `QPG-E405` T-B17 · `QPG-E408` T-L11 · `QPG-E409` T-P16·T-Z15 |
| E5xx 저장소 | `QPG-E500` T-D15 · `QPG-E501` T-D01 · `QPG-E502` T-D08·T-Q05 · `QPG-E503` T-D03·T-H02 · `QPG-E504` T-D04 · `QPG-E505` T-D05 · `QPG-E506` T-D06 · `QPG-E507` T-D13 · `QPG-E508` T-D07 · `QPG-E509` T-D14 |
| E6xx 무결성 | `QPG-E601` T-Z10 · `QPG-E602` T-D12 · `QPG-E603` T-B21 · `QPG-E604` T-H05 · `QPG-E605` T-H06 · `QPG-E606` T-H13 · `QPG-E607` T-H14 · `QPG-E608` T-H15 · `QPG-E609` T-H16 |
| E7xx 내부 | `QPG-E701` T-H12 · `QPG-E702` T-D10·T-L09 · `QPG-E703` T-X22 · `QPG-E704` T-X12 · `QPG-E705` T-X18 |
| W0xx 경고 | `QPG-W001` T-N07 · `QPG-W002` T-N02 · `QPG-W003` T-K15 · `QPG-W004` T-K17 · `QPG-W005` T-B04·T-A11 · `QPG-W006` T-K18 · `QPG-W007` T-N19 · `QPG-W008` T-B03 · `QPG-W009` T-K25 · `QPG-W010` T-F15 · `QPG-W011` T-F09 · `QPG-W012` T-F14 · `QPG-W013` T-I12 · `QPG-W014` T-I09 · `QPG-W015` T-I24 · `QPG-W016` T-C17 · `QPG-W017` T-T11 · `QPG-W018` T-N08 · `QPG-W019` T-F12 · `QPG-W020` T-K07 · `QPG-W021` T-I25 · `QPG-W022` T-I19 |

**규칙 → 테스트**: `QPG-R01` T-K04·T-L06·T-P04 · `R02` T-K05·T-P04 · `R03` T-K06 · `R04` T-K08 · `R05` T-K09·T-P19 · `R06` T-K12·T-K13 · `R07` T-K10·T-P10 · `R08` T-K11·T-P11 · `R09` T-K23·T-P07 · `R10` T-K07·T-K09.

---

## 15. 구현 순서 (PR 6개, 순차)

> 사용자 규칙: **"항상 프로젝트 구현은 plan 짜고 순차적으로"**. 각 PR은 앞 PR이 CI에서 통과한 뒤에 시작한다. 한 PR 안에서도 아래 순서대로 커밋한다.

| PR | 범위 | 테스트 | 완료 기준 |
|---|---|---|---|
| **P1** | `errors`·`units`·`clock`·`timeutil`·`jsonio`·`models`·`params` + 런처·pyproject·`.gitignore`·`.gitattributes` | T-U·T-T (25) | `python -m unittest discover -s tests` 통과, `--version` 동작 |
| **P2** | `schema`·`store`·`init` + 트리거·체인 | T-S·T-G·T-D (53) | DDL이 `executescript`로 0오류, append-only 프로브 통과 |
| **P3** | `config`·`ledger.record_snapshot/list/latest`·`snapshot` CLI | T-C·T-N (36) | 스냅샷 기록·dedupe·`--list` 동작 |
| **P4** | `ingest` 4종 + `pool_usage` + `snapshot --ingest` | T-I (25) | 4종 파싱·멱등·봉인 |
| **P5** | `burn`·`policy`·`plan`·`check`·`anomaly` | T-B·T-P·T-L·T-K·T-A (96) | 판정 표(§6) 전부 일치, exit 0/3/4 |
| **P6** | `freeze`/`unfreeze`·`checklist`·`report`·`doctor`·`selftest` + README·ARCHITECTURE·RUNBOOK | T-F·T-R·T-X·T-H·T-W·T-Z·T-Q (113) | `selftest`·`doctor` 통과, CI 양 OS 통과 |

- 각 PR은 **문서(`docs/PLAN.md`)를 고치지 않는다**. 계약 변경이 필요하면 별도 커밋으로 이 문서를 먼저 고친다.
- P2에서 `schema.py`의 DDL은 이 문서 §5.3을 **복사**한다(문자열 그대로). 다르면 테스트 `T-S05`가 잡는다.
- P6에서 루트 `README.md` 표와 `.github/workflows/ci.yml`의 `TOOLS`를 갱신한다(부록 C).

---

## 16. 수용 기준 (Definition of Done)

### 16.1 기능

- [ ] `init`이 표 14·뷰 7·트리거 58을 만들고 `application_id`/`user_version`/`journal_mode`가 맞다.
- [ ] `snapshot`이 %, ppm, USD를 정수로 받고, dedupe·순서뒤바뀜·미래시각을 구분한다.
- [ ] `snapshot --ingest`가 4종 소스를 읽고, 원본에 쓰지 않으며, skip 비율 초과 시 전부 롤백한다.
- [ ] `burn`이 쌍 델타·일 버킷·기저·급증·예측을 §6.6 수식대로 낸다.
- [ ] `plan`이 §6.3 수식대로 배분하고 `sum(budget) == R`이다.
- [ ] `check`가 §6.5 순서대로 allow/hold/fail_closed를 내고 exit 0/3/4로 옮긴다.
- [ ] `freeze`가 만료 시각 있는 홀드 + 체크리스트 + journal 3줄을 낸다.
- [ ] `unfreeze`가 1회만 해제하고, 만료·중복을 구분한다.
- [ ] `report`가 §9.1 절 순서와 §9.2 키를 지키고 쓰지 않는다.
- [ ] `doctor`가 D01~D22를 보고 exit 0/1/6으로 구분한다.
- [ ] `selftest`가 S01~S12를 임시 디렉터리에서 돌리고 exit 0/7로 구분한다.

### 16.2 무결성·보안

- [ ] append-only 표 10개에 `UPDATE`/`DELETE`/`INSERT OR REPLACE`가 **모두** 막힌다(`recursive_triggers` 0/1 동일).
- [ ] **보조 유니크 키**(`origin_sha256`·`(source,source_key)`·`(window_kind,day_start)`·`chain.hash`)를 통한 `INSERT OR REPLACE` 우회도 막힌다(0/1 동일, 원본 행 보존). ← v1.1
- [ ] 홀드에 만료 시각이 없는 행이 **존재할 수 없다**(트리거 + CHECK + API).
- [ ] 해시 체인이 seq 연속·prev 연결을 지키고, 변조 시 `doctor` exit 6.
- [ ] 원장 어디에도 `REAL` 금액·비율이 없다 — 모든 `INTEGER` 열이 `typeof` CHECK로 **쓰기 시점에** 거부하고(`T-S13`), `doctor` D10이 스캔한다. ← v1.1
- [ ] `reserve_ppm`은 `cc-interactive` 밖에서 설정할 수 없다(설정 `QPG-E215` + 트리거 2종). ← v1.1
- [ ] 수집이 이웃 도구 파일에 **한 바이트도 쓰지 않는다**(`mode=ro`).
- [ ] 출력 전 경로에서 제어문자·ANSI/OSC52가 제거된다.
- [ ] 코드에 `assert`·네트워크 import가 없다.

### 16.3 문서

- [ ] `README.md`가 §16.3 목차를 따른다: 무엇 / 30초 시작 / 명령 표 / 종료 코드 / 판정 규칙 요약 / `qpg.json` / 한계 / 실측 / 구조 / 하지 않는 것.
- [ ] `docs/ARCHITECTURE.md`가 모듈 의존 방향·SQL 지도·불변식 I1~I16을 한 장에 담는다.
- [ ] `docs/RUNBOOK.md`가 5개 상황(“주간이 이상하다”·“check가 fail_closed”·“동결을 풀어야 한다”·“체인이 깨졌다”·“수집이 0건”)의 절차를 담는다.
- [ ] README의 "한계"에 §17.1의 6줄을 그대로 적는다.

### 16.4 CI

- [ ] `ubuntu-latest`·`windows-latest` 모두 `unittest` + `selftest` + `doctor` 통과.
- [ ] 루트 `ci.yml`의 `TOOLS`에 `quota-pool-guard` 추가, 변경 감지가 이 폴더를 잡는다.

---

## 17. 한계·후속

### 17.1 한계 (README에 그대로 적는다)

1. **사용량을 읽지 않는다.** `Settings > Usage` 숫자를 사람이 옮겨 적어야 한다. 안 적으면 판정은 `fail_closed`다.
2. **비용 ≠ 쿼터.** `total_cost_usd`는 API 환산 추정이고 구독 사용량의 %가 아니다. 잔여 %는 스냅샷에서만 온다(`quota.weekly_nano` 환산은 추정 + 경고).
3. **귀속은 근사다.** 이벤트를 풀에 매핑하는 규칙(`routines`·모델)이 없으면 `pool_used`를 모르고, 그때 판정은 예산만 본다.
4. **한도를 강제하지 않는다.** 판정과 체크리스트까지다. 실제로 멈추는 것은 호출자나 사람이다.
5. **원인 후보는 후보다.** 5개 점수는 휴리스틱이며 "원인은 X"라고 단정하지 않는다.
6. **SQLite 한 호스트.** 여러 PC·폰에서 같은 원장을 쓰지 않는다.
7. **하루 경계는 `display_tz` 자정**이다. 장기간 `dt > 24h` 델타는 한 날에 몰아 넣으므로 그 날의 소모가 과대 표시될 수 있다(리포트가 `span_sec`로 알린다).

### 17.2 후속 후보 (이번 범위 아님)

| # | 후보 | 왜 지금 안 하나 |
|---|---|---|
| 1 | 제품 API가 생기면 자동 측정 | 정본 §1.7 “프로그래머블 표면 없음”. 생기면 `snapshot --ingest`에 어댑터 하나 추가로 끝난다 |
| 2 | 듀엣 루틴 자동 Pause(Pause all API) | API 없음. 체크리스트가 정직한 경계 |
| 3 | 다중 사용자·다중 호스트 | SQLite 한계. Postgres 백엔드는 v2 |
| 4 | 예측 모델(요일·시간대별 소모 곡선) | 데이터가 아직 없다(측정이 손입력). 4주 쌓이면 `burn`에 회귀 추가 |
| 5 | `personal-ops-router`와 라우팅 표 공유 | 별도 도구. 이 도구는 쿼터 축만 본다 |
| 6 | TUI 대시보드 | `report --format md` + 미니앱이 더 싸다 |

---

## 부록 A. `qpg.json` 정본 예시 (= `examples/qpg.example.json`)

```json
{
  "version": 1,
  "db_path": "qpg.db",
  "display_tz": "Asia/Seoul",
  "utc_offset_minutes": null,
  "actor": "local-user",
  "busy_timeout_ms": 5000,
  "snapshot_max_age_sec": 21600,
  "session_max_age_sec": 3600,
  "thresholds": {
    "guarded_remaining_ppm": 300000,
    "tight_remaining_ppm": 150000,
    "critical_remaining_ppm": 50000,
    "session_high_ppm": 800000,
    "session_critical_ppm": 950000,
    "spike_ratio_ppm": 2000000,
    "spike_min_delta_ppm": 20000,
    "baseline_days": 7,
    "baseline_min_days": 3
  },
  "policy": {
    "max_hold_minutes": 10080,
    "default_hold_minutes": 120,
    "policy_hold_minutes": 720,
    "reason_min_len": 8,
    "hobble_factor_ppm": 1110000,
    "plan_max_age_sec": 21600,
    "est_ppm_default": {
      "cc-interactive": 5000,
      "cc-headless": 20000,
      "duet-brief": 2000,
      "duet-routine": 5000
    }
  },
  "pools": {
    "cc-interactive": {"weight_ppm": 400000, "reserve_ppm": 50000, "priority": 1, "enabled": true},
    "cc-headless":    {"weight_ppm": 300000, "reserve_ppm": 0,     "priority": 2, "enabled": true},
    "duet-brief":     {"weight_ppm": 200000, "reserve_ppm": 0,     "priority": 3, "enabled": true},
    "duet-routine":   {"weight_ppm": 100000, "reserve_ppm": 0,     "priority": 4, "enabled": true}
  },
  "quota": {"weekly_nano": null},
  "ingest": {
    "budgetctl":   {"enabled": true,  "path": "~/.budgetctl/ledger.db", "table": "reservations", "since_days": 30},
    "headless":    {"enabled": true,  "path": "~/logs/claude-headless.jsonl", "default_model": null},
    "prefix_guard": {"enabled": true, "path": "~/logs/cache.audit.jsonl"},
    "cron_guard":  {"enabled": true,  "path": "~/.cron-guard/cron-guard.db"},
    "circuit_guard": {"enabled": true, "path": "~/.circuit-guard/circuit.db"},
    "max_bytes": 67108864,
    "max_skip_ratio_ppm": 100000
  },
  "routines": [
    {"id": "morning-brief",   "pool": "duet-brief",   "tool": "duet",       "job_id": "morning-brief-0800"},
    {"id": "conditional-check","pool": "duet-brief",  "tool": "duet",       "job_id": null},
    {"id": "weekly-watch",    "pool": "duet-routine", "tool": "cron-guard", "job_id": "weekly-watch-sun"},
    {"id": "nightly-batch",   "pool": "cc-headless",  "tool": "cc-headless","job_id": null}
  ],
  "chain_anchor_path": null,
  "report": {"default_since": "7d", "max_rows": 200}
}
```

- `job_id: null`은 `tool != "cron-guard"`일 때만 허용된다(§2.3.3).
- 위 값은 **기본값과 같다**(예시가 정본을 어기지 않는다). `doctor` D02가 이 파일을 그대로 검증한다.

---

## 부록 B. JSON 출력 정본

### B.1 `snapshot --json`

```json
{"schema":"qpg-cli/1","ok":true,"command":"snapshot","at":"2026-12-14T03:10:42Z",
 "data":{"snapshot":{"snapshot_id":"3f2a9c0d7b1e4a5f8c6d2b9a0e1f3a4b",
                     "captured_at":1797217842,"captured_at_iso":"2026-12-14T03:10:42Z",
                     "weekly":{"used_ppm":641000,"remaining_ppm":359000,"pct":"64.10%"},
                     "session":{"used_ppm":120000,"remaining_ppm":880000,"pct":"12.00%"},
                     "credits":null,"source":"manual","source_ref":null,"note":null},
         "deduplicated":false,"previous_snapshot_id":"1a2b…","chain_seq":42},
 "error":null,"warnings":[]}
```

### B.2 `check --json` (hold)

```json
{"schema":"qpg-cli/1","ok":true,"command":"check","at":"2026-12-14T03:10:42Z",
 "data":{"decision_id":"9c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f","pool":"duet-routine",
         "verdict":"hold","rule":"QPG-R01",
         "reasons":[{"code":"QPG-R01","detail":"주간 잔여 28.00% < 30%",
                     "evidence":{"ladder":"guarded","factor_ppm":0,"remaining_ppm":280000}}],
         "snapshot":{"snapshot_id":"3f2a…","captured_at":1797210642,"age_sec":7200},
         "plan_id":"7b8c…",
         "weekly":{"remaining_ppm":280000,"remaining_pct":"28.00%"},
         "session":{"used_ppm":120000,"used_pct":"12.00%"},
         "pool":{"budget_ppm":0,"used_ppm":null,"headroom_ppm":null},
         "est_ppm":5000,"hold_id":null,"expires_at":1797261042},
 "error":null,"warnings":[]}
```

- **v1.1 정정**: 이전 판은 `budget_ppm: 14000`(= share×0.5)을 적었지만 §6.3의 `guarded` 표에서 `duet-routine` factor는 **0**이다(0과 0.5를 섞은 오류). 또 8단계(R01)에서 멈춘 판정인데 `W006`(9단계의 경고)을 달고 있었다 — 9단계에 도달하지 않으므로 `warnings`는 비어 있고 `pool`의 `used/headroom`은 `null`이다. `expires_at = at + 43,200`(720분).
- `captured_at`은 `at`의 2시간 전(7200초).

### B.3 `check --json` (fail_closed)

```json
{"schema":"qpg-cli/1","ok":true,"command":"check","at":"2026-12-14T03:10:42Z",
 "data":{"decision_id":"…","pool":"cc-headless","verdict":"fail_closed",
         "rule":"fail_closed_stale_weekly",
         "reasons":[{"code":"fail_closed_stale_weekly","detail":"주간 스냅샷 7h12m 전 > 6h",
                     "evidence":{"age_sec":25920,"max_age_sec":21600}}],
         "snapshot":{"snapshot_id":"…","captured_at":1797191922,"age_sec":25920},
         "plan_id":"…","weekly":null,"session":null,"pool":null,"est_ppm":20000,
         "hold_id":null,"expires_at":null},
 "error":null,"warnings":[]}
```

### B.4 `freeze --json`

```json
{"schema":"qpg-cli/1","ok":true,"command":"freeze","at":"2026-12-14T03:10:42Z",
 "data":{"hold":{"hold_id":"9c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f","pool":"duet-routine",
                 "kind":"manual","created_at":1797217842,"expires_at":1797232242,
                 "expires_iso":"2026-12-14T07:10:42Z","seconds_left":14400,
                 "reason":"주간 22% 이하, 제출물 우선","actor":"local-user",
                 "decision_id":null,
                 "scope":{"pool":"duet-routine",
                          "routines":[{"id":"weekly-watch","tool":"cron-guard","job_id":"weekly-watch-sun"}],
                          "pools_affected":["duet-routine"],
                          "steps":["duet: Pause all scheduled tasks","cron-guard: disable 1 job"],
                          "check_after":"quota-pool-guard check --pool duet-routine"}},
         "effects":[{"target_tool":"cron-guard","target_id":"weekly-watch-sun","action":"disable",
                     "command":"cron-guard --db ~/.cron-guard/cron-guard.db disable weekly-watch-sun --reason \"QPG hold 9c1d… until 2026-12-14T07:10:42Z\""},
                    {"target_tool":"duet","target_id":"weekly-watch","action":"pause",
                     "command":"duet: 앱에서 Settings → Scheduled tasks → Pause all (hold 9c1d… until 2026-12-14T07:10:42Z)"}],
         "journal":["run-journal start    --run freeze-9c1d… --steps freeze:duet-routine",
                    "run-journal step     --run freeze-9c1d… --step freeze:duet-routine --key \"qpg:9c1d…\"",
                    "run-journal intent   --run freeze-9c1d… --step freeze:duet-routine --token <T> --external-key \"qpg:9c1d…\"",
                    "run-journal complete --run freeze-9c1d… --step freeze:duet-routine --token <T> --effect applied --ref \"9c1d…\""],
         "dry_run":false},
 "error":null,"warnings":["QPG-W019"]}
```

### B.5 `qpg-status/1` (`report --out`)

```json
{"schema":"qpg-status/1","generated_at":1797217842,"generated_at_iso":"2026-12-14T03:10:42Z",
 "ladder":"guarded","weekly_remaining_ppm":280000,"session_used_ppm":120000,
 "pools":[{"pool":"cc-interactive","budget_ppm":168000,"hold":false},
          {"pool":"cc-headless","budget_ppm":84000,"hold":false},
          {"pool":"duet-brief","budget_ppm":28000,"hold":false},
          {"pool":"duet-routine","budget_ppm":0,"hold":true}],
 "active_holds":0,"top_warning":null}
```

- **v1.1 정정**: 이전 판은 `170000/60000/20000/0`(합 250000)을 적어 **`sum(budget) == R`(280000)을 깨뜨렸다**. §6.3 공식의 실제 값은 `168000/84000/28000/0` = 280000 이다. `hold:true`는 `check --pool duet-routine`의 **정책 판정**(R01)이고, `active_holds`는 **명시 `freeze` 홀드 수**다 — 정책 홀드는 `holds`에 넣지 않으므로(§5.5.1) 0이다. `top_warning`은 그 시점 경고가 없으면 `null`이다.

---

## 부록 C. 저장소 통합 패치

### C.1 루트 `.github/workflows/ci.yml` — `TOOLS` 배열

`"cc-fire-bridge",` 다음 줄에 추가:

```python
              "quota-pool-guard",
```

(루트 워크플로는 바뀐 도구만 고르므로, 이 한 줄이 없으면 CI가 이 도구를 돌리지 않는다. `@stew0927-bot`은 `workflows` 권한이 없어 **GitHub 웹 UI로 업로드**해야 한다 — 저장소 규약.)

### C.2 루트 `README.md` 표 행

```markdown
| [`quota-pool-guard/`](quota-pool-guard/README.md) | 5시간·주간 한도를 4개 풀로 나눠 쓰기 위한 배분·판정·시한부 동결(측정은 사람, 판정은 기계) · SQLite WAL 정수 ppm 원장 | `python -m unittest discover -s tests` (360) |
```

### C.3 구현자 체크리스트 (한 장)

1. §1.1 트리 구조 그대로 만들었나? (파일 이름·모듈 하나도 다르지 않게)
2. §5.3 DDL을 **문자열 그대로** `schema.py`에 넣었나? (`CORE_STATEMENTS` 순서 포함)
3. `BEGIN IMMEDIATE` 밖에서 쓰는 코드가 있나? (없어야 한다)
4. `time.time()`을 `clock.py` 밖에서 부르나? (없어야 한다)
5. `check`가 예외로 거절을 표현하나? (아니어야 한다)
6. 홀드 만료를 연장하는 코드가 있나? (없어야 한다)
7. 이웃 도구 파일을 쓰는 코드가 있나? (없어야 한다)
8. `INSERT OR IGNORE`로 중복을 피하나? (존재 확인 후 삽입이어야 한다 — §5.4)
9. §11.7의 코드만 던지나? (임의 문자열 코드 금지)
10. §14의 테스트 ID를 **하나도 빠뜨리지 않았나**?

---

## 부록 D. 이웃 도구 연동 명령 (정확)

```bash
# 1) budgetctl 원장을 읽어 이벤트로 (DB에 쓰지 않는다)
quota-pool-guard snapshot --ingest budgetctl --path ~/.budgetctl/ledger.db

# 2) Claude Code headless 결과(JSONL)를 읽어 이벤트로
quota-pool-guard snapshot --ingest headless --path ~/logs/claude-headless.jsonl

# 3) prefix-guard 감사 로그에서 캐시 손실(원인 후보 ④) 읽기
quota-pool-guard snapshot --ingest prefix-guard --path ~/logs/cache.audit.jsonl

# 4) cron-guard 원장에서 동결 대상 job 존재 확인(체크리스트용)
quota-pool-guard snapshot --ingest cron-guard --path ~/.cron-guard/cron-guard.db

# 5) 사람이 Settings > Usage 숫자를 옮겨 적는다
quota-pool-guard snapshot --weekly 64.1 --session 12 --note "월요일 아침"

# 6) 배분 계획 → 호출 전 판정
quota-pool-guard plan --horizon-days 7
quota-pool-guard check --pool duet-routine          # exit 3이면 그 루틴은 돌리지 않는다

# 7) 동결(체크리스트를 받아 사람이 실행)
quota-pool-guard freeze --pool duet-routine --minutes 240 --reason "주간 22% 이하, 제출물 우선"

# 8) 해제
quota-pool-guard unfreeze --pool duet-routine --reason "제출물 마감 완료"

# 9) 리포트
quota-pool-guard report --since 7d --format md --out reports/qpg-$(date +%F).md
```

`budgetctl`과의 경계 확인용:

```bash
budgetctl --db ~/.budgetctl/ledger.db --json status     # 돈(호출 단위) 축
quota-pool-guard report --format md                     # 쿼터(주간·세션 %) 축
```

---

## 부록 E. 열린 질문 → 확정 답

| # | 질문 | 확정 답 | 근거 |
|---|---|---|---|
| Q1 | 세션(5h) 값이 없어도 판정하나 | 한다. 주간만으로 판정하고 세션 축은 생략(`QPG-W004` 없음) | A1 미확인. 5시간 창은 하루에도 여러 번 리셋되므로 손입력이 어렵다 |
| Q2 | 정책 hold를 `holds`에 넣나 | 안 넣는다. `decisions`에만 | 판정은 초당 수십 번 → `holds`가 판정 로그로 오염된다 |
| Q3 | `freeze`가 체크리스트를 실행하나 | 실행하지 않는다 | 동결은 남의 도구를 끄는 일이다. 누가 껐는지가 사라지면 안 된다 |
| Q4 | `budgetctl`을 CLI로 읽나 DB로 읽나 | DB(`mode=ro`) | CLI에 호출 단위 목록이 없다(§3.3.1) |
| Q5 | 비용으로 잔여 %를 계산하나 | 기본 아니다. `quota.weekly_nano`가 있을 때만, 경고와 함께 | 비용≠쿼터(§0.7 D8) |
| Q6 | 홀드 최대 길이 | 7일(604800초) | 주간 창과 같게. 그 이상은 영구 동결과 구분되지 않는다 |
| Q7 | `cc-interactive`도 홀드되나 | 명시 동결·비활성일 때만 | “최후 보호”의 구현 |
| Q8 | 이상 탐지가 `check`를 막나 | `severity=critical`일 때만 `duet-*`에 `R09` | 억제는 브리프·루틴부터. 대화형·무인작업은 세션 축이 막는다 |
| Q9 | 스냅샷을 하루에 여러 번 넣어도 되나 | 된다. 델타의 끝점 귀속으로 합산 | 하루 1회로 강제하면 사용자가 안 넣는다 |
| Q10 | `check`가 계획을 몰래 만드나 | 만든다(쓰기 허용 시). `--no-write`면 만들지 않고 fail_closed | 판정이 계획 없이 진행되면 배분이 무의미해진다 |
| Q11 | `report`가 이상을 기록하나 | `--record`일 때만 | 읽기는 쓰지 않는다(원칙 4) |
| Q12 | 테스트 시계를 환경변수로 조작하나 | `QPG_TESTING=1` + `meta.testing_clock` 둘 다 필요 | 우회 방지 |
| Q13 | 로그·리포트에 프롬프트가 들어가나 | 절대 안 된다 | §12.2 |
| Q14 | `note`에 여러 줄을 쓰나 | 안 된다(한 줄) | 제어문자 금지·출력 안전 |
| Q15 | `duet-brief`의 낮은 `est_ppm` 근거 | 3줄 보고 계약·5시간 미차감 | 정본 §1.3, §2.2 |

---

## 부록 F. 적대적 감사 체크리스트 (F1~F16) 와 v1.1 결과

v1.0은 **감사 전 문서**였다. 아래 16개를 v1.1 작업에서 순서대로 확인했고, 결과를 함께 적는다.

| # | 감사 항목 | 확인 방법 | v1.1 결과 |
|---|---|---|---|
| F1 | DDL이 `sqlite3`에서 0오류로 적용되는가 | §5.3 블록을 그대로 추출해 `executescript`, 두 번 적용 | ✅ 14표·7뷰·58트리거·인덱스 23 |
| F2 | 트리거가 `INSERT OR REPLACE`를 **정말** 막는가 | `recursive_triggers` 0/1 각각에서 프로브 | ❌ → **CRITICAL-1** 발견·수정(보조 키 경로) |
| F3 | §6.3 배분 표의 숫자가 공식과 일치하는가 | `allocate` 재계산 7행 | ✅ 7행 일치 / ❌ trim 예시(R=299999) → **HIGH-4** 수정 |
| F4 | §6.6.4 검산 예의 정수가 맞는가 | `baseline`·`ratio`·`days_left` 재계산 | ❌ → **HIGH-3**(합계 155000→154000) |
| F5 | 규칙 우선순위가 모순 없는가(64셀) | (ladder, session) 16행 × 4풀 표 생성 | ❌ → **MEDIUM-2**(표·본문 불일치) → 64셀 정본 표 |
| F6 | 모든 오류 코드가 실제 경로에서 던져지는가 | `ERROR_TABLE` 집합 == 문서 등장 집합 == 테스트 매핑 | ✅ 82개, §14.4가 전수 매핑(`T-X23`) |
| F7 | 경고 코드가 전부 어딘가에서 붙는가 | `grep QPG-W` + 테스트 매핑 | ✅ 22개(21·22 신설) |
| F8 | 이웃 도구 계약이 실측과 맞는가 | 6종 CLI·스키마·JSON 실행 재확인 | ❌ → **HIGH-2**(prefix session 레코드)·**MEDIUM-1**(budgetctl 종료 코드) 등 |
| F9 | `fail_closed`가 exit 4로만 나가는가 | `check` 경로 전수 | ✅ (`plan`의 정적 오류는 exit 4·E402로 분리 명시) |
| F10 | 홀드 만료 필수가 3중인가 | DDL + `freeze` 검증 + T-F07 | ✅ |
| F11 | 테스트 360개(2차 감독 후)가 §14 표와 1:1인가 | 파일별 행 수 == 표제 숫자, 합계 == 테스트 수 | ✅(자동 집계) |
| F12 | `control-room`을 건드리는 문장이 없는가 | 문서 전체 `grep control-room` | ✅ §9.6 파일 계약과 "건드리지 않는다" 선언뿐 |
| F13 | **`typeof` REAL 차단**이 실제로 되는가 | 각 INTEGER 열에 REAL 삽입 시도 | ❌ → **HIGH-1**(64열 CHECK 추가) |
| F14 | 설정 화이트리스트가 문서의 모든 키를 받는가 | §2.3.1 ∩ 문서 키 ∩ 부록 A | ❌ → **HIGH-5**(4키 누락, 부록 A가 자체 검증서 실패) |
| F15 | 문서 안의 예시 JSON이 불변식(`sum(budget)==R`)을 지키는가 | 부록 B 재계산 | ❌ → **HIGH-6**(B.5 합 250000≠280000)·**HIGH-7**(B.2) |
| F16 | `reserve_ppm`이 비대화형에서 내부 오류를 만들지 않는가 | `allocate` 역산 | ❌ → **MEDIUM-4**(QPG-E702 경로) |

---

## 부록 G. v1.1 적대적 감사 보고 (2026-12-14)

**방법**: ① §5.3 DDL 블록을 문서에서 **기계적으로 추출**해 Python `sqlite3`(3.46.1)로 실행하고 `PRAGMA recursive_triggers=0/1` 두 환경에서 40여 개 SQL 프로브로 공격 ② `repos/agent-toolkit`의 6개 도구를 실제 실행해 `--help`·`--json`·DDL 원문과 §3.3/§7을 대조 ③ §6의 수식을 독립 파이썬 구현으로 재계산해 표·예시·테스트 기대값 대조 ④ 테스트 표를 기계적으로 세어 1:1 확인. **임시 스크립트·프로브 파일은 저장소에 남기지 않았다**(워킹트리 clean).

### G.1 결함 목록 — 18건 (CRITICAL 1 · HIGH 8 · MEDIUM 5 · LOW 4)

| # | 등급 | 결함 | 근거(실측) | v1.1 수정 |
|---|---|---|---|---|
| 1 | **CRITICAL** | `INSERT OR REPLACE`가 **보조 유니크 인덱스** 충돌로 append-only를 우회. `recursive_triggers=OFF`에서 원본 행이 삭제되고 새 행이 들어간다 | `snapshots`(같은 `origin_sha256`·다른 `snapshot_id`), `usage_events`(같은 `(source,source_key)`) 둘 다 **실행 성공** → 원본 소멸. `anomalies`도 같은 구조 | 트리거 4종 추가(`*_no_origin_duplicate`·`*_no_source_key_duplicate`·`*_no_day_duplicate`·`chain_no_hash_duplicate`) + `immutability_guard_no_replace`. 양 모드에서 8/8 차단 확인 |
| 2 | **HIGH** | **`typeof` REAL 차단 없음**. `INTEGER` affinity는 `4242.5`를 REAL로 보관하므로 `BETWEEN` CHECK만으로는 통과 — G2/I16이 선언뿐 | `weekly_used_ppm=4242.5`, `captured_at=100.7`, `cost_nano=7.5`, `pools.weight_ppm=30.5` **전부 삽입 성공** | 64개 INTEGER 열에 `CHECK (x IS NULL OR typeof(x) = 'integer')` + `T-S13`(정적 스캔)·`T-G23` |
| 3 | **HIGH** | `prefix-guard` 어댑터가 **존재하지 않는 필드를 읽는다**: `session` 레코드에 `model`·`ts`·`cause`·`usage`가 없고 손실 필드는 `never_formed_tokens` | `prefix_guard/cli.py` 782~796행 실측 | `type=request` 레코드로 전환, 필드 표·`source_key`(seq 사용) 수정. `T-I21`·`T-I22` |
| 4 | **HIGH** | §6.6.4 기저 산수가 틀림: 6개 델타의 합은 **154000**(문서 155000), 평균 25667(25833). 그 아래 ratio·days_left·exhaustion이 모두 틀림 | 재계산 | 154000·25667·2_610_356·13_987·+1_208_462로 정정. `T-B05`·`T-B06`·`T-B10` |
| 5 | **HIGH** | trim 예시·테스트가 **불가능한 사다리**: "normal R=299999"는 실제로 guarded(경계 300000) | 사다리 정의 | 실제 사례 `normal R=300005 → duet-routine 30001→30000`로 교체(`T-L16`) |
| 6 | **HIGH** | 부록 B.5 `qpg-status` 예시가 **불변식 파괴**: 170000+60000+20000 = 250000 ≠ R 280000 | 공식 재계산 | 168000/84000/28000/0(=280000)로 정정 |
| 7 | **HIGH** | 부록 B.2 `check --json`(hold)이 `guarded`에서 `duet-routine` 예산 14000을 적음(표의 factor는 0) + 8단계 판정에 9단계 경고 W006 + 만료 26400초(720분 아님). 예시 epoch이 ISO와 3일 어긋남 | 표·예시 대조 | budget 0·warnings []·expires 43200·epoch 정정 |
| 8 | **HIGH** | 설정 화이트리스트 누락: `policy.hobble_factor_ppm`·`ingest.circuit_guard.*`·`ingest.headless.default_model`·`policy.plan_max_age_sec` — **부록 A(정본 예시)가 `QPG-E203`로 거부**되고 D02가 FAIL | 문서 키 인벤토리 | §2.3.1에 5행 추가, 부록 A 갱신 |
| 9 | **HIGH** | §5.2 `init` 코드가 `INSERT OR REPLACE INTO pools`를 쓰면서 바로 아래 문장이 금지 — 재실행이 사용자 가중치를 초기화 | 코드/산문 대조 | 존재 확인 후 `INSERT`로 수정, 코드·산문 일치 |
| 10 | **MEDIUM** | §6.4 표와 본문 불일치(R10 범위), 셀 일부 규칙 미지정(guarded+high의 duet-*), throttle ×0.5가 사다리 factor 0.5와 **이중 적용**(25%)임이 안 드러남 | 64셀 생성 | 16행 × 4풀 정본 표 + R10 정의 + 이중 적용 명시 |
| 11 | **MEDIUM** | `reserve_ppm`을 비대화형에 설정하면 `allocate`가 `QPG-E702` **내부 오류** | 역산(cc-headless 200000, R=250000) | 설정 `QPG-E215` + 트리거 2종 + 문단 |
| 12 | **MEDIUM** | `QPG-W006`이 두 뜻(수집 입력 없음 / 귀속 불가) | §3.4·§7.6 | `W021`·`W022` 분리(경고 22개) |
| 13 | **MEDIUM** | 이웃 도구 계약 오기: `budgetctl` 종료 코드 4=예약·5=저장소(문서는 4=판정 불가), `run-journal` 5(NOT_FOUND) 누락, hobble prior를 "실측·품질 이득 없음"으로 과장(실제 라벨 "illustrative prior") | 각 도구 `errors.py`·`patterns.json` | 전부 실측으로 교체, hobble 문구 완화 |
| 14 | **MEDIUM** | §12.4 경로 봉인 순서가 자기모순(심링크 검사가 `realpath` 뒤) + `--allow-outside-root`와 "기본 허용" 충돌 | 산문 대조 | 순서 3단계로 재배치, 쓰기/읽기 기본값 분리 |
| 15 | **LOW** | §9.1 report 예시 "guarded (잔여 35.90% < 30%? 아니오 → normal)" 자기모순 | — | normal로 정정 |
| 16 | **LOW** | §7.2 표가 깨져 실패 규칙 2행이 표 밖으로 나감 | 렌더 | 표 4행 통합 |
| 17 | **LOW** | `v_active_holds`가 만료 홀드까지 "active"로 노출 | 뷰 vs D6/I7 | `v_unreleased_holds`로 개명, 만료 필터는 API가 건다 |
| 18 | **LOW** | `v_snapshot_pairs.is_reset`이 `captured_at > prev_at`를 요구하지 않아 같은 초의 감소를 0초 리셋으로 셈 / DDL 주석 오타·`E317/E319/E320` 등 번호 공백 미문서화 | 뷰 SQL | is_reset에 시간 조건 추가, 번호 규약 문단 |

### G.2 수정 후 재검증 (전부 실제 실행)

| 검증 | 결과 |
|---|---|
| DDL 추출 → `executescript` 2회 | 오류 0. 표 14·뷰 7·트리거 58·명시 인덱스 14(`sqlite_master` index 23) |
| append-only 프로브(10표 × UPDATE/DELETE/PK-REPLACE) | 30/30 차단(0/1 모드 동일) |
| 보조 유니크 키 REPLACE 4종 × 2모드 | 8/8 차단, 원본 행 보존 |
| REAL 삽입/UPDATE 6종 | 6/6 거부 |
| 만료 없는 홀드·8일 홀드·모르는 풀·비대화형 reserve | 4/4 거부 |
| 체인 seq 구멍·prev_hash 불일치·hash 중복 | 3/3 거부 |
| `INSERT OR IGNORE` 중복(이벤트·스냅샷) | ABORT(IGNORE가 삼키지 않음) |
| 정상 경로(스냅샷·이벤트·체인·홀드·해제·pools 시드) | 전부 성공 |
| 뷰 기대값(`v_latest_weekly`·`v_snapshot_pairs`·`v_unreleased_holds`) | 일치 |
| §6.3 표 7행·trim 1행 · §6.6.4 검산 · 부록 B.5 합계 | 재계산 일치 |
| 테스트 표 | 20파일 348행(v1.1 시점), 파일별 표제 숫자와 합계 일치, §14.4가 104개 코드 전수 매핑 |

### G.3 남긴 가정·미검증 (정직하게)

- `budgetctl`의 `ledger` 표는 **이 저장소에 없다**(문서상 forward-compat). `reservations`만 실측 검증했다.
- `claude -p --output-format json`의 토큰 키 집합은 여전히 미확인(§0.7 A3) — 별칭 시도 후 `NULL` 유지.
- hobble-audit prior(+11/+23/+55/+89%)는 **illustrative**이므로 `hobble_factor_ppm`의 근거는 "예시 선행값" 이상으로 주장하지 않는다.
- `inputs`의 상한(64MiB)·`doctor` 10초 목표는 실제 대용량 파일로 측정하지 않았다(설계 상한).

---

## 부록 H. 2차 적대적 감독·교차검증 보고 (2026-12-14, 별도 적대적 감독)

**방법**: ① v1.1 DDL을 실제 `sqlite3`(3.46.1, CPython 3.12.16)에 적용한 뒤 `recursive_triggers=OFF/ON` 두 모드에서 **26종 SQL 공격**을 실행 ② `repos/agent-toolkit`의 **실제** `budgetctl`·`cron-guard`·`prefix-guard`·`circuit-guard`·`run-journal` CLI/DB를 만들어 qpg의 수집·체크리스트와 맞붙임(문자열 대조가 아니라 실행) ③ `--out`·`--db`·`--config`·수집 경로에 심링크·`..`·절대 경로·FIFO·초장문 경로 공격 ④ §6.3 배분 표 7행·64셀 표·§6.6.4 검산 예를 독립 재계산 ⑤ 모든 출력 경로에 제어문자·비밀값 주입. **프로브 스크립트·임시 DB는 저장소에 남기지 않았다.**

### H.1 답이 "차단"이었던 것 (공격 실패 = 방어 성공)

| 공격 | 결과 (OFF/ON 동일) |
|---|---|
| append-only 10표의 `UPDATE`/`DELETE`/기본 키 `INSERT OR REPLACE` | 30/30 차단, 원본 행 보존 |
| 보조 유니크 키 `REPLACE` 4종(`origin_sha256`·`(source,source_key)`·`(window_kind,day_start)`·`chain.hash`) | 4/4 차단, 원본 행 보존(`snapshots`·`events` COUNT 불변) |
| `allocations`(복합 PK)·`plans` REPLACE | 차단 |
| REAL 삽입(`weekly_used_ppm=4242.5`, `captured_at=1000.7`)·`chain.seq=1.5` | 거부(CHECK / datatype mismatch) |
| `INSERT OR IGNORE` 중복(이벤트·스냅샷) | ABORT(IGNORE가 삼키지 않음) |
| 만료 없는 홀드(`expires_at NULL`)·8일 홀드·0초 홀드 | 거부 |
| `decisions`의 `hold`인데 `expires_at <= at`, `fail_closed`인데 `rule` 접두 불일치 | 거부 |
| `anomalies` critical인데 ratio < 3.0 / `releases` 이중 해제 / 체인 seq 구멍·hash 중복 | 거부 |
| 비대화형 풀 `reserve_ppm`(INSERT·UPDATE) | 거부 |
| `immutability_guard` UPDATE/DELETE/REPLACE | 거부 |
| `--out` = 원장·설정·수집 입력·심링크로 원장·부모 심링크로 루트 밖·`..` 탈출 | `QPG-E105`/`E212` |
| 홀드 `--minutes 0`·`10081`·`--until` 8일/과거·재freeze(자동 연장) | `QPG-E106`·`W011`(연장 없음) |
| `--reason`/`--note`/`--actor`의 C0 제어문자(개행·탭·ESC) | `QPG-E107`·`E322`·`E205` |
| §6.3 배분 표 7행 · 64셀 표(코드 vs 문서) · §6.6.4 검산(25667·2_610_356·13_987·1_208_462) | **전부 일치**(접두 `QPG-` 차이만) |
| `budgetctl` 실 DB(`reservations`, REAL 시각) 수집 | 2행 수락·재수집 중복 0(`W013`) |
| `prefix-guard` 실 감사 JSONL(`run`/`request`/`session`/`run_end`) | `request` 3건만 이벤트화, `lost_tokens=1469`, `job=prefix:s-01` |
| `cron-guard` 실 DB(jobs) | 존재·활성 job만 명령 생성, 없는 job은 `W019` |
| `circuit-guard` 실 DB(breaker) | `state='open'` 읽기 성공 |

### H.2 발견·수정한 결함 — 8건 (HIGH 2 · MEDIUM 3 · LOW 3)

| # | 등급 | 결함 | 실측 근거 | 수정 | 회귀 |
|---|---|---|---|---|---|
| AH-01 | **HIGH** | `unfreeze`의 breaker 해제 명령이 `circuit-guard --db X reset <name> --reason "…"` — 실제 CLI는 `reset`에 `--reason`이 없다 | `python -m circuit_guard --db cg.db reset demo --reason "…"` → `CG-E100: unrecognized arguments` **exit 1** | `reset <name>`만 출력(`--reason` 제거, action은 enum 제약으로 `trip` 유지) | T-AH01 |
| AH-02 | **HIGH** | run-journal "3줄"이 **실행 불가**: `step`이 `start`보다 먼저 오고, `<T>`를 `intent` 출력에서 받는다고 적었다 | 새 run id로 `run_journal step …` → `RJ-E309 exit 5 (run_not_found)`. `start --run R --steps S` 뒤에야 동작하고, 토큰은 `step` 출력의 `token …` | 4줄(start→step→intent→complete)로 교체, 토큰 출처를 step으로 명시(§3.3.5·§8.5·B.4·§10.7) | T-AH02 |
| AH-03 | **MEDIUM** | `seal()`이 **FIFO·장치**를 통과시켜 읽기가 영원히 블록 | `snapshot --ingest prefix-guard --path <fifo>` → `timeout 5` **exit 124**(죽지 않음) | 정규 파일 검사(`stat.S_ISREG`) → `QPG-E309` | T-AH04·05 |
| AH-04 | **MEDIUM** | 1024자 초과 경로가 `QPG-E323`이 아니라 **`QPG-E703` 내부 오류**: `is_symlink()`가 `ENAMETOOLONG`을 던지고 길이 검사는 그 뒤였다 | 1045자 경로 → `QPG-E703: OSError: [Errno 36]` | 길이 검사를 파일시스템 호출 **전**으로, `OSError` → `E308` | T-AH06 |
| AH-05 | **MEDIUM** | `jsonio.redact()`가 **죽은 코드**이고 사람용·오류 출력이 `sanitize`를 지나지 않았다 — §11("detail은 리다크션·제어문자 정리 후 값")·§12.2·§12.3(T6)의 주장과 실제가 달랐다 | ESC 포함 경로의 사람용 오류가 ESC 그대로 출력. `token=`/`api_key=` 값이 stderr·봉투 `error.detail`에 그대로 | `write_line`이 항상 `sanitize`, 오류 payload·stderr는 `redact`+`one_line`, `--out`은 `sanitize` | T-AH08~11 |
| AH-06 | LOW | `report`의 만료 홀드 경고가 **불가능한 조건**(이미 활성 홀드만 담긴 목록 위에서 `not is_active`) → `QPG-W010`이 절대 안 나옴 | 1분 홀드 후 10분 뒤 `report` → `W010` 없음 | 미해제 홀드 목록에서 판정 | T-AH12 |
| AH-07 | LOW | 체크리스트 cc-headless 줄이 `qpg check …`(실행 파일 이름 `quota-pool-guard`와 불일치, `qpg`는 설치되지 않음). `scope_json`은 `quota-pool-guard check`라 한 화면에서 두 이름 | 코드 대조 | `qpg_cmd` 파라미터로 통일 | T-AH03 |
| AH-08 | LOW(Windows CI) | `tests` 3곳이 `os.symlink`를 가드 없이 호출 — windows-latest에서 권한이 없으면 error(하우스 스타일은 `skipTest`) | `test_portability.test_w06`·`test_ingest.test_i16`·`test_hardening.test_z06` | `try/except (OSError, NotImplementedError) → skipTest` | 기존 3테스트 |

### H.3 고치지 않고 남긴 것 (설계 판단이 필요 — 정직하게)

| # | 항목 | 지금 상태 | 왜 남겼나 |
|---|---|---|---|
| GAP-1 | `check`의 원자성 | 주간·세션·계획·홀드 읽기는 `BEGIN IMMEDIATE` **밖**, 판정 삽입만 트랜잭션. 원칙 3("판정은 한 트랜잭션")과 문자적으로 다르다 | `store.read`가 자체 `BEGIN`을 열어 중첩 불가. 단일 트랜잭션화는 리팩터 범위가 크고, 판정은 id만 참조하므로 관측되는 손상은 없다(동시성 T-Q01~10 통과). **권한 판단이 필요해 손대지 않았다** |
| GAP-2 | `unfreeze`의 breaker 복구 | `freeze --with-breaker NAME`은 `circuit-guard trip`을 안내하지만, `unfreeze`에 대응 플래그가 없어 트립된 서킷은 사람이 `circuit-guard reset`을 직접 해야 한다. `build_release(disable_breaker=…)`는 이제 올바르지만 **호출자 없음** | CLI 계약(§10.2)에 `unfreeze --with-breaker`가 없어 새 옵션을 임의로 만들지 않았다 |
| GAP-3 | `freeze_effects.action` enum | `reset`/`enable` 값이 없어 해제 명령이 `disable`·`trip`으로 기록된다(명령 문자열은 정확) | 스키마 버전 변경(migration)이 필요 |
| GAP-4 | `Store.connect(allow_outside_root=…)` | 인자만 받고 쓰지 않는다(경로 봉인은 `cli._guard_out_path`·`ingest.seal`이 한다) | 공개 시그니처(§4.7)에 있어 제거는 계약 변경 |
| GAP-5 | CI 배선 | `.github/workflows/ci.yml`의 `TOOLS`에 `quota-pool-guard`가 없고 루트 README 표 행도 없다(부록 C.1/C.2 그대로 필요) | 이 작업은 "푸시·CI 설정은 메인에서" 지시대로 넘긴다 |

### H.4 이번 감독이 확인하지 못한 것

- **Windows에서 실제 실행하지 않았다**(Linux 샌드박스, CPython 3.12.16 / SQLite 3.46.1). Windows 항목(8.3 단축 경로·`sys.executable`·`PYTHONIOENCODING`·`newline="\n"`·`monotonic >=`)은 코드·테스트 **정적 확인**과 symlink skip 가드로만 다뤘다. CI에서 windows-latest 1회 실행이 최종 증거다.
- `budgetctl`의 `ledger` 표는 이 저장소에 여전히 없다(`reservations`만 실측).
- `ingest.max_bytes`(64MiB)·`doctor` 10초 목표는 대용량 파일로 측정하지 않았다.
- `count(*)` 기반 `_probe_append_only`(doctor D11)는 **가드 트리거가 살아 있는** DB만 검사한다(트리거를 먼저 지운 변조는 `doctor`가 아니라 파일 수준 체인/앵커가 잡는다).

---

### 문서 끝

**요약**: `qpg`는 **측정하지 않고 판정한다.** 숫자는 사람이 넣고, 판정은 기계가 하며, 멈추는 일은 사람이 한다. 이 세 가지 경계를 지키는 한 이 도구는 "주간 한도가 조용히 새는" 문제를 잡을 수 있다.
