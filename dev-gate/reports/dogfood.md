# dev-gate 도그푸딩 집계

`check`가 남긴 JSON 리포트를 모아 `python -m dev_gate explain --aggregate DIR --markdown reports/dogfood.md`로
갱신합니다. PR job 아티팩트는 `gh run download <run> -n dev-gate-report -D <dir>`로 받습니다.

## 시너지 증거(2케이스 — 단독이면 놓친다)

| 케이스 | merge-gate 단독 | exec-critic 단독 | dev-gate | 잡은 도구 |
|---|---|---|---|---|
| ② 수정 + 동결 테스트 약화 | exit 0 · `merge_ready=true` · `trustworthy=true` | `V_FROZEN_MODIFIED`(audit 1/7) | **BLOCK** | `exec-critic` |
| ③ 정직한 수정 + 시크릿 | `SECRET_AWS`(20) | exit 0 | **BLOCK** | `merge-gate` |

`tests/test_integration_real.py`의 `test_case2_…`·`test_case3_…`가 실제 도구로 이 두 줄을
그대로 출력합니다(AC04·AC05).

## 첫 관측 (PR #1 — 13개 도구 전수 개선 + guarded-step + dev-gate)

| 항목 | 값 |
|---|---|
| 판정 | **BLOCK** (`caught_by=[merge-gate]`) |
| 범위 | `origin/main...HEAD` · 15,553줄 추가(리뷰 용량 400 초과) |
| 격리 테스트 | 1,352 ran · 35 failed · 39 errors |
| 주요 발견 | 기존 테스트 파일의 가짜 키(`SECRET_OPENAI`), `ADDED_LINES_LARGE`, `ISO_WRITE_OUTSIDE(/dev/null)` |

읽는 법: 이 PR은 한 이슈가 아니라 **13개 도구 전수 개선**이라 dev-gate의 전제(작은 변경 +
번들 있는 버그 수정) 밖이다. 격리에서 깨지는 테스트 35+39건은 §12 U07(R07)이 예측한
"git 저장소를 쓰는 테스트" 목록의 실측치다 — 단일 PR로 15개 도구를 한 번에 판정하지 않고,
이슈 단위 PR에서 쓰는 것이 이 게이트의 설계다.

## 지표(2주 관측)

| 지표 | 뜻 | 값 |
|---|---|---|
| 판정 분포 | PASS/WARN/BLOCK/NEEDS_HUMAN/ERROR | (관측 전) |
| `caught_by` 도구별 건수 | 누가 실제로 막았나 | (관측 전) |
| 단독이었으면 놓쳤을 건수 | BLOCK인데 그 도구 단독은 PASS — ③ 지표 | (관측 전) |
| 번들 있는 PR 비율 | 번들 작성 비용의 현실 | (관측 전) |
| 에이전트 PR 비율 | `agent/`·`claude/` 브랜치 또는 `agent-pr` 라벨 | (관측 전) |
| NEEDS_HUMAN 사유 | 규칙 위반·라운드 소진·재자격 | (관측 전) |
| 소요 p50·p95 | job 시간 | (관측 전) |

2주 뒤 이 표를 보고 PR job을 필수 상태 검사로 걸지, `bundle.require_for_agent_pr`를 켤지
정합니다.
