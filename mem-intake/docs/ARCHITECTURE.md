# mem-intake 구조

## 파이프라인 (`intake`)

```
 0. CLI 검증 ── 배타·범위·필수 → MI-U00x (exit 2)
 1. 정책 로드·검증·해시 ────────→ MI-P00x (exit 2)
 2. root 확정 + 봉인 ───────────→ MI-S001/S002 (exit 2)
 3. 입력 읽기·상한 ─────────────→ MI-V001/V002 (exit 2)
 4. 원장 식별(ro) → 기록 시 rw ──→ MI-L001..L004
 5. 체인 테일 검증 ─────────────→ I901 (exit 21)
 6. 파싱·스키마 검증(mi-candidate/1) → MI-V003..V009 (exit 2)
 7. 후보별 정규화 ── subject_key·claim_norm·claim_sha256·simhash
 8. batch_id 확정 + 기존 배치 조회 → 있으면 replay_batch
 9. 후보별 게이트(고정 순서) ─── X4xx → Q1 → Q2 → Q3 → T6xx → C5xx
10. 배치 집계 ── counts, exit = max(severity), strict_escalated
11. 쓰기(트랜잭션 1개; --dry-run이면 생략) — **트랜잭션 안에서** 체인 테일·`--expect-head` 재검증
12. COMMIT → wal_checkpoint(TRY) → close → 출력(원자적)
```

`gate.py`는 원장을 모른다. 중복 판정 문맥은 `Neighborhood`로, 원문은 `reader` 콜백으로
주입된다. `ledger.py`는 `models`만 import한다. 같은 배치 안의 수용은 **overlay**로
가시화한다(쓰기는 마지막 한 트랜잭션).

## 상태기계

```
   intake
     │
     ▼
 ┌──────────┐  같은 슬롯 다른 claim   ┌──────────────┐
 │ ACCEPTED │ ──────────────────────► │ SUPERSEDED   │  (은퇴 edge)
 └──────────┘  (또는 --supersedes)    └──────────────┘
     │                                      ▲
     │ expires_at ≤ now                     │ gc --retire-expired
     ▼                                      │
 ┌──────────┐                              │
 │ EXPIRED  │ ─────────────────────────────┘
 └──────────┘   (edge가 없어도 live=false)
```

`live := NOT EXISTS(은퇴 edge) AND (expires_at IS NULL OR expires_at > now)`.
은퇴는 열이 아니라 `mem_supersedes`의 edge다(append-only).

## ER

```
mem_policies (policy_id) ──┬── mem_batches (policy_id)
                           ├── mem_accepted (policy_id)
                           └── mem_rejected (policy_id)

mem_sources (source_id, sha256) ──┬── mem_candidates (source_id, source_sha256)
                                  └── mem_accepted (source_id, source_sha256)

mem_batches (batch_id) ── mem_candidates (batch_id, seq)
mem_candidates (candidate_id) ──┬── mem_accepted (candidate_id, UNIQUE, NULL=승격)
                                └── mem_rejected (candidate_id, UNIQUE, NOT NULL)
mem_accepted (id) ── mem_supersedes.old_id (PK: 1행 1회 은퇴) / new_id
mem_accepted (rowid) ── mem_fts (external content)
audit_events.seq ── chain: prev_hash → entry_hash
```

표 9 + FTS5 1 · 뷰 4(`v_current`·`v_superseded`·`v_slot_unretired`·`v_source_usage`) ·
트리거 20(append-only 16 + meta 3 + FTS 1).

## 불변식

| id | 불변식 | 강제 |
|---|---|---|
| I1 | `expires_at`과 `ttl_days`는 같이 있거나 같이 없다 | CHECK |
| I2 | `expires_at >= verified_at` | CHECK |
| I3 | 후보 하나에 결과 하나 | UNIQUE + D09② |
| I4 | 살아 있는 사실은 슬롯당 1개 | 코드 + D09① |
| I5 | 한 행은 한 번만 은퇴(`old_id` PK) | PK |
| I6 | `retire`는 `new_id IS NULL`, 나머지는 있음 | CHECK |
| I7 | edge의 양 끝이 존재 | FK + D09③ |
| I8 | `REJECT` → `severity='BLOCK'` | CHECK |
| I9 | 8표 append-only | 트리거 16 |
| I10 | `chain_len == MAX(seq)` | 코드 + I901 |
| I11 | FTS count == accepted count | 트리거 + D16 |
| I12 | `origin<>'intake'` → `candidate_id` NULL 가능 | CHECK |
| I13 | `simhash`는 16 hex | CHECK |
| I14 | `source_sha256` 있는 사실은 `mem_sources` 행이 있다 | 복합 FK |
| I15 | 같은 후보 내용이 다른 배치에 두 번 들어갈 수 있다 | 배치 스코프 `candidate_id` |
| I16 | 모든 시각 열은 UTC `…Z` 형식 | CHECK GLOB |

## 해시 체인 `mi-chain/1`

길이 접두(`name=len:value\n`)로 필드를 잇고 `sha256`을 취한다. 제네시스는 `0`×64.
`verify-chain`이 3단(재계산·링크·`chain_len`)을 검사하고, `intake`는 기록 전에
테일 `chain_verify_tail`개를 검증한다(원장 교체·꼬리 삭제 우회 차단). 그 검증은
**기록 트랜잭션 안에서** 다시 일어난다 — 검사와 커밋 사이에 원장이 바뀔 틈을 없앤다.
**빈 체인은 `chain_len`과 무관하게 손상**이다(`init`이 언제나 init 이벤트를 쓰므로).

## 모듈 경계

```
cli ──► selftest ──► doctor ──► (ledger, gate, drift)
 │         │            │
 │         └──► gate ──► simhash ──► models
 ├──► drift ──► models
 ├──► ledger ──► models
 └──► models
```

파일을 쓰는 곳은 `ledger.py`(DB)와 `cli.py`(`--out`·fix list·export)뿐이다.
`cli.py`가 감사 이벤트를 남기는 명령(`verify-chain`·`export-bridge`·`drift`·`doctor`)은
`ledger.append_audit`을 쓰기 트랜잭션 안에서 부른다. `drift`는 사실을 건드리지 않고
**관측된 새 원문 버전**만 `mem_sources`에 남긴다.
