# CI 연결 — 루트 워크플로/README 패치 블록

`@stew0927-bot`에는 workflows 권한이 없어 이 저장소는 워크플로 파일을 만들지 않는다.
아래 블록을 사용자가 직접 루트에 적용한다. (출처: `docs/PLAN.md` 부록 A)

## A.1 `agent-toolkit/.github/workflows/ci.yml` — 4곳

### (1) 도구 목록 (`TOOLS = [` 블록, `"budgetctl",` 다음 줄)

```diff
           TOOLS = [
               "cron-guard",
               "agent-hooks",
               "merge-gate",
               "output-guard",
               "py-codegraph",
               "exec-critic",
               "circuit-guard",
               "run-journal",
               "stream-guard",
               "budgetctl",
+              "prefix-guard",
           ]
```

### (2) 머리 주석의 개수 (파일 상단)

```diff
-#   workflow_dispatch 이면 10개 도구를 전부 돌린다.
+#   workflow_dispatch 이면 11개 도구를 전부 돌린다.
```

### (3) 안내 문구 (개수가 들어간 곳만)

```diff
-              emit(TOOLS, "workflow_dispatch → 전체 10개 도구")
+              emit(TOOLS, "workflow_dispatch → 전체 11개 도구")
```

> `rg "10개" .github/workflows/ci.yml README.md`로 개수가 들어간 문구를 모두 확인한다.

### (4) selftest/doctor 분기 (`case "${{ matrix.tool }}" in`, `budgetctl)` 다음·`*)` 앞)

```diff
             budgetctl)
               # 원장도 러너 임시 디렉터리의 새 DB로 점검한다(홈 오염 방지).
               python -m budgetctl --db "$db" init
               python -m budgetctl --db "$db" doctor
               python -m budgetctl selftest
               ;;
+            prefix-guard)
+              # 렌더 골든(D14)·마스킹(D10)·감사 왕복(D13)을 포함한 자기검사.
+              # 감사 로그는 러너 임시 디렉터리에만 쓴다(홈 오염 방지).
+              python -m prefix_guard selftest
+              python -m prefix_guard doctor --json \
+                --tmp-dir "$RUNNER_TEMP/prefix-guard" > "$RUNNER_TEMP/prefix-guard-doctor.json"
+              ;;
             *)
               echo "unknown tool: ${{ matrix.tool }}" >&2
               exit 1
```

## A.2 루트 `README.md` — 표 1행 + 개수 2곳

```diff
 | [`budgetctl/`](budgetctl/README.md) | SQLite WAL + 정수 나노달러(`BEGIN IMMEDIATE`) 기반 AI 호출 예산 원장·게이트·쿨다운·킬 스위치 | `python -m unittest discover -s tests` (N) |
+| [`prefix-guard/`](prefix-guard/README.md) | 요청 스냅샷 JSONL에서 프롬프트 캐시 접두사 지문·첫 분기·파괴 원인·재처리 손실을 내는 오프라인 린터 (OpenAI·Anthropic usage 정규화) | `python -m unittest discover -s tests` (279) |
```

```diff
-루트 워크플로 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 하나가 10개 도구를 모두 검사합니다.
+루트 워크플로 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 하나가 11개 도구를 모두 검사합니다.
...
-  또는 `workflow_dispatch`로 직접 돌리면 **10개 도구 전부**를 돌립니다.
+  또는 `workflow_dispatch`로 직접 돌리면 **11개 도구 전부**를 돌립니다.
```

## A.3 CI 명령과 로컬 명령의 동일성

| 단계 | CI | 로컬 |
|---|---|---|
| 단위 테스트 | `python -m unittest discover -s tests` | 동일 |
| 자체검사 | `python -m prefix_guard selftest` | 동일 |
| 환경검사 | `python -m prefix_guard doctor --json` | 동일 |
| 파이썬 | 3.12 | 개발자 환경(3.10+에서도 통과해야 한다) |

> 3.10에서만 깨지는 것(`fromisoformat("…Z")`)은 3.10 호환 코드로 막았으므로 3.12 CI 통과가 3.10 안전을 증명하지는 않는다.
> `doctor` D01이 3.10 미만을 FAIL로 잡고, `tests/test_parse.py::test_ts_z`가 문자열 치환 경로를 직접 검사한다.
