"""Failure-code catalog (PLAN §10, v2 §18) + provider audit rules.

Every code the tool can emit is registered here with its stage, default
severity, and a Korean explanation. `explain(code)` is `output-guard explain`.

동의어 정리(v2): `OG215` = W2_QUALIFIER_LOST, `OG208` = W2_DATE_AMBIGUOUS,
`OG217` = I2_SOURCE_UNUSED. 같은 사건에 코드 두 개를 내지 않는다.
`tests/test_codes_covered.py` checks that every catalog code is emitted by at
least one test.
"""

from __future__ import annotations

from .errors import Severity, Stage

SCHEMA = Stage.SCHEMA
VALUES = Stage.VALUES
CONTRACT = Stage.CONTRACT

ERROR = Severity.ERROR
REVIEW = Severity.REVIEW
WARN = Severity.WARN
INFO = Severity.INFO


def _c(stage, severity, title, why, fix):
    return {"stage": stage, "severity": severity, "title": title, "why": why, "fix": fix}


CATALOG: dict[str, dict] = {
    # ------------------------------------------------------------------ 1단
    "OG101": _c(SCHEMA, ERROR, "타입 불일치",
                "값의 JSON 타입이 스키마의 type과 다릅니다. `true`는 integer가 아니고 `1.0`도 integer가 아닙니다(draft-07 의미를 따른 의도적 선택).",
                "모델에 타입을 다시 지시하거나 스키마 타입을 확인하세요."),
    "OG102": _c(SCHEMA, ERROR, "필수 키 누락",
                "스키마 required에 있는 키가 객체에 없습니다.",
                "누락 키를 채우도록 재시도하세요. nullable이 필요하면 스키마를 고치세요."),
    "OG103": _c(SCHEMA, ERROR, "추가 속성 위반",
                "additionalProperties:false인데 스키마에 없는 키가 있습니다.",
                "스키마에 키를 추가하거나 모델 출력에서 제거하세요."),
    "OG104": _c(SCHEMA, ERROR, "enum 위반",
                "값이 enum 목록에 없습니다. 비교는 타입을 구분합니다(`true`≠`1`).",
                "enum 값을 확인하세요."),
    "OG105": _c(SCHEMA, ERROR, "const 위반", "값이 const와 다릅니다.", "const 값을 확인하세요."),
    "OG106": _c(SCHEMA, ERROR, "pattern 불일치", "문자열이 pattern과 매치되지 않습니다(re.search, 비앵커).", "값 형식을 확인하세요."),
    "OG107": _c(SCHEMA, ERROR, "minLength 위반", "문자열이 최소 길이보다 짧습니다. 길이는 코드포인트 수입니다.", "값을 늘리세요."),
    "OG108": _c(SCHEMA, ERROR, "maxLength 위반", "문자열이 최대 길이를 넘었습니다. 바이트가 아니라 코드포인트 수입니다.", "값을 줄이세요."),
    "OG109": _c(SCHEMA, ERROR, "minimum 위반", "값이 최소값보다 작습니다.", "값을 확인하세요."),
    "OG110": _c(SCHEMA, ERROR, "maximum 위반", "값이 최대값보다 큽니다.", "값을 확인하세요."),
    "OG111": _c(SCHEMA, ERROR, "exclusive 범위 위반", "값이 exclusiveMinimum/exclusiveMaximum 경계에 걸립니다.", "경계 값을 확인하세요."),
    "OG112": _c(SCHEMA, ERROR, "multipleOf 위반", "값이 multipleOf의 배수가 아닙니다(Decimal 비교).", "배수를 확인하세요."),
    "OG113": _c(SCHEMA, ERROR, "minItems 위반", "배열 항목 수가 최소보다 적습니다.", "항목을 채우세요."),
    "OG114": _c(SCHEMA, ERROR, "maxItems 위반", "배열 항목 수가 최대를 넘었습니다.", "항목을 줄이세요."),
    "OG115": _c(SCHEMA, ERROR, "uniqueItems 위반", "배열에 중복 항목이 있습니다(깊은 동등성, `1`≠`true`).", "중복을 제거하세요."),
    "OG116": _c(SCHEMA, ERROR, "contains 위반", "contains/minContains/maxContains 조건을 만족하는 항목 수가 맞지 않습니다.", "항목 구성을 확인하세요."),
    "OG117": _c(SCHEMA, ERROR, "minProperties 위반", "객체 속성 수가 최소보다 적습니다.", "속성을 채우세요."),
    "OG118": _c(SCHEMA, ERROR, "maxProperties 위반", "객체 속성 수가 최대를 넘었습니다.", "속성을 줄이세요."),
    "OG119": _c(SCHEMA, ERROR, "dependentRequired 위반", "한 키가 있으면 함께 있어야 하는 키가 없습니다.", "연관 키를 채우세요."),
    "OG120": _c(SCHEMA, ERROR, "propertyNames/patternProperties 위반", "속성 이름이 propertyNames 또는 patternProperties에 맞지 않습니다.", "키 이름을 확인하세요."),
    "OG121": _c(SCHEMA, ERROR, "조합 키워드 실패", "allOf/anyOf/oneOf/not/if-then-else 조건을 만족하지 못했습니다.", "실패한 하위 조건을 확인하세요."),
    "OG122": _c(SCHEMA, ERROR, "$ref 대상 없음", "$ref가 가리키는 대상이 스키마에 없습니다.", "$defs/경로를 확인하세요."),
    "OG123": _c(SCHEMA, ERROR, "스키마 깊이·노드 예산 초과", "스키마 순환·깊이가 예산(깊이 64, 노드 100,000)을 넘었습니다.", "스키마를 단순화하세요."),
    "OG124": _c(SCHEMA, ERROR, "값 깊이·노드 예산 초과", "입력 JSON이 너무 깊거나 커서 검증 예산을 넘었습니다(RecursionError 포함).", "입력 구조를 단순화하세요."),
    "OG125": _c(SCHEMA, ERROR, "유한하지 않은 수", "NaN/Infinity 또는 1e400 같은 유한하지 않은 수입니다.", "표준 JSON 수로 바꾸세요."),
    "OG126": _c(SCHEMA, ERROR, "중복 키", "같은 객체에 같은 키가 두 번 있습니다. json.loads는 마지막 값만 남기고 조용히 버립니다.", "중복 키를 제거하세요."),
    "OG127": _c(SCHEMA, ERROR, "false 스키마", "스키마가 `false`인 위치에는 어떤 값도 올 수 없습니다.", "스키마를 고치거나 값을 제거하세요."),
    "OG140": _c(SCHEMA, ERROR, "미지원 스키마 키워드",
                "이 도구가 모르는 키워드는 \"스키마에 적었는데 아무도 안 보는\" 상태를 만들므로 기본 차단합니다(fail-closed).",
                "키워드를 지우거나 --ignore-unknown-keywords(또는 --lenient)로 WARN 처리하세요."),
    "OG141": _c(SCHEMA, ERROR, "스키마 문법 오류",
                "스키마 자체가 잘못됐습니다: 키워드 값 타입 오류, 깨진 정규식, 위험한(ReDoS) 정규식, 외부 $ref, 미지원 \\p{...} 등.",
                "output-guard explain OG141을 보세요. \\p{L}은 [가-힣]로 바꾸세요."),
    "OG142": _c(SCHEMA, ERROR, "스키마 크기 예산 초과", "스키마 바이트/노드 수가 상한을 넘었습니다.", "스키마를 나누세요."),
    "OG143": _c(SCHEMA, ERROR, "스키마가 아님", "스키마 루트가 객체가 아닙니다(boolean/배열/문자열).", "스키마 문서를 확인하세요."),
    "W1_VACUOUS_SCHEMA": _c(SCHEMA, WARN, "제약 없는 스키마", "강제 가능한 제약이 하나도 없어 아무 값이나 통과합니다.", "type/required/additionalProperties를 추가하세요."),
    "W1_FORMAT_IGNORED": _c(SCHEMA, WARN, "format 미강제", "format은 주석이며 --format-check일 때만 검사합니다.", "값 형식을 진짜로 검사하려면 pattern을 쓰세요."),
    "W1_UNKNOWN_KEYWORD": _c(SCHEMA, WARN, "미지원 키워드(관대 모드)", "관대 모드에서 미지원 키워드를 무시했습니다.", "파이프라인에서는 이 모드를 쓰지 마세요."),
    "W1_BIG_INTEGER": _c(SCHEMA, WARN, "큰 정수", "|값| > 2^53이라 JS 소비자에서 정밀도를 잃을 수 있습니다.", "문자열로 주고받으세요."),
    "W1_OPEN_OBJECT": _c(SCHEMA, WARN, "열린 객체 스키마",
                         "객체 스키마에 additionalProperties가 없어 여분 필드가 무검증으로 통과합니다.",
                         "additionalProperties:false를 기본형으로 쓰세요."),
    "W1_STRICT_INTEGER": _c(SCHEMA, WARN, "integer 의미 차이", "$schema 2020-12는 1.0을 integer로 볼 수 있으나 이 도구는 draft-07 의미로 엄격하게 봅니다.", "정수로 보내세요."),
    "W1_REF_SIBLINGS": _c(SCHEMA, WARN, "$ref 형제 키워드", "draft-07에서는 $ref 형제가 무시되지만 이 도구는 함께 적용합니다.", "초안 의미에 맞게 스키마를 정리하세요."),
    # ------------------------------------------------------------------ 2단
    "OG201": _c(VALUES, ERROR, "금액/수가 원문에 없음", "출력한 수가 원문에 없습니다(날조). 경(10^16) 단위는 v1 미지원입니다.", "모델에 원문 근거를 다시 요구하세요."),
    "OG202": _c(VALUES, ERROR, "금액 불일치", "금액이 원문과 다릅니다(반올림·자릿수).", "원문 값을 그대로 쓰세요."),
    "OG203": _c(VALUES, ERROR, "통화 불일치", "선언한 통화와 원문 통화 표기가 다릅니다.", "통화를 확인하세요."),
    "OG204": _c(VALUES, ERROR, "단위·배수 불일치", "가수는 같지만 만/억 배수가 반영되지 않았습니다(`100` vs `100만원`).", "배수(만/억)를 반영했는지 확인하세요."),
    "OG205": _c(VALUES, ERROR, "부호·방향 불일치", "원문은 감소/음수인데 출력은 증가/양수입니다.", "부호와 방향 필드를 확인하세요."),
    "OG206": _c(VALUES, ERROR, "날짜가 원문에 없음", "출력한 날짜가 원문에 없습니다.", "원문 날짜를 쓰세요."),
    "OG207": _c(VALUES, ERROR, "날짜 불일치", "날짜의 일자·요일·입도가 원문과 다릅니다.", "원문 입도를 확인하세요."),
    "OG208": _c(VALUES, REVIEW, "날짜 표기 모호", "01/02/2026 같은 3분절은 순서를 추측하지 않습니다.", "--date-order로 명시하세요."),
    "OG209": _c(VALUES, ERROR, "고유명사가 원문에 없음", "정규화·조사 처리 후에도 원문에서 찾지 못했습니다.", "이름을 원문 그대로 쓰세요."),
    "OG210": _c(VALUES, ERROR, "URL 불일치", "호스트/경로가 원문 URL과 다릅니다.", "원문 URL을 쓰세요."),
    "OG211": _c(VALUES, ERROR, "식별자 불일치", "식별자가 원문과 다릅니다.", "원문 식별자를 쓰세요."),
    "OG212": _c(VALUES, ERROR, "claim 선언 오류", "claim kind/옵션 조합이 잘못됐습니다.", "claims 파일을 고치세요."),
    "OG213": _c(VALUES, ERROR, "대조할 값이 비었음", "값이 null/빈 문자열인데 필수입니다.", "값을 채우거나 optional:true를 쓰세요."),
    "OG214": _c(VALUES, ERROR, "퍼센트·비율 불일치", "퍼센트 값이 원문과 다릅니다.", "스케일(12.5% vs 0.125)을 확인하세요."),
    "OG215": _c(VALUES, REVIEW, "한정어 손실", "원문에 약/최대/이상 같은 한정어가 있는데 출력에는 없습니다.", "한정어를 보존하거나 사람이 확인하세요."),
    "OG216": _c(VALUES, ERROR, "물리적으로 불가능한 값", "|값| > 1e15입니다. 단위 실수 가능성이 큽니다(경 이상은 v1 미지원).", "단위를 확인하세요."),
    "OG217": _c(VALUES, INFO, "원문에만 있는 수", "원문에는 있는데 출력에 없는 수입니다(참고).", "필요하면 필드를 추가하세요."),
    "OG218": _c(VALUES, ERROR, "부가세 표기 불일치", "부가세 포함/별도 선언과 원문 표기가 반대입니다(1,000원 별도 → 실제 1,100원).", "vat 옵션과 원문을 맞추세요."),
    "W2_NOTHING_CHECKED": _c(VALUES, REVIEW, "검사한 claim 0건", "대조한 값이 없어 아무것도 보증하지 못했습니다. 검사 0건은 PASS가 될 수 없습니다.", "claims를 선언하세요."),
    "W2_RANGE_ENDPOINT": _c(VALUES, REVIEW, "범위 끝점", "원문이 범위(5천만~6천만)이고 값이 끝점 중 하나입니다.", "범위를 필드로 나누세요."),
    "W2_ROUNDED": _c(VALUES, WARN, "반올림 허용", "명시한 반올림 옵션으로 통과했습니다.", "정확한 값을 쓰세요."),
    "W2_DATE_YEAR_OMITTED": _c(VALUES, REVIEW, "연도 생략 날짜", "원문에 연도가 없어 출력의 연도를 확인할 수 없습니다.", "원문에 연도를 명시하세요."),
    "W2_TIME_UNVERIFIED": _c(VALUES, REVIEW, "시각 미확인", "출력에 시각이 있는데 원문 날짜에는 시각이 없어 그 시각을 대조할 수 없습니다(09:00처럼 0이 아닌 시각).", "원문에 시각을 명시하거나 날짜만 출력하세요."),
    "W2_TWO_DIGIT_YEAR": _c(VALUES, REVIEW, "2자리 연도", "원문 연도가 2자리라 세기를 확정할 수 없습니다.", "4자리 연도를 쓰세요."),
    "W2_NEGATION_CONTEXT": _c(VALUES, REVIEW, "부정 문맥", "값 근처에 부정/방향 어휘가 있어 귀속을 확정할 수 없습니다.", "문장 구조를 확인하세요."),
    "W2_MULTIPLE_MATCHES": _c(VALUES, WARN, "같은 값 여러 번", "같은 값이 원문에 여러 번 등장합니다.", "문맥을 좁히세요."),
    "W2_URL_SCHEME": _c(VALUES, REVIEW, "http/https 차이", "스킴만 다릅니다(http↔https).", "원문 스킴을 쓰세요."),
    "W2_TZ_DIFFERS": _c(VALUES, REVIEW, "시간대 다름", "오프셋이 달라 같은 순간인지 확인이 필요합니다.", "시간대를 명시하세요."),
    "W2_COMMAS_MALFORMED": _c(VALUES, WARN, "콤마 표기 이상", "천단위 콤마 표기가 올바르지 않습니다(1,00).", "콤마를 고치세요."),
    "W2_CONTEXT_AMBIGUOUS": _c(VALUES, REVIEW, "문맥 귀속 애매", "어느 항목의 값인지 문맥으로 확정할 수 없습니다.", "항목명을 붙이세요."),
    "W2_SKIPPED_BY_FLAG": _c(VALUES, REVIEW, "값 대조 생략", "--no-crosscheck로 2단을 생략했습니다. PASS가 될 수 없습니다.", "게이트에서는 이 플래그를 쓰지 마세요."),
    "W_ENCODING_FALLBACK": _c(VALUES, REVIEW, "인코딩 추정", "UTF-8로 읽히지 않아 cp949 등으로 추정했습니다. 추정이 틀리면 값 대조가 왜곡됩니다.", "--encoding으로 인코딩을 명시하세요."),
    "W2_SPACE_AMBIGUOUS": _c(VALUES, REVIEW, "공백 천단위", "공백은 천단위 구분자가 아닙니다(`1 000원`).", "콤마를 쓰세요."),
    "W2_VALUE_ATTRIBUTION": _c(VALUES, REVIEW, "값 귀속 불확실", "할인/공제/예약금 같은 다른 금액의 문맥에 있습니다.", "필드 이름을 문맥에 맞추거나 사람이 확인하세요."),
    "W2_PERCENT_SCALE": _c(VALUES, REVIEW, "퍼센트 스케일 불확실", "12.5와 0.125 중 어느 쪽인지 스키마로 판정할 수 없습니다.", "scale을 명시하세요."),
    "W2_DATE_RELATIVE": _c(VALUES, REVIEW, "상대 날짜", "오늘/내일 같은 상대 날짜는 기준 시각에 의존합니다.", "절대 날짜를 쓰세요."),
    "W2_DATE_QUALIFIER": _c(VALUES, REVIEW, "날짜 한정어", "이후/까지/이내 같은 한정어가 붙어 있어 확정할 수 없습니다.", "한정어를 필드로 표현하세요."),
    "W2_NAME_ABBREV": _c(VALUES, REVIEW, "이름 약칭", "서울특별시/서울시처럼 접미가 달라 확정할 수 없습니다.", "정식 명칭을 쓰세요."),
    "W2_NAME_PARTIAL": _c(VALUES, REVIEW, "이름 일부 일치", "원문에 이름의 일부만 있습니다(예: '행복' vs '행복 유한회사').", "전체 이름을 쓰세요."),
    "W2_VAT_UNSPECIFIED": _c(VALUES, REVIEW, "부가세 표기 없음", "vat를 선언했지만 원문에 부가세 표기가 없습니다.", "원문에 표기하세요."),
    "I2_PROSE_SKIPPED": _c(VALUES, INFO, "산문 검사 생략", "60자 초과 산문은 auto 모드에서 검사하지 않습니다.", "필요하면 claims로 선언하세요."),
    # ------------------------------------------------------------------ 3단
    "OG301": _c(CONTRACT, ERROR, "합계/차 불일치", "항목 합과 목표 값이 다릅니다.", "항목과 총액을 맞추세요."),
    "OG302": _c(CONTRACT, ERROR, "날짜 순서 위반", "시작일이 종료일보다 늦습니다.", "날짜 순서를 확인하세요."),
    "OG303": _c(CONTRACT, ERROR, "금지어 발견", "계약에서 금지한 표현이 있습니다.", "표현을 바꾸세요."),
    "OG304": _c(CONTRACT, ERROR, "필수 값 정책 위반", "null/\"\"/[]/{} 또는 0 정책을 위반했습니다.", "값을 채우세요."),
    "OG305": _c(CONTRACT, ERROR, "유일성 위반", "중복된 값이 있습니다.", "중복을 제거하세요."),
    "OG306": _c(CONTRACT, ERROR, "조건-결론 위반", "if 조건이 참인데 then 결론이 거짓입니다.", "필드를 맞추세요."),
    "OG307": _c(CONTRACT, ERROR, "업무 범위 위반", "값이 업무 상한/하한을 벗어났습니다.", "값을 확인하세요."),
    "OG308": _c(CONTRACT, ERROR, "미지원 규칙 타입", "모르는 규칙 타입은 건너뛰지 않고 차단합니다.", "규칙 타입을 고치세요."),
    "OG309": _c(CONTRACT, ERROR, "규칙 경로 0건", "규칙이 가리키는 대상이 없습니다(\"검사했는데 없어서 통과\" 금지).", "경로를 고치거나 allow_missing을 쓰세요."),
    "OG310": _c(CONTRACT, ERROR, "구성비 합 ≠ 100", "퍼센트 구성비 합이 100이 아닙니다.", "구성비를 맞추세요."),
    "OG311": _c(CONTRACT, ERROR, "통화 혼재", "한 배열/필드에 통화가 섞였습니다.", "통화를 통일하세요."),
    "OG312": _c(CONTRACT, ERROR, "규칙/선언 문법 오류", "규칙 파일이나 claims 선언이 잘못됐습니다.", "문법을 확인하세요."),
    "OG313": _c(CONTRACT, ERROR, "경로 표현식 미지원", "경로에 지원하지 않는 문법이 있습니다(`*`/`[*]`만 허용).", "경로를 고치세요."),
    "W3_NO_RULES": _c(CONTRACT, WARN, "규칙 0개", "3단이 아무것도 검사하지 않았습니다.", "--strict에서는 차단됩니다."),
    "W3_NOT_FAIL_CLOSED": _c(CONTRACT, WARN, "fail_closed:false", "규칙 파일이 fail-closed를 끄고 있습니다.", "fail_closed를 켜세요."),
    "W3_TOLERANCE_USED": _c(CONTRACT, WARN, "허용오차 사용", "허용오차로 통과했습니다.", "오차를 줄이세요."),
    # ------------------------------------------------------------------ 입출력·내부
    "OG401": _c(SCHEMA, ERROR, "파일 읽기 실패", "파일이 없거나 읽기/인코딩에 실패했습니다.", "경로와 인코딩을 확인하세요."),
    "OG402": _c(SCHEMA, ERROR, "잘못된 JSON", "JSON 문법 오류, NaN/Infinity, 제거 실패한 BOM입니다(BOM은 원래 제거 후 파싱).", "표준 JSON으로 바꾸세요."),
    "OG403": _c(SCHEMA, ERROR, "객체가 아님", "스키마/입력 문서의 루트가 객체가 아닙니다.", "형식을 확인하세요."),
    "OG404": _c(SCHEMA, ERROR, "2단 필수인데 원문 없음", "원문 없이 통과시키는 것은 이 도구의 존재 이유를 지우는 일입니다.", "--source를 지정하세요."),
    "OG405": _c(SCHEMA, ERROR, "상충하는 플래그", "함께 쓸 수 없는 플래그입니다(--no-crosscheck에는 --allow-incomplete 필요).", "플래그를 확인하세요."),
    "OG406": _c(SCHEMA, ERROR, "크기·건수 상한 초과", "원문/이슈/패턴 입력이 상한을 넘었습니다.", "입력을 줄이거나 상한을 조정하세요."),
    "OG407": _c(SCHEMA, ERROR, "옵션 값 오류", "--now/--tz/--date-order 등 옵션 값이 잘못됐습니다. 미지원 IANA 시간대도 여기입니다.", "지원 목록을 확인하세요."),
    "OG408": _c(SCHEMA, WARN, "$schema 버전 미확인", "선언한 $schema를 모르므로 subset 기준으로 계속합니다.", "$schema를 확인하세요."),
    "OG501": _c(SCHEMA, ERROR, "내부 예외", "도구 내부 예외입니다. 절대 PASS로 바꾸지 않습니다.", "버그를 보고하세요."),
}


def spec(code: str) -> dict:
    return CATALOG.get(code, _c(SCHEMA, ERROR, code, "등록되지 않은 코드입니다.", "카탈로그를 확인하세요."))


def severity_of(code: str) -> Severity:
    return spec(code)["severity"]


def stage_of(code: str) -> Stage:
    return spec(code)["stage"]


def explain(code: str) -> dict:
    item = spec(code)
    return {
        "code": code,
        "stage": item["stage"].value,
        "severity": item["severity"].value,
        "title": item["title"],
        "why": item["why"],
        "fix": item["fix"],
    }


ALL_CODES = tuple(CATALOG)


#: provider structured-output constraint behavior (checked 2026-10; PLAN §4.5)
PROVIDER_RULES = {
    "gemini": {
        "enforced": [
            "type", "required", "enum", "minimum", "maximum", "items", "minItems",
            "maxItems", "additionalProperties", "properties", "nullable", "format",
        ],
        "dropped": ["minLength", "maxLength", "minProperties", "maxProperties",
                    "uniqueItems", "contains", "minContains", "maxContains",
                    "pattern", "multipleOf", "$ref"],
        "rejected": ["patternProperties", "propertyNames", "dependentRequired",
                     "allOf", "anyOf", "oneOf", "not"],
    },
    "openai": {
        "enforced": ["type", "required", "enum", "additionalProperties", "items",
                     "$defs", "anyOf", "allOf", "minimum", "maximum", "minItems",
                     "maxItems", "pattern", "format"],
        "dropped": ["minLength", "maxLength", "minProperties", "maxProperties",
                    "uniqueItems", "oneOf"],
        "rejected": ["not", "if", "then", "else", "dependentRequired"],
    },
    "none": {"enforced": [], "dropped": [], "rejected": []},
}
