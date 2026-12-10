# tech-archive × agent-toolkit 기술조합 탐색 — 9개 후보와 상위 3개 선정

**날짜** 2026-12-11 · **범위** `repos/tech-archive/` 전체(문서 151 · 관계 485) + `repos/agent-toolkit/` 기존 13개 도구 · **산출** 새 도구 후보 9개, 그중 상위 3개 상세 스펙

---

## 0. 결론 먼저

**추천 1순위 — `compaction-gate`** : 세션 압축(요약)이 "성공"했다고 말하지 못하게 하는 압축 품질·근거 게이트.
**추천 2순위 — `fetch-sentry`** : 수집 작업이 **"0건 성공"** 으로 끝나는 것을 계약 위반으로 판정하는 추출 계약·드리프트 감지기.
**추천 3순위 — `mem-intake`** : 기억 후보를 선별·출처·중복·TTL 기준으로 **입수**하고 쓰기 SSOT 하나에 넣는 기억 입구 게이트.

| 순위 | 도구명 | 실용성 | 완성도 | 차별성 | 총점 | 한 줄 |
|---|---|---|---|---|---|---|
| **1** | `compaction-gate` | 9.5 | 9.0 | 8.5 | **9.05** | 6슬롯 압축 요약의 **숫자·경로·금지규칙 소실**과 근거 없는 줄을 결정론으로 잡는다 |
| **2** | `fetch-sentry` | 8.5 | 9.0 | 7.5 | **8.35** | 파싱 실패가 **예외가 아니라 0건**으로 오는 수집을 계약으로 판정하고 드리프트를 잡는다 |
| **3** | `mem-intake` | 8.5 | 8.0 | 8.0 | **8.20** | "다시 읽을 수 있는 것·출처 없는 추론·중복·낡은 노트"를 **입구에서** 막는다 |
| 4 | `restore-drill` | 7.0 | 8.5 | 9.0 | 8.05 | SQLite 원장 백업을 **복원해 본 적만** 백업으로 인정한다 |
| 5 | `reuse-guard` | 6.5 | 9.0 | 9.0 | 8.00 | 의미 캐시의 **값·부정·경계·신선도** 4가드와 오답 히트율 |
| 6 | `panel-vouch` | 6.0 | 8.0 | 7.5 | 7.05 | 페르소나 패널 검수를 **블라인드·근거·이견**으로 집계(자동 폐기 없음) |
| 7 | `done-proof` | 7.5 | 8.0 | 5.0 | 6.90 | 작업 계약 → **증거 있는 done** 판정(merge-gate·exec-critic과 겹침 주의) |
| 8 | `review-budget` | 7.0 | 7.0 | 5.5 | 6.55 | 리뷰 용량(≤400줄)·대기열 병목·승인 스탬프 |
| 9 | `model-pin` | 5.0 | 7.0 | 8.0 | 6.50 | 로컬 추론 파라미터 스윕 → **한 조합 고정** + 회귀 |

총점 = 실용성×0.40 + 완성도×0.30 + 차별성×0.30 (10점 만점). 산식·근거는 §4.

---

## 1. 조사 방법과 근거

1. `repos/agent-toolkit/README.md`와 13개 도구의 `README.md` 명령 표면을 읽어 **이미 덮인 영역**을 먼저 표로 만들었다(§2).
2. `repos/tech-archive/GRAPH.json`(schema `tech-archive-graph/v1`, 문서 151 · 간선 485 · 고립 1)에서 전체 노드의 제목·한 줄 요약·태그를 뽑고, 후보 조합에 속한 문서끼리의 실제 간선(`synergy` 285 · `depends_on` 52 · `guards` 73 · `alternative` 75)을 확인해 **아카이브가 이미 인정한 관계**를 조합의 뼈대로 썼다.
3. 후보마다 원문 문서를 열어 수치·전제·한계를 확인했다(예: 의미 캐시의 FPR 6.4%, 컴팩션 버퍼 13,000토큰, 리뷰 용량 200~400줄). 문서에 없는 값은 쓰지 않았고, 확인 못 한 것은 §7에 `미확인`으로 남겼다.
4. **금지 준수** — 기존 13개 도구 파일과 `control-room`은 읽기만 했다. 이 문서 한 장만 새로 썼다.

---

## 2. 기존 13개가 이미 덮는 영역 — 그래서 남은 구멍

| # | 도구 | 지키는 것 | 핵심 판정 |
|---|---|---|---|
| 1 | `cron-guard` | 예약 작업의 **등록·실행 여부** | 돌다 멈춤 vs 아예 시작 안 함 |
| 2 | `agent-hooks` | `CLAUDE.md` 규칙 문장 → 훅 | 위험 명령 결정론 차단 |
| 3 | `merge-gate` | 머지 **위험** | 시크릿·범위 이탈·격리 오염 |
| 4 | `output-guard` | 모델 출력 **형식·값·계약** | 스키마 통과 + 원문 대조 |
| 5 | `py-codegraph` | 파이썬 **코드 구조** | 호출·순환·영향 범위 |
| 6 | `exec-critic` | **테스트 번들 동결** | base에서 깨끗이 실패할 때만 얼림 |
| 7 | `circuit-guard` | 외부 호출 **생존** | 타임아웃·벌크헤드·서킷 |
| 8 | `run-journal` | 무인 작업 **단계 증거** | step·intent·complete 3줄 |
| 9 | `stream-guard` | **스트림 전송 계약** | 꼬리 손실·취소 미전파 |
| 10 | `budgetctl` | AI 호출 **지출** | 쓰기 전 거절·쿨다운·킬 스위치 |
| 11 | `prefix-guard` | 프롬프트 **캐시 접두사** | 접두사 계약·재처리 손실 |
| 12 | `bridge-mem` | 장기 기억 **읽기(RAG)** | 체인·BM25·코사인·RRF |
| 13 | `hobble-audit` | 하네스 **안티패턴** | 군더더기 하네스 비용 |

비어 있는 6개 구멍 — 이 문서의 후보는 모두 여기서 나왔다.

| 구멍 | 왜 비었나 | 후보 |
|---|---|---|
| **A. 컨텍스트/압축** | 13개 중 압축을 다루는 도구가 없다(`prefix-guard`는 입력 재처리, `bridge-mem`은 읽기) | `compaction-gate` |
| **B. 수집 데이터의 내용** | `cron-guard`는 "돌았나", `run-journal`은 "어디까지 했나"만 안다. **"무엇이 들어왔나"** 는 아무도 안 본다 | `fetch-sentry`, `restore-drill` |
| **C. 기억 쓰기(입수)** | `bridge-mem`은 읽기·렌더. **무엇을 넣을지**는 사람 손 | `mem-intake` |
| **D. 답 재사용** | `prefix-guard`(입력)·`budgetctl`(비용)은 있지만 **출력 재사용**의 오답률은 없다 | `reuse-guard` |
| **E. 작업 완료 판정** | `exec-critic`은 테스트, `merge-gate`는 머지. **카드 단위 done 증거**는 빈칸(단, 겹침 위험) | `done-proof` |
| **F. 사람 리뷰 대역폭** | 13개는 전부 기계 판정. **사람이 읽을 수 있는 양**을 다루는 도구가 없다 | `review-budget`, `panel-vouch` |

---

## 3. 후보 9개

각 항목은 ① 제안 도구명 ② 결합 문서 ③ 해결 문제 ④ 구현 아이디어(표준 라이브러리만) ⑤ 기존 13개와의 시너지 ⑥ 점수 순이다.

### 3.1 `compaction-gate` — 압축이 "성공"했다고 말하지 못하게 (1위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-05-spec-compaction-slots.md` (6슬롯·줄 단위 근거 검증)
- `00-threads-inbox/2026-12-02-compaction-policy-folding.md` (400K·13K 버퍼, 폴딩 vs 컴팩션, 2회 초과 중단)
- `00-threads-automation-inbox/2026-12-05-context-compression-llmlingua.md` (압축 가능한 것은 검색 문맥뿐)
- `01-agents-and-orchestration/2026-11-30-headroom-token-compression.md` (보내기 전 압축 — 다른 층)
- `00-threads-inbox/2026-12-02-agent-memory-ssot.md` (숫자·출처 보존 규칙)
- `00-threads-automation-inbox/2026-12-05-hierarchical-memory-l0-l3.md` (L2 시나리오 = 압축 슬롯과 같은 발상)

**해결 문제**
압축 후 에이전트가 **결정·제약·숫자를 잊는다.** 그런데 압축은 "성공"으로 끝난다 — 요약이 6슬롯을 채웠는지, 각 줄이 원문에 근거하는지, 금지 규칙이 뒤집히지 않았는지 아무도 검사하지 않는다. `compaction-policy-folding`의 사례에서는 `claude -p` 함대가 "압축→새 컨텍스트→압축" 루프에 빠져 **실효 컨텍스트가 60% 이상 줄어든 채** 돌았고, 다른 하네스들은 최근 30% 원문 보존·첫 3개 메시지 유지·이전 요약 병합으로 막는다. 지금 우리에게는 **"압축했더니 결정이 사라졌다"를 사람이 읽지 않고 잡는 층**이 없다.

**구현 아이디어 (Python 3.10+ 표준 라이브러리만)**
- 파서: `re` + 간단한 상태기계로 `[COMPACTION]` 블록을 6슬롯(`GOAL·CONSTRAINTS·PROGRESS·DECISIONS·OPEN·NEXT`)으로 분해. 슬롯 누락·순서 뒤바뀜·중복 줄 탐지.
- 근거 검증: 각 요약 줄에서 ① 인용 구절(따옴표·백틱)을 뽑아 원문 부분 문자열/정규화 매칭 ② 토큰 6종(**숫자·금액·날짜·경로·명령·식별자**)을 원문 인덱스와 대조. 요약에만 있고 원문에 없는 토큰 = `근거 없음`.
- **가장 값어치 있는 검사 = 소실 검사**: 원문에 있던 금액·날짜·경로·명령이 요약에서 **사라졌는지**. `semantic-cache-guards`의 "값 가드"와 같은 원리(숫자·날짜 정확 일치)를 압축에 적용한 것.
- 압축 정책 로그: 세션별 `seq`, `source_sha256`, `summary_sha256`, 토큰 전/후(문자 기반 근사 + 하네스가 주면 실측), `parent_session_id`. **연속 압축 3회 이상**이면 exit 20(문서 권고: 2회 초과면 중단).
- 이전 요약 병합 검사: 요약이 `from-scratch`인지 `merge`인지 판별(이전 요약의 DECISIONS/OPEN 토큰이 새 요약에 이어졌는가). Pi·OpenCode가 택한 "덮어쓰기 금지"를 기계 검사로 옮긴다.
- SQLite(WAL) 원장 + `--json` 리포트 + `selftest`/`doctor`.

**기존 13개와의 시너지**
- `prefix-guard`: 압축 1회 = 접두사 전량 재계산. compaction-gate가 **재처리 토큰 추정**을 남기면 prefix-guard의 손실 계측에 실제 원인이 붙는다(지금은 "재처리 86%" 같은 결과만 보인다).
- `bridge-mem`: `DECISIONS·OPEN`을 `bridge-mem add --kind rule`로 넘기는 경로. compaction-gate는 "장기 기억으로 넘길 것이 요약에 남았는가"를 검사하는 쪽.
- `run-journal`: 압축을 `step`/`intent`/`complete`로 남기면 재개 시 "왜 이 요약인가"가 남는다.
- `budgetctl`: 압축 호출 비용을 장부에 넣고, `compactions/session`을 지출 항목으로 본다.
- `output-guard`: 요약이 JSON 계약이면 형식·값 검사는 위임하고 **중복 구현하지 않는다**(이 도구는 슬롯·근거·소실만).

**점수** 실용성 9.5 · 완성도 9.0 · 차별성 8.5 → **9.05 (1위)**

---

### 3.2 `fetch-sentry` — "0건 성공"을 성공이라 부르지 않기 (2위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-03-apps-script-price-watch.md` (파싱 실패는 예외 없이 "0원"이 된다 · JSON-LD → OG → 정규식 순서 · 연속 3일 실패는 점검 필요)
- `00-threads-automation-inbox/2026-12-05-scrapling-adaptive-selectors.md` (적응형 매칭은 **엉뚱한 값을 조용히** 긁는다)
- `00-threads-automation-inbox/2026-12-03-changedetection-selfhost.md` (변경 감지의 실패는 노이즈·0건)
- `00-threads-automation-inbox/2026-12-05-jina-reader-webfetch.md` (키 없이 20 RPM, robots 준수는 자동 아님)
- `00-threads-automation-inbox/2026-12-03-playwright-login-session-handoff.md` (세션 만료 → 로그인 화면을 200으로 받는다)
- `00-threads-inbox/2026-12-02-agent-browser-cli.md` (기본값 "무제한", 도메인 allowlist는 `--cdp`와 양립 불가)
- `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` (3중 계측 — 입출구 건수 대조·산출물 1건 열기)

**해결 문제**
수집 자동화의 실패는 **예외가 아니라 "없음"** 으로 온다. 사이트가 개편되면 셀렉터가 0건을 돌려주고, 세션이 만료되면 로그인 페이지가 200 OK로 오고, 적응형 매칭은 **다른 상품의 가격**을 자신 있게 긁는다. 그런데 `cron-guard`는 "돌았다"만, `run-journal`은 "어느 단계까지 갔다"만 안다. **들어온 내용이 계약을 지켰는지**는 아무도 보지 않는다.

**구현 아이디어 (Python 3.10+ 표준 라이브러리만)**
- **추출 계약(JSON)**: `min_items`, 필수 필드, 타입·범위(`money/KRW/100~10,000,000`), `blocked_markers`(`Sorry`·`unusual traffic`·`로그인이 필요`), 아이템 앵커 셀렉터(단순 태그·클래스 토큰 수준), `max_age_hours`.
- 추출은 계약이 지정한 **한 가지 방식**만: `html.parser` 기반 리스트/표 파서, `<script type="application/ld+json">`의 `offers.price`(JSON-LD 우선이 가장 안정적), `<meta property=og:*>`, 마지막으로 정규식.
- 판정 코드 — 0건·부분·차단·드리프트를 **다른 종료 코드**로 분리: `11 EMPTY`(min_items 미달) / `12 PARTIAL`(필수 필드 결측) / `13 BLOCKED_PAGE`(차단 문구) / `14 DRIFT`(앵커 수·구조 해시가 기준선 대비 ±30%) / `15 SUSPECT`(0원·음수·통화 불일치·이전 실행과 값 동결) / `16 POLICY`(robots.txt disallow).
- **robots 준수**: `urllib.robotparser`로 판정하고 disallow면 요청하지 않는다(문서: robots 준수는 자동이 아니다).
- `--save-snapshot`으로 원문 HTML을 남겨 "산출물 1건 열기"를 기계화. 기준선은 첫 정상 실행에서 앵커 해시로 고정.
- 이력 SQLite: `jobs · runs · extracts · baselines`. `history --job`이 최근 N회의 `item_count`·판정·소요를 표로 낸다. **연속 3회 실패 → `점검 필요`** 표시.

**기존 13개와의 시너지**
- `cron-guard`: `cron-guard wrap`이 잡는 종료 코드와 **겹치지 않게** 설계(11~16은 "돌았지만 내용이 틀림"). cron-guard = 생존, fetch-sentry = 내용. 둘을 합치면 문서가 말한 **3중 계측**이 완성된다(마지막 성공 ping은 cron-guard, 입출구 건수 대조는 fetch-sentry, 산출물 1건 열기는 `--save-snapshot`+`open`).
- `circuit-guard`: HTTP 타임아웃·재시도·서킷은 위임. fetch-sentry는 계약 판정만.
- `run-journal`: 수집 실행의 증거(몇 건·어떤 판정)를 journal에 남긴다.
- `output-guard`: **원리만** 공유(숫자·날짜 정확 일치). 대상이 다르다 — output-guard는 모델 출력, fetch-sentry는 외부 페이지.
- `bridge-mem`/`hobble-audit`: 무관.

**점수** 실용성 8.5 · 완성도 9.0 · 차별성 7.5 → **8.35 (2위)**

---

### 3.3 `mem-intake` — 기억은 양이 아니라 선별, 쓰기는 한 곳 (3위)

**결합 문서**
- `00-threads-inbox/2026-12-02-agent-memory-salience.md` (413개 노트=배지 1개 vs 9개=배지 4개 · 저장 판단 3문 · 꿈질)
- `00-threads-inbox/2026-12-02-agent-memory-ssot.md` (쓰기 SSOT 하나, 읽기는 뷰 · 서브에이전트 반환 필드)
- `00-threads-automation-inbox/2026-12-05-hierarchical-memory-l0-l3.md` (L0→L3 · 3중 상한)
- `00-threads-automation-inbox/2026-12-05-minimal-memory-bridge.md` (최소 구조가 상위 시스템과 동등)
- `00-threads-automation-inbox/2026-12-05-contextual-retrieval-chunking.md` (문맥 없는 청크가 검색 실패의 원인)
- `00-threads-automation-inbox/2026-12-05-agent-memory-funes.md` (여러 에이전트가 같은 로컬 메모리 — hit@5 39/100)
- `01-agents-and-orchestration/2026-11-30-knowledge-graph-relations.md` (링크 밀도가 검색 비용을 줄인다)

**해결 문제**
`bridge-mem`은 **읽는 쪽**을 이미 잘한다. 문제는 **쓰는 쪽**이다. ① 화면에서 매 턴 다시 읽을 수 있는 것(오늘 일정·택배 상태·inbox 개수)을 저장해 유지비를 낸다 ② 추론으로 만든 규칙에 출처·검증일이 없어 틀린 채로 다음 세션을 오염시킨다(Mt. Moon 사례) ③ 같은 사실이 표현만 달리해 5번 쌓인다 ④ 오래된 요금·버전·일정이 "사실"로 남는다.

**구현 아이디어 (Python 3.10+ 표준 라이브러리만)**
- **입수 3문**(문서의 저장 판단 3문을 코드로): Q1 `re-readable` → 거부(허용 목록: 캘린더·택배·inbox 수) / Q2 `derived`가 아니면 L0 원문으로만 허용 / Q3 틀리면 루프가 생기는 종류면 `source_path + source_quote + verified_at` **필수**, 없으면 `NO_PROVENANCE`로 거부.
- **중복**: FTS5 BM25로 후보 5개 → 문자 5-gram shingle + SimHash 64bit, 해밍거리 ≤3이면 중복(같은 `subject|kind`면 **supersede**로 옛 사실 retire).
- **층·TTL**: `rule/plan/trap/preference`는 L2~L3·TTL 없음, `fact`(요금·버전·API·일정)는 짧은 TTL, `state`는 TTL 1일 이하 + L0. 조회는 기본으로 **살아 있는 사실만**.
- **쓰기 SSOT**: SQLite WAL 한 파일, 단일 writer. 읽기용 뷰는 마크다운 렌더로 내보내 `bridge-mem add` 배치 JSON을 생성(쓰기를 두 곳에 두지 않는다).
- **드리프트**: `source_sha256`가 바뀐 사실을 `stale`로 표시하고 "원문과 대조해 고칠 목록"을 낸다(꿈질 루틴의 입력).
- **고아**: 링크 없는 사실을 세어 "링크 2~3개" 규칙을 지키게 한다.

**기존 13개와의 시너지**
- `bridge-mem`: 입구/출구로 정확히 갈린다. `mem-intake export --for bridge-mem` → `bridge-mem add --from-json`.
- `cron-guard`: 주 1회 드리프트·TTL 점검을 예약 작업으로 등록(늑대소년 루틴).
- `output-guard`: 후보 JSON의 형식·값 검사(추출기가 만든 후보를 그대로 믿지 않는다).
- `run-journal`: 입수 실행의 건수·거부 사유를 남긴다.
- `py-codegraph`/`hobble-audit`: 무관.

**점수** 실용성 8.5 · 완성도 8.0 · 차별성 8.0 → **8.20 (3위)**

> 주의: 이 도구는 **control-room·에이전트 하네스의 기억**을 다룬다. 이 피클의 내부 기억 구조를 흉내 내는 것이 아니고, 그 구조를 읽거나 바꾸지 않는다.

---

### 3.4 `restore-drill` — "백업은 복원해 본 적만 백업" (4위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-04-sqlite-durable-workflow-state.md` (WAL·Litestream·"복원 리허설을 한 번은 해봐야")
- `00-threads-automation-inbox/2026-12-04-migration-schedule-gap.md` (이관 뒤 첫 실행 확인)
- `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` (조용한 0건)
- `05-infra-and-device/2026-11-29-oracle-free-tier-risks.md` (중요 데이터는 외부 백업 필수)
- `00-threads-automation-inbox/2026-12-04-beszel-server-monitoring.md` (디스크는 소리 없이 찬다)

**해결 문제**
`cron-guard`·`budgetctl`·`run-journal`·`bridge-mem`·`py-codegraph`가 **각자 SQLite 원장**을 만든다. 그 원장들의 백업이 실제로 복원되는지, 마지막 리허설이 언제인지, WAL이 얼마나 쌓였는지 아무도 모른다. 무료 티어에서 인스턴스가 회수되면 "백업했다"는 말만 남는다.

**구현 아이디어**
- `drill --db X`: `sqlite3.Connection.backup()`으로 임시 파일에 복사 → `PRAGMA integrity_check` → 테이블별 **논리 지문**(행을 정렬해 정규화한 뒤 sha256) → `PRAGMA wal_checkpoint(TRUNCATE)` 후 page_count/freelist → 임시 복원본에 계약된 스모크 쿼리 실행 → 소요 시간 기록.
- `status`: 마지막 성공 리허설 나이(RPO 초과면 exit 10), WAL 크기, 지난 리허설 이후 변경 페이지 수.
- `plan`: 복사에 필요한 디스크 여유(현재 크기×2 + 10%).
- 표준 라이브러리만(`sqlite3`, `hashlib`, `shutil.disk_usage`).

**시너지** `cron-guard`(리허설을 예약 작업으로, 마지막 성공 조회), `run-journal`(드릴 증거), `budgetctl`/`bridge-mem`(대상 DB 제공). **겹침 없음.**

**점수** 실용성 7.0 · 완성도 8.5 · 차별성 9.0 → **8.05 (4위)**
*4위인 이유*: 사고는 드물지만 났을 때 치명적. 다만 빈도가 낮아 1~3위보다 실용성 점수를 낮게 줬다.

---

### 3.5 `reuse-guard` — 의미 캐시는 "정답률"로 재라 (5위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-05-semantic-cache-guards.md` (610히트 중 39건 오답=6.4%, 부정 75쌍 중 74쌍, `$250` vs `$2,500` 0.962, 테넌트 무필터 시 425/610 오답)
- `00-threads-automation-inbox/2026-12-05-prompt-cache-operations.md` (접두사 캐시와 의미 캐시는 다른 층)
- `00-threads-automation-inbox/2026-12-05-structured-output-value-check.md` (형식은 모양만 보장)
- `00-threads-automation-inbox/2026-12-05-litellm-budget-gate.md` (쓰기 전 거절·60줄 장부)
- `00-threads-inbox/2026-12-02-model-routing-cache-boundary.md` (세션 스위치의 재처리 세금)

**해결 문제**
캐시 히트율은 성과가 아니다 — 유사도 0.80에서 **오답 히트 6.4%**, 부정 반전은 **98.7% 오매칭**, 임계값을 올리면(0.83) 히트율이 70%로 떨어지고 부정은 0.99에서도 95% 이상 틀린다. 지금 13개 중 캐시를 다루는 것은 `prefix-guard`(입력 재처리)와 `budgetctl`(비용)뿐이고, **출력 재사용의 정답률**은 비어 있다.

**구현 아이디어**
- 저장·조회: SQLite + FTS5로 후보 검색 → 4가드 순서 판정(`tenant` → `source_version` → `value` → `negation`).
- 값 가드: NFKC 정규화 후 숫자·날짜·통화·단위 토큰 집합 **정확 일치**. `$250`/`$2,500` 케이스가 여기서 걸린다.
- 부정 가드: 양방향 부정 표지(영/한: not·no·never, 않·안·못·말) 존재 여부 비교. 문서의 실측(98.7%→4.0%, 패러프레이즈 72.1% 유지)이 근거.
- 경계 가드: `tenant_id`·`doc_version`을 **키의 필수 파티션**으로(필터 없는 캐시가 69.7% 오답이었다).
- 지표: 히트율 옆에 **오답 히트율(FPR)**, `net_saving = saved_calls×cost − wrong_hits×cost_wrong`. `calibrate`는 라벨 붙은 질의쌍으로 임계값을 데이터에서 고른다(0.83은 남의 데이터 값).

**시너지** `budgetctl`(절감액·비용 단가표 재사용), `prefix-guard`(층 구분: 재처리 vs 재사용), `output-guard`(값 대조 원리). **차별성 높음, 실용성은 "캐시를 먼저 만들어야" 한다는 전제 때문에 6.5.**

**점수** 실용성 6.5 · 완성도 9.0 · 차별성 9.0 → **8.00 (5위)**

---

### 3.6 `panel-vouch` — 페르소나 패널을 "평균"으로 뭉개지 않기 (6위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-05-ai-ux-simulation-agents.md` (도달 여부·행동 수·멈칫한 지점)
- `04-video-and-content-ai/2026-12-01-shorts-customer-persona-review.md` (렌더 전·후 2단계, JSON 점수+이탈 타임스탬프, **자동 폐기 신호 아님**)
- `00-threads-inbox/2026-12-02-decision-review-anti-sycophancy.md` (순응성·앵커링, 세션 분리·블라인드)
- `00-threads-inbox/2026-12-02-serverbench-agent-eval.md` (기준선 동결·홀드아웃 재검증)
- `00-threads-automation-inbox/2026-12-04-merge-ready-eval-set.md` (채점 전에 얼려야)
- `00-threads-automation-inbox/2026-12-10-unhobbling-agent-harnesses.md` (호출당 리뷰어 +89% — 리뷰어를 늘리는 리추얼의 비용)

**해결 문제**
"이거 좋아?"라고 한 모델에 물으면 순응한다. 5인이 찬성해도 전환율의 증거가 아니고, 평균만 내면 **이견**이 사라진다. 블라인드·순서 무작위화·기준선 동결이 없으면 점수는 재현되지 않는다.

**구현 아이디어**
`packet`(같은 입력을 N개 격리 패킷으로, 옵션 순서 무작위·상호 참조 없음·루브릭 고정) → `score`(리뷰어별 JSON 수집·스키마 검사·**점수마다 근거 인용 필수**) → `aggregate`(기준별 중앙값·IQR·쌍별 일치율, 분산 큰 기준은 `DISAGREE`로 표시) → `gate`(자동 폐기 없이 **사람 트리거 목록**만) → `ledger`(누가 어떤 순서를 봤는지 감사). LLM 호출은 에이전트가 하고, 이 도구는 **패킷·집계·감사**만 한다.

**시너지** `output-guard`(리뷰어 JSON 형식·값), `exec-critic`(기준선 동결 원리), `hobble-audit`(리뷰어 수를 늘리는 리추얼 비용 — 44티켓 벤치마크의 "+89% 호출당 리뷰어" 경고와 정면으로 맞물린다).

**점수** 실용성 6.0 · 완성도 8.0 · 차별성 7.5 → **7.05 (6위)**

---

### 3.7 `done-proof` — 증거 없으면 done 없다 (7위)

**결합 문서**
- `00-threads-inbox/2026-12-02-agentproof-task-contract.md` (목표·만질 것·만지면 안 되는 것·위험등급·되돌리기·수용 기준)
- `00-threads-automation-inbox/2026-12-04-done-line-rollback.md` ("이러면 끝" 한 줄 + 작업 전 커밋)
- `00-threads-inbox/2026-12-02-agent-code-review-capacity.md` (승인 스탬프=검토 증거)
- `00-threads-automation-inbox/2026-12-04-eval-context-isolation.md` (설정·기억·도구 4겹 격리)
- `00-threads-inbox/2026-12-02-automation-bottleneck-review-queue.md` (승인 대기 병목)

**해결 문제**
"테스트 통과 = 끝"이라고 믿고 넘기면, 만지면 안 되는 것을 만졌거나 되돌릴 지점이 없거나 음성 검사(안 깨졌는지)를 안 했다. `run-journal`은 **기록**하지만 **판정**하지 않는다.

**구현 아이디어**
계약 파일 → `open`(git rev·파일 해시·dirty 상태 기준선) → `verify`(수용 기준 명령을 임시 복사본에서 격리 env로 실행, 종료 코드·stdout 정규식, 금지 경로 diff, 음성 검사) → `close`(PASS + `rollback_ref` 있을 때만) → `ledger`. 증거는 `evidence.md` + 해시.

**겹침 주의(정직하게)**: `merge-gate`의 "범위 이탈"과 `exec-critic`의 "동결 테스트"가 이미 일부를 덮는다. 카드 단위(머지 이전)로 옮긴다는 차이뿐이라 **차별성 5.0**. 그래서 7위.

**점수** 실용성 7.5 · 완성도 8.0 · 차별성 5.0 → **6.90 (7위)**

---

### 3.8 `review-budget` — 사람이 읽을 수 있는 양으로 제한 (8위)

**결합 문서**
- `00-threads-inbox/2026-12-02-agent-code-review-capacity.md` (200~400줄·400~500줄/시간·60~90분·결함 70~90%)
- `00-threads-inbox/2026-12-02-automation-bottleneck-review-queue.md` (병목은 검수자 책상으로 이동, WIP 상한 = 처리량×목표 대기)
- `00-threads-automation-inbox/2026-12-05-open-code-review-hybrid.md` (재현율을 일부러 낮춘 결정론 리뷰)
- `00-threads-automation-inbox/2026-12-04-claude-security-ci-gate.md` (필수 상태 검사 등록이 따로 필요)
- `00-threads-automation-inbox/2026-12-04-pr-link-html-ci-gate.md` (Approve는 사람 눈에 의존)

**해결 문제**
에이전트가 하루 1,000줄을 내면 전 줄 리뷰에 2~3시간. 3,000줄이면 리뷰가 하루 일과. 상한이 없으면 병목이 검수자로 온다. "다 봤다"는 증거도 남지 않는다.

**구현 아이디어** `measure`(diff 줄 수를 코드/테스트/문서/생성물/락으로 분류, `git numstat`) → `gate`(유효 ≤400줄, 권장 200) → `queue`(`gh` JSON 또는 로컬 git으로 단계별 대기 중앙값·p90, WIP 상한) → `stamp`(승인 범위 해시를 git note로) → `report`.

**시너지** `merge-gate`(위험 판정)와 역할 분리: 이 도구는 **양·대기·증거**. **차별성 5.5.**

**점수** 실용성 7.0 · 완성도 7.0 · 차별성 5.5 → **6.55 (8위)**

---

### 3.9 `model-pin` — 로컬 추론은 그리드로 재고 고정 (9위)

**결합 문서**
- `00-threads-automation-inbox/2026-12-05-llama-bench-param-sweep.md` (카르테시안 곱·JSON 출력 — 우리가 만들 것은 얇은 오케스트레이터)
- `00-threads-automation-inbox/2026-12-05-gguf-target-size-budget.md` (`--target-size`/`--target-bpw`, 93% 승률, **파일 크기는 런타임 메모리가 아니다**)
- `02-claude-code-and-mcp/2026-11-30-claude-code-local-limit-switch.md` (한도 소진 폴백 모델)
- `00-threads-automation-inbox/2026-12-04-small-model-harness-first.md` (모델 교체보다 하네스, 그다음 라우팅)

**해결 문제**
flash attention·KV 양자화·컨텍스트 깊이·MoE 오프로드를 감으로 고른다. 파일 크기를 메모리로 착각한다. 폴백 모델의 품질을 재지 않는다.

**구현 아이디어** `grid`(조합 생성 → `llama-bench` JSON 수집) → `ledger`(기계 지문과 함께 저장) → `freeze`(선택 조합·근거·해시) → `regress`(변경 시 재측정, 허용 오차 밖이면 exit 10) → `budget`(목표 크기 ↔ 컨텍스트 깊이 타당성).

**시너지** `budgetctl`(측정에 쓴 호출 비용) 정도. **전제가 로컬 llama.cpp라 실용성 5.0.** 게다가 `claude-code-local-limit-switch`는 무료/로컬 폴백이라 **하네스 쪽 도구가 먼저**라는 문서 결론과도 맞다.

**점수** 실용성 5.0 · 완성도 7.0 · 차별성 8.0 → **6.50 (9위)**

---

## 4. 점수표와 산식

| 도구 | 실용성(×0.4) | 완성도(×0.3) | 차별성(×0.3) | 총점 |
|---|---|---|---|---|
| compaction-gate | 9.5 → 3.80 | 9.0 → 2.70 | 8.5 → 2.55 | **9.05** |
| fetch-sentry | 8.5 → 3.40 | 9.0 → 2.70 | 7.5 → 2.25 | **8.35** |
| mem-intake | 8.5 → 3.40 | 8.0 → 2.40 | 8.0 → 2.40 | **8.20** |
| restore-drill | 7.0 → 2.80 | 8.5 → 2.55 | 9.0 → 2.70 | 8.05 |
| reuse-guard | 6.5 → 2.60 | 9.0 → 2.70 | 9.0 → 2.70 | 8.00 |
| panel-vouch | 6.0 → 2.40 | 8.0 → 2.40 | 7.5 → 2.25 | 7.05 |
| done-proof | 7.5 → 3.00 | 8.0 → 2.40 | 5.0 → 1.50 | 6.90 |
| review-budget | 7.0 → 2.80 | 7.0 → 2.10 | 5.5 → 1.65 | 6.55 |
| model-pin | 5.0 → 2.00 | 7.0 → 2.10 | 8.0 → 2.40 | 6.50 |

**점수 기준**
- **실용성** — 지금 이 저장소·환경에서 며칠 안에 실제로 쓰이게 되는가(빈도 × 고통 × 전제 비용). 전제가 없는 것(로컬 GPU, 캐시 미구축)은 깎는다.
- **완성도** — 표준 라이브러리만으로 **결정론적 판정**이 가능한가, 종료 코드·테스트 목록으로 닫을 수 있는가, 슬롯이 작은가.
- **차별성** — 기존 13개와 판정 대상이 겹치지 않는가, 공개 도구가 이미 더 잘하는가. `done-proof`·`review-budget`은 `merge-gate`와 겹쳐 감점.

---

## 5. 상위 3개 상세 스펙 (구현 착수용)

세 도구 모두 **폴더 = 도구** 규약을 따른다: `<도구>/README.md` + `docs/PLAN.md`(스키마·CLI 정본) + `docs/ARCHITECTURE.md` + `bin/`(POSIX·Windows 래퍼) + `tests/`(표준 `unittest`), Python 3.10+, 외부 패키지 0, 네트워크는 명시적으로 허용한 경우만, SQLite WAL, `--json`, `selftest`, `doctor`, 종료 코드 `0/10/20`(+도구별 세부 코드), 파일 쓰기는 `newline="\n"`.

### 5.1 `compaction-gate`

**목적** — 압축 산출물(요약)을 입력으로 받아 **슬롯 완전성·근거·소실·루프**를 판정한다. 압축을 대신하지 않는다(그건 모델이 한다).

**CLI**
```
compaction-gate init [--db PATH]
compaction-gate check --source F --summary F [--prev F] [--session S --seq N] [--json]
compaction-gate terms --source F            # 원문에서 뽑은 숫자·날짜·경로·명령·ID
compaction-gate diff --summary A --summary B # 사라진 DECISIONS·CONSTRAINTS
compaction-gate budget --source F --max-chars N
compaction-gate guard --db PATH [--max-consecutive 2]  # 연속 압축 초과 → exit 20
compaction-gate ledger --session S | --last N
compaction-gate stats
compaction-gate selftest | doctor | version
```

**종료 코드** `0 PASS` · `10 WARN`(고칠 수 있는 손실) · `20 BLOCKED`(숫자·금액·경로·금지규칙 소실, 슬롯 누락) · `2 사용법`

**DDL**
```sql
PRAGMA journal_mode=WAL;

CREATE TABLE sessions(
  id TEXT PRIMARY KEY,              -- 하네스 세션 id
  parent_id TEXT,                   -- 압축 후 회전 계보
  started_at TEXT NOT NULL,
  model TEXT, effective_window INTEGER
);

CREATE TABLE compactions(
  id INTEGER PRIMARY KEY,
  session TEXT NOT NULL REFERENCES sessions(id),
  seq INTEGER NOT NULL,             -- 1,2,3…
  created_at TEXT NOT NULL,         -- ISO8601 +09:00
  source_path TEXT NOT NULL,
  source_sha256 TEXT NOT NULL,
  source_chars INTEGER NOT NULL,
  summary_path TEXT NOT NULL,
  summary_sha256 TEXT NOT NULL,
  prev_summary_sha256 TEXT,         -- 병합인지 from-scratch인지 판별
  tokens_before INTEGER, tokens_after INTEGER,   -- 실측 없으면 char/3.2 근사, is_estimate로 표시
  is_estimate INTEGER NOT NULL DEFAULT 1,
  verdict TEXT NOT NULL CHECK(verdict IN ('PASS','WARN','BLOCKED')),
  reason_codes TEXT NOT NULL,       -- JSON 배열 '["C004","C007"]'
  UNIQUE(session, seq)
);

CREATE TABLE slot_lines(
  compaction_id INTEGER NOT NULL REFERENCES compactions(id),
  slot TEXT NOT NULL CHECK(slot IN ('GOAL','CONSTRAINTS','PROGRESS','DECISIONS','OPEN','NEXT')),
  line_no INTEGER NOT NULL,
  text TEXT NOT NULL,
  evidence TEXT CHECK(evidence IN ('QUOTED','TERM_HIT','NONE','OVERRIDDEN')),
  evidence_ref TEXT,
  PRIMARY KEY(compaction_id, line_no)
);

CREATE TABLE terms(             -- 원문에서 뽑은 토큰
  compaction_id INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('number','money','date','path','command','id')),
  value TEXT NOT NULL,
  PRIMARY KEY(compaction_id, kind, value)
);

CREATE TABLE lost_terms(compaction_id INTEGER, kind TEXT, value TEXT, severity TEXT, PRIMARY KEY(compaction_id, kind, value));
CREATE TABLE overrides(compaction_id INTEGER, line_no INTEGER, by TEXT, reason TEXT, at TEXT, PRIMARY KEY(compaction_id, line_no));
CREATE INDEX idx_compactions_session ON compactions(session, seq DESC);
```

**함수 시그니처**
```python
# model.py
Slot = Literal["GOAL","CONSTRAINTS","PROGRESS","DECISIONS","OPEN","NEXT"]
@dataclass(frozen=True)
class Term: kind: str; value: str
@dataclass(frozen=True)
class SummaryLine: slot: Slot; line_no: int; text: str
@dataclass(frozen=True)
class Report:
    verdict: Literal["PASS","WARN","BLOCKED"]; codes: list[str]
    missing_slots: list[Slot]; unevidenced: list[int]
    lost: list[Term]; ratio: float; to_json: Callable[[], dict]

def parse_summary(text: str) -> tuple[list[SummaryLine], list[str]]      # codes: C001~C003
def build_terms(text: str) -> dict[str, set[str]]                        # kind -> values
def normalize(s: str) -> str                                             # NFKC, lower, 공백 접기
def evidence_of(line: SummaryLine, source_norm: str, terms: dict[str, set[str]]) -> tuple[str, str | None]
def check(source: str, summary: str, prev: str | None, policy: Policy) -> Report
def decide(report: Report, policy: Policy) -> int                        # 0/10/20
def consecutive_compactions(db: Path, session: str) -> int
```

**규칙 24개(요약)** — C001 6슬롯 누락 / C002 슬롯당 0줄 / C003 중복 줄 / C004 금액·숫자 소실(BLOCKED) / C005 날짜 소실(BLOCKED) / C006 경로·파일명 소실(BLOCKED) / C007 명령 소실(WARN) / C008 식별자(PR·커밋·이슈) 소실 / C009 CONSTRAINTS의 금지 규칙 소실(BLOCKED) / C010 부정 표지 반전(금지→허용, BLOCKED) / C011 GOAL이 첫 사용자 목표와 불일치 / C012 NEXT가 검증 불가능한 문장 / C013 PROGRESS에 근거 없는 완료 주장 / C014 DECISIONS에서 버린 대안 사라짐(WARN) / C015 OPEN이 빈 채로 다음 단계 확정 / C016 슬롯 간 모순(같은 토큰 다른 값, BLOCKED) / C017 요약이 원문보다 김 / C018 압축률 98% 초과(WARN) / C019 이전 요약 병합 흔적 없음(from-scratch, WARN) / C020 연속 압축 3회 이상(BLOCKED) / C021 재주입 예산 초과(파일 5개·50K 토큰 기준) / C022 원문 sha 불일치 / C023 시간대 표기 불일치 / C024 과거 압축에서 사라진 DECISIONS 재등장(모순).

**테스트 목록(약 120)** — 슬롯 파서 18(순서 뒤바뀜·중첩 코드펜스·한국어 헤딩·CRLF·BOM) / 토큰 추출 24(₩·원·억·만·`12/11`·`2026-12-11`·`v2.1.334`·경로/명령/URL) / 근거 판정 16 / 소실 판정 20 / 부정 반전 6 / 루프·병합 10 / DDL·마이그레이션 6 / CLI·종료 코드·`--json` 스키마 14 / `selftest`·`doctor` 6.

**마일스톤** M1 슬롯 파서+토큰+근거(테스트 58) → M2 소실·부정·모순(테스트 38) → M3 원장·루프·병합(테스트 18) → M4 CLI·doctor·README(테스트 16).

**쓰지 말아야 할 곳** — 압축 자체를 대신하게 하지 말 것. 이 도구는 판정만 하고, 요약은 모델이 쓴다.

---

### 5.2 `fetch-sentry`

**목적** — 수집 결과(HTML/JSON/CSV)를 **계약**과 대조해 "0건·부분·차단·드리프트"를 각각 다른 코드로 낸다.

**CLI**
```
fetch-sentry init
fetch-sentry register --job price-watch --contract contracts/price.json
fetch-sentry check --job price-watch --html snapshot.html [--url U] [--save-snapshot DIR] [--json]
fetch-sentry history --job price-watch --last 20
fetch-sentry drift --job price-watch
fetch-sentry open --job price-watch --last      # 마지막 산출물 경로 출력(사람이 1건 열기)
fetch-sentry selftest | doctor | version
```

**계약 예**
```json
{
  "name": "price-watch",
  "kind": "html-list",
  "min_items": 1, "max_items": 50,
  "item_anchor": "li.product",
  "fields": {
    "title": { "required": true, "min_length": 2 },
    "price": { "required": true, "type": "money", "currency": "KRW",
               "min": 100, "max": 10000000, "reject_zero": true }
  },
  "blocked_markers": ["Sorry", "unusual traffic", "로그인이 필요", "captcha", "접근이 제한"],
  "robots": "strict",
  "max_age_hours": 36,
  "extraction_order": ["jsonld", "meta", "regex"]
}
```

**판정 순서** `robots(POLICY)` → `http status` → `blocked_markers(BLOCKED_PAGE)` → `item_count(EMPTY)` → `required fields(PARTIAL)` → `value range(SUSPECT)` → `anchor drift(DRIFT)` → `frozen values(SUSPECT)`.

**종료 코드** `0 OK` · `11 EMPTY` · `12 PARTIAL` · `13 BLOCKED_PAGE` · `14 DRIFT` · `15 SUSPECT` · `16 POLICY` · `2 사용법`

**DDL**
```sql
PRAGMA journal_mode=WAL;
CREATE TABLE jobs(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, contract_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE runs(
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
  started_at TEXT NOT NULL, url TEXT, http_status INTEGER, bytes INTEGER,
  item_count INTEGER, verdict TEXT NOT NULL, reason_code TEXT,
  html_sha256 TEXT, anchors_json TEXT, snapshot_path TEXT
);
CREATE TABLE extracts(run_id INTEGER NOT NULL, item_key TEXT NOT NULL, field TEXT NOT NULL, value TEXT, unit TEXT);
CREATE TABLE baselines(job_id INTEGER NOT NULL, field TEXT NOT NULL, anchor_hash TEXT,
  first_ok_at TEXT, last_ok_at TEXT, consecutive_fail INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(job_id, field));
CREATE INDEX idx_runs_job ON runs(job_id, started_at DESC);
```

**함수 시그니처**
```python
@dataclass(frozen=True)
class Contract: name: str; kind: str; min_items: int; fields: dict[str, FieldSpec]
                 blocked_markers: list[str]; robots: str; max_age_hours: int
def load_contract(path: Path) -> Contract
def extract_html(html: str, c: Contract) -> tuple[list[dict[str, str]], Anchors]
def extract_jsonld(html: str) -> list[dict]          # <script type="application/ld+json">
def extract_meta(html: str) -> dict[str, str]        # og:*, price:amount
def robots_allows(url: str, ua: str) -> bool         # urllib.robotparser + 캐시
def judge(items: list[dict], c: Contract, base: Baselines, prev: Run | None) -> Verdict
def exit_code(v: Verdict) -> int
```

**테스트 목록(약 110)** — HTML 파서 20(중첩·깨진 태그·표 밖 행) / JSON-LD 14(단일·배열·중첩 offer·통화) / meta 8 / 정규식 폴백 10 / 판정 24(빈 목록·필수 필드·0원·음수·동결·앵커 드리프트) / robots 8 / 차단 문구 8 / 원장·기준선 8 / CLI·종료 코드·`--json` 10.

**마일스톤** M1 계약·HTML 추출(테스트 42) → M2 JSON-LD·meta·폴백(32) → M3 판정·기준선·드리프트(26) → M4 CLI·snapshot·doctor(10).

**cron-guard와의 계약** — `cron-guard wrap price-watch -- fetch-sentry check …`로 감싸면 "돌았나"(cron-guard)와 "내용이 맞나"(fetch-sentry)가 한 원장에 남는다. 종료 코드 `11~16`은 cron-guard에서 **실패로 취급**되게 매핑한다.

---

### 5.3 `mem-intake`

**목적** — 기억 **쓰기**의 입구. 후보를 받아 3문으로 거르고, 중복·대체를 정리해 SSOT 하나에 넣는다. 읽기(`bridge-mem`)는 건드리지 않는다.

**CLI**
```
mem-intake init
mem-intake add --summary "…" --kind rule|plan|trap|preference|fact|state \
               [--source PATH --quote "…" --verified-at 2026-12-11] [--layer L1..L3] [--json]
mem-intake intake --from-json candidates.json [--dry-run] [--json]
mem-intake query "배포 규칙" [--limit 5] [--include-retired]
mem-intake view render --out facts.md
mem-intake export --for bridge-mem --out bridge_batch.json
mem-intake drift [--fix-list out.md]
mem-intake orphans [--min-links 2]
mem-intake ttl-sweep [--dry-run]
mem-intake stats | selftest | doctor | version
```

**종료 코드** `0 전부 수용` · `10 일부 거부(사유 출력)` · `20 전부 거부` · `2 사용법`

**DDL**
```sql
PRAGMA journal_mode=WAL;
CREATE TABLE facts(
  id TEXT PRIMARY KEY,               -- sha256(normalize(subject|claim)) 앞 16자
  subject TEXT NOT NULL, claim TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('rule','plan','trap','preference','fact','state')),
  layer TEXT NOT NULL CHECK(layer IN ('L0','L1','L2','L3')),
  ttl_days INTEGER, verified_at TEXT,
  source_path TEXT, source_quote TEXT, source_sha256 TEXT,
  supersedes TEXT REFERENCES facts(id),
  retired_at TEXT, retired_reason TEXT,
  confidence TEXT CHECK(confidence IN ('verified','inferred','unverified')),
  created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE facts_fts USING fts5(claim, subject, content='facts', content_rowid='rowid');
CREATE TABLE fact_links(fact_id TEXT, target TEXT, rel TEXT, PRIMARY KEY(fact_id, target, rel));
CREATE TABLE intake_log(id INTEGER PRIMARY KEY, at TEXT, candidate_sha TEXT,
  decision TEXT CHECK(decision IN ('ACCEPT','REJECT','DUP','SUPERSEDE')), reason_code TEXT);
```

**함수 시그니처**
```python
def normalize(s: str) -> str
def fact_id(subject: str, claim: str) -> str
def simhash64(text: str, shingle: int = 5) -> int          # 문자 5-gram
def hamming(a: int, b: int) -> int                          # ≤3 → 중복 후보
def admission(c: Candidate) -> tuple[str, str | None]       # ('ACCEPT'|'REJECT', 'RE_READABLE'|'NO_PROVENANCE'|…)
def find_duplicates(db: Path, c: Candidate) -> list[FactRef]
def apply(db: Path, c: Candidate, decision: str) -> FactRef # 트랜잭션 1개
```

**거부 사유 코드** `RE_READABLE`(도구로 다시 읽을 수 있음) / `NOT_DERIVED`(원문 관찰 그대로 — L0만) / `NO_PROVENANCE`(루프 위험인데 출처 없음) / `DUPLICATE` / `SUPERSEDED`(더 새 사실 있음) / `TTL_EXPIRED`.

**테스트 목록(약 130)** — 정규화·ID 10 / SimHash·중복 18(표현만 다른 문장·숫자만 다른 문장) / 입수 3문 24 / 대체·retire 12 / TTL 12 / FTS·조회 12(살아 있는 사실만) / 드리프트 12 / export 스키마 10 / CLI·종료 코드·`--json` 12 / 동시 쓰기 1개(WAL) 8.

**마일스톤** M1 정규화·ID·DDL(28) → M2 중복·대체(30) → M3 3문·TTL·드리프트(44) → M4 FTS·export·CLI(28).

**bridge-mem과의 경계(한 줄)** — 쓰기는 `mem-intake`만, 읽기·렌더는 `bridge-mem`만. 두 곳에 쓰지 않는다(`agent-memory-ssot`의 SSOT 규칙).

---

## 6. 다음 단계 제안

1. **1순위부터 하나만** 착수한다(사용자 규칙: Opus급 플랜 → 순차 구현). 각 도구의 `docs/PLAN.md`에 이 문서의 DDL·시그니처·테스트 목록을 그대로 옮기고, M1 테스트가 green일 때 다음 마일스톤으로 간다.
2. `compaction-gate`는 **지금 있는 실제 압축 산출물 1건**으로 먼저 `check`를 돌려 오탐률을 재야 한다(수치 캘리브레이션 없이 규칙만으로는 조용한 실패가 생긴다).
3. `fetch-sentry`는 **morning-radar** 정도의 공개 RSS/HTML 1~2개에 붙여 2주 관찰한 뒤 `min_items`·`blocked_markers`를 확정한다.
4. `mem-intake`는 **기존 토픽 파일 몇 개를 후보 JSON으로 변환**해 `--dry-run`으로 거부 사유 분포부터 본다(거부율이 80%를 넘으면 규칙이 너무 빡빡한 것).
5. CI는 루트 `.github/workflows/ci.yml`의 매트릭스에 도구 폴더를 추가하는 방식(변경 도구만 실행)으로 붙인다. `compaction-gate`·`fetch-sentry` 둘 다 **네트워크 0**으로 테스트가 끝나야 한다(픽스처 HTML 사용).

---

## 7. 미확인·한계 (정직하게)

- **문서는 조사 시점 기록이다.** `semantic-cache-guards`의 6.4%·98.7%는 Actian의 Banking77(영어) 실험이고 **한국어 성능은 미측정**이다. `fetch-sentry`의 규칙 임계(±30% 앵커 변화)는 우리 데이터에서 캘리브레이션해야 한다.
- **컴팩션 수치의 일반화 금지.** 400K·13K·50K·25K는 Claude Code·특정 논문의 값이고, 다른 하네스는 50%·최근 30%·첫 3개 메시지 등 **서로 다른 정책**을 쓴다. `compaction-gate`의 기본 정책은 "정책 파일로 바꿀 수 있게" 두고, 특정 하네스 값을 하드코딩하지 않는다.
- **`mem-intake`의 중복 임계(해밍 ≤3)** 는 검증되지 않은 출발값이다. 문서의 실측은 "위키 밀도가 검색 비용을 줄인다"까지이고, SimHash 임계는 우리 데이터로 조정해야 한다.
- **`reuse-guard`는 캐시가 먼저 있어야** 의미가 있다(그래서 5위). 지금 캐시가 없다면 도입 시점에 함께 만드는 것이 맞다.
- **`done-proof`·`review-budget`의 차별성 점수는 낮다** — `merge-gate`(범위·격리)·`exec-critic`(동결 테스트)와 판정 대상이 겹친다. 만들더라도 `merge-gate`를 확장하는 편이 나을 수 있다.
- 외부 도구 대체 관계는 확인하지 않았다(예: `changedetection.io`가 이미 "0건"을 알려주는지, `litestream`이 자체 검증을 하는지). 도입 전 1회 확인이 필요하다.
- `tech-archive` 문서 일부는 `00-threads-*`(검수 대기)이고, 그중 `2026-12-05-*` 26건은 아직 `01~06`으로 분류되지 않았다. 여기서 인용한 문서는 **원문 링크가 살아 있는 것**만 골랐지만, 폴더가 옮겨지면 상대 경로가 바뀐다(이 문서의 경로는 2026-12-11 기준 저장소 루트 상대).
