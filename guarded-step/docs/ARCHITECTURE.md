# guarded-step — architecture

이 문서는 `docs/plan-block-1.md` §2·§5·§6의 **구현 확정본**이다. 코드와 표가
어긋나면 `tests/test_translate.py` 의 `DocSyncTest` 가 실패한다(표가 정본).

## 1. 프로세스 경계

```text
cron → guarded-step run (어댑터)
        P1 circuit-guard run --dry-run / budgetctl status     (원장 무접촉)
        P2 run-journal step
        P3 budgetctl gate
        P4 circuit-guard run -- python -m guarded_step _exec --ctx …
              shim: 시작 마커 → run-journal intent → 자식 → child.json
        P5 budgetctl ok/settle, run-journal complete|fail
```

세 원장은 `GS_HOME` 한 디렉터리에 **도구별 파일**로 둔다(`journal.db`,
`journal.anchor`, `budget.db`, `circuit.db`, `stream/`). 한 파일에 합치면 각
도구의 DB 신원 검사(`application_id`·`user_version`·필수 표)가 거부한다.
어댑터는 어떤 원장 파일도 직접 열지 않고 항상 각 도구 CLI 로 묻는다.

## 2. 상관 키

| 키 | 형식 | 흘러가는 곳 |
|---|---|---|
| `run` | `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` | journal `--run`, budget `--session` |
| `step` | 같은 정규식 | journal `--step` |
| `journal_key` | `--key-input`이면 sha256, 아니면 `gs:<run>/<step>` | journal `--key`/`--key-input` |
| `external_key` | `gs/<run>/<step>` (세대 무관) | shim intent, 자식 `GS_EXTERNAL_KEY` |
| `idem_key` | `gs/<run>/<step>/g<gen>` | budget `--idem-key` |
| `stream_run_id` | `<run>.<step>` (≤64자) | stream-guard `--run-id` |

`len(run)+len(step) ≤ 120` (run-journal 멱등 키 128자), SSE는
`len(run)+1+len(step) ≤ 64` (stream-guard `_RUN_ID_RE`)를 강제한다.

## 3. 종료 코드 번역 행렬 (정본)

블록 코드: 0 OK · 10 SKIPPED · 20 HELD(자식 미실행) · 30 FAILED(실행 후 실패) ·
40 NEEDS_HUMAN · 1 사용법·설정 · 2 내부·판정 불가(자식 미실행이 확실할 때만).

<!-- matrix:start -->
| call | code | detail | block | journal | budget |
|---|---|---|---|---|---|
| bc_gate | 0 | idempotent_hit | 40 | fail_unknown | - |
| bc_gate | 0 | no_reservation | 2 | fail_none_retry | - |
| bc_gate | 3 | BC-D001 | 20 | fail_none_retry | - |
| bc_gate | 3 | BC-D002 | 20 | fail_none_retry | - |
| bc_gate | 3 | BC-D003 | 20 | fail_none_retry | - |
| bc_gate | 3 | BC-D004 | 20 | fail_none_retry | - |
| bc_gate | 3 | BC-D005 | 40 | fail_unknown | - |
| bc_gate | 0 | - | -1 | - | - |
| bc_gate | 1 | - | 1 | fail_none_retry | - |
| bc_gate | 2 | - | 2 | fail_none_retry | - |
| bc_gate | 3 | - | 2 | fail_none_retry | - |
| bc_gate | 4 | - | 2 | fail_none_retry | - |
| bc_gate | 5 | - | 20 | fail_none_retry | - |
| bc_gate | 6 | - | 2 | fail_none_retry | - |
| bc_status | 0 | - | -1 | - | - |
| bc_status | 1 | - | 2 | - | - |
| bc_status | 2 | - | 2 | - | - |
| bc_status | 5 | - | 20 | - | - |
| bc_status | 6 | - | 2 | - | - |
| cg_dry | 0 | - | -1 | - | - |
| cg_dry | 1 | - | 1 | - | - |
| cg_dry | 3 | - | 20 | - | - |
| cg_dry | 4 | - | 20 | - | - |
| cg_run | 0 | - | 0 | - | - |
| cg_run | 1 | - | 2 | fail_none_retry | void |
| cg_run | 2 | - | 30 | __effect__ | fail_settle |
| cg_run | 3 | - | 20 | fail_none_retry | void |
| cg_run | 4 | - | 20 | fail_none_retry | void |
| cg_run | 5 | - | 30 | __effect__ | fail_settle |
| rj_start | 0 | - | -1 | - | - |
| rj_start | 1 | - | 1 | - | - |
| rj_step | 0 | - | -1 | - | - |
| rj_step | 1 | - | 1 | - | - |
| rj_step | 10 | - | 10 | - | - |
| rj_step | 11 | - | 40 | - | - |
| rj_step | 12 | - | 40 | - | - |
| rj_step | 13 | - | 20 | - | - |
| rj_step | 14 | - | 40 | - | - |
| rj_step | 15 | - | 2 | - | - |
| rj_step | 16 | - | 40 | - | - |
| rj_step | 17 | - | 2 | - | - |
| rj_step | 2 | - | 30 | - | - |
| rj_step | 3 | - | 2 | - | - |
| rj_step | 4 | - | 2 | - | - |
| rj_step | 5 | - | -1 | start_retry | - |
| rj_step | 6 | - | 2 | - | - |
<!-- matrix:end -->

표에 없는 (호출, 코드)는 `child_may_have_started` 가 참이면 **40**, 거짓이면
**2** 다. 어떤 경로에서도 0·10·20 이 되지 않는다(속성 테스트 0~255).

## 4. 불변식

| ID | 불변식 | 어디서 지켜지나 |
|---|---|---|
| I1 | 블록 20이면 shim/자식이 시작되지 않았다 | P1·P2·P3 이전 종료, P4의 cg 3·4, 속성 테스트 |
| I2 | 블록 40은 `--retryable` 을 쓰지 않는다 | runner의 실패 정리 경로 |
| I3 | 표에 없는 코드는 0·10·20이 아니다 | `translate` 기본 규칙 |
| I4 | 블록 0은 `complete` 성공 1회 | P5 |
| I5 | 리스를 잡았으면 complete/fail 중 정확히 1회 | P2 이후 모든 경로 |
| I6 | 자식이 시작된 뒤 예약을 void 하지 않는다 | P4 실패 정리(단, intent/exec 실패는 자식 전이므로 void) |

## 5. 에지케이스 → 테스트

<!-- edge:start -->
| ID | 상황 | 테스트 |
|---|---|---|
| E01 | P1은 closed였는데 P4 직전에 서킷이 열림 | `test_runner_fake.test_e01_circuit_race_held_no_child`, `test_integration_real.test_e01_circuit_opened_between_precheck_and_run` |
| E02 | 같은 run 첫 단계를 두 워커가 동시에 시작 | `test_runner_fake.test_e02_start_race_second_worker_fenced`, `test_integration_real.test_e02_parallel_first_start` |
| E03 | cron 주기가 겹쳐 같은 단계를 두 프로세스가 실행 | `test_runner_fake.test_e03_overlapping_cron_fenced`, `test_integration_real.test_e03_two_processes_same_step` |
| E04 | 반복 HELD로 시도 소진 → DEAD_LETTER | `test_runner_fake.test_e04_repeated_holds_exhaust_attempts`, `test_cli_doctor.test_status_alert_dead_letter` |
| E05 | journal.db와 anchor를 함께 잃음 | `test_runner_fake.test_e05_gate_d005_needs_human`, `test_runner_fake.test_e05_gate_idempotent_hit_needs_human`, `test_integration_real.test_s5a_journal_lost_budget_blocks` |
| E05b | journal.db만 잃고 anchor 유지 | `test_integration_real.test_s5b_journal_db_only_lost` |
| E06 | budget.db만 과거 시점으로 복원 | `test_integration_real.test_e06_budget_restored_completed_steps_skip` |
| E07 | GS_USAGE_OUT에 깨진 줄·float·음수·지수 | `test_runner_fake.test_e07_usage_file_malformed_lines` |
| E08 | GS_RESULT_OUT이 깨짐/대소문자/긴 ref | `test_runner_fake.test_e08_result_file_malformed_never_none`, `test_contract.test_result_out_schema` |
| E09 | 리스 만료 뒤 complete가 FENCED | `test_runner_fake.test_e09_lease_expired_complete_fenced` |
| E10 | P4 도중 어댑터가 죽음 | `test_integration_real.test_e10_adapter_killed_nonpure_needs_human`, `test_integration_real.test_e10_adapter_killed_pure_retries` |
| E11 | intent 뒤 자식이 SIGKILL | `test_runner_fake.test_e11_child_killed_after_intent`, `test_integration_real.test_s3_sigkill_after_intent_blocks_rerun` |
| E12 | retry 2 + idempotent로 shim이 두 번 실행 | `test_shim.test_e12_retry_twice_intent_idempotent`, `test_runner_fake.test_e12_usage_summed_across_attempts` |
| E13 | circuit 0인데 child.json이 없음 | `test_runner_fake.test_e13_circuit_ok_without_child_json` |
| E14 | Windows에서 SIGKILL 대신 PID 종료 | `test_integration_real.test_s3_sigkill_after_intent_blocks_rerun`, `test_procs.test_windows_terminate_code_is_not_signal` |
| E15 | cp949·공백/한글 경로·OneDrive | `test_procs.test_decode_cp949_fallback`, `test_procs.test_home_with_space_and_hangul`, `test_cli_doctor.test_d12_onedrive_warn` |
| E16 | 도구 없음(명시 경로/탐색 실패) | `test_cli_doctor.test_e16_explicit_tool_path_missing`, `test_cli_doctor.test_e16_tool_not_found` |
| E17 | step/gate의 JSON이 깨짐 | `test_runner_fake.test_e17_step_ok_without_token`, `test_runner_fake.test_e17_gate_ok_without_reservation` |
| E18 | DB 락·커밋 불명(gate 5, step 3) | `test_runner_fake.test_e18_budget_locked_held`, `test_runner_fake.test_e18_journal_store_unknown_error` |
| E19 | 하위 도구가 멈춤 | `test_procs.test_tool_timeout_kills_group`, `test_runner_fake.test_e19_step_hang_unexpected` |
| E20 | run+step 길이가 멱등 키 상한을 넘음 | `test_contract.test_e20_key_length_budget` |
| E21 | key-input 내용이 바뀜 | `test_integration_real.test_e21_input_changed_after_failed`, `test_runner_fake.test_e21_input_changed_after_completed`, `test_integration_real.test_e21_input_changed_after_completed` |
| E22 | 운영자 셸에 RUN_JOURNAL_*가 남음 | `test_procs.test_e22_env_whitelist_strips_journal_vars` |
| E23 | 설정 교차 검증 오류 | `test_config.test_e23_cross_validation_errors` |
| E24 | SSE가 [DONE] 없이 끊김 → resume | `test_integration_real.test_e24_sse_eof_then_resume` |
| E25 | SSE fingerprint 불일치 → 재시도 없음 | `test_runner_fake.test_e25_sse_fingerprint_mismatch_no_retry` |
| E26 | ctx 쓰기 실패 → 자식 미실행 | `test_runner_fake.test_e26_ctx_write_fails_before_exec` |
| E27 | 성공 뒤 complete 실패 | `test_runner_fake.test_e27_complete_fails_needs_human` |
| E28 | 성공 뒤 budget ok/settle 실패 | `test_runner_fake.test_e28_budget_finish_failure_keeps_ok` |
| E29 | P1 HELD 판정 파일 이름 충돌 | `test_cli_doctor.test_e29_pre_verdict_name_unique` |
| F12 | journal.anchor 내용 변조 | `test_integration_real.test_f12_journal_anchor_tampered` |
<!-- edge:end -->

## 6. 확인된 하위 도구 사실 (U01–U12)

| ID | 결과 | 근거 |
|---|---|---|
| U01 | id 128자, 멱등 키 128자 | `run_journal/journal.py` `RUN_ID_RE`, `_check_key` |
| U02 | budgetctl `--idem-key` 는 문자열 제한 없음, stream-guard `--run-id` 64자 | `stream_guard/store.py` `_RUN_ID_RE` |
| U03 | `journal.db`만 지우면 `start` 가 체인 재작성(W014)을 경고하고 새 세대 1을 만든다 → gate가 D005/idempotent 로 40 | 통합 `test_s5b_journal_db_only_lost` |
| U04 | `run-journal 1.0.0`, `budgetctl 0.1.0`(`--json version`), `circuit-guard 1.0.0`, `stream-guard 0.1.0` | 각 `--version` |
| U05 | 브레이커 임계값은 `breakers.<name>` 의 `failure_rate`·`minimum_calls`·`window{kind,size,min_calls}` | `circuit_guard/policy.py` |
| U06 | 예약 단건 상태를 묻는 CLI 는 없다 → `status` 예약 수·`drift` 실제액으로 단언 | budgetctl CLI |
| U07 | fingerprint = method + url + sha256(body) | `stream_guard/store.py` `request_fingerprint` |
| U10 | `inspect` 에 `--uncertain --held --limit --generations` 존재 | `run-journal inspect --help` |
| U11 | half-open 프로브 경쟁은 P4의 3·4가 흡수(불변식 영향 없음) | 설계 |
| U12 | 종료된 run 에 `start` 는 `resumed:true` 로 이어받는다 | `test_e02_parallel_first_start` |

## 7. 백업·복원

`GS_HOME` 디렉터리를 **통째로** 복사한다(`-wal`·`-shm`·`journal.anchor` 포함).
한 파일만 복원하면 세 원장의 시점이 어긋난다. 복원 뒤 `guarded-step doctor` →
`run-journal inspect --uncertain` 순으로 확인한다. Litestream을 쓸 때는 세
파일을 같은 시각으로 복원하고 `journal.anchor` 는 별도로 복사한다.
