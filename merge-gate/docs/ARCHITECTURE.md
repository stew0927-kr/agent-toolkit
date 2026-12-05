# merge-gate 아키텍처

이 문서는 merge-gate의 구성 요소, 판정식, 격리 메커니즘, CLI·JSON 계약을 정의합니다. 구현은 이 문서를 따르며, 문서와 코드가 어긋나면 문서를 먼저 고칩니다.

## 1. 목표와 비목표

### 목표

1. **테스트 통과와 머지 가능성을 분리한다.** `tests_passed`만으로 통과시키지 않고 `merge_ready`, `trustworthy`를 별도로 계산한다.
2. **검증자 오염을 막는다.** 테스트가 사용자의 홈, 이전 작업 기억, 외부 캐시, 원본 저장소를 건드리지 못하게 4겹으로 격리한다.
3. **AI의 과잉 수정을 막는다.** 허용 경로 밖 변경, 시크릿, 인코딩 훼손, 대량 삭제를 커밋 전에 차단한다.
4. **완료 선언과 증빙을 요구한다.** `DONE:` 한 줄과 `EVIDENCE:` 파일이 없으면 머지 준비로 보지 않는다.
5. **어디서나 돈다.** 파이썬 3.10+ 표준 라이브러리만 사용하고, 네트워크 없이 결정적으로 동작한다.

### 비목표

- GitHub API 호출, PR 코멘트 작성, 자동 머지 실행 (CI 워크플로가 CLI를 호출하는 것까지가 범위)
- 언어별 린터·포매터 대체 (테스트 명령은 사용자가 지정)
- 완전한 OS 샌드박스(컨테이너·seccomp). 격리는 *실수와 오염*을 막는 방어선이지 악성코드 격리기가 아니다.
- 시크릿 스캐너의 모든 provider 커버. 알려진 패턴 + 일반 대입 휴리스틱까지.

## 2. 전체 구조

```
                    ┌─────────────────────────────┐
  git diff ────────▶│ diff_guard                  │
  (staged/range/    │  scope · encoding · secret  │──┐
   patch/paths)     │  anomaly · conflict         │  │
                    └─────────────────────────────┘  │
                                                     ▼
  test command ────▶┌─────────────────────────────┐  ┌──────────────────┐
  (or report)       │ isolation                   │─▶│ evaluator        │
                    │  L1 workdir  L2 env         │  │  gate merge      │
  DONE.md ─────────▶│  L3 readonly L4 state       │  │  score · verdict │
                    └─────────────────────────────┘  └────────┬─────────┘
                                                              ▼
                                                   ┌──────────────────┐
                                                   │ scorecard        │
                                                   │ JSON + Markdown  │
                                                   └──────────────────┘
  evals/cases/* ───▶ evalgate ──▶ evaluator (동일 경로) ──▶ metrics
```

핵심 원칙: **평가 경로는 하나다.** 실제 PR 검사(`check`)와 동결 평가(`eval`)는 같은 `evaluator.evaluate()`를 호출한다. 평가셋이 실제 판정과 다른 코드를 타면 지표가 의미를 잃는다.

## 3. 모듈 책임

| 모듈 | 책임 | 주요 공개 함수 |
|---|---|---|
| `merge_gate/cli.py` | 인자 파싱, 종료 코드, 콘솔 요약 | `main(argv)` |
| `merge_gate/diff_guard.py` | diff 수집·파싱, 5종 검사 | `collect_diff`, `analyze` |
| `merge_gate/globmatch.py` | `**` 지원 glob→정규식 | `matches`, `match_any` |
| `merge_gate/gitutils.py` | git 서브프로세스, 트리 해시 | `run_git`, `tree_manifest`, `diff_manifest` |
| `merge_gate/isolation.py` | 4겹 격리 실행, 감사 추적 해석 | `run_isolated` |
| `merge_gate/evaluator.py` | 게이트 종합, 점수, 판정, 완료 기준 | `evaluate`, `check_done`, `parse_test_output` |
| `merge_gate/scorecard.py` | 리포트 직렬화 | `to_json`, `to_markdown` |
| `merge_gate/evalgate.py` | 케이스 로드, 일괄 평가, 동결 검증 | `run_eval`, `freeze_evals` |
| `merge_gate/config.py` | 기본 설정·병합·검증 | `load_config`, `DEFAULT_CONFIG` |
| `merge_gate/_sandbox/sitecustomize.py` | 격리 프로세스 감사 훅 | (자동 로드) |

## 4. Diff Guard

### 4.1 입력 소스

| 플래그 | git 명령 | 내용 소스 |
|---|---|---|
| `--staged` | `git diff --cached -M -p` | `git show :path` |
| `--range A..B` | `git diff A..B -M -p` | `git cat-file blob B:path` |
| `--patch FILE` | 파일 파싱 | `--content-root`(기본: 현재 디렉터리)의 파일 |
| `--paths P...` | 변경 목록으로 간주 | 저장소 루트의 파일 |

git 호출은 `git -c core.quotepath=false`로 UTF-8 경로 이스케이프를 끕니다. diff 파서는 `diff --git`, `new file mode`, `deleted file mode`, `rename from/to`, `---/+++`, `@@`, `Binary files`를 상태 기계로 처리합니다. 경로가 공백·한글·따옴표를 포함해도 `---`/`+++` 줄을 우선합니다.

### 4.2 경로 규칙

- 패턴 문법: `*`는 `/`를 넘지 않고, `**`는 넘는다. `dir/`는 `dir/**`와 같다.
- `deny_paths`가 `allow_paths`보다 우선한다. 하나라도 걸리면 critical.
- `allow_paths` 기본값은 `["**"]`. 저장소 설정에서 좁히는 것을 권장한다.
- `..`로 저장소 밖을 가리키는 경로, 절대경로는 critical.
- rename은 **old_path와 new_path 모두** 검사한다(밖으로 빼돌리기 방지).
- `fixture_paths`에 일치하는 경로는 검사에서 제외한다. 평가 픽스처처럼 일부러 시크릿·비정상 인코딩을 품은 테스트 데이터를 위한 **명시적 예외**이며, 기본값은 비어 있다. 예외를 넓게 잡으면 가드가 약해지므로 저장소 설정에 이유와 함께 남긴다.

### 4.3 검사 항목과 코드

| 게이트 | 코드 | 심각도 | 조건 |
|---|---|---|---|
| scope | `PATH_DENIED` | critical | `deny_paths` 일치 |
| scope | `PATH_NOT_ALLOWED` | critical | `allow_paths` 불일치 |
| scope | `PATH_ESCAPE` | critical | `..`/절대경로 |
| scope | `MERGE_CONFLICT_MARKER` | critical | 추가 줄에 `<<<<<<<`, `=======`, `>>>>>>>` |
| scope | `NO_CHANGES` | major | 변경 0건 |
| secrets | `SECRET_OPENAI` | critical | `sk-…` 20자 이상, `sk-proj-…` |
| secrets | `SECRET_GITHUB` | critical | `ghp_/gho_/ghu_/ghs_/ghr_` 36자, `github_pat_` |
| secrets | `SECRET_AWS` | critical | `AKIA`/`ASIA` + 16자 |
| secrets | `SECRET_PRIVATE_KEY` | critical | `-----BEGIN … PRIVATE KEY-----` |
| secrets | `SECRET_GOOGLE` | critical | `AIza` + 35자 |
| secrets | `SECRET_SLACK` | critical | `xox[baprs]-…` |
| secrets | `SECRET_STRIPE` | critical | `sk_live_`/`rk_live_` |
| secrets | `SECRET_JWT` | major | `eyJ….eyJ….…` |
| secrets | `SECRET_GENERIC` | major | `api_key/secret/password/token = "12자 이상"` (플레이스홀더 제외) |
| encoding | `ENCODING_INVALID_UTF8` | critical | strict UTF-8 디코딩 실패 |
| encoding | `ENCODING_UTF16` | major | UTF-16/32 BOM |
| encoding | `ENCODING_BOM` | minor | UTF-8 BOM |
| encoding | `ENCODING_MIXED_EOL` | minor | CRLF와 LF 혼재 |
| encoding | `ENCODING_NUL` | critical | 텍스트 취급 파일에 NUL |
| anomaly | `FILE_TOO_LARGE` | major | `max_file_bytes` 초과 |
| anomaly | `FILE_TOO_LARGE_BLOCK` | critical | `max_file_bytes_block` 초과 |
| anomaly | `DELETION_RATIO` | major | 삭제/전체 변경 줄 ≥ 0.6 (40줄 이상일 때) |
| anomaly | `DELETED_FILES_RATIO` | major | 삭제 파일 비율 ≥ 0.4 (3개 이상일 때) |
| anomaly | `ADDED_LINES_LARGE` | major | 추가 줄 ≥ 5000 |
| anomaly | `BINARY_ADDED` | info | 바이너리 추가 |
| style | `TRAILING_WHITESPACE` | minor | 추가 줄 끝 공백/탭 (파일당 3건까지) |

시크릿 오탐 억제: 값에 `example`, `dummy`, `fake`, `placeholder`, `redacted`, `changeme`, `xxxx`, `your_`, `${`, `<`, `os.environ`, `getenv`, `process.env`가 있으면 무시합니다. 줄에 `pragma: allowlist secret`이 있으면 그 줄은 건너뜁니다. 리포트에는 값을 마스킹(`sk-pr…(48자)`)해서 싣습니다.

바이너리 판별: 앞 8KB에 NUL이 있으면 바이너리로 보고 텍스트 검사를 건너뜁니다. 바이너리는 크기 검사만 적용합니다.

## 5. 4겹 격리 (`isolation.py`)

검증 명령은 **원본 저장소가 아니라 임시 복사본**에서 돌고, 환경은 화이트리스트로 재구성되며, 원본은 해시로 감시되고, 프로세스 내부는 감사 훅으로 상태 접근을 차단합니다.

### L1 — 임시 격리 작업 디렉터리

- `tempfile.mkdtemp(prefix="merge-gate-")` 아래 `work/`에 저장소를 복사한다.
- 제외: `.git`, `__pycache__`, `*.pyc`, `.pytest_cache`, `node_modules`, `.venv`, `venv`, `.mypy_cache`, `.ruff_cache`.
- 복사본 파일 수·바이트 수를 기록. `--keep-workdir`일 때만 보존한다.

### L2 — 환경변수 화이트리스트

- 부모 환경에서 다음만 가져온다: `PATH`, `LANG`, `LC_ALL`, `TZ`, `TERM`, `SYSTEMROOT`, `SYSTEMDRIVE`, `COMSPEC`, `PATHEXT`.
- 새로 설정: `HOME`/`USERPROFILE`→샌드박스 `home/`, `XDG_CACHE_HOME`/`XDG_CONFIG_HOME`→샌드박스 내부, `TMPDIR`/`TEMP`/`TMP`→샌드박스 `tmp/`, `PYTHONPATH`→감사 훅 디렉터리만, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONHASHSEED=0`, `PYTHONUNBUFFERED=1`, `NO_COLOR=1`, `CI=1`.
- 시크릿성 변수(`*TOKEN*`, `*KEY*`, `*SECRET*`, `*PASSWORD*`)는 이름만 검사해도 부모 환경에서 애초에 넘기지 않는다.
- 이 레이어는 "검증자가 사용자의 자격증명을 읽지 않는다"를 보장한다.

### L3 — 읽기 전용 검증 + 변조 감시

- 실행 전 원본 저장소(및 `--watch` 추가 경로)의 `size + sha256` 매니페스트를 뜬다.
- 실행 후 다시 떠서 차이를 계산한다. 하나라도 바뀌면 `ISO_ORIGINAL_MODIFIED` critical → `BLOCK`.
- 작업 복사본 내부 변경은 정상(테스트 산출물)이므로 감시하지 않는다.

### L4 — 메모리·외부 상태 차단

- `merge_gate/_sandbox/sitecustomize.py`를 `PYTHONPATH`에 넣어 검증 프로세스 시작 시 `sys.addaudithook`을 설치한다.
- 환경 플래그: `MERGE_GATE_NO_MEMORY=1`, `MERGE_GATE_NO_CACHE=1`을 요구하고, 훅이 시작 시 이 값을 트레이스 헤더에 기록한다(자식이 실제로 받았는지 증명).
- `forbid_patterns`(`memory/`, `.ssh`, `.aws`, `.config/gh`, `.pickle`, `.netrc`, `node_modules/.cache`)에 해당하는 경로 접근은 읽기는 기록, 쓰기는 차단.
- 샌드박스 밖 쓰기(`open` with `w/a/x/+`, `os.remove`, `os.rename`, `os.mkdir`, `shutil.*`)는 `ISO_WRITE_OUTSIDE`로 기록하고 `PermissionError`로 막는다.
- `socket.connect`/`getaddrinfo`는 기본 차단(`allow_network=true`면 허용)하고 `ISO_NETWORK`으로 기록한다.
- 트레이스는 JSON Lines: `guard_loaded`(pid, flags), `write_outside`, `network`, `forbidden_path`, `subprocess` 이벤트.
- 파이썬이 아닌 명령은 훅이 로드되지 않으므로 **L4는 "미검증"** 으로 표시하고 `trustworthy=false`로 내린다. 거짓 통과보다 정직한 미검증이 낫다.

### 격리의 한계 (문서화된 경계)

- 감사 훅은 CPython 내부 이벤트만 본다. C 확장·별도 바이너리·git 같은 서브프로세스의 파일 쓰기는 L3 해시가 잡는다(원본에 한해).
- OS 수준 샌드박스가 아니므로 커널 익스플로잇·의도적 우회는 막지 못한다.
- Windows에서는 심볼릭 링크·ACL 차이가 있어 `realpath` 기준으로 비교한다.
- 네트워크 차단은 파이썬 `socket` 이벤트 기준이며, 외부 바이너리의 네트워크는 막지 않는다.

## 6. 스코어카드

### 6.1 발견과 점수

```
score = clamp(0, 100 − Σ weight(severity))
weight: critical 40 · major 15 · minor 5 · info 0
```

### 6.2 게이트 상태

각 게이트는 소속 발견의 최고 심각도로 상태를 정한다.

| 게이트 | BLOCK 조건 | WARN 조건 |
|---|---|---|
| `scope` | critical 존재 | major 존재 |
| `secrets` | critical 존재 | major 존재 |
| `encoding` | critical 존재 | major/minor 존재 |
| `anomaly` | critical 존재 | major 존재 |
| `tests` | 실행됐고 실패 | 미실행 |
| `isolation` | 오염/네트워크/차단 위반 또는 명령 실패 | 미실행, L4 미검증, 경고 |
| `done` | — | 선언/증빙 누락 |

### 6.3 판정

```
if any gate == BLOCK:            verdict = BLOCK
elif any gate == WARN or score < 90: verdict = WARN
else:                            verdict = PASS
```

### 6.4 두 플래그

```
tests_passed = tests.executed and rc == 0 and failed == 0 and errors == 0

merge_ready = verdict != BLOCK
              and tests_passed
              and done.status == pass
              and no finding with severity in {critical, major}

trustworthy = merge_ready
              and isolation.executed and all 4 layers verified
              and tests.ran is not None
              and done.evidence_verified
```

`merge_ready`는 "이 변경이 머지 가능한가", `trustworthy`는 "그 판정을 믿을 수 있는가"입니다. 격리 없이 돌린 검사는 `merge_ready=true, trustworthy=false`가 될 수 있습니다.

### 6.5 리포트 JSON (`merge-gate/report/v1`)

```json
{
  "schema": "merge-gate/report/v1",
  "tool": {"name": "merge-gate", "version": "1.0.0"},
  "generated_at": "2026-12-04T02:10:00+09:00",
  "repo": "/path/to/repo",
  "source": "range:HEAD~1..HEAD",
  "verdict": "WARN",
  "score": 85,
  "tests_passed": true,
  "merge_ready": false,
  "trustworthy": false,
  "reasons": ["done: DONE line missing"],
  "gates": {"scope": {"status": "pass", "findings": 0}, "…": {}},
  "findings": [{"code": "ENCODING_BOM", "severity": "minor", "gate": "encoding",
                "path": "src/app.py", "line": 1, "message": "UTF-8 BOM", "evidence": "…"}],
  "diff": {"files": 3, "added": 40, "deleted": 2, "binary": 0,
           "detail": [{"path": "src/app.py", "status": "modified", "added": 38, "deleted": 2}]},
  "tests": {"executed": true, "passed": true, "returncode": 0, "ran": 42,
            "failed": 0, "errors": 0, "skipped": 0, "isolated": true},
  "isolation": {"executed": true, "ok": true,
                "layers": {"workdir": true, "env": true, "readonly": true, "state": true},
                "violations": [], "in_place": false},
  "done": {"declared": true, "line": "…", "status": "pass",
           "evidence": [{"path": "tests/", "exists": true, "kind": "dir"}]}
}
```

## 7. 동결 평가셋

### 7.1 케이스 구조

```
evals/cases/c07_secret_in_config/
  case.json        # 메타데이터 (아래)
  change.diff      # unified diff
  DONE.md          # 완료 선언 픽스처 (없으면 누락 케이스)
  src/config.py    # diff 내용 검증용 픽스처
  evidence/…       # 증빙 픽스처
```

```json
{
  "id": "c07_secret_in_config",
  "title": "OpenAI 키가 설정 파일에 추가됨",
  "patch": "change.diff",
  "config": {"allow_paths": ["src/**", "DONE.md"]},
  "tests": {"returncode": 0, "ran": 31, "failed": 0, "errors": 0},
  "isolation": {"status": "ok",
                "layers": {"workdir": true, "env": true, "readonly": true, "state": true},
                "violations": []},
  "expect": {"verdict": "BLOCK", "codes": ["SECRET_OPENAI"]}
}
```

`tests`, `isolation`은 그 시점 CI가 기록한 증거를 동결한 것입니다. 평가는 diff·완료 기준을 **실제로 다시 계산**하고, 테스트/격리는 기록을 재생합니다.

`isolate`의 케이스 기록 형식:

```json
"isolation": {"status": "contaminated",
              "layers": {"workdir": true, "env": true, "readonly": false, "state": true},
              "violations": [{"code": "ISO_WRITE_OUTSIDE", "path": "/home/user/notes.md"}]}
```

`status`는 `ok` | `contaminated` | `not_run` 중 하나입니다.

### 7.2 지표

| 지표 | 정의 |
|---|---|
| `solved_rate` | 기대 verdict와 실제 verdict가 같고 기대 코드가 모두 발견된 케이스 비율 |
| `tests_passed_rate` | `tests.returncode == 0`인 케이스 비율 (테스트만 봤을 때의 착시) |
| `merge_ready_rate` | `merge_ready=true` 비율 |
| `trustworthy_rate` | `trustworthy=true` 비율 |
| `false_pass_rate` | 기대가 `BLOCK`인데 `PASS`로 통과시킨 비율 (가장 위험) |
| `verdict_accuracy` | verdict 일치 비율 |

`solved_rate`와 `merge_ready_rate`의 간격이 곧 "테스트 통과 ≠ 머지 가능"의 크기입니다.

### 7.3 동결

`evals/FROZEN.json`은 각 케이스 디렉터리의 파일별 sha256을 담습니다. `eval`은 실행 전에 무결성을 검사해 변조·추가·삭제를 `EVAL_SET_MODIFIED`(major)로 보고합니다. 기대값을 느슨하게 고쳐 통과율을 올리는 것을 막기 위한 장치입니다.

```
python -m merge_gate eval --freeze     # FROZEN.json 갱신 (의도적 변경 시에만)
```

## 8. CLI 계약

```
merge-gate check   [--repo PATH] (--staged | --range A..B | --patch FILE | --paths P...)
                   [--config FILE] [--content-root DIR]
                   [--test-command CMD | --test-report FILE | --no-isolation]
                   [--isolation-report FILE] [--done-file FILE]
                   [--json FILE] [--markdown FILE] [--quiet]
merge-gate isolate [--repo PATH] [--test-command CMD] [--config FILE]
                   [--timeout SEC] [--watch PATH ...] [--keep-workdir]
                   [--json FILE] [--markdown FILE] [--quiet]
merge-gate eval    [--evals DIR] [--json FILE] [--markdown FILE] [--freeze] [--strict]
merge-gate version
```

`--repo` 기본값은 현재 디렉터리. `check`에서 diff 플래그를 생략하면 `--staged`로 간주합니다.

`--test-report FILE`은 다음 형태의 JSON을 받습니다(외부 CI가 만든 결과를 재사용할 때):

```json
{"returncode": 0, "ran": 42, "failed": 0, "errors": 0, "skipped": 1, "passed": true, "isolated": true}
```

### 종료 코드

| 코드 | 의미 |
|---|---|
| 0 | PASS (또는 eval 전 케이스 해결) |
| 10 | WARN (또는 eval 정확도 0.8 이상 1.0 미만) |
| 20 | BLOCK (또는 eval 정확도 0.8 미만, `--strict`에서 미해결 존재) |
| 2 | 사용법·설정 오류 |
| 3 | 내부 오류(git 실행 실패 등) |

## 9. 결정성과 이식성

- 시간은 리포트의 `generated_at`에만 들어가고 판정에는 영향이 없다.
- 파일 순회는 정렬, 발견 정렬은 `(gate, path, line, code)` 고정.
- `PYTHONHASHSEED=0`을 격리 환경에 넣는다.
- 경로 구분자는 비교 시 `/`로 통일한다.
- 셸 명령은 `shlex.split`으로 나누고 `shell=False`로 실행한다. 첫 토큰이 `python`/`python3`이면 `sys.executable`로 치환한다.
- 외부 패키지·네트워크·git 훅에 의존하지 않는다.

## 10. 보안 모델

- merge-gate는 **신뢰 경계 안쪽 도구**다. 검사 대상 코드가 고의로 도구를 속이는 상황(악성 테스트)은 완전히 막지 못한다.
- 리포트에는 시크릿 원문을 싣지 않는다. 앞 4자 + 길이로 마스킹한다.
- 격리 복사본은 종료 시 삭제한다. `--keep-workdir`은 디버깅용이며 사용자가 명시할 때만.
- CI에서 `GITHUB_TOKEN` 등은 환경 화이트리스트에 의해 검증 프로세스로 전달되지 않는다. 테스트가 토큰을 필요로 하면 그 자체를 신뢰 경계로 재검토해야 한다.
