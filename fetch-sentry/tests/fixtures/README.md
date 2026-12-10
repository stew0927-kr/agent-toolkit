# fixtures

이 폴더의 파일은 **사람이 열어 보는 표본**이다. 테스트는 `tests/support.build_html()`로
HTML을 메모리에서 만들고(`§14.3-1`), 네트워크를 열지 않는다. 아래 파일들은 README·수동 실행
(`check --html fixtures/html/good-list.html --contract fixtures/contracts/price.json`)용이다.

- `html/good-list.html` — 정상 상품 목록 3개
- `html/empty-list.html` — 앵커는 있으나 필수 필드가 빈 템플릿
- `html/login-wall.html` — 200 OK 로그인 화면
- `contracts/price.json` — 목록 계약(가격)
- `contracts/table.json` — 표 계약(공지)
- `policies/strict.json` — 임계를 조인 정책
- `robots/allow-all.txt`, `robots/disallow-price.txt`, `robots/longest-match.txt`
