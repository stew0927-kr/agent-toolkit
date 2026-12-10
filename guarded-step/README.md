# guarded-step 🧱

**"안 불렀나, 불렀는데 결과를 모르나?"** — 무인 작업의 외부 호출 **한 단계**를
`circuit-guard`(서킷) · `run-journal`(저널) · `budgetctl`(예산)로 감싸고,
서로 다른 종료 코드를 블록 코드 **0/10/20/30/40/1/2** 하나로 번역한다.

파이썬 3.10+ 표준 라이브러리만 씁니다. 설치·의존성·네트워크가 없습니다.
기존 13개 도구 코드는 **한 줄도** 바꾸지 않았습니다.

## 보장하는 것

1. **HELD(20)** 이면 자식은 한 번도 실행되지 않았다.
2. **NEEDS_HUMAN(40)** 이후 같은 단계는 자동으로 다시 실행되지 않는다.
3. 하위 도구의 예상 밖 응답은 절대 성공(0)·SKIPPED(10)·HELD(20)가 되지 않는다.

## 필요한 도구

| 도구 | 필수? | 쓰임 |
|---|---|---|
| `run-journal` | 항상 | 선점·intent·완료/실패 기록 |
| `circuit-guard` | 항상 | 사전 조회 + 자식 감싸기 |
| `budgetctl` | `budget` 단계가 있을 때 | 예약·정산·킬/쿨다운 |
| `stream-guard` | `kind: "sse"` 단계가 있을 때 | SSE 소비·재개 |

탐색 순서: **환경변수(`GS_TOOL_*`) → `--tool`/설정 `tools` → 모노레포 형제 폴더
→ PATH**. `--tool`·설정으로 준 경로가 없으면 다른 도구로 조용히 대체하지 않고
`GS-U020`(exit 1)로 멈춘다. `GS_NO_SIBLING=1` 이면 형제 폴더 탐색을 끈다.

## 설치 없이 실행

```bash
cd agent-toolkit/guarded-step
python -m guarded_step --help
python -m guarded_step selftest          # 가짜 도구로 12/12 (외부 도구 불필요)
python -m guarded_step doctor --json     # 도구·설정·DB 점검
```

다른 곳의 도구만 받아 쓸 때:

```bash
export GS_TOOL_RUN_JOURNAL=/opt/tools/run-journal
export GS_TOOL_BUDGETCTL=/opt/tools/budgetctl
export GS_TOOL_CIRCUIT_GUARD=/opt/tools/circuit-guard
```

`bin/guarded-step`(POSIX) · `bin/guarded-step.cmd`(Windows) 래퍼도 있다.

## 명령

| 명령 | 인자 | 종료 코드 |
|---|---|---|
| `run` | `--run R --step S [--key-input F] [--no-precheck] [--timing] [--tee] -- CMD…` | 0/10/20/30/40/1/2 |
| `status` | `[--run R] [--step S] [--since 24h] [--limit 50]` | 0/20/40/1/2 |
| `doctor` | `[--strict]` | 0/10/20/1 |
| `selftest` | `[--keep] [--only S05]` | 0/7/1 |
| `replay` | `--run R --step S --gen G` 또는 `--ctx PATH` | 0/7/1/2 |
| `_exec`(내부) | `--ctx PATH` | 자식 종료 코드, intent 실패 86 |

공통 옵션(`--config`·`--home`·`--tool`·`--json`·`--verbose`·`--version`)은
명령 **앞**에 온다. `--json` 은 한 줄 JSON, 오류는
`{"error":{"code","message"},"exit":N}`.

```bash
python -m guarded_step --config guarded-step.json --json run \
    --run daily-mail-20261212 --step send_mail \
    --key-input inputs/mail.json \
    -- python scripts/send_mail.py --list inputs/mail.json
```

## 종료 코드

| 코드 | 이름 | 뜻 | cron이 할 일 |
|---:|---|---|---|
| 0 | OK | 자식이 성공했고 저널에 완료 기록 | 다음 주기 |
| 10 | SKIPPED | 같은 키로 이미 완료 | 다음 주기 |
| 20 | HELD | 서킷·예산·다른 워커 때문에 **부르지 않음** | 다음 주기 |
| 30 | FAILED | **불렀고** 실패. 결과 모름이면 다음 실행은 40 | 실패 집계 |
| 40 | NEEDS_HUMAN | 결과를 모르거나 기록 실패 — 자동 재실행 금지 | 사람 확인 |
| 1 | USAGE | 설정·인자 오류 | 고친다 |
| 2 | ERROR | 판정 불가(자식 미실행이 확실) | 조사 |

사람용 출력은 한 줄 + (40일 때) `확인:`·`정리:` 명령 두 줄이다. 진단·경고는
stderr로, 자식 출력은 `logs/` 로만 간다(`--tee`면 stderr에도).

## 자식 계약

자식 프로세스에는 다섯 변수가 간다. `GS_` 접두는 예약어다.

| 변수 | 값 | 의무 |
|---|---|---|
| `GS_RUN` / `GS_STEP` | run/step id | 로그 상관(의무 없음) |
| `GS_EXTERNAL_KEY` | `gs/<run>/<step>` | 외부 API에 **멱등 키**로 전달 |
| `GS_USAGE_OUT` | `ctx/…usage.jsonl` | 과금 호출마다 `{"actual_usd":"0.0123"}` 한 줄 append |
| `GS_RESULT_OUT` | `ctx/…result.json` | 성공 `{"ref":"ID","effect":"applied"}`, 효과 없음 `{"effect":"none"}` |

`effect: "none"` 은 **외부 호출을 시작하기 전에 판단할 수 있을 때만** 쓴다.
거짓 `none` 은 재시도 세대가 다시 보내게 만든다. 자식이 이 두 파일을 쓰지 않으면
`GS-W021`·`GS-W022` 경고와 함께 비-pure 단계는 `effect: applied`로 기록되고,
실패 경로에서는 `unknown` 으로 남는다(절대 `none` 으로 추정하지 않는다).

## 설정 파일

`guarded-step.json` (모르는 키는 오류 — 오타 방지):

```json
{
  "version": 1,
  "home": null,
  "tools": {"run-journal": null, "budgetctl": null,
            "circuit-guard": null, "stream-guard": null},
  "defaults": {"timeout": 10, "max_elapsed": 30, "retry": 1, "idempotent": false,
               "pure": false, "max_attempts": 3, "precheck": true,
               "lease_margin_s": 60, "budget_ttl_margin_s": 120,
               "cooldown": {"threshold": 3, "cooldown_sec": 600},
               "log_limit_bytes": 1048576, "subprocess_timeout_s": 30},
  "circuit_config": null,
  "steps": {
    "fetch_feed": {"breaker": "rss_feed_a", "pure": true, "retry": 2,
                   "idempotent": true, "max_elapsed": 25},
    "send_mail": {"breaker": "gmail_api", "pure": false, "timeout": 15,
                  "max_elapsed": 40, "max_attempts": 2, "key_input_required": true}
  }
}
```

`circuit_config` 는 circuit-guard 에 `--config` 로 넘길 설정 파일 경로다(브레이커
임계값). `kind: "sse"` 단계는 `pure: true` 만 허용하고 `sse` 객체
(`url`·`method`·`headers_env`(헤더→**환경변수 이름**)·`data_file`·`text_path`·
`require_done`)를 쓴다.

## 상태 디렉터리와 백업

기본 `GS_HOME`: Linux `$XDG_STATE_HOME/guarded-step`(없으면
`~/.local/state/guarded-step`), Windows `%LOCALAPPDATA%\guarded-step`.
`--home` 또는 `GS_HOME` 으로 바꾼다.

```text
GS_HOME/
├── journal.db (+anchor)     run-journal
├── budget.db                budgetctl
├── circuit.db               circuit-guard (CIRCUIT_GUARD_DB)
├── stream/<run>.<step>/     stream-guard 부분 결과
├── tokens/<run>/<step>.g<gen>
├── ctx/<run>/<step>.g<gen>.json|.child.json|.started|.verdict.json|.usage.jsonl|.result.json
└── logs/<run>/<step>.g<gen>.out|.err   (각 1 MiB 상한, 스트리밍 기록)
```

**백업은 디렉터리 통째로** 한다(`-wal`·`-shm`·`journal.anchor` 포함). 한 파일만
복원하면 세 원장의 시점이 어긋난다. 복원 뒤 `guarded-step doctor` →
`run-journal inspect --uncertain` 순으로 확인한다. 정리는 운영자 몫:

```bash
find "$GS_HOME/ctx" "$GS_HOME/logs" -mtime +30 -delete
```

## 한계

- 외부 효과의 **정확히 한 번**은 보장하지 않는다(run-journal README와 같다).
  `GS_EXTERNAL_KEY` 를 공급자에 넘겼는지는 확인할 수 없다.
- 40 이후 공급자 쪽 확인 자동화(선조회 훅)는 범위 밖이다.
- 자식이 `GS_USAGE_OUT` 을 쓰지 않으면 예산은 예약 TTL 뒤 추정액으로 정산된다.
- 하위 도구 호출 하나가 `subprocess_timeout_s` 를 넘으면 상태를 모른 채 2/40으로
  끝난다(fail-closed).
- 스케줄링·알림·DAG 는 이 도구의 일이 아니다(`cron-guard`·B5 `ops-board` 몫).
- `kind: "sse"` 는 비용만 있는 스트림을 전제한다. 외부 효과가 있으면 `cmd` 로
  직접 책임진다.

## 개발

```bash
python -m unittest discover -s tests -v       # 단위 + 전수 행렬 + 통합
GUARDED_STEP_REQUIRE_TOOLS=1 python -m unittest discover -s tests
python -m guarded_step selftest
python -m guarded_step doctor --json
```

- 테스트: 번역 행렬 전수(0~255) · 496잎 DFS · 에지케이스 E01~E29 · 통합 16개 ·
  selftest 12개.
- 설계 정본: `docs/ARCHITECTURE.md`(행렬·에지 표). 하위 도구의 굳어진 동작:
  `docs/UPSTREAM.md`. 오버헤드: `reports/timing.md`.
- Python 3.10 하한: `tomllib`·`ExceptionGroup`·`datetime.UTC`·`TaskGroup` 금지.
