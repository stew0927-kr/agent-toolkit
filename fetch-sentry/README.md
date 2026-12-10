# fetch-sentry

**수집은 "0건 성공"으로 끝난다.** 사이트가 개편되면 셀렉터가 0건을 돌려주고, 세션이 만료되면
로그인 페이지가 200 OK로 오고, 적응형 매칭은 다른 상품의 가격을 자신 있게 긁는다.
`cron-guard`는 "돌았나", `run-journal`은 "어디까지 갔나"만 안다. `fetch-sentry`는 수집
결과(HTML·JSON·CSV)를 **계약(contract)** 과 대조해 **각각 다른 종료 코드**로 판정하고,
판정·앵커·추출값을 **SQLite WAL 원장 + 해시 체인**에 남기는 오프라인 게이트다.

**무엇을 막는가**

- **0건 성공**: `item_count < min_items`는 실패다(exit 11).
- **200 OK 로그인 화면**: 로그인 폼·로그인 리다이렉트·캡차·JS 챌린지를 도달 실패로 판정한다(exit 13).
- **조용한 드리프트**: 기준선 대비 건수 ±30%·앵커 Jaccard 0.70·구조 해시를 잰다(exit 14).

**수집을 대신하지 않는다.** 페이지를 가져오는 것은 호출자(또는 `--url` 한 번)이고, 이 도구는
"들어온 내용이 계약을 지켰는가"를 결정론으로 판정한다. Python 3.10+ **표준 라이브러리만** 쓴다
(외부 패키지 0).

---

## 1. 설치 없이 실행

```bash
# 1) 자체 진단 (네트워크 0)
python -m fetch_sentry selftest          # S01~S12
python -m fetch_sentry doctor            # D01~D19

# 2) 계약으로 한 번 판정
python -m fetch_sentry check --target price-watch \
    --html fixtures/list.html --contract contract.json --save-snapshot snapshots

# 3) 이력·체인·아티팩트
python -m fetch_sentry history --target price-watch --last 20
python -m fetch_sentry verify-chain
python -m fetch_sentry history --target price-watch --last-artifact
```

`bin/fetch-sentry`(POSIX)와 `bin/fetch-sentry.cmd`(Windows) 런처도 있다. 설치하려면
`pip install .` — `[project.scripts] fetch-sentry`가 등록된다.

## 2. 계약 작성법

**최소 계약**(필드 1개):

```json
{"name": "notice", "kind": "html-list", "item_anchor": "li.notice",
 "fields": {"title": {"type": "text", "required": true, "selector": ".title"}}}
```

**목록 계약**(부록 C.1 예):

```json
{
  "name": "price-watch", "kind": "html-list", "min_items": 3, "max_items": 50,
  "item_anchor": "li.product",
  "fields": {
    "title": {"type": "text", "required": true, "selector": ".title", "jsonld_path": "name"},
    "price": {"type": "money", "required": true, "currency": "KRW", "reject_zero": true,
              "selector": ".price", "meta_key": "product:price:amount",
              "jsonld_path": "offers.price"},
    "url":   {"type": "url", "required": false, "selector": "a", "attr": "href"}
  },
  "blocked_markers": ["로그인이 필요", "접근이 제한"],
  "robots": "strict", "max_age_hours": 36,
  "extraction_order": ["jsonld", "meta", "selector", "regex"],
  "snapshot": "on-fail"
}
```

`item_count`는 **앵커 수가 아니라 "필수 필드가 하나 이상 채워진 항목 수"** 다(D4). 그래서:

| 페이지 | `anchor_count` | `item_count` | 판정 |
|---|---|---|---|
| 상품 12개, 이름+가격 모두 있음 | 12 | 12 | OK |
| 상품 12개, 3개는 가격만 있는 광고 배너(필수 0) | 12 | 9 | OK(min 1이면) |
| 앵커 12개, 전부 빈 템플릿 | 12 | 0 | `F001(zero)` |
| 앵커 12개, 가격이 전부 `가격문의` | 12 | 12 | `F002` + `F016` (EMPTY 아님) |

## 3. 추출 순서 사슬과 "어느 단계가 죽었나"

`jsonld → meta → selector → regex` 순으로 시도하고, 처음으로 **유효한 값**이 나온 단계를 쓴다.
계약 `extraction_order`로 재배열할 수 있지만 selector를 jsonld보다 앞에 두면 경고가 남는다.

리포트의 `metrics.methods`가 필드별로 **어느 단계에서 값이 나왔는지** 센다
(`{"title": 12, "price": 9, "_items": 12}`). `price`가 9/12라면 3개는 selector가 아니라
meta/regex에서 나온 것이고, selector 경로가 부분적으로 깨졌다는 신호다.

## 4. 종료 코드 표

| exit | verdict | 뜻 | cron-guard가 볼 것 | 호출자가 할 일 |
|---|---|---|---|---|
| `0` | OK | 계약을 지켰다 | 성공 | 없음(기준선 갱신) |
| `11` | EMPTY | `item_count < min_items` | 실패 | 셀렉터·계약 확인, `--save-snapshot`으로 본문 열기 |
| `12` | PARTIAL | 필수 필드가 일부/전부 빔 | 실패 | `findings[].field`·`item_index` 확인 |
| `13` | BLOCKED_PAGE | 도달 실패(HTTP·로그인·캡차·봇) | 실패 | **재시도 금지**, 사람이 본문 확인 |
| `14` | DRIFT | 기준선 대비 건수·앵커·구조 변동 | 실패 | `history --drift`, 의도된 개편이면 `baseline set` |
| `15` | SUSPECT | 값 이상(0원·통화·범위·동결·중복·자리표시, 다른 finding이 있을 때만 노후) | 비정상 종료 | 정당하면 `--accept`(사유 40자) |
| `16` | POLICY | robots·호스트·요율로 **요청하지 않음** | 실패 | 고치지 말고 대상에서 제외 |
| `20` | INTEGRITY | 입력·원장 무결성(sha·체인) | 실패 | `verify-chain`, `--expect-head` 확인 |
| `2` | — | 인자·계약·설정 오류 | 실패 | 설정 수정(같은 인자 재시도 무의미) |
| `1` | — | 환경·내부 오류 | 실패 | `--verbose` |

`cron-guard` 매핑 예:

```bash
cron-guard wrap price-watch --timeout 2m --artifact 'snapshots/*.html' \
    -- fetch-sentry check --target price-watch --url "$URL" --save-snapshot snapshots
```

11~16은 "돌았지만 내용이 틀렸다", 20은 "판정의 전제가 깨졌다", 2·1은 "판정 자체를 못 했다".

## 5. 스냅샷 = "산출물 1건 열기"

`--save-snapshot DIR`은 원문 바이트를 **내용 주소**(`<sha256[:16]>.<ext>`)로 저장하고
`fetch_snapshots`에 등기한다. 같은 내용은 한 번만 저장된다.

```bash
fetch-sentry check --target price-watch --url "$URL" --save-snapshot snapshots
fetch-sentry history --target price-watch --last-artifact
# snapshots/a91c3f0d8b7e4122.html
```

사이드카 JSON(`<sha>.json`)에 URL·상태·계약·run 정보가 남아 증거가 스스로를 설명한다.
파일은 POSIX `0o600`이고 `os.replace`로 원자적으로 쓴다.

## 6. robots 정책 3단과 요율

| `robots` | robots.txt 확인 | Disallow일 때 |
|---|---|---|
| `strict`(기본) | 한다 | **요청하지 않는다** → exit 16, `called=false` |
| `warn` | 한다 | 요청은 하되 `F018(WARN)` + 기본적으로 16 |
| `off` | 안 한다 | 판정 계속(`--url`에서만, `--reason` 20자 필수) |

- RFC 9309의 **최장 일치**를 직접 구현하고(정규식 미사용), `urllib.robotparser`와 교차 검증해
  더 제한적인 쪽(`robots.crosscheck=restrictive` 기본)을 따른다. 불일치는 `robots_disagreement` 경고.
- robots 404 → 허용, 401/403 → 전면 금지, **5xx·무응답 → 전면 금지**(RFC 9309 §2.3.1.4).
- robots.txt의 리다이렉트는 **같은 호스트만 최대 3회** 따라가고(홉마다 SSRF 재검증, `https→http` 강등·루프 거부),
  다른 호스트로 넘어가면 `robots.on_unavailable`(기본 전면 금지)을 따른다.
- 모르는 `Content-Encoding`(br·zstd 등)은 빈 페이지로 읽지 않는다 — `F003(encoding)` exit 13.
- 호스트당 최소 간격(`network.min_interval_s`, 기본 2초)과 `crawl-delay`는 원장
  `fetch_robots.last_fetch_at`으로 **프로세스 간** 강제한다(기다리지 않고 `F020` + `retry_after_s`).

## 7. 이웃 도구와의 경계

| 도구 | 이 도구가 하는 일 / 하지 않는 일 |
|---|---|
| `cron-guard` | "돌았나"는 cron-guard, "내용이 맞나"는 여기. 11~16이 실패로 보이는 것이 계약 |
| `circuit-guard` | HTTP 타임아웃·재시도·서킷은 circuit-guard. `--url`은 **단발 1회**, 재시도 0회 |
| `run-journal` | `--format journal --out F`가 `step/intent/complete` 3줄 재료를 낸다 |
| `output-guard` | 값 대조의 원리만 공유, 코드·스키마 공유 없음 |
| `merge-gate` | 종료 코드 규약(0/10/20)을 빌리지 않는다 — 11~16을 쓴다 |

코드·DB를 공유하지 않는다. 연동은 `--json` 출력과 (선택) `--out` 파일뿐이다.

## 8. 원장

`application_id`(`'FSNT'`) + `user_version` + `meta.schema_version`으로 자기 것임을 증명하는
SQLite WAL 원장 하나(`.fetch-sentry/ledger.db`).

- **10표·3뷰·21트리거**: `fetch_runs`·`fetch_extracts`·`fetch_findings`·`fetch_contracts`·
  `fetch_snapshots`·`fetch_robots`·`audit_events`는 UPDATE/DELETE가 트리거로 막힌다.
  예외는 `fetch_baselines`(UPDATE만, DELETE 금지)와 `fetch_targets`(계약·url·enabled·retired_at·note만).
- **해시 체인** `fs-chain/1`: 길이 접두 + 필드명 + `event_id`/`chain_version`. `verify-chain`이
  재계산하고, `check`는 기록 **전에** 테일을 검증한다(깨졌으면 기록 거부, exit 20).
- **`--expect-head`**: 원장 밖에 고정한 머리와 대조한다. 테일 검증만으로는 과거 재작성을 잡지 못한다.
- 시각은 **UTC `...Z`** 로만 저장하고(DDL GLOB CHECK), text 렌더에서만 `+09:00`.

## 9. 알려진 한계 (13항목)

1. **JS를 실행하지 않는다.** SPA·무한 스크롤·클라이언트 렌더 페이지는 받은 HTML만 본다.
2. **로그인 뒤 페이지는 수집하지 않는다.** 쿠키를 쓰지 않는다. 세션 HTML을 `--html`로 넣는 것이 올바른 사용이다.
3. **적응형 셀렉터가 없다.** 개편되면 0건·드리프트로 **시끄럽게** 실패한다(설계 목표).
4. **차단 시그니처는 목록이다.** 새 챌린지 문구는 미탐으로 0건이 된다 — `--save-snapshot`으로 본문을 열어 어휘를 추가한다.
5. **JSON-LD는 부분 지원**이다(`Product`·`Offer`·`AggregateOffer.lowPrice`·`ItemList`·`@graph`). 그 밖의 스키마는 `jsonld_path`로 명시한다.
6. **금액 로케일은 모호할 수 있다.** `1,230`↔`1.230`은 계약 `currency`·`decimal_style`로 좁히고, `auto` 추론은 `unit`에 남긴다(`(sep-inferred)`).
7. **표 헤더 매핑은 명시적이다.** `header_map`·정확 일치·정규화 일치 세 단계뿐이고, `colspan`/`rowspan`이 섞이면 열이 밀려 PARTIAL이 정상이다.
8. **드리프트 임계(±30%·0.70)는 캘리브레이션 전 값**이다. 실제 대상 2~3개를 2주 관찰해 조정한다.
9. **체인은 서명이 아니다.** `--expect-head`를 원장 밖(CI 변수·커밋 메시지)에 고정해야 교체를 잡는다.
10. **MIME·charset을 신뢰하지 않지만 항상 옳다는 보장도 없다.** 잘못된 charset은 `FS-S003`으로 막고, 추측 디코딩은 `--allow-cp949`만 허용한다.
11. **차단 문구 스캔은 앞 `limits.max_ngram_chars`(200k자)까지만 본다.** 아주 긴 페이지 끝의 문구는 13이 아니라 11로 나타난다.
12. **계약 정규식 하나가 재앙적이면 프로세스가 끝나지 않는다.** `re`는 단일 호출을 중단할 수 없어 바깥 시한(`cron-guard --timeout`)이 유일한 방어다. 운영에서는 정규식 대신 selector를 쓴다.
13. **robots 교차 검증의 기본(`restrictive`)은 CPython 쪽 버그로 허용된 페이지를 막을 수 있다.** `robots_disagreement` 경고가 잦으면 `robots.crosscheck=rfc`로 바꾸고 근거를 감사에 남긴다.

## 부록

- **기본 정책 전문**: `fetch_sentry/data/policy.default.json` (임계·상한·어휘·UA·타임아웃 전부 데이터)
- **시그니처 어휘**: `fetch_sentry/data/signals.blocked.txt`, `signals.placeholder.txt`
- **계약 예**: `fetch_sentry/data/contracts/example-price.json`, `example-table.json`
- **CLI JSON 스키마**: `{"schema":"fs-cli/1","ok":bool,"command":str,"exit":int,"data":{…}}`, 실패면 `data` 대신 `error`
- **CI 연결**: `verify-chain --json`의 `head`를 저장소 밖에 남기고 다음 실행에 `check --expect-head`로 넣는다

```bash
python -m unittest discover -s tests -p "test_*.py"   # 419 tests, 네트워크 0
python -m fetch_sentry selftest                       # S01~S12
python -m fetch_sentry doctor                         # D01~D19
```
