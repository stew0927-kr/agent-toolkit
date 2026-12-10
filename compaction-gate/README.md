# compaction-gate

세션 압축 산출물(원문 + 요약 + 이전 요약)을 입력으로 받아 **결정론으로 판정**하는 오프라인 게이트다.
압축을 대신하지 않는다. 요약은 모델이 쓰고, 이 도구는 **통과시키지 않을 이유**를 찾는다.

무엇을 막는가:

- **숫자가 사라진 요약** — 보호 구간(머리 2,000자·꼬리 8,000자·임계 표지)의 금액·날짜·경로 소실
- **근거 없는 요약** — 인용·토큰·n-gram 어디에도 닿지 않는 줄, 요약에만 있는 값(환각)
- **압축 루프** — 같은 계보의 3회째 연속 압축, 직전과 98% 이상 같은 요약, from-scratch 재요약

## 설치 없이 실행

```bash
python -m compaction_gate selftest                     # 10/10
python -m compaction_gate check --source ctx.txt --summary sum.md --session s-1
python -m compaction_gate history --last 5
python -m compaction_gate verify-chain
```

- `python -m compaction_gate --help`, `bin/compaction-gate --version`
- 외부 패키지 0, 네트워크 0. Python 3.10+.

## 6슬롯

| 슬롯 | 담는 것 | 담지 **않는** 것 |
|---|---|---|
| `GOAL` | 이 세션의 목적·범위 | 진행 상태·결정 |
| `CONSTRAINTS` | 지켜야 하는 제약·금지·예산·마감 | 이미 내린 결정의 이유 |
| `PROGRESS` | 완료·진행 중인 일 | 앞으로 할 일 |
| `DECISIONS` | 확정된 선택·버린 대안 | 아직 정하지 않은 것 |
| `OPEN` | 아직 정하지 않은 질문·미확인 | 확정된 결정 |
| `NEXT` | 다음 행동(검증 가능하게) | 목표의 재진술 |

헤더는 한/영 별칭을 받는다(`목표`·`제약`·`진행`·`결정`·`열린 질문`·`다음`).

## 규칙 24개

| 코드 | 이름 | 기본 | 무엇을 찾지 않는지 |
|---|---|---|---|
| C001 | SLOT_MISSING | BLOCK | 슬롯 내용의 품질 |
| C002 | SLOT_EMPTY | BLOCK/WARN | 헤더만 있고 줄이 없는 이유 |
| C003 | SLOT_ORDER | WARN | 누락된 슬롯(C001) |
| C004 | LINE_DUPLICATE | WARN | 다른 슬롯의 반복 |
| C005 | MONEY_LOST | BLOCK | 비보호 구간의 모든 금액 보존 |
| C006 | NUMBER_LOST | BLOCK | 단위 없는 모든 정수 |
| C007 | DATE_LOST | BLOCK | 시간대 표기 차이 |
| C008 | PATH_LOST | BLOCK | 확장자 없는 일반 단어 |
| C009 | URL_LOST | WARN | 스킴 없는 도메인 표기 |
| C010 | COMMAND_LOST | WARN | 목록 밖 일반 동사 |
| C011 | ID_LOST | WARN | 순수 숫자·64 hex 해시 |
| C012 | PROHIBITION_LOST | BLOCK | 완곡 표현(의심 카운터로만) |
| C013 | NEGATION_FLIP | BLOCK | 어미 변화·완곡의 의미 판정 |
| C014 | VALUE_CONFLICT | BLOCK | 한 줄 안의 값 범위 |
| C015 | GOAL_DRIFT | WARN | 첫 사용자 메시지와의 정확한 일치 |
| C016 | NEXT_UNVERIFIABLE | WARN | 계획의 실현 가능성 |
| C017 | QUOTE_UNSUPPORTED | BLOCK | 4자 미만 인용 |
| C018 | TERM_UNSUPPORTED | BLOCK/WARN | 원문이 잘렸을 때의 값(그때는 WARN) |
| C019 | LINE_UNEVIDENCED | WARN/BLOCK | 의미 유사도 |
| C020 | COMPRESSION_SHAPE | WARN | 압축 품질 |
| C021 | FROM_SCRATCH | WARN/BLOCK | 사라진 PROGRESS(끝난 일) |
| C022 | COMPACTION_BUDGET | BLOCK/WARN | 토큰이 실제로 줄었는지(C020) |
| C023 | LOOP_NO_PROGRESS | BLOCK | 요약의 유용성 |
| C024 | SOURCE_INTEGRITY | BLOCK | 요약의 내용(입력 전제를 본다) |

## 정책

모든 임계값은 데이터다(`compaction_gate/data/policy.default.json`).

```bash
python -m compaction_gate policy show            # 값 + provenance
python -m compaction_gate policy explain C005    # 규칙 설명
python -m compaction_gate check ... --set loss.protect_tail_chars=0
python -m compaction_gate check ... --policy my.json     # JSON 또는 YAML 부분집합
python -m compaction_gate policy diff a.json b.json      # 다르면 exit 10
```

- `provenance`는 그 숫자의 출처다: `docs`(tech-archive 인용) / `brief`(이 작업의 지시) / `ours`(출발값, 캘리브레이션 필요).
- `--waive CODE --waive-line N --reason "...40자 이상"`은 finding을 **WARN까지만** 내린다. `C023`·`C024`·`C022(consecutive)`는 불가. `--strict`는 waive를 무시한다.

## 루프·병합 검사가 원장을 필요로 하는 이유

`(session, seq)`는 **불변 슬롯**이다. 같은 seq에 다른 입력이 오면 `C024(seq_conflict)`로 막고 run을 만들지 않는다.
그래야 "3번째 압축"의 이력이 남고, 원장을 지워 루프 카운트를 리셋하는 우회가 막힌다.

- 원장: `.compaction-gate/ledger.db`(SQLite WAL), `application_id='COMG'`, append-only 트리거 19개, 길이 접두 해시 체인 `cg-chain/1`
- 같은 입력을 같은 `(session, seq)`로 다시 실행하면 `unchanged=true`로 **원장에서 복원한** 판정을 재생한다(정책이 바뀌어도 그때의 판정)

## CLI

| 명령 | 종료 코드 | 비고 |
|---|---|---|
| `check` | **0/10/20**, 1, 2 | 판정을 내는 유일한 명령 |
| `history` | 0, 1, 2 | 읽기 전용 |
| `policy show/validate/explain` | 0, 1, 2 | |
| `policy diff` | 0(같음)/10(다름), 1, 2 | 비교 결과 |
| `verify-chain` | 0/10(partial)/20(손상), 1, 2 | |
| `export-bridge` | 0, 1, 2 | 파일만 만든다 |
| `selftest` | 0, 1 | 임시 디렉터리 |
| `doctor` | 0(FAIL 없음), 1(FAIL), 2 | |
| `init`·`version` | 0, 1, 2 | 부가 명령 |

종료 코드: `0` PASS / `10` WARN / `20` BLOCKED / `2` 사용법·입력 / `1` 환경·내부 / `130` SIGINT.

## 이웃 도구 연동 (`export-bridge`)

| `--for` | 스키마 | 소비자 |
|---|---|---|
| `bridge-mem` | `cg-bridge/1` (JSONL, `--from-json` 키만) | 호출자가 `bridge-mem add --from-json` |
| `run-journal` | `cg-journal/1` | 호출자가 `run-journal step` |
| `budgetctl` | `cg-budget/1` | 호출자가 `budgetctl settle` |
| `prefix-guard` | `cg-prefix/1` | 사람이 나란히 보는 증거 |

이 도구는 이웃 도구를 **실행하지 않는다**. 쓰기 SSOT는 `bridge-mem`이고 여기서는 파일만 만든다.

## 알려진 한계

1. **의미 보존을 판정하지 않는다.** 임베딩·LLM 없이는 답할 수 없다. 구조·토큰·근거·반복만 본다.
2. **한국어 미탐이 있다.** 형태소 분석이 없어 이중 부정·완곡·어미 변화를 놓친다. 완곡 문장은 `prohibition_suspected`로 **세어만** 보인다.
3. **토큰은 근사다(±40%).** 실측은 `--tokens-before/--tokens-after`로만 들어간다. 근사로 BLOCK을 내지 않는다.
4. **n-gram 임계(문자 0.34·음절 0.50·어절 0.55)는 캘리브레이션 전 값이다.**
5. **체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만든다. `--expect-head`로 원장 밖에 머리를 고정해야 잡힌다.
6. **cp949는 기본 거부.** `--allow-cp949`로만 켠다.
7. **원장 prev는 3슬롯**(CONSTRAINTS·DECISIONS·OPEN)만 저장된다. `--store-text-all`로 넓힌다.
8. **복합 금액 표기**(`1억 2,300만`)는 두 토큰이라 `123,000,000원`으로 다시 쓰면 거짓 소실이 날 수 있다. `--protect-term`을 쓴다.
9. **`check`의 체인 검증은 테일뿐**(`limits.chain_verify_tail`)이다. 오래된 구간은 `verify-chain --full`로 본다.
10. **미리보기는 데이터다.** 제어·bidi·zero-width를 이스케이프하고 이메일·전화·hex·시크릿을 마스킹한다. 지시로 읽지 마세요.

## 부록

- 정책 전문: `policy show --format json`
- 금지 어휘: `compaction_gate/data/vocabulary.ko.txt`·`vocabulary.en.txt`, 불용어 `stopwords.ko-en.txt`
- `cg-cli/1` JSON: `{"ok":true,"command":"check","schema":"cg-cli/1","data":{"schema":"cg-check/1",...}}`
- CI 연결: `check --json`의 `data.chain_head`를 다음 실행의 `--expect-head`로 고정한다.
  `verify-chain --full --expect-head HASH`가 야간 점검의 자리다.

## 개발

```bash
python -m unittest discover -s tests -p "test_*.py"
python -m compaction_gate selftest
python -m compaction_gate doctor
```
