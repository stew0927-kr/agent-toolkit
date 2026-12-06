# exec-critic 아키텍처

계약 정본은 [`PLAN.md`](PLAN.md)다. 이 문서는 구현자가 코드를 읽을 때 필요한 지도만 담는다.

## 1. 계층

```
cli.py  qualify | freeze | verify | status | audit | ledger | attempt | selftest
├─ qualify.py   자격 심사(§9)        freeze.py  동결(§10)
├─ verify.py    라운드 판정(§11)     audit.py   정적 감사(§16)
├─ judge.py     판정 4층(§8.6)       inventory.py 설정 인벤토리(§10.2)
├─ closure.py   임포트 폐쇄집합(§10.1)
├─ frameworks/  pytest(junit+guard) | unittest(runner) | json
├─ bypass.py    AST·설정·diff 규칙(§12)
├─ ledger.py    원장·앵커·attempt 토큰(§13)
├─ sandbox.py   archive/copy·pyc 제거·env·nonce·렌더(§7)
├─ diffscan.py  git status/diff·경로(§11.3)
├─ objects.py   오브젝트 저장소   canon.py 정규 JSON·SHA-256
├─ paths.py     탈출·심링크·대소문자  proc.py 실행·트리 킬·캡처
└─ runner/ec_unittest_runner.py, runner/exec_critic_guard.py
```

## 2. 흐름

```
qualify: bundle → 스키마 → 명령 정규화 → 계약·경로·closure → source_clean
        → git archive base + 동결 오버레이 → 샌드박스 → 4층 판정 → qualification verdict(HMAC)
freeze : QUALIFIED → 폐쇄집합·인벤토리 확정 → 오브젝트 → 매니페스트(bundle_sha256)
        → 원장(head·anchor) → 미러·권위 사본
verify : S0 번들·원장·앵커 → S1 툴체인·base → S2 무결성 → S3 경로
        → S4 인벤토리 → S5 우회 → S6 스코프 → S7 실행 → S8 결과 → S9 판정·원장
```

## 3. base 오버레이

```
base 실행 트리 = git archive <base_commit>
               + 작업 트리의 동결 폐쇄집합(frozen_paths ∪ closure)
```

`editable_paths`(소스)는 오버레이하지 않는다. 오버레이 밖 소스 변경은 `Q_BASE_DIRTY`다.
verify 기본 모드는 작업 트리 복사본에 동결 오브젝트를 **덮어써서** 실행한다.
`--patch` 모드는 base 아카이브에 `git apply` 후 같은 방식으로 복원한다.

## 4. 상태 디렉터리 (권위)

`<state>` 기본값: POSIX `$XDG_STATE_HOME/exec-critic/<repo_key>`,
Windows `%LOCALAPPDATA%\exec-critic\state\<repo_key>`.

```
key  ledger.jsonl  head.json  anchor.jsonl  attempts.json  lock
bundles/<attempt_id>/FROZEN_BUNDLE.json
objects/<sha[:2]>/<sha>            # 원바이트 0o444
runs/<run_id>/{report.json|junit.xml, stdout.txt, stderr.txt, exec_plan.json, verdict.json}
tokens/<attempt_id>.token
```

- 원장 엔트리: `entry_sha256 = sha256(canonical(entry − entry_sha256))`, `prev` 체인.
- `head.json`은 매 append 후 원자 교체. `head.seq > 원장 길이`면 꼬리 절단이다.
- 앵커 체인은 `prev = 이전 anchor_sha256`. freeze·verify 종료마다 한 줄 append.
- 저장소 미러(`.exec-critic/FROZEN_BUNDLE.json`)는 증거이고, 권위는 `<state>`다.

## 5. 격리 실행

| 요소 | 구현 |
|---|---|
| 복사 | `git archive` + tar 안전 추출 / `copytree(symlinks=False)` |
| 캐시 | `__pycache__`·`*.pyc` 제거, `-B`, `PYTHONDONTWRITEBYTECODE=1` |
| env | 화이트리스트 상속 + `HOME`/`TMP` 샌드박스 + 결정론 변수 |
| PYTHONPATH | 사용자 site 경로 1개(필요 시) + `${SANDBOX}/runner` 1개 |
| nonce | POSIX 상속 fd(`--nonce-fd`), Windows handle, 폴백 argv |
| 종료 | 프로세스 그룹 `SIGTERM` → 3초 → `SIGKILL` (Windows `taskkill /T`) |
| 무결성 | 실행 전후 원본 트리 해시 비교 · 읽을 수 없는 동결 파일은 `V_FROZEN_UNREADABLE` |
| 툴체인 프로브 | 샌드박스 화이트리스트 env + 빈 cwd + `-P`(3.11+) — 저장소의 `pytest.py`가 실제 패키지를 가릴 수 없다 |

## 6. 판정 L3의 정본

- **unittest**: `ec_unittest_runner.py`가 `report.json`을 쓴다. 프레임·`exc_type`·`phase`를
  직접 기록하고, `_FailedTest`·`Ran 0`은 `collection_errors`/`collected=0`으로 드러난다.
- **pytest**: `exec_critic_guard.py`가 `pytest_runtest_logreport`로 테스트별 결과를 모아
  `pytest_sessionfinish`에서 `report.json`을 쓴다. junit만 있고 리포트가 없으면 `Q_NO_REPORT`다
  (가짜 junit + `os._exit(0)` 차단). `--collect-only` 보조 실행은 `--ec-report`를 받지 않는다.
- **json**: 스크립트가 `EXEC_CRITIC_REPORT_PATH`에 직접 쓴다(`assurance.report_integrity=self_reported`).

## 7. 실패 판정 요약

| 상황 | 코드 |
|---|---|
| base에서 전부 통과 | `Q_BASE_PASS` |
| 테스트 본문 오류(`frame_owner=test`, 비-단언) | `Q_TEST_CODE_ERROR` |
| fixture/collection 성격 error | `Q_TEST_ERROR`/`Q_FIXTURE_ERROR` |
| 소스 예외·단언 실패 | QUALIFIED (`failure_tier`) |
| 동결 변경/삭제/rename | `V_FROZEN_*` |
| 새 conftest·site hook | `V_CONFIG_UNDECLARED` |
| 스코프 밖 수정 | `V_OUT_OF_SCOPE` |
| 원장·앵커 변조 | `E_LEDGER_*`/`E_ANCHOR_MISMATCH` |

## 8. 테스트 전략

- `tests/` 179개 unittest(1차 교차검증 회귀 15건 포함): 단위(canon·paths·proc·judge·bypass·ledger) + 파이프라인(qualify·
  freeze·verify·cli) + 스타일(`assert` 0·stdlib만).
- `evals/cases/` 73 동결 코퍼스: weak/strong/verify/tamper/bypass/state/limits.
  `selftest`는 실제 파이프라인을 돌려 기대 코드·종료 코드를 비교하고
  `false_accept_rate`·`false_pass_rate`가 0.0이어야 한다.

## 9. 1차 교차검증(A/B) 반영

| 항목 | 내용 |
|---|---|
| PASS 재사용(EC-01) | verify 원장 항목마다 `tree_sha256`을 남기고, `already_done`은 ① 같은 `--patch` 해시 ② 현재 트리 해시 일치 ③ 동결·정책 해시 재확인을 모두 통과할 때만 `reverified: true`로 재사용한다. 하나라도 어긋나면 **같은 라운드에서 전체 재검증**하고 `W_PASS_STALE`/`W_PASS_UNVERIFIED`를 남긴다. |
| 읽기 불가 동결 파일(E-1) | `_integrity`·`_frozen_after_run`의 `OSError`를 건너뛰지 않고 `V_FROZEN_UNREADABLE`(exit 7)로 기록한다. `chmod 000`으로 변조를 숨길 수 없다. |
| 툴체인 프로브(E-2) | `toolchain_probe`는 인자로 받은 환경을 쓰지 않고 화이트리스트 env로만 실행하며, cwd는 샌드박스 `tmp`(빈 디렉터리)다. 3.11+에서는 `-P`로 cwd를 `sys.path`에서 제외한다. 사용자 site 순회 시에도 HOME만 추가한다. |
| 리포트 모듈 표(E-3) | `path` 없는 모듈 항목은 무시하지 않고 `V_REPORT_INVALID`다. |
| CLI 최후 catch(EC-02) | `OSError` → `E_IO`(2), 그 밖의 예외 → `E_INTERNAL`(3). `--json`이면 오류 봉투를 출력한다. traceback·exit 1 없음. |
| 인자 경계(EC-03) | `--max-rounds`(1~100), `--expires`(1~3650), `--repeat`(1~20), `--timeout`(1~86400)을 argparse 단계에서 거부한다(exit 2). |
| 미동결 상태(EC-04) | 동결 전 `verify`/`audit`/`status`는 `E_NOT_FROZEN`(exit 2)이다. `E_BUNDLE_MISSING`(8)은 "변조"로 남긴다. |
| 생성물(E-05) | `Q_BASE_DIRTY`는 `__pycache__`·`*.pyc`·`.pytest_cache` 등 하네스가 만드는 경로를 무시한다. |
| assurance 표시(E-4) | `verify` 텍스트 출력 끝에 `assurance network=… in_process_forgery=… anchor=…`를 항상 표시한다. 네트워크·프로세스 내부 위조는 여전히 보증 밖(advisory)이다. |
