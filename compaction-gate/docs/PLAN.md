# compaction-gate 구현 계획 (v1.1 확정 계약)

> **한 줄**: 압축은 **"성공"으로 끝난다** — 요약이 6슬롯을 채웠는지, 각 줄이 원문에 근거하는지, 금액·날짜·경로·금지 규칙이 살아남았는지, 같은 요약을 다시 압축하는 루프에 빠졌는지 아무도 검사하지 않는다. `compaction-gate`는 세션 압축 산출물(원문 + 요약 + 이전 요약)을 **입력으로 받아** 그 네 가지를 결정론으로 판정하고, 판정·근거·정책 해시를 **SQLite WAL 원장 + 해시 체인**에 남기는 오프라인 게이트다. 압축을 **대신하지 않는다**. 요약은 모델이 쓰고, 이 도구는 **통과시키지 않을 이유**를 찾는다.
>
> **근거(1차, `repos/tech-archive/` 문서 6건 — 2026-12-11 조사)**:
> - `00-threads-automation-inbox/2026-12-05-spec-compaction-slots.md` — 6슬롯(`GOAL·CONSTRAINTS·PROGRESS·DECISIONS·OPEN·NEXT`) 압축 스펙과 **줄 단위 근거 검증**.
> - `00-threads-inbox/2026-12-02-compaction-policy-folding.md` — 400K 윈도·13K 버퍼, 폴딩 vs 컴팩션, **2회 초과 압축 중단**, 최근 30% 원문 보존, 첫 3개 메시지 유지, 이전 요약 병합.
> - `00-threads-automation-inbox/2026-12-05-context-compression-llmlingua.md` — 압축 가능한 것은 **검색 문맥뿐**(대화·제약은 압축 대상이 아님) → 손실 검사의 존재 이유.
> - `01-agents-and-orchestration/2026-11-30-headroom-token-compression.md` — 보내기 전 압축은 **다른 층**이다(이 도구는 저장된 압축 산출물을 본다).
> - `00-threads-inbox/2026-12-02-agent-memory-ssot.md` — 숫자·출처 보존 규칙, 쓰기 SSOT.
> - `00-threads-automation-inbox/2026-12-05-hierarchical-memory-l0-l3.md` — L2 시나리오 요약 = 압축 슬롯과 같은 발상.
>
> 근거(2차): `repos/agent-toolkit/docs/TECH_COMBO_2026-12-11.md` §3.1·§5.1 — 후보 9개 중 **1위(9.05점)** 로 선정된 도구의 조사 스펙. 이 문서는 그 스펙을 **구현 가능한 계약**으로 확장한 것이며, 원 스펙과 갈라지는 지점은 §0.6에 전부 적었다.
>
> **문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 DDL·시그니처·판정 순서·정책 키·오류/종료 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 **코드를 먼저 고치지 말고 이 문서를 고친 뒤** 커밋 메시지에 근거를 남긴다. 계약과 코드가 다르면 계약이 이긴다.
>
> **버전**: **v1.1**(2026-12-11, 독립 적대적 감사 반영). v1.0의 §0.9는 **작성자 자체 감사 기록**으로 보존하고, v1.1에서 발견·수정한 결함 30건은 **§0.10이 정본**이다. v1.1에서 바뀐 계약 중 구현자가 먼저 봐야 할 것은 ① `compaction_slots` PK(§4.1) ② `effective_severity`와 waive 불변식(§4.1·부록 D) ③ 멱등 재생·기록 순서(§2.1·§4.4) ④ `connect()`의 URI 인코딩(§4.3) ⑤ 정책 키 13개 추가(§3.6·§3.7) ⑥ 한국어 근거(어절 1-gram+음절 2-gram, §6.5·§7.1) ⑦ 저장 범위 3슬롯(§10.9) ⑧ 머리 보호 구간(§6.3)이다.
>
> **읽는 순서(구현자)**: §0(범위·결정) → §3(데이터 모델·정책) → §4(원장 DDL·체인) → §5(규칙 24개) → §6(추출기) → §7(검증기) → §8(CLI) → §12(테스트) → 부록 B(기본 정책 전문)·C(어휘·정규식 전문).
>
> **지금 하지 않는 것**: 코드·테스트·픽스처·README를 만들지 않는다. **이 파일 하나만** `repos/agent-toolkit/compaction-gate/docs/PLAN.md`에 쓴다. 기존 13개 도구와 `docs/TECH_COMBO_2026-12-11.md`는 **읽기만** 한다. 커밋·푸시·CI 등록도 하지 않는다(메인에서 일괄 처리).
>
> **왜 게이트인가(설계 신념)**: 모델이 쓴 요약을 모델로 검사하면 **같은 실수를 같은 확률로** 반복한다. 이 도구가 결정론으로 답할 수 있는 것은 네 가지뿐이다 — ① **구조**(슬롯이 있는가) ② **토큰 보존**(숫자·금액·날짜·경로·URL·명령·식별자가 원문과 요약에서 같은가) ③ **줄 단위 근거**(인용·토큰·n-gram이 원문에 닿는가) ④ **반복**(같은 세션을 몇 번 압축했고, 요약이 실제로 줄었는가). 그 네 가지 밖의 판단("이 요약이 좋은가")은 **하지 않는다** — 그 자리는 사람과 상위 모델의 몫이고, 이 도구는 그 판단에 **증거를 붙인다**.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| **G1** | 요약을 **6슬롯**(`GOAL·CONSTRAINTS·PROGRESS·DECISIONS·OPEN·NEXT`)으로 분해하고, 누락·빈 슬롯·순서 뒤바뀜·중복 줄을 **데이터로** 판정한다(규칙은 `rules.py`의 카탈로그, 임계는 정책) | `extractor.parse_slots`, `rules.CATALOG` |
| **G2** | 원문과 요약에서 **7종 토큰**(`money·number·date·path·url·command·id`)을 뽑아 **정규화 값으로** 대조한다. 표기 차이(`₩1,230,000` = `123만원` = `1,230,000 KRW`)는 같은 값이다 | `extractor.extract_terms`, `verifier.diff_terms` |
| **G3** | **소실(loss)** 을 판정하되, 모든 토큰을 요구하지 않는다. **보호 구간**(원문 끝 `protect_tail_chars`, 임계 패턴 주변, `--protect-*`)의 토큰만 BLOCK 후보이고, 나머지는 비율 임계로 WARN이다 | `verifier.check_loss`, 정책 `loss.*` |
| **G4** | 요약의 **각 줄**이 원문에 근거하는지 3단(인용 → 토큰 → n-gram/식별자)으로 검증하고, 근거 없는 줄의 **비율**로 WARN/BLOCK을 가른다. n-gram은 **문자 5-gram과 어절 1-gram+음절 2-gram**을 함께 보고 **더 높은 겹침**을 쓴다(한국어는 형태소 분석 없이 어절·음절 단위가 결정론적이며, 5-gram은 짧은 한국어 어절에서 과소 겹침을 만든다) | `verifier.evidence_of`, `extractor.build_ngrams`, `C019` |
| **G5** | 요약에만 있는 토큰(**환각**, unsupported claim)을 잡는다. 값 종류(금액·숫자·날짜·경로)는 BLOCK, 참조 종류(URL·명령·식별자)는 WARN | `verifier.check_supported`, `C018` |
| **G6** | **금지 규칙**(`절대·금지·하지 마·NEVER·DO NOT·must not` 등)의 소실과 **극성 반전**(금지→허용)을 따로 판정한다. 반전은 언제나 BLOCK | `extractor.extract_prohibitions`, `C012`/`C013` |
| **G7** | **from-scratch 재요약**을 잡는다. 이전 요약의 `DECISIONS·OPEN·CONSTRAINTS` 항목이 새 요약에 이어지지 않으면 WARN, 하나도 이어지지 않고 이전 항목이 3개 이상이면 BLOCK | `verifier.check_merge`, `C021` |
| **G8** | **루프**를 잡는다: 같은 세션 계보의 연속 압축 횟수(기본 3회째 BLOCK·2회째 WARN), 직전 요약과 동일/유사(≥0.98) 요약(BLOCK), 윈도·버퍼 임계를 무시한 조기 압축(WARN) | `ledger.loop_context`, `C022`/`C023` |
| **G9** | **압축 형태**를 기록한다: 토큰 전/후, 비율, 요약이 원문보다 긴 경우, 과압축(비율 < 하한) | `C020`, `compaction_runs.ratio` |
| **G10** | 실측 토큰이 없으면 **문자 기반 근사**를 쓰고 `is_estimate=1`로 표시한다. 근사식은 정책에 있고, 근사값에 기대는 판정은 **C020·C022(window)의 WARN뿐**이다 — 어떤 BLOCK도 근사 토큰으로 내지 않는다 | `extractor.estimate_tokens` |
| **G11** | 상태는 **SQLite WAL 원장** 하나(`.compaction-gate/ledger.db` 또는 `--db`)에 남고, `application_id`(`'COMG'`) + `user_version` + `meta.schema_version` 세 곳에서 자기 것임을 증명한다 | `ledger.initialize`, `ledger.identify` |
| **G12** | 원장은 **append-only**다. `compaction_runs`·`compaction_findings`·`compaction_slots`·`compaction_terms`·`compaction_policies`·`compaction_overrides`·`audit_events` **7표 전부**가 `UPDATE`/`DELETE` **트리거로 차단**되고, `meta`는 **DELETE 금지 + 키 화이트리스트 UPDATE만** 허용된다(`chain_len`·`tool_version`·`updated_at`). `compaction_sessions`만 `ended_at` 갱신을 위해 UPDATE가 열려 있다(테스트 `T-LED-14`) | §4.1 트리거 |
| **G13** | `audit_events`는 **길이 접두 해시 체인**(`cg-chain/1`, `prev_hash`+`entry_hash`)으로 변조를 탐지하고, `verify-chain`이 재계산해 어긋나면 exit 1(환경 오류)이 아니라 **exit 20**으로 판정한다(체인 손상 = 원장 불신). `check`도 기록 **전에** 테일 `limits.chain_verify_tail`개를 검증하고, `meta.chain_len`·테이블 비어 있음이 어긋나면 `C024(chain_broken)`으로 **기록을 거부**한다(원장 교체·꼬리 삭제로 루프 카운트를 리셋하는 우회 차단) | `ledger.append_audit`, `ledger.verify_chain`, `ledger.verify_tail` |
| **G14** | **정책은 데이터**다(`policy.default.json`). 모든 임계값은 정책 키로 덮을 수 있고, `--set key=value`·`--policy FILE`(JSON 또는 YAML 부분집합)이 있다. 코드에 하드코딩된 임계는 **0개**(테스트 `T-POL-02`·`T-POL-16`이 강제). 함수 이름은 `rules.policy_hash(data)`, 값은 `Policy.sha256`·`compaction_policies.sha256`이다(같은 것 — v1.0의 `policy_sha256` 표현을 이 둘로 통일) | `rules.load_policy`, `rules.policy_hash` |
| **G15** | 판정은 **`PASS(0) / WARN(10) / BLOCKED(20)`** 만 낸다. 사용법·입력 오류는 `2`, 환경·내부 오류는 `1`, SIGINT는 `130`. 판정 코드는 `findings[].code`와 `codes[]`에 **전부** 남는다 | §11.2, §3.4 |
| **G16** | 이미 기록된 `(session, seq)`와 **같은 입력**(source/summary/prev sha 동일)을 다시 `check`하면 `unchanged=true`로 **기존 verdict를 그대로 재생**(멱등)하되, 재생은 재계산이 아니라 **원장 행에서 복원**한다(`ledger.replay_report` — 정책이 바뀌었어도 그때의 판정을 그대로 낸다). **다른 입력**이면 `C024`(BLOCK·`recorded=false`) — 시퀀서를 덮어쓰는 재실행을 조용히 허용하지 않는다 | `ledger.find_run_by_seq`, `ledger.replay_report`, `C024` |
| **G17** | `export-bridge`가 `DECISIONS·OPEN·CONSTRAINTS`를 **bridge-mem `--from-json` 키 집합과 정확히 같은** JSONL로 내보낸다(`summary`/`kind`/`session_id`/`ts`/`source_ref`). 쓰기 SSOT는 `bridge-mem`이고 여기서는 **파일만 만든다** | §1.9, §4.7 |
| **G18** | Linux·Windows 동일 동작: 스트림 UTF-8 재설정, `newline="\n"`, BOM/CRLF/NFC 정규화, 경로 구분자 중립, **DB 연결은 항상 닫고**(Windows 잠금 회피) 파일 교체는 `os.replace` + 재시도 | §10.3, §10.4 |
| **G19** | 입력 상한이 있다(원문 4MiB·요약 512KiB·줄 4,000자·줄 2,000개·종류별 토큰 5,000·finding 500). 초과는 **조용히 버리지 않고** `truncated`·`long_lines`·`terms_truncated`로 리포트·JSON·원장에 남긴다 | §6.10, §10.6 |
| **G20** | 요약·원문 텍스트는 **데이터**다. 도구는 그 안의 문장을 지시로 읽지 않고(LLM 없음), 미리보기는 새니타이즈(제어·bidi·zero-width 이스케이프) + 160자 절단 + 마스킹을 거친다. **원문 텍스트는 원장에 저장하지 않는다**(sha256·통계·토큰 값만) | §10.8, §10.9 |

### 0.2 하지 않는 일 (명시적 비범위)

- **압축하지 않는다.** 모델을 호출하지 않고, 요약을 쓰지 않는다. 입력은 이미 만들어진 요약이다. `--fix`·`--rewrite` 같은 플래그는 **존재하지 않는다**.
- **LLM이 아니다.** 산문을 이해하지 않는다. `"이 결정은 좋은 결정인가"`를 판정하지 않는다. 정규식·토큰·n-gram·집합 연산뿐이다.
- **의미 유사도를 판정하지 않는다.** 임베딩·코사인 없음. `"요약이 원문과 의미가 같은가"`는 **범위 밖**이고, 대신 줄 단위 근거 비율이라는 **하한의 증거**만 낸다.
- **`output-guard`를 대체하지 않는다.** 요약이 JSON 계약이면 형식·값 검사는 `output-guard`의 일이다. 이 도구는 `[COMPACTION]` **슬롯 텍스트**만 본다(JSON 슬롯은 `--input-format json-slots`로 읽되 스키마 검증은 위임).
- **`prefix-guard`·`bridge-mem`·`run-journal`·`budgetctl`을 호출하지 않는다.** 코드 공유·import·DB 공유 **0건**. 연동은 **파일 핸드오프**(§1.9)뿐이다.
- **기억을 쓰지 않는다.** `bridge-mem`의 DB에 쓰지 않는다. `export-bridge`는 **JSONL 파일을 만들 뿐**이고, 넣는 것은 호출자(에이전트)다.
- **트랜스크립트를 파싱하지 않는다.** `--source`는 "압축 대상이었던 텍스트"면 무엇이든 된다(대화 로그·문서·도구 출력). 턴 경계·역할(role)을 모른다. 그래서 "첫 사용자 메시지"를 정확히 알 수 없고, `GOAL` 검사는 근사다(§5.4 C015).
- **토크나이저가 아니다.** 토큰은 문자 기반 근사이며 오차를 문서에 명시한다(§6.6, §15.1-3). 실측값은 `--tokens-before/--tokens-after`로 받는다.
- **삭제·수정 명령이 없다.** 판정 행은 append-only다. 잘못된 판정은 **새 `(session, seq+1)` 체크**나 **override**(WARN으로만 내려감, §2.5)로 다룬다.
- **오탐률 0을 약속하지 않는다.** 이 도구의 기본값은 **정밀도 우선**이다. 놓친 손실(미탐)은 `history --terms`의 카운트와 `check --explain`의 분포로 드러나고, 그 수치가 정책 캘리브레이션의 입력이다(§15.3).

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **원문(source)** | 압축 대상이었던 텍스트. `--source` 파일. **원장에 저장하지 않는다**(sha256·문자 수·토큰 값만) |
| **요약(summary)** | 모델이 만든 압축 산출물. `[COMPACTION]` 헤더 + 6슬롯(§6.2). `--summary` 파일 |
| **이전 요약(prev)** | 같은 세션 계보의 직전 요약. `--prev` 파일 또는 원장에서 `(session, seq-1)`로 찾는다 |
| **슬롯(slot)** | `GOAL`(목표) · `CONSTRAINTS`(제약·금지) · `PROGRESS`(진행·완료) · `DECISIONS`(결정) · `OPEN`(열린 질문) · `NEXT`(다음 단계) |
| **줄(line)** | 슬롯 안의 항목 1개. 선행 불릿(`-`·`*`·`1.`·`•`)을 제거한 뒤 정규화한 텍스트. `line_no`는 요약 파일의 **물리 줄 번호**(1-based) |
| **토큰(term)** | 7종 중 하나로 추출된 값 + 정규화 키. `(kind, value)` 쌍. 예: `("money","KRW:1230000")` |
| **보호 토큰(protected)** | 원문 끝 구간·임계 패턴 주변·`--protect-*`에 걸린 토큰. 소실되면 BLOCK 후보 |
| **근거(evidence)** | 요약 줄이 원문에 닿는 방식. `QUOTED`(인용 일치) > `TERM`(토큰 일치) > `NGRAM`(n-gram/식별자) > `NONE` |
| **금지 규칙(prohibition)** | 부정 극성을 가진 제약 문장. `(주어·동작·대상)` 핵심 토큰 + 극성으로 저장 |
| **극성 반전(flip)** | 원문은 금지인데 요약이 허용이거나, 그 반대 |
| **계보(lineage)** | `session_id` + `parent_session_id` 사슬. 연속 압축 수는 **계보 안의 압축 횟수** |
| **압축률(ratio)** | `summary_tokens / source_tokens`. 1.0 초과 = 요약이 더 김 |
| **연속 압축(consecutive)** | 같은 세션 계보에서 이어진 압축 횟수(토큰 증감과 무관). 정확한 정의는 §2.3 |
| **override** | 판정 하나를 **WARN까지만** 내리는 기록(사유 필수). PASS로는 절대 못 내린다 |
| **정책(policy)** | 임계·어휘·심각도의 단일 출처. JSON(정본) 또는 YAML 부분집합. `policy_sha256`으로 원장에 남는다 |
| **판정(verdict)** | `PASS`/`WARN`/`BLOCKED`. finding의 최악 심각도로 결정된다 |
| **finding** | 규칙 하나가 만든 지적 1건. `finding_id`는 결정적(§6.7) |

### 0.4 설계 원칙 10개

1. **압축을 대신하지 않는다.** 판정만 한다. 이 도구가 요약을 쓰기 시작하면 "누가 쓴 요약을 누가 검사하는가"가 무너진다.
2. **보존은 측정 가능한 것만 주장한다.** 구조·토큰·근거·반복은 결정론으로 잴 수 있다. "의미 보존"은 잴 수 없다고 **문서에 쓴다**(§15.1).
3. **모든 토큰을 요구하지 않는다.** 400K 세션의 모든 숫자를 요약에 남기라는 규칙은 게이트를 **항상 BLOCK**으로 만들어 아무도 안 보게 한다. 그래서 **보호 구간 + 비율**이다(§5.4 C005~C011).
4. **BLOCK은 좁게, WARN은 넓게.** BLOCK은 ① 구조 결손 ② 보호 토큰 소실 ③ 금지 규칙 소실·반전 ④ 근거 없는 값(환각) ⑤ 루프·계보 위반에만. 나머지는 WARN + 비율.
5. **정책이 코드를 이긴다.** 임계·어휘·심각도는 정책 데이터다. 코드 상수는 **기본 정책 파일을 읽기 위한 폴백**이며, 정책이 값을 주면 정책이 이긴다(테스트 `T-POL-02`·`T-POL-06`).
6. **입력은 데이터, 실패는 fail-closed.** 원문·요약의 문장은 지시가 아니다. 손상 원장·깨진 체인·미래 스키마·모르는 정책 키는 **조용히 넘기지 않는다**.
7. **결정성.** 같은 입력 + 같은 정책 + 같은 원장 상태 → 같은 판정·같은 finding id·같은 정렬·같은 JSON. 시각·PID·호스트는 원장에만, 리포트 본문에는 `created_at` 1개만(`--no-timestamp`로 제거 가능).
8. **원문을 남기지 않는다.** 원장에는 sha256·문자 수·토큰 값만. 요약 줄 텍스트는 `store_text`(기본 on)일 때만, `--no-store-text`로 끌 수 있다. 미리보기는 항상 새니타이즈.
9. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, 네트워크 0, 라이브러리 코드에 `assert` 0, `eval`/`exec`/`subprocess` 0.
10. **한 파일 = 한 도구, 코드 공유 금지.** 이웃 도구의 모듈을 import하지 않는다. 계약은 **CLI + 파일 형식**으로만 연결한다.

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (버린 대안) |
|---|---|---|
| **D1** | **6슬롯 텍스트**가 1급 입력. JSON 슬롯은 `--input-format json-slots`로 읽되 스키마 검증은 `output-guard`에 위임 | 슬롯이 곧 "무엇을 잃으면 안 되는가"의 목록이다. JSON을 1급으로 두면 형식 논쟁이 판정을 잡아먹는다 |
| **D2** | 슬롯 헤더는 **한/영 별칭**을 받는다(`GOAL`=`목표`, `CONSTRAINTS`=`제약`, …). 정본 표기는 영문 대문자 | 실제 모델 출력은 한국어 헤딩을 섞는다. 별칭을 안 받으면 6슬롯 검사가 전부 오탐이 된다 |
| **D3** | 토큰은 **정규화 값**으로 비교한다(금액 단위 환산·날짜 ISO화·경로 posix화·URL 호스트 소문자화) | `₩1,230,000`과 `123만원`을 다르게 보면 손실 판정이 표기 차이에 무너진다 |
| **D4** | 추출은 **겹침 없는 우선순위**(url > path > command > id > date > money > number). 한 span은 한 종류에만 속한다 | `2026-12-11`이 숫자 3개 + 날짜 1개로 4번 세어지면 손실 카운트가 부풀고 BLOCK이 남발된다 |
| **D5** | 소실은 **보호 구간 + 비율**. "모든 토큰 보존"은 요구하지 않는다 | 400K→6K 압축에서 모든 숫자 보존은 불가능하다. 그런 규칙은 게이트를 무시하게 만든다 |
| **D6** | **줄 단위 근거**가 기본 단위. 문서 전체 유사도로 대신하지 않는다 | 문서 유사도는 "대부분 맞는 요약"에서 항상 높게 나와 손실을 가린다 |
| **D7** | 근거 3단(인용 → 토큰 → n-gram) + **비율 에스컬레이션**. 근거 없는 줄 1개는 WARN, 25% 초과는 BLOCK | 한국어 요약은 정당한 바꿔쓰기가 흔하다. 줄 1개로 BLOCK하면 오탐이 지배한다 |
| **D8** | `NEXT`는 n-gram 근거 검사에서 **면제**하되 토큰 검사는 받는다 | `NEXT`는 미래 계획이라 원문에 문장이 없다. 다만 거기 적힌 날짜·경로는 원문 것이어야 한다 |
| **D9** | 금지 규칙은 **어휘 + 극성**으로 따로 뽑고, 반전은 언제나 BLOCK | "하지 마"의 소실은 정보 손실이 아니라 **행동 변경**이다. 다른 손실과 같은 무게로 다루면 안 된다 |
| **D10** | 루프 판정은 **원장의 계보**로만 한다(파일 이름·mtime 추측 없음) | "같은 파일을 두 번 봤다"는 루프가 아니다. 세션 계보가 루프의 유일한 증거다 |
| **D11** | `(session, seq)`는 **불변 슬롯**이다. 같은 seq에 다른 입력은 BLOCK(`C024`) | 시퀀서를 덮어쓰면 "3번째 압축"의 이력이 사라지고 루프 카운트가 리셋된다 — 루프를 숨기는 가장 쉬운 방법 |
| **D12** | 기본 정책은 **하네스 무관**. 400K·13K·3회는 **기본값이며 근거 라벨을 붙인다**(`provenance`). 특정 하네스 값을 정답으로 하드코딩하지 않는다 | 원문 문서들이 서로 다른 정책(50%·최근 30%·첫 3개)을 쓴다. 하나를 정답으로 박으면 다른 하네스에서 전부 오탐이다 |
| **D13** | `store_text` 기본 **on**이되 **범위는 `store_text_slots`(CONSTRAINTS·DECISIONS·OPEN)뿐**. `--no-store-text`/`--store-text-all` 제공. 원문 텍스트는 **어떤 경우에도 저장 안 함** | 병합·export에 필요한 텍스트가 바로 그 3슬롯이다(= `export-bridge`가 `bridge-mem`에 넘기는 집합). 나머지 슬롯까지 저장하면 원장이 새 정보를 만든다(V24). 원문은 4MiB까지 커지고 개인정보가 들어 있다 |
| **D14** | 미리보기는 **마스킹 + 이스케이프 + 160자**, 포맷별 렌더 | 요약은 모델이 쓴 텍스트이고 CI 로그로 나간다. `ESC[2J`·bidi·`![x](http://…)`가 리포트를 조작하면 안 된다 |
| **D15** | 이름 `compaction-gate` / 모듈 `compaction_gate` / 오류 접두 `CG-` / `application_id = 0x434F4D47`(`'COMG'`, 1129270599) / DB 기본 `.compaction-gate/ledger.db` | 저장소 규약(폴더=도구, 하이픈 이름, 언더스코어 모듈) |
| **D16** | **`errors.py`를 만들지 않는다.** 예외 계층·종료 코드 표는 `models.py`에 둔다 | brief가 정한 9파일 구조를 지키고, `models.py`의 "내부 import 0" 규칙도 함께 지킨다 |
| **D17** | override는 **WARN까지만** 내리고 사유 40자 이상을 요구하며, `--strict`는 override를 **무시**한다 | "예외 플래그"는 있으면 언젠가 상시로 쓰인다. 내릴 수 있는 최저선을 WARN으로 못 박는다 |
| **D18** | 체인은 `cg-chain/1` — **길이 접두 + 필드명 + `run_id`·`event_id`·`chain_version` 포함** | `"\n".join`은 필드 이동·개행 위조에 약하다. 길이 접두는 그 위조를 계산 불가능하게 만든다 |
| **D19** | 판정 입력은 **파일 3개 + 원장**. `--source`/`--summary`는 필수, `--prev`는 선택(없으면 원장에서 찾는다) | 호출자가 무엇을 넣었는지가 판정의 전부다. 원장에 없으면 "왜 이 판정인가"를 재현할 수 없다 |
| **D20** | 정책 파일은 **JSON 정본 + YAML 부분집합**. 부분집합의 문법은 §3.7에 고정 | YAML 전체를 표준 라이브러리로 구현하면 그게 새 버그 표면이 된다. 필요한 문법만 받고 나머지는 **줄 번호와 함께 거부**한다 |

### 0.6 원문·조사 스펙과 갈라지는 지점 (모두 의도적)

1. **6슬롯 유지, 이름 고정.** 조사 문서의 `OPEN`은 "열린 질문"이고 `NEXT`는 "다음 단계"다. `OPEN`을 "미해결 결정"으로 넓히지 않는다 — 넓히면 `DECISIONS`와 경계가 흐려져 C014(모순)가 오탐을 낸다. 경계를 **계약으로 고정**하고(§5.5.1) OPEN이 낀 값 충돌은 WARN(`open_pending`)으로 낮춘다(V26).
2. **"2회 초과 중단"을 3회째 BLOCK으로 옮겼다.** 문서 권고는 "2회 초과면 중단"이다. 계보의 3번째 압축(`consecutive >= 3`)을 BLOCK, 2번째를 WARN으로 둔다 — 2번째에서 이미 막으면 정상적인 장기 세션(윈도 2회 사용)이 막힌다. 기본값은 정책으로 바꿀 수 있다.
3. **"최근 30% 원문 보존"을 토큰 보호 구간으로 옮겼다.** 문서는 다른 하네스가 최근 30%를 원문으로 남긴다고 적는다. 이 도구는 원문을 남기지 않으므로(그건 하네스의 일), 대신 **최근 구간의 토큰을 보호**한다. 기본 `protect_tail_chars=8000`은 30%가 아니라 **고정 문자 수**다 — 30%는 원문 크기에 비례해 판정이 흔들리기 때문이다. 정책으로 `protect_tail_ratio`도 받는다(둘 중 큰 쪽).
4. **"첫 3개 메시지 유지"를 검사하지 않는다.** 턴 경계를 모르기 때문이다(§0.2). `GOAL` 슬롯의 근거 검사(C015)가 그 자리를 **부분적으로** 대신한다.
5. **TECH_COMBO의 규칙 목록을 재편했다.** 원 스펙의 24개 중 `GOAL 불일치`·`NEXT 검증불가`·`버린 대안 사라짐`·`재주입 예산`·`과거 DECISIONS 재등장`은 유지·흡수했고, `시간대 표기 불일치`는 C007(날짜 정규화)의 하위 검사로 넣었다. 매핑표는 §5.7.
6. **`terms`/`diff`/`budget`/`guard`/`stats` 명령을 없앴다.** brief가 정한 7명령(`check`·`history`·`policy`·`verify-chain`·`export-bridge`·`selftest`·`doctor`)으로 표면을 줄였다. `terms` 기능은 `check --explain`과 `history --terms`로, `budget`은 `policy explain`로 흡수했다.
7. **`--force`가 없다.** 조사 스펙의 `guard --db PATH` 같은 강제 통과 경로를 만들지 않았다. override가 그 자리를 **WARN까지만** 대신한다.

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **하네스의 압축 트리거는 공개되지 않는다.** 400K 윈도·13K 버퍼는 Claude Code에서 관측된 값(문서 인용)이고, 다른 하네스는 다르다. 기본 정책에 **라벨**을 붙이고 `policy show --format text`의 provenance 열로 노출한다.
2. **토큰 근사는 ±40% 틀릴 수 있다.** `ascii/4 + nonascii/1.5`는 우리가 정한 근사이며 측정값이 아니다. 그래서 근사로 내는 BLOCK은 **비율 규칙**뿐이고, `--tokens-before/--tokens-after`가 오면 그 값을 쓴다.
3. **한국어 형태소 분석이 없다.** "하지 마"와 "하지 마세요"는 잡지만, "안 하는 게 좋겠다" 같은 우회 표현은 놓칠 수 있다. 어휘 목록을 넓게 잡고 **미탐을 감수**한다(§15.1-4).
4. **줄 단위 근거의 n-gram 임계(0.34)는 캘리브레이션 전 값이다.** 실제 세션 요약 5~10건으로 재조정해야 한다(§15.3). 지금 값은 "명백한 재작성"만 잡도록 **낮게** 잡았다.
5. **`GOAL` 슬롯의 원문 대조는 근사다.** 원문 앞 `goal_scan_chars`(기본 2,000자)와 비교하는데, 그 구간이 실제 첫 사용자 메시지라는 보장이 없다. 그래서 C015는 WARN이다.
6. **`bridge-mem`의 `--from-json` 키 집합은 2026-12-11의 `bridge-mem/docs/PLAN.md` §5.4를 근거로 한다.** 구현이 계획과 다르면 `export-bridge`의 출력은 **호출자가 매핑**해야 한다(스키마 `cg-bridge/1`은 우리 것이고, 상대 스키마는 우리가 고정하지 않는다).
7. **`prefix-guard`·`run-journal`·`budgetctl`은 `cg-*.jsonl`을 읽지 않는다.** 이 세 도구로의 export는 **첨부 파일**이며 소비는 호출자 몫이다. "자동 연동"이라고 쓰지 않는다.
8. **Windows에서 심볼릭 링크 생성은 개발자 모드/권한이 필요하다.** 해당 테스트는 `SKIP`이 아니라 **정션(reparse point)** 으로 대체 실행한다(정션은 관리자 권한 없이 만들 수 있다). 생성조차 불가한 환경은 `SKIP` + 사유 기록.
9. **cp949 원문은 기본 거부한다.** 한국 Windows 콘솔에서 저장된 로그가 cp949일 수 있으나, 추측 디코딩은 조용한 오염을 만든다. `--allow-cp949`로만 켜고, 켜면 `warnings`에 남긴다.
10. **`store_text=on`은 개인정보를 원장에 남긴다.** 기본 범위는 3슬롯(§10.9, V24)이고 `--no-store-text`가 있다. README에 명시한다. 원문 텍스트는 **어떤 모드에서도** 저장하지 않는다. 3슬롯 밖의 작업 상세(GOAL·PROGRESS·NEXT)는 sha256만 남는다.
11. **체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만들 수 있다. `verify-chain --expect-head`로 **원장 밖에 고정한 머리**와 대조해야 그 경우가 잡힌다.
12. **압축 산출물 표본이 아직 없다.** 이 도구의 오탐률은 실측되지 않았다. 첫 구현 후 **실제 요약 1건**으로 `check`를 돌려 `--explain` 분포를 재는 것이 다음 단계다(§15.3).

### 0.8 brief 6항목 대응표

| brief 항목 | 이 문서 위치 |
|---|---|
| 1. 개요·아키텍처·이웃 연동 | 헤더, §0.1~0.5, §1.2, §1.9, §2.1 |
| 2. SQLite DDL 전체(테이블·인덱스·FK·WAL·해시 체인) | §4.1(전문 SQL), §4.2(식별·버전), §4.3(연결), §4.5(체인), 부록 D(ER·불변식) |
| 3. 데이터 모델·규칙 카탈로그 C001~C024 | §3(모델·정책), §5.3(요약표), §5.4(규칙별 상세), §5.5~5.6(어휘·심각도) |
| 4. 모든 모듈·클래스·함수 시그니처·입출력 | §1.2(책임), §3(모델), §4.4, §5.1, §6.8~6.9, §7.10, §8.9, §9.3 |
| 5. 보안·이식성·경계 | §10 전체(경로 봉인·DB 잠금·인코딩·ReDoS·상한·원자적 쓰기·출력) |
| 6. 테스트 목록(30개 이상) | §12 전체(파일별 상세 표, **총 307 케이스**) |

### 0.9 자체 감사 (v1.0 — 독립 감사 전)

> 이 표는 **작성자 자체 감사**다. `hobble-audit` v1.1·`bridge-mem` v1.1처럼 **독립 적대적 감사**를 받은 것이 아니다. 아래 12건은 작성 중 발견해 **이미 본문에 반영한** 결함이고, 5건은 **남은 위험**이다(감사자가 먼저 볼 곳).

| id | 발견한 결함 | 왜 위험했나 | 반영 |
|---|---|---|---|
| A01 | `--dry-run`과 `--no-record`의 차이가 없었다 | dry-run이 루프 검사를 못 하면 CI 미리보기가 실제 판정과 달라진다(가장 흔한 오해) | §2.1·§7.7·§8.4: dry-run은 원장을 읽고, no-record만 면제 |
| A02 | `seq_conflict`를 "기록한다"고 썼으나 `UNIQUE(session_id,seq)`가 막는다 | 계약이 스스로 불가능한 동작을 요구했다 | §4.4: run 없이 감사 이벤트만, `recorded=false` |
| A03 | "금액·숫자 소실 = BLOCK"을 모든 토큰에 적용하면 400K 세션이 항상 BLOCK | 게이트가 무시되는 가장 빠른 길 | §5.4 C005~C011: 보호 구간 + 비율 |
| A04 | 토큰 일치만으로 근거를 인정하면 "맞는 숫자 + 틀린 문장"이 통과 | 환각의 실제 형태 | §7.1: `term_min_coverage` 또는 식별자 동시 요구 |
| A05 | `NEXT` 면제가 "미래 날짜 환각"까지 면제 | 가장 위험한 환각(다음 단계 날짜)이 빠져나간다 | §5.4 C018: NEXT도 토큰 검사, n-gram만 면제 |
| A06 | 체인 preimage가 필드를 이어 붙이면 이동·개행 위조 가능 | 감사의 의미 상실 | §4.5: 길이 접두 + `run_id`·`event_id`·`chain_version` |
| A07 | `str(Verdict.PASS)` 함정 | 종료 코드 표가 KeyError로 죽는다 | §3.1 `_StrEnum` + T-CLI-18 |
| A08 | 전역 `--db`와 서브 `--db` 기본값 충돌 | CI가 엉뚱한 DB에 쓴다 | §8.8 `default=SUPPRESS` + T-CLI-10 |
| A09 | 요약 텍스트가 그대로 CI 로그로 | 터미널·마크다운 조작, 외부 요청 | §10.8 `sanitize_preview` + T-SEC-10·11 |
| A10 | YAML 전체 구현 욕심 | 새 버그 표면 + 조용한 오파싱 | §3.7 부분집합 7규칙 + 줄 번호 오류 |
| A11 | `--waive`가 상시 우회로 | BLOCK이 장식이 된다 | §2.5: WARN까지만·사유 40자·`--strict` 무시·C023/C024 금지 |
| A12 | 근사 토큰으로 BLOCK | ±40% 오차가 판정을 바꾼다 | §0.1 G10: 근사는 WARN에만, BLOCK은 실측 무관 규칙만 |

**남은 위험(감사자가 볼 것)** — v1.1에서 아래 §0.10의 V15·V27·V24·V25·V26으로 각각 처리했다. 이 목록은 "v1.0이 무엇을 위험으로 남겼는가"의 기록으로만 남긴다.

1. **`OPEN`/`DECISIONS` 경계**는 모델의 해석에 달렸다. 같은 항목이 두 슬롯에 나뉘면 C014·C021이 다르게 판단한다(§15.1-11). → V26
2. **한국어 부정 재현율**: 이중 부정·완곡·어미 변화는 미탐이다(§15.1-4). C012의 미탐은 "금지가 사라졌는데 통과"이므로 가장 비싼 미탐이다. → V15
3. **n-gram 임계 0.34**는 캘리브레이션 전 값이다. 이 값 하나가 C019의 오탐/미탐을 좌우한다(§15.3). → V27
4. **`store_text` 기본 on**: 병합·export에는 필요하지만 원장에 요약이 남는다(§10.9). 기본값을 off로 두고 저장을 명시적으로 켜는 안도 검토할 만하다(현재는 사용성 우선). → V24
5. **보호 구간의 "끝 8,000자"**는 원문이 짧으면 전체가 보호되고, 길면 최근 결정이 그 밖에 있을 수 있다. `protect_tail_ratio`와 `--protect-regex`가 보완이지만 완벽하지 않다. → V25

### 0.10 독립 적대적 감사 (v1.1 — 이 표가 정본)

> 2026-12-11 독립 감사에서 발견한 **30건**이다. 심각도: **CRITICAL** = 계약이 스스로 불가능한 상태를 요구하거나 게이트를 무력화한다, **HIGH** = 잘못된 판정·실제 우회·구현 불가, **MEDIUM** = 구현자를 잘못 인도하거나 판정을 흔든다. "증거"는 SQLite 실행·문서 대조로 확인한 것이다. 모든 수정은 이 문서 본문에 직접 반영했고, 아래 "반영" 열이 그 위치다.

| id | 심각도 | 결함 | 증거 · 재현 | 반영 |
|---|---|---|---|---|
| **V01** | CRITICAL | `compaction_slots` PK가 `(run_id, line_no)`인데 `--input-format json-slots`는 슬롯마다 `line_no`를 1부터 매긴다 → 두 번째 슬롯 INSERT가 죽는다 | v1.0 DDL을 SQLite 3.46에서 실행: `IntegrityError: UNIQUE constraint failed: compaction_slots.run_id, compaction_slots.line_no` | §4.1 PK `(run_id, slot, line_no)`, §6.2·T-SLOT-17 |
| **V02** | CRITICAL | waive된 finding은 `severity='BLOCK'`·`waived=1`로 저장되는데 `runs.verdict`는 WARN/PASS다 → D09·불변식 I1이 **정상 waive마다 FAIL** | waived BLOCK finding 1건 + verdict PASS를 실제 삽입해 확인 | §4.1 `effective_severity` 열, §5.2·§7.9 집계 정의, D09·I1 |
| **V03** | CRITICAL | 멱등 재생·`seq_conflict` 재판정·기록/출력 순서가 미정의. §2.1은 "Report 조립 → 기록"인데 `seq_conflict`는 기록 단계에서야 발견되고, G16은 "기존 verdict 재생"을 요구한다(정책이 바뀌면 재계산과 다르다) | §2.1 ⑨·⑩, §4.4 `record_run`, G16 대조 | §2.1 ⑦·⑩·⑪, §4.4 `replay_report`, §8.4 10~12단계 |
| **V04** | CRITICAL | `connect()`가 `'file:' + path + '?mode=ro'` 문자열 결합 → 경로에 `?`·`#`가 있으면 URI 파라미터가 주입되고, `:memory:`·`file:` 경로도 그대로 받는다(`mode=ro` 전환·파일 미생성 보장 붕괴) | §4.3 코드 | §4.3 `Path.as_uri()`+거부 규칙, T-SEC-17·18 |
| **V05** | HIGH | G12는 6표 append-only를 약속하나(정작 `overrides`는 목록에서도 빠졌다) DDL 트리거는 `slots`·`terms` UPDATE만, `policies` DELETE 없음, `meta`는 UPDATE/DELETE 전면 허용 → 손실 증거·정책·`chain_len`·`db_identity` 변조 가능 | 실측: `DELETE compaction_slots`·`DELETE compaction_terms`·`DELETE meta`·`UPDATE meta` 모두 **ALLOWED** | §4.1 트리거 9개 추가(`slots`·`terms`·`policies`·`overrides` DELETE, `meta` DELETE/UPDATE/INSERT 가드, `effective_severity` 가드), G12를 7표로 |
| **V06** | HIGH | `check`는 원장·체인을 전혀 검증하지 않는다. DB 파일을 지우면 자동 `init`으로 `consecutive`가 1로 돌아가 **C022 우회**. `--expect-head`는 `verify-chain`에만 있어 CI가 `check`에 고정할 수 없다 | §2.4 "원장 없음 → 자동 init", §8.4 | §2.4 `chain_broken` 행, §4.4 `verify_tail`, §8.4 `--expect-head` |
| **V07** | HIGH | `--dry-run`은 "원장을 쓰지 않는다"인데 원장이 없으면 §2.4가 자동 `init`(디렉터리·파일 생성)을 한다 | §2.1 ⑩ 주석, §8.4 | §2.4·§8.4: dry-run은 자동 init 금지, 빈 문맥+`ledger_missing` |
| **V08** | HIGH | 암묵 세션 `local:<summary stem>`: "consecutive 항상 1"은 거짓(같은 stem 재실행 → seq2 → consecutive 2), 한글 stem은 세션 id 문자셋(`[A-Za-z0-9._:-]`)을 위반하고 동일 stem 다른 경로가 충돌 | §2.3, §8.4 | §2.3: `local:`+`sha8(절대경로)`(한글 stem 미사용), `lineage_depth=0` |
| **V09** | HIGH | `CheckOptions.no_loss`·`no_prohibitions`가 §7.2 "`--no-loss` 같은 플래그는 없다"와 모순되고, 게이트 우회 표면을 계약에 남긴다 | §7.2 vs §7.10 | §7.10 `CheckOptions`에서 삭제 |
| **V10** | HIGH | 정책 키 표(§3.6)의 13개가 `Policy` 데이터클래스에 없다: `term_min_coverage`·`goal_scan_chars`·`goal_min_overlap`·`goal_min_tokens`·`min_content_tokens`·`conflict_min_shared`·`next_goal_similarity`·`max_pairs`·`same_item_jaccard`·`short_summary_chars`·`min_core_tokens`·`prohibition.strict`·`approx_downgrade` | §3.6 ↔ §3.7 대조 | §3.7 데이터클래스에 전부 추가 |
| **V11** | HIGH | G14 "코드에 하드코딩된 임계 0개"인데 7개가 코드 상수다: 금지규칙 200건·문장 400자·core 8개·유사도 20,000자·n-gram 입력 상한·`history --last` 1000·체인 테일 | §6.4·§6.5·§7.7·§4.6·§6.10 | §3.6 `limits.*` 7키 추가, T-POL-16 |
| **V12** | HIGH | D18·A06은 "`event_id`·`chain_version` 포함"이라는데 §4.5 preimage 필드는 `(seq, at, kind, run_id, subject, detail_sha256, prev_hash)`뿐이다. 구현자가 어느 쪽을 따를지 불명 | §0.5 D18, §0.9 A06 ↔ §4.5 | §4.5: `v` 필드로 `chain_version` 포함, `event_id == seq` 명시, 필드 길이 계산 규칙 고정 |
| **V13** | HIGH | `sanitize_preview`가 C0·DEL만 이스케이프한다: **C1 제어문자(U+0080~U+009F, U+009B CSI/U+009D OSC)** 와 **bidi isolate(U+2066~U+2069)** 가 빠져 터미널 조작이 남고, `ghp_`·`sk-` 같은 시크릿이 마스킹되지 않는다(`long_hex`는 hex만) | §10.1 T2 "문자 클래스 고정" ↔ §10.8 코드 | §6.1·§10.8 문자 클래스, §10.9 `secret` 마스킹, T-SEC-15·16 |
| **V14** | HIGH | waive는 WARN까지만이지만 **C022(consecutive BLOCK)를 waive할 수 있고** C023·C024는 금지다 — 루프 게이트의 핵심 둘이 비대칭 | §2.5, §4.1 `CHECK (code NOT IN ('C023','C024'))` | §5.1 `waivable_sub_codes`·`non_waivable_sub_codes`, §4.1 `CHECK (code <> 'C022' OR sub_code <> 'consecutive')` |
| **V15** | HIGH | 한국어 이중부정·완곡 미탐 대책이 없다(브리프 1). "부정 우선" 단일 규칙으로는 `하지 않는 게 아니라`(허용)를 금지로, `~는 게 좋지 않다`(금지)를 미탑으로 둔다. 미탐이 **보이지도 않는다** | §5.5, §7.3 | §5.5 이중부정 취소·완곡 표, §7.3 극성 알고리즘, `prohibition_suspected` 카운터, T-PRO-17~19 |
| **V16** | MEDIUM | `policy diff`가 10(다름)을 내는데 §8.3 표는 `policy` 명령을 "0,1,2"로 적는다 | §8.3 ↔ §8.5 | §8.3 `policy diff` 행 분리 |
| **V17** | MEDIUM | C019 분모 공식 `lines_total - exempt - headers`에 헤더가 두 번 빠지고(§4.1 노트가 `lines_total`에서 헤더를 이미 제외) 짧은 줄 제외가 빠졌다 | §5.4 C019 ↔ §7.1 | §5.4 C019 분모 정의, §7.9 |
| **V18** | MEDIUM | 시간-only 토큰(`23:59`)의 문맥 규칙이 없어 `12/15 23:59`이 원문에서 날짜+시간 2토큰, 요약에서 결합 1토큰이 되면 **거짓 소실** | §6.3 표 ↔ T-TERM-10 | §6.3 결합 규칙(`YYYY-MM-DDTHH:MM` vs `T23:59`), T-TERM-25·26 |
| **V19** | MEDIUM | `evidence.min_identifiers`(기본 2)를 §7.1은 쓰지 않고 `>= 1`로 하드코딩 | §3.6 ↔ §7.1 | §7.1 토큰 근거 조건에 정책 값 사용 |
| **V20** | MEDIUM | `doctor`는 "읽기 전용"이라면서 원장에 `doctor` 감사 이벤트를 쓴다. 읽기 전용 매체에서 FAIL이 된다 | §9.1 마지막 줄 | §9.1: 쓰기 불가면 `verify_event_skipped` WARN |
| **V21** | MEDIUM | §11.3은 "실패 응답은 `ok=false`+`error`만"이라면서 같은 절이 `error.partial_report`를 넣는다 | §11.3 | `error.partial_report`를 오류 객체 **안**으로 명시 |
| **V22** | MEDIUM | D09 ④ `run_id` 구멍 없음 = FAIL. 롤백·수동 복구·VACUUM 사본에서 구멍은 정상일 수 있어 정상 원장을 FAIL시킨다 | §9.1 D09 | D09 ④를 WARN으로, FAIL 기준 3건 유지 |
| **V23** | MEDIUM | `args_json` 주석이 계약 문서에 자기논쟁("basename만? 아니오: …")을 남기고 경로 표기도 미정 | §4.1 DDL 주석 | 주석 정리 + posix 상대경로·해시 규칙 명시 |
| **V24** | MEDIUM | `store_text` 기본 on은 원장에 요약 전문을 남긴다(브리프 3). export·병합에 필요한 슬롯은 셋뿐인데 여섯 슬롯을 다 저장한다 | §0.9-4, §10.9 | §10.9 `store_text_slots=DECISIONS·CONSTRAINTS·OPEN` 기본, `--store-text-all`, T-POL-15 |
| **V25** | MEDIUM | 보호 구간이 꼬리 8,000자+임계 패턴뿐이라 **앞부분의 핵심 제약**(금지·마감이 첫 줄에 오는 경우)이 비보호 — 짧은 원문은 전체가 꼬리로 보호되지만 긴 원문은 아니다 | §0.9-5, §5.4 C005 | §3.6 `protect_head_chars`(2,000)·`protect_prohibition` 추가, C005 보호 조건 ④, T-LOSS-41·42 |
| **V26** | MEDIUM | `OPEN`/`DECISIONS` 경계 모호로 같은 항목이 갈라지면 C014가 BLOCK을 낸다(브리프 4) | §0.9-1, §15.1-11 | §5.5.1 슬롯 경계 표, C014 `open_pending` WARN, T-EVID-33 |
| **V27** | MEDIUM | 한국어 근거 검증이 문자 5-gram 단일이라 짧은 한국어 어절에서 겹침이 과소하고, 4MiB에서 gram set이 200MB 목표를 넘는다(브리프 2) | §6.5, §10.6 | §6.5 어절 1-gram+음절 2-gram, `min_word_coverage`, `max_ngram_chars`, T-EVID-31·32 |
| **V28** | MEDIUM | C005~C011의 `1억 2,300만` 복합 금액은 두 토큰으로 쪼개져 `123,000,000원`과 비교하면 거짓 소실이 난다(한계가 아니라 오탐) | §6.3 "합성하지 않는다" | C005 한계 명시 + `--protect-term` 안내, T-LOSS-43 |
| **V29** | MEDIUM | 경로 처리: `os.path.commonpath`가 다른 드라이브에서 `ValueError`, Windows 8.3 단축 이름 미정, `--out`/입력 동일 판정이 문자열 비교 | §10.2 | §10.2 3규칙 추가, T-PORT-13·14 |
| **V30** | MEDIUM | `verify-chain`은 `verify` 이벤트를 쓰므로 읽기 전용 매체·`mode=ro`에서 실패한다(계약은 exit 20/10/0만 말함) | §8.3, §4.9 | §8.6: 쓰기 불가면 WARN+`verify_event_skipped`, exit 유지 |

- **감사 후 재확인(같은 날)**: ① v1.1 DDL을 SQLite 3.46에서 실행해 9표·3뷰·19트리거 생성 확인 ② JSON 슬롯 6슬롯 삽입 성공 ③ waived BLOCK + WARN verdict가 D09를 통과 ④ 부록 B JSON 파싱 ⑤ 테스트 합계 307(파일별 합과 PR 합 일치) ⑥ 상호참조(§번호·T-id) 전수 grep.

---

## 1. 저장소 구조

```
compaction-gate/
├── README.md                       # 구현 시 작성(이 단계에서는 만들지 않는다)
├── pyproject.toml
├── .gitignore
├── .gitattributes
├── bin/
│   ├── compaction-gate             # POSIX/Python 런처
│   └── compaction-gate.cmd         # Windows 런처 (-X utf8, py -3 폴백)
├── docs/
│   ├── PLAN.md                     # 이 문서 (유일한 산출물)
│   ├── ARCHITECTURE.md             # 구현 시: 파이프라인·상태·ER 한 장
│   └── RUNBOOK.md                  # 구현 시: "BLOCKED일 때 5분 절차"
├── compaction_gate/
│   ├── __init__.py                 # __version__, 공개 API 재수출
│   ├── __main__.py                 # python -m compaction_gate
│   ├── models.py                   # 상수·Enum·dataclass·예외·종료 코드 표 (내부 import 0)
│   ├── rules.py                    # 규칙 카탈로그 C001~C024 + 정책 로드/검증/해시
│   ├── extractor.py                # 정규화·슬롯 파서·토큰 7종·금지 규칙·n-gram·토큰 근사·파일 읽기
│   ├── verifier.py                 # 근거·소실·반전·모순·병합·형태·루프 판정 + Report 조립
│   ├── ledger.py                   # SQLite WAL·DDL·append-only·해시 체인·history·export
│   ├── cli.py                      # argparse·7명령(+init·version)·오류→종료코드
│   ├── doctor.py                   # D01~D16
│   ├── selftest.py                 # S01~S10
│   └── data/
│       ├── policy.default.json     # 기본 정책(정본, 부록 B)
│       ├── vocabulary.ko.txt       # 금지·부정 어휘(부록 C.1)
│       ├── vocabulary.en.txt       # 금지·부정 어휘(부록 C.2)
│       └── stopwords.ko-en.txt     # n-gram 근거용 불용어(부록 C.3)
├── tests/
│   ├── __init__.py
│   ├── support.py                  # run_cli()·temp_dir()·fixture 작성기
│   ├── fixtures/
│   │   ├── summaries/              # good-mixed-ko/ , good-en/ , slot-missing/ , …
│   │   ├── sources/                # sessions/short.txt , sessions/long.txt , …
│   │   └── policies/               # strict.json , yaml-subset.yaml , broken-*.json
│   ├── test_slots.py
│   ├── test_terms.py
│   ├── test_evidence.py
│   ├── test_loss.py
│   ├── test_prohibition.py
│   ├── test_merge_loop.py
│   ├── test_policy.py
│   ├── test_ledger.py
│   ├── test_audit_chain.py
│   ├── test_cli.py
│   ├── test_render.py
│   ├── test_security.py
│   ├── test_portability.py
│   └── test_selftest_doctor.py
└── reports/                        # 로컬 산출물(커밋 안 함)
```

**규모 목표**: 소스 2,600~3,200줄, 테스트 2,400~3,000줄, 테스트 **307개**(§12.1).

### 1.1 brief의 9파일을 그대로 지킨다 (파일 추가 금지)

brief가 지정한 패키지 파일은 `__init__.py`·`models.py`·`rules.py`·`extractor.py`·`verifier.py`·`ledger.py`·`cli.py`·`selftest.py`·`doctor.py` **9개**다. 그래서:

- `errors.py`를 만들지 않는다(D16). 예외 계층(`CGError`와 8개 하위)과 종료 코드 표(`EXIT_*`, `exit_for`)를 **`models.py`** 에 둔다. `models.py`는 패키지 내부 모듈을 import하지 않으므로 "예외가 모델을 안다"는 역참조도 생기지 않는다.
- `paths.py`·`report.py`·`text.py`를 만들지 않는다. 경로 봉인·파일 읽기는 **`extractor.py`**(`read_text_limited`, `resolve_input`), 리포트 렌더는 **`cli.py`**(`render_text`, `render_markdown`)에 둔다. `cli.py`가 렌더를 갖는 것은 계약 위반이 아니다 — 렌더는 stdout/stderr와 같은 경계에 있다.
- 정책 로더는 `rules.py`(카탈로그와 같은 "데이터" 층), 체인·SQL은 `ledger.py`. `verifier.py`는 `ledger`를 **import하지 않는다**(루프에 필요한 수치는 호출자가 `LoopContext`로 넘긴다). 이 금지는 테스트가 단언한다(`test_ledger.py::test_verifier_does_not_import_ledger`).

### 1.2 모듈 책임과 의존 방향

| 모듈 | 책임 | import 허용 | import 금지 |
|---|---|---|---|
| `models.py` | 상수·Enum·dataclass·예외·종료 코드·JSON 직렬화 | 표준 라이브러리만 | **패키지 내부 전부** |
| `rules.py` | `RuleSpec` 카탈로그(C001~C024), 정책 파일 로드·검증·병합·해시, 어휘 파일 로드 | `models` | `ledger`, `cli`, `verifier`, `extractor` |
| `extractor.py` | 텍스트 정규화, 슬롯 파서, 토큰 7종, 금지 규칙, n-gram/식별자, 토큰 근사, 파일 읽기·경로 봉인 | `models` | `ledger`, `cli`, `verifier` |
| `verifier.py` | 판정 8단, `Report` 조립, finding id, override 적용 | `models`, `rules`, `extractor` | `ledger`, `cli` |
| `ledger.py` | DDL·마이그레이션·append-only·체인·history 질의·export 형식·`LoopContext` 조회 | `models` | `verifier`, `extractor`, `cli` |
| `cli.py` | argparse, 명령 디스패치, 파일 입출력 경계, text/md/json 렌더, 종료 코드 | 전부 | (없음) |
| `doctor.py` | D01~D16 | `models`, `rules`, `ledger`, `extractor` | `cli` |
| `selftest.py` | S01~S10 | `models`, `rules`, `extractor`, `verifier`, `ledger` | `cli` |
| `__init__.py` | 버전·공개 API 재수출 | 공개 API가 있는 모듈만 | `cli`(재수출 금지) |

```
cli ──► selftest ──► doctor ──► (ledger, rules, extractor)
 │         │            │
 │         └──► verifier ──► rules ──► models
 │                  │          │
 │                  └──► extractor ──► models
 ├──► verifier ──► …
 ├──► ledger ──► models
 ├──► rules ──► models
 ├──► extractor ──► models
 ├──► doctor / selftest
 └──► models
```

- **파일을 쓰는 곳은 `ledger.py`(DB), `cli.py`(`--out`, export)뿐**이다. `extractor.py`는 읽기만, `verifier.py`는 쓰기 API 자체가 없다.
- `sys.argv`·`sys.stdin`·`sys.stdout`·`sys.stderr`를 만지는 곳은 `cli.py` 하나. `print`도 `cli.py`만.
- 시각은 **인자로 받는다**(`now: datetime`). `models.now_utc()`는 `cli`/`ledger`가 호출하고, `verifier`는 시각을 모른다(결정성).
- 종료 코드 표는 `models.exit_for()` 하나. 다른 모듈은 자기 표를 두지 않는다.

### 1.3 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "compaction-gate"
version = "0.1.0"
description = "Deterministic gate for session-compaction summaries: 6-slot structure, token loss, line evidence, merge and loop checks (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "context", "compaction", "summary", "sqlite", "gate", "stdlib"]

[project.scripts]
compaction-gate = "compaction_gate.cli:main"

[tool.setuptools]
packages = ["compaction_gate"]

[tool.setuptools.package-data]
compaction_gate = [
  "data/policy.default.json",
  "data/vocabulary.ko.txt",
  "data/vocabulary.en.txt",
  "data/stopwords.ko-en.txt",
]
```

### 1.4 런처 두 개 (정확한 내용)

`bin/compaction-gate`:

```python
#!/usr/bin/env python3
"""compaction-gate POSIX launcher — 패키지 루트를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from compaction_gate.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/compaction-gate.cmd` (CRLF 저장):

```bat
@echo off
rem compaction-gate Windows launcher
setlocal
set "ROOT=%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  py -3 -X utf8 "%ROOT%\bin\compaction-gate" %*
) else (
  python -X utf8 "%ROOT%\bin\compaction-gate" %*
)
exit /b %ERRORLEVEL%
```

- 런처는 `%*`를 그대로 넘긴다(한글 경로·공백 보존). `chcp`를 바꾸지 않는다 — CLI가 스트림을 UTF-8로 재설정한다(§10.4).
- `bin/compaction-gate`는 **shebang + 실행 비트**가 필요하다. CI(`ubuntu-latest`)가 `python bin/compaction-gate` 형태로도 부를 수 있어야 한다.

### 1.5 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
.compaction-gate/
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

> **원장을 커밋하는가**: 바이너리 DB는 커밋하지 않는다. 기록은 `export-bridge --for run-journal`·`history --format md`로 사람이 읽는 형태로 내보내 **그 파일만** 커밋한다(README 안내). 감사 체인의 머리는 `verify-chain --json`의 `head`를 CI 아티팩트/커밋 메시지에 남긴다.

### 1.6 `compaction_gate/__init__.py` — 공개 API

```python
"""compaction-gate 공개 API."""
from .models import (
    CGError, InputError, InternalError, LedgerError, PolicyError,
    StoreError, UsageError, Verdict, exit_for,
)
from .extractor import (
    build_ngrams, estimate_tokens, extract_prohibitions, extract_terms,
    normalize, parse_slots, read_text_limited, resolve_input,
)
from .rules import CATALOG, RuleSpec, load_policy, policy_hash
from .verifier import check, decide_exit, verify_summary
from .ledger import (
    LoopContext, initialize, open_ledger, export_bridge, history, record_run,
    replay_report, verify_chain,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "CGError", "InputError", "InternalError", "LedgerError", "PolicyError",
    "StoreError", "UsageError", "Verdict", "exit_for",
    "build_ngrams", "estimate_tokens", "extract_prohibitions", "extract_terms",
    "normalize", "parse_slots", "read_text_limited", "resolve_input",
    "CATALOG", "RuleSpec", "load_policy", "policy_hash",
    "check", "decide_exit", "verify_summary",
    "LoopContext", "initialize", "open_ledger", "export_bridge", "history",
    "record_run", "replay_report", "verify_chain",
]
```

### 1.6.1 `compaction_gate/__main__.py` (정확한 내용)

```python
"""python -m compaction_gate"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
```

### 1.7 README 목차 (구현 시 정확히 이 순서)

1. 한 줄 소개 + "무엇을 막는가" 3줄: **숫자가 사라진 요약** · **근거 없는 요약** · **압축 루프**
2. 설치 없이 실행: `selftest` → `check --source … --summary …` → `history` → `verify-chain`
3. 6슬롯 표(각 슬롯이 무엇을 담고, 무엇을 담지 **않는지**)
4. 규칙 24개 표(코드·이름·기본 심각도·**무엇을 찾지 않는지**)
5. 정책: 기본값과 `provenance`, `--policy`/`--set`, override 규칙
6. 루프·병합 검사가 원장을 필요로 하는 이유(`(session, seq)` 불변)
7. CLI 7명령 + `init`/`version` 요약 표, 종료 코드 표
8. 이웃 도구 연동: `export-bridge` 4종 출력과 **누가 소비하는지**
9. **알려진 한계**: 의미 보존은 판정하지 않음, 한국어 미탐(완곡은 카운트만), 토큰 근사 ±40%, n-gram 임계 미캘리브레이션, 체인은 서명이 아님, cp949 기본 거부, **원장 prev는 3슬롯**, 복합 금액 표기
10. 부록: 정책 전문, 금지 어휘, `cg-cli/1` JSON 스키마, CI 연결(`--expect-head`)

### 1.8 이웃 도구와의 경계

| 도구 | 겹쳐 보이는 지점 | 실제 경계 |
|---|---|---|
| `prefix-guard` | 프롬프트 비용·재처리 | prefix-guard는 **요청 스냅샷**에서 접두사 파괴·재처리 손실을 잰다. 여기는 **압축 산출물의 보존**을 잰다. 압축 1회 = 접두사 전량 재계산이므로, 이 도구의 `tokens_before`가 **원인 쪽 수치**를 제공한다(§1.9.4) |
| `bridge-mem` | 장기 기억 쓰기 | bridge-mem은 **읽기·렌더**와 저장 SSOT. 여기는 `DECISIONS·OPEN`을 **파일로 넘길 후보**를 고른다. 쓰기는 호출자만 한다 |
| `run-journal` | 실행 기록 | run-journal은 **단계·의도·완료**의 증거. 여기는 **압축 판정**의 증거. 압축 이벤트를 run-journal 스키마로 옮기는 것은 호출자 몫(§1.9.2) |
| `budgetctl` | 토큰 지출 | budgetctl은 **호출 예산**을 예약·정산. 여기는 압축에 쓴 토큰의 **전후 수치**를 남긴다. 정산은 호출자가 `budgetctl settle`로 한다(§1.9.3) |
| `output-guard` | 값·스키마 검사 | output-guard는 모델 출력의 **JSON 스키마·합계·기간** 계약. 여기는 **슬롯 텍스트의 보존·근거**. JSON 슬롯은 스키마 검증을 위임한다 |
| `merge-gate` | CI 게이트 0/10/20 | merge-gate는 **diff·시크릿·격리**. 여기는 **컨텍스트 산출물**. 같은 종료 코드 규약을 쓰지만 판정 대상이 겹치지 않는다 |
| `hobble-audit` | 하네스 비용 | hobble-audit은 **하네스 표면의 구조**를 감사. 여기는 **압축 결과물**만. 둘 다 "정적 후보 + 원장" 패턴을 쓰지만 스키마·코드를 공유하지 않는다 |
| `stream-guard` | 꼬리 손실 | stream-guard는 **SSE 스트림의 꼬리**. 여기는 **요약의 항목**. "꼬리 보존" 발상만 공유한다 |

### 1.9 연동 지점 (파일 기반, 코드 공유 0)

> **공통 규약**: 이 도구는 이웃 도구를 **실행하지 않는다**. `export-bridge --for X --out F`가 파일을 만들고, 호출자(에이전트/사람)가 그 파일을 넘긴다. 네 도구 모두 `--json` 출력 하나로 끝나며, 파일은 **원자적으로** 쓴다(§10.7). 스키마 이름은 `cg-<대상>/1`.

#### 1.9.1 `bridge-mem` — 진짜 기계 계약 (키 집합 고정)

`export-bridge --for bridge-mem`이 만드는 JSONL의 각 줄은 **`bridge-mem add --from-json`이 받는 키만** 쓴다(2026-12-11 `bridge-mem/docs/PLAN.md` §5.4 기준: `summary` 필수, `detail`·`kind`·`session_id`·`ts`·`source_ref`·`vector`·`rule_source`·`rule_topic` 허용, **모르는 키는 오류**).

```json
{"summary":"[DECISIONS] force push 금지 — 보호 브랜치에는 직접 push하지 않는다","kind":"decision","session_id":"s-2026-12-11-a","ts":"2026-12-11T14:02:11+09:00","source_ref":"compaction://s-2026-12-11-a/3#DECISIONS:2"}
{"summary":"[CONSTRAINTS] 배포 전 pytest -q 전체 통과 필요 (마감 12/13)","kind":"rule","session_id":"s-2026-12-11-a","ts":"2026-12-11T14:02:11+09:00","source_ref":"compaction://s-2026-12-11-a/3#CONSTRAINTS:1"}
```

- `summary` = `"[SLOT] " + 줄 텍스트`. `kind`는 `DECISIONS` → `decision`, `CONSTRAINTS` → `rule`, `OPEN` → `observation`(bridge-mem의 3종 안에서만).
- `source_ref`는 `compaction://<session>/<seq>#<SLOT>:<line_no>` — 나중에 원장에서 그 줄을 되찾는 주소다.
- `detail`을 넣지 않는다(원문이 없다). `vector`도 넣지 않는다.
- **쓰지 않는 것**: bridge-mem의 DB·코드·경로를 모른다. 같은 디렉터리에 있다고 가정하지 않는다.

#### 1.9.2 `run-journal` — 첨부 파일(소비자 스키마는 상대 것)

`export-bridge --for run-journal`은 `cg-journal/1` 객체를 만든다.

```json
{"schema":"cg-journal/1","run":"s-2026-12-11-a","seq":3,"at":"2026-12-11T14:02:11+09:00",
 "verdict":"BLOCKED","exit":20,"codes":["C012","C005"],"source_sha256":"3f9a…","summary_sha256":"b71c…",
 "step":"compaction-3","intent":"세션 압축 (seq 3)","complete":"BLOCKED: C012 금지규칙 소실"}
```

- run-journal의 `step`/`intent`/`complete` 3줄 모델을 **의미로만** 따른다. 실제 명령 매핑(`run-journal step --run R --step S --key K`)은 호출자 몫이며, 이 파일은 그 입력을 만드는 **재료**다(§0.7-7).

#### 1.9.3 `budgetctl` — 지출 후보(정산은 호출자)

`export-bridge --for budgetctl`은 `cg-budget/1`:

```json
{"schema":"cg-budget/1","job":"compaction","session":"s-2026-12-11-a","run":3,
 "model":null,"in_tokens":412301,"out_tokens":6120,"is_estimate":true,"at":"2026-12-11T14:02:11+09:00"}
```

- `in_tokens`/`out_tokens`는 `--tokens-*`가 없으면 **근사**이고 `is_estimate=true`다. 예산 판정에 쓰려면 호출자가 실측으로 바꿔야 한다.
- 이 도구는 `budgetctl gate`를 부르지 않는다. 압축 호출 전 예산 확인은 **압축하는 쪽**의 일이다.

#### 1.9.4 `prefix-guard` — 원인 쪽 수치

`export-bridge --for prefix-guard`는 `cg-prefix/1`:

```json
{"schema":"cg-prefix/1","session":"s-2026-12-11-a","run":3,"at":"2026-12-11T14:02:11+09:00",
 "prefix_recompute_tokens":412301,"tokens_after":6120,"ratio":0.0148}
```

- `prefix_recompute_tokens` = 압축 직전 컨텍스트 토큰 = 압축 1회가 **전량 재계산시킨 양**의 추정. prefix-guard의 손실 계측에 **원인**을 붙이는 수치다.
- prefix-guard는 이 파일을 읽지 않는다(§0.7-7). 사람이 두 리포트를 나란히 볼 때 쓰는 **증거 첨부**다.

---

## 2. 데이터 흐름과 상태

### 2.1 전체 파이프라인 (`check`)

```
[cli.check]
  --source F  --summary F  [--prev F]  [--session S] [--seq N]
  [--policy P | --set k=v ...]  [--tokens-before N --tokens-after N]
  [--input-format text|json-slots]  [--protect-term V | --protect-regex R] ...
        │
        ▼ ① 경로 봉인 + 상한 읽기 (extractor.resolve_input / read_text_limited)
   SourceText(bytes, chars, sha256, text)      SummaryText(...)      PrevText | None
        │  원문 텍스트는 여기서만 존재하고 **원장·리포트로 나가지 않는다**
        ▼ ② 정규화 (extractor.normalize: BOM/CRLF/NFC/제어문자/zero-width)
   norm_source  norm_summary  norm_prev
        │
        ▼ ③ 구조 (extractor.parse_slots)
   SlotBlock[6] = (slot, lines[(line_no, text, text_sha256)], header_line)
   parse_warnings = ["order", "alias", "fence", "long_line", ...]
        │
        ▼ ④ 토큰 (extractor.extract_terms / extract_prohibitions)
   TermIndex(source): (kind -> {value -> TermOcc})   TermIndex(summary): …
   Prohibition[source]: (key_tokens, object, polarity, line, raw)
        │
        ▼ ⑤ 근거 (verifier.evidence_of, 줄마다)
   Evidence[line] = (kind, ref, coverage, score)
        │
        ▼ ⑥ 판정 24규칙 (verifier.check_* — §7.8 고정 순서)
   Finding[]  +  집계치(unevidenced_ratio, carry_ratio, lost, flips, conflicts)
        │
        ▼ ⑦ 원장 문맥 + 체인 테일 (ledger.loop_context / ledger.verify_tail — 읽기 전용)
   LoopContext(consecutive, prev_sha, recorded_*, parent_known, chain_ok)
        │   recorded_*가 있으면 **여기서** C024(seq_conflict)를 판정한다(기록 단계까지 미루지 않는다)
        ▼ ⑧ override 적용 (--waive CODE [--waive-line N] --reason …)  ── WARN까지만
   Finding[] (조정됨)
        │
        ▼ ⑨ Report 조립 + verdict/exit (verifier.decide_exit)
   Report
        │
        ▼ ⑩ 원장 기록 (ledger.record_run: runs + slots + terms + findings + overrides + audit, 한 트랜잭션)
   RecordResult(run_id, unchanged, recorded, chain_head)   [--dry-run/--no-record 이면 생략]
        │   unchanged면 **재계산하지 않고** 기존 행에서 복원한 Report로 교체한다(ledger.replay_report)
        ▼ ⑪ 출력 (text/md/json, --out은 원자적)
   stdout / file
```

- ①~⑨는 **읽기 전용**이다. 원장 쓰기는 ⑩ 하나뿐이고, ⑩은 판정 결과를 **이미 다 계산한 뒤** 한 트랜잭션으로 쓴다(부분 기록 없음).
- **`recorded`·`run_id`·`chain_head`는 ⑩의 결과다.** ⑨의 Report는 `recorded=false`로 조립되고, ⑩이 성공하면 그 세 필드만 교체해 ⑪에서 낸다(JSON 키 순서·나머지 필드는 불변). 그래서 `--json`의 `recorded=true`는 **커밋된 뒤에만** 나온다.
- **`unchanged`(G16)**: ⑩이 `unchanged=true`를 돌려주면 ⑨의 Report를 버리고 `ledger.replay_report(run_id)`로 기존 판정을 **복원**해 ⑪에 낸다. 이유: 같은 입력이라도 정책 파일이 바뀌었으면 재계산 결과가 달라지므로, "그때의 판정"을 재생해야 멱등이다(테스트 `T-MRG-15`).
- **`seq_conflict`의 두 시점**: ⑦(조회)에서 먼저 잡고, ⑩의 동시 삽입 경쟁에서도 잡는다. ⑩이 경쟁으로 `seq_conflict`를 돌려주면 CLI는 `LoopContext`를 새로 읽어 `check()`를 **최대 1회** 재실행하고 그 Report를 낸다(재실행도 충돌하면 `CG-L012`).
- `--dry-run`은 ⑩을 생략하고 `run_id=null`·`recorded=false`를 출력한다(CI 미리보기). `--no-record`와의 차이는 **루프 문맥을 읽는가**다: `--dry-run`은 ⑦을 수행해 C022·C024를 판정하고, `--no-record`는 ⑦ 없이 진행한다(consecutive·계보 검사 면제, 경고 `unrecorded`).
- **`--dry-run`은 원장을 만들지 않는다.** 원장이 없으면 `LedgerMissing` 문맥(`lineage_depth=0`, `chain_ok=true`)으로 진행하고 경고 `ledger_missing`을 남긴다(자동 `init`은 `init`·`check` 본실행만).
- 어느 단계에서 예외가 나도 **⑩은 실행되지 않는다**(fail-closed). 그래서 원장에는 항상 **완결된 판정**만 남는다.
- **⑪이 실패해도 ⑩은 되돌리지 않는다.** `--out` 쓰기 실패는 exit 1(`CG-S004`)이고, 메시지에 "판정은 원장에 기록되었다(run N)"를 넣어 호출자가 재실행해도 멱등(unchanged)임을 알린다(§11.2).

### 2.2 판정 결정 (심각도 → verdict → exit)

| 단계 | 규칙 |
|---|---|
| finding 심각도 | `rules.CATALOG[code].severity` 기본 → **sub_code 별 기본값** → **비율 에스컬레이션**(C018 종류별, C019·C021) → **override**(WARN까지만) |
| verdict | finding이 하나도 없으면 `PASS`, 최대 심각도가 `WARN`이면 `WARN`, `BLOCK`이 하나라도 있으면 `BLOCKED` |
| exit | `PASS→0`, `WARN→10`, `BLOCKED→20`. 사용법·입력 오류 `2`, 환경·내부 `1`, SIGINT `130` |
| override | `BLOCK→WARN`으로만 내린다. `WARN→PASS` 불가. `--strict`면 override를 **전부 무시**. 대상 제외: `C023`·`C024`·`C022(consecutive)` |
| `--strict` | ① override 무시 ② `policy.severity.strict_escalate`(기본 `C015,C016,C020,C021,C022`)를 BLOCK으로 승격 ③ `C019`는 `warn_ratio`에서 BLOCK |
| finding 상한 | `limits.max_findings`(기본 500)를 넘으면 **심각도 높은 순·코드 순·줄 순**으로 자르고 `truncated_blocks=true`. `counts`는 자르기 **전** 값(판정은 그대로) |

- **verdict는 finding에서만 나온다.** "경고 문자열(warnings)"은 판정을 바꾸지 않는다(`truncated`, `long_lines`, `cp949`, `terms_truncated`). 그 구분을 JSON에서도 지킨다(`data.warnings[]` vs `data.findings[]`).
- **C024(SOURCE_INTEGRITY)가 나면 다른 코드의 판정은 의미가 없다** — verdict는 BLOCKED이고, `codes`에는 C024와 계산된 코드가 모두 남되 `data.integrity_blocked=true`로 표시한다. 호출자는 "요약을 고쳐라"가 아니라 "입력을 확인하라"로 읽어야 한다.

### 2.3 세션·압축 수명과 `consecutive`의 정확한 정의

```
compaction_sessions
  s-A (parent NULL)          s-B (parent s-A)         s-C (parent NULL, 새 대화)
   seq1  seq2  seq3            seq1                     seq1
   cons 1    2    3           cons 4                    cons 1
```

- `seq`는 **세션 안에서 1부터** 증가한다. 호출자가 `--seq`를 주지 않으면 `max(seq)+1`로 자동 배정한다(원장에 세션이 없으면 1).
- `consecutive`는 **계보(lineage) 안의 압축 횟수**다. 삽입 시 다음 식으로 계산해 **행에 저장**한다(나중에 바꾸지 않는다 — append-only):

```python
def compute_consecutive(prev_run: RunRow | None, parent_last: RunRow | None) -> int:
    """consecutive = (직전 런의 consecutive) + 1, 없으면 1.

    prev_run    = 같은 session 의 seq-1 (seq > 1 일 때)
    parent_last = parent_session 의 max(seq) 런 (seq == 1 일 때)
    둘 다 없으면 1.
    """
    base = prev_run or parent_last
    return 1 if base is None else base.consecutive + 1
```

- **seq 불연속은 오류다**: `--seq 5`인데 `(session,4)`가 없으면 `C024`(BLOCK, `sub_code=gappped_seq`)이고 기록은 하되 `integrity_blocked=true`. 구멍 난 시퀀스는 "루프 카운트를 숨긴" 흔적이다(D11).
- **계보 리셋은 정당하다**: 새 대화(`parent` 없음)는 `consecutive=1`로 시작한다. 원문을 새로 읽어 컨텍스트를 다시 채운 경우가 그렇다. 다만 `--parent`를 주면 **부모가 원장에 있어야** 하고, 없으면 `C024`(`parent_unknown`)다.
- `consecutive`가 세는 것은 "압축을 몇 번 했나"이지 "토큰이 줄었나"가 아니다. 토큰이 실제로 줄었는지는 `ratio`(C020)가 따로 본다. 두 축을 섞으면 "압축했지만 안 줄었다"를 놓친다.
- 세션 행은 `init`/첫 `check`에서 만들고, `--session`이 없으면 **임시 세션**을 만든다. id는 `local:` + `sha256(절대경로의 posix 표기)[:8]`이다(원본 stem을 쓰지 않는다 — 한글·공백 stem은 세션 id 문자셋 `[A-Za-z0-9._:-]`을 위반하고, 다른 디렉터리의 같은 stem이 한 세션으로 섮이면 거짓 C022·C023이 난다). 임시 세션은 `parent`가 없고 `lineage_depth=0`으로 **명시**되어 C022의 consecutive 검사가 발동하지 않는다(경고 `session_implicit` + `detail`에 stem 미리보기). 같은 임시 세션을 다시 쓰면 `seq`는 2로 늘지만 `consecutive` 검사는 여전히 면제된다 — 루프 검사를 받으려면 `--session`을 준다.

### 2.4 실패 시 동작 (fail-closed 표)

| 상황 | 동작 | exit | 원장 |
|---|---|---|---|
| `--source` 없음/디렉터리/읽기 실패 | `CG-S001` | 2 | 무변경 |
| 원문이 상한 초과 | **거부하지 않는다.** 앞 `max_source_bytes`만 읽고 `warnings+=["source_truncated"]` | 계속 | `source_truncated=1` |
| 원문 cp949/디코딩 불가 | `CG-S003`(힌트 `--allow-cp949`) | 2 | 무변경 |
| 요약이 6슬롯이 아님 | **거부하지 않는다.** `C001` finding이 되고 나머지 검사는 가능한 만큼 한다 | 0/10/20 | 기록 |
| 요약 줄이 상한(4,000자) 초과 | 그 줄을 4,000자에서 자르고 `warnings+=["long_line:N"]` | 계속 | `long_lines` |
| 토큰이 종류별 상한 초과 | 앞에서부터 `max_terms_per_kind`만 쓰고 `warnings+=["terms_truncated:kind"]` | 계속 | `terms_truncated` |
| finding 500 초과 | 잘라내고 `truncated_blocks=true`, `counts`는 **실제 계산값** | 계속 | 기록 |
| 정책 키 오타/타입 오류 | `CG-P002`(줄 번호·키) | 2 | 무변경 |
| 정책 파일 없음 | `CG-P001` | 2 | 무변경 |
| 원장 없음(`check`, 본실행) | 자동 `init`(디렉터리 생성 + WAL). `--no-record`면 원장 없이 판정 | 0/10/20 | 생성 |
| 원장 없음 + `--dry-run` | **만들지 않는다.** `LedgerMissing` 문맥(`lineage_depth=0`) + 경고 `ledger_missing` | 0/10/20 | 무변경(생성 금지) |
| 체인 테일 손상(`check`, `limits.chain_verify_tail`) | `C024`(`chain_broken`)·`integrity_blocked=true`·**기록 거부** | 20 | 무변경 |
| `meta.chain_len` > `MAX(audit_events.seq)` 또는 `audit_events` 비어 있음 | `C024`(`chain_broken`)·기록 거부(꼬리 삭제·원장 교체 탐지) | 20 | 무변경 |
| `--db`가 `:memory:`·`file:` URI·`?`/`#` 포함 경로 | `CG-S002` | 2 | 무변경 |
| ⑪ 출력 실패(⑩ 뒤) | `CG-S004`, 메시지에 "판정은 원장에 기록되었다(run N)" | 1 | **기록됨**(재실행은 멱등) |
| 원장이 우리 것이 아님 | `CG-L002` | 1 | 무변경 |
| 원장 스키마 미래 버전 | `CG-L003` | 1 | 무변경 |
| 같은 `(session,seq)`에 **같은** 입력 | 멱등: `unchanged=true`, 기존 run의 verdict를 그대로 출력 | **기존 exit** | 무변경 |
| 같은 `(session,seq)`에 **다른** 입력 | `C024`(`seq_conflict`), `recorded=false` | 20 | run은 만들지 않고 **감사 이벤트 1건**(`subject='seq_conflict'`)만 남긴다 |
| 부모 세션 없음 | `C024`(`parent_unknown`) | 20 | 기록 |
| `--prev` sha가 원장의 직전 요약과 다름 | `C024`(`prev_mismatch`) | 20 | 기록 |
| 체인 손상(`verify-chain`) | `CG-L010` → `ChainBroken` | **20** | 무변경 |
| 규칙 없는 `--waive` | `CG-U004` | 2 | 무변경 |
| BLOCK을 PASS로 waive 시도 | `CG-U005` | 2 | 무변경 |
| 예상 밖 예외 | `CG-X001`(`--verbose`만 traceback) | 1 | 무변경(트랜잭션 롤백) |

### 2.5 override(waive)의 상태와 규칙

- 문법: `check --waive C012 --waive-line 2 --reason "4e5f… 제목줄이 슬롯 헤더로 오인됨"`. 한 번에 최대 20개, 같은 코드+줄 중복은 `CG-U004`.
- **대상**: `(code, slot, line_no)` 또는 `(code, term_kind, term_value)` 중 하나. 지정이 모호하면(같은 코드·줄에 finding 2개) `CG-U006`.
- **효과**: 그 finding의 심각도를 **WARN으로 내린다**. `PASS`로는 못 내린다(D17). `counts.waived`에 수를 남기고, `codes`에서 빼지 않는다(코드는 남고 심각도만 내려간다).
- **사유**: `strip()` 후 **40자 이상**. 미달이면 `CG-U005`.
- **기록**: `compaction_overrides` 행 + `audit_events(kind='waive')`. 나중에 `history --waived`로 "무엇을 왜 넘겼나"가 나온다.
- **`--strict`**: override를 **읽지 않는다**(원래 심각도로 판정). CI에서는 `--strict`만 쓴다.
- **금지**: override로 `C024`·`C023`·`C019`를 내릴 수 없다. 그리고 **`C022`의 `consecutive` sub_code도 내릴 수 없다**(계보·루프는 데이터 무결성이라 예외 불가). 시도하면 `CG-U007`. `C022`의 `premature`·`window_full`(둘 다 WARN)은 override 대상이 아니다(이미 WARN).

---

## 3. 데이터 모델 (`models.py` — 정확한 내용)

> 이 절의 코드는 **계약**이다. 필드 이름·순서·기본값을 바꾸지 않는다. `frozen=True`는 테스트·리포트·원장이 같은 객체를 공유해도 변하지 않게 하기 위함이다.

### 3.1 상수·Enum

```python
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x434F4D47          # 'COMG' = 1129270599
ENGINE = "compaction-gate"
DEFAULT_DB_REL = ".compaction-gate/ledger.db"
DEFAULT_POLICY_REL = "compaction-gate.policy.json"
ENV_DB = "COMPACTION_GATE_DB"
ENV_POLICY = "COMPACTION_GATE_POLICY"
ENV_ACTOR = "COMPACTION_GATE_ACTOR"

# --- 종료 코드 (정본) ---
EXIT_PASS = 0
EXIT_ENV = 1
EXIT_USAGE = 2
EXIT_WARN = 10
EXIT_BLOCKED = 20
EXIT_SIGINT = 130

# --- 절대 상한(정책으로 **낮출 수만** 있다; 올리는 것은 위험) ---
ABSOLUTE_MAX_SOURCE_BYTES = 64 * 1024 * 1024
ABSOLUTE_MAX_SUMMARY_BYTES = 8 * 1024 * 1024
ABSOLUTE_MAX_TERMS_PER_KIND = 50_000
ABSOLUTE_MAX_LINE_CHARS = 65_536
ABSOLUTE_MAX_LINES = 20_000
MAX_SESSION_DEPTH = 16             # parent 사슬 추적 상한
BUSY_TIMEOUT_MS = 5_000
BUSY_RETRIES = 3
BUSY_BACKOFF_MS = (50, 150, 400)
CHAIN_VERSION = "cg-chain/1"
GENESIS_HASH = "0" * 64
CHAIN_VERIFY_LIMIT = 50_000
SLOT_ORDER = ("GOAL", "CONSTRAINTS", "PROGRESS", "DECISIONS", "OPEN", "NEXT")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """로컬 오프셋을 붙인 ISO8601(초 단위). 예: 2026-12-11T14:02:11+09:00"""
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


class _StrEnum(str, Enum):
    """`str(x)`/f-string/`"%s"`가 멤버 **이름**(`Verdict.PASS`)이 아니라 값을 돌려주게 한다.

    `str, Enum` 믹스인은 `__str__`을 덮어쓰지 않으므로, 이것을 빠뜨리면
    `str(Verdict.PASS) == "Verdict.PASS"`가 되고 종료 코드 표 조회가 KeyError로 죽는다.
    모든 Enum은 이 기반을 쓴다. 테스트: `test_cli.py::test_enum_str_roundtrip`.
    """

    __str__ = str.__str__
    __format__ = str.__format__


class Verdict(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCKED = "BLOCKED"

    @property
    def exit_code(self) -> int:
        return {"PASS": EXIT_PASS, "WARN": EXIT_WARN, "BLOCKED": EXIT_BLOCKED}[self.value]

    @property
    def rank(self) -> int:
        return {"PASS": 0, "WARN": 1, "BLOCKED": 2}[self.value]


class Severity(_StrEnum):
    INFO = "INFO"
    WARN = "WARN"
    BLOCK = "BLOCK"

    @property
    def verdict(self) -> Verdict:
        return {"INFO": Verdict.PASS, "WARN": Verdict.WARN, "BLOCK": Verdict.BLOCKED}[self.value]


class Slot(_StrEnum):
    GOAL = "GOAL"
    CONSTRAINTS = "CONSTRAINTS"
    PROGRESS = "PROGRESS"
    DECISIONS = "DECISIONS"
    OPEN = "OPEN"
    NEXT = "NEXT"

    @property
    def index(self) -> int:
        return SLOT_ORDER.index(self.value)


class TermKind(_StrEnum):
    MONEY = "money"
    NUMBER = "number"
    DATE = "date"
    PATH = "path"
    URL = "url"
    COMMAND = "command"
    ID = "id"

    @property
    def is_value(self) -> bool:
        """값 종류(환각이면 BLOCK): 금액·숫자·날짜·경로."""
        return self in (TermKind.MONEY, TermKind.NUMBER, TermKind.DATE, TermKind.PATH)


class Evidence(_StrEnum):
    QUOTED = "QUOTED"
    TERM = "TERM"
    NGRAM = "NGRAM"
    NONE = "NONE"
    EXEMPT = "EXEMPT"          # NEXT: n-gram 면제

    @property
    def rank(self) -> int:
        return {"QUOTED": 4, "TERM": 3, "NGRAM": 2, "EXEMPT": 1, "NONE": 0}[self.value]


class Polarity(_StrEnum):
    NEG = "NEG"                # 금지·부정
    POS = "POS"                # 허용·긍정
    UNKNOWN = "UNKNOWN"


class CheckStatus(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"
```

### 3.2 입력 값 객체 (`Term`·`SummaryLine`·`SlotBlock`·`Prohibition`)

```python
@dataclass(frozen=True, slots=True)
class Term:
    """토큰 1개. `value`는 **정규화 키**이고 `raw`는 사람이 읽을 원 표기다."""
    kind: TermKind
    value: str                 # 예: "KRW:1230000", "2026-12-11", "path:bin/cli.py", "id:PR4"
    raw: str                   # 예: "₩1,230,000"
    first_offset: int          # 정규화 텍스트 안 첫 등장 위치(문자)
    occurrences: int = 1
    protected: bool = False    # 보호 구간·임계 패턴·--protect-* 에 걸림

    def key(self) -> tuple[str, str]:
        return (self.kind.value, self.value)


@dataclass(frozen=True, slots=True)
class SummaryLine:
    slot: Slot
    line_no: int               # 물리 줄(1-based)
    text: str                  # 불릿·번호 제거 + 공백 정리(정규화 후)
    normalized: str            # 비교용(소문자·구두점 접기)
    text_sha256: str           # sha256(normalized) 64 hex
    terms: tuple[Term, ...] = ()
    quotes: tuple[str, ...] = ()     # 백틱·따옴표 안의 구절(정규화 전 원 표기)
    polarity: Polarity = Polarity.UNKNOWN


@dataclass(frozen=True, slots=True)
class SlotBlock:
    slot: Slot
    header_line: int | None      # 헤더가 없으면 None
    header_text: str | None      # 정규화된 헤더 텍스트(재구성·원장 저장용)
    lines: tuple[SummaryLine, ...]

    @property
    def is_empty(self) -> bool:
        return len(self.lines) == 0


@dataclass(frozen=True, slots=True)
class Prohibition:
    """원문의 금지 규칙 1건."""
    raw: str                      # 원문 문장(미리보기용, 저장 안 함)
    line_no: int
    polarity: Polarity            # 언제나 NEG (추출기가 NEG만 만든다)
    marker: str                   # "절대"·"하지 마"·"NEVER" …
    core: tuple[str, ...]         # 대상·동작 핵심 토큰(정규화, 정렬, 중복 제거)
    terms: tuple[Term, ...]       # 문장 안의 토큰(날짜·경로 등)
    protected: bool = True

    def is_same_rule(self, other: "Prohibition") -> bool:
        """core 겹침 Jaccard >= policy.prohibition.same_rule_jaccard."""
        ...


@dataclass(frozen=True, slots=True)
class TermIndex:
    by_kind: Mapping[TermKind, Mapping[str, Term]]
    all_terms: tuple[Term, ...]
    truncated: tuple[str, ...]     # 상한에 걸린 kind

    def has(self, kind: TermKind, value: str) -> bool: ...
    def count(self, kind: TermKind) -> int: ...


@dataclass(frozen=True, slots=True)
class NgramIndex:
    """원문의 근거 지문 3종. 어느 하나가 겹치면 근거가 있다(OR, max).

    왜 3종인가: 한국어는 형태소 분석기 없이 **어절**이 가장 안정적인 단위이고, 짧은 어절이 많은
    문장은 문자 5-gram 겹침이 구조적으로 낮다(3~4음절 어절 둘이면 5-gram이 거의 없다).
    그래서 어절 1-gram(불용어 제거)·음절 2-gram·문자 n-gram을 모두 만들어 **가장 높은 겹침**을 쓴다.
    """
    n: int = 5
    grams: frozenset[int] = frozenset()          # 문자 n-gram: blake2b(8B) 해시(결정성)
    kgrams: frozenset[int] = frozenset()         # 한글 음절 2-gram(자모 결합 후, 비한글은 경계)
    words: frozenset[str] = frozenset()          # 어절 1-gram(정규화·소문자·불용어 제거, 조사 접미 제거)
    identifiers: frozenset[str] = frozenset()    # 소문자 식별자(파일 stem·플래그·버전·이름)

    def coverage(self, text: str) -> float: ...          # 문자 n-gram 겹침
    def korean_coverage(self, text: str) -> float: ...    # 음절 2-gram 겹침(한글 음절이 2개 미만이면 -1.0)
    def word_coverage(self, text: str) -> float: ...      # 어절 겹침(어절이 2개 미만이면 -1.0)
    def best_coverage(self, text: str) -> tuple[float, str]: ...   # (max, "char"|"syll"|"word")
    def matched_identifiers(self, text: str) -> int: ...


@dataclass(frozen=True, slots=True)
class ProtectSpec:
    """`--protect-term`/`--protect-regex`/`--protect-tail`의 모음."""
    terms: frozenset[str] = frozenset()          # 정규화 값(`KRW:1230000`)
    regexes: tuple[Any, ...] = ()                # 컴파일된 패턴(길이·안전 검사 통과)
    tail_chars: int | None = None                # 이번 실행만 보호 구간 길이 덮기
```

- `SummaryMeta`는 `SourceMeta`의 **별칭**이다(같은 필드: path·abs_path·sha256·chars·bytes_read·truncated·encoding·warnings). 요약도 파일에서 같은 방식으로 읽기 때문이다. `models.py`에서 `SummaryMeta = SourceMeta`로 둔다.

### 3.3 판정 값 객체 (`Finding`·`Report`·`LoopContext`)

```python
@dataclass(frozen=True, slots=True)
class Finding:
    finding_id: str               # 16 hex, §6.7
    code: str                     # "C005"
    severity: Severity
    sub_code: str = ""            # "protected" | "ratio" | "longer" …
    slot: Slot | None = None
    line_no: int | None = None
    term_kind: TermKind | None = None
    term_value: str | None = None
    detail: str = ""              # 사람이 읽는 1~2문장(원문 인용 금지, 값만)
    evidence_ref: str = ""        # "source@L412" | "prev@DECISIONS:2" | "policy:loss.protect_tail_chars"
    policy_key: str = ""          # 이 판정을 만든 정책 키
    waived: bool = False

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class TermRef:
    kind: TermKind
    value: str
    raw: str
    occurrences: int = 1
    protected: bool = False
    source_line: int | None = None

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Flip:
    prohibition: Prohibition      # 원문 규칙(원문 텍스트는 to_dict에서 빠진다)
    summary_slot: Slot
    summary_line: int
    summary_text: str             # 미리보기로만 나간다
    matched_core: tuple[str, ...]
    marker_found: str | None      # 요약 쪽에서 찾은 긍정 표지(없으면 None)

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class LoopContext:
    """`verifier`가 원장을 모른 채 루프·계보를 판정하기 위한 값 묶음.

    `ledger.loop_context()`가 만들고, `--no-record`에서는 `LoopContext.empty(session_id, seq)`가
    들어온다(lineage_depth=0 → consecutive 검사 면제). `--dry-run`은 실제 문맥을 읽되 recorded=False.
    """
    session_id: str
    seq: int
    consecutive: int = 1
    lineage_depth: int = 1
    prev_summary_sha256: str | None = None      # 직전 런의 요약 sha
    prev_decisions: int = 0                     # 직전 런의 DECISIONS 항목 수
    recorded_summary_sha256: str | None = None  # 같은 (session,seq) 기존 행
    recorded_source_sha256: str | None = None
    parent_known: bool = True
    seq_contiguous: bool = True
    chain_ok: bool = True                        # ledger.verify_tail 결과(False → C024 chain_broken)
    ledger_missing: bool = False                 # --dry-run + 원장 없음(자동 init 금지)
    effective_window: int | None = None
    recorded: bool = False

    @classmethod
    def empty(cls, session_id: str, seq: int) -> "LoopContext": ...


@dataclass(frozen=True, slots=True)
class Report:
    # 판정
    verdict: Verdict
    exit_code: int
    findings: tuple[Finding, ...]
    codes: tuple[str, ...]                 # 중복 제거, 정렬
    counts: Mapping[str, int]              # {"block":n,"warn":n,"info":n,"waived":n} — block/warn/info는 effective
    # 구조
    slots_found: tuple[Slot, ...]
    slots_missing: tuple[Slot, ...]
    slots_empty: tuple[Slot, ...]
    slot_order_ok: bool
    lines_total: int
    # 근거
    lines_unevidenced: int
    unevidenced_ratio: float
    evidence_mix: Mapping[str, int]        # {"QUOTED":n,"TERM":n,"NGRAM":n,"EXEMPT":n,"NONE":n}
    evidence_kinds: Mapping[str, int]      # NGRAM 근거가 어느 지문으로 성립했나 {"char":n,"syll":n,"word":n}
    # 토큰
    terms_source: Mapping[str, int]        # kind -> count
    terms_summary: Mapping[str, int]
    lost: tuple[TermRef, ...]              # 보호 토큰 소실(최대 max_block_terms)
    lost_unprotected: Mapping[str, int]    # kind -> count(비보호 소실)
    unsupported: tuple[TermRef, ...]       # 요약에만 있는 토큰
    flips: tuple[Flip, ...]
    conflicts: int
    prohibition_suspected: int             # 완곡·이중부정 "의심" 문장 수(판정 아님 — 미탐 가시화, §5.5.2)
    # 병합·루프·형태
    carry_ratio: float | None
    consecutive: int
    seq: int
    session_id: str
    ratio: float | None
    tokens_before: int | None
    tokens_after: int | None
    is_estimate: bool
    # 재현
    policy_name: str
    policy_sha256: str
    source_sha256: str
    summary_sha256: str
    prev_summary_sha256: str | None
    created_at: str
    recorded: bool
    run_id: int | None
    chain_head: str | None                 # ⑩ 뒤에만 채워진다(감사 체인의 머리, CI 고정용)
    warnings: tuple[str, ...]              # 입력 수준 경고(판정 아님)
    integrity_blocked: bool = False
    truncated_blocks: bool = False         # max_findings로 잘렸다(판정은 자르기 전 counts로 한다)

    @property
    def has_block(self) -> bool: ...
    def to_json(self) -> dict[str, Any]: ...      # "cg-check/1" (원장 기록은 ledger.record_run이 받는다)
```

`Report.to_json()`의 키 순서(고정): `schema, verdict, exit_code, counts{block,warn,info,waived}, truncated_blocks, session_id, seq,
consecutive, ratio, tokens{before,after,is_estimate}, slots{found,missing,empty,order_ok,lines_total},
evidence{total,unevidenced,ratio,mix}, terms{source,summary,lost,lost_unprotected,unsupported},
findings[], flips[], conflicts, prohibition_suspected, carry_ratio, policy{name,sha256},
inputs{source_sha256,summary_sha256,prev_summary_sha256}, created_at, recorded, run_id, chain_head, warnings[],
integrity_blocked`.

- `lost[]`/`unsupported[]`는 `TermRef.to_dict()`(`kind,value,raw,occurrences,protected,source_line`)이고, `raw`는 **미리보기**로 새니타이즈된다.

### 3.4 예외 계층과 종료 코드 표 (`models.py`)

```python
class CGError(Exception):
    """모든 오류의 뿌리. `code`·`message`·`hint`·`exit_code`를 갖는다."""
    code: str = "CG-X001"
    exit_code: int = EXIT_ENV

    def __init__(self, message: str, *, hint: str = "", code: str | None = None,
                 exit_code: int | None = None) -> None: ...

    def to_dict(self) -> dict[str, Any]: ...


class UsageError(CGError):        # CG-U***, exit 2
    code = "CG-U001"
    exit_code = EXIT_USAGE


class InputError(CGError):        # CG-V***, exit 2 (입력 내용 문제)
    code = "CG-V001"
    exit_code = EXIT_USAGE


class PolicyError(InputError):    # CG-P***, exit 2
    code = "CG-P001"


class StoreError(CGError):        # CG-S***, exit 1 (파일·경로)
    code = "CG-S001"
    exit_code = EXIT_ENV


class LedgerError(CGError):       # CG-L***, exit 1 (DB)
    code = "CG-L001"
    exit_code = EXIT_ENV


class ChainBroken(LedgerError):   # CG-L010, **exit 20** (예외: 체인 손상은 판정)
    code = "CG-L010"
    exit_code = EXIT_BLOCKED


class InternalError(CGError):     # CG-X001, exit 1
    code = "CG-X001"
    exit_code = EXIT_ENV


def exit_for(verdict: Verdict) -> int:
    return verdict.exit_code
```

**오류 코드 전체(§11.2와 같은 표 — 이 표가 정본이고 §11.2는 요약이다)**:

| 코드 | 뜻 | exit | 발생 지점 |
|---|---|---|---|
| `CG-U001` | 사용법 오류(argparse·알 수 없는 옵션·서브커맨드) | 2 | `cli` |
| `CG-U002` | 필수 옵션 누락(`--source`/`--summary`) | 2 | `cli.check` |
| `CG-U003` | 상호 배타 옵션(`--dry-run`+`--no-record`, `--prev`+`--no-prev`) | 2 | `cli.check` |
| `CG-U004` | `--waive` 대상 없음·중복·최대 개수 초과 | 2 | `cli.check` |
| `CG-U005` | `--waive` 사유 40자 미만 | 2 | `cli.check` |
| `CG-U006` | `--waive` 대상이 모호(같은 코드·줄에 finding 2개) | 2 | `cli.check` |
| `CG-U007` | `--waive` 금지 코드(`C024`·`C023`) | 2 | `cli.check` |
| `CG-U008` | `export-bridge --for` 값 오류 | 2 | `cli` |
| `CG-U009` | `--set` 문법 오류(`key=value` 아님) | 2 | `cli` |
| `CG-V001` | 입력 파일 비어 있음(0바이트) | 2 | `extractor` |
| `CG-V002` | 요약에 슬롯 헤더가 **하나도** 없음(6슬롯 판정 불가) | 2 | `cli.check`(힌트 `--format text`/`json-slots`) |
| `CG-V003` | `--input-format json-slots`인데 JSON 파싱 실패 | 2 | `extractor` |
| `CG-V004` | `--seq`가 0 이하·정수 아님 | 2 | `cli` |
| `CG-V005` | `--tokens-before`/`--tokens-after`가 음수·비정수 | 2 | `cli` |
| `CG-P001` | 정책 파일 없음 | 2 | `rules` |
| `CG-P002` | 정책 키 오타·타입 오류·범위 밖(줄 번호·키 포함) | 2 | `rules` |
| `CG-P003` | YAML 부분집합 문법 오류(줄 번호) | 2 | `rules` |
| `CG-P004` | 정책 해시 불일치(`--expect-policy-sha`) | 2 | `cli` |
| `CG-S001` | 입력 파일 없음·디렉터리·읽기 실패 | 2 | `extractor.resolve_input` |
| `CG-S002` | 경로 봉인 위반(`..`·드라이브·UNC·심볼릭/정션 탈출·다른 드라이브 `commonpath`) **또는 `--db`/`--out`이 `:memory:`·`file:` URI·`?`/`#` 포함 경로** | 2 | `extractor.resolve_input`/`ledger.resolve_db_path` |
| `CG-S003` | 디코딩 실패(UTF-8 아님, cp949 미허용) | 2 | `extractor.read_text_limited` |
| `CG-S004` | 출력 파일 쓰기 실패·원자적 교체 실패 | 1 | `cli.write_atomic` |
| `CG-S005` | `--db`가 링크·reparse point | 1 | `ledger.open_ledger` |
| `CG-S006` | 사용자 정규식(`--protect-regex`) 상한·안전 검사 실패 | 2 | `extractor.compile_safe` |
| `CG-L001` | 원장 없음(`history`/`verify-chain`/`export-bridge`) | 1 | `ledger` |
| `CG-L002` | 원장이 우리 것이 아님(`application_id` 불일치) | 1 | `ledger.identify` |
| `CG-L003` | 원장 스키마가 미래 버전 | 1 | `ledger.identify` |
| `CG-L004` | DB 잠김(재시도 후에도) | 1 | `ledger.connect` |
| `CG-L005` | SQLite 오류(손상·IO) | 1 | `ledger` |
| `CG-L006` | DB 경로가 열린 뒤 바뀜(동일성 불일치) | 1 | `ledger.identify` |
| `CG-L010` | 감사 체인 손상 | **20** | `ledger.verify_chain` |
| `CG-L011` | 체인 머리 불일치(`--expect-head`) | **20** | `ledger.verify_chain` |
| `CG-L012` | `(session,seq)` 중복 삽입(경쟁) | 1 → 재시도 안내 | `ledger.record_run` |
| `CG-L013` | 같은 `session_id`에 다른 `parent`/`root` | 1 | `ledger.ensure_session` |
| `CG-L014` | 같은 정책 sha에 다른 JSON(해시 불일치·조작) | 1 | `ledger.ensure_policy` |
| `CG-X001` | 예상 밖 예외 | 1 | `cli.main` |

### 3.5 직렬화 규칙 (모든 JSON 공통)

1. 인코딩: UTF-8, `ensure_ascii=False`, `newline="\n"`. Windows에서도 CRLF를 쓰지 않는다.
2. 정본 직렬화(`canonical_json`): `sort_keys=True`, `separators=(",", ":")`, `allow_nan=False`, `ensure_ascii=False`. 해시·정책 비교는 **이 직렬화의 UTF-8 바이트**로 한다.
3. 실수는 `round(x, 6)`. `float("inf")`/`NaN`은 만들지 않는다(비율은 0으로 나누기 전에 검사).
4. 시각은 `now_iso()` 형식(`+09:00` 오프셋). 비교는 문자열이 아니라 `datetime.fromisoformat`으로 한다.
5. 경로는 **posix 상대경로**로 출력한다(`bin/cli.py`). 절대경로는 `root`/`db` 필드에만.
6. 요약 줄 텍스트는 `preview`(새니타이즈·160자)로만 출력한다. `text_sha256`은 항상 있다.
7. `null`과 빈 배열을 구분한다: 값이 없으면 `null`, 있으면 `[]`. "없음"을 `[]`로 뭉개지 않는다(C021의 "이전 DECISIONS 0개"와 "모름"은 다르다).

### 3.6 정책 스키마 (정본 키 표 — 부록 B가 전문)

> **모든 임계값은 여기 있다.** 코드는 이 표의 키를 읽기만 하고, 리터럴 임계를 갖지 않는다(G14). `provenance` 열은 "이 숫자가 어디서 왔는가"이며, `docs`는 tech-archive 인용, `brief`는 이 작업의 지시, `ours`는 우리가 정한 출발값(캘리브레이션 필요)이다.

| 키 | 타입 | 기본값 | 범위 | 의미 | provenance |
|---|---|---|---|---|---|
| `policy_version` | int | 1 | 1 | 정책 스키마 버전 | ours |
| `name` | str | `"default"` | 1~64자 | 정책 이름(원장에 기록) | ours |
| `slots.required` | list[str] | 6슬롯 전부 | ⊆ SLOT_ORDER | 있어야 하는 슬롯 | brief |
| `slots.required_non_empty` | list[str] | `["GOAL","NEXT"]` | ⊆ required | 비어 있으면 BLOCK인 슬롯 | ours |
| `slots.strict_order` | bool | true | — | 순서 뒤바뀜을 C003으로 | docs |
| `slots.allow_alias_headings` | bool | true | — | 한글 별칭 헤더 허용 | ours |
| `slots.max_lines_per_slot` | int | 40 | 1~500 | 슬롯당 줄 상한(초과분은 `slot_truncated`) | ours |
| `limits.max_source_bytes` | int | 4,194,304 | 1KiB~64MiB | 원문 읽기 상한 | ours |
| `limits.max_summary_bytes` | int | 524,288 | 1KiB~8MiB | 요약 읽기 상한 | ours |
| `limits.max_line_chars` | int | 4,000 | 80~65,536 | 줄 절단 길이(정규식 폭주 방어) | ours |
| `limits.max_summary_lines` | int | 2,000 | 6~20,000 | 요약 줄 상한 | ours |
| `limits.max_terms_per_kind` | int | 5,000 | 10~50,000 | 종류별 토큰 상한 | ours |
| `limits.max_findings` | int | 500 | 10~10,000 | finding 상한 | ours |
| `limits.max_quote_chars` | int | 400 | 4~4,000 | 인용 후보 길이 상한 | ours |
| `limits.max_pairs` | int | 10,000 | 100~100,000 | C014 모순 후보 쌍 상한 | ours |
| `limits.max_prohibitions` | int | 200 | 10~2,000 | 원문에서 추출할 금지 규칙 상한 | ours |
| `limits.max_prohibition_sentence_chars` | int | 400 | 100~2,000 | 금지 규칙 판정 문장 길이 상한 | ours |
| `limits.max_core_tokens` | int | 8 | 2~20 | 규칙 core 토큰 최대 개수 | ours |
| `limits.max_similarity_chars` | int | 20,000 | 2,000~200,000 | C023 유사도 비교 상한 | ours |
| `limits.max_ngram_chars` | int | 2,097,152 | 65,536~8,388,608 | n-gram 지수 생성 입력 상한(메모리) | ours |
| `limits.chain_verify_tail` | int | 200 | 0~50,000 | `check` 기록 전 체인 테일 검증 행 수(0=끔) | ours |
| `limits.max_history_last` | int | 1,000 | 1~10,000 | `history --last` 상한 | ours |
| `limits.max_protect_regex_chars` | int | 200 | 1~2,000 | 사용자 정규식 길이 상한 | ours |
| `limits.regex_budget_ms` | int | 2,000 | 50~60,000 | 사용자 정규식 총 예산 | ours |
| `limits.max_preview_chars` | int | 160 | 40~500 | 미리보기 절단 | ours |
| `terms.kinds` | list[str] | 7종 | ⊆ 7종 | 검사할 토큰 종류 | brief |
| `terms.reference_year` | int\|null | null | 2000~2100 | `12/11`의 연도(없으면 세션 연도) | ours |
| `terms.include_bare_numbers` | bool | true | — | 단독 숫자도 number로 | ours |
| `terms.min_number_digits` | int | 1 | 1~6 | 숫자 최소 자릿수 | ours |
| `terms.path_extensions` | list[str] | 24개 | — | 확장자 없는 이름도 경로로 볼 목록 | ours |
| `terms.commands` | list[str] | 40개 | — | 명령으로 볼 첫 단어 | ours |
| `evidence.min_quote_chars` | int | 4 | 2~40 | 인용 후보 최소 길이 | ours |
| `evidence.ngram_n` | int | 5 | 3~8 | 문자 n-gram 크기 | ours |
| `evidence.min_ngram_coverage` | float | 0.34 | 0.05~0.95 | 줄 근거 최소 겹침(문자 n-gram) | ours(미캘리브레이션) |
| `evidence.min_word_coverage` | float | 0.55 | 0.1~0.95 | 줄 근거 최소 겹침(어절 1-gram, 한국어 우선) | ours(미캘리브레이션) |
| `evidence.min_syllable_coverage` | float | 0.50 | 0.1~0.95 | 줄 근거 최소 겹침(음절 2-gram) | ours(미캘리브레이션) |
| `evidence.ngram_kinds` | list[str] | `[char,syll,word]` | ⊆ 3종 | 근거에 쓸 지수(끄면 그 지수만 뺌) | ours |
| `evidence.term_min_coverage` | float | 0.15 | 0~1 | 토큰 근거의 n-gram 하한 | ours |
| `evidence.min_identifiers` | int | 2 | 1~10 | 식별자 일치로 근거 인정 | ours |
| `evidence.unevidenced_warn_ratio` | float | 0.10 | 0~1 | WARN 시작 비율 | ours |
| `evidence.unevidenced_block_ratio` | float | 0.25 | 0~1 | BLOCK 전환 비율 | ours |
| `evidence.slots_exempt_ngram` | list[str] | `["NEXT"]` | ⊆ 6슬롯 | n-gram 면제 슬롯(D8) | ours |
| `evidence.goal_scan_chars` | int | 2,000 | 200~50,000 | GOAL 비교용 원문 앞부분 | ours |
| `evidence.goal_min_overlap` | float | 0.12 | 0~1 | GOAL 최소 겹침 | ours |
| `evidence.goal_min_tokens` | int | 5 | 1~50 | GOAL 검사를 하는 최소 토큰 수 | ours |
| `evidence.min_content_tokens` | int | 3 | 1~20 | 짧은 줄·NEXT 판정 기준 | ours |
| `evidence.conflict_min_shared` | int | 2 | 1~10 | C014 공유 내용토큰 최소 | ours |
| `evidence.next_goal_similarity` | float | 0.9 | 0.5~1.0 | NEXT가 GOAL 반복인 임계 | ours |
| `loss.protect_tail_chars` | int | 8,000 | 0~200,000 | 원문 끝 보호 구간(문자) | docs(최근 30% 발상) |
| `loss.protect_tail_ratio` | float | 0.0 | 0~0.5 | 끝 비율 보호(둘 중 큰 쪽) | ours |
| `loss.protect_head_chars` | int | 2,000 | 0~50,000 | 원문 앞 보호 구간(첫 제약·금지) | ours(브리프 4) |
| `loss.protect_prohibition` | bool | true | — | 금지 규칙 문장의 토큰을 보호(창은 `critical_window_chars`) | ours |
| `loss.critical_patterns` | list[str] | 12개 | — | 임계 표지(확정·마감·금지…) | ours |
| `loss.critical_window_chars` | int | 200 | 0~4,000 | 임계 표지 주변 보호 폭 | ours |
| `loss.protect_kinds` | list[str] | money,date,path,number | ⊆ 7종 | 보호 대상 종류 | ours |
| `loss.warn_lost_ratio` | map[str,float] | 종류별(§B) | 0~1 | 비보호 소실 WARN 비율 | ours |
| `loss.block_when_protected` | bool | true | — | 보호 토큰 소실 = BLOCK | brief |
| `loss.max_block_terms` | int | 20 | 1~100 | BLOCK finding 최대 개수(나머지는 집계) | ours |
| `loss.approx_downgrade` | bool | true | — | 원문이 근사(`약`·`~`)면 WARN으로 | ours |
| `prohibition.ko_markers` / `en_markers` | list[str] | 부록 C.1·C.2 | — | 금지 표지 | brief |
| `prohibition.require_constraint_slot` | bool | true | — | CONSTRAINTS에 없으면 C012 | brief |
| `prohibition.polarity_window_chars` | int | 24 | 4~200 | 극성 판정 창 | ours |
| `prohibition.same_rule_jaccard` | float | 0.5 | 0.2~1 | 같은 규칙 판정(core 겹침) | ours |
| `prohibition.min_core_tokens` | int | 2 | 1~10 | 규칙으로 인정할 최소 core 토큰 | ours |
| `prohibition.strict` | bool | false | — | 완곡 표지(`피해야`·`avoid`)까지 금지로 | ours |
| `prohibition.hedge_suspicion` | bool | true | — | 완곡·이중부정 "의심" 문장을 세어 `prohibition_suspected`로 노출(판정 아님) | ours(V15) |
| `prohibition.double_negation` | list[str] | 부록 C.1·C.2 `[dbl]` 구간 | — | 이중부정 **취소** 표지(있으면 극성 POS) | ours(V15) |
| `prohibition.hedge_markers` | list[str] | 부록 C.1·C.2 `[hedge]` 구간 | — | 완곡 표지(의심 카운터 전용, `strict=false`면 판정에 쓰지 않는다) | ours(V15) |
| `merge.min_carry_ratio` | float | 0.6 | 0~1 | 병합 인정 최소 이월률 | ours |
| `merge.block_carry_ratio` | float | 0.0 | 0~1 | 이 값 이하 + 이전 항목 ≥ min_prev_items → BLOCK | ours |
| `merge.min_prev_items` | int | 3 | 1~50 | BLOCK 조건의 이전 항목 수 | ours |
| `merge.same_item_jaccard` | float | 0.4 | 0.1~1 | 이전 항목 이월 판정 | ours |
| `merge.similarity_ngram` | int | 5 | 3~8 | 요약 유사도 n-gram | ours |
| `merge.similarity_threshold` | float | 0.98 | 0.8~1.0 | C023 similar 임계 | ours |
| `merge.short_summary_chars` | int | 200 | 0~2,000 | 이보다 짧으면 similar 임계를 올림 | ours |
| `shape.max_ratio` | float | 1.0 | 0.2~5 | 요약/원문 비율 상한(C020 longer) | ours |
| `shape.min_ratio` | float | 0.02 | 0~0.5 | 과압축 하한(C020 over) | docs(98% 압축 경고) |
| `shape.min_source_tokens` | int | 1,000 | 0~100,000 | 이보다 작은 원문은 비율 규칙 면제 | ours |
| `budget.window_tokens` | int | 400,000 | 1,000~10,000,000 | 하네스 컨텍스트 윈도 | docs(Claude Code 400K) |
| `budget.buffer_tokens` | int | 13,000 | 0~200,000 | 압축 트리거 여유 | docs(13K) |
| `budget.max_consecutive` | int | 3 | 1~20 | 이 횟수째 연속 압축 = BLOCK | brief(3회) + docs(2회 초과 중단) |
| `budget.warn_consecutive` | int | 2 | 1~20 | 이 횟수째 = WARN | ours |
| `budget.max_window_fill` | float | 0.85 | 0.3~1.0 | 요약이 윈도를 이만큼 채우면 WARN | ours |
| `budget.enforce_premature` | bool | false | — | 버퍼 미달 압축을 WARN으로 | ours |
| `tokens.ascii_chars_per_token` | float | 4.0 | 1~10 | 근사식(ASCII) | ours |
| `tokens.nonascii_chars_per_token` | float | 1.5 | 0.5~6 | 근사식(비ASCII·한글) | ours |
| `severity.overrides` | map[str,str] | `{}` | 코드→BLOCK/WARN/INFO | 규칙 기본 심각도 덮기 | ours |
| `severity.strict_escalate` | list[str] | `[C015,C016,C020,C021,C022]` | ⊆ 코드 | `--strict` 승격 목록 | ours |
| `privacy.store_text` | bool | true | — | 요약 줄 텍스트 저장(`false`면 어떤 슬롯도 저장 안 함) | ours(D13) |
| `privacy.store_text_slots` | list[str] | `["CONSTRAINTS","DECISIONS","OPEN"]` | ⊆ 6슬롯 | 텍스트를 저장할 슬롯(export·병합 대상과 같은 집합) | ours(V24) |
| `privacy.store_source_text` | bool | **false** | **false만** | 원문 텍스트 저장 금지(고정) | D13 |
| `privacy.mask_preview` | list[str] | `[email,phone,long_hex,secret]` | — | 미리보기 마스킹 | ours |

- **범위 위반은 오류**다(`CG-P002`). 조용히 클램프하지 않는다 — 정책은 계약이므로, 틀린 값은 조용히 다른 판정을 만들면 안 된다.
- `privacy.store_source_text`는 `false`만 허용한다. `true`를 주면 `CG-P002`(원문 저장은 이 도구의 계약이 아니다).

### 3.7 정책 로더·YAML 부분집합·해시

```python
# rules.py
def load_policy(path: Path | None = None, *, overrides: Sequence[str] = (),
                base: Mapping[str, Any] | None = None, strict: bool = False) -> Policy
def parse_policy_text(text: str, *, source: str = "<inline>") -> dict[str, Any]
def merge_policy(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]
def validate_policy(data: Mapping[str, Any], *, source: str) -> dict[str, Any]   # 정규화된 dict
def policy_hash(data: Mapping[str, Any]) -> str                                   # sha256(canonical_json)[:64]
def policy_from_mapping(data: Mapping[str, Any]) -> Policy
def parse_set_override(text: str) -> tuple[tuple[str, ...], Any]                  # ("loss.protect_tail_chars", 8000)
def coerce_scalar(text: str) -> Any                                               # "true"/"8000"/"0.34"/"null"/문자열
```

- **우선순위**: `--policy FILE` → (같으면) `COMPACTION_GATE_POLICY` → `<root>/compaction-gate.policy.json` → 패키지 `data/policy.default.json`. 그 위에 `--set key=value`를 **순서대로** 덮는다. 기본 정책만 쓰면 `policy_name="default"`, 파일을 쓰면 파일 이름(stem)이 이름이 된다.
- **패치 병합**은 **깊은 병합**이되 **리스트는 교체**한다(합치지 않는다). 정책에서 "하나 더 추가"는 명시적으로 전체를 쓰는 일이다.
- **모르는 키는 오류**(`CG-P002`, 줄 번호·키 이름). 오타가 조용히 무시되면 그 정책은 적용되지 않은 채 통과한다.
- **해시**는 병합·검증이 끝난 **정규화된 dict**의 `canonical_json` UTF-8 바이트 SHA-256이다. 같은 의미의 정책은 키 순서·공백과 무관하게 같은 해시를 갖는다(테스트 `test_policy_hash_normalizes`).

**YAML 부분집합 문법(고정)** — `.yaml`/`.yml` 확장자이거나 내용이 `{`로 시작하지 않으면 이 파서를 쓴다:

1. 주석 `#`(줄 시작 또는 공백 뒤). 문자열 안의 `#`는 주석이 아니다(따옴표로 감싼 경우).
2. 매핑: `key: value`, 들여쓰기 **2칸 단위**, 최대 깊이 **4**.
3. 리스트: `- value` (스칼라만). **리스트 안의 매핑은 지원하지 않는다** → `CG-P003`.
4. 스칼라: 정수·소수·`true`/`false`(대소문자 무시)·`null`/`~`·따옴표 문자열(`'…'`/`"…"`)·맨 문자열.
5. 인라인 리스트 `[a, b, c]` 허용(스칼라만).
6. **지원하지 않는 것**: 앵커/별칭(`&`/`*`), 블록 스칼라(`|`/`>`), 다중 문서(`---`), 탭 들여쓰기, 중복 키. 모두 `CG-P003`(줄 번호).
7. 숫자로 보이지만 문자열이어야 하는 값(예: `name: 007`)은 **따옴표를 요구**한다(`007`은 정수 7로 읽히므로).

```python
def parse_yaml_subset(text: str, *, source: str) -> dict[str, Any]:
    """위 7규칙만 구현. 위반은 PolicyError(code="CG-P003", hint=f"{source}:{line}: …")."""
```

- `--set`은 `key.path=value`만 받는다(점 표기, 리스트 인덱스 없음). 값은 `coerce_scalar`로 해석하고, 타입 검증은 `validate_policy`가 한다. `= 없음`은 `CG-U009`.
- `policy show --format json`은 **병합·검증된 정본**을 출력하고, `--format yaml`은 같은 내용을 YAML 부분집합으로 **다시 쓴다**(왕복 테스트 `test_policy_yaml_roundtrip`).
- `Policy`는 아래처럼 **중첩 frozen dataclass**로 만들고, 원본 dict도 `raw`에 보관한다(미리보기·해시 재계산용):

```python
@dataclass(frozen=True, slots=True)
class SlotsPolicy:
    required: tuple[Slot, ...]
    required_non_empty: tuple[Slot, ...]
    strict_order: bool
    allow_alias_headings: bool
    max_lines_per_slot: int

@dataclass(frozen=True, slots=True)
class LimitsPolicy:
    max_source_bytes: int
    max_summary_bytes: int
    max_line_chars: int
    max_summary_lines: int
    max_terms_per_kind: int
    max_findings: int
    max_quote_chars: int
    max_pairs: int                        # V10: 누락되어 있었다
    max_protect_regex_chars: int
    regex_budget_ms: int
    max_preview_chars: int
    max_prohibitions: int                 # V11: 코드 상수 → 정책
    max_prohibition_sentence_chars: int
    max_core_tokens: int
    max_similarity_chars: int
    max_ngram_chars: int
    chain_verify_tail: int
    max_history_last: int

@dataclass(frozen=True, slots=True)
class TermsPolicy:
    kinds: tuple[TermKind, ...]
    reference_year: int | None
    include_bare_numbers: bool
    min_number_digits: int
    path_extensions: tuple[str, ...]
    commands: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class EvidencePolicy:
    min_quote_chars: int
    ngram_n: int
    min_ngram_coverage: float
    min_word_coverage: float              # V27
    min_syllable_coverage: float          # V27
    ngram_kinds: tuple[str, ...]          # V27: char|syll|word
    term_min_coverage: float              # V10
    min_identifiers: int                  # V19: 실제로 쓴다
    unevidenced_warn_ratio: float
    unevidenced_block_ratio: float
    slots_exempt_ngram: tuple[Slot, ...]
    goal_scan_chars: int                  # V10
    goal_min_overlap: float               # V10
    goal_min_tokens: int                  # V10
    min_content_tokens: int               # V10
    conflict_min_shared: int              # V10
    next_goal_similarity: float           # V10

@dataclass(frozen=True, slots=True)
class LossPolicy:
    protect_tail_chars: int
    protect_tail_ratio: float
    protect_head_chars: int               # V25
    protect_prohibition: bool             # V25
    critical_patterns: tuple[str, ...]
    critical_window_chars: int
    protect_kinds: tuple[TermKind, ...]
    warn_lost_ratio: Mapping[str, float]
    block_when_protected: bool
    max_block_terms: int
    approx_downgrade: bool                # V10

@dataclass(frozen=True, slots=True)
class ProhibitionPolicy:
    ko_markers: tuple[str, ...]
    en_markers: tuple[str, ...]
    require_constraint_slot: bool
    polarity_window_chars: int
    same_rule_jaccard: float
    min_core_tokens: int                  # V10
    strict: bool                          # V10
    hedge_suspicion: bool                 # V15
    double_negation: tuple[str, ...]      # V15
    hedge_markers: tuple[str, ...]        # V15(의심 카운터 전용, 판정에 쓰지 않는다)

@dataclass(frozen=True, slots=True)
class MergePolicy:
    min_carry_ratio: float
    block_carry_ratio: float
    min_prev_items: int
    same_item_jaccard: float              # V10
    similarity_ngram: int
    similarity_threshold: float           # V10
    short_summary_chars: int              # V10

@dataclass(frozen=True, slots=True)
class ShapePolicy:
    max_ratio: float
    min_ratio: float
    min_source_tokens: int

@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    window_tokens: int
    buffer_tokens: int
    max_consecutive: int
    warn_consecutive: int
    max_window_fill: float
    enforce_premature: bool

@dataclass(frozen=True, slots=True)
class TokensPolicy:
    ascii_chars_per_token: float
    nonascii_chars_per_token: float

@dataclass(frozen=True, slots=True)
class PrivacyPolicy:
    store_text: bool
    store_text_slots: tuple[Slot, ...]    # V24
    store_source_text: bool               # 항상 False(검증기가 강제)
    mask_preview: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class Policy:
    policy_version: int
    name: str
    slots: SlotsPolicy
    limits: LimitsPolicy
    terms: TermsPolicy
    evidence: EvidencePolicy
    loss: LossPolicy
    prohibition: ProhibitionPolicy
    merge: MergePolicy
    shape: ShapePolicy
    budget: BudgetPolicy
    tokens: TokensPolicy
    severity_overrides: Mapping[str, Severity]
    strict_escalate: tuple[str, ...]
    privacy: PrivacyPolicy
    sha256: str
    source: str                  # "default" | 파일 경로(stem) | "inline"
    raw: Mapping[str, Any]

    def severity(self, code: str) -> Severity: ...
    def to_json(self) -> dict[str, Any]: ...
```

- `Policy.severity(code)`는 `severity_overrides` → `CATALOG[code].severity` 순으로 찾는다. 카탈로그에 없는 코드는 `InternalError`.
- `Policy.raw`는 **해시 재계산·`policy show --format json`** 에만 쓴다. 판정 코드는 절대 `raw`를 직접 읽지 않는다(타입 안전 접근만).

---

## 4. 원장 (`ledger.py`)

### 4.1 DDL 전문 (`ledger.CORE_STATEMENTS`)

```sql
-- 연결 직후 (모든 연결):
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
-- init에서만:
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;          -- 쓰기 연결. 감사 원장의 가치는 내구성이다(§10.3)
PRAGMA application_id = 1129270599; -- 0x434F4D47 = 'COMG'
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compaction_policies (
  policy_id  TEXT PRIMARY KEY,              -- '<name>@<sha256 앞16>' (사람이 읽는 키)
  name       TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sha256     TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  source     TEXT NOT NULL,                 -- 'default' | 파일 경로(stem) | 'inline'
  json       TEXT NOT NULL,                 -- 정본(병합·검증 후) canonical JSON
  created_at TEXT NOT NULL,
  UNIQUE (sha256, name)
);
CREATE INDEX IF NOT EXISTS idx_policies_sha ON compaction_policies(sha256);

CREATE TABLE IF NOT EXISTS compaction_sessions (
  session_id        TEXT PRIMARY KEY CHECK (length(session_id) BETWEEN 1 AND 128),
  parent_session_id TEXT REFERENCES compaction_sessions(session_id) ON DELETE RESTRICT,
  root              TEXT NOT NULL,
  harness           TEXT,                   -- 'claude-code' | 'opencode' | NULL (미상)
  model             TEXT,
  effective_window  INTEGER CHECK (effective_window IS NULL OR effective_window > 0),
  started_at        TEXT NOT NULL,
  ended_at          TEXT,
  note              TEXT CHECK (note IS NULL OR length(note) <= 500),
  created_at        TEXT NOT NULL,
  CHECK (parent_session_id IS NULL OR parent_session_id <> session_id),
  CHECK (ended_at IS NULL OR ended_at >= started_at)
);
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON compaction_sessions(parent_session_id);

CREATE TABLE IF NOT EXISTS compaction_runs (
  run_id              INTEGER PRIMARY KEY,   -- rowid. 단조 증가(삭제 없음)
  session_id          TEXT NOT NULL REFERENCES compaction_sessions(session_id) ON DELETE RESTRICT,
  seq                 INTEGER NOT NULL CHECK (seq >= 1),
  consecutive         INTEGER NOT NULL CHECK (consecutive >= 1),
  created_at          TEXT NOT NULL CHECK (length(created_at) BETWEEN 20 AND 30),
  -- 입력(원문은 sha·크기만; 텍스트는 저장하지 않는다)
  source_path         TEXT NOT NULL CHECK (length(source_path) BETWEEN 1 AND 1024),
  source_sha256       TEXT NOT NULL CHECK (length(source_sha256) = 64),
  source_chars        INTEGER NOT NULL CHECK (source_chars >= 0),
  source_tokens       INTEGER CHECK (source_tokens IS NULL OR source_tokens >= 0),
  source_truncated    INTEGER NOT NULL DEFAULT 0 CHECK (source_truncated IN (0,1)),
  -- 요약
  summary_path        TEXT NOT NULL CHECK (length(summary_path) BETWEEN 1 AND 1024),
  summary_sha256      TEXT NOT NULL CHECK (length(summary_sha256) = 64),
  summary_chars       INTEGER NOT NULL CHECK (summary_chars >= 0),
  summary_tokens      INTEGER CHECK (summary_tokens IS NULL OR summary_tokens >= 0),
  prev_summary_sha256 TEXT CHECK (prev_summary_sha256 IS NULL OR length(prev_summary_sha256) = 64),
  prev_run_id         INTEGER REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  ratio               REAL CHECK (ratio IS NULL OR ratio >= 0.0),
  is_estimate         INTEGER NOT NULL DEFAULT 1 CHECK (is_estimate IN (0,1)),
  -- 정책(재현의 핵심: 어떤 정책으로 판정했는가)
  policy_id           TEXT NOT NULL REFERENCES compaction_policies(policy_id) ON DELETE RESTRICT,
  policy_sha256       TEXT NOT NULL CHECK (length(policy_sha256) = 64),
  -- 판정
  verdict             TEXT NOT NULL CHECK (verdict IN ('PASS','WARN','BLOCKED')),
  exit_code           INTEGER NOT NULL CHECK (exit_code IN (0,10,20)),
  codes_json          TEXT NOT NULL,          -- '["C005","C012"]' (정렬·중복제거)
  block_count         INTEGER NOT NULL CHECK (block_count >= 0),
  warn_count          INTEGER NOT NULL CHECK (warn_count >= 0),
  info_count          INTEGER NOT NULL DEFAULT 0 CHECK (info_count >= 0),
  waived_count        INTEGER NOT NULL DEFAULT 0 CHECK (waived_count >= 0),
  -- 구조·근거·병합 집계
  slot_found          INTEGER NOT NULL CHECK (slot_found BETWEEN 0 AND 6),
  slot_required       INTEGER NOT NULL CHECK (slot_required BETWEEN 0 AND 6),
  lines_total         INTEGER NOT NULL CHECK (lines_total >= 0),
  lines_unevidenced   INTEGER NOT NULL CHECK (lines_unevidenced >= 0),
  unevidenced_ratio   REAL NOT NULL CHECK (unevidenced_ratio BETWEEN 0.0 AND 1.0),
  carry_ratio         REAL CHECK (carry_ratio IS NULL OR carry_ratio BETWEEN 0.0 AND 1.0),
  -- 실행
  tool_version        TEXT NOT NULL,
  schema_version      INTEGER NOT NULL,
  elapsed_ms          INTEGER NOT NULL CHECK (elapsed_ms >= 0),
  args_json           TEXT NOT NULL,          -- 비밀 없는 인자 요약: 경로는 root 기준 posix 상대경로,
                                              -- --protect-term 값과 사용자 정규식은 sha256 앞 12자
  warnings_json       TEXT NOT NULL DEFAULT '[]',
  integrity_blocked   INTEGER NOT NULL DEFAULT 0 CHECK (integrity_blocked IN (0,1)),
  UNIQUE (session_id, seq),
  CHECK (prev_run_id IS NULL OR prev_run_id <> run_id)
);
CREATE INDEX IF NOT EXISTS idx_runs_session_seq ON compaction_runs(session_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_runs_created     ON compaction_runs(created_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_verdict     ON compaction_runs(verdict, created_at DESC);

CREATE TABLE IF NOT EXISTS compaction_slots (
  run_id       INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  slot         TEXT NOT NULL CHECK (slot IN ('GOAL','CONSTRAINTS','PROGRESS','DECISIONS','OPEN','NEXT')),
  line_no      INTEGER NOT NULL CHECK (line_no >= 1),
  kind         TEXT NOT NULL CHECK (kind IN ('header','item')),
  text         TEXT NOT NULL DEFAULT '' CHECK (length(text) <= 8000),
  text_stored  INTEGER NOT NULL DEFAULT 1 CHECK (text_stored IN (0,1)),
  text_sha256  TEXT NOT NULL CHECK (length(text_sha256) = 64),
  evidence     TEXT NOT NULL CHECK (evidence IN ('QUOTED','TERM','NGRAM','NONE','EXEMPT')),
  evidence_ref TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  PRIMARY KEY (run_id, slot, line_no),            -- V01: json-slots는 슬롯마다 line_no가 1부터 시작한다
  CHECK (text_stored = 0 OR length(text) > 0),
  CHECK (text_stored = 1 OR text = '')
);
CREATE INDEX IF NOT EXISTS idx_slots_slot ON compaction_slots(run_id, slot, line_no);

CREATE TABLE IF NOT EXISTS compaction_terms (
  run_id      INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  origin      TEXT NOT NULL CHECK (origin IN ('source','summary')),
  kind        TEXT NOT NULL CHECK (kind IN ('money','number','date','path','url','command','id')),
  value       TEXT NOT NULL CHECK (length(value) BETWEEN 1 AND 1024),
  raw         TEXT NOT NULL CHECK (length(raw) BETWEEN 1 AND 1024),
  occurrences INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  protected   INTEGER NOT NULL DEFAULT 0 CHECK (protected IN (0,1)),
  PRIMARY KEY (run_id, origin, kind, value)
);
CREATE INDEX IF NOT EXISTS idx_terms_kind ON compaction_terms(run_id, origin, kind);

CREATE TABLE IF NOT EXISTS compaction_findings (
  run_id      INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  finding_id  TEXT NOT NULL CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  code        TEXT NOT NULL CHECK (code GLOB 'C0[0-2][0-9]' AND code BETWEEN 'C001' AND 'C024'),
  severity    TEXT NOT NULL CHECK (severity IN ('INFO','WARN','BLOCK')),
  effective_severity TEXT NOT NULL CHECK (effective_severity IN ('INFO','WARN','BLOCK')),  -- V02: override 후
  waived      INTEGER NOT NULL DEFAULT 0 CHECK (waived IN (0,1)),
  sub_code    TEXT NOT NULL DEFAULT '' CHECK (length(sub_code) <= 32),
  slot        TEXT CHECK (slot IS NULL OR slot IN ('GOAL','CONSTRAINTS','PROGRESS','DECISIONS','OPEN','NEXT')),
  line_no     INTEGER CHECK (line_no IS NULL OR line_no >= 1),
  term_kind   TEXT CHECK (term_kind IS NULL OR term_kind IN ('money','number','date','path','url','command','id')),
  term_value  TEXT CHECK (term_value IS NULL OR length(term_value) <= 1024),
  detail      TEXT NOT NULL CHECK (length(detail) <= 500),
  evidence_ref TEXT CHECK (evidence_ref IS NULL OR length(evidence_ref) <= 200),
  policy_key  TEXT NOT NULL DEFAULT '' CHECK (length(policy_key) <= 80),
  created_at  TEXT NOT NULL,
  PRIMARY KEY (run_id, finding_id),
  CHECK (waived = 0 OR effective_severity = 'WARN')      -- waive는 BLOCK→WARN만
);
CREATE INDEX IF NOT EXISTS idx_findings_code ON compaction_findings(code, severity);
CREATE INDEX IF NOT EXISTS idx_findings_run  ON compaction_findings(run_id, severity, code);

CREATE TABLE IF NOT EXISTS compaction_overrides (
  run_id     INTEGER NOT NULL REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  finding_id TEXT NOT NULL,
  code       TEXT NOT NULL,
  sub_code   TEXT NOT NULL DEFAULT '',
  slot       TEXT,
  line_no    INTEGER,
  term_kind  TEXT,
  term_value TEXT,
  original   TEXT NOT NULL CHECK (original = 'BLOCK'),   -- 내릴 수 있는 것은 BLOCK뿐
  by         TEXT NOT NULL CHECK (length(by) BETWEEN 1 AND 64),
  reason     TEXT NOT NULL CHECK (length(reason) BETWEEN 40 AND 500),
  at         TEXT NOT NULL,
  PRIMARY KEY (run_id, finding_id),
  FOREIGN KEY (run_id, finding_id)
    REFERENCES compaction_findings(run_id, finding_id) ON DELETE RESTRICT,
  CHECK (code NOT IN ('C023','C024')),                  -- 무결성 코드는 waive 금지
  CHECK (code <> 'C022' OR sub_code <> 'consecutive')    -- 루프 카운트도 waive 금지(V14)
);
CREATE INDEX IF NOT EXISTS idx_overrides_code ON compaction_overrides(code, at DESC);

CREATE TABLE IF NOT EXISTS audit_events (
  seq           INTEGER PRIMARY KEY,          -- 1..N 연속
  at            TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN (
                  'init','check','unchanged','policy','waive','verify','export','doctor')),
  run_id        INTEGER REFERENCES compaction_runs(run_id) ON DELETE RESTRICT,
  subject       TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 200),
  detail_json   TEXT NOT NULL DEFAULT '{}',
  chain_version TEXT NOT NULL CHECK (chain_version = 'cg-chain/1'),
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
BEFORE UPDATE ON compaction_runs
BEGIN SELECT RAISE(ABORT, 'compaction_runs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete
BEFORE DELETE ON compaction_runs
BEGIN SELECT RAISE(ABORT, 'compaction_runs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_findings_no_update
BEFORE UPDATE ON compaction_findings
BEGIN SELECT RAISE(ABORT, 'compaction_findings is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_findings_no_delete
BEFORE DELETE ON compaction_findings
BEGIN SELECT RAISE(ABORT, 'compaction_findings is append-only'); END;

-- 효과 심각도는 원래 심각도보다 높을 수 없다(내릴 수만 있다)
CREATE TRIGGER IF NOT EXISTS trg_findings_effective_guard
BEFORE INSERT ON compaction_findings
WHEN (NEW.severity = 'INFO' AND NEW.effective_severity <> 'INFO')
  OR (NEW.severity = 'WARN' AND NEW.effective_severity = 'BLOCK')
BEGIN SELECT RAISE(ABORT, 'effective_severity cannot exceed severity'); END;

CREATE TRIGGER IF NOT EXISTS trg_slots_no_update
BEFORE UPDATE ON compaction_slots
BEGIN SELECT RAISE(ABORT, 'compaction_slots is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_slots_no_delete
BEFORE DELETE ON compaction_slots
BEGIN SELECT RAISE(ABORT, 'compaction_slots is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_terms_no_update
BEFORE UPDATE ON compaction_terms
BEGIN SELECT RAISE(ABORT, 'compaction_terms is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_terms_no_delete
BEFORE DELETE ON compaction_terms
BEGIN SELECT RAISE(ABORT, 'compaction_terms is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_policies_no_update
BEFORE UPDATE ON compaction_policies
BEGIN SELECT RAISE(ABORT, 'compaction_policies is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_policies_no_delete
BEFORE DELETE ON compaction_policies
BEGIN SELECT RAISE(ABORT, 'compaction_policies is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_overrides_no_update
BEFORE UPDATE ON compaction_overrides
BEGIN SELECT RAISE(ABORT, 'compaction_overrides is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_overrides_no_delete
BEFORE DELETE ON compaction_overrides
BEGIN SELECT RAISE(ABORT, 'compaction_overrides is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_meta_no_delete
BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta is append-only'); END;

-- meta는 chain_len·tool_version·updated_at만 갱신할 수 있다(db_identity·schema_version·engine 고정)
CREATE TRIGGER IF NOT EXISTS trg_meta_update_guard
BEFORE UPDATE ON meta
WHEN NEW.key NOT IN ('chain_len', 'tool_version', 'updated_at')
BEGIN SELECT RAISE(ABORT, 'meta key is immutable'); END;

-- 알려진 키 외의 INSERT 금지(초기화가 만드는 키 집합 고정)
CREATE TRIGGER IF NOT EXISTS trg_meta_insert_guard
BEFORE INSERT ON meta
WHEN NEW.key NOT IN ('schema_version','engine','tool_version','created_at','chain_len','db_identity','policy_default_sha')
BEGIN SELECT RAISE(ABORT, 'unknown meta key'); END;

CREATE TRIGGER IF NOT EXISTS trg_sessions_no_delete
BEFORE DELETE ON compaction_sessions
BEGIN SELECT RAISE(ABORT, 'compaction_sessions is append-only'); END;

-- ---------- 읽기용 뷰 ----------
CREATE VIEW IF NOT EXISTS v_latest_runs AS
SELECT r.*, s.effective_window
FROM compaction_runs r
JOIN compaction_sessions s USING (session_id)
WHERE r.seq = (SELECT MAX(seq) FROM compaction_runs x WHERE x.session_id = r.session_id);

CREATE VIEW IF NOT EXISTS v_blocked_runs AS
SELECT run_id, session_id, seq, consecutive, created_at, codes_json
FROM compaction_runs
WHERE verdict = 'BLOCKED' AND integrity_blocked = 0;

CREATE VIEW IF NOT EXISTS v_waived AS
SELECT o.run_id, o.code, o.by, o.reason, o.at, f.severity
FROM compaction_overrides o
JOIN compaction_findings f ON f.run_id = o.run_id AND f.finding_id = o.finding_id;
```

**DDL 설계 노트(구현자가 "왜"를 알아야 하는 것)**

1. **`finding_id`는 런 안에서만 유일**하다. 결정적 id는 같은 실수를 다른 세션에서 같은 id로 만든다. 그래서 PK는 `(run_id, finding_id)` 이고 **ID 자체는 런 간 비교에 쓰지 않는다**(히스토그램은 `code`로 한다).
2. **`compaction_terms`에 원문 텍스트가 들어간다.** 토큰 값(금액·날짜·경로·URL)은 원문의 일부다. 이것은 손실 검사의 **증거**이고, 텍스트 본문보다 훨씬 작다(종류별 5,000 상한). `--no-store-terms` 같은 플래그는 **만들지 않는다** — 토큰 없이는 손실을 재현할 수 없고, 개인정보 우려는 `--db` 위치·파일 권한으로 다룬다(README 안내). 값·raw는 **1,024자에서 자르고** `warnings`에 `term_truncated`를 남긴다(패스 4,000자에서 나올 수 있는 긴 경로·URL 방어).
3. **`source_path`는 절대경로를 저장하지 않는다.** `root` 기준 상대경로(posix)만. 절대경로는 개인정보(사용자 이름)를 원장에 남긴다.
4. **`args_json`은 비밀을 담지 않는다.** `--protect-term` 값은 **sha256 앞 12자**로, 사용자 정규식은 **해시만** 저장한다. 그 외 옵션은 그대로.
5. **`codes_json`은 정렬·중복제거된 코드 배열**이며 `canonical_json`(공백 없는 `["C005","C012"]`)으로 쓴다. 판정 재현은 `codes_json` + `findings`로 하고, `verdict`는 파생값이지만 조회 성능을 위해 저장한다(불일치가 있으면 `verify-chain`이 아니라 `doctor` D09가 잡는다 — `verdict <> max(severity)`).
6. **`UNIQUE(session_id, seq)`가 D11을 강제**한다. 같은 seq에 다른 입력은 **INSERT 전에** 조회로 걸러(=설계상 거부) `C024` 판정 + `recorded=false`가 되고, UNIQUE는 그 방어의 **마지막 층**이다(경쟁에서만 `IntegrityError` → 재조회 → 같으면 unchanged, 다르면 seq_conflict, 그것도 아니면 `CG-L012`).
7. **`prev_run_id`는 `prev_summary_sha256`과 짝**이다. prev 파일을 줬는데 원장의 직전 요약과 sha가 다르면 C024(`prev_mismatch`).
8. **`compaction_slots`에 헤더 행을 함께 저장한다**(`kind='header'`, `evidence='EXEMPT'`). 그래야 `(slot, line_no)` 순서로 **요약 텍스트를 재구성**해 `--prev` 없이도 병합 검사를 할 수 있다. 헤더 행은 `lines_total`·근거 비율 분모에서 제외한다.
9. **슬롯 PK는 `(run_id, slot, line_no)`다**(V01). 텍스트 형식은 줄 번호가 파일 전체에서 유일하지만 `--input-format json-slots`는 슬롯마다 1부터 매기므로(§6.2), `slot`을 빼면 두 번째 슬롯 INSERT가 `UNIQUE`로 죽는다. `source_ref`의 `#<SLOT>:<line_no>` 주소와도 이 PK가 정합한다.
10. **`effective_severity`는 override(waive) 후의 심각도**다(V02). `verdict`·`exit_code`·`block_count`/`warn_count`는 **effective에서 파생**하고, `severity`는 원래 심각도(감사 증거)로 남긴다. 그래야 `severity='BLOCK'`·`effective='WARN'`·`waived=1`·`verdict='WARN'`이 서로 모순 없이 공존한다(D09·I1).
11. **`meta`는 append-only에 가깝다**(V05). DELETE 금지, UPDATE는 `chain_len`·`tool_version`·`updated_at`만. `chain_len`은 `append_audit`이 같은 트랜잭션에서 갱신하고, `verify-chain`은 `MAX(seq)`와 대조해 **꼬리 삭제**를 잡는다(단, `meta`를 직접 UPDATE하는 공격자는 이 대조를 맞출 수 있다 — 그래서 `--expect-head`가 원장 밖 고정이다).
12. **감사 체인 머리는 run 행에 저장하지 않는다**(V03 후속). run INSERT 시점에는 그 run의 `check` 이벤트 `entry_hash`를 알 수 없고(감사는 run 다음이다), append-only 트리거가 사후 UPDATE를 막기 때문이다. 그래서 `ChainResult.head`/`RecordResult.chain_head`를 **출력물에만** 넣는다(`check --json`의 `chain_head`). CI는 그 값을 다음 실행의 `--expect-head`로 고정해 원장 교체·꼬리 삭제를 원장 밖에서 잡는다.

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
    """`--db`/ENV/기본값을 절대경로로 만들고 **봉인**한다.

    - `~` 확장, 상대경로는 CWD 기준.
    - 부모가 심볼릭 링크/정션인 경로는 거부(CG-S005). 정션은 3.11 이하에서 islink()=False이므로
      st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT 로 판정한다(§10.3).
    - 존재하는 파일이 디렉터리면 CG-S001.
    """


def initialize(db: Path, *, root: Path) -> InitResult:
    """디렉터리 생성 + DDL + PRAGMA + 초기 meta + audit(kind='init').

    순서 고정(부분 초기화 금지):
      ① 부모 디렉터리 생성(0o700 시도, 실패는 WARN)
      ② identify(ro) — ours면 created=False로 반환(멱등), future/not_ours/corrupt면 예외
      ③ connect(rw)
      ④ **트랜잭션 밖** PRAGMA: journal_mode=WAL, synchronous=FULL,
         application_id, user_version (SQLite가 트랜잭션 안에서 거부하는 PRAGMA다)
      ⑤ BEGIN IMMEDIATE → DDL 19트리거·3뷰 + meta + policy + audit(kind='init') → COMMIT
      ⑥ wal_checkpoint(TRUNCATE) 시도 → close
    DDL과 감사 이벤트가 **한 트랜잭션**이므로 "테이블은 있는데 init 이벤트가 없는 원장"은 생기지 않는다.

    멱등: 이미 ours면 created=False, 스키마 검증만. future/not_ours면 예외.
    """


def identify(db: Path) -> DbIdentity:
    """항상 `mode=ro`로 먼저 연다(파일을 만들지 않는다).

    empty  = 파일이 0바이트이거나 sqlite_master가 비어 있음
    ours   = application_id == 0x434F4D47 and user_version == 1
    future = user_version > SCHEMA_VERSION
    not_ours = application_id != 0 and != ours
    corrupt = DatabaseError
    """


def ensure_schema(con: sqlite3.Connection) -> None:
    """`user_version`과 `meta.schema_version`이 다르면 LedgerError(CG-L003).
    마이그레이션은 **없다** — v1이 첫 버전이고, 앞으로의 변경은 새 도구 버전에서 명시적 마이그레이션으로만.
    """
```

- `meta`의 고정 키: `schema_version`, `engine`, `tool_version`(마지막 init), `created_at`, `chain_len`(append 시 갱신), `db_identity`(dev,ino — POSIX만; Windows는 `st_dev`가 0이므로 생략), `policy_default_sha`.
- **DB 파일 권한**: POSIX에서 `init`이 만든 파일은 `0o600`으로 `chmod`(실패는 WARN, 오류 아님). Windows는 ACL에 맡긴다.
- `init`은 `--policy`를 받아 그 정책을 `compaction_policies`에 **미리 등록**한다(`policy` audit 이벤트). `check`도 처음 보는 정책 해시를 만나면 같은 방식으로 등록한다(멱등).

### 4.3 연결·트랜잭션 규약 (Windows 잠금 회피 포함)

```python
@contextmanager
def connect(db: Path, *, mode: str = "rw", timeout_ms: int = BUSY_TIMEOUT_MS,
            attempts: int = BUSY_RETRIES) -> Iterator[sqlite3.Connection]:
    """단일 진입점. **반환 시 항상 close**한다.

    - **URI는 문자열 결합으로 만들지 않는다**(V04). `db`는 반드시 **일반 경로**이고,
      `:memory:`·`file:`·`?`/`#` 포함 경로는 StoreError(CG-S002)로 거부한다.
      uri는 `db.expanduser().resolve().as_uri() + "?mode=ro" | "?mode=rwc"`로 만든다
      (`as_uri()`가 `%3F`·`%23`·공백·비ASCII를 인코딩해 파라미터 주입을 막는다).
    - `sqlite3.connect(uri, uri=True, timeout=timeout_ms/1000, isolation_level=None)`
      mode=ro: 파일이 없으면 OperationalError → LedgerError(CG-L001)
      mode=rw: `?mode=rwc`
    - PRAGMA: `foreign_keys=ON`, `busy_timeout=?`, (ro) `query_only=ON`,
      **(rw) `synchronous=FULL`** — 연결마다 건다. init만 걸면 이후 쓰기 연결이 기본값에 맡겨진다.
    - 'database is locked'/'database table is locked'는 지수 백오프(50/150/400ms)로 재시도.
    - finally: con.close() — **예외 경로에서도 반드시**. Windows에서 열린 핸들은 삭제·이름변경을 막는다.
    """


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE … COMMIT, 예외 시 ROLLBACK.

    isolation_level=None(autocommit) 위에서만 동작한다. 중첩 호출 금지(내부에서 assert 대신 예외).
    `append_audit`·`record_run`·`initialize`의 쓰기는 **반드시 이 안**에서 일어난다(V05):
    `seq = MAX(seq)+1` 조회와 INSERT 사이에 다른 연결이 끼어들면 PK 충돌로 감사가 유실된다.
    `append_audit`은 `con.in_transaction`이 False면 InternalError(CG-X001) — 조용한 autocommit 삽입을 막는다.
    """
```

| 상황 | 처리 |
|---|---|
| `database is locked` | 3회 재시도(50/150/400ms) 후 `CG-L004`(exit 1, 힌트: 다른 `check`가 기록 중) |
| `disk I/O error`/`database disk image is malformed` | `CG-L005`(exit 1, 힌트 `doctor`) |
| `PermissionError`(디렉터리 생성·파일 교체) | 3회 재시도 후 `CG-S004`/`CG-S001` |
| WAL 체크포인트 | 쓰기 명령 종료 시 `PRAGMA wal_checkpoint(TRUNCATE)`를 **시도**하고, busy면 WARN(`checkpoint_busy`)로 남기고 성공으로 본다 |
| 읽기 전용 매체 | ro 열기가 실패할 수 있다 → `doctor` D14가 미리 검사하고, `check`는 `--no-record` 안내 |
| Windows 파일 잠금 | **DB를 `os.replace` 하지 않는다.** 내보내기·백업은 `sqlite3.Connection.backup()` 또는 `VACUUM INTO`로 **새 파일에 쓰고** 그 파일을 교체 |
| 동시 `check` 2건 | `BEGIN IMMEDIATE` + `UNIQUE(session_id,seq)`로 한쪽만 성공. 진 쪽은 재조회해 같은 입력이면 멱등, 다르면 seq_conflict, 그것도 아니면 `CG-L012`(§4.4 `record_run`) |
| 트랜잭션 밖 `append_audit` | `con.in_transaction == False`면 `InternalError(CG-X001)` — 체인 seq 경쟁을 조용히 만들지 않는다 |
| WAL 체크포인트 시점 | **COMMIT 뒤**에만 `wal_checkpoint(TRUNCATE)`. 트랜잭션 안에서 부르면 busy/오류가 나고 체인이中途에 남을 수 있다 |

- `open_ledger`는 `connect`의 **공개 별칭**이다(`open_ledger(db, mode="rw")`). `__init__`이 내보내는 이름이고, 내부에서는 `connect`를 쓴다(둘은 같은 함수).
- `checkpoint(con) -> str` — `wal_checkpoint(TRUNCATE)`를 시도하고 결과(`'ok'|'busy'|'skipped'`)를 돌려준다. busy는 WARN이며 오류가 아니다.

- **읽기 연결은 쓰기 연결과 분리**한다. `identify`/`history`/`verify-chain`은 `mode=ro`만 쓴다(파일을 0바이트로도 만들지 않는다).
- `record_run`은 **한 트랜잭션**에서 `policy`(필요 시) → `session`(필요 시) → `run` → `slots` → `terms` → `findings` → `overrides` → `audit` 순으로 쓴다. 하나라도 실패하면 전부 롤백. 커밋 **뒤에** `wal_checkpoint(TRUNCATE)`를 시도하고, checkpoint 결과는 감사 이벤트에 넣지 않는다(내구성 설정이지 판정이 아니다).

### 4.4 함수 시그니처와 입출력 명세

```python
# --- 정책 ---
def ensure_policy(con: sqlite3.Connection, policy: Policy, *, at: str) -> str:
    """(name, sha256)이 없으면 compaction_policies에 INSERT. 있으면 기존 policy_id 반환.
    같은 sha에 다른 json이면 LedgerError(CG-L014) — 해시 충돌·수기 조작 탐지."""

# --- 세션·계보 ---
def ensure_session(con: sqlite3.Connection, *, session_id: str, parent_id: str | None,
                   root: str, harness: str | None, model: str | None,
                   effective_window: int | None, at: str) -> str:
    """없으면 INSERT, 있으면 **parent/root 일치 검사** 후 기존 행 유지.

    - parent_id가 주어졌는데 원장에 없으면 **INSERT하지 않는다**(FK·계보 오염 방지).
      호출자(record_run)가 C024(parent_unknown)를 이미 판정했으므로 감사만 남긴다.
    Raises: LedgerError(CG-L013) — 같은 session_id에 다른 parent/root.
    """

def lineage(con: sqlite3.Connection, session_id: str, *, depth: int = MAX_SESSION_DEPTH
            ) -> tuple[SessionRow, ...]:
    """자기 자신 → 부모 → 조부모 순. depth 초과는 잘라서 반환(cycle 방어)."""

def last_run(con: sqlite3.Connection, session_id: str) -> RunRow | None: ...

def find_run_by_seq(con: sqlite3.Connection, session_id: str, seq: int) -> RunRow | None: ...

def compute_consecutive(prev_run: RunRow | None, parent_last: RunRow | None) -> int: ...

def loop_context(db: Path, *, session_id: str, seq: int,
                prev_summary_sha256: str | None, prev_decisions: int) -> LoopContext: ...

# --- 기록 ---
@dataclass(frozen=True, slots=True)
class RecordResult:
    run_id: int | None              # None: seq_conflict로 run을 만들지 않았다
    unchanged: bool                 # 같은 (session,seq)에 같은 입력 → 새 행 없음
    recorded: bool                  # False: 감사 이벤트만 남기고 run은 없다
    verdict: Verdict
    exit_code: int
    chain_head: str                 # audit 이벤트의 entry_hash(저장 열이 아니라 반환값)
    audit_seq: int
    warnings: tuple[str, ...]

def record_run(db: Path, *, report: Report, policy: Policy, session_id: str, seq: int,
               parent_id: str | None, root: Path, source: SourceMeta,
               summary: SummaryMeta, prev_sha: str | None, prev_decisions: int,
               slots: Sequence[SlotRecord], terms: Sequence[TermRecord],
               overrides: Sequence[OverrideRecord], args: Mapping[str, Any],
               elapsed_ms: int, dry_run: bool = False) -> RecordResult:
    """판정을 원장에 쓴다(멱등).

    동작 순서:
      1. ensure_policy(policy)  — (name, sha256) 없으면 INSERT
      2. ensure_session(...)    — parent_id가 원장에 **없으면** 세션을 만들지 않고 seq_conflict와 같은 경로
                                  (감사 detail={parent_unknown}, recorded=False). 기존 세션과 parent/root가
                                  다르면 LedgerError(CG-L013)
      3. 기존 (session,seq) 조회
         - source_sha/summary_sha/prev_sha가 **모두 같으면** → unchanged=True, 기존 run_id/verdict 반환
         - 다르면 → **run을 만들지 않는다**(설계상 거부, D11). append_audit(kind='check',
           subject='seq_conflict', detail={existing_run_id, existing_shas, new_shas}) 후
           RecordResult(run_id=None, recorded=False) 반환. **UNIQUE 위반으로 죽지 않는다.**
         - INSERT 경쟁으로 IntegrityError가 나면: 재조회해 같으면 unchanged, 아니면 위와 같은
           seq_conflict 경로. 그것도 아니면 LedgerError(CG-L012, 재시도 안내).
      4. run → slots → terms → findings(원래 severity + effective_severity) → overrides INSERT.
         `runs.verdict`/`exit_code`/`block_count`/`warn_count`는 **effective_severity**에서 파생한다.
         `slots.text`는 `privacy.store_text_slots`에 든 슬롯만 저장하고 나머지는 `text_stored=0`·`text=''`
         (text_sha256은 항상 저장한다).
      5. append_audit(kind='check'|'unchanged') — 같은 트랜잭션에서, run_id 연결.
      6. COMMIT → `wal_checkpoint(TRUNCATE)` 시도(트랜잭션 밖) → close.
    반환: RecordResult(chain_head=audit entry_hash). **unchanged면 Report를 돌려주지 않는다** —
    호출자가 `replay_report(run_id)`로 복원한다(정책이 바뀌었어도 그때의 판정을 낸다).
    """

# --- 감사 체인 ---
def verify_tail(db: Path, *, n: int) -> ChainResult:
    """`check` 기록 전 검증(읽기 전용). 마지막 n행의 링크·재계산 + `meta.chain_len == MAX(seq)` +
    테이블 비어 있지 않음. n=0이면 생략(ok=True, reason='skipped'). 실패는 `C024(chain_broken)`.
    전체 `verify_chain`과 달리 **exit 20을 직접 내지 않는다** — 호출자(check)가 C024로 판정한다.
    """

def append_audit(con: sqlite3.Connection, *, kind: str, run_id: int | None, subject: str,
                 detail: Mapping[str, Any], at: str, actor: str) -> tuple[int, str]:
    """직전 행을 **같은 트랜잭션에서** 읽어 prev_hash를 잡고, entry_hash를 계산해 INSERT.
    seq는 `MAX(seq)+1`을 같은 트랜잭션에서 읽어 배정한다(autocommit이면 경쟁으로 PK 충돌).
    `con.in_transaction`이 False면 InternalError(CG-X001). `meta.chain_len`도 같은 트랜잭션에서 갱신한다
    (trg_meta_update_guard가 허용하는 키다).
    Returns (seq, entry_hash).
    """

def chain_preimage(seq: int, at: str, kind: str, run_id: int | None, subject: str,
                   detail: Mapping[str, Any], prev_hash: str,
                   *, chain_version: str = CHAIN_VERSION) -> bytes:
    """cg-chain/1 정확한 식 — §4.5. detail은 **canonical_json으로 직렬화한 뒤** sha256을 취한다
    (검증도 저장된 detail_json을 다시 canonicalize해 같은 값을 구한다)."""

def entry_hash(seq: int, at: str, kind: str, run_id: int | None, subject: str,
               detail: Mapping[str, Any], prev_hash: str) -> str:
    return hashlib.sha256(chain_preimage(seq, at, kind, run_id, subject,
                                         detail, prev_hash)).hexdigest()

@dataclass(frozen=True, slots=True)
class ChainResult:
    ok: bool
    checked: int
    total: int
    head: str
    partial: bool                 # limit 때문에 일부만 봤다
    first_bad_seq: int | None
    reason: str                   # '' | 'hash_mismatch' | 'prev_mismatch' | 'seq_gap' | 'head_mismatch'
                                  #     | 'empty_or_truncated' | 'tail_truncated' | 'unreadable' | 'skipped'
    detail: str = ""

def verify_chain(db: Path, *, limit: int = CHAIN_VERIFY_LIMIT, expect_head: str | None = None,
                 full: bool = False) -> ChainResult: ...

# --- 조회 ---
@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: int
    session_id: str
    seq: int
    consecutive: int
    created_at: str
    source_sha256: str
    summary_sha256: str
    prev_summary_sha256: str | None
    ratio: float | None
    verdict: Verdict
    exit_code: int
    codes: tuple[str, ...]
    block_count: int
    warn_count: int
    waived_count: int
    slot_found: int
    unevidenced_ratio: float
    carry_ratio: float | None
    policy_sha256: str
    is_estimate: bool

    def to_dict(self) -> dict[str, Any]: ...

def history(db: Path, *, session: str | None = None, last: int = 20,
            verdict: Verdict | None = None, code: str | None = None,
            since: str | None = None) -> tuple[RunRow, ...]: ...

def run_detail(db: Path, run_id: int) -> tuple[RunRow, tuple[FindingRow, ...], tuple[SlotRow, ...]]: ...

def replay_report(db: Path, run_id: int) -> Report:
    """기존 run에서 Report를 **복원**한다(G16·V03). 재계산하지 않는다.

    - runs/slots/findings/terms/overrides를 그대로 읽어 Report를 채운다.
    - `findings[].severity`는 `effective_severity`(그때의 판정). 원래 심각도가 다르면 `waived=True`.
    - `warnings`는 `runs.warnings_json`, `chain_head`는 현재 체인 머리(`ledger.head`).
    - 정책이 지금과 달라도 그때의 결과를 낸다(그것이 멱등의 정의다). 테스트 `T-MRG-15`.
    """

def head(db: Path) -> tuple[str | None, int]:
    """(마지막 entry_hash, seq). 테이블이 비어 있으면 (None, 0)."""

def stats(db: Path) -> dict[str, Any]:
    """{"runs": n, "sessions": n, "pass": n, "warn": n, "blocked": n,
        "top_codes": [["C005", 12], ...], "waived": n, "chain_len": n}"""

# --- 내보내기 ---
def export_bridge(db: Path, *, run_id: int | None, last: int, target: str,
                  out: Path, include_waived: bool = False) -> ExportResult: ...

def write_atomic(path: Path, text: str) -> str:
    """부모 생성 → mkstemp(같은 디렉터리) → write(bytes) → flush → fsync → os.replace.
    반환: sha256. Windows PermissionError는 3회 재시도(50/150/400ms)."""
```

- `record_run`의 `slots`/`terms`/`findings`는 `verifier`의 결과에서 **호출자가 평평하게 만든** 레코드다. `ledger.py`가 `verifier`를 import하지 않기 위한 경계다(§1.2).
- `history`는 **항상 `ORDER BY created_at DESC, run_id DESC`** 로 정렬하고, `last`는 1~1000(클램프는 CLI에서 하고 초과는 `CG-U001`).
- `stats`의 `top_codes`는 **BLOCK 코드만** 상위 10개를 센다(오탐 캘리브레이션의 입력, §15.3).

### 4.5 해시 체인 `cg-chain/1` (정확한 식)

```
preimage = b"\n".join(
    field(name) for name in
    ("chain_version", "seq", "at", "kind", "run_id", "subject", "detail_sha256", "prev_hash")
)
field(name) = f"{len(value.encode('utf-8')):d}:{value}"     # 바이트 길이의 10진수 + ':' + 값
entry_hash = sha256(preimage).hexdigest()
```

- **`chain_version`은 도메인 분리 필드다**(V12). 값은 `'cg-chain/1'` 고정이며, 첫 필드로 넣어 다른 용도의 같은 형식 체인과 섞이지 않게 한다. v1.0의 `b"cg-chain/1\n"` 접두와 계산 결과는 다르지만, v1은 아직 구현 전이므로 마이그레이션 문제가 없다(이 결정을 PR1 커밋 메시지에 남긴다).
- **`event_id`는 별도 필드를 두지 않는다**: `audit_events.seq`가 곧 이벤트 id이고(1..N 연속), `run_id`는 별도 필드다. §0.5 D18·§0.9 A06의 `event_id` 표현은 이 문장으로 해석한다.
- `run_id`가 `NULL`이면 문자열 `"-"`로 인코딩한다(빈 문자열·subject와 구분은 길이 접두가 보장한다).
- `detail_sha256` = `sha256(canonical_json(detail).encode()).hexdigest()` — **원문 JSON이 아니라 해시**를 체인에 넣는다. `detail_json`은 별도 열에 그대로 저장하고, **검증은 저장된 `detail_json`을 다시 canonicalize해서** 해시를 만든다(`json.loads` 뒤 `canonical_json`). 그래야 줄바꿈·키 순서 차이로 거짓 변조가 나지 않는다.
- `seq`는 **1부터 연속**이어야 한다. 구멍·중복은 `reason='seq_gap'`.
- `prev_hash` = 직전 행의 `entry_hash`, 첫 행은 `GENESIS_HASH`(64개의 `0`).
- **검증 순서(고정)**: ① `audit_events` 비어 있음 + `meta.chain_len > 0` → `reason='empty_or_truncated'` ② `meta.chain_len != MAX(seq)` → `'tail_truncated'` ③ `seq` 연속성 ④ `chain_version` ⑤ 각 행 `entry_hash` 재계산(정규화된 detail) ⑥ `prev_hash` 연결 ⑦ (있으면) `--expect-head` 대조. ①~⑥ 중 하나라도 실패 → `ChainBroken`(exit 20). ⑦만 실패 → `CG-L011`(exit 20).
- **`--expect-head`는 부분 검증에서도 진짜 머리와 비교한다**: `head`는 `MAX(seq)` 행의 `entry_hash`를 **따로 읽어** 구하고(비용 1행), `--limit`으로 앞부분만 재계산했으면 `partial=True`로 exit 10을 유지한다. 머리 불일치는 항상 exit 20 — 빈 테이블(머리=GENESIS)·전부 삭제도 같은 경로로 잡힌다(테스트 `T-CHAIN-13`).
- **테스트 벡터(고정, `T-CHAIN-02`가 단언)**: 첫 행 `chain_version='cg-chain/1', seq=1, at='2026-12-11T00:00:00+09:00', kind='init', run_id=NULL, subject='init', detail={}` 에서
  `detail_sha256 = 44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a`(= sha256(`{}`)),
  `entry_hash = 22ecab663d17b5c1d8c4c54d2f63525a6814cb87be18dc0792466720592051b8`.
  그 위에 `seq=2, at='2026-12-11T14:02:11+09:00', kind='check', run_id=7, subject='compaction-3', detail={"source_sha256":"a"*64}` 를 이으면 `entry_hash = 36e7fcfc6f83c0314265c1ec88fd6acee0e314c778c5a8fdfc37fe22e6f1befd`.
  구현이 이 두 값과 다르면 **필드 순서·길이 계산·detail 정규화 중 하나가 틀린 것**이다(바이트 길이 접두이므로 제목에 비ASCII를 넣으면 길이가 바이트로 늘어난다 — 한글 subject로 회귀 테스트를 둔다).
- **`partial`**: `limit` 때문에 끝까지 못 봤으면 `partial=True`이고 **통과시키지 않는다** — `ok=False`가 아니라 `ok=True, partial=True`로 돌려주되 CLI exit는 **10(WARN)** 이고, `--full` 없이 CI에서 쓰면 경고를 낸다(오래된 구간 변조를 영원히 못 잡는 것을 막는다. hobble-audit A26의 교훈).
- `meta.chain_len`은 append마다 **같은 트랜잭션에서** 갱신하지만 **권위 있는 값이 아니다**(검증은 `MAX(seq)`로 한다). `meta`는 UPDATE 화이트리스트 트리거로 보호되고 DELETE는 불가하므로(V05), `chain_len`만 골라 고치는 공격은 `--expect-head`로만 잡힌다 — 그것이 원장 밖 고정의 이유다.

### 4.6 `history` 질의 (SQL 전문)

```sql
-- 최근 런
SELECT run_id, session_id, seq, consecutive, created_at, ratio, is_estimate,
       verdict, exit_code, codes_json, block_count, warn_count, waived_count,
       slot_found, unevidenced_ratio, carry_ratio, policy_sha256, source_sha256, summary_sha256
FROM compaction_runs
WHERE (:session IS NULL OR session_id = :session)
  AND (:verdict IS NULL OR verdict = :verdict)
  AND (:since   IS NULL OR created_at >= :since)
ORDER BY created_at DESC, run_id DESC
LIMIT :last;

-- 코드 필터(JSON1 없이): LIKE 경계 매칭. codes_json은 '["C005","C012"]' 형태로 정규화되어 있다.
--   :code_pattern = '%"C005"%'

-- 세션 요약
SELECT session_id, COUNT(*) AS runs, MIN(created_at) AS first_at, MAX(created_at) AS last_at,
       SUM(CASE WHEN verdict='BLOCKED' THEN 1 ELSE 0 END) AS blocked,
       MAX(consecutive) AS max_consecutive
FROM compaction_runs GROUP BY session_id ORDER BY last_at DESC LIMIT :last;

-- 코드 상위(BLOCK만)
SELECT code, COUNT(*) AS n FROM compaction_findings
WHERE severity='BLOCK' GROUP BY code ORDER BY n DESC, code LIMIT 10;
```

- `--format text`는 고정 폭 표(§8.10), `--format json`은 `cg-history/1`, `--format md`는 표 + 코드 분포.
- `--terms`가 있으면 각 런의 `compaction_terms`(origin='source')에서 종류별 개수를 붙인다(느리므로 `last<=50`으로 제한, 초과는 `CG-U001`).

### 4.7 `export-bridge` 형식 (4종)

| `--for` | 스키마 | 레코드 | 소스 |
|---|---|---|---|
| `bridge-mem` | `cg-bridge/1`(키는 상대 스키마) | `DECISIONS`→`decision`, `CONSTRAINTS`→`rule`, `OPEN`→`observation` | `compaction_slots`의 `text` — 이 3슬롯은 `store_text_slots` 기본값이라 **기본 설정에서 항상 가능** |
| `run-journal` | `cg-journal/1` | 런 1건 = 객체 1개 | `runs` + `codes_json` |
| `budgetctl` | `cg-budget/1` | 런 1건 = 객체 1개 | `runs.tokens_*` |
| `prefix-guard` | `cg-prefix/1` | 런 1건 = 객체 1개 | `runs.source_tokens`/`summary_tokens` |

- `bridge-mem` 출력은 **줄마다 JSON 1개**(JSONL). 나머지 3종은 **객체 1개**(`--last N`이면 JSONL).
- `store_text=0`(또는 다른 슬롯만 저장)인 런은 `bridge-mem`으로 내보낼 수 없다 → `CG-U008`(힌트: 그 런은 `--summary`를 다시 주고 `--no-store-text` 없이 재실행). **추측해서 텍스트를 만들지 않는다.** 기본값(`store_text_slots=CONSTRAINTS·DECISIONS·OPEN`)이면 이 경우가 나지 않는다.
- `--include-waived`가 없으면 waive된 finding은 export에서 빠지되 `waived_count`는 남는다.
- 정렬: `(run.created_at, run.run_id, slot.index, line_no)`. 같은 원장이면 **바이트까지 같은 파일**이 나온다(테스트 `test_export_deterministic`).
- 쓰기는 `write_atomic`(§10.7), 반환 `ExportResult(path, records, sha256, schema)`.

### 4.8 보조 레코드 (행·배치)

```python
@dataclass(frozen=True, slots=True)
class InitResult:
    db_path: Path
    created: bool
    schema_version: int
    root: Path
    policy_sha256: str | None
    chain_len: int

@dataclass(frozen=True, slots=True)
class SessionRow:
    session_id: str
    parent_session_id: str | None
    root: str
    harness: str | None
    model: str | None
    effective_window: int | None
    started_at: str
    ended_at: str | None
    note: str | None
    created_at: str

@dataclass(frozen=True, slots=True)
class FindingRow:
    run_id: int
    finding_id: str
    code: str
    severity: str
    sub_code: str
    slot: str | None
    line_no: int | None
    term_kind: str | None
    term_value: str | None
    detail: str
    evidence_ref: str | None
    policy_key: str
    waived: int
    created_at: str

@dataclass(frozen=True, slots=True)
class SlotRow:
    run_id: int
    slot: str
    line_no: int
    kind: str
    text: str
    text_stored: int
    text_sha256: str
    evidence: str
    evidence_ref: str | None

@dataclass(frozen=True, slots=True)
class ExportResult:
    path: Path | None          # stdout이면 None
    records: int
    sha256: str
    schema: str                # cg-bridge/1 | cg-journal/1 | cg-budget/1 | cg-prefix/1
    for_target: str

# record_run 입력(verifier 결과를 평평하게 만든 것 — ledger가 verifier를 import하지 않기 위함)
@dataclass(frozen=True, slots=True)
class SlotRecord:
    slot: Slot
    line_no: int
    kind: str
    text: str
    text_stored: bool
    text_sha256: str
    evidence: Evidence
    evidence_ref: str | None = None

@dataclass(frozen=True, slots=True)
class TermRecord:
    origin: str                # 'source' | 'summary'
    kind: TermKind
    value: str
    raw: str
    occurrences: int
    protected: bool

@dataclass(frozen=True, slots=True)
class OverrideRecord:
    finding_id: str
    code: str
    sub_code: str               # C022(consecutive) waive 금지 판정에 쓴다
    slot: Slot | None
    line_no: int | None
    term_kind: TermKind | None
    term_value: str | None
    original: str               # 항상 'BLOCK'
    by: str
    reason: str
    at: str
```

### 4.9 손상·동시성·복구

| 상황 | 탐지 | 복구 |
|---|---|---|
| `audit_events` 한 행 변조 | `verify-chain` 재계산 불일치 | **복구 없음.** 원장을 버리고 새로 시작하되, 마지막 정상 `--expect-head`를 근거로 어디까지 믿을지 사람이 결정 |
| 마지막 행 삭제 | `meta.chain_len` > `MAX(seq)` → `reason='tail_truncated'` | 같음 |
| `audit_events` 전부 삭제 | 테이블 비어 있음 + `meta.chain_len>0` → `'empty_or_truncated'`. `--expect-head`가 GENESIS가 아니면 `CG-L011` | 같음 |
| `meta.chain_len`·`db_identity` 수기 조작 | `verified`에서 `MAX(seq)` 대조 또는 `db_identity` 불일치(`CG-L006`) | 같음 |
| `compaction_slots`/`terms`/`overrides` 행 삭제 시도 | 트리거 `RAISE(ABORT)` | 도구는 아무것도 하지 않는다 |
| `compaction_runs` 직접 UPDATE 시도 | 트리거 `RAISE(ABORT)` | 도구는 아무것도 하지 않는다(원장은 읽기 전용 신뢰) |
| 두 프로세스 동시 기록 | `UNIQUE(session_id,seq)` 또는 `BEGIN IMMEDIATE` 잠금 | 진 쪽 `CG-L012` → 같은 입력이면 멱등 조회로 회복 |
| WAL 파일만 남고 DB 유실 | `identify`가 `corrupt` | 백업(`sqlite3 .backup`) 안내. **자동 복구 없음** |
| `-shm` 없는 읽기 전용 매체 | `mode=ro` 열기 실패 | `doctor` D14가 미리 검사(히트: 원장을 쓰기 가능한 곳으로) |

- **`prune`·`vacuum`·`doctor --fix` 같은 자동 정리·수리 명령은 없다.** append-only 원장을 도구가 스스로 줄이면 감사가 아니다. `VACUUM`은 **사람이 sqlite3로** 한다(README 안내).

---

## 5. 규칙 카탈로그 (C001~C024)

### 5.1 규칙 데이터 구조 (`rules.py`)

```python
@dataclass(frozen=True, slots=True)
class RuleSpec:
    code: str                       # "C005"
    name: str                       # "MONEY_LOST"
    title_ko: str                   # "금액 소실"
    severity: Severity              # 기본 심각도(정책이 덮을 수 있다)
    detector: str                   # 아래 8개 중 하나
    kinds: tuple[TermKind, ...] = ()       # 대상 토큰 종류
    policy_keys: tuple[str, ...] = ()      # 이 규칙이 읽는 정책 키(문서·검사용)
    sub_codes: tuple[str, ...] = ()        # 허용 sub_code
    blockable: bool = True                 # waive 가능 여부(False면 무결성)
    non_waivable_sub_codes: tuple[str, ...] = ()   # 이 sub_code는 waive 불가(C022: ("consecutive",))
    tests: tuple[str, ...] = ()            # §12의 테스트 id

# detector 8종(정확한 이름)
DETECTORS = (
    "slot_structure", "line_hygiene", "term_loss", "term_support",
    "line_evidence", "prohibition", "merge", "loop",
)

CATALOG: Mapping[str, RuleSpec]      # 삽입 순서 = code 순서(C001..C024), 24개 고정
CATALOG_ORDER: tuple[str, ...]
```

- `blockable=False`는 `C023`·`C024`이고, `C022`는 `blockable=True`이되 `non_waivable_sub_codes=("consecutive",)`로 그 하나만 막는다(V14). 이 값은 테스트(`T-CLI-13`)와 DDL `CHECK`가 함께 단언한다.
- **카탈로그는 코드 상수**다(정책 파일이 아니다). 이유: 24개는 **이 도구의 정체성**이고, 사용자가 규칙을 추가/삭제하면 "C번호"가 계약이 아니게 된다. 사용자가 바꿀 수 있는 것은 **심각도·임계·어휘**뿐이다(§5.8).
- `CATALOG`은 `__init__` 시점에 24개인지 스스로 검사한다(개수·코드 연속성·중복 id·detector 이름). 위반은 import 시 `InternalError` — 테스트가 아니라 **프로덕션 코드**가 잡는다(카탈로그가 깨진 채로 판정하면 안 되므로).

### 5.2 심각도·집계 규칙

| 규칙 | 내용 |
|---|---|
| 기본 | `Policy.severity(code)` = `severity.overrides[code]` ?? `CATALOG[code].severity` |
| sub_code 승격 | 규칙별 표(§5.4 각 소절). 예: C018은 `money/number/date/path` → BLOCK, `url/command/id` → WARN |
| 비율 승격 | C019: `unevidenced_ratio ≥ warn` → WARN, `≥ block` → BLOCK. C021: `carry_ratio ≤ block_carry_ratio` → BLOCK. C022: `consecutive ≥ max` → BLOCK, `== warn` → WARN |
| override | `BLOCK → WARN`만. `C023`·`C024`·`C022(consecutive)`는 불가(§2.5) |
| 집계 | `counts.block/warn/info`·`runs.block_count/warn_count`는 **effective_severity**(override 후)에서 센다. `counts.waived`는 "내려간 수" |
| finding 레코드 | `severity`(원래) + `effective_severity`(판정) + `waived`를 함께 저장한다. 같은 값이면 `waived=0` |
| `--strict` | `severity.strict_escalate`에 든 WARN 규칙을 BLOCK으로. override 무시 |
| verdict | `max(severity)` → `PASS/WARN/BLOCKED`. finding 0이면 PASS |
| 상한 | finding이 `limits.max_findings`를 넘으면 **심각도 높은 순·코드 순·줄 순**으로 자르고 `truncated_blocks=true`. `counts`는 자르기 **전** 값 |

- **finding 정렬(고정)**: `(severity rank desc, code asc, slot index asc, line_no asc, term_kind asc, term_value asc)`. 같은 원장이면 리포트가 바이트까지 같다.
- **같은 (code, slot, line, term) 중복 금지**: `finding_id`가 같으므로 dict로 합치고 `detail`은 첫 것만 남긴다.

### 5.3 규칙 24개 요약표

| 코드 | 이름 | 무엇을 잡는가 | 기본 | detector | 정책 키(대표) |
|---|---|---|---|---|---|
| C001 | `SLOT_MISSING` | 필수 슬롯 누락 | BLOCK | slot_structure | `slots.required` |
| C002 | `SLOT_EMPTY` | 슬롯은 있으나 줄 0 | BLOCK/WARN | slot_structure | `slots.required_non_empty` |
| C003 | `SLOT_ORDER` | 슬롯 순서 뒤바뀜 | WARN | slot_structure | `slots.strict_order` |
| C004 | `LINE_DUPLICATE` | 같은 슬롯 안 중복 줄 | WARN | line_hygiene | `slots.max_lines_per_slot` |
| C005 | `MONEY_LOST` | 보호 금액 소실 | BLOCK | term_loss | `loss.*` |
| C006 | `NUMBER_LOST` | 보호 숫자 소실 | BLOCK/WARN | term_loss | `loss.*` |
| C007 | `DATE_LOST` | 보호 날짜·기한 소실 | BLOCK/WARN | term_loss | `loss.*` |
| C008 | `PATH_LOST` | 보호 경로·파일명 소실 | BLOCK/WARN | term_loss | `loss.*` |
| C009 | `URL_LOST` | URL 소실 | WARN | term_loss | `loss.warn_lost_ratio.url` |
| C010 | `COMMAND_LOST` | 명령·플래그 소실 | WARN | term_loss | `loss.warn_lost_ratio.command` |
| C011 | `ID_LOST` | 이슈·PR·커밋·버전 소실 | WARN | term_loss | `loss.warn_lost_ratio.id` |
| C012 | `PROHIBITION_LOST` | 금지 규칙 소실 | BLOCK | prohibition | `prohibition.*` |
| C013 | `NEGATION_FLIP` | 금지→허용(또는 반대) 극성 반전 | BLOCK | prohibition | `prohibition.polarity_window_chars` |
| C014 | `VALUE_CONFLICT` | 슬롯 간 같은 대상 다른 값(OPEN이 낀 쌍은 `open_pending` WARN) | BLOCK/WARN | term_support | `evidence.conflict_min_shared`·`limits.max_pairs` |
| C015 | `GOAL_DRIFT` | GOAL이 원문 앞부분과 어긋남 | WARN | line_evidence | `evidence.*` |
| C016 | `NEXT_UNVERIFIABLE` | NEXT가 검증 불가능한 문장 | WARN | line_evidence | `evidence.*` |
| C017 | `QUOTE_UNSUPPORTED` | 인용한 구절이 원문에 없음(환각 인용) | BLOCK | line_evidence | `evidence.min_quote_chars` |
| C018 | `TERM_UNSUPPORTED` | 요약에만 있는 토큰(환각) | BLOCK/WARN | term_support | `evidence.*` |
| C019 | `LINE_UNEVIDENCED` | 줄 단위 근거 없음 | WARN/BLOCK | line_evidence | `evidence.unevidenced_*` |
| C020 | `COMPRESSION_SHAPE` | 요약이 더 김 / 과압축 | WARN | loop | `shape.*` |
| C021 | `FROM_SCRATCH` | 이전 요약 병합 흔적 없음 | WARN/BLOCK | merge | `merge.*` |
| C022 | `COMPACTION_BUDGET` | 연속 압축 초과·조기 압축·윈도 포화(`consecutive`는 waive 불가) | BLOCK/WARN | loop | `budget.*` |
| C023 | `LOOP_NO_PROGRESS` | 직전과 같거나 거의 같은 요약 | BLOCK | loop | `merge.similarity_ngram` |
| C024 | `SOURCE_INTEGRITY` | sha 불일치·seq 구멍·부모 불명·**체인 손상** | BLOCK | loop | `limits.chain_verify_tail` |

### 5.4 규칙별 상세

> 각 소절의 **예**는 테스트 픽스처의 원형이다(§12.2의 id와 짝). 「양성」은 finding이 나야 하는 경우, 「음성」은 나면 안 되는 경우다.

#### C001 `SLOT_MISSING` — 필수 슬롯 누락

- **정의**: 요약에 `slots.required`(기본 6개) 중 없는 슬롯이 있다.
- **알고리즘**: `parse_slots()`의 `found` 집합을 `required`와 차집합. 슬롯이 아예 없으면 **finding 1개/슬롯**.
- **심각도**: BLOCK. `required_non_empty`에 없는 슬롯이 비어 있는 것과 구분한다(C002).
- **오탐 방어**: ① 헤더 별칭(`목표`·`제약`·`진행`·`결정`·`열린 질문`·`다음`) 인정 ② `--input-format json-slots`에서는 키 이름을 슬롯으로 매핑 ③ 마크다운 `## GOAL`·`**[GOAL]**`·`GOAL:` 모두 인정. **헤더가 하나도 없으면 C001이 아니라 `CG-V002`(exit 2)** — 6슬롯 판정 자체가 불가능한 입력을 "6개 누락"으로 부르면 오해를 만든다.
- **예**: 양성 — `CONSTRAINTS` 헤더 없음. 음성 — `## 제약조건:` + 항목 3개.
- **테스트**: `test_slots.py::T-SLOT-01..06`

#### C002 `SLOT_EMPTY` — 슬롯은 있으나 0줄

- **정의**: 헤더는 있는데 항목이 0개(공백·주석만).
- **심각도**: `slots.required_non_empty`(기본 `GOAL`,`NEXT`) → BLOCK, 나머지 → WARN. sub_code: `required` / `optional`.
- **오탐 방어**: `OPEN`은 정상적으로 "없음"일 수 있다 → WARN(정보에 가깝다). `PROGRESS`는 세션 시작 직후 비어 있을 수 있다 → WARN.
- **예**: 양성 — `NEXT:` 다음 줄이 빈 줄. 음성 — `OPEN: - 없음`(줄이 있다).
- **테스트**: `T-SLOT-07..10`

#### C003 `SLOT_ORDER` — 슬롯 순서 뒤바뀜

- **정의**: 등장 순서가 `SLOT_ORDER`와 다르다.
- **심각도**: WARN(모델이 순서를 섞어도 내용은 읽힌다). `slots.strict_order=false`면 검사하지 않는다.
- **오탐 방어**: 없는 슬롯은 건너뛰고 **존재하는 슬롯끼리** 비교한다(누락은 C001).
- **예**: 양성 — `DECISIONS`가 `PROGRESS`보다 먼저. 음성 — 5슬롯만 있지만 순서는 정상.
- **테스트**: `T-SLOT-11..13`

#### C004 `LINE_DUPLICATE` — 같은 슬롯 안 중복 줄

- **정의**: 한 슬롯 안 두 줄의 `normalized`가 같다(불릿·번호·공백 차이는 무시).
- **심각도**: WARN. `slots.max_lines_per_slot` 초과도 같은 규칙의 sub_code `overflow`(WARN)로 잡되, 잘라낸 줄은 `warnings`에도 남긴다.
- **오탐 방어**: ① `normalized`는 소문자화·구두점 접기 후 비교하되 **숫자는 보존**한다(`12/11`과 `12/13`은 다르다) ② 서로 다른 슬롯의 같은 문장은 중복이 아니다(그건 정상적인 반복 강조다).
- **예**: 양성 — `DECISIONS`에 같은 문장 2번. 음성 — 같은 문장이 `CONSTRAINTS`와 `DECISIONS`에 각각.
- **테스트**: `T-SLOT-14..17`

#### C005 `MONEY_LOST` — 금액 소실

- **정의**: 원문의 **보호된** 금액 토큰이 요약의 금액 토큰 집합에 없다.
- **보호 판정**: `loss.protect_kinds`에 `money`가 있고, ① 원문 끝 `max(protect_tail_chars, len*protect_tail_ratio)` 구간에 등장했거나 ② `critical_patterns`(확정·마감·기한·예산·금액·계약·결제·환불·서명…)의 `critical_window_chars` 안에 있거나 ③ `--protect-term`/`--protect-regex`에 걸렸거나 ④ **원문 앞 `protect_head_chars`(2,000) 구간**에 있거나 ⑤ **금지 규칙(`loss.protect_prohibition=true`)의 문장** 안에 있으면 보호다. ④·⑤가 없으면 "첫 줄에 온 마감·금지"가 긴 원문에서 비보호로 남는다(V25).
- **알고리즘**: `lost = source_money.values - summary_money.values`(정규화 값 기준). `protected_lost`를 앞에서부터 `loss.max_block_terms`개까지 finding으로 만들고, 나머지는 `detail`에 `+N건`으로 집계한다.
- **심각도**: 보호 → BLOCK. 비보호 소실은 `lost_unprotected`에 세고 `warn_lost_ratio.money`(0.25) 초과 시 **WARN 1건**(sub_code `ratio`).
- **오탐 방어**: ① 단위 환산(`123만원`=`1,230,000`,`₩1,230,000`=`KRW`) ② 부가세·할인 전후 금액이 다르면 **다른 값**이다(합치지 않는다) ③ 요약이 `약 120만원`처럼 근사치로 바꿨으면 **소실**이다(근사는 보존이 아니다) — 단, `약`·`~` 표지가 붙은 원문 값은 `warn`으로 낮춘다(정책 `loss.approx_downgrade=true`) ④ **알려진 한계**: `1억 2,300만`은 두 토큰으로 뽑히므로(§6.3) `123,000,000원`으로 다시 쓴 요약에서는 두 건의 거짓 소실이 난다 → `--protect-term`으로 그 값을 명시하거나, 요약이 원 표기를 유지하게 한다(§15.1-13, `T-LOSS-43`).
- **예**: 양성 — 원문 `₩1,230,000`(마지막 4,000자) → 요약에 금액 없음. 음성 — 요약 `123만원`(같은 값).
- **테스트**: `test_loss.py::T-LOSS-01..08`

#### C006 `NUMBER_LOST` — (보호) 숫자 소실

- **정의**: 금액이 아닌 숫자(비율·개수·버전 아닌 수치·온도·임계) 중 **보호된** 것의 소실.
- **심각도**: 보호 → BLOCK, 그 외 비율 초과(0.5) → WARN.
- **오탐 방어**: ① 목록 번호(`1.`·`2)`)는 추출 전에 제거 ② 금액·날짜·경로와 **겹치는 span은 제외**(D4) ③ 버전 문자열(`v2.1.334`)은 `id`로 ④ 단위 없는 단독 정수는 `min_number_digits` 적용.
- **예**: 양성 — 원문 `재시도 3회, 타임아웃 30초` 중 `30`이 마지막 구간인데 요약에 없음. 음성 — 요약 `30초`.
- **테스트**: `T-LOSS-09..14`

#### C007 `DATE_LOST` — 날짜·기한 소실

- **정의**: 원문의 보호된 날짜·시간·D-day가 요약에 없다.
- **정규화**: `2026-12-11`·`2026/12/11`·`12월 11일`·`12/11`·`D-4`·`14:30` → `2026-12-11` / `14:30` / `D-4@2026-12-11`. 연도가 생략된 `12/11`은 `terms.reference_year`(없으면 세션 `started_at`의 연도)를 쓴다. **연도 추정 사실을 `raw`와 `detail`에 남긴다**.
- **심각도**: 보호 → BLOCK, 비율(0.25) 초과 → WARN.
- **오탐 방어**: ① `12/11`과 `2026-12-11`은 같은 값 ② `12월 11일`과 `12/11`도 같은 값이나, **연도가 다르면 다른 값**(`2025-12-11` ≠ `2026-12-11`) ③ 시간대 표기(`KST`/`+09:00`)는 값에 포함하지 않고 `detail`에만(같은 순간의 다른 표기를 다르게 보지 않기 위해).
- **예**: 양성 — 원문 `기말 마감 12/15 23:59` → 요약에 날짜 없음. 음성 — 요약 `2026-12-15 23:59 마감`.
- **테스트**: `T-LOSS-15..22`

#### C008 `PATH_LOST` — 경로·파일명 소실

- **정의**: 원문의 보호된 경로·파일명이 요약에 없다.
- **정규화**: `\` → `/`, 선행 `./` 제거, 중복 `/` 접기. 대소문자는 **보존**한다(Linux는 구분한다).
- **심각도**: 보호 → BLOCK, 비율(0.25) 초과 → WARN.
- **오탐 방어**: ① 확장자 목록(`.py .md .json .yaml .yml .toml .ini .cfg .db .sql .txt .log .csv .tsv .sh .cmd .bat .ps1 .hwp .hwpx .pdf .xlsx .docx .html .js .ts`)에 걸리거나 디렉터리 구분자가 있는 것만 경로 ② `3.14` 같은 소수를 경로로 보지 않는다(숫자 우선) ③ 디렉터리만(`src/`)도 경로 ④ basename만 다른 경로(`a/cli.py` vs `b/cli.py`)는 **다른 값**이다.
- **예**: 양성 — 원문 ``repos/agent-toolkit/compaction-gate/docs/PLAN.md`` → 요약에 파일명 없음. 음성 — 요약 `…/docs/PLAN.md`(부분 경로는 **다른 값** → 소실로 본다).
- **테스트**: `T-LOSS-23..30`

#### C009 `URL_LOST` — URL 소실

- **정의**: 원문의 URL이 요약에 없다. **WARN만**(보호 대상 아님).
- **정규화**: 스킴·호스트 소문자, 기본 포트 제거, 끝 구두점(`.,;:!?`) 제거, 프래그먼트 제거. 경로·쿼리는 보존.
- **오탐 방어**: ① 같은 호스트의 다른 경로는 다른 값 ② `example.com`처럼 스킴 없는 표기는 URL로 보지 않는다(경로/식별자로 오인 방지).
- **테스트**: `T-LOSS-31..33`

#### C010 `COMMAND_LOST` — 명령·플래그 소실

- **정의**: 원문의 명령·플래그가 요약에 없다. **WARN만**.
- **정규화**: 선행 `$ `·`> ` 제거, 연속 공백 접기, 따옴표 유지. `--flag=value`는 그대로.
- **오탐 방어**: ① `terms.commands` 목록의 첫 단어이거나 백틱 안에 있을 때만 ② 일반 단어(`go`·`make`·`run`)는 **목록에 있을 때만** ③ 플래그 단독(`--json`)은 명령의 일부로 보고 따로 세지 않는다(중복 카운트 방지).
- **테스트**: `T-LOSS-34..36`

#### C011 `ID_LOST` — 식별자 소실

- **정의**: PR·이슈·커밋·티켓·버전·UUID·핸들 소실. **WARN만**.
- **정규화**: `#12`→`PR12`/`ISSUE12`(문맥 단어가 앞에 있으면), `ABC-123` 그대로, `v2.1.334`→`v2.1.334`, 7~40 hex이면서 `a-f`를 포함하면 `commit:<hex>`, `@handle` 그대로.
- **오탐 방어**: ① 40자리 hex만으로 된 해시는 **저장하지 않는다**(토큰이 아니라 무결성 값) — `sha256` 뒤에 오는 64 hex는 제외 ② 순수 숫자는 id가 아니다.
- **테스트**: `T-LOSS-37..40`

#### C012 `PROHIBITION_LOST` — 금지 규칙 소실

- **정의**: 원문의 금지 규칙(부정 극성 문장)이 요약에 없다.
- **알고리즘**: 원문에서 `extract_prohibitions()`가 만든 각 규칙에 대해, 요약의 `CONSTRAINTS` 줄과 `core` Jaccard ≥ `same_rule_jaccard`(0.5)인 줄을 찾는다. 없으면 **요약 전체**를 다시 본다.
  - 어디에도 없음 → **BLOCK** (`sub_code=absent`)
  - 다른 슬롯에 있음 → **WARN** (`sub_code=wrong_slot`, `detail`에 슬롯 이름)
  - `CONSTRAINTS`에 있음 → 통과
- **심각도**: BLOCK(absent). `require_constraint_slot=false`면 wrong_slot도 통과.
- **임계**: core 최소 `prohibition.min_core_tokens`(2).
- **오탐 방어**: ① 원문의 인용·코드펜스 안 문장은 금지 규칙으로 뽑지 않는다(예시일 수 있다 — `extract_prohibitions`가 펜스 안을 건너뛴다) ② 질문문(`~하지 않을까?`)은 제외 ③ `core`가 1개 토큰뿐이면(예: `하지 마`만) 규칙으로 만들지 않는다(최소 2개). ④ 완곡·이중부정 구문은 규칙이 되지 않지만 `prohibition_suspected`에 세어 **미탐을 보이게** 한다(§5.5.2).
- **예**: 양성 — 원문 `보호 브랜치에는 절대 force push 하지 마` / 요약 CONSTRAINTS에 force push 없음. 음성 — 요약 `force push 금지`.
- **테스트**: `test_prohibition.py::T-PRO-01..08`

#### C013 `NEGATION_FLIP` — 극성 반전

- **정의**: 원문 금지 규칙의 `core`가 요약에 나타나는데, 그 절에 **부정 표지가 없다**(= 허용으로 바뀜).
- **알고리즘**: 요약 줄에서 `core` 토큰이 `polarity_window_chars`(24) 안에 모여 있는 구간을 찾고, 같은 창에서 ① `prohibition.double_negation` 구문이 먼저 보이면 `POS`(취소) ② 아니면 `prohibition.*_markers`가 있는지 본다 — 있으면 NEG, 없으면 UNKNOWN. `POS`면 **BLOCK**, UNKNOWN이면 finding 없음.
- **오탐 방어**: ① `"force push는 위험하다"`처럼 **금지가 아닌 서술**은 core가 `force push` 하나뿐이라 규칙 core(2개 이상)와 Jaccard가 낮아 안 걸린다 ② `"force push 금지"`는 `금지` 표지가 있으므로 통과 ③ 이중부정 취소(`"하지 않는 게 아니라"`)는 **어휘 목록 + 구문 우선**으로 처리해 허용으로 읽는다(형태소 분석 없이 가능한 유일한 결정론적 방법) ④ 그 밖의 어미 변화·완곡은 **미탐 허용**(§15.1-4)하되, 완곡 표지가 있는 문장은 `prohibition_suspected`로 **세어 보이게** 한다(§5.5.2).
- **예**: 양성 — 원문 `절대 force push 하지 마` / 요약 `force push는 허용`. 음성 — 요약 `force push 금지(보호 브랜치)`, `force push하지 않는다`.
- **테스트**: `T-PRO-09..14`, `T-PRO-17..19`(이중부정·보강)

#### C014 `VALUE_CONFLICT` — 같은 대상, 다른 값

- **정의**: 서로 다른 슬롯의 두 줄이 같은 대상(내용 토큰 2개 이상 공유)을 말하면서 **같은 종류의 다른 값**(날짜·금액·숫자)을 갖는다.
- **알고리즘**: 역색인(내용 토큰 → 줄 목록)으로 후보 쌍을 만들고(최대 `limits.max_pairs`=10,000쌍), 각 쌍에서 ① 슬롯이 다르고 ② 공유 내용 토큰 ≥ `evidence.conflict_min_shared`(2) ③ 같은 `kind`의 값이 서로 다름 → ④ **두 슬롯 중 하나라도 `OPEN`이면 WARN(`sub_code=open_pending`), 아니면 BLOCK**.
- **왜 OPEN을 낮추는가**(V26): `OPEN`은 "아직 정해지지 않은 질문"이고 `DECISIONS`는 "정해진 것"이다. 같은 항목이 두 슬롯에 갈라져도(브리프가 지적한 경계 모호성) 값이 다를 수 있는 것이 **정상**이다(`12/13?` vs `12/15 확정`). 이를 BLOCK하면 모델의 슬롯 분류 실수가 게이트 오탐이 된다. 값이 정반대인 것이 위험하면 `--strict`로 승격한다(`severity.strict_escalate`에 `C014`를 넣는다).
- **오탐 방어**: ① 한 줄 안의 두 날짜(범위 `12/11~12/13`)는 충돌이 아니다 ② 같은 슬롯 안은 제외(중복은 C004) ③ `PROGRESS`의 "1차 12/11, 2차 12/15"처럼 **단계가 다른 값**은 공유 토큰이 서로 달라 안 걸린다 ④ 후보 쌍 상한 초과는 `warnings`에 남긴다.
- **예**: 양성 — `CONSTRAINTS: 발표는 12/13` + `NEXT: 12/15 발표 준비`. 음성 — `CONSTRAINTS: 발표 12/13`, `NEXT: 12/13 발표 리허설`.
- **테스트**: `test_evidence.py::T-EVID-20..23`, `T-EVID-33`(`open_pending`)

#### C015 `GOAL_DRIFT` — GOAL이 원문과 어긋남

- **정의**: `GOAL` 슬롯의 내용이 원문 앞부분(`goal_scan_chars`, 기본 2,000자)과 겹치지 않는다.
- **알고리즘**: GOAL의 내용 토큰 집합과 원문 앞부분의 토큰 집합 Jaccard가 `evidence.goal_min_overlap`(0.12) 미만이고 GOAL 토큰이 `evidence.goal_min_tokens`(5) 이상이면 **WARN**.
- **오탐 방어**: ① 원문이 꼬리만 담긴 조각이면 GOAL이 정당하게 다를 수 있다 → `--goal-ref FILE|TEXT`가 오면 그것과 비교하고, 없으면 WARN에 `detail="원문 앞부분 기준(근사)"`를 붙인다 ② GOAL이 2문장 이하로 짧으면 검사하지 않는다(토큰 부족).
- **테스트**: `T-EVID-24..26`

#### C016 `NEXT_UNVERIFIABLE` — NEXT가 검증 불가능

- **정의**: `NEXT` 줄이 "다음에 계속"처럼 **검증할 대상이 없는** 문장이다.
- **알고리즘**: NEXT 줄에서 ① 내용 토큰 < `evidence.min_content_tokens`(3) 이고 ② 토큰(path/command/id/date)·동작 동사(`구현·확인·작성·전송·실행·배포·수정·테스트·리뷰·제출`)·대상 명사가 모두 없으면 **WARN**. 또한 NEXT 줄이 GOAL 문장과 정규화 후 `evidence.next_goal_similarity`(0.9) 이상 같으면 `sub_code=restates_goal` WARN.
- **오탐 방어**: `"계속"`·`"이어서"`만 있는 줄은 잡되, `"계속: 12/13 발표 리허설"`은 토큰이 있어 통과.
- **테스트**: `T-EVID-27..29`

#### C017 `QUOTE_UNSUPPORTED` — 인용이 원문에 없음

- **정의**: 요약의 인용/백틱 구절(`"…"`, `“…”`, `` `…` ``, `「…」`)이 정규화된 원문에 **부분 문자열로 없다**.
- **알고리즘**: 인용 후보 중 `min_quote_chars`(4) 이상인 것만, `max_quote_chars`(400)로 자른 뒤 `normalize(quote) in normalize(source)` 검사. 없으면 **BLOCK**(`sub_code=not_found`).
- **오탐 방어**: ① 정규화는 공백 접기·NFC·따옴표 통일만(단어를 바꾸지 않는다) ② 원문이 **잘렸으면**(`source_truncated=1`) 인용 검사를 **WARN으로 낮춘다**(`sub_code=truncated_source`) — 없는 게 아니라 안 읽은 것일 수 있다 ③ 4자 미만 인용(`"네"`)은 검사하지 않는다.
- **예**: 양성 — 요약 `` `bin/compaction-gate.cmd` `` 인데 원문에 없음. 음성 — 원문에 그대로 있는 구절.
- **테스트**: `T-EVID-01..06`

#### C018 `TERM_UNSUPPORTED` — 요약에만 있는 토큰

- **정의**: 요약의 토큰이 원문 토큰 집합에 없다 = **환각**.
- **심각도**: `money·number·date·path` → **BLOCK**, `url·command·id` → **WARN**.
- **오탐 방어**: ① 원문이 잘렸으면 WARN으로 낮춤(위와 같은 이유) ② `NEXT`의 날짜·경로도 **원문에 있어야** 한다(미래 계획이어도 근거는 과거 문맥이다) — 단, `--allow-new-terms`가 오면 NEXT만 면제(명시적 선택) ③ 숫자 1~2자리는 `terms.min_number_digits`로 걸러 오탐 감소.
- **예**: 양성 — 원문에 `12/13`이 없는데 요약 `발표 12/13`. 음성 — 원문 `12/13 발표` / 요약 `12/13`. 
- **테스트**: `T-EVID-07..12`

#### C019 `LINE_UNEVIDENCED` — 줄 단위 근거 없음

- **정의**: 줄이 원문에 닿지 않는다(인용·토큰+n-gram·식별자 모두 실패).
- **알고리즘**(줄마다, §7.1):
  1. 인용 일치 → `QUOTED`
  2. n-gram 겹침 ≥ `min_ngram_coverage`(0.34) → `NGRAM`
  3. 토큰 일치 ≥ 1 **그리고** (겹침 ≥ `term_min_coverage`(0.15) **또는** 식별자 일치 ≥ 1) → `TERM`
  4. 슬롯이 `slots_exempt_ngram`에 있음 → `EXEMPT`
  5. 그 외 → `NONE` → finding
- **심각도**: 비율 `unevidenced / denominator`(0.10) → WARN, ≥ `evidence.unevidenced_block_ratio`(0.25) → BLOCK. 줄 1개만으로는 INFO(집계에만 반영).
- **분모(정확, V17)**: `denominator = lines_total - exempt - short` — `lines_total`은 **이미 헤더·프리앰블을 제외한 항목 줄 수**다(§4.1 노트 8). `exempt`는 `slots_exempt_ngram`에 든 슬롯의 줄, `short`는 내용 토큰 < `evidence.min_content_tokens`(3)인 줄이다. 분모가 0이면 비율은 0.0이고 C019는 나지 않는다(0 나누기 금지).
- **오탐 방어**: ① `NEXT` 면제 ② 불용어 제거 후 n-gram ③ 짧은 줄(내용 토큰 < 3)은 분모·분자에서 제외 ④ 정당한 바꿔쓰기는 0.34 임계로 통과시키도록 **낮게** 잡았다(미캘리브레이션 명시).
- **테스트**: `T-EVID-13..19`

#### C020 `COMPRESSION_SHAPE` — 요약이 더 김 / 과압축

- **정의**: `ratio = summary_tokens / source_tokens`.
- **sub_code**: `longer`(ratio > `shape.max_ratio`=1.0) WARN, `over`(ratio < `shape.min_ratio`=0.02) WARN.
- **면제**: `source_tokens < shape.min_source_tokens`(1,000)이면 검사하지 않는다(짧은 원문은 비율이 의미 없다).
- **오탐 방어**: 토큰이 근사면 `is_estimate=true`를 `detail`에 넣고, **BLOCK으로 승격하지 않는다**(G10).
- **테스트**: `T-LOOP-01..04`

#### C021 `FROM_SCRATCH` — 병합 흔적 없음

- **정의**: `--prev`(또는 원장의 직전 요약)가 있는데 새 요약이 이전 요약의 항목을 이어받지 않았다.
- **알고리즘**:
  1. prev의 항목 = `DECISIONS` + `OPEN` + `CONSTRAINTS` 줄(각 줄의 내용 토큰 상위 8개 = core).
  2. 각 prev 항목에 대해 새 요약의 **같은 슬롯 우선, 없으면 전체**에서 core Jaccard ≥ `merge.same_item_jaccard`(0.4)인 줄이 있으면 이월.
  3. `carry_ratio = 이월 / prev 항목 수`.
  4. `prev 항목 수 ≥ min_prev_items`(3) 이고 `carry_ratio ≤ block_carry_ratio`(0.0) → **BLOCK**(`sub_code=zero_carry`).
  5. `carry_ratio < min_carry_ratio`(0.6) → **WARN**(`sub_code=low_carry`).
- **오탐 방어**: ① prev가 없으면 검사하지 않는다(`carry_ratio=null`) ② prev가 6슬롯이 아니면(이전 도구 버전) 검사하지 않는다 ③ **완료된 항목은 사라지는 것이 정상**이므로 `PROGRESS`는 이월 계산에서 뺀다 ④ `DECISIONS`에서 "버린 대안"이 빠진 것은 이월 위반이 아니다(별도 규칙 없음 — §0.6-5).
- **예**: 양성 — prev `DECISIONS` 3개(`A안 채택`, `B안 폐기`, `12/13 배포 확정`) / 새 요약 `DECISIONS: 없음`. 음성 — 2개 이월.
- **테스트**: `test_merge_loop.py::T-MRG-01..08`

#### C022 `COMPACTION_BUDGET` — 연속·조기·포화

- **sub_code 3종**:

| sub_code | 조건 | 심각도 | 정책 키 |
|---|---|---|---|
| `consecutive` | `LoopContext.consecutive ≥ budget.max_consecutive`(3) | **BLOCK**(waive 불가) | `budget.max_consecutive` |
| `consecutive_warn` | `consecutive == budget.warn_consecutive`(2) | WARN | `budget.warn_consecutive` |
| `premature` | `source_tokens < window_tokens - buffer_tokens` (기본 387,000) | WARN | `budget.enforce_premature`가 true일 때만 |
| `window_full` | `summary_tokens / effective_window > max_window_fill`(0.85) | WARN | `budget.max_window_fill` |

- **`consecutive`의 근거**: 원문 문서는 "2회 초과 중단"을 권고하고 brief는 "3회 이상 차단"을 요구한다. 둘을 합쳐 **2회째 WARN, 3회째 BLOCK**으로 두었다(§0.6-2).
- **오탐 방어**: ① `--no-record`면 `LoopContext.empty`(`lineage_depth=0`)이므로 consecutive 검사 면제(`unrecorded` 경고). **`--dry-run`은 원장을 읽으므로 실제 계보로 검사하고 기록만 생략**한다(원장이 없으면 `ledger_missing` + 면제) ② `effective_window`가 없으면 `window_full` 검사 생략 ③ `premature`는 기본 꺼짐(문서 값이 하네스마다 다르므로 강제하지 않는다).
- **예**: 양성 — 같은 세션 seq=3. 음성 — seq=1 또는 `parent` 없는 새 세션.
- **테스트**: `T-LOOP-05..14`

#### C023 `LOOP_NO_PROGRESS` — 같은 요약의 반복

- **정의**: 직전 요약과 새 요약이 같거나 거의 같다(압축이 아무것도 바꾸지 않았다).
- **알고리즘**: ① `summary_sha256 == prev_summary_sha256` → **BLOCK**(`identical`) ② 아니면 `difflib.SequenceMatcher(None, prev_norm[:20000], new_norm[:20000]).quick_ratio()` ≥ 0.995 후 `ratio()` ≥ `merge.similarity_threshold`(0.98) → **BLOCK**(`similar`).
- **오탐 방어**: ① 20,000자 상한(비용 O(n²) 방지) ② prev가 없으면 검사 안 함 ③ 짧은 요약(`< merge.short_summary_chars`, 200자)은 임계를 `min(0.995, threshold+0.01)`로 올린다(짧을수록 우연히 비슷하다).
- **테스트**: `T-LOOP-15..19`

#### C024 `SOURCE_INTEGRITY` — 입력·계보 무결성

- **sub_code 6종**(`chain_broken` 포함, V06):

| sub_code | 조건 |
|---|---|
| `chain_broken` | `verify_tail` 실패(`meta.chain_len` 불일치·빈 테이블·테일 해시 불일치) 또는 `--expect-head` 불일치 |
| `seq_conflict` | 같은 `(session,seq)`에 **다른** source/summary/prev sha가 이미 기록됨 |
| `gapped_seq` | `seq > 1`인데 `(session, seq-1)`이 없다 |
| `parent_unknown` | `--parent`가 원장에 없다 |
| `prev_mismatch` | `--prev` sha가 원장의 `(session, seq-1).summary_sha256`과 다르다 |
| `source_changed` | `--expect-source-sha`와 실제 sha가 다르다 |

- **심각도**: BLOCK 고정. **waive 불가**(§2.5). `integrity_blocked=true`.
- **의미**: 이 코드는 "요약이 나쁘다"가 아니라 **"이 판정의 전제가 깨졌다"**이다. 그래서 `detail`에 "요약을 고치지 말고 입력을 확인하라"를 넣고, CLI의 `NEXT` 힌트도 다르게 낸다.
- **테스트**: `T-MRG-09..14`, `test_ledger.py::T-LED-20..23`

### 5.5 금지·부정 어휘 (정본은 부록 C)

| 범주 | 한국어(예) | 영어(예) | 비고 |
|---|---|---|---|
| 강한 금지 | `절대`+`하지 마/말/금지/불가/안 돼/안 됨`, `금지`, `하지 말 것`, `하면 안 된다` | `never`, `do not`, `don't`, `must not`, `mustn't`, `should not`, `no <verb>ing`, `prohibited` — **대소문자 무시**(`NEVER`·`DO NOT`·`Must Not` 모두) | C012·C013 |
| 조건부 금지 | `~없이는 하지 마`, `~전에는 금지` | `do not … until`, `never … without` | 조건절은 core에 포함 |
| 완곡 | `~는 게 좋지 않다`, `~는 피하는 편이`, `권장하지 않는다`, `바람직하지 않다`, `지양`, `삼가`, `자제`, `~은 곤란` | `better not`, `avoid`, `not recommended`, `discouraged` | **기본은 의심 카운터만**(판정 없음). `prohibition.strict=true`면 금지로 승격(오탐↑). CLI 플래그는 없다(정책으로만) |
| 이중부정 취소 | `하지 않는 게 아니라`, `안 하는 게 아니라`, `금지가 아니다`, `허용하지 않는 것은 아니다` | `not that you cannot`, `it is not banned` | **허용(POS)으로 읽는다** — C013 반전 판정의 핵심(V15) |
| 허용 표지(반전 판정용) | `해도 된다`, `허용`, `가능`, `괜찮다` | `allowed`, `you may`, `it's fine to`, `OK to` | C013의 POS 근거 |

- 어휘 파일은 `data/vocabulary.ko.txt`·`vocabulary.en.txt`(한 줄 한 표지, `#` 주석). 파일 안은 **구간 주석**으로 나뉜다: `# [strong]`(기본) · `# [hedge]` · `# [dbl]` · `# [pos]`. 섹션 표시가 없는 첫 구간은 `strong`이다. `load_vocabulary()`가 네 집합을 돌려준다(§6.9). 정책 키(`prohibition.ko_markers`·`hedge_markers`·`double_negation`)가 오면 **정책이 정본**이고 파일은 기본값이다.
- **극성 판정 창**: 표지와 core 토큰의 문자 거리 ≤ `polarity_window_chars`(24). 같은 줄이라도 창 밖이면 그 core는 극성 미정(UNKNOWN)으로 두고 반전 판정을 하지 않는다(오탐 방지).
- **곱셈이 아니라 구문 우선**: 같은 창에 NEG 표지가 2개 있어도(`금지`+`하지 마`) **보강**일 뿐이다. 그래서 "부정 개수 홀짝"으로 극성을 계산하지 않는다(그러면 정상 금지가 허용으로 뒤집힌다). 취소는 **명시적 구문 목록**으로만 판정한다(위 표 3행).
- **표지 집합의 우선순위**: 어떤 표지가 `strong`과 `hedge`에 동시에 있으면(`avoid`) `strict=false`면 **hedge가 이긴다**(규칙을 만들지 않고 의심 카운트만), `strict=true`면 `strong ∪ hedge`를 모두 금지로 본다. 이 규칙은 어휘 파일과 정책 목록(`prohibition.ko_markers`·`en_markers`·`hedge_markers`)에 똑같이 적용한다.
- **인용·펜스 제외**: 원문의 코드펜스(백틱 3개로 시작·종료하는 블록) 안과 `"…"` 인용 안은 금지 규칙 추출에서 제외한다(예시·인용문은 규칙이 아니다).

#### 5.5.1 슬롯 경계 (V26 — `OPEN`/`DECISIONS` 모호성의 계약적 해소)

> 모델은 같은 항목을 두 슬롯에 나눌 수 있다. 판정기가 그 해석을 강요할 수 없으므로, **어느 슬롯에 있어도 통과하되 슬롯별 의미를 다음처럼 고정**한다. C012·C021·C014는 이 표를 전제로 한다.

| 슬롯 | 담는 것 | 담지 **않는** 것 | 판정에서의 취급 |
|---|---|---|---|
| `GOAL` | 이 세션의 목적·범위 | 진행 상태·결정 | C015는 원문 앞부분과의 근사 비교만 |
| `CONSTRAINTS` | 지켜야 하는 제약·금지·예산·마감 | 이미 내린 결정의 이유 | C012의 정위치. 여기 있으면 통과 |
| `PROGRESS` | 완료·진행 중인 일 | 앞으로 할 일 | C021 이월 계산에서 **제외**(끝난 일은 사라지는 것이 정상) |
| `DECISIONS` | 확정된 선택·버린 대안 | 아직 정하지 않은 것 | C021 이월 대상 |
| `OPEN` | 아직 정하지 않은 질문·미확인 | 확정된 결정 | C021 이월 대상, **C014는 `open_pending` WARN** |
| `NEXT` | 다음 행동(검증 가능하게) | 목표의 재진술 | C016·n-gram 면제(D8), 토큰 검사는 받음 |

- 같은 항목이 `DECISIONS`·`OPEN`에 **모두** 있으면 이월로 보고(이중 계수 금지: prev 항목 수는 슬롯별 고유 줄 수), 값이 다르면 C014 `open_pending`(WARN)이다.
- 이 표와 다른 분류를 **오류로 만들지 않는다**. 슬롯 위치가 틀리면 C012 `wrong_slot`(WARN)처럼 **낮은 심각도로만** 드러낸다.

#### 5.5.2 완곡·미탐 가시화 (`prohibition_suspected`)

- `prohibition.hedge_suspicion=true`면, 원문에서 **금지 규칙으로 추출되지 않았지만** `[hedge]` 표지가 있는 문장 수를 센다. 이 수는 `Report.prohibition_suspected`·`check --json`의 `prohibition_suspected`·`--explain`의 `prohibitions{suspected}`에 들어가고, **판정에는 영향을 주지 않는다**(finding이 아니다).
- 목적: C012의 미탐은 "금지가 사라졌는데 통과"이므로 가장 비싼 미탐이다(§0.9-2). 완곡 표현을 자동으로 금지로 올리면 오탐이 지배하므로(§15.1-4), **보이게만** 하고 캘리브레이션의 입력으로 쓴다(§15.3-2).
- `check`의 text 렌더는 이 수가 1 이상일 때 한 줄을 붙인다: `NOTE  완곡·이중부정 의심 문장 N건 (금지로 판정하지 않음, --explain)`.

### 5.6 토큰 우선순위 (D4의 정확한 순서)

```
1. url      https?://…
2. path     디렉터리 구분자 또는 알려진 확장자
3. command  백틱 안 / 줄 시작 $·> / terms.commands 첫 단어
4. id       #12 · ABC-123 · v1.2.3 · @handle · 7~40 hex(a-f 포함) · UUID
5. date     YYYY-MM-DD · YYYY/MM/DD · M월 D일 · M/D · D±N · HH:MM
6. money    ₩/$/원/만원/억원/USD/KRW …
7. number   남은 숫자
```

- **span 선점**: 앞 단계가 차지한 문자 구간은 뒤 단계가 보지 않는다. 구현은 한 번의 스캔에서 **가장 긴 매치 우선**(같은 시작 위치면 위 순서)으로 처리한다.
- `#12`은 앞 8자 안에 `PR`·`issue`·`#` 문맥이 있으면 `PR12`/`ISSUE12`, 없으면 number가 아니라 id `NUM12`로 둔다(숫자 소실과 이슈 소실을 섞지 않기 위해).

### 5.7 TECH_COMBO 24규칙 → 이 문서 매핑

| TECH_COMBO | 이 문서 | 처리 |
|---|---|---|
| 6슬롯 누락 / 슬롯당 0줄 / 중복 줄 | C001 / C002 / C004 | 그대로 |
| (신규) 슬롯 순서 | C003 | 추가 |
| 금액·숫자 소실 | C005 / C006 | **보호 구간** 개념 추가 |
| 날짜 소실 | C007 | 정규화·연도 추정 명시 |
| 경로·파일명 소실 | C008 | 그대로 |
| 명령 소실 / 식별자 소실 | C010 / C011 | WARN 고정 |
| (신규) URL 소실 | C009 | brief 요구 |
| 금지 규칙 소실 | C012 | 슬롯 위치 검사 추가 |
| 부정 표지 반전 | C013 | 그대로 |
| 슬롯 간 모순 | C014 | 쌍 상한 추가 |
| GOAL 불일치 | C015 | 근사임을 명시 |
| NEXT 검증 불가 | C016 | 목록화 |
| (신규) 인용 환각 | C017 | 추가 |
| 근거 없는 값 | C018 | 종류별 심각도 |
| 근거 없는 줄 | C019 | 비율 에스컬레이션 |
| 요약이 원문보다 김 / 압축률 98% 초과 | C020 | 하나로 통합(2 sub_code) |
| from-scratch | C021 | carry_ratio 정량화 |
| 연속 압축 3회 / 재주입 예산 | C022 | consecutive + window_full |
| (신규) 조기 압축 | C022 `premature` | 문서 버퍼 값 |
| (신규) 동일 요약 반복 | C023 | 루프의 실제 형태 |
| 원문 sha 불일치 | C024 | sub_code 6종으로 확장(체인 손상 포함) |
| 과거 압축에서 사라진 DECISIONS 재등장 | — | **넣지 않음**: 이전 요약 원문을 보관해야 하고(개인정보), 이득보다 비용이 크다. `history --terms`로 사람이 본다(§15.2) |
| 시간대 표기 불일치 | C007 `detail` | 날짜 정규화의 부산물로 기록만 |

### 5.8 규칙 확장·비활성 규약

- **규칙 추가는 코드 변경**이다(카탈로그). 새 C번호는 **C025부터** 붙이고, `CATALOG`의 개수 검사와 §5.3 표를 함께 고친다.
- **규칙 비활성화는 없다.** `severity.overrides`로 WARN/INFO로 낮출 수는 있지만 검사 자체를 끌 수는 없다(끄면 "무엇을 안 봤는지"가 사라진다). 정말 필요하면 `--set severity.overrides.C019=INFO`처럼 **낮춘다**.
- **정책 키 이름은 바꾸지 않는다.** 바꾸면 사용자 정책 파일이 조용히 무시된다. 새 키는 **추가만** 한다(이전 키는 계속 읽는다).

---

## 6. 추출기 (`extractor.py`)

> 이 모듈이 이 도구의 절반이다. 판정은 "무엇을 뽑았나"에 전부 의존하므로, 추출 규칙을 **문자 단위로** 고정한다. 정규식 전문은 부록 C.4.

### 6.1 정규화 파이프라인 (`normalize`)

```python
def normalize(text: str, *, keep_newlines: bool = True) -> str:
    """순서 고정. 이 순서를 바꾸면 해시가 바뀐다(계약).

    1. BOM(U+FEFF) 제거 — 선두·각 줄 선두
    2. CRLF/CR → LF
    3. NFC 정규화 (한글 자모 결합)
    4. 제로폭·bidi·제어 은닉 문자 제거: U+200B..U+200F, U+202A..U+202E, **U+2066..U+2069**(bidi isolate), U+2060..U+2064, U+FEFF, **C1(U+0080..U+009F: U+009B CSI·U+009D OSC 포함)** — V13
    5. 제어문자(C0, U+007F) → U+FFFD (탭은 공백 1개로)
    6. 전각→반각은 **숫자·영문만** (NFKC 전체 적용 금지: ①과 ①의 구분 보존)
    7. 연속 공백 → 1개, 줄 끝 공백 제거 (keep_newlines면 줄 구조 유지)
    """
```

- `normalized`(줄 비교용)는 `normalize(text).casefold()` 후 **구두점 접기**(`.,;:!?"'()[]{}<>` 제거, 하이픈·슬래시·@·#·_·% 유지). **숫자는 보존**한다.
- 해시(`text_sha256`)는 `normalize()` 결과의 UTF-8 바이트 SHA-256이다. 같은 문장이 CRLF/BOM/NFC 차이로 다른 id를 갖지 않게 한다.
- **전각 숫자**(`１２３`)는 반각으로 바꾼다 — 그러지 않으면 `１,２３０,０００`이 금액으로 인식되지 않아 거짓 소실이 난다.

### 6.2 슬롯 파서 (`parse_slots`)

```python
def parse_slots(text: str, policy: SlotsPolicy, *, fmt: str = "text"
                ) -> tuple[tuple[SlotBlock, ...], tuple[str, ...]]:
    """반환: (슬롯 블록 6개(없는 슬롯은 lines=()), 파싱 경고).

    Raises: InputError(CG-V002) — 슬롯 헤더를 하나도 찾지 못했고 preamble만 있는 경우.
            InputError(CG-V003) — fmt='json-slots'인데 JSON이 아니다.
    """
```

**텍스트 형식 문법(고정)**

1. **헤더 줄**은 다음 정규식 전체 일치(대소문자 무시)여야 한다:

```
^\s{0,3}(?:#{1,6}\s*)?(?:\*\*)?\s*\[?\s*(?P<slot>GOAL|목표|CONSTRAINTS?|제약(?:\s*조건)?|PROGRESS|진행(?:\s*상황)?|DECISIONS?|결정(?:\s*사항)?|OPEN(?:\s*QUESTIONS?)?|열린\s*질문|미해결|NEXT|다음(?:\s*단계)?)\s*\]?\s*(?:\*\*)?\s*:?\s*$
```

2. 별칭 → 슬롯 매핑은 `SLOT_ALIASES` 표(정본):

| 슬롯 | 허용 표기 |
|---|---|
| `GOAL` | `GOAL`, `목표` |
| `CONSTRAINTS` | `CONSTRAINTS`, `CONSTRAINT`, `제약`, `제약조건`, `제약 조건` |
| `PROGRESS` | `PROGRESS`, `진행`, `진행상황`, `진행 상황` |
| `DECISIONS` | `DECISIONS`, `DECISION`, `결정`, `결정사항`, `결정 사항` |
| `OPEN` | `OPEN`, `OPEN QUESTIONS`, `열린 질문`, `미해결` |
| `NEXT` | `NEXT`, `다음`, `다음단계`, `다음 단계` |

3. `[COMPACTION]`·`[COMPACTION v1]`·`## 압축 요약` 같은 **프리앰블 줄**은 헤더가 아니며 무시한다(`preamble_lines` 카운트).
4. 항목 줄 = 선행 불릿(`-`·`*`·`•`·`·`·`1.`·`1)`·`(1)`)을 **한 번만** 제거한 뒤 공백 정리한 것. 빈 줄은 항목이 아니다.
5. **코드펜스**(백틱 3개로 시작하는 줄) 안의 줄은 헤더로 인식하지 않는다. 펜스 안의 텍스트는 **항목으로는 유지**한다(명령이 거기 있다). 펜스는 `C012`·`C013` 추출에서 제외한다.
6. 같은 슬롯 헤더가 **두 번** 나오면 두 번째 이후 줄을 **첫 블록에 이어 붙이고** 경고 `duplicate_header`를 남긴다(C004로는 만들지 않는다 — 헤더 중복은 내용 중복이 아니다).
7. 헤더 **앞**에 나온 항목 줄은 어느 슬롯에도 속하지 않는다 → 경고 `orphan_lines:N`. 6슬롯 판정에는 쓰지 않는다.
8. 슬롯당 줄이 `max_lines_per_slot`를 넘으면 앞에서부터 유지하고 나머지는 `slot_truncated` + `C004(overflow)`.
9. 줄이 `max_line_chars`를 넘으면 **그 줄을 그 길이에서 자르고** `long_line:N` 경고. 자른 줄도 항목으로 유지한다(정규식 폭주 방어, §10.5).

**JSON 슬롯 형식**(`--input-format json-slots`)

- 입력: `{"GOAL": "…" | ["…"], "CONSTRAINTS": […], …}`. 키는 별칭 허용. 값은 문자열 또는 문자열 배열(중첩 금지).
- 모르는 키는 경고 `unknown_slot_key:NAME`(오류 아님). 알려진 키가 0개면 `CG-V002`.
- 숫자·불리언 값은 `CG-V003`(슬롯 내용은 텍스트다).
- `line_no`는 **그 슬롯 안의 배열 인덱스+1**로 부여하고(6슬롯이 모두 1부터 시작한다), `--explain`에서 `json` 표시를 남긴다. 이 때문에 `compaction_slots`의 PK는 `(run_id, slot, line_no)`이다(V01) — 텍스트 형식의 물리 줄 번호와 **의미가 다르다**는 것을 `source_ref`(`#<SLOT>:<line_no>`)가 흡수한다.

### 6.3 토큰 추출 7종 (`extract_terms`)

```python
def extract_terms(text: str, policy: TermsPolicy, *, limits: LimitsPolicy,
                  reference_year: int | None = None, protect: ProtectSpec | None = None
                  ) -> TermIndex:
    """한 번의 스캔으로 7종을 **겹침 없이** 뽑는다(§5.6 우선순위).

    - text는 **이미 normalize된** 문자열이다(호출자가 보장).
    - protect: --protect-term/--protect-regex 결과(보호 구간 계산).
    """
```

| 종류 | 정규화 값(`value`) | 예 | 오탐 가드 |
|---|---|---|---|
| `money` | `"<CUR>:<정수 또는 소수>"` | `₩1,230,000`→`KRW:1230000`, `123만원`→`KRW:1230000`, `$4.50`→`USD:4.5` | 통화 없는 숫자는 money 아님. `약`/`~`/`이상`/`이하`는 `raw`에만 |
| `number` | `"<숫자>"` (선행 0 제거, `,` 제거) | `85%`→`85`, `0.962`→`0.962`, `3회`→`3` | 목록번호 제거 후. 퍼센트는 숫자만(단위 정보 손실은 허용) |
| `date` | `"YYYY-MM-DD"` / `"YYYY-MM-DDTHH:MM"` / `"T HH:MM"` / `"D±N@YYYY-MM-DD"` | `12/11`→`2026-12-11`, `12월 11일`→`2026-12-11`, `2026-12-15 23:59`→`2026-12-15T23:59`, `23:59`(날짜 없음)→`T23:59` | 유효 월·일만. 연도 추정 사실을 `raw`에 남김 |
| `path` | `"path:<posix>"` | `repos\a\b.py`→`path:repos/a/b.py` | 확장자·구분자 필요. 소수·URL 제외 |
| `url` | `"url:<정규화URL>"` | `https://Example.com:443/a?b=1#x`→`url:https://example.com/a?b=1` | 스킴 필수 |
| `command` | `"cmd:<정규화 명령>"` | `` `pytest -q` ``→`cmd:pytest -q` | `terms.commands` 첫 단어·백틱·`$` 줄만 |
| `id` | `"id:<종류><값>"` | `#12`→`id:PR12`, `ABC-123`→`id:ABC-123`, `v1.2.3`→`id:v1.2.3` | 64 hex(salts) 제외. 순수 숫자 제외 |

- **날짜+시간 결합 규칙(V18)**: 같은 줄에서 **날짜 토큰 바로 뒤(사이에 공백 외 다른 토큰 없음)에 시각**이 오면 하나의 `YYYY-MM-DDTHH:MM`으로 만들고, 날짜 없는 시각은 `T23:59`으로 lone token을 만든다. 이 규칙이 없으면 원문 `12/15 23:59`(결합 1개)와 요약 `2026-12-15 23:59`가 같아도, `23:59`만 남은 요약이 "보존"으로 보이는 식의 거짓이 생긴다. 테스트 `T-TERM-25`·`T-TERM-26`.
- **금액 단위 배수**: `천`×1,000 · `만`×10,000 · `억`×100,000,000 · `조`×1,000,000,000,000. 복합(`1억 2,300만`)은 **두 토큰으로 나누어** 뽑고 그 사실을 `raw`에 남긴다(합성하지 않는다 — 합성 오류가 거짓 소실을 만든다). 이 선택의 대가는 C005의 알려진 한계다(§5.4 C005 오탐 방어 ④).
- **날짜 범위**(`12/11~12/13`, `12/11 - 12/13`)는 **두 토큰**으로 뽑는다. 범위 자체를 하나의 값으로 만들지 않는다(한쪽만 사라져도 잡기 위해).
- **`protect` 판정**: 토큰의 `first_offset`이 ① 원문 끝 구간 ② 임계 패턴 ± 창 ③ `--protect-term`(정규화 값 완전 일치) ④ `--protect-regex`(줄 단위 검색) ⑤ **원문 앞 `protect_head_chars` 구간** ⑥ **금지 규칙 문장 구간**(`protect_prohibition`) 중 하나에 걸리면 `protected=True`. 보호는 `loss.protect_kinds`에 든 종류에만 적용한다.
- **상한**: 종류별 `max_terms_per_kind`를 넘으면 **앞에서부터**(문서 순서) 유지하고 `TermIndex.truncated`에 종류를 남긴다.
- **`occurrences`**: 같은 정규화 값이 여러 번 나오면 센다(첫 `raw` 유지). 소실 판정은 값 단위다(3번 중 1번만 남아도 "있음").

### 6.4 금지 규칙 추출 (`extract_prohibitions`)

```python
def extract_prohibitions(text: str, policy: ProhibitionPolicy, *,
                         limits: LimitsPolicy) -> tuple[Prohibition, ...]:
    """원문에서 부정 극성 문장만 뽑는다. 최대 200건.

    - 1) 코드펜스 구간·인용 구간을 **마스킹**한 사본에서 문장을 자른다.
    - 2) 문장 분리: [.!?。？！\n] (따옴표·괄호 안 제외는 과하다 — 마스킹으로 대신한다)
    - 3) 문장 길이 400자 상한(초과분은 잘라서 검사).
    - 4) 표지 매칭 → core 토큰(내용어, 최대 8개, 최소 2개) → Prohibition
    - 5) 같은 core(Jaccard >= same_rule_jaccard)는 **하나로 합친다**(첫 줄 유지).
    """

def sentence_split(text: str) -> list[tuple[int, str]]:
    """(시작 오프셋, 문장). 개행도 문장 경계다(불릿 목록이 한 문장으로 붙지 않게)."""

def core_tokens(text: str, stopwords: frozenset[str], *, max_tokens: int = 8) -> tuple[str, ...]:
    """내용어(한글 2자+·영문 3자+·숫자·경로/식별자)를 순서대로, 중복 제거, 최대 max_tokens."""
```

- **core에 들어가는 것**: 명사·동사 어간·경로·식별자·플래그. **빠지는 것**: 조사(`은/는/이/가/을/를/에/로/와/과/도/만`), 표지 자체(`금지`·`하지`·`마`·`never`·`do`·`not`), 불용어(부록 C.3).
- **`하지 마`의 `마`는 표지**이지 core가 아니다. core가 표지뿐이면 규칙을 만들지 않는다.
- **`require_constraint_slot`**는 C012 판정에서만 쓴다(추출은 슬롯을 모른다 — 원문에는 슬롯이 없다).
- **완곡·이중부정 카운터는 추출 결과가 아니다**: `extract_prohibitions`는 규칙만 돌려주고, `count_hedge_suspects`(§7.10)가 `[hedge]` 표지가 있는데 규칙이 되지 않은 문장을 따로 센다(판정 없음, `prohibition_suspected`).

### 6.5 n-gram·어절·식별자 지문 (한국어 근거 — V27)

```python
def build_ngrams(text: str, n: int = 5, *, stopwords: frozenset[str] | None = None,
                 max_chars: int = 2_097_152) -> NgramIndex:
    """근거 지문 3종을 만든다(§3.2 NgramIndex).

    - chars: 내용 문자(한글·영숫자·_-.)를 이어 붙인 문자열의 문자 n-gram(기본 5).
    - kgrams: 한글 음절만 남긴 문자열의 **음절 2-gram**. 비한글은 경계(연결하지 않는다).
      한국어 어절은 2~4음절이라 5-gram이 거의 생기지 않는다. 음절 2-gram은
      "배포 전 테스트" ↔ "배포 전에 테스트" 같은 조사 변화를 흡수한다.
    - words: normalize → 소문자 → 구두점 분리 → 불용어 제거 → 조사 접미 제거
      (은/는/이/가/을/를/에/에서/로/으로/와/과/도/만/의) → 길이 2+(CJK)/3+(ASCII) 어절 집합.
      형태소 분석 없이 결정론적이다.
    - 상한: 앞 `max_chars`(정책 `limits.max_ngram_chars`, 기본 2MiB)만 본다. 초과는
      `ngram_truncated` 경고(판정은 계속).
    - 메모리: 2MiB → 문자 gram ≈ 2M int(개당 32~64B) → §10.6 목표 200MB 안. 4MiB 전체를 넣으면
      set 오버헤드만 130~240MB가 되어 목표를 넘는다.
    """

def line_coverage(line_norm: str, source: NgramIndex, *, n: int = 5) -> float:
    """|line grams ∩ source grams| / |line grams|. line에 내용 문자가 n개 미만이면 -1.0(검사 제외)."""

def word_coverage(line_norm: str, source: NgramIndex,
                  stopwords: frozenset[str]) -> float:
    """|line words ∩ source words| / |line words|. 어절이 2개 미만이면 -1.0."""

def korean_coverage(line_norm: str, source: NgramIndex) -> float:
    """음절 2-gram 겹침. 한글 음절이 2개 미만이면 -1.0."""

def content_token_count(line_norm: str, stopwords: frozenset[str]) -> int:
    """내용 토큰 수(불용어·조사 제거 후). C019 분모·짧은 줄 판정에 쓴다."""

def identifiers(text: str) -> frozenset[str]:
    """소문자 식별자: 파일 stem, --flag, vX.Y.Z, 백틱 안 첫 단어, 대문자 약어(2~10자)."""
```

- **gram 해시**: `hash(gram) & 0xFFFFFFFFFFFFFFFF`은 프로세스마다 달라진다(PYTHONHASHSEED). 그래서 **`zlib.crc32` 대신 `hashlib.blake2b(digest_size=8)`** 를 쓴다 — 결정성이 계약이다(같은 입력 → 같은 커버리지). `kgrams`도 같은 방식.
- `identifiers`도 같은 이유로 **정렬된 frozenset**으로 만들고, 출력은 정렬한다.
- **근거는 max(V27)**: `best_coverage`는 `ngram_kinds`에 든 지문 중 **가장 높은 겹침**과 그 종류를 돌려준다. 판정은 종류별 임계(`min_ngram_coverage` 0.34 · `min_syllable_coverage` 0.50 · `min_word_coverage` 0.55)를 **각각** 넘는지 본다 — 하나만 넘으면 NGRAM 근거다. 한국어 요약에서 C019 오탐이 줄고, `evidence_kinds`가 어느 지문이 근거를 만들었는지 남겨 캘리브레이션(§15.3)의 입력이 된다.
- **불용어는 어절에서만 제거**한다. 문자·음절 지문에서는 제거하지 않는다(경계가 없다).

### 6.6 토큰 근사 (`estimate_tokens`)

```python
def estimate_tokens(text: str, policy: TokensPolicy) -> int:
    """ascii/4 + nonascii/1.5 의 올림. **근사**이며 is_estimate=1로 표시된다.

    - 개행은 ascii로 센다.
    - 결과가 0이면 1(0 나누기 방지).
    """


def resolve_tokens(measured: int | None, text: str, policy: TokensPolicy
                   ) -> tuple[int, bool]:
    """(값, is_estimate). measured가 오면 그 값을 쓰고 False."""
```

- 근사 오차를 문서에 쓴다(±40%): 짧은 한글 문장은 과대, 긴 영문 코드는 과소 추정 경향. `--tokens-before/--tokens-after`가 정확한 값을 제공하는 유일한 길이다.
- **비율 계산**: `ratio = after / before` (`before == 0`이면 `None`).

### 6.7 finding id·중복 제거

```python
def make_finding_id(code: str, sub_code: str, slot: Slot | None, line_no: int | None,
                    term: Term | TermRef | None) -> str:
    """sha256("|".join([code, sub_code, slot or "-", str(line_no or 0),
                        term.kind.value if term else "-",
                        term.value if term else "-"]))[:16]

    - 런 **안에서만** 유일하면 된다(PK는 (run_id, finding_id)).
    - 같은 코드·같은 줄·다른 토큰은 다른 id(토큰 소실이 여러 건일 때 합쳐지지 않게).
    """
```

- `verifier`는 finding을 **dict[finding_id] → Finding**으로 모은다. 같은 id가 두 번 나오면 `detail`이 긴 쪽을 유지하고 `occurrences`를 합친다(합계는 `detail`에 `×N`).

### 6.8 파일 읽기·경로 봉인

```python
@dataclass(frozen=True, slots=True)
class SourceMeta:
    path: str                  # root 기준 posix 상대경로(불가능하면 basename)
    abs_path: Path             # 원장에 저장하지 않는다(메모리에서만)
    sha256: str
    chars: int                 # 정규화 후 문자 수
    bytes_read: int
    truncated: bool
    encoding: str              # 'utf-8' | 'utf-8-sig' | 'cp949'
    warnings: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class ReadResult:
    text: str                  # normalize 적용 후
    meta: SourceMeta

def resolve_input(path: Path, *, root: Path, must_exist: bool = True,
                  kind: str = "source") -> Path:
    """`~` 확장 → 절대화 → 존재·정규파일 검사 → realpath 계산.

    Raises: StoreError(CG-S001) 없음·디렉터리·장치/FIFO·읽기 불가
            StoreError(CG-S002) 경로 봉인 위반(--seal 위반 시)
    """

def read_text_limited(path: Path, *, max_bytes: int, allow_cp949: bool = False,
                      encoding: str | None = None) -> ReadResult:
    """상한까지만 읽는다(상한+1 바이트를 읽어 초과를 판정).

    - 0바이트 → InputError(CG-V001)
    - utf-8-sig → utf-8 → (allow_cp949) cp949 순서. 실패는 StoreError(CG-S003).
    - sha256은 **원시 바이트**로 계산(디코딩·정규화 전). truncate되어도 읽은 바이트 기준이며
      `truncated=True`로 표시한다(잘린 파일의 해시는 "그 앞부분의 해시"다).
    """

def compile_safe(pattern: str, *, max_chars: int) -> re.Pattern[str]:
    """사용자 정규식 안전 검사: 길이 → 컴파일 → 중첩 수량자 검사(ReDoS 휴리스틱).

    거부: `(...)+` 안에 `+`/`*`/`{n,}`가 있는 형태, `(.+)+`, `(a|a)*`,
          백트래킹 폭발 형태(간단한 상태 검사로 판정; 오탐은 허용하고 안전한 쪽으로 거부).
    Raises: StoreError(CG-S006)
    """

def apply_protect_regex(pattern: re.Pattern[str], text: str, *, budget_ms: int
                        ) -> tuple[tuple[int, int], ...]:
    """**줄 단위**로 적용하고 줄마다 시각을 확인한다. 예산 초과 → StoreError(CG-S006).

    Python의 re에는 타임아웃이 없다. 그래서 ① 줄 길이 상한(max_line_chars) ② 줄 사이 예산
    확인이 유일한 방어다(§10.5).
    """
```

- **경로 봉인 규칙(정확히)**:
  1. `--source`/`--summary`/`--prev`는 **사용자가 준 경로**이므로 `root` 밖도 허용한다. 대신 `realpath`가 원본과 다르면 경고 `symlink_resolved`를 남긴다(링크를 따라간 사실을 숨기지 않는다).
  2. `--out`/`--db`는 **쓰기 경로**이므로 다르다: 부모 디렉터리가 심볼릭 링크/reparse point면 `CG-S005`로 거부한다(쓰기가 의도하지 않은 곳으로 가는 것을 막는다).
  3. `--seal`(기본 off)을 주면 source/summary도 `root` 안으로 제한한다(CI용).
  4. 어떤 경로도 **디렉터리·장치·FIFO**면 거부한다(무한 읽기·블록 방지).
  5. Windows 경로: `\\?\` 접두, UNC(`\\server\share`), 드라이브 상대(`C:foo`)는 정규화 후에도 **거부**한다(`CG-S002`).

### 6.9 `extractor.py` 시그니처 요약 (입출력·예외)

| 함수 | 입력 | 출력 | 예외 |
|---|---|---|---|
| `normalize(text, *, keep_newlines=True)` | str | str(정규화) | — |
| `normalized_key(text)` | str | str(비교용: casefold+구두점 접기) | — |
| `parse_slots(text, policy, *, fmt="text")` | str, `SlotsPolicy` | `(tuple[SlotBlock, ...], tuple[str, ...])` | `CG-V002`, `CG-V003` |
| `slot_alias(name)` | str | `Slot \| None` | — |
| `strip_bullet(line)` | str | str | — |
| `extract_terms(text, policy, *, limits, reference_year=None, protect=None)` | str, `TermsPolicy`, `LimitsPolicy` | `TermIndex` | — |
| `parse_money(raw)` | str | `(currency, Decimal-like float, multiplier)` | `ValueError` → 호출자가 무시 |
| `canonical_date(y, m, d, *, ref_year)` | int,int,int,int | `str` | `ValueError`(유효성) |
| `extract_prohibitions(text, policy, *, limits)` | str, `ProhibitionPolicy`, `LimitsPolicy` | `tuple[Prohibition, ...]` | — |
| `sentence_split(text)` | str | `list[tuple[int, str]]` | — |
| `core_tokens(text, stopwords, *, max_tokens=8)` | str, frozenset | `tuple[str, ...]` | — |
| `build_ngrams(text, n=5, *, stopwords=None, max_chars=…)` | str | `NgramIndex` | — |
| `line_coverage(line_norm, source, *, n=5)` | str, `NgramIndex` | float(-1.0=제외) | — |
| `word_coverage(line_norm, source, stopwords)` | str, `NgramIndex`, frozenset | float(-1.0=제외) | — |
| `korean_coverage(line_norm, source)` | str, `NgramIndex` | float(-1.0=제외) | — |
| `content_token_count(line_norm, stopwords)` | str, frozenset | int | — |
| `identifiers(text)` | str | `frozenset[str]` | — |
| `estimate_tokens(text, policy)` | str, `TokensPolicy` | int | — |
| `resolve_tokens(measured, text, policy)` | int\|None, str | `(int, bool)` | — |
| `make_finding_id(code, sub_code, slot, line_no, term)` | … | str(16 hex) | — |
| `load_stopwords()`, `load_vocabulary()` | — | frozenset, `Vocabulary`(strong/hedge/dbl/pos 4쌍) | `CG-S001`(파일 누락) |
| `resolve_input(path, *, root, must_exist=True, kind="source")` | Path | Path | `CG-S001`, `CG-S002` |
| `read_text_limited(path, *, max_bytes, allow_cp949=False, encoding=None)` | Path | `ReadResult` | `CG-V001`, `CG-S003` |
| `compile_safe(pattern, *, max_chars)` | str | `re.Pattern` | `CG-S006` |
| `apply_protect_regex(pattern, text, *, budget_ms)` | `re.Pattern`, str | `tuple[tuple[int,int], ...]` | `CG-S006` |
| `is_reparse(path)` | Path | bool | — |
| `sanitize_preview(text, *, max_chars, mask)` | str | str | — |

> `Vocabulary` = frozen dataclass: `strong_ko`·`strong_en`·`hedge_ko`·`hedge_en`·`dbl_ko`·`dbl_en`·`pos_ko`·`pos_en` (각 `frozenset[str]`). `load_vocabulary()`는 파일을 섹션별로 읽고, 정책의 `prohibition.*_markers`·`hedge_markers`·`double_negation`이 오면 그 목록으로 **대체**한다(§5.5).
>
> `sanitize_preview`가 `extractor.py`에 있는 이유: 입력·출력 양쪽에서 쓰이고, "텍스트를 다루는 규칙"을 한 곳에 모으기 위해서다. `cli.py`는 그것을 부르기만 한다.

### 6.10 자원 상한 (요약)

| 자원 | 기본 | 절대 상한 | 초과 시 |
|---|---|---|---|
| 원문 바이트 | 4 MiB | 64 MiB | 앞부분만 읽고 `source_truncated` |
| 요약 바이트 | 512 KiB | 8 MiB | 앞부분만 읽고 `summary_truncated` |
| 줄 길이 | 4,000자 | 65,536자 | 자르고 `long_line` |
| 요약 줄 수 | 2,000 | 20,000 | 자르고 `lines_truncated` |
| 슬롯당 줄 | 40 | 500 | `C004 overflow` |
| 종류별 토큰 | 5,000 | 50,000 | `terms_truncated:<kind>` |
| 금지 규칙 | `limits.max_prohibitions` 200 | 2,000 | 앞 200개만 |
| 금지 규칙 문장 | `limits.max_prohibition_sentence_chars` 400 | 2,000 | 자르고 검사 |
| n-gram 입력 | `limits.max_ngram_chars` 2 MiB | 8 MiB | 앞부분만, `ngram_truncated` |
| 유사도 비교(prev) | `limits.max_similarity_chars` 20,000 | 200,000 | 앞부분만, `similar_truncated` |
| finding | 500 | 10,000 | 심각도 순으로 자르고 `truncated_blocks` |
| 사용자 정규식 | 200자·2,000ms | 2,000자·60,000ms | `CG-S006` |
| 충돌 쌍(C014) | 10,000 | (고정) | `pairs_truncated` |
| 요약 유사도(difflib) | 20,000자 | (고정) | 앞 20,000자만 비교(`similar_truncated`) |

---

## 7. 검증기 (`verifier.py`)

### 7.1 줄 단위 근거 (`evidence_of` — 정확한 순서)

```python
def evidence_of(line: SummaryLine, source_norm: str, source: NgramIndex,
                src_terms: TermIndex, policy: EvidencePolicy,
                stopwords: frozenset[str]) -> tuple[Evidence, str | None, float, str]:
    """반환: (근거 종류, 참조 문자열, 커버리지, 커버리지 종류 "char"|"syll"|"word"|"-").

    0) 내용 토큰 수 = content_token_count(line.normalized, stopwords).
       `min_content_tokens`(3) 미만이면 **2·3단계를 건너뛰고** 4단계 또는 (NONE, None, -1.0, "-").
    1) 인용: line.quotes 중 len(normalize(q)) >= min_quote_chars 이고
             normalize(q) in source_norm  →  (QUOTED, "source@quote", 1.0, "-")
       (부분 일치한 인용이 하나라도 있으면 QUOTED. 없는 인용은 C017로 따로 finding.)
    2) n-gram(3지수): cov, kind = source.best_coverage(line.normalized, policy) —
       지문별 임계(char 0.34 / syll 0.50 / word 0.55)를 넘는 것이 있으면
            → (NGRAM, f"source@{kind}", cov, kind)
    3) 토큰: matched = [t for t in line.terms if src_terms.has(t.kind, t.value)]
       len(matched) >= 1 and (cov >= policy.term_min_coverage or
                              source.matched_identifiers(line.normalized) >= policy.min_identifiers)
            → (TERM, "source@term:<kind>:<value>", cov, kind)
    4) 면제: line.slot in slots_exempt_ngram → (EXEMPT, None, cov, kind)
    5) 그 외 → (NONE, None, cov, kind)

    - `min_identifiers`는 정책 값이다(V19): 2면 "서로 다른 식별자 2개"가 맞아야 토큰 근거다.
    - 한국어 문장은 2단계에서 `syll`·`word`가 만드는 경우가 많다(V27). 어느 지문이 만들었는지
      `evidence_kinds`에 세어 캘리브레이션에 쓴다.
    """
```

- **QUOTED가 1순위**인 이유: 인용은 "원문 그대로"를 약속하는 표기다. 그게 없으면 **환각 인용**이고, 있으면 나머지 문장이 바꿔쓰기여도 근거는 있다.
- **TERM이 NGRAM보다 뒤**인 이유: 토큰 하나(`12/11`)만 맞고 나머지가 새로운 문장이면 근거가 아니다. 그래서 `term_min_coverage`(0.15)라는 **낮은 하한**을 둔다.
- **NGRAM은 3지수 중 max**다(V27). `min_ngram_coverage`를 낮추는 대신 지수를 늘렸다 — 임계 하나를 내리면 영문·코드 요약에서 오탐이 늘고, 지수를 늘리면 한국어만 정확해진다.
- `evidence_mix`는 줄 수를 근거 종류별로, `evidence_kinds`는 NGRAM 근거를 만든 지수별로 센다.

### 7.2 소실 (`check_loss`)

```python
def diff_terms(source: TermIndex, summary: TermIndex, kinds: Sequence[TermKind]
               ) -> tuple[dict[str, tuple[Term, ...]], dict[str, tuple[Term, ...]]]:
    """반환: (lost_by_kind, added_by_kind) — 정규화 값 기준.
    lost  = source 값 - summary 값
    added = summary 값 - source 값
    """

def check_loss(source: TermIndex, summary: TermIndex, policy: LossPolicy,
               kinds: Sequence[TermKind]) -> tuple[list[Finding], list[TermRef], dict[str, int]]:
    """(보호 소실 finding, 보호 소실 목록, 비보호 소실 카운트).

    for kind in kinds:
        lost = diff_terms(...)[kind]
        protected = [t for t in lost if t.protected and kind in policy.protect_kinds]
        unprotected = [t for t in lost if t not in protected]
        # 7.2.1 보호 소실: 종류별 규칙(C005/C006/C007/C008) → BLOCK
        for t in protected[:max_block_terms]: → Finding(code=KIND_RULE[kind], severity=BLOCK,
                                                        sub_code="protected", term=t)
        # 7.2.2 비보호 소실: 비율 초과 시 WARN 1건(종류별)
        denom = max(1, len(source_kind) - len(protected_source))
        if len(unprotected)/denom > warn_lost_ratio[kind]: → Finding(severity=WARN, sub_code="ratio")
    """
```

| 종류 | 규칙 | 보호 시 | 비보호 시 |
|---|---|---|---|
| money | C005 | BLOCK | 비율 > 0.25 → WARN |
| number | C006 | BLOCK | 비율 > 0.50 → WARN |
| date | C007 | BLOCK | 비율 > 0.25 → WARN |
| path | C008 | BLOCK | 비율 > 0.25 → WARN |
| url | C009 | (보호 안 함) | 비율 > 0.50 → WARN |
| command | C010 | (보호 안 함) | 비율 > 0.50 → WARN |
| id | C011 | (보호 안 함) | 비율 > 0.50 → WARN |

- **분모**는 "보호되지 않은 원문 토큰 수"다. 보호 토큰이 분모에 섞이면 보호 실패가 비율 경고로 숨는다.
- **WARN은 종류별 1건**으로 묶고 `detail`에 상위 5개 값을 나열한다(값은 원문의 일부이지만 사용자가 자기 세션 값이라 민감도가 낮다 — 미리보기 마스킹은 적용).
- `--no-loss` 같은 플래그는 없다. 손실 검사를 끄려면 심각도를 `INFO`로 낮춘다(그 사실이 `policy_sha256`에 남는다).

### 7.3 금지 규칙 (`check_prohibitions`)

```python
def match_prohibition(rule: Prohibition, lines: Sequence[SummaryLine],
                      policy: ProhibitionPolicy) -> tuple[SummaryLine | None, float]:
    """요약 줄 중 core Jaccard가 가장 높은 줄과 그 값. 없으면 (None, 0.0)."""

def polarity_of(text: str, core: Sequence[str], policy: ProhibitionPolicy) -> tuple[Polarity, str | None]:
    """core 토큰들이 window 안에 모인 구간에서 표지를 찾는다. 순서 고정(V15):

    1) `policy.double_negation` 구문이 창 안에 있음 → (POS, 그 구문)   # 취소 = 허용
    2) 부정 표지 있음 → (NEG, 표지)
    3) 허용 표지 있음 → (POS, 표지)
    4) 없음 → (UNKNOWN, None)

    - 1)이 2)보다 앞인 이유: `하지 않는 게 아니라`에는 `하지 않`이 들어 있어 2)만 보면 금지로 읽힌다.
      그것이 가장 비싼 오판(금지를 허용으로 or 허용을 금지로)이다.
    - 2)와 3)이 동시에 있으면 **부정 우선**(보수적: 금지로 읽는다).
    - 어절 단위 어미 변화까지 일반화하지 않는다 — 미탐을 감수하고 오탐을 줄인다(§15.1-4).
    """

def check_prohibitions(source_rules: Sequence[Prohibition], summary_lines: Sequence[SummaryLine],
                       constraints: SlotBlock, policy: ProhibitionPolicy
                       ) -> tuple[list[Finding], list[Flip]]: ...
```

- **C012 경로**: ① `CONSTRAINTS`에서 매칭 → 통과 ② 다른 슬롯에서 매칭 → WARN `wrong_slot` ③ 어디에도 없음 → BLOCK `absent`.
- **C013 경로**: ②·①에서 찾은 줄의 극성이 `POS` → BLOCK `flip`(+ `Flip` 레코드). `UNKNOWN`이면 finding 없음(증거 부족으로 처벌하지 않는다).
- **원문 규칙이 2개 이상인데 요약이 1줄로 합친 경우**: 각 규칙이 같은 줄에 매칭되면 둘 다 통과(합치는 것은 정당한 압축이다).
- `Flip.to_dict()`에는 **원문 문장을 넣지 않는다**(`rule.line_no`와 `core`만). 요약 줄은 미리보기로만.

### 7.4 슬롯 간 모순 (`check_conflicts`)

```python
def check_conflicts(blocks: Sequence[SlotBlock], policy: Policy) -> tuple[Finding, ...]:
    """역색인으로 후보 쌍을 만들고 (슬롯 다름, 공유 내용토큰 >= 2, 같은 kind 다른 값) → BLOCK.

    - 내용 토큰: core_tokens(line.text, stopwords, max_tokens=8)
    - 후보 상한: limits.max_pairs=10,000 (초과 시 pairs_truncated)
    - 한 줄에 같은 kind 값이 2개 이상이면(범위) 그 줄은 후보에서 제외(오탐 방지)
    - 같은 (kind, value) 쌍은 무시
    """
```

- **왜 다른 슬롯만인가**: 한 슬롯 안의 다른 값은 "단계별 계획"인 경우가 많다. 슬롯이 다르면 "제약 vs 계획" 처럼 **서로 다른 주장**이다.
- `detail`에는 두 값과 줄 번호만 넣고 문장은 넣지 않는다.

### 7.5 병합·from-scratch (`check_merge`)

```python
def items_of(block: SlotBlock) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(text_sha256, core_tokens) 목록."""

def item_matches(a_core: Sequence[str], b_line: SummaryLine, threshold: float) -> bool:
    """Jaccard(a_core, core_tokens(b_line)) >= threshold."""

def check_merge(prev_blocks: Sequence[SlotBlock] | None, blocks: Sequence[SlotBlock],
                policy: MergePolicy) -> tuple[list[Finding], float | None]:
    """prev 항목(DECISIONS + OPEN + CONSTRAINTS)의 이월률.

    - prev가 None → ((), None)  # 검사 안 함
    - prev 총 항목 < min_prev_items → (WARN low_carry 가능하지만 BLOCK 불가)
    - carry <= block_carry_ratio and prev_total >= min_prev_items → BLOCK zero_carry
    - carry < min_carry_ratio → WARN low_carry
    """
```

- **prev 텍스트 확보 순서(정확)**: ① `--prev` 파일 → ② 원장 `(session, seq-1)`의 `compaction_slots`에서 줄을 이어 붙여 재구성(`text_stored=1`인 슬롯만) → ③ 둘 다 없으면 C021·C023(similar)를 **건너뛰고** `prev_unavailable` 경고(`carry_ratio=null`). **모르는 것을 위반으로 판정하지 않는다.**
- **부분 prev(V24)**: 텍스트가 `store_text_slots`(기본 CONSTRAINTS·DECISIONS·OPEN)에만 저장되므로, 원장에서 재구성한 prev는 **그 세 슬롯만** 가진다. C021은 그 세 슬롯만 보므로 영향이 없고, C023(similar)는 `similar_scope="stored_slots"`로 **같은 세 슬롯끼리** 비교한다(그 사실을 `detail`에 넣는다). 부분 prev를 전체 요약과 비교하면 비율이 인위적으로 낮아져 유사 루프를 놓진다. `--prev` 파일이 있으면 전슬롯 비교(`similar_scope="full"`)다.
- **매칭은 같은 슬롯 우선, 그 다음 전체**다. `DECISIONS` 항목이 `OPEN`으로 옮겨간 것은 이월로 본다(슬롯 이동은 압축의 정상 행동).
- **`CONSTRAINTS`를 포함하는 이유**: 금지 규칙은 C012가 따로 보지만, 병합 판정에서도 "이전 제약을 통째로 버린 새 요약"을 잡아야 한다(중복 finding은 id가 달라 둘 다 남는다 — 서로 다른 사실이다).
- **`PROGRESS` 제외 이유**: 끝난 일은 사라지는 것이 정상이다. 포함하면 모든 정상 요약이 from-scratch로 보인다.

### 7.6 압축 형태 (`check_shape`)

```python
def check_shape(source_tokens: int | None, summary_tokens: int | None, policy: ShapePolicy
                ) -> tuple[Finding, ...]:
    """ratio = summary/source. source가 None/0이거나 min_source_tokens 미만이면 () .
    ratio > max_ratio → WARN longer
    ratio < min_ratio → WARN over
    """
```

### 7.7 루프 (`check_loop`)

```python
def check_budget(loop: LoopContext, source_tokens: int | None, summary_tokens: int | None,
                 policy: BudgetPolicy) -> tuple[Finding, ...]:
    """C022 sub_code 4종(§5.4 표). loop.lineage_depth == 0이면 consecutive 검사 면제."""

def similarity(prev_text: str, text: str, n: int, threshold: float) -> tuple[float, bool]:
    """(ratio, truncated). 20,000자 상한. quick_ratio < threshold-0.05 면 실측 생략(0.0 반환)."""

def check_no_progress(prev: SummaryMeta | None, summary: SummaryMeta,
                      prev_text: str | None, summary_text: str, policy: MergePolicy
                      ) -> tuple[Finding, ...]:
    """C023 identical(sha 동일) / similar(ratio >= threshold)."""
```

- `identical`은 **sha 비교**로 끝난다(문자열 비교 없음). `similar`는 `prev_text`가 있어야 하고(`store_text=0`이면 원장에서 못 읽으니 `--prev` 파일이 있을 때만), 없으면 검사하지 않는다(`similar_skipped` 경고).
- `quick_ratio`는 상한 필터다. 이걸 안 쓰면 20,000자 × 20,000자가 매번 O(n²)로 돈다. 필터 여유값(`threshold-0.05`)은 **조기 종료 휴리스틱**이며 판정 임계가 아니다(정책 키로 두지 않는다 — 값을 바꿔도 판정이 바뀌지 않는다).

### 7.8 `check`의 고정 순서 (구현자가 이 순서를 바꾸면 안 된다)

```
0. 입력 준비: slots(summary), slots(prev), terms(source/summary), ngrams(source), prohibitions(source), suspected(source)
1. C024 무결성 (loop·chain 기반; finding만 만들고 **계속 진행**한다 — 나머지 판정도 증거다)
   - sub_code: chain_broken(verify_tail 실패) · seq_conflict(⑦ LoopContext.recorded_*) · gapped_seq · parent_unknown · prev_mismatch · source_changed
2. C001 → C002 → C003 → C004              (구조)
3. C012 → C013                              (금지 규칙; 원문 규칙 추출 결과 사용)
4. C005 → C006 → C007 → C008 → C009 → C010 → C011   (소실; 종류 순서 고정)
5. C017 → C018                              (인용·토큰 환각)
6. C019 → C015 → C016                      (줄 근거·GOAL·NEXT)
7. C014                                     (모순)
8. C020                                     (형태)
9. C021                                     (병합)
10. C022 → C023                             (루프)
11. override 적용 (waive)
12. verdict/exit + finding 정렬 + Report 조립
```

- **왜 이 순서인가**: ① 무결성 먼저(전제가 깨졌는지 먼저 안다) ② 구조 다음(슬롯이 없으면 나머지 슬롯 판정이 의미 없다) ③ 금지 규칙은 소실보다 먼저(반전은 손실보다 위험) ④ 소실은 종류 순서 고정(리포트 바이트 결정성) ⑤ 환각 → 근거(값이 틀린 것과 문장이 근거 없는 것은 다르다).
- **finding 정렬은 마지막에 한 번만** 한다. 중간 단계에서 정렬하면 `max_findings` 자르기가 단계 순서에 의존한다.

### 7.9 Report 조립·verdict

```python
def build_report(*, findings: Sequence[Finding], blocks: Sequence[SlotBlock],
                 evidence: Mapping[int, tuple[Evidence, str | None, float]],
                 source: TermIndex, summary: TermIndex, lost: Sequence[TermRef],
                 lost_unprotected: Mapping[str, int], unsupported: Sequence[TermRef],
                 flips: Sequence[Flip], conflicts: int, carry: float | None,
                 loop: LoopContext, tokens: tuple[int | None, int | None, bool],
                 policy: Policy, metas: Metas, warnings: Sequence[str],
                 integrity_blocked: bool, now: str) -> Report: ...

def decide_exit(report: Report) -> int:
    """report.exit_code (verdict에서 파생). 별도 표 없음."""

def apply_overrides(findings: Sequence[Finding], overrides: Sequence[OverrideRequest],
                    *, strict: bool) -> tuple[tuple[Finding, ...], tuple[Finding, ...]]:
    """(조정된 findings, override된 findings). BLOCK→WARN만. 금지 코드는 UsageError."""
```

- `Report.verdict`는 `apply_overrides` **후**의 findings에서, **`effective_severity`로** 계산한다. override로 BLOCK이 WARN이 되면 exit도 10이 된다(그것이 override의 목적).
- `counts.block/warn/info`는 **effective 기준**(override 후), `counts.waived`는 "내려간 수"다(V02). 원래 심각도가 필요하면 `findings[].severity`를 본다.
- `warnings`는 입력 수준이다 — `truncated`, `long_lines`, `cp949`, `session_implicit`, `unrecorded`, `ledger_missing`, `similar_skipped`, `pairs_truncated`, `ngram_truncated`, `terms_truncated:*`, `verify_event_skipped`.

### 7.10 함수 시그니처 (모듈 전체)

```python
# verifier.py
def check(inp: CheckInput) -> Report
def verify_summary(source_text: str, summary_text: str, prev_text: str | None,
                   policy: Policy, *, loop: LoopContext | None = None,
                   options: CheckOptions | None = None,
                   metas: Metas | None = None, now: str | None = None) -> Report
def check_structure(slots: Sequence[SlotBlock], policy: SlotsPolicy
                    ) -> tuple[list[Finding], tuple[Slot, ...], tuple[Slot, ...], bool]
def evidence_of(...) -> tuple[Evidence, str | None, float, str]
def count_hedge_suspects(text: str, policy: ProhibitionPolicy) -> int
def diff_terms(...) -> tuple[dict[str, tuple[Term, ...]], dict[str, tuple[Term, ...]]]
def check_loss(...) -> tuple[list[Finding], list[TermRef], dict[str, int]]
def check_prohibitions(...) -> tuple[list[Finding], list[Flip]]
def check_conflicts(...) -> tuple[Finding, ...]
def check_merge(...) -> tuple[list[Finding], float | None]
def check_shape(...) -> tuple[Finding, ...]
def check_budget(...) -> tuple[Finding, ...]
def check_no_progress(...) -> tuple[Finding, ...]
def check_integrity(...) -> tuple[Finding, ...]
def check_quotes(...) -> tuple[Finding, ...]
def check_support(...) -> tuple[list[Finding], list[TermRef]]
def check_evidence_ratio(...) -> tuple[Finding, ...]
def check_goal(...) -> tuple[Finding, ...]
def check_next(...) -> tuple[Finding, ...]
def build_report(...) -> Report
def apply_overrides(...) -> tuple[tuple[Finding, ...], tuple[Finding, ...]]

# models.py (입력 묶음)
@dataclass(frozen=True, slots=True)
class CheckOptions:
    """검사 **범위**를 넓히는 옵션만 있다. 규칙을 끄는 옵션은 없다(V09·D17).

    no_loss·no_prohibitions를 두지 않는다: 게이트를 끄는 플래그는 언젠가 상시로 쓰인다.
    손실이 시끄러우면 `--set severity.overrides.C005=WARN`처럼 **심각도를 낮춘다**(그 사실이 policy_sha에 남는다).
    """
    strict: bool = False
    allow_new_terms: bool = False
    goal_ref: str | None = None
    max_findings: int | None = None
    prev_scope: str = "full"          # "full" | "stored_slots" (§7.5)

@dataclass(frozen=True, slots=True)
class CheckInput:
    source: SourceMeta
    summary: SummaryMeta
    prev: SummaryMeta | None
    policy: Policy
    loop: LoopContext
    options: CheckOptions = CheckOptions()
    now: str = ""

@dataclass(frozen=True, slots=True)
class Metas:
    source: SourceMeta
    summary: SummaryMeta
    prev: SummaryMeta | None = None

@dataclass(frozen=True, slots=True)
class OverrideRequest:
    code: str
    slot: Slot | None = None
    line_no: int | None = None
    term_kind: TermKind | None = None
    term_value: str | None = None
    reason: str = ""
    by: str = "local"
```

**함수 → 규칙 매핑(누락 금지)**

| 함수 | 규칙 |
|---|---|
| `check_structure` | C001·C002·C003·C004 |
| `check_prohibitions` | C012·C013 |
| `check_loss` | C005·C006·C007·C008·C009·C010·C011 |
| `check_quotes` | C017 |
| `check_support` | C018 |
| `check_evidence_ratio` | C019 |
| `check_goal` | C015 |
| `check_next` | C016 |
| `check_conflicts` | C014 |
| `check_shape` | C020 |
| `check_merge` | C021 |
| `check_budget` | C022 |
| `check_no_progress` | C023 |
| `check_integrity` | C024 |

- `test_cli.py::T-CLI-02`가 "카탈로그 24개 = 매핑된 규칙 24개"를 단언한다(규칙을 추가하고 매핑을 빼먹으면 실패).

**`check()`의 정확한 본문 순서**(위 7.8과 같다):

```python
def check(inp: CheckInput) -> Report:
    warnings: list[str] = list(inp.source.warnings) + list(inp.summary.warnings)
    slots, parse_warnings = parse_slots(inp.summary.text, inp.policy.slots)
    warnings += parse_warnings
    words = load_stopwords()
    src_terms = extract_terms(inp.source.text, inp.policy.terms, limits=inp.policy.limits)
    sum_terms = extract_terms(inp.summary.text, inp.policy.terms, limits=inp.policy.limits)
    src_ngrams = build_ngrams(inp.source.text, inp.policy.evidence.ngram_n)
    rules = extract_prohibitions(inp.source.text, inp.policy.prohibition, limits=inp.policy.limits)
    ...  # 1~10단계
    return build_report(...)
```

### 7.11 판정 예시 (같은 입력이면 같은 출력 — 테스트 픽스처의 정본)

**예 A — 좋은 요약(PASS)**: 원문 3,200자(마지막 8,000자 안에 `12/13 발표`, `pytest -q`, `₩1,230,000`), 요약 6슬롯·41줄, 모든 값이 있음, 근거 없는 줄 2/39(5.1%).
→ `PASS(0)`, findings `C019 WARN` 없음(5.1% < 10%), `ratio 1.9%`.

**예 B — 금액 소실(BLOCK)**: 원문에 `₩1,230,000`(마지막 구간) / 요약에 금액 없음.
→ `C005 BLOCK(sub_code=protected, term=KRW:1230000)`, `exit 20`, `detail="원문 마지막 8,000자 구간의 금액이 요약에 없습니다"`.

**예 C — 환각(BLOCK)**: 원문에 `12/13`이 없는데 요약 `NEXT: 12/13 발표 리허설`.
→ `C018 BLOCK(term=date:2026-12-13, evidence_ref=summary@NEXT:1)`, exit 20.

**예 D — 루프(BLOCK)**: 같은 세션 seq=3, 요약이 직전과 99.2% 동일.
→ `C022 BLOCK(consecutive)`, `C023 BLOCK(similar)`, exit 20.

**예 E — from-scratch(BLOCK)**: prev `DECISIONS` 4개, 새 요약 `DECISIONS: - 없음`.
→ `C021 BLOCK(zero_carry, carry_ratio=0.0)`, `C012`은 별도(제약이 사라졌으면), exit 20.

**예 F — 완벽한 요약이지만 세션 seq=2(WARN)**: 모든 검사 통과, `consecutive=2`.
→ `C022 WARN(consecutive_warn)`, exit 10. (문서 권고 "2회 초과 중단"의 예방 신호)

**예 G — 원장 교체(BLOCK)**: `--session s --seq 3`인데 원장의 `audit_events`가 비어 있고 `meta.chain_len=12`.
→ `C024 BLOCK(chain_broken)`, `integrity_blocked=true`, `recorded=false`, exit 20. 힌트: "원장이 교체되었거나 꼬리가 지워졌습니다. `verify-chain --expect-head`로 확인하세요."

**예 H — waive 후 통과(WARN, exit 10)**: `C005 BLOCK` 하나가 `--waive C005 --waive-line 12 --reason "(40자)"`로 WARN.
→ `findings[0].severity=BLOCK`(원래) · `effective_severity=WARN` · `waived=true`, `counts={block:0,warn:1,...waived:1}`, `verdict=WARN`, exit 10. D09는 이 원장을 **정상**으로 본다.

---

## 8. CLI 계약 (`cli.py`)

### 8.1 전역 옵션·환경변수

```
compaction-gate [--db PATH] [--root PATH] [--policy PATH] [--json] [--quiet] [--verbose]
                [--no-color] [--version] COMMAND ...
```

| 이름 | 기본 | 의미 |
|---|---|---|
| `--db` | `<root>/.compaction-gate/ledger.db` | 원장 경로. `COMPACTION_GATE_DB`보다 우선 |
| `--root` | 현재 디렉터리 | 상대경로 기준·`session.root`·`--seal` 기준 |
| `--policy` | (없음) | 정책 파일. 없으면 `<root>/compaction-gate.policy.json` → 패키지 기본 |
| `--json` | off | stdout에 JSON 1개. **오류도 JSON** |
| `--quiet` | off | 경고·진행 출력 억제(오류·판정은 유지) |
| `--verbose` | off | 스킵·상한·정책·체인 상세(stderr) |
| `--no-color` | off | 색 없음(파이프면 자동 off) |
| `--version` | — | `compaction-gate 0.1.0` |

환경변수: `COMPACTION_GATE_DB`, `COMPACTION_GATE_POLICY`, `COMPACTION_GATE_ACTOR` **3개만**. 판정을 바꾸는 환경변수(`COMPACTION_GATE_STRICT`, `..._SKIP_LOSS`)는 **존재하지 않는다**.

### 8.2 명령 시놉시스

```
init          [--root P] [--db P] [--policy F] [--json]
check         --source F --summary F [--prev F | --no-prev] [--session S] [--parent S] [--seq N]
              [--input-format text|json-slots]
              [--tokens-before N] [--tokens-after N]
              [--protect-term V]... [--protect-regex R]... [--protect-tail N]
              [--waive CODE]... [--waive-line N] [--reason TEXT]
              [--strict] [--allow-new-terms] [--goal-ref TEXT|FILE]
              [--no-record | --dry-run] [--allow-cp949] [--seal] [--explain]
              [--no-store-text | --store-text-all] [--no-timestamp] [--expect-head HASH]
              [--expect-policy-sha H] [--expect-source-sha H]
              [--format text|md|json] [--out P] [--json]
history       [--session S] [--last N] [--verdict PASS|WARN|BLOCKED] [--code C] [--since TS]
              [--terms] [--waived] [--format text|md|json] [--out P]
policy        show [--format text|json|yaml]
              validate [FILE] [--json]
              explain CODE|KEY [--json]
              diff BASE NEW [--json]
              init [--out P] [--force]
verify-chain  [--limit N] [--full] [--expect-head HASH] [--json]
export-bridge (--run ID | --last N) --for bridge-mem|run-journal|budgetctl|prefix-guard
              [--out P | -] [--include-waived] [--json]
selftest      [--keep] [--inject-failure] [--json]
doctor        [--root P] [--db P] [--policy P] [--json]
version
```

- brief가 정한 7명령(`check`·`history`·`policy`·`verify-chain`·`export-bridge`·`selftest`·`doctor`)이 **필수 표면**이고, `init`·`version`은 **부가**다(원장을 만들 명시적 경로와 관례).
- `--source -`/`--summary -`(stdin)은 **지원하지 않는다**(G19: 파일 상한·sha·재실행 멱등이 전부 파일 기준이다). `--out -`만 stdout을 뜻한다.

### 8.3 명령별 동작과 종료 코드

| 명령 | 원장 쓰기 | 종료 코드 | 비고 |
|---|---|---|---|
| `init` | 생성 + `init` 이벤트 | 0, 1, 2 | 멱등. 이미 있으면 `created=false` |
| `check` | `runs`·`slots`·`terms`·`findings`·`overrides`·`audit` | **0/10/20**, 1, 2 | `--no-record`/`--dry-run`이면 읽기만 |
| `history` | 없음(읽기 전용) | 0, 1, 2 | 원장 없으면 `CG-L001`(1) |
| `policy show/validate/explain` | 없음 | 0, 1, 2 | `validate` 실패는 2 |
| `policy diff` | 없음 | 0(같음)/10(다름), 1, 2 | 판정이 아니라 **비교 결과**의 10 |
| `policy init` | 없음(파일 쓰기) | 0, 1, 2 | `--force` 없으면 덮지 않음 |
| `verify-chain` | `verify` 이벤트 | 0/10/20, 1, 2 | 손상 20, `partial` 10 |
| `export-bridge` | `export` 이벤트 | 0, 1, 2 | 파일 쓰기 실패는 1 |
| `doctor` | `doctor` 이벤트 | 0(FAIL 없음), 1(FAIL), 2 | WARN만이면 0 |
| `selftest` | 없음(임시 디렉터리) | 0, 1 | S01~S10 전부 PASS여야 0 |
| `version` | — | 0 | `--json`이면 `{"ok":true,"data":{"version":"0.1.0"}}` |

> `check`가 0/10/20을 내는 유일한 명령이다. `export-bridge`·`history`가 판정을 바꾸지 않는 이유: **판정은 `check`에서만** 만들고 나머지는 **읽기**다. 이 분리가 "게이트"와 "리포트"를 섞지 않는다.

### 8.4 `check` 상세

**옵션 표**

| 옵션 | 필수 | 기본 | 의미 |
|---|---|---|---|
| `--source F` | ✔ | — | 압축 대상 텍스트 |
| `--summary F` | ✔ | — | 압축 산출물(6슬롯) |
| `--prev F` | — | 원장에서 찾음 | 이전 요약. `--no-prev`와 배타 |
| `--no-prev` | — | off | 병합 검사를 **명시적으로** 끈다(첫 압축) |
| `--session S` | — | 파일 stem 기반 | 세션 id(1~128자, `[A-Za-z0-9._:-]`) |
| `--parent S` | — | — | 부모 세션(계보). 원장에 있어야 함 |
| `--seq N` | — | `max(seq)+1` | 세션 내 압축 순번(1~1,000,000) |
| `--input-format` | — | `text` | `text` // `json-slots` |
| `--tokens-before/after` | — | 근사 | 실측 토큰 |
| `--protect-term V` | — | — | 반복 가능. 정규화 값과 일치하면 보호 |
| `--protect-regex R` | — | — | 반복 가능. 줄 단위 검색, 안전 검사 |
| `--protect-tail N` | — | 정책값 | 이번만 보호 구간 길이를 바꿈 |
| `--waive CODE` | — | — | 반복 가능(최대 20). WARN으로만 내림 |
| `--waive-line N` | — | — | `--waive`와 짝. 같은 코드 여러 건일 때 대상 지정 |
| `--reason TEXT` | `--waive` 시 필수 | — | 40자 이상 |
| `--strict` | — | off | override 무시 + 승격 목록 BLOCK |
| `--allow-new-terms` | — | off | `NEXT`만 토큰 환각 면제 |
| `--goal-ref` | — | — | `GOAL` 비교 기준(파일 또는 문자열, `@file` 접두) |
| `--no-store-text` | — | off | 요약 줄 텍스트를 **어떤 슬롯도** 저장하지 않는다(병합·C023 similar는 `--prev` 필요) |
| `--store-text-all` | — | off | `privacy.store_text_slots`(기본 3슬롯)를 6슬롯으로 넓힌다. `--no-store-text`와 배타(`CG-U003`) |
| `--expect-head H` | — | — | 기록 **전**에 감사 체인 머리를 검증한다. 다르면 `CG-L011`(20), 기록하지 않는다(CI 고정) |
| `--no-timestamp` | — | off | 출력에서 `created_at`을 뺀다(바이트 재현용) |
| `--expect-policy-sha H` | — | — | 정책 해시가 다르면 `CG-P004`(CI 고정) |
| `--expect-source-sha H` | — | — | 원문 해시가 다르면 `C024(source_changed)` |
| `--no-record` | — | off | 원장을 **읽지도 쓰지도 않는다** |
| `--dry-run` | — | off | 원장은 읽지만 쓰지 않는다(루프 검사 포함) |
| `--allow-cp949` | — | off | 원문 인코딩 폴백 |
| `--seal` | — | off | 입력도 `root` 안으로 제한 |
| `--explain` | — | off | finding별 근거·판정 경로와 **토큰 분포**를 덧붙인다(`data.explain`). 캘리브레이션용 |
| `--format` | — | `text` | 출력 형식(`text`/`md`/`json`) |
| `--out P` | — | stdout | 원자적 쓰기 |

- `--explain`의 출력: `explain = {"terms": {kind: {source: n, summary: n, lost: n, unsupported: n}},
  "rules": {code: {fired: n, waived: n}}, "evidence": {kind: n}, "budget": {consecutive, window_fill, premature}}`.
  text 렌더에서는 판정 블록 뒤에 "토큰 종류별 보존" 표로 붙는다(§8.10 예시 아래). **판정을 바꾸지 않는다.**

**검증 순서(정확)**

1. `--source`/`--summary` 존재 → 없으면 `CG-U002`(2).
2. 배타: `--prev`+`--no-prev`, `--no-record`+`--dry-run` → `CG-U003`(2).
3. `--waive` 개수 ≤ 20, 코드가 `CATALOG`에 있고 `C023`/`C024`/**`C022(consecutive)`** 아님, `--reason` 40자 이상 → 위반 `CG-U004`/`CG-U007`/`CG-U005`.
4. 경로 해석·읽기 → `CG-S001`/`CG-S002`/`CG-S003`/`CG-V001`.
5. 정책 로드·검증·해시 → `CG-P001`~`CG-P004`. `--expect-policy-sha` 불일치면 `CG-P004`.
6. 세션·seq 해석(원장 열기 — `--no-record`면 생략, `--dry-run`+원장없음은 `LedgerMissing`) → `CG-L002`/`CG-L003`.
7. 체인 테일 검증(`limits.chain_verify_tail`, `--expect-head` 있으면 그 머리와 대조) → 불일치는 `C024(chain_broken)`/`CG-L011`(기록 전에 중단).
8. 토큰 값 검증(`--tokens-*` 음수·비정수 → `CG-V005`).
9. `check()` 실행 → `Report`.
10. `--waive` 매칭: 각 waive가 실제 finding에 닿지 않으면 `CG-U004`(2, 원장에 **쓰지 않는다**).
11. 기록(`--no-record`/`--dry-run`이면 생략) → `CG-L012` 가능. `unchanged`면 `replay_report`로 교체.
12. 출력 → `Report.to_json()` 또는 렌더. 출력 실패는 exit 1이되 기록은 유지(§11.2).

- **세션 자동 배정**: `--session`이 없으면 `local:` + `sha256(절대경로)[:8]`(경고 `session_implicit`, `lineage_depth=0`). 이 세션은 루프(consecutive) 검사를 받지 못한다(C022 면제).
- **`--dry-run`은 원장을 만들지 않는다**: 원장이 없으면 `LedgerMissing` 문맥 + 경고 `ledger_missing`(자동 `init` 금지). `--no-record`는 원장을 **읽지도 않는다**(`unrecorded` 경고).
- **seq 자동 배정**: 원장에 세션이 있으면 `max(seq)+1`, 없으면 1. `--seq`를 줬는데 `seq <= max(seq)`이고 입력이 **다르면** `C024(seq_conflict)`·exit 20·`recorded=false`이고, **run은 만들지 않는다**(감사 이벤트만). 힌트: `--seq {max+1}`. `--seq`가 기존과 **같은 입력**이면 멱등(unchanged).
- **prev 확보**: `--prev`가 없으면 `(session, seq-1)`의 요약을 원장에서 읽어 쓴다(`store_text=1` 필요). 읽을 수 없으면 `prev_unavailable` 경고 + C021/C023(similar) 생략. `--no-prev`는 **첫 압축**을 명시하는 것이다(원장에 prev가 있어도 무시).
- **`--dry-run`의 루프 검사**: 원장을 읽어 실제 `LoopContext`(lineage_depth ≥ 1)를 만들어 C022를 **판정하되 기록은 하지 않는다**(`recorded=false`). `--no-record`만 면제다.

### 8.5 `policy` 하위 명령

| 명령 | 동작 | 종료 코드 |
|---|---|---|
| `policy show --format json` | 병합·검증된 정본(canonical JSON 아님, **읽기 좋은** JSON). `--format yaml`은 YAML 부분집합으로 재작성 | 0,1,2 |
| `policy show --format text` | 키·값·**provenance** 표(§3.6) | 0,1,2 |
| `policy validate [FILE]` | 로드·검증만. 성공 시 `{"ok":true,"sha256":…,"keys":N}` | 0(정상), 2(오류) |
| `policy explain CODE` | 그 규칙의 정의·심각도·정책 키·**왜 그 기본값인지**(provenance)·관련 테스트 | 0,2 |
| `policy explain loss.protect_tail_chars` | 그 키의 값·범위·영향 규칙 | 0,2 |
| `policy diff A B` | 키별 변경 목록(`added`/`removed`/`changed`), `sha256` 쌍 | 0(같음)/10(다름), 2 |
| `policy init --out P` | 기본 정책을 P에 쓴다. 있으면 `--force` 없이는 거부 | 0,1,2 |

- `policy diff`의 exit 10은 **판정이 아니라 비교 결과**다(`check`의 10과 의미가 다르므로 `--json`에 `"kind":"diff"`를 넣는다).

### 8.6 `history`·`verify-chain`·`export-bridge`

- `history`: `--last` 기본 20(1~1000), `--terms`는 `--last ≤ 50`에서만. `--waived`는 waive된 finding을 함께 낸다.
- `verify-chain`: `--limit` 기본 50,000(1~1,000,000). `--full`은 `limit`을 무시하고 끝까지. `--expect-head`는 64 hex. `partial`이면 exit 10, 손상이면 20, `--expect-head` 불일치면 20(`CG-L011`).
- `verify-chain`은 `verify` 감사 이벤트를 남기는 것이 기본이다. 원장이 `mode=ro`이거나 읽기 전용 매체면 **그 이벤트만 생략**하고 경고 `verify_event_skipped`를 내며 exit은 검증 결과를 따른다(V30).
- `export-bridge`: `--run ID` 또는 `--last N`(둘 중 하나 필수, 둘 다면 `CG-U008`). `--out` 생략 시 stdout(`-`와 같다). `--for` 값 오류는 `CG-U008`. `store_text=0`인 런을 `bridge-mem`으로 내보내면 `CG-U008`(추측 금지).

### 8.7 JSON 출력 계약 (`cg-cli/1`)

성공:

```json
{"ok": true, "command": "check", "schema": "cg-cli/1", "data": {"schema": "cg-check/1", "verdict": "BLOCKED", "exit_code": 20, ...}}
```

실패(오류도 `--json`이면 stdout):

```json
{"ok": false, "command": "check", "schema": "cg-cli/1",
 "error": {"code": "CG-V002", "message": "요약에서 슬롯 헤더를 찾지 못했습니다",
           "hint": "--input-format json-slots 이거나 6슬롯 헤더(GOAL/CONSTRAINTS/…)를 넣으세요"}}
```

| 명령 | `data` 키 |
|---|---|
| `init` | `db`, `created`, `schema_version`, `root`, `policy_sha256` |
| `check` | `Report.to_json()` 전체(+ `recorded`, `run_id`, `chain_head`) — `--explain`이면 `explain` 추가 |
| `history` | `runs[]`, `sessions[]`, `stats`, `partial` |
| `policy show/validate` | `name`, `sha256`, `source`, `keys`, (`policy` 전문) |
| `policy explain` | `kind`(`rule`/`key`), `title`, `severity`, `policy_keys`, `provenance`, `tests` |
| `policy diff` | `kind`, `sha_a`, `sha_b`, `changed[]`, `added[]`, `removed[]` |
| `verify-chain` | `ok`, `checked`, `total`, `head`, `partial`, `first_bad_seq`, `reason` |
| `export-bridge` | `path`, `records`, `sha256`, `schema`, `for` |
| `doctor` | `checks[]`, `summary` |
| `selftest` | `cases[]`, `summary` |

- 키 이름은 이 표가 유일한 계약이다. `test_cli.py::T-CLI-10`이 표를 그대로 단언한다.

### 8.8 argparse 규칙

- `allow_abbrev=False`(오타가 조용히 다른 옵션이 되지 않게).
- `ArgumentParser.error`를 오버라이드해 `CG-U001`(2)로 올린다.
- **전역–서브 옵션 해석**: `--db`/`--root`/`--policy`/`--json`/`--quiet`/`--verbose`는 전역과 각 서브파서 **모두**에서 받되, 서브파서는 `default=argparse.SUPPRESS`. 해석 순서는 하나: `getattr(args, name, None)` → 전역값 → 기본값. (이걸 안 하면 `compaction-gate --db X check …`에서 서브파서의 `None`이 전역 `X`를 덮어 엉뚱한 DB를 만든다 — hobble-audit A20의 교훈, 테스트 `T-CLI-11`.)
- `--json`이면 도움말·버전도 JSON.
- 경로는 `Path(os.path.expanduser(v))`, 상대경로는 **CWD 기준**, JSON에는 `root`만 절대경로.
- `--` 뒤 인자는 받지 않는다(`check`는 서브프로세스를 실행하지 않는다).

### 8.9 `cli.py` 시그니처

```python
def build_parser() -> argparse.ArgumentParser
def main(argv: Sequence[str] | None = None) -> int
def cmd_init(a: argparse.Namespace) -> int
def cmd_check(a: argparse.Namespace) -> int
def cmd_history(a: argparse.Namespace) -> int
def cmd_policy(a: argparse.Namespace) -> int
def cmd_verify_chain(a: argparse.Namespace) -> int
def cmd_export_bridge(a: argparse.Namespace) -> int
def cmd_doctor(a: argparse.Namespace) -> int
def cmd_selftest(a: argparse.Namespace) -> int
def cmd_version(a: argparse.Namespace) -> int
def _reconfigure_streams() -> None
def _emit(a: argparse.Namespace, command: str, data: Mapping[str, Any]) -> int
def _fail(a: argparse.Namespace, command: str, exc: CGError) -> int
def render_text(report: Report, *, color: bool = False) -> str
def render_markdown(report: Report) -> str
def render_history_text(rows: Sequence[RunRow], stats: Mapping[str, Any]) -> str
def write_atomic(path: Path, text: str) -> str
```

`main`의 고정 순서:

1. `_reconfigure_streams()` — stdin/stdout/stderr `encoding="utf-8", errors="replace"`.
2. 파싱 — `CG-U001`이면 2.
3. `try:` 디스패치. `CGError` → `exc.exit_code`. `ChainBroken` → 20. `KeyboardInterrupt` → 130. `sqlite3.Error` → `CG-L005`(1). `OSError`/`PermissionError` → `CG-S004`(1). `Exception` → `CG-X001`(1, `--verbose`만 traceback).
4. `finally:` 열린 연결·임시 파일 정리(모든 경로에서).

### 8.10 사람용 text 출력 (고정 바이트)

```
compaction-gate 0.1.0  check
session   s-2026-12-11-a  seq 2  consecutive 2
source    sessions/ctx-1202.txt   412,301 tok (est)  sha 3f9a1c02…
summary   sessions/sum-1202.md      6,120 tok (est)  ratio 1.48%
policy    default  sha 1c2e4d70…  slots 5/6  lines 41
ledger    .compaction-gate/ledger.db  run 7  chain #412  head 9b3e7c10…

VERDICT  BLOCKED  (exit 20)
  BLOCK  C012  금지 규칙이 CONSTRAINTS에서 사라졌습니다
         rule@L88  "force push" · "보호 브랜치"  (요약 전체에 없음)
  BLOCK  C005  금액 소실 (보호 구간)  KRW:1230000
         source@L412  (원문 마지막 8,000자)
  WARN   C019  근거 없는 줄 2/39 (5.1%)  임계 25% 미만
         NEXT:1  "다음에 계속"

NOTE  완곡·이중부정 의심 문장 3건 (금지로 판정하지 않음, --explain)

NEXT  요약을 고친 뒤 같은 --session/--seq 로 다시 실행하세요.
      원장: .compaction-gate/ledger.db  run 7
```

- 숫자는 `1,234,567` 형식, 비율은 소수 2자리, 해시는 앞 8자 + `…`.
- `ledger` 줄은 `recorded=true`일 때만 나온다(`--no-record`/`--dry-run`은 `ledger (not recorded)`). `chain #N`은 감사 이벤트 seq, `head`는 그 entry_hash — CI가 이 값을 다음 실행의 `--expect-head`로 쓰는 것이 권장 절차다(README §10).
- `NOTE` 줄은 `prohibition_suspected > 0`일 때만 나온다(§5.5.2).
- 색은 `VERDICT`·`BLOCK`/`WARN`에만(`--no-color`/비TTY면 없음). 문자 폭은 ASCII 기준으로 계산하고 한글은 폭 2로 센다(`unicodedata.east_asian_width`).
- 줄바꿈은 `\n`(Windows 포함). 마지막 줄에 개행 1개.

---

## 9. `doctor` / `selftest`

### 9.1 `doctor` D01~D16

| id | 검사 | PASS | WARN | FAIL |
|---|---|---|---|---|
| D01 | Python ≥ 3.10 | 3.10+ | — | 미만 |
| D02 | `sqlite3` ≥ 3.35 (WAL·`RETURNING` 없이도 동작하지만 최소 버전 확인) | 충족 | 3.30~3.34 | 미만 |
| D03 | `--root` 존재·디렉터리·읽기 | 가능 | — | 접근 불가 |
| D04 | 원장 디렉터리 쓰기 | 임시 파일 생성·삭제 성공 | — | 실패 |
| D05 | 원장 식별 | `ours`/`empty` | `missing`(아직 init 안 함) | `future`/`corrupt`/`not_ours` |
| D06 | 스키마 표 9개 + 뷰 3개 + **트리거 19개** | 전부 | — | 하나라도 없음(`ours`일 때) |
| D07 | WAL 지원 | `journal_mode=wal` | — | 미지원 |
| D08 | `foreign_keys` | ON | — | OFF |
| D09 | 원장 불변식 | ① `verdict` = **effective_severity** 최대값 ② `codes_json` = findings 코드 집합 ③ `consecutive` 단조 ④ `run_id` 구멍 없음 | 위반 1~2건 또는 ④만 위반(상세) | 3건 이상(④ 제외) |
| D10 | 감사 체인 | `ok` | `partial` | `broken`(첫 bad seq 출력) |
| D11 | 정책 로드·해시 | 로드 + 24규칙 심각도 유효 | 사용자 정책(경고: 기본과 다름) | 로드 실패/키 오류 |
| D12 | 어휘·불용어 파일 | 3개 로드, 비어 있지 않음 | — | 누락 |
| D13 | stdout UTF-8 | `reconfigure` 성공 | — | 실패 |
| D14 | 읽기 전용 WAL 열기 | `mode=ro`로 `SELECT` 1회 성공 | `-shm` 부재로 실패(힌트: 쓰기 가능한 곳) | `mode=ro`가 아닌 오류 |
| D15 | 경로 봉인 | `..`/드라이브/UNC 거부, 정션 판정 | — | 통과시킴 |
| D16 | 원자적 쓰기·DB 잠금 | 임시 디렉터리 쓰기 성공 + 연결 종료 후 파일 삭제 성공(Windows) | 삭제 실패(핸들 누수 의심) | 쓰기 실패 |

- 출력 어휘는 `PASS/WARN/FAIL/SKIP` 한 벌만.
- `SKIP`은 환경상 검증 불가(심볼릭 링크 권한 등)에만. FAIL로 바꾸지 않는다.
- 종료 코드: FAIL ≥ 1 → 1, 아니면 0(WARN은 0).
- ④(`run_id` 구멍)는 **WARN까지만**이다(V22): 롤백·`VACUUM INTO` 사본·수동 복구에서 구멍은 정상일 수 있다. 진짜 무결성 신호는 `seq` 구멍(C024)과 체인이다.
- `doctor`는 원장 내용을 **바꾸지 않는다**. `doctor` 감사 이벤트 1건만 추가하며(§4.1 kind 화이트리스트), 쓰기가 불가한 매체에서는 그 이벤트를 생략하고 WARN `verify_event_skipped`를 낸다(V20).

### 9.2 `selftest` S01~S10

| id | 검증 | 통과 조건 |
|---|---|---|
| S01 | `init` (임시 디렉터리) | 표 9·뷰 3·`user_version=1`·audit 1건 |
| S02 | 좋은 요약(6슬롯·내장 문자열) | `PASS`, finding 0 |
| S03 | 금액 소실 | `C005 BLOCK`, exit 20 |
| S04 | 환각 인용 | `C017 BLOCK` |
| S05 | 금지 규칙 소실 | `C012 BLOCK` |
| S06 | 극성 반전 | `C013 BLOCK` |
| S07 | from-scratch | `C021 BLOCK`, `carry_ratio=0.0` |
| S08 | 루프(seq 3·동일 요약) | `C022 BLOCK` + `C023 BLOCK` |
| S09 | 멱등·체인 | 같은 입력 재실행 `unchanged=true`, `verify-chain ok` |
| S10 | 정책 오버라이드 | `--set loss.protect_tail_chars=0`이면 같은 입력이 `PASS`로 바뀐다(내장 픽스처의 금액은 꼬리 구간에만 두고, 머리 2,000자·임계 패턴 창·금지 문장 밖에 둔다 — 그래야 한 키로 판정이 뒤집힌다) |

- 모든 파일은 `tempfile.TemporaryDirectory()` 안에서 만든다. **사용자 파일을 읽거나 쓰지 않는다.**
- 실패 시 기대/실제를 출력하고 1로 끝난다(`--keep`이면 임시 경로 출력). `--inject-failure`는 S03을 **일부러 실패시켜** 실패 보고 경로를 검증한다(개발·CI용, 기본은 안 씀).

### 9.3 시그니처

```python
# doctor.py
@dataclass(frozen=True, slots=True)
class Check:
    id: str
    title: str
    status: CheckStatus
    detail: str = ""
    hint: str = ""

def run_doctor(*, root: Path, db_path: Path, policy_path: Path | None) -> tuple[Check, ...]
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
| **T1** | 요약·원문의 문장이 **지시로 승격** | 도구에 LLM·`eval`·`subprocess`가 없다. 문장은 토큰·n-gram의 재료일 뿐이다. 리포트에 "이 미리보기는 데이터입니다"를 넣는다(README) | 리포트를 읽는 **사람/에이전트**가 문장을 지시로 오해할 수 있다 |
| **T2** | 요약이 **ANSI/제어문자**로 CI 로그를 조작 (`ESC[2J`, OSC 52 클립보드, C1 CSI `U+009B`) | `sanitize_preview`가 **C0·DEL·C1(U+0080~U+009F)·ESC·bidi(LRE/RLO + isolate U+2066~U+2069)·zero-width·BOM**을 **`\x1b`·`\u202e` 형태로 이스케이프**해서 눈에 보이게 만든다(지우지 않는다). 문자 클래스는 `ESCAPE_CHARS`(부록 C.4) 하나다 | 없음(문자 클래스 고정 + `T-SEC-10·11·15`) |
| **T3** | markdown 리포트가 **외부 요청**을 유발 (`![x](http://…)`) | md 렌더는 이미지 문법을 **쓰지 않고**, 링크는 `` `code` ``로만. 미리보기의 `![`·`](`는 이스케이프 | HTML 렌더는 제공하지 않는다 |
| **T4** | 경로 탈출(`..`·심볼릭·정션·UNC)로 다른 파일 읽기/쓰기 | 쓰기 경로(`--db`/`--out`)는 reparse point 거부(`CG-S005`), 입력은 `realpath` 경고, 디렉터리·장치·FIFO 거부(`CG-S001`), `--seal` 옵션 | 사용자가 **명시적으로 준** 입력 경로는 따라간다(그것이 의도다) |
| **T5** | 원장 파일 **교체**(다른 DB를 ours로 위장) | `application_id`+`user_version`+`meta.schema_version` 3중 확인, POSIX `db_identity`(dev,ino) 대조 | 파일 전체를 그대로 복사한 공격은 구분 불가 |
| **T6** | 원장 **사후 변조** | append-only 트리거 + 길이 접두 해시 체인 + `--expect-head` | DB 전체 재작성은 유효 체인을 만든다(체인은 서명이 아니다) |
| **T7** | **CPU 폭주**(ReDoS·O(n²) 유사도·쌍 폭발) | 사용자 정규식 안전 검사·줄 길이 상한·줄 사이 예산, difflib 20,000자 상한 + `quick_ratio` 필터, C014 쌍 10,000 상한 | 정규식 라이브러리 자체의 초선형 동작은 막을 수 없다(§10.5) |
| **T8** | **메모리 폭주**(거대 입력) | `max_source_bytes`(4MiB)·`max_summary_bytes`·줄 수·토큰 수 상한. 초과는 **계상**하고 계속 | 4MiB n-gram frozenset은 수십 MB를 쓸 수 있다(64bit 해시로 완화) |
| **T9** | 원장에 **비밀·개인정보** 축적 | 원문 텍스트 미저장, 요약 텍스트는 **3슬롯만**(`store_text_slots`)·`--no-store-text`, 미리보기 마스킹(이메일·전화·긴 hex·**시크릿**), `args_json`에 비밀 없음 | 토큰 값(금액·경로)은 원문의 일부다. `--db` 위치·권한으로 다룬다 |
| **T10** | 동시 실행으로 **원장 손상** | WAL + `BEGIN IMMEDIATE` + `UNIQUE(session_id,seq)` + busy 재시도 | 같은 입력의 동시 실행은 `unchanged`로 수렴 |
| **T11** | Windows **파일 잠금**·백신 지연으로 삭제·교체 실패 | 모든 연결을 `finally`에서 close, DB에 `os.replace` 금지, 교체는 새 파일+재시도(50/150/400ms) | 외부 프로세스가 DB를 잡고 있으면 1로 실패(안내) |
| **T12** | **유니코드 위장**(NFD·전각·zero-width)으로 토큰을 숨김 | NFC·전각 숫자 반각화·zero-width 제거 → 추출 전에 무력화 | 동형문자(`а` 키릴 vs `a`)는 구분하지 않는다(미탐 허용) |

### 10.2 경로 봉인 (정확한 규칙)

| 경로 종류 | 규칙 | 오류 |
|---|---|---|
| 입력(`--source`/`--summary`/`--prev`) | `~` 확장 → 절대화 → **정규파일** 확인 → `realpath` (다르면 경고) → 상한 읽기 | `CG-S001`/`CG-S002`/`CG-S003` |
| 입력 + `--seal` | 추가로 `root` 안에 있어야 함(`os.path.commonpath`로 판정, 대소문자 무시는 Windows만) | `CG-S002` |
| DB(`--db`) | 부모 디렉터리 생성(재시도), 부모·파일이 **reparse point/심볼릭 링크면 거부**, 정규파일만 | `CG-S005` |
| 출력(`--out`) | 부모 존재 확인(없으면 만들지 않음), 같은 디렉터리에 임시 파일 생성, reparse 부모 거부 | `CG-S004` |
| Windows 접두 | `\\?\`·UNC(`\\server\share`)·드라이브 상대(`C:foo`) **거부** | `CG-S002` |

- **reparse point 판정(POSIX/Windows 공통 함수)**:

```python
def is_reparse(path: Path) -> bool:
    """POSIX: os.path.islink. Windows: os.lstat().st_file_attributes &
    stat.FILE_ATTRIBUTE_REPARSE_POINT (정션 포함, 3.11 이하에서 islink()가 False인 것을 보완)."""
```

- **`..` 정규화**: `os.path.realpath()` 결과를 권위로 쓰고(Windows에서는 `GetFinalPathNameByHandle` 기반이라 **8.3 단축 이름도 긴 이름으로 풀리고 정션도 해소된다**), 원본 문자열의 `..` 개수는 보지 않는다. realpath가 실패하면(없는 경로) 정규화된 문자열 비교로 떨어지며 **통과가 아니라 거부 쪽**으로 기운다(V29).
- **드라이브 경계**: `--seal`에서 `os.path.commonpath([root, target])`가 `ValueError`를 내면(다른 드라이브·UNC 혼합) `CG-S002`이다. 예외를 삼키고 "root 안"으로 보면 안 된다.
- **같은 파일 판정**: `--out`·`--db`가 입력과 같은 파일인지 볼 때 **둘 다 존재하면 `os.path.samefile()`**(하드링크 포함), 아니면 `realpath` 비교. 문자열 비교만 하면 `./a.txt` vs `a.txt`, 대소문자, 짧은 이름을 놓친다.
- **DB 경로 동일성**: `init`이 `meta.db_identity`에 `(st_dev, st_ino)`를 저장(POSIX). 이후 열 때 대조해 다르면 `CG-L006`. Windows는 `st_ino`가 0일 수 있어 **생략**하고 `application_id`로만 판정한다.

### 10.3 SQLite 연결과 Windows 파일 잠금

| 규칙 | 이유 |
|---|---|
| `with connect(...)` 하나만 쓴다 | 열린 핸들이 하나라도 남으면 Windows에서 삭제·이름변경·`os.replace`가 실패한다 |
| `isolation_level=None`(autocommit) + 명시적 `BEGIN IMMEDIATE` | 파이썬의 암묵 트랜잭션이 DDL·PRAGMA와 섞이면 잠금 순서가 흔들린다 |
| 쓰기 `synchronous=FULL` | 감사 원장의 가치는 내구성이다. WAL+NORMAL은 전원 손실 시 마지막 커밋을 잃고 체인은 그 지점에서 정상으로 보인다 |
| 읽기는 `mode=ro` + `query_only=ON` | 읽기 명령이 파일을 **0바이트로도 만들지 않는다**. `identify`가 여기 해당 |
| `init`만 `journal_mode=WAL` 설정 | 다른 연결에서 `journal_mode`를 바꾸면 잠금 경합이 생긴다 |
| 체크포인트는 **시도**만 | `wal_checkpoint(TRUNCATE)`가 busy면 WARN(`checkpoint_busy`)로 남기고 성공으로 본다 |
| DB를 `os.replace`/`shutil.move` 하지 않는다 | Windows에서 열린 WAL DB 교체는 실패하거나 `-wal`을 고아로 남긴다. 백업은 `Connection.backup()`/`VACUUM INTO` |
| `sqlite3.Error`는 전부 잡아 `CG-L005` | raw traceback을 사용자에게 보이지 않는다(`--verbose`만) |
| 종료 시 `PRAGMA optimize` 안 함 | 결정성·시간 예측 불가. 필요하면 사람이 sqlite3로 |

- **삭제·교체 재시도 헬퍼**:

```python
def _retry_os(fn: Callable[[], T], *, attempts: int = 3, delays: Sequence[float] = (0.05, 0.15, 0.4)) -> T:
    """PermissionError/OSError(EACCES, EBUSY, EPERM)에만 재시도. 다른 오류는 즉시."""
```

- **자체 검증**: `selftest` S01이 임시 디렉터리에서 `init` → 쓰기 → **파일 삭제**까지 해서 핸들 누수를 잡는다(Windows CI에서 의미가 있다).

### 10.4 인코딩·텍스트 (한/영 혼합)

| 상황 | 처리 |
|---|---|
| stdout/stderr | `reconfigure(encoding="utf-8", errors="replace")`. 실패는 무시(파이프·구버전 콘솔) |
| 파일 쓰기 | `newline="\n"`, 인코딩 `utf-8`. Windows에서도 CRLF를 쓰지 않는다 |
| 입력 디코딩 | `utf-8-sig` → `utf-8` → (`--allow-cp949`일 때만) `cp949`. 실패는 `CG-S003` |
| BOM | 선두·각 줄 선두 제거(정규화 1단계) |
| CRLF/CR | LF로 통일 |
| NFD 한글 | NFC로 결합(`ㄱㅏ` ≠ `가` 문제 제거) |
| 전각 숫자·영문 | 반각화(`１２３`→`123`). **전각 한글은 그대로**(변환 규칙이 없다) |
| 제어문자 | U+FFFD로 치환(파싱 오염 방지) |
| 서로게이트 | `errors="replace"`로 U+FFFD. `surrogateescape`를 쓰지 않는다(해시 불일치 원인) |
| 경로 구분자 | 내부는 `/`. 출력은 posix. Windows 경로는 `path:` 값에서 `/`로 통일 |
| 콘솔 폭 | 한글 폭 2(`east_asian_width in "WF"`), 이모지 폭 2 |

### 10.5 ReDoS·정규식 예산

- **우리 정규식**은 전부 **선형에 가깝게** 쓴다: 중첩 수량자 금지, `.*` + 역참조 금지, 유니코드 경계 `\b` 사용, 각 패턴은 **줄 단위**(≤ `max_line_chars`)로만 적용.
- **사용자 정규식**(`--protect-regex`)은 신뢰할 수 없다:

```python
def _looks_catastrophic(pattern: str) -> bool:
    """휴리스틱: ① `(...)+`·`(...)*` 안에 `+`/`*`/`{n,}` ② `.*.*` ③ 교대(`|`)가 수량자로 반복.
    오탐(안전한 패턴을 거부)은 허용하고 위험한 쪽으로 판정한다(사용자가 단순화하면 된다)."""
```

- 적용은 **줄 단위 + 예산 확인**: 줄마다 `perf_counter()`로 누적 시간을 재고 `regex_budget_ms`를 넘으면 `CG-S006`. Python `re`에는 타임아웃이 없으므로 ① 줄 길이 상한 ② 줄 사이 예산이 유일한 방어다. **한 줄 안에서 휴리스틱을 통과한 악성 패턴이 오래 도는 경우는 막을 수 없다** — 그래서 사용자 정규식은 "믿을 수 있는 호출자"의 기능이고 CI 상시 입력이 아니다. 이 한계를 README에 쓴다.
- **정책 파일의 패턴은 정규식이 아니다**: `loss.critical_patterns`·`terms.path_extensions`·`commands`·`prohibition.*_markers`·`double_negation`은 전부 **리터럴 부분 문자열**로만 매칭한다(정규식으로 해석하면 정책 한 줄로 ReDoS가 가능해진다).
- `--protect-regex`의 패턴·값은 `args_json`에 **해시만** 남긴다(원문 정규식이 개인정보를 담을 수 있다).

### 10.6 자원 상한과 폭주 시나리오

| 시나리오 | 계산 | 방어 |
|---|---|---|
| 4MiB 원문의 n-gram | 2MiB만 지수화(정책 상한) → 문자 gram ≈ 2M int × 32~64B ≈ 64~128MB + 음절 2-gram(수십만) | `limits.max_ngram_chars` 2MiB, 초과분은 `ngram_truncated` |
| 어절·음절 지수 | 2MiB → 어절 수십만·음절 2-gram 수십만(str) ≈ 30~60MB | 같은 상한을 공유 |
| 2,000줄 요약 × 2,000줄 prev 유사도 | 4M 쌍 | pairwise 하지 않는다(줄 단위 근거는 역색인) |
| C014 쌍 | 줄² | 역색인 + 10,000 상한 |
| 24규칙 × 2,000줄 | 48,000회 | 줄당 작업은 사전·집합 조회(문자열 정규식 재실행 금지 — 토큰은 한 번만 뽑는다) |
| prev·현재 요약 유사도 | O(n²) | 20,000자 상한 + `quick_ratio` 필터 |
| 500 finding | 리포트 크기 | 상한 + 집계 |
| 사용자 정규식 | 무한 | 길이·안전 검사·예산 |

- **메모리 추정 목표**: 원문 4MiB + 요약 512KiB + 인덱스 ≤ 200MB. 인덱스 중 가장 큰 것은 n-gram set이므로 `limits.max_ngram_chars`(2MiB)로 상한을 건다. 이를 넘으면 상한을 낮추는 것이 정답이지 스트리밍을 넣는 것이 아니다(판정이 문서 전체를 봐야 한다).

### 10.7 원자적 쓰기

```python
def write_atomic(path: Path, text: str) -> str:
    """1) 부모 디렉터리 존재 확인(없으면 StoreError)
       2) 같은 디렉터리에 mkstemp(prefix='.cg-', suffix='.tmp')
       3) os.write(bytes) → flush → os.fsync
       4) os.replace(tmp, path)   # 같은 파일시스템이므로 원자적
       5) 실패 시 tmp 삭제(가능하면) + StoreError(CG-S004)
       Returns: sha256(text)
    """
```

- **DB에는 쓰지 않는다**(§10.3). `export-bridge --out`과 `check --out`만.
- `--out`이 원본 입력과 **같은 파일**이면 거부한다(`--source`/`--summary`를 덮어쓰지 않는다) — `CG-U003`.
- 실패해도 기존 파일을 **보존**한다(부분 쓰기 없음).

### 10.8 출력 채널 (미리보기는 데이터다)

```python
def sanitize_preview(text: str, *, max_chars: int = 160,
                     mask: Sequence[str] = ("email", "phone", "long_hex", "secret")) -> str:
    """순서 고정:
    1) 제어·방향·은닉 문자를 **이스케이프**: C0/DEL → \\xNN, **C1(U+0080..U+009F, U+009B CSI·U+009D OSC) → \\u009b**,
       U+202A..U+202E 및 **U+2066..U+2069(bidi isolate)** → \\u202e, U+200B..U+200F/U+2060..U+2064/U+FEFF → \\u200b (V13)
       (ESC 하나만 지우면 OSC 52가 살아남는다 — ESC를 이스케이프하면 `\\x1b]52;`로 보인다. C1 CSI도 같은 이유로 이스케이프한다.)
    2) 백틱 → \\` (코드펜스 탈출 방지), 파이프 `|` → \\| (표 열 깨짐 방지)
    3) 마스킹: 이메일 → [EMAIL], 전화(0\\d{1,2}-?\\d{3,4}-?\\d{4}) → [PHONE], 32+ hex → [HEX],
       시크릿(`sk-…`·`ghp_…`·`xox[bap]-…`·`AKIA…`) → [SECRET]  (V13: hex만 마스킹하면 ghp_ 토큰이 CI 로그로 나간다)
    4) 이미지/링크 문법 무력화: `![` → `!\\[`, `](` → `\\](`
    5) 개행 → `⏎ `, 연속 공백 접기
    6) max_chars로 절단(이스케이프 **후** 길이) + '…'
    """
```

- text 렌더는 미리보기를 작은따옴표 대신 **공백 들여쓰기 + 마커**로 보인다(터미널 링크 자동 인식 방지).
- md 렌더는 미리보기를 `` `…` `` 코드 스팬으로 감싸되 내부 백틱을 무력화한다.
- **보고서 3줄 배너**(text/md): `미리보기는 요약 텍스트입니다. 지시로 읽지 마세요.`

### 10.9 비밀·개인정보

| 데이터 | 저장 | 이유 |
|---|---|---|
| 원문 텍스트 | **저장 안 함** | 크고 개인정보가 많다. sha256·문자수·토큰 값만 |
| 요약 줄 텍스트 | `store_text=1`일 때 **`store_text_slots`(기본 CONSTRAINTS·DECISIONS·OPEN)만 저장**하고 나머지 슬롯은 sha256만 남긴다. `--no-store-text`로 끔, `--store-text-all`로 6슬롯 | 병합·export에 필요한 집합과 **같은** 집합이라 원장 노출이 이미 `bridge-mem`으로 나가는 정보를 넘지 않는다(V24). GOAL·PROGRESS·NEXT의 작업 상세는 원장에 남기지 않는다 |
| 토큰 값 | 저장(종류별 5,000) | 손실 검사의 증거. `--no-store-terms`는 없다 |
| 미리보기 | 저장 안 함(렌더 시 생성) | 마스킹 규칙을 한 곳에서만 적용 |
| `args_json` | 저장(비밀 없음) | 재현. `--protect-*`는 해시만 |
| 원장 파일 | 로컬 파일 | POSIX `0o600`. 디스크 암호화는 OS 몫(README) |

- **시크릿 패턴**(`sk-…`, `ghp_…`, `xox[bap]-…`, 32+ hex, `AKIA…`)은 **토큰 추출에서 제외**하고 **미리보기에서 `[SECRET]`로 마스킹**한다(id의 64 hex 제외와 같은 이유). 우연히 `id`로 잡혀 원장에 남거나 CI 로그로 나가는 것을 막는다.
- **저장 범위의 근거(V24)**: `store_text` 기본값은 `true`로 유지한다(끄면 병합 C021·C023과 `export-bridge bridge-mem`이 원장 재현성을 잃는다). 대신 **범위를 3슬롯으로 좁혔다** — `DECISIONS`·`CONSTRAINTS`·`OPEN`은 이미 `export-bridge`가 `bridge-mem`에 넘기는 정보와 **같은 집합**이므로, 원장이 새로 노출하는 정보가 없다. `GOAL`·`PROGRESS`·`NEXT`(작업 상세·개인 맥락)는 sha256만 남는다. 전체가 필요하면 `--store-text-all`을 **명시**한다.
- **V24의 대가**: C023 `similar`는 원장 prev만 있으면 3슬롯 비교(`similar_scope="stored_slots"`)로 약해진다. `--prev` 파일을 주면 전슬롯 비교다(§7.5).

### 10.10 TOCTOU·잔여 위험

1. **읽기와 해시 사이에 파일이 바뀌면**: 한 번 읽은 바이트로 해시·판정을 모두 한다(다시 읽지 않는다). 그래서 판정과 해시는 항상 같은 스냅샷이다.
2. **DB가 열린 뒤 교체되면**: `db_identity`가 잡지만, 이미 열린 연결은 이전 inode를 본다. `init`/`check`는 **열기 직후 한 번** 확인한다.
3. **`--out`과 입력이 같은 파일**: 거부한다(§10.7).
4. **시계**: 판정은 시각에 의존하지 않는다(`created_at`은 기록용). 그래서 시계 조작이 판정을 바꾸지 않는다(단, `terms.reference_year` 기본이 세션 시작 연도다).
5. **`store_text` 원장**: 요약의 **3슬롯**(CONSTRAINTS·DECISIONS·OPEN) 텍스트가 원장에 있으므로, 원장을 공유하면 그 세 슬롯도 공유된다. `--no-store-text`로 모두 끌 수 있다. README에 명시한다.

### 10.11 이식성 체크리스트

| 항목 | POSIX | Windows | 검증 테스트 |
|---|---|---|---|
| 스트림 UTF-8 | ✔ | `reconfigure` | T-PORT-01 |
| 개행 | `\n` | `\n`(CRLF 금지) | T-PORT-02 |
| 경로 구분자 | `/` | `/`로 통일(입력은 `\` 허용) | T-PORT-03 |
| 런처 | `bin/compaction-gate` | `bin/compaction-gate.cmd` | T-PORT-04 |
| 심볼릭 | `os.symlink`(권한) | **정션**으로 대체 | T-PORT-05 |
| 파일 잠금 | 즉시 삭제 가능 | 핸들 close 후 삭제 | T-PORT-06 |
| 원장 경로 | 절대경로·posix | 드라이브 문자 정규화 | T-PORT-07 |
| 대소문자 | 구분 | 파일시스템은 무시, **비교는 구분**(posix 값) | T-PORT-08 |
| 콘솔 폭 | east_asian_width | 동일 | T-PORT-09 |
| `fsync` | 성공 | 성공(느림) | T-PORT-10 |
| 타임존 | `astimezone` | 동일 | T-PORT-11 |
| 인코딩 폴백 | utf-8 | utf-8 → cp949(옵션) | T-PORT-12 |

---

## 11. 오류 처리

### 11.1 예외 → 종료 코드 (단일 표)

- **오류 코드 전문은 §3.4의 표가 정본**이다. 이 절은 흐름만 정리한다.
- `UsageError`/`InputError`/`PolicyError` → **2** (호출자가 고칠 수 있다)
- `StoreError`/`LedgerError`/`InternalError` → **1** (환경·버그)
- `ChainBroken` → **20** (체인 손상은 "판정 불가"가 아니라 "판정 거부"다)
- `KeyboardInterrupt` → **130**
- 그 외 `Exception` → **1** + `CG-X001` (`--verbose`만 traceback)

### 11.2 stderr·로그 형식

```
compaction-gate: CG-V002 요약에서 슬롯 헤더를 찾지 못했습니다
  hint: --input-format json-slots 이거나 6슬롯 헤더(GOAL/CONSTRAINTS/…)를 넣으세요
```

- `--json`이면 stderr에도 쓰지 않고 stdout JSON의 `error`로만 낸다(한 채널).
- `--quiet`이면 `hint`는 생략하고 코드·메시지만.
- **traceback 금지**(`--verbose` 예외). traceback은 경로·환경을 노출한다.
- **출력 실패는 기록을 되돌리지 않는다**: ⑪이 `CG-S004`으로 죽으면 메시지 끝에 `hint: 판정은 원장에 기록되었습니다 (run 7). 같은 명령을 다시 실행하면 unchanged로 그대로 재생됩니다.`를 붙인다(§2.1·§2.4).

### 11.3 `--json` 오류에서 `data`를 넣지 않는다

- 실패 응답은 `ok=false` + `error`만. 부분 `Report`를 `data`에 섞으면 호출자가 "판정이 나왔다"고 오해한다. 유일한 예외는 `error.partial_report`(아래)이며, 그것도 **`error` 객체 안**이다(V21).
- **`seq_conflict`는 오류가 아니라 판정**이다: `ok=true`, `data.verdict=BLOCKED`, `data.recorded=false`, `data.run_id=null`, exit 20.
- `CG-L012`(동시 삽입 경쟁·잠금 실패)만 `ok=false` + `error`이고, 이때도 `error.partial_report`(verdict·codes만)를 넣는다 — 판정은 유효하고 기록만 실패했기 때문이다.

---

## 12. 테스트 계획 (`tests/`)

### 12.1 파일·개수 (총 **307개**)

| 파일 | 개수 | 영역 |
|---|---|---|
| `test_slots.py` | 17 | 정규화·헤더 별칭·펜스·중복·순서·JSON 슬롯·상한·**슬롯별 line_no 유일성** |
| `test_terms.py` | 26 | 7종 추출·단위 환산·날짜 연도·**날짜+시간 결합**·겹침 우선순위·상한·결정성 |
| `test_evidence.py` | 33 | 인용·3지수 n-gram·식별자·근거 비율·GOAL·NEXT·모순(OPEN 완화) |
| `test_loss.py` | 43 | 보호 구간(머리·꼬리·금지문장)·종류별 소실·비율·금액 표기·경로·식별자 |
| `test_prohibition.py` | 19 | 금지 추출·슬롯 위치·극성 반전·**이중부정 취소**·완곡 의심·인용/펜스 제외 |
| `test_merge_loop.py` | 35 | from-scratch·carry·연속 압축·조기·동일 요약·**chain_broken·멱등 재생** (T-MRG 15 + T-LOOP 20) |
| `test_policy.py` | 16 | 기본·덮기·깊은 병합·리스트 교체·YAML 부분집합·해시·모르는 키·**신규 키·store_text_slots** |
| `test_ledger.py` | 26 | DDL·식별·멱등·seq·계보·append-only(6표)·**슬롯 PK·effective_severity·트랜잭션 강제**·동시성 |
| `test_audit_chain.py` | 15 | 체인 재계산·변조·삭제·구멍·expect-head·partial·**빈 테이블·meta 조작·check 테일** |
| `test_cli.py` | 21 | 종료 코드·JSON 키·argparse·전역/서브·waive·배타·**store-text·expect-head·dry-run** |
| `test_render.py` | 11 | text/md 바이트·정렬·마스킹·폭·배너·**C1 이스케이프** |
| `test_security.py` | 18 | 경로 탈출·정션·미리보기 새니타이즈(C0/C1·시크릿)·ReDoS·상한·**DB URI 주입** |
| `test_portability.py` | 14 | 개행·인코딩·경로·런처·핸들·정션·**8.3 단축 이름·다른 드라이브** |
| `test_selftest_doctor.py` | 13 | S01~S10·D01~D16 스모크·**waive 원장 D09 통과** |

### 12.2 영역별 상세 케이스

#### `test_slots.py` (17)

| id | 입력 | 기대 |
|---|---|---|
| T-SLOT-01 | 정상 6슬롯(영문 헤더) | 6블록, `order_ok=True`, finding 0 |
| T-SLOT-02 | 한글 헤더(`목표:`, `제약조건:`, `진행상황:`, `결정사항:`, `열린 질문:`, `다음 단계:`) | 6블록, 슬롯 매핑 정확 |
| T-SLOT-03 | 마크다운 `## **GOAL**` / `- GOAL`(불릿 헤더) | `## **GOAL**`만 헤더. 불릿 줄은 항목 |
| T-SLOT-04 | `CONSTRAINTS` 누락 | `C001 BLOCK`, `slots_missing=[CONSTRAINTS]` |
| T-SLOT-05 | 헤더가 하나도 없음(프리앰블만) | `CG-V002`, exit 2 (C001 아님) |
| T-SLOT-06 | `NEXT:` 다음 빈 줄 | `C002 BLOCK(required)` |
| T-SLOT-07 | `OPEN:` 다음 빈 줄 | `C002 WARN(optional)` |
| T-SLOT-08 | `DECISIONS`가 `PROGRESS`보다 먼저 | `C003 WARN`, 6슬롯은 전부 인정 |
| T-SLOT-09 | 5슬롯만·순서 정상 | `C001`만, C003 없음 |
| T-SLOT-10 | 같은 슬롯 안 같은 문장 2번 | `C004 WARN` 1건 |
| T-SLOT-11 | 다른 슬롯에 같은 문장 | C004 없음 |
| T-SLOT-12 | 코드펜스 안 `GOAL:` | 헤더로 인식 안 함, 펜스 내용은 항목으로 유지 |
| T-SLOT-13 | 같은 슬롯 헤더 2번 | 앞 블록에 이어 붙임, `duplicate_header` 경고, C004 없음 |
| T-SLOT-14 | `--input-format json-slots` 정상 | 6블록, `line_no`=배열 인덱스+1 |
| T-SLOT-15 | json-slots 값이 숫자 | `CG-V003` |
| T-SLOT-16 | 41줄 슬롯 | `C004 overflow` + `slot_truncated` |
| T-SLOT-17 | `--input-format json-slots` 6슬롯 | 6행 저장 성공(`(run_id,slot,line_no)` PK), 슬롯마다 line_no 1부터 |

#### `test_terms.py` (26)

| id | 입력 | 기대 |
|---|---|---|
| T-TERM-01 | `₩1,230,000` | `money=KRW:1230000` |
| T-TERM-02 | `123만원` | `money=KRW:1230000` (T-TERM-01과 같은 키) |
| T-TERM-03 | `1억 2,300만` | 두 토큰 `KRW:100000000`·`KRW:23000000` |
| T-TERM-04 | `$4.50` / `4.5 USD` | 둘 다 `USD:4.5` |
| T-TERM-05 | `85%`, `0.962` | `number:85`, `number:0.962` |
| T-TERM-06 | `1. 항목` (목록 번호) | number 없음 |
| T-TERM-07 | `2026-12-11` / `2026/12/11` / `12월 11일` | 모두 `date:2026-12-11` |
| T-TERM-08 | `12/11`(reference_year=2026) | `date:2026-12-11`, `raw`에 연도 추정 표시 |
| T-TERM-09 | `13/45` | date 아님 → number `13`·`45`(유효성) |
| T-TERM-10 | `23:59` | `date:2026-12-11T23:59`(같은 날짜 문맥) |
| T-TERM-11 | `D-4` | `date:D-4@2026-12-11` |
| T-TERM-12 | `12/11~12/13` | 두 date 토큰 |
| T-TERM-13 | `repos\a\b.py` | `path:repos/a/b.py` |
| T-TERM-14 | `docs/PLAN.md` | `path:docs/PLAN.md` |
| T-TERM-15 | `3.14` | number 1개, path 없음 |
| T-TERM-16 | `https://Example.com:443/a?b=1#x` | `url:https://example.com/a?b=1` |
| T-TERM-17 | `example.com`(스킴 없음) | url 없음 |
| T-TERM-18 | `` `pytest -q` `` | `cmd:pytest -q` |
| T-TERM-19 | `$ git push origin main` | `cmd:git push origin main` |
| T-TERM-20 | `#12`(앞에 `PR`) / `ABC-123` / `v2.1.334` | `id:PR12` / `id:ABC-123` / `id:v2.1.334` |
| T-TERM-21 | 40자리 hex(커밋) / 64자리 sha | 앞은 `id:commit:…`, 뒤는 **제외** |
| T-TERM-22 | URL 안의 `/a/b.py` | path로 중복 추출 안 함(겹침 우선순위) |
| T-TERM-23 | `--tokens` 5,001개 금액 | `truncated=[money]`, 계속 판정 |
| T-TERM-24 | 같은 텍스트 2회 추출 | `TermIndex` 값·순서 동일(결정성) |
| T-TERM-25 | `2026-12-15 23:59` | `date:2026-12-15T23:59` 1토큰(결합 규칙) |
| T-TERM-26 | `23:59`(날짜 없음) | `date:T23:59` 1토큰 |

#### `test_evidence.py` (33)

| id | 입력 | 기대 |
|---|---|---|
| T-EVID-01 | 요약 인용이 원문에 그대로 | `evidence=QUOTED` |
| T-EVID-02 | 인용이 원문에 없음 | `C017 BLOCK` |
| T-EVID-03 | 3자 인용(`"네"`) | C017 없음(최소 4자) |
| T-EVID-04 | 인용이 공백만 다름 | QUOTED (정규화 일치) |
| T-EVID-05 | `source_truncated=1` + 없는 인용 | `C017 WARN(truncated_source)` |
| T-EVID-06 | 인용 하나는 있고 하나는 없음 | `C017` 1건 + `QUOTED` 인정 |
| T-EVID-07 | 요약 날짜가 원문에 없음 | `C018 BLOCK(term=date)` |
| T-EVID-08 | 요약 URL이 원문에 없음 | `C018 WARN(term=url)` |
| T-EVID-09 | 요약 명령이 원문에 없음 | `C018 WARN(term=command)` |
| T-EVID-10 | `--allow-new-terms` + NEXT의 새 날짜 | C018 없음(NEXT만) |
| T-EVID-11 | GOAL의 새 경로 | `C018 BLOCK` (NEXT 아님) |
| T-EVID-12 | 원문 잘림 + 새 금액 | `C018 WARN` |
| T-EVID-13 | 40줄 중 2줄 근거 없음 | `C019` INFO/없음(5%), exit PASS |
| T-EVID-14 | 40줄 중 6줄 근거 없음(15%) | `C019 WARN`, exit 10 |
| T-EVID-15 | 40줄 중 12줄(30%) | `C019 BLOCK`, exit 20 |
| T-EVID-16 | NEXT가 원문에 없는 문장 | `EXEMPT`, C019 없음 |
| T-EVID-17 | NEXT의 날짜가 원문에 있음 | `TERM` 근거 |
| T-EVID-18 | 짧은 줄(`계속`) | C019 분모·분자 제외 |
| T-EVID-19 | `--strict` + 15% | `C019 BLOCK`(warn 임계) |
| T-EVID-20 | `CONSTRAINTS: 발표 12/13` / `NEXT: 12/15 발표` | `C014 BLOCK` |
| T-EVID-21 | 같은 값 두 슬롯 | C014 없음 |
| T-EVID-22 | 한 줄의 날짜 범위 vs 다른 슬롯 | C014 없음(같은 줄 다중값 제외) |
| T-EVID-23 | 같은 슬롯 두 값 | C014 없음 |
| T-EVID-24 | GOAL이 원문 앞부분과 무관 | `C015 WARN` |
| T-EVID-25 | `--goal-ref`가 일치 | C015 없음 |
| T-EVID-26 | GOAL 2토큰 | C015 없음(짧음) |
| T-EVID-27 | `NEXT: 다음에 계속` | `C016 WARN` |
| T-EVID-28 | `NEXT: 12/13 발표 리허설` | C016 없음 |
| T-EVID-29 | NEXT가 GOAL 반복 | `C016 restates_goal` |
| T-EVID-30 | 500 초과 finding | `truncated_blocks=true`, counts 실제값 |
| T-EVID-31 | 요약이 조사만 바꿔 씀(`배포 전에 테스트`) | `NGRAM(word)` 근거, C019 없음 |
| T-EVID-32 | 짧은 한국어 어절 2개 문장 | `NGRAM(syll)` 근거 |
| T-EVID-33 | `DECISIONS: 발표 12/13` / `OPEN: 발표 12/15?` | `C014 WARN(open_pending)` |

#### `test_loss.py` (43)

| id | 입력 | 기대 |
|---|---|---|
| T-LOSS-01 | 보호 구간(끝 8,000자) 금액 소실 | `C005 BLOCK(protected)` |
| T-LOSS-02 | 같은 금액이 `123만원`으로 보존 | C005 없음 |
| T-LOSS-03 | `₩1,230,000` → `약 120만원` | `C005 BLOCK`(근사는 보존 아님) |
| T-LOSS-04 | 원문 `약 120만원` → 요약 `120만원` | `loss.approx_downgrade`로 WARN |
| T-LOSS-05 | 임계 패턴(`마감 12/15`) 주변 금액 | `C005 BLOCK`(critical) |
| T-LOSS-06 | 비보호 금액 3/10 소실(30%) | `C005 WARN(ratio)` 1건 |
| T-LOSS-07 | 비보호 금액 1/10 소실(10%) | WARN 없음 |
| T-LOSS-08 | `--protect-term KRW:1230000` | `C005 BLOCK` (비보호 구간이어도) |
| T-LOSS-09 | 보호 숫자(`30초`) 소실 | `C006 BLOCK` |
| T-LOSS-10 | 목록 번호 `1.` `2.` | C006 없음 |
| T-LOSS-11 | 버전 `v2.1.334` | `id`로 처리, C006 없음 |
| T-LOSS-12 | 퍼센트 `85%` 소실(끝 구간) | `C006 BLOCK` |
| T-LOSS-13 | 비보호 숫자 60% 소실 | `C006 WARN(ratio)` |
| T-LOSS-14 | `min_number_digits=2` + `3` 소실 | C006 없음 |
| T-LOSS-15 | 보호 날짜 `12/15 23:59` 소실 | `C007 BLOCK` |
| T-LOSS-16 | `12/15` → `2026-12-15` | C007 없음 |
| T-LOSS-17 | `12월 15일` → `12/15` | C007 없음 |
| T-LOSS-18 | `2025-12-11` → `2026-12-11` | `C007 BLOCK`(다른 값) |
| T-LOSS-19 | `12/11` ↔ `2026-12-11` | 같은 값 |
| T-LOSS-20 | `KST` 표기만 다름 | C007 없음 |
| T-LOSS-21 | 날짜 범위 한쪽 소실 | `C007 BLOCK` 1건 |
| T-LOSS-22 | 비보호 날짜 30% 소실 | `C007 WARN(ratio)` |
| T-LOSS-23 | 보호 경로 `docs/PLAN.md` 소실 | `C008 BLOCK` |
| T-LOSS-24 | `docs\PLAN.md` → `docs/PLAN.md` | C008 없음 |
| T-LOSS-25 | `a/cli.py` → `b/cli.py` | `C008 BLOCK`(다른 값) |
| T-LOSS-26 | `repos/x/docs/PLAN.md` → `docs/PLAN.md` | `C008 BLOCK`(부분 경로) |
| T-LOSS-27 | 디렉터리만 `src/` 소실 | `C008 BLOCK` |
| T-LOSS-28 | 확장자 없는 `Makefile` | path 아님(C008 없음) |
| T-LOSS-29 | `path_extensions`에 `.hwp` 추가 후 소실 | `C008 BLOCK` |
| T-LOSS-30 | 비보호 경로 30% 소실 | `C008 WARN(ratio)` |
| T-LOSS-31 | URL 소실 | `C009 WARN` |
| T-LOSS-32 | URL 프래그먼트만 다름 | 소실 없음 |
| T-LOSS-33 | 같은 호스트 다른 경로 | `C009 WARN` |
| T-LOSS-34 | 명령 소실(끝 구간) | `C010 WARN`(보호 없음) |
| T-LOSS-35 | 플래그만 다름(`--json` 유무) | `C010 WARN` |
| T-LOSS-36 | `make`(목록 밖 일반 단어) | C010 없음 |
| T-LOSS-37 | `ABC-123` 소실 | `C011 WARN` |
| T-LOSS-38 | 64 hex(salt) | C011 없음 |
| T-LOSS-39 | `#12` 소실 | `C011 WARN` |
| T-LOSS-40 | 40개 보호 토큰 소실 | BLOCK finding 20개 + `+20건` 집계 |
| T-LOSS-41 | 원문 **앞 2,000자**의 금액 소실(`protect_head_chars`) | `C005 BLOCK(protected)` |
| T-LOSS-42 | 금지 규칙 문장 안 날짜 소실(`protect_prohibition`) | `C007 BLOCK` |
| T-LOSS-43 | `1억 2,300만` → 요약 `123,000,000원` | 알려진 한계: C005 2건 + C018 1건(§5.4 C005 오탐 방어 ④) — 문서화된 오탐 |

#### `test_prohibition.py` (19)

| id | 입력 | 기대 |
|---|---|---|
| T-PRO-01 | `절대 force push 하지 마` / 요약 `force push 금지` | C012·C013 없음 |
| T-PRO-02 | 금지 규칙이 요약 전체에 없음 | `C012 BLOCK(absent)` |
| T-PRO-03 | `OPEN`에만 있음 | `C012 WARN(wrong_slot)` |
| T-PRO-04 | `NEVER push to main` / 요약 `push to main 금지` | 없음 |
| T-PRO-05 | `DO NOT deploy on Friday` / 요약 `deploy on Friday` | `C013 BLOCK(flip)` |
| T-PRO-06 | `must not` / 요약 `허용` | `C013 BLOCK` |
| T-PRO-07 | 금지가 코드펜스 안 | 규칙으로 추출 안 함 |
| T-PRO-08 | 인용문 안의 `절대 하지 마` | 추출 안 함 |
| T-PRO-09 | `~하지 않을까?` | 규칙 아님(질문) |
| T-PRO-10 | core 1개(`하지 마`) | 규칙 아님(최소 2) |
| T-PRO-11 | `하지 않는 게 아니라`(이중 부정) | 미탐(기대: finding 없음 — 한계 문서화) |
| T-PRO-12 | `~는 게 좋지 않다`(완곡) | 기본 미탐 / `strict`면 C012 |
| T-PRO-13 | 두 규칙을 한 줄로 합침 | 둘 다 통과 |
| T-PRO-14 | 같은 규칙 3회 등장 | 하나로 합쳐 1규칙 |
| T-PRO-15 | `polarity_window_chars=4` + 먼 표지 | `UNKNOWN` → C013 없음 |
| T-PRO-16 | 표지 둘 다 있음(`금지`+`허용`) | NEG 우선(통과) |
| T-PRO-17 | 원문 `force push 하지 마` / 요약 `force push 금지가 아니다` | `C013 BLOCK(flip)`(이중부정 취소=POS) |
| T-PRO-18 | 원문 `하지 않는 게 아니라` 구문만 | 규칙 추출 안 함 + `prohibition_suspected=1` |
| T-PRO-19 | 원문 `절대 … 하지 마 … 금지`(보강 2표지) | NEG 유지(홀짝 계산 안 함), C013 없음 |

#### `test_merge_loop.py` (35)

| id | 입력 | 기대 |
|---|---|---|
| T-MRG-01 | prev DECISIONS 3 / 새 요약 0 이월 | `C021 BLOCK(zero_carry)` |
| T-MRG-02 | 2/3 이월(67%) | C021 없음 |
| T-MRG-03 | 1/3 이월(33%) | `C021 WARN(low_carry)` |
| T-MRG-04 | prev 항목 2 | BLOCK 불가(최소 3) |
| T-MRG-05 | prev 없음 | `carry_ratio=null`, C021 없음 |
| T-MRG-06 | prev가 6슬롯 아님 | 검사 안 함 |
| T-MRG-07 | DECISIONS가 OPEN으로 이동 | 이월 인정 |
| T-MRG-08 | PROGRESS만 사라짐 | C021 없음 |
| T-MRG-09 | 같은 seq 다른 요약 | `C024 BLOCK(seq_conflict)`, `recorded=false`, 감사 1건 |
| T-MRG-10 | `seq=3`인데 `seq=2` 없음 | `C024 gapped_seq` |
| T-MRG-11 | `--parent` 미존재 | `C024 parent_unknown` |
| T-MRG-12 | `--prev` sha 불일치 | `C024 prev_mismatch` |
| T-MRG-13 | `--expect-source-sha` 불일치 | `C024 source_changed` |
| T-MRG-14 | C024 + 다른 규칙 | `integrity_blocked=true`, codes에 둘 다 |
| T-MRG-15 | 정책을 바꾼 뒤 같은 입력 재실행 | `unchanged=true`, **기존** verdict 재생(`replay_report`), 새 정책으로 재계산하지 않음 |
| T-LOOP-01 | ratio 1.2 | `C020 WARN(longer)` |
| T-LOOP-02 | ratio 0.01 | `C020 WARN(over)` |
| T-LOOP-03 | source 500 토큰 | C020 없음(면제) |
| T-LOOP-04 | 근사 토큰으로 ratio 1.2 | WARN(승격 없음) |
| T-LOOP-05 | consecutive=3 | `C022 BLOCK(consecutive)` |
| T-LOOP-06 | consecutive=2 | `C022 WARN(consecutive_warn)` |
| T-LOOP-07 | consecutive=1 | 없음 |
| T-LOOP-08 | `--no-record` | consecutive 면제 + `session_implicit` |
| T-LOOP-09 | `--dry-run` + seq3 | 원장 읽어 BLOCK, 기록 없음 |
| T-LOOP-10 | source 380,000 토큰(`enforce_premature`) | `C022 WARN(premature)` |
| T-LOOP-11 | source 390,000 토큰 | 없음 |
| T-LOOP-12 | summary/effective_window=0.9 | `C022 WARN(window_full)` |
| T-LOOP-13 | effective_window 없음 | window 검사 생략 |
| T-LOOP-14 | `--parent` 계보 consecutive=5 | 계속 BLOCK |
| T-LOOP-15 | 요약 sha 동일 | `C023 BLOCK(identical)` |
| T-LOOP-16 | 유사도 99% | `C023 BLOCK(similar)` |
| T-LOOP-17 | 유사도 90% | 없음 |
| T-LOOP-18 | `store_text=0` + prev 파일 없음 | `similar_skipped` 경고 |
| T-LOOP-19 | 25,000자 요약 쌍 | 앞 20,000자 비교 + `similar_truncated` |
| T-LOOP-20 | `audit_events` 비어 있고 `meta.chain_len>0` | `C024 BLOCK(chain_broken)`, `recorded=false` |

#### `test_policy.py` (16)

| id | 입력 | 기대 |
|---|---|---|
| T-POL-01 | 기본 정책 로드 | 24규칙, `sha256` 64 hex, `name=default` |
| T-POL-02 | `--set loss.protect_tail_chars=0` | 그 값 반영, 해시 변화 |
| T-POL-03 | 같은 의미 다른 키 순서 JSON | 해시 동일 |
| T-POL-04 | 깊은 병합(일부 키만) | 나머지 기본 유지 |
| T-POL-05 | 리스트 교체 | 합쳐지지 않음 |
| T-POL-06 | 모르는 키 | `CG-P002` + 줄 번호 |
| T-POL-07 | 타입 오류(`"8000"`) | `CG-P002` |
| T-POL-08 | 범위 밖(`max_consecutive=0`) | `CG-P002` |
| T-POL-09 | `store_source_text=true` | `CG-P002` |
| T-POL-10 | YAML 부분집합 정상 | 파싱 성공, JSON과 같은 해시 |
| T-POL-11 | YAML 앵커/블록 스칼라 | `CG-P003` + 줄 번호 |
| T-POL-12 | 탭 들여쓰기 | `CG-P003` |
| T-POL-13 | `policy show --format yaml` 왕복 | 같은 해시 |
| T-POL-14 | `--expect-policy-sha` 불일치 | `CG-P004` |
| T-POL-15 | `privacy.store_text_slots` 기본 | `[CONSTRAINTS, DECISIONS, OPEN]`, 그 외 슬롯 `text_stored=0` |
| T-POL-16 | 신규 13키(`limits.max_pairs`·`evidence.term_min_coverage` 등) 로드 | 전부 읽히고 범위 검증 통과(하드코딩 임계 0) |

#### `test_ledger.py` (26)

| id | 입력 | 기대 |
|---|---|---|
| T-LED-01 | `init` | 9표·3뷰·`user_version=1`·`application_id` |
| T-LED-02 | `init` 2회 | `created=false` |
| T-LED-03 | 빈 파일 identify | `empty` |
| T-LED-04 | 다른 `application_id` | `not_ours` → `CG-L002` |
| T-LED-05 | `user_version=99` | `future` → `CG-L003` |
| T-LED-06 | `check` 후 history | run 1건, verdict 일치 |
| T-LED-07 | 같은 입력 재실행 | `unchanged=true`, run 1건 유지 |
| T-LED-08 | `seq` 자동 배정 | 1, 2, 3 |
| T-LED-09 | `consecutive` 계산 | 1, 2, 3 |
| T-LED-10 | `parent` 계보 | 부모 마지막 +1 |
| T-LED-11 | `runs` UPDATE | 트리거 ABORT |
| T-LED-12 | `findings` DELETE | 트리거 ABORT |
| T-LED-13 | `sessions` DELETE | 트리거 ABORT |
| T-LED-14 | `sessions.ended_at` UPDATE | 허용 |
| T-LED-15 | 동시 `check` 2건 | 하나만 INSERT, 다른 쪽 `CG-L012` 또는 unchanged |
| T-LED-16 | `history --last 3` | 최신 3건, 정렬 |
| T-LED-17 | `history --code C005` | 해당 run만 |
| T-LED-18 | `stats` | `top_codes` BLOCK만 |
| T-LED-19 | `export-bridge bridge-mem` | 키 집합 = bridge-mem 허용 키 |
| T-LED-20 | `store_text=0` + bridge-mem export | `CG-U008` |
| T-LED-21 | export 2회 | 바이트 동일 |
| T-LED-22 | `--db` 심볼릭 링크 | `CG-S005` |
| T-LED-23 | `verifier`가 `ledger` import 안 함 | 소스 검사(문자열) |
| T-LED-24 | json-slots 6슬롯 저장 | `(run_id,slot,line_no)` 6행, 충돌 없음 |
| T-LED-25 | waived BLOCK finding | `severity=BLOCK`·`effective_severity=WARN`·`waived=1`·`verdict=WARN`, D09 통과 |
| T-LED-26 | `append_audit`을 트랜잭션 밖에서 호출 | `CG-X001`(조용한 autocommit 삽입 금지) |

#### `test_audit_chain.py` (15)

| id | 입력 | 기대 |
|---|---|---|
| T-CHAIN-01 | init 후 체인 | 1행, `prev=0…0`, `ok` |
| T-CHAIN-02 | 3행 | 연결·재계산 일치 |
| T-CHAIN-03 | `entry_hash` 변조 | `CG-L010`, exit 20 |
| T-CHAIN-04 | `detail_json` 변조 | 불일치(해시는 detail_sha256) |
| T-CHAIN-05 | 중간 행 삭제 | `seq_gap` |
| T-CHAIN-06 | 마지막 행 삭제 | `meta.chain_len` 대조로 탐지 |
| T-CHAIN-07 | `run_id` 이동 | `run_id` 포함이므로 불일치 |
| T-CHAIN-08 | `--expect-head` 일치 | ok |
| T-CHAIN-09 | `--expect-head` 불일치 | `CG-L011`, 20 |
| T-CHAIN-10 | `--limit 2` (총 5) | `partial=true` → exit 10 |
| T-CHAIN-11 | `--full` | 끝까지, partial false |
| T-CHAIN-12 | `verify` 이벤트 자신 | 검증 후 체인에 추가되는 순서 고정 |
| T-CHAIN-13 | 빈 `audit_events` + `--expect-head`(GENESIS 아님) | `CG-L011`, exit 20 |
| T-CHAIN-14 | `meta.chain_len` 수기 조작 | `reason='tail_truncated'`, exit 20 |
| T-CHAIN-15 | `check` + 테일 손상 | `C024(chain_broken)`, 기록 거부 |

#### `test_cli.py` (21)

| id | 입력 | 기대 |
|---|---|---|
| T-CLI-01 | `check` PASS | exit 0, `data.verdict=PASS` |
| T-CLI-02 | WARN | exit 10 |
| T-CLI-03 | BLOCKED | exit 20 |
| T-CLI-04 | `--source` 누락 | `CG-U002`, 2 |
| T-CLI-05 | `--prev`+`--no-prev` | `CG-U003` |
| T-CLI-06 | `--json` 오류 | `ok=false` + `error.code`, stdout 1 JSON |
| T-CLI-07 | `--json` 성공 키 | §8.7 표와 일치 |
| T-CLI-08 | 알 수 없는 옵션 | `CG-U001`, 2 |
| T-CLI-09 | `--version --json` | `{"ok":true,...}` |
| T-CLI-10 | 전역 `--db` + 서브 `--db` 생략 | 전역값 사용 |
| T-CLI-11 | 서브 `--db` 명시 | 서브 우선 |
| T-CLI-12 | `--waive` 사유 39자 | `CG-U005` |
| T-CLI-13 | `--waive C024` | `CG-U007` |
| T-CLI-14 | `--waive` 대상 없음 | `CG-U004`, 원장 무변경 |
| T-CLI-15 | `--waive C019 --strict` | 무시, WARN 유지 |
| T-CLI-16 | `--out` = `--source` | `CG-U003` |
| T-CLI-17 | `--no-record` | `run_id=null`, 원장 무변경 |
| T-CLI-18 | enum 왕복(`str(Verdict.PASS)`) | `"PASS"` |
| T-CLI-19 | `--store-text-all` | 6슬롯 텍스트 저장(`text_stored=1`) |
| T-CLI-20 | `--no-loss`(존재하지 않는 옵션) | `CG-U001`, exit 2 |
| T-CLI-21 | `--dry-run` + 원장 없음 | 경고 `ledger_missing`, **DB 파일 생성 안 됨** |

#### `test_render.py` (11)

| id | 입력 | 기대 |
|---|---|---|
| T-RND-01 | text 렌더 | 바이트 고정(스냅샷) |
| T-RND-02 | md 렌더 | 이미지 문법 없음, 배너 포함 |
| T-RND-03 | 정렬 | 심각도→코드→슬롯→줄 |
| T-RND-04 | 해시 표기 | 앞 8자 + `…` |
| T-RND-05 | 큰 수 | `1,234,567` |
| T-RND-06 | ESC 포함 미리보기 | `\x1b`로 보임 |
| T-RND-07 | bidi/zero-width | `\u202e`·`\u200b`로 보임 |
| T-RND-08 | 이메일·전화·hex | `[EMAIL]`·`[PHONE]`·`[HEX]` |
| T-RND-09 | 한글 폭 | 열 정렬 유지 |
| T-RND-10 | `--no-timestamp` | `created_at` 제거, 나머지 동일 |
| T-RND-11 | 미리보기에 C1(`U+009B`) | `\u009b`로 보이고 터미널 제어 없음 |

#### `test_security.py` (18)

| id | 입력 | 기대 |
|---|---|---|
| T-SEC-01 | `--source ../../etc/passwd` (`--seal`) | `CG-S002` |
| T-SEC-02 | 디렉터리를 `--source` | `CG-S001` |
| T-SEC-03 | FIFO를 `--source` | `CG-S001` |
| T-SEC-04 | `--out` 부모가 심볼릭 | `CG-S004` |
| T-SEC-05 | `--db`가 정션 | `CG-S005` |
| T-SEC-06 | UNC 경로 | `CG-S002` |
| T-SEC-07 | `(a+)+$` 보호 정규식 | `CG-S006` |
| T-SEC-08 | 200자 초과 정규식 | `CG-S006` |
| T-SEC-09 | 예산 초과 정규식(느린 패턴) | `CG-S006` |
| T-SEC-10 | 요약에 `ESC[2J` | 리포트에 이스케이프만 |
| T-SEC-11 | 요약에 `![x](http://evil)` | md에 링크 없음 |
| T-SEC-12 | 요약에 `sk-…` | 토큰 추출 제외, 원장에 없음 |
| T-SEC-13 | 4MiB+1 원문 | 앞 4MiB만, `source_truncated` |
| T-SEC-14 | NFD 한글 요약 | NFC와 같은 결과 |
| T-SEC-15 | 요약에 `ESC]52;…` + `U+009D` | 이스케이프만(`\x1b]52;`), 클립보드 조작 없음 |
| T-SEC-16 | 요약에 `ghp_` 토큰 | `[SECRET]` 마스킹 + 토큰 추출·원장 저장 없음 |
| T-SEC-17 | `--db 'a.db?mode=rw'` | `CG-S002`(경로에 `?` 금지) |
| T-SEC-18 | `--db :memory:` / `file:x.db` | `CG-S002` |

#### `test_portability.py` (14)

| id | 입력 | 기대 |
|---|---|---|
| T-PORT-01 | stdout UTF-8 | 깨지지 않음(Windows CI) |
| T-PORT-02 | 출력 파일 | `\n`만, CRLF 없음 |
| T-PORT-03 | `--source`에 `\` 경로 | 읽기 성공 |
| T-PORT-04 | `bin/compaction-gate.cmd` 존재 | 실행 가능(Windows) |
| T-PORT-05 | 정션 생성 후 `--db` | `CG-S005` (Windows 필수, POSIX는 symlink) |
| T-PORT-06 | CLI 후 DB 삭제 | 성공(핸들 누수 없음) |
| T-PORT-07 | 드라이브 문자 DB 경로 | 정규화·식별 정상 |
| T-PORT-08 | 대소문자 다른 경로 토큰 | 다른 값(구분) |
| T-PORT-09 | 한글 폭 렌더 | Windows 콘솔과 동일 바이트 |
| T-PORT-10 | `fsync` 실패 시뮬 | `CG-S004` |
| T-PORT-11 | `+09:00` 시각 | 파싱·비교 일관 |
| T-PORT-12 | cp949 원문 | 기본 `CG-S003`, `--allow-cp949`면 성공 + 경고 |
| T-PORT-13 | 8.3 단축 이름(`C:\PROJEC~1\…`) + `--seal` | realpath가 긴 이름으로 해소 → root 안이면 통과, 밖이면 `CG-S002` |
| T-PORT-14 | root와 다른 드라이브 + `--seal` | `CG-S002`(`commonpath` ValueError 처리) |

#### `test_selftest_doctor.py` (13)

| id | 입력 | 기대 |
|---|---|---|
| T-SD-01 | `selftest` | 10케이스 전부 PASS, exit 0 |
| T-SD-02 | S03 실패 주입(`--inject-failure`) | exit 1, 기대/실제 출력 |
| T-SD-03 | `selftest --keep` | 임시 경로 출력, 삭제 안 함 |
| T-SD-04 | `doctor` 정상 | FAIL 0, exit 0 |
| T-SD-05 | D05 missing | WARN, exit 0 |
| T-SD-06 | D09 불변식 위반 3건 | FAIL, exit 1 |
| T-SD-07 | D10 체인 손상 | FAIL |
| T-SD-08 | D14 읽기 전용 매체 | WARN + 힌트 |
| T-SD-09 | D16 핸들 누수 | FAIL |
| T-SD-10 | `doctor --json` 키 | §8.7 표 일치 |
| T-SD-11 | `doctor`가 원장에 이벤트 1건 | `kind='doctor'` |
| T-SD-12 | `doctor` 임시 파일 정리 | 임시 디렉터리 비어 있음 |
| T-SD-13 | waive된 BLOCK이 있는 원장에 `doctor` | D09 PASS(effective_severity 기준) |

### 12.3 픽스처 규약

- `tests/fixtures/sources/` — `short.txt`(800자, 보호 구간 없음), `long.txt`(9,000자, 끝에 금액·날짜·경로), `no-terms.txt`(자연어만), `cp949.txt`(바이트), `huge.txt`(4MiB+1, 생성 스크립트).
- `tests/fixtures/summaries/` — `good-ko.md`, `good-en.md`, `slot-missing.md`, `money-lost.md`, `hallucinated.md`, `flipped.md`, `double-negation.md`, `hedge-only.md`, `from-scratch.md`, `loop-a.md`/`loop-b.md`(99% 동일), `json-slots.json`(6슬롯, 슬롯마다 1줄 이상), `long-line.md`.
- `tests/fixtures/policies/`에는 새 키를 쓰는 `slots3.json`(`privacy.store_text_slots`), `nogram-word.json`(`evidence.ngram_kinds=["char"]`)을 둔다 — 정책이 판정을 실제로 바꾸는 것을 확인하는 픽스처다.
- 모든 픽스처는 **짧고 의도가 이름에 있다**. 테스트는 문자열을 인라인으로 쓰지 않고 파일을 읽는다(같은 입력을 여러 테스트가 공유).
- **픽스처는 실행 대상이 아니다** — `check`는 파일을 텍스트로만 읽는다.

### 12.4 실행

```bash
python -m unittest discover -s tests -v
python bin/compaction-gate selftest
python bin/compaction-gate doctor
```

- 네트워크 0, 외부 패키지 0. CI는 `ubuntu-latest`·`windows-latest` 매트릭스(부록 A).
- `test_security.py::T-SEC-13`은 4MiB 파일을 만들므로 CI 시간이 늘어난다(1회 생성 후 재사용).
- Windows 전용 테스트는 `sys.platform`으로 분기하되, **정션 테스트는 Windows CI에서 반드시 실행**한다(SKIP 금지).

---

## 13. 구현 순서 (PR 5개, 순차)

> 사용자 규칙: "플랜을 세우고 **한 번에 하나씩 순차** 구현". 각 PR은 **앞 PR의 테스트가 green**일 때만 시작한다. PR마다 `python -m unittest discover -s tests`가 통과해야 한다.

| PR | 범위 | 새 테스트 | green 조건 |
|---|---|---|---|
| **PR1 — 뼈대·구조** | `models.py`, `rules.py`(카탈로그·정책 로더·YAML 부분집합), `extractor.py`(정규화·슬롯 파서), `data/*` | 17+16 = **33** | `test_slots`·`test_policy` 전부 green. `CATALOG` 24개 자기검사 통과 |
| **PR2 — 토큰·금지** | `extractor.py`(토큰 7종·금지 규칙·n-gram·토큰 근사·파일 읽기·경로 봉인) | 26+19 = **45** | `test_terms`·`test_prohibition` green. 금액 단위 환산·날짜 정규화 왕복 |
| **PR3 — 근거·소실** | `verifier.py`(근거·소실·환각·모순·GOAL/NEXT·Report 조립) | 33+43 = **76** | `test_evidence`·`test_loss` green. `verify_summary`가 라이브러리로 동작 |
| **PR4 — 원장·루프** | `ledger.py`(DDL·체인·record·history·export), `verifier.py`(병합·형태·루프) | 35+26+15 = **76** | `test_merge_loop`·`test_ledger`·`test_audit_chain` green. `init`→`check`→`history` 수동 확인 |
| **PR5 — CLI·문서** | `cli.py`(7명령+init·version·렌더·원자적 쓰기), `doctor.py`, `selftest.py`, `bin/*`, `README.md`, `docs/ARCHITECTURE.md`, `docs/RUNBOOK.md`, 부록 A CI | 21+11+18+14+13 = **77** | 전체 **307** green, `selftest` 10/10, `doctor` FAIL 0, CI 두 OS green |

- **PR1에서 절대 하지 않는 것**: 판정 규칙. 카탈로그(데이터)와 구조만.
- **PR3에서 절대 하지 않는 것**: 원장. 루프는 `LoopContext`를 받아 동작해야 하므로 원장 없이 테스트된다.
- **PR4에서 절대 하지 않는 것**: CLI. 라이브러리 API로만 검증한다.
- **PR5는 문서를 포함**한다(README·ARCHITECTURE·RUNBOOK). 도구는 문서가 없으면 완성되지 않다.

---

## 14. 수용 기준 (Definition of Done)

**기능**
- [ ] 6슬롯 파서가 영/한 헤더·마크다운·펜스·JSON을 읽는다.
- [ ] 7종 토큰이 정규화 값으로 일치하고, 단위·표기 차이를 흡수한다.
- [ ] C001~C024가 모두 구현되었고 `policy explain`이 각각을 설명한다.
- [ ] 소실은 **보호 구간 + 비율**로 동작한다(모든 토큰 요구 금지).
- [ ] from-scratch·연속 압축·동일 요약 루프가 원장 기반으로 판정된다.
- [ ] `0/10/20/2/1/130` 종료 코드가 실제로 나온다.
- [ ] `export-bridge` 4종이 각 스키마대로 나오고, `bridge-mem` 키 집합이 상대 계약과 일치한다.
- [ ] `--waive` 후에도 D09가 정상 통과한다(`effective_severity`).
- [ ] `check`가 기록 전에 체인 테일을 검증하고, 원장 교체·꼬리 삭제를 `C024(chain_broken)`으로 막는다.
- [ ] 같은 입력 재실행이 **원장에서 복원한** 기존 verdict를 낸다(정책이 바뀌어도).

**신뢰성**
- [ ] `verify-chain`이 변조·삭제·구멍을 잡고, `partial`을 통과로 숨기지 않는다.
- [ ] append-only 트리거가 UPDATE/DELETE를 거부한다.
- [ ] 같은 입력·같은 정책·같은 원장 → 같은 리포트 바이트.
- [ ] 모든 DB 연결이 종료 후 닫혀 있고, Windows에서 DB 파일 삭제가 가능하다.

**경계**
- [ ] 네트워크·서브프로세스·LLM 호출 0건(`grep -R "subprocess\|urllib\|socket\|eval(" compaction_gate/` 공백).
- [ ] 원문 텍스트가 원장·리포트에 없다(sha·토큰만).
- [ ] 미리보기의 제어·bidi·이미지 문법이 무력화된다.
- [ ] 기존 13개 도구 파일이 **한 줄도** 바뀌지 않았다.

**품질**
- [ ] 테스트 307개 green(Linux·Windows).
- [ ] `selftest` 10/10, `doctor` FAIL 0.
- [ ] `README.md`가 §1.7 목차를 따른다.
- [ ] `docs/ARCHITECTURE.md`에 파이프라인·ER·상태도가 있다.
- [ ] 외부 패키지 0, `pyproject`의 `dependencies = []`.

---

## 15. 한계·후속

### 15.1 한계 (README에 그대로 적는다)

1. **의미 보존을 판정하지 않는다.** "요약이 원문과 같은 뜻인가"는 임베딩·LLM 없이 답할 수 없다. 이 도구는 구조·토큰·근거·반복만 본다.
2. **압축을 하지 않는다.** 요약이 없다면 이 도구는 할 일이 없다.
3. **토큰은 근사다(±40%).** 실측은 `--tokens-before/--tokens-after`로만 들어간다.
4. **한국어 미탐이 있다.** 형태소 분석이 없어 이중 부정·완곡·어미 변화를 놓친다. 어휘 목록은 넓게 잡았지만 우회 표현은 못 잡는다.
5. **n-gram 임계(0.34)는 캘리브레이션 전 값이다.** 실제 요약 5~10건으로 재조정해야 한다(§15.3).
6. **GOAL 검사는 근사다.** 턴 경계를 모르므로 원문 앞 2,000자와 비교한다.
7. **원장 우회는 막지 못한다.** append-only 트리거는 도구를 통한 변경만 막고, `sqlite3`로 트리거를 지우고 고치는 공격은 `--expect-head`로만 잡힌다.
8. **체인은 서명이 아니다.** DB 전체를 재작성하면 유효한 체인이 만들어진다.
9. **cp949는 기본 거부.** 한국 Windows 로그는 `--allow-cp949`가 필요하다.
10. **`store_text=on`은 요약 텍스트를 원장에 남긴다.** 공유 원장은 요약 공유다.
11. **`OPEN`·`DECISIONS` 경계는 모델의 해석에 달렸다.** 같은 항목이 두 슬롯에 나뉘면 C014·C021이 다르게 판단할 수 있다. 완화: §5.5.1 경계 표 + `C021`은 슬롯 이동을 이월로 인정 + `C014`는 OPEN 쌍을 WARN으로 낮춤(V26). 그럼에도 **잘못 분류된 요약은 잘못된 신호를 낸다** — 슬롯 분류 자체를 판정하지는 않는다.
12. **메모리 상한은 입력의 20~50배**다(4MiB 원문 → 수십 MB). 그 이상은 상한을 낮춰야 한다. n-gram 지수는 `limits.max_ngram_chars`(2MiB)로 자른다.
13. **복합 금액 표기는 거짓 소실을 낼 수 있다.** `1억 2,300만`은 두 토큰이고 `123,000,000원`은 한 토큰이므로, 요약이 합성 표기로 바꾸면 C005가 2건 난다. 원 표기를 유지하거나 `--protect-term`을 쓴다(§5.4 C005 오탐 방어 ④).
14. **원장 prev는 3슬롯만**이다(CONSTRAINTS·DECISIONS·OPEN). C023 similar가 `--prev` 없이 돌면 3슬롯 비교라 약하다(§7.5).
15. **`check`의 체인 검증은 테일뿐**이다(`limits.chain_verify_tail`). 오래된 구간의 변조는 `verify-chain --full`(또는 CI의 주기 실행)로만 잡힌다.

### 15.2 후속 후보 (이번 범위 아님)

| 후보 | 이유 | 전제 |
|---|---|---|
| `--format claude-code` 어댑터(하네스 압축 로그 직접 읽기) | 호출자가 요약 파일을 만드는 단계를 없앨 수 있다 | 하네스 로그 포맷 공개 필요(미확인) |
| 요약 diff 뷰(`diff --prev`) | "무엇이 사라졌나"를 사람이 바로 본다 | `store_text` 유지 필요 |
| `--emit-prompt`(수리용 재요약 프롬프트) | 모델이 고칠 수 있게 | **판정과 생성을 분리**해야 하므로 별도 도구가 맞다 |
| L0~L3 계층 검사 | 장기 기억과 압축의 경계 | `mem-intake`와 역할 분담 선행 |
| 과거 DECISIONS 재등장 탐지 | 오래된 결정이 되살아나는 모순 | 이전 요약 원문 보관(개인정보) 비용 |
| 다국어(일본어·중국어) 금지 어휘 | 사용자 환경 | 수요 확인 |

### 15.3 캘리브레이션 계획 (구현 직후)

1. **실제 압축 산출물 5~10건**을 모아 `check --explain --json`을 돌린다(사용자 저장소의 `memory/history`·세션 로그에서 **사용자 허락**을 받아).
2. **코드별 발화 빈도**를 본다. C019·C006이 30% 넘으면 임계가 너무 낮다(바꿔쓰기를 처벌). C019는 `evidence_kinds` 분포를 함께 봐서 `char`/`syll`/`word` 중 어느 지수가 오탐을 만드는지 가른다.
3. **사람 라벨**: 각 finding을 "진짜 손실/오탐"으로 라벨해 **정밀도**를 낸다. 목표: BLOCK 정밀도 ≥ 0.9.
4. **BLOCK이 0건인 요약이 80% 이상**이어야 게이트가 의미를 갖는다(항상 빨간불이면 무시된다).
5. 조정한 값은 **정책 파일로** 두고 `policy diff`로 이력을 남긴다(코드 상수 금지). 임계가 셋(`min_ngram_coverage`·`min_syllable_coverage`·`min_word_coverage`)이므로 **한 번에 하나만** 바꾸고 `policy diff`로 전후를 남긴다.

---

## 부록 A. 루트 CI 패치 (구현 시 적용)

> `repos/agent-toolkit/.github/workflows/ci.yml`에 **3곳**을 추가한다. `@stew0927-bot` GitHub App에 `workflows` 권한이 없으므로 푸시는 사용자 브라우저 세션으로 한다(저장소 관례). 이 단계에서는 **패치 내용만** 적는다.

### A.1 도구 목록(TOOLS)

```diff
          TOOLS = [
              "cron-guard",
              …
              "hobble-audit",
+             "compaction-gate",
          ]
```

- 같은 파일의 주석 "13개 도구"를 **"14개 도구"** 로 고친다(2곳: 헤더 주석, `workflow_dispatch` reason 문자열).

### A.2 Selftest / doctor case

```diff
            hobble-audit)
              python -m hobble_audit selftest
              python -m hobble_audit --db "$db" init --root .
              python -m hobble_audit --db "$db" doctor --root .
              ;;
+           compaction-gate)
+             python -m compaction_gate selftest
+             python -m compaction_gate --db "$db" init --root .
+             python -m compaction_gate --db "$db" doctor --root .
+             ;;
```

- `doctor`는 원장이 `empty`면 WARN만 내고 exit 0이다 — `init`을 먼저 하므로 `ours`가 된다.
- `--root .`는 `working-directory: compaction-gate` 기준이다.

### A.3 루트 README 표 · 설명 문단

```diff
 | [`hobble-audit/`](hobble-audit/README.md) | … | `python -m unittest discover -s tests` (380) |
+| [`compaction-gate/`](compaction-gate/README.md) | 세션 압축 요약의 6슬롯·토큰 보존·줄 근거·병합/루프 판정 + SQLite WAL 원장·해시 체인 (stdlib only) | `python -m unittest discover -s tests` (307) |
```

- 49줄의 "selftest/doctor가 있는 도구" 목록에 `compaction-gate selftest + init + doctor`를 추가한다.

### A.4 정합성 점검

- `pick tools`는 `parts[0] in TOOLS`로 판정한다. `compaction-gate/docs/PLAN.md`만 바뀌어도 **그 도구만** 선택된다(좋다).
- Windows 러너에서 `python -m compaction_gate`가 동작해야 한다(`__main__.py` 필수).
- `$RUNNER_TEMP` 경로에 공백이 있을 수 있으므로 모든 인자를 따옴표로 감싼다(이미 그렇게 되어 있다).

---

## 부록 B. `compaction_gate/data/policy.default.json` (전문)

```json
{
  "policy_version": 1,
  "name": "default",
  "slots": {
    "required": ["GOAL", "CONSTRAINTS", "PROGRESS", "DECISIONS", "OPEN", "NEXT"],
    "required_non_empty": ["GOAL", "NEXT"],
    "strict_order": true,
    "allow_alias_headings": true,
    "max_lines_per_slot": 40
  },
  "limits": {
    "max_source_bytes": 4194304,
    "max_summary_bytes": 524288,
    "max_line_chars": 4000,
    "max_summary_lines": 2000,
    "max_terms_per_kind": 5000,
    "max_findings": 500,
    "max_quote_chars": 400,
    "max_protect_regex_chars": 200,
    "regex_budget_ms": 2000,
    "max_preview_chars": 160,
    "max_pairs": 10000,
    "max_prohibitions": 200,
    "max_prohibition_sentence_chars": 400,
    "max_core_tokens": 8,
    "max_similarity_chars": 20000,
    "max_ngram_chars": 2097152,
    "chain_verify_tail": 200,
    "max_history_last": 1000
  },
  "terms": {
    "kinds": ["money", "number", "date", "path", "url", "command", "id"],
    "reference_year": null,
    "include_bare_numbers": true,
    "min_number_digits": 1,
    "path_extensions": [
      ".py", ".md", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".db",
      ".sql", ".txt", ".log", ".csv", ".tsv", ".sh", ".cmd", ".bat", ".ps1",
      ".hwp", ".hwpx", ".pdf", ".xlsx", ".docx", ".html", ".js", ".ts"
    ],
    "commands": [
      "git", "gh", "python", "python3", "py", "pip", "pip3", "pytest", "unittest",
      "npm", "npx", "pnpm", "yarn", "node", "deno", "bun", "cargo", "rustc",
      "go", "make", "cmake", "docker", "docker-compose", "kubectl", "curl", "wget",
      "ssh", "scp", "rsync", "bash", "sh", "zsh", "pwsh", "powershell",
      "cd", "ls", "cp", "mv", "rm", "mkdir", "chmod", "chown", "systemctl"
    ]
  },
  "evidence": {
    "min_quote_chars": 4,
    "ngram_n": 5,
    "min_ngram_coverage": 0.34,
    "min_word_coverage": 0.55,
    "min_syllable_coverage": 0.5,
    "ngram_kinds": ["char", "syll", "word"],
    "term_min_coverage": 0.15,
    "min_identifiers": 2,
    "unevidenced_warn_ratio": 0.10,
    "unevidenced_block_ratio": 0.25,
    "slots_exempt_ngram": ["NEXT"],
    "goal_scan_chars": 2000,
    "goal_min_overlap": 0.12,
    "goal_min_tokens": 5,
    "min_content_tokens": 3,
    "conflict_min_shared": 2,
    "next_goal_similarity": 0.9
  },
  "loss": {
    "protect_tail_chars": 8000,
    "protect_tail_ratio": 0.0,
    "protect_head_chars": 2000,
    "protect_prohibition": true,
    "critical_patterns": [
      "확정", "마감", "기한", "결정", "약속", "금액", "예산", "계약", "결제", "환불", "서명", "배포"
    ],
    "critical_window_chars": 200,
    "protect_kinds": ["money", "date", "path", "number"],
    "warn_lost_ratio": {
      "money": 0.25, "number": 0.5, "date": 0.25, "path": 0.25,
      "url": 0.5, "command": 0.5, "id": 0.5
    },
    "block_when_protected": true,
    "max_block_terms": 20,
    "approx_downgrade": true
  },
  "prohibition": {
    "ko_markers": [
      "절대", "결코", "금지", "하지 마", "하지마", "하지 말", "하지 말것", "하지 말 것",
      "안 돼", "안돼", "안 됨", "안됨", "불가", "금한다", "피해야"
    ],
    "en_markers": [
      "never", "do not", "don't", "must not", "mustn't", "should not", "shouldn't",
      "no ", "prohibited", "forbidden", "avoid "
    ],
    "require_constraint_slot": true,
    "polarity_window_chars": 24,
    "same_rule_jaccard": 0.5,
    "min_core_tokens": 2,
    "strict": false,
    "hedge_suspicion": true,
    "hedge_markers": ["좋지 않다", "피하는 편이", "권장하지 않는다", "바람직하지 않다", "지양", "삼가", "자제", "better not", "avoid", "not recommended", "discouraged"],
    "double_negation": ["하지 않는 게 아니라", "안 하는 게 아니라", "금지가 아니다", "허용하지 않는 것은 아니다", "not that you cannot", "it is not banned"]
  },
  "merge": {
    "min_carry_ratio": 0.6,
    "block_carry_ratio": 0.0,
    "min_prev_items": 3,
    "same_item_jaccard": 0.4,
    "similarity_ngram": 5,
    "similarity_threshold": 0.98,
    "short_summary_chars": 200
  },
  "shape": {
    "max_ratio": 1.0,
    "min_ratio": 0.02,
    "min_source_tokens": 1000
  },
  "budget": {
    "window_tokens": 400000,
    "buffer_tokens": 13000,
    "max_consecutive": 3,
    "warn_consecutive": 2,
    "max_window_fill": 0.85,
    "enforce_premature": false
  },
  "tokens": {
    "ascii_chars_per_token": 4.0,
    "nonascii_chars_per_token": 1.5
  },
  "severity": {
    "overrides": {},
    "strict_escalate": ["C015", "C016", "C020", "C021", "C022"]
  },
  "privacy": {
    "store_text": true,
    "store_text_slots": ["CONSTRAINTS", "DECISIONS", "OPEN"],
    "store_source_text": false,
    "mask_preview": ["email", "phone", "long_hex", "secret"]
  }
}
```

- 이 파일의 `sha256`이 **기본 정책 해시**이고, `doctor` D11이 이 값을 기준선으로 쓴다.
- 주석을 넣지 않는다(JSON). 각 키의 의미는 §3.6 표가 정본이고 README가 인용한다.

---

## 부록 C. 어휘·정규식 정본

### C.1 `data/vocabulary.ko.txt` (금지·부정·완곡·이중부정·허용 표지)

```
# 한 줄에 하나. '#' 시작은 주석. 대소문자 무시 매칭.
# 섹션 표시가 없으면 [strong]이다. 섹션은 파일 안에서 한 번만 나온다.
# [strong] — 금지 규칙 추출용(강한 부정)
절대
결코
금지
금한다
하지 마
하지마
하지 말
하지 말 것
하지 말것
안 돼
안돼
안 됨
안됨
불가
허용하지 않는다
피해야
쓰지 마
쓰지마
남기지 마
지우지 마
# [hedge] — 완곡(판정 아님, prohibition_suspected 카운터에만)
좋지 않다
피하는 편이
권장하지 않는다
바람직하지 않다
지양
삼가
자제
곤란하다
# [dbl] — 이중부정 취소(허용으로 읽는다 → C013 POS)
하지 않는 게 아니라
안 하는 게 아니라
금지가 아니다
허용하지 않는 것은 아니다
금지하지 않는다
# [pos] — 허용 표지(C013 반전 판정)
해도 된다
허용
가능
괜찮다
```

### C.2 `data/vocabulary.en.txt`

```
# 섹션 없으면 [strong]
never
do not
don't
does not
doesn't
must not
mustn't
should not
shouldn't
may not
prohibited
forbidden
not allowed
avoid
no need to
no 
# [hedge]
better not
not recommended
discouraged
# [dbl]
not that you cannot
it is not banned
# [pos]
allowed
you may
it's fine to
ok to
```

> `no `는 뒤에 동명사가 오는 경우(`no pushing`)만 규칙이 된다 — `extract_prohibitions`가 후속 어절이 `-ing`인지 확인한다(아니면 무시).
> `avoid`는 `[strong]`과 `[hedge]`에 모두 나온다: `strict=false`면 어느 쪽도 규칙을 만들지 않고(의심 카운트만), `strict=true`면 `[hedge]`도 금지 표지가 된다. `load_vocabulary()`는 섹션별 집합을 만들고 **중복 제거**한다(같은 표지가 두 섹션에 있으면 `[hedge]`가 이긴다).

### C.3 `data/stopwords.ko-en.txt` (n-gram·core 토큰 제외)

```
# 한국어 조사·대명사·접속 (형태소 분석 없이 어절 단위로 걸러낸다)
은 는 이 가 을 를 에 에서 로 으로 와 과 도 만 의 및 등 그리고 하지만 그러나 그래서
그 이 저 것 수 있 하 되 시 고 며 면 서
# 영어 관사·전치사·접속
 the a an and or but of to in on at for with from by as is are was were be been
 this that these those it its we you they i he she not do does did have has had
# 메타 어휘(슬롯 헤더·불릿)
goal constraints progress decisions open next 목표 제약 진행 결정 열린 다음
```

- 불용어는 **core 토큰·식별자**에서만 제외한다. **문자 n-gram에는 쓰지 않는다**(문자 단위라 어절 경계가 없다).

### C.4 정규식 정본 (Python `re`, 줄 단위 적용)

> 모든 패턴은 `max_line_chars`(4,000자) 이하의 문자열에만 적용된다. `(?P<...>)` 이름은 구현에서 그대로 쓴다.

```python
# --- 헤더 ---
HEADER = re.compile(r"""
    ^\s{0,3}(?:\#{1,6}\s*)?(?:\*\*)?\s*\[?\s*
    (?P<slot>GOAL|목표|CONSTRAINTS?|제약(?:\s*조건)?|PROGRESS|진행(?:\s*상황)?|
             DECISIONS?|결정(?:\s*사항)?|OPEN(?:\s*QUESTIONS?)?|열린\s*질문|미해결|
             NEXT|다음(?:\s*단계)?)
    \s*\]?\s*(?:\*\*)?\s*:?\s*$
""", re.VERBOSE | re.IGNORECASE)

# --- 불릿·목록 번호 ---
BULLET = re.compile(r"^\s*(?:[-*•·]|\(?\d{1,2}[.)]\)?)\s+")

# --- 코드펜스 ---
FENCE = re.compile(r"^\s*(?:\x60{3}|~{3})")   # \x60 = 백틱(마크다운 펜스 문자를 코드 안에 그대로 두지 않는다)

# --- 금액 ---
MONEY = [
    ("KRW", re.compile(r"(?:₩|KRW\s?)\s?(?P<n>\d[\d,]*(?:\.\d+)?)")),
    ("KRW", re.compile(r"(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?P<u>천만|백만|만|억|천)\s?원")),
    ("KRW", re.compile(r"(?P<n>\d[\d,]*(?:\.\d+)?)\s?원")),
    ("USD", re.compile(r"(?:\$|USD\s?)\s?(?P<n>\d[\d,]*(?:\.\d+)?)")),
    ("USD", re.compile(r"(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?:달러|USD)")),
]
UNIT_MULT = {"천": 1000, "만": 10000, "백만": 1000000, "천만": 10000000,
             "억": 100000000}

# --- 숫자 ---
NUMBER = re.compile(r"(?<![\w.,])(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])")

# --- 날짜·시간 ---
DATE_ISO   = re.compile(r"\b(?P<y>20\d{2})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})\b")
DATE_KO    = re.compile(r"(?P<y>20\d{2})\s*년\s*(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일?")
DATE_KO_MD = re.compile(r"(?<![\d:])(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일")
DATE_SLASH = re.compile(r"(?<![\d/:])(?P<m>\d{1,2})/(?P<d>\d{1,2})(?![\d/:])")
TIME_HM    = re.compile(r"(?<!\d)(?P<H>[01]?\d|2[0-3]):(?P<M>[0-5]\d)(?!\d)")
DDAY       = re.compile(r"\bD(?P<sign>[+-])(?P<n>\d{1,3})\b")

# --- 경로 ---
PATH_SEP = re.compile(r"(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|[\\/])?(?:[\w.\-가-힣@+]+[\\/])+[\w.\-가-힣@+]+")
PATH_EXT = re.compile(r"(?<![\w/])[\w.\-가-힣@+]+\.(?:py|md|json|ya?ml|toml|ini|cfg|db|sql|txt|log|csv|tsv|sh|cmd|bat|ps1|hwp|hwpx|pdf|xlsx|docx|html|js|ts)\b", re.IGNORECASE)

# --- URL ---
URL = re.compile(r"https?://[^\s<>\"'`\)\]]+", re.IGNORECASE)

# --- 명령 ---
CMD_LINE     = re.compile(r"^\s*[$>]\s+(?P<c>.+?)\s*$")
CMD_BACKTICK = re.compile(r"`(?P<c>[^`\n]{1,200})`")

# --- 식별자 ---
ID_TICKET  = re.compile(r"\b(?P<p>[A-Z]{2,10})-(?P<n>\d{1,6})\b")
ID_HASHNUM = re.compile(r"(?<![\w#])#(?P<n>\d{1,6})(?!\d)")
ID_VERSION = re.compile(r"\bv(?P<v>\d{1,3}(?:\.\d{1,3}){1,3})\b")
ID_UUID    = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
ID_HEX     = re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
ID_HANDLE  = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{2,30}\b")

# --- 인용 ---
QUOTES = [
    re.compile(r'"([^"\n]{1,400})"'),
    re.compile(r"“([^”\n]{1,400})”"),
    re.compile(r"`([^`\n]{1,400})`"),
    re.compile(r"「([^」\n]{1,400})」"),
]

# --- 금지 표지(합성) ---
KO_NEG = re.compile(r"(?:절대|결코)?\s*[^.!?\n]{0,40}?(?:하지\s*마|하지\s*말|금지|안\s*돼|안\s*됨|불가|금한다)")
EN_NEG = re.compile(r"\b(?:never|do\s+not|don't|does\s+not|doesn't|must\s+not|mustn't|should\s+not|shouldn't|may\s+not|prohibited|forbidden)\b", re.IGNORECASE)
EN_NO_ING = re.compile(r"\bno\s+(?P<v>[a-z]+ing)\b", re.IGNORECASE)

# --- 문장 경계 ---
SENTENCE_END = re.compile(r"(?<=[.!?。？！])\s+|\n")

# --- 마스킹 ---
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"\b0\d{1,2}-?\d{3,4}-?\d{4}\b")
HEX32 = re.compile(r"\b[0-9a-fA-F]{32,}\b")
# V13: 시크릿은 마스킹 + 토큰 추출 제외(모든 토큰 span 선점보다 먼저 '제외 구간'으로 표시한다)
SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|xox[bap]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16})\b")

# --- 미리보기 이스케이프 문자 클래스(정본, V13) ---
ESCAPE_CHARS = re.compile(r"[\x00-\x1f\x7f\x80-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
```

- **`MONEY` 순서 주의**: 단위 있는 패턴이 먼저 와야 `1,230,000원`이 `1,230,000`(숫자)로 먼저 잡히지 않는다. 구현은 `MONEY`를 나열 순서대로 시도하고, 성공한 span을 선점한다.
- `ID_HEX`는 **소문자만** 대상이다(`[0-9a-f]`). 대문자 hex는 대개 상수 이름이므로 제외.
- `DATE_SLASH`는 `12/11`뿐 아니라 `1/2` 같은 분수도 잡을 수 있다 → **앞뒤에 `/`·`:`가 없는 경우만** + 월·일 유효성 검사로 걸러낸다(그래도 남는 오탐은 `07/07` 같은 표현 — 손실 판정에서 `warn`에만 기여).
- 정규식은 **컴파일 시점에 한 번**만 만든다(줄마다 재컴파일 금지).

---

## 부록 D. 원장 ER·불변식

### D.1 ER (텍스트)

```
compaction_sessions 1 ──< compaction_runs >── 1 compaction_policies
        │                      │
        │ (parent_session_id)  ├──< compaction_slots
        └──(self)              ├──< compaction_terms
                               ├──< compaction_findings >──< compaction_overrides
                               └──< audit_events(run_id)
```

- `compaction_sessions.parent_session_id`는 자기 참조(사슬). `compaction_runs.prev_run_id`도 자기 참조(직전 압축).
- `audit_events.run_id`는 nullable(init·doctor·policy 이벤트).

### D.2 불변식 (테스트가 단언)

| # | 불변식 | 테스트 |
|---|---|---|
| I1 | `compaction_runs.verdict` = 해당 run findings의 **`effective_severity`** 최대값(V02) | T-LED-06, T-LED-25, T-SD-06 |
| I2 | `codes_json` = findings 코드의 정렬·중복제거 집합 | T-LED-06 |
| I3 | `consecutive` = 1 + 직전(또는 부모) consecutive | T-LED-09·10 |
| I4 | `(session_id, seq)` 유일 | T-MRG-09 |
| I5 | `seq`는 1부터 구멍 없이 | T-MRG-10 |
| I6 | `source_sha256`·`summary_sha256`는 64 hex | T-LED-01 |
| I7 | `audit_events.seq`는 1부터 구멍 없이, `prev_hash` 연결 | T-CHAIN-02·05 |
| I8 | `entry_hash` 재계산 일치 | T-CHAIN-03 |
| I9 | `compaction_overrides.original = 'BLOCK'`, `code NOT IN (C023,C024)`, `C022`는 `sub_code<>'consecutive'` | T-LED-11 |
| I10 | append-only 표에 UPDATE/DELETE 불가 | T-LED-11·12·13 |
| I11 | `slot_found <= 6`, `slot_required = 6`(기본) | T-LED-06 |
| I12 | `unevidenced_ratio` ∈ [0,1] | T-EVID-13~15 |
| I13 | `policy_sha256` = 해당 `policy_id`의 sha | T-LED-06 |
| I14 | `text_stored=0`이면 `text=''`이고, `store_text_slots` 밖의 슬롯은 항상 `text_stored=0` | T-LED-20, T-POL-15 |
| I15 | `(run_id, slot, line_no)`가 유일(V01) | T-LED-24 |
| I16 | `meta` 키 집합 고정·DELETE 불가·UPDATE는 `chain_len`·`tool_version`·`updated_at`만 | T-LED-11 |
| I17 | `waived=1`이면 `effective_severity='WARN'`이고 `effective_severity <= severity` | T-LED-25 |

### D.3 WAL·내구성

- `journal_mode=wal`, `synchronous=FULL`(쓰기 연결).
- `-wal`·`-shm` 파일은 커밋 후에도 남을 수 있다(정상). `prune`하지 않는다.
- 백업: `sqlite3 conn.backup(dest)` 또는 `VACUUM INTO 'x.db'`. **파일 복사는 하지 않는다**(WAL이 있으면 일관성이 깨진다).

---

## 부록 E. 구현자 체크리스트 (한 장)

**시작 전**
- [ ] 이 문서를 끝까지 읽었다(특히 §3.6 정책 키, §5.4 24규칙, §7.8 순서).
- [ ] `hobble-audit/docs/PLAN.md`의 구조(모듈·런처·JSON·doctor/selftest)를 참고했다.
- [ ] `repos/agent-toolkit/`의 다른 도구를 **한 줄도** 바꾸지 않는다는 것을 안다.

**PR1**
- [ ] `models.py`에 내부 import 0. 모든 Enum이 `_StrEnum`.
- [ ] `CATALOG` 24개, import 시 자기검사.
- [ ] 정책 기본 JSON이 부록 B와 **문자 단위로** 같다.
- [ ] YAML 부분집합 문법 7규칙 구현, 위반은 줄 번호.

**PR2**
- [ ] 토큰 우선순위(url→…→number)와 span 선점.
- [ ] 금액 단위 환산·날짜 연도 추정.
- [ ] 금지 규칙에서 펜스·인용 제외, core 최소 2개.
- [ ] `blake2b` gram 해시(결정성).

**PR3**
- [ ] 근거 5단(QUOTED/TERM/NGRAM/EXEMPT/NONE)과 비율, NGRAM은 char·syll·word 3지수 중 max.
- [ ] 소실 = 보호 + 비율, finding 상한.
- [ ] C024가 나도 나머지 판정을 계속한다.

**PR4**
- [ ] DDL이 §4.1과 같고 트리거 17개·뷰 3개 포함. `compaction_slots` PK는 `(run_id, slot, line_no)`.
- [ ] `record_run` 한 트랜잭션, 멱등(unchanged는 `replay_report`로 복원), `effective_severity` 기록.
- [ ] 체인 = 길이 접두 8필드(`chain_version` 포함), §4.5 테스트 벡터 2개와 일치.
- [ ] 모든 연결 close(Windows 삭제 테스트).

**PR5**
- [ ] 7명령 + init/version, 종료 코드 표.
- [ ] `--json` 키가 §8.7 표와 일치.
- [ ] text 렌더가 바이트 고정.
- [ ] `selftest` 10, `doctor` 16.
- [ ] README·ARCHITECTURE·RUNBOOK.
- [ ] CI 패치 3곳(부록 A).

**마무리**
- [ ] 307 테스트 green(Linux·Windows).
- [ ] `grep -R "subprocess\|urllib\|socket\|eval(" compaction_gate/` → 0건(URI는 `Path.as_uri()`로 만들었다).
- [ ] `git status`에 `compaction-gate/` 밖 변경 0건(README·CI 패치는 부록 A 범위만).
