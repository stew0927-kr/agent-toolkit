# py-codegraph

에이전트가 파일을 50번 열어 손으로 잇던 호출 경로를, **미리 계산한 AST 지식그래프**에 한 번 묻고 끝낸다.

Python 3.10+ 소스 트리를 `ast`로 파싱해 모듈·클래스·함수/메서드·전역 심볼(노드)과 호출·상속·임포트(간선)를 SQLite + FTS5에 넣고, 단일 CLI/MCP 도구로 질의한다. **표준 라이브러리만** 사용한다(외부 패키지 0, 네트워크 0).

```bash
py-codegraph init .                # .codegraph/ 생성 + 전체 인덱스
py-codegraph update                # 증분 갱신(sha256)
py-codegraph explore "load config" # 정의 + 1-hop 호출자/피호출자 + 파일 맥락
py-codegraph cycles                # 모듈 간 순환 임포트 — 있으면 exit 1
py-codegraph affected pkg/core.py  # 이 파일을 고치면 영향받는 파일과 테스트
py-codegraph affected pkg/core.py --strict   # 잘림·해석 한계면 exit 1 ("영향 없음" 오독 방지)
py-codegraph status --strict       # 신선도·고아·순환 — 문제 있으면 exit 1 (내용 해시 비교)
py-codegraph mcp-serve             # stdio MCP: codegraph_explore/cycles/affected
```

- 계약 문서: [`docs/PLAN.md`](docs/PLAN.md) — 스키마·해석 규칙·CLI/MCP 규격·실패 코드·테스트 목록의 정본.
- 구현 확정본: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 모듈 그래프·데이터 흐름·실측·한계.
- 상태: **P6**. `python3 -m unittest discover -s tests` 전부 통과.
- 실측: [`reports/bench.md`](reports/bench.md)(성능) · [`reports/truth-check.md`](reports/truth-check.md)(검증 truth.json 74/74) · [`reports/self-demo.md`](reports/self-demo.md)(왕복 시연).
- 동결 코퍼스: `evals/corpus` + `evals/expected` + `evals/corpus.sha256` (`scripts/gen_expected.py`로 재생성).

## 최근 수정 (2026-12-11)

- `affected --package`가 디렉터리 접두사를 LIKE 와일드카드로 넘겨 `my_pkg/`가 `myXpkg/…`까지 끌어오던 문제(`LIKE … ESCAPE`).
