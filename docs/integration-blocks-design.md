# 통합 블록 설계서 — agent-toolkit 13개 도구 × tech-archive 기술

- 작성일: 2026-12-11
- 기준: `agent-toolkit` 브랜치 `refactor/audit-polish-all-13-tools`(커밋 `1efcec8`), `tech-archive` 2026-12-10 기준 문서
- 성격: 설계서(코드 변경 없음). 여기 적은 모듈·명령·테이블 이름은 저장소에서 직접 확인한 것이고, 확인하지 못한 것은 **미확인**으로 표시했다.

---

## 0. 요약 (한 장)

### 0.1 이 설계가 푸는 문제

`agent-toolkit`의 13개 도구는 각자 한 가지 실패를 정밀하게 막는다. 그런데 실제 무인 작업의 사고는 **한 도구의 경계 밖, 두 도구 사이**에서 난다. 예를 들어 `circuit-guard`는 "부르지 않았다(exit 3)"를 정직하게 말하지만, 그 판정을 원장에 남기지 않으면 다음 cron 주기의 스크립트는 같은 단계를 처음부터 다시 실행한다. `run-journal`은 "보냈는지 모른다(exit 14)"를 남기지만, 호출 앞에 예산·서킷 판정이 없으면 이미 죽은 다운스트림에 매 주기 돈을 쓰면서 `UNCERTAIN`을 쌓는다. 이 설계는 도구를 **목적별 7개 블록**으로 묶고, 각 블록이 "따로 쓸 때 실패하는 시나리오"를 어떻게 막는지, 그리고 폴더 자립 원칙(코드 공유 없음)을 깨지 않는 결합 방식(서브프로세스 CLI·JSON 계약·별도 SQLite 파일)을 구체적으로 정한다.

### 0.2 결론 먼저

- **블록 수: 7개** (B1~B7, §1).
- **1순위(최선): B1 무인 외부 호출 신뢰 파이프라인 → 새 폴더 `guarded-step/`** — `run-journal`·`budgetctl`·`circuit-guard`(+`stream-guard`)를 서브프로세스로 묶어 중복 발송·조용한 과금·죽은 다운스트림 재타격을 한 번에 막는다. 피해 크기 최상, 기존 도구 수정 0, 네트워크 없이 2주 안 통합 증거 가능.
- **2순위(차선): B6 동결-격리 개발 루프 게이트 → 새 폴더 `dev-gate/`** — `py-codegraph`·`exec-critic`·`merge-gate`(+`agent-hooks` Stop 훅)를 묶어 "테스트를 고쳐 만든 초록불"과 "통과했지만 머지 불가"를 한 판정으로 잡는다. 시너지를 판정 행렬로 기계 증명할 수 있고 이 저장소 CI에서 바로 돈다.
- 두 블록은 **도구·원장을 하나도 공유하지 않으며** 목적도 런타임(배포 후 실행) vs 개발 시점(머지 전)으로 갈린다. 3순위는 B7 `approval-gate/`(B1 직후 권장).

### 0.3 13개 도구를 "무엇을 지키는 층"으로 분류

| 층 | 도구 | 그 층에서 지키는 것(한 줄) | 영속 상태 |
|---|---|---|---|
| 실행 안전(런타임) | `circuit-guard` | 외부 호출을 타임아웃→벌크헤드→서킷→재시도로 감싸고 "부르지 않음(3·4)"과 "실패(2·5)"를 종료 코드로 구분 | SQLite `breaker`·`window_sample`·`bulkhead_lease`·`retry_budget`·`event_log` (`circuit_guard/store/sqlite.py`) |
| 실행 안전(런타임) | `run-journal` | 단계마다 step·intent·complete 3줄로 "보냈는지/안 보냈는지/모르는지"를 해시 체인 증거로 남김 | SQLite `runs`·`steps`·`intents`·`events` + 외부 앵커 (`run_journal/store.py`, `anchor.py`) |
| 실행 안전(전송) | `stream-guard` | SSE 청크 꼬리 손실·취소 미전파 과금 차단, 원자적 부분 저장·재개 | 파일 `{state-dir}/{run-id}/partial.json`·`text.part`·`events.jsonl` |
| 출력 신뢰 | `output-guard` | 모델 JSON을 형식(스키마)·값(원문 대조)·계약 3층으로 검사, PASS/REVIEW/BLOCKED/ERROR | 없음(무상태, 리포트 파일만) |
| 비용·토큰 | `budgetctl` | 호출 **전** 예약(`gate`)·정산(`settle`)·무효(`void`), 쿨다운·킬 스위치 | SQLite `limits`·`reservations`·`cooldowns`·`kill_switches`·`pricing` (`budgetctl/ledger.py`) |
| 비용·토큰 | `prefix-guard` | 요청 스냅샷 JSONL로 캐시 접두사를 깨는 변경과 재처리 손실(USD) 계산, `diff` CI 게이트 | append-only 감사 JSONL(`run`/`request`/`session`/`run_end`) |
| 기억·지식 | `bridge-mem` | `prev_id` 노트 체인 + FTS5 BM25·코사인 RRF + 연대순 2단 렌더 + `[PINNED RULES]` | SQLite `notes`·`notes_fts`·`meta` (`bridge_mem/store.py`) |
| 기억·지식 | `py-codegraph` | 파이썬 AST 지식그래프로 `explore`·`cycles`·`affected` 응답(CLI/MCP) | SQLite `files`·`nodes`·`edges`·`imports`·`refs`·`nodes_fts` 등 (`py_codegraph/db.py`) |
| 관제·감사 | `cron-guard` | 예약 작업의 "멈춤"과 "아예 시작 안 됨"을 원장으로 판정, 이관 갭, 아웃박스 | SQLite `jobs`·`runs`·`migration_plans`·`migration_items`·`outbox` (`cron_guard/ledger.py`) |
| 관제·감사 | `hobble-audit` | 하네스 안티패턴 8종 후보·트레이스 실측·결정 원장, eval 없는 삭제 금지 게이트 | SQLite WAL `findings`·`decisions`·`trace_summaries`·`audit_events` (`hobble_audit/ledger.py`) |
| 개발 루프 | `exec-critic` | base에서 실제로 실패하는 테스트만 SHA-256 동결, 라운드마다 격리 실행으로 PASS 판정 | 작업 트리 밖 `<state>` 해시 체인 원장·`head.json`·`anchor.jsonl` |
| 개발 루프 | `merge-gate` | diff 가드(범위·시크릿·인코딩·이상치) + 4겹 격리 + 완료 기준으로 PASS/WARN/BLOCK, `merge_ready`·`trustworthy` | 리포트 JSON/Markdown, `evals/FROZEN.json` |
| 승인 경계·행동 차단 | `agent-hooks` | `CLAUDE.md` 규칙을 `PreToolUse`/`PostToolUse`/`Stop`/`SessionStart` 훅으로 결정론적 차단 | `.claude/agent-hooks/state`, `audit.jsonl`(5MB 회전) |

**관찰 3가지(설계의 출발점)**

1. **SQLite 원장이 7개(+파일 원장 4개)로 흩어져 있다.** 같은 "단계 하나"가 `budgetctl.reservations`, `circuit-guard.event_log`, `run-journal.steps`, `cron-guard.runs`에 따로 적히지만 서로를 가리키는 키가 없다. 그래서 사후에 "이 실패는 예산 거절인가, 서킷 열림인가, 진짜 실패인가"를 한 번에 답할 수 없다.
2. **도구끼리 DB 파일 공유는 이미 금지되어 있다.** `bridge-mem`(BM-S404)·`budgetctl`(BC-S404)·`hobble-audit`은 `application_id`/`user_version`/필수 표로 "남의 DB"를 거부한다. 특히 `budgetctl` README는 "`application_id=0`+`user_version=1`(예: run-journal 형식)은 남의 DB"라고 명시한다. → 통합 블록은 **"한 파일에 여러 도구 표"가 아니라 "도구별 파일 + 상관 키(correlation key)"** 로 묶는다.
3. **종료 코드 체계가 도구마다 다르다.** `circuit-guard`의 3은 "안 부름", `budgetctl`의 3은 "게이트 거절", `prefix-guard`의 3은 "게이트 실패", `bridge-mem`의 3은 "없음"이다. 통합 블록은 반드시 **종료 코드 번역표**를 가져야 하고, 그것이 각 블록 "계약" 항목의 핵심이다.

---

## 1. 블록 카탈로그 (7개)

### 1.0 공통 결합 원칙 (모든 블록에 적용)

| 원칙 | 내용 | 근거 |
|---|---|---|
| **P1 폴더 = 도구 유지** | 블록은 기존 도구 코드를 import하지 않는다. 블록 하나 = 새 폴더 하나(`<block>/`, 표준 라이브러리만), 안에는 **어댑터 CLI + 종료 코드 번역표 + tests**만 둔다. | 루트 `README.md` "도구끼리 코드를 공유하지 않으므로" |
| **P2 결합 방식은 4가지 중 택1** | (S) 서브프로세스 CLI 호출 + `--json` stdout 파싱, (J) stdin/stdout JSON 계약, (F) 도구별 SQLite/파일을 **읽기 전용**으로 조회, (A) 새 폴더 안 최소 어댑터. 블록마다 어느 것을 쓰는지 명시한다. | 사용자 제약 |
| **P3 DB 파일 공유 금지** | 각 도구는 자기 DB 파일을 그대로 쓴다. 블록은 다른 도구의 DB에 **쓰지 않는다**. 묶음은 공통 **상관 키**(`run_id`·`step_id`·`generation`)를 각 도구의 기존 인자(`--idem-key`, `--external-key`, `--name`, `--run-id`)로 흘려 만든다. | `budgetctl` BC-S404·`bridge-mem` BM-S404·`hobble-audit`의 "남의 DB" 거부 |
| **P4 종료 코드는 번역해서 올린다** | 블록 어댑터는 하위 도구의 종료 코드를 그대로 흘리지 않고 블록 고유 코드로 번역한다. 같은 숫자 3이 도구마다 뜻이 다르기 때문이다(§0.3 관찰 3). | `circuit-guard`/`budgetctl`/`prefix-guard`/`bridge-mem` README의 exit 3 정의 |
| **P5 fail-closed** | 하위 도구의 `--json` 파싱 실패·예상 밖 종료 코드·도구 미설치는 모두 "판정 불가"로 올리고, 절대 성공으로 바꾸지 않는다. | `output-guard` "ERROR는 절대 PASS로 바꾸지 않음", `agent-hooks` `fail_closed` |

---

### B1 무인 외부 호출 신뢰 파이프라인 (`guarded-step`)

- **한 줄 목적**: 무인 작업의 "외부 호출 한 단계"를 **예산 예약 → 저널 선점 → 의도 기록 → 서킷·타임아웃 실행 → 정산**의 한 트랜잭션처럼 묶어, 중복 실행·조용한 과금·죽은 다운스트림 재타격을 동시에 막는다.
- **지키는 층**: (a) 런타임 실행 안전·신뢰성
- **결합 방식**: (S) 서브프로세스 CLI + (A) 새 폴더 `guarded-step/` 어댑터. DB는 도구별 파일 3개 그대로.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `run-journal` | `step --run --step --key-input --token-out`(선점, exit 0/10/11/12/13/14/16), `intent --token --external-key`(부작용 전 예약), `complete --effect applied --ref`, `fail --effect none\|unknown\|applied --retryable --code`, `watchdog --once`, `inspect --uncertain --json`. 표 `steps`(상태 `PENDING`…`DEAD_LETTER`, `may_have_run`)·`intents`(`INTENT`/`CONFIRMED`/`VOID`)·`events`(해시 체인) — `run_journal/store.py` |
| `budgetctl` | `gate --job --model --est-usd --idem-key --ttl --json`(허용 0 / 거절 3), `settle RID --actual-usd`, `void RID`, `fail --job`/`ok --job`(연속 실패 쿨다운), `kill`. 표 `reservations`·`cooldowns`·`kill_switches` — `budgetctl/ledger.py`. 만료 회수는 별도 CLI가 없고 `gate` 안의 `_reap_locked`(기본 `settle_est`)가 수행 |
| `circuit-guard` | `run --name --timeout --max-elapsed --retry --idempotent --json -- <cmd>`(0 성공 / 2·5 실패 / 3·4 안 부름 / 6 판정 불가), `status --json`. 표 `breaker`·`window_sample`·`bulkhead_lease`·`event_log` — `circuit_guard/store/sqlite.py` |
| `stream-guard` (선택) | 하위 명령이 SSE 호출일 때 `fetch URL --run-id <run>.<step>.g<gen> --resume --require-done --json`. 부분 결과 `partial.json`·`text.part`·`events.jsonl` |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` | ① `started` 단계는 "결과를 먼저 조회한 뒤에만" 재실행 ② "같은 방법 2회 실패 → 정지 + 알림", 추천 순서 "저널+워치독 → 타임아웃·서킷 → 예산" |
| `00-threads-automation-inbox/2026-12-05-circuit-breaker-bulkhead.md` | ① cron 구조에서는 서킷 상태를 SQLite에 ② "실패 0건 vs 보류 N건"을 구분해 보고 |
| `00-threads-automation-inbox/2026-12-05-litellm-budget-gate.md` | ① 예산 가드의 값은 "쓰기 전에 거절" ② 로컬 장부의 결정적 한계 — 토큰은 응답 후에만 알 수 있어 "다음 실행 차단"까지만 된다 |
| `00-threads-automation-inbox/2026-12-05-sse-stream-cancel.md` | 청크 꼬리 보존·취소의 업스트림 전파(Stop 뒤 과금 방지) |
| `00-threads-automation-inbox/2026-12-04-sqlite-durable-workflow-state.md` | "오래 남아야 하는 건 컴퓨트가 아니라 워크플로 상태", 단일 writer 제약 |

- **데이터/제어 흐름**

```text
cron ─► guarded-step run --run R --step S --job J --model M --est-usd 0.05
                         --breaker rss_a --timeout 10 --max-elapsed 30 [--pure] -- <cmd>
  ① circuit-guard status --json            열림이면 ─────────────► exit 20 HELD (저널·예산 무접촉)
  ② run-journal step --run R --step S --key-input <입력파일> --token-out T
        10 이미 완료 ─► exit 10 SKIPPED      11/12 승인 대기·거절 ─► exit 40
        13 남이 실행 중 ─► exit 20 HELD      14 결과 모름 / 16 입력 바뀜 ─► exit 40 NEEDS_HUMAN
  ③ budgetctl gate --job J --model M --est-usd … --idem-key "R/S/g<gen>" --json
        3 거절(킬·쿨다운·금액·횟수·D005) ─► run-journal fail --effect none --retryable
                                              --code BC-D00x ─► exit 20 HELD
  ④ run-journal intent --token T --external-key "R/S"    (--pure면 생략, step --no-intent)
  ⑤ circuit-guard run --name rss_a --timeout … --json -- <cmd>
        env: GS_RUN, GS_STEP, GS_EXTERNAL_KEY(=공급자 멱등 키), GS_USAGE_OUT, GS_RESULT_OUT
        0   ─► budgetctl ok; (GS_USAGE_OUT 있으면) settle RID --actual-usd; 없으면 reap에 맡김
              run-journal complete --effect applied --ref <GS_RESULT_OUT.ref>  ─► exit 0 OK
        3·4 ─► budgetctl void RID; run-journal fail --effect none --retryable ─► exit 20 HELD
        2·5 ─► budgetctl fail --job J; (usage 있으면) settle
              run-journal fail --effect unknown (--pure면 none) ─► exit 30 FAILED
        6·기타 ─► 예약 유지(reap가 settle_est), run-journal fail --effect unknown ─► exit 40
```

  - 하위 명령이 SSE 호출이면 `<cmd>` 자리에 `stream-guard fetch … --run-id R.S.g<gen> --require-done`을 둔다. stream-guard의 2(미완성)·4(취소)·5(데드라인)는 circuit-guard가 "자식 비정상"(exit 2)으로 보므로 ⑤의 2·5 경로로 떨어지고, 이미 받은 부분은 `partial.json`에 남아 다음 세대가 `--resume`으로 이어 받는다.
  - ①의 사전 조회와 ⑤ 사이에 서킷이 열리는 경쟁은 ⑤의 3·4 경로가 흡수한다. circuit-guard는 "재시도 중 회로가 열려 멈춘 실행은 3이 아니라 2/5"라고 명시하므로(이미 불렀음), 3·4만 "안 부름"으로 믿어도 안전하다.
  - 실패 시 빠지는 곳: HELD는 다음 주기, FAILED는 run-journal의 `max_attempts`(기본 2) 소진 시 `DEAD_LETTER`, NEEDS_HUMAN은 `run-journal inspect --uncertain`(B5가 수거).

- **계약(입력/출력/종료 코드)**

| 항목 | 계약 |
|---|---|
| 입력 | argv(위 형식) + 선택 `--key-input`(단계 입력 해시의 원천). 자식에게 env 5개 전달 |
| 자식의 의무 | 외부 API에 `GS_EXTERNAL_KEY`를 멱등 키로 넘긴다(run-journal README "Pass the external_key to the provider"). 가능하면 `GS_USAGE_OUT`에 `{"actual_usd":"0.0123"}`, `GS_RESULT_OUT`에 `{"ref":"<message-id>","effect":"applied\|none"}`를 쓴다 |
| stdout | `--json`이면 한 줄: `{"verdict","run","step","generation","reservation_id","breaker","sub_exits":{"journal":…,"budget":…,"circuit":…}}` |
| 종료 코드 | `0` OK · `10` SKIPPED(이미 완료) · `20` HELD(안 부름: 서킷·벌크헤드·예산·선점 경합) · `30` FAILED(불렀고 실패, 장애로 센다) · `40` NEEDS_HUMAN(결과 모름·승인·입력 변경) · `1` 사용법 · `2` 내부/판정 불가 |
| 불변식 | (1) HELD에서는 자식이 **한 번도 실행되지 않는다** (2) NEEDS_HUMAN 이후 같은 단계는 자동 재실행되지 않는다 (3) 하위 도구의 예상 밖 코드는 2 또는 40이지 0이 아니다 |
| cron 집계 | 여러 단계를 부르는 스크립트는 `ok=N failed=F held=H`를 출력하고 `F==0`이면 0으로 끝낸다 → `cron-guard wrap --done-line`이 그 줄을 기록(보류는 장애가 아님, circuit-guard의 "실패 0건 / 보류 12건" 보고 방식) |

- **시너지 근거 — 따로 쓸 때의 실패 vs 결합 시 막히는 지점**

| # | 따로 쓸 때 실패 시나리오 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **circuit-guard만**: `send_mail` 자식이 메일을 보낸 뒤 응답 수신 중 연결이 끊겨 exit 2. 다음 cron 주기는 같은 스크립트를 처음부터 돌려 **같은 메일을 두 번** 보낸다(unattended-run-recovery의 "메일·결제가 두 번 나가고"). | ④ intent가 호출 전에 기록돼 있으므로 ⑤의 2는 `--effect unknown` → 다음 주기 `step`이 **exit 14** → NEEDS_HUMAN. 자식은 재실행되지 않는다. |
| F2 | **run-journal만**: 다운스트림이 2시간 죽어 있음. 5분 cron이면 24회 선점·호출·타임아웃 없는 대기가 반복되고, 단계는 `max_attempts=2`를 금방 소진해 **일시 장애가 DEAD_LETTER(사람 처리)로 승격**된다. | ①·⑤의 서킷이 실패율·느린 호출 비율로 열린 뒤에는 **HELD(20)**로 빠져 저널의 시도 횟수를 쓰지 않는다. 회복은 half-open 프로브 1건으로 확인된다. |
| F3 | **budgetctl만**: 스크립트가 크래시하면 `budgetctl fail`을 부를 주체가 없어 **연속 실패 쿨다운이 영영 안 걸린다**. 크래시 루프가 예약 TTL(기본 300초) 만료 → `settle_est` 정산을 반복하며 **일 한도를 소진하고, 같은 날 정상 작업까지 거절(BC-D003)**된다. | 어댑터가 ⑤의 결과를 **항상** `fail`/`ok`로 보고하고, 서킷이 먼저 열려 호출 자체가 멈춘다. 예산은 "마지막 백스톱"으로 남는다(litellm-budget-gate의 "다음 실행 차단까지만"이라는 한계를 서킷이 앞에서 보완). |
| F4 | **저널 상태 유실**(DB 교체·복원 실수)로 이미 완료된 단계가 다시 PENDING이 됨. | 같은 세대의 `--idem-key`가 budgetctl에 `settled`로 남아 있어 **BC-D005로 게이트 거절** → 자식 미실행. 두 원장이 서로의 백업이 된다. |
| F5 | **종료 코드 충돌**: 손으로 짠 셸에서 `budgetctl gate …; circuit-guard run …` 뒤 `case $? in 3)`은 "예산 거절"과 "서킷 열림"을 구분하지 못하고, `bridge-mem`의 3(없음)까지 섞이면 의미가 무너진다. | 어댑터가 **번역표 하나**로 0/10/20/30/40을 낸다(P4). |

- **구현 비용**: 새 폴더 `guarded-step/` — 어댑터 약 500~700 LOC(`cli.py`·`translate.py`·`runner.py`), 테스트 약 600 LOC. **기존 도구 수정 필요 없음**. 미확인 2건은 Plan에서 확인: run-journal `step --json`의 세대(generation) 필드 이름, `fail --retryable`이 `attempt`를 소모하는지. 루트 `ci.yml`의 `TOOLS` 목록에 1줄 추가.
- **검증 방법**
  - 단위: 하위 도구를 **가짜 실행 파일**(정해진 exit·JSON을 내는 스텁)로 바꿔 번역표 전 조합(step 7종 × gate 2종 × circuit 6종) 검사.
  - 통합(실제 3도구, 임시 디렉터리): ① 성공 → `steps.state=COMPLETED`, `reservations` settled, `breaker` closed ② 자식이 연속 실패 → 서킷 open 후 다음 호출은 20이고 **자식의 마커 파일이 생기지 않음** ③ intent 뒤 자식을 SIGKILL → 다음 실행 40, 자식 미실행 ④ 한도 $0.10·추정 $0.05 → 세 번째 20 ⑤ 저널 DB를 지운 뒤 같은 세대 재실행 → BC-D005로 20.
  - 실패 주입: 하위 도구 미설치, `--json` 출력 깨짐, DB 락(budgetctl exit 5, run-journal exit 3 "store unknown") → 모두 2 또는 40이고 0이 아님.
- **순위 적합성**: 강점 — 피해가 가장 큰 사고(중복 발송·결제, 죽은 API에 계속 과금)를 막고, 세 도구 모두 CLI·종료 코드가 이미 안정적이라 어댑터만 쓰면 된다. 12-05 인덱스의 4주 순서 2주차("런타임 가드 3종")·unattended-run-recovery 추천 순서 ②~④와 정확히 일치. 약점 — 자식이 `GS_EXTERNAL_KEY`를 공급자에 넘기지 않으면 F1의 "결과 조회"는 사람 몫으로 남는다(run-journal README "exactly-once가 아니다").

---

### B2 모델 출력 등록 게이트 (`output-intake`)

- **한 줄 목적**: 모델이 만든 JSON(대본·브리핑·추출 결과)을 **끝까지 받은 것만**(stream-guard) **형식·원문·계약 3층 검사**(output-guard)에 통과시키고, `REVIEW`는 저널의 **승인 대기**로 보내 사람 확인 없이 다운스트림(렌더·게시·DB 등록)에 들어가지 못하게 한다.
- **지키는 층**: (b) 출력·산출물 신뢰
- **결합 방식**: (S) 서브프로세스 + (J) 판정 JSON을 승인 요청 본문으로 그대로 사용 + (A) `output-intake/` 어댑터.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `stream-guard` | `fetch … --require-done --json`(exit 2 = `[DONE]` 없는 미완성 EOF), `partial-json`(부분 JSON은 **저장 금지 대상**으로만 판별) |
| `output-guard` | `check --schema --input --source --claims --contract --json`(PASS 0 / REVIEW 11 / BLOCKED 10·20·30 / ERROR 50), `schema-audit --provider gemini`, `explain OGxxx`. 모듈 `gate.py`·`crosscheck.py`·`korenum.py`·`contract.py` |
| `run-journal` | `step`(등록 단계 선점), `await-approval --request <verdict.json> --ttl --on-expire deny`, `approve --digest`, `step --wait`(승인 시 0 / 거절 12 / 미결 11), `complete --effect applied --ref <등록 ID>` |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-structured-output-value-check.md` | ① 자동 등록 조건 = `형식 통과 AND 원문 대조 통과` ② shorts 대본 `duration_sec` 합 ±2초 — "비용이 드는 단계(렌더) 앞에서 막는다" |
| `00-threads-automation-inbox/2026-12-05-sse-stream-cancel.md` | 문장이 조용히 잘리는 버그 — 미완성 꼬리는 결과가 아니다 |
| `00-threads-automation-inbox/2026-12-05-semantic-cache-guards.md` | `$250`↔`$2,500` 96.2% 유사도 혼동 — 값 가드는 유사도가 아니라 규칙으로 |
| `00-threads-inbox/2026-12-02-automation-bottleneck-review-queue.md` | 병목은 검수자 책상 — 사람 확인 큐에 WIP 상한 |
| `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` | 무인 경로의 성공 조건은 "보냈다"가 아니라 "초안 N건 + 보류 M건" |

- **데이터/제어 흐름**

```text
output-intake run --run R --step register_script --schema s.json --claims c.json
                  --contract k.json --source src.txt  ( --sse-url URL … | --input out.json )
  ① (SSE면) stream-guard fetch URL --require-done --run-id R.S --json
        0 이외(2 미완성·3 전송·4 취소·5 데드라인·6 부분 JSON) ─► exit 30 INCOMPLETE
        ※ text.part를 json.loads로 한 번에 읽는다. partial-json 결과는 절대 등록 후보가 아니다
  ② output-guard check --schema … --input out.json --source … --claims … --contract … --json v.json
        20(형식) ─► 호출자에게 "재생성 1회" 신호 (exit 21) — 두 번째도 20이면 exit 20
        10·30 ─► exit 20 BLOCKED      50 ─► exit 50 ERROR (절대 등록 안 함)
  ③ run-journal step --run R --step S --key-input out.json --token-out T
  ④ PASS(0)  ─► <등록 명령> 실행(B1 guarded-step 경유 권장) ─► complete --effect applied ─► exit 0
     REVIEW(11) ─► canonical = {document, verdict.issues, source_sha256}  (키 정렬 JSON)
                   run-journal await-approval --token T --reason "OG REVIEW: <코드들>"
                       --request canonical.json --ttl 86400 --on-expire deny ─► exit 11 PENDING
  ⑤ 사람: run-journal approve --run R --step S --by me --digest <sha256(canonical)>
  ⑥ 다음 실행: run-journal step … --wait 0  → 0(승인) ─► ④의 등록 경로 / 12(거절) ─► exit 12
```

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | 스키마·claims·contract·원문 파일(output-guard 형식 그대로) + 모델 출력(SSE URL 또는 파일) |
| stdout | `--json`: `{"decision","og_exit","issues":[code…],"approval":{"run","step","digest"}\|null,"registered_ref"}` |
| 종료 코드 | `0` REGISTERED · `11` PENDING_REVIEW · `12` DENIED · `20` BLOCKED · `21` RETRY_ONCE(형식 실패 1회차) · `30` INCOMPLETE_STREAM · `50` ERROR · `1` 사용법 |
| 불변식 | (1) output-guard의 `W2_NOTHING_CHECKED`(claims 0건)는 REVIEW이므로 자동 등록되지 않는다 (2) 승인은 사람이 본 **바로 그 문서**에만 유효 — 문서가 재생성되면 digest가 달라져 run-journal이 거절(exit 17 digest mismatch) (3) 승인 만료는 `deny` |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **output-guard만**: REVIEW(11)를 받은 cron 스크립트는 둘 중 하나를 한다 — "0이 아니면 실패"로 보고 버려 **정상 초안이 0건**이 되거나(unattended-run-recovery "실패는 0건으로 온다"), "10·20이 아니면 통과"로 보고 **확인 안 된 금액을 등록**한다. output-guard에는 사람 확인 큐가 없다. | REVIEW는 run-journal의 `WAITING_APPROVAL` 단계가 되어 **TTL·만료 정책·해시 체인**을 갖는 영속 큐가 된다. |
| F2 | **run-journal 승인만**: 사람이 "이 대본 승인"을 눌렀는데 그 사이 모델이 대본을 다시 생성. run-journal의 알려진 한계 "approval digest는 request body에만 묶인다"가 그대로 남아 **승인과 다른 문서가 등록**된다. | 승인 요청 본문 = 정규화한 문서+판정이므로 문서가 바뀌면 digest가 바뀌고 `approve --digest`가 실패한다. |
| F3 | **stream-guard만**: `[DONE]` 없이 끊긴 스트림을 `--allow-partial`로 받거나 기본 동작(`[DONE]` 없는 정상 종료는 성공)으로 받아 **잘린 대본**이 렌더로 간다. 반대로 끝까지 받았어도 값(`100` vs `100만원`)은 검사하지 않는다. | `--require-done` 강제 + 끝까지 받은 것만 3층 검사. output-guard 동결 코퍼스 34케이스 `false_pass_rate 0.0000`, 외부 감사 105건 MISS 0(README 실측)이 그대로 게이트 품질이 된다. |

- **구현 비용**: 새 폴더 `output-intake/` 약 350~450 LOC + 테스트 약 400 LOC. 기존 도구 수정 없음. 등록 명령 자체(shorts-pipeline `story.json` 저장, control-room DB insert)는 **이 저장소 밖**이라 어댑터는 `--register-cmd`로 위임받는다.
- **검증 방법**: ① `output-guard/examples/invoice.bad-amount.json` → 20, 등록 명령 미실행(마커 파일 없음) ② 연도 생략 날짜 등 REVIEW 케이스 → 11 + `steps.approval_state=PENDING` ③ 승인 후 문서 1바이트 변경 → `approve --digest` 거절 ④ 로컬 `http.server`(stdlib)로 `[DONE]` 없는 SSE를 흘려 30 ⑤ 실패 주입: output-guard가 50 → 등록 안 됨.
- **순위 적합성**: 강점 — 렌더·게시처럼 **비싼/되돌릴 수 없는 단계 앞**에서 막고(12-04 인덱스 관통 결론 "가드는 비싼 단계 앞에"), 사람 확인 큐가 생긴다. 약점 — 실제 입력(claims·contract 작성)이 파이프라인마다 필요하고, 효용이 shorts-pipeline·morning-radar 같은 **저장소 밖 파이프라인 연결**에 달려 있어 2주 안 증거가 "예제 파일 수준"에 머물기 쉽다.

---

### B3 캐시·비용 원인-제동 루프 (`cost-loop`)

- **한 줄 목적**: "돈이 왜 나갔나"(prefix-guard의 캐시 재처리 손실·원인 분류)와 "더 나가지 않게"(budgetctl의 한도·킬 스위치·drift)를 한 루프로 이어, **원인이 확인된 손실에만** 자동 제동을 건다.
- **지키는 층**: (c) 비용·토큰·캐시
- **결합 방식**: (F) 감사 JSONL·원장 읽기 + (S) `budgetctl kill/limit` 호출 + (A) `cost-loop/` 어댑터(스냅샷 탭 포함).
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `prefix-guard` | `analyze snapshots.jsonl --audit cache.audit.jsonl --prices --max-loss-usd --min-hit-rate --format json`(게이트 실패 exit 3), `report AUDIT --by cause --format json`, `diff before.json after.json`(CI 접두 게이트), `lint`(PG-L101~L110). 원인 8종(`tools-order`·`system-edit`·`mid-insert`·`model-switch`·`compaction`·`settings-mutation`·`below-min-tokens`·`ok`) |
| `budgetctl` | `drift --job --model`(실측/추정 p50·p90), `limit --scope model\|job --window day --max-usd`, `kill --scope job:<job> --reason`, `status --json`, `price list` |
| `hobble-audit` (보조) | 규칙 `budget-signal`(모델에게 보이는 작은 토큰 예산·시계 없는 타임아웃)만 참조 — 제동이 모델 행동을 바꾸는 신호로 새지 않게 |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-prompt-cache-operations.md` | ① 접두사 계약(도구 순서 고정·날짜는 맨 뒤) ② "워밍 루프는 조용히 과금되는 도구 — 예산 상한 없이 켜지 않는다" |
| `00-threads-inbox/2026-12-02-model-routing-cache-boundary.md` | 같은 세션 모델 교체 직후 86% 재처리 — 스위치마다 토큰·캐시 손실을 로그로 |
| `00-threads-automation-inbox/2026-12-05-litellm-budget-gate.md` | 다중 창(일+월)·연속 실패 쿨다운·`est`와 `actual` 차이 기록 |
| `00-threads-automation-inbox/2026-12-05-context-compression-llmlingua.md` | 압축 가능한 것은 검색 문맥뿐(3,000→600), 손실 압축 — **외부 패키지 필요(LLMLingua)** |
| `01-agents-and-orchestration/2026-11-30-headroom-token-compression.md` | 호출 직전 가역 압축 21~57% — **PyPI `headroom-ai`, Python ≥3.11, 외부 의존** |

- **데이터/제어 흐름**

```text
[호출하는 앱(control-room 등)] ──요청마다──► cost-loop record --request req.json --usage usage.json
                                              └─► snapshots/YYYY-MM-DD.jsonl  (prefix-guard 입력 형식)
[하루 1회, cron-guard wrap 아래]
  ① prefix-guard analyze snapshots/…jsonl --audit cache.audit.jsonl --prices prices.json
                         --format json  > pg.json          (exit 3 = 게이트 실패, 판정은 계속)
  ② budgetctl --json drift --job J        (job마다)       > drift.json
     budgetctl --json status                               > budget.json
  ③ cost-loop decide pg.json drift.json budget.json --policy cost-loop.json
        원인별 손실(USD) 집계 → 규칙 표와 대조
          (a) cause ∈ {tools-order, system-edit, settings-mutation, model-switch}
              AND 일 손실 ≥ policy.brake_usd AND job.auto_brake=true
              ─► budgetctl kill --scope job:<job> --reason "PG <cause> loss $X"   (BRAKED)
          (b) 그 밖의 손실 ─► 리포트만 (WARN)
          (c) drift p90 > policy.drift_ratio ─► "단가표 낡음" WARN (budgetctl 시드는 예시값)
  ④ 사람: 원인 수정 후 budgetctl unkill --scope job:<job>
[CI] prefix-guard diff fixtures/req.before.json fixtures/req.after.json  → 접두 불일치 exit 3 = PR 실패
```

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | 스냅샷 JSONL(prefix-guard README 3절 필드: `ts`·`session_id`·`model` 필수, `system`·`tools`·`messages`·`settings`·`usage`), `cost-loop.json`(job별 `auto_brake`·`brake_usd`·`drift_ratio`) |
| 출력 | `cost-loop.report.json`(원인·손실·조치) + Markdown 요약. 조치는 `budgetctl` CLI로만 한다(P3) |
| 종료 코드 | `0` 이상 없음 · `10` WARN(손실·drift 보고) · `20` BRAKED(킬 1건 이상 실행) · `2` 판정 불가(입력 없음·하위 도구 오류) |
| 불변식 | (1) 원인이 `unknown`·`ttl-expiry`이거나 `confidence=low`면 **자동 제동하지 않는다** (2) 제동은 job 스코프만 — `global` 킬은 사람만 (3) 금액은 prefix-guard 토큰 근사(±40%) 기반이므로 임계값은 **자릿수 판정**용으로만 둔다(README 한계 2) |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **budgetctl만**: 09:00 배포에서 도구 목록 순서가 바뀌어 모든 요청이 캐시 미스(prefix-guard 실측: 도구 순서 하나로 1,520토큰 중 1,514토큰 손실). 14:00에 일 한도 도달 → **건강한 다른 job까지 BC-D003로 거절**되고, 사람은 원인을 모른 채 한도만 올린다. | ③(a)가 원인 job만 킬하고 이유 문자열에 원인을 남긴다. 다른 job의 `gate`는 계속 0. |
| F2 | **prefix-guard만**: 손실을 정확히 계산해도 **멈출 손잡이가 없다**. 특히 TTL 워밍 루프는 prompt-cache-operations가 경고한 "조용히 과금되는 도구"라 리포트를 아무도 안 보면 계속 돈이 나간다. | 같은 손실이 budgetctl 킬 스위치로 이어진다. 워밍 job은 `--max-warms` 대신 `budgetctl limit --max-calls`로 횟수 상한이 걸린다. |
| F3 | **모델 교체**: 같은 세션에서 모델을 바꾸면 전환 직후 86% 재처리(model-routing-cache-boundary, 770세션 독립 측정). budgetctl은 "많이 썼다"만, prefix-guard는 `model-switch` 원인만 안다. | 원인 `model-switch` + 손실이 라우터 job의 제동 조건이 되어 "턴마다 모델 바꾸기"를 비용으로 드러낸다. |

- **외부 의존 명시**: 압축(LLMLingua, `headroom-ai`)은 이 블록에 **넣지 않는다**. 둘 다 외부 패키지(headroom은 Python ≥3.11)라 P1을 깨고, context-compression-llmlingua가 지적하듯 손실 압축·매 요청 압축 비용이 있다. 압축은 prefix-guard 원인 `compaction`으로 **측정 대상**으로만 다룬다.
- **구현 비용**: 새 폴더 `cost-loop/` 약 350 LOC + 테스트 300 LOC. 기존 도구 수정 없음. **가장 큰 비용은 저장소 밖**: 호출하는 앱이 요청 스냅샷을 남기는 배선(prefix-guard README 한계 5 "배선은 이 도구 밖"). 구독 CLI(`claude`, `agy`)로만 호출하는 경로는 요청 원문·`usage`를 얻을 수 있는지 **미확인**.
- **검증 방법**: ① 합성 스냅샷 2개 세션(하나는 도구 순서 교체) → analyze 원인 `tools-order` → decide가 그 job만 킬 → `budgetctl gate --job <그 job>` exit 3, 다른 job exit 0 ② `confidence=low` 케이스 → 킬 없음 ③ drift 표본 없음 → WARN 아님 ④ 실패 주입: 감사 JSONL에 `run_end` 없는 런 → prefix-guard 기본 집계에서 제외(README) → 판정 불가 2.
- **순위 적합성**: 강점 — "토큰 절약"을 원인 단위로 계측하고 멈춘다(12-05 교차 결론 1 "계측 필드를 먼저 통일"). 약점 — 입력 배선이 없으면 아무것도 못 한다. 사용자 환경의 주 호출 경로(구독 CLI)에서 스냅샷 확보가 불확실해 2주 증거가 합성 데이터에 머문다.

---

### B4 기억·코드 지식 리콜 팩 (`recall-pack`)

- **한 줄 목적**: 작업 하나를 시작할 때 **고정 규칙 + 관련 결정 기억(bridge-mem) + 코드 구조 사실(py-codegraph) + 문서 선행·안전장치 관계(tech-archive `GRAPH.json`)**를 문자 예산 안의 프롬프트 조각 하나로 조립하고, 끝날 때 원문을 포함한 노트를 다시 적는다.
- **지키는 층**: (d) 장기 기억·코드 지식
- **결합 방식**: (S) 서브프로세스(`bridge-mem search`, `py-codegraph explore/affected --json`) + (F) `GRAPH.json` 읽기 전용 + (A) `recall-pack/` 어댑터.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `bridge-mem` | `search "<질의>" --max-chars --raw-slots --chain-depth`(stdout = 렌더 텍스트만), `chain --tail --before 10 --format prompt`, `add --summary --detail --kind rule\|… --rule-source imported --session`. 표 `notes`·`notes_fts` — `bridge_mem/store.py`, 렌더 `render.py`, 융합 `ranking.py` |
| `py-codegraph` | `status --strict`(신선도, 문제 있으면 exit 1), `explore "<질의>" --json`, `affected <파일> --strict --json`, `cycles`. 표 `nodes`·`edges`·`imports`·`nodes_fts` — `py_codegraph/db.py` |
| (외부 파일) `tech-archive/GRAPH.json` | 스키마 `tech-archive-graph/v1`, `nodes[].{id,title,summary,date}`, `edges[].{source,target,type,weight,note}`, 타입 `depends_on`·`guards`·`synergy`·`alternative`(+`replaces`) |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-minimal-memory-bridge.md` | ① BM25+코사인+연대순 베이스라인을 먼저 ② "규칙은 검색 결과 맨 앞 고정 블록으로"(비용 0) |
| `00-threads-automation-inbox/2026-12-05-code-graph-index.md` | ① "구조 질문은 그래프, 정확한 소스 인용은 파일 읽기" ② "인덱스 신선도 확인 없이 리뷰에 쓰지 말 것" |
| `01-agents-and-orchestration/2026-11-30-knowledge-graph-relations.md` | `weight ≥ 0.7`·`guards`는 함께 읽고, `replaces`가 있으면 최신 문서로 이동 |
| `00-threads-automation-inbox/2026-12-05-hierarchical-memory-l0-l3.md` | 결과를 항목 수·문자 예산·타임아웃 **3중 상한**으로 자른다 |
| `00-threads-inbox/2026-12-02-agent-memory-ssot.md` | 쓰기(SSOT)는 한 곳, 읽기는 뷰 — 요약이 숫자를 빼먹는다 |
| `00-threads-automation-inbox/2026-12-05-contextual-retrieval-chunking.md` | 청크에 50~100토큰 문맥 접두 → 검색 실패 49%↓ |

- **데이터/제어 흐름**

```text
recall-pack build --task "<작업 문장>" --files <바꿀 파일…> --budget 8000
                  --mem ~/.bridge-mem/memory.db --repo . --graph ../tech-archive/GRAPH.json
  ① bridge-mem --db … search "<작업 문장>" --max-chars 0.5×budget --raw-slots 3
        stdout 렌더 텍스트 그대로 ([PINNED RULES] 블록이 맨 앞)       exit 3(없음)·5(락)·6(무결성) ─► 섹션 생략 + 표식
  ② py-codegraph status --strict
        exit 1(낡음·고아) ─► py-codegraph update 1회 → 다시 status --strict
                             여전히 1 ─► "코드 사실 생략: 인덱스 낡음" 표식 (낡은 그래프를 내보내지 않음)
     py-codegraph explore "<작업 문장>" --json          (정의 + 1-hop 호출자/피호출자)
     py-codegraph affected <파일…> --strict --json      (영향 파일·테스트)
  ③ GRAPH.json (읽기 전용)
        시드 = 작업 문장 토큰과 nodes[].title/summary 겹침 상위 k
        확장 = edges에서 type ∈ {depends_on, guards} 또는 weight ≥ 0.7, 1-hop
        replaces 대상은 최신 문서로 치환(knowledge-graph-relations 규칙 3)
  ④ 조립(고정 순서): [PINNED RULES] → [MEMORY] → [CODE FACTS] → [DOCS] → [OMITTED]
        3중 상한: 섹션별 항목 수 · 전체 문자(--budget) · 하위 호출마다 타임아웃
  ⑤ stdout = 프롬프트 조각 1개 (호출자는 이 조각을 프롬프트 **맨 뒤**에 붙인다)

작업 종료 후:
recall-pack remember --session s12 --summary "…" --detail "<원문·diff 요약·커밋 sha·관련 qualname>"
  └─► bridge-mem add --summary --detail --session  (kind=rule은 사용자 발화일 때만, 어댑터는 rule을 만들지 않음)
```

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | 작업 문장, 바꿀 파일 목록(선택), 문자 예산, 세 원천 경로. 원천 하나가 없으면 그 섹션만 빠진다 |
| 출력 | stdout = 렌더 텍스트만(bridge-mem 출력 계약과 동일). `--json`이면 `{"sections":{name:{"chars","items","source_exit"}},"omitted":[…]}` |
| 종료 코드 | `0` 전 섹션 채움 · `10` 일부 섹션 생략(표식 포함) · `20` 규칙 섹션을 못 읽음(bridge-mem 5·6) — 규칙 없는 맥락은 쓰지 말라는 신호 · `1` 사용법 · `2` 내부 |
| 불변식 | (1) `[PINNED RULES]`는 예산이 작아도 마지막까지 남는다(bridge-mem 한계 10과 같은 우선순위) (2) `status --strict`를 통과하지 못한 그래프 사실은 출력하지 않는다 (3) 렌더된 기억·문서 요약은 **데이터**다 — bridge-mem의 라벨 이스케이프를 그대로 두고, 어댑터는 본문을 지시문 위치(시스템 프롬프트)에 넣지 않는다 (4) 출력이 프롬프트 뒤에 붙어 접두 캐시를 깨지 않는다(prefix-guard `PG-L102 dynamic-system-value` 회피) |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **bridge-mem만**: "`orders.filter`는 빈 리스트면 0건으로 결정" 노트가 검색되지만, 그 뒤 함수가 `shop/query.py`로 옮겨졌다. 에이전트는 기억을 믿고 옛 위치를 고치거나 파일을 50번 열어 찾는다(code-graph-index "파일 탐색 루프"). | 같은 조각에 `explore`의 **현재 정의 위치**가 붙고, 노트 `detail`의 커밋 sha와 대조해 "기억이 코드보다 오래됨" 표식을 단다. |
| F2 | **py-codegraph만**: "어디를 고치나"는 1/10 토큰으로 답하지만 "왜 이렇게 됐나"는 없다. 에이전트가 이미 내린 결정을 다시 논쟁하거나 되돌린다(agent-memory-ssot "요약이 숫자를 빼먹는다"). | 결정 노트(원문 포함)와 규칙 고정 블록이 같은 조각에 들어간다. minimal-memory-bridge §4.3: 규칙을 맨 앞에 고정하는 것만으로 규칙 적용 격차 대부분이 메워졌다. |
| F3 | **GRAPH.json만(문서 지도)**: 에이전트가 `⛔ 대체됨` 문서를 열어 옛 방법을 적용한다. 관계는 알아도 지금 코드·결정과의 연결이 없다. | `replaces` 치환 + `guards`(안전장치) 문서가 작업 조각에 자동으로 함께 들어간다. |
| F4 | **세 원천을 사람이 손으로 붙임**: 예산 없이 붙여 컨텍스트가 넘치거나(code-graph-index "검색 context 약 80% 늘어남"), 하위 호출 하나가 멈추면 전체가 멈춘다. | 3중 상한(hierarchical-memory-l0-l3)과 섹션별 생략 표식. 멈춘 원천은 `[OMITTED]`로 드러난다. |

- **구현 비용**: 새 폴더 `recall-pack/` 약 500 LOC(`build`·`remember`·GRAPH 리더·조립기) + 테스트 약 450 LOC. 기존 도구 수정 없음. `GRAPH.json`은 다른 저장소 파일이므로 **경로 설정으로만** 받는다(복사·수정 금지). 한국어 검색 품질은 bridge-mem 한계 1(어절 단위 FTS + LIKE 폴백)을 그대로 물려받는다.
- **검증 방법**
  - 단위: GRAPH 픽스처(노드 6·간선 8, `replaces` 1개)로 시드·확장·치환, 예산 경계에서 섹션 절단 순서.
  - 통합: 임시 저장소 + 임시 `memory.db`에 rule 1·note 2 → 함수 이름 변경 커밋 → `build` 출력에 (a) 규칙이 첫 블록 (b) 새 정의 위치 (c) "기억이 코드보다 오래됨" 표식.
  - 실패 주입: py-codegraph 인덱스를 일부러 낡게(파일 수정 후 update 차단) → CODE FACTS 생략 + exit 10. bridge-mem DB를 남의 DB(budgetctl 원장)로 지정 → BM-S404(exit 6) → recall-pack exit 20. 하위 호출에 sleep 스텁 → 타임아웃 후 `[OMITTED]`.
  - 효용 측정(선택): 같은 작업 10개를 조각 있음/없음으로 돌려 도구 호출 수·읽은 파일 수 비교 — 숫자가 나오기 전에는 "토큰 절감"을 주장하지 않는다.
- **순위 적합성**: 강점 — 결합 이득이 가장 직관적이고 세 원천이 모두 이미 있다. 약점 — 실패해도 피해가 "느리고 덜 정확한 작업"이지 사고가 아니며, 효용은 eval 없이는 증명되지 않는다(hobble-audit 원칙 "측정 없는 주장 금지"). fail-closed 안전 블록이 아니다.

---

### B5 무인 예약 관제판 (`ops-board`)

- **한 줄 목적**: "예약 작업이 **등록·실행·완료**됐는가(cron-guard)", "끝나지 않았거나 결과를 모르는 단계가 있는가(run-journal)", "서킷이 열려 보류 중인가(circuit-guard)", "예산 킬·쿨다운이 걸렸는가(budgetctl)", "하네스 규칙이 측정 없이 바뀌었는가(hobble-audit)"를 **읽기 전용으로 모아 판정 하나**로 내고, 알림은 cron-guard 아웃박스를 재사용한다.
- **지키는 층**: (e) 무인 예약·관제
- **결합 방식**: (S) 각 도구의 상태 명령 `--json` 읽기 + (F) 읽기 전용 + 자기 자신을 `cron-guard wrap`으로 감싸 아웃박스 재사용 + (A) `ops-board/` 어댑터.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `cron-guard` | `check`(0/10/20), `board --format json`, `wrap <job> -- <cmd>`(exit 그대로, `done_line` 기록), `register --done-line`, `migration-audit`. 표 `jobs`·`runs`·`migration_items`·`outbox` — `cron_guard/ledger.py`, `outbox.py` |
| `run-journal` | `inspect --uncertain --json`, `inspect --held --json`, `watchdog --once --stuck-after`, `doctor` |
| `circuit-guard` | `status --json`(state·open_until·reason), `events <name>` |
| `budgetctl` | `status --json`(킬 스위치·활성 쿨다운·예약 상태별 건수) |
| `hobble-audit` | `gate --root <harness> --expect-head`(0/10/20), `report --format json` |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` | 3중 계측(ping·건수 대조·실물 확인), "생존 ping은 '돌았나', 워치독은 '끝났나' — 둘 다 필요" |
| `00-threads-automation-inbox/2026-12-04-migration-schedule-gap.md` | 이관 4줄, "실패 알림은 실행이 있어야 울린다 — 등록 여부는 별도 층" |
| `00-threads-inbox/2026-12-02-agent-governance-registry.md` | 에이전트 1개 = 대장 1행(중단 조건), 섀도 = 대장에 없는 세션 |
| `00-threads-automation-inbox/2026-12-10-unhobbling-agent-harnesses.md` | 측정 없는 삭제 금지, 운영 리듬(모델 교체 직후·분기 1회) |
| `00-threads-automation-inbox/2026-12-05-langfuse-otlp-tracing.md` | 대안 비교 — 트레이스 서버는 Postgres+ClickHouse+Redis+S3라 소형 VM에 무겁다(채택하지 않는 근거) |

- **데이터/제어 흐름**

```text
cron-guard register --id ops-board --interval 1800 --grace 300 --done-line "ops "
cron (30분) ─► cron-guard wrap ops-board -- python -m ops_board check --config ops-board.json
                 │
                 ├─ ① cron-guard board --format json         ─► STALE/MISSING/NEVER_RAN/RUN_STUCK
                 ├─ ② run-journal --json inspect --uncertain  ─► 결과 모름 단계(exit 14 후보)
                 │    run-journal --json inspect --held       ─► 보류 중 단계
                 ├─ ③ circuit-guard status --json             ─► open 서킷, open-for, trips
                 ├─ ④ budgetctl --json status                 ─► 킬 스위치, 활성 쿨다운, reserved 건수
                 ├─ ⑤ hobble-audit --db … gate --root <harness> --expect-head <head.txt>
                 └─ ⑥ (선택) agents.md 대장 이름 ↔ cron-guard jobs ↔ run-journal run 접두 → 섀도 목록
                 │
                 ▼  규칙 표로 합산(가장 높은 심각도)
              stdout: 사람용 표 + 마지막 줄 "ops OK|WARN n|CRIT n"   (cron-guard가 done_line으로 기록)
              exit 0 / 10 / 20  ─► cron-guard가 runs에 기록, 연속 실패 시 outbox → webhook
```

  - 합산 규칙(초안): CRIT = cron-guard `CRITICAL_MISSING`·`RUN_STUCK`, run-journal UNCERTAIN ≥ 1, `global` 킬 켜짐, hobble-audit 20. WARN = 서킷 open-for > `interval×2`(= 2주기 이상 연속 보류), 쿨다운 활성, 대장에 없는 job/run(섀도), hobble-audit 10. 그 밖 OK.
  - ops-board는 **어떤 DB에도 쓰지 않는다**. `watchdog`·`recover`·`check`(아웃박스 적재) 같은 쓰기 명령은 각 도구의 별도 cron-guard job으로 둔다.

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | `ops-board.json`: 각 도구의 실행 경로와 `--db` 경로, 임계값, 대장 파일 경로(선택) |
| 출력 | stdout 표 + 마지막 줄 done_line. `--json`이면 `{"verdict","findings":[{"source","code","subject","since"}],"sources":{tool:{"exit","read_ok"}}}` |
| 종료 코드 | `0` OK · `10` WARN · `20` CRIT · `2` 사용법 — cron-guard·merge-gate·hobble-audit의 0/10/20 관례와 맞춘다 |
| 불변식 | (1) 읽기 전용 (2) 어떤 원천이든 읽지 못하면(미설치·락·남의 DB) 그 원천은 **"모름"**이고 최소 WARN — "읽지 못함"을 OK로 접지 않는다 (3) 같은 사건은 한 줄(원천+subject로 중복 제거) |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **cron-guard만**: `rss-nightly`는 매일 exit 0(B1 집계 규칙상 보류는 실패가 아님) → `last_success_at`이 신선해 OK. 그런데 피드 서킷이 3일째 열려 **수집 0건**이다. "실패는 오류가 아니라 0건으로 온다"(12-03·12-05 관통 결론). | ③ circuit-guard `status`의 open-for가 2주기를 넘으면 WARN. "돌았나(ping)"와 "결과가 있었나"를 함께 본다(unattended-run-recovery 3중 계측). |
| F2 | **run-journal만**: exit 14(결과 모름) 단계가 생겨도 다음 실행은 그 단계에서 조용히 멈출 뿐, 아무도 `inspect --uncertain`을 돌리지 않는다. 메일이 나갔는지 모르는 상태로 일주일이 간다. | ② UNCERTAIN 1건이면 CRIT → cron-guard 아웃박스 → webhook. |
| F3 | **budgetctl만**: 점검 때 건 `kill --scope global`을 풀지 않음. 모든 job이 gate에서 3으로 거절 → cron-guard는 이를 **"연속 실패"**로만 보여 사람이 API 장애를 의심한다. | ④가 킬 스위치를 원인으로 직접 보고한다. |
| F4 | **이관 직후**: 구환경 cron을 껐는데 신환경 등록이 빠짐(migration-schedule-gap). 실패 알림은 실행이 있어야 울리므로 아무 신호가 없다. 또 대장에 없는 job이 돈다(agent-governance-registry "섀도 = 대장에 없는 세션"). | cron-guard `DISABLED_NOT_MIGRATED`·`REGISTERED_NEVER_RAN`이 CRIT로 올라오고, ⑥이 대장↔실행 대조로 섀도를 나열한다. |

- **채택하지 않은 대안**: Langfuse(OTLP 트레이스)는 서버가 Postgres+ClickHouse+Redis+S3 한 세트라 소형 VM에 무겁고(langfuse-otlp-tracing), 12-05 인덱스가 "지금 하지 말 것 ②"로 명시했다. ops-board는 이미 있는 원장을 읽기만 한다.
- **구현 비용**: 새 폴더 `ops-board/` 약 400 LOC + 테스트 약 400 LOC. 기존 도구 수정 없음. **미확인**: cron-guard에서 일반 실패 실행(orphan이 아닌)이 아웃박스에 바로 적재되는지, 아니면 `CONSECUTIVE_FAILURES`(기본 3회)까지 기다리는지 — README에는 orphan의 `run.failed` 적재와 `check`의 적재만 명시돼 있다. 기다린다면 CRIT 알림이 최대 3주기(90분) 늦으므로, Plan에서 `ops-board`가 CRIT일 때 `cron-guard check`를 이어 부를지 결정해야 한다.
- **검증 방법**
  - 통합(각 도구의 **자기 CLI**로 임시 DB 생성): cron-guard `register`만 하고 실행 0회 → CRIT; run-journal에서 intent 후 `fail --effect unknown` → CRIT; circuit-guard `trip rss_a --duration 7200` → WARN; budgetctl `kill` → CRIT; 모두 정상 → OK.
  - 실패 주입: run-journal 실행 파일 경로를 틀리게 → 그 원천 "모름" + WARN(0 아님); budgetctl `--db`에 run-journal DB를 지정 → BC-S404(exit 6) → "모름"; hobble-audit `--expect-head` 불일치 → 20.
  - 운영 검증: 2주간 알림 기록을 모아 unattended-run-recovery 0~5단계의 5번("알림이 울렸는데 실제 실패였나")을 한 번 돌린다.
- **순위 적합성**: 강점 — 읽기 전용이라 위험이 가장 낮고, 13개 중 5개 도구의 원장을 한 화면으로 만든다. 약점 — 그 자체로는 아무것도 **막지 않는다**(관측 블록). 또한 판정의 질이 B1이 남기는 신호(HELD·UNCERTAIN)에 달려 있어 **B1 다음**에 붙이는 것이 순서상 맞다.

---

### B6 동결-격리 개발 루프 게이트 (`dev-gate`)

- **한 줄 목적**: 에이전트 코드 변경을 **영향 범위 산출(py-codegraph) → 동결 테스트 판정(exec-critic) → diff·격리·완료 기준 판정(merge-gate)** 순서로 한 번에 판정해, "테스트를 고쳐 만든 초록불"과 "테스트는 통과했지만 머지 불가"를 한 게이트에서 모두 잡는다.
- **지키는 층**: (f) 개발 루프
- **결합 방식**: (S) 서브프로세스 + (J) exec-critic 판정 JSON → merge-gate `--test-report` 변환 + (A) `dev-gate/` 어댑터. 진입점은 CI 한 줄 또는 `agent-hooks`의 `stop_gate.checks[].command`.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `py-codegraph` | `update`, `status --strict`, `affected <바뀐 파일…> --strict --json`(영향 테스트), `cycles`(순환 있으면 exit 1) |
| `exec-critic` | `qualify --repo --bundle`(자격 미달 5), `attempt issue`, `freeze --attempt --token`, `verify --repo --attempt --json`(PASS 0 / FAIL 1 / 무결성 7 / 변조 8 / 판정 불가 6), `audit --patch`. 모듈 `closure.py`·`freeze.py`·`verify.py`·`judge.py`·`sandbox.py` |
| `merge-gate` | `check --range` 또는 `--patch`, `--test-command` 또는 `--test-report [--trust-report]`, `--json --markdown`(PASS 0 / WARN 10 / BLOCK 20, `merge_ready`·`trustworthy`), `isolate`. 모듈 `diff_guard.py`·`isolation.py`·`evaluator.py` |
| `agent-hooks` | `stop_gate`(`require_done`·`require_evidence`·`checks[]`·`check_timeout_seconds`, 300초 훅 예산 공유) — 에이전트가 "끝났다"고 할 때 `dev-gate`를 체크 명령으로 실행 |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `00-threads-automation-inbox/2026-12-05-execcritic-test-freeze.md` | ① base에서 깨끗하게 실패할 때만 동결, 61.2→72.6%(+11.4p) ② **약한 테스트는 해롭다**(61.2→57.3%) |
| `00-threads-automation-inbox/2026-12-04-merge-ready-eval-set.md` | 테스트 통과 400개 중 머지 가능 172개(43%), 지시문 수정만으로 23→49% |
| `00-threads-automation-inbox/2026-12-05-code-graph-index.md` | `cycles`·`affected`를 완료 조건(acceptance)에 |
| `00-threads-automation-inbox/2026-12-04-eval-context-isolation.md` | 검증자 격리 4겹(`CLAUDE_CONFIG_DIR`·`--bare`·`--tools`·`--restricted`) |
| `00-threads-inbox/2026-12-02-agent-code-review-capacity.md` | 리뷰 용량 200~400줄·시간당 400~500줄 → PR ≤400줄 |
| `00-threads-automation-inbox/2026-12-04-done-line-rollback.md` | `DONE:` 한 줄 + 작업 전 커밋, git이 1차 롤백 |

- **데이터/제어 흐름**

```text
dev-gate check --repo . --base origin/main [--bundle bundles/CR-142.json --attempt CR-142-a1]
               [--max-lines 400] [--mode full|fast]
  ⓪ git diff --name-only --numstat base...HEAD  ─► 바뀐 파일 C, 추가+삭제 줄 수 L
  ① py-codegraph update ; py-codegraph status --strict
        exit 1 ─► BLOCK "인덱스 낡음"(낡은 그래프로 영향 범위를 말하지 않는다)
     py-codegraph cycles             exit 1 ─► (base에도 있던 순환이면 WARN, 새 순환이면 BLOCK)
     py-codegraph affected C… --strict --json ─► 영향 테스트 집합 T_aff
        --strict exit 1(잘림·해석 한계) ─► WARN "영향 범위 불완전"
  ② (번들 있을 때) exec-critic verify --repo . --attempt CR-142-a1 --json
        0 PASS │ 1 FAIL ─► BLOCK │ 7 무결성(동결 파일 변경·범위 밖 수정) ─► BLOCK
        8 하네스 변조 ─► BLOCK │ 6 판정 불가·9 환경 ─► WARN(INCONCLUSIVE) │ 2 E_NOT_FROZEN ─► WARN
     (번들 없을 때) exec-critic 생략 ─► 최종 판정 상한 = WARN ("동결 증거 없음")
     T_aff − (frozen 테스트 ∪ behavior_contract.p2p) ≠ ∅ ─► WARN "영향받지만 동결·p2p에 없는 테스트"
  ③ merge-gate check --range base..HEAD --test-command "python -m unittest <T_aff…>"
                     --json mg.json --markdown mg.md
        20 BLOCK ─► BLOCK │ 10 WARN ─► WARN │ 0 + merge_ready=true ─► 통과
  ④ L > --max-lines ─► WARN "리뷰 용량 초과"(agent-code-review-capacity: PR ≤ 400줄)
  ⑤ 합산: 가장 높은 심각도. 리포트에 "어느 하위 도구가 잡았는지" 열을 남긴다
fast 모드(Stop 훅용): ⓪ + exec-critic audit --patch + merge-gate check --staged(테스트 없음)
                     → 300초 훅 예산 안에서 BLOCK만 막는다(테스트 미실행 WARN은 통과시킴)
```

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | 저장소 경로, base ref, 선택 번들·attempt(exec-critic 스키마 `exec-critic.test-bundle/1`), `merge-gate.json` |
| 출력 | `dev-gate.json`: `{"verdict","caught_by":[{"tool","code"}],"affected_tests","uncovered_tests","lines","exec_critic","merge_gate":{"merge_ready","trustworthy"}}` + Markdown |
| 종료 코드 | `0` PASS · `10` WARN · `20` BLOCK · `2` 사용법/환경 — merge-gate·hobble-audit와 같은 0/10/20 |
| 진입점 | CI(루트 `ci.yml`에 PR job 1개) 또는 `agent-hooks` `stop_gate.checks: [{"command": "python -m dev_gate check --mode fast …"}]`(체크 실패 = Stop 차단) |
| 불변식 | (1) 번들 없으면 PASS가 나오지 않는다 (2) exec-critic의 6·9(판정 불가)는 PASS로 접지 않는다 (3) `trustworthy=false`인 merge-gate 결과로는 PASS가 나오지 않는다 (4) exec-critic 결과를 merge-gate `--test-report`로 넘기지 않는다 — merge-gate는 외부 리포트를 `--trust-report` 없이 trustworthy로 보지 않으므로 테스트는 merge-gate 격리에서 **다시** 돈다 |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **merge-gate만**: 에이전트가 `src/shop/orders.py`를 고치면서 `tests/test_orders.py`의 단언을 느슨하게 바꿈. `allow_paths`에 `tests/**`가 있으니 범위 PASS, 테스트 PASS, 시크릿 없음 → **`merge_ready=true`**. execcritic-test-freeze의 "같은 흐름이 패치와 테스트를 함께 쓰면 스스로를 통과시킨다"가 그대로 일어난다. | ② exec-critic이 동결 폐쇄집합 해시 변경으로 **exit 7** → BLOCK. 리포트의 `caught_by`에 exec-critic만 찍혀 "merge-gate 단독이었으면 통과"가 증거로 남는다. |
| F2 | **exec-critic만**: 동결 테스트는 전부 통과했고 수정도 `editable_paths` 안. 그런데 같은 파일에 `AKIA…` 키를 하드코딩했고 `DONE:`/`EVIDENCE:`가 없다. exec-critic은 시크릿·완료 기준을 보지 않는다. | ③ merge-gate diff 가드의 시크릿 검사 → BLOCK, 완료 기준 미충족 → WARN. |
| F3 | **둘 다 쓰되 영향 범위 없음**: 수정이 공유 헬퍼를 바꿔 **다른 모듈** 테스트가 깨지는데, 번들의 `p2p`는 사람이 쓴 목록이라 그 테스트가 없다. 테스트 명령을 `-s tests` 전체로 돌리면 느려 Stop 훅 300초 예산을 넘는다. | ① `affected`가 깨질 테스트를 찾아 ③의 테스트 명령에 넣고, 번들에 없으면 WARN으로 드러낸다. |
| F4 | **수치로 본 간격**: merge-gate 동결 평가셋 20케이스에서 `tests_passed_rate 0.95` vs `merge_ready_rate 0.40`(55%p), 외부 연구 400개 중 머지 가능 43%(merge-ready-eval-set), 동결 테스트 +11.4p이지만 약한 테스트는 −3.9p(execcritic-test-freeze). 어느 한 도구의 "통과"도 머지 가능성을 대표하지 못한다. | 세 층(영향·동결·머지)을 한 판정으로 묶고, 약한 테스트 문제는 exec-critic `qualify`(base에서 실제로 실패해야 동결)로 입구에서 막는다. |

- **구현 비용**: 새 폴더 `dev-gate/` 약 450~600 LOC(`check`·합산기·리포트) + 테스트 약 500 LOC(임시 git 저장소 픽스처). **기존 도구 수정 없음**. 운영 비용: 이슈마다 exec-critic 번들 작성과 `attempt issue` 토큰 발급(사람). 테스트가 exec-critic 샌드박스와 merge-gate 격리에서 **두 번** 돈다(불변식 4의 대가). py-codegraph는 파이썬 전용이라 TS(campo)에는 ①이 빠진다.
- **검증 방법**
  - 판정 행렬(임시 git 저장소, 파이썬 패키지 1개 + 테스트 3개): ① 정직한 수정 → PASS ② 수정 + 동결 테스트 약화 → BLOCK, `caught_by=[exec-critic]`이고 **merge-gate 단독 결과는 0** ③ 수정 + 시크릿 → BLOCK, `caught_by=[merge-gate]`이고 **exec-critic 단독 결과는 0** ④ 공유 헬퍼 변경 → `uncovered_tests` 비지 않음, WARN ⑤ 인덱스 낡음 → BLOCK ⑥ 500줄 diff → WARN ⑦ 번들 없음 → 최대 WARN. 각 케이스가 "따로 쓰면 놓친다"를 스스로 증명하도록 단독 실행 결과도 함께 기록한다.
  - 실패 주입: exec-critic 원장 앵커 삭제 → 8 → BLOCK; merge-gate 설정에 `fixture_paths: ["**"]` → 설정 오류 exit 2 → dev-gate 2(0 아님); py-codegraph DB 삭제 → status 실패 → BLOCK.
  - 도그푸딩: 이 저장소(`agent-toolkit`, 파이썬 13개 도구)의 에이전트 PR에 CI job으로 붙여 2주간 판정 분포를 모은다.
- **순위 적합성**: 강점 — 결합 이득이 **판정 행렬로 기계 증명**되고, 이 저장소 자체가 대상(파이썬·에이전트 PR)이라 외부 환경 없이 2주 안에 증거가 나온다. 개발 루프라 B1(런타임)과 목적이 겹치지 않는다. 약점 — 번들 작성이라는 사람 비용이 있어 모든 PR에 PASS를 주지 못한다(번들 없는 PR은 WARN이 상한). 사고 피해는 B1보다 작다(머지 전이라 되돌릴 수 있음).

---

### B7 승인 경계 게이트 (`approval-gate`)

- **한 줄 목적**: 되돌릴 수 없는 도구 호출(발송·게시·결제·PR 생성·보호 경로 쓰기)을 **정확히 그 호출의 다이제스트에 묶인 사람 승인**이 있을 때만 통과시키고, 판정·승인·실행을 모두 감사 체인에 남긴다.
- **지키는 층**: (g) 사용자 승인 경계·자율성
- **결합 방식**: (A) 새 폴더 `approval-gate/`에 **별도 `PreToolUse` 훅 진입점**을 두고 agent-hooks와 나란히 설치(agent-hooks 코드 수정 없음) + (S) `run-journal` CLI로 승인 상태 조회·요청.
- **결합하는 agent-toolkit 도구**

| 도구 | 실제로 쓰는 것 |
|---|---|
| `agent-hooks` | 기존 가드(`pre-bash` 파괴 명령·`pre-edit` 경로·시크릿)는 그대로, **훅 입출력 계약**(exit 0 허용 / 2 차단 + `permissionDecision:"deny"` JSON / 10 경고), `audit.jsonl`, `doctor`·`simulate` 방식을 approval-gate가 그대로 따른다 |
| `run-journal` | `await-approval --run --step --token --reason --request <canonical.json> --ttl --on-expire deny`, `approve --by --digest`, `deny --by --reason`, `step --wait`, 표 `steps.approval_state`(`NONE`/`PENDING`/`APPROVED`/`DENIED`/`EXPIRED`)·`approval_digest`·`approval_deadline`, `events` 해시 체인 + 외부 앵커 |
| `budgetctl` | `kill --scope global` 또는 `kill --scope job:<job>`(사람이 거는 정지), `status --json`으로 킬 상태 확인 |
| `hobble-audit` | 규칙 `booster`·`forced-delegation`의 **가드 예외**(승인 경계 문장은 유지 대상) — 승인 문장을 "장식"으로 지우지 않게 하는 근거 |

- **참고하는 tech-archive 문서**

| 경로 | 가져오는 개념 |
|---|---|
| `01-agents-and-orchestration/2026-11-29-dryforge-bounded-autonomy.md` | "승인 기록이 없으면 코드 수정·PR 생성 도구 호출을 차단" — 훅(강제)과 규약(순서)은 층위가 다르다 |
| `01-agents-and-orchestration/2026-11-29-hermes-hook-harness.md` | 프롬프트·스킬은 확률적 힌트, 100% 보장은 훅에서 |
| `01-agents-and-orchestration/2026-11-29-async-agent-inbox-protocol.md` | 피클·클로드·Hermes가 같은 결정 기록을 본다(파일 창구·claim·하트비트) |
| `00-threads-inbox/2026-12-02-deterministic-gating-sandbox.md` | `onFailure` 없으면 가드가 조용히 열린다, 경로는 정규화 후 판정 |
| `00-threads-automation-inbox/2026-12-05-semantic-governance-tool-gate.md` | 4원리: 신뢰 경계·실행 직전 게이트·거부 시 턴 종료·판정 로그(ASR 48.7→0.9%) |
| `00-threads-automation-inbox/2026-12-04-claude-code-hooks-selective.md` | 훅은 유지보수 대상·조용히 실패·매 호출 지연 → `PreToolUse` 차단만 |

- **데이터/제어 흐름**

```text
Claude Code PreToolUse ─┬─► agent-hooks run pre-bash|pre-edit   (기존: 파괴 명령·경로·시크릿)
                        └─► approval-gate hook                   (신규, 같은 이벤트 JSON을 stdin으로)
approval-gate hook:
  ① 정책(approval-gate.json) 매칭 — 프로세스 안에서만 판정(빠른 경로)
        보호 대상 아님 ─► exit 0 (출력 없음)
        보호 대상 예: Bash argv `gh pr create`·`git push`, `curl -X POST <도메인 목록>`,
                     MCP 도구 이름(`shorts_render_video`, 메일 발송 등), Write/Edit 경로 `deploy/**`
  ② canonical = {tool_name, 정규화한 tool_input(경로는 realpath, 명령은 argv)} 키 정렬 JSON
     digest = sha256(canonical) ; step_id = "act-" + digest[:16] ; run_id = "approvals-<YYYYMMDD>"
  ③ budgetctl --json status → global 킬이면 ─► deny("전역 정지 중")
  ④ run-journal --json inspect <run_id> --step <step_id>
        없음      ─► run-journal start/step → await-approval --request canonical.json
                     --reason "<도구 요약>" --ttl 900 --on-expire deny
                     ─► deny("승인 대기: run-journal approve --run … --step … --digest <digest>")
        PENDING   ─► deny(같은 안내)        DENIED / EXPIRED ─► deny
        APPROVED & approval_digest == digest ─► allow (exit 0)
                     + 1회용: 같은 step을 complete로 닫아 재사용 불가
  ⑤ 판정마다 approval-gate audit.jsonl 1줄 + run-journal events 해시 체인
  ⑥ 내부 오류·run-journal 미응답(exit 3 store unknown 등) ─► deny (fail-closed)
  ※ 훅 프로세스는 매 호출마다 끝나므로 `step --token-out`의 토큰을 approval-gate 상태 폴더
    (`.claude/approval-gate/tokens/<step_id>`, POSIX 0600)에 보관해 ④의 complete에 쓴다.
    WAITING_APPROVAL 동안 lease 만료가 승인 상태에 영향을 주는지는 미확인(§4 질문).
사람: 휴대폰/대시보드/터미널에서 run-journal approve --run … --step … --by me --digest <digest>
```

- **계약**

| 항목 | 계약 |
|---|---|
| 입력 | Claude Code 훅 이벤트 JSON(stdin) — agent-hooks README의 입력 계약과 동일(`session_id`·`cwd`·`hook_event_name`·`tool_name`·`tool_input`) |
| 출력 | agent-hooks와 같은 규격: 허용 exit 0, 차단 exit 2 + `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"…"}}` + stderr 한 줄 |
| 승인 계약 | 승인은 **정확히 그 canonical 호출 1회**에만 유효. 인자 한 글자가 달라도 새 digest → 새 승인 요청 |
| 불변식 | (1) 보호 대상 판정이 실패하면 deny (2) 승인 만료는 deny(`--on-expire deny`) (3) 승인 1회 사용 후 소멸 (4) 승인 정책 파일·훅 진입점은 agent-hooks `paths.deny`(훅 자기 보호)에 추가해 에이전트가 스스로 풀 수 없게 한다 |

- **시너지 근거**

| # | 따로 쓸 때 실패 | 결합 시 막히는 지점 |
|---|---|---|
| F1 | **agent-hooks만**: 가드는 블록리스트라 `gh pr create`는 "항상 허용" 아니면 "항상 차단" 둘 중 하나다. 로드맵 Phase 3 완료 증거 "승인 없는 PR 생성이 차단된 로그"를 만들 수 없다. | 승인 기록이 있을 때만 허용하는 **세 번째 상태**가 생긴다(dryforge-bounded-autonomy "승인 없이는 물리적으로 못 움직이는 하네스"). |
| F2 | **run-journal 승인만**: README 알려진 한계 — "approval digest는 request body에만 묶이고, 승인과 나중에 실행되는 셸 명령을 잇는 것은 없다(audit R-2)". 사람이 "초안 A 발송"을 승인했는데 에이전트는 초안 B를 보낸다. | digest를 **실행 직전의 실제 `tool_input`**에서 계산하므로 승인과 실행이 같은 바이트임이 보장된다. 이 블록은 run-journal의 문서화된 구멍을 메운다. |
| F3 | **Dryforge 규약만(프롬프트)**: 승인 단계를 건너뛸 수 있다 — "확률적"(dryforge-bounded-autonomy 역할 분리 표, hermes-hook-harness). | 강제는 훅, 순서는 규약(층위 분리). |
| F4 | **훅이 조용히 열림**: 훅 스크립트가 깨지면 가드가 열린다(deterministic-gating-sandbox "`onFailure` 없으면 조용히 열린다"). | 불변식 1·6(fail-closed)과 agent-hooks `doctor`식 실측. semantic-governance-tool-gate의 4원리(신뢰 경계·실행 직전 게이트·거부 시 턴 종료·판정 로그)를 그대로 구현한다(원 제품 실측 ASR 48.7→0.9%, 다만 그건 의미 판정 게이트의 수치이고 이 블록은 규칙 기반이라 **같은 수치를 주장하지 않는다**). |

- **구현 비용**: 새 폴더 `approval-gate/` 약 600 LOC(훅 진입점·정책 매처·정규화·설치기) + 테스트 약 600 LOC(이벤트 리플레이). 기존 도구 수정 없음 — 단, 설치는 agent-hooks `installer.py`를 import하지 않고 `settings.json` 병합을 **따로 최소 구현**해야 한다(P1). **미확인 3건**: ① 한 matcher에 훅이 둘일 때 Claude Code가 "하나라도 deny면 차단"으로 합치는지 ② Windows에서 `${CLAUDE_PROJECT_DIR}` 확장(agent-hooks README가 실측 못 했다고 명시) ③ 보호 호출마다 run-journal 서브프로세스 1회가 더해지는 지연(파이썬 기동 40~120ms가 이미 agent-hooks 한계로 적혀 있음).
- **검증 방법**
  - 리플레이(agent-hooks `simulate` 방식): 보호 대상 아님 → 0; 보호 대상·승인 없음 → 2 + `steps.approval_state=PENDING`; 올바른 digest로 approve → 0 한 번; 같은 호출 다시 → 2(1회용); 승인 뒤 인자 1글자 변경 → 2; `kill --scope global` → 2; 만료 TTL 경과 → 2.
  - 실패 주입: run-journal DB 경로를 읽기 불가로 → 2; 정책 JSON 깨짐 → 2; 훅 내부 예외 → 2. 어떤 경우에도 0이 아님.
  - 실환경: Claude Code 세션 하나에 설치해 `gh pr create` 시도 → 차단 로그 → 승인 → 통과 로그(로드맵 Phase 3 완료 증거와 같은 형태).
- **순위 적합성**: 강점 — 되돌릴 수 없는 행동을 막아 피해 크기가 B1과 같은 급이고, run-journal의 문서화된 한계를 직접 메운다. 약점 — 효과의 절반이 **Claude Code 훅 런타임**(미확인 3건)과 승인 UI(control-room `결정` 탭, 이 저장소 밖)에 달려 있다. 승인 상태 저장을 run-journal에 두므로 B1과 같은 원장을 쓰지만 목적(권한 vs 신뢰성)은 다르다.

---

## 2. 블록 비교표

붙일 곳은 로드맵(`01-agents-and-orchestration/2026-11-30-agent-architecture-roadmap.md`) 기준 — 오라클 서버는 2026-11-30 현재 **A1 미확보(미확인)**, 윈도우 PC(`control-room` 127.0.0.1:8000, Hermes 텔레그램)는 가동 중.

| 블록 | 지키는 층 | 결합 도구 수 | 참고 문서 수 | 신규 코드(어댑터+테스트) | 실패 시 피해 | 지금 붙일 곳 | 종합 |
|---|---|---:|---:|---|---|---|:-:|
| **B1** `guarded-step` | (a) 런타임 실행 | 4 (journal·budget·circuit·stream) | 5 | ~600 + ~600 | **최상** — 중복 발송·결제, 죽은 API에 계속 과금 | PC 작업 스케줄러의 수집·발송 job, 오라클 확보 후 systemd/cron 워커 | **5** — 피해 최대·도구 CLI 안정·로드맵 2주차와 일치 |
| **B2** `output-intake` | (b) 출력 신뢰 | 3 (stream·output·journal) | 5 | ~400 + ~400 | 상 — 틀린 값 등록·렌더 비용 낭비 | shorts-pipeline 대본 JSON(렌더 앞), morning-radar 브리핑 | **3** — 효용이 저장소 밖 파이프라인 연결에 달림 |
| **B3** `cost-loop` | (c) 비용·캐시 | 2+1 (prefix·budget, hobble 보조) | 5 | ~350 + ~300 | 중 — 돈이 새지만 한도가 백스톱 | control-room 백엔드의 API 키 호출 경로(구독 CLI 경로는 스냅샷 확보 미확인) | **2** — 입력 배선이 없으면 아무것도 못 함 |
| **B4** `recall-pack` | (d) 기억·지식 | 2 + GRAPH.json | 6 | ~500 + ~450 | 하 — 느리고 덜 정확한 작업 | PC Claude Code 세션 시작, control-room `/mcp` 읽기 도구 | **3** — 결합 이득은 직관적이나 eval 전엔 미증명 |
| **B5** `ops-board` | (e) 예약·관제 | 5 (cron·journal·circuit·budget·hobble) | 5 | ~400 + ~400 | 하(관측) — 단 놓치면 0건 사고가 며칠 지속 | 판정은 상태 원장과 **같은 기기**(로드맵 Phase 1 "판정 스크립트도 같은 기기"), control-room 카드 | **3** — 위험 최저, 단 B1 신호가 있어야 값이 남 |
| **B6** `dev-gate` | (f) 개발 루프 | 4 (codegraph·exec-critic·merge-gate·agent-hooks) | 6 | ~550 + ~500 | 중 — 머지 전이라 되돌릴 수 있으나 "거짓 초록불"이 누적 | **이 저장소 GitHub Actions**(파이썬·에이전트 PR), PC Claude Code Stop 훅 | **4** — 판정 행렬로 시너지를 기계 증명, 외부 환경 불필요 |
| **B7** `approval-gate` | (g) 승인 경계 | 4 (hooks·journal·budget, hobble 보조) | 6 | ~600 + ~600 | **최상** — 되돌릴 수 없는 행동(PR·발송·게시) | PC Claude Code 세션(Hermes는 `pre_gateway_dispatch` 별도 어댑터 필요, 미확인) | **4** — 피해 최상이나 훅 런타임 미확인 3건·승인 UI가 저장소 밖 |

---

## 3. 1순위·2순위 선정

### 3.1 1순위(최선) — **B1 무인 외부 호출 신뢰 파이프라인**, 새 폴더 `guarded-step/`

**선정 이유**

1. **피해 크기가 가장 크다.** 비교표에서 "최상"은 B1·B7 둘인데, B1이 막는 사고(중복 발송·결제, 죽은 다운스트림에 계속 과금)는 **사람이 자리에 없을 때** 일어나고 다음 날에야 드러난다(unattended-run-recovery ②).
2. **결합 대상 도구가 가장 성숙하다.** run-journal·budgetctl·circuit-guard 셋 다 종료 코드표가 README에 고정돼 있고(`run_journal/errors.py` `EXIT_NAMES`가 정본), selftest·doctor가 CI에서 돈다. 어댑터는 번역표만 쓰면 되고 기존 도구 수정이 **0**이다.
3. **아카이브의 적용 순서와 정확히 맞는다.** 12-05 인덱스 4주 순서 2주차 "런타임 가드 3종(`breaker`·`runlog`·`budgetctl`)"과 unattended-run-recovery 추천 순서 ②저널+워치독 ③타임아웃·서킷 ④예산이 바로 이 블록이다. 그 문서들이 설계 아이디어로 제안한 stdlib CLI 3개가 이제 실제 도구로 존재한다.
4. **다른 블록의 입력이 된다.** B5(관제)는 B1의 HELD·UNCERTAIN 신호를, B2·B7은 B1의 저널 원장 사용 방식을 그대로 재사용한다.

**첫 2주 안에 "동작하는 최소 증거"가 가능한 이유** — 필요한 것은 세 도구와 임시 디렉터리뿐이다(네트워크·API 키 불필요: 자식 명령을 스텁 스크립트로 대체). §1 B1 검증 방법의 통합 시나리오 ①~⑤가 그대로 수용 기준이 된다. 특히 ②"서킷 open 후 자식 마커 파일이 생기지 않음"과 ③"SIGKILL 후 재실행 안 됨"은 단독 도구로는 만들 수 없는 증거다. 1주차: 번역표 + 가짜 도구 단위 테스트, 2주차: 실제 3도구 통합 5시나리오 + CI 등록.

**실패 위험과 완화**

| 위험 | 완화 |
|---|---|
| 단계당 파이썬 서브프로세스 5~6회(각 40~120ms 기동, agent-hooks README 한계 수치) | 무인 cron 단계는 초 단위 지연에 둔감. 측정값을 리포트에 남기고, 문제가 되면 ① 사전 조회 생략 옵션 |
| 자식이 `GS_EXTERNAL_KEY`를 공급자에 안 넘기면 F1의 "보냈는지 조회"가 사람 몫 | 계약에 의무로 명시, `--pure` 미선언 단계의 실패는 기본 `unknown`(보수적) |
| `unknown` 기본값 때문에 NEEDS_HUMAN이 너무 자주 남 | `GS_RESULT_OUT`의 `effect:none` 선언 경로 제공 + B5가 건수를 추적(알림 피로는 unattended-run-recovery "네 가지만 울리게") |
| run-journal 미확인 2건(`step --json` 필드명, `fail --retryable`의 attempt 소모) | §4 Q3에서 코드로 확인 후 HELD 경로 확정 |

### 3.2 2순위(차선) — **B6 동결-격리 개발 루프 게이트**, 새 폴더 `dev-gate/`

**선정 이유**

1. **시너지가 판정 행렬로 기계 증명된다.** §1 B6 검증의 케이스 ②(merge-gate 단독 0, exec-critic이 7로 잡음)와 ③(exec-critic 단독 0, merge-gate가 시크릿으로 잡음)이 "따로 쓰면 놓친다"를 테스트 결과 자체로 남긴다. 사용자가 요구한 증빙 형식과 가장 가깝다.
2. **수치 근거가 가장 많다.** merge-gate 자체 실측 `tests_passed 0.95` vs `merge_ready 0.40`, 외부 연구 43%, exec-critic +11.4p/약한 테스트 −3.9p — 세 출처가 같은 방향을 가리킨다.
3. **외부 환경 없이 이 저장소에서 바로 돈다.** 대상 저장소(`agent-toolkit`)가 파이썬이고 에이전트 PR을 받는다. 오라클 서버(미확보)·승인 UI(저장소 밖)·구독 CLI 스냅샷(미확인) 같은 외부 의존이 없다.
4. **B7과의 동점(4점)을 가른 기준**: B7은 Claude Code 훅 런타임 미확인 3건과 control-room 승인 UI에 효과의 절반이 걸려 있어 2주 안 증거가 "리플레이 시뮬레이션" 수준에 머물 위험이 크다. B6은 CI 로그가 그대로 증거다.

**목적이 1순위와 겹치지 않음** — B1은 **배포된 작업이 실행되는 동안**(런타임, 외부 효과·비용)을, B6은 **코드가 머지되기 전**(개발 시점, 변경의 정당성)을 지킨다. 공유하는 도구가 하나도 없고(B1: run-journal·budgetctl·circuit-guard·stream-guard / B6: py-codegraph·exec-critic·merge-gate·agent-hooks), 공유하는 원장도 없다.

**첫 2주 안에 "동작하는 최소 증거"가 가능한 이유** — 1주차: 임시 git 저장소 픽스처 + 판정 행렬 7케이스. 2주차: 이 저장소 `ci.yml`에 PR job 1개 추가(번들 없는 PR은 WARN 상한이라 기존 PR을 막지 않음)하고, 실제 버그 1건으로 번들을 만들어 `qualify → freeze → verify → dev-gate` 전 경로를 CI 로그로 남긴다.

**실패 위험과 완화**

| 위험 | 완화 |
|---|---|
| 번들 작성 비용 때문에 아무도 번들을 안 써서 항상 WARN | 번들은 "에이전트에게 맡기는 버그 수정"에만 요구, 나머지는 WARN 상한을 정상으로 문서화 |
| 테스트 2회 실행(exec-critic 샌드박스 + merge-gate 격리)으로 CI 시간 증가 | `affected`로 merge-gate 쪽 테스트를 좁힘. 그래도 길면 §4 Q2(`--trust-report` 위임) 재검토 |
| Stop 훅 300초 예산 초과 | 훅에는 `--mode fast`만(테스트 미실행), 전체 판정은 CI |
| py-codegraph 파이썬 전용(campo TS 미지원) | ①을 건너뛰고 "영향 범위 미산출" WARN으로 표기 |

### 3.3 탈락 블록과 이유

- **B7 `approval-gate`** — 피해 크기는 1순위급이지만 훅 런타임 미확인 3건과 저장소 밖 승인 UI에 걸려 2주 증거가 약하다. **3순위로, B1 완료 직후** 같은 run-journal 사용 패턴을 재사용해 착수하는 것을 권한다.
- **B5 `ops-board`** — 위험은 최저지만 아무것도 막지 않는 관측 블록이고, B1의 HELD·UNCERTAIN 신호가 생긴 뒤에야 판정이 의미 있다.
- **B2 `output-intake`** — 게이트 품질은 output-guard 실측(false_pass 0)으로 이미 높지만, 효용이 shorts-pipeline·morning-radar 연결에 달려 있어 이 저장소 안 증거가 예제 수준에 머문다.
- **B4 `recall-pack`** — 실패 피해가 작고(사고가 아니라 비효율), 효용은 eval 전까지 주장할 수 없다.
- **B3 `cost-loop`** — 요청 스냅샷 배선이 저장소 밖에 있고 사용자 주 경로(구독 CLI)에서 확보 가능성이 미확인이라 착수 조건이 아직 없다.

---

## 4. 다음 단계로 넘길 것

### 4.1 1순위 `guarded-step/` — 코딩 Plan에서 답해야 할 질문

1. **호출 방식**: 세 도구를 서브프로세스(`python -m run_journal` 등)로만 부를 것인가(P1 유지, 단계당 기동 5~6회), 아니면 일부를 라이브러리 import로 바꿀 것인가? import는 "폴더 = 도구" 원칙을 깨므로, 택한다면 그 근거와 측정 지연을 적는다.
2. **도구 위치 해석**: 모노레포 형제 폴더(`../run-journal/bin/run-journal`)를 기본 경로로 쓸 것인가, `PATH`·설정 파일로만 받을 것인가? "하나만 받아 써도 된다"(루트 README)와 충돌하므로 `doctor`가 세 도구의 존재·버전을 검사하는 방식을 정한다.
3. **run-journal 계약 확인**: `step --json`의 세대·토큰 필드 이름, `fail --retryable`이 `attempt`를 소모하는지, `fail --effect none`이 예약된 intent를 `VOID`로 닫는지 — 코드(`run_journal/journal.py`)에서 확인하고 HELD 경로를 확정한다.
4. **DB 배치**: 세 원장을 각자 기본 경로(XDG/`~/.budgetctl`/설정)에 둘 것인가, `guarded-step.json` 하나에서 세 `--db`를 같은 디렉터리로 모을 것인가? 오라클·PC 양쪽의 경로와 백업(Litestream 등은 외부 도구)을 함께 정한다. 파일 공유는 하지 않는다(P3).
5. **정산 정책**: 자식이 usage를 보고하지 않으면 `reap`(`settle_est`)에 맡길 것인가, 즉시 추정액으로 `settle`할 것인가? 후자는 `drift` 표본을 오염시킨다(실측=추정 비율 1.0).
6. **effect 기본값**: `--pure` 미선언 단계의 실패를 항상 `unknown`으로 둘 것인가? NEEDS_HUMAN 빈도 상한과 `GS_RESULT_OUT` 선언 형식을 정한다.
7. **CI·selftest**: 루트 `ci.yml` `TOOLS`에 추가할 때 selftest를 가짜 도구로만 돌릴지, 형제 폴더의 실제 도구로 통합 시나리오까지 돌릴지(그 경우 "바뀐 도구만 돈다" 매트릭스에서 세 도구 변경 시에도 guarded-step을 돌리는 의존 규칙이 필요).
8. **Windows**: SIGKILL 시나리오(③)를 Windows CI에서 무엇으로 대체할지(`TerminateProcess`), 경로·인코딩은 `docs/WINDOWS.md` 규칙을 따를지.

### 4.2 2순위 `dev-gate/` — 코딩 Plan에서 답해야 할 질문

1. **테스트 실행 위임**: 테스트를 exec-critic 샌드박스와 merge-gate 격리에서 두 번 돌릴 것인가, exec-critic 결과를 merge-gate `--test-report`로 넘기고 `--trust-report`를 줄 것인가? 후자는 merge-gate가 일부러 막아 둔 "서명 없는 외부 리포트 신뢰"를 어댑터가 대신 보증하는 셈이므로 근거가 필요하다.
2. **번들 없는 PR 정책**: WARN 상한을 CI에서 실패로 볼 것인가, 통과로 볼 것인가? 에이전트 PR과 사람 PR을 구분할 방법(라벨·브랜치 접두)이 있는가?
3. **번들·토큰 관리**: exec-critic `attempt issue` 토큰은 "사람이 발급"이다. CI에서 쓸 때 토큰을 어디에 두는가(저장소 밖 `~/secure`, CI secret)? 번들 파일은 저장소에 커밋하는가?
4. **모노레포 단위**: 13개 도구 폴더마다 py-codegraph 인덱스·exec-critic 상태·merge-gate 설정을 따로 둘 것인가(루트 CI가 이미 폴더별 매트릭스)? `affected`를 폴더 경계 밖으로 넘기지 않는 규칙을 정한다.
5. **순환 비교 기준**: "새 순환만 BLOCK"을 하려면 base의 `cycles` 결과가 필요하다. base 체크아웃에 인덱스를 따로 만들 것인가, 순환 목록을 아티팩트로 캐시할 것인가? 인덱스(`.codegraph/`)는 커밋하지 않는다(code-graph-index "하지 말 것").
6. **Stop 훅 fast 모드 범위**: 300초 훅 예산(agent-hooks README) 안에서 무엇까지 돌릴지, fast 모드에서 WARN을 통과시키는 것이 hobble-audit의 `verify-ritual`(재확인 의식)로 잡히지 않는지.
7. **리뷰 용량 규칙**: `--max-lines 400`을 merge-gate의 기존 이상치 검사(`deletion_ratio_warn`·`max_file_bytes`)와 중복 없이 어떻게 둘지, 생성 파일·픽스처(`fixture_paths`)는 줄 수에서 뺄지.
8. **도그푸딩 측정**: 2주간 어떤 지표를 남길지 — 판정 분포, `caught_by` 도구별 건수, 단독 실행이었으면 놓쳤을 건수. 이 숫자가 §3.2 선정 이유 1의 사후 증거가 된다.
