# output-guard 🧱

**"JSON이 스키마를 통과했다. 그런데 그 숫자, 원문에 있었나?"**

LLM의 구조화 출력은 **모양**만 맞출 뿐, 값이 원문과 맞는지는 아무도 보장하지 않습니다.
Gemini·OpenAI 문서가 공통으로 말하는 것도 같습니다 — "출력이 문법적으로 올바른 JSON이어도 값은 애플리케이션에서 검증하라."

output-guard는 모델 출력 JSON을 세 층으로 검사하고, 하나라도 못 넘으면 **렌더·등록 전에 fail-closed로 막는** 로컬 게이트입니다.

| 단계 | 검사 | 실패하면 |
|---|---|---|
| **1 형식** | JSON Schema subset (`type`·`required`·`enum`·`additionalProperties`·`minLength`·`maxLength`·`minItems`·`maxItems`·`uniqueItems`·`pattern`·`minimum`·`maximum` …) | 모델 재시도 1회 → 실패면 차단 (exit 20) |
| **2 값·원문** | 금액·수치·날짜·고유명사·URL·식별자가 **원문 텍스트에 실제로 있는지** 대조. 한국어 `만/억/조` 배수, 쉼표, 소수점, `2026년 12월 5일`, 조사(`삼성전자가`→`삼성전자`), 부정 문맥, 부가세 포함/별도까지 | 자동 등록 금지 (exit 10 / 사람 확인은 exit 11) |
| **3 계약** | 합계=항목합, 시작일≤종료일, 금지어, `null`/`""`/`0` 구분, 통화 일관성 | 다운스트림 진입 금지 (exit 10) |

**런타임은 파이썬 3.10+ 표준 라이브러리만 씁니다.** 설치·의존성·네트워크가 없어 Windows PC, Oracle ARM64, GitHub Actions 어디서든 그대로 돕니다.

## 판정은 4값입니다

| decision | exit | 의미 | 다운스트림이 해도 되는 일 |
|---|---|---:|---|
| `PASS` | 0 | 형식·값·계약 전부 통과 | 자동 등록/렌더 |
| `REVIEW` | 11 | 형식은 통과, 값은 원문과 맞지만 **귀속·단위·연도·한정을 확정할 수 없음**(연도 생략 날짜, `최대 1억원`, `3,000원 할인`, http↔https …) | 자동 등록 금지 → **사람 확인 큐** |
| `BLOCKED` | 10 / 20 / 30 | 값·계약 실패 / 형식 실패 / 스키마를 강제할 수 없음 | 중단 |
| `ERROR` | 50 | 도구 내부 예외 — 절대 PASS로 바꾸지 않음 | 중단 + 보고 |

REVIEW를 PASS로 낮추는 플래그는 없습니다. `--no-crosscheck`(2단 생략)도 `--allow-incomplete`와 함께 써야 하며 결과는 항상 REVIEW입니다.

**검사한 claim이 0건이면 PASS가 아닙니다.** 빈 claims 파일이나 `--claims none`은 `W2_NOTHING_CHECKED`(REVIEW, exit 11)로 남습니다. claims를 만드는 쪽이 한 줄로 값 게이트를 끌 수 있으면 안 되기 때문입니다. argv 사용법 오류는 argparse가 exit **2**로 끝납니다(문서 코드 집합에 포함).

## 왜 만들었나

- **Gemini는 `minLength`·`maxLength`·`minProperties`·`maxProperties`·`uniqueItems`·`contains`를 400 없이 조용히 지웁니다.** 스키마에 적었다고 믿는 제약을 아무도 보지 않습니다. → `schema-audit --provider gemini`가 "버려지는 제약"을 위치와 함께 보여주고, 1단이 로컬에서 강제합니다.
- **`100`은 `100만원`을 통과하면 안 됩니다.** 배수를 반영하지 않는 대조기는 형식 검사기와 함께 조용히 통과시킵니다.
- **전화번호·사업자번호·날짜 안의 숫자는 금액이 아닙니다.** `010-8051-7360`의 `8051`이 `amount`가 되면 안 됩니다(longest-match 토큰 소비 규칙).
- **스키마는 "형식만 보장한다"**는 문장은 OpenAI·Gemini 문서의 Best practices와 같은 말입니다.

## 30초 시작

```bash
cd repos/output-guard

python -m output_guard check \
  --schema examples/invoice.schema.json \
  --input  examples/invoice.json \
  --source examples/quote.txt \
  --claims examples/claims.json \
  --contract examples/contract.json
# → PASS, exit 0

python -m output_guard check \
  --schema examples/invoice.schema.json \
  --input  examples/invoice.bad-amount.json \
  --source examples/quote.txt --claims examples/claims.json --contract examples/contract.json
# → BLOCKED, exit 10, OG204 (원문 100만원 vs 출력 100)

# 스키마에서 provider가 버리는 제약 감사
python -m output_guard schema-audit --schema examples/invoice.schema.json --provider gemini

# 실패 코드 설명
python -m output_guard explain OG204

# 동결 코퍼스 34케이스
python -m output_guard selftest --evals evals/cases
# → false_pass_rate = 0.0000
```

`bin/output-guard`(POSIX)와 `bin/output-guard.cmd`(Windows, `py -3`→`python` 폴백)로도 실행할 수 있습니다.

### 라이브러리

```python
from output_guard import check, CheckRequest, Claim

verdict = check(CheckRequest(
    schema={"type": "object", "properties": {"total": {"type": "integer"}},
            "required": ["total"], "additionalProperties": False},
    document={"total": 100},
    source_text="합계 100만원",
    claims=[Claim(pointer="/total", kind="amount", currency="KRW")],
    options={"fail_on": "error"},
))
print(verdict.decision, verdict.exit_code)   # BLOCKED 10
for issue in verdict.issues:
    print(issue.code, issue.pointer, issue.message, issue.evidence)
```

검사 실패는 예외가 아니라 `Verdict`로 돌려줍니다. 예외(`OutputGuardError`)는 "검사 자체를 못 함"(USAGE/스키마 오류)일 때만 납니다.

## 측정 결과

| 항목 | 결과 |
|---|---|
| `python -m unittest discover -s tests` | **574 테스트 전부 통과** (실패 0, skip 0) |
| 동결 코퍼스 34케이스 (`evals/cases`) | **34/34 통과, false_pass_rate 0.0000** |
| 외부 감사 코퍼스 105건 (`AUDIT.md` §1) | **OK 99 · DIFF 6(선언된 정책 차이) · MISS 0 · false_pass 0** |
| 1MB 한국어 원문 + 50 claim | **1.7초** (예산 2초) |
| 위험 정규식 `^(a+)+$`, `a?a?…a{34}` | 5초 내 `OG141`/exit 30, 프로세스 정지 없음 |

감사 결과 전문: [`reports/audit-cases.md`](reports/audit-cases.md) · 자기 실측: [`reports/self-check.md`](reports/self-check.md)

## 문서

- [`docs/PLAN.md`](docs/PLAN.md) — 아키텍처, 모듈 구조, Schema subset 범위, 원문 대조 알고리즘, CLI/라이브러리 규격, 실패 코드 카탈로그, 테스트 목록, 수용 기준, v2 보강(C1~C5·M1~M9·B1~B16)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 구현 후 확정본(모듈 의존 그래프·불변식·확장점)

## 상태

**P1~P8 완료** — 계약 문서(v2) → 기반 → 1·2·3단 → 게이트·CLI → 동결 28케이스 → 자기 실측·감사 코퍼스.
**최종 감사 반영(2026-12-05)** — 치명 C1·C2와 중대 M1~M12 수정, 동결 코퍼스 34케이스, 회귀 테스트 50건(`tests/test_final_audit_fixes.py`).
**1차 교차 감사 반영(2026-12-06)** — 아래 표와 회귀 테스트 14건(`tests/test_audit_regressions.py`).

| 항목 | 지금 동작 |
|---|---|
| 검사 0건 | `W2_NOTHING_CHECKED`가 **REVIEW**(빈 claims/`--claims none` 포함) |
| ReDoS | 인접한 선택적 반복(`a?a?a?…`)이 4개 이상이면 `OG141`로 거부. 기존 중첩 수량자·역참조·길이 검사도 유지 |
| `$` 의미 | `pattern_strict_end` 기본 **True**: `$`를 `\Z`로 바꿔 후행 개행(`"123\n"`)이 `^[0-9]{3}$`를 통과하지 못함 |
| 그래핌 길이 | `length_mode: grapheme`이 결합 문자·변형 선택자·ZWJ를 한 글자로 셈 |
| 인코딩 추정 | UTF-8이 아니라 cp949로 추정해 읽으면 `W_ENCODING_FALLBACK`(REVIEW) + 사용 인코딩 표시 |
| `--max-issues` | 0/음수는 `OG407`(exit 40). 예전에는 0→200, 음수→형식 실패(exit 20)로 오분류 |
| 입력 크기 | 파일 상한(5MB)을 **읽기 전에** stat으로 검사, stdin도 상한까지만 읽음 |
| 리포트 경로 | `--json`/`--markdown` 쓰기 실패는 stderr 경고만 남기고 **판정 exit code를 보존** |

## 한계 (설계상 받아들인 것)

- ReDoS 방어는 **정적 검사 + 입력 상한**(`max_pattern_input`, 기본 10,000자)입니다. 정규식 엔진 자체에 타임아웃이 없어, 정적으로 허용된 패턴이 특정 입력에서 오래 걸릴 가능성을 완전히 배제하지는 못합니다. `--allow-risky-pattern`은 이 검사를 끄는 대신 입력 상한을 1,000자로 줄입니다.
- `dumps()`는 `Decimal`을 정수면 int, 아니면 float으로 직렬화합니다. 검증은 Decimal로 정확하지만 리포트 숫자는 표시용으로 반올림될 수 있습니다.
- 스키마·입력을 경로로 받으면 `_meta_from_paths`(해시용)와 파싱 단계에서 **두 번 읽습니다**(입력 상한 5MB 안에서의 비용).
- `--json`을 줘도 사용법 오류(argparse, exit 2) 때는 JSON 파일을 쓰지 않습니다.

## 최근 수정 (2026-12-11)

- HTML 소스에서 `<script>`·`<style>`·주석·`<noscript>`·`<template>` 본문을 소스 텍스트에서 제외한다. 화면에 보이지 않는 값이 "원문에 있음"으로 통과하던 경로를 막았다.
