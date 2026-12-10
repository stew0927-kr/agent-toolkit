# fetch-sentry 구현 계획 (v1.0 확정 계약)

> **한 줄**: 수집은 **"0건 성공"** 으로 끝난다 — 사이트가 개편되면 셀렉터가 0건을 돌려주고, 세션이 만료되면 로그인 페이지가 200 OK로 오고, 적응형 매칭은 다른 상품의 가격을 자신 있게 긁는다. `cron-guard`는 "돌았나", `run-journal`은 "어디까지 갔나"만 안다. `fetch-sentry`는 수집 결과(HTML·JSON·CSV)를 **계약(contract)** 과 대조해 `0 OK / 11 EMPTY / 12 PARTIAL / 13 BLOCKED_PAGE / 14 DRIFT / 15 SUSPECT / 16 POLICY` 를 **각각 다른 종료 코드**로 내고, 판정·앵커·추출값을 **SQLite WAL 원장 + 해시 체인**에 남기는 오프라인 게이트다. **수집을 대신하지 않는다.** 페이지를 가져오는 것은 호출자(또는 `--url` 한 번)이고, 이 도구는 **"들어온 내용이 계약을 지켰는가"** 를 판정한다.
>
> **근거(1차, `repos/tech-archive/` 문서 7건 — 2026-12-11 조사)**:
> - `00-threads-automation-inbox/2026-12-03-apps-script-price-watch.md` — "진짜 리스크는 쿼터가 아니라 **HTML 구조 변경으로 조용히 0원이 되는 파싱**", 추출 순서 **① schema.org JSON-LD `offers.price` ② OpenGraph/메타 ③ 정규식**, **연속 3일 실패 = `점검 필요`**, "추출 실패를 0원으로 저장하지 말 것".
> - `00-threads-automation-inbox/2026-12-05-scrapling-adaptive-selectors.md` — 적응형 매칭은 휴리스틱이라 **엉뚱한 값을 조용히 긁는다** → "찾았다"를 신뢰하지 말고 **값 검증을 뒤에** 붙인다.
> - `00-threads-automation-inbox/2026-12-03-changedetection-selfhost.md` — 변경 감지의 실패 형태는 **노이즈와 0건**이다(빈 결과가 예외로 오지 않는다).
> - `00-threads-automation-inbox/2026-12-05-jina-reader-webfetch.md` — 키 없이 **20 RPM·평균 7.9초**, **robots.txt 준수는 자동이 아니다**(`X-Robots-Txt`를 켜야 한다), 로그인·유료·`Disallow` 경로는 **대상 아님**.
> - `00-threads-automation-inbox/2026-12-03-playwright-login-session-handoff.md` — **세션 부재 = 로그인 화면**, "로그인 화면이 보이면 즉시 중단·알림", "만료일을 추정하지 말고 **로그인 화면 감지 = 만료**로 판정".
> - `00-threads-inbox/2026-12-02-agent-browser-cli.md` — 브라우저 자동화의 기본값은 **"무제한"**, 도메인 allowlist는 `--cdp`와 **양립 불가** → allowlist는 도구 밖에서 강제되지 않는다.
> - `00-threads-automation-inbox/2026-12-05-unattended-run-recovery.md` — 실패는 예외가 아니라 **"없음"** 으로 온다. **3중 계측** = ① 마지막 성공 ping ② **입출구 건수 대조** ③ **산출물 1건 열기**. "0건·2회 연속 실패·건수 불일치·끝나지 않은 실행" 네 가지만 울린다.
>
> 근거(2차): `repos/agent-toolkit/docs/TECH_COMBO_2026-12-11.md` §3.2·§5.2 — 후보 9개 중 **2위(8.35점)** 로 선정된 도구의 조사 스펙. 이 문서는 그 스펙을 **구현 가능한 계약**으로 확장한 것이며, 원 스펙과 갈라지는 지점은 §0.6에 전부 적었다.
>
> **문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 DDL·시그니처·판정 순서·종료 코드·정책 키·오류 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 **코드를 먼저 고치지 말고 이 문서를 고친 뒤** 커밋 메시지에 근거를 남긴다. 계약과 코드가 다르면 계약이 이긴다.
>
> **버전**: **v1.1**(2026-12-11). v1.0의 작성자 자체 감사 17건(§0.9.1)에 이어, **독립 적대적 감사**에서 **CRITICAL 3 · HIGH 23 · MEDIUM 22**를 찾아 본문에 반영했다(§0.9.2 — DDL·JSON은 실제 실행으로 확인). 남은 위험은 §0.9.4에 있다.
>
> **읽는 순서(구현자)**: §0(범위·결정) → §3(데이터 모델·계약 스키마) → §4(원장 DDL·체인) → §5(판정 계약·종료 코드) → §6(추출기) → §7(탐지 규칙 F001~F021) → §8(기준선·드리프트) → §10(CLI) → §14(테스트) → 부록 B(기본 정책)·C(계약 예·정규식 전문).
>
> **지금 하지 않는 것**: 코드·테스트·픽스처·README를 만들지 않는다. **이 파일 하나만** `repos/agent-toolkit/fetch-sentry/docs/PLAN.md`에 쓴다. `compaction-gate/`와 기존 13개 도구, `docs/TECH_COMBO_2026-12-11.md`는 **읽기만** 한다. 커밋·푸시·CI 등록도 하지 않는다(메인에서 일괄 처리).
>
> **왜 게이트인가(설계 신념)**: 수집 파이프라인을 만드는 일은 쉽고, **조용히 틀리는 일**이 어렵다. 실패는 예외로 오지 않는다 — 빈 배열, 빈 표, 200 OK 로그인 화면, 기본값 0원. 그래서 이 도구가 결정론으로 답할 수 있는 것은 네 가지뿐이다 — ① **도달**(차단·로그인·캡차 페이지가 아닌가) ② **건수**(계약이 요구한 최소 개수가 들어왔나) ③ **값**(필수 필드·타입·범위·통화가 맞나) ④ **형태**(기준선 대비 앵커·구조가 ±30% 안에 있나). 그 네 가지 밖의 판단("이 가격이 시장가로 타당한가")은 **하지 않는다** — 그 자리는 사람의 몫이고, 이 도구는 그 판단에 **증거**를 붙인다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| **G1** | **계약(JSON)** 을 단일 판정 기준으로 삼는다: `min_items`·`max_items`·`item_anchor`·`fields`(필수·타입·범위·통화)·`blocked_markers`·`robots`·`max_age_hours`·`extraction_order`. 계약은 원장에 **sha256으로 고정**되어 "어떤 계약으로 판정했는가"가 재현된다 | `policy.load_contract`, `fetch_contracts` |
| **G2** | 추출은 **한 가지 방식**이 아니라 **우선순위 사슬**로 한다: `jsonld → meta(og/product) → selector(html.parser) → regex`. 필드마다 어느 단계에서 나왔는지(`method`)를 값과 함께 남긴다 | `extractor.extract`, `FieldValue.method` |
| **G3** | **0건은 성공이 아니다.** `item_count < min_items` 면 `11 EMPTY`. `allow_empty=true` 계약에서만 OK로 낮추되, **연속 빈 결과**가 상한을 넘으면 `F001(sub=empty_streak)`로 **11 그대로** 낸다(15로 승격하지 않는다 — §2.3·§7.1) | `F001`, §7.1 |
| **G4** | **부분 실패를 전체 성공으로 덮지 않는다.** 필수 필드가 일부 항목에서 비면 `12 PARTIAL`(sub: `some_items`), 전부 비면 `12 PARTIAL`(sub: `all_items`). 어느 항목의 어느 필드인지 `item_index`·`field`로 남긴다 | `F002`, §7.2 |
| **G5** | **도달 실패를 값 실패로 오인하지 않는다**: `401/403/429/451/503/999`, 차단 문구, **로그인 폼·로그인 URL 리다이렉트**, 캡차, JS 챌린지(Cloudflare/Akamai)를 각각의 시그니처로 탐지하고 `13 BLOCKED_PAGE` 한 코드 아래 sub_code로 구분한다. **신호는 2단**이다(§5.2): **강**(전송·경로·챌린지 스크립트)은 추출 전에 판정하고, **약**(본문 문구·비밀번호 입력·캡차 위젯)은 **추출 후 `item_count < min_items`일 때만** 차단한다 — 정상 글에 "login"·"캡차"라는 단어가 있다고 차단하지 않는다 | `F003`~`F007`, §7.3~7.7 |
| **G6** | **드리프트를 잰다**: 기준선 대비 ① 항목 수 **±30%** ② 앵커 집합 Jaccard ③ 구조 해시. 셋을 각각 sub_code로 내고 `14 DRIFT` | `F008`~`F010`, §8.2 |
| **G7** | **값 이상(SUSPECT)을 잡는다**: 0원·음수·센티널(999999999·-1), 통화 불일치·통화 소실, 범위 밖, **값 동결**(같은 값 N회), 중복 항목, 자리표시 문구(`N/A`·`가격문의`·`lorem`), 기준선 노후 | `F011`~`F017`, §7.8~7.14 |
| **G8** | **robots.txt를 지킨다.** `Disallow` 경로는 **요청하지 않고** `16 POLICY`. RFC 9309의 **최장 일치**를 직접 구현하고, `urllib.robotparser`와 교차 검증해 **더 제한적인 쪽**을 따른다. `crawl_delay`·호스트별 최소 간격도 원장으로 강제한다 | `F018`~`F020`, `policy.RobotsRules`, §9 |
| **G9** | **로컬 HTML/스냅샷 파일도 같은 계약으로 판정한다**(네트워크 0). 파일 경로는 `--root` 안으로 **봉인**하고, 심볼릭 링크·정션·장치 파일·FIFO를 거부한다 | `extractor.read_local_file`, §12.3 |
| **G10** | **스냅샷 아티팩트**: `--save-snapshot DIR`이 원문 바이트를 **내용 주소(sha256)** 로 저장하고, `history --last-artifact`가 그 경로를 출력한다 = 3중 계측의 **"산출물 1건 열기"** 를 기계화 | `ledger.register_snapshot`, §4.7 |
| **G11** | 상태는 **SQLite WAL 원장** 하나(`.fetch-sentry/ledger.db` 또는 `--db`)에 남고, `application_id`(`'FSNT'`) + `user_version` + `meta.schema_version` 세 곳에서 자기 것임을 증명한다 | `ledger.initialize`, `ledger.identify` |
| **G12** | 원장은 **append-only**다. `fetch_runs`·`fetch_extracts`·`fetch_findings`·`fetch_contracts`·`fetch_snapshots`·`fetch_robots`·`audit_events` **7표**가 `UPDATE`/`DELETE` **트리거로 차단**된다. 예외는 `fetch_baselines`(기준선 갱신, DELETE 금지)와 `fetch_targets`(계약 버전·url·enabled·retired_at·note만 UPDATE 허용) 둘뿐이다 | §4.1 트리거 |
| **G13** | `audit_events`는 **길이 접두 해시 체인**(`fs-chain/1`)으로 변조를 탐지하고, `verify-chain`이 재계산해 어긋나면 **exit 20**(원장 무결성)으로 판정한다. `check`도 기록 **전에** 테일 `limits.chain_verify_tail`개를 검증한다. **`--expect-head`(원장 밖에 고정한 머리)를 `check`·`verify-chain` 둘 다 받는다** — 테일 검증만으로는 과거 재작성을 잡지 못한다(§4.5) | `ledger.append_audit`, `ledger.verify_chain`, `ledger.verify_tail` |
| **G14** | **정책은 데이터**다(`policy.default.json`). 임계·상한·차단 어휘·UA·타임아웃은 전부 정책 키이고, `--set key=value`·`--policy FILE`로 덮는다. 코드에 하드코딩된 임계는 **0개**(테스트 `T-POL-02`가 강제) | `policy.load_policy`, `policy.policy_hash` |
| **G15** | 판정은 **exit 하나**로 닫힌다. 여러 finding이 동시에 나면 **우선순위 표**(§2.2)로 대표 exit을 고르고, 나머지는 `codes[]`·`findings[]`에 **전부** 남긴다 | `detector.choose_exit` |
| **G16** | **멱등**: `check --html` + `--record-once`이 같은 `(target, body_sha256, contract_sha256)`을 이미 기록했으면 **새 run을 만들지 않고** 그 run의 판정을 그대로 낸다(`replayed=true`) | `ledger.find_run_by_input` |
| **G17** | **네트워크는 명시적일 때만**: `--url`일 때만 소켓을 열고, `--html`/`--file`은 **소켓 0**. `FS_OFFLINE=1`이면 `--url`도 `FS-N002`로 거부한다(테스트가 이 모드로 돈다) | `cli._guard_network`, §12.1 |
| **G18** | Windows/Linux 동일 동작: 스트림 UTF-8 재설정, `newline="\n"`, BOM/CRLF/NFC 정규화, 경로 구분자 중립, **DB 연결은 항상 닫고**(파일 잠금 회피), 파일 교체는 `os.replace` + 재시도 | §12.6 |
| **G19** | 입력 상한이 있다(원문 8MiB·압축 해제 32MiB·태그 20만·깊이 200·항목 1,000·필드 50·문자열 512자). **잘린 본문은 판정하지 않는다** — `truncated=true`는 `F003(sub=unreachable, signal=body_truncated)` **exit 13**이다(부분 HTML은 거짓 0건·거짓 드리프트를 만든다). 그 밖의 절단(항목·필드·finding)은 `warnings`·`truncated_*` 플래그로 리포트·원장에 남긴다 | §6.13, §12.4, §7.21 |
| **G20** | 페이지 본문은 **데이터**다. 도구는 그 안의 문장을 지시로 읽지 않고(LLM 없음·JS 없음), 미리보기는 새니타이즈(제어·bidi·zero-width) + 160자 절단 + URL/시크릿 마스킹을 거친다 | `cli.sanitize_preview`, §12.7 |
| **G21** | **SSRF 방어**: `http/https`만, **명시적 거부 대역 표**(사설·루프백·링크로컬·CGNAT·ULA·메타데이터), **IPv4-mapped/NAT64/6to4/Teredo를 IPv4로 풀어** 재판정, **DNS 재바인딩**(연결 후 `getpeername()` 재검증), **리다이렉트 홉마다 IP 고정·재검증·루프 탐지**, `https→http` 강등 금지, 쿠키·인증 미사용 | `extractor.fetch_url`, §12.2 |
| **G22** | `--url`에서 온 URL은 **비밀을 지운 형태**로만 원장·리포트에 남는다(userinfo 제거, `token·key·sig·session·password` 쿼리 파라미터 마스킹) | `models.redact_url`, §12.8 |

### 0.2 하지 않는 일 (명시적 비범위)

- **브라우저가 아니다.** JS를 실행하지 않고, 로그인하지 않고, 쿠키를 쓰지 않는다. Cloudflare·Akamai 같은 **차단 우회는 하지 않는다**(탐지해서 `13`으로 알릴 뿐이다). 문서의 경계: "차단 우회는 우리 경계 밖".
- **LLM이 아니다.** 상품명이 맞는지, 가격이 시장가인지 판정하지 않는다. 정규식·토큰·집합·해시 연산뿐이다.
- **적응형 셀렉터가 아니다.** 유사도 기반 요소 재탐색(fuzzy selector)을 하지 않는다. 그 휴리스틱이 **엉뚱한 값을 조용히** 긁는 것이 이 도구가 존재하는 이유다. 셀렉터가 깨지면 **0건 또는 드리프트**로 시끄럽게 실패해야 한다.
- **`circuit-guard`를 대체하지 않는다.** HTTP 타임아웃·재시도·서킷·벌크헤드는 `circuit-guard`의 일이다. 이 도구는 `--url`일 때 **단발 요청 1회**(정책상 재시도 0회)만 하고 판정한다.
- **`cron-guard`를 대체하지 않는다.** "돌았나"(등록·실행·마지막 성공 ping)는 cron-guard의 일이다. 이 도구는 "**내용이 맞나**"만 본다. 종료 코드 `11~16`이 cron-guard에서 **실패**로 보이는 것이 두 도구를 잇는 계약이다(§1.9.1).
- **`run-journal`·`budgetctl`·`bridge-mem`·`output-guard`를 호출하지 않는다.** 코드 공유·import·DB 공유 **0건**. 연동은 **파일 핸드오프**(§1.9)뿐이다.
- **기억을 쓰지 않는다.** 추출값은 이 도구의 원장에만 남고, 다른 도구의 DB에는 쓰지 않는다.
- **모니터가 아니다.** 상시 실행·스케줄링·알림 발송을 하지 않는다. 알림은 cron-guard/호출자의 몫이다.
- **파싱 실패를 0원·기본값으로 저장하지 않는다.** 계약에 `default`가 있어도 **필수 필드에는 기본값을 쓰지 않는다**(`FieldSpec.default`는 optional 필드에만 허용, §3.2).
- **삭제·수정 명령이 없다.** 판정 행은 append-only다. 잘못된 판정은 **새 `check`**(새 run)나 `--accept`(수용 사유 기록, §2.5)로 다룬다.
- **오탐률 0을 약속하지 않는다.** 기본값은 **정밀도 우선**이고, 놓친 것은 `history --drift`와 `doctor`의 카운트로 드러난다. 그 수치가 다음 계약 개정의 입력이다(§17.3).

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **대상(target)** | 수집 단위. `--target NAME`(예: `price-watch`). 계약 하나와 URL(또는 로컬 파일) 하나에 묶인다. 원장 `fetch_targets` |
| **계약(contract)** | 판정 기준 JSON. `name`·`kind`·`min_items`·`fields`·`blocked_markers`·`robots`·`max_age_hours`·`extraction_order`. §3.2 |
| **문서(doc)** | 이번 실행에 들어온 원문. `--url`이면 응답 바이트, `--html`/`--file`이면 파일 바이트. 정규화 후 `Dom` |
| **앵커(anchor)** | 목록에서 **항목 1개**를 대표하는 HTML 노드. `item_anchor`(예: `li.product`)에 맞는 노드 |
| **앵커 키(anchor key)** | 앵커를 식별하는 안정 문자열. `tag.class#id` + 정규화된 텍스트 해시. `item_keys` 집합의 원소 |
| **구조 해시(structure hash)** | 항목 수·필드 존재 패턴·앵커 태그열을 정규화해 만든 sha256. 드리프트 판정의 3번째 축 |
| **방법(method)** | 값이 나온 단계. `jsonld` > `meta` > `selector` > `regex` > `none` |
| **기준선(baseline)** | 마지막 **OK 실행**의 `item_count`·`anchor_hash`·`structure_sha256`·`item_keys`·필드별 값 통계. 실패한 실행은 기준선을 **갱신하지 않는다** |
| **연속 실패(fail streak)** | `11·12·13·14·16` 이 연속된 횟수. `15 SUSPECT`는 **여기 세지 않는다**(따로 `suspect streak`) |
| **동결(frozen)** | 값이 의미 있게 변하지 않는 상태. `.` 요금·재고처럼 변해야 하는 값에만 계약이 켠다(`fields.<f>.expect_change=true`) |
| **수용(accept)** | finding 하나를 **기록은 남기고 exit 계산에서만** 제외하는 명시적 결정. 사유 40자 필수. **12·14·15만** 가능 |
| **판정(verdict)** | `OK`/`EMPTY`/`PARTIAL`/`BLOCKED_PAGE`/`DRIFT`/`SUSPECT`/`POLICY`/`INTEGRITY`. exit과 1:1(§5.1) |
| **finding** | 규칙 하나가 만든 지적 1건. `finding_id`는 결정적(§3.5) |
| **replay** | 같은 입력(바이트·계약)이 이미 기록돼 있어 **재계산 없이** 그 run의 판정을 내는 것 |

### 0.4 설계 원칙 10개

1. **0건은 실패다.** 단, "원래 비어 있을 수 있는 대상"은 계약이 `allow_empty`로 **명시**한다. 기본은 실패.
2. **도달과 내용을 섞지 않는다.** 차단·로그인·캡차는 값 검증보다 **먼저** 판정하고, 그때는 값 규칙을 돌리지 않는다(가짜 0원으로 오판하지 않기 위해).
3. **우선순위 사슬을 지킨다.** 구조화 데이터(JSON-LD)가 있으면 그것이 정본이고, HTML 셀렉터는 **폴백**이다. 반대로 하면 개편에 강한 경로를 스스로 버린다.
4. **기준선은 성공에서만 갱신한다.** 실패로 기준선을 덮으면 "드리프트 0"이 되어 감지기가 눈이 먼다.
5. **실패는 시끄럽게, 통과는 조용하게.** 애매하면 WARN(15 SUSPECT)이 아니라 **코드를 나눠** 사람이 무엇을 고칠지 알게 한다. 다만 알림은 `11~16`이면 충분하고, `15`는 리포트에만 남긴다(문서: "네 가지만 울리게 좁힌다").
6. **정책이 코드를 이긴다.** 임계·어휘·UA·상한은 데이터다. 코드 상수는 기본 정책 파일을 읽기 위한 폴백이다.
7. **입력은 데이터, 실패는 fail-closed.** 페이지 문장은 지시가 아니다. 손상 원장·깨진 체인·미래 스키마·모르는 정책 키는 **조용히 넘기지 않는다**.
8. **결정성.** 같은 입력 + 같은 계약 + 같은 정책 + 같은 원장 상태 → 같은 판정·같은 finding id·같은 정렬·같은 JSON. `generated_at` 하나만 빼고(`--no-timestamp`).
9. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, 라이브러리 코드에 `assert` 0, `eval`/`exec`/`subprocess` 0.
10. **한 파일 = 한 도구, 코드 공유 금지.** 이웃 도구의 모듈을 import하지 않는다. 계약은 **CLI + 파일 형식**으로만 연결한다.

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (버린 대안) |
|---|---|---|
| **D1** | **계약 JSON이 1급 입력**이고 원장에 sha로 고정된다. 계약 없이는 `check`가 실행되지 않는다(`FS-C001`) | "그냥 파싱해서 몇 개인지 세는" 도구는 0건을 성공으로 부른다. 기준이 없으면 판정이 아니다 |
| **D2** | 추출 순서는 **jsonld → meta → selector → regex**(계약 `extraction_order`로 재배열 가능하되 기본 고정) | 원문 문서가 "이 순서가 가장 안정적"이라고 실측했다. 셀렉터 우선은 개편에 취약하다 |
| **D3** | 셀렉터는 **CSS의 부분집합**만 받는다(`tag`, `.class`, `#id`, `[attr]`, `[attr=value]`, 자손 공백, `>`). `:nth-child`·의사클래스·속성 정규식은 **거부**(`FS-C004`) | 전체 CSS 선택자를 표준 라이브러리로 구현하면 그게 새 버그 표면이 된다. 부분집합이면 `html.parser`로 결정론적으로 매칭된다 |
| **D4** | `item_count`는 **앵커 수**가 아니라 **필수 필드가 하나 이상 채워진 항목 수**다(빈 앵커 제외). 빈 앵커 수는 `anchor_count`로 따로 남긴다 | 광고 배너·구분선이 같은 클래스를 쓰면 앵커 수가 부풀어 EMPTY를 놓친다 |
| **D5** | 도달 실패 코드는 **BLOCKED_PAGE(13) 하나 + sub_code 5종**으로 묶는다 | 로그인·캡차·403을 다른 코드로 나누면 cron 매핑이 5개로 늘고, 호출자가 "무엇을 고칠지"는 sub_code로 충분히 안다 |
| **D6** | 드리프트는 **3축**(건수 ±30% · 앵커 Jaccard 0.70 · 구조 해시)이고, 축마다 sub_code를 낸다 | "구조가 바뀌었다" 한 줄로는 무엇을 고칠지 모른다. 셋은 고치는 방법이 다르다 |
| **D7** | **기준선은 OK에서만 갱신**하고, `drift` 비교는 **직전 OK**와 한다(직전 run이 아님) | 실패가 이어지는 동안 매번 기준선이 흔들리면 드리프트가 사라진다 |
| **D8** | `15 SUSPECT`는 **exit은 내되 실패로 세지 않는다**(fail streak 제외). 대신 `needs_attention` 플래그와 `--strict-values`(SUSPECT→실패)를 둔다 | 값이 정당하게 안 변하는 대상(연 1회 개정 요금)에서 매일 실패가 울리면 아무도 안 본다 |
| **D9** | `--accept`는 **12·14·15만** 내릴 수 있고 사유 40자 필수. `11 EMPTY`·`13 BLOCKED_PAGE`·`16 POLICY`·`20 INTEGRITY`는 **수용 불가** | "빈 결과를 수용"하는 순간 이 도구의 존재 이유가 사라진다 |
| **D10** | robots는 **직접 구현한 RFC 9309 최장 일치** + `robotparser` 교차 검증, **더 제한적인 쪽** 채택 | CPython `robotparser`는 첫 일치 규칙을 쓰고(RFC는 최장 일치), 판정이 라이브러리 버전에 따라 달라진다(§9.2) |
| **D11** | `--url`은 **단발 요청**, 재시도 0회. 타임아웃·서킷은 `circuit-guard`에 위임 | 두 곳에서 재시도하면 차단 사유가 "서킷"인지 "차단"인지 구분되지 않는다 |
| **D12** | 시각은 **UTC(`...Z`)** 로 저장하고 표시만 `+09:00`(기본)로 한다 | Windows에는 tzdata가 없어 `zoneinfo.ZoneInfo("Asia/Seoul")`이 실패한다. 고정 오프셋이 결정론적이다(§12.6) |
| **D13** | 스냅샷은 **내용 주소 파일**(`<sha256[:16]>.<ext>`) + 부가 JSON. 같은 내용은 한 번만 저장 | 같은 페이지를 100번 저장하면 디스크가 아니라 백업이 터진다 |
| **D14** | 미리보기는 **마스킹 + 이스케이프 + 160자**. 본문 텍스트는 원장에 **저장하지 않고** 값(512자 상한)만 저장 | 페이지 본문은 개인정보·광고·스크립트 덩어리다. 값만 있으면 판정 재현에 충분하다 |
| **D15** | 이름 `fetch-sentry` / 모듈 `fetch_sentry` / 오류 접두 `FS-` / `application_id = 0x46534E54`(`'FSNT'`, 1179864660) / DB 기본 `.fetch-sentry/ledger.db` | 저장소 규약(폴더=도구, 하이픈 이름, 언더스코어 모듈) |
| **D16** | **`errors.py`를 만들지 않는다.** 예외 계층·종료 코드 표는 `models.py`에 둔다 | brief가 정한 9파일 구조를 지키고, `models.py`의 "내부 import 0" 규칙도 지킨다 |
| **D17** | **`--fail-fast`가 없다.** 대신 `--strict-values`(SUSPECT를 실패로)와 `--require-snapshot`(아티팩트 없으면 WARN→실패) | "그냥 통과" 플래그는 있으면 상시로 쓰인다. 바꿀 수 있는 것은 **판정의 엄격도**지 **판정의 생략**이 아니다 |
| **D18** | 체인은 `fs-chain/1` — **길이 접두 + 필드명 + `event_id`·`chain_version` 포함** | `"\n".join`은 필드 이동·개행 위조에 약하다(compaction-gate `cg-chain/1`과 **같은 발상, 다른 접두사**) |
| **D19** | 원장에는 **본문을 저장하지 않고** `body_sha256`·크기·앵커·추출값만 저장한다. 본문이 필요하면 `--save-snapshot` | 원장이 곧 개인정보 저장소가 되면 백업·공유가 불가능해진다 |
| **D20** | `check`는 **원장 기록 전에** 체인 테일을 검증하고, 실패하면 `F021 INTEGRITY`(20)로 **기록을 거부**한다 | 원장을 갈아치워 fail streak를 리셋하는 우회를 막는다 |
| **D21** | 종료 코드에 **20 INTEGRITY**를 더한다(brief의 8개 + 1) | 11~16은 "수집 결과"이고 원장 무결성은 결과가 아니다. 섞으면 "내용이 틀렸다"와 "원장이 깨졌다"가 같은 코드가 된다(§0.6-2) |
| **D22** | `--url`의 URL은 **원장에 redact해서** 남기고, 원본은 `args_json`에도 넣지 않는다(호스트+경로만, 쿼리는 키 이름만) | 토큰이 붙은 URL이 원장·CI 로그로 새는 것이 가장 흔한 유출 경로다 |
| **D23** | **`F017 STALE`은 다른 finding이 있을 때만 낸다.** 성공 실행에서는 노후 finding을 만들지 않고 기준선을 갱신한다 | 노후를 단독 finding으로 내면 `last_ok_at`이 갱신되지 않아 **영원히 15**가 되는 자기잠금이 생긴다(§0.9.2 R04) |
| **D24** | 도달 신호를 **강/약 2단**으로 나눈다. 강(상태 코드·로그인 경로·챌린지 스크립트)은 추출 **전**, 약(본문 문구·비밀번호 입력·캡차 위젯)은 추출 **후** `item_count < min_items`일 때만 차단 | 문구 기반 판정을 먼저 하면 "로그인 방법" 글·문의 폼이 있는 정상 페이지가 `13`이 된다(§7.5~7.7) |
| **D25** | 스킴 위반·userinfo는 **사용법 오류 `FS-N001`(2)**, `F019`는 **정책 거부**(`ssrf`·`host_not_allowed`)만 | 같은 입력이 표에 따라 2와 16으로 갈렸다. "내가 잘못 쓴 URL"과 "정책이 막았다"는 다른 층이다 |
| **D26** | `synchronous`·`foreign_keys`·`busy_timeout`은 **모든 연결**에서 설정하고, 읽기 전용 연결만 `Path.as_uri()` + `"?mode=ro"` URI를 쓴다(쓰기는 순수 경로) | `synchronous`는 **연결 단위** pragma다. init에서만 걸면 이후 쓰기 연결은 NORMAL이 되어 `FULL` 내구성 주장이 거짓이 된다(§4.3) |
| **D27** | robots `5xx`·무응답은 **전면 disallow**(RFC 9309)이고, `robotparser` 교차 검증의 채택 규칙은 정책 키 `robots.crosscheck`(`restrictive` 기본/`rfc`)다 | 5xx에 allow_all은 RFC 위반이며 미탐 방향이다. 교차 검증을 무조건 AND로 두면 CPython의 첫-일치 버그가 RFC 판정을 덮어쓴다(§9.2) |
| **D28** | `max_items`는 **항목 수**(채워진 항목)에 걸린다 — 앵커 수가 아니다. `item_count`의 "채워짐"은 **`absent=False`**(원문이 비어 있지 않음)이고, `invalid`는 채워짐에는 포함하되 `F002`에서는 결측으로 센다 | "앵커 수"에 걸면 광고 배너가 많은 페이지에서 **진짜 항목이 잘려** 거짓 EMPTY가 난다. "유효한 값"으로 세면 `가격문의`만 있는 페이지가 EMPTY가 되어 **PARTIAL을 덮는다**(§5.4) |
| **D29** | 금액 `auto`는 **"한 구분자 + 뒤 3자리 = 천단위"** 규칙을 쓰고(통화 무관), `F011`은 **`type=money` 전용**(`number`는 `reject_zero=true`일 때만 0을 본다) | 규칙과 표가 `1,230` EUR에서 서로 다른 값을 냈다. `zero_sentinels`에 0이 있어 수량 0이 오탐이 났다(§6.10·§7.11) |
| **D30** | `baseline set --from-run N`은 그 run의 finding이 **수용 가능 코드(12·14·15)뿐**이면 허용하고 사유 40자를 요구한다. 11·13·16·20이 있으면 `FS-L021` | "exit 0만" 요구는 **드리프트를 승인하는 유일한 경로**를 막았다(§10.5·§8.3) |
| **D31** | **잘린 본문 = 도달 실패(13).** §2.4·§6.13·§7.21·§12.4가 같은 규칙을 말한다 | v1.0의 §2.4만 "판정 계속"이라 서로 반대였다(§0.9.2 R02) |

### 0.6 원문·조사 스펙과 갈라지는 지점 (모두 의도적)

1. **`register`/`drift`/`open` 명령을 없앴다.** TECH_COMBO §5.2는 `register`·`drift`·`open`을 별도 명령으로 두었지만, brief가 정한 7명령(`check`·`baseline`·`history`·`verify-chain`·`selftest`·`doctor`·`init`)으로 표면을 줄였다. `register`는 `init --register`, `drift`는 `history --drift`, `open`은 `history --last-artifact`가 대신한다(§10.2).
2. **종료 코드 `20 INTEGRITY`를 더했다.** brief의 8개(0·11~16·2)에 **하나를 추가**했다. 이유: `verify-chain`의 실패와 "본문 sha 불일치"는 **수집 결과가 아니라 원장·입력 무결성**이다. 11~16 중 하나로 밀어 넣으면 "다시 긁으면 되는 실패"와 "원장을 믿을 수 없다"가 같은 코드가 된다. **11~16의 의미는 brief 그대로**이고, 추가는 20 하나뿐이다.
3. **`13 BLOCKED_PAGE`를 5개 sub_code로 통합했다.** 조사 스펙은 "로그인 리다이렉트 200 OK"를 별도 항목으로 강조했지만, 종료 코드를 늘리지 않고 `login_wall` sub_code로 구분한다(D5). 리포트에는 `signal`(예: `password_input`, `cf_challenge`, `http_429`)이 남아 무엇을 고칠지 알 수 있다.
4. **"적응형 셀렉터"를 넣지 않았다.** 문서는 Scrapling의 유사도 재탐색을 소개하며 "우리 경로에 지금 도입하면 조용한 오답만 늘 수 있다"고 결론한다. 이 도구는 **엄격한 셀렉터 + 드리프트 감지**를 택했다. 개편되면 **시끄럽게 실패**하는 것이 목표다.
5. **`min_items`의 기본을 1로 두었다.** 계약이 비우면 `FS-C002`(설정 오류)가 아니라 **기본 1**로 동작한다 — "0건은 실패"가 이 도구의 기본값이다.
6. **`--save-snapshot`의 기본은 off.** 매 실행 저장은 디스크를 먹고, 판정 재현에는 `body_sha256`이면 충분하다. 스냅샷은 **사람이 열어 보는 증거**(3중 계측 ③)일 때만 켠다.
7. **"연속 3일 실패 → 점검 필요"를 `3회`로 일반화했다.** 문서는 하루 1회 수집을 전제로 "3일"이라 썼다. 수집 주기가 다른 대상도 있으므로 **연속 실행 3회**(`attention.fail_streak`)로 두고, 주기 기반 경고는 호출자(cron-guard)의 몫으로 남긴다.
8. **robots `Disallow`를 "요청하지 않음"으로 못 박았다.** 조사 문서는 "robots 준수는 자동이 아니다"라고 경고했다. 이 도구는 판정 **전에** robots를 확인하고, disallow면 **소켓을 열지 않는다**(`16 POLICY`, `called=false`).
9. **`20 RPM` 같은 외부 서비스 요율을 하드코딩하지 않았다.** 특정 리더 서비스의 요율은 정책 키 `rate.*`의 기본값(호스트당 1req/2s)과 다르다. 남의 요율을 우리 기본값으로 박으면 다른 대상에서 전부 오탐이다.
10. **robots `5xx`·무응답은 "허용"이 아니라 "전면 금지"로 했다.** 조사 문서는 "robots 준수는 자동이 아니다"까지만 말했고, v1.0은 5xx에 `allow_all`을 두었다. RFC 9309 §2.3.1.4는 서버 오류 시 **전면 disallow로 가정**하라고 하므로 그쪽을 따랐다(정책 `robots.on_unavailable`로 바꿀 수 있다).
11. **문구 기반 차단 신호를 추출 뒤로 미뤘다.** brief의 "정상 블로그 글에 `login` 단어가 있어도 BLOCKED 오탐이 나면 안 된다"를 만족하려면 차단 판정이 **내용이 들어왔는지**를 알아야 한다(D24). 이 때문에 §5.2의 고정 순서가 v1.0과 다르다.

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **드리프트 임계(±30%·Jaccard 0.70)는 캘리브레이션 전 값이다.** TECH_COMBO §5.2의 "±30%"를 그대로 기본값으로 썼고, 실제 대상 2~3개를 2주 관찰해 조정해야 한다(§17.3).
2. **`robotparser`의 규칙 일치 방식은 버전에 따라 다르다.** CPython 3.10~3.12의 `Entry.allowance`는 **파일 순서 첫 일치**를 쓴다(RFC 9309는 최장 일치). 그래서 우리가 직접 구현하고 교차 검증한다(§9.2). 불일치는 `robots_disagreement` 경고로 남기고, 채택 규칙은 정책 키 `robots.crosscheck`(`restrictive` 기본 = 더 제한적인 쪽, `rfc` = 우리 판정)로 고른다.
3. **JSON-LD의 실제 커버리지는 대상 사이트마다 다르다.** `Product`+`Offer`, `ItemList`+`ListItem`, `@graph` 중첩만 지원하고, 그 밖의 스키마(`AggregateOffer`의 `lowPrice`만 있는 경우)는 **부분 지원**이다. 계약의 `jsonld_path`로 명시해야 한다.
4. **금액 표기의 로케일 모호성은 완전히 풀리지 않는다.** `1,230`과 `1.230`은 통화가 KRW면 둘 다 1230, EUR/de-DE면 `1.230`이 1230이다. `auto`는 "한 구분자 + 뒤 3자리 = 천단위"로 **대부분 맞히고**, 예외 사이트는 계약 `decimal_style`(`comma`|`dot`)로 **명시**한다. 추론한 사실은 `unit`에 남긴다(§6.10).
5. **차단 시그니처는 목록 기반이고 완전하지 않다.** 새 챌린지 문구는 놓친다. 미탐은 `EMPTY`(0건)로 나타나고, 그때 `--save-snapshot`으로 본문을 열어 어휘를 추가하는 것이 운영 절차다(§17.3).
6. **`html.parser`는 브라우저의 오류 복구를 흉내 내지 않는다.** 닫히지 않은 태그·중복 속성·잘못 중첩된 표에서 브라우저와 다른 트리가 나올 수 있다. 그래서 **구조화 데이터(JSON-LD) 우선**이 원칙이고, 셀렉터 경로는 "브라우저와 같은 트리"를 보장하지 않는다고 README에 쓴다. 암시적 `<tbody>`·`<p>` 닫기만은 브라우저와 맞춘다(§6.3).
7. **`--url`은 쿠키·인증을 보내지 않으므로 로그인 뒤 페이지는 수집할 수 없다.** 그 경우 `13 BLOCKED_PAGE(login_wall)`이 정상 동작이다. 세션을 물려받는 것은 `playwright` 계열 호출자의 일이고, 이 도구는 그 HTML을 `--html`로 받아 판정한다(문서: "로그인은 사람이 1회, 자동화는 그 세션을 물려받는다").
8. **원장 체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만들 수 있다. `--expect-head`로 **원장 밖에 고정한 머리**와 대조해야 그 경우가 잡힌다. `verify_tail`만 도는 `check`는 과거 재작성을 잡지 **못한다**(§4.5·§0.9.4-8).
9. **morning-radar 같은 실제 대상에 붙여 본 표본이 아직 없다.** 이 계획의 오탐률은 실측되지 않았다. 구현 직후 공개 HTML 1~2개로 `check`를 돌려 `min_items`·`blocked_markers`를 확정한다(§17.3).
10. **Windows의 8.3 단축 이름·대소문자 비구분**은 경로 봉인 판정을 흔들 수 있다. `os.path.realpath` + `normcase`로 가능한 범위까지만 방어하고, 잔여 위험을 §12.10에 적었다.
11. **`ipaddress.is_private`는 버전에 따라 다르다.** 3.12.16에서는 `::ffff:127.0.0.1`이 `True`지만 3.10·3.11에서는 `False`일 수 있고, `100.64.0.0/10`(CGNAT)은 어느 버전에서도 `False`다. 그래서 SSRF 판정은 **명시적 대역 표 + IPv4 풀기**로 한다(§9.3).
12. **문구 스캔은 앞 `limits.max_ngram_chars`(200k자)까지만 본다.** 아주 긴 페이지 끝의 차단 문구는 놓친다 — `F003`이 아니라 `F001`로 나타난다(§17.1-4의 운영 절차로 어휘·상한을 조정).

### 0.8 brief 5항목 대응표

| brief 항목 | 이 문서 위치 |
|---|---|
| 1. 개요·아키텍처(목적·계약 위반 판정·cron-guard/circuit-guard 연동) | 헤더, §0.1~0.5, §1.2, §1.8, §1.9, §2.1 |
| 2. SQLite DDL 전체(`fetch_runs`·`fetch_targets`·`fetch_baselines`·`fetch_findings`·`fetch_snapshots`·`audit_events` 등, WAL·append-only·해시 체인) | §4.1(전문 SQL), §4.2~4.3(식별·연결), §4.5(체인), 부록 D(ER·불변식) |
| 3. 종료 코드·판정 계약(11~16·2, 추출 순서, ±30% 드리프트, 로그인/CAPTCHA/봇차단, robots, `--save-snapshot`) | §5 전체(표·알고리즘·우선순위), §8.2, §9, §10.3 |
| 4. 모듈·클래스·함수 시그니처와 입출력(9파일 패키지, 7명령) | §1(구조·의존), §3(모델), §6.12, §7.23, §8.2·§8.5, §10.9, §11.3 |
| 5. 보안·이식성·테스트 목록(SSRF·경로 봉인·Windows·ReDoS·대용량·테스트 케이스) | §12 전체, §14 전체(파일별 상세 표, **총 419 케이스**) |

### 0.9 감사 기록

#### 0.9.1 v1.0 작성 중 자체 감사 (17건)

> `compaction-gate` v1.1·`hobble-audit` v1.1과 같은 방식의 **독립 적대적 감사**를 v1.1에서 받았다(§0.9.2). 아래 17건은 작성 중 발견해 **이미 본문에 반영한** 결함이다.

| id | 발견한 결함 | 왜 위험했나 | 반영 |
|---|---|---|---|
| A01 | 여러 finding이 동시에 날 때 **대표 exit** 규칙이 없었다 | `EMPTY`와 `BLOCKED`가 같이 나면 cron이 어느 쪽을 보느냐에 따라 조치가 달라진다 | §2.2 우선순위 표, `detector.choose_exit` |
| A02 | 기준선을 **모든 실행**에서 갱신하도록 썼다 | 실패가 이어지면 기준선이 실패값으로 따라가 드리프트가 0이 된다 | D7, §8.1: OK만 갱신, 비교 상대는 직전 OK |
| A03 | `fetch_runs`에 `UNIQUE(target, body_sha, contract)`를 걸었다 | 같은 페이지를 매시간 긁는 대상에서 **두 번째 실행부터 기록이 거부**되고, 값 동결 감지가 불가능해진다 | §4.1 UNIQUE 제거, 멱등은 `--record-once` + `find_run_by_input`(G16) |
| A04 | robots를 `urllib.robotparser`에만 맡겼다 | 첫 일치 vs 최장 일치는 **다른 판정**을 낸다(§0.7-2) | D10, §9.2 직접 구현 + 교차 검증 |
| A05 | `--accept`가 모든 코드에 열려 있었다 | `EMPTY`를 수용하면 "0건 성공"을 도구가 스스로 허용한다 | D9, §2.5 수용 가능 집합 고정 |
| A06 | 시각을 `+09:00` 로컬로 저장하려 했다 | Windows에 tzdata가 없으면 `zoneinfo`가 죽고, DST 없는 고정 오프셋 추론은 틀린다 | D12, §12.6 UTC 저장 |
| A07 | `str(IntEnum)` 함정 | `f"{Exit.EMPTY}"`는 `"11"`이 아니라 `"Exit.EMPTY"`가 될 수 있어 JSON·비교가 조용히 틀어진다 | §3.1 `_IntEnum` + `int()` 강제, `T-CLI-18` |
| A08 | 전역 `--db`와 서브 `--db` 기본값 충돌 | CI가 엉뚱한 DB에 쓴다 | §10.8 `default=SUPPRESS` + `T-CLI-10` |
| A09 | 계약의 `snapshot_dir`를 그대로 받았다 | `../../etc` 같은 경로로 **원장 밖에 쓰기** | §12.3 봉인 규칙, `T-SEC-08` |
| A10 | 스크랩한 상품명을 그대로 터미널에 출력했다 | `ESC[2J`·bidi로 리포트를 조작할 수 있다 | §12.7 `sanitize_preview`, `T-SEC-14` |
| A11 | 계약 정규식을 그대로 컴파일했다 | `(a+)+$` 하나로 CI가 멈춘다(ReDoS) | §12.5 길이·구조 검사 + 시간 예산, `T-SEC-19` |
| A12 | 압축 응답을 해제 상한 없이 읽었다 | gzip 폭탄(`Content-Encoding`)으로 메모리 고갈 | §12.4 `decompressobj` 증분 + 32MiB 상한 |
| A13 | HTML 엔터티를 두 번 디코딩했다 | `&amp;lt;script&amp;gt;`가 `<script>`가 되어 **없는 차단 문구**를 만들거나 반대로 놓친다 | §6.1 엔터티 1회 디코딩 + 마커 스캔은 **텍스트 노드**만, `T-HTML-24` |
| A14 | JSON-LD의 최상위 배열을 단일 레코드로 읽었다 | 목록이 `item_count=1`이 되어 `min_items=10` 계약이 통과/실패를 뒤집는다 | §6.3 `ItemList`·배열·`@graph` 명시 처리, `T-JLD-02..05` |
| A15 | 금액 `1,230`을 무조건 1230으로 읽었다 | EUR 사이트에서 1.23을 1230으로 읽어 범위 검사를 통과시킨다 | §6.10 `decimal_style`·통화 기반 추론 + `unit`에 표기, `T-VAL-11..14` — **v1.1에서 규칙을 통일**했다(D29): “한 구분자 + 뒤 3자리 = 천단위”(통화 무관), 2자리는 소수 + `(sep-inferred)` |
| A16 | robots.txt 요청을 대상 요청과 같은 요율 예산에 넣었다 | robots 1회 + 대상 1회가 되어 `crawl_delay` 판정이 자기모순 | §9.4 `robots` 요청은 **호스트 예산에서 제외**, `T-ROB-09` |
| A17 | 호스트별 최소 간격을 프로세스 메모리에만 뒀다 | cron은 매번 새 프로세스다 → 간격이 지켜지지 않는다 | §9.5 원장 `fetch_robots.last_fetch_at`로 강제(`BEGIN IMMEDIATE`), `T-ROB-12` |

#### 0.9.2 v1.1 독립 적대적 감사에서 발견해 수정한 결함 (48건)

> 감사 방법: ① §0.9.1이 지적한 5건을 먼저 확인 ② DDL·트리거를 **실제 sqlite3에서 실행**해 제약을 하나씩 찔러 봄(아래 "실증" 표시) ③ 부록 JSON·정규식을 파싱 ④ 본문·테스트·오류 표의 상호 모순을 grep ⑤ 테스트 id·합계 산술 검산 ⑥ stdlib 동작(`ipaddress`·`robotparser`·`as_uri`)을 실제로 돌려 확인.

**CRITICAL**

| id | 결함 | 왜 심각했나 | 반영 |
|---|---|---|---|
| R01 | **OK 실행이 원장에 기록되지 않는다.** `fetch_runs.primary_code`는 `NOT NULL`인데 `choose_exit`은 OK에서 `None`을 돌려준다(실증: `NOT NULL constraint failed`) | 성공이 **첫 기록에서 예외**로 죽는다 — 도구의 정상 경로 전체가 막힌다 | §3.4·§4.4: `record_run`이 `None→''`로 변환, DDL은 `DEFAULT ''`, 불변식 I1을 `primary_code='' ⇔ exit 0`으로 수정, `T-LED-25` |
| R02 | **잘린 본문 처리가 정반대다.** §2.4는 "거부하지 않고 판정 계속", §6.13·§12.4·§7.21은 "13 BLOCKED" | 같은 입력이 어느 절을 읽느냐에 따라 0과 13으로 갈린다. 부분 HTML은 거짓 0건·거짓 드리프트를 만든다 | D31, §2.4 수정, `truncated → F003(unreachable, body_truncated)` 13으로 단일화 |
| R03 | **스킴·userinfo의 종료 코드가 모순.** `FS-N001`(2)·`F019(scheme)`(16)·`T-SEC-02`(16)·§2.4(2)가 서로 다르다 | 같은 `--url file:///…`가 표마다 다른 exit → 호출자 매핑·테스트가 동시에 성립할 수 없다 | D25: 스킴·userinfo는 `FS-N001`(2), `F019`는 `ssrf`·`host_not_allowed`만, §5.3·§7.19·§12.2·`T-SEC-02/03` 수정 |

**HIGH**

| id | 결함 | 왜 심각했나 | 반영 |
|---|---|---|---|
| R04 | **F017 자기잠금.** 노후 finding이 exit 15를 만들고, 15는 기준선을 갱신하지 않으므로 `last_ok_at`이 영원히 늙어 매 실행이 15가 된다 | 한 번 36시간을 건너뛰면 그 대상은 **사람이 손대기 전까지 영구 실패** | D23, §7.17: 성공 실행에서는 F017을 내지 않는다(다른 finding이 있을 때만) |
| R05 | **robots 5xx·무응답에 `allow_all`** | RFC 9309 §2.3.1.4와 반대이며 미탐 방향이다. 서버 오류를 "막지 않음"으로 읽는다 | D27, §9.1·§7.18: 전면 disallow + `robots_unavailable`, 정책 `robots.on_unavailable` |
| R06 | **교차 검증이 무조건 AND(`min`).** CPython의 첫-일치 버그가 RFC 최장 일치를 덮어써 **허용된 페이지를 16으로 막는다** | 정상 대상이 영구 POLICY가 된다(운영자가 "robots가 막았다"고 오해) | D27: 정책 `robots.crosscheck`(`restrictive`/`rfc`), 경고·감사는 항상, `T-ROB-20` |
| R07 | **문구만으로 13.** 로그인·캡차·"Access Denied"가 본문 어디에 있어도 차단 | brief가 콕은 케이스: 정상 블로그 글에 `login`·`캡차` 단어 → BLOCKED 오탐 | D24, §5.2 2단 판정, `T-SIG-39..44` |
| R08 | `max_findings`·`max_items`·`max_field_bytes` 절단이 판정을 바꾸는데 `Metrics`에 `truncated_findings`가 없다 | "300건에서 잘렸다"가 조용히 사라져 감사가 눈이 먼다 | §3.4 `Metrics.truncated_findings`, §10.11 JSON, `T-JDG-32` |
| R09 | `--expect-head`가 `verify-chain`에만 있다 | `check` 경로에서 머리를 고정할 수 없어 과거 재작성 방어가 반쪽 | §10.1·§10.2·§5.2 0번: `check --expect-head` 추가, `F021(sub=head_mismatch)`, `T-CHN-13` |
| R10 | `doctor --fix-chain-len`이 꼬리 삭제의 **유일한 증거를 지운다** | 변조자가 `doctor`를 돌리면 D05가 영원히 사라진다 | §11.1: 사유 40자 + 사전 `verify-chain` + `--expect-head` 대조 실패 시 거부 + `detail={old,new,reason}` 감사 |
| R11 | **`synchronous=FULL`을 init에서만** 설정 | `synchronous`는 연결 단위 pragma다. 이후 쓰기 연결은 NORMAL → `FULL` 내구성 주장이 거짓 | D26, §4.1·§4.3: 모든 연결에서 설정 |
| R12 | **`connect()` 설명이 자기모순**(URI를 쓰지 않는다 vs `as_uri()` URI를 쓴다) | 구현자가 둘 중 하나를 고르면 경로 주입 또는 readonly 실패 | D26, §4.3 재작성: 쓰기=순수 경로, 읽기=`as_uri()+"?mode=ro"`, `file:` 접두·`:memory:`·제어문자 거부 |
| R13 | **`_PinnedHTTPSConnection` 계약이 실행 불가.** `HTTPSConnection.connect()`를 "그대로 쓰되 `server_hostname`만" 바꾸면 `self.host`가 IP라 인증서 검증이 **IP로** 간다 | 구현 실수 시 인증서 검증 실패 또는 (더 나쁘게) 검증 우회 | §12.2 재작성: `self.host`=원 호스트, `_pinned_ip`로 connect만 덮는다, HTTP·HTTPS 둘 다, `T-SEC-21` 단언 |
| R14 | 리다이렉트 절차에 **루프 탐지·홉별 IP 고정·`Location` 상한**이 없다. "최대 5MiB Location"은 그 자체가 헤더 폭탄 | 무한 리다이렉트, 홉 사이 재바인딩, 5MiB 헤더로 메모리 고갈 | §12.2: 8KiB 상한, 홉별 재검증·루프 탐지(방문 URL 집합), 최대 `max_redirects`, `T-SEC-22`·`T-SEC-24` |
| R15 | **IPv4-mapped IPv6가 SSRF를 통과.** `ipaddress.is_private`는 버전에 따라 `::ffff:127.0.0.1`을 `False`로 본다(3.12.16에서는 True, 3.10/3.11 불명), `100.64/10`은 어느 버전에서도 False | `http://[::ffff:127.0.0.1]/`로 루프백 접근 | §9.3: **명시적 대역 표** + `ipv4_mapped`·`sixtofour`·NAT64 풀기, `T-SEC-23` |
| R16 | **`item_count`의 "채워짐"이 정의되지 않았다**(`absent`/`invalid`), `max_items`가 앵커에 걸리는지 항목에 걸리는지 미정의 | I6·F002와 어긋나고, 광고 앵커가 많은 페이지에서 **진짜 항목이 잘린다** | D28, §5.4·§6.5·§6.13: `filled = not absent`, `max_items`는 항목 수 |
| R17 | **단일 레코드(`html-single`·`json` 객체)에서 필수 하나가 비면 `item_count=0` → EMPTY(11)** | 상품 상세에서 가격 셀렉터만 깨져도 "0건"이 되어 **PARTIAL(12)이 사라진다** | §5.4: 단일 레코드는 **어느 필드든** 채워지면 1항목, 필드 결측은 F002 |
| R18 | **본문·테스트가 쓰는 계약 키가 스키마에 없다**: `item_path`(§6.5·`T-TBL-14`), `empty_reason`(검증 13), `jsonld.items_priority`(정책), `regex`의 `flags`·`group`(§6.8·`T-RX-10`) | 모든 것이 `FS-C004`(모르는 키)로 거부된다 — 정상 계약을 쓸 수 없다 | §3.2 `FieldSpec.regex_group/regex_flags`, `Contract.item_path/empty_reason`, §3.7 `extract.jsonld_items_priority`, 검증 11·17 |
| R19 | **셀렉터 값 문자 클래스가 `/`를 못 담는다.** `a[href^=/p]`가 `FS-C005`로 거부되는데 `T-CON-10`은 통과를 기대하고, `C.2`의 `table.notices`처럼 경로 값이 흔하다 | 쓸 수 있는 셀렉터가 사실상 속성 이름만 — 도구의 절반이 작동 불가 | §6.4 문법·부록 C.5 `RE_SEL_STEP` 수정, `T-CON-10` |
| R20 | **암시적 `<tbody>`를 만들지 않는다.** `table … tbody tr`·`C.2`의 `item_anchor`가 실제 페이지에서 0건 | 표 계약이 **항상 EMPTY** — 오탐의 가장 흔한 형태 | §6.3: `<table>` 직속 `<tr>`에 `<tbody>` 합성, `T-HTML-27` |
| R21 | **`1,230` EUR의 규칙과 표가 다르다**(규칙 1230, 표 1.23). `zero_sentinels`에 0이 있어 `reject_zero=false`인 수량 0이 F011 | 같은 값에 두 답이 있고, 정상 재고 0이 매번 15 | D29, §6.10 규칙·표 수정, `zero_sentinels`에서 0 제거, `T-VAL-41..43` |
| R22 | **수용된 F017(INFO)이 I4를 깬다**(`accepted_count ≤ warn+block`). block/warn/info 산정 기준(severity vs exit) 미정의 | 불변식이 실제 데이터에서 성립하지 않아 `doctor`가 오탐 | §3.4·부록 D.2 I3·I4: **severity** 기준, `info_count` 포함 |
| R23 | **`baseline set`이 마지막 run exit 0을 요구** → 드리프트 승인 경로가 막힌다(§5.1·§8.3의 "개편이면 `baseline set`"과 모순) | 의도된 개편을 승인할 방법이 없어 `--accept` 우회만 남는다 | D30, §10.5: `--from-run`은 수용 가능 코드만 가진 run이면 허용, `T-JDG-36` |
| R24 | **타임스탬프 형식 CHECK가 없다.** `+09:00` 문자열이 들어가면 `finished_at >= started_at`·`MAX(seq)` 정렬이 깨진다(실증: 그대로 삽입됨) | 원장 전체의 시간 질의·`same_content`·streak 계산이 조용히 틀어짐 | §4.1: 모든 시각 열에 UTC `…Z` GLOB CHECK, `T-LED-26` |
| R25 | **`count_delta_ratio` CHECK 상한 1000** — base=1·now=1001 같은 정당한 값에서 INSERT가 실패한다(실증) | 판정은 나왔는데 **기록이 거부**되어 fail streak가 리셋된다 | §4.1: `>= 0`만, `T-LED-27` |
| R26 | **ReDoS 방어 서술 과장.** "실행 전체 2,000ms 예산으로 중단"이라 했지만 단일 `re.search`는 중단할 수 없다 | 구현자가 존재하지 않는 방어를 믿는다 | §12.5: 예산은 호출 사이에만 검사, 진짜 방어는 컴파일 시 4KiB·50ms 시험 + 길이·중첩 검사, 잔여 위험 명시 |

**MEDIUM**

| id | 결함 | 왜 문제인가 | 반영 |
|---|---|---|---|
| R27 | `fetch_baselines.last_ok_run_id`에 FK 없음, `total_runs` 감소 허용(실증) | 고아·퇴행 기준선이 조용히 생긴다 | §4.1: FK 추가 + `total_runs` 단조 CHECK, `T-LED-30`·`T-BAS-27` |
| R28 | `fetch_snapshots` UPDATE 가드가 **`content_type`을 열어 둔다**("pruned_at만" 주장과 다름, 실증) | 증거 행의 메타데이터를 바꿀 수 있다 | §4.1 트리거에 `content_type` 추가, `T-LED-29` |
| R29 | `code BETWEEN 'F001' AND 'F021'`이 `F0199`를 통과(실증) | 잘못된 코드가 원장에 들어가면 exit 매핑이 깨진다 | §4.1: `length(code)=4` + 목록 CHECK, `T-LED-28` |
| R30 | **`meta.policy_default_sha`가 UPDATE 불가** — D13 경고를 해소할 경로가 없다(실증) | 경고가 영구화되면 사람이 경고를 무시하게 된다 | §4.1 update 화이트리스트 + `doctor --fix-policy-sha`, `T-SEL-14` |
| R31 | `v_failing_targets`가 `integrity_blocked=1`을 숨기고, `v_attention`이 임계 3·5를 하드코딩 | G14("코드에 임계 0개")와 모순, 원장 무결성 실패가 대시보드에서 사라진다 | §4.1 뷰 재작성(상관 서브쿼리, 임계 없음) |
| R32 | `verify_tail`만으로 과거 재작성을 잡는다는 서술 | D20의 안심이 과장이다 | §4.5: 범위·한계 명시, `--expect-head` 권장(CI 아티팩트) |
| R33 | **`same_content` 계산이 자기 행과 비교**해 항상 1이 된다 | F014(페이지 동결) 근거가 무의미해진다 | §4.4 8단계: `seq-1` 행과 비교 |
| R34 | robots: 5xx·잘림·퍼센트 인코딩 규칙 없음, 패턴을 `re`로 컴파일하면 적대적 robots.txt가 ReDoS | 우리 코드가 공격면이 된다 | §9.2: **`re` 금지**, 두 포인터 매칭 O(n·m), 퍼센트 인코딩 비교, 잘림 시 보수적 거부, `T-ROB-17..19` |
| R35 | `snapshot=on-fail`인데 기본 디렉터리 키가 없다. `--out`은 봉인하지 않는다 | 쓰기가 어디로 가는지 정의되지 않거나 원장 밖에 쓴다 | §3.7·부록 B `snapshot.dir`, §12.3 `--out` 봉인(FS-S010), `T-CLI-23` |
| R36 | 위험 플래그의 `--reason` 요구가 `--allow-private`에만 있다 | "상시로 켜진다"는 D17의 걱정이 그대로 | §10.1: `--allow-insecure`·`--allow-high-limits`·`--allow-outside-root`·`--robots off`도 사유 20자(FS-U007) |
| R37 | `history --last-artifact`가 스냅샷 0건일 때 미정의, `verify-chain`이 원장 없을 때 exit 1로 CI를 깨는지 미정의 | 첫 체크아웃에서 불필요한 실패 | §10.7: 0건→`(none)` exit 0, `verify-chain`→`present=false` exit 0, `T-CLI-24/25` |
| R38 | `parse_robots` 그룹 선택·`rule_matches`가 서술만 있고, `robotparser` 비교에서 UA 토큰 규칙 미정의 | 구현자마다 다르게 구현 | §9.2 의사코드·토큰 규칙·테스트 `T-ROB-06/07` |
| R39 | `normalize_text`가 **NBSP·zero-width**를 다루지 않는다 | `1 230`·`1\u00a0230`이 다른 값, 마커 비교도 어긋난다 | §6.2: NBSP·전각공백→공백, zero-width 제거, `T-HTML-28` |
| R40 | 표 헤더 **"한영 동의어" 휴리스틱**은 결정적이지 않다 | 같은 표가 실행마다 다르게 매핑될 수 있다 | §6.5: 정규화 일치(소문자·공백/밑줄 제거) + `table.header_map` 명시만, 동의어 사전 삭제, `T-TBL-08/19` |
| R41 | `<meta>`에만 있는 `meta` 매핑으로 `itemprop` 요소를 읽는다는 모순 | 마이크로데이터 가격을 못 읽거나 잘못 읽는다 | §6.7: `meta` 맵(`<meta>`)과 `itemprop` 요소 스캔 분리 |
| R42 | **타입·시그니처 불일치**: `Signals`·`AcceptSpec`·`RobotsFetch`·`RobotsDecision`·`DriftMetrics`·`RateLimited`·`HistoryTable`·`ChainResult`·`CheckResult`가 쓰이는데 정의가 없다. `write_atomic`이 두 곳에서 다른 타입. `__init__`이 예외 3종을 빠뜨렸다 | 구현자가 이름을 지어내거나 import가 깨진다 | §3.5·§4.4·§6.12·§9.1에 dataclass 정의, §10.9 시그니처 통일, §1.6 수출 보완 |
| R43 | `--db` 부모의 심볼릭 링크를 거부(§4.2)가 §12.3("원장은 봉인 안 함")과 모순이고 macOS `/tmp`를 막는다 | 정상 환경에서 도구가 안 돈다 | §4.2: DB는 root 봉인 대상이 아니다(경로 주입만 막음) |
| R44 | 없는 절(`4.9`·`8.9`) 참조가 남아 있었다 | 구현자가 없는 절을 찾는다 | §4.2 문장 수정, §0.8 표지 수정 |
| R45 | `redact_url`이 목록에 없는 짧은 세션 토큰을 그대로 남긴다 | 토큰 유출 경로가 하나 남는다 | §12.8: 값에도 `RE_SECRET` 2차 마스킹 + 128자 초과 값 마스킹 |
| R46 | `sanitize_preview`가 U+061C·태그 문자를 놓치고, 32자 이상 hex를 무조건 redact해 해시 미리보기까지 지운다 | bidi 우회 또는 증거 소실 | §12.7 이스케이프 추가, redact는 `sha256:`·`*sha*` 라벨 예외 없이 값만 대상임을 명시 |
| R47 | 앵커 자손 제거가 중첩 목록에서 자식 항목을 통째로 버린다 | 중첩 카테고리 목록에서 항목 수가 준다 | §6.5: 자손 제거는 **같은 `item_anchor` 셀렉터로 매치된 경우만**, 경고 `nested_anchor` |
| R48 | 테스트 합계·D 번호·참조 정합(371→419, `D01~D18`→`D01~D19`, §16의 10항 14→16, `T-TBL-08` 의미 변경) | 계약 문서의 산술이 틀리면 DoD를 검증할 수 없다 | §14·§16·부록 A·E 전수 갱신(§0.9.3 검산) |

#### 0.9.3 감사 후 검산 (실행한 것·결과)

1. **DDL 실행**: §4.1 SQL을 `sqlite3`에 그대로 넣어 **10표·21트리거·3뷰**가 생기는 것을 확인했다. 이어 제약을 하나씩 찔러 보았다(수정 전 → 수정 후):
   - `primary_code=None` → `NOT NULL` 거부 / `''` → 허용(R01)
   - `started_at='…+09:00'` → 수정 전 **허용** / 수정 후 GLOB CHECK 거부(R24)
   - `count_delta_ratio=1999` → 수정 전 CHECK 거부 / 수정 후 허용(R25)
   - `UPDATE fetch_snapshots SET content_type=…` → 수정 전 허용 / 수정 후 ABORT(R28)
   - `code='F0199'` → 수정 전 허용 / 수정 후 거부(R29)
   - `policy_default_sha` UPDATE → 수정 전 ABORT / 수정 후 허용(R30)
   - `last_ok_run_id=999999` → 수정 전 허용 / 수정 후 FK 거부(R27)
   - `total_runs` 감소·`reset_at` 단독 변경·`last_ok_at` 역행 → 모두 ABORT(기준선 단조성)
   - `accepted=1` + `F001` → ABORT(수용 불가, D9) — 수정 전후 동일
2. **JSON**: 부록 B·C의 ` ```json ` 블록 7개를 `json.loads`로 파싱 → 전부 OK(정책 키 추가 후에도 유효).
3. **정규식**: 부록 C.5를 `re.compile`하고 `RE_SEL_STEP`이 `a[href^=/p]`를 **통과**, `li,div`·`li:nth-child(2)`·`a+b`·`li~p`·`div[href="x"]`를 **거부**하는 것을 확인(R19).
4. **산술**: §14.1 표의 17행 합 = **419**이고, §14.2의 `T-XXX-nn` id가 파일별로 **1..n 연속**이며 그 개수가 표와 일치한다(검산 스크립트).
5. **상호참조**: `§n.m` 참조가 모두 실재하는 절을 가리킨다(RFC 절 번호 `2.2.2`·`2.3.1.3`·`2.3.1.4` 제외).
6. **표 정합**: 모든 마크다운 표의 열 수가 일치한다(이스케이프 안 된 `|` 제거).

#### 0.9.4 남은 위험 (다음 감사자가 먼저 볼 곳)

1. **`--url`의 TLS 핀 연결.** `_PinnedHTTPSConnection`은 stdlib의 `connect()`를 덮어쓰는 **부분 재구현**이다. 구현 실수 시 인증서 검증이 꺼질 수 있다 — `T-SEC-21`이 `check_hostname=True`·`CERT_REQUIRED`를 단언하고, 아니면 **PR-4를 머지하지 않는다**.
2. **`item_count`(D4)가 계약 작성자에게 낯설다.** "필수 필드가 하나라도 찬 항목"만 센다. README에 예시 3개(정상·광고 배너 섞임·빈 템플릿)를 넣지 않으면 "왜 20개인데 8개라고 하나" 문의가 온다.
3. **드리프트 3축의 임계는 서로 독립이 아니다.** 한 번의 개편이 F008·F009·F010을 동시에 낸다. `codes[]`가 길어지는 것이 정상인지 운영에서 확인해야 한다(§17.2).
4. **`--accept` 사유 40자는 형식적 방어다.** "테스트"라고 써도 통과한다. `doctor` D12가 수용률을 보여 주는 것 이상의 강제는 없다.
5. **표 헤더 매핑은 이제 명시적이지만 `header_row`·`skip_rows`를 사람이 맞춰야 한다.** `colspan`/`rowspan`이 섞인 표는 열이 밀리고 `PARTIAL`이 정상이다(§6.5).
6. **문구 스캔 창(200k자)과 시그니처 목록**은 미탐의 두 원천이다. `13`이 나야 하는데 `11`이 나오면 먼저 `--save-snapshot`으로 본문을 연다(§17.3).
7. **`robots.crosscheck=restrictive`(기본)는 CPython 버그 때문에 허용된 페이지를 막을 수 있다.** 운영에서 `robots_disagreement` 경고가 잦으면 `rfc`로 바꾸고 근거를 감사에 남긴다.
8. **체인은 서명이 아니다.** `--expect-head`를 저장소 밖(CI 변수·커밋 메시지)에 고정하지 않으면 원장 전체 교체를 잡지 못한다.
9. **robots 최장 일치의 "길이" 정의가 미확정이다.** 우리 구현은 **패턴 길이**(`*`·`$` 제외)를 비교하고, §9.2 문구는 "매칭한 경로 접두사 길이"라고 적었다. 꼬리 와일드카드(`/*`·`/a*`)에서 둘이 갈리고, RFC 9309도 그 지점을 명시하지 않는다 — 동점은 항상 `allow`가 이기지만, `Disallow: /a*a`와 `Allow: /a` 같은 조합은 해석에 따라 판정이 달라진다(현재는 더 제한적). 다음 개정에서 확정한다(§0.9.5-I17).

#### 0.9.5 v1.1 구현 감독(적대적 교차 검증)에서 발견한 결함 (21건 + 회귀 테스트 22개)

> 방법: ① 419 테스트를 `FS_OFFLINE=1`·`PYTHONDEVMODE=1 -W error::ResourceWarning`로 재실행 ② SSRF·리다이렉트·robots·경로 봉인을 fake transport로 다시 찔러 봄 ③ 원장을 SQL로 직접 변조해 꼬리 삭제·빈 체인을 재현 ④ 판정 시나리오(강/약 신호·계약 교체·`--out`)를 CLI로 재현. 코드와 계약이 어긋난 곳은 **코드를 계약 쪽으로** 고치고 각 항목에 회귀 테스트를 붙였다.

| id | 결함 | 영향 | 수정 |
|---|---|---|---|
| I01 | **robots.txt 3xx를 `allow_all`로 처리** — 리다이렉트를 따라가지 않았다 | `http→https`·`/robots.txt` 리다이렉트가 흔한 사이트에서 robots를 **아예 지키지 않는다**(F018 미탐) | §9.1대로 같은 호스트 3회까지 따라가고 홉마다 SSRF 재검증, 교차 호스트·강등·루프는 `robots.on_unavailable`(disallow). `T-ROB-21/22` |
| I02 | **모르는 `Content-Encoding`(br·zstd)을 빈 본문으로 읽음** — `F003(encoding)` 분기가 죽어 있었다 | 압축 응답 사이트가 **거짓 EMPTY(11)** — 이 도구가 막으려는 바로 그 실패 | `read_bounded`의 `unknown_encoding`을 `TransportResponse.error='encoding'`으로 올려 F003 13. `T-SEC-29` |
| I03 | **포트가 깨진 URL이 `FS-X001`(1)** — `parts.port`의 `ValueError`가 샜다 | 사용법 오류가 내부 오류로 보고되고 트레이스백 힌트가 나온다 | `validate_url`에서 FS-N001(2)로 변환. `T-SEC-30` |
| I04 | **robots `Crawl-delay` 미강제** — `touch_host`에 `crawl_delay`를 넘기지 않았다 | A17의 요율 계약이 절반만 작동(F020 없음) | CLI가 robots 행의 `crawl_delay`를 넘긴다. `robots=off`에도 요율용 행을 만든다(만료 즉시). `T-ROB-23` |
| I05 | **`jsonld_path` 없는 필드가 중첩 탐색을 안 함** | `Product.offers.price`를 `price` 필드가 못 집어 **JSON-LD 우선(D2)이 조용히 HTML로 되돌아간다** | §5.5대로 `_bfs_lookup(name, 깊이 3)`. `T-JLD-25` |
| I06 | **JSON-LD 경로에서 `methods[field]` 이중 계산** | 리포트의 방법 카운트가 항목 수보다 크다("어느 단계가 죽었나"가 거짓) | 사전 대입 제거. `T-JLD-26` |
| I07 | **빈 `audit_events` + `chain_len>0`이 테일 검증을 통과** | 테이블을 비우고 체인을 다시 시작하는 우회 | `verify_tail`이 행이 없어도 `meta.chain_len`을 본다. `T-CHN-15` |
| I08 | **계약 파일 교체가 `FS-T003`(2)로 막혀 F021(contract_sha) 경로가 죽어 있었다** | 계약을 고치면 `check`가 판정을 못 하고, "원장 등록 계약과 다르다"는 무결성 신호가 **도달 불가** | 계약이 다르면 대상 등록을 건너뛰고 F021(contract_sha) 20으로 **기록**(`integrity_blocked=1`). 대상 계약 교체는 `init --force-register`. `T-CLI-28` |
| I09 | **`--out` 봉인이 문자열 접두사 비교** | `--root root/sub`에서 `../subx/x`가 통과해 **root 밖에 쓴다** | `commonpath` 비교. `T-CLI-26` |
| I10 | `--record-once/--no-record/--dry-run`이 상호배타가 아님 | §10.8-2 위반(조합이 조용히 무시됨) | 세 플래그 합계 >1이면 `FS-U006`. `T-CLI-27` |
| I11 | **`_bad_component`(CON·PRN·끝점·끝공백)가 호출되지 않음** | Windows 예약 이름·끝공백 우회가 sealed_path를 통과 | `sealed_path`가 nt에서 성분별로 검사. `T-PORT-18` |
| I12 | **`doctor` D08이 불일치가 있어도 `4 fixtures agree`** | 보안 검사가 사실과 다른 통과를 보고 | 불일치 수·채택 모드를 그대로 출력(PASS 조건은 §11.1 그대로). `T-SEL-15` |
| I13 | **`.cmd` 런처의 `%*`가 `if/else` 블록 안에 두 번** | 인자에 `)`가 있으면 블록이 깨져 인자가 잘린다 | `%*`를 블록 밖에서 한 번, CRLF 유지. `T-PORT-17` |
| I14 | **`FS_OFFLINE=1`(계약이 말하는 테스트 모드)에서 `--url` 테스트 3건 실패** | "테스트는 오프라인 모드로 돈다"(G17)와 충돌 — CI 환경변수 하나로 스위트가 깨진다 | `fake_network`가 `FS_OFFLINE`을 잠시 끄고 복원. `T-JDG-38` |
| I15 | `--url` + robots 캐시 경로에서 `crawl_delay`가 있는데도 넘기지 않음 | (I04와 같은 원인·같은 수정) | 〃 |
| I16 | `init --register` 출력이 **대상 이름을 보여 주지 않았다**(계약 라벨+id만) | 등록 확인을 사람이 할 수 없다 | 출력에 `NAME -> contract@sha#id` 병기 |
| I17 | **robots 최장 일치의 동점 규칙이 패턴 길이 기준**(§9.2는 "매칭한 경로 접두사 길이") | `Disallow: /a*a`가 `Allow: /a`보다 길게 계산되어 허용 경로를 막을 수 있다(오탐 방향) | 잔여 위험으로 남김 — 두 해석이 `/*` 꼬리 와일드카드에서 갈리므로 계약 문구를 다음 개정에서 확정한다(§0.9.4-9) |
| I18 | **스냅샷 루트 봉인이 접두사 비교** | `--root root/sub` + `snapshot.dir=root/subx`가 통과해 **root 밖에 쓴다**(T-SEC-08이 형제 경로를 못 잡음) | `commonpath`. `T-SEC-31` |
| I19 | **`history --last-artifact`가 없는 파일의 경로를 그대로 출력** | 3중 계측 ③("산출물 1건 열기")가 ENOENT로 조용히 실패한다 | 행은 있는데 파일이 없으면 `FS-L022` exit 1 + D10 힌트(§10.7). `T-CLI-29` |
| I20 | **원장 없는 체크아웃에서 `check --url --dry-run`이 robots 캐시 쓰기로 죽음**(`no such table: fetch_robots`, FS-X001) | 첫 체크아웃·CI 미리보기가 exit 1로 깨진다 | `--dry-run`·`--no-record`·미초기화 원장에서는 robots 캐시를 쓰지 않고 경고 `robots_cache_skipped`. `T-CLI-30` |
| I21 | **`--db == 입력`(`--file l.db --db l.db`)이 판정 경로로 들어감** | SQLite 바이트를 HTML로 판정하다 `FS-S003`/`FS-X001`로 끝나고, 원장 자체를 대상으로 삼는다 | 경로가 같으면 `FS-U001`(2)로 거부. `T-CLI-31` |

---

## 1. 저장소 구조

```
fetch-sentry/
├── README.md                       # 구현 시 작성(이 단계에서는 만들지 않는다)
├── pyproject.toml
├── .gitignore
├── .gitattributes
├── bin/
│   ├── fetch-sentry                # POSIX/Python 런처
│   └── fetch-sentry.cmd            # Windows 런처 (-X utf8, py -3 폴백)
├── docs/
│   ├── PLAN.md                     # 이 문서 (유일한 산출물)
│   ├── ARCHITECTURE.md             # 구현 시: 파이프라인·상태·ER 한 장
│   └── RUNBOOK.md                  # 구현 시: "EMPTY가 났을 때 5분 절차"
├── fetch_sentry/
│   ├── __init__.py                 # __version__, 공개 API 재수출
│   ├── __main__.py                 # python -m fetch_sentry
│   ├── models.py                   # 상수·Enum·dataclass·예외·종료 코드 표 (내부 import 0)
│   ├── policy.py                   # 계약 로드·검증·해시, 기본 정책, robots(RFC 9309), 호스트 정책
│   ├── extractor.py                # 읽기·디코딩·HTML 파서·JSON-LD·meta·표/목록·셀렉터·정규식·값 정규화·앵커
│   ├── detector.py                 # 규칙 F001~F021, judge(), 드리프트·동결·연속실패 계산
│   ├── ledger.py                   # SQLite WAL·DDL·append-only·해시 체인·기준선·스냅샷·history
│   ├── cli.py                      # argparse·7명령(+init·version)·렌더·오류→종료코드
│   ├── selftest.py                 # S01~S12
│   ├── doctor.py                   # D01~D19
│   └── data/
│       ├── policy.default.json     # 기본 정책(정본, 부록 B)
│       ├── signals.blocked.txt     # 차단·로그인·캡차 시그니처(부록 C.3)
│       ├── signals.placeholder.txt # 자리표시 문구(부록 C.4)
│       └── contracts/
│           ├── example-price.json  # 계약 예(부록 C.1)
│           └── example-table.json  # 표 계약 예
├── examples/
│   ├── fixtures/                   # 구현 시: 작은 HTML/JSON/CSV 샘플(사람이 열어 보는 용)
│   └── cron/                       # 구현 시: cron-guard wrap 예
└── tests/
    ├── __init__.py
    ├── support.py                  # run_cli()·temp_dir()·build_html()·Contract 빌더
    ├── fixtures/
    │   ├── html/                   # good-list/ , empty-list/ , broken-markup/ , login-wall/ , …
    │   ├── jsonld/                 # product-offer/ , item-list/ , graph-nested/ , aggregate-offer/
    │   ├── contracts/              # price.json , table.json , broken-*.json
    │   ├── policies/               # strict.json , offline.json , broken-*.json
    │   └── robots/                 # allow-all.txt , disallow-price.txt , longest-match.txt , …
    ├── test_contract.py
    ├── test_html_parse.py
    ├── test_jsonld.py
    ├── test_meta.py
    ├── test_table_list.py
    ├── test_regex_fallback.py
    ├── test_values.py
    ├── test_signatures.py
    ├── test_judge.py
    ├── test_baseline.py
    ├── test_robots.py
    ├── test_ledger.py
    ├── test_audit_chain.py
    ├── test_cli.py
    ├── test_security.py
    ├── test_portability.py
    └── test_selftest_doctor.py
```

**규모 목표**: 소스 2,600~3,200줄, 테스트 2,500~3,200줄, 테스트 **419개**(§14.1).

### 1.1 brief의 9파일을 그대로 지킨다 (파일 추가 금지)

brief가 지정한 패키지 파일은 `__init__.py`·`models.py`·`policy.py`·`extractor.py`·`detector.py`·`ledger.py`·`cli.py`·`selftest.py`·`doctor.py` **9개**다. 그래서:

- `errors.py`를 만들지 않는다(D16). 예외 계층(`FSError`와 8개 하위)과 종료 코드 표(`EXIT_*`, `exit_for`)를 **`models.py`** 에 둔다. `models.py`는 패키지 내부 모듈을 import하지 않으므로 역참조가 생기지 않는다.
- `paths.py`·`report.py`·`htmltree.py`를 만들지 않는다. 경로 봉인·파일 읽기는 **`extractor.py`**(`read_local_file`, `resolve_input`), DOM은 **`extractor.Dom`**(같은 파일, 약 400줄), 리포트 렌더는 **`cli.py`**(`render_text`, `render_markdown`)에 둔다.
- robots 파서는 **`policy.py`** 에 둔다(계약·정책과 같은 "데이터 → 판정 규칙" 층). `extractor.py`는 `policy.RobotsRules`를 **인자로 받지 않고** `robots_decision`만 받는다(네트워크·정책 지식 분리).
- `detector.py`는 `ledger`를 **import하지 않는다**(기준선·직전 실행은 호출자가 `RunContext`로 넘긴다). 이 금지는 테스트가 단언한다(`test_ledger.py::test_detector_does_not_import_ledger`).

### 1.2 모듈 책임과 의존 방향

| 모듈 | 책임 | import 허용 | import 금지 |
|---|---|---|---|
| `models.py` | 상수·Enum·dataclass·예외·종료 코드·URL redact·JSON 직렬화·시각 | 표준 라이브러리만 | **패키지 내부 전부** |
| `policy.py` | `Contract`/`FieldSpec` 로드·검증·정규화·해시, 기본 정책 병합, robots(RFC 9309)·호스트 allowlist·요율 | `models` | `ledger`, `cli`, `detector`, `extractor` |
| `extractor.py` | 바이트 읽기·디코딩·DOM·JSON-LD·meta·표/목록·셀렉터·정규식·값 정규화·앵커·구조 해시·`--url` fetch | `models` | `ledger`, `cli`, `detector` |
| `detector.py` | 도달 시그니처·건수·필드·값·드리프트·동결 판정, `choose_exit` | `models`, `policy`, `extractor` | `ledger`, `cli` |
| `ledger.py` | DDL·마이그레이션·append-only·체인·기준선·스냅샷·history·robots 캐시 | `models` | `detector`, `extractor`, `cli` |
| `cli.py` | argparse, 명령 디스패치, 파일·네트워크 경계, text/md/json 렌더, 종료 코드 | 전부 | (없음) |
| `doctor.py` | D01~D19 | `models`, `policy`, `ledger`, `extractor` | `cli` |
| `selftest.py` | S01~S12 | `models`, `policy`, `extractor`, `detector`, `ledger` | `cli` |
| `__init__.py` | 버전·공개 API 재수출 | 공개 API가 있는 모듈만 | `cli`(재수출 금지) |

```
cli ──► selftest ──► doctor ──► (ledger, policy, extractor)
 │         │            │
 │         └──► detector ──► policy ──► models
 │                  │           │
 │                  └──► extractor ──► models
 ├──► detector / ledger / policy / extractor
 └──► models
```

- **파일을 쓰는 곳은 `ledger.py`(DB), `extractor.py`(스냅샷 원문), `cli.py`(`--out`, `--save-snapshot` 등록)** 뿐이다. `detector.py`는 쓰기 API가 아예 없다.
- `sys.argv`·`sys.stdin`·`sys.stdout`·`sys.stderr`를 만지는 곳은 `cli.py` 하나. `print`도 `cli.py`만.
- 시각은 **인자로 받는다**(`now: datetime`). `models.now_utc()`는 `cli`/`ledger`가 호출하고 `detector`는 시각을 모른다(결정성).
- 종료 코드 표는 `models.exit_for()` 하나. 다른 모듈은 자기 표를 두지 않는다.
- **소켓을 여는 곳은 `extractor.fetch_url`·`extractor.fetch_robots` 둘뿐**이고, 둘 다 `cli._guard_network`의 허가를 인자(`allow_network: bool`)로 받는다. `policy.py`는 `socket`을 import하지 않는다(테스트 `T-SEC-01`이 단언).

### 1.3 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "fetch-sentry"
version = "0.1.0"
description = "Contract gate for web collection: empty, partial, blocked-page, drift and suspect-value verdicts with a SQLite audit ledger (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "scraping", "contract", "drift", "sqlite", "robots", "gate", "stdlib"]

[project.scripts]
fetch-sentry = "fetch_sentry.cli:main"

[tool.setuptools]
packages = ["fetch_sentry"]

[tool.setuptools.package-data]
fetch_sentry = [
  "data/policy.default.json",
  "data/signals.blocked.txt",
  "data/signals.placeholder.txt",
  "data/contracts/example-price.json",
  "data/contracts/example-table.json",
]
```

### 1.4 런처 두 개 (정확한 내용)

`bin/fetch-sentry`:

```python
#!/usr/bin/env python3
"""fetch-sentry POSIX launcher — 패키지 루트를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from fetch_sentry.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/fetch-sentry.cmd` (CRLF 저장, `%*`는 **블록 밖에서 한 번만** — `if (...)` 블록 안의 `%*`는 인자에 `)`가 있으면 블록을 깨뜨린다):

```bat
@echo off
rem fetch-sentry Windows launcher
setlocal
set "ROOT=%~dp0.."
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% -X utf8 "%ROOT%\bin\fetch-sentry" %*
exit /b %ERRORLEVEL%
```

- 런처는 `%*`를 그대로 넘긴다(한글 경로·공백 보존). `chcp`를 바꾸지 않는다 — CLI가 스트림을 UTF-8로 재설정한다(§12.6).
- `bin/fetch-sentry`는 **shebang + 실행 비트**가 필요하다. CI(`ubuntu-latest`)가 `python bin/fetch-sentry` 형태로도 부를 수 있어야 한다.

### 1.5 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
.fetch-sentry/
*.db
*.db-wal
*.db-shm
reports/
snapshots/
.coverage
.pytest_cache/
```

`.gitattributes` (루트 규약의 최소 사본):

```gitattributes
# 루트 .gitattributes의 최소 사본. 도구 폴더만 따로 복사될 때를 위한 것이다.
* text=auto eol=lf
*.bat text eol=crlf
*.cmd text eol=crlf
*.db binary
*.db-wal binary
*.db-shm binary
```

> **원장·스냅샷을 커밋하는가**: 바이너리 DB와 원문 스냅샷은 커밋하지 않는다. 기록은 `history --format md`·`history --json`으로 사람이 읽는 형태로 내보내 **그 파일만** 커밋한다(README 안내). 감사 체인의 머리는 `verify-chain --json`의 `head`를 CI 아티팩트/커밋 메시지에 남긴다.

### 1.6 `fetch_sentry/__init__.py` — 공개 API

```python
"""fetch-sentry 공개 API."""
from .models import (
    AcceptSpec, BaselineState, CheckResult, Contract, ContractError, DriftMetrics,
    Exit, FSError, FieldSpec, Finding, InputError, InternalError, IntegrityError_,
    Kind, LedgerError, Method, Metrics, NetworkError, PolicyError, Report,
    RunContext, Severity, Signals, StoreError, SummaryRun, TargetError, UsageError,
    Verdict, exit_for, redact_url,
)
from .policy import (
    RobotsDecision, RobotsFetch, RobotsRules, host_allowed, load_contract,
    load_policy, load_signals, parse_robots, policy_hash, validate_contract,
)
from .extractor import (
    Dom, ExtractResult, anchor_hash, decode_body, extract, normalize_money,
    normalize_number, normalize_text, parse_html, read_local_file, structure_hash,
)
from .detector import choose_exit, judge, judge_signatures, judge_weak
from .ledger import (
    ChainResult, HistoryTable, InitResult, RecordResult, initialize,
    load_baseline, open_ledger, recent_runs, record_run, register_snapshot,
    verify_chain,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "AcceptSpec", "BaselineState", "CheckResult", "Contract", "ContractError",
    "DriftMetrics", "Exit", "FSError", "FieldSpec", "Finding", "InputError",
    "InternalError", "IntegrityError_", "Kind", "LedgerError", "Method", "Metrics",
    "NetworkError", "PolicyError", "Report", "RunContext", "Severity", "Signals",
    "StoreError", "SummaryRun", "TargetError", "UsageError", "Verdict", "exit_for",
    "redact_url",
    "RobotsDecision", "RobotsFetch", "RobotsRules", "host_allowed", "load_contract",
    "load_policy", "load_signals", "parse_robots", "policy_hash", "validate_contract",
    "Dom", "ExtractResult", "anchor_hash", "decode_body", "extract",
    "normalize_money", "normalize_number", "normalize_text", "parse_html",
    "read_local_file", "structure_hash",
    "choose_exit", "judge", "judge_signatures", "judge_weak",
    "ChainResult", "HistoryTable", "InitResult", "RecordResult", "initialize",
    "load_baseline", "open_ledger", "recent_runs", "record_run", "register_snapshot",
    "verify_chain",
]
```

> `IntegrityError_`는 `sqlite3.IntegrityError`와 이름이 겹치므로 밑줄을 붙인다. `models.py`에서 `class IntegrityError_(FSError)`로 정의하고, `ledger.py`는 `sqlite3.IntegrityError`를 **별칭**(`SQLIntegrityError`)으로 import한다.

### 1.6.1 `fetch_sentry/__main__.py` (정확한 내용)

```python
"""python -m fetch_sentry"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
```

### 1.7 README 목차 (구현 시 정확히 이 순서)

1. 한 줄 소개 + "무엇을 막는가" 3줄: **0건 성공** · **200 OK 로그인 화면** · **조용한 드리프트**
2. 설치 없이 실행: `selftest` → `check --html fixtures/x.html --target x --contract c.json` → `history` → `verify-chain`
3. 계약 작성법: 최소 계약(1필드)과 목록 계약(부록 C.1) 두 예, `item_anchor`·`fields`·`min_items`의 의미(D4의 `item_count` 정의를 **예시 3개**로 설명)
4. 추출 순서 사슬(JSON-LD → meta → selector → regex)과 **각 단계가 실패한 것을 어디서 보는가**(`methods` 카운트)
5. 종료 코드 표(0·11~16·20·2·1) + `cron-guard wrap` 매핑 예
6. `--save-snapshot`과 `history --last-artifact` = "산출물 1건 열기"
7. robots 정책 3단(`strict`/`warn`/`off`)과 `crawl_delay` 강제
8. 이웃 도구 연동: 누가 무엇을 소비하는지(§1.9)
9. **알려진 한계**(13항목, §17.1): JS 렌더 없음, 로그인 불가, 적응형 셀렉터 없음, 차단 시그니처 목록, JSON-LD 부분 지원, 금액 로케일 모호성, 표 헤더 매핑, 드리프트 임계 미캘리브레이션, 체인은 서명 아님, MIME·charset 추측 금지, 문구 스캔 200k 창, 정규식 중단 불가, robots 교차 검증 기본값
10. 부록: 기본 정책 전문, 시그니처 어휘, `fs-cli/1` JSON 스키마, CI 연결(`--expect-head`)

### 1.8 이웃 도구와의 경계

| 도구 | 겹쳐 보이는 지점 | 실제 경계 |
|---|---|---|
| `cron-guard` | 예약 작업 감시·종료 코드 | cron-guard = **생존**(등록·실행·마지막 성공 ping·타임아웃). fetch-sentry = **내용**(건수·필드·값·드리프트). `cron-guard wrap`이 11~16을 **실패로 세게** 매핑하는 것이 두 도구의 계약(§1.9.1) |
| `circuit-guard` | HTTP 타임아웃·재시도·서킷 | circuit-guard = **부를 수 있었나**(0/2/3/4/5/6). fetch-sentry = **들어온 것이 맞나**. `--url`은 단발 1회, 재시도 0회(D11) |
| `run-journal` | 실행 증거 | run-journal = **단계·의도·완료**. fetch-sentry = **판정**. `export-journal`이 3줄 재료를 만든다(§1.9.2) |
| `output-guard` | 값·스키마 검사 | output-guard = **모델 출력 JSON**의 스키마·합계·기간. fetch-sentry = **외부 페이지**. 원리(정확 값 대조)만 공유하고 코드는 공유하지 않는다 |
| `merge-gate` | CI 게이트 0/10/20 | merge-gate = **diff·시크릿·격리**. 판정 대상이 겹치지 않는다. 다만 **종료 코드 규약(0 통과, 10 경고, 20 차단)** 을 빌리지 않고 이 도구는 11~16을 쓴다 — cron-guard가 두 도구를 같은 규칙으로 실패 처리하기 위해서다 |
| `hobble-audit` | 정적 후보 + 원장 | hobble-audit = **하네스 구조**. fetch-sentry = **수집 결과**. 둘 다 "후보 → 원장 → 게이트" 패턴이나 스키마·코드를 공유하지 않는다 |
| `stream-guard` | 꼬리 손실 | stream-guard = **스트림 청크**. fetch-sentry = **목록 항목**. "잘린 것을 잘렸다고 말한다"는 발상만 공유 |
| `bridge-mem` | 장기 기억 | 무관. 이 도구는 기억을 쓰지 않는다 |
| `budgetctl` | 호출 비용 | 무관. `--url` 1회의 비용은 호출자(0원에 가깝다)의 문제다 |

### 1.9 연동 지점 (파일 기반, 코드 공유 0)

> **공통 규약**: 이 도구는 이웃 도구를 **실행하지 않는다**. `--json` 출력 하나와 (선택) `--out` 파일이 계약이고, 파일은 **원자적으로** 쓴다(§12.9). 스키마 이름은 `fs-<대상>/1`.

#### 1.9.1 `cron-guard wrap` — 진짜 기계 계약(종료 코드)

```bash
cron-guard wrap price-watch --timeout 2m --artifact 'snapshots/*.html' \
    -- fetch-sentry check --target price-watch --url "$URL" --save-snapshot snapshots
```

| fetch-sentry | cron-guard가 보는 것 | 호출자가 할 일 |
|---|---|---|
| `0` | 성공 | 다음 주기 |
| `11` | **실패**(비정상 종료) | 계약·셀렉터 확인. 3회 연속이면 사람에게 카드 |
| `12` | 실패 | 어떤 필드가 비었는지 `findings[].field` 확인 |
| `13` | 실패 | 로그인/캡차/차단. **재시도 금지**, 사람에게 `--save-snapshot` 본문 전달 |
| `14` | 실패 | 구조 개편. 기준선 대비 무엇이 바뀌었는지 `history --drift` |
| `15` | **비정상 종료**(0이 아니다) — 다만 fetch-sentry 내부에서는 "실패 연속"에 세지 않는다 | 값 이상. 정당하면 `--accept`(사유 40자), 항상 울리게 하려면 `--strict-values` |
| `16` | 실패 | robots/호스트 정책. **고치지 말고 대상에서 제외** |
| `20` | 실패 | 원장 무결성. `verify-chain` 후 `--expect-head` 확인 |
| `2` | 실패 | 인자·계약 오타. cron이 반복 호출하지 않게 설정 확인 |

- `--artifact 'snapshots/*.html'`은 cron-guard가 **존재·해시**를 기록하는 장치다. fetch-sentry의 `--save-snapshot`과 짝지으면 3중 계측의 ③(산출물 1건 열기)이 기계화된다.
- **cron-guard의 종료 코드(0/2/3/4/5/6)와 겹치지 않는다**: fetch-sentry는 11~16·20만 쓰고, 2는 "사용법 오류"로 의미가 같다.

#### 1.9.2 `export-journal` — 첨부 파일(소비자 스키마는 상대 것)

`check --format journal --out F`가 만드는 객체(선택 기능, `--out`과 함께만):

```json
{"schema":"fs-journal/1","run":"price-watch","run_id":41,"at":"2026-12-11T05:12:00Z",
 "verdict":"EMPTY","exit":11,"codes":["F001"],"body_sha256":"3f9a…","item_count":0,
 "step":"collect","intent":"price-watch 1회 수집","complete":"EMPTY: min_items=3, got 0"}
```

- run-journal의 `step`/`intent`/`complete` 3줄 모델을 **의미로만** 따른다. 실제 명령 매핑은 호출자 몫이다(§0.7-9와 같은 이유).

#### 1.9.3 `circuit-guard` — 감싸는 쪽이 정한다

```bash
circuit-guard run --name price-watch --timeout 20 --max-elapsed 40 \
    -- python -m fetch_sentry check --target price-watch --url "$URL"
```

- fetch-sentry의 11~16은 circuit-guard 입장에서 **자식의 비정상 종료(2)** 로 보인다. 이것이 정상이다 — "수집은 됐는데 내용이 틀렸다"는 서킷을 열 이유가 **아니다**(다음 주기에도 같은 계약 위반이 날 뿐이다). 서킷은 5xx·타임아웃에만 열려야 한다.
- 그래서 `--url`일 때 fetch-sentry는 **HTTP 5xx를 예외로 던지지 않고** `13 BLOCKED_PAGE(http_5xx)`로 판정한다. 서킷 판단은 circuit-guard가 **바깥에서** 한다.

#### 1.9.4 `output-guard` — 원리만 공유

- 값 대조(숫자·통화·범위)의 **원리**는 output-guard와 같지만 대상이 다르다(모델 출력 vs 외부 페이지). 코드·스키마·DB를 공유하지 않고, `output-guard`를 import하지 않는다.

---

## 2. 데이터 흐름과 상태

### 2.1 전체 파이프라인 (`check`)

```
[cli.check]
  (--url U | --html F | --file F) --target NAME [--contract F]
  [--expect-sha256 H] [--save-snapshot DIR] [--accept CODE --reason R]
  [--policy P | --set k=v …] [--record-once] [--no-record] [--dry-run] [--json]
        │
        ▼ ① 네트워크 허가 · 경로 봉인 (cli._guard_network / extractor.resolve_input)
   Net(allow: bool)   Root(sealed)   Target(name→id, contract_id)
        │
        ▼ ② 입력 획득 (extractor.fetch_url | read_local_file)
   RawDoc(body: bytes, sha256, status, final_url, headers, bytes_raw, truncated)
        │  본문은 여기서만 존재하고 **원장에 저장되지 않는다**(D19)
        ▼ ③ 디코딩·정규화 (extractor.decode_body → normalize_text)
   Text(text, encoding, warnings[])   BOM/CRLF/NFC/제어문자 정리
        │
        ▼ ④ 파싱 (extractor.parse_html | parse_json | parse_csv)
   Dom(nodes, depth, tag_count, text_nodes, warnings[])   |   Records(list[dict])
        │
        ▼ ⑤ 강신호 (detector.judge_signatures) — **추출보다 먼저**, 전송·경로·챌린지 스크립트·계약 마커
   Finding[](F003·F004·F005(경로)·F007(스크립트))  +  Signal(blocked=True/False, which)
        │   blocked면 ⑥⑦을 **건너뛰고** ⑧로 간다(가짜 0원을 만들지 않는다, extract=None)
        ▼ ⑥ 추출 (extractor.extract — jsonld → meta → selector → regex 사슬)
   ExtractResult(items[], anchors, methods{}, structure_sha256, warnings[])
        │
        ▼ ⑦ 판정 (detector.judge — §5.2 고정 순서)
   [약신호: item_count < min_items일 때만 13] → F001·F002 → 드리프트 → 값 → F017
   Finding[](F001·F002·F005(폼)·F006·F007(문구)·F008~F017)  +  집계(item_count, missing, drift metrics)
        │
        ▼ ⑧ 원장 문맥 (ledger.RunContext — 읽기 전용: 기준선·직전 실행·fail streak·체인 테일)
   RunContext(baseline, previous_runs[], chain_ok, robots_last_fetch_at)
        │   F021(INTEGRITY)는 **여기서** 판정한다(body sha·계약 sha·체인)
        ▼ ⑨ --accept 적용 (12·14·15만, 사유 40자)
   Finding[] (accepted=1 표시, exit 계산에서 제외)
        │
        ▼ ⑩ Report 조립 + exit (detector.choose_exit — 우선순위 표)
   Report(verdict, exit, primary_code, codes[], findings[], metrics)
        │
        ▼ ⑪ 원장 기록 (ledger.record_run: run + extracts + findings + baseline 갱신 + audit, 한 트랜잭션)
   RecordResult(run_id, recorded, chain_head, replay=false)   [--dry-run/--no-record 이면 생략]
        │   --record-once이고 같은 입력이 있으면 **여기서** 기존 run으로 교체(replayed=true)
        ▼ ⑫ 스냅샷 저장 (--save-snapshot: 원문 원자적 쓰기 + fetch_snapshots 등록 + 보존 정리)
        │
        ▼ ⑬ 출력 (text/md/json, --out은 원자적)
   stdout / file
```

- ①~⑩은 **읽기 전용**이다(스냅샷 저장은 ⑫). 원장 쓰기는 ⑪ 하나뿐이고, ⑪은 판정을 **이미 다 계산한 뒤** 한 트랜잭션으로 쓴다(부분 기록 없음).
- **`recorded`·`run_id`·`chain_head`는 ⑪의 결과다.** ⑩의 Report는 `recorded=false`로 조립되고, ⑪이 성공하면 그 세 필드만 교체해 ⑬에서 낸다. 그래서 `--json`의 `recorded=true`는 **커밋된 뒤에만** 나온다.
- **`--dry-run`은 ⑪·⑫를 생략**하고 `run_id=null`을 낸다. ⑧(기준선·streak)은 **읽는다** — 그래야 미리보기 판정이 실제와 같다(원장이 없으면 `ledger_missing` 경고 + `BaselineState.empty()`). `--expect-head`는 dry-run에서도 **검사한다**(읽기 전용).
- **`--no-record`는 ⑧도 생략**한다(기준선·체인 검사 면제, 경고 `unrecorded`). CI에서 "이 계약이 지금 페이지에 맞나"만 볼 때 쓴다. **`--expect-head`와 함께 쓸 수 없다**(`FS-U001` — 검사할 원장을 읽지 않기 때문).
- **`--record-once`**는 ⑪ 직전에 `ledger.find_run_by_input(target, body_sha256, contract_sha256)`를 조회해 있으면 **새 run을 만들지 않고** 그 run의 Report를 재생한다(G16). 재생은 `audit_events(kind='replay')`만 남긴다(§4.4). 같은 픽스처로 CI를 여러 번 돌려도 원장이 부풀지 않는다.
- 어느 단계에서 예외가 나도 **⑪은 실행되지 않는다**(fail-closed). 그래서 원장에는 항상 **완결된 판정**만 남는다.
- **⑬이 실패해도 ⑪은 되돌리지 않는다.** `--out` 쓰기 실패는 exit 1(`FS-S004`)이고 메시지에 "판정은 원장에 기록되었다(run N)"를 넣는다(§13.2).
- **`--url`의 경우 ②에서 본문이 없다**(타임아웃·DNS 실패·연결 거부). 그때는 `RawDoc(body=None, error=...)`로 넘기고 ⑤가 `F003`(sub: `unreachable`)을 만든다 — **예외로 죽지 않는다**(서킷은 circuit-guard의 일, D11).

### 2.2 판정 결정 (finding → verdict → exit)

```python
# detector.py — 단일 표(정본). 이 표 밖에서 exit을 정하지 않는다.
EXIT_PRIORITY = (20, 16, 13, 11, 12, 14, 15)   # 높은 것이 이긴다
```

| 순위 | exit | verdict | 왜 이 순위인가 |
|---|---|---|---|
| 1 | `20` | `INTEGRITY` | 판정의 **전제**가 깨졌다(본문 sha 불일치·체인 손상). 다른 판정은 의미가 없다 |
| 2 | `16` | `POLICY` | **요청하지 않았다**(robots·호스트·요율). "긁었는데 틀렸다"보다 먼저다 |
| 3 | `13` | `BLOCKED_PAGE` | 도달하지 못했다. 값이 0건인 것은 **결과가 아니라 차단의 부작용**이다 |
| 4 | `11` | `EMPTY` | 계약의 최소 건수를 못 채웠다 = 이 도구가 존재하는 이유의 실패 |
| 5 | `12` | `PARTIAL` | 일부는 들어왔다. **고칠 수 있는** 실패(셀렉터·필드 경로) |
| 6 | `14` | `DRIFT` | 값은 유효할 수 있다. 구조가 변했다 = **확인 필요** |
| 7 | `15` | `SUSPECT` | 값이 의심스럽다. 정당할 수 있다(요금 개정 주기) |
| — | `0` | `OK` | finding이 없거나, 모두 `accepted`(12·14·15)됐다 |

- **finding의 exit은 코드에 고정**되어 있다(§7.1 표). finding 여러 개면 `EXIT_PRIORITY`로 대표를 고르고, `primary_code`는 그 대표의 코드다(동순위면 코드 번호 오름차순).
- **verdict는 exit에서 1:1로 파생**한다. 별도 계산을 두지 않는다(불일치 방지).
- **`--strict-values`**: `15`를 **실패로 승격**하지 않고, `15`가 있으면 `needs_attention=true`에 더해 `strict_failed=true`를 세운다. **exit은 15 그대로**다(코드를 바꾸면 호출자가 "차단 페이지"로 오해한다). cron-guard는 0이 아니면 실패로 보므로 strict에서는 실패가 된다.
- **`accepted` finding은 exit 계산에서 빠진다**. `codes[]`에는 남는다(감사 증거). `accepted_count`가 `warn_count`와 별도로 기록된다.
- **경고 문자열(`warnings`)은 판정을 바꾸지 않는다**(`truncated`, `long_line`, `cp437_fallback`, `contract_default_applied`, `robots_disagreement`). JSON에서도 `data.warnings[]`와 `data.findings[]`를 구분한다.

### 2.3 기준선·연속 실패·동결의 정확한 정의

```
fetch_baselines(target, scope='target')
  set_at        2026-12-10T05:00:00Z   ← 마지막 OK
  item_count    12
  anchor_hash   a91c…
  structure_sha256 7bd2…
  item_keys     ["li.product#2|가민…", …]
  value_stats   {"price": {"min": 189000, "max": 249000, "distinct": 5, "last": 189000, "unit": "KRW"}}
  consecutive_fail    0      ← 11·12·13·14·16 의 연속 횟수
  consecutive_suspect 2      ← 15 의 연속 횟수
  consecutive_empty   0      ← 11 의 연속 횟수(allow_empty 계약에서 특히 중요)
  reset_at      NULL
```

- **기준선 갱신은 exit `0`일 때만** 한다(D7). `15 SUSPECT`도 **갱신하지 않는다** — 의심스러운 값을 기준선으로 삼으면 다음 실행에서 그 값이 "정상"이 된다.
- **비교 상대는 `fetch_baselines`의 값**(= 마지막 OK)이다. "직전 run"이 아니다. 그래야 3일 연속 실패 후에도 "무엇이 바뀌었나"가 마지막 정상 대비로 나온다.
- **`consecutive_fail`**: exit ∈ {11,12,13,14,16} 이면 +1, exit 0이면 0으로 리셋, **15는 건드리지 않는다**(별도 `consecutive_suspect`).
- **`consecutive_empty`**: exit 11이면 +1, 아니면 0. `allow_empty=true` 계약에서 `empty_ok_max_streak`(기본 2)를 넘으면 `F001(sub=empty_streak)` — exit은 **11 그대로**다(비어 있는 것은 여전히 EMPTY다).
- **`needs_attention`**: `consecutive_fail >= attention.fail_streak`(기본 3) 또는 `consecutive_suspect >= attention.suspect_streak`(기본 5) 또는 `now - last_ok_at > max_age_hours`. 리포트·`history`에 표시하고, exit은 그대로다(문서: 알림은 4가지만).
- **동결(frozen)**: `fields.<f>.expect_change=true`인 필드에 대해, 직전 `freeze_runs`(기본 4)회 실행의 `value_norm`이 **모두 같고** 기준선의 `distinct >= 2`이면 `F014`. `distinct=1`이면 원래 안 변하는 값이므로 판정하지 않는다(오탐 방지).
- **`baseline reset`** 은 행을 지우지 않고 `reset_at`·`reset_count`를 올리고 카운터를 0으로 만든다(append-only 예외 규약, §4.1).

### 2.4 실패 시 동작 (fail-closed 표)

| 상황 | 동작 | exit | 원장 |
|---|---|---|---|
| `--target` 없음 | `FS-C001` | 2 | 무변경 |
| 대상이 원장에 없고 `--contract`도 없음 | `FS-T001` | 2 | 무변경 |
| 계약 JSON 문법 오류 | `FS-C003`(줄·열) | 2 | 무변경 |
| 계약 스키마 위반(모르는 키·타입) | `FS-C004`(JSON 경로) | 2 | 무변경 |
| 셀렉터가 부분집합 밖(`:nth-child`) | `FS-C005` | 2 | 무변경 |
| 계약 정규식 ReDoS 의심 | `FS-C006`(패턴 인용) | 2 | 무변경 |
| `--url`인데 `FS_OFFLINE=1` | `FS-N002` | 2 | 무변경 |
| `--url` 스킴이 `file:`/`ftp:` | `FS-N001` | 2 | 무변경 |
| `--url`에 userinfo(`user:pass@`) | `FS-N001` | 2 | 무변경 |
| `--url`이 사설/루프백/메타데이터로 해석 | `F019 POLICY_HOST`(sub `ssrf`) | 16 | 기록 |
| `--url` 호스트가 allowlist 밖 | `F019 POLICY_HOST`(sub `host_not_allowed`) | 16 | 기록 |
| robots `Disallow` | `F018 POLICY_ROBOTS` | 16 | 기록 |
| robots 요청 자체가 5xx | 1회 재시도 후 **전면 Disallow** + `robots_unavailable` 경고 | 16 | 기록 |
| robots 요청이 네트워크 오류 | 위와 같음(정책 `robots.on_unavailable=allow`면 허용 + 경고) | 16 | 기록 |
| robots 요청이 401/403 | **전면 Disallow**로 간주 | 16 | 기록 |
| 호스트 최소 간격 미경과 | `F020 POLICY_RATE`(sub `min_interval`) | 16 | 기록 |
| DNS 실패/연결 거부/타임아웃 | `F003 BLOCKED_STATUS`(sub `unreachable`, `signal`에 원인) | 13 | 기록 |
| HTTP 404/410 | `F003`(sub `http_404`) | 13 | 기록 |
| HTTP 200 + 로그인 폼 | `F005 LOGIN_WALL`(**콘텐츠가 없을 때만** 13, 있으면 경고) | 13 | 기록 |
| HTTP 200 + 내장 차단 문구 | `F004 BLOCKED_MARKER`(콘텐츠가 없을 때만 13) | 13 | 기록 |
| HTTP 200 + 항목 0 | `F001 EMPTY` | 11 | 기록 |
| 본문이 상한 초과(전송·해제) | **잘린 본문으로 판정하지 않는다** — `truncated=1`, `F003(sub=unreachable, signal=body_truncated)` | 13 | `truncated=1` |
| 압축 해제가 상한 초과 | 위와 같음(증분 해제 중단) | 13 | `truncated=1` |
| 모르는 `Content-Encoding`(`br` 등) | `F003(sub=encoding)` | 13 | 기록 |
| 디코딩 불가 | `FS-S003`(힌트 `--allow-cp949`) | 2 | 무변경 |
| `--file`이 `--root` 밖 | `FS-S005` | 2 | 무변경 |
| `--file`이 심볼릭 링크/정션/장치/FIFO | `FS-S006` | 2 | 무변경 |
| `--html`과 `--expect-sha256` 불일치 | `F021 INTEGRITY`(sub `body_sha`) | 20 | 기록(integrity_blocked) |
| 원장 없음(`check` 본실행) | 자동 `init`(디렉터리 생성 + WAL) | — | 생성 |
| 원장 없음 + `--dry-run` | **만들지 않는다.** `BaselineState.empty()` + 경고 `ledger_missing` | 0/… | 무변경 |
| 체인 테일 손상 | `F021 INTEGRITY`(sub `chain_broken`), **기록 거부** | 20 | 무변경 |
| `--expect-head` 불일치 | `F021 INTEGRITY`(sub `head_mismatch`), **기록 거부** | 20 | 무변경 |
| `meta.chain_len` > `MAX(seq)` | `F021`(sub `chain_broken`) | 20 | 무변경 |
| `--db`가 `:memory:`/`file:` 접두/제어문자 | `FS-S002` | 2 | 무변경 |
| 원장이 우리 것이 아님 | `FS-L002` | 1 | 무변경 |
| 원장 스키마 미래 버전 | `FS-L003` | 1 | 무변경 |
| 같은 입력(`--record-once`) | 재생(replay) | **기존 exit** | 무변경 |
| `--accept` 대상 코드가 수용 불가(11·13·16·20) | `FS-U004` | 2 | 무변경 |
| `--accept` 사유 40자 미만 | `FS-U005` | 2 | 무변경 |
| ⑬ 출력 실패(⑪ 뒤) | `FS-S004` + "판정은 원장에 기록되었다(run N)" | 1 | **기록됨** |
| `--out`이 `--root` 밖 | `FS-S010` | 2 | 무변경 |
| 위험 플래그에 `--reason` 없음 | `FS-U007` | 2 | 무변경 |
| 예상 밖 예외 | `FS-X001`(`--verbose`만 traceback) | 1 | 무변경(롤백) |

### 2.5 `--accept`(수용)의 상태와 규칙

- 문법: `check --accept F014 --reason "2026-12-11 개편 예정 — 새 레이아웃 승인됨"`. 한 번에 최대 10개, 같은 코드 중복은 `FS-U004`.
- **가능한 코드**: `F002 PARTIAL(12)`·`F008/F009/F010 DRIFT(14)`·`F011~F017 SUSPECT(15)`. **불가**: `F001 EMPTY`·`F003~F007 BLOCKED_PAGE`·`F018~F020 POLICY`·`F021 INTEGRITY`(D9).
- **효과**: 그 finding을 `accepted=1`로 표시하고 **exit 계산에서 제외**한다. `findings[]`·`codes[]`에는 남는다(감사 증거). 남은 finding으로 exit을 다시 고른다.
- **사유**: `strip()` 후 **40자 이상**. 미달이면 `FS-U005`. 사유는 `fetch_findings.accept_reason`에 저장된다.
- **기록**: `audit_events(kind='accept')` + finding 행의 `accepted=1`. `history --accepted`로 "무엇을 왜 넘겼나"가 나온다.
- **남용 감시**: `doctor` D12가 최근 20회의 `accepted_count / total`을 보여 주고, `policy.accept.max_ratio`(기본 0.5)를 넘으면 WARN.
- **금지**: "전부 수용" 편의 플래그(`--accept-all`)는 **만들지 않는다**. 수용은 코드 이름을 하나씩 대야 한다.

---

## 3. 데이터 모델 (`models.py` — 정확한 내용)

### 3.1 상수·Enum

```python
# models.py — 패키지 내부 import 0
from __future__ import annotations

import hashlib, json, re, urllib.parse
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone, timedelta
from enum import Enum, IntEnum
from typing import Any, Iterable, Literal, Mapping, Sequence

SCHEMA_VERSION = 1                    # DB 스키마 = meta.schema_version
TOOL_VERSION = "0.1.0"
CHAIN_VERSION = "fs-chain/1"
APPLICATION_ID = 0x46534E54           # 'FSNT' = 1179864660
DEFAULT_DB_REL = ".fetch-sentry/ledger.db"
DEFAULT_UA = "fetch-sentry/0.1 (+contract-check; contact: unset)"
KST = timezone(timedelta(hours=9))    # 표시용 고정 오프셋(D12)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class _IntEnum(IntEnum):
    """int()·비교·JSON이 모두 정수로 동작하도록 __str__을 고정한다(A07)."""
    def __str__(self) -> str:      # f"{Exit.EMPTY}" == "11"
        return str(int(self))
    def __format__(self, spec: str) -> str:
        return format(int(self), spec)


class Exit(_IntEnum):
    """종료 코드 정본(정본 8개 + INTEGRITY 1개, D21)."""
    OK          = 0
    INTERNAL    = 1     # 환경·내부 오류(원장 손상·미지원 스키마·출력 실패)
    USAGE       = 2     # 인자·계약·설정 오류
    EMPTY       = 11    # min_items 미달
    PARTIAL     = 12    # 필수 필드 결측
    BLOCKED     = 13    # 도달 실패(HTTP·로그인·캡차·봇차단)
    DRIFT       = 14    # 기준선 대비 구조·건수·앵커 변동
    SUSPECT     = 15    # 값 이상(0원·음수·통화·범위·동결·중복·자리표시·노후)
    POLICY      = 16    # robots·호스트·요율 정책으로 요청하지 않음
    INTEGRITY   = 20    # 입력·원장 무결성(sha 불일치·체인 손상)


class Verdict(str, Enum):
    """exit에서 1:1 파생. exit_for()가 유일한 변환기다."""
    OK = "OK"
    EMPTY = "EMPTY"
    PARTIAL = "PARTIAL"
    BLOCKED_PAGE = "BLOCKED_PAGE"
    DRIFT = "DRIFT"
    SUSPECT = "SUSPECT"
    POLICY = "POLICY"
    INTEGRITY = "INTEGRITY"

    def __str__(self) -> str:      # f"{Verdict.OK}" == "OK" (Enum 기본은 'Verdict.OK')
        return self.value


class Method(str, Enum):
    """값이 나온 단계(우선순위 낮을수록 강하다)."""
    JSONLD = "jsonld"
    META = "meta"
    SELECTOR = "selector"
    REGEX = "regex"
    NONE = "none"

    def __str__(self) -> str:
        return self.value


METHOD_RANK = {Method.JSONLD: 0, Method.META: 1,
               Method.SELECTOR: 2, Method.REGEX: 3, Method.NONE: 9}


class Kind(str, Enum):
    HTML_LIST = "html-list"       # 앵커 여러 개
    HTML_SINGLE = "html-single"   # 레코드 1개(상품 상세)
    TABLE = "table"               # <table> 행 = 항목
    JSON = "json"                 # JSON 문서(배열 또는 단일 객체)
    CSV = "csv"                   # CSV 헤더 = 필드

    def __str__(self) -> str:
        return self.value


class Severity(str, Enum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"

    def __str__(self) -> str:
        return self.value


class Scope(str, Enum):
    TARGET = "target"
    FIELD = "field"

    def __str__(self) -> str:
        return self.value


class RobotsPolicy(str, Enum):
    STRICT = "strict"    # Disallow → 요청 안 함(16)
    WARN = "warn"        # Disallow → 요청은 하되 경고 + exit 16은 아님(F018 severity WARN)
    OFF = "off"          # 확인하지 않음(--url에서만 허용, audit에 남긴다)

    def __str__(self) -> str:
        return self.value


# --- 코드 → exit 고정 표(정본). finding은 이 표 밖의 exit을 가질 수 없다. ---
CODE_EXIT: dict[str, Exit] = {
    "F001": Exit.EMPTY, "F002": Exit.PARTIAL,
    "F003": Exit.BLOCKED, "F004": Exit.BLOCKED, "F005": Exit.BLOCKED,
    "F006": Exit.BLOCKED, "F007": Exit.BLOCKED,
    "F008": Exit.DRIFT, "F009": Exit.DRIFT, "F010": Exit.DRIFT,
    "F011": Exit.SUSPECT, "F012": Exit.SUSPECT, "F013": Exit.SUSPECT,
    "F014": Exit.SUSPECT, "F015": Exit.SUSPECT, "F016": Exit.SUSPECT,
    "F017": Exit.SUSPECT,
    "F018": Exit.POLICY, "F019": Exit.POLICY, "F020": Exit.POLICY,
    "F021": Exit.INTEGRITY,
}

EXIT_PRIORITY: tuple[int, ...] = (20, 16, 13, 11, 12, 14, 15)
EXIT_TO_VERDICT: dict[int, Verdict] = {
    0: Verdict.OK, 11: Verdict.EMPTY, 12: Verdict.PARTIAL, 13: Verdict.BLOCKED_PAGE,
    14: Verdict.DRIFT, 15: Verdict.SUSPECT, 16: Verdict.POLICY, 20: Verdict.INTEGRITY,
}
ACCEPTABLE = frozenset({"F002", "F008", "F009", "F010",
                        "F011", "F012", "F013", "F014", "F015", "F016", "F017"})
NEVER_ACCEPT = frozenset({"F001", "F003", "F004", "F005", "F006", "F007",
                          "F018", "F019", "F020", "F021"})


def exit_for(code: str) -> Exit:
    """코드 → exit. 모르는 코드는 내부 오류(계약 버그를 조용히 넘기지 않는다)."""
    try:
        return CODE_EXIT[code]
    except KeyError as exc:
        raise InternalError(f"FS-X002 unknown finding code: {code}") from exc


def verdict_for(exit_code: int) -> Verdict:
    try:
        return EXIT_TO_VERDICT[int(exit_code)]
    except KeyError as exc:
        raise InternalError(f"FS-X003 not a verdict exit: {exit_code}") from exc
```

**상한 상수**(정책으로 **낮출 수만** 있다; 올리는 것은 `--allow-high-limits` + 근거 기록)

```python
HARD = {
    "max_bytes": 32 * 1024 * 1024,          # 압축 해제 후 본문
    "max_wire_bytes": 64 * 1024 * 1024,     # 압축 상태 바이트
    "max_tags": 400_000,
    "max_depth": 400,
    "max_text_node": 1_000_000,
    "max_items": 2_000,
    "max_fields": 64,
    "max_field_bytes": 4_096,
    "max_contract_bytes": 256 * 1024,
    "max_snapshot_mb": 2_048,
    "max_redirects": 10,
    "max_regex_count": 64,
    "max_regex_len": 400,
    "max_html_scan_bytes": 32 * 1024 * 1024,
}
```

### 3.2 입력 값 객체 (`Contract`·`FieldSpec`·`RawDoc`)

```python
@dataclass(frozen=True, slots=True)
class FieldSpec:
    """계약의 fields.<name>. 기본값은 '필수 아님·문자열'. """
    name: str                          # 계약 키(정규식 ^[a-z][a-z0-9_]{0,31}$)
    type: Literal["text", "money", "number", "date", "url", "boolean", "enum", "raw"] = "text"
    required: bool = False
    currency: str | None = None        # type=money일 때 'KRW'|'USD'|'EUR'|'JPY'|…
    decimal_style: Literal["auto", "comma", "dot"] = "auto"
    min: float | None = None           # type=number|money
    max: float | None = None
    reject_zero: bool = False
    min_length: int | None = None      # type=text
    max_length: int | None = None
    pattern: str | None = None         # type=text|raw, 검증용(추출 아님)
    enum_values: tuple[str, ...] | None = None
    # 추출 경로(사슬보다 구체적)
    jsonld_path: str | None = None     # 'offers.price' | 'items[].name' | '@graph.0.offers.lowPrice'
    meta_key: str | None = None        # 'product:price:amount' | 'og:title'
    selector: str | None = None        # 'span.price' (item_anchor 기준 상대)
    attr: str | None = None            # 'content' | 'href' | 'data-price' (없으면 텍스트)
    regex: str | None = None           # '(?P<v>[\d,]+)\s*원'
    regex_group: str = "v"             # 명명 그룹 또는 1-기반 숫자(문자열 "1")
    regex_flags: str = ""              # 'i'|'m'|'s' 조합(§6.8). 다른 문자는 FS-C004
    default: str | None = None         # **required=False인 필드에만** 허용
    expect_change: bool = False        # 동결 감지 대상(§2.3)
    allow_missing_ratio: float = 0.0   # 항목 중 이 비율까지 결측 허용(0 = 하나도 안 됨)
    unique: bool = False               # 항목 간 값 중복 금지(F015)


@dataclass(frozen=True, slots=True)
class Contract:
    name: str
    kind: Kind
    sha256: str                        # canonical json의 sha256(로드 시 계산)
    min_items: int = 1
    max_items: int = 50
    item_anchor: str | None = None     # html-list|table 필수
    fields: Mapping[str, FieldSpec] = field(default_factory=dict)
    blocked_markers: tuple[str, ...] = ()
    robots: RobotsPolicy = RobotsPolicy.STRICT
    max_age_hours: int = 36
    extraction_order: tuple[Method, ...] = (Method.JSONLD, Method.META, Method.SELECTOR, Method.REGEX)
    allow_empty: bool = False
    empty_ok_max_streak: int = 2
    allow_cross_host: bool = False
    allowed_status: tuple[int, ...] = (200,)
    record_key: str | None = None      # 항목 키로 쓸 필드명(없으면 앵커 키)
    item_path: str | None = None       # kind=json: 항목 배열 경로('items'|'data.list'). 없으면 items→data→results 순
    empty_reason: str | None = None    # allow_empty=true일 때 필수. 왜 빈 결과가 정상인가(40자)
    table: Mapping[str, Any] = field(default_factory=dict)   # header_row, skip_rows, delimiter, header_map
    snapshot: Literal["never", "on-fail", "always"] = "never"
    source_path: str = ""              # 로드한 파일(상대 경로)
    warnings: tuple[str, ...] = ()

    def field(self, name: str) -> FieldSpec | None:
        return self.fields.get(name)

    @property
    def required_fields(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields.values() if f.required)


@dataclass(frozen=True, slots=True)
class RawDoc:
    """이번 실행의 원문. body가 None이면 획득 실패(§2.1 ②)."""
    body: bytes | None
    sha256: str                        # body가 None이면 빈 문자열
    mode: Literal["url", "html", "file"]
    source: str                        # redact된 URL 또는 상대 경로
    status: int | None = None          # HTTP 상태(로컬이면 None)
    final_url: str | None = None
    redirects: int = 0
    content_type: str | None = None
    encoding: str | None = None
    bytes_raw: int = 0                 # 전송 바이트(압축 상태)
    bytes_body: int = 0                # 수신 본문 바이트(압축 해제 후)
    truncated: bool = False
    error: str | None = None           # 'timeout'|'dns'|'refused'|'tls'|'too_large'|'decompress'
    headers: Mapping[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
```

**계약 스키마(정본 키 표)** — 모르는 키는 `FS-C004`(오타를 조용히 무시하지 않는다)

| 키 | 타입 | 기본 | 의미 |
|---|---|---|---|
| `name` | str (1~64, `[A-Za-z0-9._-]`) | **필수** | 계약 이름. `--target`과 별개 |
| `kind` | `html-list`\|`html-single`\|`table`\|`json`\|`csv` | **필수** | 파서 선택 |
| `min_items` | int ≥ 1 | `1` | 이보다 적으면 `11 EMPTY`(D6·§0.6-5) |
| `max_items` | int ≥ min | `50` | 넘으면 잘라내고 `truncated_items` 경고 + `F010`(sub `too_many`) |
| `item_anchor` | str | `html-list`에서 **필수** | 항목 앵커 셀렉터(§6.2). `table`은 생략하면 `tr` |
| `fields` | object | **필수(≥1)** | 필드 정의(위 `FieldSpec`) |
| `blocked_markers` | str[] | `[]` | 이 문자열이 **텍스트 노드**에 있으면 차단(§7.4) |
| `robots` | `strict`\|`warn`\|`off` | `strict` | robots 정책. 로컬 파일에서는 무시 |
| `max_age_hours` | int ≥ 1 | `36` | 마지막 OK 이후 이 시간을 넘으면 `F017` |
| `extraction_order` | str[] | `["jsonld","meta","selector","regex"]` | 사슬 순서. 모든 method를 포함해야 한다 |
| `allow_empty` | bool | `false` | 0건을 OK로 낮춘다(사유 필수: `empty_reason`) |
| `empty_ok_max_streak` | int ≥ 0 | `2` | 연속 빈 결과 허용 횟수(넘으면 `15`) |
| `allowed_status` | int[] | `[200]` | 이 외 상태는 `F003`(4xx·5xx를 차단으로 본다) |
| `allow_cross_host` | bool | `false` | 리다이렉트가 다른 호스트로 갈 수 있나(§12.2) |
| `record_key` | str | `null` | 항목 키로 쓸 필드. 없으면 앵커 키(§6.9) |
| `item_path` | str | `null` | `kind=json` 전용. 항목 배열 경로(`items`·`data.list`). 없으면 `items`→`data`→`results` 순 탐색(§6.5) |
| `empty_reason` | str (≥40) | `null` | `allow_empty=true`일 때 **필수** — 왜 빈 결과가 정상인가 |
| `table` | object | `{}` | `header_row`(0-based), `skip_rows`, `delimiter`(csv), `header_map`(헤더 텍스트→필드명, §6.5) |
| `snapshot` | `never`\|`on-fail`\|`always` | `never` | `--save-snapshot` 없이도 저장할지 |

**계약 검증 규칙(정확한 순서, `policy.validate_contract`)**

1. JSON 문법 → `FS-C003`(줄·열).
2. 최상위가 object → 아니면 `FS-C004("$")`.
3. 모르는 키 → `FS-C004("$.<key>")`. `blocks_markers` 같은 오타를 잡는다.
4. `name`·`kind`·`fields` 필수 → `FS-C002`.
5. `kind=html-list`인데 `item_anchor` 없음 → `FS-C002("item_anchor")`. `table`은 생략하면 기본 `tr`이다.
6. 필드 이름 정규식·중복·개수(≤`HARD.max_fields`) → `FS-C004`.
7. `default`가 `required=true` 필드에 있음 → `FS-C004`(기본값으로 필수를 채우면 "빈 파싱"이 성공이 된다).
7-1. `required=true` 필드가 **하나도 없음** → `FS-C004("$.fields")`. 전부 optional인 계약은 "아무거나 통과"이고, `item_count`(D4)의 기준도 없다.
8. `type=money`인데 `currency` 없음 → `FS-C004`.
9. `min > max` → `FS-C004`.
10. `selector` 문법(§6.2 부분집합) → `FS-C005`. `attr`가 `[A-Za-z0-9_:.-]` 밖 → `FS-C004`.
11. `regex` 컴파일 + ReDoS 검사(§12.5) → `FS-C006`. `pattern`(검증용)도 **같은 검사**를 받는다. `regex_flags`가 `i`·`m`·`s` 밖 → `FS-C004`.
12. `extraction_order`가 `Method` 전부를 포함하고 중복 없음 → `FS-C004`.
13. `allow_empty=true`인데 `empty_reason` 없거나 40자 미만 → `FS-C004`(빈 결과를 허용하는 이유를 계약에 적게 한다).
14. `min_items > max_items` → `FS-C004`.
15. `max_age_hours < 1` → `FS-C004`.
16. `kind=json` + `item_path`의 각 구간이 `[A-Za-z_][A-Za-z0-9_]*`, `[n]` 인덱스 또는 점 표기 → 아니면 `FS-C004`. 다른 kind에 `item_path`가 있으면 `FS-C004`(오타를 조용히 무시하지 않는다).
17. `kind=table` + `table.header_map`의 값이 계약 필드명이 아니면 `FS-C004`.
18. 통과하면 canonical JSON(`json.dumps(..., sort_keys=True, separators=(",",":"), ensure_ascii=False)`)의 sha256을 `Contract.sha256`에 넣는다.

### 3.3 추출 값 객체 (`Item`·`FieldValue`·`ExtractResult`·`Dom`)

```python
@dataclass(frozen=True, slots=True)
class FieldValue:
    field: str
    raw: str | None                    # 원문 표기(≤HARD.max_field_bytes)
    norm: str | None                   # 정규화 값('KRW:189000' | '2026-12-11' | 'text:…')
    unit: str | None                   # 'KRW' | 'KRW(comma-inferred)' | None
    method: Method = Method.NONE
    absent: bool = False               # 필드가 없음(채워졌으나 비었으면 absent 아님)
    invalid: str | None = None         # 'not_money'|'out_of_range'|'empty'|'too_long'


@dataclass(frozen=True, slots=True)
class Item:
    index: int                         # 0-based
    key: str                           # record_key 또는 anchor key(≤128자)
    values: Mapping[str, FieldValue]
    anchor: str | None = None          # 'li.product:nth=3'
    method: Method = Method.SELECTOR   # 항목을 찾은 방법

    def get(self, name: str) -> FieldValue | None:
        return self.values.get(name)


@dataclass(frozen=True, slots=True)
class Anchors:
    selector: str
    matched: int                       # 앵커 노드 수(빈 앵커 포함)
    filled: int                        # 필수 필드가 1개 이상 채워진 앵커 수(= item_count, D4)
    item_keys: tuple[str, ...]
    tags: tuple[str, ...]              # 앵커 태그열(순서 유지, 구조 해시용)
    classes: tuple[str, ...]           # 앵커 class 토큰열(정렬 후 해시)


@dataclass(frozen=True, slots=True)
class ExtractResult:
    items: tuple[Item, ...]
    anchors: Anchors
    methods: Mapping[str, int]         # field -> 그 method로 채워진 항목 수
    structure_sha256: str              # 앵커 태그열 + 필드 존재 패턴
    anchor_hash: str                   # item_keys의 sha256
    truncated_items: bool = False
    truncated_fields: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Node:
    tag: str                           # 소문자
    attrs: Mapping[str, str]
    text: str                          # 직접 텍스트만(자식 텍스트 제외)
    children: tuple[int, ...]          # Dom.nodes 인덱스
    parent: int | None
    depth: int
    start: int                         # 원문 오프셋(증거용)


@dataclass(frozen=True, slots=True)
class Dom:
    nodes: tuple[Node, ...]
    text_nodes: tuple[tuple[int, str], ...]    # (node index, 정규화 텍스트)
    title: str | None
    meta: Mapping[str, str]                    # name/property/http-equiv → content(소문자 키)
    jsonld: tuple[Mapping[str, Any], ...]      # 파싱된 <script type=application/ld+json>
    tag_count: int
    max_depth: int
    truncated: bool = False
    warnings: tuple[str, ...] = ()
```

**`Dom` 불변식**(테스트가 단언)

- `nodes[0]`은 합성 루트(`tag="#document"`, `parent=None`, `depth=0`)다. `children`은 위상 순서(부모 < 자식)다.
- `text_nodes`는 `tag in ("#text",)`인 노드만이고, 값은 1회 엔터티 디코딩 + 공백 접기 후다(A13).
- `meta` 키는 **소문자**이고 `<meta>`의 `property`/`name`/`http-equiv` 중 하나에서 왔다. `content`가 없으면 빈 문자열. **`itemprop`은 여기에 넣지 않는다**(§6.7이 요소를 따로 스캔).

### 3.3.1 보조 입출력 타입 (이름만 쓰고 정의가 없던 것 — R42)

```python
# models.py
type Status = Literal["PASS", "WARN", "FAIL", "SKIP"]     # 3.10 호환: 평범한 Literal 별칭

@dataclass(frozen=True, slots=True)
class Signals:
    """policy.load_signals()의 결과. **전부 소문자·NFC·공백 접기** 상태."""
    blocked: tuple[str, ...]
    login: tuple[str, ...]
    captcha: tuple[str, ...]
    challenge: tuple[str, ...]
    placeholder: tuple[str, ...]
    min_text_for_marker: int = 20

@dataclass(frozen=True, slots=True)
class AcceptSpec:
    code: str          # 'F014'
    reason: str        # strip 후 40자 이상

@dataclass(frozen=True, slots=True)
class DriftMetrics:
    count_ratio: float | None
    anchor_jaccard: float | None
    structure_changed: bool | None

@dataclass(frozen=True, slots=True)
class CheckResult:
    id: str            # 'D01' | 'S01'
    status: Status
    detail: str

# policy.py
@dataclass(frozen=True, slots=True)
class RobotsRules:
    rules: tuple[tuple[bool, str], ...]     # (allow?, path) — 최장 일치(§9.2)
    crawl_delay: float | None = None
    allow_all: bool = False
    disallow_all: bool = False
    truncated: bool = False                 # 상한에서 잘렸다 → 매치 없는 경로는 거부

@dataclass(frozen=True, slots=True)
class RobotsDecision:
    allowed: bool
    sub: str | None = None                  # 'disallow'|'unavailable'|'disallow_all'
    called: bool = False                    # 대상 요청을 실제로 보냈나
    retry_after_s: int | None = None

@dataclass(frozen=True, slots=True)
class RobotsFetch:
    rules: RobotsRules
    http_status: int | None = None
    body_sha256: str | None = None
    fetched_at: str = ""
    error: str | None = None                # 'unavailable'|'unreachable'|'too_large'

class RateLimited(Exception):
    """ledger.touch_host가 던진다 → F020(cross-process). exit 16."""
    def __init__(self, wait_s: float):
        super().__init__(f"rate limited: {wait_s:.1f}s")
        self.wait_s = wait_s

# ledger.py
@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    head: str                    # 마지막 entry_hash(빈 체인은 '0'*64)
    checked: int
    present: bool = True         # 원장 파일·테이블이 없었나(§10.7)
    broken_at: int | None = None
    reason: str | None = None    # 'entry_hash'|'prev_hash'|'seq_gap'|'chain_len'|'head_mismatch'

@dataclass(frozen=True, slots=True)
class InitResult:
    created: bool
    path: Path
    schema_version: int

@dataclass(frozen=True, slots=True)
class HistoryRow:
    seq: int
    at: str
    mode: str
    http_status: int | None
    item_count: int
    anchor_count: int
    exit_code: int
    verdict: str
    primary_code: str
    codes: tuple[str, ...]
    elapsed_ms: int
    consecutive_fail: int
    needs_attention: bool
    same_content: bool

@dataclass(frozen=True, slots=True)
class HistoryTable:
    target: str
    contract: str
    rows: tuple[HistoryRow, ...]
    baseline: BaselineState | None
    drift: DriftMetrics | None
    artifact: str | None
```

- `type X = …`(PEP 695)는 **3.10에서 불가**하므로 쓰지 않는다. 위 코드의 `type Status = …`는 설명용이고, 실제로는 `Status = Literal[...]` 대입문으로 쓴다(요구: 3.10+).

### 3.4 판정 값 객체 (`Finding`·`Report`·`RunContext`·`BaselineState`)

```python
@dataclass(frozen=True, slots=True)
class Finding:
    code: str                          # 'F001'..'F021'
    exit: Exit                         # CODE_EXIT[code] (고정)
    severity: Severity
    sub_code: str                      # 'zero'|'http_429'|'count'|'frozen'|…
    detail: str                        # ≤500자, 사람이 읽는 한 줄(새니타이즈됨)
    field: str | None = None
    item_index: int | None = None
    evidence_ref: str | None = None    # 'item[3].price' | 'node:1201'|'signal:cf_challenge'
    policy_key: str = ""
    accepted: bool = False
    accept_reason: str | None = None
    finding_id: str = ""               # 결정적 id(§3.5)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.finding_id, "code": self.code, "exit": int(self.exit),
            "severity": str(self.severity), "sub_code": self.sub_code,
            "field": self.field, "item_index": self.item_index,
            "detail": self.detail, "evidence_ref": self.evidence_ref,
            "policy_key": self.policy_key, "accepted": self.accepted,
        }


@dataclass(frozen=True, slots=True)
class Metrics:
    item_count: int
    anchor_count: int
    expected_min: int
    fields_required: int
    fields_present: int                # 필수 필드가 채워진(absent=False) (항목,필드) 쌍 수
    fields_missing: int                # absent 또는 invalid인 쌍 수(F002 기준)
    missing_by_field: Mapping[str, int]
    truncated: bool                    # 본문이 잘렸나(→ 13)
    truncated_items: bool
    truncated_fields: bool
    truncated_findings: bool           # max_findings에서 잘렸다면 true (R08)
    methods: Mapping[str, int]
    count_delta_ratio: float | None    # |n-base|/max(base,1), 기준선 없으면 None
    anchor_jaccard: float | None
    structure_changed: bool | None
    consecutive_fail: int
    consecutive_suspect: int
    last_ok_at: str | None
    baseline_age_hours: float | None

    def to_json(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Report:
    schema: str = "fs-report/1"
    generated_at: str | None = None     # --no-timestamp면 None
    target: str = ""
    contract: str = ""                  # '<name>@<sha16>'
    exit: Exit = Exit.OK
    verdict: Verdict = Verdict.OK
    primary_code: str | None = None
    codes: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    metrics: Metrics | None = None
    run_id: int | None = None
    recorded: bool = False
    replayed: bool = False
    chain_head: str | None = None
    snapshot_path: str | None = None
    warnings: tuple[str, ...] = ()
    needs_attention: bool = False
    strict_failed: bool = False
    dry_run: bool = False

    def to_json(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class BaselineState:
    present: bool
    set_at: str | None = None
    set_by_run_id: int | None = None
    item_count: int = 0
    anchor_hash: str = ""
    structure_sha256: str = ""
    item_keys: tuple[str, ...] = ()
    value_stats: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    last_ok_at: str | None = None
    last_ok_run_id: int | None = None
    consecutive_fail: int = 0
    consecutive_suspect: int = 0
    consecutive_empty: int = 0
    total_runs: int = 0
    reset_at: str | None = None
    reset_count: int = 0

    @classmethod
    def empty(cls) -> "BaselineState":
        return cls(present=False)


@dataclass(frozen=True, slots=True)
class RunContext:
    """detector가 원장을 모르게 하기 위한 입력 묶음(1.2의 import 금지)."""
    baseline: BaselineState
    previous_runs: tuple[SummaryRun, ...] = ()   # 최신 순, 최대 freeze_runs+1
    chain_ok: bool = True
    ledger_missing: bool = False
    now: datetime | None = None


@dataclass(frozen=True, slots=True)
class SummaryRun:
    run_id: int
    at: str
    exit: Exit
    item_count: int
    body_sha256: str
    values: Mapping[str, Mapping[str, str]]      # field -> item_key -> value_norm
```

### 3.5 예외 계층과 종료 코드 표 (`models.py`)

```python
class FSError(Exception):
    code: str = "FS-X001"
    exit_code: Exit = Exit.INTERNAL
    def __init__(self, message: str, *, hint: str | None = None, detail: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.detail = detail

class UsageError(FSError):      code = "FS-U001"; exit_code = Exit.USAGE
class TargetError(FSError):     code = "FS-T001"; exit_code = Exit.USAGE
class ContractError(FSError):   code = "FS-C004"; exit_code = Exit.USAGE
class PolicyError(FSError):     code = "FS-P001"; exit_code = Exit.USAGE
class NetworkError(FSError):    code = "FS-N001"; exit_code = Exit.USAGE
class InputError(FSError):      code = "FS-S001"; exit_code = Exit.USAGE
class StoreError(FSError):      code = "FS-S008"; exit_code = Exit.INTERNAL
class LedgerError(FSError):     code = "FS-L001"; exit_code = Exit.INTERNAL
class IntegrityError_(LedgerError): code = "FS-L010"; exit_code = Exit.INTEGRITY
class InternalError(FSError):   code = "FS-X001"; exit_code = Exit.INTERNAL
```

**오류 코드 전체 표**(한 곳에서만 정의, CLI·doctor·테스트가 이 표를 읽는다)

| 코드 | 의미 | exit | 힌트 |
|---|---|---|---|
| `FS-U001` | 인자 조합 오류(예: `--url`+`--html`) | 2 | `--help` |
| `FS-U004` | 수용 불가 코드·중복 수용·10개 초과 | 2 | §2.5 |
| `FS-U005` | 수용 사유 40자 미만 | 2 | 사유에 무엇을 확인했는지 적기 |
| `FS-U006` | `--strict-values`와 `--accept` 동시 사용 / `--record-once`와 `--no-record` 동시 사용 | 2 | 둘 중 하나만 |
| `FS-U007` | 위험 플래그(`--allow-private`·`--allow-insecure`·`--allow-high-limits`·`--allow-outside-root`·`--robots off`)에 `--reason`(20자) 없음 | 2 | 왜 필요한지 감사에 남긴다 |
| `FS-T001` | 대상 미등록 + `--contract` 없음 | 2 | `init --register` |
| `FS-T002` | 대상 비활성(`enabled=0`) | 2 | `baseline show` |
| `FS-T003` | 같은 이름의 대상이 이미 있음(`--force-register` 필요) | 2 | `init --force-register` |
| `FS-C001` | `--target` 누락 | 2 | |
| `FS-C002` | 필수 계약 키 누락 | 2 | 부록 C.1 |
| `FS-C003` | 계약 JSON 문법 오류(줄·열) | 2 | |
| `FS-C004` | 계약 스키마 위반(JSON 경로) | 2 | 키 이름 확인 |
| `FS-C005` | 셀렉터가 부분집합 밖 | 2 | `tag.class#id[attr=v]` |
| `FS-C006` | 계약 정규식 위험(ReDoS·컴파일 실패) | 2 | §12.5 |
| `FS-C007` | 계약 파일 상한 초과(256KiB) | 2 | |
| `FS-C008` | 입력 JSON/CSV 문법 오류(줄·열) | 2 | 입력을 고친다 |
| `FS-N001` | 스킴 거부(`file:`,`ftp:`,`gopher:`…)·userinfo 포함·호스트 없음/255자 초과 | 2 | http/https만, `user:pass@`·쿼리 토큰은 vault/redirect로 |
| `FS-N002` | 오프라인 모드에서 `--url` | 2 | `--html` 사용 |
| `FS-N003` | robots `off`를 `--url` 밖에서 지정 | 2 | 로컬은 robots 무관 |
| `FS-S001` | 입력 파일 없음·디렉터리·읽기 실패 | 2 | |
| `FS-S002` | `--db`가 `:memory:`/`file:`/`?`·`#` | 2 | 경로만 |
| `FS-S003` | 디코딩 불가 | 2 | `--allow-cp949` |
| `FS-S004` | 출력 쓰기 실패(⑬) | 1 | 판정은 기록됨 |
| `FS-S005` | 입력이 `--root` 밖 | 2 | `--root`/`--allow-outside-root` |
| `FS-S006` | 심볼릭 링크·정션·장치·FIFO | 2 | 실제 파일만 |
| `FS-S007` | 입력 상한 초과(HARD) | 2 | `--allow-high-limits` |
| `FS-S008` | 원자적 쓰기 실패(재시도 소진) | 1 | 파일 잠금 확인 |
| `FS-S009` | 스냅샷 디렉터리 봉인 실패 | 1 | `--save-snapshot` 경로 |
| `FS-S010` | `--out`이 `--root` 밖(봉인 위반) | 2 | `--out`을 root 안으로 또는 `--allow-outside-root` |
| `FS-L001` | 원장 열기 실패 | 1 | `--db` 확인 |
| `FS-L002` | 원장이 우리 것이 아님 | 1 | `--db` 확인 |
| `FS-L003` | 원장 스키마 미래 버전 | 1 | 도구 업그레이드 |
| `FS-L010` | 체인 손상(verify-chain) | **20** | `--expect-head` |
| `FS-L011` | 체인 테일 손상(check) | **20** | 기록 거부됨 |
| `FS-L012` | 기록 경쟁(재시도 소진) | 1 | 재실행 |
| `FS-L020` | 기준선 행이 없음(`baseline set` 선행 필요) | 1 | `baseline set` |
| `FS-L021` | 마지막 실행이 성공이 아님(기준선 set 거부) | 1 | 먼저 성공해야 함 |
| `FS-L022` | 등록된 스냅샷 파일이 없음 | 1 | `doctor` D10 |
| `FS-P001` | 정책 파일 없음 | 2 | |
| `FS-P002` | 정책 키 오타·타입 오류(줄·키) | 2 | `policy` 미제공 시 기본값 |
| `FS-P003` | 정책 상한을 `HARD` 위로 올리려 함 | 2 | `--allow-high-limits` |
| `FS-X001` | 예상 밖 예외 | 1 | `--verbose` |
| `FS-X010` | `selftest` 실패 | 1 | 실패한 S번호 확인 |
| `FS-X002` | 미지의 finding 코드(내부 버그) | 1 | |
| `FS-X003` | exit→verdict 변환 실패(내부 버그) | 1 | |

### 3.6 직렬화 규칙 (모든 JSON 공통)

1. **키 순서 고정**: `to_json()`이 만든 dict의 삽입 순서를 그대로 쓴다(`sort_keys` 금지). 사람이 읽는 순서가 계약이다.
2. **canonical JSON**(해시용)만 `sort_keys=True, separators=(",",":"), ensure_ascii=False`.
3. `None`은 **키를 빼지 않고** `null`로 낸다(스키마 안정성). 빈 배열은 `[]`.
4. 실수는 **소수 6자리**로 반올림(`round(x, 6)`)해 결정성을 지킨다. 비율·Jaccard가 여기 해당한다.
5. `enum`은 **문자열**로 낸다(`"EMPTY"`, `"jsonld"`). exit만 **정수**다.
6. 시각은 ISO 8601 UTC `2026-12-11T05:12:00Z`(초 단위, 소수점 없음). 표시용 로컬은 text 렌더에서만 만든다(D12).
7. 문자열은 **NFC** 정규화 후 낸다. 제어문자는 이미 새니타이즈됐다(§12.7).
8. `--json`의 최상위는 `{"schema":"fs-cli/1","ok":bool,"command":str,"exit":int,"data":{…}}` 이고, 실패면 `data` 대신 `error`(§13.3).

### 3.7 정책 스키마 (정본 키 표 — 부록 B가 전문)

| 그룹 | 키 | 기본 | 의미 |
|---|---|---|---|
| `network` | `timeout_s` | `10` | 연결+읽기 전체 예산 |
| | `connect_timeout_s` | `5` | 연결만 |
| | `max_redirects` | `3` | `HARD.max_redirects` 이하 |
| | `allow_private` | `false` | SSRF 예외(테스트·사내망 전용) |
| | `user_agent` | `DEFAULT_UA` | robots 판정에도 같은 UA를 쓴다 |
| | `min_interval_s` | `2.0` | 호스트당 최소 간격(§9.5) |
| | `robots_ttl_h` | `24` | robots 캐시 수명 |
| | `robots_timeout_s` | `5` | robots 요청 예산 |
| | `max_robots_bytes` | `512000` | robots.txt 상한 |
| | `verify_tls` | `true` | 끄는 것은 테스트 전용(`--allow-insecure` + 사유 20자 + 경고) |
| | `allow_hosts` | `[]` | 비어 있지 않으면 호스트 allowlist(정확 또는 `.suffix`) |
| | `max_location_bytes` | `8192` | `Location` 헤더 상한(R14) — 넘으면 리다이렉트 거부 |
| | `max_redirect_hops_cross_host` | `1` | 다른 호스트로의 리다이렉트는 최대 1회 |
| `limits` | `max_bytes` | `8 MiB` | 본문(압축 해제 후) |
| | `max_wire_bytes` | `16 MiB` | 전송 바이트 |
| | `max_tags` | `200000` | DOM 태그 수 |
| | `max_depth` | `200` | DOM 깊이 |
| | `max_items` | `1000` | 계약 `max_items`의 상한 |
| | `max_field_bytes` | `512` | 필드 원문 보관 상한 |
| | `max_ngram_chars` | `200000` | 텍스트 스캔 상한 |
| | `max_findings` | `300` | 리포트 finding 상한 |
| | `chain_verify_tail` | `50` | `check`가 검증하는 체인 꼬리 |
| | `regex_budget_ms` | `2000` | 정규식 실행 예산(호출 사이 검사, §12.5) |
| | `max_regex_count` | `64` | 계약 정규식 개수 상한 |
| | `max_regex_len` | `400` | 패턴 길이 상한 |
| `attention` | `fail_streak` | `3` | `needs_attention`(문서 "연속 3회") |
| | `suspect_streak` | `5` | `needs_attention` |
| | `empty_streak` | `2` | 계약 `allow_empty` 기본 상한 |
| `drift` | `count_ratio` | `0.30` | ±30% |
| | `anchor_jaccard` | `0.70` | 이하면 앵커 드리프트 |
| | `min_baseline_items` | `3` | 기준선 항목이 이보다 적으면 드리프트 검사 안 함 |
| | `field_presence_delta` | `0.25` | 필수 필드 채움률이 이만큼 떨어지면 `F002`(sub `presence_drop`) |
| `values` | `freeze_runs` | `4` | 동결 판정 실행 수 |
| | `min_distinct_for_freeze` | `2` | 기준선 distinct가 이보다 작으면 동결 검사 안 함 |
| | `range_tolerance` | `0.02` | 계약 min/max의 2% 여유(반올림 오탐 방지) |
| | `zero_sentinels` | `[-1, 999999999, 9999999]` | 센티널(**0은 없다** — 0은 `reject_zero`가 결정, D29) |
| | `max_price_jump_ratio` | `10.0` | 직전 OK 대비 10배 넘으면 `F013`(sub `jump`) |
| | `duplicate_ratio` | `0.5` | 항목 키 중복이 이 비율 이상이면 `F015` |
| `signals` | `blocked_file` | `signals.blocked.txt` | 차단·로그인·캡차 어휘(부록 C.3) |
| | `placeholder_file` | `signals.placeholder.txt` | 자리표시 문구(부록 C.4) |
| | `min_text_for_marker` | `20` | 텍스트가 이보다 짧으면 마커 스캔 생략(빈 페이지 오탐 방지) |
| | `challenge_statuses` | `[401,403,429,451,503,999]` | 차단으로 보는 상태 |
| `extract` | `jsonld_items_priority` | `true` | JSON-LD 항목이 HTML 앵커보다 우선하나(D2·T-JLD-22) |
| | `document_regex_bytes` | `65536` | 문서 전역 regex 입력 슬라이스 |
| | `item_regex_bytes` | `4096` | 항목 스코프 regex 입력 슬라이스 |
| `robots` | `crosscheck` | `restrictive` | `robotparser` 불일치 시 `restrictive`(AND) 또는 `rfc`(우리 판정) |
| | `on_unavailable` | `disallow` | 5xx·무응답 시 `disallow`(RFC 9309) 또는 `allow` |
| | `percent_encode` | `true` | robots 경로 비교 전 비ASCII를 퍼센트 인코딩 |
| `terms` | `reference_year` | `null` | 연도 추정 기준(`--reference-date`가 우선) |
| `accept` | `max_ratio` | `0.50` | `doctor` D12 경고 임계 |
| `snapshot` | `keep_last` | `20` | 대상당 보존 개수 |
| | `max_total_mb` | `200` | 전체 상한 |
| | `dir` | `./.fetch-sentry/snapshots` | `snapshot=on-fail`·`always`이고 `--save-snapshot`이 없을 때의 기본 쓰기 경로(§4.7) |
| `security` | `redact_params` | `[token,key,sig,signature,session,password,auth,code,access_token]` | URL 마스킹 |
| | `redact_values` | `true` | 쿼리 **값**에도 `RE_SECRET` 2차 마스킹(R45) |
| `severity` | `strict_values` | `false` | `--strict-values`의 기본 |
| | `policy_warn_is_exit16` | `true` | `robots=warn`에서도 16을 낼지 |

- **모든 값은 `--set key=value`로 덮을 수 있다**(점 표기). 리스트는 **JSON 값**을 받는다(`--set 'values.zero_sentinels=[-1,999999999]'`).
- 모르는 키는 `FS-P002`(키 이름 + 가까운 키 제안 1개).
- 정책 해시는 **병합 후 canonical JSON의 sha256**이고 `fetch_runs.policy_sha256`에 남는다.

### 3.8 정책 로더·해시

```python
# policy.py
def load_policy(path: Path | None, overrides: Sequence[tuple[str, str]], *,
                root: Path) -> tuple[Mapping[str, Any], str]:
    """기본 정책 → 파일 → --set 순으로 깊은 병합하고 (policy, sha256)을 돌려준다.

    - 파일은 JSON만 받는다(YAML은 받지 않는다 — 이 도구의 기본 정책은 JSON 하나로 충분하다).
    - 리스트는 **교체**한다(병합 아님).
    - 모르는 키·타입 오류 → PolicyError(FS-P002, 줄·키).
    - HARD 상한을 넘는 값 → PolicyError(FS-P003) unless allow_high_limits.
    """

def policy_hash(policy: Mapping[str, Any]) -> str:
    """canonical JSON의 sha256(64 hex)."""

def get(policy: Mapping[str, Any], dotted: str, default: Any = None) -> Any: ...

def load_signals(policy, root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """blocked 마커·placeholder 문구를 파일에서 읽는다(소문자·NFC·공백 접기).
    파일이 없으면 내장 최소 집합 + 경고 `signals_missing`."""
```

---

## 4. 원장 (`ledger.py`)

### 4.1 DDL 전문 (`ledger.CORE_STATEMENTS`)

```sql
-- 연결 직후 (모든 연결 — synchronous는 **연결 단위** pragma다: R11·D26):
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = FULL;          -- 쓰기 연결. 감사 원장의 가치는 내구성이다(§4.3)
-- init에서만 (파일에 영구):
PRAGMA journal_mode = WAL;
PRAGMA application_id = 1179864660; -- 0x46534E54 = 'FSNT'
PRAGMA user_version = 1;

-- 시각 열은 **전부** UTC 'YYYY-MM-DDTHH:MM:SSZ'만 받는다(R24). 그래야 문자열 비교·MAX()가 옳다.
-- 반복되는 CHECK는 아래 GLOB을 그대로 쓴다:
--   <col> GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
             CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
);

-- ---------- 계약(불변) ----------
CREATE TABLE IF NOT EXISTS fetch_contracts (
  contract_id  TEXT PRIMARY KEY CHECK (length(contract_id) BETWEEN 3 AND 96),
  name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sha256       TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  json         TEXT NOT NULL,                    -- canonical JSON(정본)
  source_path  TEXT NOT NULL CHECK (length(source_path) BETWEEN 1 AND 1024),
  kind         TEXT NOT NULL CHECK (kind IN ('html-list','html-single','table','json','csv')),
  min_items    INTEGER NOT NULL CHECK (min_items >= 1),
  max_items    INTEGER NOT NULL CHECK (max_items >= min_items),
  order_json   TEXT NOT NULL,                    -- '["jsonld","meta","selector","regex"]'
  created_at   TEXT NOT NULL
               CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  UNIQUE (name, sha256)
);
CREATE INDEX IF NOT EXISTS idx_contracts_sha  ON fetch_contracts(sha256);
CREATE INDEX IF NOT EXISTS idx_contracts_name ON fetch_contracts(name, created_at DESC);

-- ---------- 대상(운영 중 변하는 유일한 표) ----------
CREATE TABLE IF NOT EXISTS fetch_targets (
  target_id   INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE
              CHECK (length(name) BETWEEN 1 AND 64 AND name NOT GLOB '*[^A-Za-z0-9._-]*'),
  contract_id TEXT NOT NULL REFERENCES fetch_contracts(contract_id) ON DELETE RESTRICT,
  url         TEXT CHECK (url IS NULL OR length(url) BETWEEN 1 AND 2048),  -- redact된 URL
  url_sha256  TEXT CHECK (url_sha256 IS NULL OR length(url_sha256) = 64),
  enabled     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  note        TEXT CHECK (note IS NULL OR length(note) <= 500),
  created_at  TEXT NOT NULL
              CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  retired_at  TEXT
              CHECK (retired_at IS NULL OR retired_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  CHECK (retired_at IS NULL OR retired_at >= created_at),
  CHECK (enabled = 0 OR retired_at IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_targets_contract ON fetch_targets(contract_id);

-- ---------- 실행(append-only) ----------
CREATE TABLE IF NOT EXISTS fetch_runs (
  run_id            INTEGER PRIMARY KEY,
  target_id         INTEGER NOT NULL REFERENCES fetch_targets(target_id) ON DELETE RESTRICT,
  seq               INTEGER NOT NULL CHECK (seq >= 1),        -- 대상 안에서 1부터(삭제 없음)
  mode              TEXT NOT NULL CHECK (mode IN ('url','html','file')),
  started_at        TEXT NOT NULL
                    CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  finished_at       TEXT NOT NULL
                    CHECK (finished_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                           AND finished_at >= started_at),
  elapsed_ms        INTEGER NOT NULL CHECK (elapsed_ms >= 0),
  -- 입력
  source            TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 2048),  -- redact된 URL|상대경로
  final_url         TEXT CHECK (final_url IS NULL OR length(final_url) <= 2048),
  http_status       INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 999),
  redirect_count    INTEGER NOT NULL DEFAULT 0 CHECK (redirect_count >= 0),
  content_type      TEXT CHECK (content_type IS NULL OR length(content_type) <= 200),
  encoding          TEXT CHECK (encoding IS NULL OR length(encoding) <= 40),
  bytes_raw         INTEGER NOT NULL DEFAULT 0 CHECK (bytes_raw >= 0),
  bytes_body        INTEGER NOT NULL DEFAULT 0 CHECK (bytes_body >= 0),
  body_sha256       TEXT CHECK (body_sha256 IS NULL OR (length(body_sha256) = 64
                       AND body_sha256 NOT GLOB '*[^0-9a-f]*')),
  truncated         INTEGER NOT NULL DEFAULT 0 CHECK (truncated IN (0,1)),
  -- 계약·정책(재현의 핵심)
  contract_id       TEXT NOT NULL REFERENCES fetch_contracts(contract_id) ON DELETE RESTRICT,
  contract_sha256   TEXT NOT NULL CHECK (length(contract_sha256) = 64),
  policy_sha256     TEXT NOT NULL CHECK (length(policy_sha256) = 64),
  -- 추출·판정
  item_count        INTEGER NOT NULL DEFAULT 0 CHECK (item_count >= 0),
  anchor_count      INTEGER NOT NULL DEFAULT 0 CHECK (anchor_count >= 0),
  anchor_hash       TEXT CHECK (anchor_hash IS NULL OR length(anchor_hash) = 64),
  structure_sha256  TEXT CHECK (structure_sha256 IS NULL OR length(structure_sha256) = 64),
  item_keys_json    TEXT NOT NULL DEFAULT '[]',
  methods_json      TEXT NOT NULL DEFAULT '{}',
  fields_missing    INTEGER NOT NULL DEFAULT 0 CHECK (fields_missing >= 0),
  verdict           TEXT NOT NULL CHECK (verdict IN (
                      'OK','EMPTY','PARTIAL','BLOCKED_PAGE','DRIFT','SUSPECT','POLICY','INTEGRITY')),
  exit_code         INTEGER NOT NULL CHECK (exit_code IN (0,11,12,13,14,15,16,20)),
  primary_code      TEXT NOT NULL DEFAULT ''
                    CHECK (primary_code = '' OR (length(primary_code) = 4
                           AND primary_code GLOB 'F0[0-2][0-9]')),   -- OK는 '' (R01: None→'')
  codes_json        TEXT NOT NULL DEFAULT '[]',
  block_count       INTEGER NOT NULL DEFAULT 0 CHECK (block_count >= 0),
  warn_count        INTEGER NOT NULL DEFAULT 0 CHECK (warn_count >= 0),
  info_count        INTEGER NOT NULL DEFAULT 0 CHECK (info_count >= 0),
  accepted_count    INTEGER NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
  -- 문맥(기록 시점의 기준선 상태를 박제한다)
  baseline_run_id   INTEGER REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  baseline_item_count INTEGER CHECK (baseline_item_count IS NULL OR baseline_item_count >= 0),
  count_delta_ratio REAL CHECK (count_delta_ratio IS NULL OR count_delta_ratio >= 0.0),  -- 상한 없음(R25)
  anchor_jaccard    REAL CHECK (anchor_jaccard IS NULL OR anchor_jaccard BETWEEN 0.0 AND 1.0),
  consecutive_fail  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fail >= 0),
  consecutive_suspect INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_suspect >= 0),
  consecutive_empty INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_empty >= 0),
  needs_attention   INTEGER NOT NULL DEFAULT 0 CHECK (needs_attention IN (0,1)),
  same_content      INTEGER NOT NULL DEFAULT 0 CHECK (same_content IN (0,1)),
  integrity_blocked INTEGER NOT NULL DEFAULT 0 CHECK (integrity_blocked IN (0,1)),   -- 재생은 run을 만들지 않는다(§2.1) → replayed 열 없음
  -- 메타
  tool_version      TEXT NOT NULL,
  schema_version    INTEGER NOT NULL,
  args_json         TEXT NOT NULL DEFAULT '{}',
  warnings_json     TEXT NOT NULL DEFAULT '[]',
  error_code        TEXT CHECK (error_code IS NULL OR length(error_code) <= 12),
  UNIQUE (target_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_runs_target_seq ON fetch_runs(target_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_runs_started    ON fetch_runs(started_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_verdict    ON fetch_runs(verdict, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_body       ON fetch_runs(target_id, body_sha256, contract_sha256);

-- ---------- 추출값(append-only, 본문은 저장하지 않는다: D19) ----------
CREATE TABLE IF NOT EXISTS fetch_extracts (
  run_id       INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  item_index   INTEGER NOT NULL CHECK (item_index >= 0),
  item_key     TEXT NOT NULL CHECK (length(item_key) BETWEEN 1 AND 128),
  field        TEXT NOT NULL CHECK (length(field) BETWEEN 1 AND 64),
  value        TEXT NOT NULL DEFAULT '' CHECK (length(value) <= 512),   -- 원문 표기(절단)
  value_norm   TEXT CHECK (value_norm IS NULL OR length(value_norm) <= 512),
  unit         TEXT CHECK (unit IS NULL OR length(unit) <= 40),
  method       TEXT NOT NULL CHECK (method IN ('jsonld','meta','selector','regex','none')),
  absent       INTEGER NOT NULL DEFAULT 0 CHECK (absent IN (0,1)),
  invalid      TEXT CHECK (invalid IS NULL OR length(invalid) <= 32),
  value_sha256 TEXT NOT NULL CHECK (length(value_sha256) = 64),
  PRIMARY KEY (run_id, item_index, field)
);
CREATE INDEX IF NOT EXISTS idx_extracts_field ON fetch_extracts(run_id, field);

-- ---------- 지적(append-only) ----------
CREATE TABLE IF NOT EXISTS fetch_findings (
  run_id        INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  finding_id    TEXT NOT NULL CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  code          TEXT NOT NULL CHECK (length(code) = 4 AND code GLOB 'F0[0-2][0-9]'),  -- R29
  exit_code     INTEGER NOT NULL CHECK (exit_code IN (11,12,13,14,15,16,20)),
  severity      TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
  sub_code      TEXT NOT NULL DEFAULT '' CHECK (length(sub_code) <= 32),
  field         TEXT CHECK (field IS NULL OR length(field) <= 64),
  item_index    INTEGER CHECK (item_index IS NULL OR item_index >= 0),
  detail        TEXT NOT NULL CHECK (length(detail) <= 500),
  evidence_ref  TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  policy_key    TEXT NOT NULL DEFAULT '' CHECK (length(policy_key) <= 80),
  accepted      INTEGER NOT NULL DEFAULT 0 CHECK (accepted IN (0,1)),
  accept_reason TEXT CHECK (accept_reason IS NULL OR length(accept_reason) BETWEEN 40 AND 500),
  created_at    TEXT NOT NULL
                CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  PRIMARY KEY (run_id, finding_id),
  CHECK (accepted = 0 OR accept_reason IS NOT NULL),
  CHECK (code IN ('F002','F008','F009','F010','F011','F012','F013','F014','F015','F016','F017')
         OR accepted = 0)                                     -- 수용 불가 코드(D9)
);
CREATE INDEX IF NOT EXISTS idx_findings_code ON fetch_findings(code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_findings_run  ON fetch_findings(run_id, exit_code, code);

-- ---------- 기준선(예외적으로 UPDATE 허용, DELETE 금지) ----------
CREATE TABLE IF NOT EXISTS fetch_baselines (
  target_id          INTEGER NOT NULL REFERENCES fetch_targets(target_id) ON DELETE RESTRICT,
  scope              TEXT NOT NULL CHECK (scope IN ('target','field')),
  field              TEXT NOT NULL DEFAULT '',
  set_at             TEXT NOT NULL
                     CHECK (set_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  set_by_run_id      INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  item_count         INTEGER NOT NULL CHECK (item_count >= 0),
  anchor_hash        TEXT NOT NULL CHECK (length(anchor_hash) = 64),
  structure_sha256   TEXT NOT NULL CHECK (length(structure_sha256) = 64),
  item_keys_json     TEXT NOT NULL DEFAULT '[]',
  field_presence_json TEXT NOT NULL DEFAULT '{}',
  value_stats_json   TEXT NOT NULL DEFAULT '{}',
  last_ok_at         TEXT NOT NULL
                     CHECK (last_ok_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  last_ok_run_id     INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,   -- R27: FK
  consecutive_fail   INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fail >= 0),
  consecutive_suspect INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_suspect >= 0),
  consecutive_empty  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_empty >= 0),
  total_runs         INTEGER NOT NULL DEFAULT 0 CHECK (total_runs >= 0),
  reset_at           TEXT
                     CHECK (reset_at IS NULL OR reset_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  reset_count        INTEGER NOT NULL DEFAULT 0 CHECK (reset_count >= 0),
  PRIMARY KEY (target_id, scope, field),
  CHECK ((scope = 'target' AND field = '') OR (scope = 'field' AND length(field) > 0))
);
CREATE INDEX IF NOT EXISTS idx_baselines_ok ON fetch_baselines(last_ok_at);

-- ---------- 스냅샷(원문 아티팩트 등기) ----------
CREATE TABLE IF NOT EXISTS fetch_snapshots (
  snapshot_id  INTEGER PRIMARY KEY,
  run_id       INTEGER NOT NULL REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  rel_path     TEXT NOT NULL CHECK (length(rel_path) BETWEEN 3 AND 512),   -- 스냅샷 루트 기준 posix
  body_sha256  TEXT NOT NULL CHECK (length(body_sha256) = 64),
  bytes        INTEGER NOT NULL CHECK (bytes >= 0),
  content_type TEXT CHECK (content_type IS NULL OR length(content_type) <= 200),
  saved_at     TEXT NOT NULL
               CHECK (saved_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  pruned_at    TEXT
               CHECK (pruned_at IS NULL OR pruned_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  UNIQUE (rel_path, body_sha256),
  CHECK (instr(rel_path, '\') = 0 AND instr(rel_path, '..') = 0 AND substr(rel_path, 1, 1) <> '/')
);
CREATE INDEX IF NOT EXISTS idx_snapshots_run ON fetch_snapshots(run_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_at  ON fetch_snapshots(saved_at DESC);

-- ---------- robots 캐시 ----------
CREATE TABLE IF NOT EXISTS fetch_robots (
  host         TEXT NOT NULL CHECK (length(host) BETWEEN 1 AND 255),
  ua           TEXT NOT NULL CHECK (length(ua) BETWEEN 1 AND 200),
  fetched_at   TEXT NOT NULL
               CHECK (fetched_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  http_status  INTEGER,
  body_sha256  TEXT CHECK (body_sha256 IS NULL OR length(body_sha256) = 64),
  allow_all    INTEGER NOT NULL DEFAULT 0 CHECK (allow_all IN (0,1)),
  disallow_all INTEGER NOT NULL DEFAULT 0 CHECK (disallow_all IN (0,1)),
  crawl_delay  REAL CHECK (crawl_delay IS NULL OR crawl_delay >= 0.0),
  rules_json   TEXT NOT NULL DEFAULT '[]',
  expires_at   TEXT NOT NULL
               CHECK (expires_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  last_fetch_at TEXT                       -- 대상 요청의 마지막 시각(요율 강제)
               CHECK (last_fetch_at IS NULL OR last_fetch_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  error        TEXT,
  PRIMARY KEY (host, ua)
);

-- ---------- 감사 체인(append-only) ----------
CREATE TABLE IF NOT EXISTS audit_events (
  seq           INTEGER PRIMARY KEY,          -- 1..N 연속
  event_id      TEXT NOT NULL UNIQUE,         -- sha256(seq|kind|run|subject)[:16]
  at            TEXT NOT NULL
                CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  kind          TEXT NOT NULL CHECK (kind IN (
                  'init','check','replay','baseline','accept','verify','snapshot','doctor','policy','robots')),
  run_id        INTEGER REFERENCES fetch_runs(run_id) ON DELETE RESTRICT,
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  detail_json   TEXT NOT NULL DEFAULT '{}',
  chain_version TEXT NOT NULL CHECK (chain_version = 'fs-chain/1'),
  prev_hash     TEXT NOT NULL CHECK (length(prev_hash) = 64),
  entry_hash    TEXT NOT NULL CHECK (length(entry_hash) = 64)
);
CREATE INDEX IF NOT EXISTS idx_audit_kind ON audit_events(kind, seq DESC);
CREATE INDEX IF NOT EXISTS idx_audit_run  ON audit_events(run_id);

-- ---------- append-only 집행 ----------
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_runs_no_update
BEFORE UPDATE ON fetch_runs
BEGIN SELECT RAISE(ABORT, 'fetch_runs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete
BEFORE DELETE ON fetch_runs
BEGIN SELECT RAISE(ABORT, 'fetch_runs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_extracts_no_update
BEFORE UPDATE ON fetch_extracts
BEGIN SELECT RAISE(ABORT, 'fetch_extracts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_extracts_no_delete
BEFORE DELETE ON fetch_extracts
BEGIN SELECT RAISE(ABORT, 'fetch_extracts is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_findings_no_update
BEFORE UPDATE ON fetch_findings
BEGIN SELECT RAISE(ABORT, 'fetch_findings is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_findings_no_delete
BEFORE DELETE ON fetch_findings
BEGIN SELECT RAISE(ABORT, 'fetch_findings is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_contracts_no_update
BEFORE UPDATE ON fetch_contracts
BEGIN SELECT RAISE(ABORT, 'fetch_contracts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_contracts_no_delete
BEFORE DELETE ON fetch_contracts
BEGIN SELECT RAISE(ABORT, 'fetch_contracts is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_update
BEFORE UPDATE ON fetch_snapshots
WHEN NEW.snapshot_id <> OLD.snapshot_id OR NEW.run_id <> OLD.run_id
  OR NEW.rel_path <> OLD.rel_path OR NEW.body_sha256 <> OLD.body_sha256
  OR NEW.bytes <> OLD.bytes OR NEW.saved_at <> OLD.saved_at
  OR NEW.content_type IS NOT OLD.content_type          -- R28: "pruned_at만"의 실제 집행
BEGIN SELECT RAISE(ABORT, 'fetch_snapshots is append-only except pruned_at'); END;
CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_delete
BEFORE DELETE ON fetch_snapshots
BEGIN SELECT RAISE(ABORT, 'fetch_snapshots is append-only (use pruned_at)'); END;

CREATE TRIGGER IF NOT EXISTS trg_robots_no_update
BEFORE UPDATE ON fetch_robots
WHEN NEW.host <> OLD.host OR NEW.ua <> OLD.ua OR NEW.fetched_at <> OLD.fetched_at
BEGIN SELECT RAISE(ABORT, 'fetch_robots identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_robots_no_delete
BEFORE DELETE ON fetch_robots
BEGIN SELECT RAISE(ABORT, 'fetch_robots rows are kept (update in place)'); END;

-- 대상: 계약 버전·url·enabled·retired_at·note만 바꿀 수 있다(이름·id·created_at은 불변)
CREATE TRIGGER IF NOT EXISTS trg_targets_no_delete
BEFORE DELETE ON fetch_targets
BEGIN SELECT RAISE(ABORT, 'fetch_targets is not deletable (use enabled=0)'); END;
CREATE TRIGGER IF NOT EXISTS trg_targets_update_guard
BEFORE UPDATE ON fetch_targets
WHEN NEW.target_id <> OLD.target_id OR NEW.name <> OLD.name
  OR NEW.created_at <> OLD.created_at
BEGIN SELECT RAISE(ABORT, 'only contract_id, url, enabled, retired_at, note are mutable'); END;

-- 기준선: 카운터는 줄지 않고( reset_at 예외), last_ok_at은 뒤로 가지 않는다
CREATE TRIGGER IF NOT EXISTS trg_baselines_no_delete
BEFORE DELETE ON fetch_baselines
BEGIN SELECT RAISE(ABORT, 'fetch_baselines is not deletable (use baseline reset)'); END;
CREATE TRIGGER IF NOT EXISTS trg_baselines_monotonic
BEFORE UPDATE ON fetch_baselines
WHEN NEW.reset_count < OLD.reset_count
  OR NEW.total_runs < OLD.total_runs                                  -- R27
  OR (NEW.reset_at IS NOT OLD.reset_at AND NEW.reset_count = OLD.reset_count)   -- 리셋은 카운터를 올린다
  OR (NEW.last_ok_at < OLD.last_ok_at AND NEW.reset_at IS OLD.reset_at)
BEGIN SELECT RAISE(ABORT, 'baseline counters are monotonic'); END;

-- meta: DELETE 금지, UPDATE는 화이트리스트만
CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
BEFORE UPDATE ON meta
WHEN NEW.key NOT IN ('chain_len','tool_version','updated_at','policy_default_sha')   -- R30: 정책 해시 갱신 경로
BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
BEFORE INSERT ON meta
WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len','db_identity','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END;

-- ---------- 읽기용 뷰 ----------
CREATE VIEW IF NOT EXISTS v_latest_runs AS
SELECT r.* FROM fetch_runs r
WHERE r.seq = (SELECT MAX(seq) FROM fetch_runs x WHERE x.target_id = r.target_id);

CREATE VIEW IF NOT EXISTS v_failing_targets AS
SELECT t.name, r.seq AS last_seq, r.exit_code, r.verdict, r.primary_code, r.started_at,
       r.integrity_blocked
FROM fetch_targets t
JOIN fetch_runs r ON r.target_id = t.target_id
WHERE r.seq = (SELECT MAX(seq) FROM fetch_runs x WHERE x.target_id = t.target_id)
  AND r.exit_code <> 0;          -- integrity_blocked도 **보인다**(R31: 예전엔 숨겼다)

-- 임계를 뷰에 박지 않는다(G14). 정책의 fail_streak/suspect_streak는 CLI가 적용한다.
CREATE VIEW IF NOT EXISTS v_attention AS
SELECT b.target_id, t.name, b.consecutive_fail, b.consecutive_suspect, b.consecutive_empty,
       b.last_ok_at, b.item_count
FROM fetch_baselines b
JOIN fetch_targets t USING (target_id)
WHERE b.scope = 'target';
```

**DDL 설계 노트(구현자가 "왜"를 알아야 하는 것)**

1. **`fetch_runs`에 UNIQUE를 걸지 않았다**(A03). 같은 페이지를 매시간 긁는 대상은 **바이트가 같아도 새 run**이어야 한다. 같다는 사실은 `same_content=1`로 기록되고, 그것이 **값 동결(F014)** 의 증거다. 멱등이 필요한 CI는 `--record-once`가 `idx_runs_body`로 찾아 **기록을 생략**한다(G16).
2. **`seq`는 대상 안에서 1부터** 증가한다. `MAX(seq)+1`로 배정하고 `UNIQUE(target_id, seq)`가 마지막 방어다. 구멍 난 seq는 `doctor` D06이 WARN으로 잡는다(append-only라 정상적으로는 생기지 않는다).
3. **`fetch_runs`에 `snapshot_id`가 없다.** 스냅샷 등기는 ⑫(기록 뒤)이므로 run INSERT 시점에는 id가 없다. `fetch_snapshots.run_id` 방향 FK만 두고, 리포트의 `snapshot_path`는 등기 결과에서 채운다. 이렇게 하면 append-only 트리거와 충돌하지 않는다.
4. **`fetch_baselines`만 UPDATE가 열려 있다.** 기준선은 본질적으로 **덮어쓰는 상태**다. 대신 `DELETE`를 막고 `reset_at`·`reset_count`로 리셋 이력을 남긴다. `scope='field'` 행은 동결·점프 판정의 필드별 통계를 담는다.
5. **`fetch_findings.accepted`에 CHECK를 걸었다.** 수용 불가 코드(F001·F003~F007·F018~F021)는 `accepted=1`이 될 수 없다(D9). 이 CHECK가 CLI 버그의 마지막 방어다.
6. **`fetch_extracts`에 `value_norm`과 `value`를 둘 다 둔다.** `value_norm`은 비교용(`KRW:189000`), `value`는 사람이 보는 원문(`₩189,000`). 둘 다 512자 상한(긴 상품명·광고 문구 방어).
7. **`fetch_snapshots.rel_path`는 스냅샷 루트 기준 posix 상대경로**다. 절대경로는 사용자 이름을 남긴다. `pruned_at`은 UPDATE가 허용되는 유일한 열이다(파일을 지우는 대신 표시).
8. **`fetch_robots`는 호스트·UA 단위로 한 행**이고 `last_fetch_at`이 **요율 강제**의 근거다(A17). 이 UPDATE는 `BEGIN IMMEDIATE` 트랜잭션 안에서 읽고 쓰므로 두 프로세스가 동시에 통과하지 못한다.
9. **`audit_events.event_id`는 `UNIQUE`**다. 같은 `(seq, kind, run, subject)`가 두 번 들어가면 체인이 갈라진 것이므로 삽입이 거부된다(내부 버그를 조용히 넘기지 않는다).
10. **`codes_json`은 정렬·중복제거된 코드 배열**이며 canonical JSON으로 쓴다. `verdict`·`exit_code`는 파생값이지만 조회 성능을 위해 저장하고, 불일치는 `doctor` D09가 잡는다(`verdict <> EXIT_TO_VERDICT[exit_code]`).
11. **`args_json`은 비밀을 담지 않는다**: URL은 redact, 파일은 root 기준 상대경로, `--set` 값은 **키만** 남긴다(값이 UA 안의 연락처일 수 있다).
12. **모든 시각 열에 UTC GLOB CHECK를 걸었다**(R24). `length BETWEEN 20 AND 30`만으로는 `+09:00`(25자)이 통과해 `finished_at >= started_at`·`MAX(seq)` 정렬이 깨진다. `T-LED-26`이 `+09:00` 삽입을 거부로 단언한다.
13. **`primary_code`는 OK에서 `''`**다(R01). `None`을 그대로 넣으면 `NOT NULL`로 **성공 실행이 기록되지 않는다**. `RunRecord`→SQL 변환 규칙은 §4.4 5단계에 있다.
14. **`count_delta_ratio`에 상한을 두지 않았다**(R25). base=1·now=1001이면 1000.0이 되어 `BETWEEN 0 AND 1000`이 **정당한 판정을 거부**했다. `fetch_runs.item_count`는 `max_items`로 유한하므로 상한은 필요 없다.

### 4.2 식별·버전·초기화

```python
@dataclass(frozen=True, slots=True)
class DbIdentity:
    kind: Literal["ours","empty","missing","not_ours","future","corrupt"]
    path: Path
    application_id: int | None
    user_version: int | None
    schema_version: int | None
    chain_len: int | None
    journal_mode: str | None
    detail: str = ""


def resolve_db_path(db: Path | None, root: Path) -> Path:
    """`--db`/`FS_DB`/기본값을 **절대경로**로 만든다. **root 봉인의 대상이 아니다**(§12.3 — 사용자가 명시한 경로는 의도다).

    - `~` 확장, 상대경로는 CWD 기준, `resolve(strict=False)`.
    - `:memory:`·`file:`로 시작하는 문자열·NUL/제어문자 → FS-S002(URI·특수 파일 주입).
    - `?`·`#`·`%`는 **허용**한다: 쓰기는 순수 경로로 열고, 읽기 전용만 `as_uri()`로 인코딩한다(D26).
    - 존재하는 파일이 디렉터리면 FS-S001. 부모가 없으면 **만든다**(`parents=True`) — 부모의 심볼릭 링크는 허용(macOS `/tmp`).
    """


def initialize(db: Path, *, root: Path, policy_default_sha: str) -> InitResult:
    """디렉터리 생성 → WAL → `CORE_STATEMENTS` 실행 → meta 7키 삽입 → init 감사 이벤트.

    멱등: 이미 ours면 스키마 확인만 하고 `created=False`.
    user_version > SCHEMA_VERSION → FS-L003. `SCHEMA_VERSION=1`이 유일한 버전이므로 **마이그레이션은 이 버전에 없다**(`user_version < 1`은 0바이트 파일에서만 나오고 `empty`로 처리된다).
    """


def identify(db: Path) -> DbIdentity:
    """파일 존재 → 응용ID → user_version → meta.schema_version → journal_mode 순으로 판정.
    응용ID가 0이고 테이블도 없으면 'empty'(우리가 만들 수 있다). 다른 응용ID면 'not_ours'.
    """
```

- `db_identity` meta 값은 `"fsnt:" + sha256(절대경로의 posix 표기)[:16]` 이다. 경로가 바뀌어도 **같은 DB를 복사한 것**은 알아볼 수 없지만, 다른 도구의 DB를 열었을 때는 `application_id`로 먼저 걸러진다.
- `init`은 **계약 등록을 겸할 수 있다**: `init --register NAME --contract F`. 대상이 이미 있으면 `FS-T003`(이미 있음) 후 `--force-register`를 요구한다(대상의 계약 교체는 운영 결정이다).

### 4.3 연결·트랜잭션 규약 (Windows 잠금 회피 포함)

```python
def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """**쓰기**: `sqlite3.connect(str(abs_path), uri=False)` — 순수 경로만 넘긴다.
    **읽기**: `sqlite3.connect(abs_path.as_uri() + "?mode=ro", uri=True)` — as_uri가 `?`·`#`·`%`를
    퍼센트 인코딩하므로 파라미터 주입이 불가능하다(R12, 실증: `file:///tmp/a%3Fb.db`).

    공통:
    - `abs_path`는 `resolve(strict=False)`된 절대경로여야 한다(`as_uri()`는 상대경로에서 ValueError).
    - 거부(FS-S002): `:memory:`, `file:` 접두 문자열, NUL·제어문자. `?`·`#`·`%`는 **허용**.
    - isolation_level=None (autocommit) + 명시 `BEGIN IMMEDIATE`.
    - 매 연결: `PRAGMA foreign_keys=ON`, `busy_timeout=5000`, **`synchronous=FULL`**(D26).
    - `check_same_thread`를 끄지 않는다(스레드 공유 없음).
    - 호출자는 반드시 `with closing(conn):` 또는 try/finally로 닫는다(Windows 파일 잠금).
    """
```

| 규칙 | 이유 |
|---|---|
| 쓰기는 `BEGIN IMMEDIATE` | 읽기→쓰기 경쟁을 **시작 시점에** 직렬화한다(기준선·체인 카운터) |
| `PRAGMA synchronous=FULL`을 **매 연결**에서 | `synchronous`는 연결 단위다. init에서만 걸면 이후 쓰기는 NORMAL이다(R11) |
| 읽기 전용은 `as_uri()+"?mode=ro"` | `?`·`#`가 든 경로도 인코딩되어 안전하다. `immutable=1`은 쓰지 않는다(다른 프로세스의 WAL을 무시한다) |
| 모든 연결은 `contextlib.closing` | Windows에서 열린 핸들이 `.db-wal` 삭제를 막는다 |
| `conn.row_factory = sqlite3.Row` | 이름 기반 접근(열 순서 변경에 견딤) |
| 예외 시 `ROLLBACK` 후 재던짐 | 부분 기록 금지 |
| `sqlite3.IntegrityError` → `LedgerError`/`FS-L012` | 내부 예외를 CLI 계약으로 변환 |

### 4.4 함수 시그니처와 입출력 명세

```python
# ---------- 기록 ----------
@dataclass(frozen=True, slots=True)
class RunRecord:
    """verifier(detector) 결과를 평평하게 만든 것 — ledger가 detector를 import하지 않기 위함."""
    target: str
    contract_sha256: str
    policy_sha256: str
    started_at: str
    finished_at: str
    elapsed_ms: int
    mode: str
    source: str
    final_url: str | None
    http_status: int | None
    redirect_count: int
    content_type: str | None
    encoding: str | None
    bytes_raw: int
    bytes_body: int
    body_sha256: str | None
    truncated: bool
    item_count: int
    anchor_count: int
    anchor_hash: str | None
    structure_sha256: str | None
    item_keys: tuple[str, ...]
    methods: Mapping[str, int]
    fields_missing: int
    verdict: str
    exit_code: int
    primary_code: str | None
    codes: tuple[str, ...]
    block_count: int
    warn_count: int
    info_count: int
    accepted_count: int
    baseline_run_id: int | None
    baseline_item_count: int | None
    count_delta_ratio: float | None
    anchor_jaccard: float | None
    consecutive_fail: int
    consecutive_suspect: int
    consecutive_empty: int
    needs_attention: bool
    same_content: bool
    integrity_blocked: bool
    args: Mapping[str, Any]
    warnings: tuple[str, ...]
    error_code: str | None
    extracts: tuple[ExtractRow, ...]
    findings: tuple[FindingRow, ...]
    update_baseline: BaselineUpdate | None


@dataclass(frozen=True, slots=True)
class RecordResult:
    run_id: int
    seq: int
    recorded: bool
    chain_head: str
    same_content: bool


@dataclass(frozen=True, slots=True)
class BaselineUpdate:
    set_at: str
    set_by_run_id: int
    item_count: int
    anchor_hash: str
    structure_sha256: str
    item_keys: tuple[str, ...]
    field_presence: Mapping[str, float]
    value_stats: Mapping[str, Mapping[str, Any]]
    reset: bool = False


def record_run(db: Path, record: RunRecord, *, expect_head: str | None = None) -> RecordResult:
    """한 트랜잭션으로: seq 배정 → run INSERT → extracts → findings → 감사 체인
    → (있으면) 기준선 UPSERT → meta.chain_len 갱신 → COMMIT.

    순서 규칙: **감사 이벤트를 run보다 먼저 넣지 않는다**(run_id FK). 체인 append는 마지막이다.
    실패 시 전부 롤백하고 LedgerError.
    """


# ---------- 조회 ----------
def load_baseline(db: Path, target: str) -> BaselineState: ...
def load_field_baselines(db: Path, target: str) -> Mapping[str, Mapping[str, Any]]: ...
def recent_runs(db: Path, target: str, n: int) -> tuple[SummaryRun, ...]:
    """최신 순 n개. extracts를 field→item_key→value_norm으로 접어 넣는다."""
def find_run_by_input(db: Path, target: str, body_sha256: str,
                      contract_sha256: str) -> int | None: ...
def load_report(db: Path, run_id: int) -> Report:
    """`--record-once` 재생용: run + findings + extracts → Report로 복원."""
def next_seq(db: Path, target_id: int) -> int: ...
def history(db: Path, *, target: str | None, last: int, drift: bool) -> HistoryTable: ...
def accepted_stats(db: Path, last: int) -> tuple[int, int]: ...


# ---------- 스냅샷 ----------
@dataclass(frozen=True, slots=True)
class SnapshotResult:
    snapshot_id: int
    path: Path            # 절대경로(사람이 열기 위함)
    rel_path: str
    reused: bool
    pruned: tuple[str, ...]


def register_snapshot(db: Path, *, run_id: int, snapshot_root: Path, root: Path,
                      body: bytes, sha256: str, content_type: str | None,
                      policy: Mapping[str, Any], now: str,
                      dry_run: bool = False) -> SnapshotResult:
    """content-addressed 파일 쓰기 + 등기 + 보존 정리(keep_last/max_total_mb).

    - 파일명 `<sha256[:16]>.<ext>`(content_type에서 ext 추정, 모르면 .bin).
    - 같은 (rel_path, sha256)이 이미 있으면 **다시 쓰지 않고** 기존 행을 재사용(reused=True).
    - 일부만 남아 있는 중간 파일은 쓰지 않는다: tmp에 쓰고 `os.replace`(§12.9).
    - 보존 정리: 오래된 행에 `pruned_at`을 찍고 **파일을 지운다**(표는 남긴다).
    """


# ---------- robots ----------
@dataclass(frozen=True, slots=True)
class RobotsRow:
    host: str
    ua: str
    fetched_at: str
    http_status: int | None
    body_sha256: str | None
    allow_all: bool
    disallow_all: bool
    crawl_delay: float | None
    rules: tuple[tuple[bool, str], ...]      # (allow, path_prefix) — 우리 파서 결과
    expires_at: str
    last_fetch_at: str | None
    error: str | None


def get_robots(db: Path, host: str, ua: str) -> RobotsRow | None: ...
def put_robots(db: Path, row: RobotsRow) -> None: ...
def touch_host(db: Path, host: str, ua: str, at: str) -> None:
    """`last_fetch_at` UPDATE. BEGIN IMMEDIATE 안에서 `now - last_fetch_at >= min_interval_s`를
    재확인하고, 아니면 `RateLimited(wait_s)` 예외(→ F020). 두 프로세스가 동시에 통과하지 못한다."""


# ---------- 체인 ----------
def append_audit(conn: sqlite3.Connection, *, at: str, kind: str, run_id: int | None,
                 subject: str, detail: Mapping[str, Any], now_id: str) -> tuple[int, str]:
    """seq·prev_hash·entry_hash를 계산해 INSERT하고 meta.chain_len을 같은 tx에서 갱신."""
def verify_chain(db: Path, *, expect_head: str | None, tail: int | None = None) -> ChainResult: ...
def verify_tail(conn: sqlite3.Connection, tail: int) -> tuple[bool, str, str]: ...
```

**`record_run`의 정확한 단계**(순서를 바꾸면 테스트 `T-LED-09`가 잡는다)

1. `BEGIN IMMEDIATE`.
2. `target_id = SELECT target_id FROM fetch_targets WHERE name=?` → 없으면 `TargetError`.
3. `seq = COALESCE(MAX(seq),0)+1`.
4. `verify_tail(conn, limits.chain_verify_tail)` → 실패면 **ROLLBACK + IntegrityError_(FS-L011)**. 기록하지 않는다(D20). `expect_head`가 주어졌으면 `verify_tail` 대신 **전체 재계산 + 머리 대조**.
5. `INSERT INTO fetch_runs (...)`. **값 변환 규칙**(R01):

   | RunRecord | SQL |
   |---|---|
   | `primary_code=None` | `''` |
   | `codes=()` | `'[]'` |
   | `item_keys=()`·`methods={}`·`args={}`·`warnings=()` | `'[]'`/`'{}'` (canonical JSON) |
   | `body_sha256=None`(획득 실패) | `NULL` |
   | `error_code=None` | `NULL` |

   `contract_id`는 `fetch_contracts.sha256=record.contract_sha256`으로 찾는다(없으면 그 자리에서 계약 행을 먼저 INSERT — 계약은 실행 전에 등록되지만 경쟁을 대비한다).
6. `INSERT INTO fetch_extracts` — `executemany`, 0행이면 생략. `value`가 `None`이면 `''`, `value_norm`은 `NULL` 허용, `value_sha256`은 **항상** `sha256(value or "")`.
7. `INSERT INTO fetch_findings` — `finding_id` 중복은 `InternalError`(결정적 id가 충돌 = 버그). `accepted=1`이면 `accept_reason`이 40자 이상이어야 한다(DB CHECK가 마지막 방어).
8. `same_content = (이전 seq 행의 body_sha256 == record.body_sha256)` — **`seq-1`과 비교**한다(R33: 자기 행과 비교하면 항상 1). 이전 행이 없거나 어느 `body_sha256`이 `NULL`이면 0.
9. `update_baseline`이 있으면 `INSERT ... ON CONFLICT(target_id,scope,field) DO UPDATE SET ...`(값을 **덮어쓴다**). `reset=True`면 카운터 0 + `reset_at`/`reset_count+1`. `total_runs`는 항상 `+1`.
10. `append_audit(kind='check', run_id, subject=verdict)`.
11. `UPDATE meta SET value=CAST(? AS TEXT), updated_at=? WHERE key='chain_len'`.
12. `COMMIT` → `RecordResult`.

- **재생(`--record-once`)은 `record_run`을 부르지 않는다.** 대신 `append_audit(kind='replay', run_id=기존, subject=verdict)`만 하고 `chain_len`을 올린다(재생도 감사 대상이다) — 새 run·extract·finding·기준선 변경은 **없다**.

### 4.5 해시 체인 `fs-chain/1` (정확한 식)

```python
def _len_prefixed(value: bytes) -> bytes:
    return str(len(value)).encode("ascii") + b":" + value

def chain_preimage(*, seq: int, at: str, kind: str, run_id: int | None,
                   subject: str, detail_sha256: str, prev_hash: str) -> bytes:
    """길이 접두 + 필드명 + chain_version. 순서 고정."""
    fields = [
        ("v", CHAIN_VERSION.encode("ascii")),      # b'fs-chain/1'
        ("seq", str(seq).encode("ascii")),
        ("at", at.encode("utf-8")),
        ("kind", kind.encode("utf-8")),
        ("run", b"" if run_id is None else str(run_id).encode("ascii")),
        ("subject", subject.encode("utf-8")),
        ("detail", detail_sha256.encode("ascii")),
        ("prev", prev_hash.encode("ascii")),
    ]
    return b"".join(_len_prefixed(name.encode("ascii")) + _len_prefixed(value)
                    for name, value in fields)

def entry_hash(**kw) -> str:
    return hashlib.sha256(chain_preimage(**kw)).hexdigest()
```

- `event_id = hashlib.sha256(f"{seq}|{kind}|{run_id or 0}|{subject}".encode()).hexdigest()[:16]` — `seq`는 UNIQUE라 사실상 seq로 결정된다.
- `prev_hash`의 첫 행은 `"0" * 64`(제네시스).
- `detail_sha256 = sha256(canonical_json(detail))`.
- **검증**: `verify_chain`이 1행부터 재계산해 `entry_hash`·`prev_hash`·`seq` 연속성을 확인한다. 어긋나면 `ChainResult(ok=False, broken_at=seq, reason=...)` → CLI `FS-L010` exit 20.
- **테일 검증**: `verify_tail(tail)`은 마지막 `tail`행만 재계산한다(비용 상한). `meta.chain_len`이 `MAX(seq)`와 다르면 **꼬리 삭제**로 본다.
- **`--expect-head`**: 호출자가 원장 밖에 고정한 머리 해시. 불일치면 `broken_at=None, reason='head_mismatch'` → exit 20. `check`·`verify-chain` 둘 다 받는다(R09).
- **테일 검증의 한계(정직하게)**: 마지막 50행만 재계산하는 `check`는 **과거 행을 다시 쓰고 그 위에 체인을 재계산한 공격**을 잡지 못한다(테일은 자기 일관적이다). 잡는 것은 ① `meta.chain_len` 불일치 ② append-only 트리거 ③ **`--expect-head`**. CI는 `verify-chain --json`의 `head`를 저장소 밖(워크플로 변수·커밋 메시지)에 남기고 다음 실행에 `--expect-head`로 넣는다(§0.9.4-8).
- `event_id`는 `subject`를 200자로 자른 **뒤**의 값으로 계산한다(긴 subject가 id와 저장 값을 다르게 만들지 않게).

### 4.6 `history` 질의 (SQL 전문)

```sql
-- 1) 대상별 최근 N회(기본 20)
SELECT r.seq, r.started_at, r.mode, r.http_status, r.item_count, r.anchor_count,
       r.exit_code, r.verdict, r.primary_code, r.codes_json, r.elapsed_ms,
       r.consecutive_fail, r.needs_attention, r.same_content
FROM fetch_runs r
JOIN fetch_targets t ON t.target_id = r.target_id
WHERE t.name = :target
ORDER BY r.seq DESC
LIMIT :n;

-- 2) 기준선 대비 현재(history --drift)
SELECT b.item_count AS base_items, b.anchor_hash, b.structure_sha256, b.last_ok_at,
       (SELECT item_count FROM fetch_runs x
         WHERE x.target_id = b.target_id ORDER BY x.seq DESC LIMIT 1) AS last_items,
       (SELECT exit_code FROM fetch_runs x
         WHERE x.target_id = b.target_id ORDER BY x.seq DESC LIMIT 1) AS last_exit
FROM fetch_baselines b
JOIN fetch_targets t ON t.target_id = b.target_id
WHERE t.name = :target AND b.scope = 'target';

-- 3) 필드별 결측 추이(최근 N회)
SELECT r.seq, f.field, COUNT(*) AS missing
FROM fetch_findings f JOIN fetch_runs r USING (run_id)
JOIN fetch_targets t ON t.target_id = r.target_id
WHERE t.name = :target AND f.code = 'F002' AND f.field IS NOT NULL
  AND r.seq > (SELECT MAX(seq) FROM fetch_runs y
                WHERE y.target_id = r.target_id) - :n
GROUP BY r.seq, f.field ORDER BY r.seq DESC, missing DESC;

-- 4) 마지막 스냅샷 아티팩트(history --last-artifact)
SELECT s.snapshot_id, s.rel_path, s.bytes, s.saved_at, r.seq, r.exit_code
FROM fetch_snapshots s JOIN fetch_runs r USING (run_id)
JOIN fetch_targets t ON t.target_id = r.target_id
WHERE t.name = :target AND s.pruned_at IS NULL
ORDER BY s.snapshot_id DESC LIMIT 1;

-- 5) 수용 통계(doctor D12)
SELECT SUM(f.accepted), COUNT(*) FROM fetch_findings f
WHERE f.created_at >= (SELECT MIN(created_at) FROM
  (SELECT created_at FROM fetch_findings ORDER BY created_at DESC LIMIT 200));
```

- 모든 조회는 `readonly` 연결로 연다.
- `history`는 **원장을 쓰지 않는다**(감사 이벤트도 남기지 않는다). 읽기 전용 매체에서도 동작해야 한다.
- **`--last-artifact`가 0건**이면(스냅샷을 한 번도 안 썼다) exit **0**에 텍스트는 `(none)`, JSON은 `data.artifact=null` + 경고 `no_artifact`다(R37). 행은 있는데 파일이 없을 때만 `FS-L022` exit 1이다.

### 4.7 `--save-snapshot`의 파일 규칙 (정확한 것)

```
<snapshot_root>/
  a91c3f0d8b7e4122.html     # sha256[:16] + ext
  a91c3f0d8b7e4122.json     # 부가 메타(sidecar)
```

`a91c3f0d8b7e4122.json`:

```json
{"schema":"fs-snapshot/1","sha256":"a91c3f0d…64","bytes":184223,"content_type":"text/html; charset=utf-8",
 "target":"price-watch","run_id":41,"seq":12,"url":"https://shop.example.com/list","http_status":200,
 "saved_at":"2026-12-11T05:12:00Z","contract":"price@b71c2e0a"}
```

| 규칙 | 값 |
|---|---|
| 파일명 | `<sha256[:16]>.<ext>` — ext는 `content_type`으로 추정(`html`·`json`·`csv`·`xml`·`bin`) |
| 루트 봉인 | `snapshot_root`는 `--root` 안이거나 **절대경로로 명시된 경우만** 허용. `..`·심볼릭 링크·정션 거부(FS-S009). `--save-snapshot`이 없고 계약 `snapshot`이 `on-fail`·`always`면 정책 `snapshot.dir`(기본 `./.fetch-sentry/snapshots`)를 같은 봉인으로 쓴다 |
| 중복 | 같은 `(rel_path, sha256)`이 있으면 **쓰지 않고** 기존 행 재사용(`reused=true`) |
| 원자성 | `.<name>.tmp.<pid>.<rand>`에 쓰고 `os.replace`(§12.9) |
| 보존 | `snapshot.keep_last`(20) 초과분·`max_total_mb`(200) 초과분을 오래된 순으로 `pruned_at` + 파일 삭제. **같은 `rel_path`를 참조하는 `pruned_at IS NULL` 행이 남아 있으면 파일을 지우지 않는다** |
| 권한 | POSIX `0o600`(원문은 민감할 수 있다) |
| 기본 | `snapshot=never`면 `--save-snapshot` 없이 저장하지 않는다. `on-fail`이면 exit≠0일 때, `always`면 항상 |
| 등기 | `fetch_snapshots` INSERT는 ⑫에서 **run 기록 뒤**에 한다 |

- **디스크 상한 계산**: 등기 전에 현재 총 바이트(`SUM(bytes) WHERE pruned_at IS NULL`)를 읽고, `+len(body)`가 `max_total_mb`를 넘으면 **먼저** 오래된 것을 정리한 뒤 쓴다(공간 부족으로 판정이 실패하지 않게).

### 4.8 손상·동시성·복구

| 상황 | 동작 |
|---|---|
| `.db`가 0바이트 | `empty` → `init`으로 만든다(데이터 손실 없음) |
| `application_id`가 0인데 테이블이 있음 | `not_ours` → `FS-L002`(덮어쓰지 않는다) |
| `user_version > SCHEMA_VERSION` | `future` → `FS-L003` |
| `PRAGMA integrity_check` 실패 | `corrupt` → `FS-L001`, `doctor` D01이 FAIL |
| 두 프로세스가 동시에 `check` | `BEGIN IMMEDIATE` + `busy_timeout=5000`. 5초 초과 → `FS-L012`(재실행 안내) |
| `record_run` 도중 크래시 | 트랜잭션 롤백. WAL에 미완료 프레임만 남고 `doctor` D03이 `-wal` 크기로 경고 |
| `meta.chain_len` ≠ `MAX(seq)` | 꼬리 삭제/원장 교체로 보고 `F021`·기록 거부 |
| `fetch_baselines`가 가리키는 run이 없음 | FK(RESTRICT)로 삽입 불가 → `doctor` D07이 고아 기준선 탐지 |
| 스냅샷 파일은 있는데 행이 없음 | `doctor` D10이 WARN(수동 복사 흔적), 판정에는 영향 없음 |

---

## 5. 판정 계약 — 종료 코드와 순서

### 5.1 종료 코드 정본

| exit | verdict | 뜻 | JSON `data.verdict` | cron-guard가 볼 것 | 호출자가 할 일 |
|---|---|---|---|---|---|
| `0` | `OK` | 계약을 지켰다 | `"OK"` | 성공 | 없음(기준선 갱신됨) |
| `11` | `EMPTY` | `item_count < min_items` | `"EMPTY"` | **실패** | 셀렉터·계약·차단 여부 확인. `--save-snapshot`으로 본문 열기 |
| `12` | `PARTIAL` | 필수 필드가 일부/전부 빔 | `"PARTIAL"` | 실패 | `findings[].field`·`item_index` 확인. 필드 경로 수정 |
| `13` | `BLOCKED_PAGE` | 도달 실패(HTTP·로그인·캡차·봇) | `"BLOCKED_PAGE"` | 실패 | **재시도 금지**. 사람이 본문 확인. 세션 필요하면 `--html` 경로로 |
| `14` | `DRIFT` | 기준선 대비 건수·앵커·구조 변동 | `"DRIFT"` | 실패 | `history --drift`. 의도된 개편이면 `baseline set`, 아니면 셀렉터 수정 |
| `15` | `SUSPECT` | 값 이상(0원·통화·범위·동결·중복·자리표시, 그리고 **다른 finding이 있을 때만** 노후) | `"SUSPECT"` | **비정상 종료** | 정당하면 `--accept`(사유 40자). 기본은 리포트만 |
| `16` | `POLICY` | robots·호스트·요율로 **요청하지 않음** | `"POLICY"` | 실패 | **고치지 말고 대상에서 제외**하거나 사람이 허가 |
| `20` | `INTEGRITY` | 입력·원장 무결성 | `"INTEGRITY"` | 실패 | `verify-chain`, `--expect-head`, `--expect-sha256` 확인 |
| `2` | — | 인자·계약·설정 오류 | — | 실패 | 설정 수정(같은 인자로 재시도 무의미) |
| `1` | — | 환경·내부 오류 | — | 실패 | `--verbose` 로그 |
| `130` | — | SIGINT | — | 중단 | |

> **11~16은 "돌았지만 내용이 틀렸다"**, **20은 "판정의 전제가 깨졌다"**, **2·1은 "판정 자체를 못 했다"** 이다. 세 층을 섞으면 호출자가 "다시 긁을 일"과 "사람이 볼 일"을 구분하지 못한다.

### 5.2 `check`의 고정 판정 순서 (구현자가 바꾸면 안 된다)

```
judge(extract, raw, contract, ctx, signals, policy, accept, strict_values) -> Report

 0. INTEGRITY        raw.body_sha256 != --expect-sha256          → F021 (20)
                     contract.sha256 != 등록된 계약 sha           → F021 (20)
                     ctx.chain_ok == False                       → F021 (20)
                     --expect-head 불일치                         → F021 (20)
── 여기부터 **강신호**(전송·경로·스크립트 근거). extract==None이면 이 단계들만으로 Report를 만든다.
 1. STATUS           status not in contract.allowed_status,
                     status in challenge_statuses              → F003 (13)
                     (body 없음·timeout·dns·refused → F003 sub unreachable)
                     (truncated 본문 → F003 sub unreachable, signal=body_truncated)
 2. LOGIN_PATH       final_url 경로 **세그먼트**가 login 토큰이고 요청 URL과 다름
                                                              → F005 (13: login_redirect/login_path/login_meta)
 3. CHALLENGE        cf/akamai/js-challenge **스크립트·마커**(본문 문구 아님) → F007 (13)
 4. CONTRACT_MARKER  계약 blocked_markers(사용자 정의)가 텍스트 노드에 있음 → F004 (13)
     ── 1~4 중 하나라도 나면 extract를 **만들지 않고**(§2.1 ⑤) 5~9를 건너뛴다(가짜 0원을 만들지 않는다).
── extract가 있으면 이어서:
 5. WEAK_SIGNAL      내장 차단 문구·비밀번호 입력·캡차 위젯·"Access Denied"는
                     **item_count < min_items일 때만** 13 (그 외에는 WARN `content_signal`)   ← D24
 6. EMPTY            item_count < min_items                    → F001 (11)
                     (allow_empty이고 streak 한도 안이면 OK, 넘으면 F001 sub empty_streak, 11)
 7. PARTIAL          필수 필드 결측 비율 > allow_missing_ratio    → F002 (12)
 8. DRIFT            기준선 있음 + item_count >= min_items      → F008/F009/F010 (14)
                     (6이 발동했으면 8을 돌리지 않는다 — 결과를 중복 보고하지 않는다)
 9. SUSPECT          영·통화·범위·동결·중복·자리표시·노후      → F011~F016 (15)
10. STALE            F017은 **다른 finding이 있을 때만** 붙인다(D23)
11. ACCEPT           --accept 적용(12·14·15만)               → accepted=1
12. EXIT             EXIT_PRIORITY로 대표 exit                   → choose_exit
```

- **순서가 곧 의미다.** `BLOCKED`에서 F001을 내면 "0건"이 두 번 보고되고(차단 + 빈 목록), 대응도 두 갈래로 갈라진다. 그래서 **차단이면 내용 규칙을 끈다**.
- **강/약을 나누는 이유(D24)**: "로그인이 필요합니다"라는 **문장**은 블로그 글에도 있다. 강신호는 "이 응답은 콘텐츠가 아니다"를 전송·경로·챌린지 스크립트로 말하는 것이고, 약신호는 "콘텐츠가 **없는데** 로그인·캡차의 흔적이 있다"일 때만 의미가 있다. 그래서 약신호는 추출 뒤에 평가한다.
- **INTEGRITY는 예외**다. 0번이 나면 1~9를 모두 돌리되 리포트에 `integrity_blocked=true`를 세우고 exit은 20이다(다른 finding은 증거로 남긴다).
- `judge_signatures`는 `dom`·`raw`·`contract`만 받는 **분리 함수**다(테스트·selftest가 추출 없이 돌릴 수 있다). `judge_weak`는 `item_count`·`min_items`를 더 받는다(§7.23).

### 5.3 finding 심각도(정본)

| 코드 | exit | severity | sub_code |
|---|---|---|---|
| F001 | 11 | BLOCK | `zero`, `below_min`, `empty_streak`, `soft_404` |
| F002 | 12 | BLOCK | `some_items`, `all_items`, `field_streak`, `presence_drop` |
| F003 | 13 | BLOCK | `http_401`, `http_403`, `http_404`, `http_429`, `http_451`, `http_5xx`, `http_unexpected`, `unreachable`, `tls`, `encoding` |
| F004 | 13 | BLOCK | `marker`(어느 마커인지 `detail`) |
| F005 | 13 | BLOCK | `password_input`, `login_path`, `login_meta`, `login_redirect` |
| F006 | 13 | BLOCK | `captcha_text`, `captcha_script`, `captcha_widget` |
| F007 | 13 | BLOCK | `cf_challenge`, `js_challenge`, `akamai`, `access_denied` |
| F008 | 14 | WARN | `count`(±30%) |
| F009 | 14 | WARN | `anchor`(Jaccard < 0.70) |
| F010 | 14 | WARN | `structure`, `too_many`, `too_many_anchors` |
| F011 | 15 | WARN | `zero`, `negative`, `sentinel` |
| F012 | 15 | WARN | `mismatch`, `missing`, `unknown` |
| F013 | 15 | WARN | `below_min`, `above_max`, `jump` |
| F014 | 15 | WARN | `frozen` |
| F015 | 15 | WARN | `duplicate_key`, `identical_items` |
| F016 | 15 | WARN | `placeholder` |
| F017 | 15 | **INFO** | `stale`(기준선 노후 — 정보에 가깝다) |
| F018 | 16 | BLOCK | `disallow` |
| F019 | 16 | BLOCK | `ssrf`, `host_not_allowed` |
| F020 | 16 | BLOCK | `min_interval`, `crawl_delay` |
| F021 | 20 | BLOCK | `body_sha`, `contract_sha`, `chain_broken`, `head_mismatch` |

- `severity`는 **리포트 정렬·표시에만** 쓰고 exit에는 영향이 없다(exit은 코드에 고정).
- `INFO`도 exit 계산에 포함된다(INFO라도 exit 15). "정보라서 exit 0"이 되면 노후 기준선을 놓친다.
- **차단으로 승격되지 않은 약신호는 finding이 아니라 `warnings`에 남는다**(`signal_seen:login_widget` 등). finding으로 만들면 `exit`이 고정돼 있어 선택할 수 없기 때문이다(exit 계산은 `Finding.exit`만 본다).

### 5.4 `item_count`의 정확한 정의 (D4·D28)

```
filled(f)  = not f.absent                       # 원문이 비어 있지 않다. invalid여도 채워짐이다
missing(f) = f.absent or f.invalid is not None  # F002·presence_drop이 세는 기준

item_count  = |{ anchor ∈ matched : |{f ∈ required_fields : filled(f)}| >= 1 }|
anchor_count = |matched|
```

| 상황 | `anchor_count` | `item_count` | 판정 |
|---|---|---|---|
| 상품 12개, 모두 이름+가격 있음 | 12 | 12 | OK |
| 상품 12개, 그중 3개는 가격만 있는 광고 배너(필수 필드 0) | 12 | 9 | OK(min 1이면) |
| 앵커 12개, 전부 빈 템플릿 | 12 | 0 | `F001(zero)` |
| 앵커 12개, 가격이 전부 `가격문의`(invalid) | 12 | 12 | `F002(all_items)` + `F016` — **EMPTY가 아니다** |
| 앵커는 0인데 JSON-LD로 5개 | 0 | 5 | OK(방법이 다를 뿐, D2 사슬) |
| `kind=json` 배열 5개 | — | 5 | OK |
| `kind=html-single`, 이름만 채워짐 | — | **1** | `F002`(가격 결측) — EMPTY가 아니다 |
| `kind=html-single`, 모든 필드 빈 템플릿 | — | 0 | `F001(zero)` |

- **필수 필드는 계약의 `required=true`만** 센다. `required`가 하나도 없는 계약은 **로드 시 거부**된다(`FS-C004`, §3.2 검증 7-1) — 전부 optional이면 `item_count`의 기준이 없고 "아무거나 통과"가 된다.
- **단일 레코드 종류(`html-single`, `json` 객체)는 예외**다: 항목이 하나뿐이므로 **어떤 필드든**(필수·optional 모두) 채워지면 `item_count=1`이다. 그래서 "가격만 깨졌다"가 **EMPTY(11)가 아니라 PARTIAL(12)**로 나온다(R17).
- **`max_items`는 항목에 걸린다**(D28). 처리 순서: ① 앵커를 문서 순서로 모아 `HARD.max_items`개까지 본다 ② 앵커마다 필드를 해석한다 ③ **채워진 항목** 중 처음 `contract.max_items`개를 남기고, 더 있으면 `truncated_items=true` + `F010(sub=too_many)`. 앵커가 2,000개이고 진짜 항목이 1,900번째에 있어도 **광고 앵커 때문에 잘리지 않는다**.
- `anchor_count > item_count * 3` 이고 `item_count >= min_items`이면 `F010(sub=too_many_anchors, WARN)`을 더한다 — "앵커가 광고까지 잡고 있다"는 신호다. 잘린 경우(`truncated_items`)에는 `too_many`가 우선한다.
- 불변식 I6은 `fetch_extracts`에서 `absent=0`이고 필수인 `(item_index)`의 distinct 수 = `item_count`다.

### 5.5 필드 해석 사슬 (정확한 알고리즘)

```python
def resolve_field(item_ctx, spec: FieldSpec, order: Sequence[Method]) -> FieldValue:
    """각 단계에서 다음을 시도하고, 처음으로 **유효한 값**이 나온 단계를 쓴다.

    jsonld   : spec.jsonld_path가 있으면 그 경로, 없으면 spec.name과 같은 이름의 키(중첩 탐색)
    meta     : spec.meta_key 또는 'og:'+name | 'product:'+name | name
    selector : spec.selector(또는 '[itemprop=name]'·'.name') + spec.attr
    regex    : spec.regex — 그 단계까지의 텍스트(항목 텍스트 또는 문서 텍스트)

    '유효한 값' = 타입 정규화가 성공하고(§6.10) spec.pattern이 있으면 통과.
    정규화가 실패하면 그 단계는 건너뛰고 **다음 단계**로 간다(실패 이유는 trace에 쌓는다).
    모든 단계가 실패하면 FieldValue(absent=True, invalid=마지막 이유, method=NONE).
    """
```

- **항목 스코프**: `html-list`/`table`에서는 `selector`·`regex`가 **항목 노드 서브트리**에서만 돈다. `jsonld`/`meta`는 항목에 매핑되지 않으므로(문서 전역) **목록 모드에서는 쓰지 않는다** — 대신 JSON-LD `ItemList`의 항목이 곧 `items`가 되고 필드는 그 객체에서 나온다(§6.6). 목록 계약에 `jsonld_path`·`meta_key`가 **있으면** 경고 `jsonld_ignored_in_list:<field>`를 남긴다(오타가 조용히 죽지 않게).
- **단일 레코드(`html-single`·`json` 객체)는 `jsonld`·`meta`가 정상 경로**다(사슬 그대로).
- **우선순위 덮기**: `extraction_order`를 바꿀 수 있지만 `selector`를 `jsonld`보다 앞에 두면 경고 `order_selector_first`를 남긴다(개편 취약).
- **방법 카운트**: `methods[field] = {jsonld: n1, meta: n2, selector: n3, ...}` 이고 `methods["_items"] = items를 만든 방법`. 이것이 "어느 단계가 죽었나"를 보여 준다(§1.7-4).

### 5.6 종료 코드 선택 (`choose_exit`) — 정확한 식

```python
def choose_exit(findings: Sequence[Finding]) -> tuple[Exit, str | None, tuple[str, ...]]:
    """accepted를 제외하고, EXIT_PRIORITY 순으로 첫 exit을 고른다.
    그 exit의 finding 중 **코드 번호가 가장 작은** 것을 primary_code로 삼는다.
    codes = 정렬·중복제거된 전체 코드(accepted 포함)."""
    live = [f for f in findings if not f.accepted]
    codes = tuple(sorted({f.code for f in findings}))
    for pri in EXIT_PRIORITY:
        hits = [f for f in live if int(f.exit) == pri]
        if hits:
            primary = min(hits, key=lambda f: f.code).code
            return Exit(pri), primary, codes
    return Exit.OK, None, codes
```

- 동순위에서 코드 번호를 쓰는 이유: 결정성. `F004`와 `F005`가 같이 나면 `F004`가 primary다.
- `codes`에 accepted를 남기는 이유: "지금 무엇이 보였나"는 감사 기록이다. exit만 수용됐다.

### 5.7 `--strict-values`와 `needs_attention`의 차이

| 축 | 무엇을 바꾸나 | exit | 쓰는 곳 |
|---|---|---|---|
| `--strict-values` | `15`를 **실패로 취급**(`strict_failed=true`) | 15 그대로 | cron이 0만 성공으로 보는 환경에서 "조용한 값 이상"까지 울리기 |
| `needs_attention` | **사람이 봐야 한다**는 표시(3회 연속 실패·5회 의심·기준선 노후) | 그대로 | 대시보드·`history` |

- 둘 다 exit 코드를 **바꾸지 않는다**. 호출자가 "실패"와 "확인이 필요"를 자기 규칙으로 구분하게 한다.

### 5.8 robots 정책 3단의 정확한 의미

| `robots` | robots.txt 확인 | Disallow일 때 | exit | audit |
|---|---|---|---|---|
| `strict`(기본) | 한다 | **요청하지 않는다** | 16 | `robots` 이벤트에 `decision=disallow`, `called=false` |
| `warn` | 한다 | 요청은 하되 `F018(severity=WARN)`을 남기고 `policy_warn_is_exit16=true`(기본)면 **16** | 16(기본) / 판정 계속 | `decision=disallow_overridden` |
| `off` | 안 한다 | — | 판정 계속 | `decision=skipped` (로컬 파일에는 적용되지 않음) |

- `off`는 **`--url` + 명시적 `--robots off`** 또는 계약에서만 가능하고, `audit_events`에 `kind='policy'`로 남긴다(누가 언제 껐는지).
- 로컬 `--html`/`--file`은 robots를 **확인하지 않는다**(네트워크 요청이 없다). 이것은 "정책 위반"이 아니라 "적용 대상 아님"이다.

---

## 6. 추출기 (`extractor.py`)

### 6.1 입력 읽기·경로 봉인 (`read_local_file`·`resolve_input`)

```python
def resolve_input(path: Path, root: Path, *, allow_outside: bool) -> Path:
    """- `~` 확장, CWD 기준 상대경로, `os.path.realpath(strict=False)`(Windows에서 8.3·심볼릭 링크를 편다).
    - `root`는 **한 번만** resolve해 두고 `os.path.normcase`로 비교한다(대소문자 비구분).
    - 해석한 절대경로가 root 밑인지 확인(`os.path.commonpath`, 다른 드라이브면 ValueError→거부). 다르면 FS-S005.
    - 심볼릭 링크/정션을 **최종 요소와 모든 상위**에서 거부(FS-S006). Windows는
      `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`로 정션을 잡는다.
    - 디렉터리·장치·FIFO/소켓 거부(FS-S001/006). NUL·제어문자 거부(FS-S005).
    - Windows: UNC(`\\\\server\\share`)는 root가 UNC일 때만, `\\\\?\\`·`\\.\\` 접두 거부,
      구성요소의 끝 점·끝 공백 거부, 드라이브 상대(`C:foo`) 거부(§12.3).
    """

def read_local_file(path: Path, *, limits, expect_sha256: str | None = None) -> RawDoc:
    """- `stat` 크기가 limits.max_bytes를 넘으면 **앞부분만** 읽고 truncated=True.
    - 1바이트씩 읽지 않는다: `read(min(size, max_bytes+1))`.
    - sha256은 **전체 파일**이 아니라 **읽은 바이트**의 해시(truncated면 그 사실을 남긴다).
    - expect_sha256과 다르면 F021로 이어진다(예외를 던지지 않고 raw에 기록).
    """
```

| 규칙 | 값 |
|---|---|
| 기본 `--root` | CWD (`.`) — 시작 시 resolve한 절대경로를 쓴다 |
| 허용 확장자 | 제한 없음(내용으로 판별). 단 `--file`은 `json`·`csv`·`tsv`를 `content_type` 추정에 쓴다 |
| `--allow-outside-root` | 개발용. 사유 20자 필수(FS-U007), 경고 `outside_root`를 남기고 audit에 기록 |
| UNC·`\\?\`·드라이브 상대 | root가 같은 종류일 때만 허용, `\\?\`·`\.\`·`C:foo`는 거부(FS-S005) |
| 끝 점·끝 공백(Windows) | 구성요소가 `.`·` `로 끝나면 거부(FS-S005) |
| NUL·제어문자 | 거부(FS-S005) — `open`이 조용히 자르는 플랫폼이 있다 |
| BOM | 읽은 뒤 `utf-8-sig`/`utf-16`으로 판정해 **제거** |
| 빈 파일 | `raw.body=b""` → `F001(zero)` (예외 아님) |

### 6.2 디코딩·정규화

```python
def decode_body(body: bytes, content_type: str | None, *,
                allow_cp949: bool = False) -> tuple[str, str, tuple[str, ...]]:
    """순서: BOM → Content-Type charset → <meta charset> 앞 4KiB → UTF-8 시도 → cp949(허용 시).
    실패하면 InputError(FS-S003, 힌트 --allow-cp949).
    반환: (text, encoding, warnings)
    """

def normalize_text(s: str) -> str:
    """NFC → CRLF/CR/FF/VT → \n → zero-width 제거(U+200B–U+200F, U+2060, U+FEFF)
    → Unicode 공백(NBSP U+00A0·U+2000–U+200A·U+202F·U+3000)을 ' '로 → 탭/연속 공백 1개 → 앞뒤 trim.
    **하지 않는 것**: 대소문자 변환(원문 표기 보존), 엔터티 디코딩(파서가 한다).
    R39: NBSP를 남기면 `1 230`과 `1\u00a0230`이 다른 값이 되고 마커 비교가 어긋난다.
    """
```

- **엔터티는 정확히 1회** 디코딩한다(A13). `html.parser.convert_charrefs=True`가 그 일을 하고, 그 뒤에 `html.unescape`를 **다시 부르지 않는다**. 이후 텍스트 비교·마커 스캔은 **디코딩된 텍스트 노드**에서 한다.
- `cp949`는 기본 거부(추측 디코딩은 조용한 오염). `--allow-cp949`일 때만 시도하고 `warnings+=['cp949']`.
- `latin-1` 폴백은 **없다**. 잘못된 UTF-8은 `FS-S003`이다 — 깨진 글자로 판정하면 "자리표시 문구" 오탐이 난다.

### 6.3 HTML 파서 (`parse_html` — `html.parser.HTMLParser` 서브클래스)

```python
_VOID = {"area","base","br","col","embed","hr","img","input","link","meta",
         "param","source","track","wbr"}
_AUTO_CLOSE = {          # 새 태그 → 같은 스코프에서 먼저 닫을 열린 태그들
    "li": {"li"}, "p": {"p"}, "tr": {"tr"},
    "td": {"td", "th"}, "th": {"td", "th"},
    "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "option": {"option"},
}
_BLOCK_TAGS = {"address","article","aside","blockquote","div","dl","fieldset","footer",
               "form","h1","h2","h3","h4","h5","h6","header","hr","main","nav",
               "ol","p","pre","section","table","ul"}   # 이 태그가 오면 열린 <p>를 닫는다

class _DomBuilder(HTMLParser):
    """- convert_charrefs=True (엔터티 1회 디코딩)
    - 스택 기반. 종료 태그가 스택에 없으면 **무시**(브라우저 유사).
    - `_AUTO_CLOSE`: 같은 스코프의 열린 형제를 먼저 닫는다.
      `li→li`, `p→(p·block 요소)`, `tr→tr`, `td/th→td/th`, `dt/dd→dt/dd`, `option→option`.
      “스코프”는 가장 가까운 `ul`/`ol`/`table`/`dl`/`select`/`div`/`#document` 조상까지다(중첩 목록을 닫지 않는다).
    - **암시적 `<tbody>` 합성**: `<table>`의 직계 자식으로 `<tr>`이 오면 `<tbody>` 노드를 만들어 그 아래에 넣는다
      (브라우저와 같은 트리 — R20. 이것이 없으면 `table … tbody tr` 셀렉터가 **항상 0건**이다).
      `<thead>`/`<tfoot>`이 명시되면 그것을 쓴다.
    - `max_depth` 초과 → 그 서브트리 무시 + truncated=True
    - `max_tags` 초과 → 파싱 중단 + truncated=True
    - `max_text_node` 초과 → 그 텍스트를 잘라 넣고 경고 `text_node_truncated`(truncated=True는 **본문 잘림이 아니다**)
    - <script>/<style>/<template>/<noscript> 내용은 **텍스트로 저장하지 않는다**.
      단 <script type=application/ld+json>은 별도 버퍼에 모아 JSON으로 파싱한다.
    - <title>·<meta>·<base href>는 별도 필드에 모은다.
    - 원문 오프셋(`getpos()`는 줄·열)을 `start`에 **바이트 오프셋으로 근사**해 넣는다.
    """

def parse_html(text: str, *, limits, kind: Kind) -> Dom: ...
```

| 규칙 | 이유 |
|---|---|
| `<script>`/`<style>` 텍스트 제외 | 광고·추적 스크립트가 차단 마커를 우연히 담는다(오탐) |
| `noscript` 텍스트 제외 | "JavaScript를 켜세요" 문구가 **차단 시그니처**와 섞인다 → F007 오탐 |
| `template` 제외 | 렌더되지 않는 템플릿이 항목 앵커로 잡힌다 |
| `_IMPLICIT_CLOSE` → `_AUTO_CLOSE` | 닫히지 않은 `<li>`·`<tr>`이 형제로 폭주하는 것을 막는다. **스코프**를 지켜 중첩 목록을 닫지 않는다 |
| 암시적 `<tbody>` | 실제 페이지 대부분이 `<tbody>`를 생략한다. 합성하지 않으면 표 계약이 늘 EMPTY다(R20) |
| 깊이·태그 상한 | 중첩 폭탄(깊이 10만) 메모리 방어 |
| 닫히지 않은 태그 | 문서 끝에서 스택을 닫는다(오류 아님) |

### 6.4 셀렉터 부분집합 (정확한 문법·매칭)

```
selector  := step ((' ' | '>') step)*
step      := (tag | '*')? ('.' class)* ('#' id)? ('[' attr ( ('=' | '^=' | '$=' | '*=') value ']')*)*
tag       := [a-zA-Z][a-zA-Z0-9-]*
class,id  := [A-Za-z0-9_-]+
attr      := [a-zA-Z_:][a-zA-Z0-9:._-]*
value     := [^\s"'\[\]\\]{1,128}          # 공백·따옴표·대괄호·역슬래시만 금지 (R19: '/'·'%'·'@'·'&'·'?' 허용)
```

- **순서 고정**: `tag → .class… → #id → [attr…]`. 이 순서를 벗어나면(`#id.class`, `[a]div`) `FS-C005`다(표준 CSS보다 좁지만, 결정적이다). `#id`는 최대 1개.

| 지원 | 의미 |
|---|---|
| `li.product` | `tag=li` AND `class` 토큰에 `product` |
| `#list .item` | `#list` 자손(깊이 무관) `.item` |
| `table > tbody > tr` | 직계 자식만 |
| `a[href]` / `[data-id]` | 속성 존재 |
| `[itemprop=price]` | 속성 정확 일치 |
| `a[href^=/product]` / `[class*=price]` | 접두·포함 |
| `*` | 모든 요소 |

- **거부**(`FS-C005`): `:nth-child`, `:not`, `,`(선택자 목록), `+`, `~`, `::`, 이스케이프 `\`, 속성값 따옴표·공백·대괄호.
- **매칭 순서**: 각 step을 **문서 순서**로 평가하고(깊이 우선), 자손(` `)은 조상 체인 전체를, 자식(`>`)은 직계 부모만 본다. 복잡도 O(step × nodes × depth). `nodes` 상한이 있어 최악이 유한하다.
- **정규식 폭주 없음**: 셀렉터는 **문자 클래스와 스택만** 쓴다. 사용자 입력이 정규식 엔진에 들어가는 곳은 계약 `regex`·`pattern` 둘뿐이고 그것만 ReDoS 검사를 받는다(§12.5).
- **클래스 토큰 비교는 대소문자 구분**(HTML class는 구분한다). 태그·속성 이름은 소문자화.

### 6.5 항목 수집 (`collect_items`)

```python
def collect_items(dom: Dom, contract: Contract, *, limits) -> tuple[list[AnchorRef], Anchors]:
    """1. contract.item_anchor를 매칭해 앵커 노드 목록을 만든다(문서 순서).
    2. 자식 앵커가 부모 앵커의 **자손이고 같은 item_anchor 셀렉터로 매치된 경우만** 부모 하나로 접고
       경고 `nested_anchor`를 남긴다(R47: 중첩 카테고리 목록에서 자식 항목을 통째로 버리지 않는다).
    3. `HARD.max_items`(2,000)를 넘는 **앵커를 무시**한다(경고 `anchor_scan_capped`).
    4. 각 앵커에 대해 필드를 해석하고(§6.9), `filled`인 필수가 하나도 없으면 **items에서 제외**한다
       (anchor_count에는 세고 item_count에는 세지 않는다 — D4).
    5. 채워진 항목 중 `contract.max_items`개를 남기고 더 있으면 truncated_items=True(D28).
    """
```

- `kind=table`: 앵커는 기본 `tr`(합성된 `<tbody>` 아래 포함), 헤더 행은 `contract.table.header_row`(기본 0)이고 `skip_rows`만큼 건너뛴다. **헤더 → 필드명 매핑은 세 단계뿐이다**(R40 — 동의어 사전 없음):
  ① `table.header_map`에 명시된 값  ② 정확 일치  ③ **정규화 일치**(소문자화 + 공백·밑줄·하이픈 제거).
  셋 다 아니면 그 열은 **쓰지 않고** `warnings+=['unmapped_column:<헤더>']`. `colspan`/`rowspan`이 있으면 셀을 펼치고(빈 칸으로 채움) 경고 `colspan`/`rowspan`을 남긴다 — 열이 밀리면 `PARTIAL`이 정상이다.
- `kind=json`: 최상위가 배열이면 각 원소가 항목. 객체면 `contract.item_path`(예: `data.list`)를 따라가고, 없으면 `items`→`data`→`results` 순으로 **배열을 찾은 첫 키**를 쓴다. 그것도 없으면 **단일 항목**(§5.4의 단일 레코드 규칙).
- `kind=csv`: `csv.DictReader`(`table.delimiter`). 헤더는 **정확 일치 또는 정규화 일치**만 쓰고, 하나도 매칭되지 않으면 `FS-C004`(표와 달리 **추측하지 않는다**).

### 6.6 JSON-LD 추출 (`extract_jsonld`)

```python
def extract_jsonld(dom: Dom, contract: Contract) -> tuple[list[dict], tuple[str, ...]]:
    """<script type="application/ld+json">를 **전부** 파싱해 평탄화한다.
    실패한 스크립트는 warnings+=['jsonld_invalid:N'] (판정 실패가 아니다).

    평탄화 규칙:
    - 최상위 배열 → 원소 각각
    - {'@graph': [...]} → @graph 원소 각각
    - 중첩 배열은 1단계만 펼친다(그 이상은 경로로 지정)

    항목 후보:
    - @type ∈ {'Product','Offer','IndividualProduct','ProductGroup'}  → 단일 레코드
    - @type == 'ItemList' → itemListElement[].item (또는 [].url) 각각
    - @type ∈ {'BreadcrumbList'} → 무시
    """
```

`jsonld_path` 문법(정확한 것):

| 표기 | 의미 |
|---|---|
| `offers.price` | 중첩 키(객체) |
| `offers[0].price` | 배열 인덱스 |
| `items[].name` | 배열 전체(항목별) — ItemList에서만 |
| `@graph.0.offers.lowPrice` | 평탄화 후 인덱스 |
| `price` | 이름 탐색: 현재 객체에 없으면 **깊이 3까지** BFS |

- 값이 `{"@value": …}`이면 `@value`를, `{"@id": …}`이면 `@id`를 쓴다.
- **`@type`이 배열**일 수 있다(`["Product","Offer"]`) → 원소 중 하나라도 후보 타입이면 후보다. `@type`이 없으면 `@context`만으로는 후보가 아니다.
- **숫자 타입**: `price: 189000`(int)·`189000.0`(float)은 `str()` 후 `normalize_money`로 넘긴다(`.0`은 정수로 간다). `price: null`은 absent.
- `offers`가 배열이면 **첫 원소**를 쓰고 `warnings+=['offers_multiple']`.
- `AggregateOffer`(lowPrice만 있음)는 **부분 지원**이다: `offers.lowPrice`를 `offers.price`로 쓰고 `warnings+=['aggregate_offer']`(§0.7-3).
- **JSON-LD가 항목을 만들면 HTML 앵커보다 우선**한다(D2). 단 `extract.jsonld_items_priority=false`(정책 키)면 HTML을 쓴다(§3.7).

### 6.7 meta·OG 추출 (`extract_meta`)

| `meta_key` | 실제 매칭 |
|---|---|
| `og:title` | `<meta property="og:title">` |
| `product:price:amount` | `property`/`name` 둘 다 |
| `price` | `itemprop="price"`의 `content` 또는 텍스트 |
| `og:price:amount` | `property="og:price:amount"`(OpenGraph 상품 확장) |
| `description` | `name="description"`, 없으면 `og:description` |

- `extract_meta`는 **문서 전역 1회**만 돈다. 목록 모드에서 `meta` 단계는 쓰지 않는다(§5.5).
- `content`가 없으면 `content` 속성 대신 텍스트를 쓰지 않는다(빈 값으로 본다).
- **`itemprop`은 `<meta>`가 아니다**(R41). `meta_key`가 `price`처럼 접두가 없는 이름이고 `<meta>`에서 못 찾으면 **`itemprop` 속성을 가진 임의 요소**를 `dom`에서 찾아 `content` 속성 또는 요소 텍스트를 쓴다(마이크로데이터). 이 탐색은 `extract_meta`가 아니라 `resolve_field`의 `meta` 단계에서 한다(그래야 항목 스코프를 지킬 수 있다).

### 6.8 정규식 폴백 (`regex`)

```python
def apply_regex(pattern: re.Pattern, text: str, *, group: str | int = "v",
                budget: RegexBudget) -> str | None:
    """- text는 **이미 상한으로 잘린** 슬라이스: 항목 스코프 `extract.item_regex_bytes`(4KiB),
      문서 스코프 `extract.document_regex_bytes`(64KiB)(§3.7). 잘렸으면 경고 `regex_input_sliced`.
    - `budget`은 패턴당·실행당 시간을 센다(§12.5). 호출 **사이**에만 초과를 알 수 있다(단일 호출은 중단 불가).
    - group은 `spec.regex_group`(기본 'v'), 없으면 group(0).
    """
```

- 계약 정규식은 **`(?P<v>…)` 그룹을 요구**한다(`FS-C004`). `regex_group`을 명시하면 그 그룹을 쓰고, 없으면 매치 전체를 쓰되 `warnings+=['regex_no_group']`.
- `re.DOTALL`·`re.MULTILINE`은 계약의 `regex_flags`(문자열 `"i"`,`"m"`,`"s"` 조합)로만 켠다. 다른 문자는 `FS-C004`.
- 매치가 2개 이상이면 **첫 번째**를 쓰고 `warnings+=['regex_multi']`. 범위 값(`1,000~2,000`)은 §6.10이 처리한다.

### 6.9 필드 해석과 항목 레코드 (`item_fields`)

```python
def item_fields(anchor: AnchorRef | Mapping[str, Any], contract: Contract, *, doc_ctx) -> dict[str, FieldValue]:
    """각 FieldSpec에 대해 resolve_field(사슬). 항목 컨텍스트는:
    - selector 항목: 앵커 서브트리 노드 + 그 텍스트
    - jsonld/json 항목: 평탄화된 dict
    - table 항목: {헤더: 셀 텍스트}

    `attr`가 지정됐는데 그 속성이 없으면 그 단계는 **실패**다(빈 문자열로 성공 처리하지 않는다).
    `attr="href"`의 값은 §6.10의 url 규칙으로 정규화한다.
    모든 `contract.fields`의 키가 `values`에 **존재**한다(absent라도) — `structure_hash`가 `values[f]`를 바로 읽는다.
    """

def item_key(item: Item, contract: Contract) -> str:
    """- contract.record_key가 있으면 그 필드의 value_norm.
    - 없으면 anchor key: '<tag>.<class>#<id>|' + sha256(text with digits→'#')[:8]
    - 128자 상한, NFC. 같은 키가 2개 이상이면 뒤에 ':2', ':3'을 붙인다(중복 키도 보존).
    """
```

### 6.10 값 정규화 (정확한 규칙 — 오탐의 대부분이 여기서 난다)

#### 금액 (`normalize_money`)

```python
def normalize_money(raw: str, *, currency: str, style: str = "auto") -> tuple[str | None, str | None, str | None]:
    """반환: (norm 'KRW:189000', unit, invalid)

    1. 공백·NBSP·아포스트로피 제거, 통화 기호/코드 분리(₩￦원 KRW $ USD € EUR ¥ JPY £ GBP)
    2. 괄호·마이너스·'−'는 음수로
    3. 한국어 단위: '1억 2,300만' → 123,000,000 ('억'=1e8,'만'=1e4,'천'=1e3,'조'=1e12, 합산)
    4. 구분자 해석(단일 값):
       - 둘 다 있으면 **마지막 구분자가 소수점** ('1.234,56'→1234.56, '1,234.56'→1234.56)
       - 한 종류가 2회 이상 → 천단위 ('1.234.567')
       - 한 번 + 뒤 1–2자리 → 소수 ('4.50', '1,23')
       - 한 번 + 뒤 3자리 → **천단위** ('1,230'='1.230'=1230)   ← D29, 통화 무관
       - style=comma('.'소수) / style=dot('.'천단위)이 있으면 auto보다 우선
    5. 소수 유지(2자리까지), 정수로 떨어지면 정수 문자열
    6. 완전 무료 표기(무료·free·0원) → f'{currency}:0', unit=currency
    7. unit 표기: 기호/코드가 있으면 그 통화, 없으면 f'{currency}(assumed)',
       구분자 추론을 썼으면 '(sep-inferred)'를 덧붙인다 → F012가 이 둘을 구분한다(§7.12)
    """
```

| 입력 | currency | 결과 | 비고 |
|---|---|---|---|
| `₩189,000` | KRW | `KRW:189000`, unit `KRW` | |
| `189,000원` | KRW | `KRW:189000` | |
| `1억 2,300만` | KRW | `KRW:123000000` | 합성 지원 |
| `18.9만` | KRW | `KRW:189000` | 소수×만 |
| `1.230` | KRW | `KRW:1230` | 3자리 → 천단위 |
| `1.230` | EUR | `EUR:1230` | 3자리 → 천단위. 정말 1.23이면 `decimal_style="comma"` |
| `1,230` | EUR | `EUR:1230`, unit `EUR` | R21 수정 — 3자리는 천단위(구분자 추론 아님) |
| `1,23` | EUR | `EUR:1.23`, unit `EUR(sep-inferred)` | 소수 추론 → `F012(inferred)` |
| `$4.50` | USD | `USD:4.5` | |
| `189,000` | KRW | `KRW:189000`, unit `KRW(assumed)` | 통화 표기 없음 → **finding 없음**(계약 통화 가정) |
| `1,000~2,000` | KRW | `invalid='range'` | 범위는 단일 값이 아니다 |
| `가격문의` | KRW | `invalid='not_money'` | 자리표시는 F016 |

#### 숫자 (`normalize_number`)

- 정수·소수·퍼센트(`85%` → `number:85`, `unit='%'`)
- 콤마 천단위 허용, `1.2k`/`1.2M`은 **해석하지 않는다**(`invalid='not_number'` — 축약은 모호하다)
- 음수 허용(가격이 아닌 값은 음수가 정상일 수 있다). `F011`은 **money 전용**이므로 number의 음수는 계약 `min`으로 막는다(D29).

#### 날짜 (`normalize_date`)

| 입력 | 결과 |
|---|---|
| `2026-12-11` · `2026/12/11` · `2026.12.11` · `2026년 12월 11일` | `2026-12-11` |
| `12/11`(기준 연도 2026) | `2026-12-11` + `unit='year=2026(inferred)'` |
| `12월 11일` | 같음 |
| `2026-12-15 23:59` | `2026-12-15T23:59` |
| `D-4`(기준일 2026-12-11) | `2026-12-07`(D-4는 4일 전) |
| `어제`·`3일 전` | `invalid='relative'` |

- 연도 추정은 `terms.reference_year`(정책) → 없으면 `--reference-date` → 없으면 **실행 연도**. 추정 사실을 `unit`에 쓴다.
- 존재하지 않는 날짜(`2026-02-30`)는 `invalid='bad_date'`.

#### 텍스트·URL·불리언·열거

| 타입 | 규칙 |
|---|---|
| `text` | NFC, 공백 접기, 제어문자 제거, `min_length`/`max_length`, `pattern` 검증. `norm='text:'+sha256(normalized)[:16]` (비교·동결용) + `raw`에 원문 |
| `url` | 스킴·호스트 소문자화, 기본 포트 제거, 프래그먼트 제거, 끝 구두점 제거. `norm='url:'+정규화` |
| `boolean` | `true/false/yes/no/y/n/1/0/재고있음/품절/사용/미사용` → `true` 또는 `false` |
| `enum` | `enum_values` 소문자 일치. 아니면 `invalid='not_in_enum'` |
| `raw` | 디코딩된 텍스트 그대로(정규화 없음), 상한만 |

- **`text`의 `norm`이 해시인 이유**: 상품명이 매번 조금씩 바뀌어도 "같은 항목"인지 판단하려면 **원문 비교**가 필요하고, 원장에 긴 텍스트를 넣지 않으려면 해시가 필요하다. 사람이 읽는 원문은 `value`(512자)에 남는다.
- **중복 키 판정은 `norm`으로** 한다(§7.15).

### 6.11 앵커 키·해시·구조 해시

```python
def mask_digits(text: str) -> str:
    """숫자를 '#'으로 바꾼다. 가격이 바뀌어도 앵커 키가 유지된다."""
    return re.sub(r"\d+", "#", text)

def anchor_key(node: Node, dom: Dom) -> str:
    """'<tag>.<class1.class2>#<id>|' + sha256(mask_digits(text))[:8]"""

def anchor_hash(item_keys: Sequence[str]) -> str:
    """sha256('\n'.join(sorted(item_keys)))"""

def structure_hash(items: Sequence[Item], anchors: Anchors, contract: Contract) -> str:
    """sha256(canonical_json({
        'tags': sorted(Counter(anchors.tags).items()),
        'classes': sorted(Counter(anchors.classes).items()),
        'fields': {f: sum(1 for it in items if not it.values[f].absent) for f in contract.fields},
        'anchor': contract.item_anchor,
    }))"""
```

- `structure_hash`는 **항목 수를 포함하지 않는다**. 건수는 F008이 따로 본다(두 축을 섞으면 하나의 개편이 두 번 보고된다).

### 6.12 `fetch_url` — 단발 요청 (시그니처·계약)

```python
# 추출기 전역 — 테스트가 교체한다(§14.3-3)
FETCH_TRANSPORT = _http_transport      # (method,url,headers,deadline,policy) -> RawDoc

def fetch_url(url: str, *, policy, contract: Contract, allow_network: bool,
              robots: RobotsDecision | None, limits) -> RawDoc:
    """전체 예산 `timeout_s` 안에서 **리다이렉트 최대 `network.max_redirects`**(기본 3, 하드 10), 재시도 0회(D11).

    - **절대 시한**: `deadline = monotonic() + timeout_s`. 매 단계의 소켓 타임아웃은
      `min(connect_timeout_s, deadline - monotonic())`이다. `settimeout`만으로는 "전체 예산"이 되지 않는다(R14).
    - 스킴·userinfo는 **`FS-N001`(2)** — 사용법 오류다(D25). 사설 IP·allowlist는 `F019`(16).
      실패는 예외가 아니라 `RawDoc(error=...)`로 돌려준다(상태 코드가 없을 수도 있다).
    - 요청 헤더: **UA 하나 + `Accept: text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8`
      + `Accept-Encoding: gzip, deflate` + `Connection: close`**. cookies·Authorization·Referer를 보내지 않는다.
    - 본문은 **증분**으로 읽어 `max_wire_bytes`/`max_bytes`를 넘으면 멈춘다(truncated=True).
      Content-Encoding(gzip/deflate)은 증분 해제 + 상한(§12.4). 모르는 인코딩(`br` 등)은
      `RawDoc(error='encoding')` → `F003(sub=encoding)`(13).
    - HTTPError도 **본문을 읽는다**(403 페이지의 차단 문구가 증거다).
    - 리다이렉트: `Location` resolve(urljoin) → **길이 ≤ network.max_location_bytes(8KiB)** →
      스킴 강등 금지(https→http) → 홉마다 §12.2 1~8 재실행 → **방문 URL 집합으로 루프 탐지** →
      교차 호스트는 `allow_cross_host` + 최대 `max_redirect_hops_cross_host`(1)회.
    """
```

### 6.13 자원 상한 (요약)

| 대상 | 기본 | 하드 | 초과 시 |
|---|---|---|---|
| 요청 본문(전송) | 16MiB | 64MiB | `truncated=True` → **13** |
| 본문(해제 후) | 8MiB | 32MiB | 같음 → **13** |
| `Location` 헤더 | 8KiB | 8KiB | 리다이렉트 거부(`F003 http_unexpected`) |
| DOM 태그 | 200,000 | 400,000 | 파싱 중단, `truncated` → **13** |
| DOM 깊이 | 200 | 400 | 그 서브트리 무시(경고 `depth_capped`) |
| 텍스트 노드 | 1,000,000자 | 같음 | 잘라 넣고 경고(본문 잘림 아님) |
| 문구 스캔 | 200,000자 | 같음 | 앞부분만 스캔(경고 `scan_capped`, §0.7-12) |
| 항목 | 계약 max_items(≤1000) | 2,000 앵커 | 잘라냄, `truncated_items` → `F010(too_many)` |
| 필드 원문 | 512자 | 4,096 | 잘라냄, `truncated_fields` |
| 계약 정규식 | 64개 / 400자 | 같음 | `FS-C006` |
| 정규식 입력 | 항목 4KiB / 문서 64KiB | 같음 | 슬라이스 + `regex_input_sliced` |
| 정규식 실행 | 2,000ms/실행 | 5,000ms | `warnings+=['regex_budget']` + 필드 absent |
| finding | 300 | 1,000 | `truncated_findings`(counts은 실제값) |
| robots.txt | 512KiB | 1MiB | 잘라서 파싱 + **매치 없는 경로는 거부**(§9.2) |

- **`truncated`(본문이 잘렸다)는 다른 절단과 다르다**: 판정을 계속하지 않고 **13**이다(D31·§12.4). `truncated_items`·`truncated_fields`·`truncated_findings`는 판정을 계속하고 플래그만 남긴다.

### 6.14 `extractor.py` 시그니처 요약 (입출력·예외)

| 함수 | 입력 | 출력 | 예외 |
|---|---|---|---|
| `resolve_input(path, root, allow_outside)` | 경로 | `Path` | `InputError(FS-S005/S006/S001)` |
| `read_local_file(path, limits, expect_sha256)` | 경로 | `RawDoc` | `InputError` |
| `fetch_url(url, policy, contract, allow_network, robots, limits)` | URL | `RawDoc` | `UsageError(FS-N001/N002)`, `PolicyError(FS-N003)` |
| `decode_body(body, content_type, allow_cp949)` | 바이트 | `(str, str, tuple[str,…])` | `InputError(FS-S003)` |
| `normalize_text(s)` | `str` | `str` | — |
| `parse_html(text, limits, kind)` | `str` | `Dom` | — (절단은 `Dom.truncated`) |
| `parse_json(text, limits)` | `str` | `(records, truncated)` | `ContractError(FS-C008)` JSON 오류 |
| `parse_csv(text, contract, limits)` | `str` | `(records, truncated)` | `ContractError(FS-C004)` |
| `extract(raw, dom_or_records, contract, limits)` | 문서 | `ExtractResult` | `ContractError` |
| `collect_items(dom, contract, limits)` | `Dom` | `(list[AnchorRef], Anchors)` | — |
| `extract_jsonld(dom, contract)` | `Dom` | `(list[dict], tuple[str,…])` | — |
| `extract_meta(dom)` | `Dom` | `Mapping[str,str]` | — |
| `match_selector(dom, selector, start)` | `Dom` | `list[int]`(노드 인덱스) | `ContractError(FS-C005)` |
| `normalize_money(raw, currency, style)` | `str` | `(norm, unit, invalid)` | — |
| `normalize_number(raw)` | `str` | `(norm, unit, invalid)` | — |
| `normalize_date(raw, reference)` | `str` | `(norm, unit, invalid)` | — |
| `anchor_key(node, dom)` / `anchor_hash(keys)` / `structure_hash(items, anchors, c)` | — | `str` | — |

---

## 7. 탐지 규칙 (`detector.py` — F001~F021)

> 각 소절의 **예**는 테스트 픽스처의 원형이다(§14.2의 id와 짝). 「양성」은 finding이 나야 하는 경우, 「음성」은 나면 안 되는 경우다.

### 7.1 `F001 EMPTY` — 최소 건수 미달 (exit 11)

- **정의**: `item_count < contract.min_items`.
- **알고리즘**: 네트워크·**강신호** 검사가 통과한 뒤에 판정한다. `allow_empty`이고 `consecutive_empty + 1 <= empty_ok_max_streak`이면 OK로 낮추되, 상한을 넘으면 `sub=empty_streak`으로 **exit 11**(allow_empty는 무효화되고 EMPTY가 그대로 난다).
- **sub_code**:

| sub | 조건 | exit |
|---|---|---|
| `zero` | `item_count == 0` | 11 |
| `below_min` | `0 < item_count < min_items` | 11 |
| `empty_streak` | `allow_empty`인데 연속 빈 횟수 초과 | 11 |
| `soft_404` | 텍스트에 `찾을 수 없`·`not found`·`삭제된 글`·`404`(본문) + `item_count==0` + **다른 강신호 없음** | 11 |

- **detail 예**: `"min_items=3, got 0 (anchor_count=14, methods={selector:14})"` — 앵커는 맞았는데 채워진 항목이 0인 것이 가장 중요한 단서다.
- **오탐 방어**: ① `allow_empty`는 **계약에 이유를 적어야** 켜진다(§3.2 검증 13) ② `min_items` 기본 1이라 "빈 계약" 사고가 줄어든다 ③ 항목이 아닌 앵커(광고 배너)는 D4가 이미 제외한다.
- **테스트**: `T-JDG-01..08`

### 7.2 `F002 PARTIAL` — 필수 필드 결측 (exit 12)

- **정의**: 필수 필드의 `missing` 비율이 `allow_missing_ratio`를 넘는다. `missing(f) = f.absent or f.invalid is not None`(§5.4).
- **알고리즘**:

```
missing_ratio(f) = |{ item : missing(item.values[f]) }| / max(item_count, 1)
발동: any(required f: missing_ratio(f) > f.allow_missing_ratio)
sub  = all_items  (모든 항목에서 빈 필수가 있음)
     | some_items (그 외)
```

- **finding은 필드당 1건**이고 `field`·`item_index`(첫 결측 항목)를 쓴다. 최대 `limits.max_findings`.
- **`presence_drop`(WARN 추가)**: 기준선의 필드 채움률(`filled` 비율)보다 `drift.field_presence_delta`(0.25) 이상 떨어지면 `sub=presence_drop`을 **더한다**(exit은 여전히 12).
- **`field_streak`(WARN 추가)**: 같은 필드가 3회 연속 결측이면 `sub=field_streak`을 더한다 — "셀렉터가 죽었다"는 신호.
- **오탐 방어**: ① `required=false` 필드는 여기서 보지 않는다 ② `invalid='range'`처럼 **추출은 됐지만 단일 값이 아닌** 경우도 결측으로 센다(그것이 사람이 볼 문제다) ③ `absent`와 `invalid`를 각각 세지 않고 **한 번만** 센다(§5.4의 `missing()`). ④ `item_count=0`이면 비율의 분모가 0이다 — 이때는 F001이 이미 났으므로 F002를 **내지 않는다**.
- **테스트**: `T-JDG-09..16`

### 7.3 `F003 BLOCKED_STATUS` — 상태·도달 실패 (exit 13)

- **정의**: 상태 코드가 `allowed_status` 밖이거나, 요청 자체가 실패했다.
- **sub_code**: `http_401`·`http_403`·`http_404`·`http_429`·`http_451`·`http_5xx`·`http_unexpected`·`unreachable`·`tls`·`encoding`.
- **알고리즘**: `raw.status`가 없으면 `raw.error`를 보고 `unreachable`(dns/refused/timeout)·`tls`(인증서)·`encoding`(모르는 Content-Encoding). `raw.truncated`면 `unreachable` + `signal=body_truncated`(잘린 본문은 판정하지 않는다 — D31). `status`가 있는데 `allowed_status`에 없으면 상태별 sub.
- **오탐 방어**: ① 5xx는 **차단**으로 본다 — 서버 오류 페이지를 값으로 읽으면 안 된다(주기 재시도는 circuit-guard가 판단). ② 204/304는 `http_unexpected`(본문 없음). ③ 보통 200인데 `allowed_status`에 200이 없으면 계약 오타로 보고 `FS-C004`(설정 오류)로 승격한다.
- **테스트**: `T-SIG-01..10`, `T-JDG-17..20`

### 7.4 `F004 BLOCKED_MARKER` — 차단 문구 (exit 13, 강/약 분리)

- **정의**: 계약 `blocked_markers`(강신호) 또는 시그니처 파일의 차단 문구(약신호)가 **텍스트 노드**에 있다.
- **알고리즘**: 소문자·NFC·공백 접기 후 부분 문자열.
  - **계약 마커 = 강신호**: 추출 전에 본다. `signals.min_text_for_marker` 길이 문턱을 **적용하지 않는다**(사용자가 "이 문구가 보이면 차단"이라고 명시했다).
  - **내장 마커 = 약신호**: `item_count < min_items`일 때만 차단하고, 아니면 `warnings+=['signal_seen:blocked_marker']`만 남긴다. 문서 텍스트가 `min_text_for_marker`(20자)보다 짧으면 스캔 자체를 생략한다.
- **오탐 방어**: ① `<script>`/`<style>`/`<noscript>` 제외(§6.3) ② 엔터티 1회만(A13) ③ `Sorry` 같은 짧은 영단어는 **기본 시그니처에서 빠져 있다**(제품명·푸터에 들어간다) ④ 마커 위치를 `evidence_ref='node:<idx>'`로 남기고 리포트 미리보기에 그 주변 80자만 보인다.
- **테스트**: `T-SIG-11..18`

### 7.5 `F005 LOGIN_WALL` — 200 OK 로그인 화면 (exit 13)

- **정의**: 응답은 성공인데 **로그인 화면**이다(세션 만료의 전형).
- **강신호**(추출 전, URL만 있으면 판정):

| sub | 시그널 |
|---|---|
| `login_redirect` | `final_url`의 **경로 세그먼트**가 로그인 토큰(`login,log-in,signin,sign-in,sign_in,signon,sso,auth,oauth,oauth2,authorize,session,accounts,passwd,password`) 중 하나이고 요청 URL과 **다름** |
| `login_path` | 같은 조건인데 요청 URL과 같다(`/login`으로 직접 가지 않았다면 아래 약신호와 함께 본다) |
| `login_meta` | `<meta http-equiv=refresh>`의 URL이 위 토큰 경로 |

- **약신호**(추출 후, `item_count < min_items`일 때만 13):

| sub | 시그널 |
|---|---|
| `password_input` | ① `input[type=password]`이 `<form>` 안에 있고 ② 그 입력이 `pre`/`code`/`template`/`noscript` **아래가 아니고** ③ (submit 버튼이 있거나 form `action` 경로가 로그인 토큰) |

- **오탐 방어**(brief의 요구): ① **콘텐츠가 있으면 로그인 화면이 아니다** — `item_count >= min_items`면 `password_input`은 `warnings`에만 남는다(헤더의 로그인 위젯·댓글 폼). ② 경로 매칭은 **세그먼트 정확 일치**다(`/author/xyz`는 `auth`가 아니다). ③ `pre`/`code` 안의 예제 코드 속 `<input type=password>`는 제외(기술 블로그 오탐). ④ 헤더의 `Set-Cookie`는 보지 않는다(쿠키를 안 쓴다).
- **테스트**: `T-SIG-19..26`, `T-SIG-39..42`

### 7.6 `F006 CAPTCHA` — 캡차 (exit 13, **전부 약신호**)

| sub | 시그널 |
|---|---|
| `captcha_script` | script src에 `recaptcha`, `hcaptcha`, `turnstile`, `captcha` |
| `captcha_widget` | class/id에 `g-recaptcha`, `h-captcha`, `cf-turnstile` |
| `captcha_text` | 텍스트에 `로봇이 아닙니다`, `자동입력 방지`, `보안 문자`, `captcha`, `verify you are human` |

- **오탐 방어**: 캡차는 **문의 폼·댓글·로그인 위젯**에 정상적으로 붙는다. 그래서 세 신호 모두 **`item_count < min_items`일 때만** 차단한다. 글 본문에 "캡차"라는 설명이 있거나 문의 폼에 recaptcha가 있어도, 콘텐츠가 들어왔으면 `warnings+=['signal_seen:captcha']`만 남는다(§0.9.4-6).
- **테스트**: `T-SIG-27..31`, `T-SIG-43`

### 7.7 `F007 BOT_CHALLENGE` — JS 챌린지·봇차단 (exit 13)

| sub | 시그널 | 단계 |
|---|---|---|
| `cf_challenge` | `__cf_chl`·`cf-browser-verification`·`/cdn-cgi/challenge-platform/` **스크립트/마커** | **강** |
| `js_challenge` | `noscript`가 있고 본문 텍스트가 거의 없으며 `Enable JavaScript and cookies`·`Please turn JavaScript on` | 약 |
| `akamai` | `Reference #` + `akamai`(스크립트·본문) | 약 |
| `access_denied` | `Access Denied`·`403 Forbidden`(본문)·`요청이 차단` + 텍스트 길이 < 2,000 | 약 |

- **오탐 방어**: ① `Just a moment...`는 **CF 스크립트와 함께일 때만** 강신호다(문장만으로는 약) ② `noscript` 텍스트는 §6.3이 **이미 제외**하므로, 여기서는 `noscript` **존재 + 본문 텍스트가 거의 없음**을 같이 본다 ③ `access_denied`는 보안 블로그·에러 문서에서 흔하다 → `item_count < min_items`일 때만 차단한다.
- **테스트**: `T-SIG-32..38`, `T-SIG-44`

### 7.8 `F008 DRIFT_COUNT` — 건수 ±30% (exit 14)

- **정의**: 기준선 `item_count` 대비 변동이 `drift.count_ratio`(0.30) 이상.
- **알고리즘**:

```python
def count_delta_ratio(n: int, base: int) -> float | None:
    if base <= 0:
        return None            # 비율 정의 불가 → F008 없음(§7.8-4)
    return abs(n - base) / base

# 발동: base >= drift.min_baseline_items and ratio is not None and ratio >= drift.count_ratio
```

- **detail**: `"base=12 → now=4 (delta=66.7%, -8)"`. 방향(증가/감소)을 명시한다.
- **오탐 방어**: ① 기준선 항목이 `min_baseline_items`(3)보다 적으면 검사 안 함 ② 기간 한정 판매처럼 **정당한 변동**이 있으면 `--set drift.count_ratio=0.5`로 정책을 올린다(계약이 아니라 **정책**이다) ③ 건수가 늘어난 경우는 "앵커가 광고까지 잡기 시작"일 수 있다 — `F010(sub=too_many)`가 함께 나면 그쪽이 원인이다. ④ `base=0`이면 비율 정의 불가 — 기준선이 0이면 드리프트를 내지 않는다(직전이 빈 결과였던 것은 F001의 몫).
- **테스트**: `T-BAS-01..06`

### 7.9 `F009 DRIFT_ANCHOR` — 앵커 집합 변동 (exit 14)

- **알고리즘**: `jaccard(baseline.item_keys, current.item_keys)` < `drift.anchor_jaccard`(0.70).

```python
def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb)
```

- **detail**: `"jaccard=0.31 (lost 9, new 11)"` + `warnings`에 잃은 키 3개·새 키 3개 미리보기.
- **오탐 방어**: ① 키는 `mask_digits`로 숫자를 지우므로 가격 변동은 영향이 없다 ② `record_key`를 계약에 두면 **상품 ID 기반** 키가 되어 훨씬 안정적이다(README 권장) ③ 기준선이 `min_baseline_items` 미만이면 검사 안 함.
- **테스트**: `T-BAS-07..12`

### 7.10 `F010 DRIFT_STRUCTURE` — 구조 해시 변동 (exit 14)

- **정의·알고리즘**: `structure_hash`가 기준선과 다르면 `sub=structure`. 단, F009가 이미 발동했고 `anchor_jaccard < 0.3`이면 **구조 변동은 앵커 변동의 결과**이므로 F010을 **내지 않는다**(중복 보고 금지).
- `sub=too_many`: `items`가 `contract.max_items`에서 잘렸다(`truncated_items`) — 구조가 아니라 **상한 초과**다.
- **오탐 방어**: `structure_hash`에 항목 수를 넣지 않는다(6.11). 필드 채움 **유무**만 넣으므로 값이 바뀌어도 같다.
- **테스트**: `T-BAS-13..17`

### 7.11 `F011 SUSPECT_ZERO` — 0원·음수·센티널 (exit 15, **money 전용**)

- **적용 대상(D29)**: `type=money` **만**. `type=number`은 `reject_zero=true`를 **명시한** 필드만 0을 본다(재고·변동량의 0·음수는 정상).
- **정의**: 값이 `0`(`reject_zero=true`), 음수, 또는 `values.zero_sentinels`(`-1`·`999999999`·`9999999` — **0은 없다**).
- **오탐 방어**: ① `reject_zero=false`인 money(0원 상품·무료 배송)에서는 0을 통과 ② `무료`/`free`는 `raw`로 구분해 detail에 쓴다 ③ money의 음수는 **무조건** finding(가격이 음수일 수 없다).
- **테스트**: `T-VAL-01..06`, `T-VAL-41`

### 7.12 `F012 SUSPECT_CURRENCY` — 통화 (exit 15)

| sub | 조건 |
|---|---|
| `mismatch` | `unit`이 계약 `currency`와 **다름**(`$`를 KRW로 읽음) |
| `missing` | 통화 표기가 **사라졌다**: 기준선 `value_stats[field].unit`이 명시(`KRW`)였는데 이번 값이 `KRW(assumed)` |
| `inferred`(구 `unknown`) | 구분자 추론을 썼다: `unit`이 `…(sep-inferred)` |

- **오탐 방어**: ① 사이트가 `USD`와 `KRW`를 같이 보여 주면 계약의 `currency`가 기준이다(다르면 mismatch) ② **통화 표기가 원래 없던 페이지는 finding이 아니다**(`KRW(assumed)`만으로는 내지 않는다) — “사라졌다"는 **기준선과 비교**해야만 안다 ③ `inferred`는 필드당 1건만 낸다.
- **테스트**: `T-VAL-07..12`, `T-VAL-42`

### 7.13 `F013 SUSPECT_RANGE` — 범위·급변 (exit 15)

| sub | 조건 |
|---|---|
| `below_min` | `value < min * (1 - range_tolerance)` |
| `above_max` | `value > max * (1 + range_tolerance)` |
| `jump` | 직전 OK 대비 `value > prev * max_price_jump_ratio`(기본 10배) 또는 `value < prev / 10` |

- **오탐 방어**: `range_tolerance`(2%)를 두어 반올림·부가세 오탐을 줄인다. `jump`는 **직전 OK**와만 비교한다(직전 실행이 아니면 기준선이 흔들린다).
- **테스트**: `T-VAL-13..18`

### 7.14 `F014 SUSPECT_FROZEN` — 값 동결 (exit 15)

- **정의**: `expect_change=true` 필드가 `freeze_runs`(4)회 연속 같은 값인데 기준선 `distinct >= min_distinct_for_freeze`(2).
- **알고리즘**: `ctx.previous_runs`(최신 순, 최대 `freeze_runs`개)의 `values[field][key]`가 모두 같고, 기준선 `value_stats[field]['distinct'] >= 2`이면 발동. **항목 수가 1개 이상일 때만** 판정한다(중복 키로 빈 값을 비교하는 것을 막는다).
- **오탐 방어**: ① `expect_change=false`(기본)면 전혀 판정하지 않는다 ② `distinct=1`이면 원래 안 변하는 값이다 ③ `same_content=1`(페이지 자체가 동일)이 `freeze_runs`회 연속이면 **차단/캐시**를 의심해 detail에 적는다(값 동결이 아니라 페이지 동결).
- **테스트**: `T-BAS-18..22`

### 7.15 `F015 SUSPECT_DUPLICATE` — 중복 항목 (exit 15)

- **정의**: `item_key` 중복이 `values.duplicate_ratio`(0.5) 이상이거나, 모든 항목의 필수 필드 값이 바이트 단위로 같다(`identical_items`).
- **오탐 방어**: ① 중복 키는 `item:N` 접미사로 **보존**하고 finding으로만 알린다(항목을 지우지 않는다) ② `record_key`가 유일 ID면 상품이 진짜 중복 등록된 경우에도 정상이다 → `contract.record_key`가 있으면 `identical_items`만 본다.
- **테스트**: `T-VAL-19..22`

### 7.16 `F016 SUSPECT_PLACEHOLDER` — 자리표시 문구 (exit 15)

- **정의**: 필드 원문이 placeholder 목록(`N/A`, `-`, `?`, `가격문의`, `lorem ipsum`, `todo`, `TBD`, `test`, `sample`, `example`, `상품명`, `undefined`, `null`)과 **정확 일치**(대소문자 무시)하거나, 필수 텍스트 필드에서 그 비율이 계약 임계를 넘을 때.
- **오탐 방어**: ① `-`는 **1자 필드에서만** ② **`품절`·`판매중지`·`준비중`·`문의`는 목록에서 빼다** — 상태·실값이지 자리표시가 아니다(재고 필드가 매번 15가 되면 아무도 안 본다). 상태는 `boolean`/`enum` 타입의 몫이다 ③ 목록은 파일 데이터(부록 C.4)다.
- **테스트**: `T-VAL-23..26`

### 7.17 `F017 STALE_DATA` — 기준선 노후 (exit 15, INFO)

- **정의**: `now - last_ok_at > contract.max_age_hours` **그리고 이번 실행에 다른 finding이 있다**(D23).
- **의미**: "이 대상은 오래 성공하지 못했다"의 **설명**이다. 실패의 원인을 말해 주는 정보이고, 단독으로는 exit을 만들지 않는다.
- **왜 단독으로 내지 않는가(R04)**: F017이 exit 15를 만들면 기준선이 갱신되지 않고(D7), 그러면 `last_ok_at`이 더 늙어 **다음 실행도 15**가 된다. 36시간만 건너뛰면 그 대상은 사람이 손대기 전까지 **영구 실패**가 된다. 성공 실행(다른 finding 없음)은 기준선을 갱신해 스스로 회복한다.
- **오탐 방어**: ① `max_age_hours` 기본 36(하루 1회 수집 + 여유) ② 기준선이 없으면(첫 실행) 내지 않는다 ③ `needs_attention`의 `age` 조건은 **이번 실행 전**의 `last_ok_at`으로 계산한다(§8.5).
- **테스트**: `T-BAS-23..25`, `T-JDG-35`

### 7.18 `F018 POLICY_ROBOTS` — robots Disallow (exit 16)

- **정의**: `robots=strict`(기본)이고 `RobotsRules.allows(url, ua) == False`.
- **알고리즘**: §9.2. `called=false`를 report·audit에 남긴다. 교차 검증에서 `robotparser`와 갈리면 `robots_disagreement` 경고 + 정책 `robots.crosscheck`에 따라 채택.
- **오탐 방어**: robots 404→allow(경고 없음), 401/403→**disallow_all**(RFC), 5xx·무응답→1회 재시도 후 **disallow_all** + `robots_unavailable`(정책 `robots.on_unavailable`), 잘림→매치 없는 경로 거부. `warn` 정책이면 F018 severity WARN + `policy_warn_is_exit16`에 따라 exit.
- **테스트**: `T-ROB-01..20`

### 7.19 `F019 POLICY_HOST` — 호스트·SSRF (exit 16)

| sub | 조건 |
|---|---|
| `ssrf` | 해석된 IP가 거부 대역(사설·루프백·링크로컬·CGNAT·ULA·멀티캐스트·예약·메타데이터) 또는 IPv4로 푼 주소가 거부 대역 |
| `host_not_allowed` | `policy.network.allow_hosts`가 비어 있지 않은데 호스트가 없음 |

- **의미**: "정책상 **요청하지 않았다**". `13`과 다르다 — 서버는 아무 말도 하지 않았다.
- **스킴·userinfo는 `F019`가 아니다**: 그것은 입력 오류 `FS-N001`(exit 2)이다(D25).
- **테스트**: `T-SEC-02..09`, `T-JDG-21..23`, `T-SEC-23`

### 7.20 `F020 POLICY_RATE` — 요율 (exit 16)

| sub | 조건 |
|---|---|
| `min_interval` | `now - host.last_fetch_at < policy.network.min_interval_s` |
| `crawl_delay` | robots `Crawl-delay`가 더 크고 그보다 이르게 요청 |

- `F020`은 **기다리지 않고** 즉시 16을 내고 `retry_after_s`를 detail에 적는다. 기다리는 것은 호출자(스케줄러)의 일이다.
- **테스트**: `T-ROB-13..16`

### 7.21 `F021 INTEGRITY` — 입력·원장 무결성 (exit 20)

| sub | 조건 |
|---|---|
| `body_sha` | `--expect-sha256`와 `raw.body_sha256` 불일치 |
| `contract_sha` | 원장 등록 계약 sha와 로드한 계약 sha 불일치(`--register` 안 함) |
| `chain_broken` | `verify_tail` 실패·`meta.chain_len` 불일치 |
| `head_mismatch` | `--expect-head`가 실제 머리와 다름 |

- **잘린 본문은 F021이 아니다.** 부분 HTML은 "0건·드리프트"를 만들고, 그것은 입력 무결성이 아니라 **도달 실패**다 → `F003(sub=unreachable, signal=body_truncated)` exit 13. F021의 sub는 위 4개뿐이다.
- **기록 거부**: `chain_broken`·`head_mismatch`는 run을 기록하지 않는다. `body_sha`·`contract_sha`는 기록하되 `integrity_blocked=1`.
- **테스트**: `T-LED-16..17`, `T-CHN-01..13`, `T-JDG-37`

### 7.22 규칙 요약표

| 코드 | 이름 | 잡는 것 | 기본 exit | 주요 정책 키 |
|---|---|---|---|---|
| F001 | EMPTY | 최소 건수 미달·연속 빈 결과·soft 404 | 11 | `attention.empty_streak` |
| F002 | PARTIAL | 필수 필드 결측·채움률 하락·연속 결측 | 12 | `drift.field_presence_delta` |
| F003 | BLOCKED_STATUS | 401/403/404/429/451/5xx·도달 실패 | 13 | `signals.challenge_statuses` |
| F004 | BLOCKED_MARKER | 차단 문구(계약=강, 내장=약) | 13 | `signals.min_text_for_marker` |
| F005 | LOGIN_WALL | 로그인 경로·폼 | 13 | `signals.*` |
| F006 | CAPTCHA | 캡차 스크립트·위젯·문구(전부 약) | 13 | `signals.*` |
| F007 | BOT_CHALLENGE | CF(강)·JS·Akamai·Access Denied(약) | 13 | `signals.*` |
| F008 | DRIFT_COUNT | 건수 ±30% | 14 | `drift.count_ratio` |
| F009 | DRIFT_ANCHOR | 앵커 Jaccard | 14 | `drift.anchor_jaccard` |
| F010 | DRIFT_STRUCTURE | 구조 해시·상한 초과 | 14 | `drift.min_baseline_items` |
| F011 | SUSPECT_ZERO | money의 0원·음수·센티널 | 15 | `values.zero_sentinels` |
| F012 | SUSPECT_CURRENCY | 통화 불일치·소실·추론 | 15 | — |
| F013 | SUSPECT_RANGE | 범위·급변 | 15 | `values.range_tolerance`, `values.max_price_jump_ratio` |
| F014 | SUSPECT_FROZEN | 값 동결 | 15 | `values.freeze_runs` |
| F015 | SUSPECT_DUPLICATE | 중복 항목 | 15 | `values.duplicate_ratio` |
| F016 | SUSPECT_PLACEHOLDER | 자리표시 문구 | 15 | `signals.placeholder_file` |
| F017 | STALE_DATA | 기준선 노후(다른 finding이 있을 때) | 15 | 계약 `max_age_hours`, `attention.*` |
| F018 | POLICY_ROBOTS | robots Disallow | 16 | 계약 `robots` |
| F019 | POLICY_HOST | 스킴·userinfo·SSRF·allowlist | 16 | `network.allow_private` |
| F020 | POLICY_RATE | 최소 간격·crawl-delay | 16 | `network.min_interval_s` |
| F021 | INTEGRITY | body sha·contract sha·체인 | 20 | `limits.chain_verify_tail` |

### 7.23 `detector.py` 시그니처

```python
# detector.py
def judge_signatures(raw: RawDoc, dom: Dom | None, contract: Contract,
                     signals: Signals, policy) -> tuple[list[Finding], bool]:
    """**강신호만**. 반환: (findings, blocked). blocked=True면 extract를 만들지 않는다."""

def judge_weak(raw: RawDoc, dom: Dom | None, contract: Contract, signals: Signals, policy,
               *, item_count: int, min_items: int) -> tuple[list[Finding], list[str]]:
    """**약신호**. `item_count < min_items`일 때만 finding(13), 아니면 warnings.
    반환: (findings, warnings) — warnings는 'signal_seen:login_widget' 같은 문자열."""

def judge(extract: ExtractResult | None, raw: RawDoc, contract: Contract,
          ctx: RunContext, signals: Signals, policy,
          accept: Sequence[AcceptSpec] = (), strict_values: bool = False) -> Report:
    """§5.2 고정 순서. 원장을 모른다(ctx로 받는다).

    - `extract is None`은 **강신호로 차단된 실행**이다. 서명 finding과 INTEGRITY만으로 Report를 조립한다.
    - `extract`가 있으면 `judge_weak` → F001·F002 → 드리프트 → 값 → F017 순.
    """

def check_counts(extract, contract, ctx, policy) -> list[Finding]: ...

def check_fields(extract, contract, ctx, policy) -> list[Finding]: ...

def check_drift(extract, contract, ctx, policy) -> list[Finding]: ...

def check_values(extract, contract, ctx, policy) -> list[Finding]: ...

def choose_exit(findings) -> tuple[Exit, str | None, tuple[str, ...]]: ...

def finding_id(code: str, sub_code: str, field: str | None, item_index: int | None,
               detail: str) -> str:
    """sha256(f'{code}|{sub_code}|{field or \"\"}|{item_index if item_index is not None else -1}|{detail}')[:16]"""
```

- `finding_id`가 **내용 기반**인 이유: 같은 입력이면 같은 id → 멱등 재생·`--record-once`·테스트가 쉬워진다.
- `detail`이 id에 들어가므로 **detail에 시각·PID를 쓰지 않는다**(결정성).

---

## 8. 기준선·드리프트 계산 (`detector` + `ledger`)

### 8.1 기준선 수명 (정확한 상태기계)

```
첫 check ──exit 0──► baseline 생성(set_at=now, item_count, anchor_hash, structure, stats)
          └exit≠0──► baseline 없음 (last_ok_at=null → F017 없음)

이후 check ─exit 0───────────► baseline 갱신(set_at=now, last_ok_at=now, fail=0)
          ├exit ∈ {11,12,13,14,16}─► baseline 유지, fail+1, last_ok_at 유지
          ├exit 15───────────────► baseline 유지, suspect+1 (fail은 그대로)
          └--accept로 0이 됨────► baseline 갱신(수용은 운영자의 책임이다)

baseline reset ──► 카운터 0, reset_at=now, reset_count+1, **통계는 유지**
```

- **통계는 리셋하지 않는다**: `reset_count`는 " 몇 번 기준을 다시 잡았나"의 증거이고, 통계를 지우면 동결 감지가 불가능해진다. `baseline set --rebuild`만 통계를 다시 만든다.
- `--accept`된 finding만 있던 실행은 exit 0이므로 **기준선을 갱신한다** — 수용은 "이 상태를 정상으로 인정"한다는 선언이기 때문이다(위험은 §0.9.4-4).
- **F017의 자기회복**: 기존이 오래됐어도 **성공 실행은 0**이고 기댓값을 갱신하므로, “노후 때문에 영원히 15”가 되지 않는다(D23·§7.17).

### 8.2 드리프트 3축의 계산 (정확한 식)

```python
def drift_metrics(extract: ExtractResult, base: BaselineState) -> DriftMetrics: ...
```

| 축 | 식 | 발동 | detail |
|---|---|---|---|
| 건수 | `abs(n-base.n)/max(base.n,1)` | ≥ 0.30 | `base=12 → now=4 (-66.7%)` |
| 앵커 | 교집합 크기 / 합집합 크기 | < 0.70 | `jaccard=0.31 lost=9 new=11` |
| 구조 | `structure_sha256` 비교 | 다름 | `fields.price missing 3 → 0` |

- **세 축은 동시에 발동할 수 있다.** 같은 개편이 세 코드를 내는 것은 **정상**이다(§0.9.4-3). 다만 `anchor_jaccard < 0.30`이면 F010을 생략한다(7.10).
- **기준선 없음**: 세 축 모두 `None`이고 드리프트 finding이 없다. 첫 실행은 기준선을 만드는 것이 일이다.
- **첫 실행이 실패**: 기준선이 없으므로 드리프트를 말할 수 없다. `detail`에 `"no baseline (first successful run will set it)"`를 쓴다.

### 8.3 건수 변화의 방향 해석

| 변화 | 흔한 원인 | 읽는 법 |
|---|---|---|
| −70% | 셀렉터 깨짐, 로그인/차단 | F003이 함께 있나 먼저 본다(있으면 드리프트는 결과다) |
| −30% | 판매 종료·페이지 나눔 | 정당할 수 있다. `--accept` + `baseline set` |
| +50% | 광고·추천 상품까지 잡힘 | `anchor_count`와 비교(§5.4: 3배 초과면 F010 too_many) |
| +300% | 페이지네이션 전체를 한 번에 | `max_items` 상한·`truncated_items` 확인 |

### 8.4 `history --drift` 출력 (text, 고정 포맷)

```
price-watch  baseline 2026-12-10T05:00:00Z  (14.3h ago, OK)
  items  12 → 12   (0.0%)
  anchor jaccard 1.00   (same 12)
  structure  same
  fields:
    title  12/12        price  12/12
    stock  11/12  (-1)  ← allow_missing_ratio=0.0 이므로 PARTIAL 아님(11/12)
  last run  #41  OK  2026-12-11T05:12:00Z
```

- 숫자는 **오른쪽 정렬**, 필드 폭은 18자 고정(바이트 고정 테스트 `T-CLI-14`).

### 8.5 `needs_attention` 계산 (정확한 식)

```python
needs_attention = (
    consecutive_fail >= attention.fail_streak            # 기본 3 (이번 실행 포함)
    or consecutive_suspect >= attention.suspect_streak   # 기본 5 (이번 실행 포함)
    or (last_ok_at_before_this_run is not None
        and age_hours(last_ok_at_before_this_run) > contract.max_age_hours)
)
```

- `age_hours`는 **분 단위까지** 계산하고 소수 1자리로 반올림해 리포트에 쓴다(결정성).
- **`last_ok_at`은 이번 실행이 갱신하기 전 값**을 쓴다(성공한 실행이 “노후”로 표시되면 모순이다).
- `needs_attention`은 **exit을 바꾸지 않는다**. 대시보드와 카드의 재료다.

---

## 9. robots·호스트·요율 (`policy.py`)

### 9.1 robots.txt 획득

```python
def fetch_robots(host: str, scheme: str, *, policy, allow_network: bool) -> RobotsFetch:
    """`{scheme}://{host}/robots.txt` — 리다이렉트 최대 3회(**같은 호스트만**, 홉마다 SSRF 재검증).
    - max_robots_bytes로 자르고, Content-Type은 무시(평문으로 읽는다).
    - 404/410 → allow_all=True (규칙 없음)
    - 401/403 → disallow_all=True (RFC 9309 §2.3.1.3)
    - 5xx → 1회 재시도 후 **disallow_all=True** + error='unavailable'   (RFC 9309 §2.3.1.4, D27)
    - 네트워크 오류 → 정책 `robots.on_unavailable`(`disallow` 기본) → disallow_all + error='unreachable'
    - 상한에서 잘렸으면 truncated=True — 파싱은 하되 **매치 없는 경로는 거부**(보수적)
    """
```

- robots 요청은 **대상과 같은 SSRF 봉인**을 통과한다. 호스트가 사설이면 robots도 요청하지 않고 F019.
- robots 요청은 **호스트 요율 예산에서 제외**한다(A16): robots 1회가 `min_interval`을 소모하면 첫 대상 요청이 항상 F020이 된다.
- 캐시: `fetch_robots`(host, ua) 행, `expires_at = fetched_at + robots_ttl_h`. 만료 전에는 네트워크 0.
- `--refresh-robots`가 있으면 캐시를 무시하고 다시 받는다(감사 이벤트 `kind='robots'`).

### 9.2 RFC 9309 최장 일치 파서 (직접 구현 — D10)

```python
def parse_robots(text: str, ua: str) -> RobotsRules:
    """1. 줄 단위: '#' 주석 제거, 앞뒤 공백, 빈 줄 무시. `키:`는 대소문자 무시.
    2. 'user-agent:' 그룹 시작. 그룹은 다음 user-agent 앞까지(빈 줄은 그룹을 닫지 않는다).
    3. 우리 UA에게 적용될 그룹: **product token이 UA 문자열의 부분 문자열**인 agent 중 가장 긴 것(대소문자 무시).
       동점이면 파일 순서 첫 것. 없으면 '*'. 한 그룹만 쓴다(RFC — 다른 그룹을 합치지 않는다).
    4. 'allow:' / 'disallow:' → (allow, path). **빈 값은 무시**(`Disallow:` = 아무것도 금지 안 함).
       `*`·`$` 외의 문자는 리터럴. **정규식으로 컴파일하지 않는다**(적대적 robots.txt의 ReDoS 방지).
    5. 'crawl-delay:'는 그 그룹의 값(초, 소수 허용).
    6. 경로는 비교 전 **퍼센트 인코딩**한다(비ASCII·공백 → %XX, 정책 `robots.percent_encode`).
    """

def rule_matches(pattern: str, path: str) -> int:
    """RFC 9309 매칭: '*'는 임의 열, '$'는 끝. 반환: 매칭한 **경로 접두사 길이**(0=불일치).
    알고리즘: 패턴을 '*'로 나눠 순서대로 찾는 **두 포인터**(O(n·m), 백트래킹 스택 없음).
    가장 긴 매칭이 이긴다. 길이가 같으면 **allow가 이긴다**(RFC 9309 §2.2.2)."""

def allows(rules: RobotsRules, url: str, ua: str) -> bool: ...
```

**교차 검증(정확한 규칙)**

```python
rp = urllib.robotparser.RobotFileParser()
rp.parse(text.splitlines())
rp_answer = rp.can_fetch(ua, url)
our_answer = allows(rules, url, ua)
if rp_answer != our_answer:
    warnings.append("robots_disagreement")
    if policy.robots.crosscheck == "restrictive":      # 기본(D27)
        final = rp_answer and our_answer               # 하나라도 금지면 금지
    else:                                              # "rfc"
        final = our_answer                             # 우리 판정이 정본
```

- 불일치는 **버그가 아니라 알려진 차이**다(CPython은 첫 일치, RFC는 최장 일치). 기본 `restrictive`는 **불필요한 차단을 감수하고 무단 수집을 피한다**(오탐 < 미탐). 다만 이 기본값은 CPython 쪽이 더 제한적일 때 **허용된 페이지를 막을 수 있으므로** `robots_disagreement` 경고를 운영에서 보고 `rfc`로 바꿔도 된다(감사에 근거를 남긴다).
- `doctor` D08이 4개 픽스처(`allow-all`·`disallow-price`·`longest-match`·`wildcard`)에서 두 파서를 비교하고 불일치 수를 보고한다.
- `crawl_delay`는 `rp.crawl_delay(ua)`를 **쓰지 않고** 우리 파서 값을 쓴다(첫 일치 문제와 같은 이유).

### 9.3 호스트 정책 (`host_allowed`)

```python
def host_allowed(url: str, policy, *, allow_private: bool) -> tuple[bool, str, str | None]:
    """반환: (allowed, sub_code, detail)   # 스킴·userinfo는 호출자(fetch_url)가 FS-N001로 먼저 처리
    1. 호스트가 IP 리터럴이면 직접, 아니면 getaddrinfo(AI_ADDRCONFIG)로 **모든** 주소를 판정
    2. 각 주소를 **IPv4로 풀어** 대역 표와 비교한다:
       `ipv4_mapped`→그 IPv4, `sixtofour`→안쪽 IPv4, NAT64(`64:ff9b::/96`)→마지막 32비트
    3. 하나라도 거부 대역이면 거부(→ F019 ssrf)
    4. allow_hosts가 비어 있지 않으면 호스트가 목록(정확 또는 '.suffix')에 있어야 함
    """
```

| 거부 대역 | 목록 |
|---|---|
| IPv4 사설 | `10/8`, `172.16/12`, `192.168/16` |
| 루프백 | `127/8`, `::1`, `::` |
| 링크로컬·메타데이터 | `169.254/16`(169.254.169.254 포함), `fe80::/10`, `fd00:ec2::254`, `100.100.100.200`(Alibaba) |
| CGNAT | `100.64/10` |
| IPv6 ULA | `fc00::/7` |
| 예약·멀티캐스트·문서용 | `0/8`, `192.0.2/24`, `198.51.100/24`, `203.0.113/24`, `224/4`, `240/4`, `ff00::/8` |
| IPv4-mapped·NAT64·6to4 | 위 대역으로 **풀어서** 재판정(`::ffff:127.0.0.1`, `64:ff9b::10.0.0.1`, `2002:7f00:1::`) |
| 호스트 이름 | `localhost`, `*.localhost`, `metadata.google.internal`, `metadata.azure.com`, `instance-data` |

- **대역 표를 코드에 명시한다**(R15). `ipaddress.is_private`는 버전에 따라 달라지고 `100.64/10`·NAT64를 놓친다(실측: 3.12.16에서 `100.64.0.1`.is_private=False, `64:ff9b::10.0.0.1`.is_private=False). `is_*` 술어는 **보조**로만 쓴다.
- `allow_private=true`는 **`--allow-private` + `--reason`(20자)**를 요구하고 audit에 남긴다(테스트는 정책 파일로 켠다).

### 9.4 요율 예산 (정확한 식)

```
wait_needed = max(0, min_interval_s - (now - last_fetch_at))
wait_needed = max(wait_needed, crawl_delay - (now - last_fetch_at))
if wait_needed > 0: F020 (retry_after_s=ceil(wait_needed))
```

- **기다리지 않는다.** 스케줄러가 다음 주기에 다시 부르는 것이 맞다(cron은 5분·30분 단위다).
- `crawl_delay`는 robots가 준 값과 `min_interval_s` 중 **큰 쪽**을 쓴다.

### 9.5 원장으로 강제 (프로세스 간 — A17)

```python
def touch_host(db, host, ua, at) -> None:
    """BEGIN IMMEDIATE:
       row = SELECT last_fetch_at FROM fetch_robots WHERE host=? AND ua=?
       if row and now - row.last_fetch_at < min_interval: raise RateLimited(wait)
       UPDATE fetch_robots SET last_fetch_at=? WHERE host=? AND ua=?
       COMMIT
    """
```

- `fetch_robots` 행이 없으면 먼저 robots를 받아 행을 만든다. `robots=off`여도 **행은 만든다**(요율 강제를 위해).
- `BEGIN IMMEDIATE`라 두 프로세스가 동시에 통과하지 못한다 — cron이 매번 새 프로세스여도 간격이 지켜진다.

### 9.6 시그니처 어휘 관리

- `data/signals.blocked.txt`는 섹션(`[blocked]`·`[login]`·`[captcha]`·`[challenge]`)으로 나뉘고, 한 줄에 하나, `#` 주석.
- 운영 절차: `13`이 났는데 본문이 **정상 페이지**면 → 오탐 → 어휘에서 빼고 `--accept` 없이 재실행. `11`이 났는데 본문이 **차단 페이지**면 → 미탐 → 어휘에 추가(§17.3).
- 어휘 변경은 **정책 해시를 바꾼다** → 기준선은 그대로지만 `fetch_runs.policy_sha256`이 달라져 "언제부터 다른 어휘로 판정했나"가 남는다.

---

## 10. CLI 계약 (`cli.py`)

### 10.1 전역 옵션·환경변수

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--db PATH` | `./.fetch-sentry/ledger.db` | 원장. `FS_DB` 환경변수가 있으면 그것 |
| `--root PATH` | `.` | 경로 봉인의 기준. `FS_ROOT` 환경변수 |
| `--policy FILE` | 없음 | 정책 JSON(깊은 병합) |
| `--set K=V` | 없음 | 정책 덮기(반복 가능) |
| `--json` | off | JSON 출력(`fs-cli/1`). 서브도 같은 이름을 받으나 `SUPPRESS`(A08) |
| `--no-timestamp` | off | `generated_at` 제거(결정성 테스트용) |
| `--quiet` | off | 경고·힌트 줄 제거(stdout은 유지) |
| `--verbose` | off | traceback·추출 trace |
| `--no-color` | `NO_COLOR`/`FS_NO_COLOR` | 색 제거(파이프면 자동) |
| `--allow-private` | off | SSRF 예외. `--reason` 필수 |
| `--allow-outside-root` | off | 입력·스냅샷·`--out` 경로 예외. `--reason` 필수 |
| `--allow-cp949` | off | cp949 디코딩 허용(사유 불필요 — 입력 인코딩 문제) |
| `--allow-insecure` | off | TLS 검증 끄기(테스트 전용, 경고+audit, `--reason` 필수) |
| `--allow-high-limits` | off | HARD 상한 상향(근거 audit, `--reason` 필수) |
| `--robots strict\|warn\|off` | 계약 값 | robots 정책 덮기. `off`는 `--reason` 필수 |
| `--reference-date YYYY-MM-DD` | 실행일 | 날짜 정규화·D-day 기준 |
| `--version` | — | `fetch-sentry 0.1.0 (schema 1)` 출력, exit 0 |

- 모든 경로는 `~` 확장, 상대경로는 CWD 기준, 출력은 절대경로로 정규화해 **리포트에만** 쓴다(원장에는 상대).
- **위험 플래그는 사유를 요구한다**(R36): `--allow-private`·`--allow-outside-root`·`--allow-insecure`·`--allow-high-limits`·`--robots off` → `--reason` **20자 이상**, 아니면 `FS-U007`. 사유는 `audit_events(kind='policy')`에 남는다.
- 환경변수는 `FS_DB`·`FS_ROOT`·`FS_OFFLINE`·`FS_NO_COLOR` 네 개만 읽는다(그 외는 무시하고 경고하지 않는다).

### 10.2 명령 시놉시스 (정확한 7 + version)

```
fetch-sentry init [--db PATH] [--root P] [--register NAME --contract F] [--force-register] [--json]
fetch-sentry check (--url U | --html F | --file F) --target NAME [--contract F]
                   [--expect-sha256 H] [--expect-head H] [--save-snapshot DIR]
                   [--accept CODE ...] [--reason TEXT]
                   [--record-once | --no-record | --dry-run] [--strict-values]
                   [--reference-date YYYY-MM-DD] [--format text|md|json|journal] [--out F] [--json]
fetch-sentry baseline show --target NAME [--format text|json] [--json]
fetch-sentry baseline set  --target NAME [--from-run N] [--rebuild] [--reason TEXT] [--json]
fetch-sentry baseline reset --target NAME [--reason TEXT] [--json]
fetch-sentry history --target NAME [--last N] [--drift] [--last-artifact] [--accepted]
                    [--format text|md|json] [--out F] [--json]
fetch-sentry verify-chain [--expect-head H] [--tail N] [--json]
fetch-sentry selftest [--json]
fetch-sentry doctor [--fix-chain-len] [--fix-policy-sha] [--reason TEXT] [--json]
fetch-sentry version [--json]
```

- **정확히 7개 서브커맨드**(`init`·`check`·`baseline`·`history`·`verify-chain`·`selftest`·`doctor`) + `version`. `--version` 전역 옵션도 같은 값을 낸다.
- `register`·`drift`·`open`·`stats`는 **없다**(§0.6-1). `init --register`, `history --drift`, `history --last-artifact`가 대신한다.

### 10.3 명령별 동작과 종료 코드

| 명령 | 하는 일 | exit |
|---|---|---|
| `init` | DB 생성, 기본 정책 해시·meta 7키, (선택) 계약+대상 등록, `init` 감사 이벤트 | 0 / 1 / 2 |
| `check` | §2.1 파이프라인. 판정 exit 그대로 | 0·11~16·20 / 1 / 2 |
| `baseline show` | 기준선·카운터·마지막 OK 출력 | 0 / 2 (대상 없음) / 1 |
| `baseline set` | 기준선을 **지금 상태로** 다시 잡는다(`--from-run`이면 그 run의 값으로). `--reason` 40자 필수(D30) | 0 / 1 / 2 |
| `baseline reset` | 카운터만 0으로(`reset_at`·`reset_count`) | 0 / 1 / 2 |
| `history` | 표·드리프트·아티팩트 경로. **원장 쓰기 없음** | 0 / 2 / 1 |
| `verify-chain` | 체인 재계산. `--expect-head` 대조 | 0 / **20** / 1 / 2 |
| `selftest` | S01~S12 (임시 디렉터리, 네트워크 0) | 0 / 1 |
| `doctor` | D01~D19 | 0 / 10(경고) / 20(수리 필요) / 1 |
| `version` | 버전 한 줄 | 0 |

- `doctor`의 exit은 **`0 통과 / 10 경고 / 20 실패`** 다. 이 도구의 수집 코드(11~16)와 섞이지 않는다.
- `baseline set`이 `0`이 아니라 `1`을 내는 경우: 기준선 행이 없고 `--rebuild`도 없을 때(`FS-L020`).

### 10.4 `check` 상세 (단계별 종료 코드·출력)

| 단계 | 실패 시 | exit | 출력 |
|---|---|---|---|
| 인자 검증 | `--url`+`--html` 동시 등 | 2 | stderr 한 줄 + `FS-U001` |
| 계약 로드 | 문법·스키마 | 2 | `FS-C00x` + JSON 경로 |
| 대상 조회 | 미등록 | 2 | `FS-T001` + `init --register` 힌트 |
| 네트워크 허가 | 오프라인 | 2 | `FS-N002` |
| 경로 봉인 | root 밖 | 2 | `FS-S005` + `--root` 힌트 |
| 획득·파싱 | 디코딩 불가 | 2 | `FS-S003` + `--allow-cp949` |
| 판정 | — | 0·11~16·20 | 리포트 |
| 기록 | 원장 없음(본실행) | — | 자동 init |
| 기록 | 체인 테일 손상·`--expect-head` 불일치 | 20 | `F021(chain_broken)` 또는 `F021(head_mismatch)`, 기록 안 함 |
| 출력 | `--out` 실패 | 1 | `FS-S004` + 기록됨 안내 |

- **`--dry-run`**: 기록·스냅샷 생략, `run_id=null`, `dry_run=true`. 판정은 실제와 같다(기준선 읽음). `--expect-head`는 **검사한다**.
- **`--no-record`**: 기준선·체인 읽기도 생략, 경고 `unrecorded`. `--record-once`·`--expect-head`와 동시 사용 불가(`FS-U001`).
- **`--record-once`**: 같은 `(target, body_sha, contract_sha)`가 있으면 그 run을 재생(`replayed=true`, `run_id`는 기존 값, `audit kind='replay'`).
- **`--expect-head H`**: `check`도 원장 머리를 고정한다. 불일치면 `F021(head_mismatch)` exit 20, **기록 없음**. 전체 체인을 재계산한다(`chain_verify_tail`보다 느리지만 CI 한 번이면 충분하다).
- **`--save-snapshot DIR`**: ⑫에서 저장·등기. 없으면 계약 `snapshot`이 `on-fail`·`always`일 때 정책 `snapshot.dir`을 쓴다. `--dry-run`이면 경로만 계산해 `snapshot_path`에 넣고 **쓰지 않는다**(`snapshot_planned=true`).

### 10.5 `baseline` 하위 명령의 의미

| 명령 | 기준선 행 | 통계 | 카운터 | 쓰는 때 |
|---|---|---|---|---|
| `set` | 새로 만듬/덮어씀 | 현재 실행에서 다시 계산 | 0 | 의도된 개편을 승인했을 때 |
| `set --rebuild` | 덮어씀 | **버린다** | 0 | 기준선이 오염됐다고 판단했을 때 |
| `reset` | 유지 | 유지 | 0 | 실패 카운터가 잘못 올라갔을 때 |

- `set`은 **마지막 run이 성공(0)이어야** 한다. 아니면 `FS-L021` — 실패값을 기준선으로 박는 것을 막는다.
- **예외(D30)**: `--from-run N`은 그 run의 **live finding이 수용 가능 코드(12·14·15)뿐**이면 허용한다(사유 40자 필수). 이것이 없으면 **드리프트를 승인할 길이 막힌다**(§8.3의 "의도된 개편이면 `baseline set`"과 모순). 11·13·16·20이 하나라도 있으면 `FS-L021`.
- `set`·`reset`은 `audit_events(kind='baseline')`에 `detail={from, to, reason}`을 남긴다.

### 10.6 `history` 출력 (text 고정)

```
price-watch  contract price@b71c2e0a  last 8 runs
  seq  at(Z)                 mode  http  items  exit  verdict       primary  ms    flag
   41  2026-12-11T05:12:00Z  url   200      12    0  OK            -        812
   40  2026-12-10T05:11:00Z  url   200      12   14  DRIFT         F009     790
   39  2026-12-09T05:10:00Z  url   200       4   11  EMPTY         F001     655  ATTENTION
  ...

  fail streak 2   suspect streak 0   last OK 2026-12-11T05:12:00Z (0.3h)
  baseline 12 items  set 2026-12-11T05:12:00Z
```

- 열 폭·정렬 고정(테스트 `T-CLI-14`가 바이트 비교). `at`은 **UTC**(D12)이고 `flag`는 `ATTENTION`/`SAME`/`REPLAY` 중 하나 또는 빈칸.
- `markdown`은 같은 열을 표로 낸다(`--format md`).

### 10.7 `--save-snapshot`과 `--last-artifact`의 연결

```bash
fetch-sentry check --target price-watch --url "$URL" --save-snapshot snapshots
fetch-sentry history --target price-watch --last-artifact
# snapshots/a91c3f0d8b7e4122.html
```

- `--last-artifact`는 **경로 한 줄**만 낸다(파이프·`open`에 바로 쓰게). `--json`이면 `data.artifact={path, bytes, saved_at, run}`.
- 스냅샷이 **한 번도 없었다면** exit 0 + `(none)`(`data.artifact=null`, 경고 `no_artifact`). 파일이 지워졌을 때만(`pruned_at`은 NULL인데 파일 없음) `FS-L022` exit 1 + `doctor` D10 힌트.

### 10.8 argparse 규칙

1. `--db`·`--root`·`--json`·`--quiet`는 **전역과 서브 모두** 받되, 서브의 기본은 `argparse.SUPPRESS`(A08).
2. 상호배타: `--url/--html/--file`, `--record-once/--no-record/--dry-run`, `--strict-values/--accept`(`FS-U006`).
3. `--accept`는 `action="append"`, 최대 10개.
4. `--set`은 `action="append"`, `K=V` 형식 검증.
5. 모르는 인자는 `argparse` 기본 오류(exit 2)로 두되 `prog`를 `fetch-sentry`로 고정.
6. `check`에서 `--target` 누락은 argparse가 아니라 **`FS-C001`** 로 처리(힌트를 주기 위해).
7. `--version`은 argparse `action="version"`으로 처리(서브커맨드 없이도 동작).

### 10.9 `cli.py` 시그니처

```python
# cli.py
def main(argv: Sequence[str] | None = None) -> int:
    """argparse → 디스패치 → 종료 코드. 모든 예외를 FS-코드로 변환."""

def _setup_stdio() -> None:
    """sys.stdout/stderr를 UTF-8로 reconfigure(errors='replace'). Windows 콘솔 대비."""

def _guard_network(url: str | None, *, allow_network_flag: bool) -> bool:
    """`--url`이면 True, `FS_OFFLINE=1`이면 NetworkError(FS-N002)."""

def _emit_error(err: FSError, *, as_json: bool, verbose: bool) -> int: ...
def _emit_report(report: Report, *, fmt: str, out: Path | None, json_mode: bool,
                 quiet: bool, no_timestamp: bool) -> None: ...

def render_text(report: Report, *, quiet: bool = False) -> str: ...
def render_markdown(report: Report, *, quiet: bool = False) -> str: ...
def sanitize_preview(s: str, *, limit: int = 160) -> str:
    """① C0/C1·bidi·zero-width 이스케이프 ② 개행→공백 ③ 시크릿 마스킹
    ④ `![…](…)`·`<…>` 무력화 ⑤ 160자 절단 + '…'."""

def write_atomic(path: Path, data: str | bytes, *, newline: str = "\n", mode: int = 0o600) -> None:
    """문자열이면 UTF-8로 인코딩하고 개행을 `newline`으로 정규화한다. tmp에 쓰고 os.replace(§12.9).
    부모 디렉터리 생성. `str`·`bytes` 둘 다 받는다(R42: 두 곳의 시그니처가 달랬다)."""

def cmd_check(args) -> int: ...
def cmd_init(args) -> int: ...
def cmd_baseline(args) -> int: ...
def cmd_history(args) -> int: ...
def cmd_verify_chain(args) -> int: ...
def cmd_selftest(args) -> int: ...
def cmd_doctor(args) -> int: ...
```

### 10.10 text 출력 (고정 바이트)

```
fetch-sentry  price-watch  (contract price@b71c2e0a)

  OK        12 items  (min 3)     run #41  seq 12
  method    selector 12/12
  baseline  12 items, set 2026-12-11T05:12:00Z (0.3h ago)

  findings  none
  warnings  none

  snapshot  snapshots/a91c3f0d8b7e4122.html
```

**EMPTY 예**:

```
fetch-sentry  price-watch  (contract price@b71c2e0a)

  EMPTY     0 items  (min 3)     run #42  seq 13
  why       item_count 0, anchor_count 14 — anchors matched but no required field filled

  findings  F001 BLOCK empty      min_items=3, got 0
            hint  ① selector .price 살아 있나 ② 차단 페이지인가(--save-snapshot)
  warnings  none

  next      --save-snapshot 로 본문을 열어 selector를 확인하세요
```

- 판정 배너는 `{verdict:<10}` (10자 폭). `why`는 1줄, `findings`는 최대 10건 + `… +N more`.
- 색은 TTY일 때만 (초록/빨강/노랑), `--no-color`·`NO_COLOR`·비TTY면 없다.

### 10.11 JSON 출력 계약 (`fs-cli/1`)

```json
{
  "schema": "fs-cli/1",
  "ok": false,
  "command": "check",
  "exit": 11,
  "data": {
    "target": "price-watch",
    "contract": "price@b71c2e0a",
    "verdict": "EMPTY",
    "primary_code": "F001",
    "codes": ["F001"],
    "generated_at": "2026-12-11T05:12:00Z",
    "run_id": 42,
    "seq": 13,
    "recorded": true,
    "replayed": false,
    "dry_run": false,
    "chain_head": "9f2c…",
    "needs_attention": true,
    "strict_failed": false,
    "source": {"mode": "url", "url": "https://shop.example.com/list?page=1",
               "final_url": "https://shop.example.com/list?page=1", "http_status": 200,
               "bytes": 184223, "truncated": false, "body_sha256": "3f9a…"},
    "metrics": {"item_count": 0, "anchor_count": 14, "expected_min": 3,
                "fields_required": 2, "fields_present": 0, "fields_missing": 0,
                "missing_by_field": {}, "methods": {"selector": 0},
                "truncated": false, "truncated_items": false, "truncated_fields": false,
                "truncated_findings": false,
                "count_delta_ratio": 1.0, "anchor_jaccard": 0.0,
                "structure_changed": true, "consecutive_fail": 1,
                "consecutive_suspect": 0, "last_ok_at": "2026-12-10T05:00:00Z",
                "baseline_age_hours": 24.2},
    "findings": [{"id": "8c1f2a0b3d4e5f60", "code": "F001", "exit": 11,
                  "severity": "BLOCK", "sub_code": "zero", "field": null,
                  "item_index": null, "detail": "min_items=3, got 0 (anchor_count=14)",
                  "evidence_ref": "anchor:li.product", "policy_key": "attention.empty_streak",
                  "accepted": false}],
    "warnings": [],
    "snapshot_path": "snapshots/a91c3f0d8b7e4122.html"
  }
}
```

- `ok`는 **exit == 0**이다. 11~16도 `ok=false`다.
- `data`는 **항상 같은 키 집합**을 넣는다(`null`·`[]`·`{}`). 키를 빼지 않는다(§3.6).
- `primary_code`는 OK에서 `null`(리포트)이고, **원장에는 `''`**로 쓰인다(§4.4).
- 실패(2·1)면 `data` 대신 `error`(§13.3).
- `history`·`baseline show`·`verify-chain`의 `data`는 각 명령 고유 키를 가지며, `schema`는 같다.

---

## 11. `doctor` / `selftest`

### 11.1 `doctor` D01~D19

| id | 검사 | FAIL 조건 | 출력 |
|---|---|---|---|
| D01 | 원장 열기·`integrity_check` | 열기 실패·`not ok` | `FS-L001` |
| D02 | 식별(`application_id`·`user_version`·`schema_version`) | `not_ours`·`future` | `FS-L002/L003` |
| D03 | WAL 크기 | `-wal` > 64MiB | WARN(체크포인트 권장) |
| D04 | 체인 전체 재계산 | 불일치 | FAIL + `broken_at` |
| D05 | `meta.chain_len` vs `MAX(seq)` | 다름 | FAIL(꼬리 삭제 의심) |
| D06 | `seq` 연속성 | 구멍 | WARN + 구멍 목록(최대 10) |
| D07 | 기준선 고아(가리키는 run 없음)·`last_ok_at` 미래 | 있음 | WARN/FAIL |
| D08 | robots 파서 교차 검증(픽스처 4개) | 둘 다 실패 | FAIL |
| D09 | `verdict` ↔ `exit_code` ↔ `primary_code` 정합 | 불일치 1건 이상 | FAIL |
| D10 | 스냅샷 파일·행 대조 | 행 있는데 파일 없음 | WARN + 최대 10 |
| D11 | 계약 해시 재계산 | `fetch_contracts.json`의 sha ≠ `sha256` 열 | FAIL |
| D12 | 수용 통계(`accepted / total`, 최근 200 finding) | `> accept.max_ratio` | WARN |
| D13 | 정책 해시 재계산 | `meta.policy_default_sha` ≠ 기본 정책 sha | WARN(정책 바뀜) |
| D14 | 경로 봉인(테스트용 임시 파일) | `..` 탈출 성공 | FAIL |
| D15 | robots TTL·`last_fetch_at` 미래 | 있음 | WARN |
| D16 | 시크릿 마스킹(샘플 URL 5개) | 안 지워짐 | FAIL |
| D17 | 표면 계약(`--help` 명령 7개·`--version`) | 다름 | FAIL |
| D18 | 테스트 픽스처 존재·해시 | 없음/다름 | WARN |
| D19 | **기준선 카운터 재계산**: `fetch_runs`에서 `consecutive_fail`·`consecutive_suspect`를 다시 세어 `fetch_baselines`와 비교 | 다름 (2 이상) | WARN(카운터 변조 의심 — R27) |

- `doctor`는 **읽기 전용**이다(예외: `--fix-chain-len`·`--fix-policy-sha`). 쓰기 가능한 매체에서만 `kind='doctor'` 감사 이벤트를 남기고, 쓰기 불가면 `verify_event_skipped` WARN(compaction-gate V20과 같은 이유).
- **`--fix-chain-len`**: `meta.chain_len`을 `MAX(seq)`로 **고치는 유일한 명령**이다. 남용을 막기 위해 ① `--reason` 40자 필수(FS-U007) ② 실행 전 `verify_chain` 전체를 돌려 **다른 손상이 있으면 거부** ③ `--expect-head`가 주어졌고 불일치면 **거부** ④ `detail={old,new,reason}`를 `kind='policy'` 감사로 남긴다. 이 명령은 꼬리 삭제의 증거(D05)를 지우므로, "원장 밖 머리와 대조한 뒤에만" 쓰는 운영 절차를 §RUNBOOK에 쓴다(R10).
- **`--fix-policy-sha`**: `meta.policy_default_sha`를 **현재 기본 정책의 해시로** 갱신한다(D13 경고를 수리, R30). 사유 20자 + `kind='policy'` 감사. 기본 정책을 바꿨다는 사실을 **기록하는** 것이 목적이다.

### 11.2 `selftest` S01~S12

| id | 검사 | 입력 |
|---|---|---|
| S01 | 계약 로드·해시 결정성 | 부록 C.1 두 번 로드 → 같은 sha |
| S02 | HTML 파서·셀렉터 | 내장 HTML 15줄 → 항목 2개 |
| S03 | JSON-LD `Product`+`Offer` | 내장 JSON-LD → 금액 1개 |
| S04 | 값 정규화 | `₩189,000`·`1.230`(EUR)·`12/11` |
| S05 | 차단 시그니처 | 로그인 폼·CF 챌린지 HTML |
| S06 | EMPTY 판정 | 빈 목록 → exit 11 |
| S07 | PARTIAL 판정 | 가격 없는 항목 → exit 12 |
| S08 | 기준선·드리프트 | 임시 원장에 2회 기록 → F008 |
| S09 | robots 최장 일치 | `Disallow: /p` + `Allow: /p/x` |
| S10 | 체인 append·verify | 3개 이벤트 → verify OK |
| S11 | 경로 봉인 | `../x` → FS-S005 |
| S12 | CLI 종료 코드 표 | 11·12·13·14·15·16·20 매핑 |

- `selftest`는 **임시 디렉터리**에서 돌고, 네트워크를 **절대 열지 않는다**(`FS_OFFLINE=1` 강제, `T-SEL-01`).
- 실패는 `FS-X010`(exit 1) + 어느 S가 실패했는지.

### 11.3 시그니처

```python
# doctor.py
def run_doctor(db: Path, *, root: Path, fix_chain_len: bool = False,
               fix_policy_sha: bool = False, reason: str | None = None) -> list[CheckResult]: ...
def exit_for_checks(checks: Sequence[CheckResult]) -> int: ...   # 0/10/20

# selftest.py
def run_selftest(*, root: Path) -> list[CheckResult]: ...
```

---

## 12. 보안·이식성·경계

### 12.1 위협 모델

| # | 위협 | 여기서 생기는 일 | 대응 |
|---|---|---|---|
| T1 | **수집 대상이 원장·CI를 오염**한다(상품명에 `ESC[2J`, bidi, `![x](http://…)`) | 터미널·마크다운 조작, 외부 요청 | 미리보기 새니타이즈(§12.7), 원문 미저장(D19) |
| T2 | **계약이 공격 도구**가 된다(`selector`에 `:nth-child(999999)`, 정규식 ReDoS, `../../` 경로, 사설 IP) | CI 정지·파일 시스템 탈출·사내망 접근 | 셀렉터 부분집합·ReDoS 검사·경로 봉인·SSRF 검사(§12.2~12.5) |
| T3 | **원장 변조**로 fail streak를 리셋하고 "정상"으로 보이게 한다 | 감지기가 눈이 먼다 | append-only 트리거 + 해시 체인 + `--expect-head` |
| T4 | **URL에 든 토큰**이 원장·로그로 샌다 | 자격 증명 유출 | `redact_url`(§12.8), `args_json`에도 원본 미기록 |
| T5 | **본문 폭팜**(gzip·깊이·태그·항목 수) | 메모리·CPU 고갈 | 증분 읽기·해제 상한·상한 표(§6.13) |
| T6 | **DNS 재바인딩**으로 검사 후 사설 IP로 연결 | SSRF 우회 | 모든 해석 결과 검사 + `getpeername()` 재검증(§12.2) |
| T7 | **리다이렉트로 정책 우회**(사설→외부→사설, https→http 강등) | 검사 우회 | 홉마다 재검증·강등 금지·호스트 allowlist |
| T8 | **로컬 파일 경로 탈출**(`--file ../../etc/passwd`, 심볼릭 링크) | 로컬 파일 읽기 | root 봉인·reparse point 거부·정규 파일만(§12.3) |
| T9 | **출력 디렉터리 탈출**(계약 `snapshot_dir`) | 원장 밖 쓰기 | 스냅샷 루트 봉인(§4.7) |
| T10 | **체인 손상**을 정상으로 오인 | 감사 불가 | `verify_tail` 선행 + `--expect-head` + `doctor` D04·D05 |
| T11 | **SSRF 우회**: IPv4-mapped·NAT64·6to4로 사설 IP에 닿기 / 리다이렉트 루프로 시한 소진 | 루프백·메타데이터 접근 | §9.3 대역 표 + IPv4 풀기, 홉별 재검증·루프 탐지(§12.2) |
| T12 | **robots.txt가 공격면**: 거대한 `*`/`$` 패턴으로 우리 파서 정지 | 판정 불능 | robots 패턴을 **정규식으로 컴파일하지 않는다**(§9.2) |

### 12.2 SSRF 방어 (정확한 절차)

```
1. urlparse → scheme ∈ {http, https} **아니면 FS-N001(2)** — 사용법 오류(D25)
2. username/password 있으면 FS-N001(2)
3. host 비었거나 255자 초과 → FS-N001
4. host가 allow_hosts 제한에 걸리면 F019(host_not_allowed)
5. getaddrinfo(host, port) **전부**를 대역 표로 판정(IPv4로 풀어서) → 하나라도 금지면 F019(ssrf)
6. 검증된 IP 중 첫 번째로 연결. 실패하면 **다음 검증된 IP**를 시도(시한 안에서). 검증 안 된 IP는 **시도하지 않는다**
7. 연결 후 sock.getpeername()[0]을 **다시** 검증(재바인딩 차단) — 다르면 즉시 닫고 F019(ssrf)
8. TLS면 SNI는 **원래 호스트**, 검증은 켜진 상태(check_hostname=True) — 인증서는 **호스트 이름**으로 검증된다
9. 리다이렉트면 Location을 urljoin으로 resolve하고 **1~8을 홉마다 반복**
```

**핀 연결의 구현(정확한 계약 — R13)**

```python
class _PinnedBase:
    """`self.host`는 **원래 호스트 이름**으로 둔다(Host 헤더·SNI·인증서 검증이 모두 이것을 쓴다).
    바꾸는 것은 **연결 목적지**뿐: `self._pinned_ip`."""

    _pinned_ip: str

    def _pinned_socket(self) -> socket.socket:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout,
                                        self.source_address)          # ← 여기만 IP
        try:
            if not _ip_allowed(sock.getpeername()[0]):             # 재바인딩 재검증
                raise F019SSRF(sock.getpeername()[0])
            if self._tunnel_host:                                   # 프록시는 쓰지 않는다(방어적)
                raise NetworkError("proxy tunnel not supported")
        except BaseException:
            sock.close()
            raise
        return sock


class _PinnedHTTPConnection(_PinnedBase, http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = self._pinned_socket()


class _PinnedHTTPSConnection(_PinnedBase, http.client.HTTPSConnection):
    def connect(self) -> None:
        sock = self._pinned_socket()
        try:
            self.sock = self._context.wrap_socket(                     # SNI = 원 호스트
                sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise
```

- `self._context = ssl.create_default_context()`이고 **`check_hostname=True`·`verify_mode=CERT_REQUIRED`**를 명시한다(기본값이지만 **명시**해야 테스트가 단언할 수 있다). `--allow-insecure`일 때만 풀고 `warnings+=['insecure_tls']` + audit(kind='policy').
- **`connect()`를 통째로 덮어쓰는 이유**: `HTTPSConnection.connect`를 그대로 쓰면 `server_hostname=self.host`인데, `self.host`를 IP로 바꿔야 핀이 되므로 **인증서가 IP로 검증**된다. `self.host`를 원 호스트로 두고 **소켓 목적지만** 바꾸는 것이 유일하게 안전한 형태다.
- CPython 버전 간 `connect()` 차이를 피하려고 `_create_connection`이 아니라 **`socket.create_connection`을 직접** 부른다(3.10~3.12에서 같은 계약).

| 규칙 | 이유 |
|---|---|
| IP로 연결하고 `Host` 헤더·SNI·인증서는 원래 호스트 | DNS 재바인딩 차단 + 가상 호스트 TLS |
| `check_hostname=True`·`CERT_REQUIRED` 명시(T-SEC-21이 단언) | 구현 실수로 검증이 꺼지는 것이 가장 위험 |
| 쿠키·Authorization·Referer 미전송 | 비밀 미보유(이 도구는 세션을 모른다) |
| `https → http` 강등 금지 | 토큰이 평문으로 나간다 |
| 교차 호스트 리다이렉트는 `allow_cross_host` + `max_redirect_hops_cross_host`(1) | 오픈 리다이렉트 남용 |
| `Location` ≤ `max_location_bytes`(8KiB) | 헤더 폭탄 방지 — 5MiB는 그 자체가 폭탄이었다(R14) |
| 방문 URL 집합으로 **루프 탐지** | `A→B→A`로 시한을 태우는 공격 |
| 홉 수 ≤ `max_redirects`(기본 3) | 무한 리다이렉트 |

- **`--html`·`--file` 경로는 소켓을 전혀 열지 않는다**(G17). SSRF 검사도 하지 않는다 — 네트워크를 안 쓰기 때문이다.
- robots.txt 요청도 **같은 절차**를 쓴다.

### 12.3 경로 봉인 (정확한 규칙)

```python
def is_reparse(path: Path) -> bool:
    """POSIX: os.path.islink. Windows: st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT.
    3.11 이하에서 정션은 islink()가 False이므로 반드시 이 판정을 쓴다."""

def head_is_reparse(path: Path) -> bool:
    """path의 **모든 상위 디렉터리**를 순회하며 reparse 여부를 본다(상한 64단계)."""

def sealed_path(raw: str | Path, root: Path, *, allow_outside: bool, what: str) -> Path:
    """1. NUL·제어문자 거부 → `expanduser` → `os.path.realpath(strict=False)` → `normpath`
       (`realpath`는 Windows에서 8.3·심볼릭 링크·정션을 편다 — 남는 잔여 위험은 §12.10-3)
    2. Windows: `\\?\`·`\.\` 접두 거부, UNC는 root가 UNC일 때만, `C:foo`(드라이브 상대) 거부
    3. allow_outside 아니면 root와 `commonpath` 비교(`normcase`로 대소문자 통일; 드라이브가 다르면 ValueError → 거부)
    4. 최종 요소가 reparse/디렉터리/장치/FIFO/소켓이면 거부(FS-S006/S001)
    5. Windows 예약어(CON, PRN, AUX, NUL, COM1~9, LPT1~9)·**끝점/끝공백** 거부
    6. 260자 초과: 거부하지 않고 경고 `long_path`
    7. `os.sep`·`os.altsep`가 결과 문자열에 섞이지 않았는지 확인 — 원장·스냅샷 상대경로는 **posix**만 쓴다
    """
```

| 규칙 | 값 |
|---|---|
| root 기본 | CWD — 시작 시 `realpath`한 절대경로 |
| `commonpath` 실패(다른 드라이브) | 거부(FS-S005) |
| UNC·`\\?\`·드라이브 상대 | root가 같은 종류일 때만, `\\?\`·`C:foo`는 거부 |
| 끝 점·끝 공백(Windows) | 거부 — `CON.`·`name ` 같은 우회 |
| `os.sep`·`os.altsep` | 상대경로(원장·스냅샷)에 **섞이면 거부**, `PurePosixPath`로만 만든다 |
| 대소문자 | Windows는 `os.path.normcase`로 비교 |
| 상위 순회 상한 | 64단계 |
| `--save-snapshot`·`--out` 루트 | 같은 봉인(디렉터리는 **만들 수 있다** — 쓰기 허용 경로) |
| 원장 경로 | `sealed_path`를 쓰지 않는다(사용자가 `--db`로 명시하면 그것이 의도). `:memory:`·`file:`·제어문자만 거부(§4.2) |

### 12.4 대용량·압축 폭탄

```python
def read_bounded(resp, *, wire_limit: int, body_limit: int) -> tuple[bytes, bool, int]:
    """1. Content-Encoding이 gzip/deflate면 `zlib.decompressobj(wbits)`로 **증분** 해제.
    2. **매 호출에 `max_length`를 준다**: `d.decompress(chunk, body_limit - len(out) + 1)`.
       max_length 없이 부르면 gzip 폭탄이 **한 번의 호출로** 메모리를 먹는다.
    3. 해제 결과가 body_limit을 넘으면 즉시 멈추고 truncated=True.
    4. 전송 바이트가 wire_limit을 넘으면 멈춘다(압축 폭탄은 여기서 먼저 걸린다).
    5. `Content-Length`를 믿지 않는다(거짓말한다).
    6. gzip 다중 멤버는 첫 멤버만 해제한다(`unused_data`가 남으면 경고 `gzip_multimember`).
    """
```

| 방어 | 값 |
|---|---|
| 전송 상한 | 16MiB(정책) / 64MiB(하드) |
| 해제 상한 | 8MiB / 32MiB |
| 해제 비율 경고 | 100:1 초과면 `warnings+=['high_compression_ratio']` |
| 청크 크기 | 64KiB |
| 해제 호출 상한 | `max_length` 인자로 **매 호출** 제한 |
| 전체 시간 | `timeout_s` 하나로 연결+읽기 합산(절대 시한, §6.12) |
| 잘린 본문 | `truncated=true` → `F003(unreachable, signal=body_truncated)` exit 13 |

- **잘린 본문으로 판정하지 않는다.** 부분 HTML은 "0건"이나 "드리프트"를 만들고, 그것이 가장 오해를 부르는 결과다. 그래서 `truncated`는 **차단/도달 실패**로 처리한다.

### 12.5 ReDoS·정규식 예산

| 단계 | 규칙 | 위반 시 |
|---|---|---|
| 계약 로드 | 패턴 길이 ≤ 400자 | `FS-C006` |
| 계약 로드 | 중첩 수량자 탐지(`(\.+)+`·`(\w*)*`·`([^x]+)*`·`a 또는 a` 교대 반복) — 정규식으로 **패턴을 스캔** | `FS-C006`(패턴 인용) |
| 계약 로드 | `re.compile` 실패 | `FS-C006` |
| 계약 로드 | 총 정규식 수 ≤ 64 | `FS-C006` |
| 계약 로드 | 4KiB 센티널 문자열로 **시험 실행** 50ms | `FS-C006` |
| 실행 | 패턴당 입력 슬라이스 ≤ `item_regex_bytes`/`document_regex_bytes` | 잘라서 실행 + 경고 |
| 실행 | 호출 사이 누적 예산 `regex_budget_ms`(2,000ms) | 예산 소진 후 다음 호출부터 그 필드 `absent` + `warnings+=['regex_budget']` |

- **중첩 수량자 탐지**는 완벽하지 않다. 그래서 "컴파일 시 4KiB·50ms 시험 실행"이 **실질적 마지막 방어**다.
- **정직한 한계(R26)**: Python `re`는 단일 `re.search`를 중간에 중단할 수 없다(Windows에는 `signal.alarm`도 없다). 그래서 "실행 전체 예산으로 중단"은 **호출 사이에만** 성립한다. 한 번의 재앙적 매치가 멈추지 않으면 프로세스는 끝나지 않는다 → 바깥 시한은 **호출자(cron-guard `--timeout`)의 몫**이다. 그래서 계약 정규식은 로드 시 거부하고, 운영에서는 정규식 대신 `selector`를 쓰는 것이 기본이다.
- 시간 초과는 **exit을 바꾸지 않는다**(판정은 계속하고 필드만 결측 → `F002`).
- 정규식은 `re` 모듈만 쓴다(외부 RE2 없음). 이 한계를 README에 쓴다.

### 12.6 Windows/Linux 이식성 (D12 포함)

| 항목 | 규칙 |
|---|---|
| 시각 | **UTC `...Z` 저장**(DDL GLOB이 강제), text 렌더에서만 `+09:00`(KST 고정 오프셋). `zoneinfo`를 **쓰지 않는다** — Windows tzdata 부재 |
| 개행 | 쓰기는 `newline="\n"`, 읽기는 CRLF/CR 정규화 |
| 인코딩 | stdio `reconfigure(encoding="utf-8", errors="replace")`, `PYTHONUTF8`에 의존하지 않음 |
| 경로 | `pathlib`, `os.replace`, `os.path.normcase`, `PurePosixPath`(원장 상대경로) |
| 파일 잠금 | 모든 연결 `closing()`, 실패 시 재시도 3회(10ms·50ms·200ms) |
| 8.3 단축 이름 | `os.path.realpath`가 Windows에서 펴 준다. 펴지지 않는 경우(파일 없음 + `strict=False`)는 `normcase` 비교만 하고 잔여 위험으로 남긴다(§12.10-3) |
| 읽기 전용 원장 | `Path.as_uri()`+`"?mode=ro"`(URI), 쓰기는 순수 경로(D26) |
| `--db`에 `?`·`#` | **허용**한다(쓰기는 경로, 읽기는 인코딩). `file:` 접두만 거부 |
| 정션 | `st_file_attributes` 판정 |
| 8.3 단축 이름 | 거부하지 않는다. 대소문자 비구분만 `normcase`로 다룸(잔여 위험 §12.10) |
| 콘솔 폭 | text 렌더는 **한글 2칸**으로 세지 않고 **문자 수**로 정렬(바이트 고정 테스트는 한글 없는 라벨만) |
| 런처 | `.cmd` CRLF, `-X utf8`, `py -3` 폴백 |
| 테스트 픽스처 | `tests/fixtures/`에 **CRLF 픽스처 2개**를 두고 동일 판정을 단언 |

### 12.7 출력 채널 (미리보기는 데이터다)

```python
def sanitize_preview(s: str, *, limit: int = 160) -> str:
    """① C0(0x00-0x1F)·DEL·C1(0x7F-0x9F, 특히 U+009B CSI·U+009D OSC) → \xNN
    ② bidi 제어(U+061C, U+202A-U+202E, U+2066-U+2069)·zero-width(U+200B-U+200F, U+FEFF)
       · 태그 문자(U+E0000-U+E007F) → \uXXXX
    ③ '\n'·'\r'·'\t' → 공백, NBSP → 공백
    ④ 시크릿: RE_SECRET(`sk-…`·`ghp_…`·`github_pat_…`·`AKIA…`·32자 이상 hex) → <redacted>
    ⑤ 마크다운·HTML 무력화: `![`, `](`, `<`, `>`, 백틱 → 전각/이스케이프
    ⑥ 앞 160자 + '…'(절단 시)"""
```

- 미리보기를 쓰는 곳: `findings[].detail`(이미 500자 상한)·text 렌더의 필드 예시·`history --drift`의 키 미리보기.
- **HTML 원문을 절대 그대로 출력하지 않는다**(스크린샷·공유 시 조작 위험). `--save-snapshot`의 파일 경로만 보여 준다.
- **R46 주의**: ④의 hex 규칙은 미리보기 안의 값에만 적용된다. `sha256`·`chain_head`·`finding_id` 같은 **구조화 필드는 미리보기를 거치지 않으므로** 그대로 나온다.

### 12.8 비밀·개인정보 (`redact_url`)

```python
def redact_url(url: str, params: Sequence[str]) -> str:
    """- userinfo 제거(`user:pass@` → ``)
    - 쿼리: 이름이 params(기본 token·key·sig·signature·session·password·auth·code·access_token)면
      값을 `***`로. 그 외 값은 **그대로**(판정 재현에 필요) — 단 ① `RE_SECRET`에 맞는 값
      ② 128자 초과 값은 `***`(R45: `?t=<64hex>` 같은 이름 없는 토큰).
    - 프래그먼트 제거.
    """
```

- 원장 `fetch_runs.source`·`final_url`·`args_json.url` 모두 redact된 값만.
- `--set`의 **값은 원장에 쓰지 않는다**(키만). UA에 연락처가 들어갈 수 있다.
- 추출값은 상품명·가격이다 — `value`에 512자 상한, 개인정보가 들어가는 대상(예: 주문 내역)은 **대상에서 제외**하는 것이 올바른 사용이다(README 경고).

### 12.9 원자적 쓰기

```python
def write_atomic(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """1. 부모 디렉터리 생성(exist_ok).
    2. `.<name>.tmp.<pid>.<rand>`에 쓰고 flush + os.fsync.
    3. `os.replace` (Windows·POSIX 모두 원자적).
    4. POSIX면 chmod 0o600.
    5. 실패 시 tmp 삭제 후 3회 재시도 → FS-S008.
    """
```

- `--out`·스냅샷·sidecar JSON 모두 이 함수를 쓴다.
- **같은 경로에 동시에 쓰지 않는다**(tmp 이름에 pid+rand).

### 12.10 TOCTOU·잔여 위험

1. **봉인 후 바뀌는 경로**: `sealed_path` 검사와 `open` 사이에 심볼릭 링크로 바뀔 수 있다(TOCTOU). 완전 방어는 `O_NOFOLLOW`(POSIX)뿐이고 Windows에는 없다. 잔여 위험으로 남긴다.
2. **`getpeername()` 재검증은 연결 후**다. 그 사이에 요청을 보내지 않으므로(핸드셰이크만) 정보 유출은 없지만, TLS 핸드셰이크 자체가 사설 IP에 닿는다. `--allow-private=false`가 기본인 한 허용 범위다.
3. **8.3 단축명**: 파일이 **없는** 경로에서는 `realpath`가 펴지 못해 `PROGRA~1` 같은 경로가 `commonpath`를 통과할 수 있다. Windows에서만 해당하고, 위험은 로컬 파일 읽기다.
4. **`robots` 캐시 우회**: `--refresh-robots` 없이 TTL이 지나기 전에는 허가가 바뀌어도 모른다. TTL 기본 24h.
5. **`doctor`가 원장을 열 수 없는 매체**: 읽기 전용이면 일부 검사(D05·D06)만 돈다. 그 사실을 출력에 적는다.
6. **단일 정규식 호출은 중단할 수 없다**(R26). 계약 정규식이 재앙적이면 프로세스가 끝나지 않는다 — 바깥 시한(cron-guard)이 유일한 방어다.
7. **`robots.crosscheck=restrictive`(기본)** 는 CPython 쪽 버그로 **허용된 페이지를 막을 수 있다**. 경고 `robots_disagreement`를 보고 `rfc`로 바꿀 수 있지만, 그러면 미탐 위험을 운영자가 진다.
8. **체인 머리는 원장 밖에 있어야** 의미가 있다. `--expect-head`를 CI 변수·커밋 메시지에 고정하지 않으면 원장 전체 교체를 잡지 못한다(§4.5).

---

## 13. 오류 처리

### 13.1 예외 → 종료 코드 (단일 표)

| 예외 | 코드 | exit | `--json` `error.kind` |
|---|---|---|---|
| `UsageError` | `FS-Uxxx` | 2 | `usage` |
| `TargetError` | `FS-Txxx` | 2 | `target` |
| `ContractError` | `FS-Cxxx` | 2 | `contract` |
| `PolicyError` | `FS-Pxxx` | 2 | `policy` |
| `NetworkError` | `FS-Nxxx` | 2 | `network` |
| `InputError` | `FS-S00x` | 2 | `input` |
| `StoreError` | `FS-S00x` | 1 | `store` |
| `LedgerError` | `FS-L00x` | 1 | `ledger` |
| `IntegrityError_` | `FS-L010` | **20** | `integrity` |
| `InternalError` | `FS-Xxxx` | 1 | `internal` |
| `KeyboardInterrupt` | — | 130 | — |
| 그 외 `Exception` | `FS-X001` | 1 | `internal` |

### 13.2 stderr·로그 형식

```
fetch-sentry: FS-C004 $.fields.price.currency: type=money requires currency  (line 12, col 5)
  hint: add "currency": "KRW" (see docs/PLAN.md §3.2)
```

- 첫 줄: `fetch-sentry: <code> <위치>: <메시지>`. 힌트가 있으면 두 번째 줄 `  hint: …`.
- `--verbose`면 traceback을 stderr에 더하고, `--quiet`면 힌트를 뺀다(코드·메시지는 유지).
- **비밀·URL은 여기서도 redact**한다(§12.8).
- 로그 파일을 만들지 않는다(표준 스트림만).

### 13.3 `--json` 오류에서 `data`를 넣지 않는다

```json
{"schema": "fs-cli/1", "ok": false, "command": "check", "exit": 2,
 "error": {"kind": "contract", "code": "FS-C004", "message": "type=money requires currency",
           "where": "$.fields.price.currency", "hint": "add \"currency\": \"KRW\"",
           "partial_report": null}}
```

- `error` 객체에 `kind`·`code`·`message`·`where`·`hint`를 넣고, **부분 리포트가 있으면 `error.partial_report`** 에 넣는다(최상위에 `data`를 만들지 않는다 — 성공 스키마와 섞이지 않게).
- `ok`는 항상 `false`(exit≠0).

---

## 14. 테스트 계획 (`tests/`)

### 14.1 파일·개수 (총 **441개** — v1.1 구현 감독 회귀 22건 포함, §0.9.5)

| 파일 | 개수 | 영역 |
|---|---|---|
| `test_contract.py` | 25 | 계약 스키마·기본값·셀렉터·정규식 거부·해시 결정성 |
| `test_html_parse.py` | 30 | DOM 구축·암시적 닫기·`<tbody>` 합성·제외 태그·상한·엔터티 1회 |
| `test_jsonld.py` | 26 | Product/Offer·ItemList·@graph·경로 문법·우선순위·중첩 탐색 |
| `test_meta.py` | 12 | og·product·itemprop·리프레시·charset |
| `test_table_list.py` | 19 | 표 헤더 매핑·JSON 모양·CSV 구분자·열 매핑 |
| `test_regex_fallback.py` | 13 | 그룹·플래그·다중 매치·예산·스코프 슬라이스 |
| `test_values.py` | 43 | F011~F016 판정(26) + 값 정규화(17) |
| `test_signatures.py` | 44 | 상태·차단 문구·로그인·캡차·챌린지 + **강/약 오탐 방어 6** |
| `test_judge.py` | 38 | EMPTY·PARTIAL·우선순위·수용·strict·상한·F017 회복·`--expect-head` |
| `test_baseline.py` | 27 | 기준선·드리프트 3축·동결·노후·attention·카운터 |
| `test_robots.py` | 23 | 최장 일치·캐시·요율·교차 검증·퍼센트 인코딩·잘림·리다이렉트·crawl-delay |
| `test_ledger.py` | 30 | DDL·append-only·기준선·체인 보고·동시성·값 변환 |
| `test_audit_chain.py` | 15 | 재계산·변조·꼬리 삭제·expect-head·replay·빈 테이블 |
| `test_cli.py` | 31 | 7명령·종료 코드·JSON·argparse·dry-run·출력 봉인·계약 교체·아티팩트 |
| `test_security.py` | 32 | SSRF·경로 봉인·압축 폭탄·새니타이즈·ReDoS·인코딩·포트·핀 연결·스냅샷 봉인 |
| `test_portability.py` | 18 | 개행·인코딩·경로·시각·원자적 쓰기·`.cmd` 런처 |
| `test_selftest_doctor.py` | 15 | S01~S12·D01~D19·읽기 전용·수리 명령 |

### 14.2 영역별 상세 케이스

#### `test_contract.py` (25)

| id | 입력 | 기대 |
|---|---|---|
| T-CON-01 | 최소 계약(`name`·`kind`·`fields` 1개) | 로드 성공, sha256 64hex |
| T-CON-02 | 같은 파일 2회 로드 | 같은 sha(결정성) |
| T-CON-03 | 모르는 키 `blocks_markers` | `FS-C004("$.blocks_markers")` |
| T-CON-04 | `fields` 없음 | `FS-C002` |
| T-CON-05 | `kind="html"`(오타) | `FS-C004` |
| T-CON-06 | `html-list` + `item_anchor` 없음 | `FS-C002(item_anchor)` |
| T-CON-07 | `item_anchor="li["` | `FS-C005` |
| T-CON-08 | `selector="li:nth-child(2)"` | `FS-C005` |
| T-CON-09 | `selector="li,a"` | `FS-C005`(목록 선택자 미지원) |
| T-CON-10 | `selector="a[href^=/p]"` | 통과 |
| T-CON-11 | `required=true` + `default` | `FS-C004` |
| T-CON-12 | `type=money` + `currency` 없음 | `FS-C004` |
| T-CON-13 | `min=100, max=10` | `FS-C004` |
| T-CON-14 | `extraction_order`에 `regex` 빠짐 | `FS-C004` |
| T-CON-15 | `extraction_order` 중복 | `FS-C004` |
| T-CON-16 | `allow_empty=true` + `empty_reason` 없음 | `FS-C004` |
| T-CON-17 | `regex="(\\d+)"`(그룹 없음) | 경고 `regex_no_group` |
| T-CON-18 | `regex="(a+)+$"` | `FS-C006`(ReDoS) |
| T-CON-19 | `regex` 401자 | `FS-C006` |
| T-CON-20 | 정규식 65개 | `FS-C006` |
| T-CON-21 | 계약 파일 300KiB | `FS-C007` |
| T-CON-22 | JSON 문법 오류(닫는 괄호 없음) | `FS-C003` + 줄·열 |
| T-CON-23 | `kind=html-list` + `item_path` | `FS-C004`(다른 kind 전용) |
| T-CON-24 | `allow_empty=true` + `empty_reason` 40자 | 로드 성공 |
| T-CON-25 | `pattern="(a+)+$"` | `FS-C006`(검증용 정규식도 같은 검사) |

#### `test_html_parse.py` (30)

| id | 입력 | 기대 |
|---|---|---|
| T-HTML-01 | 깨끗한 목록 3개 | nodes·text_nodes 결정론적 |
| T-HTML-02 | 닫히지 않은 `<li>` 3개 | 암시적 닫기로 형제 3개 |
| T-HTML-03 | `</td>`가 `</tr>` 전에 없음 | 행 구조 유지, 오류 없음 |
| T-HTML-04 | 같은 태그 중첩 5단계 | 깊이 5 |
| T-HTML-05 | `<br>`·`<img>` | 자식 없음(보이드) |
| T-HTML-06 | `<script>` 안 `Sorry` | 텍스트 제외 → 마커 없음 |
| T-HTML-07 | `<style>` 안 `속도` | 텍스트 제외 |
| T-HTML-08 | `<noscript>JS를 켜세요` | 텍스트 제외 |
| T-HTML-09 | `<template><li class=x>` | 앵커로 안 잡힘 |
| T-HTML-10 | `<title>가격</title>` | `dom.title="가격"` |
| T-HTML-11 | `<meta property="OG:TITLE" content="X">` | `meta["og:title"]` |
| T-HTML-12 | 속성 2번(`class=a class=b`) | 마지막 값 |
| T-HTML-13 | `disabled`(값 없음) | `attrs["disabled"]=""` |
| T-HTML-14 | `<LI CLASS="P">` | `tag="li"`, class 소문자화 안 함(값은 `P`) |
| T-HTML-15 | `&amp;` | `&` 1회 |
| T-HTML-16 | `&amp;lt;` | `&lt;`(2회 디코딩 안 함) |
| T-HTML-17 | `&#8361;` | `₩` |
| T-HTML-18 | `<!-- <li>x</li> -->` | 주석 무시 |
| T-HTML-19 | `<pre>` 안 공백 | 공백 접기(텍스트 노드) |
| T-HTML-20 | 깊이 250 | `truncated=True`, 서브트리 무시 |
| T-HTML-21 | 태그 210,000 | 파싱 중단, `truncated=True` |
| T-HTML-22 | CRLF 입력 | LF 입력과 같은 DOM(해시 같다) |
| T-HTML-23 | UTF-8 BOM | 제거 후 같은 DOM |
| T-HTML-24 | `<script>var a="&lt;script&gt;"</script>` | 마커 스캔에 안 잡힘 |
| T-HTML-25 | 2MB 텍스트 노드 | `max_text_node`에서 잘림 + 경고 |
| T-HTML-26 | 짝 없는 `</div>` | 무시(오류 없음) |
| T-HTML-27 | `<table><tr>`(tbody 생략) | 합성 `<tbody>` 아래에 tr → `table tr` 셀렉터 매치 |
| T-HTML-28 | `<p>a<p>b` · 중첩 `<ul><li>1<ul><li>2` | p 2개 형제, li는 바깥 목록 2개 유지 |
| T-HTML-29 | 1.5M자 텍스트 노드 | 1M에서 잘림 + `text_node_truncated`(본문 truncated=False) |
| T-HTML-30 | `<pre>` 안 `&lt;input type=password&gt;`(실제 요소 아님) | input 노드 없음 → F005 신호 아님 |

#### `test_jsonld.py` (24)

| id | 입력 | 기대 |
|---|---|---|
| T-JLD-01 | `Product`+`offers.price` | 금액 1개 추출 |
| T-JLD-02 | 최상위 배열 2개 Product | 레코드 2개(D1·A14) |
| T-JLD-03 | `@graph` 3노드 | 평탄화 3개 |
| T-JLD-04 | `ItemList` 5개 | `items=5` |
| T-JLD-05 | `ItemList` 원소가 `url`만 | 항목 5, 이름은 url에서 |
| T-JLD-06 | `AggregateOffer.lowPrice` | 금액 + 경고 `aggregate_offer` |
| T-JLD-07 | `price="1,230"` 문자열 | `money` 1230 |
| T-JLD-08 | `priceCurrency="KRW"` | `unit=KRW` |
| T-JLD-09 | `offers` 배열 2개 | 첫 번째 사용 |
| T-JLD-10 | `priceSpecification.price` | `jsonld_path`로 추출 |
| T-JLD-11 | `{"@value": 189000}` | 189000 |
| T-JLD-12 | `{"@id": "...#offer"}` | 문자열 `@id` |
| T-JLD-13 | 스크립트 2개 중 1개 깨짐 | 경고 + 정상 것만 사용 |
| T-JLD-14 | 주석(`//`)이 섞인 JSON-LD | 파싱 실패 경고(정규화 안 함) |
| T-JLD-15 | `type="application/ld+json; charset=utf-8"` | 인식 |
| T-JLD-16 | JSON-LD 없음 | 빈 결과, 예외 없음 |
| T-JLD-17 | `items[1].name` | 인덱스 접근 |
| T-JLD-18 | `price`(BFS 탐색) | 깊이 3 안에서 발견 |
| T-JLD-19 | `price=0` | 추출 성공 → 이후 F011 |
| T-JLD-20 | 목록 원소에 필수 필드 없음 | 항목 제외 → `item_count` 감소 |
| T-JLD-21 | JSON-LD 2 + HTML 앵커 5 | JSON-LD 2가 이김(D2) |
| T-JLD-22 | `extract.jsonld_items_priority=false` | HTML 5가 이김 |
| T-JLD-23 | `ItemList` 원소가 `{"item":{"@type":"Product",…}}` | 중첩 item에서 필드 추출 |
| T-JLD-24 | `@graph` + `ItemList` 혼합 | 항목 5, 예외 없음 |

#### `test_meta.py` (12)

| id | 입력 | 기대 |
|---|---|---|
| T-META-01 | `og:title` | `meta["og:title"]` |
| T-META-02 | `product:price:amount` | 금액 |
| T-META-03 | `og:price:amount` | 금액 |
| T-META-04 | `itemprop=price` + `content` | 금액 |
| T-META-05 | `name=description` 없음 + `og:description` | 후자 사용 |
| T-META-06 | `meta`에 `content` 없음 | 빈 문자열(텍스트 대체 안 함) |
| T-META-07 | 같은 키 2번 | 첫 번째 |
| T-META-08 | `PROPERTY="OG:TITLE"` | 소문자 키 |
| T-META-09 | `<meta http-equiv="refresh" content="0;url=/login">` | `meta["refresh"]` → F005 |
| T-META-10 | `<meta charset=cp949>` | 디코딩에 사용 |
| T-META-11 | `product:price:currency` | 통화 후보 |
| T-META-12 | `<body>` 안 `meta` | 인식(브라우저 유사) |

#### `test_table_list.py` (19)

| id | 입력 | 기대 |
|---|---|---|
| T-TBL-01 | `<thead>` 있는 표 3행 | 3항목, 헤더 매핑 |
| T-TBL-02 | 헤더 없는 표(첫 행 헤더) | `header_row` 기본 0으로 동작 |
| T-TBL-03 | `header_row=1`(제목 행 건너뜀) | 제목 행 무시 |
| T-TBL-04 | `colspan=2` 셀 | 열 밀림 경고 `colspan` |
| T-TBL-05 | `rowspan=2` | 경고 `rowspan` |
| T-TBL-06 | 빈 행(`<tr></tr>`) | 항목에서 제외 |
| T-TBL-07 | `<tbody>`에 `<th>` | 헤더로 인식 |
| T-TBL-08 | 헤더 `상품명`,`가격` | `title`,`price`로 매핑 |
| T-TBL-09 | 헤더 `비고`(필드 없음) | 경고 `unmapped_column:비고` |
| T-TBL-10 | JSON 최상위 배열 | 항목 = 원소 |
| T-TBL-11 | JSON `{"items":[...]}` | 3항목 |
| T-TBL-12 | JSON `{"data":[...]}` | 2항목 |
| T-TBL-13 | JSON 단일 객체 | 1항목 |
| T-TBL-14 | `item_path="result.list"` | 중첩 배열 |
| T-TBL-15 | CSV 헤더+3행 | 3항목 |
| T-TBL-16 | CSV `delimiter=";"` | 올바른 분리 |
| T-TBL-17 | CSV 헤더에 계약 필드 없음 | `FS-C004`(추측 안 함) |
| T-TBL-18 | CSV BOM | 헤더 첫 열 정상 |
| T-TBL-19 | `header_map={"상품명":"title"}` + 헤더 `상품명` | `title`로 매핑(동의어 사전 없음) |

#### `test_regex_fallback.py` (13)

| id | 입력 | 기대 |
|---|---|---|
| T-RX-01 | `(?P<v>[\\d,]+)\\s*원` | `189,000` 추출 |
| T-RX-02 | 그룹 없는 패턴 | 경고 `regex_no_group`, 매치 전체 |
| T-RX-03 | 매치 2개 | 첫 번째 + 경고 `regex_multi` |
| T-RX-04 | `flags="s"` | 줄바꿈 넘어 매치 |
| T-RX-05 | `flags="i"` | 대소문자 무시 |
| T-RX-06 | `\p{Hangul}`(미지원) | `FS-C006` |
| T-RX-07 | 입력이 8KiB 초과 | 슬라이스 + 경고 |
| T-RX-08 | 시간 예산 초과 | 필드 `absent` + `regex_budget` 경고 |
| T-RX-09 | named group `v` | 사용 |
| T-RX-10 | 숫자 그룹 `1` | 사용 |
| T-RX-11 | 빈 매치 | `invalid='empty'` |
| T-RX-12 | 항목 스코프 | 다른 항목 텍스트는 안 봄 |
| T-RX-13 | 문서 스코프 10KiB 텍스트 | 64KiB까지는 자르지 않음(초과 시 `regex_input_sliced`) |

#### `test_values.py` (43)

| id | 입력 | 기대 |
|---|---|---|
| T-VAL-01 | `0` + `reject_zero=true` | `F011(zero)` |
| T-VAL-02 | `무료` + `reject_zero=true` | `F011(zero)`, detail에 `무료` |
| T-VAL-03 | `-100` | `F011(negative)` |
| T-VAL-04 | `999999999` | `F011(sentinel)` |
| T-VAL-05 | `0` + `reject_zero=false` | finding 없음 |
| T-VAL-06 | 수량 0 (type=number, reject_zero=false) | finding 없음 |
| T-VAL-07 | `189,000`(통화 없음) | `F012(missing)` |
| T-VAL-08 | `$4.50`인데 계약 KRW | `F012(mismatch)` |
| T-VAL-09 | `1,230` EUR(auto) | `F012(unknown)` + unit `EUR(comma-inferred)` |
| T-VAL-10 | `USD:4.5` 필드 2개 모두 mismatch | 필드당 1건(2건) |
| T-VAL-11 | 계약 USD + `$4.50` | finding 없음 |
| T-VAL-12 | `KRW:0` + mismatch | F011만(F012 없음 — 0은 통화 문제가 아니다) |
| T-VAL-13 | min=1000, 값 980(2% 이내) | finding 없음 |
| T-VAL-14 | min=1000, 값 900 | `F013(below_min)` |
| T-VAL-15 | max=10000, 값 20000 | `F013(above_max)` |
| T-VAL-16 | 직전 OK 1000 → 지금 12000 | `F013(jump)` |
| T-VAL-17 | 직전 OK 1000 → 지금 8000(8배) | jump 없음 |
| T-VAL-18 | 직전 OK 없음 | jump 없음 |
| T-VAL-19 | 12항목 중 8개 같은 키 | `F015(duplicate_key)` |
| T-VAL-20 | 12항목 중 3개 같은 키(25%) | finding 없음 |
| T-VAL-21 | 모든 항목 필수값 동일 | `F015(identical_items)` |
| T-VAL-22 | `record_key=id` + 진짜 중복 상품 | `identical_items` 없음 |
| T-VAL-23 | text 필드 `N/A` | `F016(placeholder)` |
| T-VAL-24 | text 필드 `-` | `F016` |
| T-VAL-25 | money 필드 `가격문의` | `F002`로 이미 결측 + `F016` 1건 |
| T-VAL-26 | text `가격`(정상 상품명) | finding 없음 |
| T-VAL-27 | `₩189,000` KRW | `KRW:189000` |
| T-VAL-28 | `189,000원` | `KRW:189000` |
| T-VAL-29 | `1억 2,300만` | `KRW:123000000` |
| T-VAL-30 | `18.9만` | `KRW:189000` |
| T-VAL-31 | `1.230` KRW / `1.230` EUR | `KRW:1230` / `EUR:1.23` |
| T-VAL-32 | `1,000~2,000` | `invalid='range'` |
| T-VAL-33 | `85%` | `number:85`, unit `%` |
| T-VAL-34 | `1.2k` | `invalid='not_number'` |
| T-VAL-35 | `2026-12-11`·`2026/12/11`·`2026년 12월 11일` | 모두 `2026-12-11` |
| T-VAL-36 | `12/11` + reference 2026 | `2026-12-11`, unit `year=2026(inferred)` |
| T-VAL-37 | `D-4` + 2026-12-11 | `2026-12-07` |
| T-VAL-38 | `어제` | `invalid='relative'` |
| T-VAL-39 | `2026-02-30` | `invalid='bad_date'` |
| T-VAL-40 | `true`·`재고있음`·enum `NEW` | `boolean:true`·`true`·enum 소문자 일치 |
| T-VAL-41 | `type=number` + `-1` | `F011` 없음(money 전용) |
| T-VAL-42 | `1,23` EUR | `EUR:1.23`, unit `EUR(sep-inferred)`, `F012(inferred)` |
| T-VAL-43 | `189,000`(통화 표기 없음) KRW | unit `KRW(assumed)`, **finding 없음** |

#### `test_signatures.py` (44)

| id | 입력 | 기대 |
|---|---|---|
| T-SIG-01 | 200 정상 페이지 | finding 없음 |
| T-SIG-02 | 401 | `F003(http_401)` |
| T-SIG-03 | 403 | `F003(http_403)` |
| T-SIG-04 | 404 | `F003(http_404)` |
| T-SIG-05 | 429 | `F003(http_429)` |
| T-SIG-06 | 451 | `F003(http_451)` |
| T-SIG-07 | 503 | `F003(http_5xx)` |
| T-SIG-08 | 999(LinkedIn식) | `F003(http_unexpected)` |
| T-SIG-09 | timeout | `F003(unreachable, signal=timeout)` |
| T-SIG-10 | TLS 인증서 오류 | `F003(unreachable, signal=tls)` |
| T-SIG-11 | 본문 `unusual traffic` | `F004(marker)` |
| T-SIG-12 | 계약 마커 `재고 없음 안내` | `F004` |
| T-SIG-13 | `<script>` 안 `unusual traffic` | finding 없음 |
| T-SIG-14 | `<noscript>` 안 `Sorry` | finding 없음 |
| T-SIG-15 | 본문 10자(매우 짧음) | 마커 스캔 생략 |
| T-SIG-16 | `&amp;lt;script&amp;gt;` | 마커로 안 잡힘(A13) |
| T-SIG-17 | `UNUSUAL TRAFFIC` | 대소문자 무시 |
| T-SIG-18 | 마커 하나 | `evidence_ref="node:<idx>"` |
| T-SIG-19 | password input + `로그인` | `F005(password_input)` |
| T-SIG-20 | password input만(로그인 문구 없음) | finding 없음 |
| T-SIG-21 | `/login?next=/list`로 리다이렉트 | `F005(login_redirect)` |
| T-SIG-22 | `/login` + 항목 0 | `F005(login_path)` |
| T-SIG-23 | `/login` + 항목 12 | finding 없음 |
| T-SIG-24 | meta refresh → `/auth` | `F005(login_meta)` |
| T-SIG-25 | `/sso/saml` 경로 | `F005` |
| T-SIG-26 | `<form action="/session">` + password | `F005` |
| T-SIG-27 | recaptcha script | `F006(captcha_script)` |
| T-SIG-28 | hcaptcha script | `F006` |
| T-SIG-29 | `class="cf-turnstile"` | `F006(captcha_widget)` |
| T-SIG-30 | `로봇이 아닙니다` + 항목 0 | `F006(captcha_text)` |
| T-SIG-31 | 글 본문에 `캡차` + 항목 12 | `F006` 없음 |
| T-SIG-32 | `__cf_chl_` | `F007(cf_challenge)` |
| T-SIG-33 | `Just a moment...` | `F007(cf_challenge)` |
| T-SIG-34 | noscript만 + `JavaScript` | `F007(js_challenge)` |
| T-SIG-35 | `Reference #18.` + akamai | `F007(akamai)` |
| T-SIG-36 | `Access Denied` 500자 | `F007(access_denied)` |
| T-SIG-37 | `Access Denied` 8,000자(정상 페이지 푸터) | `F007` 없음 |
| T-SIG-38 | 403 + 항목 0 동시 | `F003`만(F001 없음) |
| T-SIG-39 | 글 본문에 "로그인 후 이용" 문구 + 항목 12 | **차단 없음**, 경고 `signal_seen` |
| T-SIG-40 | 헤더 로그인 폼(password) + 항목 12 | `F005` 없음(콘텐츠가 있으면 로그인 화면이 아니다) |
| T-SIG-41 | 문의 폼 recaptcha + 항목 12 | `F006` 없음 |
| T-SIG-42 | `<pre>` 안 `<input type=password>` + 항목 0 | `F005` 없음(예제 코드) |
| T-SIG-43 | 글 본문에 "캡자" 설명 + 항목 12 | `F006` 없음 |
| T-SIG-44 | "Access Denied" 푸터 + 항목 12 | `F007` 없음 |

#### `test_judge.py` (37)

| id | 입력 | 기대 |
|---|---|---|
| T-JDG-01 | 항목 0 | exit 11, `F001(zero)` |
| T-JDG-02 | min=3, 항목 2 | exit 11, `F001(below_min)` |
| T-JDG-03 | min=3, 항목 3 | exit 0 |
| T-JDG-04 | `allow_empty` + 항목 0 | exit 0, `empty_allowed=true` |
| T-JDG-05 | `allow_empty` + 연속 0이 3회(상한 2) | exit 11, `F001(empty_streak)` |
| T-JDG-06 | 본문 `페이지를 찾을 수 없습니다` + 0 | exit 11, `F001(soft_404)` |
| T-JDG-07 | 앵커 14, 채워진 0 | exit 11, detail에 `anchor_count=14` |
| T-JDG-08 | `max_items=5` + 항목 12 | `F010(too_many)` exit 14, `truncated_items` |
| T-JDG-09 | 12항목 중 1개 가격 결측 | exit 12, `F002(some_items)` |
| T-JDG-10 | `allow_missing_ratio=0.1` + 1/12 | exit 0 |
| T-JDG-11 | 12항목 모두 결측 | exit 12, `F002(all_items)` |
| T-JDG-12 | `invalid='range'` 1건 | 결측으로 세어 exit 12 |
| T-JDG-13 | 기준선 채움률 1.0 → 0.6 | `F002(presence_drop)` 추가 |
| T-JDG-14 | 같은 필드 3회 연속 결측 | `F002(field_streak)` 추가 |
| T-JDG-15 | optional 필드만 결측 | exit 0 |
| T-JDG-16 | 필드 2개 결측 | finding 2건, exit 12 |
| T-JDG-17 | 401 | exit 13 |
| T-JDG-18 | 연결 거부 | exit 13, `unreachable` |
| T-JDG-19 | 403 + 항목 0 | `F003`만, `F001` 없음 |
| T-JDG-20 | 200 + 로그인 폼 + 항목 0 | `F005`만, `F001` 없음 |
| T-JDG-21 | `http://127.0.0.1` | exit 16, `F019(ssrf)` |
| T-JDG-22 | allowlist 밖 호스트 | exit 16, `F019(host_not_allowed)` |
| T-JDG-23 | robots Disallow | exit 16, `F018`, `called=false` |
| T-JDG-24 | 403 + 드리프트 조건 동시 | exit 13(우선순위) |
| T-JDG-25 | 항목 0 + 0원 동시 | exit 11 |
| T-JDG-26 | body sha 불일치 + 403 | exit 20 |
| T-JDG-27 | `--accept F002` | exit 0, `codes=["F002"]`, `accepted_count=1` |
| T-JDG-28 | `--accept F014` | exit 0(동결만 있던 경우) |
| T-JDG-29 | `--accept F001` | `FS-U004` exit 2 |
| T-JDG-30 | 사유 39자 | `FS-U005` exit 2 |
| T-JDG-31 | `--strict-values` + 15 | exit 15, `strict_failed=true` |
| T-JDG-32 | finding 400건(상한 300) | `truncated_findings=true`, `counts` 실제값 |
| T-JDG-33 | 같은 입력 2회 | findings·codes·detail 완전 동일 |
| T-JDG-34 | `allow_empty` + 연속 0이 2회(상한 2) | exit 0(경계) |
| T-JDG-35 | 노후 기준선(40h) + 이번 실행 OK | exit 0, `F017` 없음(자기회복) |
| T-JDG-36 | `baseline set --from-run <DRIFT run>` | 성공(사유 40자), 11이 있으면 `FS-L021` |
| T-JDG-37 | `check --expect-head <틀린 머리>` | exit 20, `F021(head_mismatch)`, 기록 없음 |

#### `test_baseline.py` (27)

| id | 입력 | 기대 |
|---|---|---|
| T-BAS-01 | 첫 실행 exit 0 | 기준선 생성(`present=true`) |
| T-BAS-02 | 첫 실행 exit 11 | 기준선 없음, `last_ok_at=null` |
| T-BAS-03 | 실패 후 성공 | 기준선 갱신, `fail=0` |
| T-BAS-04 | 기준선 12 → 4 (−66.7%) | `F008(count)`, detail에 `-8` |
| T-BAS-05 | 기준선 12 → 20 (+66.7%) | `F008(count)` |
| T-BAS-06 | 기준선 12 → 10 (−16.7%) | `F008` 없음 |
| T-BAS-07 | 앵커 Jaccard 0.31 | `F009(anchor)` |
| T-BAS-08 | Jaccard 0.75 | `F009` 없음 |
| T-BAS-09 | `record_key=id` + 가격만 바뀜 | `F009` 없음 |
| T-BAS-10 | 가격 189000→219000 | 앵커 키 유지(mask_digits) |
| T-BAS-11 | 기준선 항목 2 | 드리프트 검사 생략 |
| T-BAS-12 | 기준선 없음 + 항목 0 | `F001`만, 드리프트 finding 없음 |
| T-BAS-13 | structure 해시 변동 | `F010(structure)` |
| T-BAS-14 | 필드 하나가 사라짐 | `F010(structure)` |
| T-BAS-15 | Jaccard 0.2 + 구조 변동 | `F009`만(F010 억제) |
| T-BAS-16 | 값만 바뀜(구조 동일) | `F010` 없음 |
| T-BAS-17 | `truncated_items=true` | `F010(too_many)` |
| T-BAS-18 | 4회 동결(expect_change) | `F014(frozen)` |
| T-BAS-19 | 4회 동결 + 기준선 distinct=1 | `F014` 없음 |
| T-BAS-20 | `expect_change=false` | `F014` 없음 |
| T-BAS-21 | `same_content` 4회 | `F014` detail에 `page unchanged` |
| T-BAS-22 | 항목 0으로 4회 | `F014` 없음(항목 필요) |
| T-BAS-23 | last OK 40h 전, max 36h | `F017(stale)` exit 15 |
| T-BAS-24 | 기준선 없음 | `F017` 없음 |
| T-BAS-25 | fail 3회 연속 | `needs_attention=true`, exit 그대로 |
| T-BAS-26 | 40h 노후 + 3회 실패 | `F017(stale)` + `F001`, exit 11 |
| T-BAS-27 | `total_runs` 감소 UPDATE | 트리거가 거부 |

#### `test_robots.py` (20)

| id | 입력 | 기대 |
|---|---|---|
| T-ROB-01 | `User-agent: *\nDisallow:` | 허용 |
| T-ROB-02 | `Disallow: /private` + `/private/x` | `F018` |
| T-ROB-03 | `Disallow: /p` + `Allow: /p/x` + `/p/x/1` | 허용(최장 일치) |
| T-ROB-04 | `Disallow: /*.json$` + `/a/b.json` | 금지 |
| T-ROB-05 | `Disallow: /a` + `/abc` | 허용(접두 일치 아님 — `/a`는 `/abc`에 매치) |
| T-ROB-06 | `User-agent: fetch-sentry` + `*` 둘 다 | 구체 그룹 사용 |
| T-ROB-07 | `User-agent: fetch-sentry/0.1` | 부분 일치로 선택 |
| T-ROB-08 | 우리 UA 그룹 없음 + `*` 있음 | `*` 사용 |
| T-ROB-09 | robots 404 | 허용 |
| T-ROB-10 | robots 403 | 전면 금지(`disallow_all`) |
| T-ROB-11 | robots 503 2회 | 1회 재시도 후 허용 + `robots_unavailable` |
| T-ROB-12 | `Crawl-delay: 10` + 3초 경과 | `F020(crawl_delay)`, `retry_after_s=7` |
| T-ROB-13 | `min_interval_s=2` + 1초 경과 | `F020(min_interval)` |
| T-ROB-14 | `min_interval` 경과 | 통과 |
| T-ROB-15 | TTL 24h 내 재실행 | robots 재요청 없음(원장 1행) |
| T-ROB-16 | `robotparser`와 불일치 픽스처 | `robots_disagreement` + 기본 `restrictive` 채택 |
| T-ROB-17 | `Disallow: /한글` + `/한글/x` | 퍼센트 인코딩 비교로 금지 |
| T-ROB-18 | `Disallow: /*a*a*a*a*a*a*a*a*a*b` | 100ms 안에 판정(정규식 미사용) |
| T-ROB-19 | 600KiB robots(잘림) + 매치 없는 경로 | 거부 + `robots_truncated` |
| T-ROB-20 | 불일치 + `robots.crosscheck=rfc` | 우리 판정(허용) 채택 |

#### `test_ledger.py` (30)

| id | 입력 | 기대 |
|---|---|---|
| T-LED-01 | `init` | 10표·3뷰·트리거 생성 |
| T-LED-02 | `init` 2회 | `created=false`, 오류 없음 |
| T-LED-03 | 존재하지 않는 파일 `identify` | `missing` |
| T-LED-04 | 다른 도구 DB(응용ID 다름) | `not_ours` → `FS-L002` |
| T-LED-05 | `user_version=99` | `future` → `FS-L003` |
| T-LED-06 | `record_run` 정상 | run+extracts+findings+audit 1트랜잭션 |
| T-LED-07 | 2회 기록 | `seq` 1→2 |
| T-LED-08 | 같은 seq 강제 삽입 | `UNIQUE` 거부 → `FS-L012` |
| T-LED-09 | 감사 이벤트가 run보다 먼저 | FK 오류(순서 계약) |
| T-LED-10 | finding 삽입 중 예외 | 전부 롤백(고아 run 없음) |
| T-LED-11 | `UPDATE fetch_runs` | `ABORT` |
| T-LED-12 | `DELETE fetch_findings` | `ABORT` |
| T-LED-13 | `accepted=1` + `F001` | `CHECK` 거부(D9) |
| T-LED-14 | 기준선 upsert 2회 | 1행, `set_at` 갱신 |
| T-LED-15 | `DELETE fetch_baselines` | `ABORT` |
| T-LED-16 | 체인 테일 변조 후 `check` | `F021(chain_broken)`, 기록 거부 |
| T-LED-17 | `meta.chain_len` 1 크게 | 기록 거부 |
| T-LED-18 | 같은 입력 `find_run_by_input` | 기존 run_id |
| T-LED-19 | `recent_runs(3)` | 값이 field→item_key로 접혀 있음 |
| T-LED-20 | `load_report(run)` | findings·metrics 복원 |
| T-LED-21 | `--db ":memory:"` | `FS-S002` |
| T-LED-22 | `INSERT meta('x')` | `ABORT` |
| T-LED-23 | `UPDATE fetch_targets SET name=...` | `ABORT` |
| T-LED-24 | 두 스레드 동시 `record_run` | 둘 다 기록(seq 1·2) 또는 하나 `FS-L012`(교착 없음) |
| T-LED-25 | exit 0 run 기록 | `primary_code=''`, 예외 없음(R01) |
| T-LED-26 | `started_at='…+09:00'` 삽입 | CHECK 거부(R24) |
| T-LED-27 | `count_delta_ratio=1999` | 허용(R25) |
| T-LED-28 | `code='F0199'` | CHECK 거부(R29) |
| T-LED-29 | `UPDATE fetch_snapshots SET content_type=…` | ABORT(R28) |
| T-LED-30 | `last_ok_run_id=999999` | FK 거부(R27) |

#### `test_audit_chain.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-CHN-01 | 이벤트 3개 | `verify_chain ok`, head 반환 |
| T-CHN-02 | `entry_hash` 1바이트 변조 | `broken_at` |
| T-CHN-03 | `prev_hash` 변조 | `broken_at` |
| T-CHN-04 | 마지막 행 삭제 | `chain_len` 불일치 → `head_mismatch` |
| T-CHN-05 | 중간 행 삭제 | `seq` 구멍 → broken |
| T-CHN-06 | `--expect-head` 일치 | exit 0 |
| T-CHN-07 | `--expect-head` 불일치 | exit 20 |
| T-CHN-08 | 빈 체인 | ok, head=`"0"*64` |
| T-CHN-09 | `detail` 키 순서 다른 두 dict | 같은 `detail_sha256` |
| T-CHN-10 | 같은 `(seq,kind,run,subject)` 2회 | `event_id` UNIQUE 거부 |
| T-CHN-11 | 100개 중 tail=5 검증 | 5개만 재계산(시간 상한) |
| T-CHN-12 | 읽기 전용 매체 `verify-chain` | `verify_event_skipped` 경고, exit 유지 |
| T-CHN-13 | `check --expect-head` 일치/불일치 | 0 / 20(`head_mismatch`) |
| T-CHN-14 | `--record-once` 재생 | `kind='replay'` 감사 1건, run 증가 없음 |

#### `test_cli.py` (25)

| id | 입력 | 기대 |
|---|---|---|
| T-CLI-01 | `--version` | `fetch-sentry 0.1.0 (schema 1)`, exit 0 |
| T-CLI-02 | `version` | 같은 출력(JSON이면 `data.version`) |
| T-CLI-03 | `init` (빈 디렉터리) | DB 생성, exit 0 |
| T-CLI-04 | `init --register p --contract c.json` | 대상 1행 |
| T-CLI-05 | `check` + `--target` 누락 | `FS-C001` exit 2 |
| T-CLI-06 | `--url` + `--html` | `FS-U001` exit 2 |
| T-CLI-07 | 전역 `--db A` + 서브 `--db` 없음 | A 사용 |
| T-CLI-08 | `--json` 성공 | `fs-cli/1` 키 집합 일치 |
| T-CLI-09 | `--no-timestamp` | `generated_at` 키 없음 |
| T-CLI-10 | 전역 `--db A` + 서브 `--db B` | B 사용(서브가 이긴다) |
| T-CLI-11 | EMPTY 픽스처 | exit 11 |
| T-CLI-12 | BLOCKED 픽스처 | exit 13 |
| T-CLI-13 | DRIFT 픽스처 | exit 14 |
| T-CLI-14 | `history` text | 바이트 고정(정렬·폭) |
| T-CLI-15 | `history --json` | `data.runs` 배열 |
| T-CLI-16 | `history --last-artifact` | 경로 한 줄 |
| T-CLI-17 | `baseline show/set/reset` | 상태 전이 |
| T-CLI-18 | 8개 exit→verdict 매핑 | 모든 코드 일치 |
| T-CLI-19 | `--dry-run` + 원장 없음 | DB 파일 생기지 않음 |
| T-CLI-20 | `--no-record` | 기록 0행, `unrecorded` 경고 |
| T-CLI-21 | `doctor` 경고/실패 | exit 10 / 20 |
| T-CLI-22 | `FS_OFFLINE=1` + `--url` | `FS-N002` exit 2 |
| T-CLI-23 | `--out ../x.json` | `FS-S010` exit 2 |
| T-CLI-24 | 빈 디렉터리 `verify-chain` | exit 0, `present=false`, 경고 |
| T-CLI-25 | 스냅샷 0건 `history --last-artifact` | exit 0, `(none)` / `artifact=null` |

#### `test_security.py` (26)

| id | 입력 | 기대 |
|---|---|---|
| T-SEC-01 | `policy.py`에 `socket` import | 없음(정적 검사) |
| T-SEC-02 | `--url file:///etc/passwd` | `FS-N001` exit 2(D25) |
| T-SEC-03 | `http://user:pass@host/` | `FS-N001` exit 2 |
| T-SEC-04 | `http://127.0.0.1/` | `F019(ssrf)` |
| T-SEC-05 | `http://10.0.0.5/` | `F019(ssrf)` |
| T-SEC-06 | `http://169.254.169.254/latest/` | `F019(ssrf)` |
| T-SEC-07 | `http://metadata.google.internal/` | `F019(ssrf)` |
| T-SEC-08 | `--save-snapshot ../../tmp` | `FS-S009` |
| T-SEC-09 | `--html ../secret.html` | `FS-S005` |
| T-SEC-10 | 심볼릭 링크 입력 | `FS-S006` |
| T-SEC-11 | FIFO 입력 | `FS-S006` |
| T-SEC-12 | gzip 폭탄 1KB→100MB | 증분 해제 중단, `truncated` |
| T-SEC-13 | 20MB 본문 | 8MB에서 중단, `truncated` |
| T-SEC-14 | 상품명에 `\x1b[2J` | `\\x1b[2J`로 이스케이프 |
| T-SEC-15 | 상품명에 `ghp_AAAA…` | `<redacted>` |
| T-SEC-16 | 상품명에 U+202E | `\\u202e` |
| T-SEC-17 | `--db "file:x.db"` | `FS-S002`(URI 접두 거부) |
| T-SEC-18 | `--db "a?mode=rw"` | 문자 그대로의 파일명으로 열린다(URI 주입 없음) |
| T-SEC-19 | 계약 `regex="(a+)+$"` | `FS-C006` |
| T-SEC-20 | 깊이 10,000 HTML | 깊이 상한에서 중단(메모리 폭주 없음) |
| T-SEC-21 | HTTPS 핀 연결 | `check_hostname=True`·`CERT_REQUIRED` 단언 |
| T-SEC-22 | 공인 URL → 사설로 리다이렉트 | 두 번째 홉에서 `F019(ssrf)` |
| T-SEC-23 | `http://[::ffff:127.0.0.1]/` | `F019(ssrf)`(IPv4 풀기) |
| T-SEC-24 | `/a`→`/b`→`/a` 리다이렉트 루프 | `F003(http_unexpected, signal=redirect_loop)` |
| T-SEC-25 | `Location` 9KiB | 리다이렉트 거부(8KiB 상한) |
| T-SEC-26 | 적대적 robots 패턴 | ReDoS 없음(1초 이내) |

#### `test_portability.py` (16)

| id | 입력 | 기대 |
|---|---|---|
| T-PORT-01 | CRLF 픽스처 | LF와 같은 판정 |
| T-PORT-02 | UTF-8 BOM 픽스처 | 같음 |
| T-PORT-03 | cp949 바이트 | `FS-S003`(기본) |
| T-PORT-04 | cp949 + `--allow-cp949` | 판정 + `cp949` 경고 |
| T-PORT-05 | 한글 파일명 픽스처 | 정상 로드 |
| T-PORT-06 | 공백 포함 경로 | 정상 |
| T-PORT-07 | `--json` 한글 | 이스케이프 안 됨(`ensure_ascii=False`) |
| T-PORT-08 | `--out` 파일 | 모든 개행이 `\n` |
| T-PORT-09 | Windows 예약 이름(`CON`) | `FS-S005` |
| T-PORT-10 | `os.replace` 교체 | 기존 파일이 원자적으로 바뀜 |
| T-PORT-11 | 240자 경로 | 경고만, 오류 없음 |
| T-PORT-12 | 대소문자만 다른 root 경로 | Windows에서 통과 |
| T-PORT-13 | 다른 드라이브(`C:`→`D:`) | `FS-S005` |
| T-PORT-14 | 시각 표시 | 원장은 `Z`, text는 `+09:00` |
| T-PORT-15 | Windows 구성요소 `name.`·`name ` | `FS-S005` |
| T-PORT-16 | UNC·`\\?\` 접두(로컬 root) | `FS-S005` |

#### `test_selftest_doctor.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-SEL-01 | `selftest` | 네트워크 호출 0(가로채기 단언) |
| T-SEL-02 | `selftest` | S01~S12 전부 통과 |
| T-SEL-03 | 새 원장 `doctor` | exit 0 |
| T-SEL-04 | 손상 원장 `doctor` | exit 20, D01 FAIL |
| T-SEL-05 | 체인 변조 `doctor` | exit 20, D04 FAIL |
| T-SEL-06 | verdict/exit 불일치 | exit 20, D09 FAIL |
| T-SEL-07 | seq 구멍 | exit 10, D06 WARN |
| T-SEL-08 | 수용률 0.7 | exit 10, D12 WARN |
| T-SEL-09 | robots 교차 검증 | D08 통과 |
| T-SEL-10 | 읽기 전용 원장 | D05·D06만, `verify_event_skipped` |
| T-SEL-11 | `--fix-chain-len` | `chain_len` 수정 + audit |
| T-SEL-12 | `doctor` exit 표 | 0/10/20 세 값만 |
| T-SEL-13 | baseline 카운터 3→1 인위 변조 | D19 WARN, exit 10 |
| T-SEL-14 | `--fix-policy-sha` | `meta` 갱신 + `kind='policy'` 감사 |

### 14.3 픽스처 규약

1. **모든 픽스처는 정적 파일**이다. 테스트 중 HTML을 조립해도 `support.build_html()`을 쓴다(파일에 같은 내용을 남기려면 `tests/fixtures/`에 커밋).
2. **네트워크 0**: `tests/support.py`가 `socket.socket`을 monkeypatch해 **연결 시도가 있으면 테스트 실패**로 만든다(`T-SEL-01`과 같은 장치). `--url` 테스트는 `fetch_url`을 fake transport로 대체한다(§14.3-3).
3. **fake transport**: `extractor.FETCH_TRANSPORT`(모듈 전역, 기본 `_http_transport`)를 테스트가 교체해 `RawDoc`을 돌려준다. `--url` 경로의 판정·SSRF 검사는 실제 코드로 돌고, **소켓만** 대체된다.
4. **원장 픽스처**: 각 테스트는 `temp_dir()` 안의 새 DB를 쓴다. 공유 DB를 쓰지 않는다(순서 의존 금지).
5. **시각**: `support.fixed_now()`가 `2026-12-11T05:12:00Z`를 준다. 테스트는 실제 시각을 읽지 않는다.
6. **크기**: 픽스처 파일은 각 64KiB 이하(테스트 저장소 부피). 대용량 상한 테스트는 `support.repeat_to(n)`으로 메모리에서 만든다.
7. **바이트 고정**: `T-CLI-14`·`T-PORT-08`은 **바이트 비교**이므로 픽스처 경로를 상대경로로 고정하고 `newline="\n"`을 지킨다.

### 14.4 실행

```bash
cd fetch-sentry
python -m unittest discover -s tests -v          # 419개
python -m fetch_sentry selftest                 # S01~S12, 네트워크 0
python -m fetch_sentry doctor                    # D01~D19
```

- CI는 `ubuntu-latest`와 `windows-latest`, Python 3.12 하나(루트 규약). `working-directory: fetch-sentry`.
- **unittest만** 쓴다(pytest 없음). `tests/__init__.py`가 있어 `discover -s tests`가 동작한다.
- 전체 실행 목표 **≤ 20초**(fixture 기반, 네트워크 0).

---

## 15. 구현 순서 (PR 4개, 순차)

| PR | 범위 | 테스트 | 완료 조건 |
|---|---|---|---|
| **PR-1** | `models`, `policy`(계약·정책·셀렉터 검사), `cli` 뼈대(`--version`·`init`) | T-CON 25, T-CLI 01~04·07~10·18 | 계약 로드·해시·오류 코드가 돌고, `init`이 원장을 만든다 |
| **PR-2** | `extractor`(DOM·셀렉터·JSON-LD·meta·표·CSV·값 정규화·앵커) | T-HTML 30, T-JLD 24, T-META 12, T-TBL 19, T-RX 13, T-VAL 27~43 | “페이지 → `ExtractResult`”가 결정론적으로 나온다 |
| **PR-3** | `detector`(F001~F021), `ledger`(DDL·기록·기준선·체인) | T-VAL 01~26, T-SIG 44, T-JDG 37, T-BAS 27, T-LED 30, T-CHN 14 | `check`가 11~16·20을 정확히 내고 원장에 남는다 |
| **PR-4** | `extractor.fetch_url`·robots·SSRF·스냅샷, `cli` 나머지, `selftest`, `doctor`, README | T-ROB 20, T-SEC 26, T-PORT 16, T-SEL 14, T-CLI 나머지 | 축①·축②·축③이 연결되고 `cron-guard wrap`으로 돌아간다 |

- PR마다 **이전 PR의 테스트가 모두 green**이어야 머지한다(순차 구현 규칙).
- PR-4의 네트워크 경로는 **fake transport**로 테스트하고, 마지막에 수동으로 공개 페이지 1개를 `--url`로 확인한다(§17.3).

## 16. 수용 기준 (Definition of Done)

1. `python -m unittest discover -s tests`가 **441개 전부 통과**(네트워크 0, 20초 이내, `FS_OFFLINE=1`에서도 동일).
2. `selftest` S01~S12 통과, `doctor`가 새 원장에서 exit 0.
3. `check --html`이 다음을 **각각 다른 exit**으로 낸다: 0, 11, 12, 13, 14, 15, 16, 20(픽스처).
4. `check --url`이 사설 IP·`localhost`·메타데이터를 **16**으로 거부하고, 소켓을 열지 않는다(T-SEC-06).
5. robots `Disallow`에서 **요청하지 않고** `called=false`가 audit에 남는다(T-ROB-02).
6. 기준선이 **OK에서만** 갱신되고, 실패 3회 연속이면 `needs_attention=true`(T-BAS-02·T-BAS-25).
7. `--save-snapshot`이 내용 주소 파일을 쓰고, `history --last-artifact`가 그 경로를 낸다(T-CLI-16).
8. 같은 입력을 두 번 넣으면 `findings`·`codes`·`detail`이 **바이트 단위로 같다**(T-JDG-33).
9. 원장의 7표가 `UPDATE`/`DELETE`를 거부하고(트리거), `verify-chain`이 변조를 20으로 잡는다(T-LED-11·T-CHN-02).
10. Windows에서 16개 이식성 테스트가 통과한다(`\n` 쓰기·UTC·정션·예약 이름·끝점·UNC).
11. README의 “알려진 한계” **13항목**이 실제 코드 한계와 일치한다(JS·로그인·적응형 셀렉터 없음, 금액 로케일, 표 헤더, 드리프트 임계 미캘리브레이션, 체인은 서명 아님, 문구 스캔 창, 정규식 중단 불가, robots 교차 검증 기본값).
12. `docs/ARCHITECTURE.md`·`docs/RUNBOOK.md`가 **구현 후** 작성되면 이 문서의 §번호를 참조한다.

## 17. 한계·후속

### 17.1 한계 (README에 그대로 적는다)

1. **JS를 실행하지 않는다.** SPA·무한 스크롤·클라이언트 렌더 페이지는 `--html`로 받은 시점의 HTML만 본다.
2. **로그인 뒤 페이지는 수집하지 않는다.** 쿠키를 쓰지 않는다. 세션 HTML을 `--html`로 넣는 것이 올바른 사용이다.
3. **적응형 셀렉터가 없다.** 개편되면 0건·드리프트로 **시끄럽게** 실패한다(설계 목표).
4. **차단 시그니처는 목록이다.** 새 챌린지 문구는 미탐으로 0건이 되고, 본문을 열어 어휘를 추가해야 한다.
5. **JSON-LD는 부분 지원**이다(`Product`·`Offer`·`ItemList`·`@graph`). 그 밖의 스키마는 `jsonld_path`로 명시해야 한다.
6. **금액 로케일은 모호할 수 있다.** `1,230`↔`1.230`은 계약의 `currency`·`decimal_style`로 좁혀야 하고, `auto` 추론은 `unit`에 기록된다.
7. **표 헤더 매핑은 휴리스틱**이다. `colspan`/`rowspan`·중복 헤더는 열이 밀린다.
8. **드리프트 임계(±30%·0.70)는 캘리브레이션 전 값**이다.
9. **체인은 서명이 아니다.** `--expect-head`를 원장 밖에 고정해야 교체를 잡는다.
10. **MIME·charset을 신뢰하지 않지만, 그것이 항상 옳다는 보장은 없다.** 잘못된 charset은 `FS-S003`으로 막고, 추측 디코딩은 `--allow-cp949`만 허용한다.
11. **차단 문구 스캔은 앞 `limits.max_ngram_chars`(200k자)까지만 본다.** 아주 긴 페이지 끝의 차단 문구는 `13`이 아니라 `11`로 나타난다.
12. **계약 정규식 하나가 재앙적이면 프로세스가 끝나지 않는다.** `re`는 단일 호출을 중단할 수 없어 바깥 시한(cron-guard `--timeout`)이 유일한 방어다(§12.5).
13. **robots 교차 검증의 기본(`restrictive`)은 CPython 쪽 버그로 허용된 페이지를 막을 수 있다.** `robots_disagreement` 경고가 보이면 `robots.crosscheck=rfc`로 바꾸고 근거를 감사에 남긴다(§9.2).

### 17.2 후속 후보 (이번 범위 아님)

- **`--diff-prev`**: 직전 run의 추출값과 필드별 diff를 리포트에 넣기(가격 변동 알림).
- **`--watch`**: 상주 프로세스로 주기 실행(지금은 cron-guard가 그 역할).
- **PDF/Excel 입력**: `kind=pdf|xlsx`는 표준 라이브러리로 불가.
- **다중 URL 대상**(여러 페이지를 한 계약으로): 지금은 대상 하나 = URL 하나.
- **`fetch-sentry dns-cache`**: DNS 해석 캐시로 요청 지연 감소.
- **시그니처 기여 형식**(`--explain-signature`): 왜 `13`이 난 것인지 신호 목록을 더 자세히.

### 17.3 캘리브레이션 계획 (구현 직후)

1. **공개 HTML 2개**(예: 공개 상품 목록, 공개 표)에 `check --url --save-snapshot`을 2주 돌린다.
2. 2주 뒤 `history --drift`와 `doctor` D12로: ① `drift.count_ratio`를 실제 변동 분포의 p95로 ② `anchor_jaccard`를 변동 없는 날의 최솟값 − 0.05로 ③ `freeze_runs`를 값이 실제로 바뀐 간격으로 조정한다.
3. **오탐률 측정**: `13` 중 본문이 정상인 비율(시그니처 오탐), `15` 중 사람이 "정상"이라 판단한 비율(값 규칙 오탐). 전자가 10%를 넘으면 시그니처에서 해당 어휘를 뺀다(기본 시그니처는 **보수적으로 넓게** 두고, 오탐이 나면 빼는 방향).
4. **미탐률 측정**: `11` 중 본문이 차단 페이지였던 비율. 그 본문에서 새 마커를 뽑아 `signals.blocked.txt`에 추가한다.
5. 결과를 `fetch-sentry/evals/calibration.md`에 수치·픽스처 해시와 함께 남긴다(이 도구의 첫 실측).

---

## 부록 A. 루트 CI 패치 (구현 시 적용)

### A.1 도구 목록(TOOLS)

`.github/workflows/ci.yml`의 `TOOLS = [...]`에 한 줄을 더한다.

```python
TOOLS = [
    "cron-guard",
    # … 기존 13개 …
    "hobble-audit",
    "fetch-sentry",        # ← 추가
]
```

### A.2 Selftest / doctor case

기존 `case "$tool" in` 분기에 한 줄:

```bash
    fetch-sentry)
      python -m fetch_sentry selftest
      python -m fetch_sentry doctor
      ;;
```

- 네트워크가 없어도 돈다(selftest·doctor 모두 fixture만 사용).
- `init`은 selftest가 임시 디렉터리에서 하므로 워크플로에 넣지 않는다(저장소에 `.fetch-sentry/`를 남기지 않기 위해).

### A.3 루트 README 표 · 설명 문단

표에 행 하나:

```markdown
| [`fetch-sentry/`](fetch-sentry/README.md) | 수집 결과가 "0건 성공"으로 끝나는 것을 **계약 위반**으로 판정 — EMPTY·PARTIAL·BLOCKED_PAGE·DRIFT·SUSPECT·POLICY 6종 종료 코드 · 기준선 대비 건수·앵커·구조 드리프트 · robots 준수 · SQLite WAL + 해시 체인 | `python -m unittest discover -s tests` (419) |
```

설명 문단에 추가:

> `fetch-sentry`만 **종료 코드가 11~16·20**입니다. 11~16은 “돌았지만 내용이 틀렸다”, 20은 “판정의 전제가 깨졌다”(원장·입력 무결성)입니다. `cron-guard wrap`으로 감싸면 0이 아닌 모든 값이 실패로 기록됩니다.

### A.4 정합성 점검

- 루트 `README.md`의 “13개 도구” 문구를 **14개**로 바꿔야 한다(A.3을 넣으면 자연히 바뀐다 — grep `13개`로 확인).
- `docs/WINDOWS.md`에 fetch-sentry 항목 3개(UTC 저장·정션 판정·`.cmd` 런처)를 추가한다.

---

## 부록 B. `fetch_sentry/data/policy.default.json` (전문)

```json
{
  "schema": "fs-policy/1",
  "version": 1,
  "network": {
    "timeout_s": 10.0,
    "connect_timeout_s": 5.0,
    "max_redirects": 3,
    "allow_private": false,
    "allow_hosts": [],
    "user_agent": "fetch-sentry/0.1 (+contract-check; contact: unset)",
    "min_interval_s": 2.0,
    "robots_ttl_h": 24,
    "robots_timeout_s": 5.0,
    "max_robots_bytes": 512000,
    "verify_tls": true,
    "max_location_bytes": 8192,
    "max_redirect_hops_cross_host": 1
  },
  "limits": {
    "max_bytes": 8388608,
    "max_wire_bytes": 16777216,
    "max_tags": 200000,
    "max_depth": 200,
    "max_items": 1000,
    "max_field_bytes": 512,
    "max_ngram_chars": 200000,
    "max_findings": 300,
    "max_text_node": 1000000,
    "chain_verify_tail": 50,
    "regex_budget_ms": 2000,
    "max_regex_count": 64,
    "max_regex_len": 400
  },
  "attention": {
    "fail_streak": 3,
    "suspect_streak": 5,
    "empty_streak": 2
  },
  "drift": {
    "count_ratio": 0.30,
    "anchor_jaccard": 0.70,
    "min_baseline_items": 3,
    "field_presence_delta": 0.25
  },
  "values": {
    "freeze_runs": 4,
    "min_distinct_for_freeze": 2,
    "range_tolerance": 0.02,
    "zero_sentinels": [-1, 999999999, 9999999],
    "max_price_jump_ratio": 10.0,
    "duplicate_ratio": 0.5
  },
  "extract": {
    "jsonld_items_priority": true,
    "document_regex_bytes": 65536,
    "item_regex_bytes": 4096
  },
  "signals": {
    "blocked_file": "signals.blocked.txt",
    "placeholder_file": "signals.placeholder.txt",
    "min_text_for_marker": 20,
    "challenge_statuses": [401, 403, 404, 429, 451, 503, 999]
  },
  "robots": {
    "crosscheck": "restrictive",
    "on_unavailable": "disallow",
    "percent_encode": true
  },
  "terms": {
    "reference_year": null
  },
  "accept": {
    "max_ratio": 0.50
  },
  "snapshot": {
    "keep_last": 20,
    "max_total_mb": 200,
    "dir": "./.fetch-sentry/snapshots"
  },
  "security": {
    "redact_params": ["token", "key", "sig", "signature", "session",
                      "password", "auth", "code", "access_token"],
    "redact_values": true
  },
  "severity": {
    "strict_values": false,
    "policy_warn_is_exit16": true
  }
}
```

> **모든 값은 데이터다.** 기본값을 코드에 상수로 다시 쓰지 않는다(코드 상수는 파일이 없을 때의 **폴백**뿐이고, 테스트 `T-POL-02`가 정책이 코드를 이기는지 단언한다).

---

## 부록 C. 계약·시그니처·정규식 정본

### C.1 `data/contracts/example-price.json` (전문)

```json
{
  "name": "price-watch",
  "kind": "html-list",
  "min_items": 3,
  "max_items": 50,
  "item_anchor": "li.product",
  "fields": {
    "title": {
      "type": "text", "required": true, "min_length": 2, "max_length": 120,
      "selector": ".title", "jsonld_path": "name"
    },
    "price": {
      "type": "money", "required": true, "currency": "KRW",
      "min": 100, "max": 5000000, "reject_zero": true,
      "expect_change": true,
      "selector": ".price", "meta_key": "product:price:amount",
      "jsonld_path": "offers.price"
    },
    "url": {
      "type": "url", "required": false,
      "selector": "a", "attr": "href"
    }
  },
  "blocked_markers": ["로그인이 필요", "접근이 제한"],
  "robots": "strict",
  "max_age_hours": 36,
  "extraction_order": ["jsonld", "meta", "selector", "regex"],
  "snapshot": "on-fail"
}
```

### C.2 `data/contracts/example-table.json` (전문)

```json
{
  "name": "notice-table",
  "kind": "table",
  "min_items": 5,
  "max_items": 200,
  "item_anchor": "table.notices tbody tr",
  "table": { "header_row": 0, "skip_rows": 0,
             "header_map": { "번호": "no", "제목": "title", "작성일": "date", "조회": "views" } },
  "fields": {
    "no":    { "type": "number", "required": true },
    "title": { "type": "text",   "required": true, "min_length": 2 },
    "date":  { "type": "date",   "required": true },
    "views": { "type": "number", "required": false }
  },
  "blocked_markers": [],
  "robots": "warn",
  "max_age_hours": 72,
  "record_key": "no"
}
```

### C.3 `data/signals.blocked.txt` (전문 — 기본 집합)

```
# 한 줄에 하나. '#' 시작은 주석. 소문자·NFC·공백 접기로 비교한다.
# 섹션은 파일 안에서 한 번만 나온다. 섹션 없으면 [blocked].

[blocked]
unusual traffic
our systems have detected
access denied
request blocked
rate limit exceeded
too many requests
forbidden
접근이 차단
비정상적인 접근
요청이 차단
서비스 이용이 제한
temporarily unavailable

[login]
로그인이 필요
로그인 후 이용
로그인해 주세요
sign in to continue
please log in
members only
session expired
세션이 만료

[captcha]
로봇이 아닙니다
자동입력 방지
보안 문자를 입력
캡차를 완료
verify you are human
complete the captcha

[challenge]
checking your browser
just a moment
enable javascript and cookies
please turn javascript on
cf-browser-verification
__cf_chl
attention required
reference #
```

> `Sorry`·`Forbidden`처럼 **짧고 흔한** 단어는 기본 집합에서 뺐다(상품명·푸터 오탐). 필요하면 계약 `blocked_markers`로 넣는다.

### C.4 `data/signals.placeholder.txt` (전문)

```
# 자리표시 문구. 정확 일치(대소문자 무시)로 본다.
# 상태값(품절·판매중지·준비중)·"문의"는 여기 넣지 않는다 — 정상 값이다(§7.16).
N/A
n/a
-
--
?
가격문의
가격 문의
lorem ipsum
todo
TBD
test
sample
example
상품명
제목
undefined
null
```

### C.5 정규식 정본 (Python `re`)

```python
# --- 셀렉터 문법(검증용) ---
# 값 클래스는 공백·따옴표·대괄호·역슬래시만 금지한다(R19: '/', '%', '@', '&', '?', ',' 허용).
RE_SEL_STEP   = re.compile(
    r"^(?:[a-zA-Z][a-zA-Z0-9-]*|\*)?"
    r"(?:\.[A-Za-z0-9_-]+)*"
    r"(?:#[A-Za-z0-9_-]+)?"
    r"(?:\[[A-Za-z_:][A-Za-z0-9:._-]*(?:[\^$*]?=[^\s\"'\[\]\\]{1,128})?\])*$")
RE_SEL_TOKEN  = re.compile(r"([a-zA-Z][a-zA-Z0-9-]*|\*)|(\.[A-Za-z0-9_-]+)|(#[A-Za-z0-9_-]+)|(\[[^\]]+\])")
# 구분자(','·'+'·'~')는 **대괄호 밖에서만** 해석한다 — lookbehind 해킹을 쓰지 않는다(§6.4).
RE_SEP_OUTSIDE = re.compile(r",|\+|~")
RE_PSEUDO     = re.compile(r"::?[A-Za-z-]+")

# --- 계약 필드명·키 ---
RE_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
RE_TARGET     = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# --- 금액 ---
RE_CUR_SYM    = re.compile(r"(?P<sym>[₩￦$€¥])")
RE_CUR_CODE   = re.compile(r"\b(?P<code>KRW|USD|EUR|JPY|CNY|GBP)\b", re.I)
RE_KO_UNIT    = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>조|억|만|천)")
RE_NUM        = re.compile(r"-?\d{1,3}(?:[,. ]\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")
RE_RANGE      = re.compile(r"\d[\d,.]*\s*(?:~|-|부터|to)\s*\d[\d,.]*")

# --- 날짜·시간 ---
RE_ISO        = re.compile(r"(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})")
RE_KO_DATE    = re.compile(r"(?P<y>\d{4})년\s*(?P<m>\d{1,2})월\s*(?P<d>\d{1,2})일")
RE_MD         = re.compile(r"(?<!\d)(?P<m>\d{1,2})[/.](?P<d>\d{1,2})(?!\d)")
RE_TIME       = re.compile(r"(?P<H>[01]?\d|2[0-3]):(?P<M>[0-5]\d)")
RE_DDAY       = re.compile(r"[Dd]\s*([+-])\s*(\d{1,3})")
RE_RELATIVE   = re.compile(r"(어제|오늘|내일|\d+\s*일\s*(전|후)|yesterday|tomorrow)", re.I)

# --- 값 검증 ---
RE_INT        = re.compile(r"^-?\d+$")
RE_FLOAT      = re.compile(r"^-?\d+(?:\.\d+)?$")
RE_PERCENT    = re.compile(r"^(-?\d+(?:\.\d+)?)\s*%$")
RE_URL        = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
RE_HEX64      = re.compile(r"^[0-9a-f]{64}$")
RE_ATTR_NAME  = re.compile(r"^[A-Za-z_:][A-Za-z0-9:._-]*$")

# --- ReDoS 스캔(하드 거부는 아니고 1차 필터) ---
RE_NESTED_Q   = re.compile(r"\((?:[^()]*[+*]|\|[^()]*\*)[^()]*\)\s*[+*]")
RE_BACKREF    = re.compile(r"\\[1-9]")

# --- 시크릿 마스킹 ---
RE_SECRET     = re.compile(r"\b(sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|[A-Fa-f0-9]{32,})\b")

# --- 미리보기 이스케이프 문자 클래스(정본) ---
PREVIEW_ESCAPE = re.compile(
    "[\x00-\x1f\x7f-\x9f"                    # C0·DEL·C1 (U+009B CSI, U+009D OSC 포함)
    "\u061c"                                  # ALM
    "\u200b-\u200f\ufeff"                     # zero-width
    "\u202a-\u202e\u2066-\u2069"              # bidi
    "\U000e0000-\U000e007f]"                  # 태그 문자
)
```

- `RE_SEL_STEP`이 `a[href^=/p]`를 **통과**하는 것이 `T-CON-10`의 계약이다(v1.0은 여기서 거부해 표 계약이 작동하지 않았다 — R19).
- `RE_NESTED_Q`는 **1차 필터**다. 통과해도 50ms 시험 실행이 최종 방어다(§12.5).
- 길이·구분자 검증은 **파서가** 한다(정규식으로 전체 선택자를 검증하지 않는다).

---

## 부록 D. 원장 ER·불변식

### D.1 ER (텍스트)

```
fetch_contracts 1 ──< fetch_targets 1 ──< fetch_runs 1 ──< fetch_extracts
                                         │            │
                                         │            └──< fetch_findings
                                         ├──< fetch_snapshots
                                         ├──< audit_events
                                         └──< fetch_baselines (set_by_run_id, last_ok_run_id)
fetch_robots        (host, ua) — 대상과 FK 없음(호스트 공유)
meta                — 키·값
audit_events        — 1..N 연속 seq, prev_hash 체인
```

- `fetch_baselines.target_id` → `fetch_targets`(RESTRICT), `set_by_run_id`/`last_ok_run_id` → `fetch_runs`(RESTRICT).
- `fetch_snapshots.run_id` → `fetch_runs`(RESTRICT). run → snapshot FK는 **없다**(§4.1 노트 3).

### D.2 불변식 (테스트가 단언)

| # | 불변식 | 단언 |
|---|---|---|
| I1 | `fetch_runs.exit_code` = `CODE_EXIT[primary_code]` (primary가 null이면 0) | T-LED-06, D09 |
| I2 | `fetch_runs.verdict` = `EXIT_TO_VERDICT[exit_code]` | T-CLI-18, D09 |
| I3 | `block_count` = 그 run의 exit∈{11,12,13,16,20} finding 수( 수용 **전**) | T-LED-06 |
| I4 | `accepted_count` ≤ `warn_count`+`block_count`이고, accepted finding은 `accept_reason` 보유 | T-LED-13 |
| I5 | `fetch_extracts`의 `(run_id, item_index, field)` PK가 유일 | T-LED-06 |
| I6 | `item_count` = `fetch_extracts`에서 `absent=0`이고 필수 필드인 `(item_index)`의 distinct 수 | T-LED-06 |
| I7 | `seq`는 대상 안에서 1..N 구멍 없음 | T-LED-07, D06 |
| I8 | `audit_events.seq`는 1..N 연속이고 `entry_hash`가 체인 식과 일치 | T-CHN-01 |
| I9 | `meta.chain_len` = `MAX(audit_events.seq)` (0이면 0) | T-LED-17, D05 |
| I10 | 기준선의 `last_ok_at`은 그 대상 `exit_code=0` run의 `finished_at`과 같다 | T-BAS-03 |
| I11 | `consecutive_fail`은 `11·12·13·14·16`의 연속 수와 같다(15는 별도) | T-BAS-25 |
| I12 | `fetch_contracts.sha256` = canonical JSON의 sha256 | D11 |
| I13 | 같은 `(target, seq)`는 하나(UNIQUE) | T-LED-08 |

### D.3 WAL·내구성

- `journal_mode=WAL`은 **쓰기 연결이 만들 때** 설정되고 이후 영구다(파일 속성). `identify`가 `journal_mode`를 확인해 `delete`면 경고(다른 도구가 만든 DB).
- `synchronous=FULL` + `BEGIN IMMEDIATE` → 커밋 후 전원이 끊겨도 마지막 판정은 남는다(WAL 프레임까지 fsync).
- 체크포인트는 `doctor D03`이 권고만 하고 **자동으로 하지 않는다**(동시 접근 중 체크포인트는 지연을 만든다).
- 백업은 파일 복사가 아니라 `sqlite3.Connection.backup()`을 쓴다(별도 도구 `restore-drill`의 일).

---

## 부록 E. 구현자 체크리스트 (한 장)

- [ ] 파일 9개만 만들었다(`errors.py`·`paths.py`·`htmltree.py` 없음)
- [ ] `models.py`가 패키지 내부를 import하지 않는다
- [ ] `detector.py`가 `ledger`를 import하지 않는다(테스트 있음)
- [ ] `policy.py`에 `socket` import가 없다
- [ ] 종료 코드는 `models.CODE_EXIT`·`EXIT_PRIORITY` 하나에서만 나온다
- [ ] 11~16·20이 픽스처에서 **각각** 나온다
- [ ] 차단(13)일 때 `F001`·`F002`를 내지 않는다
- [ ] 기준선은 exit 0에서만 갱신된다
- [ ] `fetch_baselines`에 DELETE 트리거가 있다
- [ ] 7표에 UPDATE/DELETE 트리거가 있다(`fetch_baselines`·`fetch_targets` 예외 규칙 포함)
- [ ] 체인 preimage가 **길이 접두 + 필드명 + `fs-chain/1`** 이다
- [ ] `check`가 기록 전에 `verify_tail`을 부른다
- [ ] `--save-snapshot`이 내용 주소·원자적 쓰기·`0o600`·보존 정리를 지킨다
- [ ] `--url`에서 사설 IP·메타데이터·`localhost`를 소켓 **전에** 거부한다
- [ ] `check_hostname=True`가 기본이고 `T-SEC-21`이 단언한다
- [ ] 리다이렉트 홉마다 SSRF·스킴 강등을 재검사한다
- [ ] 압축 해제가 **증분**이고 상한에서 멈춘다
- [ ] 계약 정규식에 길이·중첩·시험 실행 검사가 있다
- [ ] 미리보기가 C1·bidi·시크릿을 이스케이프/마스킹한다
- [ ] URL은 원장·리포트·args 모두 redact이다
- [ ] 시각은 UTC `Z`로 저장하고 text에서만 `+09:00`
- [ ] 모든 파일 쓰기가 `newline="\n"`·`os.replace`
- [ ] `--db` URI 주입(`?`·`#`·`file:`)을 거부한다
- [ ] 테스트 419개가 **네트워크 0**으로 20초 안에 돈다
- [ ] OK run의 `primary_code`가 `''`로 기록된다(R01 — `None`을 넣으면 성공이 기록되지 않는다)
- [ ] `synchronous=FULL`이 **매 연결**에 걸린다(R11)
- [ ] 모든 시각 열이 UTC `…Z` GLOB CHECK를 통과한다(R24)
- [ ] 강신호(전송·경로·챌린지 스크립트)와 약신호(문구·폼·캡차)가 분리되어 있다(R07)
- [ ] 콘텐츠가 있는 페이지는 `password_input`·캡차 위젯·"Access Denied" 푸터로 13이 되지 않는다
- [ ] `robots` 5xx가 **전면 disallow**다(R05)
- [ ] `http://[::ffff:127.0.0.1]/`·NAT64이 16으로 거부된다(R15)
- [ ] `check --expect-head`가 있다(R09)
- [ ] F017이 성공 실행에서 나지 않는다(R04 — 자기잠금 없음)
- [ ] `max_items`가 **항목 수**에 걸린다(R16)
- [ ] 암시적 `<tbody>`를 합성한다(R20)
- [ ] 셀렉터 `[href^=/p]`가 통과한다(R19)
- [ ] `selftest`·`doctor`가 fixture만으로 돈다
- [ ] README 한계 13항목이 코드와 일치한다(§17.1)
- [ ] 루트 CI에 TOOLS·case·README 행을 추가했다(부록 A)

---

> **이 문서의 끝.** 구현자는 §0.6(조사 스펙과 갈라지는 지점)과 §17.1(한계)을 먼저 읽고, §4.1 DDL을 그대로 실행해 10표·3뷰·트리거가 생기는지 확인한 다음 PR-1로 들어간다.
