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
