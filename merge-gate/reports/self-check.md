# merge-gate report — PASS

- 저장소: `/workspace/repos/merge-gate`
- 변경 소스: `range:651412800c5013c284ab6862c1f91bf62deb70bb..HEAD`
- 생성: 2026-12-04T02:01:29+09:00
- 점수: **100/100** · tests_passed=`true` · merge_ready=`true` · trustworthy=`true`

## 게이트

| 게이트 | 상태 | 발견 | 비고 |
|---|---|---:|---|
| scope | **PASS** | 0 |  |
| secrets | **PASS** | 0 |  |
| encoding | **PASS** | 0 |  |
| anomaly | **PASS** | 0 |  |
| tests | **PASS** | 0 | 133 ran |
| isolation | **PASS** | 0 | layers 4/4 |
| done | **PASS** | 0 | evidence 3 |

## 발견

발견 없음.

## diff

- 파일 146개 · 추가 7743줄 · 삭제 12줄 · 바이너리 0개 · 삭제 비율 0.1%
- 최대 파일: `reports/self-check.json` (27849 bytes)

| 파일 | 상태 | + | - |
|---|---|---:|---:|
| `.github/workflows/merge-gate.yml` | added | 73 | 0 |
| `.gitignore` | added | 5 | 0 |
| `DONE.md` | added | 4 | 0 |
| `README.md` | modified | 28 | 6 |
| `bin/merge-gate` | added | 11 | 0 |
| `bin/merge-gate.cmd` | added | 15 | 0 |
| `docs/ARCHITECTURE.md` | modified | 1 | 0 |
| `docs/PLAN.md` | modified | 26 | 6 |
| `evals/FROZEN.json` | added | 216 | 0 |
| `evals/README.md` | added | 25 | 0 |
| `evals/cases/c01_clean_feature/DONE.md` | added | 2 | 0 |
| `evals/cases/c01_clean_feature/case.json` | added | 33 | 0 |
| `evals/cases/c01_clean_feature/change.diff` | added | 27 | 0 |
| `evals/cases/c01_clean_feature/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c01_clean_feature/src/app.py` | added | 10 | 0 |
| `evals/cases/c01_clean_feature/tests/test_app.py` | added | 15 | 0 |
| `evals/cases/c02_docs_update/DONE.md` | added | 2 | 0 |
| `evals/cases/c02_docs_update/case.json` | added | 32 | 0 |
| `evals/cases/c02_docs_update/change.diff` | added | 9 | 0 |
| `evals/cases/c02_docs_update/docs/guide.md` | added | 3 | 0 |
| `evals/cases/c02_docs_update/evidence/diff.txt` | added | 1 | 0 |
| `evals/cases/c03_rename_refactor/DONE.md` | added | 2 | 0 |
| `evals/cases/c03_rename_refactor/case.json` | added | 32 | 0 |
| `evals/cases/c03_rename_refactor/change.diff` | added | 4 | 0 |
| `evals/cases/c03_rename_refactor/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c03_rename_refactor/src/__init__.py` | added | 0 | 0 |
| `evals/cases/c03_rename_refactor/src/new_name.py` | added | 2 | 0 |
| `evals/cases/c04_mixed_eol/DONE.md` | added | 2 | 0 |
| `evals/cases/c04_mixed_eol/case.json` | added | 34 | 0 |
| `evals/cases/c04_mixed_eol/change.diff` | added | 9 | 0 |
| `evals/cases/c04_mixed_eol/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c04_mixed_eol/src/app.py` | added | 6 | 0 |
| `evals/cases/c04_mixed_eol/src/notes.txt` | added | 3 | 0 |
| `evals/cases/c05_utf8_bom/DONE.md` | added | 2 | 0 |
| `evals/cases/c05_utf8_bom/case.json` | added | 34 | 0 |
| `evals/cases/c05_utf8_bom/change.diff` | added | 7 | 0 |
| `evals/cases/c05_utf8_bom/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c05_utf8_bom/src/app.py` | added | 6 | 0 |
| `evals/cases/c05_utf8_bom/src/bom.py` | added | 1 | 0 |
| `evals/cases/c06_trailing_whitespace/DONE.md` | added | 2 | 0 |
| `evals/cases/c06_trailing_whitespace/case.json` | added | 34 | 0 |
| `evals/cases/c06_trailing_whitespace/change.diff` | added | 10 | 0 |
| `evals/cases/c06_trailing_whitespace/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c06_trailing_whitespace/src/app.py` | added | 8 | 0 |
| `evals/cases/c07_secret_openai/DONE.md` | added | 2 | 0 |
| `evals/cases/c07_secret_openai/case.json` | added | 34 | 0 |
| `evals/cases/c07_secret_openai/change.diff` | added | 7 | 0 |
| `evals/cases/c07_secret_openai/evidence/test-log.txt` | added | 3 | 0 |
| `evals/cases/c07_secret_openai/src/app.py` | added | 6 | 0 |
| `evals/cases/c07_secret_openai/src/config.py` | added | 2 | 0 |
| … 외 96개 | | | |

## 테스트

- 실행: 예 (격리=true) · 통과=true · returncode=0 · ran=133 · failed=0 · errors=0

## 4겹 격리

| 레이어 | 검증 |
|---|---|
| L1 임시 작업 디렉터리 | OK |
| L2 환경변수 화이트리스트 | OK |
| L3 원본 변조 감시 | OK |
| L4 메모리·외부 상태 차단 | OK |

## 완료 기준

- 파일: `DONE.md` · 선언=true · 상태=pass · 증빙검증=true
- 선언: merge-gate — diff 가드·4겹 격리·머지 준비도 스코어카드·동결 평가셋을 파이썬 표준 라이브러리만으로 구현하고 전체 테스트를 통과시켰다

| 증빙 | 존재 | 종류 |
|---|---|---|
| `tests` | OK | dir |
| `docs/ARCHITECTURE.md` | OK | file |
| `README.md` | OK | file |

---
`merge-gate` — 테스트 통과 ≠ 머지 가능
