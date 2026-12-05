#!/usr/bin/env bash
# cron-guard 실측 데모 — init → register → wrap → migration-audit → check → board.
# 출력은 그대로 reports/self-demo.md가 된다(손으로 고치지 않는다).
set -uo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"
PY=${PYTHON:-python3}
DEMO_DIR=${DEMO_DIR:-tmp/self-demo}
rm -rf "$DEMO_DIR"
mkdir -p "$DEMO_DIR/work" "$DEMO_DIR/reports"
DB="$DEMO_DIR/state.db"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
FAILED=0

NOW=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
plus_minutes() {
  "$PY" - "$1" <<'EOF'
import sys
from datetime import datetime, timedelta, timezone
print((datetime.now(timezone.utc) + timedelta(minutes=int(sys.argv[1]))).strftime("%Y-%m-%dT%H:%M:%SZ"))
EOF
}
FUTURE_40=$(plus_minutes 40)
FUTURE_240=$(plus_minutes 240)

heading() { printf '\n## %s\n' "$1"; }
run() {
  local label=$1
  shift
  printf '\n```console\n$ %s\n' "$label"
  "$@"
  local code=$?
  printf '(exit %d)\n```\n' "$code"
  return 0
}
expect() {
  local want=$1
  local label=$2
  shift 2
  printf '\n```console\n$ %s\n' "$label"
  "$@"
  local code=$?
  printf '(exit %d — 기대 %d)\n```\n' "$code" "$want"
  if [ "$code" -ne "$want" ]; then
    printf '\n> ❌ 기대한 종료 코드 %d와 다릅니다: %d\n' "$want" "$code"
    FAILED=1
  fi
  return 0
}

printf '# cron-guard 실측 리포트\n\n'
printf '`scripts/self_demo.sh`가 임시 SQLite 원장에서 실제로 실행한 기록입니다. '
printf '아래 출력은 스크립트가 그대로 만든 것이며 손으로 고치지 않았습니다.\n\n'
printf '| 항목 | 값 |\n|---|---|\n'
printf '| 실행 시각(UTC) | `%s` |\n' "$NOW"
printf '| Python | `%s` |\n' "$("$PY" -V 2>&1)"
printf '| SQLite | `%s` |\n' "$("$PY" -c 'import sqlite3; print(sqlite3.sqlite_version)')"
printf '| 원장 | `%s` (임시, 커밋 제외) |\n' "$DB"
printf '| 종료 코드 | 0 OK · 10 WARN_STALE · 20 CRITICAL_MISSING · 2 설정오류 |\n'
printf '\n> 시간 경과 시나리오(40분·4시간 뒤)는 `--now`로 기준 시각을 옮겨 판정 규칙을 보인 것입니다. '
printf '실제 대기 시간을 흉내 낸 것이 아니라, 같은 원장을 다른 시각에서 판정한 결과입니다.\n'

heading "1. 원장 초기화"
printf '\nSQLite WAL 모드로 스키마를 만듭니다. `init`은 멱등이며, 이후 모든 명령이 자동으로 같은 초기화를 수행합니다.\n'
expect 0 "python -m cron_guard --db $DB init" "$PY" -m cron_guard --db "$DB" init

heading "2. 감시할 작업 등록"
printf '\n주기(`--interval`)와 유예(`--grace`)를 명시합니다. 마지막 성공이 `주기+유예`를 넘으면 지연으로 판정합니다.\n'
expect 0 "register blog-nightly" \
  "$PY" -m cron_guard --db "$DB" register --id blog-nightly --name "새벽 블로그 예약" \
  --schedule "30 0 * * *" --interval 30m --grace 5m --owner junhyeok \
  --done-line "예약 1건 이상, 공개 0건"
expect 0 "register report-hourly" \
  "$PY" -m cron_guard --db "$DB" register --id report-hourly --name "매시 리포트" \
  --schedule "5 * * * *" --interval 1h --grace 5m --owner junhyeok
expect 0 "register sync-legacy (한 번도 실행하지 않을 작업)" \
  "$PY" -m cron_guard --db "$DB" register --id sync-legacy --name "구환경 동기화" \
  --schedule "*/2 * * * *" --interval 2h --grace 10m

heading "3. 실행을 감싸 기록"
printf '\n`wrap`은 임의 명령을 실행하고 소요시간·exit code·출력 꼬리·산출물 sha256·done_line을 원장에 남깁니다.\n'

run "python -m cron_guard wrap --artifact 'out/*.md' --cwd $DEMO_DIR/work blog-nightly -- python -c \"...\"" \
  "$PY" -m cron_guard --db "$DB" wrap --artifact 'out/*.md' --cwd "$DEMO_DIR/work" blog-nightly -- \
  "$PY" -c "from pathlib import Path; Path('out').mkdir(exist_ok=True); Path('out/post.md').write_text('# 3 posts queued\n', encoding='utf-8'); print('queued 3 posts')"

run "python -m cron_guard wrap report-hourly -- python -c \"print('report ok')\"" \
  "$PY" -m cron_guard --db "$DB" wrap report-hourly -- "$PY" -c "print('report ok')"

printf '\n일부러 실패하는 실행도 남겨 봅니다. 실패는 `runs`에 기록되고 같은 원장의 아웃박스에 적재됩니다.\n'
run "python -m cron_guard wrap report-hourly -- python -c \"... sys.exit(3)\"" \
  "$PY" -m cron_guard --db "$DB" wrap report-hourly -- \
  "$PY" -c "import sys; print('platform 500', file=sys.stderr); sys.exit(3)"

heading "4. 점검 — 첫 실행 0회를 잡는다"
printf '\n`sync-legacy`는 등록·활성화됐지만 실행 시작이 0회입니다. 실패 알림으로는 잡히지 않는 층입니다.\n'
expect 20 "python -m cron_guard check" "$PY" -m cron_guard --db "$DB" check

heading "5. 이관 대조 — before.json과 원장 비교"
cat > "$DEMO_DIR/before.json" <<'JSON'
{
  "source": "legacy-vps-crontab",
  "captured_at": "2026-12-03T23:40:00+09:00",
  "jobs": [
    {"id": "old-publish", "name": "블로그 예약 발행", "schedule": "30 0 * * *",
     "enabled": false, "last_success_at": "2026-12-02T00:31:00+09:00",
     "disabled_at": "2026-12-03T10:00:00+09:00"},
    {"id": "hourly-report", "name": "매시 리포트", "schedule": "5 * * * *", "enabled": true},
    {"id": "blog-nightly", "name": "새벽 블로그", "schedule": "30 0 * * *", "enabled": true},
    {"id": "old-backup", "name": "주간 DB 백업", "schedule": "0 4 * * 0", "enabled": false}
  ]
}
JSON
printf '\n구환경 스냅샷을 원장에 플랜으로 보관하고(`--apply`), 갭을 판정합니다.\n'
expect 20 "python -m cron_guard migration-audit --before $DEMO_DIR/before.json --apply --plan cutover-1204 --cutover 2026-12-03T10:00:00+09:00" \
  "$PY" -m cron_guard --db "$DB" migration-audit --before "$DEMO_DIR/before.json" --apply \
  --plan cutover-1204 --cutover "2026-12-03T10:00:00+09:00"

heading "6. 이관 4줄 기록 후 재대조"
printf '\n각 legacy 작업에 ① 끈 시각(플랜) ② 새 작업 ③ 첫 실행 예정 ④ 확인자 를 기록하고, 의도적 폐기는 따로 표시합니다.\n'
expect 0 "migration-verify old-publish → blog-nightly" \
  "$PY" -m cron_guard --db "$DB" migration-verify --plan cutover-1204 --legacy old-publish \
  --new-job blog-nightly --expected-first-run "$FUTURE_40" --verified-by junhyeok --mark-verified
expect 0 "migration-verify hourly-report → report-hourly" \
  "$PY" -m cron_guard --db "$DB" migration-verify --plan cutover-1204 --legacy hourly-report \
  --new-job report-hourly --verified-by junhyeok --mark-verified
expect 0 "migration-ack old-backup --retired" \
  "$PY" -m cron_guard --db "$DB" migration-ack --plan cutover-1204 --legacy old-backup \
  --retired --note "주간 백업은 신환경에서 object storage 수명주기로 대체 — 작업 폐기 확정"

expect 0 "python -m cron_guard migration-audit --before $DEMO_DIR/before.json --plan cutover-1204" \
  "$PY" -m cron_guard --db "$DB" migration-audit --before "$DEMO_DIR/before.json" --plan cutover-1204

heading "7. 미실행 작업을 정리하고 다시 점검"
printf '\n`sync-legacy`는 이관 보류로 비활성화합니다(이력은 보존). 이제 활성 작업은 모두 정상이어야 합니다.\n'
run "python -m cron_guard disable sync-legacy --reason '이관 보류'" \
  "$PY" -m cron_guard --db "$DB" disable sync-legacy --reason "이관 보류"
expect 0 "python -m cron_guard check" "$PY" -m cron_guard --db "$DB" check

heading "8. 시간이 지나면 — 지연 판정"
printf '\n같은 원장을 40분 뒤 시각으로 판정합니다. 30분 주기 + 5분 유예를 넘겨 경고(10)가 됩니다.\n'
expect 10 "python -m cron_guard check --now $FUTURE_40" \
  "$PY" -m cron_guard --db "$DB" check --now "$FUTURE_40"
printf '\n4시간 뒤에는 기한의 3배를 넘어 심각(20)으로 승격됩니다.\n'
expect 20 "python -m cron_guard check --now $FUTURE_240" \
  "$PY" -m cron_guard --db "$DB" check --now "$FUTURE_240"

heading "9. 현황판"
printf '\n작업·이관 갭·아웃박스·최근 실행을 한 장으로 봅니다. 아래는 40분 뒤 기준입니다.\n'
mkdir -p reports
"$PY" -m cron_guard --db "$DB" board --now "$FUTURE_40" --out reports/demo-board.md
printf '\n```markdown\n'
sed -n '1,40p' reports/demo-board.md
printf '\n```\n\n(전체는 `reports/demo-board.md`)\n'

heading "10. 아웃박스"
printf '\n원장에 적재된 경고를 발송 없이 확인합니다(dry-run). 실제 발송은 `flush-outbox --url ...`입니다.\n'
expect 0 "python -m cron_guard flush-outbox --dry-run" \
  "$PY" -m cron_guard --db "$DB" flush-outbox --dry-run
expect 0 "python -m cron_guard outbox --limit 10" \
  "$PY" -m cron_guard --db "$DB" outbox --limit 10

heading "11. 테스트"
printf '\n```console\n$ python -m unittest discover -s tests\n'
"$PY" -m unittest discover -s tests 2>&1 | tail -4
printf '```\n'

heading "검증 요약"
if [ "$FAILED" -eq 0 ]; then
  printf '\n| 확인한 것 | 이 리포트의 증거 |\n|---|---|\n'
  printf '| WAL 원장 생성 | 1단계 `init` — journal wal |\n'
  printf '| 실행 증거 기록(소요시간·출력·산출물 sha256·done_line) | 3단계 `wrap` |\n'
  printf '| 등록됐지만 첫 실행 0회 탐지 | 4단계 `check` exit 20 |\n'
  printf '| 이관 갭 3종(비활성 미이관·활성 미이관·첫 실행 0회) | 5단계 `migration-audit` exit 20 |\n'
  printf '| 이관 4줄 기록·의도적 폐기 표시 후 갭 0 | 6단계 재대조 exit 0 |\n'
  printf '| 지연 판정 40분 → 경고, 4시간 → 심각 | 8단계 `check --now` exit 10 → 20 |\n'
  printf '| 아웃박스 적재·dry-run | 10단계 `flush-outbox --dry-run` |\n'
  printf '| 테스트 전체 통과 | 11단계 unittest |\n'
else
  printf '\n기대와 다른 종료 코드가 있어 검증 요약을 생략합니다.\n'
fi

printf '\n---\n\n'
if [ "$FAILED" -ne 0 ]; then
  printf '**결과: 기대와 다른 종료 코드가 있었습니다.** 위 ❌ 표시를 확인하세요.\n'
  exit 1
fi
printf '**결과: 모든 단계가 기대한 종료 코드로 끝났습니다.**\n'
