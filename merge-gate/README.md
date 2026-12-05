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
```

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

## 판정 규칙

| 판정 | 조건 | 의미 |
|---|---|---|
| `BLOCK` (20) | critical 발견 또는 테스트 실패·경로 이탈·시크릿·격리 오염 | 머지 금지 |
| `WARN` (10) | major/minor 발견, 점수 < 90, 테스트/격리 미실행 | 사람이 보고 판단 |
| `PASS` (0) | 발견 0, 테스트 통과, 완료 기준 충족 | 머지 가능 |

점수는 100에서 critical −40, major −15, minor −5를 차감합니다(0에서 멈춤). 판정과 별개로 두 플래그를 함께 냅니다.

- `merge_ready` — BLOCK이 아니고, 테스트 통과, 완료 기준 충족, major 이상 없음
- `trustworthy` — `merge_ready` + 4겹 격리가 실제로 4/4 검증됨 + 테스트 수 파싱됨 + 증빙 확인됨

`tests_passed=true`인데 `merge_ready=false`인 케이스가 이 도구가 존재하는 이유입니다.

## 자기 실측

마지막 실행: 2026-12-04, `range:<첫 커밋>..HEAD` + `python -m unittest discover -s tests`

```
merge-gate v1.0.0  range:<첫 커밋>..HEAD
  scope PASS · secrets PASS · encoding PASS · anomaly PASS
  tests PASS  133 ran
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
tests/            # unittest 133개, 오프라인
evals/            # 동결 케이스 20개 + FROZEN.json
```

자세한 설계는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), 단계 계획과 검증 기록은 [`docs/PLAN.md`](docs/PLAN.md)를 보세요.
