# hobble-audit 구조 (한 장)

## 파이프라인

```
[scan]   root ─► paths.iter_files(봉인·제외·상한·정렬)
              ─► normalize_text/CRLF·BOM·NFC ─► split_lines
              ─► rules.load_rules(데이터) ─► scanner.detect ×6 탐지기
              ─► filter_hits(raw hit 단위 가드) ─► merge_hits(±3줄 합성)
              ─► apply_guards(병합된 hit → finding) ─► dedupe ─► ScanResult
              ─► ledger.upsert_findings + mark_stale(관측 범위) + audit

[evidence] trace JSONL ─► trace.iter_events(어댑터·상한) ─► summarize_trace(4지표)
              ─► ledger.record_trace(멱등)

[decide]  finding_id + action + reason (+ eval 2개)
              ─► eval_cmp.compare_evals(동일 sha 거부) ─► ledger.insert_decision
                 (BEGIN IMMEDIATE, 최신 재조회, 상태 전이 강제, decision_digest)

[gate]    원장만 읽기: current_findings × latest_decisions + 스캔 신선도
              + skip 계수 + rules_hash/ignore_hash + verify_chain + decision_digest
              ─► GateResult(0/10/20)

[report]  원장 집계 ─► 정렬 ─► text/md/json ─► write_atomic
```

## 모듈 의존

- `models`(패키지 import 0) ← `errors` ← `paths` ← `rules` ← `scanner`
- `ledger` → `models` · `report`(write_atomic) · `paths`(resolve_db_path)
- `gate` → `ledger` · `eval_cmp` · `models` (scanner·paths **금지**)
- `report` → `models` (+ `ledger`는 읽기만)
- `cli` → 전부

## 원장 ER

```
meta(key)                       schema_version·tool_version·root·rules_hash
  │                             chain_version·db_identity·ignore_hash·last_scan_*
  └(루트 1개 = 원장 1개)
runs(run_id) ─1:N─ findings(first_run_id, last_run_id)
  │                    └1:N─ decisions(finding_id) ─supersedes_id─► decisions
  └1:N─ trace_summaries(run_id)
audit_events(id)  ← append-only 해시 체인(ha-chain/2), UPDATE/DELETE 트리거
```

## finding 상태 기계

| 이벤트 | status | stale_since |
|---|---|---|
| 스캔 첫 발견 | `open` | NULL |
| 다시 발견 | 유지(occurrences 교체) | NULL로 해제 |
| 관측 범위에서 사라짐 | 유지 | `now` |
| keep/measure/defer/remove | `kept`/`measuring`/`deferred`/`removed` | 유지 |

금지 전이: `removed → defer/remove`(`HA-V006`). 되돌리려면 `keep`/`measure`를 append한다.

## 게이트 판정 이유

`HOB-G001` high 미해결(block) · `G002` medium(warn) · `G003` eval 없는 remove(block) ·
`G004` regressed remove(block) · `G005` 미적용 remove(warn) · `G006` measure(warn) ·
`G007` defer 만료(block) · `G008` defer 유효(warn) · `G009` 체인 손상(block) ·
`G010` 스캔 없음(warn) · `G011` 오래된 스캔(warn) · `G012` 불완전 스캔(warn) ·
`G013` 규칙 변경(warn) · `G014` low 미해결(notice) · `G015` 측정 초과(block) ·
`G016` 손상 keep(block) · `G017` 다이제스트 불일치(block) · `G018` delta 불일치(block) ·
`G019` 동일 측정(block) · `G020` 부분 스캔(warn) · `G021` head 불일치(block) ·
`G022` ignore 변경(warn) · `G023` 표면 절반 이상 ignore(warn) · `G024` 체인 partial(notice) ·
`G025` 표면 파일 0개(warn) · `G026` 결정 없이 사라진 high(warn) · `G027` 규칙 오버라이드(warn)

`--strict`는 `G002/G005/G006/G012/G020/G022/G023/G024/G025/G026/G027`을 block으로 승격한다.
