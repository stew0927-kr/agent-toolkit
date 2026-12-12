# 픽스처

이 도구의 표면 파서는 `CLAUDE.md`·`AGENTS.md`·`.claude/skills/*/SKILL.md`·`rules/*.md`·`duet.yaml`
**만** 읽는다(§5.1). 그래서 90개 양성 케이스를 한 루트에 몰아 두면 서로 간섭하고
(L007·L005가 모든 케이스에 동반된다), 파일을 표면 밖에 두면 아예 읽히지 않는다.

- `good/`·`bad/`는 `tests/support.py`가 **케이스마다 독립 루트**로 만든다
  (`good_root()`·`case_root()`). 내용은 `support.py`의 `GOOD_*`·`BASE_*` 상수에 있고,
  각 케이스는 `tests/test_lint_rules.py::CASES`·`tests/test_lint_guards.py::CASES`가 정의한다.
- CRLF·BOM·cp949·긴 줄·정션·심볼릭 링크는 **테스트가 임시 디렉터리에서 만든다**
  (바이트 계약을 보존하기 위해서다 — 저장소에 커밋하면 `.gitattributes`가 바꾼다).
- `yaml/`만 정적으로 둔다. `duet.yaml` 부분집합의 성공 예시(`ok.yaml`, 채널 4개)를
  `test_parser.py::PS20`이 실제로 읽는다. 실패 예시(탭·앵커·블록 스칼라·미지 키·중복 키·
  소수·없는 스킬 참조)는 `test_parser.py::PS21~PS29`가 인라인 문자열로 만든다.
