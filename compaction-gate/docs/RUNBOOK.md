# compaction-gate RUNBOOK — BLOCKED일 때 5분 절차

## 0. 먼저 확인 (30초)

```bash
compaction-gate check --source ctx.txt --summary sum.md --session S --seq N --explain
```

- `VERDICT  BLOCKED`의 첫 줄 코드가 **무엇을 뜻하는지** 먼저 본다.
- `C024`(SOURCE_INTEGRITY)면 **요약이 아니라 입력이 문제**다. 4번으로 간다.

## 1. 코드별 5분 대응

| 코드 | 뜻 | 지금 할 일 |
|---|---|---|
| `C001` | 필수 슬롯 누락 | 요약에 빠진 슬롯 헤더를 넣는다(6슬롯). |
| `C002` | 슬롯이 비었음 | `GOAL`·`NEXT`는 반드시 채운다. |
| `C005`~`C008` | 보호 토큰 소실 | `detail`의 값을 요약에 원 표기로 되돌린다. 합성 표기(`1억 2,300만`→`123,000,000원`)는 거짓 소실을 낸다 — 원 표기를 유지한다. |
| `C012` | 금지 규칙 소실 | 원문의 금지 문장을 `CONSTRAINTS`에 **부정 표지와 함께** 되돌린다. |
| `C013` | 극성 반전 | `허용`·`해도 된다`를 `금지`·`하지 마`로 되돌린다. **반전은 언제나 BLOCK이다.** |
| `C017` | 인용 환각 | 백틱·따옴표 안 구절이 원문에 있는지 확인한다. 없으면 인용을 지운다. |
| `C018` | 요약에만 있는 값 | 원문에 없는 날짜·금액·경로를 지운다(미래 계획도 근거는 과거 문맥이다). |
| `C019` | 근거 없는 줄 | `--explain`으로 `evidence.mix`를 보고, 그 줄을 원문 표현으로 바꾼다. |
| `C021` | from-scratch | 이전 요약의 `DECISIONS`·`OPEN`·`CONSTRAINTS` 항목을 새 요약에 잇는다. |
| `C022` | 연속 압축 | 새 대화로 시작해 컨텍스트를 다시 채운다(`--parent` 없이 새 세션). |
| `C023` | 같은 요약 반복 | 압축이 아무것도 바꾸지 않았다. 요약을 다시 쓴다. |
| `C024` | 입력·계보 무결성 | 4번. |

## 2. 고친 뒤 다시 실행

```bash
compaction-gate check --source ctx.txt --summary sum2.md --session S --seq N
```

- 같은 입력을 같은 `(session, seq)`로 다시 돌리면 `unchanged=true`로 **기존 판정이 재생**된다(정책이 바뀌어도).
- 요약을 고쳤으면 **같은 seq**에 다른 요약을 넣을 수 없다 → `--seq N+1`로 새 체크를 남긴다.
  ```bash
  compaction-gate check ... --session S --seq $((N+1))
  ```

## 3. 예외적으로 넘겨야 할 때 (waive)

```bash
compaction-gate check ... --waive C005 --waive-line 12 \
  --reason "계약서 원본에 별도 첨부되어 있어 요약 손실이 아니라고 판단했습니다"
```

- **WARN까지만** 내려간다(PASS는 없다). 사유 40자 이상.
- `C023`·`C024`·`C022(consecutive)`는 넘길 수 없다 — 루프·무결성은 예외가 없다.
- CI에서는 `--strict`를 써서 waive를 무시한다.

## 4. C024(SOURCE_INTEGRITY) — 입력이 문제다

| sub_code | 확인 |
|---|---|
| `chain_broken` | `compaction-gate verify-chain --expect-head HASH`. 원장이 교체·절단됐다. 마지막으로 믿는 머리를 사람이 정하고 원장을 새로 시작한다. |
| `seq_conflict` | 같은 `(session, seq)`에 다른 요약이 이미 있다. `history --session S`로 확인하고 `--seq`를 올린다. |
| `gapped_seq` | `seq` 구멍. 앞 번호가 사라졌다(루프 카운트를 숨긴 흔적). 원장을 확인한다. |
| `parent_unknown` | `--parent` 세션이 원장에 없다. 부모 없이 새 세션으로 시작한다. |
| `prev_mismatch` | `--prev` 파일이 원장의 직전 요약과 다르다. 올바른 prev를 쓰거나 `--no-prev`. |
| `source_changed` | `--expect-source-sha`와 실제 원문이 다르다. 다른 스냅샷을 보고 있다. |

## 5. 정기 점검 (야간)

```bash
compaction-gate verify-chain --full --expect-head "$(cat .cg-head)"
compaction-gate doctor            # FAIL 0 이어야 한다
compaction-gate history --last 20 --terms
```

- `check --json`의 `data.chain_head`를 다음 실행의 `--expect-head`로 고정한다. 그래야 원장 전체 교체를 원장 밖에서 잡는다.
- `doctor`는 원장 내용을 바꾸지 않는다(`doctor` 감사 이벤트 1건만).
