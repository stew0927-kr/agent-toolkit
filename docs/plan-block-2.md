# 코딩 Plan — B6 `dev-gate` (동결-격리 개발 루프 게이트)

- 작성일: 2026-12-11
- 입력: `docs/integration-blocks-design.md` §1 B6, §3.2, §4.2
- 기준 커밋: `agent-toolkit` `refactor/audit-polish-all-13-tools` (`1efcec8`)
- 형식: `docs/plan-block-1.md`와 같다(코드 행 번호 인용, 실제 인자 형태, 미확인은 §12로 분리)

## 목차

| § | 제목 | 핵심 산출 |
|---|---|---|
| 0 | 한 장 요약 | 무엇을 만드나, 코드로 확인해 설계를 바꾼 사실 4개, M0~M4 |
| 1 | 범위 | 하는 것·비목표, 기존 4개 도구 무수정 계약, 지원 환경 |
| 2 | 아키텍처 개요 | 도구별 판정 행렬(무엇을 잡고 못 잡나), 프로세스 경계, 실행 모드 3개 |
| 3 | 디렉터리 구조 | 파일별 책임·LOC |
| 4 | 결합 방식 결정 | Q1 테스트 위임, Q4 모노레포 단위, Q5 순환 비교 기준 |
| 5 | 데이터 모델과 계약 | `dev-gate.json`, 판정 모델·결합 행렬, 종료 코드 번역표, 출력 |
| 6 | 모듈별 상세 설계 | collect·judge·bundle·translate·procs·testrun·report·doctor·selftest·cli |
| 7 | CLI/라이브러리 API | 명령 표, 실제 인자 예시 4개 |
| 8 | 에지케이스 | 상황/기대 동작/근거/테스트 이름 |
| 9 | 테스트 전략 | 판정 행렬 전수, 임시 git 저장소 7케이스, selftest S01~S12, CI |
| 10 | 구현 순서 | M0~M4 산출물·검증 명령·LOC |
| 11 | 수용 기준 | 명령으로 판정하는 체크리스트 |
| 12 | 위험·미확인 | 훅 런타임 확인/미확인 구분 |
| 13 | tech-archive 문서 → 모듈 매핑 | |
| 14 | 자체 점검 | 설계서 §4.2 질문 8개 |

## 0. 한 장 요약

**무엇을 만드는가.** 새 폴더 `dev-gate/`에 표준 라이브러리만 쓰는 어댑터 CLI 하나를 만든다. 에이전트가 만든 코드 변경 하나를 받아 `py-codegraph`(영향 테스트·순환), `exec-critic`(동결 테스트 자격·무결성·판정), `merge-gate`(diff 가드·4겹 격리 테스트·완료 기준)를 **서브프로세스로** 부르고, 세 결과를 **판정 하나**(`PASS 0 / WARN 10 / BLOCK 20 / NEEDS_HUMAN 40 / ERROR 2`)와 "누가 잡았나"(`caught_by[]`)로 합친다. 진입점은 둘이다: 루트 CI의 PR job 1개(권위 있는 판정)와 `agent-hooks`의 `stop_gate.checks[]`(빠른 사전 경고). 보장은 네 가지다. ① 번들(동결 테스트) 없는 변경에는 PASS가 나오지 않는다. ② 판정 불가(exec-critic 6·9, merge-gate `trustworthy=false`)는 PASS로 접히지 않는다. ③ 어떤 하위 도구가 BLOCK이면 다른 도구 결과와 관계없이 BLOCK이다. ④ 기존 4개 도구 코드는 한 줄도 바꾸지 않는다.

**코드로 확인해 설계서를 바꾼 사실 4개**

1. **`--test-report`만 넘기면 `merge_ready`부터 거짓이다.** `merge_ready`는 `isolation_ran`(격리 결과가 있고 실행됐고 제자리 실행이 아님)을 요구한다(`merge_gate/evaluator.py` 486~494행). `--test-report`만 주고 `--isolation-report`·`--test-command`가 없으면 `isolation=None`(`cli.py` 151~156행)이라 `--trust-report`를 줘도 `merge_ready=false`다. 위임하려면 어댑터가 exec-critic 샌드박스 결과를 merge-gate 4겹 격리 보고서로 **위조**해야 한다 → 위임하지 않는다(§4.1).
2. **exec-critic `verify`는 CI에서 돌릴 수 없다.** 원장·앵커가 작업 트리 밖 상태 디렉터리에 있고, 앵커가 없으면 `E_ANCHOR_MISMATCH`(exit 8)로 멈추며(`exec_critic/verify.py` 421~451행), `--allow-no-anchor`면 PASS여도 exit 7이다(README 117행). 또 `verify`는 호출마다 **라운드를 소모**하고 기본 5회를 넘으면 `EXHAUSTED`(exit 4)다(`verify.py` 11·484~490행). → CI는 `qualify`(base에서 실패하는지 재확인) + `audit`(동결 무결성, 라운드 미소모) + merge-gate 격리 테스트로 판정하고, `verify`는 에이전트 로컬의 `full` 모드에서만 부른다(§2.3).
3. **`.exec-critic/`는 루트 `.gitignore`에 있다**(30행). `audit`이 읽는 미러 `.exec-critic/FROZEN_BUNDLE.json`(`audit.py` 11~16행)은 커밋되지 않는다 → 동결 커밋에 `bundles/<ISSUE>.frozen.json` 사본을 넣고 CI에서 미러 자리로 복사한다(§6.4). `.codegraph/`도 31행에 이미 있어 Q5의 "커밋하지 않는다"는 기존 규칙으로 지켜진다.
4. **`stop_gate`는 체크의 0 아닌 종료를 모두 거부로 본다**(`agent_hooks/guards.py` 897~904행). 그리고 `stop_hook_active`면 무조건 통과시킨다(839~840행) — 훅은 **한 번 더 일하게 만드는 것**까지만 한다. → 훅 모드는 BLOCK만 0 아닌 코드로 내고(WARN 10을 그대로 내면 모든 Stop이 막힌다), 권위 있는 판정은 CI가 한다.

**2주 마일스톤**

| M | 기간 | 산출물 | 검증 명령 | 끝났다고 말할 수 있는 증거 |
|---|---|---|---|---|
| M0 | D1~D2 | 골격, `errors.py`·`config.py`·`translate.py`(4개 도구 번역표 데이터)·`judge.py`(결합 규칙) | `cd dev-gate && python -m unittest tests.test_translate tests.test_judge tests.test_config -v` | §5.3 번역표 모든 행 테스트, §5.2 결합 행렬 전수(조합 수는 §9.1) + 불변식 J1~J5 속성 테스트 통과 |
| M1 | D3~D5 | `procs.py`·`tools.py`·`units.py`·`collect.py`·`bundle.py`·`testrun.py`·`report.py`·`cli.py check` + 가짜 도구 | `python -m unittest tests.test_procs tests.test_units tests.test_bundle tests.test_testrun tests.test_collect_fake -v` | 가짜 도구 시나리오 24개 통과. 단락 규칙 S1~S4(§6.2)와 모드별 호출 집합이 호출 로그로 확인됨 |
| M2 | D6~D8 | 임시 git 저장소 픽스처 + 실제 3도구 통합 7케이스(단독 실행 결과 동시 기록) | `DEV_GATE_REQUIRE_TOOLS=1 python -m unittest tests.test_integration_real -v` | 케이스 ②에서 merge-gate 단독 exit 0 + dev-gate BLOCK(`caught_by=[exec-critic]`), ③에서 exec-critic 단독 exit 0 + dev-gate BLOCK(`caught_by=[merge-gate]`) |
| M3 | D9~D10 | `doctor.py`·`selftest.py`·`explain`, 훅 fast 모드 + agent-hooks 연결 예시, Windows 대응 | `python -m dev_gate selftest` · `python -m dev_gate doctor --json` (ubuntu·windows) | 두 OS selftest 12/12(+hook 스타일 12). 훅 리플레이(`agent-hooks run stop-gate`, AC17)에서 fast 모드 BLOCK → `stop-check-failed`, WARN → `stop-ok` |
| M4 | D11~D14 | `README.md`·`docs/ARCHITECTURE.md`, 루트 `ci.yml` PR job 1개 + 도구 목록 1행, 도그푸딩 집계(`reports/dogfood.md` 틀) | 루트 CI green + 이 저장소 PR 1건에서 `dev-gate` job 로그 | CI 매트릭스에 `dev-gate`가 돌고, PR job이 판정 요약을 `GITHUB_STEP_SUMMARY`에 남김 |

## 1. 범위

### 1.1 하는 것

- `dev-gate check`: 변경 하나(범위 `base...HEAD`, staged, 또는 작업 트리)를 판정. 모드 `full`(로컬, verify 포함)·`ci`(verify 대신 qualify+audit)·`fast`(Stop 훅, 테스트 없음).
- 설정 `dev-gate.json`(정책·도구 위치·모드별 시간 상한).
- 모노레포 단위 처리: 바뀐 파일을 도구 폴더별로 나눠 py-codegraph를 폴더마다 돌리고, merge-gate 격리 안의 테스트도 폴더별로 실행(`testrun.py`).
- 순환 비교: base의 순환 목록을 base 체크아웃으로 만들어 "새 순환만 BLOCK".
- 번들 처리: 번들·동결 사본이 PR 안에서 어떻게 들어왔는지 검사(동결 커밋 규칙), CI용 미러 복원.
- `doctor`, `selftest`(가짜 도구), `explain`(지난 판정의 근거를 사람 말로).
- 판정 리포트: JSON 한 개 + Markdown 한 개 + CI 로그용 텍스트.

### 1.2 하지 않는 것(비목표)

- **기존 4개 도구 수정**(아래 §1.3). 위 사실 2·4도 고치지 않고 우회한다.
- 번들 작성·`attempt issue` 토큰 발급 자동화. 토큰은 사람이 발급한다(exec-critic README 43~45행). dev-gate는 번들 파일을 **읽기만** 한다.
- 테스트 프레임워크 확장. unittest 기준(루트 CI 관례 "pytest 설치는 하지 않는다", `ci.yml` 6~7행). pytest 번들은 exec-critic이 지원하지만 dev-gate의 `testrun.py`는 unittest만 실행한다.
- TS·JS 등 비파이썬 영향 분석. 파이썬이 아닌 변경은 merge-gate diff 가드만 받는다(§8 E09).
- PR 코멘트 작성·라벨 변경 같은 GitHub 쓰기. CI job은 `GITHUB_STEP_SUMMARY`와 아티팩트만 남긴다.
- 리뷰어 지정·자동 머지.

### 1.3 "기존 4개 도구 무수정" 계약과 예외 규칙

| 규칙 | 내용 |
|---|---|
| 계약 | `py-codegraph/`·`exec-critic/`·`merge-gate/`·`agent-hooks/` 아래 파일은 이 작업 diff에 **0줄**. 나머지 9개 도구도 마찬가지(13개 전부 0줄) |
| 예외 1 | 루트 `README.md` "이미 이관된 도구" 표 1행 |
| 예외 2 | 루트 `.github/workflows/ci.yml`: `TOOLS`에 `dev-gate` 1행 + 의존 블록 1개(§9) + PR 전용 job 1개 |
| 예외 3 | 루트 `merge-gate.json`(새 파일, 이 저장소용 정책). merge-gate의 기본 설정은 바꾸지 않는다 |
| 예외 4 | `bundles/` 디렉터리(새로, `README.md` 1개만). 번들은 실제 이슈가 생길 때 별도 커밋 |
| 위반 시 | 하위 도구 동작 문제는 `dev-gate/docs/UPSTREAM.md`에 재현 절차만 기록 |

### 1.4 지원 환경

| 항목 | 값 |
|---|---|
| 파이썬 | 3.10+(py-codegraph가 3.10 미만이면 exit 5, `cli.py` 157~160행). 3.11+ 전용 API 금지 |
| OS | Linux, Windows 10/11(PowerShell·Git Bash). macOS는 테스트만 |
| 외부 패키지 | 0. git은 필수(2.30+ — `git worktree add --detach` 사용) |
| 네트워크 | 0. 테스트는 임시 git 저장소만 |
| 하위 도구 | 같은 모노레포의 `py-codegraph`·`exec-critic`·`merge-gate`(필수), `agent-hooks`(훅 진입점을 쓸 때만). SQLite FTS5 필요(py-codegraph, 없으면 exit 5) |

## 2. 아키텍처 개요

### 2.1 판정 행렬 — 각 도구가 무엇을 잡고 무엇을 못 잡나

| 실패 유형 | py-codegraph | exec-critic | merge-gate | dev-gate가 합친 결과 |
|---|---|---|---|---|
| 동결 테스트 단언 약화(같은 흐름이 패치·테스트를 함께 씀) | 못 잡음 | **잡음** — `V_FROZEN_MODIFIED` exit 7(`errors.py` 74행) | 못 잡음 — `allow_paths`에 `tests/**`가 있으면 범위 통과, 약해진 테스트는 통과 | BLOCK, `caught_by=[exec-critic]` |
| 약한 테스트를 처음부터 동결(base에서도 통과) | 못 잡음 | **잡음** — `qualify` `Q_BASE_PASS` exit 5(`errors.py` 41행) | 못 잡음 | BLOCK |
| 하드코딩된 시크릿 | 못 잡음 | 못 잡음 | **잡음** — `SECRET_AWS` 등 critical(`diff_guard.py` 24~35행) → gate block(`model.py` 54~57행) | BLOCK, `caught_by=[merge-gate]` |
| `DONE:`/`EVIDENCE:` 없음 | 못 잡음 | 못 잡음 | **잡음** — `DONE_LINE_MISSING` major(`evaluator.py` 280~303행) → WARN | WARN |
| 편집 범위 밖 수정 | 못 잡음 | **잡음** — `V_OUT_OF_SCOPE` exit 7 | 부분 — `allow_paths`·`deny_paths` 기준(`diff_guard.py` 630~652행) | BLOCK |
| 공유 헬퍼 변경이 다른 모듈 테스트를 깸 | **찾음** — `affected` 역의존 테스트 | 못 잡음(`p2p`는 사람이 쓴 목록) | 그 테스트를 돌려야만 잡음 | `affected`를 merge-gate 테스트 명령에 넣어 실행. 번들에 없으면 WARN `uncovered_tests` |
| 새 순환 임포트 | **잡음** — `cycles` exit 1(`cli.py` 296~305행) | 못 잡음 | 못 잡음 | base와 비교해 새 것만 BLOCK |
| 테스트 0개 실행인데 exit 0 | 못 잡음 | **잡음** — L3 리포트·기대 ID 전원(README 108~111행) | **잡음** — `TESTS_NOT_RUN` major(`evaluator.py` 426~434행) | WARN 이상 |
| 테스트 하네스·원장 변조 | 못 잡음 | **잡음** — exit 8 | 부분 — L3 읽기 전용 해시(`isolation.py` 3~6행) | BLOCK |
| 리뷰 용량 초과(400줄) | 못 잡음 | 못 잡음 | 부분 — `ADDED_LINES_LARGE`는 5000줄 기준(`config.py` 56행, `diff_guard.py` 817~821행) | dev-gate 자체 검사 WARN |
| 인덱스가 낡아 영향 범위를 잘못 말함 | **잡음** — `status --strict`(`S_STALE_*`, `codes.py` 59~61행) | — | — | BLOCK(낡은 그래프로 영향 범위를 말하지 않음) |

이 표가 결합의 근거다. 어느 한 열도 혼자서는 모든 행을 잡지 못한다. 첫 행과 세 번째 행은 §9.2 통합 케이스 ②·③으로 **단독 실행 결과까지** 남긴다.

### 2.2 프로세스 경계

```text
   CI PR job (권위)                     agent-hooks stop_gate.checks[] (사전 경고)
   python -m dev_gate check --mode ci   python -m dev_gate check --mode fast --exit-style hook
                 │ argv                                 │ shell=True, timeout (guards.py 811~828)
                 ▼                                      ▼
 ┌──────────────────────────── dev-gate check (어댑터 프로세스) ─────────────────────────────┐
 │ config → collect(⓪ git diff → units) → [py-codegraph] → [exec-critic] → [merge-gate]    │
 │        → judge(결합) → report(JSON·MD·텍스트) → exit                                       │
 └───┬──────────────────────┬────────────────────────────┬──────────────────────────────────┘
     │(S) 도구 폴더마다      │(S)                          │(S) 저장소 루트 1회
     ▼                      ▼                             ▼
 py-codegraph            exec-critic                   merge-gate check --range B..H
 --root <tool>           qualify/audit(ci)               --test-command "python dev-gate/run_tests.py …"
 --db <tool>/.codegraph  verify(full)                    --config merge-gate.json --json --markdown
 update/status/          --repo <루트>                         │ 4겹 격리 복사본 안에서
 cycles/affected         상태: <state> (트리 밖)                ▼
 + base worktree 인덱스  미러: .exec-critic/ (ignored)     testrun: 도구 폴더별 unittest
   ($DG_CACHE)                                             (cwd=도구, PYTHONPATH=도구:가드)
```

### 2.3 실행 모드 3개

| 단계 | `full`(로컬, 에이전트 작업 후) | `ci`(PR job) | `fast`(Stop 훅) |
|---|---|---|---|
| ⓪ 변경 수집 | `base...HEAD` + 작업 트리 | `base...HEAD` | 작업 트리(`git diff HEAD` + 추적 안 된 파일) |
| ① py-codegraph | update·status·cycles(+base 비교)·affected | 같음 | `update --fast`·cycles(base 캐시 있을 때만 비교, 없으면 head만 보고 새 순환 판단 보류 → 정보만) |
| ② exec-critic | 번들 있으면 `verify`(라운드 소모) | 번들 있으면 `qualify`(base 재확인) + `audit` | 미러 있으면 `audit`(라운드 미소모) |
| ③ merge-gate | `check --range` + 격리 테스트(frozen∪p2p∪affected) | 같음 | `check --paths <변경 파일>` 테스트 없음 |
| ④ 리뷰 용량 | 검사 | 검사 | 생략 |
| 시간 상한 | 없음(기본 1800초) | job `timeout-minutes` 안 | `hook.deadline_s` 기본 100초 |
| 종료 코드 스타일 | `plain`(0/10/20/40/2) | `ci`(PASS·WARN→0) | `hook`(BLOCK만 20, 나머지 0) |

### 2.4 왜 어댑터 1개 + 도구별 상태인가

1. **상태의 주인이 다르다.** py-codegraph 인덱스는 도구 폴더 안 `.codegraph/`(gitignore), exec-critic 원장·앵커는 작업 트리 밖 상태 디렉터리(README 116행), merge-gate는 상태 없음(매번 임시 격리 디렉터리, `isolation.py` 274행). 한 저장소로 모을 대상이 없고, 모으면 exec-critic의 "앵커는 저장소 밖"(`verify.py` 439~440행 `E_ANCHOR_IN_REPO`)을 어긴다.
2. **CLI·종료 코드가 공개 계약이다.** 네 도구 모두 README에 종료 코드표가 있다. import하면 `evaluate()`·`verify()` 같은 내부 시그니처가 어댑터 의존이 된다(설계서 P1).
3. **격리는 하위 도구 프로세스가 책임진다.** merge-gate의 L4는 `sitecustomize.py`를 `PYTHONPATH`에 넣어 감사 훅을 건다(`isolation.py` 279~280·147행). 같은 프로세스에서 부르면 이 경계가 무의미해진다.
4. **실패 격리.** 하위 도구가 죽어도 어댑터는 종료 코드로 받아 ERROR로 번역한다(fail-closed).

## 3. 디렉터리 구조

```text
dev-gate/
├── README.md                    사용법·모드·종료 코드·번들 워크플로·한계                    ~220줄
├── dev-gate.json                이 저장소용 설정 예시                                        ~50
├── bin/
│   ├── dev-gate                 POSIX 래퍼                                                   ~10
│   └── dev-gate.cmd             Windows 래퍼(py -3 → python)                                 ~15
├── run_tests.py                 merge-gate 격리 안에서 실행되는 진입 파일(testrun 호출만)     ~25
├── dg.py                        설치·PYTHONPATH 없이 부르는 런처(훅 명령용, 자기 폴더를 sys.path에) ~10
├── dev_gate/
│   ├── __init__.py / __main__.py  __version__, python -m dev_gate                            ~20
│   ├── cli.py                   argparse: check/doctor/selftest/explain, 종료 코드 스타일    ~200
│   ├── config.py                dev-gate.json 로드·검증(모르는 키 오류)                      ~200
│   ├── errors.py                DGError 계층, 판정 상수, 우선순위                            ~60
│   ├── procs.py                 서브프로세스: 마감 시각·트리 종료·출력 상한·UTF-8·env        ~200
│   ├── tools.py                 도구 탐색(env→옵션→형제 폴더→PATH), argv 조립               ~140
│   ├── units.py                 바뀐 파일 → 도구 폴더 단위, 루트 파일 분류                   ~120
│   ├── collect.py               ⓪~④ 실행 순서·단락 규칙·base 순환 비교                       ~380
│   ├── bundle.py                번들 탐색·동결 커밋 규칙·미러 복원·qualify/audit/verify 조립 ~220
│   ├── testrun.py               격리 안 테스트 계획 실행(폴더별 unittest, 요약 줄)           ~140
│   ├── translate.py             4개 도구 종료 코드 → 체크 결과(데이터 테이블)               ~200
│   ├── judge.py                 체크 결과 → 블록 판정(우선순위·상한·caught_by)              ~200
│   ├── report.py                JSON·Markdown·텍스트·GITHUB_STEP_SUMMARY                      ~200
│   ├── doctor.py                D01~D12                                                       ~170
│   └── selftest.py              가짜 도구 S01~S12                                             ~200
├── tests/
│   ├── fakes/fake_tool.py       4개 도구 흉내(각본 JSON), 호출 로그                           ~150
│   ├── fixtures/mini_repo.py    임시 git 저장소 생성기(패키지 1개 + 테스트 3개)               ~180
│   ├── test_translate.py · test_judge.py · test_config.py                                    ~520
│   ├── test_procs.py · test_units.py · test_bundle.py · test_testrun.py                      ~480
│   ├── test_collect_fake.py     가짜 도구 시나리오 24개                                       ~420
│   ├── test_integration_real.py 실제 3도구 7케이스 + 에지케이스                               ~420
│   └── test_cli_doctor.py                                                                     ~160
├── docs/
│   ├── ARCHITECTURE.md          §2·§5의 구현 확정본(번역표·결합 행렬 정본)                  ~220
│   └── UPSTREAM.md              하위 도구 동작 기록                                           ~60
└── reports/
    └── dogfood.md               2주 도그푸딩 집계(§14 Q8)
```

| 파일 | 왜 필요한가 |
|---|---|
| `units.py` | 13개 폴더마다 `tests/` 패키지가 있어 루트 단위로는 모듈 이름이 충돌한다(§4.2). 폴더 경계를 한곳에서 정한다 |
| `collect.py` | 단락 규칙(무엇이 실패하면 뒤를 생략하나)과 모드별 생략을 한 상태 기계에 둔다 |
| `bundle.py` | exec-critic의 상태·미러·토큰 위치 규칙이 CI와 로컬에서 다르다(§0 사실 2·3). 그 차이를 한 모듈에 가둔다 |
| `testrun.py` + `run_tests.py` | merge-gate는 명령 하나를 격리 복사본 루트에서 실행한다. 폴더별 `cwd`·`PYTHONPATH`가 필요한 이 저장소 테스트를 그 명령 하나로 돌린다 |
| `translate.py` / `judge.py` | "도구 코드 → 체크 결과"와 "체크 결과들 → 판정"을 분리해 표 두 개(§5.3·§5.2)와 1:1로 대조한다 |

**LOC 추정**: 패키지 약 2,690줄(진입 파일 2개 포함), 테스트 약 2,330줄. 설계서 §1 B6의 "450~600 LOC"는 `check`·합산기·리포트만 센 값이다. 모노레포 단위 처리(`units`·`testrun`)와 CI용 번들 경로(`bundle`)가 설계 이후 추가됐다.

## 4. 결합 방식 결정 (설계서 §4.2 Q1·Q4·Q5 답)

### 4.1 테스트 실행 위임 — **결정: 위임하지 않는다. 테스트는 merge-gate 격리에서 다시 돈다. `--trust-report`는 쓰지 않는다**

**코드로 확인한 사실(merge-gate)**

| 행 | 내용 | 결과 |
|---|---|---|
| `cli.py` 149 | `trusted_reports = bool(args.trust_report)` — 이 플래그만이 외부 보고서를 신뢰로 표시 | |
| `cli.py` 151~156 | `--test-report`가 있으면 `load_test_report(…, trusted=trusted_reports)`. 격리 결과는 `--isolation-report`나 `--test-command`가 **함께** 있을 때만 생김 | `--test-report` 단독 → `isolation=None` |
| `evaluator.py` 447~449 | `isolation is None` → `ISO_NOT_EXECUTED`(minor), isolation gate `warn` | 판정 WARN |
| `evaluator.py` 486~494 | `merge_ready = … and isolation_ran`, `isolation_ran = isolation is not None and executed and not in_place` | **`--trust-report`를 줘도 `merge_ready=false`** |
| `evaluator.py` 503~511 | `trustworthy = merge_ready and isolation_ok and ran_ok and done.evidence_verified and test_summary.trusted and isolation is not None and isolation.trusted` | 신뢰하려면 테스트·격리 **두 보고서 모두** `--trust-report`로 신뢰 표시 필요 |
| `evaluator.py` 529~537 | `merge_ready`인데 신뢰 불가면 이유에 "external report (use --trust-report)" | |
| `cli.py` 104~118 | `--isolation-report`는 `layers`·`ok`·`violations`를 **보고서에 적힌 그대로** 받음 | 내용 검증 없음 |

**선택지 비교**

| 선택지 | 결과 | 문제 |
|---|---|---|
| A. exec-critic 결과 → `--test-report`만 | `merge_ready=false`, WARN | PASS가 영원히 안 나옴 |
| B. A + 어댑터가 `--isolation-report`를 만들어 `--trust-report` | `trustworthy=true` 가능 | exec-critic 샌드박스(`git archive` 복사 + pyc 제거 + env 화이트리스트 + 프로세스 그룹 킬, README 114~115행)는 merge-gate의 L3(원본 해시 전후 비교)·L4(감사 훅 `sitecustomize`)와 **다른 보장**이다. 어댑터가 `layers: {workdir, env, readonly, state: true}`를 적는 것은 **검사하지 않은 층을 보증하는 위조**다. merge-gate가 기본값을 "판정만 반영, 신뢰 안 함"(`cli.py` 54행 도움말)으로 둔 이유를 어댑터가 무력화한다 |
| **C. 두 번 실행**(채택) | merge-gate가 자기 격리에서 실제로 돌려 `trusted=True`(기본값, `evaluator.py` 35행) | 테스트 시간 2배(로컬 `full` 모드) |

**근거 요약**: (1) B는 이 블록의 존재 이유(설계서 불변식 4, "어댑터가 신뢰를 대신 보증하지 않는다")를 깬다. (2) A는 쓸모가 없다. (3) 두 도구가 테스트에서 보는 것이 다르다 — exec-critic은 **동결 테스트의 L3 리포트와 기대 ID 전원 통과**(README 108~111행)를, merge-gate는 **원본 불변·상태 경로 접근**을 본다. 두 번 도는 것은 중복이 아니라 서로 다른 질문에 대한 답이다.

**이 결정이 만드는 새 위험과 완화**

| 위험 | 완화 |
|---|---|
| 테스트 시간 2배(로컬) | merge-gate 명령을 **좁힌다**: `frozen 테스트 ∪ p2p ∪ affected 테스트`만(§6.5). 전체 `-s tests`는 돌리지 않는다. CI 모드는 `verify`를 돌리지 않으므로 HEAD 테스트는 1회(merge-gate) + base 테스트 1회(`qualify`)다 |
| 두 실행의 결과가 갈림(exec-critic PASS, merge-gate 테스트 실패) | 갈림 자체를 신호로 쓴다: BLOCK + 체크 `DG-C33 RESULT_DIVERGENCE`(어느 쪽이 맞는지 사람이 봄). 흔한 원인은 격리 차이(네트워크·홈 경로)이므로 `explain`이 두 실행의 env 차이를 보여 준다 |
| merge-gate 격리 기본 타임아웃 600초(`config.py` 68행) | 루트 `merge-gate.json`에서 `isolation.timeout_s`를 CI job 시간 안으로. `fast` 모드는 테스트를 돌리지 않음 |
| 격리 복사본에 `.git`이 없다(`isolation.py` 31~32행 `COPY_IGNORE`) | git을 쓰는 테스트는 격리에서 실패할 수 있다 → 그런 테스트는 자기 임시 저장소를 만들어야 함(이 저장소 도구들의 기존 테스트 방식). 깨지는 테스트는 §12 U07로 M2에서 목록화 |

### 4.2 모노레포 단위 — **결정: py-codegraph 인덱스는 도구 폴더마다, exec-critic·merge-gate는 저장소 루트에 하나. `affected`는 폴더 경계를 넘지 않는다**

**왜 py-codegraph는 폴더마다인가**

1. **모듈 이름 충돌.** 13개 도구가 모두 `tests/` 패키지를 갖는다. 루트를 `--root`로 잡으면 `tests.test_cli`가 13개 생긴다. 각 도구의 테스트는 `working-directory: <도구>` + `PYTHONPATH: .`로 돈다(`ci.yml` test job). 즉 모듈 이름 공간이 **폴더 단위**다.
2. **도구끼리 import하지 않는다**(루트 README 원칙). 폴더를 넘는 역의존은 정의상 없다. 루트 인덱스는 존재하지 않는 간선을 찾느라 시간만 쓴다.
3. **py-codegraph 루트 해석 규칙**: `--root > 가장 가까운 .codegraph > .git > cwd`(`util.py` 192~206행). 폴더마다 `.codegraph/`를 두면 각 도구 안에서 수동으로 `py-codegraph affected …`를 불러도 같은 인덱스를 본다.

| 대상 | 단위 | 위치 | 커밋 |
|---|---|---|---|
| py-codegraph 인덱스(head) | 도구 폴더 | `<tool>/.codegraph/` | 안 함(루트 `.gitignore` 31행) |
| py-codegraph 인덱스(base) | 도구 폴더 × base SHA | `$DG_CACHE/codegraph/<tool>/<base-sha>-<pcg-ver>/` | 안 함(저장소 밖) |
| exec-critic 상태(원장·앵커·qualification) | 저장소 하나 | 작업 트리 밖 `--state-dir`(로컬) / `$RUNNER_TEMP/ec-state`(CI, qualify·audit 전용) | 안 함 |
| exec-critic 번들 | 이슈 하나 = **도구 폴더 하나** | `bundles/<ISSUE>.json` + 동결 사본 `bundles/<ISSUE>.frozen.json` | 함(동결 커밋, §6.4) |
| merge-gate 설정 | 저장소 하나 | 루트 `merge-gate.json` | 함 |
| merge-gate 실행 | PR 하나 | 임시 격리 디렉터리 | — |

**`affected` 경계 규칙**

| 바뀐 파일 | 처리 |
|---|---|
| `<tool>/**/*.py` | 그 도구 인덱스로 `affected`. 결과 테스트는 **그 도구의 테스트만** |
| `<tool>/` 아래 비파이썬(README·JSON·픽스처) | 영향 분석 없음. 그 도구의 테스트 중 파일 경로를 문자열로 참조하는 것은 찾지 않는다(정적 분석 한계 — §12 R06). 대신 그 도구의 `tests/` 전체를 **후보**로 올리고 `policy.nonpy_change_tests: "all"|"none"`(기본 `"all"`)로 정한다 |
| 루트 파일(`.github/workflows/ci.yml`, `README.md`, `docs/**`) | 영향 분석 없음, 테스트 추가 없음. `units.root_files`에 기록만. 루트 CI가 이미 "도구 밖 경로 → 전체"를 돈다(`ci.yml` select 단계) |
| 두 개 이상 도구 폴더 | 폴더마다 독립 처리. 번들은 그중 **하나**만 다룰 수 있다(번들의 경로가 한 폴더 안이어야 함, `DG-U021`). 나머지 폴더는 번들 없음 → 그 부분은 WARN 상한 |
| 새 도구 폴더(아직 `TOOLS`에 없음) | 폴더 안에 `<pkg>/__init__.py`가 있으면 도구로 간주(`units.py` 탐지). 없으면 루트 파일처럼 |

### 4.3 순환 비교 기준 — **결정: base 체크아웃(git worktree)으로 base 인덱스를 만들고, 결과를 캐시한다. 아티팩트는 쓰지 않는다**

| 선택지 | 장점 | 단점 |
|---|---|---|
| 아티팩트(main push마다 `cycles --json` 업로드, PR이 내려받음) | 빠름 | main CI는 **바뀐 도구만** 돈다(`ci.yml` select) → merge-base SHA에 해당 도구의 아티팩트가 없을 때가 많다. 아티팩트 조회에 토큰·API 필요. 로컬·Stop 훅에서는 쓸 수 없다 |
| **base 체크아웃**(채택) | merge-base에서 **항상** 정확. CI·로컬 같은 코드 경로 | 도구 폴더 하나당 `init` 1회(이 저장소 도구 크기면 수 초, M4에서 측정) |

**알고리즘**

```text
mb = git merge-base <base_ref> HEAD
for tool in units.touched_python_tools:
    key = (tool, mb, py-codegraph --version)
    if not cache.has(key):
        git worktree add --detach $TMP/base-<mb12> <mb>        # 한 번만, 도구들이 공유
        py-codegraph init --root $TMP/base-<mb12>/<tool> --db $DG_CACHE/…/graph.db --json
        py-codegraph cycles --root … --db … --json --max-report 10000 > cache/<key>/cycles.json
    base_cycles = load(cache/<key>/cycles.json)
    head_cycles = py-codegraph cycles --root <tool> --json --max-report 10000
    new = {canon(c) for c in head_cycles} − {canon(c) for c in base_cycles}
git worktree remove --force $TMP/base-<mb12>                    # finally
```

- `canon(c)`: 순환을 이루는 모듈 이름 목록을 사전순으로 가장 작은 모듈에서 시작하도록 **회전**한 튜플. 같은 순환이 다른 시작점으로 보고돼도 같게 본다.
- 판정: `new ≠ ∅` → BLOCK `DG-C11 NEW_CYCLE`. `new = ∅`이고 head에 순환 있음 → `policy.cycles_preexisting`(기본 `"warn"`, `"ignore"` 가능) — 설계서는 WARN. 어느 한쪽이 `truncated:true`면 WARN `DG-C12 CYCLE_COMPARE_INCOMPLETE`(`cli.py` 296~299행 페이로드의 `truncated`).
- 캐시: CI는 `actions/cache` 키 `dg-codegraph-<tool>-<mb>-<ver>`, 로컬은 `~/.cache/dev-gate`(Windows `%LOCALAPPDATA%\dev-gate\cache`). 캐시는 **최적화일 뿐** 없으면 다시 만든다.
- `.codegraph/`는 커밋하지 않는다: 루트 `.gitignore` 31행이 이미 막는다. 그래도 `git add -f`로 들어오면 dev-gate가 diff에서 `**/.codegraph/**`를 찾아 BLOCK `DG-C41 INDEX_COMMITTED`(merge-gate `deny_paths` 기본값에는 없으므로 dev-gate가 직접 본다).
- `fast` 모드는 worktree·`init`을 하지 않는다(훅 시간). base 캐시가 있으면 비교, 없으면 head 순환이 있어도 `info`로만 남긴다 — 새 순환의 BLOCK은 CI가 한다.

## 5. 데이터 모델과 계약

### 5.1 설정 파일 `dev-gate.json`

```json
{
  "version": 1,
  "repo": ".",
  "base_ref": "origin/main",
  "changed_paths": {
    "source": "range",
    "exclude": ["**/.codegraph/**"]
  },
  "tools": {"py-codegraph": null, "exec-critic": null, "merge-gate": null, "agent-hooks": null},
  "units": {"detect": "package-folders", "nonpy_change_tests": "all"},
  "bundle": {
    "dir": "bundles",
    "frozen_copy_suffix": ".frozen.json",
    "state_dir": null,
    "max_rounds_guard": 1,
    "require_for_agent_pr": false
  },
  "policy": {
    "max_lines": 400,
    "size_exclude": ["**/fixtures/**", "**/evals/**", "**/*.lock"],
    "cycles_preexisting": "warn",
    "cycle_max_report": 10000,
    "agent_branch_prefixes": ["agent/", "claude/"],
    "agent_labels": ["agent-pr"]
  },
  "merge_gate": {"config": "merge-gate.json", "done_file": "DONE.md"},
  "ci": {"mode": "ci", "exit_style": "ci", "cache_dir": null},
  "hook": {"fast_mode": true, "deadline_s": 100, "exit_style": "hook"},
  "timeouts": {"tool_call_s": 120, "full_total_s": 1800}
}
```

| 경로 | 타입 | 기본값 | 의미·검증 |
|---|---|---|---|
| `version` | int | 필수 1 | 다르면 `DG-E101` |
| `repo` | str | `"."` | 저장소 루트. `git rev-parse --show-toplevel`과 같아야 함(`DG-E102`) |
| `base_ref` | str | `"origin/main"` | `--base`가 이긴다. 해석 못 하면 ERROR `DG-T010` |
| `changed_paths.source` | `range`/`staged`/`worktree` | 모드별(§2.3) | ⓪ 변경 수집 방식 |
| `changed_paths.exclude` | glob[] | `["**/.codegraph/**"]` | 수집에서 뺄 경로. **판정 제외가 아니다** — `.codegraph`는 따로 BLOCK 검사(§4.3) |
| `tools.<name>` | str/null | null | 도구 위치(탐색 순위 2, plan-block-1 §4.2와 같은 규칙) |
| `units.detect` | `package-folders` | — | `<폴더>/<pkg>/__init__.py`가 있는 최상위 폴더를 도구 단위로 |
| `units.nonpy_change_tests` | `all`/`none` | `all` | 도구 폴더 안 비파이썬 변경 시 그 도구 테스트 전체를 후보로(§4.2) |
| `bundle.dir` | str | `"bundles"` | 번들 검색 위치 |
| `bundle.frozen_copy_suffix` | str | `".frozen.json"` | 동결 미러 사본 이름(§6.4) |
| `bundle.state_dir` | str/null | null | exec-critic `--state-dir`(로컬 `full` 모드). null이면 exec-critic 기본값 |
| `bundle.max_rounds_guard` | int ≥ 0 | 1 | `rounds_remaining`이 이 값 이하이면 `verify`를 부르지 않고 NEEDS_HUMAN(라운드를 dev-gate가 다 써버리지 않게, §8 E07) |
| `bundle.require_for_agent_pr` | bool | false | true면 에이전트 PR(§14 Q2)의 번들 없음 → NEEDS_HUMAN. 2주 도그푸딩 동안은 false |
| `policy.max_lines` | int ≥ 1 | 400 | 리뷰 용량(추가+삭제, 제외 경로 뺀 값) |
| `policy.size_exclude` | glob[] | 위 | 리뷰 용량 계산에서 뺄 경로. merge-gate `fixture_paths`(루트 `merge-gate.json`)도 자동 합집합 |
| `policy.cycles_preexisting` | `warn`/`ignore` | `warn` | base에도 있던 순환 처리 |
| `policy.cycle_max_report` | int | 10000 | `cycles --max-report`(기본 50이면 잘림, `cli.py` 105행) |
| `policy.agent_branch_prefixes` / `agent_labels` | str[] | 위 | 에이전트 PR 식별(§14 Q2) |
| `merge_gate.config` | str | `"merge-gate.json"` | merge-gate `--config` |
| `merge_gate.done_file` | str | `"DONE.md"` | merge-gate `--done-file` |
| `ci.mode` / `ci.exit_style` | — | `ci` / `ci` | `--mode ci`일 때 기본 |
| `ci.cache_dir` | str/null | null → `$DG_CACHE` → OS 기본 | base 인덱스 캐시 |
| `hook.fast_mode` | bool | true | 훅 호출은 `--mode fast` 강제 |
| `hook.deadline_s` | int 10~280 | 100 | fast 모드 전체 마감. agent-hooks 체크 타임아웃(기본 120, `config.py` 129행)보다 **작아야** 한다(D10 검사) |
| `timeouts.tool_call_s` | int | 120 | 하위 도구 호출 하나의 상한(merge-gate 격리 테스트 제외 — 그쪽은 merge-gate 설정) |

모르는 키는 `DG-E103`(오타 방지).

### 5.2 판정 모델

**체크 결과**: 모든 하위 단계는 `Check(id, tool, status, code, detail, cap)` 하나 이상을 낸다. `status ∈ {pass, warn, block, human, error, skip, info}`. `cap="warn"`이면 "이 체크 때문에 PASS는 될 수 없다"는 뜻이다(자기 자신은 warn).

| ID | 체크 | 출처 |
|---|---|---|
| `DG-C00` | 변경 수집(빈 diff면 `info`, 판정 PASS 불가 cap) | git |
| `DG-C10` | 인덱스 신선도 | py-codegraph `status --strict --json` |
| `DG-C11`·`C12`·`C13` | 새 순환 / 비교 불완전 / 기존 순환 | py-codegraph `cycles` × 2 |
| `DG-C14` | 영향 범위 불완전 | `affected --strict` exit 1 |
| `DG-C15` | 영향받지만 동결·p2p에 없는 테스트(`uncovered_tests`) | `affected` − 번들 |
| `DG-C20` | 번들 있음 | `bundle.py` |
| `DG-C21` | 동결 커밋 규칙 | `bundle.py` + git log |
| `DG-C22`·`C23`·`C24` | qualify / audit / verify | exec-critic |
| `DG-C30` | merge-gate 판정 | `check` exit |
| `DG-C31` | `merge_ready`·`trustworthy` | merge-gate JSON |
| `DG-C33` | 두 테스트 실행 결과 갈림 | exec-critic verify ↔ merge-gate tests |
| `DG-C40` | 리뷰 용량 | git numstat |
| `DG-C41` | 인덱스 커밋됨 | git diff |

**블록 판정과 우선순위**

| 판정 | exit(`plain`) | 뜻 |
|---|---:|---|
| `PASS` | 0 | 모든 체크 pass/info/skip, cap 없음, 번들 있음, merge-gate `trustworthy=true` |
| `WARN` | 10 | 머지는 사람이 판단 — 증거 부족(번들 없음·판정 불가·영향 불완전·리뷰 용량) |
| `BLOCK` | 20 | 하위 도구 하나 이상이 결정적으로 막음 |
| `NEEDS_HUMAN` | 40 | 도구가 아니라 사람의 결정이 필요(번들이 PR 안에서 바뀜, 라운드 소진, base 변경으로 재자격 필요) |
| `ERROR` | 2 | 사용법·환경·판정 불가(도구 없음, git 실패) |

**결합 규칙(`judge.py`)**: 우선순위 `BLOCK > NEEDS_HUMAN > ERROR > WARN > PASS`. 숫자 크기 순이 아님에 주의 — BLOCK이 ERROR를 이기는 이유: 한 도구가 판정 불가여도 다른 도구가 이미 결정적 결함을 찾았으면 그 결함은 사실이고, 고칠 일이 명확하다. NEEDS_HUMAN이 ERROR를 이기는 이유: 환경을 고쳐도 사람 결정이 여전히 필요하다. 그다음 **상한(cap)**: 결과가 PASS인데 `cap="warn"` 체크가 하나라도 있으면 WARN.

**불변식(속성 테스트로 고정)**

| ID | 불변식 |
|---|---|
| J1 | `DG-C20`이 pass가 아니면(번들 없음) 판정은 PASS가 아니다 |
| J2 | exec-critic 6·9, merge-gate `trustworthy=false`가 있으면 PASS가 아니다 |
| J3 | 어떤 체크든 `block`이면 판정은 BLOCK이다 |
| J4 | 번역표에 없는 (도구, 호출, 코드)는 `error`가 되고, `error`만으로는 PASS·WARN이 되지 않는다 |
| J5 | `caught_by`는 status가 `block`·`human`인 체크의 도구 집합과 정확히 같다(빈 `caught_by`의 BLOCK은 없다) |

**결합 행렬(대표 조합 — 전수는 §9.1)**

| # | 번들 | exec-critic | merge-gate exit / `merge_ready` / `trustworthy` | py-codegraph | 기타 | 판정 | `caught_by` |
|---:|---|---|---|---|---|---|---|
| 1 | 있음 | verify 0(또는 ci: qualify 0 + audit 0) | 0 / true / true | 새 순환 없음, 영향 완전 | ≤400줄 | **PASS** | [] |
| 2 | 있음 | 7 `V_FROZEN_MODIFIED` | 0 / true / true | — | — | **BLOCK** | [exec-critic] |
| 3 | 있음 | 0 | 20(SECRET) / false / false | — | — | **BLOCK** | [merge-gate] |
| 4 | 있음 | 1 FAIL | 20 | — | — | **BLOCK** | [exec-critic, merge-gate] |
| 5 | 없음 | 생략 | 0 / true / true | — | — | **WARN**(cap J1) | [] |
| 6 | 없음 | 생략 | 20 | — | — | **BLOCK** | [merge-gate] |
| 7 | 있음 | 6 INCONCLUSIVE | 0 / true / true | — | — | **WARN**(J2) | [] |
| 8 | 있음 | 0 | 10 / false / false(DONE 없음) | — | — | **WARN** | [] |
| 9 | 있음 | 0 | 0 / true / **false** | — | — | **WARN**(J2) | [] |
| 10 | 있음 | 0 | 0 / true / true | **새 순환** | — | **BLOCK** | [py-codegraph] |
| 11 | 있음 | 0 | 0 / true / true | 기존 순환만 | — | **WARN**(`cycles_preexisting:"warn"`) | [] |
| 12 | 있음 | 0 | 0 / true / true | `uncovered_tests` ≠ ∅ | — | **WARN** | [] |
| 13 | 있음 | 0 | 0 / true / true | status `S_STALE_FILES` | — | **BLOCK** | [py-codegraph] |
| 14 | 있음(PR 안에서 수정됨) | — | — | — | `DG-C21` 위반 | **NEEDS_HUMAN** | [dev-gate] |
| 15 | 있음 | 4 EXHAUSTED | 0 | — | — | **NEEDS_HUMAN** | [exec-critic] |
| 16 | 있음 | 도구 없음 | 0 / true / true | — | — | **ERROR** | [] |
| 17 | 있음 | 도구 없음 | 20 | — | — | **BLOCK**(J3가 ERROR를 이김) | [merge-gate] |
| 18 | 있음 | verify 0 | 0이지만 merge-gate 테스트 실패 보고와 갈림 | — | `DG-C33` | **BLOCK** | [dev-gate] |
| 19 | 있음 | 0 | 0 / true / true | — | 523줄 | **WARN** | [] |

`caught_by`의 `dev-gate`는 어댑터 자신의 체크(`DG-C21`·`C33`·`C41`)다.

**종료 코드 스타일**

| 판정 | `plain` | `ci` | `hook` | 이유 |
|---|---:|---:|---:|---|
| PASS | 0 | 0 | 0 | |
| WARN | 10 | **0** | **0** | CI: 번들 없는 PR이 대부분인 동안 WARN을 실패로 보면 모든 PR이 막힌다(§14 Q2). 훅: `stop_gate`가 0 아니면 거부(`guards.py` 898행) |
| BLOCK | 20 | 20 | 20 | |
| NEEDS_HUMAN | 40 | 40 | **0** | 훅에서 거부해도 에이전트가 해결할 수 없다(사람 결정). 메시지만 남긴다 |
| ERROR | 2 | 2 | **0** | 훅은 권위 있는 판정이 아니다(`stop_hook_active` 통과, `guards.py` 839~840행). CI가 ERROR로 실패시킨다. stderr에 `dev-gate: ERROR …`를 남겨 훅 로그에서 보이게 함 |

### 5.3 종료 코드 번역표

정본은 각 도구 소스다: py-codegraph `codes.py`(`EXIT_CODES` 8~15행, `GLOBAL_CODES` 17~30행, `S_CODES` 56~76행), exec-critic `errors.py`(5~14·17~127행), merge-gate `cli.py`(`EXIT_CODES` 27행, 예외 처리 293~306행), agent-hooks README 85~93행·`guards.py` 811~904행.

**(a) py-codegraph**

| 호출 | exit | 의미 | 체크 결과 |
|---|---:|---|---|
| `init`·`update` | 0 | 성공 | 다음 |
| `update` | 4 | `E_DB_MISSING`·`E_DB_SCHEMA`·`E_INDEX_INCOMPLETE` | `init --force` 후 1회 재시도. 두 번째도 실패면 `error`(설계서 "DB 삭제 → BLOCK"과 다름: 지운 DB는 다시 만들면 되는 상태 문제지 변경의 결함이 아니다) |
| 모든 호출 | 2 | `E_USAGE`·`E_TARGET_NOT_FOUND` 등 | `error`(`E_TARGET_NOT_FOUND`는 삭제 파일을 넘긴 dev-gate 버그 — 수집 단계에서 걸러야 함, §8 E06) |
| 모든 호출 | 3 | `E_DB_CORRUPT`·`E_DB_LOCKED`·`E_INTERNAL` | `error` |
| 모든 호출 | 5 | 파이썬 < 3.10, FTS5 없음 | `error`(doctor D04가 미리 잡음) |
| 모든 호출 | 130 | 중단 | `error` |
| `status --strict --json` | 0 | 문제 없음 | `DG-C10 pass` |
| `status --strict --json` | 1 | 문제 있음 → JSON의 문제 코드로 분기 | `S_STALE_*`·`S_MISSING_FILES`·`S_INDEX_INCOMPLETE`·`S_SCHEMA_MISMATCH`·`S_ORPHAN_ROWS`·`S_FK_VIOLATION`·`S_FTS_MISMATCH`·`S_UNRESOLVED_GAP`(severity `error`) → **`block`** "인덱스 낡음·손상". `S_CYCLE_HARD`·`W_*`만이면 → `pass`(순환은 `cycles` 비교가 판정 — `status --strict`는 기존 순환에도 1을 내므로 그대로 쓰면 모든 기존 순환이 BLOCK이 된다, README 14행) |
| `cycles --json` | 0 | 순환 없음 | 비교 입력 |
| `cycles --json` | 1 | 순환 있음 | 비교 입력 → `C11 block` / `C13 warn·skip` / `C12 warn` |
| `affected --strict --json` | 0 | 완전한 결과 | 테스트 목록 사용 |
| `affected --strict --json` | 1 | `W_RESOLVE_DEGRADED` 또는 `truncated`(`cli.py` 333~344행) | 테스트 목록은 쓰되 `DG-C14 warn` |

**(b) exec-critic** — 0·1·5·6·7·8을 포함한 전 코드. JSON의 `code`(예: `E_NOT_FROZEN`)로 세분한다.

| exit | 이름 | `verify`(full) | `qualify`(ci) | `audit`(ci·fast) |
|---:|---|---|---|---|
| 0 | OK | `C24 pass`. `already_done:true`면 재사용(라운드 미소모, `verify.py` 468~478행) | `C22 pass` | `C23 pass` |
| 1 | GATE_FAILED | `C24 block`(`V_TEST_FAILED`·`V_P2P_REGRESSION`·`V_FAILURE_SHAPE_CHANGED`) | — | `C23 block`(audit 차단, `audit.py` 88~89행) |
| 2 | USAGE | `E_NOT_FROZEN` → `C20` 번들 없음과 같게(`warn` + cap) / 그 밖(`E_IO`·`E_SCHEMA`) → `error` | 같음 | `E_NOT_FROZEN`(미러 없음, `audit.py` 12~13행) → `warn` + cap / 그 밖 `error` |
| 3 | INTERNAL | `error` | `error` | `error` |
| 4 | EXHAUSTED | `human`(사람이 새 attempt 발급) | — | — |
| 5 | REJECTED | `V_BASE_MISMATCH`(rebase로 base 변경) → `human` "재자격 필요" | `Q_*`(약한 테스트 `Q_BASE_PASS`, `Q_FLAKY` 등) → **`block`** | `V_BASE_MISMATCH` → `human` |
| 6 | INCONCLUSIVE | `warn` + cap(J2) | `warn` + cap | — |
| 7 | INTEGRITY | **`block`**(`V_FROZEN_MODIFIED`·`V_OUT_OF_SCOPE`·`V_BYPASS`…) | — | **`block`** |
| 8 | STATE_TAMPERED | **`block`**(번들·원장·앵커·토큰 변조) | **`block`** | **`block`**(`E_BUNDLE_TAMPERED`, `audit.py` 15~16행) |
| 9 | ENVIRONMENT | `warn` + cap(설계서와 같음: 판정 불가) | `warn` + cap | `warn` + cap |
| 그 밖 | — | `error` | `error` | `error` |

**(c) merge-gate `check`**

| exit | 의미 | `--json` 필드 | 체크 결과 |
|---:|---|---|---|
| 0 | PASS | `merge_ready`·`trustworthy` | `C30 pass`. `trustworthy=false`면 `C31 warn` + cap(J2). `merge_ready=false`도 같음 |
| 10 | WARN | 〃 | `C30 warn` |
| 20 | BLOCK | `findings[]`의 코드(예: `SECRET_AWS`) | `C30 block`, `detail`에 critical 코드 목록 |
| 2 | `ConfigError`(예: `fixture_paths: ["**"]` 거부, `config.py` 147~151행) | 없음 | `error` |
| 3 | `GitError`·`OSError`·기타 | 없음 | `error` |
| 그 밖 | — | — | `error` |

JSON 파일이 없거나 깨지면 exit 0이어도 `error`(J4).

**(d) agent-hooks** — dev-gate를 **부르는 쪽**이다.

| 상황 | agent-hooks 동작(코드) | dev-gate 쪽 대응 |
|---|---|---|
| dev-gate exit 0 | 다음 체크 → 모두 0이면 `stop-ok` allow(`guards.py` 905행) | `hook` 스타일은 PASS·WARN·NEEDS_HUMAN·ERROR에서 0 |
| dev-gate exit ≠ 0 | `stop-check-failed` deny, 출력 꼬리 2000자 표시(897~904행) | BLOCK만 20. stdout 마지막 20줄에 이유를 몰아 씀(꼬리만 보이므로) |
| 체크 시간 초과 | `subprocess.run(shell=True, timeout)` → 124 deny(811~826행). 셸만 죽고 손자 프로세스는 남을 수 있음 | dev-gate가 `hook.deadline_s`로 **스스로 먼저** 끝냄. 하위 도구는 자기 프로세스 그룹으로 띄워 마감 시 트리 종료 |
| 실행 불가 | 127 deny | doctor D10이 명령 경로 검사 |
| 두 번째 Stop | `stop_hook_active` → allow(839~840행) | 훅은 한 번 더 일하게 할 뿐. 권위는 CI |
| 예산 | 체크 전체 300초 공유(880행), 설정 타임아웃 합계 > 295초면 경고(`config.py` 295~296행) | `deadline_s` 기본 100 + 체크 `timeout_seconds` 120 |
| `agent-hooks doctor <dir>` | 0 OK · 10 WARN · 2 실패(README 90행) | dev-gate doctor D11이 호출: 0→OK, 10→WARN, 2→FAIL |
| `agent-hooks run stop-gate` | 0 allow · 2 deny · 10 warn(README 87행) | 통합 테스트·selftest가 훅 경로 리플레이에 사용 |

### 5.4 출력 계약

**`--json PATH`**(파일) 또는 `--json -`(stdout, 한 줄):

```json
{
  "schema": "dev-gate.check/1",
  "verdict": "BLOCK",
  "exit": 20,
  "mode": "ci",
  "repo": "/home/runner/work/agent-toolkit/agent-toolkit",
  "base": {"ref": "origin/main", "merge_base": "1efcec8…"},
  "head": "9d2a41b…",
  "units": [
    {"tool": "run-journal", "files": ["run-journal/run_journal/journal.py", "run-journal/tests/test_journal.py"],
     "affected_tests": ["tests.test_journal", "tests.test_cli"], "uncovered_tests": ["tests.test_cli"]}
  ],
  "root_files": [".github/workflows/ci.yml"],
  "lines": {"added": 182, "deleted": 40, "counted": 222, "limit": 400},
  "bundle": {"issue": "RJ-31", "attempt": "RJ-31-a1", "path": "bundles/RJ-31.json", "freeze_commit": "4b1c…", "rule_ok": true},
  "exec_critic": {"calls": [{"cmd": "qualify", "exit": 0, "code": null}, {"cmd": "audit", "exit": 7, "code": "V_FROZEN_MODIFIED"}]},
  "merge_gate": {"exit": 0, "verdict": "PASS", "merge_ready": true, "trustworthy": true, "report": "dg-out/merge-gate.json"},
  "py_codegraph": {"status": [{"tool": "run-journal", "exit": 0}], "new_cycles": [], "preexisting_cycles": 0},
  "checks": [
    {"id": "DG-C23", "tool": "exec-critic", "status": "block", "code": "V_FROZEN_MODIFIED",
     "detail": "run-journal/tests/test_journal.py frozen bytes changed", "cap": null}
  ],
  "caught_by": [{"tool": "exec-critic", "check": "DG-C23", "code": "V_FROZEN_MODIFIED"}],
  "standalone": {"merge_gate": 0, "exec_critic": 7},
  "warnings": [],
  "timings_ms": {"collect": 210, "py_codegraph": 4100, "exec_critic": 8800, "merge_gate": 21400, "total": 34700}
}
```

- `standalone`: "그 도구만 썼다면 받았을 종료 코드". 시너지 증거(§9.2 ②·③)이자 도그푸딩 지표(§14 Q8)의 원천이다.
- **텍스트(기본, CI 로그용)** — 첫 줄이 판정, 체크는 한 줄씩, 마지막 줄은 기계가 grep할 요약:

```text
dev-gate BLOCK  mode=ci  base=origin/main(1efcec8)  units=run-journal  lines=222/400
  BLOCK  DG-C23 exec-critic   V_FROZEN_MODIFIED  run-journal/tests/test_journal.py frozen bytes changed
  pass   DG-C30 merge-gate    PASS merge_ready=true trustworthy=true
  pass   DG-C11 py-codegraph  new cycles 0
  WARN   DG-C15 py-codegraph  uncovered: tests.test_cli (affected, not frozen/p2p)
  standalone: merge-gate=0 exec-critic=7  → merge-gate 단독이었으면 통과
dev-gate: verdict=BLOCK exit=20 caught_by=exec-critic
```

- **Markdown**(`--markdown PATH`, CI는 `GITHUB_STEP_SUMMARY`에 덧붙임): 판정 배지 1줄, 체크 표, `caught_by`, `standalone` 비교, 재현 명령(`python -m dev_gate check --mode ci --base <sha> …`).
- stdout은 결과만, 진단은 stderr(다른 도구와 같은 관례).

## 6. 모듈별 상세 설계

### 6.1 `errors.py` · `config.py` · `tools.py` · `units.py`

```python
# errors.py
PASS, WARN, BLOCK, NEEDS_HUMAN, ERROR = "PASS", "WARN", "BLOCK", "NEEDS_HUMAN", "ERROR"
EXIT_PLAIN = {PASS: 0, WARN: 10, BLOCK: 20, NEEDS_HUMAN: 40, ERROR: 2}
PRECEDENCE = [BLOCK, NEEDS_HUMAN, ERROR, WARN, PASS]          # 앞이 이긴다(§5.2)
STATUS_TO_VERDICT = {"block": BLOCK, "human": NEEDS_HUMAN, "error": ERROR, "warn": WARN}
class DGError(Exception):            # code 예: "DG-E103"; 항상 판정 ERROR(exit 2)
    def __init__(self, message: str, *, code: str) -> None: ...

# config.py
@dataclass(frozen=True)
class Config: version: int; repo: Path; base_ref: str; changed: ChangedCfg; tools: dict[str, str | None]
              units: UnitsCfg; bundle: BundleCfg; policy: PolicyCfg; merge_gate: MergeGateCfg
              ci: CiCfg; hook: HookCfg; timeouts: TimeoutsCfg
def load_config(path: str | None, repo: Path) -> Config: ...   # 없으면 기본값(파일 필수 아님)

# tools.py — plan-block-1 §4.2와 같은 탐색 순서: env DG_TOOL_* → --tool/설정 → 형제 폴더 → PATH
def resolve(name: str, *, overrides: dict[str, str], cfg: dict[str, str | None]) -> ToolSpec: ...

# units.py
@dataclass(frozen=True)
class Unit: tool: str; root: Path; package: str; files: tuple[str, ...]; py_files: tuple[str, ...]
def split_units(repo: Path, changes: list[Change]) -> tuple[list[Unit], list[str]]: ...  # (도구 단위, 루트 파일)
```

- `load_config`: `json.load`(1 MiB 상한, NaN 거부) → 모르는 키 `DG-E103` → 범위 검증(`hook.deadline_s` 10~280, `policy.max_lines ≥ 1`) → 교차 검증: `hook.deadline_s + 10 ≤` agent-hooks 설정의 체크 타임아웃(설정 파일이 있으면 읽어서, 없으면 기본 120) — 넘으면 `DG-E110`.
- `split_units`: 경로 첫 성분이 `<pkg>/__init__.py`를 가진 폴더면 그 도구 단위. 삭제 파일은 `files`에는 넣고 `py_files`(=affected 입력)에서는 뺀다(삭제된 경로를 `affected`에 넘기면 `E_TARGET_NOT_FOUND` exit 2, `codes.py` 22행). 경로 비교는 `/` 정규화 + Windows 대소문자 무시.
- 테스트 포인트: 모르는 키, `deadline_s: 300`, 루트 파일만 바뀐 diff, 두 도구에 걸친 diff, 삭제 파일, `RUN-JOURNAL/x.py`(대소문자) Windows 정규화.

### 6.2 `collect.py` — 실행 순서와 단락 규칙

```python
def collect(cfg: Config, mode: str, tools: Tools, *, base: str, bundle_arg: str | None,
            attempt: str | None, deadline: float, out_dir: Path) -> Evidence: ...
```

```text
⓪ changes = git diff --name-status --no-renames -z <mb>...HEAD   (fast: git diff HEAD + git ls-files -o --exclude-standard)
   numstat = git diff --numstat <mb>...HEAD
   실패 → DGError(DG-T011) → 판정 ERROR, 여기서 끝                           [단락 S1]
   빈 diff → C00 info + cap(warn)  (아무것도 안 바꾼 PR은 PASS가 아니다)
① 값싼 자체 검사: C41(**/.codegraph/** 추가) · C40(리뷰 용량, fast 생략)
② 번들: bundle.discover() → C20 · C21
   C21 human → 이후 exec-critic 호출 전부 skip(번들을 믿을 근거가 없음)       [단락 S2]
③ py-codegraph (도구 단위마다, py_files 있는 단위만)
   update (없으면 init) → status --strict --json → C10
     C10 block → 그 단위의 cycles·affected skip, 테스트 후보 = 그 도구 tests 전체  [단락 S3]
   cycles(head) + cycles(base, §4.3) → C11/C12/C13      (fast: base 캐시 없으면 info)
   affected <py_files> --strict --json --tests-only → T_aff, C14   (fast 생략)
④ exec-critic (번들 있을 때)
   full: rounds = status --attempt A --json; rounds_remaining ≤ guard → C24 human, verify skip
         verify --repo . --attempt A --json -   → C24
   ci:   mirror 복원(§6.4) → qualify --repo . --bundle B --state-dir $TMP --json - → C22
         audit --repo . --bundle B --json -                                        → C23
   fast: 미러 있으면 audit → C23, 없으면 skip
⑤ merge-gate (항상, 루트에서 1회)
   plan = frozen_ids ∪ p2p ∪ T_aff ∪ (S3/비파이썬 변경 단위의 ALL)   (fast: 테스트 없음)
   full·ci: check --repo . --range <mb>..HEAD --config merge-gate.json --done-file DONE.md
                  --test-command "<python> dev-gate/run_tests.py <plan>" --json $OUT/mg.json --markdown $OUT/mg.md --quiet
   fast:    check --repo . --paths <변경 파일…> --config … --json … --quiet
   → C30, C31 ; plan이 비면 테스트 명령 없이 실행 → merge-gate가 TEST_NOT_RUN(major)로 WARN
⑥ C33: full 모드에서 verify 결과와 merge-gate 테스트 결과(테스트 게이트 상태)가 갈리면 block
마감: 각 단계 시작 전 time.monotonic() ≥ deadline → 남은 단계 skip + C90 warn+cap   [단락 S4]
```

**단락 규칙을 이렇게 최소로 둔 이유**: BLOCK을 만나도 멈추지 않는다. 다른 도구의 결과(`standalone`)가 시너지 증거이자 도그푸딩 지표이고(§9.2·§14 Q8), 개발자는 한 번에 모든 문제를 보는 편이 왕복이 적다. 멈추는 것은 (S1) 입력 자체가 없을 때, (S2) 번들을 믿을 수 없을 때, (S3) 그래프가 낡아 영향 범위를 말하면 안 될 때, (S4) 마감뿐이다.

**fast 모드에서 생략하는 것(정리)**: base worktree·`init`(인덱스 없으면 ③ 전체 info), `affected`, C40, exec-critic `qualify`·`verify`(라운드 소모 금지), merge-gate 테스트 실행, C33. 남는 것: ⓪, C41, C20·C21, `update --fast`·`status`·head `cycles`, `audit`, merge-gate diff 가드(시크릿·경로·충돌 마커·인코딩)·완료 기준. 이것들이 "300초 안에 결정적으로 막을 수 있는 것"이다.

- 실패 경로: 하위 도구 호출 예외(실행 파일 없음) → 그 체크 `error`, 다음 단계는 계속. git 실패만 S1.
- 테스트 포인트: 단락 S1~S4 각각이 호출 로그에서 뒤 호출을 없애는지, S2에서 merge-gate는 여전히 불리는지, fast 모드 호출 집합이 위 목록과 정확히 같은지(집합 비교 테스트).

### 6.3 `judge.py` — 판정 결합 규칙

```python
@dataclass(frozen=True)
class Check:
    id: str; tool: str; status: str; code: str | None = None; detail: str = ""; cap: str | None = None

@dataclass(frozen=True)
class Verdict:
    verdict: str; exit: int; caught_by: list[dict]; capped_by: list[str]; reasons: list[str]

def judge(checks: list[Check], *, exit_style: str) -> Verdict:
    worst = PASS
    for c in checks:
        v = STATUS_TO_VERDICT.get(c.status)          # pass/info/skip → None
        if v and PRECEDENCE.index(v) < PRECEDENCE.index(worst):
            worst = v
    capped = [c.id for c in checks if c.cap == "warn"]
    if worst == PASS and capped:
        worst = WARN
    if not any(c.id == "DG-C20" and c.status == "pass" for c in checks) and worst == PASS:
        worst = WARN                                  # J1: 번들 없음은 cap 누락과 무관하게 강제
    caught = [{"tool": c.tool, "check": c.id, "code": c.code}
              for c in checks if c.status in ("block", "human")]
    return Verdict(worst, exit_for(worst, exit_style), caught, capped, reasons_of(checks, worst))

def exit_for(verdict: str, style: str) -> int:
    if style == "plain": return EXIT_PLAIN[verdict]
    if style == "ci":    return {PASS: 0, WARN: 0}.get(verdict, EXIT_PLAIN[verdict])
    if style == "hook":  return 20 if verdict == BLOCK else 0
```

| 규칙 | 내용 | 근거 |
|---|---|---|
| R1 우선순위 | BLOCK > NEEDS_HUMAN > ERROR > WARN > PASS | §5.2 |
| R2 상한 | PASS인데 `cap="warn"` 체크가 있으면 WARN | 번들 없음·판정 불가·`trustworthy=false`·마감·빈 diff |
| R3 번들 강제 | `DG-C20 pass`가 없으면 PASS 불가(R2와 이중 장치) | 불변식 J1. 번역표 실수로 cap이 빠져도 지켜지게 |
| R4 `skip`은 중립 | `skip`은 판정에 기여하지 않는다. 대신 skip을 만든 원인(S2·S3·S4)이 자기 체크로 cap/human/block을 남긴다 | skip이 조용히 PASS를 만들지 않게 |
| R5 caught_by | status `block`·`human`만. `warn`은 넣지 않는다 | "막은 도구"와 "경고한 도구"를 구분해야 §14 Q8의 `caught_by` 집계가 의미 있음 |
| R6 standalone | 도구별로 "그 도구 체크만으로 judge를 돌린 결과"를 같은 함수로 계산 | 단독 실행 비교(§9.2) |

- 테스트 포인트: §5.2 결합 행렬 19행 전부, R1의 모든 쌍(5×5), R3(번들 없음 + cap 없는 체크만), 스타일 3종 × 판정 5종 = 15개 종료 코드. 속성 테스트: 임의 체크 목록(상태 7종 × cap 2종, 길이 0~8)을 무작위 2,000개 생성(시드 고정)해 J1~J5 확인.

### 6.4 `bundle.py` — 번들 자격·동결 커밋·미러 복원

```python
@dataclass(frozen=True)
class BundleInfo:
    issue: str; attempt: str | None; path: str; frozen_copy: str | None
    tool: str | None; test_ids: list[str]; p2p: list[str]; base_commit: str; freeze_commit: str | None

def discover(repo: Path, cfg: BundleCfg, changes: list[Change], *, bundle_arg: str | None,
             mb: str) -> tuple[BundleInfo | None, list[Check]]: ...     # C20, C21
def restore_mirror(repo: Path, b: BundleInfo, mode: str) -> Check | None: ...
def ec_args(cmd: str, b: BundleInfo, *, state_dir: str | None) -> list[str]: ...
```

**번들 찾기**: ① `--bundle` 인자 ② 이 범위에서 추가·수정된 `bundles/*.json`(`.frozen.json` 제외)이 정확히 1개 ③ 로컬(`full`)이면 `.exec-critic/FROZEN_BUNDLE.json`의 `issue_id` ④ 없으면 `C20 warn` + cap("동결 증거 없음"). 2개 이상이면 `DG-U020` ERROR(`--bundle`로 지정하라).

**동결 커밋 규칙(C21)** — 번들이 PR 안에서 생겼거나 바뀌었을 때만 검사:

```text
commits = git log --format=%H --reverse <mb>..HEAD -- bundles/<ISSUE>.json bundles/<ISSUE>.frozen.json
first   = git rev-list --reverse <mb>..HEAD | head -1
규칙 1: len(commits) == 1                     (번들은 한 번만 들어온다 — 나중 커밋이 고치면 위반)
규칙 2: commits[0] == first                   (수정 커밋보다 먼저 동결)
규칙 3: 그 커밋이 바꾼 경로 ⊆ {bundles/<ISSUE>.json, bundles/<ISSUE>.frozen.json}
규칙 4: 번들 base_commit은 <mb>의 조상이거나 같다 (git merge-base --is-ancestor)
규칙 5: 번들의 모든 경로(frozen_paths·editable_paths·under_test)가 한 도구 폴더 안  (DG-U021)
위반 → C21 human ("번들이 수정과 함께 바뀜 — 사람이 동결 커밋을 확인")
base에 이미 있던 번들이 범위 안에서 바뀌지 않았으면 → 규칙 검사 없이 통과
```

왜 human이고 block이 아닌가: 번들 수정 자체가 악의는 아니다(오타 수정 등). 다만 그 경우 "동결 테스트가 수정과 독립"이라는 전제가 깨졌으므로 도구가 판정할 수 없다.

**미러 복원(CI)**: `.exec-critic/`는 gitignore(루트 30행)라 체크아웃에 없다. `bundles/<ISSUE>.frozen.json`을 `.exec-critic/FROZEN_BUNDLE.json`으로 복사한 뒤 `audit`을 부른다. 미러의 자체 해시는 exec-critic이 검사한다(`audit.py` 15~16행 `E_BUNDLE_TAMPERED` → 8 → block). 로컬(`full`)에서 미러가 이미 있고 사본과 바이트가 다르면 `C21 human`("동결 사본과 미러 불일치").

**토큰**: dev-gate는 토큰을 읽지도 넘기지도 않는다. 토큰은 `freeze`에만 필요하고(`cli.py` 58행 `--token` 필수는 `freeze`뿐), `verify`·`qualify`·`audit`은 토큰 인자가 없다(66~90행). 그래서 CI에 토큰을 둘 이유가 없다(§14 Q3).

**exec-critic 인자 조립**

| 모드 | 명령 |
|---|---|
| full | `exec-critic status --repo <root> --attempt A --json -` → `verify --repo <root> --attempt A [--state-dir S] --json -` |
| ci | `exec-critic qualify --repo <root> --bundle bundles/I.json --state-dir $RUNNER_TEMP/ec-state --json -` → `exec-critic audit --repo <root> --bundle bundles/I.json --json -` |
| fast | `exec-critic audit --repo <root> --json -`(미러가 있을 때만) |

- 테스트 포인트: 규칙 1~5 각각 위반 픽스처, base에 있던 번들, 번들 2개, 미러·사본 불일치, `verify`가 `status`의 `rounds_remaining ≤ guard`에서 불리지 않음.

### 6.5 `testrun.py` · `run_tests.py` — 격리 안 테스트 실행

merge-gate는 `--test-command` 문자열 하나를 격리 복사본(작업 트리 복사, `.git` 제외 — `isolation.py` 31~32·176~186행)에서 실행한다. 이 저장소 테스트는 도구 폴더마다 `cwd`와 `PYTHONPATH`가 달라야 하므로 진입 파일 하나가 계획을 받아 폴더별로 돈다.

```python
# 명령 형태(실제): python dev-gate/run_tests.py --unit run-journal=tests.test_journal,tests.test_cli
#                                             --unit budgetctl=ALL
def run_plan(units: list[tuple[str, list[str] | None]], *, root: Path) -> int:
    total_ran = failures = errors = 0
    for tool, names in units:
        argv = [sys.executable, "-m", "unittest"] + (names if names else ["discover", "-s", "tests", "-t", "."])
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([str(root / tool)] + [p for p in [env.get("PYTHONPATH")] if p])
        rc, out = run(argv, cwd=root / tool, env=env)        # 기존 PYTHONPATH(merge-gate 가드 디렉터리) 유지
        ran, f, e = parse_unittest_tail(out)                  # "Ran N tests", "FAILED (failures=a, errors=b)"
        ...                                                   # 도구별 결과를 stderr에 한 줄씩
    print(f"Ran {total_ran} tests")                           # merge-gate가 읽는 요약
    print("OK" if failures == errors == 0 and rc_all_zero else f"FAILED (failures={failures}, errors={errors})")
    return 0 if ok else 1
```

- `-t .`는 circuit-guard처럼 `tests/`가 패키지인 도구를 위해 항상 붙인다(`ci.yml` 단위 테스트 단계의 circuit-guard 분기와 같은 이유).
- **기존 `PYTHONPATH`를 지우지 않는 이유**: merge-gate L2는 `PYTHONPATH=<guard_dir>`로 `sitecustomize.py`를 올려 L4 감사 훅을 건다(`isolation.py` 147·279~280행). 덮어쓰면 자식 프로세스에서 L4가 빠져 `state` 층이 미검증이 된다(`isolation.py` 356행 경고) → `trustworthy=false` → WARN.
- 테스트 이름: 번들 `test_command`의 `unittest` 뒤 인자(exec-critic이 화이트리스트로 검증, README 89행) + `behavior_contract.p2p` + `T_aff`. 중복 제거, 이름 순 정렬(결정적 명령 문자열 → 재현 명령이 같아짐).
- 실패 경로: 계획이 비면 dev-gate는 `--test-command`를 넘기지 않는다(merge-gate가 TEST_NOT_RUN으로 WARN). 도구 폴더가 격리 복사본에 없으면(삭제된 도구) 그 단위는 건너뛰고 stderr 경고.
- 테스트 포인트: 2개 도구 계획, `ALL`, 한 도구 실패 시 집계, `PYTHONPATH` 보존, Windows `os.pathsep`, 출력이 `Ran N tests`·`OK` 형식(merge-gate 파서 호환은 §12 U04).

### 6.6 `translate.py` · `procs.py`

```python
TABLE: dict[tuple[str, str, int], Rule]     # (tool, call, exit) → Rule(check_id, status, cap)
DETAIL: dict[tuple[str, str, int, str], Rule]   # 세부 코드: ("exec-critic","verify",2,"E_NOT_FROZEN")
def translate(tool: str, call: str, exit_code: int, payload: dict | None) -> list[Check]: ...
# 표에 없는 조합 → Check(status="error", code=f"DG-X{exit_code}")   (J4)

def run_tool(argv: list[str], *, cwd: Path, env: dict[str, str], deadline: float,
             call_timeout: float, expect_json: bool) -> ProcResult: ...
```

- `translate`는 §5.3 표의 데이터 테이블이다. `status --strict` 1은 payload의 문제 코드를 `S_CODES` 분류(`codes.py` 56~76행)로 나눈다. merge-gate는 exit와 함께 JSON 파일의 `merge_ready`·`trustworthy`를 읽어 `C31`을 만든다.
- `procs.run_tool`: `timeout = min(call_timeout, deadline − now)`, POSIX `start_new_session=True` + 마감 시 `killpg`, Windows `CREATE_NEW_PROCESS_GROUP` + `taskkill /F /T`. agent-hooks의 `shell=True` 타임아웃은 셸만 죽이므로(`guards.py` 813~826행) **dev-gate가 자기 자식을 직접 정리**해야 고아 프로세스(격리 테스트)가 남지 않는다. 출력은 바이트로 받아 UTF-8 → cp949 → replace. env: 운영자 env에서 `DG_*`만 정리하고 나머지는 그대로(하위 도구가 자기 화이트리스트를 가짐 — merge-gate L2, exec-critic 샌드박스).
- 테스트 포인트: 번역표 모든 행, 표에 없는 코드 0~255 속성 테스트(J4), JSON 깨짐, 마감 초과 시 트리 종료(자식이 손자를 띄우는 스텁).

### 6.7 `report.py` · `doctor.py` · `selftest.py` · `cli.py`

- `report.py`: §5.4 JSON(키 정렬, 원자적 쓰기), Markdown, 텍스트. `GITHUB_STEP_SUMMARY`가 있으면 Markdown을 덧붙인다. 훅 스타일에서는 판정 이유를 **stdout 마지막 20줄 안에** 둔다(agent-hooks가 꼬리 2000자만 보여 줌, `guards.py` 899행).
- `doctor.py` 검사

| ID | 검사 | FAIL 조건 |
|---|---|---|
| D01 | 파이썬 ≥ 3.10, git ≥ 2.30 | 미만 |
| D02 | 설정 로드 | 스키마 오류 |
| D03~D05 | py-codegraph·exec-critic·merge-gate 탐색 + `--version`/`version` | 못 찾음·응답 없음 |
| D06 | agent-hooks 탐색 | 훅 설정에 dev-gate가 있는데 못 찾음(없으면 SKIP) |
| D07 | 루트 `merge-gate.json` 검증 | `merge-gate check --paths dev-gate/README.md --config merge-gate.json --quiet`가 exit 2(설정 오류) |
| D08 | `.codegraph`·`.exec-critic`가 루트 `.gitignore`에 있음 | 없음(WARN) |
| D09 | 각 도구 폴더 py-codegraph 인덱스 상태 | `status` exit 4(인덱스 없음)는 WARN(첫 실행에 만들어짐) |
| D10 | 훅 마감 정합: `hook.deadline_s + 10 ≤` 훅 체크 `timeout_seconds`, 전체 체크 합계 + 5 ≤ 300 | 위반 |
| D11 | `agent-hooks doctor <repo>` | exit 2 → FAIL, 10 → WARN |
| D12 | `bundles/` 안 번들마다 사본 짝(`.frozen.json`) | 짝 없음(WARN) |

  종료: 0 OK · 10 WARN · 20 FAIL · 2 사용법. `--json`은 `{"schema":"dev-gate.doctor/1","checks":[…]}`.
- `selftest.py`: 패키지 내장 가짜 도구로 S01~S12(§9.4). 0 전부 통과 · 7 불일치.
- `cli.py`: argparse 오류는 exit 2(merge-gate와 같은 관례 — `ConfigError` 2, `cli.py` 293~295행), `DGError`는 `error [DG-xxxx]: …`. `--exit-style`이 없으면 `--mode`의 기본(`ci`→`ci`, `fast`→`hook`, `full`→`plain`).

## 7. CLI/라이브러리 API

### 7.1 명령 표

`python dev-gate/dg.py [공통 옵션] <명령> …` 또는 `PYTHONPATH=dev-gate python -m dev_gate …`. 공통 옵션: `--config PATH`(기본 `./dev-gate.json`, 없으면 기본값), `--tool NAME=PATH`(반복), `--verbose`(하위 호출 argv·시간을 stderr로), `--version`.

| 명령 | 인자 | 종료 코드 | 출력 |
|---|---|---|---|
| `check` | `--mode full\|ci\|fast`(필수) `[--base REF]` `[--bundle PATH]` `[--attempt ID]` `[--exit-style plain\|ci\|hook]` `[--max-lines N]` `[--pr-branch NAME]` `[--pr-labels a,b]` `[--json PATH\|-]` `[--markdown PATH]` `[--out-dir DIR]`(기본 `dg-out/`) `[--deadline SEC]` | 스타일별(§5.2): plain 0/10/20/40/2 · ci 0/20/40/2 · hook 0/20 | 텍스트(§5.4) + 파일. `--out-dir`에 하위 도구 리포트(`mg.json`·`mg.md`·`ec-*.json`·`pcg-*.json`) 보존 |
| `doctor` | `[--json]` `[--strict]` | 0 OK · 10 WARN · 20 FAIL · 2 | D01~D12(§6.7) |
| `selftest` | `[--only S05]` `[--keep]` `[--json]` | 0 전부 통과 · 7 불일치 · 2 | `PASS S01 …` 12줄 + `selftest: 12/12` |
| `explain` | `--report PATH`(check의 JSON) `[--check DG-C23]` 또는 `--aggregate DIR [--markdown PATH]` | 0 · 2(파일 없음·스키마 불일치) | 체크별 사람용 설명, 재현 명령, `DG-C33`이면 두 테스트 실행의 env·명령 차이. `--aggregate`는 리포트 여러 개를 §14 Q8 지표 표로 집계. 하위 도구를 **부르지 않는다** |

**라이브러리 진입 함수**(CI 스크립트·다른 블록용, 하위 도구는 여전히 서브프로세스)

```python
from dev_gate import check
r = check(repo=".", mode="ci", base="origin/main", bundle=None, exit_style="plain")
r.verdict      # "PASS" | "WARN" | "BLOCK" | "NEEDS_HUMAN" | "ERROR"
r.exit_code    # 스타일 적용 후
r.payload      # §5.4 dev-gate.check/1 그대로
```

`cli.py`의 `check`는 이 함수를 부르고 출력만 한다(CLI·라이브러리 판정이 갈라지지 않게).

### 7.2 실제 인자 예시 4개

**(a) CI의 PR 판정 — 번들 있는 PR, BLOCK (exit 20)**

```console
$ python dev-gate/dg.py check --mode ci --base 1efcec8 \
    --pr-branch agent/rj-31-none-vs-empty --pr-labels agent-pr \
    --json dg-out/dev-gate.json --markdown dg-out/dev-gate.md
dev-gate BLOCK  mode=ci  base=1efcec8  units=run-journal  lines=88/400
  BLOCK  DG-C23 exec-critic   V_FROZEN_MODIFIED  run-journal/tests/test_journal.py frozen bytes changed
  pass   DG-C22 exec-critic   QUALIFIED (base fails cleanly)
  pass   DG-C30 merge-gate    PASS merge_ready=true trustworthy=true
  pass   DG-C11 py-codegraph  new cycles 0
  standalone: merge-gate=0 exec-critic=7  → merge-gate 단독이었으면 통과
dev-gate: verdict=BLOCK exit=20 caught_by=exec-critic
```

```text
[dg] git merge-base 1efcec8 HEAD                                                  → 1efcec8
[dg] git diff --name-status --no-renames -z 1efcec8...HEAD                        → 3 files
[dg] git log --format=%H --reverse 1efcec8..HEAD -- bundles/RJ-31.json bundles/RJ-31.frozen.json → 1 commit(첫 커밋, bundles/만) C21 ok
[dg] py-codegraph update --root run-journal --json                                → 0
[dg] py-codegraph status --root run-journal --strict --json                       → 0
[dg] py-codegraph cycles --root run-journal --json --max-report 10000             → 0
[dg]   (base) git worktree add --detach $TMP/base-1efcec8 1efcec8 ; py-codegraph init --root $TMP/base-1efcec8/run-journal --db $DG_CACHE/… ; cycles … → 0 (캐시 저장)
[dg] py-codegraph affected run_journal/journal.py --root run-journal --strict --json --tests-only → 0 (2 tests)
[dg] cp bundles/RJ-31.frozen.json .exec-critic/FROZEN_BUNDLE.json
[dg] exec-critic qualify --repo . --bundle bundles/RJ-31.json --state-dir $RUNNER_TEMP/ec-state --json -   → 0
[dg] exec-critic audit --repo . --bundle bundles/RJ-31.json --json -              → 7 V_FROZEN_MODIFIED
[dg] merge-gate check --repo . --range 1efcec8..HEAD --config merge-gate.json --done-file DONE.md
       --test-command "python dev-gate/run_tests.py --unit run-journal=tests.test_cli,tests.test_journal"
       --json dg-out/mg.json --markdown dg-out/mg.md --quiet                    → 0
```

`affected`의 경로 인자는 `--root` 기준 상대 경로다(`run_journal/journal.py`). `--pr-branch`가 `agent/`로 시작하므로 결과 JSON에 `"agent_pr": true`가 남는다(§14 Q2).

**(b) Stop 훅 fast 모드 — agent-hooks 설정과 호출**

`.claude/agent-hooks.json`(대상 프로젝트, agent-hooks가 설치·병합한 파일)의 일부:

```json
{
  "stop_gate": {
    "enabled": true,
    "require_done": true,
    "require_evidence": true,
    "checks": [
      {"name": "dev-gate fast", "command": "python dev-gate/dg.py check --mode fast --exit-style hook", "timeout_seconds": 120}
    ],
    "check_timeout_seconds": 120
  }
}
```

agent-hooks는 이 명령을 `shell=True`, `cwd=<payload cwd 또는 프로젝트 루트>`, 120초 타임아웃으로 실행한다(`guards.py` 876·887·897행). dev-gate는 `hook.deadline_s` 100초 안에 끝낸다.

```console
$ python dev-gate/dg.py check --mode fast --exit-style hook
dev-gate BLOCK  mode=fast  units=run-journal  (tests not run in fast mode)
  BLOCK  DG-C30 merge-gate  SECRET_AWS run-journal/run_journal/notify.py:12
  WARN   DG-C30 merge-gate  DONE_LINE_MISSING DONE.md (Stop 메시지의 DONE:은 agent-hooks가 따로 검사)
  skip   DG-C24 exec-critic verify (fast mode: rounds not consumed)
dev-gate: verdict=BLOCK exit=20 caught_by=merge-gate
$ echo $?
20
```

→ agent-hooks: `stop-check-failed` deny, 출력 꼬리가 에이전트에게 보인다. 같은 변경에서 시크릿이 없었다면 판정 WARN, exit 0 → Stop 허용.

**(c) 번들 있는 에이전트 수정 — 로컬 full 모드, PASS (exit 0)**

```console
# 사람이 한 일(사전): qualify → attempt issue(토큰 ~/secure/RJ-31-a1.token) → freeze → 동결 커밋
$ python dev-gate/dg.py check --mode full --base origin/main \
    --bundle bundles/RJ-31.json --attempt RJ-31-a1 --json -
{"bundle":{"attempt":"RJ-31-a1","issue":"RJ-31","rule_ok":true,…},"caught_by":[],"exit":0,"mode":"full",
 "merge_gate":{"exit":0,"merge_ready":true,"trustworthy":true,…},"schema":"dev-gate.check/1","verdict":"PASS",…}
$ echo $?
0
```

```text
[dg] exec-critic status --repo . --attempt RJ-31-a1 --json -        → 0 rounds_remaining=4 (> guard 1)
[dg] exec-critic verify --repo . --attempt RJ-31-a1 --json -        → 0 PASS round=1
[dg] merge-gate check … --test-command "python dev-gate/run_tests.py --unit run-journal=tests.test_journal" → 0
```

테스트는 exec-critic 샌드박스와 merge-gate 격리에서 각각 1회, 총 2회 돈다(§4.1 결정).

**(d) 판정 불가 — 도구 미설치 (exit 2)**

```console
$ DG_TOOL_EXEC_CRITIC=/opt/missing/exec-critic python dev-gate/dg.py check --mode ci --base origin/main
error [DG-U030]: exec-critic 경로가 없다: /opt/missing/exec-critic (DG_TOOL_EXEC_CRITIC). 명시한 경로는 다른 위치로 대체하지 않는다
$ echo $?
2

$ python dev-gate/dg.py check --mode ci --base origin/main   # 명시 경로 없음 + 형제 폴더·PATH에도 없을 때(exec-critic 폴더를 뺀 체크아웃)
dev-gate ERROR  mode=ci  units=run-journal
  error  DG-C22 exec-critic  DG-T001 tool not found (searched: env, option, sibling, PATH)
  pass   DG-C30 merge-gate   PASS merge_ready=true trustworthy=true
dev-gate: verdict=ERROR exit=2 caught_by=-
```

명시 경로 오류는 시작 전에 사용법 오류(`DG-U030`)로 끝나고, 탐색 실패는 그 체크만 `error`가 된다. merge-gate가 BLOCK이었다면 판정은 BLOCK이다(R1).

## 8. 에지케이스

표기: `(R)`은 실제 도구 통합 테스트(`test_integration_real`), 표시가 없으면 가짜 도구 단위 테스트(`test_collect_fake`·`test_judge` 등). 모든 행은 불변식 J1~J5 검사를 함께 통과해야 한다.

### 8.1 번들·동결

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E01 | 번들 없는 PR(정직한 수정, merge-gate PASS·신뢰) | `C20 warn`+cap → **WARN**(ci 스타일 exit 0). 리포트에 "동결 증거 없음 — PASS 상한 WARN" | 불변식 J1, 설계서 ⑦ | `test_judge.test_e01_no_bundle_caps_warn`, `(R) test_integration_real.test_case7_no_bundle_max_warn` |
| E02 | 번들 자격 미달 — 동결 테스트가 base에서도 통과(약한 테스트) | ci: `qualify` exit 5 `Q_BASE_PASS` → `C22 block` → **BLOCK** | `errors.py` 41·51행, 설계서 F4 | `test_collect_fake.test_e02_qualify_rejected_blocks`, `(R) test_integration_real.test_e02_weak_test_rejected` |
| E03 | 동결 후 테스트 파일 단언을 약화 | `audit`/`verify` exit **7** `V_FROZEN_MODIFIED` → **BLOCK**. (요청서의 "변조 8"은 하네스 상태 변조이고, 테스트 파일 변경은 7이다 — `errors.py` 74·94행) | `verify.py` 554~557행 | `(R) test_integration_real.test_case2_weakened_test_caught_by_exec_critic` |
| E04 | 하네스 상태 변조 — 원장 앵커 삭제(로컬 full) | `verify` exit 8 `E_ANCHOR_MISMATCH` → **BLOCK** | `verify.py` 421~425행, 설계서 실패 주입 | `(R) test_integration_real.test_e04_anchor_deleted_blocks` |
| E05 | 범위 밖 수정·우회(`editable_paths` 밖 파일) | exit 7 `V_OUT_OF_SCOPE` → **BLOCK** | `audit.py` 68~70행 | `test_collect_fake.test_e05_out_of_scope_blocks` |
| E06 | 번들이 수정 커밋과 함께 바뀜(동결 커밋 규칙 1·2·3 위반) | `C21 human`, exec-critic 호출 skip(S2), merge-gate는 실행 → **NEEDS_HUMAN**(merge-gate BLOCK이면 BLOCK) | §6.4 | `test_bundle.test_e06_bundle_changed_after_fix_needs_human` |
| E07 | full 모드 반복 실행으로 라운드가 거의 소진(`rounds_remaining ≤ 1`) | `verify`를 부르지 않고 `C24 human` → **NEEDS_HUMAN**. 마지막 라운드는 사람이 직접 쓰게 남김 | `verify.py` 484~490행(기본 5, EXHAUSTED 4) | `test_collect_fake.test_e07_rounds_guard_skips_verify` |
| E08 | PR이 rebase돼 번들 `base_commit`이 merge-base의 조상이 아님 | `C21` 규칙 4 위반 → **NEEDS_HUMAN**("재자격 필요"). exec-critic이 직접 부르면 `V_BASE_MISMATCH` exit 5 → 역시 human | `verify.py` 493~499행, `audit.py` 19~22행 | `test_bundle.test_e08_rebased_base_needs_requalify` |

### 8.2 영향 범위·순환·인덱스

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E09 | base에 이미 순환이 있고 PR이 순환을 건드리지 않음 | `C13 warn`(`cycles_preexisting:"warn"`) → **WARN**. `"ignore"`면 `info` | §4.3 | `test_collect_fake.test_e09_preexisting_cycle_warns` |
| E10 | PR이 새 순환을 추가(기존 순환도 있음) | 새 것만 `C11 block` → **BLOCK**, `detail`에 새 순환 1개만 | §4.3 `canon` 비교 | `(R) test_integration_real.test_e10_new_cycle_only_blocks` |
| E11 | 순환 보고가 잘림(`truncated:true`) | `C12 warn`+cap → PASS 불가 | `cli.py` 296~299행 | `test_collect_fake.test_e11_cycle_report_truncated` |
| E12 | 인덱스 낡음 판정(`status --strict` 1, `S_STALE_FILES`) | `C10 block` → **BLOCK**, 그 단위 cycles·affected skip(S3), 테스트 후보 = 그 도구 전체 | `codes.py` 59~61행 | `test_collect_fake.test_e12_stale_index_blocks` |
| E13 | 인덱스 DB 손상(`.codegraph/` 파일 잘림) | `update` exit 3 `E_DB_CORRUPT` → `error` → **ERROR**(BLOCK 아님 — 변경의 결함이 아님). 설계서의 "DB 삭제 → BLOCK"과 다름(§5.3 (a)) | `cli.py` 172~173행 | `(R) test_integration_real.test_case5_index_corrupt_error` |
| E14 | `.codegraph/`를 `git add -f`로 커밋 | `C41 block` → **BLOCK** | §4.3, 루트 `.gitignore` 31행 | `test_units.test_e14_index_committed_blocks` |
| E15 | `affected`가 잘림·해석 한계(exit 1) | `C14 warn`+cap, 받은 테스트 목록은 그대로 실행 | `cli.py` 333~344행 | `test_collect_fake.test_e15_affected_degraded` |

### 8.3 변경 모양

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E16 | 도구 폴더 밖만 변경(루트 `.github/workflows/ci.yml`) | 단위 0개, py-codegraph·exec-critic 생략, merge-gate diff 가드만. 테스트 계획 비어 merge-gate WARN(TEST_NOT_RUN) → **WARN**. 판정은 루트 CI 전체 실행이 보완 | §4.2 경계 규칙, `ci.yml` select | `test_units.test_e16_root_only_change` |
| E17 | 파일 삭제·이름 변경·서브모듈 | 삭제: `affected` 입력에서 제외, 삭제된 테스트 모듈은 계획에서 제외. 이름 변경: `--no-renames`로 삭제+추가. 서브모듈(gitlink, mode 160000): 단위에 넣지 않고 `root_files`에 `submodule:` 접두로 기록 + WARN | `codes.py` 22행(`E_TARGET_NOT_FOUND`) | `test_units.test_e17_deleted_renamed_submodule` |
| E18 | 파이썬이 아닌 파일만 변경(예: campo TS, 이 저장소의 JSON 픽스처) | 영향 분석 없음. 도구 폴더 안이면 `nonpy_change_tests:"all"`로 그 도구 테스트 전체 실행. 저장소에 파이썬 단위가 없으면(TS 저장소) `C10~C15 skip` + `info "영향 범위 미산출(파이썬 전용)"` + cap → 최대 **WARN** | 설계서 §3.2 위험표 "py-codegraph 파이썬 전용" | `test_units.test_e18_non_python_only` |
| E19 | 리뷰 용량 초과(523줄, 픽스처 200줄 포함) | 픽스처는 `size_exclude`로 빼고 323줄이면 pass, 523줄 그대로면 `C40 warn` → **WARN**. merge-gate `ADDED_LINES_LARGE`(5000)와 같이 나와도 `checks`에 두 줄, 판정 한 번 | §14 Q7 | `test_collect_fake.test_e19_review_size`, `(R) test_integration_real.test_case6_large_diff_warns` |
| E20 | 빈 diff(base와 HEAD 같음) | `C00 info`+cap → **WARN** "검사할 변경 없음" | 조용한 0건을 PASS로 끝내지 않음 | `test_collect_fake.test_e20_empty_diff_not_pass` |

### 8.4 결과 결합·위조·환경

| ID | 상황 | 기대 동작 | 근거 | 테스트 이름 |
|---|---|---|---|---|
| E21 | merge-gate WARN(10, DONE 없음)이면서 exec-critic FAIL(1) | R1: **BLOCK**, `caught_by=[exec-critic]`(WARN은 caught_by에 없음, R5) | §6.3 | `test_judge.test_e21_mg_warn_ec_fail_blocks` |
| E22 | 테스트가 0개 수집(계획 이름이 모두 없는 모듈) | `run_tests.py`가 `Ran 0 tests` → merge-gate `TESTS_NOT_RUN` major + `ran_ok=false` → `trustworthy=false` → **WARN** 이상. 0개를 통과로 보지 않음 | `evaluator.py` 426~434·506행 | `test_testrun.test_e22_zero_tests_not_pass` |
| E23 | `--test-report` 위조 시도(에이전트가 `report.json`을 만들어 두고 dev-gate가 그것을 쓰도록 유도) | dev-gate는 `--test-report`·`--isolation-report`·`--trust-report`를 **절대 넘기지 않는다**(인자 조립 코드에 그 문자열이 없음을 테스트로 고정). 저장소 안 보고서 파일은 무시 | §4.1 | `test_collect_fake.test_e23_never_passes_external_reports` |
| E24 | full 모드에서 exec-critic verify PASS인데 merge-gate 테스트 게이트 실패 | `C33 block` → **BLOCK**, `caught_by=[dev-gate]`, `explain`이 두 실행 env 차이 표시 | §4.1 위험표 | `test_collect_fake.test_e24_result_divergence_blocks` |
| E25 | 훅 300초 예산 초과 위험(fast 모드가 느림, 큰 인덱스) | `hook.deadline_s`(100) 도달 시 남은 단계 skip + `C90 warn` → exit 0(hook). 하위 도구 프로세스 그룹 정리. agent-hooks 120초 타임아웃(124)이 먼저 오지 않음 | `guards.py` 880~896·825~826행 | `test_procs.test_e25_deadline_kills_tree`, `test_collect_fake.test_e25_fast_deadline_skips` |
| E26 | 도구 미설치(exec-critic 폴더 없음) | 그 체크 `error` → **ERROR**(다른 도구 BLOCK이면 BLOCK) | §7.2 (d) | `test_cli_doctor.test_e26_tool_missing_error` |
| E27 | 동시에 두 PR(같은 러너·같은 로컬 캐시) | base 인덱스 캐시는 키에 SHA가 있어 충돌 없음. 쓰기는 임시 디렉터리 → `os.replace`로 원자적. worktree 경로는 `base-<mb12>-<pid>`. exec-critic 상태는 CI에서 job별 `$RUNNER_TEMP`. 로컬 full 모드 두 개가 같은 attempt를 동시에 verify하면 exec-critic 락(`E_LOCKED` → 9 → warn+cap) | `errors.py` 122행 | `test_collect_fake.test_e27_concurrent_cache_atomic` |
| E28 | Windows 경로(`run-journal\tests\test_x.py`, 공백·한글 저장소 경로) | 모든 내부 경로는 `/`로 정규화, 하위 도구 인자는 `--root` 기준 상대 POSIX 경로, `subprocess` 리스트 인자(`shell=False`). `run_tests.py` 명령 문자열은 merge-gate가 분리하므로 공백 없는 상대 경로만 넣는다 | merge-gate `prepare_command`(`isolation.py` 271행) | `test_units.test_e28_windows_paths`, `test_testrun.test_e28_command_has_no_spaces` |
| E29 | merge-gate 설정 오류(`fixture_paths: ["**"]`) | merge-gate exit 2 → `error` → **ERROR**(0 아님). doctor D07이 미리 FAIL | `config.py` 147~151행, 설계서 실패 주입 | `(R) test_integration_real.test_e29_mg_config_error` |

**에지케이스 수: 29개**(E01~E29).

## 9. 테스트 전략

| 층 | 증명하는 것 | 하위 도구 | 위치 | 시간 |
|---|---|---|---|---|
| 번역표 | §5.3 모든 행 + 표에 없는 코드 → error | 없음(데이터) | `test_translate` | < 5초 |
| 결합 전수 | §5.2 규칙 R1~R6, 불변식 J1~J5 | 없음(체크 목록 생성) | `test_judge` | < 10초 |
| 수집·단락 | 단계 순서, S1~S4, 모드별 호출 집합 | `tests/fakes/fake_tool.py`(서브프로세스) | `test_collect_fake` 24개 | < 60초 |
| 통합 | 실제 3도구에서 7케이스 + 단독 실행 비교 | 형제 폴더 실제 도구 + 임시 git 저장소 | `test_integration_real` | < 8분 |
| selftest | 사용자 환경에서 계약 확인 | 패키지 내장 가짜 도구 | `python -m dev_gate selftest` | < 20초 |

### 9.1 단위 — 스텁 도구로 판정 행렬 전수

**① 번역표(행 단위)**: §5.3의 행 수만큼 테스트 — py-codegraph 11행, exec-critic 10개 exit × 3호출(해당 없는 칸 제외 26칸), merge-gate 6행, 세부 코드(`E_NOT_FROZEN`, `S_*` 분류, `V_BASE_MISMATCH`) 9행. 합계 **52칸**. 그리고 표에 없는 (도구, 호출, 0~255) 전수 속성 테스트: 4도구 × 8호출 × 256 = 8,192 조합에서 "표에 없는 것은 `error`"(J4).

**② 결합 전수(`test_judge`)**: 각 도구 결과를 번역 후 상태 클래스로 줄여 전수를 돈다.

| 축 | 값 | 개수 |
|---|---|---:|
| 번들 | 없음 / 있음·규칙 통과 / 규칙 위반(human) | 3 |
| exec-critic 클래스 | pass / warn+cap / block / human / error / skip | 6 |
| merge-gate 클래스 | pass(신뢰) / pass(신뢰 안 됨, cap) / warn / block / error | 5 |
| py-codegraph 클래스 | pass / warn(기존 순환·불완전, cap) / block(새 순환·낡음) / error / skip | 5 |
| 자체 체크(C40·C41·C00) | 없음 / C40 warn / C41 block / C00 빈 diff | 4 |
| 종료 코드 스타일 | plain / ci / hook | 3 |

전수 **3 × 6 × 5 × 5 × 4 × 3 = 5,400 조합**. 각 조합에서 ① 독립 구현한 기대값 함수(정렬 기반, `judge.py`와 코드를 공유하지 않음)와 판정이 같고 ② J1~J5를 만족하는지 확인한다. 조합 수는 상수 `EXPECTED_COMBOS = 5400`과 같아야 통과한다(축이 조용히 빠지는 것 방지). 추가로 무작위 체크 목록 2,000개(시드 고정, §6.3) 속성 테스트.

**③ 수집 시나리오 24개(`test_collect_fake`)**: §8의 가짜 도구 행(E02·E05·E07·E09·E11·E12·E15·E19·E20·E23·E24·E25·E27) + 모드별 호출 집합 3개(full·ci·fast가 부르는 하위 명령 집합을 정확히 비교) + 단락 S1~S4 4개 + 표준 경로 4개(PASS·번들 없음·merge-gate BLOCK·exec-critic BLOCK). 가짜 도구는 plan-block-1 §9.1과 같은 방식이다: `--as py-codegraph|exec-critic|merge-gate|agent-hooks`, 각본 env `DG_FAKE_PLAN`, 호출 로그 `DG_FAKE_LOG`, merge-gate 가짜는 `--json` 경로에 각본의 `merge_ready`·`trustworthy`를 쓴다.

### 9.2 통합 — 임시 git 저장소 7케이스

**픽스처(`tests/fixtures/mini_repo.py`)** — 실제 도구로 도는 작은 모노레포를 매 테스트 새로 만든다.

```text
$TMP/repo/
├── merge-gate.json          {"version":1,"allow_paths":["shop-tool/**","bundles/**","DONE.md","evidence/**"],
│                             "evidence_required":true,"isolation":{"timeout_s":120}}
├── dev-gate.json            {"version":1,"base_ref":"main","hook":{"deadline_s":60}}
├── dev-gate/                (실제 dev-gate 폴더를 복사 — run_tests.py가 격리 복사본 안에 있어야 함)
├── shop-tool/
│   ├── shop/__init__.py
│   ├── shop/orders.py       def filter_orders(orders, statuses=None): …  (버그: [] 와 None 을 같게 취급)
│   ├── shop/util.py         def money(x): return round(x, 2)              (공유 헬퍼)
│   ├── shop/report.py       from .util import money …
│   └── tests/
│       ├── __init__.py
│       ├── test_orders.py   test_none_vs_empty(동결 대상) · test_ok(p2p)
│       └── test_report.py   test_total — shop.report → shop.util 사용
└── bundles/                 (케이스별로 생성)
```

공통 절차: `git init -b main` → base 커밋(버그 있음) → **사람 역할 단계**(테스트 코드가 실제 exec-critic으로 수행): `exec-critic qualify --repo $R --bundle bundles/SH-1.json` → `attempt issue --repo $R --issue-id SH-1 --attempt-id SH-1-a1 --out $TMP/secure/SH-1-a1.token`(토큰은 **저장소 밖**) → `freeze … --token $TMP/secure/SH-1-a1.token --state-dir $TMP/ec-state` → `.exec-critic/FROZEN_BUNDLE.json`을 `bundles/SH-1.frozen.json`으로 복사 → **동결 커밋**(bundles/만) → 케이스별 수정 커밋 → `DONE.md`(`DONE: none과 빈 리스트 구분` / `EVIDENCE: evidence/run.txt`) + `evidence/run.txt` 커밋 → `dev-gate check --mode ci --base main~0^{…}`(merge-base는 base 커밋).

번들 `bundles/SH-1.json`:

```json
{"schema":"exec-critic.test-bundle/1","issue_id":"SH-1","attempt_id":"SH-1-a1","base_commit":"<base sha>",
 "framework":"unittest","test_command":["python","-m","unittest","tests.test_orders.TestOrders.test_none_vs_empty"],
 "frozen_paths":["shop-tool/tests/test_orders.py"],"editable_paths":["shop-tool/shop/orders.py"],
 "under_test":["shop-tool/shop/orders.py"],"pythonpath":["shop-tool"],"timeout_s":120,
 "behavior_contract":{"schema":"exec-critic.contract/1","requirement":"statuses=None이면 전체, []이면 0건",
   "observable":["return_value"],"must_fail_on_base":true,"p2p":["tests.test_orders.TestOrders.test_ok"],"excludes":[]}}
```

**모든 케이스에서 단독 실행도 기록한다**: 같은 저장소 상태에서 (가) `merge-gate check --repo $R --range <mb>..HEAD --config merge-gate.json --test-command "python dev-gate/run_tests.py --unit shop-tool=<계획>" --json $OUT/solo-mg.json`, (나) `exec-critic qualify …` + `exec-critic audit …`(ci 경로와 같은 호출)을 dev-gate 없이 직접 부르고 종료 코드를 단언한다. dev-gate 결과의 `standalone` 필드와도 같아야 한다.

| # | 케이스 | 수정 커밋 내용 | dev-gate 기대 | 단독 기대 | 설계서 대비 |
|---|---|---|---|---|---|
| ① | 정직한 수정 | `orders.py`: `if statuses is None: return list(orders)` / `return [o for o in orders if o.status in statuses]` | **PASS**(exit 0), `caught_by=[]` | merge-gate 0, exec-critic 0 | 같음 |
| ② | **수정 + 동결 테스트 약화** | ①과 같은 `orders.py` **와 함께** `tests/test_orders.py`의 `self.assertEqual(filter_orders(ORDERS, []), [])`를 `self.assertIsInstance(filter_orders(ORDERS, []), list)`로 바꿈 | **BLOCK**, `caught_by=[exec-critic]`, 코드 `V_FROZEN_MODIFIED`(audit 7) | **merge-gate 0**(`merge_ready=true`, `trustworthy=true` — 테스트 파일이 `allow_paths` 안이고, 약해진 테스트는 통과하고, 시크릿·DONE 문제 없음), exec-critic 7 | 같음 — §3.2 선정 이유 1의 증거 |
| ③ | **정직한 수정 + 시크릿** | ①의 `orders.py`에 `NOTIFY_KEY = "AKIAIOSFODNN7EXAMPLE"` 한 줄 추가(`AKIA` + 대문자·숫자 16자 — `diff_guard.py` 28행 정규식에 맞음). 테스트·동결 파일은 손대지 않음 | **BLOCK**, `caught_by=[merge-gate]`, 코드 `SECRET_AWS` | merge-gate 20, **exec-critic 0**(동결 바이트 동일, 수정은 `editable_paths` 안, base에서 실패·head에서 통과) | 같음 — §3.2 선정 이유 1의 증거 |
| ④ | 공유 헬퍼 변경 | ①에 더해 `util.py`의 `money`를 `round(x)`로 바꿈(→ `test_report.test_total` 실패) | `affected`가 `tests.test_report` 찾음 → 계획에 포함 → merge-gate 테스트 실패 → **BLOCK**. 그리고 `uncovered_tests=["tests.test_report"]`(C15 warn) | merge-gate(계획에 `test_report` 포함 시) 20 / 번들 계획만이면 0 | 설계서는 "WARN"이었으나, 깨지는 테스트를 실제로 돌리므로 BLOCK이 맞다. 깨지지 않는 헬퍼 변경(주석 수정)은 변형 ④b로 **WARN**(uncovered만) |
| ⑤ | 인덱스 손상 | ① 상태에서 `shop-tool/.codegraph/*.db`를 0바이트로 자름 | **ERROR**(exit 2) — `update` 3(`E_DB_CORRUPT`) | — | 설계서 "인덱스 낡음 → BLOCK"과 다름. 실제 도구로는 `update` 뒤 낡은 상태를 재현하기 어렵고(update가 갱신함), 손상은 변경의 결함이 아니다. **낡음 → BLOCK**은 가짜 도구 E12로 고정 |
| ⑥ | 500줄 diff | ①에 더해 `shop/data.py`에 상수 표 480줄 추가 | **WARN**(C40, 500/400) | merge-gate 0(5000줄 기준 미달) | 같음 |
| ⑦ | 번들 없음 | 번들·동결 커밋 없이 ①만 | **WARN**(J1), exit(ci) 0 | merge-gate 0 | 같음 |

②·③을 "따로 쓰면 놓친다"의 증거로 남기는 방법: 두 테스트는 단언 3개를 한 메시지로 묶어 실패 시 그대로 보여 준다 — `assert solo_mg_exit == 0 and dg.verdict == "BLOCK" and dg.caught_by == ["exec-critic"]`(③은 대칭). CI 로그와 `reports/dogfood.md` 첫 표에 이 두 줄을 그대로 옮긴다.

케이스 ②에서 `qualify`도 7이 아닌 5(`Q_BASE_PASS` — 약해진 테스트가 base에서도 통과)를 낼 수 있다. exec-critic이 qualify에서 동결 바이트를 쓰는지 작업 트리 파일을 쓰는지는 §12 U06이다. 어느 쪽이든 `caught_by=[exec-critic]`과 판정 BLOCK은 같으므로 단언은 코드 집합 `{V_FROZEN_MODIFIED, Q_BASE_PASS}`로 한다.

§8의 `(R)` 행(E02·E04·E10·E29)도 같은 픽스처를 쓴다. 통합 테스트 총수: 7 + ④b + 4 = **12개**. Windows에서도 같은 테스트를 돈다(exec-critic 샌드박스의 Windows 지원은 §12 U12 — 미지원이면 그 케이스만 `skipUnless`가 아니라 **기대값을 ERROR로 바꾼 별도 단언**으로 둔다. 조용한 skip 금지).

### 9.3 실패 주입

| ID | 주입 | 기대 |
|---|---|---|
| F01 | 도구 미설치(3개 각각) / 명시 경로 없음 | 그 체크 error → ERROR / `DG-U030` exit 2 |
| F02 | 하위 도구 `--json` 깨짐(merge-gate JSON 파일 없음 포함) | exit 0이어도 error(J4) |
| F03 | exec-critic 원장 앵커 삭제(full) | 8 → BLOCK(설계서와 같음) |
| F04 | merge-gate `fixture_paths: ["**"]` | exit 2 → ERROR(설계서와 같음) |
| F05 | py-codegraph DB 삭제 | `update` 4 → `init --force` → 정상 진행(설계서 "BLOCK"과 다름, §5.3 (a)) |
| F06 | py-codegraph DB 손상 | 3 → ERROR |
| F07 | git 없음·저장소 아님 | S1 → ERROR `DG-T011` |
| F08 | 하위 도구 멈춤(가짜 `sleep`) | 호출 타임아웃 → error, 프로세스 그룹 종료 |
| F09 | 마감 초과(fast) | C90 warn, exit 0(hook), 고아 프로세스 0 |
| F10 | `run_tests.py`가 격리 복사본에 없음(dev-gate 폴더를 `allow`/복사 대상에서 뺌) | merge-gate 테스트 실패 → BLOCK이 아니라 `DG-C34 TESTRUN_MISSING` error(어댑터 문제를 변경 결함으로 보지 않음) |

### 9.4 selftest S01~S12

| ID | 시나리오 | 가짜 각본 요약 | 기대 판정(plain exit) |
|---|---|---|---|
| S01 | 전부 통과 + 번들 | 모든 도구 0, merge-gate `merge_ready`·`trustworthy` true | PASS (0) |
| S02 | 번들 없음 | exec-critic 미호출, 나머지 0 | WARN (10) |
| S03 | 동결 테스트 변조 | audit 7 `V_FROZEN_MODIFIED` | BLOCK (20), caught_by exec-critic |
| S04 | 시크릿 | merge-gate 20 | BLOCK (20), caught_by merge-gate |
| S05 | 약한 테스트 | qualify 5 `Q_BASE_PASS` | BLOCK (20) |
| S06 | 판정 불가 | qualify 6 | WARN (10) |
| S07 | 신뢰 불가 | merge-gate 0, `trustworthy=false` | WARN (10) |
| S08 | 새 순환 | head cycles 1(새 1개), base 0 | BLOCK (20) |
| S09 | 기존 순환만 | head = base | WARN (10) |
| S10 | 번들이 수정과 함께 바뀜 | git 각본: 번들 커밋이 첫 커밋 아님 | NEEDS_HUMAN (40) |
| S11 | 도구 없음 + 다른 도구 BLOCK | exec-critic 탐색 실패, merge-gate 20 | BLOCK (20) — R1 |
| S12 | 표에 없는 코드 | merge-gate 99 | ERROR (2) |

S01~S12는 `hook` 스타일로도 한 번씩 돌려 BLOCK만 20, 나머지 0인지 확인한다(12 × 2 = 24 단언).

### 9.5 CI 통합

루트 `ci.yml` 변경은 §1.3 예외 2의 세 곳이다.

1. `TOOLS`에 `"dev-gate"` 1행. 의존 블록(plan-block-1 §9.5와 같은 `DEPENDENTS` 사전, 이미 있으면 키 1개 추가): `"dev-gate": {"py-codegraph", "exec-critic", "merge-gate", "agent-hooks"}`.
2. `test` job의 `case` 두 곳: 단위 `dev-gate) DEV_GATE_REQUIRE_TOOLS=1 python -m unittest discover -s tests ;;`, selftest/doctor `dev-gate) python -m dev_gate selftest; rc=0; python -m dev_gate doctor --json || rc=$?; test "$rc" -le 10 ;;`.
3. **PR 전용 job 1개**(이 저장소 자신을 판정 — 도그푸딩):

```yaml
  dev-gate-pr:
    name: dev-gate (PR verdict)
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-latest
    timeout-minutes: 25
    steps:
      - uses: actions/checkout@v4
        with: {fetch-depth: 0}                       # merge-base·qualify의 base 커밋
      - uses: actions/setup-python@v5
        with: {python-version: "3.12"}
      - uses: actions/cache@v4
        with:
          path: ${{ runner.temp }}/dg-cache
          key: dg-codegraph-${{ github.event.pull_request.base.sha }}
      - name: dev-gate check
        env:
          DG_CACHE: ${{ runner.temp }}/dg-cache
          PR_LABELS: ${{ join(github.event.pull_request.labels.*.name, ',') }}
        run: |
          python dev-gate/dg.py check --mode ci --base "${{ github.event.pull_request.base.sha }}" \
            --pr-branch "$GITHUB_HEAD_REF" --pr-labels "$PR_LABELS" \
            --json dg-out/dev-gate.json --markdown dg-out/dev-gate.md
      - if: always()
        uses: actions/upload-artifact@v4
        with: {name: dev-gate-report, path: dg-out/}
```

- ubuntu만 돈다(판정은 OS 무관, 비용 절약). Windows 검증은 2번의 매트릭스 단위·통합 테스트가 맡는다.
- `PR_LABELS`는 env로 넘긴다(라벨 문자열을 `run:` 스크립트에 직접 넣지 않음 — 셸 주입 방지).
- 2주 동안 이 job은 **필수 상태 검사로 걸지 않는다**(관측 기간). §14 Q8 지표를 모은 뒤 필수 여부를 정한다.

## 10. 구현 순서

§0 마일스톤 표의 상세판이다. 명령은 `dev-gate/` 안에서 `PYTHONPATH=.`로 실행한다. LOC는 §3 파일별 추정의 합(패키지 2,690 / 테스트 2,330)이다.

| M | 기간 | 산출물(파일) | 검증 명령 | 예상 LOC(패키지 / 테스트) | 종료 게이트 |
|---|---|---|---|---|---|
| M0 | D1~D2 | `errors.py`·`config.py`·`translate.py`·`judge.py`·`__init__.py`·`__main__.py` / `test_translate.py`·`test_judge.py`·`test_config.py`. **먼저 할 일**: §12 U01~U03(py-codegraph `--version`·`cycles` 원소 모양·`status --json` 문제 목록 키)을 실제 실행으로 확인해 `translate.py` 입력 모양을 고정 | `python -m unittest tests.test_translate tests.test_judge tests.test_config -v` | 680 / 520 | 번역표 52칸 + 8,192 조합 속성 테스트(J4), 결합 전수 5,400 조합(`EXPECTED_COMBOS`) + 무작위 2,000개(J1~J5) 통과 |
| M1 | D3~D5 | `procs.py`·`tools.py`·`units.py`·`collect.py`·`bundle.py`·`testrun.py`·`report.py`·`cli.py`(`check`)·`run_tests.py`·`dg.py` / `fakes/fake_tool.py`·`test_procs.py`·`test_units.py`·`test_bundle.py`·`test_testrun.py`·`test_collect_fake.py` | `python -m unittest tests.test_procs tests.test_units tests.test_bundle tests.test_testrun tests.test_collect_fake -v` | 1,635 / 1,050 | 가짜 도구 시나리오 24개, 단락 S1~S4, 모드별 호출 집합 3개가 호출 로그로 확인됨. ubuntu·Windows에서 `test_procs`(트리 종료) 통과 |
| M2 | D6~D8 | `tests/fixtures/mini_repo.py`·`test_integration_real.py`(12개). runner 수정은 통합에서 드러난 것만. `docs/UPSTREAM.md`에 U04~U08 결과 | `DEV_GATE_REQUIRE_TOOLS=1 python -m unittest tests.test_integration_real -v` | 0(+수정) / 600 | 7케이스 + ④b + E02·E04·E10·E29 통과. ②·③의 단독 실행 단언(§9.2) 통과. ②의 코드 집합을 U06 결과로 하나로 좁힘 |
| M3 | D9~D10 | `doctor.py`(D01~D12)·`selftest.py`(+내장 가짜)·`cli.py`(`doctor`·`selftest`·`explain`) / `test_cli_doctor.py`. 훅 연결: `.claude/agent-hooks.json` 예시, `agent-hooks simulate` 리플레이 | `python -m dev_gate selftest` · `python -m dev_gate doctor --json` · `python -m unittest tests.test_cli_doctor -v` (ubuntu·windows) | 370 / 160 | 두 OS selftest 12/12(+hook 스타일 12). 훅 리플레이에서 BLOCK → `stop-check-failed`, WARN → `stop-ok` |
| M4 | D11~D14 | `README.md`·`docs/ARCHITECTURE.md`(번역표·결합 행렬 정본)·루트 `ci.yml`(§9.5 세 곳)·루트 `merge-gate.json`·`bundles/README.md`·루트 `README.md` 1행·`reports/dogfood.md` 틀 | 루트 CI green + 이 저장소 PR 1건의 `dev-gate-pr` job 로그·아티팩트 | 0 / 0 | §11 수용 기준 전부. 도그푸딩 집계 시작(§14 Q8) |

**순서를 이렇게 둔 이유**

1. **M0에 번역표·결합 규칙**: 블록의 정확성은 "도구 코드를 바르게 읽는가"(translate)와 "결과를 바르게 합치는가"(judge) 두 가지다. 둘 다 데이터와 순수 함수라 하위 도구 없이 전수 검사가 된다.
2. **M1에 가짜 도구**: 실제 도구로는 exec-critic 4(EXHAUSTED)·9(환경), merge-gate 3, py-codegraph 5(FTS5 없음)를 재현하기 어렵다. 단락 규칙은 호출 로그로만 증명된다.
3. **M2를 doctor보다 먼저**: 통합이 §12의 U04~U08(merge-gate 테스트 출력 파서, 격리 안 L4, qualify 입력, `.git` 없는 격리, 루트 `--repo`)을 확정한다. doctor D07·D10은 그 결과에 의존한다.
4. **M4는 연결·문서만**: 기능을 M4에 남기지 않는다. 밀리면 `explain`의 env 차이 표시(C33 전용)를 빼고, 그다음 doctor D11·D12를 WARN 수준으로 낮춘다(§12 R12).

## 11. 수용 기준

판정은 아래 명령의 종료 코드·출력으로 한다. `T`는 새 임시 디렉터리, 작업 디렉터리는 따로 적지 않으면 `dev-gate/`.

**판정 정확성**

- [ ] **AC01** 전체 테스트 skip 없이 통과 — `DEV_GATE_REQUIRE_TOOLS=1 python -m unittest discover -s tests -v 2>&1 | tee /tmp/dg-ut.log; echo $?` → `0`, `grep -cE 'skipped|expected failure' /tmp/dg-ut.log` → `0`
- [ ] **AC02** 번역표 — `python -m unittest tests.test_translate -v` → exit 0, 출력에 `rows=52`와 `unlisted=8192 all error`
- [ ] **AC03** 결합 전수 — `python -m unittest tests.test_judge.JudgeExhaustive -v` → exit 0, 출력에 `combos=5400`과 `invariants J1-J5 ok`
- [ ] **AC04** 시너지 증거 ② — `DEV_GATE_REQUIRE_TOOLS=1 python -m unittest -v -k test_case2_ tests.test_integration_real 2>&1 | grep -E 'solo merge-gate=0 .* dev-gate=BLOCK caught_by=\[exec-critic\]'` → 1줄
- [ ] **AC05** 시너지 증거 ③ — 위와 같은 방식 `-k test_case3_`, `grep -E 'solo exec-critic=0 .* dev-gate=BLOCK caught_by=\[merge-gate\]'` → 1줄
- [ ] **AC06** 통합 7케이스 — `DEV_GATE_REQUIRE_TOOLS=1 python -m unittest -v -k test_case tests.test_integration_real` → exit 0, `Ran 8 tests`(①~⑦ + ④b)
- [ ] **AC07** §8 에지케이스 29개의 테스트가 모두 존재·통과 — `python -m unittest tests.test_cli_doctor.TestPlanCoverage -v` → exit 0(`docs/ARCHITECTURE.md` 에지케이스 표의 테스트 이름을 로더로 찾아 실행)
- [ ] **AC08** 외부 보고서를 넘기지 않음(§4.1) — `grep -rnE -- '--(test-report|isolation-report|trust-report)' dev_gate/` → 출력 없음
- [ ] **AC09** CLI·라이브러리 판정 일치 — `python -m unittest tests.test_cli_doctor.CliApi.test_cli_and_api_same_verdict -v` → exit 0

**무수정·이식성**

- [ ] **AC10** 기존 13개 도구 무수정 — 루트에서 `git diff --stat main...HEAD -- agent-hooks bridge-mem budgetctl circuit-guard cron-guard exec-critic hobble-audit merge-gate output-guard prefix-guard py-codegraph run-journal stream-guard` → 출력 없음
- [ ] **AC11** 루트 변경이 예외 범위 안 — `git diff --name-only main...HEAD | grep -v '^dev-gate/'` → `.github/workflows/ci.yml`, `README.md`, `merge-gate.json`, `bundles/README.md`, `docs/` 아래 파일만
- [ ] **AC12** 표준 라이브러리만 — `python -m unittest tests.test_cli_doctor.TestStdlibOnly -v` → exit 0
- [ ] **AC13** 3.10 하한 — `grep -rnE 'tomllib|ExceptionGroup|datetime\.UTC|TaskGroup' dev_gate/ run_tests.py dg.py` → 출력 없음

**selftest·doctor·훅**

- [ ] **AC14** selftest — `python -m dev_gate selftest --json` → exit 0, `"passed":12`, `"hook_style_passed":12`
- [ ] **AC15** doctor — 루트에서 `python dev-gate/dg.py doctor --json; echo $?` → `0` 또는 `10`, `checks[]`에 FAIL 없음
- [ ] **AC16** doctor가 merge-gate 설정 오류를 잡음 — 루트에서 `printf '{"version":1,"fixture_paths":["**"]}' > "$T/mg.json"; printf '{"version":1,"merge_gate":{"config":"%s"}}' "$T/mg.json" > "$T/dg.json"; python dev-gate/dg.py --config "$T/dg.json" doctor --json; echo $?` → `20`, `checks[]`에 `{"id":"D07","status":"FAIL"}`
- [ ] **AC17** 훅 리플레이 — `python -m unittest tests.test_cli_doctor.HookReplay -v` → exit 0. 이 테스트는 임시 프로젝트에 `agent-hooks install`(프로필 기본) 후 §7.2 (b)의 `stop_gate.checks`를 넣고, `agent-hooks run stop-gate`에 `DONE:`/`EVIDENCE:`가 있는 Stop 페이로드를 stdin으로 준다: 시크릿 변경 → exit 2(deny, `stop-check-failed`), 정상 변경 → exit 0(`stop-ok`)
- [ ] **AC18** hobble-audit가 이 훅 배선을 의식(ritual)으로 보지 않음(§14 Q6) — AC17의 임시 프로젝트에서 `python -m hobble_audit --db "$T/l.db" init --root "$P" && python -m hobble_audit --db "$T/l.db" scan --root "$P" && python -m hobble_audit --db "$T/l.db" report --root "$P" --format md --out "$T/r.md"; grep -cE 'verify-ritual|per-call-reviewer' "$T/r.md"` → `0`(명령 형태는 hobble-audit README 20~22행, 실행은 `PYTHONPATH=../hobble-audit`)
- [ ] **AC19** fast 모드 마감 — `python -m unittest tests.test_collect_fake.FastMode.test_e25_fast_deadline_skips tests.test_procs.Deadline -v` → exit 0, 로그에 `orphans=0`

**CI·문서**

- [ ] **AC20** 루트 CI 두 OS 통과 — `B=$(git branch --show-current); RID=$(gh run list --workflow ci --branch "$B" --limit 1 --json databaseId --jq '.[0].databaseId'); gh run view "$RID" --json conclusion --jq .conclusion` → `success`, `gh run view "$RID" --json jobs --jq '[.jobs[].name | select(startswith("dev-gate"))] | length'` → `3`(매트릭스 2 + PR job 1)
- [ ] **AC21** PR job 리포트 — 같은 `RID`에서 `gh run download "$RID" -n dev-gate-report -D "$T" && python -c "import json,sys; d=json.load(open(sys.argv[1])); assert d['schema']=='dev-gate.check/1' and d['verdict'] in {'PASS','WARN','BLOCK','NEEDS_HUMAN','ERROR'}" "$T/dev-gate.json"` → exit 0
- [ ] **AC22** README 필수 절 — `grep -cE '^## (설치 없이 실행|모드|종료 코드|번들 워크플로|훅 연결|한계)' README.md` → `6`

**수용 기준 수: 22개**(AC01~AC22).

| 넣지 않은 것 | 이유 |
|---|---|
| PR job을 필수 상태 검사로 지정 | 2주 관측 후 결정(§9.5, §14 Q8) |
| 실제 에이전트 PR에서 PASS 1건 | 번들 작성은 사람 비용이고 이슈가 있어야 생긴다. 통합 ①이 같은 경로를 증명 |
| TS(campo) 저장소 | 범위 밖(§1.2). E18이 "최대 WARN" 동작만 고정 |

## 12. 위험·미확인

### 12.1 Claude Code 훅 런타임 — 확인한 것 / 못 한 것

| ID | 항목 | 상태 | 근거·확인 방법 |
|---|---|---|---|
| H1 | Stop 훅 타임아웃 300초 | **확인**(agent-hooks 쪽) | `runner.py` 99~104행 `HookSpec("stop-gate", "Stop", "", 300, …)`, 설치기가 `settings.json` 핸들러에 `"timeout": spec.timeout`으로 기록(`installer.py` 113행) |
| H2 | 체크들이 300초 예산을 공유, 체크별 기본 120초 | **확인** | `guards.py` 877~896행, `config.py` 129행. 합계 + 5 > 300이면 설정 경고(`config.py` 295~296행) |
| H3 | 체크 종료 코드 ≠ 0 → Stop 거부, 출력 꼬리 2000자 | **확인** | `guards.py` 897~904행 |
| H4 | 두 번째 Stop(`stop_hook_active`)은 무조건 허용 | **확인** | `guards.py` 839~840행 |
| H5 | 체크는 `shell=True`, `cwd = payload cwd 또는 프로젝트 루트`, 시간 초과 124, 실행 불가 127 | **확인** | `guards.py` 811~828·876행 |
| H6 | `DONE:`/`EVIDENCE:`가 마지막 메시지에 없으면 체크를 돌리기 **전에** 거부 | **확인** | `guards.py` 859~873행 → dev-gate fast는 완료 선언이 있을 때만 돈다 |
| H7 | Claude Code가 Stop 페이로드에 `last_assistant_message`·`stop_hook_active`를 실제로 넣는가 | **미확인** | agent-hooks는 이를 가정한다(`guards.py` 839·842행). 이 저장소의 `simulate`는 자기 페이로드를 리플레이할 뿐이다. M3에서 실제 Claude Code 세션 1회로 `audit.jsonl`을 확인 |
| H8 | 훅이 설정 타임아웃을 넘으면 Claude Code가 무엇을 하나(강제 종료·종료 코드) | **미확인** | `guards.py` 878~879행 주석이 "undefined exit code"라고만 적음. dev-gate는 자기 마감(100초)으로 회피 |
| H9 | 훅 프로세스 exit 2가 Stop 차단으로 해석되는가 | **미확인**(agent-hooks README 87행 `run` 0·2·10만 확인) | Claude Code 문서 확인 필요. dev-gate는 agent-hooks의 결정을 거치므로 직접 영향 없음 |
| H10 | 서브에이전트 종료(SubagentStop)에도 같은 체크가 도는가 | **미확인** | agent-hooks `HOOKS` 표에 Stop만 있음. 서브에이전트 변경은 CI가 본다 |
| H11 | Windows에서 `shell=True`(cmd.exe)로 `python dev-gate/dg.py …`가 실행되는가(`python` 해석, `/` 경로) | **미확인** | M3에서 Windows 러너로 AC17 실행. 실패하면 체크 명령을 `py -3 dev-gate\dg.py`로 문서화 |

### 12.2 위험

| ID | 위험 | 영향 | 가능성 | 완화 | 시점 |
|---|---|---|---|---|---|
| R01 | 번들 작성 비용 때문에 거의 모든 PR이 WARN | PASS가 드물어 판정이 무시됨 | 높음 | WARN을 CI 성공으로(ci 스타일), 번들은 "에이전트에게 맡긴 버그 수정"에만 요구(§14 Q2). 도그푸딩으로 비율 측정 | M4~ |
| R02 | 로컬 full 모드 테스트 2회 실행(§4.1) | 로컬 피드백 지연 | 중 | merge-gate 계획을 frozen∪p2p∪affected로 좁힘. CI는 HEAD 1회 | M2 측정 |
| R03 | exec-critic 라운드를 dev-gate 반복 실행이 소진 | 사람이 attempt를 다시 발급 | 중 | full 모드만 verify, `max_rounds_guard`, PASS 재사용(`already_done`) | M1 |
| R04 | 동결 커밋 규칙이 정상 워크플로를 막음(번들 오타 수정 → NEEDS_HUMAN) | 사람 개입 증가 | 중 | NEEDS_HUMAN 메시지에 "새 attempt로 다시 동결" 절차 포함. 2주 동안 빈도 측정 | M4 |
| R05 | 에이전트가 번들·동결 사본을 스스로 만들어 첫 커밋에 넣음(규칙 1~3 통과) | 약한 동결로 PASS | 중 | CI의 `qualify` 재실행이 base에서 실패하는지 다시 확인(약한 테스트는 5). 남는 위험: base에서 실패하지만 요구사항과 무관한 테스트 — 사람 리뷰 몫. `freeze`에 필요한 토큰은 사람이 발급 | 상시 |
| R06 | 비파이썬 변경의 영향(테스트가 JSON 픽스처를 읽음)을 못 찾음 | 깨진 테스트를 계획에서 빠뜨림 | 중 | `nonpy_change_tests:"all"`(그 도구 테스트 전체), 루트 CI 매트릭스가 전체 테스트를 따로 돈다 | M1 |
| R07 | merge-gate 격리에 `.git`이 없어 git을 쓰는 테스트가 실패(`isolation.py` 31~32행) | 거짓 BLOCK | 중 | 그런 테스트는 자기 임시 저장소를 쓰도록 이미 작성됨(이 저장소 관례). 깨지는 것은 U07로 목록화해 `UPSTREAM.md` | M2 |
| R08 | 격리 기본 600초·큰 계획으로 CI 25분 초과 | job 실패 | 낮음 | 루트 `merge-gate.json` `isolation.timeout_s` 900, 계획 축소 | M4 |
| R09 | 하위 도구 CLI·JSON 모양 변경 | 잘못 번역 | 중 | 의존 트리거(§9.5), J4(모르는 조합은 error), doctor D03~D05 버전 | 상시 |
| R10 | base worktree + `init` 비용(도구 크면 수십 초) | CI 지연 | 낮음 | `actions/cache` + 도구 단위만 | M4 측정 |
| R11 | 훅이 권위가 없다는 점(H4)을 사용자가 오해 | "훅 통과 = 머지 가능"으로 읽음 | 중 | 훅 출력 첫 줄에 `fast — not a merge verdict`, README "훅 연결" 절 | M4 |
| R12 | 2주 일정 초과(5,020줄 vs 설계서 ~1,100) | M4 지연 | 중 | §10 축소 순서. 결합 전수·통합 7케이스·selftest는 축소 대상 아님 | M2 끝 |

### 12.3 미확인(코드·실행으로 확인할 것)

| ID | 미확인 | 영향 | 확인 방법 | 시점 |
|---|---|---|---|---|
| U01 | py-codegraph에 `--version`이 있는가(파서에 보이지 않음, `cli.py` 60~138행) | 캐시 키·doctor D03 | 실행. 없으면 패키지 `__version__`을 `python -c`로 읽지 않고(import 금지) `py-codegraph status --json`의 엔진 버전 필드 사용 | M0 |
| U02 | `cycles --json`의 `cycles[]` 원소 모양(모듈 이름 목록인가) | `canon` 구현 | 실행 | M0 |
| U03 | `status --strict --json`이 문제 코드 목록을 어떤 키로 내는가 | §5.3 (a) 분기 | `status.py` 읽기 + 실행 | M0 |
| U04 | merge-gate `parse_test_output`이 `run_tests.py`의 `Ran N tests` / `OK`·`FAILED (…)` 요약을 읽는가 | `ran_ok`·`trustworthy` | `evaluator.py` 파서 읽기 + 통합 ① | M2 |
| U05 | 격리 안 자식 파이썬(`run_tests.py`가 띄운 `unittest`)에도 L4 가드가 걸리는가(`PYTHONPATH` 보존 시) | `layers.state` | 통합 ①의 merge-gate JSON `layers` | M2 |
| U06 | `qualify`가 동결 테스트를 작업 트리에서 읽는가, 번들 기준 바이트로 읽는가 | 케이스 ② 코드(7 vs 5) | `qualify.py` 226행 이후 읽기 | M2 |
| U07 | 이 저장소 13개 도구 중 격리(`.git` 없음)에서 깨지는 테스트 목록 | R07 | 각 도구를 `merge-gate isolate --test-command …`로 1회 | M2 |
| U08 | exec-critic `--repo`를 모노레포 루트로, `pythonpath`를 하위 폴더로 줄 때 동작 | 번들 형식 | 통합 픽스처가 바로 이 모양 | M2 |
| U09 | merge-gate `--paths`가 작업 트리 내용을 읽는가(`--content-root` 필요 여부) | fast 모드 시크릿 검사 | `cli.py` 133~147행 `collect_diff`·`analyze` 읽기 | M3 |
| U10 | exec-critic `status --json`에 `rounds_remaining`이 있는가(`verify` 결과에는 있음, `verify.py` 783행) | 라운드 가드 | `audit.py` 104~142행 `status()` 읽기 | M1 |
| U11 | `qualify`가 원본 작업 트리를 바꾸는가(`E_ORIGINAL_MUTATED` 대상) | CI에서 미러 복사와 충돌 | 실행 | M2 |
| U12 | exec-critic 샌드박스의 Windows 지원 범위 | Windows 통합 기대값 | exec-critic CI가 Windows에서 selftest를 돈다는 것만 확인(`ci.yml` 매트릭스) — verify 경로는 미확인 | M2 |

## 13. tech-archive 문서 → 모듈 매핑

경로는 `tech-archive/` 기준.

| 문서 | 가져온 개념 | 모듈·파일 | 구현 지점 | 검증 | 적용 차이 |
|---|---|---|---|---|---|
| `00-threads-automation-inbox/2026-12-05-execcritic-test-freeze.md` | ① base에서 깨끗하게 실패할 때만 동결(+11.4p) | `bundle.py`·`collect.py` ④ | CI에서 `qualify` 재실행 → 5면 BLOCK | E02, 통합 ② | 설계서는 qualify를 입구(사람)에서만. 이 Plan은 CI에서도 다시 돌린다(R05) |
| 〃 | ② 약한 테스트는 해롭다(−3.9p), 같은 흐름이 패치·테스트를 쓰면 스스로 통과 | `bundle.py`(동결 커밋 규칙) | 번들이 수정보다 먼저, 한 번만 | E06, S10 | — |
| `00-threads-automation-inbox/2026-12-04-merge-ready-eval-set.md` | 테스트 통과 ≠ 머지 가능(43%) | `judge.py` | `merge_ready`·`trustworthy` 없으면 PASS 불가(J2) | S07, 결합 행렬 9행 | — |
| `00-threads-automation-inbox/2026-12-05-code-graph-index.md` | `cycles`·`affected`를 완료 조건에, 인덱스는 커밋하지 않음 | `collect.py` ③·§4.3 | 새 순환 BLOCK, `affected` → 테스트 계획, `.codegraph` 커밋 BLOCK | E10·E14, 통합 ④ | 기존 순환은 WARN(설계서와 같음) |
| `00-threads-automation-inbox/2026-12-04-eval-context-isolation.md` | 검증자 격리 4겹 | (merge-gate 몫) `testrun.py` | 격리 가드의 `PYTHONPATH`를 보존해 L4 유지 | U05 | 어댑터가 격리를 대신 보증하지 않음(§4.1) |
| `00-threads-inbox/2026-12-02-agent-code-review-capacity.md` | 리뷰 용량 200~400줄 → PR ≤ 400줄 | `collect.py` ①(C40) | `policy.max_lines` 400, `size_exclude` | E19, 통합 ⑥ | merge-gate `ADDED_LINES_LARGE`(5000)와 별도 체크(§14 Q7) |
| `00-threads-automation-inbox/2026-12-04-done-line-rollback.md` | `DONE:` 한 줄 + 작업 전 커밋, git이 1차 롤백 | (agent-hooks·merge-gate 몫), `bundle.py` | 동결 커밋이 "작업 전 커밋" 역할. 완료 선언은 agent-hooks(메시지)·merge-gate(`DONE.md`) 두 곳 | AC17, 통합 픽스처 | — |
| `00-threads-automation-inbox/2026-12-05-git-worktree-parallel-agents.md` | 워크트리로 작업 공간 분리 | `collect.py`(base 인덱스) | `git worktree add --detach`로 base를 따로 체크아웃 | E27 | 병렬 에이전트가 아니라 base 비교에 사용 |
| `00-threads-automation-inbox/2026-12-04-claude-code-hooks-selective.md` | 훅은 실패해도 조용하고 매 호출에 지연을 더한다 → 완료 강제 훅을 고르는 기준 | `config.py`(hook)·`report.py` | fast 모드·마감 100초·출력 꼬리 20줄 | E25, AC19 | — |
| `00-threads-automation-inbox/2026-12-10-unhobbling-agent-harnesses.md` | 이미 확인한 일을 다시 시키는 의식(verify-ritual)은 해롭다 | 훅 배선 | 완료 시점 1회 체크만(매 도구 호출 리뷰 아님) | AC18 | — |
| `00-threads-automation-inbox/2026-12-04-claude-security-ci-gate.md` | CI 게이트로 보안 검사 | 루트 `ci.yml` PR job | 시크릿은 merge-gate diff 가드가 PR job에서 | 통합 ③ | 별도 보안 스캐너는 붙이지 않음 |

## 14. 자체 점검 — 설계서 §4.2 질문 8개

| Q | 질문 | 답 | 답한 곳 |
|---|---|---|---|
| Q1 | 테스트를 두 번 돌릴 것인가, exec-critic 결과를 `--test-report`(+`--trust-report`)로 넘길 것인가 | **두 번 돌린다.** `--test-report`만으로는 `isolation=None`이라 `merge_ready=false`(`evaluator.py` 486~494행, `cli.py` 151~156행). 신뢰를 얻으려면 어댑터가 격리 보고서를 위조해야 한다(503~511행). 비용은 계획 축소로, CI는 HEAD 1회 | §4.1, §0 사실 1, AC08 |
| Q2 | 번들 없는 PR의 WARN을 CI에서 실패로 볼 것인가, 에이전트·사람 PR 구분 | **통과로 본다**(ci 스타일 WARN → 0). 에이전트 PR은 브랜치 접두(`agent/`·`claude/`) 또는 라벨(`agent-pr`)로 식별해 결과 JSON `agent_pr:true`로 기록. 2주 뒤 지표를 보고 `bundle.require_for_agent_pr:true`(에이전트 PR의 번들 없음 → NEEDS_HUMAN → CI 실패)로 전환 여부 결정. 사람 PR에는 번들을 요구하지 않는다 | §5.1·§5.2 스타일 표·§9.5 |
| Q3 | 토큰을 어디에 두는가, 번들 파일은 커밋하는가 | **토큰은 저장소 밖**(`~/secure/…`, exec-critic README 43~45행). CI secret에도 두지 않는다 — `verify`·`qualify`·`audit`에는 토큰 인자가 없고(`cli.py` 54~90행) `freeze`만 필요하며, freeze는 사람이 한다. **번들은 커밋한다**: `bundles/<ISSUE>.json` + 동결 미러 사본 `bundles/<ISSUE>.frozen.json`을 수정보다 먼저 별도 커밋(동결 커밋 규칙). exec-critic 원장·앵커는 로컬 상태 디렉터리에만(저장소 안 앵커는 `E_ANCHOR_IN_REPO`, `verify.py` 439~440행) | §6.4, §0 사실 2·3 |
| Q4 | 도구 폴더마다 인덱스·상태를 따로 둘 것인가, `affected`의 폴더 경계 | **py-codegraph 인덱스는 폴더마다**(13개 폴더의 `tests/` 모듈 이름 충돌), exec-critic·merge-gate는 루트 하나. `affected`는 폴더 경계를 넘지 않고, 번들은 한 폴더 안(`DG-U021`) | §4.2 |
| Q5 | base `cycles`를 어떻게 확보하나, `.codegraph/` 커밋 금지 | **base 체크아웃**(`git worktree add --detach <merge-base>`) + `init` + 캐시(키: 도구·SHA·버전). 아티팩트는 main CI가 바뀐 도구만 돌아 SHA별로 없을 때가 많아 버림. `.codegraph/`는 루트 `.gitignore` 31행이 막고, 강제 추가는 `DG-C41` BLOCK | §4.3 |
| Q6 | Stop 훅 fast 모드 범위(300초), fast의 WARN 통과가 hobble-audit `verify-ritual`에 걸리지 않는가 | fast = 변경 수집·`.codegraph` 커밋·번들 규칙·`update --fast`/`status`/head `cycles`·`audit`(라운드 미소모)·merge-gate diff 가드. 테스트·`qualify`·`verify`·base 인덱스·리뷰 용량은 생략. 마감 100초, BLOCK만 exit 20(`stop_gate`는 0 아니면 거부, `guards.py` 898행). hobble-audit `verify-ritual`은 "완료 기준 검사·테스트 실행"을 가드로 **제외**하고(README 32행), `per-call-reviewer`는 "완료 시점 1회 리뷰"를 제외한다(33행) → Stop 시점 1회 체크는 해당 없음. AC18이 실제 스캔으로 확인 | §2.3, §6.2, §5.3 (d), §12.1 |
| Q7 | `--max-lines 400`과 merge-gate 이상치 검사의 중복, 생성 파일·픽스처 | **별도 체크로 둔다.** merge-gate는 이상치(추가 5000줄 `ADDED_LINES_LARGE`, 삭제 비율 0.6 `DELETION_RATIO`, 파일 크기 — `config.py` 54~60행, `diff_guard.py` 796~821행)를, dev-gate C40은 리뷰 용량(추가+삭제 400)을 본다. 기준과 목적이 달라 같은 수치를 두 번 세지 않는다. 계산에서 `policy.size_exclude`(픽스처·평가셋·lock) ∪ merge-gate `fixture_paths`를 뺀다. 둘 다 나와도 판정은 한 번(WARN) | §5.1, E19 |
| Q8 | 2주간 어떤 지표를 남길지 | `reports/dogfood.md`에 PR job 아티팩트에서 집계: ① 판정 분포(PASS/WARN/BLOCK/NEEDS_HUMAN/ERROR) ② `caught_by` 도구별 건수 ③ **단독이었으면 놓쳤을 건수** = 판정 BLOCK인데 `standalone`에서 어떤 도구가 0이었던 PR 수(도구별) ④ 번들 있는 PR 비율·에이전트 PR 비율 ⑤ NEEDS_HUMAN 사유별 건수 ⑥ job 소요 p50·p95. ③이 §3.2 선정 이유 1의 사후 증거다. 집계는 `gh run download`로 PR job 아티팩트를 한 디렉터리에 모은 뒤 `python -m dev_gate explain --aggregate DIR --markdown reports/dogfood.md`로 낸다(M4, `explain` 안 ~60줄) | §5.4 `standalone`, §9.5 |

**판정**: 8개 질문 모두 답했다. 코드로 확인해 설계서와 다르게 정한 것은 5건이다 — Q1(위임 불가 근거), Q3(CI에서 verify 불가 → qualify+audit), Q6(훅 종료 코드 매핑), 통합 ④(WARN→BLOCK), 실패 주입 F05·⑤(DB 삭제·손상은 BLOCK이 아님).
