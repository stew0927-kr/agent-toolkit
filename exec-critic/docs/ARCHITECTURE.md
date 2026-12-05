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
| 무결성 | 실행 전후 원본 트리 해시 비교 |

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

- `tests/` 127개 unittest: 단위(canon·paths·proc·judge·bypass·ledger) + 파이프라인(qualify·
  freeze·verify·cli) + 스타일(`assert` 0·stdlib만).
- `evals/cases/` 73 동결 코퍼스: weak/strong/verify/tamper/bypass/state/limits.
  `selftest`는 실제 파이프라인을 돌려 기대 코드·종료 코드를 비교하고
  `false_accept_rate`·`false_pass_rate`가 0.0이어야 한다.
