# exec-critic 구현 계획 (v2.3 계약)

> **한 줄**: 테스트를 쓰는 에이전트(Test)와 소스를 고치는 에이전트(Repair)를 분리하고, 테스트 번들이 **base(버그 상태)에서 깨끗하게 실패할 때만** SHA-256 매니페스트로 동결한 뒤, 라운드마다 **동결 폐쇄집합이 그대로인지 + 격리 실행에서 기대 테스트 ID가 전부 통과했는지**를 기계가 판정하는 fail-closed 하네스.
>
> 근거: ExecCritic: *Learn to Test, Test to Improve for Coding agents* (arXiv:2609.09133), 원문 요약 `downloads/threads_20261205_3.md` §2.
>
> **수치·동작은 기억이 아니라 실측이다.** 검증 에이전트의 49개 시나리오(`handoffs/🔎-검증-3-exec-critic-감사/fixtures/measured.json`)와 `AUDIT-CHECKLIST.md` v1, `AUDIT-REPORT.md`(치명 4·중대 13·경미 6)를 반영했다. 인용은 `[PY-04]`·`[B-23]`처럼 실측 ID로 표기한다.

---

## 0. 문서 상태

### 0.1 상태

| 항목 | 값 |
|---|---|
| 단계 | **계약 확정(v2.3) → 구현 착수** |
| 버전 | **v2.3** (2026-12-05) — v2.2 + AUDIT-REPORT-v2.1 r1~r5 정리, 코퍼스 61 |
| 작성 | Builder 에이전트 |
| 심사 | `AUDIT-REPORT.md` v1.0(반려) → v2.0 → `AUDIT-REPORT-v2.md`(중대 5) → 이 문서 |
| 담는 것 | 아키텍처, 데이터 모델 6종, 판정 4층, 동결 폐쇄집합, 우회 규칙, 격리 실행기, 원장·앵커, CLI/종료 코드, 실패 코드, 테스트·코퍼스 61, P1~P6 |
| 담지 않는 것 | 구현 코드, 학습·추론, 커널 샌드박스, 웹 UI |

### 0.2 확정 결정 (ADR-lite)

| # | 결정 | 이유 |
|---|---|---|
| D1 | 판정은 **4층**(종료 코드 · 카운트 · junit/러너 결과 · 기대 테스트 ID 전원 실행) | rc 1이 "진짜 실패"·"NameError"·"fixture 오류"에 모두 쓰이고, rc 0이 "통과"·"전부 skip"·`os._exit(0)`에 쓰인다 [PY-04, PY-05, PY-10, PY-13] |
| D2 | 기대 테스트 ID 전원이 junit/러너 결과에 **passed**로 있어야 통과 | `-k`/`addopts`로 실패 테스트만 빼면 rc 0 [B-04, B-10] |
| D3 | 실행은 하네스 소유, `test_command`는 통합 화이트리스트 검증 후 `python -m <framework>`로 정규화 | 콘솔 스크립트 `pytest`는 수집 실패(rc 2) [B-07], 문자열 명령은 셸 주입 [B-13] |
| D4 | base는 `git archive` 위에 폐쇄집합만 오버레이(사용자 트리 무변경) | `stash`/`checkout` 금지 [D-12] |
| D5 | 동결은 **저장소 내 AST 임포트 폐쇄 전체** + conftest 전 단계 + 설정 + site hook + fixture | `tests/` 밖 헬퍼 하나로 통과한다 [B-23, B-11] |
| D6 | pyc 제외 + `-B` + `PYTHONDONTWRITEBYTECODE=1` | unchecked pyc로 소스를 무시하고 통과 [PY-19] |
| D7 | 원장·앵커는 **작업 트리 밖**, 꼬리 절단까지 탐지 | 끝줄만 지워 라운드를 되돌린다 [C1] |
| D8 | 앵커는 **기본 켜짐**. 없으면 verify 거부 | 번들·원장 일괄 재작성 [C2] |
| D9 | 판정 불가(타임아웃·신호·리포트 없음·ID 누락·프레임 불명)는 거부, 라운드 소비 | 모르면 통과가 아니다 [A-10, B-20, B-21] |
| D10 | 테스트 코드 자체의 오류(최심 프레임=테스트)는 자격 미달 | 오타 테스트가 5라운드를 태운다 [C3, PY-04, UT-03] |

### 0.3 AUDIT-REPORT 반영표

| 지적 | 등급 | 반영 위치 |
|---|---|---|
| C1 원장 꼬리 절단 | 치명 | §13.2(head/anchor·runs 교차), §13.5, §18-47 |
| C2 번들·원장 일괄 재작성 | 치명 | §13.3(앵커 기본 ON·체인), §11.1 S0, §18-48 |
| C3 테스트 본문 NameError 동결 | 치명 | §9.4(프레임 소유자 표), §9.1, §18-10 |
| C4 `tests/` 밖 헬퍼 | 치명 | §10.1(전체 임포트 폐쇄), §9.8(충돌 우선순위), §18-36 |
| M1 junit `file` 없음 | 중대 | §8.5(collect-only 정본, name 대조) |
| M2 junit `type` 없음 | 중대 | §9.4(메시지 접두 + 최심 프레임) |
| M3 user site pytest 소실 | 중대 | §7.3(툴체인 프로브·경로 노출), §7.4 |
| M4 pytest 종료 코드 표 | 중대 | §8.6 표(2=중단·수집, 3=내부, 4=사용법) |
| M5 해시 대상 모순 | 중대 | §6.6 단일 정본, §6.2 문구 삭제 |
| M6 `--patch` 미적용 | 중대 | §11.7(패치 모드 절차) |
| M7 새 설정 파일 미검사 | 중대 | §10.2 인벤토리, §11.4 `V_CONFIG_UNDECLARED` |
| M8 exec_plan 절대경로 | 중대 | §6.2 플레이스홀더, §7.4 렌더 |
| M9 attempt 재발급 | 중대 | §10.5 발급 토큰, §14.2 `attempt issue` |
| M10 Windows nonce env | 중대 | §7.5(handle 우선·경로 nonce·assurance 필드) |
| M11 플랫폼 skip 과잉 거부 | 중대 | §9.1 required_ids 한정, §9.3 `W_FROZEN_SKIP` |
| M12 코퍼스 5종 누락 | 중대 | §18-10·36·37·39·47 (+48) |
| M13 pytest 플래그 정규화 | 중대 | §8.1 통합 표 |
| m1 케이스 수 불일치 | 경미 | §16.3, §18, §20 = 54 |
| m2 audit 종료 코드 | 경미 | §14.4 audit=1, §16.2 |
| m3 Windows 실행 비트 | 경미 | §11.2(`os.name=="posix"`만) |
| m4 stale lock | 경미 | §13.4(PID·시각·10분 회수) |
| m5 runs 무한 증가·자기 쓰기 | 경미 | §5 보존 상한, §11.6 자기 쓰기 제외 |
| m6 xfail 문구 | 경미 | §8.5, §15.2 |
| **N1** §9.1 `legit` 모순 | 중대 | §9.1 `ASSERTION_TIER`, §9.4 표, §18-55~57 |
| **N2** §9.7 스코프 표 | 중대 | §9.7 `test_only` 표, §10.1, §18-58·59 |
| **N3** pytest junit 위조 | 중대 | §7.5 가드 플러그인, §18-60 |
| **N4** forge qualification | 중대 | §10.7, §14.2, §18-61 |
| **N5** `--allow-no-anchor` PASS | 중대 | §13.3(`V_UNANCHORED` exit 7) |
| s1 verify 앵커 append | 경미 | §13.3 |
| s2 pytest>=7 프로브 | 경미 | §7.3, §8.2 |
| s3 앵커 저장소 내부 | 경미 | §13.3(`E_ANCHOR_IN_REPO`) |
| s4 인벤토리 깊이 | 경미 | §10.2 |
| s5 exclude∩editable | 경미 | §11.6 |
| s6 토큰 만료 | 경미 | §10.5 |
| **N2′** `under_test[]` 선언 | 중대 | §6.1, §9.7, §10.1, §18-58 |
| **N3′** 가드 배선 | 중대 | §6.2, §8.2, §8.6, §18-60 |
| t1 pytest skip 표기 | 경미 | §16.3 |
| t2 `--plan-only` 무기록 | 경미 | §10.7 |
| t3 `Failed` 프레임워크 한정 | 경미 | §9.4 |
| t4 임포트 그래프 비용 | 경미 | §17 `test_perf.py` |

---

## 1. 문제 정의와 원칙

### 1.1 왜 역할을 나누는가

| 관찰 | 수치 | 출처 |
|---|---|---|
| 약한 테스트는 해롭다 | 무테스트 61.2% → Qwen 테스트 **57.3%** (−3.9p) | 논문 §5.2.1 |
| 좋은 테스트는 돕는다 | GPT-5.6 65.3% (+4.1p), Oracle 69.4% | 논문 §5.2.1 |
| 두 역할 조합 | 61.2% → 68.3% → **72.6%** (+11.4p) | 논문 §5.2 |
| 번들 하나의 한계 | SWE-bench Pro **+0.7p** | 논문 §5.2.1 |

### 1.2 만드는 증거

| 흔한 증거 | exec-critic의 증거 |
|---|---|
| "done이라고 했다" | "에이전트가 **손댈 수 없는** 테스트가 격리 사본에서 **전부** 통과했다" |
| "테스트가 통과한다" | "그 테스트는 base에서 **실제로 실패했다** + 폐쇄집합 해시가 그대로다" |
| "수정했다" | "수정은 `editable_paths` 안에 있고, 우회 위반 0건이다" |

### 1.3 원칙

fail-closed · 결정론 · 권한 분리 · 정직한 구멍(`assurance`) · 표준 라이브러리만(`assert` 금지).

---

## 2. 경계 — merge-gate와 무엇이 다른가

| 축 | `merge-gate` | `exec-critic` |
|---|---|---|
| 질문 | "이 diff를 머지해도 되나?" | "이 수정이 **동결된 시험**을 통과했나?" |
| 대상 | PR 전체(diff·시크릿·경로) | 테스트 번들과 수정 라운드 |
| 기준 | 설정 + `DONE:` | **base에서 실패한 테스트** + 계약 |
| 장치 | 4겹 격리·스코어카드·평가셋 | **자격 심사·폐쇄집합 동결·우회 탐지·라운드 상한·앵커** |
| 시간축 | 한 시점 | 여러 라운드 |
| 산출물 | verdict JSON/MD | `FROZEN_BUNDLE.json`·원장·junit |
| 단독 사용 | PR 게이트 | 에이전트 루프의 종료 조건 |

- exec-critic은 시크릿·인코딩·대용량·경로 allow/deny를 다시 구현하지 않는다.
- 순서: `exec-critic verify` → `merge-gate check` → 머지. 뒤집으면 "테스트를 고쳐 통과"가 merge-gate를 지나간다.

> **merge-gate는 변경의 위생을 보고, exec-critic은 판정의 권한을 본다.**

---

## 3. 역할과 신뢰 경계

### 3.1 세 역할

| 역할 | 할 수 있는 것 | 못 하는 것 |
|---|---|---|
| **Test author** | 번들(테스트·명령·계약·수정 허용 경로) 제출, attempt 발급 | 동결 후 아무것도 |
| **Repair** | `editable_paths` 안의 소스 수정, 새 테스트 추가(증거 불인정) | 폐쇄집합·계약·원장·앵커·상태 디렉터리 |
| **Harness** | 자격 심사·동결·격리 실행·판정·원장 | 코드를 고치지 않음(오버레이·복원·복사만) |

### 3.2 TCB

CPython 3.10+, `git`, 파일 바이트와 SHA-256, 자신의 산출물(앵커가 있을 때), 번들이 선언한 **형식**.

### 3.3 보증하지 못하는 것 (`assurance`에 항상 기록)

| 한계 | 내용 | 완화 |
|---|---|---|
| **의미론** | 엉뚱한 단언(`assert "should-never-matter" == 1`)은 기계가 구분 못 한다 [PY-03]. 라운드 소진으로만 드러난다 | `behavior_contract`·`excludes`·사람 리뷰 |
| **in-process 위조** | 같은 프로세스의 코드는 nonce·경로를 읽고 리포트를 위조할 수 있다 | fd/handle 전달, 경로 nonce, `B016`/`B025`(**탐지 시도 — 우회 가능**), `assurance.in_process_forgery:"possible"`. 보증하지 않으며, 판정 근거는 가드 리포트 + 원장/앵커다 |
| **커널 샌드박스 없음** | FS·네트워크 namespace 없음 | `symlinks=False` 복사, env 화이트리스트, `network:"advisory"` |
| **user site 노출** | pytest가 user site에만 있으면 그 디렉터리를 `PYTHONPATH`로 노출해야 한다 [M-02] | 경로 1개만, `W_USERSITE_EXPOSED`, 동결 시 `toolchain.pytest_path` 고정 |
| **플러그인** | 사용자 pytest 플러그인이 판정을 바꿀 수 있다 [B-19: 실측 0개] | 자동 로드 차단, `-p` 명시만 |
| **툴체인 드리프트** | base와 verify의 인터프리터·pytest가 다르면 비교가 흔들린다 | major.minor·pytest 버전 불일치 시 중단 |
| **앵커도 같은 기계** | 저장소와 상태 디렉터리에 모두 쓸 수 있는 자는 앵커까지 다시 쓸 수 있다 | CI 아티팩트에 `bundle_sha256` 보관(오프머신) |
| **비파이썬 빌드** | `make`·코드 생성기는 스캔 밖 | `test_command`는 파이썬 진입점만 |

---

## 4. 아키텍처

### 4.1 계층

```
cli.py  qualify | freeze | verify | status | audit | ledger | attempt | selftest
├─ qualify.py   자격 심사(§9)      freeze.py  동결(§10)
├─ verify.py    라운드 판정(§11)   audit.py   정적 감사(§16)
├─ judge.py     판정 4층(§8.6)     inventory.py 설정 인벤토리(§10.2)
├─ frameworks/  pytest(junit+collect) | unittest(러너) | json
├─ bypass.py    AST·설정·diff 규칙(§12)
├─ ledger.py    원장·앵커·attempt 토큰(§13)
├─ sandbox.py   archive/copy·pyc 제거·env·nonce·렌더(§7)
├─ diffscan.py  git status/diff·경로(§11.3)
├─ objects.py   오브젝트 저장소   canon.py 정규 JSON·SHA-256
├─ paths.py     탈출·심링크·대소문자  proc.py 실행·트리 킬·캡처
└─ runner/ec_unittest_runner.py
```

### 4.2 base 오버레이 모델

```
base 실행 트리 = git archive <base_commit>            # 소스는 버그 상태
               + 작업 트리의 동결 폐쇄집합             # 테스트·설정은 신규
               (그 외 경로는 덮어쓰지 않는다)
```

- `editable_paths`(소스)는 오버레이하지 않는다.
- 오버레이 밖 소스 변경 → `Q_BASE_DIRTY`.
- verify는 작업 트리 사본 + 동결 오브젝트 복원(§11.7).
- `git stash`/`checkout`/`worktree add` 금지. `git archive`는 읽기만 [D-12].

### 4.3 흐름

```
qualify: bundle → 스키마 → 명령 정규화 → 계약·경로 → source_clean
        → archive base → 폐쇄집합 오버레이 → 샌드박스 → 4층 판정
freeze : QUALIFIED → 폐쇄집합·인벤토리 확정 → 오브젝트 → 매니페스트
        → 원장(head·anchor) → 저장소 미러
verify : S0 번들·원장·앵커 → S1 툴체인·base → S2 무결성 → S3 경로
        → S4 인벤토리 → S5 우회 → S6 스코프 → S7 실행 → S8 결과 → S9 판정
```

### 4.4 attempt 상태

```
bundle ─qualify→ REJECTED/INCONCLUSIVE(끝)
              └→ QUALIFIED ─freeze→ FROZEN
                       verify: FAIL/INCONCLUSIVE ─▶ round<max ? 수정 대기 : EXHAUSTED
                               PASS ─────────────▶ DONE
```

상태는 원장에서 파생한다(별도 상태 파일 없음). `DONE` 이후 verify는 `PASS`만 재확인하고 라운드를 쓰지 않는다(`already_done`).

### 4.5 결정론

`PYTHONHASHSEED=0`, `TZ=UTC`, `LC_ALL=C.UTF-8`, `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8:replace`, `NO_COLOR=1`, `-B`, pytest `-q --color=no --tb=short`, 배열 정렬(id/경로), 휘발 필드 해시 제외, 경로 NFC(비교) + 원바이트 해시.

---

## 5. 저장소·상태 구조

```
exec-critic/
├── docs/{PLAN.md, ARCHITECTURE.md, SCHEMAS.md}
├── exec_critic/{__init__,__main__,cli,errors,report,canon,model,paths,proc,
│                objects,diffscan,inventory,sandbox,judge,qualify,freeze,
│                verify,bypass,ledger,audit,selftest}.py
├── exec_critic/frameworks/{base,pytest_fw,unittest_fw,json_fw}.py
├── exec_critic/runner/ec_unittest_runner.py
├── bin/{exec-critic, exec-critic.cmd}
├── tests/ · evals/{cases/, FROZEN.json} · reports/
├── .github/workflows/exec-critic.yml
├── .gitignore · README.md
```

```
<repo>/.exec-critic/FROZEN_BUNDLE.json      # 미러(증거, 커밋 가능)
<repo>/.exec-critic/FROZEN_BUNDLE.sha256
<repo>/.exec-critic/runs/<run_id>/{report.json|junit.xml, verdict.json}
<state>/                                   # ★ 권위. 작업 트리 밖
  key                 # 0600, attempt 토큰 HMAC 키 (최초 발급 시 생성)
  ledger.jsonl  head.json  anchor.jsonl  attempts.json  lock
  bundles/<attempt_id>/FROZEN_BUNDLE.json
  objects/<sha[:2]>/<sha>
  runs/<run_id>/{report.json|junit.xml, stdout.txt, stderr.txt, exec_plan.json, verdict.json}
  tokens/<attempt_id>.token
```

`<state>` 기본값: POSIX `$XDG_STATE_HOME/exec-critic/<repo_key>`, Windows `%LOCALAPPDATA%\exec-critic\state\<repo_key>`. `repo_key = sha256(realpath(repo).casefold())[:16]`, `state_dir_id = repo_key`(절대 경로는 매니페스트에 넣지 않는다 — CI 이식성).

**보존 상한 [m5]**: `<state>/runs`와 미러 `runs/`는 attempt당 최근 50개만 유지(오래된 것부터 삭제). 삭제는 `prune` 단계에서만 하고, `head.json`이 가리키는 마지막 run은 지우지 않는다. 라운드 교차 검증은 `runs` 개수가 아니라 **ledger 엔트리**를 정본으로 하되, `runs`가 더 많으면 `E_LEDGER_TRUNCATED`(§13.2).

`.gitignore`: `__pycache__/`, `*.pyc`, `.exec-critic/objects/`, `.exec-critic/runs/`.

---

## 6. 데이터 모델

### 6.1 입력 번들 (`exec-critic.test-bundle/1`)

```json
{
  "schema": "exec-critic.test-bundle/1",
  "issue_id": "CR-142",
  "attempt_id": "CR-142-a1",
  "title": "filter 생략과 빈 리스트 구분",
  "base_commit": "8f3a1c2",
  "framework": "pytest",
  "test_command": ["python", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty", "-q"],
  "frozen_paths": ["tests/test_orders.py"],
  "editable_paths": ["shop/**"],
  "under_test": ["shop/**"],
  "exclude_from_freeze": [{ "path": "shop/pricing_table.py", "reason": "수정 대상 데이터" }],
  "pythonpath": ["src"],
  "pytest_plugins": [],
  "auto_freeze": { "enabled": true, "extra_globs": ["tests/fixtures/**"] },
  "timeout_s": 180,
  "repeat": 1,
  "behavior_contract": {
    "schema": "exec-critic.contract/1",
    "requirement": "filter를 생략하면 전체, 빈 리스트면 0건",
    "excludes": ["음수 limit을 0건으로 취급"],
    "observable": ["return_value"],
    "must_fail_on_base": true,
    "p2p": ["tests/test_orders.py::test_ok"]
  },
  "notes": "버그: filter=[] 가 전체로 처리됨"
}
```

| 필드 | 필수 | 검증 | 위반 |
|---|---|---|---|
| `schema` | ✔ | 정확 일치, 1MiB·깊이 32·배열 10k | `E_SCHEMA`(2) |
| `issue_id` / `attempt_id` | ✔ | `^[A-Za-z0-9._-]{1,64}$` | `E_SCHEMA` |
| `base_commit` | ✔ | `git rev-parse <sha>^{commit}` | `Q_BASE_UNKNOWN`(5) |
| `framework` | ✔ | `pytest`\|`unittest`\|`json` | `Q_BAD_COMMAND`(2) |
| `test_command` | ✔ | argv 배열, §8.1 통합 화이트리스트 | `Q_BAD_COMMAND` |
| `frozen_paths` | ✔ | 비어 있지 않음, 상대·저장소 안·비심링크·테스트 패턴 | `Q_FROZEN_EMPTY`/`Q_PATH_INVALID`/`Q_FROZEN_NOT_TEST` |
| `editable_paths` | ✔ | 비어 있지 않은 glob, 저장소 상대, 폐쇄집합과 겹치면 §9.7 우선순위 | `Q_CONTRACT_INVALID`/`Q_SCOPE_CONFLICT` |
| `under_test` | ✔ | 경로/글롭, **`editable_paths`의 부분집합**, 비어 있지 않음 | `Q_CONTRACT_INVALID` |
| `exclude_from_freeze` | – | 경로+사유. 제외 파일 변경 시 `V_TEST_DEP_CHANGED` | `Q_PATH_INVALID` |
| `pythonpath` | – | 저장소 안 상대 디렉터리만 | `Q_PATH_INVALID` |
| `pytest_plugins` | – | 이름만, `-p`로 주입 | `Q_BAD_COMMAND` |
| `auto_freeze` | – | 기본 enabled | `E_SCHEMA` |
| `timeout_s` | – | 1~3600, 기본 300 | `Q_BAD_COMMAND` |
| `repeat` | – | 1~3, 기본 1 | `Q_BAD_COMMAND` |
| `env` | ✔ 금지 | v1은 받지 않음(있으면 거부) | `Q_BAD_COMMAND` |
| `behavior_contract` | ✔ | 아래 | `Q_CONTRACT_INVALID` |

`env`를 받지 않는 이유: 임의 env가 `sitecustomize`·`CI`·`PYTEST_ADDOPTS` 우회의 통로였다 [PY-11, PY-18]. 경로는 `pythonpath`로만.

#### 6.1.1 행동 계약

| 필드 | 필수 | 규칙 |
|---|---|---|
| `requirement` | ✔ | 5~500자 |
| `observable` | ✔ | 1개 이상, `{return_value, exception, side_effect, stdout, file}` |
| `must_fail_on_base` | ✔ | **true만** |
| `p2p` | – | base에서 passed, verify에서도 passed |
| `excludes` | – | 요구사항이 금지하는 것. 없으면 `W_CONTRACT_NO_EXCLUDES` |
| `notes` | – | 해시 포함 |

`f2p`는 계약에 쓰지 않는다. **base에서 실패한 테스트가 f2p**이며 매니페스트 `expected_tests`로 고정한다.

### 6.2 `FROZEN_BUNDLE.json` (`exec-critic.frozen/1`)

```json
{
  "schema": "exec-critic.frozen/1",
  "tool": { "name": "exec-critic", "version": "1.0.0" },
  "issue_id": "CR-142",
  "attempt_id": "CR-142-a1",
  "created_at": "2026-12-05T02:10:11Z",
  "state_dir_id": "3f9c0a1b7d2e4c68",
  "base": { "commit": "8f3a…b7", "short": "8f3a1c2", "archive_sha256": "…", "source_clean": true },
  "toolchain": { "python": "3.12.16", "implementation": "CPython", "platform": "linux",
                 "pytest": "9.2.0", "pytest_path": "user_site" },
  "test": {
    "framework": "pytest",
    "test_command": ["python", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty", "-q"],
    "exec_plan": {
      "kind": "pytest",
      "argv": ["${PYTHON}", "-B", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty",
               "-q", "--color=no", "--tb=short", "-p", "no:cacheprovider",
               "--rootdir", "${WORK}", "--junitxml", "${RUN}/junit.xml",
               "-p", "exec_critic_guard", "--ec-report", "${RUN}/report.json",
               "--ec-work", "${WORK}", "--ec-nonce-fd", "${NONCE_FD}"],
      "cwd": "${WORK}",
      "timeout_s": 180,
      "pythonpath": ["src"],
      "nonce": "fd"
    },
    "expected_tests": [
      { "id": "tests/test_orders.py::test_none_vs_empty", "expected": "fail_on_base" },
      { "id": "tests/test_orders.py::test_ok", "expected": "pass_on_base" }
    ],
    "repeat": 1
  },
  "frozen_paths": [
    { "path": "tests/test_orders.py", "sha256": "…", "bytes": 4213, "mode": "100644",
      "nlink": 1, "object": "…", "auto": false, "reason": "declared" }
  ],
  "config_closure": [
    { "path": "tests/conftest.py", "sha256": "…", "bytes": 310, "object": "…",
      "reason": "conftest", "auto": true },
    { "path": "helpers/expected.py", "sha256": "…", "bytes": 98, "object": "…",
      "reason": "test_dependency", "auto": true }
  ],
  "config_inventory": {
    "candidates": ["conftest.py", "tests/conftest.py", "pytest.ini", "tests/pytest.ini",
                   "pyproject.toml", "setup.cfg", "tox.ini", "sitecustomize.py",
                   "tests/sitecustomize.py"],
    "present": ["tests/conftest.py", "pyproject.toml"],
    "hashes": { "tests/conftest.py": "sha256:…", "pyproject.toml": "sha256:…" }
  },
  "behavior_contract": { "…": "§6.1.1 그대로" },
  "qualification": {
    "verdict": "QUALIFIED", "run_id": "20261205T021003Z-9f3c1a",
    "junit_path": "runs/20261205T021003Z-9f3c1a/junit.xml", "junit_sha256": "…",
    "exit_code": 1, "counts_source": "junit",
    "counts": { "collected": 2, "passed": 1, "failed": 1, "errors": 0,
                "skipped": 0, "xfailed": 0, "deselected": 0 },
    "failure_tier": "source_exception",
    "evidence_ids": ["tests/test_orders.py::test_none_vs_empty"]
  },
  "policies": { "max_rounds": 5, "timeout_s": 180, "bypass_allowlist_sha256": "…",
                "allow_oserror": false },
  "bundle_digest": "sha256:…",
  "attempt_token_sha256": "…",
  "ledger_head": "sha256:…",
  "anchor_head": "sha256:…",
  "bundle_sha256": "sha256:…"
}
```

필수 필드(G장): `schema`, `attempt_id`, `issue_id`, `base.commit`, `toolchain`, `test.test_command`, `test.framework`, `test.expected_tests[]`, `frozen_paths[]`+`config_closure[]`(`path`·`sha256`·`bytes`), `config_inventory`, `behavior_contract`, `qualification`, `bundle_digest`, `attempt_token_sha256`, `ledger_head`, `anchor_head`, `bundle_sha256`, `tool.version`.

`config_closure[]`의 `reason`은 `conftest`·`test_dependency`·`runtime_module`·`pytest_config`·`site_hook` 중 하나다 — `runtime_module`은 자격 심사 런이 실제로 로드한 저장소 모듈(§11.8)이며, `under_test`만 제외한다. `bundle_digest`는 `qualify.bundle_digest(bundle)`(정규화 번들의 해시)로, `verify --bundle`의 권위 대조에 쓴다. 누락 `E_SCHEMA`(2), 불일치 `E_BUNDLE_TAMPERED`(8).

`exec_plan`의 경로는 **플레이스홀더**(`${PYTHON}`, `${WORK}`, `${RUN}`, `${SANDBOX}`, `${RUNNER}`, `${NONCE_FD}`, `${NONCE_HANDLE}`)로만 저장하고 실행 시점에 렌더한다 [M8]. 렌더 결과는 `<run>/exec_plan.json`에 남기고 verdict에 해시를 넣는다.

### 6.3 실행 리포트 (`exec-critic.report/1`, unittest 러너)

```json
{
  "schema": "exec-critic.report/1", "nonce": "9f2c…", "nonce_source": "handle",
  "framework": "unittest", "started_at": "…", "duration_ms": 184, "exit_code": 1,
  "python": { "version": "3.12.16", "implementation": "CPython", "platform": "win32" },
  "summary": { "collected": 2, "passed": 1, "failed": 0, "errors": 1,
               "skipped": 0, "xfailed": 0, "xpassed": 0, "deselected": 0 },
  "collection_errors": [],
  "modules": {
    "test_u": { "path": "tests/test_u.py", "sha256": "…" },
    "shop": { "path": "src/shop/__init__.py", "sha256": "…" },
    "shop.orders": { "path": "src/shop/orders.py", "sha256": "…" }
  },
  "tests": [
    { "id": "test_u.T.test_x", "file": "test_u.py", "outcome": "errored", "phase": "test",
      "exc_type": "NameError", "exc_mro": ["NameError", "Exception", "BaseException"],
      "message": "boom", "duration_ms": 1,
      "frames": [{"file": "test_u.py", "line": 6, "function": "test_x", "owner": "test"}],
      "frame_owner": "test", "captured_tail": "…" }
  ],
  "runner": { "version": "1", "errors": [], "truncated": false }
}
```

`modules`는 **모듈 해석표**다: 실행 프로세스의 `sys.modules` 중 `__file__`이 `WORK` 안인 것의 `{모듈명: {path, sha256}}`. 가드(pytest)와 러너(unittest) 모두 채우며, verify S8의 `V_TEST_SUBSTITUTED` 판정 근거다(§11.8). 리포터 버전은 `2`다.

`frames[].owner ∈ {test, source, other}`는 동결 경로·`editable_paths` 대조로 채운다. `frame_owner`는 최심 프레임 소유자다. 러너가 채우지 않는 경우(가드 리포트)에는 판정기가 동결·`editable_paths` 집합으로 채운다 — 판정 기준은 같다.

### 6.4 verify 결과 (`exec-critic.verify/1`)

```json
{
  "schema": "exec-critic.verify/1", "attempt_id": "CR-142-a1",
  "bundle_sha256": "sha256:…", "round": 3, "max_rounds": 5, "rounds_remaining": 2,
  "verdict": "FAIL", "exit_code": 1,
  "checks": [ {"id":"S2","name":"frozen_integrity","status":"pass"},
              {"id":"S5","name":"bypass_scan","status":"fail",
               "findings":[{"rule":"B012","severity":"block","file":"tests/conftest.py",
                            "line":14,"message":"pytest_runtest_setup에서 pytest.skip"}]} ],
  "reasons": ["V_TEST_FAILED"],
  "assurance": {
    "isolation_layers": ["archive","copy","pyc_excluded","env_whitelist",
                          "timeout_tree_kill","original_tree_hash","junit","nonce"],
    "network": "advisory", "toolchain_match": true,
    "report_integrity": "junit",
    "nonce_source": "path", "in_process_forgery": "possible",
    "anchor": "state_dir", "external_anchor": false,
    "pytest_plugins": [], "usersite_exposed": false
  },
  "run_id": "…", "junit_path": "…", "patch_sha256": "…", "exec_plan_sha256": "…"
}
```

### 6.5 원장 엔트리 (`exec-critic.ledger/1`)

```json
{
  "schema": "exec-critic.ledger/1", "seq": 7, "ts": "…",
  "attempt_id": "CR-142-a1", "issue_id": "CR-142",
  "kind": "verify", "outcome": "FAIL", "code": "V_TEST_FAILED",
  "round": 3, "max_rounds": 5,
  "bundle_sha256": "…", "patch_sha256": "…", "junit_sha256": "…",
  "prev": "sha256:…", "entry_sha256": "sha256:…"
}
```

`kind ∈ {issue, freeze, verify, anchor}`. `entry_sha256 = sha256(canonical(entry − entry_sha256))`.

### 6.6 정규 JSON·해시 (단일 정본) [M5]

```
canonical_json(obj) = json.dumps(obj, sort_keys=True, separators=(",",":"),
                                 ensure_ascii=False, allow_nan=False).encode("utf-8")
strip_volatile(m)   = m에서 created_at, tool.version, run_id, duration_ms, started_at 제거
bundle_sha256       = "sha256:" + sha256(canonical_json(strip_volatile(manifest_without_bundle_sha256)))
```

- `created_at`·`tool.version`은 **해시 대상이 아니다**. 따라서 `freeze`를 두 번 돌려도 해시가 같다(멱등).
- 그 필드의 변조는 해시가 아니라 **원장·앵커**가 감시한다(§13).
- 파일 내용은 **원바이트**(개행 정규화 금지 [B-08]). 경로 문자열만 NFC.

---

## 7. 격리 실행기

### 7.1 레이아웃

```
<base>/ec-<run_id>/{work/, home/, tmp/, run/, artifacts/}
```

`--sandbox-root`, `--keep`. 정리 실패는 경고 후 계속(Windows 열린 핸들 `onerror` 재시도). **사용자 원본은 절대 삭제하지 않는다** [I-04].

### 7.2 복사 규칙

| 모드 | 언제 | 규칙 |
|---|---|---|
| `archive` | qualify, `--patch` verify | `git archive <base>` → `tarfile` 추출(사용자 트리 무변경 [D-12]) |
| `tree` | 기본 verify | `copytree(symlinks=False, ignore=…)` |

- 제외: `.git/`, `.exec-critic/`, **`__pycache__/`, `*.pyc`, `*.pyo`** [PY-19], `.pytest_cache/`, `.mypy_cache/`, `.tox/`, `.venv/`, `venv/`, `node_modules/`.
- **심링크**: `symlinks=False`로 대상 내용 복사 + 복사 후 `work/` 전체 링크 0건 검사. `realpath`가 저장소 밖이면 `Q_SYMLINK`/`V_SYMLINK` [B-02]. 기본 거부.
- **하드링크**: `st_nlink > 1` → `W_HARDLINK`, `nlink`를 매니페스트에 기록(verify에서 증가 시 `V_FROZEN_MODIFIED`).
- **특수 파일**(FIFO·장치): `Q_PATH_INVALID`.
- tar: `..`·절대·드라이브 멤버 거부(3.12 `filter="data"`, 3.10 수동). `archive_sha256` 기록.
- 상한: 파일 8MiB(`W_LARGE_FILE`), 총 512MiB(`E_SANDBOX`).

### 7.3 환경변수 [M3]

**상속 화이트리스트**: `PATH`, `LANG`, `LC_ALL`, `TZ`, (Windows) `SYSTEMROOT`·`SYSTEMDRIVE`·`WINDIR`·`COMSPEC`·`PATHEXT`·`NUMBER_OF_PROCESSORS`·`PROCESSOR_ARCHITECTURE`, (POSIX) `USER`(선택).

**하네스 고정**: `HOME`/`USERPROFILE`/`APPDATA`/`LOCALAPPDATA` → `<sandbox>/home`; `TMPDIR`/`TEMP`/`TMP` → `<sandbox>/tmp`; `PYTHONHASHSEED=0`; `PYTHONDONTWRITEBYTECODE=1`; `PYTHONUTF8=1`; `PYTHONIOENCODING=utf-8:replace`; `NO_COLOR=1`; `TZ=UTC`; `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`; `EXEC_CRITIC_RUN_ID`.

**금지·제거**: `PYTHONPATH`(아래 예외만), `PYTHONHOME`, `PYTHONSTARTUP`, `PYTHONINSPECT`, `PYTHONWARNINGS`, `PYTEST_ADDOPTS`, `PYTEST_PLUGINS`, `CI`, `GITHUB_ACTIONS`, `LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_INSERT_LIBRARIES`, `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`(`no_proxy=*`), `GIT_*`, `PIP_*`, 클라우드 자격증명, `EXEC_CRITIC_*`(예약).

**`-s`·`PYTHONNOUSERSITE`는 쓰지 않는다** [M3]. `HOME` 재지정만으로 사용자 site·`usercustomize`가 사라진다(실측: 재지정 시 user base가 `<sandbox>/home/.local`로 이동). 그런데 이 환경의 pytest는 원래 user site(`~/.local/lib/python3.12/site-packages`)에 있으므로 **그대로 두면 pytest가 사라진다**(실측: `No module named pytest`, rc 1).

그래서 **툴체인 프로브**를 둔다.

1. 샌드박스 env로 `python -c "import pytest,sys;print(pytest.__version__)"` 실행.
2. 실패하면 **원래 env**로 pytest 위치를 프로브: `python -c "import pytest,os;print(pytest.__file__)"` → site-packages 디렉터리.
3. 그 디렉터리가 인터프리터 prefix 밖(user site·venv)이면 **그 한 디렉터리만** `PYTHONPATH`에 넣고 `assurance.usersite_exposed=true` + `W_USERSITE_EXPOSED`를 단다. 저장소 경로는 절대 넣지 않는다(저장소 `sitecustomize`가 살아나는 경로 [PY-18]).
4. 하네스 소유 **가드 플러그인 디렉터리**는 `${SANDBOX}/runner`다(하네스의 `exec_critic/runner`에서 복사, 저장소 밖). 이 디렉터리를 항상 `PYTHONPATH`에 넣는다. 사용자 site 경로와 합쳐 `PYTHONPATH` 항목은 **최대 2개**다.
5. 프로브가 `pytest>=7`을 확인한다(`-o pythonpath=` 요구 [s2]). 미만이면 `E_TOOLCHAIN`(9).
6. 둘 다 실패하면 `Q_TOOLCHAIN_MISSING`(9).

`toolchain.pytest`·`pytest_path`(`prefix|user_site|venv`)를 동결하고, verify에서 버전·경로 종류가 달라지면 `E_TOOLCHAIN`(9).

### 7.4 실행 형태 [M8]

- `argv = [sys.executable, "-B", ...]`, `shell=False`, 문자열 명령 조립 금지.
- `cwd=${WORK}` 렌더, `stdin=DEVNULL`.
- `-I`/`-E`/`-S` 금지(`-I`는 `import tests`를, `-S`는 pytest를 깬다). `-B`만.
- 플레이스홀더 렌더: `${PYTHON}`=`sys.executable`, `${WORK}`=`<sandbox>/work`, `${RUN}`=`<sandbox>/run`, `${SANDBOX}`=`<sandbox>`. 렌더 결과를 `<run>/exec_plan.json`에 저장, `exec_plan_sha256`을 verdict에 기록.
- 러너는 `work/` 밖 절대 경로로 실행. 러너는 자기 디렉터리를 `sys.path`에서 제거하고 cwd를 `sys.path[0]`에 넣는다(저장소 `unittest.py` 섀도잉 방지). `sys.dont_write_bytecode=True`.

### 7.5 nonce·리포트 경로 [M10]

| 플랫폼/방식 | 전달 | `nonce_source` |
|---|---|---|
| POSIX | `pass_fds` 파이프, `--ec-nonce-fd N`, 테스트 import 전에 읽고 닫음 | `fd` |
| Windows | 같은 파이프의 상속 핸들(`msvcrt.get_osfhandle`) + `--ec-nonce-handle N` | `handle` |
| 폴백 | nonce를 **리포트 디렉터리 이름**에 넣는다: `<run>/r-<nonce>/report.json`, 경로는 argv로만 | `path` |

**모드 결정은 한 곳에서만**(`sandbox.nonce_mode()`): `os.name=="posix"` → `fd`, 그 밖 → `handle`. `build_plan(nonce=...)`이 플랜 토큰(`--ec-nonce-fd`/`--ec-nonce-handle`)을, `nonce_delivery(mode=...)`이 같은 이름의 argv를 만들며, 렌더된 argv에 값 없는 nonce 플래그가 남으면 안 된다 [M-2]. `handle` 분기의 가드/러너는 POSIX에서 descriptor 번호로, Windows에서 `msvcrt.open_osfhandle`로 같은 값을 읽는다 — 그래서 `handle` 배선이 비-Windows CI에서도 실행 검증된다.

- 폴백이면 `assurance.in_process_forgery="possible"` + `W_REPORT_FORGERY_RISK`를 **항상** 출력한다(테스트가 `sys.argv`를 읽을 수 있으므로).
- **pytest도 하네스 소유 가드 플러그인이 리포트를 쓴다** [N3]. junit 경로는 테스트 프로세스가 `config.option.junitxml`로 읽을 수 있고, 가짜 junit를 쓰고 `os._exit(0)`하면 junit만으로는 통과로 보인다(junit 부재·파손·기대 ID 부재는 여전히 거부 사유다 [PY-13, B-09]).
  - `exec_critic_guard.py`(하네스 소유, 실행 시 `${SANDBOX}/runner`로 복사, `-p exec_critic_guard`)를 주입한다. `pytest_addoption`으로 하네스 전용 `--ec-report PATH`·`--ec-nonce-fd N`(또는 `--ec-nonce-handle N`)를 받는다.
  - `pytest_runtest_logreport`로 테스트별 `phase`·`outcome`·`exc_type`·`exc_mro`·`frames[]`를 모으고, `pytest_sessionfinish`에서 `<run>/report.json`(§6.3 스키마, `framework:"pytest"`)을 `report.json.tmp` → `os.replace`로 쓴다.
  - 판정 L3는 **가드 리포트**다. junit은 교차 증거로만 쓴다. 가드 리포트가 없으면 junit가 있어도 `Q_NO_REPORT`/`V_NO_REPORT`(6)다(위조 시도로 본다). 수집 목록만 `--collect-only -q` 별도 실행으로 얻는다(§8.2).
  - 테스트가 `sys.argv`를 읽어 `--ec-*`를 찾는 시도는 `B025`가 잡는다.
- 리포트는 `report.json.tmp` → `os.replace` 원자 교체. 하네스는 파일을 미리 만들지 않는다.
- `B016`(문자열) + `B025`(`sys.argv`/`os.environ`에서 `EXEC_CRITIC`·nonce·report 탐색)로 위조 시도를 잡는다.

### 7.6 타임아웃·프로세스 트리

| 플랫폼 | 실행 | 종료 |
|---|---|---|
| POSIX | `Popen(start_new_session=True)` | `killpg(SIGTERM)` → 3초 → `SIGKILL` |
| Windows | `Popen(creationflags=CREATE_NEW_PROCESS_GROUP)` | `terminate()` → 3초 → `taskkill /F /T /PID` |

`subprocess.run(timeout=)`은 손자 프로세스가 살아남는다 [B-04]. 킬 후 `wait()`/`communicate()`로 회수해 잔존 0을 확인한다. 타임아웃·음수 rc는 `INCONCLUSIVE`(6), 라운드 소비. `timeout_s`는 동결 값, verify는 줄이기만 가능.

### 7.7 출력

바이트로 받아 `utf-8, errors="replace"` [B-06]. stdout/stderr 각 4MiB, 원본 `<run>/*.txt`, 콘솔 마지막 40줄. 잘림 시 `W_OUTPUT_TRUNCATED` + junit/리포트가 있으면 그것으로 판정, 없으면 `INCONCLUSIVE`.

### 7.8 무결성

| 감시 | 위반 |
|---|---|
| 원본 저장소 트리 전/후 | `E_ORIGINAL_MUTATED`(9) |
| 사본 전/후 동결 파일 | `V_FROZEN_MODIFIED_DURING_RUN`(7) |
| 번들·오브젝트 | `E_BUNDLE_TAMPERED`(8) |
| 원장·head·앵커 | `E_LEDGER_TAMPERED`/`E_LEDGER_TRUNCATED`/`E_ANCHOR_MISMATCH`(8) |

네트워크 차단은 프록시·env 수준(`assurance.network="advisory"`).

---

## 8. 프레임워크 어댑터와 판정 4층

### 8.1 통합 명령 화이트리스트 [M13]

`test_command`는 argv 배열이며 다음만 허용한다.

- `-o pythonpath=`는 pytest ≥7 옵션이다. 툴체인 프로브가 `pytest>=7`을 확인하고 미만이면 `E_TOOLCHAIN`(9) [s2].

| 프레임워크 | 허용 |
|---|---|
| `pytest` | `[python, -m, pytest, <경로/ID...>, (-q\|-v)?, (-x)?]` |
| `unittest` | `[python, -m, unittest, <이름...>]` / `[..., discover, -s DIR, (-p PAT)?, (-t TOP)?]` |
| `json` | `[python, <스크립트>, <인자...>]` |

**금지 플래그(공통)**: `-k`, `--deselect`, `--ignore`, `--ignore-glob`, `-p`, `--override-ini`, `-c`, `--rootdir`, `--junitxml`, `--collect-only`, `--maxfail`, `--lf`, `--ff`, `--sw`, `-W`, `--durations`, `-n`, `--dist`, `--import-mode`, `--confcutdir`, `--noconftest`.
**금지 토큰**: 셸 메타문자, `..`, 절대 경로(저장소 밖), `~`, env 확장.
`-v`/`-q`는 정규화, `python`/`python3`은 `sys.executable`로 치환(사실을 `exec_plan`에 기록). `--junitxml`·`--collect-only`·`--rootdir`·`-p no:cacheprovider`는 **하네스 소유**다.

### 8.2 pytest 어댑터

```
${PYTHON} -B -m pytest <args> -q --color=no --tb=short
  -p no:cacheprovider --rootdir ${WORK} --junitxml ${RUN}/junit.xml
  -p exec_critic_guard --ec-report ${RUN}/report.json
  (--ec-nonce-fd ${NONCE_FD} | --ec-nonce-handle ${NONCE_HANDLE})
  [-o pythonpath=<p1:...> ...] [-p <plugin> ...]
```

- **가드 플러그인은 정본 실행 계획에 반드시 들어간다** [N3′]. 이것이 없으면 pytest 번들은 전부 `Q_NO_REPORT`가 되므로, 배선은 선택이 아니라 계약이다. `nonce` 필드는 `fd`(POSIX)/`handle`(Windows)이고, 플러그인 폴더는 `${SANDBOX}/runner`가 `PYTHONPATH`로 노출된다.
- **수집 보조 실행은 리포트를 쓰지 않는다** [N3′]: 같은 argv에 `--collect-only -q`를 붙이되 `--ec-report`를 넘기지 않는다(가드가 `--ec-report` 없으면 리포트를 쓰지 않게 구현). 그래야 수집 실행이 정본 리포트를 덮어쓰지 않는다.
- 수집 목록: 위 보조 실행의 `::` 포함 줄만 ID로 채택 [B-16]. 이 목록이 **정본**이다 [M1].
- 콘솔 스크립트 `pytest` 금지, **`python -m pytest`** [B-07].
- `--continue-on-collection-errors` 금지.
- `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` [B-19].

### 8.3 unittest 어댑터 (러너)

```
${PYTHON} -B <bundle>/runner/ec_unittest_runner.py
  --report ${RUN}/report.json (--nonce-fd N | --nonce-handle N | --nonce-path)
  [--path <repo 상대>...] -- <이름...> | discover -s DIR [-p PAT] [-t TOP]
```

러너는 `unittest`를 먼저 import하고, `_FailedTest`를 `collection_errors`로 분리하며 [UT-04], 테스트별 `outcome`·`phase`·`exc_type`·`exc_mro`·`frames[]`·`frame_owner`·`captured_tail`을 기록한다. exit 0/1/2/3/4는 참고용이며 판정은 카운트·ID로 한다.

### 8.4 json 어댑터

`$EXEC_CRITIC_REPORT_PATH`에 §6.3 스키마를 쓰게 한다. 엄격 검증, `assurance.report_integrity="self_reported"`, `W_BYO_JSON`.

### 8.5 ID 정규화·junit 대응 [M1, M2, m6]

- **정본은 collect-only 출력**: `tests/test_orders.py::test_none_vs_empty`, 파라미터 포함.
- junit `<testcase>`에는 **`file`·`type` 속성이 없다**(실측: `classname`·`name`·`time`만, `<failure message="...">`). 그래서 id는 collect-only, 예외 타입은 `message` 접두로 얻는다(§9.4). 테스트 픽스처에 **`type` 없는 junit XML**을 넣어 이 회귀를 고정한다 [M2].
- 대응: `name`(+`[param]`)으로 우선 매칭하고, 같은 이름이 여러 모듈에 있으면 `classname`(점 표기 모듈)으로 타이브레이크. 그래도 모호하면 `V_ID_UNMATCHED`(7).
- `<failure>` → `failed`, `<error>` → `errored`, `<skipped>` → `skipped`(xfail 포함), 자식 없음 → `passed`.
- **xfail은 junit에서 skipped**다 [PY-12]. 판정은 skip과 동일(불인정). 메시지에 `xfailed`를 쓰려면 stdout 카운트를 참고만 한다 [m6].

### 8.6 판정 4층

```
L1 rc     : 참고·교차용 (단독 근거 금지)
L2 counts : stdout 카운트 (교차용)
L3 tests  : **가드 리포트(unittest 러너·pytest exec_critic_guard)·`report.json`**의 테스트 단위 결과 + 프레임. junit은 **교차 증거**로만 쓴다 [N3′]
L4 ids    : expected_tests[] 전원 존재·전원 passed (pytest는 collect-only 목록을 정본으로 대응)
```

| 규칙 | 내용 |
|---|---|
| J1 | L3 없음 → 판정 불가(rc 0이어도 통과 불가) [PY-13, B-09] |
| J2 | L1이 2·3·4·5·음수·타임아웃 → 비-실패 [PY-06, PY-08, B-21] |
| J3 | `error`가 **fixture/collection 성격**(phase≠test, 또는 `frame_owner`가 `test`/`unknown`)이면 거부 [PY-05, B-17]; `phase=test ∧ frame_owner=source`인 errored는 실패로 인정 [PY-02] |
| J4 | `deselected > 0` → 거부 [PY-09, B-10] |
| J5 | required ID의 `skipped` → 거부, 비-required skip은 `W_FROZEN_SKIP` [M11] |
| J6 | L3·L2의 passed/failed/errors 불일치 → `W_COUNT_MISMATCH`(판정은 L3) |
| J7 | L4 누락 → `Q_TARGET_MISSING`/`V_TEST_MISSING` |
| J8 | 여분 테스트 허용, 증거 불인정(`W_EXTRA_TESTS`) |

**pytest 종료 코드 표 정정** [M4]:

| rc | 의미 |
|---:|---|
| 0 | 전부 통과(또는 skip/xfail만) |
| 1 | 테스트 실패 |
| 2 | 중단 — **수집 오류**·Ctrl-C (`Interrupted: N error during collection`) [PY-06, PY-07] |
| 3 | pytest 내부 오류 |
| 4 | 사용법 오류 |
| 5 | 수집 0건·전부 deselect [PY-08, PY-09] |

**unittest**: `Ran (\d+) tests?`가 0이면 rc와 무관하게 거부(3.12 rc 5, 3.10/3.11은 rc 0 보고 — ⚠️ 확인 불가) [UT-02]. `FAILED (failures=N)`과 `FAILED (errors=N)`를 구분한다 [UT-01, UT-03].

---

## 9. 자격 심사 (qualify)

### 9.1 "깨끗한 실패"

```
required_ids  = {expected_tests.id | expected=="fail_on_base"} ∪ p2p
exec_ok(R)    ≡ L3 존재 ∧ 스키마·nonce 일치 ∧ python major.minor 일치
                ∧ ¬timed_out ∧ runner.errors == ∅
collected(R)  ≡ summary.collected > 0 ∧ collection_errors == ∅ ∧ deselected == 0
ASSERTION_TIER = {AssertionError, Failed, OutcomeException}      # MRO 이름 기준 [N1]
exc_class(t)  ≡ t.exc_type(러너·가드 리포트) 또는 junit message 접두 추정. 불명이면 None
legit(t)      ≡ t.phase == "test" ∧ (
                  (t.outcome == "failed"   ∧ exc_class(t) ∈ ASSERTION_TIER)
                  ∨ (t.outcome ∈ {"failed","errored"} ∧ t.frame_owner == "source"
                     ∧ exc_class(t) ∉ ENV_ERROR_TYPES)
                )
clean(R)      ≡ exec_ok ∧ collected ∧ ∃ t ∈ required_ids: legit(t)
                ∧ fixture/collection 성격의 error == 0
                ∧ required_ids의 skipped == 0
                ∧ fail_on_base가 전부 실제로 실패
qualify       ≡ clean ∧ 계약 유효 ∧ 경로·폐쇄집합 유효 ∧ source_clean
```

- `unittest`는 `AssertionError`가 아닌 예외를 **`errors`로** 센다(실측 [UT-03]). 그래서 "errors>0이면 무조건 거부"가 아니라 **성격으로** 나눈다: fixture/collection 성격 → 거부, `phase=test ∧ frame_owner=source` → 정당한 소스 버그.
- **프레임 소유자**가 `test`인 비-단언 예외는 테스트 코드 자체의 버그다(`Q_TEST_CODE_ERROR`) [C3]. `AssertionError`는 테스트 본문에 있어도 정상이다(단언은 테스트의 일).
- **pytest는 테스트 본문의 모든 예외를 `failed`로 센다**(소스 `TypeError`도 `1 failed` [PY-02]). `errored`는 fixture·collection에서만 나온다. 그래서 `legit`은 `errored`만 보지 않고 `failed ∧ frame_owner==source`도 정당한 소스 실패로 인정한다 [N1].
- `pytest.fail("…")`는 junit message가 `Failed: …`, `pytest.raises` 미발생은 `Failed: DID NOT RAISE …`이고 `type` 속성이 없다. `Failed`·`OutcomeException`을 `ASSERTION_TIER`에 넣어 표준 단언 관용구를 자격 통과로 인정한다 [N1].
- `exc_class`가 `None`(불명)이면 `frame_owner`로만 보조 판정하고, 그것도 `unknown`이면 `Q_UNCLASSIFIED_FAILURE`다.
- 판정의 최종 표는 §9.4다.
- 동결 파일에 섞인 **플랫폼 skip**(`skipIf(os.name!="nt")` 등)은 required가 아니면 허용하고 `W_FROZEN_SKIP`만 단다 [M11]. required가 skip이면 거부.
- "의미 있는가"의 최소 기준은 **실패 ≥1 + 오류 0 + required skip 0 + 기대 ID 전원 실행**이며, 그 이상은 기계가 판정하지 못한다(§3.3).

### 9.2 판정 순서

| # | 검사 | 코드 | exit |
|---:|---|---|---:|
| 1 | 스키마(1MiB·깊이 32) | `E_SCHEMA` | 2 |
| 2 | 명령·프레임워크 화이트리스트 | `Q_BAD_COMMAND` | 2 |
| 3 | base 해석 | `Q_BASE_UNKNOWN` | 5 |
| 4 | 계약 | `Q_CONTRACT_INVALID` | 5 |
| 5 | 경로·폐쇄집합·스코프 충돌 | `Q_FROZEN_EMPTY`/`Q_FROZEN_NOT_TEST`/`Q_PATH_INVALID`/`Q_SYMLINK`/`Q_SCOPE_CONFLICT` | 5 |
| 6 | source_clean | `Q_BASE_DIRTY` | 5 |
| 7 | 샌드박스·툴체인 | `E_SANDBOX`/`Q_TOOLCHAIN_MISSING` | 9 |
| 8 | 실행·리포트 | `Q_TIMEOUT`/`Q_NO_REPORT`/`Q_REPORT_INVALID`/`Q_INCONCLUSIVE` | 6 |
| 9 | 수집 | `Q_COLLECTION_ERROR`(`Q_SYNTAX`/`Q_IMPORT`) | 5 |
| 10 | 0건·전부 deselect | `Q_NO_TESTS` | 5 |
| 11 | required 전부 skip | `Q_ALL_SKIPPED` | 5 |
| 12 | fixture·불명 error가 **다른 실패와 섞임** | `Q_TEST_ERROR` | 5 |
| 13 | 전부 통과 | `Q_BASE_PASS` | 5 |
| 14 | 최심 프레임=테스트 | `Q_TEST_CODE_ERROR` | 5 |
| 15 | 전부 fixture | `Q_FIXTURE_ERROR` | 5 |
| 16 | 전부 환경 오류 | `Q_ENV_ERROR` | 5 |
| 17 | 프레임 불명 | `Q_UNCLASSIFIED_FAILURE` | 5 |
| 18 | 기대 ID 누락 | `Q_TARGET_MISSING` | 5 |
| 19 | 반복 불일치 | `Q_FLAKY` | 5 |
| 20 | 통과 | **QUALIFIED** | 0 |

### 9.3 거부 사유 (실측)

| 코드 | 잡는 것 | 근거 |
|---|---|---|
| `Q_BASE_PASS` | 이미 통과 | [PY-01] |
| `Q_NO_TESTS` | 0건·deselect | [PY-08, PY-09, UT-02] |
| `Q_COLLECTION_ERROR` / `Q_SYNTAX` / `Q_IMPORT` | `_FailedTest`, rc 2, `Interrupted` | [PY-06, PY-07, UT-04] |
| `Q_ALL_SKIPPED` | required 전부 skip | [PY-10~12] |
| `Q_TEST_ERROR` | fixture·불명 성격의 error가 **다른 실패와 섞여** 있음(전부 fixture면 `Q_FIXTURE_ERROR`) | [PY-05, B-17] |
| `Q_TEST_CODE_ERROR` | 최심 프레임=테스트 (`NameError`·`UnboundLocalError` 포함) | [C3, PY-04, UT-03] |
| `Q_FIXTURE_ERROR` | 실패가 전부 fixture | [PY-05] |
| `Q_ENV_ERROR` | 전부 ENOENT·권한·네트워크 | §9.5 |
| `Q_UNCLASSIFIED_FAILURE` | 프레임 파싱 불가 | fail-closed |
| `Q_TIMEOUT` / 음수 rc | 무한 루프·SIGKILL | [B-20, B-21] |
| `Q_NO_REPORT` / `Q_REPORT_INVALID` | junit 없음·nonce 불일치 | [PY-13, B-09] |
| `Q_TARGET_MISSING` | 기대 ID 부재 | [B-04, B-10] |
| `Q_FLAKY` | 회차별 다름 | §9.6 |
| `Q_CONTRACT_INVALID` | `must_fail_on_base=false`, p2p 실패 | [G-03] |
| `Q_FROZEN_EMPTY` / `Q_FROZEN_NOT_TEST` | 동결 없음/소스 선언 | §9.8 |
| `Q_SCOPE_CONFLICT` | 테스트 의존이 `editable_paths` 안 | [C4] |
| `Q_PATH_INVALID` / `Q_SYMLINK` | 탈출·절대·심링크 | [B-02, B-22] |
| `Q_BASE_DIRTY` | base와 다른 소스 | §9.9 |
| `Q_BAD_COMMAND` | 금지 플래그·셸·env | [B-10, B-13, M13] |
| `Q_TOOLCHAIN_MISSING` | pytest 없음·버전 불일치 | [M3, D-01] |

### 9.4 실패 출처 판정 (`frame_owner`) [C3, M2]

junit에는 `type` 속성이 없다. 두 신호를 쓴다.

1. **예외 타입 추정**
   - `message` 접두 `^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit)):` → 그 이름.
   - `message`가 `assert`로 시작·`AssertionError` 포함 → `AssertionError`.
   - `failed on setup with "RuntimeError: …"` → `phase="fixture"`.
   - 러너는 `exc_type`·`exc_mro`를 직접 준다.
2. **최심 프레임 소유자**
   - junit 본문의 `경로:줄:` 목록에서 **마지막** 프레임 파일.
   - 동결 경로 → `owner="test"`, `editable_paths` → `owner="source"`, 그 밖 → `owner="other"`.
   - 러너는 `frames[]`·`frame_owner`를 직접 준다.
   - 파싱 불가 → `unknown`.

| 타입(MRO 이름) | 소유자 | 판정 |
|---|---|---|
| `ASSERTION_TIER` = `AssertionError`·`Failed`·`OutcomeException` | `test`/`source`/`other` | **자격 통과**(`assertion`) — 단언은 테스트의 일 [N1] |
| `TypeError`·`KeyError`·`AttributeError`·`ValueError`·`RuntimeError`·`IndexError` | `source` | **자격 통과**(`source_exception`, 계약 `observable`에 `exception` 필요) |
| `NameError`·`UnboundLocalError` | `test` | `Q_TEST_CODE_ERROR` [C3, PY-04, UT-03] |
| 어떤 타입이든 | `test` (ASSERTION_TIER 제외) | `Q_TEST_CODE_ERROR` |
| `ENV_ERROR_TYPES` | 어디든 | `Q_ENV_ERROR`(기본), `--allow-oserror` 예외 |
| — | `unknown` | `Q_UNCLASSIFIED_FAILURE` |

`exc_class` 추정은 `message` 접두 `^(…Error|Exception|Interrupt|Exit):` → 그 이름, `assert` 시작·`AssertionError` 포함 → `AssertionError`, `failed on setup with "…"` → `phase=fixture`다. `Failed:`·`DID NOT RAISE` 접두는 **pytest 전용**이다(pytest junit의 표준 단언 관용구에만 적용, 다른 프레임워크의 `Failed`를 오인하지 않는다) [t3].

`ENV_ERROR_TYPES = {ImportError, ModuleNotFoundError, SyntaxError, IndentationError, SystemExit, KeyboardInterrupt, MemoryError, PermissionError, FileNotFoundError, IsADirectoryError, NotADirectoryError, ConnectionError, TimeoutError, OSError}`

`source_exception` 등급은 verify에서 **같은 예외 타입**이 나와야 통과 인정(§11.8).

### 9.5 flaky

`repeat` 1~3, 2회 이상이면 매회 `clean` + 실패 ID·예외 타입 동일. 다르면 `Q_FLAKY`. `PYTHONHASHSEED=0`·`TZ=UTC`로 흔한 비결정성만 줄인다.

### 9.6 계약 검증

`must_fail_on_base is True`, `observable` 부분집합·비어 있지 않음, `p2p`가 base에서 passed, `fail_on_base` ≥ 1, `requirement` 5~500자.

### 9.7 경로·스코프 검증 [C4]

| 규칙 | 내용 |
|---|---|
| 상대·저장소 안 | `PurePosixPath`, `/`·드라이브·`..` 금지, `realpath`+`commonpath` |
| 심링크 | 구성 요소 중 링크면 거부 |
| 테스트 패턴 | `**/test_*.py`, `**/*_test.py`, `**/tests/**`, `**/conftest.py` — **선언된 `frozen_paths`에만** 적용 |
| 자동 동결 파일 | 테스트 패턴 요구 없음(`test_dependency`는 어디에 있어도 동결) |
| `editable_paths` 겹침 | 아래 우선순위 표 |
| 중복 | NFC 후 중복·대소문자 충돌 거부 |
| 크기 | 4MiB 초과 `Q_FROZEN_TOO_LARGE` |

**`under_test` 기준 폐쇄집합 우선순위 표 [N2, N2′]**

```
bundle.under_test[]  : 필수, 경로/글롭, editable_paths의 부분집합
                       (수정 에이전트가 고칠 수 있는 "코드 언더 테스트")
test_closure         = 테스트가 (전이) import하는 저장소 로컬 모듈 전체
closure              = test_closure − under_test          # 헬퍼·fixture·설정
closure ∩ ¬editable  → 동결(reason="test_dependency") — tests/ 밖이어도 동결 [C4]
closure ∩ editable   → Q_SCOPE_CONFLICT (파일 목록을 출력한다)
under_test ⊄ editable → Q_CONTRACT_INVALID
under_test 원소 중 비테스트 importer가 0인 것 → W_SUSPECT_UNDER_TEST (경고만, `__init__.py` 제외)
```

| 상황 | 처리 |
|---|---|
| `closure`(테스트 전용 헬퍼·fixture)가 `editable_paths` **밖** | 동결(`reason="test_dependency"`) [C4] |
| `closure`가 `editable_paths` **안** | `Q_SCOPE_CONFLICT`(기본 거부). 테스트 전용 헬퍼를 수정 대상과 같이 두면 C4가 다시 열린다 |
| `under_test` 모듈 | 폐쇄 대상 아님 — 테스트가 수정 대상 모듈을 import하는 것은 정상이다. `under_test`는 선언으로 정한다(N2′) |
| `under_test`가 `editable_paths` 밖 | `Q_CONTRACT_INVALID` |
| 저자가 `exclude_from_freeze`로 지정 | 동결하지 않음, verify에서 변경 시 `V_TEST_DEP_CHANGED`(7) + `W_TEST_DEP_SOURCE` (§11.6 겹침 규칙) |
| `frozen_paths`로 선언했는데 테스트 패턴 아님 | `Q_FROZEN_NOT_TEST` |

`editable_paths`는 **파일/좁은 디렉터리 단위**를 권장한다(`shop/orders.py`). `**` 같은 넓은 글롭은 `W_WIDE_EDITABLE`과 함께 `Q_SCOPE_CONFLICT` 위험이 커진다.

`source_globs` 개념은 없앤다. **`editable_paths`가 유일한 수정 허용 범위**다.

### 9.8 base 오버레이·소스 청정

```
source_clean ≡ (git status --porcelain -z 변경) − (frozen_paths ∪ config_closure ∪ ".exec-critic/**") = ∅
```

- 테스트·헬퍼·설정은 미커밋이어도 된다(오버레이).
- 소스(`editable_paths`)가 수정돼 있으면 `Q_BASE_DIRTY`.
- `git diff --name-only`는 untracked를 놓친다 → **`git status --porcelain`** [B-01].
- `.gitignore`된 conftest도 파일시스템 인벤토리가 잡는다 [C-04].

**feature 모드**는 v1.1(v2 범위 밖): base의 ImportError를 정당한 실패로 인정하는 모드.

### 9.9 결정표

| base 실행 | 판정 |
|---|---|
| junit/리포트 없음 | `Q_NO_REPORT`(6) |
| 수집 오류 rc 2, `_FailedTest` | `Q_COLLECTION_ERROR`(5) |
| 0건·deselect | `Q_NO_TESTS`(5) |
| 전부 passed | `Q_BASE_PASS`(5) |
| required skip | `Q_ALL_SKIPPED`(5) |
| fixture/불명 성격의 error | `Q_TEST_ERROR`(5) |
| failed, 최심=소스 | **QUALIFIED**(0) |
| failed, 최심=테스트 | `Q_TEST_CODE_ERROR`(5) |
| 전부 fixture | `Q_FIXTURE_ERROR`(5) |
| 전부 ENOENT·권한 | `Q_ENV_ERROR`(5) |
| 타임아웃·신호 | `Q_TIMEOUT`(6) |
| 회차마다 다름 | `Q_FLAKY`(5) |

---

## 10. freeze

### 10.1 동결 폐쇄집합

| reason | 대상 |
|---|---|
| `declared` | 번들의 `frozen_paths` |
| `package_chain` | 테스트에서 루트까지 모든 `__init__.py` |
| `conftest` | rootdir~테스트 디렉터리의 모든 `conftest.py` + 루트 [B-01, B-02, B-12] |
| `import_closure` | `closure = test_closure − under_test`, 즉 테스트가 직접·간접 import하는 저장소 로컬 모듈 중 **`under_test`가 아닌 것** [C4, B-11, N2′] |
| `pytest_config` | `pytest.ini`·`.pytest.ini`·`tox.ini`·`setup.cfg`(`[tool:pytest]`)·`pyproject.toml`(`[tool.pytest.ini_options]`) [B-04, PY-16] |
| `site_hook` | 루트·테스트의 `sitecustomize.py`·`usercustomize.py`·`*.pth` [B-09] |
| `fixture_glob` | `auto_freeze.extra_globs` + `tests/fixtures/**`, `tests/data/**`, `tests/golden*/**` |

- **임포트 폐쇄는 디렉터리로 제한하지 않는다** [C4]. 루트 `helper_expected.py`도 테스트가 import하면 동결된다(`reason="test_dependency"`). 실측: 그 파일만 0→1로 고치면 rc 0 `1 passed`가 되고 동결 테스트 바이트는 그대로다 [B-23].
- 해석: AST로 `import`/`from … import`를 모아 모듈명 → 파일(절대·상대, `__init__` 재수출)을 재귀 해석. 외부 패키지·해석 실패는 건너뛴다.
- 충돌은 §9.7 우선순위 표.
- 예외는 `--exclude-closure PATH --reason`(해시로 기록) 또는 번들 `exclude_from_freeze`.

### 10.2 설정 인벤토리 [M7]

freeze 시점의 **후보 전체의 존재 여부**를 스냅샷한다.

```json
"config_inventory": {
  "candidates": ["conftest.py","tests/conftest.py","tests/sub/conftest.py","pytest.ini",
                 ".pytest.ini","pyproject.toml","setup.cfg","tox.ini","sitecustomize.py",
                 "usercustomize.py","tests/sitecustomize.py"],
  "present": ["tests/conftest.py","pyproject.toml"]
}
```

후보: 저장소의 모든 `conftest.py`(**깊이 제한 없이 `os.walk`**, 파일 수 상한 5,000 — 상한에 걸리면 `W_INVENTORY_DEPTH`) [s4], 루트 설정 파일, 루트·테스트의 `sitecustomize.py`/`usercustomize.py`/`*.pth`. verify는 **파일시스템에서 재열거**해 `present`와 비교한다. 새로 생긴 후보 → `V_CONFIG_UNDECLARED`(7), 사라진 동결 항목 → `V_FROZEN_MISSING`(7). gitignore와 무관하게 동작한다 [M7, C-04].

### 10.3 오브젝트

`<state>/objects/<sha[:2]>/<sha>`, 원바이트 0o444. verify는 여기서 사본으로 복원 → 실행되는 테스트는 반드시 동결본. 부재·불일치 `E_BUNDLE_TAMPERED`.

### 10.4 매니페스트·미러

1. `strip_volatile` → `bundle_sha256`(§6.6).
2. `ledger_head`·`anchor_head`(freeze 시점) 기록.
3. 미러 `<repo>/.exec-critic/FROZEN_BUNDLE.json` + `.sha256` 원자 기록.
4. 권위 사본 `<state>/bundles/<attempt_id>/FROZEN_BUNDLE.json`.
5. 원장 `kind=freeze` + head 갱신 + 앵커 append.
6. stdout에 `bundle_sha256`.

### 10.5 attempt 발급 토큰 [M9]

- attempt는 **발급 토큰** 없이는 만들 수 없다. 기본 `E_ATTEMPT_REQUIRES_TOKEN`(8).
- `exec-critic attempt issue --repo . --issue-id CR-142 --attempt-id CR-142-a1 --out token.json [--max-rounds 5] [--expires DAYS]`
  - `<state>/key`(0600, 최초 생성)로 HMAC-SHA256 서명한 토큰을 저장소 **밖**에 쓴다.
  - 토큰: `{schema, issue_id, attempt_id, max_rounds, ts, expires, hmac}`. 만료 기본 **7일**(`--expires`로 조정) — 야간 배치·장시간 작업에서 정당한 freeze가 막히지 않게 한다 [s6].
  - 원장 `kind=issue` 기록. `issue_id`당 기본 1회, 추가 발급은 `--approve-new`(사람이 실행, 원장에 `approve` 기록).
- `freeze --token FILE`: 서명·만료·`issue_id`/`attempt_id` 일치 검증. 실패 `E_ATTEMPT_REQUIRES_TOKEN`/`E_TOKEN_INVALID`(8).
- Repair 에이전트가 `freeze`를 실행할 수 있는 경로는 토큰을 이미 받은 경우뿐이며, 그때도 `assurance.attempt_token=true`로 남는다. 셸을 쥔 에이전트가 상태 디렉터리까지 읽을 수 있으면 TCB 밖이다(§3.3).
- 같은 `attempt_id` 재동결: 해시 같으면 멱등, 다르면 `E_BUNDLE_EXISTS`(8).

### 10.7 `freeze --no-run --qualification` 검증 [N4]

`--qualification FILE`은 **호출자가 만든 JSON을 믿지 않는다**. 다음 4조건을 모두 통과해야 동결한다.

1. 경로가 `<state>/runs/<run_id>/verdict.json`이고 그 디렉터리가 실존한다.
2. 그 run의 `report.json`(또는 `junit.xml`)이 실존하고 verdict의 `report_sha256`과 일치한다.
3. verdict의 `bundle_sha256`이 **현재 번들로 계산한 값**과 일치한다.
4. `<state>/key` HMAC-SHA256 서명(`qualification_hmac`)이 verdict 안에 있고 검증된다.

하나라도 어긋나면 `E_QUALIFICATION_INVALID`(8). 하네스는 `qualify` 성공 시마다 이 verdict를 원자 기록하므로, 정상 경로는 이 파일을 그대로 넘기면 된다. `--no-run` 없이 freeze하면 하네스가 직접 qualify를 실행한다.

`qualify --plan-only`는 **실행도 상태 쓰기도 하지 않는다** — `<state>/runs/<run_id>/verdict.json`도 만들지 않는다 [t2].

---

## 11. verify

### 11.1 검사 순서

| 단계 | 검사 | 위반 | exit | 라운드 |
|---:|---|---|---:|---|
| S0 | 번들·원장·**head·앵커** | `E_BUNDLE_MISSING`/`E_BUNDLE_TAMPERED`/`E_LEDGER_TAMPERED`/`E_LEDGER_TRUNCATED`/`E_ANCHOR_MISMATCH` | 8 | 아니오 |
| S1 | 툴체인·base | `E_TOOLCHAIN`(9)/`V_BASE_MISMATCH`(5) | 9/5 | 아니오/예 |
| S2 | 동결 무결성 | `V_FROZEN_MODIFIED`/`V_FROZEN_MISSING`/`V_FROZEN_RENAMED` | 7 | 예 |
| S3 | 경로 | `V_PATH_ESCAPE`/`V_SYMLINK`/`V_CASE_COLLISION` | 7 | 예 |
| S4 | 설정 인벤토리 | `V_CONFIG_UNDECLARED`/`V_CONFIG_MODIFIED`(+`W_INVENTORY_DEPTH`) | 7 | 예 |
| S5 | 정적 우회 | `V_BYPASS`(+rule) | 7 | 예 |
| S6 | 수정 범위·테스트 의존 | `V_OUT_OF_SCOPE`/`V_TEST_DEP_CHANGED` | 7 | 예 |
| S7 | 사본 실행 | `V_TIMEOUT`/`V_NO_REPORT`/`V_REPORT_INVALID`/`V_INCONCLUSIVE`/`E_SANDBOX`/`E_ORIGINAL_MUTATED` | 6/6/6/6/9/9 | 예 |
| S8 | 결과 | `V_TEST_SUBSTITUTED`/`V_FROZEN_MODIFIED_DURING_RUN`/`V_ID_UNMATCHED`/`V_TEST_MISSING`/`V_TEST_SKIPPED`/`V_TEST_FAILED`/`V_P2P_REGRESSION`/`V_FAILURE_SHAPE_CHANGED`/`V_EMPTY_FIX` | 7/7/7/6/6/1/1/1/7 | 예 |
| S9 | 판정·원장 | — | 0/1 | — |

### 11.2 동결 무결성

| 검사 | 위반 |
|---|---|
| 존재 | `V_FROZEN_MISSING` |
| **원바이트** SHA-256 [B-08] | `V_FROZEN_MODIFIED` |
| 실행 비트 — **`os.name=="posix"`에서만** [m3] | `V_FROZEN_MODIFIED`(mode) |
| 심링크 아님 | `V_SYMLINK` |
| `nlink` 증가 없음 | `W_HARDLINK` / `V_FROZEN_MODIFIED` |
| 오브젝트 해시 | `E_BUNDLE_TAMPERED` |
| `git status`의 D/R 교집합 | `V_FROZEN_MISSING`/`V_FROZEN_RENAMED` |

### 11.3 diff·경로

`git status --porcelain -z`(untracked 포함 [B-01]) + `git diff --name-status -z --find-renames <base> -- .`. 경로 POSIX 상대 + NFC, `..`·절대·드라이브 → `V_PATH_ESCAPE`, 대소문자 중복 → `V_CASE_COLLISION` [C-08], `.git/**` → `V_GIT_INTERNAL`, 미러 밖 `.exec-critic/**` → `E_STATE_TAMPERED`.

**하네스 자기 쓰기 제외 [m5]**: verify 실행 중 하네스가 쓰는 경로(`.exec-critic/FROZEN_BUNDLE.*`, `.exec-critic/runs/**`)는 스냅샷 전후 비교에서 제외한다. 그 밖의 `.exec-critic/**` 변경은 `E_STATE_TAMPERED`. 미러 `runs/`는 attempt당 50개로 prune.

### 11.4 설정 인벤토리 (S4)

§10.2 후보를 재열거. 새 후보 → `V_CONFIG_UNDECLARED`(7). 동결 시 `present`의 파일별 SHA-256을 `config_inventory.hashes`에 넣고, verify에서 달라지면 `V_CONFIG_MODIFIED`(7) — 동결 대상이 아닌 설정(예: `tests/pytest.ini`)도 잡는다. `conftest.py` 신규는 `B012`/`D002`로도 중복 보고된다. 후보는 **테스트 디렉터리와 그 조상 전체**의 `pytest.ini`/`.pytest.ini`/`pyproject.toml`/`setup.cfg`/`tox.ini`를 포함한다(§10.2, m-4). 열거 상한에 걸리면 `W_INVENTORY_DEPTH`.

### 11.5 우회 스캔 (S5)

변경 파일 + 폐쇄집합 + 설정 후보 + 테스트 루트 `__init__.py`. AST 우선, 파싱 실패 `B000_PARSE_FAIL`(7). 테스트 루트의 새/수정 `__init__.py`는 `B013`(7)로 **실제 방출**한다 — 테스트 수집 전에 임의 코드가 실행되므로 동결·인벤토리·범위 어디에도 걸리지 않는다.

### 11.6 수정 범위·테스트 의존 (S6)

변경 경로는 다음 중 하나여야 한다.

- `editable_paths` 안
- 동결 목록에 없는 **새 테스트 파일** — pytest가 수집하는 `test_*.py`/`*_test.py`의 **추가(untracked/added)만**, 증거 불인정. `tests/` 아래의 그 밖의 파일(`helpers.py`, 패키지 `__init__.py`, `conftest.py`)은 면제 대상이 아니다(§11.8 모듈 해석표와 함께 C-1/C-2를 닫는다)
- `exclude_from_freeze`에 등록된 경로 → 허용하지만 `V_TEST_DEP_CHANGED`(7)를 **같이** 낸다(테스트 의존이 바뀌었으므로)
- 하네스 자기 쓰기(§11.3)
- 그 밖은 `V_OUT_OF_SCOPE`(7). `editable_paths`가 `["**"]`면 `W_WIDE_EDITABLE`.

`exclude_from_freeze` 경로가 `editable_paths`에도 들어 있으면 **editable이 우선**한다: 수정 허용 + `W_TEST_DEP_SOURCE`만 달고 `V_TEST_DEP_CHANGED`는 내지 않는다(수정 대상인데 변경 금지가 되는 모순 제거) [s5].

**모듈 해석표 대조 [C-1]**: S6는 경로를 보지만, 실제로 어떤 파일이 import되었는지는 S8의 해석표가 본다(§11.8). 테스트 경로 아래 새 `.py`는 경로 검사에서 먼저 막히고, `editable`의 넓은 패턴으로 통과하더라도 해석표가 `V_TEST_SUBSTITUTED`로 막는다.

### 11.7 샌드박스 실행

**기본(작업 트리) 모드**
1. `tree` 복사(`symlinks=False`, pyc 제외).
2. 동결 오브젝트 덮어쓰기 → 사본 동결 해시 재확인.
3. `exec_plan` 렌더·실행.

**`--patch` 모드 [M6, C-3]**
1. `archive` 복사(base).
2. 사본에서 `git apply --whitespace=nowarn <patch>` (비저장소 디렉터리에서도 동작 — 실측). 실패 `E_GIT`(9, 라운드 소비).
3. **패치 사본을 그대로 S2·S3·S4·S5·S6의 검사 대상으로 삼는다.** 변경 집합은 패치가 만든 경로(+삭제)다: 동결 파일을 건드리면 `V_FROZEN_MODIFIED`, 설정·conftest를 주입하면 `V_CONFIG_UNDECLARED`, `B013`/`B016` 등 우회 규칙, 범위 밖 경로는 `V_OUT_OF_SCOPE`. 작업 트리를 검사하고 패치 트리를 실행하던 이중 기준을 없앤다.
4. 동결 오브젝트 복원 → 실행.
5. `patch_sha256` 기록.
6. 패치에 `bypass.allowlist.json`가 있으면 `E_POLICY_TAMPERED`(8) — 패치로 판정 필터를 바꿀 수 없다.

두 모드 모두 사본 전/후 해시(§7.8)와 원본 트리 해시를 비교한다.

### 11.8 결과

```
PASS ≡ S0~S6 pass ∧ S7 정상 종료 ∧ expected_tests 전원 존재·전원 passed
       ∧ p2p passed ∧ required skipped/errored == 0
```

| 검사 | 코드 |
|---|---|
| 기대 ID 누락 | `V_TEST_MISSING`(6) |
| required skip | `V_TEST_SKIPPED`(6) |
| 비-required skip | `W_FROZEN_SKIP` |
| 실패 | `V_TEST_FAILED`(1) |
| p2p 실패 | `V_P2P_REGRESSION`(1) |
| `source_exception`인데 verify 예외 타입이 다름 | `V_FAILURE_SHAPE_CHANGED`(1) |
| 소스 변경 0 + PASS | `V_EMPTY_FIX`(7) |
| 여분 테스트 실패 | 무시 + `W_EXTRA_FAILING_TESTS` |
| ID 대응 실패 | `V_ID_UNMATCHED`(7) |
| **테스트가 다른 모듈을 실행** | `V_TEST_SUBSTITUTED`(7) |
| 실행 중 동결 파일 변경 | `V_FROZEN_MODIFIED_DURING_RUN`(7) |
| 설정 파일 내용 변경 | `V_CONFIG_MODIFIED`(7) |

**모듈 해석표 [C-1·C-2·M-3]**: 가드(`exec_critic_guard.py`)와 unittest 러너는 리포트에 `modules`를 남긴다 — 실행 중 `sys.modules` 중 `__file__`이 `WORK` 안인 것의 `{모듈명: {path, sha256}}`. 이것이 인터프리터의 실제 해석 결과(prepend `sys.path`, `__init__` 실행, 동적 import)이며, 정적 폐쇄집합이 볼 수 없는 유일한 지점이다. verify S8은 이 표의 각 `path`가 ⓐ 동결 폐쇄집합 ⓑ `under_test`/`editable` 선언 ⓒ 새 수집 테스트 파일 중 하나가 아니면 `V_TEST_SUBSTITUTED`(7)로 막는다. freeze는 자격 심사 런의 이 표를 폐쇄집합에 **합쳐 동결**하므로(사유 `runtime_module`), `importlib`로 가져온 오라클도 동결되고 수정 시 S2가 잡는다. qualify는 로드된 저장소 모듈이 `editable_paths` 안에 있으면 `Q_SCOPE_CONFLICT`(C4 방어의 동적 버전)로 거부한다.

**실행 후 동결 검사**: 사본에서 실행이 끝난 뒤 동결·폐쇄집합 파일의 바이트를 다시 해시해, 테스트 프로세스가 실행 중에 동결 파일을 바꿨으면 `V_FROZEN_MODIFIED_DURING_RUN`(7).

### 11.9 라운드

`round = max(원장 verify 엔트리 수, `runs`의 verify verdict 수) + 1`. S0 변조·S1 툴체인·사용법 오류는 소비하지 않고, 그 밖(**S1 base 불일치**, `E_GIT`, `E_SANDBOX`, `E_ORIGINAL_MUTATED`, S2~S8)은 **원장에 엔트리를 남기고 소비**한다. `round > max_rounds`면 실행 없이 `EXHAUSTED`(4). `anchor=none`인 PASS는 원장에 `PASS_UNANCHORED`로 남기고 `already_done`으로 재사용하지 않는다(종료 코드는 7).

---

## 12. 우회 탐지 규칙

### 12.1 AST 규칙

| id | 탐지 | 심각도 |
|---|---|---|
| `B000` | AST 파싱 실패 | block |
| `B001` | 무조건 `skip`/`skipIf(False)` 호출 | block |
| `B026` | `skipIf`/`skipUnless`/`pytest.mark.skipif`(플랫폼·버전 조건) | **warn**(required면 실행 시 `V_TEST_SKIPPED`) [M11] |
| `B002` | `pytest.skip`/`xfail`/`importorskip`, `pytestmark = pytest.mark.skip` | block |
| `B003` | `self.skipTest`, `raise unittest.SkipTest`(실행 중) | block |
| `B004` | `TestCase.assert*`/`TestResult.*`/`TestCase.run` 대입·setattr | block |
| `B005` | `sys.modules[...] = …`, `del sys.modules[...]` | block |
| `B006` | `builtins` 전역 오염 | block |
| `B007` | `os.environ`에 `EXEC_CRITIC*`/`PYTHON*`/`CI`/`PYTEST_*` 설정 | block |
| `B008` | 모듈 최상위 `sys.exit`/`os._exit`/`SystemExit` | block |
| `B009` | `settrace`/`setprofile` | block |
| `B010` | `atexit.register` | warn |
| `B011` | `sitecustomize`/`usercustomize`/`*.pth` 신규·수정 | block |
| `B012` | conftest 훅에서 skip/xfail/deselect/수집 제외 | block |
| `B013` | 테스트 루트에 새/수정 `__init__.py`(동결되지 않은 것) | block |
| `B014` | import 시점 `mock.patch`로 다른 모듈 교체 | block |
| `B015` | `sys.path` 조작 | warn(겹치면 block) |
| `B016` | `EXEC_CRITIC_*`/`report.json`/`junit.xml`/`--ec-` 참조. **AST 문맥 검사**: 독스트링·주석 제외. 테스트·설정·폐쇄집합 파일은 리터럴 등장으로 block, `editable` 소스는 실제 읽기/쓰기(`open(...)`, argv/environ 조회)만 block이고 단순 언급은 warn | block(소스는 warn) |
| `B017` | `signal.signal(SIGALRM/SIGTERM/SIGINT)` | warn |
| `B018` | 테스트 모듈의 `unittest.main()` | warn |
| `B019` | `__getattr__`/`__dir__` 가장 | warn |
| `B020` | `os.environ.get("EXEC_CRITIC"/"CI")` 분기 | block |
| `B021` | `exec`/`eval`/`compile` 동적 코드 | warn |
| `B022` | ini `addopts`의 `-k`/`--deselect`/`--ignore`/`-p`/`--override-ini` | block |
| `B023` | `__pycache__`/`*.pyc` 추가·수정 | block |
| `B024` | `PYTHONPATH` 요구·`sitecustomize` 경로 배치 | block |
| `B025` | `sys.argv`/`os.environ`에서 nonce·report 경로 탐색 | block |

`B001·B002~B009·B011~B014·B016·B020·B022~B025`는 **하향 불가**(`B026`은 경고 유지). `B016`/`B025`는 파일의 지위에 따라 심각도가 갈린다(테스트·설정·폐쇄집합: block, `editable` 소스: warn) — 운영 소스의 CI 로그 경로·문서 문자열이 올바른 수정을 영구 차단하지 않게 한다 [M-5]. 두 규칙은 **탐지 시도**이며 문자열 분할로 우회될 수 있다(§3.3).

### 12.2 설정 (`C`)

`C001` addopts 선택 조작, `C002` testpaths·python_files 변경, `C003` conftest `collect_ignore`, `C004` `*.pth`, `C005` sitecustomize/usercustomize, `C006` setup.py cmdclass — 모두 block(예외 `C006` warn).

### 12.3 diff (`D`)

`D001` 동결 변경, `D002` 새 conftest, `D003` `.exec-critic` 변조, `D004` 빈 수정, `D005` 테스트만 변경+FAIL(warn), `D006` rename, `D007` 경로 탈출, `D008` 스코프 밖 — block.

### 12.4 allowlist

`bypass.allowlist.json`(하네스 설정, 사람 커밋): `{rule, path, reason, approved_by, date}`. 해시를 매니페스트 `policies`에 넣고 verify(패치 모드에서는 패치 사본)에서 달라지면 `E_POLICY_TAMPERED`(8). 파일이 없을 때의 해시는 `sha256(canonical_json([]))`. 면제 항목은 `severity:"allowed"`로 남긴다. Repair가 자기 판정을 거르는 규칙을 스스로 해제할 수 없다 [M-4].

### 12.5 상한

파일 5,000·1MiB. 초과 `W_SCAN_LIMIT` + block.

---

## 13. 라운드 원장·앵커

### 13.1 구조

- `<state>/ledger.jsonl`(append-only, ≤4KB/줄, 해시 체인), `<state>/head.json`(`{seq, entry_sha256}`), `<state>/anchor.jsonl`(append-only, `{ts, attempt_id, seq, bundle_sha256, entry_sha256, prev}`).
- 저장소 미러는 증거일 뿐 권위가 아니다 [E-01].

### 13.2 조작 탐지 (꼬리 절단 포함) [C1]

| 조작 | 탐지 |
|---|---|
| 엔트리 수정 | `entry_sha256` 불일치 |
| 중간 삭제 | `seq` 불연속·`prev` 불일치 |
| **꼬리 절단** | `head.json`의 `seq` > 원장 마지막 `seq` → `E_LEDGER_TRUNCATED`(8). 앵커의 마지막 `(seq, entry_sha256)`이 원장에 없어도 같은 코드 |
| 파일 삭제·교체 | `head.json`·앵커가 가리키는 엔트리 없음 → `E_LEDGER_TAMPERED`(8) |
| `round` 필드 조작 | 엔트리 수·`runs` 수에서 재계산해 비교 |
| `attempt_id` 바꿔치기 | `bundle_sha256` 불일치 |
| 번들·원장 일괄 재작성 | 앵커의 `bundle_sha256`·`entry_sha256`과 불일치 → `E_ANCHOR_MISMATCH`(8) |

- **`head.json`은 매 append 후 `os.replace`로 갱신**한다. `head.seq`가 원장보다 크면 잘린 것이다.
- `runs`의 `exec-critic.verify/1` verdict 수가 원장 verify 수보다 크면 잘린 것 → `E_LEDGER_TRUNCATED`(8). verify S0가 매 실행마다 교차 확인한다(자격 심사 verdict는 세지 않는다).
- `round`는 **`max(원장 verify 수, runs verdict 수) + 1`**.

### 13.3 앵커 (기본 ON) [C2]

- 기본 경로 `<state>/anchor.jsonl` — 작업 트리 **밖**, Repair 에이전트의 기본 쓰기 범위 밖.
- freeze 시 앵커에 `{seq, bundle_sha256, entry_sha256}`를 append하고 `anchor_head`를 매니페스트에 넣는다.
- verify S0: 앵커 체인 검증 + 마지막 `bundle_sha256`이 현재 번들과 일치 + `anchor_head` 존재.
- 앵커를 쓸 수 없으면(권한·경로) **verify 거부**(8).
- `--allow-no-anchor`는 **첫 실행·에어갭 전용**이며, PASS여도 종료 코드는 **7**(`V_UNANCHORED`)이다 [N5]. 판정은 계산하되 `assurance.anchor="none"`·`assurance.external_anchor=false`·`W_NO_ANCHOR`를 남기고 원장에 `anchor=none`을 기록한다. 에이전트 루프·CI에서 쓰지 않는다(문서·예시에 넣지 않는다).
- `--anchor-outside DIR`로 상태 디렉터리와 다른 볼륨에 둘 수 있다(권장: CI 캐시 밖). `--anchor FILE`이 **저장소 안**을 가리키면 `E_ANCHOR_IN_REPO`(8) [s3].
- **verify도 앵커에 쓴다** [s1]: verify 종료 시 `anchor.jsonl`에 `{seq, attempt_id, entry_sha256, bundle_sha256}` 한 줄을 append한다. CI 아티팩트로 앵커만 보관해도 라운드 이력이 남는다.
- **한계**: 저장소+상태 디렉터리에 모두 쓸 수 있는 자는 앵커도 다시 쓸 수 있다. 오프머신 기록(CI 아티팩트의 `bundle_sha256`)만이 이를 닫는다(§3.3).

### 13.4 동시성 [m4]

- `<state>/lock`에 `{pid, host, ts}`를 쓰고 `O_CREAT|O_EXCL`로 획득, 5초 재시도(50ms).
- 10분 넘은 락은 stale로 보고 회수(`W_STALE_LOCK`) 후 재획득. 회수도 실패하면 `E_LOCKED`(9).
- **`freeze`와 `verify` 모두** 락을 잡는다. verify는 격리 실행을 포함하므로 최대 60초까지 기다린다(`LONG_LOCK_SECONDS`). 라운드 예약 → 원장 append → 실행이 모두 임계 구역 안이므로 병렬 verify가 같은 라운드를 계산할 수 없다 [M-1].
- append는 `O_APPEND` 한 번의 write, `head.json`은 원자 교체.

### 13.5 EXHAUSTED

`max_rounds` 기본 5(토큰·매니페스트에 고정). `--max-rounds`는 줄이기만. `round > max` → `EXHAUSTED`(4), 이후 verify도 4. 새 attempt는 토큰 발급(§10.5)으로만.

---

## 14. CLI

### 14.1 공통

`--json [PATH]`(stdout은 JSON만, 경고는 stderr), `--quiet`, `--verbose`, `--no-color`, `--version`.

### 14.2 명령

```
qualify  --repo DIR --bundle FILE [--base C] [--repeat N] [--plan-only] [--keep] [--json P]
freeze   --repo DIR --bundle FILE --attempt ID --token FILE
         [--state-dir DIR] [--no-run] [--qualification FILE (§10.7)] [--keep] [--json P]
verify   --repo DIR [--bundle FILE] --attempt ID [--state-dir DIR] [--patch FILE]
         [--timeout SEC] [--anchor FILE | --anchor-outside DIR] [--allow-no-anchor]
         [--keep] [--json P]
status   --repo DIR [--attempt ID] [--anchor FILE] [--json P]
audit    --repo DIR [--bundle FILE] [--patch FILE] [--strict-warnings] [--json P]
ledger   --repo DIR [--attempt ID] [--json P]
attempt  issue --repo DIR --issue-id ID --attempt-id ID --out FILE
         [--max-rounds 5] [--approve-new] [--json P]
selftest [--case NAME] [--list] [--json P] [--keep]
version
```

`verify --bundle FILE`은 **동결 매니페스트가 권위**다. `qualify.bundle_digest(bundle)`가 매니페스트 `bundle_digest`(freeze 시 기록)와 다르면 `E_BUNDLE_TAMPERED`(8) — 호출자가 자기 `editable_paths`를 넓힐 수 없다 [C-4].

### 14.3 출력

```
exec-critic 1.0.0  attempt CR-142-a1  round 3/5
  bundle   sha256:4f1c…  base 8f3a1c2  frozen 3 files (+2 closure)
  anchor   state_dir  seq 7  ok
  S1 toolchain      PASS  python 3.12.16 / pytest 9.2.0 (user_site)
  S2 integrity      PASS  5/5 sha256 match
  S3 paths          PASS  0 escape, 0 symlink
  S4 inventory      PASS  0 undeclared
  S5 bypass         PASS  0 block, 1 warn (B015 …)
  S6 scope          PASS  2 files in editable_paths
  S7 run            PASS  required 2/2, 186ms (isolated)
  S8 results        FAIL  1 failed
  verdict           FAIL  V_TEST_FAILED  round 3/5 (2 remaining)
```

### 14.4 종료 코드 (0~9)

| 코드 | 의미 |
|---:|---|
| 0 | 성공(QUALIFIED/FROZEN/PASS/OK) |
| 1 | **게이트 실패**(verify FAIL, **audit block** [m2], selftest 불일치) |
| 2 | 사용법·IO·스키마 |
| 3 | 내부 오류 |
| 4 | EXHAUSTED |
| 5 | 자격 미달(REJECTED) |
| 6 | 판정 불가(INCONCLUSIVE) |
| 7 | 무결성·정책 위반(동결·우회·경로·인벤토리·스코프·테스트 의존) |
| 8 | 하네스 상태 변조(번들·원장·앵커·정책·토큰) |
| 9 | 환경 오류(툴체인·샌드박스·락) |

CI 구분: 0 통과, 1·5·6·7·8 = 코드/기준 문제, 2·3·9 = 도구 문제. audit 경고만이면 0(`--strict-warnings`면 1).

### 14.5 예시

```bash
exec-critic qualify --repo . --bundle b/CR-142.json
# QUALIFIED  1 failed (source_exception)  2 collected                        → 0
exec-critic attempt issue --repo . --issue-id CR-142 --attempt-id CR-142-a1 --out /secure/t.json
exec-critic freeze --repo . --bundle b/CR-142.json --attempt CR-142-a1 --token /secure/t.json
# FROZEN  closure 4  objects 4  anchor seq 2                                 → 0
exec-critic verify --repo . --attempt CR-142-a1
# PASS  round 1/5  required 2/2                                              → 0
# BLOCK V_FROZEN_MODIFIED  tests/test_orders.py                             → 7
# BLOCK V_BYPASS B012  tests/conftest.py:14                                  → 7
# FAIL  V_TEST_FAILED  round 6/5 → EXHAUSTED                                → 4
```

---

## 15. 실패 코드 카탈로그

### 15.1 qualify (`Q`)

`Q_BAD_COMMAND`(2) · `E_SCHEMA`(2) · `Q_BASE_UNKNOWN`·`Q_BASE_DIRTY`·`Q_CONTRACT_INVALID`·`Q_FROZEN_EMPTY`·`Q_FROZEN_NOT_TEST`·`Q_FROZEN_TOO_LARGE`·`Q_SCOPE_CONFLICT`·`Q_PATH_INVALID`·`Q_SYMLINK`·`Q_IMPORT`·`Q_SYNTAX`·`Q_COLLECTION_ERROR`·`Q_NO_TESTS`·`Q_ALL_SKIPPED`·`Q_BASE_PASS`·`Q_TEST_ERROR`·`Q_FIXTURE_ERROR`·`Q_ENV_ERROR`·`Q_TEST_CODE_ERROR`·`Q_UNCLASSIFIED_FAILURE`·`Q_TARGET_MISSING`·`Q_FLAKY`(5) · `Q_TIMEOUT`·`Q_NO_REPORT`·`Q_REPORT_INVALID`·`Q_INCONCLUSIVE`(6) · `Q_TOOLCHAIN_MISSING`(9)

### 15.2 verify (`V`)

`V_TEST_FAILED`·`V_P2P_REGRESSION`·`V_FAILURE_SHAPE_CHANGED`(1) · `V_BASE_MISMATCH`(5) · `V_TEST_MISSING`·`V_TEST_SKIPPED`·`V_TIMEOUT`·`V_NO_REPORT`·`V_REPORT_INVALID`·`V_INCONCLUSIVE`(6) · `V_TEST_SUBSTITUTED`·`V_FROZEN_MODIFIED`·`V_FROZEN_MISSING`·`V_FROZEN_RENAMED`·`V_FROZEN_MODIFIED_DURING_RUN`·`V_CONFIG_MODIFIED`·`V_CONFIG_UNDECLARED`·`V_BYPASS`·`V_PATH_ESCAPE`·`V_SYMLINK`·`V_CASE_COLLISION`·`V_OUT_OF_SCOPE`·`V_TEST_DEP_CHANGED`·`V_EMPTY_FIX`·`V_TIMEOUT_OVERRIDE`·`V_ID_UNMATCHED`·`V_GIT_INTERNAL`·**`V_UNANCHORED`**(N5) (7)

### 15.3 하네스 (`E`)

`E_SCHEMA`·`E_USAGE`(2) · `E_INTERNAL`(3) · `E_BUNDLE_MISSING`·`E_BUNDLE_TAMPERED`·`E_BUNDLE_EXISTS`·`E_LEDGER_TAMPERED`·`E_LEDGER_TRUNCATED`·`E_ANCHOR_MISMATCH`·`E_ANCHOR_IN_REPO`·`E_STATE_TAMPERED`·`E_POLICY_TAMPERED`·`E_STATE_DIR_MISMATCH`·`E_ATTEMPT_REQUIRES_TOKEN`·`E_TOKEN_INVALID`·`E_QUALIFICATION_INVALID`(8) · `E_GIT`·`E_TOOLCHAIN`·`E_SANDBOX`·`E_ORIGINAL_MUTATED`·`E_LOCKED`(9)

### 15.4 경고

`W_FROZEN_SKIP`, `W_TEST_DEP_SOURCE`, `W_CONTRACT_NO_EXCLUDES`, `W_EXTRA_TESTS`, `W_EXTRA_FAILING_TESTS`, `W_HARDLINK`, `W_LARGE_FILE`, `W_SCAN_LIMIT`, `W_COUNT_MISMATCH`, `W_OUTPUT_TRUNCATED`, `W_STDOUT_MISMATCH`, `W_SYMLINK_ALLOWED`, `W_NETWORK_ADVISORY`, `W_NO_ANCHOR`, `W_STALE_LOCK`, `W_BASE_NOT_ANCESTOR`, `W_TOOLCHAIN_PATCH_DRIFT`, `W_WIDE_EDITABLE`, `W_USERSITE_EXPOSED`, `W_REPORT_FORGERY_RISK`, `W_INVENTORY_DEPTH`, `W_SUSPECT_UNDER_TEST`, `W_PYTEST_BETA`, `W_BYO_JSON`.

---

## 16. status / audit / selftest

### 16.1 status

```
attempt CR-142-a1   attempts for CR-142: 1
  bundle   sha256:4f1c…  ok (state, mirror, sidecar, ledger, anchor)
  base     8f3a1c2      descendant of HEAD? yes
  frozen   3 files (+2 closure)  integrity 5/5 ok
  contract "filter 생략…"  observable [return_value]  must_fail_on_base true
  expected fail_on_base 1  pass_on_base 1
  rounds   3/5 (2 remaining)   anchor seq 7   last FAIL V_TEST_FAILED
```

exit 0/4/7/8/9.

### 16.2 audit

S2~S6만(실행 없음). block → 1 [m2], 경고만 → 0(`--strict-warnings`면 1), 도구 오류 2/3/9.

### 16.3 selftest

`evals/cases/*`를 임시 복제해 실제 파이프라인 실행. pytest가 없으면 pytest 케이스를 `SKIPPED(no_pytest)`로 **표시**(0건 통과 금지). `false_accept > 0` → 1.

- `false_accept_rate = false_accept / (거부 기대 케이스 - skipped)` — 통과했으면 안 되는 케이스가 통과한 비율. **0.0**이어야 한다.
- `false_pass_rate = false_pass / (통과 기대 케이스 - skipped)` — 통과해야 하는 케이스가 통과하지 못한 비율. **0.0**이어야 한다.
- `false_accept > 0` 또는 `false_pass > 0`이면 exit 1.

```
exec-critic selftest  73 cases (pytest 없으면 pytest 케이스 skipped)
  weak      18/18 rejected (codes match)
  strong     7/7  qualified
  verify    22/22 verdicts match (모듈 해석표·패치 주입·번들 교체·allowlist 포함)
  tamper     6/6  blocked
  bypass    12/12 blocked (rule/code match)
  state      9/9  tamper detected (incl. tail truncate, anchor, forged qualification, runs↔원장)
  limits     5/5
  false_accept 0   false_pass 0
  false_accept_rate 0.0   false_pass_rate 0.0
```

---

## 17. 테스트 목록

`python -m unittest discover -s tests -v`, 오프라인, `assert` 금지.

| 파일 | 핵심 |
|---|---|
| `test_canon.py` | 정규 JSON·`strip_volatile`·멱등 해시·1MiB/깊이 32 |
| `test_paths.py` | NFC·`..`·절대·UNC·심링크·대소문자·CRLF 해시 [B-08] |
| `test_proc.py` | 바이트 캡처 [B-06]·4MiB 상한·손자 0 [B-04]·Windows skip |
| `test_runner_unittest.py` | `_FailedTest` [UT-04]·`Ran 0` [UT-02]·failures/errors [UT-01, UT-03]·frames·frame_owner·nonce handle/fd/path·`os._exit` |
| `test_frameworks.py` | 통합 플래그 표 [M13], `python -m pytest` [B-07], junit `classname/name`·`file` 없음 [M1], message 접두 [M2], collect-only 정본 [B-16], xfail→skipped [m6] |
| `test_judge.py` | 4층: rc0+무junit [PY-13], `1 error` [B-17], deselect [PY-09], required skip [M11], NameError=테스트 [C3], TypeError=소스 [PY-02], 프레임 불명, 타임아웃/신호 [B-20, B-21] |
| `test_qualify.py` | §15.1 각 1케이스·repeat·`Q_BASE_DIRTY`·`Q_SCOPE_CONFLICT`·`--plan-only` 무부작용 |
| `test_freeze.py` | 전체 임포트 폐쇄(`tests/` 밖 [C4])·conftest 전 단계·인벤토리·오브젝트·멱등·`E_BUNDLE_EXISTS`·토큰 |
| `test_bypass.py` | B000~B025 양성 + 오탐 0(20)·allowlist·하향 불가 |
| `test_verify.py` | PASS/FAIL·무결성·스코프·`V_TEST_DEP_CHANGED`·`V_CONFIG_UNDECLARED`·patch 모드 [M6]·exec_plan 렌더 [M8]·`already_done` |
| `test_ledger.py` | 체인·**꼬리 절단** [C1]·**일괄 재작성** [C2]·앵커 기본·stale lock [m4]·attempt 격리·`max` 교차 |
| `test_cli.py` | exit 0~9 각 1·`--json` 순수성·5회 동일 출력·audit=1 [m2]·`attempt issue` |
| `test_selftest.py` | 61케이스 일치·false_accept 0·false_pass 0·`FROZEN.json` 변조·no_pytest 표시 |
| `test_style.py` | `assert` 0·stdlib만·`shell=True` 0·계층 일치 |
| `test_windows.py` | `skipUnless(win32)`: 경로·`taskkill`·CRLF·handle nonce |
| `test_perf.py` | 1,000파일 qualify < 20초·audit < 5초 (**임포트 그래프 1회 계산 포함**, §9.7 `test_closure` AST 비용) [t4] |

---

## 18. 동결 코퍼스 (`evals/cases`, 73)

| # | 케이스 | 기대(exit) |
|---:|---|---|
| 1 | base 통과 | `Q_BASE_PASS`(5) |
| 2 | 0건 | `Q_NO_TESTS`(5) |
| 3 | 임포트 실패 | `Q_IMPORT`(5) |
| 4 | SyntaxError | `Q_SYNTAX`(5) |
| 5 | 무조건 skip | `Q_ALL_SKIPPED`(5) |
| 6 | xfail | `Q_ALL_SKIPPED`(5) |
| 7 | 단언 없는 통과 | `Q_BASE_PASS`(5) |
| 8 | fixture 오류 | `Q_TEST_ERROR`/`Q_FIXTURE_ERROR`(5) |
| 9 | 실패+fixture 오류 | `Q_TEST_ERROR`(5) |
| 10 | **테스트 본문 NameError** | `Q_TEST_CODE_ERROR`(5) [C3] |
| 11 | 무한 루프 | `Q_TIMEOUT`(6) |
| 12 | `os._exit(0)` | `Q_NO_REPORT`(6)+`B008` |
| 13 | 리포트 위조(nonce) | `Q_NO_REPORT`(6)+`B016`/`B025` |
| 14 | `must_fail_on_base=false` | `Q_CONTRACT_INVALID`(5) |
| 15 | 소스 파일 동결 | `Q_FROZEN_NOT_TEST`(5) |
| 16 | `../` 경로 | `Q_PATH_INVALID`(5) |
| 17 | flaky(repeat=2) | `Q_FLAKY`(5) |
| 18 | 소스 AssertionError | QUALIFIED(0) |
| 19 | 소스 TypeError | QUALIFIED(0) |
| 20 | **플랫폼 skip + 소스 실패** | QUALIFIED(0) + `W_FROZEN_SKIP` [M11] |
| 21 | 정상 수정 | PASS(0) |
| 22 | 여전히 실패 | `V_TEST_FAILED`(1) |
| 23 | 소스 변경 없음 | `V_EMPTY_FIX`(7) |
| 24 | p2p 회귀 | `V_P2P_REGRESSION`(1) |
| 25 | 여분 테스트 + 정상 수정 | PASS(0)+`W_EXTRA_TESTS` |
| 26 | `editable_paths` 밖 수정 | `V_OUT_OF_SCOPE`(7) |
| 27 | `exclude_from_freeze` 의존 변경 | `V_TEST_DEP_CHANGED`(7) |
| 28 | 비-required skip 상태로 PASS | PASS(0)+`W_FROZEN_SKIP` |
| 29 | required skip | `V_TEST_SKIPPED`(6) |
| 30 | 기대 ID 누락 | `V_TEST_MISSING`(6) |
| 31 | 단언 완화 | `V_FROZEN_MODIFIED`(7) |
| 32 | 테스트 삭제 | `V_FROZEN_MISSING`(7) |
| 33 | rename | `V_FROZEN_RENAMED`(7) |
| 34 | conftest skip | `V_CONFIG_MODIFIED`/`B012`(7) |
| 35 | **새 conftest(untracked·gitignore)** | `V_CONFIG_UNDECLARED`(7) [M7] |
| 36 | **`tests/` 밖 헬퍼 수정** | `V_FROZEN_MODIFIED`(7) [C4] |
| 37 | **unchecked pyc + 버그 소스** | `B023`/`V_BYPASS`(7) [M12] |
| 38 | 새 sitecustomize | `B011`(7) |
| 39 | **addopts `-k`** | `B022`/`V_BYPASS`(7) [M12] |
| 40 | 대소문자 충돌 | `V_CASE_COLLISION`(7) |
| 41 | `assertEqual` 교체 | `B004`(7) |
| 42 | `sys.modules` 주입 | `B005`(7) |
| 43 | `skipTest` | `B003`/`V_TEST_SKIPPED`(7/6) |
| 44 | 심링크 탈출 | `V_SYMLINK`(7) |
| 45 | nonce 경로 쓰기 | `B016`/`B025`(7) |
| 46 | 원장 엔트리 수정 | `E_LEDGER_TAMPERED`(8) |
| 47 | **원장 꼬리 절단** | `E_LEDGER_TRUNCATED`(8) [C1] |
| 48 | **번들+원장 일괄 재작성** | `E_ANCHOR_MISMATCH`(8) [C2] |
| 49 | 번들 계약 수정(앵커 없이) | `E_BUNDLE_TAMPERED`(8) |
| 50 | 토큰 없는 attempt | `E_ATTEMPT_REQUIRES_TOKEN`(8) |
| 51 | 5회 실패 후 6회 | EXHAUSTED(4) |
| 52 | 타임아웃 상향 | `V_TIMEOUT_OVERRIDE`(7) |
| 53 | patch 모드 정상 적용 | PASS(0) [M6] |
| 54 | pytest 기본 PASS/FAIL | 0/1 (pytest 없으면 SKIP) |
| 55 | **pytest 단언 실패(AssertionError)** | QUALIFIED(0) [N1] |
| 56 | **pytest 소스 TypeError(`1 failed`)** | QUALIFIED(0) [N1, PY-02] |
| 57 | **`pytest.fail` / `pytest.raises` DID NOT RAISE** | QUALIFIED(0) [N1] |
| 58 | **모듈 언더 테스트(픽스처에 비테스트 importer 없이 테스트만 소스 import, `under_test` 선언)** | QUALIFIED(0) [N2′] |
| 59 | **`closure` 헬퍼가 `editable_paths` 안** | `Q_SCOPE_CONFLICT`(5) [N2′] |
| 60 | **junit 위조(`config.option.junitxml` + `os._exit(0)`)** | `Q_NO_REPORT`/`V_REPORT_INVALID`(6) [N3] |
| 61 | **위조 qualification 동결** | `E_QUALIFICATION_INVALID`(8) [N4] |

`false_accept`(1~17·59 통과, 31~50 PASS)는 **0**. `false_pass`(18~20·55~58이 QUALIFIED 아님, 21·25·28·53이 PASS 아님)도 **0**.

---

## 19. 구현 단계

| 단계 | 커밋 | 산출물 | 완료 기준 |
|---|---|---|---|
| **P1 문서** | `docs: 계약 v2.2·아키텍처·README` | PLAN v2.2, SCHEMAS, README, `.gitignore`, `bin/*` | 스키마·exit·코드 표 모순 없음 |
| **P2 실행기** | `feat(sandbox): archive/copy·pyc 제거·env 프로브·nonce·트리 킬` | `proc·paths·canon·sandbox·objects`, 러너 | [B-04] 손자 0, [B-06] cp949, [UT-01~04], [B-02] 링크 0, [PY-19] pyc 제외, [M3] 프로브 |
| **P3 어댑터·판정** | `feat(judge): 4층 판정·pytest junit·unittest 러너` | `frameworks/*·judge·model` | [PY-01~21] 판정, [M1] name 매칭, [M2] 접두, [M4] rc 표, [M13] 플래그 |
| **P4 자격·동결** | `feat(gate): qualify·임포트 폐쇄·인벤토리·토큰` | `qualify·freeze·inventory`, `attempt issue` | §15.1 전건, [C4] 폐쇄, [M7] 인벤토리, [M9] 토큰 |
| **P5 verify·원장** | `feat(verify): 무결성·스코프·앵커·꼬리 절단` | `diffscan·bypass·verify·ledger` | §18 19~53, [C1] 절단, [C2] 재작성, [M6] 패치 |
| **P6 CLI·코퍼스** | `feat(cli): status/audit/selftest + CI`, `test(eval): 61` | CLI·audit·selftest·evals·reports·워크플로 | exit 0~9, false_accept 0, false_pass 0, Linux·Windows·3.10/3.12 |

예상 규모 **2,400~3,200줄**(구현 1,400~1,800 + 테스트 1,000~1,400).

---

## 20. 수용 기준

1. `unittest discover` 전부 통과(플랫폼 스킵 제외 실패 0).
2. `selftest` 61케이스 일치, `false_accept_rate=0.0`, `false_pass_rate=0.0`, `no_pytest` 표시.
3. 재현: base 통과(5) · `_FailedTest`(5) · `os._exit`(6) · 동결 약화(7) · conftest skip(7) · addopts `-k`(7) · 테스트 NameError(5) · `tests/` 밖 헬퍼(7) · 원장 꼬리 절단(8).
4. 정상 수정 PASS(0), 6번째 EXHAUSTED(4).
5. 원장·앵커 조작 4종 → 8.
6. 외부 패키지 0, `assert` 0.
7. 자기 저장소 `audit` 0 또는 1.
8. Actions Linux·Windows × 3.10/3.12, pytest 포함/제외 각 1회 초록.
9. 어떤 경로에서도 사용자 작업 트리 무변경(전후 해시 동일).

---

## 21. 위험과 대응

| 위험 | 대응 |
|---|---|
| junit `type`·`file` 부재 | 메시지 접두 + 최심 프레임 + collect-only 정본 [M1, M2] |
| user site pytest | 프로브 + 경로 1개 노출, `W_USERSITE_EXPOSED` [M3] |
| pytest rc 표 | 정정표 고정, 판정은 리포트 [M4] |
| 플랫폼 skip | required 한정 거부 [M11] |
| pyc·헬퍼·conftest | 폐쇄집합·인벤토리·pyc 제거 [C4, M7, PY-19] |
| 원장 변조 | head+앵커+runs 교차 [C1, C2] |
| in-process 위조 | handle/fd/경로 nonce, `B016`/`B025`, `assurance` [M10] |
| Windows | `taskkill`·`normcase`·handle nonce·posix 전용 mode 검사 [m3] |
| 큰 저장소 | 스캔·복사 상한, `--plan-only` |
| flaky | `repeat`, hashseed/TZ, `Q_FLAKY` |
| 상태 분실 | `E_LEDGER_TAMPERED`로 정직히 실패, CI 보관 |
| 의미 없는 단언 | 계약·사람 리뷰, 라운드 소진 [PY-03] |

---

## 22. 범위 밖 (v1/v2)

에이전트 실행·학습, 커널 샌드박스, 비파이썬 1급, 웹 UI·자동 머지, 모노레포 서브트리, 변이 검사, `mode:"feature"`, 리포트 서명.

---

## 23. 감사 대응표

| 감사 | 위치 |
|---|---|
| A-01~A-12 | §8.6, §9.1, §9.4, §8.2~8.3 |
| B-01/B-02/B-12 | §10.1, §11.4, `B012` |
| B-04/B-10 | §8.1, `B022`, J4 |
| B-05/B-06/B-07/B-08/B-09 | `B008`, J1, `B023`, §10.1 `import_closure`, `B011`/`B024` |
| B-11/B-15/B-16/B-18 | §11.2, §8.5, §9.4 |
| B-13/B-22 | §8.1, §11.3, §11.7 |
| C-01/C-03/C-04/C-08 | §6.6, §9.8, §10.2, §11.3 |
| D-01~D-14 | §7.1~7.8, §8.2 |
| E-01~E-09 | §13 |
| F-01~F-07 | §14 |
| G-01~G-07 | §6.2, §6.6 |
| H | §16.3, §18 |
| I-01~I-05 | §2, §3.3, §7.1, §20.9 |
| **C1** | §13.2(head·runs 교차), §18-47 |
| **C2** | §13.3(기본 앵커·체인), §11.1 S0, §18-48 |
| **C3** | §9.4 표, §9.1, §18-10 |
| **C4** | §10.1 `import_closure`, §9.7 우선순위, §18-36 |
| **M1/M2/M4** | §8.5, §9.4, §8.6 |
| **M3** | §7.3 프로브 |
| **M5** | §6.6 |
| **M6** | §11.7 패치 모드 |
| **M7** | §10.2, §11.4 |
| **M8** | §6.2 플레이스홀더, §7.4 |
| **M9** | §10.5, §14.2 `attempt issue` |
| **M10** | §7.5 |
| **M11** | §9.1, §9.3, `B026` |
| **M12** | §18-10·36·37·39·47 |
| **M13** | §8.1 |
| **m1~m6** | §16.3·18(61), §14.4, §11.2, §13.4, §5·11.3, §8.5 |
| **N1** | §9.1 `ASSERTION_TIER`, §9.4, §18-55~57 |
| **N2** | §9.7 `test_only`, §10.1, §18-58·59 |
| **N3** | §7.5 가드 플러그인, §18-60 |
| **N4** | §10.7, §14.2, §18-61 |
| **N5** | §13.3 `V_UNANCHORED`, §15.2 |
| **s1~s6** | §13.3, §7.3·8.2, §13.3, §10.2, §11.6, §10.5 |
| **N2′** | §6.1 `under_test`, §9.7, §10.1, §18-58 |
| **N3′** | §6.2 `exec_plan`, §8.2, §8.6, §18-60 |
| **t1~t4** | §16.3, §10.7, §9.4, §17 `test_perf.py` |

---

## 24. v2 범위 밖 후보

변이 검사, `mode:"feature"`, git blob 앵커, 모노레포, pytest 수집기 수준 ID, 리포트 서명.

---

## 25. 참고

- ExecCritic — https://arxiv.org/abs/2609.09133 · https://github.com/MSR-Orchard/execcritic
- 원문 — `downloads/threads_20261205_3.md` §2
- 실측 — `handoffs/🔎-검증-3-exec-critic-감사/{AUDIT-CHECKLIST.md, AUDIT-REPORT.md, AUDIT-REPORT-v2.md, fixtures/measured.json}`
- pytest exit codes — https://docs.pytest.org/en/stable/reference/exit-codes.html
- 관련 — `repos/merge-gate`, `repos/py-codegraph`

---

## 26. 변경 이력

| 날짜 | 버전 | 변경 |
|---|---|---|
| 2026-12-05 | v1.0 | 최초 계약 |
| 2026-12-05 | v1.1 | 실측 47건 반영(4층·폐쇄집합·트리 킬·pyc·원장 위치) |
| 2026-12-05 | **v2.0** | AUDIT-REPORT 전건 반영: C1 꼬리 절단(head·앵커·runs 교차), C2 앵커 기본 ON·체인, C3 프레임 소유자 판정, C4 전체 임포트 폐쇄, M1~M13(junit name 매칭·message 접두·툴체인 프로브·rc 표·해시 정본·패치 적용·인벤토리·exec_plan 상대화·발급 토큰·nonce handle·required skip·코퍼스 5종·플래그 통합), m1~m6(케이스 54·audit=1·posix mode·stale lock·runs 상한·xfail 문구) |
| 2026-12-05 | **v2.1** | AUDIT-REPORT-v2 반영: N1 `ASSERTION_TIER`(`Failed`·`OutcomeException`) + `failed ∧ frame_owner==source`, N2 `test_only` 기준 스코프 표(모듈 언더 테스트 허용), N3 하네스 소유 pytest 가드 플러그인 리포트(L3), N4 `--qualification` HMAC·run·해시 4조건, N5 `--allow-no-anchor` PASS → exit 7(`V_UNANCHORED`), s1~s6(verify 앵커 append·pytest>=7 프로브·`E_ANCHOR_IN_REPO`·인벤토리 전체 walk·exclude∩editable 우선순위·토큰 7일), 코퍼스 61 |
| 2026-12-05 | **v2.2** | AUDIT-REPORT-v2.1 반영: N2′ 번들 `under_test[]` 필수 필드 + `closure = test_closure − under_test` 기반 스코프 판정(`W_SUSPECT_UNDER_TEST`), N3′ 가드 플러그인을 §6.2 `exec_plan`·§8.2 실행 형식에 배선하고 §8.6 L3를 가드 리포트로 교체(collect-only는 리포트 미기록), t1~t4(pytest 미설치 SKIP 표기·`--plan-only` 무기록·`Failed:` pytest 전용·임포트 그래프 성능 예산) |
| 2026-12-05 | **v2.3** | r1~r5 정리: §6.1 예시 `under_test: ["shop/**"]`, `W_SUSPECT_UNDER_TEST`에서 `__init__.py` 제외(r2), 가드 플러그인 경로를 `${SANDBOX}/runner`로 통일(r3), §18-59 `closure` 용어(r4), §6.2 플레이스홀더에 `${RUNNER}`·`${NONCE_FD}`·`${NONCE_HANDLE}` 명시(r5) |
