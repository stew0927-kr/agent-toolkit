# agent-hooks 🪝

**"규칙 문장은 context, 차단은 코드."** — Claude Code 훅으로 에이전트 가드레일을 생성·설치·검증하는 툴킷입니다.

`CLAUDE.md`에 "먼저 읽고 고쳐라", "위험한 명령은 쓰지 마라"라고 적어도 강제되지 않습니다. agent-hooks는 그 규칙을 `PreToolUse` / `PostToolUse` / `Stop` / `SessionStart` 훅으로 옮겨 **읽지 않은 파일 덮어쓰기, 범위 밖 경로, 시크릿·인코딩 사고, 파괴적 Bash, 증거 없는 완료**를 결정론적으로 막습니다. 설치할 때는 대상 프로젝트의 `.claude/settings.json`을 백업하고 기존 설정을 보존한 채 병합하며, 격리된 임시 디렉터리에서 훅 입출력을 리플레이해 **실제 exit code와 JSON 응답**을 리포트로 남깁니다.

런타임은 **파이썬 3.10+ 표준 라이브러리만** 사용합니다(외부 패키지 0개, 설치·네트워크 불필요). Windows(PowerShell·Git Bash)와 macOS/Linux를 모두 고려했고, 경로 구분자·케이스·BOM·cp949 같은 함정을 코드와 테스트에 넣었습니다.

---

## 30초 시작

```bash
cd repos/agent-hooks

# 1. 대상 프로젝트에 설치 (기본 프로필 strict-dev, 기존 settings.json은 .bak으로 백업)
python -m agent_hooks install ~/work/my-project --profile strict-dev

# 2. 설치 점검 (훅 경로·실행 권한·문법·JSON 계약 실측)
python -m agent_hooks doctor ~/work/my-project

# 3. 격리 시뮬레이터 — 21개 시나리오를 임시 디렉터리에서 리플레이
python -m agent_hooks simulate --out reports/self-demo.md --json-out reports/self-demo.json

# 4. 되돌리기 (우리 훅 항목만 제거, --restore-backup이면 원본 복원)
python -m agent_hooks uninstall ~/work/my-project
```

Windows에서는 `bin\agent-hooks.cmd`, POSIX에서는 `bin/agent-hooks`로도 실행합니다.

콘솔 출력 예:

```text
agent-hooks 1.0.0  profile=strict-dev  target=/home/me/work/my-project
  .claude/settings.json 병합: PreToolUse 2 · PostToolUse 2 · Stop 1 · SessionStart 1
  백업: .claude/settings.json.bak
  훅 진입점: .claude/hooks/agent_hooks_hook.py
  상태: .claude/agent-hooks/state  감사 로그: .claude/agent-hooks/audit.jsonl
```

## 무엇을 막나

| 가드 | 훅 이벤트 | 막는 것 | 차단 예 |
|---|---|---|---|
| `pre-edit` | `PreToolUse` (`Edit\|Write\|MultiEdit\|NotebookEdit`) | ① 읽지 않은 기존 파일 덮어쓰기 ② `allow_paths`/`deny_paths` 밖 ③ UTF-8 아님·NUL·BOM·시크릿 | `Write src/app.py` (Read 기록 없음) → **deny** |
| `pre-bash` | `PreToolUse` (`Bash\|PowerShell`) | `rm -rf /`, `git push --force`, `curl \| sh`, `DROP`·`WHERE` 없는 `DELETE`, 디스크 직접 쓰기 등 | `git push --force origin main` → **deny** |
| `post-edit` | `PostToolUse` (`Edit\|Write\|MultiEdit`) | Python `ast.parse` 실패, JSON `json.loads` 실패, UTF-8 디코드 실패, NUL | 문법 깨진 `.py` 저장 → **block(피드백)** |
| `stop-gate` | `Stop` | `DONE:`/`EVIDENCE:` 누락, 설정된 체크 커맨드 실패 | "다 했습니다"만 있고 증거 없음 → **block** |
| `read-track` | `PostToolUse` (`Read\|View`) | (기록) 세션별 읽은 파일·크기·mtime | — |
| `session-start` | `SessionStart` | (초기화) 세션 상태 생성·TTL 정리, 적용 프로필 안내 | — |

`read-track`이 기록한 경로만 `pre-edit`이 "읽었다"로 인정합니다. Bash `cat`·`@` 멘션·편집기 밖 변경은 기록되지 않으므로, 새 파일은 `allow_new_files`(기본 `true`)로 통과시키고 기존 파일은 한 번 `Read`하게 만듭니다.

## 훅 입출력 계약 (요약)

| 항목 | 계약 |
|---|---|
| 입력 | stdin으로 Claude Code 이벤트 JSON. `session_id`, `cwd`, `hook_event_name`, `tool_name`, `tool_input` (+ `Stop`은 `last_assistant_message`·`stop_hook_active`) |
| 허용 | exit **0**, stdout 비움(또는 `systemMessage`만) |
| 경고 | exit **10**, stdout `{"systemMessage": "..."}` — 호출은 진행, 사용자에게 한 줄 경고 |
| 차단 | exit **2**, stdout에 이벤트별 결정 JSON + stderr에 한 줄 이유 |
| `PreToolUse` 차단 | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"..."}}` |
| `PostToolUse` 피드백 | `{"decision":"block","reason":"..."}` (도구는 이미 실행됨, Claude가 이유를 읽고 고침) |
| `Stop` 차단 | `{"decision":"block","reason":"..."}` — Claude가 계속 작업 |
| 내부 오류 | `fail_closed: true`면 **차단**(PreToolUse deny / Stop block). 가드레일이 조용히 꺼지지 않게 한다 |

전체 스키마는 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), 단계별 구현 계획은 [docs/PLAN.md](docs/PLAN.md)에 있습니다.

## 프로필

| | `strict-dev` (기본) | `readonly-eval` |
|---|---|---|
| 편집 | 허용 (가드 통과 시) | **전면 차단** |
| 읽기 선행 | 켜짐 · 새 파일 허용 | 해당 없음(편집 차단) |
| 경로 범위 | `deny_paths` 기본: `.ssh`, `*.pem`, `*.key`, `.git/**` | 해당 없음(편집 전면 차단) |
| Bash | 위험 패턴 차단(blocklist) | **읽기 전용 allowlist** — `ls`·`cat`·`grep`·`git diff` 외 차단, 리다이렉트 차단 |
| 시크릿 | 고신뢰 패턴 deny, 일반 대입 warn | deny |
| 완료 게이트 | `DONE:`/`EVIDENCE:` 필수 | 꺼짐(평가 세션은 종료를 막지 않음) |
| 감사 로그 | 켜짐 | 켜짐 |

프로필 값은 `.claude/agent-hooks.json`에 병합돼 저장되고, 설치 후 직접 고칠 수 있습니다(다음 `install`은 `--force` 없이 덮어쓰지 않음).

## 명령

| 명령 | 하는 일 | 종료 코드 |
|---|---|---|
| `run <hook-name>` | stdin 이벤트 JSON → 가드 실행 → 규격 JSON·exit code (훅이 직접 호출) | 0 · 2 · 10 |
| `install <dir> --profile …` | `.claude/settings.json` 병합 + `.bak` 백업 + 훅 진입점·설정 생성 | 0 · 10 · 2 |
| `uninstall <dir>` | 우리 훅 항목만 제거 (`--restore-backup`, `--purge`) | 0 · 2 |
| `doctor <dir>` | 인터프리터·경로·권한·문법·JSON 계약 실측 | 0 · 10 · 2 |
| `simulate` | 격리 임시 디렉터리에서 시나리오 리플레이 + Markdown/JSON 리포트 (`--out`, `--json-out`) | 0 · 2 |
| `events` | 훅 이름·이벤트·matcher·계약 표 출력 | 0 |
| `version` | 버전 | 0 |

## 1차 감사 반영 (2026-12-06)

| 항목 | 지금 동작 |
|---|---|
| git 파괴 명령 | 정규식 대신 argv 파서. `git -C repo push --force`, `git -c k=v reset --hard`, `git push origin +main`, `git clean --force -d` 모두 차단 |
| 원격 실행 | `eval "$(curl …)"`, `bash -c "$(curl …)"`, `source <(curl …)` 차단 |
| SQL | 주석을 지우고 WHERE를 판정. `DELETE … -- where`, `WHERE 1=1`, `id = id`는 전체 삭제로 차단 |
| Bash 시크릿 | `echo 'AKIA…' > a.py` 같은 리다이렉트·`python -c` 쓰기도 시크릿 검사를 거칩니다(공급자 키는 deny, 일반 대입은 warn) |
| 훅 자기 보호 | `paths.deny` 기본값에 `.claude/settings.json`, `.claude/settings.local.json`, `.claude/agent-hooks.json`, `.claude/hooks/**`. Bash로 그 파일을 쓰거나 지우는 명령도 차단 |
| 따옴표 없는 대입 | `db_password: hunter2hunter2`, `POSTGRES_PASSWORD=…`도 일반 대입으로 탐지 |
| 상태 락 | 락 파일에 PID를 적고, **PID가 살아 있으면 빌려오지 않습니다**. stale 기본값 30초(훅 타임아웃 15초보다 큼) |
| 설정 출처 | SessionStart 컨텍스트에 설정 출처(환경변수/프로젝트/상위 디렉터리)를 항상 표시. 프로필보다 약해진 보안 키(`read_first`, `content.secrets`, `paths.deny`, `stop_gate` 등)는 경고로 나열 |
| stop-gate 체크 | 여러 체크가 300초 훅 예산을 함께 씁니다. 타임아웃 합계가 넘으면 설정 경고 |
| 감사 로그 | 5MB에서 `audit.jsonl.1`로 회전(무한 성장 방지) |
| 입력 모양 | `tool_input`이 객체가 아니면 traceback 대신 규격 deny JSON(exit 2) |

## 한계 (설계상 받아들인 것)

- 훅은 **도구 호출마다 프로세스를 띄웁니다**. `python` 기동에 40~120ms가 붙습니다. 로깅은 같은 프로세스 안에서 처리해 추가 지연을 만들지 않지만, 모든 `Bash` 호출에 붙는 비용은 피할 수 없습니다.
- `Read` 도구 호출만 읽기로 기록합니다. Bash `cat`, `@` 파일 멘션(PreToolUse가 아예 발생하지 않음), 다른 프로세스의 변경은 감지하지 못합니다. `require_fresh`를 켜면 mtime/size가 달라진 경우만 추가로 잡습니다.
- `post-edit`은 **이미 저장된 뒤** 검사합니다. 되돌리지는 않고 Claude에게 이유를 돌려줍니다. 롤백은 git(작업 전 커밋)이 1차입니다.
- UTF-8 검사는 "지금 쓰려는 내용"과 "기존 파일 바이트"를 봅니다. cp949로 저장된 파일을 `Edit`하면 차단되지만, 이미 cp949로 저장된 새 파일을 `Write`하는 것은 막지 못합니다(문자열은 이미 유니코드).
- Windows에서 PowerShell 툴은 `Bash|PowerShell` matcher로 함께 잡지만, 셸 인용 차이는 `doctor`가 잡아 줍니다.
- Bash 가드는 **문자열 블록리스트**입니다. `python -c "shutil.rmtree('/')"`처럼 셸이 아닌 언어로 하는 파괴는 잡지 못합니다(호출 자체를 막으면 정상 작업이 너무 많이 막힘). argv 파서는 `git`·`rm`·셸 `-c`를 펼쳐 보지만, 변수에 담아 나중에 실행하는 형태(`X='rm -rf /'; $X`)까지는 추적하지 않습니다.
- `sh -c` 안의 명령은 재귀 검사하지만, 스크립트 파일(`bash deploy.sh`)의 내용은 보지 않습니다.
- 훅 명령은 `${CLAUDE_PROJECT_DIR}` 셸 확장에 의존합니다. Claude Code가 Windows에서 이 변수를 어떤 셸로 확장하는지는 저장소에서 실측하지 못했고(`docs/WINDOWS.md` 범위 밖), `doctor`는 문자열 존재만 확인합니다.
- 설정 파일의 보안 키 약화는 **경고**이지 차단이 아닙니다. 저장소가 커밋한 설정을 무조건 거부하면 정상 프로젝트 설정도 막히기 때문입니다. 신뢰할 수 없는 저장소를 clone한 뒤 `install`하는 경우에는 `--force` 없이 기존 설정을 유지합니다.
- `paths.allow`·`paths.deny`·`read_first.exempt`의 글로브는 **설정을 읽는 시점에** 검증합니다. 쓸 수 없는 문자 클래스(`[z-a]`, `[!]`)가 있으면 설정 오류로 보고하고 기본 프로필(strict-dev)로 동작합니다 — 예전에는 그 패턴이 매칭 중 `re.error`를 내 모든 편집이 `internal-error`로 차단됐습니다. `[`는 클래스 안에서 리터럴이고(`[[]` → `[`), 정규식 집합 연산(`[a&&b]` 등)은 글로브 문법이 아니므로 설정 오류로 보고합니다. POSIX 클래스(`[[:alpha:]]`)는 지원하지 않습니다.

## 개발

```bash
python -m unittest discover -s tests -v      # 전체 테스트
python -m agent_hooks simulate --keep        # 임시 디렉터리 보존해 디버깅
```

커밋 작성자는 `stew0927-kr <stew0927@gmail.com>`로 통일합니다.

## 참고

- Claude Code hooks 레퍼런스 — https://code.claude.com/docs/en/hooks
- 이 툴킷이 결합한 리서치 4건: 훅 선택적 배치 · 읽기 선행/덮어쓰기 가드 · `DONE:`/되돌리기 · 평가 context 격리 (`repos/tech-archive/00-threads-automation-inbox/2026-12-04-*.md`)
