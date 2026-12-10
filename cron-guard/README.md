# cron-guard 🛡️

**"끈 것만 있고 켠 게 없었다"** — 자동화를 갈아탄 뒤 조용히 사라진 예약 작업을 찾아내고, 남은 작업의 마지막 성공 시각을 지키는 무인 자동화 등록·이관 체크 도구입니다.

예약 작업의 실패는 두 층입니다. **돌다가 멈춘 것**(마지막 성공이 오래됨)과 **아예 시작되지 않은 것**(스케줄이 등록되지 않음)입니다. 실패 알림은 실행이 있어야 울리므로, 등록·활성화·첫 실행은 그 앞의 별도 층입니다. cron-guard는 그 층을 SQLite 원장에 남기고 네 가지로 판정합니다.

- **이관 갭** — 구환경에서 껐는데 신환경에 없음(`DISABLED_NOT_MIGRATED`), 등록·활성화됐지만 첫 실행 0회(`REGISTERED_NEVER_RAN`)
- **지연·침묵** — 마지막 성공이 `주기 + 유예`를 넘김(`STALE_OR_SILENT`), 연속 실패(`CONSECUTIVE_FAILURES`)
- **실행 원장** — 명령을 감싸 실행하고 소요시간·exit code·출력 요약·`done_line`·산출물 해시를 한 트랜잭션으로 기록
- **트랜잭셔널 아웃박스** — 경고를 원장과 같은 SQLite에 적재한 뒤 HTTP webhook으로 발송, 실패 시 백오프 재시도

SQLite는 **WAL 모드 + busy_timeout + 외래키 + 명시적 `BEGIN IMMEDIATE`**로 씁니다. 런타임은 **파이썬 3.10+ 표준 라이브러리만** 사용합니다(외부 패키지 0개, 설치·네트워크 불필요).

---

## 30초 시작

```bash
cd repos/cron-guard

# 1. 원장 초기화 (없으면 다른 명령도 자동 초기화)
python -m cron_guard init --db data/cron-guard.db

# 2. 감시할 작업 등록: 30분마다 돌아야 하고, 5분까지 봐준다
python -m cron_guard register \
  --id blog-nightly --name "새벽 블로그 예약" \
  --interval 1800 --grace 300 \
  --schedule "30 0 * * *" \
  --owner junhyeok --done-line "예약 1건 이상, 공개 0건"

# 3. 실행을 감싼다 (성공/실패·소요시간·출력 꼬리·done_line 자동 기록)
python -m cron_guard wrap blog-nightly -- python3 scripts/publish.py --dry-run

# 4. 전체 점검: 0 OK / 10 WARN_STALE / 20 CRITICAL_MISSING
python -m cron_guard check

# 5. 이관 대조: 구환경 job 목록(before.json)과 현재 원장 비교
python -m cron_guard migration-audit --before examples/before.json --apply --plan 2026-12-04-cutover

# 6. 현황판 (Markdown 또는 JSON)
python -m cron_guard board
python -m cron_guard board --format json --out reports/board.json

# 7. 아웃박스 발송 (dry-run 먼저)
python -m cron_guard flush-outbox --dry-run
python -m cron_guard flush-outbox --url https://hooks.example.com/cron-guard
```

Windows에서는 `bin\cron-guard.cmd`, POSIX에서는 `bin/cron-guard`로도 실행합니다.

콘솔 출력 예:

```
cron-guard 1.0.0  db=data/cron-guard.db  jobs 4 (enabled 3)
  OK        blog-nightly        last success 12m ago  deadline 35m
  WARN      report-hourly       STALE_OR_SILENT  silence 2h18m > deadline 1h5m
  CRITICAL  sync-legacy         REGISTERED_NEVER_RAN  enabled but 0 runs
  CRITICAL  -                   DISABLED_NOT_MIGRATED  legacy job 'old-publish' was disabled 2d ago, absent in new env
  outbox 2 pending (oldest 6m)
  verdict CRITICAL_MISSING (20)  gaps 2  stale 1  failing 0
```

## 명령

| 명령 | 하는 일 | 종료 코드 |
|---|---|---|
| `init` | DB·스키마 생성(멱등) | 0 · 2 |
| `register` | 작업 등록(주기·유예·소유자·done_line) | 0 · 2 |
| `enable` / `disable` | 활성/비활성 (비활성은 사유 기록) | 0 · 2 |
| `unregister` | 작업 삭제(실행 이력 함께 삭제, `--yes` 필요) | 0 · 2 |
| `wrap` | 임의 명령 실행 + 원장 기록 | 명령의 exit code (타임아웃 124) |
| `check` | 활성 작업 전체 상태 점검 + 이상 시 아웃박스 적재 | 0 · 10 · 20 · 2 |
| `migration-audit` | `before.json` ↔ 원장 대조, 갭 4종 탐지 | 0 · 10 · 20 · 2 |
| `migration-verify` | 이관 4줄(새 작업·첫 실행 예정·확인자) 기록 | 0 · 2 |
| `migration-ack` | 의도적 폐기(`--retired`)·확인 완료 표시 | 0 · 2 |
| `board` | 최근 실행·지연·미이관·아웃박스 현황판 | 0 · 2 |
| `flush-outbox` | 아웃박스 발송(`--dry-run` 지원) | 0 · 10(일부 실패) · 2 |
| `outbox` | 아웃박스 목록(상태 필터) | 0 · 2 |
| `version` | 버전 출력 | 0 |

### 종료 코드

| 코드 | 이름 | 의미 |
|---:|---|---|
| 0 | `OK` | 이상 없음 |
| 10 | `WARN_STALE` | 지연·연속 실패 등 사람이 볼 경고 |
| 20 | `CRITICAL_MISSING` | 미이관·첫 실행 0회 등 "없음" 계열 |
| 2 | 설정·사용법 오류 | 잘못된 인자, 없는 job, 깨진 before.json |
| 3 | 내부 실행 오류 | DB 손상 등 예기치 않은 실패 |

`wrap`은 감싼 명령의 종료 코드를 그대로 돌려줍니다(타임아웃 124, 시그널 종료는 `128+signal` = 예: SIGKILL 137). cron이 실패를 알아채게 하려는 의도입니다.

같은 job에 `running` 실행이 남아 있으면 새 실행은 **거부**합니다(중복 부작용 방지, exit 2). 의도적으로 겹쳐 돌리려면 `--allow-overlap`을 쓰세요.

**옵션은 `JOB` 앞에 둡니다** — `--` 뒤는 전부 명령으로 넘깁니다.

```bash
cron-guard wrap --timeout 5m --artifact 'out/*.md' blog-nightly -- python scripts/publish.py
```

## 판정 규칙

작업마다 **기한(deadline)**을 계산합니다.

```
deadline = expected_interval_sec + grace_sec
silence  = now - last_success_at        # 성공이 한 번도 없으면 now - first_run_at
```

| 코드 | 조건 | 기본 심각도 |
|---|---|---|
| `DISABLED_NOT_MIGRATED` | `before.json`에서 `enabled: false`인데 신환경 원장에 없음 | **critical** |
| `MISSING_ACTIVE_LEGACY` | `before.json`에서 `enabled: true`인데 신환경 원장에 없음 (확장) | **critical** |
| `REGISTERED_NEVER_RAN` | `enabled`, 실행 시작 0회, 첫 실행 예정 시각이 지났거나 미지정 | **critical** |
| `STALE_OR_SILENT` | `silence > deadline` — `deadline × 3` 초과 시 critical로 승격 | warn |
| `CONSECUTIVE_FAILURES` | `consecutive_failures ≥ 3` — `≥ 5`면 critical로 승격 | warn |
| `RUN_STUCK` | `running` 상태로 기한을 넘긴 실행이 있음 (확장) | warn |
| `FIRST_RUN_PENDING` | 첫 실행 예정 시각이 아직 오지 않음 | info (종료 코드 영향 없음) |

`check`의 종료 코드는 발견된 심각도의 최댓값입니다. `--no-enqueue`로 아웃박스 적재만 끌 수 있습니다.

### 이관 4줄

`migration-verify`가 데이터로 남기는 체크리스트입니다.

| 항목 | 필드 | 의미 |
|---|---|---|
| ① 끄는 시각 | `migration_plans.cutover_at` | 구환경을 멈춘 시각 |
| ② 새 작업 이름 | `migration_items.new_job_id` | 신환경 job id |
| ③ 첫 실행 예정 | `migration_items.expected_first_run_at` | 이 시각 전에는 `FIRST_RUN_PENDING` |
| ④ 확인하는 사람 | `migration_items.verified_by` / `verified_at` | 첫 실행을 실제로 본 사람 |

```bash
python -m cron_guard migration-verify --plan 2026-12-04-cutover \
  --legacy old-publish --new-job blog-nightly \
  --expected-first-run 2026-12-05T00:30:00+09:00 \
  --verified-by junhyeok --mark-verified
```

의도적으로 다시 켜지 않을 작업은 `migration-ack --retired`로 갭에서 내립니다(사유 필수).

## 아웃박스

경고는 **원장과 같은 트랜잭션**에 적재됩니다. 알림을 보내다 죽어도 경고가 사라지지 않습니다.

- `dedupe_key` = `코드:job_id:YYYY-MM-DD` — 같은 경고가 점검마다 쌓이지 않습니다.
- `flush-outbox`는 `pending`/`failed` 중 `next_attempt_at ≤ now`인 항목만 집습니다.
- 실패 시 `next_attempt_at = now + base × 2^(attempts-1)`(최대 3600초), `max_attempts`(기본 8)를 넘으면 `dead`.
- 발송 중(`sending`)에 프로세스가 죽은 항목은 `claim_ttl`(기본 300초) 뒤 회수됩니다.
- webhook 본문은 `{"topic", "created_at", "payload"}` JSON, `Content-Type: application/json`입니다.

## 설정 (`cron-guard.json`)

없으면 기본값으로 동작합니다. `--config`로 다른 파일을 지정할 수 있고, 환경변수 `CRON_GUARD_CONFIG`·`CRON_GUARD_DB`도 받습니다. 상대 `db_path`는 설정 파일 위치 기준입니다. `--now`에 오프셋 없는 시각을 주면 표시 시간대(기본 Asia/Seoul)로 해석합니다.

```json
{
  "version": 1,
  "db_path": "data/cron-guard.db",
  "display_tz": "Asia/Seoul",
  "busy_timeout_ms": 5000,
  "default_grace_sec": 300,
  "failure_threshold": 3,
  "critical_failure_threshold": 5,
  "stale_critical_multiplier": 3,
  "stdout_tail_bytes": 4096,
  "stderr_tail_bytes": 4096,
  "run_stale_sec": 43200,
  "outbox": {
    "max_attempts": 8,
    "base_backoff_sec": 30,
    "max_backoff_sec": 3600,
    "claim_ttl_sec": 300,
    "timeout_sec": 10,
    "webhook_url": null
  },
  "board": { "recent_runs": 3 }
}
```

## 1차 감사 반영 (2026-12-06)

| 항목 | 지금 동작 |
|---|---|
| 같은 job 동시 실행 | `start_run`이 `running` 행을 검사해 거부(기본). `--allow-overlap`/`allow_overlap=True`로만 허용 |
| 죽은 실행(orphan) | `running` 상태로 `run_stale_sec`(기본 12시간)를 넘기면 `error(orphaned)`로 닫고, `consecutive_failures`를 올리고, `run.failed` 아웃박스를 적재. `check`와 다음 `start_run`에서 회수 |
| 스키마 버전 | 다른 버전의 DB를 열면 표식을 덮어쓰지 않고 exit 2로 거부 |
| done_line | 명령 출력에 실제로 나온 경우에만 기록. 없으면 `done_line missing from output` 요약 |
| 시그널 종료 | `-9` 대신 `137`로 기록·반환 |
| 없는 `--cwd` | 원장을 더럽히지 않고 exit 2 |
| `--schedule` | 5필드 cron이면 실제 최대/최소 간격을 계산해 `--interval`과 대조해 경고 |
| 이관 매칭 | 같은 id인데 이름·스케줄이 모두 다르면 `W_ID_REUSED`(warn) |
| RUN_STUCK | `warn` → `critical` (기한을 넘긴 running은 결과가 없는 것) |
| 아웃박스 | `due_items`가 SQL에서 `next_attempt_at` 순으로 뽑아 1000건 넘는 대기열에서도 가장 오래된 항목을 놓치지 않음. `complete_outbox`/`fail_outbox`는 `sending`/`sent` 상태를 확인(CAS)해 늦은 결과가 상태를 뒤집지 않음 |

## 한계 (설계상 받아들인 것)

- 자식 프로세스의 stdout/stderr를 **메모리에 모은 뒤** 해시·꼬리를 만듭니다. 수 GB를 쏟는 배치는 그 전에 메모리를 씁니다(로그를 파일로 돌리는 것이 권장).
- orphan 회수는 **시간 기준**입니다(`run_stale_sec`). 12시간 넘게 정상적으로 도는 작업은 회수 대상이 되므로 `run_stale_sec`을 늘리세요. 회수 후 늦게 끝난 원래 프로세스의 `finish_run`은 "이미 끝난 실행"으로 거부됩니다.
- `--schedule`은 장식이 아니라 대조 대상이지만, 5필드 cron만 해석합니다. `@daily` 같은 매크로나 6필드(초 포함)는 경고 문구만 냅니다.
- `display_tz`가 IANA DB 없는 Windows에서 DST 지역이면 KST로 표시됩니다(`tzdata` 설치 권장).

## 실측

`bash scripts/self_demo.sh`가 임시 원장에서 `init → register → wrap → migration-audit → check → board` 전 과정을 실제로 실행하고, 그 출력이 [`reports/self-demo.md`](reports/self-demo.md)가 됩니다. 현황판 원문은 [`reports/demo-board.md`](reports/demo-board.md)에 있습니다.

| 단계 | 실제 결과 |
|---|---|
| 첫 실행 0회 점검 | `check` exit 20 |
| 이관 갭 3종 대조 | `migration-audit` exit 20 |
| 4줄 기록·폐기 표시 후 재대조 | exit 0 |
| 지연 판정 40분 / 4시간 | exit 10 / 20 |
| 테스트 | `python -m unittest discover -s tests` 196개 통과 |

## 구조

```
cron_guard/
  ledger.py      # SQLite WAL 원장: jobs/runs/migration_plans/outbox
  migration.py   # before.json 대조, 갭 4종 + 지연/실패 판정
  runner.py      # wrap: 명령 실행·출력 꼬리·산출물 해시·done_line
  board.py       # Markdown/JSON 현황판
  outbox.py      # 적재·클레임·백오프 재시도·webhook 발송
  config.py      # 설정 로드·검증
  timeutil.py    # UTC 저장·KST 표시·기간 파싱
  errors.py      # 오류 계층(설정오류 2 / 내부오류 3)
  cli.py         # 서브커맨드·종료 코드
scripts/self_demo.sh  # 실측 재현 스크립트
tests/           # unittest, 표준 라이브러리만, 오프라인
examples/        # before.json 예시
reports/         # 실측 리포트(self-demo, demo-board)
```

설계는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), 단계별 계획과 검증 기준은 [`docs/PLAN.md`](docs/PLAN.md)를 보세요.

## 하지 않는 것

- 스케줄러가 아닙니다. cron·systemd·작업 스케줄러가 부르는 쪽이고, cron-guard는 **불렸는지·성공했는지**를 기록·판정합니다.
- 여러 프로세스가 같은 DB에 동시에 쓰는 클러스터가 아닙니다. SQLite의 단일 writer 제약을 그대로 두고, WAL + 짧은 트랜잭션으로 버팁니다.
- 알림 채널을 직접 만들지 않습니다. HTTP webhook 하나만 쏘고, 슬랙·메일 연동은 받는 쪽 몫입니다.

## 최근 수정 (2026-12-11)

- `* * * * *`처럼 자주 도는 cron이 5,000히트 상한에서 잘려 **거짓 "최대 간격 10일"** 경고를 내던 문제를 고쳤다(전 구간 스캔).
- `wrap --now`(재현 시계)에서 `finished_at`·`last_success_at`이 실제 벽시계로 섞이던 문제 — 이제 주입한 시계 위에서 계산한다.
- webhook **4xx(408·429 제외)는 즉시 `dead`**로 닫는다. 설정 오류를 8회·최대 1시간 재시도하며 숨기지 않는다.
