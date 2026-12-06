# py-codegraph 아키텍처 (P7 확정본)

> 계약 정본은 [`PLAN.md`](PLAN.md)다. 이 문서는 **실제 구현이 계약을 어떻게 만족하는지**와 구현 중 확정한 세부(파일 분리·실측 수치·한계)를 기록한다.

## 1. 모듈 의존 그래프 (실제)

```
cli.py ─┬─ indexer.py ─┬─ extract.py ─ walk.py ─┬─ scopes.py ─ signatures.py ─ expr.py
        │              │                       ├─ refs.py ──── expr.py
        │              │                       └─ imports.py ─ expr.py
        │              ├─ resolve.py ─┬─ symbols.py ─ symbol_helpers.py ─ modmap.py
        │              │              └─ imports_resolve.py
        │              └─ scanner.py / db.py / util.py
        ├─ query.py ─┬─ fts.py
        │            ├─ cycles.py
        │            ├─ affected.py
        │            └─ status.py ─ cycles.py / scanner.py / db.py
        └─ mcp.py ─ query.py / cycles.py / affected.py / db.py
```

- 역방향 간선은 없다(`tests/test_style.py::T-STYLE-02`가 검사).
- 계획의 단일 파일(`resolve.py`, `extract.py`)은 **모듈 500줄 상한(T-STYLE-03)** 때문에 다음처럼 분리했다. 계약(테이블·규칙 ID·함수 의미)은 그대로다.
  - `extract.py`(진입점) + `walk.py`(스코프 스택) + `scopes.py`(모듈/함수/클래스) + `refs.py`(호출·참조·애노테이션) + `imports.py`(임포트) + `signatures.py`(시그니처·doc) + `expr.py`(식 렌더·호출 모양)
  - `resolve.py`(오케스트레이션) + `imports_resolve.py`(임포트 대상) + `symbols.py`(R0~R12) + `symbol_helpers.py`(모듈·이름·재수출·MRO 조회) + `modmap.py`(메모리 맵)
  - `indexer.py`(init/update 2단 트랜잭션, §9.3)

## 2. 데이터 흐름

1. **scan** — `os.scandir` 1패스, 디렉터리 가지치기, 파일당 바이트 1회 읽기 + SHA-256 + `tokenize.detect_encoding`. POSIX 상대경로·모듈명을 만든다.
2. **extract (T1)** — `ast.parse(..., type_comments=True)` → 노드·임포트·바인딩·참조. 스코프는 **명시적 스택**으로만 내려가며 `ast.walk`로 함수 본문을 훑지 않는다.
3. **resolve (T2)** — `ModuleMap`을 한 번 적재하고 임포트를 전부 재해석한 뒤, dirty 파일의 참조만 R0~R12로 해석해 `edges`/`unresolved`를 쓴다. 마지막에 고아 청소 6종 SQL.
4. **query** — `explore`는 FTS5(따옴표 구문→OR→LIKE) + 1-hop, `cycles`는 반복 Tarjan, `affected`는 파일 단위 역방향 BFS, `status`는 불변식·신선도·순환.

## 3. 계약 대비 구현 확정 사항

| 항목 | 확정 내용 | 근거 |
|---|---|---|
| `bindings.target_node_id` | 같은 파일 `kind='def'`에만 채움. FK는 `SET NULL`. cross-file 재수출은 `target_module`/`target_name`으로 해석 | C-1, INV-10, T-INC-11 |
| dirty 집합 | T1 **이전** 스냅샷(삭제 파일 인바운드 간선·임포트·구 심볼 이름 refs) + 1-hop 임포터 + 재수출 4-hop | M-1, T-INC-04/07 |
| `from . import <패키지>` | `files.module` 조회로 서브모듈/디렉터리 패키지 우선 | M-2, T-IMP-18 |
| 문자열 애노테이션 | 표현식과 같은 walker(`Subscript`·`BinOp|`·중첩 문자열 재귀) | M-3, T-EXT-17 |
| `is_guarded` | "실행되지 않음"만. `try`는 `is_optional`만 | M-4, T-CYC-09 |
| `S_PARSE_FAILED` | 기본 warning, `--strict-parse`에서 error | M-5, T-ST-10 |
| `init` 위생 | `.codegraph/.gitignore`(`*`, `!.gitignore`), `--no-gitignore` | M-6, T-DB-07 |
| DB URI | `quote_posix`: `/` 변환 + `?`·`#`·`%`만 인코딩, 드라이브 콜론 보존 | M-7, T-SCAN-09 |
| `files.id` | UPDATE-then-INSERT로 유지 | B-10, T-INC-12 |
| LIKE 폴백 | `ORDER BY name, qualname, relpath` | B-1 |
| `refs.flags` | `getattr` 리터럴/동적 구분 저장 | B-5 |
| 루트 스크립트 상대 임포트 | `R_RELATIVE_NO_PACKAGE` | B-8 |
| 1MiB 초과 MCP 줄 | `-32700`, id null, 계속 서빙 | B-9 |

## 3.5 최종 감사(C-1~C-2·M-1~M-9) 수정 대응표

| 감사 항목 | 구현 위치 | 검증 테스트 |
|---|---|---|
| C-1 다중 이름 상대 임포트 | `imports_resolve.submodule_imports` → `cycles.graph_edges`·`affected` | T-IMP-19, T-CYC-10 |
| C-2 R11 모듈 최상위 한정 | `symbols._global_name`(`parent_qual == '<module>'`) | T-RES-24 |
| M-1 status 읽기 전용 FTS 검사 | `db.fts_doc_ids_ok`, `status._fts_ok`(rwc 미사용) | T-ST-11 |
| M-2 질의 스키마 검증 | `query.Index.__init__` → `db.check_schema`(ro 가능) | T-DB-08 |
| M-3 빌드 상태 | `meta.build_state`, `status` S_INDEX_INCOMPLETE, `Index` E_INDEX_INCOMPLETE | T-INC-13 |
| M-4 명시 루트 우선 | `util.resolve_root(explicit=True)`, `cli._root_and_db` | T-CLI-10 |
| M-5 대형 SCC 경로 | `cycles._cycle_path`(명시적 스택 DFS) | T-CYC-11 |
| M-6 심볼 단위 affected | `affected._seed_ids`·`_import_reaches_symbol`, 노드 프런티어 | T-AFF-13 |
| M-7 `import *` 재수출·`__all__` | `symbol_helpers._star_name`, `modmap.all_names` | T-RES-25 |
| M-8 애노테이션 인덱스·벤치 | `modmap.annotation_of`, `scripts/bench.py`(해석 포함 코퍼스) | T-RES-26, T-PERF-06 |
| M-9 이름 내 백슬래시 | `scanner._join_rel`, `util.normalize_path_literal` | T-SCAN-10 |

## 4. 실측 결과 (요약)

- 테스트: `python3 -m unittest discover -s tests` — **205 케이스 통과**(P7 최종 수정 기준, 성능·감사 회귀 23건 포함).
- 오라클: `scripts/truth_check.py` — 검증 에이전트 `truth.json` 기반 **75/75 통과** (`reports/truth-check.md`).
- 성능: `scripts/bench.py` (`reports/bench.md`) — 해석·간선이 실제로 발생하는 2,020파일 코퍼스에서 init 4.6s, explore p95 5.3ms, update 10파일 1.4s, 3,000파일 체인 cycles 0.4s, **DB/소스 13.3× (목표 3.0× 미달)**. 같은 지표를 자체 저장소(실코드)로 재면 7.1×이며, 비율은 소스 밀도의 함수다(노드당 DB 858 B vs 3,334 B).

## 5. 알려진 한계

- Windows 실기 실행은 이 환경에서 불가 — 경로 정규화·URI·`.cmd` 런처는 단위 테스트로만 보장.
- C3 MRO가 아니라 **선언 순서 BFS(깊이 8)**. 다중 상속 오버라이드 순서 오류 가능.
- 타입 추론은 애노테이션 기반만. `obj.m()`에 애노테이션이 없으면 간선을 만들지 않는다(의도된 미탐).
- DB/소스 비율은 함수가 짧을수록 커진다. v1은 3.0× 목표를 달성하지 못했다(실코드 자체 인덱싱 7.1×).
- `--fast`는 `(size, mtime_ns)`가 같으면 해시를 생략하므로, mtime을 보존하는 체크아웃에서 변경을 놓칠 수 있다.

### 1차 감사(교차검증 A/B) 반영 후 남은 한계

| 항목 | 내용 |
|---|---|
| 동적 임포트 (P-3) | `importlib.import_module(변수)`, `exec("import x")`, 진입점 문자열 플러그인 로더는 정적 `ast.Import/ImportFrom`만 보므로 **간선이 없다**. `affected`가 "영향 없음"이라 답해도 동적 경로는 포함되지 않는다. 상수 인자 `import_module("pkg.mod")`도 저신뢰 간선으로 넣지 않는다(오탐보다 미탐을 택한 설계). 이런 프로젝트는 `modmap`을 채우고 결과를 참고용으로만 쓸 것. |
| `src/` 레이아웃 (P-4) | 모듈 이름은 루트 상대 경로에서 만든다. `src/mypkg/mod.py`는 `src.mypkg.mod`가 되어 `import mypkg.mod`가 unresolved가 된다. `pyproject.toml`의 `package-dir`·`setuptools` `packages.find` 자동 감지와 `--source-root` 옵션은 **미구현**이며, `modmap`으로 보정해야 한다. |
| `status` 성능 (PC-05) | 신선도·미색인 비율이 각자 트리를 훑는다(대략 2회 `scan`). 1,640파일에서 `status` 약 19초→인덱스 추가 후에도 수 초대이며, walk 결과를 한 번만 만들어 공유하는 최적화는 남은 과제다. |
| 대용량 파일 | `max_file_bytes`를 넘는 파일은 해시를 만들지 않으므로 `status` 신선도는 그 파일만 `size`+`mtime_ns`로 비교한다(내용 검증 불가). |
| 심볼릭 링크 | 루트 안쪽 파일 링크는 인덱싱하지 않고 `W_SYMLINK_FILE`로 알린다(중복 노드 방지). 링크 경로 자체를 import하는 코드는 해석되지 않는다. |
| 테스트 간헐 실패 (PC-07) | 감사에서 9회 중 1회 `test_freshness_changes` 실패가 관찰되었다. 원인은 같은 길이 편집 + mtime 보존을 `size`+`mtime_ns`로만 비교하던 기본 신선도 검사였고, **내용 해시 비교를 기본으로 바꾸면서 제거**했다(같은 테스트가 이제 상시 통과).
