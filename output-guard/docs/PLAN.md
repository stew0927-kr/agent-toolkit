# output-guard 구현 계획 (v2.0 계약)

> **v2 (2026-12-05)**: 검증 1차 검토(`REVIEW-PLAN-v1.md`)의 치명 5건(C1~C5)·중대 9건(M1~M9)·보강 16건(B1~B16)을 반영했다. **§18이 변경분의 정본**이며, 본문에서 바뀐 절에는 `[v2]` 표시를 달았다.

> **한 줄**: 스키마는 "모양"만 맞춘다. **값이 원문과 맞는지, 계약을 지키는지**는 아무도 보장하지 않는다.
> output-guard는 모델 출력 JSON을 **형식(1단) → 값·원문 대조(2단) → 비즈니스 계약(3단)** 으로 검사하고, 하나라도 못 넘으면 **렌더·등록 전에 fail-closed로 막는** 단일 게이트다.

이 문서는 **구현 전에 확정하는 계약**이다. 코드는 이 문서의 함수 시그니처·실패 코드·판정식을 그대로 따른다. 계약을 바꾸려면 문서를 먼저 고치고 커밋 메시지에 근거를 남긴다.

- 런타임: **Python 3.10+ 표준 라이브러리만** (`json`, `re`, `decimal`, `unicodedata`, `datetime`, `argparse`, `unittest`). 외부 패키지 0개, 네트워크 0회, `eval`/`exec`/`subprocess` 0회.
- 저장소: `/workspace/repos/output-guard`, 브랜치 `main`.
- 배포 형태: ① CLI `output-guard` ② 라이브러리 `import output_guard`.

---

## 1. 문제 정의 — 세 층을 분리한다

| 층 | 보장하는 것 | 누가 보장하나 | 실패의 모습 |
|---|---|---|---|
| **형식** | 키 존재·타입·enum·필수 필드·길이·범위 | 모델/API constrained decoding **+ 이 도구 1단** | 스키마 400, refusal, 잘린 응답, **조용히 사라진 제약** |
| **내용** | 금액·수치·날짜·고유명사·URL이 **원문에 실제로 있는가** | **이 도구 2단** | 스키마는 통과, 숫자는 반올림·배수·부호가 틀림 |
| **계약** | 합계=항목합, 시작일≤종료일, 금지어, null/""/0 구분, 필드 정책 | **이 도구 3단** | 다운스트림에서야 터짐 (환불·정산 사고) |

### 1.1 이 도구가 지키는 4가지 원칙

1. **fail-closed** — 검사기가 모르는 것(미지원 스키마 키워드, 미지원 규칙 타입, 해석 실패한 경로)은 **통과가 아니라 차단**이다. 예외는 `--lenient`로 명시했을 때만 WARN으로 낮춘다.
2. **조용한 제거 금지** — Gemini는 `minLength`/`maxLength`/`minProperties`/`maxProperties`/`uniqueItems`/`contains`/`minContains`/`maxContains`를 **400 없이 스키마에서 지운다.** 그래서 (a) 우리는 그 키워드들을 로컬에서 강제하고, (b) `schema-audit --provider gemini`가 "이 스키마에서 provider가 버리는 제약"을 목록으로 보여준다.
3. **값 대조는 별도 함수** — 형식 검사와 값 검사는 코드 경로가 다르고, 테스트도 따로 있다. 형식이 통과했다는 사실이 값 판정에 영향을 주지 않는다.
4. **아무것도 안 하고 통과하지 않는다** — 스키마가 제약을 하나도 못 걸면 `W1_VACUOUS_SCHEMA`, 대조할 claim이 0건이면 `W2_NOTHING_CHECKED`. `--strict`에서는 둘 다 차단.

### 1.2 왜 stdlib인가

필요한 것은 JSON Schema 전체가 아니다. 실제 파이프라인이 쓰는 키워드는 `type`/`required`/`properties`/`additionalProperties`/`enum`/`pattern`/`minItems`/`maxItems`/`minimum`/`maximum` 정도이고, 이는 `json` + 재귀 100줄 규모다(`jsonschema`는 표준 라이브러리가 아니다). 금액 비교는 부동소수 오차를 피하려고 `decimal.Decimal`, 원문 대조는 정규화 + 정규식 + 토큰 인덱스다. 의존성이 0이면 Windows PC, Oracle A1, GitHub Actions 어디서든 그대로 돈다.

---

## 2. 저장소 구조

```
output-guard/
├── README.md
├── docs/
│   ├── PLAN.md                 # 이 문서 (아키텍처·계약·테스트)
│   └── ARCHITECTURE.md         # 구현 후 확정본(다이어그램·모듈 의존 그래프) — P6에서 분리
├── output_guard/
│   ├── __init__.py             # 공개 API (check, validate, crosscheck, contract_check)
│   ├── __main__.py             # python -m output_guard
│   ├── cli.py                  # argparse, 서브커맨드, 종료 코드
│   ├── errors.py               # Issue, Severity, Stage, OutputGuardError, 코드 상수
│   ├── codes.py                # 실패 코드 카탈로그(§10) + explain 문구
│   ├── jsonio.py               # 엄격 JSON 로드(중복 키·NaN·크기·Decimal)
│   ├── pointer.py              # JSON Pointer 구현 (RFC 6901)
│   ├── schemacompile.py        # 스키마 화이트리스트 검사·정규화·$ref 해석
│   ├── schema.py               # 1단 검증기 (키워드별 함수)
│   ├── korenum.py              # 한국어 수사·금액·퍼센트 파서 (§5.4)
│   ├── dates.py                # 날짜 파서 (§5.5)
│   ├── textnorm.py             # 정규화 + 오프셋 맵 + 토큰 경계 (§5.3)
│   ├── entities.py             # 고유명사/URL/식별자 매칭 (§5.6)
│   ├── claims.py               # claim 선언 로드·auto 추론
│   ├── crosscheck.py           # 2단 대조 엔진
│   ├── contract.py             # 3단 규칙 AST·평가기
│   ├── gate.py                 # 3단 조합·판정·fail-closed
│   └── report.py               # 사람용/JSON/Markdown 렌더
├── bin/
│   ├── output-guard            # POSIX sh 런처
│   └── output-guard.cmd        # Windows 런처 (python → py 폴백)
├── examples/
│   ├── invoice.schema.json
│   ├── quote.txt               # 원문(견적서 텍스트)
│   ├── invoice.json            # 정상 출력
│   ├── invoice.bad-amount.json
│   ├── invoice.bad-parts.json
│   ├── claims.json
│   └── contract.json
├── evals/
│   └── cases/                  # 동결 케이스 28개 (schema/input/source/claims/contract/options/expected)
│       └── FROZEN.json         # 케이스 해시 (변조 감시)
├── tests/                      # §11
└── reports/                    # selftest·자기 검사 결과
```

### 2.1 모듈 의존 방향 (역참조 금지)

```
cli ─► gate ─► schema
 │      │   ├─► crosscheck ─► claims ─► korenum, dates, entities
 │      │   └─► contract
 │      └─► report
 └─► jsonio, pointer, errors(코드 상수)
```

- `schema`/`crosscheck`/`contract`는 서로를 import하지 않는다. 세 단계는 `StageResult`(§7.1)만 주고받는다.
- `errors.py`는 아무것도 import하지 않는다(순환 방지).

---

## 3. 실행 흐름

```
                   ┌─ 1단 schema ────────────┐
입력 JSON ─────────┤   (형식·타입·제약)        ├─┐
  │                └──────────────────────────┘ │
  │                ┌─ 2단 crosscheck ─────────┐ │
원문 텍스트 ───────┤   정규화→토큰→claim 매칭    ├─┼─► gate.decide ─► Verdict ─► exit code
  │                └──────────────────────────┘ │        │
  │                ┌─ 3단 contract ───────────┐ │        └─► report (human/json/md)
  └────────────────┤   규칙 AST 평가           ├─┘
                   └──────────────────────────┘
```

- 세 단계는 **입력이 허용하는 한 모두 실행**한다(부분 실패 정보가 원인 파악에 필요). `--stop-on-first`면 1단 실패 시 멈춘다.
- 2단은 `--source`가 없고 `--no-crosscheck`도 아니면 **USAGE 오류로 차단**(`OG404`)한다. "원문 없이 통과"는 이 도구의 존재 이유를 지우는 일이다.
- 3단은 `--contract`가 없으면 `skipped`로 기록하고 판정에 영향 주지 않는다(단, `--require-contract`면 차단).
- 어떤 단계에서 **예외**가 나면 `OG501` ERROR + `decision=ERROR`, 종료 코드 50. **예외를 삼켜 PASS로 만들지 않는다.**

---

## 4. 1단 — JSON Schema subset 검증기

### 4.1 지원 키워드 (화이트리스트)

| 분류 | 키워드 | 처리 |
|---|---|---|
| 식별·주석 | `$schema`, `$id`, `title`, `description`, `default`, `examples`, `deprecated`, `readOnly`, `writeOnly`, `format`, `contentMediaType`, `contentEncoding` | **주석만** (검증 안 함). `format`은 `--format-check`일 때만 검사 |
| 참조 | `$defs`, `definitions`, `$ref` | 로컬 참조만 (`#/...`). 외부 URL 참조는 `OG141` |
| 타입 | `type` (문자열 또는 문자열 배열) | 강제 |
| 수 | `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf` | `Decimal`로 강제 |
| 문자열 | `minLength`, `maxLength` (유니코드 코드포인트), `pattern` (ECMA-262 근사) | 강제. **Gemini가 조용히 버리는 키워드** |
| 배열 | `items`(스키마), `prefixItems`, `minItems`, `maxItems`, `uniqueItems`, `contains`, `minContains`, `maxContains` | 강제 |
| 객체 | `properties`, `required`, `additionalProperties`(bool 또는 스키마), `patternProperties`, `propertyNames`, `minProperties`, `maxProperties`, `dependentRequired` | 강제 |
| 값 | `enum`, `const` | 강제 (깊은 동등성, §4.2) |
| 조합 | `allOf`, `anyOf`, `oneOf`, `not`, `if`/`then`/`else` | 강제 |

**그 밖의 모든 키워드는 미지원**이며 기본 동작은 `OG140` **차단**이다(`--ignore-unknown-keywords`로만 WARN). 이유: "스키마에 적었는데 아무도 안 보는" 상태가 이 도구가 없애려는 바로 그 사고다.

- `$schema` 값은 `draft-07`, `2019-09`, `2020-12`, `openapi-3.0`, `openapi-3.1`만 허용. 그 외는 `OG408` WARN(강제는 subset 기준으로 계속).
- draft-04 튜플형 `items: [..]`: `--legacy-tuple-items`가 없으면 `OG140`.
- OpenAPI `nullable`: 기본 `OG140`. `--compat openapi`면 `type`을 `[t, "null"]`로 읽는다.

### 4.2 값 모델 (타입 혼동 함정)

| 함정 | 규칙 |
|---|---|
| `bool`은 `int`의 서브클래스 | **`true`는 `integer`가 아니다.** 타입 판정은 `type(x) is bool`을 먼저 처리 |
| `1.0`은 `integer`가 아니다 | JSON Schema 초안 기준. `1.0` → `type` 오류 `OG101` (`--coerce-integer`로만 허용) |
| 부동소수 오차 | 입력 로드는 `json.loads(..., parse_float=Decimal, parse_int=int)`. `0.1+0.2` 비교는 전부 `Decimal` |
| 큰 정수 | Python int는 임의 정밀도 → 그대로 비교. |값| > 2^53이면 JSON 소비자(JS)와 다를 수 있어 `W1_BIG_INTEGER` |
| `NaN`/`Infinity` | 표준 JSON이 아니므로 `OG402`(입력 로드 실패). `allow_nan=False` |
| 중복 키 | `object_pairs_hook`로 탐지해 `OG126`. `{"a":1,"a":2}`는 통과시키지 않는다 |
| `enum`/`const` 깊은 동등성 | `1 == 1.0` **같다**, `true != 1`, `[] != {}`, 객체는 키 집합과 값 모두 비교 |
| 문자열 길이 | 코드포인트 수. `"👨‍👩‍👧"`(ZWJ 결합)은 5자로 계산됨을 문서화(`--length-mode codepoint|grapheme`로 후자는 근사 구현) |
| `pattern` | `re.search` + `re.ASCII` (ECMA `\d`가 ASCII 전용이므로). 앵커 없음. `$`가 끝 개행 앞에서 매치되는 Python 차이는 `--pattern-strict-end`로 보정(`$`→`\Z`) |

### 4.3 `$ref` 해석

- 지원: `#`, `#/$defs/Name`, `#/definitions/Name`, `#/properties/a/properties/b` (임의 JSON Pointer).
- 금지: `http(s)://...` (네트워크 없음), 파일 경로, `$dynamicRef`, `$recursiveRef` → `OG141`.
- **순환 참조**는 허용한다(트리 구조 데이터에 필요). 단 **깊이 예산**으로 끊는다: 스키마 깊이 ≤ 64, 총 노드 방문 ≤ 100,000 (`OG124`). 순환이 값 깊이와 만나면 값 쪽 예산이 먼저 걸린다.
- `$ref` 형제 키워드: 2020-12 기준 **형제를 함께 적용**한다(구현 단순화: `$ref`를 `allOf`처럼 취급). draft-07 의미와 차이는 문서화.

### 4.4 위치 표기

모든 오류는 **JSON Pointer**(`/items/2/unit_price`)와 **스키마 포인터**(`/properties/items/items/properties/unit_price/maximum`)를 함께 갖는다. 화면 표기만 `$.items[2].unit_price`로 바꾼다(`pointer.to_jsonpath`).

### 4.5 provider 감사 (`schema-audit`)

```
$ output-guard schema-audit --schema examples/invoice.schema.json --provider gemini
gemini 제약 감사 — invoice.schema.json
  강제됨        type, required, enum, minimum, maximum, items, minItems, maxItems, additionalProperties
  버려짐(위험)  minLength ×2  (/properties/vendor/name, /properties/memo)
               maxProperties ×1 (/properties/meta)
               uniqueItems ×1 (/properties/items)
  거부됨        patternProperties ×1 (스키마 복잡도 초과 위험)
  → 4개 제약이 API에서 조용히 사라집니다. 로컬 1단 검증을 반드시 함께 쓰세요.
```

표는 Gemini 구조화 출력 문서(2026-10 확인) 기준이며, 문서가 바뀌면 `codes.py`의 `PROVIDER_RULES` 상수만 고친다. 이 표는 **주장이 아니라 체크리스트**다: "내가 minLength를 적었다고 믿는" 상태를 눈에 보이게 만든다.

---

## 5. 2단 — 원문 대조

### 5.1 파이프라인

```
source(text|html|md)
  │ ① strip_markup (html: 태그 제거·엔티티 복원, md: 코드펜스 보존·표는 '|' 유지)
  ▼
raw ── ② normalize (NFKC, 공백/대시/따옴표/제로폭 정리) ──► norm + offset_map[]
  │
  ▼
③ tokenize: 숫자·날짜·통화·퍼센트·URL·이메일·식별자 후보를 **한 번의 스캔**으로 뽑아 TokenIndex 구성
   (longest-match 우선 · date/identifier/url/email이 덮은 구간의 내부 숫자는 number 토큰으로 재배출하지 않음 — §18.4)
  │
  ▼
④ claims: 문서에서 검사 대상 leaf를 뽑고(명시 선언 또는 auto), 각 claim을 기대값으로 변환
  │
  ▼
⑤ match: claim ─ TokenIndex → MatchResult(pass|warn|fail, 근거 토큰, 원문 스니펫)
  │
  ▼
StageResult(2단)
```

**핵심**: 원문을 claim마다 다시 훑지 않는다. **한 번 토큰화한 인덱스를 재사용**한다(복잡도 O(N + M), N=원문 길이, M=claim 수). 이 구조가 ReDoS와 O(N·M) 폭발을 동시에 막는다.

**여러 원문**: `--source`는 반복 지정할 수 있다(예: 견적서 본문 + 메일 서명). 소스마다 별도 인덱스를 만들고 claim은 **아무 소스에서든 한 번 매치되면 통과**한다. 근거에는 `source` 이름(파일명)과 그 파일 안의 오프셋을 함께 남긴다.

**인코딩**: 한국 문서는 UTF-8이 아닌 경우가 흔하다(CP949/EUC-KR, 엑셀 내보내기). `--encoding auto|utf-8|utf-8-sig|cp949|euc-kr`(기본 `auto`: BOM → UTF-8 → CP949 순 시도, 실패 시 `OG401`). `auto`로 읽었을 때는 리포트에 실제 사용 인코딩을 기록한다.

### 5.2 Claim 선언

명시 선언(권장)은 `--claims claims.json`:

```json
{
  "version": 1,
  "claims": [
    {"pointer": "/vendor/name",      "kind": "entity"},
    {"pointer": "/issued_on",        "kind": "date"},
    {"pointer": "/total",            "kind": "amount", "currency": "KRW"},
    {"pointer": "/vat",              "kind": "amount", "currency": "KRW", "optional": true},
    {"pointer": "/items[*]/name",    "kind": "entity", "multi": true},
    {"pointer": "/items[*]/unit_price", "kind": "amount", "currency": "KRW", "multi": true},
    {"pointer": "/items[*]/qty",     "kind": "count"},
    {"pointer": "/contact/url",      "kind": "url", "match": "host_path"},
    {"pointer": "/memo",             "kind": "prose", "skip": true}
  ]
}
```

- `pointer`는 JSON Pointer에 배열 와일드카드 `*`만 추가한 부분집합(`/items[*]/amount`, `/a/*/b`). 그 외 확장 문법은 `OG313`.
- `kind`: `amount` | `number` | `percent` | `date` | `entity` | `url` | `email` | `identifier` | `count` | `prose`.
- `currency`: `KRW|USD|EUR|JPY|CNY|GBP|CHF`. 선언과 원문 통화가 다르면 `OG203`.
- `optional: true` — 값이 `null`이면 검사 생략(선언한 필드가 문서에 없으면 `OG212` 선언 오류로 ERROR).
- `multi: true` — 와일드카드로 여러 값을 각각 검사. 기본 `false`(와일드카드인데 `multi`가 없으면 `OG312` 설정 오류).
- `match`: `url`의 매칭 강도 `exact|host_path|host`(기본 `host_path`), `entity`의 `josa` 옵션.
- 스키마에 `x-og` 확장으로도 같은 선언을 붙일 수 있다: `{"type":"string","x-og":{"kind":"date"}}`. 우선순위는 **claims 파일 > `x-og`**.

**auto 모드**(`--claims auto`, claims 파일이 없을 때 기본):
- 숫자형 leaf → `number` (정수·소수, `minimum`/`maximum`에 `x-og.currency`가 있으면 `amount`).
- 문자열 leaf 중 ① 날짜로 파싱되는 것 → `date` ② URL/이메일 형태 → `url`/`email` ③ 60자 초과 = 산문 → **검사 제외**(`I2_PROSE_SKIPPED`) ④ 그 외 2자 이상 → `entity`.
- auto는 편의 기능이다. `--require-claims`로 끌 수 있고, 파이프라인(§16)은 명시 선언을 쓴다.

### 5.3 정규화와 오프셋 맵

| 단계 | 규칙 | 이유 |
|---|---|---|
| 마크업 제거 | `<br>`→개행, `<td>`→`\t`, 나머지 태그 제거, HTML 엔티티 복원(`&amp;`→`&`) | 이메일·게시글 원문 |
| NFKC | 전각 `１２３`→`123`, `㈜`→`(주)`, `㎡`→`m2` | 표기 변형 흡수 |
| 공백 | NBSP/EN SPACE→` `, 연속 공백→1, ZWSP/ZWJ(ZWNJ 제외)→삭제 | 조용한 불일치 제거 |
| 대시·따옴표 | `– — ― ~ ∼`→`-`, `“”„`→`"`, `''`→`'` | quote vs code |
| 숫자 구분자 | `·`(가운데점)은 **숫자 사이일 때만** 쉼표로 취급(`1·000`→`1,000`) | 한국 문서의 천단위 표기 |
| 날짜 구분자 | `.`/`/`/`-`/`년월일` 유지(파서가 처리) | 날짜 파서 입력 보존 |

**오프셋 맵 [v2]**: `textnorm.normalize()`는 **단계마다 누적 오프셋 맵**을 갱신한다(`norm_to_raw[i] = raw_index` + 끝 센티널). 마크업 제거·NFKC·공백 축약·제로폭 삭제·대시 치환·`·`→`,`가 모두 길이를 바꾸므로 마지막 단계에서 한 번 만든 맵은 어긋난다. 모든 근거 스니펫은 **원문(raw) 기준 오프셋**으로 보고하고, `norm.span(a,b)`가 raw 구간을 돌려준다. `test_evidence_span.py`가 raw를 그 구간으로 잘라 evidence.token과 일치함을 강제한다. 정규화는 **source와 claim 값 양쪽**에 같은 함수(`textnorm.normalize_for_match`)를 적용한다(M8).

### 5.4 한국어 금액 파서 (`korenum.py`)

#### 5.4.1 문법

```
amt      := sign? body qual*
sign     := '-' | '−' | '△' | '▲' | '마이너스' | '(' amt ')'      # 괄호 = 회계식 음수
body     := (sino | digits) ( '.' digits )? scale* cur? pct?
sino     := [일이삼사오육칠팔구십백천만억조]+
digits   := [0-9]+ ( ',' [0-9]{3} )*          # 콤마 규칙 위반은 W2_COMMAS_MALFORMED 후 제거
scale    := 천|백|십|만|억|조                        # 자릿값
cur      := 원|₩|KRW|달러|$|USD|엔|¥|JPY|유로|€|EUR|위안|CNY|파운드|GBP|프랑|CHF
pct      := %|퍼센트|프로|%p
qual     := 약|대략|거의|내외|가량|정도|전후|이상|이하|초과|미만|최소|최저|최대|최고|반올림|수준
range    := amt ('~'|'-'|'에서') amt
```

**범위 판정 우선순위**: `-`는 음수 부호와 겹친다. `A-B`를 범위로 볼 조건은 **양쪽이 수(또는 수+통화)이고, 앞 토큰이 수로 끝나며, 뒤가 수로 시작**할 때뿐이다. `3-5%`는 범위(3~5%), `-5%`는 음수, `3-`(목록 기호)는 음수 아님 → 토큰화 단계에서 목록 기호를 먼저 제거한다.

#### 5.4.2 계산 알고리즘 (두 단 누산기)

`만/억/조`는 **구간 경계**, `천/백/십`은 **자릿값**이다. 이걸 구분하지 않으면 `3억5천만`이 3.5억이 아니라 8억이 되거나 3,500만이 된다.

```
total = 0; acc = 0; digit = None
for tok in tokens:
    if tok is 수:        digit = tok.value
    elif tok in (천,백,십): acc += (digit if digit is not None else 1) * SMALL[tok]; digit = None
    elif tok in (만,억,조):
        base = acc + (digit if digit is not None else (1 if acc == 0 else 0))
        total += base * BIG[tok]; acc = 0; digit = None
    else: break
value = total + acc + (digit or 0)
```

검증 예:

| 원문 표기 | 결과 | 비고 |
|---|---:|---|
| `1,200만3천` | 12,003,000 | 구간+자릿값 혼합 |
| `3억 5천만` | 350,000,000 | 공백 허용 |
| `삼억오천만` | 350,000,000 | 한글 수사 |
| `2조 3,456억 7,890만` | 2,345,678,900,000 | 3단 구간 |
| `천만` | 10,000,000 | 수 없이 시작하는 자릿값 |
| `1.5만` | 15,000 | 소수 × 배수 |
| `5천만원` | 50,000,000 | 통화 붙임 |
| `삼천5백만` | 35,000,000 | 한글+아라비아 혼용 |
| `일억이천` | 100,002,000 | 뒤에 `만`이 없으면 그대로 더함 |
| `(1,000)` | -1,000 | 회계식 음수 |
| `△250` | -250 | 증감 표기 |

#### 5.4.3 반드시 막아야 할 함정

| 함정 | 규칙 | 코드 |
|---|---|---|
| **배수 무시** — JSON `100` vs 원문 `100만원` | 토큰 값이 1,000,000이므로 불일치. 같은 가수(mantissa)에 배수만 다른 토큰이 있으면 원인을 짚어준다 | `OG204` |
| **부분일치** — `3`이 `13`·`3.5`·`30`에 매치 | 숫자 경계 검사: 앞뒤가 숫자/`.`/`,`면 토큰 아님 | (매칭 단계) |
| **콤마 오용** — `1,00` | `W2_COMMAS_MALFORMED` + 콤마 제거 후 비교 | `W2_...` |
| **소수 정밀도** — `0.1+0.2` | 전부 `Decimal`. 허용오차 기본 0, `--amount-tolerance` 명시 시에만 | `OG202` |
| **반올림 위장** — 원문 `1,234,567` vs JSON `1235000` | 기본 불일치. `--rounding half-up --precision 3`일 때만 통과 + `W2_ROUNDED` | `OG202` |
| **통화 혼동** — `$100` vs `100원` | 통화 토큰 비교 | `OG203` |
| **부호** — `3억원 감소` vs `+3억` | 부정/방향 문맥 창(±12자) 검사 | `OG205` |
| **범위 표기** — `5천만~6천만원` | 양 끝점 매치 시 통과+WARN, 내부 값은 `--range-policy` | `W2_RANGE_ENDPOINT` |
| **근사 한정어** — 원문 `약 3만원` vs JSON `30000` | 통과하되 `W2_QUALIFIER_LOST` | `W2_...` |
| **전각·아라비아 숫자** — `１００` | NFKC로 흡수 | — |
| **금액 아닌 숫자** — 수량 `3개` vs 금액 claim | claim kind가 다르면 후보에서 제외 | — |
| **중복 토큰** — 같은 금액이 여러 번 | 첫 매치를 근거로 쓰고 `W2_MULTIPLE_MATCHES` | `W2_...` |
| **0 표기** — `0원`, `-`, `없음` | `0`은 정상 값. `-`/`없음`은 값 부재 → claim이 필수면 `OG213` | `OG213` |

### 5.5 날짜 파서 (`dates.py`)

| 형식 | 예 | 해석 |
|---|---|---|
| ISO | `2026-12-05`, `2026-12-05T09:00:00+09:00`, `2026-12-05 09:00` | 연·월·일(+시각) |
| 구분자 변형 | `2026.12.05`, `2026/12/05`, `2026_12_05` | 동일 |
| 한국어 | `2026년 12월 5일`, `2026년 12월 5일 (금)`, `12월 5일` | 연 생략 시 `W2_DATE_YEAR_OMITTED` |
| 축약 | `12/5`, `12.5`, `12-5` | 월/일로 해석(`--date-order mdy`면 미국식) |
| 2자리 연 | `26.12.05` | `--century-pivot 70` 기준 + `W2_TWO_DIGIT_YEAR` |
| 상대 | `오늘`, `내일`, `모레`, `어제`, `이번 주 금요일` | `--now` 기준으로 해석(테스트 결정성) |
| 기간 | `2026-12-05 ~ 2026-12-07`, `12월 5일부터 7일까지` | 양 끝점 |
| 부분 | `2026년 12월`, `2026년 3분기`, `2026년 상반기` | 입도(granularity) 낮음 |
| 시각 | `오후 3시 30분`, `15:30`, `오전 9시` | 분 단위까지 비교 |

**비교 규칙**: claim의 날짜와 토큰 날짜를 `(y, m, d, hh, mm)`로 정규화하고 **요청 입도**로 비교한다(`--date-granularity day|minute|month`, 기본 `day`). claim이 `2026-12-05`이고 원문이 `2026년 12월 5일 (금)`이면 통과. 원문이 `2026-12`뿐이면 `day` 입도에서는 **불일치**(월만 맞음 → `OG207` 힌트 "월 단위만 일치").

- **모호성**: `01/02/2026` 같은 3분절은 `--date-order`가 없으면 `OG208`. 추측해서 통과시키지 않는다.
- **요일 검증**: 원문에 `(금)`이 있으면 실제 요일과 대조, 틀리면 `OG207`(`--check-weekday`).
- **시간대 [v2]**: `Asia/Seoul`은 1988년 이후 DST가 없으므로 **고정 오프셋 `timezone(timedelta(hours=9))`로 계산**한다. `zoneinfo`는 optional import이며 없어도 동작한다(Windows에는 IANA DB가 없고, `tzdata` PyPI 패키지는 "외부 패키지 0" 계약 위반). `--tz`는 ① `Z`/`+HH:MM`/`+HHMM` 오프셋 ② 내장 표(`Asia/Seoul`, `UTC`, `JST`, `America/New_York`, `Europe/London`, `Asia/Tokyo`)만 받고, 그 밖의 IANA 이름은 **`OG407`로 명시 거부**한다(조용히 UTC로 떨어뜨리지 않는다). 오프셋이 다르면 같은 순간인지 비교(`W2_TZ_DIFFERS`).

### 5.6 고유명사·URL·식별자 (`entities.py`)

- **정규화**: NFKC → casefold(ASCII만) → 공백 축약 → 중점류(`·ㆍ・`) 통일 → 법인 접두/접미 분리(`(주)`, `㈜`, `주식회사`) → 인용부호 제거.
- **조사 처리(한국어 고유명사 함정)**: 원문 `삼성전자가`에서 `삼성전자`를 찾아야 한다. 토큰 단위로 자르고, 후보 뒤에 붙은 잔여 문자열이 **조사 집합에 속할 때만** 제거한다.

```
JOSA = {은,는,이,가,을,를,에,에서,에게,께,의,로,으로,와,과,도,만,보다,부터,까지,
        처럼,라고,라는,이라,라고는,에서는,으로는,이나,나,랑,이랑,하고,께서}
```

  - `삼성전자우` — 잔여 `우`는 조사가 아님 → **불일치**(부분일치 방지).
  - `삼성전자가` — `가` 제거 → 일치.
  - `부산에서` — `에서` 제거 → 일치. 단 `부산광역시`와는 불일치(다른 접미).

- **경계 규칙**: 한글은 `\b`가 없으므로 **토큰 경계 = 공백/문장부호/숫자 전환**으로 정의한다. 영문·숫자 혼합 이름은 앞뒤가 영숫자면 경계 아님.
- **URL**: 스킴 소문자화, `www.` 제거, 기본 포트 제거, 끝 `/` 제거, 쿼리 순서 무시(`host_path` 모드), `http`↔`https`는 `W2_URL_SCHEME`.
- **식별자**(`A-1024`, `INV-2026-001`, `#1234`): 대소문자 구분 기본. 하이픈/언더스코어 정규화 옵션.
- **이메일**: 로컬파트 대소문자 구분(스펙), 도메인만 소문자화.
- **최소 길이**: entity 2자 미만은 후보에서 제외(auto 모드). 한 글자 회사명(`네이버`는 3자) 문제 방지.

### 5.7 부정·방향 문맥 (함정 방어)

원문 `매출이 3억원 감소했습니다`와 JSON `{"sales": 300000000, "trend": "up"}`은 **숫자는 맞고 의미는 반대**다.

- claim 주변 **±12자 창**(`--negation-window`)에서 `않|없|미|불|비|아니|못|제외|반대|하락|감소|부족|미달|초과|이하|미만`을 찾는다.
- 숫자 claim에 부정/방향어가 붙어 있으면: 방향 필드가 문서에 있으면 **대조**(`OG205`), 없으면 `W2_NEGATION_CONTEXT`.
- 조사 `은/는`이 붙은 대조 구문(`A는 3억, B는 2억`)에서 claim의 엔티티가 가까운 쪽인지 확인: 엔티티 claim이 함께 선언돼 있으면 **같은 문장(마침표·줄바꿈 경계) 안의 거리**로 판정. 애매하면 `W2_CONTEXT_AMBIGUOUS`.

### 5.8 판정식

| 상황 | 판정 |
|---|---|
| claim kind별 토큰이 정확히 일치 | pass |
| 일치하지만 **귀속·단위·연도·한정을 확정할 수 없음** (연도 생략·2자리 연·범위 끝점·한정어·부정 문맥·문맥 귀속·URL 스킴·시간대·퍼센트 스케일) | **review** (`decision=REVIEW`, exit 11, **자동 등록 금지**, 사람 확인 큐) [v2] |
| 일치하지만 반올림·콤마 표기 이상 (명시 옵션으로 허용) | warn (`--fail-on warn`이면 차단) |
| 가수는 같고 배수/통화/부호가 다름 | fail + 원인 코드 |
| 후보 토큰 0개 | fail (`OG201`/`OG206`/`OG209`) |
| claim 값이 `null`인데 `required`(기본) | fail `OG213` |
| 원문이 비었음 | fail `OG213` (전 claim) |
| 검사한 claim 0건 | `W2_NOTHING_CHECKED` (+`--strict` 차단) |

### 5.9 성능·ReDoS 규칙

- 원문 크기 상한 `--max-source-bytes 5_000_000` (`OG406`).
- 토큰화는 **단일 패스**, 정규식은 모듈 로드 시 1회 컴파일. 패턴마다 `(a+)+` 같은 **중첩 수량자 금지**를 코드 리뷰 규칙과 `tests/test_patterns_safe.py`로 강제(자체 패턴 목록을 스캔).
- 사용자 제공 `pattern`(스키마)은 ① 길이 ≤ 500자 ② 문자열 값에만 적용 ③ 적용 대상 문자열 길이 ≤ 10,000자(`--max-pattern-input`). 초과 시 `OG106`이 아니라 **`OG406` ERROR로 차단**(건너뛰지 않는다) [v2].
- **[v2] `pattern_is_safe(p) -> (bool, reason)`** 정적 검사(§18.3): 중첩 수량자(`(x+)+`, `(x*)*`, `(x+)*`, `(x|xx)*`), 역참조(`\1`), 3단 이상 그룹 중첩, `{n,}` 대형 반복 + 내부 수량자, `\p{...}`(v1 미지원)를 **스키마 단계에서 `OG141`로 거부**한다(값마다 매칭 시도하지 않는다). Python `re`에는 타임아웃이 없고 C 매칭 중에는 `SIGALRM`도 돌지 않으므로, 실행 전 정적 거부가 유일한 실효 방어다. 우회는 `--allow-risky-pattern`(명시) + `--max-pattern-input` 1,000 이하 강제.
- 목표: 1MB 한국어 원문 + claim 50개에서 **2초 이내**(§11 성능 테스트).

---

## 6. 3단 — 비즈니스 계약 (`contract.py`)

### 6.1 파일 규격

```json
{
  "version": 1,
  "fail_closed": true,
  "defaults": {"missing": "error", "tolerance": "0"},
  "rules": [ ... ]
}
```

- `fail_closed: false`는 명시적으로만 허용하고, 그때도 리포트에 `W3_NOT_FAIL_CLOSED`를 남긴다.
- 각 규칙은 `id`(필수, 유일), `type`, `severity`(`error|warn`, 기본 `error`), `message`(선택).
- `id` 중복 → `OG312`.

### 6.2 경로 표현식

JSON Pointer + 와일드카드 `*` + 배열 전체 `[*]`. 예: `/items[*]/amount`, `/meta/*/value`.
- 해석 결과 0건: 기본 **ERROR**(`OG309`) — "검사했는데 대상이 없어서 통과"를 막는다. `"allow_missing": true`면 경고만.
- 해석 결과 다건: 규칙 타입에 따라 집합으로 처리(합계·유일성).

### 6.3 규칙 타입 (v1)

| type | 의미 | 필드 | 실패 코드 |
|---|---|---|---|
| `sum` | 항목 합 = 목표값 | `sum_of`(경로/경로배열, `+`/`-` 결합), `equals`, `tolerance`, `scale` | `OG301` |
| `percent_total` | 구성비 합 = 100 | `parts`, `tolerance`(기본 0.1) | `OG310` |
| `date_order` | 시작 ≤ 종료 | `start`, `end`, `allow_equal`(기본 true) | `OG302` |
| `range` | 값 범위(업무 상한) | `path`, `min`, `max`, `inclusive` | `OG307` |
| `unique` | 값 유일 | `path`, `key`(객체 배열일 때 비교 키) | `OG305` |
| `required_non_empty` | `null`/`""`/`[]`/`{}` 금지 | `paths` | `OG304` |
| `forbidden_terms` | 금지어 | `terms`, `paths`, `case_insensitive`, `token_boundary` | `OG303` |
| `field_policy` | `null`·빈 문자열·0 구분 | `path`, `null_policy`: `error|allow|empty_string`, `zero_policy` | `OG304` |
| `implies` | 조건 → 결론 | `if`, `then` (조건 AST) | `OG306` |
| `currency_consistency` | 통화 단일 | `path`, `expected` | `OG311` |
| `equals_field` | 두 필드 동일 | `left`, `right`, `normalize` | `OG301`(변형 코드) |

예시:

```json
{"id":"parts_sum","type":"sum","sum_of":"/items[*]/amount","equals":"/total","tolerance":"0"}
{"id":"date_order","type":"date_order","start":"/start_date","end":"/end_date"}
{"id":"no_guarantee","type":"forbidden_terms","terms":["100% 보장","무조건","최저가"],
 "paths":["/description","/items[*]/name"],"token_boundary":true}
{"id":"vat_rule","type":"implies",
 "if":{"path":"/vat_included","op":"eq","value":false},
 "then":{"path":"/vat_amount","op":"gt","value":0}}
```

### 6.4 조건 AST (eval 없음)

```
cond := {"path": P, "op": OP, "value": V} | {"all": [cond...]} | {"any": [cond...]} | {"not": cond}
OP   := eq|ne|gt|ge|lt|le|in|not_in|matches|exists|is_null|is_empty|len_ge|len_le
```

- 값 비교는 `Decimal` 우선(숫자형), 문자열은 정규화 옵션.
- `value`에 경로를 쓰려면 `{"path":"/a","op":"eq","path2":"/b"}` 형태만 허용(문자열 보간 금지 — 인젝션·오타 차단).

### 6.5 fail-closed 규칙

| 상황 | 동작 |
|---|---|
| 미지원 `type` | `OG308` ERROR (건너뛰지 않음) |
| 규칙의 `path` 0건 | `OG309` ERROR (`allow_missing` 예외) |
| 규칙 파일 문법 오류 | `OG312` ERROR |
| 규칙 0개 | `W3_NO_RULES` (strict면 차단) |
| 규칙 평가 중 예외 | `OG501` ERROR |
| `severity:"warn"` | 판정에는 `fail_on` 정책 적용 |

---

## 7. 게이트·판정·종료 코드

### 7.1 자료 구조

```python
class Severity(str, Enum): ERROR = "error"; REVIEW = "review"; WARN = "warn"; INFO = "info"
class Stage(str, Enum):   SCHEMA = "schema"; VALUES = "values"; CONTRACT = "contract"

@dataclass(frozen=True)
class Issue:
    code: str                 # "OG204"
    stage: Stage
    severity: Severity
    pointer: str              # "/items/0/amount" (없으면 "")
    schema_pointer: str       # ""
    message: str              # 한국어, 한 줄
    rule_id: str              # 3단만
    evidence: dict            # {"token":"100만원","span":[12,18],"expected":"100","found":"1000000"}
    hint: str                 # 다음에 뭘 하면 되는지

@dataclass
class StageResult:
    stage: Stage
    status: Literal["pass","warn","review","fail","skipped","error"]   # review 필수 (v2 A3)
    issues: list[Issue]
    stats: dict               # {"nodes": 42, "claims": 7, "matched": 6, ...}

@dataclass
class Verdict:
    decision: Literal["PASS","REVIEW","BLOCKED","ERROR"]   # 4값 [v2]
    exit_code: int
    stages: dict[Stage, StageResult]
    blocked_by: list[str]     # ["values"]
    review: dict              # {"required": bool, "reasons": [code...]} [v2]
    stats: dict
```

### 7.2 판정식

```
if any stage.status == "error":                  decision = ERROR,   exit 50
elif schema stage has OG140/141/142/143:        decision = BLOCKED, exit 30   # [v2] M3
elif schema stage.status == "fail":             decision = BLOCKED, exit 20
elif values/contract stage.status == "fail":    decision = BLOCKED, exit 10
elif any stage.status == "review":              decision = REVIEW,  exit 11   # [v2] C1
elif fail_on == "warn" and any warn:            decision = BLOCKED, exit 10
else:                                          decision = PASS,    exit 0
```

종료 코드 우선순위(여러 단계 동시 실패): `50 > 40(USAGE) > 30 > 20 > 10 > 11(REVIEW)`. USAGE(40)는 단계 평가 전 `OutputGuardError`로 발생한다. **REVIEW는 0이 아니고, `review.reasons`로 큐 라우팅이 가능하다.** [v2]

### 7.3 종료 코드

| 코드 | 이름 | 의미 |
|---:|---|---|
| 0 | PASS | 세 단계 모두 통과 |
| 10 | BLOCKED_CONTENT | 2단(값) 또는 3단(계약) 실패 — **자동 등록·렌더 금지** |
| 11 | REVIEW | 형식은 통과, 값은 원문과 일치하나 **귀속·단위·연도·한정을 확정할 수 없음** — 자동 등록 금지, **사람 확인 큐** [v2] |
| 20 | BLOCKED_FORMAT | 1단(형식) 실패 |
| 30 | BLOCKED_SCHEMA | 스키마를 강제할 수 없음(미지원 키워드·깨진 스키마) |
| 40 | USAGE | 인자/파일/JSON 파싱 오류 — 검사 자체를 못 함 |
| 50 | INTERNAL | 도구 내부 예외 — **절대 PASS로 바꾸지 않는다** |

CI에서 `0`만 초록으로 두면 되고, `10`과 `20`은 "모델 재시도"와 "코드/스키마 수정"으로 처방이 다르므로 분리한다.

---

## 8. CLI 규격

```
output-guard check     --schema S --input I [--source T] [--claims C] [--contract K] ...
output-guard validate  --schema S --input I
output-guard crosscheck --source T [--input I] [--claims C]
output-guard contract  --contract K --input I
output-guard schema-audit --schema S [--provider gemini|openai|none]
output-guard explain CODE
output-guard selftest  [--frozen evals/FROZEN.json --json out]
output-guard version
```

`--config output-guard.json`으로 자주 쓰는 조합을 묶을 수 있다(CLI 인자가 항상 우선).

### 8.1 `check` 플래그

| 플래그 | 기본 | 설명 |
|---|---|---|
| `--schema PATH` | 필수 | 스키마 |
| `--input PATH` 또는 `-` | 필수 | 검사할 JSON (stdin 지원) |
| `--source PATH` | 2단 필수 | 원문 텍스트/HTML/MD. **반복 지정 가능**(모든 소스 중 한 곳에서 매치되면 통과) |
| `--encoding auto\|utf-8\|utf-8-sig\|cp949\|euc-kr` | `auto` | 원문·입력 파일 읽기 인코딩 |
| `--source-format text\|html\|markdown` | `text` | 마크업 처리 |
| `--claims PATH\|auto\|none` | `check`: 없음(=필수) / `crosscheck`: `auto` | claim 선언. `check` 기본은 **`--require-claims`** — 선언이 없으면 `OG404` USAGE 오류 [v2] M7 |
| `--contract PATH` | 없음 | 3단 규칙 |
| `--strict` | off | `--fail-on warn` + `--require-claims` + `--range-policy endpoint` |
| `--fail-on warn\|error` | `error` | 차단 기준. **REVIEW는 이 플래그로 우회할 수 없다**(REVIEW를 끄는 플래그를 만들면 C1이 되돌아간다) [v2] |
| `--no-crosscheck` / `--no-contract` | off | 단계 생략(리포트에 `skipped`). `--no-crosscheck`만 쓰면 `decision=REVIEW`(exit 11)이며, `check`에서 쓰려면 **`--allow-incomplete`를 함께** 요구한다(이중 잠금) [v2] C2 |
| `--allow-incomplete` | off | `--no-crosscheck`와 함께 쓸 때만 유효 |
| `--no-timestamp` | off | 리포트 `generated_at`/`duration_ms` 생략(결정성 테스트) [v2] B11 |
| `--allow-risky-pattern` | off | 위험 `pattern` 정적 거부를 명시 해제(`--max-pattern-input` ≤ 1000 강제) [v2] C3 |
| `--max-pattern-input 10000` | 10000 | 사용자 `pattern` 적용 대상 문자열 상한 |
| `--ignore-unknown-keywords` | off | 미지원 스키마 키워드를 WARN으로(`--lenient`와 동등) |
| `--require-contract` | off | 규칙 없으면 차단 |
| `--stop-on-first` | off | 1단 실패 시 중단 |
| `--format table\|json` | `table` | 콘솔 출력 |
| `--json PATH` / `--markdown PATH` | — | 리포트 저장 |
| `--max-issues 200` | 200 | 상한 초과 시 `OG406` |
| `--now 2026-12-05T09:00:00+09:00` | 시스템 시각 | 상대 날짜 기준 |
| `--tz Asia/Seoul` | `Asia/Seoul` | 오프셋 없는 시각 해석 |
| `--amount-tolerance 0` | 0 | 금액 허용오차 |
| `--rounding none\|half-up\|half-even` | none | 반올림 허용 |
| `--date-granularity day\|minute\|month` | day | 날짜 비교 입도 |
| `--range-policy endpoint\|within\|reject` | endpoint | 범위 표기 처리 |
| `--negation-window 12` | 12 | 부정 문맥 창 |
| `--lenient` | off | 미지원 키워드·규칙을 WARN으로 |
| `--compat none\|openapi` | none | `nullable` 등 호환 |

### 8.2 콘솔 출력 (정상·차단)

```
$ output-guard check --schema examples/invoice.schema.json \
    --input examples/invoice.json --source examples/quote.txt \
    --claims examples/claims.json --contract examples/contract.json

output-guard 1.0.0   schema:invoice.schema.json  input:invoice.json  source:quote.txt
  format    PASS   18 nodes, 0 errors
  values    BLOCK  7 claims, 6 matched, 1 failed
            OG204  $/total  원문에 100만원(=1,000,000)만 있고 100은 없음
                   evidence: "총액 100만원" (12–19)   expected=100 found=1000000
                   hint: 배수(만/억)를 반영했는지 확인하세요
  contract  BLOCK  3 rules, 1 failed
            OG301  rule=parts_sum  항목 합 900,000 ≠ total 1,000,000
  verdict   BLOCKED   exit=10
```

`--format json`이면 위와 같은 정보가 §8.3 스키마로 나온다.

### 8.3 JSON 리포트 스키마 (안정 계약)

```json
{
  "tool": "output-guard",
  "version": "1.0.0",
  "generated_at": "2026-12-05T01:54:25+09:00",
  "decision": "BLOCKED",
  "exit_code": 10,
  "blocked_by": ["values", "contract"],
  "review": {"required": false, "reasons": []},
  "inputs": {
    "schema": {"path": "examples/invoice.schema.json", "sha256": "…", "bytes": 812},
    "input":  {"path": "examples/invoice.json", "sha256": "…", "bytes": 210},
    "sources": [{"path": "examples/quote.txt", "sha256": "…", "bytes": 380, "encoding": "utf-8"}]
  },
  "options": {"fail_on": "error", "strict": false, "date_granularity": "day"},
  "claims_source": "file",
  "stats": {"duration_ms": 41, "source_bytes": 380, "tokens": 57, "prose_skipped": 0},
  "stages": {
    "schema":   {"status": "pass",  "issues": [], "stats": {"nodes": 18}},
    "values":   {"status": "fail",  "issues": [ { "code": "OG204", "severity": "error",
                  "pointer": "/total", "message": "…", "evidence": {"token": "100만원",
                  "span": [12, 19], "expected": "100", "found": "1000000"}, "hint": "…" } ],
                  "stats": {"claims": 7, "matched": 6, "failed": 1}},
    "contract": {"status": "fail",  "issues": [ … ], "stats": {"rules": 3, "failed": 1}}
  },
  "stats": {"duration_ms": 41, "source_bytes": 380, "tokens": 57}
}
```

- `issues`는 **결정적 정렬**: (stage 순서, severity, pointer, code).
- 필드 추가는 가능, 삭제·의미 변경은 v2에서만.

### 8.4 Markdown 리포트

`--markdown`은 위 JSON에서 생성: 요약표(단계·상태·건수) → 실패 목록(코드·경로·근거 스니펫) → 입력 해시. 파이프라인 로그에 붙이는 용도.

---

## 9. 라이브러리 API

```python
from decimal import Decimal
from output_guard import (
    check, validate, crosscheck, contract_check,
    CheckRequest, Verdict, Issue, Claim, Contract, OutputGuardError,
)

# 통합 게이트 — 파일 없이 객체로
verdict: Verdict = check(CheckRequest(
    schema={...},                 # dict | str(JSON) | Path
    document={...},
    source_text="총액 100만원 …",
    claims=[Claim(pointer="/total", kind="amount", currency="KRW")],
    contract={"version": 1, "rules": [...]},
    options={"fail_on": "error", "now": "2026-12-05T09:00:00+09:00"},
))
if not verdict.ok:            # decision == "PASS"
    for i in verdict.issues:  # 평탄화된 Issue 목록
        print(i.code, i.pointer, i.message)

# 1단만
issues: list[Issue] = validate(document={...}, schema={...})

# 2단만
claims = infer_claims(document, schema)          # auto 모드와 동일 규칙
result = crosscheck(document={...}, claims=claims, source_text="…")

# 3단만
result = contract_check(document={...}, contract={...})
```

시그니처 고정:

```python
def check(req: CheckRequest) -> Verdict
def validate(*, document, schema, options: dict | None = None) -> list[Issue]
def crosscheck(*, document, claims: Sequence[Claim] | str, source_text: str,
               options: dict | None = None) -> StageResult
def contract_check(*, document, contract: Contract | Mapping, options=None) -> StageResult
def compile_schema(schema, *, options=None) -> CompiledSchema          # OG141 시 예외
def parse_amount(text: str) -> list[Amount]                            # 범위면 2개
def parse_date(text: str, *, now: datetime) -> DateValue
def infer_claims(document, schema=None) -> list[Claim]
def explain(code: str) -> dict    # {"code","stage","title","why","fix"}
```

예외: `OutputGuardError(code, message, detail)` — CLI가 `OG4xx`로 매핑. **라이브러리 API는 검사 실패를 예외로 던지지 않는다**(리포트로 돌려준다). 예외는 "검사 불가"일 때만.

---

## 10. 실패 코드 카탈로그

`codes.py`에 상수 + 한국어 설명 + 처방. `output-guard explain OG204`로 조회.

### 10.1 1단 (형식·스키마)

| 코드 | 의미 |
|---|---|
| `OG101` | 타입 불일치 (`true`↔`integer`, `1.0`↔`integer` 포함) |
| `OG102` | 필수 키 누락 |
| `OG103` | `additionalProperties:false` 위반 |
| `OG104` | `enum` 위반 |
| `OG105` | `const` 위반 |
| `OG106` | `pattern` 불일치 |
| `OG107` / `OG108` | `minLength` / `maxLength` 위반 (**Gemini가 버리는 제약**) |
| `OG109` / `OG110` | `minimum` / `maximum` 위반 |
| `OG111` | `exclusiveMinimum`/`exclusiveMaximum` 위반 |
| `OG112` | `multipleOf` 위반 |
| `OG113` / `OG114` | `minItems` / `maxItems` 위반 |
| `OG115` | `uniqueItems` 위반 (**Gemini가 버리는 제약**) |
| `OG116` | `contains`/`minContains`/`maxContains` 위반 (**Gemini가 버리는 제약**) |
| `OG117` / `OG118` | `minProperties` / `maxProperties` (**Gemini가 버리는 제약**) |
| `OG119` | `dependentRequired` 위반 |
| `OG120` | `propertyNames`/`patternProperties` 위반 |
| `OG121` | `allOf`/`anyOf`/`oneOf`/`not`/`if-then-else` 실패 |
| `OG122` | `$ref` 대상 없음 |
| `OG123` | 참조 깊이·노드 예산 초과 |
| `OG124` | 값 깊이·노드 예산 초과 (`RecursionError` 포함) |
| `OG125` | 유한하지 않은 수(`NaN`/`Infinity`/`1e400`) |
| `OG126` | 중복 키 |
| `OG127` | `false` 스키마 위반(그 위치에 어떤 값도 올 수 없음) — [v2] B6 |
| `OG140` | **미지원 스키마 키워드** (fail-closed) |
| `OG141` | 스키마 문법 오류(잘못된 정규식·$ref 형식) |
| `OG142` | 스키마 크기 예산 초과 |
| `OG143` | 스키마가 아님(루트가 bool/배열 등) |
| `W1_VACUOUS_SCHEMA` | 강제 가능한 제약 0개 |
| `W1_FORMAT_IGNORED` | `format` 주석만 적용됨 |
| `W1_UNKNOWN_KEYWORD` | `--lenient`에서 미지원 키워드 |
| `W1_BIG_INTEGER` | \|값\| > 2^53 |
| `W1_OPEN_OBJECT` | 객체 스키마에 `additionalProperties` 생략 — [v2] M5 |
| `W1_STRICT_INTEGER` | `$schema:2020-12`에서 `1.0`을 integer로 볼 수 있음 — [v2] B2 |
| `W1_REF_SIBLINGS` | `draft-07`에서 `$ref` 형제 키워드 의미 차이 — [v2] B3 |

### 10.2 2단 (값·원문 대조)

> **동의어 정리(v2 구현)**: 같은 사건에 코드 두 개를 내지 않는다. `OG215` = W2_QUALIFIER_LOST, `OG208` = W2_DATE_AMBIGUOUS, `OG217` = I2_SOURCE_UNUSED.

| 코드 | 의미 |
|---|---|
| `OG201` | 금액/수가 원문에 없음 |
| `OG202` | 금액 불일치(반올림·자릿수 오차) |
| `OG203` | 통화 불일치 |
| `OG204` | 단위·배수 불일치 (`100` vs `100만원`) |
| `OG205` | 부정·방향 불일치 (`감소` vs `+`) |
| `OG206` | 날짜가 원문에 없음 |
| `OG207` | 날짜 불일치(요일·일자·입도) |
| `OG208` | 날짜 표기 모호(`01/02/2026`) |
| `OG209` | 고유명사가 원문에 없음(정규화·조사 처리 후) |
| `OG210` | URL 불일치(호스트/경로) |
| `OG211` | 식별자 불일치 |
| `OG212` | claim kind 미지원/선언 오류 |
| `OG213` | 대조할 값이 비었음(`null`/빈 문자열)인데 필수 |
| `OG214` | 퍼센트·비율 불일치 |
| `OG215` | 한정어 손실(`약`/`이상`/`이하`) |
| `OG216` | 값이 물리적으로 불가능 범위(\|x\|>1e15) |
| `OG217` | 원문에만 있고 출력에 없는 수치(참고, `--report-unused`) |
| `OG218` | 부가세 포함/별도 표기 불일치 — [v2] M1 |
| `W2_NOTHING_CHECKED` | 검사한 claim 0건 |
| `W2_QUALIFIER_LOST` | 한정어 생략 통과 |
| `W2_RANGE_ENDPOINT` | 범위 끝점으로 통과 |
| `W2_ROUNDED` | 반올림 허용으로 통과 |
| `W2_DATE_YEAR_OMITTED` | 연 생략 날짜로 통과 |
| `W2_TIME_UNVERIFIED` | 출력에 시각이 있는데 원문 날짜에 시각이 없음 |
| `W2_TWO_DIGIT_YEAR` | 2자리 연도 해석 |
| `W2_NEGATION_CONTEXT` | 부정 문맥 근처에서 매치 |
| `W2_MULTIPLE_MATCHES` | 같은 값이 여러 번 등장 |
| `W2_URL_SCHEME` | http/https 차이 |
| `W2_TZ_DIFFERS` | 시간대 다름 |
| `W2_COMMAS_MALFORMED` | 콤마 표기 이상 |
| `W2_CONTEXT_AMBIGUOUS` | 문맥상 어느 항목인지 애매 |
| `W2_SKIPPED_BY_FLAG` | `--no-crosscheck`로 2단 생략 — [v2] C2 |
| `W2_SPACE_AMBIGUOUS` | 공백 천단위(`1 000원`) — [v2] B12 |
| `W2_VALUE_ATTRIBUTION` | 할인/공제/예약금 문맥에 걸린 금액 — [v2] M6 |
| `W2_PERCENT_SCALE` | 퍼센트 스케일 판정 불가 — [v2] M4 |
| `W2_DATE_RELATIVE` | 상대 날짜(오늘/내일) — [v2] |
| `W2_DATE_QUALIFIER` | 날짜 한정어(이후/까지/이내) — [v2] M6 |
| `W2_DATE_AMBIGUOUS` | 월/일 순서 확정 불가 — [v2] |
| `W2_NAME_ABBREV` | 이름 약칭(`서울특별시`↔`서울시`) — [v2] M6 |
| `W2_VAT_UNSPECIFIED` | vat 선언했지만 원문 표기 없음 — [v2] M1 |
| `I2_PROSE_SKIPPED` | 산문 필드라 검사 생략(auto) |
| `I2_SOURCE_UNUSED` | 원문 수치가 출력에 없음(정보) |

### 10.3 3단 (계약)

| 코드 | 의미 |
|---|---|
| `OG301` | 합계/차 불일치 |
| `OG302` | 날짜 순서 위반 |
| `OG303` | 금지어 발견 |
| `OG304` | 필수 값이 비었거나 `null`/`""`/`0` 정책 위반 |
| `OG305` | 유일성 위반 |
| `OG306` | 조건-결론 규칙 위반 |
| `OG307` | 업무 범위 위반 |
| `OG308` | 미지원 규칙 타입 |
| `OG309` | 규칙 경로가 0건 |
| `OG310` | 구성비 합 ≠ 100 |
| `OG311` | 통화 혼재 |
| `OG312` | 규칙 파일 문법 오류 |
| `OG313` | 경로 표현식 미지원 |
| `W3_NO_RULES` | 규칙 0개 |
| `W3_NOT_FAIL_CLOSED` | `fail_closed:false` |
| `W3_TOLERANCE_USED` | 허용오차로 통과 |

### 10.4 입출력·내부

| 코드 | 의미 |
|---|---|
| `OG401` | 파일 없음/읽기 실패/인코딩 오류 |
| `OG402` | 잘못된 JSON(문법·NaN·BOM 외) |
| `OG403` | 스키마/입력이 객체가 아님 |
| `OG404` | 2단 필수인데 `--source` 없음 |
| `OG405` | 상충하는 플래그 |
| `OG406` | 크기·건수 상한 초과 |
| `OG407` | 옵션 값 오류(`--now` 형식 등) |
| `OG408` | `$schema` 버전 미확인 |
| `OG501` | 내부 예외(항상 ERROR) |

---

## 11. 테스트 목록

원칙: **모든 테스트는 오프라인·임시 디렉터리·고정 시각**(`--now` 주입). 각 실패 코드마다 최소 1개 재현 케이스가 있고, 코드 커버리지 목표는 `codes.py` 전 코드 참조 100%(테스트가 모든 코드를 한 번 이상 발생시킴 — `test_codes_covered.py`가 리포트의 코드 집합과 카탈로그를 대조).

### 11.1 1단

| 파일 | 케이스 |
|---|---|
| `test_schema_types.py` | 7타입 정·부, `true`↔`integer`, `1.0`↔`integer`, 타입 배열, `null`, 중첩 깊이 30 (약 24) |
| `test_schema_objects.py` | required, additionalProperties false/schema, patternProperties, propertyNames, min/maxProperties, dependentRequired (16) |
| `test_schema_arrays.py` | items, prefixItems, 추가 항목, min/maxItems, uniqueItems(`1` vs `1.0` vs `true`, 객체 배열), contains (14) |
| `test_schema_strings_numbers.py` | min/maxLength(이모지·ZWJ), pattern(ASCII `\d`, 앵커), minimum/maximum, exclusive, multipleOf(0.1), Decimal 정밀도 (18) |
| `test_schema_refs_combinators.py` | `$defs` 참조, 중첩 참조, 순환 참조, allOf/anyOf/oneOf(정확히 하나), not, if/then/else, 깊이 예산 (14) |
| `test_schema_unsupported.py` | 미지원 키워드 차단, `--lenient` WARN, `$dynamicRef`, 외부 `$ref`, draft-04 튜플 items, vacuous schema, `$schema` 미확인 (8) |
| `test_jsonio.py` | 중복 키, NaN, BOM, 1MB 입력, stdin (8) |

### 11.2 2단 — 한국어 금액

| 파일 | 케이스 |
|---|---|
| `test_amount_tokenizer.py` | §5.4.2 표 11행 전부 + `만원`/`만 원`, `1억3,000만`, `0원`, `-.5`, `1.234`, `삼십만`, `십오` (28) |
| `test_amount_traps.py` | `100` vs `100만원`(OG204), `3` vs `13`(부분일치 차단), `1,00`(콤마), `$100` vs `원`(OG203), `(1,000)` 음수, `△250`, `약 3만원`(WARN), `5천만~6천만`, `1,234,567` vs `1235000`(반올림 금지) (16) |
| `test_percent_ratio.py` | `12.5%`, `12.5퍼센트`, `%p`, `3.5배`, `2분의 1`, 0%·100% 경계 (8) |

### 11.3 2단 — 날짜

| 파일 | 케이스 |
|---|---|
| `test_date_parser.py` | §5.5 표 12행 + 윤년(2028-02-29), 2월 30일 거부, 24:00, 자정, `--date-order`, `--century-pivot` (22) |
| `test_date_match.py` | 연 생략 통과/실패, 입도 day vs month, 요일 불일치, 시간대 차이, 범위 표기 (12) |
| `test_source_io.py` | CP949/EUC-KR 자동 감지, BOM, 줄바꿈 CRLF, 여러 `--source` 중 한 곳만 매치, HTML 표·엔티티 (10) |

### 11.4 2단 — 고유명사·URL·문맥

| 파일 | 케이스 |
|---|---|
| `test_entity_match.py` | `삼성전자가`/`삼성전자우`, `(주)`·`㈜`, `·` 변형, NFKC, 영문 대소문자, 2자 미만 제외, 인용부호 (14) |
| `test_url_identifier.py` | `www.` 제거, 끝 `/`, 쿼리 순서, http↔https WARN, 대소문자, `#A-1024` (10) |
| `test_negation_context.py` | `감소`/`증가`, `제외`, `미달`, `A는 … B는 …`, 문장 경계, 창 크기 (10) |

### 11.5 3단

| 파일 | 케이스 |
|---|---|
| `test_contract_rules.py` | 11개 타입 각 정·부, tolerance, Decimal 합계, 와일드카드 다건, `if/then`, 금지어 경계 (20) |
| `test_contract_failclosed.py` | 미지원 타입, 경로 0건, 규칙 0개, id 중복, 문법 오류, 예외 전파 (8) |

### 11.6 게이트·CLI·리포트

| 파일 | 케이스 |
|---|---|
| `test_gate_exit.py` | 6개 종료 코드, 우선순위(20+10→20), `--fail-on warn`, `--stop-on-first`, 예외→50 (12) |
| `test_cli.py` | 8개 서브커맨드, `--help`, 파일 없음, stdin, 상충 플래그, `explain`, `version`, Windows 런처 (14) |
| `test_report.py` | JSON 스키마 키 존재, 결정적 정렬, Markdown 표, 해시 (6) |
| `test_library_api.py` | `check`/`validate`/`crosscheck`/`contract_check`, 예외 타입, dict·str·Path 입력 (8) |
| `test_fixtures_e2e.py` | `examples/` 정상 1 + 변형 4, 각 기대 코드 (10) |

### 11.7 성능·안전

| 파일 | 케이스 |
|---|---|
| `test_performance.py` | 1MB 원문 + claim 50 → <2s, 200KB 악성 패턴 입력, 깊이 200 JSON, 노드 예산 (4) |
| `test_patterns_safe.py` | 내장 정규식에 중첩 수량자 없음, 길이 상한 (2) |
| `test_codes_covered.py` | 카탈로그 코드와 테스트 발생 코드 대조 (1) |
| `test_stdlib_only.py` | `output_guard`의 import 화이트리스트(표준 라이브러리만), `eval`/`exec`/`subprocess` 부재 (2) |

**합계 510 케이스 (실측)** — 1단 110 · 2단 212 · 3단 63 · 게이트/CLI/리포트 68 · 성능·안전 57 (합산 기준, 파일별 분포는 `reports/self-check.md` §2). `python -m unittest discover -s tests -v`로 실행.

### 11.8 동결 코퍼스 (`evals/`) [v2]

**34케이스**(최종 감사 반영 후), 각 폴더에 `schema.json`/`input.json`/`source.txt`/`claims.json`/`contract.json`/`options.json`/`expected.json`(`decision`, `exit_code`, `codes`).

- 6개 종료 코드 각 1건 이상 + REVIEW 4건 이상 + `--no-crosscheck` 1건 + 부가세 1건 + 토큰 소비 2건(전화번호·사업자번호).
- 오탐(false block)과 **미탐(false pass)** 을 분리 집계: `selftest`가 `false_pass_rate=0.0`을 요구하고 `false_block_rate`는 수치로 보고만 한다(게이트 도구는 미탐이 치명적, 오탐은 불편).
- `FROZEN.json`에 각 케이스 파일 sha256과 `case_count`. **케이스 폴더의 모든 파일이 등록**되어야 하며(미등록 파일·케이스 수 불일치·목록에서 지우고 변조 모두 실패), 케이스 추가는 FROZEN 재생성으로만 가능하다. **기대값 수정은 금지**(FROZEN 불일치로 실패).

### 11.9 [v2] 검증 1차 검토가 추가 요구한 테스트 파일

| 파일 | 케이스 | 근거 |
|---|---|---|
| `test_token_consumption.py` | 날짜·전화·사업자번호·계좌·카드 내부 숫자가 금액/수량 claim을 만족하지 못함 + 연도 component claim은 만족 + `12/5`의 `12` | C4 |
| `test_verdict_review.py` | REVIEW 코드 각각 → `decision=REVIEW`, exit 11, `review.reasons` | C1 |
| `test_incomplete.py` | `--no-crosscheck` → PASS 불가, `--allow-incomplete` 없으면 USAGE | C2 |
| `test_pattern_dos.py` | 중첩 수량자 3종 → 5초 내 `OG141`/exit 30, 프로세스 정지 없음 | C3 |
| `test_timezone_portable.py` | `zoneinfo` import 차단 환경에서도 `Asia/Seoul` 정상, 미지원 이름은 `OG407` | C5 |
| `test_vat.py` | 포함/별도/면세 3종 + `vat` 옵션 | M1 |
| `test_whitelist_meta.py` | `x-og`, `nullable`(--compat), openapi 메타 키가 `OG140`을 내지 않음 | M2 |
| `test_schema_invalid_schema.py` | 키워드 값 타입 오류 5종·깨진 정규식·중첩 boolean 스키마·`type` 오타 → `OG141` | B16·B6 |
| `test_schema_enum.py` | `enum:[0,1]`+`true`, `enum:["1"]`+`1`, dict/list enum | A-05/06/07 |
| `test_evidence_span.py` | evidence.span으로 raw를 자르면 token과 일치(전각·마크업·제로폭 혼합) | M9 |
| `test_percent_scale.py` | `12.5%` ↔ `0.125` / `12.5` 두 스키마 | M4 |
| `test_open_object_lint.py` | `additionalProperties` 생략 → `W1_OPEN_OBJECT` | M5 |
| `test_forbidden_terms_korean.py` | `최저가격`, `무조건적`, `100% 보장합니다` 검출 | B13 |
| `test_source_io.py` | CP949/EUC-KR·BOM·CRLF·다중 `--source`·HTML 표·**빈 파일** | E-07/E-09 |
| `test_schema_annotations.py` | `title/description/default/examples/$schema` → `OG140` 없음 | A-30 |

---

## 12. 구현 단계 (커밋 단위)

| 단계 | 커밋 | 산출물 | 완료 기준 |
|---|---|---|---|
| P1 계약 | `docs: 계획·아키텍처·README` | 이 문서, README | 함수 시그니처·코드·판정식 확정, 검증 에이전트 승인 |
| P2 기반 | `feat(core): Issue·JSON IO·Pointer·코드 카탈로그` | `errors.py`, `codes.py`, `jsonio.py`, `pointer.py` + 테스트 | 중복 키·NaN·오프셋 테스트 통과 |
| P3 1단 | `feat(schema): subset 검증기 + 화이트리스트 + $ref` | `schemacompile.py`, `schema.py` | §11.1 전부 통과, 미지원 키워드 fail-closed |
| P4 2단 | `feat(values): 한국어 금액·날짜 파서 + claim 대조` | `korenum.py`, `dates.py`, `textnorm.py`, `entities.py`, `claims.py`, `crosscheck.py` | §11.2~11.4 전부, §5.4.2 표 일치 |
| P5 3단 | `feat(contract): 규칙 AST·평가기` | `contract.py` | §11.5 전부, 미지원 타입 차단 |
| P6 게이트·CLI | `feat(cli): check/validate/crosscheck/contract/schema-audit` | `gate.py`, `report.py`, `cli.py`, `__main__.py`, `bin/*` | §11.6 전부, 종료 코드 §7.3 |
| P7 동결 평가 | `test(eval): 케이스 24개 + FROZEN` | `evals/*`, `selftest` | `false_pass_rate=0`, 보고서 `reports/` |
| P8 자기 실측 | `docs: 자기 검사·평가 결과` | `reports/self-check.*` | examples 정상 1건 PASS, 변형 4건 문서화된 코드로 BLOCK |

각 단계는 이전 단계가 초록불일 때만 시작한다. **실패 테스트를 남긴 채 다음 모듈로 넘어가지 않는다.**

---

## 13. 수용 기준

1. `python -m unittest discover -s tests` 전 케이스 통과(실패 0, skip 0).
2. `python -m output_guard check --schema examples/invoice.schema.json --input examples/invoice.json --source examples/quote.txt --claims examples/claims.json --contract examples/contract.json` → `PASS`, exit 0.
3. `examples/invoice.bad-amount.json`(총액 100 vs 원문 100만원) → `BLOCKED`, exit 10, 코드 `OG204` 하나로 특정.
4. `examples/invoice.bad-parts.json`(항목 합 ≠ 총액) → `BLOCKED`, `OG301`, 규칙 `parts_sum` 명시.
5. 미지원 스키마 키워드 1개를 넣으면 `OG140`, exit 30 — **조용히 통과하지 않는다.**
6. `schema-audit --provider gemini`가 버려지는 제약 4종 이상을 정확한 위치와 함께 보고.
7. 1MB 원문 + 50 claim에서 2초 이내, 메모리 200MB 이하.
8. 외부 패키지 0: `test_stdlib_only` 통과, `pip` 미사용.
9. 동결 코퍼스 `false_pass_rate = 0.0`.
10. Windows(`py -3`)와 Linux에서 동일 결과(경로 구분자·인코딩 테스트).
11. **[v2]** 위험 `pattern` 1개(`^(a+)+$`)를 스키마에 넣으면 **5초 안에 `OG141`/exit 30**으로 끝나고 프로세스가 멈추지 않는다(C3).
12. **[v2]** `check` 기본 실행에서 연도 생략 날짜(`12월 5일` → `2026-12-05`), 2자리 연도, 범위 끝점, `최대 1억원`, `http↔https`가 **PASS가 아니다**(REVIEW, exit 11) (C1).
13. **[v2]** `--no-crosscheck`는 `--allow-incomplete` 없이 USAGE(40), 함께 써도 PASS가 아니라 REVIEW(11). `W2_SKIPPED_BY_FLAG`가 리포트에 남는다(C2).
14. **[v2]** `zoneinfo`가 없는 환경에서 `--tz Asia/Seoul`이 정상 동작하고, 미지원 IANA 이름은 `OG407`(C5).
15. **[v2]** 오프셋 맵: `evidence.span`으로 raw를 자르면 `evidence.token`과 일치(M9).

---

## 14. 위험과 대응

| 위험 | 영향 | 대응 |
|---|---|---|
| 한국어 조사 제거가 다른 단어를 잘라 오탐 통과 | **미탐(가장 위험)** | 조사 집합 제한 + 잔여 문자 검사(`삼성전자우` 불일치) + 경계 테스트 14건 |
| 금액 파서가 `만/억` 구간을 잘못 합산 | 금액 오판 | §5.4.2 표를 테스트 기대값으로 고정, 표에 없는 표기는 WARN |
| 오탐(정상 출력을 차단)이 잦아 사용자가 `--lenient`로 우회 | 게이트 무력화 | WARN/ERROR 분리, `--lenient` 사용 시 리포트에 `W_*` 흔적, 기본은 ERROR만 차단 |
| 원문이 HTML 표·PDF 추출 텍스트라 열/행이 뭉개짐 | 값 못 찾음 | `--source-format html`, 표는 셀 구분 유지, 못 찾으면 근접 후보(같은 숫자 다른 단위)를 evidence에 제시 |
| 정규식 ReDoS | 프로세스 정지 | 단일 패스 토큰화 + 패턴 길이·입력 길이 상한 + 내장 패턴 자체 검사 |
| 스키마가 너무 커서 검증 폭발 | 지연 | 노드·깊이 예산 `OG123/124` |
| `format`을 검증한다고 오해 | 잘못된 안심 | `format`은 주석, `--format-check`일 때만 검사, `W1_FORMAT_IGNORED` |
| 계약 규칙을 코드로 확장하고 싶은 유혹 | 보안·이식성 | v1은 `eval` 없음. 필요하면 `--rule-module`을 v2에서 옵트인으로 |
| provider 문서 변경 | 감사 표 노후 | `PROVIDER_RULES` 상수 + 문서 링크·확인일 주석 |

---

## 15. 범위 밖 (v1에서 하지 않는다)

- JSON Schema 전체 지원(원격 `$ref`, `unevaluatedProperties`, `$dynamicRef`, content 검증).
- 스트리밍 partial JSON 검증(별도 관대 파서 필요 — 리서치 5번 사례).
- PDF·이미지 원문 추출(원문은 텍스트/HTML/Markdown만).
- LLM 재시도·프롬프트 수정 자동화(이 도구는 **판정만**, 재시도는 호출측).
- 웹 UI, 서버 모드, DB.
- 규칙 DSL의 사용자 정의 코드 실행.

---

## 16. 기존 파이프라인에 붙이는 자리

| 파이프라인 | 검사 | 실패 시 |
|---|---|---|
| **shorts-pipeline** | 1단: `scenes[]` 스키마 / 2단: 대본 속 사실·숫자 원문 대조 / 3단: `duration_sec` 합 = 목표 ±2초, 장면 3~12, `text` 비어 있지 않음, `speaker` enum | **렌더 시작 금지**(비용 발생 단계 앞) |
| **morning-radar** | 2단: 브리핑 문장의 "환율 1,3xx원"이 수집 원문에 있는지 | 문장 버리고 `(미확인)` 대체 |
| **control-room** | 1단: `evidence{cmd, exit_code, stdout_sha256, artifact_path}` / 3단: `exit_code==0`이면 `artifact_path` 존재 | `done` 전이 금지 |
| **agent-hooks** | 훅이 반환하는 JSON 판정을 1단으로 검증 | 훅 오류를 통과로 해석하지 않음 |

이 네 자리가 v1의 실제 소비자이며, `examples/`의 invoice 예제는 그중 가장 단순한 형태(견적서)를 문서화한 것이다.

---

## 17. 열린 질문 — 검증 에이전트 답 (2026-12-05 확정) [v2]

1. **`\p{L}` 미지원?** — v1 **미지원 확정**. Python `re`는 `\p{...}`에서 `re.error`를 내므로 스키마 컴파일 단계 `OG141`로 끝난다(런타임 아무 일 없음). `explain OG141`에 "`\p{...}`는 v1 미지원, `[가-힣]`로 바꾸세요"를 넣는다. `unicodedata` 확장 문법은 v2.
2. **`--claims auto` 기본?** — `check`는 **`--require-claims` 기본**(M7), `crosscheck`/`explain`만 `auto`. 게이트의 기본값은 안전이어야 한다. auto를 쓰면 리포트에 `claims_source:"auto"`와 `I2_PROSE_SKIPPED` 건수를 남긴다.
3. **`경`(10^16) 거부?** — 거부. 단 조용히 실패하지 않고 `OG201` 메시지에 "경 단위는 v1 미지원"을 넣는다. `OG216`(|x|>1e15)이 먼저 잡는 관계를 §10.2 표에 적었다.
4. **`sum` `scale` 1개?** — 찬성. `scale`과 `equals` 경로 값이 **같은 단위인지** 검사하고, 아니면 `OG301`이 아니라 설정 오류 `OG312`.
5. **코퍼스 비율?** — 24 → **28건**. 6개 종료 코드 각 1건 이상 + 부가세(M1)·토큰 소비(C4)·연도 생략(C1)·`--no-crosscheck`(C2) 4건 추가. `false_pass_rate=0`을 선언했으면 **미탐이 날 수 있는 케이스가 코퍼스에 있어야** 지표가 의미를 가진다. (실제 구현은 REVIEW·USAGE까지 포함해 28건, §11.8)

---

## 18. v2 확정 보강 — C1~C5 · M1~M9 · B1~B16 (정본)

> 이 절은 `REVIEW-PLAN-v1.md`와 `CASES-COVERAGE.md`의 지적을 반영한 **정본**이다. 본문과 충돌하면 이 절이 이긴다. 구현·테스트는 이 절의 문구를 그대로 따른다.

### 18.1 C1 — 판정 4값과 REVIEW

- `Severity`에 `REVIEW`를 추가한다. `REVIEW` = "형식·토큰은 맞지만 값의 **귀속·단위·연도·한정**을 확정할 수 없음"이며 **자동 등록 금지**(사람 확인 큐).
- 판정식은 §7.2(v2)를 따른다: `decision ∈ {PASS, REVIEW, BLOCKED, ERROR}`, REVIEW는 exit **11**.
- **REVIEW로 승격하는 코드**(WARN이 아니라): `W2_DATE_YEAR_OMITTED`, `W2_TWO_DIGIT_YEAR`, `W2_RANGE_ENDPOINT`, `W2_QUALIFIER_LOST`(=`OG215`), `W2_CONTEXT_AMBIGUOUS`, `W2_NEGATION_CONTEXT`, `W2_URL_SCHEME`, `W2_TZ_DIFFERS`, `W2_SPACE_AMBIGUOUS`, `W2_VALUE_ATTRIBUTION`, `W2_PERCENT_SCALE`, `W2_DATE_RELATIVE`, `W2_DATE_QUALIFIER`, `W2_NAME_ABBREV`, `W2_DATE_AMBIGUOUS`, `W2_SKIPPED_BY_FLAG`, `W2_TIME_UNVERIFIED`.
- `W2_MULTIPLE_MATCHES`는 **같은 값이 서로 다른 한정어·통화·배수 문맥에 중복**될 때만 REVIEW, 단순 중복은 WARN(근거가 여럿인 것은 확정 불가가 아니다 — 오탐 비용).
- `W2_ROUNDED`, `W2_COMMAS_MALFORMED`는 WARN 유지(명시 옵션으로 허용한 경우).
- 리포트 §8.3에 `"review": {"required": bool, "reasons": [code...]}`를 넣는다.
- 수용 기준 12: `check` 기본 실행에서 연도 생략 날짜·2자리 연도·범위 끝점·`최대 1억원`·`http↔https`가 **PASS가 아님**.

### 18.2 C2 — `--no-crosscheck` 이중 잠금

- `--no-crosscheck` 실행의 `decision`은 **REVIEW**(exit 11)이며, `stages.values.status="skipped"`, `review.reasons`에 **`W2_SKIPPED_BY_FLAG`**를 남긴다. `PASS`는 1·2단이 모두 실제로 실행됐을 때만 낸다.
- `check`에서 이 플래그를 쓰려면 **`--allow-incomplete`를 함께** 요구한다(없으면 `OG405` USAGE, exit 40). `--no-contract`는 그대로 허용하되 `--require-contract`로 닫을 수 있게 유지.
- `crosscheck` 서브커맨드 단독 실행은 `W2_SKIPPED_BY_FLAG` 대상이 아니다(그 커맨드의 정의가 2단 단독이다).

### 18.3 C3 — `pattern_is_safe()`

```python
def pattern_is_safe(p: str) -> tuple[bool, str]
```

정적 **거부**(스키마 단계 `OG141`, 값별 매칭 시도 없음):

1. 중첩 수량자 — 그룹 안 수량자 뒤에 그룹 수량자(`(x+)+`, `(x*)*`, `(x+)*`, `(x|xx)*`의 교대 반복).
2. 역참조 `\1`~`\99`.
3. 3단 이상 그룹 중첩.
4. `{n,}`(n≥100) 반복 + 내부 수량자.
5. `\p{...}` / `\P{...}`(v1 미지원).
6. 길이 > 500.

거부는 `OG106`이 아니라 **`OG141`** 로 스키마 컴파일에서 낸다. 우회는 `--allow-risky-pattern`(명시) + `--max-pattern-input` ≤ 1000. 수용 기준 11: 위험 패턴 1개를 넣으면 5초 안에 exit 30/40으로 끝나고 멈추지 않는다.

### 18.4 C4 — 토큰 longest-match 소비 규칙

(a) **longest-match 우선**, 같은 길이면 우선순위 `url > email > identifier > date > number`.
(b) `url`·`email`·`identifier`(사업자 `\d{3}-\d{2}-\d{5}`, 전화 `\d{2,4}-\d{3,4}-\d{4}`, 계좌 `\d{3,6}-\d{2,6}-\d{4,8}`, 카드 `\d{4}-?\d{4}-?\d{4}-?\d{4}`, 청구번호 `[A-Z]{2,}-?\d{3,}`)·`date` 토큰이 덮은 구간의 **내부 숫자는 number 토큰으로 재배출하지 않는다**. 토큰 인덱스는 구간이 겹치는 number 후보를 버린다.
(c) `date` 토큰은 연·월·일·시·분을 `components`로 보관한다. number claim이 components에 접근하는 순서는 ① claim의 `x-og:{"component":"year|month|day|hour|minute"}` **명시** ② 필드명 **정확 일치** 집합(`year`,`month`,`day`,`hour`,`minute`,`연도`,`년`,`월`,`일`,`시`,`분`) ③ 둘 다 아니면 components를 쓰지 않고 **REVIEW `W2_CONTEXT_AMBIGUOUS`**(거짓 FAIL 금지). 필드명 부분일치(`issued_year`, `contractYear`)를 휴리스틱으로 쓰지 않는다 — 원문에 있는 연도를 못 찾는 오탐이 생긴다(v2 A4).
(d) claim kind ↔ 토큰 kind 대응표:

| claim kind | 만족하는 토큰 | 절대 만족하지 않는 것 |
|---|---|---|
| `amount` | `number`(통화 있음/없음, 퍼센트 제외) | `identifier`·`date` 내부 숫자 |
| `number` | `number`, `date.components`(필드명이 연/월/일일 때만) | `identifier`·`url` 내부 숫자 |
| `count` | `number`(통화 없는 정수) | 동일 |
| `percent` | `percent` 토큰 | 통화 금액 |
| `date` | `date` 토큰 | `number` |
| `identifier` | `identifier` 토큰, 원문 부분 문자열 | — |
| `url`/`email` | 전용 매처 | — |
| `entity` | 전용 매처 | — |

(e) 테스트: `test_token_consumption.py` — `010-8051-7360`/`8051`, `123-45-67890`/`45678`, `2026001234`/`2026001`, `12/5`/`12`, `2026-12-05`/`year 2026` 5행.

### 18.5 C5 — 시간대 이식성

- `Asia/Seoul` = **고정 `+09:00`**(1988년 이후 DST 없음). `zoneinfo` optional import, 없으면 내장 표.
- 내장 표: `Asia/Seoul`(+9), `UTC`(0), `JST`/`Asia/Tokyo`(+9). **DST가 있는 지역(`America/New_York`, `Europe/London`)은 표에 넣지 않고 `OG407`로 거부**한다 — 고정 오프셋으로 받으면 여름에 1시간 틀린 값이 조용히 통과한다(v2 A2). 필요하면 사용자가 `-05:00`/`-04:00` 오프셋을 직접 준다. 그 밖의 IANA 이름도 **`OG407`**.
- `--tz`는 `Z`, `+HH:MM`, `+HHMM`, `UTC`, 위 표 이름만.
- `test_timezone_portable.py`는 `sys.modules['zoneinfo']=None` 또는 `builtins.__import__` 차단으로 시뮬레이션한다.

### 18.6 M1 — 부가세 포함/별도

- claim 옵션 `"vat": "included"|"excluded"|"exempt"`. 원문에서 `부가세 포함|별도|VAT 포함|별도|면세|세금 포함|세금 별도`를 **vat 토큰**으로 뽑는다(금액 토큰 ±30자 창).
- 선언과 원문 표기가 반대면 **`OG218 VAT_FLAG_MISMATCH`(ERROR)**. 표기가 없으면 REVIEW(`W2_VAT_UNSPECIFIED`).
- v1 선택 규칙 `vat_total`(총액 = 공급가액×1.1)은 구현하지 않고 문서에만 남긴다(3단 `sum`+`scale`로 표현 가능).

### 18.7 M2 — 화이트리스트(정정)

Verifier 정정(2026-12-05): `nullable`은 이미 §4.1에 `--compat openapi`로 정의돼 있으므로 문제가 아니다. **추가로 필요한 것은 `x-og` 하나**이며, `--compat openapi`/`$schema: openapi-3.0`일 때 `example`, `externalDocs`, `discriminator`, `nullable`, `xml`을 허용한다.

| 키워드 | 허용 조건 | 처리 |
|---|---|---|
| `x-og` | 항상 | claim 선언으로 해석(파싱 실패 시 `OG141`) |
| `nullable` | `--compat openapi` | `type`을 `[t, "null"]`로 |
| `example`, `externalDocs`, `discriminator`, `xml` | `$schema`가 openapi-3.0/3.1 또는 `--compat openapi` | 주석만 |

### 18.8 M3 — exit 30 경로

`OG140/OG141/OG142/OG143`이 schema stage에 하나라도 있으면 **exit 30**(다른 stage fail보다 우선, ERROR=50·USAGE=40보다 아래). §7.2(v2) 판정식에 분기를 넣었고 우선순위 표(`50 > 40 > 30 > 20 > 10 > 11`)를 코드와 일치시켰다.

### 18.9 M4 — percent 스케일

`kind:"percent"`에 `"scale": "auto"|"fraction"|"hundred"`(기본 `auto`). auto = 스키마 `maximum <= 1`이면 fraction, 아니면 hundred. 판정 근거를 evidence에 기록. auto 판정 불가(스키마 제약 없음 + 값이 1 초과/이하 양쪽 해석 가능)면 REVIEW `W2_PERCENT_SCALE`.

### 18.10 M5 — `W1_OPEN_OBJECT`

객체 스키마에 `additionalProperties`가 없으면 `W1_OPEN_OBJECT`(WARN). `schema-audit`과 `check --strict`에서는 **경고를 요약에 표시**, 기본 차단은 아니다.

### 18.11 M6 — 문맥 어휘 확장

- 부정·방향: 기존 + `할인|인상|인하|증액|감액|공제|차감|선납|예약금|보증금|계약금|잔금|중도금|배송비|수수료|부가세`.
- **귀속 불일치**: claim pointer 잎 이름이 `price|total|amount|unit_price|합계|총액|금액|단가`인데 창에 `할인|공제|차감|감액|예약금|보증금|계약금|잔금|중도금|배송비|수수료`가 있으면 **REVIEW `W2_VALUE_ATTRIBUTION`**(할인액이 가격으로 통과하는 B-14).
- 날짜 한정어(C-16): `이후|이전|까지|부터|부터는|이내|당일|전후`가 날짜 토큰 창에 있으면 REVIEW `W2_DATE_QUALIFIER`.
- 약칭(D-10): `서울특별시`↔`서울시`처럼 접미 `특별시|광역시|특별자치시|도`가 다른 경우 REVIEW `W2_NAME_ABBREV`(불일치 FAIL이 아니라 확정 불가).

### 18.12 M7 — `check` 기본 claim 정책

`check` 기본 `--require-claims`: claims 파일/x-og 선언이 없으면 `OG404` USAGE(exit 40). `crosscheck`만 `auto` 기본. `auto`를 쓰면 `claims_source:"auto"`, `I2_PROSE_SKIPPED` 건수를 요약에 표시.

### 18.13 M8 — 정규화 대칭

"정규화는 source와 claim 값 **양쪽**에 같은 함수(`textnorm.normalize_for_match`)를 적용한다." `test_normalize_symmetry.py`: source NFC + claim NFD, 그 반대, 전각/중점 혼용.

### 18.14 M9 — 누적 오프셋 맵

§5.3(v2) 참조. `textnorm.normalize()`는 단계마다 `norm_to_raw`를 갱신하고 `span()`을 제공. `test_evidence_span.py`가 raw 절단 = `evidence.token`을 강제.

### 18.15 B1~B16 반영 요약

| # | 확정 내용 |
|---|---|
| B1 | `json.loads(..., parse_constant=reject)` — `allow_nan`은 loads 인자가 아니다. `NaN/Infinity/-Infinity` → `OG402`. |
| B2 | `1.0`은 integer가 **아니다**(draft-07 의미를 따른 **의도적 선택**). `$schema: 2020-12` 선언 시 `W1_STRICT_INTEGER` 경고. |
| B3 | `$ref` 형제는 2020-12처럼 적용하되, `$schema: draft-07`이면 `W1_REF_SIBLINGS` 경고. |
| B4 | `RecursionError` → `OG124`(값 깊이 예산). `sys.setrecursionlimit` 상향 금지. |
| B5 | 대시 정규화 후 `-` 판정: 앞 토큰이 수로 끝나고 뒤가 수로 시작하면 범위, 아니면 부호. 애매하면 REVIEW. |
| B6 | 중첩 boolean 스키마: `false`=항상 실패(`OG127 SCHEMA_FALSE`), `true`=항상 통과. 루트 boolean만 `OG143`. |
| B7 | `equals`=리터럴, `equals_path`=경로로 분리. |
| B8 | `percent_total` `tolerance` 기본 **0**. |
| B9 | 검증 경로에 `assert` 금지(`raise OutputGuardError`). `test_stdlib_only`가 `assert` 사용을 스캔. |
| B10 | `OG406`은 **ERROR**로 차단(문장 정리). |
| B11 | `generated_at`/`duration_ms`는 `--no-timestamp`로 생략, 결정성 테스트는 두 필드 제외 비교. |
| B12 | 공백은 천단위 구분자가 **아니다**(`1 000원`은 두 토큰 → REVIEW `W2_SPACE_AMBIGUOUS`). |
| B13 | `forbidden_terms` 경계 모드 `stem|token|substring`, 한국어 기본 `stem`(어미·조사 허용). |
| B14 | `--max-issues` 절단 시 **코드별 최소 1건 보존** + `issues_truncated: true`. |
| B15 | BOM은 제거 후 파싱(정상), 제거 실패 시 `OG402`. |
| B16 | 스키마 키워드 값 타입 오류(`minimum:"0"`, `required:"a"`, `enum` 비배열, `pattern:123`) → `OG141`. `test_schema_invalid_schema.py`. |

### 18.16 구현 커밋 순서(v2)

`P2 기반 → P3 1단 → P4 2단 → P5 3단 → P6 게이트·CLI → P7 동결 28케이스 → P8 자기 실측 + 감사 코퍼스 105건 실행`. 각 단계 커밋은 이 문서 §12 표를 따르고, 커밋 메시지에 단계명을 넣는다.

### 18.17 구현 완료 (2026-12-05)

P1~P8 전부 완료. 커밋: P2 `feat(core)` → P3 `feat(schema)` → P4 `feat(values)` → P5 `feat(contract)` → P6 `feat(cli)` → P7 `test(eval)` → P8 `docs: 자기 검사·평가 결과`.
실측: unittest **560/560**, 동결 코퍼스 **34/34**(false_pass_rate 0.0), 외부 감사 코퍼스 105건 **OK 99 · DIFF 6 · MISS 0 · false_pass 0**, 1MB+50claim **1.67초**. 전문 `reports/self-check.md`, `reports/audit-cases.md`.
