# agent-hooks 아키텍처

## 1. 한 장 요약

```text
Claude Code
   │  tool call 직전/직후, turn 종료 시
   ▼
[.claude/settings.json]  ── matcher group ──▶  command
   │                                            │
   │                     python .claude/hooks/agent_hooks_hook.py run <hook>
   │                                            │
   │                              ┌─────────────┴──────────────┐
   │                              │ agent_hooks.runner          │
   │                              │  config 로드 → 가드 선택     │
   │                              ├─────────────┬──────────────┤
   │                              │ state.py    │ guards.py     │
   │                              │ 세션 읽기    │ pre-edit      │
   │                              │ 원장(JSON)  │ pre-bash      │
   │                              └─────────────┴ post-edit     │
   │                                            │ stop-gate     │
   │  stdout(JSON) + exit 0/2/10 ◀──────────────┘              │
   ▼
decision (allow / warn / deny)  ──▶  .claude/agent-hooks/audit.jsonl
```

- **runner**가 유일한 훅 진입점이다. 이벤트마다 스크립트를 따로 두지 않고 `run <hook-name>` 하나로 받는다.
- **state**는 세션별 JSON 파일 하나. `read-track`이 쓰고 `pre-edit`이 읽는다.
- **guards**는 순수 함수에 가깝게 유지한다(파일시스템·프로세스 접근은 인자로 받은 경로/러너로 제한). 테스트가 쉽고, 시뮬레이터가 같은 함수를 재사용한다.
- **installer**는 `settings.json`을 병합만 하고 다른 키는 건드리지 않는다.
- **simulator**는 설치된 그 명령 문자열을 그대로 실행해 실측한다(모듈 직접 호출이 아니라).

## 2. 훅 이벤트 계약

### 2.1 공통 입력

Claude Code가 stdin으로 주는 JSON. 우리가 실제로 쓰는 필드만 적는다.

| 필드 | 타입 | 쓰는 곳 |
|---|---|---|
| `session_id` | string | 상태 키, 감사 로그 |
| `cwd` | string | 상대 경로 해석, 상태 디렉터리 기본값 |
| `hook_event_name` | string | 이벤트 검증 |
| `tool_name` | string | `pre-edit`/`pre-bash`/`read-track`/`post-edit` |
| `tool_input` | object | 도구별 인자 |
| `tool_response` | object/string | `post-edit`(선택), `read-track`(선택) |
| `last_assistant_message` | string | `stop-gate` |
| `stop_hook_active` | bool | `stop-gate` 무한 루프 방지 |
| `source` | string | `session-start` |

`tool_input.file_path`는 **항상 절대 경로**이고 Windows에서는 역슬래시로 온다. `state`와 `guards`는 비교 전에 `\`→`/`, `normpath`, Windows는 `casefold`까지 적용한다.

도구별 내용 필드:

| 도구 | 내용 | 비고 |
|---|---|---|
| `Write` | `content` | 전체 덮어쓰기 |
| `Edit` | `old_string`, `new_string`, `replace_all` | 부분 교체 |
| `MultiEdit` | `edits[]` | 구버전 호환 |
| `NotebookEdit` | `new_source` | 셀 편집 |
| `Bash` / `PowerShell` | `command` | 위험 패턴 검사 |

`pre-edit`의 "쓸 내용"은 `content` → `new_source` → `edits[*].new_string` 순으로 고른다.

### 2.2 출력

훅 프로세스는 **stdout에 JSON 한 개**(또는 아무것도) + **exit code**로 답한다.

| 결과 | exit | stdout | Claude Code 동작 |
|---|---|---|---|
| 허용 | 0 | (없음) | 정상 권한 흐름 |
| 경고 | 10 | `{"systemMessage":"..."}` | 호출 진행, 사용자에게 한 줄 |
| 차단(PreToolUse) | 2 | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"..."}}` | 도구 호출 차단, 이유가 Claude에게 전달 |
| 피드백(PostToolUse) | 2 | `{"decision":"block","reason":"..."}` | 도구는 이미 실행됨. 이유가 결과 옆에 붙음 |
| 차단(Stop) | 2 | `{"decision":"block","reason":"..."}` | 턴을 끝내지 않고 Claude가 계속 |
| 컨텍스트(SessionStart) | 0 | `{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"..."}}` | 대화 시작 전 컨텍스트 추가 |
| 기록(PostToolUse) | 0 | (없음) | 부수효과만 |

차단 시 **stderr에도 한 줄 이유**를 쓴다. JSON이 스키마 검증에서 깨져도 exit 2의 stderr가 차단 이유로 쓰이므로, "막으려던 것이 통과"하는 경로를 줄인다.

`systemMessage`는 10,000자 상한이 있으므로 이유 문자열을 4,000자에서 자른다.

### 2.3 종료 코드 3종만 쓰는 이유

Claude Code 문서상 0/2 외의 코드는 "non-blocking error"다. 우리는 **10을 경고의 정식 코드**로 쓰고, 그 경우에도 유효한 JSON을 출력한다(유효 JSON이면 필드는 적용되고 호출은 진행). 그 외 코드(1, 3, 127…)는 계약 위반이므로 만들지 않는다.

내부 예외는 사라지지 않고 다음으로 매핑된다.

| 훅 | 내부 오류 시 |
|---|---|
| `pre-edit`, `pre-bash` | exit 2 + deny (fail-closed) |
| `stop-gate` | exit 2 + block `reason="agent-hooks 내부 오류"` |
| `read-track`, `session-start` | exit 10 + `systemMessage` (읽기/세션 시작을 막지 않음) |

`fail_closed: false`로 두면 pre/stop도 경고로 낮춘다. 기본값은 **true** — "훅은 실패해도 조용하다"는 리서치의 경고에 대한 답이다.

## 3. 설정 파일

### 3.1 `.claude/agent-hooks.json`

설치기가 만들고 runner가 읽는다. 우선순위:

1. `AGENT_HOOKS_CONFIG` 환경변수 (절대 경로)
2. `CLAUDE_PROJECT_DIR/.claude/agent-hooks.json`
3. `cwd/.claude/agent-hooks.json`
4. 위쪽 디렉터리로 5단계 탐색

스키마(모든 키는 기본값과 병합):

```json
{
  "version": 1,
  "profile": "strict-dev",
  "toolkit_root": "/abs/path/repos/agent-hooks",
  "project_root": "/abs/path/target",
  "state_dir": ".claude/agent-hooks/state",
  "audit_log": ".claude/agent-hooks/audit.jsonl",
  "state_ttl_seconds": 43200,
  "fail_closed": true,
  "edits": "allow",
  "read_first": {
    "enabled": true,
    "allow_new_files": true,
    "require_fresh": false,
    "exempt": ["**/*.lock"]
  },
  "paths": {
    "allow": [],
    "deny": ["**/.ssh/**", "**/id_rsa*", "**/*.pem", "**/*.key", "**/.git/**"]
  },
  "content": {
    "utf8": true,
    "bom": "warn",
    "nul": "deny",
    "secrets": "deny",
    "secrets_generic": "warn",
    "max_bytes": 2097152
  },
  "bash": {
    "enabled": true,
    "mode": "blocklist",
    "allow": [],
    "extra_block": [],
    "shell_allowlist": ["ls", "cat", "head", "tail", "grep", "rg", "find", "wc", "sed", "awk", "git status", "git diff", "git log", "git show", "git rev-parse", "pwd", "echo", "stat", "file", "jq", "tree"]
  },
  "post_edit": {"python": true, "json": true, "encoding": true, "nul": true},
  "stop_gate": {
    "enabled": true,
    "require_done": true,
    "require_evidence": true,
    "done_pattern": "^\\s*DONE:\\s*\\S",
    "evidence_pattern": "^\\s*EVIDENCE:\\s*\\S",
    "checks": [],
    "check_timeout_seconds": 120
  }
}
```

- `edits: "deny"`이면 `pre-edit`이 모든 편집 도구를 차단한다(`readonly-eval`).
- `bash.mode: "allowlist"`이면 `bash.shell_allowlist`의 접두사로 시작하는 읽기 전용 명령만 허용하고, `>`, `>>`, `| tee`, `sed -i`, `find -delete/-exec` 같은 쓰기 표현이 있으면 차단한다.
- `stop_gate.checks`는 `[{"name": "tests", "command": "python -m unittest"}]`. `cwd`에서 실행하고, exit 0이 아니면 block. 출력 마지막 2,000자를 이유에 붙인다.
- 알 수 없는 키는 경고만 하고 무시한다(상위 버전 설정을 만나도 죽지 않게).

### 3.2 `.claude/settings.json` 병합 규칙

1. 파일이 없으면 `{"hooks": {…}}` 새로 만든다(디렉터리 `0700` 생성).
2. 있으면 **UTF-8로 읽어 `json.loads`**. 파싱 실패 시 **아무것도 쓰지 않고** 종료 2(원본 보존이 우선).
3. 백업: `.claude/settings.json.bak`
   - `.bak`이 없으면 현재 파일을 복사.
   - `.bak`이 있고 현재 파일에 **우리 항목이 없으면**(= 사용자가 원본을 되돌린 상태) 현재 파일로 갱신.
   - `.bak`이 있고 현재 파일에 우리 항목이 있으면 **건드리지 않음** — 최초 설치 전 원본을 지킨다.
4. 우리 항목 제거 후 추가(멱등): 각 matcher group의 handler `command`에 `agent_hooks_hook.py`가 들어 있으면 우리 것으로 본다. 사용자의 다른 그룹·handler는 순서까지 보존한다.
5. 이벤트 키 순서: 기존 dict 순서 유지, 없던 이벤트는 뒤에 추가. `hooks` 외 최상위 키(`permissions`, `env`, `model` …)는 건드리지 않는다.
6. 원자적 쓰기: 같은 디렉터리 `.settings.json.<pid>.tmp` → `os.replace`.
7. `uninstall`: 우리 그룹만 제거. 비게 된 이벤트 키와 빈 `hooks` 객체는 정리하되, 다른 키가 있으면 남긴다. `--restore-backup`이면 `.bak` 내용으로 복원(백업이 유효 JSON일 때만).

### 3.3 설치 산출물

| 경로 | 내용 |
|---|---|
| `.claude/settings.json` | 훅 등록(병합) |
| `.claude/settings.json.bak` | 병합 전 원본 |
| `.claude/hooks/agent_hooks_hook.py` | 생성된 진입점. `TOOLKIT_ROOT` 상수 + `AGENT_HOOKS_CONFIG` 기본값 |
| `.claude/agent-hooks.json` | 프로필·경로 설정 |
| `.claude/agent-hooks/state/` | 세션 상태(러닝타임 생성) |
| `.claude/agent-hooks/audit.jsonl` | 감사 로그(러닝타임 생성) |

`.gitignore`에 `.claude/agent-hooks/`와 `*.bak`을 추가하라고 설치 요약에서 안내한다(자동 수정은 하지 않음 — 사용자 파일을 임의로 바꾸지 않는다).

### 3.4 훅 명령 문자열

```text
"<python>" "${CLAUDE_PROJECT_DIR}/.claude/hooks/agent_hooks_hook.py" run pre-edit
```

- `<python>`은 **설치를 실행한 인터프리터의 절대 경로**(Windows는 `/`로 정규화). `python`/`python3` PATH 차이는 Windows에서 가장 흔한 실패 원인이다.
- `--python PATH`로 덮어쓸 수 있다.
- 셸 폼이므로 경로는 항상 큰따옴표. `${CLAUDE_PROJECT_DIR}`는 Claude Code가 치환한다(worktree에서도 프로젝트 루트 고정).
- `timeout`: `SessionStart`/`read-track` 10초, `pre-*` 15초, `post-edit` 30초, `stop-gate` 300초(체크 커맨드 합).

## 4. 세션 상태

### 4.1 파일

`<state_dir>/<session_key>.json`, `session_key = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)[:96]`(없으면 `default`).

```json
{
  "version": 1,
  "session_id": "abc-123",
  "created_at": 1764800000.0,
  "updated_at": 1764800100.0,
  "cwd": "/work/proj",
  "reads": {
    "/work/proj/src/app.py": {"at": 1764800050.0, "size": 812, "mtime_ns": 1764799999000000000}
  },
  "edits": [{"path": "/work/proj/src/app.py", "at": 1764800060.0, "tool": "Edit"}],
  "counters": {"allow": 3, "warn": 1, "deny": 1},
  "stop_blocks": 0
}
```

### 4.2 규칙

- **정규화**: `os.path.abspath`, `normpath`, `\`→`/`, Windows는 `casefold`. 심볼릭 링크는 `realpath`까지(가능하면) 적용해 같은 파일을 두 이름으로 읽고 쓰는 우회를 줄인다.
- **TTL**: 읽기 기록은 `state_ttl_seconds`(기본 12시간) 지나면 무시·정리. `session-start`가 전체 정리를 한 번 수행한다.
- **동시성**: 상태 파일마다 `<file>.lock`을 `O_CREAT|O_EXCL`로 잡고 5ms 간격 재시도(최대 2초). 10초 넘은 락은 stale로 보고 제거. 원자적 쓰기는 tmp + `os.replace`.
- **손상 복구**: JSON 파싱 실패 시 `.corrupt`로 옮기고 빈 상태로 시작(가드레일이 상태 파일 하나 때문에 영구 차단되지 않게). 이동 실패 시에도 진행.
- **크기 상한**: 세션당 2,000개 읽기 기록, `edits` 500개(오래된 것부터 버림).

## 5. 가드 규칙

### 5.1 `pre-edit`

순서(첫 차단에서 멈춤):

1. `edits == "deny"` → deny.
2. 경로 정규화 → `paths.deny` 매칭 → deny. `paths.allow`가 비어 있지 않고 매칭 없음 → deny. `read_first.exempt`는 1·2를 건너뛰지 않고 **읽기 선행 검사만** 면제한다.
3. `read_first.enabled`이고 대상이 **이미 존재**하면: 상태의 읽기 기록 확인 → 없으면 deny. `require_fresh`면 기록의 `size`/`mtime_ns`와 현재 값 비교 → 다르면 deny. `allow_new_files: false`면 존재하지 않는 파일도 deny.
4. 기존 파일 바이트 UTF-8 디코드 실패 → deny(어떤 인코딩인지 힌트: cp949 추정).
5. 쓸 내용: `\x00` → deny, 선두 BOM(`\ufeff`) → `content.bom` 정책(기본 warn), UTF-8 인코딩 불가(서로게이트) → deny, `max_bytes` 초과 → warn.
6. 시크릿: 고신뢰 패턴(AWS 키, GitHub 토큰, Slack 토큰, PEM 개인키) → `content.secrets`, 일반 대입(`api_key = "…"`) → `content.secrets_generic`.
7. 모두 통과 → allow(감사 로그에 경로 기록).

### 5.2 `pre-bash`

명령 문자열을 공백 정규화한 뒤 규칙 목록과 대조한다. 규칙은 `(id, regex, severity, reason)`이고 프로필로 severity를 올리거나 `extra_block`을 추가할 수 있다.

| id | 예 | 기본 |
|---|---|---|
| `rm-root` | `rm -rf /`, `rm -rf ~`, `rm -rf $HOME` | block |
| `rm-glob` | `rm -rf *` | warn |
| `git-force-push` | `git push --force`, `git push -f` (`--force-with-lease`는 허용) | block |
| `git-reset-hard` | `git reset --hard` | block |
| `git-clean` | `git clean -fdx` | block |
| `pipe-to-shell` | `curl … \| sh`, `wget … \| bash` | block |
| `dd-device` | `dd of=/dev/sda` | block |
| `mkfs` | `mkfs.ext4` | block |
| `drop` | `DROP TABLE`, `DROP DATABASE` | block |
| `truncate` | `TRUNCATE TABLE` | block |
| `delete-no-where` | `DELETE FROM t;` (`WHERE` 없음) | block |
| `update-no-where` | `UPDATE t SET …;` | warn |
| `fork-bomb` | `:(){ :\|:& };:` | block |
| `chmod-777` | `chmod -R 777` | warn |
| `sudo` | `sudo …` | warn |
| `shutdown` | `shutdown`, `reboot`, `Stop-Computer` | warn |

`bash.allow`의 정규식에 맞으면 그 명령은 규칙 평가를 건너뛴다(예: `^git push --force-with-lease`).

`allowlist` 모드(`readonly-eval`): 명령을 `;`, `&&`, `||`, `|`, 개행으로 나눠 **모든 조각의 첫 토큰**이 허용 목록 접두사에 맞아야 한다. `>`, `>>`, `tee`, `sed -i`, `find -delete`, `find -exec`, `xargs`는 즉시 deny. `2>/dev/null`은 허용.

### 5.3 `post-edit`

훅이 도착했을 때 **디스크의 실제 파일**을 읽는다(`tool_input.file_path`). 파일이 없으면 warn(삭제/이동 직후일 수 있음).

- UTF-8 디코드 실패 → block (줄 번호 대신 바이트 오프셋).
- NUL 포함 → block.
- `.py` → `ast.parse`. `SyntaxError`의 `lineno`, `offset`, `msg`를 이유에.
- `.json` → `json.loads`. `JSONDecodeError`의 `lineno`, `colno`, `msg`.
- 2MB 초과 → warn(검사 생략).

### 5.4 `stop-gate`

1. `stop_hook_active == true` → allow(이미 훅 때문에 계속 중; 무한 루프 방지).
2. `last_assistant_message`가 비었으면 transcript를 읽지 않고 allow(문서가 보장하지 않는 경로에 의존하지 않음) — 단 `require_*`가 켜져 있으면 "증거 없음"으로 block하지 않고 warn. 이유: 메시지 필드 부재는 모델의 잘못이 아니다.
3. `require_done` → `done_pattern` 매칭 없으면 block. `require_evidence` → `evidence_pattern` 매칭 없으면 block.
4. `checks`가 있으면 순서대로 실행. 하나라도 실패 → block(마지막 2,000자 출력 포함). 타임아웃 → block.
5. 모두 통과 → allow. `stop_blocks` 카운터 증가.

`DONE:`/`EVIDENCE:`는 "실행한 명령과 출력"을 요구하는 계약의 최소 형태다. 형식은 `stop_gate.done_pattern`으로 바꿀 수 있다.

## 6. 실패·오류 정책

| 상황 | 처리 |
|---|---|
| stdin이 비었거나 JSON 아님 | pre/stop: deny/block. 이유에 원문 100자 |
| `hook_event_name`과 `run` 인자 불일치 | warn + 계속(설정 실수 탐지용) |
| 알 수 없는 `run` 인자 | exit 2, stderr 안내 |
| 설정 파일 없음 | 기본 프로필로 동작 + `systemMessage` 경고(설치 전 수동 실행 대비) |
| 상태 디렉터리 생성 불가 | pre-edit은 읽기 기록을 못 믿으므로 **deny**(fail-closed), read-track은 warn |
| 감사 로그 쓰기 실패 | 무시(가드 결정을 뒤집지 않음) |
| `checks` 실행 파일 없음 | block(체크를 통과했다고 말할 수 없음) |

## 7. 모듈 지도

| 모듈 | 책임 | 의존 |
|---|---|---|
| `agent_hooks/config.py` | 기본값·프로필 정의, 로드·병합·검증 | stdlib |
| `agent_hooks/globs.py` | `**` 지원 glob → 정규식, 경로 정규화 | stdlib |
| `agent_hooks/state.py` | 세션 상태 원장(읽기 기록·TTL·락·원자 쓰기) | config 없음 |
| `agent_hooks/guards.py` | `pre_edit`, `pre_bash`, `post_edit`, `stop_gate` — `Decision` 반환 | state, globs, config |
| `agent_hooks/runner.py` | stdin→가드→이벤트별 JSON·exit code, 감사 로그 | config, guards, state |
| `agent_hooks/installer.py` | settings 병합·백업·진입점 생성·uninstall·doctor | config |
| `agent_hooks/simulator.py` | 격리 시나리오 리플레이·리포트 | installer, runner(간접) |
| `agent_hooks/cli.py` | 서브커맨드·종료 코드·출력 | 전부 |

`guards`는 `Decision(action, reasons, rule, severity, details)`만 돌려주고 출력 형식은 모른다. 출력 형식은 `runner.OUTPUT_BUILDERS[event]`가 담당한다. 이 분리가 "같은 가드를 CLI·시뮬레이터·테스트가 다르게 쓰는" 지점이다.

## 8. 테스트 전략

- **단위**: glob 의미론, 경로 정규화(Windows 역슬래시·대소문자), TTL, 락 경합(스레드 8개), Bash 규칙 양성/음성(`--force-with-lease`, `WHERE` 있는 `DELETE`), 시크릿 패턴, BOM/NUL/서로게이트, `ast`/`json` 오류 위치.
- **계약**: `runner.run_hook`이 이벤트별로 정확한 JSON 키와 exit code를 내는지 — 표 기반(table-driven).
- **통합**: 임시 타깃에 `install` → `doctor` → 시나리오 실행 → `uninstall` → 원본 복원. 기존 `settings.json`에 사용자 훅·권한이 있을 때 보존되는지.
- **실측**: `simulator`가 설치된 명령 문자열을 그대로 실행해 21개 시나리오의 기대 exit/decision과 비교, `reports/self-demo.md` 생성.
- **플랫폼**: POSIX에서 전부 실행. Windows 전용 경로(`C:\…`)는 문자열 수준에서 별도 테스트(실기 없이도 정규화 로직 검증).

## 9. 하지 않는 것

- 모든 이벤트에 훅 걸기(34개 중 6개만).
- 훅 안에서 LLM 호출(지연·비용 2배).
- 자동 `git commit`·롤백(에이전트 작업 전 커밋은 사용자·상위 오케스트레이터 몫).
- `settings.json`의 다른 키·주석·포맷 보존을 넘어선 재포맷(들여쓰기 2칸으로 다시 쓰되, 값은 그대로).
- 새 GitHub 레포 생성(별도 권한 필요).
