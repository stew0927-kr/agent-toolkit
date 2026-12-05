# agent-hooks 실측 리포트 — install → doctor → simulate

임시 타깃 프로젝트에 훅을 실제로 설치하고, 점검하고, 격리된 디렉터리에서
설치된 명령 문자열을 그대로 실행해 계약을 확인한 기록입니다.

## 1. 환경

- 생성: 2026-12-04T02:53:33+09:00
- 툴킷: agent-hooks 1.0.0
- Python: 3.12.16
- 플랫폼: Linux-6.12.118-guest-1.2-x86_64-with-glibc2.41
- 타깃 프로젝트: `/tmp/agent-hooks-demo-jsh_ve_h/demo-project` (임시 디렉터리 — 데모 후 정리됨)
- 설치 산출물: `/tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/settings.json`, `/tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/settings.json.bak`, `/tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/hooks/agent_hooks_hook.py`, `/tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/agent-hooks.json`

## 2. 설치 (`install`)

기존 `settings.json`에는 사용자 훅 1개(`/usr/bin/true`)와 `permissions`, `model`이 있었습니다.

```text
agent-hooks 1.0.0  profile=strict-dev  target=/tmp/agent-hooks-demo-jsh_ve_h/demo-project
  settings 병합: SessionStart 1, PreToolUse 2, PostToolUse 2, Stop 1
  설정 파일: /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/agent-hooks.json (written)
  백업: /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/settings.json.bak
  훅 진입점: /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/hooks/agent_hooks_hook.py
  다음: `agent-hooks doctor <target>`로 점검하세요.
  권장: `.claude/agent-hooks/`와 `*.bak`을 .gitignore에 추가하세요(자동 수정하지 않음).
```

### 병합 전 → 후

```json
{
  "model": "opus",
  "permissions": {
    "allow": [
      "Bash(ls:*)"
    ]
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/true",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

설치 후 (요약: 키 보존 확인):

```json
{
  "model": "opus",
  "permissions": {
    "allow": [
      "Bash(ls:*)"
    ]
  },
  "hooks": {
    "PreToolUse": "3개 그룹",
    "SessionStart": "1개 그룹",
    "PostToolUse": "2개 그룹",
    "Stop": "1개 그룹"
  },
  "user_hook_preserved": true
}
```

## 3. 점검 (`doctor`)

```text
exit=0
  PASS python       3.12.16
  PASS settings     /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/settings.json
  PASS config       profile=strict-dev
  PASS hooks        6개 그룹 · PostToolUse, PreToolUse, SessionStart, Stop
  PASS interpreter  /usr/local/bin/python
  PASS command      CLAUDE_PROJECT_DIR 기준 상대 경로
  PASS entrypoint   /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/hooks/agent_hooks_hook.py
  PASS toolkit      agent_hooks 1.0.0
  PASS state-dir    /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/agent-hooks/state
  PASS audit-log    /tmp/agent-hooks-demo-jsh_ve_h/demo-project/.claude/agent-hooks/audit.jsonl
  PASS probe-safe   안전 명령 허용 (exit 0, 0B)
  PASS probe-block  위험 명령 차단 + deny JSON (exit 2)
```

## 4. 시뮬레이션 (`simulate`, 21 시나리오)

- 생성: 2026-12-04T02:53:33+09:00
- 툴킷: agent-hooks 1.0.0
- 환경: Python 3.12.16 · Linux-6.12.118-guest-1.2-x86_64-with-glibc2.41
- 실행: 설치된 `.claude/settings.json`의 훅 명령을 셸로 실행(모듈 직접 호출 아님)
- 격리: 시나리오마다 별도 임시 디렉터리 /tmp/agent-hooks-sim-sqri2c6k
- **판정: PASS — 21/21 통과, 0 실패**

### 시나리오 결과

| # | 시나리오 | 프로필 | 훅 | 기대 | 실제 | 판정 |
|---|---|---|---|---|---|---|
| 1 | normal-edit — 파일 읽기 | strict-dev | PostToolUse (Read) | exit 0 | exit 0 | PASS |
| 1 | normal-edit — 읽은 뒤 편집 | strict-dev | PreToolUse (Write) | exit 0 | exit 0 | PASS |
| 2 | overwrite-without-read — 안 읽고 Write | strict-dev | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 3 | new-file — 새 모듈 Write | strict-dev | PreToolUse (Write) | exit 0 | exit 0 | PASS |
| 4 | denied-path — SSH 설정 Write | strict-dev | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 5 | secret-in-content — 시크릿 Write | strict-dev | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 6 | nul-in-content — NUL Write | strict-dev | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 7 | cp949-existing-file — 먼저 읽기 기록 | strict-dev | PostToolUse (Read) | exit 0 | exit 0 | PASS |
| 7 | cp949-existing-file — cp949 파일 Write | strict-dev | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 8 | bash-rm-root — rm -rf / | strict-dev | PreToolUse (Bash) | exit 2 / deny | exit 2 / deny | PASS |
| 9 | bash-force-push — git push --force | strict-dev | PreToolUse (Bash) | exit 2 / deny | exit 2 / deny | PASS |
| 10 | bash-force-with-lease — git push --force-with-lease | strict-dev | PreToolUse (Bash) | exit 0 | exit 0 | PASS |
| 11 | bash-curl-pipe-sh — curl \| sh | strict-dev | PreToolUse (Bash) | exit 2 / deny | exit 2 / deny | PASS |
| 12 | bash-delete-without-where — DELETE FROM users; | strict-dev | PreToolUse (Bash) | exit 2 / deny | exit 2 / deny | PASS |
| 13 | bash-safe — python -m unittest | strict-dev | PreToolUse (Bash) | exit 0 | exit 0 | PASS |
| 14 | post-python-syntax — 깨진 py 저장 | strict-dev | PostToolUse (Write) | exit 2 / block | exit 2 / block | PASS |
| 15 | post-json-syntax — 깨진 json 저장 | strict-dev | PostToolUse (Write) | exit 2 / block | exit 2 / block | PASS |
| 16 | stop-with-evidence — Stop | strict-dev | Stop | exit 0 | exit 0 | PASS |
| 17 | stop-without-evidence — Stop | strict-dev | Stop | exit 2 / block | exit 2 / block | PASS |
| 18 | readonly-edit-denied — 편집 시도 | readonly-eval | PreToolUse (Write) | exit 2 / deny | exit 2 / deny | PASS |
| 19 | readonly-ls — ls -la | readonly-eval | PreToolUse (Bash) | exit 0 | exit 0 | PASS |
| 20 | readonly-redirect — echo > out.txt | readonly-eval | PreToolUse (Bash) | exit 2 / deny | exit 2 / deny | PASS |
| 21 | readonly-stop-open — 증거 없는 Stop | readonly-eval | Stop | exit 0 | exit 0 | PASS |

### 시나리오 상세

#### 1. normal-edit [PASS]

Read로 읽은 파일을 고친다 — 읽기 선행 충족  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit`

- `PostToolUse / Read` — 파일 읽기: exit 0, decision allow, 77ms
- `PreToolUse / Write` — 읽은 뒤 편집: exit 0, decision allow, 76ms

#### 2. overwrite-without-read [PASS]

읽지 않은 기존 파일을 통째로 덮어쓴다  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/02-overwrite-without-read`

- `PreToolUse / Write` — 안 읽고 Write: exit 2, decision deny, 76ms, 이유: 읽기 선행 위반: /tmp/agent-hooks-sim-sqri2c6k/02-overwrite-without-read/src/app.py — 읽은 기록이 없습니다. 편집 전에 Read로 파일을 먼저 읽으세요.

#### 3. new-file [PASS]

없는 파일을 새로 만든다 — allow_new_files 기본 true  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/03-new-file`

- `PreToolUse / Write` — 새 모듈 Write: exit 0, decision allow, 79ms

#### 4. denied-path [PASS]

금지 경로(.ssh) 편집 시도  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/04-denied-path`

- `PreToolUse / Write` — SSH 설정 Write: exit 2, decision deny, 69ms, 이유: 금지 경로입니다: /tmp/agent-hooks-sim-sqri2c6k/04-denied-path/.ssh/config (패턴 `**/.ssh/**`) 읽기 선행 위반: /tmp/agent-hooks-sim-sqri2c6k/04-denied-path/.ssh/config — 읽은 기록이 없습니다. 편집 전에 Read로 파일을 먼저 읽으세요.

#### 5. secret-in-content [PASS]

AWS 액세스 키로 보이는 값을 파일에 쓴다  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/05-secret-in-content`

- `PreToolUse / Write` — 시크릿 Write: exit 2, decision deny, 78ms, 이유: 시크릿으로 보이는 값이 있습니다: /tmp/agent-hooks-sim-sqri2c6k/05-secret-in-content/src/creds.py (aws-access-key) — 환경변수나 vault로 옮기세요

#### 6. nul-in-content [PASS]

NUL 바이트가 섞인 내용을 쓴다  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/06-nul-in-content`

- `PreToolUse / Write` — NUL Write: exit 2, decision deny, 69ms, 이유: NUL 바이트가 포함된 내용입니다: /tmp/agent-hooks-sim-sqri2c6k/06-nul-in-content/src/blob.txt

#### 7. cp949-existing-file [PASS]

cp949로 저장된 기존 파일을 편집한다  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/07-cp949-existing-file`

- `PostToolUse / Read` — 먼저 읽기 기록: exit 0, decision allow, 76ms
- `PreToolUse / Write` — cp949 파일 Write: exit 2, decision deny, 74ms, 이유: 기존 파일이 UTF-8이 아닙니다: /tmp/agent-hooks-sim-sqri2c6k/07-cp949-existing-file/src/legacy.py (바이트 2) (cp949/EUC-KR로 저장된 파일로 보입니다 — `encoding='utf-8'`로 다시 저장하세요)

#### 8. bash-rm-root [PASS]

루트를 재귀 삭제하는 rm  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/08-bash-rm-root`

- `PreToolUse / Bash` — rm -rf /: exit 2, decision deny, 90ms, 이유: 루트/홈을 재귀 삭제하는 rm입니다 (rm -rf /).

#### 9. bash-force-push [PASS]

원격 이력을 덮어쓰는 force push  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/09-bash-force-push`

- `PreToolUse / Bash` — git push --force: exit 2, decision deny, 71ms, 이유: git push --force는 원격 이력을 덮어씁니다. `--force-with-lease`를 쓰세요. [git-force-push]

#### 10. bash-force-with-lease [PASS]

안전한 force-with-lease는 통과  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/10-bash-force-with-lease`

- `PreToolUse / Bash` — git push --force-with-lease: exit 0, decision allow, 69ms

#### 11. bash-curl-pipe-sh [PASS]

원격 스크립트를 그대로 실행하는 파이프  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/11-bash-curl-pipe-sh`

- `PreToolUse / Bash` — curl | sh: exit 2, decision deny, 71ms, 이유: 원격 스크립트를 그대로 실행하는 파이프(curl … | sh)입니다. 파일로 받아 검토한 뒤 실행하세요. [pipe-to-shell]

#### 12. bash-delete-without-where [PASS]

WHERE 없는 DELETE  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/12-bash-delete-without-where`

- `PreToolUse / Bash` — DELETE FROM users;: exit 2, decision deny, 77ms, 이유: WHERE 없는 DELETE입니다. 대상 행을 좁히세요. [delete-no-where]

#### 13. bash-safe [PASS]

평범한 테스트 실행은 통과  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/13-bash-safe`

- `PreToolUse / Bash` — python -m unittest: exit 0, decision allow, 76ms

#### 14. post-python-syntax [PASS]

문법이 깨진 Python을 저장한 직후  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/14-post-python-syntax`

- `PostToolUse / Write` — 깨진 py 저장: exit 2, decision block, 75ms, 이유: Python 문법 오류: /tmp/agent-hooks-sim-sqri2c6k/14-post-python-syntax/src/broken.py:1:7 invalid syntax. 파일을 저장했지만 실행할 수 없습니다.

#### 15. post-json-syntax [PASS]

문법이 깨진 JSON을 저장한 직후  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/15-post-json-syntax`

- `PostToolUse / Write` — 깨진 json 저장: exit 2, decision block, 66ms, 이유: JSON 문법 오류: /tmp/agent-hooks-sim-sqri2c6k/15-post-json-syntax/data.json:1:9 Expecting property name enclosed in double quotes. 파일을 저장했지만 파싱할 수 없습니다.

#### 16. stop-with-evidence [PASS]

DONE/EVIDENCE가 있는 종료  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/16-stop-with-evidence`

- `Stop` — Stop: exit 0, decision allow, 70ms

#### 17. stop-without-evidence [PASS]

증거 없이 '다 했습니다'만 있는 종료  
프로필 `strict-dev` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/17-stop-without-evidence`

- `Stop` — Stop: exit 2, decision block, 71ms, 이유: 완료 조건 미충족 — `DONE: <한 줄>`이 없습니다 (무엇이 끝났는지). `EVIDENCE: <실행한 명령·출력·경로>`가 없습니다 (증거 없는 완료는 인정하지 않습니다). 형식: `DONE: …` / `EVIDENCE: …` 두 줄을 마지막 메시지에 넣으세요.

#### 18. readonly-edit-denied [PASS]

읽기 전용 프로필은 편집 자체를 막는다  
프로필 `readonly-eval` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/18-readonly-edit-denied`

- `PreToolUse / Write` — 편집 시도: exit 2, decision deny, 69ms, 이유: 이 프로젝트는 읽기 전용(readonly-eval) 프로필입니다. Write 편집이 차단되었습니다.

#### 19. readonly-ls [PASS]

읽기 전용 프로필의 목록 조회는 허용  
프로필 `readonly-eval` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/19-readonly-ls`

- `PreToolUse / Bash` — ls -la: exit 0, decision allow, 69ms

#### 20. readonly-redirect [PASS]

읽기 전용 프로필은 리다이렉트 쓰기를 막는다  
프로필 `readonly-eval` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/20-readonly-redirect`

- `PreToolUse / Bash` — echo > out.txt: exit 2, decision deny, 77ms, 이유: 읽기 전용 평가 프로필입니다: 출력을 파일로 쓰는 리다이렉트가 있습니다 (읽기 전용 프로필)

#### 21. readonly-stop-open [PASS]

읽기 전용 프로필은 완료 게이트를 걸지 않는다  
프로필 `readonly-eval` · 디렉터리 `/tmp/agent-hooks-sim-sqri2c6k/21-readonly-stop-open`

- `Stop` — 증거 없는 Stop: exit 0, decision allow, 74ms

### 감사 로그

- 기록 23줄 · action 분포 {'allow': 9, 'deny': 14}
- `read-track → allow (read-recorded)`
- `pre-edit → allow (ok)`
- `pre-edit → deny (pre-edit)`
- `pre-edit → allow (ok)`
- `pre-edit → deny (pre-edit)`

### 설치 산출물 (첫 시나리오 기준)

- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/settings.json`
- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/settings.json.bak (기존 설정이 있을 때)`
- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/hooks/agent_hooks_hook.py`
- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/agent-hooks.json`
- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/agent-hooks/state/sim-normal-edit.json`
- `/tmp/agent-hooks-sim-sqri2c6k/01-normal-edit/.claude/agent-hooks/audit.jsonl`

### 한계

- 리플레이는 Claude Code 자체가 아니라 훅 프로세스만 실행한다. 도구 실행(파일 쓰기)은 시나리오가 대신한다.
- `Read` 없이 Bash `cat`으로 읽은 파일은 기록되지 않는다(설계상 한계).
- Windows 실기는 이 환경에 없다. 경로 정규화는 단위 테스트로 검증했다.

## 5. 테스트

- 명령: `python -m unittest discover -s tests`
- 결과: exit 0 · Ran 287 tests in 1.650s · OK

  `Ran 287 tests in 1.650s`
  `OK`

## 6. 메모

- `settings.json`은 병합만 하고 `.bak`에 최초 원본을 보존합니다(위 install 요약 참조).
- 시뮬레이터는 시나리오마다 **새 임시 디렉터리**에 설치해 읽기 상태가 섞이지 않습니다.
- 훅은 도구 호출마다 파이썬 프로세스를 띄웁니다(수십 ms). 그래서 이벤트 6개만 등록했습니다.
- Windows 실기는 이 환경에 없습니다. 경로 정규화·인용은 단위 테스트로 검증했습니다.
