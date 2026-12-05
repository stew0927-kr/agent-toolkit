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
| [`output-guard/`](output-guard/README.md) | 모델 출력 JSON을 형식(스키마)·값(원문 대조)·계약 3층으로 검사해 렌더·등록 전에 fail-closed로 막는 로컬 게이트 | `python -m unittest discover -s tests` (560) |
| [`py-codegraph/`](py-codegraph/README.md) | 파이썬 소스를 AST로 파싱해 모듈·함수·호출·임포트 관계를 SQLite에 넣고 explore·cycles·affected를 CLI/MCP로 답하는 지식그래프 | `python -m unittest discover -s tests` (208) |
| [`exec-critic/`](exec-critic/README.md) | 테스트 번들이 base에서 실제로 실패할 때만 SHA-256 매니페스트로 동결하고, 라운드마다 동결 폐쇄집합과 격리 실행 증거를 기계 판정하는 fail-closed 하네스 | `python -m unittest discover -s tests` (164) |
| [`circuit-guard/`](circuit-guard/README.md) | 외부 호출을 타임아웃 → 벌크헤드 → 서킷 브레이커 → 재시도로 감싸고, 서킷 상태를 SQLite에 영속화해 프로세스가 바뀌어도 같은 판정을 잇는 가드 | `python -m unittest discover -s tests` (153) |
| [`run-journal/`](run-journal/README.md) | 무인 작업의 각 단계에 step·intent·complete 3줄을 남겨 "보냈는지 안 보냈는지"를 복구 가능한 증거로 남기는 실행 일지 | `python -m unittest discover -s tests` (182) |

각 폴더에는 `README.md`(사용법), `docs/ARCHITECTURE.md`·`docs/PLAN.md`(설계), `bin/`(POSIX·Windows 실행 래퍼), `tests/`(표준 unittest), 필요하면 `evals/`·`reports/`(실측 산출물)가 그대로 들어 있습니다.

이관을 기다리는 도구는 이제 없습니다. 새 도구가 생기면 위 표와 같은 모양(폴더 = 도구 이름, `README.md` + `tests/` + `docs/`)으로 추가합니다.

## 쓰는 법

```bash
git clone https://github.com/stew0927-kr/agent-toolkit.git
cd agent-toolkit/cron-guard        # 도구 폴더로 들어가서
python -m unittest discover -s tests
python -m cron_guard --help
```

- **폴더 = 도구**입니다. 도구끼리 코드를 공유하지 않으므로, 하나만 받아 써도 됩니다.
- 각 도구의 `README.md`는 원래 단독 저장소 시절에 쓰인 것이라 `cd repos/<도구>` 같은 경로가 나옵니다. 이 저장소에서는 `cd <도구>`로 읽으면 됩니다.
- 원래 저장소(`cron-guard`, `agent-hooks`, `merge-gate`, `output-guard`, `py-codegraph`, `exec-critic`, `circuit-guard`, `run-journal`)는 기록 보존을 위해 그대로 남아 있습니다.
