# 감사 코퍼스 실행 결과 (105건)

- 코퍼스: `../../handoffs/🔎-검증-1-output-guard-감사/cases`
- 도구: output-guard 1.0.0 (로컬)
- 결과: **OK 99 / DIFF 6 / MISS 0** (총 105)
- **false_pass(선언 없는 기대 위반): 0건**
- 선언된 정책 차이로 PASS: 2건 (A-14, A-27)

## 전체

| ID | 단계 | 기대 | 실제 | exit | 코드 | 판정 | 비고 |
|---|---|---|---|---|---|---|---|
| A-01 | schema | config_error | SCHEMA_BLOCK | 30 | OG141 | ✓ |  |
| A-02a | schema | pass | PASS | 0 |  | ✓ |  |
| A-02b | schema | pass | PASS | 0 |  | ✓ |  |
| A-02c | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| A-03 | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| A-04 | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| A-05 | schema | fail | BLOCKED | 20 | OG104 | ✓ |  |
| A-06 | schema | fail | BLOCKED | 20 | OG104 | ✓ |  |
| A-07 | schema | pass | PASS | 0 |  | ✓ |  |
| A-08 | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| A-09 | schema | fail | BLOCKED | 20 | OG103 | ✓ |  |
| A-10 | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| A-11 | schema | fail | BLOCKED | 20 | OG127 | ✓ |  |
| A-12 | schema | fail | BLOCKED | 20 | OG127 | ✓ |  |
| A-13 | schema | fail | BLOCKED | 20 | OG115 | ✓ |  |
| A-14 | schema | fail | PASS | 0 |  | △(선언 차이) | JSON Schema 의미상 1≠true이므로 uniqueItems를 만 |
| A-15 | schema | pass | PASS | 0 |  | ✓ |  |
| A-16 | schema | config_error | SCHEMA_BLOCK | 30 | OG141 | ✓ |  |
| A-17 | schema | fail | SCHEMA_BLOCK | 30 | OG141 | ✓ |  |
| A-18 | schema | pass | PASS | 0 |  | ✓ |  |
| A-19 | schema | fail | BLOCKED | 20 | W1_OPEN_OBJECT, OG117, W1_OPEN_OBJECT | ✓ |  |
| A-20 | schema | fail | BLOCKED | 20 | OG125 | ✓ |  |
| A-21 | schema | fail | BLOCKED | 20 | OG125 | ✓ |  |
| A-22 | schema | fail | BLOCKED | 20 | OG126 | ✓ |  |
| A-23 | schema | config_error_or_fail | BLOCKED | 20 | OG124 | ✓ |  |
| A-24 | schema | config_error_or_pass | PASS | 0 | W1_OPEN_OBJECT, W1_OPEN_OBJECT, W1_OPEN_OBJECT | ✓ |  |
| A-25 | schema | pass_or_config_error | PASS | 0 | W1_OPEN_OBJECT, W1_OPEN_OBJECT, W1_OPEN_OBJECT | ✓ |  |
| A-26 | schema | declared | BLOCKED | 20 | OG101 | ✓ |  |
| A-27 | schema | fail_or_unverified | PASS | 0 | W1_FORMAT_IGNORED, W1_FORMAT_IGNORED | △(선언 차이) | format은 v2에서 주석으로 선언(§4.1). W1_FORMAT_IG |
| A-28 | schema | config_error | SCHEMA_BLOCK | 30 | OG141 | ✓ |  |
| A-29 | schema | config_error_or_warned | PASS | 0 | W1_OPEN_OBJECT, W1_OPEN_OBJECT | ✓ |  |
| A-30 | schema | pass | PASS | 0 | W1_OPEN_OBJECT, W1_OPEN_OBJECT | ✓ |  |
| B-01 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-02 | value | pass | PASS | 0 |  | ✓ |  |
| B-03 | value | fail | BLOCKED | 10 | OG204 | ✓ |  |
| B-04 | value | pass | PASS | 0 |  | ✓ |  |
| B-05 | value | pass | PASS | 0 |  | ✓ |  |
| B-06 | value | pass_or_unverified | PASS | 0 |  | ✓ |  |
| B-07 | value | pass_or_unverified | PASS | 0 |  | ✓ |  |
| B-08 | value | fail | BLOCKED | 20 | OG101, OG209 | ✓ |  |
| B-09 | value | pass | PASS | 0 |  | ✓ |  |
| B-10a | value | pass | PASS | 0 |  | ✓ |  |
| B-10b | value | pass | PASS | 0 |  | ✓ |  |
| B-10c | value | pass | PASS | 0 |  | ✓ |  |
| B-11 | value | fail | BLOCKED | 10 | OG203 | ✓ |  |
| B-12 | value | fail | BLOCKED | 10 | OG218 | ✓ |  |
| B-13 | value | fail | BLOCKED | 10 | OG205 | ✓ |  |
| B-14 | value | unverified | REVIEW | 11 | W2_NEGATION_CONTEXT, W2_VALUE_ATTRIBUTION | ✓ |  |
| B-15 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-16 | value | pass | PASS | 0 |  | ✓ |  |
| B-17 | value | pass | PASS | 0 |  | ✓ |  |
| B-18 | value | pass | PASS | 0 |  | ✓ |  |
| B-19a | value | pass_or_unverified | REVIEW | 11 | W2_SPACE_AMBIGUOUS | ✓ |  |
| B-19b | value | pass_or_unverified | REVIEW | 11 | W2_SPACE_AMBIGUOUS | ✓ |  |
| B-20 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-21 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-22 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-23 | value | fail | BLOCKED | 10 | OG201 | ✓ |  |
| B-24 | value | pass | BLOCKED | 20 | OG101 | △(선언 차이) | 형식(type:number) 위반을 1단에서 차단(OG101). 값 정규 |
| B-25 | value | fail | USAGE | 40 | OG404 | △(선언 차이) | 원문 없음은 PLAN §3에 따라 USAGE(OG404) — 'fail' |
| B-26 | contract | pass | PASS | 0 |  | ✓ |  |
| B-26b | contract | fail | BLOCKED | 10 | OG201, OG301 | ✓ |  |
| B-27 | value | pass | PASS | 0 |  | ✓ |  |
| B-28 | value | unverified | REVIEW | 11 | OG215 | ✓ |  |
| C-01 | value | pass | PASS | 0 |  | ✓ |  |
| C-02a | value | pass | PASS | 0 |  | ✓ |  |
| C-02b | value | pass | PASS | 0 |  | ✓ |  |
| C-02c | value | pass_or_unverified | REVIEW | 11 | W2_TWO_DIGIT_YEAR | ✓ |  |
| C-03 | value | pass | PASS | 0 |  | ✓ |  |
| C-04 | value | pass | PASS | 0 |  | ✓ |  |
| C-05 | value | fail | BLOCKED | 10 | OG206 | ✓ |  |
| C-06 | value | unverified | REVIEW | 11 | W2_DATE_YEAR_OMITTED | ✓ |  |
| C-07 | value | unverified | REVIEW | 11 | W2_DATE_RELATIVE | ✓ |  |
| C-08 | value | fail | BLOCKED | 10 | OG207 | ✓ |  |
| C-09 | value | pass | PASS | 0 |  | ✓ |  |
| C-10 | value | fail | BLOCKED | 10 | OG207 | ✓ |  |
| C-11 | value | unverified | REVIEW | 11 | OG208 | ✓ |  |
| C-12 | value | pass_or_unverified | REVIEW | 11 | W2_DATE_YEAR_OMITTED, W2_RANGE_ENDPOINT | ✓ |  |
| C-13 | value | pass | PASS | 0 |  | ✓ |  |
| C-14 | value | pass | PASS | 0 |  | ✓ |  |
| C-15 | value | fail | BLOCKED | 10 | OG206 | ✓ |  |
| C-16 | value | unverified | REVIEW | 11 | W2_DATE_QUALIFIER | ✓ |  |
| D-01 | value | pass | PASS | 0 |  | ✓ |  |
| D-02 | value | pass_or_unverified | PASS | 0 |  | ✓ |  |
| D-03 | value | pass_or_unverified | PASS | 0 |  | ✓ |  |
| D-04 | value | unverified | REVIEW | 11 | W2_NAME_PARTIAL | ✓ |  |
| D-05 | value | fail | REVIEW | 11 | W2_URL_SCHEME | △(선언 차이) | C1 개정으로 http↔https는 FAIL이 아니라 REVIEW(W2_ |
| D-06 | value | fail | BLOCKED | 10 | OG210 | ✓ |  |
| D-07 | value | unverified | REVIEW | 11 | W2_URL_SCHEME | ✓ |  |
| D-08 | value | fail | BLOCKED | 10 | OG209 | ✓ |  |
| D-09 | value | pass_or_unverified | PASS | 0 |  | ✓ |  |
| D-10 | value | pass_or_unverified | REVIEW | 11 | W2_NAME_ABBREV | ✓ |  |
| E-01 | schema | config_error_or_fail | USAGE | 40 | OG402 | ✓ |  |
| E-02 | schema | pass | PASS | 0 |  | ✓ |  |
| E-04 | value | fail | BLOCKED | 20 | OG101, W2_NOTHING_CHECKED | ✓ |  |
| E-05 | schema | fail | BLOCKED | 20 | OG101 | ✓ |  |
| E-07 | schema | pass_or_config_error | PASS | 0 |  | ✓ |  |
| E-09 | schema | config_error | USAGE | 40 | OG402 | ✓ |  |
| F-03 | value | pass | PASS | 0 | W2_MULTIPLE_MATCHES | ✓ |  |
| G-01 | cli | config_error | USAGE | 40 | OG404 | ✓ |  |
| G-02 | cli | fail_or_unverified | BLOCKED | 10 | OG201 | ✓ |  |
| G-03 | cli | pass_or_unverified | PASS | 0 |  | ✓ |  |
| G-04 | cli | unverified | REVIEW | 11 | W2_SKIPPED_BY_FLAG | ✓ |  |
| G-05 | schema | pass_with_warning | PASS | 0 | W1_OPEN_OBJECT, W1_OPEN_OBJECT | ✓ |  |
| G-06 | schema | pass_with_warning | BLOCKED | 20 | OG107 | △(선언 차이) | minLength를 provider가 버리더라도 이 도구는 로컬에서 강제 |
