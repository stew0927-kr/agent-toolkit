# budgetctl 구현 계획 (v1.1 계약 — 감사 C-01·M-01~M-11·S-01~S-18 반영)

> **한 줄**: 예산 가드의 값은 "다 쓴 뒤 알림"이 아니라 **"쓰기 전에 거절"** 에서 나온다. `budgetctl`은 프로바이더 호출 **앞**에서 `spend + estimate > limit`을 확인하고, 통과할 때만 SQLite 장부에 **예약(`reserved`)** 행을 넣는다. 호출이 끝나면 `settle`(실측) 또는 `fail`/`void`로 닫는다. 일·월 달력 창과 롤링 창, 전역·job·model·session 스코프, 킬 스위치, 연속 실패 쿨다운을 **표준 라이브러리만으로** 강제한다.
>
> 근거: `repos/tech-archive/00-threads-automation-inbox/2026-12-05-litellm-budget-gate.md` (리서치 `4-#4`·`5-#4`), 2026-12-05 순위 7위, `rank_5.md` 74점 항목. LiteLLM 문서(`docs.litellm.ai/docs/proxy/budgets`)의 강제 지점 4개 — ① provider 호출 전 확인 ② 다중 창 동시 ③ 예약(`budget_reservation`) ④ 초과 시 거절 — 을 프록시·Postgres 없이 축소 이식한다.
>
> 배치 위치(나중에 이관): `/workspace/repos/agent-toolkit/budgetctl/`
>
> **이 문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 함수 시그니처·SQL·상태 전이·오류 코드·종료 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 코드를 먼저 고치지 말고 이 문서를 고친 뒤 커밋 메시지에 근거를 남긴다. 구현이 끝나면 이 파일을 `budgetctl/docs/PLAN.md`로 복사한다.
>
> **v1.1 (2026-12-06, 감사 `audit_plan_budgetctl.md` 반영)**: 치명 C-01과 중대 M-01~M-11, 경미 S-01~S-18을 닫았다. 계약이 실제로 바뀐 지점은 다음과 같다. ① `parse_usd`는 `str`/`Decimal`만 받고 `int`는 `BC-U008`, nano는 이름이 `*_nano`인 인자와 CLI `--est-nano`로만(C-01) ② `MoneyError`/`PricingError`가 `BudgetError` 직계(M-01) ③ §4.6.1 설정 키 표 신설(M-02) ④ `check_only`가 킬 스위치·단가 없음·저장소 불가에서도 한 행도 쓰지 않는다(M-03) ⑤ `application_id` 판정 단일화와 `sqlite3.DatabaseError` → `BC-S504` 매핑(M-04·M-06) ⑥ 부록 C 폐기, 루트 `.github/workflows/ci.yml` 패치로 대체(M-05) ⑦ `attempts.est_source`·`reservation.require_token_estimate`·기본 `calls` 창(M-10) ⑧ 테스트 시계를 `meta.testing_clock`에 바인딩(M-07) ⑨ `DriftRow.p50_ratio/p90_ratio`(M-08) ⑩ `retry_after` 창 필터(M-09) ⑪ `on_expire=void`의 `calls` 창 필수·`expired_void` 스트릭(M-11) ⑫ `doctor` 22검사, 테스트 276 목표. 각 절의 `[v1.1]` 표시와 부록 E가 그 자리를 가리킨다.
>
> **지금 하지 않는 것**: `/workspace/repos/agent-toolkit/` 안에 어떤 파일도 만들지 않는다(현재 8개 도구, `budgetctl`이 9번째가 된다). 이 계획서만 `/workspace/downloads/plan_budgetctl.md`에 쓴다.
>
> **원문과 갈라지는 지점 3개**(모두 의도적이다):
> 1. 원문 예시는 `est_usd`를 `TEXT`에 넣고 `CAST(... AS REAL)`로 합산한다. 여기서는 **정수 나노달러**로 저장·합산한다(부동소수점 오차 0).
> 2. 원문은 `gate()`의 확인과 `INSERT`가 한 트랜잭션이 아니다(TOCTOU). 여기서는 **`BEGIN IMMEDIATE` 한 트랜잭션** 안에서 만료 정리·합산·삽입을 끝낸다.
> 3. 원문은 실패 쿨다운을 규칙으로만 적는다. 여기서는 **영속 표 + 지수 백오프 + 성공 리셋**으로 구현한다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| G1 | 한도에 닿으면 **호출 전에** 거절하고, 거절 사유·스코프·창·사용액을 돌려준다 | `BudgetLedger.gate` → `GateDecision(allowed=False)` |
| G2 | 금액은 **정수 나노달러**(1 USD = 1_000_000_000)로만 저장·합산한다. `REAL`·`float`은 스키마·API·바인딩 어디에도 없다 | `money.py`, `store.SCHEMA_SQL`, `test_static` |
| G3 | **전역 + job + model + session** 스코프와 **일 + 월 + 롤링 + 호출 수** 창을 동시에 강제한다 | `policy.buckets_for`, `policy.bounds_for` |
| G4 | 확인과 예약 삽입 사이의 경합(TOCTOU)이 없다 — 다중 프로세스에서도 한도까지만 승인된다 | `BEGIN IMMEDIATE` 단일 트랜잭션 |
| G5 | 원장은 `reserved → settled` / `reserved → void` 3단계만 갖고, 전이는 조건부 `UPDATE`로만 일어난다 | `ledger._settle/_void/_fail` |
| G6 | 프로세스가 죽어 남은 예약을 TTL 뒤 회수한다. 기본은 **추정액으로 정산**(`settle_est`, fail-closed), 선택은 `void` | `reservation.on_expire`, `ledger.reap` |
| G7 | 같은 job(또는 job:model)이 N회 연속 실패하면 **쿨다운** 동안 게이트를 닫는다. 성공하면 즉시 리셋 | `failures` 표, `ledger.fail/ok` |
| G8 | 킬 스위치 파일(또는 환경변수)이 있으면 DB를 열지 않고도 **모든 게이트가 거절**된다 | `ledger.kill_state`, `gate` 1단계 |
| G9 | 단가표에 없는 모델은 기본 **거절**한다(0원 취급 금지). `max_budget == 0`이면 0원 모델만 통과한다 | `pricing.unknown_model`, `gate` |
| G10 | 호출자가 준 추정액과 실제 정산액의 차이를 모아 **드리프트 리포트**를 낸다 | `ledger.drift` |
| G11 | `settle`·`void`·`gate --key`가 **멱등**이다. 재시도가 이중 예약·이중 차감을 만들지 않는다 | `idem_key` unique index, 상태 검사 |
| G12 | CLI 종료 코드가 뜻을 갖는다: **0 허용 · 1 사용법/설정 · 2 내부 · 3 거절 · 4 예약 불일치 · 5 판정 불가 · 6 무결성 · 7 selftest · 130 중단** | `errors.py`, `cli.py` |
| G13 | Windows/Linux에서 같은 판정·같은 테스트. UTF-8 파이프 출력, `database is locked` 재시도 | §12 |
| G14 | 설치·의존성·네트워크 없이 `selftest`와 `doctor`로 자기 상태를 증명한다 | `selftest.py`, `doctor.py` |

### 0.2 이 도구가 하지 않는 일 (명시적 비범위)

- **프록시·게이트웨이가 아니다.** 프로바이더를 호출하지 않고, 트래픽을 가로채지 않는다. 호출자는 `gate` → 호출 → `settle`을 스스로 부른다.
- **토크나이저가 아니다.** 토큰 수는 호출자가 응답의 `usage`로 알려준다. `tiktoken` 같은 외부 패키지를 쓰지 않는다.
- **정확한 청구서가 아니다.** 단가표가 틀리면 장부도 틀린다. 이 도구의 목적은 **폭주 차단기**이며, 정확도는 `drift`로 측정·보정한다.
- **스트리밍 중 실시간 차단이 아니다.** 호출 전 예약과 호출 후 정산 두 지점만 본다. 스트리밍 도중 토큰 폭주는 `max_per_call`과 짧은 프롬프트로만 막는다.
- **다중 호스트가 아니다.** SQLite는 한 호스트 안에서만 일관적이다. Postgres/Redis 백엔드는 v2 후보.
- **프로바이더 레이트리밋(rpm/tpm)이 아니다.** 로컬 지출만 본다. 프로바이더 쿼터는 프로바이더가 강제한다.
- **통화 변환·세금·환불·크레딧 만료를 모델링하지 않는다.** 단위는 USD 하나다.
- **비밀을 저장하지 않는다.** API 키·프롬프트·응답 본문은 장부에 들어가지 않는다. `job`·`model`·`session`·토큰 수·금액·사유만 남는다.

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **나노달러(nano)** | `1 USD = 1_000_000_000 nano`. 모든 금액의 유일한 내부 단위(정수). |
| **추정액(est)** | 호출 전에 계산한 이번 호출의 예상 비용. 예약 행에 고정된다. |
| **실측액(actual)** | 호출 후 호출자가 보고한 실제 비용(토큰×단가 또는 직접 입력). |
| **청구액(billed)** | 창 합산에 쓰는 값. `state='void'`면 0, 아니면 `COALESCE(actual, est)`. |
| **예약(reservation)** | `gate`가 통과시킨 호출 1건의 장부 행(`id` = 32자 hex). |
| **정산(settle)** | 예약을 실측액으로 닫는 것. |
| **무효(void)** | 호출이 없었거나 취소된 예약을 지출 0으로 닫는 것. |
| **창(window)** | 한도가 적용되는 시간 구간. `day`·`month`(달력), `rolling`(이동), `calls`(호출 수). |
| **버킷(bucket)** | (스코프 종류, 스코프 값) 쌍. `global`, `job:nightly`, `model:gpt-4o`, `session:abc`. |
| **드리프트(drift)** | 같은 행에서 추정액 대비 실측액의 비율. 단가표·추정 규칙의 오차 측정. |
| **TTL** | 예약이 살아 있는 시간(초). 지나면 회수 정책이 적용된다. |
| **킬 스위치** | 파일 또는 환경변수. 존재/설정만으로 모든 게이트를 닫는다. |
| **쿨다운** | 연속 실패가 임계치를 넘은 job/job:model이 게이트에서 거절되는 구간. |

### 0.4 설계 원칙 8개

1. **fail-closed가 기본.** 판정 불가(DB 잠김·손상·스키마 불일치)는 "허용"이 아니라 **거절(exit 5)** 이다. 통과가 필요하면 `--fail-open`을 **명시**한다.
2. **금액은 정수 하나, 단위는 이름에.** 공개 API의 금액 인자는 USD `str`/`Decimal`만 받는다. `int`·`float`은 API 경계에서 거부한다(`BC-U008`/`BC-U007`). nano 정수는 이름이 `*_nano`인 인자·반환과 CLI `--est-nano`처럼 단위를 이름에 박은 곳에만 쓴다. `Decimal`은 입력 해석에만 쓰고 즉시 나노 정수로 환산한다.
3. **판정은 한 트랜잭션.** 만료 정리·쿨다운 확인·합산·삽입이 `BEGIN IMMEDIATE` 안에서 끝난다.
4. **상태는 조건부 UPDATE로만.** `WHERE state='reserved'`가 붙지 않은 전이는 없다.
5. **읽기는 쓰지 않는다.** `status`·`drift`·`price list`는 정리(reap)도 하지 않는다. 정리는 `gate`와 `doctor --fix`만.
6. **기록은 append-first.** 거절도 `attempts`에 남긴다. "몇 번 막혔나"가 폭주 증거다.
7. **정직한 구멍.** 못 하는 것을 README에 그대로 적는다(§17.1).
8. **표준 라이브러리만, `assert` 없이, Python 3.10+, Windows/Linux 동일.**

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 |
|---|---|---|
| D1 | 금액은 **정수 나노달러** `INTEGER` | SQLite `REAL`은 IEEE754다. `0.1`×10이 `1.0`보다 크거나 작아져 한도 판정이 뒤집힌다. `INTEGER` 합산은 64비트까지 정확하다. |
| D2 | 공개 API의 금액 인자는 `str`/`Decimal`(**USD**)만 받는다. `int`는 단위 불명으로 `BC-U008`, `float`은 `BC-U007`로 거부한다. nano 정수는 이름이 `*_nano`인 인자·반환에만 쓰고, CLI에 nano 입력이 필요하면 `--est-nano`처럼 단위를 이름에 박은 옵션으로만 연다 | 같은 이름에 두 단위를 배정하지 않는다. `gate(est=10)`은 `$10`, `format_usd(10)`은 10 nano로 뜻이 갈리던 상태를 없앤다. 테스트가 `typeof()`까지 확인한다. |
| D3 | DB는 **WAL + `BEGIN IMMEDIATE` 단일 트랜잭션** | 확인과 삽입 사이에 다른 프로세스가 끼어들면 초과 승인이 난다. `IMMEDIATE`는 쓰기 잠금을 먼저 잡아 직렬화한다. |
| D4 | 상태는 `reserved`/`settled`/`void` **3개** + `closed_reason` | 상태 수를 늘리면 전이표가 곱해진다. 닫힌 이유는 별도 열로 남긴다. |
| D5 | 창 귀속은 **`started_at`(예약 시각)** | 정산이 자정을 넘어도 지출이 다음 날로 옮겨가지 않게 한다. 한 호출은 한 창에만 속한다. |
| D6 | 한도 비교는 `used + est > limit` (등호는 허용) | "정확히 한도까지"를 쓸 수 있어야 테스트가 결정적이다. |
| D7 | 만료 예약 기본 정책은 **`settle_est`** | `void`로 지우면 크래시 루프가 예약→크래시→만료→해제를 반복해 무한 지출이 된다. 추정액이라도 청구해야 fail-closed다. |
| D8 | 쿨다운은 별도 표, 키 2종(`job`, `job:model`) | job 전체가 죽은 경우와 특정 모델만 죽은 경우를 구분한다. |
| D9 | 단가표는 **JSON 시드 + 사용자 오버라이드**, 예약 시 **단가 스냅샷** 저장 | 정산 시점에 단가가 바뀌어도 그 호출의 계산이 흔들리지 않는다. |
| D10 | 단가표에 없는 모델은 기본 **거절**(`unknown_model`) | 0원으로 취급하면 예산 가드가 조용히 뚫린다. |
| D11 | `gate --key` 멱등 키(unique partial index) | 래퍼 재시도·타임아웃 재실행이 이중 예약을 만들지 않는다. |
| D12 | `status`/`drift`는 **읽기 전용**(reap 없음) | 조회가 상태를 바꾸면 운영자가 본 숫자와 실제가 달라진다. |
| D13 | 시간대는 `zoneinfo` 우선, 실패 시 **고정 오프셋 + 경고** | Windows에 tzdata 패키지가 없을 수 있다. `pip` 의존을 만들지 않는다. |
| D14 | JSON은 **`nano` 정수 + `usd` 문자열**을 함께 | 기계는 정수로, 사람은 문자열로 읽는다. float 직렬화를 만들지 않는다. |
| D15 | 스키마 버전은 `PRAGMA user_version`, 도구 버전보다 높으면 **거부** | 새 도구가 옛 DB를 반쯤 이해하는 것이 가장 위험하다. |
| D16 | DB 신원은 `PRAGMA application_id = 0x42554354`(`BUCT`) | 잘못된 sqlite 파일을 가리켰을 때 빈 장부로 오인하지 않는다. |
| D17 | `attempts`(판정 로그)와 `failures`(쿨다운)를 원장과 분리 | 원장은 돈, 나머지는 운영 정보다. 보존 기간이 다르다. |
| D18 | 테스트는 `unittest`만, 시계는 주입(`ManualClock`) | `pytest`·freezegun 없이 결정적이다. |
| D19 | 테스트 시계(`BUDGETCTL_NOW`)는 `BUDGETCTL_TESTING=1` **그리고** DB의 `meta.testing_clock='manual'`일 때만 유효 | 환경변수 하나로 모든 창을 리셋하는 예산 우회를 막는다. |
| D20 | `attempts.est_source`(`tokens`/`explicit`)를 기록하고 `reservation.require_token_estimate`로 명시 추정을 거절할 수 있다 | `--est`는 호출자가 정하는 값이라 실제 상한이 아니다. 관측·경고·차단의 근거를 남긴다. |
| D21 | `application_id`는 필수 신원이다. `app_id=0`+`user_version=1`은 **남의 DB**다 | `run-journal`·`circuit-guard`가 정확히 그 상태다. 이것을 장부로 받아들이면 스키마를 심게 된다. |

---

## 1. 저장소 구조

```
budgetctl/
├── README.md                      # 무엇/설치/명령/종료 코드/한계 (§16.4 체크리스트)
├── pyproject.toml                 # setuptools, 의존성 0, entry point
├── .gitignore
├── .gitattributes                 # 루트 규약 사본(LF)
├── bin/
│   ├── budgetctl                  # POSIX 파이썬 런처
│   └── budgetctl.cmd              # Windows 런처 (CRLF)
├── budgetctl/
│   ├── __init__.py                # __version__, 공개 export
│   ├── __main__.py                # python -m budgetctl
│   ├── money.py                   # 나노달러 해석·표기·비용 계산
│   ├── clock.py                   # Clock/SystemClock/ManualClock
│   ├── models.py                  # Enum·dataclass (상태·결정·리포트)
│   ├── errors.py                  # 예외 계층 + 종료 코드 상수
│   ├── jsonio.py                  # 정규 JSON 직렬화
│   ├── pricing.py                 # PricingTable·Estimate·drift 계산
│   ├── config.py                  # 설정 로드·검증·스코프 해석
│   ├── policy.py                  # 버킷·창 경계·판정 순서
│   ├── store.py                   # 연결·DDL·트랜잭션·재시도·무결성
│   ├── ledger.py                  # BudgetLedger (gate/settle/void/fail/status/drift)
│   ├── doctor.py                  # 22개 검사 + --fix
│   ├── selftest.py                # 내장 30 시나리오
│   ├── cli.py                     # argparse 19개 명령 + 종료 코드
│   └── pricing_default.json       # 내장 단가 시드 (§9.2)
├── docs/
│   ├── PLAN.md                    # 이 문서 복사
│   ├── ARCHITECTURE.md            # 모듈 의존 방향·SQL 지도·불변식
│   └── RUNBOOK.md                 # "막혔다/과금이 이상하다/죽은 예약" 절차
├── tests/
│   ├── __init__.py
│   ├── helpers.py                 # tmp DB·ManualClock·게이트 도우미
│   ├── support_workers.py         # 멀티프로세스 워커(모듈 최상위 함수)
│   └── test_*.py                  # 14개 파일, 276 테스트 목표 (§14.2)
└── reports/
    └── self-check.md              # 구현 후 실측 기록(테스트 수·시간·플랫폼)
```

### 1.1 모듈 의존 방향 (역참조 금지)

```
errors ← money ← pricing ← config ← policy
                                  ↖ store ← ledger ← cli
                                            ↖ doctor ← selftest
models ← (위 전부가 import)
clock  ← (ledger, store, cli, tests)
jsonio ← (cli, doctor, selftest)
```

- `money`는 어떤 모듈도 import하지 않는다.
- `store`는 `config`·`policy`·`pricing`을 모른다(연결·DDL·트랜잭션·재시도만). `errors`만 import한다.
- `policy`는 `config`의 타입(`WindowSpec`·`LimitSet`)을 import한다.
- `ledger`가 유일하게 `store`·`policy`·`pricing`·`config`를 조합한다.
- `cli`는 `ledger`·`config`·`doctor`·`selftest`만 부른다. SQL을 직접 쓰지 않는다.

### 1.2 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "budgetctl"
version = "0.1.0"
description = "Pre-call spend gate with a SQLite ledger — no proxy, stdlib only"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["budget", "llm", "sqlite", "stdlib", "guard"]

[project.scripts]
budgetctl = "budgetctl.cli:main"

[tool.setuptools]
packages = ["budgetctl"]

[tool.setuptools.package-data]
budgetctl = ["pricing_default.json"]
```

> `pyproject.toml`은 설치를 강제하지 않는다. 저장소 안에서는 `bin/budgetctl`과 `python -m budgetctl`이 `sys.path`로 동작해야 한다(§1.3). 패키지 데이터는 `zipapp`에서 깨질 수 있으므로 README에 "압축 배포 미지원"을 적는다. 다른 8개 도구에는 `pyproject.toml`이 없으므로, 루트 README에 **"budgetctl만 설치 가능한 도구"**를 한 줄 적어 관례 차이를 명시한다.

### 1.3 런처 두 개 (정확한 내용)

`bin/budgetctl` (POSIX, 실행 비트 `100755`):

```python
#!/usr/bin/env python3
"""budgetctl POSIX launcher — 패키지 디렉터리를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from budgetctl.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/budgetctl.cmd` (Windows, CRLF):

```bat
@echo off
rem budgetctl Windows launcher
setlocal
set "ROOT=%~dp0.."
python "%ROOT%\bin\budgetctl" %*
exit /b %ERRORLEVEL%
```

### 1.4 `budgetctl/__init__.py` (공개 API)

```python
"""budgetctl — 호출 전에 지출을 거절하는 SQLite 예산 원장 (stdlib only)."""

from __future__ import annotations

__version__ = "0.1.0"

from .config import Config, LimitSet, WindowSpec
from .errors import (BudgetError, ConfigError, ConfigIssue, DeniedError, MoneyError,
                     PricingError, ReservationError, StoreError, UsageError)
from .ledger import BudgetLedger, GateDecision, Settlement, StatusReport
from .money import format_usd, parse_usd
from .pricing import Estimate, PricingTable

__all__ = [
    "__version__",
    "BudgetLedger", "GateDecision", "Settlement", "StatusReport",
    "Config", "ConfigIssue", "LimitSet", "WindowSpec",
    "PricingTable", "Estimate",
    "parse_usd", "format_usd",
    "BudgetError", "ConfigError", "DeniedError", "MoneyError", "PricingError",
    "ReservationError", "StoreError", "UsageError",
]
```

### 1.5 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
*.db
*.db-wal
*.db-shm
data/
tmp/
reports/*.json
.DS_Store
Thumbs.db
.idea/
.vscode/
```

`.gitattributes` (루트 규약과 같은 취지, 이 디렉터리 사본):

```
* text=auto eol=lf
*.cmd text eol=crlf
*.bat text eol=crlf
*.db binary
*.db-wal binary
*.db-shm binary
*.pyc binary
```

---

## 2. 이웃 도구와의 경계

| 축 | `cron-guard` | `run-journal` | `circuit-guard` | **`budgetctl`** |
|---|---|---|---|---|
| 질문 | "이 cron이 돌았나/겹쳤나" | "이 부작용을 이미 냈나" | "지금 이 호출을 해도 되나(실패·시간)" | **"지금 이 호출에 돈을 써도 되나"** |
| 대상 | 스케줄·실행 원장 | 단계·의도·효과 | 호출 한 건과 다운스트림 | 호출 1건의 **비용**과 기간 합계 |
| 장치 | 실행 락·원장 | 3단계 원장·해시체인 | 타임아웃·서킷·벌크헤드·재시도 | **예약·정산·다중 창·킬 스위치·쿨다운** |
| 시간축 | 실행 1회 | 단계 1회 | 호출 여러 건(윈도우) | **일·월·롤링 창 + 호출 수** |
| 산출물 | 실행 기록 | verdict·이벤트 | `CallResult`·종료 코드 | **`GateDecision`·예약 id·종료 코드·drift** |
| 단독 사용 | cron 래퍼 | 부작용 단계 래퍼 | 어떤 호출이든 감싸는 래퍼 | **LLM 호출 앞뒤 두 줄** |

- `circuit-guard`는 "실패가 반복되는가", `budgetctl`은 "돈이 얼마나 나갔는가"를 본다. 같은 사고(무한 루프)를 다른 층에서 막는다. 함께 쓸 때 순서는 `circuit-guard run -- budgetctl gate ...`가 아니라 **`budgetctl gate` → `circuit-guard run` → `budgetctl settle`** 이다. 게이트가 먼저 거절하면 호출 자체를 시도하지 않는다.
- `cron-guard`의 실행 원장과 `budgetctl`의 지출 원장은 키가 다르다(`run_id` vs `reservation_id`). 서로를 import하지 않는다.
- `output-guard`는 응답 내용의 계약을, `budgetctl`은 응답의 **값**을 본다.

---

## 3. 데이터 모델

### 3.1 금액 규칙 (`money.py`)

| 항목 | 값 |
|---|---|
| 단위 | `1 USD = 1_000_000_000 nano` (`NANO_PER_USD`) |
| 최소 단위 | 1 nano = `$0.000000001` |
| 허용 범위 | `0 ≤ x ≤ 1_000_000 USD` = `0 ≤ nano ≤ 10**15` (`MAX_AMOUNT_NANO`) |
| 합계 상한 | `10**16` nano (`$10,000,000`, `MAX_TOTAL_NANO`). 넘으면 `BC-I603` |
| 저장 | SQLite `INTEGER` (64비트). `REAL`·`NUMERIC` 금지 |
| 입력 | `str`(소수 표기), `Decimal` — 둘 다 **USD**. `int`는 `BC-U008`(단위 불명), `float`은 `BC-U007`로 거부 |
| float | **거부** `BC-U007` |
| 소수 자릿수 | 최대 9자리. 그보다 많으면 `BC-E120` (반올림하지 않는다) |
| 반올림 | 토큰×단가 계산에서 **항목별 half-up 1회**: `(tokens * per_million + 500_000) // 1_000_000` |

**해석 예**

| 입력 | nano | 비고 |
|---|---:|---|
| `"0"` | 0 | 무료 |
| `"0.000000001"` | 1 | 최소 단위 |
| `"0.1"` | 100_000_000 | |
| `"10"` | 10_000_000_000 | |
| `"10.50"` | 10_500_000_000 | |
| `"1e-3"` | 1_000_000 | 지수 표기 허용(정확히 9자리 이내) |
| `"1e-10"` | — | `BC-E120` |
| `"nan"` / `"inf"` | — | `BC-E120`(화이트리스트) — `Decimal("nan")`은 `BC-E122` |
| `"-1"` / `"-inf"` | — | `BC-E121`(앞의 `-`는 음수로 거부) |
| `"$3"` / `"1,000"` / `"10_000"` | — | `BC-E120` |
| `".."` / `"+"` | — | `BC-E120` (`Decimal()`의 `InvalidOperation` 매핑, S-01) |
| `"1e20"` / `"1000000000000000000000000000"` | — | `BC-E123` (`quantize`의 `InvalidOperation` = 28자리 초과) |
| `10` (int) | — | `BC-U008` — USD는 `"10"`, nano는 `--est-nano 10000000000` |
| `0.1` (float) | — | `BC-U007` |

**함수 시그니처**

```python
NANO_PER_USD = 1_000_000_000
MAX_AMOUNT_NANO = 1_000_000 * NANO_PER_USD
MAX_TOTAL_NANO = 10 ** 16


def parse_usd(value: str | Decimal, *, field: str = "amount",
              allow_zero: bool = True) -> int:
    """USD 표기를 나노 정수로 바꾼다.

    str: 공백 제거 후 `[0-9.eE+-]`만 허용하고 Decimal 파싱. 지수 표기 허용.
         유니코드 숫자·쉼표·통화기호·밑줄은 거부(BC-E120).
    Decimal: 그대로.
    int: 거부(BC-U008). `10`이 $10인지 10 nano인지 정할 수 없다 —
         USD는 `"10"`, nano는 이름이 `_nano`인 인자·`--est-nano`로만 준다.
    float: 거부(BC-U007).
    """


# 내부 값은 항상 이름이 `_nano`인 int다. 공개 API의 `est`/`actual`/`limit`은 USD str/Decimal만
# 받고 parse_usd로 해석한다. 같은 이름으로 두 단위를 섞지 않는다.


def format_usd(nano: int, *, places: int | None = None, sign: bool = False) -> str:
    """사람용 표기. places=None이면 정확 표기(9자리)에서 뒤 0을 다듬어 소수 최소 2자리.

    0 → '0.00', 1_730_000_000 → '1.73', 200_000 → '0.0002', 1 → '0.000000001'.
    places를 주면 그 자리수로 고정한다.
    """


def format_usd_exact(nano: int) -> str:
    """'0.050000000' — JSON의 usd 문자열."""


def money_dict(nano: int) -> dict[str, object]:
    """{'nano': 50000000, 'usd': '0.050000000'} — JSON 공통 조각."""


def cost_from_tokens(tokens: int, nano_per_million: int) -> int:
    """tokens × (nano/1M tokens), half-up. 음수·비정수는 ValueError."""


def check_nano(n: int, *, field: str, allow_zero: bool = True) -> int:
    """내부 nano 값 검증(이름이 `*_nano`인 곳에서만 부른다).

    비정수·음수는 BC-E121, `MAX_AMOUNT_NANO` 초과는 BC-E123.
    CLI `--est-nano`도 이 함수로 검증한다.
    """
```

**규칙**: `parse_usd`는 문자열에 `+` 부호를 허용하되 **앞의 `-`(음수)는 거부**한다. 지수 표기의 `-`(`1e-3`)는 허용한다. `Decimal`의 `sNaN`·`Infinity`는 `is_finite()`로 먼저 거부한다. `Decimal(text)`와 `quantize(Decimal('0.000000001'))`는 **`decimal.InvalidOperation`을 반드시 잡는다**(`"1e20"`, 28자리 이상, `".."`, `"+"`가 이 예외를 낸다 — 프로브 B-4). 파싱 실패는 `BC-E120`, 28자리 초과는 `BC-E123`이다(S-01). `quantize` 후 `!=` 이면 `BC-E120`.

### 3.2 스키마 DDL (정확한 내용, `store.SCHEMA_SQL`)

`SCHEMA_VERSION = 1`, `APPLICATION_ID = 0x42554354` (`BUCT`).

```sql
-- budgetctl schema v1
CREATE TABLE IF NOT EXISTS ledger (
  id                  TEXT    PRIMARY KEY,
  job                 TEXT    NOT NULL,
  model               TEXT    NOT NULL,
  session             TEXT,
  state               TEXT    NOT NULL CHECK (state IN ('reserved','settled','void')),
  est_nano            INTEGER NOT NULL CHECK (est_nano >= 0),
  actual_nano         INTEGER          CHECK (actual_nano IS NULL OR actual_nano >= 0),
  input_tokens        INTEGER          CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens       INTEGER          CHECK (output_tokens IS NULL OR output_tokens >= 0),
  cached_input_tokens INTEGER          CHECK (cached_input_tokens IS NULL OR cached_input_tokens >= 0),
  estimated           INTEGER NOT NULL DEFAULT 0 CHECK (estimated IN (0,1)),
  reconciled          INTEGER NOT NULL DEFAULT 0 CHECK (reconciled IN (0,1)),
  started_at          INTEGER NOT NULL,
  expires_at          INTEGER NOT NULL,
  settled_at          INTEGER,
  voided_at           INTEGER,
  closed_reason       TEXT    CHECK (closed_reason IS NULL OR closed_reason IN
                        ('settled','failed','void','expired_void','expired_estimated')),
  price_source        TEXT,
  idem_key            TEXT,
  meta                TEXT,
  CHECK (expires_at >= started_at),
  CHECK (state <> 'settled' OR (actual_nano IS NOT NULL AND settled_at IS NOT NULL)),
  CHECK (state <> 'void'    OR voided_at IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_ledger_started   ON ledger(started_at);
CREATE INDEX IF NOT EXISTS idx_ledger_job_time  ON ledger(job, started_at);
CREATE INDEX IF NOT EXISTS idx_ledger_model_time ON ledger(model, started_at);
CREATE INDEX IF NOT EXISTS idx_ledger_sess_time ON ledger(session, started_at) WHERE session IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ledger_open      ON ledger(state, expires_at) WHERE state = 'reserved';
CREATE UNIQUE INDEX IF NOT EXISTS uq_ledger_idem ON ledger(job, idem_key)
  WHERE idem_key IS NOT NULL AND state <> 'void';

CREATE TABLE IF NOT EXISTS attempts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          INTEGER NOT NULL,
  job         TEXT    NOT NULL,
  model       TEXT    NOT NULL,
  session     TEXT,
  decision    TEXT    NOT NULL CHECK (decision IN ('allow','block')),
  reason      TEXT    NOT NULL,
  scope_kind  TEXT,
  scope_name  TEXT,
  window_kind TEXT,
  used_nano   INTEGER,
  limit_nano  INTEGER,
  est_nano    INTEGER          CHECK (est_nano IS NULL OR est_nano >= 0),
  est_source  TEXT             CHECK (est_source IS NULL OR est_source IN ('tokens','explicit')),
  ledger_id   TEXT,
  FOREIGN KEY (ledger_id) REFERENCES ledger(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_attempts_ts      ON attempts(ts);
CREATE INDEX IF NOT EXISTS idx_attempts_job_ts  ON attempts(job, ts);

CREATE TABLE IF NOT EXISTS failures (
  guard_key       TEXT PRIMARY KEY,
  scope_kind      TEXT NOT NULL CHECK (scope_kind IN ('job','job:model')),
  job             TEXT NOT NULL,
  model           TEXT,
  streak          INTEGER NOT NULL DEFAULT 0 CHECK (streak >= 0),
  cooldown_until  INTEGER NOT NULL DEFAULT 0,
  cooldown_level  INTEGER NOT NULL DEFAULT 0 CHECK (cooldown_level >= 0),
  last_failure_at INTEGER,
  last_success_at INTEGER,
  updated_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_failures_cooldown ON failures(cooldown_until);

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE VIEW IF NOT EXISTS v_billable AS
SELECT id, job, model, session, state, started_at, settled_at,
       COALESCE(actual_nano, est_nano) AS billed_nano
FROM ledger
WHERE state <> 'void';

CREATE VIEW IF NOT EXISTS v_open AS
SELECT id, job, model, session, est_nano, started_at, expires_at, meta
FROM ledger
WHERE state = 'reserved';
```

**초기화 절차** (`store.init`):

```python
# PRAGMA journal_mode는 트랜잭션 밖에서 실행한다(안에서 실패하면 BC-S501/BC-S504로 매핑).
con.execute("PRAGMA journal_mode=WAL")
con.execute("PRAGMA synchronous=NORMAL")
con.execute("PRAGMA foreign_keys=ON")
con.execute("PRAGMA busy_timeout=5000")
con.execute("BEGIN IMMEDIATE")
for stmt in SCHEMA_STATEMENTS:          # SCHEMA_SQL을 ';'로 나눈 튜플
    con.execute(stmt)
con.execute("PRAGMA application_id=0x42554354")
con.execute("PRAGMA user_version=1")
con.execute("INSERT OR IGNORE INTO meta VALUES('created_at', ?, ?)", (str(now), now))
if testing_clock:                       # init --testing-clock (M-07)
    con.execute("INSERT OR REPLACE INTO meta VALUES('testing_clock','manual',?)", (now,))
con.execute("COMMIT")
```

> **초기화는 원자적이다**(S-17). `executescript`는 시작 전에 암묵적 `COMMIT`을 하므로 쓰지 않는다. `store.SCHEMA_STATEMENTS`가 정본이고 `SCHEMA_SQL`은 그 튜플을 `";\n"`으로 이은 파생값이다(`test_schema_consistency`가 DDL 문자열을 비교한다). 중간에 죽으면 트랜잭션째 롤백되어 "표 일부 + `user_version=0`" 상태가 남지 않는다.

> `attempts.est_source`는 `tokens`(토큰 추정)와 `explicit`(`--est`/`--est-nano`) 둘이다. 감사 M-10이 제안한 `'free'` 값은 두지 않는다 — §5.1이 "무료라도 자동 0을 만들지 않는다"고 정했으므로 무료 모델도 `tokens`(단가 0 → est 0)로 기록된다.

> **DB 신원 판정은 §4.8 하나만 따른다.** 파일이 비어 있고 `user_version=0`이며 사용자 표가 하나도 없을 때만 `init`이 스키마를 적용한다. `application_id`가 `BUCT`가 아닌데 `user_version`이 0이 아니면 **남의 DB**다 → `BC-S404`(exit 5), 절대 스키마를 적용하지 않는다.

### 3.3 불변식 (I1~I15) — `doctor`와 테스트가 확인

| # | 불변식 | 검사 SQL/방법 |
|---|---|---|
| I1 | 모든 금액 열은 정수·비음수. `attempts.est_nano`만 **NULL 허용**(추정 전 거절: 킬 스위치·단가 없음) | `SELECT COUNT(*) FROM ledger WHERE typeof(est_nano)<>'integer' OR typeof(actual_nano) NOT IN ('integer','null') ...` = 0 |
| I2 | `settled`는 `actual_nano`·`settled_at`이 있다 | CHECK + `SELECT COUNT(*) ... WHERE state='settled' AND (actual_nano IS NULL OR settled_at IS NULL)` = 0 |
| I3 | `void`는 `voided_at`이 있다 | 위와 동일 |
| I4 | `expires_at >= started_at` | CHECK |
| I5 | `reserved`의 `actual_nano`는 NULL | `SELECT COUNT(*) FROM ledger WHERE state='reserved' AND actual_nano IS NOT NULL` = 0 |
| I6 | `estimated=1`은 `closed_reason='expired_estimated'` | 조인 검사 |
| I7 | `void`는 창 합산에서 0 | 합산 SQL이 `state <> 'void'` |
| I8 | `(job, idem_key)`가 유일(부분 인덱스, `state <> 'void'`) | UNIQUE — 같은 키를 다른 job이 써도 간섭하지 않고, `void`는 키를 놓아 재시도가 살아난다(S-09) |
| I9 | `attempts.ledger_id`는 실재하거나 NULL | `PRAGMA foreign_key_check` |
| I10 | 한 `id`는 한 번만 `settled`로 전이 | 조건부 UPDATE `rowcount=1` |
| I11 | 합계는 `MAX_TOTAL_NANO` 미만 | Python 검사(§5.3), 초과 시 `BC-I603` |
| I12 | `user_version=1`, `application_id=BUCT` | `PRAGMA` |
| I13 | WAL 모드 | `PRAGMA journal_mode` = `wal` |
| I14 | 필수 인덱스 9개(ledger 6·attempts 2·failures 1) 존재 | `PRAGMA index_list` |
| I15 | `attempts.est_source`는 NULL 또는 `tokens`/`explicit` | CHECK |

### 3.4 상태 전이표

| from | 사건 | to | 부수 효과 |
|---|---|---|---|
| (없음) | `gate` 허용 | `reserved` | `attempts(allow)`, `expires_at = started_at + ttl` |
| `reserved` | `settle(tokens/actual)` | `settled` | `actual_nano`, `settled_at`, `estimated`(스냅샷 없으면 0), `reconciled=0`, `closed_reason='settled'`, 쿨다운 리셋 |
| `reserved` | `fail --id` | `void` | `voided_at`, `closed_reason='failed'`, 실패 스트릭 +1, 쿨다운 가능 |
| `reserved` | `void --id` | `void` | `voided_at`, `closed_reason='void'`, **실패로 세지 않음** |
| `reserved` | `reap`(정책 `void`) | `void` | `closed_reason='expired_void'` |
| `reserved` | `reap`(정책 `settle_est`) | `settled` | `actual_nano=est_nano`, `estimated=1`, `closed_reason='expired_estimated'` |
| `reserved` | 만료 후 `settle` | `settled` | 정상 정산, `estimated` 유지(이미 정산된 추정이면 `reconciled=1`), 경고 `BC-W030` |
| `settled` | `settle`(같은 값) | `settled` | no-op, `changed=False` |
| `settled` | `settle`(다른 값) | `settled` | 거부 `BC-R406` (같은 값만 허용). `--force`면 `reconciled=1`로 교정 |
| `void` | `settle` | `settled` | 기본 거부 `BC-R405`. `--force`만 허용(경고 `BC-W031`, 지출 부활) |
| `void`(`expired_void`) | `fail --id` | `void` 유지 | 원장 불변, **스트릭 +1**(죽은 루프의 증거), 쿨다운 가능 (M-11) |
| `settled` / `void`(`void`·`failed`) | `fail`/`void` | — | 거부 `BC-R405` (이미 닫힘). `fail`은 `--job/--model`만으로 스트릭 기록 가능 |

> **전이는 전부 `WHERE id=? AND state=?` 조건부 `UPDATE`** 다. `rowcount`가 0이면 상태를 다시 읽어 `BC-R404`/`BC-R405`/`BC-R406` 중 하나를 낸다.

### 3.5 창 합산의 의미 (정확한 규칙)

- **청구액** = `CASE WHEN state='void' THEN 0 ELSE COALESCE(actual_nano, est_nano) END`.
- **귀속** = `started_at`(예약 시각). 정산이 다음 날이어도 그대로다.
- **범위** = `started_at >= window.start AND started_at <= now`. 미래 시각 행(시계 점프)은 제외된다.
- **열린 예약**은 추정액으로 **이미 쓴 것으로 센다**. 그래서 동시 호출 10건이 각각 한도의 90%를 예약하면 마지막 1건만 통과한다.
- **void**는 0이다. **만료 추정 정산(estimated=1)** 은 추정액으로 센다.
- **`calls` 창**은 `attempts WHERE decision='allow' AND ts >= start AND ts <= now`의 개수다. 예약이 void되어도 "호출은 있었다"로 센다.

---

## 4. 공개 API — 정확한 시그니처

### 4.1 `models.py`

```python
from __future__ import annotations

import enum
from dataclasses import dataclass, field


class LedgerState(str, enum.Enum):
    RESERVED = "reserved"
    SETTLED = "settled"
    VOID = "void"


class ScopeKind(str, enum.Enum):
    GLOBAL = "global"
    JOB = "job"
    MODEL = "model"
    SESSION = "session"


class WindowKind(str, enum.Enum):
    DAY = "day"
    MONTH = "month"
    ROLLING = "rolling"
    CALLS = "calls"


class DenyReason(str, enum.Enum):
    KILL_SWITCH = "kill_switch"
    COOLDOWN = "cooldown"
    UNKNOWN_MODEL = "unknown_model"
    PER_CALL_CAP = "per_call_cap"
    LIMIT_BELOW_ESTIMATE = "limit_below_estimate"
    DAY_LIMIT = "day_limit"
    MONTH_LIMIT = "month_limit"
    ROLLING_LIMIT = "rolling_limit"
    CALLS_LIMIT = "calls_limit"


@dataclass(frozen=True, slots=True)
class WindowCheck:
    scope_kind: str
    scope_name: str
    window_kind: str
    start: int
    end: int | None            # rolling이면 None
    used_nano: int | None      # calls 창이면 None
    limit_nano: int | None
    used_calls: int | None
    limit_calls: int | None
    ok: bool
    reason: str | None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class GateDecision:
    allowed: bool
    reason: str                      # 허용이면 "ok"
    reservation_id: str | None
    est_nano: int | None             # None = 추정 전 거절(킬 스위치·단가 없음)
    est_source: str | None           # "tokens" | "explicit" | None(추정 전 거절)
    scope_kind: str | None
    scope_name: str | None
    window_kind: str | None
    window_start: int | None
    window_end: int | None
    used_nano: int | None
    limit_nano: int | None
    retry_after_sec: int | None
    expires_at: int | None
    reused: bool = False
    checks: tuple[WindowCheck, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class Settlement:
    reservation_id: str
    state: str
    est_nano: int
    actual_nano: int
    billed_nano: int
    estimated: bool
    reconciled: bool
    changed: bool
    closed_reason: str
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class Cooldown:
    guard_key: str
    job: str
    model: str | None
    streak: int
    cooldown_until: int
    seconds_left: int

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class WindowUsage:
    window_kind: str
    start: int
    end: int | None
    used_nano: int | None
    limit_nano: int | None
    used_calls: int | None
    limit_calls: int | None

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class BucketStatus:
    scope_kind: str
    scope_name: str
    windows: tuple[WindowUsage, ...]
    open_count: int
    open_nano: int
    stale_count: int

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class StatusReport:
    at: int
    db_path: str
    schema_version: int
    kill_switch: dict[str, object]        # {"on": bool, "source": "file"|"env"|None, "reason": str|None, "path": str|None}
    buckets: tuple[BucketStatus, ...]
    cooldowns: tuple[Cooldown, ...]
    blocked_today: int
    allowed_today: int
    open_total_nano: int
    expired_void_count: int = 0      # 만료 void로 지워진 건수(M-11)
    expired_void_nano: int = 0       # 그 예약들의 추정액 합(M-11)
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class DriftRow:
    group: str                    # "model" | "job"
    key: str
    n: int
    sum_est_nano: int
    sum_actual_nano: int
    ratio: float                  # actual/est, 소수 4자리
    p50_ratio: float              # 행별 ratio의 nearest-rank 중앙값(M-08)
    p90_ratio: float              # 행별 ratio의 nearest-rank 90분위(M-08)
    over: int                     # ratio > 1.05
    under: int                    # ratio < 0.95

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class DriftReport:
    since: int
    rows: tuple[DriftRow, ...]
    overall_ratio: float
    n: int
    expired_void_count: int = 0       # 기간 내 expired_void 건수 — 지출이 지워지는 중(M-11)
    expired_void_nano: int = 0        # 그 예약들의 추정액 합(M-11)
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]: ...
```

**규칙**: 모든 `to_dict()`는 **키 집합과 순서를 고정**한다(테스트가 `json.dumps(sort_keys=True)`로 비교). 금액은 전부 `money_dict`(§3.1)를 쓴다. `None`은 키를 빼지 않고 `null`로 둔다.

**`to_dict()` 키 매핑 (S-05)** — 필드 이름과 JSON 키가 다른 것은 다음뿐이고, 정본은 §10.4다. 구현자는 `test_json_keys`와 §10.4를 함께 보고 맞춘다.

| 데이터클래스.필드 | JSON 키 |
|---|---|
| `StatusReport.db_path` | `db` |
| `StatusReport.kill_switch` | `kill` |
| `StatusReport.open_total_nano` | `open_total` (`money_dict`) |
| `StatusReport.expired_void_count` / `expired_void_nano` | `expired_void.count` / `expired_void.est` (`money_dict`) |
| `DriftReport.expired_void_count` / `expired_void_nano` | `expired_void.count` / `expired_void.est` (`money_dict`) |
| `BucketStatus.open_nano` | `open` (`money_dict`) |
| `GateDecision.est_nano` | `estimate` (`money_dict` 또는 `null`) |
| `DriftRow.sum_est_nano` / `sum_actual_nano` | `sum_est` / `sum_actual` |
| `DriftRow.p50_ratio` / `p90_ratio` | 같음 |
| 그 외 | 필드 이름 그대로 |

### 4.2 `errors.py`

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_DENIED = 3
EXIT_RESERVATION = 4
EXIT_STORE = 5
EXIT_INTEGRITY = 6
EXIT_SELFTEST = 7
EXIT_INTERRUPTED = 130


@dataclass(frozen=True)
class ConfigIssue:
    code: str
    key: str
    message: str

    def as_dict(self) -> dict[str, str]: ...


class BudgetError(Exception):
    code: str = "BC-X001"
    exit_code: int = EXIT_INTERNAL

    def __init__(self, message: str = "", *, code: str | None = None,
                 detail: dict[str, Any] | None = None,
                 hint: str | None = None) -> None: ...

    def to_dict(self) -> dict[str, Any]: ...


class UsageError(BudgetError):
    code = "BC-U001"; exit_code = EXIT_USAGE


class ConfigError(BudgetError):
    """설정 파일 검증 전용. `issues`는 부가 정보다."""
    code = "BC-E101"; exit_code = EXIT_USAGE

    def __init__(self, issues: Iterable[ConfigIssue] | ConfigIssue | None = None,
                 message: str = "", **kw: Any) -> None:
        super().__init__(message, **kw)
        self.issues: list[ConfigIssue] = ...


class MoneyError(BudgetError):          # M-01: 설정 이슈 목록이 아니다
    code = "BC-E120"; exit_code = EXIT_USAGE


class PricingError(BudgetError):
    code = "BC-E201"; exit_code = EXIT_USAGE


class DeniedError(BudgetError):
    """라이브러리에서는 쓰지 않는다. CLI가 GateDecision을 exit 3으로 옮길 때만 참고."""
    code = "BC-D001"; exit_code = EXIT_DENIED


class ReservationError(BudgetError):
    code = "BC-R404"; exit_code = EXIT_RESERVATION


class StoreError(BudgetError):
    code = "BC-S500"; exit_code = EXIT_STORE


class StoreBusy(StoreError):
    code = "BC-S501"


class StoreUnavailable(StoreError):
    code = "BC-S502"


class SchemaMismatch(StoreError):
    code = "BC-S503"


class IntegrityFailure(BudgetError):
    code = "BC-I601"; exit_code = EXIT_INTEGRITY


class SelftestFailure(BudgetError):
    code = "BC-T701"; exit_code = EXIT_SELFTEST


class InternalError(BudgetError):
    code = "BC-X001"; exit_code = EXIT_INTERNAL


def exit_for_decision(decision: "GateDecision") -> int:
    return EXIT_OK if decision.allowed else EXIT_DENIED
```

**예외 규칙**
- **거절은 예외가 아니다.** `gate()`는 예산·쿨다운·킬 스위치 거절에서 예외를 던지지 않고 `allowed=False`를 돌려준다(정상 흐름). 예외는 **사용법·설정·저장소·예약 오류**에만 쓴다.
- `KeyboardInterrupt`는 잡지 않는다. CLI가 130으로 끝낸다.
- `except Exception: pass` 금지. 정리 중 예외는 원 예외에 `__context__`로 붙인다.
- `message`는 한 줄 200자 이내, 비밀 금지. `detail`에도 금액·job·model·사유만.

**예외 계층 규칙 (M-01)**
- `MoneyError`·`PricingError`는 **`BudgetError` 직계**다. `ConfigError`를 상속하면 첫 인자가 `issues`가 되어 `raise MoneyError("negative amount", code="BC-E121", field="est")`가 `TypeError`로 죽는다. 오류 카탈로그의 `BC-E121`·`BC-E122`·`BC-E123`·`BC-E202`는 이 클래스로만 낸다.
- `config validate`는 `ConfigError`(설정)·`MoneyError`·`PricingError`를 **모두** 잡아 `ConfigIssue(code, key, message)`로 변환해 모아 보고한다(§10.3 "모든 문제를 모아 보고" 요구 유지).
- `cli` 최상위 핸들러는 `except BudgetError` 하나로 받고 `to_dict()`를 쓴다. `ConfigError.issues`가 있으면 `detail["issues"]`에 넣는다.
- 테스트 추가 `test_error_codes`: `MoneyError(code="BC-E121")`, `MoneyError(code="BC-E123")`, `PricingError(code="BC-E202")`가 각각 `exit_code=1`이고 `to_dict()["code"]`가 그 코드인지.

### 4.3 `money.py`

§3.1의 시그니처 그대로. 추가 내부 함수:

```python
def _to_decimal(value: str | Decimal, *, field: str) -> Decimal: ...
def _quantize_nano(d: Decimal, *, field: str) -> int: ...
```

### 4.4 `clock.py`

```python
from __future__ import annotations

import time


class Clock:
    def now(self) -> int:                      # unix epoch seconds
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> int:
        return int(time.time())


class ManualClock(Clock):
    def __init__(self, start: int = 1_800_000_000) -> None: ...
    def now(self) -> int: ...
    def advance(self, seconds: int) -> int: ...
    def set(self, ts: int) -> int: ...
```

- 라이브러리 코드에서 `time.time()`을 직접 부르지 않는다(`clock.py`만). 테스트가 `grep`으로 확인한다(§16.2).
- `time.monotonic()`은 쓰지 않는다. 영속 비교는 전부 벽시계 초 단위다.
- **시계 선택 (M-07)**: `BudgetLedger.open`이 정한다. `BUDGETCTL_NOW`가 있고 `BUDGETCTL_TESTING=1`이며 그 DB의 `meta.testing_clock='manual'`일 때만 `ManualClock(int(BUDGETCTL_NOW))`, 아니면 `SystemClock()`. `BUDGETCTL_NOW`가 있는데 조건이 안 맞으면 **무시하고** `warnings`에 `BC-W066`을 넣는다. 테스트는 env를 쓰지 않고 `ManualClock`을 직접 주입한다.

### 4.5 `pricing.py`

```python
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ModelPrice:
    model_key: str                 # 표에 적힌 키(정확 이름 또는 glob)
    in_nano_per_million: int
    out_nano_per_million: int
    cached_in_nano_per_million: int | None
    source: str                    # "builtin" | "user"
    matched_by: str                # "exact" | "pattern"


@dataclass(frozen=True, slots=True)
class Rates:
    """한 호출의 단가 스냅샷(1M 토큰당 nano)."""

    in_nano_per_million: int
    out_nano_per_million: int
    cached_in_nano_per_million: int | None

    def to_dict(self) -> dict[str, int | None]: ...

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "Rates": ...


@dataclass(frozen=True, slots=True)
class Estimate:
    nano: int
    rates: Rates | None
    price_source: str              # "builtin:gpt-4o" | "user:*mini*" | "explicit" | "zero"
    warnings: tuple[str, ...] = ()


class PricingTable:
    @classmethod
    def load(cls, *, user_path: str | Path | None = None, use_builtin: bool = True,
             unknown_model: str = "deny",
             fallback_est_nano: int | None = None,
             padding: Decimal = Decimal("1")) -> "PricingTable": ...

    def resolve(self, model: str) -> ModelPrice | None: ...

    def estimate(self, model: str, *, input_tokens: int, output_tokens: int,
                 cached_input_tokens: int = 0) -> Estimate: ...

    def rates(self, model: str) -> Rates | None: ...

    def is_free(self, model: str) -> bool: ...
```

**해석 순서**(§9.1): 사용자 표의 정확 일치 → 사용자 표의 glob(가장 긴 패턴) → 내장 표 정확 일치 → 내장 표 glob → (없으면) `unknown_model` 정책. 사용자 표가 같은 키를 정의하면 사용자 값이 이긴다.

### 4.6 `config.py`

```python
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True, slots=True)
class WindowSpec:
    kind: str                      # "day"|"month"|"rolling"|"calls"
    limit_nano: int | None
    limit_calls: int | None
    window_sec: int | None         # rolling/calls 필수
    label: str = ""

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class LimitSet:
    windows: tuple[WindowSpec, ...]
    name: str = "default"

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class StorageConfig:
    path: Path
    busy_timeout_ms: int = 5000
    retry_attempts: int = 5
    retry_base_ms: int = 40
    retry_max_ms: int = 1000
    fail_open: bool = False


@dataclass(frozen=True, slots=True)
class ReservationConfig:
    ttl_sec: int = 900
    max_ttl_sec: int = 86400
    on_expire: str = "settle_est"       # "settle_est" | "void"
    max_per_call_nano: int = 5 * 10**9
    require_token_estimate: bool = False   # M-10


@dataclass(frozen=True, slots=True)
class FailureGuardConfig:
    enabled: bool = True
    keys: tuple[str, ...] = ("job", "job:model")
    threshold: int = 3
    cooldown_sec: int = 300
    multiplier: int = 2
    max_sec: int = 3600
    streak_reset_sec: int = 3600


@dataclass(frozen=True, slots=True)
class PricingConfig:
    use_builtin: bool = True
    user_path: Path | None = None
    unknown_model: str = "deny"          # "deny" | "fallback"
    fallback_est_nano: int | None = None
    padding: Decimal = Decimal("1")


@dataclass(frozen=True, slots=True)
class AuditConfig:
    attempts_keep_days: int = 7
    void_keep_days: int = 90
    max_attempts_rows: int = 500_000


@dataclass(frozen=True, slots=True)
class Config:
    version: int
    storage: StorageConfig
    timezone: str
    utc_offset_minutes: int | None
    kill_switch_path: Path
    kill_env: str
    reservation: ReservationConfig
    failure_guard: FailureGuardConfig
    pricing: PricingConfig
    audit: AuditConfig
    defaults: LimitSet
    jobs: Mapping[str, LimitSet]
    models: Mapping[str, LimitSet]
    sessions: Mapping[str, LimitSet]
    config_path: Path | None
    warnings: tuple[str, ...] = ()

    @classmethod
    def load(cls, path: str | Path | None = None, *,
             env: Mapping[str, str] | None = None,
             require: bool = False) -> "Config": ...

    def to_dict(self) -> dict[str, object]: ...
```

**JSON 키 ↔ 필드 이름**: **§4.6.1 표가 유일한 매핑**이다. 표에 없는 키는 `BC-E101`이다. `Config.to_dict()`는 금액을 USD 문자열로, `Decimal`을 문자열로 낸다.

**`Config.load` 동작**

0. **내장 기본값**(설정 파일이 없을 때):

| 항목 | 기본 |
|---|---|
| 시간대 | `timezone="Asia/Seoul"`, `utc_offset_minutes=null` (설정된 경우에만 폴백으로 쓴다 — S-02) |
| 전역 창 | `day $10.00`, `month $100.00`, `calls 3600초/120회` (est가 틀려도 호출 수로 상한 — M-10) |
| `storage.path` | `~/.budgetctl/budget.db` (설정 파일이 있으면 그 디렉터리의 `budget.db`) |
| `kill_switch.path` | 설정 디렉터리의 `STOP` (설정 파일이 없으면 cwd의 `STOP`) |
| `reservation` | ttl 900, max 86400, `settle_est`, per-call `$5.00`, `require_token_estimate=false` |
| `failure_guard` | `job`+`job:model`, 3회, 300초, ×2, 최대 3600, reset 3600 |
| `pricing` | 내장 시드 사용, 사용자 파일은 설정 디렉터리의 `pricing.json`(있으면), `unknown_model=deny`, padding 1 |
| `audit` | attempts 7일, void 90일, max rows 500_000 |

1. 경로: 인자 → `BUDGETCTL_CONFIG` → `./budgetctl.json` → `~/.budgetctl/config.json`. **인자나 환경변수로 지정한 파일이 없으면 `BC-E110`**(오타를 조용히 넘기지 않는다). 자동 발견 경로가 모두 없을 때만 위 기본값 + 경고 `BC-W011`.
2. 상대 `storage.path`·`pricing.user_path`·`kill_switch.path`는 **설정 파일 디렉터리** 기준으로 푼다. 설정 파일이 없으면 cwd 기준.
3. 모르는 키는 `BC-E101`(오타 방지). 각 객체의 허용 키와 JSON→필드 매핑은 **§4.6.1 표**에 고정한다(§10.2는 CLI 명령 표다).
4. `limit`·`fallback_est`·`max_per_call`은 **USD 문자열**을 `parse_usd`로 해석해 `*_nano` 필드에 넣는다. `int`/`float`은 `BC-U008`/`BC-U007`다.
5. 경고는 모아서 `Config.warnings`로 돌려준다(치명 오류만 예외).

### 4.6.1 설정 키 표 (M-02 — 유일한 매핑)

최상위 허용 키는 `version`, `timezone`, `utc_offset_minutes`, `storage`, `kill_switch`, `reservation`, `failure_guard`, `pricing`, `audit`, `defaults`, `jobs`, `models`, `sessions`다. 그 외는 `BC-E101`.

| JSON 경로 | 필드 | 타입·규칙 | 기본 / 필수 |
|---|---|---|---|
| `version` | `Config.version` | int == 1 | 필수 |
| `timezone` | `Config.timezone` | str — `ZoneInfo` 이름 | `"Asia/Seoul"` |
| `utc_offset_minutes` | `Config.utc_offset_minutes` | int\|null, −840..840 | `null` |
| `storage.path` | `StorageConfig.path` | str → `Path`(설정 디렉터리 기준) | `budget.db` |
| `storage.busy_timeout_ms` | 같음 | int ≥ 0 | 5000 |
| `storage.retry_attempts` | 같음 | int ≥ 1 | 5 |
| `storage.retry_base_ms` / `retry_max_ms` | 같음 | int ≥ 0 | 40 / 1000 |
| `storage.fail_open` | 같음 | bool | false |
| `kill_switch.path` | `Config.kill_switch_path` | str → `Path` | `STOP` |
| `kill_switch.env` | `Config.kill_env` | str | `BUDGETCTL_KILL` |
| `reservation.ttl_sec` | `ReservationConfig.ttl_sec` | int 1..`max_ttl_sec` | 900 |
| `reservation.max_ttl_sec` | 같음 | int ≥ 1 | 86400 |
| `reservation.on_expire` | 같음 | `"settle_est"`\|`"void"` | `settle_est` |
| `reservation.max_per_call` | `ReservationConfig.max_per_call_nano` | USD str → `parse_usd` | `"5.00"` |
| `reservation.require_token_estimate` | 같음 | bool — true면 `--est`만 온 gate를 `BC-U014`로 거절 | false |
| `failure_guard.enabled` | 같음 | bool | true |
| `failure_guard.keys` | 같음 | `["job","job:model"]`의 부분집합 | 둘 다 |
| `failure_guard.threshold` / `cooldown_sec` / `multiplier` / `max_sec` / `streak_reset_sec` | 같음 | int ≥ 1 | 3 / 300 / 2 / 3600 / 3600 |
| `pricing.use_builtin` | 같음 | bool | true |
| `pricing.user_path` | `PricingConfig.user_path` | str → `Path`\|null | `pricing.json`(있으면) |
| `pricing.unknown_model` | 같음 | `"deny"`\|`"fallback"` | `deny` |
| `pricing.fallback_est` | `PricingConfig.fallback_est_nano` | USD str → `parse_usd` | `null` |
| `pricing.padding` | 같음 | Decimal 문자열, ≥ `"1"` | `"1"` |
| `audit.attempts_keep_days` / `void_keep_days` / `max_attempts_rows` | 같음 | int ≥ 1 | 7 / 90 / 500000 |
| `defaults` | `LimitSet(name="default")` | `{"windows":[...]}` | 기본 창 |
| `jobs.<name>` / `models.<name>` / `sessions.<name>` | `LimitSet(name=<name>)` | `{"windows":[...]}` | 선택 |
| `windows[].kind` | `WindowSpec.kind` | `"day"`\|`"month"`\|`"rolling"`\|`"calls"` | 필수 |
| `windows[].limit` | `WindowSpec.limit_nano` | USD str → `parse_usd` (금액 창) | kind ≠ calls |
| `windows[].limit_calls` | `WindowSpec.limit_calls` | int ≥ 1 | kind = calls |
| `windows[].window_sec` | `WindowSpec.window_sec` | int ≥ 1 | rolling/calls |
| `windows[].label` | `WindowSpec.label` | str | `""` |

창 종류별 필수 조합: `day`·`month`는 `limit`만, `rolling`은 `limit`+`window_sec`, `calls`는 `limit_calls`+`window_sec`. 위반은 `BC-E104`.

- JSON에는 `*_nano` 키가 **없다**. 금액은 항상 USD 문자열이고, 이름이 `*_nano`인 필드는 `config.py` 내부에서만 생긴다.
- `on_expire="void"`이면 `defaults.windows`에 `calls` 창이 **필수**다(없으면 `BC-E104` — M-11).
- `require_token_estimate=true`면 `gate --est`/`--est-nano`만 온 호출을 `BC-U014`로 거절한다(M-10).
- 충돌하는 이름(`sessions."*"`와 정확 이름)은 `resolve_limit_set`의 정확 > glob 순서로 풀린다(§4.7).

### 4.7 `policy.py`

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import tzinfo


@dataclass(frozen=True, slots=True)
class Bucket:
    kind: str                 # "global"|"job"|"model"|"session"
    name: str                 # "global" | job 이름 | model 이름 | session id
    limits: LimitSet


@dataclass(frozen=True, slots=True)
class WindowBounds:
    kind: str
    start: int
    end: int | None           # rolling이면 None
    label: str


def tz_for(config: "Config") -> tuple[tzinfo, tuple[str, ...]]:
    """zoneinfo → 실패 시 설정 오프셋 → 실패 시 시스템 로컬. 경고를 함께 돌려준다."""


def buckets_for(config: "Config", *, job: str, model: str,
                session: str | None) -> tuple[Bucket, ...]:
    """전역 → job → model → session 순서(고정). 적용되는 것만."""


def bounds_for(spec: "WindowSpec", now: int, tz: tzinfo) -> WindowBounds: ...


def resolve_limit_set(rules: Mapping[str, "LimitSet"], name: str) -> LimitSet | None:
    """정확 일치 → glob(가장 긴 패턴) → '*' → 없으면 None(그 버킷 규칙 없음)."""
```

**판정 순서**(고정, 테스트가 사유 문자열로 확인):

```
1. kill_switch          (파일/환경)
2. price resolution     (unknown_model)
3. per_call_cap
4. store open           (실패 → exit 5 또는 fail-open)
5. reap                 (만료 예약 정리)
6. cooldown
7. idem_key 재사용
8. 버킷 순서: global → job → model → session (고정)
   각 버킷 안의 창 순서: **설정 `windows` 배열에 적힌 순서 그대로** (기본 예시는 day → month → rolling → calls)
```

- **첫 실패에서 멈춘다.** `checks`에는 그때까지 평가한 창이 순서대로 남는다.
- 창 순서는 **설정이 정본**이다(S-04). 같은 버킷에 같은 종류의 창이 두 번 오면 설정 오류(`BC-E104`)다.

### 4.8 `store.py`

```python
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")

SCHEMA_VERSION = 1
APPLICATION_ID = 0x42554354
SCHEMA_SQL: str = "..."                    # §3.2 (SCHEMA_STATEMENTS를 ';\n'으로 이은 파생값)
SCHEMA_STATEMENTS: tuple[str, ...] = (...)  # init이 BEGIN IMMEDIATE 안에서 하나씩 실행


class Store:
    def __init__(self, con: sqlite3.Connection, path: Path) -> None: ...

    @classmethod
    def connect(cls, path: str | Path, *, create: bool = False,
                busy_timeout_ms: int = 5000,
                retry: "RetryPolicy | None" = None) -> "Store": ...

    def close(self) -> None: ...
    def __enter__(self) -> "Store": ...
    def __exit__(self, *exc: object) -> None: ...

    def transaction(self, fn: Callable[[sqlite3.Connection], T], *,
                    retry: "RetryPolicy | None" = None) -> T:
        """BEGIN IMMEDIATE → fn → COMMIT. busy면 백오프 재시도 후 StoreBusy."""

    def read_snapshot(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """BEGIN(지연) → fn → COMMIT. 한 스냅샷에서 일관된 읽기."""

    def integrity_check(self) -> str: ...
    def foreign_key_check(self) -> list[tuple]: ...
    def user_version(self) -> int: ...
    def application_id(self) -> int: ...
    def journal_mode(self) -> str: ...
    def index_names(self, table: str) -> set[str]: ...
    def table_names(self) -> set[str]: ...
    def meta_get(self, key: str) -> str | None: ...   # meta.testing_clock 등 (M-07)


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 5
    base_ms: int = 40
    max_ms: int = 1000
    jitter: bool = True
```

**연결 규칙**
- `create=False`이고 파일이 없으면 **열지 않고** `StoreUnavailable(BC-S404)`("budgetctl init"). SQLite는 없는 경로를 빈 DB로 만들어 버리므로 먼저 `Path.exists()`를 본다.
- 연결 직후 항상: `busy_timeout`, `foreign_keys=ON`, `synchronous=NORMAL`, `journal_mode=WAL`(읽기 결과 확인). `sqlite3.connect(..., timeout=busy_timeout_ms/1000)`도 같이 준다.
- DB 신원 판정은 **§3.2와 같은 규칙 하나**를 쓴다(M-04). `application_id`를 먼저 본다.

```
app_id = PRAGMA application_id, uv = PRAGMA user_version
1) uv == 0 and app_id in (0, APPLICATION_ID)  → 미초기화: init만 허용, gate/status/doctor는 BC-S404
2) app_id != APPLICATION_ID                   → BC-S404 (남의 DB)
3) uv < SCHEMA_VERSION                        → BC-S404 (구버전·미초기화: init 필요)
4) uv > SCHEMA_VERSION                        → BC-S503
5) 그 외                                       → 정상
```

  `app_id=0`·`uv=1`은 **2번**에 걸린다 — `run-journal`·`circuit-guard`의 장부가 정확히 이 상태다. 1번으로 빠지게 두면 `init`이 "already initialized"를 내고 `doctor --fix`가 남의 DB에 표를 심는다.
- `read_snapshot`은 `BEGIN`(지연)로 시작해 한 스냅샷에서 여러 SELECT를 실행한다(WAL). 쓰기는 없다.

**트랜잭션 규칙**
- `isolation_level=None`(autocommit)으로 연결하고, 트랜잭션은 **명시적 `BEGIN IMMEDIATE`** 로만 연다.
- `fn` 안에서 `Commit`/`Rollback`/`BEGIN`을 부르면 `InternalError`(`BC-X002`).
- `fn`이 예외를 내면 `ROLLBACK` 후 원 예외를 올린다. 롤백 실패는 원 예외에 붙인다.
- 재시도는 **`StoreBusy`(`BC-S501`)만** 대상이다. `sqlite3.OperationalError` 메시지에 `locked`/`busy`가 있을 때 그렇게 매핑된다. `BC-S504`(손상)·`BC-S502`(권한)·`BC-S500`은 재시도하지 않고 즉시 올린다.
- `PRAGMA busy_timeout`은 연결마다 설정한다. 재시도는 그 위의 마지막 방어선이다.

**예외 매핑 (M-06)** — 손상 파일은 `sqlite3.DatabaseError`를 내고 이는 `OperationalError`가 **아니다**(프로브 B-5). 그래서 `isinstance(exc, OperationalError)`로 판정하면 `BC-X001` exit 2로 떨어진다. 연결·트랜잭션·스냅샷·`init` 네 곳은 **이 함수 하나**를 통과시킨다.
```python
_NON_DB = ("file is not a database", "malformed", "disk i/o error",
           "database disk image is malformed")


def _as_store_error(exc: sqlite3.Error) -> StoreError:
    low = str(exc).lower()
    if isinstance(exc, sqlite3.IntegrityError):
        return StoreError(str(exc))                        # BC-S500 (doctor는 BC-I601로 재분류)
    if "locked" in low or "busy" in low:
        return StoreBusy(str(exc))                         # BC-S501 (유일한 재시도 대상)
    if "readonly" in low or "unable to open" in low or "permission" in low:
        return StoreUnavailable(str(exc), code="BC-S502")
    if isinstance(exc, sqlite3.DatabaseError) and any(k in low for k in _NON_DB):
        return StoreUnavailable(str(exc), code="BC-S504")
    return StoreError(str(exc))                            # BC-S500
```

- 테스트: 손상 파일 → `gate` exit 5 `BC-S504`, `doctor` exit 6(A11). `IntegrityError`는 `doctor`에서 `BC-I601`, 그 외 경로에서는 `BC-S500`.
- `init` 안의 `sqlite3.Error`도 같은 매핑을 쓰고, 실패하면 `BEGIN IMMEDIATE`를 `ROLLBACK`한다.

### 4.9 `ledger.py`

```python
from __future__ import annotations

from typing import Iterator, Mapping, Sequence

from .clock import Clock
from .config import Config
from .models import (Cooldown, DriftReport, GateDecision, Settlement, StatusReport)


class BudgetLedger:
    """스레드 안전하지 않다. 연결 하나를 여러 스레드가 공유하지 않는다.

    스레드·프로세스마다 `BudgetLedger.open()`으로 자기 연결을 연다. CLI는 명령마다 하나.
    """

    def __init__(self, store: "Store", config: Config, *, clock: Clock | None = None,
                 pricing: "PricingTable | None" = None) -> None: ...

    @classmethod
    def open(cls, path: str | "Path" | None = None, *, config: Config | None = None,
             clock: Clock | None = None, create: bool = False) -> "BudgetLedger": ...

    def close(self) -> None: ...
    def __enter__(self) -> "BudgetLedger": ...
    def __exit__(self, *exc: object) -> None: ...

    # --- 판정 ---
    def gate(self, *, job: str, model: str, session: str | None = None,
             est: str | "Decimal" | None = None, est_nano: int | None = None,
             input_tokens: int | None = None, output_tokens: int | None = None,
             cached_input_tokens: int = 0,
             ttl_sec: int | None = None, idem_key: str | None = None,
             check_only: bool = False, fail_open: bool | None = None,
             meta: Mapping[str, object] | None = None) -> GateDecision: ...

    # 내부: _estimate(model, est, est_nano, input_tokens, output_tokens,
    #                cached_input_tokens) -> Estimate | None  (§5.1의 셋 중 하나 규칙)

    # --- 닫기 ---
    def settle(self, reservation_id: str, *,
               input_tokens: int | None = None, output_tokens: int | None = None,
               cached_input_tokens: int = 0,
               actual: str | "Decimal" | None = None,
               force: bool = False) -> Settlement: ...

    def fail(self, reservation_id: str | None = None, *,
             job: str | None = None, model: str | None = None,
             reason: str = "error", count: bool = True) -> "FailureResult": ...

    def void(self, reservation_id: str, *, reason: str = "void") -> Settlement: ...

    def ok(self, *, job: str, model: str | None = None) -> int:
        """성공 기록: 스트릭·쿨다운 리셋. 리셋한 키 수를 돌려준다.

        `model`이 없으면 해당 job의 `job\x1f…` 키와 모든 `job:model\x1f…` 키도 리셋한다(S-08).
        """

    # --- 조회 ---
    def status(self, *, job: str | None = None, model: str | None = None,
               session: str | None = None, all_jobs: bool = False) -> StatusReport: ...

    def drift(self, *, since: int, min_n: int = 5,
              group: str = "model") -> DriftReport: ...

    def drift_report(self, **kwargs: object) -> DriftReport:
        """`drift`의 별칭(계약서의 이름). 같은 동작."""

    def cooldowns(self) -> tuple[Cooldown, ...]: ...
    def resume(self, *, job: str, model: str | None = None) -> int:
        """수동 해제: 해당 키의 `streak=0, cooldown_until=0, cooldown_level=0` (성공과 동일, S-08)."""

    # --- 운영 ---
    def kill_state(self) -> "KillState": ...
    def kill(self, reason: str = "manual") -> "KillState": ...
    def unkill(self) -> "KillState": ...
    def reap(self, *, now: int | None = None) -> int: ...

    def expire_stale_reservations(self, *, now: int | None = None) -> int:
        """`reap`의 별칭(계약서의 이름). 만료 예약을 정책대로 닫고 건수를 돌려준다."""
    def prune(self, *, attempts_days: int, void_days: int,
              dry_run: bool = False, force: bool = False,
              now: int | None = None) -> "PruneResult":
        """오래된 attempts·void 정리. `attempts` 하한은 `max(attempts_days, 최장 calls 창)`이고
        `--force`일 때만 그 하한을 넘긴다(S-10)."""
    def export(self, *, since: int, until: int | None = None) -> "Iterator[dict]": ...
```

`FailureResult`·`KillState`·`PruneResult`는 `models.py`에 둔다:

```python
@dataclass(frozen=True, slots=True)
class FailureResult:
    reservation_id: str | None
    voided: bool
    streak: int
    cooldown_until: int | None
    cooldown_level: int
    keys: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class KillState:
    on: bool
    source: str | None            # "file" | "env" | None
    path: str | None
    reason: str | None

@dataclass(frozen=True, slots=True)
class PruneResult:
    attempts_deleted: int
    ledger_deleted: int
    dry_run: bool
```

### 4.10 `jsonio.py`

```python
def dumps(obj: object) -> str:
    """정규 JSON 한 줄: ensure_ascii=False, sort_keys=True, separators=(',', ':')."""

def emit(obj: object, *, stream=None) -> None:
    """UTF-8 한 줄 + '\\n'. UnicodeEncodeError면 errors='replace'로 재시도."""
```

---

## 5. `gate` 알고리즘 상세

### 5.1 입력 검증 (트랜잭션 전)

| 검사 | 규칙 | 오류 |
|---|---|---|
| `job` | 1~128자, 제어문자(`\x00-\x1f\x7f`) 금지, 앞뒤 공백 금지, `-`로 시작 금지 | `BC-U010` |
| `model` | 같음. 대소문자 보존 | `BC-U010` |
| `session` | 있으면 같음 | `BC-U010` |
| `est` / `est_nano` / 토큰 | 셋 중 **정확히 하나**. 둘 이상이면 `BC-U004`, 모두 없으면 `BC-U003` | `BC-U004`/`BC-U003` |
| 토큰 | 0 이상 정수, 각 ≤ 10_000_000, `cached ≤ input` | `BC-U011` |
| `est` | USD `str`/`Decimal`만. `parse_usd`(음수·NaN·Inf는 `BC-E12x`), `int`는 `BC-U008`, `float`은 `BC-U007`, `≤ MAX_AMOUNT_NANO` | `BC-E12x`/`BC-U007`/`BC-U008` |
| `est_nano` (`--est-nano`) | 정수 → `check_nano` (음수 `BC-E121`, 상한 `BC-E123`). `require_token_estimate=true`면 `BC-U014` | `BC-E121`/`BC-E123`/`BC-U014` |
| `ttl_sec` | 1 ~ `max_ttl_sec`(기본 86400) | `BC-U005` |
| `idem_key` | 1~128자, 같은 문자 규칙 | `BC-U010` |
| `meta` | JSON 직렬화 후 ≤ 2048 bytes. 시스템 키(`rates`, `price_source`, `fail_reason`)는 예약하고 사용자 값은 `"user"` 아래에 넣는다 | `BC-U012` |

> **추정액이 0인 호출**은 명시적으로 `--est 0` 또는 무료 모델의 토큰 추정으로만 만들어진다. 토큰 없이 모델이 무료라는 이유로 자동 0을 만들지 않는다(무료 정책 변경이 조용한 지출이 되는 것을 막는다).

### 5.2 트랜잭션 의사코드 (정확한 순서)

```python
def gate(self, *, job, model, session=None, est=None, est_nano=None,
         input_tokens=None, output_tokens=None, cached_input_tokens=0,
         ttl_sec=None, idem_key=None, check_only=False, fail_open=None, meta=None):
    now = self.clock.now()
    # 1. 검증 (위 표). est/est_nano/토큰 중 정확히 하나.
    kill = self.kill_state()                       # 파일 + env. DB 안 연다.
    if kill.on:
        # 킬 스위치는 단가 해석보다 먼저다. 추정 전이면 est_nano는 None(attempts에 NULL).
        if not check_only:                             # check_only는 쓰기 0 (M-03)
            self._log_attempt_best_effort(now, job, model, session, "block",
                                          "kill_switch", None, None, None, None, None)
        return GateDecision(allowed=False, reason="kill_switch", est_nano=None,
                            est_source=None, ...)

    # 2. 추정액 (단가표는 DB 없이 읽는다. 추정 전 거절이면 None)
    est_source = "explicit" if (est is not None or est_nano is not None) else "tokens"
    if est_source == "explicit" and self.config.reservation.require_token_estimate:
        raise UsageError("token estimate required (reservation.require_token_estimate=true)",
                         code="BC-U014")              # M-10
    estimate = self._estimate(model, est, est_nano, input_tokens, output_tokens,
                              cached_input_tokens)
    if estimate is None:                             # unknown_model=deny
        if not check_only:
            self._log_attempt_best_effort(now, job, model, session, "block",
                                          "unknown_model", None, None, None, None, None)
        return GateDecision(allowed=False, reason="unknown_model", est_nano=None,
                            est_source=None, ...)
    est_nano = estimate.nano
    price_source = estimate.price_source
    rates = estimate.rates

    # 3. 호출 단건 상한
    if est_nano > self.config.reservation.max_per_call_nano:
        if not check_only:
            self._log_attempt_best_effort(now, job, model, session, "block",
                                          "per_call_cap", est_nano, None, None, None, est_source)
        return GateDecision(allowed=False, reason="per_call_cap", est_nano=est_nano,
                            est_source=est_source, ...)

    # 4. 저장소
    try:
        self._ensure_open()
    except StoreError:
        if check_only:
            raise                                   # 판정 자체를 모른다 → exit 5 (M-03)
        if fail_open is True or (fail_open is None and self.config.storage.fail_open):
            return GateDecision(allowed=True, reason="store_unavailable",
                                reservation_id=None, est_nano=est_nano,
                                est_source=est_source, warnings=("BC-W020",))
        raise

    # 5. 한 트랜잭션 (check_only면 read_snapshot으로 같은 계산, 쓰기 없음)
    def _decide(con, *, mutate):
        if mutate:
            reaped = self._reap_tx(con, now)         # 정책 적용, LIMIT 500 배치
        failed = self._cooldown_tx(con, job, model, now)
        if failed is not None:
            if mutate:
                self._log_attempt_tx(con, now, ..., "block", "cooldown", ...)
            return GateDecision(allowed=False, reason="cooldown", ...)

        if idem_key and mutate:                      # 재사용 조회는 쓰기 경로에서만(S-09)
            row = self._find_idem_tx(con, job, idem_key)
            if row is not None:
                return self._reuse_tx(con, row, now, job, model, est_nano,
                                      est_source, ...)

        checks: list[WindowCheck] = []
        for bucket in buckets_for(self.config, job=job, model=model, session=session):
            for spec in bucket.limits.windows:
                bounds = bounds_for(spec, now, self.tz)
                if spec.kind == "calls":
                    used_calls = self._count_calls_tx(con, bucket, bounds, now)
                    ok = used_calls + 1 <= spec.limit_calls
                    checks.append(...)
                    if not ok:
                        if mutate:
                            self._log_attempt_tx(con, now, ..., "block", "calls_limit", ...)
                        return GateDecision(allowed=False, reason="calls_limit",
                                            retry_after_sec=self._retry_after_tx(
                                                con, bucket, bounds, spec, used_calls, None, now),
                                            ...)
                else:
                    used = self._sum_tx(con, bucket, bounds, now)
                    if used > MAX_TOTAL_NANO:
                        raise IntegrityFailure(...)
                    ok = used + est_nano <= spec.limit_nano
                    checks.append(...)
                    if not ok:
                        reason = {"day": "day_limit", "month": "month_limit",
                                  "rolling": "rolling_limit"}[spec.kind]
                        if mutate:
                            self._log_attempt_tx(con, now, ..., "block", reason, ...)
                        return GateDecision(allowed=False, reason=reason,
                                            scope_kind=bucket.kind, scope_name=bucket.name,
                                            window_kind=spec.kind, window_start=bounds.start,
                                            window_end=bounds.end, used_nano=used,
                                            limit_nano=spec.limit_nano,
                                            retry_after_sec=self._retry_after_tx(
                                                con, bucket, bounds, spec, used, est_nano, now),
                                            checks=tuple(checks))

        if not mutate:
            return GateDecision(allowed=True, reason="ok", reservation_id=None,
                                est_nano=est_nano, est_source=est_source, ...)
        rid = uuid.uuid4().hex
        con.execute(INSERT_LEDGER, (...))
        self._log_attempt_tx(con, now, ..., "allow", "ok", rid=rid, est_source=est_source)
        return GateDecision(allowed=True, reason="ok", reservation_id=rid,
                            est_nano=est_nano, est_source=est_source, ...)

    if check_only:
        return self.store.read_snapshot(lambda con: _decide(con, mutate=False))
    try:
        return self.store.transaction(lambda con: _decide(con, mutate=True))
    except (StoreBusy, StoreUnavailable):
        if fail_open is True or (fail_open is None and self.config.storage.fail_open):
            return GateDecision(allowed=True, reason="store_unavailable",
                                reservation_id=None, est_nano=est_nano,
                                est_source=est_source, warnings=("BC-W020",))
        raise
```

**구현 구조(고정)**: 판정 본체를 `_decide(con, *, mutate: bool)` 하나로 두고, `mutate=False`에서는 `_reap_tx`·`_log_attempt_tx`·`_reuse_tx`의 attempts 기록·`INSERT_LEDGER`를 **모두 건너뛴다**. 트랜잭션 **앞**에서 도는 킬 스위치·`unknown_model`·`per_call_cap`의 best-effort 로그도 `if not check_only:`로 막는다(M-03). `check_only`는 `store.read_snapshot(lambda con: _decide(con, mutate=False))`, 일반은 `store.transaction(lambda con: _decide(con, mutate=True))`로 부른다. 이렇게 해야 "읽기가 쓰지 않는다"가 코드 한 곳에서 보장된다.

**`fail_open`은 트랜잭션 실패에도 적용된다.** `store.transaction`이 `StoreBusy`/`StoreUnavailable`로 끝나면(롤백 완료 상태) `fail_open`이면 허용 + `BC-W020`, 아니면 예외를 그대로 올린다. 단 `check_only`에는 fail-open을 적용하지 않는다 — 저장소가 열리지 않는 4단계에서도, 트랜잭션 실패에서도 판정 자체를 모르므로 **exit 5**다(M-03).

**`check_only=True`의 만료 처리**: 정리하지 않으므로, `on_expire=void`인데 아직 reap 안 된 예약은 check_only에서 더 보수적으로(합산에 포함) 계산된다. 이 차이를 CLI 도움말에 적는다.

`check_only=True`일 때: **같은 판정을 계산하되 INSERT와 `attempts` 기록을 하지 않는다**. `reused` 조회도 하지 않는다(부작용 없음). 만료 정리도 하지 않는다(읽기 전용) — 대신 만료된 예약을 **이미 회수된 것으로 가정**하지 않고 현재 상태 그대로 합산한다. 즉 `check_only`는 "지금 DB 기준으로 다음 gate가 통과할까"의 근사이며, 문서·CLI 도움말에 그렇게 적는다.


### 5.3 정확한 SQL

```python
INSERT_LEDGER = """
INSERT INTO ledger
  (id, job, model, session, state, est_nano, actual_nano,
   input_tokens, output_tokens, cached_input_tokens, estimated, reconciled,
   started_at, expires_at, settled_at, voided_at, closed_reason, price_source, idem_key, meta)
VALUES (?,?,?,?,'reserved',?,NULL,NULL,NULL,NULL,0,0,?,?,NULL,NULL,NULL,?,?,?)
"""

SUM_SQL = {
  "global":  "SELECT COALESCE(SUM(COALESCE(actual_nano, est_nano)),0) FROM ledger "
             "WHERE state <> 'void' AND started_at >= ? AND started_at <= ?",
  "job":     "SELECT COALESCE(SUM(COALESCE(actual_nano, est_nano)),0) FROM ledger "
             "WHERE state <> 'void' AND started_at >= ? AND started_at <= ? AND job = ?",
  "model":   "SELECT COALESCE(SUM(COALESCE(actual_nano, est_nano)),0) FROM ledger "
             "WHERE state <> 'void' AND started_at >= ? AND started_at <= ? AND model = ?",
  "session": "SELECT COALESCE(SUM(COALESCE(actual_nano, est_nano)),0) FROM ledger "
             "WHERE state <> 'void' AND started_at >= ? AND started_at <= ? AND session = ?",
}

COUNT_CALLS_SQL = {
  "job":     "SELECT COUNT(*) FROM attempts WHERE decision='allow' AND ts >= ? AND ts <= ? AND job = ?",
  "model":   "SELECT COUNT(*) FROM attempts WHERE decision='allow' AND ts >= ? AND ts <= ? AND model = ?",
  "session": "SELECT COUNT(*) FROM attempts WHERE decision='allow' AND ts >= ? AND ts <= ? AND session = ?",
  "global":  "SELECT COUNT(*) FROM attempts WHERE decision='allow' AND ts >= ? AND ts <= ?",
}

REAP_BATCH = 500        # S-11: 만료 정리는 배치로 끊는다.

REAP_VOID = """
UPDATE ledger SET state='void', voided_at=?, closed_reason='expired_void'
WHERE id IN (SELECT id FROM ledger WHERE state='reserved' AND expires_at <= ?
             ORDER BY expires_at LIMIT 500)
"""

REAP_SETTLE_EST = """
UPDATE ledger SET state='settled', actual_nano=est_nano, estimated=1,
                  settled_at=?, closed_reason='expired_estimated'
WHERE id IN (SELECT id FROM ledger WHERE state='reserved' AND expires_at <= ?
             ORDER BY expires_at LIMIT 500)
"""

# S-09: 멱등 키는 job 안에서 유일하고, void 행은 키를 놓는다.
FIND_IDEM = ("SELECT id, job, model, session, state, est_nano, estimated, expires_at "
             "FROM ledger WHERE job = ? AND idem_key = ? AND state <> 'void' "
             "ORDER BY started_at DESC LIMIT 1")

# M-09: 창 밖 과거 행이 MIN에 섞이지 않도록 창 필터를 넣는다.
RETRY_AFTER_ROLLING = ("SELECT MIN(started_at) FROM ledger "
                       "WHERE state <> 'void' AND started_at >= ? AND started_at <= ?")
RETRY_AFTER_CALLS = ("SELECT MIN(ts) FROM attempts "
                     "WHERE decision='allow' AND ts >= ? AND ts <= ?{scope}")

SETTLE_FROM_RESERVED = """
UPDATE ledger
SET state='settled', actual_nano=?, input_tokens=?, output_tokens=?, cached_input_tokens=?,
    estimated=0, reconciled=?, settled_at=?, closed_reason='settled'
WHERE id=? AND state='reserved'
"""

SETTLE_FROM_ESTIMATED = """
UPDATE ledger
SET actual_nano=?, input_tokens=?, output_tokens=?, cached_input_tokens=?,
    estimated=0, reconciled=1, settled_at=?, closed_reason='settled'
WHERE id=? AND state='settled' AND estimated=1
"""

SETTLE_FROM_VOID = """
UPDATE ledger
SET state='settled', actual_nano=?, input_tokens=?, output_tokens=?, cached_input_tokens=?,
    estimated=0, reconciled=1, settled_at=?, voided_at=NULL, closed_reason='settled'
WHERE id=? AND state='void'
"""

VOID_TX = """
UPDATE ledger
SET state='void', voided_at=?, closed_reason=?
WHERE id=? AND state='reserved'
"""

INSERT_ATTEMPT = """
INSERT INTO attempts (ts, job, model, session, decision, reason, scope_kind, scope_name,
                      window_kind, used_nano, limit_nano, est_nano, est_source, ledger_id)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

COOLDOWN_SELECT = """
SELECT guard_key, streak, cooldown_until, cooldown_level, last_failure_at
FROM failures WHERE guard_key = ?
"""
```

- `SUM_SQL`의 스코프 절은 **화이트리스트 딕셔너리에서만** 고른다. 사용자 값을 절에 붙이지 않는다(전부 `?` 바인딩).
- `REAP_*`의 `rowcount`가 `REAP_BATCH`와 같으면 만료가 더 남았다는 뜻이다 — 다음 gate가 이어서 정리한다(멱등). `doctor --fix`는 LIMIT 없이 전량 정리한다.
- `RETRY_AFTER_*`는 **창 시작 필터**를 반드시 포함한다. 빼면 창 밖의 오래된 행이 `MIN`에 걸려 음수가 되고 `null`로 clamp된다(프로브 B-6: 창 안 3000초가 남았는데 `-3600`).
- `COALESCE(actual_nano, est_nano)`에서 `actual_nano=0`(정산 0원)이면 0이 쓰인다 — `COALESCE`가 맞다.
- `state='void'` 행은 두 종류(수동·실패·만료) 모두 0이다.
- SQLite의 `SUM`이 64비트를 넘으면 `OperationalError: integer overflow`를 낸다. 이를 잡아 `IntegrityFailure(BC-I603)`로 바꾼다(REAL로 승격시키는 `TOTAL()`은 쓰지 않는다).

### 5.4 판정 결과의 필드 규칙

| 상황 | `reason` | `scope_*` | `window_*` | `used/limit` | `retry_after_sec` |
|---|---|---|---|---|---|
| 허용 | `ok` | 마지막 평가 버킷? → **null** | null | null | null |
| 허용(멱등 재사용) | `ok`, `reused=True` | null | null | null | null |
| `store_unavailable` (fail-open) | `store_unavailable` | null | null | null | null |
| 킬 스위치 | `kill_switch` | null | null | null | null |
| 단가 없음 | `unknown_model` | null | null | null | null |
| 단건 상한 | `per_call_cap` | null | null | null | null |
| 한도 | `day_limit` 등 | 실패 버킷 | 실패 창 | 그 창의 값 | 아래 |
| 한도인데 `est>limit` & `used=0` | `*_limit` + `retry_after=null` | 같음 | 같음 | 0 | null |
| 쿨다운 | `cooldown` | `cooldown`? → `scope_kind="job", name=job` | null | null | 남은 초 |

`retry_after_sec`:
- `day`/`month`: `end - now`
- `rolling`: `min(started_at) + window_sec - now` (`state<>'void'` **그리고 `started_at >= bounds.start`**인 행 중, 없으면 null — M-09)
- `calls`: `min(ts) + window_sec - now` (`decision='allow'` **그리고 `ts >= bounds.start`**인 행 중, 없으면 null)
- 값은 0 이상 정수, 미래가 아니면 null.

### 5.5 경합·TOCTOU 방어표

| 위험 | 방어 | 테스트 |
|---|---|---|
| 두 프로세스가 같은 잔액을 보고 둘 다 예약 | `BEGIN IMMEDIATE`가 쓰기 잠금을 먼저 잡고, 합산·삽입이 그 안 | A1, A2 |
| `settle`가 합산 직후 `est→actual`로 바꿔 합계가 줄어듦 | 두 동작 모두 같은 잠금에서 직렬화. 줄어든 뒤의 gate는 더 허용할 수 있다(정상) | A3 |
| 만료 정리와 gate가 동시에 | 둘 다 `BEGIN IMMEDIATE`. 두 번째는 `rowcount=0` | A7 |
| 같은 `idem_key` 동시 | unique partial index + 같은 잠금 | A8 |
| BUSY로 gate 실패 | busy_timeout → 백오프 재시도 → exit 5(fail-closed) | A9 |
| 외부 프로세스가 `BEGIN EXCLUSIVE` | busy_timeout 소진 → exit 5 | A9 |
| 시계가 뒤로 감 | `started_at <= now` 필터로 미래 행 제외 + `BC-W040` | W-스큐 |
| `est`를 0으로 위조 | `attempts.est_source='explicit'` 기록 + `require_token_estimate`로 거절 + 기본 `calls` 창(60m/120회) + `BC-W064` 경고 (M-10) | `test_est_source`, `test_status_warn_explicit` |

### 5.6 `check_only`와 `fail_open`

| 옵션 | 동작 |
|---|---|
| `--check-only` | 판정만. **DB 쓰기 0** — 정리(reap)·attempts(킬 스위치·단가 없음·거절·허용 모두)·예약 모두 없음. 통과면 exit 0, 거절이면 exit 3 |
| `--fail-open` | **저장소 판정 불가일 때만** 허용으로 진행. `reservation_id=null`, 경고 `BC-W020`, exit 0 |
| 둘 함께 | `check_only`가 우선. 저장소 불가면 exit 5 (fail-open은 예약을 만들 수 없으므로 의미 없음) |

`fail_open=True`는 **명시적 플래그 또는 설정**으로만 켠다. 기본은 꺼짐이다. fail-open으로 통과한 호출은 `reservation_id`가 **null**이므로 호출자는 `settle`을 부를 수 없다(장부에 남지 않는다). 셸 통합에서는 `rid`가 비었는지 반드시 확인한다(부록 B.1).

테스트: `check_only + STOP 파일 → ledger/attempts 0행`, `check_only + 잠긴 DB(또는 손상 파일) → exit 5`, `check_only + unknown_model → attempts 0행`(M-03).

### 5.7 `gate` 엣지 표 (구현자가 테스트로 옮긴다)

| # | 상황 | 기대 |
|---|---|---|
| E1 | 한도 10, 사용 9.95, est 0.05 | 허용(등호) |
| E2 | 한도 10, 사용 9.95, est 0.06 | 거절 `day_limit`, used=9.95, limit=10 |
| E3 | 전역 10/일, job 3/일, job 사용 2.99, est 0.01 | 허용 |
| E4 | job 3/일 사용 3.00, 전역 여유 | 거절 `day_limit` scope=job |
| E5 | model 창만 초과 | 거절 scope=model |
| E6 | session 인자 없음, session 규칙 있음 | session 버킷 건너뜀 |
| E7 | 모델 단가 없음 | 거절 `unknown_model`, attempts 기록 |
| E8 | 한도 0인 job + 무료 모델, est 0 | 허용 |
| E9 | 무료 모델 아님, est 0.01, 한도 0 | 거절 `day_limit` used=0 limit=0, retry null |
| E10 | est 6, 단건 상한 5 | 거절 `per_call_cap` |
| E11 | 킬 스위치 파일 존재 | 거절 `kill_switch`, DB 안 열어도 됨 |
| E12 | `BUDGETCTL_KILL=1` | 같음, source=env |
| E13 | 만료 예약 3건(`void` 정책) + 새 gate | 정리 후 합산에서 빠짐 |
| E14 | 만료 예약 3건(`settle_est`) | 정리 후 추정액이 합산에 남음 |
| E15 | 쿨다운 중 gate | 거절 `cooldown`, retry_after 남은 초 |
| E16 | 같은 `idem_key` 두 번(reserved) | 두 번째 허용, 같은 rid, `reused=True` |
| E17 | 같은 key인데 est·session이 다름 | exit 4 `BC-R406` |
| E18 | `calls` 창 60초 30회, 30회 사용 | 31번째 거절 `calls_limit` |
| E19 | `now`가 미래 행보다 작음 | 미래 행 제외, 경고 `BC-W040` |
| E20 | job 이름 128자 | 허용. 129자 → `BC-U010` |
| E21 | 라이브러리 `gate(est=10)`(int) | exit 1 `BC-U008`, ledger·attempts 0행 (C-01). CLI의 `--est 10`은 문자열이라 `$10`이다 |
| E22 | `gate --est-nano 10000000` | 허용, est `$0.01`, `est_source="explicit"` (C-01) |
| E23 | `--check-only` + STOP 파일 | exit 3, ledger·attempts **0행** (M-03) |
| E24 | `require_token_estimate=true` + `--est 0.05` | exit 1 `BC-U014` (M-10) |
| E25 | `app_id=0`·`user_version=1`인 가짜 DB에 gate/doctor | `BC-S404` exit 5/6, 표 목록 불변 (M-04) |

---

## 6. `settle` / `void` / `fail` 상세

### 6.1 `settle` 입력과 비용 결정

| 입력 조합 | 비용 계산 |
|---|---|
| `actual` (USD) | 그대로. 토큰 인자와 함께 주면 `BC-U004` |
| `input_tokens` + `output_tokens` (+`cached_input_tokens`) | 예약 `meta`의 단가 스냅샷으로 계산 |
| 토큰인데 스냅샷 없음(예약이 `--est`로 만들어짐) | 현재 단가표로 계산 + 경고 `BC-W050` |
| 토큰인데 `meta`가 깨짐 | 스냅샷 없음으로 보고 현재 단가표 + `BC-W050` |
| 아무것도 없음 | `BC-U003` |

- `actual`은 **USD `str`/`Decimal`만** 받는다. `int`는 `BC-U008`, `float`은 `BC-U007`(C-01). `--actual 0.034`는 문자열이다.
- 토큰 인자는 정수다(`input_tokens` 등) — 이름에 단위가 없지만 금액이 아니라 개수다.

**계산식** (전부 정수):

```python
uncached_in = input_tokens - cached_input_tokens          # >= 0 검증
cost = cost_from_tokens(uncached_in, rates.in_nano_per_million)
if cached_input_tokens:
    rate = rates.cached_in_nano_per_million or rates.in_nano_per_million
    cost += cost_from_tokens(cached_input_tokens, rate)
cost += cost_from_tokens(output_tokens, rates.out_nano_per_million)
```

- `cached_input_tokens > input_tokens` → `BC-U011`.
- `cost > MAX_AMOUNT_NANO` → `BC-E123` (그 호출은 장부에 넣을 수 없다. 호출자는 `--actual`로 나눠 보고해야 한다).
- `actual > est * 3` (est>0) → 경고 `BC-W051` (드리프트 신호). 거절하지 않는다.
- `actual`이 `est`보다 커도 **이미 쓴 돈**이므로 받아들인다. 다음 gate부터 한도가 더 일찍 닫힌다.

**트랜잭션 순서**

```
def txn(con):
    row = SELECT ... WHERE id=?                     # 없으면 BC-R404
    if row.state == 'settled':
        if row.estimated:                       # 만료 추정 정산 → 실측으로 교체(§6.5)
            UPDATE ledger SET actual_nano=?, estimated=0, reconciled=1, settled_at=?, ...
            WHERE id=? AND state='settled' AND estimated=1
            warn BC-W030
        elif same amount: return unchanged
        elif force:   UPDATE ... reconciled=1     # 수동 교정
        else: raise BC-R406
    elif row.state == 'void':
        if not force: raise BC-R405
        # force: 부활. UPDATE ... WHERE id=? AND state='void'. 경고 BC-W031
    elif row.state == 'reserved':
        UPDATE ledger SET state='settled', ... WHERE id=? AND state='reserved'
        if row.expires_at <= now:
            warn BC-W030                         # 만료됐지만 정산은 받는다
    if rowcount != 1: raise BC-R405
    reset_failure_streak(con, job, model, now)       # 성공은 스트릭을 리셋
    return Settlement(...)
```

- `settled_at`은 `now`. `closed_reason='settled'`.
- `reconciled`: 같은 예약을 두 번째로 **다른 값**으로 교정했거나, 만료 추정 정산을 실제값으로 덮었으면 1.
- `estimated`: 일반 정산은 0. 만료 추정 정산 행을 실제값으로 덮으면 0이 된다(더 이상 추정이 아니다).

### 6.2 멱등성 표

| 현재 상태 | 요청 | 결과 | exit | `changed` |
|---|---|---|---|---|
| `reserved` | settle(같은 값) | `settled` | 0 | true |
| `settled`(`estimated=0`) | settle(같은 값) | no-op | 0 | false |
| `settled`(`estimated=0`) | settle(다른 값) | 거절 | 4 (`BC-R406`) | — |
| `settled`(`estimated=0`) | settle(다른 값, `--force`) | 교정, `reconciled=1` | 0 | true |
| `settled`(`estimated=1`) | settle(같은 값/다른 값) | 실측으로 교체, `BC-W030` | 0 | true |
| `void` | settle | 거절 | 4 (`BC-R405`) | — |
| `void` | settle(`--force`) | 부활, 경고 `BC-W031` | 0 | true |
| `reserved` | void | `void` | 0 | true |
| `void` | void | no-op | 0 | false |
| `settled` | void | 거절 | 4 (`BC-R405`) | — |
| `reserved` | fail | `void` + 스트릭 | 0 | true |
| `void`(`void`·`failed`) | fail | no-op(이미 닫힘) + 스트릭 기록 없음 | 0 | false |
| `void`(`expired_void`) | fail | 원장 불변 + **스트릭 +1** (죽은 루프 증거, M-11) | 0 | false |
| `settled` | fail | 거절 | 4 (`BC-R405`) | — |
| 없음 | settle/void/fail --id | 거절 | 4 (`BC-R404`) | — |

> 같은 값 판정은 **nano 정수 동등**이다. `"0.05"`와 `50000000`은 같다.
> 예외: `estimated=1`(만료 추정 정산) 행을 실제값으로 덮는 경우는 §6.5에 따라 `--force` 없이 허용하고 `BC-W030`을 낸다. 이때 `estimated=0`, `reconciled=1`이 된다.
> **멱등 재사용(S-09)**: `uq_ledger_idem`은 `state <> 'void'`에만 걸린다. ① 재사용도 `attempts(decision='allow', reason='idem_reuse')` 1행을 남겨 `calls` 창·`status`가 재시도를 본다. ② 원 예약이 `settled`(`estimated=1`)이면 `reused=True`로 돌려주고 늦은 실측 정산을 허용한다(§6.5). ③ reap이나 수동 취소로 `void`가 된 키는 인덱스에서 빠지므로 **새 예약을 만들 수 있다** — 재시도 흐름이 exit 4로 죽지 않는다.

### 6.3 `void` 규칙

- `reason` 기본 `"void"`, 최대 200자, 제어문자 금지. `closed_reason='void'`.
- **실패로 세지 않는다.** 운영자 취소·드라이런 중단·잘못된 예약 정리에 쓴다.
- 정산된 돈은 되돌리지 않는다. `void`는 **아직 지출이 확정되지 않은 예약**만 닫는다.

### 6.4 `fail` 규칙

```python
def fail(self, reservation_id=None, *, job=None, model=None, reason="error", count=True):
    if reservation_id is None and job is None:
        raise UsageError(..., code="BC-U003")
```

| 인자 | 동작 |
|---|---|
| `--id`만 | 그 예약을 `void`(`closed_reason='failed'`). job/model은 행에서 읽는다. `count=True`면 스트릭 +1 |
| `--job` (+`--model`)만 | 원장을 건드리지 않고 스트릭만 +1 |
| `--id` + `--job/--model` | 행의 값과 다르면 `BC-R406` (다른 작업의 실패를 섞지 않는다) |
| `--no-count` | `void`만, 스트릭 없음 |
| 이미 `void`(`void`·`failed`) | no-op, 스트릭도 건드리지 않는다(중복 `fail`이 쿨다운을 앞당기지 않게) |
| `void`(`expired_void`) | 원장은 그대로 두고 **스트릭 +1** — 만료 void 뒤 늦은 `fail`은 죽은 루프의 증거다(M-11) |

- `reason`은 `void_reason`이 아니라 `closed_reason='failed'`로 닫고, 원 사유는 `meta`에 `{"fail_reason": "..."}`로 남긴다(≤2048 bytes). **`meta`를 덮어쓰지 말고 읽어 병합한다** — 예약 시 저장한 `rates`/`price_source` 스냅샷을 잊으면 반납 정산이 `BC-W050`으로 떨어진다(S-15).
- 프로바이더가 실패 호출에도 입력 토큰을 과금했다면 `fail` 대신 `settle --actual`로 정산하고, 그 뒤 `fail --job --model --no-count`로 실패만 기록한다. README에 이 순서를 적는다.

### 6.5 만료 예약과 늦은 정산

- 예약이 `expires_at`을 지났지만 아직 reap되지 않았으면 `state='reserved'`다. 이때 `settle`은 **정상 정산**하고 경고 `BC-W030`을 낸다.
- `settle_est` 정책으로 이미 `settled`(`estimated=1`)가 된 뒤 실제값이 오면 `--force` 없이도 **덮어쓴다**: `actual`을 실제값으로, `estimated=0`, `reconciled=1`, 경고 `BC-W030`. 이 경로만 "추정 정산 후 실제 정산"을 허용한다(같은 예약의 추정값을 실측으로 바꾸는 것이지 새 지출이 아니다).
- `void` 정책으로 만료된 예약은 `void`다. 늦은 실제 정산은 `--force`가 필요하고 `BC-W031`을 낸다(지출 부활).

### 6.6 `settle`/`void` 엣지 표

| # | 상황 | 기대 |
|---|---|---|
| S1 | `settle --id X --in-tokens 2000 --out-tokens 500` (gpt-4o 스냅샷) | actual 10_000_000 nano, `$0.010000000` |
| S2 | 같은 `settle` 두 번 | 두 번째 `changed=false`, exit 0 |
| S3 | 두 번째에 `--actual 0.02` | `BC-R406`, exit 4 |
| S4 | `--force --actual 0.02` | `reconciled=1`, changed=true |
| S5 | `void` 후 `settle` | `BC-R405` |
| S6 | `void` 후 `settle --force` | 부활, `BC-W031` |
| S7 | `fail --id` | `void`, 스트릭 1, `closed_reason=failed` |
| S8 | `fail --id` 두 번 | 두 번째 no-op, 스트릭 1 유지 |
| S9 | `settle` 성공 후 같은 job gate | 스트릭 0으로 리셋되어 있음 |
| S10 | `settle`에 토큰·actual 둘 다 | `BC-U004` |
| S11 | `settle`에 아무 값도 없음 | `BC-U003` |
| S12 | `cached > input` | `BC-U011` |
| S13 | 만료된 `reserved` 정산 | 성공 + `BC-W030` |
| S14 | `settle_est` 후 실제 정산 | `estimated=0`, `reconciled=1`, `BC-W030` |
| S15 | `actual=0` | `settled`, billed 0 (void 아님) |
| S16 | `actual` 음수 | `BC-E121` |

---

## 7. 창·시간 계산

### 7.1 종류와 경계 공식

`now`는 epoch 초, `tz`는 `ZoneInfo`(또는 고정 오프셋).

| kind | start | end | label |
|---|---|---|---|
| `day` | `datetime(y,m,d,0,0,tzinfo=tz).timestamp()` | **다음 날짜의** `datetime(ny,nm,nd,0,0,tzinfo=tz)` (달력 산술) | `2026-12-06 (Asia/Seoul)` |
| `month` | `datetime(y,m,1,0,0,tzinfo=tz)` | 다음 달 1일 00:00 (달력 산술 — 12→1월, S-03) | `2026-12 (Asia/Seoul)` |
| `rolling` | `now - window_sec` | `None` | `last 3600s` |
| `calls` | `now - window_sec` | `None` | `last 60s` |

**다음 날짜 계산은 반드시 달력 산술로** 한다(고정 86400초를 더하지 않는다):

```python
start_dt = datetime(local.year, local.month, local.day, tzinfo=tz)
next_day = start_dt.date() + timedelta(days=1)
end_dt = datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz)

# month: 12월 → 1월, 윤년 2월을 달력으로 넘긴다 (timedelta(days=31) 금지 — S-03)
if local.month == 12:
    ny, nm = local.year + 1, 1
else:
    ny, nm = local.year, local.month + 1
end_dt = datetime(ny, nm, 1, tzinfo=tz)
```

DST가 있는 시간대에서 `start_dt + timedelta(days=1)`은 23시간/25시간 뒤가 되어 자정이 아닐 수 있다. 위 방식은 벽시계 자정을 정확히 집는다.

### 7.2 시간대 해석 (`policy.tz_for`)

1. 설정 `timezone`이 있으면 `ZoneInfo(timezone)`. 성공하면 끝.
2. `ZoneInfoNotFoundError`(Windows에 tzdata 없음) → 설정 `utc_offset_minutes`가 **명시된 경우에만** `timezone(timedelta(minutes=offset))` + 경고 `BC-W010`. 기본 `null`을 540으로 채우지 않는다(S-02).
3. 그것도 없으면 `datetime.now().astimezone().tzinfo`(시스템 로컬 고정 오프셋) + 경고 `BC-W010`.

`utc_offset_minutes`가 `-840..840` 밖이면 `BC-E130`이다.

**주의**: 2·3은 DST를 따라가지 않는 고정 오프셋이다. `doctor`가 "tz database 없음 — 고정 오프셋 사용 중"을 WARN으로 표시한다.

### 7.3 경계 예 (KST, 2026-12-06 21:35:50, `now=1796560550`)

| 창 | start | end | 남은 초 |
|---|---:|---:|---:|
| day | 1_796_482_800 (12-06 00:00) | 1_796_569_200 (12-07 00:00) | 8_650 |
| month | 1_796_050_800 (12-01 00:00) | 1_798_729_200 (01-01 00:00) | 2_168_650 |
| rolling 3600 | 1_796_556_950 | null | — |

- 23:59:59에 들어간 예약은 그날 창에 속하고, 00:00:00에 들어간 예약은 다음 날 창에 속한다.
- 정산이 00:00:05에 일어나도 `started_at`이 전날이면 전날 창에 남는다.
- 월 경계도 같다. 12-31 23:59:59는 12월, 01-01 00:00:00은 1월.

### 7.4 `retry_after_sec` 계산

| 창 | 값 |
|---|---|
| `day` | `end - now` |
| `month` | `end - now` |
| `rolling` | `min(started_at) + window_sec - now` (`state<>'void'` **그리고 창 안**인 행 중). 행이 없으면 `null` |
| `calls` | `min(ts) + window_sec - now` (`decision='allow'` **그리고 창 안**인 행 중). 행이 없으면 `null` |

- `used == 0`이고 `est > limit`이면 **기다려도 안 된다** → `retry_after_sec=null`.
- 값이 0 이하이면 `null`. 최대 1년으로 clamp(설정 오류 방어).

### 7.5 `calls` 창

- 한도는 `limit_calls`(정수 ≥ 1). 금액 창과 동시에 쓸 수 있다.
- 세는 대상은 `attempts.decision='allow'`뿐이다. **거절은 세지 않는다**(거절 폭주가 창을 더 닫는 자기강화를 막는다).
- `void`된 예약도 "호출은 있었다"로 센다. 그래서 `fail` 반복이 호출 수 창을 소모한다 — 루프 방지에 맞는 방향이다.
- `check_only`는 세지 않는다.

### 7.6 시계·DST·스큐

- 모든 비교는 `clock.now()` 하나로 한다. 라이브러리에서 `time.time()` 직접 호출 금지.
- `started_at > now` 행(미래)은 합산에서 제외하고, 있으면 `BC-W040` 경고 + `doctor` WARN.
- `now`가 마지막 행보다 60초 이상 뒤로 가도 동작은 계속된다(창이 겹칠 수 있음). 경고만.
- DST: `day` 창은 23/25시간일 수 있다. README에 적는다.

---

## 8. 연속 실패·쿨다운 상세

### 8.1 키 정규화

| 설정 키 | guard_key | 조건 |
|---|---|---|
| `job` | `job\x1f{job}` | `--model` 없어도 됨 |
| `job:model` | `job:model\x1f{job}\x1f{model}` | `model` 필수. `fail`에 model이 없으면 이 키는 건너뛴다 |

`\x1f`(unit separator)는 이름 검증에서 금지하는 제어문자라 충돌이 없다.

### 8.2 스트릭과 쿨다운 수식

```
입력: now, 기존 행(있으면)

streak:
  행 없음                         → 1
  now - last_failure_at > reset   → 1        (기본 reset 3600초)
  그 외                            → streak + 1

cooldown:
  streak < threshold              → cooldown_until = 0 (변경 없음)
  streak >= threshold             →
      duration = min(cooldown_sec * multiplier ** cooldown_level, max_sec)
      cooldown_until = now + duration
      cooldown_level += 1

성공(settle/ok):
  streak=0, cooldown_until=0, cooldown_level=0
```

- 기본값: `threshold=3`, `cooldown_sec=300`, `multiplier=2`, `max_sec=3600`, `reset=3600`.
- 1번째 쿨다운 300초(level 0→1), 2번째 600초(1→2), 3번째 1200초, 4번째 2400초, 5번째 3600초(상한).
- 쿨다운 중에 또 실패하면 **연장**된다(위 수식이 level을 올린다).
- 성공 한 번이면 level이 0으로 돌아간다.
- `resume`(수동 해제)은 성공과 같은 리셋(`streak=0, cooldown_until=0, cooldown_level=0`)이다. `ok --job`은 그 job의 모든 `job:model` 키도 리셋한다(S-08).

### 8.3 gate 쪽 확인

```python
for key in configured_keys:
    row = COOLDOWN_SELECT(con, key)
    if row and row.cooldown_until > now:
        return block(reason="cooldown", scope_kind="job", scope_name=job,
                     retry_after_sec=row.cooldown_until - now)
```

- 여러 키가 동시에 쿨다운이면 **남은 시간이 가장 긴 것**을 사유로 보고한다.
- 쿨다운은 예산 합산 **전에** 본다(이유가 더 근본적이고, 쿼리도 싸다).

### 8.4 영속성·동시성

- 쿨다운은 `failures` 표에 있으므로 프로세스가 바뀌어도 유지된다.
- 갱신은 `BEGIN IMMEDIATE` 안에서 `SELECT` → 계산 → 있으면 `UPDATE`, 없으면 `INSERT`. 다중 프로세스 동시 실패에서도 스트릭이 유실되지 않는다(테스트 A8). UPSERT 문법은 쓰지 않는다(§12.1).

### 8.5 예

| 시각 | 사건 | streak | level | cooldown_until |
|---|---:|---:|---:|---:|
| 10:00:00 | fail | 1 | 0 | — |
| 10:00:05 | fail | 2 | 0 | — |
| 10:00:10 | fail | 3 | 1 | 10:05:10 (300s) |
| 10:02:00 | gate | — | — | 거절, 190초 남음 |
| 10:06:00 | fail | 4 | 2 | 10:16:00 (600s) |
| 10:20:00 | settle 성공 | 0 | 0 | — |
| 10:30:00 | fail | 1 | 0 | — |

---

## 9. 단가표·추정·드리프트

### 9.1 파일 형식과 해석 순서

내장 `budgetctl/pricing_default.json`:

```json
{
  "version": 1,
  "unit": "usd_per_million_tokens",
  "checked_at": "2026-12-06",
  "disclaimer": "시드 값이다. 실제 과금 전에 프로바이더 가격 페이지로 확인하고 pricing.json으로 덮어쓴다.",
  "models": {
    "gpt-4o":              {"in": "2.50", "out": "10.00", "cached_in": "1.25"},
    "gpt-4o-mini":         {"in": "0.15", "out": "0.60",  "cached_in": "0.075"},
    "claude-sonnet-4-5":   {"in": "3.00", "out": "15.00", "cached_in": null},
    "gemini-2.5-flash":    {"in": "0.30", "out": "2.50",  "cached_in": null},
    "text-embedding-small":{"in": "0.02", "out": "0",     "cached_in": null},
    "local-free-model":    {"in": "0",    "out": "0",     "cached_in": null}
  },
  "patterns": [
    {"pattern": "gpt-4o-mini*", "in": "0.15", "out": "0.60", "cached_in": "0.075"}
  ]
}
```

> **단가 숫자는 구조 검증용 시드다.** 이 계획서는 프로바이더 가격을 재확인하지 않았다. 실제로 예산을 걸기 전에 `budgetctl price set`으로 사용자 표를 만들고, `doctor`가 90일 넘은 `checked_at`을 WARN으로 알린다. 테스트는 `test-model-a` 같은 **가상 모델**만 쓴다.

사용자 표(`pricing.user_path`, 기본 `<설정 디렉터리>/pricing.json`)는 같은 형식이며 `models`/`patterns`를 **덮어쓰거나 추가**한다.

**해석 순서**

1. 사용자 `models` 정확 일치
2. 사용자 `patterns` 중 `fnmatch.fnmatchcase(model, pattern)` 참인 **가장 긴 패턴**
3. 내장 `models` 정확 일치
4. 내장 `patterns` 중 가장 긴 패턴
5. 없음 → `unknown_model` 정책

- 단가 문자열은 `price_per_million_to_nano`(USDr/1M × 1e9, 정수)로 바꾼다. 9자리 초과 소수는 `BC-E201`.
- `in`·`out`은 필수, `cached_in`은 선택(null 허용).
- 같은 파일 안의 중복 패턴은 `BC-E202`(조용한 우선순위를 만들지 않는다).

### 9.2 추정 계산

```python
def estimate(model, input_tokens, output_tokens, cached_input_tokens=0):
    price = resolve(model)
    if price is None: raise/deny per unknown_model
    uncached = input_tokens - cached_input_tokens
    nano = cost_from_tokens(uncached, price.in_nano_per_million)
    if cached_input_tokens:
        nano += cost_from_tokens(cached_input_tokens,
                                 price.cached_in_nano_per_million or price.in_nano_per_million)
    nano += cost_from_tokens(output_tokens, price.out_nano_per_million)
    padded = (Decimal(nano) * padding).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    nano = int(padded)                       # padding 기본 1
    return Estimate(nano=nano, rates=Rates(...), price_source=...)
```

- `padding`(설정 `pricing.padding`, 기본 `"1"`)은 드리프트가 과소 추정을 보일 때 올린다(예: 1.15). 곱셈도 정수로 끝낸다: `(nano * padding_milli + 500) // 1000` 대신 `Decimal` 곱 후 `quantize(1, ROUND_HALF_UP)` → `int`.
- 예: gpt-4o, in 2000, out 500 → `2000×2500 + 500×10000 = 10_000_000` nano = `$0.010000000`.

### 9.3 `unknown_model` 정책

| 값 | 동작 |
|---|---|
| `deny` (기본) | `GateDecision(allowed=False, reason="unknown_model")`, exit 3 |
| `fallback` | `fallback_est_nano`로 추정(설정 필수), 경고 `BC-W052`. `settle --actual`로 정산 |

`fallback`은 비상용이다. README에 "단가표를 채우는 것이 먼저"라고 적는다.

**명시 추정과 단가표**: `gate --est 0.05`(또는 `--est-nano 50000000`)처럼 추정액을 직접 주면 단가표에 없는 모델도 통과한다(추정 책임은 호출자). 이 경우 예약 `meta`에 `rates`가 없으므로 `settle`은 토큰 계산 대신 **`--actual`** 을 써야 한다(토큰을 주면 현재 단가표를 찾고, 없으면 `BC-E201`). 이 호출은 `attempts.est_source='explicit'`로 남고, `status`/`doctor`가 반복 시 `BC-W064`로 경고한다(M-10).

### 9.4 무료 모델과 `max_budget == 0`

- 단가 `in=0, out=0`인 모델은 `est=0`이 되어 한도 0에서도 통과한다(`0 + 0 <= 0`). 이는 LiteLLM의 `max_budget: 0`("무료 모델 외 전부 차단")과 같은 의미다.
- 단가가 0이 아닌 모델은 한도 0에서 `est>0` → 거절(`used=0`이면 `retry_after=null`).
- "무료 모델만 허용"을 명시하려면 job 설정에 `limit: "0"`을 두고 무료 모델만 쓰면 된다.
- 무료 모델 목록을 별도로 두지 않는다. **단가표가 유일한 진실**이다.

### 9.5 드리프트 계산

대상: `state='settled' AND estimated=0 AND settled_at >= since`인 행. (만료 추정 정산은 자기 자신을 비교하는 꼴이라 제외한다.)

```
행별 ratio = actual / est        (est > 0)
est = 0 & actual > 0  → unknown_est 카운트

집계(그룹별): n, sum_est, sum_actual,
             overall = sum_actual / sum_est,
             p50_ratio/p90_ratio = 행별 ratio의 nearest-rank (DriftRow 명시 필드, M-08)
             over = ratio > 1.05 개수, under = ratio < 0.95 개수
```

- `p50_ratio`·`p90_ratio`는 `DriftRow`와 drift JSON에 **명시 필드**다(§4.1·§10.4). 표본이 `min_n`보다 작아 그룹이 빠지면 키도 나오지 않는다.
- `expired_void_count`는 기간 내 `closed_reason='expired_void'` 건수, `expired_void_nano`는 그 예약들의 추정액 합이다 — 지출이 지워지고 있다는 신호(M-11).

- `n < min_n`(기본 5)인 그룹은 `rows`에서 빼고 경고 `BC-W053`.
- `overall > 1.2`면 `BC-W060`("추정이 20% 이상 과소 — padding을 올려라").
- 비율은 표시용 `float`(소수 4자리)다. 판정·저장에는 쓰지 않는다.

### 9.6 `budgetctl price set`

- `--model`, `--in`, `--out`, `--cached-in`(선택) → 사용자 `pricing.json`의 `models`에 upsert.
- 쓰기는 `tmp` + `os.replace`(Windows `PermissionError` 5회 재시도). 기존 파일이 깨졌으면 **덮어쓰지 않고** `BC-E201`.
- `price list`는 내장+사용자 병합 결과를 표로, `price resolve MODEL`은 선택된 항목과 출처를 보여준다.

---

## 10. CLI 상세

### 10.1 공통 규칙

| 항목 | 규칙 |
|---|---|
| 출력 | **stdout은 결과 하나**, 진단·경고는 stderr |
| `--json` | 정규 JSON 한 줄. 키는 §10.4 스키마 고정. 경고는 `warnings` 배열 + stderr |
| `--quiet` | 사람용 stderr 억제. 오류 메시지는 유지 |
| `--db` | DB 경로. 없으면 `BUDGETCTL_DB` → 설정 → `~/.budgetctl/budget.db`. **루트 파서와 서브파서 양쪽에 `_common(suppress=True)`로 등록**해 `--db X init`과 `init --db X`를 모두 받는다(S-07, `circuit-guard` 관례) |
| `--config` | 설정 경로. 없으면 `BUDGETCTL_CONFIG` → `./budgetctl.json` → `~/.budgetctl/config.json` |
| argparse 오류 | `exit 2`가 아니라 **`exit 1`**. `ArgumentParser.error`를 `UsageError`로 바꾼다 |
| `BrokenPipeError` | exit 0 (`\| head`에서 조용히 끝난다) |
| `KeyboardInterrupt` | exit 130. 진행 중 트랜잭션은 롤백 |
| 시간 | 사람용 표기는 설정 시간대 ISO, 기계용은 epoch 정수 |
| 기간 표기 | `30d`·`12h`·`90m`·`3600s`(음수·0 거부, `BC-U005`). `--until`은 epoch 또는 ISO8601 |
| 테스트 시계 | `BUDGETCTL_NOW`는 `BUDGETCTL_TESTING=1` **그리고** 그 DB의 `meta.testing_clock='manual'`(`init --testing-clock`)일 때만 `ManualClock`으로 쓴다. 아니면 무시하고 `BC-W066` 경고(M-07) |

`configure_stdio()`:

```python
def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError):
            pass
```

### 10.2 명령 표

| 명령 | 하는 일 | exit |
|---|---|---|
| `init` | DB 생성·스키마 적용. `--write-config`면 설정 파일도 | 0/1/5 |
| `gate` | 호출 전 판정·예약 | 0/1/3/4/5 |
| `settle` | 예약 정산 | 0/1/4/5 |
| `fail` | 예약 무효 + 실패 기록 | 0/1/4/5 |
| `void` | 예약 무효(실패 아님) | 0/1/4/5 |
| `ok` | 성공 기록(스트릭 리셋) | 0/1/5 |
| `status` | 현재 지출·열린 예약·쿨다운·킬 상태 | 0/1/5 |
| `drift` | 추정 vs 실측 | 0/1/5 |
| `cooldowns` | 활성 쿨다운 목록 | 0/1/5 |
| `resume` | 쿨다운 수동 해제 | 0/1/5 |
| `kill` / `unkill` | 킬 스위치 파일 생성/삭제 | 0/1/5 |
| `price` | `list` / `resolve` / `set` | 0/1/5 |
| `config` | `show` / `validate` | 0/1/5 |
| `prune` | 오래된 attempts·void 정리 | 0/1/5 |
| `export` | JSONL/CSV 내보내기 | 0/1/5 |
| `doctor` | 22개 검사 + `--fix` | 0/1/5/6 |
| `selftest` | 내장 30 시나리오 | 0/7 |
| `version` / `--version` | 버전 | 0 |

### 10.3 명령별 옵션

#### `init`

```
budgetctl init [--db PATH] [--write-config] [--force] [--testing-clock]
```

- DB가 없으면 디렉터리 생성, 스키마 적용, POSIX에서 `chmod 600`(best effort).
- 신원 판정은 §4.8 규칙 그대로: `uv==0` **그리고** 사용자 표 0개일 때만 스키마를 적용한다. `application_id=BUCT`이고 `user_version=1`이면 "already initialized" exit 0.
- `app_id=0`·`uv=1`(다른 도구의 DB)이면 `BC-S404` exit 5, 표를 만들지 않는다(M-04).
- `--force`는 **`uv==0` + 사용자 표 0개**인 파일에만 스키마를 다시 적용한다(데이터 삭제 없음). 표가 하나라도 있으면 `BC-S404`.
- `--testing-clock`은 `meta.testing_clock='manual'`을 쓴다 — 테스트 전용 DB 표시(M-07). 운영 DB에 쓰면 `doctor` D21이 FAIL.
- `--write-config`는 `./budgetctl.json`이 없을 때만 기본 설정을 쓴다.

#### `gate`

```
budgetctl gate --job J --model M [--session S]
               (--in-tokens N --out-tokens N [--cached-in-tokens N] | --est USD | --est-nano NANO)
               [--ttl SEC] [--key IDEM] [--check-only] [--fail-open] [--json] [--quiet]
```

- 성공: stdout에 **예약 id 한 줄**. 실패: stdout 비움, stderr에 `blocked: <reason> ...`, exit 3.
- `--json`이면 허용/거절 모두 JSON 한 줄.
- `--check-only`는 예약 id가 없으므로 `--json`과 함께 쓰는 것이 자연스럽다.
- `--est`는 **USD 문자열**, `--est-nano`는 **nano 정수**다. 토큰과 셋 중 하나만(`BC-U004`). 셸의 `--est 10`은 문자열 `"10"`이라 `$10`이다 — nano를 의도했다면 `--est-nano 10000000000`(C-01).

#### `settle` / `fail` / `void` / `ok`

```
budgetctl settle --id RID (--in-tokens N --out-tokens N [--cached-in-tokens N] | --actual USD) [--force] [--json]
budgetctl fail [--id RID] [--job J] [--model M] [--reason TEXT] [--no-count] [--json]
budgetctl void --id RID [--reason TEXT] [--json]
budgetctl ok --job J [--model M] [--json]
```

#### `status`

```
budgetctl status [--job J] [--model M] [--session S] [--all] [--json]
```

- 인자 없으면 `global` + 설정에 정의된 job/model 버킷 + **오늘 지출 상위 10개 job**을 보여준다.
- `--job`/`--model`/`--session`은 **표시할 버킷을 고르는 필터**다(전역은 항상 포함). 각 버킷의 한도는 그 버킷의 규칙에서 온다.
- `--all`은 오늘 등장한 모든 job/model.
- `status`는 **아무것도 쓰지 않는다**(reap 없음). 만료됐지만 안 정리된 예약은 `stale`로 표시만.
- `status`는 `attempts.est_source='explicit'`이 최근 연속 다수면 `BC-W064`를 `warnings`에 넣는다(M-10). `expired_void`는 오늘 day 창의 `closed_reason='expired_void'` 건수와 추정액 합이다(M-11).

#### `drift`

```
budgetctl drift [--since 30d] [--min-n 5] [--group model|job] [--json]
```

#### `kill` / `unkill` / `cooldowns` / `resume`

```
budgetctl kill [--reason TEXT] [--path PATH]
budgetctl unkill [--path PATH] [--json]
budgetctl cooldowns [--json]
budgetctl resume --job J [--model M] [--json]
```

- `kill`은 파일을 `tmp` + `os.replace`로 만든다. 내용은 `{"reason":..., "created_at":..., "pid":...}` JSON. `unkill`은 삭제(없으면 no-op exit 0).
- `BUDGETCTL_KILL`은 `1`/`true`/`yes`/`on`(대소문자 무시)이면 켜짐이다. `0`은 파일 스위치를 끄지 못한다. `unkill` 뒤에도 환경변수가 남아 있으면 게이트는 닫혀 있다 — stderr 경고 `BC-W065`.
- `resume`는 `streak=0, cooldown_until=0, cooldown_level=0`(성공과 동일). `ok --job`(모델 없음)은 그 job의 모든 `job:model` 키도 리셋한다(S-08).

#### `price` / `config` / `prune` / `export`

```
budgetctl price list [--json]
budgetctl price resolve MODEL [--json]
budgetctl price set MODEL --in USD --out USD [--cached-in USD] [--file PATH]
budgetctl config show [--json]
budgetctl config validate [--json]
budgetctl prune [--attempts-days 7] [--void-days 90] [--dry-run] [--force] [--json]
budgetctl export [--since 30d] [--until TIMESTAMP] [--format jsonl|csv] [--out PATH]
```

- `prune`의 attempts 하한은 `max(attempts_days, 최장 calls 창)`이다. 그보다 오래된 것만 지우고, `--force`만 하한을 넘긴다(S-10).
- `config validate`는 **모든** 문제를 모아 보고하고, 하나라도 있으면 exit 1.
- `export` 기본은 stdout, `--out`이면 파일에 UTF-8. CSV 헤더는 고정: `id,job,model,session,state,est_usd,actual_usd,billed_usd,started_at,settled_at,closed_reason`.

#### `doctor` / `selftest`

```
budgetctl doctor [--fix] [--strict] [--json]
budgetctl selftest [--verbose] [--json] [--inject-failure]
```

- `selftest --inject-failure`는 **숨김 옵션**이다. 첫 시나리오를 일부러 실패시켜 exit 7 경로를 시험한다(`BUDGETCTL_SELFTEST_FAIL=1`도 같다, S-16).

### 10.4 JSON 스키마 (키 고정)

**gate**

```json
{
  "allowed": true,
  "checks": [
    {"limit": {"nano": 10000000000, "usd": "10.000000000"},
     "limit_calls": null,
     "ok": true,
     "scope_kind": "global", "scope_name": "global",
     "start": 1796482800, "end": 1796569200,
     "used": {"nano": 1730000000, "usd": "1.730000000"},
     "used_calls": null,
     "window_kind": "day"}
  ],
  "clock": null,
  "est_source": "tokens",
  "estimate": {"nano": 10000000, "usd": "0.010000000"},
  "expires_at": 1796561450,
  "limit": null,
  "reason": "ok",
  "reservation_id": "9f1c...",
  "retry_after_sec": null,
  "reused": false,
  "scope": null,
  "used": null,
  "warnings": [],
  "window": null
}
```

거절이면 `allowed=false`, `scope={"kind":"job","name":"nightly"}`, `window={"kind":"day","start":...,"end":...}`, `used`/`limit`이 채워진다. 킬 스위치·단가 없음처럼 **추정 전에 끝난 거절**은 `estimate=null`이고 `est_source=null`이다. `clock`은 수동 시계(`meta.testing_clock='manual'` + `BUDGETCTL_NOW`)일 때 `{"source":"manual","now":...}`, 아니면 `null`이다.

**settle**

```json
{"actual": {"nano": 10000000, "usd": "0.010000000"},
 "billed": {"nano": 10000000, "usd": "0.010000000"},
 "changed": true, "closed_reason": "settled",
 "est": {"nano": 10000000, "usd": "0.010000000"},
 "estimated": false, "reconciled": false,
 "reservation_id": "9f1c...", "state": "settled", "warnings": []}
```

**status**

```json
{"allowed_today": 12, "at": 1796560550, "blocked_today": 3,
 "buckets": [{"open_count": 2, "open": {"nano": 20000000, "usd": "0.020000000"},
              "scope_kind": "global", "scope_name": "global", "stale_count": 0,
              "windows": [{"end": 1796569200, "limit": {"nano": 10000000000, "usd": "10.000000000"},
                           "limit_calls": null, "start": 1796482800,
                           "used": {"nano": 1730000000, "usd": "1.730000000"},
                           "used_calls": null, "window_kind": "day"}]}],
 "clock": null, "cooldowns": [], "db": "/home/me/.budgetctl/budget.db",
 "expired_void": {"count": 0, "est": {"nano": 0, "usd": "0.000000000"}},
 "kill": {"on": false, "path": "STOP", "reason": null, "source": null},
 "open_total": {"nano": 20000000, "usd": "0.020000000"},
 "schema_version": 1, "warnings": []}
```

**drift**

```json
{"n": 40, "overall_ratio": 1.0833,
 "expired_void": {"count": 0, "est": {"nano": 0, "usd": "0.000000000"}}, "rows": [
  {"group": "model", "key": "gpt-4o", "n": 20,
   "over": 12, "p50_ratio": 1.09, "p90_ratio": 1.21, "ratio": 1.12,
   "sum_actual": {"nano": 224000000, "usd": "0.224000000"},
   "sum_est": {"nano": 200000000, "usd": "0.200000000"},
   "under": 3}],
 "since": 1793968550, "warnings": []}
```

**doctor**

```json
{"failed": 0, "fixed": 0, "ok": true,
 "checks": [{"detail": "wal", "fixable": false, "id": "D03", "severity": "pass",
             "title": "journal_mode=WAL"}],
 "warnings": 1}
```

### 10.5 실제 출력 예

```text
$ budgetctl init
initialized /home/me/.budgetctl/budget.db (schema 1, wal)

$ budgetctl gate --job nightly --model gpt-4o --in-tokens 2000 --out-tokens 500
9f1c2ab34d5e6f708192a3b4c5d6e7f8

$ budgetctl status
budgetctl 0.1.0 — /home/me/.budgetctl/budget.db (schema 1, wal)
kill switch: off

SCOPE          WINDOW   USED       LIMIT      LEFT       OPEN
 global        day      $1.73      $10.00     $8.27      2 ($0.02)
 global        month    $12.40     $100.00    $87.60     2 ($0.02)
 job:nightly   day      $1.20      $3.00      $1.80      1 ($0.01)

blocked today: 3   allowed today: 12   stale reservations: 0

$ budgetctl gate --job nightly --model gpt-4o --in-tokens 2000 --out-tokens 500
blocked: day_limit job=nightly used=$2.99/$3.00 est=$0.01 retry_after=8650s
$ echo $?
3
```

### 10.6 종료 코드 계산 (정확한 규칙)

```python
def run(ns) -> int:
    if ns.cmd == "gate":
        d = ledger.gate(...)
        print_decision(d, json=ns.json, quiet=ns.quiet)
        return EXIT_OK if d.allowed else EXIT_DENIED      # fail-open store_unavailable도 allowed=True → 0
    ...
```

| 상황 | exit |
|---|---|
| 허용·정산·조회 성공 | 0 |
| 설정/인자/단가표 문제 | 1 |
| 내부 버그 | 2 |
| 예산·킬·쿨다운·단가 없음·단건 상한 거절 | 3 |
| 예약 없음/상태 충돌/멱등 불일치 | 4 |
| DB 없음/잠김/스키마 불일치/권한 | 5 |
| `doctor` FAIL, 불변식 위반 | 6 |
| `selftest` 실패 | 7 |
| Ctrl+C | 130 |

> **exit 5는 "판정 불가"다.** 호출자는 기본적으로 **호출하지 않는다**. `--fail-open`을 쓴 호출자만 진행한다. 이 구분이 `circuit-guard`의 exit 3(안 부름)·2(실패) 구분과 같은 철학이다.

---

## 11. `doctor`와 `selftest`

### 11.1 `doctor` 검사 22개

| ID | 검사 | 실패 시 | `--fix` |
|---|---|---|---|
| D01 | DB 파일 존재·열기 | FAIL `BC-S404` | 디렉터리만 생성(DB는 안 만든다) |
| D02 | `PRAGMA integrity_check` | FAIL `BC-I601` | 불가 |
| D03 | `journal_mode=wal` | WARN | `PRAGMA journal_mode=WAL` |
| D04 | `user_version=1` | FAIL `BC-S503` | 불가 |
| D05 | `application_id=BUCT` | FAIL `BC-S404` | 불가 |
| D06 | 필수 표 4개·뷰 2개 — `sqlite_master`에서 `name NOT LIKE 'sqlite_%'`로 세고 **필수 집합 ⊆ 실제**로 비교 | FAIL | 스키마 재적용(`uv==0` + 사용자 표 0개인 DB만) |
| D07 | 필수 인덱스 9개 — `pragma_index_list`에서 `name IN (...)`만 센다(`sqlite_autoindex_*` 제외) | WARN | `CREATE INDEX IF NOT EXISTS` |
| D08 | 금액 열 `typeof=integer`·비음수 | FAIL `BC-I601` | 불가 |
| D09 | `settled`의 actual·settled_at | FAIL | 불가 |
| D10 | `void`의 voided_at | FAIL | 불가 |
| D11 | `reserved`의 actual NULL | FAIL | 불가 |
| D12 | `PRAGMA foreign_key_check` | FAIL | attempts의 고아 ledger_id를 NULL로 |
| D13 | 만료 예약 수 | WARN | 정책대로 reap(전량, LIMIT 없이) |
| D14 | 미래 `started_at` 행 | WARN `BC-W040` | 불가 |
| D15 | 킬 스위치 상태·경로 | pass/info | 불가 |
| D16 | 단가표 로드·`checked_at` 90일 | WARN `BC-W080` | 불가 |
| D17 | 장부에만 있는 모델(단가 없음) | WARN | 불가 |
| D18 | attempts 행 수·WAL 크기 | WARN `BC-W090` | prune 제안 |
| D19 | 설정 검증 | FAIL `BC-E1xx` | 불가 |
| D20 | DB 파일 권한(POSIX 600) | WARN | `chmod 600` |
| D21 | 테스트 시계 — `meta.testing_clock='manual'`인데 경로가 정상(`~/.budgetctl/budget.db`) | FAIL | 불가 |
| D22 | `attempts.est_source='explicit'`이 최근 연속 다수(`max(50, threshold×2)`) | WARN `BC-W064` | 불가 |

**D06/D07 SQL (S-14, 프로브 B-1)** — `attempts`의 `AUTOINCREMENT`가 `sqlite_sequence`를 만들고 `sqlite_autoindex_*`가 `index_list`에 나온다. 등호로 세면 **새 DB에서 FAIL**한다.

```sql
SELECT COUNT(*) FROM sqlite_master
WHERE type='table' AND name NOT LIKE 'sqlite_%'
  AND name IN ('ledger','attempts','failures','meta');            -- = 4

SELECT COUNT(*) FROM pragma_index_list('ledger')
WHERE name IN ('idx_ledger_started','idx_ledger_job_time','idx_ledger_model_time',
               'idx_ledger_sess_time','idx_ledger_open','uq_ledger_idem');  -- = 6
```

`--fix`의 D06은 **빈 DB(`uv==0` and no user tables)** 조건을 통과한 경우에만 스키마를 적용한다(M-04). 신원 판정(§4.8)에서 `BC-S404`가 나면 **어떤 `--fix`도 실행하지 않는다** — 남의 DB에 표·인덱스를 심지 않는다.

- 출력: `PASS`/`WARN`/`FAIL`/`FIXED` + ID + 제목 + 상세.
- exit: FAIL 있으면 6, `--strict`면 WARN도 6, 그 외 0. 설정 오류는 1.
- `--json`은 §10.4 스키마.

### 11.2 `selftest` 30 시나리오

임시 디렉터리 + `ManualClock` + 가상 단가로 실행. 네트워크 없음. **목표 3초**(시간은 단언하지 않는다 — S-13).

| # | 시나리오 |
|---|---|
| 1 | `parse_usd` 왕복(0, 1nano, 0.1, 10.5) |
| 2 | float·int 거부(`BC-U007`/`BC-U008`) |
| 3 | 일 창 경계(23:59:59/00:00:00) |
| 4 | 월 창 경계 |
| 5 | 롤링 창 슬라이드 |
| 6 | 한도까지 허용, 다음 거절 |
| 7 | 등호 허용(9.95+0.05=10) |
| 8 | job 스코프 |
| 9 | model 스코프 |
| 10 | session 스코프 |
| 11 | 킬 스위치 파일 |
| 12 | 킬 스위치 env |
| 13 | unkill |
| 14 | 만료 `settle_est` |
| 15 | 만료 `void` |
| 16 | reap 횟수 |
| 17 | settle 토큰 계산 |
| 18 | settle 멱등(같은 값) |
| 19 | settle 충돌(다른 값) |
| 20 | void 멱등 |
| 21 | 만료 후 실제 정산 |
| 22 | 쿨다운 진입 |
| 23 | 성공 리셋 |
| 24 | 쿨다운 지수 증가 |
| 25 | 멱등 키 재사용 |
| 26 | 단가 없는 모델 거절 |
| 27 | 무료 모델 + 한도 0 |
| 28 | 드리프트 계산 |
| 29 | status 합계 |
| 30 | prune + export |

각 시나리오는 `assert` 대신 `if not cond: raise SelftestFailure(...)`를 쓴다. `--verbose`는 케이스별 PASS 줄, 기본은 `30/30` 한 줄.

---

## 12. Windows / Linux 호환성 설계

### 12.1 DB·경로

| 항목 | 규칙 |
|---|---|
| 경로 | `pathlib.Path(...).expanduser().resolve()`. `sqlite3.connect(os.fspath(path))` — URI를 쓰지 않는다 |
| 공백·한글 경로 | 그대로 동작해야 한다(테스트 P3·P4) |
| 긴 경로(>260자) | `\\?\` 확장은 지원하지 않는다. `BC-S502` + 짧은 경로 안내 |
| 디렉터리 생성 | `init`만. `gate`는 만들지 않는다(오타 경로가 새 예산을 만들면 안 된다) |
| 권한 | POSIX `chmod 600` best effort. Windows는 속성 변경 없음 |
| 네트워크 FS | WAL이 NFS/SMB에서 깨질 수 있다. `doctor` D01 상세에 경로가 `/mnt/`, `/Volumes/`, `\\`로 시작하면 WARN을 붙인다 |
| SQLite 최소 | 3.8(부분 인덱스). **UPSERT(`ON CONFLICT`)를 쓰지 않는다** — 3.24 미만 호환을 위해 `SELECT` → `UPDATE`/`INSERT`를 같은 트랜잭션에서 한다 |

### 12.2 잠금·재시도

| 상황 | Windows | Linux | 대응 |
|---|---|---|---|
| 동시 writer | `database is locked` | 같음 | `busy_timeout` → 백오프 재시도 → `BC-S501` exit 5 |
| 백신·파일 공유 | `PermissionError`(winerror 32) | 드묾 | 연결 실패면 3회 재시도 후 `BC-S502`. 파일 교체는 5회 |
| 외부 `BEGIN EXCLUSIVE` | 타임아웃 | 같음 | exit 5 (fail-closed) |
| 프로세스 사망 | WAL 복구가 자동 | 같음 | 다음 연결에서 복구. `-wal` 파일이 남아 있으면 WAL 모드 유지 |

재시도 간격: `min(base_ms * 2**attempt, max_ms)` + `random.Random(seed).uniform(0, base_ms)` 지터. 기본 `attempts=5`, `base_ms=40`, `max_ms=1000` → 총 대기 최대 약 3.1초.

### 12.3 UTF-8 출력

- `configure_stdio()`가 `stdout`/`stderr`를 `encoding="utf-8", errors="replace", newline="\n"`로 재설정한다.
- `PYTHONIOENCODING=cp949`인 환경에서도 한글 job 이름이 깨지지 않고, 파이프로 받은 바이트가 UTF-8로 디코드된다(테스트 P1).
- `jsonio.emit`은 `UnicodeEncodeError`가 나면 `errors="replace"`로 한 번 더 시도하고, 그래도 실패하면 `InternalError`.

### 12.4 줄바꿈

- 저장소 `.gitattributes`가 LF를 강제한다. 테스트 픽스처 JSON/CSV도 LF.
- `export --format csv`는 `lineterminator="\n"`을 명시한다(`csv` 모듈 기본은 `\r\n`이다).

### 12.5 시그널

- `SIGINT`: 모든 명령에서 130, 트랜잭션 롤백.
- `SIGTERM`: POSIX만 등록(Windows에서 `signal.signal(SIGTERM, ...)`은 제한적). `try/except (AttributeError, ValueError, OSError)`로 감싼다.
- 시그널 핸들러는 **플래그만** 세우고, 실제 종료는 명령 루프가 확인한다.

### 12.6 시간

- `zoneinfo` 우선. Windows tzdata 부재 → 고정 오프셋 + `BC-W010`.
- `datetime.timestamp()`는 aware datetime에만 쓴다(naive는 로컬 해석이 플랫폼마다 다르다).
- `time.time()`은 `clock.py`만.

### 12.7 파일 교체

`atomic_write(path, data)`:

```python
tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
with open(tmp, "w", encoding="utf-8", newline="\n") as f:
    f.write(data); f.flush(); os.fsync(f.fileno())
for attempt in range(5):
    try:
        os.replace(tmp, path); return
    except PermissionError:
        if attempt == 4: raise StoreError(..., code="BC-S502")
        time.sleep(0.05 * (attempt + 1))
```

- 임시 파일은 같은 디렉터리에 만든다(다른 볼륨이면 `os.replace`가 원자적이지 않다).
- 실패 시 임시 파일을 지우고 원본을 보존한다.

### 12.8 테스트의 플랫폼 중립

| 항목 | 규칙 |
|---|---|
| 멀티프로세스 | `multiprocessing.get_context("spawn")`. 워커는 `tests/support_workers.py`의 **모듈 최상위 함수** |
| 경로 | `TemporaryDirectory()`만. `/tmp` 하드코딩 금지 |
| 권한 테스트 | POSIX에서만 `skipUnless(os.name == "posix")` |
| 시그널 테스트 | POSIX에서만 |
| 시간 | 실시간 의존 최소. `ManualClock` 우선. 실시간 테스트는 상한을 10배 넉넉히 |
| 인코딩 | 파일은 전부 `encoding="utf-8"` 명시 |

---

## 13. 오류 코드 · 경고 카탈로그

### 13.1 오류 코드

| 코드 | 예외 | exit | 의미 | 발생 지점 |
|---|---|---:|---|---|
| `BC-U001` | UsageError | 1 | 잘못된 인자(argparse 포함) | `cli` |
| `BC-U003` | UsageError | 1 | 추정·정산 입력이 없음 | `gate`, `settle` |
| `BC-U004` | UsageError | 1 | 함께 쓸 수 없는 인자 | `gate`, `settle` |
| `BC-U005` | UsageError | 1 | TTL·기간 형식/범위 오류 | `cli`, `ledger` |
| `BC-U006` | UsageError | 1 | 예약 id 형식 오류(32자 hex) | `cli` |
| `BC-U007` | UsageError | 1 | 금액에 float 사용 | `money.parse_usd` |
| `BC-U008` | UsageError | 1 | 금액에 단위 없는 `int` 사용(USD는 문자열) | `money.parse_usd` |
| `BC-U010` | UsageError | 1 | 이름·멱등 키 문자 규칙 위반 | `cli`, `ledger` |
| `BC-U011` | UsageError | 1 | 토큰 수 오류(음수·과대·cached>input) | `ledger` |
| `BC-U012` | UsageError | 1 | `meta` 2KiB 초과 | `ledger` |
| `BC-U013` | UsageError | 1 | `--since` 범위 오류 | `cli` |
| `BC-U014` | UsageError | 1 | `require_token_estimate`인데 토큰 없이 `--est`/`--est-nano`만 옴 | `ledger.gate` |
| `BC-E101` | ConfigError | 1 | 모르는 설정 키 | `config` |
| `BC-E102` | ConfigError | 1 | 설정 값 타입 오류 | `config` |
| `BC-E103` | ConfigError | 1 | 설정 값 범위 오류 | `config` |
| `BC-E104` | ConfigError | 1 | 창 정의 오류(rolling에 window_sec 없음 등) | `config` |
| `BC-E105` | ConfigError | 1 | 같은 버킷에 같은 창 종류 중복 | `config` |
| `BC-E106` | ConfigError | 1 | 중복 규칙 키 | `config` |
| `BC-E110` | ConfigError | 1 | 설정 파일 없음/읽기 실패(`require=True`) | `config` |
| `BC-E111` | ConfigError | 1 | 설정 JSON 파싱 실패 | `config` |
| `BC-E120` | MoneyError | 1 | 금액 표기 오류(9자리 초과·비숫자) | `money.parse_usd` |
| `BC-E121` | MoneyError | 1 | 음수 금액 | `money` |
| `BC-E122` | MoneyError | 1 | NaN/Infinity | `money` |
| `BC-E123` | MoneyError | 1 | `MAX_AMOUNT_NANO` 초과 | `money` |
| `BC-E130` | ConfigError | 1 | `utc_offset_minutes` 범위 오류(-840..840) | `config` |
| `BC-E201` | PricingError | 1 | 단가 파일 형식 오류 | `pricing` |
| `BC-E202` | PricingError | 1 | 중복 패턴 | `pricing` |
| `BC-R404` | ReservationError | 4 | 예약 id 없음 | `ledger` |
| `BC-R405` | ReservationError | 4 | 상태 충돌(이미 닫힘) | `ledger` |
| `BC-R406` | ReservationError | 4 | 값/키 불일치(force 필요) | `ledger` |
| `BC-S404` | StoreUnavailable | 5 | DB 없음·미초기화·남의 DB | `store`, `ledger` |
| `BC-S500` | StoreError | 5 | SQLite 일반 오류 | `store` |
| `BC-S501` | StoreBusy | 5 | busy 재시도 소진 | `store` |
| `BC-S502` | StoreUnavailable | 5 | 권한·경로·파일 교체 실패 | `store`, `atomic_write` |
| `BC-S503` | SchemaMismatch | 5 | `user_version` 불일치 | `store` |
| `BC-S504` | StoreUnavailable | 5 | 파일이 SQLite DB가 아님/손상 | `store` |
| `BC-I601` | IntegrityFailure | 6 | 불변식·integrity_check 실패 | `doctor` |
| `BC-I603` | IntegrityFailure | 6 | 합계가 `MAX_TOTAL_NANO` 초과 | `ledger` |
| `BC-T701` | SelftestFailure | 7 | 내장 시나리오 실패 | `selftest` |
| `BC-X001` | InternalError | 2 | 예상 못 한 예외 | `cli` |
| `BC-X002` | InternalError | 2 | 트랜잭션 중첩 | `store` |

거절 사유(예외 아님, `GateDecision.reason`): `kill_switch`, `cooldown`, `unknown_model`, `per_call_cap`, `day_limit`, `month_limit`, `rolling_limit`, `calls_limit`. CLI는 이 사유를 stderr/JSON에 그대로 쓴다.

### 13.2 경고 (exit에 영향 없음, stderr + `warnings`)

| 코드 | 의미 |
|---|---|
| `BC-W010` | tz database 없음 → 고정 오프셋 사용 |
| `BC-W011` | 설정 파일 없음 → 내장 기본값 |
| `BC-W020` | `--fail-open`으로 저장소 불가를 통과 |
| `BC-W030` | 만료된 예약 정산 / 추정 정산을 실제값으로 교체 |
| `BC-W031` | `--force`로 void 예약 부활(지출 부활) |
| `BC-W040` | 시계 역행(미래 행 존재) |
| `BC-W050` | 단가 스냅샷 없이 토큰 정산 → 현재 단가 사용 |
| `BC-W051` | 실측이 추정의 3배 초과 |
| `BC-W052` | 단가 없는 모델을 fallback 추정으로 통과 |
| `BC-W053` | 드리프트 그룹 표본 부족 |
| `BC-W060` | 전체 드리프트 1.2 초과 → padding 상향 권고 |
| `BC-W062` | 킬 스위치 파일을 읽을 수 없음(존재 자체로 차단) |
| `BC-W063` | 거절 attempt 기록 실패(판정은 유지) |
| `BC-W064` | `est_source='explicit'` 연속 — 예약이 실제 상한이 아닐 수 있다(M-10) |
| `BC-W065` | `BUDGETCTL_KILL`이 남아 있음 |
| `BC-W066` | `BUDGETCTL_NOW`를 무시함 — 테스트 시계가 아닌 DB(M-07) |
| `BC-W080` | 내장 단가 시드가 90일 초과 |
| `BC-W090` | attempts 행 수가 임계 초과 → prune 권고 |

---

## 14. 테스트·검증 계획

### 14.1 실행 명령과 규칙

```bash
cd budgetctl
python -m unittest discover -s tests -t . -v     # 276 tests (목표 집계, 실측은 reports/self-check.md)
python -m budgetctl selftest --verbose            # 30/30
python -m budgetctl doctor                        # 0 FAIL
python -m compileall -q budgetctl tests
```

- 표준 라이브러리 `unittest`만. `pytest` 없음.
- 네트워크 0. 외부 DNS·인터넷을 쓰는 테스트 없음.
- 각 테스트는 자기 `TemporaryDirectory()`를 만들고 지운다.
- 목표 시간: Linux < 90초, Windows < 150초(멀티프로세스 테스트 포함). 프로세스 테스트는 8개 이하로 제한.
- **실패하는 테스트를 지우거나 skip해서 통과시키지 않는다.** OS가 표현할 수 없는 경우만 사유를 적고 skip.

### 14.2 테스트 파일별 목록 (총 276 — v1.1 추가 20)

> 수는 **목표 집계**다. 구현에서 실제 수가 다르면 `reports/self-check.md`에 실측을 적고 루트 README 표의 테스트 수도 실측으로 맞춘다.

#### `tests/test_static.py` (12)

| 테스트 | 확인 |
|---|---|
| `test_no_assert` | `budgetctl/**/*.py`에 `assert` 문 0 |
| `test_no_real_in_schema` | `store.SCHEMA_SQL`에 `REAL`·`FLOAT`·`NUMERIC` 토큰 0 |
| `test_no_float_bindings` | `ledger`·`store`·`money`·`policy` 소스에 `float(` 0, `isinstance(x, float)` 허용은 money 거부 경로만 |
| `test_stdlib_only` | import가 `sys.stdlib_module_names` + `budgetctl` 안에만 |
| `test_no_print_in_library` | `money/pricing/config/policy/store/ledger`에 `print(` 0 |
| `test_clock_single_source` | `time.time()` 호출은 `clock.py`만 |
| `test_future_annotations` | 모든 모듈 첫 줄에 `from __future__ import annotations` |
| `test_public_exports` | `budgetctl.__all__`의 이름이 실제로 import된다 |
| `test_pricing_seed_loads` | `pricing_default.json`이 스키마대로 로드된다 |
| `test_pyproject_metadata` | `requires-python >= 3.10`, `dependencies == []`, entry point 존재 |
| `test_launcher_bits` | `bin/budgetctl` 실행 비트(POSIX만 `skipUnless(os.name == "posix")` — S-18), `.cmd` CRLF(전 플랫폼) |
| `test_schema_checks_present` | `sqlite_master`에 CHECK·인덱스·뷰가 모두 있다 |

#### `tests/test_money.py` (33)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_parse_valid` | 10 | 문자열 `"0"`, `"0.000000001"`, `"0.1"`, `"10"`, `"10.50"`, `"+2"`, `" 3 "`, `"1e-3"`, `"1000000"`(= `MAX_AMOUNT_NANO` 경계), `"0.00000001"` — **전부 USD 문자열**(C-01) |
| `test_parse_invalid` | 12 | `""`, `nan`, `NaN`, `inf`, `-inf`, `-1`, `1e-10`, `0.0000000001`, `$3`, `1,000`, `10_000`, 아랍어 숫자 |
| `test_invalid_operation` | 1 | `"1e20"`, `".."`, `"+"` → `BC-E120`, 28자리 초과 → `BC-E123` (S-01) |
| `test_parse_usd_int_rejected` | 2 | `10`, `1000000`(int) → `BC-U008`; `"1000000"`(str)은 통과(C-01) |
| `test_float_rejected` | 3 | `0.1`, `1.0`, `float('nan')` → `BC-U007` |
| `test_format` | 5 | `0→"0.00"`, `1.5→"1.50"`, 9자리 정확 표기, 큰 값, `parse(format(x))==x` |

#### `tests/test_pricing.py` (20)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_exact` | 3 | 정확 이름 해석, 단가 환산(2.50 → 2_500_000_000/1M), 출처 표기 |
| `test_glob` | 3 | `gpt-4o-mini*`, 가장 긴 패턴 우선, 대소문자 구분 |
| `test_precedence` | 2 | 사용자 정확 > 사용자 패턴 > 내장 |
| `test_unknown` | 2 | `deny` 정책, `fallback` 정책 + `BC-W052` |
| `test_fallback` | 2 | fallback 추정액, fallback 없이 설정하면 `BC-E103` |
| `test_free` | 2 | 0/0 모델 `is_free`, 무료 모델 `est=0` |
| `test_estimate` | 4 | in만, in+out, cached 포함, cached 단가 null이면 in 단가 |
| `test_rounding` | 1 | 반토큰에서 half-up(0.5 nano → 1) |
| `test_snapshot` | 1 | `Rates.to_dict/from_dict` 왕복 |

#### `tests/test_config.py` (25)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_defaults` | 2 | 파일 없이 로드 + `BC-W011`, 기본 일/월 10/100 |
| `test_discovery` | 3 | 인자 > `BUDGETCTL_CONFIG` > `./budgetctl.json` |
| `test_unknown_key` | 2 | 최상위·중첩 모르는 키 → `BC-E101` |
| `test_type_errors` | 4 | 문자열 자리에 숫자, 리스트 자리에 dict, null 필수, 불리언 오타 |
| `test_window_validation` | 5 | 음수 limit, NaN, rolling에 window_sec 없음, calls에 limit_calls 없음, day에 window_sec 지정 |
| `test_resolution` | 3 | 정확 > glob > `*` |
| `test_star_rule` | 2 | `*` 규칙이 모든 이름에 적용, 정확 규칙이 이김 |
| `test_tz_fallback` | 1 | 오프셋 설정 시 `BC-W010` + 경계 정확 |
| `test_key_table` | 1 | §4.6.1 표의 모든 키가 로드되고 표에 없는 키는 `BC-E101` (M-02) |
| `test_void_needs_calls` | 1 | `on_expire="void"` + `calls` 창 없음 → `BC-E104` (M-11) |
| `test_require_token_estimate` | 1 | true + `--est` → `BC-U014` (M-10) |

#### `tests/test_windows.py` (22)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_day` | 3 | 정오, 자정 직전, 자정 직후 start/end |
| `test_month` | 4 | 12-15, 12-01 00:00, 1-01 00:00, 2월(2028-02-29), 12→1월 달력 산술 (S-03) |
| `test_boundary_membership` | 3 | 23:59:59 귀속, 00:00:00 귀속, 월말/월초 |
| `test_rolling` | 3 | 슬라이드, 정확히 창 밖 1초, 빈 창 |
| `test_retry_after` | 5 | day, month, rolling(최소 started_at), 빈 창 null, **창 밖 과거 행 + 창 안 행**(M-09) |
| `test_tz` | 2 | KST, 고정 오프셋 +9 |
| `test_dst` | 1 | `America/New_York` 3월 전환일 day 창이 23시간 |
| `test_clock_skew` | 1 | 미래 행 제외 + `BC-W040` |

#### `tests/test_ledger_gate.py` (32)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_allow` | 2 | 행 1개 + attempt 1개, 필드 값 |
| `test_equality_allowed` | 1 | 9.95 + 0.05 = 10 통과 |
| `test_day_block` | 1 | 11번째 거절, used/limit 정확 |
| `test_month_block` | 1 | 월 창만 초과 |
| `test_rolling_block` | 1 | 1시간 창 |
| `test_calls_block` | 1 | 60초 30회 |
| `test_job_scope` | 1 | job 한도 |
| `test_model_scope` | 1 | model 한도 |
| `test_session_scope` | 1 | session 한도, 인자 없으면 건너뜀 |
| `test_order_first_fail` | 1 | global→job→model→session, 첫 실패 사유 |
| `test_unknown_model` | 1 | 거절 + attempts |
| `test_per_call_cap` | 1 | $6 vs $5 |
| `test_limit_below_estimate` | 1 | used=0, est>limit → retry null |
| `test_kill_file` | 2 | 거절 + 파일 사유 기록, DB 없어도 거절 |
| `test_kill_env` | 1 | `BUDGETCTL_KILL=1` |
| `test_check_only` | 2 | 쓰기 0(행·attempts), 거절 exit 3 |
| `test_idem_reuse` | 3 | 같은 key 재사용(rid 동일·`reused=True`), est 불일치 `BC-R406`, `settled`는 같은 값 no-op·다른 값 충돌, `void` 뒤에는 새 예약 (S-09) |
| `test_estimate_tokens` | 2 | gpt-4o 2000/500 = 10_000_000, cached 포함 |
| `test_zero_budget_free` | 1 | 한도 0 + 무료 모델 통과 |
| `test_float_est` | 1 | `BC-U007` |
| `test_negative_est` | 1 | `BC-E121` |
| `test_name_validation` | 1 | 129자·제어문자·선행 `-` 거부 |
| `test_check_only_kill` | 1 | STOP + `--check-only` → ledger/attempts 0행 (M-03) |
| `test_check_only_store` | 1 | 잠긴/손상 DB + `--check-only` → exit 5 (M-03) |
| `test_est_int_rejected` | 1 | `est=10`(int) → `BC-U008` (C-01) |
| `test_est_nano_param` | 1 | `est_nano=10_000_000` → `$0.01`, `est_source='explicit'` |

#### `tests/test_ledger_state.py` (21)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_settle_tokens` | 2 | 스냅샷 단가 사용, `actual_nano` 정확 |
| `test_settle_actual` | 1 | 직접 금액 |
| `test_settle_idempotent` | 1 | 같은 값 no-op |
| `test_settle_conflict` | 1 | 다른 값 `BC-R406` |
| `test_settle_force` | 1 | 교정 + `reconciled=1` |
| `test_void` | 2 | 정상 void, 지출 0 |
| `test_void_settled` | 1 | `BC-R405` |
| `test_void_idempotent` | 1 | 두 번째 no-op |
| `test_fail_void_counts` | 1 | void + streak 1 |
| `test_fail_count_only` | 1 | 원장 불변, streak +1 |
| `test_unknown_id` | 1 | `BC-R404` |
| `test_settle_expired` | 1 | 만료 예약 정산 + `BC-W030` |
| `test_reconcile_after_estimate` | 2 | `estimated=1→0`, `reconciled=1` |
| `test_estimated_flag` | 1 | 만료 정산 행 `estimated=1` |
| `test_snapshot_rates` | 2 | 예약 뒤 단가 변경이 정산에 영향 없음, 스냅샷 없으면 `BC-W050` |
| `test_rollback_on_error` | 1 | 트랜잭션 중 예외 → 행 없음 |
| `test_fail_merges_meta` | 1 | `fail` 후 `meta.rates` 스냅샷 유지 (S-15) |

#### `tests/test_expiry.py` (16)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_ttl_default` | 1 | 기본 900초 |
| `test_ttl_override` | 1 | `--ttl 60` |
| `test_settle_est_policy` | 2 | `settled`·`estimated=1`·합산 유지 |
| `test_void_policy` | 2 | `void`·합산 제외 |
| `test_gate_reaps` | 1 | gate가 만료분 정리 후 판정 |
| `test_status_does_not_write` | 1 | status 전후 행 상태 동일 |
| `test_doctor_fix_reaps` | 1 | `doctor --fix` |
| `test_double_reap` | 1 | 두 번째 0건 |
| `test_reap_idempotent` | 1 | 결과 동일 |
| `test_reap_concurrent` | 1 | 8스레드 정리 정확히 N건 |
| `test_ttl_bounds` | 2 | 0·86401 거부 |
| `test_expired_void_fail_streak` | 1 | `expired_void` + 늦은 `fail --id` → 스트릭 +1 (M-11) |
| `test_reap_batch_limit` | 1 | 600건 만료 → 한 번에 500건, 다음 호출이 나머지 (S-11) |

#### `tests/test_cooldown.py` (14)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_trigger` | 1 | 3회 → 쿨다운 300초 |
| `test_below_threshold` | 1 | 2회는 통과 |
| `test_job_key` | 1 | job 전체 차단 |
| `test_job_model_key` | 1 | 특정 모델만 차단 |
| `test_independence` | 1 | 다른 job은 통과 |
| `test_reset_on_settle` | 1 | 성공 정산 리셋 |
| `test_reset_on_ok` | 1 | `ok` 리셋 |
| `test_exponential` | 1 | 300→600→1200 |
| `test_max_cap` | 1 | 3600 상한 |
| `test_persistence` | 1 | 프로세스 재시작 후 유지 |
| `test_resume` | 1 | 수동 해제 |
| `test_cooldown_before_budget` | 1 | 쿨다운이 예산보다 먼저 |
| `test_fail_without_id` | 1 | 원장 없이 스트릭 |
| `test_reason_recorded` | 1 | meta에 사유 |

#### `tests/test_concurrency.py` (10)

| 테스트 | 확인 |
|---|---|
| `test_eight_processes_exact_limit` | 한도 $10·est $1·8프로세스×20회 → 허용 10, 거절 150 |
| `test_no_lost_updates` | 허용 10건의 est 합 = $10 |
| `test_threads` | 32스레드×5회, 한도 $20 → 허용 20 |
| `test_settle_gate_race` | 200회 반복, 어떤 순서에도 billed ≤ 2.00 |
| `test_kill_midflight` | 도중 STOP 생성 → 예외 0, 이후 전부 차단 |
| `test_reap_race` | 동시 정리 합계 = 예약 수 |
| `test_idem_race` | 같은 key 동시 8회 → 행 1개 |
| `test_unique_ids` | 1000건 id 충돌 0 |
| `test_integrity_after_chaos` | `integrity_check=ok` |
| `test_external_exclusive_lock` | exit 5, `--fail-open`이면 0 + `BC-W020` |

#### `tests/test_status_drift.py` (17)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_status_structure` | 2 | 필수 필드·정렬 |
| `test_used_math` | 2 | 예약+정산+void 혼합 합계 |
| `test_open_amounts` | 1 | open_count/open_nano |
| `test_stale_count` | 1 | 만료 예약 표시(쓰기 없음) |
| `test_blocked_today` | 1 | attempts block 수 |
| `test_kill_state` | 1 | file/env 반영 |
| `test_cooldown_list` | 1 | 남은 초 |
| `test_drift_basic` | 2 | 비율·합계 |
| `test_drift_groups` | 2 | model/job 그룹 |
| `test_drift_percentile` | 1 | `p50_ratio`/`p90_ratio` nearest-rank 필드 (M-08) |
| `test_drift_flags` | 1 | `BC-W060`, `n<min_n` 제외 |
| `test_export` | 1 | JSONL 행 수·필드 |
| `test_expired_void_reported` | 1 | status/drift에 `expired_void` 건수·추정액 (M-11) |

#### `tests/test_cli.py` (32)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_version` | 1 | `0.1.0` |
| `test_help` | 1 | 19개 명령 |
| `test_usage_errors` | 3 | 없는 명령, 필수 인자, 잘못된 조합 → exit 1 |
| `test_init` | 2 | 새 DB, 재실행 0 |
| `test_gate_allow` | 2 | stdout rid 한 줄, DB 행 |
| `test_gate_deny` | 2 | exit 3, stdout 비움, stderr 사유 |
| `test_settle` | 2 | 성공, 없는 id exit 4 |
| `test_fail_void` | 2 | fail, void |
| `test_status` | 2 | 텍스트 표, `--json` |
| `test_drift` | 1 | 표 |
| `test_kill_unkill` | 2 | 파일 생성/삭제 |
| `test_price` | 2 | `set` 후 `resolve` |
| `test_config` | 2 | `show`, `validate` 오류 |
| `test_prune` | 1 | dry-run 0건 |
| `test_export` | 1 | CSV 헤더 |
| `test_doctor` | 1 | exit 0 |
| `test_selftest` | 1 | exit 0 |
| `test_json_keys` | 2 | gate/status/drift 키 집합 고정 |
| `test_gate_est_nano` | 1 | `--est-nano` → est `$0.01` (C-01) |
| `test_json_clock` | 1 | 수동 시계면 `clock.source='manual'`, 아니면 `null` (M-07) |

#### `tests/test_doctor_selftest.py` (14)

| 묶음 | 수 | 확인 |
|---|---:|---|
| `test_doctor_pass` | 1 | 새 DB 0 FAIL |
| `test_doctor_corrupt` | 1 | 쓰레기 파일 → FAIL, exit 6 |
| `test_doctor_fix_index` | 1 | 인덱스 삭제 후 `--fix` |
| `test_doctor_fix_reap` | 1 | 만료 정리 |
| `test_doctor_strict` | 1 | WARN → exit 6 |
| `test_doctor_json` | 1 | 스키마 |
| `test_selftest_all` | 1 | 30/30 |
| `test_selftest_failure_injection` | 2 | 고의 실패 1건 → exit 7, 메시지 |
| `test_selftest_json` | 1 | 결과 스키마 |
| `test_selftest_inject` | 1 | `--inject-failure` → exit 7, 메시지 (S-16) |
| `test_schema_consistency` | 1 | PLAN의 DDL과 `SCHEMA_SQL` 동일(문자열 비교) |
| `test_doctor_testing_clock` | 1 | D21 FAIL — 운영 경로의 `testing_clock='manual'` (M-07) |
| `test_doctor_app_id` | 1 | `app_id=0`·`uv=1` → FAIL/exit 6, 표 목록 불변 (M-04) |
| `test_testing_clock_env_ignored` | 1 | `BUDGETCTL_NOW` + 일반 DB → `BC-W066` (M-07) |

#### `tests/test_portability.py` (8)

| 테스트 | 확인 |
|---|---|
| `test_utf8_cp949_env` | `PYTHONIOENCODING=cp949`에서 한글 job 출력이 UTF-8 |
| `test_crlf_config` | CRLF 설정 파일 파싱 |
| `test_unicode_path` | 한글 디렉터리의 DB |
| `test_space_path` | 공백 포함 경로 |
| `test_long_path` | 생성 가능한 길이까지는 성공, `len(tempdir)+name > 250`이면 `BC-S502` (S-12) |
| `test_atomic_replace_retry` | `PermissionError` 2회 후 성공 |
| `test_sigint` | POSIX: SIGINT → 130 |
| `test_spawn_worker` | spawn 컨텍스트에서 워커 import |

### 14.3 적대적 테스트 13개 (반드시 통과)

| # | 절차 | 통과 조건 |
|---|---|---|
| A1 | 한도 `$10`/일, est `$1`, 8프로세스×20회 `gate` | `decision='allow'` 정확히 10, block 150, 예약 est 합 `10_000_000_000`, integrity ok |
| A2 | 32스레드×5회, 한도 `$20`, est `$1` | allow 정확히 20 |
| A3 | 한도 `$2`, rid1 예약($1) → 동시에 settle($0.10)과 gate($1.90) 200회 | 어떤 인터리빙에서도 최종 billed ≤ `2_000_000_000`; 허용됐다면 정확히 2.00 |
| A4 | 한도 `$1.00`, `$0.1` 게이트 10회 → 11회째. `parse_usd("0.1") + parse_usd("0.2") == 300_000_000` | 10회 전부 허용, 11회째 거절. 별도 DB: 한도 `$0.3`, 3회 허용·4회 거절. 0.3이 정확(부동소수점이면 0.30000000000000004) |
| A5 | `nan`, `inf`, `-1`, `0.1`(float), `1e-10` | API는 예외, CLI는 exit 1, `ledger` 행 0 |
| A6 | 20스레드가 gate 중 50ms 뒤 `STOP` 생성 | 예외 0, STOP 이후 시작한 gate 전부 차단 |
| A7 | ttl 1초 예약 50건 → 시계 +2초 → 8스레드 동시 gate | 정리 정확히 50건(합계), 합산 일관 |
| A8 | 프로세스 5개가 동시에 같은 job 실패 1회씩 | streak 5(유실 0), 다음 gate는 쿨다운 |
| A9 | 외부 연결이 `BEGIN EXCLUSIVE` 유지(테스트는 `busy_timeout=200ms`, 재시도 1회) | gate exit 5; `--fail-open`은 exit 0 + `BC-W020`; 해제 후 정상 |
| A10 | job `x'); DROP TABLE ledger;--`, 10KB 이름, 개행 포함 이름, 한글 이름 | 인젝션 무효(표 존재), 10KB·개행은 `BC-U010`, 한글은 허용 |
| A11 | DB 파일을 임의 바이트로 덮기 | gate exit 5(`BC-S504`), `doctor` exit 6 |
| A12 | 자식 프로세스가 gate 직후 `os._exit(137)` → 시계 +TTL → 다음 gate | 예약이 남아 있고, `settle_est`면 est가 합산에 남고 `void`면 빠진다 |
| A13 | 다른 도구 형식의 DB(`application_id=0`, `user_version=1`, `ledger` 없는 표)를 `--db`로 지정해 `gate`/`init`/`doctor --fix` | 셋 다 `BC-S404`(exit 5/5/6), 표 목록·`user_version` 불변 (M-04) |

### 14.4 픽스처

```python
# tests/helpers.py
def make_ledger(tmpdir, *, day="10", month="100", jobs=None, models=None, ttl=900,
                now=1796560550, on_expire="settle_est") -> tuple[BudgetLedger, ManualClock]: ...

def gate_ok(ledger, job="job-a", model="test-model-a", tokens=(100, 50)) -> GateDecision: ...
```

- 가상 단가: `test-model-a` in `"1.00"`/1M, out `"2.00"`/1M → 100/50 토큰 = `100×1000 + 50×2000 = 200_000` nano = `$0.0002`.
- 모든 테스트는 `test-model-a`/`test-model-b`만 쓴다(실제 단가와 무관).
- `ManualClock` 시작값 `1_796_560_550`(2026-12-06 21:35:50 KST).
- `on_expire="void"`로 만드는 fixture는 `defaults`에 `calls` 창을 넣어야 한다(없으면 `BC-E104`, M-11). `make_ledger`가 `on_expire`를 보고 기본 `calls 3600s/120회`를 붙인다.

### 14.5 성능 예산 (참고, 테스트는 넉넉한 상한만)

| 동작 | 목표 | 테스트 상한 |
|---|---|---|
| gate (행 5만, 창 6개) | p95 < 15ms | 100회 < 5초 |
| status (행 10만) | < 300ms | < 5초 |
| 160 프로세스 게이트 | < 25초 | < 60초 |
| selftest | < 3초 | 단언하지 않음(`reports/self-check.md` 실측) |

> 타이밍 단언은 CI 변동으로 깨지기 쉽다. **기능 단언만 게이트**하고, 시간은 `reports/self-check.md`에 실측으로 남긴다. `test_selftest_runtime` 같은 시간 단언은 두지 않는다(S-13).

### 14.6 수동 검증 (구현 후 사람이 한 번)

1. `init` → `gate` → `status`에서 `$0.0002` 사용 확인.
2. `gate`를 다시 불러 한도 `$0.001`로 낮춘 job에서 거절 문구 확인.
3. `kill` → `gate` exit 3 → `unkill` → 통과.
4. `echo '{"reason":"점검"}' > STOP` → `status`의 kill 상태 확인.
5. `python -m budgetctl export --format csv | head -3`로 UTF-8·헤더 확인.

---

## 15. 구현 순서 (P1~P8)

각 단계는 **커밋 1개**다. 앞 단계 테스트가 모두 통과해야 다음으로 간다. Sonnet은 단계를 건너뛰지 않는다.

| 단계 | v1.1에서 함께 닫는 항목 |
|---|---|
| P1 | C-01(D2·`__init__`), M-01(errors 계층), S-06(import), S-18(실행 비트 skip) |
| P2 | C-01(`parse_usd`·`test_int_rejected`), S-01(InvalidOperation) |
| P3 | M-02(§4.6.1 키 표), S-02(tz 기본값), S-03(month), S-04(창 순서) |
| P4 | M-03(check_only), M-04(app_id), M-06(StoreError 매핑), S-17(init 원자성) |
| P5 | M-09(retry_after), M-11(fail/void), S-08(resume/ok), S-15(meta 병합) |
| P6 | S-05(to_dict 키), S-07(`--db` 위치), M-08(drift p50/p90) |
| P7 | S-09(idem), S-10(prune 하한), S-11(reap 배치), M-10(est_source) |
| P8 | M-05(루트 ci.yml·README), M-07(테스트 시계·D21), S-12, S-13, S-14, S-16 |

### P1 — 골격 (~400줄)

- `pyproject.toml`, `.gitignore`, `.gitattributes`, `bin/*`
- `__init__.py`, `__main__.py`, `models.py`, `errors.py`, `clock.py`, `jsonio.py`
- `cli.py` argparse 골격(19개 서브파서 등록, 실제 구현은 `init`/`version`/`--version`/`--help`만)
- `tests/__init__.py`, `helpers.py`, `test_static.py`

완료:
```bash
python -m budgetctl --version          # budgetctl 0.1.0
python -m budgetctl --help             # 19개 명령
python -m unittest tests.test_static -v
```

### P2 — 금액·단가 (~500줄)

- `money.py`, `pricing.py`, `pricing_default.json`
- `tests/test_money.py`, `tests/test_pricing.py`

완료: `$0.1` 정확성, float·int 거부(C-01), 단가 해석·추정 통과.

### P3 — 설정·정책 (~550줄)

- `config.py`, `policy.py`
- `tests/test_config.py`, `tests/test_windows.py`

완료: 경계 23:59:59/00:00:00, 월 경계, `retry_after`, tz 폴백.

### P4 — 저장소·게이트 (~700줄)

- `store.py`(DDL·트랜잭션·재시도), `ledger.py`의 `gate`
- `tests/test_ledger_gate.py`, `tests/helpers.py` 확장

완료: 단일 프로세스 게이트 32케이스, 킬 스위치, 멱등 키.

### P5 — 상태 전이·만료·쿨다운 (~500줄)

- `ledger.settle/fail/void/ok/reap`
- `tests/test_ledger_state.py`, `test_expiry.py`, `test_cooldown.py`

완료: 전이표·멱등성 표 전부, 늦은 정산.

### P6 — CLI 완성 (~650줄)

- `cli.py` 19개 명령, JSON 스키마, 종료 코드
- `tests/test_cli.py`

완료: §10.6 표 전부, UTF-8 파이프, `--check-only`/`--fail-open`.

### P7 — 동시성·조회·운영 (~600줄)

- `ledger.status/drift/export/prune`, `store.read_snapshot`
- `tests/test_concurrency.py`, `test_status_drift.py`

완료: A1~A13, 8프로세스 정확히 한도.

### P8 — doctor/selftest/문서 (~450줄)

- `doctor.py`(22검사), `selftest.py`(30), `README.md`, `docs/*`, `reports/self-check.md`
- `tests/test_doctor_selftest.py`, `test_portability.py`

완료:
```bash
python -m budgetctl selftest        # 30/30, exit 0
python -m budgetctl doctor          # 0 failed, exit 0
python -m unittest discover -s tests -t .   # 276 (목표)
python -m compileall -q budgetctl tests
```

루트 `.github/workflows/ci.yml` 패치와 루트 `README.md` 한 줄은 **사용자가 직접 커밋**한다(GitHub App에 workflows 권한 없음 — 부록 C).

### 15.1 단계별 금지

- P4 전에 `ledger.py`를 만들지 않는다(저장소 없이 판정부터 만들면 TOCTOU를 테스트로 못 잡는다).
- P6 전에 README를 쓰지 않는다(구현과 어긋난 문서가 먼저 생긴다).
- 어떤 단계에서도 실패 테스트를 지우거나 skip하지 않는다.
- 단계마다 `python -m compileall -q budgetctl tests`를 돌린다.

---

## 16. 완료 정의 (DoD)

### 16.1 기능 체크리스트

- [ ] `gate`가 한도·쿨다운·킬 스위치·단가 없음·단건 상한에서 exit 3, 허용에서 rid를 낸다.
- [ ] 공개 API의 금액 `int`는 `BC-U008`, `float`은 `BC-U007`로 거부되고 nano는 `*_nano`·`--est-nano`로만 들어간다(C-01).
- [ ] `check_only`가 어떤 거절 경로(킬 스위치·단가 없음·저장소 불가)에서도 한 행도 쓰지 않는다(M-03).
- [ ] 손상 파일이 `BC-S504` exit 5, 다른 도구 DB(`app_id=0`·`uv=1`)가 `BC-S404`다(M-04·M-06).
- [ ] 정수 나노달러만 저장된다(`typeof` 검사).
- [ ] `0.1`×10 = 정확히 `1.00`, 11번째 거절.
- [ ] 8프로세스×20회에서 정확히 10건만 허용.
- [ ] 일·월·롤링·호출 수 창과 4개 스코프가 동시에 동작.
- [ ] 만료 정책 2종(`settle_est`/`void`)이 동작하고 기본은 `settle_est`.
- [ ] `settle`/`void`/`fail`/`ok`가 §6 표대로 동작하고 멱등이다.
- [ ] 쿨다운이 영속·지수·성공 리셋된다.
- [ ] 킬 스위치 파일·env가 DB 없이도 차단한다.
- [ ] `drift`가 그룹별 비율·over/under를 낸다.
- [ ] `status`가 쓰기 없이 일관된 합계를 낸다.
- [ ] `doctor` 22검사, `selftest` 30/30.
- [ ] 종료 코드 0/1/2/3/4/5/6/7/130이 §13과 일치.
- [ ] Windows/Linux에서 276 테스트 통과(플랫폼 skip은 사유 기록).
- [ ] 루트 CI(`TOOLS`+단위 테스트 분기+selftest/doctor 분기)에 `budgetctl`이 들어가 새 러너에서 `init → selftest → doctor`가 통과한다(M-05).

### 16.2 정적 체크

```bash
# 외부 패키지 import 없음
python - <<'PY'
import ast, pathlib, sys
allowed = set(sys.stdlib_module_names) | {"budgetctl"}
bad = []
for p in pathlib.Path("budgetctl").rglob("*.py"):
    for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in allowed: bad.append((p, a.name))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] not in allowed: bad.append((p, node.module))
if bad: raise SystemExit(bad)
PY

# assert 없음
grep -rn "^[[:space:]]*assert " budgetctl/ && exit 1 || true

# 금액 경로에 float 없음
grep -rn "float(" budgetctl/money.py budgetctl/pricing.py budgetctl/config.py \
                 budgetctl/policy.py budgetctl/store.py budgetctl/ledger.py && exit 1 || true

# time.time()은 clock.py만
grep -rn "time\.time(" budgetctl/ | grep -v "clock.py" && exit 1 || true

# 스키마에 부동소수 타입 없음
python - <<'PY'
from budgetctl.store import SCHEMA_SQL
up = SCHEMA_SQL.upper()
for bad in ("REAL", "FLOAT", "DOUBLE", "NUMERIC"):
    if bad in up:
        raise SystemExit(f"schema contains {bad}")
PY
```

### 16.3 문서 체크

- README: ① 한 줄 정의 ② 30초 시작(init/gate/settle) ③ 종료 코드 표 ④ 설정 예 ⑤ 통합 3패턴(shell/Python/cron) ⑥ **한계**(§17.1) ⑦ 드리프트 보정 절차 ⑧ 비밀 미저장.
- `docs/RUNBOOK.md`: "한도에 자꾸 막힌다", "과금이 예상보다 크다", "죽은 예약이 남았다", "쿨다운을 풀고 싶다", "DB를 백업/이동한다" 5절차.
- `docs/ARCHITECTURE.md`: 모듈 의존 방향, SQL 지도, 불변식 I1~I15.
- `docs/PLAN.md` == `downloads/plan_budgetctl.md`(복사본).
- 루트 `README.md`: 표에 `budgetctl/` 행(테스트 수는 실측)과 "8개 도구" → "9개" 문구, 그리고 **"budgetctl만 `pyproject.toml`로 설치 가능"** 한 줄(M-05).
- `budgetctl/docs/PLAN.md`의 DDL 사본은 **같은 커밋**에서 `SCHEMA_SQL`과 맞춘다(`test_schema_consistency`).

### 16.4 커밋 메시지 규칙

```
feat(budgetctl): P<n> — <한 줄>

- 이 단계에서 추가한 계약/테이블/명령
- 통과한 테스트 수
- 남은 위험(있으면)
```

---

## 17. 위험·한계·후속

### 17.1 알려진 한계 (README에 그대로 적는다)

| 한계 | 영향 | 완화 |
|---|---|---|
| **응답 후에만 토큰을 안다** | 한 호출이 한도를 넘을 수 있다 | `max_per_call`, 짧은 프롬프트, 스트리밍 중단, 다음 gate에서 차단 |
| **명시 추정(`--est`)은 호출자 값** | 낮게 주면 예약이 실제 상한이 아니다 | `require_token_estimate`, 기본 `calls` 창(60m/120회), `est_source` 관측·`BC-W064` (M-10) |
| **테스트 시계는 DB에 묶인다** | 그 DB 밖에서는 `BUDGETCTL_NOW`가 무시된다 | `init --testing-clock`으로 만든 DB만 `BC-W066` 없이 동작 (D19) |
| **단가표가 틀리면 장부도 틀린다** | 과소/과대 추정 | `drift`, `padding`, `price set`, 시드 `checked_at` 경고 |
| **프로바이더 청구와 무관** | 실제 청구서와 차이 | 이 도구는 "폭주 차단기"다. 월말 청구서와 대조 |
| **협조적(cooperative)** | gate를 안 부르는 코드는 못 막는다 | 래퍼·cron에 강제, `cron-guard`의 실행 원장과 함께 |
| **단일 호스트** | 여러 호스트가 같은 예산을 공유 못 함 | 로컬 디스크만. v2에서 Postgres |
| **네트워크 FS** | WAL 잠금 깨짐 | `doctor` 경고, 로컬만 |
| **시계 변경** | 창이 겹칠 수 있음 | `started_at <= now` 필터, `BC-W040` |
| **fail-closed** | DB 장애가 자동화를 멈춘다 | 운영자가 `--fail-open`을 **명시**해야 통과 |
| **만료 추정 정산** | 실제보다 적거나 많게 남을 수 있음 | `drift`에서 제외, 늦은 정산으로 교체 |
| **거절 로그 증가** | 폭주 루프에서 attempts가 빨리 큼 | `prune`, `audit.max_attempts_rows` 경고 |

### 17.2 구현 위험 Top 5

| # | 위험 | 신호 | 대응 |
|---|---|---|---|
| 1 | 트랜잭션 밖에서 합산·삽입 | A1이 10건 초과 | 코드 리뷰에서 `transaction(` 밖 `INSERT` 금지 |
| 2 | 어딘가에서 float 유입 | A4·A5 실패 | API 경계 `float` 거부 + 정적 grep |
| 3 | 만료 정책이 지출을 지움 | A12에서 합산 0 | 기본 `settle_est`, 테스트 명시 |
| 4 | Windows 잠금으로 자동화 정지 | A9 | 재시도 + `doctor` + `--fail-open` 문서화 |
| 5 | 과잉 차단(추정 과대) | drift `under`/`over` | `padding` 조정, `per_call_cap` 완화 |

### 17.3 설계 자체 점검 (적대적 질문 12개)

| 질문 | 답 |
|---|---|
| "예약이 만료되면 지출이 사라져 루프가 무한정 쓰지 않나?" | 기본 `settle_est`라 추정액이 청구로 남는다. `void`는 명시 선택이고, 그때도 ① `calls` 창이 **필수**(없으면 설정 검증 `BC-E104`) ② 늦은 `fail`이 `expired_void` 행에 스트릭을 기록 ③ `status`/`drift`가 `expired_void`를 별도 표시한다(M-11) |
| "자정을 넘긴 정산이 다음 날 예산을 먹나?" | 아니다. `started_at` 귀속이라 전날 창에 남는다 |
| "정산이 추정보다 크면 이미 한도를 넘은 것 아닌가?" | 그렇다. 사후 초과는 허용하고(이미 쓴 돈), 다음 gate부터 차단한다. `drift`·`per_call_cap`이 완화 |
| "STATUS가 만료 예약을 정리하지 않으면 숫자가 틀리지 않나?" | `stale`로 표시하고 합산에는 포함한다(아직 청구 가능). 정리는 gate/doctor만 |
| "시계를 뒤로 돌리면 한도가 리셋되나?" | 아니다. `started_at` 기준이라 과거 행은 그대로 센다. 미래 행만 제외. 테스트 시계는 그 DB에서만 유효하다(D19) |
| "모르는 모델을 0원으로 보면 편하지 않나?" | 그러면 예산 가드가 조용히 뚫린다. 기본 `deny` |
| "여러 프로세스가 동시에 실패하면 쿨다운이 유실되나?" | `BEGIN IMMEDIATE` + read-modify-write로 직렬화. A8이 확인 |
| "멱등 키가 없으면 재시도가 이중 예약하지 않나?" | 맞다. `--key`를 쓰면 unique index로 막는다. 안 쓰면 TTL까지만 중복 |
| "prune이 한도를 되돌려 주나?" | settled는 기본 보존. void만 지우고, void는 원래 0이다 |
| "킬 스위치가 있는데 프로세스가 gate를 안 부르면?" | 못 막는다(협조적). 문서화하고 래퍼에 강제 |
| "DB가 잠겨 gate가 실패하면 파이프라인이 멈추나?" | 기본은 멈춘다(fail-closed). `--fail-open`은 명시 |
| "단가표 시드가 틀리면?" | `drift`가 잡고, `doctor`가 90일 경고, README가 "시드일 뿐"이라 적는다 |

### 17.4 후속 (이번 범위 아님)

- Postgres/Redis 백엔드(다중 호스트).
- 프로바이더 청구 API 대조(`/key/info` 같은 권위 값).
- 예산 "감속(throttle)"·모델 폴백.
- 주간·분기 창, 영업일 달력.
- 웹 대시보드.
- `budgetctl run -- <cmd>`처럼 프로세스를 감싸는 래퍼(현재는 호출자가 두 줄).

---

## 부록 A. 설정 예 (이 사용자의 도구들)

`~/budgetctl.json`:

```json
{
  "version": 1,
  "storage": {"path": "data/budget.db", "busy_timeout_ms": 5000},
  "timezone": "Asia/Seoul",
  "kill_switch": {"path": "STOP", "env": "BUDGETCTL_KILL"},
  "reservation": {"ttl_sec": 900, "on_expire": "settle_est", "max_per_call": "5.00",
                  "require_token_estimate": false},
  "failure_guard": {"keys": ["job", "job:model"], "threshold": 3,
                     "cooldown_sec": 300, "multiplier": 2, "max_sec": 3600},
  "pricing": {"user_path": "pricing.json", "unknown_model": "deny"},
  "defaults": {"windows": [{"kind": "day", "limit": "3.00"},
                             {"kind": "month", "limit": "30.00"},
                             {"kind": "calls", "window_sec": 3600, "limit_calls": 120}]},
  "jobs": {
    "morning-radar": {"windows": [{"kind": "day", "limit": "1.00"},
                                     {"kind": "calls", "window_sec": 3600, "limit_calls": 40}]},
    "nightly-agent": {"windows": [{"kind": "day", "limit": "2.00"},
                                     {"kind": "rolling", "limit": "0.50", "window_sec": 3600}]},
    "shorts-script": {"windows": [{"kind": "rolling", "limit": "0.30", "window_sec": 1800}]}
  },
  "models": {"gpt-4o": {"windows": [{"kind": "month", "limit": "5.00"}]}},
  "sessions": {"*": {"windows": [{"kind": "rolling", "limit": "0.20", "window_sec": 900}]}},
  "audit": {"attempts_keep_days": 7, "void_keep_days": 90}
}
```

> job 이름은 실제 스크립트 이름과 맞춘다. `control-room`의 야간 작업은 `nightly-agent`, `morning-radar`는 자기 이름, `shorts-pipeline`은 `shorts-script`로 부른다.

## 부록 B. 통합 패턴

### B.1 셸 (cron/스크립트)

```bash
#!/usr/bin/env bash
set -u

MODEL="gpt-4o"; IN=2000; OUT=500
rid=$(budgetctl gate --job morning-radar --model "$MODEL" \
        --in-tokens "$IN" --out-tokens "$OUT" --ttl 600 2>/tmp/bc.err)
rc=$?
case $rc in
  0) : ;;
  3) echo "budget blocked: $(cat /tmp/bc.err)" >&2; exit 0 ;;   # 예산 거절은 장애가 아니다
  5) echo "budget unknown: $(cat /tmp/bc.err)" >&2; exit 1 ;;  # fail-closed
  *) exit $rc ;;
esac

trap 'if [ -n "$rid" ]; then budgetctl fail --id "$rid" --reason interrupted >/dev/null 2>&1 || true; fi' EXIT
if [ -z "$rid" ]; then
  echo "budget allowed without reservation (fail-open) — settle 없이 진행" >&2
  response=$(call_llm "$MODEL" ...)
  exit $?
fi
response=$(call_llm "$MODEL" ...)     # 실패하면 set -e/ trap이 fail로 닫는다
budgetctl settle --id "$rid" --in-tokens "$IN" --out-tokens "$OUT"
trap - EXIT
```

**주의**: `set -e`와 `rid=$(...)`를 같이 쓰면 exit 3에서 스크립트가 죽는다. 위처럼 `rc=$?`로 받아 분기한다.

### B.2 Python

```python
from budgetctl import BudgetLedger, Config

# 최초 1회: python -m budgetctl --db data/budget.db init
cfg = Config.load("budgetctl.json")
with BudgetLedger.open(cfg.storage.path, config=cfg) as ledger:
    d = ledger.gate(job="nightly-agent", model="gpt-4o",
                    input_tokens=2000, output_tokens=500, ttl_sec=600)
    if not d.allowed:
        raise SystemExit(f"budget: {d.reason} ({d.used_nano}/{d.limit_nano} nano)")
    try:
        resp = call_llm(...)
    except Exception as exc:
        ledger.fail(d.reservation_id, reason=type(exc).__name__)
        raise
    ledger.settle(d.reservation_id,
                  input_tokens=resp.usage.input_tokens,
                  output_tokens=resp.usage.output_tokens)
```

> `BudgetLedger.open(create=False)`는 없는 DB를 만들지 않는다(`BC-S404`). 처음 한 번은 `budgetctl init`(또는 `open(create=True)`)이 필요하다.

### B.3 `circuit-guard`와 함께

```bash
rid=$(budgetctl gate --job nightly --model "$MODEL" --est 0.05) || exit $?
circuit-guard run --name llm_nightly --timeout 60 --max-elapsed 120 -- \
    python call.py
ec=$?
if [ $ec -eq 0 ]; then budgetctl settle --id "$rid" --actual 0.034
else budgetctl fail --id "$rid" --reason "circuit:$ec"; fi
```

- 게이트가 먼저 거절하면 호출을 시도하지 않는다.
- `circuit-guard`가 3(안 부름)을 내면 `fail`로 닫는다(호출 없음).

## 부록 C. 루트 CI 패치 (v1.1 — 별도 워크플로 폐기, M-05)

`budgetctl/`은 모노레포 규약대로 **루트 워크플로 하나**가 검사한다. 도구 폴더 안의 `.github/workflows/`는 GitHub이 읽지 않으므로(루트만 읽는다) 만들지 않는다. 별도 `budgetctl-ci.yml`은 ① 루트 CI와 이중화되어 한쪽만 고치면 갈라지고 ② 파이썬 3.10+3.12 매트릭스로 검증 조건이 다르며 ③ `paths: [budgetctl/**]`가 README·`ci.yml` 변경을 놓치고 ④ `doctor`에 `--db`/`init`이 없어 새 러너에서 D01 FAIL(exit 6)이 난다. 그래서 **루트 `ci.yml` 패치**를 핸드오버 산출물로 낸다.

`repos/agent-toolkit/.github/workflows/ci.yml` — **세 곳**을 고친다(하나라도 빠지면 `*)` 분기로 즉시 실패하거나 도구가 선택되지 않는다).

```diff
 TOOLS = [
     "cron-guard", "agent-hooks", "merge-gate", "output-guard",
     "py-codegraph", "exec-critic", "circuit-guard", "run-journal",
+    "budgetctl",
 ]
```

```yaml
      - name: Unit tests
        run: |
          case "${{ matrix.tool }}" in
            circuit-guard) python -m unittest discover -s tests -t . ;;
+           budgetctl)     python -m unittest discover -s tests -t . ;;
            *)             python -m unittest discover -s tests ;;
          esac
```

```yaml
            run-journal)
              python -m run_journal selftest
              python -m run_journal --db "$db" init
              python -m run_journal --db "$db" doctor
              ;;
+           budgetctl)
+             python -m budgetctl --db "$db" init
+             python -m budgetctl selftest
+             python -m budgetctl --db "$db" doctor
+             ;;
            *)
```

- **단위 테스트 분기**를 반드시 추가한다. `tests/`가 패키지(`__init__.py` + `from tests.helpers`)라 top-level dir을 잡는 `-t .`를 쓴다(`circuit-guard`와 같다). `-s tests`도 프로브에서 통과했지만 계획 §14.1·§16.1과 같은 명령으로 맞춘다.
- `--db`는 서브커맨드 앞에 쓴다(`--db X init`). `_common(suppress=True)`가 루트·서브파서 양쪽에 등록되므로 `init --db X`도 받지만, 루트 CI의 다른 도구와 같은 형태로 맞춘다(S-07).
- `$db`는 기존 각 분기와 같은 러너 임시 경로 변수다(`$RUNNER_TEMP/budgetctl.db`). `init`이 `doctor`보다 먼저여야 한다 — 없으면 새 러너에서 D01 FAIL → exit 6.
- `selftest`는 DB 없이 돈다(임시 디렉터리 + `ManualClock`).
- 루트 CI는 **파이썬 3.12 단일**이다. 계획의 `requires-python >= 3.10`은 문법 하한이고, 3.10 실측은 CI가 증명하지 못한다 — `reports/self-check.md`에 **"3.10 미검증"**으로 정직하게 적는다(감사 §4.6).
- 부수 정리: 워크플로 주석 "8개 도구" 2곳 → "9개", 루트 `README.md` 표에 `budgetctl/` 행(테스트 수는 실측)과 "8개 도구" 문구(README 2곳) → "9개".
- 이 파일은 **사용자가 직접 커밋**한다 — 연결된 GitHub App에 workflows 권한이 없다(2026-12-04 확인).

## 부록 D. 구현자에게 주는 마지막 규칙 10개

1. **금액은 항상 `int` nano, 이름은 `*_nano`.** 공개 API는 USD `str`/`Decimal`만 받고 `int`/`float`은 거부한다. 새 함수에 단위 없는 `int`나 `float` 인자를 만들지 않는다.
2. **쓰기는 `store.transaction` 안에서만.** `con.execute("INSERT"...)`를 트랜잭션 밖에서 부르지 않는다.
3. **모든 SQL은 `?` 바인딩.** 스코프 절도 화이트리스트 딕셔너리에서만 고른다.
4. **상태 전이는 `WHERE state=?`.** `rowcount`를 반드시 확인한다.
5. **거절은 예외가 아니다.** `GateDecision(allowed=False)`를 돌려준다.
6. **`status`/`drift`는 쓰지 않는다.** 정리는 `gate`/`doctor --fix`만.
7. **문서와 코드가 다르면 문서를 고친다.** 이 파일이 계약이다.
8. **실패 테스트를 지우지 않는다.** 플랫폼 skip은 사유를 적는다.
9. **`assert`·`eval`·`exec`·외부 패키지 금지.** Python 3.10 문법만.
10. **P1부터 순서대로.** 단계마다 `compileall` + 해당 테스트를 통과하고 커밋한다.

## 부록 E. 감사 항목 → 반영 위치 (재감사용)

| 감사 | 반영 위치 |
|---|---|
| C-01 (int 단위) | §0.4-2 · §0.5 D2 · §3.1(입력표·해석예·`parse_usd`) · §4.9 · §5.1 · §5.7 E21/E22 · §13.1 `BC-U008` · §14.2 `test_parse_usd_int_rejected`/`test_est_nano_param` |
| M-01 (예외 계층) | §4.2(클래스 정의·예외 계층 규칙) · §13.1 · §14.2 `test_error_codes` |
| M-02 (설정 키 표) | §4.6 로드 3·4번 · §4.6.1 표 · §14.2 `test_key_table` |
| M-03 (check_only 쓰기 0) | §5.2(가드 3곳·`_decide(mutate)`) · §5.6 · §5.7 E23 · §14.2 `test_check_only_kill`/`test_check_only_store` |
| M-04 (application_id) | §3.2(초기화) · §3.3 I12 · §4.8(판정 5단계) · §10.3 `init` · §11.1 D06 · §14.3 A13 · §5.7 E25 |
| M-05 (루트 CI) | §15 P8 표 · §16.1 체크박스 · §16.3 · 부록 C(`TOOLS`+단위 테스트 분기+selftest/doctor 분기 패치) |
| M-06 (DatabaseError→S504) | §4.8 `_as_store_error` · §13.1 `BC-S504` · §14.3 A11 |
| M-07 (테스트 시계) | §0.5 D19 · §4.4 시계 선택 · §10.1 · §10.3 `init --testing-clock` · §10.4 `clock` · §11.1 D21 · §13.2 `BC-W066` · §17.1 · §14.2 `test_testing_clock_env_ignored` |
| M-08 (drift p50/p90) | §4.1 `DriftRow` · §9.5 · §10.4 drift JSON · §14.2 `test_drift_percentile`/`test_json_keys` |
| M-09 (retry_after) | §5.3 `RETRY_AFTER_*` · §5.4 · §7.4 · §14.2 `test_retry_after`(창 밖 행 케이스) |
| M-10 (est 과소추정) | §0.5 D20 · §3.2 `attempts.est_source` · §3.3 I15 · §4.6 기본 창 · §4.6.1 · §5.1 · §5.2 · §9.3 · §10.4 `est_source` · §11.1 D22 · §13.1 `BC-U014` · §13.2 `BC-W064` · §14.2 `test_est_nano_param` |
| M-11 (void 안전망) | §3.4 전이표 · §4.6.1(`calls` 필수) · §6.2 · §6.4 · §10.4 status `expired_void` · §11.1 · §17.3 · §14.2 `test_expired_void_fail_streak`/`test_expired_void_reported` |
| S-01 | §3.1 규칙·해석예 · §14.2 `test_invalid_operation` |
| S-02 | §4.6 기본값 표 · §7.2 |
| S-03 | §7.1 month 코드 · §14.2 `test_month` |
| S-04 | §4.7 판정 순서 |
| S-05 | §4.1 `to_dict()` 키 매핑 표 · §10.4 |
| S-06 | §1.4 import · §14.2 `test_public_exports` |
| S-07 | §10.1 `--db` · 부록 B.2 초기화 · 부록 C |
| S-08 | §4.9 `resume`/`ok` · §8.2 · §10.3 |
| S-09 | §3.2 인덱스 · §3.3 I8 · §5.3 `FIND_IDEM` · §6.2 재사용 주석 |
| S-10 | §4.9 `prune` · §10.3 |
| S-11 | §5.3 `REAP_BATCH`/LIMIT · §11.1 D13 |
| S-12 | §14.2 `test_long_path` |
| S-13 | §11.2 · §14.2 `test_selftest_runtime` 삭제 · §14.5 |
| S-14 | §11.1 D06/D07 SQL |
| S-15 | §3.2 `closed_reason` · §6.4 meta 병합 |
| S-16 | §10.3 `--inject-failure` · §14.2 `test_selftest_inject` |
| S-17 | §3.2 초기화 절차 |
| S-18 | §14.2 `test_launcher_bits` |

