# bridge-mem RUNBOOK

## 1. "검색이 비었다"

순서대로 확인합니다. **빈 결과는 오류가 아닙니다**(exit 0). 먼저 "정말 없음"과 "못 봄"을 나눕니다.

```bash
bridge-mem --db <db> stats            # notes=0 이면 기억이 비어 있다
bridge-mem --db <db> doctor           # D05~D07, D20 확인
bridge-mem --db <db> search "질의" --json | python -m json.tool   # channels 를 본다
```

| `channels` 관찰 | 의미 | 조치 |
|---|---|---|
| `bm25: "skipped:no_fts"`, `like: "used"` | `init --no-fts` DB | 의도된 저하. 필요하면 새 DB에 `init` 후 노트 재생 |
| `bm25: "used"`, `ranked: []` | 색인에 그 어절이 없다 | 다른 어절/부분어로 질의. 한국어 한계는 README §한계 1 |
| `like: "used:fallback"` | FTS 0건 → LIKE 구제 | 정상. 결과가 적으면 trigram DB 검토(`evals/korean_tokenizer.md`) |
| `cosine: "skipped:no_vectors_in_db"` + `BM-W101` | 벡터가 없다 | `add --vector`로 넣거나 어휘 단독 사용 |
| `cosine: "truncated"` + `BM-W102` | 스캔 상한 도달(순위가 최신 편향) | `--vector-scan-limit` 상향 |
| `like_terms` 비어 있고 `zero` 없음 | 질의 용어가 전부 매칭 | 정상 |

그래도 비면 `chain --tail --before 10`으로 실제 저장된 요약을 눈으로 확인합니다.

## 2. "DB가 남의 것"

증상: `BM-S404: not a bridge-mem database (...)` / exit 6.

```bash
python - <<'PY'
import sqlite3
con = sqlite3.connect("file:<db>?mode=ro", uri=True)
print("application_id", hex(con.execute("PRAGMA application_id").fetchone()[0]))
print("user_version", con.execute("PRAGMA user_version").fetchone()[0])
print([r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")])
PY
```

- `application_id != 0x424D454D` → **그 파일은 다른 도구의 것**입니다. `init`도 `init --reset`도 실행하지 마세요(이 도구는 파일을 바꾸지 않고 `BM-S404`로 거절합니다). `doctor`도 읽기 전용으로 신원만 보고 `D00`으로 끝납니다(바이트·WAL·트리거·인덱스 불변).
- `application_id == BMEM`인데 `corrupt` → 반쪽 초기화이거나 스키마가 다릅니다. `meta.schema_fingerprint`를 확인하고, 필요하면 `init --reset --yes`(백업 필수).
- `user_version > 1`(`future`) → 더 새 bridge-mem이 만든 DB입니다. 도구를 업그레이드하거나 다른 `--db`를 쓰세요.

## 3. "FTS가 어긋났다"

증상: `BM-I602`, `doctor` D06 FAIL(개수 또는 매핑 불일치), 검색이 일부 노트를 못 찾음.

```bash
bridge-mem --db <db> doctor --json            # D06 detail 확인
bridge-mem --db <db> doctor --fix             # 전체 재색인(D06) + 트리거/인덱스/WAL
bridge-mem --db <db> doctor                   # FAIL 0 확인
```

- 복구는 `'rebuild'`가 **아닙니다**. 독립 FTS 표에서 `INSERT INTO notes_fts(notes_fts) VALUES('rebuild')`는 삭제된 행을 되살리지 못합니다(실측). `doctor --fix`는 `DELETE` 후 `notes`에서 전체 재삽입을 합니다.
- 트리거가 사라진 DB에서는 `add`가 1행 확인에서 실패해 **롤백**됩니다("저장됐는데 검색 안 됨"이 생기지 않음). `--fix`의 D07이 트리거를 되살립니다.
- `--no-fts` DB에 FTS 표/트리거가 남아 있으면 D07 FAIL입니다. `--fix`가 제거합니다(의도한 저하 모드 유지).

## 4. 백업·복구

```bash
# 일관 스냅샷(WAL 포함)
python -c "import sqlite3; s=sqlite3.connect('<db>'); d=sqlite3.connect('<dst>'); s.backup(d); d.close(); s.close()"

# 복원
cp <bak> <db>          # -wal/-shm 이 남아 있으면 함께 지운다
python -c "import sqlite3; print(sqlite3.connect('<db>').execute('PRAGMA integrity_check').fetchone())"
```

- `.db`만 복사하면 `-wal`의 최근 커밋을 잃습니다. 반드시 `backup()` 또는 세 파일 동시 복사.
- `init --reset --yes` 순서: ① 읽기 전용 신원 확인(남의 DB면 `BM-S404`) ② `close_hooks`(같은 프로세스의 연결 닫기) ③ **사용 중 검사** ④ `.bak-<UTC>` 백업 성공 ⑤ `-wal`/`-shm` 삭제 ⑥ 원본 삭제 ⑦ 새 init. 어느 단계에서 실패해도 원본은 남습니다.
- **사용 중 검사**: `-shm`/`-wal`이 남아 있거나 `BEGIN IMMEDIATE`를 잡을 수 없으면 `BM-S501`로 중단합니다. 다른 프로세스를 모두 종료한 뒤 다시 실행하세요. 정말 아무것도 실행 중이 아닌데 `-shm`/`-wal`만 남았다면(크래시 잔여물) 그 두 파일을 지우고 재시도합니다.
- **알려진 구멍**: 문장을 한 번도 실행하지 않은 `sqlite3.connect()`는 `-shm`도 락도 만들지 않아 탐지되지 않습니다. 다중 프로세스 환경에서 `--reset`은 모든 프로세스를 종료한 뒤에만 쓰세요.

## 5. 락 경합 (`BM-S501`, exit 5)

- 쓰기는 `BEGIN IMMEDIATE` + `busy_timeout=5000` + 재시도 3회(50/150/400ms)입니다.
- 오래 잡고 있는 프로세스를 찾아 정리하거나 잠시 후 재시도하세요. **거짓 성공으로 바꾸지 마세요.**
- 읽기는 WAL이라 쓰기 중에도 됩니다.

## 5-1. 읽기 전용 매체 (`BM-S407`, exit 6)

증상: `BM-S407: database is on read-only media or in a read-only directory` — 읽기 명령도 실패.

- 원인은 WAL의 `-shm` 생성 실패입니다(디렉터리에 쓰기 권한이 필요). **손상이 아닙니다.**
- `--immutable`로 엽니다: `bridge-mem --db <db> stats --immutable`(최근 `-wal` 커밋은 안 보일 수 있고 `BM-W116`이 붙습니다).
- DB를 계속 쓰려면 디렉터리에 쓰기 권한을 주세요.

## 6. 체인 손상 (`BM-I601`, D10/D11)

- `add`가 `BM-I601`로 거절하면 **새 노트를 넣지 마세요**(손상이 커집니다). 머리가 2개 이상이면 `add`는 항상 거절하고, `stats`/`search`/`chain`은 `BM-W105`로 알립니다.
- 꼬리 ULID가 2100년을 넘으면 `doctor` D24가 FAIL입니다(`add --id`는 이제 `BM-U005`로 거절하므로 새로 생기지 않습니다).
- `doctor --json`의 D10(머리 수)·D11(분기/끊김/역행/사이클)을 확인합니다.
- 백업에서 복원하는 것이 1차 처방입니다. 데이터를 살려야 하면 `.recover` 후 새 DB에 `add`로 재생하세요(이 도구에는 삭제·수정 명령이 없습니다).
