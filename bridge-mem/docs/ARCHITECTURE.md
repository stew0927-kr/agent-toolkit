# bridge-mem 구조

## 모듈 의존 방향 (역참조 금지)

```
constants ← errors ← text ← vector ← fts ← store ← chain ← ranking ← render ← memory ← cli
                                                                              ↖ doctor ← selftest
models ← (위 전부가 import)          # dataclass은 models.py 한 곳에만
ids, timeutil, jsonio ← (store, memory, cli, tests)
```

- `text`·`vector`는 `sqlite3`를 import하지 않는다(순수 함수).
- `store`는 `fts`·`vector`를 모른다(연결·신원·DDL·트랜잭션만). `fts`는 `Connection`을 인자로 받는다.
- `ranking`·`render`는 SQL을 쓰지 않는다(`Note`/`RankedNote`/`RenderItem`만).
- `memory`가 유일하게 store·fts·chain·ranking·render를 조합한다.
- `cli`는 memory·doctor·selftest만 부른다. SQL을 직접 쓰지 않는다.
- 이 방향은 `tests/test_models.py::test_no_back_imports`가 검사한다.

## 연결 두 개

| 연결 | 언제 | PRAGMA |
|---|---|---|
| `Memory._ro` | 생성자. 모든 읽기(`get`·`chain`·`search`·`render`·`stats`) | `query_only=ON`, `foreign_keys=ON`, `busy_timeout` |
| `Memory._rw` | 첫 쓰기(`add`·`add_batch`)에서 지연 생성 + `require_ours` 재확인 | `foreign_keys=ON`, `busy_timeout` |

- `mode=ro`에 `INSERT`/`BEGIN` 하는 코드 경로는 없다.
- `isolation_level=None`(autocommit) 위에서 `store.transaction()`만 트랜잭션을 연다. 중첩 `BEGIN`은 `BM-X001`.
- `rw` 커밋은 열려 있는 `ro` 연결에 보인다(WAL·같은 프로세스).

## DB 신원 5단계

`identify(con)`은 **항상 `mode=ro`**에서만 부른다(남의 WAL DB를 rw로 열면 체크포인트가 일어난다).

1. 열기/크기 → `missing`
2. `PRAGMA application_id` — `0x424D454D`가 아니면 `foreign`(표가 있거나 `user_version≠0`일 때)
3. `PRAGMA user_version` — `> SCHEMA_VERSION`이면 `future`
4. `meta.schema_fingerprint` + `meta.fts_enabled`
5. `fts_enabled`에 따른 기대 구조 집합(표·열·인덱스·뷰 (+ FTS 표·섀도·트리거 3종)) → 하나라도 다르면 `corrupt`

`empty`(0바이트/표 0개/app_id 0)만 `init`이 스키마를 심는다. `foreign/future/corrupt`는 파일을 바꾸지 않고 exit 6.

## 스키마 (notes 15열)

| 열 | 의미 |
|---|---|
| `id` | ULID 26자. 사전순 = 삽입순 |
| `prev_id` | 체인 링크. `UNIQUE`(부분) + `CHECK(prev_id < id)` |
| `ts` | 사건 시각(epoch ms) |
| `kind` | `observation` / `rule` / `decision` |
| `summary` / `detail` / `source_ref` | 요약 / 원문 / 출처 |
| `rule_source` | `user` / `imported` (규칙에만) |
| `rule_topic` | 같은 주제의 옛 규칙을 밀어내는 태그 (규칙에만) |
| `vector_blob`/`vector_dim`/`vector_norm` | float32 LE + 차원 + 노름 (3열 동반 CHECK) |
| `content_hash` | `sha256:<64hex>` |
| `created_at` | 삽입 시각 |

- `v_tail`: 자식이 없는 마지막 노트(머리에서 꼬리까지 단일 선형).
- FTS는 **독립 표** `notes_fts(note_id UNINDEXED, summary, detail, source_ref)` + 트리거 3종. 모든 조인은 `n.id = f.note_id`.
- `--no-fts`는 표와 트리거를 **같이** 만들지 않는다(트리거만 남으면 모든 `add`가 죽는다).

## 체인 불변식

| # | 불변식 | 방어 |
|---|---|---|
| I2 | 자식 ≤ 1 (분기 없음) | `uq_notes_prev` UNIQUE |
| I3 | `prev_id < id` (역행·자기참조 없음) | CHECK |
| I5 | 사이클 없음 | `chain.audit`: 상한 `N=COUNT(*)`, 머리에서 한 번 걷기, `visited`/`max_depth` 판정 |
| — | 손상 DB에 새 머리를 만들지 않는다 | `_add_in_tx`: `tail is None and count > 0` → `BM-I601` |

## 검색 파이프라인

1. 질의 정규화(NFC, 제어문자 제거, ≤2000자) → 용어(≤32)
2. 어휘: FTS BM25(`-bm25(...)` 양수 변환). FTS 0건이면 전체 용어 LIKE 폴백, 일부 용어만 0건이면 그 용어만 LIKE(`used:partial`)
3. 의미: `--vector`가 있고 DB에 벡터가 있으면 코사인(브루트포스, `vector-scan-limit`)
4. RRF(`k=60`) 융합, 동점 4단: `-rrf → 최소 채널순위 → -ts → id`
5. 고정 규칙: 검색과 독립. `정렬 → 텍스트 접기 → topic 접기 → 절단`
6. 체인 확장(`depth`) → 문맥 노트
7. 원문 슬롯 선택(코사인 우선, 없으면 RRF) → **예산 배분 전에 예약**

## 렌더 예산

```
P0 preamble → P1 규칙(MAX_RULES_CHARS 4000, 최신 유지) → P2 CONTEXT 헤더
→ P4 예약(잔여 50%·raw_chars 상한) → P3 선택 요약 → P4 원문 → P5 문맥 요약
```

- 규칙만 예산을 넘을 수 있다(`over_budget_reason="rules"`).
- 원문 슬롯은 예약되므로 "요약이 길어 원문 0건"이 조용히 생기지 않는다.
- 본문은 `escape_block()`을 통과한다(줄 시작 `[`, `===`, `Summary:`, `Source:`, `Raw:` → `\` 접두).

## 불변식·검사 지도

| 검사 | 어디 |
|---|---|
| 스키마·지문·구조 | `store.identify`, `doctor` D02~D04, D08, D09 |
| FTS 개수·매핑·트리거·토크나이저 | `fts.drift`, `doctor` D06, D07, D20 |
| 체인 | `chain.audit`, `doctor` D10, D11 |
| 벡터 | 스키마 CHECK, `doctor` D12~D14 |
| 해시 | `doctor` D21, `text.content_hash` |
| 무결성·FK | `doctor` D17, D18 |

## 테스트

`tests/` 18개 파일, 395건. 하드 게이트 10개는 `tests/test_regressions.py`·`test_concurrency.py`에 있다
(남의 DB 바이트 불변, ro가 파일을 만들지 않음, 트리거 제거 후 add 롤백, 4프로세스 체인, 적대적 질의, NFD 검색, `'rebuild'` 무효, 결정론, no-fts 종단, 손상 DB add 거절).
