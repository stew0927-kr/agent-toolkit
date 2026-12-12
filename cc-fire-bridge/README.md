# cc-fire-bridge

`control-room` 작업 한 건을 Claude Code 실행기(로컬 headless `claude -p` / 클라우드
`POST /v1/claude_code/routines/{id}/fire`)에 연결하고, **무엇이 실제로 돌았는지**를
`evidence.json`·비용·멱등키·승인 게이트로 SQLite WAL 원장에 남기는 독립 CLI다.
Python 3.10+ 표준 라이브러리만 쓰며(외부 패키지 0, `tomllib` 미사용) Windows와 Linux에서
같은 바이트·같은 종료 코드·같은 JSON을 낸다.

## 1. 무엇을 하는가 / 하지 않는가

하는 일: 한 작업 = 한 시도 = 한 행. 실행 전 게이트 12단계로 막고, 거절도 증거로 남기고,
응답을 못 받으면 `unconfirmed`로 남긴다(자동 재실행 금지). 돈은 microUSD 정수로만 센다.

| 하지 않는다 | 대신 |
|---|---|
| `control-room` 코드·설정·원장 읽기/쓰기 | 파일 계약 3개만 정의. `repo.path`는 HEAD·수용 기준 때문에 읽기만 |
| 프롬프트 의도 판정으로 금지 태그 자동 부여 | 태그는 `task.json` 선언. 어휘 스캔은 경고(`CFB-W002`)만 |
| 클라우드 세션 진행률·대화 수집 | 기본 `collect --from-file`. `--fetch`는 미검증 실험 플래그 |
| 자동 승인 | `cfb approve`를 사람이 실행해야 해시가 원장에 생긴다 |
| 재시도·서킷 브레이커 | `circuit-guard` 소관. 브리지는 POST를 재시도하지 않는다 |
| 예산 원장 재구현 | `budgetctl`이 정본. `gate`/`settle`/`void`만 부른다 |
| GitHub·PR·CI 조작 | 실행기가 한다. 브리지는 결과만 판정 |
| 종료 코드를 타 도구 규약에 맞추기 | 자기 계약(0/1/2/3/4/5/6). 감싸는 쪽에서 한 줄 변환 |

## 2. 5분 시작

```sh
# 0) 이 폴더에서 설치 없이 실행
./bin/cc-fire-bridge --version

# 1) 설정·작업·원장
cp examples/bridge.toml bridge.toml           # [repo].path 를 실제 저장소로 고친다
cp examples/task.example.json task.json      # task_id·prompt·수용 기준을 고친다
cfb init                                     # 원장 생성(멱등)

# 2) 계획(dry-run, 원장에 아무것도 쓰지 않는다)
cfb plan --task task.json --show-prompt

# 3) 실행 (로컬: 기본 --wait → 종료 후 자동 collect)
cfb fire --task task.json

# 4) 증거 확정 / 사람 해석
cfb collect --attempt att-…                  # --no-wait로 남긴 경우
cfb reconcile                                # N분 지난 시도를 unconfirmed로
cfb reconcile --resolve att-… --as failed --reason "세션이 사라졌습니다"

# 5) 보고
cfb report --since 7d
cfb status
```

`cfb`는 `cc-fire-bridge`의 별칭으로 쓰면 된다(`alias cfb=./bin/cc-fire-bridge`).

## 3. `bridge.toml` 키 표

`examples/bridge.toml`가 정본 예시다. 상대 경로는 **설정 파일이 있는 디렉터리** 기준이고,
비밀값은 절대 쓰지 않는다(환경변수 **이름**만).

| 키 | 기본 | 의미 |
|---|---|---|
| `bridge.version` | 필수 `1` | 스키마 버전 |
| `bridge.default_mode` | `local` | `local`\|`cloud` |
| `bridge.reconcile_after_min` | `20` | 5..1440 |
| `bridge.actor` | `""` | 감사 기록자(비우면 `$CFB_ACTOR`, 그다음 `local-user`) |
| `repo.path` | 필수 | 저장소 실제 경로(링크/정션 금지) |
| `repo.allow_dirty` | `false` | true여도 dirty는 경고만 |
| `ledger.dir` / `ledger.db` | `.cfb` / `ledger.db` | 원장 위치(저장소 **밖**) |
| `executor.local.command`/`args`/`prompt_arg`/`timeout_sec`/`model` | `claude`, `[-p,--output-format,json]`, false, 900, `""` | 로컬 headless 실행기 |
| `executor.cloud.base_url`/`routine_id`/`token_env`/`research_preview`/`anthropic_beta`/`timeout_sec`/`allow_insecure_loopback`/`body_extra_json` | `https://api.claude.ai`, `""`, `CFB_CLOUD_TOKEN`, true, `""`, 60, false, `""` | 클라우드 `/fire` |
| `limits.per_task_per_hour`/`per_account_per_hour`/`window_sec` | 30 / 100 / 3600 | 브리지 로컬 상한(서버 429의 1차 방어) |
| `budget.enabled`/`budgetctl`/`db`/`model`/`hard_cap_usd`/`ttl_sec`/`settle_estimate` | true, `budgetctl`, `~/.budgetctl/ledger.db`, `free-local`, `5.00`, 300, true | `budgetctl` 연동 |
| `journal.enabled`/`command`/`db`/`required`/`run_prefix`/`timeout_sec` | false, `run-journal`, `""`, false, `cfb`, 20 | `run-journal` 4단계(선택) |
| `redaction.extra_patterns`/`max_capture_bytes` | `[]` / 1 MiB | 추가 리다크션·캡처 상한. 백트래킹이 폭발하는 정규식(`(a+)+`, `(a|aa)+`)은 `CFB-E109`로 거절한다(실행기 출력에 그대로 적용되므로) |

표에 없는 키는 조용히 무시하지 않고 `CFB-E103`으로 거절한다.

## 4. `task.json` 작성법 (수용 기준 5종)

`schema`, `task_id`, `title`, `prompt`, `acceptance_criteria`, `forbidden_tags`,
`repo_head`, `max_cost_usd`가 필수다. `mode`·`notes`는 선택.

| kind | 필드 | 판정 |
|---|---|---|
| `file_exists` | `path` | 파일이 있으면 pass, 링크면 fail |
| `file_changed` | `path` | fire 시점 해시와 다르면 pass, 같으면 fail |
| `grep` | `path`, `pattern`, `min_matches`(1), `max_files`(500) | 줄 단위 일치 수 |
| `result_contains` | `value` | headless `result`에 문자열이 있으면 pass |
| `manual` | — | 항상 `unverified`(사람 몫) |

`forbidden_tags`는 `pay`/`send`/`delete`/`sign`만 된다. 태그가 있으면 `cfb approve`로
사람이 만든 승인 해시 없이는 fire가 `CFB-G006`으로 거절된다. 금지 태그가 없는데 승인
해시를 주면 경고(`CFB-W024`)만 낸다.

## 5. `evidence.json` 읽는 법 (control-room 계약)

파일은 `<ledger.dir>/evidence/<task_id>/<attempt_id>.json`(불변)과 `latest.json`
(그 작업의 현재 뷰) 두 가지다. 필드는 고정이며 추가하지 않는다.

- `status`: `planned|fired|collected|unconfirmed|failed|blocked`
- `cost.total_micros`: microUSD 정수, `usd`는 표시용, `source`는
  `headless_json|estimate|none|unknown`
- `acceptance.overall`: `pass|fail|unverified|not_run` — 실행 성공(`collected`)과
  별개다
- `error`: 거절·실패 코드(`CFB-G…`/`CFB-X…`)
- `warnings`: `CFB-W…`만

`examples/evidence.example.json`이 스키마 정본이고, 테스트가 실제 산출물과 키 집합을
비교한다.

## 6. 명령 11개 요약 + 종료 코드

| 명령 | 쓰기 | 종료 |
|---|---|---|
| `init` | 원장 생성 | 0 / 3 / 4 / 5 |
| `plan --task` | 없음 | 0 / 2(거절) / 3 |
| `fire --task` | 예 | 0(collected·fired) / 1(failed·unconfirmed) / 2(blocked) |
| `collect --attempt` | 예 | 0(collected) / 1(failed) / 3 |
| `reconcile [--resolve]` | 조건부 | 0 / 1(전이 있음) / 3 |
| `approve --task --reason` | 예 | 0 / 3 |
| `report` | `--record`만 | 0 / 1(경고) |
| `status` | 없음 | 0 / 1(경고) |
| `doctor` | 없음 | 0 / 1(WARN) / 5(FAIL) |
| `selftest` | 임시 디렉터리 | 0 / 6 |
| `version` | 없음 | 0 |

공통 종료 코드: `0` ok, `1` 경고/실패, `2` 호출하지 않고 거절, `3` 사용법·입력,
`4` 사용 불가, `5` 무결성, `6` 내부, `130` 중단.

stdout은 **JSON 봉투 1개**(`cfb-cli/1`)이고 진행 로그는 stderr로만 나간다.
`--json`이 없으면 사람용 요약을 stdout에 쓴다.

> `cron-guard wrap`·`circuit-guard run`은 브리지의 2(거절)를 실패로 읽는다. 예약 실행은
> 다음 한 줄로 감싼다(POSIX):
> `cfb fire --task "$TASK" --json >$OUT 2>$ERR; rc=$?; case $rc in 2) exit 3;; 1) exit 2;; *) exit $rc;; esac`

## 7. 안전 규칙

1. **호출 전 fail-closed**: 설정·작업·저장소·dirty·preview·태그/승인·모드·비용·중복·
   상한·예산·일지 12단계를 통과해야 fire가 호출한다.
2. **승인은 사람이**: `cfb approve --task … --reason "8자 이상"`이 원장에 해시를 만들고,
   `fire --approval-hash`가 그 행을 대조한다(1회용·만료·모드 포함 digest).
3. **미확인은 자동 종결하지 않는다**: `unconfirmed`는 재실행 금지. 늦은 `collect` 또는
   `reconcile --resolve`만 닫는다.
4. **비밀값 3중 차단**: 설정에는 이름만, 기록 직전 리다크션, 출력 직전 새니타이즈.
   `assert_redacted`가 하나라도 남으면 기록을 거부한다(`CFB-X013`).
5. **경로 봉인**: 입력은 `resolve_input`, 출력은 `check_out_path`. 링크/정션은 읽지도
   쓰지도 않는다. `--task`도 링크를 따라 읽지 않고(`check_input_file`), `ledger.db`·
   `evidence/<task>`가 링크로 바뀌었으면 그 너머에 쓰지 않는다.
6. **원장은 정본**: 증거 파일은 밖으로 내보내는 사본이고, `report`·`status`는 원장에서만
   계산한다.

## 8. 트러블슈팅

| 증상 | 원인 / 조치 |
|---|---|
| `CFB-G011` 같은 작업이 이미 진행/완료 | 같은 작업·HEAD·프롬프트·모드의 살아 있는 시도가 있다. `cfb status`로 확인. `unconfirmed`면 `cfb reconcile` 먼저. `collected` 뒤 재실행은 `--again --reason` |
| `CFB-G006` 금지 태그 | `cfb approve --task … --reason …` → `fire --approval-hash …`. 승인은 모드별로 따로다 |
| `CFB-G007` 승인 무효 | 만료·재사용·HEAD 변경·프롬프트 변경 중 하나. 다시 approve |
| `CFB-G001`/`G016` 예산 | `budgetctl` 설치·`[budget]`·단가 등록(`price list`)·TTL(1~86400) 확인 |
| `CFB-D001` 원장 없음 | `cfb init` |
| `CFB-D005` 원장 잠금 | 다른 프로세스가 쓰기 트랜잭션을 잡고 있다. `busy_timeout`(5초)×4회 뒤 실패하며, 잠금이 풀린 뒤 다시 실행하면 된다 |
| `CFB-D003` 이 도구의 원장이 아님 | `ledger.dir`가 다른 도구(budgetctl 등)의 DB를 가리킨다 |
| `CFB-D004` 체인 손상 | 백업부터. `cfb doctor`로 D08·D09 확인 |
| `CFB-D007` 루트 불일치 | 저장소를 옮겼거나 설정이 바뀌었다. 새 원장을 만든다 |
| `CFB-X002` 실행기 없음 | `[executor.local].command`·PATH |
| `CFB-X003` 시간 초과 | `timeout_sec`를 늘리거나 작업을 줄인다 |
| `CFB-X005` headless JSON 없음 | `--output-format json` 확인. 실행은 됐으므로 `failed`로 남는다 |
| `CFB-X007`/`X008`/`X009` 서버 | 4xx는 거절(blocked), 5xx는 미확인. 재실행 금지, `reconcile` |
| `CFB-X012` 증거 쓰기 실패 | 디스크·권한. 상태는 그대로 남고 `reconcile`이 다시 잡는다 |
| `CFB-X013` 리다크션 실패 | 걸린 패턴 이름만 보고된다(값은 로그에 없다). 출력을 줄이거나 `extra_patterns` 확인 |
| `CFB-W001` dirty | `allow_dirty`와 무관하게 진행. 필요하면 커밋 후 실행 |
| `CFB-W005` 정산 실패 | `budgetctl status`로 예약 확인, `cfb reconcile` 재시도 |
| `CFB-W017` HEAD 미해석 | git이 없거나 `.git`이 깨졌다. `plan`은 경고, `fire`는 `E108` |

## 9. 알려진 한계

1. 클라우드 `/fire`는 research preview + 유료 플랜 전제다. 계약은 가짜 서버로만
   검증했고 실제 스키마는 가정(A1)이다.
2. 세션 상태 조회는 미검증이다. 클라우드 결과 수집은 사람이 내려받은 파일
   (`--from-file`)이 기본 경로다.
3. 로컬 실행은 구독 사용량을 소비한다. `total_cost_usd`는 API 환산 추정치이고 실제
   청구액이 아니다.
4. 승인은 규율이지 인증이 아니다. `cfb approve`를 실행할 수 있는 사람은 승인할 수 있다.
5. 상한 검사와 스폰 사이에 수 ms 경합 창이 남는다. 예산 게이트가 2차 방어다.
6. 프롬프트 원문을 저장하지 않는다. 재현은 `task.json` + 프롬프트 해시로만.
7. 병렬 **작업** 실행은 지원하지 않는다. 같은 원장에 여러 프로세스가 써도 WAL·
   `BEGIN IMMEDIATE`·`busy_timeout`으로 직렬화되고 손실은 없지만, 동시 작업을 돌리면
   `D005`/`G011`이 잦아진다.
8. 수용 기준은 선언된 5종만 판정한다. "코드 품질" 같은 것은 `manual`이다.
9. 로컬 사용자 = 신. 원장 파일을 통째로 갈아 끼우고 앵커까지 다시 쓰면 막을 수 없다.
   이 도구는 실수와 실행기 출력을 막지, 같은 계정의 적대자를 막지 않는다.

## 10. 개발: 테스트·CI

```sh
python3 -m unittest discover -s tests -v          # 400개
python3 -W error::ResourceWarning -X dev -m unittest discover -s tests
python3 -m cc_fire_bridge selftest --json         # S01~S12, 네트워크 0(loopback만)
python3 -m cc_fire_bridge doctor --json           # D01~D17
```

- 테스트는 실제 `claude`·실제 네트워크를 쓰지 않는다(`tests/fake_claude.py`·
  `tests/fake_server.py`·`fake_budgetctl`·`fake_journal`). 단 `tests/test_real_integration.py`는
  같은 모노레포의 실제 `budgetctl`·`run-journal` CLI를 붙여 `gate→settle/void`·
  `start→step→intent→complete`를 실측한다(이웃 도구가 없는 단독 체크아웃에서는 skip).
- CI는 ubuntu + windows에서 위 명령을 돌린다. POSIX 전용 항목(신호·심볼릭 링크·
  실행 비트)은 사유를 남기고 skip한다.
- 설계 정본은 `docs/PLAN.md`(v1.1), 구조 요약은 `docs/ARCHITECTURE.md`.
