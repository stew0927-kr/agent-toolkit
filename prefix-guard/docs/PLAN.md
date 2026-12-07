# prefix-guard 구현 계획 (v1.1 확정 계약 — 감사 21건 반영)

> **한 줄**: 프롬프트 캐시의 비용은 "무엇을 보냈나"가 아니라 **"앞부분이 지난번과 같은가"** 에서 갈린다. `prefix-guard`는 프록시가 덤프한 **요청 스냅샷 JSONL**을 읽어 ① 요청 조립을 **결정론적 접두사 지문**으로 바꾸고 ② 연속 요청의 **첫 분기 지점**을 문자·라인·근사 토큰으로 짚고 ③ 캐시를 깬 **원인을 8종으로 분류**하며 ④ `usage`의 캐시 토큰을 **정규화해 히트율·재처리 손실**을 계산하고 ⑤ 요청 하나만으로도 위험한 조립(동적 타임스탬프·비정렬 도구·최소 토큰 미만)을 **린트**한다. 표준 라이브러리만, 네트워크 0, 오프라인.
>
> 근거: `downloads/threads_20261205_1.md` §1(1#1 "프롬프트 캐시는 접두사 계약" — @choi.openai, 2026-01-23, OpenAI·Anthropic 공식 문서로 교차검증), 2026-12-05 순위 평가 `rank_4.md` 4위(87점)·`rank_1.md` 6위(75점)·`rank_3.md` 11위(78점)·`rank_5.md` 12위(59점)·`rank_2.md` 15위(44점). 공통 지적은 **"규칙은 무료지만 요청 스냅샷 배선이 프로젝트 밖에 있다"** 이며, 이 계획은 그 배선을 **입력 형식 계약**으로 고정하는 것으로 받아들인다(§0.7).
>
> 배치 위치(나중에 이관): `/workspace/repos/agent-toolkit/prefix-guard/` — 11번째 도구.
>
> **이 문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 함수 시그니처·상태 전이·오류 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 코드를 먼저 고치지 말고 이 문서를 고친 뒤 커밋 메시지에 근거를 남긴다. 구현이 끝나면 이 파일을 `prefix-guard/docs/PLAN.md`로 복사한다.
>
> **v1.1 개정 내역** (2026-12-08): `downloads/audit_plan_prefix_guard.md`의 **치명 5건·중대 16건·경미 18건을 모두 처리**했다. 대응표는 **§0.8**.
>
> - **골든 지문 11개는 값이 바뀌지 않았다**(§4.5). 바뀐 것은 ① 도구 `type` 보존(M4) ② 이미지 파트 키 보존(M5) ③ 정렬 텍스트의 제어문자 이스케이프(M8) ④ 사다리 순서 — 설정을 메시지 **앞**으로(C3) ⑤ `canonical_only` 경로 신설(M2) ⑥ TTL 후처리 순서 고정(C4) ⑦ 기본 시간대를 `datetime.timezone.utc`로(C2) ⑧ §7.9·S02·S04·부록 C를 **1,024토큰 이상 픽스처로 재측정**(C5)이다.
> - `RENDER_VERSION`은 **`PG-R1` 그대로**다. 아직 구현이 없으므로 이 개정이 곧 R1의 첫 정의다(구현 후 규칙을 바꾸면 `PG-R2`).
>
> **실측**: 핵심 알고리즘 3개(두 렌더·분기 스캔·토큰 가산)는 계획 단계에서 전사 구현해 돌렸다. v1.1의 모든 수치는 **`scratch/pg_probe/v11_verify.py`**가 재현한다(출력: `scratch/pg_probe/v11_verify.out`, 35개 단언 전부 통과). 골든 재현 스크립트는 `scratch/pg_probe/reproduce_golden.py`, 초기 측정은 `scratch/pg_probe/probe_final.py`다. **v0(초안)은 폐기된 설계 하나를 실측으로 잡아냈다** — 블록을 바깥 길이 헤더로 감싸면 append-only에서도 접두 보존이 깨져 첫 분기가 항상 블록 시작이 된다(§4.1).
>
> **읽는 순서(구현자)**: §0(결정·비범위) → §3(데이터 모델) → §4(렌더·지문, **골든**) → §7(분류 사다리) → §11(CLI 계약) → §15(테스트) → 부록 A(CI). §5·§6·§8·§9·§10은 해당 모듈을 쓰기 직전에 읽는다.
>
> **지금 하지 않는 것**: `/workspace/repos/agent-toolkit/` 안에 어떤 파일도 만들지 않는다. 이 계획서만 `/workspace/downloads/plan_prefix_guard.md`에 쓴다. CI 연결은 부록 A의 **패치 블록**으로만 전달한다(`@stew0927-bot`에 workflows 권한이 없어 푸시 불가 — USER.md 각주 22·23).

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| G1 | 요청 스냅샷 JSONL 한 줄 = 요청 1건. **미지 키·미지 content 파트를 버리지 않고** 렌더에 포함한다(조용한 누락 없음) | `snapshot.parse_line`, `canon.render_*` |
| G2 | 접두사 지문은 `tools → system → messages` 순서의 **결정론적 렌더** 위에서 계산된다. 같은 요청은 키 순서·로캘·플랫폼과 무관하게 **언제나 같은 지문**을 낸다 | `canon.fingerprints` |
| G3 | 연속 요청의 **첫 분기 지점**을 문자 오프셋(정확)·라인·근사 토큰(구간)으로 낸다 | `compare.locate` |
| G4 | 캐시 파괴 원인을 **8종**(`tools-order`·`system-edit`·`mid-insert`·`model-switch`·`compaction`·`settings-mutation`·`below-min-tokens`·`ok`) + 보조 2종(`ttl-expiry`·`unknown`)으로 분류한다. 사다리는 결정론적이고 **모든 쌍이 정확히 하나**의 원인을 받는다 | `compare.classify` |
| G5 | `usage`를 OpenAI·Anthropic 양쪽에서 **같은 의미**로 정규화한다(Anthropic의 `input_tokens`는 캐시 토큰을 **제외**한다 — 이 차이를 흡수) | `snapshot.normalize_usage` |
| G6 | 미스 1회의 **재처리 토큰·금액**을 단가표로 계산한다. 금액은 **정수 나노달러** | `loss.estimate_loss` |
| G7 | 요청 **하나만으로** 위험한 조립을 지적한다(동적 값의 위치·도구 비정렬/중복/스키마·최소 토큰 미만·중간 지시) | `lint.lint_snapshot` |
| G8 | 감사 로그는 **append-only JSONL**이며 **프롬프트 원문을 담지 않는다**(해시·길이·수치·이름만) | `audit.AuditWriter` |
| G9 | 손상·악성 입력은 기본 **fail-closed**(exit 4). `--on-invalid skip`은 `--max-skip` 상한과 함께만 동작한다 | `snapshot.iter_records`, `cli` |
| G10 | 대용량은 **스트리밍**이다. 라인 리더에 상한이 있고, 메모리는 "세션 수 × 마지막 접두 크기"에 비례한다 | `snapshot.LineReader` |
| G11 | `diff`는 두 요청을 블록 단위로 비교하고 **CI 게이트**로 쓸 수 있다(접두가 깨지면 exit 3) | `cli.cmd_diff` |
| G12 | `selftest`(S01~S05)와 `doctor`(D01~D14)가 설치·네트워크 없이 자기 상태를 증명한다 | `selftest.py`, `doctor.py` |
| G13 | Windows/Linux 동일 동작: UTF-8 파이프 재설정, `newline="\n"`, CRLF 입력 허용, `Z` 타임스탬프 3.10 호환 파싱, 경로 구분자 중립, **`tzdata` 없는 Windows에서도 naive `ts` 해석이 죽지 않는다**(기본 `datetime.timezone.utc` 객체 사용, `ZoneInfo`는 사용자가 이름을 줄 때만) | `cli`, `snapshot`, §6.3, §13 |
| G14 | 종료 코드가 뜻을 갖는다: **0 정상 · 1 사용법 · 2 내부 · 3 게이트 실패 · 4 입력 · 5 저장/IO · 6 환경(doctor FAIL) · 7 selftest · 130 SIGINT** | `errors.py` |

### 0.2 이 도구가 하지 않는 일 (명시적 비범위)

- **프록시·SDK 래퍼가 아니다.** 프로바이더를 호출하지 않고, 요청을 가로채지 않는다. 스냅샷 파일을 **읽기만** 한다. 스냅샷을 만드는 배선은 이 도구 밖이며, 이 계획은 그 **출력 형식**만 계약으로 고정한다(§6).
- **토크나이저가 아니다.** `tiktoken`·`transformers`를 쓰지 않는다. 토큰 수는 **문자 기반 근사 + 구간**이며, 정확한 수는 `usage`(관측)에서 온다.
- **청구서가 아니다.** 단가표가 틀리면 금액도 틀린다. 이 도구의 목적은 **손실의 크기와 원인**을 드러내는 것이고, 금액은 상대 비교용 추정이다.
- **캐시를 켜고 끄지 않는다.** 관찰자다. `cache_control`·`prompt_cache_options`를 만들지 않는다.
- **의미 캐시(`cacheguard`)가 아니다.** 임베딩 유사도·오답 히트는 범위 밖이다(별도 도구).
- **렌더링 엔진의 복제가 아니다.** 프로바이더가 만드는 토큰 템플릿을 재현하지 않는다. 우리 렌더는 **구조적 근사**이며, 그래서 §7.7의 **화해(reconciliation)** 로 "정적 예측 vs 관측 `usage`"를 대조한다.
- **웹 UI·대시보드가 아니다.** 출력은 텍스트/Markdown/JSON 한 번이다.

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **스냅샷(snapshot)** | 프록시가 남긴 요청 1건의 JSON 객체. `ts`·`session_id`·`model`·`system`·`tools`·`messages`·`settings`·`usage` |
| **세션(session)** | 같은 `session_id`의 스냅샷 열. 시간 순으로 정렬해 쌍을 만든다 |
| **쌍(pair)** | 세션 안에서 인접한 두 스냅샷 `(prev, cur)`. `prev`는 `seq-1` |
| **접두사(prefix)** | 프로바이더가 캐시 키로 쓰는 앞부분. 이 도구는 `tools → system → messages` 순서로 모델링한다(Anthropic 문서의 계층, OpenAI 문서의 "개발자 메시지·도구 정의·이력"과 일치) |
| **정규 렌더(canonical render)** | 원소 단위 **길이 프레이밍**으로 만든 주입 불가능한 문자열. **지문 전용** |
| **정렬 텍스트(aligned text)** | 길이 헤더 없이 `도구 → 시스템 → 메시지`를 이어 붙인 문자열. **접두 보존 판정·오프셋 전용** |
| **지문(fingerprint)** | 렌더 문자열의 SHA-256 앞 32 hex(128비트). `PG-R1\n` 접두를 preimage에 넣어 렌더 버전을 고정한다 |
| **첫 분기(first divergence)** | 두 정렬 텍스트가 처음 달라지는 문자 위치. **항상 `prev` 기준 오프셋** |
| **원인(cause)** | 쌍이 캐시를 깬 이유. §7.1 사다리로 하나만 정해진다 |
| **재처리 손실(lost tokens)** | `prev` 접두 중 캐시로 재사용되지 못하고 다시 처리되는 토큰. `prev_prefix_tokens - matched_tokens` |
| **미형성(never formed)** | 접두가 최소 캐시 토큰 미만이라 **캐시가 아예 만들어지지 않는** 상태 |
| **화해(reconciliation)** | 정적 예측(깨짐/유지)과 관측 `usage.cached`를 대조해 `consistent`·`unexplained-miss`·`partial-hit`·`unknown`으로 판정 |
| **감사 로그(audit)** | `run`/`request`/`session`/`run_end` 4종 레코드의 append-only JSONL |

### 0.4 설계 원칙 8개

1. **지문이 계약이다.** 렌더 규칙이 곧 캐시 키 모델이다. 규칙을 바꾸면 `RENDER_VERSION`을 올리고, 옛 지문과 비교하지 않는다.
2. **두 렌더를 섞지 않는다.** 해시는 정규 렌더, 오프셋은 정렬 텍스트. 한쪽으로 다른 쪽을 대신하지 않는다(§4.1 실측).
3. **오프셋은 정확히, 토큰은 구간으로.** 문자 오프셋은 추정하지 않는다. 토큰은 `lower ≤ point ≤ upper`를 항상 만족한다.
4. **원인은 사다리로, 모르면 `unknown`.** 추측으로 단정하지 않는다. `unknown`은 게이트에서 실패로 취급한다(fail-closed).
5. **원문을 저장하지 않는다.** 감사 로그·리포트·finding 메시지에 프롬프트 텍스트를 넣지 않는다. 스니펫이 필요하면 `--include-snippets`를 명시하고 **마스킹**한다.
6. **입력은 스트리밍, 실패는 fail-closed.** 손상 행 하나가 조용히 사라지면 그 뒤 모든 쌍이 틀어진다. skip은 상한과 함께만.
7. **정적 예측을 관측과 화해시킨다.** "깨졌다"고 말했는데 `cached`가 높으면 우리 모델이 틀린 것이다. 그 사실을 리포트에 남긴다.
8. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, `assert` 없음, 라이브러리 코드에 네트워크·서브프로세스 없음.

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (반대안을 버린 이유) |
|---|---|---|
| **D1** | **상태 없는 코어 + JSONL 감사 로그.** SQLite를 쓰지 않는다 | ① Windows에서 락·손상·마이그레이션이 곧 운영 부담 ② 감사 로그는 `tail`·`jq`·`git diff`로 읽히는 것이 값 ③ 스냅샷 파일이 이미 원장이며, 분석은 언제든 재현 가능. (SQLite 인덱스는 §18 후속) |
| **D2** | **정규 렌더(해시)와 정렬 텍스트(오프셋) 분리** | 하나로 합치면 append-only에서 접두 보존이 깨지거나(길이 헤더) 오프셋이 부정확해진다(헤더 없음). 둘 다 필요하다 — 부록 E `v1 결함` |
| **D3** | **오프셋 = 공통 접두 스캔 + 앵커 probe.** `difflib`는 `--unified` 표시에만 | `SequenceMatcher`는 `autojunk=True`가 긴 반복 문자열에서 실제 분기를 건너뛴다(부록 E: 192k에서 100,000자 매치만 보고 나머지를 junk로 처리). 스캔은 5.8ms로 20배 이상 빠르고 오프셋이 정확하다 |
| **D4** | **토큰 = 스크립트 혼합 문자 추정 + 구간 필수** | tiktoken은 외부 의존. 정확도 대신 **오차 범위를 계약**으로 공개하고, 최소 토큰 판정은 3치(`yes`/`no`/`indeterminate`)로 한다 |
| **D5** | **금액 = 정수 나노달러**(`1 USD = 1e9 nano`) | 부동소수 합산 오차 제거. budgetctl과 같은 단위 규약 |
| **D6** | **감사 로그 = 4종 레코드 JSONL, 런 프레이밍 포함** | 중간 실패한 런을 `run_end` 부재로 식별하고 `report`가 기본 제외한다(부분 결과를 완전한 결과로 오인하지 않게) |
| **D7** | **원인 사다리 순서 = "캐시키 구성요소 먼저, 그다음 접두 순서"**(모델 → 설정 → 도구 → 시스템 → 메시지) | 모델·설정은 **접두 블록이 아니라 캐시 키 구성요소**다(§4.5). 이 둘을 접두 순서 사이에 끼워 두면, 정상 append(접두 보존)가 설정 변경을 먼저 `ok`로 삼켜 `settings-mutation`이 실트래픽에서 도달 불가능해진다(감사 C3). 접두 블록끼리는 여전히 "앞에서 깨진 블록이 손실을 지배"한다 |
| **D8** | **압축/중간삽입 구분 = 메시지 해시 정렬 + 크기 비율 + 마커** | 해시 정렬만으로는 "여러 메시지 → 요약 1개"를 못 잡고, 크기만으로는 편집을 압축으로 오판한다. 셋을 AND/OR로 조합하고 `confidence`를 낸다 |
| **D9** | **`below-min-tokens`는 3치 판정** | 근사 구간이 최소치를 걸치면 단정할 수 없다. 단정 대신 `indeterminate` + 경고 |
| **D10** | **게이트 기본 `--fail-on error`** | 기본이 `warning`이면 CI가 시끄러워져 규칙이 꺼진다. README는 `--fail-on warning`을 권장값으로 안내 |
| **D11** | **`diff`는 접두가 다르면 exit 3** | "두 요청의 캐시 키가 같은가"를 셸에서 묻는 것이 이 도구의 가장 짧은 사용법 |
| **D12** | **이름 `prefix-guard` / 모듈 `prefix_guard` / 오류 접두 `PG-`** | 저장소 규약(폴더=도구, 하이픈 이름, 언더스코어 모듈) |

### 0.6 원문과 갈라지는 지점 4개 (모두 의도적)

1. **원문 예시는 `sha256(system + tools_json)`로 접두를 지문한다.** 여기서는 **원소 단위 길이 프레이밍 + 블록 태그**를 쓴다. 이유: 단순 연결은 경계 이동에 취약하다 — `tools=["ab","c"]`와 `["a","bc"]`가, 블록 태그가 없으면 `system` 끝과 `messages` 시작이 같은 문자열을 낼 수 있다. 프레이밍은 그 충돌을 구조적으로 없앤다(부록 E 1행).
2. **원문은 `difflib.SequenceMatcher`로 분기 지점을 찾는다.** 여기서는 **접두 스캔 + 앵커 probe**를 쓴다. 이유는 D3. `difflib`는 `--unified` 스니펫 표시에만 남긴다(입력 창을 4 KiB로 제한).
3. **원문은 지표를 `cached_tokens / input_tokens` 하나로 둔다.** 여기서는 **프로바이더별 정규화 + 4개 지표**(히트율·재처리 손실·미형성·화해)를 낸다. 이유: Anthropic의 `input_tokens`는 캐시 읽기·쓰기를 **포함하지 않는다**. 그대로 나누면 히트율이 1을 넘거나 0으로 보인다.
4. **원문은 "규칙 5개"를 사람이 지키라고 한다.** 여기서는 그 규칙을 **린트 20개 + CI 게이트**로 옮긴다. 사람이 지키는 규칙은 지켜지지 않는다.

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **요청 스냅샷을 얻는 배선은 이 도구 밖에 있다.** 2026-12-05 평가 5개가 모두 이 점을 감점했다. 이 계획은 **형식 계약**(§6.1)과 **한 줄 덤프 예시**(부록 C.3)만 제공하고, 배선 자체는 `control-room`/`hermes_client` 쪽 후속으로 남긴다. 배선이 없으면 이 도구는 **손으로 만든 스냅샷으로만** 돌아간다(selftest가 그 경로를 덮는다).
2. **프로바이더 내부 렌더링·브레이크포인트 배치는 비공개다.** 우리 렌더는 구조 근사이며, 그래서 화해(§7.7)가 필수다. "지문이 같다"는 "캐시가 맞는다"의 **필요조건**이지 충분조건이 아니다.
3. **최소 토큰 수치는 모델별로 다르고 바뀐다.** 기본값은 OpenAI 1,024, Anthropic 1,024(Haiku 계열 2,048)로 두고 `--min-tokens`·`--min-tokens-model`로 덮는다. 문서 확인값이며 우리가 재측정한 값이 아니다.
4. **단가표는 예시값이다.** 실제 청구와 다를 수 있다. README·`doctor`가 그렇게 말한다.
5. **토큰 근사 오차는 ±40%로 본다.** 한글 1.5~2.6자/토큰, ASCII 2.6~5.2자/토큰 범위를 구간으로 잡았다. 이 구간은 **경험적**이며, `doctor`가 자기 환경에서의 실측 보정 방법을 안내한다.
6. **도구 순서가 캐시 키라는 근거는 공식 문서 서술**("tools는 이름·설명·스키마·순서·도구별 지시가 바뀌면 접두사가 달라진다")이다. 우리가 프로바이더에서 직접 재현한 것은 아니다.
7. **`ttl-expiry`는 관측 추론이다.** "접두 동일 + `cached==0` + 간격 > TTL"일 때만 의심한다. TTL 기본값(Anthropic 300초, OpenAI 1800초)도 문서값이다. 이 판정은 **화해가 먼저** 하고, 그 결과를 받아 후처리가 원인을 바꾼다(§7.1 순서 고정).

### 0.8 감사 대응표 (v1.0 → v1.1)

`downloads/audit_plan_prefix_guard.md`가 지적한 항목별 수정 위치다. 구현자는 이 표로 "지적이 실제로 닫혔는지" 확인한다.

| 감사 | 지적 | v1.1 수정 | 위치 |
|---|---|---|---|
| **C1** | `compaction/truncate`가 `IndexError` | `_compaction_marker`를 **계약으로 명문화**(범위 클램프, 빈 배열 False), 호출을 truncate/drop 판정 **뒤로** 이동. `test_compaction_truncate_empty_cur` 추가 | §7.5, §15.2 |
| **C2** | 기본 tz 경로가 `ZoneInfo` | 기본은 `datetime.timezone.utc` **객체**. `ZoneInfo`는 `--assume-tz`에 이름을 준 경우만, 실패 시 **+09:00 폴백 + `PG-W002`**. `doctor` D12·§13 W5 문구 동기화 | §6.3, §12.1, §13 |
| **C3** | `settings-mutation` 도달 불가 | 사다리를 `model → settings → tools → system → messages`로. D7 근거 문장 수정. `test_settings_change_alongside_append` 추가 | §0.5 D7, §7.1 |
| **C4** | `ttl-expiry` 후처리와 `reconcile` 모순 | **호출 순서 고정**: `classify`(후처리 없음) → `reconcile` → `ttl`이면 후처리가 `cause/matched/lost`만 덮어쓴다. `reconcile` 재호출 금지. E18을 **end-to-end**로 단언 | §2.1, §7.1, §7.7, §7.10 |
| **C5** | 표·selftest·부록 C가 below-min 규칙과 산술 불일치 | §7.9 표를 **접두 1,520토큰(`min_token_state=above`)** 픽스처로 재측정. S02/S04에 같은 정적 블록 명시. 부록 C를 1,471토큰 입력으로 재작성 | §7.9, §12.2, 부록 C, 부록 E |
| **M1** | `messages=[1]`에서 `AttributeError` | 정렬 렌더가 `normalize_message()`를 공유(정규화 1회). `parse_line` 5단계에 **원소 타입 검사**(`PG-I002`), P21 추가 | §4.4, §6.6, §6.8 |
| **M2** | `canonical_only` 생산 경로 없음 | `message_kind` 앞 두 분기 재작성 — 정규 해시 불일치면 `canonical_only=true`, `confidence=low`, `mid-insert/edit`. §4.1 "그 반대는 정상" 문장 교체 | §4.1, §7.5, §7.10 E9 |
| **M3** | E20이 허용오차와 충돌 | E20 문구를 "기대의 절반 **미만**(0 초과)"으로. 경계값 테스트 추가 | §7.10, §15.2 |
| **M4** | 도구 `type`이 버려져 지문 붕괴 | `_TOOL_KNOWN`에서 `type` 제거, **`function` 봉투가 있을 때만** `extra.pop("type")` | §4.2 |
| **M5** | 이미지 파트의 `source`·`cache_control` 탈락 | 이미지 파트는 **원본 키 보존** + `sha256`/`bytes` 추가. `_shrink`를 깊은 재귀로(중첩 `source.data`까지) | §4.2 |
| **M6** | severity 분모가 블록이라 과소평가 | 정렬 좌표로 `affected = len(prefix) - (block_start + offset)`. 예시 5개 재계산 | §8.3 |
| **M7** | `--min-tokens-model`이 유령 옵션, 순서 역전 | 순서 `--min-tokens > --min-tokens-model > 프로바이더 기본 > 이름 휴리스틱(Anthropic만)`. `Policy.min_tokens_model`과 CLI 옵션 추가 | §3.3, §5.3, §11.2 |
| **M8** | 정렬 텍스트 메시지 경계 주입 | `esc()`로 제어문자 6종을 `\x7f` + 2 hex로 이스케이프(역할·본문·시스템 모두). M2와 이중 방어 | §4.3, §4.4, §4.7 |
| **M9** | 집계 dataclass 필드 누락 | `Totals`·`AnalysisResult`·`InputStats` 확장. `test_json_shape_matches_dataclasses` 추가 | §3.4, §11.9, §15.2 |
| **M10** | `--repair-order`가 교차 스트림과 양립 불가 | **2-pass 모드**로 정의(1패스 색인, 2패스 재읽기). stdin과 조합 불가(`PG-U003`) | §2.2, §2.3, §6.7, §11.3 |
| **M11** | `run_id`가 창·필터·버전을 무시 | `args_fingerprint` = **유효 설정 전체** + `tool_version` + `render_version` + `rules_file`/`prices` 해시. `run.args`도 동일 | §10.2 |
| **M12** | 같은 실패에 세 코드, 경고가 exit 4 공간 | 열기 실패를 `PG-U002`(경로·권한) / `PG-S001`(읽는 중 `OSError`)로 분리. 경고 6종을 `PG-W0xx`로 이동하고 **예외로 올리지 않는다** | §2.4, §6.4, §14.2 |
| **M13** | 불변식이 없는 테스트를 가리킴, 커버리지 구멍 | I14·I17·I18 대상 테스트를 정식 추가 + 누락 7항목 테스트 배정. 총 **279개**로 재산정(교차검증 수정 회귀 31개 추가) | §3.5, §15.2 |
| **M14** | `--out` 임시 파일이 다른 볼륨 | `mkstemp(dir=target.parent)` + `fsync` + `os.replace`, 재시도 대상에 `OSError`(17/32/5) 포함, 실패 시 임시 파일 삭제 | §13 W3·W8, §14.2 |
| **M15** | `lint`의 JSONL 다중 레코드·쌍 규칙 미정의 | **쌍 규칙은 `analyze` 전용**으로 명시. `lint` 시놉시스에 게이트 옵션, `records`는 가변 | §11.4, §11.2, §11.9 |
| **M16** | OpenAI `cache_write` 시드와 "W=I" 충돌 | OpenAI 시드는 `cache_write: null`, **`null`이면 `W := I`**. §9.4·X10·§6.4 문구 통일 | §9.2, §9.4, §9.5, §9.6 |
| **m1** | `Divergence.block`에 opcode가 들어감 | `locate`는 `block=None`. `_line()` 정의 고정 | §7.2, §7.3 |
| **m2** | append/identical의 `msg_index=-1` | `msg_index=None`으로 통일 | §7.2, §7.5 |
| **m3** | `version`이 7번째인데 "6개" | "6개 + `version`"으로 표기 | §1, §1.6 |
| **m4** | 본문이 쓰는 옵션이 CLI 계약에 없음 | `--min-tokens-model`·`--settings-ignore`·`--normalize-nfc`·`--allow-symlink-out`·`--skip-corrupt` 추가, 시놉시스 동기화 | §11.2, §11.3, §11.4 |
| **m5** | JSON 필드명·`reasons` 형식 불일치 | §11.9에 **이름 대응표**와 `reasons` 문법 고정 | §11.9 |
| **m6** | P8 epoch 값이 문서 맥락과 불일치 | `1796696877000`으로 수정 | §6.8, 부록 E |
| **m7** | `PG-L109`를 경고 코드로 전용 | `PG-W007`(최소토큰 기본값 가정) 신설 | §5.3, §14.2 |
| **m8** | 화이트리스트 문자열에 `zipfile(금지)` 혼입 | 화이트리스트와 금지 목록 분리 | §15.2 |
| **m9** | `canon(default=repr)`이 지문을 비결정적으로 | `_canon_default()` 화이트리스트(`datetime`→ISO, `bytes`→hex, 그 밖 `<unrepresentable:TYPE>`) | §4.3 |
| **m10** | `run_id`에 렌더 버전 미반영 | M11에 포함 | §10.2 |
| **m11** | "파일의 첫 줄"인데 여러 런이 append | "**각 런의** 첫 줄" | §10.2 |
| **m12** | 파싱 전 `PG-U009` 검사 | 2단계에서 제거, `gate_failed`만 유지 | §11.3 |
| **m13** | 손실 단가의 모델 미지정 | **`cur.model`의 단가**를 쓴다. evidence에 두 모델의 단가 출처 | §9.4 |
| **m14** | `tools_set`이 "집합"인데 구현은 리스트 | 문서를 "정렬 리스트(중복 포함, 순서 무관)"로 정정(식은 그대로) | §3.3, §4.5 |
| **m15** | `a_msgs`가 문자 수 | `a_chars`/`b_chars`로 개명, `shrink_ratio`가 문자 비율임을 명시 | §7.5, §7.8 |
| **m16** | `doctor` 상태 어휘 두 벌 | `PASS/WARN/FAIL/SKIP` 한 벌 + 집계 `status`만 `ok/warn/fail`. D09는 `PASS` + `notes` | §12.1 |
| **m17** | `--raw`가 CI 로그에 원문을 남김 | `--raw`는 `--include-snippets` **동시 요구** + tty가 아니면 `PG-U003` | §11.5 |
| **m18** | `--min-severity`가 게이트를 끔 | 게이트는 **필터 전** 전체 finding으로 판정, 억제 수를 `reasons`에 `suppressed:` 항목으로 | §8.6, §11.3 |

> 감사의 **한계(L1~L8)** 중 L3·L5는 위 수정으로 기능이 되었고(M2·M8), L2·L7·L8은 §18.2에 한계로 남기고 §18.3 후속에 넣었다.

---

## 1. 저장소 구조

```
prefix-guard/
├── README.md
├── pyproject.toml
├── .gitignore
├── .gitattributes                     # 루트 규약의 최소 사본
├── bin/
│   ├── prefix-guard                   # POSIX sh 런처
│   └── prefix-guard.cmd               # Windows 런처 (python → py -3 폴백)
├── docs/
│   ├── PLAN.md                        # 이 문서(구현 후 복사)
│   ├── ARCHITECTURE.md                # 두 렌더·사다리·자원 수명 한 장
│   ├── CI-PATCH.md                    # 루트 ci.yml/README 패치 블록(부록 A)
│   └── RUNBOOK.md                     # "히트율이 떨어졌을 때" 절차
├── prefix_guard/
│   ├── __init__.py                    # __version__, 공개 API 재수출
│   ├── __main__.py                    # python -m prefix_guard
│   ├── models.py                      # dataclass·Enum (패키지 내부 import 없음)
│   ├── errors.py                      # 예외 계층·오류 코드·종료 코드 (models만)
│   ├── tokens.py                      # Counts, TokenEstimate, 증분 가산
│   ├── canon.py                       # 정규화·두 렌더·지문
│   ├── snapshot.py                    # LineReader, parse_line, usage 정규화
│   ├── compare.py                     # locate, classify, reconcile
│   ├── lint.py                        # 규칙 20개, Finding 생성
│   ├── pricing.py                     # PriceTable, nano 변환
│   ├── loss.py                        # 손실·절감·미형성 계산
│   ├── report.py                      # 집계·렌더(text/md/json)
│   ├── audit.py                       # AuditWriter/AuditReader (JSONL)
│   ├── doctor.py                      # D01~D14
│   ├── selftest.py                    # S01~S05
│   └── cli.py                         # argparse·6개 서브커맨드+`version`·종료 코드
├── tests/
│   ├── __init__.py
│   ├── support.py                     # snap()·write_jsonl()·run_cli()
│   ├── test_static.py
│   ├── test_tokens.py
│   ├── test_canon.py
│   ├── test_parse.py
│   ├── test_fingerprint.py
│   ├── test_compare.py
│   ├── test_lint.py
│   ├── test_pricing_loss.py
│   ├── test_audit.py
│   ├── test_report.py
│   ├── test_cli.py
│   ├── test_selftest_doctor.py
│   └── test_portability.py
└── reports/                           # selftest/doctor/analyze 산출물(커밋 안 함)
```

**규모 목표**: 소스 3,600~4,300줄, 테스트 2,600~3,100줄, 테스트 **279개**(§15.1).

### 1.1 모듈 의존 방향 (역참조 금지)

```
cli ─► selftest ─► doctor ─► (audit, report, pricing)
 │        │
 ├─► audit ─► report ─► loss ─► pricing ─► tokens
 │        │        │
 │        │        └─► compare ─► canon ─► tokens
 │        │                 │
 │        └─► snapshot ─────┴─► models ◄─ errors
 │
 └─► (모든 모듈) errors
```

- `models.py`는 **패키지 내부 모듈을 import하지 않는다**. `errors.py`는 `models`만 import한다.
- `tokens.py`는 `models`만, `canon.py`는 `models`·`errors`만 import한다. 파일·네트워크·시각을 모른다.
- 파일을 **쓰는 곳은 `audit.py`(감사 로그)와 `cli.py`(`--out`)뿐**이다. 읽기는 `snapshot.py`의 `LineReader` 하나.
- `sys.argv`·`sys.stdin`을 만지는 곳은 `cli.py`뿐. 시각을 읽는 곳은 `snapshot.py`(ts 파싱)·`audit.py`(기록 시각)뿐이며, 둘 다 주입 가능한 `clock` 인자를 갖는다(테스트 결정성).
- **종료 코드 표는 `errors.py`가 단일 소스**다. `cli.py`는 `errors.exit_code_for()`를 부르고 자체 표를 두지 않는다.
- `compare.py`는 `lint.py`를 import하지 않는다. 린트는 `analyze`가 따로 호출해 결과를 합친다(순환 금지).

### 1.2 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "prefix-guard"
version = "0.1.0"
description = "Prompt-cache prefix contract linter and cache-hit meter for OpenAI/Anthropic request snapshots (stdlib only)"
requires-python = ">=3.10"
dependencies = []

[project.scripts]
prefix-guard = "prefix_guard.cli:main"
```

### 1.3 런처 두 개 (정확한 내용)

`bin/prefix-guard`:

```sh
#!/bin/sh
# 체크아웃에서도 설치본에서도 동작한다.
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHONPATH="$here/..${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m prefix_guard "$@"
```

`bin/prefix-guard.cmd`:

```bat
@echo off
rem Windows: python3가 없으면 py -3으로 폴백한다.
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
where python3 >nul 2>nul
if %ERRORLEVEL%==0 (
  python3 -m prefix_guard %*
) else (
  py -3 -m prefix_guard %*
)
exit /b %ERRORLEVEL%
```

- 런처는 `%*`를 그대로 넘긴다(한글 인자 보존). `chcp`를 바꾸지 않는다 — CLI가 스트림을 UTF-8로 재설정한다(§13).

### 1.4 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.pyc
reports/
*.audit.jsonl
.coverage
.pytest_cache/
```

`.gitattributes` (루트 규약의 **최소 사본**, 주석으로 그 사실을 밝힌다):

```gitattributes
# 루트 .gitattributes의 최소 사본. 루트가 이미 * text=auto eol=lf를 강제하므로
# 이 파일은 도구 폴더만 따로 복사될 때를 위한 것이다(전체 규칙을 대체하지 않는다).
* text=auto eol=lf
*.bat text eol=crlf
*.cmd text eol=crlf
```

### 1.5 `prefix_guard/__init__.py` — 공개 API

```python
"""prefix-guard 공개 API."""
from .errors import (
    EnvError, InputError, InternalError, PrefixGuardError, SelftestError,
    StoreError, UsageError,
)
from .models import (
    AnalysisResult, Cause, Finding, Gate, PairVerdict, Policy, Severity,
    Snapshot, TokenEstimate, Usage,
)
from .compare import classify, compare_pair, locate
from .canon import fingerprints, render
from .lint import lint_snapshot
from .loss import estimate_loss
from .pricing import PriceTable
from .report import summarize
from .snapshot import iter_snapshots, parse_line

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "AnalysisResult", "Cause", "Finding", "Gate", "PairVerdict", "Policy",
    "Severity", "Snapshot", "TokenEstimate", "Usage",
    "PrefixGuardError", "InputError", "UsageError", "StoreError",
    "InternalError", "EnvError", "SelftestError",
    "classify", "compare_pair", "locate", "fingerprints",
    "render", "lint_snapshot", "estimate_loss",
    "PriceTable", "summarize", "iter_snapshots", "parse_line",
]
```

### 1.6 README 목차 (정확히 이 순서)

1. 한 줄 소개 + "무엇을 막는가" 3줄
2. 설치 없이 실행(`selftest`·`doctor`·`analyze`)
3. 입력 형식(스냅샷 JSONL) — 필드 표, 별칭, 두 프로바이더 예시
4. 명령 6개 + `version` 요약 표
5. `analyze` — 지표 4개의 정의(수식 포함)
6. `lint` — 규칙 표(20개)와 severity
7. `diff` — CI 게이트 사용법
8. `report` — 감사 로그 집계
9. 종료 코드 표
10. **알려진 한계** — 토큰 근사 ±40%, 렌더 근사, 배선 부재, 단가표, `properties` 순서, `canonical_only`의 `confidence=low`, 정렬 좌표는 이스케이프된 텍스트 기준(§18.2의 1~7)
11. 부록: 단가표 형식, CI 연결

### 1.7 이웃 도구와의 경계

| 도구 | 겹치는 것처럼 보이는 지점 | 실제 경계 |
|---|---|---|
| `budgetctl` | 토큰·금액·단가 | budgetctl은 **호출 전에 거절**하는 원장. 여기서는 **지난 호출을 사후 분석**해 손실의 원인을 낸다. 단가표를 공유하지 않고 각자 JSON으로 갖는다(도구끼리 코드 공유 금지 규약) |
| `output-guard` | 모델 출력 검사 | output-guard는 **응답**을 본다. 여기서는 **요청**만 본다 |
| `merge-gate` | CI 게이트 | merge-gate는 diff·시크릿·격리. 여기서는 요청 조립의 안정성 |
| `cachekeep`(후속 후보) | 캐시 TTL | cachekeep은 **워밍에 돈을 쓴다**. 여기서는 돈을 쓰지 않고 관측만 한다. 겹치는 지표(히트율)는 여기의 정의를 따른다 |
| `run-journal` | append-only 기록 | run-journal은 단계 의도/완료. 여기서는 분석 결과의 감사 로그 |

---

## 2. 데이터 흐름과 상태

### 2.1 전체 파이프라인

```
스냅샷 JSONL
  │ snapshot.LineReader (바이트 상한·BOM·CRLF)
  ▼
raw dict ──snapshot.parse_line──► Snapshot
                                    │
              ┌─────────────────────┴─────────────────────┐
              ▼                                           ▼
     canon.render → 정규 렌더                   canon.render → 정렬 텍스트
     (해시·지문)                                (접두 보존·오프셋)
              └─────────────────────┬─────────────────────┘
                                    ▼
                          compare.classify (사다리 §7.1)
                                    │  ← below-min 후처리(여기서 끝낸다)
                                    ▼
                          compare.reconcile (§7.7)
                                    │  ← ttl이면 원인만 덮어쓴다(재호출 없음)
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
 lint.lint_snapshot        loss.estimate_loss          SessionSummary 집계
        └───────────────────────────┼───────────────────────────┘
                                    ▼
                            SessionSummary
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
  report.render           audit.AuditWriter         errors.exit_code_for
```

**쌍 하나의 처리 순서는 고정이다(감사 C4).** 구현자는 이 5단계를 함수 하나(`compare.compare_pair`)로 묶고, 다른 순서를 만들지 않는다.

| 단계 | 호출 | 산출 | 하지 않는 일 |
|---|---|---|---|
| 1 | `classify(prev, cur)` | `cause/kind/block/divergence/confidence/evidence`, `prev_prefix_tokens`, `matched_tokens`, `lost_tokens` | TTL을 **보지 않는다** |
| 2 | below-min 후처리(`classify` 내부 마지막) | `cause=below-min-tokens`, `matched=prev`, `lost=0`, `never_formed += prev` | `ok`·`model-switch`는 덮지 않는다 |
| 3 | `reconcile(cause, matched, observed, gap_sec, ttl_sec, tol)` | `Reconciliation`(여기서만 `ttl`이 나온다) | 원인을 **바꾸지 않는다** |
| 4 | ttl 후처리(`compare_pair`가 3단계 결과를 받아) | `cause=ttl-expiry`, `confidence=medium`, `matched=0`, `lost=prev` | `reconcile`을 **다시 부르지 않는다** |
| 5 | `loss.estimate_loss`, `lint`, 집계 | 금액·finding·요약 | 1~4를 되돌리지 않는다 |

### 2.2 세션 상태 기계

`analyze`는 세션마다 상태 하나를 들고 라인을 한 번만 지나간다.

| 상태 | 진입 | 보유 | 다음 |
|---|---|---|---|
| `EMPTY` | 세션 최초 | 없음 | 첫 레코드 → `FIRST` |
| `FIRST` | 첫 레코드 정규화 완료 | `Snapshot`, `Fingerprints`, `Rendered`, `Counts` | 둘째 레코드 → `PAIRED` (분류 실행) |
| `PAIRED` | 쌍 1개 이상 처리 | 직전 것만(이전 것은 버린다) | 세션 종료 → `CLOSED` |
| `CLOSED` | EOF(또는 `--repair-order` 2패스에서 그 세션 블록의 끝) | `SessionSummary`만 | — (**종착 상태**, 되돌아가지 않는다) |

- **직전 스냅샷만 보관한다.** 쌍 분류에 필요한 것은 `prev` 하나다.
- `Snapshot`은 `messages` 배열 전체를 들고 있으므로 세션당 메모리는 "마지막 요청 크기"다. 문서에서 `--max-sessions`(기본 20,000)를 넘으면 `PG-I011`(exit 4)로 멈춘다. 조용히 일부 세션을 버리지 않는다.
- 세션은 **입력에서 처음 나타난 순서**로 처리한다. 전 세션을 모아 정렬하지 않는다(스트리밍 계약).
- **`CLOSED`는 되돌아가지 않는다.** 그래서 세션이 교차하는 입력을 시간 순으로 처리하려면 상태 기계를 되감는 것이 아니라 **파일을 두 번 읽는다**(`--repair-order`, §2.3).

### 2.3 순서·중복 규칙

| 상황 | 처리 | 코드 |
|---|---|---|
| 같은 세션에서 `ts`가 감소 | `--repair-order`가 없으면 **중단**(exit 4) | `PG-I008` |
| 같은 세션에서 `ts`가 감소 + `--repair-order` | **2패스로 재생**한다(아래). 경고 1건 | `PG-I008`(warning) / `PG-W003` |
| `--repair-order`인데 입력이 stdin(`-`) | **중단**(exit 1) — 2패스는 되감기가 필요하다 | `PG-U003` |
| `--repair-order`인데 한 세션의 색인 엔트리가 `--max-session-bytes`(기본 64 MiB 상당) 초과 | 중단(exit 4) | `PG-I012` |
| 입력에 `seq` 필드가 있음 | **무시**하고 분석기가 1부터 다시 매긴다(입력 seq를 신뢰하지 않는다) | — |
| 같은 `(session, ts)` 두 건 | 라인 순서를 유지한다(안정 정렬). `seq`로 구분된다 | — |
| `session_id` 없음 | `--default-session`이 있으면 그 값, 없으면 중단 | `PG-I005` |

**`--repair-order` = 2패스 모드(감사 M10).** 세션 교차 입력에서 1패스 정렬은 이미 `CLOSED`가 된 세션을 다시 열어야 하므로 상태 기계와 모순되고, 세션 전체 버퍼링은 메모리 상한을 넘는다. 그래서 두 번 읽는다.

1. **1패스(색인)**: 파일을 순차로 읽어 **`(ts, line_no, byte_offset)`만** 모은다. `session_id`·`ts`를 파싱하는 데 필요한 최소 해석만 하고 `messages`·`tools`는 파싱하지 않는다(메모리에 안 든다). `session_id`별로 `(ts, line_no, byte_offset)` 리스트를 만든다. 손상 줄은 여기서 `PG-I001`로 중단한다(2패스에서 뒤늦게 죽으면 앞의 결과가 낭비된다).
2. **색인 정렬**: 세션 순서는 **1패스에서 처음 나타난 순서**, 세션 안은 `(ts, line_no)` 안정 정렬.
3. **2패스(처리)**: 정렬된 `byte_offset` 순서로 `seek` 후 다시 읽어 기존 단일 패스 상태 기계를 그대로 쓴다(세션 블록이 연속이 되므로 `CLOSED` 되감기가 필요 없다).

- 색인 메모리는 `엔트리 수 × 약 100바이트`다. 상한은 `--max-session-bytes`를 **"세션별 색인 상한"** 으로 재해석해 쓴다(기본 64 MiB ≈ 60만 엔트리). 넘으면 `PG-I012`.
- `--from`/`--to`와 같이 쓰면 창 밖 레코드는 색인에서 제외한다(2패스에서 읽지 않는다).
- 2패스 도중 파일이 변하면(`byte_offset`의 `line_sha256` 불일치) `PG-S001`로 중단한다(읽는 동안 파일이 바뀌면 결과를 신뢰할 수 없다).

> **왜 입력 `seq`를 무시하는가**: 프록시 덤프의 `seq`는 재시작·재전송으로 중복되거나 비는 경우가 있다. 분석의 단위는 **관측된 순서**이고, 그것은 `(ts, line_no)`로만 결정된다. 감사 로그에는 **분석기가 매긴** `seq`를 쓴다.

### 2.4 실패 시 동작 (fail-closed 표)

| 실패 | 기본 | `--on-invalid skip` | 종료 코드 |
|---|---|---|---|
| JSON 문법 오류 | 즉시 중단 | 건너뛰고 `skipped += 1`, 마지막에 `skipped > max_skip`이면 중단 | 4 |
| 필수 필드 없음/타입 오류 | 즉시 중단 | 동일 | 4 |
| `ts` 파싱 실패 | 즉시 중단 | 동일 | 4 |
| 라인 바이트 상한 초과 | 즉시 중단 (**skip 불가**) | 즉시 중단 | 4 |
| `usage` 불일치(`cached > input_total`) | 경고(`PG-W011`) + 그 요청을 집계에서 제외 | 동일 | 0 (경고) |
| 파일 경로가 없음/디렉터리/권한 없음(열기 **전** 검사) | 즉시 중단 | — | 1 (`PG-U002`) |
| 읽는 도중 `OSError` | 즉시 중단 | — | 5 (`PG-S001`) |
| 감사 로그 쓰기 실패 | 즉시 중단(분석 결과를 잃지 않게 `--out`은 이미 원자적으로 쓴 뒤) | — | 5 |
| 빈 입력(레코드 0) | 중단 | — (`--allow-empty`로 0) | 4 |

- **skip은 상한과 함께만.** `--max-skip` 기본값은 **0**이며, `--on-invalid skip`을 주면 기본값이 10으로 바뀐다(명시하지 않은 경우). 상한을 넘으면 `PG-I009`.
- 손상 행을 건너뛰면 **그 세션의 쌍 하나가 사라진다**(앞뒤가 이어붙는다). 그래서 skip은 경고가 아니라 **집계에 `skipped`를 남기고**, `report`가 `skipped > 0`인 런을 표시한다.

---

## 3. 데이터 모델 (`models.py` — 정확한 내용)

> 이 절의 코드는 **계약**이다. 필드 이름·순서·기본값을 바꾸지 않는다. `dataclass(frozen=True)`는 감사 로그·테스트가 같은 객체를 공유해도 변하지 않게 하기 위함이다.

### 3.1 Enum

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping


RENDER_VERSION = "PG-R1"


class Provider(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    UNKNOWN = "unknown"


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:          # 게이트 비교용: error=3, warning=2, info=1
        return {"error": 3, "warning": 2, "info": 1}[self.value]


class Cause(str, Enum):
    OK = "ok"
    TOOLS_ORDER = "tools-order"
    SYSTEM_EDIT = "system-edit"
    MID_INSERT = "mid-insert"
    MODEL_SWITCH = "model-switch"
    COMPACTION = "compaction"
    SETTINGS_MUTATION = "settings-mutation"
    BELOW_MIN_TOKENS = "below-min-tokens"
    TTL_EXPIRY = "ttl-expiry"
    UNKNOWN = "unknown"


class Reconciliation(str, Enum):
    CONSISTENT = "consistent"
    UNEXPLAINED_MISS = "unexplained-miss"
    PARTIAL_HIT = "partial-hit"
    TTL = "ttl"
    UNKNOWN = "unknown"
```

### 3.2 값 객체

```python
@dataclass(frozen=True)
class SourceRef:
    """레코드의 출처. 감사 로그에는 basename만 남긴다(경로 노출 최소화)."""
    origin: str          # 입력 파일 경로(표시용). audit에는 basename만
    line_no: int         # 1-based
    byte_offset: int     # 0-based 파일 시작 기준
    line_sha256: str     # 라인 원문의 해시(원문 대신)


@dataclass(frozen=True)
class Counts:
    """문자 분류 카운트. **가산적**이며 토큰 추정의 유일한 입력이다."""
    chars: int
    cjk: int
    other: int
    spaces: int

    @classmethod
    def empty(cls) -> "Counts":
        return cls(0, 0, 0, 0)

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(self.chars + other.chars, self.cjk + other.cjk,
                      self.other + other.other, self.spaces + other.spaces)

    def __sub__(self, other: "Counts") -> "Counts":
        # 음수가 나오면 호출자의 논리 오류다(내부 오류로 올린다).
        return Counts(self.chars - other.chars, self.cjk - other.cjk,
                      self.other - other.other, self.spaces - other.spaces)


@dataclass(frozen=True)
class TokenEstimate:
    counts: Counts
    chars_per_token: float | None    # None이면 스크립트 혼합
    method: str                      # "script-mix/1" | "fixed-cpt/1"

    @property
    def chars(self) -> int:
        return self.counts.chars

    @property
    def point(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(-(-c.chars // self.chars_per_token)) if c.chars else 0
        return round(c.cjk / 1.6 + c.other / 3.8 + c.spaces / 8.0)

    @property
    def lower(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(self.point / 1.35)
        return int(c.cjk / 2.6 + c.other / 5.2 + c.spaces / 16.0)

    @property
    def upper(self) -> int:
        c = self.counts
        if self.chars_per_token:
            return int(self.point * 1.35) + 1
        return int(c.cjk / 1.1 + c.other / 2.6 + c.spaces / 4.0) + 1

    def to_dict(self) -> dict[str, Any]:
        return {"chars": self.chars, "point": self.point, "lower": self.lower,
                "upper": self.upper, "method": self.method,
                "chars_per_token": self.chars_per_token}


@dataclass(frozen=True)
class Usage:
    """프로바이더 usage를 하나의 의미로 정규화한 값(§6.4)."""
    provider: Provider
    input_total: int        # 총 입력 = 비캐시 입력 + 캐시 읽기 + 캐시 쓰기
    cached_read: int        # 캐시에서 읽은 토큰
    cache_write: int        # 캐시에 쓴 토큰(관측 불가면 0)
    output: int
    raw: Mapping[str, Any] = field(default_factory=dict)   # 감사에 절대 쓰지 않는다
    valid: bool = True
    issues: tuple[str, ...] = ()

    @property
    def uncached_input(self) -> int:
        return max(0, self.input_total - self.cached_read)

    @property
    def hit_rate(self) -> float | None:
        if not self.valid or self.input_total <= 0:
            return None
        return self.cached_read / self.input_total


@dataclass(frozen=True)
class Snapshot:
    ts: datetime                       # tz-aware UTC
    ts_raw: str
    session_id: str
    model: str
    system: str                        # 정규화된 텍스트(블록이면 개행 결합)
    tools: tuple[Mapping[str, Any], ...]     # 원본 보존(정규화는 canon이 한다)
    messages: tuple[Mapping[str, Any], ...]
    settings: Mapping[str, Any]
    usage: Usage | None
    source: SourceRef
    seq: int = 0                       # 분석기가 부여(1-based)
    extras: Mapping[str, Any] = field(default_factory=dict)   # 미지 최상위 키
    warnings: tuple[str, ...] = ()
```

> `tools`/`messages`는 **원본 그대로** 보관하고 정규화는 `canon`이 한다. 이유: ① 미지 키 보존(G1) ② 지문 규칙을 한 모듈에 모은다 ③ 감사 로그가 원문을 쓰지 않으므로 메모리에만 있으면 된다.

### 3.3 렌더·지문·판정 객체

```python
@dataclass(frozen=True)
class Rendered:
    """두 렌더와 그 좌표. §4.1."""
    canonical_prefix: str
    canonical_tools: str
    canonical_system: str
    canonical_messages: str
    aligned: str
    aligned_tools_len: int
    aligned_system_len: int
    aligned_messages_start: int
    msg_starts: tuple[int, ...]        # aligned 안에서 각 메시지의 시작
    message_frames: tuple[str, ...]    # 메시지별 정규 프레임(해시 입력)


@dataclass(frozen=True)
class Fingerprints:
    prefix: str                 # tools+system+messages
    cache_key: str              # model + settings + prefix
    tools: str
    tools_set: str              # 이름→정의 canon의 정렬 리스트(중복 포함, 순서 무관)
    system: str
    messages: str
    settings: str
    model: str
    message_hashes: tuple[str, ...]
    settings_effective: Mapping[str, Any]   # 감사·evidence에 그대로 쓰지 않는다(키 이름만)


@dataclass(frozen=True)
class Divergence:
    block: str | None           # "model"|"tools"|"system"|"messages"|"settings"|None
    offset: int                 # **prev 정렬 텍스트** 기준 문자 오프셋
    line: int                   # 1-based, prev 정렬 텍스트의 줄
    opcode: str                 # "insert"|"delete"|"replace"|"identical"
    op_size: int                # insert/delete일 때 바뀐 문자 수, 그 외 0
    msg_index: int | None       # append/identical/tail-extend는 None, truncate는 사라진 첫 인덱스
    prev_len: int
    cur_len: int
    approximate_opcode: bool    # 앵커 probe 한계(512자) 초과로 opcode가 근사


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: Severity
    message: str                # 한국어 한 문장. **프롬프트 원문을 넣지 않는다**
    hint: str | None = None
    session_id: str | None = None
    seq: int | None = None
    block: str | None = None
    offset: int | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PairVerdict:
    session_id: str
    prev_seq: int
    cur_seq: int
    cause: Cause
    kind: str                    # 원인별 세부 종류(§7.4·§7.5)
    block: str | None
    divergence: Divergence
    confidence: str              # "high"|"medium"|"low"
    evidence: Mapping[str, Any]
    prev_prefix_tokens: int
    matched_tokens: int
    lost_tokens: int
    lost_nano: int | None
    saved_nano: int | None
    expected_read: int
    observed_read: int | None
    reconciliation: Reconciliation
    findings: tuple[Finding, ...] = ()

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Gate:
    fail_on: Severity | None = Severity.ERROR      # None = 게이트 없음
    max_loss_nano: int | None = None               # 총 손실 상한
    min_hit_rate: float | None = None              # 관측 히트율 하한


@dataclass(frozen=True)
class Policy:
    min_tokens: int | None = None          # None → 해석 사다리(§5.3)
    min_tokens_model: Mapping[str, int] = field(default_factory=dict)   # --min-tokens-model NAME=N
    chars_per_token: float | None = None   # None → 스크립트 혼합
    ttl_sec: int | None = None             # None → 프로바이더 기본(§7.7)
    hit_tolerance: float = 0.5             # 화해 허용 오차(§7.7)
    compaction_shrink: float = 0.85        # 압축 판정 크기 비율(§7.5)
    anchor_limit: int = 512                # insert/delete probe 최대 길이
    anchor_window: int = 256               # probe 창 크기
    settings_ignored: frozenset[str] = frozenset({
        "stream", "timeout", "max_retries", "metadata", "user", "request_id",
        "logprobs", "top_logprobs",
    })
    assume_tz: str = "UTC"                 # naive ts에 쓸 시간대 이름(§6.3). 기본은 UTC 객체
    normalize_nfc: bool = False            # --normalize-nfc(옵트인). 기본은 변환 없음
    max_diff_chars: int = 4_000_000        # 블록 비교 상한(넘으면 도구/메시지 단위로 후퇴)
```

### 3.4 집계 객체

```python
@dataclass
class SessionSummary:
    session_id: str
    requests: int
    pairs: int
    breaks: int
    by_cause: dict[str, int]
    models: tuple[str, ...]
    first_ts: datetime
    last_ts: datetime
    prev_prefix_tokens_max: int
    input_total: int
    cached_read: int
    lost_tokens: int
    lost_nano: int | None
    saved_nano: int | None
    never_formed_tokens: int
    finding_count: int
    skipped_in_session: int = 0
    incomplete: bool = False        # repair-order 버퍼 상한 등으로 일부만 처리

    @property
    def hit_rate(self) -> float | None: ...


@dataclass
class Totals:
    sessions: int = 0
    requests: int = 0
    pairs: int = 0
    breaks: int = 0                                        # cause != ok 쌍 수
    input_total: int = 0
    cached_read: int = 0
    lost_tokens: int = 0
    lost_nano: int | None = 0
    saved_nano: int | None = 0
    never_formed_tokens: int = 0
    never_formed_nano: int | None = 0                      # X6·§9.4
    hit_rate_mean: float | None = None
    hit_rate_p50: float | None = None                      # 레코드 상한 넘으면 None
    by_cause: dict[str, int] = field(default_factory=dict)
    findings_by_severity: dict[str, int] = field(default_factory=dict)
    findings_suppressed: int = 0                           # §8.6 --max-findings-per-rule
    findings_hidden: int = 0                               # --min-severity로 **출력에서만** 빠진 수(게이트는 보았다)
    reconciliation: dict[str, int] = field(default_factory=dict)   # consistent/unexplained-miss/partial-hit/ttl/unknown
    skipped: int = 0
    invalid_usage: int = 0
    unknown_models: dict[str, int] = field(default_factory=dict)

    @property
    def hit_rate(self) -> float | None:
        """가중 히트율 = Σ cached_read / Σ input_total (valid usage만)."""
        ...


@dataclass
class InputStats:
    """입력 파일 요약(§11.9 `input` 객체와 1:1)."""
    name: str = ""
    sha256: str = ""
    bytes: int = 0
    records: int = 0
    skipped: int = 0
    blank_lines: int = 0
    invalid_usage: int = 0


@dataclass
class AnalysisResult:
    run_id: str
    started_at: datetime
    finished_at: datetime
    by_session: dict[str, SessionSummary]
    findings: list[Finding]
    totals: Totals
    input: InputStats = field(default_factory=InputStats)
    warnings: list[str] = field(default_factory=list)       # "PG-W002: naive ts 3건 …"
    verdicts: list[PairVerdict] = field(default_factory=list)   # 기본 비움(메모리)

    def exit_code(self, gate: Gate) -> int: ...
```

### 3.5 불변식 (I1~I20) — 테스트와 `doctor`가 확인

| # | 불변식 | 확인 |
|---|---|---|
| I1 | `canon.render`는 **총함수**다(정규·정렬 두 렌더 모두). 어떤 JSON 값이 와도 예외를 올리지 않는다. **메시지·도구 배열의 원소가 매핑이 아니어도** 그렇다(정렬 렌더는 `normalize_message`를 공유한다) | `test_canon.py::test_total_on_weird_values`, `::test_total_on_message_items` |
| I2 | 같은 스냅샷은 언제나 같은 지문을 낸다(키 순서·로캘·플랫폼 무관) | `test_fingerprint.py::test_stable_across_key_order` |
| I3 | `prefix` 지문은 `tools/system/messages`에만 의존한다(`ts`·`session`·`usage`·`settings` 무관) | `test_fingerprint.py::test_metadata_does_not_change_prefix` |
| I4 | `cache_key` 지문은 `model`·`settings`(무시 목록 제외)·`prefix`에 의존한다 | `test_fingerprint.py::test_cache_key_includes_model_settings` |
| I5 | 메시지 해시는 **위치 무관**이다(같은 메시지를 앞으로 옮겨도 해시가 같다) | `test_fingerprint.py::test_message_hash_position_independent` |
| I6 | 정렬 텍스트에서 `prev`가 `cur`의 접두이면 `cause`는 `ok`이고 `lost == 0`이다 | `test_compare.py::test_append_only_is_ok` |
| I7 | `0 <= offset <= len(prev.aligned)` | `test_compare.py::test_offset_bounds` |
| I8 | `matched + lost == prev_prefix_tokens` (반올림 제외, `lost = max(0, prev - matched)`) | `test_compare.py::test_matched_plus_lost` |
| I9 | 모든 쌍은 **정확히 하나**의 `cause`를 받는다(사다리 총함수성) | `test_compare.py::test_ladder_total` |
| I10 | `lower <= point <= upper` (모든 입력) | `test_tokens.py::test_band_invariant` |
| I11 | `counts(a + b) == counts(a) + counts(b)` (증분 계산의 근거) | `test_tokens.py::test_additive` |
| I12 | 금액은 정수 나노달러다. `float`이 회계 경로에 들어오지 않는다 | `test_static.py::test_no_float_money` |
| I13 | 감사 레코드에 프롬프트 원문이 없다(센티널 문자열 부재) | `test_audit.py::test_no_raw_text` |
| I14 | `skipped <= max_skip`이 아니면 exit 4 | `test_parse.py::test_max_skip` |
| I15 | `seq`는 세션 안에서 1..N이고 `(ts, line_no)`에 대해 단조다 | `test_parse.py::test_seq_assigned` |
| I16 | exit 3은 `AnalysisResult.exit_code`/`diff` 경로에서만 나온다 | `test_cli.py::test_exit3_only_from_gate` |
| I17 | finding의 `rule_id`는 카탈로그에만 존재하고, severity는 카탈로그 값이거나 §8.3 스케일 결과다 | `test_lint.py::test_rule_catalog` |
| I18 | `--json`은 **JSON 객체 하나**를 내고 비ASCII를 이스케이프하지 않는다 | `test_cli.py::test_json_single_object` |
| I19 | `doctor`는 `--tmp-dir` 밖에 쓰지 않는다 | `test_selftest_doctor.py::test_doctor_writes_only_tmp` |
| I20 | 라이브러리 코드는 표준 라이브러리 화이트리스트만 import한다 | `test_static.py::test_no_third_party_imports` |
| I21 | 정규 해시가 다른데 정렬 접두가 유지되면, 그 차이가 **마지막 메시지의 길이 증가**일 때만 `tail-extend`이고 그 밖은 `canonical_only=true`인 `mid-insert/edit`다(손실이 0으로 숨지 않는다) | `test_compare.py::test_canonical_only_message` |
| I22 | 정렬 텍스트는 **메시지 경계를 위조할 수 없다** — 역할·본문·시스템의 제어문자 6종은 `\x7f`+2hex로 이스케이프된다 | `test_compare.py::test_aligned_escape_no_boundary_injection` |
| I23 | `cause`가 `ttl-expiry`이면 `reconciliation`은 반드시 `ttl`이고 `matched==0`·`lost==prev`다(후처리와 화해가 모순되지 않는다) | `test_compare.py::test_ttl_end_to_end` |

### 3.6 `errors.py` (정확한 내용)

```python
"""prefix-guard 예외 계층과 종료 코드 계약."""
from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_GATE = 3
EXIT_INPUT = 4
EXIT_IO = 5
EXIT_ENV = 6
EXIT_SELFTEST = 7
EXIT_SIGINT = 130


class PrefixGuardError(Exception):
    default_code = "PG-X001"
    exit_code = EXIT_INTERNAL

    def __init__(self, message: str, *, code: str | None = None,
                 detail: Any = None, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.detail = detail
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.detail is not None:
            out["detail"] = self.detail
        if self.hint:
            out["hint"] = self.hint
        return out


class UsageError(PrefixGuardError):        # PG-U0xx → exit 1
    default_code = "PG-U001"
    exit_code = EXIT_USAGE


class InternalError(PrefixGuardError):     # PG-X0xx → exit 2
    default_code = "PG-X001"
    exit_code = EXIT_INTERNAL


class InputError(PrefixGuardError):        # PG-I0xx → exit 4
    default_code = "PG-I001"
    exit_code = EXIT_INPUT


class StoreError(PrefixGuardError):        # PG-S0xx → exit 5
    default_code = "PG-S001"
    exit_code = EXIT_IO


class EnvironmentError_(PrefixGuardError): # PG-E0xx → exit 6 (내장 예외명 회피)
    default_code = "PG-E001"
    exit_code = EXIT_ENV


class SelftestError(PrefixGuardError):     # PG-T0xx → exit 7
    default_code = "PG-T001"
    exit_code = EXIT_SELFTEST


# 내장 이름(EnvironmentError)을 가리지 않기 위한 공개 별칭.
EnvError = EnvironmentError_


def exit_code_for(result_exit: int, gate_failed: bool) -> int:
    """게이트 실패만 3으로 바꾼다. 다른 코드는 절대 덮지 않는다(불변식 I16)."""
    if gate_failed and result_exit == EXIT_OK:
        return EXIT_GATE
    return result_exit
```

> **주의**: `EnvironmentError`는 파이썬 3의 내장 예외 이름(`OSError`의 별칭)이다. 내장 이름을 가리지 않도록 클래스 이름은 `EnvironmentError_`로 하고, 모듈 끝에서 `EnvError = EnvironmentError_`로 공개 별칭을 둔다(`__init__.py`가 이것을 export한다).

---

## 4. 표준 렌더와 지문 (`canon.py`)

### 4.1 왜 렌더가 두 개인가 (실측으로 잡은 함정)

초안(v0)은 블록을 `[MESSAGES:<len>]\n...`처럼 **바깥 길이 헤더**로 감쌌다. 그러면 메시지가 하나 늘 때마다 헤더의 숫자가 바뀌어, **append-only인데도 "이전 접두가 다음 접두의 접두"라는 성질이 깨진다**. 실측(부록 E v0)에서 append 케이스의 첫 분기가 `offset=1898`(메시지 블록 시작)로 나왔고, `matched_tokens`가 항상 블록 경계로 뭉개졌다. 반대로 헤더를 전부 없애면 `["ab","c"]`와 `["a","bc"]`가 같은 문자열을 낼 수 있다.

그래서 역할을 나눈다.

| 렌더 | 형식 | 쓰는 곳 | 이유 |
|---|---|---|---|
| **정규(canonical)** | 원소 단위 **길이 프레이밍** `[T:128]\n{...}\n` + 블록 태그 `\x1eT`/`\x1eS`/`\x1eM` | **지문(해시)만** | 길이가 들어가므로 경계 이동·주입이 구조적으로 불가능하다. 바깥 헤더는 없다(원소마다만) |
| **정렬(aligned)** | 길이 헤더 없이 `\x02도구` `시스템` `\x04역할\x00내용`을 이어 붙임 | **접두 보존 판정·오프셋·토큰 위치** | 문자열 접두 관계가 실제 토큰 접두 관계를 근사한다. append-only가 접두로 표현된다 |

두 렌더의 **권한**을 못 박는다.

- "바뀌었나?"는 **정규 렌더 해시**가 답한다(권위).
- "어디서 바뀌었나?"는 **정렬 텍스트**가 답한다(좌표).
- 정규 해시는 같은데 정렬 텍스트가 다르면 **내부 오류**(`PG-X002`)다. 그 반대(정규는 다른데 정렬 접두는 유지)는 **두 경우로 나뉜다**(감사 M2). ① 마지막 메시지가 **길어진** 경우만 `tail-extend`이며 `cause=ok`다. ② 그 밖(예: 본문은 같은데 `tool_call_id`만 바뀜)은 **`canonical_only=true`** 로 표시하고 `cause=mid-insert, kind=edit, confidence=low`로 내린다. 정규 해시가 다르다는 것은 프로바이더의 캐시 키가 실제로 달라졌다는 뜻이므로, `ok`로 보고하면 **손실을 숨기게 된다**.

> 부록 E의 15개 케이스 표가 이 규칙으로 나온 결과다. `append`/`tail-extend`가 `lost=0`, `reorder`가 `offset=20`, `compaction`이 `summary`로 나오는 것을 구현 전에 확인했다.

### 4.2 정규화 규칙 (프로바이더 두 모양 → 한 모양)

#### 시스템 프롬프트

| 입력 | 정규화 |
|---|---|
| `null`/없음 | `""` |
| 문자열 | 그대로 (앞뒤 공백 제거 **안 함**) |
| 블록 배열(Anthropic) | `text` 파트의 텍스트를 `"\n"`으로 결합. 텍스트가 아닌 파트는 `part_text()`로 치환 |
| 그 밖(숫자·객체) | `canon(value)` (조용히 버리지 않는다) |

> **공백을 자르지 않는 이유**: 실제 프롬프트 바이트가 바뀌면 캐시도 바뀐다. 우리가 임의로 정규화하면 **실제 파괴를 놓친다**. 정규화는 `--normalize-nfc`(옵트인)만 허용한다.

#### 도구 정의

```python
_TOOL_KNOWN = {"function", "name", "description", "parameters", "input_schema"}


def normalize_tool(tool: Any) -> dict[str, Any]:
    """OpenAI({type:function, function:{...}})와 Anthropic({name, description, input_schema})을
    한 모양으로 만든다. 알려진 필드만 꺼내고 나머지는 extra에 **보존**한다."""
    fn = tool.get("function") if isinstance(tool, Mapping) and isinstance(tool.get("function"), Mapping) else None
    src = fn if fn is not None else tool
    extra: dict[str, Any] = {}
    if isinstance(tool, Mapping):
        for key, value in tool.items():
            if key not in _TOOL_KNOWN:
                extra[key] = value
    if fn is not None:
        extra.pop("type", None)          # OpenAI 봉투의 type만 버린다(감사 M4)
        for key, value in fn.items():
            if key not in ("name", "description", "parameters", "input_schema"):
                extra[key] = value
    if not isinstance(src, Mapping):
        return {"name": "", "description": "", "schema": src, "extra": {"raw_type": type(src).__name__}}
    return {
        "name": str(src.get("name", "")),
        "description": str(src.get("description", "")),
        "schema": src.get("parameters", src.get("input_schema")),
        "extra": extra,
    }
```

- **`function` 봉투가 있을 때만** `type`을 `extra`에서 뺐다. 두 프로바이더의 **같은 함수 도구**가 같은 지문을 내야 교차 비교가 된다(부록 E: `oai==anth tools: True`). v1.0 규칙은 `type`을 `_TOOL_KNOWN`에 넣어 **항상** 버렸는데, 그 부작용으로 `{"type":"web_search"}`·`{"type":"code_interpreter"}`·`{"type":"custom"}`·`{"type":"mcp"}` 같은 **비-함수 도구가 전부 `{"name":"","description":"","schema":null,"extra":{}}`로 붕괴**해 서로 같은 지문을 냈다(감사 M4 · 실측: `web_search`/`code_interpreter`/`function` 세 도구의 `tools` 지문이 모두 `7f755b70c49e838f54abb9bd2d704b8c`). `test_canon.py::test_tool_type_preserved`가 이것을 막는다.
- `strict`, `cache_control`, `defer_loading` 같은 나머지 키는 `extra`에 남는다. 지문에 반영된다(바뀌면 실제로 캐시가 깨질 수 있다).
- 스키마(`schema`)는 **그대로** 넣고 `canon`이 키를 정렬한다. `properties`의 **순서**는 `canon(sort_keys=True)`에서 사라진다 — 이 손실은 §4.7 한계에 적는다.

#### 메시지

```python
def normalize_message(message: Any) -> dict[str, Any]:
    if not isinstance(message, Mapping):
        return {"role": "", "content": content_text(message)}
    out: dict[str, Any] = {"role": str(message.get("role", ""))}
    out["content"] = normalize_content(message.get("content"))
    for key, value in message.items():
        if key not in ("role", "content"):
            out[key] = _shrink(value)      # tool_calls·name·tool_call_id 등 보존
    return out


def normalize_content(content: Any) -> Any:
    if content is None or isinstance(content, str):
        return content if content is not None else ""
    if isinstance(content, list):
        return [normalize_part(p) for p in content]
    return _shrink(content)
```

```python
def normalize_system(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value                       # 공백을 자르지 않는다(내용이 곧 캐시 키)
    if isinstance(value, list):
        parts = []
        for part in value:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                parts.append(content_text(part))
        return "\n".join(parts)
    return canon(_shrink(value))


def normalize_part(part: Any) -> Any:
    if isinstance(part, str):
        return {"type": "text", "text": part}
    if not isinstance(part, Mapping):
        return {"type": "unknown", "value": _shrink(part)}
    kind = str(part.get("type", ""))
    if kind == "image" or "image_url" in part:
        # 원본 키를 **보존**한다(cache_control·source·annotations). base64는 _shrink가 접는다.
        out = {k: _shrink(v) for k, v in part.items()}
        out["sha256"] = _digest(part)
        out["bytes"] = _size(part)
        return out
    if kind == "tool_result":
        out = {k: _shrink(v) for k, v in part.items()}
        out["content"] = normalize_content(part.get("content"))
        return out
    return _shrink(part)


def _blob_of(part: Mapping[str, Any]) -> str:
    """이미지·파일 파트의 원바이트 후보를 한 곳에서 꺼낸다(Anthropic source / OpenAI image_url)."""
    for key in ("data", "base64"):
        value = part.get(key)
        if isinstance(value, str):
            return value
    source = part.get("source")
    if isinstance(source, Mapping):
        for key in ("data", "base64", "url"):
            value = source.get(key)
            if isinstance(value, str):
                return value
    image_url = part.get("image_url")
    if isinstance(image_url, Mapping) and isinstance(image_url.get("url"), str):
        return image_url["url"]
    if isinstance(image_url, str):
        return image_url
    return ""


def _digest(part: Mapping[str, Any]) -> str:
    return hashlib.sha256(_blob_of(part).encode("utf-8")).hexdigest()[:16]


def _size(part: Mapping[str, Any]) -> int:
    return len(_blob_of(part))


def _shrink(value: Any, *, limit: int = 8192, depth: int = 0) -> Any:
    """거대한 base64/데이터 문자열을 해시로 접는다(메모리 2배 방지).

    매핑·리스트를 **깊이** 내려간다(감사 M5). 예전에는 `data`/`base64`/`image_url`/`content`
    키만 재귀해 `source: {data: …}` 같은 중첩 blob을 놓쳤다.
    """
    if isinstance(value, str):
        return value if len(value) <= limit else "<sha256:%s:%d>" % (
            hashlib.sha256(value.encode("utf-8")).hexdigest()[:16], len(value))
    if depth >= 32:
        return "<depth-limit>"
    if isinstance(value, Mapping):
        return {k: _shrink(v, limit=limit, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_shrink(v, limit=limit, depth=depth + 1) for v in value]
    return value
```

`normalize_part`의 결과:

| 파트 | 정규화 결과 | 정렬 텍스트 기여 |
|---|---|---|
| 문자열 | `{"type":"text","text":s}` | 텍스트 그대로 |
| `{"type":"text","text":...}` | 그대로(미지 키 보존) | 텍스트 그대로 |
| `{"type":"tool_use","name","input"}` | 그대로 | `\x01tool_use:<name>:<sha16(canon(input))>` |
| `{"type":"tool_result","tool_use_id","content"}` | `content`만 재귀 정규화 | `\x01tool_result:<sha16>` |
| `{"type":"image",...}` | 원본 키 **전부 보존** + `sha256`/`bytes` 추가 (예: `cache_control`, `source`) | `\x01image:<sha16>` |
| 미지 타입 | `{"type": t, ...원본}` (거대 문자열은 `_shrink`) | `\x01<t>:<sha16(canon(part))>` |

`_shrink(value)`: 문자열이 8,192자를 넘으면 `"<sha256:...:len>"`으로 접는다. 매핑·리스트를 **깊이** 내려간다(최대 깊이 32). **base64 이미지 전체를 메모리에 두 번 들지 않기 위함**이며, 해시는 원문 기준이라 지문은 안정적이다.

> **이미지 파트를 예전처럼 4개 필드로 치환하지 않는 이유(감사 M5).** `cache_control`(Anthropic 캐시 브레이크포인트)을 옮기는 것은 **캐시 동작을 바꾸는 변경**인데, 예전 렌더는 이를 버려 두 요청의 지문이 **같게** 나왔다(실측 확인). G1("미지 content 파트를 버리지 않고 렌더에 포함")의 명문 위반이었다. 정렬 텍스트는 지금처럼 `\x01image:<sha16>`으로 접는다(오프셋 좌표일 뿐이다).

> 정렬 텍스트에서 이미지·도구 결과를 `sha16`으로 접는 이유: ① 정렬 텍스트는 **오프셋 좌표**일 뿐이므로 내용이 필요 없다 ② 100 KB base64가 오프셋 계산을 지배하면 안 된다. 정규 렌더(지문)에는 **정규화된 원본**이 들어가므로 지문은 내용에 민감하다.

#### 설정

`settings`는 **캐시 키의 일부**로 본다(추론 강도·도구 선택 모드 등이 바뀌면 캐시가 달라진다는 관측). 단, 요청마다 의미 없이 바뀌는 키는 `Policy.settings_ignored`로 뺀다(§3.3 기본 8개). 비교는 **최상위 키 단위**로 한다(중첩은 `canon` 전체 비교).

### 4.3 프레이밍 (주입 불가능성)

```python
def _canon_default(value: Any) -> str:
    """`json`이 모르는 값을 **결정적으로** 문자열화한다(감사 m9).

    v1.0은 `default=repr`이었는데, 그러면 임의 객체가 `<obj at 0x7f…>`로 렌더되어
    주소에 따라 지문이 달라진다(I2 위반 가능). 화이트리스트만 이름을 붙이고,
    모르는 타입은 타입 이름만 남긴다(주소·시간 없음).
    """
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return "<unrepresentable:%s>" % type(value).__name__


def canon(value: Any) -> str:
    """정규 JSON. 키 정렬·공백 없음·비ASCII 보존·NaN 거부."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=_canon_default)


def frame(tag: str, payload: str) -> str:
    """길이 프레이밍: 태그 + UTF-8 바이트 길이 + 개행 + 본문 + 개행."""
    return "[%s:%d]\n%s\n" % (tag, len(payload.encode("utf-8")), payload)


_SENTINELS = frozenset("\x00\x01\x02\x04\x1e\x7f")


def esc(text: str) -> str:
    """정렬 텍스트용 이스케이프(감사 M8). 센티널 문자를 `\x7f` + 2 hex로 바꾼다.

    정렬 텍스트는 메시지를 `\x04역할\x00본문`으로 이어 붙이므로, 본문에 그 시퀀스가
    들어 있으면 **메시지 경계를 위조**할 수 있다(예: `[{"u":"x"},{"a":"z"}]` →
    `[{"u":"x\x04assistant\x00z"}]`는 정렬 텍스트가 완전히 같아져 **삭제가 `ok`로 판정**된다).
    `\x7f` 자체도 이스케이프되므로 복원이 유일하다(단사).
    """
    if not any(ch in _SENTINELS for ch in text):
        return text
    out = []
    for ch in text:
        if ch in _SENTINELS:
            out.append("\x7f%02x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)
```

- 길이는 **문자 수가 아니라 UTF-8 바이트 수**다. 같은 문자 수라도 바이트가 다르면 다른 프레임이다(한글·이모지).
- 프레임 길이를 이용하면 `["ab","c"]`와 `["a","bc"]`가 절대 같은 문자열을 내지 않는다. 부록 E 1행에서 두 방식을 나란히 확인했다: 프레임은 **False**, 구분자만 쓰는 방식(`"|".join(["a|b","c"])` vs `"|".join(["a","b|c"])`)과 단순 연결은 **True**(둘 다 `"a|b|c"`/`"abc"`). 즉 구분자·단순 연결은 **실제로 충돌한다**.
- **정렬 텍스트의 제어문자 이스케이프는 계약이다(I22).** 정규 렌더는 길이 프레임이 있어 주입이 불가능하지만, 정렬 텍스트는 좌표를 위해 헤더를 안 쓰므로 이스케이프가 그 역할을 대신한다. 이스케이프는 역할·본문·시스템 **모두**에 적용한다(시스템과 메시지의 경계도 같은 공격면이다).
- 블록 경계는 `\x1eT`/`\x1eS`/`\x1eM` 한 글자 태그다. 시스템 프롬프트가 우연히 `\x1eM`을 포함해도 **지문은 달라지고**(프레임이 길이를 갖는다), 정렬 텍스트에서는 `\x7f1e`로 이스케이프되어 메시지 경계를 위조하지 못한다(§4.7 C10의 한계가 이렇게 줄었다).

### 4.4 렌더 함수 (정확한 내용)

```python
import hashlib
import json
from typing import Any, Mapping

TAG_TOOLS, TAG_SYSTEM, TAG_MESSAGES = "\x1eT", "\x1eS", "\x1eM"
TOOL_PREFIX, MSG_PREFIX, FIELD_SEP, PART_PREFIX = "\x02", "\x04", "\x00", "\x01"


def render(snapshot) -> Rendered:
    tools_c = "".join(frame("T", canon(normalize_tool(t))) for t in snapshot.tools)
    system_text = normalize_system(snapshot.system)
    frames = tuple(frame("M", canon(normalize_message(m))) for m in snapshot.messages)

    canonical_tools = TAG_TOOLS + tools_c
    canonical_system = TAG_SYSTEM + system_text          # 블록 태그가 경계를 표시한다(프레임 불필요)
    canonical_messages = TAG_MESSAGES + "".join(frames)

    # ---- 정렬 텍스트 (오프셋 전용) ----
    tools_a = "".join(TOOL_PREFIX + canon(normalize_tool(t)) for t in snapshot.tools)
    system_a = esc(system_text)                          # 시스템/메시지 경계 위조 차단(M8)
    starts: list[int] = []
    parts: list[str] = []
    cursor = 0
    for m in snapshot.messages:
        nm = normalize_message(m)                        # 정규화 1회 공유 — 원소가 매핑이 아니어도 안전(M1)
        piece = (MSG_PREFIX + esc(str(nm.get("role", ""))) + FIELD_SEP
                 + esc(content_text(nm.get("content"))))
        starts.append(cursor)
        parts.append(piece)
        cursor += len(piece)
    messages_a = "".join(parts)
    aligned = tools_a + system_a + messages_a

    return Rendered(
        canonical_prefix=canonical_tools + canonical_system + canonical_messages,
        canonical_tools=canonical_tools,
        canonical_system=canonical_system,
        canonical_messages=canonical_messages,
        aligned=aligned,
        aligned_tools_len=len(tools_a),
        aligned_system_len=len(system_a),
        aligned_messages_start=len(tools_a) + len(system_a),
        msg_starts=tuple(starts),
        message_frames=frames,
    )


def content_text(content: Any) -> str:
    """정렬 텍스트용 평탄화. 구조는 버리고 '같은 자리인가'만 남긴다."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return canon(_shrink(content))
    out = []
    for part in content:
        if isinstance(part, str):
            out.append(part)
        elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
            out.append(part["text"])
        elif isinstance(part, Mapping):
            kind = str(part.get("type", "?"))
            blob = canon(_shrink(part))
            out.append(PART_PREFIX + kind + ":" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16])
        else:
            out.append(canon(part))
    return "\n".join(out)
```

- **`content_text`는 이스케이프하지 않는다.** 이스케이프는 **조립 시점**(`render`)에서 역할·본문·시스템에 한 번씩 적용된다. 그래서 `content_text`를 다른 곳에서 재사용해도(정규 렌더의 비매핑 메시지 처리) 결과가 이중 이스케이프되지 않는다.
- **오프셋의 단위는 이스케이프된 정렬 텍스트다.** 본문에 제어문자가 있으면 오프셋이 원본 문자 위치와 2~3자 어긋날 수 있다(드물다). 이 사실을 §4.7 C17과 README 한계에 적는다.

### 4.5 지문 8종 (정확한 정의)

```
H(text) = sha256(text.encode("utf-8")).hexdigest()[:32]        # 128비트

prefix        = H("PG-R1\n" + canonical_prefix)
tools         = H("PG-R1\n" + canonical_tools)
tools_set     = H("PG-R1\n" + canon(sorted(canon(normalize_tool(t)) for t in tools)))
system        = H("PG-R1\n" + canonical_system)
messages      = H("PG-R1\n" + canonical_messages)
settings      = H("PG-R1\n" + canon(settings_effective))
model         = H("PG-R1\n" + model_string)
message[i]    = H("PG-R1\n" + message_frames[i])
cache_key     = H("PG-R1\nK\n" + model_string + "\n" + canon(settings_effective) + "\n" + prefix)
```

- `settings_effective` = `settings`에서 `Policy.settings_ignored`의 최상위 키를 제거한 `dict`.
- `prefix`에는 **모델이 들어가지 않는다**. 모델은 `cache_key`에만 들어간다. 이유: 모델을 바꾸면 캐시 키 공간이 바뀌지만 **접두사의 내용은 그대로**이므로, "무엇이 달라졌나"와 "캐시가 맞나"를 분리해 보여 주기 위함이다.
**이름 대응**(브리프·원문 표기 → 이 구현의 필드): `prefix_fingerprint` → `prefix`, `tools_order_hash` → `tools`(도구 배열 순서 포함)와 `tools_set`(순서 무관·중복 포함 정렬 리스트), `system_hash` → `system`, `settings_hash` → `settings`. 네 이름은 같은 개념이며, 구현·감사 로그·JSON은 필드 이름(`prefix`/`tools`/`tools_set`/`system`/`settings`)을 쓴다.

- 32 hex(128비트)로 자르는 이유: 감사 로그·출력의 가독성. 충돌 확률은 무시 가능하며, `doctor`가 "지문은 128비트 절단"임을 표시한다.

**골든 픽스처**(계약 — 이 값이 다르면 렌더가 문서와 다르다):

```python
FIXTURE_SYSTEM = "You are a coding agent. Follow the repository rules.\n" * 20
FIXTURE_TOOLS = [
    {"name": "read_file", "description": "파일 읽기",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "grep", "description": "검색",
     "input_schema": {"type": "object", "properties": {"pat": {"type": "string"}}}},
]
FIXTURE_MESSAGES = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}]
FIXTURE_SETTINGS = {"effort": "high", "stream": True}
FIXTURE_MODEL = "claude-sonnet-4-6"
```

| 필드 | 기대값 (실측) |
|---|---|
| `prefix` | `d8e321ad86ab20b4c7035e8ad08dd15d` |
| `tools` | `b8283086c73ea9d2f2e117dfa17d039c` |
| `tools_set` | `9378c15b22df0c00c0da969ae8da17c5` |
| `system` | `390dcbf217ff821570045fe1db14534c` |
| `messages` | `3ca24b27d4c66bd32919e2b1b521c1c0` |
| `settings` (`stream` 무시) | `aa6fc9eb11fddd5b7ccadffb2a78e2f6` |
| `cache_key` | `fdfdf89557482843a204e19ba0c6960d` |
| `message[0]` / `message[1]` | `a88a0b799f4464a497935f86d1460bb8` / `b300069168fde4b7724e5ae4d17e707e` |
| `canonical_prefix` 길이 / `aligned` 길이 | `1396` / `1314` |

> 구현자는 `tests/support.py`에 위 픽스처를 그대로 넣고 `test_fingerprint.py::test_golden_fixture`로 고정한다. 값이 다르면 **렌더 코드를 고치지 말고** 어느 규칙을 다르게 읽었는지 §4.2~§4.4와 대조한다.
>
> **v1.1에서 값이 변하지 않은 이유**: 바뀐 네 가지(`type` 보존, 이미지 키 보존, `canon` 기본 함수, 정렬 이스케이프)는 이 픽스처에 해당 입력이 없다(도구에 `type` 없음, 이미지 없음, 모르는 타입 없음, 제어문자 없음). `scratch/pg_probe/reproduce_golden.py`(v1.1 규칙으로 갱신)와 `v11_verify.py`의 A구역이 11개 값을 다시 확인했고 **전부 일치**했다. 그래서 골든을 새로 계산할 필요가 없다. 같은 스크립트가 "비-함수 도구는 지문이 다르다", "이미지 `cache_control`은 지문을 바꿔다"도 함께 확인한다.

### 4.6 결정성 요구사항

| 요구 | 방법 | 테스트 |
|---|---|---|
| 키 순서 무관 | `sort_keys=True` | `test_key_order_insensitive` |
| 로캘 무관 | `str` 정렬은 코드포인트 순서(로캘 미사용) | `test_locale_independent` |
| 플랫폼 무관 | 개행을 **입력 그대로** 보존(변환 없음), `json`만 사용 | `test_platform_independent` |
| 부동소수 안정 | `json.dumps`의 최단 repr 사용. `NaN`/`Infinity`는 파싱 단계에서 거부 | `test_float_stable` |
| 유니코드 형태 보존 | NFC/NFD를 **변환하지 않는다**. `--normalize-nfc`일 때만 NFC | `test_unicode_form_is_content` |
| 해시 길이 고정 | 항상 32 hex | `test_hash_shape` |

### 4.7 엣지 표 (구현자가 그대로 테스트로 옮긴다)

| # | 입력 | 기대 |
|---|---|---|
| C1 | `tools=[]`, `messages=[]`, `system=""` | 지문은 나오고 `aligned == ""`, `point==0`, finding 없음 |
| C2 | 시스템이 공백만 | `""`과 **다른** 지문(공백도 내용) |
| C3 | 도구에 `schema` 없음 | `schema=None`으로 렌더. 예외 없음 |
| C4 | 도구 배열이 dict | `PG-I002`(타입 오류) — 조용히 `[]`로 만들지 않는다 |
| C5 | 메시지 `content`가 정수 | `canon`으로 렌더, `content_text`는 `"5"` |
| C6 | 메시지에 `role` 없음 | `role=""`로 렌더(경고 `PG-W009` 1회) |
| C7 | 같은 도구 2개(이름 중복) | 지문은 나오고 린트 `PG-L105` |
| C8 | base64 이미지 1 MB | `_shrink`로 메모리 2배 방지, 지문은 원문 해시 기반 |
| C9 | 미지 파트 `{"type":"video",...}` | 정규 렌더에 원본 보존, 정렬 텍스트에는 `\x01video:<sha16>` |
| C10 | 시스템에 `\x1eM` 포함 | 지문 달라짐(정상). 정렬 텍스트에서는 `\x7f1e`로 이스케이프되어 블록 귀속이 흔들리지 않는다 |
| C11 | NFC vs NFD ("한") | **다른 지문**(내용 변경). evidence에 `unicode_only=true`를 남긴다 |
| C12 | `settings`가 null | `{}`로 취급 |
| C13 | `properties` 키 순서만 다름 | 정규 렌더에서는 **같은** 지문(정렬 손실), 정렬 텍스트에서도 `canon` 정렬이라 같음 → `tools` 지문 동일. 이 경우 실제 프로바이더가 순서를 렌더에 쓰면 놓칠 수 있다(한계) |
| C14 | 1,000개 도구 | `PG-I010`(도구 수 상한 512) — `--allow-large`로 통과 |
| C15 | `{"type":"web_search"}` vs `{"type":"code_interpreter"}` | **다른 지문**(type이 extra에 보존된다). `{"type":"function","function":{…}}`와 평면 `{…}`는 **같은 지문** |
| C16 | 이미지 파트의 `cache_control`만 다름 | **다른 지문**(M5). `source.data`는 `_shrink`가 접되 `source.media_type`은 보존 |
| C17 | 본문에 `\x04assistant\x00` 포함 + 메시지 1개 삭제 | `aligned`가 **같아지지 않는다**(이스케이프). 분류는 `ok`가 아니라 `mid-insert/edit`나 `compaction/*`. 오프셋은 이스케이프된 좌표다 |
| C18 | `messages=[1]` / `["x"]` / `[None]` | 예외 없음(총함수 I1). 정규 렌더는 `{"role":"","content":"1"}` 등으로 렌더 |
| C19 | 모르는 타입의 `settings` 값(예: 커스텀 객체) | `"<unrepresentable:TYPE>"`로 결정적으로 렌더(주소 없음) |

---

## 5. 토큰 근사 (`tokens.py`)

### 5.1 왜 문자 기반인가

`tiktoken`은 외부 패키지다(금지). 모델별 토크나이저를 재현하면 "표준 라이브러리만"이라는 저장소 규약이 깨진다. 대신 **문자 종류별 계수**로 근사하고, **오차 구간을 계약으로 공개**한다. 정확한 수는 `usage`(관측)에서 오고, 근사는 **위치·비율·최소 토큰 판정**에만 쓴다.

### 5.2 계수와 공식

```python
CJK_RANGES = (
    (0x1100, 0x11FF), (0x2E80, 0x303F), (0x3040, 0x30FF), (0x3130, 0x318F),
    (0xA960, 0xA97F), (0xAC00, 0xD7FF), (0xF900, 0xFAFF), (0xFF00, 0xFF60),
    (0x20000, 0x2FA1F),
)
CJK_RE = re.compile(
    "[\u1100-\u11ff\u2e80-\u303f\u3040-\u30ff\u3130-\u318f"
    "\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff00-\uff60\U00020000-\U0002fa1f]"
)
SPACE_TABLE = {ord(c): None for c in " \t\r\n"}
```

```python
def counts(text: str) -> Counts:
    n = len(text)
    cjk = CJK_RE.subn("", text)[1]          # findall보다 빠르다(부록 E: 11ms vs 18ms)
    spaces = n - len(text.translate(SPACE_TABLE))
    return Counts(chars=n, cjk=cjk, other=n - cjk - spaces, spaces=spaces)
```

| 값 | 공식 | 근거 |
|---|---|---|
| `point` | `round(cjk/1.6 + other/3.8 + spaces/8.0)` | 한글 1.6자/토큰, ASCII 3.8자/토큰, 공백 8자/토큰 |
| `lower` | `floor(cjk/2.6 + other/5.2 + spaces/16.0)` | 한글 2.6자/토큰(밀집 토크나이저), ASCII 5.2 |
| `upper` | `ceil(cjk/1.1 + other/2.6 + spaces/4.0)` | 한글 1.1자/토큰(분절 토크나이저), ASCII 2.6 |

- `lower ≤ point ≤ upper`는 계수 순서(2.6 > 1.6 > 1.1) 때문에 **구성적으로 성립**한다. 부록 E에서 11개 표본 위반 0.
- `--chars-per-token F`를 주면 `point = ceil(chars/F)`, `lower = floor(point/1.35)`, `upper = ceil(point*1.35)`로 바꾸고 `method="fixed-cpt/1"`을 기록한다. **정확한 계수를 아는 사용자**(예: 자기 토크나이저로 실측한 사람)를 위한 탈출구다.
- `estimate_tokens(text, chars_per_token=None) -> TokenEstimate`가 유일한 공개 함수다. `Counts`를 받는 `estimate_from_counts(counts, ...)`도 공개한다(증분 계산용).

### 5.3 최소 토큰 3치 판정

```python
def min_token_state(est: TokenEstimate, min_tokens: int) -> str:
    if est.upper < min_tokens:
        return "below"          # 확정: 캐시가 만들어질 수 없다
    if est.lower >= min_tokens:
        return "above"          # 확정: 최소치를 넘는다
    return "indeterminate"      # 구간이 최소치를 걸친다 — 단정하지 않는다
```

최소치 해석 사다리(`resolve_min_tokens(model, provider, policy)` — **위가 이긴다**):

| 순위 | 조건 | 값 |
|---|---|---|
| 1 | `Policy.min_tokens` (`--min-tokens N`) | N |
| 2 | `Policy.min_tokens_model`에 모델 이름 **정확 일치** (`--min-tokens-model NAME=N`, 반복 가능) | N |
| 3 | 프로바이더·모델 내장 기본(OpenAI 1,024 / Anthropic 1,024 / `claude-*haiku*` 2,048) | 표 값 |
| 4 | 이름 휴리스틱 — **Anthropic 프로바이더일 때만** 모델 이름에 `haiku` 포함이면 2,048 | 2,048 |
| 5 | 판정 불가(프로바이더 `unknown`) | 1,024 + `PG-W007` |

- **명시 설정이 항상 이긴다(감사 M7).** v1.0은 `haiku` 휴리스틱을 `--min-tokens-model`보다 앞에 두어, `--min-tokens-model claude-haiku-4-5=4096`을 줘도 2,048이 이겼다. 사용자가 준 값이 조용히 무시되면 안 된다.
- `haiku` 휴리스틱은 **Anthropic 프로바이더일 때만** 적용한다. `openai/gpt-4o-haiku-mini`처럼 이름이 우연히 겹치는 모델에 다른 회사의 기본값을 갖다 붙이지 않는다.
- `--min-tokens-model`은 `Policy.min_tokens_model`(`Mapping[str, int]`)과 CLI(`--min-tokens-model NAME=N`, 반복) 양쪽에 있다(§3.3·§11.2). v1.0에서는 문서 두 곳에만 나오는 유령 옵션이었다.
- 판정 불가 폴백은 **린트 규칙 id를 경고 코드로 전용하지 않는다**(감사 m7). `PG-W007`("최소 토큰 기본값 1,024를 가정했다")을 쓰고 `AnalysisResult.warnings`에 남긴다.

`indeterminate`일 때:
- 린트: `PG-L101`을 **warning**으로 내고 evidence에 `state="indeterminate"`, `lower`, `upper`, `min`을 넣는다.
- 분류: `below-min-tokens`를 **단정하지 않는다**. 다른 원인이 있으면 그 원인을 쓰고, evidence에 `min_token_state`만 남긴다.

### 5.4 증분 계산 (성능 계약)

문자 카운트는 **가산적**이다(I11). 그래서 세션 상태에 직전 접두의 `Counts`를 들고 있다가, **접두 보존이 확인된 append**에서는 델타만 세고 더한다.

```python
# append가 확인된 경우
delta = rendered_cur.aligned[len(rendered_prev.aligned):]
counts_cur = counts_prev + counts(delta)      # O(델타)
# 그 외(깨짐·보정·압축)는 전체 재계산
counts_cur = counts(rendered_cur.aligned)     # O(접두)
```

- `--verify-every N`(기본 50): N번째 append마다 **전체 재계산과 대조**한다. 다르면 `PG-X003`(내부 오류, exit 2). 조용히 틀린 수를 쓰지 않는다.
- 실측(부록 E): 1,000요청 append-only 세션에서 **전체 재계산 23.1초 → 증분 0.25초**(약 90배). 최종 접두 325,980자.
- 증분은 **append에만** 적용한다. `tail-extend`는 델타가 마지막 메시지 안에서 시작하므로 전체 재계산한다(정확성 우선).

### 5.5 알려진 한계 (README에 그대로 적는다)

1. **오차 ±40%.** 한글은 토크나이저에 따라 1.1~2.6자/토큰으로 2배 이상 차이가 난다. 회계 금액은 이 오차를 그대로 물려받는다.
2. **JSON·코드 조밀 구간을 과소평가**할 수 있다(`{"a":1}`은 문자당 토큰이 높다). `point`가 낮게 나오면 손실이 과소평가된다.
3. **모델별 보정 없음.** `--chars-per-token`으로만 보정한다.
4. **`matched_tokens`는 접두 슬라이스의 독립 추정**이다. 토크나이저 경계 효과 때문에 전체에서 뺀 값과 1~2 토큰 다를 수 있다. 그래서 `lost = prev - matched`로 정의하고(구성적) `lost ≥ 0`을 강제한다.

---

## 6. 입력 정규화 (`snapshot.py`)

### 6.1 입력 형식 계약 (한 줄 = 요청 1건)

```json
{"ts":"2026-12-08T02:27:57Z","session_id":"s-01","model":"claude-sonnet-4-6",
 "system":"You are ...","tools":[{"name":"read_file","description":"...","input_schema":{}}],
 "messages":[{"role":"user","content":"..."}],
 "settings":{"effort":"high"},
 "usage":{"input_tokens":120,"cache_read_input_tokens":3400,"cache_creation_input_tokens":0,"output_tokens":80}}
```

| 필드 | 필수 | 형식 | 없을 때 |
|---|---|---|---|
| `ts` | ✅ | ISO8601(문자열) 또는 epoch 숫자 | `PG-I002` |
| `session_id` | ✅ | 비어 있지 않은 문자열 | `--default-session` 없으면 `PG-I005` |
| `model` | ✅ | 문자열 | `PG-I002` |
| `system` | ⬜ | 문자열 또는 블록 배열 | `""` |
| `tools` | ⬜ | 배열 | `[]` |
| `messages` | ⬜ | 배열 | `[]` |
| `settings` | ⬜ | 객체 | `{}` |
| `usage` | ⬜ | 객체 | `None`(집계 제외) |
| 그 밖 | ⬜ | 아무 JSON | `Snapshot.extras`에 보존 |

### 6.2 별칭 표 (유일한 매핑)

프록시마다 키 이름이 다르다. **이 표에 있는 것만** 별칭으로 인정하고, 그 밖의 이름은 `extras`로 간다(조용한 추측 없음). `--strict-schema`는 별칭을 끄고 정식 이름만 받는다.

| 정식 | 별칭(순서대로 첫 번째 존재) |
|---|---|
| `ts` | `ts`, `timestamp`, `time`, `created_at` |
| `session_id` | `session_id`, `session`, `conversation_id`, `thread_id` |
| `model` | `model`, `model_id` |
| `system` | `system`, `system_prompt`, `instructions` |
| `tools` | `tools`, `functions` |
| `messages` | `messages`, `conversation`, `input`(모든 원소가 `role`을 가질 때만) |
| `settings` | `settings`, `config`, `params`, `options` |
| `usage` | `usage`, `token_usage` |

> `input`을 `messages`로 인정하는 조건이 까다로운 이유: OpenAI Responses API의 `input`은 시스템·도구 결과까지 섞인 항목 배열이다. **모든 원소가 `role`을 가질 때만** 메시지 배열로 본다. 아니면 `extras["input"]`으로 남기고 `messages=[]` + `PG-W010`(warning)을 낸다.

### 6.3 `ts` 해석

```python
from datetime import timedelta, timezone


def resolve_tz(name: str) -> tuple[Any, str | None]:
    """시간대 이름 → tzinfo. **기본 경로는 `timezone.utc` 객체**이고 `ZoneInfo`를 쓰지 않는다.

    Windows(CPython)는 IANA DB를 내장하지 않고, `zoneinfo`는 `tzdata` 패키지가 있어야 한다.
    이 프로젝트는 `dependencies = []`이므로 `ZoneInfo("UTC")`도 `ZoneInfoNotFoundError`가 된다.
    그래서 기본은 `datetime.timezone.utc`이고, `ZoneInfo`는 사용자가 `--assume-tz`로
    **이름을 준 경우에만** 시도하며, 실패하면 KST 고정 오프셋으로 폴백하고 경고한다.
    """
    if name.strip().upper() in ("UTC", "Z", "GMT", ""):
        return timezone.utc, None
    try:
        return ZoneInfo(name), None
    except Exception:                       # ZoneInfoNotFoundError 포함(모듈 부재·DB 부재)
        return timezone(timedelta(hours=9)), "PG-W002"


def parse_ts(value: Any, *, assume_tz: str = "UTC") -> tuple[datetime, str | None]:
    """(UTC datetime, 경고 코드)를 돌려준다. naive면 경고 `PG-W002`를 함께 낸다."""
    if isinstance(value, bool):
        raise InputError("ts가 bool입니다", code="PG-I002")
    warn: str | None = None
    if isinstance(value, (int, float)):
        sec = float(value) / 1000.0 if value > 1e11 else float(value)   # ms 휴리스틱
        dt = datetime.fromtimestamp(sec, tz=timezone.utc)
    else:
        s = str(value).strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"          # 3.10의 fromisoformat은 'Z'를 모른다
        dt = datetime.fromisoformat(s)     # 3.10: 'YYYY-MM-DDTHH:MM:SS[.ffffff][±HH:MM]'
        if dt.tzinfo is None:
            tz, tz_warn = resolve_tz(assume_tz)
            dt = dt.replace(tzinfo=tz)
            warn = "PG-W002"              # naive ts → UTC(또는 --assume-tz) 가정
    dt = dt.astimezone(timezone.utc)
    if not (datetime(2000, 1, 1, tzinfo=timezone.utc) <= dt <= datetime(2100, 1, 1, tzinfo=timezone.utc)):
        raise InputError("ts가 허용 범위(2000~2100) 밖입니다", code="PG-I003")
    return dt, warn
```

- **기본 경로에 `ZoneInfo`가 없다(감사 C2).** v1.0은 기본값 `assume_tz`에도 `ZoneInfo(assume_tz)`를 불러, `tzdata`가 없는 Windows에서 **naive `ts` 한 줄에 분석 전체가 `PG-X001`(exit 2)로 죽고** `doctor` D12는 FAIL(exit 6)이 되었다. Linux CI에서는 초록이므로 CI가 잡지 못하는 결함이었다.
- `--assume-tz Asia/Seoul`처럼 **이름을 준 경우에만** `ZoneInfo`를 시도하고, 실패하면 `+09:00`으로 폴백하며 `PG-W002`를 남긴다(하드 실패가 아니다 — 시간대를 모르는 채로 죽는 것보다 낫고, 그 사실이 리포트에 보인다).
- `ms` 판정 임계 `1e11`: 1973년 이후의 초 단위 epoch는 1e11을 넘지 않고, 2001년 이후의 ms는 넘는다. 경계값은 문서화하고 테스트로 고정한다.
- 경고는 **예외가 아니다**(감사 M12). `parse_ts`는 경고 코드를 돌려주고, `parse_line`이 `Snapshot.warnings`에 넣는다.

### 6.4 `usage` 정규화 표 (핵심)

| 프로바이더 | 총 입력 | 캐시 읽기 | 캐시 쓰기 | 출력 |
|---|---|---|---|---|
| OpenAI(Chat) | `prompt_tokens` | `prompt_tokens_details.cached_tokens` | 0(보고 안 됨 — **가격표는 `null`**, §9.4) | `completion_tokens` |
| OpenAI(Responses) | `input_tokens` | `input_tokens_details.cached_tokens` | 0 | `output_tokens` |
| Anthropic | **`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`** | `cache_read_input_tokens` | `cache_creation_input_tokens` | `output_tokens` |
| 불명 | `input_tokens` 또는 `prompt_tokens` | `cached_tokens` | `cache_creation_input_tokens` | `output_tokens` |

> **이 표가 이 도구의 정확도를 지배한다.** Anthropic의 `input_tokens`는 **캐시 읽기·쓰기를 포함하지 않는다**. 원문 예시처럼 `cached / input_tokens`로 나누면 히트율이 1을 넘어 "캐시가 100% 이상 맞았다"는 무의미한 수가 나온다.

탐지 순서:

1. `--usage-format openai|anthropic`이 있으면 **그것을 강제**한다(자동 판정보다 우선).
2. `cache_read_input_tokens` 또는 `cache_creation_input_tokens`가 있으면 **Anthropic**.
3. `prompt_tokens_details`·`input_tokens_details`가 있으면 **OpenAI**.
4. 아니면 `Provider.UNKNOWN` + `PG-W001`(warning, "프로바이더를 판정하지 못해 `cached_tokens`/`input_tokens`로 계산").

> **경고는 예외가 아니다(감사 M12).** v1.0은 이 경고들을 `PG-I0xx`(exit 4 예외 공간)로 이름 붙여, 구현자가 자연히 `raise InputError(...)`로 내면 **경고가 하드 실패**가 되었다. v1.1은 경고를 `PG-W0xx` 코드로만 쓰고 `Snapshot.warnings`/`AnalysisResult.warnings`에 모은다. 종료 코드는 절대 바꾸지 않는다.

검증(`validate_usage`):

| 조건 | 결과 |
|---|---|
| 음수·bool·비정수 | `valid=False`, `PG-W011` |
| `cached_read > input_total` | `valid=False`, `PG-W011` (임의 정규화 금지 — 조용히 자르지 않는다) |
| `input_total == 0` | `valid=False`, `PG-W011` |
| `cache_write > 0`인데 프로바이더가 OpenAI | `valid=True` + warning(스키마 밖 필드, `PG-W001` 계열) |
| 필드 누락 | `0`으로 채우되 `issues`에 기록 |

`invalid=True`인 요청은 **히트율·손실 집계에서 제외**하고 `Totals.invalid_usage`에 센다. 0으로 취급해 평균을 끌어내리지 않는다.

### 6.5 라인 리더 계약

```python
class LineReader:
    """바이트 스트림을 라인 단위로 자르되, 라인 길이에 상한을 둔다."""
    def __init__(self, fh: BinaryIO, *, origin: str,
                 max_line_bytes: int = 8 * 1024 * 1024,
                 chunk_size: int = 64 * 1024) -> None: ...
    def __iter__(self) -> Iterator[tuple[int, int, bytes]]: ...
    # (line_no 1-based, byte_offset 0-based, payload)
    # payload는 줄 종결자(\n 또는 \r\n)를 **제외한** 바이트다.
    # 줄 **중간**의 \r은 내용이므로 보존한다.
```

- 파일 시작의 UTF-8 BOM(`\xef\xbb\xbf`)만 제거한다(그 뒤에 또 나오면 `PG-I016`).
- `\n` 기준 분할, 끝의 `\r` 하나 제거(CRLF 허용). **줄 중간의 `\r`은 보존**한다(내용).
- 상한 초과: `PG-I007`로 **즉시 중단**(skip 불가). 이유: 한 줄이 상한을 넘었다는 것은 입력이 깨졌거나 이 도구의 용도가 아니라는 뜻이고, 그 줄만 건너뛰면 뒤 세션의 `prev`가 바뀐다.
- 빈 줄·공백 줄은 건너뛰고 `blank_lines`로 센다.
- 디코드는 `bytes.decode("utf-8")` — 실패하면 `PG-I016`(어느 줄인지 표시).

### 6.6 레코드 → Snapshot

```python
def parse_line(raw: bytes, *, source: SourceRef, policy: Policy) -> Snapshot:
    ...
```
순서(고정):

1. UTF-8 디코드 → `json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_detect_dup)`.
2. 최상위가 객체가 아니면 `PG-I002`.
3. 별칭 해석(§6.2) → 필수 필드 검사.
4. `ts` 파싱(§6.3) — `parse_ts`가 돌려준 경고 코드(`PG-W002`)를 `warnings` 목록에 모은다. `session_id` 검증(비면 `PG-I005`).
5. `tools`·`messages` 상한 검사(`max_tools=512`, `max_messages=10_000`) → `PG-I010`. **원소 타입 검사**: `tools`의 원소는 매핑, `messages`의 원소는 매핑이어야 한다 — 아니면 `PG-I002`(치명)다. 조용히 `{}`/`""`로 바꿔 세지 않고, **입력이 계약 밖**임을 말한다(M1). (렌더 자체는 총함수이므로 `canon.render`를 직접 부르는 코드는 예외없이 동작한다 — 검사는 `parse_line`의 몫이다.)
6. `system` 정규화(§4.2).
7. `usage` 정규화·검증(§6.4).
8. `extras` = 남은 최상위 키. 4·7단계와 `_detect_dup`에서 모은 경고를 `Snapshot.warnings`(중복 제거한 코드 튜플)로 넣는다.
9. `Snapshot` 생성. `seq`는 아직 0(분석기가 부여).

`_reject_constant`: `NaN`/`Infinity`/`-Infinity`를 `PG-I001`로 거부한다(파이썬 `json`은 기본으로 받아들인다 — 부록 E).

`_detect_dup`: `object_pairs_hook`으로 **중복 키**를 찾아 `PG-W008`(warning)을 남긴다. JSON은 중복 키를 허용하고 마지막 값이 이기므로, **덤프 도구의 버그**일 수 있다. 조용히 넘기면 지문이 실행마다 달라질 수 있다.

### 6.7 상한과 기본값

| 옵션 | 기본 | 최대 | 넘으면 |
|---|---|---|---|
| `--max-line-bytes` | 8 MiB | 256 MiB | `PG-I007` |
| `--max-tools` | 512 | 8,192 | `PG-I010`(+`--allow-large`) |
| `--max-messages` | 10,000 | 200,000 | `PG-I010`(+`--allow-large`) |
| `--max-sessions` | 20,000 | — | `PG-I011` |
| `--max-session-bytes` | 64 MiB | — | `PG-I012`(`--repair-order` **색인** 상한, §2.3) |
| `--max-skip` | 0 (skip 모드에서 10) | — | `PG-I009` |

### 6.8 파싱 엣지 표

| # | 입력 | 기대 |
|---|---|---|
| P1 | BOM + 정상 JSON | 통과, BOM 미포함 |
| P2 | CRLF 줄바꿈 | 통과, `\r` 미포함 |
| P3 | `{"a":NaN}` | `PG-I001` |
| P4 | `{"a":1,"a":2}` | 통과 + `PG-W008` warning, 마지막 값 사용 |
| P5 | 9 MiB 한 줄 | `PG-I007`, skip 불가 |
| P6 | 잘못된 UTF-8 1바이트 | `PG-I016` |
| P7 | `ts: "2026-12-08T11:27:57+09:00"` | UTC 02:27:57로 정규화 |
| P8 | `ts: 1796696877000`(ms) | 초로 변환 → `2026-12-08T02:27:57Z` |
| P9 | `ts: "2026-12-08T02:27:57"`(naive) | UTC 가정 + `PG-W002` |
| P10 | `ts: "1999-12-31"` | `PG-I003` |
| P11 | `session_id: ""` | `PG-I005` (`--default-session` 없으면) |
| P12 | `tools: {}` | `PG-I002` |
| P13 | `usage`에 `cached_tokens: -5` | `valid=False` + `PG-W011` |
| P14 | `input_tokens` 없이 `cache_read_input_tokens`만 | `valid=False` (`PG-W011`) |
| P15 | 별칭 `conversation_id` | `session_id`로 인정 |
| P16 | `input: [{...role 없음...}]` | `extras`로 + `PG-W010` |
| P17 | 최상위 배열 `[...]` | `PG-I002` |
| P18 | 빈 파일 | `PG-I006`(=`--allow-empty`로 0) |
| P19 | 6,000개 메시지 | `PG-I010` |
| P20 | 중복 `session_id`+`ts` | 통과(라인 순서 유지) |
| P21 | `messages: [1]` / `[null]` | `PG-I002`(원소 타입) — 렌더 단계로 가기 전에 멈춘다(M1) |
| P22 | `ts` naive + `--assume-tz Asia/Seoul` + `tzdata` 없음 | `+09:00`으로 해석 + `PG-W002`(하드 실패 아님, C2) |

---

## 7. 비교·분류 (`compare.py`) — 이 도구의 심장

### 7.1 원인 사다리 (정확한 순서, 총함수)

사다리는 **"캐시키 구성요소 → 접두 순서"** 로 내려간다. 첫 번째로 "다른" 항목이 이긴다. 같은 쌍이 두 원인을 받지 않는다(I9).

| 단계 | 조건(정규 렌더 해시 비교) | `cause` | `kind` |
|---|---|---|---|
| 1 | `model` 문자열 다름 | `model-switch` | — |
| 2 | `settings`(유효) 해시 다름 | `settings-mutation` | — |
| 3 | `tools` 해시 다름 | `tools-order` | `reorder`/`definition`/`add`/`remove`/`add+remove` |
| 4 | `system` 해시 다름 | `system-edit` | `append`/`edit` |
| 5a | `messages` 해시 다름 **그리고** 정렬 접두 보존 | `ok`(§7.5의 첫 두 분기) **또는** `mid-insert`(canonical_only) | `identical`/`append`/`tail-extend`/`edit` |
| 5b | `messages` 해시 다름, 접두 깨짐 | `mid-insert` 또는 `compaction` | §7.5 |
| 6 | 모두 같음 | `ok` | `identical` |

> **왜 설정이 메시지보다 앞인가(감사 C3).** v1.0은 `messages`(4a)를 `settings`(5)보다 앞에 두었고, 4a는 **접두 보존이면 즉시 `ok`를 돌려줬다**. 정상 세션은 거의 모든 요청이 append이므로, 같은 요청에서 `effort`가 바뀌어도(`cache_key`는 실제로 달라졌는데) `ok`로 보고되어 **`settings-mutation`이 실트래픽에서 도달 불가능**했다(실측: `classify → ok`, `cache_keys_equal → False`). 모델·설정은 **접두 블록이 아니라 캐시 키 구성요소**이므로(§4.5) 사다리의 앞 단계에 둔다. 접두 블록끼리(`tools → system → messages`)는 여전히 "앞에서 깨진 블록이 손실을 지배"한다.

그 다음 **후처리 2개**(사다리 밖, 순서 고정):

| 순서 | 후처리 | 조건 | 결과 |
|---|---|---|---|
| 첫째 | **below-min** | `min_token_state == "below"` **그리고** `cause ∈ {tools-order, system-edit, mid-insert, compaction, settings-mutation}` | `cause = below-min-tokens`, `evidence["prior_cause"]`에 원래 원인 보존. **`matched = prev_prefix_tokens`, `lost = 0`**(캐시가 없었으므로 잃을 것이 없다), `never_formed_tokens += prev_prefix_tokens` |
| 둘째 | **ttl-expiry** | `reconcile`이 `ttl`을 돌려줬을 때(= `cause == ok` **그리고** `observed_read == 0` **그리고** `gap_sec > ttl_sec`) | `cause = ttl-expiry`, `confidence=medium`, **`matched = 0`, `lost = prev_prefix_tokens`**, `reconciliation`은 **그대로 `ttl`** |

> **ttl 후처리는 `reconcile`을 대체하지 않는다(감사 C4).** v1.0은 §7.1이 "`ttl-expiry`이면 `cause=ttl-expiry, matched=0`으로 **고정하라**"고 하고, §7.7의 `reconcile`은 "`cause`가 `ok`일 때만 TTL 분기에 닿는다"고 했다. 둘을 순서 없이 두면 **어느 쪽을 먼저 적용해도 문서의 다른 한쪽과 어긋난다** — 후처리를 먼저 하면 `reconcile("ttl-expiry", 0, 0, 400, 300)`이 `consistent`를 돌려 E18이 실패하고 `PG-L206`이 발행되지 않는다. v1.1은 **호출 순서를 고정**한다(§2.1 5단계): `classify`(후처리 없음) → `reconcile` → `ttl`이면 **원인·`matched`·`lost`만 덮어쓴다**. `reconcile`을 다시 부르지 않으므로 모순이 생길 자리가 없다.

> **below-min이 model-switch를 덮지 않는 이유**: 모델 스위치는 그 자체로 "이 세션에서 캐시를 다시 만들어야 한다"는 사실이라 최소 토큰과 무관하게 유용하다. 반대로 "도구 순서가 바뀌어 300토큰을 잃었다"는 접두가 1,024토큰 미만이면 **애초에 캐시가 없었으므로 손실이 아니다**.

```python
def classify(prev: Snapshot, cur: Snapshot, prev_r: Rendered, cur_r: Rendered,
             prev_fp: Fingerprints, cur_fp: Fingerprints, policy: Policy) -> VerdictCore:
    """사다리 1~6단계 + below-min 후처리. TTL은 보지 않는다(§7.7이 한다)."""
    ...


def compare_pair(prev: Snapshot, cur: Snapshot, policy: Policy,
                 prev_r: Rendered, cur_r: Rendered) -> PairVerdict:
    """classify → reconcile → ttl 후처리 → 손실. 순서를 바꾸지 않는다(§2.1)."""
    core = classify(...)
    rec = reconcile(core.cause, core.matched_tokens, observed_read, gap_sec, ttl_sec,
                    policy.hit_tolerance)
    if rec is Reconciliation.TTL:
        core = core.with_ttl_expiry(gap_sec, ttl_sec)      # cause/matched/lost만 덮어쓴다
    return _to_verdict(core, rec)
```

`VerdictCore` = `(cause, kind, block, divergence, confidence, evidence, matched_tokens, lost_tokens, never_formed_tokens)` — `compare.py` 내부 `NamedTuple`이며 공개 API가 아니다.

### 7.2 오프셋 의미 표 (계약)

`Divergence.offset`은 **항상 `prev`의 정렬 텍스트 기준**이다. 삽입이든 삭제든 치환이든 같다(삽입에서 `offset`은 "끼워 넣은 자리").

| 블록 | `offset` 계산 | `line` | 비고 |
|---|---|---|---|
| `model` | `0` | `1` | 정렬 텍스트에 모델이 없다(접두에 포함되지 않음) |
| `settings` | `0` | `1` | 정렬 텍스트 없음 |
| `tools` | `locate(prev_r.aligned[:tools_len], cur_r.aligned[:tools_len]).offset` | 그 위치의 줄 | 도구 영역만 비교 |
| `system` | `tools_len + locate(prev_system, cur_system).offset` | 그 위치 | 시스템 영역만 비교 |
| `messages` | `messages_start + msg_starts[k] + (edit ? 내부 오프셋 : 0)` — **`msg_index`가 `None`이면 이 행을 쓰지 않는다** | 그 위치 | 메시지 단위로 먼저 국소화 |
| `ok`(identical/append/tail-extend) | `len(prev_r.aligned)` | 마지막 줄 + 1 | "prev가 끝난 자리"가 첫 분기. **`msg_index=None`** |
| `canonical_only`(mid-insert/edit) | `messages_start + msg_starts[k]`(첫 불일치 메시지의 시작) + edit 내부 오프셋 | 그 위치 | `msg_index=k` |
| `below-min-tokens`(후처리) | 원래 원인의 오프셋 유지 | — | `evidence["prior_offset"]`에도 복사 |
| `ttl-expiry`(후처리) | `0` | `1` | 접두는 같지만 사라졌다 — `matched=0` |

`_line(text, i)` = `text.count("\n", 0, i) + 1`, 그리고 **`i >= len(text)`이면 +1**한다(마지막 문자의 **다음** 줄이 "prev가 끝난 자리"다). 감사 m1의 지적으로 명문화했다. 예: `locate("a\nb", "a\nb")` → `offset=3, line=3`.

```python
def matched_tokens_of(prev_r: Rendered, offset: int, policy: Policy) -> int:
    """모든 원인에 같은 공식. ok는 offset=len(prev.aligned)이라 자동으로 prev 전체가 된다."""
    return estimate_tokens(prev_r.aligned[:offset], policy.chars_per_token).point
```

이 단일 공식이 I8(`matched + lost == prev`)을 **구성적으로** 만든다. **예외는 후처리 2개뿐**이며 그 값은 위 표에 고정돼 있다(`below-min` → `matched=prev, lost=0` / `ttl-expiry` → `matched=0, lost=prev`). 구현자는 `matched`를 먼저 정하고 `lost = max(0, prev - matched)`로 계산한다.

### 7.3 `locate` — 첫 분기와 opcode (정확한 코드)

```python
def locate(prev: str, cur: str, *, policy: Policy) -> Divergence:
    """공통 접두 스캔 + 앵커 probe. **`block`은 채우지 않는다**(`classify`가 채운다 — 감사 m1)."""
    i = 0
    n = min(len(prev), len(cur))
    while i < n and prev[i] == cur[i]:
        i += 1

    def _line(text: str, pos: int) -> int:
        return text.count("\n", 0, pos) + 1 + (1 if pos >= len(text) else 0)

    if i == len(prev) and i == len(cur):
        return Divergence(block=None, offset=i, line=_line(prev, i), opcode="identical",
                          op_size=0, msg_index=None, prev_len=len(prev), cur_len=len(cur),
                          approximate_opcode=False)
    if i == len(prev):                       # prev가 끝났다 = 순수 append
        return Divergence(block=None, offset=i, line=_line(prev, i), opcode="insert",
                          op_size=len(cur) - i, msg_index=None, prev_len=len(prev),
                          cur_len=len(cur), approximate_opcode=False)
    if i == len(cur):                        # cur가 끝났다 = 순수 truncate
        return Divergence(block=None, offset=i, line=_line(prev, i), opcode="delete",
                          op_size=len(prev) - i, msg_index=None, prev_len=len(prev),
                          cur_len=len(cur), approximate_opcode=False)

    # 삽입 판정: cur가 prev[i:]를 cur[i+k]에서 이어받는가
    window = prev[i:i + policy.anchor_window]
    for k in range(1, policy.anchor_limit + 1):
        if i + k >= len(cur):
            break
        if (cur[i + k] == prev[i]
                and cur[i + k:i + k + len(window)] == window
                and cur[i + k:] == prev[i:]):
            return Divergence(block=None, offset=i, line=_line(prev, i), opcode="insert",
                              op_size=k, msg_index=None, prev_len=len(prev),
                              cur_len=len(cur), approximate_opcode=False)

    # 삭제 판정: 대칭
    window = cur[i:i + policy.anchor_window]
    for k in range(1, policy.anchor_limit + 1):
        if i + k >= len(prev):
            break
        if (prev[i + k] == cur[i]
                and prev[i + k:i + k + len(window)] == window
                and prev[i + k:] == cur[i:]):
            return Divergence(block=None, offset=i, line=_line(prev, i), opcode="delete",
                              op_size=k, msg_index=None, prev_len=len(prev),
                              cur_len=len(cur), approximate_opcode=False)

    # 둘 다 아니다 → 치환. 앵커 한계를 넘겼다면 근사 표시
    return Divergence(block=None, offset=i, line=_line(prev, i), opcode="replace",
                      op_size=0, msg_index=None, prev_len=len(prev), cur_len=len(cur),
                      approximate_opcode=True)
```

- **오프셋은 언제나 정확하다**(공통 접두 스캔). 근사인 것은 `opcode`뿐이며 `anchor_limit=512`를 넘는 삽입/삭제는 `replace`로 보고 `approximate_opcode=True`를 남긴다.
- `insert`가 `replace`보다 먼저 판정되는 것은 **의도**다. `"ABCDEF"` → `"ABCqrsDEF"`는 "qrs를 3번 위치에 삽입"과 "DEF를 qrsDEF로 치환"이 본질적으로 같은 관측이며, 삽입 쪽이 더 유용하다(부록 E opcode 표: `insert-mid` → `insert size=3`).
- `difflib`는 여기 쓰지 않는다(§0.6-2). `--unified`에서만 **4 KiB 창**으로 잘라 `SequenceMatcher(autojunk=False)`를 쓴다.

### 7.4 `tools-order` 세부 분류

```python
def tool_kind(prev_tools, cur_tools) -> tuple[str, dict]:
    pa = {normalize_tool(t)["name"]: canon(normalize_tool(t)) for t in prev_tools}
    pb = {normalize_tool(t)["name"]: canon(normalize_tool(t)) for t in cur_tools}
    if set(pa) == set(pb) and all(pa[k] == pb[k] for k in pa):
        return "reorder", {}                     # 집합·정의 동일, 순서만 다름
    added = sorted(set(pb) - set(pa))
    removed = sorted(set(pa) - set(pb))
    changed = sorted(k for k in set(pa) & set(pb) if pa[k] != pb[k])
    if added and not removed and not changed:
        return "add", {"added": added[:20], "added_count": len(added)}
    if removed and not added and not changed:
        return "remove", {"removed": removed[:20], "removed_count": len(removed)}
    if not added and not removed:
        return "definition", {"changed": changed[:20], "changed_count": len(changed)}
    return "add+remove", {"added": added[:20], "removed": removed[:20], "changed": changed[:20]}
```

- 이름이 같은 도구가 **두 번** 나오면 dict가 하나로 접힌다. 이때는 `PG-L105`(중복)가 잡고, `tool_kind`는 `reorder`로 나올 수 있다(부록: 지문은 중복을 반영하므로 `tools` 해시는 다르다).
- `add`/`remove`는 캐시 손실이 크다(도구 목록 중간이 바뀌면 그 뒤 전부). 린트 `PG-L201`이 `tool_choice:"none"`/`allowed_tools` 대안을 제시한다.

### 7.5 메시지 세부 분류 (`mid-insert` vs `compaction`)

먼저 **정렬 접두**로 판정하고(5a), 깨졌을 때만 해시 정렬로 내려간다(5b).

```python
def message_kind(prev, cur, prev_r, cur_r, prev_fp, cur_fp, policy) -> tuple[str, str, int | None, dict]:
    """반환: (cause, kind, msg_index | None, evidence).

    append/identical/tail-extend는 `msg_index=None`이다(감사 m2). v1.0은 `-1`을 돌려주었는데,
    소비자가 `msg_starts[-1]`(마지막 메시지)로 읽어 **조용히 틀린 오프셋**을 만들 수 있었다.
    """
    ha, hb = prev_fp.message_hashes, cur_fp.message_hashes
    prefix_ok = cur_r.aligned.startswith(prev_r.aligned)

    # (1) 접두 보존 + 메시지 해시도 접두 → append / identical
    if prefix_ok and ha == hb[:len(ha)]:
        return "ok", ("append" if len(hb) > len(ha) else "identical"), None, {}

    # (2) 접두 보존인데 해시가 다르다 → tail-extend 하나뿐이고, 그 밖은 canonical_only (감사 M2)
    if prefix_ok:
        k = next((i for i in range(min(len(ha), len(hb))) if ha[i] != hb[i]), None)
        if (k is not None and k == len(ha) - 1 and len(hb) == len(ha)
                and len(cur_r.aligned) > len(prev_r.aligned)):
            return "ok", "tail-extend", None, {"extended": True}
        kk = k if k is not None else min(len(ha), len(hb))
        return "mid-insert", "edit", kk, {"canonical_only": True}

    # (3) 접두가 깨졌다 → 해시 정렬로 내려간다
    k = next((i for i in range(min(len(ha), len(hb))) if ha[i] != hb[i]), None)
    if k is None:
        # 한쪽이 다른 쪽의 접두다 → 첫 번째로 "없는" 메시지의 인덱스가 분기 지점이다.
        # (순수 truncate: k == len(hb) == prev에서 사라진 첫 메시지)
        k = min(len(ha), len(hb))
    a_chars = len(prev_r.aligned) - prev_r.aligned_messages_start      # 개수가 아니라 **문자 수**
    b_chars = len(cur_r.aligned) - cur_r.aligned_messages_start
    ev = {"msg_count_prev": len(ha), "msg_count_cur": len(hb),
          "shrink_ratio": round(b_chars / a_chars, 3) if a_chars else 1.0}

    if len(hb) < len(ha) and ha[:len(hb)] == hb:
        return "compaction", "truncate", k, ev        # 꼬리 절단(정확)
    if len(hb) < len(ha) and ha[:k] + ha[k + 1:] == hb:
        return "compaction", "drop", k, ev            # 중간 1개 삭제(정확)

    marker = _compaction_marker(cur.messages, k)       # 감사 C1: truncate/drop 판정 **뒤**에만
    ev["marker"] = marker

    if len(hb) < len(ha) and (len(ha) - len(hb) >= 2 or b_chars < policy.compaction_shrink * a_chars or marker):
        return "compaction", "summary", k, ev          # 여러 개 → 요약 1개(휴리스틱)
    if len(hb) > len(ha) and ha[k:] == hb[k + 1:]:
        return "mid-insert", "insert", k, ev           # 순수 삽입(정확)
    return "mid-insert", "edit", k, ev                 # 수정(오프셋은 내부에서 다시 찾는다)


_MARKER_RE = re.compile("요약|summary|compacted|압축|compaction", re.I)


def _compaction_marker(messages: Sequence[Mapping], k: int) -> bool:
    """압축 마커 검사 (계약 — 감사 C1).

    - `k`를 **범위 안으로 클램프**한다: `idx = k if 0 <= k < len(messages) else len(messages) - 1`.
      (v1.0은 `messages[k]`를 그대로 썼고, k가 `len(messages)`가 되는 순수 truncate에서
      `IndexError`로 죽었다 — E11·S04-A2가 바로 그 케이스다.)
    - 메시지가 0개면 `False`.
    - 대소문자 무시, 패턴 5종, 대체는 `canon(normalize_message(msg))`에 한다(최대 3개까지 세지 않는다 — 불리언이다).
    """
    if not messages:
        return False
    idx = k if 0 <= k < len(messages) else len(messages) - 1
    return bool(_MARKER_RE.search(canon(normalize_message(messages[idx]))))
```

압축 판정 규칙(순서 고정, 앞이 이긴다):

| 순위 | 조건 | kind | confidence | 근거 |
|---|---|---|---|---|
| 1 | `hb == ha[:len(hb)]` (꼬리만 사라짐) | `truncate` | high | 해시 정렬 정확 |
| 2 | `ha[:k]+ha[k+1:] == hb` (1개 삭제) | `drop` | high | 해시 정렬 정확 |
| 3 | 메시지 수가 2개 이상 줄었거나, 메시지 영역이 15% 이상 줄었거나, 마커 존재 | `summary` | 3+마커 → high, 크기만 → medium | 휴리스틱 |
| 4 | `ha[k:] == hb[k+1:]` (1개 삽입) | `insert` | high | 해시 정렬 정확 |
| 5 | 그 밖 | `edit` | medium | 치환과 삽입+삭제를 구분할 수 없다 |

- **마커**(`_compaction_marker`)는 **함수 사양**으로 고정한다(감사 C1). v1.0은 "바뀐 메시지의 JSON에서 마커를 찾는다"는 의미만 적고 구현을 주지 않았는데, `k`가 범위를 벗어나는 순수 truncate에서 `IndexError`가 나 **분석 전체가 exit 2로 죽었다**(E11·S04-A2). v1.1은 ① 범위 클램프 ② truncate/drop 판정 **뒤** 호출 ③ 메시지 0개는 `False`를 계약으로 둔다. 마커는 **confidence만 올린다**(마커가 없어도 3번 규칙이면 `summary`).
- **canonical_only**(감사 M2): 접두 보존 + 해시 불일치 + 마지막 메시지 길이 증가가 **아닌** 경우는 `mid-insert/edit` + `evidence["canonical_only"]=True`, `confidence="low"`다. `tool_call_id`는 요청마다 새로 생기는 값이라 **실무에서 가장 흔한 캐시 파괴**인데, v1.0은 이것을 `ok/tail-extend`로 보고해 `lost=0`으로 과소집계했다(실측: `aligned` 동일 True, `messages` 지문 불일치, `message_kind → ('ok','tail-extend',2)`). 이제는 첫 불일치 메시지의 시작을 오프셋으로 삼고 손실을 센다(실측: 4메시지 중 2번째의 `tool_call_id` 변경 → `mid-insert/edit`, `matched=1514 / prev=1519 / lost=5`). 마지막 메시지가 짧으면 손실도 작다 — 그때 중요한 신호는 금액이 아니라 **분류와 `canonical_only` 플래그**다.
- `edit`일 때만 메시지 **내부** 오프셋을 다시 찾는다(`locate`). 삽입/삭제/절단은 메시지 **경계**가 분기 지점이다.
- 부록 E 실측: 4개 메시지 중 2개를 요약 1개로 바꾼 케이스가 `compaction/summary`로, 1개만 고친 케이스가 `mid-insert/edit`로 갈렸다.

### 7.6 원인별 지표 의미 표

| `cause` | `matched_tokens` | `lost_tokens` | 의미 |
|---|---|---|---|
| `ok` (identical/append/tail-extend) | `prev` 전체 | 0 | 캐시가 살아 있다. 추가된 부분만 새로 처리 |
| `tools-order` | 도구 영역의 분기 전까지 | 거의 전체 | 도구가 접두 선두라 뒤 전부가 무효 |
| `system-edit` | 시스템 분기 전까지 | 시스템 뒤 | 동적 값을 **끝**에 두면 손실이 작다(실측 11토큰) |
| `mid-insert` | 삽입/수정 지점 전까지 | 그 뒤 전부 | 중간 삽입은 뒤 대화를 통째로 무효화 |
| `compaction` | 절단/요약 지점 전까지 | 줄어든 만큼+뒤 | 세션 경계에서만 해야 한다 |
| `model-switch` | 0 | 전체 | 캐시 키 공간 자체가 다르다 |
| `settings-mutation` | 0 | 전체 | 설정이 키에 들어간다(관측 기반) |
| `below-min-tokens` | `prev` 전체(공식상) | 0 | 손실이 아니라 **미형성**. `never_formed_tokens`로 따로 센다 |
| `ttl-expiry` | 0 | 전체 | 접두는 같지만 시간이 지나 사라졌다 |
| `unknown` | 0 | 전체 | 방어적 경로. 게이트에서 error |

> **원문의 산술 오류를 바로잡는다.** 리서치 원문은 "대화가 길어질수록 비용이 제곱으로 는다"고 썼지만, 정확히는 ① 매 턴 전체 이력을 다시 보낼 때 **턴당** 비용이 O(n), **누적**이 O(n²)이고 ② 캐시가 살아 있으면 누적이 O(n)에 가까워진다. 이 도구의 `lost_tokens`는 "캐시가 없을 때의 누적"과 "있을 때의 누적"의 차이를 **회차별로** 드러낸다. `lost`가 작아 보이는 짧은 대화(§7.9의 9토큰)도 대화가 길어지면 뒤 전부가 무효라는 점에서 회차당 손실이 커진다.

### 7.7 화해(reconciliation)와 TTL

```python
def reconcile(cause, matched, observed, gap_sec, ttl_sec, tol) -> Reconciliation:
    if observed is None:
        return Reconciliation.UNKNOWN
    if cause in (Cause.MODEL_SWITCH, Cause.SETTINGS_MUTATION):
        return Reconciliation.CONSISTENT if observed == 0 else Reconciliation.PARTIAL_HIT
    expected = matched
    if expected <= 0:
        return Reconciliation.CONSISTENT if observed == 0 else Reconciliation.PARTIAL_HIT
    if observed >= tol * expected:
        return Reconciliation.CONSISTENT
    if observed > 0:
        return Reconciliation.PARTIAL_HIT
    if cause is Cause.OK and gap_sec is not None and ttl_sec is not None and gap_sec > ttl_sec:
        return Reconciliation.TTL
    if cause is Cause.OK:
        return Reconciliation.UNEXPLAINED_MISS
    return Reconciliation.CONSISTENT          # 깨졌으니 못 읽는 것이 정상
```

- `tol=0.5`(기본)인 이유: 토큰 근사 오차가 ±40%다. 0.8로 두면 **정상인데 partial-hit으로 오판**한다. 경계는 `observed >= tol * expected`이므로 **정확히 50%는 consistent**다(`test_partial_hit_boundary`가 0.49/0.50을 고정한다).
- **호출 계약(감사 C4)**: `reconcile`은 `classify`(+below-min) 직후에 **한 번만** 부른다. `cause=ttl-expiry`로 부르면 TTL 분기에 닿지 않으므로 그렇게 부르지 않는다. `ttl`을 돌려받으면 `compare_pair`가 **원인만** `ttl-expiry`로 덮어쓰고 `reconciliation`은 `ttl` 그대로 둔다(§2.1 5단계).
- `gap_sec` = `(cur.ts - prev.ts).total_seconds()`. TTL 기본: Anthropic 300초, OpenAI 1800초(`--ttl`).
- 화해는 **advisory**다. 원인을 바꾸는 것은 `ttl` 하나뿐이고, 그것도 `cause==ok`일 때만이다.

### 7.8 evidence 키 (고정 집합)

| 키 | 타입 | 언제 |
|---|---|---|
| `min_token_state` | `"below"|"above"|"indeterminate"` | 항상 |
| `min_tokens` | int | 항상 |
| `prefix_lower` / `prefix_upper` | int | 항상 |
| `prior_cause` / `prior_offset` | str/int | below-min 후처리 시 |
| `added`/`removed`/`changed` (+`*_count`) | list[int] | tools-order |
| `system_kind` | `"append"|"edit"` | system-edit |
| `unicode_only` | bool | NFC/NFD만 다를 때 |
| `msg_index`, `msg_count_prev`, `msg_count_cur`, `shrink_ratio`, `marker`, `msg_opcode` | int/bool/str | messages |
| `extended` | bool | tail-extend |
| `canonical_only` | bool | 정규는 다른데 정렬 접두가 유지되는데 tail-extend가 아닐 때(§7.10 E9) |
| `settings_keys` (+`settings_ignored`) | list[str] | settings-mutation |
| `gap_sec`, `ttl_sec` | float/int | ok/ttl |
| `canonical_only` | bool | 정규는 다른데 정렬 텍스트가 같을 때(§7.10 E9) |
| `extended` | bool | tail-extend |
| `provider`, `usage_provider` | str | 항상 |

> evidence에 **원문 텍스트를 넣지 않는다**. 이름·키·수치·불리언만.

### 7.9 실측 표 (v1.1 재측정 — 1,024토큰 이상 접두)

**픽스처(계약)**: 시스템 = 3줄 × 33회 = 5,841자, 도구 3개, 메시지 4개, 모델 `claude-sonnet-4-6`. `scratch/pg_probe/v11_verify.py`의 C구역이 이 표를 그대로 출력한다.

- 접두 `point=1520`, `lower=1081`, `upper=2289` → **`min_token_state = above`**(기본 최소치 1,024). 그래서 이 표의 원인들은 below-min 후처리에 **덮이지 않는다**.
- v1.0의 표는 `prev=374`였는데, 그것은 기본 최소치(1,024) **미만**이라 같은 규칙으로 돌리면 모든 break가 `below-min-tokens/lost=0`이 되어 **표 자체가 자기 규칙과 모순**됐다(감사 C5). v1.1은 기본 설정 그대로 돌릴 수 있는 크기로 픽스처를 키워 다시 쟀다.

| 케이스 | cause | kind | offset | matched | prev | lost |
|---|---|---|---:|---:|---:|---:|
| identical | ok | identical | 6283 | 1520 | 1520 | 0 |
| append | ok | append | 6283 | 1520 | 1520 | 0 |
| tail-extend | ok | tail-extend | 6283 | 1520 | 1520 | 0 |
| tools reorder | tools-order | reorder | 20 | 6 | 1520 | 1514 |
| tools definition | tools-order | definition | 22 | 7 | 1520 | 1513 |
| tools add | tools-order | add | 400 | 109 | 1520 | 1411 |
| tools remove | tools-order | remove | 253 | 69 | 1520 | 1451 |
| system append | system-edit | append | 6241 | 1509 | 1520 | 11 |
| system timestamp | system-edit | edit | 6260 | 1514 | 1526 | 12 |
| mid insert | mid-insert | insert | 6249 | 1511 | 1520 | 9 |
| edit previous | mid-insert | edit | 6262 | 1514 | 1520 | 6 |
| truncate | compaction | truncate | 6262 | 1514 | 1520 | 6 |
| summary | compaction | summary | 6249 | 1511 | 1520 | 9 |
| settings | settings-mutation | — | 0 | 0 | 1520 | 1520 |
| model | model-switch | — | 0 | 0 | 1520 | 1520 |

\* `identical`은 정렬 텍스트가 같지만 `offset = len(prev.aligned) = 6283`로 정의한다(§7.2). 그래야 `matched = tokens(prev[:offset]) = prev 전체 = 1520`이 **같은 공식**으로 나온다.
\*\* `settings`·`model`은 접두가 아니라 **캐시키**이므로 `offset=0`, `matched=0`이다(사다리 1·2단계).

**읽는 법 3가지**:
1. **도구 순서 하나로 1,520토큰 중 1,514를 잃는다**(99.6%). 도구 목록이 접두 선두이기 때문이다.
2. **시스템 끝에 타임스탬프를 두면 11~12토큰만 잃는다**(0.8%). 동적 값을 뒤에 두라는 규칙의 정량적 근거다.
3. **중간 삽입은 9토큰만 잃는 것처럼 보이지만** 그 대화가 길면 뒤 전부가 무효다. 이 표는 짧은 대화라 손실이 작다 — `lost`는 접두 크기에 **비례**하고, 메시지 전체 길이가 수만 토큰이면 중간 삽입 한 번이 수만 토큰이 된다.

### 7.10 분류 엣지 표

| # | 상황 | 기대 |
|---|---|---|
| E1 | 두 요청이 완전히 같음 | `ok/identical`, finding 없음, `lost=0` |
| E2 | 메시지 1개 추가 | `ok/append`, `offset=len(prev)`, `lost=0` |
| E3 | 마지막 assistant 메시지가 길어짐 | `ok/tail-extend`, `lost=0` (프레임 길이는 다르지만 정렬 접두는 유지) |
| E4 | 도구만 순서 변경 | `tools-order/reorder`, `tools_set` 해시는 같다 |
| E5 | 도구 설명에 버전 문자열 추가 | `tools-order/definition`, `changed=["read_file"]` |
| E6 | 시스템 끝에 "추가 지시" 추가 | `system-edit/append`, 손실 작음 |
| E7 | 시스템 중간의 날짜 변경 | `system-edit/edit`, `offset_ratio`가 evidence에 |
| E8 | 대화 중간에 system 메시지 삽입 | `mid-insert/insert`, `msg_index` |
| E9 | 메시지의 `tool_call_id`만 변경(본문 동일) | `mid-insert/edit`, `canonical_only=true`, `offset=첫 불일치 메시지 시작`, confidence low. **마지막 메시지의 변경이면 손실이 작다**(짧으면 수 토큰) — 신호는 금액이 아니라 분류다 |
| E10 | 4개 메시지 → 요약 2개 | `compaction/summary` |
| E11 | 마지막 2개 메시지 삭제 | `compaction/truncate` |
| E12 | 3번째 메시지 1개 삭제 | `compaction/drop` |
| E13 | 모델만 변경 | `model-switch`, `matched=0` |
| E14 | `settings.effort` 변경 | `settings-mutation` |
| E15 | `settings.stream` 변경(무시 목록) | `ok/identical` |
| E16 | 접두 900토큰 + 도구 순서 변경 | `below-min-tokens`, `prior_cause=tools-order`, `lost=0`, `never_formed=접두 전체` |
| E17 | 접두가 1,024 근처(구간이 걸침) + 도구 변경 | 원래 원인 유지, `min_token_state=indeterminate` |
| E18 | 접두 동일 + `cached==0` + 간격 400초(Anthropic) — **end-to-end** | `ttl-expiry`, `matched=0`, `lost=prev`, `reconciliation=ttl`, `PG-L206` |
| E19 | 접두 동일 + `cached==0` + 간격 10초 | `ok`, `reconciliation=unexplained-miss`, `PG-L208` |
| E20 | 접두 변경 + `cached`가 **기대의 절반 미만**(그리고 0 초과) | `partial-hit`, `PG-L209` (실측: `reconcile("mid-insert", 365, 200, …)`은 55%이므로 **consistent**다 — v1.0의 "절반 이상" 문구가 틀렸다) |
| E21 | `usage` 없음 | `observed=None`, `reconciliation=unknown`, 집계 제외 |
| E22 | 메시지 0개 → 1개 | `ok/append` |
| E23 | 도구 0개 → 1개 | `tools-order/add` |
| E24 | 정규 해시는 같은데 정렬 텍스트가 다름(불가능) | `PG-X002` 내부 오류 |
| E25 | `cached`가 **정확히** 절반(0.5×expected) | `consistent` (경계 포함). 0.49×expected는 `partial-hit` |
| E26 | 접두 보존 append **+ 설정 변경** | `settings-mutation`(사다리 2단계). v1.0은 `ok`로 삼켰다 |
| E27 | 마지막 메시지의 `tool_call_id`만 변경 | `mid-insert/edit` + `canonical_only=true`(tail-extend가 **아니다** — 정렬 텍스트가 길어지지 않았다) |

---

## 8. 정적 린트 (`lint.py`)

### 8.1 규칙 카탈로그 (20개 — 유일한 목록)

`rule_id`는 계약이다. 추가는 가능하지만 삭제·이름 변경은 금지한다(감사 로그에 남는다).

#### 요청 하나로 판정 (10개)

| id | 이름 | 기본 severity | 조건 | evidence | hint |
|---|---|---|---|---|---|
| **PG-L101** | `below-min-tokens` | 계산(§8.4) | 접두가 최소 캐시 토큰 미만(또는 판정 불가) | `state`, `lower`, `upper`, `min_tokens` | "정적 블록을 앞에 모아 1,024토큰 이상으로" |
| **PG-L102** | `dynamic-system-value` | 계산(§8.3) | 시스템 프롬프트에 비결정 패턴 | `pattern_id`, `offset`, `affected_ratio`, `affected_tokens` | "날짜·세션ID는 시스템 끝이 아니라 메시지 뒤로" |
| **PG-L103** | `dynamic-tool-definition` | 계산(§8.3) | 도구 설명·스키마에 비결정 패턴 | `tool_index`, `tool_name`, `pattern_id`, `offset` | "도구 정의에 버전·날짜를 넣지 않는다" |
| **PG-L104** | `tools-unsorted` | warning | 도구 이름이 정렬돼 있지 않다 | `first_inversion`, `names_hash` | "도구는 항상 같은 정렬 순서로" |
| **PG-L105** | `tools-duplicate` | error | 도구 이름 중복(대소문자 무시) | `name`, `count` | "중복 도구는 스키마·지문을 흔든다" |
| **PG-L106** | `tool-schema-invalid` | error/warning | `required`가 `properties`에 없음, 루트 `type≠object`, `properties`가 객체 아님 | `tool_name`, `problem` | "스키마를 고치지 말고 도구를 하나 더 만든다" |
| **PG-L107** | `tool-choice-unknown` | error | `tool_choice`가 없는 도구를 지목 | `tool_choice` | "`tool_choice`는 `auto`/`none`/`required` 또는 실제 이름" |
| **PG-L108** | `request-scoped-settings` | info | `settings`에 요청별 키(`seed`·`nonce`·`request_id`·`timestamp`) | `keys` | "요청별 값은 설정에 넣지 않는다" |
| **PG-L109** | `no-cache-breakpoint` | info | 접두가 최소치 이상인데 명시적 브레이크포인트 표시가 없다 | `prefix_tokens`, `checked_keys` | "명시 캐시를 쓰면 브레이크포인트를 지정" |
| **PG-L110** | `mid-conversation-instruction` | info | 마지막이 아닌 메시지가 지시문 패턴 | `msg_index`, `pattern_id` | "지시는 뒤에 붙인다(중간 삽입 금지)" |

#### 쌍으로 판정 (10개)

| id | 이름 | 기본 severity | 조건 | evidence |
|---|---|---|---|---|
| **PG-L201** | `tools-removed` | warning | `tools-order/remove` 또는 `add+remove` | `removed`, `removed_count` |
| **PG-L202** | `unknown-cause` | error | `cause=unknown`(방어적 경로) | `hashes` |
| **PG-L203** | `compaction-detected` | warning | `compaction/truncate|drop|summary` | `kind`, `msg_index`, `shrink_ratio` |
| **PG-L204** | `mid-insert-detected` | warning | `mid-insert/insert|edit` | `kind`, `msg_index` |
| **PG-L205** | `settings-mutation` | warning | `settings-mutation` | `settings_keys` |
| **PG-L206** | `ttl-expiry-suspected` | warning | `ttl-expiry` | `gap_sec`, `ttl_sec` |
| **PG-L207** | `below-min-break` | error | `below-min-tokens` | `prior_cause`, `min_tokens` |
| **PG-L208** | `unexplained-miss` | warning | `reconciliation=unexplained-miss` | `expected_read`, `observed_read` |
| **PG-L209** | `partial-hit` | warning | `reconciliation=partial-hit` | `expected_read`, `observed_read` |
| **PG-L210** | `model-switch` | info | `model-switch` | `prev_model`, `cur_model` |

**severity 판정 규칙**: `error`/`warning`/`info`는 위 표의 기본값을 따르되, `PG-L102`·`PG-L103`·`PG-L101`만 §8.3·§8.4의 **계산식**으로 바뀐다(I17이 이 예외를 허용한다).

### 8.2 비결정 패턴 표 (P01~P12)

시스템 프롬프트·도구 정의에 **요청마다 달라지는 값**이 들어가면 그 지점부터 캐시가 죽는다. 패턴은 **앞에서부터 첫 매치**만 보고, 같은 패턴은 최대 3개까지 센다(폭주 방지).

| id | 패턴 | 정규식(요지) | 위험 |
|---|---|---|---|
| P01 | ISO 일시 | `\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b` | 높음 |
| P02 | 날짜 | `\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b` | 높음 |
| P03 | 한국어 날짜 | `\d{4}년\s?\d{1,2}월\s?\d{1,2}일` | 높음 |
| P04 | 시각 | `\b\d{1,2}:\d{2}(?::\d{2})?\b` | 중간(문맥 오탐 가능) |
| P05 | epoch | `\b1[6-9]\d{8}(?:\d{3})?\b` | 높음 |
| P06 | UUID | `\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b` | 높음 |
| P07 | 긴 hex | `\b[0-9a-f]{16,}\b` | 높음 |
| P08 | 요청 카운터 | `(request|call|attempt|turn|step|요청|시도|턴)\s*#?\s*\d{1,6}\b` | 높음 |
| P09 | 세션 ID | `(session|thread|trace|span|run|conversation)[_-]?id\s*[:=]\s*[A-Za-z0-9_-]{6,}` | 높음 |
| P10 | pid/port | `\b(?:pid|port)\s*[:=]\s*\d{2,6}\b` | 중간 |
| P11 | 경과시간 | `\b(?:uptime|elapsed|latency|duration)\s*[:=]?\s*\d+(?:\.\d+)?\s*(?:ms|s|sec|초)\b` | 중간 |
| P12 | 버전 문자열 | `\bv\d+\.\d+\.\d+\b` | 낮음(**의도적** 변경일 수 있다) |

- P12만 **info 고정**이며, "버전을 올렸다면 그것은 의도된 캐시 무효화"라는 hint를 붙인다.
- P04·P10·P11은 단독으로는 `warning`을 넘지 못한다(오탐 위험). `PG-L102`의 severity 계산에서 **상한**을 적용한다.
- 패턴은 `--rules-file JSON`으로 확장할 수 있다(`[{"id":"P13","regex":"...","weight":"high"}]`). 사용자 정규식은 **컴파일 실패 시 `PG-U006`**(exit 1)로 거부한다.

### 8.3 `PG-L102`/`PG-L103` severity 계산

동적 값이 **어디에** 있는지가 손실의 크기를 정한다. 그 지점 뒤의 접두가 전부 무효화되기 때문이다. 따라서 분자도 분모도 **정렬 텍스트 좌표**로 재야 한다(감사 M6).

```python
# 정렬 텍스트 좌표(§4.4). tools는 0에서 시작, system은 도구 뒤, messages는 시스템 뒤.
BLOCK_START = {"tools": 0,
               "system": rendered.aligned_tools_len,
               "messages": rendered.aligned_messages_start}
block_start = BLOCK_START[block]

affected = len(rendered.aligned) - (block_start + offset)   # 그 지점 뒤의 접두 **전부**
affected_ratio = affected / max(1, len(rendered.aligned))
if affected_ratio >= 0.20:
    severity = ERROR
elif affected_ratio >= 0.05:
    severity = WARNING
else:
    severity = INFO
# 패턴 상한(P04·P10·P11)은 한 단계 낮춘다: ERROR→WARNING, WARNING→INFO. P12는 info 고정.
```

> **v1.0 공식의 결함(감사 M6).** v1.0은 `affected = len(block_text) - offset`, 분모는 `len(prefix_aligned)`였다. 분자는 **그 블록의 나머지**, 분모는 **접두 전체**라서, 블록 뒤에 붙는 것(시스템 뒤의 메시지, 도구 N 뒤의 도구 N+1…)을 하나도 세지 않았다. 산문은 "그 지점 뒤의 접두가 전부 무효화된다"고 정확히 썼지만 공식이 그것을 반영하지 않았다. 결과적으로 **가장 흔한 실수(도구 설명 속 UUID, 시스템 끝 날짜)의 위험도가 `info`로 깔렸다**. 예전 표의 "도구 설명 끝 UUID → 0.03 → info"는 실제로 **error 급**이었다.

| 예 | 접두(문자) | `block_start` | offset | affected | ratio | severity |
|---|---:|---:|---:|---:|---:|---|
| 4,000토큰 시스템의 맨 앞에 `2026-12-08` | 14,000 | 0 | 10 | 13,990 | **0.999** | error |
| 4,000토큰 시스템의 끝에 오늘 날짜, **뒤에 메시지 없음** | 14,000 | 0 | 13,990 | 10 | **0.001** | info |
| 도구 2,000 + 시스템 1,000, **첫 도구 설명 끝의 UUID** | 10,500 | 0 | 6,990 | 3,510 | **0.334** | **error**(v1.0: info) |
| 같은 접두, 시스템 중간(시스템 시작 500토큰 지점) | 10,500 | 7,000 | 1,750 | 1,750 | **0.167** | warning |
| 시스템 1,000 + 메시지 3,000, **시스템 끝 날짜** | 14,000 | 3,500 | 3,490 | 7,010 | **0.501** | **error**(v1.0: info) |

> 실측 감각: 1,520토큰 접두에서 시스템 끝 타임스탬프는 **11~12토큰** 손실(0.8%)이었다(§7.9). 같은 타임스탬프가 시스템 **앞**에 있으면 1,520토큰 전부가 무효다. 그러나 **시스템 끝이라도 뒤에 긴 대화가 있으면** 그 뒤가 통째로 무효이므로 위험도가 올라간다(마지막 행). 이것이 v1.1의 판정이다.

### 8.4 `PG-L101` severity

| `min_token_state` | severity |
|---|---|
| `below` | **error** |
| `indeterminate` | warning |
| `above` | 규칙 미발행 |

### 8.5 `PG-L104`~`PG-L110` 판정 세부

- **L104**: `names = [normalize_tool(t)["name"] for t in tools]`; `sorted(names, key=str.casefold)`와 다르면 `first_inversion` = 처음 어긋난 인덱스. 이름이 2개 미만이면 미발행.
- **L105**: `Counter(n.casefold())`에서 2 이상인 이름. `PG-L105`는 **error**다(중복은 프로바이더가 거부할 수 있고, dict 접힘으로 분류가 흐려진다).
- **L106**: 문제를 하나만 보고한다(우선순위: 루트 타입 → properties 타입 → required 타입 → required 미정의). `schema is None`은 **미발행**(스키마 없는 도구는 정상).
- **L106 (불안정 키)**: `properties`의 키 이름에 공백·제어문자·비ASCII 유사문자(예: 키릴 `а` U+0430)가 섞여 있으면 `problem="unstable_key"`로 **warning**을 낸다. 이런 키는 도구 스키마가 조용히 어긋나는 원인이다(사람이 같은 이름으로 본다).
- **L201 hint**: 도구를 목록에서 빼지 말고 `tool_choice="none"` 또는 `allowed_tools`로 막으세요. 목록에서 빼면 도구 블록 뒤가 전부 무효가 됩니다.
- **L107**: `tool_choice`가 문자열이고 `{"auto","none","required","any"}`에 없으며 도구 이름에도 없으면 error. 객체형(`{"type":"tool","name":...}`)이면 `name`을 꺼내 같은 검사.
- **L108**: `settings` 최상위 키 ∩ `{"seed","nonce","request_id","requestId","timestamp","now"}`.
- **L109**: 접두가 최소치 이상이고, `settings`·`messages` 어디에도 `cache_control`·`prompt_cache_options`·`prompt_cache_breakpoint`·`cache_breakpoints`가 없으면 info.
- **L110**: `messages[:-1]`에서 `role in {"user","system"}`이고 본문이 `^\s*(추가\s*지시|지시\s*:|IMPORTANT\s*:|NOTE\s*:|Instruction\s*:|#\s*지시)`에 맞으면 info. **마지막 메시지는 제외**한다(정상 위치).

### 8.6 폭주 방지와 규칙 설정

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--disable RULE[,RULE]` | 없음 | 규칙 끄기(감사 로그에 기록) |
| `--enable RULE` | 없음 | `--disable`보다 우선 |
| `--severity RULE=level` | 없음 | 기본 severity 덮기(`L102=warning`) |
| `--max-findings-per-rule` | 50 | 규칙별 상한. 넘으면 `suppressed` 카운트만 |
| `--min-severity` | `info` | 출력 하한 |
| `--rules-file PATH` | 없음 | 사용자 패턴(P13+) |

- 규칙을 끄면 그 사실을 **감사 로그 `run` 레코드에** 남긴다(`"disabled_rules": ["PG-L104"]`). 나중에 "왜 안 잡혔나"를 추적할 수 있어야 한다.
- `--max-findings-per-rule`은 **조용한 억제가 아니다**. `Totals.findings_suppressed`에 합계가 남고, 텍스트 출력에 `(억제 37건)`이 붙는다.
- **`--min-severity`는 게이트를 끄지 않는다(감사 m18).** 게이트 판정은 **필터 전** 전체 finding으로 하고(§11.3 `gate_failed`), 출력에서 걸러진 수를 `gate.reasons`에 `suppressed:<N>` 항목으로 적는다. v1.0은 게이트가 **출력 목록**을 훑었기 때문에 `--fail-on warning --min-severity error` 조합이 게이트를 조용히 꺼 버렸다(경고를 숨기면 경고로 실패할 수 없다).

### 8.7 마스킹 (원문 보호)

`Finding.message`·`hint`에는 원문을 넣지 않는다. `--include-snippets`일 때만, 그리고 **마스킹 후** 넣는다.

```python
_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),        # base64 blob
]

def mask(text: str, limit: int = 120) -> str:
    for pat in _SECRET_PATTERNS:
        text = pat.sub("<redacted>", text)
    text = text.replace("\x00", " ").replace("\x1e", " ").replace("\x02", " ")
    return text[:limit] + ("…" if len(text) > limit else "")
```

- `doctor`가 마스킹 자기검사를 한다(D10): 알려진 가짜 키 5종이 출력에서 사라지는지.

### 8.8 린트 엣지 표

| # | 입력 | 기대 |
|---|---|---|
| L1 | 정렬된 도구 3개, 시스템에 날짜 없음, 접두 큼 | finding 0 |
| L2 | 도구 `["b","a"]` | L104 warning, `first_inversion=0` |
| L3 | 도구 `["a","A"]` | L105 error |
| L4 | `required: ["x"]`, `properties: {}` | L106 error `problem="required_not_in_properties"` |
| L5 | `tool_choice: "web"` (도구에 없음) | L107 error |
| L6 | 시스템에 `2026-12-08T02:27:57Z`가 맨 앞 | L102 error |
| L7 | 시스템에 `2026-12-08T02:27:57Z`가 맨 끝, **뒤에 메시지 없음** | L102 info |
| L8 | 도구 설명에 `v2.1.0` | L103 info(P12 고정) |
| L9 | 접두 900토큰 | L101 error(state=below) |
| L10 | 접두 1,020토큰(구간이 1,024를 걸침) | L101 warning(state=indeterminate) |
| L11 | `settings: {"seed": 42}` | L108 info |
| L12 | 마지막이 아닌 user 메시지 `"추가 지시: …"` | L110 info |
| L13 | `--disable PG-L104` | finding 0, `run.disabled_rules`에 기록 |
| L14 | 같은 규칙 100건 | 50건 출력 + `suppressed=50` |
| L15 | `--include-snippets` + `sk-abcdef123456` | 출력에 `<redacted>` |
| L16 | `properties` 키에 `а`(키릴)와 `a`(라틴)가 섞임 | L106 warning `unstable_key` |
| L17 | 시스템 끝 타임스탬프 + 3,000토큰 메시지 | L102 **error**(§8.3 마지막 행 — 뒤가 무효화된다) |
| L18 | 첫 도구 설명 끝 UUID | L103 **error**(v1.0: info) |

---

## 9. 가격과 손실 (`pricing.py`, `loss.py`)

### 9.1 금액 단위

- 내부 단위는 **정수 나노달러**(`1 USD = 1_000_000_000 nano`). `float`은 회계 경로에 없다(I12).
- 단가 파일은 **USD / 100만 토큰**으로 쓰고, 파싱에서 `nano/토큰 = round(USD_per_M × 1000, HALF_UP)`로 바꾼다.

```python
def usd_per_mtok_to_nano_per_token(value: Decimal) -> int:
    return int((value * Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
```

| USD / 1M | nano / 토큰 | 검산 |
|---|---:|---|
| 3.00 | 3,000 | 3.00 × 1000 = 3000 |
| 0.30 | 300 | |
| 3.75 | 3,750 | |
| 1.5625 | 1,563 | 1562.5 → HALF_UP |
| 0.125 | 125 | |

> 1.5625 같은 값은 nano/토큰에서 0.5 nano가 반올림된다(상대오차 0.03%). 토큰 근사 오차(±40%)에 비하면 무시 가능하며, **반올림 규칙을 고정**해 재현성만 지킨다.

### 9.2 가격 파일 형식

```json
{
  "version": 1,
  "unit": "usd_per_million_tokens",
  "default": null,
  "models": {
    "claude-sonnet-4-6": {"input": 3.00, "cache_read": 0.30, "cache_write": 3.75, "output": 15.00},
    "claude-opus-4-6":   {"input": 15.00, "cache_read": 1.50, "cache_write": 18.75, "output": 75.00},
    "claude-haiku-4-5":  {"input": 0.80, "cache_read": 0.08, "cache_write": 1.00, "output": 4.00},
    "gpt-5.6":           {"input": 1.25, "cache_read": 0.125, "cache_write": null, "output": 10.00},
    "gpt-5.6-mini":      {"input": 0.25, "cache_read": 0.025, "cache_write": null, "output": 2.00},
    "free-local":        {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
  }
}
```

검증(`PriceTable.load`):

| 조건 | 결과 |
|---|---|
| 음수·문자열 숫자·`NaN` | `PG-U007`(exit 1) |
| `cache_read > input` | `PG-U007` (읽기가 더 비쌀 수 없다) |
| `cache_write < cache_read` | `PG-U007` (**둘 다 수치일 때만**) |
| `cache_write`가 `null` | **허용** — 암묵 캐시 프로바이더(OpenAI). 계산에서 `W := I`(§9.4) |
| `cache_write`가 수치 | 프로바이더가 캐시 쓰기를 **별도 과금**한다는 뜻(Anthropic) |
| `version != 1` | `PG-U007` |
| 모델 키 없음 | 허용(해석 사다리로 내려간다) |
| `default`가 객체 | 그 값을 최후 기본값으로 |

### 9.3 모델 해석 사다리

```python
def resolve(self, model: str) -> ModelPrice | None:
    if model in self.models:                       # 1. 정확 일치
        return self.models[model]
    tail = model.rsplit("/", 1)[-1]                # 2. 벤더 접두 제거(openai/gpt-5.6)
    if tail in self.models:
        return self.models[tail]
    candidates = [k for k in self.models if model.startswith(k) or tail.startswith(k)]
    if candidates:                                 # 3. 가장 긴 접두 일치
        return self.models[max(candidates, key=len)]
    return self.default                            # 4. default(없으면 None)
```

- `None`이면 `lost_nano=None`이고 경고 `PG-W005`("단가 없음 — 토큰만 계산")를 낸다. **0원으로 취급하지 않는다**(거짓 0을 만들지 않는다).
- `--strict-prices`면 `PG-U008`(exit 1)로 중단한다(CI에서 "모든 모델에 단가가 있어야 한다"를 강제).

### 9.4 비용 공식 (정확한 정의)

```python
I = price.input_nano        # 비캐시 입력 1토큰
R = price.cache_read_nano   # 캐시 읽기 1토큰
W = price.cache_write_nano  # 캐시 쓰기 1토큰. **null이면 I** (암묵 캐시: 쓰기를 따로 과금하지 않는다)

saved_nano      = observed_read        * max(0, I - R)          # 캐시가 실제로 아낀 돈
lost_nano       = lost_tokens          * max(0, W - R)          # 미스 1회의 초과 비용
never_formed    = prefix_tokens        * max(0, I - R)          # 캐시가 없어 매 요청 치르는 차액
```

- **`lost_nano`가 `W - R`인 이유**: 이상적인 세계에서는 그 토큰을 **읽기(R)** 로 가져왔다. 실제로는 **쓰기(W)** 로 다시 만들어야 했다. 차액이 손실이다.
- **가격표의 `cache_write`와 usage의 `cache_write`는 다른 축이다(감사 M16).** ① **usage**의 `cache_write`는 **관측값**이다 — OpenAI는 보고하지 않으므로 0이다(§6.4). ② **가격표**의 `cache_write`는 **프로바이더가 캐시 쓰기를 별도 과금할 때만** 채운다(Anthropic 3.75). OpenAI 시드는 `null`이고, **`null`이면 `W := I`** 다.
  v1.0은 시드에 OpenAI `cache_write=1.5625`를 넣고 동시에 "`cache_write==0`이면 `W=I`"라고 적어, **같은 요청의 손실액이 두 값 중 무엇인지 미정**이었다(`gpt-5.6`: `W-R=1438 nano` vs `I-R=1125 nano` — **28% 차이**). 게이트(`--max-loss-usd`)가 이 값을 쓰므로 CI 통과/실패가 갈수 있었다.
- **손실·절감 금액은 `cur.model`의 단가로 계산한다(감사 m13).** `model-switch`(opus→haiku)에서 단가가 20배 차이 나므로 어느 쪽을 쓰는지 고정해야 한다. `prev`의 손실을 `cur`의 단가로 계산하는 것은 근사이며, `evidence["prices"]`에 **두 모델의** `input`/`cache_read`/`cache_write`(nano)를 남겨 감사 로그만으로 재계산할 수 있게 한다.
- `saved_nano`는 **관측된** `cached_read`로만 계산한다(추정으로 "아꼈다"고 말하지 않는다).
- 금액은 `int`이며 `None`(단가 없음)과 `0`(무료 모델)을 구분한다.

### 9.5 내장 시드

| 모델 | input | cache_read | cache_write | output | 비고 |
|---|---:|---:|---:|---:|---|
| `claude-sonnet-4-6` | 3.00 | 0.30 | 3.75 | 15.00 | **예시값** |
| `claude-opus-4-6` | 15.00 | 1.50 | 18.75 | 75.00 | 예시값 |
| `claude-haiku-4-5` | 0.80 | 0.08 | 1.00 | 4.00 | 예시값 |
| `gpt-5.6` | 1.25 | 0.125 | `null` | 10.00 | 예시값. OpenAI는 캐시 쓰기를 따로 과금하지 않는다 → `W=I` |
| `gpt-5.6-mini` | 0.25 | 0.025 | `null` | 2.00 | 예시값 |
| `free-local` | 0 | 0 | 0 | 0 | 로컬 모델 |

- README·`doctor`(D09)가 **"구조 검증용이며 실제 청구와 다를 수 있다"** 를 출력한다.
- 가격 파일을 주면 **내장 시드를 완전히 대체**한다(부분 병합 아님). 병합은 "어느 값이 쓰였는지"를 흐린다.

### 9.6 손실 엣지 표

| # | 상황 | 기대 |
|---|---|---|
| X1 | 단가 없는 모델 | `lost_nano=None`, `PG-W005` |
| X2 | `cache_read == input` (읽기가 공짜) | `saved_nano=0`, `lost_nano=lost*W` |
| X3 | `lost_tokens=0` | `lost_nano=0` (`None` 아님) |
| X4 | 무료 모델 | 모든 금액 0, finding 없음 |
| X5 | `observed_read > input_total` | usage invalid → `saved_nano=None`, `PG-W011` |
| X6 | 접두가 최소치 미만 | `lost_nano=0` + `never_formed_nano>0` |
| X7 | `--strict-prices` + 미지 모델 | exit 1 |
| X8 | 가격 파일이 음수 | exit 1 (`PG-U007`) |
| X9 | 1,000만 토큰 손실 | `int` 오버플로 없음(파이썬 int), 표시는 `$12.3450` |
| X10 | 가격표 `cache_write`가 `null`(OpenAI) | `W := I`로 계산 — `lost_nano = lost × (I - R)` |

---

## 10. 감사 로그와 리포트 (`audit.py`, `report.py`)

### 10.1 왜 JSONL이고 SQLite가 아닌가 (D1)

| 기준 | JSONL | SQLite |
|---|---|---|
| Windows 안정성 | append는 파일 하나, 락 없음 | WAL·`database is locked`·손상 복구 |
| 감사 가능성 | `tail`, `jq`, `grep`, `git diff` | 별도 쿼리 필요 |
| 스키마 진화 | 레코드에 `v` 필드 | 마이그레이션 |
| 동시 쓰기 | **작성자 1명 가정**(문서화) | 다중 프로세스 안전 |
| 재현성 | 입력 스냅샷 + 인자로 언제든 재실행 | 상태가 쌓이면 "그때 무엇을 봤나"가 흐려짐 |

> 다중 작성자가 필요하면 후속에서 SQLite 인덱스(§18). 지금은 **한 번에 한 프로세스가 한 파일에 쓴다**를 계약으로 둔다(같은 `--audit`에 두 프로세스가 쓰면 줄이 섞일 수 있고, `AuditReader`가 그 줄을 `PG-S004`로 잡는다).

### 10.2 레코드 4종 (정확한 스키마)

**`run`** — 분석 시작. **각 런의** 첫 줄(같은 `--audit` 파일에 여러 런이 append될 수 있다 — 감사 m11).

```json
{"type":"run","v":1,"run_id":"3f2a9c1d8e4b7a06","started_at":"2026-12-08T02:27:57Z",
 "tool_version":"0.1.0","render_version":"PG-R1",
 "input":{"name":"snapshots.jsonl","sha256":"9c1f…","bytes":1048576},
 "args_fingerprint":"b41d7c0a9e52f318",
 "args":{"session":null,"from":null,"to":null,"on_invalid":"fail","min_tokens":null,
         "min_tokens_model":{},"ttl":null,"chars_per_token":null,"assume_tz":"UTC",
         "usage_format":"auto","prices":"default","prices_sha256":"…","include_snippets":false,
         "repair_order":false,"allow_empty":false,"strict_schema":false,"allow_large":false,
         "normalize_nfc":false,"collect_verdicts":false,"verify_every":50,
         "max_line_bytes":8388608,"max_tools":512,"max_messages":10000,"max_sessions":20000,
         "max_session_bytes":67108864,"max_skip":0,
         "disable":[],"enable":[],"severity":{},"max_findings_per_rule":50,"min_severity":"info",
         "rules_file":null,"rules_file_sha256":null,
         "fail_on":"error","max_loss_usd":null,"min_hit_rate":null},
 "policy":{"min_tokens":1024,"ttl_sec":300,"hit_tolerance":0.5,"settings_ignored":["stream","timeout"]},
 "disabled_rules":[]}
```

> 이 `args`는 **§11.2 옵션 표와 1:1**이다. 옵션을 추가하면 `test_audit.py::test_run_args_matches_option_table`이 빨개진다(둘을 같이 고치지 않으면 통과하지 않는다). `prices_sha256`·`rules_file_sha256`은 파일 내용의 해시이며, 경로 문자열은 넣지 않는다(경로 노출 최소화 — §13 W15). `args.rules_file`은 **basename**만이고 `args_fingerprint`는 이 키를 아예 쓰지 않는다 — 같은 내용·다른 경로가 같은 `run_id`가 되어야 중복 집계가 맞다(감사 A-10). `args.prices`는 `"default"` 또는 `"file:<sha8>"`다.

**`request`** — 스냅샷 1건. **원문 없음.**

```json
{"type":"request","v":1,"run_id":"3f2a9c1d8e4b7a06","session":"s-01","seq":3,
 "ts":"2026-12-08T02:28:31Z","model":"claude-sonnet-4-6",
 "prefix":"d8e321ad86ab20b4c7035e8ad08dd15d","cache_key":"fdfdf89557482843a204e19ba0c6960d",
 "tokens":{"prefix":1520,"lower":1081,"upper":2289},
 "usage":{"provider":"anthropic","input_total":1560,"cached_read":0,"cache_write":1514,"output":80,"valid":true},
 "cause":"tools-order","kind":"reorder","block":"tools","offset":20,
 "matched":6,"lost":1514,"never_formed":0,"lost_nano":5223300,"saved_nano":0,
 "never_formed_nano":0,
 "reconciliation":"consistent","findings":["PG-L104"]}
```

**`session`** — 세션 요약. 세션이 끝날 때 한 줄.

```json
{"type":"session","v":1,"run_id":"…","session":"s-01","requests":12,"pairs":11,"breaks":3,
 "by_cause":{"ok":8,"tools-order":2,"system-edit":1},
 "first_ts":"…","last_ts":"…","models":["claude-sonnet-4-6"],
 "input_total":8420,"cached_read":5310,"hit_rate":0.6306,
 "lost":1204,"lost_nano":4153800,"saved_nano":14337000,
 "never_formed_tokens":0,"never_formed_nano":0,
 "findings":5,"skipped_in_session":0,"incomplete":false}
```

**`run_end`** — 분석 종료. 없으면 **미완료 런**이다.

```json
{"type":"run_end","v":1,"run_id":"…","finished_at":"…","status":"ok",
 "records":120,"skipped":0,"invalid_usage":2,"findings_suppressed":0,
 "totals":{"sessions":9,"breaks":14,"lost":9820,"lost_nano":33879000,"saved_nano":143370000},
 "exit_code":0}
```

규칙:

- 모든 레코드는 **한 줄에 하나의 JSON**, `ensure_ascii=False`, `separators=(",",":")`, `newline="\n"`.
- **원문 금지**: `system`·`messages`·`content`·`snippet` 키가 있으면 `test_audit.py::test_no_raw_text`가 실패한다. 감사 레코드의 화이트리스트는 위 4개 스키마뿐이다.
- 경로는 `input.name`만(파일명). 절대 경로를 넣지 않는다.
- `run_id` = `H(input.sha256 + "\n" + canon(args_fingerprint))[:16]` (64비트 — 32자 중 앞 16자). **결정적**이므로 같은 입력·같은 인자를 다시 돌리면 같은 `run_id`가 나오고, `report --dedupe`가 최신 것만 센다.
- **`args_fingerprint`는 "유효 설정 전체"다(감사 M11).** v1.0은 `session`·`on_invalid`·`min_tokens`·`ttl`·`chars_per_token`·`prices`·`include_snippets`만 넣어, ① `--from`만 바꿔 두 번 돌려도 **같은 `run_id`** 가 나와 `--dedupe`가 한쪽을 조용히 버렸고 ② 감사 로그만으로 그 런을 **재현할 수 없었으며** ③ `RENDER_VERSION`이 올라가도 옛 런과 같은 id가 되었다. 이제 `args`(§11.2 옵션 표 전체) + `tool_version` + `render_version` + `prices_sha256` + `rules_file_sha256`의 `canon`이 입력이다. 테스트: **`--from`만 바꾼 두 런의 `run_id`가 다르다.**
- 부분 실패: `run_end`가 없으면 `AuditReader`가 `incomplete=True`로 표시하고 `report`가 기본 제외한다(`--include-partial`로 포함).

### 10.3 `AuditWriter` / `AuditReader`

```python
class AuditWriter:
    def __init__(self, path: Path, header: Mapping[str, Any], *, clock=utcnow) -> None: ...
    def write_request(self, rec: Mapping[str, Any]) -> None: ...
    def write_session(self, rec: Mapping[str, Any]) -> None: ...
    def finish(self, *, status: str, totals: Mapping[str, Any], exit_code: int) -> None: ...
    def __enter__(self) -> "AuditWriter": ...
    def __exit__(self, *exc) -> None:      # 예외로 끝나면 status="aborted"로 run_end를 쓴다
        ...
```

- 열기: `open(path, "a", encoding="utf-8", newline="\n")`. 부모 디렉터리가 없으면 만들지 않고 `PG-S001`.
- 쓰기 실패(`OSError`): `PG-S002`(exit 5). **분석을 계속하지 않는다**(감사가 없으면 결과를 신뢰할 수 없다는 계약).
- `__exit__`에서 예외가 났으면 `run_end`에 `status="aborted"`와 `error.code`를 남긴다. 프로세스가 `SIGKILL`되면 `run_end`가 아예 없다 — 그것도 미완료로 읽힌다.
- `AuditReader.iter_records(path)`: 줄 단위, 손상 줄은 `PG-S004`(exit 5)로 **중단**한다(부분 집계를 완전한 집계로 착각하지 않게). `--skip-corrupt`는 명시 옵션이며 **`--max-skip`과 함께만** 동작한다(`--max-skip` 기본 10).

### 10.4 `report` 집계 정의

| 지표 | 정의 | 주의 |
|---|---|---|
| `requests` | 레코드 수 | 미완료 런 제외(기본) |
| `hit_rate_weighted` | `Σ cached_read / Σ input_total` (valid usage만) | **주 지표**. 길이 가중 |
| `hit_rate_mean` | `mean(cached_read/input_total)` | 짧은 요청이 과대 대표됨 |
| `hit_rate_p50` | 중앙값 | `--max-records`(기본 200만) 넘으면 `null` |
| `breaks` | `cause != ok` 쌍 수 | `below-min`·`ttl` 포함 |
| `by_cause` | 원인별 쌍 수 | 내림차순 |
| `lost_tokens` | `Σ lost` | |
| `lost_usd` | `Σ lost_nano / 1e9` | 단가 없으면 `null` + `PG-W005` |
| `saved_usd` | `Σ saved_nano / 1e9` | |
| `never_formed_tokens` | 최소치 미만 요청의 접두 토큰 합 | |
| `unexplained` / `partial` | 화해 결과 건수 | 정적 모델의 오차를 드러낸다 |

- `--by cause|session|model|day`는 그룹 표를 하나 더 낸다. `day`는 `ts`의 **UTC 날짜**다(로컬 시간대 아님 — 감사 로그가 UTC이므로).
- `--since`/`--until`은 ISO8601, 경계 포함.
- `--dedupe`(기본 on): 같은 `run_id`가 여러 번 있으면 **가장 최근 `run_end`** 만 쓴다. `--no-dedupe`는 전부 센다(재실행 비교용).

### 10.5 출력 형식

- **text**(기본): 사람이 읽는 요약. 폭 80자, 색 없음(기본), 표는 공백 정렬.
- **md**: README·PR 코멘트용. 표 3개(요약·원인·세션 상위 N).
- **json**: §11.9 스키마. `--json`은 `text`를 대체한다(둘 다 나가지 않는다).

---

## 11. CLI 상세 (`cli.py`)

### 11.1 공통 규칙

```python
def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is None:
            continue
        try:
            if stream is sys.stdin:
                reconf(encoding="utf-8", errors="replace")
            else:
                reconf(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:      # argparse 오류를 exit 1로 통일
        raise UsageError(f"{message} (도움말: {self.prog} --help)", code="PG-U001")
```

- **전역 옵션은 부모 파서에만 기본값을 두고, 서브파서 사본은 `default=argparse.SUPPRESS`** 로 정의한다. (stream-guard 감사 C-4와 같은 함정: 서브파서 기본값이 전역 값을 덮어쓴다.)

```python
GLOBAL = (
    ("--json", dict(action="store_true")),
    ("--quiet", dict(action="store_true")),
    ("--no-color", dict(action="store_true")),
    ("--include-snippets", dict(action="store_true")),
    ("--debug", dict(action="store_true")),
)

def _add_global(parser, *, suppress: bool) -> None:
    for flag, kw in GLOBAL:
        parser.add_argument(flag, default=argparse.SUPPRESS if suppress else False, **kw)
```

- `SIGINT`: 기본 처리(KeyboardInterrupt) → `PG-C001` 메시지 + **exit 130**. 두 번째 `Ctrl+C`는 즉시 종료(`os._exit(130)`).
- `BrokenPipeError`: `sys.stdout`을 `os.devnull`로 바꾸고 exit 0(파이프 소비자가 먼저 닫은 것은 정상).
- 모든 오류는 `--json`에서 `{"error":{"code","message","hint"}}`로 나가고 **traceback을 내보내지 않는다**.
- 입력 `-` = stdin.

### 11.2 옵션 표 (계약 — `run.args`와 1:1)

> **게이트 옵션**(`--fail-on`·`--max-loss-usd`·`--min-hit-rate`)은 **`analyze` 전용**이다(`diff`는 자체 규칙으로 exit 3, `report`는 게이트 없음). `--fail-on`만 `lint`에서도 유효하고, `lint`에 `--max-loss-usd`·`--min-hit-rate`를 주면 **사용 오류(`PG-U004`, exit 1)** 다 — 쌍이 없어 손실·히트율을 계산할 수 없으므로 “항상 통과하는 게이트”를 광고하지 않는다(감사 M5). 나머지는 표에 적힌 명령에서 쓴다. 이 표가 **인자 해시(§10.2 `args_fingerprint`)의 단일 소스**다.

**(a) 전역·출력**

| 옵션 | 기본 | 명령 | 의미 |
|---|---|---|---|
| `--json` | off | 전체 | 기계 판독 출력(단일 객체) |
| `--quiet` | off | 전체 | 요약만(진행 메시지 없음) |
| `--no-color` | off | 전체 | 색 없음(기본도 색 없음 — tty에서만 색) |
| `--include-snippets` | off | analyze/lint/diff | finding에 **마스킹된** 스니펫 포함 |
| `--debug` | off | 전체 | 스택 트레이스·중간 통계 |
| `--format text\|md\|json` | `text` | analyze/report | 출력 형식(`--json`은 `--format json`의 별칭) |

**(b) 게이트(analyze·lint)**

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--fail-on error\|warning\|info\|never` | `error` | 게이트 임계 |
| `--max-loss-usd USD` | 없음 | 총 손실 상한(넘으면 exit 3) |
| `--min-hit-rate R` | 없음 | 관측 히트율 하한(넘지 못하면 exit 3) |

**(c) 입력·해석**

| 옵션 | 기본 | 명령 | 의미 |
|---|---|---|---|
| `--audit PATH` | 없음 | analyze | 감사 로그(append) |
| `--out PATH` | 없음 | analyze/report | 요약 출력 파일(원자적 교체, §13 W3) |
| `--session ID` | 없음 | analyze | 그 세션만 분석 |
| `--from TS` / `--to TS` | 없음 | analyze/report | 창(경계 포함) |
| `--default-session NAME` | 없음 | analyze | `session_id` 없을 때 |
| `--repair-order` | off | analyze | **2패스 색인·재읽기**(§2.3). stdin과 조합 불가 |
| `--allow-empty` | off | analyze | 레코드 0건을 성공 |
| `--strict-schema` | off | analyze/lint | 별칭을 끄고 정식 이름만 |
| `--allow-large` | off | analyze/lint | 도구/메시지 수 상한 해제 |
| `--skip-corrupt` | off | report | 감사 로그 손상 줄 건너뛰기(`--max-skip` 필요) |
| `--allow-symlink-out` | off | analyze/report | `--out`이 심링크여도 허용(§13 W7) |
| `--normalize-nfc` | off | analyze/lint/diff | 유니코드 NFC 정규화(옵트인) |
| `--on-invalid fail\|skip` | `fail` | analyze/lint | 손상 행 정책 |
| `--max-skip N` | 0(skip 모드 10) | analyze/lint/report | skip 상한 |
| `--max-line-bytes N` | 8 MiB | analyze/lint | 라인 상한 |
| `--max-tools N` / `--max-messages N` | 512 / 10,000 | analyze/lint | 개수 상한 |
| `--max-sessions N` | 20,000 | analyze | 세션 상한 |
| `--max-session-bytes N` | 64 MiB | analyze | `--repair-order` **색인** 상한(§2.3) |
| `--max-records N` | 2,000,000 | report | p50 계산 상한 |
| `--assume-tz TZ` | `UTC` | analyze | naive `ts`에 쓸 시간대(기본은 `timezone.utc` 객체, §6.3) |
| `--usage-format auto\|openai\|anthropic` | `auto` | analyze | usage 해석 강제(§6.4) |
| `--prices PATH` | 내장 시드 | analyze/lint/report/doctor | 단가 JSON |
| `--strict-prices` | off | analyze | 단가 없는 모델이 있으면 exit 1 |
| `--chars-per-token F` | 없음 | analyze/lint/diff | 토큰 근사 계수 고정 |
| `--min-tokens N` | 없음 | analyze/lint/diff | 최소 캐시 토큰(1순위) |
| `--min-tokens-model NAME=N` | 없음 | analyze/lint/diff | 모델별 최소 토큰(**반복 가능**, 2순위 — §5.3) |
| `--ttl SEC` | 프로바이더 기본 | analyze | TTL 추정 |
| `--settings-ignore KEY[,KEY]` | 내장 8개 | analyze | 설정 비교에서 무시할 최상위 키 **추가** |
| `--verify-every N` | 50 | analyze | 증분 토큰 검증 주기(§5.4) |
| `--collect-verdicts` | off | analyze | `AnalysisResult.verdicts` 채우기 |
| `--no-report` | off | analyze | 요약 출력 끄기(감사만) |

**(d) 규칙(analyze·lint)**

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--disable RULE[,RULE]` | 없음 | 규칙 끄기(감사 로그 기록) |
| `--enable RULE` | 없음 | `--disable`보다 우선 |
| `--severity RULE=LEVEL` | 없음 | 기본 severity 덮기 |
| `--max-findings-per-rule N` | 50 | 규칙별 출력 상한 |
| `--min-severity LEVEL` | `info` | **출력** 하한(게이트는 영향 없음 — §8.6) |
| `--rules-file PATH` | 없음 | 사용자 패턴 파일 |
| `--rule ID[,ID]` / `--list-rules` | 없음 | `lint` 전용 |

> v1.0에서 본문이 쓰는데 이 표에 없던 **유령 옵션 5개**(`--min-tokens-model`·`--settings-ignore`·`--normalize-nfc`·`--allow-symlink-out`·`--skip-corrupt`)를 정식으로 넣었다(감사 m4). 구현자는 **이 표에 없는 옵션을 만들지 않는다**.

### 11.3 `analyze`

```
prefix-guard analyze INPUT [--audit PATH] [--out PATH] [--format text|md|json]
                           [--session ID] [--from TS] [--to TS]
                           [--repair-order] [--allow-empty] [--strict-schema]
                           [--default-session NAME] [--assume-tz TZ]
                           [--usage-format auto|openai|anthropic]
                           [--collect-verdicts] [--verify-every N]
                           [--max-line-bytes N] [--max-tools N] [--max-messages N]
                           [--max-sessions N] [--max-session-bytes N] [--allow-large]
                           [--no-report] [--normalize-nfc] [--allow-symlink-out]
                           [--disable RULE] [--enable RULE] [--severity RULE=LEVEL]
                           [--max-findings-per-rule N] [--min-severity LEVEL] [--rules-file PATH]
                           [--prices PATH] [--strict-prices] [--chars-per-token F]
                           [--min-tokens N] [--min-tokens-model NAME=N] [--ttl SEC]
                           [--settings-ignore KEY[,KEY]]
                           [--fail-on error|warning|info|never]
                           [--max-loss-usd USD] [--min-hit-rate R]
```

동작 순서(고정):

1. 입력 검증: 경로 존재·디렉터리 아님·읽기 권한 → `PG-U002`; `--out`·`--audit`이 입력과 같은 파일(realpath+normcase)·출력 심링크(`--allow-symlink-out` 없음)·`--repair-order`+stdin → `PG-U003`. `--audit`==`--out`도 여기서 거부한다.
2. 단가표 로드(`--prices`). **`--max-loss-usd`·단가 누락 검사는 여기서 하지 않는다** — 어떤 모델이 나올지 아직 모른다(감사 m12). 단가 누락은 7단계 `gate_failed`가 `PG-U009`로 판정한다.
3. `run` 레코드 기록(감사 경로가 있으면).
4. 라인 루프: 파싱 → (필요 시 2패스 색인·재읽기) → 세션 상태 갱신 → 쌍 분류 → 화해·TTL 후처리 → 린트 → 손실 → `request` 레코드.
5. 세션 종료 시 `session` 레코드.
6. 요약 렌더(`--out`은 원자적 쓰기) → 게이트 판정 → `run_end` 기록. **`run_end`는 마지막에 쓴다** — 렌더·출력이 실패하면 `status:"aborted"` + 실제 종료 코드(`PG-S003`=5 등)를 남긴다(감사 A-05/N10).
7. exit: 게이트 판정(`--fail-on`/`--max-loss-usd`/`--min-hit-rate`).

- `--session S`는 그 세션만 분석한다(다른 세션 레코드는 건너뛴다 — `skipped`에 넣지 않는다).
- `--from`/`--to`는 **레코드 단위**로 거른다. 창 밖 레코드는 `skipped`에 넣지 않고, 창 안의 첫 레코드는 **그 세션의 첫 레코드처럼** 취급한다(창 앞의 레코드와 쌍을 만들지 않는다 — 보지 않은 요청과 비교하면 거짓 분기가 생긴다). 잘린 세션은 `SessionSummary.incomplete=true`다.
- `--collect-verdicts`는 `analysis.verdicts`를 채운다(메모리 O(쌍)). 기본 off.
- `--no-report`는 요약 출력을 끄고 감사 기록만 남긴다(파이프라인용).

게이트 판정(유일한 구현):

```python
def gate_failed(result: AnalysisResult, gate: Gate) -> tuple[bool, list[str]]:
    """게이트는 **출력 필터 전** 전체 finding으로 판정한다(감사 m18).

    `result.findings`는 `--max-findings-per-rule`까지만 적용된 목록이고,
    `--min-severity`는 **렌더 단계**에서만 걸린다. 그래서 `--fail-on warning --min-severity error`가
    게이트를 꺼 버리는 조합이 존재하지 않는다.
    reasons 문법(§11.9): "findings:<level>:<count>" | "lost_usd:<obs>:<limit>" |
    "hit_rate:<obs>:<min>" | "suppressed:<N>" | "hidden:<N>"
    """
    reasons: list[str] = []
    if gate.fail_on is not None:
        hit = [f for f in result.findings if f.severity.rank >= gate.fail_on.rank]
        if hit:
            reasons.append("findings:%s:%d" % (gate.fail_on.value, len(hit)))
    if gate.max_loss_nano is not None:
        lost = result.totals.lost_nano
        if lost is None:
            raise UsageError("--max-loss-usd에는 모든 모델의 단가가 필요합니다", code="PG-U009")
        if lost > gate.max_loss_nano:
            reasons.append("lost_usd:%d:%d" % (lost, gate.max_loss_nano))
    if gate.min_hit_rate is not None:
        rate = result.totals.hit_rate
        if rate is not None and rate < gate.min_hit_rate:
            reasons.append("hit_rate:%.6f:%.6f" % (rate, gate.min_hit_rate))
    if result.totals.findings_suppressed:
        reasons.append("suppressed:%d" % result.totals.findings_suppressed)
    hidden = result.totals.findings_hidden
    if hidden:
        reasons.append("hidden:%d" % hidden)
    failed = any(not r.startswith(("suppressed:", "hidden:")) for r in reasons)
    return failed, reasons
```

> `failed`가 게이트 실패의 유일한 판정이다. `suppressed:`·`hidden:`은 **실패 사유가 아니라 기록**이다("게이트가 보지 못한 것이 아니다"를 보이기 위한 것) — 그래서 둘만 남으면 `failed=False`이고 exit 3이 아니다. analyze와 lint가 이 함수 하나를 공유한다.

### 11.4 `lint`

```
prefix-guard lint INPUT [--list-rules] [--rule ID[,ID]] [--max-findings-per-rule N]
                        [--on-invalid fail|skip] [--max-skip N]
                        [--min-severity LEVEL] [--disable RULE] [--enable RULE]
                        [--severity RULE=LEVEL] [--rules-file PATH]
                        [--prices PATH] [--chars-per-token F] [--min-tokens N]
                        [--min-tokens-model NAME=N] [--normalize-nfc] [--allow-large]
                        [--fail-on error|warning|info|never] [--max-loss-usd USD] [--min-hit-rate R]
```

- 입력은 **JSONL 또는 단일 JSON 객체 파일** 둘 다. 판정: 파일 전체가 `{`로 시작하고 `json.loads`가 성공하면 단일 객체, 아니면 JSONL.
- **다중 레코드의 의미(감사 M15)**: `lint`는 **레코드마다 독립으로 단일 규칙(10개)만** 판정한다. **쌍 규칙(10개)은 `analyze` 전용**이다 — `lint`의 입력은 요청 하나일 수 있고, 그러면 `prev`가 없다. JSON 출력의 `records`는 **입력 레코드 수(가변)** 다.
- `--list-rules`: 카탈로그를 표로 출력하고 exit 0(입력 없이).
- `--rule`이 있으면 그 규칙만 실행한다.
- 출력: finding 목록 + `by_severity` + 게이트 판정(analyze와 **같은** `gate_failed`·같은 `reasons` 문법).

### 11.5 `diff`

```
prefix-guard diff A B [--a-index N] [--b-index M] [--unified N] [--raw] [--no-gate]
```

- `A`/`B`는 단일 객체 파일 또는 JSONL(`--a-index`/`--b-index`, 1-based).
- 비교는 `analyze`와 **같은 분류기**를 쓴다(코드 중복 없음).
- 출력: 블록별 `changed`(model/tools/system/messages/settings), 첫 분기(block/offset/line/opcode), 원인·근거, 토큰 손실, `--unified N`이면 마스킹된 문맥 diff(기본 3줄, `--raw`면 마스킹 안 함 — **경고 출력**).
- **exit 3**: 접두가 다르거나 **캐시 키가 다르면** 3. 둘 다 같으면 0. `--no-gate`면 항상 0.
- `--raw`는 비밀 마스킹을 끈다(감사 m17). CI 로그에 프롬프트 원문이 남는 것을 막기 위해 **`--include-snippets`를 함께 요구하고, stdout이 tty가 아니면 `PG-U003`으로 거부**한다. 둘 다 감사 로그에는 아무 영향이 없다(diff는 감사 로그를 쓰지 않는다).

### 11.6 `report`

```
prefix-guard report AUDIT... [--since TS] [--until TS]
                             [--by cause|session|model|day] [--top N]
                             [--include-partial] [--no-dedupe] [--max-records N]
                             [--format text|md|json]
```

- 감사 파일 여러 개를 시간 순으로 합친다(같은 `run_id`는 `--dedupe`가 정리).
- 출력: 요약 표 + 원인 표 + (옵션) 그룹 표.

### 11.7 `selftest` / `doctor`

```
prefix-guard selftest [--verbose] [--json]
prefix-guard doctor [--tmp-dir PATH] [--prices PATH] [--json]
```

- `selftest`: S01~S05를 메모리·임시 디렉터리에서 실행. 하나라도 실패하면 exit 7.
- `doctor`: D01~D14. FAIL이 하나라도 있으면 exit 6. `--tmp-dir` 밖에 쓰지 않는다(I19).

### 11.8 `version`

```
prefix-guard version        # "prefix-guard 0.1.0 (render PG-R1)"
```

### 11.9 JSON 출력 스키마 (고정)

**analyze**

```json
{
  "tool": "prefix-guard", "version": "0.1.0", "render_version": "PG-R1",
  "run_id": "3f2a9c1d8e4b7a06", "generated_at": "2026-12-08T02:31:02Z",
  "input": {"name": "snapshots.jsonl", "sha256": "9c1f…", "bytes": 1048576,
            "records": 120, "skipped": 0, "blank_lines": 2, "invalid_usage": 2},
  "totals": {
    "sessions": 9, "requests": 120, "pairs": 111,
    "hit_rate": 0.6306, "hit_rate_mean": 0.6012, "hit_rate_p50": 0.6550,
    "breaks": 14, "by_cause": {"ok": 97, "tools-order": 2, "system-edit": 6, "mid-insert": 4, "compaction": 1, "ttl-expiry": 1},
    "input_total": 84200, "cached_read": 53100,
    "lost_tokens": 9820, "lost_usd": "0.033879", "saved_usd": "0.143370",
    "never_formed_tokens": 0, "never_formed_usd": "0.000000",
    "findings": {"error": 2, "warning": 5, "info": 9},
    "findings_suppressed": 0, "findings_hidden": 0,
    "reconciliation": {"consistent": 108, "unexplained-miss": 1, "partial-hit": 2, "ttl": 0, "unknown": 0}
  },
  "sessions": [
    {"session": "s-01", "requests": 12, "pairs": 11, "breaks": 3, "hit_rate": 0.6306,
     "lost_tokens": 1204, "models": ["claude-sonnet-4-6"],
     "first_ts": "…", "last_ts": "…", "incomplete": false}
  ],
  "findings": [
    {"rule_id": "PG-L104", "severity": "warning", "message": "도구 순서가 정렬되어 있지 않습니다.",
     "hint": "도구는 항상 같은 정렬 순서로 보내세요.",
     "session": "s-01", "seq": 3, "block": "tools", "offset": 20,
     "evidence": {"first_inversion": 0, "names_hash": "b828…"}}
  ],
  "gate": {"fail_on": "error", "max_loss_usd": null, "min_hit_rate": null,
           "failed": false, "reasons": []},
  "warnings": ["PG-W001: 프로바이더를 판정하지 못한 요청 2건"]
}
```
**lint**

```json
{"tool":"prefix-guard","version":"0.1.0","records":1,
 "findings":[…],"by_severity":{"error":1,"warning":2,"info":3},
 "suppressed":0,"hidden":0,
 "gate":{"fail_on":"error","failed":true,"reasons":["findings:error:1"]}}
```

`records`는 **가변**이다(JSONL 다중 레코드 — §11.4).

**diff**

```json
{"tool":"prefix-guard","version":"0.1.0","a":"a.json","b":"b.json",
 "identical_prefix":false,"cache_key_equal":false,
 "cause":"tools-order","kind":"reorder","block":"tools",
 "offset":20,"line":1,"opcode":"insert","op_size":0,"approximate_opcode":false,
 "prev_prefix_tokens":1520,"matched_tokens":6,"lost_tokens":1514,"lost_usd":"0.005223",
 "blocks":{"model":false,"tools":true,"system":false,"messages":false,"settings":false},
 "left":{"prefix":"d8e3…","cache_key":"fdfd…"},
 "right":{"prefix":"b828…","cache_key":"b828…"},
 "unified":null}
```

**report**

```json
{"tool":"prefix-guard","version":"0.1.0","runs":3,"runs_ignored_incomplete":0,
 "window":{"since":null,"until":null},
 "totals":{"requests":420,"hit_rate":0.71,"breaks":31,"lost_usd":"0.122",
           "saved_usd":"0.44","by_cause":{"ok":389,"system-edit":12,"mid-insert":9,"compaction":6,"tools-order":4}},
 "group_by":"cause","groups":[{"key":"system-edit","requests":12,"lost_tokens":8200,"lost_usd":"0.031"}],
 "warnings":[]}
```

- **`lost_usd`는 문자열**이다(부동소수 오차를 출력에서도 만들지 않는다). `null`이면 단가 없음.
- 모든 스키마는 `schema_stability: "v1"`을 암묵적으로 갖는다(필드 추가는 가능, 삭제·의미 변경 금지).

**이름 대응표(감사 m5)** — 내부 모델/지표 이름과 JSON 필드 이름이 다른 곳을 한 표에 모은다. JSON은 짧은 이름을 쓰고, 코드는 명확한 이름을 쓴다.

| 모델·지표 | JSON 키 | 메모 |
|---|---|---|
| `SessionSummary.session_id` | `sessions[].session` / `findings[].session` / `request.session` | JSON은 `session`("id" 생략) |
| `Totals.hit_rate` | `totals.hit_rate` | 길이 **가중** 히트율(§10.4의 `hit_rate_weighted`와 같은 값) |
| `Totals.hit_rate_mean` / `hit_rate_p50` | `totals.hit_rate_mean` / `hit_rate_p50` | |
| `Totals.never_formed_tokens` | `totals.never_formed_tokens` | 절대 토큰 수. 금액은 `never_formed_usd`(문자열) |
| `AnalysisResult.input` (`InputStats.records`) | `input.records` | v1.0에는 `records`가 없었다 |
| `AnalysisResult.warnings` | `warnings` | 최상위 배열. 원소는 `"PG-Wxxx: 설명"` |
| `Totals.findings_suppressed` / `findings_hidden` | `totals.findings_suppressed` / `findings_hidden` | 억제/숨김 수 |
| `Gate.fail_on` | `gate.fail_on` | `null`이면 게이트 없음 |

**`gate.reasons` 문법(고정)**

| 형식 | 의미 |
|---|---|
| `findings:<level>:<count>` | 게이트 임계 이상 finding 수(필터 **전**) |
| `lost_usd:<observed_nano>:<limit_nano>` | 손실 상한 초과(nano 단위) |
| `hit_rate:<observed>:<min>` | 히트율 하한 미달(소수 6자리) |
| `suppressed:<N>` | `--max-findings-per-rule`로 출력에서 빠진 수(**실패 아님**) |
| `hidden:<N>` | `--min-severity`로 출력에서 빠진 수(**실패 아님**) |

> analyze·lint가 같은 문법을 쓴다. v1.0은 analyze가 `"findings>=error:2"`, lint가 `["PG-L106"]`로 **두 가지 형식**이었다.

### 11.10 CLI 예시

```bash
# 1) 오늘 덤프에서 캐시를 깬 원인과 손실
prefix-guard analyze snapshots.jsonl --audit cache.audit.jsonl

# 2) CI 게이트: 경고도 실패로, 손실 상한 5센트
prefix-guard analyze snapshots.jsonl --fail-on warning --max-loss-usd 0.05 --prices prices.json

# 3) 요청 조립 린트(단일 요청 파일)
prefix-guard lint one_request.json --include-snippets

# 4) 두 요청의 캐시 키가 같은가(셸에서 묻기)
prefix-guard diff before.json after.json --unified 2

# 5) 지난 주 감사 로그 집계
prefix-guard report cache.audit.jsonl --since 2026-12-01 --by cause --top 10 --format md

# 6) 자기 상태
prefix-guard selftest && prefix-guard doctor
```

---

## 12. `doctor`와 `selftest`

### 12.1 `doctor` 검사 14개 (D01~D14)

출력: `{"checks":[{"id","status","message","hint","evidence","notes"}],"status":"ok|warn|fail"}`.

- 검사별 `status`는 **한 벌**만 쓴다: `PASS` / `WARN` / `FAIL` / `SKIP`(감사 m16). v1.0은 최상위 `ok|warn|fail`과 검사별 `PASS|WARN|FAIL`을 섞어 썼고, "**항상 WARN**"인 D09가 CI 소비자에게 **상시 실패처럼** 보였다.
- 최상위 `status`는 **파생값**이다: `FAIL`이 있으면 `fail`, 아니고 `WARN`이 있으면 `warn`, 아니면 `ok`. **FAIL이 하나라도 있으면 exit 6**(`PG-E001`). `WARN`만으로는 exit 0.

| id | 검사 | FAIL 조건 | 비고 |
|---|---|---|---|
| **D01** | 파이썬 버전 ≥ 3.10 | 낮음 | `sys.version_info` |
| **D02** | stdout/stderr 인코딩이 UTF-8 | 재설정 후에도 아님 | `stream.encoding` |
| **D03** | stdin/stdout tty 여부 | — (INFO) | 파이프에서 색·진행 표시 끄기 판단 |
| **D04** | 한글·이모지 UTF-8 왕복 | `UnicodeEncodeError`/불일치 | `"한글😀"` |
| **D05** | 개행 계약: 파일에 `\n`만 | `\r\n` 발견 | 임시 파일 바이트 검사 |
| **D06** | `os.replace` 원자적 교체 | 실패 | Windows 재시도 포함 |
| **D07** | 임시 디렉터리 쓰기 | 실패 | `tempfile.gettempdir()` |
| **D08** | 단가표 로드(내장 + `--prices`) | 파싱 실패 | |
| **D09** | 단가 시드 안내 | — (**항상 PASS**) | `notes`에 "예시값, 실제 청구와 다름"을 붙인다 |
| **D10** | 마스킹 자기검사(가짜 키 5종) | 하나라도 남음 | §8.7 |
| **D11** | 정규 렌더 결정성(같은 dict 2회, 키 순서 뒤집기) | 해시 불일치 | |
| **D12** | 시간대 해석(기본 `timezone.utc` 객체, `ZoneInfo`는 이름을 줄 때만, 실패 시 `+09:00` 폴백) | 예외 | **`zoneinfo.ZoneInfo`를 mock으로 예외시켜 tzdata 없는 Windows 경로를 Linux CI에서 재현**한다 |
| **D13** | 감사 로그 왕복(쓰기→읽기→스키마) | 불일치 | `--tmp-dir` 안에서만 |
| **D14** | **렌더 골든**(§4.5 픽스처: 해시 9개 + 길이 2개 = 11개 값) | 하나라도 다름 | "렌더가 계약과 다르다" |

D14가 이 도구의 **자기 계약 검사**다. 구현자가 렌더를 "조금 개선"하면 여기서 즉시 실패한다.

### 12.2 `selftest` 5개 시나리오 (S01~S05)

전부 **메모리 또는 `--tmp-dir`** 에서 돈다. 네트워크·홈 디렉터리·환경변수 의존 없음.

#### S01 — append-only는 손실 0

픽스처: 같은 `tools`/`system`/`model`, 메시지만 1개씩 추가하는 3개 스냅샷. **시스템은 3줄 × 33회 = 5,841자(접두 약 1,500토큰, `min_token_state=above`)** — 이래야 `PG-L101`이 발행되지 않아 "error·warning 0" 단언이 성립한다. `usage`는 `cache_read_input_tokens`가 100 → 2,000 → 4,000으로 증가.

| 단언 | 기대 |
|---|---|
| 쌍 수 | 2 |
| 두 쌍의 `cause/kind` | `ok/append` |
| `lost_tokens` | `0`, `0` |
| `reconciliation` | `consistent` |
| finding 수 | error·warning **0** (info는 허용 — `PG-L109`가 발행될 수 있다) |
| `hit_rate_weighted` | `(100+2000+4000)/(…)` 계산값과 일치 |
| exit | 0 |

#### S02 — 도구 순서 하나로 거의 전부를 잃는다

픽스처: `tools=[read_file, grep, write_file]` → `[write_file, read_file, grep]`(정의 동일). **시스템 3줄 × 33회 ≈ 1,500토큰** + 메시지 1개 → `prev_prefix_tokens=1511`, `min_token_state=above`.

| 단언 | 기대 |
|---|---|
| `cause` / `kind` | `tools-order` / `reorder` |
| `block` | `tools` |
| `offset` | `20` ( `0 <= offset < aligned_tools_len=400` ) |
| `matched_tokens` | `6` (`< 0.1 * prev_prefix_tokens`) |
| `lost_tokens` | `1505` (`> 0.9 * prev_prefix_tokens`) |
| `PG-L201`(tools-removed) | **미발행**(제거 없음) |
| `tools_set` 지문 | 두 요청이 **같다** |

> v1.0은 "접두 ~400토큰"이라고 적었는데, 그것은 최소치(1,024) **미만**이라 같은 픽스처가 `below-min-tokens`로 덮여 이 단언들이 **전부 실패**했다(감사 C5). 정적 블록을 키우고 "이 픽스처의 `min_token_state`는 `above`다"를 명시했다.

#### S03 — 시스템의 동적 값 + 최소 토큰 미만

픽스처 A(2건): `system = "너는 비서다.\n현재 시각: 2026-12-08T02:27:57Z\n"`(접두 ~40토큰, 최소치 미만).

| 단언 | 기대 |
|---|---|
| `PG-L102` | 발행, `pattern_id="P01"`, `offset`이 타임스탬프 구간 |
| `PG-L101` | 발행, `state="below"`, severity `error` |
| `cause` | `below-min-tokens` (후처리), `evidence["prior_cause"]="system-edit"` |
| `lost_tokens` | `0` (미형성이므로 손실 아님) |
| `never_formed_tokens` | `> 0` |
| `--include-snippets` 출력 | 타임스탬프 문자열이 **없다**(evidence만) |

픽스처 B(1건): 같은 시스템 + 1,200토큰 도구 → `PG-L101` 미발행.

#### S04 — 중간 삽입과 압축

**픽스처 A(3건)**: 시스템 = S02와 같은 정적 블록(≈1,500토큰). `[u1,a1,u2,a2]` → `[u1,sys("추가 지시"),a1,u2,a2]` → `[u1,sys]`.

| 쌍 | 기대 |
|---|---|
| A1 | `mid-insert`/`insert`, `msg_index=1`, `offset=6249`(메시지 1 시작), `PG-L204` |
| A2 | `compaction`/`truncate`, `msg_index=2`(= 사라진 첫 메시지), `offset=6262`, `PG-L203` — **IndexError가 나지 않는다**(C1) |

**픽스처 B(2건)**: 같은 정적 블록. `[u1,a1,u2,a2]` → `[u1,"요약: u2,a2"]`.

| 쌍 | 기대 |
|---|---|
| B1 | `compaction`/`summary`(메시지 수 4→2, 감소 ≥2), `msg_index=1`, `PG-L203` |

공통 단언: 두 픽스처의 `offset`이 메시지 경계와 일치하고, `evidence["msg_count_prev"]/["msg_count_cur"]`가 각각 `4/5`, `5/2`, `4/2`다. 두 픽스처 모두 `min_token_state=above`이므로 below-min 후처리에 덮이지 않는다(정적 블록이 없으면 접두가 수십 토큰이라 **모든 단언이 `below-min-tokens`로 덮인다** — 감사 C5).

#### S05 — usage 정규화·손상 입력·원문 부재

픽스처 5줄: ① OpenAI Chat(`prompt_tokens=1000`, `cached=800`) ② OpenAI Responses(`input_tokens=500`, `details.cached=100`) ③ Anthropic(`input_tokens=100`, `cache_read=900`, `cache_creation=0`) ④ Anthropic(`input_tokens=0`, `cache_read=0`, `cache_creation=1000`) ⑤ 손상 JSON + 센티널 `SENTINEL-SECRET-42`를 시스템에 포함.

| 단언 | 기대 |
|---|---|
| ① `input_total/cached` | `1000 / 800`, `hit_rate=0.8` |
| ② | `500 / 100` |
| ③ | `1000 / 900` (**input_tokens에 캐시가 없다는 것을 흡수**) |
| ④ | `1000 / 0` |
| `--on-invalid skip --max-skip 1` | `skipped=1`, exit 0, `PG-W004` |
| 기본(`fail`) | exit 4, `PG-I001` |
| 감사 파일에서 `SENTINEL-SECRET-42` 검색 | **0건** |
| `run_end`의 `records/skipped` | `4 / 1` (skip 모드) |

---

## 13. Windows/Linux 호환성 설계

| # | 문제 | 계약 |
|---|---|---|
| W1 | CRLF 체크아웃/덤프 | 입력은 `\r\n` 허용(줄 끝 `\r` 1개 제거). **출력은 항상 `newline="\n"`** |
| W2 | 콘솔 코드페이지(cp949/cp1252) | 모든 진입점에서 `reconfigure(encoding="utf-8", errors="replace")` |
| W3 | `os.replace` 실패(백신/인덱서 `PermissionError`, 다른 볼륨이면 `OSError [WinError 17]`, 공유 위반 32, 접근 거부 5) | **3회 재시도**(50ms 간격) 후 `PG-S003`, **실패 시 임시 파일을 지운다** |
| W4 | `datetime.fromisoformat("…Z")` | 3.10은 `Z`를 모른다 → 직접 `+00:00` 치환 |
| W5 | `ZoneInfo` IANA DB 부재(`tzdata` 없음) | **기본은 `datetime.timezone.utc` 객체 — `ZoneInfo`를 부르지 않는다.** `--assume-tz`에 이름을 준 경우만 `ZoneInfo` 시도, 실패 시 +09:00 폴백 + `PG-W002`(하드 실패 아님) |
| W6 | 경로 구분자 | `pathlib.Path`만. 문자열 `"/"` 결합 금지. 테스트는 `os.path.join` |
| W7 | 심링크 | 입력은 따라가도 된다(읽기). **출력(`--out`·`--audit`)은 심링크 대상이면 `PG-U003`**(`--allow-symlink-out`으로 허용). `--audit`은 `O_NOFOLLOW`로도 막는다 |
| W8 | 임시 파일 | `--out`용 임시 파일은 **대상 디렉터리**에 만든다: `tempfile.mkstemp(dir=target.parent, prefix=".pg-", suffix=".tmp")` → `flush`+`os.fsync` → `os.replace`. 시스템 임시 디렉터리에 만들면 다른 볼륨에서 `os.replace`가 실패하고 ACL도 넓다(감사 M14) |
| W9 | 파일 잠금 | 쓰지 않는다. 감사 로그는 **작성자 1명** 계약 |
| W10 | 시계 해상도 | 테스트는 `>=` 하한만 쓰고 상한은 여유(±35ms) |
| W11 | 대소문자 파일시스템 | 경로 비교는 `os.path.realpath` + 필요한 곳만 `os.path.normcase` |
| W12 | 유니코드 콘솔 | 출력 폭 계산에 `unicodedata.east_asian_width` 사용(한글 2칸) |
| W13 | 긴 경로(260자) | `--out`은 사용자 책임. `doctor` D07이 임시 디렉터리에서만 확인 |
| W14 | 줄바꿈이 섞인 덤프 | 허용. `\r`이 줄 **중간**에 있으면 내용으로 취급 |
| W15 | 경로 탐색(path traversal) | **세션 id·모델명은 절대 파일 경로가 되지 않는다.** 감사 로그는 `--audit` 한 파일, 출력은 `--out` 한 파일뿐이며 부모 디렉터리를 만들지 않는다(없으면 `PG-S001`). 입력 파일 이름은 감사에 basename만 남긴다 |

W15가 "경로 탐색"을 구조적으로 막는 이유: 사용자 입력에서 나온 문자열이 **경로 구성에 한 번도 쓰이지 않는다**(`session_id`·`model`은 JSON 값일 뿐). 그래서 `../../etc/passwd` 같은 세션 id는 그냥 이상한 라벨이고, 파일 접근은 CLI 인자로만 일어난다.

테스트는 `test_portability.py`가 담당하며, **플랫폼에서 표현할 수 없는 것**(예: NTFS의 대소문자 구분)만 사유를 적고 skip한다. 기능을 끄거나 테스트를 지워 통과시키지 않는다.

---

## 14. 오류 코드 · 종료 코드 카탈로그

### 14.1 종료 코드

| 코드 | 의미 | 나오는 경로 |
|---:|---|---|
| **0** | 정상(게이트 통과 포함) | 모든 명령 |
| **1** | 사용법·설정·단가 파일 오류 | `PG-U0xx` |
| **2** | 내부 오류(불변식 위반 포함) | `PG-X0xx` |
| **3** | **게이트 실패** | `analyze`/`lint`의 `--fail-on`·`--max-loss-usd`·`--min-hit-rate`, `diff`의 접두 불일치 |
| **4** | 입력 오류 | `PG-I0xx`(치명인 것) |
| **5** | 저장/IO 오류 | `PG-S0xx` |
| **6** | 환경 오류(doctor FAIL) | `PG-E001` |
| **7** | selftest 실패 | `PG-T0xx` |
| **130** | SIGINT | `PG-C001` |

**규칙**: exit 3은 **게이트 경로에서만** 나온다(I16). 내부 오류를 3으로 바꾸지 않는다(예산 도구에서 배운 것: 코드가 뜻을 잃으면 CI가 거짓말을 한다).

### 14.2 코드 표

#### 사용법·설정 (exit 1)

| 코드 | 뜻 | hint |
|---|---|---|
| `PG-U001` | argparse/사용법 오류 | `--help` |
| `PG-U002` | 입력 경로가 없음·디렉터리·읽기 권한 없음(열기 **전** 검사) | 파일 경로 지정 |
| `PG-U003` | 옵션 충돌(`--out`/`--audit`==입력 또는 서로 같음, `--raw`는 `diff` 전용이고 `--include-snippets`+tty 필요, 출력이 심링크, `--repair-order`+stdin) | |
| `PG-U004` | 수치 범위 오류(`--min-tokens<=0`, `--chars-per-token<=0`, `--ttl<0`, `--max-*<1`) | |
| `PG-U005` | `--a-index`/`--b-index`가 파일 범위 밖 | |
| `PG-U006` | `--rules-file` 파싱/정규식 오류 | |
| `PG-U007` | 가격 파일 형식·범위 오류 | §9.2 |
| `PG-U008` | `--strict-prices`인데 단가 없는 모델 | `price set` |
| `PG-U009` | `--max-loss-usd`인데 단가가 없어 금액을 낼 수 없음 | `--prices` |

#### 내부 (exit 2)

| 코드 | 뜻 |
|---|---|
| `PG-X001` | 예기치 못한 예외 |
| `PG-X002` | 렌더 불변식 위반(정규 해시는 같은데 정렬 텍스트가 다름) |
| `PG-X003` | 증분 토큰 검증 불일치(§5.4) |

#### 입력 (exit 4) — **경고는 여기 없다**

> 경고를 `PG-I0xx`(exit 4 예외 공간)에 두면 구현자가 `raise InputError(...)`로 내는 순간 **경고가 하드 실패**가 된다(감사 M12). 그래서 모든 경고는 `PG-W0xx`로 옮겼다.

| 코드 | 뜻 | 치명? |
|---|---|---|
| `PG-I001` | JSON 문법 오류 / `NaN`·`Infinity` | ✅ |
| `PG-I002` | 스키마 위반(필수 필드·타입, **배열 원소 타입 포함**) | ✅ |
| `PG-I003` | `ts` 형식/범위 오류 | ✅ |
| `PG-I005` | `session_id` 없음/빈 값 | ✅ |
| `PG-I006` | 입력이 비어 있음 | ✅(`--allow-empty`) |
| `PG-I007` | 라인 바이트 상한 초과 | ✅ (skip 불가) |
| `PG-I008` | 같은 세션에서 `ts` 감소 | ✅(`--repair-order`) |
| `PG-I009` | `--max-skip` 초과 | ✅ |
| `PG-I010` | 도구/메시지 수 상한 초과 | ✅(`--allow-large`) |
| `PG-I011` | 세션 수 상한 초과 | ✅ |
| `PG-I012` | `--repair-order` 색인 상한 초과 | ✅ |
| `PG-I016` | UTF-8 디코드 실패 | ✅ |

> v1.0의 `PG-I004`(usage 불일치)·`PG-I013`(naive ts)·`PG-I014`(중복 키)·`PG-I015`(`role` 없음)·`PG-I017`(`input` 해석 불가)·`PG-I018`(프로바이더 불가)는 **삭제**하고 아래 `PG-W011`·`PG-W002`·`PG-W008`·`PG-W009`·`PG-W010`·`PG-W001`로 옮겼다. 같은 조건이 `PG-W001`과 `PG-I018`에 **중복 등재**돼 있던 것도 이때 없앴다.

#### 저장/IO (exit 5)

| 코드 | 뜻 |
|---|---|
| `PG-S001` | **읽는 도중** `OSError`(파일이 사라짐·권한·2패스 중 변경) / 감사 부모 디렉터리 없음 |
| `PG-S002` | 감사 로그 쓰기 실패 |
| `PG-S003` | `--out` 원자적 쓰기 실패(재시도 후) |
| `PG-S004` | 감사 로그 손상(파싱 불가 줄) |

#### 환경·자체검사·신호

| 코드 | 뜻 | exit |
|---|---|---|
| `PG-E001` | `doctor` FAIL | 6 |
| `PG-T001`~`PG-T005` | selftest S01~S05 실패 | 7 |
| `PG-C001` | SIGINT | 130 |

#### 경고 목록(`warnings` 배열, finding 아님 — **종료 코드를 바꾸지 않는다**)

| 코드 | 뜻 | 어디서 |
|---|---|---|
| `PG-W001` | 프로바이더 판정 불가 요청 N건 | `snapshot.normalize_usage` |
| `PG-W002` | naive `ts` N건을 UTC(또는 `--assume-tz`)로 가정 / `ZoneInfo` 실패 폴백 | `snapshot.parse_ts` |
| `PG-W003` | `--repair-order`로 세션 N개를 재정렬 | `cli.cmd_analyze` |
| `PG-W004` | 손상/무효 레코드 N건 건너뜀 | `cli` |
| `PG-W005` | 단가 없는 모델 N종(토큰만 계산) | `pricing`/`loss` |
| `PG-W006` | finding 억제 N건(`--max-findings-per-rule`) | `lint` |
| `PG-W007` | 최소 토큰 기본값(1,024)을 가정 | `tokens.resolve_min_tokens` |
| `PG-W008` | JSON 중복 키 N건 | `snapshot.parse_line` |
| `PG-W009` | `role` 없는 메시지 N건 | `snapshot.parse_line` |
| `PG-W010` | `input`을 메시지 배열로 볼 수 없음 N건 | `snapshot.parse_line` |
| `PG-W011` | `usage` 불일치 N건(집계 제외) | `snapshot.normalize_usage` |

- 경고는 `Snapshot.warnings`(레코드 단위) → `AnalysisResult.warnings`(런 단위 집계, `"PG-W002: naive ts 3건"` 형식) 순서로 모인다.
- **경고를 예외로 올리지 않는다.** 게이트는 severity로만 판정하고, 경고는 리포트와 `run_end`에 남는다.
- 경고 다발 시 상한: 같은 코드는 **최대 5건의 상세** + 합계 1건으로 접는다(로그 폭주 방지).

### 14.3 린트 규칙 코드

§8.1의 `PG-L101`~`PG-L210`. 규칙 코드는 **finding의 식별자**이며 종료 코드를 직접 정하지 않는다(게이트가 severity로 판정).

---

## 15. 테스트·검증 계획

### 15.1 실행 명령 (루트 CI와 동일)

```bash
cd prefix-guard
PYTHONPATH=. python -m unittest discover -s tests -v
PYTHONPATH=. python -m prefix_guard selftest
PYTHONPATH=. python -m prefix_guard doctor --json
```

`pytest`를 쓰지 않는다(외부 패키지 0). 테스트는 `unittest`만. 파일 수 14개, **총 279개**.

### 15.2 파일별 목록

#### `test_static.py` (8)

1. `test_no_third_party_imports` — `ast`로 전 모듈 import를 훑어 화이트리스트 확인
2. `test_stdlib_whitelist` — 화이트리스트 `argparse, codecs, dataclasses, datetime, decimal, difflib, enum, hashlib, io, json, os, pathlib, re, sys, tempfile, time, types, typing, unicodedata, zoneinfo, collections, itertools, math, statistics, traceback, textwrap, contextlib, signal, shutil, errno`; **금지 목록은 별도 상수** `FORBIDDEN_MODULES = {"zipfile", "tarfile", "socket", "subprocess", "ssl", "urllib", "http"}` (감사 m8 — v1.0은 `zipfile(금지)`를 화이트리스트 문자열 안에 섞어 테스트가 무엇을 검사하는지 모호했다)
3. `test_no_assert_statements` — `-O`에서 사라지는 검사 금지
4. `test_no_eval_exec` — `eval`/`exec`/`compile` 금지
5. `test_no_subprocess` — `subprocess`·`os.system`·`os.popen` 금지
6. `test_no_network_modules` — `socket`·`http`·`urllib`·`ssl` 금지
7. `test_no_print_in_library` — `cli.py`/`selftest.py` 외 `print` 금지
8. `test_no_float_money` — `pricing.py`·`loss.py`에서 `float(` 호출 금지, `*_nano`는 `int`

#### `test_tokens.py` (10)

`test_empty`, `test_ascii_only`, `test_korean_only`, `test_mixed_script`, `test_band_invariant`(100개 고정 표본), `test_additive`(분할 합 = 전체), `test_fixed_cpt_override`, `test_monotone_in_length`, `test_whitespace_counting`, `test_huge_text_1mb`.

#### `test_canon.py` (23)

`test_total_on_weird_values`(dict/list/None/bool/bytes/NaN아님), `test_total_on_message_items`(`messages=[1]`/`["x"]`/`[None]` — M1), `test_system_str`, `test_system_blocks`, `test_system_missing`, `test_tool_openai_shape`, `test_tool_anthropic_shape`, `test_tool_shapes_equal`, `test_tool_type_preserved`(`web_search` ≠ `code_interpreter`, `function` 봉투 == 평면 — M4), `test_tool_extra_preserved`, `test_message_str_content`, `test_message_parts`, `test_image_shrunk`, `test_image_part_preserved`(`cache_control`·`source` 보존 — M5), `test_unknown_part`, `test_frames_injective`(충돌 표본 20쌍), `test_aligned_uses_content_text`, `test_aligned_offsets_correct`, `test_canonical_block_tags`, `test_float_stable`, `test_nfc_nfd_distinct`, `test_settings_effective`, `test_empty_snapshot_render`.

#### `test_parse.py` (27)

`test_valid_minimal`, `test_valid_full`, `test_bom`, `test_crlf`, `test_blank_lines`, `test_duplicate_keys_warn`, `test_nan_rejected`, `test_infinity_rejected`, `test_bad_utf8`, `test_ts_z`, `test_ts_offset`, `test_ts_epoch_sec`, `test_ts_epoch_ms`, `test_ts_naive_warn`, `test_ts_naive_no_tzdata`(`zoneinfo.ZoneInfo`를 mock으로 예외시켜 **Windows 경로를 Linux에서 재현** — C2), `test_ts_out_of_range`, `test_session_missing`, `test_default_session`, `test_alias_table`, `test_input_alias_ambiguous`, `test_tools_type_error`, `test_message_item_type`(`messages=[1]` → `PG-I002`, M1), `test_max_line_bytes`, `test_max_tools_messages`, `test_max_skip`(I14), `test_seq_assigned`, `test_strict_schema`.

#### `test_fingerprint.py` (12)

`test_golden_fixture`, `test_stable_across_key_order`, `test_locale_independent`, `test_metadata_does_not_change_prefix`, `test_cache_key_includes_model_settings`, `test_settings_ignored`, `test_message_hash_position_independent`, `test_hash_shape`, `test_tools_set_order_insensitive`, `test_tools_set_detects_definition`, `test_prefix_excludes_model`, `test_platform_independent`.

#### `test_compare.py` (37)

`test_identical_is_ok`, `test_append_only_is_ok`, `test_tail_extend_is_ok`, `test_tools_reorder`, `test_tools_definition`, `test_tools_add`, `test_tools_remove`, `test_tools_add_remove`, `test_system_append`, `test_system_edit`, `test_system_dynamic_offset`, `test_mid_insert_insert`, `test_mid_insert_edit`, `test_compaction_truncate`, `test_compaction_truncate_empty_cur`(cur 메시지 0개 — C1), `test_compaction_drop`, `test_compaction_summary_marker`, `test_compaction_summary_size`, `test_model_switch`, `test_settings_mutation`, `test_settings_change_alongside_append`(C3), `test_settings_ignored_no_change`, `test_below_min_override`, `test_below_min_indeterminate`, `test_ttl_end_to_end`(C4 — `reconcile`→후처리 순서), `test_unexplained_miss`, `test_partial_hit`, `test_partial_hit_boundary`(0.49/0.50 — M3), `test_usage_missing`, `test_matched_plus_lost`, `test_offset_bounds`, `test_msg_index_none_for_append`(m2), `test_ladder_total`(무작위 200쌍), `test_canonical_only_message`(M2), `test_canonical_only_tail_extend_distinction`(마지막 메시지만 길어진 경우는 tail-extend — M2), `test_aligned_escape_no_boundary_injection`(M8), `test_ladder_order_settings_before_messages`(C3).

#### `test_lint.py` (27)

`test_l101_below`, `test_l101_indeterminate`, `test_l102_error_when_early`, `test_l102_info_when_late`, `test_l102_pattern_cap`, `test_l103_tool_definition`, `test_l103_severity_uses_aligned`(M6 — 첫 도구 설명 끝 UUID가 error), `test_l104_unsorted`, `test_l105_duplicate`, `test_l106_required_missing`, `test_l106_root_type`, `test_l106_unstable_key`, `test_l107_unknown_tool`, `test_l108_request_setting`, `test_l109_no_breakpoint`, `test_l110_mid_instruction`, `test_l201_tools_removed`, `test_l203_compaction`, `test_l204_mid_insert`, `test_l205_settings`, `test_l206_ttl`, `test_l207_below_break`, `test_l208_unexplained`, `test_l209_partial`, `test_l210_model_switch`, `test_disable_and_suppress`, `test_rule_catalog`(I17 — 카탈로그 밖 `rule_id` 금지).

#### `test_pricing_loss.py` (17)

`test_nano_conversion`, `test_price_file_load`, `test_price_negative_rejected`, `test_cache_read_gt_input_rejected`, `test_cache_write_null_uses_input`(M16 — `null`이면 `W:=I`), `test_resolve_exact`, `test_resolve_vendor_prefix`, `test_resolve_longest_prefix`, `test_resolve_default`, `test_resolve_none`, `test_saved_formula`, `test_lost_formula`, `test_lost_implicit_cache`, `test_never_formed`, `test_free_model_zero`, `test_strict_prices`, `test_large_int_no_overflow`.

#### `test_audit.py` (12)

`test_run_header`, `test_run_args_matches_option_table`(M11 — `run.args` 키 집합 == §11.2 옵션 키 집합), `test_run_id_changes_with_window`(M11 — `--from`만 바꾼 두 런의 `run_id`가 다름), `test_request_record_schema`, `test_session_record`, `test_run_end`, `test_aborted_run_has_end`, `test_no_raw_text`(센티널 5종), `test_append_twice`, `test_reader_corrupt_line`, `test_reader_incomplete_run`, `test_dedupe_same_run_id`.

#### `test_report.py` (11)

`test_empty`, `test_weighted_hit_rate`, `test_by_cause`, `test_by_model`, `test_by_day_utc`, `test_since_until`, `test_exclude_partial`, `test_no_dedupe`, `test_p50_cap`, `test_json_shape`, `test_json_shape_matches_dataclasses`(M9 — JSON 키 집합 == dataclass 필드 집합).

#### `test_cli.py` (28)

`test_help_all`, `test_global_before_subcommand`, `test_usage_error_exit1`, `test_analyze_basic`, `test_analyze_json`, `test_json_single_object`(I18), `test_analyze_out_atomic`, `test_out_temp_in_target_dir`(M14 — 임시 파일이 대상 디렉터리에 생긴다), `test_analyze_audit`, `test_analyze_gate_exit3`, `test_analyze_max_loss`, `test_min_severity_does_not_disable_gate`(m18), `test_repair_order_two_pass`(M10), `test_repair_order_interleaved_reversal`(M10 — 세션 교차 + 1건 역전), `test_lint_single_object`, `test_lint_multi_records`(M15 — JSONL 3건, 쌍 규칙 미실행), `test_lint_list_rules`, `test_diff_equal_exit0`, `test_diff_break_exit3`, `test_diff_no_gate`, `test_diff_unified_masked`, `test_diff_raw_requires_tty`(m17), `test_report_basic`, `test_report_md`, `test_selftest_ok`, `test_doctor_json`, `test_version`, `test_stdin_dash`, `test_exit3_only_from_gate`.

#### `test_selftest_doctor.py` (8)

`test_s01`, `test_s02`, `test_s03`, `test_s04`, `test_s05`, `test_doctor_all_pass`, `test_doctor_fail_exit6`(D14를 인위적으로 깨뜨림), `test_doctor_writes_only_tmp`.

#### `test_portability.py` (16)

`test_crlf_input`, `test_bom_input`, `test_lf_output_bytes`, `test_utf8_pipe`, `test_korean_display_width`, `test_zoneinfo_fallback`, `test_replace_retry`, `test_path_join`, `test_realpath_compare`, `test_symlink_out_refused`, `test_tmpdir_used`, `test_sigint_exit130`(POSIX만, 그 외 skip+사유), `test_broken_pipe`, `test_long_line_limit`, `test_mixed_newlines`, `test_case_sensitive_fs`(필요 시 skip+사유).

### 15.3 적대적 경계 케이스 (하드 게이트 H1~H10, 반드시 통과)

| # | 공격/입력 | 기대 |
|---|---|---|
| **H1** | 1 MiB 한 줄(상한 8 MiB) + 100만 줄 | 메모리 증가가 라인 크기에 비례, O(세션) 유지 |
| **H2** | 10 MiB 한 줄(상한 초과) | `PG-I007`, skip 불가, exit 4 |
| **H3** | 중간에 손상 JSON + `--on-invalid fail` | exit 4, 감사에 `run_end status="aborted"`, **부분 집계를 내지 않는다** |
| **H4** | 같은 `--audit`에 **다른 입력** 2개를 실행 / **같은 입력**을 재실행 | 앞: `run` 2개·`run_id` 2개, 뒤: `run_id` 동일·`report --dedupe`가 최신만 |
| **H5** | `usage.cached_read > input_total` | invalid, 집계 제외, `PG-W011`, **exit 0**(분석은 계속) |
| **H6** | 시스템에 `sk-…`·`AKIA…`·Bearer 토큰 | 출력·감사 어디에도 원문 없음(`<redacted>`) |
| **H7** | `ts` 역순 100건 | `PG-I008` exit 4, `--repair-order`면 정렬 후 정상 |
| **H8** | 도구 5,000개 | `PG-I010`, `--allow-large`면 통과(메모리 상한 내) |
| **H9** | 200개 세션 × 3요청, 세션 교차(+1건 `ts` 역전) | 기본: 세션별 `seq`/쌍이 정확, 세션 간 상태 누수 없음. `--repair-order`: **2패스**가 교차를 풀어 역전 쌍도 정상(§2.3) |
| **H10** | 같은 입력을 두 번 분석 / `--from`만 바꿔 두 번 분석 | 앞: `run_id`·`lost_tokens` 동일(결정성). 뒤: **`run_id`가 다름**(M11) |

### 15.4 수동 검증 (구현 후 사람이 한 번)

```bash
# 1) 골든: 렌더가 계약대로인가
python -m prefix_guard doctor --json | python -c "import json,sys; d=json.load(sys.stdin); print([c for c in d['checks'] if c['id']=='D14'])"

# 2) 실측 규모: 1,000요청 세션에서 analyze 시간·메모리
/usr/bin/time -v python -m prefix_guard analyze big.jsonl --no-report --audit /tmp/a.jsonl

# 3) 감사 로그에 원문이 없는가
grep -c "SENTINEL" /tmp/a.jsonl    # 0

# 4) Windows PowerShell에서 한글 요약
python -m prefix_guard analyze snapshots.jsonl --format md > report.md
```

---

## 16. 구현 순서 (P1~P8) — 순차, 각 단계는 앞 단계의 테스트가 초록일 때만

| 단계 | 내용 | 파일 | 목표 줄 | 완료 기준 |
|---|---|---|---:|---|
| **P1** | 골격: `pyproject`·런처·`.gitignore`·`models.py`·`errors.py`·`tokens.py` | 12 | ~620 | `test_static`·`test_tokens` 초록, `python -m prefix_guard version` 동작 |
| **P2** | `canon.py` 렌더 2종 + 지문 + **골든 테스트** | 4 | ~520 | `test_canon`·`test_fingerprint`(골든 포함) 초록, D14 통과 |
| **P3** | `snapshot.py` 라인 리더·파싱·usage 정규화·**`--repair-order` 2패스** | 5 | ~640 | `test_parse` 27개 초록, P1~P22 엣지 통과 |
| **P4** | `compare.py` locate·classify·reconcile·**TTL 후처리 순서** | 4 | ~680 | `test_compare` 37개 초록, 실측 표(§7.9) 재현 |
| **P5** | `lint.py` 20규칙 + 마스킹 | 3 | ~520 | `test_lint` 27개 초록, L1~L18 통과 |
| **P6** | `pricing.py`·`loss.py` | 2 | ~380 | `test_pricing_loss` 16개 초록, X1~X10 통과 |
| **P7** | `audit.py`·`report.py`·`cli.py` | 5 | ~1,020 | `test_audit` 12·`test_report` 11·`test_cli` 28 초록, H3·H4·H6·H9·H10 통과 |
| **P8** | `doctor.py`·`selftest.py`·README·ARCHITECTURE·RUNBOOK·CI 패치 문서 | 6 | ~700 | `test_selftest_doctor`·`test_portability` 초록, `selftest`·`doctor` exit 0 |

**각 단계 금지 사항**:

- P2 전에 `compare`를 쓰지 않는다(렌더가 흔들리면 분류 테스트가 무의미).
- P3에서 `--repair-order`를 "나중에"로 미루지 않는다(파싱 계약의 일부).
- P4에서 `difflib`로 오프셋을 구하지 않는다(§7.3).
- P5에서 규칙을 "일단 warning으로" 두지 않는다(표의 severity를 그대로).
- P6에서 금액을 `float`로 계산하지 않는다.
- P7에서 exit 3을 게이트 밖에서 내지 않는다.
- P8에서 `reports/`에 산출물을 커밋하지 않는다.

---

## 17. 완료 정의 (DoD)

### 17.1 기능 체크리스트

- [ ] `analyze`가 세션·쌍·원인·손실·히트율을 낸다
- [ ] 8종 + 보조 2종 원인이 §7.1 사다리로만 정해진다(**설정이 메시지보다 앞**)
- [ ] `ttl-expiry`가 **end-to-end**로 나온다(`reconcile`이 `ttl` → 후처리, 재호출 없음)
- [ ] `canonical_only`(정규만 다른 변경)가 `ok`로 숨지 않는다
- [ ] 정렬 텍스트에 제어문자를 주입해도 메시지 경계가 위조되지 않는다
- [ ] `--repair-order`가 세션 교차 입력에서 **2패스**로 동작한다(H9)
- [ ] `lint` 20규칙이 카탈로그대로 동작한다
- [ ] `diff`가 블록별 차이와 첫 분기를 낸다(깨짐=exit 3)
- [ ] `report`가 감사 로그를 집계한다(가중 히트율·원인·세션)
- [ ] OpenAI/Anthropic `usage`가 같은 의미로 정규화된다
- [ ] 손실·절감·미형성이 정수 나노달러로 계산된다
- [ ] 감사 로그에 원문이 없다
- [ ] `--on-invalid` fail/skip + `--max-skip`이 동작한다
- [ ] `selftest` S01~S05, `doctor` D01~D14가 통과한다

### 17.2 정적 체크

```bash
cd prefix-guard
grep -rn "import socket\|import urllib\|import http\|import subprocess" prefix_guard/ && exit 1
grep -rn "^import pytest\|^from pytest" tests/ && exit 1
grep -rn "assert " prefix_guard/ && exit 1
python -m compileall -q prefix_guard tests
```

- 외부 패키지 import 0
- `assert` 0(라이브러리)
- `eval`/`exec`/`subprocess`/네트워크 0
- 라이브러리 `print` 0

### 17.3 문서 체크

- [ ] `README.md`에 §1.6 목차의 11개 절이 모두 있다
- [ ] README "알려진 한계"에 7개(토큰 ±40%, 렌더 근사, 배선 부재, 단가 예시, `properties` 순서 손실, **`canonical_only`의 `confidence=low`**, **정렬 좌표는 이스케이프된 텍스트 기준**)가 있다
- [ ] `docs/ARCHITECTURE.md`에 두 렌더·사다리·자원 수명이 한 장으로 있다
- [ ] `docs/RUNBOOK.md`에 "히트율이 떨어졌을 때" 5단계가 있다
- [ ] `docs/CI-PATCH.md`에 부록 A 블록이 그대로 있다

### 17.4 검증된 실측

- [ ] `python3 scratch/pg_probe/v11_verify.py`를 다시 돌려 §7.9 표·S02/S04·부록 C와 같은 결과가 나온다(36개 단언, 실패 0)
- [ ] 골든 지문 11개가 `doctor` D14에서 통과한다(`reproduce_golden.py`도 같은 값)

### 17.5 하지 않은 것 (명시)

- [ ] `/workspace/repos/agent-toolkit/`에 파일을 만들지 않았다
- [ ] `.github/workflows/` 파일을 만들지 않았다(부록 A 패치만)
- [ ] 스냅샷 덤프 배선을 만들지 않았다(§0.7-1)

---

## 18. 위험·한계·후속

### 18.1 위험 Top 6

| # | 위험 | 영향 | 완화 |
|---|---|---|---|
| R1 | **스냅샷 배선 부재** — 입력이 없으면 도구가 논다 | 높음 | 형식 계약 + `analyze --audit` 파이프라인 문서 + 부록 C.3 한 줄 덤프 예시. 배선은 control-room 후속 |
| R2 | **렌더 근사** — 프로바이더 실제 템플릿과 다르다 | 중간 | 화해(§7.7)로 "정적 ok인데 miss"를 드러낸다. 지문은 **필요조건**임을 README에 명시 |
| R3 | **토큰 ±40%** — 금액이 틀린다 | 중간 | 구간 표시, `--chars-per-token` 보정, 금액은 상대 비교용임을 명시 |
| R4 | **압축 휴리스틱 오탐** — 편집을 압축으로 부른다 | 중간 | 정확 규칙(truncate/drop)을 앞에 두고, 요약은 3조건 + `confidence` |
| R5 | **설정이 캐시 키인지 불확실** | 낮음 | `settings-mutation`은 evidence(`settings_keys`)를 남기고 `confidence=high`지만 "관측 기반" 주석. `--settings-ignore`로 조정 |
| R6 | **감사 로그 동시 쓰기** | 낮음 | "작성자 1명" 계약, `PG-S004`로 손상 감지, 후속에서 SQLite 인덱스 |

### 18.2 알려진 한계 (README에 그대로)

1. 렌더는 프로바이더 템플릿의 **근사**다. 지문이 같아도 캐시가 맞는다는 보장은 없다(화해로 확인).
2. 토큰은 **문자 기반 근사**이며 ±40% 오차가 있다. 그래서 README의 게이트 예시는 `--max-loss-usd 0.5`(자릿수 판정용)를 쓰고, 정밀 게이트는 `--chars-per-token`으로 보정한 뒤에 걸라는 문장을 넣는다.
3. `properties` 키 **순서** 변경은 지문에 반영되지 않는다(`sort_keys`).
4. 블록 태그(`\x1eT` 등)가 프롬프트 본문에 있어도 지문은 달라지고, 정렬 텍스트에서는 이스케이프되어 **블록·메시지 귀속을 위조하지 못한다**. 다만 오프셋은 **이스케이프된 텍스트**의 문자 위치다(원본 문자 위치와 2~3자 다를 수 있다).
5. `opcode`는 512자 넘는 삽입/삭제에서 `replace`로 근사된다(오프셋은 정확).
6. 압축 판정은 **휴리스틱**이다. `summary`의 `confidence`를 확인해야 한다.
7. `canonical_only`는 "본문은 같은데 정규 필드가 바뀌었다"는 표시이며 `confidence=low`다. 금액이 작을 수 있으니 **분류와 플래그**를 보라.
8. 단가표는 예시값이다.
9. 감사 로그는 **한 번에 한 작성자**만 안전하다.
10. `report`의 p50은 레코드 200만 건까지만 계산한다.
11. TTL은 **추정**이며, `ttl-expiry`는 `reconcile`이 `ttl`을 낼 때만 원인을 바꾼다.
12. `--chars-per-token`은 **전역 단일 계수**다(`--chars-per-token-model`은 후속 — §18.3). 모델이 섞인 세션에서는 한쪽이 체계적으로 틀린다.
13. `--rules-file`의 사용자 정규식은 **ReDoS**할 수 있다. v1.1은 규칙 적용 전 **입력 슬라이스 상한 64 KiB**를 두고, 넘으면 그 규칙을 건너뛰고 `PG-W006` 범주로 기록한다(타임아웃은 후속).

### 18.3 후속 (이번 범위 아님)

| 후속 | 왜 |
|---|---|
| 스냅샷 덤프 훅(프록시 미들웨어 / `hermes_client` 로그 변환) | R1. 이 도구의 실제 입력을 만든다 |
| SQLite 인덱스(`--db`) | 수십만 요청의 다중 런 추세·p50 |
| 접두 **증분 렌더**(해시 캐시) | 10만 요청 규모에서 `O(Σ|prefix|)` 비용 |
| 프로바이더별 실제 렌더러(토큰 템플릿) | R2. 문서화된 형식만으로는 한계 |
| `cachekeep` 연동 | 워밍 손익 계산에 이 도구의 히트율 정의를 재사용 |
| `--chars-per-token-model NAME=F` | L7 대응. 모델이 섞인 세션의 토큰 오차를 모델별로 줄인다 |
| `--max-loss-tokens`(상대 게이트) | L2 대응. 금액 게이트가 토큰 오차 밴드 안에 있는 문제를 없앤다 |
| `--rules-file` 정규식 타임아웃(`time.perf_counter` 중단) | L8 대응 |
| GitHub Actions 주석(`--format github`) | PR에서 finding을 인라인 표시 |
| `--baseline` | "지난 런 대비 히트율 하락" 게이트 |

---

## 부록 A. CI 연결 — 루트 `ci.yml` 패치 (구현 에이전트는 푸시하지 않는다)

`@stew0927-bot`에는 workflows 권한이 없다(USER.md 각주 22·23). 그래서 **워크플로 파일을 만들지 않고**, 루트 워크플로에 들어갈 **정확한 패치 블록**만 전달한다. 사용자가 직접 적용한다.

### A.1 `agent-toolkit/.github/workflows/ci.yml` — 4곳

**(1) 도구 목록** (`TOOLS = [` 블록, `"budgetctl",` 다음 줄)

```diff
           TOOLS = [
               "cron-guard",
               "agent-hooks",
               "merge-gate",
               "output-guard",
               "py-codegraph",
               "exec-critic",
               "circuit-guard",
               "run-journal",
               "stream-guard",
               "budgetctl",
+              "prefix-guard",
           ]
```

**(2) 머리 주석의 개수** (파일 상단)

```diff
-#   workflow_dispatch 이면 10개 도구를 전부 돌린다.
+#   workflow_dispatch 이면 11개 도구를 전부 돌린다.
```

**(3) 안내 문구 2곳** (`emit(TOOLS, ...)` 문자열)

```diff
-              emit(TOOLS, "workflow_dispatch → 전체 10개 도구")
+              emit(TOOLS, "workflow_dispatch → 전체 11개 도구")
...
-                  emit(TOOLS, "도구 밖 경로 변경({path}) → 전체")
+                  emit(TOOLS, "도구 밖 경로 변경({path}) → 전체")   # 문구 그대로, 개수 없음
```

> (3)은 실제로 **문구에 개수가 들어간 곳만** 고친다. `rg "10개" .github/workflows/ci.yml README.md`로 확인한다.

**(4) selftest/doctor 분기** (`case "${{ matrix.tool }}" in`, `budgetctl)` 다음·`*)` 앞)

```diff
             budgetctl)
               # 원장도 러너 임시 디렉터리의 새 DB로 점검한다(홈 오염 방지).
               python -m budgetctl --db "$db" init
               python -m budgetctl --db "$db" doctor
               python -m budgetctl selftest
               ;;
+            prefix-guard)
+              # 렌더 골든(D14)·마스킹(D10)·감사 왕복(D13)을 포함한 자기검사.
+              # 감사 로그는 러너 임시 디렉터리에만 쓴다(홈 오염 방지).
+              python -m prefix_guard selftest
+              python -m prefix_guard doctor --json \
+                --tmp-dir "$RUNNER_TEMP/prefix-guard" > "$RUNNER_TEMP/prefix-guard-doctor.json"
+              ;;
             *)
               echo "unknown tool: ${{ matrix.tool }}" >&2
               exit 1
```

- `unittest discover`는 `-t .` 없이 동작한다(circuit-guard만 예외).
- `doctor`는 WARN(단가 시드)만으로는 exit 0이다. FAIL이면 6으로 CI가 실패한다 — 그것이 의도다.

### A.2 루트 `README.md` — 표 1행 + 개수 2곳

```diff
 | [`budgetctl/`](budgetctl/README.md) | SQLite WAL + 정수 나노달러(`BEGIN IMMEDIATE`) 기반 AI 호출 예산 원장·게이트·쿨다운·킬 스위치 | `python -m unittest discover -s tests` (N) |
+| [`prefix-guard/`](prefix-guard/README.md) | 요청 스냅샷 JSONL에서 프롬프트 캐시 접두사 지문·첫 분기·파괴 원인·재처리 손실을 내는 오프라인 린터 (OpenAI·Anthropic usage 정규화) | `python -m unittest discover -s tests` (236) |
```

```diff
-루트 워크플로 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 하나가 10개 도구를 모두 검사합니다.
+루트 워크플로 [`.github/workflows/ci.yml`](.github/workflows/ci.yml) 하나가 11개 도구를 모두 검사합니다.
...
-  또는 `workflow_dispatch`로 직접 돌리면 **10개 도구 전부**를 돌립니다.
+  또는 `workflow_dispatch`로 직접 돌리면 **11개 도구 전부**를 돌립니다.
```

### A.3 CI 명령과 로컬 명령의 동일성

| 단계 | CI | 로컬 |
|---|---|---|
| 단위 테스트 | `python -m unittest discover -s tests` | 동일 |
| 자체검사 | `python -m prefix_guard selftest` | 동일 |
| 환경검사 | `python -m prefix_guard doctor --json` | 동일 |
| 파이썬 | 3.12 | 개발자 환경(3.10+에서도 통과해야 한다) |

> 3.10에서만 깨지는 것(`fromisoformat("…Z")`)은 **3.10 호환 코드**로 막았으므로 3.12 CI가 통과해도 3.10 안전이 증명되지는 않는다. `doctor` D01이 3.10 미만을 FAIL로 잡고, `test_parse.py::test_ts_z`가 **문자열 치환 경로**를 직접 검사한다.

---

## 부록 B. README 골자 (그대로 쓸 문장)

```markdown
# prefix-guard

프롬프트 캐시의 비용은 "무엇을 보냈나"가 아니라 **"앞부분이 지난번과 같은가"** 에서 갈립니다.
`prefix-guard`는 프록시가 남긴 **요청 스냅샷 JSONL**을 읽어 캐시를 깨는 변경을 찾아내고,
`usage`의 캐시 토큰으로 실제 히트율과 재처리 손실을 계산합니다. 표준 라이브러리만, 네트워크 0.

## 기능
- **접두사 지문**: `tools → system → messages`를 결정론적으로 렌더해 SHA-256 32자로 요약합니다.
- **첫 분기**: 두 요청이 처음 달라지는 문자 위치·줄·근사 토큰을 냅니다(문자 오프셋은 정확).
- **원인 분류**: `tools-order`·`system-edit`·`mid-insert`·`model-switch`·`compaction`·`settings-mutation`·`below-min-tokens`·`ok` + `ttl-expiry`·`unknown`.
- **손실 회계**: 미스 1회의 재처리 토큰과 금액(정수 나노달러), 캐시가 아낀 금액.
- **린트 20규칙**: 동적 값 위치, 도구 정렬/중복/스키마, 최소 토큰, 중간 지시.
- **화해**: "정적 예측 vs 관측 `usage`"를 대조해 모델이 틀린 지점을 드러냅니다.

## 설치 없이 실행
cd prefix-guard
PYTHONPATH=. python -m prefix_guard selftest
PYTHONPATH=. python -m prefix_guard doctor
PYTHONPATH=. python -m prefix_guard analyze snapshots.jsonl --audit cache.audit.jsonl

## 알려진 한계
- 렌더는 프로바이더 템플릿의 **근사**입니다. 지문이 같다는 것은 캐시가 맞는다는 **필요조건**입니다.
- 토큰은 문자 기반 근사이며 **±40%** 오차가 있습니다(`--chars-per-token`으로 보정). 그래서 `--max-loss-usd`는 **자릿수 판정용**으로 쓰고, 정밀 게이트는 보정 뒤에 거세요.
- `properties` 키 순서 변경은 지문에 반영되지 않습니다.
- 단가표는 **예시값**입니다. 실제 청구와 다릅니다.
- 요청 스냅샷을 만드는 배선은 이 도구 밖에 있습니다(형식은 README 3절).
- 본문은 같고 `tool_call_id` 같은 필드만 바뀐 변경은 `canonical_only`(`confidence=low`)로 표시됩니다. 손실 금액이 작을 수 있으니 **분류와 플래그**를 보세요.
- 오프셋은 **이스케이프된 정렬 텍스트** 기준입니다(제어문자가 본문에 있으면 원본 문자 위치와 2~3자 다를 수 있습니다).
```

## `docs/RUNBOOK.md` 골자 — "히트율이 떨어졌을 때"

1. `analyze --audit`로 원인 분포를 본다(`report --by cause`).
2. `tools-order`가 1위면: 도구 목록 정렬 + 새 도구는 **끝에** 추가 + 끌 때는 `tool_choice:"none"`.
3. `system-edit`가 1위면: `lint`로 동적 값 위치를 확인하고, 날짜·세션ID를 **시스템 끝 또는 메시지 뒤**로 옮긴다.
4. `mid-insert`/`compaction`이면: 추가 지시·압축을 **턴 경계**로 옮긴다.
5. `unexplained-miss`가 많으면: TTL·브레이크포인트·프로바이더 캐시 설정을 확인한다(정적 모델의 한계).

---

## 부록 C. 입출력 예제

### C.1 입력 (두 줄) — 그대로 실행하면 C.2가 나온다

```python
# 도구 두 개(§4.5와 같은 모양)
grep = {"name": "grep", "description": "검색",
        "input_schema": {"type": "object", "properties": {"pat": {"type": "string"}}}}
read_file = {"name": "read_file", "description": "파일 읽기",
             "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}

# 5,841자 ≈ 1,471토큰. 접두 최소치(1,024)를 넘어 **below-min에 덮이지 않는다**.
SYS = ("You are a coding agent operating inside a repository.\n"
       "Follow the repository rules exactly and keep replies short.\n"
       "When you need a file, read it first; never guess its contents.\n") * 33

rec1 = {"ts": "2026-12-08T02:27:57Z", "session_id": "s-01", "model": "claude-sonnet-4-6",
        "system": SYS,
        "tools": [grep, read_file],                     # 정렬됨(grep < read_file)
        "messages": [{"role": "user", "content": "u1"}],
        "settings": {"effort": "high"},
        "usage": {"input_tokens": 1180, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 1471, "output_tokens": 80}}

rec2 = {"ts": "2026-12-08T02:28:31Z", "session_id": "s-01", "model": "claude-sonnet-4-6",
        "system": SYS,
        "tools": [read_file, grep],                     # 순서만 뒤집힘 → tools-order
        "messages": [{"role": "user", "content": "u1"},
                     {"role": "assistant", "content": "a1"},
                     {"role": "user", "content": "u2"}],
        "settings": {"effort": "high"},
        "usage": {"input_tokens": 1240, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 1500, "output_tokens": 90}}
```

> 두 줄을 JSONL로 쓰는 코드는 `scratch/pg_probe/v11_verify.py`의 E구역에 있다. 아래 C.2·C.4의 수치는 **그 실행 결과**다(추정이 아니다). v1.0의 예제는 접두가 78토큰이라 `lost 980`이 **산술적으로 불가능**했고(감사 C5), 원인도 `below-min-tokens`여야 했다.

### C.2 `analyze` 텍스트 출력 (위 입력의 실제 값)

```
prefix-guard 0.1.0 · run 3f2a9c1d8e4b7a06 · snapshots.jsonl (2 records, 0 skipped)

sessions 1 · pairs 1 · breaks 1
hit rate   0.0%  (cached 0 / input 5391, valid usage 2/2)
lost       1467 tokens · $0.005061  (claude-sonnet-4-6)
saved      $0.000000
never formed 0 tokens

by cause      pairs   lost tokens   lost USD
  tools-order      1          1467   $0.005061

findings 3 (error 0 · warning 1 · info 2)
  PG-L104 warning  s-01#2  도구 순서가 정렬되어 있지 않습니다.
          hint: 도구는 항상 같은 정렬 순서로 보내세요.
  PG-L109 info     s-01#1  명시적 캐시 브레이크포인트가 없습니다.
  PG-L109 info     s-01#2  명시적 캐시 브레이크포인트가 없습니다.

gate: fail_on=error → 통과 (exit 0)
```

검산: `input_total = (1180+1471) + (1240+1500) = 5391`, `cached = 0` → 히트율 0.0%. `lost = prev 1471 - matched 4 = 1467`, `1467 × (3,750 - 300) nano = 5,061,150 nano = $0.005061`.

### C.3 스냅샷 덤프 배선 (이 도구 밖 — 형식 계약의 소비 예)

프록시/하네스에서 **요청을 보내기 직전** 아래 형태로 한 줄 append하면 이 도구가 그대로 읽는다. (`execute`는 하네스 쪽 코드이며 이 저장소에 들어오지 않는다.)

```python
# harness 쪽 스케치 — 이 저장소 파일이 아니다.
import json, hashlib

def dump(path, *, session_id, model, system, tools, messages, settings=None, usage=None, ts=None):
    rec = {"ts": ts, "session_id": session_id, "model": model, "system": system,
           "tools": tools, "messages": messages, "settings": settings or {}}
    if usage:
        rec["usage"] = usage
    line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")
```

> **주의**: 원문을 그대로 저장하므로 **비밀값이 섞일 수 있다**. 덤프 경로는 접근이 제한된 디렉터리로 두고, 공유 전에 `lint`/`analyze`가 원문을 출력하지 않는다는 점(마스킹 계약)을 신뢰하되 **파일 자체는 보호**해야 한다.

### C.4 `diff` 텍스트 출력 (C.1의 두 줄)

```
a.json vs b.json
  cache key   DIFFERENT
  cause       tools-order / reorder
  first diff  block=tools offset=17 line=1 opcode=replace size=0 (approximate)
  tokens      prev 1471 · matched 4 · lost 1467 ($0.005061)

  blocks      model=same tools=CHANGED system=same messages=CHANGED settings=same
  left        prefix e21d179471de766d79ec0adfa6cf3f61
  right       prefix 8b9d08c6251ead733b40c1d4baa9a9fe
```

> `opcode=replace`이고 `approximate=true`인 것은 정상이다. 도구 두 개를 맞바꾼 변경은 "삽입 하나"로 환원되지 않으므로 앵커 probe(512자)가 실패하고 `replace`로 보고된다(**오프셋 17은 정확**). v1.0 예제의 `opcode=insert size=0`은 모순된 표기였다(삽입인데 크기 0).

### C.5 `report --format md` (예시)

```markdown
| 항목 | 값 |
|---|---:|
| runs | 3 |
| requests | 420 |
| hit rate (weighted) | 71.0% |
| breaks | 31 |
| lost | $0.1220 |
| saved | $0.4400 |

| cause | pairs | lost USD |
|---|---:|---:|
| system-edit | 12 | $0.0310 |
| mid-insert | 9 | $0.0230 |
| compaction | 6 | $0.0180 |
| tools-order | 4 | $0.0500 |
```

---

## 부록 D. 구현자에게 주는 마지막 규칙 10개

1. **이 문서에 없는 결정은 하지 않는다.** 필요하면 문서를 먼저 고치고 커밋 메시지에 근거를 남긴다.
2. **골든 지문을 가장 먼저 맞춘다.** `doctor` D14가 빨간 동안 다른 작업을 하지 않는다.
3. **두 렌더를 합치지 않는다.** 해시는 정규, 오프셋은 정렬.
4. **오프셋을 `difflib`로 구하지 않는다.** 접두 스캔 + 앵커 probe.
5. **금액을 `float`로 만들지 않는다.** 정수 나노달러.
6. **원문을 감사·리포트·finding에 넣지 않는다.** 기본은 마스킹, `--include-snippets`도 마스킹.
7. **실패는 조용히 넘기지 않는다.** skip은 `--max-skip`과 함께만.
8. **exit 3은 게이트 전용.** 내부 오류를 3으로 바꾸지 않는다.
9. **Windows에서 먼저 상상한다.** 줄바꿈·인코딩·`os.replace`·`ZoneInfo`·경로.
10. **테스트를 지워 통과시키지 않는다.** 플랫폼이 표현할 수 없는 것만 사유를 적고 skip한다.

---

## 부록 E. 실측 (계획 단계 검증)

작업 산출물:

| 스크립트 | 무엇을 증명하는가 |
|---|---|
| `scratch/pg_probe/v11_verify.py` | **v1.1의 모든 수치**(골든 11개, 감사 C1~C5·M1~M16 재현, §7.9 표, S02/S04, 부록 C, §8.3, tz 폴백) — 36개 단언, **실패 0**. 출력: `scratch/pg_probe/v11_verify.out` |
| `scratch/pg_probe/reproduce_golden.py` | §4 코드를 그대로 옮겨 골든 지문 11개 재현(v1.0 스크립트) |
| `scratch/pg_probe/probe_final.py` | 분류·토큰·처리량 초기 측정(v1.0, 374토큰 픽스처) |

> **아래 표(374토큰)는 v1.0 측정이다.** §7.9는 v1.1에서 **1,520토큰 픽스처로 다시 쟀다**(C5). 두 표의 차이는 픽스처 크기뿐이며 원인·종류·비율은 같다. 아래 표를 인용할 때는 반드시 "접두 374토큰, `min_token_state=below`"라는 조건을 함께 적는다 — v1.0 문서는 조건 없이 인용해 자기 규칙(`below-min-tokens`)과 모순됐다.

아래는 그 출력 원문이며, 계획서의 §4·§5·§6·§7·§9가 인용하는 수치다.

```
case        cause            block     kind         offset matched   prev   lost  line
identical   ok               -         identical      1502     374    374      0    21
append      ok               -         append         1502     374    374      0    21
tail-extend ok               -         tail-extend    1502     374    374      0    21
reorder     tools-order      tools     reorder          20       6    374    368     1
tool-def    tools-order      tools     definition       22       7    374    367     1
tool-add    tools-order      tools     add             400     109    374    265     1
tool-drop   tools-order      tools     remove          253      69    374    305     1
sys-append  system-edit      system    append         1460     363    374     11    21
sys-time    system-edit      system    edit           1479     368    380     12    21
mid-insert  mid-insert       messages  insert         1468     365    374      9    21
edit-prev   mid-insert       messages  edit           1481     368    374      6    21
truncate    compaction       messages  truncate       1481     368    374      6    21
compaction  compaction       messages  summary        1468     365    374      9    21
settings    settings-mutation settings  -                 0       0    374    374     1
model       model-switch     model     -                 0       0    374    374     1

--- opcode 경계 ---
  insert-mid   {'offset': 3, 'opcode': 'insert', 'size': 3}
  delete-mid   {'offset': 3, 'opcode': 'delete', 'size': 3}
  replace      {'offset': 3, 'opcode': 'replace', 'size': 0}
  insert-end   {'offset': 6, 'opcode': 'insert', 'size': 2}
  delete-tail  {'offset': 6, 'opcode': 'delete', 'size': 2}
  replace-tail {'offset': 3, 'opcode': 'replace', 'size': 0}
  same         None
  empty->x     {'offset': 0, 'opcode': 'insert', 'size': 1}
  x->empty     {'offset': 0, 'opcode': 'delete', 'size': 1}

--- 토큰 구간 불변식 ---
  violations: 0 / 11

--- 처리량 ---
  counts(180k ko): 31.3 ms
  first_div(192k, 1 삽입): 5.8 ms

--- JSON 함정 ---
  NaN 수용(기본): {'a': nan}
  parse_constant 거부: non-finite constant: Infinity
  중복 키 탐지: [('a', 1)]     # object_pairs_hook이 [('a',1),('a',2)]를 받는다

--- 타임스탬프 ---
   2026-12-08T02:27:57Z -> 2026-12-08T02:27:57+00:00
   2026-12-08T11:27:57+09:00 -> 2026-12-08T02:27:57+00:00
   1765157277000 -> 2025-12-08T01:27:57+00:00     # ms → 초 변환 확인
   2026-12-08T02:27:57 -> 2026-12-08T02:27:57+00:00   # naive → UTC 가정

--- 금액 ---
  3.75 -> 3750   0.30 -> 300   1.5625 -> 1563
  lost_nano = 10000 * (3750-300) = 34,500,000 = $0.0345
```

### E.1 별도 측정 (본문이 인용하는 수치)

| 항목 | 측정 | 명령/조건 |
|---|---|---|
| 프레이밍 주입 | 프레임 `False`, `"|"` 연결 **True**, 단순 연결 **True** | `["a|b","c"]` vs `["a","b|c"]` |
| OpenAI/Anthropic 도구 정규화 동등 | `True` | 같은 도구를 두 모양으로 렌더 |
| `SequenceMatcher(autojunk=True)` | 192,000자에서 **124.9ms**, 매치 블록 `[Match(0,0,100000), Match(192000,192001,0)]` — 실제 1자 삽입을 **건너뛴다** | `big_a[:100000]+"X"+…` |
| 접두 스캔 | 같은 입력 **5.8ms**, `offset=100000` 정확 | `first_div` |
| 토큰 증분 | 1,000요청 append-only: **23.1초 → 0.25초** | 전체 재계산 vs 델타 가산 |
| `counts` | 180k 한글 **31.3ms**(`findall` 18.5ms → `subn` 11.4ms 개선) | §5.2 |
| 토큰 구간 | 11개 표본 **위반 0** | `lower ≤ point ≤ upper` |
| SHA-256 | 200k×1,000회 **0.13초** | 해시는 병목이 아니다 |

### E.2 계획 단계에서 **폐기한 설계** (v0 → v1)

| v0 | 실패 | v1 |
|---|---|---|
| 블록을 바깥 길이 헤더 `[MESSAGES:1396]`로 감쌈 | append-only인데 `offset`이 항상 메시지 블록 시작(1898)으로 뭉개짐, `matched`가 `< 0.02 * prev` | 바깥 헤더 제거, **원소 단위 프레임 + 1바이트 블록 태그** |
| 한 렌더로 해시·오프셋 모두 | 위 실패를 피하려 헤더를 없애면 `["ab","c"]`/`["a","bc"]` 충돌 | **정규(해시) / 정렬(오프셋) 분리** |
| `norm_tool`이 `extra`에 `name/description/schema`를 중복 포함 | 접두 토큰이 부풀고(476→374) OpenAI/Anthropic 지문이 어긋남 | `_TOOL_KNOWN` 제외 목록 |
| `ok`에서 `matched = tokens(prev[:0])` | append가 `lost=prev`로 계산됨(476 손실) | `ok`의 `offset = len(prev.aligned)` |
| `difflib`로 첫 분기 | autojunk가 분기를 건너뛰고 5~20배 느림 | 접두 스캔 + 앵커 probe |
| 압축 판정을 "메시지 수 감소"만으로 | 요약 1개로 바뀐 케이스가 `mid-insert/edit`로 오분류 | 해시 정렬 + 크기 비율 + 마커 3조건 |

### E.3 v1.1 재측정 (`v11_verify.py`, 1,520토큰 접두)

```
정적 블록: 시스템 5841자, 접두 point=1520 lower=1081 upper=2289 → min_token_state=above (min 1024)
case              cause               kind         offset matched   prev   lost  line
identical         ok                  identical      6283    1520   1520      0   100
append            ok                  append         6283    1520   1520      0   100
tail-extend       ok                  tail-extend    6283    1520   1520      0   100
tools reorder     tools-order         reorder          20       6   1520   1514     1
tools definition  tools-order         definition       22       7   1520   1513     1
tools add         tools-order         add             400     109   1520   1411     2
tools remove      tools-order         remove          253      69   1520   1451     1
system append     system-edit         append         6241    1509   1520     11   101
system timestamp  system-edit         edit           6260    1514   1526     12   100
mid insert        mid-insert          insert         6249    1511   1520      9     1
edit previous     mid-insert          edit           6262    1514   1520      6     1
truncate          compaction          truncate       6262    1514   1520      6     1
summary           compaction          summary        6249    1511   1520      9     1
settings          settings-mutation   -                 0       0   1520   1520     1
model             model-switch        -                 0       0   1520   1520     1
```

**감사 결함 재현 결과(전부 통과)**

| 항목 | v1.0 결과 | v1.1 결과 |
|---|---|---|
| C1 `[u1,a1,u2,a2]→[u1,a1]` | `IndexError` | `compaction/truncate`, `msg_index=2` |
| C1 cur 메시지 0개 | `IndexError` | `compaction/truncate`, `msg_index=0` |
| C3 설정 변경 + append | `ok` (cache_key 다름) | `settings-mutation` |
| C4 `ttl` end-to-end | `consistent` (도달 불가) | `ttl-expiry` + `ttl`, `matched=0`, `lost=1520` |
| C4 ttl 아님(gap 10초) | — | `ok` + `unexplained-miss` |
| M1 `messages=[1]` | `AttributeError` | 예외 없음(총함수) |
| M2 `tool_call_id` 변경 | `ok/tail-extend`, `lost=0` | `mid-insert/edit`, `canonical_only=true`, `lost=5` |
| M4 `web_search` vs `code_interpreter` | 같은 지문(`7f755b70…`) | **다른 지문** |
| M5 이미지 `cache_control` 변경 | 같은 지문 | **다른 지문** |
| M8 본문에 `\x04assistant\x00` 주입 + 1개 삭제 | `ok` | `mid-insert/edit` (ok 아님) |
| C2 tzdata 없음 + naive ts | `ZoneInfoNotFoundError` → exit 2 | `+00:00` 정상 |
| C2 tzdata 없음 + `--assume-tz Asia/Seoul` | 예외 | `+09:00` 폴백 |
| m6 `1796696877000` | — | `2026-12-08T02:27:57Z` |
| m1 `locate("a\nb","a\nb")` | `line=2` | `line=3`(마지막 줄+1) |

> 이 표를 재현하는 명령: `python3 scratch/pg_probe/v11_verify.py` (표준 라이브러리만, 네트워크 0).

---

## 부록 F. v1.0 → v1.1 변경 이력(요약)

| 분류 | v1.0 | v1.1 |
|---|---|---|
| 사다리 순서 | model → tools → system → messages(4a) → settings | model → **settings** → tools → system → messages(5a/5b) |
| `canonical_only` | 문장만 있고 경로 없음 | `message_kind` (2) 분기에서 생성, `confidence=low` |
| TTL | 사다리 후처리와 화해가 서로를 무효화 | `reconcile` 먼저 → `ttl`이면 원인만 덮어쓰기 |
| 도구 정규화 | `type` 항상 버림 | `function` 봉투일 때만 버림 |
| 이미지 정규화 | 4필드로 치환 | 원본 키 + `sha256`/`bytes` |
| 정렬 텍스트 | 제어문자 그대로 | `esc()`로 6종 이스케이프 |
| 시간대 | 기본에도 `ZoneInfo` 호출 | 기본 `timezone.utc` 객체, 이름 줄 때만 `ZoneInfo` |
| 경고 | `PG-I0xx`(exit 4 공간) | `PG-W0xx`, 예외 아님 |
| `--repair-order` | 단일 패스 버퍼링 | **2패스 색인·재읽기** |
| `run_id` | 일부 인자만 | 유효 설정 전체 + 버전 + 파일 해시 |
| §7.9 표 | 374토큰(`below` → 규칙과 모순) | 1,520토큰(`above`) 재측정 |
| 테스트 | 210 | **236** |

> **이 표가 이 계획의 가치다.** 구현자는 같은 함정을 다시 밟지 않는다.
