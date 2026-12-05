# output-guard 자기 실측 (P8)

측정일 2026-12-05 · 저장소 `repos/output-guard` · Python 3.12.16 Linux
실행: `python -m unittest discover -s tests`, `python -m output_guard selftest`, `scripts/run_audit_cases.py`

> 2026-12-05 최종 감사(`AUDIT-FINAL.md`) C1·C2·M1~M12 수정 후 재측정본. §7에 항목별 근거를 적었다.

## 1. 수용 기준 대조

| # | 기준 | 결과 | 근거 |
|---:|---|---|---|
| 1 | `unittest discover` 전 케이스 통과(실패 0, skip 0) | ✅ **560 통과 / 0 실패 / 0 skip** | 아래 §2 |
| 2 | 정상 예제 `check` → PASS exit 0 | ✅ PASS exit 0 (9 claims, 12 matched) | `examples/invoice.json` |
| 3 | `invoice.bad-amount.json` → BLOCKED exit 10, `OG204` | ✅ `OG204 /total` (원문 `100만원`=1,000,000 vs 출력 100) + 계약 `OG301` | | |
| 4 | `invoice.bad-parts.json` → BLOCKED, `OG301`, 규칙 `parts_sum` | ✅ `OG301 rule=parts_sum` (계산 200,000 ≠ 기대 1,000,000) | |
| 5 | 미지원 키워드 → `OG140` exit 30 | ✅ `e21_unsupported_keyword` | 동결 코퍼스 |
| 6 | `schema-audit --provider gemini`가 버려지는 제약 4종 이상 | ✅ `minLength ×2`, `maxProperties ×1`, `uniqueItems ×1`, `pattern` 등 위치 포함 | CLI |
| 7 | 1MB 원문 + 50 claim < 2초 | ✅ **1.665초** (tokens 66,668) | `reports/perf.json` |
| 8 | 외부 패키지 0 | ✅ import 화이트리스트 + `eval/exec/subprocess` 부재 + `assert` 부재 테스트 | `test_safety.StdlibOnlyTests` |
| 9 | 동결 코퍼스 `false_pass_rate = 0.0` | ✅ **34/34, 0.0000** | `reports/selftest.json` |
| 10 | Windows/Linux 동일 결과 | ✅ 경로 구분자 미사용, 인코딩 auto(UTF-8/CP949), `--encoding` 지정 지원, `bin/output-guard.cmd`(`py -3`→`python`) | `test_source_io`, `test_cli`, `test_final_audit_fixes` |
| 11 | 위험 pattern 1개 → 5초 내 `OG141`/exit 30, 정지 없음 | ✅ `^(a+)+$`·`^(a*)*$`·`^(x|xx)*$`·역참조·`\p{L}`·600자 전부 컴파일 단계 거부 | `test_pattern_dos` |
| 12 | `check` 기본에서 연도 생략·2자리 연·범위 끝점·`최대 1억원`·http↔https가 PASS 아님 | ✅ 전부 REVIEW(exit 11) | `e06`~`e08`, `e11`, `e19` |
| 13 | `--no-crosscheck`는 `--allow-incomplete` 없이 USAGE(40), 함께 써도 REVIEW(11) | ✅ `OG405` / `W2_SKIPPED_BY_FLAG` | `test_gate_exit.FlagTests` |
| 14 | `zoneinfo` 없는 환경에서 `Asia/Seoul` 정상, 미지원 IANA는 `OG407` | ✅ import 차단 시뮬레이션에서 +09:00, `America/New_York`/`Europe/London` 거부 | `test_timezone_portable` |
| 15 | `evidence.span`으로 raw를 자르면 `evidence.token`과 일치 | ✅ 전각·마크업·제로폭 혼합 | `test_entity_match.EvidenceSpanTests` |

## 2. 테스트 분포 (560)

| 파일 | 건수 | 영역 |
|---|---:|---|
| `test_schema_core.py` | 110 | 1단 타입·문자열·수·배열·객체·ref·조합·미지원·enum |
| `test_contract_rules.py` | 63 | 3단 11종 규칙 + 조건 AST + fail-closed + 한국어 금지어 |
| `test_final_audit_fixes.py` | 50 | **최종 감사 C1·C2·M1~M12 회귀** (항목 번호별 테스트) |
| `test_date_parser.py` | 47 | 날짜 파싱 24 + C-01~C-16 매칭 23 |
| `test_amount_tokenizer.py` | 41 | §5.4.2 표 11행 + 경계 28 + 상세 12 |
| `test_entity_match.py` | 40 | 엔티티·URL·식별자·토큰 소비·evidence·정규화 대칭 |
| `test_amount_traps.py` | 34 | 금액 함정 31 + 통화 3 |
| `test_source_io.py` | 29 | 인코딩·BOM·CRLF·다중 소스·HTML·퍼센트·부정문맥·VAT |
| `test_gate_exit.py` | 23 | 종료 코드 6 + 우선순위 + 플래그 + REVIEW |
| `test_report.py` | 23 | JSON 스키마·결정성·절단·Markdown·라이브러리 API·examples |
| `test_cli.py` | 22 | 8개 서브커맨드·stdin·상충 플래그·리포트 파일 |
| `test_jsonio.py` | 19 | 중복 키·NaN·BOM·깊이·크기·인코딩 |
| `test_codes_all.py` | 14 | 카탈로그 나머지 코드 재현 |
| `test_safety.py` | 14 | 카탈로그 커버리지·stdlib·성능·동결 코퍼스 |
| `test_pattern_dos.py` | 12 | ReDoS 정적 거부 |
| `test_pointer.py` | 11 | JSON Pointer·와일드카드 |
| `test_timezone_portable.py` | 8 | +09:00·DST 거부·zoneinfo 부재 |
| **합계** | **560** | |

## 3. 동결 코퍼스 34케이스 (`evals/cases`)

`python -m output_guard selftest --evals evals/cases` → **34/34 통과, false_pass_rate 0.0000, false_block_rate 0.0000**

| 케이스 | 기대 | 검증 내용 |
|---|---|---|
| e01/e04/e05/e09/e15 | PASS | 기준선·배수·한글 날짜·조사·연도 구성요소 |
| e02/e03/e10/e12/e13/e14/e16/e17/e23/e28 | BLOCKED | 콤마 부분일치·배수 누락·부분 이름·URL 경로·전화/사업자 내부 숫자·날짜 day 오인·부가세 반대·타입·빈 값 |
| e06/e07/e08/e11/e18/e19/e20/e26 | REVIEW | 연도 생략·2자리 연·범위 끝점·URL 스킴·할인 귀속·한정어·부정 문맥·`--no-crosscheck` |
| e21/e22 | BLOCKED(30) | 미지원 키워드·위험 정규식 |
| e24/e25 | BLOCKED(10) | 계약 합계·금지어 |
| e27 | USAGE(40) | 원문 누락 |
| **e29** | BLOCKED | **C1** 수량 단위 `3명`이 금액 claim(3)을 만족하지 못함 |
| **e30** | PASS | **C2** 회계식 음수 `(1,000)` ↔ -1000 |
| **e31** | BLOCKED | **C2** `△250` ↔ +250 → `OG205` |
| **e32** | BLOCKED | **M2** 공백 전화번호 `010 8051 7360` 내부 8051 |
| **e33** | REVIEW | **M6** 원문에 시각 없음 + 출력 `09:00` → `W2_TIME_UNVERIFIED` |
| **e34** | REVIEW | **M1** `배송비 3,000원` → `W2_VALUE_ATTRIBUTION` |

종료 코드 0·10·11·20·30·40이 모두 코퍼스에 들어 있다(`test_safety.FrozenCorpusTests.test_all_exit_codes_covered`).
`FROZEN.json`은 34케이스 171파일 전체 해시 + `case_count`를 담고, `verify_frozen`이 **미등록 파일·케이스 수 불일치**를 문제로 보고한다(M10).

## 4. 외부 감사 코퍼스 105건 (`AUDIT.md` §1)

`python scripts/run_audit_cases.py --cases <…>/cases` → **OK 99 · DIFF 6 · MISS 0 · false_pass(선언 없는 위반) 0**

전문: [`audit-cases.md`](audit-cases.md) · JSON: [`audit-cases.json`](audit-cases.json)

M12 수정 후 DIFF는 **선언된 정책 차이이면서 실제 판정이 선언과 일치할 때만** 붙는다(사유 사전 등록만으로 면제되지 않음).
`A-17`은 `fail` 기대에 `SCHEMA_BLOCK`(30)을 허용하도록 고쳐 OK가 됐다.

| ID | 감사 기대 | 실제 | 이유 |
|---|---|---|---|
| A-14 | fail | PASS | JSON Schema 의미상 `1 ≠ true` → `[1, true]`는 unique. 감사 표의 기대와 주석이 서로 다름 |
| A-27 | fail/unverified | PASS + `W1_FORMAT_IGNORED` | v2는 `format`을 주석으로 선언(§4.1). `--format-check`에서 `OG106`. (M12 수정으로 USAGE 오파싱 해소) |
| B-24 | pass | BLOCKED `OG101` | `type:number`에 문자열 → 1단에서 차단(형식 우선). 값 정규화는 claim 파서가 처리 |
| B-25 | fail | USAGE `OG404` | 원문 없음은 "검사 자체를 못 함"(PLAN §3) |
| D-05 | fail | REVIEW `W2_URL_SCHEME` | C1 개정: http↔https는 확정 불가 → 사람 확인 |
| G-06 | pass_with_warning | BLOCKED `OG107` | `minLength`를 provider가 버려도 로컬에서 강제(§1.1 원칙 2) |

(A-29는 OK — v2는 `oneOf`를 지원한다. 이전 표의 "DIFF" 기재는 실행 결과와 어긋난 오기였다.)

## 5. 성능 (`reports/perf.json`)

| 항목 | 값 |
|---|---|
| 원문 | 1,000,000 chars (한국어) |
| claim | 50개 |
| 토큰 | 66,668개 |
| 3회 측정 | 1.776 / 1.665 / 1.751초 |
| 예산 | 2.0초 |

구조: 원문 1회 스캔 + 값 해시 인덱스(`number_by_value`) + 엔티티 정규화 1회 캐시 + `is_normalized` NFKC 스킵.
C2·M2로 스캐너 시작 문자와 식별자 패턴이 늘었지만, 공백 전화번호는 `SPACED_PHONE_HINT` 선검사로 후보 탐색 비용을 줄였다.

## 6. 남은 한계(문서화된 것)

- `format`은 기본 주석(`--format-check` 옵트인), `$ref` 형제는 2020-12 의미로 적용(draft-07에서 `W1_REF_SIBLINGS`).
- 한국어 조사 처리에서 `삼성전자우`처럼 다른 단어는 불일치로 본다(부분일치 방지). 반대로 `행복` vs `행복 유한회사`는 REVIEW.
- DST 지역 시간대는 고정 오프셋으로 틀리므로 **의도적으로 거부**(`OG407`).
- 값 대조는 **날조 방지기**이며 귀속 정확성 증명이 아니다 — REVIEW를 사람 확인 큐로 보내는 이유.
- `부가세`는 부정·방향 어휘 목록(PLAN §18.11)에 넣지 않았다. VAT 전용 검사(`_vat_check`, `OG218`)가 이미 처리하고, 넣으면 "부가세 계산 예시" 같은 일반 문장이 REVIEW가 된다.
- 방향어(`감소/인상`)로 부호를 만들지는 않는다: `-3000` vs `3,000원 감소`는 여전히 `OG205`(경미 m4). 부호는 원문 표기(`(1,000)`, `△`, `−`, `마이너스`)로만 확정한다.

## 7. 최종 감사(C1·C2·M1~M12) 수정 내역

| 항목 | 수정 | 회귀 테스트 | 확인 |
|---|---|---|---|
| C1 | `Matcher._amount`가 `token.unit ∈ QUANTITY_UNITS`(개/명/건/배/회/번/시간/군데/곳/정/년/월/일/분) 후보를 배제. `count` claim은 그대로 허용 | `UnitTokenTests` (5) | `3개/3명/3건/3시간/3배` → `OG201` BLOCKED |
| C2 | `TokenIndex.build` 시작 문자에 `( △ ▲ ▵ −`·`마이너스` 추가 → 음수 토큰 생성, `(1,000)` 소비 | `SignedTokenTests` (5) | `-1000` vs `(1,000)` PASS / `+1000` `OG205` |
| M1 | `NEGATION_WORDS` + `ATTRIBUTION_WORDS`에 배송비·수수료·인상·증액·공제·선납·예약금·보증금·계약금·잔금·중도금 | `VocabularyTests` (3) | 배송비/수수료 `W2_VALUE_ATTRIBUTION`, 인상/증액/선납 `W2_NEGATION_CONTEXT` |
| M2 | `phone` 패턴에 공백·괄호·`+82` 변형 + `SPACED_PHONE_HINT` 선검사 | `PhoneTokenTests` (3) | 네 변형 모두 `OG201`, `W2_RANGE_ENDPOINT` 오탐 소멸 |
| M3 | `DEFAULTS["require_claims"]=True`, `--claims auto\|none` 명시, `_coerce_claims` OG404 | `ClaimDefaultTests` (5) | 기본 `check` → `OG404` exit 40 |
| M4 | `infer_claims` float, `parse_claim_amount` float, auto 0건 → REVIEW | `AutoFloatTests` (4) | `3000.5` claim 생성·불일치 BLOCKED |
| M5 | 공백 천단위 검사를 **같은 값**일 때만(`_spaced_ambiguous`) + 위치 evidence | `SpaceThousandTests` (2) | 무관한 `1 000`이 날조값을 REVIEW로 낮추지 않음 |
| M6 | claim 시각 + 원문 시각 없음 → `W2_TIME_UNVERIFIED`(REVIEW), 시각 불일치 → `OG206` | `TimePrecisionTests` (4) | day/minute 입도 모두 REVIEW, 00:00은 예외 |
| M7 | `--encoding` 파일 읽기 반영(+OG407 검증), `--amount-tolerance`, `--range-policy within\|reject`, `--date-order mdy\|dmy`, `--stop-on-first`, `--max-issues`→`OG406` | `FlagTests` (7) | CLI 실측(§7.1) |
| M8 | 계약 `matches`에 `pattern_is_safe` + 입력 길이 상한 → `OG312`/`OG406` | `ContractReDoSRegressionTests` (2) | `^(a+)+$` → 0.00초 `OG312` |
| M9 | 고정 폭 `{n}`·`{n,m}`는 중첩 판정에서 제외(무한 수량자만) | `PatternSafetyTests` (3) | `^\d{1,3}(,\d{3})*$`·`^(\d{3}-)?\d{4}$` 통과 |
| M10 | `verify_frozen`: 미등록 파일·`case_count` 불일치 검사 | `FrozenCompletenessTests` (3) | 목록 삭제·케이스 추가·FROZEN 삭제 모두 FAIL |
| M11 | 본 문서 §4 표·수치를 실행 결과로 정정, README 수치 갱신 | `ReportConsistencyTests` (2) | 리포트 JSON과 실행 결과 일치 |
| M12 | `DECLARED_DIFFERENCES`를 (판정, 사유)로 바꿔 **판정이 같을 때만** DIFF, `fail`에 `SCHEMA_BLOCK` 허용, `_looks_like_json` 숫자 문자열 오인 제거 | `AuditHarnessTests` (3) | `OK 99 / DIFF 6 / MISS 0` |

### 7.1 CLI 실측(감사자 `cli_probe.sh` 재실행)

| 입력 | 결과 |
|---|---|
| `amount 3` vs `참석자 3명` | BLOCKED 10 `OG201` |
| `amount 1000` vs `정산 (1,000)` | BLOCKED 10 `OG205` (원문 -1000) |
| `amount 3000` vs `배송비 3,000원` | REVIEW 11 `W2_VALUE_ATTRIBUTION` |
| `amount 8051` vs `연락처 010 8051 7360` | BLOCKED 10 `OG201` |
| `amount 5000`(날조) vs `1,000원` | BLOCKED 10 `OG201` |
| `--date-order mdy`, `12/05/2026` | PASS 0 |
| `--amount-tolerance 5000`, `1,234,567` vs 1,235,000 | PASS 0 `W2_ROUNDED` |
| `--range-policy reject`, `5천만~6천만원` | BLOCKED 10 `W2_RANGE_ENDPOINT` |
| `--encoding rot13` | USAGE 40 `OG407` |
