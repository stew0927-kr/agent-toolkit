# cron-guard 구현 계획

브리프는 **플랜 선행 후 순차 커밋**입니다. 0단계에서 계약을 고정하고, 1~5단계를 각각 코드+테스트+커밋으로 닫습니다. 6단계에서 실측 리포트와 GitHub 푸시를 시도합니다.

## 0. 계약 확정 — Commit 1 (`docs`)

**산출물** `README.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`

확정하는 것:

| 항목 | 확정값 |
|---|---|
| 스키마 | `jobs`, `runs`, `migration_plans`, `migration_items`, `outbox`, `schema_meta` |
| 상태 전이 | run: `running → success/failed/error` · outbox: `pending → sending → sent/failed → dead` |
| 지연 판정 | `deadline = expected_interval_sec + grace_sec`, `silence = now − (last_success_at ?? first_run_at)` |
| 갭 코드 | `DISABLED_NOT_MIGRATED`, `REGISTERED_NEVER_RAN`, `STALE_OR_SILENT`, `CONSECUTIVE_FAILURES` (+ `MISSING_ACTIVE_LEGACY`, `RUN_STUCK`, `FIRST_RUN_PENDING`) |
| 종료 코드 | 0 OK / 10 WARN_STALE / 20 CRITICAL_MISSING / 2 설정오류 / 3 내부오류 |
| 시각 | 저장 UTC ISO-8601, 표시 Asia/Seoul |
| 의존성 | Python 3.10+ 표준 라이브러리만 |

**검증** 문서만 있는 상태에서 `git log`가 브리프 순서를 보이는지. 코드 커밋이 문서 계약을 바꾸면 그 커밋에 이유를 남긴다.

## 1. SQLite WAL 원장 — `cron_guard/ledger.py`

- `Ledger(path, busy_timeout_ms)` — 연결마다 `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout`, `synchronous=NORMAL` 적용. `initialize()` 멱등.
- 작업: `register_job`, `update_job`, `enable_job`, `disable_job`, `delete_job`, `get_job`, `list_jobs`.
- 실행: `start_run`(job 통계 갱신과 한 트랜잭션), `finish_run`(성공/실패 통계와 한 트랜잭션), `record_run`(편의), `list_runs`, `count_runs`.
- 아웃박스: `enqueue_outbox`(중복 무시), `claim_outbox`, `complete_outbox`, `fail_outbox`, `reclaim_stuck`, `list_outbox`, `count_outbox`.
- 동시성: `BEGIN IMMEDIATE` + `database is locked` 백오프 재시도.

**테스트** `tests/test_ledger.py`
- WAL 모드 확인, 외래키 위반 확인(없는 job에 run 삽입 실패), register 중복 → `JobExists`
- 성공 실행 후 `last_success_at`·`first_run_at`·`consecutive_failures=0`
- 실패 3회 → `consecutive_failures=3`, 성공 1회 → 0
- 없는 run_id `finish_run` → 오류(부분 갱신 없음)
- disable/enable, delete 캐스케이드
- **동시 WAL 쓰기**: 스레드 8개 × 각 25회 `record_run` → 200건, `database is locked` 0건
- 아웃박스 dedupe, claim 순서, claim_ttl 회수

## 2. 이관 체크리스트·갭 탐지 — `cron_guard/migration.py`

- `load_before(path)` — dict/배열 모두, 필수 키 검증(`id`), `enabled` 기본 true, 잘못된 JSON은 `ConfigError`.
- `save_plan`, `add_items`, `get_plan`, `list_plans`, `set_item`, `ack_item`.
- `evaluate_job(job, now, cfg)` — 지연/실패/첫 실행 판정(단일 함수).
- `audit(before, ledger, plan=None, now)` — 4종 갭 + 확장 2종.
- `verdict(issues)` — 최고 심각도 → `OK`/`WARN_STALE`/`CRITICAL_MISSING` + exit code.

**테스트** `tests/test_migration.py`
- 갭 4종 각각 재현(픽스처: `before.json` + 원장 상태)
- `retired` 처리, `new_job_id` 매핑으로 매칭, `migrated_from` 매칭
- `FIRST_RUN_PENDING`은 종료 코드에 영향 없음
- 지연 경계값(정확히 deadline, deadline+1초), `×3` 승격
- 연속 실패 임계·critical 임계
- 깨진 before.json → `ConfigError`

## 3. 실행 래퍼·현황판·아웃박스 — `runner.py`, `board.py`, `outbox.py`

### runner
- `run_wrapped(ledger, job_id, argv, ...)` — `subprocess.run`, 타임아웃, 출력 꼬리/해시, 산출물 해시, done_line, 실패 시 아웃박스.
- `argv` 비었을 때 `job.command` 사용(문자열은 `--shell` 필요).

**테스트** `tests/test_runner.py`
- 성공: exit 0, duration ≥ 0, stdout 꼬리·바이트·sha256, `last_success_at`
- 실패: exit 3, `consecutive_failures=1`, outbox `run.failed` 1건
- 타임아웃: exit 124, `runs.error='timeout'`, 부분 출력 보존
- 긴 출력 절단(꼬리 N바이트, 전체 바이트 수는 유지)
- 산출물 glob 2개 + 없는 패턴 1개
- 없는 명령 → exit 127, `error` 기록
- `--shell` 문자열 실행

### board
- `render_markdown(...)`, `render_json(...)` — 작업 표, 이관 갭, 아웃박스, 최근 실행.

**테스트** `tests/test_board.py`
- 섹션 존재, 상태 아이콘/코드, JSON 스키마 키, 빈 원장, disabled 표시

### outbox
- `flush(ledger, url, now, limit, dry_run)` — claim → POST → complete/fail, 백오프, dead.
- `HttpSender` — `urllib.request`, 2xx 성공, 그 외 실패, 예외 처리.

**테스트** `tests/test_outbox.py`
- dry-run은 상태 불변·본문만 출력
- 로컬 `http.server`(127.0.0.1, 임시 포트)로 200 → `sent`
- 500 → `failed`, `next_attempt_at` 백오프, `attempts` 증가
- `max_attempts` 도달 → `dead`, 더 이상 클레임 안 됨
- 발송 중 크래시 시뮬레이션(`sending` + 오래된 `claimed_at`) → 회수 후 재발송

## 4. CLI·런처 — `cron_guard/cli.py`, `bin/*`

- 서브커맨드 표(README) 그대로. `argparse` + 공통 `--db/--config`.
- `ConfigError` → stderr + exit 2, 예기치 않은 예외 → exit 3.
- `wrap`은 자식 exit code 전달.

**테스트** `tests/test_cli.py` — `main(argv)` 직접 호출 + subprocess 스모크
- `init` → `register` → `wrap` → `check` → `board` 왕복
- 미등록 job `wrap` → 2
- 지연 job `check` → 10, 미이관만 있으면 `migration-audit` → 20
- `check --json` 파일 스키마
- `flush-outbox` URL 없이 → 2, `--dry-run` → 0
- `unregister` `--yes` 없이 → 2(확인 요구)

## 5. 실측 — `reports/self-demo.md`

임시 DB(`tmp` 디렉터리)에서 `init → register → wrap → migration-audit → check → board` 전 과정을 실제 실행하고 출력 원문을 남긴다. 실제 경과 시간·파일 해시·종료 코드를 기록하며 손으로 고치지 않는다(`scripts/self_demo.sh`로 재현).

**검증** `python -m unittest discover -s tests` 전부 통과 + `reports/self-demo.md`의 명령을 그대로 재실행해 같은 판정.

## 6. GitHub — 시도 후 기록

```bash
gh repo create stew0927-bot/cron-guard --private --source=. --remote=origin --push
```

- 성공: 원격 URL, 커밋 목록.
- 403/토큰 제한: **우회하지 않고** 정확한 오류 메시지와 로컬 커밋 목록을 보고. 원격은 설정하지 않는다(빈 레포가 남지 않게).

## 테스트 매트릭스(요약)

| 영역 | 파일 | 핵심 |
|---|---|---|
| 원장 | `test_ledger.py` | WAL, 트랜잭션 원자성, 동시 쓰기 |
| 이관 | `test_migration.py` | 갭 4종, 경계값, retired |
| 래퍼 | `test_runner.py` | 성공/실패/타임아웃/절단/산출물 |
| 아웃박스 | `test_outbox.py` | dedupe, 백오프, dead, 크래시 회수 |
| 현황판 | `test_board.py` | Markdown/JSON 계약 |
| CLI | `test_cli.py` | 종료 코드 0/10/20/2 |

## 위험과 대응

| 위험 | 대응 |
|---|---|
| SQLite `RETURNING` 버전 의존 | `SELECT` → `UPDATE`를 `BEGIN IMMEDIATE` 안에서 수행 |
| Windows 경로·인코딩 | `pathlib`, UTF-8 + `errors="replace"`, `.cmd` 런처 `py`/`python` 폴백 |
| 타임아웃 시 손자 프로세스 잔존 | POSIX `start_new_session` + `killpg`, Windows `taskkill /T` 시도, 실패는 문서화 |
| webhook 테스트의 네트워크 의존 | 127.0.0.1 임시 포트만 사용(외부 네트워크 0) |
| 시각 비교 오차 | 모든 비교는 aware UTC, `--now`로 고정 가능 |

## 진행 상태 (2026-12-04)

브리프의 순서대로 문서 → 원장 → 이관 → 래퍼/현황판/아웃박스 → CLI → 실측을 닫았습니다.

| 단계 | 커밋 | 결과 |
|---|---|---|
| 0 계약 | `515607d` | README·ARCHITECTURE·PLAN, 스키마/상태전이/판정식/CLI/종료코드 확정 |
| 1 원장 | `7cb3b1e` | `ledger.py`, 41 tests (동시 WAL 쓰기 포함) |
| 2 이관 | `d7ed796` | `migration.py`, 누적 71 tests (갭 4종·경계값) |
| 3 래퍼/현황판/아웃박스 | `75bc1c1` | `runner.py`·`board.py`·`outbox.py`, 누적 104 tests |
| 4 CLI | `6edafc2` | `cli.py`·`bin/*`, 누적 159 tests |
| 5 실측 | 이 커밋 | 164 tests, `reports/self-demo.md`·`reports/demo-board.md` |
| 6 GitHub | — | 아래 'GitHub' 절 참고 |

- 테스트: `python -m unittest discover -s tests` → **164개 전부 통과** (외부 네트워크 0, 127.0.0.1 webhook만 사용)
- 실측: `bash scripts/self_demo.sh` → 모든 단계가 기대한 종료 코드로 종료
- 남은 한계: Windows 실행은 이 환경(Linux)에서 검증하지 못함. `.cmd` 런처·경로·인코딩은 코드로만 반영.

## GitHub 푸시 시도 (2026-12-04)

브리프가 지정한 명령을 그대로 실행했습니다.

```console
$ gh repo create stew0927-bot/cron-guard --private --source=. --remote=origin --push
GraphQL: Resource not accessible by integration (createRepository)
(exit 1)
```

- **원인**: `gh`는 `@stew0927-bot` GitHub App 설치 토큰으로 인증돼 있습니다(`X-Oauth-Client-Id: Iv23liO7kHg65WeC9NFS`, `X-Oauth-Scopes:` 값 없음). 이 토큰에는 저장소 생성(Administration) 권한이 없습니다.
- **조치**: 브리프 지시대로 우회하지 않았습니다(다른 API 경로 시도·원격 수동 설정 없음). `stew0927-bot/cron-guard`는 만들어지지 않았고 `origin`도 없습니다.
- **현재 상태**: 로컬 `main`에 커밋 6개 + 이 기록 커밋. `git status`는 깨끗합니다.
- **나중에 올리려면**: 소유자 계정에서 빈 private 저장소를 만든 뒤

  ```bash
  git remote add origin git@github.com:OWNER/cron-guard.git
  git push -u origin main
  ```
