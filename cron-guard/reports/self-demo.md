# cron-guard 실측 리포트

`scripts/self_demo.sh`가 임시 SQLite 원장에서 실제로 실행한 기록입니다. 아래 출력은 스크립트가 그대로 만든 것이며 손으로 고치지 않았습니다.

| 항목 | 값 |
|---|---|
| 실행 시각(UTC) | `2026-12-03T17:34:24Z` |
| Python | `Python 3.12.16` |
| SQLite | `3.46.1` |
| 원장 | `tmp/self-demo/state.db` (임시, 커밋 제외) |
| 종료 코드 | 0 OK · 10 WARN_STALE · 20 CRITICAL_MISSING · 2 설정오류 |

> 시간 경과 시나리오(40분·4시간 뒤)는 `--now`로 기준 시각을 옮겨 판정 규칙을 보인 것입니다. 실제 대기 시간을 흉내 낸 것이 아니라, 같은 원장을 다른 시각에서 판정한 결과입니다.

## 1. 원장 초기화

SQLite WAL 모드로 스키마를 만듭니다. `init`은 멱등이며, 이후 모든 명령이 자동으로 같은 초기화를 수행합니다.

```console
$ python -m cron_guard --db tmp/self-demo/state.db init
[cron-guard] 원장 준비 완료: /workspace/repos/cron-guard/tmp/self-demo/state.db (schema 1, journal wal)
(exit 0 — 기대 0)
```

## 2. 감시할 작업 등록

주기(`--interval`)와 유예(`--grace`)를 명시합니다. 마지막 성공이 `주기+유예`를 넘으면 지연으로 판정합니다.

```console
$ register blog-nightly
[cron-guard] 등록: blog-nightly 주기 30m + 유예 5m · 활성
(exit 0 — 기대 0)
```

```console
$ register report-hourly
[cron-guard] 등록: report-hourly 주기 1h + 유예 5m · 활성
(exit 0 — 기대 0)
```

```console
$ register sync-legacy (한 번도 실행하지 않을 작업)
[cron-guard] 등록: sync-legacy 주기 2h + 유예 10m · 활성
(exit 0 — 기대 0)
```

## 3. 실행을 감싸 기록

`wrap`은 임의 명령을 실행하고 소요시간·exit code·출력 꼬리·산출물 sha256·done_line을 원장에 남깁니다.

```console
$ python -m cron_guard wrap --artifact 'out/*.md' --cwd tmp/self-demo/work blog-nightly -- python -c "..."
[cron-guard] blog-nightly run#1 SUCCESS exit=0 47ms
  out 15B · err 0B
  done_line: 예약 1건 이상, 공개 0건
  artifact out/post.md 17B 264622db9ee6
(exit 0)
```

```console
$ python -m cron_guard wrap report-hourly -- python -c "print('report ok')"
[cron-guard] report-hourly run#2 SUCCESS exit=0 15ms
  out 10B · err 0B
(exit 0)
```

일부러 실패하는 실행도 남겨 봅니다. 실패는 `runs`에 기록되고 같은 원장의 아웃박스에 적재됩니다.

```console
$ python -m cron_guard wrap report-hourly -- python -c "... sys.exit(3)"
[cron-guard] report-hourly run#3 FAILED exit=3 17ms
  out 0B · err 13B
  stderr| platform 500
(exit 3)
```

## 4. 점검 — 첫 실행 0회를 잡는다

`sync-legacy`는 등록·활성화됐지만 실행 시작이 0회입니다. 실패 알림으로는 잡히지 않는 층입니다.

```console
$ python -m cron_guard check
cron-guard 1.0.0  2026-12-04 02:34:27  db=/workspace/repos/cron-guard/tmp/self-demo/state.db
jobs 3  정상 2 · 경고 0 · 심각 1 · 대기 0
  OK       -                        blog-nightly — 마지막 성공 2s 전 (기한 35m)
  OK       -                        report-hourly — 마지막 성공 2s 전 (기한 1h05m)
  CRITICAL REGISTERED_NEVER_RAN     sync-legacy — 활성화됐지만 실행 시작 0회
verdict CRITICAL_MISSING (20) · issues 1 · outbox enqueued 1 / 중복 0 / pending 2
(exit 20 — 기대 20)
```

## 5. 이관 대조 — before.json과 원장 비교

구환경 스냅샷을 원장에 플랜으로 보관하고(`--apply`), 갭을 판정합니다.

```console
$ python -m cron_guard migration-audit --before tmp/self-demo/before.json --apply --plan cutover-1204 --cutover 2026-12-03T10:00:00+09:00
migration-audit  plan=cutover-1204  source=legacy-vps-crontab  대조 4건 · retired 0
  CRITICAL DISABLED_NOT_MIGRATED    old-publish — 구환경에서 'old-publish'를 2026-12-03T10:00:00+09:00에 껐지만 신환경에 등록이 없음
  CRITICAL MISSING_ACTIVE_LEGACY    hourly-report — 구환경에서 켜져 있던 'hourly-report'가 신환경에 없음
  CRITICAL DISABLED_NOT_MIGRATED    old-backup — 구환경에서 'old-backup'를 껐지만 신환경에 등록이 없음
verdict CRITICAL_MISSING (20) · gaps 3 · outbox enqueued 3 / 중복 0
(exit 20 — 기대 20)
```

## 6. 이관 4줄 기록 후 재대조

각 legacy 작업에 ① 끈 시각(플랜) ② 새 작업 ③ 첫 실행 예정 ④ 확인자 를 기록하고, 의도적 폐기는 따로 표시합니다.

```console
$ migration-verify old-publish → blog-nightly
[cron-guard] 이관 확인: old-publish → blog-nightly · 첫 실행 예정 2026-12-04 03:14:24 · 확인자 junhyeok 2026-12-04 02:34:29
(exit 0 — 기대 0)
```

```console
$ migration-verify hourly-report → report-hourly
[cron-guard] 이관 확인: hourly-report → report-hourly · 첫 실행 예정 - · 확인자 junhyeok 2026-12-04 02:34:30
(exit 0 — 기대 0)
```

```console
$ migration-ack old-backup --retired
[cron-guard] old-backup: 의도적 폐기로 표시 — 주간 백업은 신환경에서 object storage 수명주기로 대체 — 작업 폐기 확정
(exit 0 — 기대 0)
```

```console
$ python -m cron_guard migration-audit --before tmp/self-demo/before.json --plan cutover-1204
migration-audit  plan=cutover-1204  source=legacy-vps-crontab  대조 4건 · retired 1
  의도적 폐기: old-backup
verdict OK (0) · gaps 0 · outbox enqueued 0 / 중복 0
(exit 0 — 기대 0)
```

## 7. 미실행 작업을 정리하고 다시 점검

`sync-legacy`는 이관 보류로 비활성화합니다(이력은 보존). 이제 활성 작업은 모두 정상이어야 합니다.

```console
$ python -m cron_guard disable sync-legacy --reason '이관 보류'
[cron-guard] 비활성화: sync-legacy (이력은 보존됩니다)
(exit 0)
```

```console
$ python -m cron_guard check
cron-guard 1.0.0  2026-12-04 02:34:32  db=/workspace/repos/cron-guard/tmp/self-demo/state.db
jobs 2  정상 2 · 경고 0 · 심각 0 · 대기 0
  OK       -                        blog-nightly — 마지막 성공 7s 전 (기한 35m)
  OK       -                        report-hourly — 마지막 성공 7s 전 (기한 1h05m)
verdict OK (0) · issues 0 · outbox enqueued 0 / 중복 0 / pending 5
(exit 0 — 기대 0)
```

## 8. 시간이 지나면 — 지연 판정

같은 원장을 40분 뒤 시각으로 판정합니다. 30분 주기 + 5분 유예를 넘겨 경고(10)가 됩니다.

```console
$ python -m cron_guard check --now 2026-12-03T18:14:24Z
cron-guard 1.0.0  2026-12-04 03:14:24  db=/workspace/repos/cron-guard/tmp/self-demo/state.db
jobs 2  정상 1 · 경고 1 · 심각 0 · 대기 0
  WARN     STALE_OR_SILENT          blog-nightly — 마지막 성공 39m58s 전 (기한 35m = 주기 30m + 유예 5m)
  OK       -                        report-hourly — 마지막 성공 39m58s 전 (기한 1h05m)
verdict WARN_STALE (10) · issues 1 · outbox enqueued 1 / 중복 0 / pending 6
(exit 10 — 기대 10)
```

4시간 뒤에는 기한의 3배를 넘어 심각(20)으로 승격됩니다.

```console
$ python -m cron_guard check --now 2026-12-03T21:34:24Z
cron-guard 1.0.0  2026-12-04 06:34:24  db=/workspace/repos/cron-guard/tmp/self-demo/state.db
jobs 2  정상 0 · 경고 0 · 심각 2 · 대기 0
  CRITICAL STALE_OR_SILENT          blog-nightly — 마지막 성공 3h59m 전 (기한 35m = 주기 30m + 유예 5m)
  CRITICAL STALE_OR_SILENT          report-hourly — 마지막 성공 3h59m 전 (기한 1h05m = 주기 1h + 유예 5m)
verdict CRITICAL_MISSING (20) · issues 2 · outbox enqueued 1 / 중복 1 / pending 7
(exit 20 — 기대 20)
```

## 9. 현황판

작업·이관 갭·아웃박스·최근 실행을 한 장으로 봅니다. 아래는 40분 뒤 기준입니다.
[cron-guard] 현황판 저장: reports/demo-board.md

```markdown
# cron-guard 현황판

기준 시각 **2026-12-04 03:14:24** · 원장 `tmp/self-demo/state.db` · v1.0.0

작업 3개 (활성 2 · 비활성 1) · 정상 1 · 경고 1 · 심각 0 · 아웃박스 대기 7 (오래된 것 39m57s)

## 작업

| 상태 | job | 주기 | 마지막 성공 | 경과 | 기한 | 연속 실패 | 다음 기한 |
|---|---|---|---|---|---|---:|---|
| ⚠️ STALE_OR_SILENT | `blog-nightly` | 30 0 * * * | 2026-12-04 02:34:26 | 39m58s | 35m | 0 | 2026-12-04 03:09:26 |
| ✅ OK | `report-hourly` | 5 * * * * | 2026-12-04 02:34:26 | 39m58s | 1h05m | 1 | 2026-12-04 03:39:26 |
| ⏸ 비활성 | `sync-legacy` | */2 * * * * | - | - | 2h10m | 0 | - |

## 이관 대조 — `cutover-1204`

출처 legacy-vps-crontab · 캡처 2026-12-03T23:40:00+09:00 · 대조 4건 · 판정 **WARN_STALE** (10)
의도적 폐기: old-backup

| 갭 | 대상 | 새 작업 | 내용 |
|---|---|---|---|
| STALE_OR_SILENT (warn) | `blog-nightly` | `blog-nightly` | 마지막 성공 39m58s 전 (기한 35m = 주기 30m + 유예 5m) |

## 아웃박스

pending 7 · sending 0 · failed 0 · dead 0 · sent 0

가장 오래된 대기: 39m57s 전

## 최근 실행

| 시각 | job | 상태 | exit | 소요 | 요약 |
|---|---|---|---:|---:|---|
| 2026-12-04 02:34:27 | `report-hourly` | failed | 3 | 17ms | exit 3 · 17ms · out 0B · err 13B |
| 2026-12-04 02:34:26 | `report-hourly` | success | 0 | 15ms | exit 0 · 15ms · out 10B · err 0B |
| 2026-12-04 02:34:26 | `blog-nightly` | success | 0 | 47ms | exit 0 · 47ms · out 15B · err 0B · artifacts 1 |

```

(전체는 `reports/demo-board.md`)

## 10. 아웃박스

원장에 적재된 경고를 발송 없이 확인합니다(dry-run). 실제 발송은 `flush-outbox --url ...`입니다.

```console
$ python -m cron_guard flush-outbox --dry-run
[cron-guard] 아웃박스 dry-run — 발송 대상 5건 (상태 변경 없음)
  #1 run.failed attempt 0 → run.failed
  #2 check.alert attempt 0 → 활성화됐지만 실행 시작 0회
  #3 migration.gap attempt 0 → 구환경에서 'old-publish'를 2026-12-03T10:00:00+09:00에 껐지만 신환경에 등록이 없음
  #4 migration.gap attempt 0 → 구환경에서 켜져 있던 'hourly-report'가 신환경에 없음
  #5 migration.gap attempt 0 → 구환경에서 'old-backup'를 껐지만 신환경에 등록이 없음
(exit 0 — 기대 0)
```

```console
$ python -m cron_guard outbox --limit 10
pending 7 · sending 0 · sent 0 · failed 0 · dead 0
  #7    pending  check.alert      attempt 0  2026-12-04 06:34:24
  #6    pending  check.alert      attempt 0  2026-12-04 03:14:24
  #5    pending  migration.gap    attempt 0  2026-12-04 02:34:28
  #4    pending  migration.gap    attempt 0  2026-12-04 02:34:28
  #3    pending  migration.gap    attempt 0  2026-12-04 02:34:28
  #2    pending  check.alert      attempt 0  2026-12-04 02:34:27
  #1    pending  run.failed       attempt 0  2026-12-04 02:34:27
(exit 0 — 기대 0)
```

## 11. 테스트

```console
$ python -m unittest discover -s tests
----------------------------------------------------------------------
Ran 164 tests in 7.956s

OK
```

## 검증 요약

| 확인한 것 | 이 리포트의 증거 |
|---|---|
| WAL 원장 생성 | 1단계 `init` — journal wal |
| 실행 증거 기록(소요시간·출력·산출물 sha256·done_line) | 3단계 `wrap` |
| 등록됐지만 첫 실행 0회 탐지 | 4단계 `check` exit 20 |
| 이관 갭 3종(비활성 미이관·활성 미이관·첫 실행 0회) | 5단계 `migration-audit` exit 20 |
| 이관 4줄 기록·의도적 폐기 표시 후 갭 0 | 6단계 재대조 exit 0 |
| 지연 판정 40분 → 경고, 4시간 → 심각 | 8단계 `check --now` exit 10 → 20 |
| 아웃박스 적재·dry-run | 10단계 `flush-outbox --dry-run` |
| 테스트 전체 통과 | 11단계 unittest |

---

**결과: 모든 단계가 기대한 종료 코드로 끝났습니다.**
