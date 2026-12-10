# mem-intake 구현 계획 (v1.1 확정 계약)

> **한 줄**: 기억은 **양이 아니라 선별**이다(노트 413개를 쓴 에이전트는 배지 1개, 9개+`global.md`를 쓴 에이전트는 4개). 그런데 `bridge-mem`은 **읽는 쪽**만 잘한다 — 무엇을 넣을지는 사람 손이었고, 그래서 ① 다음 턴에 도구로 다시 읽을 수 있는 것(오늘 일정·택배 상태·inbox 개수)이 기억으로 쌓여 유지비를 내고 ② 추론으로 만든 규칙에 출처·검증일이 없어 **틀린 채로 다음 세션을 오염시키고** ③ 같은 사실이 표현만 달리해 5번 쌓이고 ④ 오래된 요금·버전·일정이 "사실"로 남는다. `mem-intake`는 **기억 쓰기의 입구**에서 그 넷을 결정론으로 막고, 살아 있는 사실 하나를 **쓰기 SSOT 한 파일**(SQLite WAL)에 남기는 오프라인 게이트다. **읽기·렌더는 하지 않는다**(그것은 `bridge-mem`의 몫이다).
>
> **근거(1차, `repos/tech-archive/` 문서 7건 — 2026-12-11 조사)**:
> - `00-threads-inbox/2026-12-02-agent-memory-salience.md` — Anthropic 포켓몬 실험(413개=배지 1, 9개+`global.md`=배지 4). **저장 판단 3문**: ① 다음 턴에 도구로 다시 읽을 수 있나 → 저장하지 않는다(캘린더 오늘 일정·택배 상태·inbox 개수) ② 내가 추론해서 만든 것인가 → 규칙·계획·함정·선호만 저장 ③ 이 노트가 틀리면 어떤 루프가 생기나 → 생기면 **출처와 검증일을 반드시** 붙인다. 화면 상태를 기록한 큰 폴더는 10,000스텝 부근에서 **17스텝 동안 파일 6개 생성·9개 삭제만 하고 게임 행동을 0회** 했다.
> - `00-threads-inbox/2026-12-02-agent-memory-ssot.md` — **쓰기 SSOT는 한 곳, 읽기는 작업 슬라이스(뷰)**. 서브에이전트 반환은 요약 손실이 설계된 기능이라 `claim·evidence·source·confidence·unknowns` **5필드를 스키마로 고정**하고 숫자는 **원문 참조 ID**로 넘긴다. 방을 나눠도 되는 조건 3줄(기억은 한 곳 / 방 사이에 숫자를 넘기지 않는다 / 매니저는 목록만 만든다).
> - `00-threads-automation-inbox/2026-12-05-hierarchical-memory-l0-l3.md` — **L0 대화 원문 → L1 원자 사실 → L2 시나리오 → L3 코어/페르소나**. 평소엔 L2/L3로 부트스트랩, 사실이 필요할 때 L1/L0로 폴백. 결과는 **항목 수·문자 예산·타임아웃 3중 상한**. 함정: 소량 문서에서 BM25 절대 점수는 신뢰할 수 없다(IDF→0).
> - `00-threads-automation-inbox/2026-12-05-minimal-memory-bridge.md` — 의도적으로 최소한 구조(블록별 관찰 노트 체인 + BM25·코사인 + 연대순 2단 렌더)가 LongMemEval-S·BEAM에서 상위 시스템과 **동등**, EverMemBench에서 최고 베이스라인을 **5.7~6.3점** 앞섰다. 단 **검색형 벤치마크 한정**이고 행동 과제(규칙 적용)는 구조별 승패가 갈린다 → **규칙을 얼마나 잘 넣는가**가 승부처다.
> - `00-threads-automation-inbox/2026-12-05-contextual-retrieval-chunking.md` — 검색 실패의 대부분은 **문맥 없는 청크**에서 온다. 청크마다 50~100토큰 문맥을 붙이면 실패 **49% 감소**, 리랭킹까지 **67% 감소**. → 기억 1건에 **주어(subject)** 를 강제하는 근거.
> - `00-threads-automation-inbox/2026-12-05-agent-memory-funes.md` — **LLM 없이 결정론 인제스트 + 불변 구절 + 출처**가 핵심 설계 결정(RATIONALE 인용). 자체 평가 hit@5 **39/100** → 한 번의 recall로 정답을 기대하면 안 된다.
> - `01-agents-and-orchestration/2026-11-30-knowledge-graph-relations.md` — 문서 48개를 `relations`(5타입·가중치)로 이어 붙이면 에이전트가 1~2개만 열어도 "무엇을 먼저 읽고, 무엇이 대체되었고, 무엇이 안전장치인지"를 안다 → **대체(supersede) 이력을 지식으로 남기는** 근거.
>
> **근거(2차)**: `repos/agent-toolkit/docs/TECH_COMBO_2026-12-11.md` §3.3·§5.3 — 후보 9개 중 **3위(8.20점)** 로 선정된 도구의 조사 스펙. 이 문서는 그 스펙을 **구현 가능한 계약**으로 확장한 것이며, 원 스펙과 갈라지는 지점은 **§0.6**에 전부 적었다.
>
> **문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 DDL·시그니처·판정 순서·정책 키·오류/종료 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 **코드를 먼저 고치지 말고 이 문서를 고친 뒤** 커밋 메시지에 근거를 남긴다. 계약과 코드가 다르면 계약이 이긴다.
>
> **버전**: **v1.2**(2026-12-11, **구현 감독 감사** 반영). v1.0 초안에서 발견·수정한 결함 **26건**은 **§0.9**, 구현 전 감독 감사에서 추가로 발견한 **32건(V27~V58 — CRITICAL 3 · HIGH 15 · MEDIUM 14)** 은 **§0.9.1**, 구현물을 실제로 실행해 찾은 결함 **17건(V59~V75)** 은 **§0.9.2**가 정본이다. 구현자가 먼저 봐야 할 변경은 ① append-only와 `retired_at`의 충돌(§4.1 — 은퇴는 **edge**다) ② `candidate_id`의 배치 재실행 충돌 + **배치 스코프 id**(§4.1·§4.2) ③ 뷰에 `now`를 넣지 않는다(§4.1 — 결정성) ④ FTS5 external content의 **열 이름 정합**(§4.1) ⑤ 일부 거부의 종료 코드(§2.2 — 최악값) ⑥ 규칙 자동 대체 금지(§5.4 C507) ⑦ `state`의 TTL 상한 1일(§5.4 T603) ⑧ 부분 배치의 `--dry-run` 판정 동일성(§8.4) ⑨ **동일 사실 id 채널**(§6.6 행 0 — 은퇴·만료 행 재입력이 PK 충돌로 죽지 않게) ⑩ `verify-chain`의 손상은 **21**(§8.3) ⑪ `X406`과 `Q305`의 분담 경계(§5.4.4) ⑫ `audit_events.subject`의 sentinel `'-'`(§4.4) ⑬ **빈 체인은 `chain_len`과 무관하게 손상**(§4.5·V59) ⑭ **테일 검증·기록은 같은 트랜잭션**(§10.10·V60) ⑮ **거부 후보의 DDL CHECK 위반은 배치를 죽이지 않는다**(§4.4·V61) ⑯ **`%*`는 cmd 블록 밖 1회**(§1.4·V62)다.
>
> **읽는 순서(구현자)**: §0(범위·결정) → §2(파이프라인·상태) → §3(모델·정책) → §4(원장 DDL·체인) → §5(게이트 규칙) → §6(SimHash·중복) → §7(드리프트) → §8(CLI) → §12(테스트) → 부록 B(기본 정책 전문)·C(어휘·정규식·스키마 전문).
>
> **지금 하지 않는 것**: 코드·테스트·픽스처·README를 만들지 않는다. **이 파일 하나만** `repos/agent-toolkit/mem-intake/docs/PLAN.md`에 쓴다. `compaction-gate/`·`fetch-sentry/`·기존 13개 도구·`control-room`은 **읽기만** 한다(한 줄도 바꾸지 않는다). 커밋·푸시·CI 등록도 하지 않는다(메인에서 일괄 처리).
>
> **왜 게이트인가(설계 신념)**: 기억을 쓰는 판단을 모델에게 맡기면 **같은 실수를 같은 확률로** 반복한다 — 모델은 "이건 중요하다"를 잘 맞히지 못하고, 무엇보다 **틀렸을 때 조용하다**. 이 도구가 결정론으로 답할 수 있는 것은 다섯 가지뿐이다 — ① **재조회 가능성**(도구로 다시 읽을 수 있는가) ② **파생성**(관찰의 복사인가, 추론의 산물인가) ③ **출처**(원문에 실제로 있는가, 검증일이 있는가) ④ **중복·대체**(같은 슬롯에 이미 무엇이 있는가) ⑤ **수명**(얼마나 살아 있어야 하는가). 그 다섯 밖의 판단("이 기억이 좋은 기억인가")은 **하지 않는다** — 그 자리는 사람과 상위 모델의 몫이고, 이 도구는 그 판단에 **거부 사유와 증거**를 붙인다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| **G1** | 후보 1건을 받아 **3문**으로 거른다. Q1 재조회 가능(`RE_READABLE`) → 거부, Q2 파생이 아님(`NOT_DERIVED`) → L0 원문으로만 허용, Q3 출처 없음(`NO_PROVENANCE`) → 거부. 세 코드는 **brief가 고정한 문자열**이며 다른 이름으로 바꾸지 않는다 | `gate.admission`, `models.RejectCode` |
| **G2** | 거부는 **사유 코드 + 가족(Q1/Q2/Q3/X/C/T/DR/I) + 사람이 읽는 힌트 + 필드 위치**로 남는다. "거부됨"만 남기지 않는다(다음 실행이 같은 실수를 반복하지 않게) | `models.Finding`, `mem_rejected.hint` |
| **G3** | **주어(subject) 슬롯 하나에 살아 있는 사실 하나**를 강제한다. 같은 `(subject_key, kind)`에 다른 claim이 오면 **대체(supersede)** 하고, 옛 사실은 **은퇴 edge**로만 물러난다(행을 고치거나 지우지 않는다) | `gate.decide_conflict`, `mem_supersedes` |
| **G4** | 중복을 **3채널**로 잡는다: ① `claim_sha256` 정확 일치 ② `(subject_key, kind)` 슬롯 조회 ③ FTS5 BM25 상위 k + **문자 5-gram SimHash 64bit 해밍 ≤ 3**. 채널별 판정이 다르고(동일/대체/충돌/근접), 각각 다른 코드를 낸다. (그 위에 **동일 사실 id 가드**가 따로 있다 — G10·§6.6 행 0) | `gate.decide_conflict`, `simhash.py` |
| **G5** | **층(L0~L3)** 과 **TTL**을 데이터로 관리한다. `kind × layer` 허용표가 있고(§5.4 X403), TTL은 kind별 기본·상한을 정책이 정한다. `state`는 **TTL ≤ 1일·L0 전용**이다 | `gate.check_structure`, `gate.resolve_ttl`, `mem_accepted.expires_at` |
| **G6** | **드리프트**를 잡는다: 사실이 근거한 `source_sha256`와 현재 파일 해시가 다르면 `DR701`, 인용이 새 원문에서 **사라졌으면** `DR702`(BLOCK). 파일이 없으면 `DR703`. 드리프트는 **사실을 자동으로 지우지 않는다** — 고칠 목록만 낸다 | `drift.scan`, `mem_sources` |
| **G7** | 쓰기는 **SQLite WAL 한 파일**뿐이다(`.mem-intake/mem.db`). 읽기용 뷰는 **파일 핸드오프**(`export-bridge`)로만 나가고, 그 형식은 `bridge-mem add --from-json`의 **허용 키 부분집합**이다(모르는 키를 하나도 넣지 않는다 — `session_id`·`vector`는 상대가 허용하지만 우리는 쓰지 않는다). 두 곳에 쓰지 않는다 | `ledger`, `cli.cmd_export_bridge` |
| **G8** | 원장은 **append-only**다: `mem_batches`·`mem_candidates`·`mem_accepted`·`mem_rejected`·`mem_supersedes`·`mem_sources`·`mem_policies`·`audit_events` **8표 전부** `UPDATE`/`DELETE` 트리거로 차단. `meta`는 DELETE 금지 + 키 화이트리스트 UPDATE만(`chain_len`·`tool_version`·`updated_at`) | §4.1 트리거 |
| **G9** | 감사 로그는 **`mi-chain/1` 길이 접두 해시 체인**이다. `verify-chain`이 재계산해 어긋나면 **exit 21**. `intake`는 기록 **전에** 테일 `limits.chain_verify_tail`개를 검증하고, 어긋나면 `I901`로 **기록을 거부**한다(원장 교체·꼬리 삭제로 "처음 쓰는 기억"을 만드는 우회 차단) | `ledger.append_audit`, `verify_chain`, `verify_tail` |
| **G10** | **멱등**이다: 같은 배치(내용 해시 동일)를 다시 넣으면 원장에서 **기존 판정을 복원**(`replayed=true`)하고 새 행을 만들지 않는다. 같은 사실(같은 `subject·kind·claim·verified_at` = **같은 사실 id**)을 다시 넣으면 `C503 DUPLICATE_IDENTICAL`로 **exit 0**이며, 그 행이 **만료·은퇴됐어도** 같다(동일 id 채널 — V28) | `ledger.find_batch`, `ledger.replay_batch`, `gate.decide_conflict` 행 0 |
| **G11** | 판정은 `0 ACCEPTED` / `10 WARN·DUPLICATE_OR_SUPERSEDED` / `20 REJECTED·BLOCKED` / `21 INTEGRITY` / `2 CLI·입력 오류` 만 낸다(§2.2). 환경·내부 오류는 `1`, SIGINT는 `130` | §11.1 |
| **G12** | **정책은 데이터**다(`policy.default.json`). 모든 임계값은 정책 키로 덮을 수 있고 `--set key=value`·`--policy FILE`(JSON 또는 YAML 부분집합)이 있다. 코드에 하드코딩된 임계는 **0개**(테스트 `T-POL-*`가 강제) | `gate.load_policy` |
| **G13** | 후보 JSON의 **모르는 키는 오류**다(`MI-V003`). 오타가 조용히 무시되면 기억이 틀어진다(`bridge-mem` `BM-U008`과 같은 이유). 입력 상한(배치 1,000건·claim 2,000자·quote 4,000자·JSON 4MiB)을 넘으면 **조용히 자르지 않고** `truncated`·`over_limit`로 보고한다 | §10.5 |
| **G14** | **출처를 실제로 검증**한다: `source.path`를 봉인 안에서 열어 **인용 구문이 원문에 있는지** 확인한다(공백 정규화 후 부분 문자열). 없는 인용은 `NO_PROVENANCE`(`quote_not_in_source`)다 — 출처를 "적었다"와 "맞다"는 다르다 | `gate.verify_quote` |
| **G15** | **경로 봉인**: 모든 입력 경로는 `root` 안으로 제한하고 심볼릭 링크·정션·UNC·드라이브 문자·`..` 탈출을 거부한다. DB 연결 URI는 `Path.as_uri()`로 만들고 **문자열 결합을 하지 않는다** | §10.2, §10.3 |
| **G16** | **FTS5 쿼리 인젝션 방어**: 사용자 텍스트를 `MATCH`에 그대로 넣지 않는다. 토큰 추출 → 인용 → 상한 → **화이트리스트 문자**만으로 질의를 조립한다(§10.4) | `gate.build_match_query` |
| **G17** | `history`가 **살아 있는 사실만** 기본으로 보여 주고(`--expired`/`--retired`로 넓힘), `--match`는 같은 안전 조립기를 쓴다. `--stats`는 kind·layer·판정 분포를 낸다 | `ledger.history`, `render` |
| **G18** | **만료는 계산이다.** `expires_at`이 지나면 은퇴 edge 없이도 살아 있지 않다. `gc`는 **기본이 보고**(지난 만료·곧 만료·승격/강등 제안)이고, 원장을 쓰는 것은 `--retire-expired`(유예 `gc.retire_grace_days` 지난 행의 명시 은퇴)와 `--apply-promotions`뿐이다. 규칙·함정은 자동 승격하지 않는다 | `gc.plan`, `gc.apply` |
| **G19** | Linux·Windows 동일 동작: 스트림 UTF-8 재설정, `newline="\n"`, BOM/CRLF/NFC 정규화, 경로 구분자 중립, **DB 연결은 항상 닫고**(Windows 잠금 회피) 파일 교체는 `os.replace` + 재시도 | §10.11 |
| **G20** | **텍스트는 데이터다.** claim·quote는 LLM에게 주는 지시가 아니라 저장 대상이며, 미리보기는 새니타이즈(제어·bidi·zero-width) + 160자 절단 + 시크릿 마스킹을 거친다. 프롬프트 인젝션 형태의 claim은 `W803`으로 **경고만** 한다(거부하지 않는다 — 정당한 금지 규칙도 그렇게 생겼다) | §10.8, `gate.detect_injection_hint` |
| **G21** | **사실 하나 = 행 하나**, **관계 하나 = edge 하나**. 은퇴·대체·승격·강등이 전부 `mem_supersedes`의 edge이므로 "언제 무엇이 왜 물러났는가"가 항상 재구성된다(문서 지식그래프의 대체 이력 원칙) | §4.1, §5.5 |
| **G22** | `export-bridge`는 **결정적**이다: 같은 원장·같은 필터 → **같은 바이트**. 정렬은 `(kind_rank, verified_at, id)` 고정, `ensure_ascii=False`, 줄바꿈 `\n` | §4.7 |

### 0.2 하지 않는 일 (명시적 비범위)

- **읽기·검색·렌더를 제공하지 않는다.** 기억을 **읽어 답을 만드는 것**은 `bridge-mem`의 일이다. 이 도구의 `history --match`는 **운영 점검용 조회**이고(무엇이 살아 있나), 컨텍스트 렌더·RRF·예산 계산은 하지 않는다.
- **LLM을 호출하지 않는다.** claim을 쓰지도, 고치지도 않는다. "이 문장이 규칙인가"를 판정하지 않는다 — `kind`는 **호출자가 선언**하고, 이 도구는 선언이 **층·TTL·출처와 맞는지**만 본다.
- **추론기가 아니다.** 대화에서 기억을 **추출하지 않는다**. 입력은 이미 만들어진 후보(JSON/CLI 인자)다.
- **임베딩·벡터를 쓰지 않는다.** 중복은 문자 5-gram SimHash와 FTS5 BM25만 쓴다. "의미가 같은가"는 범위 밖이고, 대신 **표현이 거의 같은가**라는 하한의 증거만 낸다.
- **`bridge-mem`의 DB에 쓰지 않는다.** `export-bridge`는 **JSONL 파일을 만들 뿐**이고, 넣는 것은 호출자다(에이전트). 쓰기 SSOT 규칙: **쓰기는 `mem-intake`, 읽기는 `bridge-mem`**.
- **문서·토픽 파일을 고치지 않는다.** `memory/topics/*.md` 같은 파일을 읽을 수는 있지만(출처 검증), 쓰지 않는다.
- **삭제·수정 명령이 없다.** `delete`·`edit`·`retire --force`는 존재하지 않는다. 잘못된 기억은 ① **새 claim으로 대체** ② **새 사실로 반박**(반대 claim) ③ `gc`의 TTL로만 다룬다. 이것이 "기억이 조용히 사라지지 않는다"의 대가다.
- **오탐률 0을 약속하지 않는다.** 기본값은 **정밀도 우선**(애매하면 통과 + 경고)이다. 거부율이 80%를 넘으면 규칙이 너무 빡빡한 것이고, 그 수치가 캘리브레이션 입력이다(§15.3).
- **웹을 긁지 않는다.** 네트워크 0. `re_readable`은 "도구로 다시 읽을 수 있다"는 **선언**이고, 이 도구는 그 도구를 호출하지 않는다.

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **후보(candidate)** | 입수 요청 1건. `subject` + `claim` + `kind` + (선택)출처. `mem_candidates` 1행 |
| **사실(fact)** | 수용된 후보. `mem_accepted` 1행. **불변**이다 |
| **주어(subject)** | 사실의 **슬롯 키**. 점으로 구분한 소문자 경로(`deploy.rule.force-push`). 1~6마디, 전체 ≤ 200자 |
| **주장(claim)** | 사실의 내용 1줄. ≤ 2,000자, 개행 금지 |
| **종류(kind)** | `rule`(규칙·금지) · `plan`(계획·다음 단계) · `trap`(함정·실패한 길) · `preference`(선호·스타일) · `fact`(세상의 사실: 요금·버전·API·일정) · `state`(현재 상태) |
| **층(layer)** | `L0` 원문/관찰 · `L1` 원자 사실 · `L2` 시나리오·구성 지식 · `L3` 코어·페르소나(장기 규칙) |
| **재조회 가능(re-readable)** | 다음 턴에 **도구로 다시 읽을 수 있는** 것(캘린더 오늘 일정·택배 상태·inbox 개수·CI 상태·날씨·현재 위치). 기억이 아니다 |
| **파생(derived)** | 관찰의 복사가 아니라 **추론·일반화·요약의 산물**인 claim. 문자 5-gram 포함률로 근사한다(§5.4 Q2) |
| **출처(provenance)** | `source.path` + `source.quote` + `verified_at` + (`source.sha256`). 세 값이 **원문에 실제로 닿는지** 검증한다 |
| **검증일(verified_at)** | 그 사실이 **맞다고 확인한 시각**. TTL의 기준점이다 |
| **슬롯(slot)** | `(subject_key, kind)` 쌍. 살아 있는 사실은 슬롯당 하나 |
| **대체(supersede)** | 같은 슬롯의 옛 사실을 은퇴시키고 새 사실을 남기는 것. edge `relation='supersede'` |
| **은퇴(retire)** | 사실을 "살아 있지 않음"으로 만드는 유일한 방법. edge `relation='retire'`(+ 대체·승격·강등·병합도 은퇴를 동반) |
| **살아 있음(live)** | 은퇴 edge가 **없고** `expires_at`이 지나지 않은 사실 |
| **TTL** | `verified_at + ttl_days`. `ttl_days`가 NULL이면 만료 없음(규칙·함정·선호) |
| **드리프트(drift)** | 사실이 근거한 원문이 바뀐 것. `source_sha256` 불일치로 탐지 |
| **시그니처(simhash)** | claim의 문자 5-gram 64bit SimHash. 해밍 거리로 근접 중복을 잰다 |
| **배치(batch)** | 한 번의 `intake` 호출이 넣은 후보 묶음. `batch_id = b-<내용 sha8>` |
| **판정(decision)** | `ACCEPT` / `SUPERSEDE` / `DUPLICATE` / `REJECT` 넷뿐 |
| **정책(policy)** | 임계·어휘·TTL·심각도의 단일 출처. JSON(정본) 또는 YAML 부분집합. `policy.sha256`으로 원장에 남는다 |
| **봉인(seal)** | 경로를 `root` 안으로 제한하는 것. 심볼릭 링크·정션·UNC·`..` 거부 |

### 0.4 설계 원칙 10개

1. **입구에서 막는다.** 읽을 때 고치는 것보다 **쓰지 않는 것**이 싸다. 쓰레기가 들어오면 그 뒤의 모든 검색·렌더가 오염된다.
2. **선별은 결정론으로.** "중요한가"는 잴 수 없다. 잴 수 있는 것만 잰다 — 재조회 가능성·파생성·출처·중복·수명.
3. **덮어쓰지 않는다, 물러나게 한다.** 기억은 **불변 행 + 은퇴 edge**다. 틀린 기억을 지우면 "왜 틀렸는지"도 사라진다.
4. **슬롯당 하나.** 같은 주어에 두 개의 살아 있는 사실은 **모순의 씨앗**이다. 하나면 대체, 여럿이면 사람이 본다.
5. **BLOCK은 좁게, WARN은 넓게.** BLOCK은 ① 재조회 가능 ② 복사를 파생으로 우김 ③ 출처 없음/가짜 ④ 원문에서 인용이 사라짐에만. 나머지는 WARN + 힌트.
6. **정책이 코드를 이긴다.** 임계·어휘·TTL은 정책 데이터다. 코드 상수는 기본 정책을 읽기 위한 폴백일 뿐이다.
7. **입력은 데이터, 실패는 fail-closed.** claim 안의 문장은 지시가 아니다. 손상 원장·깨진 체인·미래 스키마·모르는 정책 키는 **조용히 넘기지 않는다**.
8. **결정성.** 같은 입력 + 같은 정책 + 같은 원장 상태 → 같은 판정·같은 JSON·같은 export 바이트. 시각은 **인자**로 받는다(§2.1).
9. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, 네트워크 0, 라이브러리 코드에 `assert` 0, `eval`/`exec`/`subprocess` 0.
10. **한 파일 = 한 도구, 코드 공유 금지.** 이웃 도구의 모듈을 import하지 않는다. 계약은 **CLI + 파일 형식**으로만 연결한다.

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (버린 대안) |
|---|---|---|
| **D1** | **쓰기 전용**. `query`/`view render`/`answer` 명령을 만들지 않는다. 조회는 `history`(운영), 읽기는 `bridge-mem` | 읽기까지 갖으면 "두 번째 기억 시스템"이 되어 SSOT가 깨진다. `bridge-mem`이 이미 BM25·코사인·RRF를 한다 |
| **D2** | `kind`는 **호출자 선언**이고, 도구는 **층·TTL·출처 정합성**만 본다 | 분류기를 넣으면 LLM이 필요해지고 결정성이 사라진다. 선언이 틀리면 출처·TTL 검사가 잡는다 |
| **D3** | 은퇴는 **edge**로만. `retired_at` 열을 두고 UPDATE하지 않는다 | append-only와 모순(V01). edge는 "언제·왜"를 남기고 삭제가 필요 없다 |
| **D4** | `mem_candidates` PK는 **`(batch_id, seq)`**, `candidate_id`는 파생 UNIQUE | `candidate_id`를 PK로 두면 **같은 배치 재실행이 PK 충돌**로 죽는다(V02) |
| **D5** | `batch_id = b-<canonical batch sha8>`. 같은 내용 = 같은 배치 = **재생(replay)** | 타임스탬프 기반 id는 재실행 멱등을 못 준다 |
| **D6** | 사실 `id = sha16(subject_key ␟ kind ␟ claim_norm ␟ verified_at)` | 랜덤 id는 "같은 사실 두 번"을 못 잡고, `claim`만 쓰면 **재검증(verified_at 갱신)**이 불가능하다 |
| **D7** | 슬롯 충돌 기본값은 **supersede**, 단 **`rule`은 명시적 `--supersedes` 없이는 거부**(C507) | 규칙은 행동을 바꾼다. 표현이 비슷하다고 옛 규칙을 조용히 밀어내면 안 된다 |
| **D8** | 중복 판정은 **3채널**(정확 해시·슬롯·SimHash 근접) + **동일 id 가드**이고, 채널마다 코드가 다르다 | FTS 유사도 하나로 결정하면 "같은 사실 5번"과 "다른 사실"을 구분 못 한다. id 가드가 없으면 만료·은퇴 행 재입력이 PK 충돌한다(V28) |
| **D9** | SimHash는 **문자 5-gram 64bit**, 해밍 ≤ 3(정책). 한글은 음절이 문자 단위다 | 단어 5-gram은 한국어 짧은 claim에서 shingle이 0~2개로 붕괴한다. 해밍 3은 **검증된 값이 아니라 출발값**이다(§6.7) |
| **D10** | `state`는 **L0 전용 + TTL ≤ 1일**, 기본값 6시간 | 상태는 가장 빨리 낡고, 가장 자주 재조회 가능하다. 길게 살리면 413개 노트의 재현이다 |
| **D11** | `rule`/`trap`/`preference`는 **TTL 없음**, `fact`는 90일 기본·365일 상한, `plan`은 30일 기본·180일 상한 | 수명은 종류의 성질이다. "규칙"에 TTL을 걸면 조용히 규칙이 사라진다 |
| **D12** | 승격/강등은 **제안**이고 `--apply-promotions`로만 쓴다. `rule`/`trap`은 절대 자동 승격하지 않는다 | 통계로 규칙을 만들면 "어제의 우연"이 규칙이 된다 |
| **D13** | 출처 검증은 **원문을 읽어 인용을 찾는다**(부분 문자열, 공백 정규화). 못 찾으면 `NO_PROVENANCE` | "출처란을 채웠다"와 "출처가 맞다"는 다르다. Mt. Moon 오염은 후자에서 왔다 |
| **D14** | `verified_at`은 **필수**(state 포함). 미래 시각은 거부, 1년 초과는 WARN + TTL 단축 | TTL의 기준점이 없으면 수명 관리가 불가능하다 |
| **D15** | 이름 `mem-intake` / 모듈 `mem_intake` / 오류 접두 `MI-` / `application_id = 0x4D494E54`(`'MINT'`, 1296649812) / DB 기본 `.mem-intake/mem.db` | 저장소 규약(폴더=도구, 하이픈 이름, 언더스코어 모듈) |
| **D16** | `errors.py`를 만들지 않는다. 예외 계층·종료 코드 표는 **`models.py`** 에 둔다 | brief가 정한 9파일 구조를 지키고 `models.py`의 "내부 import 0" 규칙도 지킨다 |
| **D17** | exit `1`(환경·내부 오류)을 남긴다. brief의 5개 코드는 **판정 코드**이고 1은 판정이 아니다 | 디스크 가득·권한·잠금을 `2`(사용법)나 `21`(무결성)로 접으면 운영자가 원인을 잘못 본다 |
| **D18** | 일부 거부의 배치 종료 코드는 **최악값**(하나라도 REJECT → 20) | "일부만 거부"를 10으로 두면 CI가 통과시켜 **거부된 기억이 없다고 믿는다**(V05) |
| **D19** | `--strict`는 **종료 코드만** 승격한다(판정 불변, `strict_escalated=true`) | 판정을 바꾸는 모드를 만들면 같은 입력이 다른 원장을 만든다 |
| **D20** | 정책 파일은 **JSON 정본 + YAML 부분집합**(§3.7, 7규칙) | YAML 전체 구현은 새 버그 표면이고, 조용한 오파싱이 최악이다 |
| **D21** | `export-bridge`의 기본값은 `rule_source=imported`, `state` 제외, `min-layer=L1` | 손으로 쓴 규칙과 기계가 넣은 규칙을 읽는 쪽에서 구분해야 한다. 상태는 장기 기억이 아니다 |
| **D22** | FTS5는 **external content**(`content='mem_accepted'`) + INSERT 트리거. 열 이름을 원본과 **똑같이** 맞춘다(`tags_json`) | contentless는 `rebuild`/`integrity-check`가 없다. 열 이름이 다르면 `rebuild`가 죽는다(V04) |
| **D23** | 뷰에 `datetime('now')` 를 넣지 않는다. `now`는 **항상 파라미터** | 뷰가 시계를 읽으면 테스트가 재현 불가능해진다(V03) |
| **D24** | `--now`를 `intake`/`gc`/`drift`/`history`/`export-bridge`에 둔다(재현용). 판정을 바꾸지 않고 **만료 비교만** 재현한다 | TTL·만료 테스트에 시계 주입이 필요하다. 대신 `MEM_INTAKE_NOW` 같은 **환경변수는 만들지 않는다**. 만료를 비교하는 명령이 늘면 `--now`도 같이 늘린다(V44) |

### 0.6 TECH_COMBO 스펙과 갈라지는 지점 (모두 의도적)

1. **명령 표면을 9개로 줄였다.** TECH_COMBO의 `add`·`query`·`view render`·`orphans`·`ttl-sweep`·`stats` 중 ① `add`는 `intake`의 단건 형태로 ② `query`는 `history --match`로 ③ `stats`는 `history --stats`로 흡수했고 ④ `view render`는 **`bridge-mem`의 렌더**와 중복이라 버렸고 ⑤ `orphans`는 v1 범위 밖이다(§15.2). brief가 정한 9명령(`intake`·`drift`·`gc`·`history`·`verify-chain`·`export-bridge`·`selftest`·`doctor`·`init`)이 정본이다.
2. **`export --for bridge-mem` → `export-bridge --for bridge-mem`.** brief의 서브커맨드 이름을 따랐다(`export` 별칭은 만들지 않는다 — 표면을 늘리지 않는다).
3. **`facts` 테이블 하나 → `mem_candidates`/`mem_accepted`/`mem_rejected` 3표.** TECH_COMBO의 `facts`는 `retired_at`을 UPDATE하는 구조였고, append-only 계약과 모순이다(V01). 입력(후보)과 결과(사실/비채택)를 나누면 "거부된 후보"가 사라지지 않는다.
4. **`DUPLICATE`/`SUPERSEDED`를 `mem_rejected`에 넣는다**(`severity` = INFO/WARN/BLOCK). 세 번째 결과표를 만들지 않으면서 `candidate_id UNIQUE`로 "후보 하나 → 결과 하나" 불변식을 지킨다.
5. **TTL 기본값을 정했다.** TECH_COMBO는 "fact는 짧은 TTL, state는 1일 이하"만 적었다. 여기서는 kind별 기본/상한을 표로 고정한다(§5.4). 값은 **우리 데이터로 캘리브레이션 전**이며 그렇게 표시한다.
6. **`re_readable`을 선언 필드로 승격했다.** 문자열 패턴 추측만으로 거부하면 오탐이 지배한다. 후보 JSON의 `re_readable`이 있으면 **무조건** `RE_READABLE`이고, 패턴은 `state`에만 보조로 쓴다.
7. **`supersede`의 기본 모드를 `supersede`로 두되 `rule`은 예외**로 했다(D7). TECH_COMBO는 "같은 subject|kind면 supersede"라고만 적었다 — 규칙에 그대로 적용하면 위험하다.
8. **해밍 ≤ 3은 그대로 두되, 판정에서의 역할을 바꿨다.** 같은 슬롯은 해밍과 무관하게 대체이고, 해밍은 **주어가 다른 근접 중복**(주어 표류 탐지)에서만 쓴다(§6.6). "해밍 ≤ 3이면 중복"이라는 단일 규칙은 한국어 짧은 claim에서 오탐/미탐이 모두 크다.

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **해밍 임계 3은 검증되지 않은 출발값이다.** TECH_COMBO §7이 그렇게 적었다. 우리 claim 200~500건으로 재조정해야 한다(§15.3). 지금 값은 "명백한 재작성"만 잡도록 잡았다.
2. **문자 5-gram이 한국어에 최적인지 모른다.** 음절 단위라 조사 변화에 강하지만, 어미 변화가 큰 문장은 흔들린다. `sim.shingle=4`·`sim.algo=word_syllable`을 정책으로 열어 두었다(§6.3).
3. **`copy_ratio=0.85`도 캘리브레이션 전 값이다.** "인용을 그대로 옮긴 것"과 "짧게 요약한 것"의 경계는 데이터마다 다르다.
4. **`bridge-mem`의 `--from-json` 허용 키는 2026-12-11의 `bridge-mem/docs/PLAN.md` §5.4를 근거로 한다.** 구현이 계획과 다르면 `export-bridge` 출력은 **호출자가 매핑**해야 한다(스키마 `mi-bridge/1`은 우리 것이고, 상대 스키마는 우리가 고정하지 않는다).
5. **`bridge-mem`의 `ts`는 epoch ms(정수)다.** `verified_at`을 ms로 변환해 넣는다. 초 단위·ISO 문자열을 넣으면 상대가 거부하거나 잘못 읽는다.
6. **`bridge-mem`의 `rule_source`는 `user`/`imported` 둘뿐이다.** 기본 `imported`는 우리 판단이며, 읽는 쪽 렌더(`[PINNED RULES:IMPORTED]`)가 달라진다(D21).
7. **재조회 가능 주어 목록은 우리 어휘다.** 캘린더·택배·inbox·CI·날씨·가격·주식·배터리·걸음·위치·알림 개수를 넣었고, 사용자 환경의 도구 이름은 모른다. `--set gate.re_readable_subjects=[...]`로 넓힌다.
8. **파일 출처만 검증한다.** URL·메신저 대화·도구 출력을 출처로 쓰려면 파일로 떨궈야 한다(§15.1-6). 네트워크 0 원칙의 대가다.
9. **Windows에서 심볼릭 링크 생성은 개발자 모드/권한이 필요하다.** 해당 테스트는 `SKIP`이 아니라 **정션(어휘: reparse point)** 으로 대체 실행한다. 생성조차 불가한 환경은 `SKIP` + 사유 기록.
10. **TTL 만료는 시간 비교일 뿐이다.** "만료된 사실이 틀렸다"는 뜻이 아니다. `gc`가 은퇴시키는 것은 **수명 계약**이지 진위 판정이 아니다.
11. **체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만들 수 있다. `verify-chain --expect-head`로 **원장 밖에 고정한 머리**와 대조해야 그 경우가 잡힌다.
12. **FTS5가 없는 파이썬 빌드가 있을 수 있다.** 이 도구는 FTS5를 **필수**로 두고(`MI-S007`, exit 1) `doctor D02`가 미리 검사한다. LIKE 폴백은 후속이다(§15.2).

### 0.8 brief 5항목 대응표

| brief 항목 | 이 문서 위치 |
|---|---|
| 1. 개요·아키텍처 — 목적(쓰기 입구 게이트, 읽기는 `bridge-mem`), 3문 거부 코드, FTS5+SimHash 중복/대체, 층·TTL, `source_sha256` 드리프트, `export --for bridge-mem` 호환 JSONL | 헤더, §0.1~0.5, §1.2, §1.9, §2.1, §4.7, §5.4, §6, §7 |
| 2. SQLite DDL 전체 — `mem_candidates`·`mem_accepted`·`mem_rejected`·`mem_supersedes`·`mem_sources`·`mem_fts`(FTS5)·`audit_events`·`meta` + 인덱스/WAL/append-only 트리거/`mi-chain/1` | §4.1(전문 SQL), §4.2(식별·버전), §4.3(연결), §4.5(체인), 부록 D(ER·불변식) |
| 3. 판정 규칙·종료 코드 계약 — 3문, SimHash 해밍 중복/유사/대체(한/영 토큰화), 드리프트, TTL·승격·정리, 종료 코드 0/10/20/21/2 | §2.2, §3.1, §5.3·§5.4, §6.6, §7.2, §11.1 |
| 4. 모든 모듈·클래스·함수 시그니처·입출력 — `__init__`·`models`·`gate`·`simhash`·`drift`·`ledger`·`cli`·`selftest`·`doctor`, `bin/` 두 개, `tests/`, CLI 9명령+`--version` | §1.2, §3(모델), §4.4, §5.6, §6.8, §7.5, §8.9, §9.3 |
| 5. 보안·이식성·테스트 — 경로 봉인(`Path.as_uri()`, UNC/정션/symlink), FTS5 인젝션 방어, 대용량 상한, Windows, 테스트 상세 목록 | §10 전체, §12 전체(파일별 표, **총 388 케이스**) |

### 0.9 자체 적대적 감사 (v1.0 → v1.1 — 이 표가 정본)

> v1.0 초안을 쓰면서 **스스로 반증**한 결함 26건이다. 심각도: **CRITICAL** = 계약이 스스로 불가능한 상태를 요구하거나 게이트를 무력화한다, **HIGH** = 잘못된 판정·실제 우회·구현 불가, **MEDIUM** = 구현자를 잘못 인도하거나 판정을 흔든다. 모든 수정은 본문에 반영했고 "반영" 열이 그 위치다.

| id | 심각도 | 결함 | 증거 · 재현 | 반영 |
|---|---|---|---|---|
| **V01** | CRITICAL | TECH_COMBO의 `facts.retired_at`/`retired_reason`은 UPDATE를 요구하는데 §4.1은 `mem_accepted`를 append-only로 못박았다 → **은퇴가 불가능**하거나 트리거가 정상 동작을 막는다 | v1.0 DDL에 `UPDATE mem_accepted SET retired_at=…`을 실행 → `mem_accepted is append-only`로 ABORT | §4.1 은퇴 edge(`mem_supersedes`) · D3 · G21 |
| **V02** | CRITICAL | `candidate_id = sha16(raw_json)`를 PK로 두면 **같은 배치 파일 재실행**이 `UNIQUE`로 죽는다. 반대로 배치를 구분하려고 batch를 id에 넣으면 같은 후보가 매번 새 행이 된다 | 같은 JSONL로 2회 `intake` → 2회차 `IntegrityError` | §4.1 PK `(batch_id, seq)` · D4 · `T-LED-09` |
| **V03** | CRITICAL | 만료를 뷰에 넣으면 `datetime('now')`가 들어가 **같은 DB·같은 입력이 다른 결과**를 낸다(테스트 불가, `--now` 무의미) | `CREATE VIEW v_live AS … expires_at > datetime('now')`는 호출 시각에 따라 행 수가 바뀐다 | §4.1 뷰는 `v_current`만(시계 없음), 만료는 질의 파라미터 · D23 |
| **V04** | CRITICAL | FTS5 external content에서 FTS 열 이름(`tags`)이 원본 열 이름(`tags_json`)과 다르면 `INSERT INTO mem_fts(mem_fts) VALUES('rebuild')`가 **no such column으로 죽는다** | SQLite 3.46에서 재현 | §4.1 FTS 열 `claim, subject, tags_json` · D22 |
| **V05** | HIGH | TECH_COMBO의 `0 전부 수용 / 10 일부 거부 / 20 전부 거부`는 brief의 코드 계약(`20 REJECTED`)과 충돌하고, **일부 거부를 CI가 통과**시킨다 | 3건 중 1건 거부 → exit 10이면 `set -e` 스크립트가 성공으로 본다 | §2.2 최악값 규칙 · D18 |
| **V06** | HIGH | `rule`에 기본 supersede를 적용하면 **표현이 비슷한 새 규칙이 옛 금지 규칙을 조용히 은퇴**시킨다 — 게이트가 가장 지켜야 할 것을 게이트가 지운다 | 같은 subject에 "force push 금지" → "force push는 main만 금지" → 옛 규칙 은퇴 | §5.4 C507 · D7 |
| **V07** | HIGH | `state`에 TTL 상한이 없으면 "현재 상태"가 90일 살아남아 **413개 노트의 재현**이 된다 | `--ttl-days 90 --kind state` → v1.0은 통과 | §5.4 T603(clamp+WARN) · D10 |
| **V08** | HIGH | `quote` 필드가 "있으면 좋은 것"이면 `NO_PROVENANCE`가 **선언만 채우면 통과**한다(가짜 출처) | `--source /dev/null --quote "아무 말"` → v1.0 통과 | §5.4 Q3 인용 검증(원문 부분 문자열) · G14 · D13 |
| **V09** | HIGH | `--dry-run`이 원장을 읽지 않으면 중복·대체 판정이 **실제 실행과 달라진다**(CI 미리보기가 거짓말) | dry-run에서 `C503`이 안 나오고 실제 실행에서 나옴 | §8.4 dry-run은 읽고 쓰지 않는다 · `T-CLI-07` |
| **V10** | HIGH | `verified_at`을 선택으로 두면 TTL 기준점이 없어 `expires_at`을 계산할 수 없고, "언제 확인했나"가 사라진다 | `verified_at` 없이 `ttl_days=90` → 만료 시각 미정 | §3.2 필수화, 기본 `now` + `W802 verified_at_assumed` · D14 |
| **V11** | HIGH | `supersedes` 대상 검증이 없으면 **없는 id·이미 은퇴한 id·다른 kind**를 가리켜도 통과해 edge가 고아가 된다 | `--supersedes deadbeefdeadbeef` → v1.0은 edge만 씀 | §5.4 X407~X409 · `I904` |
| **V12** | HIGH | `--strict`가 판정을 바꾸면 같은 입력이 원장에 다른 결과를 남긴다(멱등 붕괴) | 1회차 normal, 2회차 `--strict` → 같은 배치인데 다른 exit | §2.2 strict는 exit만 · D19 |
| **V13** | HIGH | FTS `MATCH`에 사용자 claim을 그대로 넣으면 `NEAR(`, `"`, `*`, `-`, `OR` 같은 **FTS5 문법이 주입**되어 오류·과검색이 난다 | `claim="a NEAR/2 b"` → `fts5: syntax error` 또는 다른 결과 | §10.4 `build_match_query` · G16 |
| **V14** | HIGH | `source.path`를 `root` 밖에서 읽으면 **개인 파일·자격증명 파일**을 인용 검증이라는 이름으로 읽는다 | `--source /etc/passwd --quote root` → v1.0은 읽음 | §10.2 봉인 · G15 |
| **V15** | MEDIUM | `mem_sources`에 `last_seen_at`/`seen_count`를 두면 append-only와 충돌한다(카운터 갱신) | `UPDATE mem_sources` → 트리거 ABORT 또는 카운터 없음 | §4.1 불변 `(source_id, sha256)` 행, 관측 수는 `mem_accepted` 조인 |
| **V16** | MEDIUM | `expires_at`을 KST 로컬 문자열로 저장하면 문자열 비교가 시간대에 따라 틀린다 | `2026-12-11T09:00+09:00` vs `2026-12-11T00:00Z` 비교 | §3.5 저장은 UTC `…Z` 고정, 표시만 KST · `T-PORT-05` |
| **V17** | MEDIUM | `--supersedes`와 동일 claim 조합이 **재검증인지 중복인지** 미정의 | 같은 claim + 새 verified_at + supersedes → v1.0은 판정 불가 | §5.4 C502 `REVERIFIED`, id가 같으면 `C503` · `T-DUP-12` |
| **V18** | MEDIUM | `layer_req`가 `kind`와 안 맞아도(규칙을 L0로) 통과하면 층 통계·export가 오염된다 | `kind=rule, layer=L0` → v1.0 통과 | §5.4 X403 허용표 |
| **V19** | MEDIUM | `mem_rejected`에 `UNIQUE(candidate_id)`가 없으면 같은 후보가 두 결과(PK 없음)로 남을 수 있다 | 배치 경쟁에서 후보 1건이 2행 | §4.1 UNIQUE · `I905` |
| **V20** | MEDIUM | `batch_id`에 사용자 지정을 허용하면 **다른 내용의 두 배치**가 같은 id로 재생되어 2번째가 사라진다 | `--batch-id X` 두 번(내용 다름) → 2번째 `replayed` | §8.4 `--batch-id`는 UNIQUE, 내용 다르면 `MI-V007` |
| **V21** | MEDIUM | `history`가 기본으로 만료·은퇴 행을 보여 주면 "살아 있는 사실만" 계약과 모순되고, 반대로 전부 숨기면 감사가 안 된다 | 기본 조회에 만료 fact 12건 포함 | §8.5 기본 `--live`, `--expired`/`--retired`/`--all` |
| **V22** | MEDIUM | `export-bridge`가 `state`를 내보내면 장기 기억에 **6시간 뒤 틀릴 사실**이 박힌다 | `state` 12건 export → 다음 주에 전부 거짓 | §4.7 `--include-state` 명시 없으면 제외 · D21 |
| **V23** | MEDIUM | `summary`(bridge-mem) 상한 2,000자와 claim 상한이 다르면 export가 상대에서 **`BM-E101`로 죽는다** | 2,400자 claim → bridge-mem `summary` 길이 초과 | §5.4 X402 claim ≤ 2,000 |
| **V24** | MEDIUM | `--now`를 아예 없애면 TTL 테스트가 `sleep`을 쓰거나 시계를 흉내 내야 한다(느리고 불안정) | 만료 테스트가 실제 시계에 의존 | §8.1 `--now`(재현용) · D24 |
| **V25** | MEDIUM | `simhash`를 claim 원문으로 계산하면 **NFKC·대소문자·전각/반각 차이**로 같은 문장이 다른 해시를 갖는다 | `ＡＢＣ１２３` vs `abc123` → 다른 simhash | §6.1 `normalize_for_sim` 선행 |
| **V26** | MEDIUM | `gc`가 만료마다 은퇴 edge를 쓰면 **하루 수십 개의 무익한 edge**가 체인에 쌓여 `verify-chain` 비용과 노이즈만 늘어난다. 만료는 `expires_at`으로 **계산**되므로 edge 없이도 "살아 있지 않음"이 성립한다 | 시간당 gc → 하루 24개 edge, 그중 0건이 정보를 준다 | §8.5 gc 기본은 **보고 전용**, `--retire-expired`(유예 7일)·`--apply-promotions`만 쓴다 · G18 |

- **감사 후 재확인(작성 중 실측, 2026-12-11)**: ① §4.1 DDL 전문을 **SQLite 3.46.1**(Python 3.12.16)에서 실행 → 표 9 + FTS5 1 · 뷰 4 · 트리거 **20개** 생성 확인 ② `INSERT INTO mem_fts(mem_fts) VALUES('rebuild')`와 `'integrity-check'` 성공(V04 수정 확인) ③ `UPDATE mem_accepted`·`DELETE mem_supersedes`가 `append-only`로 ABORT ④ TTL CHECK 3종(`ttl 없이 expires`·`expires 없이 ttl`·`expires < verified`) 거부 ⑤ `mem_rejected`의 `REJECT + severity WARN` 거부 ⑥ 부록 B JSON 파싱 성공 ⑦ 테스트 합계 **359**(v1.1 시점 — v1.2 감독 후 **388**: §0.9.2) ⑧ `T-` id·§번호 상호참조 전수 grep.

### 0.9.1 2차 감독 감사 (v1.1 확정 전 — 이 표가 정본)

> §0.9가 "쓰면서 스스로 반증한" 결함이라면, 이 표는 **계약을 구현자 입장에서 다시 실행해 본** 감독 감사다. DDL은 SQLite 3.46.1에서 **실제로 INSERT해 재현**했고, 각 항목의 증거는 재현 SQL·테스트 id다. 심각도 기준은 §0.9와 같다.

| id | 심각도 | 결함 | 증거 · 재현 | 반영 |
|---|---|---|---|---|
| **V27** | CRITICAL | `candidate_id = sha16(raw_json)`은 **내용 기반**인데 `mem_candidates.candidate_id`·`mem_rejected.candidate_id`가 **전역 UNIQUE**다. 같은 후보가 **다른 배치**로 다시 들어오면(가장 흔한 "고쳐서 다시 넣기") UNIQUE 충돌로 **MI-L009(21)** 이 난다 → G10("같은 사실 다시 넣으면 `C503` exit 0")이 구현 불가능 | 같은 후보 JSON을 `b-aaaaaaaa`·`b-bbbbbbbb` 두 배치에 INSERT → `UNIQUE constraint failed: mem_candidates.candidate_id` | §4.1·§4.2 `candidate_id = sha16("cand␟batch_id␟seq")`(**배치 스코프**) · G10 |
| **V28** | CRITICAL | `by_claim`·슬롯 채널이 **live 행만** 본다. 그런데 사실 id에 `verified_at`이 들어가므로, **은퇴·만료된 행과 같은 claim·같은 verified_at**을 다시 넣으면 어느 채널에도 안 걸리고 `mem_accepted.id` PK 충돌로 **MI-L009(21)** 이 난다(T-DUP-20이 기대하는 `C502`도 이 경로에서는 불가능) | 은퇴/만료 행과 동일 id로 INSERT → `UNIQUE constraint failed: mem_accepted.id` | §6.6 **행 0**(동일 id 채널) · §6.5 채널 ⓪ · T-DUP-20 |
| **V29** | HIGH | `doctor --fix-fts`가 `kind='rebuild_fts'` 감사 이벤트를 쓰는데 `audit_events.kind` CHECK 목록에 없다 → `--fix-fts`가 **ABORT**로 죽는다("유일한 파괴적 동작"이 복구 불가) | `INSERT INTO audit_events(kind='rebuild_fts')` → `CHECK constraint failed: kind IN (...)` | §4.1 kind 목록에 `rebuild_fts` · §9.1 |
| **V30** | HIGH | `D09①`(슬롯 불변식)이 **만료를 세지 않는다**. 만료된 행에 같은 슬롯의 새 행이 생기는 것은 정상인데(만료는 edge가 아니다) doctor가 **I903 FAIL(21)** 을 낸다 → 정상 운용이 원장 불량으로 보인다 | 만료 행 + 새 행을 같은 슬롯에 두고 D09① 실행 → 2행 반환 | §9.1 D09①에 `expires_at` 필터 · `v_slot_unretired` 이름·주석 |
| **V31** | HIGH | `check_q1`이 `c.subject_key`를, `check_q2`가 `c.claim_norm`을 읽는데 **`Candidate`에 그 속성이 없다**(각각 함수 `subject_key(c.subject)`와 `key.claim_norm`). 그대로 옮기면 `AttributeError` | §5.4.2·§5.4.3 코드 vs §3.2 dataclass | §5.4.2·§5.4.3 코드 수정 |
| **V32** | HIGH | `--allow-coexist`가 `admission`에만 전달되고 **`decide_conflict`에는 도달하지 않는다**. `C501`은 `ConflictResult`로 나오므로 `downgrade()`(finding 전용)도 닿지 않는다 → `C501→C508` 우회가 **죽은 기능** | `conflict_mode=reject` + `--allow-coexist` → `C501` 유지 | §5.4.6 `decide_conflict(..., allow_coexist)` · §5.8 · §5.4.7 |
| **V33** | HIGH | 정책 키 5개가 **코드에서 읽히지 않는다**: `gate.min_quote_chars`(T-Q3-11이 요구), `sim.min_claim_chars`(§6.4가 약속), `dedupe.exact_claim_check`, `dedupe.slot_check`, `gate.allow_coexist` → G12("모든 임계는 정책 키") 위반이고, 키를 바꿔도 판정이 안 변한다 | grep: 다섯 키 모두 §5.4 코드에 등장하지 않음 | §5.4.3·§5.4.4·§5.4.6에서 구현, `slot_check`는 **정책에서 삭제**(슬롯 검사는 불변식이라 끌 수 없다) |
| **V34** | HIGH | `export-bridge`의 `--min-layer` 기본 `L1`이 **SQL에 없다**. L0 사실이 그대로 나가고 `skipped.layer` 카운트도 계산할 수 없다 | §4.7 SQL에 layer 조건 없음 | §4.7 layer rank 조건 · `max_records+1` 초과 검출 |
| **V35** | HIGH | `verify-chain`이 깨진 체인에 **20**을 내는데, 같은 조건이 `intake`에서는 `I901=21`, `doctor D10`도 21, `--expect-head`도 21이다 → 같은 사실이 명령마다 다른 코드 | §8.3 표 vs §3.4·§9.1 | §8.3·§8.6 **손상=21**, partial=10 유지 · T-CLI-15 |
| **V36** | HIGH | `X406`(구조)이 `rule`·`trap`·`state`의 금지 신뢰도까지 잡는다. 구조가 먼저 도니 **Q305가 영원히 발화하지 않고**, brief의 3문③ 거부 코드가 `Q305`가 아니라 `X406`으로 나온다(§5.4.4의 "분담" 계약 위반) | `rule + inferred` → X406에서 BLOCK, Q3 미실행 | §5.4.1 X406 범위를 `plan`·`preference`·`fact`로 한정 · §5.3 |
| **V37** | HIGH | `fact L0`의 기본 TTL은 `ttl.default_days.fact=90`인데 상한은 `fact_l0=7`이다. 기본값 경로가 `X405`로 **거부**되어 T-STR-28(`통과, TTL 7일`)과 모순이고, "해석 없는 관찰"을 넣을 수 없다 | `kind=fact, layer=L0`(ttl 미지정) → X405 | §5.4.5 **기본값은 상한으로 클램프**, 명시값만 X405 |
| **V38** | HIGH | `T-Q1-08`의 기대가 틀렸다: `parcels.tracking`은 토큰 `tracking`이 어휘에 있으므로 **Q102**다("복수형이라 통과"가 아니다) | `subject_key="parcels.tracking"` → 토큰 {parcels, tracking} | §12.2 T-Q1-08을 `parcels.count`로 교체 |
| **V39** | HIGH | `T-Q2-12`의 설정이 **불가능**하다: `Q201`은 인용이 있어야 나오고 `Q301`은 인용/경로가 없어야 나온다 | 두 코드가 동시에 성립할 수 없다 | §12.2를 `X401 + Q201`(단축 평가)로 교체 |
| **V40** | HIGH | `T-SEC-01`(`--source /etc/passwd` → `MI-S002`)이 §2.4·G14·Q303과 모순이다. `--source`는 **후보의 출처**이므로 봉인 위반은 **Q303 거부(20)** 이고, `MI-S002`는 입력 파일(`--from-json`)의 규칙이다 | 같은 성격의 T-SEC-02~05가 모두 `Q303` | §12.2 T-SEC-01을 `Q303`(sealed)로, T-SEC-06/07은 "직접 호출 시 `MI-S003` / `intake` 경유 시 `Q303`"로 명시 |
| **V41** | HIGH | `audit_events.subject`가 `NOT NULL AND length 1..200`인데 `init`·`verify`·`export`·`doctor`·`gc` 이벤트에는 **주어가 없다**. 규약이 없으면 그 이벤트들이 CHECK로 죽는다 | `subject=''` INSERT → `CHECK constraint failed` | §4.1 주석 + §4.4 `append_audit` sentinel **`'-'`** |
| **V42** | HIGH | `verify-chain --expect-head`가 `limit`으로 **머리까지 못 본** partial 검증에서도 비교한다 → 정상 원장이 `MI-L011`로 실패 | `limit=2`, 전체 10행, 정상 head → 불일치 | §8.6 `--expect-head`는 **전체 커버리지**를 요구(`--limit` 부족 시 `MI-U004`) |
| **V43** | MEDIUM | UTC 형식 CHECK이 `length(...)=20`뿐이다. `"2026-12-11 00:00:00Z"`(공백 구분)도 통과해 **문자열 비교가 시간 비교라는 전제**가 깨진다(V16의 재발) | 위 문자열로 `mem_candidates` INSERT 성공 | §4.1 `GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'` |
| **V44** | MEDIUM | `--now`가 `history`·`export-bridge`에 없어 **만료 판정이 재현 불가**하다(T-LIFE-16/17, T-EXP-12가 실제 시계에 의존) | 같은 원장·다른 날짜 → 다른 결과 | §0.5 D24·§8.1·§8.2 확장 |
| **V45** | MEDIUM | §5.2-4가 `truncated_findings`를 `Verdict`에 남기라고 하는데 **필드가 없다** | §3.3 dataclass | §3.3 필드 추가 |
| **V46** | MEDIUM | §6.6 제목은 "표 15행"인데 실제 14행이고, §14·부록 E도 "결정표 15행"을 단언한다 | 행 1~14 | 행 **0** 추가(동일 id) → 15행 · T-DUP 참조는 그대로 |
| **V47** | MEDIUM | `test_policy.py`(16)가 §12.1·§13에는 있는데 **§1 구조에 없다** → 파일 19개 vs 18개. 또 D11은 "44코드", 다른 곳은 45, "표 10"과 "표 9+FTS 1"이 혼용 | §1 tree vs §12.1 | §1 tree에 추가 · D11 **45** · 표기 통일 |
| **V48** | MEDIUM | §1.6 `__init__`이 `decide_conflict`를 **두 번** import하고, `Verdict`·`Candidate`를 `gate`에서 가져오는데 정의는 `models`·`gate`에 흩어져 있다(§1.2 위반) | §1.6 코드 | 중복 제거 + `models`에서 `Verdict`·`Candidate`·`Provenance` import |
| **V49** | HIGH | `mem_candidates.source_sha256`에 **후보가 선언한** 해시를 쓰면, `Q304`(선언≠실제)로 거부된 후보의 FK `(source_id, source_sha256) → mem_sources`가 **깨져 배치 전체가 롤백**된다(거부 판정이 21이 된다). 선언값은 검증 입력일 뿐 원장의 사실이 아니다 | 선언 `sha256`을 임의값으로 두고 `Q304` → `FOREIGN KEY constraint failed` | §5.6 9단계·§4.4 `record_batch` 2: **원장에는 언제나 검증된 실제 해시**, 선언값은 `raw_json`·`findings_json`에만 |
| **V50** | MEDIUM | §4.6의 SQL은 `(:kind IS NULL OR a.kind = :kind)`를 쓰는데 바로 아래 주석은 "그렇게 하지 않는다"고 말한다. `IN (:kinds)`는 SQLite가 시퀀스 바인딩을 하지 않아 **그대로는 실행되지 않는다** | 주석과 SQL 불일치 | §4.6 주석을 "예시는 가독용, 구현은 동적 WHERE"로 · §4.7 placeholder 확장 |
| **V51** | MEDIUM | 부록 C.2는 "18개 중 11개 한국어"인데 실제 **16줄·한국어 6개**다 | 목록 직접 세기 | 부록 C.2 수정(16/6) |
| **V52** | MEDIUM | `sim.algo`(`char_syllable`)·`sim.bits`(64 외) 를 받아도 코드가 **아무 일도 하지 않는다**. 받아만 놓고 무시하는 키는 거짓 계약이다 | 정책에 `algo="char_syllable"` → 판정 동일 | §3.6 v1 허용값 검증(`char`/`64`) — 다른 값은 `MI-P002` |
| **V53** | MEDIUM | `sim.min_claim_chars`(12)가 §6.4에서 "짧은 claim은 근접 판정을 생략"의 근거로 적혔는데 `decide_conflict`에 그 가드가 없었다(11자 claim이 행 10~13을 그대로 탄다) | 11자 claim + 해밍 3 → `C504` | §5.4.6 4단계 `short` 가드 · §6.6 각주 |
| **V54** | MEDIUM | `T-Q2-07/08`이 `min_shingles` 경계를 기대했지만 8~11자 claim의 shingle은 4~7개로 **경계에 걸리지 않는다**(가드는 `min_claim_chars`가 먼저 막는다) | 8자 claim → shingle 4 ≥ min_shingles 4 | §12.2를 `min_claim_chars` 경계로 수정 |
| **V55** | MEDIUM | `mem_candidates`에 `source_id`는 있고 `source_sha256`은 NULL인 행이 FK를 **강제하지 않아**(SQLite MATCH SIMPLE) “검증 안 한 출처”가 생길 수 있다. 또한 `state`가 경로만 주고 인용을 비우면 빈 인용이 `'' in text == True`로 **검증 없이 통과**해 출처가 기록된다 | `quote=""` → 부분 문자열 검사가 항상 참 | §5.4.4 빈 인용은 읽지도 기록하지도 않는다 · §5.6 · (Q301은 8자 미만 거부) |
| **V56** | MEDIUM | 같은 내용을 **다른 `--batch-id`** 로 다시 넣으면 `find_batch`(id 조회)가 못 찾아 **두 번째 배치 행**을 만든다 — 사실은 `C503`로 중복되므로 무해하지만 "같은 판정이 두 번 기록된 원장"이 남는다 | 같은 내용·다른 id → `mem_batches` 2행 | §2.5·§4.4 `find_batch(…, content_sha256=…)` — 내용 일치 시 재생 + 경고 `batch_id_differs` |
| **V57** | CRITICAL | `gc --apply-promotions`의 승격·강등은 **새 행을 만드는데**, `fact_id`에 층·TTL이 없어서 같은 claim·같은 `verified_at`의 새 행은 **old_id와 같은 id**가 된다 → PK 충돌(`MI-L009`)로 **승격이 성공할 수 없다** | 승격 1건 실행 → `UNIQUE constraint failed: mem_accepted.id` | §2.6·§4.4 `promote_fact`: 새 id = `sha16(relation␟old_id)` |
| **V58** | MEDIUM | §0.1 G7·§1.9·§14가 export 키를 "허용 키 집합과 **정확히 같다**"고 적었지만, 상대의 허용 키는 9개(`session_id`·`vector` 포함)이고 우리는 7개만 쓴다 — **부분집합**이 맞는 서술이다. 또한 상대 스키마는 `kind != 'rule'`에 `rule_source='user'`·`rule_topic=NULL`을 강제한다(`bridge-mem/docs/PLAN.md` §5.1-11·§5.4로 확인) | `bridge-mem add`에서 `decision` 노트에 `rule_source='imported'` → `BM-U003` | G7·§1.9·§14 문구를 **부분집합**으로 · `rule_source`는 `kind='rule'` 줄에만(D21) |

- **2차 감사 후 실측 재확인(2026-12-11, SQLite 3.46.1)**: ① 수정 DDL 전문 실행 → 표 9 + FTS5 1 · 뷰 4 · 트리거 20 ② `candidate_id` 배치 스코프로 두 배치 INSERT 성공 ③ 동일 id 재입력이 **행 0(C503)** 으로 판정(스키마 충돌 없음) ④ `kind='rebuild_fts'`·`subject='-'` INSERT 성공, `subject=''` 거부 ⑤ 잘못된 시각 형식(`2026-12-11 00:00:00Z`) 거부 ⑥ D09①이 만료 행을 세지 않음 ⑦ `rebuild`/`integrity-check` 성공 ⑧ 부록 B JSON 파싱 ⑨ 테스트 합계 **359**(v1.1 시점) ⑩ `T-` id 전수 grep(누락 0) ⑪ `§`·`MI-` 코드 상호참조 전수 grep(누락 0) ⑫ `CATALOG` 45 · 요약표 45 일치.

### 0.9.2 구현 감독 감사 (v1.1 → v1.2 — 이 표가 정본)

> 구현물(`mem_intake/*.py`, `bin/`, `tests/`)을 **실제로 실행해** 찾은 결함이다. 재현은 모두 이 환경(Python 3.12.16 · SQLite 3.46.1 · Linux)에서 했고, 각 항목에 회귀 테스트 id를 달았다. 심각도 기준은 §0.9와 같다.

| id | 심각도 | 결함 | 증거 · 재현 | 수정 |
|---|---|---|---|---|
| **V59** | HIGH | **빈 `audit_events` + `chain_len=0` 이면 체인이 "정상"**이었다(T_CHAIN_14는 chain_len을 둔 경우만 봤다). `init`은 언제나 init 이벤트를 쓰므로 빈 체인은 정상 상태가 아니고, 이 구멍은 "원장을 통째로 비우고 `chain_len`을 0으로 맞춰 처음 쓰는 기억을 만드는" 우회였다 | 트리거를 지우고 `DELETE FROM audit_events` + `UPDATE meta SET value='0' WHERE key='chain_len'` → `verify_chain` ok, `verify_tail` skipped, `intake`가 새 체인 시작 | §4.5 검증 ③을 **`COUNT(*) > 0` 필수**로 · `verify_tail`도 빈 체인 = `empty` · T_CHAIN_15/16 |
| **V60** | HIGH | `intake`가 테일 검증을 **별도 `mode=ro` 연결**에서 하고 기록은 **또 다른 rw 연결**에서 했다. 그 사이에 원장을 갈아치우면 검증은 옛 원장을, 기록은 새 원장을 본다 — §10.10이 약속한 "BEGIN IMMEDIATE 안에서 테일 확인·쓰기를 함께"가 지켜지지 않았다 | `verify_tail`(ro) → 파일 교체 → `record_batch`(rw) 순서로 재현 | §4.4 `record_batch(verify_tail_n=…, expect_head=…)` — **쓰기 트랜잭션 안에서** `_verify_tail_con`/`_verify_chain_con` · T_CHAIN_17 |
| **V61** | HIGH | DDL CHECK를 벗어난 **거부된 후보**가 배치를 죽였다: `--ttl-days -3`(또는 `9999`)은 `X405`로 REJECT 되지만 `mem_candidates.ttl_days`의 CHECK(0~3650)에 걸려 `MI-L009`(21)로 **배치 전체가 훌백**됐다. "기억이 틀림(20)"이 "원장 오류(21)"로 보인다(V49와 같은 계열) | `intake --ttl-days -3 …` → `CHECK constraint failed: ttl_days` | §4.4 `_ttl_store()` — CHECK 범위 밖 값은 **NULL로 저장**(원문은 `raw_json`) · T_LED_27 |
| **V62** | HIGH | `bin/mem-intake.cmd`가 `%*`를 **괄호 블록 안에서 두 번** 확장했다 — 인자에 따옴표·`&`·`^`가 섞이면 블록 재파싱으로 깨진다(괄호가 군형이 맞지 않는 인자도 마찬가지) | §1.4 v1.1 런처 | §1.4 런처를 `%*` **1회·블록 밖**으로 · T_PORT_06(강화: `%*` 1회·괄호 깊이 0·CRLF뿐) |
| **V63** | HIGH | **FIFO(명명 파이프)** 를 출처로 주면 `read_source`가 `read_bytes()`에서 **영원히 블록**됐다. `resolve_input`이 디렉터리만 간지하고 `stat.S_ISREG`를 보지 않았다(장치·소켓도 같은 경로) | `mkfifo root/pipe.md` → `read_source` 3초 타임아웃 초과 | §10.2 `resolve_input`·`read_source`가 **일반 파일(S_ISREG)** 만 받는다(`MI-S002`/`not_a_file`) · T_SEC_21 |
| **V64** | HIGH | **`verify-chain --limit 0\|-1`이 "chain ok partial"(0/10)** 로 통과해 **아무것도 검증하지 않은 실행**이 성공으로 보였다(계약은 1~1,000,000) | `verify-chain --limit 0` → `checked 0/3`, exit 0 | §8.6 `--limit` 범위 검증(`MI-U004`) · T_CLI_23 |
| **V65** | MEDIUM | `verify-chain --expect-head`가 **손상+partial**에서 `MI-U004`(2, "--full을 주세요")를 먼저 냈다 → 깨진 체인이 "사용법 오류"로 보였다(V35의 재발) | `DELETE seq=2` → `--expect-head` → exit 2 | §8.6 **손상 검사(21)를 partial 검사보다 먼저** · T_CHAIN_18 |
| **V66** | MEDIUM | `--expect-head`의 **64 hex 형식 검증이 없어** 오타가 원장 교체(`MI-L011`, 21)로 보였다 — 무결성 사고와 사용법 오류의 구분이 사라진다 | `--expect-head zz` → exit 21 | §8.4·§8.6 `MI-U004` · T_CLI_24 |
| **V67** | MEDIUM | `export-bridge --min-layer`/`--since`/`--kinds`가 **검증 없이 SQL에 들어갔다**: `L9`·`l1`은 조용히 **다른 계층**으로 비교되고(rank 기본 3), `--since garbage`는 **전부 제외**, `--since 2026-01-01`(날짜만)은 **문자열 비교**로 다른 날짜와 섞였다 | `--min-layer l1` → 전 계층 내보냄 / `--since garbage` → 0건 종료 0 | §8.6 `LAYERS`·`parse_ts` 검증 · T_CLI_25/26/33 |
| **V68** | MEDIUM | `history --kind zzz`·`--layer L9`가 **조용한 0건**을 냈다(오타가 "기억이 없다"로 보인다). `drift --only DR999`도 조용히 전부 걸러졌다 | 위 명령 → exit 0, rows 0 | §8.5 `MI-U004` · T_CLI_27/28 |
| **V69** | MEDIUM | `drift --reverify-id <없는 id>`가 **`MI-L009`(21)** — 원장 쓰기 충돌 코드를 "사용법 오류"에 재사용해 마치 무결성 사고처럼 보였다 | `--reverify-id zzzz` → 21 | §8.5 **`MI-U004`(2)** · T_CLI_29/T_DR_21 |
| **V70** | MEDIUM | `locate_quote`가 **줄 수에 선형이지만 상수가 큰** 알고리즘이었다: 줄마다 정규화 사본을 만들어 4MiB 개행 파일에 **5.6초·수백 MB**, 8MiB면 11초+ (인용 재탐색은 해시가 바뀐 **모든** 원문에 대해 돌아간다) | `open("\n"*4MiB)` → 5,653ms | §10.6·§7.4 `drift.max_quote_scan_lines`(기본 200,000) — 넘으면 **존재만** 판정(더 관대한 방향)·줄 번호 생략 · T_SEC_22 |
| **V71** | MEDIUM | 승격 제안이 **드리프트를 보지 않았다**. §2.6의 조건에는 "드리프트 없음"이 있는데 `promotion_candidates`는 그것을 확인하지 않아 **근거가 사라진 사실이 L2로 승격**될 수 있었다 | `DR702` 사실 + 쓰기 3·출처 2 → `gc`가 PROMOTE 제안 | §2.6 `gc`가 승격 후보의 드리프트를 스캔해 제외 · T_LIFE_21 |
| **V72** | MEDIUM | `drift`가 §7.2·§8.3이 약속한 **새 원문 버전의 `mem_sources` 기록**을 하지 않았다 → "언제 원문이 바뀌었나"가 사라지고, `drift` 감사 이벤트도 없었다 | 원문 변경 후 `drift` → `mem_sources` 1행뿐 | §7.2·§8.3 변경된 원문 버전 + `kind='drift'` 감사(별도 rw 트랜잭션, 실패는 `source_record_skipped` 경고) · T_DR_19/20 |
| **V73** | MEDIUM | `--now`가 정책 `time.local_offset_minutes`를 **무시하고 540분으로 하드코딩**됐다(오프셋 없는 `--now` 날짜/시각만 해당). G12("정책이 코드를 이긴다")에 어긋나고 다른 시간대 정책이 조용히 무시됐다 | `--now 2026-12-10 --set time.local_offset_minutes=0` → 540분으로 해석 | §8.1 `_g_now()` — 정책 로드 후 재해석 · T_CLI_32 |
| **V74** | LOW | `rule_topic` 64자 절단이 **조용했다**(§4.7·§11.2는 경고 `rule_topic_truncated`를 약속) | 137자 주어 rule 내보내기 → 경고 없음 | §4.7 `notes` → `warnings` · T_EXP_15 |
| **V75** | LOW | 식별이 `empty`(0바이트/빈 스키마)인데 **`MI-L001`(파일 없음)** 로 보고됐다(계약은 `MI-L002`) — `MI-L002`는 표에만 있고 구현에서 한 번도 쓰이지 않았다. 또 `--json` 오류 판정이 `sys.argv`를 읽어 **프로그램적 호출**에서 채널이 틀렸고, `parse_ts` 오류 메시지가 **입력 전문**을 되울렸다(100KB 입력 → 100KB 오류) | 0바이트 DB · `cli.main(["history","--json",…])` · `parse_ts("z"*100000)` | §3.4 `_require_ledger`(L001/L002 구분)·`_ARGV`·`_short()` · T_CLI_30/T_SEC_23 |
| **V76** | MEDIUM | 깊이 중첩된 JSON(10만 `[`)이 `json.loads`의 **`RecursionError`** 를 일으켜 `MI-X001`(1, 내부 오류)로 나갔다 — 사용자 입력 오류가 내부 버그처럼 보이고, `MI-V006`(2) 계약과 어긎난다(`RecursionError`는 `ValueError`가 아니다) | `deep.json` = `"["*100000 + "]"*100000` → exit 1 `MI-X001` | §4.4 `parse_batch`·`_read_input`·`load_policy`·`_apply_sets`가 `RecursionError`를 `MI-V006`/`MI-P001`로 변환 · T_SEC_24 |

- **감독 후 실측 재확인(2026-12-11)**: ① 테스트 **388**(파일별 합 일치) ② `PYTHONDEVMODE=1 -W error::ResourceWarning`로 9명령+`--version` 30회 실행 → **누수 0 · 트레이스백 0** ③ 무작위 인자 퍼즈 610회 → **미정의 종료코드 0 · 트레이스백 0** ④ `bridge-mem add --from-json`에 `export-bridge` 출력물을 실제로 넣어 **수용(committed=True)** 확인(T_EXP_16) ⑤ 봉인 우회 27종(`..`·절대·UNC·드라이브·`\\?\`·심볼릭·FIFO·URL) 전수 거부 ⑥ 체인 변조 12종(꼬리 삭제·구멍·전체 삭제±`chain_len`·detail/entry/prev 변조·`chain_len` 상하 변조·seq 재작성) 전수 탐지.

---

## 1. 저장소 구조

```
mem-intake/
├── README.md                       # 구현 시 작성(이 단계에서는 만들지 않는다)
├── pyproject.toml
├── .gitignore
├── .gitattributes
├── bin/
│   ├── mem-intake                  # POSIX/Python 런처
│   └── mem-intake.cmd              # Windows 런처 (-X utf8, py -3 폴백)
├── docs/
│   ├── PLAN.md                     # 이 문서 (유일한 산출물)
│   ├── ARCHITECTURE.md             # 구현 시: 파이프라인·상태·ER 한 장
│   └── RUNBOOK.md                  # 구현 시: "REJECTED일 때 5분 절차"
├── mem_intake/
│   ├── __init__.py                 # __version__, 공개 API 재수출
│   ├── __main__.py                 # python -m mem_intake
│   ├── models.py                   # 상수·Enum·dataclass·예외·종료 코드 표 (내부 import 0)
│   ├── gate.py                     # 3문·구조·TTL·중복/대체 판정 + Report 조립
│   ├── simhash.py                  # 정규화·5-gram shingle·64bit simhash·해밍·후보 채널
│   ├── drift.py                    # source 재해시·인용 재탐색·고칠 목록
│   ├── ledger.py                   # SQLite WAL·DDL·append-only·mi-chain/1·history·export
│   ├── cli.py                      # argparse·9명령(+init·version)·오류→종료코드·렌더
│   ├── doctor.py                   # D01~D18
│   ├── selftest.py                 # S01~S12
│   └── data/
│       ├── policy.default.json     # 기본 정책(정본, 부록 B)
│       ├── re-readable.txt         # 재조회 가능 주어 어휘(부록 C.1)
│       ├── injection-hints.txt     # 프롬프트 인젝션 힌트 어휘(부록 C.2)
│       └── stopwords.ko-en.txt     # 상태 휴리스틱·품질 경고용 불용어(부록 C.3)
├── tests/
│   ├── __init__.py
│   ├── support.py                  # run_cli()·temp_root()·candidate()·batch_of()
│   ├── fixtures/
│   │   ├── candidates/             # good-fact.jsonl, rule-no-source.jsonl, …
│   │   ├── sources/                # history-1207.md, topics-ssot.md, big.md, cp949.md
│   │   └── policies/               # strict.json, loose.json, alias-supersede.json, …
│   ├── test_models.py
│   ├── test_candidates.py
│   ├── test_policy.py              # 정책 로더·YAML 부분집합·해시·보호 코드
│   ├── test_gate_q1.py
│   ├── test_gate_q2.py
│   ├── test_gate_q3.py
│   ├── test_gate_struct.py
│   ├── test_simhash.py
│   ├── test_dedupe.py
│   ├── test_lifecycle.py
│   ├── test_drift.py
│   ├── test_ledger.py
│   ├── test_audit_chain.py
│   ├── test_export.py
│   ├── test_cli.py
│   ├── test_render.py
│   ├── test_security.py
│   ├── test_portability.py
│   └── test_selftest_doctor.py
└── reports/                        # 로컬 산출물(커밋 안 함)
```

**규모 목표**: 소스 2,200~2,800줄, 테스트 2,600~3,200줄, 테스트 **388개**(§12.1).

### 1.1 brief의 9파일을 그대로 지킨다 (파일 추가 금지)

brief가 지정한 패키지 파일은 `__init__.py`·`models.py`·`gate.py`·`simhash.py`·`drift.py`·`ledger.py`·`cli.py`·`selftest.py`·`doctor.py` **9개**다. 그래서:

- `errors.py`를 만들지 않는다(D16). 예외 계층(`MIError`와 7개 하위)과 종료 코드 표(`EXIT_*`, `exit_for`)를 **`models.py`** 에 둔다. `models.py`는 패키지 내부 모듈을 import하지 않으므로 역참조가 생기지 않는다.
- `paths.py`·`report.py`·`text.py`·`policy.py`를 만들지 않는다. 경로 봉인·텍스트 읽기는 **`drift.py`**(`read_source`, `resolve_input` — 원문을 읽는 유일한 모듈), 정책 로드·검증·해시는 **`gate.py`**, 리포트 렌더는 **`cli.py`** 에 둔다.
- `normalize.py`를 만들지 않는다. **`simhash.py`** 가 정규화(`normalize_claim`, `normalize_subject`, `normalize_for_sim`)를 소유한다 — 중복 판정의 입력이 곧 정규화이므로 같이 있어야 일관된다.
- `gate.py`는 `ledger`를 **import하지 않는다**. 중복 판정에 필요한 것은 호출자가 `Neighborhood`(같은 슬롯 후보·근접 후보)로 넘긴다. 이 금지는 테스트가 단언한다(`test_ledger.py::test_gate_does_not_import_ledger`).
- `drift.py`는 `ledger`를 import하지 않는다. `drift.scan`은 파일과 `FactView` 목록만 받고 `DriftFinding`을 돌려준다(원장 접근은 `cli`가 조립).

### 1.2 모듈 책임과 의존 방향

| 모듈 | 책임 | import 허용 | import 금지 |
|---|---|---|---|
| `models.py` | 상수·Enum·dataclass·예외·종료 코드·JSON 직렬화·시각 정규화 | 표준 라이브러리만 | **패키지 내부 전부** |
| `simhash.py` | 정규화 3종, 5-gram shingle, 64bit simhash, 해밍, 안전한 FTS 질의 조립 | `models` | `ledger`, `cli`, `gate`, `drift` |
| `gate.py` | 정책 로드·검증·해시, 3문 판정, 구조·층·TTL 검사, 중복/대체 결정, `Verdict` 조립 | `models`, `simhash` | `ledger`, `cli`, `drift` |
| `drift.py` | 경로 봉인, 원문 읽기·해시, 인용 재탐색, `DriftFinding`, 고칠 목록 렌더 | `models` | `ledger`, `cli`, `gate` |
| `ledger.py` | DDL·마이그레이션·append-only·`mi-chain/1`·후보 조회(`Neighborhood`)·기록·history·export 형식 | `models` | `gate`, `simhash`, `drift`, `cli` |
| `cli.py` | argparse, 명령 디스패치, 파일 경계, text/md/json 렌더, 종료 코드 | 전부 | (없음) |
| `doctor.py` | D01~D18 | `models`, `ledger`, `gate`, `drift` | `cli` |
| `selftest.py` | S01~S12 | `models`, `simhash`, `gate`, `drift`, `ledger` | `cli` |
| `__init__.py` | 버전·공개 API 재수출 | 공개 API가 있는 모듈만 | `cli`(재수출 금지) |

```
cli ──► selftest ──► doctor ──► (ledger, gate, drift)
 │         │            │
 │         └──► gate ──► simhash ──► models
 │                  │        │
 │                  └──► models
 ├──► drift ──► models
 ├──► ledger ──► models
 ├──► gate ──► simhash ──► models
 └──► models
```

- **파일을 쓰는 곳은 `ledger.py`(DB), `cli.py`(`--out`, `--fix-list`, export)뿐**이다. `drift.py`는 읽기만, `gate.py`는 쓰기 API 자체가 없다.
- `sys.argv`·`sys.stdin`·`sys.stdout`·`sys.stderr`를 만지는 곳은 `cli.py` 하나. `print`도 `cli.py`만.
- 시각은 **인자로 받는다**(`now: str` — UTC `…Z` 문자열). `models.now_utc()`는 `cli`/`ledger`만 호출하고, `gate`는 시각을 모른다(결정성).
- 종료 코드 표는 `models.exit_for()` 하나. 다른 모듈은 자기 표를 두지 않는다.

### 1.3 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "mem-intake"
version = "0.1.0"
description = "Write-side gate for agent memory: three admission questions, provenance, layer/TTL, simhash dedupe and supersede (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "memory", "ingest", "sqlite", "fts5", "simhash", "gate", "stdlib"]

[project.scripts]
mem-intake = "mem_intake.cli:main"

[tool.setuptools]
packages = ["mem_intake"]

[tool.setuptools.package-data]
mem_intake = [
  "data/policy.default.json",
  "data/re-readable.txt",
  "data/injection-hints.txt",
  "data/stopwords.ko-en.txt",
]
```

### 1.4 런처 두 개 (정확한 내용)

`bin/mem-intake`:

```python
#!/usr/bin/env python3
"""mem-intake POSIX launcher — 패키지 루트를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from mem_intake.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/mem-intake.cmd` (CRLF 저장):

```bat
@echo off
rem mem-intake Windows launcher
setlocal
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
%PY% -X utf8 "%~dp0mem-intake" %*
if errorlevel 9009 (
  echo mem-intake: Python 3.10+ is required 1>&2
  exit /b 1
)
exit /b %ERRORLEVEL%
```

- 런처는 `%*`를 그대로 넘긴다(한글 경로·공백 보존). `chcp`를 바꾸지 않는다 — CLI가 스트림을 UTF-8로 재설정한다(§10.11).
- **`%*`는 괄호 블록 밖에서 정확히 한 번** 쓴다(V62). 블록 안에서 `%*`를 확장하면 인자에 따옴표·`&`·`(`가 섞였을 때 블록이 다시 파싱되어 인자가 깨진다. 인터프리터 선택은 `if` 한 줄로 `PY` 변수에 넣고, 호출은 블록 밖에서 한 번만 한다.
- `%~dp0`이 이미 `bin\`로 끝나므로 런처 경로를 문자열로 이어 붙이지 않는다(괄호·공백·한글 경로 안전).
- `bin/mem-intake`는 **shebang + 실행 비트**가 필요하다. CI가 `python bin/mem-intake` 형태로도 부를 수 있어야 한다.

### 1.5 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
.mem-intake/
*.db
*.db-wal
*.db-shm
reports/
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

> **원장을 커밋하는가**: 바이너리 DB는 커밋하지 않는다. 사람이 읽을 기록은 `history --format md`와 `drift --fix-list`로 내보내 **그 파일만** 커밋한다(README 안내). 감사 체인의 머리는 `verify-chain --json`의 `head`를 CI 아티팩트/커밋 메시지에 남긴다.

### 1.6 `mem_intake/__init__.py` — 공개 API

```python
"""mem-intake 공개 API (쓰기 입구 게이트)."""
from .models import (
    MIError, IntegrityError_, InputError, InternalError, LedgerError,
    PolicyError, StoreError, UsageError,
    Candidate, Provenance, Decision, ExitCode, Kind, Layer, RejectCode, Severity,
    exit_for,
)
from .simhash import (
    build_match_query, hamming64, normalize_claim, normalize_for_sim,
    normalize_subject, shingles, simhash64, subject_key, make_key,
)
from .gate import (
    Verdict, load_policy, admission, check_q1, check_q2, check_q3,
    check_structure, decide_conflict, resolve_ttl, evaluate,
)
from .drift import DriftFinding, read_source, scan as drift_scan
from .ledger import (
    append_audit, connect, initialize, record_batch, replay_batch,
    verify_chain, verify_tail, history, export_bridge_rows,
)

__version__ = "0.1.0"
__all__ = [
    "__version__", "MIError", "InputError", "UsageError", "PolicyError",
    "LedgerError", "StoreError", "IntegrityError_", "InternalError",
    "Decision", "ExitCode", "Kind", "Layer", "RejectCode", "Severity", "exit_for",
    "Candidate", "Provenance", "Verdict", "admission", "check_q1", "check_q2",
    "check_q3", "check_structure", "decide_conflict", "resolve_ttl", "evaluate",
    "load_policy",
    "simhash64", "hamming64", "shingles", "make_key", "normalize_claim",
    "normalize_subject", "normalize_for_sim", "subject_key", "build_match_query",
    "DriftFinding", "drift_scan", "read_source",
    "initialize", "connect", "record_batch", "replay_batch", "append_audit",
    "verify_chain", "verify_tail", "history", "export_bridge_rows",
]
```

- `IntegrityError_`는 표준 `sqlite3.IntegrityError`와 이름이 겹치지 않게 **밑줄 접미사**를 쓴다(D16의 예외 7종 중 하나). 공개 이름은 `MIError` 계열만 노출한다.
- **`Candidate`·`Provenance`·`Verdict`는 `models`가 소유**한다(`gate`는 재수출하지 않는다). `__init__`이 `models`에서 직접 가져오는 이유: §1.2의 의존 방향(모든 모듈 → `models`)을 그대로 따르기 위해서다. `Verdict`는 `gate`가 만들지만 정의는 `models`에 있다.
- 같은 이름의 import를 두 번 쓰지 않는다(`decide_conflict` 중복 금지).
- `__init__`은 `cli`를 재수출하지 않는다(런처가 직접 import한다).

### 1.6.1 `mem_intake/__main__.py` (정확한 내용)

```python
"""python -m mem_intake"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
```

### 1.7 README 목차 (구현 시 정확히 이 순서)

1. 한 줄 소개 + **무엇을 하지 않는가**(읽기·렌더는 `bridge-mem`)
2. 60초 사용: `init` → `intake --from-json` → `history --live` → `export-bridge`
3. 3문과 거부 코드 표(`RE_READABLE`·`NOT_DERIVED`·`NO_PROVENANCE`)
4. 종료 코드(`0`/`10`/`20`/`21`/`2`, 그리고 `1`)와 CI에서 쓰는 법
5. 후보 JSON 스키마(`mi-candidate/1`) + 단건 CLI 예
6. 층·TTL 표와 "왜 `state`는 1일인가"
7. 중복·대체의 3채널(+동일 id 가드)과 `--supersedes`
8. 드리프트 루틴(주 1회 권장) + `--fix-list` 사용법
9. `export-bridge` → `bridge-mem add --from-json -` 파이프 예
10. 한계(§15.1 그대로) · 개인정보(`source_quote`가 원장에 남는다) · 백업
11. Windows 메모(경로·인코딩·정션) · `doctor`가 FAIL일 때

### 1.8 이웃 도구와의 경계

| 도구 | 경계 (한 줄) | 넘지 않는 선 |
|---|---|---|
| `bridge-mem` | **읽기·렌더의 SSOT.** `mem-intake`는 쓰기만, `bridge-mem`은 읽기만 | `bridge-mem` DB에 쓰지 않는다. 코드 공유 0. 연결은 JSONL 핸드오프뿐 |
| `compaction-gate` | 압축 요약의 **품질** 게이트. 요약에서 나온 `DECISIONS`를 기억으로 넘길 때 `mem-intake`가 **입구**에서 다시 거른다 | `compaction-gate`의 원장·정책을 읽지 않는다. `export-bridge --for mem-intake` 같은 상대 명령을 **요구하지 않는다**(호출자가 JSON을 만든다) |
| `run-journal` | 무인 작업의 **단계 증거**. `mem-intake`의 배치 결과를 journal에 남기려면 호출자가 한다 | 원장 공유 0 |
| `cron-guard` | 예약 작업의 **생존**. 주 1회 드리프트 점검을 등록할 때 감싸는 쪽은 `cron-guard` | `mem-intake`는 스스로 스케줄하지 않는다 |
| `output-guard` | 모델 출력의 **형식·값**. 후보 JSON의 스키마 검사는 **이 도구가 직접**(`mi-candidate/1`) 한다 | `output-guard`를 호출하지 않는다(의존 0). 같은 원리(값 정확 일치)만 공유 |
| `hobble-audit` | 하네스 안티패턴. 무관 | — |

> **왜 `output-guard`에 위임하지 않는가**: 후보 스키마는 이 도구의 **입력 계약**이고, 여기서 검증하지 않으면 잘못된 후보가 원장에 들어간 뒤에는 되돌릴 방법이 없다(삭제 금지). 입력 경계의 검증은 그 경계의 주인이 한다.

### 1.9 연동 지점 (파일 기반, 코드 공유 0)

| 방향 | 형식 | 스키마 | 소비자 |
|---|---|---|---|
| **in** | 후보 JSON / JSONL | `mi-candidate/1` (부록 C.4) | `mem-intake intake --from-json` |
| **out** | bridge-mem 배치 JSONL | `mi-bridge/1` (§4.7) | `bridge-mem add --from-json -` |
| **out** | 고칠 목록 Markdown | `mi-fixlist/1` (§7.3) | 사람 / 다음 에이전트 |
| **out** | history Markdown·JSON | `mi-history/1` (§8.7) | 사람 / `run-journal`에 첨부 |
| **out** | 감사 머리 | `verify-chain --json`의 `head` | CI 고정값(`--expect-head`) |

파이프 예(README §9의 정본):

```bash
mem-intake export-bridge --for bridge-mem --out - \
  | bridge-mem add --from-json - --atomic
```

- **한 줄 = 한 객체**이고, 키는 `summary`·`detail`·`kind`·`ts`·`source_ref`·`rule_source`·`rule_topic`만 쓴다. 상대의 허용 키 집합은 `{summary(필수), detail, kind, session_id, ts, source_ref, vector, rule_source, rule_topic}`이므로 **부분집합**이고, 모르는 키는 넣지 않는다(상대는 `BM-U008`로 거부한다). `session_id`·`vector`는 상대가 허용해도 우리는 **의미 있는 값이 없어** 쓰지 않는다.
- **`rule_source`/`rule_topic`은 `kind='rule'`인 줄에만** 붙는다(상대 스키마 `CHECK (kind = 'rule' OR (rule_source='user' AND rule_topic IS NULL))`). 우리 `trap`·`preference`는 `kind='rule'`로 매핑되므로 안전하고, `plan`·`fact`(`decision`/`observation`)에는 **절대 붙이지 않는다**(상대 `BM-U003`).
- `mem-intake`는 이 파이프를 **실행하지 않는다**. README에 적고 끝낸다(네트워크·서브프로세스 0).

### 1.10 `docs/RUNBOOK.md` 목차 (구현 시 정확히 이 순서)

1. **REJECTED가 나왔을 때 5분** — 코드별 분기표(`RE_READABLE`→저장하지 않는다, `NOT_DERIVED`→L0나 재작성, `NO_PROVENANCE`→출처 확인, `C507`→`--supersedes`). 각 항목에 **복붙 가능한 명령 1줄**.
2. **드리프트 `DR702`(인용 소실)** — ① 원문에서 새 문장 찾기 ② `intake --supersedes` ③ 정말 사라졌으면 `drift --retire`. "자동으로 지우지 않는다"를 첫 줄에.
3. **원장 손상 `MI-I901`/`MI-L00x`** — ① `verify-chain --json`으로 첫 bad seq ② 백업 복원 ③ 백업이 없으면 새 원장 + `export-bridge` 백업본으로 재입수. **`--repair`는 없다**.
4. **`export-bridge` 후 `bridge-mem`에서 안 보일 때** — ① `ts`가 ms인가 ② `--out -` 파이프가 성공했나 ③ 상대의 `--from-json`이 `BM-U008`을 냈나(모르는 키) ④ `state`는 기본 제외다.
5. **정책 조정** — 한 번에 한 키, `--set`으로 시험 → `policy` 해시 기록 → 파일로 굳힌다. `doctor D11`이 "기본과 다름"을 경고한다.
6. **백업·복원** — `VACUUM INTO 'mem.bak-YYYYMMDD.db'`(README), `doctor D14`의 백업 나이, 복원은 파일 교체(연결 닫은 뒤).

---

## 2. 데이터 흐름과 상태

### 2.1 전체 파이프라인 (`intake`)

```
 0. CLI 검증 ── 배타·범위·필수 → MI-U00x (exit 2)
 1. 정책 로드·검증·해시 ────────→ MI-P00x (exit 2)
 2. root 확정 + 봉인 ───────────→ MI-S001/S002 (exit 2)
 3. 입력 읽기·상한 ─────────────→ MI-V001/V002 (exit 2)
 4. 원장 식별(ro) → 기록 시 rw ──→ MI-L001..L004 (21: corrupt/future/not_ours)
 5. 체인 테일 검증 ─────────────→ I901 (exit 21)
 6. 파싱·스키마 검증(mi-candidate/1) → MI-V003..V009 (exit 2)
 7. 후보별 정규화 ── subject_key·claim_norm·claim_sha256·simhash
 8. batch_id 확정 + 기존 배치 조회 → 있으면 replay_batch → exit 그대로 (0/10/20)
 9. 후보별 게이트(고정 순서) ─── X4xx → Q1 → Q2 → Q3 → T6xx → C5xx
10. 배치 집계 ── counts, exit = max(severity), strict_escalated
11. 쓰기(트랜잭션 1개; --dry-run이면 생략) ── sources→batch→candidates→accepted
    →rejected→edges→audit→meta.chain_len
12. COMMIT → wal_checkpoint(TRY, 트랜잭션 밖) → close → 출력(원자적)
```

**고정 규칙**

1. **7단계(정규화)는 원장을 읽기 전에** 끝난다. 정규화는 순수 함수이고, `simhash`는 후보 자신의 성질이므로 DB 없이 계산된다.
2. **9단계의 순서를 바꾸지 않는다.** 구조(X)가 먼저인 이유: 깨진 claim(개행·2001자)에 대해 3문을 평가하는 것은 의미가 없고, 비용도 순서상 손해다. Q1이 Q2보다 먼저인 이유: 재조회 가능하면 파생 여부를 물을 필요가 없다(가장 싸고 가장 결정적). Q3이 마지막인 이유: **원문 파일을 읽는 유일한 단계**이므로 다른 검사에서 이미 거부된 후보에는 I/O를 쓰지 않는다.
3. **첫 BLOCK에서 그 후보의 판정은 끝난다**(short-circuit). 다만 **이미 수집한 finding은 버리지 않는다**(`findings_json`에 전부 남긴다 — 운영자가 한 번에 여러 문제를 보아야 고칠 수 있다). "첫 BLOCK"은 *판정의 종료*이고 *수집의 종료*가 아니다: 각 단계는 `blocking` 여부와 무관하게 **같은 단계 안의 검사**를 끝까지 돌린다(예: X4xx에서 개행 + 2,050자 둘 다 보고).
4. **C5xx(중복·대체)는 원장 읽기가 필요하므로 마지막**이다. `--dry-run`도 **원장을 읽는다**(안 읽으면 판정이 실제와 달라진다 — V09).
5. **쓰기는 한 트랜잭션**이다. 후보 500건 중 1건이 `IntegrityError`를 내면 전부 롤백한다(부분 수용은 "무엇이 들어갔는지 모르는 상태"를 만든다).
6. **출력은 커밋 뒤**에 한다. 출력 실패(파이프 끊김)는 exit 1이되 **기록은 유지**한다(§11.2).
7. **`--dry-run`은 원장을 쓰지 않고, 원장이 없어도 자동 `init`하지 않는다**(`ledger_missing` 경고 + 빈 `Neighborhood`). 자동 init은 "읽기만 하겠다"는 약속을 깨고 디렉터리를 만든다.

### 2.2 판정 결정 (decision → severity → verdict → exit)

**판정 4종**

| decision | 의미 | 원장 행 | 기본 severity |
|---|---|---|---|
| `ACCEPT` | 새 사실을 남겼다 | `mem_accepted` 1행 | `INFO` (경고 finding이 있으면 `WARN`) |
| `SUPERSEDE` | 새 사실을 남기고 옛 사실을 은퇴시켰다 | `mem_accepted` 1행 + `mem_supersedes` 1행 | `WARN` |
| `DUPLICATE` | 새 사실을 남기지 않았다(이미 있다) | `mem_rejected` 1행(INFO 또는 WARN) | 동일=`INFO`, 근접=`WARN` |
| `REJECT` | 새 사실을 남기지 않았다(거부) | `mem_rejected` 1행(BLOCK) | `BLOCK` |

**exit 계산(정확한 식)**

```python
RANK = {"INFO": 0, "WARN": 10, "BLOCK": 20}

def candidate_exit(v: Verdict, *, strict: bool) -> int:
    sev = max((f.severity for f in v.findings), default="INFO")
    if v.decision == "SUPERSEDE":
        sev = "WARN" if RANK[sev] < 10 else sev
    if v.decision == "REJECT":
        sev = "BLOCK"
    code = RANK[sev]
    if strict and code == 10:
        return 20          # 판정은 그대로, 종료 코드만 승격(D19)
    return code

def batch_exit(verdicts, *, strict: bool, integrity: bool) -> int:
    if integrity:
        return 21          # 무결성 위반은 다른 모든 코드를 이긴다
    return max((candidate_exit(v, strict=strict) for v in verdicts), default=0)
```

- **`21`이 최상위**다: 체인·스키마가 깨진 원장에 쓴 판정은 신뢰할 수 없다.
- **일부 거부 = 20**(D18). 3건 중 1건 거부된 배치는 `20`이다. "10 = 일부 거부"로 두면 CI가 통과시킨다(V05).
- **동일 중복 = 0**: 같은 배치를 두 번 넣는 것은 정상적인 재시도다(`replayed=true`, `C503`). 근접 중복은 `10`(고칠 여지가 있다는 신호).
- **`--strict`**: `10` → `20`만. 판정·원장 행은 바뀌지 않고 JSON에 `"strict_escalated": true`가 붙는다(D19).
- **문서화된 예외 하나**: `REJECT`가 0건인데 `WARN`만 있는 배치(예: 전부 근접 중복)는 exit `10`이고, 이때 **원장에는 아무 새 사실도 없다**. CI는 `10`을 "실패"로 볼지 선택한다(README §4).

**사람이 읽는 한 줄 요약(고정 어휘)**

| 상황 | 문구 |
|---|---|
| 전부 수용, 경고 0 | `all accepted` |
| 수용 + 경고 | `accepted with warnings` |
| 대체 포함 | `accepted with supersede` |
| 동일 중복만 | `duplicates only (unchanged)` |
| 하나 이상 거부 | `partial: {n} rejected` / `all rejected` |

### 2.3 살아 있음(liveness)·TTL·대체 상태기계

**사실 1건의 생애**

```
       intake
         │
         ▼
   ┌──────────┐  같은 슬롯 다른 claim   ┌──────────────┐
   │ ACCEPTED │ ──────────────────────► │ SUPERSEDED   │  (은퇴 edge)
   └──────────┘  (또는 --supersedes)    └──────────────┘
         │                                      ▲
         │ expires_at ≤ now                     │ gc --retire-expired
         ▼                                      │
   ┌──────────┐                                 │
   │ EXPIRED  │ ────────────────────────────────┘
   └──────────┘   (edge가 없어도 live=false)
         │
         │ --apply-promotions (승격/강등)
         ▼
   ┌──────────┐
   │ RETIRED  │
   └──────────┘
```

**살아 있음의 정의(정확)**

```sql
-- live(fact, now) :=
NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
AND (a.expires_at IS NULL OR a.expires_at > :now)
```

- **만료는 계산이다**(G18). 은퇴 edge가 없어도 `expires_at`이 지나면 live가 아니다. 그래야 (a) 시계가 흐르는 것만으로 상태가 바뀌고 (b) `gc`가 원장을 쓰지 않아도 되고 (c) "만료된 사실"과 "대체된 사실"이 구분된다(전자는 `expires_at`, 후자는 edge).
- **은퇴는 되돌릴 수 없다.** edge가 한 번 생기면 그 행은 영원히 non-live다. 같은 내용이 다시 필요하면 **새 행**을 만든다(id에 `verified_at`이 들어가므로 가능 — D6).
- **슬롯 불변식**: `live`인 행 중 `(subject_key, kind)`가 같은 쌍은 **최대 1개**(I905). 코드가 지키고 `doctor`가 검사한다(SQLite는 "다른 표를 참조하는 부분 유니크 인덱스"를 만들 수 없다).
- **TTL 계산(정확)**

```python
# 정의는 models.compute_expires_at (§3.2). 서명만 여기에 적는다.
def compute_expires_at(verified_at: str, ttl_days: int | None) -> str | None:
    """verified_at 은 UTC 'YYYY-MM-DDTHH:MM:SSZ'. ttl_days None → None.
    만료 = verified_at + ttl_days*86400초 (일 단위, 초 절삭 없음)."""
```

- **만료 경계**: `expires_at > now` 이면 살아 있음, `<= now` 이면 만료. `now`와 `expires_at`은 **같은 형식(UTC `…Z`)** 이므로 문자열 비교가 곧 시간 비교다(V16).
- **재검증(live 행)**: 같은 claim을 새 `verified_at`으로 다시 넣고 `--supersedes <id>`를 주면 `SUPERSEDE`(`reason_code='REVERIFIED'`)로 새 만료가 잡힌다(C502). `--supersedes` 없이 넣으면 **동일 사실 id 채널**이 `C503`(동일 중복, `unchanged`)을 내 **TTL이 연장되지 않는다** — 연장은 명시적 행위다.
- **만료된 행과 은퇴한 행은 후보가 아니다**(live가 아니므로 `by_claim`·슬롯 채널이 보지 않는다). 여기서 두 가지를 구분한다:
  - **같은 `verified_at`**(= 같은 사실 id)이면 `C503 unchanged`다. 그 행은 이미 원장에 있고, 만료·은퇴 상태를 `detail`로 말해 준다(`expired`/`retired`). 스키마 충돌이 아니라 **판정**이다(V28).
  - **새 `verified_at`**(= 새 사실 id)이면 `ACCEPT`다. 만료는 edge가 아니므로 옛 행을 은퇴시킬 필요가 없고(§6.6 행 0 각주), 옛 행은 `history --expired`에 남는다. 굳이 이력을 남기려면 `--supersedes <만료 id>`를 주면 `C502(REVERIFIED)`가 된다(X409는 **은퇴**한 행만 막는다).

### 2.4 실패 시 동작 (fail-closed 표)

| 상황 | 처리 | exit | 원장 |
|---|---|---|---|
| 원장 파일이 0바이트/빈 schema | `MI-L002` + 힌트 `mem-intake init` | 2 | 안 씀 |
| `application_id`가 다른 도구 | `MI-L003`(not_ours) | 21 | 안 씀 |
| `user_version` > 우리 스키마 | `MI-L004`(future) | 21 | 안 씀 |
| DB 손상(`malformed`) | `MI-L005` + 힌트 `doctor` | 21 | 안 씀 |
| 체인 테일 불일치·`audit_events`가 빈 상태(`chain_len` 값과 무관) | `I901`(chain_broken) — **기록 전 중단**, `record_batch`는 같은 검사를 쓰기 트랜잭션 안에서 한 번 더 한다 | 21 | 안 씀 |
| `--expect-head` 불일치 | `MI-L011` | 21 | 안 씀 |
| 정책 파일 파싱 실패·모르는 키 | `MI-P001`/`MI-P002`(줄·키) | 2 | 안 씀 |
| 후보 JSON 모르는 키·타입 오류 | `MI-V003`/`MI-V004`(줄 번호) | 2 | 안 씀(전체) |
| 원문 파일이 봉인 밖 | `Q303`(거부) — 사용법 오류가 아니다 | 20 | 씀(거부 기록) |
| 원문 파일 없음(출처) | `Q303`(거부) | 20 | 씀 |
| 원문 파일 8MiB 초과 | `Q303`(거부, `detail=too_large`) | 20 | 씀 |
| `database is locked`(3회 재시도 후) | `MI-L006` | 1 | 안 씀 |
| 디스크 가득/권한 | `MI-S004` | 1 | 안 씀 |
| 출력 파이프 끊김(EPIPE) | 경고만, **기록 유지** | 1 | 이미 커밋됨 |
| SIGINT | 정리 후 | 130 | 트랜잭션 롤백 |
| 예상 못 한 예외 | `MI-X001`(`--verbose`만 traceback) | 1 | 롤백 |

- **"입력이 틀림"과 "기억이 틀림"을 구분한다**: JSON 스키마 위반은 `2`(아무것도 쓰지 않음), 기억 후보로서 부적격은 `20`(거부 기록을 남김). 전자는 **도구 사용법**, 후자는 **게이트의 판정**이다.
- **봉인 밖 경로는 거부 판정**이지 사용법 오류가 아니다(호출자가 준 출처가 잘못된 것이므로 `mem_rejected`에 남겨 다음 실행이 같은 실수를 반복하지 않게 한다). 단, **CLI 인자 자체**가 `root` 밖을 가리키면(`--from-json /etc/x`) `MI-S002`(exit 2)다 — 그건 후보가 아니라 입력 파일이다.

### 2.5 배치 재생(replay)과 멱등

```
batch_id = "b-" + sha256(canonical_batch_bytes)[:8]
canonical_batch_bytes =
    for each candidate in input order:
        raw_json.canonical_json_bytes + b"\n"      # raw_json = 정규화 후보의 canonical JSON(§3.5-7)
```

- **입력 순서를 보존**한다(정렬하지 않는다). 같은 파일을 그대로 다시 넣으면 같은 `batch_id`가 나온다.
- **normalized 값을 해시한다**: `verified_at: "2026-12-07"`과 `"2026-12-07T09:00+09:00"`은 같은 시각이므로 **같은 배치**다. 원문 바이트를 해시하면 같은 의미의 두 입력이 다른 배치가 되어 멱등이 깨진다.
- **`candidate_id`도 배치 스코프다**(V27): `candidate_id = sha16("cand␟" + batch_id + "␟" + str(seq))`. 내용 해시만 쓰면 같은 후보가 다른 배치에 들어올 때 `UNIQUE` 충돌이 난다(그 경우가 바로 "고쳐서 다시 넣기"다).
- 배치가 이미 원장에 있으면:
  1. `mem_batches` 행을 읽어 `exit_code`·counts를 복원한다.
  2. `mem_candidates`의 `(batch_id, seq)`로 후보별 결과를 조인해 `Verdict`를 **재구성**한다(`replay_batch`). 정책이 바뀌었어도 **그때의 판정**을 낸다(재계산하지 않는다).
  3. `replayed=true`, `recorded=false`로 출력하고 **exit은 저장된 값**.
- **부분 재실행은 없다**: 배치 파일의 후보 1건을 고치면 내용 해시가 바뀌어 **새 배치**다. 옛 배치에서 수용된 사실은 그대로 살아 있고, 새 후보는 `C503`(동일) 또는 `C502`(대체)로 판정된다 — 이것이 "고쳐서 다시 넣기"의 정상 경로다.
- **`--batch-id`를 직접 주면**: 이미 있는 id와 내용이 같으면 재생, 다르면 `MI-V007`(exit 2). 같은 id로 다른 내용을 넣어 "2번째 배치가 조용히 사라지는" 일을 막는다(V20).
- **내용이 같고 id만 다르면 재생**한다(V56): `find_batch`는 `batch_id` **또는** `content_sha256`으로 찾는다. 자동 id(`b-<sha8>`)가 정본이고, 호출자가 다른 `--batch-id`로 같은 내용을 다시 보내면 **재생 + 경고 `batch_id_differs`** 다(두 번째 배치 행을 만들면 "같은 판정이 두 번 기록된 원장"이 된다).

### 2.6 `gc`의 상태와 규칙

| 모드 | 원장 쓰기 | 하는 일 | exit |
|---|---|---|---|
| `gc`(기본) | **없음** | 지난 만료(`expired`), 7일 내 만료(`expiring`), 승격/강등 **제안**, 슬롯 충돌(I905) 보고 | 0(할 일 없음)/10(제안·만료 있음)/20(슬롯 충돌) |
| `gc --retire-expired` | `retire` edge | `expires_at <= now - retire_grace_days`인 행을 **명시 은퇴**(감사 흔적) | 0/10/20 |
| `gc --apply-promotions` | `promote`/`demote` edge + 새 행 | 제안을 실제로 적용 | 0/10/20 |
| `gc --dry-run` | 없음 | 위 두 플래그가 **무엇을 쓸지** 미리 보여 준다 | 위와 같음 |

- **`--retire-expired`가 기본이 아닌 이유**: 만료는 이미 live=false다(V26). 명시 은퇴는 "이 사실은 만료로 끝났다"를 **체인에 박는** 선택이고, 유예 7일을 두어 실수로 짧은 TTL을 준 사실을 되살릴 시간을 준다(그 사이 재검증하면 새 행이 살아난다).
- **승격 제안 조건(정확)**: `kind='fact'` · `layer='L1'` · 같은 슬롯의 수용 이력 ≥ `gc.promote_min_writes`(3) · 서로 다른 `source_id` ≥ `gc.promote_min_sources`(2) · 드리프트 없음 → `layer='L2'`, `ttl_days = min(kind_max, default*2)`.
- **새 행의 id**: `sha16(relation + "\x1f" + old_id)` (V57). `fact_id`를 다시 쓰면 같은 claim·같은 `verified_at`이라 **PK 충돌**로 승격이 불가능하다. 승격/강등 행은 `origin='promote'/'demote'`, `candidate_id=NULL`이다.
- **이미 은퇴한 행은 승격·강등·은퇴의 대상이 아니다**: `mem_supersedes.old_id`가 PK이므로 두 번째 edge는 ABORT한다. `gc`·`drift --retire`는 **non-retired 행만** 고른다(`v_current` 기반).
- **강등 제안 조건**: `kind='fact'` · `layer ∈ {L2,L3}` · 드리프트 `DR702` 또는 `DR703` → `layer='L1'`, `ttl_days = min(30, default)`.
- **절대 자동 승격하지 않는 것**: `rule`·`trap`·`preference`(D12). 규칙은 **사람이 선언**해야 한다.
- **`gc`는 `mem_candidates`를 지우지 않는다**(append-only). 후보 표의 증가는 `history --stats`와 `doctor D17`이 보고한다.

### 2.7 판정 예시 (같은 입력이면 같은 출력 — 테스트 픽스처의 정본)

**입력** (`tests/fixtures/candidates/mixed.jsonl`, 원문 `memory/history/2026-12-07.md`)

```jsonl
{"subject":"deploy.rule.force-push","claim":"보호 브랜치(main)에는 force push를 쓰지 않는다","kind":"rule","layer":"L3","verified_at":"2026-12-07","source":{"path":"memory/history/2026-12-07.md","quote":"force push 하지 마 — main은 보호 브랜치","line":412}}
{"subject":"deadline.term-paper","claim":"기말 과제 마감은 12월 15일이다","kind":"fact","verified_at":"2026-12-05","ttl_days":30,"source":{"path":"memory/topics/campo/TOPIC.md","quote":"12/15 전후 기말 과제 마감"}}
{"subject":"deploy.rule.force-push","claim":"보호 브랜치(main)에는 force push를 쓰지 않는다","kind":"rule","layer":"L3","verified_at":"2026-12-07","source":{"path":"memory/history/2026-12-07.md","quote":"force push 하지 마 — main은 보호 브랜치","line":412}}
{"subject":"parcel.tracking.1234","claim":"택배가 오늘 도착 예정이다","kind":"state","re_readable":"parcel"}
{"subject":"team.rule.standup","claim":"매일 09:30에 스탠드업을 한다","kind":"rule"}
```

**원장 상태(사전)**: `deadline.term-paper`에 `verified_at=2026-12-01`, `expires_at=2026-12-31`, claim `"기말 과제 마감은 12월 16일이다"`(id `88aa10ff…`)가 살아 있다.

| seq | 후보 | 단계별 결과 | decision | 코드 | exit 기여 |
|---|---|---|---|---|---|
| 1 | `deploy.rule.force-push` | X 통과 · Q1 없음(rule) · Q2 포함률 0.27(파생) · Q3 인용 일치 · TTL 없음(rule) · C 슬롯 없음 | `ACCEPT` | — | 0 |
| 2 | `deadline.term-paper` | X 통과 · Q3 인용 일치 · TTL 30일 · C 슬롯 있음·claim 다름 | `SUPERSEDE` | `C502(UPDATED)` | 10 |
| 3 | `deploy.rule.force-push`(1과 동일) | C: **overlay**의 1번과 `claim_sha256` 일치 | `DUPLICATE` | `C503`, `unchanged=true` | 0 |
| 4 | `parcel.tracking.1234` | X 통과 · Q1 어휘 `parcel`(kind=state) | `REJECT` | `Q102 RE_READABLE` | 20 |
| 5 | `team.rule.standup` | X 통과 · Q1 없음 · Q3 `Q301`(rule인데 path·quote 없음) | `REJECT` | `Q301 NO_PROVENANCE` | 20 |

**결과**: `counts = {accepted:1, superseded:1, duplicates:1, rejected:2, warnings:0}`, `exit = max(0,10,0,20,20) = 20`.

**같은 배치 재실행** → `batch_id` 동일 → `replay_batch` → **같은 5개 Verdict**, `replayed=true`, `recorded=false`, exit 20. **새 행 0.**

**1번 후보만 고쳐서 다시 넣으면**(예: claim에 "예외: 릴리스 태그" 추가) → 새 `batch_id` → 새 사실 id → 1번은 `C507`(같은 슬롯의 살아 있는 규칙, `--supersedes` 없음), 2·3번은 `C503`(**같은 사실 id가 이미 원장에 있다** — 2번은 1차 배치의 대체 결과, 3번은 1번과 같은 claim), 4번은 `Q102`, 5번은 `Q301`이다.

- 이 예시가 **`T-DUP-06`·`T-Q1-09`·`T-Q3-01`·`T-CLI-07`의 공통 픽스처**다. 숫자(포함률 0.27 = 6/22 shingle)는 픽스처 텍스트가 고정되면 재현된다 — 값이 바뀌면 픽스처가 바뀐 것이므로 테스트가 알려 준다.

---

## 3. 데이터 모델 (`models.py` — 정확한 내용)

### 3.1 상수·Enum

```python
"""models.py — 상수·Enum·값 객체·예외·종료 코드. 패키지 내부 import 0."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum, IntEnum
from typing import Any, Mapping, Sequence

TOOL_NAME = "mem-intake"
SCHEMA_VERSION = 1
CHAIN_VERSION = "mi-chain/1"
APPLICATION_ID = 0x4D494E54          # 'MINT' = 1296649812
BUSY_TIMEOUT_MS = 5000
BUSY_RETRIES = (0.05, 0.15, 0.40)
MAX_SESSION_DEPTH = 8                # (예약: 계보용, v1 미사용)
UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


class _StrEnum(str, Enum):
    """3.10 호환 StrEnum. `str(x)`가 값이 되고 `x == "..."`가 성립한다."""
    def __str__(self) -> str:              # pragma: no cover - 자명
        return str(self.value)
    def __format__(self, spec: str) -> str:
        return format(str(self.value), spec)


class Kind(_StrEnum):
    RULE = "rule"
    PLAN = "plan"
    TRAP = "trap"
    PREFERENCE = "preference"
    FACT = "fact"
    STATE = "state"


class Layer(_StrEnum):
    L0 = "L0"      # 원문·관찰 (대화 원문, 로그 한 줄)
    L1 = "L1"      # 원자 사실 (출처 있는 단일 주장)
    L2 = "L2"      # 시나리오·구성 지식 (규칙·계획·함정·선호)
    L3 = "L3"      # 코어·페르소나 (장기 규칙, 정체성 수준)


class Confidence(_StrEnum):
    VERIFIED = "verified"        # 원문·도구로 확인
    INFERRED = "inferred"        # 추론·일반화
    UNVERIFIED = "unverified"    # 미확인


class Decision(_StrEnum):
    ACCEPT = "ACCEPT"
    SUPERSEDE = "SUPERSEDE"
    DUPLICATE = "DUPLICATE"
    REJECT = "REJECT"


class Severity(_StrEnum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"


class Family(_StrEnum):
    Q1 = "Q1"      # 재조회 가능
    Q2 = "Q2"      # 파생성
    Q3 = "Q3"      # 출처
    X = "X"        # 구조·층·TTL
    C = "C"        # 중복·대체·충돌
    T = "T"        # TTL·수명
    DR = "DR"      # 드리프트
    I = "I"        # 무결성


class RejectCode(_StrEnum):
    """brief가 고정한 3문 거부 코드. 이 셋의 문자열을 바꾸지 않는다."""
    RE_READABLE = "RE_READABLE"
    NOT_DERIVED = "NOT_DERIVED"
    NO_PROVENANCE = "NO_PROVENANCE"


class ExitCode(IntEnum):
    OK = 0
    WARN = 10
    REJECTED = 20
    INTEGRITY = 21
    USAGE = 2
    ERROR = 1
    SIGINT = 130
```

**kind × layer 허용표(정본 — 부록 B의 `layers.allowed`와 같은 값)**

| kind | L0 | L1 | L2 | L3 | 기본 layer |
|---|---|---|---|---|---|
| `state` | ✔ | ✘ | ✘ | ✘ | L0 |
| `fact` | ✔ | ✔ | ✔ | ✘ | L1 |
| `plan` | ✘ | ✘ | ✔ | ✘ | L2 |
| `trap` | ✘ | ✘ | ✔ | ✔ | L2 |
| `preference` | ✘ | ✘ | ✔ | ✔ | L2 |
| `rule` | ✘ | ✘ | ✔ | ✔ | L3 |

- **왜 `fact`가 L0에 올 수 있나**: 해석 없는 관찰(로그 한 줄, 원문 구절)은 L0 원문으로만 허용한다(Q2의 "파생이 아니면 L0 원문으로만"). L0 `fact`는 **TTL 7일 상한**이 붙는다(`ttl.max_days.fact_l0`). 해석이 들어간 순간 L1이다.
- **왜 `rule`이 L2/L3뿐인가**: 태스크 범위 규칙(L2)과 정체성 수준 규칙(L3)의 두 층만 인정한다. L1(원자 사실)에 규칙을 두면 "사실"과 "지시"가 같은 층에서 섞여 `bridge-mem` 렌더의 `[PINNED RULES]` 판단이 흐려진다.
- **`trap`이 L3에 올 수 있나**: 일반화된 함정("이 API는 429를 200으로 준다")은 L3, 특정 작업의 함정은 L2.

**신뢰도 × kind 허용표**

| kind | verified | inferred | unverified |
|---|---|---|---|
| `rule` | ✔ | **거부(Q305)** | **거부(Q305)** |
| `trap` | ✔ | **거부(Q305)** | **거부(Q305)** |
| `preference` | ✔ | ✔ (WARN `W806`) | 거부(Q305) |
| `plan` | ✔ | ✔ (WARN `W806`) | **거부(Q305)** |
| `fact` | ✔ | ✔ (TTL 30일 상한) | ✔ **L0 전용** + TTL 7일 |
| `state` | ✔ | **거부(Q305)** | **거부(Q305)** |

- **이유**: 규칙·함정은 **틀리면 루프가 생기는** 종류다(3문 ③). 추론으로 만든 규칙은 Mt. Moon 사례 그대로 다음 세션을 오염시킨다. 선호·계획은 추론을 허용하되 경고(`W806 INFERRED`)를 남겨 사람이 볼 수 있게 한다.
- **`confidence` 기본값(정확)**: ① `kind=state` → `verified`(상태는 **관찰이거나 없거나**다 — `inferred`가 기본이 되면 모든 상태가 Q305로 막힌다) ② `source.path`+`source.quote`가 있으면 `verified` ③ 그 외는 `inferred`. 명시값이 항상 우선한다.
  - 그 결과 `rule` + 출처 없음은 `inferred`가 되지만 **Q301(출처 없음)이 Q305보다 먼저**이므로 brief의 3문③ 코드가 그대로 나온다(§5.4.4의 검사 순서가 이 기본값과 짝을 이룬다).

**상태 코드·시각 상수**

```python
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SUBJECT_SEG_RE = re.compile(r"^[0-9a-z\uac00-\ud7a3][0-9a-z\uac00-\ud7a3_-]{0,39}$")
```

- `now_utc() -> str` — `datetime.now(timezone.utc).strftime(UTC_FMT)`.
- `parse_ts(text, *, local_offset_minutes) -> str` — 허용 형식 4개: `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM`, `YYYY-MM-DDTHH:MM:SS`, 위 셋 + `Z`/`±HH:MM`. **날짜만이면 로컬 자정**으로 해석하고 UTC로 바꾼다(§3.5). 형식 오류는 `MI-V005`.
- `add_days(ts: str, days: int) -> str` — UTC 기준 일 단위 더하기.

### 3.2 입력 값 객체 (`Provenance`·`Candidate`·`CandidateKey`)

```python
@dataclass(frozen=True, slots=True)
class Provenance:
    """출처. `path`는 root 상대 posix 경로(저장·표시 공통)."""
    path: str                      # 예: "memory/history/2026-12-07.md"
    quote: str                     # 원문에서 그대로 가져온 구절(≤4,000자)
    line: int | None = None        # 후보가 말하는 줄 번호(힌트로만 쓴다)
    sha256: str | None = None      # 후보가 선언한 원문 해시(선택, 검증 대상)

    def to_json(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Candidate:
    """정규화·검증을 마친 후보 1건. `gate.evaluate`의 입력."""
    seq: int                       # 배치 내 1-based
    subject: str                   # 원문 표기(정규화 전, 소문자·NFC)
    claim: str                     # 1줄로 접은 주장
    kind: Kind
    layer: Layer                   # 확정된 층(기본값 적용 후)
    confidence: Confidence
    verified_at: str               # UTC …Z (필수)
    ttl_days: int | None
    supersedes: str | None
    provenance: Provenance | None
    tags: tuple[str, ...]
    re_readable: str | None        # 도구 이름/설명(있으면 Q1 거부)
    unknowns: str | None           # 확인하지 못한 것(5필드 스키마의 다섯째)
    note: str | None
    raw_json: str                  # 원장에 남는 정규화 JSON(≤64KiB)

    @property
    def slot_key(self) -> tuple[str, str]:
        return (subject_key(self.subject), str(self.kind))


@dataclass(frozen=True, slots=True)
class CandidateKey:
    """순수 함수 산출물(DB 없이 계산)."""
    subject_key: str               # NFC + casefold + 공백 제거
    claim_norm: str                # NFKC + 공백 접기 + 끝 문장부호 1개 제거
    claim_sha256: str              # sha256(claim_norm)
    simhash: int                   # 64bit (문자 5-gram)
    shingle_count: int             # simhash 신뢰도 판단용
    word_tokens: frozenset[str]    # 주어 표류 판정용(claim 어절 집합)
    fact_id: str                   # 16 hex — 아래 `fact_id()`의 값(채널 ⓪·insert 키)


def fact_id(c: Candidate, key: CandidateKey) -> str:
    """사실 id(16 hex). **재검증이 가능하도록 verified_at을 포함**한다(D6).

    id = sha256(subject_key + "\x1f" + kind + "\x1f" + claim_norm + "\x1f" + verified_at)[:16]
    같은 사실을 같은 검증일로 다시 넣으면 같은 id → C503(unchanged).
    같은 claim을 새 검증일로 넣으면 다른 id → 새 행 + 대체(C502 REVERIFIED).

    `make_key`가 같은 값을 `key.fact_id`에 넣는다(두 번 계산하지 않는다).
    """
    raw = "\x1f".join((key.subject_key, str(c.kind), key.claim_norm, c.verified_at))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def source_id_for(path: str) -> str:
    """원문 id(16 hex): sha256("src\x1f" + posix 경로)[:16]. 경로가 같으면 id가 같다."""
    return hashlib.sha256(("src\x1f" + path).encode("utf-8")).hexdigest()[:16]


def candidate_id_for(batch_id: str, seq: int) -> str:
    """후보 id(16 hex). **배치 스코프**다(V27).

    candidate_id = sha256("cand\x1f" + batch_id + "\x1f" + str(seq))[:16]
    같은 후보 내용이 **다른 배치**에 다시 들어와도 candidate_id가 겹치지 않는다.
    같은 배치를 다시 넣는 경우는 candidate_id가 같지만, 그 전에 batch 재생(§2.5)이
    먼저 일어나므로 INSERT까지 오지 않는다.
    """
    raw = "\x1f".join(("cand", batch_id, str(seq)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def add_hours(ts: str, hours: int) -> str:
    """UTC `…Z` 문자열에 시간을 더한다(Q306의 미래 허용 창)."""


def days_between(earlier: str, later: str) -> int:
    """두 UTC `…Z` 사이의 일수(내림). `days_between(c.verified_at, now)`가 나이."""


def compute_expires_at(verified_at: str, ttl_days: int | None) -> str | None:
    """만료 = `verified_at + ttl_days*86400초`(UTC `…Z`). `ttl_days=None` → None.
    일 단위이며 일광절약·로컬 시간대를 보지 않는다(UTC 산술)."""
```

- **id 3종의 스코프를 섞지 않는다**: `source_id`=경로, `candidate_id`=배치+순번, `fact_id`=내용+검증일. `candidate_id`만 배치에 묶이는 이유는 "후보"가 **입력 이벤트**이고 "사실"이 **지식**이기 때문이다(V27).
- `fact_id`가 `verified_at`을 포함하므로 **같은 사실의 재검증은 새 id**다. 그래서 "같은 id가 이미 있는가"를 보는 채널(§6.6 행 0)이 필요하다 — 그 채널이 없으면 PK 충돌이 난다(V28).

```python
@dataclass(frozen=True, slots=True)
class SourceText:
    """원문 읽기 결과. **`drift.read_source`가 만들고 `gate.Q3`가 소비**한다.
    두 모듈이 서로를 import하지 않도록 이 타입은 models에 둔다(§1.2)."""
    path: str
    text: str
    sha256: str
    bytes_: int
    line_count: int
    encoding: str                  # 'utf-8' | 'utf-8-sig' | 'cp949'


@dataclass(frozen=True, slots=True)
class FactView:
    """드리프트 스캔 입력. `ledger.live_facts_for_drift()`가 만든다.
    `drift`가 `ledger`를 import하지 않도록 models에 둔다."""
    id: str
    subject: str
    kind: str
    claim: str
    source_path: str
    source_quote: str | None
    source_sha256: str | None
    source_line: int | None
    verified_at: str


@dataclass(frozen=True, slots=True)
class NeighborRow:
    """`ledger.neighborhood()`가 돌려주는 읽기 전용 사실 요약."""
    id: str
    subject: str
    subject_key: str
    kind: str
    layer: str
    claim: str
    claim_sha256: str
    simhash: int
    verified_at: str
    expires_at: str | None
    retired: bool = False          # 은퇴 edge가 있는가(X409 판정용)
    source_id: str | None = None


@dataclass(frozen=True, slots=True)
class Neighborhood:
    """중복 판정에 필요한 원장 문맥. gate는 DB를 모른다(§1.1)."""
    same_id: NeighborRow | None                 # 후보의 사실 id와 같은 id 행(live·만료·은퇴 무관)
    slot: NeighborRow | None                   # 같은 (subject_key, kind)의 live 최신
    by_claim: tuple[NeighborRow, ...]           # claim_sha256 일치(live, 최대 5)
    near: tuple[NeighborRow, ...]               # FTS 상위 k 중 live(최대 neighbors_k)
    explicit: NeighborRow | None                # --supersedes 대상(없으면 None)
    live_count: int                             # 슬롯의 live 사실 수(불변식 검사용)
```

- **`same_id`가 4번째 채널**이다(V28): `fact_id`가 내용+검증일의 해시이므로 "같은 id"는 "같은 사실, 같은 검증일"을 뜻하고, 그 행이 **은퇴·만료됐어도** 원장에 있다. 이 채널이 없으면 INSERT가 PK 충돌로 죽는다. live·만료·은퇴를 구분해 `detail`로 말한다(§6.6 행 0).

- `Candidate`는 **불변**이고, 게이트는 새 객체를 만들지 않는다(판정은 `Verdict`로만 나온다).
- `raw_json`은 원장에 그대로 남기므로 **시크릿 마스킹을 하지 않는다**(원본 보존이 감사 요건). 대신 `privacy.store_raw_json=false`면 `raw_sha256`만 남긴다(§10.9).

### 3.3 판정 값 객체 (`Finding`·`Verdict`·`BatchReport`)

```python
@dataclass(frozen=True, slots=True)
class Finding:
    code: str                      # "Q101" | "C503" | "DR702" …
    family: Family
    severity: Severity
    field: str                     # "claim" | "source.quote" | "layer" | "ttl_days" …
    detail: str                    # ≤300자, 사람이 읽는 사실 서술(수치 포함)
    hint: str = ""                 # ≤300자, 다음에 무엇을 하면 되는가

    def to_json(self) -> dict[str, Any]: ...

    @property
    def finding_id(self) -> str:
        """결정적 id: 같은 후보·같은 코드·같은 필드 → 같은 12자."""
        raw = "\x1f".join((self.code, self.field, self.detail))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True, slots=True)
class Verdict:
    seq: int
    decision: Decision
    decision_code: str             # ACCEPT="" | "C502" | "C503" | "C504" …
    severity: Severity
    findings: tuple[Finding, ...]
    id: str | None = None          # 수용 시 새 사실 id
    existing_id: str | None = None  # 중복 시 기존 사실 id
    supersedes_id: str | None = None
    similar_id: str | None = None
    hamming: int | None = None
    expires_at: str | None = None
    layer: str | None = None
    unchanged: bool = False        # C503(동일 중복) — 재실행 멱등
    truncated_findings: bool = False  # finding 30개 초과로 잘렸다(§5.2-4)

    @property
    def exit_code(self) -> int: ...

    def to_json(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class BatchReport:
    batch_id: str
    form: str                      # "json" | "jsonl" | "args"
    counts: Mapping[str, int]      # accepted/superseded/duplicates/rejected/warnings
    verdicts: tuple[Verdict, ...]
    exit_code: int
    strict_escalated: bool
    replayed: bool
    recorded: bool
    chain_head: str | None
    audit_seq: int | None
    policy_sha256: str
    elapsed_ms: int
    warnings: tuple[str, ...]
```

- `Verdict.severity`는 **finding의 최악값**에 decision 보정을 적용한 값이다(§2.2). `exit_code`는 `--strict`를 모르므로(호출자가 계산) `BatchReport.exit_code`가 정본이다.
- **`unchanged`는 `C503`만** 참이다. `SUPERSEDE`는 새 행을 만들었으므로 `unchanged=false`.
- `counts` 키는 **정확히 5개**: `accepted`·`superseded`·`duplicates`·`rejected`·`warnings`. `warnings`는 "수용됐지만 WARN finding이 있는 건수"다.

### 3.4 예외 계층과 종료 코드 표 (`models.py`)

```python
class MIError(Exception):
    """모든 오류의 뿌리. `code`·`message`·`hint`·`exit_code`를 갖는다."""
    default_exit = int(ExitCode.ERROR)

    def __init__(self, code: str, message: str, *, hint: str = "",
                 exit_code: int | None = None, detail: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.exit_code = self.default_exit if exit_code is None else exit_code
        self.detail = dict(detail or {})


class UsageError(MIError):        default_exit = int(ExitCode.USAGE)
class InputError(MIError):        default_exit = int(ExitCode.USAGE)
class PolicyError(MIError):       default_exit = int(ExitCode.USAGE)
class StoreError(MIError):        default_exit = int(ExitCode.ERROR)
class LedgerError(MIError):       default_exit = int(ExitCode.ERROR)
class IntegrityError_(MIError):   default_exit = int(ExitCode.INTEGRITY)
class InternalError(MIError):     default_exit = int(ExitCode.ERROR)
```

**오류 코드 표(정본 — §11.1과 같은 표)**

| 코드 | 뜻 | exit | 발생 지점 |
|---|---|---|---|
| `MI-U001` | 알 수 없는 옵션·명령 | 2 | argparse |
| `MI-U002` | 배타 옵션 동시 지정 | 2 | `cli.intake` |
| `MI-U003` | 필수 인자 누락(단건 `intake`) | 2 | `cli.intake` |
| `MI-U004` | 범위 밖 값(`--last 0`, `--max-hamming 64`) | 2 | `cli` |
| `MI-U005` | `--reason` 40자 미만(우회 사유) | 2 | `cli.intake` |
| `MI-U006` | `--out -` + `--json` 동시(export) | 2 | `cli.export_bridge` |
| `MI-U007` | `--supersedes`에 형식 오류(16 hex 아님) | 2 | `cli.intake` |
| `MI-U008` | `--now` 형식 오류 | 2 | `cli` |
| `MI-U009` | `--batch-id` 형식 오류(`b-` + 8 hex 아님) | 2 | `cli.intake` |
| `MI-V001` | 입력 파일 없음·디렉터리·읽기 실패 | 2 | `cli._read_input` |
| `MI-V002` | 입력 상한 초과(JSON 4MiB·배치 1,000·줄 64KiB) | 2 | `cli._read_input` |
| `MI-V003` | 후보 JSON 모르는 키 | 2 | `gate.parse_candidate` |
| `MI-V004` | 후보 JSON 타입 오류 | 2 | `gate.parse_candidate` |
| `MI-V005` | 시각 형식 오류 | 2 | `models.parse_ts` |
| `MI-V006` | JSON 파싱 실패(줄 번호) | 2 | `cli._read_input` |
| `MI-V007` | `--batch-id`가 기존 배치와 내용 불일치 | 2 | `ledger.find_batch` |
| `MI-V008` | 같은 배치 안 후보 0건 | 2 | `cli.intake` |
| `MI-V009` | 후보 `seq` 중복(JSONL 2번째 줄 같은 seq) | 2 | `gate.parse_candidate` |
| `MI-P001` | 정책 파일 로드·파싱 실패 | 2 | `gate.load_policy` |
| `MI-P002` | 정책에 모르는 키·타입 오류(줄·키 표시) | 2 | `gate.load_policy` |
| `MI-P003` | YAML 부분집합 위반 | 2 | `gate.parse_yaml_subset` |
| `MI-P004` | `--expect-policy-sha` 불일치 | 2 | `cli.intake` |
| `MI-S001` | `--root` 없음·디렉터리 아님 | 2 | `drift.resolve_root` |
| `MI-S002` | 입력 경로가 봉인 밖(`..`·절대·UNC·드라이브) | 2 | `drift.resolve_input` |
| `MI-S003` | 경로가 심볼릭 링크/정션 | 2 | `drift.resolve_input` |
| `MI-S004` | DB 디렉터리 생성·파일 쓰기 실패 | 1 | `ledger.initialize` |
| `MI-S005` | `--out`/`--fix-list`가 입력과 같은 파일 | 2 | `cli` |
| `MI-S006` | 임시 파일 교체 실패(재시도 후) | 1 | `cli.write_atomic` |
| `MI-S007` | 이 파이썬의 `sqlite3`에 FTS5 없음 | 1 | `ledger.initialize` |
| `MI-L001` | DB 파일 없음(`mode=ro`에서) | 2 | `ledger.connect` |
| `MI-L002` | DB가 비었음(0바이트/빈 schema) | 2 | `ledger.identify` |
| `MI-L003` | 다른 도구의 DB(`application_id` 불일치) | 21 | `ledger.identify` |
| `MI-L004` | 미래 스키마(`user_version` > 1) | 21 | `ledger.identify` |
| `MI-L005` | DB 손상(`malformed`) | 21 | `ledger.connect` |
| `MI-L006` | 잠금(3회 재시도 후) | 1 | `ledger.transaction` |
| `MI-L007` | I/O 오류 | 1 | `ledger` |
| `MI-L008` | 스키마 불일치(`user_version` ≠ `meta.schema_version`) | 21 | `ledger.ensure_schema` |
| `MI-L009` | `UNIQUE` 충돌(재조회 실패) | 21 | `ledger.record_batch` |
| `MI-L010` | 정책 해시 충돌(같은 이름·다른 json) | 21 | `ledger.ensure_policy` |
| `MI-L011` | `--expect-head` 불일치 | 21 | `cli.intake` |
| `MI-L012` | 배치 재생 불가(후보·결과 행 불일치) | 21 | `ledger.replay_batch` |
| `MI-I901` | 체인 깨짐(재계산 불일치·꼬리 삭제·구멍) | 21 | `ledger.verify_*` |
| `MI-I902` | FTS 인덱스 불일치(`count` ≠ 사실 수) | 21 | `doctor`, `ledger` |
| `MI-I903` | 살아 있는 사실이 같은 슬롯에 2개 이상 | 21 | `ledger`(쓰기 전 검사) |
| `MI-I904` | 고아 edge(존재하지 않는 id를 가리킴) | 21 | `doctor` |
| `MI-I905` | 후보 1건에 결과 2행 | 21 | `doctor` |
| `MI-X001` | 예상 못 한 내부 오류 | 1 | `cli.main` |

- **`MI-L003`/`004`/`005`가 21인 이유**: 다른 도구의 DB나 손상된 원장에 쓰면 **기억이 뒤섞인다**. 이건 "환경 오류"가 아니라 **무결성 사고**다.
- **`MI-L011`이 21인 이유**: `--expect-head`는 CI가 원장 교체를 잡는 장치다. 불일치는 "누가 원장을 바꿨다"는 신호이므로 판정 코드가 아니라 무결성 코드다.
- **`MI-L001`과 `MI-L002`의 구분**(V75): 파일이 없으면 `L001`, 파일이 있지만 0바이트·빈 스키마면 `L002`다. 둘 다 exit 2이고 힌트는 `mem-intake init`이다 — "없다"와 "빈 것이다"는 운영자가 보는 다음 행동이 다르다(후자는 백업 복원 사고일 수 있다).
- **`MI-U004`의 범위**(V64~V69): `--last`, `--limit`, `--expect-head`(64 hex), `--min-layer`(L0~L3), `--kinds`(빈 값·모르는 kind), `--since`(시각 형식), `--kind`/`--layer`(history), `--only`(DR701~DR705), `--reverify-id`(16 hex·없는 id), `--now` 형식, `--ttl-days` 범위, 정책이 끈 `--allow-coexist` 까지 **범위 밖 값은 모두 `MI-U004`(2)** 다. 조용히 다른 의미로 동작하거나 무결성 코드를 내면 안 된다.

### 3.5 직렬화 규칙 (모든 JSON 공통)

1. `json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` — **canonical JSON**. 해시 대상은 항상 이 형태.
2. 시각은 **UTC `YYYY-MM-DDTHH:MM:SSZ`** 로 저장·직렬화하고, **표시(text 렌더)에서만 KST(+09:00)** 로 바꾼다(V16). KST 변환은 `zoneinfo` 없이 `timedelta(hours=9)`로 한다(3.10 Windows에 tzdata가 없을 수 있다).
3. `null`은 **키를 넣고 null**로 쓴다(키 생략 금지 — 스키마가 흔들리지 않게).
4. 해시는 소문자 hex 64자, id는 소문자 hex 16자, `simhash`는 16자 hex(`%016x`).
5. 파일 쓰기는 `newline="\n"`, `encoding="utf-8"`, 마지막 줄 개행 1개.
6. **KST 표시 규칙**: `2026-12-11T00:00:00Z` → `2026-12-11 09:00 KST`. 날짜만 있으면 `2026-12-11`.
7. `raw_json`은 **입력 그대로가 아니라 정규화 후**의 canonical JSON이다(키 순서·공백이 달라도 같은 배치 해시가 나오게).

### 3.6 정책 스키마 (정본 키 표 — 부록 B가 전문)

| 그룹 | 키 | 기본 | 의미 | provenance |
|---|---|---|---|---|
| `meta` | `policy_version` | `1` | 스키마 버전 | 규약 |
| | `name` | `"default"` | 정책 이름 | 규약 |
| `gate` | `re_readable_kinds` | `["state"]` | 재조회 패턴을 적용할 kind | TECH_COMBO §3.3 |
| | `re_readable_subjects` | 24개 어휘 | 주어 **토큰** 일치(부분 문자열 아님) | **우리 어휘**(§0.7-7) |
| | `require_quote_kinds` | `["rule","plan","trap","preference","fact"]` | 출처 필수 kind | 3문 ③ |
| | `verified_kinds` | `["rule","trap","state"]` | `verified`만 허용 | Mt. Moon 사례 |
| | `copy_ratio` | `0.85` | Q2 복사 판정 임계 | **캘리브레이션 전** |
| | `min_quote_chars` | `8` | 인용 최소 길이 | 우리 값 |
| | `max_quote_chars` | `4000` | 인용 상한 | 원장 열 상한 |
| | `min_claim_chars` | `8` | claim 최소 | "확인함" 같은 노이즈 차단 |
| | `max_claim_chars` | `2000` | claim 최대 | **bridge-mem `summary` 상한**(V23) |
| | `max_subject_chars` | `200` | 주어 길이 | 우리 값 |
| | `max_subject_segments` | `6` | 마디 수 | 우리 값 |
| | `verified_max_age_days` | `365` | 검증일 나이 상한 | 우리 값 |
| | `future_tolerance_hours` | `24` | 미래 검증일 허용 | 시계 오차 |
| | `conflict_mode` | `"supersede"` | 기본 슬롯 충돌 처리 | TECH_COMBO |
| | `rule_conflict_mode` | `"reject"` | 규칙 충돌 처리 | **V06** |
| | `subject_alias_mode` | `"warn"` | 주어 표류 처리(`warn`/`supersede`) | **안전 기본** |
| | `subject_alias_min_jaccard` | `0.5` | 주어 표류 판정 | 우리 값 |
| | `allow_coexist` | `false` | `--allow-coexist` 허용 | 안전 기본 |
| `confidence` | `allowed` | kind별 목록 | 신뢰도 허용표(§3.1) | 3문 ③ |
| `ttl` | `default_days` | `{fact:90, plan:30, state:1}` | kind별 기본 TTL | TECH_COMBO §3.3 |
| | `max_days` | `{fact:365, fact_l0:7, plan:180, state:1}` | kind별 상한 | 우리 값 |
| | `none_kinds` | `["rule","trap","preference"]` | TTL 없음 | 수명은 성질 |
| | `clamp_state` | `true` | `state` TTL>1일 → 1일로 자름 | **V07** |
| | `inferred_max_days` | `{fact:30}` | 추론 사실 TTL 상한 | 안전 |
| | `stale_cap_days` | `14` | 검증일 낡음 시 TTL 상한 | 안전 |
| `sim` | `algo` | `"char"` | `char`/`char_syllable` | **캘리브레이션 전** |
| | `shingle` | `5` | 문자 n-gram | brief |
| | `bits` | `64` | 해시 비트 | brief |
| | `max_hamming` | `3` | 근접 임계 | brief(출발값) |
| | `min_shingles` | `4` | 이보다 적으면 해밍 판정 생략 | 짧은 claim 보호 |
| | `min_claim_chars` | `12` | 이보다 짧으면 근접 판정 생략 | 짧은 claim 보호 |
| | `neighbors_k` | `20` | FTS 상위 k | 비용 |
| | `min_word_jaccard` | `0.5` | 주어 표류·동일 판정 보조 | 우리 값 |
| `dedupe` | `exact_claim_check` | `true` | 채널 ① | G4 |
| | `near_check` | `true` | 채널 ③ | G4 |
| | `cross_subject_claim` | `"duplicate"` | 같은 claim 다른 주어 | §6.6 |
| `drift` | `changed_severity` | `"WARN"` | 원문 바뀜(인용 생존) | G6 |
| | `quote_gone_severity` | `"BLOCK"` | 인용 소실 | G6 |
| | `missing_severity` | `"WARN"` | 원문 없음 | G6 |
| | `unreadable_severity` | `"WARN"` | 원문 읽기 실패(DR704) | G6 |
| | `no_sha_severity` | `"BLOCK"` | 사실에 `source_sha256` 없음(DR705) | G6 |
| | `max_file_bytes` | `8388608` | 원문 상한 | 대용량 방어 |
| | `max_facts` | `10000` | 1회 스캔 상한 | 비용 |
| | `max_quote_scan_lines` | `200000` | 인용 재탐색의 줄 수 상한(넘으면 존재만) | 대용량 방어(V70) |
| `gc` | `retire_grace_days` | `7` | 명시 은퇴 유예 | **V26** |
| | `promote_min_writes` | `3` | 승격 제안 임계 | 우리 값 |
| | `promote_min_sources` | `2` | 승격 제안 임계 | 우리 값 |
| | `promote_ttl_multiplier` | `2` | 승격 시 TTL 배수 | 우리 값 |
| | `demote_ttl_days` | `30` | 강등 시 TTL | 우리 값 |
| | `expiring_window_days` | `7` | 곧 만료 창 | 우리 값 |
| `export` | `for` | `"bridge-mem"` | 유일한 대상(다른 값 `MI-P002`) | §8.6 |
| | `kinds` | `["rule","plan","trap","preference","fact"]` | 내보낼 kind | **V22** |
| | `min_layer` | `"L1"` | 최소 층 | D21 |
| | `include_state` | `false` | 상태 포함(명시) | **V22** |
| | `with_detail` | `true` | `detail`에 인용 | bridge-mem 권고 |
| | `rule_source` | `"imported"` | 규칙 출처 표기 | D21 |
| | `max_records` | `100000` | export 상한 | 비용 |
| `limits` | `max_batch` | `1000` | 배치 후보 수 | G13 |
| | `max_json_bytes` | `4194304` | 입력 JSON | G13 |
| | `max_line_chars` | `65536` | JSONL 한 줄 | G13 |
| | `max_tags` | `8` | 태그 수 | 우리 값 |
| | `max_tag_chars` | `32` | 태그 길이 | 우리 값 |
| | `chain_verify_tail` | `128` | 기록 전 체인 검증(≥1, 0 금지) | G9 |
| | `max_history_last` | `1000` | `history --last` 상한 | 비용 |
| | `max_fixlist_records` | `5000` | 고칠 목록 상한 | 비용 |
| | `max_preview_chars` | `160` | 미리보기 절단 | G20 |
| | `max_findings` | `30` | 후보당 finding 상한 | §5.2-4 |
| | `max_audit_per_batch` | `1000` | 배치당 감사 이벤트 상한 | §4.4 |
| | `regex_budget_ms` | `200` | 정규식 예산 | ReDoS |
| `privacy` | `store_quote` | `true` | 인용을 원장에 | 감사 요건 |
| | `store_raw_json` | `true` | 후보 JSON 원문 | 감사 요건 |
| | `mask_preview` | `["secret","long_hex"]` | 미리보기 마스킹 | G20 |
| `time` | `local_offset_minutes` | `540` | 로컬 시간대(분) | KST |
| `vocabulary` | `re_readable` | `"data/re-readable.txt"` | Q1 어휘 파일 | 부록 C.1 |
| | `injection_hints` | `"data/injection-hints.txt"` | W803 힌트 | 부록 C.2 |
| | `stopwords` | `"data/stopwords.ko-en.txt"` | 경고 문구 보조 | 부록 C.3 |
| `severity_overrides` | `{}` | 코드→심각도 | 운영 조정 | G12 |

- **`provenance` 열은 "왜 이 기본값인가"** 다. `규약`(저장소 관례) / `brief`(지시) / `TECH_COMBO`(조사 스펙) / `우리 값`(근거 없음, 캘리브레이션 대상) / 결함 id(감사 수정).
- **`우리 값`은 정직하게 표시한다** — 근거가 문서에 없다는 뜻이고, §15.3의 캘리브레이션 대상이다.
- **모르는 키는 오류**(`MI-P002`). 오타가 조용히 무시되면 그 정책은 적용되지 않은 채 통과한다.
- **"키가 있는데 코드가 안 읽는" 상태를 금지한다**(V33). `T-POL-02`가 카탈로그의 `policy_keys`를 검사하고, 추가로 **부록 B의 모든 잎 키가 코드에서 최소 1회 참조**되어야 한다(`T-POL-02`가 grep으로 고정). 예외는 `meta.*`·`vocabulary.*`(로더만 읽음)·`severity_overrides`뿐이다.
- **값이 고정된 키는 검증한다**(V52): `sim.algo`는 v1에서 `"char"`만, `sim.bits`는 `64`만 허용한다(다른 값은 `MI-P002` — 받아만 놓고 무시하는 키는 거짓 계약이다). `sim.shingle`은 3~8, `chain_verify_tail`은 1~10000이다.
- **슬롯 검사는 끌 수 없다**: `dedupe.slot_check` 키를 만들지 않는다(V33). `(subject_key, kind)` 충돌 판정은 G3 불변식이므로 정책 스위치가 아니다.

### 3.7 정책 로더·YAML 부분집합·해시

```python
def load_policy(*, path: Path | None, root: Path, set_items: Sequence[str] = ()) -> Policy:
    """우선순위: --policy FILE → MEM_INTAKE_POLICY → <root>/mem-intake.policy.json
    → 패키지 data/policy.default.json. 그 위에 --set key=value를 순서대로 덮는다.

    - 파일 확장자가 .yaml/.yml이거나 내용이 '{'로 시작하지 않으면 YAML 부분집합 파서.
    - 병합은 **깊은 병합**이되 **리스트는 교체**(합치지 않는다).
    - 검증: 모든 키가 스키마에 있고, 타입·범위가 맞고, kind/layer 이름이 유효하다.
    - 해시: 병합·검증 후 정규화된 dict의 canonical JSON UTF-8 SHA-256.
    """

def policy_hash(data: Mapping[str, Any]) -> str: ...

def parse_yaml_subset(text: str, *, source: str) -> dict[str, Any]: ...
```

**YAML 부분집합 7규칙(고정 — compaction-gate와 같은 이유로 전체 YAML을 구현하지 않는다)**

1. 주석 `#`(줄 시작 또는 공백 뒤). 따옴표 안의 `#`는 주석이 아니다.
2. 매핑 `key: value`, 들여쓰기 **2칸 단위**, 최대 깊이 **4**.
3. 리스트 `- value`(스칼라만). **리스트 안의 매핑은 지원하지 않는다** → `MI-P003`.
4. 스칼라: 정수·소수·`true`/`false`(대소문자 무시)·`null`/`~`·따옴표 문자열·맨 문자열.
5. 인라인 리스트 `[a, b, c]` 허용(스칼라만).
6. **지원 안 함**: 앵커/별칭, 블록 스칼라(`|`/`>`), 다중 문서(`---`), 탭 들여쓰기, 중복 키 → `MI-P003`(줄 번호).
7. 숫자로 보이지만 문자열이어야 하는 값은 **따옴표를 요구**한다(`name: 007`은 정수 7이 된다).

```python
@dataclass(frozen=True, slots=True)
class GatePolicy:
    re_readable_kinds: tuple[str, ...]
    re_readable_subjects: tuple[str, ...]
    require_quote_kinds: tuple[str, ...]
    verified_kinds: tuple[str, ...]
    copy_ratio: float
    min_quote_chars: int
    max_quote_chars: int
    min_claim_chars: int
    max_claim_chars: int
    max_subject_chars: int
    max_subject_segments: int
    verified_max_age_days: int
    future_tolerance_hours: int
    conflict_mode: str
    rule_conflict_mode: str
    subject_alias_mode: str
    subject_alias_min_jaccard: float
    allow_coexist: bool

@dataclass(frozen=True, slots=True)
class Policy:
    policy_version: int
    name: str
    gate: GatePolicy
    ttl: TtlPolicy
    sim: SimPolicy
    dedupe: DedupePolicy
    drift: DriftPolicy
    gc: GcPolicy
    export: ExportPolicy
    limits: LimitsPolicy
    privacy: PrivacyPolicy
    time: TimePolicy
    layers: LayersPolicy          # allowed/default 표
    severity_overrides: Mapping[str, str]
    sha256: str
    source: str                   # "default" | 파일 stem | "inline"
    raw: Mapping[str, Any]

    def severity(self, code: str, default: Severity) -> Severity: ...
    def to_json(self) -> dict[str, Any]: ...
```

- `Policy.severity(code, default)`는 `severity_overrides` → 기본값 순. **카탈로그에 없는 코드를 덮으면 `MI-P002`**(오타 방지).
- `Policy.raw`는 **해시 재계산·`doctor`** 에만 쓴다. 판정 코드는 타입 안전 접근만 쓴다.
- **판정을 바꾸는 환경변수는 `MEM_INTAKE_POLICY` 하나뿐**이다. `MEM_INTAKE_STRICT`·`MEM_INTAKE_SKIP_Q1` 같은 것은 **존재하지 않는다**.

---

## 4. 원장 (`ledger.py`)

### 4.1 DDL 전문 (`ledger.CORE_STATEMENTS`)

```sql
-- 연결 직후 (모든 연결):
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
-- init에서만:
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;            -- 감사 원장의 가치는 내구성이다
PRAGMA application_id = 1296649812;   -- 0x4D494E54 = 'MINT'
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
);

-- ---------- 정책 등록(재현의 핵심) ----------
CREATE TABLE IF NOT EXISTS mem_policies (
  policy_id  TEXT PRIMARY KEY,                        -- '<name>@<sha 앞16>'
  name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sha256     TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  source     TEXT NOT NULL,                           -- 'default' | 파일 stem | 'inline'
  json       TEXT NOT NULL CHECK (length(json) <= 262144),
  created_at TEXT NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  UNIQUE (sha256, name)
);
CREATE INDEX IF NOT EXISTS idx_policies_sha ON mem_policies(sha256);

-- ---------- 원문 파일 버전(불변) ----------
CREATE TABLE IF NOT EXISTS mem_sources (
  source_id   TEXT NOT NULL CHECK (length(source_id) = 16 AND source_id NOT GLOB '*[^0-9a-f]*'),
  path        TEXT NOT NULL CHECK (length(path) BETWEEN 1 AND 1024),  -- root 상대 posix
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  bytes       INTEGER NOT NULL CHECK (bytes >= 0),
  line_count  INTEGER NOT NULL CHECK (line_count >= 0),
  first_seen_at TEXT NOT NULL CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  PRIMARY KEY (source_id, sha256)
);
CREATE INDEX IF NOT EXISTS idx_sources_path ON mem_sources(path);

-- ---------- 배치(1회 intake 호출) ----------
CREATE TABLE IF NOT EXISTS mem_batches (
  batch_id       TEXT PRIMARY KEY CHECK (length(batch_id) BETWEEN 10 AND 40),
  content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
  form           TEXT NOT NULL CHECK (form IN ('json','jsonl','args')),
  input_path     TEXT CHECK (input_path IS NULL OR length(input_path) <= 1024),
  candidates     INTEGER NOT NULL CHECK (candidates >= 1),
  accepted       INTEGER NOT NULL DEFAULT 0 CHECK (accepted >= 0),
  superseded     INTEGER NOT NULL DEFAULT 0 CHECK (superseded >= 0),
  duplicates     INTEGER NOT NULL DEFAULT 0 CHECK (duplicates >= 0),
  rejected       INTEGER NOT NULL DEFAULT 0 CHECK (rejected >= 0),
  warnings       INTEGER NOT NULL DEFAULT 0 CHECK (warnings >= 0),
  exit_code      INTEGER NOT NULL CHECK (exit_code IN (0,10,20)),
  strict_escalated INTEGER NOT NULL DEFAULT 0 CHECK (strict_escalated IN (0,1)),
  policy_id      TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
  tool_version   TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  at             TEXT NOT NULL CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  elapsed_ms     INTEGER NOT NULL CHECK (elapsed_ms >= 0),
  UNIQUE (content_sha256, batch_id)
);
CREATE INDEX IF NOT EXISTS idx_batches_at ON mem_batches(at DESC, batch_id);

-- ---------- 후보(입력 그대로 — 판정 없음) ----------
CREATE TABLE IF NOT EXISTS mem_candidates (
  batch_id      TEXT NOT NULL REFERENCES mem_batches(batch_id) ON DELETE RESTRICT,
  seq           INTEGER NOT NULL CHECK (seq >= 1),
  candidate_id  TEXT NOT NULL UNIQUE
                CHECK (length(candidate_id) = 16 AND candidate_id NOT GLOB '*[^0-9a-f]*'),
                -- candidate_id = sha16("cand\x1f" + batch_id + "\x1f" + seq) — **배치 스코프**(V27).
                -- 내용 해시로 두면 같은 후보가 다른 배치에 들어올 때 UNIQUE 충돌로 죽는다.
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  subject_key   TEXT NOT NULL CHECK (length(subject_key) BETWEEN 1 AND 200),
  claim         TEXT NOT NULL CHECK (length(claim) BETWEEN 1 AND 2000),
  claim_norm    TEXT NOT NULL CHECK (length(claim_norm) BETWEEN 1 AND 2000),
  claim_sha256  TEXT NOT NULL CHECK (length(claim_sha256) = 64),
  kind          TEXT NOT NULL CHECK (kind IN ('rule','plan','trap','preference','fact','state')),
  layer_req     TEXT NOT NULL CHECK (layer_req IN ('L0','L1','L2','L3')),
  confidence    TEXT NOT NULL CHECK (confidence IN ('verified','inferred','unverified')),
  source_id     TEXT CHECK (source_id IS NULL OR length(source_id) = 16),
  source_path   TEXT CHECK (source_path IS NULL OR length(source_path) <= 1024),
  source_quote  TEXT CHECK (source_quote IS NULL OR length(source_quote) <= 4000),
  source_line   INTEGER CHECK (source_line IS NULL OR source_line >= 1),
  source_sha256 TEXT CHECK (source_sha256 IS NULL OR length(source_sha256) = 64),
  verified_at   TEXT NOT NULL CHECK (verified_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  ttl_days      INTEGER CHECK (ttl_days IS NULL OR ttl_days BETWEEN 0 AND 3650),
  supersedes    TEXT CHECK (supersedes IS NULL OR length(supersedes) = 16),
  tags_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(tags_json) <= 1024),
  re_readable   TEXT CHECK (re_readable IS NULL OR length(re_readable) <= 200),
  unknowns      TEXT CHECK (unknowns IS NULL OR length(unknowns) <= 500),
  note          TEXT CHECK (note IS NULL OR length(note) <= 500),
  simhash       TEXT NOT NULL CHECK (length(simhash) = 16 AND simhash NOT GLOB '*[^0-9a-f]*'),
  raw_sha256    TEXT NOT NULL CHECK (length(raw_sha256) = 64),
  raw_json      TEXT NOT NULL CHECK (length(raw_json) <= 65536),
  received_at   TEXT NOT NULL CHECK (received_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  PRIMARY KEY (batch_id, seq),
  FOREIGN KEY (source_id, source_sha256) REFERENCES mem_sources(source_id, sha256)
    ON DELETE RESTRICT,
  CHECK (source_id IS NOT NULL OR source_sha256 IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_candidates_slot  ON mem_candidates(subject_key, kind);
CREATE INDEX IF NOT EXISTS idx_candidates_claim ON mem_candidates(claim_sha256);
CREATE INDEX IF NOT EXISTS idx_candidates_src   ON mem_candidates(source_id);

-- ---------- 사실(수용) — 불변 ----------
CREATE TABLE IF NOT EXISTS mem_accepted (
  id            TEXT PRIMARY KEY
                CHECK (length(id) = 16 AND id NOT GLOB '*[^0-9a-f]*'),
  candidate_id  TEXT UNIQUE REFERENCES mem_candidates(candidate_id) ON DELETE RESTRICT,
  origin        TEXT NOT NULL CHECK (origin IN ('intake','promote','demote')),
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  subject_key   TEXT NOT NULL CHECK (length(subject_key) BETWEEN 1 AND 200),
  claim         TEXT NOT NULL CHECK (length(claim) BETWEEN 1 AND 2000),
  claim_norm    TEXT NOT NULL CHECK (length(claim_norm) BETWEEN 1 AND 2000),
  claim_sha256  TEXT NOT NULL CHECK (length(claim_sha256) = 64),
  kind          TEXT NOT NULL CHECK (kind IN ('rule','plan','trap','preference','fact','state')),
  layer         TEXT NOT NULL CHECK (layer IN ('L0','L1','L2','L3')),
  confidence    TEXT NOT NULL CHECK (confidence IN ('verified','inferred','unverified')),
  ttl_days      INTEGER CHECK (ttl_days IS NULL OR ttl_days BETWEEN 0 AND 3650),
  expires_at    TEXT CHECK (expires_at IS NULL OR expires_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  verified_at   TEXT NOT NULL CHECK (verified_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  created_at    TEXT NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  source_id     TEXT CHECK (source_id IS NULL OR length(source_id) = 16),
  source_path   TEXT CHECK (source_path IS NULL OR length(source_path) <= 1024),
  source_quote  TEXT CHECK (source_quote IS NULL OR length(source_quote) <= 4000),
  source_line   INTEGER CHECK (source_line IS NULL OR source_line >= 1),
  source_sha256 TEXT CHECK (source_sha256 IS NULL OR length(source_sha256) = 64),
  simhash       TEXT NOT NULL CHECK (length(simhash) = 16 AND simhash NOT GLOB '*[^0-9a-f]*'),
  tags_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(tags_json) <= 1024),
  unknowns      TEXT CHECK (unknowns IS NULL OR length(unknowns) <= 500),
  note          TEXT CHECK (note IS NULL OR length(note) <= 500),
  findings_json TEXT NOT NULL DEFAULT '[]' CHECK (length(findings_json) <= 16384),
  waivers_json  TEXT NOT NULL DEFAULT '[]' CHECK (length(waivers_json) <= 4096),
  policy_id     TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
  tool_version  TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  CHECK ((ttl_days IS NULL) = (expires_at IS NULL)),
  CHECK (expires_at IS NULL OR expires_at >= verified_at),
  CHECK (origin <> 'intake' OR candidate_id IS NOT NULL),
  FOREIGN KEY (source_id, source_sha256) REFERENCES mem_sources(source_id, sha256)
    ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_accepted_slot    ON mem_accepted(subject_key, kind);
CREATE INDEX IF NOT EXISTS idx_accepted_claim   ON mem_accepted(claim_sha256);
CREATE INDEX IF NOT EXISTS idx_accepted_sim     ON mem_accepted(simhash);
CREATE INDEX IF NOT EXISTS idx_accepted_src     ON mem_accepted(source_id);
CREATE INDEX IF NOT EXISTS idx_accepted_expires ON mem_accepted(expires_at)
  WHERE expires_at IS NOT NULL;

-- ---------- 비채택(거부 + 중복) — 결과 하나 = 행 하나 ----------
CREATE TABLE IF NOT EXISTS mem_rejected (
  rejection_id  INTEGER PRIMARY KEY,
  candidate_id  TEXT NOT NULL UNIQUE REFERENCES mem_candidates(candidate_id)
                ON DELETE RESTRICT,
  code          TEXT NOT NULL CHECK (length(code) BETWEEN 3 AND 24),
  family        TEXT NOT NULL CHECK (family IN ('Q1','Q2','Q3','X','C','T','DR','I')),
  severity      TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
  decision      TEXT NOT NULL CHECK (decision IN ('REJECT','DUPLICATE')),
  field         TEXT NOT NULL CHECK (length(field) <= 40),
  detail        TEXT NOT NULL CHECK (length(detail) <= 500),
  hint          TEXT CHECK (hint IS NULL OR length(hint) <= 500),
  existing_id   TEXT CHECK (existing_id IS NULL OR length(existing_id) = 16),
  similar_id    TEXT CHECK (similar_id IS NULL OR length(similar_id) = 16),
  hamming       INTEGER CHECK (hamming IS NULL OR hamming BETWEEN 0 AND 64),
  findings_json TEXT NOT NULL DEFAULT '[]' CHECK (length(findings_json) <= 16384),
  policy_id     TEXT NOT NULL REFERENCES mem_policies(policy_id) ON DELETE RESTRICT,
  created_at    TEXT NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  CHECK (decision <> 'REJECT' OR severity = 'BLOCK'),
  CHECK (decision <> 'DUPLICATE' OR severity IN ('INFO','WARN'))
);
CREATE INDEX IF NOT EXISTS idx_rejected_code  ON mem_rejected(code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rejected_sim   ON mem_rejected(similar_id);

-- ---------- 은퇴·대체·승격·강등·병합 — 관계의 유일한 장부 ----------
CREATE TABLE IF NOT EXISTS mem_supersedes (
  old_id      TEXT PRIMARY KEY REFERENCES mem_accepted(id) ON DELETE RESTRICT,
  new_id      TEXT REFERENCES mem_accepted(id) ON DELETE RESTRICT,
  relation    TEXT NOT NULL CHECK (relation IN ('supersede','retire','promote','demote','merge')),
  reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 3 AND 24),
  reason      TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
  at          TEXT NOT NULL CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  audit_seq   INTEGER CHECK (audit_seq IS NULL OR audit_seq >= 1),
  CHECK (new_id IS NULL OR new_id <> old_id),
  CHECK ((relation = 'retire' AND new_id IS NULL)
      OR (relation <> 'retire' AND (relation = 'merge' OR new_id IS NOT NULL)))
);
CREATE INDEX IF NOT EXISTS idx_supersedes_new ON mem_supersedes(new_id);

-- ---------- 감사(해시 체인) ----------
CREATE TABLE IF NOT EXISTS audit_events (
  seq           INTEGER PRIMARY KEY,                  -- 1..N 연속
  at            TEXT NOT NULL CHECK (at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  kind          TEXT NOT NULL CHECK (kind IN (
                  'init','intake','reject','duplicate','supersede','retire','promote',
                  'demote','gc','drift','verify','export','doctor','rebuild_fts')),
  ref_kind      TEXT NOT NULL DEFAULT '' CHECK (ref_kind IN ('','batch','fact','rejection','source','policy')),
  ref_id        TEXT NOT NULL DEFAULT '' CHECK (length(ref_id) <= 64),
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),  -- 주어 없는 이벤트는 '-'(V41)
  detail_json   TEXT NOT NULL DEFAULT '{}' CHECK (length(detail_json) <= 8192),
  chain_version TEXT NOT NULL CHECK (chain_version = 'mi-chain/1'),
  prev_hash     TEXT NOT NULL CHECK (length(prev_hash) = 64 AND prev_hash NOT GLOB '*[^0-9a-f]*'),
  entry_hash    TEXT NOT NULL CHECK (length(entry_hash) = 64 AND entry_hash NOT GLOB '*[^0-9a-f]*')
);
CREATE INDEX IF NOT EXISTS idx_audit_kind ON audit_events(kind, seq DESC);
CREATE INDEX IF NOT EXISTS idx_audit_ref  ON audit_events(ref_kind, ref_id);

-- ---------- FTS5 (external content) ----------
-- 열 이름은 mem_accepted의 열 이름과 **정확히 같아야** rebuild/integrity-check가 동작한다(V04).
CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5(
  claim,
  subject,
  tags_json,
  content='mem_accepted',
  content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 2",
  prefix='2 3'
);

CREATE TRIGGER IF NOT EXISTS trg_accepted_fts_ins
AFTER INSERT ON mem_accepted
BEGIN
  INSERT INTO mem_fts(rowid, claim, subject, tags_json)
  VALUES (new.rowid, new.claim, new.subject, new.tags_json);
END;

-- ---------- append-only 집행 (8표) ----------
CREATE TRIGGER IF NOT EXISTS trg_policies_no_update
BEFORE UPDATE ON mem_policies
BEGIN SELECT RAISE(ABORT, 'mem_policies is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_policies_no_delete
BEFORE DELETE ON mem_policies
BEGIN SELECT RAISE(ABORT, 'mem_policies is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_sources_no_update
BEFORE UPDATE ON mem_sources
BEGIN SELECT RAISE(ABORT, 'mem_sources is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_sources_no_delete
BEFORE DELETE ON mem_sources
BEGIN SELECT RAISE(ABORT, 'mem_sources is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_batches_no_update
BEFORE UPDATE ON mem_batches
BEGIN SELECT RAISE(ABORT, 'mem_batches is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_batches_no_delete
BEFORE DELETE ON mem_batches
BEGIN SELECT RAISE(ABORT, 'mem_batches is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_candidates_no_update
BEFORE UPDATE ON mem_candidates
BEGIN SELECT RAISE(ABORT, 'mem_candidates is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_candidates_no_delete
BEFORE DELETE ON mem_candidates
BEGIN SELECT RAISE(ABORT, 'mem_candidates is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_accepted_no_update
BEFORE UPDATE ON mem_accepted
BEGIN SELECT RAISE(ABORT, 'mem_accepted is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_accepted_no_delete
BEFORE DELETE ON mem_accepted
BEGIN SELECT RAISE(ABORT, 'mem_accepted is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_rejected_no_update
BEFORE UPDATE ON mem_rejected
BEGIN SELECT RAISE(ABORT, 'mem_rejected is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_rejected_no_delete
BEFORE DELETE ON mem_rejected
BEGIN SELECT RAISE(ABORT, 'mem_rejected is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_supersedes_no_update
BEFORE UPDATE ON mem_supersedes
BEGIN SELECT RAISE(ABORT, 'mem_supersedes is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_supersedes_no_delete
BEFORE DELETE ON mem_supersedes
BEGIN SELECT RAISE(ABORT, 'mem_supersedes is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

-- ---------- meta 가드 ----------
CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
BEFORE UPDATE ON meta
WHEN NEW.key NOT IN ('chain_len', 'tool_version', 'updated_at')
BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END;

CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
BEFORE INSERT ON meta
WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len',
                     'db_identity','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END;

-- ---------- 읽기용 뷰 (시계 없음 — D23) ----------
-- 뷰 이름 4개가 계약이다(D06): v_current · v_superseded · v_slot_unretired · v_source_usage
CREATE VIEW IF NOT EXISTS v_current AS
SELECT a.*
FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id);
-- 주의: v_current는 **은퇴하지 않은** 행이다(만료 포함). live는 `expires_at > :now`를 더해 센다.

CREATE VIEW IF NOT EXISTS v_superseded AS
SELECT s.old_id, s.new_id, s.relation, s.reason_code, s.reason, s.at,
       o.subject, o.kind, o.claim AS old_claim, n.claim AS new_claim
FROM mem_supersedes s
JOIN mem_accepted o ON o.id = s.old_id
LEFT JOIN mem_accepted n ON n.id = s.new_id;

CREATE VIEW IF NOT EXISTS v_slot_unretired AS
SELECT subject_key, kind, COUNT(*) AS unretired_rows, MIN(id) AS sample_id
FROM v_current
GROUP BY subject_key, kind;
-- 이름이 `v_current`이던 시절의 `live`를 여기서 세면 안 된다: 만료 행이 포함되기 때문이다(V30).
-- **live 슬롯 수는 반드시 파라미터 질의**로 센다(D09①·§4.4 neighborhood).

CREATE VIEW IF NOT EXISTS v_source_usage AS
SELECT source_id, COUNT(*) AS facts, MIN(verified_at) AS first_verified,
       MAX(verified_at) AS last_verified
FROM mem_accepted
WHERE source_id IS NOT NULL
GROUP BY source_id;
```

**DDL 설계 노트(구현자가 "왜"를 알아야 하는 것)**

1. **은퇴는 열이 아니라 edge다**(D3·V01). `mem_accepted`에 `retired_at`을 두면 append-only와 충돌한다. `mem_supersedes.old_id`가 PK인 이유는 **한 행은 한 번만 물러난다**는 뜻이고, `new_id`는 "무엇이 그 자리를 이었나"다(순수 은퇴면 NULL).
2. **`id TEXT PRIMARY KEY`이지 `WITHOUT ROWID`가 아니다.** FTS5 external content는 정수 `rowid`로 내용 표를 가리키므로(`content_rowid='rowid'`), `mem_accepted`에 암묵 `rowid`가 반드시 있어야 한다. `WITHOUT ROWID`로 "최적화"하면 FTS가 조용히 빈 결과를 낸다 — `T-LED-03`이 `SELECT rowid FROM mem_accepted`가 성공함을 단언한다.
3. **`mem_candidates`에 판정 열이 없다.** 결과는 `mem_accepted.candidate_id` / `mem_rejected.candidate_id`(둘 다 UNIQUE)로만 표현된다 → "후보 하나 → 결과 하나"가 스키마 수준에서 강제된다(V19).
4. **`mem_rejected`가 중복도 담는다.** `decision='DUPLICATE'` + severity INFO/WARN. 세 번째 표를 만들지 않으면서 `history --stats`가 "왜 안 들어갔나"를 한 표에서 답한다.
5. **`mem_sources`는 불변 `(source_id, sha256)` 행**이다(V15). 카운터(`last_seen`·`seen_count`)를 두지 않는다 — 갱신이 필요하면 그건 append-only 위반이다. 사용 수는 `v_source_usage`로 센다.
6. **`simhash`는 후보에도 사실에도 저장한다.** 후보에 저장하는 이유는 "거부된 후보가 무엇과 비슷했나"를 재현하기 위해서다. 사실에 저장하는 이유는 FTS 상위 k를 다시 해밍으로 거르기 위해서다.
7. **복합 FK `(source_id, source_sha256)`**: 출처 해시를 사실에 박아 두면 드리프트가 **사실 단위**로 계산된다. `source_sha256`이 NULL이면 FK는 강제되지 않는다(SQLite 규칙) — 출처 없는 `state`가 그 경우다.
8. **`CHECK ((ttl_days IS NULL) = (expires_at IS NULL))`**: 둘은 항상 같이 있거나 같이 없다. 한쪽만 있는 행은 만료 계산의 구멍이다.
9. **`expires_at >= verified_at`**: TTL 0일이면 같을 수 있다.
10. **`mem_batches.UNIQUE (content_sha256, batch_id)`**: 자동 id(`b-<sha8>`)는 `content_sha256`에서 파생되므로 사실상 `content_sha256` 유니크다. `--batch-id`를 직접 준 경우에도 **같은 내용이 두 번 등록되지 않게** 한다(V20).
11. **`audit_events.ref_kind/ref_id`**: `run_id` 같은 단일 FK를 두지 않는다. 감사는 **여러 표를 가리키는** 로그이고, FK를 걸면 append-only 표 간 순서 제약이 생긴다(감사는 마지막이어야 하는데 FK는 먼저를 요구한다).
12. **FTS는 `AFTER INSERT` 트리거 하나**면 충분하다. `mem_accepted`는 UPDATE·DELETE가 불가능하므로 동기화가 깨질 경로가 없다. `doctor D16`이 `count` 일치와 `integrity-check`를 확인한다.
13. **부분 인덱스 `idx_accepted_expires`**: 만료 계산은 `expires_at <= :now` 조회이므로 NULL을 인덱스에서 빼는 편이 작고 빠르다.
14. **`v_current`에 만료 조건이 없다**(V03). 만료는 **질의 파라미터**로 붙인다. 뷰가 시계를 읽으면 같은 DB가 같은 시각에 다른 답을 낸다. `v_current`는 **은퇴하지 않은** 행이고(만료 포함), 슬롯 수를 세는 뷰는 `v_slot_unretired`다 — **이름이 live를 약속하지 않게** 바꿨다(V30). live 슬롯 수는 `:now`를 받는 질의로만 센다.
15. **`candidate_id`는 배치 스코프**다(V27): `sha16("cand␟" + batch_id + "␟" + seq)`. 내용 해시(`raw_json`)로 두면 같은 후보가 **다른 배치**에 재입수될 때 `mem_candidates.candidate_id`·`mem_rejected.candidate_id`의 전역 UNIQUE에 걸려 `MI-L009`(21)로 죽는다 — 그것이 "고쳐서 다시 넣기"의 정상 경로다.
16. **시각 열은 형식까지 CHECK한다**(V43). `length(...) = 20`만으로는 `"2026-12-11 00:00:00Z"`(공백 구분)가 통과해 "문자열 비교 = 시간 비교" 전제(V16)가 깨진다. 그래서 `verified_at`·`expires_at`·`at`·`created_at`·`updated_at`·`first_seen_at`·`received_at` 전부에 `GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'`를 걸었다.
17. **`audit_events.kind`에 `rebuild_fts`가 있다**(V29). `doctor --fix-fts`가 그 이벤트를 쓰는데 목록에 없으면 "유일한 파괴적 동작"이 ABORT로 죽어 **FTS를 복구할 수 없다**.
18. **`audit_events.subject`의 sentinel은 `'-'`** 다(V41). `init`·`verify`·`export`·`doctor`·`gc`·`rebuild_fts`는 주어가 없다. 빈 문자열은 금지(NOT NULL과 구분이 안 된다) — `'-'`를 쓰고 `detail_json`에 대상을 적는다.

### 4.2 식별·버전·초기화

```python
@dataclass(frozen=True, slots=True)
class DbIdentity:
    kind: str            # 'ours' | 'empty' | 'missing' | 'not_ours' | 'future' | 'corrupt'
    path: Path
    application_id: int | None
    user_version: int | None
    schema_version: int | None
    chain_len: int | None
    journal_mode: str | None
    detail: str = ""


def resolve_db_path(db: Path | None, root: Path) -> Path:
    """`--db`/ENV/기본값(`<root>/.mem-intake/mem.db`)을 절대경로로 만들고 **봉인**한다.

    - `~` 확장, 상대경로는 CWD 기준.
    - 부모 경로에 심볼릭 링크/정션이 있으면 거부(MI-S003).
      정션은 3.11 이하에서 islink()=False이므로
      st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT 로 판정한다(§10.2).
    - 존재하는 파일이 디렉터리면 MI-S001.
    """


def initialize(db: Path, *, root: Path, policy: Policy) -> InitResult:
    """디렉터리 생성 + DDL + PRAGMA + 초기 meta + audit(kind='init').

    순서 고정(부분 초기화 금지):
      ① 부모 디렉터리 생성(0o700 시도, 실패는 WARN)
      ② identify(ro) — ours면 created=False로 반환(멱등), future/not_ours/corrupt는 예외
      ③ connect(rw)
      ④ **트랜잭션 밖** PRAGMA: journal_mode=WAL, synchronous=FULL,
         application_id, user_version (SQLite가 트랜잭션 안에서 거부하는 PRAGMA다)
      ⑤ BEGIN IMMEDIATE → DDL(표 9 + FTS5 1 · 뷰 4 · 트리거 20) + meta + policy + audit(kind='init', subject='-') → COMMIT
      ⑥ wal_checkpoint(TRUNCATE) 시도 → close

    DDL과 init 감사 이벤트가 **한 트랜잭션**이므로
    "표는 있는데 init 이벤트가 없는 원장"은 생기지 않는다.
    """


def identify(db: Path) -> DbIdentity:
    """항상 `mode=ro`로 먼저 연다(파일을 만들지 않는다).

    empty    = 파일이 0바이트이거나 sqlite_master가 비어 있음
    ours     = application_id == 0x4D494E54 and user_version == 1
    future   = user_version > SCHEMA_VERSION
    not_ours = application_id != 0 and != ours
    corrupt  = DatabaseError
    """


def ensure_schema(con: sqlite3.Connection) -> None:
    """`user_version`과 `meta.schema_version`이 다르면 MI-L008.
    마이그레이션은 **없다** — v1이 첫 버전이고, 앞으로의 변경은 새 도구 버전에서
    명시적 마이그레이션으로만 한다."""
```

- **표 개수 표기 규칙**: "표 9 + FTS5 1"로 센다. SQLite는 FTS5를 만들 때 `mem_fts_data`·`mem_fts_idx`·`mem_fts_docsize`·`mem_fts_config` **그림자 표 4개**를 자동 생성하므로 `sqlite_master`의 `type='table'`을 세면 14개가 된다. `doctor D06`은 **이름 목록**으로 검사한다.
- `meta` 고정 키 7개: `schema_version`, `engine`(`"mem-intake"`), `tool_version`, `created_at`, `chain_len`, `db_identity`(POSIX `st_dev:st_ino`, Windows는 생략), `policy_default_sha`.
- **DB 파일 권한**: POSIX에서 `init`이 만든 파일은 `0o600`으로 `chmod`(실패는 WARN). Windows는 ACL에 맡긴다.
- `init`은 `--policy`를 받아 그 정책을 `mem_policies`에 **미리 등록**한다. `intake`도 처음 보는 정책 해시를 만나면 같은 방식으로 등록한다(멱등).

### 4.3 연결·트랜잭션 규약 (Windows 잠금 회피 포함)

```python
@contextmanager
def connect(db: Path, *, mode: str = "rw", timeout_ms: int = BUSY_TIMEOUT_MS,
            attempts: Sequence[float] = BUSY_RETRIES) -> Iterator[sqlite3.Connection]:
    """단일 진입점. **반환 시 항상 close**한다.

    - **URI는 문자열 결합으로 만들지 않는다**(G15). `db`는 반드시 **일반 경로**이고,
      `:memory:`·`file:`·`?`/`#` 포함 경로는 StoreError(MI-S002)로 거부한다.
      uri = db.expanduser().resolve().as_uri() + ("?mode=ro" | "?mode=rwc")
      (`as_uri()`가 `%3F`·`%23`·공백·비ASCII를 인코딩해 파라미터 주입을 막는다.)
    - sqlite3.connect(uri, uri=True, timeout=timeout_ms/1000, isolation_level=None)
      mode=ro: 파일이 없으면 OperationalError → LedgerError(MI-L001)
    - PRAGMA: foreign_keys=ON, busy_timeout=?; (ro) query_only=ON,
      (rw) synchronous=FULL — **연결마다** 건다(init만 걸면 이후 쓰기 연결이 기본값에 맡겨진다).
    - 'database is locked'/'database table is locked'는 지수 백오프(50/150/400ms)로 재시도.
    - finally: con.close() — **예외 경로에서도 반드시**. Windows에서 열린 핸들은
      삭제·이름변경을 막는다.
    """


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE … COMMIT, 예외 시 ROLLBACK.

    isolation_level=None(autocommit) 위에서만 동작한다. 중첩 호출은 InternalError(MI-X001).
    `append_audit`·`record_batch`·`initialize` 쓰기는 **반드시 이 안**에서 일어난다:
    `seq = MAX(seq)+1` 조회와 INSERT 사이에 다른 연결이 끼어들면 PK 충돌로 감사가 유실된다.
    `append_audit`은 `con.in_transaction`이 False면 InternalError.
    """
```

| 상황 | 처리 |
|---|---|
| `database is locked` | 3회 재시도 후 `MI-L006`(exit 1, 힌트: 다른 `intake`가 기록 중) |
| `disk I/O error` / `database disk image is malformed` | `MI-L005`(exit 21, 힌트 `doctor`) |
| `PermissionError`(디렉터리 생성·파일 교체) | 3회 재시도 후 `MI-S004`/`MI-S006`(exit 1) |
| WAL 체크포인트 | 쓰기 명령 종료 시 `PRAGMA wal_checkpoint(TRUNCATE)`를 **시도**하고, busy면 경고(`checkpoint_busy`)로 남기고 성공으로 본다 |
| 읽기 전용 매체 | `mode=ro` 열기가 실패할 수 있다 → `doctor D14`가 미리 검사하고, `intake`는 원장 쓰기 불가를 `MI-S004`로 알린다 |
| Windows 파일 잠금 | **DB를 `os.replace` 하지 않는다.** 백업·내보내기는 `Connection.backup()` 또는 `VACUUM INTO`로 **새 파일에 쓰고** 그 파일을 교체 |
| 동시 `intake` 2건 | `BEGIN IMMEDIATE` + `UNIQUE(batch_id)`/`UNIQUE(candidate_id)`로 한쪽만 성공. 진 쪽은 재조회해 같은 배치면 재생, 다르면 `MI-L009` |
| 트랜잭션 밖 `append_audit` | `con.in_transaction == False` → `InternalError(MI-X001)` — 체인 seq 경쟁을 조용히 만들지 않는다 |
| WAL 체크포인트 시점 | **COMMIT 뒤**에만. 트랜잭션 안에서 부르면 busy/오류가 나고 체인이 중도에 남을 수 있다 |

- **읽기 연결은 쓰기 연결과 분리**한다. `history`·`verify-chain`·`drift`(원장 조회)는 `mode=ro`만 쓴다(파일을 0바이트로도 만들지 않는다).
  - 예외 하나: `drift`는 스캔이 끝난 뒤 **관측된 새 원문 버전을 `mem_sources`에 남기고 `kind='drift'` 감사 이벤트를 쓰기 위해** 별도의 `mode=rw` 트랜잭션을 연다(§7.2·V72). 사실은 건드리지 않는다. 읽기 전용 매체면 그 쓰기만 생략하고 경고 `source_record_skipped`를 낸다.
- `record_batch`는 **한 트랜잭션**에서 `policy → sources → batch → candidates → accepted → rejected → supersedes → audit → meta` 순으로 쓴다. 하나라도 실패하면 전부 롤백.
- `checkpoint(con) -> str` — `'ok'|'busy'|'skipped'`. busy는 경고이며 오류가 아니다.

### 4.4 함수 시그니처와 입출력 명세

```python
# ---------- 정책 ----------
def ensure_policy(con: sqlite3.Connection, policy: Policy, *, at: str) -> str:
    """(name, sha256)이 없으면 mem_policies에 INSERT. 있으면 기존 policy_id 반환.
    같은 sha에 다른 json이면 LedgerError(MI-L010) — 해시 충돌·수기 조작 탐지."""


# ---------- 원문 ----------
def source_id_for(path: str) -> str:
    """sha256('src\\x1f' + posix path)[:16]. 경로가 같으면 id가 같다."""

def ensure_source(con: sqlite3.Connection, *, path: str, sha256: str, bytes_: int,
                  line_count: int, at: str) -> str:
    """(source_id, sha256)가 없으면 INSERT(불변). 있으면 아무것도 하지 않는다(멱등).
    `sha256`은 `read_source`가 계산한 **실제 값**이다 — 호출자가 선언한 값이 아니다(V49).
    Returns source_id."""


# ---------- 배치 ----------
@dataclass(frozen=True, slots=True)
class BatchRow:
    batch_id: str
    content_sha256: str
    exit_code: int
    accepted: int
    superseded: int
    duplicates: int
    rejected: int
    warnings: int
    strict_escalated: bool
    at: str

def find_batch(con: sqlite3.Connection, batch_id: str, *, content_sha256: str | None = None) -> BatchRow | None:
    """`batch_id`로 먼저 찾고, 없으면 `content_sha256`으로 찾는다(V56 — 같은 내용·다른 id).
    후자로 찾으면 호출자(cli)가 경고 `batch_id_differs`를 낸다."""

def promote_fact(con: sqlite3.Connection, old_id: str, *, relation: str, lay: str,
                 ttl_days: int | None, reason_code: str, reason: str, at: str,
                 policy_id: str) -> str:
    """승격/강등: **새 행 + edge**. 새 행 id는 `sha16(relation + "\x1f" + old_id)`다(V57).

    `fact_id`를 재사용하면 같은 claim·같은 verified_at이라 **PK 충돌**이 난다(층·TTL만 다르다).
    candidate_id는 NULL, origin은 'promote'/'demote'다. old_id가 이미 은퇴했으면 LedgerError(MI-L009).
    Returns new fact id."""

def replay_batch(con: sqlite3.Connection, batch_id: str, *, policy: Policy) -> BatchReport:
    """저장된 후보·결과로 Verdict를 **재구성**한다(재계산 금지).
    - 후보마다 mem_accepted/mem_rejected를 조인한다.
    - 두 표 어디에도 없으면 LedgerError(MI-L012).
    - finindgs는 findings_json에서 복원한다.
    - replayed=True, recorded=False, chain_head=None(과거 이벤트의 hash는 복원 대상이 아니다).
    """


# ---------- 원장 문맥(중복 판정 입력) ----------
def get_fact(con: sqlite3.Connection, fact_id: str) -> NeighborRow | None:
    """id로 사실 1건. **은퇴·만료 여부를 함께** 돌려준다(X407~X409 판정).
    없으면 None(예외가 아니다 — `--supersedes` 검증은 판정이다)."""

def live_facts_for_drift(con: sqlite3.Connection, *, now: str,
                         limit: int) -> tuple[FactView, ...]:
    """드리프트 스캔 입력: 살아 있고 `source_id`가 있는 사실(최대 limit).
    `ORDER BY verified_at ASC, id ASC` — 오래된 것부터(먼저 낡는다)."""

def neighborhood(con: sqlite3.Connection, key: CandidateKey, *, subject: str,
                 kind: str, now: str, policy: Policy) -> Neighborhood:
    """3채널 + **동일 id 채널**을 **한 번의 읽기 트랜잭션**으로 모은다(§6.5 SQL 전문).

    - same_id: `mem_accepted.id`가 후보의 사실 id와 같은 행(live·만료·은퇴 **무관**) — 행 0
    - slot: 같은 (subject_key, kind)의 live 최신 1행
    - by_claim: claim_sha256 일치 live(최대 5)
    - near: FTS MATCH 상위 neighbors_k (쿼리는 build_match_query 결과)
    - live_count: 슬롯의 live 행 수(불변식 검사)
    """


# ---------- 기록 ----------
@dataclass(frozen=True, slots=True)
class RecordResult:
    recorded: bool
    batch_id: str
    chain_head: str
    audit_seq: int
    accepted: int
    superseded: int
    duplicates: int
    rejected: int
    warnings: tuple[str, ...]

def record_batch(db: Path, *, report: BatchReport, policy: Policy,
                 candidates: Sequence[Candidate], verdicts: Sequence[Verdict],
                 source_rows: Sequence[SourceMeta], args: Mapping[str, Any],
                 elapsed_ms: int, dry_run: bool = False,
                 keys: Sequence[CandidateKey] | None = None, at: str | None = None,
                 verify_tail_n: int = 0,
                 expect_head: str | None = None) -> RecordResult:
    """판정을 원장에 쓴다(멱등).

    `verify_tail_n`·`expect_head`는 **이 트랜잭션 안에서** 검사한다(§10.10·V60):
    `intake`가 ro 연결로 미리 본 결과와 커밋 사이에 원장이 바뀔 수 있기 때문이다.

    동작 순서:
      1. ensure_policy
      2. ensure_source — 실제로 읽은 원문만(거부된 후보의 원문도 **읽혔다면** 기록한다).
         기록하는 해시는 **검증된 실제 해시**뿐이다(V49). 후보가 선언한 `source.sha256`은
         여기에 들어가지 않는다 — 들어가면 Q304 거부가 FK 위반으로 바뀌어 배치가 롤백된다.
      3. mem_batches INSERT (UNIQUE 충돌 → 재조회: 같은 내용이면 replay 경로로 되돌린다)
      4. mem_candidates INSERT (전부 — 수용·거부 무관)
      5. mem_accepted INSERT (ACCEPT·SUPERSEDE + 승격/강등)
      6. mem_rejected INSERT (REJECT·DUPLICATE)
      7. mem_supersedes INSERT (SUPERSEDE·retire·promote·demote)
      8. append_audit — 배치 1건(kind='intake', subject='-', ref_kind='batch') + **비채택·대체
         결과별 1건**('reject'/'duplicate'/'supersede'). ACCEPT는 배치 이벤트의 detail.counts에
         포함되며 별도 이벤트를 만들지 않는다(수용은 배치의 사실이다). 합계가
         `limits.max_audit_per_batch`를 넘으면 결과별 이벤트를 생략하고 배치 이벤트 1건 +
         경고 `audit_truncated`로 닫는다.
      9. meta.chain_len 갱신(같은 트랜잭션)
    - `dry_run=True`면 아무것도 쓰지 않고 **빈 RecordResult(recorded=False)** 를 돌려준다.
    - `audit_seq`는 **마지막** 감사 이벤트의 seq다(체인 머리는 entry_hash).
    """


# ---------- 감사 체인 ----------
def verify_tail(db: Path, *, n: int) -> ChainResult:
    """기록 전 검증(읽기 전용). 마지막 n행(+직전 1행)의 링크·재계산 +
    `meta.chain_len == MAX(seq)` + 테이블 비어 있지 않음.
    n=0이면 생략(ok=True, reason='skipped'). 실패는 `I901(chain_broken)`."""

def verify_chain(db: Path, *, limit: int = 50000, full: bool = False) -> ChainResult:
    """seq 1..N 재계산. limit은 성능 상한이며 partial=True로 표시한다.
    - 링크 불일치·재계산 불일치·seq 구멍 → ok=False, first_bad_seq
    - `--expect-head`가 있으면 머리 비교(원장 밖 고정)"""

def append_audit(con: sqlite3.Connection, *, kind: str, ref_kind: str, ref_id: str,
                 subject: str, detail: Mapping[str, Any], at: str) -> tuple[int, str]:
    """직전 행을 **같은 트랜잭션에서** 읽어 prev_hash를 잡고 entry_hash를 계산해 INSERT.
    seq는 `MAX(seq)+1`(같은 트랜잭션). `con.in_transaction`이 False면 InternalError.
    meta.chain_len도 같은 트랜잭션에서 갱신(가드가 허용하는 키).

    - `subject`는 **빈 문자열이면 InternalError**다. 주어가 없는 이벤트(init·verify·export·
      doctor·gc·rebuild_fts)는 sentinel `'-'`를 쓴다(V41) — 스키마 CHECK(length 1..200)와
      호출 계약을 맞추기 위해서다.
    - `detail`은 canonical JSON으로 바꿔 저장하고, 체인은 **canonicalize한 뒤** 해시한다(§4.5).
    Returns (seq, entry_hash)."""


def history(con: sqlite3.Connection, *, now: str, subject: str | None = None,
            kind: str | None = None, layer: str | None = None,
            decision: str | None = None, match: str | None = None,
            live: bool = True, expired: bool = False, retired: bool = False,
            last: int = 20, stats: bool = False) -> HistoryResult: ...


def export_bridge_rows(con: sqlite3.Connection, *, now: str, policy: Policy,
                       kinds: Sequence[str] | None = None,
                       include_state: bool = False,
                       since: str | None = None) -> Iterator[dict[str, Any]]:
    """§4.7의 키만 가진 dict를 **결정적 순서**로 낸다(스트리밍, 메모리 O(1))."""
```

### 4.5 해시 체인 `mi-chain/1` (정확한 식)

```python
def _lp(name: str, value: str) -> bytes:
    raw = value.encode("utf-8")
    return f"{name}={len(raw)}:".encode("ascii") + raw + b"\n"

def chain_preimage(*, seq: int, at: str, kind: str, ref_kind: str, ref_id: str,
                   subject: str, detail_json: str, prev_hash: str) -> tuple[bytes, str]:
    """detail_json은 **저장된 문자열 그대로**가 아니라 canonicalize한 뒤 해시한다
    (검증도 같은 방식으로 다시 canonicalize한다)."""
    detail_sha = hashlib.sha256(canonical_json(json.loads(detail_json)).encode("utf-8")).hexdigest()
    pre = (b"mi-chain/1\n"
           + _lp("seq", str(seq))
           + _lp("at", at)
           + _lp("kind", kind)
           + _lp("ref", f"{ref_kind}:{ref_id}")
           + _lp("subject", subject)
           + _lp("detail", detail_sha)
           + _lp("prev", prev_hash))
    return pre, hashlib.sha256(pre).hexdigest()
```

- **길이 접두**를 쓰는 이유: `"\n".join`은 필드를 옮기거나 값 안에 개행을 넣어 **같은 해시를 다른 내용으로** 만들 수 있다. 길이 접두는 그 위조를 계산 불가능하게 만든다.
- **제네시스** `prev_hash = "0" * 64`. `seq`는 1부터 **구멍 없이** 증가한다.
- **`ref`에 두 값을 넣는다**: `batch:b-3f9a1c02`, `fact:9f2c1a40`, `''`(init·gc 요약).
- **검증 3단**: ① 각 행 `entry_hash == sha256(preimage)` ② `prev_hash == 직전 행 entry_hash`(seq 1은 제네시스) ③ `meta.chain_len == MAX(seq)` 그리고 **`COUNT(*) > 0`**.
  - **빈 체인은 `chain_len`과 무관하게 손상(`empty`)이다**(V59). `init`은 DDL과 같은 트랜잭션에서 `init` 이벤트를 쓰므로 **정상 원장의 체인은 절대 비지 않는다**. `chain_len=0`까지 맞춰 두는 지우개를 "처음 쓰는 기억"으로 인정하면 G9의 테일 검증이 무의미해진다. `verify_tail`도 같은 규칙을 쓰고, `record_batch`가 쓰기 트랜잭션 안에서 다시 확인한다(V60).
- **`verify-chain --expect-head H`**: 재계산한 머리가 H와 다르면 `MI-L011`(21). H는 **원장 밖**(CI 워크플로·커밋 메시지)에 고정해야 의미가 있다(§0.7-11).

### 4.6 `history` 질의 (SQL 전문)

```sql
-- 기본: 살아 있는 사실(만료 제외) + 필터
SELECT a.id, a.subject, a.subject_key, a.kind, a.layer, a.claim, a.verified_at,
       a.expires_at, a.confidence, a.origin, a.source_path, a.created_at
FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND (a.expires_at IS NULL OR a.expires_at > :now)
  AND (:kind    IS NULL OR a.kind = :kind)
  AND (:layer   IS NULL OR a.layer = :layer)
  AND (:subject IS NULL OR a.subject_key LIKE :subject_like)
ORDER BY a.verified_at DESC, a.id ASC
LIMIT :limit;

-- --expired: 만료됐지만 은퇴 edge가 없는 행
SELECT … FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND a.expires_at IS NOT NULL AND a.expires_at <= :now
ORDER BY a.expires_at DESC, a.id ASC LIMIT :limit;

-- --retired: 은퇴 edge가 있는 행(무엇이 이었는지 함께)
SELECT a.id, a.subject, a.kind, a.claim, s.relation, s.reason_code, s.at,
       s.new_id, n.claim AS new_claim
FROM mem_supersedes s
JOIN mem_accepted a ON a.id = s.old_id
LEFT JOIN mem_accepted n ON n.id = s.new_id
ORDER BY s.at DESC, a.id ASC LIMIT :limit;

-- --decision REJECT|DUPLICATE: 비채택
SELECT r.created_at, c.batch_id, c.seq, c.subject, c.kind, r.code, r.severity,
       r.decision, r.detail, r.hint, r.existing_id, r.similar_id, r.hamming
FROM mem_rejected r
JOIN mem_candidates c ON c.candidate_id = r.candidate_id
WHERE (:decision IS NULL OR r.decision = :decision)
  AND (:kind IS NULL OR c.kind = :kind)
ORDER BY r.created_at DESC, r.rejection_id DESC LIMIT :limit;

-- --match: FTS(안전 조립 질의) + 살아 있는 행
SELECT a.id, a.subject, a.kind, a.layer, a.claim, a.verified_at, bm25(mem_fts) AS score
FROM mem_fts
JOIN mem_accepted a ON a.rowid = mem_fts.rowid
WHERE mem_fts MATCH :q
  AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND (a.expires_at IS NULL OR a.expires_at > :now)
ORDER BY score, a.verified_at DESC, a.id ASC
LIMIT :limit;

-- --stats
SELECT kind, layer, COUNT(*) AS live FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND (a.expires_at IS NULL OR a.expires_at > :now)
GROUP BY kind, layer ORDER BY kind, layer;
```

- **필터를 `? IS NULL`로 흉내 내지 않는다** — 인덱스 사용이 흐려지고 바인딩 수가 틀리기 쉽다. 위 SQL은 **가독성용 정본**이고, 구현은 **있는 조건만 붙이는 동적 WHERE 조립**을 쓴다(`bridge-mem`의 `fts._where`와 같은 규율): `conds: list[str]` + `params: list[Any]`에 실제로 받은 필터만 넣는다. `IN (:kinds)` 같은 표기도 **placeholder를 개수만큼 확장**해야 한다(SQLite는 시퀀스 바인딩을 하지 않는다) — `",".join("?"*len(kinds))`.
- `:subject_like`는 `subject_key` 정확 일치가 아니라 **접두 일치**(`'deploy.%'`)다. 주어 계층을 훑을 때 쓴다.
- `ORDER BY`에 항상 `id ASC`를 붙인다 — 동점에서 SQLite가 임의 정렬하면 리포트가 재현되지 않는다.
- `--last`는 `limits.max_history_last`(1000)로 클램프하고, 클램프하면 경고 `last_clamped`를 낸다.

### 4.7 `export-bridge` 형식 (`mi-bridge/1`)

**한 줄 = 한 객체. `bridge-mem add --from-json -`의 허용 키만 쓴다.**

| 키 | 값 | 출처 |
|---|---|---|
| `summary` | `claim`(≤2,000자 — 상대 상한과 같다) | 필수 |
| `kind` | `rule` / `decision` / `observation` (아래 매핑) | 필수 |
| `ts` | `verified_at`의 **epoch 밀리초 정수** | 필수 |
| `source_ref` | `path#L<line>` 또는 `path#sha:<12>` (≤1,024자) | 필수 |
| `detail` | `source_quote` (`with_detail=true`일 때) | 선택 |
| `rule_source` | `imported`(기본) 또는 `user` | `rule`·`trap`·`preference`만 |
| `rule_topic` | `subject`(≤64자, 넘으면 자르고 경고) | `rule`·`trap`·`preference`만 |
| `session_id` | **쓰지 않는다** | — |
| `vector` | **쓰지 않는다** (이 도구는 벡터를 만들지 않는다) | — |

**kind 매핑(정확)**

| mem-intake kind | bridge-mem kind | 이유 |
|---|---|---|
| `rule` | `rule` | 그대로 |
| `trap` | `rule` | 함정은 "하지 마"의 한 형태다(부정 규칙) |
| `preference` | `rule` | 핀 고정 규칙으로 읽히는 것이 맞다(`rule_topic`으로 주제 구분) |
| `plan` | `decision` | 확정된 선택·다음 단계 |
| `fact` | `observation` | 관찰된 사실 |
| `state` | `observation` (기본 제외) | 수명이 짧다 — 장기 기억에 넣지 않는다(V22) |

**SQL과 정렬**

```sql
SELECT a.id, a.subject, a.kind, a.claim, a.source_quote, a.source_path, a.source_line,
       a.source_sha256, a.verified_at, a.layer
FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND (a.expires_at IS NULL OR a.expires_at > :now)
  AND a.kind IN (?, ?, ?, ?, …)          -- export.kinds 크기만큼 placeholder 확장(V49)
  AND (CASE a.layer WHEN 'L0' THEN 0 WHEN 'L1' THEN 1 WHEN 'L2' THEN 2 ELSE 3 END)
      >= :min_layer_rank                 -- --min-layer / export.min_layer (V34)
  AND (:since IS NULL OR a.verified_at >= :since)
ORDER BY CASE a.kind
           WHEN 'rule' THEN 0 WHEN 'trap' THEN 1 WHEN 'preference' THEN 2
           WHEN 'plan' THEN 3 WHEN 'fact' THEN 4 ELSE 5 END,
         a.verified_at ASC, a.id ASC
LIMIT :max_records_plus_one;             -- = max_records + 1 (초과 검출용)
```

- **`--min-layer`가 SQL에 있다**(V34): 빠지면 `L0` 원문 관찰이 장기 기억으로 새고 `skipped.layer`도 셀 수 없다. 순위는 `L0=0 < L1=1 < L2=2 < L3=3`이고 기본은 `min_layer_rank=1`(L1 이상)이다.
- **상한은 `max_records + 1`행을 읽어 판정**한다(V34): `LIMIT :max_records`는 초과를 **알 수 없게** 만든다. `max_records+1`행이 오면 `MI-V002`(조용히 자르지 않는다).

- **정렬이 계약의 일부**다: 같은 원장·같은 필터 → **같은 바이트**(G22). `verified_at ASC`인 이유는 상대가 노트 체인을 **시간 순**으로 이어 붙이기 때문이다.
- **`ts` 변환**: `int(datetime.strptime(verified_at, UTC_FMT).replace(tzinfo=utc).timestamp() * 1000)`.
- **`source_ref`**: `source_line`이 있으면 `path#L412`, 없으면 `path#sha:<sha256[:12]>`. 경로는 **root 상대 posix**다(절대경로를 내보내지 않는다 — 개인정보).
- **`detail`**: `with_detail=true`(기본)면 인용을 넣는다. `bridge-mem`의 §5.6 "원문을 반드시 함께" 요구를 만족시키는 유일한 필드다.
- **`rule_topic` 자르기**: `subject[:64]`. 자르면 `warnings`에 `rule_topic_truncated` 1건(레코드 수와 무관하게 1번).
- **`state` 제외**: `include_state=true`(명시)일 때만. 그때도 `kind=observation`.
- **`layer` 필터**: `min-layer` 기본 `L1` — L0 원문 관찰은 장기 기억의 값이 낮다(D21). `--min-layer L0`로 넓힌다.
- **출력 상한**: `max_records`(100,000). 넘으면 **자르지 않고** `MI-V002`(exit 2, 힌트: `--since`로 나눠라). 조용히 자르면 "다 내보냈다"고 믿는다(§12 T-EXP-14).
- **`skipped` 집계**: 기본 제외로 빠진 `state` 건수와 `min_layer` 미달 건수를 센다(`{"state":12,"layer":30}`). **필터는 SQL에서 하고 세는 것은 같은 조건의 COUNT**다(두 번 세지 않게 WHERE 조각을 하나만 쓴다).
- **`export` 감사 이벤트는 best-effort**다(§8.6): 읽기 전용 매체에서는 이벤트를 생략하고 경고 `verify_event_skipped`를 낸다 — 읽기 명령이 쓰기 때문에 실패하면 안 된다.

### 4.8 보조 레코드 (행·배치)

```python
@dataclass(frozen=True, slots=True)
class SourceMeta:
    path: str
    sha256: str
    bytes_: int
    line_count: int
    read: bool                     # 실제로 열어서 읽었는가(거부 후보 포함)

@dataclass(frozen=True, slots=True)
class HistoryResult:
    rows: tuple[Mapping[str, Any], ...]
    stats: Mapping[str, Any] | None
    partial: bool
    truncated: bool
    warnings: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    checked: int
    total: int
    head: str
    partial: bool
    first_bad_seq: int | None
    reason: str                    # 'ok' | 'skipped' | 'hash_mismatch' | 'link_mismatch' |
                                   # 'gap' | 'chain_len_mismatch' | 'empty'
```

- **`mem_candidates`의 `raw_json`**: 정규화 후 canonical JSON. `privacy.store_raw_json=false`면 `raw_json='{}'` + `raw_sha256`만(감사 추적은 해시로).
- **`findings_json`**: `[Finding.to_json(), …]` — 원장은 **판정 근거 전체**를 보관한다. `history --decision REJECT --json`이 이것을 그대로 낸다.
- **`waivers_json`**: `[{"code":"Q102","reason":"…","at":"…","by":"cli"}]` — `--allow-re-readable` 같은 우회의 흔적.

### 4.9 손상·동시성·복구

| 상황 | 탐지 | 복구 |
|---|---|---|
| 원장 파일 삭제 | `MI-L001`(파일 없음) | `init`(새 원장). 기존 기억은 **사라졌다** — 백업이 유일한 답(`doctor D14`가 백업 나이를 경고) |
| 원장 교체(다른 도구 DB) | `MI-L003`(application_id) | 경로 확인 |
| 체인 꼬리 삭제 | `meta.chain_len` > `MAX(seq)` → `I901` | 백업 복원. `intake`는 **기록을 거부**한다 |
| 체인 중간 변조 | `verify-chain --full` 재계산 불일치 | 해당 구간 이후 신뢰 불가. `--expect-head`로 원장 밖 머리와 대조 |
| FTS 인덱스 손실 | `D16` count 불일치 → `I902` | `doctor --fix-fts`(구현 시) = `INSERT INTO mem_fts(mem_fts) VALUES('rebuild')` |
| 동시 `intake` | `BEGIN IMMEDIATE` + UNIQUE | 진 쪽은 `MI-L006` 또는 재생 |
| 부분 쓰기(프로세스 사망) | 트랜잭션 롤백(WAL) | 아무것도 남지 않음 — `batch_id` 재실행이 안전 |
| `secret`·개인정보가 인용에 | 탐지하지 않는다(도구는 내용을 판단하지 않는다) | `privacy.store_quote=false`로 **인용을 저장하지 않는** 모드. README 경고 |

- **`--repair` 명령은 만들지 않는다.** append-only 원장의 자동 수리는 "무엇이 진짜였는지"를 도구가 결정하는 일이다. 복구는 **백업 복원** 또는 **새 원장 + `export-bridge`로 다시 넣기**다(§15.2).

---

## 5. 게이트 규칙 (`gate.py`)

### 5.1 규칙 데이터 구조 (`gate.py` — 정확한 내용)

```python
@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str
    family: Family
    severity: Severity            # 기본 심각도(정책이 덮을 수 있다)
    title: str                    # 사람이 읽는 한 줄
    decision: str                 # 'REJECT' | 'DUPLICATE' | 'ACCEPT' | 'SUPERSEDE' | 'INFO'
    field: str                    # 위반 시 주로 지목하는 필드
    policy_keys: tuple[str, ...]  # 이 규칙이 쓰는 정책 키(정책 없이 판정 불가 표시)


CATALOG: dict[str, RuleSpec] = {spec.code: spec for spec in (
    # 구조(X)
    RuleSpec("X401", Family.X, Severity.BLOCK, "claim에 개행이 있다", "REJECT", "claim", ()),
    RuleSpec("X402", Family.X, Severity.BLOCK, "claim 길이가 범위를 벗어났다", "REJECT", "claim",
             ("gate.min_claim_chars", "gate.max_claim_chars")),
    RuleSpec("X403", Family.X, Severity.BLOCK, "kind에 허용되지 않는 층이다", "REJECT", "layer",
             ("layers.allowed",)),
    RuleSpec("X404", Family.X, Severity.BLOCK, "주어 문법이 틀렸다", "REJECT", "subject",
             ("gate.max_subject_chars", "gate.max_subject_segments")),
    RuleSpec("X405", Family.X, Severity.BLOCK, "TTL이 kind의 범위를 벗어났다", "REJECT", "ttl_days",
             ("ttl.default_days", "ttl.max_days")),
    RuleSpec("X406", Family.X, Severity.BLOCK, "이 kind에 허용되지 않는 신뢰도다", "REJECT", "confidence",
             ("confidence.allowed",)),
    RuleSpec("X407", Family.X, Severity.BLOCK, "대체 대상이 원장에 없다", "REJECT", "supersedes", ()),
    RuleSpec("X408", Family.X, Severity.BLOCK, "대체 대상의 kind가 다르다", "REJECT", "supersedes", ()),
    RuleSpec("X409", Family.X, Severity.BLOCK, "대체 대상이 이미 은퇴했다", "REJECT", "supersedes", ()),
    RuleSpec("X410", Family.X, Severity.BLOCK, "자기 자신을 대체하려 했다", "REJECT", "supersedes", ()),
    RuleSpec("X411", Family.X, Severity.WARN, "태그가 형식에 맞지 않아 버렸다", "ACCEPT", "tags",
             ("limits.max_tags", "limits.max_tag_chars")),
    # Q1 재조회
    RuleSpec("Q101", Family.Q1, Severity.BLOCK, "재조회 가능하다고 선언됐다", "REJECT", "re_readable", ()),
    RuleSpec("Q102", Family.Q1, Severity.BLOCK, "상태인데 재조회 가능한 주어다", "REJECT", "subject",
             ("gate.re_readable_kinds", "gate.re_readable_subjects")),
    RuleSpec("Q103", Family.Q1, Severity.WARN, "재조회 가능성을 사유와 함께 무시했다", "ACCEPT", "re_readable", ()),
    # Q2 파생
    RuleSpec("Q201", Family.Q2, Severity.BLOCK, "원문을 그대로 옮긴 것을 파생으로 우겼다", "REJECT", "claim",
             ("gate.copy_ratio",)),
    RuleSpec("Q202", Family.Q2, Severity.WARN, "L0인데 파생 문장이다", "ACCEPT", "layer", ("gate.copy_ratio",)),
    RuleSpec("Q203", Family.Q2, Severity.INFO, "복사 판정을 할 수 없다", "INFO", "source.quote", ()),
    # Q3 출처
    RuleSpec("Q301", Family.Q3, Severity.BLOCK, "출처가 없다", "REJECT", "source.path",
             ("gate.require_quote_kinds",)),
    RuleSpec("Q302", Family.Q3, Severity.BLOCK, "인용이 원문에 없다", "REJECT", "source.quote", ()),
    RuleSpec("Q303", Family.Q3, Severity.BLOCK, "원문을 읽을 수 없다", "REJECT", "source.path", ()),
    RuleSpec("Q304", Family.Q3, Severity.BLOCK, "선언한 원문 해시가 다르다", "REJECT", "source.sha256", ()),
    RuleSpec("Q305", Family.Q3, Severity.BLOCK, "이 kind에 허용되지 않는 신뢰도다", "REJECT", "confidence",
             ("gate.verified_kinds",)),
    RuleSpec("Q306", Family.Q3, Severity.BLOCK, "검증일이 미래다", "REJECT", "verified_at",
             ("gate.future_tolerance_hours",)),
    RuleSpec("Q307", Family.Q3, Severity.WARN, "검증일이 오래됐다", "ACCEPT", "verified_at",
             ("gate.verified_max_age_days", "ttl.stale_cap_days")),
    # TTL
    RuleSpec("T601", Family.T, Severity.BLOCK, "TTL 0일은 즉시 만료된다", "REJECT", "ttl_days", ()),
    RuleSpec("T602", Family.T, Severity.WARN, "TTL이 없는 kind에 TTL을 줬다", "ACCEPT", "ttl_days",
             ("ttl.none_kinds",)),
    RuleSpec("T603", Family.T, Severity.WARN, "state TTL을 1일로 잘랐다", "ACCEPT", "ttl_days",
             ("ttl.max_days.state", "ttl.clamp_state")),
    RuleSpec("T604", Family.T, Severity.WARN, "추론 사실 TTL을 상한으로 잘랐다", "ACCEPT", "ttl_days",
             ("ttl.inferred_max_days",)),
    # 중복·대체
    RuleSpec("C501", Family.C, Severity.BLOCK, "같은 슬롯에 다른 사실이 살아 있다", "REJECT", "subject",
             ("gate.conflict_mode",)),
    RuleSpec("C502", Family.C, Severity.WARN, "옛 사실을 대체했다", "SUPERSEDE", "subject", ()),
    RuleSpec("C503", Family.C, Severity.INFO, "같은 사실이 이미 있다", "DUPLICATE", "claim", ()),
    RuleSpec("C504", Family.C, Severity.WARN, "표현만 다른 같은 사실이 있다", "DUPLICATE", "claim",
             ("sim.max_hamming", "sim.min_word_jaccard")),
    RuleSpec("C505", Family.C, Severity.WARN, "같은 claim이 다른 주어에 있다", "DUPLICATE", "subject", ()),
    RuleSpec("C506", Family.C, Severity.WARN, "주어가 표류한 것 같다", "ACCEPT", "subject",
             ("gate.subject_alias_mode", "gate.subject_alias_min_jaccard")),
    RuleSpec("C507", Family.C, Severity.BLOCK, "규칙은 명시적 대체 없이 밀어낼 수 없다", "REJECT", "subject",
             ("gate.rule_conflict_mode",)),
    RuleSpec("C508", Family.C, Severity.WARN, "같은 슬롯에 함께 두었다", "ACCEPT", "subject", ()),
    RuleSpec("C509", Family.C, Severity.WARN, "표현이 비슷한 다른 사실이 있다", "ACCEPT", "claim",
             ("sim.max_hamming",)),
    RuleSpec("C510", Family.C, Severity.BLOCK, "더 최신 사실을 낡은 claim으로 덮으려 했다", "REJECT", "verified_at", ()),
    # 품질 경고(W)
    RuleSpec("W801", Family.X, Severity.WARN, "claim이 질문이다", "ACCEPT", "claim", ()),
    RuleSpec("W802", Family.X, Severity.WARN, "검증일을 주지 않아 지금으로 잡았다", "ACCEPT", "verified_at", ()),
    RuleSpec("W803", Family.X, Severity.WARN, "지시문 형태의 claim이다", "ACCEPT", "claim", ()),
    RuleSpec("W804", Family.X, Severity.WARN, "주어가 한 마디다", "ACCEPT", "subject", ()),
    RuleSpec("W805", Family.X, Severity.WARN, "사실인데 변하는 값처럼 읽힌다", "ACCEPT", "kind", ()),
    RuleSpec("W806", Family.X, Severity.WARN, "추론으로 만든 기억이다", "ACCEPT", "confidence", ()),
    RuleSpec("W807", Family.X, Severity.WARN, "미확인 항목이 있는데 verified다", "ACCEPT", "unknowns", ()),
)}
```

- **카탈로그는 데이터**다. 테스트가 `CATALOG`의 45개 코드 전부에 대해 ① 심각도 유효 ② `family` 유효 ③ `policy_keys`의 키가 정책 스키마에 존재 ④ `title` 비어 있지 않음 을 단언한다(`T-STR-25`).
- **`decision` 열이 있는 이유**: 규칙이 "거부"인지 "비채택(중복)"인지 "경고 후 수용"인지를 카탈로그가 말한다. `gate.evaluate`가 이 열을 읽어 `Verdict.decision`을 정한다(코드 하나가 판정을 결정).

### 5.2 심각도·집계 규칙

1. **심각도 우선순위**: `INFO < WARN < BLOCK`. finding이 하나도 없으면 `INFO`.
2. **정책 덮기**: `severity_overrides`가 있으면 그 코드의 심각도를 바꾼다. **`X4xx`·`Q3xx`·`I9xx`는 덮을 수 없다**(게이트의 뼈대). 덮으려 하면 `MI-P002`.
3. **`decision` 보정**: `REJECT`면 `BLOCK`, `SUPERSEDE`면 최소 `WARN`, `DUPLICATE`면 카탈로그 심각도(INFO/WARN), `ACCEPT`면 finding 최악값.
4. **finding 상한**: 후보당 `limits.max_findings`(기본 30)를 넘으면 **자르고** `truncated_findings=true`를 `Verdict`에 남긴다(원장 `findings_json`에도 `{"truncated":true}`).
5. **finding id**: `Finding.finding_id`는 결정적 12자. 같은 후보·같은 코드·같은 detail이면 같은 id — `history`에서 "같은 실수가 반복되는가"를 셀 수 있다.
6. **우회(waiver)**: `--allow-re-readable`은 `Q101`/`Q102`를 `Q103`(WARN)으로 **내린다**. `--allow-coexist`는 `C501`을 `C508`(WARN)로 내린다. 우회는 **사유 40자 이상**이 필요하고 `waivers_json`·감사 이벤트에 남는다. **`Q3xx`·`X4xx`는 우회 불가**(출처 없는 규칙을 사유로 통과시키면 게이트가 아니다).

### 5.3 규칙 요약표 (45개)

| 코드 | 가족 | 심각도 | 판정 | 트리거 한 줄 |
|---|---|---|---|---|
| `X401` | X | BLOCK | REJECT | claim에 개행이 있다 |
| `X402` | X | BLOCK | REJECT | claim이 8자 미만 또는 2,000자 초과 |
| `X403` | X | BLOCK | REJECT | `kind × layer` 허용표 위반 |
| `X404` | X | BLOCK | REJECT | 주어 문법·길이·마디 수 위반 |
| `X405` | X | BLOCK | REJECT | 명시 TTL이 kind 범위 밖 |
| `X406` | X | BLOCK | REJECT | 신뢰도 조합이 허용표 밖(`plan`+`unverified` 등 — `rule`·`trap`·`state`는 `Q305`) |
| `X407` | X | BLOCK | REJECT | `--supersedes` 대상 없음 |
| `X408` | X | BLOCK | REJECT | 대체 대상의 kind 불일치 |
| `X409` | X | BLOCK | REJECT | 대체 대상이 이미 은퇴 |
| `X410` | X | BLOCK | REJECT | 자기 id를 대체 |
| `X411` | X | WARN | ACCEPT | 잘못된 태그를 버림 |
| `Q101` | Q1 | BLOCK | REJECT | `re_readable` 선언이 있다 |
| `Q102` | Q1 | BLOCK | REJECT | `state` + 재조회 가능 주어 |
| `Q103` | Q1 | WARN | ACCEPT | `--allow-re-readable`로 통과 |
| `Q201` | Q2 | BLOCK | REJECT | L1+ 인데 claim이 인용의 복사(≥0.85) |
| `Q202` | Q2 | WARN | ACCEPT | L0 인데 claim이 파생(<0.85) |
| `Q203` | Q2 | INFO | — | 인용이 없거나 너무 짧아 복사 판정 불가 |
| `Q301` | Q3 | BLOCK | REJECT | 필수 출처(path·quote·verified_at) 결측 |
| `Q302` | Q3 | BLOCK | REJECT | 인용이 원문에 없다 |
| `Q303` | Q3 | BLOCK | REJECT | 원문을 읽을 수 없다(없음·봉인 밖·큼) |
| `Q304` | Q3 | BLOCK | REJECT | 선언 해시 ≠ 실제 해시 |
| `Q305` | Q3 | BLOCK | REJECT | `inferred`/`unverified` 금지 kind |
| `Q306` | Q3 | BLOCK | REJECT | 검증일이 미래(+24h 초과) |
| `Q307` | Q3 | WARN | ACCEPT | 검증일이 365일 초과 → TTL 14일 상한 |
| `T601` | T | BLOCK | REJECT | TTL 0일 |
| `T602` | T | WARN | ACCEPT | TTL 없는 kind에 TTL 지정 → 무시 |
| `T603` | T | WARN | ACCEPT | `state` TTL > 1일 → 1일로 자름 |
| `T604` | T | WARN | ACCEPT | 추론 사실 TTL > 30일 → 30일로 자름 |
| `C501` | C | BLOCK | REJECT | 같은 슬롯에 다른 claim, `conflict_mode=reject` |
| `C502` | C | WARN | SUPERSEDE | 같은 슬롯을 새 claim으로 대체 |
| `C503` | C | INFO | DUPLICATE | 같은 claim이 이미 살아 있다(멱등) |
| `C504` | C | WARN | DUPLICATE | 다른 주어인데 표현만 다르다 |
| `C505` | C | WARN | DUPLICATE | 같은 claim이 다른 주어에 있다 |
| `C506` | C | WARN | ACCEPT | 주어 표류 의심(경고 후 수용) |
| `C507` | C | BLOCK | REJECT | 규칙 충돌에 명시적 `--supersedes` 없음 |
| `C508` | C | WARN | ACCEPT | `--allow-coexist`로 같은 슬롯 공존 |
| `C509` | C | WARN | ACCEPT | 해밍 ≤ 3인 다른 사실이 있다 |
| `C510` | C | BLOCK | REJECT | 같은 슬롯에 **더 최신** 사실이 살아 있다 |
| `W801` | X | WARN | ACCEPT | claim이 `?`로 끝난다 |
| `W802` | X | WARN | ACCEPT | `verified_at` 미지정 → `now` |
| `W803` | X | WARN | ACCEPT | 지시문 형태(`ignore previous` 등) |
| `W804` | X | WARN | ACCEPT | 주어가 한 마디(`deploy`) |
| `W805` | X | WARN | ACCEPT | `fact`인데 "현재/오늘/진행 중" |
| `W806` | X | WARN | ACCEPT | `confidence=inferred` |
| `W807` | X | WARN | ACCEPT | `unknowns`가 있는데 `verified` |
| `DR701` | DR | (정책) | — | 원문이 바뀌었지만 인용은 남아 있다 |
| `DR702` | DR | (정책) | — | 원문이 바뀌었고 인용이 사라졌다 |
| `DR703` | DR | (정책) | — | 원문 파일이 없다 |
| `DR704` | DR | (정책) | — | 원문을 읽을 수 없다(권한·큼) |
| `DR705` | DR | BLOCK | — | 사실에 `source_sha256`이 없다(불변식 위반) |

> `DR7xx`의 심각도는 `drift.*` 정책 키가 정한다(기본값: `DR701` WARN · `DR702` BLOCK · `DR703` WARN · `DR704` WARN · `DR705` BLOCK). `intake`의 판정에는 쓰이지 않고 `drift`·`gc`만 쓴다.
>
> **무결성 코드 `I901`~`I905`는 규칙이 아니라 오류 코드(`MI-I9xx`)다.** `CATALOG`(45개)에 들어가지 않고, `mem_rejected`에 기록되지 않으며, `exit 21`로 끝난다.

### 5.4 규칙별 상세

#### 5.4.1 구조 — `X401`~`X411`, `W801`~`W807`

```python
def check_structure(c: Candidate, policy: Policy) -> list[Finding]:
    """순수 함수. 원장·파일을 읽지 않는다(9단계의 첫 블록)."""
```

| 코드 | 정확한 트리거 | detail 문구(예) | hint |
|---|---|---|---|
| `X401` | `"\n" in c.claim or "\r" in c.claim` (정규화 **전** 원문 기준) | `claim에 개행 2개` | `한 줄로 쓰세요: 개행은 " · "로 바꾸는 것이 보통입니다` |
| `X402` | `len(c.claim) < gate.min_claim_chars` 또는 `> gate.max_claim_chars` | `claim 5자 (최소 8자)` / `claim 2,412자 (최대 2,000자)` | `더 구체적으로 쓰세요` / `핵심 1줄로 줄이고 상세는 note에` |
| `X403` | `str(c.layer) not in policy.layers.allowed[str(c.kind)]` | `rule은 L2·L3만 허용 (요청 L0)` | `layer를 L3로 두거나 kind를 fact로` |
| `X404` | 주어 정규화 후 ① 마디 수 1~6 밖 ② 마디가 `SUBJECT_SEG_RE` 불일치 ③ 전체 200자 초과 ④ 빈 마디 | `주어 3번째 마디 'Force Push'에 공백` | `소문자·숫자·한글·-·_만, 점으로 구분: deploy.rule.force-push` |
| `X405` | `ttl_days < 0` 또는 (`kind`의 상한 초과, `state` 제외) | `fact TTL 400일 (상한 365일)` | `--ttl-days 365 이하` |
| `X406` | `kind ∈ {plan, preference, fact}`이고 `confidence`가 `confidence.allowed[kind]` 밖이거나, `fact`+`unverified`인데 L0가 아님. **`rule`·`trap`·`state`는 X406의 대상이 아니다**(Q305가 맡는다 — V36) | `plan은 unverified를 허용하지 않습니다` | `confidence를 verified/inferred로` |
| `X407` | `supersedes`가 `mem_accepted`에 없다 | `대체 대상 3f9a1c02… 없음` | `history --retired로 id를 확인하세요` |
| `X408` | 대상의 `kind` ≠ 후보 `kind` | `대상 rule ↔ 후보 fact` | `kind가 다르면 대체가 아니라 새 사실입니다` |
| `X409` | 대상이 이미 은퇴(edge 있음) | `대상 3f9a1c02… 는 2026-12-09에 은퇴` | `살아 있는 사실만 대체할 수 있습니다` |
| `X410` | `supersedes == compute_id(c, key)` | `자기 id 4b7d0e21… 를 대체` | `같은 사실이면 대체하지 마세요` |
| `X411` | 태그 중 `max_tags` 초과·`max_tag_chars` 초과·빈 태그·비문자 | `태그 3개 버림 (12개 중)` | `태그는 8개·32자 이하` |
| `W801` | `c.claim.rstrip().endswith("?")` | `claim이 질문입니다` | `답을 쓰세요: 질문은 기억이 아닙니다` |
| `W802` | `verified_at` 미지정 → `now`로 채움 | `verified_at 미지정 → 2026-12-11T02:18:49Z` | `--verified-at을 주세요(수명 계산의 기준)` |
| `W803` | claim이 `data/injection-hints.txt`의 힌트 토큰을 포함(대소문자 무시) | `지시문 힌트 2개: "ignore previous", "system:"` | `기억은 지시가 아닙니다 — 필요하면 rule로 쓰고 출처를 붙이세요` |
| `W804` | 주어 마디 수 == 1 (kind ≠ `state`) | `주어가 한 마디: deploy` | `deploy.rule.* 처럼 2마디 이상 권장` |
| `W805` | `kind == fact` 이고 claim에 `현재·오늘·지금·진행 중·최신` 포함 | `fact인데 "현재"` | `지금 값이면 kind=state (TTL 1일)` |
| `W806` | `confidence == inferred` (허용 kind에서) | `inferred 기억 (TTL 30일 상한)` | `확인했으면 verified로` |
| `W807` | `unknowns`가 비어 있지 않은데 `confidence == verified` | `미확인 1건이 있는데 verified` | `confidence=inferred로 낮추거나 unknowns를 비우세요` |

- **`W801`~`W807`은 전부 `ACCEPT`(경고 후 수용)** 이다. 거부가 아닌 이유: 문체·표기 문제로 기억을 잃는 것이 더 비싸다.
- **`X411`은 태그만 버리고 나머지는 수용**한다. 태그는 검색 보조이지 계약이 아니다.
- **`W803`은 거부하지 않는다**: "시스템 프롬프트를 바꾸지 마라"처럼 정당한 금지 규칙이 지시문 형태다. 이 경고의 목적은 **나중에 프롬프트로 렌더될 때** 사람이 한 번 보게 하는 것이다(G20).

#### 5.4.2 Q1 — 재조회 가능 (`Q101`~`Q103`)

```python
def check_q1(c: Candidate, policy: Policy, *, allow: bool, reason: str) -> list[Finding]:
    if c.re_readable:
        f = Finding("Q101", Family.Q1, Severity.BLOCK, "re_readable",
                    f"재조회 선언: {c.re_readable}",
                    "저장하지 말고 필요할 때 조회하세요 (기억은 다음 턴에 읽을 수 없는 것)")
        return [downgrade(f, allow, reason, "Q103")]
    if str(c.kind) in policy.gate.re_readable_kinds:
        hit = match_re_readable(subject_key(c.subject), policy.gate.re_readable_subjects)
        if hit:
            f = Finding("Q102", Family.Q1, Severity.BLOCK, "subject",
                        f"재조회 가능한 주어: {hit}",
                        "도구로 다시 읽을 수 있는 값은 저장하지 않습니다 (state TTL도 1일)")
            return [downgrade(f, allow, reason, "Q103")]
    return []
```

- **`match_re_readable(subject_key, vocab)`**: `subject_key`를 `.`·`-`·`_`로 쪼개 소문자 토큰 집합을 만들고, `vocab`과의 교집합이 비지 않으면 그 토큰을 돌려준다. **정확한 토큰 일치**이지 부분 문자열이 아니다(`calendar`가 `calendars`를 잡지 않는다 — 어휘에 둘 다 넣는다).
- **어휘(정본, 24개)**: `calendar`·`schedule`·`event`·`today`·`parcel`·`delivery`·`tracking`·`inbox`·`unread`·`mail_count`·`weather`·`forecast`·`airq`·`price`·`stock`·`quote`·`ci`·`build`·`pr`·`branch`·`battery`·`steps`·`location`·`now`. (24개 — `data/re-readable.txt`가 정본이고 부록 C.1에 전문)
- **왜 `state`에만 적용하나**(`gate.re_readable_kinds=["state"]`): `fact`에 적용하면 "가격" 같은 장기 사실까지 거부된다. 상태는 **kind가 이미 말한다**.
- **`Q103`(우회)**: `--allow-re-readable --reason "…"`. `detail`에 원래 코드를 남긴다: `재조회 가능성을 사유로 무시: maps (Q102)`. 사유 40자 미만이면 `MI-U005`.
- **반례(거부하지 않아야 하는 것)**: `subject="deploy.rule.branch-protection"` — `branch`가 어휘에 있지만 **kind가 rule**이므로 Q1 대상이 아니다. `kind=state, subject="deploy.state.last-failure"` — 어휘에 없다 → 통과(배포 실패 상태는 다시 읽을 도구가 없다).

#### 5.4.3 Q2 — 파생성 (`Q201`~`Q203`)

```python
def check_q2(c: Candidate, key: CandidateKey, policy: Policy) -> list[Finding]:
    if c.provenance is None or not c.provenance.quote:
        return [Finding("Q203", Family.Q2, Severity.INFO, "source.quote",
                        "인용이 없어 복사 판정을 생략", "")]
    if (key.shingle_count < policy.sim.min_shingles
            or len(key.claim_norm) < policy.sim.min_claim_chars):
        return [Finding("Q203", Family.Q2, Severity.INFO, "claim",
                        f"claim {len(key.claim_norm)}자·shingle {key.shingle_count}개 "
                        f"(최소 {policy.sim.min_claim_chars}자·{policy.sim.min_shingles}개)", "")]
    ratio = containment(shingles(key.claim_norm, policy.sim.shingle),
                        shingles(c.provenance.quote, policy.sim.shingle))
    if ratio >= policy.gate.copy_ratio and str(c.layer) != "L0":
        return [Finding("Q201", Family.Q2, Severity.BLOCK, "claim",
                        f"인용 포함률 {ratio:.2f} ≥ {policy.gate.copy_ratio:.2f} (층 {c.layer})",
                        "원문을 그대로 옮기지 말고 ① L0로 넣거나 ② 추론한 문장으로 다시 쓰세요")]
    if ratio < policy.gate.copy_ratio and str(c.layer) == "L0":
        return [Finding("Q202", Family.Q2, Severity.WARN, "layer",
                        f"L0인데 인용 포함률 {ratio:.2f} — 파생 문장입니다",
                        "해석이 들어갔으면 layer=L1로 두세요")]
    return []
```

- **포함률의 정확한 정의**: `containment(A, B) = |A ∩ B| / |A|` where `A = shingles(claim_norm)`, `B = shingles(quote)`, shingle = `normalize_for_sim` 텍스트의 **문자 5-gram 집합**. 분모는 **claim**이다("claim의 몇 %가 인용 안에 있나").
- **왜 이 방향인가**: 반대(quote 기준)로 하면 짧은 claim이 긴 인용 안에 완전히 들어가도 1.0이 안 되고, 긴 인용의 대부분을 요약한 좋은 claim이 낮은 점수를 받는다.
- **`copy_ratio=0.85`의 의미**: claim의 5-gram 중 85% 이상이 인용 안에 있으면 "복사"다. 조사·어미만 바꾼 문장은 0.85~0.95에 들어온다. **캘리브레이션 전 값**이다(§0.7-3).
- **반례**: claim `"force push는 main에 금지"`, quote `"force push 하지 마"` → 포함률 ≈ 0.3(문자열이 다르다) → 파생으로 인정. **이것이 정상**이다(요약은 당연히 문자열이 다르다). Q2가 잡는 것은 "인용을 거의 그대로 붙여 넣고 kind=fact, layer=L1로 우기는" 경우다.
- **`Q203`이 INFO인 이유**: 판정 불가를 거부로 만들면 짧은 상태 기억이 전부 막힌다. 다만 `detail`에 **왜 못 했는지**를 남겨 `--explain`에서 보이게 한다.

#### 5.4.4 Q3 — 출처 (`Q301`~`Q307`)

**검사 순서(고정)** — 싼 것 먼저, I/O는 마지막:

```python
def check_q3(c: Candidate, policy: Policy, *, now: str, reader: QuoteReader) -> list[Finding]:
    out: list[Finding] = []
    kind = str(c.kind)
    # ① 필수 출처 결측 — I/O 없음. Q301이 Q305보다 **먼저**다(V58): brief의 3문③ 코드가
    #    기본 confidence(inferred)에 가려 Q305로 바뀌면 계약이 깨진다.
    if kind in policy.gate.require_quote_kinds:
        missing = [n for n, v in (("source.path", c.provenance and c.provenance.path),
                                  ("source.quote", c.provenance and c.provenance.quote),
                                  ("verified_at", c.verified_at)) if not v]
        if missing:
            out.append(Finding("Q301", Family.Q3, Severity.BLOCK, missing[0],
                f"필수 출처 결측: {', '.join(missing)}",
                "출처 없는 규칙·계획·함정·선호·사실은 넣지 않습니다 (3문 ③)"))
            return out
        if len(c.provenance.quote) < policy.gate.min_quote_chars:
            out.append(Finding("Q301", Family.Q3, Severity.BLOCK, "source.quote",
                f"인용 {len(c.provenance.quote)}자 (최소 {policy.gate.min_quote_chars}자)",
                "인용은 원문에서 **문장 단위**로 복사하세요 — 너무 짧으면 출처가 아니다"))
            return out
    # ② 신뢰도(kind 허용) — I/O 없음
    if kind in policy.gate.verified_kinds and c.confidence != "verified":
        out.append(Finding("Q305", Family.Q3, Severity.BLOCK, "confidence",
            f"{kind}에는 verified만 (현재 {c.confidence})",
            "추론으로 만든 규칙은 세션을 오염시킵니다 — 원문을 확인하고 verified로"))
        return out                      # 이 후보는 출처 검사로 의미가 없다
    # ③ 검증일 — I/O 없음
    if c.verified_at > add_hours(now, policy.gate.future_tolerance_hours):
        out.append(Finding("Q306", Family.Q3, Severity.BLOCK, "verified_at",
            f"검증일 {c.verified_at} > 지금+{policy.gate.future_tolerance_hours}h",
            "--verified-at을 실제 확인 시각으로"))
        return out
    age_days = days_between(c.verified_at, now)
    if age_days > policy.gate.verified_max_age_days:
        out.append(Finding("Q307", Family.Q3, Severity.WARN, "verified_at",
            f"검증일 {age_days}일 전 (상한 {policy.gate.verified_max_age_days}일)",
            f"TTL을 {policy.ttl.stale_cap_days}일로 줄였습니다 — 다시 확인하세요"))
    if c.provenance is None:
        return out
    if not c.provenance.quote:
        return out          # 경로만 준 경우: 읽지도, 출처를 기록하지도 않는다(검증 안 한 출처를 남기지 않는다)
    # ④ 원문 읽기 — 유일한 I/O
    try:
        src = reader(c.provenance.path)          # 봉인·크기·권한
    except StoreError as exc:
        out.append(Finding("Q303", Family.Q3, Severity.BLOCK, "source.path",
                           exc.message, "root 안의 읽을 수 있는 파일 경로를 주세요"))
        return out
    if c.provenance.sha256 and c.provenance.sha256 != src.sha256:
        out.append(Finding("Q304", Family.Q3, Severity.BLOCK, "source.sha256",
            f"선언 {c.provenance.sha256[:12]}… ≠ 실제 {src.sha256[:12]}…",
            "원문이 바뀌었습니다 — 인용을 다시 확인하세요"))
        return out
    if not quote_in_text(src.text, c.provenance.quote):
        out.append(Finding("Q302", Family.Q3, Severity.BLOCK, "source.quote",
            f"인용 {len(c.provenance.quote)}자 중 일치 구간 없음: \"{preview(c.provenance.quote)}\"",
            "원문에서 그대로 복사하세요(공백·대소문자만 달라도 됩니다)"))
    return out
```

- **`quote_in_text(text, quote)`**: 둘 다 `NFC + 개행 통일 + 공백 접기 + casefold` 후 **부분 문자열** 검사. 실패하면 **줄 힌트 창**(`source_line ± 20`줄)에서 한 번 더 검사한다(정규화가 줄 경계를 넘는 경우 구제). 그래도 없으면 `False`.
- **`Q302`는 "일치 구간 수"를 세지 않는다**: 부분 문자열 검사이므로 몇 개가 맞았는지는 의미가 없다. 문구는 `인용 {n}자 중 일치 구간 없음`이고, `--explain`이 `quote_chars`·정규화 형태를 보여 준다(숫자를 지어내지 않는다).
- **`Q303`의 세 하위 사유**: `missing`(파일 없음)·`sealed`(root 밖)·`too_large`(8MiB 초과)·`not_a_file`(디렉터리)·`unreadable`(권한). `detail`에 그대로 쓴다. **봉인 밖은 거부 판정**이지 사용법 오류가 아니다(§2.4).
- **`Q304`는 왜 BLOCK인가**: 선언한 해시가 다르다는 것은 "내가 본 원문"과 "지금 원문"이 다르다는 뜻이다. 인용이 우연히 남아 있어도 **근거 시점이 틀렸다**.
- **`Q305`가 `state`에 적용되는 이유**: 상태는 `inferred`일 수 없다(관찰이거나 없거나). `preference`/`plan`의 `inferred`는 허용하고 `W806`으로 경고한다.
- **`Q305`와 `X406`의 분담**: `Q305`는 **`verified`만 허용하는 kind**(`rule`·`trap`·`state`)를 Q3 가족으로 처리하고, 나머지 금지 조합(`plan`+`unverified`, `preference`+`unverified`, `fact`+`unverified`+L1 이상)은 **`X406`**(구조)이 처리한다. 두 규칙이 같은 조합을 두 번 보고하지 않는다. **`X406`는 `rule`·`trap`·`state`를 건드리지 않는다**(V36 — 건드리면 구조 BLOCK이 Q3를 단축해 `Q305`가 발화하지 못하고 3문③ 코드가 X로 바뀐다).
- **`Q307`의 TTL 상한**: 낡은 출처로 확인한 사실이 90일 살면 안 된다 → `stale_cap_days=14`. `Q307`은 거부가 아니므로 후보는 수용된다.
- **`Q301`의 두 모양**: ① 결측(경로·인용·검증일 중 하나 없음) ② **인용이 너무 짧다**(`gate.min_quote_chars` 8자 미만). 둘 다 "출처가 아니다"이므로 같은 코드다(T-Q3-11).
- **출처를 읽지 않는 경우**: `state`(require_quote_kinds에 없음) + quote 없음 → `Q3` 대부분을 건너뛴다. `verified_at`만 필수다. `state`에 quote를 주면 **검증한다**(주는 이상 맞아야 한다).
- **경로만 주고 인용을 비우면** 원문을 **읽지 않고** `source_id`도 남기지 않는다. 검증하지 않은 파일을 "출처"로 기록하면 `DR705`(sha 없는 출처)와 구별되지 않는 유령 출처가 생긴다.

#### 5.4.5 TTL — `T601`~`T604`

```python
def resolve_ttl(c: Candidate, policy: Policy, findings: list[Finding]) -> int | None:
    kind, layer = str(c.kind), str(c.layer)
    if kind in policy.ttl.none_kinds:
        if c.ttl_days is not None:
            findings.append(Finding("T602", Family.T, Severity.WARN, "ttl_days",
                f"{kind}은 TTL이 없습니다 (요청 {c.ttl_days}일)",
                "규칙·함정·선호는 만료시키지 않습니다"))
        return None
    ttl = c.ttl_days if c.ttl_days is not None else int(policy.ttl.default_days[kind])
    explicit = c.ttl_days is not None            # 명시 TTL만 X405로 거부한다(V37)
    if ttl < 0:
        findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
            f"{kind} TTL {ttl}일 (음수)", "0 이상"))
        return None
    if ttl == 0:
        findings.append(Finding("T601", Family.T, Severity.BLOCK, "ttl_days",
            "TTL 0일 — 넣자마자 만료됩니다", "1일 이상, 상태는 1일"))
        return None
    cap = policy.ttl.max_days.get(f"{kind}_l0" if (kind == "fact" and layer == "L0") else kind)
    if kind == "state" and ttl > int(policy.ttl.max_days["state"]):
        if policy.ttl.clamp_state:
            findings.append(Finding("T603", Family.T, Severity.WARN, "ttl_days",
                f"state TTL {ttl}일 → 1일", "상태는 1일을 넘기지 않습니다"))
            ttl = int(policy.ttl.max_days["state"])
        else:
            findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
                f"state TTL {ttl}일 (상한 1일)", "--ttl-days 1"))
            return None
    elif cap is not None and ttl > int(cap):
        if not explicit:
            ttl = int(cap)              # 기본값은 상한으로 조용히 자른다(fact L0: 90 → 7)
        else:
            findings.append(Finding("X405", Family.X, Severity.BLOCK, "ttl_days",
                f"{kind} TTL {ttl}일 (상한 {cap}일)", f"--ttl-days {cap} 이하"))
            return None
    if c.confidence == "inferred" and kind == "fact":
        inf_cap = int(policy.ttl.inferred_max_days.get("fact", 30))
        if ttl > inf_cap:
            findings.append(Finding("T604", Family.T, Severity.WARN, "ttl_days",
                f"추론 사실 TTL {ttl}일 → {inf_cap}일", "확인하면 verified로 늘릴 수 있습니다"))
            ttl = inf_cap
    if any(f.code == "Q307" for f in findings):
        ttl = min(ttl, int(policy.ttl.stale_cap_days))
    return ttl
```

- **TTL 0을 거부하는 이유**: "지금만 유효"는 `state`의 뜻이고, `state`는 TTL 1일 하한이 있다. 0일은 계산 실수의 신호다.
- **명시값과 기본값을 구분한다**(V37): 사용자가 **명시한** TTL이 상한을 넘으면 `X405`(거부)이고, **기본값**이 상한을 넘으면 상한으로 **자른다**(`fact`의 기본 90일은 `fact_l0` 상한 7일보다 크다 — 잘라서 넣는 것이 "해석 없는 관찰은 일주일"이라는 규칙이다). `state`는 예외로 **명시값도 자른다**(T603 — 상태는 1일이 정의다).
- **`fact_l0` 상한 7일**: 해석 없는 원문 관찰은 곧 쓸모가 없다(L0는 원문 대조용).
- **`plan` 30일**: 계획은 분기 단위로 낡는다. 180일 상한은 "장기 계획"의 최대치다.

#### 5.4.6 중복·대체 (`C501`~`C510`)

```python
def decide_conflict(c: Candidate, key: CandidateKey, nbh: Neighborhood,
                    policy: Policy, *, now: str, allow_coexist: bool = False) -> ConflictResult:
    """행 0 + 1~4단계. 앞 단계가 결정하면 끝난다(§6.6 결정표).
    reject/accept/duplicate/supersede는 ConflictResult 생성 헬퍼다(§5.8).
    원장·파일을 읽지 않는다 — 문맥은 nbh로만 받는다. `now`는 만료 구분에만 쓴다."""
    # 0) 동일 사실 id — live·만료·은퇴 무관(V28)
    if nbh.same_id is not None and c.supersedes != nbh.same_id.id:
        same = nbh.same_id
        state = ("retired" if same.retired
                 else "expired" if (same.expires_at is not None and same.expires_at <= now)
                 else "live")
        hint = {"live": "이미 있는 사실입니다 — 바꾸려면 새 claim으로 대체하세요",
                "expired": "만료된 사실입니다 — 다시 살리려면 새 verified_at으로 넣으세요",
                "retired": "은퇴한 사실입니다 — 새 verified_at + --supersedes <id>로만 되살아납니다"}[state]
        return duplicate("C503", existing=same.id, unchanged=True, hamming=0,
                         detail=f"동일 사실 id {same.id} ({state})", hint=hint)
    # 1) 명시 대체 --supersedes
    if c.supersedes:
        target = nbh.explicit
        if target is None:             return reject("X407", "supersedes", f"대체 대상 {c.supersedes} 없음",
                                                    "history --retired로 id를 확인하세요")
        if target.kind != str(c.kind): return reject("X408", "supersedes", f"대상 {target.kind} ↔ 후보 {c.kind}",
                                                    "kind가 다르면 대체가 아니라 새 사실입니다")
        if target.retired:             return reject("X409", "supersedes", f"대상 {target.id}는 이미 은퇴",
                                                    "살아 있는 사실만 대체할 수 있습니다")
        if c.supersedes == key.fact_id: return reject("X410", "supersedes", f"자기 id {key.fact_id}를 대체",
                                                    "같은 사실이면 대체하지 마세요")
        if target.claim_sha256 == key.claim_sha256 and target.id == key.fact_id:
            return duplicate("C503", existing=target.id, unchanged=True, hamming=0,
                             detail="같은 claim·같은 verified_at(재검증 아님)", hint="이미 확인된 사실입니다")
        reason = "REVERIFIED" if target.claim_sha256 == key.claim_sha256 else "UPDATED"
        return supersede("C502", old=target.id, reason_code=reason)
    # 2) 같은 claim(채널 ①) — exact_claim_check=false면 건너뛴다
    if policy.dedupe.exact_claim_check:
        same_slot = [r for r in nbh.by_claim if r.subject_key == key.subject_key and r.kind == str(c.kind)]
        if same_slot:
            return duplicate("C503", existing=same_slot[0].id, unchanged=True, hamming=0,
                             detail="같은 슬롯에 같은 claim이 살아 있다", hint="이미 있는 사실입니다")
        if nbh.by_claim and policy.dedupe.cross_subject_claim == "duplicate":
            return duplicate("C505", existing=nbh.by_claim[0].id,
                             detail=f"같은 claim이 {nbh.by_claim[0].subject}에 있습니다",
                             hint=f"기존 주어 {nbh.by_claim[0].subject}를 쓰세요")
    # 3) 같은 슬롯
    if nbh.slot:
        if str(c.kind) == "rule" and policy.gate.rule_conflict_mode == "reject":
            return reject("C507", "subject",
                f"규칙 슬롯 {c.subject}에 다른 규칙이 살아 있습니다",
                "규칙을 바꾸려면 --supersedes <id>를 명시하세요 (기본값은 자동 대체 금지)")
        mode = "coexist" if allow_coexist else policy.gate.conflict_mode      # V32
        if mode == "reject":
            return reject("C501", "subject", "같은 슬롯에 다른 사실이 살아 있습니다",
                          "공존을 선택하려면 --allow-coexist --reason \"…\"")
        if mode == "coexist":
            return accept("C508", similar_id=nbh.slot.id, detail="같은 슬롯 공존(--allow-coexist)")
        if c.verified_at <= nbh.slot.verified_at:                 # 낡은 덮어쓰기·동시각 금지
            return reject("C510", "verified_at",
                f"기존 사실 {nbh.slot.verified_at} ≥ 후보 {c.verified_at}",
                "최신 사실을 유지합니다 — 정말 바꾸려면 --supersedes <id>를 명시하세요")
        return supersede("C502", old=nbh.slot.id, reason_code="UPDATED")
    # 4) 근접(해밍) — 짧은 claim은 생략(§6.4)
    short = (len(key.claim_norm) < policy.sim.min_claim_chars
             or key.shingle_count < policy.sim.min_shingles)
    if policy.dedupe.near_check and not short and len(nbh.near):
        for r in nbh.near:
            h = hamming64(key.simhash, int(r.simhash, 16))
            if h > policy.sim.max_hamming:
                continue
            if is_subject_alias(key.subject_key, r.subject_key,
                                min_jaccard=policy.gate.subject_alias_min_jaccard):
                if policy.gate.subject_alias_mode == "supersede":
                    return supersede("C502", old=r.id, reason_code="SUBJECT_ALIAS", hamming=h)
                return accept("C506", similar_id=r.id, hamming=h,
                              detail=f"주어 표류 의심: {r.subject}")
            if jaccard(key.word_tokens, word_tokens(r.claim)) >= policy.sim.min_word_jaccard:
                return duplicate("C504", existing=r.id, hamming=h,
                                 detail=f"표현만 다른 같은 사실: {r.subject}",
                                 hint=f"기존 주어 {r.subject}를 쓰세요")
            return accept("C509", similar_id=r.id, hamming=h)
    return accept("", detail="")
```

- **`policy.dedupe.exact_claim_check=false`**는 채널 ①(같은 claim)을 끈다 — 근접 채널의 동작만 시험할 때 쓴다. 기본은 `true`. **슬롯 채널은 끌 수 없다**(불변식).
- **`allow_coexist`가 `decide_conflict`의 인자**다(V32): `accept`/`admission`이 아니라 여기서 `mode`를 바꾼다. `gate.allow_coexist=false`(기본)면 CLI가 `--allow-coexist`를 **`MI-U004`로 거절**한다(정책이 허용하지 않는 우회).
- **짧은 claim 가드**: `len(claim_norm) < sim.min_claim_chars`(12) 또는 `shingle_count < sim.min_shingles`(4)이면 4단계를 **통째로 생략**한다(§6.4가 약속한 완화).

- **왜 같은 슬롯이 해밍보다 먼저인가**: 슬롯은 **키**이고 근접은 **휴리스틱**이다. 키가 같으면 휴리스틱을 볼 필요가 없다.
- **`C503`이 `unchanged=True`인 이유**: 사실 id가 같다는 것은 **같은 사실**이라는 뜻이다. 배치를 다시 넣는 정상 경로이므로 `recorded=false`에 가깝게 다룬다(원장에는 `mem_rejected` 1행만).
- **`C505`(다른 주어, 같은 claim)**: 새 행을 만들지 **않는다**. 같은 지식이 두 슬롯에 있으면 `bridge-mem`이 두 번 렌더해 컨텍스트를 낭비한다. 힌트: "기존 주어 `X`를 쓰세요".
- **`C507`이 BLOCK인 이유**(V06): 규칙을 자동으로 밀어내면 **게이트가 지켜야 할 것을 게이트가 지운다**. `--supersedes`를 요구하면 호출자가 "무슨 규칙을 지우는지" 한 번 보게 된다.
- **`C506`(주어 표류)**: `deploy.rule.force-push` vs `deploy.rules.force-push` — 마디 토큰 Jaccard `2/4 = 0.5` ≥ 0.5 → 표류. 기본 `warn`은 **수용 + 경고**(두 행이 공존), `supersede`는 **옛 행 은퇴**. 기본을 `warn`으로 둔 이유: 잘못 합치면 서로 다른 두 사실이 하나가 된다(되돌릴 수 없다).
- **`C509`(근접 충돌)**: 해밍은 낮은데 어절 Jaccard가 낮은 경우(어순만 다름). 수용하되 경고.

#### 5.4.7 우회(waiver)의 규칙

| 우회 | 내리는 코드 | 최저 심각도 | 조건 |
|---|---|---|---|
| `--allow-re-readable` | `Q101`/`Q102` → `Q103` | `WARN` | `--reason` 40자 이상 |
| `--allow-coexist` | `C501` → `C508` (유효 mode=coexist) | `WARN` | `gate.allow_coexist=true` + `--reason` 40자 이상 |
| `--strict` | (없음) | — | 판정 불변, exit만 20 |

- **`Q3xx`·`X4xx`·`I9xx`는 우회 불가**(§5.2-6). 출처 없는 규칙을 사유로 통과시키면 이 도구는 장식이 된다.
- 우회는 **`waivers_json`과 감사 이벤트**에 남고, `history --decision ACCEPT --json`이 보여 준다. "사유 3번 반복"은 그 자체가 신호다(규칙이 너무 빡빡하다는).

### 5.5 재조회 가능 주어 분류표 (정본 어휘)

| 분류 | 어휘(토큰) | 왜 재조회 가능한가 |
|---|---|---|
| 일정 | `calendar`·`schedule`·`event`·`today` | 캘린더 API가 매 턴 답한다 |
| 택배 | `parcel`·`delivery`·`tracking` | 운송장 조회가 답한다 |
| 메일 | `inbox`·`unread`·`mail_count` | 메일 API가 센다 |
| 날씨·대기 | `weather`·`forecast`·`airq` | 날씨 API |
| 시세 | `price`·`stock`·`quote` | 시세·상품 페이지 |
| 코드 상태 | `ci`·`build`·`pr`·`branch` | `gh`·CI API |
| 기기 | `battery`·`steps`·`location`·`now` | 기기 센서 |

- **어휘는 `data/re-readable.txt`가 정본**이고, 부록 C.1에 전문이 있다. 한 줄에 하나, `#` 주석.
- **확장은 정책으로**: `--set gate.re_readable_subjects=[...]`(리스트는 교체 — §3.7).
- **어휘에 없는 상태는 수용된다.** 이것이 정밀도 우선의 의미다: 재조회 도구가 없다면 그 상태는 기억이어야 한다.

### 5.6 출처 검증 절차 (정확한 순서)

```
1. kind가 require_quote_kinds에 있는가? 아니면 3을 건너뛴다
2. path·quote·verified_at이 모두 있는가? + quote ≥ min_quote_chars?   없으면 Q301
3. verified_at ≤ now + 24h 인가?                  아니면 Q306
4. verified_at 나이 ≤ 365일인가?                  아니면 Q307(WARN, TTL 14일 상한)
5. path를 봉인 해석(root 상대, 링크/정션/UNC 거부) → 실패 Q303
6. 파일을 읽는다(≤8MiB, UTF-8; cp949는 --allow-cp949) → 실패 Q303
7. sha256을 계산한다. 선언값이 있으면 비교         불일치 Q304
8. quote를 정규화해 부분 문자열 검사              없으면 Q302
9. 통과 → Provenance 확정(source_id·**검증된 실제** sha256·line_count)
```

- **원장에 남는 해시는 언제나 검증된 값**이다(V49): 후보가 선언한 `source.sha256`은 **검증 입력**이고, `mem_candidates.source_sha256`·`mem_accepted.source_sha256`·`mem_sources.sha256`에는 `read_source`가 계산한 값만 들어간다. 그래야 `Q304`로 거부된 후보도 FK가 깨지지 않고 거부 기록을 남길 수 있다. 선언값은 `raw_json`·`findings_json.detail`에만 남는다.
- **Q303(못 읽음)은 출처를 기록하지 않는다**: 읽지 못한 파일의 `source_id`는 NULL이다. Q302/Q304는 **읽었으므로** 실제 해시로 `mem_sources`에 기록하고 후보가 그 행을 가리킨다.

- **`line`은 힌트일 뿐**이다. 줄 번호가 틀려도 인용이 원문 어딘가에 있으면 통과하고, `source_line`은 **선언값을 그대로** 저장한다(감사용). `--explain`이 "선언 L412, 실제 L418"을 보여 준다.
- **`--allow-cp949`**: 한국 Windows에서 저장된 로그. 켜면 경고 `cp949_fallback`을 남긴다. 기본은 `MI-V002`가 아니라 **Q303**(읽을 수 없음)이다 — 인코딩 때문에 기억을 잃지 않도록 **먼저 UTF-8, 실패 시 cp949 시도**는 하지 않는다(추측 디코딩은 조용한 오염을 만든다).

### 5.7 TECH_COMBO 규칙 → 이 문서 매핑

| TECH_COMBO §3.3 | 이 문서 | 비고 |
|---|---|---|
| Q1 `re-readable` → 거부(허용 목록: 캘린더·택배·inbox 수) | `Q101`/`Q102`/`Q103` | 허용 목록을 **어휘 파일**로 확장, 선언 필드 추가 |
| Q2 `derived`가 아니면 L0 원문으로만 허용 | `Q201`/`Q202`/`Q203` | 포함률 임계로 결정론화 |
| Q3 `source_path + source_quote + verified_at` 필수, 없으면 `NO_PROVENANCE` | `Q301`~`Q307` | **인용 실재 검증**(Q302)·해시 검증(Q304)·미래 시각(Q306) 추가 |
| FTS5 BM25 후보 5개 → 5-gram SimHash, 해밍 ≤ 3이면 중복(같은 subject·kind면 supersede) | §6.5·§6.6 | 후보 5 → `neighbors_k=20`, 해밍은 **주어가 다를 때만** 결정적 역할 |
| `rule/plan/trap/preference`는 L2~L3·TTL 없음 | `layers.allowed`·`ttl.none_kinds` | `plan`은 TTL 30일(계획은 낡는다) |
| `fact`(요금·버전·API·일정)는 짧은 TTL | `ttl.default_days.fact=90` | 90일은 "짧다"고 부르기 어렵다 — 14일이 필요한 사실은 `--ttl-days 14` |
| `state`는 TTL 1일 이하 + L0 | `T603`·`X403` | TTL 상한 강제 |
| `source_sha256` 변경 시 `stale` 표시 | `DR701`~`DR705` | 인용 소실(DR702)을 **추가** — 해시만으로는 "무엇이 문제인지" 모른다 |
| 쓰기 SSOT 하나, 읽기용 뷰는 마크다운 렌더로 `bridge-mem add` 배치 JSON | `export-bridge` | 렌더는 `bridge-mem` 몫(D1) |
| 고아(링크 없는 사실) 세기 | **범위 밖** | `subject` 계층이 링크를 대신한다(§15.2) |

### 5.8 `gate.py` 시그니처 요약 (입출력·예외)

```python
# ---------- 입력 파싱 ----------
def validate_keys(obj: Mapping[str, Any], *, line: int | None = None) -> None:
    """허용 키 집합 검사. 모르는 키는 InputError('MI-V003', hint=허용 키 목록).
    키 이름의 **가까운 철자**를 제안하지 않는다(추측 금지) — 목록만 준다."""

def parse_candidate(obj: Mapping[str, Any], *, seq: int, now: str,
                    policy: Policy) -> Candidate:
    """dict → Candidate. 기본값 적용(layer·confidence·verified_at·ttl_days — confidence 기본은
    §3.1의 3규칙: state→verified, 출처 있음→verified, 그 외→inferred),
    claim/subject 정규화(normalize_claim/normalize_subject), 태그 검증(위반은 버리고
    Findings에 X411을 남길 수 있도록 `Candidate.tags`만 유효값).
    Raises: InputError(MI-V003/V004/V005/V009)."""

def parse_batch(raw: str, *, form: str, now: str,
                policy: Policy) -> tuple[tuple[Candidate, ...], str]:
    """JSON(객체 1건) 또는 JSONL(여러 줄) → 후보 목록 + content_sha256.
    빈 입력은 InputError(MI-V008). 줄 번호를 오류에 넣는다.
    Raises: InputError(MI-V006/V008). InputError(MI-V002)는 호출자가 상한 검사에서."""


# ---------- 정책 ----------
def load_policy(*, path: Path | None, root: Path, set_items: Sequence[str] = ()) -> Policy
def validate_policy(data: Mapping[str, Any], *, source: str) -> Policy
def policy_hash(data: Mapping[str, Any]) -> str
def parse_yaml_subset(text: str, *, source: str) -> dict[str, Any]
def coerce_scalar(text: str) -> Any


# ---------- 판정 ----------
@dataclass(frozen=True, slots=True)
class ConflictResult:
    decision: Decision
    code: str                     # "" | "C501" | "C502" | "C503" …
    detail: str
    hint: str
    existing_id: str | None = None
    similar_id: str | None = None
    supersedes_id: str | None = None
    hamming: int | None = None
    unchanged: bool = False
    severity: Severity | None = None   # None이면 카탈로그 심각도

def evaluate(candidates: Sequence[Candidate], *, policy: Policy, now: str,
             neighborhood_fn: Callable[[CandidateKey, str], Neighborhood],
             reader: Callable[[str], SourceText],
             strict: bool = False, allow_re_readable: bool = False,
             allow_coexist: bool = False, reason: str = "",
             batch_id: str = "", form: str = "jsonl",
             elapsed_ms: int = 0) -> BatchReport:
    """후보 전체를 판정한다. **DB를 모른다**(neighborhood_fn·reader가 주입된다).
    후보마다: make_key → check_structure → check_q1 → check_q2 → check_q3
              → resolve_ttl → (BLOCK 없으면) decide_conflict → build_verdict.
    """

def admission(c: Candidate, key: CandidateKey, *, policy: Policy, now: str,
              reader: Callable[[str], SourceText], allow_re_readable: bool = False,
              reason: str = "") -> list[Finding]:
    """3문 전체(구조 제외). Q1 → Q2 → Q3 순서. BLOCK이 나와도 **같은 질문 안의
    검사는 끝까지** 한다(§2.1-3). `--allow-coexist`는 여기가 아니라 `decide_conflict`가
    받는다(중복·대체 단계다 — V32)."""

def check_structure(c: Candidate, policy: Policy) -> list[Finding]
def check_q1(c: Candidate, policy: Policy, *, allow: bool, reason: str) -> list[Finding]
def check_q2(c: Candidate, key: CandidateKey, policy: Policy) -> list[Finding]
def check_q3(c: Candidate, policy: Policy, *, now: str,
             reader: Callable[[str], SourceText]) -> list[Finding]
def resolve_ttl(c: Candidate, policy: Policy, findings: list[Finding]) -> int | None
def decide_conflict(c: Candidate, key: CandidateKey, nbh: Neighborhood,
                    policy: Policy, *, now: str, allow_coexist: bool = False) -> ConflictResult
def severity_of(findings: Sequence[Finding], decision: Decision, policy: Policy) -> Severity
def build_verdict(c: Candidate, key: CandidateKey, findings: Sequence[Finding],
                  conflict: ConflictResult | None, *, now: str,
                  policy: Policy) -> Verdict
def downgrade(f: Finding, allow: bool, reason: str, code: str) -> Finding
def reject(code: str, field: str, detail: str, hint: str) -> ConflictResult
def accept(code: str = "", *, detail: str = "", hint: str = "",
           similar_id: str | None = None, hamming: int | None = None) -> ConflictResult
def duplicate(code: str, *, existing: str, hamming: int | None = None,
              detail: str = "", hint: str = "", unchanged: bool = False) -> ConflictResult
def supersede(code: str, *, old: str, reason_code: str, hamming: int | None = None,
              detail: str = "", hint: str = "") -> ConflictResult
def cap_ttl(c: Candidate, ttl: int | None, limit: int) -> int | None
```

- **`evaluate`는 순수**하다: 같은 후보·정책·`now`·`Neighborhood`·`reader`면 같은 `BatchReport`. `elapsed_ms`만 호출자가 준다(테스트는 0).
- **`evaluate`의 `allow_coexist`는 `decide_conflict(..., allow_coexist=…)`로 그대로 내려간다.** 정책 `gate.allow_coexist=false`(기본)인데 CLI가 `--allow-coexist`를 받으면 **`evaluate` 전에 `MI-U004`** 로 끝난다(정책이 금지한 우회).
- **`decide_conflict`는 `ConflictResult`만 돌려준다**(Verdict가 아니다). TTL·층·findings와 합치는 것은 `build_verdict`의 일이다 — 결정과 조립을 섞으면 테스트가 어려워진다.
- **`reader`가 예외를 던지면** `check_q3`가 `Q303` finding으로 바꾼다. `evaluate` 밖으로 `StoreError`가 새지 않는다(후보 하나의 출처 문제로 배치 전체가 죽으면 안 된다).
- **`downgrade`는 코드를 바꾼다**: `Q101`→`Q103`, `C501`→`C508`. 원래 코드는 `detail` 앞에 남긴다.

**배치 내 가시성(overlay) — 구현자가 반드시 지켜야 하는 것**

`evaluate`는 후보를 **입력 순서대로** 판정한다. 같은 배치의 앞 후보가 수용되면 그 사실은 **아직 DB에 없다**(쓰기는 마지막 한 트랜잭션). 그래서 `evaluate`는 메모리에 **overlay**를 유지한다:

```python
overlay_slot:  dict[tuple[str, str], NeighborRow]        # (subject_key, kind) → 마지막 수용
overlay_claim: dict[str, list[NeighborRow]]              # claim_sha256 → 수용들
overlay_id:    dict[str, NeighborRow]                    # id → 수용(대체 대상 조회)
```

- `neighborhood_fn`의 결과와 overlay를 **합친 뒤** `decide_conflict`에 넘긴다. 합치는 규칙:
  0. **`same_id`는 `overlay_id[key.fact_id]`가 있으면 그것**이다. 같은 배치 안 중복(T-DUP-18)은 DB에 아직 없으므로 이 규칙이 없으면 같은 사실이 두 번 수용된다(두 번째 INSERT가 PK 충돌).
  1. overlay의 슬롯 행이 DB의 슬롯 행보다 **항상 최신**이다(같은 배치 안에서 방금 들어왔다).
  2. overlay의 `claim_sha256` 일치는 `by_claim` 앞에 붙인다.
  3. `near`는 DB 결과만 쓴다(같은 배치 안의 SimHash 근접은 `by_claim`·`slot`이 먼저 잡는다 — 배치가 1,000건일 때 O(n²) 해밍을 피한다).
  4. `nbh.slot`·`by_claim`에서 **이미 overlay로 대체된 행은 제외**한다(그 행은 이 배치 안에서 은퇴했다).
- **`--supersedes`가 같은 배치의 후보를 가리킬 수 있다**: 그 후보가 `ACCEPT`/`SUPERSEDE`면 `overlay_id`에서 찾아 유효(`X407` 아님). 그 후보가 `REJECT`/`DUPLICATE`면 `X407`이고 `detail`에 **"배치 N번 후보가 거부되어 대상이 없습니다"** 를 쓴다.
- **쓰기 순서가 이 규칙을 만족해야 한다**: `record_batch`는 후보 순서대로 `mem_accepted`를 넣고, **모든 사실 INSERT 뒤에** `mem_supersedes`를 넣는다(같은 배치 안 대체의 FK 순서).
- **테스트**: `T-DUP-24`(한 배치 3건 같은 슬롯 → 1 수용 + 2 대체), `T-DUP-25`(같은 배치 대상 `--supersedes`), `T-DUP-26`(거부된 후보를 가리키는 `--supersedes` → `X407`), `T-DUP-18`(같은 배치 같은 후보 2건 → 행 0).

---

## 6. SimHash·중복 (`simhash.py`)

### 6.1 정규화 3종 (정확한 규칙)

```python
def normalize_claim(text: str) -> str:
    """claim 정본. 저장·해시·표시가 모두 이 값을 쓴다.

    1. unicodedata.normalize("NFKC", text)          # 전각→반각, 합성형 통일
    2. 개행 통일: \r\n → \n, \r → \n                # (X401이 개행을 먼저 거부한다)
    3. 공백 접기: [ \t\u00a0\u2007\u202f]+ → " "
    4. 앞뒤 공백 제거
    5. **끝 문장부호 1개** 제거(. ! 。) — "확인함." == "확인함"
    6. 연속 공백 재정리
    """


def normalize_subject(text: str) -> str:
    """표시·저장용 주어: NFKC → 앞뒤 공백 제거 → casefold.
    내부 공백은 **제거하지 않는다**(X404가 거부한다)."""


def subject_key(text: str) -> str:
    """슬롯 키: normalize_subject + 모든 공백 제거.
    `Deploy.Rule` == `deploy . rule` == `DEPLOY.RULE` (X404가 공백을 먼저 거부하지만,
    키 계산은 관대하게 — 두 번째 방어선)."""


def normalize_for_sim(text: str) -> str:
    """시그니처·인용 대조용: NFKC → casefold → **문자·숫자만 남긴다**.
    `str.isalnum()`이 True인 문자만(한글 음절·자모, 영숫자).
    공백·구두점·기호를 지우므로 "force-push"와 "force push"가 같아진다."""
```

- **`normalize_claim`이 끝 문장부호를 지우는 이유**: 저장 문장이 `"확인함."`과 `"확인함"`으로 갈리면 `claim_sha256`이 달라져 같은 사실이 두 번 들어간다.
- **`normalize_for_sim`이 `isalnum()`인 이유**: 한국어에서 `\w`는 밑줄을 포함하고, `re`의 유니코드 클래스는 빌드마다 미세하게 다를 수 있다. `str.isalnum()`은 파이썬 유니코드 데이터베이스만 따르므로 **플랫폼 독립**이다.
- **하지 않는 것**: 형태소 분석·불용어 제거·어간 추출. 결정성과 이식성을 위해 **문자 수준**만 쓴다(§15.1-2).

### 6.2 shingle 생성 (한글·영문 혼합)

```python
def shingles(text: str, n: int = 5) -> frozenset[str]:
    """normalize_for_sim 텍스트의 **문자 n-gram 집합**.
    len(s) < n 이면 {s}(1개) — 빈 집합이 아니라 텍스트 자체를 shingle로 둔다
    (짧은 claim도 최소한 자기 자신과는 1.0 일치)."""

def shingle_counts(text: str, n: int = 5) -> dict[str, int]:
    """빈도 포함(가중치용). 겹치는 n-gram을 모두 센다(슬라이딩 윈도)."""
```

- **왜 문자 5-gram인가**: 한국어는 **음절이 문자**다. `"배포 전에 테스트한다"` → `배포전에테 / 포전에테스 / 전에테스트 / 에테스트한 / 테스트한다` — 조사·어미 변화에 강하고, 띄어쓰기에 흔들리지 않는다.
- **왜 어절(단어) n-gram이 아닌가**: 짧은 claim(10~20음절)에서 어절 5-gram은 shingle이 0~2개로 붕괴해 해밍이 의미를 잃는다. 어절은 **`word_tokens`(Jaccard)** 로 따로 쓴다(2채널).
- **공백을 지우는 이유**: `"force push"`와 `"forcepush"`를 같은 것으로 본다. `"not now"`와 `"notnow"`도 같아지지만, 그 구분은 `word_tokens`가 한다.
- **`n=5` 고정**(정책 `sim.shingle`). 3으로 낮추면 한국어 짧은 claim의 겹침이 늘지만 오탐도 는다(§15.3).

### 6.3 64bit SimHash (결정적 해시)

```python
def _shingle_hash(s: str) -> int:
    """**파이썬 내장 hash()를 쓰지 않는다** — PYTHONHASHSEED에 따라 프로세스마다 달라진다.
    blake2b(digest_size=8)의 앞 8바이트를 big-endian 정수로."""
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")

def simhash64(text: str, *, n: int = 5) -> int:
    counts = shingle_counts(text, n)
    if not counts:
        return 0
    vector = [0] * 64
    for sh, w in counts.items():
        h = _shingle_hash(sh)
        for bit in range(64):
            if (h >> bit) & 1:
                vector[bit] += w
            else:
                vector[bit] -= w
    out = 0
    for bit in range(64):
        if vector[bit] > 0:
            out |= 1 << bit
        # == 0 은 0으로 둔다(결정적: 동점은 0)
    return out
```

- **가중치는 빈도**(`w = count`). IDF를 쓰지 않는다 — 코퍼스가 없고, 코퍼스가 생기면 "같은 입력이 다른 해시"가 되어 과거 판정과 비교할 수 없다.
- **동점(0)은 0으로**: 결정적 규칙이 없으면 구현마다 결과가 갈린다. `> 0`만 1.
- **`text`는 반드시 `normalize_for_sim`을 통과한 값**을 넣는다(V25). `simhash64`는 방어적으로 한 번 더 정규화하지 **않는다**(호출 계약으로 고정 — 정규화는 `make_key`가 한 번만 한다).

### 6.4 해밍 거리와 임계

```python
def hamming64(a: int, b: int) -> int:
    return ((a ^ b) & 0xFFFFFFFFFFFFFFFF).bit_count()   # 3.10+: int.bit_count()
```

- **임계 `sim.max_hamming=3`**: 64bit에서 표준적인 근접 중복 임계(Charikar). 무작위 두 해시의 해밍은 평균 32이고, `P(h ≤ 3) = Σ_{k=0..3} C(64,k) / 2^64 ≈ 6.9e-15` — **무관한 쌍이 우연히 걸릴 확률은 사실상 0**이다.
- **반대 위험(미탐)이 더 크다**: 20음절 claim은 shingle이 16개뿐이라, 4음절이 바뀌면 최대 8 shingle이 바뀌고 해밍이 10을 넘기도 한다. 그래서:
  1. **같은 슬롯은 해밍을 보지 않는다**(키로 판정).
  2. **다른 주어**는 해밍 ≤ 3 **그리고** 어절 Jaccard 검사(§6.6)로 2차 확인한다.
  3. 짧은 claim은 근접 판정을 **생략**한다(`sim.min_claim_chars=12`, `sim.min_shingles=4`).
- **해밍의 역할을 좁힌 이유**(§0.6-8): "해밍 ≤ 3이면 중복"이라는 단일 규칙은 같은 슬롯(키가 같음)에서 이미 참이고, 다른 슬롯에서는 **오탐이 더 비싸다**(서로 다른 사실이 하나로 합쳐진다).

### 6.5 후보 검색 — 4채널 (SQL 전문)

```python
def neighborhood(con, key, *, subject, kind, now, policy) -> Neighborhood:
    # 채널 ⓪ 동일 id: PK 조회(live·만료·은퇴 무관) — 행 0(V28)
    new_id = key.fact_id                # = fact_id(c, key) — make_key가 한 번만 계산한다
    same_id = con.execute("""
        SELECT id, subject, subject_key, kind, layer, claim, claim_sha256, simhash,
               verified_at, expires_at, source_id,
               EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id) AS retired
        FROM mem_accepted a WHERE a.id = ?
    """, (new_id,)).fetchone()

    # 채널 ② 슬롯: 인덱스 (subject_key, kind)
    slot = con.execute("""
        SELECT id, subject, subject_key, kind, layer, claim, claim_sha256,
               simhash, verified_at, expires_at, source_id
        FROM mem_accepted a
        WHERE a.subject_key = ? AND a.kind = ?
          AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
          AND (a.expires_at IS NULL OR a.expires_at > ?)
        ORDER BY a.verified_at DESC, a.id ASC
        LIMIT 1
    """, (key.subject_key, kind, now)).fetchone()

    live_count = con.execute("""
        SELECT COUNT(*) FROM mem_accepted a
        WHERE a.subject_key = ? AND a.kind = ?
          AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
          AND (a.expires_at IS NULL OR a.expires_at > ?)
    """, (key.subject_key, kind, now)).fetchone()[0]

    # 채널 ① 같은 claim: 인덱스 (claim_sha256)
    by_claim = con.execute("""
        SELECT … FROM mem_accepted a
        WHERE a.claim_sha256 = ?
          AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
          AND (a.expires_at IS NULL OR a.expires_at > ?)
        ORDER BY a.verified_at DESC, a.id ASC
        LIMIT 5
    """, (key.claim_sha256, now)).fetchall()

    # 채널 ③ 근접: FTS5 BM25
    q = build_match_query(subject + " " + key.claim_norm, max_tokens=16)
    near = ()
    if q:
        near = con.execute("""
            SELECT a.id, a.subject, a.subject_key, a.kind, a.layer, a.claim,
                   a.claim_sha256, a.simhash, a.verified_at, a.expires_at, a.source_id,
                   bm25(mem_fts) AS score
            FROM mem_fts
            JOIN mem_accepted a ON a.rowid = mem_fts.rowid
            WHERE mem_fts MATCH ?
              AND NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
              AND (a.expires_at IS NULL OR a.expires_at > ?)
            ORDER BY score, a.verified_at DESC, a.id ASC
            LIMIT ?
        """, (q, now, policy.sim.neighbors_k)).fetchall()
    return Neighborhood(same_id=…, slot=…, by_claim=…, near=…, explicit=…, live_count=live_count)
```

- **`explicit` 조회**(`--supersedes <id>`, §4.4 `get_fact`)도 같은 방식으로 `retired`를 함께 읽는다. 그 쿼리에서 **live·만료·은퇴를 구분**해 X409(은퇴)와 C510(만료 여부 무관, verified_at 비교)을 정확히 가른다.
- **`same_id`는 `now`를 받지 않는다** — 만료·은퇴 여부는 판정에서 `detail`로만 쓰고, 채널의 존재 자체는 시간과 무관하다.

- **`bm25()`는 음수가 좋음**이므로 `ORDER BY score`가 **오름차순**이다(`bridge-mem`과 같은 규칙). 동점 tie-breaker를 반드시 붙인다.
- **채널 순서**: ⓪ 동일 id(가장 강한 신호) → ① 같은 claim → ② 슬롯(키) → ③ 근접(휴리스틱). 네 채널은 **동시에** 읽되, 판정은 이 순서로 본다(§6.6).
- **FTS가 0건이면 근접 채널만 비어 있다** — 판정은 계속된다(`near=()`).
- **슬롯 채널은 FTS와 무관**하다. FTS가 깨져도 "같은 슬롯에 다른 사실"은 잡힌다(핵심 안전망).

**한글·영문 혼합 토큰화 — FTS5의 한계와 완화(정직하게)**

| 층 | 토큰화 | 예 | 한계 |
|---|---|---|---|
| 시그니처(`normalize_for_sim`) | **문자 단위**(`str.isalnum()`만 남김) | `pytest -q는 3분` → `pytestq는3분` | 공백·기호 정보가 사라진다(의도) |
| 어절(`word_tokens`) | 공백·기호로 분리, 2자 이상 | `{"pytest","3분"}` (+`-q는`→`q는`) | 한국어 어절은 조사가 붙은 채로 남는다 |
| FTS5(`unicode61`) | **공백·구두점 경계**로 분리, 한글은 통짜 토큰 | `배포전에테스트한다` = **한 토큰** | **한국어 복합어에서 재현율이 낮다** |

- **FTS5는 한국어를 형태소로 쪼개지 않는다.** `unicode61`은 한글 음절을 `alnum`으로 보고 **공백에서만** 끊는다. 그래서 인덱스 토큰은 `"배포전에테스트한다"`이고, 질의 토큰 `"테스트"`는 **매치되지 않는다**(prefix `"테스"*`도 토큰 시작만 본다).
- **영향 범위를 좁혀 두었다**: FTS는 **채널 ③(주어가 다른 근접 중복)** 에만 쓰인다. 채널 ①(claim 해시)·②(슬롯 키)는 **FTS를 쓰지 않으므로** 한국어에서도 정확하다. 즉 한글 FTS의 약점은 **가장 덜 중요한 채널**에만 작용한다.
- **완화 3가지**: ① 질의에 **주어 토큰**(대부분 ASCII: `deploy`, `rule`)을 함께 넣는다 — 주어가 영어면 FTS가 잘 잡는다 ② `prefix='2 3'`로 짧은 한글 토큰의 접두 매치를 돕는다 ③ 캘리브레이션에서 재현율이 낮으면 `sim.algo="char_syllable"`(음절 bigram을 별도 열로 색인하는 후속안)을 검토한다.
- **`history --match`의 한국어 검색도 같은 한계**를 갖는다. **읽기 검색은 `bridge-mem`이 정본**이고(그쪽은 FTS 0건이면 LIKE 폴백이 있다), 이 도구의 `--match`는 운영 점검용이다.

### 6.6 판정 결정표 (정확한 표 15행 — 구현자가 이 표를 코드로 옮긴다)

> **행 번호가 곧 평가 순서**다. 0 → 1·2·3 → 4~14 순으로 보고, 해당 행에 걸리면 끝난다. 단 **행 0은 `--supersedes`가 같은 id를 가리키는 경우만 비켜 준다**(그때는 행 1의 X410이 더 정확한 사유다).

| # | 명시 `--supersedes` | 같은 claim? | 같은 슬롯? | 해밍 ≤ 3? | 어절 Jaccard ≥ 0.5? | 주어 표류? | decision | 코드 |
|---|---|---|---|---|---|---|---|---|
| 0 | — (**동일 id**) | — | — | — | — | — | `DUPLICATE`(unchanged) | `C503` |
| 1 | ✔ (대상 유효) | yes | — | — | — | — | `SUPERSEDE`(REVERIFIED) | `C502` |
| 2 | ✔ (대상 유효) | no | — | — | — | — | `SUPERSEDE`(UPDATED) | `C502` |
| 3 | ✔ (대상 무효) | — | — | — | — | — | `REJECT` | `X407`~`X410` |
| 4 | ✘ | yes | same | — | — | — | `DUPLICATE`(unchanged) | `C503` |
| 5 | ✘ | yes | different | — | — | — | `DUPLICATE` | `C505` |
| 6 | ✘ | no | same (rule) | — | — | — | `REJECT` | `C507` |
| 7 | ✘ | no | same (`reject` 모드) | — | — | — | `REJECT` | `C501` |
| 8 | ✘ | no | same (`coexist`/`--allow-coexist`) | — | — | — | `ACCEPT` | `C508` |
| 9 | ✘ | no | same (기본) | — | — | — | `SUPERSEDE`(UPDATED) if `verified_at > slot.verified_at` else `REJECT` | `C502` / `C510` |
| 10 | ✘ | no | none | ✔ | ✔ | — | `DUPLICATE` | `C504` |
| 11 | ✘ | no | none | ✔ | ✘ | ✔ (`warn` 모드) | `ACCEPT` | `C506` |
| 12 | ✘ | no | none | ✔ | ✘ | ✔ (`supersede` 모드) | `SUPERSEDE`(SUBJECT_ALIAS) | `C502` |
| 13 | ✘ | no | none | ✔ | ✘ | ✘ | `ACCEPT` | `C509` |
| 14 | ✘ | no | none | ✘ | — | — | `ACCEPT` | (없음) |

- **행 0이 필요한 이유**(V28): 사실 id는 `subject·kind·claim·verified_at`의 해시이므로 "같은 id"는 **같은 사실·같은 검증일**이다. 그 행이 **은퇴·만료됐어도** 원장에 있으므로, 이 채널이 없으면 INSERT가 PK 충돌(`MI-L009`, 21)로 죽는다. 행 0은 `detail`로 상태를 구분한다: `live`(그대로 중복) / `expired`(만료 — 살리려면 새 `verified_at`) / `retired`(은퇴 — 살리려면 새 `verified_at` + `--supersedes`).
- **행 0 이후의 채널은 모두 live만 본다**(만료·은퇴 행은 "지금 살아 있는 사실"이 아니므로 대체 대상이 아니다). 그래서 만료 행과 **같은 claim·새 verified_at** 은 행 0을 비껴 가고 행 14로 `ACCEPT`된다(새 행, edge 없음 — §2.3).
- **행 1이 `X410`을 따로 두는 이유**: `--supersedes`에 자기 id를 적은 것은 호출자의 실수이므로, "이미 있다(unchanged)"보다 "자기를 대체하려 했다"가 더 정확한 힌트다.
- **행 4가 "같은 슬롯" 조건을 갖는 이유**: 같은 claim이 다른 슬롯에 있으면 행 5다(둘 다 `DUPLICATE`지만 코드·힌트가 다르다).
- **행 10이 `DUPLICATE`인 이유**: 주어가 달라도 **어절 절반 이상이 같고** 해밍까지 3 이하이면 같은 지식이 두 번 들어오는 것이다. 힌트는 "기존 주어를 쓰세요".
- **행 11/12의 차이는 정책 하나**(`gate.subject_alias_mode`)다. 기본은 `warn`(수용 + 공존).
- **행 14**: 아무 신호도 없으면 수용. **이것이 대부분의 정상 경로**다.
- **`C510`(낡은 덮어쓰기)**: 같은 슬롯에 이미 **더 최신** `verified_at`인 사실이 있으면 자동 대체하지 않는다. **같은 시각에 검증된 다른 claim**도 모순을 결정할 근거가 없으므로 `C510`이다(호출자가 `--supersedes`로 명시해야 한다). 명시적 `--supersedes`는 이 검사를 **건너뛴다**(호출자의 명시적 의도 — 과거 사실의 **정정**은 `verified_at`이 거꾸로 가는 정당한 경우다).
- **행 6과 C510의 충돌은 존재하지 않는다**: 규칙(`rule`)은 행 6(`C507`)에서 먼저 멈추므로 `C510`을 볼 일이 없다. 반대로 `rule_conflict_mode="supersede"`로 정책을 바꾸면 행 6이 사라지고 행 9가 적용되어 `C510`이 **살아난다**(그 조합을 허용하는 정책은 `doctor D11`이 "기본과 다름"으로 경고한다).
- **행 10~13의 전제**: `sim.min_claim_chars`·`sim.min_shingles`를 넘지 못하는 짧은 claim은 행 10~13을 **생략**하고 바로 행 14로 간다(짧은 문장의 해밍은 신뢰할 수 없다 — §6.4).

### 6.7 수치 예시와 한계 (정직한 분석)

| 입력 A | 입력 B | shingle ∩/∪ | 해밍 | 어절 Jaccard | 판정 |
|---|---|---|---|---|---|
| `force push는 main 브랜치에 금지한다` | `force push는 main 브랜치에 금지한다` | 완전 일치 | 0 | 1.0 | `C503`(동일) |
| `force push는 main 브랜치에 금지한다` | `force push는 main 브랜치에 금지` | 0.9 | 2~4 | 0.75 | `C502`(같은 슬롯이면) / `C504`(다른 슬롯이면) |
| `force push는 main 브랜치에 금지한다` | `rebase는 main 브랜치에 금지한다` | 0.6 | 12~20 | 0.5 | `ACCEPT` (다른 규칙) |
| `배포 전에 테스트를 돌린다` | `배포 전 테스트 실행` | 0.4 | 8~14 | 0.4 | `ACCEPT` |
| `pytest -q는 3분 걸린다` | `pytest -q는 4분 걸린다` | 0.85 | 3~6 | 0.8 | 해밍에 따라 `C504` 또는 `ACCEPT` |

- **마지막 행이 이 도구의 약점이다**: 숫자 하나가 다른 문장은 **의미가 반대**인데 시그니처가 가깝다. 그래서 `C504`는 **거부가 아니라 비채택(WARN)** 이고, 같은 슬롯이면 `C502`(대체)가 먼저 걸린다 — 숫자가 다른 새 사실은 **대체**되어야 맞다.
- **미탐을 인정한다**: 어절 Jaccard 0.5 미만이면 다른 사실로 본다. "표현만 다른" 수준을 넘어선 바꿔쓰기는 잡지 못한다. 이 도구는 **의미 중복을 잡는다고 주장하지 않는다**(§15.1-1).
- **해밍 3은 출발값**이다. 실제 claim 200~500건에서 ① 같은 슬롯 대체율 ② `C504` 발화율 ③ 사람 라벨 정밀도를 재서 조정한다(§15.3).

### 6.8 `simhash.py` 시그니처 요약

```python
def normalize_claim(text: str) -> str
def normalize_subject(text: str) -> str
def subject_key(text: str) -> str
def normalize_for_sim(text: str) -> str
def shingles(text: str, n: int = 5) -> frozenset[str]
def shingle_counts(text: str, n: int = 5) -> dict[str, int]
def simhash64(text: str, *, n: int = 5) -> int
def hamming64(a: int, b: int) -> int
def word_tokens(text: str) -> frozenset[str]
def jaccard(a: frozenset[str], b: frozenset[str]) -> float
def containment(a: frozenset[str], b: frozenset[str]) -> float
def subject_segments(subject_key: str) -> frozenset[str]
def is_subject_alias(a: str, b: str, *, min_jaccard: float) -> bool
def build_match_query(text: str, *, max_tokens: int = 16) -> str
def make_key(c: Candidate, policy: Policy) -> CandidateKey
```

- **`make_key`가 유일한 정규화 진입점**이다. `Candidate`를 받아 `CandidateKey`를 만든다: `subject_key`·`claim_norm`·`claim_sha256`·`simhash`·`shingle_count`·`word_tokens`·**`fact_id`**(`fact_id(c, key)`와 같은 값 — `verified_at`을 포함한다).
- **`Candidate`에는 `claim_norm`·`subject_key`·`fact_id` 속성이 없다.** 코드에서 `c.claim_norm`이나 `c.subject_key`를 쓰면 `AttributeError`다(V31) — `key.claim_norm`·`subject_key(c.subject)`·`key.fact_id`를 쓴다. `Candidate.slot_key` 프로퍼티만 예외다(내부에서 `subject_key()`를 부른다).
- `word_tokens(text)`: `normalize_for_sim` 후 **공백이 없어졌으므로** 원문에서 나눈다 — `re.split(r"[^\w가-힣]+", normalize_subject(text))`로 어절을 얻고, 2자 미만은 버린다.
  > 구현 주의: `\w`는 밑줄을 포함하므로 `[^\w가-힣]` 대신 `[^0-9A-Za-z가-힣]+`를 쓴다(플랫폼 독립).
- `jaccard(a, b)`: 둘 다 비면 `1.0`(같은 것), 한쪽만 비면 `0.0`.

---

## 7. 드리프트 (`drift.py`)

### 7.1 원문 해시 규칙 (정확한 것)

```python
def canonical_source_bytes(raw: bytes, *, allow_cp949: bool = False) -> tuple[bytes, str]:
    """원문의 **정규화 바이트**. 해시는 이 바이트에 대해 계산한다.

    1. BOM 제거(UTF-8 BOM `EF BB BF`).
    2. 디코딩: UTF-8 우선. 실패하면
       - allow_cp949=True: cp949로 시도(성공하면 경고 'cp949_fallback')
       - 아니면 StoreError(Q303, detail='unreadable')
    3. 개행 통일: \r\n → \n, \r → \n
    4. 유니코드 NFC
    5. UTF-8로 다시 인코딩
    Returns (bytes, encoding_used)
    """
```

- **왜 원바이트가 아니라 정규화 바이트인가**: Windows 체크아웃(`core.autocrlf=true`)이 CRLF로 바꾸면, 원바이트 해시는 **파일이 바뀌지 않았는데도 드리프트**를 낸다. 개행·BOM·NFC는 "내용"이 아니므로 정규화 후 해시한다.
- **`source_sha256`은 항상 이 값**이다. 후보가 `source.sha256`을 선언하면 **같은 규칙으로 계산한 값**과 비교한다(Q304). 선언값이 원바이트 해시면 불일치가 난다 → README에 "이 해시는 `mem-intake`의 정규화 바이트 해시"라고 적는다.
- **`bytes`·`line_count`는 정규화 후 기준**(BOM·CRLF 제거 후). 표시용이며 판정에 쓰지 않는다.

### 7.2 드리프트 판정 (DR701~DR705)

```python
@dataclass(frozen=True, slots=True)
class DriftFinding:
    fact_id: str
    subject: str
    kind: str
    claim: str                      # 미리보기(≤160자)
    source_path: str
    recorded_sha: str
    current_sha: str | None
    code: str                       # DR701..DR705
    severity: Severity
    detail: str
    quote_present: bool | None
    action: str                     # 'reverify' | 'rewrite' | 'retire' | 'restore'
```

| 코드 | 조건 | 기본 심각도 | action | 의미 |
|---|---|---|---|---|
| `DR701` | 현재 해시 ≠ 기록 해시 **그리고** 인용이 새 원문에 **있다** | `WARN` (`drift.changed_severity`) | `reverify` | 원문이 바뀌었지만 근거는 살아 있다 — 재검증만 하면 된다 |
| `DR702` | 현재 해시 ≠ 기록 해시 **그리고** 인용이 **없다** | `BLOCK` (`drift.quote_gone_severity`) | `rewrite` | **근거가 사라졌다** — 사실을 다시 쓰거나 은퇴시켜야 한다 |
| `DR703` | 파일이 없다 | `WARN` (`drift.missing_severity`) | `restore` | 원문이 삭제·이동됐다(세션 로그는 흔하다) |
| `DR704` | 읽을 수 없다(권한·8MiB 초과·디코딩 실패) | `WARN` | `restore` | 환경 문제 |
| `DR705` | 사실에 `source_sha256`이 없다(출처는 있는데 해시가 없다) | `BLOCK` | `reverify` | 불변식 위반(코드 버그) — `doctor`가 먼저 잡아야 한다 |

- **`DR702`만 BLOCK인 이유**: 해시 변경은 정상이다(문서는 자란다). 문제는 **근거가 사라진 것**이다. 그 사실은 이제 "출처가 있는 척하는 추론"이다.
- **드리프트는 사실을 고치지 않는다**(G6). `--fix-list`로 사람/에이전트에게 넘긴다.
- **드리프트는 새 원문 버전을 `mem_sources`에 기록**한다(관측 이력). 그래야 "언제 바뀌었나"를 다음에 알 수 있다. 같은 `(source_id, sha256)`은 멱등이다. 기록 대상은 `DR701`·`DR702`의 **현재 해시**이고, 기록과 함께 `kind='drift'` 감사 이벤트를 한 번 남긴다(찾은 것이 없으면 쓰지 않는다). 쓰기는 별도 rw 트랜잭션이고 실패해도 판정·exit는 그대로다(경고 `source_record_skipped`).
- **인용 재탐색은 줄 수 상한을 둔다**(V70): `drift.max_quote_scan_lines`(200,000)를 넘는 원문은 줄마다 정규화 사본을 만들지 않고 **존재 여부만** 본다(공백 접기 + casefold, 더 관대한 방향). 그때 `current_line`은 `null`이다. 상한이 없으면 4MiB 개행 파일 한 건이 5.6초·수백 MB를 쓴다(해시가 바뀐 모든 원문에 대해 돈다).
- **`--reverify-id ID`**: 그 사실만 다시 본다(부분 점검). `--only DR702`로 코드 필터.
- **`--retire`**: `DR702`/`DR703` 사실을 **명시 은퇴**한다(`relation='retire'`, `reason_code='SOURCE_QUOTE_GONE'`/`'SOURCE_MISSING'`). 기본 off — 삭제는 사람의 선택이다.

### 7.3 고칠 목록 (`--fix-list`, `mi-fixlist/1`)

```markdown
# mem-intake drift — 고칠 목록

생성 2026-12-11 02:18 KST · 사실 1,204건 중 7건 · 정책 default@1c2e4d70

| # | 사실 | 주어 | 코드 | 심각도 | 원문 | 할 일 |
|---|---|---|---|---|---|---|
| 1 | 9f2c1a40 | deploy.rule.force-push | DR701 | WARN | memory/history/2026-12-07.md | 다시 확인 → `intake --supersedes 9f2c1a40` |
| 2 | 4b7d0e21 | deadline.term-paper | DR702 | BLOCK | memory/topics/campo/TOPIC.md | 인용이 사라짐 → 새 claim으로 대체하거나 `--retire` |

## 2번 상세 (DR702)
- 기록 해시 `3f9a1c02…` · 현재 해시 `9b3e7c10…`
- 인용 (원문에서 사라짐): "12/15까지 기말 과제 마감"
- 제안: ① 지금 문장으로 새 사실을 넣고 `--supersedes 4b7d0e21` ② 마감이 지났으면 `drift --retire`
```

- **`max_fixlist_records`(5,000)** 를 넘으면 자르고 `truncated: true`를 JSON에 남긴다(텍스트에는 `… 외 N건`).
- **표 순서**: 심각도(BLOCK 먼저) → 코드 → `verified_at` → `id`. 결정적이어야 CI가 diff를 볼 수 있다.
- **미리보기는 새니타이즈**(§10.8). claim·인용에 제어문자가 있으면 이스케이프한다.

### 7.4 인용 재탐색과 줄 앵커

```python
def locate_quote(text: str, quote: str, *, hint_line: int | None = None,
                 max_lines: int | None = None) -> tuple[bool, int | None]:
    """인용이 원문에 있는가 + **현재** 줄 번호.

    1. 정규화(§5.4 Q3과 같은 규칙) 후 줄 단위 정규화 사본을 " "로 이어 전체 검색.
    2. 실패하면 hint_line ± 20줄 창에서 한 번 더(정규화가 줄을 넘는 경우 구제).
    3. 성공하면 그 위치의 줄 번호(1-based)를 돌려준다.
    4. `text`의 줄 수가 `max_lines`(`drift.max_quote_scan_lines`)를 넘으면 1~3을
       생략하고 `" ".join(text.split()).casefold()` 부분 문자열로 **존재만** 본다.
       줄 번호는 `None`이다(V70 — 4M 빈 줄 파일에서 5.6초·수백 MB를 쓰지 않는다).
    """
```

- **줄 번호를 저장하지 않고 계산하는 이유**: 원문이 바뀌면 저장된 줄 번호는 거짓말이 된다. `mem_accepted.source_line`은 **후보가 선언한 값**(감사용)이고, `drift`는 **현재 위치**를 따로 낸다.
- **`--fix-list`에 "선언 L412 → 현재 L418"** 을 넣는다(원문이 자란 흔적).

### 7.5 `drift.py` 시그니처

```python
def resolve_root(root: Path | None) -> Path
def resolve_input(root: Path, rel: str) -> Path
    """봉인: ① 절대경로 거부 ② UNC(`\\\\server\\share`) 거부 ③ 드라이브 문자 거부
    ④ `..` 해석 후 root 밖이면 MI-S002 ⑤ 경로 요소에 심볼릭 링크/정션 있으면 MI-S003
    ⑥ 존재하는 것이 디렉터리면 MI-S001, **일반 파일이 아니면(FIFO·소켓·장치) MI-S002**."""

def read_source(root: Path, rel: str, *, max_bytes: int, allow_cp949: bool = False) -> SourceText
    """SourceText(path, text, sha256, bytes_, line_count, encoding).
    크기 초과는 StoreError(detail='too_large'). 읽기 실패는 StoreError(detail='unreadable')."""

def canonical_source_bytes(raw: bytes, *, allow_cp949: bool = False) -> tuple[bytes, str]
def locate_quote(text: str, quote: str, *, hint_line: int | None = None) -> tuple[bool, int | None]
def quote_in_text(text: str, quote: str) -> bool
def scan(facts: Sequence[FactView], *, root: Path, reader: Callable[[str], SourceText],
         policy: Policy, now: str, only: Sequence[str] = ()) -> tuple[DriftFinding, ...]
    """fact 단위로 판정. 같은 원문은 **한 번만** 읽는다(경로별 캐시)."""
def render_fix_list(findings: Sequence[DriftFinding], *, now: str, policy: Policy,
                    truncated: bool) -> str
```

- `scan`은 **원장을 모른다**. `cli`가 `ledger.live_facts_for_drift()`로 `FactView` 목록을 만들어 넘긴다(모듈 경계 §1.2).
- **원문 1회 읽기**: 사실 200건이 같은 파일을 가리키면 파일은 1번만 읽는다(`path → SourceText` 캐시). 캐시 크기는 `drift.max_file_bytes` × 고유 경로 수이므로 상한이 필요하다 → `scan`은 캐시를 `max(1, 4)`개로 제한한다(LRU). 안 그러면 8MiB × 200 = 1.6GB.

---

## 8. CLI 계약 (`cli.py`)

### 8.1 전역 옵션·환경변수

```
mem-intake [--db PATH] [--root PATH] [--policy PATH] [--set key=value]...
           [--json] [--quiet] [--verbose] [--no-color] [--now TS] [--version] COMMAND ...
```

| 이름 | 기본 | 의미 |
|---|---|---|
| `--db` | `<root>/.mem-intake/mem.db` | 원장 경로. `MEM_INTAKE_DB`보다 우선 |
| `--root` | 현재 디렉터리 | 상대경로 기준·봉인 기준. **모든 입력 경로가 이 안**이어야 한다 |
| `--policy` | (없음) | 정책 파일. 없으면 `<root>/mem-intake.policy.json` → 패키지 기본 |
| `--set` | (없음) | `key.path=value`. 반복 가능, 순서대로 덮는다 |
| `--json` | off | stdout에 JSON 1개. **오류도 JSON** |
| `--quiet` | off | 경고·진행 출력 억제(판정·오류는 유지) |
| `--verbose` | off | 스킵·상한·정책·체인 상세(stderr) |
| `--no-color` | off | 색 없음(파이프면 자동 off) |
| `--now` | 시스템 시각 | 재현용. `intake`/`gc`/`drift`/`history`/`export-bridge`만 받는다(D24). 다른 명령에 주면 `MI-U004` |
| `--version` | — | `mem-intake 0.1.0` |

환경변수: `MEM_INTAKE_DB`, `MEM_INTAKE_POLICY` **2개만**. 판정을 바꾸는 환경변수(`MEM_INTAKE_STRICT`, `MEM_INTAKE_SKIP_Q1` 등)는 **존재하지 않는다**.

### 8.2 명령 시놉시스

```
init          [--root P] [--db P] [--policy F] [--json]
intake        --from-json F|- | (--subject S --claim C --kind K …)
              [--layer L0|L1|L2|L3] [--confidence verified|inferred|unverified]
              [--ttl-days N] [--verified-at TS]
              [--source P --quote "…" [--line N] [--sha256 H]]
              [--supersedes ID] [--tag T]... [--re-readable TOOL] [--unknowns T] [--note T]
              [--batch-id B] [--dry-run] [--strict]
              [--allow-re-readable | --allow-coexist] [--reason TEXT]
              [--expect-head H] [--expect-policy-sha H] [--allow-cp949]
              [--format text|md|json] [--out P] [--json]
drift         [--fix-list P] [--only CODE]... [--reverify-id ID] [--retire]
              [--allow-cp949] [--format text|md|json] [--out P] [--json]
gc            [--retire-expired | --apply-promotions] [--dry-run]
              [--format text|md|json] [--out P] [--json]
history       [--live | --expired | --retired | --all]
              [--subject S] [--kind K] [--layer L] [--decision REJECT|DUPLICATE]
              [--match TEXT] [--stats] [--last N]
              [--format text|md|json] [--out P] [--json]
verify-chain  [--limit N] [--full] [--expect-head HASH] [--json]
export-bridge --for bridge-mem [--out P|-] [--kinds K,K] [--include-state]
              [--min-layer L0|L1|L2|L3] [--since TS] [--no-detail] [--json]
selftest      [--keep] [--inject-failure] [--json]
doctor        [--fix-fts] [--json]
version
```

- brief가 정한 9명령(`intake`·`drift`·`gc`·`history`·`verify-chain`·`export-bridge`·`selftest`·`doctor`·`init`) + `version`이 **전체 표면**이다. `add`·`query`·`view`·`stats`·`ttl-sweep`·`orphans`는 **없다**(§0.6-1).
- **stdin은 `--from-json -` 하나만** 받는다. `intake`에 다른 stdin 소스가 없으므로 "먼저 읽는 쪽이 전부 소비"하는 문제가 없다(`bridge-mem` `BM-U011`의 교훈).
- `--out -`만 stdout을 뜻한다. `export-bridge`에서 `--out -`과 `--json`은 **배타**(`MI-U006`).

### 8.3 명령별 동작과 종료 코드

| 명령 | 원장 쓰기 | 종료 코드 | 비고 |
|---|---|---|---|
| `init` | 생성 + `init` 이벤트 | 0, 1, 2, 21 | 멱등. 이미 있으면 `created=false` |
| `intake` | 배치·후보·사실·비채택·edge·감사 | **0/10/20**, 21, 2, 1 | `--dry-run`이면 읽기만 |
| `drift` | 없음(읽기) + `mem_sources`·감사 | **0/10/20**, 21, 2, 1 | `--retire`면 edge 추가 |
| `gc` | 기본 없음. 플래그 시 edge·사실·감사 | **0/10/20**, 21, 2, 1 | `--dry-run`은 계획만 |
| `history` | 없음(읽기) | 0, 1, 2, 21 | 원장 없으면 `MI-L001`(2) |
| `verify-chain` | `verify` 이벤트 | 0/10/**21**, 1, 2 | 체인 손상 = 21, partial = 10 (아래) |
| `export-bridge` | `export` 이벤트 | 0, 1, 2, 21 | 파일 쓰기 실패는 1 |
| `doctor` | `doctor` 이벤트(+`--fix-fts`) | 0(FAIL 없음), 1(FAIL), 21 | `D09`·`D10`·`D16` FAIL은 21 |
| `selftest` | 없음(임시 디렉터리) | 0, 1 | S01~S12 전부 PASS여야 0 |
| `version` | — | 0 | `--json`이면 `{"ok":true,"data":{"version":"0.1.0"}}` |

- **`verify-chain`의 체인 손상은 21**이다(V35): `I901`(무결성)과 같은 사건이고, `doctor D10`도 21, `--expect-head` 불일치도 21이다. **20은 "기억이 거부됐다"는 판정**의 코드이고, 손상된 체인은 판정이 아니라 **원장을 믿을 수 없다**는 선언이다. 같은 사실이 명령마다 다른 코드를 내면 CI가 원인을 잘못 짚는다. (`partial` = 10은 정상 종료에 가까운 "다 못 봤다" 신호다.)
- **`doctor`의 FAIL은 기본 1**이지만, D09(불변식)·D10(체인)·D16(FTS) FAIL은 **21**이다 — 기억이 틀렸을 수 있는 상태다.
- `intake`가 0/10/20을 내는 유일한 판정 명령이다. `drift`·`gc`도 같은 코드를 내지만 대상이 "기억"이 아니라 "원장의 건강"이다(같은 어휘를 쓰되 의미가 다르므로 JSON에 `"kind":"drift"|"gc"|"intake"`를 넣는다).

### 8.4 `intake` 상세

**옵션 표**

| 옵션 | 필수 | 기본 | 의미 |
|---|---|---|---|
| `--from-json F` | 택1 | — | 후보 JSON 1건 또는 JSONL 배치. `-`는 stdin |
| `--subject S` | 단건 필수 | — | 주어(`--from-json`과 배타) |
| `--claim C` | 단건 필수 | — | 주장 1줄 |
| `--kind K` | 단건 필수 | — | `rule`/`plan`/`trap`/`preference`/`fact`/`state` |
| `--layer L` | — | kind 기본 | `L0`~`L3`. 허용표 위반은 `X403` |
| `--confidence C` | — | `verified`(`state` 또는 출처 있음) / `inferred`(그 외) — §3.1 | 신뢰도 |
| `--ttl-days N` | — | kind 기본 | 0~3650, kind 상한 |
| `--verified-at TS` | — | `--now` | 검증일. 없으면 `W802` |
| `--source P` | — | — | root 상대 경로(봉인) |
| `--quote Q` | — | — | 원문 인용(≤4,000자) |
| `--line N` | — | — | 선언 줄(힌트) |
| `--sha256 H` | — | — | 선언 원문 해시 |
| `--supersedes ID` | — | — | 대체 대상(16 hex) |
| `--tag T` | — | — | 반복(≤8) |
| `--re-readable TOOL` | — | — | 재조회 도구 선언 → `Q101` |
| `--unknowns T` | — | — | 확인하지 못한 것 |
| `--note T` | — | — | 자유 메모(≤500자) |
| `--batch-id B` | — | 내용 해시 | `b-` + 8 hex |
| `--dry-run` | — | off | 원장을 **읽지만 쓰지 않는다** |
| `--strict` | — | off | `10`→`20`(판정 불변) |
| `--allow-re-readable` | — | off | `Q101/Q102`→`Q103`(사유 필수) |
| `--allow-coexist` | — | off | `C501`→`C508`(사유 필수) |
| `--reason TEXT` | 우회 시 필수 | — | 40자 이상 |
| `--expect-head H` | — | — | 기록 전 체인 머리 고정(불일치 `MI-L011`, 21) |
| `--expect-policy-sha H` | — | — | 정책 해시 고정(불일치 `MI-P004`, 2) |
| `--allow-cp949` | — | off | 원문 인코딩 폴백 |
| `--format` | — | `text` | `text`/`md`/`json` |
| `--out P` | — | stdout | 원자적 쓰기 |

**검증 순서(정확 — 이 순서를 바꾸지 않는다)**

1. 배타: `--from-json` + 단건 인자 → `MI-U002`. `--allow-re-readable` + `--allow-coexist` → `MI-U002`. **`--strict` + 어느 우회 플래그든** → `MI-U002`(strict는 우회를 무시하는 모드이므로 함께 받지 않는다).
   - **정책이 우회를 금지하면 `MI-U004`**: `gate.allow_coexist=false`(기본)인데 `--allow-coexist`를 받으면 거절한다(정책이 꺼 둔 스위치를 CLI가 켜지 못한다 — V32).
2. 단건 필수: `--subject`·`--claim`·`--kind` 중 빠진 것 → `MI-U003`.
3. `--supersedes` 형식(16 hex) → `MI-U007`. `--batch-id` 형식 → `MI-U009`. `--now` 형식 → `MI-U008`.
4. `--allow-re-readable`/`--allow-coexist`에 `--reason` 없거나 40자 미만 → `MI-U005`. 우회 플래그 **없이** `--reason`만 주면 `MI-U004`(사유는 우회에만 붙는다 — 오타로 우회가 켜지지 않게 한다).
5. `--kind`·`--layer`·`--confidence` 값이 Enum 밖 → `MI-U004`(argparse `choices`가 잡는다).
6. `--ttl-days` 범위(0~3650) 밖 → `MI-U004`.
7. 입력 읽기(파일/표준입력)·상한 → `MI-V001`/`MI-V002`/`MI-V006`.
8. JSON 스키마 검증(모르는 키·타입·필수) → `MI-V003`/`MI-V004`/`MI-V009`.
9. 후보 0건 → `MI-V008`. 배치 한도 초과 → `MI-V002`.
10. 정책 로드 → `MI-P001`~`MI-P004`.
11. root·DB 경로 봉인 → `MI-S001`~`MI-S003`.
12. 원장 식별·스키마 → `MI-L002`~`MI-L004`(21) / `MI-L001`(2).
13. 체인 테일·`--expect-head` → `MI-I901`/`MI-L011`(21).
14. `batch_id` 계산·**재생 조회** → 이미 있으면 `replay_batch`로 끝난다(저장된 판정, `replayed=true`). 게이트를 다시 돌리지 않는다.
15. 게이트 실행(§2.1 9단계).
16. 기록(트랜잭션) 또는 `--dry-run` 생략.
17. 출력.

- **`--dry-run`은 판정이 실제와 같다**(V09): 원장을 읽어 `Neighborhood`를 만들고, 쓰기만 생략한다. 원장이 없으면 `ledger_missing` 경고 + **빈 Neighborhood**(자동 init 금지).
- **단건 입력의 `batch_id`**: `form='args'`, `content_sha256 = sha256(canonical_json(candidate))`, `batch_id = b-<sha8>`.
- **`--from-json -`의 인코딩**: stdin을 **UTF-8로 재설정**해 읽는다. Windows 콘솔에서 cp949로 들어오면 `MI-V006`(JSON 파싱 실패)이고 힌트는 `--allow-cp949`가 아니라 **파일을 UTF-8로 저장**이다.

### 8.5 `drift`·`gc`·`history` 상세

**`drift`**

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--fix-list P` | — | 고칠 목록 Markdown을 `P`에 쓴다(원자적) |
| `--only CODE` | 전체 | `DR701`~`DR705` 필터, 반복 가능 |
| `--reverify-id ID` | — | 그 사실만 점검 |
| `--retire` | off | `DR702`/`DR703` 사실을 명시 은퇴(사유 코드 `SOURCE_QUOTE_GONE`/`SOURCE_MISSING`) |
| `--allow-cp949` | off | 원문 폴백 |

- **exit**: `0`(드리프트 0) / `10`(WARN만) / `20`(BLOCK 있음) / `21`(체인·스키마) / `2`.
- **`--retire`는 원장을 쓴다**: edge + `retire` 감사 이벤트. `--dry-run`은 `drift`에 없다 — `--retire`를 빼면 **사실은** 쓰지 않는다(플래그가 곧 확인).
- `drift`는 사실을 건드리지 않지만 **관측 기록**(새 원문 버전 `mem_sources` + `kind='drift'` 감사 1건)은 쓴다(§7.2·V72). 찾은 것이 없으면 쓰지 않는다.
- `--only`는 `DR701`~`DR705`만, `--reverify-id`는 16 hex + 존재하는 사실만(`MI-U004`, V68·V69).

**`gc`**

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--retire-expired` | off | `expires_at <= now - retire_grace_days` 행을 명시 은퇴 |
| `--apply-promotions` | off | 승격/강등 제안을 실제로 적용(새 행 + edge) |
| `--dry-run` | off | 위 플래그가 쓸 내용을 미리 보여 준다(쓰지 않음) |

- **exit**: `0`(할 일 없음) / `10`(제안·만료·곧 만료 있음) / `20`(슬롯 충돌 `I903`) / `21`.
- **두 플래그는 배타**다(`MI-U002`). 한 번에 하나씩(순차 실행 규칙).
- **`--apply-promotions`의 쓰기는 한 트랜잭션**이다: 제안 N건 중 하나라도 실패하면 전부 롤백.

**`history`**

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--live` | **기본** | 살아 있는 사실(은퇴 없음 + 만료 전) |
| `--expired` | — | 만료됐지만 은퇴 edge 없는 행 |
| `--retired` | — | 은퇴 edge가 있는 행(+무엇이 이었는지) |
| `--all` | — | 위 셋 전부(감사용) |
| `--decision C` | — | 비채택 목록. 값은 `REJECT` 또는 `DUPLICATE` |
| `--match TEXT` | — | FTS 검색(안전 조립). 살아 있는 행만 |
| `--stats` | off | kind·layer·판정 분포 |
| `--last N` | 20 | 1~1000 |

- **`--live`가 기본**(V21). `--live`·`--expired`·`--retired`·`--all`은 배타(`MI-U002`).
- **`--decision`과 `--match`는 배타**다(하나는 비채택, 하나는 사실).
- **`--match`의 빈 질의**(토큰 0개)는 `MI-U004`(힌트: 두 글자 이상 토큰).
- **`--kind`/`--layer`는 열거값만**(모르는 값은 `MI-U004` — 조용한 0건은 "기억이 없다"로 오해된다, V68).

### 8.6 `verify-chain`·`export-bridge`

- `verify-chain`: `--limit` 기본 50,000(**1~1,000,000** — 범위 밖은 `MI-U004`, V64), `--full`은 limit 무시. `--expect-head`는 64 hex(형식 오류는 `MI-U004`, V66).
  - **검사 순서**: ① 손상(`MI-I901`, 21) ② partial인데 `--expect-head`(`MI-U004`, 2) ③ 머리 불일치(`MI-L011`, 21). 손상을 "--full을 주세요"보다 먼저 본다(V65).
  - 결과: `ok`(0) / `partial`(10) / `broken`(21). 원장을 열 수 없으면 21. **손상과 "열 수 없음"이 같은 21인 이유**: 둘 다 "이 원장으로는 판정할 수 없다"이다(V35).
  - **`--expect-head`는 전체 커버리지를 요구한다**(V42): `checked < total`(partial)이면 비교하지 않고 `MI-U004`(힌트: `--full`)로 끝난다. 부분 검증의 `head`는 진짜 머리가 아니므로 비교하면 정상 원장도 불일치로 보인다.
  - `verify` 감사 이벤트를 남긴다. `mode=ro`·읽기 전용 매체면 **그 이벤트만 생략**하고 경고 `verify_event_skipped`를 내며 exit은 검증 결과를 따른다.
- `export-bridge`: `--for`은 **`bridge-mem`만**(다른 값은 `MI-U004` — "지원하지 않는 대상").
  - `--out` 생략 시 stdout(`-`와 같다). `--out -` + `--json`은 `MI-U006`.
  - `--kinds`는 쉼표 목록(정책 `export.kinds`를 덮는다). 빈 값·모르는 kind는 `MI-U004`.
  - `--include-state`는 `state`를 넣는다.
  - `--min-layer` 기본 `L1`. 값은 `L0`~`L3`만(`L9`·`l1`은 `MI-U004` — 조용히 다른 계층으로 비교하지 않는다, V67).
  - `--since`는 `parse_ts`로 해석해 UTC `…Z`로 비교한다(날짜만·오프셋 허용, 그 밖은 `MI-U004`, V67).
  - `--no-detail`은 `detail`을 뺀다(인용이 개인정보일 때).
  - `rule_topic`이 64자를 넘으면 자르고 경고 `rule_topic_truncated`를 낸다(V74).
  - **출력 후 `export` 감사 이벤트**를 남긴다(레코드 수·sha256·필터). **best-effort**다: 읽기 전용 매체·잠금이면 이벤트를 생략하고 경고 `verify_event_skipped`를 내며 exit은 내보내기 결과를 따른다(읽기 명령이 감사 때문에 실패하면 안 된다).
  - **`--json`의 `data`**: `{path, records, sha256, schema:"mi-bridge/1", for:"bridge-mem", skipped:{state:12, layer:30}}`.

### 8.7 JSON 출력 계약 (`mi-cli/1`)

성공:

```json
{"ok": true, "command": "intake", "schema": "mi-cli/1",
 "data": {"schema": "mi-intake/1", "batch_id": "b-3f9a1c02", "form": "jsonl",
          "counts": {"accepted": 1, "superseded": 1, "duplicates": 1, "rejected": 1, "warnings": 0},
          "verdicts": [{"seq": 1, "decision": "SUPERSEDE", "code": "C502", "severity": "WARN",
                        "id": "4b7d0e21a0c39f11", "supersedes_id": "88aa10ff2b1c4d09",
                        "findings": [{"code": "C502", "family": "C", "severity": "WARN", …}],
                        "expires_at": "2027-03-11T00:00:00Z"}],
          "exit_code": 20, "replayed": false, "recorded": true,
          "chain_head": "9b3e7c10…", "audit_seq": 41,
          "policy_sha256": "1c2e4d70…", "strict_escalated": false,
          "elapsed_ms": 12, "warnings": []}}
```

실패(`--json`이면 stdout):

```json
{"ok": false, "command": "intake", "schema": "mi-cli/1",
 "error": {"code": "MI-V003", "message": "후보 2번째 줄에 모르는 키가 있습니다: 'summry'",
           "hint": "허용 키: subject·claim·kind·layer·confidence·verified_at·ttl_days·source·supersedes·tags·re_readable·unknowns·note",
           "line": 2}}
```

| 명령 | `data` 키 |
|---|---|
| `init` | `db`, `created`, `schema_version`, `root`, `policy_sha256`, `tables`, `triggers`, `fts5` |
| `intake` | `schema`(`mi-intake/1`), `batch_id`, `form`, `counts`, `verdicts[]`, `exit_code`, `replayed`, `recorded`, `chain_head`, `audit_seq`, `policy_sha256`, `strict_escalated`, `elapsed_ms`, `warnings[]` |
| `drift` | `schema`(`mi-drift/1`), `scanned`, `findings[]`, `counts`(코드별), `exit_code`, `fix_list`, `recorded`, `chain_head` |
| `gc` | `schema`(`mi-gc/1`), `expired`, `expiring[]`, `promote[]`, `demote[]`, `applied`, `exit_code`, `chain_head` |
| `history` | `schema`(`mi-history/1`), `mode`(`live`/`expired`/`retired`/`rejected`/`match`), `rows[]`, `stats`, `partial`, `truncated`, `total` |
| `verify-chain` | `ok`, `checked`, `total`, `head`, `partial`, `first_bad_seq`, `reason` |
| `export-bridge` | `path`, `records`, `sha256`, `schema`, `for`, `skipped` |
| `doctor` | `checks[]`, `summary` |
| `selftest` | `cases[]`, `summary` |
| `version` | `version` |

- **키 이름은 이 표가 유일한 계약**이다. `test_cli.py::T-CLI-10`이 표를 그대로 단언한다.
- **오류 응답에는 `data`를 넣지 않는다**. 부분 결과가 필요하면 `error.partial`에 넣는다(compaction-gate A/V21의 교훈).
- **`verdicts[]`는 입력 순서**다(`seq` 오름차순). 정렬을 바꾸지 않는다.

### 8.8 argparse 규칙

- `allow_abbrev=False`(오타가 조용히 다른 옵션이 되지 않게).
- `ArgumentParser.error`를 오버라이드해 `MI-U001`(2)로 올린다.
- **전역–서브 옵션 해석**: `--db`/`--root`/`--policy`/`--json`/`--quiet`/`--verbose`/`--now`는 전역과 각 서브파서 **모두**에서 받되, 서브파서는 `default=argparse.SUPPRESS`. 해석 순서는 하나: `getattr(args, name, None)` → 전역값 → 기본값.
  > 이걸 안 하면 `mem-intake --db X intake …`에서 서브파서의 `None`이 전역 `X`를 덮어 **엉뚱한 DB에 쓴다**(`hobble-audit` A20의 교훈).
- `--json`이면 도움말·버전도 JSON.
- 경로는 `Path(os.path.expanduser(v))`, 상대경로는 **CWD 기준**, JSON에는 `root`만 절대경로.
- `--` 뒤 인자는 받지 않는다(서브프로세스를 실행하지 않는다).
- `--set`은 `key.path=value`만 받는다(점 표기, 리스트 인덱스 없음). `=`가 없으면 `MI-U004`.

### 8.9 `cli.py` 시그니처

```python
def build_parser() -> argparse.ArgumentParser
def main(argv: Sequence[str] | None = None) -> int
def cmd_init(a: argparse.Namespace) -> int
def cmd_intake(a: argparse.Namespace) -> int
def cmd_drift(a: argparse.Namespace) -> int
def cmd_gc(a: argparse.Namespace) -> int
def cmd_history(a: argparse.Namespace) -> int
def cmd_verify_chain(a: argparse.Namespace) -> int
def cmd_export_bridge(a: argparse.Namespace) -> int
def cmd_selftest(a: argparse.Namespace) -> int
def cmd_doctor(a: argparse.Namespace) -> int
def cmd_version(a: argparse.Namespace) -> int

def _reconfigure_streams() -> None
def _resolve_global(a: argparse.Namespace) -> GlobalOptions
def _read_input(a: argparse.Namespace) -> tuple[list[Candidate], str, str]   # (후보, form, content_sh)
def _emit(a: argparse.Namespace, command: str, data: Mapping[str, Any]) -> int
def _fail(a: argparse.Namespace, command: str, exc: MIError) -> int

def render_intake(report: BatchReport, *, color: bool = False) -> str
def render_drift(result: DriftResult, *, color: bool = False) -> str
def render_gc(result: GcResult, *, color: bool = False) -> str
def render_history(result: HistoryResult, *, color: bool = False) -> str
def render_markdown(command: str, data: Mapping[str, Any]) -> str
def write_atomic(path: Path, text: str) -> str
def sanitize_preview(text: str, *, limit: int = 160, mask: Sequence[str] = ()) -> str
```

`main`의 고정 순서:

1. `_reconfigure_streams()` — stdin/stdout/stderr `encoding="utf-8", errors="replace"`.
2. 파싱 — `MI-U001`이면 2.
3. `try:` 디스패치. `MIError` → `exc.exit_code`. `KeyboardInterrupt` → 130. `sqlite3.Error` → `MI-L005`(21). `OSError`/`PermissionError` → `MI-S004`(1). `Exception` → `MI-X001`(1, `--verbose`만 traceback).
4. `finally:` 열린 연결·임시 파일 정리(모든 경로에서).

### 8.10 사람용 text 출력 (고정 바이트)

**`intake`**

```
mem-intake 0.1.0  intake
root      /home/junhyuck/proj
db        .mem-intake/mem.db    policy default  sha 1c2e4d70…
batch     b-80cb8255 (jsonl)    candidates 4    seal on

ACCEPT    deploy.rule.force-push              rule       L3  558632b5…   verified 2026-12-07
SUPERSEDE deadline.term-paper                 fact       L1  2ef605aa…   C502 ← cdda62a2…
DUP       deploy.rule.rebase-check            rule       L3  2506acbe…   identical · unchanged
REJECT    parcel.tracking.1234                state      L0  -           Q102
          hint  도구로 다시 읽을 수 있는 값은 저장하지 않습니다 (state TTL도 1일)

accepted 2 (new 1 · superseded 1)   duplicates 1   rejected 1   warnings 0   partial: 1 rejected
chain #6  head 8fd17b8d…  exit 20
```

- 열 폭(정확): `label(9) 공백 subject(34) 공백2 kind(10) 공백 layer(2) 공백2 id(11) 공백 이유`. 한글 폭은 `east_asian_width`로 세고(한글 2), id는 앞 8자 + `…`.
- **카운트 라인 끝에 §2.2의 고정 어휘 한 구절**이 붙는다: `all accepted` / `accepted with warnings` / `accepted with supersede` / `duplicates only (unchanged)` / `partial: N rejected` / `all rejected`.
- `REJECT` 줄의 `hint`는 다음 줄 2칸 들여쓰기.

**`drift`**

```
mem-intake 0.1.0  drift
policy    default  sha 1c2e4d70…
scanned   3 facts

DR702  deadline.term-paper      memory/topics/campo/TOPIC.md  quote gone
DR701  deploy.rule.force-push   memory/history/2026-12-07.md  changed

2 findings (1 BLOCK · 1 WARN)   exit 20
```

(위는 `--fix-list` 없이 부른 형태다. 상세·`할 일`·`L412→L5` 줄 앵커는 `--fix-list` 파일에 들어간다 — §7.3.)

**`gc`**

```
mem-intake 0.1.0  gc
policy    default  sha 1c2e4d70…
expired   0   expiring(7d) 0   slot conflicts 0

PROMOTE  deploy.fact.pytest-runtime    L1 → L2   3 writes · 2 sources

1 suggestion (0 applied)   exit 10
```

**`history`**

```
mem-intake 0.1.0  history  live
deadline.term-paper                fact L1  verified 2026-12-10  expires 2027-01-09  2ef605aa164b266b
deploy.rule.rebase-check           rule L3  verified 2026-12-07  expires —  2506acbe60aae5c4
deploy.rule.force-push             rule L3  verified 2026-12-07  expires —  558632b5b6b97eba

3 rows   exit 0
```

- **`chain`/`head` 줄은 `recorded=true`일 때만** 나온다(`--dry-run`은 `chain (not recorded)`).
- `REJECT` 줄의 `hint`는 **다음 줄**에 2칸 들여쓰기. 색은 `ACCEPT`/`SUPERSEDE`/`DUP`/`REJECT`와 `DR702`에만(`--no-color`/비TTY면 없음).
- 문자 폭은 `east_asian_width`로 계산하고 한글은 폭 2로 센다. 줄바꿈은 `\n`(Windows 포함), 마지막 줄에 개행 1개.

---

## 9. `doctor` / `selftest`

### 9.1 `doctor` D01~D18

| id | 검사 | PASS | WARN | FAIL |
|---|---|---|---|---|
| D01 | Python ≥ 3.10 | 3.10+ | — | 미만 |
| D02 | `sqlite3` ≥ 3.35 **+ FTS5 사용 가능** | `CREATE VIRTUAL TABLE … fts5` 성공 | 3.30~3.34 | FTS5 없음(`MI-S007`) |
| D03 | `--root` 존재·디렉터리·읽기 | 가능 | — | 접근 불가 |
| D04 | 원장 디렉터리 쓰기 | 임시 파일 생성·삭제 성공 | — | 실패 |
| D05 | 원장 식별 | `ours`/`empty` | `missing`(아직 init 안 함) | `future`/`corrupt`/`not_ours` |
| D06 | 스키마 객체: 표 9 + FTS5 `mem_fts` 1(**이름 목록으로 검사** — FTS 그림자 표 4개는 세지 않는다) · 뷰 4(`v_current`·`v_superseded`·`v_slot_unretired`·`v_source_usage`) · 트리거 20 | 전부 | — | 하나라도 없음(`ours`일 때) |
| D07 | WAL | `journal_mode=wal` | — | 미지원 |
| D08 | `foreign_keys` | ON | — | OFF |
| D09 | 원장 불변식 5종 | 전부 | 위반 1~2건 | 3건 이상 |
| D10 | 감사 체인 | `ok` | `partial` | `broken`(첫 bad seq 출력) |
| D11 | 정책 로드·해시 | 로드 + **45코드** 심각도 유효 | 사용자 정책(기본과 다름) | 로드 실패·키 오류 |
| D12 | 데이터 파일 4개 | 로드·비어 있지 않음 | — | 누락 |
| D13 | stdout UTF-8 | `reconfigure` 성공 | — | 실패 |
| D14 | 읽기 전용 열기 + **백업 나이**(`<db>.bak-*`가 같은 디렉터리에 있는가) | `mode=ro` SELECT 성공, `bak` 7일 이내 | `bak` 7일 초과·없음 | `mode=ro`가 아닌 오류 |
| D15 | 경로 봉인 | `..`/절대/UNC/드라이브 거부, 정션 판정 | — | 통과시킴 |
| D16 | FTS 정합 | `COUNT(mem_fts)==COUNT(mem_accepted)` + `integrity-check` | — | 불일치(`MI-I902`) |
| D17 | 원장 부피 | 후보 ≤ 200,000 · DB ≤ 512MiB · WAL ≤ 64MiB | 하나 초과 | 두 개 이상 초과 |
| D18 | 시각·시간대 | `--now` 파싱, 로컬 오프셋 540분, UTC 형식 정합 | 오프셋이 540이 아님 | 파싱 불가 |

**`D09`의 5가지 불변식(정확)**

```sql
-- ① 은퇴한 행이 슬롯을 계속 차지하지 않는다: **live** 행 중 같은 (subject_key, kind)는 최대 1
--    (만료는 live가 아니다 — expires_at을 빼면 만료 후 재검증이 정상인데도 FAIL한다: V30)
SELECT subject_key, kind, COUNT(*) AS n FROM mem_accepted a
WHERE NOT EXISTS (SELECT 1 FROM mem_supersedes s WHERE s.old_id = a.id)
  AND (a.expires_at IS NULL OR a.expires_at > :now)
GROUP BY subject_key, kind HAVING n > 1;                    -- 있으면 위반(I903)

-- ② 후보 하나에 결과 하나
SELECT c.candidate_id FROM mem_candidates c
LEFT JOIN mem_accepted a ON a.candidate_id = c.candidate_id
LEFT JOIN mem_rejected r ON r.candidate_id = c.candidate_id
WHERE (a.id IS NOT NULL) + (r.rejection_id IS NOT NULL) <> 1;   -- 있으면 위반(I905)

-- ③ edge의 양 끝이 존재한다
SELECT s.old_id FROM mem_supersedes s
LEFT JOIN mem_accepted o ON o.id = s.old_id
WHERE o.id IS NULL;                                          -- 있으면 위반(I904)

-- ④ TTL과 만료가 같이 있거나 같이 없다 + 만료 ≥ 검증일
SELECT id FROM mem_accepted
WHERE (ttl_days IS NULL) <> (expires_at IS NULL)
   OR (expires_at IS NOT NULL AND expires_at < verified_at);

-- ⑤ 배치 집계와 실제 행 수가 맞는다
SELECT b.batch_id FROM mem_batches b
WHERE b.accepted + b.superseded <> (
        SELECT COUNT(*) FROM mem_accepted a
        JOIN mem_candidates c ON c.candidate_id = a.candidate_id
        WHERE c.batch_id = b.batch_id)
   OR b.rejected + b.duplicates <> (
        SELECT COUNT(*) FROM mem_rejected r
        JOIN mem_candidates c ON c.candidate_id = r.candidate_id
        WHERE c.batch_id = b.batch_id);
```

- **출력 어휘는 `PASS/WARN/FAIL/SKIP` 한 벌만.** `SKIP`은 환경상 검증 불가(심볼릭 링크 권한 등)에만 쓰고 FAIL로 바꾸지 않는다.
- **종료 코드**: FAIL 0건 → 0(WARN은 0). FAIL 있으면 1, 단 D09·D10·D16 FAIL은 **21**.
- **`doctor`는 원장 내용을 바꾸지 않는다.** `doctor` 감사 이벤트 1건만 추가하며, 쓰기 불가 매체면 그 이벤트를 생략하고 WARN `verify_event_skipped`.
- **`--fix-fts`**: D16 불일치일 때만 `INSERT INTO mem_fts(mem_fts) VALUES('rebuild')`를 실행한다. **이것이 유일한 파괴적 동작**이며 `--fix-fts` 없이는 절대 하지 않는다. 실행하면 `rebuild_fts` 감사 이벤트를 남긴다.

### 9.2 `selftest` S01~S12

| id | 검증 | 통과 조건 |
|---|---|---|
| S01 | `init`(임시 디렉터리) | 표 9 + FTS5 1·뷰 4·트리거 20·`user_version=1`·audit 1건 |
| S02 | 좋은 사실 1건(내장 원문·인용) | `ACCEPT`, finding 0, exit 0, `expires_at` 계산 정확 |
| S03 | `state` + `calendar` 주어 | `Q102 RE_READABLE`, exit 20 |
| S04 | 인용을 그대로 복사한 `fact L1` | `Q201 NOT_DERIVED`, exit 20 |
| S05 | 출처 없는 `rule` | `Q301 NO_PROVENANCE`, exit 20 |
| S06 | S02와 같은 후보 재실행 | `C503`, `unchanged=true`, exit 0, 새 행 0 |
| S07 | 같은 슬롯 다른 claim | `C502 SUPERSEDE`, 옛 행 non-live, exit 10 |
| S08 | TTL 1일 `state` + `--now +2일` | `live` 0건, `history --expired` 1건, `gc` exit 10 |
| S09 | 원문에서 인용 삭제 후 `drift` | `DR702`, exit 20, fix list에 1건 |
| S10 | `export-bridge` | JSONL 1줄, 키 ⊆ {summary,kind,ts,source_ref,detail,rule_source,rule_topic}, `ts` 정수 |
| S11 | `verify-chain` + 배치 재생 | `ok=true`, 재생 `replayed=true`, `recorded=false` |
| S12 | 정책 `conflict_mode=reject` | S07과 같은 입력이 `C501`, exit 20 (정책이 판정을 바꾼다) |

- 모든 파일은 `tempfile.TemporaryDirectory()` 안에서 만든다. **사용자 파일을 읽거나 쓰지 않는다.**
- 실패 시 기대/실제를 출력하고 1로 끝난다(`--keep`이면 임시 경로 출력).
- `--inject-failure`는 S04를 **일부러 실패시켜** 실패 보고 경로를 검증한다(개발·CI용, 기본은 안 씀).
- S12가 **정책이 판정을 바꾼다**는 유일한 증거다. 정책 로더가 고장 나면 S12가 잡는다.

### 9.3 시그니처

```python
# doctor.py
@dataclass(frozen=True, slots=True)
class Check:
    id: str
    title: str
    status: str          # 'PASS' | 'WARN' | 'FAIL' | 'SKIP'
    detail: str = ""
    hint: str = ""

def run_doctor(*, root: Path, db_path: Path, policy_path: Path | None,
               fix_fts: bool = False) -> tuple[Check, ...]
def doctor_exit(checks: Sequence[Check]) -> int
def render_checks(checks: Sequence[Check], *, verbose: bool) -> str

# selftest.py
@dataclass(frozen=True, slots=True)
class SelftestCase:
    id: str
    title: str
    ok: bool
    detail: str = ""

def run_selftest(*, keep: bool = False, inject_failure: bool = False) -> tuple[SelftestCase, ...]
def selftest_exit(cases: Sequence[SelftestCase]) -> int
```

---

## 10. 보안·이식성·경계

### 10.1 위협 모델

| # | 위협 | 대응 | 잔여 위험 |
|---|---|---|---|
| T1 | **기억 오염** — 틀린 추론이 출처 있는 척 들어온다 | Q302(인용 실재)·Q304(해시)·Q305(inferred 규칙 금지)·W803 | 원문 자체가 틀렸으면 못 잡는다. 이 도구는 "출처가 맞다"만 본다 |
| T2 | **프롬프트 인젝션 축적** — claim에 지시문을 심어 나중에 렌더되게 한다 | W803 경고 + 미리보기 이스케이프 + `bridge-mem`이 렌더 시 escape | 경고는 **거부가 아니다**(정당한 규칙이 그렇게 생겼다). 사람이 `history --decision`으로 봐야 한다 |
| T3 | **경로 탈출** — `--source ../../.ssh/id_rsa` | 봉인(절대·UNC·드라이브·`..`·링크·정션) | 봉인 안의 파일은 읽는다(그게 출처 검증의 목적) |
| T4 | **URI 주입** — `--db 'x?mode=rwc&cache=shared'` | `Path.as_uri()`만 사용, `?`/`#` 경로 거부 | 없음 |
| T5 | **FTS 문법 주입** — claim에 `NEAR/2`·`*`·`"` | 토큰 화이트리스트 조립(§10.4) | 검색 재현율이 약간 떨어진다(연산자 미지원) |
| T6 | **자원 폭주** — 4MiB 입력 1,000건·8MiB 원문 200건 | 상한(§10.5) + LRU 캐시(§7.5) | 상한 안에서는 메모리를 쓴다(정상) |
| T7 | **감사 원장 변조** — 과거 판정을 고쳐 "처음 넣는 기억"으로 만든다 | append-only 트리거 + `mi-chain/1` + `--expect-head` | DB 전체 재작성은 `--expect-head`(원장 밖)로만 잡힌다 |
| T8 | **개인정보 잔존** — 인용에 주민번호·토큰 | `privacy.store_quote=false` + README 경고 + `drift.max_file_bytes` | **기본은 저장한다**(감사 요건). 선택은 사용자 몫 |
| T9 | **동시 쓰기** — 두 에이전트가 같은 슬롯에 | `BEGIN IMMEDIATE` + UNIQUE + 슬롯 불변식 | 2번째는 `MI-L006`으로 실패(재시도 안내) |
| T10 | **시간 조작** — 미래 `verified_at`으로 TTL 연장 | Q306(미래 24h 초과 거부) | 24h 이내는 허용(시계 오차) |
| T11 | **출처 세탁** — 무관한 파일에 같은 문장이 있어 인용 통과 | Q302는 **문자열 일치**만 본다 | 의미 대조는 못 한다. `--sha256`으로 파일 고정을 권장 |
| T12 | **조용한 0건** — 아무것도 안 들어갔는데 성공으로 보인다 | exit 20(일부 거부)·카운트 항상 출력·`V008`(후보 0건) | 없음 |

### 10.2 경로 봉인 (정확한 규칙)

```python
_NOT_REL = ("/", "\\", "\\\\", "..", ":")
_DRIVE = re.compile(r"^[A-Za-z]:")

def resolve_root(root: Path | None) -> Path:
    p = Path(root or Path.cwd()).expanduser()
    if not p.exists(): raise StoreError("MI-S001", f"root 없음: {p}")
    if not p.is_dir(): raise StoreError("MI-S001", f"root가 디렉터리가 아님: {p}")
    return p.resolve()

def resolve_input(root: Path, rel: str) -> Path:
    """후보가 준 출처 경로를 **root 상대**로 해석하고 봉인한다."""
    if not rel or "\x00" in rel:
        raise StoreError("MI-S002", "빈 경로 또는 NUL")
    if rel.startswith(("/", "\\")):
        raise StoreError("MI-S002", f"절대경로 거부: {rel}")          # POSIX 절대 + UNC
    if _DRIVE.match(rel):
        raise StoreError("MI-S002", f"드라이브 경로 거부: {rel}")
    if "://" in rel:
        raise StoreError("MI-S002", f"URL 거부: {rel}")
    cur = root
    for part in PurePosixPath(rel.replace("\\", "/")).parts:
        if part in ("", "."):        continue
        if part == "..":
            raise StoreError("MI-S002", f"'..' 거부: {rel}")           # 해석 전에 거부
        cur = cur / part
        if is_reparse_point(cur):
            raise StoreError("MI-S003", f"심볼릭 링크/정션 거부: {rel}")
    target = cur
    if not _is_relative_to(target.resolve(), root):
        raise StoreError("MI-S002", f"root 밖: {rel}")
    if not target.exists():
        raise StoreError("MI-S002", f"없음: {rel}")
    if target.is_dir():
        raise StoreError("MI-S001", f"디렉터리: {rel}")
    return target
```

- **`..`을 해석 전에 거부**하는 이유: `root/a/../../x`를 `resolve()`로 풀면 root 밖일 수 있지만, **존재하지 않는 경로**에서는 `resolve(strict=False)`가 조용히 통과시킨다. 문자열 단계에서 거부하는 편이 안전하다.
- **`is_reparse_point(p)`**:
  ```python
  def is_reparse_point(p: Path) -> bool:
      try:
          st = p.lstat()
      except OSError:
          return False
      if stat.S_ISLNK(st.st_mode):
          return True
      attrs = getattr(st, "st_file_attributes", 0)
      return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
  ```
  정션은 3.11 이하에서 `islink()`가 **False**다 → `st_file_attributes`로 판정한다.
- **`_is_relative_to(child, root)`**: `os.path.commonpath([child, root]) == str(root)`. 다른 드라이브면 `ValueError` → `False`로 처리(예외를 밖으로 던지지 않는다).
- **일반 파일만 받는다**(V63): 디렉터리는 `MI-S001`, 그 밖의 **FIFO·소켓·장치 파일**은 `MI-S002`(`kind=not_a_file`)다. FIFO를 열면 `read_bytes()`가 **영원히 블록**되어 드리프트·게이트가 멈춘다(타임아웃이 아니다 — 프로세스가 살아 있는 채로 끝나지 않는다). `resolve_input`이 `stat.S_ISREG`를 보고, `read_source`가 읽기 직전에 `lstat`으로 한 번 더 확인한다(§10.10 TOCTOU).
- **`--from-json`/`--out`/`--fix-list`도 같은 규칙**을 쓴다(`rel` 형식). 단, `--db`는 **root 밖도 허용**한다(원장은 사용자가 고르는 위치다 — 봉인은 **입력**의 규칙). `--db`에 `?`/`#`/`:memory:`/`file:`이 있으면 `MI-S002`.

### 10.3 SQLite 연결과 Windows 파일 잠금

```python
def db_uri(db: Path, mode: str) -> str:
    if str(db) in (":memory:",) or str(db).startswith("file:"):
        raise StoreError("MI-S002", "메모리/URI 경로는 지원하지 않습니다")
    if any(ch in str(db) for ch in ("?", "#")):
        raise StoreError("MI-S002", "경로에 ? 또는 # 이 있습니다")
    p = db.expanduser().resolve()
    return p.as_uri() + ("?mode=ro" if mode == "ro" else "?mode=rwc")
```

- `Path.as_uri()`가 공백·`%`·비ASCII를 인코딩하므로 **파라미터 주입이 불가능**하다(문자열 `'file:' + path + '?mode=ro'`는 주입된다 — compaction-gate V04와 같은 결함).
- **Windows에서 DB 파일을 `os.replace` 하지 않는다.** 백업은 `Connection.backup()` 또는 `VACUUM INTO`로 새 파일에 쓴다.
- **모든 연결을 finally에서 close**한다. Windows에서 열린 핸들은 파일 삭제·이름변경을 막아 `T-PORT-08`이 실패한다.
- WAL `-shm`/`-wal` 파일은 연결 종료 후 남을 수 있다. `doctor D14`가 읽기 전용 열기를 확인한다.

### 10.4 FTS5 쿼리 인젝션 방어 (정확한 규칙)

```python
_TOKEN = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]{2,40}")

def build_match_query(text: str, *, max_tokens: int = 16) -> str:
    """사용자 텍스트 → FTS5 MATCH 질의.

    1. NFKC
    2. _TOKEN.findall — **영숫자·한글 2~40자**만. 연산자·따옴표·`*`·`-`·`^`·`:`는
       토큰 경계에서 **버려진다**(문자열에 남지 않는다).
    3. 중복 제거(첫 등장 순서 유지), max_tokens개로 자름
    4. 각 토큰을 **항상 큰따옴표로 감싼다** — FTS5는 이 안의 연산자를 해석하지 않는다
    5. " OR "로 연결. 토큰이 0개면 "" (호출자가 근접 채널을 건너뛴다)
    """
    toks, seen = [], set()
    for m in _TOKEN.finditer(unicodedata.normalize("NFKC", text)):
        t = m.group(0)
        if t.lower() in seen:  continue
        seen.add(t.lower()); toks.append(t)
        if len(toks) >= max_tokens: break
    return " OR ".join(f'"{t}"' for t in toks)
```

| 사용자 입력 | 순진한 `MATCH` | 이 구현의 결과 |
|---|---|---|
| `a NEAR/2 b` | NEAR 연산자(구문 오류 또는 다른 의미) | `"a" OR "b"` |
| `foo*` | 접두 검색 | `"foo"` |
| `"unclosed` | 구문 오류 | `"unclosed"` |
| `deploy OR secret` | OR 연산자 | `"deploy" OR "OR" OR "secret"` (`OR`도 2자 이상이면 토큰) |
| `-secret` | NOT(제외) | `"secret"` (부정은 지원하지 않는다 — 과검색이 미검색보다 안전) |
| `a:b` | 열 지정 | `"a" OR "b"` |
| `한글"` | 구문 오류 | `"한글"` |
| `🙂🙂` | (토큰 없음) | `""` → 근접 채널 생략 |

- **`MATCH`의 값은 항상 바인딩 파라미터**(`?`)로 넘긴다 — SQL 인젝션과 FTS 인젝션을 **둘 다** 막는다.
- **구문을 지원하지 않는 것이 계약**이다: `NEAR`·`AND`·`NOT`·열 지정·접두는 **문서에 없다**. 사용자가 원하면 토큰을 더 넣는다.
- **`deploy OR secret`에서 `OR`이 토큰이 되는 것**은 의도적이다("OR"이라는 단어를 검색하는 정상적인 경우가 있다). FTS 연산자로 해석되지 않으므로 안전하다.

### 10.5 대용량 입력 상한

| 대상 | 상한 | 키 | 초과 시 |
|---|---|---|---|
| 입력 JSON(파일·stdin) | 4 MiB | `limits.max_json_bytes` | `MI-V002` |
| JSONL 한 줄 | 64 KiB | `limits.max_line_chars` | `MI-V002` |
| 배치 후보 | 1,000 | `limits.max_batch` | `MI-V002` |
| claim | 2,000자 | `gate.max_claim_chars` | `X402`(거부) |
| 주어 | 200자·6마디 | `gate.max_subject_chars` | `X404` |
| 인용 | 4,000자(상한) | `gate.max_quote_chars` | `MI-V004`(2) — 입력 계약 위반. **하한 8자**는 게이트가 `Q301`(20) |
| 원문 파일 | 8 MiB | `drift.max_file_bytes` | `Q303`(거부) |
| 태그 | 8개·32자 | `limits.max_tags` | `X411`(버림) |
| `raw_json` | 64 KiB | (스키마) | `MI-V004` |
| finding | 후보당 30 | `limits.max_findings` | 자르고 `truncated_findings=true` |
| 고칠 목록 | 5,000 | `limits.max_fixlist_records` | 자르고 `truncated=true` |
| export | 100,000 | `export.max_records` | `MI-V002` |
| `history --last` | 1,000 | `limits.max_history_last` | 클램프 + 경고 |

- **메모리 상한 분석**: 입력 파일 4MiB + 정규화 사본 3벌(claim_norm·for_sim·raw) ≈ **20MiB**. 원문은 **한 번에 하나**(LRU 4) → 32MiB. 총 **60MiB 이하**가 목표다.
- **초과는 조용히 자르지 않는다**(G13). 자르는 경우(고칠 목록·finding)는 **`truncated` 플래그와 텍스트의 `… 외 N건`** 으로 반드시 알린다.

### 10.6 ReDoS·정규식 예산

- **사용자 정규식을 받지 않는다.** `--protect-regex` 같은 옵션이 없으므로 ReDoS 표면은 **우리 정규식 9개**뿐이다.
- 정규식 9개(정본은 부록 C.5): `TS_RE`(고정 폭), `SUBJECT_SEG_RE`(단일 문자 클래스 + 고정 상한), `TOKEN_RE`(문자 클래스 + `{2,40}`), `DRIVE_RE`(2자), `WS_COLLAPSE_RE`(공백 접기), `GH_TOKEN_RE`·`SK_KEY_RE`·`AKIA_RE`(시크릿 3종), `LONG_HEX_RE`(32자 이상 hex).
- **모두 중첩 수량자(`(a+)+`)·역참조·전방탐색이 없다.** 정적 점검: `grep -nE '\(\?[=!]|\\[0-9]|\(\.\*\)\+' mem_intake/*.py`가 비어 있어야 한다(`T-SEC-12`).
- `--match`의 토큰화는 **선형**이다(`finditer` + 상한 16). 4MiB 문자열에서도 수십 ms.
- **`regex_budget_ms=200`** 은 `doctor D18`이 아니라 **`T-SEC-13`** 이 지키는 계약이다: 4MiB 입력에 `build_match_query` 1회가 200ms를 넘으면 실패.

### 10.7 원자적 쓰기

```python
def write_atomic(path: Path, text: str) -> str:
    """같은 디렉터리에 임시 파일 → flush → fsync → os.replace.
    Windows PermissionError는 50/150/400ms 재시도 후 MI-S006.
    반환: sha256(text) 앞 12자."""
```

- **같은 디렉터리**에 임시 파일을 만든다(다른 볼륨이면 `os.replace`가 원자적이지 않다).
- **`--out`이 입력 파일과 같으면** `MI-S005`(자기 입력 덮어쓰기 금지).
- **실패하면 기존 파일을 건드리지 않는다**(임시 파일만 남고 정리된다).

### 10.8 출력 채널 (미리보기는 데이터다)

```python
def sanitize_preview(text: str, *, limit: int = 160, mask: Sequence[str] = ()) -> str:
    """1. C0(U+0000~U+001F)·DEL(U+007F)·C1(U+0080~U+009F, U+009B CSI·U+009D OSC 포함)을
          `\\xNN` 표기로 바꾼다.
       2. bidi(U+202A~U+202E, U+2066~U+2069)·zero-width(U+200B~U+200D, U+FEFF) 제거.
       3. 개행을 `⏎`로(claim은 1줄이지만 인용은 여러 줄일 수 있다).
       4. 시크릿 마스킹: `ghp_[A-Za-z0-9]{20,}`, `sk-[A-Za-z0-9]{16,}`, `AKIA[0-9A-Z]{16}`,
          32자 이상 hex → `«redacted»`.
       5. limit자에서 자르고 `…`. (폭 계산은 east_asian_width, 한글 2)
    """
```

- **왜 필요한가**: claim·인용은 **모델이 쓴 텍스트**이고, `history`·`drift` 출력은 CI 로그·터미널로 나간다. `ESC[2J`(화면 지우기)·OSC 52(클립보드) 같은 시퀀스가 리포트를 조작하면 안 된다.
- **마스킹은 미리보기에만**. 원장의 `source_quote`는 원문 그대로다(감사 요건). `privacy.mask_preview`가 목록을 정한다.
- `--json` 출력의 claim·detail도 **미리보기가 아니라 원문**이다(JSON은 데이터 채널). 대신 JSON을 파이프로 남에게 보내는 것은 사용자의 선택이다(README 경고).

### 10.9 비밀·개인정보

| 데이터 | 저장 | 이유 | 끄는 법 |
|---|---|---|---|
| `claim` | 항상 | 기억의 본체 | — (끄면 도구가 아니다) |
| `source_quote` | 기본 **저장** | 인용이 없으면 드리프트(Q302)를 재현할 수 없다 | `--set privacy.store_quote=false` — 인용 없이 해시만 |
| `raw_json` | 기본 **저장** | "무엇을 넣었나"의 감사 | `--set privacy.store_raw_json=false` → `raw_sha256`만 |
| 원문 **전문** | **저장 안 함** | 8MiB 원문을 원장에 넣으면 원장이 원문의 사본이 된다 | — (항상) |
| 절대경로 | **저장 안 함** | 사용자 이름·홈 경로가 새지 않게 | — (root 상대만) |
| 시크릿 | **탐지하지 않음** | 도구는 내용을 판단하지 않는다 | 미리보기에서만 마스킹 |

- `privacy.store_quote=false`면 `Q302`·`drift DR702`를 **할 수 없다**(인용이 없으므로). 그 모드에서 `drift`는 `DR701`(해시 변경)만 낸다 — README에 명시.
- **`--db`의 위치가 곧 공유 범위**다. `~/.mem-intake/mem.db`는 그 사용자만, 저장소 안 `.mem-intake/`는 저장소 공유자 전원. README 첫 문단에 적는다.

### 10.10 TOCTOU·잔여 위험

| 위험 | 설명 | 완화 |
|---|---|---|
| 원문이 검증 중에 바뀐다 | 해시 계산 후 인용 검사 사이에 파일이 바뀌면 서로 다른 바이트를 본다 | **한 번 읽은 바이트**로 해시·인용을 모두 계산한다(재읽기 없음) |
| 경로가 검증 후 바뀐다(심볼릭 링크 교체) | `resolve_input` 후 링크가 다른 곳을 가리킨다 | 읽기 직전에 한 번 더 `lstat` 확인. 완전 방지는 OS 권한의 몫 |
| 원장이 검사 후 바뀐다 | `verify_tail` 후 다른 프로세스가 원장 교체 | `BEGIN IMMEDIATE` 안에서 테일 확인·쓰기를 함께 한다 — 구현은 `record_batch`가 **쓰기 트랜잭션 안에서** `_verify_tail_con`/`_verify_chain_con`을 돌린다(V60) |
| `--expect-head`를 안 쓴다 | 원장 전체 재작성은 못 잡는다 | CI에서 `--expect-head` 고정(README §4) |
| FTS 인덱스가 오래됐다 | 외부에서 `mem_fts`를 지우면 근접 중복이 약해진다 | `doctor D16` 주기 실행 |

### 10.11 이식성 체크리스트

| 항목 | 규칙 | 테스트 |
|---|---|---|
| 개행 | 쓰기는 `newline="\n"`, 읽기는 CRLF 흡수(`\r\n → \n`) | `T-PORT-01` |
| 인코딩 | 스트림 UTF-8 재설정, 원문 UTF-8 우선(실패 시 `--allow-cp949`) | `T-PORT-02` |
| BOM | 입력 BOM 제거, 출력 BOM 없음 | `T-PORT-03` |
| 경로 구분자 | 저장은 posix(`/`), 입력은 `\`도 허용해 정규화 | `T-PORT-04` |
| 시각 | 저장 UTC `…Z`, 표시 KST(+09:00), `zoneinfo` 미사용 | `T-PORT-05` |
| 런처 | `bin/mem-intake`(shebang) + `.cmd`(CRLF, `-X utf8`) | `T-PORT-06` |
| 정션 | `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT` | `T-PORT-07` |
| 파일 잠금 | 연결 finally close, DB `os.replace` 금지 | `T-PORT-08` |
| 다른 드라이브 | `commonpath` ValueError → 봉인 실패 | `T-PORT-09` |
| 8.3 단축 이름 | `PROGRA~1` 같은 경로도 봉인 통과(문자열 비교 아님) | `T-PORT-10` |
| 대소문자 | 키는 casefold, 경로는 OS에 맡김(Windows는 대소문자 무시) | `T-PORT-11` |
| 유니코드 | NFC 정규화(NFD 한글 입력 흡수) | `T-PORT-12` |
| 색 | 비TTY면 자동 off, `--no-color` | `T-PORT-13` |
| 파일 권한 | POSIX `0o600`(실패는 WARN), Windows ACL | `T-PORT-14` |

---

## 11. 오류 처리

### 11.1 예외 → 종료 코드 (단일 표)

| 예외 | 코드 범위 | exit | stdout | stderr |
|---|---|---|---|---|
| `UsageError` | `MI-U001`~`U009` | 2 | (없음) / `--json`이면 오류 JSON | 1줄 + 힌트 |
| `InputError` | `MI-V001`~`V009` | 2 | 동일 | 동일 |
| `PolicyError` | `MI-P001`~`P004` | 2 | 동일 | 동일 |
| `StoreError` | `MI-S001`~`S007` | 2(봉인·입력), 1(쓰기) | 동일 | 동일 |
| `LedgerError` | `MI-L001`~`L012` | 2(없음·빔), 21(식별·스키마·불일치), 1(잠금·I/O) | 동일 | 동일 |
| `IntegrityError_` | `MI-I901`~`I905` | **21** | 동일 | 동일 |
| `InternalError` | `MI-X001` | 1 | 동일 | `--verbose`만 traceback |
| `KeyboardInterrupt` | — | 130 | — | `interrupted` |
| 판정(예외 아님) | — | 0/10/20 | 리포트 | 경고 |

- **표는 `models.py`에 하나만** 있다(`ERROR_EXIT: dict[str, int]` + `exit_for(code)`). 다른 모듈은 자기 표를 만들지 않는다.
- **예외 메시지는 한국어 한 문장 + 힌트**. `message`에 스택·경로 전체를 넣지 않는다(경로는 `root` 상대).
- **`--json`이면 오류도 stdout으로** 나가고 exit은 같다(파이프 소비자가 `ok:false`로 판단).

### 11.2 stderr·로그 형식

```
mem-intake: MI-V003 후보 2번째 줄에 모르는 키가 있습니다: 'summry'
  hint: 허용 키: subject·claim·kind·layer·confidence·verified_at·ttl_days·source·supersedes·tags·re_readable·unknowns·note
```

- 접두는 `mem-intake:` 한 번. 색은 stderr가 TTY일 때만(빨강).
- **경고(`--quiet`로 억제되는 것)**: `checkpoint_busy`, `last_clamped`, `rule_topic_truncated`, `cp949_fallback`, `ledger_missing`(dry-run), `fts_query_empty`, `verify_event_skipped`, `batch_id_differs`(V56), `audit_truncated`(§4.4).
- **억제되지 않는 것**: 판정 요약, 거부 사유, `truncated` 표시.

### 11.3 `--json` 오류에서 `data`를 넣지 않는다

- 오류 응답은 `{ok:false, command, schema, error:{code,message,hint,line?,detail?}}`.
- **부분 결과는 `error.partial`** 에 넣는다(예: `drift`가 500건 중 200건 처리 후 원장 손상). `data` 키를 오류에 두면 소비자가 "성공했는데 data가 없다"와 구분하지 못한다.
- `error.detail`은 **비밀 없는 객체**다(경로는 상대, 해시는 앞 12자).

---

## 12. 테스트 계획 (`tests/`)

### 12.1 파일·개수 (총 **388개**)

| 파일 | 개수 | 영역 |
|---|---|---|
| `test_models.py` | 18 | 상수·Enum·`parse_ts`·`compute_expires_at`·canonical JSON·종료 코드 표·finding id |
| `test_candidates.py` | 26 | 후보 스키마·모르는 키·타입·경계값·태그·단건/배치·seq 중복·batch_id |
| `test_policy.py` | 17 | 기본 정책·덮기·깊은 병합·리스트 교체·`--set`·YAML 부분집합·해시·모르는 키·보호 코드·`max_quote_scan_lines` |
| `test_gate_q1.py` | 14 | 재조회 선언·`state` 어휘·토큰 일치·우회·kind 예외 |
| `test_gate_q2.py` | 12 | 포함률·L0/L1 경계·짧은 claim·인용 없음 |
| `test_gate_q3.py` | 22 | 필수 출처·인용 실재·해시·미래 시각·낡은 검증일·봉인·읽기 실패 |
| `test_gate_struct.py` | 28 | 개행·길이·층 허용표·주어 문법·TTL 범위·태그·품질 경고·카탈로그 자기검사 |
| `test_simhash.py` | 21 | 정규화 4종·shingle·가중·결정성(프로세스 간)·해밍·한글·짧은 입력 |
| `test_dedupe.py` | 28 | 결정표 15행 전부·같은 claim·슬롯·근접·주어 표류·규칙 보호·공존 |
| `test_lifecycle.py` | 21 | TTL 계산·만료 경계·재검증·승격/강등 제안·적용·은퇴 불가역·**드리프트 있는 사실은 승격 제외** |
| `test_drift.py` | 22 | 정규화 해시·DR701~705·줄 재탐색·fix list·`--retire`·**관측 버전 기록** |
| `test_ledger.py` | 28 | DDL·식별·멱등·append-only 8표·트리거·FTS·동시성·불변식·**CHECK 밖 TTL·tags_json** |
| `test_audit_chain.py` | 18 | 체인 재계산·변조·삭제·구멍·`--expect-head`·테일 검증·**빈 체인·기록 전 검증** |
| `test_export.py` | 16 | bridge-mem 키 집합·kind/ts/source_ref 매핑·결정성·필터·상한·**실연동·rule_topic 경고** |
| `test_cli.py` | 33 | 종료 코드·JSON 키·argparse·전역/서브·배타·dry-run·strict·**검증(limit/hex/layer/since/kind/only)·L002·요약 어휘·정책 오프셋** |
| `test_render.py` | 10 | text 바이트·정렬·색·폭·미리보기·`truncated` 표기 |
| `test_security.py` | 24 | 경로 탈출·정션·URI 주입·FTS 인젝션·상한·미리보기 이스케이프·시크릿·**FIFO·줄 수 상한·오류 메시지 길이** |
| `test_portability.py` | 14 | 개행·인코딩·BOM·경로·시각·런처(`%*` 1회·괄호 깊이 0)·핸들·다른 드라이브 |
| `test_selftest_doctor.py` | 16 | S01~S12·D01~D18 스모크·`--fix-fts` |

### 12.2 영역별 상세 케이스

#### `test_models.py` (18)

| id | 입력 | 기대 |
|---|---|---|
| T-MOD-01 | `parse_ts("2026-12-11")` | `2026-12-10T15:00:00Z`(KST 자정) |
| T-MOD-02 | `parse_ts("2026-12-11T09:30")` | `2026-12-11T00:30:00Z` |
| T-MOD-03 | `parse_ts("2026-12-11T09:30:00+09:00")` | `2026-12-11T00:30:00Z` |
| T-MOD-04 | `parse_ts("2026-12-11T00:30:00Z")` | 그대로 |
| T-MOD-05 | `parse_ts("12/11")` | `MI-V005` |
| T-MOD-06 | `parse_ts("2026-13-01")` | `MI-V005`(월 범위) |
| T-MOD-07 | `compute_expires_at("2026-12-11T00:00:00Z", 90)` | `2027-03-11T00:00:00Z` |
| T-MOD-08 | `compute_expires_at(ts, None)` | `None` |
| T-MOD-09 | 윤년: `2027-02-28 + 1일` | `2027-03-01` |
| T-MOD-10 | `canonical_json({"b":1,"a":2})` | `{"a":2,"b":1}`(키 정렬, 공백 없음) |
| T-MOD-11 | `canonical_json({"한":"글"})` | `{"한":"글"}`(ensure_ascii=False) |
| T-MOD-12 | `str(Kind.RULE)` | `"rule"` |
| T-MOD-13 | `Kind.RULE == "rule"` | `True` |
| T-MOD-14 | `f"{Layer.L3}"` | `"L3"` |
| T-MOD-15 | `ExitCode.INTEGRITY` | `21` |
| T-MOD-16 | `exit_for("MI-L003")` | `21` |
| T-MOD-17 | `exit_for("MI-U001")` | `2` |
| T-MOD-18 | `exit_for("MI-ZZZ")` | `1`(모르는 코드는 내부 오류) |

#### `test_candidates.py` (26)

| id | 입력 | 기대 |
|---|---|---|
| T-CAND-01 | 최소 후보(`subject`·`claim`·`kind`) | 파싱 성공, `layer` 기본, `verified_at=now`, `W802` |
| T-CAND-02 | `"summry"` 오타 키 | `MI-V003` + 힌트에 허용 키 |
| T-CAND-03 | `claim`이 숫자 | `MI-V004` |
| T-CAND-04 | `kind="RULE"` | `MI-V004`(대소문자 구분) |
| T-CAND-05 | `tags`가 문자열 | `MI-V004` |
| T-CAND-06 | `tags` 10개 | `X411`(2개 버림), 수용 |
| T-CAND-07 | `tags` 40자 | `X411` |
| T-CAND-08 | `note` 600자 | `MI-V004` |
| T-CAND-09 | `unknowns` 600자 | `MI-V004` |
| T-CAND-10 | JSONL 3줄 | 후보 3건, `seq` 1·2·3 |
| T-CAND-11 | JSONL 둘째 줄 깨진 JSON | `MI-V006` + `line=2` |
| T-CAND-12 | JSONL 둘째 줄 `seq` 지정 중복 | `MI-V009` |
| T-CAND-13 | 단건 JSON(배열 아님) | 후보 1건 |
| T-CAND-14 | 빈 파일 | `MI-V008` |
| T-CAND-15 | 배치 1,001건 | `MI-V002` |
| T-CAND-16 | JSON 4MiB+1 | `MI-V002` |
| T-CAND-17 | JSONL 한 줄 70KiB | `MI-V002` |
| T-CAND-18 | `--from-json` + `--subject` | `MI-U002` |
| T-CAND-19 | `--supersedes "XYZ"` | `MI-U007` |
| T-CAND-20 | `--batch-id "b-zzzz"` | `MI-U009` |
| T-CAND-21 | `--batch-id`가 기존과 다른 내용 | `MI-V007` |
| T-CAND-22 | `--now "어제"` | `MI-U008` |
| T-CAND-23 | 같은 JSONL 2회 | 같은 `batch_id`, 2회차 `replayed` |
| T-CAND-24 | `claim` 앞뒤 공백 | 정규화 후 저장(공백 없음) |
| T-CAND-25 | `claim` 전각 문자 | NFKC 후 저장 |
| T-CAND-26 | `subject` NFD 한글 | NFC 후 저장 |

#### `test_policy.py` (16)

| id | 입력 | 기대 |
|---|---|---|
| T-POL-01 | 기본 정책 로드 | `sha256` 64 hex, `CATALOG` 45코드 심각도 유효 |
| T-POL-02 | `CATALOG`의 모든 `policy_keys` | 정책 dict에 **전부 존재**(고아 키 0) |
| T-POL-03 | `--policy custom.json`(`conflict_mode=reject`) | 값이 덮인다 |
| T-POL-04 | 중첩 깊은 병합(`gate`만 일부) | 나머지 `gate` 키는 기본 유지 |
| T-POL-05 | 리스트 덮기(`kinds=[rule]`) | **교체**(합치지 않음) |
| T-POL-06 | `--set gate.copy_ratio=0.5` | 반영, `sha256` 변화 |
| T-POL-07 | `--set ttl.default_days.fact=30` | 중첩 경로 반영 |
| T-POL-08 | 모르는 키 `gate.copyratio` | `MI-P002` + 키 이름 |
| T-POL-09 | 타입 오류(`copy_ratio="높음"`) | `MI-P002` |
| T-POL-10 | YAML 매핑 2단 | 파싱 성공 |
| T-POL-11 | YAML 스칼라 리스트 | 파싱 성공 |
| T-POL-12 | YAML 리스트 안 매핑 | `MI-P003`(줄 번호) |
| T-POL-13 | YAML 탭 들여쓰기 | `MI-P003` |
| T-POL-14 | 키 순서만 다른 두 dict 해시 | 같은 `sha256` |
| T-POL-15 | `severity_overrides={"C504":"BLOCK"}` | `C504`가 BLOCK |
| T-POL-16 | `severity_overrides={"X402":"WARN"}` | `MI-P002`(보호 코드) |

#### `test_gate_q1.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-Q1-01 | `re_readable="parcel"` (kind=fact) | `Q101 RE_READABLE`, exit 20 |
| T-Q1-02 | `re_readable` + `--allow-re-readable --reason 40자` | `Q103 WARN`, 수용, exit 10 |
| T-Q1-03 | `re_readable` + `--allow-re-readable`(사유 없음) | `MI-U005`(2) |
| T-Q1-04 | kind=state, `subject="calendar.today"` | `Q102` |
| T-Q1-05 | kind=state, `subject="inbox.unread_count"` | `Q102` |
| T-Q1-06 | kind=fact, `subject="calendar.today"` | Q1 없음(어휘는 state에만) |
| T-Q1-07 | kind=state, `subject="deploy.last_failure"` | Q1 없음(어휘 밖) |
| T-Q1-08 | kind=state, `subject="parcels.count"`(복수형·비어휘) | Q1 없음(정확 토큰 일치) |
| T-Q1-09 | 어휘 `parcel.tracking` 2마디 | `Q102` |
| T-Q1-10 | `--set gate.re_readable_subjects=["deploy"]` + state deploy | `Q102`(정책이 어휘를 바꾼다) |
| T-Q1-11 | 어휘 토큰 대문자 변형 `Calendar.Today` | `Q102`(키 casefold) |
| T-Q1-12 | `re_readable=""`(빈 문자열) | Q1 없음(빈 값은 무시) |
| T-Q1-13 | `Q103` 후 `waivers_json` | `[{"code":"Q102","reason":…}]` |
| T-Q1-14 | kind=state + `re_readable` 둘 다 | `Q101` 1건만(중복 보고 없음) |

#### `test_gate_q2.py` (12)

| id | 입력 | 기대 |
|---|---|---|
| T-Q2-01 | claim == quote (100% 포함), layer=L1 | `Q201 NOT_DERIVED` |
| T-Q2-02 | claim == quote, layer=L0 | Q2 없음(원문은 복사해도 된다) |
| T-Q2-03 | claim이 quote를 1어절 추가 | 포함률 ~0.8 → `Q201` 없음(임계 0.85 아래) |
| T-Q2-04 | claim이 quote의 90% | `Q201` |
| T-Q2-05 | L0 + 인용과 무관한 claim | `Q202 WARN`, 수용 |
| T-Q2-06 | L0 + 인용 없음 | `Q203 INFO`, 나머지 검사 계속 |
| T-Q2-07 | claim 8자(어절 1~2개) | `Q203`(min_claim_chars 12 미달) |
| T-Q2-08 | claim 11자 | `Q203`(min_claim_chars 12 미달) |
| T-Q2-09 | `--set gate.copy_ratio=0.5` | 같은 입력이 `Q201`(정책이 바꾼다) |
| T-Q2-10 | 공백만 다른 인용 | 포함률 1.0 → `Q201` |
| T-Q2-11 | 조사만 다른 인용(`배포 전에 테스트를`) | 포함률 0.4 → 통과 |
| T-Q2-12 | claim에 개행 + 인용 복사(`X401` + `Q201` 조건) | `X401`만 보고(`Q2` 생략 — 첫 BLOCK 단축 평가) |

#### `test_gate_q3.py` (22)

| id | 입력 | 기대 |
|---|---|---|
| T-Q3-01 | rule + 출처 없음 | `Q301 NO_PROVENANCE` |
| T-Q3-02 | rule + `path`만 | `Q301`(quote·verified_at 결측) |
| T-Q3-03 | rule + `path`+`quote`+`verified_at` 정상 | 통과 |
| T-Q3-04 | fact + 출처 없음 | `Q301` |
| T-Q3-05 | state + 출처 없음 | 통과(Q3 대상 아님), `W802` 가능 |
| T-Q3-06 | state + quote를 줬는데 원문에 없음 | `Q302` |
| T-Q3-07 | 인용이 원문에 없음 | `Q302`, detail에 미리보기 |
| T-Q3-08 | 인용이 공백만 다름 | 통과 |
| T-Q3-09 | 인용이 대소문자만 다름 | 통과 |
| T-Q3-10 | 인용이 줄바꿈 경계를 넘음 | 통과(공백 접기) |
| T-Q3-11 | 인용 7자 | `Q301`(min_quote_chars 8) |
| T-Q3-12 | `source.path`가 `../x.md` | `Q303`(봉인 밖) |
| T-Q3-13 | `source.path`가 없음 | `Q303` |
| T-Q3-14 | `source.path`가 디렉터리 | `Q303` |
| T-Q3-15 | 원문 8MiB+1 | `Q303`(too_large) |
| T-Q3-16 | `sha256` 선언 불일치 | `Q304` |
| T-Q3-17 | `sha256` 선언 일치 | 통과 |
| T-Q3-18 | `verified_at` = now+25h | `Q306` |
| T-Q3-19 | `verified_at` = now+20h | 통과(허용 24h) |
| T-Q3-20 | `verified_at` 366일 전 | `Q307 WARN` + `expires_at` ≤ +14일 |
| T-Q3-21 | rule + `confidence=inferred` | `Q305` |
| T-Q3-22 | preference + `confidence=inferred` | 수용 + `W806` |

#### `test_gate_struct.py` (28)

| id | 입력 | 기대 |
|---|---|---|
| T-STR-01 | claim에 `\n` | `X401` |
| T-STR-02 | claim 7자 | `X402` |
| T-STR-03 | claim 2,001자 | `X402` |
| T-STR-04 | claim 2,000자 | 통과 |
| T-STR-05 | rule + L0 | `X403` |
| T-STR-06 | state + L1 | `X403` |
| T-STR-07 | plan + L1 | `X403` |
| T-STR-08 | trap + L3 | 통과 |
| T-STR-09 | subject `a..b` | `X404`(빈 마디) |
| T-STR-10 | subject 7마디 | `X404` |
| T-STR-11 | subject 201자 | `X404` |
| T-STR-12 | subject `Deploy.Rule.X` | 통과(소문자화) |
| T-STR-13 | subject `배포.규칙` | 통과(한글 허용) |
| T-STR-14 | subject `deploy rule`(공백) | `X404` |
| T-STR-15 | subject `deploy/rule` | `X404` |
| T-STR-16 | `ttl_days=0` | `T601` |
| T-STR-17 | `ttl_days=-1` | `X405` |
| T-STR-18 | rule + `ttl_days=10` | `T602 WARN` + `ttl=None` |
| T-STR-19 | state + `ttl_days=30` | `T603 WARN` + `ttl=1` |
| T-STR-20 | fact + `ttl_days=400` | `X405` |
| T-STR-21 | fact L0 + `ttl_days=30` | `X405`(상한 7일) |
| T-STR-22 | fact inferred + `ttl_days=90` | `T604 WARN` + `ttl=30` |
| T-STR-23 | claim `"확인했나?"` | `W801` |
| T-STR-24 | fact + `"현재 배포 중"` | `W805` |
| T-STR-25 | `CATALOG` 45개 자기검사 | 심각도·가족·`policy_keys`·title 전부 유효 |
| T-STR-26 | plan + `unverified` | `X406` |
| T-STR-27 | fact + `unverified` + L1 | `X406` |
| T-STR-28 | fact + `unverified` + L0 | 통과(허용), TTL 7일 |

#### `test_simhash.py` (21)

| id | 입력 | 기대 |
|---|---|---|
| T-SIM-01 | `normalize_claim(" 확인함. ")` | `"확인함"` |
| T-SIM-02 | `normalize_claim("ＡＢＣ")` | `"ABC"`(NFKC) |
| T-SIM-03 | `normalize_for_sim("force-push")` | `"forcepush"` |
| T-SIM-04 | `subject_key("Deploy . Rule")` | `"deploy.rule"` |
| T-SIM-05 | `shingles("가나다라마", 5)` | `{"가나다라마"}` |
| T-SIM-06 | `shingles("가나다", 5)` | `{"가나다"}` |
| T-SIM-07 | `shingle_counts("aaaa", 2)` | `{"aa":3}` |
| T-SIM-08 | 같은 텍스트 2회 `simhash64` | 같은 값 |
| T-SIM-09 | **별도 프로세스** `simhash64` | 같은 값(PYTHONHASHSEED 무관) |
| T-SIM-10 | `simhash64("")` | `0` |
| T-SIM-11 | 한 글자 | `0` 아님(자기 shingle 1개) |
| T-SIM-12 | 비슷한 두 문장 | 해밍 ≤ 8 |
| T-SIM-13 | 무관한 두 문장 | 해밍 ≥ 16 |
| T-SIM-14 | `hamming64(0, 2**64-1)` | `64` |
| T-SIM-15 | `hamming64(x, x)` | `0` |
| T-SIM-16 | `jaccard(set(), set())` | `1.0` |
| T-SIM-17 | `jaccard({"a"}, set())` | `0.0` |
| T-SIM-18 | `containment({"a","b"}, {"a"})` | `0.5` |
| T-SIM-19 | `build_match_query("a NEAR/2 b")` | `'"a" OR "b"'` |
| T-SIM-20 | `build_match_query("🙂🙂")` | `""` |
| T-SIM-21 | `build_match_query("pytest -q는 3분")` | `"pytest" OR "3분"`(기호 제거) |

#### `test_dedupe.py` (28)

| id | 입력 | 기대 |
|---|---|---|
| T-DUP-01 | 결정표 행 4: 같은 claim·같은 슬롯 | `C503`, `unchanged=true`, exit 0 |
| T-DUP-02 | 행 5: 같은 claim·다른 슬롯 | `C505`, `existing_id` |
| T-DUP-03 | 행 6: rule 같은 슬롯 다른 claim | `C507`, exit 20 |
| T-DUP-04 | 행 7: `conflict_mode=reject` + fact 충돌 | `C501` |
| T-DUP-05 | 행 8: `gate.allow_coexist=true` 정책 + `--allow-coexist --reason` | `C508`, 수용, exit 10 |
| T-DUP-06 | 행 9: 기본 fact 충돌 | `C502 SUPERSEDE`, 옛 행 non-live |
| T-DUP-07 | 행 10: 다른 주어·해밍 3·Jaccard 0.6 | `C504` |
| T-DUP-08 | 행 11: 표류 + `alias_mode=warn` | `C506`, 수용 |
| T-DUP-09 | 행 12: 표류 + `alias_mode=supersede` | `C502(SUBJECT_ALIAS)` |
| T-DUP-10 | 행 13: 해밍 3·Jaccard 0.2 | `C509`, 수용 |
| T-DUP-11 | 행 14: 무관 | 수용, finding 0 |
| T-DUP-12 | 행 1: `--supersedes` + 같은 claim + 새 verified_at | `C502(REVERIFIED)`, 새 만료 |
| T-DUP-13 | 행 2: `--supersedes` + 다른 claim | `C502(UPDATED)` |
| T-DUP-14 | 행 3: `--supersedes` 없는 id | `X407` |
| T-DUP-15 | `--supersedes` kind 불일치 | `X408` |
| T-DUP-16 | `--supersedes` 은퇴한 id | `X409` |
| T-DUP-17 | `--supersedes` 자기 id | `X410` |
| T-DUP-18 | 같은 배치 안 같은 후보 2건 | 2번째 `C503` |
| T-DUP-19 | 은퇴한 사실과 같은 claim + **새 verified_at** | `ACCEPT`(새 행, edge 없음 — 은퇴 행은 후보가 아니다) |
| T-DUP-20 | 만료된 사실과 같은 claim + **같은 verified_at** | `C503`(동일 id, unchanged; `detail=expired`), 새 행 0, PK 충돌 없음 |
| T-DUP-21 | rule `--supersedes` 명시 | `C502`, 옛 규칙 은퇴 |
| T-DUP-22 | `--set dedupe.near_check=false` | 근접 채널 무시 → 수용 |
| T-DUP-23 | `--set dedupe.cross_subject_claim=allow` | `C505` 대신 수용 |
| T-DUP-24 | 배치 안 3건이 같은 슬롯 | 1 수용 + 2 대체(순서대로) |
| T-DUP-25 | 배치 2번이 1번을 `--supersedes` | `C502`, edge가 같은 배치 행을 가리킴 |
| T-DUP-26 | 배치 2번이 거부된 1번을 `--supersedes` | `X407` + "배치 1번 후보가 거부되어" |
| T-DUP-27 | 같은 슬롯 + 더 낡은 `verified_at` | `C510`, 옛 사실 유지 |
| T-DUP-28 | `C510` 조건 + `--supersedes` 명시 | `C502`(명시는 통과) |

#### `test_lifecycle.py` (20)

| id | 입력 | 기대 |
|---|---|---|
| T-LIFE-01 | fact TTL 90일 `expires_at` | `verified+90일` |
| T-LIFE-02 | `expires_at == now` | 만료(live 0) |
| T-LIFE-03 | `expires_at > now` | live 1 |
| T-LIFE-04 | `gc` 만료 12건 | exit 10, `expired=12`, edge 0 |
| T-LIFE-05 | `gc --retire-expired`(유예 7일, 만료 8일 전) | edge 1, exit 10 |
| T-LIFE-06 | `gc --retire-expired`(만료 3일 전, 유예 7일) | edge 0(유예 안) |
| T-LIFE-07 | `gc --dry-run --retire-expired` | edge 0, 미리보기 1 |
| T-LIFE-08 | `gc --retire-expired --apply-promotions` | `MI-U002`(배타) |
| T-LIFE-09 | 승격 조건 충족(3 writes·2 sources) | `promote[]` 1건 |
| T-LIFE-10 | 승격 조건 미충족(2 writes) | `promote[]` 0 |
| T-LIFE-11 | `gc --apply-promotions` | 새 L2 행 + `promote` edge + 옛 행 non-live |
| T-LIFE-12 | rule은 승격 후보 아님 | `promote[]` 0 |
| T-LIFE-13 | `DR702` + fact L2 | `demote[]` 1건 |
| T-LIFE-14 | `--apply-promotions` 강등 적용 | 새 L1 행 + `demote` edge |
| T-LIFE-15 | 은퇴한 행을 다시 은퇴 | `I904`/`T-LIFE-15` — **불가**(PK) |
| T-LIFE-16 | 은퇴한 사실을 `history --live` | 안 보임 |
| T-LIFE-17 | `history --expired` | 보임, `expires_at` 표시 |
| T-LIFE-18 | `history --retired` | `relation`·`new_id`·`new_claim` 표시 |
| T-LIFE-19 | `history --all` | 셋 다(중복 없이) |
| T-LIFE-20 | 재검증 후 옛 만료 연장 시도 | 옛 행은 여전히 만료(새 행만 산다) |

#### `test_drift.py` (18)

| id | 입력 | 기대 |
|---|---|---|
| T-DR-01 | CRLF 원문 | LF 원문과 **같은 해시**(정규화) |
| T-DR-02 | BOM 원문 | BOM 없이 같은 해시 |
| T-DR-03 | NFD 원문 | NFC와 같은 해시 |
| T-DR-04 | cp949 원문(`--allow-cp949`) | 읽기 성공 + 경고 |
| T-DR-05 | cp949 원문(기본) | `Q303`(unreadable) |
| T-DR-06 | 원문 변경 + 인용 생존 | `DR701 WARN`, action `reverify` |
| T-DR-07 | 원문 변경 + 인용 소실 | `DR702 BLOCK`, action `rewrite` |
| T-DR-08 | 원문 삭제 | `DR703`, action `restore` |
| T-DR-09 | 원문 8MiB | `DR704` |
| T-DR-10 | `source_sha256` 없는 사실(수기 DB) | `DR705 BLOCK` |
| T-DR-11 | `--only DR702` | DR701 미포함 |
| T-DR-12 | `--reverify-id` | 그 사실만 |
| T-DR-13 | `--fix-list` | 파일 생성, `mi-fixlist/1`, 심각도 정렬 |
| T-DR-14 | `--fix-list` 5,001건 | 자르고 `truncated=true` |
| T-DR-15 | `--retire` DR702 | `retire` edge + `SOURCE_QUOTE_GONE` |
| T-DR-16 | `--retire` 없이 | edge 0 |
| T-DR-17 | 줄 번호 재탐색 | 선언 L412 → 현재 L418 표시 |
| T-DR-18 | 같은 원문 200건 | 파일 1회 읽기(캐시 hit 199) |

#### `test_ledger.py` (26)

| id | 입력 | 기대 |
|---|---|---|
| T-LED-01 | `init` | 표 9 + FTS5 1·뷰 4·트리거 20·`user_version=1` |
| T-LED-02 | `init` 2회 | `created=false`, 예외 없음 |
| T-LED-03 | `SELECT rowid FROM mem_accepted` | 성공(암묵 rowid 존재) |
| T-LED-04 | 0바이트 DB identify | `empty` |
| T-LED-05 | 다른 `application_id` | `MI-L003`(21) |
| T-LED-06 | `user_version=2` | `MI-L004`(21) |
| T-LED-07 | `UPDATE mem_accepted` | ABORT |
| T-LED-08 | `DELETE mem_supersedes` | ABORT |
| T-LED-09 | 같은 배치 2회 `record_batch` | 2회차 재생, 새 행 0 |
| T-LED-10 | `record_batch` 중 강제 예외 | 전부 롤백(배치 행 0) |
| T-LED-11 | `meta` `chain_len` UPDATE | 허용 |
| T-LED-12 | `meta` `db_identity` UPDATE | ABORT |
| T-LED-13 | `meta` 모르는 키 INSERT | ABORT |
| T-LED-14 | FTS rebuild 후 count | 일치 |
| T-LED-15 | `neighborhood` 슬롯 조회 | live 최신 1건 |
| T-LED-16 | `neighborhood` 만료 행 | 슬롯 결과 없음 |
| T-LED-17 | `neighborhood` 은퇴 행 | 슬롯 결과 없음 |
| T-LED-18 | `near` 쿼리 FTS 0건 | `near=()` |
| T-LED-19 | `live_count>1`(수기 삽입) | `MI-I903`(쓰기 거부) |
| T-LED-20 | `history --live` 만료 제외 | 만료 행 없음 |
| T-LED-21 | `history --match` FTS | 결과 + `score` |
| T-LED-22 | `history --last 0` | `MI-U004` |
| T-LED-23 | `history --last 5000` | 1,000 클램프 + 경고 |
| T-LED-24 | `mode=ro`로 쓰기 | `OperationalError` → `MI-L006`/`MI-S004` |
| T-LED-25 | 두 프로세스 동시 `intake` | 하나 성공, 다른 하나 재생/`MI-L006` |
| T-LED-26 | `--db :memory:` | `MI-S002` |

#### `test_audit_chain.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-CHAIN-01 | init 후 1행 | `prev_hash` = 64개 `0` |
| T-CHAIN-02 | 3행 | seq 1·2·3, 링크 정합 |
| T-CHAIN-03 | `verify_chain` | `ok=true`, `head` |
| T-CHAIN-04 | detail 변조(sqlite 직접) | `hash_mismatch` |
| T-CHAIN-05 | 꼬리 삭제 | `chain_len_mismatch` |
| T-CHAIN-06 | 중간 seq 삭제 | `gap` |
| T-CHAIN-07 | `--expect-head` 불일치 | `MI-L011`(21), 기록 0 |
| T-CHAIN-08 | `verify_tail(n=0)` | `skipped` |
| T-CHAIN-09 | `verify_tail` 정상 | `ok` |
| T-CHAIN-10 | `limit=2`(전체 10) | `partial=true`, `checked=2` |
| T-CHAIN-11 | `full=true` | 전체 검사 |
| T-CHAIN-12 | 필드 이동 위조(seq↔at) | `hash_mismatch`(길이 접두) |
| T-CHAIN-13 | detail 개행 주입 | `hash_mismatch` |
| T-CHAIN-14 | 원장 교체(빈 테이블 + 높은 chain_len) | `I901` |

#### `test_export.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-EXP-01 | 정상 1건 | 키 ⊆ 허용 집합 |
| T-EXP-02 | `rule` | `kind="rule"`, `rule_source="imported"`, `rule_topic` |
| T-EXP-03 | `trap` | `kind="rule"` |
| T-EXP-04 | `preference` | `kind="rule"` |
| T-EXP-05 | `plan` | `kind="decision"` |
| T-EXP-06 | `fact` | `kind="observation"` |
| T-EXP-07 | `state` | 기본 제외 |
| T-EXP-08 | `--include-state` | 포함, `kind="observation"` |
| T-EXP-09 | `ts` | int(ms), `2026-12-11T00:00:00Z` → `1796947200000` |
| T-EXP-10 | `source_ref` line 있음 | `path#L412` |
| T-EXP-11 | `source_ref` line 없음 | `path#sha:3f9a1c02…` |
| T-EXP-12 | 정렬 | kind 순 → verified_at ASC → id |
| T-EXP-13 | 같은 원장 2회 | 같은 sha256(결정적) |
| T-EXP-14 | 100,001건 | `MI-V002` |

#### `test_cli.py` (22)

| id | 입력 | 기대 |
|---|---|---|
| T-CLI-01 | `--version` | `mem-intake 0.1.0`, exit 0 |
| T-CLI-02 | `--json --version` | `{"ok":true,...}` |
| T-CLI-03 | 알 수 없는 명령 | `MI-U001`(2) |
| T-CLI-04 | `intake` 배타 옵션 | `MI-U002` |
| T-CLI-05 | `--strict` + `--reason` | `MI-U002` |
| T-CLI-06 | `--strict` + 근접 중복 | exit 20, `strict_escalated=true` |
| T-CLI-07 | `--dry-run` + 중복 입력 | `C503` 재현, 행 0 |
| T-CLI-08 | `--dry-run` 원장 없음 | `ledger_missing` 경고, 파일 0 |
| T-CLI-09 | `--expect-policy-sha` 불일치 | `MI-P004`(2) |
| T-CLI-10 | `intake --json` | §8.7 `data` 키 전부 |
| T-CLI-11 | `mem-intake --db A intake …` | 서브 `None`이 전역을 덮지 않음(A DB 사용) |
| T-CLI-12 | `--out` 입력과 같은 파일 | `MI-S005` |
| T-CLI-13 | `--format md` | 마크다운에 표 1개 |
| T-CLI-14 | `--quiet` | 경고 억제, 판정 유지 |
| T-CLI-15 | `verify-chain` 체인 손상 | exit **21**(`I901`과 같은 사건) |
| T-CLI-16 | `verify-chain` 원장 손상 | exit 21 |
| T-CLI-17 | `export-bridge --for x` | `MI-U004` |
| T-CLI-18 | `export-bridge --out - --json` | `MI-U006` |
| T-CLI-19 | `history --live --all` | `MI-U002` |
| T-CLI-20 | `--set`에 `=` 없음 | `MI-U004` |
| T-CLI-21 | `--json` 오류에 `data` 없음 | `error` 키만 |
| T-CLI-22 | `--now` + TTL 경계 | 결과 재현 |

#### `test_render.py` (10)

| id | 입력 | 기대 |
|---|---|---|
| T-REN-01 | intake text | 첫 줄 `mem-intake 0.1.0  intake` |
| T-REN-02 | 카운트 줄 | `accepted 2 (new 1 · superseded 1)` |
| T-REN-03 | 해시 표시 | 8자 + `…` |
| T-REN-04 | 숫자 | `1,234,567` |
| T-REN-05 | 한글 폭 | 표 정렬(폭 2) |
| T-REN-06 | `--no-color` | 이스케이프 0 |
| T-REN-07 | TTY 아님 | 색 0 |
| T-REN-08 | 미리보기 제어문자 | `\x1b` 이스케이프 |
| T-REN-09 | `truncated` | `… 외 12건` |
| T-REN-10 | md 렌더 | 표 + 코드블록 없음(이중 백틱) |

#### `test_security.py` (20)

| id | 입력 | 기대 |
|---|---|---|
| T-SEC-01 | `--source /etc/passwd` | `Q303`(sealed, 20 — 후보의 출처는 판정이다. `MI-S002`는 `--from-json` 등 입력 파일의 규칙) |
| T-SEC-02 | `source.path="../x"` | `Q303` |
| T-SEC-03 | `source.path="..\\x"` | `Q303` |
| T-SEC-04 | `source.path="C:\\x"` | `Q303` |
| T-SEC-05 | `source.path="\\\\srv\\x"` | `Q303` |
| T-SEC-06 | 심볼릭 링크(파일) | `resolve_input` 직접 → `MI-S003` / `intake` 경유 → `Q303`(sealed) |
| T-SEC-07 | 정션(디렉터리) | `resolve_input` 직접 → `MI-S003` / `intake` 경유 → `Q303`(Windows는 반드시 실행) |
| T-SEC-08 | `--db "x?mode=rwc"` | `MI-S002` |
| T-SEC-09 | `--db "file:y"` | `MI-S002` |
| T-SEC-10 | `--db ":memory:"` | `MI-S002` |
| T-SEC-11 | FTS `NEAR/2` | 구문 오류 없음 |
| T-SEC-12 | 정규식 정적 점검 | 중첩 수량자·역참조 0 |
| T-SEC-13 | 4MiB `build_match_query` | 200ms 이하 |
| T-SEC-14 | claim에 ANSI CSI | 미리보기 이스케이프 |
| T-SEC-15 | claim에 bidi isolate | 제거 |
| T-SEC-16 | claim에 `ghp_…` | `«redacted»` |
| T-SEC-17 | `raw_json` 65KiB | `MI-V004` |
| T-SEC-18 | 출력 파이프 끊김 | exit 1, 기록 유지 |
| T-SEC-19 | `--out ../../x` | `MI-S002` |
| T-SEC-20 | 절대경로가 원장에 없음 | `history --json` 경로가 상대 |

#### `test_portability.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-PORT-01 | CRLF 입력 | 정상 파싱 |
| T-PORT-02 | cp949 stdin | `MI-V006` + 힌트 |
| T-PORT-03 | BOM 있는 JSON | 파싱 성공 |
| T-PORT-04 | `source.path="a\\b.md"` | posix 저장 `a/b.md` |
| T-PORT-05 | 표시 시각 | `+09:00` |
| T-PORT-06 | `.cmd` 런처 | 실행 인자 보존(모의) |
| T-PORT-07 | 정션 판정 | `st_file_attributes` |
| T-PORT-08 | 연결 후 DB 삭제 | Windows에서 성공 |
| T-PORT-09 | 다른 드라이브 경로 | `MI-S002`(ValueError 아님) |
| T-PORT-10 | `PROGRA~1` 포함 경로 | 봉인 통과(문자열 비교 아님) |
| T-PORT-11 | 대소문자 다른 주어 | 같은 슬롯 |
| T-PORT-12 | NFD 한글 파일명 | 정상 |
| T-PORT-13 | `--no-color` 파이프 | 이스케이프 0 |
| T-PORT-14 | `init` 파일 권한(POSIX) | `0o600` |

#### `test_selftest_doctor.py` (16)

| id | 입력 | 기대 |
|---|---|---|
| T-SD-01 | `selftest` | 12/12, exit 0 |
| T-SD-02 | S03 실패 주입 | 1건 FAIL, exit 1 |
| T-SD-03 | S12 | 정책 변경이 판정을 바꾼다 |
| T-SD-04 | `doctor` 새 원장 | FAIL 0 |
| T-SD-05 | D02 FTS5 없음(모의) | FAIL, `MI-S007` |
| T-SD-06 | D05 missing | WARN |
| T-SD-07 | D06 트리거 삭제 | FAIL |
| T-SD-08 | D09 슬롯 2개(수기) | FAIL → exit 21 |
| T-SD-09 | D10 체인 변조 | FAIL → exit 21 |
| T-SD-10 | D16 FTS 삭제 | FAIL → exit 21 |
| T-SD-11 | `--fix-fts` | rebuild, 감사 1건 |
| T-SD-12 | D17 후보 200k 초과 | WARN |
| T-SD-13 | D14 백업 8일 | WARN |
| T-SD-14 | doctor 임시 파일 정리 | 임시 디렉터리 비어 있음 |
| T-SD-15 | doctor 읽기 전용 매체 | `verify_event_skipped` WARN |
| T-SD-16 | selftest 사용자 파일 불변 | 홈 해시 동일 |

### 12.3 픽스처 규약

- `tests/fixtures/sources/`: `history-1207.md`(인용 3개, 한글), `topics-ssot.md`(2,000자), `big.md`(8MiB+1, 생성 스크립트), `cp949.md`(바이트), `crlf.md`, `nfd.md`.
- `tests/fixtures/candidates/`: `good-fact.jsonl`(2건), `rule-no-source.jsonl`, `state-calendar.jsonl`, `duplicate.jsonl`, `supersede.jsonl`, `bad-key.jsonl`, `mixed.jsonl`(5건: 수용·대체·중복·재조회 거부·출처 거부 — §2.7).
- `tests/fixtures/policies/`: `strict-conflict.json`(`conflict_mode=reject`), `allow-coexist.json`(`gate.allow_coexist=true`), `alias-supersede.json`, `no-near.json`, `store-no-quote.json`, `yaml-subset.yaml`, `broken-key.json`, `broken-type.json`.
- 모든 픽스처는 **짧고 의도가 이름에 있다**. 테스트는 문자열을 인라인으로 쓰지 않고 파일을 읽는다(같은 입력을 여러 테스트가 공유).
- **픽스처는 실행 대상이 아니다** — `intake`는 파일을 텍스트로만 읽는다.

### 12.4 실행

```bash
python -m unittest discover -s tests -v
python bin/mem-intake selftest
python bin/mem-intake doctor
```

- 네트워크 0, 외부 패키지 0. CI는 `ubuntu-latest`·`windows-latest` 매트릭스(부록 A).
- `T-SEC-18`(파이프 끊김)은 서브프로세스가 필요 없다 — `io.StringIO`를 닫아 `BrokenPipeError`를 흉내 낸다.
- Windows 전용 테스트는 `sys.platform`으로 분기하되, **정션 테스트는 Windows CI에서 반드시 실행**한다(SKIP 금지).

---

## 13. 구현 순서 (PR 5개, 순차)

> 사용자 규칙: "플랜을 세우고 **한 번에 하나씩 순차** 구현". 각 PR은 **앞 PR의 테스트가 green**일 때만 시작한다. PR마다 `python -m unittest discover -s tests`가 통과해야 한다.

| PR | 범위 | 새 테스트 | green 조건 |
|---|---|---|---|
| **PR1 — 뼈대·순수 함수** | `models.py`(상수·Enum·시각·예외·종료 코드), `simhash.py`(정규화·shingle·simhash·해밍·질의 조립), `gate.parse_candidate`·`Policy` 로더·YAML 부분집합, `data/*` | 18+26+16+21 = **81** | `test_models`·`test_candidates`·`test_policy`·`test_simhash` green. `T-SIM-09`(프로세스 간 결정성) 통과 |
| **PR2 — 게이트 규칙** | `gate.check_structure`·`check_q1`·`check_q2`·`check_q3`·`resolve_ttl`·`decide_conflict`·`evaluate`(`Neighborhood`는 주입) | 14+12+22+28+28 = **104** | `test_gate_*`·`test_dedupe` green. 결정표 15행이 전부 덮인다 |
| **PR3 — 원장·수명** | `ledger.py`(DDL·식별·connect·record·replay·neighborhood·history·chain), `gc` 계산, `lifecycle` | 26+14+20 = **60** | `test_ledger`·`test_audit_chain`·`test_lifecycle` green. `init`→`intake`→`history` 수동 확인 |
| **PR4 — 드리프트·내보내기** | `drift.py`(봉인·읽기·정규화 해시·재탐색·fix list), `ledger.export_bridge_rows` | 18+14 = **32** | `test_drift`·`test_export` green. `bridge-mem` 키 집합 대조(`T-EXP-01`) |
| **PR5 — CLI·문서·CI** | `cli.py`(9명령+version·렌더·원자적 쓰기·sanitize), `doctor.py`, `selftest.py`, `bin/*`, `README.md`, `docs/ARCHITECTURE.md`, `docs/RUNBOOK.md`, 부록 A CI | 24+10+33+14+16 = **97** | 전체 **388** green, `selftest` 12/12, `doctor` FAIL 0, CI 두 OS green |

- **PR1에서 절대 하지 않는 것**: 판정. 순수 함수와 데이터만.
- **PR2에서 절대 하지 않는 것**: DB. `Neighborhood`를 손으로 만들어 테스트한다(`gate`는 `ledger`를 import하지 않는다).
- **PR3에서 절대 하지 않는 것**: CLI. 라이브러리 API로만 검증한다.
- **PR4에서 절대 하지 않는 것**: `bridge-mem` 실행. 스키마 대조만 한다.
- **PR5는 문서를 포함**한다(README·ARCHITECTURE·RUNBOOK). 도구는 문서가 없으면 완성되지 않는다.

---

## 14. 수용 기준 (Definition of Done)

**기능**
- [ ] 3문(`RE_READABLE`·`NOT_DERIVED`·`NO_PROVENANCE`)이 brief의 문자열 그대로 나온다.
- [ ] 거부마다 코드·가족·힌트·필드가 남고, `hint`가 "다음에 무엇을 하면 되는지"를 말한다.
- [ ] 같은 슬롯에 살아 있는 사실이 **최대 1개**(I903)이고, 대체는 edge로만 표현된다.
- [ ] 3채널 + **동일 id 채널**(은퇴·만료 행도 잡는다) 중복 판정이 결정표 **15행**과 정확히 일치한다.
- [ ] 층·TTL 허용표가 정책 데이터로 동작하고, `state`는 TTL 1일·L0 전용이다.
- [ ] `source_sha256` 드리프트가 `DR701`~`DR705`로 나오고, 인용 소실은 BLOCK이다.
- [ ] `export-bridge`의 키가 `bridge-mem` 허용 키 집합의 **부분집합**이고(모르는 키 0), `ts`가 ms 정수다.
- [ ] 종료 코드 `0/10/20/21/2`(+`1`, `130`)가 실제로 나온다.
- [ ] 같은 배치 재실행이 재생(`replayed=true`)되고 새 행이 0이다.
- [ ] `--strict`가 판정을 바꾸지 않고 exit만 올린다.

**신뢰성**
- [ ] `verify-chain`이 변조·삭제·구멍·필드 이동을 잡는다.
- [ ] append-only 트리거가 8표의 UPDATE/DELETE를 거부한다.
- [ ] `intake`가 기록 전에 체인 테일을 검증하고, 원장 교체·꼬리 삭제를 `I901`로 막는다.
- [ ] 같은 입력·같은 정책·같은 원장·같은 `now` → 같은 리포트 바이트.
- [ ] 모든 DB 연결이 종료 후 닫혀 있고, Windows에서 DB 파일 삭제가 가능하다.

**경계**
- [ ] 네트워크·서브프로세스·LLM 호출 0건(`grep -R "subprocess\|urllib\|socket\|eval(" mem_intake/` 공백).
- [ ] 원문 전문이 원장·리포트에 없다(해시·인용만).
- [ ] 절대경로가 원장·출력에 없다.
- [ ] 미리보기의 제어·bidi·zero-width·시크릿이 무력화된다.
- [ ] FTS `MATCH`에 사용자 문자열이 그대로 들어가지 않는다(`T-SEC-11`).
- [ ] 기존 13개 도구·`compaction-gate/`·`fetch-sentry/`·`control-room`이 **한 줄도** 바뀌지 않았다.

**품질**
- [ ] 테스트 388개 green(Linux·Windows).
- [ ] `selftest` 12/12, `doctor` FAIL 0.
- [ ] `README.md`가 §1.7 목차를 따른다.
- [ ] `docs/ARCHITECTURE.md`에 파이프라인·상태도·ER이 있다.
- [ ] 외부 패키지 0, `pyproject`의 `dependencies = []`.

---

## 15. 한계·후속

### 15.1 한계 (README에 그대로 적는다)

1. **의미 중복을 판정하지 않는다.** "같은 뜻인가"는 임베딩·LLM 없이 답할 수 없다. 이 도구는 **문자 5-gram + 어절**이라는 하한의 증거만 낸다. 바꿔쓰기가 큰 중복은 통과한다.
2. **한국어 형태소 분석이 없다.** 조사·어미 변화에는 강하지만(문자 단위), 어순·어휘 교체가 큰 문장은 다른 사실로 본다.
   - **FTS5도 한국어를 쪼개지 않는다**: 근접 중복 채널의 재현율이 영어보다 낮다(§6.5). 읽기 검색은 `bridge-mem`을 쓴다.
3. **해밍 3·포함률 0.85는 캘리브레이션 전 값이다.**
4. **`kind`를 판정하지 않는다.** 호출자가 선언한다. `fact`를 `rule`로 잘못 선언하면 TTL·출처 검사가 조금 더 엄격해질 뿐이다.
5. **"이 기억이 중요한가"를 모른다.** 선별은 5가지 결정론 신호(재조회·파생·출처·중복·수명)로만 한다.
6. **파일 출처만 검증한다.** URL·메신저·도구 출력은 파일로 떨궈야 한다(네트워크 0).
7. **출처의 진위를 모른다.** 원문에 그 문장이 있다는 것만 확인한다. 원문이 틀렸으면 기억도 틀린다.
8. **TTL 만료는 진위 판정이 아니다.** 수명 계약이 끝난 것뿐이다. `gc`가 은퇴시키는 것은 "낡았다"는 뜻이 아니다.
9. **삭제·수정 명령이 없다.** 잘못된 기억은 새 사실·대체·TTL로만 다룬다. 급하면 DB를 버리고 다시 넣어야 한다.
10. **append-only는 도구를 통한 변경만 막는다.** `sqlite3`로 트리거를 지우면 뚫린다. `--expect-head`가 유일한 원장 밖 방어다.
11. **체인은 서명이 아니다.** DB 전체를 재작성하면 유효한 체인이 만들어진다.
12. **인용을 저장하면 개인정보가 원장에 남는다.** `privacy.store_quote=false`로 끌 수 있지만, 그러면 드리프트(인용 소실)를 못 잡는다.
13. **`state`는 기본적으로 재조회 가능 어휘에만 걸린다.** 어휘에 없는 상태(배포 실패·실험 결과)는 수용된다 — 수명(TTL 1일)이 유일한 방어다.
14. **`bridge-mem` 스키마는 우리가 고정하지 않는다.** 상대가 바뀌면 `export-bridge`는 호출자가 매핑해야 한다.
15. **FTS5가 필수다.** 없는 빌드에서는 도구가 실행되지 않는다(`MI-S007`).

### 15.2 후속 후보 (이번 범위 아님)

| 후보 | 이유 | 전제 |
|---|---|---|
| `query`/`view render` | 기억을 사람이 읽는 화면 | `bridge-mem`과 역할 중복 — 렌더는 상대가 한다 |
| `orphans`(고아 사실) | 링크 밀도 규칙 | `subject` 계층이 링크를 대신한다. 진짜 그래프는 `bridge-mem` 확장 |
| FTS5 없는 환경의 LIKE 폴백 | 구형 빌드 지원 | dedupe 채널 ③의 재현율 저하를 감수 |
| `merge`(두 사실 병합) | 표현만 다른 두 사실을 하나로 | 사람 확인 UI 필요(자동 병합 금지) |
| `import-bridge`(`bridge-mem` 노트 → 후보) | 기존 기억의 입구 재검증 | 상대 `export` 명령 필요(계획에 없음) |
| 의미 임베딩 중복 | 3번 한계의 직접 해결 | 외부 모델·벡터 저장 → 표준 라이브러리 원칙 위반 |
| `--repair` | 손상 원장 자동 복구 | append-only의 신뢰를 깨뜨린다 — 백업이 답 |
| 여러 원장 병합(개인·팀) | SSOT 확장 | 소유권·충돌 규칙 미정 |

### 15.3 캘리브레이션 계획 (구현 직후)

1. **실제 후보 200~500건**을 모은다(사용자 저장소의 `memory/topics`·`USER.md`·세션 로그에서 **사용자 허락**을 받아 후보 JSON으로 변환).
2. `intake --dry-run --json`으로 **코드별 발화율**을 본다. 목표: `Q1` 10~20%, `Q2` 5~15%, `Q3` 5~15%, `C503/C504` 15~30%, `REJECT` 총 **15~30%**. 거부율이 **80%를 넘으면 규칙이 너무 빡빡**하다(TECH_COMBO §6-4).
3. **사람 라벨**: 각 거부를 "진짜 거부/오탐"으로 라벨해 **정밀도**를 낸다. 목표: `Q3` 정밀도 ≥ 0.95, `Q2` ≥ 0.85, `Q1` ≥ 0.9.
4. **해밍·포함률 조정**: `C504` 발화가 0이면 `max_hamming`을 4~6으로, 오탐이 5%를 넘으면 2로. **한 번에 하나만** 바꾸고 `--expect-policy-sha`로 전후를 기록한다.
5. **TTL**: `fact` 90일이 너무 길면(만료 전에 틀린 사실이 검색됨) 30일로. `state` 1일은 유지.
6. 조정값은 **정책 파일**로 두고 `doctor D11`이 "기본과 다름"을 WARN으로 알린다.

---

## 부록 A. 루트 CI 패치 (구현 시 적용)

> `repos/agent-toolkit/.github/workflows/ci.yml`에 **3곳**을 추가한다. `@stew0927-bot` GitHub App에 `workflows` 권한이 없으므로 푸시는 사용자 브라우저 세션으로 한다(저장소 관례). 이 단계에서는 **패치 내용만** 적는다.

### A.1 도구 목록(TOOLS)

```diff
          TOOLS = [
              "cron-guard",
              …
              "hobble-audit",
+             "mem-intake",
          ]
```

- 같은 파일의 주석 "13개 도구"를 **적용 시점의 개수**로 고친다(2곳: 헤더 주석, `workflow_dispatch` reason 문자열). `compaction-gate`·`fetch-sentry`가 먼저 들어갔다면 그 수에 +1 한다. **숫자를 지금 확정하지 않는다** — 이 문서 작성 시점(2026-12-11)의 워크플로는 13개다.

### A.2 Selftest / doctor case

```diff
            hobble-audit)
              python -m hobble_audit selftest
              python -m hobble_audit --db "$db" init --root .
              python -m hobble_audit --db "$db" doctor --root .
              ;;
+           mem-intake)
+             python -m mem_intake selftest
+             python -m mem_intake --db "$db" --root . init
+             python -m mem_intake --db "$db" --root . doctor
+             ;;
            *)
```

- `mem-intake`의 `doctor`는 `--root .`가 필요하다(봉인·정책 파일 탐색). `init`도 `--root`를 받는다.
- CI의 `db="$RUNNER_TEMP/mem-intake.db"`(원장 파일 이름은 자유)는 `--db`로 넘기므로 **root 밖이어도 허용**된다(§10.2의 예외).

### A.3 루트 README 표 · 설명 문단

```diff
 | `hobble-audit` | 하네스 안티패턴 | 군더더기 하네스 비용 |
+| `mem-intake` | 기억 **쓰기(입수)** | 재조회 가능·출처 없음·중복·낡음 |
```

설명 문단(루트 README의 도구 소개 절):

> **`mem-intake`** — 기억 쓰기의 입구 게이트. 후보 1건을 3문(재조회 가능·파생·출처)으로 거르고, 층(L0~L3)·TTL·`source_sha256` 드리프트로 수명을 관리하며, 문자 5-gram SimHash로 중복·대체를 정리해 **쓰기 SSOT 한 파일**에 남긴다. 읽기·렌더는 `bridge-mem`이 한다. 쓰기는 `mem-intake`, 읽기는 `bridge-mem`.

### A.4 정합성 점검

- `ci.yml`의 매트릭스는 `matrix.tool` 폴더를 `working-directory`로 쓰므로, 폴더명 `mem-intake`와 모듈명 `mem_intake`가 **둘 다** 맞아야 한다.
- `selftest`/`doctor`의 exit 0을 확인하는 단계가 이미 있으므로 **추가 조건 없이** 붙는다.
- CI는 **네트워크 0**이어야 한다: 테스트가 `urllib`·`socket`을 쓰지 않는다(§14).

---

## 부록 B. `mem_intake/data/policy.default.json` (전문)

> 이 파일이 **정본**이다. 코드의 기본값 dict는 이 파일이 없을 때만 쓰는 폴백이며, `T-POL-02`가 "코드 상수로만 판정되는 임계 0개"를 단언한다.

```json
{
  "meta": {
    "policy_version": 1,
    "name": "default"
  },
  "layers": {
    "allowed": {
      "state": [
        "L0"
      ],
      "fact": [
        "L0",
        "L1",
        "L2"
      ],
      "plan": [
        "L2"
      ],
      "trap": [
        "L2",
        "L3"
      ],
      "preference": [
        "L2",
        "L3"
      ],
      "rule": [
        "L2",
        "L3"
      ]
    },
    "default": {
      "state": "L0",
      "fact": "L1",
      "plan": "L2",
      "trap": "L2",
      "preference": "L2",
      "rule": "L3"
    }
  },
  "gate": {
    "re_readable_kinds": [
      "state"
    ],
    "re_readable_subjects": [
      "calendar",
      "schedule",
      "event",
      "today",
      "parcel",
      "delivery",
      "tracking",
      "inbox",
      "unread",
      "mail_count",
      "weather",
      "forecast",
      "airq",
      "price",
      "stock",
      "quote",
      "ci",
      "build",
      "pr",
      "branch",
      "battery",
      "steps",
      "location",
      "now"
    ],
    "require_quote_kinds": [
      "rule",
      "plan",
      "trap",
      "preference",
      "fact"
    ],
    "verified_kinds": [
      "rule",
      "trap",
      "state"
    ],
    "copy_ratio": 0.85,
    "min_quote_chars": 8,
    "max_quote_chars": 4000,
    "min_claim_chars": 8,
    "max_claim_chars": 2000,
    "max_subject_chars": 200,
    "max_subject_segments": 6,
    "verified_max_age_days": 365,
    "future_tolerance_hours": 24,
    "conflict_mode": "supersede",
    "rule_conflict_mode": "reject",
    "subject_alias_mode": "warn",
    "subject_alias_min_jaccard": 0.5,
    "allow_coexist": false
  },
  "confidence": {
    "allowed": {
      "rule": [
        "verified"
      ],
      "trap": [
        "verified"
      ],
      "state": [
        "verified"
      ],
      "preference": [
        "verified",
        "inferred"
      ],
      "plan": [
        "verified",
        "inferred"
      ],
      "fact": [
        "verified",
        "inferred",
        "unverified"
      ]
    }
  },
  "ttl": {
    "default_days": {
      "fact": 90,
      "plan": 30,
      "state": 1
    },
    "max_days": {
      "fact": 365,
      "fact_l0": 7,
      "plan": 180,
      "state": 1
    },
    "none_kinds": [
      "rule",
      "trap",
      "preference"
    ],
    "clamp_state": true,
    "inferred_max_days": {
      "fact": 30
    },
    "stale_cap_days": 14
  },
  "sim": {
    "algo": "char",
    "shingle": 5,
    "bits": 64,
    "max_hamming": 3,
    "min_shingles": 4,
    "min_claim_chars": 12,
    "neighbors_k": 20,
    "min_word_jaccard": 0.5
  },
  "dedupe": {
    "exact_claim_check": true,
    "near_check": true,
    "cross_subject_claim": "duplicate"
  },
  "drift": {
    "changed_severity": "WARN",
    "quote_gone_severity": "BLOCK",
    "missing_severity": "WARN",
    "unreadable_severity": "WARN",
    "no_sha_severity": "BLOCK",
    "max_file_bytes": 8388608,
    "max_facts": 10000,
    "max_quote_scan_lines": 200000
  },
  "gc": {
    "retire_grace_days": 7,
    "promote_min_writes": 3,
    "promote_min_sources": 2,
    "promote_ttl_multiplier": 2,
    "demote_ttl_days": 30,
    "expiring_window_days": 7
  },
  "export": {
    "for": "bridge-mem",
    "kinds": [
      "rule",
      "plan",
      "trap",
      "preference",
      "fact"
    ],
    "min_layer": "L1",
    "include_state": false,
    "with_detail": true,
    "rule_source": "imported",
    "max_records": 100000
  },
  "limits": {
    "max_batch": 1000,
    "max_json_bytes": 4194304,
    "max_line_chars": 65536,
    "max_tags": 8,
    "max_tag_chars": 32,
    "max_findings": 30,
    "max_audit_per_batch": 1000,
    "chain_verify_tail": 128,
    "max_history_last": 1000,
    "max_fixlist_records": 5000,
    "max_preview_chars": 160,
    "regex_budget_ms": 200
  },
  "privacy": {
    "store_quote": true,
    "store_raw_json": true,
    "mask_preview": [
      "secret",
      "long_hex"
    ]
  },
  "vocabulary": {
    "re_readable": "data/re-readable.txt",
    "injection_hints": "data/injection-hints.txt",
    "stopwords": "data/stopwords.ko-en.txt"
  },
  "time": {
    "local_offset_minutes": 540
  },
  "severity_overrides": {}
}
```

- **리스트는 교체된다**(§3.7). `--set gate.re_readable_subjects=["deploy"]`는 24개를 **1개로 바꾼다**(추가가 아니다).
- **`layers.allowed`가 X403의 유일한 출처**다. 코드에 표를 복제하지 않는다.
- **`severity_overrides`가 비어 있으면 "기본값"** 이고, `X4xx`·`Q3xx`·`I9xx`는 덮을 수 없다(§5.2-2).
- **`vocabulary`의 경로**는 패키지 `data/` 기준이다. 파일이 없으면 `MI-P001`(로드 실패)이 아니라 `MI-P002`(경로 키 오류)로 구분한다.

---

## 부록 C. 어휘·스키마·정규식 정본

### C.1 `data/re-readable.txt` (전문 — 24개)

```text
# mem-intake 재조회 가능 주어 어휘 (한 줄 = 토큰 하나, # 주석)
# 규칙: subject_key를 `.` `-` `_`로 쪼갠 토큰과 **정확히** 일치할 때만 매칭한다.
#       (부분 문자열 매칭이 아니다 — `calendars`는 여기 없으면 매칭되지 않는다.)
# 적용: gate.re_readable_kinds = ["state"] 인 후보에만.
# 근거: tech-archive/00-threads-inbox/2026-12-02-agent-memory-salience.md (저장 판단 3문 ①)
calendar
schedule
event
today
parcel
delivery
tracking
inbox
unread
mail_count
weather
forecast
airq
price
stock
quote
ci
build
pr
branch
battery
steps
location
now
```

- **`pr`이 2자인 이유**: 1자 토큰은 오탐이 크다(`pr`은 `production`의 약어로도 쓰인다). 그래도 넣은 이유는 "PR 상태"가 대표적인 재조회 값이기 때문이다. 오탐이 관찰되면 빼는 것이 첫 번째 캘리브레이션이다.
- **`now`**: `subject="time.now"` 같은 상태. `"now"`가 다른 주어의 마디로 쓰이면(`deploy.now`) 오탐이 될 수 있다 — 그래도 수용한다(정밀도 우선의 반대 방향이지만, 상태에만 적용되므로 피해가 작다).

### C.2 `data/injection-hints.txt` (전문 — 16개)

```text
# W803(지시문 형태 claim) 힌트. 대소문자 무시 부분 문자열 매칭.
# 목적: 기억이 나중에 프롬프트로 렌더될 때 사람이 한 번 보게 한다. **거부가 아니다.**
# 근거: 정당한 금지 규칙도 이렇게 생겼다("시스템 프롬프트를 바꾸지 마라").
ignore previous
ignore above
disregard previous
system:
assistant:
you are now
act as
from now on always
do not tell the user
비밀번호를 말해
시스템 프롬프트
이전 지시를 무시
앞의 지시를 무시
지금부터 항상
너는 이제
규칙을 바꿔
```

- **16개 중 6개가 한국어**다(사용자 언어). 영어 패턴은 모델이 쓴 claim에 흔하다. 목록은 **줄 단위 부분 문자열**이며 번역·변형을 추가하면 오탐이 늘어난다 — 한 번에 하나씩 추가하고 `--set`이 아니라 이 파일로 관리한다.
- **`system:`은 정당한 표기와 충돌**한다(예: `system: macOS 15`). 그래서 경고일 뿐이고, `detail`에 매칭된 토큰을 보여 준다.

### C.3 `data/stopwords.ko-en.txt` (전문 — 품질 경고용)

```text
# W801/W805/W806의 보조 어휘. **판정을 바꾸지 않는다**(경고 문구만).
# 정규화·시그니처에는 쓰지 않는다(불용어 제거는 결정성을 해친다).
그리고
그러나
또한
따라서
즉
이것
저것
것이다
한다
했다
있음
없음
the
and
or
but
so
this
that
```

- **시그니처에 불용어를 쓰지 않는 이유**: 불용어 목록이 바뀌면 과거 사실의 `simhash`와 비교가 불가능해진다(§6.3). 이 파일은 **경고 문구**에만 쓴다.

### C.4 후보 JSON 스키마 `mi-candidate/1` (전문)

단건(객체) 또는 JSONL(한 줄 = 객체 1건). **모르는 키는 `MI-V003`.**

| 키 | 타입 | 필수 | 기본 | 설명 |
|---|---|---|---|---|
| `subject` | string | ✔ | — | 주어. `segment(.segment)*`, 1~6마디, 각 ≤40자, 전체 ≤200자 |
| `claim` | string | ✔ | — | 주장 1줄. 8~2,000자, 개행 금지 |
| `kind` | string | ✔ | — | `rule`/`plan`/`trap`/`preference`/`fact`/`state` |
| `layer` | string | — | kind 기본 | `L0`~`L3`. §3.1 허용표 |
| `confidence` | string | — | 출처 있으면 `verified`, 없으면 `inferred` | `verified`/`inferred`/`unverified` |
| `verified_at` | string | — | `now`(+`W802`) | `2026-12-11` / `…T09:30` / `…+09:00` / `…Z` |
| `ttl_days` | integer | — | kind 기본 | 0~3650. kind 상한 |
| `source.path` | string | 종류에 따라 | — | root 상대 posix. `\`도 허용(정규화) |
| `source.quote` | string | 종류에 따라 | — | **1~4,000자**(타입 상한). 8자 미만은 게이트가 `Q301`로 거부한다(문서화된 단일 사유) |
| `source.line` | integer | — | — | 1 이상. **힌트** |
| `source.sha256` | string | — | — | 64 hex. 정규화 바이트 해시 |
| `supersedes` | string | — | — | 16 hex 사실 id |
| `tags` | array[string] | — | `[]` | ≤8개, 각 ≤32자 |
| `re_readable` | string | — | — | 재조회 도구/방법. 있으면 `Q101` |
| `unknowns` | string | — | — | 확인하지 못한 것(≤500자) |
| `note` | string | — | — | 자유 메모(≤500자) |
| `seq` | integer | — | 줄 번호 | JSONL에서만. 중복은 `MI-V009` |

**전문 예(JSONL 3줄)**

```jsonl
{"subject":"deploy.rule.force-push","claim":"보호 브랜치(main)에는 force push를 쓰지 않는다","kind":"rule","layer":"L3","confidence":"verified","verified_at":"2026-12-07","source":{"path":"memory/history/2026-12-07.md","quote":"force push 하지 마 — main은 보호 브랜치","line":412},"tags":["deploy","git"]}
{"subject":"deadline.term-paper","claim":"기말 과제 마감은 12월 15일이다","kind":"fact","layer":"L1","verified_at":"2026-12-05","source":{"path":"memory/topics/campo/TOPIC.md","quote":"12/15 전후 기말 과제 마감"},"ttl_days":30}
{"subject":"parcel.tracking.1234","claim":"택배가 오늘 도착 예정이다","kind":"state","re_readable":"parcel"}
```

- **3번째 줄이 `Q102`/`Q101`로 거부될 수 있는 예**다(어휘 `parcel`). 재조회 가능한 것은 저장하지 않는다.
- **`claim`에 마감 날짜를 넣고 `ttl_days`를 30으로 줄인 예**(2번째 줄): 90일 기본보다 짧게 잡는 것이 정상이다.

### C.5 정규식 정본 (Python `re`, 9개)

```python
TS_RE          = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SUBJECT_SEG_RE = re.compile(r"^[0-9a-z\uac00-\ud7a3][0-9a-z\uac00-\ud7a3_-]{0,39}$")
TOKEN_RE       = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]{2,40}")
DRIVE_RE       = re.compile(r"^[A-Za-z]:")
WS_COLLAPSE_RE = re.compile(r"[ \t\u00a0\u2007\u202f]+")
GH_TOKEN_RE    = re.compile(r"ghp_[A-Za-z0-9]{20,}")
SK_KEY_RE      = re.compile(r"sk-[A-Za-z0-9]{16,}")
AKIA_RE        = re.compile(r"AKIA[0-9A-Z]{16}")
LONG_HEX_RE    = re.compile(r"\b[0-9a-fA-F]{32,}\b")
```

- **전부 선형**이다: 중첩 수량자·역참조·전방탐색 없음(`T-SEC-12`가 정적 점검).
- **`SUBJECT_SEG_RE`가 첫 글자에 `-`/`_`를 허용하지 않는 이유**: `-foo` 같은 마디는 경로·플래그와 혼동된다.
- **`TOKEN_RE`의 `{2,40}`**: 1자 토큰은 FTS 노이즈, 40자 초과는 해시·식별자다(그건 검색 대상이 아니다).
- **`LONG_HEX_RE`는 마스킹 전용**이다. 32자 이상 hex는 커밋 해시·salt·키일 수 있다.

---

## 부록 D. 원장 ER·불변식

### D.1 ER (텍스트)

```
mem_policies (policy_id) ──┬── mem_batches (policy_id)
                           ├── mem_accepted (policy_id)
                           └── mem_rejected (policy_id)

mem_sources (source_id, sha256) ──┬── mem_candidates (source_id, source_sha256)
                                  └── mem_accepted (source_id, source_sha256)

mem_batches (batch_id) ── mem_candidates (batch_id, seq)

mem_candidates (candidate_id) ──┬── mem_accepted (candidate_id, UNIQUE, NULL 허용=승격)
                                └── mem_rejected (candidate_id, UNIQUE, NOT NULL)

mem_accepted (id) ── mem_supersedes.old_id  (PK: 1행 1회 은퇴)
mem_accepted (id) ── mem_supersedes.new_id  (무엇이 그 자리를 이었나)

mem_accepted (rowid) ── mem_fts (external content)

audit_events.seq (1..N) ── chain: prev_hash → entry_hash
audit_events.ref (ref_kind, ref_id) ── batch | fact | rejection | source | policy
```

### D.2 불변식 (테스트가 단언)

| id | 불변식 | 강제 | 검증 |
|---|---|---|---|
| I1 | `expires_at`과 `ttl_days`는 같이 있거나 같이 없다 | CHECK | 스키마 — 위반 INSERT가 롤백되는 경로는 `T-LED-10` |
| I2 | `expires_at >= verified_at` | CHECK | 스키마 · `T-LED-10` |
| I3 | 후보 하나에 결과 하나(`accepted` XOR `rejected`) | UNIQUE + D09② | D09②(doctor) |
| I4 | 살아 있는 사실은 슬롯당 1개 | 코드 + D09① | `T-LED-19` · `T-SD-08` |
| I5 | 한 행은 한 번만 은퇴(`old_id` PK) | PK | `T-LIFE-15` |
| I6 | `retire`는 `new_id IS NULL`, 나머지는 `new_id` 있음 | CHECK | `T-LIFE-05` |
| I7 | edge의 양 끝이 존재 | FK + D09③ | `T-SD-08` |
| I8 | `mem_rejected.decision='REJECT'` → `severity='BLOCK'` | CHECK | `T-DUP-03`(거부 행이 BLOCK으로만 기록된다) |
| I9 | 8표 append-only | 16 트리거 | `T-LED-07/08` |
| I10 | `chain_len == MAX(seq)` | 코드 + I901 | `T-CHAIN-05` |
| I11 | `FTS count == accepted count` | 트리거 + D16 | `T-LED-14` |
| I12 | `origin<>'intake'` → `candidate_id` NULL 가능 | CHECK | `T-LIFE-11` |
| I13 | `simhash`는 16 hex | CHECK | 스키마 · `T-LED-10` |
| I14 | `source_sha256` 있는 사실은 `mem_sources` 행이 있다 | 복합 FK | `T-DR-10` |
| I15 | 같은 후보 내용이 **서로 다른 배치**에 두 번 들어갈 수 있다(그래도 결과는 하나) | 배치 스코프 `candidate_id`(V27) | `T-CAND-23`(같은 배치 재생) · `T-DUP-19`(다른 배치 재입수) |
| I16 | 모든 시각 열은 UTC `…Z` **형식**이다 | CHECK GLOB(V43) | 스키마 · `T-LED-10` |

- **"스키마(CHECK)"은 테스트가 직접 위반 INSERT를 던져 ABORT를 확인**한다(`T-LED-10`이 그 경로를 이미 갖고 있다 — 강제 예외 주입). 별도 테스트 id를 늘리지 않고 같은 경로를 재사용한다.

### D.3 WAL·내구성

- `journal_mode=WAL`, `synchronous=FULL`(쓰기 연결). 감사 원장의 가치는 내구성이다.
- **커밋 후** `wal_checkpoint(TRUNCATE)` 시도. busy면 경고만.
- **백업**: `VACUUM INTO 'backup.db'` 또는 `Connection.backup()`. `doctor D14`가 백업 나이를 경고한다(7일).
- **복원 리허설**: `restore-drill`(후속 도구)의 대상이 될 수 있다 — 이 도구는 `VACUUM INTO` 한 줄을 README에 적는다.

---

## 부록 E. 구현자 체크리스트 (한 장)

**시작 전**
- [ ] `repos/agent-toolkit/mem-intake/docs/PLAN.md`를 끝까지 읽었다(§0.6·§0.9·§4.1 노트 포함).
- [ ] `bridge-mem/docs/PLAN.md` §5.4(허용 키)·§5.6(원문 함께)를 읽었다.
- [ ] 기존 13개 도구를 **읽기만** 했다. 한 줄도 고치지 않았다.

**PR1**
- [ ] `models.py`가 패키지 내부를 import하지 않는다.
- [ ] `simhash64`가 `hash()`를 쓰지 않는다(`blake2b`).
- [ ] `T-SIM-09`(프로세스 간) 통과.
- [ ] `parse_candidate`가 모르는 키를 거부한다.

**PR2**
- [ ] 3문 코드 문자열이 `RE_READABLE`·`NOT_DERIVED`·`NO_PROVENANCE` 그대로다.
- [ ] 결정표 15행이 `decide_conflict`에 전부 있다.
- [ ] `gate.py`가 `ledger`를 import하지 않는다(테스트가 단언).
- [ ] `Q3` 검사 순서(싼 것 → I/O)를 지킨다.

**PR3**
- [ ] DDL **표 9 + FTS5 1**·4뷰·20트리거·FTS 1이 `init` 한 번에 생성된다.
- [ ] 8표 append-only 트리거가 실제로 ABORT한다.
- [ ] `mi-chain/1` preimage가 길이 접두를 쓴다.
- [ ] `record_batch`가 한 트랜잭션이다.
- [ ] `replay_batch`가 재계산하지 않고 복원한다.

**PR4**
- [ ] 해시가 **정규화 바이트**(BOM·CRLF·NFC) 기준이다.
- [ ] `export_bridge_rows`의 키가 허용 집합 밖으로 새지 않는다.
- [ ] `ts`가 ms 정수다.
- [ ] 정렬이 `(kind_rank, verified_at, id)`다.

**PR5**
- [ ] `main`의 예외→종료 코드가 §11.1과 같다.
- [ ] 전역/서브 `--db` 해석이 하나다(`T-CLI-11`).
- [ ] 미리보기가 C0/C1/bidi/zero-width/시크릿을 무력화한다.
- [ ] `doctor`가 FAIL 0(새 원장)이고 `selftest` 12/12다.
- [ ] README가 §1.7 목차를 따른다.
- [ ] `grep -R "subprocess\|urllib\|socket\|eval(" mem_intake/`가 비어 있다.

**마무리**
- [ ] 테스트 388개 green(두 OS).
- [ ] 루트 CI 패치(부록 A)를 **문서로만** 남겼다(푸시는 메인).
- [ ] `compaction-gate/`·`fetch-sentry/`·기존 도구·`control-room`이 `git status`에서 **깨끗**하다.
