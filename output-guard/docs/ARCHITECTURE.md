# output-guard 아키텍처 (구현 확정본)

> `docs/PLAN.md`(v2 계약)의 구현. 이 문서는 **코드의 실제 구조**를 기록한다. 계약이 바뀌면 PLAN → 코드 → 이 문서 순서로 고친다.

## 1. 모듈 의존 그래프

```
                         ┌─────────────┐
                         │   errors    │  Issue·Severity·Stage·StageResult·Verdict·OutputGuardError
                         │   codes     │  실패 코드 카탈로그 + explain + PROVIDER_RULES
                         │   options   │  기본값·--tz 고정 오프셋 표(+09:00)
                         └──────┬──────┘
        ┌───────────────────────┼────────────────────────────┐
        ▼                       ▼                            ▼
  ┌──────────┐          ┌──────────────┐               ┌───────────┐
  │  jsonio  │          │   pointer    │               │ textnorm  │  누적 오프셋 맵
  └────┬─────┘          └──────┬───────┘               └─────┬─────┘
       │                       │                             │
       ▼                       ▼                             ▼
 ┌────────────────┐      ┌──────────────┐              ┌───────────┐
 │ schemacompile  │◄─────┤   schema     │              │ entities  │
 │ 화이트리스트    │      │   1단 검증    │              └─────┬─────┘
 │ pattern_is_safe│      └──────┬───────┘                    │
 └───────┬────────┘             │                            │
         │                      │                     ┌──────┴──────┐
         ▼                      ▼                     ▼             ▼
   ┌──────────┐          ┌─────────────┐         ┌─────────┐  ┌──────────┐
   │  claims  │─────────►│ crosscheck  │◄────────┤ korenum │  │  dates   │
   │ x-og/auto│          │ 2단 대조 엔진 │         │ 금액 파서│  │ 날짜 파서 │
   └────┬─────┘          └──────┬──────┘         └─────────┘  └──────────┘
        │                       │
        ▼                       ▼
   ┌─────────┐          ┌──────────────┐
   │ contract│          │     gate     │  decide(): 4값 판정·exit
   │ 3단 규칙 │─────────►│              │
   └─────────┘          └──────┬───────┘
                               ▼
                        ┌─────────────┐
                        │   report    │  table/JSON/Markdown
                        │  selftest   │  동결 코퍼스 실행
                        │    cli      │
                        └─────────────┘
```

- `errors.py`는 이 패키지의 무엇도 import하지 않는다(순환 방지).
- `schema`/`crosscheck`/`contract`는 서로를 import하지 않는다. 세 단계는 `StageResult`만 주고받는다.
- `cli`만 `gate`를 알고, `gate`만 세 단계를 조립한다.

## 2. 실행 흐름

```
CheckRequest(schema, document, source(s), claims, contract, options)
   │
   ├─ options.normalize()          # strict → fail_on=warn·require_claims·range_policy
   ├─ compile_schema()             # OG140/141/142/143 → BLOCKED_SCHEMA(30)
   ├─ validate_document()          # OG1xx → BLOCKED_FORMAT(20)
   ├─ [--stop-on-first]            # 1단 fail이면 2·3단 skipped
   ├─ claims 해결                  # 선언 없으면 OG404(40); --claims auto|none은 명시
   ├─ [--no-crosscheck]            # stage=skipped + W2_SKIPPED_BY_FLAG(REVIEW)
   │   └─ build_sources → TokenIndex(소스당 1회) → claim 매칭
   ├─ contract_check()             # OG3xx → BLOCKED_CONTENT(10)
   ├─ [--max-issues]               # 이슈 수 > 상한이면 OG406(BLOCKED)
   └─ decide()                     # 50 > 40 > 30 > 20 > 10 > 11
```

`gate.check`은 **검사 실패를 예외로 던지지 않는다**. 내부 예외만 잡아 `OG501` ERROR Verdict(exit 50)로 바꾼다. `OutputGuardError`(USAGE/스키마)는 CLI까지 올라가 exit 40/30이 된다.

## 3. 핵심 불변식

| # | 불변식 | 코드 위치 | 테스트 |
|---|---|---|---|
| 1 | 미지원 스키마 키워드는 **통과가 아니라 차단**(OG140) | `schemacompile.walk` | `test_schema_core.SchemaUnsupportedTests` |
| 2 | 위험 정규식은 **값 매칭 전에** OG141로 거부 | `schemacompile.pattern_is_safe` | `test_pattern_dos` |
| 3 | 토큰은 longest-match로 **소비**된다 — 식별자·날짜 내부 숫자는 number 토큰이 아니다 | `crosscheck.TokenIndex.build` | `test_token_consumption` |
| 3a | 수량 단위(개/명/건/배/시간…)가 붙은 수는 **amount claim을 만족하지 못한다** | `crosscheck._amount_candidates` | `test_final_audit_fixes.UnitTokenTests` |
| 3b | 부호는 원문 표기(`(1,000)`·`△`·`−`·`마이너스`)로 보존되고 스캐너가 그 문자에서 시작한다 | `crosscheck.TokenIndex.build` / `korenum.parse_number_at` | `test_final_audit_fixes.SignedTokenTests` |
| 4 | `date` 구성요소는 `x-og.component` → 정확한 필드명 → REVIEW 순서로만 접근 | `crosscheck._component_for` | `test_date_parser`, `test_token_consumption` |
| 5 | evidence.span은 **raw 오프셋**이며 raw를 그 구간으로 자르면 `raw_token`과 같다 | `textnorm.normalize` / `Matcher._evidence` | `test_entity_match.EvidenceSpanTests` |
| 6 | 정규화는 source와 claim 값에 **같은 함수** | `textnorm.normalize_for_match` | `test_entity_match.NormalizeSymmetryTests` |
| 7 | 시간대는 `zoneinfo` 없이 동작하고 DST 지역은 OG407 | `options.resolve_timezone` | `test_timezone_portable` |
| 8 | REVIEW는 어떤 플래그로도 PASS가 되지 않는다 | `gate.decide` | `test_gate_exit.ReviewReasonsTests` |
| 9 | 검증 경로에 `assert` 금지(`python -O`에서 사라진다) | 전체 | `test_safety.StdlibOnlyTests` |
| 10 | 코드 카탈로그의 모든 코드는 최소 1개 테스트에서 발생 | `codes.CATALOG` | `test_safety.CodesCoveredTests` + `test_codes_all` |

## 4. 2단의 성능 구조

- 원문은 **한 번만** 스캔한다(`TokenIndex.build`). 이후 claim 매칭은 `number_by_value` / `number_by_mantissa` / `percent_by_value` 해시 인덱스로 O(1) 조회한다.
- 스캔 루프는 후보 시작 문자(숫자·영문·한글 수사·날짜 시작어·`#`·통화기호)에서만 동작하고, 나머지 한글은 `continue`로 건너뛴다.
- 접미사(통화·퍼센트·단위)는 첫 글자 해시 표(`CURRENCY_TABLE` 등)로 찾고, 날짜는 `DATE_HINT` 정규식으로 한 번 더 거른 뒤 파서를 부른다.
- `textnorm.normalize`는 `unicodedata.is_normalized`로 NFKC를 건너뛰고, 공백·대시·중점 변환도 해당 문자 존재 시에만 수행한다. → 1MB/50 claim 1.4초.

## 5. 실패 코드 동의어 정리(v2)

같은 사건에 코드 두 개를 내지 않는다.

| 사건 | 코드 |
|---|---|
| 한정어 손실 | `OG215` (= 구 W2_QUALIFIER_LOST) |
| 월/일 순서 모호 | `OG208` (= 구 W2_DATE_AMBIGUOUS) |
| 원문에만 있는 수 | `OG217` (= 구 I2_SOURCE_UNUSED) |

## 6. 확장점

| 늘리고 싶은 것 | 고칠 곳 |
|---|---|
| 새 스키마 키워드 | `schemacompile.CONSTRAINT_KEYWORDS` + `check_keyword` + `schema._Validator` |
| 새 claim kind | `schemacompile.CLAIM_KINDS` + `crosscheck.Matcher` 핸들러 표 |
| 새 계약 규칙 | `contract.RULE_TYPES` + `_rule_<type>` 메서드 + `RULE_TYPES` |
| 새 provider 감사 | `codes.PROVIDER_RULES` |
| 새 실패 코드 | `codes.CATALOG`(+ §10 표) → `test_codes_all`에 재현 케이스 |
| 시간대 | `options.TZ_TABLE` — **DST 지역은 넣지 않는다**(고정 오프셋은 여름에 1시간 틀린다) |

## 7. 하지 않는 것

- 원격 `$ref`, `unevaluatedProperties`, `$dynamicRef`
- 스트리밍 partial JSON
- PDF/이미지에서 원문 추출(원문은 텍스트/HTML/Markdown)
- LLM 재시도·프롬프트 수정(이 도구는 **판정만**)
- 서버 모드·DB·웹 UI
- 규칙 DSL의 사용자 코드 실행(`eval` 없음)
