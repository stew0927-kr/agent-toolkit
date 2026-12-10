# compaction-gate 구조

한 장 요약: **입력 3개(원문·요약·이전 요약) + 원장 → 결정론 판정 → SQLite WAL 원장 + 해시 체인**.

## 1. 파이프라인 (`check`)

```
[cli.cmd_check]
  ① resolve_input/read_text_limited   경로 봉인 · 상한 읽기 · utf-8-sig→utf-8(→cp949)
  ② normalize                          BOM·CRLF·NFC·은닉문자·제어문자·전각숫자·공백
  ③ parse_slots                        6슬롯(영/한 별칭·마크다운·펜스·JSON)
  ④ extract_terms / extract_prohibitions
                                       7종 토큰(우선순위 url→path→command→id→date→money→number)
                                       금지 규칙(펜스·인용 제외, core 2개+, 중복 병합)
  ⑤ evidence_of (줄마다)               QUOTED > NGRAM(char|syll|word) > TERM > EXEMPT/NONE
  ⑥ 규칙 24개 (고정 순서)              C024 → 구조 → 금지 → 소실 → 환각 → 근거/GOAL/NEXT
                                       → 모순 → 형태 → 병합 → 루프
  ⑦ ledger.loop_context / verify_tail  consecutive·prev·recorded·chain_ok (읽기 전용)
  ⑧ apply_overrides                    BLOCK→WARN만, C023/C024/C022(consecutive) 금지
  ⑨ Report + verdict/exit              PASS(0)/WARN(10)/BLOCKED(20)
  ⑩ ledger.record_run                  한 트랜잭션: policy→session→run→slots→terms
                                       →findings→overrides→audit
  ⑪ 출력                                text/md/json, --out은 원자적 쓰기
```

- ①~⑨는 읽기 전용. ⑩ 하나만 쓴다. 어느 단계에서 예외가 나도 ⑩은 실행되지 않는다.
- ⑩이 `unchanged`를 돌려주면 ⑨의 Report를 버리고 `ledger.replay_report(run_id)`로 **그때의 판정**을 복원한다.
- `--dry-run`은 ⑦을 수행하고 ⑩을 생략한다(원장을 만들지 않는다). `--no-record`는 ⑦도 생략한다.

## 2. 모듈 의존

```
cli ──► selftest ──► doctor ──► (ledger, rules, extractor)
 │         │            │
 │         └──► verifier ──► rules ──► models
 │                  │          │
 │                  └──► extractor ──► models
 ├──► ledger ──► models
 └──► models
```

- `models.py`: 내부 import 0. 상수·Enum·dataclass·예외·종료 코드·직렬화.
- `rules.py`: 카탈로그 C001~C024, 정책 로드/검증/병합/해시, YAML 부분집합, 어휘·불용어.
- `extractor.py`: 정규화·슬롯 파서·토큰·금지 규칙·n-gram·파일 읽기·경로 봉인·미리보기 새니타이즈.
- `verifier.py`: 판정 8단 + Report 조립. **`ledger`를 import하지 않는다**(루프 수치는 `LoopContext`).
- `ledger.py`: DDL·체인·기록·조회·내보내기. `verifier`를 import하지 않는다(레코드는 호출자가 평평하게 만든다).
- `cli.py`: argparse·디스패치·렌더·원자적 쓰기. `print`/`sys.argv`/`sys.stdout`은 여기뿐.

## 3. 상태

```
compaction_sessions 1 ──< compaction_runs >── 1 compaction_policies
        │                      │
        │ (parent_session_id)  ├──< compaction_slots   PK (run_id, slot, line_no)
        └──(self)              ├──< compaction_terms   PK (run_id, origin, kind, value)
                               ├──< compaction_findings >──< compaction_overrides
                               └──< audit_events(run_id)    PK seq, 체인 cg-chain/1
```

- 6표(정책·run·slot·term·finding·override) + `meta` + `audit_events` + `sessions` = 9표, 3뷰, 19트리거.
- append-only: UPDATE/DELETE 트리거. `sessions`만 `ended_at` UPDATE 허용. `meta`는 DELETE 금지 + `chain_len`·`tool_version`·`updated_at`만 UPDATE.
- `(session_id, seq)` 불변이 루프 카운트의 유일한 근거다(D11). 같은 seq에 다른 입력은 run을 만들지 않고 `C024(seq_conflict)`.

## 4. 세션·연속 압축

```
s-A(parent NULL)            s-B(parent s-A)        s-C(parent NULL)
 seq1 seq2 seq3              seq1                   seq1
 cons 1   2   3             cons 4                 cons 1
```

`consecutive = (직전 런 또는 부모의 마지막 런).consecutive + 1`. 저장 후 바꾸지 않는다(append-only).

## 5. 해시 체인 `cg-chain/1`

```
preimage = "\n".join(f"{len(v.encode()):d}}:{v}" for v in
                     [chain_version, seq, at, kind, run_id|"-", subject, detail_sha256, prev_hash])
entry_hash = sha256(preimage)
```

- 길이 접두가 필드 이동·개행 위조를 계산 불가능하게 만든다.
- `detail_sha256`은 `canonical_json(detail)`의 해시이고, 검증은 저장된 `detail_json`을 **다시 정규화**해 만든다.
- 검증 순서: ① 비어 있음+chain_len>0 ② chain_len≠MAX(seq) ③ seq 연속 ④ chain_version ⑤ entry_hash ⑥ prev 연결 ⑦ expect-head.
- `partial`(limit 때문에 못 봄)은 통과가 아니라 **exit 10**이다.

## 6. 저장 범위

| 데이터 | 저장 |
|---|---|
| 원문 텍스트 | **없음**(sha256·문자수·토큰 값만) |
| 요약 줄 텍스트 | `store_text_slots`(기본 CONSTRAINTS·DECISIONS·OPEN)만. `--store-text-all`/`--no-store-text` |
| 토큰 값 | 종류별 5,000까지(raw 1,024자 절단) |
| 미리보기 | 저장하지 않음(렌더 시 새니타이즈) |
| `args_json` | 비밀 없음(`--protect-*`는 해시만) |
