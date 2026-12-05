# agent-hooks 구현 계획

브리프는 **플랜 선행 후 순차 커밋**이다. 1단계에서 문서로 계약을 고정하고, 2~5단계를 각각 `코드 + 테스트 + 커밋`으로 닫는다. 6단계에서 실측 리포트를 남긴다.

## 0. 목표와 완료 정의

**목표** — Claude Code 훅 기반 가드레일 툴킷 `agent-hooks`를 `/workspace/repos/agent-hooks/`에 구현하고, 설치→점검→시뮬레이션 전 과정을 실제로 실행해 증거를 남긴다.

**완료 정의(이 레포의 `DONE:`/`EVIDENCE:` 기준)**

1. `python -m unittest discover -s tests` 전부 통과(테스트 수·시간 기록).
2. `install`이 기존 `settings.json`을 보존·백업하고, `uninstall`이 우리 항목만 제거.
3. `doctor`가 정상 설치에서 0, 깨진 설치(권한·경로·문법)에서 2.
4. `simulate`가 격리 임시 디렉터리에서 21개 시나리오를 실행해 전부 기대값과 일치, `reports/self-demo.md`·`.json` 생성.
5. Python 3.10+ 표준 라이브러리만 사용(설치된 패키지 0).
6. 커밋 6개 이상, 작성자 `stew0927-kr <stew0927@gmail.com>`.

## 1. 문서 & 계약 — Commit 1 (`docs`)

**산출물** `README.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `.gitignore`

확정하는 것:

| 항목 | 확정값 |
|---|---|
| 훅 이벤트 | `SessionStart`, `PreToolUse`(Edit/Write/MultiEdit/NotebookEdit, Bash/PowerShell), `PostToolUse`(Read/View, Edit/Write/MultiEdit), `Stop` — 6개 훅 이름 |
| 출력 | 허용 exit 0 / 경고 exit 10 + `systemMessage` / 차단 exit 2 + 이벤트별 JSON + stderr 이유 |
| `PreToolUse` deny | `hookSpecificOutput.permissionDecision="deny"` + `permissionDecisionReason` |
| `PostToolUse`·`Stop` block | `decision:"block"` + `reason` |
| 프로필 | `strict-dev`, `readonly-eval` — 스키마·기본값 고정 |
| settings 병합 | 백업 `.bak`, 우리 그룹만 제거·추가(멱등), 파싱 실패 시 무변경, 원자적 쓰기 |
| 상태 | 세션 JSON 1개, TTL 12h, 경로 정규화, 락 + 원자 쓰기, 손상 시 `.corrupt` 격리 |
| 실패 정책 | `fail_closed: true` 기본 — pre/stop 내부 오류는 차단 |

**검증** 문서만 있는 상태에서 `git log`가 이 순서를 보인다. 이후 코드가 계약을 바꾸면 해당 커밋 메시지에 이유를 남긴다.

## 2. 세션 상태 & 가드 엔진 — Commit 2 (`feat(state,guards)`)

`agent_hooks/{__init__,config,globs,state,guards}.py`

### config.py
- `DEFAULTS`, `PROFILES`(strict-dev, readonly-eval), `load_config(path)` — 깊은 병합, 알 수 없는 키 경고, 타입 검증(문자열/불리언/목록).
- `Config` dataclass: 원본 dict + 편의 접근자(`get("read_first.enabled")`), `resolve_path(root, value)`.

### globs.py
- `normalize_path(path, cwd=None, casefold=None)` — abspath/normpath/`\`→`/`/realpath, Windows casefold.
- `match_glob(pattern, path)` — `**`, `*`, `?`, `[abc]`, `{a,b}` 축소판, 디렉터리 패턴(`dir/**`).
- `any_match(patterns, path)`.

### state.py
- `SessionState(path)` — `load`, `save`, `record_read(path, size, mtime_ns)`, `was_read(path, require_fresh=False)`, `record_edit`, `bump(action)`, `prune(ttl)`, `reset`.
- `state_path(state_dir, session_id)`, `with_lock(path)`.
- 손상 파일 격리, 크기 상한(reads 2000 / edits 500).

### guards.py
- `Decision(action, reasons, rule, severity, details)` — `allow()`, `warn()`, `deny()`.
- `pre_edit(payload, config, state)`: 읽기 선행 → 경로 범위 → UTF-8/기존 바이트 → 내용(NUL/BOM/크기) → 시크릿.
- `pre_bash(payload, config)`: blocklist 규칙 16종 + allow 예외, allowlist 모드.
- `post_edit(payload, config)`: 실제 파일 UTF-8/NUL/`ast.parse`/`json.loads`.
- `stop_gate(payload, config, runner)`: DONE/EVIDENCE + checks + `stop_hook_active`.

**테스트** `tests/test_config.py`, `test_globs.py`, `test_state.py`, `test_guards.py`
- 정규화: `C:\proj\a.py` ↔ `c:/proj/A.py`, `..`, 심볼릭 링크.
- glob: `**/*.py`, `.env*`, `src/**`, 중괄호, 대소문자.
- TTL 경계(정확히 TTL, TTL+1), 읽기 기록 후 mtime 변경, 2,000개 상한.
- 락: 스레드 8 × 25회 기록 → 200건 유실 0.
- pre-edit 12케이스: 신규 허용/거부, 읽음/안 읽음, `require_fresh`, deny 경로, allow 목록, `.env`, 시크릿 4종, BOM, NUL, 서로게이트, cp949 기존 파일.
- pre-bash 24케이스: `rm -rf /`·`~`·`*`, `--force`/`-f`/`--force-with-lease`, `reset --hard`, `curl|sh`, `DROP`/`TRUNCATE`/`DELETE`(WHERE 유무), `UPDATE`(WHERE 유무), fork bomb, `sudo`, allowlist 모드(`ls` 허용, `echo x > f` 차단, `2>/dev/null` 허용).
- post-edit 6케이스: 정상 py/json, 문법 오류 위치, JSON 오류 위치, UTF-8 아님, NUL, 없는 파일.
- stop-gate 7케이스: DONE만, EVIDENCE만, 둘 다, 둘 다 없음, `stop_hook_active`, check 성공/실패, 패턴 커스텀.

## 3. 훅 러너 & 설치기 — Commit 3 (`feat(runner,installer)`)

### runner.py
- `HOOKS` 표: 이름 → (이벤트, matcher, 가드, timeout, 출력 빌더).
- `run_hook(name, payload, config, state_dir) -> HookResult(exit_code, stdout_obj, stderr)`.
- `main_run(name, stdin, config_path)` — 읽기·검증·감사 로그·출력.
- 감사 로그 JSONL: `ts`, `hook`, `event`, `tool`, `path`, `action`, `rule`, `session_id`, `cwd`, `ms`.
- fail-closed 매핑, 이유 4,000자 절단, `systemMessage` 상한.

### installer.py
- `install(target, profile, python=None, force=False, dry_run=False)` → `InstallReport`.
- `merge_settings(existing, project_dir, python, hooks)`, `strip_ours(settings)`.
- `write_entrypoint`, `write_config`, `read_settings`, `write_settings_atomic`, `backup_once`.
- `uninstall(target, restore_backup=False, purge=False)`.
- `doctor(target)` → `list[Check(name, status, detail)]`, 종료 코드 계산.

**테스트** `tests/test_runner.py`, `tests/test_installer.py`
- runner: 6개 훅 × (허용/차단) 표, JSON 키 정확성, exit code 0/2/10, 알 수 없는 훅, 빈 stdin, 깨진 JSON, 이벤트 불일치 경고, fail-closed, 감사 로그 1줄.
- installer: 새 파일 설치, 기존 사용자 훅·permissions 보존, `.bak` 1회성, 재설치 멱등(그룹 수 동일), `--force` 설정 갱신, 깨진 settings 무변경 종료 2, uninstall 부분 제거·원복, `--purge`, doctor 정상/훅 누락/권한 없음/인터프리터 없음.

## 4. 격리 시뮬레이터 — Commit 4 (`feat(simulator)`)

`agent_hooks/simulator.py`
- `Scenario(name, event, tool, setup, steps, expect_exit, expect_field, expect_value, expect_reason, profile)`.
- `run_scenario`: 시나리오별 임시 디렉터리(`tempfile.mkdtemp`) + 샘플 프로젝트 + `install` + 설정에서 **해당 이벤트·도구의 명령 문자열**을 찾아 `${CLAUDE_PROJECT_DIR}` 치환 후 셸로 실행.
- `simulate(...) -> SimulationReport(rows, passed, failed, warnings, project)`.
- `render_markdown`, `render_json`.
- 시나리오 21개: 정상 편집, 안 읽고 덮어쓰기, 신규 파일, `.env`, 시크릿, cp949 기존 파일, 위험 Bash 5종, 안전 Bash 3종, post-edit 3종, Stop 3종, readonly-eval 4종.

**테스트** `tests/test_simulator.py`
- 전 시나리오 PASS, 리포트에 표·판정·환경 정보, JSON 스키마, `--keep` 시 디렉터리 보존, 실패 시나리오를 주입하면 exit 2.

## 5. CLI & 런처 — Commit 5 (`feat(cli)`)

`agent_hooks/{cli,__main__}.py`, `bin/agent-hooks`, `bin/agent-hooks.cmd`
- 서브커맨드: `run`, `install`, `uninstall`, `doctor`, `simulate`, `events`, `version`.
- 종료 코드: 0 정상 / 10 경고 / 2 사용법·설정·가드 차단 / 3 내부 오류.
- `run`은 stdout에 JSON만(사람용 텍스트 금지), 나머지는 사람이 읽는 요약 + `--json`.

**테스트** `tests/test_cli.py`
- 각 서브커맨드 정상·오류 경로, `--help`, `events` 표, `run`의 stdout 순수성, 종료 코드.

## 6. 실측 리포트 — Commit 6 (`docs(reports)`)

- 임시 타깃 프로젝트에 `install → doctor → simulate`를 **실제 실행**.
- `reports/self-demo.md`: 환경(파이썬·OS·버전), 설치 산출물, doctor 체크 표, 시나리오 21행(입력 요약·기대·실제·판정), 감사 로그 발췌, 테스트 실행 증거, 한계.
- `reports/self-demo.json`: 기계용.
- 최종 테스트 수·소요 시간 기록.

## 커밋 순서

| # | 제목 | 내용 |
|---|---|---|
| 1 | `docs: agent-hooks 계약·아키텍처·구현 계획` | 문서 3 + `.gitignore` |
| 2 | `feat(state,guards): 세션 읽기 원장 + 편집·Bash·post-edit·Stop 가드` | config/globs/state/guards + 4 테스트 |
| 3 | `feat(runner,installer): 훅 러너·settings 병합·doctor` | runner/installer + 2 테스트 |
| 4 | `feat(simulator): 격리 시나리오 리플레이 + 리포트` | simulator + 테스트 |
| 5 | `feat(cli): 서브커맨드·종료코드·런처` | cli/bin + 테스트 |
| 6 | `docs(reports): install→doctor→simulate 실측 리포트` | self-demo md/json |

작성자는 모든 커밋에서 `git -c user.name=stew0927-kr -c user.email=stew0927@gmail.com`.

## 위험과 대응

| 위험 | 대응 |
|---|---|
| 훅 JSON 계약을 잘못 잡아 "막으려던 것이 통과" | 문서의 공식 레퍼런스 대조 + 이벤트별 계약 테스트 + `doctor` 실측 |
| Windows 경로·인용 실패 | 설치 시 `sys.executable` 절대 경로, `/` 정규화, `--python` 옵션, `doctor`가 존재·실행 확인 |
| 상태 파일 경합으로 읽기 기록 유실 → 오탐 차단 | 락 + 원자 쓰기 + 스레드 경합 테스트 |
| 시뮬레이터가 모듈을 직접 불러 실제 설치 경로를 검증하지 못함 | settings.json에서 명령을 찾아 셸로 실행 |
| 기존 settings.json 손상 | 파싱 실패 시 무변경·종료 2, 백업은 최초 1회 보존 |
