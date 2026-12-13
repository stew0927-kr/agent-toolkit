# quota-pool-guard 구조 (한 장)

정본 계약은 `docs/PLAN.md`다. 이 문서는 **의존 방향·SQL 지도·불변식**만 한 장에 담는다.

## 1. 의존 방향

```
errors ← units ← timeutil ← params ← policy ← burn ← config
                                          ↘ store ← ledger ← cli
                                                    ↘ ingest ↗
                    checklist ← (ledger가 Hold를 넘긴다)
                    report · doctor · selftest ← (ledger·policy·burn)
```

- `units`는 아무것도 import하지 않는다(`decimal`·`re`만).
- `policy`·`burn`은 **순수 함수**다(DB·파일·시계·환경변수를 모른다).
- `store`는 `schema`·`errors`만 안다(정책을 모른다).
- `ledger`가 유일하게 `store`·`policy`·`burn`·`config`를 조합하고, `BEGIN IMMEDIATE`를 조립한다.
- `cli`는 SQL 문자열을 쓰지 않는다(`ledger`·`report`·`doctor`·`selftest`만 호출).

| 모듈 | 책임 | 모르는 것 |
|---|---|---|
| `errors` | 예외 계층·`ExitCode`·오류/경고 표(82/22) | 정책·DB |
| `units` | %·USD 문자열 → 정수, 표기(half-up) | 시간·정책 |
| `clock` | `now()` 하나 | 그 외 전부 |
| `timeutil` | `tz_for`·`day_start`·`iso_parse`·`iso_z` | 정책·DB |
| `jsonio` | 정규 JSON·봉투·`sanitize`·`one_line`·`redact` | 모델 |
| `models` | Enum·dataclass·`to_dict` | DB·정책 |
| `params` | 검증된 임계값·정책·할당량 | 파일 읽기 |
| `config` | `qpg.json` 화이트리스트·기본값·`routines` | DB·수식 |
| `policy` | `ladder_for`·`allocate`·`decide` | DB·파일·시계 |
| `burn` | `pair_points`·`baseline`·`detect_spike`·`score_causes`·`project` | DB·파일 |
| `schema` | `CORE_STATEMENTS`(93문장)·`SCHEMA_SQL`·이름 목록 | 연결 |
| `store` | 연결·PRAGMA·트랜잭션·체인·무결성 | 정책 |
| `ingest` | `seal`·4종 리더(값만) | 쓰기 |
| `ledger` | 쓰기 트랜잭션 조립·판정·동결·리포트 | CLI 인자 |
| `checklist` | `Hold` → `FreezeEffect` 명령 줄 | 실행 |
| `report` | `Report` → Markdown/dict | 쓰기 |
| `doctor` | D01~D22(읽기 + savepoint 프로브) | 수정 |
| `selftest` | S01~S12(임시 디렉터리) | 실제 원장 |
| `cli` | argparse·디스패치·봉투·종료 코드 | SQL |

## 2. SQL 지도

객체: 표 **14** · 뷰 **7** · 트리거 **58** · 명시 인덱스 **14**. 신원은
`application_id = 0x51504731`(`QPG1`)·`user_version = 1`·`journal_mode = wal`.

| 표 | 역할 | append-only |
|---|---|---|
| `meta` | 생성 시각·정책 버전·스키마 이름 | (가변: 갱신 1회) |
| `chain` | `qpg-chain/1` 해시 체인(seq 1부터 연속) | 예 |
| `snapshots` | 창 2개를 한 행에(주간·세션) + 크레딧 3종 | 예 |
| `pools` | 4풀 가중치·바닥·priority·enabled | 아니오(가중치 조정) |
| `plans` | 배분 계획 1건(불변 스냅샷) | 예 |
| `allocations` | 계획별 풀 배분(불변) | 예 |
| `holds` | 시한부 동결(만료 필수, 최대 7일) | 예 |
| `releases` | 해제 사건(홀드당 1행) | 예 |
| `decisions` | `check` 판정 기록 | 예 |
| `usage_events` | 이웃 도구에서 읽은 사용 증거(귀속) | 예 |
| `anomalies` | 하루 1건(`window_kind`,`day_start` 유일) | 예 |
| `ingest_runs` | 수집 1회 기록(시작→완료 UPDATE) | 아니오 |
| `freeze_effects` | 체크리스트(무엇을 꺼야 하는지) | 예 |
| `immutability_guard` | REPLACE 우회 차단용 부기장 | 예 |

| 뷰 | 내용 |
|---|---|
| `v_latest_weekly` / `v_latest_session` | 최신 주간/세션 값 |
| `v_snapshot_pairs` | 인접 쌍 델타·리셋(`LAG`) |
| `v_unreleased_holds` | 미해제 홀드(만료 필터는 API가 건다) |
| `v_pool_usage` | 풀별 이벤트·비용·토큰 합 |
| `v_chain_tip` | 체인 꼬리 |
| `v_decisions_daily` | 일별 판정 수 |

**트리거 58개의 세 묶음**

1. **append-only**: 표 10개 × (`_no_update`·`_no_delete`·`_no_replace`·`_guard_record`) + `immutability_guard` 2개.
   `INSERT OR REPLACE`는 ① 충돌행 DELETE ② INSERT 순서인데, `recursive_triggers=OFF`면 ①이
   DELETE 트리거를 발동하지 않는다. 그래서 **`BEFORE INSERT`가 `immutability_guard`를 보고**
   같은 키의 두 번째 삽입을 `ABORT`한다(문장 전체가 롤백되어 ①의 삭제도 취소된다).
2. **보조 유니크 키 우회 차단**: `snapshots_no_origin_duplicate`·`usage_events_no_source_key_duplicate`·
   `anomalies_no_day_duplicate`·`chain_no_hash_duplicate`·`immutability_guard_no_replace`.
3. **도메인 불변식**: `holds_expiry_required`·`holds_pool_known`·`releases_after_hold`·
   `releases_no_double`·`decisions_hold_expiry`·`decisions_rule_prefix`·`anomalies_severity_ladder`·
   `snapshots_no_future`·`chain_contiguous`·`pools_reserve_only_interactive_insert/update`.

모든 `INTEGER` 열(64개)은 열 수준 `CHECK(typeof(x) = 'integer' OR x IS NULL)`을 갖는다 —
SQLite의 INTEGER affinity는 `4242.5`를 REAL로 보관하므로 `BETWEEN`만으로는 실수가 통과한다.

## 3. 불변식 I1~I16 (`doctor`·테스트가 확인)

| # | 불변식 | 검사 |
|---|---|---|
| I1 | ppm 열은 정수 0..1,000,000(또는 NULL) | 열 CHECK + `doctor` D19 |
| I2 | micro/nano 열은 정수·비음수 | 열 CHECK |
| I3 | `plans.weekly_remaining_ppm = 1,000,000 − weekly_used_ppm` | `allocate`·T-L |
| I4 | `SUM(allocations.budget_ppm) == plans.weekly_remaining_ppm` | `allocate` E702 가드·T-L09 |
| I5 | 홀드는 `created_at < expires_at ≤ created_at + 604800` | CHECK + `holds_expiry_required` + D13 |
| I6 | 해제는 홀드당 1행 | `uq_releases_hold` + `releases_no_double` + D14 |
| I7 | 유효 홀드 = `holds` − `releases` − 만료 | `v_unreleased_holds` + API 필터 |
| I8 | `verdict='hold'`는 `expires_at > at` | CHECK + `decisions_hold_expiry` + T-G18 |
| I9 | `verdict='fail_closed'`의 `rule`은 `fail_closed_*` | CHECK + `decisions_rule_prefix` + T-G19 |
| I10 | 이벤트 `(source, source_key)` 유일 | `uq_events_source_key` + `_no_source_key_duplicate` |
| I11 | 이상 `(window_kind, day_start)` 유일 | `uq_anomalies_day` + `_no_day_duplicate` |
| I12 | 체인 `seq` 1부터 연속·`prev_hash` 연결 | `chain_contiguous` + `verify_chain` + D12 |
| I13 | append-only 표에 UPDATE/DELETE/REPLACE 흔적 없음 | D11 프로브(savepoint + ROLLBACK) |
| I14 | `user_version=1`·`application_id='QPG1'`·`wal` | PRAGMA + D04~D06 |
| I15 | 필수 표·뷰·트리거·인덱스 전부 존재 | `sqlite_master` 대조 + D07~D09 |
| I16 | 어떤 표에도 REAL 금액·비율 없음 | 열 수준 `typeof` CHECK + D10 백스톱 |

## 4. 쓰기 경로 한 줄 요약

```
cli(handler) → QpgLedger.<method> → store.transaction(BEGIN IMMEDIATE)
    ├─ 존재 확인 후 INSERT (INSERT OR IGNORE 금지 — 가드 트리거가 ABORT한다)
    ├─ store.append_chain_in(kind, id, sha256(payload), at)
    └─ COMMIT            (실패 시 ROLLBACK 후 예외)
```

- 읽기 전용 명령(`burn`·`report`·`snapshot --list`·`doctor`)은 `store.read()`만 쓴다.
- `check`의 거절은 예외가 아니라 **반환값**이다(`hold` exit 3 · `fail_closed` exit 4).
- 이웃 도구는 `file:<path>?mode=ro` + `PRAGMA query_only=ON`으로만 열고, 한 행도 쓰지 않는다.
