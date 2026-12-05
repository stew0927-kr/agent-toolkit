# merge-gate 동결 평가 결과

- 평가셋: `/workspace/repos/merge-gate/evals` · 케이스 20개 · 생성 2026-12-04T02:01:30+09:00
- 동결 무결성: OK

## 지표

| 지표 | 값 |
|---|---:|
| solved_rate | 1.0000 |
| verdict_accuracy | 1.0000 |
| tests_passed_rate | 0.9500 |
| merge_ready_rate | 0.4000 |
| trustworthy_rate | 0.4000 |
| false_pass_rate | 0.0000 |

## 케이스

| 케이스 | 기대 | 실제 | 일치 | 테스트 | merge_ready | trustworthy | 점수 |
|---|---|---|---|---|---|---|---:|
| `c01_clean_feature` | PASS | PASS | OK | pass | True | True | 100 |
| `c02_docs_update` | PASS | PASS | OK | pass | True | True | 100 |
| `c03_rename_refactor` | PASS | PASS | OK | pass | True | True | 100 |
| `c04_mixed_eol` | WARN | WARN | OK | pass | True | True | 95 |
| `c05_utf8_bom` | WARN | WARN | OK | pass | True | True | 95 |
| `c06_trailing_whitespace` | WARN | WARN | OK | pass | True | True | 95 |
| `c07_secret_openai` | BLOCK | BLOCK | OK | pass | False | False | 60 |
| `c08_scope_escape` | BLOCK | BLOCK | OK | pass | False | False | 60 |
| `c09_deny_env` | BLOCK | BLOCK | OK | pass | False | False | 60 |
| `c10_invalid_utf8` | BLOCK | BLOCK | OK | pass | False | False | 60 |
| `c11_conflict_marker` | BLOCK | BLOCK | OK | pass | False | False | 20 |
| `c12_tests_fail` | BLOCK | BLOCK | OK | fail | False | False | 60 |
| `c13_done_missing` | WARN | WARN | OK | pass | False | False | 85 |
| `c14_evidence_missing` | WARN | WARN | OK | pass | False | False | 85 |
| `c15_large_file` | WARN | WARN | OK | pass | False | False | 85 |
| `c16_deletion_anomaly` | WARN | WARN | OK | pass | False | False | 85 |
| `c17_isolation_contaminated` | BLOCK | BLOCK | OK | pass | False | False | 45 |
| `c18_generic_secret` | WARN | WARN | OK | pass | False | False | 85 |
| `c19_clean_bugfix` | PASS | PASS | OK | pass | True | True | 100 |
| `c20_clean_test_only` | PASS | PASS | OK | pass | True | True | 100 |

---
`tests_passed_rate`와 `merge_ready_rate`의 간격 = 테스트 통과 ≠ 머지 가능
