# quota-pool-guard RUNBOOK

다섯 가지 상황의 5단계 절차. 모든 명령은 저장소 루트(또는 설치된 `quota-pool-guard`)에서
실행한다. `--json`을 붙이면 같은 내용이 `qpg-cli/1` 봉투 1개로 나온다.

---

## 1. "주간이 이상하다" (평소보다 빨리 준다)

1. 지금 숫자를 넣는다: `quota-pool-guard snapshot --weekly 41.2 --session 8`
2. 소모를 본다: `quota-pool-guard burn --days 7`
   - `기저`(7일 평균)와 `최근 완결일`을 비교한다. `QPG-W005`가 나오면 데이터가 3일 미만이다.
3. 원인 후보를 본다: `quota-pool-guard report --record` → `## 6. 이상 급증`
   - ① 브리프·체크인 ② 지켜보기 감사 ③ 모델·effort ④ 장문 컨텍스트·캐시 손실 ⑤ 재시도 폭주.
4. 후보 1위가 `brief_checkin`이면 브리프 빈도를 줄인다:
   `quota-pool-guard freeze --pool duet-brief --minutes 240 --reason "주간 30% 아래, 제출물 우선"`
5. 체크리스트를 실행하고(듀엣 앱 Pause all 등) 4시간 뒤 다시 1번부터 확인한다.

## 2. "check가 fail_closed를 낸다" (exit 4)

`fail_closed`는 **판정 불가**다. 허용이 아니다.

1. `quota-pool-guard check --pool cc-headless --explain --json` → `rule`을 읽는다.
2. `fail_closed_no_snapshot` → `snapshot --weekly <지금 값>`.
3. `fail_closed_stale_weekly` → 새 스냅샷을 넣는다(기본 6시간). 급하면 `--allow-stale`(경고 `QPG-W003`).
4. `fail_closed_no_plan` → `plan`을 만든다. `--no-write`로 돌렸다면 그것이 원인이다.
5. 그래도 안 되면 `quota-pool-guard doctor` → FAIL 항목의 `fix_hint`를 따른다(exit 6이면 백업 복원).

## 3. "동결을 풀어야 한다"

1. 활성 홀드를 본다: `quota-pool-guard report` → `## 5. 동결(활성 홀드)`.
2. 하나만 푼다: `quota-pool-guard unfreeze --hold <hold_id> --reason "제출물 마감 완료"`.
3. 풀 전체를 푼다: `quota-pool-guard unfreeze --pool duet-routine --reason "마감 완료"`.
4. 체크리스트의 `enable` 줄을 실행한다(`cron-guard enable <job>`, 듀엣 Pause all 해제).
5. 판정을 확인한다: `quota-pool-guard check --pool duet-routine` → `allow`면 끝.
   - `QPG-W010`이면 이미 만료된 홀드다(해제 기록 없음). `QPG-W012`면 이미 해제됐다.

## 4. "체인이 깨졌다" (exit 6, `QPG-E601`/`E602`)

1. `quota-pool-guard doctor --json` → D12(체인 연속성)·D11(append-only) 확인.
2. **자동 복구하지 않는다.** 원장을 건드리지 말고 그대로 둔다.
3. 백업이 있으면 원장 파일을 백업본으로 되돌린다(`qpg.db`·`qpg.db-wal`·`qpg.db-shm` 함께).
4. `quota-pool-guard doctor` → D12 OK 확인.
5. 백업이 없으면 새 원장(`init`)으로 시작하고, 지금 숫자를 `snapshot`으로 다시 넣는다.
   과거 이력은 잃는다 — 그 사실을 기록에 남긴다.

## 5. "수집이 0건이다"

1. `quota-pool-guard snapshot --ingest budgetctl --dry-run --json` → `ingest` 카운트를 본다.
2. `lines_seen=0`이면 경로·표 이름을 확인한다(`qpg.json`의 `ingest.<source>.path`·`table`).
3. `QPG-E314`(신원) → `application_id`가 `0x42554354`인 DB인지 확인한다(다른 도구의 DB다).
4. `QPG-E315`(표 없음) → `table`을 `reservations`로(구현 기준) 바꾼다.
5. `QPG-E321`(skip 비율 초과) → 입력 파일이 잘렸는지 보고, 필요하면 `ingest.max_skip_ratio_ppm`을
   올리기 전에 **왜 깨졌는지** 먼저 확인한다(원인을 덮지 않는다).

---

### 자주 쓰는 진단 3줄

```bash
quota-pool-guard doctor
quota-pool-guard report --format md
quota-pool-guard check --pool cc-interactive --explain
```
