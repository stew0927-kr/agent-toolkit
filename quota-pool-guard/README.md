# quota-pool-guard

Claude Pro/Max의 **5시간 세션 한도**와 **주간 한도**를 네 개의 풀로 나눠 쓰기 위한
**배분·판정·시한부 동결** 도구다. 측정은 사람이 하고, 판정은 기계가 하며, 멈추는 일은
사람이 한다.

- 측정: `Settings > Usage`의 숫자 3개를 `snapshot`으로 옮겨 적는다(제품 화면을 긁지 않는다).
- 판정: `plan`이 주간 잔여를 4풀(`cc-interactive`·`cc-headless`·`duet-brief`·`duet-routine`)에
  나누고, `check --pool`이 호출 전에 `allow`/`hold`/`fail_closed`를 낸다.
- 정지: `freeze --pool`이 **만료 시각이 있는** 동결과 함께 "무엇을 꺼야 하는지"의
  정확한 명령 줄(체크리스트)을 낸다. 실행은 하지 않는다.
- 표준 라이브러리만 쓴다(외부 패키지 0, 네트워크 0, 로그인 0).

## 30초 시작

```bash
python -m quota_pool_guard init
python -m quota_pool_guard snapshot --weekly 64.1 --session 12 --note "월요일 아침"
python -m quota_pool_guard plan --horizon-days 7
python -m quota_pool_guard check --pool duet-routine     # exit 3이면 그 루틴은 돌리지 않는다
python -m quota_pool_guard report --format md
```

설치 없이 저장소 안에서 돈다: `python -m quota_pool_guard ...` 또는 `bin/quota-pool-guard`
(POSIX) · `bin\quota-pool-guard.cmd`(Windows). `pip install .`은 선택이며 강제가 아니다
(`pyproject.toml`, 의존성 0).

## 명령

| 명령 | 무엇 | 쓰기 |
|---|---|---|
| `init` | 원장 생성/확인(표 14·뷰 7·트리거 58) | 예 |
| `snapshot --weekly PCT [--session PCT] ...` | 측정값 1건 기록(중복은 dedupe) | 예 |
| `snapshot --ingest SOURCE [--path P]` | `budgetctl`·`headless`·`prefix-guard`·`cron-guard`에서 이벤트 수집(읽기 전용) | 예(이벤트) |
| `snapshot --list [--limit N]` | 최근 스냅샷 | 아니오 |
| `burn [--days N]` | 일별 소모·기저·급증·소진 예측 | 아니오 |
| `plan [--horizon-days N] [--dry-run]` | 풀별 배분 계획(`sum(budget)==잔여`) | 예 |
| `check --pool POOL [--est-ppm N] [--no-write] [--allow-stale] [--explain]` | 호출 전 판정 | 조건부 |
| `freeze --pool POOL (--minutes N \| --until ISO) --reason TEXT [--with-breaker NAME]` | 시한부 동결 + 체크리스트 | 예 |
| `unfreeze (--pool POOL \| --hold ID \| --all) --reason TEXT` | 해제(1회) | 예 |
| `report [--since 7d\|24h\|ISO] [--format md\|json] [--out PATH] [--record]` | 리포트(9절) | `--record`만 |
| `doctor` | 자기 점검 D01~D22 | 아니오 |
| `selftest [--keep]` | 자기 검증 S01~S12(임시 디렉터리) | 임시 |
| `--version` | 버전 | 아니오 |

공통 옵션: `--config` · `--db` · `--json`(stdout에 봉투 1개) · `--actor` · `--deadline SEC` · `--verbose`.
환경변수: `QPG_CONFIG` · `QPG_DB` · `QPG_ACTOR` · `QPG_JSON=1` · `NO_COLOR`.
`--db` > `QPG_DB` > 설정 `db_path` > `~/.quota-pool-guard/qpg.db`.

## 종료 코드

| 코드 | 뜻 |
|---:|---|
| 0 | OK (allow · 해제/no-op · doctor 전부 OK 포함) |
| 1 | 사용법/설정 오류, doctor WARN |
| 2 | 내부 오류(데드라인 초과 포함) |
| 3 | **hold**(정책이 막았다 — 기다리면 풀린다) |
| 4 | **fail_closed**(판정 불가 — 사람이 고쳐야 한다) |
| 5 | 저장소(원장 없음·잠김·손상) |
| 6 | 무결성(체인·append-only·doctor FAIL) |
| 7 | selftest 실패 |
| 130 | 중단(Ctrl-C) |

## 판정 규칙 요약

- **사다리**: 주간 잔여 ≥30% `normal` · 15~30% `guarded` · 5~15% `tight` · <5% `critical`
  (경계는 아래 단계가 이긴다).
- **배분**: 가중치(40/30/20/10%) × 사다리 계수(guarded에서 brief ×0.5·routine 0, tight에서
  duet 0, critical에서 headless·duet 0) → 남는 몫은 대화형으로. `sum(budget) == 주간 잔여`.
- **`cc-interactive`는 최후 보호**: 다른 풀이 모두 hold여도 대화형은 열려 있다(`QPG-R10`,
  경고 `QPG-W020`). 예외는 사람의 명시 동결(`R07`)과 풀 비활성(`R08`)뿐이다.
- **세션(5h)**: 사용 80% 이상 `high`(다른 풀 hold `R04`), 95% 이상 `critical`(`R05`).
  세션 값이 없으면 축을 조용히 생략한다(경고 없음). 오래되었으면 `QPG-W004`.
- **급증**: 하루 소모가 7일 기저의 2배 **그리고** 절대 하한 2%p를 넘으면 이상.
  severity가 `critical`이면 `duet-*`에 `R09` hold. 원인 후보 5개를 점수와 함께 낸다.
- **모든 홀드는 시한부**: 최대 7일, 자동 연장 없음, 만료 시각 없는 홀드는 스키마가 거부한다.

## `qpg.json`

전체 키·기본값은 `docs/PLAN.md` §2.3.1, 예시는 `examples/qpg.example.json`.
설정이 없어도 기본값으로 동작한다. 최소 예:

```json
{
  "version": 1,
  "db_path": "qpg.db",
  "display_tz": "Asia/Seoul",
  "quota": {"weekly_nano": null},
  "routines": [
    {"id": "morning-brief", "pool": "duet-brief", "tool": "duet", "job_id": null},
    {"id": "weekly-watch", "pool": "duet-routine", "tool": "cron-guard", "job_id": "weekly-watch-sun"}
  ]
}
```

## 한계 (정직하게)

1. **사용량을 읽지 않는다.** `Settings > Usage` 숫자를 사람이 옮겨 적어야 한다. 안 적으면 판정은 `fail_closed`다.
2. **비용 ≠ 쿼터.** `total_cost_usd`는 API 환산 추정이고 구독 사용량의 %가 아니다. 잔여 %는 스냅샷에서만 온다(`quota.weekly_nano` 환산은 추정 + 경고).
3. **귀속은 근사다.** 이벤트를 풀에 매핑하는 규칙(`routines`·모델)이 없으면 `pool_used`를 모르고, 그때 판정은 예산만 본다.
4. **한도를 강제하지 않는다.** 판정과 체크리스트까지다. 실제로 멈추는 것은 호출자나 사람이다.
5. **원인 후보는 후보다.** 5개 점수는 휴리스틱이며 "원인은 X"라고 단정하지 않는다.
6. **SQLite 한 호스트.** 여러 PC·폰에서 같은 원장을 쓰지 않는다.
7. **하루 경계는 `display_tz` 자정**이다. 장기간 `dt > 24h` 델타는 한 날에 몰아 넣으므로 그 날의 소모가 과대 표시될 수 있다(리포트가 `span_sec`로 알린다).

`policy.hobble_factor_ppm`(기본 +11%)의 근거는 hobble-audit `patterns.json`의
**"illustrative prior — 자체 eval 필요"** 표기 값이며, 실측도 "품질 이득 없음"도 아니다.

## 실측

- `python -m unittest discover -s tests` → **360 tests OK**(21파일, 표준 unittest, 네트워크 0,
  `ResourceWarning` 0).
- `python -m quota_pool_guard selftest` → **12/12 PASS**.
- `python -m quota_pool_guard doctor` → 새 원장에서는 `ok 20 · warn 1(D20: 주간 스냅샷 없음) ·
  fail 0`(exit 1, 의도). `snapshot`을 한 번 넣으면 exit 0.
- Windows/Linux 동일: `newline="\n"`, `pathlib` + `realpath`, `.cmd` 런처(`-X utf8`),
  `PYTHONIOENCODING=utf-8` 대비.
- 수집 입력은 **정규 파일만** 받는다(FIFO·소켓·장치는 `QPG-E309` — 읽기가 블록되지 않는다).
  오류 `detail`은 리다크션(`token=`·`api_key=`)과 제어문자 정리를 거친 뒤 출력한다.

## 구조

```
quota_pool_guard/
  errors.py units.py clock.py timeutil.py jsonio.py models.py params.py config.py
  policy.py burn.py schema.py store.py ingest.py ledger.py checklist.py report.py
  doctor.py selftest.py cli.py
bin/            POSIX·Windows 런처
docs/           PLAN.md(정본 계약) · ARCHITECTURE.md · RUNBOOK.md
examples/       qpg.example.json · snapshot.example.json · freeze.example.json
tests/          21파일 360 테스트 + support.py · workers.py
```

## 하지 않는 것

- 제품 화면·API·브라우저에서 사용량을 읽지 않는다(로그인·쿠키·스크래핑·OCR 없음).
- 한도를 강제하지 않는다. 프록시·게이트웨이가 아니다.
- `budgetctl`·`cron-guard`·`run-journal`·`circuit-guard`의 DB에 쓰지 않는다(읽기만, 명령 줄만).
- `control-room`의 코드·스키마·훅을 건드리지 않는다(필요하면 `qpg-status/1` 파일만 낸다).
- 비밀을 저장하지 않는다(API 키·토큰·프롬프트 본문 없음).
- `repos/`의 다른 도구를 import하지 않는다(파일 계약만).
