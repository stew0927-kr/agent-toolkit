# dev-gate 🚪

**동결-격리 개발 루프 게이트** — 에이전트가 만든 변경 하나를 `py-codegraph`(영향 범위·순환),
`exec-critic`(동결 테스트 자격·무결성), `merge-gate`(diff 가드·4겹 격리 테스트·완료 기준)에
서브프로세스로 물어 보고, 결과를 **판정 하나**와 "누가 잡았나"(`caught_by`)로 합칩니다.

하위 도구는 한 줄도 고치지 않습니다. dev-gate는 어댑터입니다.

- 표준 라이브러리만 (외부 패키지 0)
- 파이썬 3.10+, git 2.30+ (Linux·Windows·macOS)
- 판정: `PASS 0 / WARN 10 / BLOCK 20 / NEEDS_HUMAN 40 / ERROR 2`

## 보장하는 것

| # | 보장 | 이유 |
|---|---|---|
| ① | 번들(동결 테스트) 없는 변경에는 PASS가 나오지 않는다 | 동결 없이 "테스트 통과"는 증거가 아니다(불변식 J1) |
| ② | 판정 불가(exec-critic 6·9, `trustworthy=false`)는 PASS로 접히지 않는다 | 판정 불가를 통과로 읽으면 게이트가 아니다(J2) |
| ③ | 어떤 하위 도구가 BLOCK이면 다른 결과와 무관하게 BLOCK이다 | 결정적 결함은 환경 문제보다 먼저 고칠 일이다(R1) |
| ④ | 기존 4개 도구(`py-codegraph`·`exec-critic`·`merge-gate`·`agent-hooks`)를 고치지 않는다 | 도구의 종료 코드·README가 공개 계약이다 |

## 설치 없이 실행

```bash
# 저장소 어디서든: dev-gate 폴더의 런처를 부른다(설치·PYTHONPATH 불필요)
python dev-gate/dg.py check --mode ci --base origin/main

# 또는 dev-gate 폴더 안에서
cd dev-gate && PYTHONPATH=. python -m dev_gate check --mode ci --base origin/main
```

| 명령 | 하는 일 |
|---|---|
| `check` | 변경 하나를 판정(리포트 JSON·Markdown·텍스트) |
| `doctor` | 파이썬·git·도구 탐색·설정·훅 마감 정합 점검(D01~D12) |
| `selftest` | 내장 가짜 도구로 S01~S12 계약 확인(하위 도구 설치 불필요) |
| `explain` | 지난 판정의 근거를 사람 말로, 또는 여러 리포트를 도그푸딩 지표로 집계 |

도구 경로는 `DG_TOOL_<NAME>` 환경 변수 → `--tool NAME=PATH` → `dev-gate.json`의 `tools.<name>`
→ 같은 저장소의 형제 폴더 → `PATH` 순서로 찾습니다. **명시한 경로가 없으면 대체하지 않고**
`DG-U030`(exit 2)로 끝납니다.

## 모드

| 단계 | `full`(로컬, 에이전트 작업 후) | `ci`(PR job) | `fast`(Stop 훅) |
|---|---|---|---|
| 변경 수집 | `base...HEAD` | `base...HEAD` | `git diff HEAD` + 추적 안 된 파일 |
| py-codegraph | update·status·cycles(+base 비교)·affected | 같음 | update·status·cycles(base 캐시가 있으면) |
| exec-critic | `status` → `verify`(라운드 소모) | `qualify` + `audit` | `audit`(라운드 미소모) |
| merge-gate | `check --range` + 격리 테스트 | 같음 | `check --paths`(테스트 없음) |
| 리뷰 용량 | 검사 | 검사 | 생략 |
| 종료 코드 | `plain` | `ci` | `hook` |

`full`은 테스트를 **두 번** 돌립니다: exec-critic 샌드박스와 merge-gate 격리는 서로 다른 것을
봅니다(동결 테스트의 L3/L4 리포트 vs 원본 불변·상태 경로 접근). dev-gate는 `--test-report`로
신뢰를 대신 보증하지 않습니다.

## 종료 코드

| 판정 | `plain` | `ci` | `hook` |
|---|---:|---:|---:|
| PASS | 0 | 0 | 0 |
| WARN | 10 | **0** | **0** |
| BLOCK | 20 | 20 | 20 |
| NEEDS_HUMAN | 40 | 40 | **0** |
| ERROR | 2 | 2 | **0** |

- `ci`: 번들 없는 PR이 대부분인 동안 WARN을 실패로 보면 모든 PR이 막힙니다.
- `hook`: `agent-hooks`의 `stop_gate`는 체크의 0 아닌 종료를 모두 거부로 봅니다. 에이전트가
  스스로 풀 수 없는 것(NEEDS_HUMAN·ERROR)까지 막으면 루프가 멈추므로 BLOCK만 막고,
  나머지는 stderr에 `dev-gate: verdict=… `로 남깁니다.

## 번들 워크플로

dev-gate는 번들을 **읽기만** 합니다. 토큰은 사람이 발급하고 `freeze`에만 씁니다.

```bash
# 1) 자격 심사 — 동결 테스트가 base에서 깨끗하게 실패하는가
exec-critic qualify --repo . --bundle bundles/SH-1.json
# 2) attempt 토큰(사람) → 3) 동결
exec-critic attempt issue --repo . --issue-id SH-1 --attempt-id SH-1-a1 --out ~/secure/SH-1-a1.token
exec-critic freeze --repo . --bundle bundles/SH-1.json --attempt SH-1-a1 --token ~/secure/SH-1-a1.token
# 4) 미러를 저장소에 커밋(.exec-critic/는 gitignore라 CI가 볼 수 없다)
cp .exec-critic/FROZEN_BUNDLE.json bundles/SH-1.frozen.json
git add bundles/SH-1.frozen.json && git commit -m "freeze: SH-1"
```

동결 커밋 규칙(위반은 `NEEDS_HUMAN`): ① 번들은 범위 안에서 한 번만 바뀐다 ② 그 커밋이 첫
커밋이다 ③ 그 커밋은 번들 파일만 바꾼다 ④ 번들의 `base_commit`이 merge-base의 조상이다
⑤ 대상·동결 경로가 한 도구 폴더 안이다.

> exec-critic의 범위 검사는 `editable_paths` 밖 경로를 `V_OUT_OF_SCOPE`로 막습니다. 같은 PR에서
> `bundles/*.frozen.json`이나 `DONE.md`·`evidence/`를 커밋한다면 번들의 `editable_paths`에 그
> 경로를 넣어야 합니다(사본 변조는 audit이 해시로 다시 잡습니다). 자세한 재현은
> `docs/UPSTREAM.md`.

## 훅 연결

`.claude/agent-hooks.json`(대상 프로젝트)에 체크 하나를 넣습니다. `agent-hooks`가 이 명령을
`shell=True`, `cwd=<프로젝트 루트>`, 120초 타임아웃으로 실행합니다.

```json
{
  "stop_gate": {
    "enabled": true,
    "require_done": true,
    "require_evidence": true,
    "checks": [
      {"name": "dev-gate fast",
       "command": "python dev-gate/dg.py check --mode fast --exit-style hook",
       "timeout_seconds": 120}
    ],
    "check_timeout_seconds": 120
  }
}
```

- `hook.deadline_s`(기본 100)가 훅 체크 타임아웃보다 **10초 이상 작아야** 합니다(doctor D10).
- 훅은 **권위가 아닙니다**. 두 번째 Stop은 무조건 허용되고(`stop_hook_active`), 에이전트에게
  한 번 더 일하게 하는 장치입니다. 권위 있는 판정은 CI의 `check --mode ci`입니다.
- 훅 출력은 `agent-hooks`가 꼬리 2000자만 보여 주므로, 이유를 마지막 20줄에 몰아 씁니다.

## 한계

- **파이썬만** 영향 분석합니다(TS·JS는 merge-gate diff 가드만 받습니다).
- `unittest`만 실행합니다(pytest 번들은 exec-critic이 지원하지만 dev-gate의 `run_tests.py`는
  unittest만 돌립니다).
- 순환 비교는 base 체크아웃 + 캐시가 필요합니다. `fast` 모드에는 base 캐시가 없으면 순환
  판단을 보류합니다(정보만 남기고 CI가 판정).
- 번들 작성은 사람 비용입니다. 2주 도그푸딩 동안 번들 없는 PR은 WARN(CI 성공)입니다.
- `exec-critic verify`는 라운드를 소모하므로 `full` 모드에서만 부르고, 남은 라운드가
  `bundle.max_rounds_guard` 이하이면 부르지 않습니다(`NEEDS_HUMAN`).
- 훅 런타임의 미확인 항목(Claude Code가 Stop 페이로드에 무엇을 넣는지 등)은
  `docs/UPSTREAM.md`에 정리했습니다.

## 문서

- `docs/ARCHITECTURE.md` — 번역표·결합 행렬·에지케이스 정본(테스트 이름 포함)
- `docs/UPSTREAM.md` — 하위 도구에서 발견한 동작·재현 절차
- `reports/dogfood.md` — 2주 도그푸딩 집계 틀
