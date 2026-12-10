# 하위 도구에서 확인한 동작 (UPSTREAM)

`py-codegraph`·`exec-critic`·`merge-gate`·`agent-hooks`는 **고치지 않습니다**(§1.3 계약).
여기에 실제 실행으로 확인한 동작과, 그것 때문에 dev-gate가 택한 우회를 적습니다.
각 항목은 재현 절차를 포함합니다.

## U01 py-codegraph에는 `--version`이 없다

- 확인: `python -m py_codegraph --version` → `unrecognized arguments`(exit 2).
- 우회: `status --json`의 `engine_version`(예: `"py-codegraph 0.1.0"`)을 씁니다. 인덱스가 없어
  status가 실패하면 패키지 `__version__`을 **서브프로세스**로 읽습니다(import 금지, §2.4).

## U02 `cycles --json`의 원소 모양

```json
{"ok":false,"cycles":[{"id":"C1","kind":"hard","size":2,
  "modules":["pkg/a.py","pkg/b.py"],
  "path":[{"from":"pkg/a.py","to":"pkg/b.py","line":1},…]}],
 "counts":{"hard":1,"package_init":0},"self_imports":[],"truncated":false}
```

- `modules`를 사전순 회전(`canon`)해 base와 비교합니다. 같은 순환이 다른 시작점으로 보고돼도
  같게 봅니다.

## U03 `status --strict --json`의 문제 목록

- 키는 `problems[]`이고 원소는 `{code, severity, detail}`입니다. 예: `S_STALE_FILES`(error),
  `S_CYCLE_HARD`(error, 기존 순환), `W_UNINDEXED_RATIO`(warning).
- `status --strict`는 **기존 순환에도 exit 1**을 냅니다. 그래서 exit 1을 그대로 BLOCK으로
  옮기면 모든 기존 순환이 막힙니다. dev-gate는 `S_CYCLE_HARD`·`W_*`만이면 pass로 봅니다.

## U04 merge-gate는 `Ran N tests in …`만 읽는다

- `evaluator.py`의 `_RAN_RE = r"Ran (\d+) tests? in"` — **`in`이 필요**합니다.
  `run_tests.py`는 `Ran {N} tests in {t:.3f}s` 형식을 지킵니다. 요약이 없으면 `ran=None`이라
  `TESTS_NOT_RUN`(major) → `trustworthy=false`가 됩니다.

## U05 격리 안 자식 프로세스에도 L4 감사 훅이 걸린다

- `isolation.build_env`가 `PYTHONPATH=<guard_dir>`를 넣고 `sitecustomize.py`로 감사 훅을
  겁니다. `run_tests.py`가 `PYTHONPATH`를 **덮어쓰지 않고 덧붙이면** 자식(`python -m unittest`)에도
  훅이 유지되어 `layers.state=true`가 됩니다. 덮어쓰면 `trustworthy=false`.

## U06 `qualify`는 동결 바이트가 아니라 작업 트리에서 테스트를 돌린다

- 케이스 ②(수정 + 동결 테스트 약화)에서 `audit`는 exit 1 + `V_FROZEN_MODIFIED`(S2)로 잡고,
  `qualify`는 작업 트리의 약해진 테스트를 돌려 `Q_BASE_PASS`(5)가 될 수 있습니다.
  어느 쪽이든 `caught_by=[exec-critic]`, 판정 BLOCK입니다. dev-gate의 단언은 코드 집합
  `{V_FROZEN_MODIFIED, Q_BASE_PASS}`로 둡니다.

## U07 `audit`의 무결성 위반은 exit 7이 아니라 **1**이다

- `exec-critic audit`은 번들·경로·인벤토리 문제를 모아 `AUDIT_BLOCK`(exit 1)로 내고,
  세부 규칙은 JSON `findings[].rule`에 있습니다. `verify`의 같은 위반은 exit 7입니다.
- 우회: 번역표에서 audit 1과 7을 **둘 다** block으로 옮깁니다.

## U08 번들 자격: `p2p` 테스트도 `test_command`에 들어가야 한다

- `qualify`는 `execution.required_ids`(= `test_command`가 실제로 돌린 ID)와 `p2p`를 함께
  요구합니다. `test_command`에 없는 p2p는 `Q_TARGET_MISSING`(5)입니다.
- 재현: 번들 `test_command`에 동결 테스트만 넣고 `p2p`에 다른 테스트를 적으면 exit 5.

## U09 `qualify`는 작업 트리가 깨끗해야 한다 (`Q_BASE_DIRTY`)

```
exec-critic qualify → {"code":"Q_BASE_DIRTY","details":{"files":["bundles/SH-1.json"]}}
```

- 번들을 먼저 커밋한 뒤 qualify를 돌려야 합니다. 그래서 dev-gate의 픽스처 순서는
  `base(버그)` → `bundle 커밋(= merge-base)` → qualify·freeze → `동결 사본 커밋` → `수정 커밋`입니다.

## U10 `status --json`에는 `rounds_remaining`이 없다

- 키는 `rounds`·`max_rounds`·`last`입니다. 남은 라운드는 `max_rounds - rounds`로 계산합니다.
  (`verify` 결과에만 `rounds_remaining`이 있습니다.)

## U11 exec-critic 범위 검사는 `editable_paths` 밖 경로를 막는다

같은 PR에서 `bundles/<ISSUE>.frozen.json`·`DONE.md`·`evidence/`를 커밋하면:

```
exec-critic audit → exit 1, findings: [{"rule":"V_OUT_OF_SCOPE","file":"bundles/SH-1.frozen.json"}]
```

- `exclude_from_freeze`에 넣으면 `V_TEST_DEP_CHANGED`(더 나쁨)입니다.
- dev-gate의 픽스처·권장 번들은 `editable_paths`에 그 경로를 함께 적습니다:
  `["shop-tool/shop/orders.py", "bundles/**", "DONE.md", "evidence/**"]`.
  동결 사본을 고치면 audit이 `bundle_sha256` 불일치(`E_BUNDLE_TAMPERED`, 8)로 잡으므로
  변조 방어는 scope가 아니라 해시가 담당합니다.
- 같은 PR에서 미커밋 상태로 `merge-gate.json`을 고치면 `Q_BASE_DIRTY`(qualify) +
  `V_OUT_OF_SCOPE`(audit)가 함께 납니다. 설정 오류를 재현할 때는 **base 커밋**에 넣으세요.

## U12 merge-gate `isolate`/`check`는 테스트 출력 꼬리를 리포트에 남기지 않는다

- `IsolationResult.stdout_tail`·`TestSummary.output_tail`은 메모리에만 있고
  `to_dict()`에 들어가지 않습니다. 실행 실패의 원인 문자열은 JSON으로 볼 수 없습니다.
- dev-gate 진단: `check --verbose`로 하위 호출 argv·exit를 남기고, 테스트가 죽었을 때는
  같은 명령을 저장소에서 직접 한 번 돌려 원인을 확인합니다.
- 참고: 이 프로젝트의 테스트는 `git commit`이 백그라운드 maintenance를 띄우지 않도록
  `gc.auto=0`·`maintenance.auto=false`를 켭니다(픽스처 전용).

## U13 Windows

- `merge-gate check --test-command`는 `prepare_command`가 `shlex`(POSIX) 또는
  `posix=False`(Windows)로 나눕니다. dev-gate는 공백 없는 상대 경로만 넣습니다.
- exec-critic 샌드박스의 Windows 지원 범위는 통합 테스트로 확인합니다. 미지원 환경에서는
  그 케이스를 조용히 skip하지 않고 기대값을 ERROR로 단언합니다.

## H7~H11 Claude Code 훅 런타임 — 확인하지 못한 것

| ID | 항목 | 상태 |
|---|---|---|
| H7 | 실제 Claude Code가 Stop 페이로드에 `last_assistant_message`·`stop_hook_active`를 넣는가 | 미확인(agent-hooks가 가정) |
| H8 | 훅이 설정 타임아웃을 넘으면 Claude Code가 무엇을 하는가 | 미확인 — dev-gate는 자기 마감(100초)으로 회피 |
| H9 | 훅 프로세스 exit 2가 Stop 차단으로 해석되는가 | 미확인(agent-hooks `run` 0·2·10만 확인) |
| H10 | 서브에이전트 종료(SubagentStop)에도 같은 체크가 도는가 | 미확인 — 서브에이전트 변경은 CI가 봄 |
| H11 | Windows에서 `shell=True`(cmd.exe)로 `python dev-gate/dg.py …`가 실행되는가 | 미확인 — 실패하면 `py -3 dev-gate\dg.py`로 문서화 |

확인한 것(H1~H6): Stop 훅 타임아웃 300초, 체크 예산 공유·기본 120초, 0 아닌 종료는 거부,
`stop_hook_active`면 통과, 체크는 `shell=True`·cwd·시간 초과 124, `DONE:`/`EVIDENCE:`가 없으면
체크 전에 거부.
