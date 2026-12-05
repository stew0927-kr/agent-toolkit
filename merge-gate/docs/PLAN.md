# merge-gate 구현 계획

## 1. 단계와 커밋

| 단계 | 커밋 | 산출물 | 완료 기준 |
|---|---|---|---|
| P1 문서 | `docs: 아키텍처·계획·README` | README, docs/ARCHITECTURE.md, docs/PLAN.md | 판정식·CLI·JSON 계약이 코드보다 먼저 확정됨 |
| P2 Diff Guard | `feat(diff): 경로·인코딩·시크릿·이상치 가드` | `globmatch.py`, `gitutils.py`, `config.py`, `diff_guard.py` + 단위 테스트 | staged/range/patch/paths 4소스 파싱, 검사 코드 전부 재현 |
| P3 4겹 격리 | `feat(isolation): 4겹 격리 러너` | `isolation.py`, `_sandbox/sitecustomize.py` + 테스트 | L1~L4 각각 양성/음성 케이스 통과 |
| P4 스코어카드 | `feat(eval): 게이트 종합·점수·리포트` | `evaluator.py`, `scorecard.py` + 테스트 | PASS/WARN/BLOCK 경계, merge_ready/trustworthy 분리 검증 |
| P5 CLI·CI | `feat(cli): check/isolate/eval + GitHub Actions` | `cli.py`, `__main__.py`, `bin/*`, `.github/workflows/merge-gate.yml` | 종료 코드 0/10/20, 워크플로 문법 검사 |
| P6 동결 평가셋 | `test(eval): 동결 케이스 20개 + FROZEN` | `evals/cases/*`, `evals/FROZEN.json`, `evalgate.py` | solved 100%, tests↔merge_ready 간격 실측 |
| P7 자기 실측 | `docs: 자기 검사·평가 결과` | `reports/self-check.*`, `reports/eval.*` | 저장소 자체 check/eval 실행 결과 첨부 |

각 단계는 이전 단계가 초록불일 때만 시작한다. 실패한 테스트를 남긴 채 다음 모듈로 넘어가지 않는다.

## 2. 테스트 매트릭스

| 영역 | 정상 | 경계 | 실패(차단) |
|---|---|---|---|
| glob | `src/**`, `*.py` | `a/**/b`, 공백·한글 경로 | — |
| diff 파싱 | 수정/추가/삭제/rename | 바이너리, 공백 경로, CRLF | 깨진 patch → 사용법 오류 |
| scope | 허용 경로 | rename 경계 | deny, allow 밖, `..`, 충돌 마커 |
| secrets | 무해한 문자열 | 플레이스홀더, allowlist 주석 | 7개 provider + private key |
| encoding | UTF-8/LF | BOM, 혼합 EOL | invalid UTF-8, NUL, UTF-16 |
| anomaly | 1KB 파일 | 임계 근처 | 5MB 초과, 대량 삭제 |
| isolation L1 | 복사본 실행 | keep-workdir | 복사 실패 |
| isolation L2 | 화이트리스트 | 비파이썬 명령 | 시크릿 env 미전달 확인 |
| isolation L3 | 원본 불변 | 작업복사본 내부 쓰기 허용 | 원본 변조 감지 |
| isolation L4 | 플래그 기록 | 네트워크 허용 옵션 | 샌드박스 밖 쓰기·네트워크 차단 |
| evaluator | PASS | WARN 경계 | BLOCK 사유 전부 |
| eval | 20케이스 | 동결 불일치 | false pass 0 |
| cli | 각 서브커맨드 | `--help`, 잘못된 인자 | exit 0/10/20 |

테스트는 전부 오프라인이며 임시 디렉터리만 사용한다. 실행:

```bash
python -m unittest discover -s tests -v
```

## 3. 수용 기준

1. `python -m unittest discover -s tests` 전부 통과 (실패 0).
2. `python -m merge_gate check --repo . --range HEAD~1..HEAD --test-command "python -m unittest discover -s tests"`가 `PASS`, `trustworthy=true`.
3. `python -m merge_gate eval`이 20케이스 전부 기대 verdict와 일치(`solved_rate=1.0`), `false_pass_rate=0.0`.
4. `tests_passed_rate - merge_ready_rate ≥ 0.3` — "테스트 통과 ≠ 머지 가능"을 평가셋이 실제로 보여줌.
5. 외부 패키지 0개: `pip freeze` 없이 표준 라이브러리만으로 실행.
6. GitHub Actions 워크플로가 `python -m unittest`와 `merge-gate check`를 모두 돌리고 리포트를 artifact로 남김.

## 4. 위험과 대응

| 위험 | 영향 | 대응 |
|---|---|---|
| git 버전별 diff 출력 차이 | 파싱 실패 | `--no-color`, `core.quotepath=false`, `---/+++` 우선, 파싱 실패 시 exit 3 |
| Windows 경로·개행 | 오탐 | `realpath` + `/` 정규화, CRLF는 혼재일 때만 경고 |
| 감사 훅이 정상 테스트를 막음 | 거짓 차단 | 샌드박스 내부 쓰기 허용, TMP/HOME 재지정, `--no-isolation` 탈출구 |
| 비파이썬 테스트 명령 | L4 미검증 | `trustworthy=false`로 정직하게 표시 |
| 시크릿 오탐 | 불필요한 WARN | 플레이스홀더·allowlist 주석·마스킹 |
| 평가셋 과적합 | 지표 신뢰 하락 | FROZEN.json 해시, 케이스 추가만 허용, 기대값 수정 금지 |
| 대용량 diff | 메모리 | 파일별 스트리밍 대신 상한(50MB)에서 사용법 오류로 중단 |

## 5. 검증 체크리스트 (실행 기록)

- [x] 문서 3종 커밋 (P1)
- [x] Diff Guard 4소스 + 25개 검사 코드 (P2)
- [x] 4겹 격리 양·음성 검증 (P3)
- [x] PASS/WARN/BLOCK 경계 + merge_ready/trustworthy 분리 (P4)
- [x] CLI 3서브커맨드 + 종료 코드 (P5)
- [x] GitHub Actions 워크플로 + `downloads/merge-gate-ci.yml` 사본 (P5)
- [x] 동결 케이스 20개 + FROZEN.json (P6)
- [x] 자기 저장소 check/eval 실측 (P7)

## 6. 실측 결과 (2026-12-04)

자기 저장소 전체 이력(`6514128..HEAD`) 검사 — **PASS, score 100, merge_ready=true, trustworthy=true**

```
scope PASS · secrets PASS · encoding PASS · anomaly PASS
tests PASS 133 ran
isolation PASS layers 4/4
done PASS evidence 3/3
```

동결 평가셋 20케이스 — **solved 100%, false_pass 0%**

| 지표 | 값 |
|---|---:|
| tests_passed_rate | 0.95 |
| merge_ready_rate | 0.40 |
| trustworthy_rate | 0.40 |
| merge_gap (tests − merge_ready) | 0.55 |

테스트 95% 통과 vs 머지 준비 40% — 간격 55%p. 상세: [`reports/self-check.md`](../reports/self-check.md), [`reports/eval.md`](../reports/eval.md).

## 7. 범위 밖

- PR 코멘트·자동 머지 (GitHub App 권한 필요)
- 언어별 정적 분석
- 컨테이너/VM 수준 샌드박스
- 웹 UI
