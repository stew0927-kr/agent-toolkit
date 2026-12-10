# merge-gate 🛡️

**"테스트는 통과했는데, 머지해도 되는가?"** 를 한 줄로 답하는 에이전트 작업·PR 머지 품질 게이트입니다.

에이전트가 만든 변경은 테스트만 통과했다고 끝나지 않습니다. 결제 키가 소스에 섞여 있고, 허용 범위 밖 인프라 파일을 건드렸고, 검증 자체가 사용자의 홈 디렉터리나 이전 작업 기억을 읽으며 오염됐을 수 있습니다. merge-gate는 **4개 게이트 + 4겹 격리 검증**으로 그 차이를 드러내고, `PASS`(0) / `WARN`(10) / `BLOCK`(20)으로 판정합니다.

- **diff 가드** — `allow_paths`/`deny_paths` 이탈, UTF-8/BOM/혼합 개행, 시크릿(`sk-…`, `ghp_…`, `AKIA…`, private key …), 대용량·삭제 비율 이상치, 충돌 마커
- **4겹 격리 러너** — 임시 작업 디렉터리 / 환경변수 화이트리스트 / 원본 트리 해시 감시 / 메모리·외부 상태 차단 플래그와 감사 훅
- **스코어카드** — 테스트·diff·격리·완료 기준(`DONE:` 한 줄 + `EVIDENCE:` 증빙)을 합산한 점수와 JSON/Markdown 리포트
- **동결 평가셋** — `evals/`의 20개 과거 케이스로 `tests_passed_rate`와 `merge_ready_rate`를 분리 측정, `FROZEN.json`으로 평가셋 변조 감시

**런타임은 파이썬 3.10+ 표준 라이브러리만 씁니다.** 설치·의존성·네트워크가 필요 없어 로컬 Windows, Oracle ARM64, GitHub Actions 어디서든 그대로 돕니다.

---

## 30초 시작

```bash
cd repos/merge-gate

# 지금 스테이징된 변경 + 테스트를 4겹 격리 안에서 검사
python -m merge_gate check --staged \
  --test-command "python -m unittest discover -s tests"

# 커밋 범위 검사, 리포트 두 장(JSON/Markdown) 저장
python -m merge_gate check --range HEAD~1..HEAD \
  --test-command "python -m unittest discover -s tests" \
  --json reports/self-check.json --markdown reports/self-check.md

# 동결 평가셋 20케이스 일괄 평가
python -m merge_gate eval --json reports/eval.json --markdown reports/eval.md

# Windows에서는 bin\merge-gate.cmd, POSIX에서는 bin/merge-gate 로도 실행
bin/merge-gate check --staged
```

콘솔 출력은 한눈에:

```
merge-gate v1.0.0  range:HEAD~1..HEAD  3 files  +128/-9
  scope      PASS   allow 3/3, denied 0
  secrets    PASS   0 hits in 128 added lines
  encoding   PASS   utf-8 3/3, bom 0, mixed-eol 0
  anomaly    PASS   max 12.4KB, deleted 6.6%
  tests      PASS   42 ran, 0 failed (isolated 4/4)
  done       PASS   DONE: … / evidence 2/2
  verdict    PASS   score 100   merge_ready=true trustworthy=true
```

## 명령

| 명령 | 하는 일 | 종료 코드 |
|---|---|---|
| `merge-gate check` | diff + 테스트 + 격리 + 완료 기준 종합 판정 | 0 PASS · 10 WARN · 20 BLOCK |
| `merge-gate isolate` | 테스트 명령만 4겹 격리에서 실행하고 오염 여부 보고 | 0 · 10 · 20 |
| `merge-gate eval` | `evals/` 동결 케이스 일괄 평가 + 지표 산출 | 0 · 10 · 20 |
| `merge-gate version` | 버전 출력 | 0 |

`check`의 diff 입력은 네 가지 중 하나입니다.

```bash
merge-gate check --staged                     # git diff --cached
merge-gate check --range main..HEAD           # git diff main..HEAD
merge-gate check --patch changes.diff         # 저장된 unified diff
merge-gate check --paths src/a.py docs/b.md   # 변경 파일을 직접 지정
```

테스트 결과는 세 가지 방식으로 넣을 수 있습니다.

```bash
--test-command "python -m unittest discover -s tests"   # 기본: 격리 러너가 실행
--test-report reports/tests.json                        # 외부 CI가 만든 결과
--no-isolation --test-command "..."                     # 격리 없이 실행(trustworthy=false)
--trust-report                                          # 외부 리포트를 trustworthy 산정에 포함
```

외부에서 만든 `--test-report`/`--isolation-report` JSON은 **기본적으로 판정에는 쓰이지만 `trustworthy`는 주지 않습니다**. 파일을 만든 쪽을 확인하지 않고 "격리까지 검증됨"이라고 말할 수 없기 때문입니다. 신뢰하는 CI 산출물이면 `--trust-report`를 명시하세요.

`--test-report`의 `passed`는 **불리언으로만** 해석하고(`"false"` 문자열은 false, `"maybe"`는 exit 2), `ran`이 없거나 0이면 `TESTS_NOT_RUN`으로 머지 준비를 막습니다. `exit 0` 하나는 테스트 증거가 아닙니다.

## 설정 (`merge-gate.json`)

```json
{
  "version": 1,
  "allow_paths": ["merge_gate/**", "tests/**", "docs/**", "evals/**", "README.md", "DONE.md"],
  "fixture_paths": ["evals/cases/**"],
  "deny_paths": [".env", "**/.env", "secrets/**", "**/*.pem", "**/id_rsa"],
  "max_file_bytes": 1048576,
  "max_file_bytes_block": 5242880,
  "deletion_ratio_warn": 0.6,
  "deleted_files_ratio_warn": 0.4,
  "done_line_file": "DONE.md",
  "done_line_prefix": "DONE:",
  "evidence_prefix": "EVIDENCE:",
  "evidence_required": true,
  "isolation": {
    "timeout_s": 600,
    "allow_network": false,
    "forbid_patterns": ["memory/", ".ssh", ".aws", ".config/gh", ".pickle", ".netrc"]
  }
}
```

`allow_paths`가 `["**"]`(기본값)이면 경로 제한 없이 `deny_paths`만 적용합니다. 저장소에 맞게 좁히는 것이 권장값입니다. `fixture_paths`는 평가 픽스처처럼 **일부러 시크릿·비정상 인코딩을 품은 테스트 데이터**를 검사에서 제외하는 명시적 예외입니다. 비워 두는 것이 기본이며, 넓게 잡으면 가드가 약해집니다.

글로브 문법은 `*`·`**`·`?`·`[ab]`(부정 `[!ab]`)·끝 `/`=`/**`입니다. 설정을 읽을 때 세 목록의 패턴을 **전부 컴파일해 보고**, 쓸 수 없는 문자 클래스(`[z-a]`, `[!]` 같은 타이포)는 그 패턴 이름을 달아 설정 오류(exit 2)로 끝냅니다. 예전에는 이런 패턴이 `re.error`로 새어 나와 traceback과 함께 판정 없이 죽었습니다. 정규식의 집합 연산(`[a&&b]`·`[a||b]`·`[a~~b]`)과 POSIX 클래스(`[[:alpha:]]`)는 이 글로브의 문법이 아닙니다 — 앞의 셋은 설정 오류로 거절하고, POSIX 클래스는 지원하지 않습니다(그 문자들을 문자 그대로의 집합으로 다룹니다).

## 판정 규칙

| 판정 | 조건 | 의미 |
|---|---|---|
| `BLOCK` (20) | critical 발견 또는 테스트 실패·경로 이탈·시크릿·격리 오염 | 머지 금지 |
| `WARN` (10) | major/minor 발견, 점수 < 90, 테스트/격리 미실행 | 사람이 보고 판단 |
| `PASS` (0) | 발견 0, 테스트 통과, 완료 기준 충족 | 머지 가능 |

점수는 100에서 critical −40, major −15, minor −5를 차감합니다(0에서 멈춤). 판정과 별개로 두 플래그를 함께 냅니다.

- `merge_ready` — BLOCK이 아니고, 테스트 통과(`ran > 0`), 완료 기준 충족, major 이상 없음, **4겹 격리가 실제로 실행됨**(in-place 아님)
- `trustworthy` — `merge_ready` + 격리가 4/4 검증됨 + 증빙 확인됨 + 리포트가 외부 파일이 아님

`tests_passed=true`인데 `merge_ready=false`인 케이스가 이 도구가 존재하는 이유입니다. 격리 없이(`--no-isolation`, `--test-report`만) 돈 검증은 "테스트는 통과했지만 머지 준비는 아님"으로 남습니다.

## 자기 실측

마지막 실행: 2026-12-04, `range:<첫 커밋>..HEAD` + `python -m unittest discover -s tests`

```
merge-gate v1.0.0  range:<첫 커밋>..HEAD
  scope PASS · secrets PASS · encoding PASS · anomaly PASS
  tests PASS  166 ran
  isolation PASS  layers 4/4
  done PASS  evidence 3/3
  verdict PASS  score 100  merge_ready=true trustworthy=true
```

동결 평가셋 20케이스 (`python -m merge_gate eval`):

| 지표 | 값 |
|---|---:|
| solved_rate | 1.00 |
| tests_passed_rate | 0.95 |
| merge_ready_rate | 0.40 |
| trustworthy_rate | 0.40 |
| false_pass_rate | 0.00 |

테스트는 95% 통과했지만 머지 준비 상태는 40%뿐입니다. 이 55%p 간격이 이 도구가 잡아내는 "테스트 통과 ≠ 머지 가능"입니다. 전체 결과는 [`reports/self-check.md`](reports/self-check.md), [`reports/eval.md`](reports/eval.md)에 있습니다.

## 구조

```
merge_gate/
  cli.py          # check / isolate / eval
  diff_guard.py   # 경로·인코딩·시크릿·이상치
  isolation.py    # 4겹 격리 러너
  evaluator.py    # 게이트 종합·판정
  scorecard.py    # JSON/Markdown 리포트
  evalgate.py     # 동결 평가셋 하네스
  globmatch.py    # ** 지원 경로 매칭
  gitutils.py     # git 호출·트리 해시
  _sandbox/sitecustomize.py  # 감사 훅(격리 L4)
tests/            # unittest 178개, 오프라인
evals/            # 동결 케이스 20개 + FROZEN.json
```

자세한 설계는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), 단계 계획과 검증 기록은 [`docs/PLAN.md`](docs/PLAN.md)를 보세요.

## 1차 감사 반영 (2026-12-06)

교차 감사(보안·계약 관점)의 치명·중대·경미 항목을 코드와 테스트로 반영했습니다.

| 항목 | 지금 동작 |
|---|---|
| 게이트 구성으로 자기 면제 | `fixture_paths: ["**"]` 같은 전체 와일드카드는 설정 오류(exit 2). `merge-gate.json`·`DONE.md`는 fixture 면제 대상이 아니고, diff에 `merge-gate.json`이 있으면 `GATE_CONFIG_CHANGED`(major) |
| fixture 범위 | fixture 면제는 `allow_paths` 안에서만. 시크릿 스캔은 fixture에서도 생략하지 않음 |
| L4 격리 훅 | 첫 차단 후 스스로 풀리지 않음(위반마다 `PermissionError`). `MERGE_GATE_GUARD_DONE` 환경변수를 없애 Python 자식도 훅을 다시 설치 |
| 비파이썬 자식 | `sh`·컴파일 바이너리·`ctypes`는 감사 훅 밖 → state 층을 "미검증"으로 내리고 `ISO_GUARD_GAP`(info)을 남김(과신 금지) |
| 테스트 리포트 | `passed` 엄격 불리언(문자열 `"false"`는 false), `ran=0`은 `TESTS_NOT_RUN`, 잘못된 타입은 traceback 대신 exit 2 |
| 격리 리포트 | 객체가 아니면 exit 2. 외부 리포트는 `--trust-report` 전까지 `trustworthy` 불가 |
| 인코딩 | UTF-16/32 파일도 `ENCODING_UTF16` + 디코딩 후 시크릿 스캔 |
| 시크릿 | 따옴표 없는 `db_password: …`/`POSTGRES_PASSWORD=…` 탐지. `# pragma: allowlist secret`는 일반 대입만 숨기고 `AKIA…` 같은 공급자 키는 그대로 보고 |
| 심볼릭 링크 | 커밋된 링크는 `SYMLINK_COMMITTED`(major), 저장소 밖 대상이면 critical. 링크를 따라 파일을 읽지 않음 |
| 경로 | `C:/…`, `C:\…` 드라이브 경로도 `PATH_ESCAPE` |
| 크기 | staged/range diff에도 바이트 상한. `--paths`는 block 상한 이상 파일을 읽지 않음 |

## 한계 (설계상 받아들인 것)

- **L4는 Python 자식만 감시합니다.** `os.system`·`ctypes`는 감사 자체가 불가능한 우회 수단이라 **차단하고** state 층을 미검증(`ISO_GUARD_GAP` major, `trustworthy=false`)으로 내립니다. `git`·`echo`처럼 감싼 도구가 띄우는 일반 바이너리는 훅 밖이지만 상태 실패로 보지 않고 `ISO_GUARD_SCOPE`(info)로만 드러냅니다 — 그 안의 쓰기는 커널/컨테이너 격리 없이는 볼 수 없습니다(도구 범위 밖).
- **`--test-report`/`--isolation-report`에는 서명이 없습니다.** 누가 만들었는지 검증할 수 없어 기본은 `trustworthy`를 막습니다(`--trust-report`로 사람이 승인).
- **`fixture_paths`는 여전히 시크릿을 봅니다.** 일부러 비정상 바이트를 품은 테스트 데이터는 경로·크기 검사만 면제됩니다. 평가 픽스처에 진짜 키를 넣으면 WARN 이상이 납니다.
- **diff는 메모리에 적재됩니다**(`max_patch_bytes`, `max_file_bytes_block` 상한 안에서). 상한을 크게 잡으면 그만큼 메모리를 씁니다.
- git 모드의 심볼릭 링크 판정은 `git ls-files -s`의 `120000` 모드를 읽습니다. 저장소 밖에 있는 파일에서 링크를 찾지는 못합니다.
