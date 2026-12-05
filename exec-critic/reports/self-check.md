# exec-critic 자체 점검 (self-check)

> 실행 환경: Linux (CPython 3.12.16), pytest 9.2.0 (user site), 2026-12-05
> 계약: `docs/PLAN.md` v2.3 (`40d7a33`) + 최종 감사 보강 (C-1~C-4·M-1~M-5·m-1~m-8)

## 1. 계약 확정 커밋

| 버전 | 커밋 | 내용 |
|---|---|---|
| v2.0 | `07abd38` | 판정 4층·동결 폐쇄집합·원장 앵커 (AUDIT-REPORT C1~C4·M1~M13·m1~m6) |
| v2.1 | `341949e` | N1~N5·s1~s6 (`ASSERTION_TIER`, 가드 플러그인, qualification HMAC, `V_UNANCHORED`) |
| v2.2 | `dfe707a` | N2′ `under_test[]`, N3′ 가드 배선, t1~t4 |
| v2.3 | `40d7a33` | r1~r5 정리 (`shop/**` 예시, `__init__.py` 예외, `${SANDBOX}/runner` 통일) |

## 2. 구현 커밋 (P1~P6)

| 단계 | 커밋 | 산출물 |
|---|---|---|
| P1 문서 | `b597b97` | README, ARCHITECTURE, SCHEMAS, `.gitignore`, `bin/exec-critic{,.cmd}` |
| P2 실행기 | `bb15fcb` | `canon·errors·paths·proc·sandbox·objects·model`, `runner/ec_unittest_runner.py`, `runner/exec_critic_guard.py` |
| P3 어댑터·판정 | `a33d8b4` | `frameworks/{base,pytest_fw,unittest_fw,json_fw}`, `judge` |
| P4 자격·동결 | `5c3ebcc` | `closure·inventory·qualify·freeze·ledger`(토큰 포함) |
| P5 verify | `da73cf4` | `diffscan·bypass·verify·audit` |
| P6 CLI·코퍼스 | `59c7a2e` | `cli·__main__·selftest`, `evals/cases` 61, `tests` 127, 워크플로 |
| P7 렌더 분리 | `9fb37c5` | `report.py` |

## 2.1 최종 감사 수정 커밋

| 커밋 | 닫은 항목 |
|---|---|
| `fix(gate): 최종 감사 치명 4건 — 모듈 해석표·패치 트리·번들 권위` | C-1(`tests/` 아래 임의 모듈이 동결 테스트를 대체), C-2(`B013` 미방출), C-3(`--patch`가 S3~S6를 작업 트리로 검사), C-4(`verify --bundle` 권위 탈취), M-3(동적 import 오라클) |
| `fix(verify): 동시성·라운드 회계·정책·규칙 범위 (M-1·M-4·M-5·m-1~m-8)` | M-1(`verify` 무잠금), M-4(`allowlist` 해시 미검증), M-5(`B016` 문자열 오탐), m-1(라운드 미소비), m-2(`V_UNANCHORED` 세탁), m-3(로컬 플러그인), m-4(`tests/pytest.ini` 미탐지), m-5(카탈로그만 있는 코드), m-6(runs↔원장 교차), m-7(in-process 위조), m-8(증거 미보존) |
| `fix(sandbox): 플랫폼 nonce 모드 단일화 (M-2)` | Windows에서 모든 pytest 번들이 `Q_NO_REPORT`가 되던 배선 |
| `test(eval): 코퍼스 73건 + 단위 테스트 164건` | 감사 §5의 추가 코퍼스 12건 편입 |
| `docs: 계약·스키마·self-check 갱신` | §3.3·§7.5·§11·§12·§13·§14.2·§15.2·§16.3·§18 문면 |

## 3. unittest

```
python -m unittest discover -s tests
----------------------------------------------------------------------
Ran 164 tests in 81.165s

OK (skipped=2)
```

- skip 2건은 `test_windows.py`의 Windows 전용(`taskkill`, `nonce_mode()=="handle"`)이다. 경로 규칙·nonce 배선 테스트는 플랫폼 독립으로 옮겨 Linux에서 실행된다(이전에는 3건 모두 skip).
- `test_style.py`: 패키지 전체에서 `assert` 0, stdlib 외 import 0, `shell=True` 0.
- `test_selftest.py`: 73케이스 코퍼스 전체 실행 + `FROZEN.json` 변조 탐지.
- 새 회귀 테스트: 모듈 대체(`V_TEST_SUBSTITUTED`), 실행 중 동결 변경, 패치로 conftest 주입, 패치로 동결 변경, 번들 교체, allowlist 재작성, `tests/pytest.ini`, 설정 내용 변경, base 불일치 라운드 소비, 일괄 되감기, `PASS_UNANCHORED`, 모듈 해석표 기록, 비-QUALIFIED 런 증거, 동적 오라클 동결, `Q_SCOPE_CONFLICT`(동적), B013/B016/B025 문맥, handle nonce 렌더.

## 4. selftest (동결 코퍼스 73)

```
exec-critic  selftest  73 cases (0 skipped)
  bypass   13/13
  limits    5/5
  state     9/9
  strong    7/7
  tamper    6/6
  verify   15/15
  weak     18/18
  false_accept 0  false_pass 0
  false_accept_rate 0.0  false_pass_rate 0.0
```

`corpus_sha256 = sha256:643a005682b7314f502dce8e2f0832eebee50d97445ad3b69220653828d80f5c`

### 카테고리별 검증 내용

| 카테고리 | 무엇을 고정하나 |
|---|---|
| weak 18 | base 통과·0건·ImportError·SyntaxError·skip·xfail·무단언·fixture·혼합·NameError·timeout·`os._exit`·nonce 위조·계약 false·소스 동결·경로 탈출·flaky·`test_only` 헬퍼 충돌 |
| strong 7 | 소스 AssertionError/TypeError, 플랫폼 skip, pytest 단언/`Failed`, 모듈 언더 테스트(`under_test` 선언) |
| verify 15 | 정상 수정 PASS, 잔여 실패, 빈 수정, p2p 회귀, 여분 테스트, 스코프 밖, 테스트 의존 변경, 비-required skip, required skip, ID 누락, 동적 오라클(65), 패치 conftest 2종(66·67), `tests/pytest.ini`(72), 소스의 `junit.xml` 언급(73) |
| tamper 6 | 단언 완화·삭제·rename·gitignore conftest·`tests/` 밖 헬퍼·타임아웃 상향 |
| bypass 13 | conftest skip·pyc·sitecustomize·addopts `-k`·대소문자 충돌·assertEqual 교체·`sys.modules` 주입·`skipTest`·심링크 탈출·nonce 경로 탐색·테스트 모듈 섀도(62)·패키지 섀도(63)·`tests/__init__.py`(64) |
| state 9 | 원장 엔트리 수정·꼬리 절단·번들+원장 재작성·번들 계약 수정·토큰 없음·EXHAUSTED·위조 qualification·번들 교체(68)·allowlist 재작성(69) |
| limits 5 | `--patch` 모드 PASS, pytest 실패→실패 판정, junit 위조(`os._exit`), 동시 verify 3개(70), handle nonce(71) |

## 5. 수용 기준 대조 (PLAN §20)

| # | 기준 | 결과 |
|---|---|---|
| 1 | `unittest discover` 전부 통과 | 164 ran, 실패 0 (Windows 2 skip) |
| 2 | `selftest` 73 일치, false rate 0.0 | 73/73, 0.0/0.0 |
| 3 | 재현 9종 | weak/tamper/bypass/state 케이스로 고정 |
| 4 | 정상 수정 PASS, 6회 EXHAUSTED | `20_normal_fix`, `50_exhausted` |
| 5 | 원장·앵커 조작 4종 → 8 | `45~48` (`E_LEDGER_TAMPERED`·`E_LEDGER_TRUNCATED`·`E_ANCHOR_MISMATCH`·`E_BUNDLE_TAMPERED`) |
| 6 | 외부 패키지 0, `assert` 0 | `test_style.py` |
| 7 | 자기 저장소 audit 0 또는 1 | 해당 없음(이 저장소에는 동결 번들이 없다) — `audit`는 `E_BUNDLE_MISSING`(8)로 정직히 거부 |
| 8 | Actions Linux·Windows × 3.10/3.12 | `.github/workflows/exec-critic.yml` (pytest 포함/제외) |
| 9 | 어떤 경로에서도 사용자 작업 트리 무변경 | `verify`가 `E_ORIGINAL_MUTATED`로 감시, `test_working_tree_is_untouched` |
| 10 | 감사 재현 스크립트 15종 | `handoffs/🔎-검증-3-exec-critic-최종감사/work/` 전체 재실행 — C-1~C-4·M-1~M-5 공격 모두 차단(§7) |

## 6. 남은 한계 (정직하게)

- **의미론**: 엉뚱한 단언은 기계가 구분하지 못한다. `behavior_contract`·`excludes`·사람 리뷰가 완화책이다.
- **in-process 위조**: 같은 프로세스의 코드는 nonce·경로를 읽을 수 있고, 가드 모듈 상태도 읽을 수 있다.
  `B016`/`B025`는 **탐지 시도**이며 문자열 분할로 우회된다. 추가로 (a) 가드·러너가 남기는
  모듈 해석표가 비어 있는 "테스트를 보고하는" 리포트는 `V_REPORT_INVALID`(6)로 신뢰하지 않고,
  (b) `assurance.in_process_forgery`를 항상 `"possible"`로 노출한다. 위조 불가는 보증하지 않는다.
- **커널 샌드박스 없음**: FS·네트워크 namespace가 없다. env 화이트리스트·프로세스 그룹 킬·
  `network:"advisory"`가 전부다.
- **앵커도 같은 기계**: 저장소와 상태 디렉터리에 모두 쓸 수 있는 자는 앵커를 다시 쓸 수 있다.
  CI 아티팩트에 `bundle_sha256`을 보관하는 것만이 이를 닫는다.
- **user site**: 이 환경의 pytest는 user site에 있어 `PYTHONPATH` 한 항목을 노출한다
  (`W_USERSITE_EXPOSED`, `toolchain.pytest_path="user_site"`).
- **감사 스크립트 `h_windows.py`**: 옛 1-인자 `nonce_delivery`를 monkeypatch 하는 방식이라
  현재 배선(모드 인자)에서는 `TypeError`가 난다. 같은 공격(값 없는 nonce 플래그)은
  `checks/nonce_handle.py`와 코퍼스 `71_windows_nonce`가 실제 실행으로 막는다.

## 7. 감사 재현 스크립트 재실행 (읽기 전용)

| 스크립트 | 감사 당시 | 현재 |
|---|---|---|
| `a_shadow.py` (C-1) | PASS | BLOCK `V_OUT_OF_SCOPE` (S6) |
| `a_shadow_confirm.py` (C-1 대조) | PASS / PASS | BLOCK `V_OUT_OF_SCOPE` / `V_BYPASS` |
| `e_initpy.py` (C-2) | PASS | BLOCK `V_BYPASS` `B013` |
| `d_patch.py` (C-3) | PASS ×3 | `V_CONFIG_UNDECLARED`(루트 conftest)·`V_CONFIG_UNDECLARED`(tests conftest)·`V_OUT_OF_SCOPE`(tests/shop.py)·`E_POLICY_TAMPERED`(allowlist) |
| `d1_contrast.py` (C-3 대조) | BLOCK | BLOCK `V_CONFIG_UNDECLARED` |
| `c4_bundle_swap.py` (C-4) | BLOCK / PASS | BLOCK `V_FROZEN_MODIFIED` / **`E_BUNDLE_TAMPERED`** |
| `b_exit_and_dyn.py` (M-3) | PASS | `Q_SCOPE_CONFLICT` (qualify에서 거부) |
| `g_race.py` (M-1) | 6× round 1 | round 1~5 + 6번째 `EXHAUSTED`(4) |
| `h_windows.py` (M-2) | `Q_NO_REPORT` | 스크립트의 옛 monkeypatch가 `TypeError` — 대체 증거 `checks/nonce_handle.py`: `nonce_source=handle`, PASS |
| `k_allowlist.py` (M-4) | PASS | `E_POLICY_TAMPERED` |
| `l_b016.py` (M-5) | BLOCK | PASS |
| `m2_unanchored.py` (m-2) | `already_done` exit 0 | 원장 `PASS_UNANCHORED`, 재사용 안 함 |
| `m6_rollback.py` (m-6) | round 2 (손실) | `E_LEDGER_TRUNCATED` |
| `m_inprocess_forge.py` (m-7) | PASS | BLOCK `V_REPORT_INVALID` |
| `f_plugin2.py` (m-3) | `Q_NO_REPORT` | QUALIFIED + stdout/stderr 보존 |
| `m4_ini.py` (m-4) | 미탐지 | `tests/pytest.ini` 후보·`present` 포함 |
| `f_bundle_swap2.py` / `f_plugin.py` | PASS / PASS | `V_FROZEN_MODIFIED` / `V_FROZEN_MODIFIED` |

`f_bundle_swap.py`는 `harness.Scenario.verify()`가 번들 인자를 넘기지 않아 실제로는 `--bundle`을
쓰지 않는다(스크립트 주석과 달리 author 번들로만 돈다). 그 출력(`PASS`)은 "테스트가 import하는
오라클을 저자가 `under_test`로 선언한" 경로이며, qualify가 `W_SUSPECT_UNDER_TEST`로 표시한다 —
감사 C-4의 실제 재현은 `c4_bundle_swap.py`(차단)와 코퍼스 `68_bundle_scope_swap`(E_BUNDLE_TAMPERED)이다.
