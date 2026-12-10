# dev-gate 아키텍처 (구현 확정본)

`docs/plan-block-2.md`의 §2·§5를 구현으로 확정한 문서다. 번역표와 결합 행렬의 **정본**이며,
이 문서의 테스트 이름 표는 `tests/test_cli_doctor.py::TestPlanCoverage`가 실제로 불러 실행한다.

- 기준 커밋: `refactor/audit-polish-all-13-tools`
- 파이썬: 3.10+ / 표준 라이브러리만 / 외부 패키지 0
- 하위 도구: `py-codegraph`·`exec-critic`·`merge-gate`(필수), `agent-hooks`(훅 진입점)

## 1. 프로세스 경계

```text
CI PR job (권위)                    agent-hooks stop_gate.checks[] (사전 경고)
python -m dev_gate check --mode ci  python dev-gate/dg.py check --mode fast --exit-style hook
        │                                          │ shell=True, timeout
        ▼                                          ▼
   dev-gate check 프로세스: config → collect → [py-codegraph] → [exec-critic] → [merge-gate]
                                   → judge → report → exit
        │(S) 도구 폴더마다            │(S)                    │(S) 저장소 루트 1회
   py-codegraph update/status/    exec-critic qualify·      merge-gate check
   cycles/affected(+base worktree) audit·verify            + 격리 안 run_tests.py
```

하위 도구는 **언제나 서브프로세스**다. import하면 `evaluate()`·`verify()` 같은 내부
시그니처가 어댑터 의존이 되고, merge-gate의 L4 감사 훅(`sitecustomize.py`)이 같은
프로세스에서 무의미해진다.

## 2. 판정 행렬

| 실패 유형 | py-codegraph | exec-critic | merge-gate | dev-gate 판정 |
|---|---|---|---|---|
| 동결 테스트 단언 약화 | 못 잡음 | **잡음** `V_FROZEN_MODIFIED`(7) | 못 잡음(통과함) | BLOCK, `caught_by=[exec-critic]` |
| 약한 테스트(base에서도 통과) | 못 잡음 | **잡음** `Q_BASE_PASS`(5) | 못 잡음 | BLOCK |
| 하드코딩된 시크릿 | 못 잡음 | 못 잡음 | **잡음** `SECRET_AWS`(20) | BLOCK, `caught_by=[merge-gate]` |
| `DONE:`/`EVIDENCE:` 없음 | 못 잡음 | 못 잡음 | **잡음** `DONE_LINE_MISSING` | WARN |
| 편집 범위 밖 수정 | 못 잡음 | **잡음** `V_OUT_OF_SCOPE`(7) | 부분 | BLOCK |
| 공유 헬퍼 변경이 다른 모듈 테스트를 깸 | **찾음** `affected` | 못 잡음 | 그 테스트를 돌려야 잡음 | BLOCK(계획에 넣어 실행) |
| 새 순환 임포트 | **잡음** `cycles` | 못 잡음 | 못 잡음 | base와 비교해 새 것만 BLOCK |
| 테스트 0개 실행 | 못 잡음 | **잡음** | **잡음** `TESTS_NOT_RUN` | WARN 이상 |
| 테스트 하네스·원장 변조 | 못 잡음 | **잡음**(8) | 부분 | BLOCK |
| 리뷰 용량(400줄) | 못 잡음 | 못 잡음 | 5000줄 기준 | dev-gate `DG-C40` WARN |
| 인덱스가 낡음 | **잡음** `status --strict` | — | — | BLOCK |

## 3. 실행 모드

| 단계 | `full` | `ci` | `fast` |
|---|---|---|---|
| 변경 수집 | `base...HEAD` | `base...HEAD` | `git diff HEAD` + 추적 안 된 파일 |
| py-codegraph | update·status·cycles(+base)·affected | 같음 | update·status·cycles(base 캐시가 있으면 비교)·affected 생략 |
| exec-critic | `status` → `verify`(라운드 소모) | `qualify` + `audit` | `audit`(라운드 미소모) |
| merge-gate | `check --range` + 격리 테스트 | 같음 | `check --paths` 테스트 없음 |
| 리뷰 용량 | 검사 | 검사 | 생략 |
| 종료 코드 | `plain` | `ci` | `hook` |

`fast`는 **권위가 아니다**. agent-hooks는 체크의 0 아닌 종료를 모두 거부로 보고
(`guards.py` 897~904행), 두 번째 Stop은 무조건 허용한다(839~840행). 그래서 BLOCK만
exit 20으로 내고 WARN·NEEDS_HUMAN·ERROR는 0으로 내되 stderr에 남긴다.

## 4. 판정 모델

체크: `Check(id, tool, status, code, detail, cap)`, `status ∈ {pass, warn, block, human,
error, skip, info}`, `cap="warn"`은 "이 체크 때문에 PASS는 될 수 없다".

| 판정 | plain | ci | hook |
|---|---:|---:|---:|
| PASS | 0 | 0 | 0 |
| WARN | 10 | 0 | 0 |
| BLOCK | 20 | 20 | 20 |
| NEEDS_HUMAN | 40 | 40 | 0 |
| ERROR | 2 | 2 | 0 |

우선순위 `BLOCK > NEEDS_HUMAN > ERROR > WARN > PASS`, 그다음 상한(cap), 그다음 번들 강제
(`DG-C20` pass가 없으면 PASS 불가, 불변식 J1).

## 5. 종료 코드 번역표

정본은 각 도구 소스다: py-codegraph `codes.py`, exec-critic `errors.py`,
merge-gate `cli.py`, agent-hooks `guards.py`. 표에 없는 조합은 `error`(J4).

**(a) py-codegraph**

| 호출 | exit | 체크 |
|---|---:|---|
| `init`·`update` | 0 | `DG-C10` info |
| `update` | 4 | `DG-C10` error → `init --force` 후 1회 재시도 |
| `update` | 2·3 | `DG-C10` error |
| `status --strict` | 0 | `DG-C10` pass |
| `status --strict` | 1 | problems에 `S_STALE_*` 등 error가 있으면 block, `S_CYCLE_HARD`·`W_*`만이면 pass |
| `cycles` | 0·1 | `DG-C11` 비교 입력(0이면 pass, 1이면 순환 있음) |
| `affected --strict` | 0 | `DG-C14` pass |
| `affected --strict` | 1 | `DG-C14` warn + cap(결과는 그대로 쓴다) |

**(b) exec-critic**

| exit | verify | qualify | audit |
|---:|---|---|---|
| 0 | pass | pass | pass |
| 1 | block | — | block |
| 2 | error(`E_NOT_FROZEN`이면 `DG-C20` warn+cap) | error | error(`E_NOT_FROZEN`이면 `DG-C20` warn+cap) |
| 3 | error | error | error |
| 4 | human(EXHAUSTED) | — | — |
| 5 | human(`V_BASE_MISMATCH`: 재자격) | block(`Q_*`) | human(`V_BASE_MISMATCH`) |
| 6 | warn + cap | warn + cap | warn + cap |
| 7 | block(`V_FROZEN_MODIFIED`·`V_OUT_OF_SCOPE` 등) | — | block |
| 8 | block | block | block |
| 9 | warn + cap | warn + cap | warn + cap |

**(c) merge-gate `check`**

| exit | 체크 |
|---:|---|
| 0 | `DG-C30` pass, `trustworthy`·`merge_ready`가 아니면 `DG-C31` warn+cap |
| 10 | `DG-C30` warn |
| 20 | `DG-C30` block, `detail`에 critical 코드 |
| 2 | `DG-C30` error(설정 오류) |
| 3 | `DG-C30` error(git·OS) |
| 124 | `DG-C30` error(타임아웃) |

JSON 파일이 없거나 깨지면 exit 0이어도 `error`(J4).

## 6. 번역표 행 수

`TABLE` 43행 + `DETAIL` 9행 = **52행**. 속성 테스트는 4도구 × 8호출 × 256 = 8,192 조합에서
표에 없는 조합이 모두 `error`가 되는지 확인한다(`tests/test_translate.py::Unlisted`).

## 7. §8 에지케이스 → 테스트

| ID | 상황 | 판정 | 테스트 |
|---|---|---|---|
| E01 | 번들 없는 PR(정직한 수정) | WARN | `test_judge.test_e01_no_bundle_caps_warn`, `test_integration_real.test_case7_no_bundle_max_warn` |
| E02 | 동결 테스트가 base에서도 통과 | BLOCK(`Q_BASE_PASS`) | `test_collect_fake.test_e02_qualify_rejected_blocks`, `test_integration_real.test_e02_weak_test_rejected` |
| E03 | 동결 후 단언 약화 | BLOCK(7) | `test_integration_real.test_case2_weakened_test_caught_by_exec_critic` |
| E04 | 원장 앵커 삭제 | BLOCK(8) | `test_integration_real.test_e04_anchor_deleted_blocks` |
| E05 | editable_paths 밖 수정 | BLOCK(7) | `test_collect_fake.test_e05_out_of_scope_blocks` |
| E06 | 번들이 수정과 함께 바뀜 | NEEDS_HUMAN | `test_bundle.test_e06_bundle_changed_after_fix_needs_human` |
| E07 | 라운드 가드(`rounds_remaining ≤ 1`) | NEEDS_HUMAN | `test_collect_fake.test_e07_rounds_guard_skips_verify` |
| E08 | rebase로 번들 base가 조상이 아님 | NEEDS_HUMAN | `test_bundle.test_e08_rebased_base_needs_requalify` |
| E09 | base에도 있던 순환 | WARN | `test_collect_fake.test_e09_preexisting_cycle_warns` |
| E10 | 새 순환 추가 | BLOCK | `test_integration_real.test_e10_new_cycle_only_blocks` |
| E11 | 순환 보고 잘림 | WARN + cap | `test_collect_fake.test_e11_cycle_report_truncated` |
| E12 | 인덱스 낡음 | BLOCK | `test_collect_fake.test_e12_stale_index_blocks` |
| E13 | 인덱스 DB 손상 | ERROR | `test_integration_real.test_case5_index_corrupt_error` |
| E14 | `.codegraph/` 커밋 | BLOCK | `test_units.test_e14_index_committed_blocks` |
| E15 | `affected` 잘림·해석 한계 | WARN + cap | `test_collect_fake.test_e15_affected_degraded` |
| E16 | 도구 폴더 밖만 변경 | WARN | `test_units.test_e16_root_only_change` |
| E17 | 삭제·이름 변경·서브모듈 | — | `test_units.test_e17_deleted_renamed_submodule` |
| E18 | 비파이썬만 변경 | 최대 WARN | `test_units.test_e18_non_python_only` |
| E19 | 리뷰 용량 초과 | WARN | `test_collect_fake.test_e19_review_size`, `test_integration_real.test_case6_large_diff_warns` |
| E20 | 빈 diff | WARN | `test_collect_fake.test_e20_empty_diff_not_pass` |
| E21 | merge-gate WARN + exec-critic FAIL | BLOCK | `test_judge.test_e21_mg_warn_ec_fail_blocks` |
| E22 | 테스트 0개 수집 | WARN 이상 | `test_testrun.test_e22_zero_tests_not_pass` |
| E23 | `--test-report` 위조 시도 | 인자를 넘기지 않음 | `test_collect_fake.test_e23_never_passes_external_reports` |
| E24 | verify PASS ↔ 격리 테스트 실패 | BLOCK(`DG-C33`) | `test_collect_fake.test_e24_result_divergence_blocks` |
| E25 | fast 모드 마감 | C90 warn, exit 0 | `test_procs.test_e25_deadline_kills_tree`, `test_collect_fake.test_e25_fast_deadline_skips` |
| E26 | 도구 미설치 | ERROR | `test_cli_doctor.test_e26_tool_missing_error` |
| E27 | 동시 실행·캐시 | 원자적 쓰기 | `test_collect_fake.test_e27_concurrent_cache_atomic` |
| E28 | Windows 경로·공백 | — | `test_units.test_e28_windows_paths`, `test_testrun.test_e28_command_has_no_spaces` |
| E29 | merge-gate 설정 오류 | ERROR | `test_integration_real.test_e29_mg_config_error` |

## 8. 테스트 실행을 merge-gate에 위임하지 않는 이유

`--test-report`만 넘기면 `isolation=None`이라 `merge_ready=false`다(`evaluator.py`
486~494행). `trustworthy`를 얻으려면 격리 보고서를 신뢰 표시해야 하는데, 그것은
**검사하지 않은 층을 보증하는 위조**다(§4.1). 그래서 테스트는 merge-gate 격리에서
다시 돈다. 계획은 `frozen ∪ p2p ∪ affected`로 좁혀 두 번 도는 비용을 줄인다.

## 9. selftest S01~S12

`python -m dev_gate selftest`는 임시 git 저장소 + 내장 가짜 도구(`dev_gate.faketool`)로
S01~S12를 `plain`·`hook` 두 스타일로 돌린다(24개 단언). 하위 도구가 설치돼 있지 않아도
계약을 확인할 수 있다.
