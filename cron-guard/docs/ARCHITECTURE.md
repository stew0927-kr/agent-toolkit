# cron-guard 아키텍처

이 문서는 구현 전에 확정한 계약입니다. 스키마·상태 전이·판정식·CLI·종료 코드가 코드보다 먼저 고정되며, 이후 커밋은 이 계약을 지키는 방향으로만 진행합니다.

## 1. 문제 정의

자동화 이관에서 사라지는 작업은 두 종류이고, 감시 장치는 서로 다른 층을 봐야 합니다.

| 층 | 실패 모양 | 관측 가능한 신호 | 기존 감시 장치 |
|---|---|---|---|
| 실행 | 돌았는데 실패·0건 | exit code, stderr, 마지막 성공 시각 | 오류 알림, Healthchecks ping |
| **등록** | **스케줄이 아예 없음** | **job 존재·`enabled`·첫 실행 시각** | **없음 (이 도구)** |

실패 알림은 실행이 있어야 울립니다. 그래서 등록 층은 실행 층의 알림으로 잡히지 않습니다. cron-guard는 두 층을 한 원장에서 판정합니다.

## 2. 구성

```
        cron / systemd / 작업 스케줄러
                    │  (주기마다 호출)
                    ▼
   ┌───────────────────────────────────────────────┐
   │ cron-guard                                    │
   │                                               │
   │  wrap ──────► subprocess ──► 실행 결과         │
   │    │                          │               │
   │    ▼                          ▼               │
   │  runner.py ─────────────► ledger.py ◄──── check │
   │                              │  ▲            │
   │  migration.py ───────────────┘  │            │
   │    (before.json 대조)           │            │
   │                              outbox.py ──► HTTP webhook
   │                                 │            │
   │  board.py ◄─────────────────────┘            │
   └───────────────────────────────────────────────┘
                    │
              SQLite (WAL) 한 파일
        jobs · runs · migration_plans · outbox
```

- **단일 writer**: SQLite는 동시 쓰기 1개입니다. 모든 쓰기는 `BEGIN IMMEDIATE` 짧은 트랜잭션으로 끝내고, 읽기는 WAL 스냅샷으로 격리합니다.
- **컴퓨트는 버려도 상태는 남는다**: 실행 로그(`runs`)와 아웃박스가 파일 하나에 남으므로 프로세스가 죽어도 다음 `check`가 이어서 판정합니다.

## 3. 데이터 모델 (DDL)

`cron_guard/ledger.py`의 `SCHEMA_SQL`과 동일합니다. 모든 시각은 **UTC ISO-8601**(`2026-12-04T02:15:50+00:00`)로 저장하고 표시할 때만 Asia/Seoul로 바꿉니다.

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  job_id                TEXT PRIMARY KEY,
  name                  TEXT NOT NULL,
  command               TEXT NOT NULL DEFAULT '',
  schedule              TEXT,                         -- cron 식 또는 사람이 읽는 문자열
  expected_interval_sec INTEGER NOT NULL CHECK (expected_interval_sec > 0),
  grace_sec             INTEGER NOT NULL DEFAULT 300 CHECK (grace_sec >= 0),
  enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  owner                 TEXT,
  done_line             TEXT,                         -- "이 조건이면 끝" 한 줄
  migrated_from         TEXT,                         -- before.json의 legacy id
  first_run_at          TEXT,                         -- 첫 실행 "시작" 시각
  last_run_at           TEXT,
  last_success_at       TEXT,
  last_exit_code        INTEGER,
  consecutive_failures  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
  created_at            TEXT NOT NULL,
  updated_at            TEXT NOT NULL,
  disabled_at           TEXT,
  disabled_reason       TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_enabled ON jobs(enabled, job_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_migrated_from
  ON jobs(migrated_from) WHERE migrated_from IS NOT NULL;

CREATE TABLE IF NOT EXISTS runs (
  run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id        TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
  attempt       INTEGER NOT NULL DEFAULT 1,
  trigger       TEXT NOT NULL DEFAULT 'manual'
                CHECK (trigger IN ('manual','scheduled','migration-check','test')),
  status        TEXT NOT NULL CHECK (status IN ('running','success','failed','error')),
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  duration_ms   INTEGER,
  exit_code     INTEGER,
  stdout_bytes  INTEGER NOT NULL DEFAULT 0,
  stdout_sha256 TEXT,
  stdout_tail   TEXT,
  stderr_bytes  INTEGER NOT NULL DEFAULT 0,
  stderr_sha256 TEXT,
  stderr_tail   TEXT,
  summary       TEXT,                                 -- 사람이 읽는 한 줄 요약
  done_line     TEXT,                                 -- 이 실행의 완료 조건
  artifacts     TEXT NOT NULL DEFAULT '[]',           -- JSON [{path,bytes,sha256,missing}]
  error         TEXT,                                 -- 타임아웃·실행 불가 사유
  host          TEXT,
  pid           INTEGER
);
CREATE INDEX IF NOT EXISTS idx_runs_job_started ON runs(job_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

CREATE TABLE IF NOT EXISTS migration_plans (
  plan_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL UNIQUE,
  source_label  TEXT,                                 -- before.json의 source
  before_json   TEXT NOT NULL,                        -- 캡처 원문(감사용)
  before_sha256 TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','applied','verified','superseded')),
  cutover_at    TEXT,                                 -- ① 끄는 시각
  created_at    TEXT NOT NULL,
  applied_at    TEXT,
  notes         TEXT
);

CREATE TABLE IF NOT EXISTS migration_items (
  plan_id                INTEGER NOT NULL
                         REFERENCES migration_plans(plan_id) ON DELETE CASCADE,
  legacy_id              TEXT NOT NULL,
  legacy_name            TEXT,
  legacy_enabled         INTEGER,
  legacy_last_success_at TEXT,
  new_job_id             TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,  -- ② 새 작업
  expected_first_run_at  TEXT,                        -- ③ 첫 실행 예정
  verified_by            TEXT,                        -- ④ 확인하는 사람
  verified_at            TEXT,
  retired                INTEGER NOT NULL DEFAULT 0 CHECK (retired IN (0,1)),
  note                   TEXT,
  updated_at             TEXT NOT NULL,
  PRIMARY KEY (plan_id, legacy_id)
);
CREATE INDEX IF NOT EXISTS idx_migration_items_new ON migration_items(new_job_id);

CREATE TABLE IF NOT EXISTS outbox (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at      TEXT NOT NULL,
  topic           TEXT NOT NULL,                      -- run.failed / check.stale / migration.gap
  dedupe_key      TEXT,
  payload         TEXT NOT NULL,                      -- JSON
  status          TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','sending','sent','failed','dead')),
  attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_attempt_at TEXT NOT NULL,
  last_attempt_at TEXT,
  last_error      TEXT,
  sent_at         TEXT,
  claimed_at      TEXT,
  http_status     INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_outbox_dedupe
  ON outbox(dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_outbox_ready ON outbox(status, next_attempt_at);
```

### 왜 이 네 테이블인가

- `jobs` — 감시 대상 그 자체. `first_run_at`과 `last_success_at`이 등록·실행 두 층의 답을 담습니다.
- `runs` — 실행별 증거. `done_line`·출력 꼬리·산출물 해시가 있어 "성공했다"를 주장이 아니라 기록으로 남깁니다.
- `migration_plans` / `migration_items` — 이관 캡처(`before_json`)와 4줄 체크리스트. `before_json`을 통째로 보관하므로 before.json이 사라져도 감사가 재현됩니다.
- `outbox` — 원장과 같은 트랜잭션에 적재되는 알림 큐. 별도 브로커가 없어도 유실이 없습니다.

`runs.job_id`는 `ON DELETE CASCADE`입니다. 작업 삭제는 이력도 함께 지우므로, 되돌리고 싶으면 `disable`을 씁니다(이력 보존). 이 구분은 README와 `unregister` 도움말에 명시합니다.

## 4. 상태 전이

### 4.1 job

```
        register
           │
           ▼
     ┌──────────┐  disable   ┌───────────┐
     │ enabled  │───────────►│ disabled  │
     │   1      │◄───────────│     0     │
     └──────────┘   enable   └───────────┘
           │                       │
           └──────── unregister ───┘   (행 삭제 + runs 캐스케이드)
```

- `disable`은 `disabled_at`·`disabled_reason`을 남기고 `last_success_at`은 건드리지 않습니다.
- `enable`은 두 필드를 지우고, `first_run_at`이 비어 있으면 "첫 실행 대기"로 돌아갑니다.
- `enabled=0`인 작업은 `check`/`board`의 지연 판정에서 제외하고, 현황판에 `disabled`로만 표시합니다.

### 4.2 run

```
start_run ──► running ──┬──► success   (exit_code == 0)
      │                 ├──► failed    (exit_code != 0)
      │                 └──► error     (타임아웃·명령 없음·신호)
      │
      └─ 같은 트랜잭션에서 job.first_run_at(COALESCE), job.last_run_at, job.last_exit_code 갱신

finish(success)  : job.last_success_at = finished_at, consecutive_failures = 0
finish(failed)   : job.consecutive_failures += 1, job.last_exit_code = exit_code
finish(error)    : failed와 같되 runs.error에 사유 기록
```

`running`은 종료 상태로 되돌아가지 않습니다. 프로세스가 죽어 `running`으로 남은 행은 `RUN_STUCK`으로 드러나며, `start_run`이 만든 `pid`·`host`로 추적합니다.

### 4.3 outbox

```
enqueue(dedupe_key) ──► pending ──claim──► sending ──2xx──► sent
                           ▲                  │
                           │                  └──실패──► failed ──(next_attempt ≤ now)──┐
                           │                              │                            │
                           └──────────────────────────────┴── attempts ≥ max ──► dead
sending에서 claim_ttl 초과 → failed로 회수(크래시 복구)
```

- `sent`·`dead`는 종료 상태입니다.
- `attempts`는 **클레임 시점**에 증가합니다. 발송 도중 죽어도 시도 횟수가 남아 무한 재시도를 막습니다.

## 5. 지연 판정식

```
deadline(job) = expected_interval_sec + grace_sec
silence(job)  = now − (last_success_at ?? first_run_at)

state =
  disabled            if enabled = 0
  FIRST_RUN_PENDING   if first_run_at is null and expected_first_run_at > now
  REGISTERED_NEVER_RAN if first_run_at is null (그 외)
  STALE_OR_SILENT     if silence > deadline
  OK                  otherwise
```

승격 규칙:

| 조건 | 심각도 |
|---|---|
| `STALE_OR_SILENT` 그리고 `silence ≥ deadline × stale_critical_multiplier`(기본 3) | critical |
| 성공이 한 번도 없는데 기한을 넘김 | critical |
| `consecutive_failures ≥ critical_failure_threshold`(기본 5) | critical |
| `consecutive_failures ≥ failure_threshold`(기본 3) | warn |
| `RUN_STUCK`: `running` 실행이 `deadline`을 넘김 | warn |

`expected_interval_sec`는 cron 식에서 유도하지 않고 **명시적으로 받습니다.** cron 파서를 넣으면 시간대·DST·`@reboot` 같은 예외가 판정을 흔들고, 이 도구의 목적은 스케줄 해석이 아니라 "성공이 너무 오래 없다"의 판정이기 때문입니다. `schedule` 문자열은 사람이 읽는 메타데이터입니다.

## 6. 이관 갭 탐지

입력 `before.json`:

```json
{
  "source": "legacy-vps-crontab",
  "captured_at": "2026-12-03T23:40:00+09:00",
  "jobs": [
    {"id": "old-publish", "name": "블로그 예약 발행", "schedule": "30 0 * * *",
     "enabled": false, "last_success_at": "2026-12-02T00:31:00+09:00",
     "disabled_at": "2026-12-03T10:00:00+09:00"}
  ]
}
```

최상위 배열(=`jobs`만 있는 형태)도 받습니다.

대조 규칙:

1. legacy job `L`에 대응하는 신환경 작업 `N`을 찾는다 — ① `migration_items.new_job_id`(플랜에 기록된 매핑) ② `jobs.job_id = L.id` ③ `jobs.migrated_from = L.id`.
2. `N`이 없고 `L.enabled = false` → `DISABLED_NOT_MIGRATED` (critical)
3. `N`이 없고 `L.enabled = true` → `MISSING_ACTIVE_LEGACY` (critical, 확장)
4. `N`이 있고 `N.enabled = 1`인데 `N.first_run_at is null`:
   - `expected_first_run_at`이 미래 → `FIRST_RUN_PENDING` (info)
   - 그 외 → `REGISTERED_NEVER_RAN` (critical)
5. `N`이 있고 `N.enabled = 0`인데 `L.enabled = true` → `NEW_JOB_DISABLED` (critical, 확장)
6. `N`이 있고 `N.enabled = 1`이고 기한 초과 → `STALE_OR_SILENT`
7. `N.consecutive_failures ≥ threshold` → `CONSECUTIVE_FAILURES`
8. `retired = 1`인 item은 2·3에서 제외한다(의도적 폐기).

여러 legacy 작업이 같은 신환경 작업을 가리키면(STALE 등) 이슈는 **작업당 한 번만** 냅니다.

판정은 `check`와 같은 함수(`migration.evaluate_job`)를 공유합니다. 이관 대조와 상시 점검이 다른 기준을 쓰면 둘 중 하나는 반드시 틀리기 때문입니다.

## 7. `wrap` 계약

```bash
cron-guard wrap [OPTIONS] JOB -- CMD [ARG...]
```

옵션은 `JOB` 앞에 둡니다(`--` 뒤는 전부 명령으로 전달).

- 명령은 기본적으로 `shell=False`(argv 직접 실행)입니다. `--shell`을 주면 `/bin/sh -c`(Windows `cmd /c`)로 실행합니다.
- stdout/stderr는 바이트로 받아 **전체 바이트 수·sha256·마지막 N바이트(UTF-8, `errors="replace")**를 기록합니다. 원장이 무한정 커지지 않게 꼬리만 남기되, 해시로 전체 동일성을 확인할 수 있습니다.
- `--artifact`는 glob(`**` 지원)으로 펼쳐 `{path, bytes, sha256}`을 남깁니다. 없는 패턴은 `{pattern, missing: true}`로 남겨 "산출물 없음"을 숨기지 않습니다.
- 소요시간은 `time.monotonic()`으로 잰 값을 그대로 씁니다(초 단위 시각 문자열은 1초 미만을 뭉갭니다).
- `done_line`은 `--done-line` > `jobs.done_line` 순으로 채웁니다.
- 종료 코드: 자식의 exit code. 타임아웃은 124, 실행 파일 없음은 127, 그 밖의 실행 오류는 126.
- 실패(≠0)면 `run.failed` 아웃박스를 **같은 트랜잭션**에 적재합니다.

## 8. CLI·출력 계약

- 모든 명령은 `--db`(또는 `--config`의 `db_path`)를 받습니다. DB가 없으면 스키마를 자동 생성합니다(`init`은 명시적 확인용).
- `check --json PATH`는 다음 형태를 씁니다.

```json
{
  "schema": "cron-guard/check/v1",
  "generated_at": "2026-12-04T02:20:00+00:00",
  "verdict": "CRITICAL_MISSING",
  "exit_code": 20,
  "counts": {"ok": 1, "warn": 1, "critical": 2, "pending": 0},
  "jobs": [
    {"job_id": "sync-legacy", "state": "REGISTERED_NEVER_RAN", "severity": "critical",
     "silence_sec": null, "deadline_sec": 2100, "detail": "enabled but 0 runs"}
  ],
  "issues": [{"code": "REGISTERED_NEVER_RAN", "job_id": "sync-legacy", "severity": "critical"}],
  "outbox": {"enqueued": 2, "skipped_duplicates": 0}
}
```

- `board --format json`은 `"schema": "cron-guard/board/v1"`로 `jobs`·`migration`·`outbox`·`recent_runs`를 담습니다.
- `flush-outbox`는 발송이 모두 성공하면 0, 재시도·dead가 남으면 10, URL·설정 문제는 2입니다.
- 출력 인코딩은 UTF-8, Windows 콘솔에서 깨지지 않도록 `errors="replace"`로 씁니다.

## 9. 동시성·내구성

| 위험 | 대응 |
|---|---|
| 동시 쓰기 `database is locked` | `journal_mode=WAL`, `busy_timeout=5000`, `BEGIN IMMEDIATE`, 지수 백오프 재시도(최대 busy_timeout) |
| 부분 기록 | 시작/종료/아웃박스 적재를 각각 한 트랜잭션으로 묶음 |
| 발송 중 크래시 | `sending` + `claimed_at`, `claim_ttl` 초과 시 회수 |
| 알림 중복 | `dedupe_key` 부분 유니크 인덱스 |
| 알림 유실 | 발송 전 원장 커밋(트랜잭셔널 아웃박스) |
| 원장 비대화 | 출력은 꼬리 N바이트만, 실행 이력은 `board --recent`로 제한 조회 |

## 10. 한계

1. **스케줄러가 아니다.** cron이 cron-guard를 부르지 않으면 아무 일도 일어나지 않는다. 이 도구가 잡는 것은 "불렸는데 등록이 없었다"가 아니라 "원장에 등록됐는데 실행이 없다"이다. cron 자체의 등록 여부는 `before.json` 대조와 `check`의 `REGISTERED_NEVER_RAN`이 잡는다.
2. **단일 호스트 SQLite.** 여러 대가 같은 파일을 공유하는 구조(NFS 포함)는 지원하지 않는다. 백업은 Litestream 같은 외부 도구 몫이다.
3. **cron 식을 해석하지 않는다.** `expected_interval_sec`를 사람이 준다.
4. **webhook 하나.** 재시도·백오프는 있으나 채널별 서명·템플릿은 없다.
5. **Windows 검증 범위.** 경로·인코딩·`.cmd` 런처를 넣었지만 실측은 POSIX에서 수행했다(리포트에 명시).
