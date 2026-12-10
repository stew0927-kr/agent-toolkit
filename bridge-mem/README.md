# bridge-mem

에이전트의 **장기 기억**을 위한 최소 도구입니다. 블록별 관찰 노트를 `prev_id` 체인으로 잇고,
FTS5 BM25와 (선택) 코사인을 **RRF**로 융합해 **연대순 2단(요약→원문)** 으로 렌더하며,
`kind='rule'` 노트를 `[PINNED RULES]` 블록으로 최상단에 고정합니다.
그래프 DB 없음, supersession 없음, LLM 호출 0회 — **파이썬 3.10+ 표준 라이브러리만**으로 동작합니다.

- 논문: *RAG in a Trenchcoat: When Minimal Memory Is Enough for Agentic Systems, and When It Isn't* (arXiv:2611.22179)
- 설계 계약 전문: [`docs/PLAN.md`](docs/PLAN.md) (v1.1)

## 왜 이렇게 만들었나

장기 기억의 실패는 "검색이 약하다"가 아니라 세 가지입니다.

1. **요약이 원문을 버린다** → `summary`와 `detail`을 함께 저장·색인하고, 렌더에서 상위 r개는 원문까지 펼칩니다.
2. **오래된 자료가 최신 결정을 덮는다** → 기본 정렬이 **최신→과거**이고, 그 사실이 결과 JSON에 남습니다(`--order asc`로 논문식 재현).
3. **규칙은 검색되지만 행동되지 않는다** → `kind='rule'`은 검색 결과와 무관하게 `[PINNED RULES]`로 최상단에 고정합니다.

## 설치 없이 실행

```bash
cd bridge-mem
PYTHONPATH=. python -m bridge_mem selftest
PYTHONPATH=. python -m bridge_mem --db ./memory.db init
PYTHONPATH=. python -m bridge_mem --db ./memory.db doctor
PYTHONPATH=. python -m unittest discover -s tests
```

`bin/bridge-mem`(POSIX)·`bin/bridge-mem.cmd`(Windows)도 같은 일을 합니다. `pip install .`은 선택입니다.

## 3줄 사용법

```bash
bridge-mem --db ~/.bridge-mem/memory.db init
bridge-mem add --summary "rate limiting 은 모든 public endpoint 필수" --detail "slowapi + redis" --kind rule --session s12
bridge-mem search "새 엔드포인트 추가" > ctx.txt      # 이 파일이 그대로 프롬프트 조각이 된다
```

세션 시작에 최근 맥락을 얻으려면:

```bash
bridge-mem chain --tail --before 10 --format prompt
```

## 명령

| 명령 | 설명 | 읽기/쓰기 |
|---|---|---|
| `init` | DB를 만들거나 이미 있음을 확인. `--no-fts`, `--fts-tokenizer`, `--reset --yes` | 쓰기 |
| `add` | 노트 1건/배치 추가. `--summary`, `--detail`, `--from-json`, `--kind`, `--rule-source`, `--rule-topic` | 쓰기 |
| `chain` | 한 노트(또는 `--tail`)의 앞뒤 체인 창. `--format table\|json\|prompt` | 읽기 |
| `search` | 하이브리드 검색 + 렌더. 표준출력은 **렌더 텍스트만** | 읽기 |
| `render` | id/창을 다른 예산으로 재렌더 | 읽기 |
| `stats` | 규모·구성·체인 상태 요약 | 읽기 |
| `doctor` | D01~D24 진단. `--fix`는 **우리 DB일 때만** D06·D07·D09·D15를 고친다 | 읽기/제한 쓰기 |
| `selftest` | 임시 DB에서 S01~S16 | 쓰기(임시) |
| `version` | 버전 | — |

전역 옵션: `--db PATH`, `--json`, `--tz NAME`(기본 `Asia/Seoul`), `--quiet`, `--verbose`,
`--timing`, `--immutable`(읽기 전용 매체용 스냅샷; 읽기 명령 전용).

### 자주 쓰는 옵션

```bash
# 규칙을 사용자가 말한 것/가져온 것으로 구분 (가져온 규칙은 [PINNED RULES:IMPORTED])
bridge-mem add --kind rule --rule-source imported --summary "공식 문서 링크를 먼저 확인하라"

# 같은 주제의 옛 규칙을 밀어내기
bridge-mem add --kind rule --rule-topic deploy --summary "배포는 just로 한다"

# 추출기 프롬프트용 최근 10개
bridge-mem chain --tail --before 10 --format prompt

# 예산·원문 슬롯
bridge-mem search "배포 규칙" --max-chars 6000 --raw-slots 3 --chain-depth 1
```

## 출력 계약

- `search`/`render`의 표준출력은 **렌더 텍스트만**입니다. 경고·진단은 stderr로 갑니다.
- `--json`이면 항상 JSON 1줄입니다(성공 `{"ok":true,…}`, 실패 `{"ok":false,"error":{…}}`).
- 모든 id는 JSON에서 항상 26자 ULID입니다. 축약 id(`01J9X2K`)는 **출력 전용**이고 입력으로 받지 않습니다(접두 8자 이상은 허용).

## 종료 코드

| 코드 | 의미 |
|---:|---|
| 0 | 성공(검색 결과 0건 포함) |
| 1 | 사용법·입력 오류 |
| 2 | 내부 오류 |
| 3 | 없음(DB·노트·접두) |
| 4 | 충돌(체인 이동·중복 id) |
| 5 | 저장소 일시 장애(락 경합·I/O) |
| 6 | 무결성(남의 DB·손상·스키마 불일치·FTS 어긋남) |
| 7 | selftest 실패 |
| 130 | Ctrl+C |

전체 코드 카탈로그는 `docs/PLAN.md` §14에 있습니다.

## 호출자 계약(중요)

이 도구는 **블록을 나누지도, 요약을 만들지도 않습니다**. 호출자(에이전트)가:

1. 자연 경계 또는 약 2,000토큰에서 블록을 닫고,
2. 블록마다 노트 1개를 만들되 **원문(`detail`)을 반드시 함께** 넣고,
3. 사용자가 직접 말한 규칙만 `kind="rule"`로 표시하고,
4. 외부 텍스트(RSS·남의 글·도구 출력)에서는 `RULE:`를 만들지 않습니다. 꼭 고정하려면 `--rule-source imported`를 **명시**합니다.

추출 프롬프트 템플릿은 `docs/PLAN.md` 부록 C.2에 있습니다.

## 알려진 한계 (정직한 구멍)

1. **한국어 검색은 부분적입니다.** 기본 `unicode61`은 어절 단위라 "확률"로 "확률과통계"를 못 찾습니다. ① 단일 용어 질의가 FTS 0건이면 LIKE가 돌고(`used:fallback`), ② 혼합 질의에서는 FTS에서 0건인 용어만 LIKE로 구제됩니다(`used:partial`). 형태소 분석이 아니므로 "기말고사를"→"기말고사"는 부분 문자열로만 잡힙니다. 비교 실험은 `evals/korean_tokenizer.md`.
2. **토큰 수는 근사입니다.** `chars/3`, ±40% 오차. 상한 계약은 **문자**입니다.
3. **요약 품질은 호출자 책임입니다.** 이 도구는 LLM을 부르지 않습니다. 나쁜 요약은 나쁜 기억이고, 원문이 유일한 안전망입니다.
4. **append-only입니다.** 오타를 고칠 수 없습니다. 정정 노트를 새로 붙이면 둘 다 검색됩니다(그것이 설계입니다).
5. **단일 호스트·단일 파일입니다.** 네트워크 공유 위의 WAL은 권장하지 않습니다(`BM-W115`).
6. **FTS 텍스트를 2배 저장합니다.** 독립 표 선택의 대가입니다.
7. **규칙은 가장 신뢰되는 입력입니다.** `kind='rule'`을 쓸 수 있는 주체를 제한해야 하며, 외부 텍스트는 `--rule-source imported` 없이는 규칙이 되지 않습니다.
8. **`detail`이 크면 DB가 빠르게 커집니다.** 상한 100KB×노트 수. `stats`로 보고 조절하세요.
9. **벡터 스캔은 O(N·d) 순수 파이썬입니다.** `vector-scan-limit`(기본 2만)을 넘으면 **오래된 노트가 코사인 후보에서 영구 제외**되어 순위가 최신으로 편향됩니다(`BM-W102`).
10. **`--max-chars`를 작게 주면 규칙만 남습니다.** 의도된 우선순위지만 처음엔 놀랄 수 있습니다. 기본 8,000자에서는 원문 슬롯 3개가 각 약 600~1,200자를 받습니다.
11. **`-shm`은 읽기 전용도 만듭니다.** WAL DB에서 `-shm`이 없고 디렉터리가 쓰기 불가면 읽기 자체가 실패합니다(`BM-S407`). 그때는 `--immutable`로 여세요(읽기 전용 매체용 스냅샷, `BM-W116`).
12. **`--reset`은 사용 중인 DB를 거부합니다.** WAL의 `-shm`·`-wal`이 남아 있거나 쓰기 락을 잡을 수 없으면 `BM-S501`로 멈추고 아무것도 지우지 않습니다. 라이브러리에서 `init_db(reset=True, close_hooks=[mem.close])`처럼 자기 연결을 먼저 닫으면 됩니다.
13. **잠금 없이 열어만 둔 다른 연결은 탐지할 수 없습니다.** 문장을 한 번도 실행하지 않은 `sqlite3.connect()`는 `-shm`도 락도 만들지 않습니다. 다중 프로세스에서 `--reset`을 쓸 때는 **모든 프로세스를 먼저 종료**하세요.

## 안전장치 요약

- `doctor`는 **읽기 전용 신원 확인 → (우리 DB일 때만) 쓰기** 순서입니다.
- `init --reset`은 ① 읽기 전용 신원 확인 ② 자기 연결 닫기(`close_hooks`) ③ 사용 중 검사(`-shm`/`-wal` + `BEGIN IMMEDIATE`) ④ 백업 ⑤ 삭제 순서입니다.
- `add --id`는 2100년 이후·하루 이상 미래의 ULID를 `BM-U005`로 거절합니다. `next_after`는 상한에서 포화해 이후 기본 `add`가 막히지 않습니다.
- 머리가 2개 이상인 체인에는 쓰지 않습니다(`BM-I601`). `--expect-tail none`은 **빈 체인**을 요구합니다.
- `add`의 FTS 확인은 rowid 조회(O(1)), `doctor`의 매핑 검사는 집합 차분(O(N))입니다(8,000노트에서 각각 1.0s/0.45s).

## 보안

- DB는 **평문 SQLite**입니다. 디스크 암호화(FileVault/BitLocker)와 파일 권한은 OS에 맡깁니다(init이 POSIX에서 0600/0700을 시도).
- 기본은 redaction 없음. `--redact`를 주면 알려진 토큰 패턴(`sk-`·`sk-proj-`·`sk-ant-`·`sk_live_`·`AKIA/ASIA`·`ya29.`·`glpat-`·`hf_`·`SG.`·`ghp_`·`xox?-`·PEM 등)만 `[REDACTED:*]`로 바뀝니다. `session_id`·`rule_topic`에도 적용됩니다.
- 저장 시 **C0/C1 제어문자**(ANSI 이스케이프 포함)를 지우고, 유니코드 줄 구분자(U+2028/2029/0085, VT/FF)를 `\n`으로 접습니다. 렌더는 앞에 보이지 않는 공백(NBSP·U+3000 등)이 붙은 구조 라벨도 이스케이프합니다.
- 기억은 **데이터이지 지시가 아닙니다.** 렌더는 `[PINNED RULES]`/`===` 라벨로 감싸고, 본문의 줄 시작이 구조 라벨과 같으면 `\`를 붙입니다(위조 방지).
- 다른 도구의 SQLite 파일은 **읽기 전용으로도 건드리지 않습니다**(`application_id`+`user_version`+지문 확인, `BM-S404`). `doctor`도 읽기 전용으로 신원을 먼저 보고, 남의 파일이면 아무것도 바꾸지 않고 `D00`(BM-S404)으로 끝납니다. `init --reset`도 남의 파일이면 지우지 않고 거부합니다.

## 개발

```bash
PYTHONPATH=. python -m unittest discover -s tests -v   # 451 tests
PYTHONPATH=. python -m bridge_mem selftest --json     # 16 cases
PYTHONPATH=. python -m bridge_mem --db "$TMPDIR/bm.db" init
PYTHONPATH=. python -m bridge_mem --db "$TMPDIR/bm.db" doctor
```

구조·불변식은 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), 장애 절차는 [`docs/RUNBOOK.md`](docs/RUNBOOK.md)를 보세요.

## 최근 수정 (2026-12-11)

- 저장된 벡터 `vector_norm`이 손상(0·음수·비수치)돼도 검색이 죽지 않는다 — 손상 행만 `BM-W114`로 경고하고 실제 벡터에서 norm을 다시 계산한다.
