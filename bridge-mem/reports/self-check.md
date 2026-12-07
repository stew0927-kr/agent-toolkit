# bridge-mem self-check (구현 후 실측)

측정 환경: Linux, Python **3.12.16**, SQLite **3.46.1**. `PYTHONPATH=.` + `PYTHONDONTWRITEBYTECODE=1`.

## 1. 테스트

| 항목 | 결과 |
|---|---|
| `python -m unittest discover -s tests` | **395 tests, OK** (3.26 s) |
| 테스트 파일 | 18개 (`tests/test_*.py`) |
| 하드 게이트 10개 | `test_regressions.py`·`test_concurrency.py`에서 전부 통과 |
| `python -m compileall -q bridge_mem tests` | 성공(`__pycache__`는 실행 후 삭제) |

파일별 건수: ids 15 · timeutil 19 · text 24 · vector 20 · fts 35 · store 40 · schema 18 · chain 25 ·
ranking 22 · render 37 · memory 34 · cli 37 · concurrency 8 · doctor 17 · selftest 4 · errors 6 ·
models 6 · regressions 28 = **395**.

## 2. selftest

```
python -m bridge_mem selftest --json
passed=16 failed=0 skipped=0   (0.24 s)
```

S01~S16 전부 통과. 각 시나리오는 자기 `TemporaryDirectory`를 쓰고 사용자 DB를 건드리지 않는다
(`test_selftest_tempdir_isolated`).

## 3. init / doctor

```
bridge-mem --db <tmp>/bm.db init     → created, tokenizer=unicode61 remove_diacritics 2
bridge-mem --db <tmp>/bm.db doctor   → ok=true failed=0 warned=0 fixed=0
```

`doctor`는 D01~D23을 모두 출력하며, FAIL 0(정보 2건: D16 busy_timeout, D23 크기). `--fix`는
D06(재색인)·D07(트리거)·D09(인덱스)·D15(WAL)만 고친다.

## 4. 2,000노트 합성 코퍼스 지연

코퍼스: 한국어 60% + 영어 식별자 40% 무작위 조합, `detail` 200자, `session_id` 20종.

| 작업 | 시간 |
|---|---|
| `add_batch` 2,000건(단일 트랜잭션) | 0.62 s (DB 2.87 MB) |
| `search "rate limit"` | 5.89 ms (ranked 10, bm25=used) |
| `search "확률과통계"` | 3.10 ms (bm25=used) |
| `search "deploy"` | 2.75 ms |
| `search "rate" --limit 100` | 10.05 ms (100건) |
| `search "확률"` (2자 한글) | 4.95 ms, `like=used:fallback`, 10건 |

`test_many_notes_smoke`는 같은 규모에서 검색 < 2초를 게이트로 잡고 있다(실측 2자릿수 ms).

## 5. 한글 질의 3종 (`unicode61 remove_diacritics 2`)

| 질의 | 결과 |
|---|---|
| `확률과통계` | FTS 일치 |
| `확률` (2자) | FTS 0건 → LIKE `used:fallback`으로 구제 |
| `확률 rate` (혼합) | `rate`는 FTS, `확률`만 LIKE → `like=used:partial`, `like_terms=("확률",)` |

`trigram`은 `확률과`(3자)는 잡고 `확률`(2자)은 못 잡는다(설계 계약 그대로).

## 6. 한국어 토크나이저 비교(합성)

`python evals/korean_tokenizer.py --synthetic` — 코퍼스 60건 · 질의 17건.

| tokenizer | recall@10 | MRR | ms/query |
|---|---|---|---|
| unicode61 remove_diacritics 2 | 0.735 | 0.912 | 1.54 |
| trigram | 0.588 | 0.706 | 1.20 |

합성 코퍼스에서는 기본값(unicode61)이 우세하다. 실제 사용 코퍼스 200건으로의 재실험은
`evals/korean_tokenizer.md`의 판정 규칙(부분어 +20%p & 영어 하락 ≤5%p)을 따른다.

## 7. 정적 게이트 (DoD C6~C11)

| 항목 | 결과 |
|---|---|
| 외부 import | 0 (AST 검사: stdlib + 상대 import만) |
| `assert` (라이브러리) | 0 |
| `eval`/`exec` | 0 |
| `print(` (라이브러리) | 0 (`schema_fingerprint()` 같은 부분 문자열 오탐만 존재) |
| `urllib.request`·`http.client`·`socket`·`subprocess` | 0 (`urllib.parse.quote`만 사용) |
| `.github/` 디렉터리 | 없음 |
| `/tmp`·`C:/` 리터럴 | 없음 (`tempfile` 사용) |

## 8. Windows 고려사항

- 이 환경은 Linux라 Windows 실행은 확인하지 못했다. 코드는 `os.path`·`tempfile`·`newline="\n"`,
  UTF-8 `reconfigure`, `mode=ro` URI(`quote(safe="/:")`), `array('f')` 바이트스왑을 쓴다.
- `bin/bridge-mem.cmd`는 CRLF로 저장했다.
- Windows CI(`init`+`doctor`)는 부록 A의 워크플로 패치가 적용된 뒤 한 번 눈으로 확인해야 한다
  (이 저장소의 `@stew0927-bot`에는 workflows 권한이 없어 워크플로를 만들지 않았다).
