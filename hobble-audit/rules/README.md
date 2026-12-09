# 규칙 팩 오버라이드

`<root>/rules/patterns.json`이 있으면 패키지 정본(`hobble_audit/data/patterns.json`)
대신 그것을 쓴다. 해석 순서(위가 이김):

1. `--rules PATH`
2. `HOBBLE_RULES` 환경변수
3. `<root>/rules/patterns.json`
4. 패키지 정본

스키마는 `hobble-rules/1`이고 8개 `rule_id`가 모두 있어야 한다. 팩을 바꾸면
`scan`이 `rules_hash`를 갱신하고 `gate`가 `HOB-G013`(경고)을 낸다 —
이전 스캔의 finding은 옛 규칙의 것일 수 있기 때문이다.
