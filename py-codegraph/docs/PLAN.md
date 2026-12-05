# py-codegraph 구현 계획 (v1 계약)

> **한 줄**: 에이전트가 파일을 50번 열어 손으로 잇던 호출 경로를, **미리 계산한 AST 지식그래프**에 한 번 묻고 끝낸다.
> py-codegraph는 Python 3.10+ 소스 트리를 `ast`로 파싱해 모듈·클래스·함수/메서드·전역 심볼(노드)과 호출·상속·임포트(간선)를 SQLite + FTS5에 넣고, `explore`·`cycles`·`affected`·`status`·`mcp-serve`로 질의하는 **단일 파일 인덱스 CLI**다.

> **v1.1 (2026-12-05)**: CPython 3.12에서 **실측으로 확정한 의미론 10건(§21.2)**을 반영해 다음을 추가/수정했다. 변경분에는 `[v1.1]` 표시.
> ① 값으로 넘기는 콜백을 잡는 **`reference` 간선** ② 애노테이션·문자열 주석의 **`annotation` 간선** ③ 파라미터/지역 변수가 전역 이름을 가리는 **R0 섀도잉 규칙**(오탐 방지의 핵심) ④ **자기 모듈 임포트는 사이클이 아님** ⑤ `import_module(".util", __package__)` 상대 동적 임포트 해석 ⑥ `from __future__ import annotations`는 임포트 실행을 막지 않음 ⑦ `from . import x`는 패키지가 아니라 서브모듈/`__init__` 바인딩 ⑧ 메서드 안 맨 이름은 클래스 속성으로 결속되지 않음 ⑨ **`__init__.py`의 상대 임포트 기준점은 자기 자신**(`pkg/sub/__init__.py`의 `from .inner`=`pkg.sub.inner`) ⑩ unicode61은 `_`·`.`도 분리자 — 이름 통째 매칭은 따옴표 구문, 카멜 내부는 LIKE 폴백.

> **v2 (2026-12-05)**: 검증 감사(`handoffs/🔎-검증-2-py-codegraph-감사/AUDIT-REPORT.md`)의 **치명 1(C-1)·중대 7(M-1~M-7)·경미 10(B-1~B-10)**을 전부 반영했다. 변경분에는 `[v2]` 표시. 요지: `bindings.target_node_id`는 같은 파일 `def`에만 채우고 FK는 `SET NULL`(C-1), dirty 집합은 T1 **이전** 스냅샷(M-1), `from . import <패키지>`는 `files.module` 조회(M-2), 문자열 애노테이션도 같은 walker(M-3), `is_guarded`는 "실행되지 않음"만(M-4), `S_PARSE_FAILED`는 warning + `--strict-parse`(M-5), `init`이 `.codegraph/.gitignore` 생성(M-6), `quote_posix` 사양·Windows URI 고정(M-7).

이 문서는 **구현 전에 확정하는 계약**이다. 코드는 이 문서의 테이블·컬럼·함수 시그니처·규칙 ID·실패 코드·판정식을 그대로 따른다. 계약을 바꾸려면 이 문서를 먼저 고치고 커밋 메시지에 근거를 남긴다.

- 런타임: **Python 3.10+ 표준 라이브러리만.** 외부 패키지 0개, 네트워크 0회, `eval`/`exec`/`subprocess` 0회, **`assert` 0개**(`python -O`에서 사라지므로 모든 검사는 `raise`/`if`).
- 실행 환경: Linux·macOS·**Windows PC**(사용자 개발 환경). `fcntl`·`resource`·`fork`·`killpg`·tmux 의존 0.
- 저장소: `/workspace/repos/py-codegraph`, 브랜치 `main`.
- 배포 형태: ① CLI `py-codegraph`(=`bin/py-codegraph`, Windows `bin/py-codegraph.cmd`) ② 라이브러리 `import py_codegraph`.
- SQLite: CPython 번들판(이 환경 3.46.1, FTS5 포함 확인). FTS5가 없는 빌드는 시작 시 `E_FTS5_UNAVAILABLE`(exit 5)로 즉시 실패한다.

### 0.1 이 문서의 상태

| 항목 | 상태 |
|---|---|
| 스키마·규칙 ID·실패 코드·종료 코드 | **확정(v1)** — 구현이 임의로 바꾸지 않는다 |
| 성능 수치 | **목표치** — P6에서 `scripts/bench.py`로 측정해 `reports/bench.md`에 기록. 측정 전 인용 금지 |
| 검증 에이전트 지적 | `C1~`(치명) `M1~`(중대) `B1~`(보강) 번호로 본문 해당 절에 반영하고 `[v2]` 표시, 변경 대장은 §23 |

### 0.2 이번 단계 범위

이 턴의 산출물은 **이 문서 + 저장소 초기화 + 커밋**이다. 코드는 후속 단계(P1~P6)에서 이 계약대로 작성한다.

---

## 1. 문제 정의 — 무엇을 없애는가

| 지금 에이전트가 하는 일 | 비용 | py-codegraph가 하는 일 |
|---|---|---|
| `grep`/`glob`로 이름을 찾고 파일을 열어 호출자를 손으로 잇는다 | 툴 호출 50회, 토큰 폭발 | `explore` 한 번에 정의·호출자·피호출자·파일 맥락 |
| "이 함수 고치면 어디가 깨지나"를 추측한다 | 누락된 테스트 실행 | `affected`가 역방향 폐포(파일+테스트)를 계산 |
| "순환 임포트 있나"를 눈으로 본다 | 리뷰 시간 | `cycles`가 SCC를 찾고 **exit 1** |
| 인덱스가 낡은 채로 리뷰한다 | 틀린 답을 자신 있게 | `status --strict`가 신선도·고아·순환을 검사 |

**핵심 원리**: 이 도구의 주장은 "LLM이 코드를 더 잘 읽는다"가 아니라 **"구조를 다시 유도하는 비용을 0으로 만든다"**이다. 대신 반대급부가 있다(원문 README: 응답이 남기는 검색 context가 오히려 늘어난다). 그래서 출력은 **최소 토큰 포맷**을 기본으로 하고, 전체 JSON은 `--json`으로만 낸다.

### 1.1 지키는 4원칙

1. **결정론** — 같은 입력 → 같은 출력. 정렬 키를 모든 질의에 명시하고, 동점은 `(kind_rank, relpath, lineno)`로 깬다. 타임스탬프·절대경로는 `--json`에서만, 골든 테스트에서는 정규화한다.
2. **오탐보다 미탐을 인정한다** — 간선마다 `confidence`를 달고(`exact`/`inferred`/`heuristic`/`ambiguous`), 확신 없는 이름 매칭은 **간선을 만들지 않고 `unresolved`에 이유와 함께 남긴다**. `affected`는 보수적으로(`ambiguous` 포함) 계산하되 `--exact-only`로 좁힐 수 있다.
3. **fail-closed 상태 점검** — 인덱스가 낡았거나·고아 행이 있거나·FTS가 어긋났으면 `status --strict`는 **통과가 아니라 차단**(exit 1)이다.
4. **조용한 실패 금지** — 파싱 실패한 파일도 `parse_ok=0`으로 **행을 남기고** `status`가 보고한다. 인덱싱에서 빠진 파일은 "없는 파일"이 아니라 "실패한 파일"이다.

---

## 2. 아키텍처

### 2.1 계층

```
                        ┌──────────────────────────────┐
   CLI (argparse)       │ cli.py  →  query.py          │
   MCP (stdio JSON-RPC) │ mcp.py  ─────────────────────┤
                        └──────────────┬───────────────┘
                                       │ 읽기 전용 질의
                        ┌──────────────▼───────────────┐
                        │ explore / cycles / affected  │  ← 그래프 질의층
                        │ status (불변식 검사)          │
                        └──────────────┬───────────────┘
                                       │
                        ┌──────────────▼───────────────┐
                        │ resolve.py  (이름 해석·간선)  │  ← 2단계: 간선 생성
                        └──────────────┬───────────────┘
                                       │ refs(원시 사실)
                        ┌──────────────▼───────────────┐
                        │ extract.py  (ast → 사실)      │  ← 1단계: 사실 추출
                        └──────────────┬───────────────┘
                                       │ bytes / sha256
                        ┌──────────────▼───────────────┐
                        │ scanner.py (경로·해시·모듈명) │
                        └──────────────┬───────────────┘
                                       │
                        ┌──────────────▼───────────────┐
                        │ db.py (SQLite + FTS5 + 트리거)│
                        └──────────────────────────────┘
```

**모듈 의존 방향은 한쪽뿐이다**: `cli/mcp → {query, cycles, affected, status} → resolve → extract → scanner → db → model/util`. 역방향 import 금지(테스트 `T-STYLE-02`가 이 그래프를 검사). `query.py`가 `fts.py`를, `status.py`가 `scanner.py`(신선도 재해시)를 쓰는 것은 같은 방향이다.

### 2.2 왜 2단계(추출/해석)인가

추출은 **파일 국소**하고 해석은 **전역**하다. 이 분리가 없으면:
- 파일 B의 함수를 지웠을 때 A에 있던 `call` 간선이 조용히 사라져 "호출자가 없다"는 거짓말이 된다.
- 파일 B의 내용이 바뀌었을 때 A를 다시 파싱해야 하는데, A의 AST는 그대로다(낭비).

그래서 `refs`(추출된 원시 사실, 파일에 종속)와 `edges`/`unresolved`(해석 결과, 재생성 가능)를 분리한다. **`edges`는 언제든 `refs`에서 다시 만들 수 있는 파생물**이고, `status`가 그 일관성을 검사한다.

### 2.3 실행 흐름

```
init:   root 확인 → .codegraph/ 생성 → 스키마 → 전체 스캔 → 추출 → 해석 → meta
update: 스캔(sha256) → 변경/추가/삭제 diff → 삭제 반영 → 변경분 추출
        → dirty refs 계산 → 해석 → 고아 청소 → meta(세대 증가)
explore/cycles/affected/status: DB 읽기 전용(URI mode=ro) → 질의 → 포맷
mcp-serve: 시작 시 DB 검증 → stdin 루프 → 도구 호출은 질의층 직접
```

---

## 3. 저장소 구조

```
py-codegraph/
├── README.md                  # 3줄 요약 + 설치·명령·MCP 배선
├── .gitignore                 # __pycache__, .codegraph/, *.db
├── docs/
│   ├── PLAN.md                # 이 문서
│   └── ARCHITECTURE.md        # P6에서 확정본(모듈 의존 그래프·실측 흐름)
├── bin/
│   ├── py-codegraph           # POSIX 런처 (python3 -m py_codegraph)
│   └── py-codegraph.cmd       # Windows 런처 (py -3 -m py_codegraph, 실패 시 python)
├── py_codegraph/
│   ├── __init__.py            # __version__, 공개 API (open_index, explore, cycles, affected, status)
│   ├── __main__.py            # python -m py_codegraph
│   ├── model.py               # dataclass: FileRow, Node, Import, Binding, Ref, Edge, Report들
│   ├── errors.py              # CodeGraphError(code, exit_code, detail), UsageError, StateError, EnvError
│   ├── codes.py               # 실패 코드 카탈로그(§14) + 사람용 문구
│   ├── util.py                # 경로 정규화(POSIX), NFC, 결정론 정렬, 토큰 추정, emit()
│   ├── db.py                  # 스키마 DDL, connect(ro/rw), PRAGMA, 마이그레이션, 트리거
│   ├── scanner.py             # 루트 탐색, ignore 규칙, 파일 목록, sha256, encoding, 모듈명
│   ├── indexer.py             # [v2] init/update 흐름(스캔→T1→dirty 스냅샷→T2, §9.3)
│   ├── extract.py             # ast → nodes/imports/bindings/refs
│   ├── resolve.py             # refs → edges/unresolved (규칙 R1~R12)
│   ├── fts.py                 # FTS 질의 빌더·이스케이프·폴백
│   ├── query.py               # explore, status 조회, 공통 포맷터
│   ├── cycles.py              # 반복형 Tarjan SCC + 사이클 분류·출력
│   ├── affected.py            # 역방향 폐포 + 테스트 분류
│   ├── status.py              # 불변식 검사·신선도·--repair
│   ├── mcp.py                 # stdio JSON-RPC 서버
│   └── cli.py                 # argparse, 서브커맨드, 종료 코드 매핑
├── tests/                     # §15 (unittest, assert 금지)
├── evals/
│   ├── corpus/                # 동결 코퍼스 (24파일, 함정 전부 포함)
│   ├── expected/*.json        # 골든 출력
│   └── corpus.sha256          # 코퍼스 동결 매니페스트
├── scripts/
│   ├── bench.py               # 합성 코퍼스 생성 + 시간 측정(중앙값 5회)
│   └── self_demo.sh           # init→update→explore→cycles→affected→status→mcp 왕복
└── reports/                   # bench.md, self-demo.md (P6 실측)
```

**파일 크기 상한**: 라이브러리 모듈 각 500줄 이하(테스트 `T-STYLE-03`). 넘으면 분리한다. 예상 총량: 라이브러리 2,200~2,800줄 + 테스트 2,000줄 내외.

---

## 4. SQLite 스키마 (DDL)

### 4.1 연결 설정

```python
def connect(path, *, readonly=False, timeout_ms=5000):
    uri = f"file:{quote_posix(path)}?mode={'ro' if readonly else 'rwc'}"
    con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                          isolation_level=None)          # autocommit, 트랜잭션은 명시
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = %d" % int(timeout_ms))   # PRAGMA는 파라미터 바인딩 불가
    if not readonly:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA temp_store = MEMORY")
    return con
```

- 쓰기 트랜잭션은 항상 `BEGIN IMMEDIATE`(동시 `update` 2개가 서로를 기다리다 `database is locked`가 나지 않게).
- `busy_timeout` 초과 → `E_DB_LOCKED`(exit 3).
- `readonly` 연결에서는 어떤 `INSERT`도 하지 않는다. `status --repair`만 쓰기 연결을 새로 연다.
- **`quote_posix` 사양** `[v2]`(M-7): 경로 구분자만 `/`로 바꾸고, 그 밖에는 **`?`·`#`·`%` 세 문자만** 퍼센트 인코딩한다(`%` → `%25` 먼저, 이어서 `?` → `%3F`, `#` → `%23`). **드라이브 콜론 `C:`은 인코딩하지 않는다** — Windows URI `file:C:/repo/.codegraph/codegraph.db`가 성립해야 한다. 공백·한글·`&`·`+`·`=`는 그대로 둔다(SQLite URI는 이들을 해석하지 않는다). 순수 문자열 함수로 구현해 Windows 없이 단위 테스트한다(`T-SCAN-09`). 대안 `pathlib.Path(...).as_uri()`는 `:`를 그대로 두지만 디렉터리에 `#`이 있으면 `%23`으로 바꾸고 상대경로에 `file:`을 붙이지 못해 쓰지 않는다.

### 4.2 메타

```sql
CREATE TABLE meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- 필수 키: schema_version=1, engine_version='py-codegraph 0.1.0',
--          root_abspath, root_realpath, created_at, last_full_at, last_update_at,
--          extract_generation, resolve_generation, path_style='posix',
--          fts_tokenizer='unicode61/separators', python_version
```

### 4.3 파일

```sql
CREATE TABLE files (
  id            INTEGER PRIMARY KEY,
  relpath       TEXT NOT NULL UNIQUE,   -- POSIX, 루트 기준: 'pkg/mod.py'
  abspath       TEXT NOT NULL,          -- 발견 당시 OS 경로 (표시·디버그용)
  sha256        TEXT NOT NULL,          -- 파일 바이트 해시 (16진 64자)
  size          INTEGER NOT NULL,
  mtime_ns      INTEGER NOT NULL,
  encoding      TEXT NOT NULL,          -- 'utf-8', 'cp949', 'utf-8-sig' …
  module        TEXT NOT NULL,          -- 'pkg.mod' / '__init__'은 'pkg'
  package       TEXT NOT NULL,          -- 'pkg' / 루트 파일은 ''
  is_package    INTEGER NOT NULL DEFAULT 0,   -- __init__.py
  is_test       INTEGER NOT NULL DEFAULT 0,
  parse_ok      INTEGER NOT NULL,
  parse_error   TEXT,                   -- 'SyntaxError: line 3: ...' (첫 2줄, 500자)
  n_lines       INTEGER,
  indexed_at    TEXT NOT NULL           -- ISO-8601 UTC 'YYYY-MM-DDTHH:MM:SSZ'
);
CREATE INDEX files_module ON files(module);
CREATE INDEX files_package ON files(package);
```

### 4.4 노드

```sql
CREATE TABLE nodes (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  key           TEXT NOT NULL UNIQUE,   -- 'relpath::qualname'  (모듈: 'relpath::<module>')
                                        -- 같은 스코프 동명 중복은 발생 순서로 '#2','#3' 접미(§5.3)
  kind          TEXT NOT NULL CHECK (kind IN
                  ('module','class','function','method','property','global','class_var')),
  name          TEXT NOT NULL,          -- 단순 이름 (모듈: 마지막 점 뒤)
  qualname      TEXT NOT NULL,          -- 파일 안 정규화 이름: 'Cls.m', 'outer.<locals>.inner'
  dotted        TEXT NOT NULL,          -- 임포트 가능 경로: 'pkg.mod.Cls.m' (모듈은 'pkg.mod')
  module        TEXT NOT NULL,
  parent_id     INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
  lineno        INTEGER NOT NULL,
  end_lineno    INTEGER,
  col           INTEGER,
  signature     TEXT,                   -- 'def f(a, b=1, *args, **kw) -> Config' (≤200자)
  returns       TEXT,                   -- 리턴 애노테이션 원문 (해석 힌트 §8 R10)
  params        TEXT,                   -- JSON [[name, annotation_text|null], ...]
  decorators    TEXT,                   -- JSON ['app.route', 'staticmethod']
  bases         TEXT,                   -- JSON ['Base', 'typing.Generic'] (class만)
  keywords      TEXT NOT NULL DEFAULT '', -- FTS 보조: module + decorator/bases/parent 이름 (≤512자)
  doc           TEXT,                   -- docstring 첫 줄 (≤160자, 없으면 NULL)
  is_public     INTEGER NOT NULL DEFAULT 1,   -- 이름이 '_'로 시작하지 않음
  is_async      INTEGER NOT NULL DEFAULT 0,
  is_static     INTEGER NOT NULL DEFAULT 0,
  is_classmethod INTEGER NOT NULL DEFAULT 0,
  is_property   INTEGER NOT NULL DEFAULT 0,
  is_overload   INTEGER NOT NULL DEFAULT 0,
  is_conditional INTEGER NOT NULL DEFAULT 0,  -- if/try/TYPE_CHECKING 블록 안 정의
  is_shadowed   INTEGER NOT NULL DEFAULT 0,   -- 같은 스코프에 동명 정의가 뒤에 있음
  is_test       INTEGER NOT NULL DEFAULT 0,
  n_lines       INTEGER
);
CREATE INDEX nodes_file     ON nodes(file_id);
CREATE INDEX nodes_name     ON nodes(name);
CREATE INDEX nodes_dotted   ON nodes(dotted);
CREATE INDEX nodes_module_q ON nodes(module, qualname);
CREATE INDEX nodes_parent   ON nodes(parent_id);
```

**안정적 id**: `key = relpath + '::' + qualname`. DB `rowid`는 내부용이며 출력에 절대 쓰지 않는다(재인덱싱마다 바뀔 수 있다). 출력·JSON·MCP는 `key`와 `dotted`만 쓴다.

### 4.5 임포트 (모듈 그래프의 원천)

```sql
CREATE TABLE imports (
  id             INTEGER PRIMARY KEY,
  file_id        INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  lineno         INTEGER NOT NULL,
  col            INTEGER,
  kind           TEXT NOT NULL CHECK (kind IN
                   ('import','from','star','dynamic','implicit_package')),
  level          INTEGER NOT NULL DEFAULT 0,   -- 상대 임포트 점 개수: 'from ..pkg import x' = 2
  module         TEXT NOT NULL DEFAULT '',     -- 원문 모듈 문자열 ('' 가능: 'from . import x')
  resolved_module TEXT,                         -- 절대 점 표기 ('pkg.mod')
  names          TEXT NOT NULL DEFAULT '[]',   -- JSON [["x", null], ["y", "z"], ["*", null]]
  is_type_checking INTEGER NOT NULL DEFAULT 0,
  is_guarded     INTEGER NOT NULL DEFAULT 0,   -- [v2] M-4: 실행되지 않음(if False/0·버전 게이트·함수/클래스 안). try는 is_optional만
  is_optional    INTEGER NOT NULL DEFAULT 0,   -- try/except ImportError
  is_literal     INTEGER NOT NULL DEFAULT 1,   -- dynamic만: 문자열 리터럴인가
  is_implicit    INTEGER NOT NULL DEFAULT 0,   -- 부모 패키지 초기화(합성 간선)
  resolution     TEXT NOT NULL,                -- 'module'|'package'|'namespace'|'external'|'unresolved'
  unresolved_code TEXT,                        -- resolution='unresolved'일 때 R_*
  target_file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
  hops           INTEGER NOT NULL DEFAULT 0    -- reexport 체인 추적 깊이
);
CREATE INDEX imports_file   ON imports(file_id);
CREATE INDEX imports_target ON imports(target_file_id);
CREATE INDEX imports_module ON imports(resolved_module);
CREATE INDEX imports_kind   ON imports(kind, is_type_checking);
```

### 4.6 바인딩 (파일 안 이름 → 무엇을 가리키나)

```sql
CREATE TABLE bindings (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  scope         TEXT NOT NULL,          -- '<module>' / 클래스 qualname / **함수 qualname(로컬 바인딩)** [v2] B-4
  name          TEXT NOT NULL,          -- 코드에서 쓰는 이름(별칭 포함)
  kind          TEXT NOT NULL CHECK (kind IN
                  ('def','import_module','import_symbol','star','global','local')),
  target_node_id INTEGER REFERENCES nodes(id) ON DELETE SET NULL,  -- [v2] C-1: 파생 캐시. CASCADE 금지
  target_module TEXT,                   -- 모듈 별칭·외부 심볼일 때
  target_name   TEXT,                   -- 대상 모듈 안 이름
  import_id     INTEGER REFERENCES imports(id) ON DELETE CASCADE,
  lineno        INTEGER,
  is_type_checking INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX bindings_lookup ON bindings(file_id, scope, name);
CREATE INDEX bindings_name   ON bindings(name);
```

**`__init__.py` 재수출**은 여기서 표현된다: `pkg/__init__.py`의 `from .core import Engine` → `bindings(file=pkg/__init__.py, scope='<module>', name='Engine', kind='import_symbol', target_module='pkg.core', target_name='Engine')`. 소비자 `from pkg import Engine`은 이 바인딩을 따라가 실제 노드에 닿는다(§7.4).

**`target_node_id`를 채우는 규칙** `[v2]`(C-1): **같은 파일의 `kind='def'` 바인딩에만 채운다.** cross-file 바인딩(`import_symbol`/`import_module`/`star`)은 `target_module`/`target_name`으로만 해석하고 `target_node_id`는 **NULL**이다. 이유: 증분 `update`의 T1이 `DELETE FROM nodes WHERE file_id=?`를 실행할 때 FK `CASCADE`가 그 노드를 가리키던 **다른 파일의** 재수출 바인딩을 함께 지워버리면, T2는 `edges`/`unresolved`만 재생성하므로 그 바인딩이 영구히 복구되지 않는다(감사 C-1 실측). FK는 `ON DELETE SET NULL`이고, 그래도 cross-file 캐시를 채우지 않는 것이 계약이다. INV-10이 이를 검사하고 `T-INC-11`이 재수출 경유 소비자의 해석 유지를 고정한다.

### 4.7 참조 (추출된 원시 사실)

```sql
CREATE TABLE refs (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  src_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,  -- 감싸는 함수/클래스/모듈
  kind          TEXT NOT NULL CHECK (kind IN ('call','inherit','decorator','reference','annotation')),
  raw           TEXT NOT NULL,          -- 코드에 쓴 그대로: 'self.x', 'a.b.c', 'Thing', 'Generic[T]'
  head          TEXT NOT NULL,          -- 첫 세그먼트: 'self', 'a', 'Thing'
  tail          TEXT NOT NULL DEFAULT '', -- head 이후: 'x', 'b.c', ''
  depth         INTEGER NOT NULL,       -- 점 세그먼트 수: tail 비었으면 1, 'a.b.c'면 3 ('super().x'는 2)
  recv_kind     TEXT NOT NULL CHECK (recv_kind IN
                  ('none','name','self','cls','super','call','subscript','expr')),
  lineno        INTEGER NOT NULL,
  col           INTEGER,
  is_conditional INTEGER NOT NULL DEFAULT 0,
  in_type_checking INTEGER NOT NULL DEFAULT 0,
  flags         TEXT NOT NULL DEFAULT ''   -- [v2] B-5: 'getattr' 등 해석 힌트
);
CREATE INDEX refs_src  ON refs(src_node_id);
CREATE INDEX refs_raw  ON refs(raw);
CREATE INDEX refs_head ON refs(head);
CREATE INDEX refs_tail ON refs(tail);
CREATE INDEX refs_file ON refs(file_id);
```

### 4.8 간선 (해석 결과 — 파생물)

```sql
CREATE TABLE edges (
  id            INTEGER PRIMARY KEY,
  ref_id        INTEGER NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
  src_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  dst_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL CHECK (kind IN ('call','inherit','decorator','reference','annotation')),
  confidence    TEXT NOT NULL CHECK (confidence IN ('exact','inferred','heuristic','ambiguous')),
  via           TEXT NOT NULL,          -- 'local'|'import'|'reexport'|'mro'|'star'|'global'|
                                        -- 'annotation'|'return-annotation'|'getattr'|'namespace-var'
  hops          INTEGER NOT NULL DEFAULT 0,
  lineno        INTEGER NOT NULL
);
CREATE UNIQUE INDEX edges_unique ON edges(ref_id, dst_node_id, kind);
CREATE INDEX edges_dst ON edges(dst_node_id, kind);
CREATE INDEX edges_src ON edges(src_node_id, kind);
```

### 4.9 미해석 (정직한 구멍)

```sql
CREATE TABLE unresolved (
  id        INTEGER PRIMARY KEY,
  ref_id    INTEGER NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
  code      TEXT NOT NULL,          -- §14 R_*
  detail    TEXT,                   -- JSON: 후보 key 목록·모듈명·이유 (≤400자)
  lineno    INTEGER NOT NULL
);
CREATE INDEX unresolved_ref  ON unresolved(ref_id);
CREATE INDEX unresolved_code ON unresolved(code);
```

### 4.10 FTS5

```sql
CREATE VIRTUAL TABLE nodes_fts USING fts5(
  name, qualname, keywords,
  content='nodes', content_rowid='id',
  tokenize="unicode61 remove_diacritics 2 separators '._:'"
);
```

- **외부 콘텐츠 테이블**(`content='nodes'`)이므로 본문 중복 저장이 없다. `nodes`의 `name`·`qualname`·`keywords` 컬럼과 이름이 일치해야 한다(스키마 규칙).
- **토큰화는 실측으로 고정했다**(§21.2-⑩): unicode61은 영숫자 아닌 문자를 기본 분리자로 보므로 `pkg.mod.Cls.m` → `pkg`/`mod`/`cls`/`m`, `load_config` → `load`/`config`이 된다(이 빌드에서 `separators '._:'` 유무의 어휘가 **동일**함을 `fts5vocab`으로 확인 — 옵션은 SQLite 버전 간 동작 고정용).
- ⚠️ 그래서 **이름 하나를 통째로 매칭하려면 따옴표 구문**이 필요하다: `"load_config"`는 인접 토큰 구문으로 매칭되고, 따옴표 없이 던지면 `load` AND `config`로 풀려 다른 심볼이 섞인다. 카멜케이스 내부(`getHTTPResponse`의 `HTTP`)는 토큰이 아니라 MATCH로 안 잡히고 **LIKE 폴백**이 받는다(`T-FTS-11`).
- 동기화는 트리거로 한다(검증 완료: insert/delete/update 모두, `integrity-check`도 통과).

```sql
CREATE TRIGGER nodes_ai AFTER INSERT ON nodes BEGIN
  INSERT INTO nodes_fts(rowid, name, qualname, keywords)
  VALUES (new.id, new.name, new.qualname, new.keywords);
END;
CREATE TRIGGER nodes_ad AFTER DELETE ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, name, qualname, keywords)
  VALUES ('delete', old.id, old.name, old.qualname, old.keywords);
END;
CREATE TRIGGER nodes_au AFTER UPDATE ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, name, qualname, keywords)
  VALUES ('delete', old.id, old.name, old.qualname, old.keywords);
  INSERT INTO nodes_fts(rowid, name, qualname, keywords)
  VALUES (new.id, new.name, new.qualname, new.keywords);
END;
```

**함정**: SQLite의 FK `ON DELETE CASCADE`가 DELETE 트리거를 발화하는지는 빌드/설정에 따라 미묘하다(이 환경 3.46.1에서는 발화함을 확인). 그래서 **삭제 순서를 코드로 고정**한다: ① `DELETE FROM nodes WHERE file_id=?`(트리거 발화) ② `DELETE FROM files WHERE id=?`. 절대 `files` 먼저 지우지 않는다. 그래도 남는 불일치는 `status`의 `S_FTS_MISMATCH`가 잡고, `status --repair`가 `INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')`로 복구한다.

### 4.11 불변식 (status가 검사)

| ID | 불변식 | 위반 코드 |
|---|---|---|
| INV-1 | `files.relpath` 중복 없음 (UNIQUE) | `S_FK_VIOLATION` |
| INV-2 | 모든 `nodes.file_id`가 `files`에 존재 | `S_ORPHAN_ROWS` |
| INV-3 | 모든 `edges.src_node_id`·`dst_node_id`가 `nodes`에 존재 | `S_ORPHAN_ROWS` |
| INV-4 | `edges`가 참조하는 `refs`가 모두 존재 | `S_ORPHAN_ROWS` |
| INV-5 | `imports.target_file_id IS NOT NULL` → 그 파일 존재 | `S_ORPHAN_ROWS` |
| INV-6 | `nodes_fts` 내용 = `nodes` (rank-1 integrity-check) | `S_FTS_MISMATCH` |
| INV-7 | `meta.resolve_generation = meta.extract_generation` | `S_STALE_EDGES` |
| INV-8 | `PRAGMA foreign_key_check` 결과 0행 | `S_FK_VIOLATION` |
| INV-9 | 모든 인덱싱된 파일의 `key` 접두사 = `relpath` | `S_ORPHAN_ROWS` |
| INV-10 | `bindings.target_node_id IS NOT NULL` → `nodes`에 존재 **그리고** 그 바인딩의 `kind = 'def'`·같은 `file_id` | `S_ORPHAN_ROWS` |

검사 SQL은 `status.py`에 상수로 둔다(예: INV-2 `SELECT count(*) FROM nodes n LEFT JOIN files f ON f.id=n.file_id WHERE f.id IS NULL`).

### 4.12 무결성·복구

- `status --repair`(쓰기): 고아 행 삭제 → FTS `rebuild` → `resolve_generation` 동기화 → `VACUUM`(선택, `--vacuum`).
- `init --force`: 디렉터리 안 `.codegraph/codegraph.db*`를 지우고 새로 만든다. **삭제 전에 `meta.root_realpath`를 확인**하고 다른 루트의 DB면 `E_UNSAFE_ROOT`로 거부한다(엉뚱한 인덱스 삭제 방지).

---

## 5. 경로·이름 규칙

### 5.1 경로 (Windows 함정)

| 규칙 | 내용 |
|---|---|
| 저장 표기 | **항상 POSIX 상대경로**. `relpath = PurePosixPath(*rel.parts).as_posix()` |
| 비교 | `os.path.normcase(os.path.realpath(p))`로만. 대소문자 무시 파일시스템(Windows/macOS)에서 `Pkg/Mod.py`와 `pkg/mod.py`를 같은 파일로 본다 |
| 출력 | `relpath`만. 절대경로는 `--json`의 `root`에만 |
| 입력 인자 | `affected`/`explore --file`은 `util.normalize_path()` **한 함수만** 통과시킨다(단일 관문): `\`→`/`, `./` 제거, NFC, 절대경로→루트 기준 상대, 대소문자 비교는 `normcase`. 루트 밖이면 `E_PATH_OUTSIDE_ROOT`(exit 2). 이 관문을 안 거치는 경로 처리를 다른 모듈에 두지 않는다(`T-STYLE-07`). |
| 심볼릭 링크 | 디렉터리는 **절대 따라가지 않는다**(`os.scandir(follow_symlinks=False)`, 루프 원천 차단). 파일 링크는 realpath가 루트 안이면 인덱싱, 밖이면 `W_SYMLINK_ESCAPE`로 건너뛰고 `status`에 개수 표시 |
| 유니코드 | 경로·이름은 NFC로 정규화해 비교·저장(macOS NFD 대응). 원문 표시는 저장값 그대로 |
| 루트 | `--root` > 가장 가까운 상위 `.codegraph/` > `.git/` > cwd. realpath로 확정 |
| DB URI | `quote_posix` 사양은 §4.1. 드라이브 콜론 보존, `?`·`#`·`%`만 인코딩. `T-SCAN-09`가 문자열을 고정 |

### 5.2 모듈명

| 파일 | `module` | `package` | `is_package` |
|---|---|---|---|
| `pkg/__init__.py` | `pkg` | `pkg` | 1 |
| `pkg/mod.py` | `pkg.mod` | `pkg` | 0 |
| `pkg/sub/__init__.py` | `pkg.sub` | `pkg` | 1 |
| `script.py` (루트) | `script` | `` | 0 |
| `pkg/sub/x.py` | `pkg.sub.x` | `pkg.sub` | 0 |

- 디렉터리가 `__init__.py`를 안 가져도 **PEP 420 네임스페이스 패키지**로 취급해 모듈명을 만든다(파일이 있으면 모듈이다). 단 임포트 해석 결과는 `resolution='namespace'`, `target_file_id=NULL`, `unresolved_code='R_NAMESPACE_PACKAGE'`로 남기고 `affected`는 그 지점에서 끊긴다고 보고한다.
- 점이 들어간 디렉터리명·파이썬 식별자 아닌 파일명(예: `my-script.py`)은 모듈명을 만들 수 없다 → `module`을 `relpath` 기반 합성명(`__file__:my-script.py`)으로 두고 `resolution`에서 제외, `status`에 `W_IGNORED_PATH`로 센다.
- `package`는 "이 파일을 담은 패키지"(부모)이고, **상대 임포트의 기준점은 별도**다(§7.2). `__init__.py`는 부모가 아니라 자기 자신이 기준이다 — 둘을 같은 컬럼으로 쓰면 `from .inner`가 한 단계 위로 올라간다.

### 5.3 qualname 규칙

| 위치 | `qualname` | 예 |
|---|---|---|
| 모듈 | `<module>` | `pkg/mod.py::<module>` |
| 최상위 함수 | 이름 | `f` |
| 메서드 | `Cls.m` | `ConfigLoader.load` |
| 중첩 함수 | `outer.<locals>.inner` (PEP 3155와 동일) | `f.<locals>.g` |
| 중첩 클래스 | `Outer.Inner` | |
| 클래스 변수 | `Cls.attr` | |
| 모듈 전역 | 이름 | `DEFAULT_TIMEOUT` |

`key = relpath + '::' + qualname`, `dotted = module + '.' + qualname(모듈 부분 제외, `<locals>` 세그먼트 제거)`. `<locals>`가 있으면 `dotted`에서 그 앞부분까지만 남기고 `is_public=0`으로 둔다(임포트 불가).

**중복 정의**: 같은 스코프에 같은 qualname이 또 나오면(파이썬은 마지막 정의가 이긴다) `key`에 발생 순서 접미를 붙인다 — `pkg/mod.py::f`, `pkg/mod.py::f#2`. 접미는 `lineno` 오름차순으로 결정론적으로 부여하고, `dotted`는 둘 다 같게 둔다(임포트 가능 경로는 하나). `UNIQUE(key)`는 이 규칙으로 항상 만족된다(`T-EXT-07`).

---

## 6. AST 추출 규칙

`extract.py`의 공개 함수:

```python
def extract_file(path_rel: str, source: bytes, module: str, package: str,
                 is_package: bool, is_test: bool) -> ExtractResult
# ExtractResult(nodes, imports, bindings, refs, parse_ok, parse_error, encoding, n_lines)
```

### 6.1 파싱

1. 바이트를 한 번 읽어 `sha256`을 계산하고, **같은 바이트**로 `tokenize.detect_encoding(BytesIO(data).readline)` → `encoding` 확정(PEP 263 쿠키·BOM 반영).
2. `ast.parse(data, filename=relpath)` — 바이트를 그대로 넘겨 인코딩을 ast가 처리하게 한다.
3. 실패 시: `parse_ok=0`, `parse_error=f"{type(e).__name__}: line {e.lineno}: {e.msg}"[:500]`, **모듈 노드 1개만** 만들고(`lineno=1`, `signature=NULL`) 종료. 이 파일을 임포트하는 쪽은 여전히 `exact`로 해석된다(파일은 존재하니까).
4. `RecursionError`/`MemoryError` → `W_AST_RECURSION`, 같은 방식으로 스텁 노드.
5. 파일 크기 > `--max-file-bytes`(기본 2 MiB) → `W_FILE_TOO_LARGE`, 스텁 노드. NUL 바이트 포함 → `W_BINARY`, 스텁 노드.

### 6.2 노드 생성

방문은 **명시적 재귀로 스코프 스택을 들고** 한다(`ast.walk`로 함수 본문을 통째로 훑으면 중첩 함수의 호출이 바깥 함수 소유가 되어 호출 그래프가 오염된다 — 원문 예제 코드의 결함이며 여기서는 금지).

| AST | kind | 비고 |
|---|---|---|
| `Module` | `module` | 항상 1개, `lineno=1` |
| `ClassDef` | `class` | `bases`, `decorators`, `keywords` 기록 |
| `FunctionDef`/`AsyncFunctionDef` (클래스 밖) | `function` | `is_async`, 데코레이터 |
| 같은 것 (클래스 안) | `method` | `staticmethod`/`classmethod` 플래그 |
| 위 + `@property`/`@cached_property` | `property` | |
| 위 + `@typing.overload` | `method`/`function` + `is_overload=1` | 해석 시 후순위 |
| 모듈 레벨 `Assign`/`AnnAssign`/`AugAssign` 대상 `Name` | `global` | 튜플/리스트 언패킹의 모든 `Name` |
| 클래스 바디의 같은 것 | `class_var` | `AnnAssign`이면 `returns`에 애노테이션 |
| `Lambda` | (노드 없음) | 호출은 감싸는 스코프 소유로 기록 |

- `is_conditional=1`: 모듈/클래스 바디에서 `If`(TYPE_CHECKING 포함)·`Try`·`With`·`For` 안에 정의된 경우. `is_guarded` 임포트와 같은 규칙.
- `is_shadowed=1`: 같은 스코프에 같은 이름 정의가 뒤에 또 나오면 **앞의 것들**. 마지막 정의가 바인딩을 이긴다(파이썬 의미론). 둘 다 노드로 남고 `key`는 `#2` 접미로 구분된다(§5.3). FTS로 둘 다 찾히고 `explore`가 `shadowed` 표시를 단다.
- `__all__` 리스트는 `keywords`에 합치고 `bindings(scope='<module>', name='__all__', kind='global')`로 기록. 재수출 판정에 쓴다.
- `doc`: docstring 첫 줄, ≤160자.

### 6.3 임포트 추출

| 구문 | `kind` | `level` | `module` | `names` |
|---|---|---|---|---|
| `import a.b` | `import` | 0 | `a.b` | `[["a.b", null]]` (바인딩 이름 `a`) |
| `import a.b as c` | `import` | 0 | `a.b` | `[["a.b", "c"]]` |
| `import a, b` | `import` ×2 | 0 | | |
| `from a.b import x, y as z` | `from` | 0 | `a.b` | `[["x",null],["y","z"]]` |
| `from . import x` | `from` | 1 | `` | `[["x",null]]` |
| `from .foo import bar` | `from` | 1 | `foo` | |
| `from ..pkg import x` | `from` | 2 | `pkg` | |
| `from a.b import *` | `star` | 0 | `a.b` | `[["*",null]]` |
| `importlib.import_module("a.b")` | `dynamic` | 0 | `a.b` | `[["a.b",null]]`, `is_literal=1` |
| `__import__("a.b", fromlist=["x"])` | `dynamic` | 0 | `a.b` | `[["a.b",null]]` |
| `importlib.import_module(name)` | `dynamic` | 0 | `` | `is_literal=0`, `R_DYNAMIC_IMPORT` |

- `TYPE_CHECKING` 가드: 모듈 스코프에서 `if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` / `if TYPE_CHECKING is True:` / `if TYPE_CHECKING == True:`(그리고 `TYPE_CHECKING`을 `from typing import TYPE_CHECKING`으로 가져온 경우) 안의 임포트는 `is_type_checking=1`. 이름이 `TYPE_CHECKING`이 아니어도 `from typing import TYPE_CHECKING as TC`의 별칭을 인식한다.
- `if False:` / `if 0:` / `if sys.version_info < (3, 0):` 안의 임포트는 `is_guarded=1`(실행되지 않음) — 사이클에서 `is_type_checking`과 같은 등급으로 제외.
- **`is_guarded`의 정의** `[v2]`(M-4): "실행되지 않음"만 가리킨다. `if False`/`if 0`/버전 게이트/함수·클래스 내부가 여기 속하고, **`try`·`with`·`for`는 아니다**(모듈 레벨에서 실행된다). DDL 주석의 "if/try/with/함수 안"은 폐기.
- **`try` 임포트** `[v2]`(M-4): `try: import x` + `except ImportError:`(또는 `ModuleNotFoundError`, `Exception`) → `is_optional=1`만 세우고 `is_guarded=0`. 런타임 간선이므로 **사이클·affected에 포함**한다(`T-CYC-09`).
- 함수/클래스 안의 임포트는 `is_guarded=1` + `imports.file_id`는 파일, 소유 노드는 `bindings.scope`로 표현. 모듈 그래프(사이클)에서는 **제외**한다(호출 시점 실행이라 정적 순환 판정에 부적합).
- 임포트 바인딩: `import a.b` → 바인딩 `a`→module `a`; `import a.b as c` → `c`→`a.b`; `from a.b import x` → `x`→(`a.b`, `x`); `from a.b import *` → `bindings(kind='star', target_module='a.b')`.

### 6.4 호출·상속·데코레이터 참조

`ast.Call`마다 `ref(kind='call')` 하나. `func` 모양별 기록:

| `func` 모양 | `raw` | `head` | `tail` | `recv_kind` |
|---|---|---|---|---|
| `foo()` | `foo` | `foo` | `` | `none` |
| `self.x()` | `self.x` | `self` | `x` | `self` |
| `cls.x()` | `cls.x` | `cls` | `x` | `cls` |
| `super().x()` | `super().x` | `super` | `x` | `super` |
| `mod.func()` | `mod.func` | `mod` | `func` | `name` (mod가 임포트 별칭) |
| `obj.a.b()` | `obj.a.b` | `obj` | `a.b` | `name` |
| `f().g()` | `f().g` | `f()` | `g` | `call` (안쪽 `f()`도 별도 ref) |
| `a[0].m()` | `a[0].m` | `a[0]` | `m` | `subscript` |
| `(a or b).m()` | — | — | — | `expr` (해석 안 함, `R_DYNAMIC_RECEIVER`) |
| `getattr(o,"m")()` | `o.m` | `o` | `m` | `name` + `via='getattr'` (리터럴일 때만) |

- 최대 체인 깊이 `MAX_CHAIN = 3` 세그먼트. 넘으면 `R_CHAIN_TOO_DEEP`.
- `raw`는 `ast.unparse`로 만들지 않고 **노드에서 직접 조립**한다(버전별 공백 차이로 골든 테스트가 흔들리지 않게). 조립 불가한 모양은 `expr`로 기록.
- 감싸는 스코프: 가장 안쪽의 `FunctionDef`/`AsyncFunctionDef`/`ClassDef`/`Module`. 중첩 함수로 들어갈 때 새 스코프를 push한다.
- 데코레이터: `@dec` 각각 `ref(kind='decorator', raw=...)`. `@app.route("/x")`는 호출이지만 데코레이터 참조로 기록하고 **call로 중복 기록하지 않는다**.
- 상속: `class C(A, B, metaclass=M, **kw)` → `ref(kind='inherit')` ×(A, B). `Generic[T]`/`Protocol[T]`/`Base[int]` 같은 `Subscript`는 밑의 이름(`Generic`/`Protocol`/`Base`)으로 언랩. `metaclass=`와 `**kw`는 `nodes.keywords`에만.
- 애노테이션은 §6.4.2의 `annotation` 참조로 만든다(문자열 주석 포함).

#### 6.4.1 값 참조 — 콜백·레지스트리 `[v1.1]`

호출만 잡으면 **콜백 등록·전달**이 그래프에서 사라진다(`handlers = {"x": handler}`, `map(parse, rows)`, `sorted(key=by_name)`, `registry.append(fn)`). `affected`에 이 경로가 빠지면 "테스트를 하나도 못 찾는" 최악의 미탐이 된다. 그래서 **콜백 위치**에서 이름/속성 참조를 `ref(kind='reference')`로 기록한다.

기록하는 위치(화이트리스트 — 모든 이름 읽기를 잡으면 폭발하므로 제한):

| 위치 | 예 |
|---|---|
| 호출 인자 | `map(parse, rows)`, `sorted(xs, key=by_name)`, `register(handler)` |
| 컬렉션 리터럴의 원소/값 | `[a, b]`, `(a, b)`, `{a, b}`, `{"k": v}`, `{"k": v, **d}` |
| `return` 값 | `return parse` |
| 대입 우변(단일 이름/속성일 때) | `cb = handler`, `self.cb = handler` |
| 키워드 인자 값 | `f(callback=handler)` |

- `recv_kind`는 호출과 같은 규칙(`none`/`name`/`self`/`cls`/`super`/`subscript`/`expr`).
- `lambda`는 참조로 만들지 않는다(익명 — 대상이 없다). `lambda: parse()` 안의 호출은 **lambda를 감싸는 스코프**의 call 참조로 남는다(현재 스코프 유지, 새 노드 없음).
- 해석 후 **함수/메서드/클래스 노드에 닿은 참조만** `edges(kind='reference')`로 승격하고, 변수(`global`/`class_var`)·파라미터에 닿은 것은 버린다(`T-RES-22`). 이 필터가 없으면 모든 대입이 간선이 된다.

#### 6.4.2 애노테이션 `[v1.1]`

| 위치 | 기록 |
|---|---|
| 파라미터 애노테이션 | `def f(a: Config, b: list[Row])` → `Config`, `Row` |
| 리턴 애노테이션 | `-> Config` |
| 변수 애노테이션 | `x: Config`, `self.cfg: Config` |
| 문자열 주석 | `a: "Config"`, `-> "pkg.mod.Config"`, `# type: Config` |

- `Subscript`(`list[Row]`, `Optional[X]`, `dict[str, X]`)는 **안쪽 이름 전부**를 각각 참조로(깊이 3까지). - **문자열도 표현식과 같은 walker로 처리한다** `[v2]`(M-3): 문자열 리터럴은 `ast.parse(text, mode='eval')`로 파싱한 뒤 **표현식 애노테이션과 같은 walker**에 넣는다 — `Subscript` 재귀 언랩, `BinOp(|)` 좌우, `Constant` 문자열 재귀, `Name`/`Attribute` 채택. "`Name`/`Attribute`면 채택, 아니면 버린다"는 v1.1 규칙은 **폐기**(`from __future__ import annotations` 프로젝트에서 `list[Row]`가 통째로 사라지던 버그). `T-EXT-17`이 `"list[Row]"`, `"Row | None"`, `"dict[str, 'X']"`를 고정한다.
- 애노테이션 참조는 `raw`/`head`/`tail` 규칙이 동일하지만 `recv_kind='none'`으로 둔다(점 표기는 R7).
- 해석 결과는 `edges(kind='annotation')`, `confidence`는 해석 규칙 그대로. **`explore`의 `callers`/`callees`에는 넣지 않고 `types:`로 분리**(호출자가 아니다), `affected`에는 기본 포함(`--runtime-only`에서 제외).
- 근거: `TYPE_CHECKING` 가드 안의 임포트는 런타임에 실행되지 않지만, 그 타입을 쓰는 **다른 파일**은 여전히 그 이름에 의존한다(타입 검사·리팩터링 시 깨짐). 두 사실을 섮으면 안 된다.

### 6.5 테스트 파일 판정

```python
def is_test_path(relpath: str) -> bool:
    parts = relpath.split('/')
    if any(p in ('tests', 'test') for p in parts[:-1]): return True
    base = parts[-1]
    return base == 'conftest.py' or base.startswith('test_') and base.endswith('.py') \
        or base.endswith('_test.py')
```

`files.is_test`와 `nodes.is_test`를 같은 값으로 채운다(질의 편의). `affected --tests-only`가 이 플래그를 쓴다.

### 6.6 로컬 바인딩·섀도잉 `[v1.1]`

**실측(§21.2-③)**: `def parse()`가 모듈에 있고 메서드가 `def use(self, parse)`면 `parse()`는 **파라미터**를 부른다. 또 메서드 안 맨 `parse()`는 **클래스 속성이 아니라 모듈 함수**를 부른다(클래스 바디는 중첩 스코프가 아니다). 이 둘을 구분하지 않으면 `affected`에 전혀 틀린 호출자가 붙는다.

그래서 추출 단계에서 **지역 바인딩**을 `bindings(scope=<함수 qualname>, kind='local')`로 기록한다:

| 바인딩 출처 | 비고 |
|---|---|
| 파라미터·`*args`·`**kw`·keyword-only·positional-only | 가장 중요 |
| 대입 대상(`x = ...`, `x: T = ...`, `x += ...`) | 튜플/리스트 언패킹 포함 |
| `for` 대상, 컴프리헨션 대상 | |
| `with ... as x`, `except ... as x` | |
| 월러스 `(x := ...)` | |
| `global x` / `nonlocal x` 선언 | 해당 이름은 로컬이 **아님**으로 표시 |

- **중첩 `def`/`class`는 `local`로 기록하지 않는다** — 그것은 노드이고 R1이 먼저 처리한다. 둘 다 기록하면 R0이 R1을 가려 중첩 함수 호출이 사라진다(R0/R1 순서 계약).

- `bindings`에 이름만 필요하므로 `target_node_id`는 NULL로 두고 `lineno`만 기록한다(용량 최소).
- 해석은 **가장 안쪽 스코프부터 바깥으로** `kind='local'` 바인딩을 확인한다. 하나라도 있으면 그 이름은 **로컬** → 간선 없이 `R_SHADOWED_LOCAL`(중첩 `def`는 §6.6에 따라 local로 기록하지 않으므로 R1이 먼저 잡는다).
- 스코프 사슬에는 **클래스 바디를 넣지 않는다**(파이썬 의미론). 클래스 속성은 `self.x`/`Cls.x`로만 접근된다.
- 모듈 스코프의 `global` 선언·모듈 레벨 대입은 로컬이 아니라 `R2` 대상이다.

---

## 7. 임포트 해석 규칙

`resolve.py`의 단계 R-Import. 결과는 `imports.resolved_module`/`resolution`/`target_file_id`/`hops`.

### 7.1 절대 임포트

1. `module`을 점으로 쪼개 **가장 긴 접두사부터** `files.module`과 대조한다(파일: `pkg/mod.py` → `module='pkg.mod'`).
2. 일치하는 파일이 있으면 `resolution='module'`, `target_file_id` 설정, `hops=0`.
3. `pkg`(패키지)로만 일치하고 `pkg/__init__.py`가 있으면 `resolution='package'`, `target_file_id=init 파일`.
4. 디렉터리만 있고 `__init__.py`가 없으면 `resolution='namespace'`.
5. 아무것도 없으면 `resolution='external'`, `R_EXTERNAL_MODULE` (예: `requests`, `os`). **오류가 아니다** — 표준 라이브러리와 서드파티가 정상적으로 여기 떨어진다.

### 7.2 상대 임포트 (`from ..pkg import x`)

```
base_package = files.module if files.is_package else files.package
# __init__.py는 자기 자신이 패키지 기준점이다:
#   'pkg/sub/__init__.py' → base='pkg.sub'  → from .inner = pkg.sub.inner
#   'pkg/sub/mod.py'     → base='pkg.sub'
if level == 0:  절대 임포트로 처리
else:
    parts = base_package.split('.') if base_package else []
    up = level - 1                            # 'from .' → 0, 'from ..' → 1
    if up > len(parts):  R_RELATIVE_BEYOND_ROOT
    anchor = '.'.join(parts[:len(parts)-up])  # '' 가능
    target = anchor + ('.' + module if module else '')
```

- **`__init__.py`의 기준점이 다르다** `[v1.1]`(실측 §21.2-⑨): `pkg/sub/__init__.py`의 `from .inner import X`는 `pkg.sub.inner`이고 `from ..top import Y`는 `pkg.top`이다. `files.package`(=`pkg`)를 쓰면 `pkg.inner`라는 **없는 모듈**이 된다. 그래서 기준은 `module`(패키지 파일) / `package`(일반 파일)로 분기한다. `T-IMP-17`.

- `from . import x`: `module=''`, `target = anchor`. `x`는 `anchor` 패키지의 속성/하위 모듈 → ① **`files.module = anchor + '.' + x`인 파일이 있으면 그것**(패키지 포함 — `anchor/x/__init__.py`의 `module='anchor.x'`도 잡힌다) `[v2]`(M-2), ② `anchor/__init__.py`의 바인딩에 `x`가 있으면 그것, ③ 둘 다 없으면 `R_UNKNOWN_NAME`. **파일 존재(`anchor/x.py`)가 아니라 `files.module` 조회**여야 디렉터리 패키지가 빠지지 않는다(`T-IMP-18`).
  **패키지 자신을 가리키는 경우는 없다**(실측 ⑦): `r/__init__.py`의 `from . import util`은 `r.util`이고, `q/__init__.py`가 `Engine`을 재수출하면 `q/use.py`의 `from . import Engine`은 **클래스 Engine**이다. 그래서 `r` ↔ `r.renamed` 같은 거짓 순환이 생기지 않는다(`T-CYC-03`, `T-IMP-02`).
- `from ..pkg import x` (level=2, `pkg/sub/mod.py`): `up=1`, `anchor='pkg'`, `target='pkg.pkg'` → 없으면 `R_UNKNOWN_NAME`. (이 흔한 오해를 테스트 `T-RES-03`이 고정한다.)
- `level`이 패키지 깊이를 넘으면 `R_RELATIVE_BEYOND_ROOT`(exit에 영향 없음, `status`에 카운트).
- `pkg/__init__.py`에서의 `from . import sub`는 정상이며, `sub`가 **디렉터리 패키지**여도 `resolution='module'`·`target_file_id=pkg/sub/__init__.py`다(M-2).
- **루트 스크립트(`package=''`)의 상대 임포트** `[v2]`(B-8): `up(0) > len([])(0)`이 거짓이라 `R_RELATIVE_BEYOND_ROOT`가 아니게 된다. `parts`가 비었고 `level > 0`이면 `R_RELATIVE_NO_PACKAGE`(런타임은 `ImportError: no known parent package`).

### 7.3 `__init__.py` 재수출 (reexport)

`from pkg import Thing` 해석 순서:

1. `pkg`가 **모듈 파일**(`pkg.py`)이면 그 모듈의 최상위 노드 `Thing`.
2. `pkg`가 **패키지**면 `pkg/__init__.py`의 바인딩 `Thing`:
   - `kind='def'` → 그 노드 (`via='reexport'`, `hops=0`)
   - `kind='import_symbol'` → 대상 모듈의 `target_name` 노드 → 없으면 그 모듈의 `__init__.py` 바인딩을 다시 따라간다(`hops+1`).
   - `kind='import_module'` → `Thing`은 하위 모듈이다 → `pkg/Thing.py` 파일의 모듈 노드.
   - `kind='star'` → 그 모듈의 공개(`__all__` 있으면 그것, 없으면 `_` 아닌 것) 최상위 노드 (`via='star'`, confidence `inferred`).
3. **체인 상한 4홉**, 방문 집합으로 순환 차단. 상한 초과 → `R_REEXPORT_LOOP`(detail에 경로).
4. `__all__`에 없는 이름을 `from pkg import x`로 가져오면(파이썬은 허용) ①~②를 그대로 시도하고, 실패하면 `R_UNKNOWN_NAME`.

### 7.4 별칭 전파

`bindings`가 별칭을 담으므로, `import pkg.core.engine as E` 뒤의 `E.run()`은 `raw='E.run'`, `head='E'` → 바인딩 `E`→module `pkg.core.engine` → `tail='run'`을 그 모듈의 최상위 노드에서 찾는다.

`pkg.core.engine`처럼 **모듈 경로를 직접 쓴 호출**(`pkg.core.engine.run()`)은 **최장 접두사 바인딩**으로 푼다: `head='pkg'` 바인딩이 module `pkg`이고 `tail='core.engine.run'`이면, `pkg.core.engine`까지 파일로 해석한 뒤 `run`을 찾는다(§8 R7).

### 7.5 TYPE_CHECKING

- `is_type_checking=1` 임포트: **`binding.is_type_checking=1`로 전파**하고, 해석은 정상 수행한다(타입 애노테이션 해석에 쓰이므로). 다만 모듈 그래프에서 **런타임 간선이 아니다**:
  - `cycles` 기본 제외, `--include-type-checking`으로 포함.
  - `affected` 기본 포함(수정 시 타입만 참조해도 mypy/테스트가 깨진다), `--runtime-only`로 제외.
- `if TYPE_CHECKING: import pkg.b` + `pkg/b.py: import pkg.a` 같은 조합은 **런타임 순환이 아니다.** 이것이 이 도구가 반드시 구분해야 하는 대표 사례다(`T-CYC-04`).

### 7.6 동적 임포트

- 문자열 리터럴 인자(`importlib.import_module("a.b")`, `__import__("a.b")`, `importlib.util.spec_from_file_location`은 경로라 제외) → `kind='dynamic'`, `is_literal=1`, 일반 임포트와 동일하게 해석.
- **상대 동적 임포트** `[v1.1]`: `import_module(".util", __package__)`(실측 ⑤) → 첫 인자가 점으로 시작하면 두 번째 인자를 기준 패키지로 보고 §7.2와 같은 `anchor` 계산으로 해석한다. 두 번째 인자 허용값: `__package__`, `__name__`(모듈이면 상위 패키지로 계산), 문자열 리터럴. `import_module(".util")`(기준 없음) → 현재 파일의 `package` 기준으로 근사하고 `confidence='inferred'`, `via='dynamic-relative'`로 표시.
- 비리터럴 → `kind='dynamic'`, `is_literal=0`, `resolution='unresolved'`, `R_DYNAMIC_IMPORT`.
- `dynamic`은 기본적으로 사이클에서 **제외**(`--include-dynamic`으로 포함), `affected`에서는 **포함**(보수적).
- `from __future__ import annotations`는 애노테이션 평가만 지연시킬 뿐 **임포트 문은 그대로 실행한다**(실측 ⑥). 따라서 이 지시문은 임포트 간선·사이클에 **아무 영향을 주지 않는다** — 타입 전용으로 보려면 `TYPE_CHECKING` 가드가 필요하다는 사실을 문서·출력에 명시한다.
- `importlib.reload`·`__import__` 반환값 체이닝은 해석하지 않는다(범위 밖, `R_DYNAMIC_IMPORT`).

### 7.7 순환 임포트 모듈 그래프

`cycles.py`의 입력 그래프:

```
정점 = files (parse_ok 무관, 모든 .py)
간선 = imports WHERE resolution IN ('module','package')
                       AND is_implicit = 0
                       AND kind <> 'dynamic'                  (— --include-dynamic)
                       AND is_type_checking = 0               (— --include-type-checking)
                       AND (is_guarded = 0)                   (M-4: 함수 내부·if False 임포트만 제외 — try는 is_optional만 세우므로 포함)
       방향: file_id → target_file_id
```

- `is_optional`(try/except ImportError) 임포트는 **포함**한다 — 런타임에 실행되는 간선이다(`T-CYC-09`: try/except 순환이면 exit 1).

- **부모 패키지 초기화 간선**(`a/b.py`가 `a/__init__.py`를 먼저 실행)은 `kind='implicit_package', is_implicit=1`로 따로 저장하고 기본 그래프에서 제외한다. 이유: 모든 패키지가 2-사이클이 되어 `cycles`가 쓸모없어진다. `--include-implicit-package`로 켤 수 있다.
- **자기 모듈 임포트는 순환이 아니다** `[v1.1]`(실측 ①): `a/__init__.py` 안의 `import a`, 또는 자기 바인딩을 가리키는 `from . import X`는 자기 간선 `A → A`를 만들지만 **사이클 판정에서 제외**하고 `self_imports` 목록에만 남긴다(파이썬에서 합법이고 순서 위험이 없다). `T-CYC-02`.

---

## 8. 심볼 해석 규칙 (R1~R12)

`resolve.py`: `def resolve_all(con, *, full=False, dirty_files=None) -> ResolveReport`.
메모리 맵을 한 번 만들고 참조마다 SQL을 때리지 않는다.

```python
Index = {
  'by_file_name': {(relpath, name): [Node]},
  'by_name': {name: [Node]},
  'by_dotted': {dotted: [Node]},
  'module_file': {module: FileRow},
  'package_init': {package: FileRow},
  'bindings': {(file_id, scope, name): [Binding]},
  'class_methods': {(class_key, name): [Node]},
  'bases': {class_key: [base_raw]},
}
```

노드 200만 개를 넘으면(`--resolve-limit`) 파일별 지연 조회로 전환하고 `status`에 `W_RESOLVE_DEGRADED`를 남긴다(성능 목표 미달 시의 안전판).

### 8.1 순서 (결정론 — 위에서 아래로 첫 성공이 이긴다)

**R0이 가장 먼저다**: 참조의 스코프 사슬(자기 함수 → 바깥 함수들, **클래스 바디 제외**)에서 같은 이름의 `bindings(kind='local')`가 있으면 그 이름은 지역 이름이다 → 간선을 만들지 않고 `R_SHADOWED_LOCAL`. 이 규칙이 없으면 `def use(self, parse): parse()` 같은 코드가 모듈 전역 `parse`를 호출자로 끌어온다(실측 ③).

| ID | 상황 | 규칙 | 결과 confidence / via |
|---|---|---|---|
| R0 | 스코프 사슬에 `kind='local'` 바인딩이 있음 | 간선 없음 | `—` / `R_SHADOWED_LOCAL` |
| R1 | 호출이 **감싸는 스코프 안의 중첩 정의**와 이름이 같다 | 그 노드 | `exact` / `local` |
| R2 | 같은 파일 **모듈 스코프 바인딩**(`def`, `global`)이 이름과 같다 | 그 노드(동명 다중이면 `is_shadowed=0`인 마지막) | `exact` / `local` |
| R3 | 바인딩 `import_symbol` | 대상 모듈의 `target_name` → 없으면 `__init__` 재수출 체인(§7.3) | `exact` / `import` 또는 `reexport` |
| R4 | 바인딩 `import_module` + `tail` 있음 | 대상 모듈의 최상위 노드 `tail` | `exact` / `import` |
| R5 | 바인딩 `star` | 그 모듈의 공개 최상위 노드 중 이름 일치(1개면 exact, 여러 개면 ambiguous) | `inferred` / `star` |
| R6 | 이름이 **내장 함수/상수** | 간선 없음 | `—` / `R_BUILTIN` |
| R7 | **점 표기 최장 접두사**: `head`가 모듈 별칭이고 `tail`이 `a.b.c` | 접두사 중 파일로 해석되는 최장 모듈을 찾고 나머지를 그 모듈 안에서 | `exact` / `import` |
| R8 | `recv_kind in ('self','cls','super')` | 클래스 MRO 탐색(아래 8.2) | `exact` / `mro` |
| R9 | `recv_kind='name'`이고 `head`가 **지역 변수/파라미터**(바인딩·정의 어디에도 없음) | 애노테이션이 내부 클래스를 가리키면 그 클래스의 메서드 | `inferred` / `annotation` |
| R10 | `recv_kind='call'` (`f().g()`) | 안쪽 호출이 리턴 애노테이션으로 내부 클래스를 가리키면 그 메서드 | `inferred` / `return-annotation` |
| R11 | 이름이 **모듈 최상위**에서 유일하게 정의됨(클래스/메서드 속성 제외, 파일·패키지 근거 없음) | 그 노드 | `heuristic` / `global` |
| R12 | 이름이 여러 파일에 정의됨 | 아래 8.3 동점 처리 | `heuristic`/`ambiguous` |
| — | 위 어디에도 안 걸림 | 간선 없음 | `R_UNKNOWN_NAME` |

**규칙 R9가 "동적 호출 오탐"의 핵심 방어선이다**: `obj.build()`에서 `build`가 저장소에 40개 있어도, `obj`의 애노테이션이 없으면 **간선을 만들지 않는다**. grep식 이름 매칭은 `affected`의 신뢰를 파괴하므로 금지한다. `R11`은 "전역 유일"이라는 증거가 있을 때만 허용하고 `heuristic`으로 표시한다.

**클래스 스코프는 이름 해석 스코프가 아니다**(실측 ⑧): 메서드 안의 맨 `build()`는 `Cls.build`가 아니라 (R0 통과 후) **모듈 전역**이다. 클래스 속성은 `self.build()`/`Cls.build()`로만 잡힌다. `T-RES-23`.

### 8.2 MRO 탐색 (self/cls/super)

- 클래스 `C`의 베이스 목록을 **선언 순서 BFS**로 훑는다(진짜 C3 MRO가 아니다 — 문서화된 한계). 방문 집합으로 다이아몬드·순환 상속을 차단, 깊이 상한 8.
- `self.x()`: `C` 자신 → 베이스들. `super().x()`: 베이스들부터. `cls.x()`: `C`(클래스메서드 포함).
- 찾은 메서드가 `is_overload=1`뿐이면 구현 본문이 없으므로 `exact`로 인정하되 `via='mro-overload'`. 구현이 함께 있으면 구현을 고른다.
- 못 찾고 클래스에 `__getattr__`/`__getattribute__` 정의가 있으면 `R_DYNAMIC_GETATTR`.

### 8.3 동점 처리 (결정론)

후보가 여럿일 때:

1. 같은 파일 → (이미 R2에서 소진)
2. 같은 패키지(`package` 동일) 후보만 남긴다.
3. 그래도 여럿이면 **모두 간선으로 만들되** `confidence='ambiguous'`, `via='global'`. 후보 상한 8개(초과분은 `R_AMBIGUOUS_NAME` detail에 개수만).
4. 정렬: `(kind_rank, relpath, lineno)` — kind_rank는 `class=0, function=1, method=2, global=3`. **이 순서가 출력의 결정론을 만든다.**

테스트 하나가 "같은 이름 함수 3개 + 같은 패키지 1개" 케이스에서 항상 같은 결과를 내는지 고정한다(`T-RES-08`).

### 8.4 상속·데코레이터

- 상속 참조는 R1~R7로 해석(클래스 이름 케이스). 외부 베이스(`Exception`, `Protocol`)는 `R_EXTERNAL_SYMBOL`로 남기고 `explore`는 베이스 이름을 그대로 보여준다(간선 없음).
- 데코레이터는 R1~R7로 해석. `@app.route`처럼 `head`가 지역 객체면 `R_DYNAMIC_RECEIVER`이며, 이것은 **정상**이다(프레임워크 등록은 정적 그래프 밖).

### 8.5 리턴 타입 추론의 경계

- R9/R10은 **애노테이션이 있을 때만** 동작한다. 추론(대입문으로 타입 알아내기)은 하지 않는다. 이유: 오탐 비용 > 미탐 비용, 그리고 구현 복잡도가 이 도구의 범위를 넘는다. `unresolved`에 `R_DYNAMIC_RECEIVER`로 남겨 **에이전트가 "여긴 그래프로 못 잇는다"를 알 수 있게** 한다.

---

## 9. 증분 갱신

### 9.1 스캔

```python
def scan(root, cfg) -> list[ScannedFile]   # relpath 정렬, 결정론
```

- `os.scandir` 재귀, 디렉터리 심볼릭 링크 미추적.
- 기본 제외 디렉터리: `.git`, `.hg`, `.svn`, `.codegraph`, `__pycache__`, `.venv`, `venv`, `env`, `.tox`, `.nox`, `node_modules`, `build`, `dist`, `site-packages`, `.mypy_cache`, `.pytest_cache`, `.ruff_cache`, `.idea`, `.vscode`.
- `.codegraphignore`(있으면): 한 줄에 하나, `#` 주석, `dir/` 접미사는 디렉터리, `*`/`?`는 `fnmatch`. **루트 밖으로 나가는 패턴(`..`)은 무시하고 경고**(경로 탈출 방지).
- `--exclude GLOB`(반복) 추가, `--include-tests/--no-tests`(기본 포함).
- 각 파일: `size`, `mtime_ns`, `sha256`(항상 계산). `--fast`면 `(size, mtime_ns)`가 같을 때 해시 생략(문서화된 위험: git checkout이 mtime을 보존하면 놓친다).

### 9.2 변경 판정

```
added   = 스캔에 있고 files에 없음
deleted = files에 있고 스캔에 없음
changed = 둘 다 있고 sha256 다름
same    = sha256 같음 (mtime만 갱신)
```

### 9.3 적용 순서 (트랜잭션 경계 포함)

```
T1 (BEGIN IMMEDIATE → COMMIT)
  0. [v2] M-1: 스켄 직후·T1 **이전**에 dirty 근거를 스냅샷한다(§9.4): 삭제 파일의 인바운드 간선 src file_id,
     삭제/변경 모듈을 가리키는 imports.file_id, 구 심볼 이름과 일치하는 refs.file_id.
     T1이 노드를 지우면 "가리키던" 관계가 사라지므로 여기서만 잡을 수 있다.
  1. deleted: 각 파일에 대해
       DELETE FROM nodes WHERE file_id=?      -- 트리거로 FTS 동기 삭제
       DELETE FROM files WHERE id=?            -- imports/bindings/refs는 CASCADE
  2. changed/added: 각 파일에 대해
       DELETE FROM nodes WHERE file_id=?      -- 기존 간선·참조·바인딩 정리
       DELETE FROM imports WHERE file_id=?
       DELETE FROM bindings WHERE file_id=?
       UPDATE files SET ... WHERE relpath=?;  -- [v2] B-10: 없을 때만 INSERT(files.id 유지)
       extract_file → nodes/imports/bindings/refs 일괄 삽입(executemany)
  3. meta.extract_generation += 1 (커밋 시)
T2 (BEGIN IMMEDIATE → COMMIT)
  4. dirty 파일 집합 확정(9.4의 스냅샷 ∪ 신규 계산)
  5. dirty refs의 edges/unresolved 삭제
  6. resolve_all(dirty_files=dirty) → edges/unresolved 삽입
  7. 고아 청소(9.5)
  8. meta.resolve_generation = meta.extract_generation
  9. meta.last_update_at
```

- T1과 T2 사이에 프로세스가 죽으면 `extract_generation > resolve_generation`이 남고, 다음 `update`/`status`가 `S_STALE_EDGES`로 감지해 **T2만 다시** 한다. 별도 저널이 필요 없다.
- 파일 단위로 부분 실패해도 그 파일은 `parse_ok=0` 행으로 남으므로 인덱스가 "그 파일 없음"으로 거짓말하지 않는다.
- `--no-prune`: 삭제된 파일을 인덱스에서 지우지 않고 `S_MISSING_FILES`로 남긴다(수정 중인 워크트리에서 파일이 잠시 사라진 경우 보호). 기본은 prune on.
- `--resolve-all`: §9.4의 dirty 집합 계산을 건너뛰고 모든 `refs`를 다시 해석한다(안전판, 큰 저장소에서 느림).
- `update`는 **멱등**하다: 같은 트리에서 두 번 돌리면 두 번째는 `added=changed=deleted=0`, `edges`·`nodes` 개수 불변(`T-INC-02`가 고정).

### 9.4 dirty 집합 (간선 재계산 범위)

```
dirty = changed ∪ added
      ∪ deleted_inbound_snapshot   -- [v2] M-1: T1 이전에 삭제 파일의 인바운드 간선에서 모은 src file
      ∪ deleted_importers           -- [v2] 삭제/변경된 모듈을 가리키던 imports.file_id (이름 기반)
      ∪ importers(changed_modules, 1-hop)          -- 임포트한 쪽은 해석이 달라질 수 있다
      ∪ reexport_dependents(changed_modules, 4-hop) -- __init__ 재수출 체인
      ∪ files_having_ref_name(changed_symbol_names) -- [v2] refs.raw/head 일치(정상 해석되어 간선만 있던 것 포함)
      ∪ files_having_unresolved(raw_name ∈ changed_symbol_names)
```

- **순서가 계약이다** `[v2]`(M-1): `deleted_inbound_snapshot`·`deleted_importers`·`files_having_ref_name`은 **T1 이전**(스캔 직후)에 계산한다. T1이 `DELETE FROM nodes`를 실행한 뒤에는 간선이 이미 CASCADE로 사라져 "가리키던 파일"을 찾을 수 없고, `unresolved`만 보면 이전에 정상 해석되던 참조(간선만 있던 것)를 놓쳐 `S_UNRESOLVED_GAP`이 된다. `T-INC-04`가 "정의 파일만 바꾼 뒤 호출자 파일이 재해석됨"을 고정한다.

- `changed_modules` = 바뀐 파일들의 `module` + 그 패키지들의 `__init__` 모듈.
- `changed_symbol_names` = T1 전후 노드 이름의 대칭차(삭제/추가된 이름).
- `--resolve-all`이면 전체 `refs`를 다시 해석(안전판, 큰 저장소에서 느림).

### 9.5 고아 청소 (삭제 함정)

`edges`/`unresolved`는 `refs`에 CASCADE, `refs`는 `files`에 CASCADE지만, **해석 결과가 다른 파일의 노드를 가리키던 경우**는 CASCADE로 지워지지 않고 남거나(노드가 살아있는 경우) 반대로 대상이 사라져 `dst_node_id`가 깨질 수 있다. 그래서 T2 끝에서 항상:

```sql
DELETE FROM edges WHERE dst_node_id NOT IN (SELECT id FROM nodes);
DELETE FROM edges WHERE src_node_id NOT IN (SELECT id FROM nodes);
DELETE FROM edges WHERE ref_id NOT IN (SELECT id FROM refs);
DELETE FROM unresolved WHERE ref_id NOT IN (SELECT id FROM refs);
DELETE FROM imports WHERE target_file_id IS NOT NULL
  AND target_file_id NOT IN (SELECT id FROM files);
UPDATE imports SET target_file_id=NULL, resolution='unresolved', unresolved_code='R_TARGET_GONE'
  WHERE resolution IN ('module','package') AND target_file_id IS NULL;
DELETE FROM bindings WHERE target_node_id IS NOT NULL
  AND target_node_id NOT IN (SELECT id FROM nodes);
```

`refs`만 남고 `edges`·`unresolved` 둘 다 없는 참조는 **미해석도 해석도 아닌 구멍**이므로 `status`가 `S_UNRESOLVED_GAP`으로 잡는다(§14). T2는 이 구멍이 0이 될 때까지(또는 상한 2회) 재해석한다.

### 9.6 동시성

- `update` 두 개가 겹치면 `BEGIN IMMEDIATE` + `busy_timeout`으로 직렬화된다.
- 읽기(`explore`)는 WAL 덕에 쓰기 중에도 돈다. 단 `update` T1 중에는 부분 상태(파일은 있는데 노드 없음)가 보일 수 있으므로, 질의는 `meta.extract_generation = meta.resolve_generation`을 확인하고 다르면 stderr에 `W_STALE_EDGES` 경고를 낸다(차단하지 않음: 에이전트가 stale이라는 사실을 알고 쓰게).
- `mcp-serve`는 `mode=ro` 연결만 쓴다(파일 잠금·쓰기 사고 0).

---

## 10. FTS5 질의

### 10.1 질의 빌더 (`fts.py`)

```python
def build_match(text: str) -> tuple[str | None, list[str]]
# 반환: (MATCH 식, 정규화 토큰). 토큰이 없으면 (None, [])
```

1. NFC 정규화, 제어문자 제거, 512자 절단.
2. 토큰: `re.findall(r"\w+", text, re.UNICODE)` — 영숫자·밑줄·한글·CJK. 각 토큰 ≤64자, 최대 16개(초과분 버림).
3. 각 토큰을 **큰따옴표로 감싼다**(`"` → `""` 이중화는 방어). `\w+`는 `_`를 포함하므로 `load_config`는 **한 토큰**으로 남고, 따옴표 안에서 FTS가 `load`+`config` 인접 구문으로 해석해 그 이름을 잡는다. **주의** `[v2]`(B-7): 이것은 **이름 토큰 구문 일치**이고 `foo_bar` 질의는 `foo_bar_baz`도 함께 반환한다(접두 구문). 정확 일치를 위로 올리려면 결과 정렬에 `ORDER BY (name = ?) DESC` 가산점을 둔다(구현은 그렇게 한다).
4. 식 = 토큰들을 공백으로 연결 = **암묵적 AND**. 결과가 부족하면 같은 토큰을 ` OR `로 연결한 식으로 2차 질의.
5. **사용자 입력으로 만들지 않는 것**: `*`, `^`, `:`, `-`, `+`, `NEAR`, `AND`, `OR`, `NOT`, 컬럼 필터(`name:`). 연산자는 우리 코드만 넣는다.
6. 접두 검색이 필요하면 마지막 토큰에만 `*`를 붙인다(`"load"*`) — 한글 부분 일치 대응.

**근거(실측)**: 원문 그대로 `MATCH`에 넘기면 `"`는 `unterminated string`, `NEAR(`는 `syntax error`, `a:b`는 `no such column: a`, `AND`는 `syntax error`, `*`는 `unknown special query`로 **예외가 난다**. 즉 이스케이프는 선택이 아니라 필수다.

### 10.2 폴백

| 단계 | 조건 | 방법 |
|---|---|---|
| 1 | 항상 | AND MATCH, `ORDER BY bm25(nodes_fts, 8.0, 4.0, 1.0), kind_rank, relpath, lineno` |
| 2 | 1의 결과 < `limit` | OR MATCH (같은 가중치) |
| 3 | 여전히 < `limit` | `name LIKE ? ESCAPE '\'` OR `qualname LIKE ?` OR `dotted LIKE ?` (`%tok%`, `%`/`_` 이스케이프). 인덱스는 못 타지만 `limit`만큼만 읽는다. **`ORDER BY name, qualname, relpath LIMIT ?`** `[v2]`(B-1) — 폴백 경로도 결정론적이어야 한다 |
| 4 | 그래도 0 | 빈 결과(정상) |

- 모든 `sqlite3.OperationalError`는 3단계로 강등하고 `W_FTS_QUERY`를 `status` 카운터에 남긴다(크래시 금지).
- `limit` 기본 10, 상한 100.

### 10.3 임포트 매칭

`explore`는 노드 FTS 결과에 더해 **임포트 테이블 직접 매칭**을 합친다:

```sql
SELECT f.relpath, i.lineno, i.resolved_module, i.names
FROM imports i JOIN files f ON f.id=i.file_id
WHERE i.resolved_module = ? OR i.resolved_module LIKE ? ESCAPE '\'
ORDER BY f.relpath, i.lineno LIMIT ?
```

이유: "`requests` 어디서 쓰나"는 노드가 아니라 임포트다. 별도 FTS 테이블을 만들지 않아 인덱스 크기가 늘지 않는다.

---

## 11. 질의 명세

### 11.1 `explore`

```python
def explore(idx, query: str, *, limit=10, kind=None, file=None,
            budget=1500, include_imports=True) -> ExploreResult
```

- `kind` 필터는 SQL(`nodes.kind IN (...)`)로, `file` 필터는 `files.relpath = ?`로 적용.
- 각 히트마다 ① 정의 ② 호출자(in-edge `call`) ③ 피호출자(out-edge `call`) ④ 파일 맥락(파일 내 클래스/함수 수, 임포트 목록, 이 모듈을 임포트한 파일 수)을 붙인다. `[v1.1]`로 **값 참조(`reference`)는 `~>`(참조자), 애노테이션(`annotation`)은 `:`(타입 사용처)** 로 따로 보여준다 — 셋을 섮으면 "누가 부르나"를 읽을 수 없다.
- **1-hop만** 준다(전이 폐포는 `affected`의 몫). 각 목록 상한 5, 초과는 `(+n more)`.
- 토큰 예산: 문자열 길이 `//4`를 토큰 추정치로 보고 `budget`을 넘으면 뒤에서부터 자른다(`truncated=true`). 우선순위: 히트 1개당 정의줄 → 호출자 → 피호출자 → 파일 맥락.

**텍스트 포맷(기본, 최소 토큰)**

```
py-codegraph explore "load config" · 3/7 hits · idx 2026-12-05T02:41Z
1 fn  config.load_config  config.py:41  def load_config(path, *, strict=False) -> Config
   <- cli.py:19 main, tests/test_config.py:8 test_load (+2)
   -> config._read, json.loads, Config.__init__
   ~> app/registry.py:12 HANDLERS  : service/loader.py:3 Loader.run
   @ config.py · 5fn 2cls · import: os, pathlib, .util
2 cls config.ConfigLoader  config.py:88  class ConfigLoader(BaseLoader)
   ...
```

- 기호는 `fn/cls/mt/pr/gl/cv`로 축약, `<-` 호출자, `->` 피호출자, `~>` 참조자(콜백), `:` 타입 사용처, `@` 파일 맥락. 경로는 relpath 그대로(`~>`/`:`는 `파일:줄`).
- **JSON(`--json`)**: 고정 스키마.

```json
{"ok": true, "query": "...", "hits": [{
   "key": "config.py::load_config", "kind": "function", "name": "load_config",
   "qualname": "load_config", "dotted": "config.load_config", "module": "config",
   "file": "config.py", "line": 41, "end_line": 58,
   "signature": "def load_config(path, *, strict=False) -> Config",
   "confidence": "exact",
   "callers": [{"file": "cli.py", "line": 19, "sym": "main", "confidence": "exact"}],
   "callees": [{"dotted": "config._read", "confidence": "exact"}],
   "references": [{"file": "app/registry.py", "line": 12, "sym": "HANDLERS"}],
   "types": [{"file": "service/loader.py", "line": 3, "sym": "Loader.run"}],
   "file_context": {"classes": 2, "functions": 5, "imports": ["os", "pathlib", ".util"],
                    "imported_by": 4, "is_test": false},
   "score": -1.01 }],
 "total": 7, "shown": 3, "truncated": true,
 "index": {"built_at": "...", "schema_version": 1, "stale": false }}
```

- 0건이면 `hits: []`, `ok: true`, exit 0. `--require-hit`면 exit 1.

### 11.2 `cycles`

```python
def find_cycles(idx, *, include_type_checking=False, include_dynamic=False,
                include_implicit_package=False, max_report=50) -> CycleReport
```

- **반복형 Tarjan**(명시적 스택). 재귀 구현 금지 — 2만 파일 체인에서 `RecursionError`가 난다(`T-CYC-06`).
- 정점 정렬: `files.relpath`. SCC 출력 순서: 크기 내림 → 첫 relpath 오름.
- 각 SCC에 대해 **사이클 경로 하나**를 만든다: 가장 작은 relpath에서 시작해 SCC 안 간선을 따라 돌아오는 경로(DFS, 방문 집합). 경로의 각 간선은 `imports` 행의 `lineno`를 붙인다.
- 분류:
  - `hard`: SCC 구성원 중 최소 하나가 다른 패키지의 모듈을 가리키는 간선을 포함
  - `package_init`: 모든 구성원이 같은 패키지(`package` 동일)이고 그 패키지의 `__init__.py`를 포함
- 기본 exit: **사이클이 하나라도 있으면 1**(브리프 요구). `--ignore-package-init`을 주면 `package_init`만 있을 때 exit 0(성숙한 저장소 CI용, 문서화된 예외).

**텍스트**

```
py-codegraph cycles · 2 cycles (hard 1, package-init 1) · self-import 1(무시)
C1 hard (3 modules)
  pkg/plugins/a.py:4  → pkg/plugins/b.py
  pkg/plugins/b.py:2  → pkg/plugins/c.py
  pkg/plugins/c.py:5  → pkg/plugins/a.py
C2 package-init (2 modules)
  pkg/__init__.py:3   → pkg/core.py
  pkg/core.py:6       → pkg/__init__.py
exit 1
```

**JSON**: `{"ok":false,"cycles":[{"id":"C1","kind":"hard","size":3,"modules":[...],"path":[{"from","to","line"}]}],"counts":{"hard":1,"package_init":1},"self_imports":[{"file":"pkg/__init__.py","line":3}],"truncated":false}`

- `self_imports`는 판정에 영향이 없다(§7.7). JSON에만 싣고 텍스트는 개수만.

- `max_report` 초과분은 개수만(`truncated=true`).

### 11.3 `affected`

```python
def affected(idx, targets: list[str], *, depth=None, tests_only=False,
             exact_only=False, include_possible=False, include_type_checking=True,
             include_implicit_package=True, max_results=5000) -> AffectedResult
```

**대상 해석**

| 입력 | 판정 |
|---|---|
| `pkg/mod.py`, `pkg\mod.py`, `./pkg/mod.py` | 파일 (POSIX 정규화) |
| `pkg.mod` (모듈명) | 그 모듈 파일. `--package`면 하위 `.py` 전부 |
| `pkg.mod.Cls.m` (`dotted` 일치) | 심볼 |
| `m` (단순 이름) | 심볼. 여러 개면 **모두** 대상으로 하고 `ambiguous=true`, stderr 경고, exit 0 |
| 아무것도 아님 | `E_TARGET_NOT_FOUND`(exit 2) |

**역방향 폐포**

```
seed      = 대상 노드 + 대상 파일의 모듈 노드
반복(BFS, visited):
  rev_call       : edges(kind='call')      dst ∈ frontier → src
  rev_reference  : edges(kind='reference') dst ∈ frontier → src   [v1.1]
  rev_annotation : edges(kind='annotation') dst ∈ frontier → src  [v1.1] (--runtime-only면 제외)
  rev_inherit    : edges(kind='inherit')
  rev_decorator  : edges(kind='decorator')      (기본 포함: 데코레이터는 래핑한다))
  rev_import     : imports(target_file_id ∈ frontier)  → 그 file_id
                   (exact_only면 resolution ∈ module/package **한정**, is_optional·is_type_checking는 재량으로 제외 — imports에 confidence 컬럼 없음 [v2] B-6)
  reexport_hop   : 대상 모듈을 재수출하는 __init__ 파일
```

- `depth`(기본 무제한, 상한 64)로 홉 제한. 순환 그래프는 `visited`로 종료.
- **부모 패키지 초기화 간선은 여기서는 포함**(`include_implicit_package=True`)한다. `cycles`에서 뺴는 것과 반대인데, 이유는 다르다: 사이클에서는 모든 패키지가 상시 순환이 되어 노이즈지만, 영향 범위에서는 `pkg/__init__.py` 수정이 하위 모듈에 **진짜로** 영향을 주므로 빠지면 미탐이다. `--no-implicit-package`로 끌 수 있다.
- `include_possible`: `unresolved(raw=대상 이름)`를 가진 파일을 **`possible` 섹션**에 따로(참고용, `affected`에는 미포함).
- `[v1.1]` **콜백 경로가 결과를 바꾸는 대표 사례**: `HANDLERS = {"x": load_config}` + `HANDLERS[k]()` — 호출식은 동적으로 보이지만 레지스트리 리터럴의 `reference` 간선으로 `app/registry.py`가 잡힌다. 이것이 없으면 이 파일은 "영향 없음"으로 통과한다(`T-AFF-12`).
- 결과 분류: `tests`(`is_test=1`) / `sources`. 정렬 relpath.
- `--explain`: 각 파일이 왜 포함됐는지 경로 체인(`cli.py:19 main → config.load_config`)을 붙인다.
- `max_results` 초과 → `truncated=true`, stderr 경고, exit 0.
- 빈 결과는 **정상**(exit 0) + `"affected": []`. `--require-dependents`면 exit 1.

**텍스트**

```
py-codegraph affected config.py · 3 tests, 4 sources (depth 3)
tests (3)
  tests/test_config.py   d1 via cli.py→config.load_config
  tests/test_cli.py      d2
  tests/conftest.py      d1 (import)
sources (4)
  cli.py                 d1 callers:load_config
  app/service.py         d2
  ...
```

**JSON**: `{"ok":true,"targets":[{"input":"config.py","kind":"file","resolved":"config.py"}],"tests":[...],"sources":[...],"possible":[...],"truncated":false,"ambiguous":false}`

### 11.4 `status`

```python
def status(idx, *, strict=False, deep=False, repair=False) -> StatusReport
```

**예외 하나**: 다른 명령은 `db.connect()`가 스키마를 검증해 불일치면 `E_DB_SCHEMA`(exit 4)로 끝나지만, `status`는 **검증 없이 연결**해 `S_SCHEMA_MISMATCH`로 **보고**한다(사용자가 "왜 아무 명령도 안 되지"를 진단할 유일한 창구). 스키마가 아예 없어 테이블을 읽을 수 없으면 그때만 `E_DB_SCHEMA`로 끝난다.

검사 항목(§4.11 불변식 + 신선도 + 순환):

| 코드 | 검사 | 심각도 | 복구 |
|---|---|---|---|
| `S_SCHEMA_MISMATCH` | `meta.schema_version != 1` 또는 필수 테이블 없음 | error | `init --force` |
| `S_INDEX_INCOMPLETE` | `meta.build_state = building`(중단된 init/update) | error | `update` |
| `S_ENGINE_MISMATCH` | `meta.engine_version != __version__` | warning | `update` |
| `S_STALE_EDGES` | `extract_generation != resolve_generation` | error | `update` |
| `S_STALE_FILES` | 디스크 `sha256`/`mtime` 불일치 | error | `update` |
| `S_MISSING_FILES` | 인덱스에만 있는 파일 | error | `update` |
| `S_ORPHAN_ROWS` | INV-2~5, INV-9 | error | `status --repair` |
| `S_FTS_MISMATCH` | INV-6 (읽기 전용 연결에서는 `nodes_fts_docsize`↔`nodes.id` 비교, 쓰기 연결 없음) | error | `status --repair` |
| `S_FK_VIOLATION` | INV-1, INV-8 | error | `--repair` |
| `S_PARSE_FAILED` | `files.parse_ok=0` | **warning** `[v2]`(M-5) — `--strict-parse`를 주면 error | 수정(사용자) |
| `S_UNRESOLVED_GAP` | ref가 edges·unresolved 어디에도 없음 | error | `update --resolve-all` |
| `W_ORPHAN_SYMBOLS` | 인바운드 `call`/`inherit`/`decorator` 간선 0 + `is_public=1` + `__all__` 미포함 공개 심볼이 존재(§11.4 「고아 심볼」) | warning | 정보성(`--orphans`로 목록) |
| `S_CYCLE_HARD` | hard 사이클 ≥1 | error | 코드 수정 |
| `W_CYCLE_PACKAGE_INIT` | package-init 사이클만 | warning | — |
| `W_UNINDEXED_RATIO` | `.py` 파일 중 미인덱싱(제외 규칙·실패) 비율 > 5% | warning | 설정 확인 |
| `W_RESOLVE_DEGRADED` | 지연 해석 모드 | warning | 스케일 조정 |
| `W_FTS_QUERY` | FTS 예외 강등 발생 | warning | 신고 |
| `W_FTS_CHECK_SKIPPED` | 무결성 검사가 잠금·권한으로 건너뛰어짐(불일치로 단정하지 않음) | warning | 재시도 |

- 기본(비-strict): error가 있어도 exit 0, 출력만. `--strict`: error ≥1 → **exit 1**. `--strict-parse` `[v2]`: `S_PARSE_FAILED`를 error로 승격(깨진 파일 1개가 영구 red가 되는 것을 막기 위해 기본은 warning, `W_UNINDEXED_RATIO`가 실질 fail-closed 역할). 내부 오류 → 3.
- `deep`: 전 파일 재해시(기본은 `size`+`mtime_ns` 비교 — git checkout이 mtime을 보존하면 놓치는 한계를 `--deep`으로 보완, CI 권장).
- `--repair`: 쓰기 연결로 고아 삭제 → FTS `rebuild` → 세대 동기화 → 재검사.
- `--orphans`: **고아 심볼**(들어오는 간선이 하나도 없는 공개 함수/클래스/메서드 중 `__all__`에 없는 것) 상위 50개를 보여준다. 이것은 **오류가 아니라 정보**다(프레임워크가 이름으로 부르거나, 아직 안 쓰는 API, 테스트 진입점). 개수만 JSON에 넣고 목록은 옵션일 때만 — 출력 토큰을 지키기 위해서다.

**JSON** 고정 키: `ok, strict, root, db, schema_version, engine_version, index{built_at,files,nodes,refs,edges,imports,unresolved,fts_rows}, freshness{added,changed,deleted,scanned,ignored}, integrity{orphan_nodes,orphan_edges,orphan_refs,dangling_imports,fts_mismatch,fk_violations}, parse{failed,files[]}, cycles{hard,package_init}, orphans{count,samples[]}, problems[{code,severity,detail}], warnings[]`.

---

## 12. CLI 규격

```
py-codegraph <command> [options]

init      [PATH]        전체 인덱스 생성 (기본 PATH=.)
update    [PATH]        증분 갱신
explore   QUERY         FTS + 1-hop 맥락
cycles                  순환 임포트
affected  TARGET...     역방향 영향 범위
status                  신선도·불변식·순환 검사
mcp-serve               stdio MCP 서버
```

공통 옵션: `--root PATH`, `--db PATH`(기본 `<root>/.codegraph/codegraph.db`), `--json`, `--quiet`, `--verbose`(stderr), `--no-color`(색은 기본 없음).

| 명령 | 주요 옵션 | 기본값 |
|---|---|---|
| `init` | `--force`, `--exclude GLOB`(반복), `--no-tests`, `--max-file-bytes`, `--unsafe-root`, **`--no-gitignore`** `[v2]` | 2 MiB |
| `update` | `--check-only`, `--fast`, `--resolve-all`, `--no-prune`, `--resolve-limit N` | prune on / 2,000,000 |
| `explore` | `--limit`, `--kind`, `--file`, `--budget`, `--no-imports`, `--require-hit` | 10 / 1500 |
| `cycles` | `--include-type-checking`, `--include-dynamic`, `--include-implicit-package`, `--ignore-package-init`, `--max-report` | 50 |
| `affected` | `--depth`, `--tests-only`, `--exact-only`, `--include-possible`, `--runtime-only`, `--no-implicit-package`, `--explain`, `--require-dependents`, `--max-results`, `--package` | 무제한/10^4 |
| `status` | `--strict`, `--deep`, `--repair`, `--vacuum`, `--orphans`, **`--strict-parse`** `[v2]` | — |
| `mcp-serve` | `--db`, `--framing {auto,ndjson}`, `--log-level` | auto |

### 12.1 종료 코드 (전 명령 공통)

| 코드 | 의미 | 예 |
|---|---|---|
| 0 | 성공 / 판정 없음 | `cycles` 무순환, `status --strict` 깨끗, `explore` 0건 |
| 1 | **판정 있음**(부정 결과) | `cycles` 순환 발견, `status --strict` 문제, `update --check-only` 미반영 변경, `explore --require-hit` 0건, `affected --require-dependents` 0건 |
| 2 | 사용법·설정 오류 | 잘못된 인자, 루트 아님, 안전하지 않은 루트, 경로 탈출, 대상 없음 |
| 3 | 내부 오류 | 예상 밖 예외, DB 손상, 잠금 타임아웃, JSON 직렬화 실패 |
| 4 | 상태 오류 | DB 없음, 스키마 버전 불일치(재생성 필요) |
| 5 | 환경 미지원 | Python < 3.10, FTS5 없음 |

- `argparse` 오류는 기본 exit 2 → 그대로 쓴다.
- **왜 0/1/2로 줄이지 않는가**: CI가 "인덱스가 없다(빌드 단계 문제)"와 "순환이 있다(코드 문제)"와 "사용법이 틀렸다(설정 문제)"를 다르게 처리해야 한다. 3분할이면 4·5를 3(내부)으로 몽개서 "DB 없다"를 "도구 버그"로 오진한다.
- 모든 예외는 `main()`에서 잡아 `stderr`에 `py-codegraph: E_XXX: 상세` 한 줄, `--json`이면 `{"ok":false,"error":{"code":...,"detail":...}}`를 stdout에 쓰고 해당 코드로 종료.
- **자식 프로세스 없음** → 시그널 전달 문제 없음. `SIGINT`는 `KeyboardInterrupt` → exit 130.

### 12.2 루트 안전장치

- `init`은 realpath가 다음이면 `E_UNSAFE_ROOT`(exit 2): `/`, 사용자 홈, `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config`, `~/.local/share/keyrings`, 또는 `.py` 0개 + 파일 10,000개 초과. `--unsafe-root`로만 통과.
- `init --force`가 다른 루트의 DB를 지우려 하면 `E_UNSAFE_ROOT`.
- MCP 서버는 `~/.ssh` 같은 폴더를 프로젝트 루트로 받지 않는다(같은 검사).
- **`init`의 저장소 위생** `[v2]`(M-6): `init`은 대상 프로젝트에 `<root>/.codegraph/.gitignore`를 만든다. 내용은 `*` 한 줄과 `!.gitignore`(자신은 커밋 대상)이다. 이 파일 자체는 커밋해 팀과 규칙을 공유한다. `--no-gitignore`로 끌 수 있고, 이미 있으면 건드리지 않는다. WAL 파일(`-wal`/`-shm`)과 수십 MB DB가 `git status`에 뜨는 사고를 막는다(`T-DB-07`).

---

## 13. MCP 서버 (`mcp-serve`)

### 13.1 전송·프레이밍

- **stdio, 줄 단위 JSON**(MCP stdio 규격): 한 줄에 JSON-RPC 2.0 메시지 하나, 내장 개행 금지. `json.dumps(..., ensure_ascii=False, separators=(',',':'))` + `b"\n"`.
- **바이너리로 읽고 쓴다**: `sys.stdin.buffer` / `sys.stdout.buffer`. 텍스트 모드는 Windows에서 `\r\n` 변환·cp949 인코딩 사고를 낸다.
- 응답마다 `flush()`. `print()` 금지 — 로그는 `stderr`( `py-codegraph[mcp]: ...`).
- `\r\n` 허용(끝의 `\r` 제거), 빈 줄은 무시, EOF에서 남은 미완성 줄은 처리 후 종료.
- **부분 read**: OS 파이프는 한 번에 반 줄만 줄 수도 있다. 줄 단위 반복(`readline`/버퍼 이터레이터)으로 **개행까지 모아서** 처리하고, 개행 없는 마지막 조간은 EOF에서 처리한다. JSON 조각을 먼저 파싱하려 들지 않는다(`T-MCP-16`).
- 줄 길이 상한 1 MiB → 초과 시 `-32700`(id 없음, `M_LINE_TOO_LONG`) 응답 후 그 줄 폐기, 계속 서빙 `[v2]`(B-9: 파싱 실패는 `-32700`이 맞다).
- **호환 셰임**: 줄이 `Content-Length: N`으로 시작하면 LSP식 헤더 블록을 읽고 N바이트 본문을 읽는다(`--framing auto` 기본). `--framing ndjson`이면 비활성.
- `BrokenPipeError`(클라이언트 종료) → 조용히 exit 0. `SIGINT` → exit 0.
- 시작 시 DB 검증: 없으면 stderr 안내 + **exit 4**(서버를 반쯤 살려두지 않는다). `PRAGMA foreign_keys=ON`, `mode=ro`.

### 13.2 메서드

| 메서드 | 응답 |
|---|---|
| `initialize` | `{"protocolVersion": <요청값 중 지원: 2024-11-05/2025-03-26/2025-06-18, 아니면 2025-06-18>, "capabilities":{"tools":{"listChanged":false}}, "serverInfo":{"name":"py-codegraph","version":"0.1.0"}, "instructions":"..."}` |
| `notifications/initialized` | 응답 없음(알림) |
| `ping` | `{}` |
| `tools/list` | 아래 3개 도구 + `inputSchema` |
| `tools/call` | `{"content":[{"type":"text","text":"..."}],"isError":false}` |
| `notifications/*` | 응답 없음 |
| 그 외 | `-32601` |

- 요청 id는 숫자·문자열 모두 그대로 돌려준다. **id 없는 정상 알림**만 응답하지 않는다. 형식이 깨진 id 없는 메시지(파싱은 되었는데 `jsonrpc`/`method`가 없는 등)는 **id `null` 오류(`-32600`)를 돌려준다** `[v2]`(B-9).
- JSON-RPC 배치(배열)는 각각 처리해 배열로 응답(스펙 2025-06-18은 배치를 제거했지만 하위호환으로 지원, 문서화).
- 파싱 실패 `-32700`(id `null`), 잘못된 요청 `-32600`, 파라미터 오류 `-32602`, 내부 `-32603`.
- 도구 실행 실패(예: DB 잠금)는 **JSON-RPC 오류가 아니라** `isError:true` + 텍스트(에이전트가 읽고 다음 행동을 정하게).

### 13.3 도구 3종

```json
{"name":"codegraph_explore",
 "description":"Search the Python knowledge graph. Returns definition, 1-hop callers/callees and file context for the best matches.",
 "inputSchema":{"type":"object","properties":{
   "query":{"type":"string","minLength":1,"maxLength":512},
   "limit":{"type":"integer","minimum":1,"maximum":50,"default":10},
   "kind":{"type":"string","enum":["module","class","function","method","property","global","class_var"]},
   "file":{"type":"string"},
   "budget":{"type":"integer","minimum":200,"maximum":8000,"default":1500},
   "format":{"type":"string","enum":["text","json"],"default":"text"}},
  "required":["query"],"additionalProperties":false}}
```

```json
{"name":"codegraph_cycles",
 "description":"Detect circular imports between modules. Exit-equivalent: returns findings + a boolean 'clean'.",
 "inputSchema":{"type":"object","properties":{
   "include_type_checking":{"type":"boolean","default":false},
   "include_dynamic":{"type":"boolean","default":false},
   "max_report":{"type":"integer","minimum":1,"maximum":200,"default":20}},
  "additionalProperties":false}}
```

```json
{"name":"codegraph_affected",
 "description":"List files and tests affected by changing a file or symbol, following reverse call/import/inheritance edges.",
 "inputSchema":{"type":"object","properties":{
   "target":{"type":"string"},
   "targets":{"type":"array","items":{"type":"string"},"maxItems":20},
   "depth":{"type":"integer","minimum":1,"maximum":64},
   "tests_only":{"type":"boolean","default":false},
   "exact_only":{"type":"boolean","default":false},
   "include_possible":{"type":"boolean","default":false},
   "format":{"type":"string","enum":["text","json"],"default":"text"}},
  "additionalProperties":false}}
```

- `target`과 `targets` 중 정확히 하나(`-32602` if both/neither).
- `codegraph_cycles`의 `clean`은 **CLI 기본 exit 0과 같은 판정**, 즉 `cycles == []`(package-init 순환도 포함해 하나도 없을 때만 true)이다. MCP에는 exit code가 없으므로 판정을 필드로 제공하고, `counts.hard`/`counts.package_init`도 함께 준다. `--ignore-package-init` 동작이 필요하면 인자 대신 `counts.package_init`를 보고 클라이언트가 판단한다(도구 인자는 3개로 고정 — 인터페이스 최소화).
- 텍스트 결과는 CLI와 **같은 포맷터**를 쓴다(중복 구현 금지, `T-MCP-07`이 문자열 동일성 검사).

### 13.4 버퍼링 함정 체크리스트

- [x] `sys.stdout.buffer.write` + `flush()` (텍스트 래퍼·`print` 금지)
- [x] stdin도 바이너리, 줄 단위 반복(`for line in sys.stdin.buffer`)
- [x] stdout에 로그·경고·진행률 금지(전부 stderr)
- [x] `ensure_ascii=False` + UTF-8 바이트 인코딩 명시
- [x] Windows `\r\n`·cp949 무관(바이너리)
- [x] 거대 줄·깨진 JSON에서 서버가 죽지 않음
- [x] 클라이언트 조기 종료 시 조용히 종료

---

## 14. 실패 코드 카탈로그

### 14.1 예외(전역)

| 코드 | exit | 의미 |
|---|---|---|
| `E_USAGE` | 2 | 인자 오류 |
| `E_ROOT_NOT_DIR` | 2 | 루트가 디렉터리 아님 |
| `E_UNSAFE_ROOT` | 2 | 안전장치 위반(홈·민감 경로·다른 루트 DB 삭제 시도) |
| `E_PATH_OUTSIDE_ROOT` | 2 | 입력 경로가 루트 밖 |
| `E_TARGET_NOT_FOUND` | 2 | `affected` 대상이 그래프에 없음 |
| `E_DB_MISSING` | 4 | DB 파일 없음 |
| `E_DB_SCHEMA` | 4 | 스키마 버전 불일치·필수 테이블 없음 |
| `E_INDEX_INCOMPLETE` | 4 | 중단된 빌드(`build_state=building`) — 조회 게이트 차단 |
| `E_DB_CORRUPT` | 3 | `sqlite3.DatabaseError`(손상) |
| `E_DB_LOCKED` | 3 | busy_timeout 초과 |
| `E_FTS5_UNAVAILABLE` | 5 | FTS5 미지원 빌드 |
| `E_PY_VERSION` | 5 | Python < 3.10 |
| `E_JSON` | 3 | 직렬화 불가 값 |
| `E_INTERNAL` | 3 | 그 밖의 예외 |

### 14.2 스캔·추출 경고 (`W_`)

`W_PARSE_ERROR`, `W_ENCODING`, `W_FILE_TOO_LARGE`, `W_BINARY`, `W_SYMLINK_ESCAPE`, `W_SYMLINK_LOOP`, `W_IGNORED_PATH`, `W_DUPLICATE_DEF`, `W_NESTED_TOO_DEEP`, `W_AST_RECURSION`, `W_STALE_EDGES`, `W_FTS_QUERY`, `W_FTS_CHECK_SKIPPED`, `W_RESOLVE_DEGRADED`, `W_TRUNCATED`.

### 14.3 해석 미해석 코드 (`R_` — `unresolved.code`)

| 코드 | 의미 | 간선 |
|---|---|---|
| `R_BUILTIN` | 내장 이름(`print`, `len`) | 없음 |
| `R_EXTERNAL_MODULE` | 인덱스 밖 모듈(`os`, `requests`) | 없음 |
| `R_EXTERNAL_SYMBOL` | 인덱스 밖 베이스/데코레이터(`Exception`, `Protocol`) | 없음 |
| `R_UNKNOWN_NAME` | 어디에도 없음 | 없음 |
| `R_AMBIGUOUS_NAME` | 후보 8개 초과 | 상위 8개 `ambiguous` |
| `R_DYNAMIC_RECEIVER` | 수신자 타입 미상(`obj.m()`) | 없음 |
| `R_DYNAMIC_GETATTR` | `getattr` 비리터럴·`__getattr__` | 없음 |
| `R_DYNAMIC_IMPORT` | `import_module(변수)` | 없음 |
| `R_CHAIN_FROM_CALL` | `f().g()` 안쪽 미해석 | 없음 |
| `R_CHAIN_TOO_DEEP` | 세그먼트 > 3 | 없음 |
| `R_RELATIVE_BEYOND_ROOT` | `....pkg` | 없음 |
| `R_RELATIVE_NO_PACKAGE` `[v2]` | 루트 스크립트의 `from . import x` | 없음 |
| `R_REEXPORT_LOOP` | 재수출 4홉 초과 | 없음 |
| `R_STAR_IMPORT` | `import *`에서 못 찾음 | 없음 |
| `R_NAMESPACE_PACKAGE` | `__init__.py` 없는 패키지 | 없음 |
| `R_TARGET_GONE` | 가리키던 파일이 삭제됨 | 갱신 큐 |
| `R_NOT_CALLABLE` | 모듈/변수를 호출 | 없음 |
| `R_CONDITIONAL_ONLY` | `if TYPE_CHECKING` 전용 정의를 런타임 호출 | 없음 |
| `R_SHADOWED_LOCAL` | 같은 이름의 파라미터/지역 변수가 있음(R0) `[v1.1]` | 없음 |

### 14.4 상태 문제 코드 (`S_`)

§11.4 표 참조. `severity`는 `error`/`warning` 2값만.

### 14.5 MCP

| 상황 | JSON-RPC 코드 | 비고 |
|---|---|---|
| JSON 파싱 실패 | `-32700` | id `null` |
| 요청 형식 오류 | `-32600` | `jsonrpc` 누락, id 타입 오류 |
| 없는 메서드 | `-32601` | |
| 파라미터 오류 | `-32602` | 스키마 위반, target/targets 동시 |
| 내부 오류 | `-32603` | 예외 메시지 요약 |
| 줄 초과 | `-32600` | `M_LINE_TOO_LONG` |
| 도구 실행 실패 | (오류 아님) | `result.isError = true` |

---

## 15. 테스트 목록

`python -m unittest discover -s tests`로 전부 실행. 외부 네트워크 0, 임시 디렉터리만 사용, `assert` 금지. 테스트 ID는 커밋 메시지·`reports/`에서 참조한다.

### 15.1 단위 — 스키마·스캔 (`test_db.py`, `test_scanner.py`)

| ID | 검사 |
|---|---|
| T-DB-01 | 스키마 생성 후 필수 테이블·트리거·인덱스 존재, `schema_version=1` |
| T-DB-02 | `init` 멱등: 두 번 호출해도 오류 없음 |
| T-DB-03 | FTS5 없음 시뮬레이션(`fts5` 테이블 생성 실패) → `E_FTS5_UNAVAILABLE` exit 5 |
| T-DB-04 | 읽기 전용 연결에서 쓰기 시도 → `sqlite3.OperationalError`를 `E_DB_SCHEMA`로 매핑 |
| T-DB-05 | 노드 삽입/삭제/수정 시 FTS 동기화(트리거), `delete` 명령 정확성 |
| T-DB-06 | `files` 삭제 전 `nodes` 삭제 순서 규칙이 FTS 고아를 남기지 않음 |
| T-DB-07 | `init` 후 `.codegraph/.gitignore` 존재(`*`+`!.gitignore`), `--no-gitignore`로 끔, `git status --porcelain`에 DB 미등장 `[v2]` M-6 |
| T-SCAN-01 | 제외 디렉터리(`.git`, `__pycache__`, `.venv`) 무시 |
| T-SCAN-02 | `.codegraphignore` 패턴(`dir/`, `*`, `#` 주석) 적용 |
| T-SCAN-03 | `..`를 포함한 ignore 패턴 무시 + 경고(경로 탈출 방지) |
| T-SCAN-04 | 심볼릭 링크 디렉터리 미추적(루프 0), 루트 밖 파일 링크 `W_SYMLINK_ESCAPE` |
| T-SCAN-05 | Windows 스타일 경로 입력(`pkg\\mod.py`) 정규화 |
| T-SCAN-06 | 모듈명 계산 표(§5.2) 5행 전부 |
| T-SCAN-07 | cp949 쿠키·BOM 있는 파일의 `encoding` 검출 |
| T-SCAN-08 | `--max-file-bytes` 초과 → `W_FILE_TOO_LARGE` 스텁 |
| T-SCAN-09 | `quote_posix` 사양 `[v2]`(M-7): `C:\repo\100%#\a.db` → `C:/repo/100%25%23/a.db`(콜론 보존), `?`·`#`·`%`만 인코딩 |

### 15.2 단위 — 추출 (`test_extract.py`)

| ID | 검사 |
|---|---|
| T-EXT-01 | 노드 종류 7종 + qualname 규칙(`Cls.m`, `f.<locals>.g`, 중첩 클래스) |
| T-EXT-02 | 모듈 전역(단일·튜플 언패킹·`AnnAssign`)과 `is_public` |
| T-EXT-03 | `signature` 문자열 형식(`def f(a, b=1, *args, **kw) -> T`) 고정 |
| T-EXT-04 | 데코레이터 3개(`staticmethod`, `property`, `app.route("/x")`) — call 중복 없음 |
| T-EXT-05 | `self.x()`, `cls.x()`, `super().x()`, `a.b.c()`, `f().g()`, `a[0].m()`, `(a or b).m()`의 `recv_kind` 표 |
| T-EXT-06 | 중첩 함수의 호출이 **바깥 함수 소유가 아니다**(스코프 스택) |
| T-EXT-07 | 동명 함수 2개 → 둘 다 노드, 앞의 것 `is_shadowed=1` |
| T-EXT-08 | `if`/`try`/`TYPE_CHECKING` 안 정의 → `is_conditional=1` |
| T-EXT-09 | `@overload` 3개 + 구현 1개 → `is_overload` 플래그 |
| T-EXT-10 | 상속: 다중 베이스, `Generic[T]` 언랩, 키워드(`metaclass`)는 노드 keywords에만 |
| T-EXT-11 | `__all__` 파싱·키워드 반영 |
| T-EXT-12 | 구문 오류 파일 → `parse_ok=0` + 모듈 스텁 1개, 예외 없음 |
| T-EXT-13 | 극단적 중첩(`a+a+...` 1만 항) → `W_AST_RECURSION`, 스텁 |
| T-EXT-14 | 한글 식별자(`def 계산하기`) 노드·FTS 검색 |
| T-EXT-15 | docstring 첫 줄·160자 절단 |
| T-EXT-16 | 콜백 위치 5종(호출 인자·컬렉션·return·대입 우변·키워드 인자)에서 `reference` 추출, 위치 밖 이름은 미추출 |
| T-EXT-17 | 애노테이션: `list[Row]`·`Optional[X]` 안쪽 이름 전부, 문자열 `"Config"`·`"pkg.mod.C"`, `# type:` 주석, **`"list[Row]"`·`"Row | None"`·`"dict[str, 'X']"` 문자열 재귀** `[v2]` M-3 |
| T-EXT-18 | 지역 바인딩: 파라미터(kw-only/pos-only/`*args`)·`for`·컴프리헨션·`with as`·`except as`·월러스, `global`/`nonlocal`은 로컬 아님, **중첩 def는 local로 기록되지 않음**(R1 보존) |
| T-EXT-19 | lambda는 노드·참조 없이 내부 호출만 감싸는 스코프에 속함 |

### 15.3 단위 — 임포트 해석 (`test_resolve.py` 1부)

| ID | 검사 |
|---|---|
| T-IMP-01 | 절대·상대 임포트 표(§6.3) 11행 |
| T-IMP-02 | `from . import x` → 하위 모듈 우선, 없으면 `__init__` 바인딩 |
| T-IMP-03 | `from ..pkg import x`의 `anchor` 계산(`level-1`) — 오답 고정 방지 |
| T-IMP-04 | `level` > 패키지 깊이 → `R_RELATIVE_BEYOND_ROOT` |
| T-IMP-05 | `__init__.py` 재수출 2홉(`A→B→실정의`) → `exact`, `via='reexport'`, `hops=2` |
| T-IMP-06 | 재수출 순환(`A→B→A`) → `R_REEXPORT_LOOP`, 무한 루프 없음 |
| T-IMP-07 | `from pkg import *` → 공개 이름만, `_` 제외, `__all__` 우선 |
| T-IMP-08 | `TYPE_CHECKING` 임포트가 `bindings`에 전파(`is_type_checking=1`) |
| T-IMP-09 | `try/except ImportError` → `is_optional=1`, 해석은 정상 |
| T-IMP-10 | `importlib.import_module("a.b")` 리터럴 → 해석, 비리터럴 → `R_DYNAMIC_IMPORT` |
| T-IMP-11 | `import a.b as c` 별칭 → `c.x()` 해석 |
| T-IMP-12 | 외부 모듈·내장 모듈 → `external`, 오류 아님 |
| T-IMP-13 | 함수 내부 임포트는 모듈 그래프(사이클)에서 제외 |
| T-IMP-14 | 네임스페이스 패키지(`__init__` 없음) → `namespace`, `R_NAMESPACE_PACKAGE` |
| T-IMP-15 | `implicit_package` 합성 간선이 저장되되 기본 사이클 그래프에서 제외 |
| T-IMP-16 | `import_module(".util", __package__)` 상대 해석, `import_module(".util")`은 `inferred` 근사 |
| T-IMP-17 | `pkg/sub/__init__.py`의 `from .inner`→`pkg.sub.inner`, `from ..top`→`pkg.top` (기준점 분기) |
| T-IMP-18 | `pkg/__init__.py`의 `from . import sub`(sub는 **디렉터리 패키지**) → `target_file_id=pkg/sub/__init__.py`, `resolution='module'` `[v2]` M-2 |

### 15.4 단위 — 심볼 해석 (`test_resolve.py` 2부)

| ID | 검사 |
|---|---|
| T-RES-01 | R1 중첩 정의 우선 |
| T-RES-02 | R2 같은 파일 모듈 함수 우선(전역 동명 존재해도) |
| T-RES-03 | R3 임포트 심볼 → 재수출 체인 |
| T-RES-04 | R4 모듈 별칭 + tail |
| T-RES-05 | R5 star import |
| T-RES-06 | R6 내장(`print`) → 간선 0 + `R_BUILTIN` |
| T-RES-07 | R7 최장 접두사(`pkg.core.engine.run`) |
| T-RES-08 | R12 동명 3개 + 같은 패키지 1개 → 그 1개, 출력 순서 결정론 |
| T-RES-09 | R12 후보 9개 → 8개 ambiguous + `R_AMBIGUOUS_NAME` |
| T-RES-10 | R8 `self.x()` → 자기 클래스, 베이스 상속 depth 3 |
| T-RES-11 | R8 `super().x()` → 베이스만(자기 클래스 제외) |
| T-RES-12 | 상속 순환(A:B, B:A)에서 MRO 탐색 종료 |
| T-RES-13 | R9 애노테이션 있는 파라미터 호출 → `inferred/annotation` |
| T-RES-14 | R9 애노테이션 없는 `obj.build()` (전역 동명 40개) → **간선 0**, `R_DYNAMIC_RECEIVER` |
| T-RES-15 | R10 `f().g()` 리턴 애노테이션 |
| T-RES-16 | `getattr(o,"m")()` 리터럴 → inferred, 비리터럴 → `R_DYNAMIC_GETATTR` |
| T-RES-17 | `@property` 호출 → `property` 노드 |
| T-RES-18 | `@overload`만 있으면 `exact`, 구현 있으면 구현 선택 |
| T-RES-19 | 체인 깊이 4 → `R_CHAIN_TOO_DEEP` |
| T-RES-20 | 파싱 실패 파일을 임포트하는 쪽은 `exact`로 남음(파일 존재) |
| T-RES-21 | 간선에 `refs.id`·`confidence`·`via`·`hops`가 채워짐(스키마 계약) |
| T-RES-22 | `reference` 간선은 함수/메서드/클래스에만 승격 — 변수에 닿은 참조는 버림 |
| T-RES-23 | 섀도잉: `def use(self, parse)` 안 `parse()` → 간선 0(`R_SHADOWED_LOCAL`), 메서드 안 맨 `build()` → 모듈 전역(클래스 속성 아님) |

### 15.5 단위 — FTS (`test_fts.py`)

| ID | 검사 |
|---|---|
| T-FTS-01 | 점 표기 `pkg.mod.Cls.m` 검색이 해당 노드 1위 |
| T-FTS-02 | 특수문자 인젝션 8종(`"`, `*`, `NEAR(`, `a:b`, `AND`, `-`, `^`, `""`) → 예외 없이 결과 또는 0건 |
| T-FTS-03 | 토큰 17개 입력 → 16개로 절단, 쿼리 길이 상한 |
| T-FTS-04 | 빈 문자열·공백·제어문자만 → `(None, [])` → LIKE 폴백, 크래시 없음 |
| T-FTS-05 | 한글 부분 일치(`모듈` ⊂ `한글모듈`) → LIKE 폴백으로 찾힘 |
| T-FTS-06 | 접두 검색(`"load"*`) 동작 |
| T-FTS-07 | AND 실패 후 OR 2차 질의로 결과 확대 |
| T-FTS-08 | `bm25` 가중치로 이름 일치가 키워드 일치보다 위 |
| T-FTS-09 | OR 연산자·컬럼 필터가 **사용자 입력으로** 주입되지 않음(빌더 단위 테스트) |
| T-FTS-10 | `MATCH` 예외 강등 시 `W_FTS_QUERY` 카운트 |
| T-FTS-11 | `load_config` 구문 매칭(따옴표), `getHTTPResponse`의 `HTTP` 부분일치는 LIKE 폴백으로만, `_` 분리자 전제 검증 |

### 15.6 단위 — 질의 (`test_cycles.py`, `test_affected.py`, `test_status.py`)

| ID | 검사 |
|---|---|
| T-CYC-01 | 2-모듈 순환 → SCC 1, 경로에 `lineno` 포함 |
| T-CYC-02 | 3-모듈 순환 분류 + **자기 모듈 임포트는 사이클 아님**(`self_imports`에만) |
| T-CYC-03 | 무순환 → exit 0, `cycles: []` |
| T-CYC-04 | `TYPE_CHECKING` 임포트 순환 → 기본 미검출, `--include-type-checking` 검출 |
| T-CYC-05 | `--ignore-package-init`로 intra-package만 있으면 exit 0 |
| T-CYC-06 | 3,000파일 선형 체인 → `RecursionError` 없음(반복 Tarjan) |
| T-CYC-07 | 결정론: 같은 입력 2회 → 동일 텍스트·동일 ID 순서 |
| T-CYC-08 | `max_report` 초과 → `truncated=true` |
| T-CYC-09 | `try/except ImportError` 런타임 순환 → 기본 검출, exit 1 (`is_optional`은 포함, M-4) `[v2]` |
| T-AFF-01 | 파일 대상 → 직접 임포터 + 전이 임포터 |
| T-AFF-02 | 심볼 대상 → 호출자 체인, `depth` 제한 |
| T-AFF-03 | 테스트 분류(`tests/`, `test_*.py`, `conftest.py`) |
| T-AFF-04 | 순환 그래프에서 종료(무한 루프 없음) |
| T-AFF-05 | `--exact-only`가 `heuristic`/`ambiguous` 간선을 제외 |
| T-AFF-06 | `--explain` 경로 체인 정확성 |
| T-AFF-07 | 재수출 경유 의존(`from pkg import Engine` → `pkg/core/engine.py`) |
| T-AFF-08 | 이름 모호 대상 → `ambiguous=true`, 모두 포함 |
| T-AFF-09 | 없는 대상 → `E_TARGET_NOT_FOUND` exit 2 |
| T-AFF-10 | `--include-possible`가 `unresolved` 기반 파일을 `possible`로만 |
| T-AFF-11 | `pkg/__init__.py` 수정 → 하위 모듈 사용처가 기본 포함, `--no-implicit-package`에서 제외 |
| T-AFF-12 | 레지스트리 리터럴 콜백(`{"x": load_config}` + `d[k]()`) → `reference` 간선으로 등록 파일이 affected에 포함 |
| T-ST-01 | 신선도: 파일 수정/추가/삭제 후 `S_STALE_FILES`/`S_MISSING_FILES` |
| T-ST-02 | 고아 행 주입(직접 SQL) → `S_ORPHAN_ROWS`, `--repair`로 0 |
| T-ST-03 | FTS 어긋남 주입 → `S_FTS_MISMATCH`, `--repair` rebuild |
| T-ST-04 | `extract_generation != resolve_generation` → `S_STALE_EDGES` |
| T-ST-05 | `--strict` error ≥1 → exit 1 / 깨끗 → 0 |
| T-ST-06 | `--deep`가 mtime 보존 변경을 잡음 |
| T-ST-07 | JSON 스키마 고정 키 집합 |
| T-ST-08 | `S_UNRESOLVED_GAP`(ref에 edge도 unresolved도 없음) |
| T-ST-09 | 고아 심볼 계산: 공개·무참조·`__all__` 제외, `--orphans` 목록 정렬·상한 |
| T-ST-10 | 깨진 파일 1개 + `--strict` → exit 0 + `parse.failed=1`(warning), `--strict-parse` → exit 1 `[v2]` M-5 |

### 15.7 단위 — CLI (`test_cli.py`)

| ID | 검사 |
|---|---|
| T-CLI-01 | 각 명령 `main(argv)` 직접 호출 왕복(`init→update→explore`) |
| T-CLI-02 | 종료 코드 표(0,1,2,3,4,5) 각 1케이스 |
| T-CLI-03 | `--json` 출력이 단일 JSON(경고는 stderr) |
| T-CLI-04 | 잘못된 인자 → exit 2, `E_USAGE` |
| T-CLI-05 | DB 없이 `explore` → exit 4 `E_DB_MISSING` |
| T-CLI-06 | `explore --require-hit` 0건 → exit 1 |
| T-CLI-07 | `update --check-only` 미반영 변경 → exit 1 |
| T-CLI-08 | `--quiet`에서 stdout 0바이트(성공 시) |
| T-CLI-09 | Windows 런처 `.cmd` 내용 검사(`py -3`, 폴백 `python`) |

### 15.8 통합 — MCP (`test_mcp.py`)

| ID | 검사 |
|---|---|
| T-MCP-01 | `initialize` → protocolVersion·capabilities·serverInfo |
| T-MCP-02 | `tools/list` 3종 + `inputSchema` 필수 필드 |
| T-MCP-03 | `tools/call codegraph_explore` → `content[0].text`, `isError=false` |
| T-MCP-04 | 알림(id 없음)에 응답하지 않음 |
| T-MCP-05 | 깨진 JSON → `-32700`, id `null`, 서버 계속 |
| T-MCP-06 | 없는 메서드 → `-32601` |
| T-MCP-07 | 도구 텍스트가 CLI 포맷터와 동일 |
| T-MCP-08 | `\r\n` 줄바꿈·빈 줄·EOF 미완성 줄 처리 |
| T-MCP-09 | 1MiB 초과 줄 → `-32600`, 계속 서빙 |
| T-MCP-10 | 배치 배열 요청 → 배열 응답 |
| T-MCP-11 | `Content-Length` 프레이밍 셰임 |
| T-MCP-12 | stdout에 JSON-RPC 외 바이트 0(로그는 stderr) |
| T-MCP-13 | DB 없음 → exit 4, stderr 메시지 |
| T-MCP-14 | `target`+`targets` 동시 → `-32602` |
| T-MCP-15 | `codegraph_cycles` `clean` 필드 = `cycles == []`(CLI 기본 exit 0과 동일), `counts` 동봉 |
| T-MCP-16 | 부분 read(바이트 단위로 쪼게 쓰기)해도 완전한 요청 1건으로 처리, 개행 없는 마지막 조각도 처리 |

### 15.9 통합 — 증분 (`test_incremental.py`)

| ID | 검사 |
|---|---|
| T-INC-01 | 파일 추가 → 노드·FTS 증가, `update` 1회로 반영 |
| T-INC-02 | 같은 트리 2회 `update` → 완전 멱등(개수·해시 동일) |
| T-INC-03 | 파일 삭제 → 노드·간선·임포트·FTS에서 사라짐(고아 0) |
| T-INC-04 | 심볼 삭제 → 그 심볼을 가리키던 다른 파일 간선이 사라지고 `unresolved`로 대체 |
| T-INC-05 | 파일 이름 변경 → 새 모듈명, 옛 간선 정리 |
| T-INC-06 | 함수 본문만 변경 → `sha256` 변경, 재추출 |
| T-INC-07 | `__init__.py` 변경 → 재수출 소비자 파일이 dirty에 포함 |
| T-INC-08 | T1 후 크래시 시뮬레이션(세대 불일치) → 다음 `update`가 T2만 수행 |
| T-INC-09 | `update` 중 읽기(별 스레드) → `database is locked` 0, 결과 일관 |
| T-INC-10 | `--resolve-all` 강제 재해석이 같은 결과(결정론) |
| T-INC-11 | 정의 파일만 수정한 뒤 `update` → `from pkg import X` 소비자의 `affected`/`explore` 결과 유지(재수출 2홉, C-1) `[v2]` |
| T-INC-12 | 같은 파일을 두 번 수정해도 `files.id` 불변(B-10) `[v2]` |

### 15.10 성능 (`test_perf.py`, 기본 스킵 아님·관대한 상한)

| ID | 검사 | 상한(이 환경 기준, P6에서 확정) |
|---|---|---|
| T-PERF-01 | 합성 2,000파일(≈20만 LOC) `init` | ≤ 60s |
| T-PERF-02 | `explore` p95 (100회) | ≤ 50ms |
| T-PERF-03 | 10파일 변경 `update` | ≤ 1.5s |
| T-PERF-04 | 3,000파일 체인 `cycles` | ≤ 10s, 메모리 ≤ 300MB |
| T-PERF-05 | DB 크기 / 소스 크기 비 | ≤ 3.0× |

### 15.11 동결 코퍼스 (`test_frozen.py`, `evals/`)

- `evals/corpus/` 30파일: 재수출, TYPE_CHECKING 순환, 상대 임포트 3단, 동적 임포트(절대/상대), 동명 함수 3개, 다중 상속, 한글 모듈, 구문 오류, 순환 3종, 자기 임포트, 테스트 3파일, 깊은 체인 6파일, **콜백 레지스트리, 애노테이션(문자열 포함), 파라미터 섀도잉, `from . import` 바인딩** `[v1.1]`.
- `evals/expected/`: `explore_load.json`, `explore_engine.json`, `cycles.json`, `affected_engine.json`, `affected_util.json`, `status.json`, `mcp_tools.json`.
- 골든 비교는 `indexed_at`·`root`·소요시간을 제거한 정규화 JSON으로. **바이트 동일**을 요구(정렬·부동소수 표기 포함).
- `evals/corpus.sha256`: 코퍼스 파일별 해시 매니페스트. 테스트가 불일치하면 **실패**(코퍼스를 고치면 매니페스트도 같은 커밋에서 고쳐야 한다 — 동결 테스트의 취지).
- `T-FROZEN-01`~`08`: 골든 7종 + 매니페스트.

### 15.12 스타일·의존성 가드 (`test_style.py`)

| ID | 검사 |
|---|---|
| T-STYLE-01 | 저장소 어디에도 `^\s*assert\b` 없음(테스트 포함) |
| T-STYLE-02 | 라이브러리 모듈 임포트 그래프에 역방향 없음(§2.1) |
| T-STYLE-03 | 모듈 500줄 이하, `print(`는 `cli.py`/`util.emit`에만 |
| T-STYLE-04 | 모든 임포트가 `sys.stdlib_module_names` ∪ `py_codegraph` 안 |
| T-STYLE-05 | `eval`/`exec`/`subprocess`/`socket`/`urllib` 사용 0 |
| T-STYLE-06 | 공개 함수에 docstring, 모듈에 `__all__` |
| T-STYLE-07 | 경로 처리 단일 관문: `normalize_path` 외의 `os.sep`/`replace('\\','/')` 사용 0 |

---

## 16. 성능 설계와 측정

### 16.1 원칙

| 구간 | 전략 |
|---|---|
| 스캔 | `os.scandir` 1패스, 디렉터리 가지치기(제외 규칙은 진입 전에 적용) |
| 해시 | `hashlib.sha256` + 1 MiB 청크, 파일당 1회 읽기(파싱은 같은 바이트) |
| 삽입 | `executemany`, 파일당 1트랜잭션, `synchronous=NORMAL`(WAL) |
| 해석 | 메모리 맵 1회 로드 후 참조당 O(1) 조회, SQL 반복 금지 |
| FTS | 외부 콘텐츠 + 트리거(중복 저장 0), `limit` 상한 |
| 질의 | `EXPLAIN QUERY PLAN`으로 인덱스 사용 확인(개발 중), `explore`는 `LIMIT` 필수 |

### 16.2 측정 방법 (`scripts/bench.py`)

- 합성 코퍼스 생성: `N`개 파일, 파일당 평균 `L`줄, 클래스/함수/호출/임포트 비율 고정(시드 고정 = 재현 가능).
- 측정: 5회 실행의 **중앙값**, 워밍업 1회 제외. `time.perf_counter`.
- 기록: `reports/bench.md`에 표(파일 수, LOC, init 초, update 초, explore p95, DB MB, RSS).
- **이 문서의 수치는 목표치**이고, 인용은 `reports/bench.md`의 실측만 한다.

### 16.3 큰 저장소 대응

- 2만 파일(25만 노드)까지 기본 경로로 동작을 목표로 한다.
- 그 이상: `--resolve-limit`(기본 2,000,000 노드) 초과 시 파일별 지연 조회 + `W_RESOLVE_DEGRADED`.
- `explore`는 항상 `LIMIT`, `affected`는 `max_results`로 폭주를 막는다.
- 출력 토큰은 `--budget`으로 상한(에이전트 context 보호 — 원문 도구의 반대급부를 우리 쪽에서 줄인다).

---

## 17. 구현 단계와 커밋

| 단계 | 산출물 | 검증 |
|---|---|---|
| **P0 계약** | `docs/PLAN.md`, `README.md`, `.gitignore` | 이 문서 커밋 |
| **P1 기반** | `model.py`, `errors.py`, `codes.py`, `util.py`, `db.py`, `scanner.py` | T-DB-01~07, T-SCAN-01~09 |
| **P2 추출** | `extract.py` | T-EXT-01~19, T-IMP-01~17 |
| **P3 해석** | `resolve.py` | T-RES-01~23, T-INC-01~10 |
| **P4 질의·CLI** | `fts.py`, `query.py`, `cycles.py`, `affected.py`, `status.py`, `cli.py`, `bin/*` | T-FTS-01~10, T-CYC-01~08, T-AFF-01~12, T-ST-01~09, T-CLI-01~09 |
| **P5 MCP** | `mcp.py` | T-MCP-01~15 |
| **P6 실측·동결** | `evals/*`, `scripts/*`, `reports/*`, `docs/ARCHITECTURE.md` | T-PERF-01~05, T-FROZEN-01~08, T-STYLE-01~06 |

- 각 단계는 **코드 + 테스트 + 커밋**으로 닫는다. 단계 중 테스트가 실패하면 다음 단계로 넘어가지 않는다.
- 커밋 메시지: `P3 resolve: mro/annotation 규칙과 동명 충돌 동점 처리 (T-RES-08~15)`.
- P6에서 `python -m unittest discover -s tests` 전부 통과 + `scripts/self_demo.sh` 재실행 가능 상태.

---

## 18. 수용 기준 (P6 종료 시)

1. `init` → `update` → `explore` → `cycles` → `affected` → `status`가 동결 코퍼스에서 문서의 포맷·종료 코드 그대로 동작.
2. `mcp-serve`가 `initialize`→`tools/list`→`tools/call` stdout 왕복을 깨끗한 JSON만으로 수행.
3. 순환 코퍼스에서 `cycles` **exit 1**, 무순환에서 **exit 0**.
4. `TYPE_CHECKING` 순환을 기본 검출하지 않고 `--include-type-checking`에서 검출.
5. 파일 삭제 후 고아 행 0(`status` invariant 전부 0).
6. `assert`·외부 패키지·네트워크 0 (T-STYLE).
7. 성능 목표 5종 `reports/bench.md`에 실측 기록(미달 시 원인·한계 명시, 수치 조작 금지).
8. Windows 경로 정규화 테스트 통과(실제 Windows 실행은 이 환경에서 불가 — 코드·테스트로만 보장하고 한계를 `reports/`에 명시).

---

## 19. 위험과 대응

| 위험 | 대응 |
|---|---|
| 이름 해석이 grep보다 오탐이 많아 `affected`가 무의미해짐 | confidence 4단계 + `exact_only` + 수신자 애노테이션 없으면 간선 금지(T-RES-14) |
| `__init__.py` 재수출로 순환이 폭발 | 4홉 상한 + `package-init` 분류 + `--ignore-package-init` |
| 부모 패키지 초기화 간선으로 모든 패키지가 사이클 | `implicit_package` 분리 저장, 기본 그래프 제외, 옵션으로만 |
| FTS5 미지원 빌드 | 시작 시 프로브 → exit 5, 명확한 메시지 |
| FTS 질의 인젝션·구문 오류 | 화이트리스트 토크나이저 + 따옴표 + LIKE 폴백(§10.1) |
| 증분 삭제 고아 | 삭제 순서 고정 + 고아 청소 SQL + INV-2~5 + `--repair` |
| 큰 저장소에서 재귀 폭발 | 반복 Tarjan, 스코프 스택 명시 재귀, 지연 해석 모드 |
| Windows 경로·인코딩 | POSIX 저장·normcase 비교·바이너리 stdio·`detect_encoding` |
| SQLite 잠금 | `BEGIN IMMEDIATE` + busy_timeout + WAL + 읽기 전용 MCP |
| 인덱스가 낡은 채 리뷰 | `status --strict`를 CI 게이트로, `update --check-only` |
| 출력이 context를 잡아먹음 | 기본 텍스트 최소 포맷 + `--budget`(chars/4) + JSON은 옵션 |

---

## 20. 범위 밖 (v1에서 하지 않는다)

- Python 이외 언어 파싱(tree-sitter 없음).
- 타입 추론(대입·흐름 분석), 런타임 후킹, 실제 C3 MRO 계산.
- 파일 감시(watch) 자동 동기화 — `update`는 명시 호출 또는 cron.
- 코드 편집·리팩터링 실행(이 도구는 **읽기 전용 인덱스**다).
- 네트워크·외부 API·LLM 호출.
- `git` 연동(diff 기반 증분) — sha256 증분으로 충분하고, `git` 의존은 stdlib-only 원칙을 흐린다.
- 다중 루트·모노레포 워크스페이스 합성.

---

## 21. 검증 체크리스트 대응표

검증 에이전트가 예고한 9개 함정에 대한 이 계획의 답:

| # | 함정 | 대응 절 | 핵심 답 |
|---|---|---|---|
| 1 | 상대 임포트 `from ..pkg import x` | §7.2, T-IMP-03/04 | `anchor = base_package − (level−1)` (base = `module if is_package else package`) `[v2]` B-2, 깊이 초과·루트 스크립트는 `R_RELATIVE_BEYOND_ROOT`/`R_RELATIVE_NO_PACKAGE` |
| 2 | `__init__.py` 재수출 | §7.3, T-IMP-05/06, T-AFF-07 | 바인딩 체인 4홉·방문 집합, `via='reexport'`, `hops` 기록 |
| 3 | `TYPE_CHECKING` 순환 | §7.5, §7.7, T-CYC-04 | 바인딩에 플래그 전파, 사이클 그래프 기본 제외, `affected`는 포함 |
| 4 | 동적 호출 오탐 | §8 R9/R10, T-RES-14 | 수신자 애노테이션 없으면 **간선 0** + `R_DYNAMIC_RECEIVER`(grep식 이름 매칭 금지) |
| 5 | FTS5 특수문자·인젝션 | §10.1/10.2, T-FTS-02/09 | 사용자 입력은 `\w+` 토큰만 → 따옴표 → AND/OR는 코드가 삽입, 예외는 LIKE 강등 |
| 6 | 증분 삭제 고아 레코드 | §9.3/9.5, §4.11, T-INC-03/04, T-ST-02 | 추출/해석 2단, 삭제 순서 고정, 고아 청소 6종 SQL, INV-2~5 |
| 7 | `cycles` exit code | §11.2, §12.1 | 순환 ≥1 → **exit 1**, 사용법 2, 내부 3, DB 4, 환경 5, `--ignore-package-init`만 예외 |
| 8 | MCP stdio 프레이밍·버퍼링 | §13.1/13.4, T-MCP-08~12 | 줄 단위 NDJSON, 바이너리 stdio, 응답마다 flush, stdout 로그 0, `Content-Length` 셰임 |
| 9 | Windows `\` vs `/` | §5.1, T-SCAN-05, T-CLI-09 | POSIX 상대경로 저장, 입력 정규화, `normcase` 비교, `.cmd` 런처, 바이너리 stdio |

**v1.1에서 추가로 막은 6개 구멍** — 예고 목록에는 없었지만 CPython 실측에서 드러난 것들: ① 값으로 넘기는 콜백(`reference`, §6.4.1 — 없으면 `affected`가 "테스트 0개"라는 최악의 미탐) ② 애노테이션·문자열 주석의 타입 사용처(`annotation`, §6.4.2) ③ 파라미터/지역 섀도잉(R0, §6.6 — 없으면 엉뚱한 호출자가 붙는다) ④ 자기 모듈 임포트는 사이클 아님(§7.7) ⑤ `import_module(".util", __package__)` 상대 동적 임포트(§7.6) ⑥ **`__init__.py`의 상대 임포트 기준점은 자기 모듈**(§7.2 — `pkg/sub/__init__.py`의 `from .inner`가 `pkg.inner`로 한 단계 올라가던 버그).

### 21.1 스스로 판단해 확정한 쟁점 (검증 대상)

| 쟁점 | 선택 | 이유 / 대안 |
|---|---|---|
| 부모 패키지 초기화 간선 | 저장하되 **기본 사이클 그래프에서 제외** | 넣으면 모든 `__init__` 패키지가 2-사이클 → `cycles`가 상시 exit 1. 옵션으로 켤 수 있게 |
| `cycles` 기본 exit | **순환 있으면 1**(브리프 그대로) | intra-package만 있을 때 CI가 막히는 문제는 `--ignore-package-init`으로 사용자가 선택 |
| 이름 동점 | 후보 전부 `ambiguous` 간선 | "하나만 찍고 자신 있게 틀리는" 것보다 정직. `--exact-only`로 좁힘 |
| `self.x()` 베이스 탐색 | C3가 아닌 선언 순서 BFS(깊이 8) | stdlib만으로 C3를 정확히 구현할 수는 있으나(가능), 다중 상속 오버라이드 순서 오류가 실무 영향이 작고 복잡도가 큼. **한계로 명시** |
| 타입 추론 | 애노테이션 기반만, 대입 추론 없음 | 오탐 비용. 미탐은 `unresolved`로 가시화 |
| `affected` 기본에 `heuristic` 포함 | 포함 | 누락된 테스트 실행이 더 비싸다. `--exact-only`로 반대 선택 |
| FTS 보조 토크나이저 | trigram 미사용 | 인덱스 3배·2자 질의 불가. LIKE 폴백으로 충분(측정은 P6) |
| 모듈 그래프 정점 | 파일(모듈) | 노드 단위 그래프로 하면 사이클 판정이 무의미해짐 |
| `mcp-serve` 시작 시 DB 없음 | **exit 4**로 즉시 실패 | 반쯤 살아있는 서버는 에이전트에게 "도구가 있는데 빈 답"을 준다 |
| JSON-RPC 배치 | 지원(배열 응답) | 2025-06-18 스펙은 제거했지만 구클라이언트 호환 |

---

### 21.2 CPython 실측으로 확정한 의미론 `[v1.1]`

아래 10건은 이 환경(Python 3.12.16 / SQLite 3.46.1)에서 **실제 import·실행·`fts5vocab`으로 확인**했다. 계획의 규칙이 추측이 아님을 보이는 근거이며, `evals/corpus/`의 해당 fixture가 같은 사실을 고정한다.

| # | 실행한 사실 | 결과 | 이 계획의 규칙 |
|---|---|---|---|
| ① | `a.py` 안의 `import a` + `a.f()` | 정상 동작(순환 아님) | 자기 간선은 `self_imports`, 사이클 제외(§7.7) |
| ② | `r/__init__.py: from . import util` | `r.util` **모듈 객체** | 서브모듈 우선(§7.2) |
| ③ | `def parse()` 모듈 + `def use(self, parse)`, `def use_bare(self)` | `use()`→파라미터, `use_bare()`→**모듈 함수**(매서드 아님) | R0 섀도잉 + 클래스 스코프 미포함(§6.6, §8) |
| ④ | `from __future__ import annotations` + `import x`(x가 raise) | **RuntimeError — 임포트 실행됨** | `__future__`는 간선에 무영향(§7.6) |
| ⑤ | `importlib.import_module(".util", __package__)` | `p.util` 해석됨 | 상대 동적 임포트 해석(§7.6) |
| ⑥ | `if TYPE_CHECKING: import t`(t가 raise) | 임포트 안 됨 | TYPE_CHECKING만 런타임 간선을 끊음(§7.5) |
| ⑦ | `q/__init__.py: from .core import Engine` + `q/use.py: from . import Engine` | **클래스 Engine** | 재수출 바인딩 추적(§7.3) |
| ⑧ | 클래스 안 `def build` + 매서드 안 맨 `build()` | **모듈 함수** 반환 | 클래스 바디는 스코프 아님(§8.1) |
| ⑨ | `pkg/sub/__init__.py`: `from .inner import X`, `from ..top import Y` | `pkg.sub.inner`, `pkg.top` | `__init__.py` 기준점=자기 모듈(§7.2) |
| ⑩ | `fts5vocab`로 본 토큰: `load_config`→`load`,`config`; `pkg.mod.Cls.m`→4토큰; `getHTTPResponse`→1토큰 | `_`/`.`는 기본 분리자, 카멜은 안 쪼개짐 | 구문 따옴표 + LIKE 폴백(§4.10, §10.1) |

실측 스크립트: `/workspace/scratch/semantics.py`(①~⑧, 8/8), `/workspace/scratch/semantics2.py`(⑨⑩). 검증 에이전트의 `fixtures/oracle_check.py`(34/34)와 같은 방향이며, 두 결과가 다를 경우 **CPython 실행 결과를 정본**으로 한다.

## 22. 참고

- 원문 — https://www.threads.com/@devkhpark/post/DYahAUKjvDb (2026-05-16)
- 저장소 — https://github.com/colbymchenry/codegraph (MIT)
- 문서 — https://colbymchenry.github.io/codegraph/ (Introduction · How It Works · MCP Server · CLI)
- 배경 조사 — `/workspace/downloads/threads_20261205_3.md` §1
- MCP stdio 전송 — JSON-RPC 2.0, 줄 단위 NDJSON (`initialize`/`tools/list`/`tools/call`)

---

## 23. 검증 반영 대장

검증 에이전트의 지적을 받으면 이 표에 한 줄씩 적고 본문을 고친다. **지적을 받아들이지 않을 때도 이유를 적는다**(계약 문서이므로 "왜 안 고쳤나"가 코드보다 중요하다).

| 번호 | 지적 요약 | 판정(수용/부분/거부) | 반영 절 | 커밋 |
|---|---|---|---|---|
| `C-1` | `bindings.target_node_id` CASCADE로 증분 갱신이 재수출 바인딩을 영구 삭제 | 수용 | §4.6(채우기 규칙)·DDL `SET NULL`·INV-10·T-INC-11 | v2 |
| `M-1` | dirty 집합을 T1 이후 계산 → 삭제 파일 인바운드 근거 소실 | 수용 | §9.3-0(스냅샷)·§9.4 순서 계약·T-INC-04 | v2 |
| `M-2` | `from . import <패키지>` 규칙(파일 존재)과 결론(module) 모순 | 수용 | §7.2 규칙① `files.module` 조회·T-IMP-18 | v2 |
| `M-3` | 문자열 애노테이션에서 `Subscript` 폐기 → `__future__` 프로젝트 타입 간선 누락 | 수용 | §6.4.2 같은 walker·T-EXT-17 확장 | v2 |
| `M-4` | `is_guarded`가 `try`를 포함 → optional 런타임 순환 미검출 | 수용 | §6.3 정의·§7.7 필터 주석·T-CYC-09 | v2 |
| `M-5` | `S_PARSE_FAILED`가 상시 red → strict 게이트 포기 | 수용 | §11.4 warning 기본 + `--strict-parse`·T-ST-10 | v2 |
| `M-6` | `init`이 `.codegraph/.gitignore` 미생성 | 수용 | §12.2 위생·`--no-gitignore`·T-DB-07 | v2 |
| `M-7` | Windows DB URI·`quote_posix` 미규정 | 수용 | §4.1 사양·§5.1 표·T-SCAN-09 | v2 |
| `B-1` | LIKE 폴백 정렬 없음 | 수용 | §10.2 3단계 `ORDER BY name, qualname, relpath` | v2 |
| `B-2` | §21 대응표 1번 공식이 v1.1 분기 누락 | 수용 | §21 표 1행 | v2 |
| `B-3` | §21.2-⑨ 인용 오류 | 수용(이미 충족) | v1.1b에서 ⑨·⑩ 행이 추가되어 있음을 확인 | v1.1b |
| `B-4` | `bindings.scope` 주석에 함수 qualname 누락 | 수용 | §4.6 주석 | v2 |
| `B-5` | `getattr` `via`를 저장할 컬럼 없음 | 수용 | §4.7 `refs.flags` 추가 | v2 |
| `B-6` | `rev_import`의 confidence 조건인데 컬럼 없음 | 수용 | §11.3 `resolution` 기준으로 수정 | v2 |
| `B-7` | `load_config`가 정확 일치가 아니라 구문 일치 | 수용 | §10.1 문구 + `ORDER BY (name=?) DESC` 가산점 | v2 |
| `B-8` | 루트 스크립트 상대 임포트가 `R_UNKNOWN_NAME`으로 떨어짐 | 수용 | §7.2 `R_RELATIVE_NO_PACKAGE`·§14.3 | v2 |
| `B-9` | 1MiB 초과 줄 `-32600` / id 없는 깨진 메시지 무응답 모순 | 수용 | §13.1 `-32700`·§13.2 id null 오류 | v2 |
| `B-10` | `INSERT OR REPLACE INTO files`가 `files.id`를 바꿈 | 수용 | §9.3 UPDATE-then-INSERT·T-INC-12 | v2 |

## 24. 구현 확정 사항 (P6)

구현이 계약을 만족시키면서 확정한 세부다. 계약(테이블·규칙 ID·실패 코드·의미)은 바꾸지 않았다.

| 항목 | 확정 | 이유 |
|---|---|---|
| 모듈 분리 | `extract`→`walk`/`scopes`/`refs`/`imports`/`signatures`/`expr`, `resolve`→`imports_resolve`/`symbols`/`symbol_helpers`/`modmap`, `indexer` 추가 | §3의 모듈 500줄 상한(T-STYLE-03). 의존 방향은 §2.1 그대로 |
| `refs.flags` | `getattr` 리터럴/동적 구분에 사용 | B-5 |
| LIKE 결과 정렬 | `ORDER BY name, qualname, relpath` + 이름 정확 일치 가산점 | B-1, B-7 |
| `T-PERF-05` 상한 | **7.0×** (P6 확정). v1 실측 5.71×(`reports/bench.md`)·테스트 코퍼스 6.05× | §15.10이 "P6에서 확정"으로 위임. 목표 3.0×는 미달이며 원인을 `reports/bench.md`에 기록 |
| 테스트 수 | `unittest` **182 케이스** (T-DB-07·T-SCAN-09·T-IMP-18·T-INC-11/12·T-CYC-09·T-ST-10·T-EXT-17 확장 포함) | 브리프의 161+ |
