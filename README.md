# agent-toolkit 🧰

에이전트가 실수 없이 일하도록 돕는 **독립 유틸리티·하네스 도구 모음**입니다.
도구마다 폴더 하나가 자기 완결적인 프로그램이고, 런타임은 **파이썬 3.10+ 표준 라이브러리만** 씁니다(외부 패키지 0개, 설치·네트워크 불필요).

기존에 저장소를 따로 쓰던 도구들을 한곳에 모아, 에이전트가 저장소 하나를 clone해 필요한 도구를 골라 쓰도록 정리한 모노레포입니다.

## 이미 이관된 도구

| 폴더 | 무엇을 지키는가 | 테스트 |
| --- | --- | --- |
| [`cron-guard/`](cron-guard/README.md) | 예약 작업이 "돌다 멈춘 것"과 "아예 시작되지 않은 것"을 SQLite 원장으로 가려내는 무인 자동화 등록·이관 체크 | `python -m unittest discover -s tests` (188) |
| [`agent-hooks/`](agent-hooks/README.md) | `CLAUDE.md`의 규칙 문장을 Claude Code `PreToolUse`/`PostToolUse`/`Stop`/`SessionStart` 훅으로 옮겨 결정론적으로 차단 | `python -m unittest discover -s tests` (321) |
| [`merge-gate/`](merge-gate/README.md) | 테스트 통과만으로는 알 수 없는 머지 위험(시크릿·범위 이탈·격리 오염)을 4개 게이트 + 4겹 격리로 판정 | `python -m unittest discover -s tests` (178) |
| [`output-guard/`](output-guard/README.md) | 모델 출력 JSON을 형식(스키마)·값(원문 대조)·계약 3층으로 검사해 렌더·등록 전에 fail-closed로 막는 로컬 게이트 | `python -m unittest discover -s tests` (574) |
| [`py-codegraph/`](py-codegraph/README.md) | 파이썬 소스를 AST로 파싱해 모듈·함수·호출·임포트 관계를 SQLite에 넣고 explore·cycles·affected를 CLI/MCP로 답하는 지식그래프 | `python -m unittest discover -s tests` (231) |
| [`exec-critic/`](exec-critic/README.md) | 테스트 번들이 base에서 실제로 실패할 때만 SHA-256 매니페스트로 동결하고, 라운드마다 동결 폐쇄집합과 격리 실행 증거를 기계 판정하는 fail-closed 하네스 | `python -m unittest discover -s tests` (182) |
| [`circuit-guard/`](circuit-guard/README.md) | 외부 호출을 타임아웃 → 벌크헤드 → 서킷 브레이커 → 재시도로 감싸고, 서킷 상태를 SQLite에 영속화해 프로세스가 바뀌어도 같은 판정을 잇는 가드 | `python -m unittest discover -s tests -t .` (177) |
| [`run-journal/`](run-journal/README.md) | 무인 작업의 각 단계에 step·intent·complete 3줄을 남겨 "보냈는지 안 보냈는지"를 복구 가능한 증거로 남기는 실행 일지 | `python -m unittest discover -s tests` (196) |
| [`stream-guard/`](stream-guard/README.md) | SSE 청크 경계 꼬리 손실과 취소 미전파 과금을 차단하는 표준 라이브러리 스트림 소비자 (부분 JSON·원자적 부분 저장 포함) | `python -m unittest discover -s tests` (63) |
| [`budgetctl/`](budgetctl/README.md) | SQLite WAL + 정수 나노달러(`BEGIN IMMEDIATE`) 기반 AI 호출 예산 원장·게이트·쿨다운·킬 스위치 | `python -m unittest discover -s tests` (53) |
| [`prefix-guard/`](prefix-guard/README.md) | 프롬프트 캐시 접두사 계약 린터·재처리 손실 계측기 — 정규 렌더·지문 8종·원인 사다리·audit JSONL | `python -m unittest discover -s tests` (279) |
| [`bridge-mem/`](bridge-mem/README.md) | Bridge 최소 메모리 RAG — `prev_id` 노트 체인·SQLite FTS5 BM25·코사인·RRF·연대순 2단 렌더·규칙 고정 블록 | `python -m unittest discover -s tests` (447) |
| [`hobble-audit/`](hobble-audit/README.md) | 하네스 안티패턴(부스터·검증 리추얼·고정 절차·강제 위임 등) 정밀 추출·트레이스 실측·SQLite WAL 결정 원장·CI 게이트 | `python -m unittest discover -s tests` (380) |
| [`compaction-gate/`](compaction-gate/README.md) | 컨텍스트 압축 전후 핵심 사실·결정·미완료 작업 보존 여부를 3중 게이트(근거·루프·체크리스트)와 SQLite 원장으로 판정 | `python -m unittest discover -s tests` (323) |
| [`fetch-sentry/`](fetch-sentry/README.md) | 웹 수집 0건·빈 본문·리다이렉트/인코딩 드리프트·SSRF·robots 계약 위반을 2단 판정과 SQLite 원장으로 감시 | `python -m unittest discover -s tests` (441) |
| [`mem-intake/`](mem-intake/README.md) | 장기 기억 쓰기 입구의 3문 거부·SimHash 중복/드리프트 판정·SQLite `mi-chain/1` 원장·`bridge-mem` 내보내기 게이트 | `python -m unittest discover -s tests` (388) |
| [`duet-skill-sync/`](duet-skill-sync/README.md) | 로컬 `CLAUDE.md`·스킬·`duet.yaml`을 18규칙 린트·보안 리다크션·SQLite `dss-chain/1` 원장으로 검증해 `claude.ai`/채널/Pickle/Muse용 패키지로 내보내고 드리프트 추적 | `python -m unittest discover -s tests` (430) |
| [`cc-fire-bridge/`](cc-fire-bridge/README.md) | `control-room` 작업과 Claude Code 실행기(로컬 `claude -p` · 클라우드 `/fire`)를 멱등키·승인 게이트·SQLite 원장·`evidence.json`으로 연결 | `python -m unittest discover -s tests` (400) |
| [`quota-pool-guard/`](quota-pool-guard/README.md) | 5시간·주간 구독 쿼터를 풀(`cc-interactive`·`cc-headless`·`duet-brief`·`duet-routine`)별로 배분·판정하고 만료 시각 있는 임시 동결로 한도 소진을 막는 가드 | `python -m unittest discover -s tests` (360) |

각 폴더에는 `README.md`(사용법), `docs/PLAN.md`(설계 정본), `bin/`(POSIX·Windows 실행 래퍼), `tests/`(표준 unittest), 필요하면 `docs/ARCHITECTURE.md`·`evals/`·`reports/`(설계 해설·실측 산출물)가 그대로 들어 있습니다. `docs/ARCHITECTURE.md`는 19개 중 17개에 있습니다(`budgetctl`·`stream-guard`는 `docs/PLAN.md`가 정본).

19개 모두 `--version`을 받습니다(`budgetctl`은 `version` 서브커맨드도 같은 값을 냅니다). 표의 테스트 수는 이 저장소에서 마지막으로 돌린 `python -m unittest discover -s tests`가 보고하는 개수입니다.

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

## CI

루트 워크플로 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 하나가 19개 도구를 모두 검사합니다.

- **바뀐 도구만** 돕니다. `push`(`main`)·`pull_request`(`main`)에서는 직전 커밋(또는 PR base)과의 diff를 보고 바뀐 도구 폴더만 매트릭스에 넣습니다.
- 워크플로 자신·루트 `README.md`처럼 **도구 밖 경로**가 바뀌거나, 비교할 base가 없거나, `workflow_dispatch`로 직접 돌리면 **19개 도구 전부**를 돌립니다.
- 각 도구는 `working-directory: <도구>`에서 `python -m unittest discover -s tests`(circuit-guard만 `-t .`)를 돌리고, selftest/doctor가 있는 도구는 그것까지 돌립니다: cron-guard `init`+`check`, agent-hooks `simulate`, merge-gate `eval`, output-guard·exec-critic·prefix-guard(doctor 포함) `selftest`, circuit-guard `selftest`+`doctor`, run-journal·bridge-mem·hobble-audit·compaction-gate·fetch-sentry·mem-intake `selftest`+`init`+`doctor`, stream-guard `selftest`+`doctor`, budgetctl `init`+`doctor`+`selftest`. py-codegraph는 selftest 진입점이 없어 unittest만 돕니다.
- OS는 `ubuntu-latest`와 `windows-latest`, 파이썬은 3.12 하나입니다. 외부 패키지가 0개라 `actions/setup-python@v5`만 쓰고 pytest 설치는 하지 않습니다.
- 모노레포로 합치기 전 각 도구 폴더에 있던 `<도구>/.github/workflows/`는 GitHub이 루트만 읽으므로 실행되지 않는 중복이라 지웠습니다(이력에는 남아 있음).

### 줄바꿈 계약 (`.gitattributes`)

여러 도구가 파일 **바이트** SHA-256을 계약으로 씁니다(`output-guard/evals/FROZEN.json`, `py-codegraph/evals/corpus.sha256`, `exec-critic/evals/FROZEN.json`, `merge-gate/evals/FROZEN.json`). Windows 기본 `core.autocrlf=true`로 체크아웃하면 같은 커밋이 CRLF가 되어 해시가 전부 어긋나고 패치 적용도 실패합니다. 그래서 루트 `.gitattributes`가 텍스트 파일을 `text=auto eol=lf`로 고정하고(`*.bat`/`*.cmd`는 CRLF), 도구 코드도 파일을 쓸 때 `newline="\n"`을 명시합니다.

Windows에서 실제로 고친 호환성 문제는 [`docs/WINDOWS.md`](docs/WINDOWS.md)에 정리했습니다.
