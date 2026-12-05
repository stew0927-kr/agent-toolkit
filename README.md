# agent-toolkit 🧰

에이전트가 실수 없이 일하도록 돕는 **독립 유틸리티·하네스 도구 모음**입니다.
도구마다 폴더 하나가 자기 완결적인 프로그램이고, 런타임은 **파이썬 3.10+ 표준 라이브러리만** 씁니다(외부 패키지 0개, 설치·네트워크 불필요).

기존에 저장소를 따로 쓰던 도구들을 한곳에 모아, 에이전트가 저장소 하나를 clone해 필요한 도구를 골라 쓰도록 정리한 모노레포입니다.

## 이미 이관된 도구

| 폴더 | 무엇을 지키는가 | 테스트 |
| --- | --- | --- |
| [`cron-guard/`](cron-guard/README.md) | 예약 작업이 "돌다 멈춘 것"과 "아예 시작되지 않은 것"을 SQLite 원장으로 가려내는 무인 자동화 등록·이관 체크 | `python -m unittest discover -s tests` (164) |
| [`agent-hooks/`](agent-hooks/README.md) | `CLAUDE.md`의 규칙 문장을 Claude Code `PreToolUse`/`PostToolUse`/`Stop`/`SessionStart` 훅으로 옮겨 결정론적으로 차단 | `python -m unittest discover -s tests` (287) |
| [`merge-gate/`](merge-gate/README.md) | 테스트 통과만으로는 알 수 없는 머지 위험(시크릿·범위 이탈·격리 오염)을 4개 게이트 + 4겹 격리로 판정 | `python -m unittest discover -s tests` (133) |

각 폴더에는 `README.md`(사용법), `docs/ARCHITECTURE.md`·`docs/PLAN.md`(설계), `bin/`(POSIX·Windows 실행 래퍼), `tests/`(표준 unittest), 필요하면 `evals/`·`reports/`(실측 산출물)가 그대로 들어 있습니다.

## 앞으로 올릴 도구 (자리)

아래 도구들은 아직 비어 있습니다. 올라오면 위 표와 같은 모양(폴더 = 도구 이름, `README.md` + `tests/` + `docs/`)으로 추가합니다.

| 폴더(예정) | 역할 |
| --- | --- |
| `output-guard/` | 에이전트 출력물 형식·인코딩 검사 |
| `py-codegraph/` | 파이썬 코드 구조 그래프 생성 |
| `exec-critic/` | 실행 결과·증거 비평 |
| `circuit-guard/` | 반복 실패 회로 차단 |
| `run-journal/` | 실행 일지 기록 |

## 쓰는 법

```bash
git clone https://github.com/stew0927-kr/agent-toolkit.git
cd agent-toolkit/cron-guard        # 도구 폴더로 들어가서
python -m unittest discover -s tests
python -m cron_guard --help
```

- **폴더 = 도구**입니다. 도구끼리 코드를 공유하지 않으므로, 하나만 받아 써도 됩니다.
- 각 도구의 `README.md`는 원래 단독 저장소 시절에 쓰인 것이라 `cd repos/<도구>` 같은 경로가 나옵니다. 이 저장소에서는 `cd <도구>`로 읽으면 됩니다.
- 원래 저장소(`cron-guard`, `agent-hooks`, `merge-gate`)는 기록 보존을 위해 그대로 남아 있습니다.
