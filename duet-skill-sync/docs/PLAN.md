# duet-skill-sync 구현 계획 (v1.1 — 적대적 감사 반영 확정 계약)

> **v1.1 변경 요약**(v1.0 → v1.1): 적대적 감사에서 **CRITICAL 3 · HIGH 12 · MEDIUM 18 · LOW 10**를 찾아 본문에 반영했다. 정본 규칙 팩이 자체 안전 검사에 걸려 `DSS-V003`으로 **도구가 시작조차 못 하던 문제**(C1), DDL이 선언한 append-only 계약과 트리거 수 불일치(C2), 반복 실행 시 id 충돌로 PK 위반(H2)이 대표적이다. **실측**(v1.1 기준, `audit-dss/` 스크립트로 확인): 테이블 **14** · 뷰 **3** · 트리거 **10** · 인덱스 **15** · 규칙 **18** · 신호 **46** · 오류 코드 **37** · 경고 코드 **13** · 테스트 **403**. 감사 근거·재현 명령·조치 목록은 **부록 F**, 열린 질문 9개의 확정 답은 **부록 E**에 있다.
>
> **v1.0을 읽고 있던 구현자는 §0.5 D21~D34, §3.2(필드 추가), §4.1(트리거·컬럼), §4.1.1(id), §6.4(가드 효과), §10.6(공유 옵션)을 먼저 확인한다.** v1.1은 v1.0의 구조를 버리지 않았고, **모순을 없애고 실행 불가 지점을 고친 판본**이다.

> **한 줄**: 규칙은 **로컬에 흩어져 있고**, 읽는 쪽(Duet·Pickle·Muse)은 **그 로컬을 못 읽는다**. 그래서 사람이 매번 손으로 옮기고, 옮기는 동안 ① 로컬 도구(`Bash`·`.claude/`)를 그대로 가져가 **실행되지 않는 절차**가 되고 ② 사람이 보는 채팅에서 잘 되던 스킬이 아무도 안 보는 아침 브리핑에서 길어지고 출처를 빼먹고 초안을 「완료」라고 하며 ③ 「매시간 확인」·「중요한 거 다」·「MUST」가 그대로 박혀 **토큰만 태운다**. `duet-skill-sync`는 로컬 규칙 표면을 **파싱 → 린트(18규칙) → 대상별 붙여넣기 텍스트/스킬 묶음 생성 → 해시 원장으로 드리프트 추적**까지 결정론으로 처리하는 **오프라인 패키저**다.
>
> **근거(1차, 이 저장소의 문서)**:
> - `downloads/claude-duet-and-muse-guide.md` §3.1(`duet-skill-sync` 명세 초안)·§3.5~3.7(비교·순서·다음 액션) — 이 도구의 범위·산출물·13규칙·규모(테스트 280~360, PLAN 약 1,200줄)의 출처.
> - `repos/tech-archive/07-claude-duet-and-muse/2026-12-12-claude-duet-setup-and-context.md` — **S12**(Duet은 로컬 `CLAUDE.md`·`.claude/skills/`를 못 읽는다 · 스킬은 claude.ai Settings > Skills로), **S13**(SOP를 스킬로 패키징), **S14**(지속 규칙은 메모리, 주기는 채널 — 메모리에 주기를 넣으면 채널마다 중복 스윕), **S16**(Duet-ready 스킬의 비대화형 제약: `brief_length`·`cite_sources`·`default_action: draft`·`requires_approval: send`·`cadence`), **S17**(프롬프트 3요소: 출처·금지·완료 기준), **S08**·**S09**(거부 목록·승인-위임 2분법).
> - `repos/tech-archive/07-claude-duet-and-muse/2026-12-12-claude-duet-execution-and-cost.md` — **X03**(루틴 프롬프트 5부작), **X04**(조건부 체크인), **X13**(브리핑 항목 상한·무소식), **X14**(설정했다 ≠ 돌았다), **X20**(사용량 다이어트 7원칙), 그리고 **§5 하네스 안티패턴 실측**(검증 의식 +23% · 매 단계 리뷰 +89% · 강제 위임 +55% · 부스터 +11%).
> - `repos/agent-toolkit/README.md`(폴더=도구 규약) · `hobble-audit/docs/PLAN.md`(문서 형식·DDL·CLI·테스트 명세 형식) · `mem-intake/docs/PLAN.md`(append-only·정책 데이터·미확인 표기) · `docs/WINDOWS.md`(CRLF·UTF-8 스트림·8.3 단축명·`.cmd` 런처 계약).
>
> **문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 **시그니처·DDL·탐지 패턴·템플릿·종료 코드·테스트 목록**을 그대로 따른다. 문서에 없는 결정이 필요하면 **코드를 먼저 고치지 말고 이 문서를 고친 뒤** 커밋 메시지에 근거를 남긴다. 계약과 코드가 다르면 **계약이 이긴다**.
>
> **읽는 순서(구현자)**: §0(범위·결정) → §3(모델·시그니처) → §4(원장 DDL) → §5(파서 계약) → §6(린트 18규칙 + 부록 A 정본 팩) → §7(export 템플릿) → §8(bundle) → §9(drift) → §10(CLI·종료 코드) → §15(테스트 403) → §17(DoD).
>
> **지금 하지 않는 것**: 코드·테스트·픽스처를 만들지 않는다. **이 파일 하나만** `repos/agent-toolkit/duet-skill-sync/docs/PLAN.md`에 쓴다. 기존 16개 도구·`control-room`을 **읽기만** 하고 한 줄도 바꾸지 않는다. 커밋·푸시·CI 등록도 하지 않는다(메인에서 일괄 처리). **다음 단계는 구현**(§16 M1~M6)이다 — 적대적 감사는 v1.1에서 끝났고 결과는 부록 F에 있다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| **G1** | 로컬 규칙 표면(`CLAUDE.md`·`AGENTS.md`·`.claude/skills/*/SKILL.md`·`rules/*.md`·`duet.yaml`)을 **한 번의 결정론 파싱**으로 읽어 `Surface` 객체로 만든다. 읽은 바이트의 sha256이 그대로 원장의 기준 해시가 된다 | `parser.parse_surface` |
| **G2** | **린트 18규칙**(DSS-L001~DSS-L018)을 **데이터**(`data/lint-rules.v1.json`)로 적용한다. 엔진은 탐지기 9종만 갖고, 규칙 추가에 코드 수정이 필요 없다 | `linter.load_rulepack`, `linter.detect` |
| **G3** | **부정문·예시·펜스·인라인코드·인용·거부 섹션**을 전역 가드로 억제한다. 「다시 확인하지 마」가 「검증 의식」 후보가 되면 이 도구의 최악 실패다 | `linter.apply_guards`, §6.4 |
| **G4** | `finding_id`는 `sha256(rule_id ␟ unit_kind ␟ unit_key ␟ snippet_norm)[:16]`로 **결정적**이다. 같은 문장·같은 단위는 언제나 같은 id, 문장이 바뀌면 새 id. 표면 전역 규칙(L007)은 `unit_kind='surface'`·`snippet_norm=''`이라 **앵커 파일이 바뀌어도 id가 고정**된다 | `linter.finding_id` |
| **G5** | **대상 4종**(`claude-ai`·`duet-channel`·`pickle`·`muse`)별 **붙여넣기 텍스트**를 만들고, 같은 입력·같은 옵션이면 **바이트까지 같다** | `exporter.export` |
| **G6** | `duet-bundle/`에 **업로드용 묶음**(`skills/<이름>/SKILL.md`·`memory-block.md`·`bundle.json`·`lint.json`·`REPORT.md`)을 만들고, `bundle.json`의 해시로 **재검증**한다 | `bundler.build`, `bundler.verify_bundle` |
| **G7** | **드리프트**를 잡는다: 마지막 export 때의 원본 해시 vs 지금 원본 해시. 상태는 `tracked/changed/stale/orphaned/untracked` 5종이며 **원본을 고치지 않고 알려만 준다** | `drift.evaluate`, §9 |
| **G8** | 상태는 **SQLite WAL 원장** 하나(`.duet-skill-sync/ledger.db`)에 남는다. `hist`는 **append-only 5표**(`audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports`)이고 `UPDATE`/`DELETE` 10개 트리거가 **거부**한다 | `ledger.CORE_STATEMENTS` |
| **G9** | **비밀값을 저장하지 않는다.** 원문은 어떤 표에도 컬럼에도 들어가지 않는다(저장은 `snippet_hash` + 120자 미리보기). 비밀값 패턴이 걸리면 ① 린트 ERROR ② 미리보기·본문 모두 `[redacted:<kind>]`로 치환하고 수를 계수한다 ③ `snippet_hash`도 원문 해시가 아니라 `sha256(kind ␟ len ␟ first2 ␟ last2)`다(D31) | `linter.detect_secret_scan`, `text.redact_secrets`, §13.4 |
| **G10** | **로그인·자동 업로드·브라우저 조작·네트워크가 없다.** 표준 라이브러리만 쓰고, 산출물은 사람이 복사해 붙여넣는 **텍스트**까지다(클립보드 API도 쓰지 않는다) | 전체, §0.2 |
| **G11** | 경로는 `--root` 안으로 **봉인**된다. `..` 탈출·심볼릭 링크/정션 탈출·드라이브 문자·UNC를 거부하고, 순환은 방문 집합으로 끊는다 | `paths.resolve_input`, `paths.is_within` |
| **G12** | 자원 상한이 있고, 초과는 **조용히 버리지 않고 계상**한다(파일 512KB·2,000개·깊이 12·줄 4,096자·총 8MiB·SimHash 쌍 2,000) | `paths.Limits`, `linter.MAX_SIMHASH_PAIRS` |
| **G13** | **ReDoS 방지**: 규칙 팩 로드 시 금지 구성(역참조·중첩 수량자·무제한 반복)을 거부하고, 실행 시 파일당 스캔 예산(`max_scan_ms_per_file`)을 넘으면 **부분 결과를 내지 않고 fail-closed** | `linter.check_pattern_safety`, §13.5 |
| **G14** | **출력 채널 중화**: 미리보기는 고정 순서 새니타이즈(제어문자·bidi·zero-width·백틱·`\|`)를 거치고, export 본문에 제어문자가 남아 있으면 **거부**(`--strip-controls`로만 제거, 감사에 기록) | `text.sanitize_preview`, §13.6 |
| **G15** | Linux·Windows 동일 동작: 스트림 UTF-8 재설정, `newline="\n"`, BOM/CRLF/NFC 정규화, 경로 `normcase` 비교, **8.3 단축명은 `realpath`로 해소**해 같은 트리를 같은 루트로 본다 | `paths.canonical_root`, §14 |
| **G16** | `doctor`(D01~D16)·`selftest`(S01~S12)가 설치·네트워크 없이 자기 상태를 증명한다 | `doctor.py`, `selftest.py` |
| **G17** | 종료 코드·오류 코드는 **한 표**(`errors.ERROR_TABLE`)에서만 나온다. 다른 모듈이 자체 표를 두지 않는다 | `errors.py` |
| **G18** | `status`가 「무엇이 마지막으로 언제 바뀌었나」를 **한 화면**으로 보여 준다: 마지막 스냅샷·린트 증감(새 위반/해소)·마지막 export·드리프트 5상태·체인 상태 | `cli.cmd_status`, §10.3 |

### 0.2 하지 않는 것 (명시적 비범위)

- **업로드하지 않는다.** claude.ai Settings > Skills에 올리는 것, 채널에 붙여넣는 것은 **사람**이다. 로그인 폼·세션 쿠키·브라우저 자동화·`POST` 요청이 **없다**(네트워크 0). 「자동 동기화」라는 이름의 기능은 만들지 않는다.
- **클립보드에 쓰지 않는다.** `--clipboard-text`는 이름과 달리 **표준출력으로 붙여넣기용 순수 본문**을 낸다(머리말·구분선·안내 문장 없이). OS별 클립보드 API(`clip.exe`·`pbcopy`·`xclip`)를 부르지 않는다 — 그것은 `subprocess`이고, 이 저장소의 도구는 라이브러리에 `subprocess`를 두지 않는다.
- **판정기가 아니다.** 「이 스킬을 버려라」라고 말하지 않는다. `plan`은 **올릴 것/합칠 것/뺄 것**을 이유와 함께 표로 보여 주고, 결정은 사람이 한다.
- **LLM이 아니다.** 모델을 호출하지 않고 산문을 이해하지 않는다. 정규식·구조·유사도만 쓴다. 의미 기반 탐지는 포기하고 그 자리를 **린트 미탐 + 사람 검토 + `REPORT.md` 체크리스트**로 남긴다.
- **자동 수정기(autofixer)가 아니다.** 원본 트리에 **쓰기 0건**. 고치는 것은 `--out` 아래(export 파일·`duet-bundle/`·원장 DB)뿐이다.
- **YAML 전체 파서가 아니다.** `duet.yaml`·frontmatter는 **명시한 부분집합**만 읽고, 지원하지 않는 구성은 **조용히 무시하지 않고 오류로 멈춘다**(§5.3).
- **토크나이저가 아니다.** `estimate_tokens`는 **보수적 근사**이고 그렇게 표기한다(§7.6).
- **여러 루트의 비교 도구가 아니다.** **루트 1개 = 원장 1개**다. 다른 루트는 `--db`를 나눈다.
- **규칙 팩 편집기가 아니다.** 팩은 파일이고, 사용자 정의는 `--rules`로 **다른 파일**을 주는 방식만 있다(원본을 고치지 않는다).

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **표면(surface)** | 로컬 규칙 입력의 집합: 루트의 `CLAUDE.md`·`AGENTS.md`, `.claude/skills/*/SKILL.md`, `rules/*.md`, `duet.yaml` |
| **단위(unit)** | 린트·export가 다루는 한 덩어리. `skill`(스킬 하나) · `memory`(메모리 블록) · `channel`(채널 프롬프트 하나) · `ruleblock`(pickle/muse 규칙 덩어리) |
| **단위 키(unit_key)** | 단위의 이름. 스킬명·채널명·`memory-block`·`pickle-rules`·`muse-rules` |
| **신호(signal)** | 규칙 하나의 패턴 하나가 맞은 지점. **판정이 아니다** |
| **후보(finding)** | 신호들을 단위·규칙으로 묶은 결과. 심각도·위치·preview·수정 가이드를 갖는다 |
| **가드(guard)** | 신호를 **억제**하는 조건(부정문·예시·펜스·인라인코드·인용·거부 섹션·승인 섹션·범위 지정·명시 승인) |
| **스냅샷(snapshot)** | 한 번의 파싱 결과를 고정한 것. `snapshot_id = "snp-" + sha256(tree_hash + rulepack_hash)[:16]` |
| **기여 원본(contributing source)** | 그 단위의 텍스트를 만드는 데 들어간 파일들. `sources_hash`가 드리프트의 비교 기준이다 |
| **추적 단위(tracked unit)** | 마지막 export가 원장에 남긴 `(unit_kind, unit_key, target)` + `sources_hash` + `export_sha256` |
| **드리프트(drift)** | 마지막 export 이후 **원본**이 바뀐 것. 산출물이 아니라 **원본 해시**로 판정한다 |
| **묶음(bundle)** | `duet-bundle/` 아래 업로드 순서대로 정리한 파일 집합 + `bundle.json` |
| **린트 게이트(lint gate)** | export/bundle 전에 ERROR(기본)가 있으면 산출물을 만들지 않고 멈추는 것. **우회 플래그는 없다** |
| **정책(policy)** | 임계·예산·가드 어휘의 단일 출처. `data/policy.default.json`, `--set key=value`로 덮는다. `policy_hash`가 원장에 남는다 |
| **억제(suppressed)** | 가드에 걸려 후보가 되지 않은 것. `--show-guards`에서만 보인다 |
| **유예(waiver)** | 사람이 이유·만료를 적어 특정 후보를 게이트에서 빼는 것. `duet.yaml`의 `lint.waivers`에만 존재하고 원장에 스냅샷된다 |

### 0.4 설계 원칙 10개

1. **읽는 쪽의 제약이 계약이다.** Duet·Muse는 로컬을 못 읽고(S12), 무인 실행은 사람이 안 본다(S16). 그래서 **로컬 전제가 남은 산출물은 실패**로 친다(L015).
2. **옮기기 전에 줄인다.** 토큰을 태우는 것은 나중이 아니라 **지금** 싸게 없앨 수 있다 — 부스터·검증 의식·매시간 주기·모호 트리거는 **텍스트에서 지우는 것**이 답이다.
3. **부정문이 우선한다.** 「하지 마」를 「하라」로 읽는 도구는 신뢰를 한 번에 잃는다. 가드는 데이터보다 세다.
4. **정밀도 우선, 재현율은 사람에게.** 명백한 신호만 ERROR로 올리고, 애매하면 WARN/침묵한다. 놓친 것은 `REPORT.md` 체크리스트와 `--show-guards`가 잡는다.
5. **원문을 저장하지 않는다.** 해시 + 120자 미리보기(마스킹 후). 비밀값은 **종류만** 남긴다.
6. **입력은 데이터, 실패는 fail-closed.** 지원하지 않는 YAML·미래 스키마·깨진 체인·깨진 규칙 팩은 조용히 넘기지 않는다.
7. **결정성.** 정렬·id·해시·렌더가 입력만으로 결정된다. 시각은 `--now` 인자로 받고, 리포트 본문에는 `generated_at` 1개만(끌 수 있다).
8. **한 번 읽고, 그 바이트로 판단한다.** 파일을 두 번 읽지 않는다(TOCTOU). 해시·파싱·린트가 **같은 `bytes`**를 본다.
9. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, 네트워크 0, 라이브러리 코드에 `assert`·`eval`·`exec`·`subprocess` 0.
10. **한 파일 = 한 도구, 코드 공유 금지.** 이웃 도구를 import하지 않는다. 계약은 **CLI + 파일 형식**으로만 연결한다(`hobble-audit`의 린트 엔진을 **복사해 오지 않는다** — 규칙·가드가 다르다. 재사용은 **개념**이지 코드가 아니다).

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (버린 대안) |
|---|---|---|
| **D1** | 이름 `duet-skill-sync` / 모듈 `duet_skill_sync` / 오류 접두 `DSS-` / `application_id = 0x44535359`(`'DSSY'`, **1146311513**) / DB 기본 `<root>/.duet-skill-sync/ledger.db` | 저장소 규약(폴더=하이픈, 모듈=언더스코어). 루트 1개 = 원장 1개 |
| **D2** | 명령 8개(`init`·`lint`·`export`·`bundle`·`drift`·`status`·`selftest`·`doctor`) + `--version` | brief가 정한 표면. `plan`은 `bundle --plan`으로 흡수(명령을 늘리지 않는다) |
| **D3** | 규칙은 **데이터**(`data/lint-rules.v1.json`), 엔진은 탐지기 9종 | 규칙 추가에 코드 수정이 필요 없고, 팩 해시로 「어떤 규칙으로 찾았는지」 재현된다 |
| **D4** | 심각도는 **규칙 + 임계 사다리**로 정해진다(`severity_ladder`). 하나의 규칙이 신호에 따라 `error`/`warn`/`info`가 될 수 있다 | 규칙 id를 신호마다 쪼개면 사용자 문서·유예가 폭발한다 |
| **D5** | 출력은 **텍스트가 1급**, JSON은 보조. `--json`은 봉투(`dss-cli/1`) 하나 | 붙여넣기가 목적이다. JSON은 CI·검증용 |
| **D6** | 원장은 **append-only + 뷰**. 드리프트 상태 전이도 `drift_events`에 **행을 더한다**(UPDATE 없음) | `UPDATE` 한 번이면 「언제 바뀌었나」가 사라진다(mem-intake D3과 같은 판단) |
| **D7** | `lint_findings`의 PK는 `(lint_run_id, finding_id)`. 이력은 **뷰**(`v_finding_history`) | 실행별 행은 감사에 필요하고, 이력은 뷰로 공짜다 |
| **D8** | 유예는 **소스에 산다**(`duet.yaml` `lint.waivers` + `<!-- dss-waive ... -->`). 원장은 **적용된 유예의 스냅샷**만 남긴다 | 원장에 유예를 쓰면 코드 없이 게이트를 끄는 두 번째 경로가 생긴다 |
| **D9** | export/bundle의 **린트 게이트 기본값은 `error`**. `--lint-gate off`만 우회이고, 그 사실이 `exports.blocked`·`block_reason`·감사에 남는다 | 「일단 뽑고 보자」를 기본으로 두면 L016(비밀값)이 그대로 나간다 |
| **D10** | **미리보기만 새니타이즈**하고 **본문은 원문 보존**. 본문에 제어문자가 있으면 **거부**(`--strip-controls`로만 제거) | 본문을 조용히 고치면 「붙여넣은 것과 원본이 다르다」는 추적 불가능한 차이가 생긴다 |
| **D11** | `estimate_tokens` = `han_chars + ceil(other_chars/4)` | 토크나이저를 넣으면 의존성·버전 문제. 근사임을 문서·JSON에 표기 |
| **D12** | 정렬 규칙 고정: 스킬=이름 `casefold` 오름차순, 채널=`duet.yaml` 선언 순서, finding=`(severity desc, file, line, rule_id)` | 같은 입력이면 같은 바이트 |
| **D13** | 기본 **스캔 제외**에 `tests/`·`fixtures/`·`evals/`·`examples/`·`duet-bundle/`·`.duet-skill-sync/` | 이 도구 자신과 사용자 픽스처에는 **일부러 넣은 안티패턴**이 있다. 기본 스캔하면 자기 테스트가 자기 게이트를 막는다(hobble-audit D13과 같은 이유) |
| **D14** | 원장 쓰기 연결은 `synchronous=FULL` | 감사 원장의 가치는 내구성. 사라진 커밋은 「없던 일」로 보이고 체인은 그 지점에서 정상이다 |
| **D15** | 종료 코드는 **0/1/2/3** (+`130` SIGINT 관례 예외) | brief 고정. 환경 오류는 `2`(fail-closed)로 접고, `1`은 **판정상 주의**(WARN·drift)에만 쓴다 |
| **D16** | `errors.py`·`models.py`·`paths.py`·`text.py`를 **추가**한다(요구 10모듈 + 4) | 요구 모듈만으로는 예외 표·값 객체·경로 봉인·새니타이즈가 `parser.py`에 뭉쳐 순환이 생긴다. `hobble-audit`·`mem-intake`도 같은 분리를 쓴다. 요구 10모듈의 **역할은 그대로**다 |
| **D17** | `--root`/`--db`/`--rules`/`--now`는 **전역과 서브파서 모두**에서 받되 서브파서 기본값은 `argparse.SUPPRESS` | 서브파서 `None` 기본값이 전역값을 덮는 argparse 고전 함정(`hobble-audit` A20) |
| **D18** | `lint --no-db`·`status --no-db`를 허용한다 | CI에서 원장 없이 린트만 돌리는 정당한 사용. 단 `drift`는 원장이 없으면 정의되지 않으므로 `--no-db`를 받지 않는다 |
| **D19** | 로컬 전제(L015)는 **`--allow-local-only`로 `warn`으로 강등**할 수 있고, 그 사실이 `exports`에 남는다. 강등 기본값은 `error` | 로컬에서만 쓰는 스킬도 존재한다. 그러나 기본이 통과면 S12 위반이 조용히 나간다 |
| **D20** | `bundle`은 **기존 디렉터리를 덮어쓰지 않는다**. `bundle.json`이 있는 우리 산출물 디렉터리만, 그것도 **이전 매니페스트에 있던 파일만** 교체한다(`--force` 포함) | 사람의 파일을 지우는 사고는 되돌릴 수 없다 |
| **D21** | `finding_id = sha256(rule_id ␟ unit_kind ␟ unit_key ␟ snippet_norm)[:16]`. L007처럼 표면 전역인 규칙은 `unit_kind='surface'`·`unit_key='surface'`·`snippet_norm=''` → 앵커 파일이 바뀌어도 id가 그대로다 | 앵커 파일을 단위 키로 쓰면 `CLAUDE.md` 유무로 id가 바뀌어 유예·이력이 끊긴다(부록 E-1) |
| **D22** | 원장 id에 **`run_id`를 넣는다**: `snapshot_id=sha256(tree_hash:rulepack_hash:policy_hash)`, `lint_run_id=…(snapshot:rulepack:policy:started_at:run_id)`, `export_id=…(target:text_sha256:snapshot_id:run_id)`, `bundle_id=…(manifest_sha256:snapshot_id:run_id)` | 같은 입력을 두 번 돌리는 것은 **정상 사용**이다. `run_id` 없이는 PK 충돌로 죽는다(H2). 내용 기반(멱등 재사용)은 `snapshot_id` 하나뿐이고 나머지는 **사건**이다 |
| **D23** | append-only는 **5표 × 2트리거 = 10개**(`audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports` 각각 UPDATE·DELETE) | G8이 5표를 선언하고 DDL은 7개만 만들었다(C2). `lint_findings`를 지울 수 있으면 「이력」이 거짓이 된다 |
| **D24** | `waivers.source` ∈ `duet_yaml`·`inline`만. `decided_by`는 `DSS_ACTOR`(없으면 `local-user`, 64자 절단) | `cli` 출처는 **코드 없이 원장으로 게이트를 끄는 두 번째 경로**다(D8 위반) |
| **D25** | 규칙 팩 정규식의 **교대 한도 32**(문자 클래스 **밖** `\|` 개수). 중첩 수량자·역참조·변수폭 lookbehind·`.*.*`는 그대로 금지 | v1.0의 「교대 12개 초과」는 정본 팩 4신호(L004·L005·L008)를 거부해 **팩 로드가 `DSS-V003`으로 죽었다**(C1). 고정 문자열 교대는 폭주 위험이 아니다 — 실제 방어선은 파일별 시간 예산이다 |
| **D26** | `duet.yaml channels[].rules_text`는 **flow 시퀀스 한 줄**(`rules_text: ["…", "…"]`)만. 블록 스칼라(`\|`)는 계속 `DSS-E005` | 키는 화이트리스트에 있는데 값 문법이 없어 **쓸 수 없는 키**였다(L001-P5 픽스처가 E005로 죽는다) |
| **D27** | `--lint-gate`는 **3값 `off\|error\|warn`**. `warn` = 「WARN 이상 차단」. `info` 값 제거 | 4값은 `warn`이 「WARN만 막는다」로도 읽혀 **게이트를 반대로 오해**하게 만든다(부록 E-6) |
| **D28** | `stale` 기본 30일은 **출발값**이고 `--max-age-days`로만 바꾼다. `now < last_export_at`(시계 역행)이면 `age_days=0`, 상태 `tracked` | 근거 데이터가 없다(부록 E-5). 역행을 음수로 두면 항상 stale이 되어 게이트가 거짓으로 열린다 |
| **D29** | L013 극성: 한 문장에 allow·forbid가 **둘 다** 있으면 `mixed`로 보고 충돌에서 제외(가드 `conditional_allow`, `guards_suppressed` 계상) | 「보내도 돼. 다만 공개 채널은 빼고.」는 **의도된 가드레일**이다. 조건부 허용을 forbid로 읽으면 정상 규칙이 error가 된다(부록 E-3) |
| **D30** | L008 승인 판정 창: ① 같은 문장 ② 앞 문장(합 200자) ③ 제목 경로 ④ frontmatter `requires_approval` ⑤ 승인 절. 읽기 동작 가드는 **동사 앞 12자 + 뒤 8자** 두 창 | 「예약 **내역을 확인한다**」에서 읽기 토큰은 동사 **뒤**에 온다. 앞 12자만 보는 v1.0 가드는 LG008-G2를 통과시키지 못한다(부록 E-2·9) |
| **D31** | 비밀값 finding의 `snippet_hash`는 **원문 해시가 아니다**: `sha256(kind ␟ len ␟ first2 ␟ last2)`. `snippet_hash`에 원문을 넣지 않는다 | 짧은 비밀번호는 해시 사전 대입으로 복원된다(HD18의 「원문 없음」이 형식적으로만 참이 된다) |
| **D32** | 체인 무결성은 **`schema_meta.chain_count`·`chain_head`**와 대조한다. 행 수·마지막 해시가 meta와 다르면 `DSS-D004`. `limit` 초과로 못 본 구간은 `DSS-W012` | 빈 로그·앞쪽 행 삭제는 체인 재계산만으로는 **정상으로 보인다**(T8) |
| **D33** | 전역–서브 **공유 옵션 9개 전부** `default=argparse.SUPPRESS`(`--root --db --rules --now --json --quiet --verbose --no-previews --set`) | v1.0은 4개만 다뤘다. `--json`이 서브 기본값 `False`에 덮이면 CI가 조용히 텍스트를 받는다 |
| **D34** | `main()`은 `args=None`으로 시작하고 `finally`에서 `status='running'` 행을 닫는다 | v1.0 `except` 절이 `args`를 참조하는데 `parse_args` 실패 시 **`UnboundLocalError`**로 원래 오류(코드·메시지)를 잃는다 |

### 0.6 원문·brief와 갈라지는 지점 (모두 의도적)

1. **13규칙 → 18규칙.** brief의 13종을 **DSS-L001~L013**으로 그대로 두고, brief 본문이 추가로 요구한 5종(출력 상한 부재·로컬 전용 전제·비밀값 노출·완료/초안 혼동·채널 간 규칙 중복)을 **L014~L018**로 더했다. 13종을 다른 번호로 옮기지 않았다 — brief의 ID가 계약이다.
2. **「Claude Code 로컬 스킬 그대로 복붙 경고」는 별도 규칙이 아니라 L015의 하위 신호**(`L015-copypaste`)다. 같은 원인(로컬 전제)의 두 얼굴이고, 유예·문서를 한 곳에서 관리하기 위해서다.
3. **`plan` 명령을 만들지 않았다.** `bundle --plan`이 같은 표를 내고, `bundle`은 그 표를 그대로 실행한다(표와 실행이 갈라지지 않게).
4. **「매시간」 판정을 ERROR로 올렸다.** X04·안티패턴 1(시간당 체크인)이 **한도 리셋 사례**를 냈다. 이건 취향이 아니라 사고다.
5. **`--clipboard-text`가 클립보드를 쓰지 않는다.** §0.2 참조. 이름은 brief의 것을 유지하되 동작을 문서·`--help`에 명시한다.
6. **`hobble-audit`의 엔진을 import하지 않는다.** 저장소 규약(폴더=도구, 코드 공유 금지)이 우선이다. 재사용한 것은 **가드 개념·정밀도 우선·finding id 결정성**이다.
7. **`duet.yaml`은 우리 스키마**(`dss-duet/1`)다. Duet 제품의 공식 설정 파일이 **아니다** — 제품에는 그런 파일이 없다(공식 확인 없음). 로컬에서 채널·주기·유예를 적는 우리 파일이다.
8. **`S16`의 YAML 규약은 제안이지 공식 기능이 아니다.** 원문도 그렇게 적었다. 우리는 그 5개 필드를 **frontmatter 주석**으로 내보내고, 제품이 읽는다고 주장하지 않는다.
9. **규모가 초안 추정보다 크다.** 가이드는 PLAN 약 1,200줄·테스트 280~360을 예상했지만, 18규칙 **정본 팩 전문**(부록 A)·**403개 테스트 ID**·픽스처 전문을 계약에 넣어 4,500여 줄이 됐다. 같은 저장소의 `hobble-audit`(4,559줄)·`mem-intake`(5,235줄)와 같은 밀도이고, **줄 수 자체를 목표로 하지 않았다** — 구현자가 추측할 지점(정규식·템플릿·가드 창·ID 형식)을 없애는 것이 목적이다.

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **claude.ai Skills 업로드 형식의 정본을 확인하지 않았다.** `name`·`description` frontmatter + Markdown 본문이라는 **관례**를 따르고, 그 밖의 필드는 `metadata:` 아래에 둔다(제품이 무시해도 본문은 읽힌다).
2. **Duet이 스킬 frontmatter의 임의 키를 읽는지 확인하지 않았다.** 그래서 S16의 5필드는 ① frontmatter `metadata` ② 본문 「산출물/완료 기준」 절 **두 곳**에 쓴다. 한쪽이 무시돼도 다른 쪽이 남는다.
3. **채널 프롬프트의 길이 상한을 모른다.** 우리 기본값(`export_max_chars` 20,000)은 **우리 예산**이지 제품 한도가 아니다.
4. **로컬 스킬 디렉터리 관례(`.claude/skills/<이름>/SKILL.md`)는 Claude Code 기준**이다. 다른 하네스는 `--include`로 보정한다.
5. **한국어 형태소 분석이 없다.** 「재확인」과 「현재 확인」을 어절로 가르지 못하므로 **경계(`\b`)·어미 명시·부정문 창**으로 근사하고, 미탐을 기본값으로 둔다(§6.7 커버/미커버 표).
6. **「중요한」의 의미를 판정하지 않는다.** 모호 트리거(L004)는 「선별 기준 토큰이 없다」만 본다 — 기준의 **품질**은 사람 몫이다.
7. **Windows 정션은 `islink()`로 잡히지 않는다**(3.11 이하). `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`를 직접 보고, 정션 테스트는 **Windows CI에서 실제로 만든다**(SKIP 금지).
8. **8.3 단축명 해소는 `os.path.realpath`에 의존한다.** 3.8+ Windows에서 `GetFinalPathNameByHandle`을 쓰지만, 열 수 없는 경로(권한·잠금)에서는 단축명이 남을 수 있다 → 그 경우 `doctor` D15가 WARN을 낸다.
9. **`sources_hash`는 파일 단위다.** 한 파일 안의 한 문단만 바뀌어도 그 단위는 `changed`가 된다(단위 수준 세분화는 후속).
10. **Duet이 다중행 규칙을 어떻게 받는지 모른다.** 그래서 `rules_text`는 flow 시퀀스(한 줄)만 받고, 블록 스칼라는 여전히 오류다(D26).
11. **`chain_count`·`chain_head`는 같은 DB를 만지는 다른 도구가 있으면 어긋난다.** 그 경우 `DSS-D004`가 나고 `status`가 두 값을 보여 준다 — 자동 복구하지 않는다.
12. **`L007`의 `unit_key='surface'`는 새 값이다.** v1.0 원장에 `'root'`로 들어간 행이 있으면 `doctor` D05가 스키마 불일치로 FAIL한다(스키마 v1 안에서 고친 것이므로 `init --db` 새 원장이 답이다).

### 0.8 brief 8항목 대응표

| brief 항목 | 이 문서 위치 |
|---|---|
| 1. 개요·설계 원칙(표준 라이브러리·교차 플랫폼·fail-closed·WAL·비밀값) | 헤더, §0.1, §0.4, §13, §14 |
| 2. 모듈·디렉터리 구조 | §1(전문), §1.2(`pyproject.toml`), §1.3(런처 2종), §3(시그니처) |
| 3. 데이터 모델 & SQLite DDL | §3, §4.1(전문 SQL), §4.2(식별·버전), §4.4(함수) |
| 4. 린트 규칙 13종+ 상세 | §6.1~6.25, **부록 A**(정본 팩 JSON 전문) |
| 5. export/bundle/drift 명세 | §5(파싱), §7(대상 4종 템플릿), §8(bundle), §9(drift) |
| 6. 함수 시그니처·CLI·JSON·종료 코드 | §3, §10, §11 |
| 7. 보안·경계·자원 제한 | §13(위협 T1~T10) |
| 8. 테스트 명세(250+) | §15(**403**), §15.1·§15.3(픽스처 규약) |

---

## 1. 저장소 구조

```
duet-skill-sync/
├── README.md                           # 사용법 + 한계(§18.1 그대로)
├── pyproject.toml
├── .gitignore                          # .duet-skill-sync/, duet-bundle/, reports/
├── bin/
│   ├── duet-skill-sync                 # POSIX 런처
│   └── duet-skill-sync.cmd             # Windows 런처 (-X utf8, py -3 폴백)
├── docs/
│   ├── PLAN.md                         # 이 문서
│   ├── ARCHITECTURE.md                 # 파이프라인·드리프트 상태기계·ER 한 장
│   └── RUNBOOK.md                      # "린트가 막았다 / 드리프트가 났다" 절차
├── duet_skill_sync/
│   ├── __init__.py                     # __version__, 공개 API 재수출
│   ├── __main__.py                     # python -m duet_skill_sync
│   ├── errors.py                       # 예외 계층·오류 코드·종료 코드(단일 표)
│   ├── models.py                       # dataclass·Enum (패키지 내부 import 0)
│   ├── text.py                         # 해시·정규화·새니타이즈·토큰 근사·원자적 쓰기
│   ├── paths.py                        # 봉인·열거·텍스트 읽기·8.3/정션·Limits
│   ├── parser.py                       # 표면 파싱(frontmatter·duet.yaml 부분집합·문장 분리)
│   ├── linter.py                       # 규칙 팩 로드·탐지기 9종·가드·finding id
│   ├── exporter.py                     # 대상 4종 렌더·예산·리다크션·결정성
│   ├── bundler.py                      # plan/build/verify·매니페스트·원자적 디렉터리
│   ├── drift.py                        # 기여 원본 해시·상태기계·기록
│   ├── ledger.py                       # SQLite WAL·DDL·append-only·체인·조회
│   ├── doctor.py                       # D01~D16
│   ├── selftest.py                     # S01~S12
│   ├── cli.py                          # argparse·8명령+version·오류→종료코드
│   └── data/
│       ├── lint-rules.v1.json          # 린트 규칙 정본 팩(부록 A)
│       ├── policy.default.json         # 임계·예산·가드 어휘 기본값
│       └── negations.ko-en.txt         # 부정문 어휘(가드·테스트 공용)
├── tests/
│   ├── __init__.py
│   ├── support.py                      # run_cli()·temp_root()·픽스처 작성기
│   ├── test_rulepack.py
│   ├── test_lint_rules.py              # 18규칙 양성 90
│   ├── test_lint_guards.py             # 가드 54
│   ├── test_linter.py
│   ├── test_parser.py
│   ├── test_paths.py
│   ├── test_text.py
│   ├── test_exporter.py
│   ├── test_bundler.py
│   ├── test_drift.py
│   ├── test_ledger.py
│   ├── test_cli.py
│   ├── test_portability.py
│   ├── test_hardening.py
│   ├── test_doctor_selftest.py
│   └── fixtures/
│       ├── good/                       # 가드·완비 하네스 → finding 0
│       ├── bad/                        # 18규칙 양성
│       ├── yaml/                       # 지원/미지원 duet.yaml
│       └── runtimes/                   # CRLF·BOM·cp949·긴 줄 생성기(테스트가 만든다)
└── reports/                            # 로컬 산출물(커밋 안 함)
```

**규모 목표**: 소스 2,300~2,900줄, 테스트 2,200~2,700줄, 테스트 **403개**(§15.1).

### 1.1 모듈 의존 방향 (역참조 금지)

```
cli ─► selftest ─► (doctor, exporter, bundler, drift, ledger, linter, parser, errors)
 │        └──────► doctor ──► (ledger, linter, parser, paths, text, models)
 ├─► lint ───────► linter ──► (parser, text, models, errors)
 ├─► export ─────► exporter ─► (text, models, errors)      # bundler를 부르지 않는다
 ├─► bundle ─────► bundler ──► (exporter, ledger, text, models, errors)
 ├─► drift ──────► drift ────► (text, models, errors)      # exporter·parser 없음
 ├─► status ──────► ledger
 └─► init ───────► ledger ──► (paths, text, models, errors)

parser ─► (paths, text, models, errors)
paths  ─► (text, models, errors)
text   ─► (models, errors)
models ─► (표준 라이브러리만)
errors ─► (표준 라이브러리만)
```

- **v1.1 정정**: v1.0의 그래프는 `selftest ─► doctor`만 그렸지만, S04~S08이 export·bundle·drift를 직접 돌린다(§12.2). **selftest는 8개 모듈을 본다** — 이것이 selftest가 「자기 증명」인 이유다.
- `drift.py`는 `parser`도 `exporter`도 import하지 않는다. `Surface`는 호출자(CLI)가 만들어 넘긴다.

- `models.py`는 **패키지 내부 모듈을 import하지 않는다**. `errors.py`도 내부 import 0(코드 문자열·종료 코드만 갖는다).
- **파일을 쓰는 곳**: `ledger.py`(DB), `exporter.py`(`--out`), `bundler.py`(묶음 디렉터리), `text.atomic_write_*`. `parser.py`·`linter.py`·`drift.py`는 **쓰기 API를 갖지 않는다**.
- `sys.argv`·`sys.stdin`·`sys.stdout`을 만지는 곳은 `cli.py`뿐. `print`도 `cli.py`뿐(다른 모듈은 문자열을 **반환**한다).
- `drift.py`는 `exporter`를 import하지 **않는다**(해시만 필요하다). 이 금지는 테스트로 강제한다(`test_drift.py::DR18`).
- 종료 코드 표는 `errors.py` 단일 소스. `cli.py`는 `errors.exit_for()`만 쓴다.

### 1.2 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "duet-skill-sync"
version = "0.1.0"
description = "Local rules to Duet-ready skill packages and paste text: lint 18 token-waste patterns, export 4 targets, hash-tracked drift (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "claude", "duet", "skills", "lint", "drift", "sqlite", "stdlib"]

[project.scripts]
duet-skill-sync = "duet_skill_sync.cli:main"

[tool.setuptools]
packages = ["duet_skill_sync"]

[tool.setuptools.package-data]
duet_skill_sync = [
  "data/lint-rules.v1.json",
  "data/policy.default.json",
  "data/negations.ko-en.txt",
]
```

### 1.3 런처 두 개 (정확한 내용)

`bin/duet-skill-sync` (POSIX — 체크아웃·설치본 모두):

```sh
#!/bin/sh
# POSIX launcher.  Works from a checkout as well as from an installed package.
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if ! python3 -c "import duet_skill_sync" >/dev/null 2>&1; then
  PYTHONPATH="$here/..${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi
exec python3 -m duet_skill_sync "$@"
```

`bin/duet-skill-sync.cmd` (Windows — `docs/WINDOWS.md`의 4런처와 **같은 모양**):

```bat
@echo off
rem Windows launcher: prefer the py launcher, fall back to python.
rem Set PYTHONPATH like the POSIX launcher so a bare checkout works too.
setlocal
set "ROOT=%~dp0.."
if defined PYTHONPATH (
  set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
) else (
  set "PYTHONPATH=%ROOT%"
)
rem Interpreter is chosen first, then the module runs once outside any
rem parenthesised block: %* inside "if (...)" breaks on args containing ) or &.
set "PY=python"
where py >nul 2>nul
if %ERRORLEVEL%==0 set "PY=py -3 -X utf8"
%PY% -m duet_skill_sync %*
exit /b %ERRORLEVEL%
```

- `.cmd`는 `where py`로 인터프리터를 **먼저 고르고**, `%PY% ... %*`를 **괄호 블록 밖에서 한 번만** 부른다(인자에 `)`·`&`가 있을 때 cmd 파서가 문장을 끊는 사고 방지 — `docs/WINDOWS.md`의 `py-codegraph` 사례).
- `.cmd`는 **CRLF**, 나머지는 **LF**다(`.gitattributes`: `* text=auto eol=lf`, `*.cmd text eol=crlf`). 루트 `.gitattributes`가 이미 그렇게 잡혀 있으므로 도구 폴더에 별도 파일을 만들지 않는다.

### 1.4 `.gitignore` (도구 폴더)

```
.duet-skill-sync/
duet-bundle/
reports/
__pycache__/
*.pyc
```

### 1.5 `__init__.py` — 공개 API

```python
__version__ = "0.1.0"
SCHEMA_CLI = "dss-cli/1"

from .errors import DssError                     # noqa: E402
from .parser import parse_surface                # noqa: E402
from .linter import load_rulepack, lint_surface  # noqa: E402
from .exporter import export                     # noqa: E402
from .bundler import build_bundle, verify_bundle # noqa: E402
from .drift import evaluate_drift                # noqa: E402
from .ledger import open_ledger, initialize      # noqa: E402

__all__ = ["__version__", "SCHEMA_CLI", "DssError", "parse_surface", "load_rulepack",
           "lint_surface", "export", "build_bundle", "verify_bundle",
           "evaluate_drift", "open_ledger", "initialize"]
```

> `selftest`·`doctor`는 공개 API에 넣지 않는다(진입점은 CLI). 라이브러리 사용자는 `parse_surface` → `lint_surface` → `export` 3단만 쓰면 된다.

### 1.6 README 목차 (정확히 이 순서)

1. 한 줄 소개 + **하지 않는 것**(업로드·로그인·네트워크 없음)
2. 설치 없이 쓰기(`python -m duet_skill_sync --help`)
3. 5분 사용: `init` → `lint` → `export --target claude-ai` → (사람이 붙여넣기) → `drift`
4. `duet.yaml` 작성법(지원 부분집합·미지원 구성)
5. 린트 18규칙 표(id·심각도·한 줄·고치는 법)
6. 대상 4종이 각각 무엇을 내는가(붙여넣을 곳)
7. 유예(waiver) 쓰는 법과 **쓰면 안 되는 경우**
8. 원장·드리프트·`status` 읽는 법
9. Windows에서(런처·CRLF·cp949·8.3)
10. 한계(§18.1 그대로)

### 1.7 이웃 도구와의 경계

| 도구 | 관계 | 접점(파일/CLI만) |
|---|---|---|
| `hobble-audit` | **상보** — 그쪽은 「하네스가 비싼가」, 이쪽은 「옮긴 산출물이 실행 가능한가」 | 없음(코드 공유 없음). 같은 가드 개념을 쓰되 규칙·어휘가 다르다 |
| `mem-intake` | **상보** — 메모리 블록을 `mem-intake`에 넣기 전에 이 도구의 L010(메모리에 주기)이 먼저 거른다 | `memory-block.md`(텍스트 파일)만 |
| `prefix-guard` | **상보** — 스킬 본문의 정규 렌더·지문이 필요하면 그쪽이 본다 | 없음 |
| `output-guard` | **상보** — `bundle.json` 스키마 검증이 필요하면 그쪽에 스키마를 넘긴다 | `bundle.json`(파일)만 |
| `merge-gate` | **상보** — 문서 PR에 이 도구의 `lint.json`을 증거로 붙인다 | `lint.json`(파일)만 |
| `control-room` | **무관** | 없음. 이 도구는 `control-room` 코드를 읽지도 쓰지도 않는다 |

---

## 2. 파이프라인과 상태

### 2.1 전체 파이프라인

```
[입력 트리]
  CLAUDE.md / AGENTS.md
  .claude/skills/*/SKILL.md
  rules/*.md
  duet.yaml
      │
      ▼  parser.parse_surface(root, limits)
  Surface ── sources(+sha256) · skills · rules · channels · memory_config · skipped[]
      │
      ├─► linter.lint_surface(surface, pack, policy, now)          ──► LintResult
      │        └─ findings · summary · rulepack_hash
      │
      ├─► exporter.export(surface, target, options, lint)          ──► ExportResult(텍스트)
      │        └─ units · text_sha256 · redactions · blocked
      │        └─ ledger.record_export(export_units.sources_hash)   ← 드리프트의 기준
      │
      ├─► bundler.build(surface, out, plan, lint)                  ──► BundleResult(파일들)
      │        └─ bundle.json(파일별 sha256·원본 경로·cadence·승인 클래스)
      │
      └─► drift.evaluate(surface, ledger.tracked_units)            ──► DriftResult(5상태)
               └─ drift_events(append)                              ← "언제 바뀌었나"
```

**한 번의 `lint` 안에서 일어나는 순서(고정)**:
1. `parse_surface` — 파일 열거·읽기·디코드·파싱. 실패는 `DSS-E0xx`(3) 또는 스킵 계상.
2. `load_rulepack` — 팩 로드·스키마 검증·ReDoS 검사·해시. 실패는 `DSS-V001/V002`(2).
3. 단위 구성 — `skill`·`memory`·`channel`·`ruleblock` 4종으로 텍스트를 자른다.
4. 규칙 적용 — 규칙별 `units`에 맞는 단위에 탐지기 실행 → 신호.
5. 가드 적용 — 신호마다 가드 검사(억제 수 계상).
6. finding 묶기 — `(rule_id, unit_key)`로 묶고 `occurrences` 합산, 심각도는 사다리 최댓값.
7. 표면 규칙 — L007·L012·L013·L018처럼 여러 단위를 봐야 하는 규칙.
8. 유예 적용 — `duet.yaml lint.waivers` + `dss-waive` 주석. 만료된 유예는 **무시하고** `DSS-W005` 경고.
9. 요약·정렬 — `(severity desc, file asc, line asc, rule_id asc)`.

### 2.2 실행(run) 수명

| 단계 | 원장 | 실패 시 |
|---|---|---|
| `init` | `runs`(init) + `schema_meta` + `audit_events.init` | `DSS-L0xx`(2) |
| `lint` | `runs` + `snapshots` + `sources` + `snapshot_sources` + `lint_runs` + `lint_findings` + `waivers` + `audit_events.lint` | 파싱 실패는 run을 `failed`로 닫고 `3` |
| `export` | 위 + `exports` + `export_units` + `audit_events.export` | 게이트 차단은 `exports.blocked=1` + `2` |
| `bundle` | 위 + `bundles` + `export_artifacts` + `audit_events.bundle` | 쓰기 실패는 `DSS-E0xx`(3), 게이트는 `2` |
| `drift` | `runs` + `drift_events` + `audit_events.drift` | 원장 없으면 `2` |
| `status` | **읽기 전용**(`runs`를 쓰지 않는다) | 체인 손상은 `2` |
| `doctor`/`selftest` | 쓰지 않는다(임시 디렉터리) | FAIL은 `2` |

- 모든 쓰기 명령은 `runs`에 **시작 행**을 먼저 넣고(`status='running'`), 끝에 `ok|warn|blocked|failed`로 닫는다. 예외로 죽어도 `finally`에서 `failed`로 닫는다(가능할 때만).
- `KeyboardInterrupt` → `status='interrupted'`, exit `130`.

### 2.3 드리프트 상태 기계

```
                 (export 기록)
                        │
                        ▼
   ┌──────────────► tracked ────────────┐
   │                 │  │               │  now - last_export_at > max_age_days
   │   (재export)     │  │ 원본 해시 다름 │               │
   │                 │  ▼               ▼               │
   │                 │ changed          stale ──────────┘(재export)
   │                 │  │
   │                 │  │ 현재 설정이 그 단위를 더 이상 만들지 않음
   │                 │  ▼
   └──────────────── orphaned
                        ▲
   (export 기록 없음)     │
     untracked ──────────┘(나중에 export되면 tracked)
```

| 상태 | 정의 | exit 1 여부 |
|---|---|---|
| `tracked` | 원본 `sources_hash` == 마지막 export의 `sources_hash` | 아니오 |
| `changed` | 다름 | **예**(기본) |
| `stale` | 같지만 `now - last_export_at > drift.max_age_days`(기본 30일) | `--fail-on stale`일 때만 |
| `orphaned` | 원장이 추적하는데 현재 설정이 그 단위를 만들지 않음(스킬/채널 삭제) | `--fail-on orphaned`일 때만 |
| `untracked` | 지금 만들어지는데 export 기록이 없음 | 아니오(`DSS-W004`) |

- **상태는 원본만 본다.** 산출물(붙여넣은 텍스트)이 바뀌었는지는 알 수 없다 — 제품 안은 우리가 볼 수 없다. 그래서 `changed`의 뜻은 「**다시 뽑아서 붙여넣어야 한다**」이다.
- **`stale`은 「오래된 export」**이지 「틀린 export」가 아니다. 만료 판정을 위해 export 시각을 원장에 남긴다.

### 2.4 실패 시 동작 (fail-closed 표)

| 상황 | 동작 | 코드 |
|---|---|---|
| `--root` 없음/디렉터리 아님 | 즉시 중단, 힌트 | `DSS-E001`(3) |
| 인식된 소스 0개 | 중단(빈 루트는 오타일 확률이 높다) | `DSS-E012`(3) |
| `duet.yaml` 미지원 구성(앵커·`\|`·탭 들여쓰기) | 중단, 줄 번호 | `DSS-E005`(3) |
| `duet.yaml` 미지 키 | 중단(오타가 조용히 무시되면 채널이 사라진다) | `DSS-E006`(3) |
| SKILL.md frontmatter 미지원 구성 | 중단 | `DSS-E007`(3) |
| 스킬 이름 중복 | 중단 | `DSS-E014`(3) |
| 규칙 팩 스키마 오류 | 중단 | `DSS-V001`(2) |
| 규칙 팩 ReDoS 금지 구성 | 중단 | `DSS-V003`(2) |
| 파일 스캔 시간 예산 초과 | 중단(부분 결과 없음) | `DSS-P005`(2) |
| 원장 없음(쓰기 명령) | 중단, `init` 힌트 | `DSS-D001`(2) |
| 원장 `user_version` 미래 | 중단(fail-closed) | `DSS-D002`(2) |
| 원장이 우리 것 아님 | 중단 | `DSS-D003`(2) |
| 감사 체인 손상 | 중단 | `DSS-D004`(2) |
| `--db`가 링크/정션 | 중단(교체 공격·의도 밖 쓰기) | `DSS-E008`(3) |
| export 본문에 제어문자 | 중단(`--strip-controls`만 허용) | `DSS-P004`(2) |
| 메모리 블록이 줄/문자 예산 초과 | 중단 | `DSS-P002`(2) |
| 린트 게이트 차단 | 산출물 쓰지 않고 중단 | `DSS-P001`(2) |
| 묶음 디렉터리에 우리 매니페스트 없음 | 중단(`--force`도 사람 파일은 안 지운다) | `DSS-P006`(2) |

---

## 3. 데이터 모델과 함수 시그니처 (`models.py`·`text.py`·`paths.py`·`parser.py`)

### 3.1 상수·Enum (정확한 코드)

```python
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

# ── 식별 ──────────────────────────────────────────────────────────────
TOOL_NAME = "duet-skill-sync"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x44535359          # 'DSSY' = 1146311513
CHAIN_VERSION = "dss-chain/1"
GENESIS = "0" * 64

SCHEMA_CLI = "dss-cli/1"
SCHEMA_LINT = "dss-lint/1"
SCHEMA_EXPORT = "dss-export/1"
SCHEMA_BUNDLE = "dss-bundle/1"
SCHEMA_STATUS = "dss-status/1"
SCHEMA_RULEPACK = "dss-rulepack/1"
SCHEMA_POLICY = "dss-policy/1"
SCHEMA_DUET_YAML = "dss-duet/1"
SCHEMA_DRIFT = "dss-drift/1"      # v1.1: §9.5가 쓰는데 상수가 없었다
SCHEMA_INIT = "dss-init/1"        # v1.1
SCHEMA_DOCTOR = "dss-doctor/1"    # v1.1
SCHEMA_SELFTEST = "dss-selftest/1"  # v1.1

# 아래 네 개의 **유일한 정의처는 models.py**다. ledger.py는 from .models import로 가져다 쓴다
# (v1.0은 ledger.py에 SCHEMA_VERSION·APPLICATION_ID를 다시 정의해 두 곳이 갈라질 수 있었다).
TOOL_VERSION = "0.1.0"

DB_DIRNAME = ".duet-skill-sync"
DB_FILENAME = "ledger.db"
BUNDLE_DIRNAME = "duet-bundle"
BUNDLE_MARKER = "bundle.json"


class _StrEnum(str, Enum):
    """JSON·비교·정렬에서 항상 'value'로 보이게 한다.

    A04(같은 저장소 hobble-audit의 실제 결함): `class X(str, Enum)`의 기본
    `__str__`은 'X.WARN'을 돌려줘 종료 코드 표 조회가 KeyError로 죽는다.
    """
    __str__ = str.__str__


class Severity(_StrEnum):
    ERROR = "error"
    WARN = "warn"
    INFO = "info"


class Target(_StrEnum):
    CLAUDE_AI = "claude-ai"
    DUET_CHANNEL = "duet-channel"
    PICKLE = "pickle"
    MUSE = "muse"


class SourceKind(_StrEnum):
    CLAUDE_MD = "claude_md"
    AGENTS_MD = "agents_md"
    SKILL = "skill"
    RULE = "rule"
    DUET_YAML = "duet_yaml"


class UnitKind(_StrEnum):
    SKILL = "skill"
    MEMORY = "memory"
    CHANNEL = "channel"
    RULEBLOCK = "ruleblock"
    SURFACE = "surface"        # v1.1: 표면 전역 규칙(L007)의 단위. DDL·JSON에 나가는 값


class GateMode(_StrEnum):
    """--lint-gate 3값(D27). `warn`은 「WARN 이상 차단」이다."""
    OFF = "off"
    ERROR = "error"
    WARN = "warn"


class DriftState(_StrEnum):
    TRACKED = "tracked"
    CHANGED = "changed"
    STALE = "stale"
    ORPHANED = "orphaned"
    UNTRACKED = "untracked"


class ExportFormat(_StrEnum):
    TEXT = "text"
    MD = "md"
    JSON = "json"


class SkipReason(_StrEnum):
    SIZE = "size"
    COUNT = "count"
    DEPTH = "depth"
    LINE_TOO_LONG = "line_too_long"
    BINARY = "binary"
    ENCODING = "encoding"
    SYMLINK_OUT = "symlink_out"
    REPARSE = "reparse"
    UNREADABLE = "unreadable"
    LONG_PATH = "long_path"
    DUPLICATE_NAME = "duplicate_name"


UNIT_RANK = {UnitKind.SKILL: 0, UnitKind.MEMORY: 1, UnitKind.CHANNEL: 2,
            UnitKind.RULEBLOCK: 3, UnitKind.SURFACE: 4}
SEVERITY_RANK = {Severity.INFO: 1, Severity.WARN: 2, Severity.ERROR: 3}
GATE_RANK = {GateMode.OFF: 0, GateMode.ERROR: 3, GateMode.WARN: 2}   # 차단 심각도
```

> `SkipReason`의 값은 JSON·DDL에 그대로 나가는 계약 문자열이다. 같은 문자열을 두 곳에서 만들지 않도록 이 Enum만 쓴다.

### 3.2 값 객체 (`models.py`)

모든 dataclass는 `frozen=True`다. 매핑 필드는 `Mapping`(읽기 전용으로 쓰고, 생성 시 `dict()` 복사)이다.

```python
@dataclass(frozen=True)
class Limits:
    max_file_bytes: int = 512 * 1024
    max_files: int = 2000
    max_depth: int = 12
    max_line_chars: int = 4096
    max_total_bytes: int = 8 * 1024 * 1024
    max_skills: int = 200
    max_rule_files: int = 100
    max_sections: int = 2000
    allow_cp949: bool = False
    include_tests: bool = False


@dataclass(frozen=True)
class Skip:
    rel_path: str
    reason: SkipReason
    detail: str = ""


@dataclass(frozen=True)
class TextDoc:
    rel_path: str          # POSIX 표기, 루트 기준
    data: bytes            # 읽은 원문 바이트(그대로)
    text: str              # 디코드 + BOM/CRLF/NFC 정규화
    sha256: str            # 원문 바이트의 sha256 (정규화 전!)
    norm_sha256: str       # 정규화 텍스트 UTF-8의 sha256
    encoding: str          # 'utf-8' | 'utf-8-sig' | 'cp949'
    had_bom: bool
    eol: str               # 'lf' | 'crlf' | 'mixed'
    bytes_len: int
    lines: tuple[str, ...] # '\n' 기준 분할, 개행 없음


@dataclass(frozen=True)
class Fence:
    start_line: int        # 여는 줄(1-based)
    end_line: int          # 닫는 줄, 닫히지 않으면 len(lines)


@dataclass(frozen=True)
class Section:
    level: int             # 1~6
    title: str
    line: int              # 제목 줄
    end_line: int          # 다음 동급/상위 제목 전 줄
    parent: str | None


@dataclass(frozen=True)
class Sentence:
    line: int              # 1-based 시작 줄
    col_start: int         # 1-based
    col_end: int           # exclusive
    text: str              # 원문(줄바꿈 없음)


@dataclass(frozen=True)
class ParsedDoc:
    doc: TextDoc
    sections: tuple[Section, ...]
    fences: tuple[Fence, ...]
    inline_spans: tuple[tuple[int, int, int], ...]  # (line, start_col, end_col)
    sentences: tuple[Sentence, ...]


@dataclass(frozen=True)
class SkillDoc:
    name: str
    description: str
    frontmatter: Mapping[str, Any]
    doc: TextDoc
    parsed: ParsedDoc
    body_start_line: int   # frontmatter 다음 줄(1-based)
    dir_name: str          # .claude/skills/<dir_name>


@dataclass(frozen=True)
class RuleDoc:
    rel_path: str
    title: str
    kind: str              # 'refusal' | 'approval' | 'general'
    parsed: ParsedDoc


@dataclass(frozen=True)
class Channel:
    name: str
    purpose: str
    sources: tuple[str, ...]
    cadence: str | None
    output: str | None
    skills: tuple[str, ...]
    refusal: tuple[str, ...]
    approvals: tuple[str, ...]
    overrides: tuple[str, ...]
    raw_rules: tuple[str, ...] = ()   # duet.yaml의 channels[].rules_text(선택)


@dataclass(frozen=True)
class MemoryConfig:
    max_lines: int = 12
    max_chars: int = 1200
    sections: tuple[str, ...] = ("refusals", "reporting", "evidence")


@dataclass(frozen=True)
class DuetConfig:
    version: int
    memory: MemoryConfig
    channels: tuple[Channel, ...]
    waivers: tuple["Waiver", ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Waiver:
    rule_id: str
    file_path: str
    reason: str
    expires_at: int | None    # epoch sec, None이면 무기한
    waiver_id: str            # 'wv-' + sha256(rule|file|reason|expires)[:16]
    source: str = "duet_yaml"  # 'duet_yaml' | 'inline' — 'cli'는 없다(D24)
    decided_by: str = "local-user"  # DSS_ACTOR(64자 절단) — DDL NOT NULL 대응


@dataclass(frozen=True)
class Surface:
    root: Path
    root_id: str              # sha256(normcase(canonical root))[:16]
    sources: tuple[TextDoc, ...]
    skills: tuple[SkillDoc, ...]
    rules: tuple[RuleDoc, ...]
    channels: tuple[Channel, ...]
    memory_config: MemoryConfig
    main_files: tuple[TextDoc, ...]       # CLAUDE.md / AGENTS.md
    tree_hash: str
    skipped: tuple[Skip, ...]
    partial: bool                          # 스킵이 하나라도 있으면 True
    duet: DuetConfig | None
    policy: "Policy"

    # 접근자(저장 필드가 아니라 계산 — 같은 Surface면 항상 같은 결과)
    def skill(self, name: str) -> SkillDoc
    def channel(self, name: str) -> Channel
    def doc(self, rel_path: str) -> TextDoc
    @property
    def memory_docs(self) -> tuple[TextDoc, ...]
    @property
    def ruleblock_docs(self) -> tuple[TextDoc, ...]
    @property
    def duet_doc(self) -> TextDoc | None


@dataclass(frozen=True)
class Signal:
    rule_id: str
    signal_id: str            # 팩의 signals[].id
    severity: Severity
    unit_kind: UnitKind
    unit_key: str
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    matched: str              # 원문 매치(저장 금지, preview만 저장)


@dataclass(frozen=True)
class GuardHit:
    """억제되거나 강등된 신호 1건의 가드 기록. --show-guards의 원천."""
    signal_id: str
    guard_id: str
    effect: str               # 'suppress' | 'downgrade:info' | 'downgrade:warn'
    file_path: str
    line: int


@dataclass(frozen=True)
class Finding:
    finding_id: str
    rule_id: str
    severity: Severity
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    unit_kind: UnitKind
    unit_key: str
    signal_ids: tuple[str, ...]
    snippet_hash: str
    preview: str              # 새니타이즈 + 마스킹 + ≤120자
    occurrences: int
    fix: str
    waived: bool = False
    waiver_id: str | None = None


@dataclass(frozen=True)
class LintSummary:
    errors: int
    warnings: int
    infos: int
    waived: int
    guards_suppressed: int
    files: int
    bytes: int
    units: int
    partial: bool
    skipped: tuple[Skip, ...]
    pairs_skipped: int = 0    # v1.1: §6.25 JSON이 이미 내보내고 있었다


@dataclass(frozen=True)
class LintResult:
    snapshot_id: str
    root_id: str              # v1.1: dss-lint/1 JSON이 내보낸다
    findings: tuple[Finding, ...]
    summary: LintSummary
    rulepack_hash: str
    policy_hash: str
    guards: tuple[GuardHit, ...]   # v1.1: --show-guards는 이걸로만 만들 수 있다
    partial: bool
    exit_code: int


@dataclass(frozen=True)
class ExportUnit:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None      # 단일 파일 단위면 채운다(스킬)
    sources_hash: str                # 기여 원본 집합 해시(§9.1)
    text: str
    chars: int
    lines: int
    sha256: str                      # 정규화 텍스트의 sha256


@dataclass(frozen=True)
class ExportOptions:
    target: Target
    fmt: ExportFormat = ExportFormat.TEXT
    channel: str | None = None
    skills: tuple[str, ...] | None = None
    lint_gate: GateMode = GateMode.ERROR   # 'off' | 'error' | 'warn' (D27)
    max_chars: int | None = None
    strip_controls: bool = False
    allow_local_only: bool = False
    redact_secrets: bool = True
    include_text_in_json: bool = False
    no_timestamp: bool = False             # v1.1: §7.8·§8.4가 전제하는 값


@dataclass(frozen=True)
class ExportResult:
    target: Target
    units: tuple[ExportUnit, ...]
    text: str
    text_sha256: str
    chars: int
    lines: int
    redactions: int
    controls_removed: int    # v1.1: §10.3 data 키·exports 컬럼과 맞춤
    blocked: bool
    block_reason: str | None
    lint: LintResult
    export_id: str


@dataclass(frozen=True)
class BundleEntry:
    name: str
    rel_path: str            # 묶음 안 경로 'skills/<이름>/SKILL.md'
    kind: str                # 'skill' | 'memory-block' | 'channel' | 'manifest' | 'report' | 'lint'
    source_rel_path: str | None
    sha256: str
    bytes: int
    lines: int


@dataclass(frozen=True)
class BundlePlan:
    keep: tuple[tuple[str, str], ...]      # (skill name, 이유)
    merge: tuple[tuple[str, str, str], ...] # (name, into, 이유)
    drop: tuple[tuple[str, str], ...]      # (name, 이유)
    units: tuple[ExportUnit, ...]          # keep을 export한 결과


@dataclass(frozen=True)
class BundleResult:
    bundle_id: str
    out_dir: Path
    manifest_path: Path
    manifest_sha256: str
    files: tuple[BundleEntry, ...]
    skills: int
    dropped: int
    total_bytes: int         # v1.1: bundles.total_bytes가 NOT NULL이다
    blocked: bool
    block_reason: str | None


@dataclass(frozen=True)
class UnitHash:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None
    sources_hash: str
    export_sha256: str
    chars: int
    lines: int


@dataclass(frozen=True)
class TrackedUnit:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    source_rel_path: str | None
    sources_hash: str
    export_sha256: str
    last_export_at: int
    export_id: str


@dataclass(frozen=True)
class DriftEntry:
    unit_kind: UnitKind
    unit_key: str
    target: Target
    state: DriftState
    source_rel_path: str | None
    tracked_sha256: str | None
    current_sha256: str | None
    tracked_export_sha256: str | None
    last_export_at: int | None
    age_days: int | None
    export_id: str | None = None   # v1.1: drift_events.export_id FK 대응
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DriftResult:
    entries: tuple[DriftEntry, ...]
    counts: Mapping[str, int]
    exit_code: int
    checked_at: int


@dataclass(frozen=True)
class Policy:
    raw: Mapping[str, Any]
    sha256: str
    # 편의 접근자(모두 raw에서 읽는다)
    def get(self, dotted: str, default: Any = None) -> Any: ...
    def fail_on(self) -> Severity: ...
    def limits(self) -> Limits: ...
```

### 3.3 `text.py` — 해시·정규화·새니타이즈 (전 함수)

```python
def sha256_hex(data: bytes | str) -> str
def normalize_text(raw: str) -> str
    """① BOM 제거 ② CRLF/CR → LF ③ NFC ④ 줄 끝 공백 제거
       ⑤ 연속 빈 줄 3개 이상 → 2개 ⑥ 앞뒤 빈 줄 제거 ⑦ 끝에 '\n' 1개."""
def detect_eol(raw: str) -> str            # 'lf' | 'crlf' | 'mixed'
def decode_bytes(data: bytes, *, allow_cp949: bool = False) -> tuple[str, str, bool]
    """UTF-8(BOM 포함) → (text, 'utf-8'|'utf-8-sig', had_bom).
       실패 시 cp949는 allow일 때만('cp949'). 아니면 InputError DSS-E003."""
def strip_controls(text: str, *, keep_newline: bool = True) -> tuple[str, int]
    """C0(탭·개행 제외)→'\\uXXXX' 리터럴, C1·bidi·zero-width 동일. 제거 수 반환."""
def sanitize_preview(text: str, *, max_chars: int = 120) -> str
    """순서 고정: NFC → 개행·탭→공백 → strip_controls → 백틱→'′' →
       '|'→'\\|' → 공백 2개 이상→1개 → max_chars-1 절단 + '…'."""
def redact_secrets(text: str, patterns: Sequence[tuple[str, str]]) -> tuple[str, int]
    """(kind, regex) 목록. 매치 → '[redacted:<kind>]'. 치환 수 반환."""
def estimate_tokens(text: str) -> int
    """han = [\\u1100-\\u11FF\\u3131-\\u318E\\uAC00-\\uD7A3] 문자 수,
       other = len(text) - han;  return han + (other + 3) // 4"""
def hash_sources(pairs: Sequence[tuple[str, str]]) -> str
    """sha256 of ''.join(f'{rel}\\0{sha}\\n' for rel, sha in sorted(pairs))."""
def atomic_write_text(path: Path, text: str) -> None
    """부모 mkdir → tempfile.mkstemp(dir=부모) → write(newline='\\n', encoding='utf-8')
       → flush+fsync → os.replace. 실패 시 temp 삭제."""
def atomic_write_bytes(path: Path, data: bytes) -> None
def read_text_file(path: Path) -> str       # CLI가 만든 파일 검증용(테스트·doctor)
def compare_norm(text: str) -> str
    """L018·L012 문장 비교용 정규화: NFC → casefold → 문장부호·기호 제거 →
       공백 1개 → 앞뒤 제거. normalize_text와 **다른 함수**다(구두점만 다른 문장을 같게 본다)."""
def secret_patterns(policy: "Policy") -> tuple[tuple[str, str], ...]
    """① 규칙 팩의 `secret_scan` 신호(kind, regex) ② policy.secrets.extra_patterns.
       린트·리다크션·doctor D13이 **같은 목록**을 쓴다."""
def clip_preview(text: str, *, secrets: Sequence[tuple[str, str]], max_chars: int = 120) -> str
    """redact_secrets → sanitize_preview 순서로 한 번에. **preview의 유일한 생성점.**
       (v1.0은 「sanitize_preview 호출부」라고만 적어 마스킹이 빠질 수 있었다.)"""
def snippet_hash_for(text: str, *, kind: str | None) -> str
    """kind가 None이면 sha256(정규화 텍스트). kind가 있으면(비밀값) **원문 해시 금지**:
       sha256(kind \u241f len \u241f first2 \u241f last2) — D31."""
def escape_cell(text: str) -> str           # 표 셀: '|'→'\\|', 개행→' '
def indent(text: str, prefix: str = "  ") -> str
def truncate(text: str, limit: int, marker: str = "…") -> str
def first_line(text: str) -> str
def join_blocks(blocks: Sequence[str], sep: str = "\n\n") -> str
```

`sanitize_preview`의 **순서는 계약**이다(순서가 바뀌면 같은 원문이 다른 preview가 되어 해시·테스트가 흔들린다). 각 단계는 **멱등**이어야 한다(`f(f(x)) == f(x)`, 테스트 TX08).

### 3.4 `paths.py` — 봉인·열거 (전 함수)

```python
DEFAULT_EXCLUDE_NAMES = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".idea", ".vscode",
    DB_DIRNAME, BUNDLE_DIRNAME, "reports",
})
DEFAULT_EXCLUDE_DIRS_IN_TESTS = frozenset({"tests", "fixtures", "evals", "examples"})
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

def canonical_root(raw: str | Path) -> Path
    """expanduser → abspath → realpath → normcase 비교용 정규화.
       Windows에서 8.3 단축명(RUNNER~1)은 realpath가 해소한다(§14.2)."""
def root_id(root: Path) -> str
    """sha256(os.path.normcase(str(canonical_root(root))).encode('utf-8'))[:16]"""
def norm_key(path: Path) -> str
    """os.path.normcase(os.path.realpath(os.path.abspath(path)))"""
def is_within(root: Path, target: Path) -> bool
    """realpath 기준 commonpath == norm_key(root). 드라이브가 다르면 False."""
def rel_posix(root: Path, target: Path) -> str
    """is_within 아니면 InputError DSS-E002. 구분자는 '/', 선행 '/'·'..' 금지.
       결과가 1,024자를 넘으면 DSS-E010(경로 길이)."""
def resolve_input(root: Path, raw: str | Path, *, must_exist: bool = True) -> Path
def check_db_path(db: Path) -> Path
    """기존 파일이 symlink/reparse면 DSS-E008. 부모가 링크면 DSS-E008.
       디렉터리면 DSS-E011(파일이어야 한다)."""
def is_reparse_point(st: os.stat_result) -> bool
    """os.name=='nt' and bool(getattr(st,'st_file_attributes',0) & 0x400)"""
def iter_files(root: Path, *, include: Sequence[str] = (), exclude: Sequence[str] = (),
               limits: Limits = Limits(), follow_symlinks: bool = False
               ) -> Iterator[tuple[Path, str] | Skip]
    """BFS(깊이 오름차순, 이름 casefold 정렬). 방문한 (dev,ino) 집합으로 순환 차단.
       **v1.1 정정**: v1.0은 반환 타입을 tuple만이라 적었지만 본문이 Skip을 yield한다."""
def read_bytes_limited(path: Path, *, max_bytes: int) -> tuple[bytes, bool]
    """max_bytes+1까지만 읽는다. (data, truncated). truncated면 호출자가 Skip."""
def iter_surface(root: Path, *, limits: Limits, include: Sequence[str] = ()
                 ) -> tuple[tuple[TextDoc, ...], tuple[Skip, ...]]
    """CLAUDE.md·AGENTS.md(루트), .claude/skills/*/SKILL.md, rules/*.md, duet.yaml만.
       나머지 파일은 열지 않는다(표면이 아니면 스캔 대상도 아니다)."""
```

**경로 봉인 정확한 규칙**: ① `..`가 포함된 **상대 경로 인자**는 `resolve_input`이 realpath 후 `is_within`으로 판정한다(문자열 검사만 하지 않는다 — `C:\repo2`가 `C:\repo`의 접두 형제인 사고 방지). ② 심볼릭 링크는 `follow_symlinks=False`가 기본이고, 켜더라도 `is_within(realpath)`을 통과해야 한다. ③ Windows **정션은 `islink()`가 False**이므로 `lstat().st_file_attributes`의 reparse 비트로 판정하고 `SkipReason.REPARSE`로 계상한다. ④ 순환은 `(st_dev, st_ino)` 집합으로 끊는다.

### 3.5 `parser.py` — 표면 파싱 (전 함수)

```python
FRONTMATTER_MAX_LINES = 80
FRONTMATTER_MAX_BYTES = 8 * 1024
YAML_MAX_BYTES = 64 * 1024
YAML_MAX_DEPTH = 3
YAML_MAX_KEYS = 200
SENTENCE_MAX_CHARS = 400

SKILL_FRONTMATTER_KEYS = frozenset({
    "name", "description", "allowed-tools", "license", "version", "metadata",
    "local-only", "targets", "done_when", "brief_length", "cadence",
    "requires_approval", "cite_sources", "default_action",
})
DUET_TOP_KEYS = frozenset({"version", "memory", "channels", "lint"})
DUET_MEMORY_KEYS = frozenset({"max_lines", "max_chars", "sections"})
DUET_CHANNEL_KEYS = frozenset({
    "name", "purpose", "sources", "cadence", "output", "skills",
    "refusal", "approvals", "overrides", "rules_text",
})
DUET_LINT_KEYS = frozenset({"waivers", "fail_on", "budgets", "guards"})
DUET_WAIVER_KEYS = frozenset({"rule", "file", "reason", "expires"})

# v1.1: `memory.sections`의 이름 → 절 제목 어휘. duet.yaml이 없어도 같은 규칙으로 절을 찾는다(부록 E-4).
SECTION_SYNONYMS = {
    "refusals": ("거부", "금지", "하지 않는 일", "하지 않", "refus", "never"),
    "reporting": ("보고", "리포트", "보고 형식", "출력 형식", "reporting", "report"),
    "evidence": ("증거", "출처", "근거", "확인", "evidence", "sources"),
    "rules": ("규칙", "상임 규칙", "원칙", "운영 규칙", "rules", "principles"),
    "priority": ("우선순위", "결정", "priority"),
}
MAX_RULES_TEXT_ITEMS = 40        # rules_text flow 시퀀스 항목 상한

def parse_surface(root: Path, *, policy: Policy, include: Sequence[str] = (),
                  limits: Limits | None = None) -> Surface
def parse_text_doc(rel_path: str, data: bytes, *, allow_cp949: bool) -> TextDoc
def parse_doc(doc: TextDoc) -> ParsedDoc
def find_fences(lines: Sequence[str]) -> tuple[Fence, ...]
def find_inline_spans(lines: Sequence[str], fences: Sequence[Fence]
                      ) -> tuple[tuple[int, int, int], ...]
def parse_headings(lines: Sequence[str], fences: Sequence[Fence]) -> tuple[Section, ...]
def parse_frontmatter(doc: TextDoc) -> tuple[Mapping[str, Any], int, int]
def parse_yaml_subset(text: str, *, where: str, max_depth: int = YAML_MAX_DEPTH,
                       allowed_keys: frozenset[str] | None = None) -> Any
def parse_skill(doc: TextDoc, *, dir_name: str) -> SkillDoc
def parse_rule_doc(doc: TextDoc) -> RuleDoc
def classify_rule_section(title: str) -> str          # 'refusal'|'approval'|'general'
def parse_duet_config(doc: TextDoc) -> DuetConfig
def memory_section_pairs(surface: Surface) -> tuple[tuple[str, str], ...]
    """v1.1: `(section_name, heading_title)` 쌍. duet.yaml `memory.sections`가 있으면 그 이름을
       SECTION_SYNONYMS로 제목에 맞추고, 없으면 `rules`·`refusals`·`reporting`·`evidence` 순으로 찾는다."""
def split_sentences(parsed: ParsedDoc) -> tuple[Sentence, ...]
def section_title_at(sections: Sequence[Section], line: int) -> str | None
def heading_path(sections: Sequence[Section], line: int) -> tuple[str, ...]
def unit_texts(surface: Surface) -> tuple["Unit", ...]
def memory_units(surface: Surface) -> tuple["Unit", ...]
def channel_units(surface: Surface) -> tuple["Unit", ...]
def ruleblock_units(surface: Surface) -> tuple["Unit", ...]

@dataclass(frozen=True)
class Unit:
    kind: UnitKind
    key: str
    file_path: str                 # 대표 파일(다중 파일 단위는 첫 기여 파일)
    text: str                      # 이 단위로 export될 본문(정규화 전 원문)
    parsed: tuple[ParsedDoc, ...]  # 기여 문서들
    sources: tuple[tuple[str, str], ...]  # (rel_path, sha256)
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    section_titles: tuple[str, ...] = ()
```

**`parse_surface` 정확한 순서**:
1. `root` 존재·디렉터리 확인(`DSS-E001`), `canonical_root`.
2. `duet.yaml`이 있으면 **먼저** 파싱(스키마·미지 키 검사 → `DSS-E005/E006`). `policy`의 예산을 덮는다(`lint.budgets`).
3. `CLAUDE.md`·`AGENTS.md`(루트, 대소문자 정확히; Windows에서는 `normcase` 비교로 중복 방지).
4. `.claude/skills/<dir>/SKILL.md` — 깊이 3까지(`.claude/skills/a/b/SKILL.md` 허용), 이름은 frontmatter `name` 우선, 없으면 `<dir>`. `SKILL_FRONTMATTER_KEYS` 밖의 키는 **INFO**(다른 도구의 키가 정상적으로 존재한다) — 단 `local-only`·`targets`·`done_when`은 우리가 읽는다.
5. `rules/*.md`(깊이 1), 각 파일의 최상위 제목으로 `kind` 분류.
6. 소스 0개면 `DSS-E012`. 스킬 200개 초과·규칙 파일 100개 초과는 **초과분 스킵 + `partial=True`**.
7. `tree_hash = hash_sources([(rel, sha256), ...])`, `root_id`.
8. 채널의 `skills`가 존재하지 않는 스킬을 가리키면 `DSS-E015`(설정과 실제가 어긋난 것을 조용히 넘기지 않는다).

### 3.6 `linter.py` — 규칙 팩·탐지·가드 (전 함수)

```python
DETECTORS = ("line_regex", "secret_scan", "section_missing", "surface_missing",
             "budget", "simhash_pair", "cross_unit_conflict", "local_token",
             "evidence_missing")
MAX_SIMHASH_PAIRS = 2000
MAX_SIMHASH_CHARS = 8000

@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    family: str                  # 'cost'|'structure'|'safety'|'sync'
    detector: str
    units: tuple[UnitKind, ...]
    base_severity: Severity
    signals: tuple[Mapping[str, Any], ...]
    severity_ladder: tuple[Mapping[str, Any], ...]
    threshold: Mapping[str, Any]
    guards: tuple[str, ...]
    fix: str
    refs: tuple[str, ...]

@dataclass(frozen=True)
class RulePack:
    schema: str
    version: str
    rules: tuple[Rule, ...]
    sha256: str
    by_id: Mapping[str, Rule]
    by_rule_severity: Mapping[str, tuple[Severity, ...]]

def load_rulepack(path: Path | None = None) -> RulePack
    """path가 None이면 data/lint-rules.v1.json. 없으면 --rules. 실패 DSS-V001."""
def validate_rulepack(raw: Mapping[str, Any]) -> None
    """schema/version/필수 키/id 형식(DSS-L\\d{3})/severity/units/detector/guards
       화이트리스트/(signal id 유일)/정규식 컴파일/ReDoS. 위반 DSS-V001·V002·V003."""
def check_pattern_safety(pattern: str) -> tuple[bool, str]
    """금지: 역참조 \\1~\\9, 조건부 `(?(`·`(?<(` , 원자 `(?>`, 변수폭 lookbehind
       (`(?<=`·`(?<!` 안에 `+`·`*`·`{`), 중첩 수량자 `(…+)+`·`(…*)*`·`(…{n,})+`,
       `.*.*`·`.+.+`, 길이 > 400, **문자 클래스 밖 `|` 32개 초과**(D25). 반환 (ok, reason).

       v1.1 정정: v1.0의 「교대 12개 초과」는 정본 팩의 L004-all(16)·L004-auto(14)·
       L005-ko(17)·L008-verb(21)를 거부해 **팩 로드가 DSS-V003으로 죽었다**. 고정 문자열
       교대는 ReDoS 원인이 아니다 — 폭주 방어선은 줄 상한·문장 상한·파일별 시간 예산이다.
       실측 최대 교대 수 21 → 한도 32(여유 11)."""
def compile_patterns(pack: RulePack) -> Mapping[str, "re.Pattern[str]"]
@dataclass
class ScanBudget:
    """파일별 시간 예산. 초과하면 exhausted=True가 되고 호출자가 DSS-P005로 끝낸다."""
    limit_ms: int
    started: float
    exhausted: bool = False
    def spend(self) -> float          # 지금까지 쓴 ms
    def check(self) -> None           # 초과면 exhausted=True

def detect(rule: Rule, units: Sequence[Unit], *, compiled, scan_budget: ScanBudget,
           policy: Policy, surface: Surface) -> tuple[Signal, ...]
    """v1.1 정정: v1.0은 `detect(rule, unit, …)`이라고 적었지만 simhash_pair·
       cross_unit_conflict·surface_missing은 **여러 단위/표면 전체**를 받는다.
       단일 단위 탐지기는 `units`가 1개일 때와 같게 동작한다."""
def detect_line_regex(rule, unit, *, compiled, scan_budget, policy) -> tuple[Signal, ...]
def detect_secret_scan(rule, unit, *, policy) -> tuple[Signal, ...]
def detect_section_missing(rule, unit, *, policy) -> tuple[Signal, ...]
def detect_surface_missing(rule, surface, *, policy) -> tuple[Signal, ...]
def detect_budget(rule, unit, *, policy) -> tuple[Signal, ...]
def detect_simhash_pair(rule, units, *, policy) -> tuple[Signal, ...]
def detect_cross_unit_conflict(rule, units, *, policy) -> tuple[Signal, ...]
def detect_local_token(rule, unit, *, policy) -> tuple[Signal, ...]
def detect_evidence_missing(rule, unit, *, policy) -> tuple[Signal, ...]
def apply_guards(unit: Unit, sig: Signal, rule: Rule, *, policy: Policy,
                 surface: Surface) -> GuardHit | None
    """억제/강등이면 GuardHit, 아니면 None. 가드 13종은 **억제만 하지 않는다**:
       GUARD_EFFECTS가 `suppress`면 신호를 버리고, `downgrade:*`면 살리되 심각도를 낮긴다(D30·§6.4)."""

GUARD_IDS = ("negation_after", "negation_line", "example_intro", "fence", "inline_code",
             "quote", "refusal_section", "approval_section", "scope_qualified",
             "frontmatter_ack", "explicit_override", "placeholder", "conditional_allow")

# 가드가 신호를 **버리는가, 낮추는가**. 기본은 전부 suppress이고, 강등은 규칙별 예외로만 준다.
GUARD_EFFECTS = {g: "suppress" for g in GUARD_IDS}

# 강등 예외(D30·D19): L015만 `local-only: true`→info / `--allow-local-only`→warn을 쓴다.
GUARD_EFFECT_OVERRIDES = {
    ("DSS-L015", "frontmatter_ack"): "downgrade:info",
    ("DSS-L015", "explicit_override"): "downgrade:warn",
}

def guard_effect(rule_id: str, guard_id: str) -> str
    """GUARD_EFFECT_OVERRIDES.get((rule_id, guard_id), GUARD_EFFECTS[guard_id])."""
def guard_negation_after(...) -> bool
def guard_negation_line(...) -> bool
def guard_example_intro(...) -> bool
def guard_fence(...) -> bool
def guard_inline_code(...) -> bool
def guard_quote(...) -> bool
def guard_refusal_section(...) -> bool
def guard_approval_section(...) -> bool
def guard_scope_qualified(...) -> bool
def guard_frontmatter_ack(...) -> bool
def guard_explicit_override(...) -> bool
def guard_placeholder(...) -> bool
def guard_conditional_allow(...) -> bool
def read_window_hit(unit: Unit, sig: Signal, *, before: int = 12, after: int = 8) -> bool
    """L008 전용(D30): 동사 앞 12자·뒤 8자에 읽기 토큰이 있는지."""
def severity_for(rule: Rule, signals: Sequence[Signal], unit: Unit,
                 *, downgrades: Sequence[str] = ()) -> Severity
def finding_id(rule_id: str, unit_kind: str, unit_key: str, snippet_norm: str) -> str
    """sha256(rule_id ␟ unit_kind ␟ unit_key ␟ snippet_norm)[:16] — v1.1(D21)"""
def snippet_norm(text: str) -> str
def simhash64(text: str) -> int
def hamming(a: int, b: int) -> int
def lint_surface(surface: Surface, pack: RulePack, *, policy: Policy, now: int,
                 waivers: Sequence[Waiver] = ()) -> LintResult
def lint_units(surface: Surface, pack: RulePack, *, policy: Policy,
               now: int) -> tuple[tuple[Finding, ...], int, int]
def apply_waivers(findings: Sequence[Finding], waivers: Sequence[Waiver],
                  *, now: int) -> tuple[tuple[Finding, ...], int]
def summarize(findings, *, surface, guards_suppressed, units) -> LintSummary
def exit_for_lint(summary: LintSummary, *, fail_on: Severity) -> int
```

- **탐지기는 단위 텍스트만 본다**(파일 전체가 아니다). 예: 스킬의 본문 + frontmatter 값, 채널의 렌더 텍스트, 메모리 블록의 원천 문장들.
- `scan_budget`은 `perf_counter` 기반 파일별 예산(`max_scan_ms_per_file`). 초과하면 `scan_budget.exhausted = True`를 세우고 **그 실행 전체를 `DSS-P005`(2)로 끝낸다**(부분 결과를 내지 않는다).
- `detect`는 **정규식을 줄 단위로** 적용한다(문서 전체에 `re.finditer`를 걸지 않는다). 줄 길이는 `max_line_chars`로 이미 잘려 있다.

### 3.7 `exporter.py`·`bundler.py`·`drift.py`·`ledger.py` 시그니처

```python
# exporter.py
def export(surface: Surface, options: ExportOptions, *, policy: Policy,
           lint: LintResult, now: int) -> ExportResult
def build_units(surface: Surface, target: Target, *, options: ExportOptions,
                policy: Policy) -> tuple[ExportUnit, ...]
def render_skill(skill: SkillDoc, target: Target, *, surface: Surface,
                 policy: Policy) -> str
def render_memory_block(surface: Surface, target: Target, *, policy: Policy) -> str
def render_channel(channel: Channel, surface: Surface, *, policy: Policy) -> str
def render_ruleblock(surface: Surface, target: Target, *, policy: Policy) -> str
def duet_ready_block(skill: SkillDoc, surface: Surface, *, policy: Policy) -> str
def refusal_lines(surface: Surface, *, policy: Policy) -> tuple[str, ...]
def approval_lines(surface: Surface, *, policy: Policy) -> tuple[str, ...]
def enforce_budget(text: str, *, max_chars: int, max_lines: int, label: str) -> None
def guard_controls(text: str, *, strip: bool) -> tuple[str, int]
    """C0/C1·bidi·zero-width를 리터럴로 중화한 **사본**과 제거 수를 돌려준다.
       `strip=False`이고 중화 대상이 **있으면** 본문 계약(D10)상 PolicyError DSS-P004를 던진다
       — 그래서 호출자는 `finalize` 하나뿐이다(직접 부르지 않는다)."""
def finalize(text: str, *, options: ExportOptions, policy: Policy) -> tuple[str, int, int]
    """v1.1: §7.7이 정의하는데 §3.7 목록에 없었다. 반환 (text, controls_removed, redactions).
       normalize_text → guard_controls(→P004) → redact_secrets 순서 고정."""
def compose_text(units: Sequence[ExportUnit], *, target: Target,
                 fmt: ExportFormat) -> str
    """fmt == JSON이면 `json.dumps(compose_json(...), ensure_ascii=False, indent=2)`의 본문을 돌려준다."""
def compose_json(result: ExportResult, *, include_text: bool) -> Mapping[str, Any]
def binding_sha(text: str) -> str
def lint_gate_passed(lint: LintResult, mode: GateMode) -> bool
    """off→True, error→summary.errors==0, warn→errors+warnings==0(waived 제외).
       v1.1 정정: v1.0의 `is_unit_blocked`는 「단위별 차단」을 암시했지만 게이트는 **실행 전체**다."""

# bundler.py
def plan_bundle(surface: Surface, *, policy: Policy, lint: LintResult,
                include: Sequence[str] = (), exclude: Sequence[str] = ()
                ) -> BundlePlan
def build_bundle(surface: Surface, out_dir: Path, *, plan: BundlePlan, lint: LintResult,
                 policy: Policy, force: bool = False, dry_run: bool = False,
                 now: int) -> BundleResult
def manifest_for(result: BundleResult, *, surface: Surface, lint: LintResult,
                 policy: Policy, now: int) -> Mapping[str, Any]
def write_files(out_dir: Path, files: Mapping[str, str], *, force: bool,
                previous: Sequence[str]) -> tuple[BundleEntry, ...]
def verify_bundle(out_dir: Path) -> "BundleVerification"
def read_marker(out_dir: Path) -> Mapping[str, Any] | None
def bundle_id_for(manifest_sha256: str) -> str
def render_report(surface: Surface, plan: BundlePlan, lint: LintResult,
                  *, policy: Policy, now: int) -> str

@dataclass(frozen=True)
class BundleVerification:
    ok: bool
    manifest_sha256: str
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    extra: tuple[str, ...]

# drift.py
def unit_hashes(surface: Surface, *, targets: Sequence[Target],
                policy: Policy) -> tuple[UnitHash, ...]
def contributing_sources(surface: Surface, unit_kind: UnitKind, unit_key: str,
                         target: Target) -> tuple[tuple[str, str], ...]
def evaluate_drift(surface: Surface, tracked: Sequence[TrackedUnit], *, now: int,
                   policy: Policy, targets: Sequence[Target],
                   fail_on: Sequence[DriftState] = (DriftState.CHANGED,),
                   max_age_days: int | None = None) -> DriftResult
def state_for(*, tracked: TrackedUnit | None, current: UnitHash | None,
              now: int, max_age_days: int) -> DriftState
def sort_entries(entries: Sequence[DriftEntry]) -> tuple[DriftEntry, ...]
def exit_for_drift(counts: Mapping[str, int], *, fail_on: Sequence[DriftState]) -> int

# ledger.py
# v1.1: SCHEMA_VERSION·APPLICATION_ID는 models.py에서 import한다(두 곳 정의 → 한 곳).
BUSY_TIMEOUT_MS = 5000
BUSY_RETRIES = (50, 150, 400)

def connect(db_path: Path, *, readonly: bool = False,
            timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection
def initialize(db_path: Path, *, root: Path, tool_version: str,
               rulepack_hash: str, policy_hash: str, now: int) -> "InitResult"
def check_identity(con: sqlite3.Connection) -> "LedgerIdentity"
@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]
def record_run_start(con, *, run_id: str, command: str, root: str, args_json: str,
                     tool_version: str, now: int) -> None
def record_run_end(con, *, run_id: str, status: str, exit_code: int,
                   stats_json: str, now: int) -> None
def record_snapshot(con, surface: Surface, *, run_id: str, now: int) -> str
def upsert_sources(con, surface: Surface, *, snapshot_id: str, now: int) -> "UpsertStats"
def record_lint(con, result: LintResult, *, snapshot_id: str, run_id: str,
                now: int) -> str
def record_export(con, result: ExportResult, *, snapshot_id: str, run_id: str,
                  now: int, fmt: str, out_path: str | None) -> str
def record_bundle(con, result: BundleResult, *, snapshot_id: str, run_id: str,
                  now: int) -> str
def record_waivers(con, waivers: Sequence[Waiver], *, lint_run_id: str,
                   now: int) -> None
    """**삽입 순서가 계약이다**(FK 즉시 검사): lint_runs → waivers → lint_findings(waived=1).
       waiver_id가 이미 있으면 쓰지 않는다. decided_by = DSS_ACTOR or 'local-user'."""
def tracked_units(con, *, targets: Sequence[Target]) -> tuple[TrackedUnit, ...]
def append_drift(con, entry: DriftEntry, *, now: int) -> int
def current_drift(con, *, targets: Sequence[Target]) -> tuple[DriftEntry, ...]
def append_audit(con, *, run_id: str | None, event_type: str, subject_id: str,
                 payload: Mapping[str, Any], now: int) -> str
def verify_chain(con, *, limit: int = 10000) -> "ChainStatus"
    """v1.1: 행 수·마지막 해시를 `schema_meta.chain_count`·`chain_head`와 대조한다(D32).
       다르면 state='broken'·broken_at=None·detail에 두 값을 적는다(빈 로그·앞쪽 삭제 탐지).
       각 행의 payload_json이 정규 직렬화로 **다시 같게** 나오지 않으면 그것도 broken."""
def status_snapshot(con, *, targets: Sequence[Target]) -> Mapping[str, Any]
def finding_delta(con) -> Mapping[str, int]
def row_counts(con) -> Mapping[str, int]
def read_meta(con, key: str) -> str | None
def write_meta(con, key: str, value: str, *, now: int) -> None
```

반환 보조 타입: `InitResult(db_path, created, schema_version, root, root_id)`, `LedgerIdentity(state, app_id, user_version, tables, detail)`, `UpsertStats(fresh, updated, deleted)`, `ChainStatus(state, checked, head, broken_at, detail)` — 모두 `frozen=True` dataclass다.

---

## 4. 원장 (`ledger.py`)

### 4.1 DDL (정확한 SQL — `ledger.CORE_STATEMENTS`)

```sql
-- 연결 직후(읽기·쓰기 공통):
--   PRAGMA foreign_keys=ON;  PRAGMA busy_timeout=5000;
-- init에서만:
--   PRAGMA journal_mode=WAL;  PRAGMA synchronous=FULL;
--   PRAGMA application_id=1146311513;   -- 0x44535359 = 'DSSY'
--   PRAGMA user_version=1;

CREATE TABLE IF NOT EXISTS schema_meta (
  key        TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value      TEXT NOT NULL,
  updated_at INTEGER NOT NULL CHECK (updated_at >= 0)
) WITHOUT ROWID;

-- 모든 타임스탬프는 정수 epoch 초(UTC). 카운트는 정수.

CREATE TABLE IF NOT EXISTS runs (
  run_id         TEXT PRIMARY KEY
                 CHECK (length(run_id) BETWEEN 8 AND 40
                        AND run_id NOT GLOB '*[^0-9a-z-]*'),
  command        TEXT NOT NULL
                 CHECK (command IN ('init','lint','export','bundle','drift',
                                    'status','doctor','selftest')),
  root           TEXT NOT NULL CHECK (length(root) >= 1),
  root_id        TEXT NOT NULL CHECK (length(root_id) = 16),
  args_json      TEXT NOT NULL,
  tool_version   TEXT NOT NULL,
  schema_version INTEGER NOT NULL CHECK (schema_version = 1),
  started_at     INTEGER NOT NULL CHECK (started_at >= 0),
  finished_at    INTEGER CHECK (finished_at IS NULL OR finished_at >= started_at),
  status         TEXT NOT NULL
                 CHECK (status IN ('running','ok','warn','blocked','failed','interrupted')),
  exit_code      INTEGER CHECK (exit_code IS NULL OR exit_code IN (0,1,2,3,130)),
  stats_json     TEXT,
  CHECK (status = 'running' OR exit_code IS NOT NULL),
  CHECK (status <> 'running' OR finished_at IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status  ON runs(status, command);

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id   TEXT PRIMARY KEY CHECK (length(snapshot_id) = 20
                                        AND snapshot_id GLOB 'snp-*'),
  root          TEXT NOT NULL,
  root_id       TEXT NOT NULL CHECK (length(root_id) = 16),
  tree_hash     TEXT NOT NULL CHECK (length(tree_hash) = 64),
  source_count  INTEGER NOT NULL CHECK (source_count >= 0),
  bytes_total   INTEGER NOT NULL CHECK (bytes_total >= 0),
  rulepack_hash TEXT NOT NULL CHECK (length(rulepack_hash) = 64),
  policy_hash   TEXT NOT NULL CHECK (length(policy_hash) = 64),
  tool_version  TEXT NOT NULL,
  created_at    INTEGER NOT NULL CHECK (created_at >= 0),
  partial       INTEGER NOT NULL DEFAULT 0 CHECK (partial IN (0,1)),
  skipped_json  TEXT NOT NULL DEFAULT '[]',
  run_id        TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_snapshots_created ON snapshots(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_snapshots_tree    ON snapshots(tree_hash);

CREATE TABLE IF NOT EXISTS sources (
  source_id     TEXT PRIMARY KEY CHECK (source_id GLOB 'src-*'),
  rel_path      TEXT NOT NULL UNIQUE
                CHECK (length(rel_path) BETWEEN 1 AND 1024
                       AND rel_path <> '.'
                       AND rel_path NOT LIKE '/%'
                       AND rel_path NOT LIKE '%/../%'
                       AND rel_path NOT LIKE '../%'
                       AND rel_path NOT LIKE '%..'
                       AND rel_path NOT LIKE './%'
                       AND rel_path NOT LIKE '%\%'),   -- v1.1: 역슬래시 1자짜리도 거부
  kind          TEXT NOT NULL
                CHECK (kind IN ('claude_md','agents_md','skill','rule','duet_yaml')),
  unit_key      TEXT CHECK (unit_key IS NULL OR length(unit_key) BETWEEN 1 AND 120),
  sha256        TEXT NOT NULL CHECK (length(sha256) = 64),
  bytes         INTEGER NOT NULL CHECK (bytes >= 0),
  line_count    INTEGER NOT NULL CHECK (line_count >= 0),
  encoding      TEXT NOT NULL CHECK (encoding IN ('utf-8','utf-8-sig','cp949')),
  had_bom       INTEGER NOT NULL DEFAULT 0 CHECK (had_bom IN (0,1)),
  eol           TEXT NOT NULL CHECK (eol IN ('lf','crlf','mixed')),
  first_seen_at INTEGER NOT NULL CHECK (first_seen_at >= 0),
  last_seen_at  INTEGER NOT NULL CHECK (last_seen_at >= first_seen_at),
  deleted_at    INTEGER CHECK (deleted_at IS NULL OR deleted_at >= first_seen_at)
);
CREATE INDEX IF NOT EXISTS idx_sources_kind ON sources(kind, unit_key);

CREATE TABLE IF NOT EXISTS snapshot_sources (
  snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  source_id   TEXT NOT NULL REFERENCES sources(source_id)   ON DELETE RESTRICT,
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64),
  bytes       INTEGER NOT NULL CHECK (bytes >= 0),
  PRIMARY KEY (snapshot_id, source_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS lint_runs (
  lint_run_id      TEXT PRIMARY KEY CHECK (lint_run_id GLOB 'lr-*'),
  snapshot_id      TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  run_id           TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  rulepack_hash    TEXT NOT NULL CHECK (length(rulepack_hash) = 64),
  policy_hash      TEXT NOT NULL CHECK (length(policy_hash) = 64),
  started_at       INTEGER NOT NULL CHECK (started_at >= 0),
  duration_ms      INTEGER NOT NULL CHECK (duration_ms >= 0),
  files            INTEGER NOT NULL CHECK (files >= 0),
  bytes            INTEGER NOT NULL CHECK (bytes >= 0),
  units            INTEGER NOT NULL CHECK (units >= 0),
  errors           INTEGER NOT NULL CHECK (errors >= 0),
  warnings         INTEGER NOT NULL CHECK (warnings >= 0),
  infos            INTEGER NOT NULL CHECK (infos >= 0),
  waived           INTEGER NOT NULL CHECK (waived >= 0),
  guards_suppressed INTEGER NOT NULL CHECK (guards_suppressed >= 0),
  pairs_skipped    INTEGER NOT NULL DEFAULT 0 CHECK (pairs_skipped >= 0),  -- v1.1
  partial          INTEGER NOT NULL CHECK (partial IN (0,1)),
  exit_code        INTEGER NOT NULL CHECK (exit_code IN (0,1,2,3))
);
CREATE INDEX IF NOT EXISTS idx_lint_runs_snapshot ON lint_runs(snapshot_id, started_at DESC);

CREATE TABLE IF NOT EXISTS waivers (
  waiver_id     TEXT PRIMARY KEY CHECK (waiver_id GLOB 'wv-*'),
  rule_id       TEXT NOT NULL CHECK (rule_id GLOB 'DSS-L[0-9][0-9][0-9]'),
  file_path     TEXT NOT NULL CHECK (length(file_path) BETWEEN 1 AND 1024),
  reason        TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  decided_by    TEXT NOT NULL CHECK (length(decided_by) BETWEEN 1 AND 64),
  decided_at    INTEGER NOT NULL CHECK (decided_at >= 0),
  first_lint_run_id TEXT NOT NULL REFERENCES lint_runs(lint_run_id) ON DELETE RESTRICT,
  expires_at    INTEGER CHECK (expires_at IS NULL OR expires_at > decided_at),
  source        TEXT NOT NULL CHECK (source IN ('duet_yaml','inline')),  -- v1.1: 'cli' 제거(D24)
  supersedes_id TEXT REFERENCES waivers(waiver_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_waiver_supersedes
  ON waivers(supersedes_id) WHERE supersedes_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS lint_findings (
  lint_run_id   TEXT NOT NULL REFERENCES lint_runs(lint_run_id) ON DELETE RESTRICT,
  finding_id    TEXT NOT NULL
                CHECK (length(finding_id) = 16
                       AND finding_id NOT GLOB '*[^0-9a-f]*'),
  rule_id       TEXT NOT NULL CHECK (rule_id GLOB 'DSS-L[0-9][0-9][0-9]'),
  severity      TEXT NOT NULL CHECK (severity IN ('error','warn','info')),
  file_path     TEXT NOT NULL
                CHECK (length(file_path) BETWEEN 1 AND 1024
                       AND file_path <> '.'
                       AND file_path NOT LIKE '/%'
                       AND file_path NOT LIKE '%/../%'
                       AND file_path NOT LIKE '../%'
                       AND file_path NOT LIKE '%..'
                       AND file_path NOT LIKE './%'
                       AND file_path NOT LIKE '%\%'),   -- v1.1: sources와 같은 규칙
  line_start    INTEGER NOT NULL CHECK (line_start >= 1),
  line_end      INTEGER NOT NULL CHECK (line_end >= line_start),
  col_start     INTEGER NOT NULL DEFAULT 1 CHECK (col_start >= 1),
  col_end       INTEGER NOT NULL DEFAULT 1 CHECK (col_end >= col_start),
  unit_kind     TEXT NOT NULL
                CHECK (unit_kind IN ('skill','memory','channel','ruleblock','surface')),  -- v1.1: 'root'→'surface'
  unit_key      TEXT NOT NULL CHECK (length(unit_key) BETWEEN 1 AND 120),
  signal_ids    TEXT NOT NULL,                       -- JSON 배열
  snippet_hash  TEXT NOT NULL CHECK (length(snippet_hash) = 64),
  preview       TEXT NOT NULL CHECK (length(preview) <= 120),
  occurrences   INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  fix           TEXT NOT NULL CHECK (length(fix) BETWEEN 1 AND 400),
  waived        INTEGER NOT NULL DEFAULT 0 CHECK (waived IN (0,1)),
  waiver_id     TEXT REFERENCES waivers(waiver_id) ON DELETE RESTRICT,
  CHECK (waived = 0 OR waiver_id IS NOT NULL),
  PRIMARY KEY (lint_run_id, finding_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_findings_rule ON lint_findings(rule_id, severity);
CREATE INDEX IF NOT EXISTS idx_findings_file ON lint_findings(file_path);
CREATE INDEX IF NOT EXISTS idx_findings_unit ON lint_findings(unit_kind, unit_key);

CREATE TABLE IF NOT EXISTS exports (
  export_id     TEXT PRIMARY KEY CHECK (export_id GLOB 'exp-*'),
  snapshot_id   TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  lint_run_id   TEXT REFERENCES lint_runs(lint_run_id) ON DELETE RESTRICT,
  run_id        TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  target        TEXT NOT NULL CHECK (target IN ('claude-ai','duet-channel','pickle','muse')),
  format        TEXT NOT NULL CHECK (format IN ('text','md','json')),
  text_sha256   TEXT NOT NULL CHECK (length(text_sha256) = 64),
  chars         INTEGER NOT NULL CHECK (chars >= 0),
  line_count    INTEGER NOT NULL CHECK (line_count >= 0),
  redactions    INTEGER NOT NULL DEFAULT 0 CHECK (redactions >= 0),
  controls_removed INTEGER NOT NULL DEFAULT 0 CHECK (controls_removed >= 0),  -- v1.1
  blocked       INTEGER NOT NULL DEFAULT 0 CHECK (blocked IN (0,1)),
  block_reason  TEXT,
  out_path      TEXT CHECK (out_path IS NULL OR length(out_path) <= 1024),
  created_at    INTEGER NOT NULL CHECK (created_at >= 0),
  CHECK (blocked = 0 OR block_reason IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_exports_target ON exports(target, created_at DESC);

CREATE TABLE IF NOT EXISTS export_units (
  export_id       TEXT NOT NULL REFERENCES exports(export_id) ON DELETE RESTRICT,
  unit_kind       TEXT NOT NULL CHECK (unit_kind IN ('skill','memory','channel','ruleblock')),
  unit_key        TEXT NOT NULL CHECK (length(unit_key) BETWEEN 1 AND 120),
  target          TEXT NOT NULL CHECK (target IN ('claude-ai','duet-channel','pickle','muse')),
  source_rel_path TEXT CHECK (source_rel_path IS NULL OR length(source_rel_path) <= 1024),
  sources_hash    TEXT NOT NULL CHECK (length(sources_hash) = 64),
  export_sha256   TEXT NOT NULL CHECK (length(export_sha256) = 64),
  chars           INTEGER NOT NULL CHECK (chars >= 0),
  line_count      INTEGER NOT NULL CHECK (line_count >= 0),
  PRIMARY KEY (export_id, unit_kind, unit_key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_export_units_unit
  ON export_units(unit_kind, unit_key, target);

CREATE TABLE IF NOT EXISTS bundles (
  bundle_id       TEXT PRIMARY KEY CHECK (bundle_id GLOB 'bnd-*'),
  snapshot_id     TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  run_id          TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  out_dir         TEXT NOT NULL CHECK (length(out_dir) <= 1024),
  manifest_sha256 TEXT NOT NULL CHECK (length(manifest_sha256) = 64),
  skills          INTEGER NOT NULL CHECK (skills >= 0),
  dropped         INTEGER NOT NULL CHECK (dropped >= 0),
  total_bytes     INTEGER NOT NULL CHECK (total_bytes >= 0),
  blocked         INTEGER NOT NULL CHECK (blocked IN (0,1)),
  created_at      INTEGER NOT NULL CHECK (created_at >= 0)
);

CREATE TABLE IF NOT EXISTS export_artifacts (
  artifact_id TEXT PRIMARY KEY CHECK (artifact_id GLOB 'art-*'),
  export_id   TEXT REFERENCES exports(export_id) ON DELETE RESTRICT,
  bundle_id   TEXT REFERENCES bundles(bundle_id) ON DELETE RESTRICT,
  rel_path    TEXT NOT NULL CHECK (length(rel_path) BETWEEN 1 AND 1024),
  kind        TEXT NOT NULL
              CHECK (kind IN ('skill','memory-block','channel','manifest','report','lint','text')),
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64),
  bytes       INTEGER NOT NULL CHECK (bytes >= 0),
  line_count  INTEGER NOT NULL CHECK (line_count >= 0),
  created_at  INTEGER NOT NULL CHECK (created_at >= 0),
  CHECK ((export_id IS NULL) <> (bundle_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_artifacts_bundle ON export_artifacts(bundle_id);

CREATE TABLE IF NOT EXISTS drift_events (
  event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  unit_kind      TEXT NOT NULL CHECK (unit_kind IN ('skill','memory','channel','ruleblock')),
  unit_key       TEXT NOT NULL CHECK (length(unit_key) BETWEEN 1 AND 120),
  target         TEXT NOT NULL CHECK (target IN ('claude-ai','duet-channel','pickle','muse')),
  state          TEXT NOT NULL
                 CHECK (state IN ('tracked','changed','stale','orphaned','untracked')),
  source_rel_path TEXT CHECK (source_rel_path IS NULL OR length(source_rel_path) <= 1024),
  sources_hash   TEXT CHECK (sources_hash IS NULL OR length(sources_hash) = 64),
  export_sha256  TEXT CHECK (export_sha256 IS NULL OR length(export_sha256) = 64),
  export_id      TEXT REFERENCES exports(export_id) ON DELETE RESTRICT,
  observed_at    INTEGER NOT NULL CHECK (observed_at >= 0),
  detail_json    TEXT NOT NULL DEFAULT '{}',
  prev_event_id  INTEGER REFERENCES drift_events(event_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_drift_unit
  ON drift_events(unit_kind, unit_key, target, event_id DESC);

CREATE TABLE IF NOT EXISTS audit_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT REFERENCES runs(run_id) ON DELETE RESTRICT,
  event_type   TEXT NOT NULL
               CHECK (event_type IN ('init','lint','export','bundle','drift','repair')),
  subject_id   TEXT NOT NULL CHECK (length(subject_id) BETWEEN 1 AND 200),
  payload_json TEXT NOT NULL,
  created_at   INTEGER NOT NULL CHECK (created_at >= 0),
  prev_hash    TEXT NOT NULL CHECK (length(prev_hash) = 64),
  hash         TEXT NOT NULL UNIQUE CHECK (length(hash) = 64)
);
CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type, id);

CREATE VIEW IF NOT EXISTS v_drift_current AS
SELECT e.*
FROM drift_events e
JOIN (SELECT unit_kind, unit_key, target, MAX(event_id) AS max_id
      FROM drift_events
      GROUP BY unit_kind, unit_key, target) m
  ON e.event_id = m.max_id;

CREATE VIEW IF NOT EXISTS v_finding_history AS
SELECT finding_id,
       rule_id,
       MIN(lr.started_at) AS first_seen_at,
       MAX(lr.started_at) AS last_seen_at,
       COUNT(*)           AS runs,
       MAX(CASE WHEN f.waived = 1 THEN 1 ELSE 0 END) AS ever_waived
FROM lint_findings f
JOIN lint_runs lr ON lr.lint_run_id = f.lint_run_id
GROUP BY finding_id, rule_id;

CREATE VIEW IF NOT EXISTS v_last_two_lint_runs AS
SELECT lint_run_id, snapshot_id, started_at,
       errors, warnings, infos, waived,
       ROW_NUMBER() OVER (ORDER BY started_at DESC, lint_run_id DESC) AS rn
FROM lint_runs;

-- append-only 집행 (UPDATE/DELETE 금지)
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS waivers_no_update
BEFORE UPDATE ON waivers BEGIN
  SELECT RAISE(ABORT, 'waivers is append-only');
END;
CREATE TRIGGER IF NOT EXISTS waivers_no_delete
BEFORE DELETE ON waivers BEGIN
  SELECT RAISE(ABORT, 'waivers is append-only');
END;
CREATE TRIGGER IF NOT EXISTS drift_events_no_update
BEFORE UPDATE ON drift_events BEGIN
  SELECT RAISE(ABORT, 'drift_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS drift_events_no_delete
BEFORE DELETE ON drift_events BEGIN
  SELECT RAISE(ABORT, 'drift_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS exports_no_delete
BEFORE DELETE ON exports BEGIN
  SELECT RAISE(ABORT, 'exports is append-only');
END;
CREATE TRIGGER IF NOT EXISTS exports_no_update
BEFORE UPDATE ON exports BEGIN
  SELECT RAISE(ABORT, 'exports is append-only');
END;
CREATE TRIGGER IF NOT EXISTS lint_findings_no_update
BEFORE UPDATE ON lint_findings BEGIN
  SELECT RAISE(ABORT, 'lint_findings is append-only');
END;
CREATE TRIGGER IF NOT EXISTS lint_findings_no_delete
BEFORE DELETE ON lint_findings BEGIN
  SELECT RAISE(ABORT, 'lint_findings is append-only');
END;
```

> **v1.1 트리거 수 = 10** (5표 × UPDATE·DELETE). v1.0은 7개였고 `lint_findings`는 아무 보호도 없었으며 `exports`는 UPDATE가 열려 있었다. `D09`가 「4표 8개」라 적은 것도 같이 고쳤다(5표 10개). 실측: `select count(*) from sqlite_master where type='trigger'` → **10**.

**설계 메모**
- `runs.exit_code`의 `CHECK`가 `130`을 허용하는 유일한 이유는 SIGINT다. 판정 코드로 `130`을 쓰지 않는다.
- `lint_findings`의 PK `(lint_run_id, finding_id)`가 「같은 후보가 실행마다 반복」을 자연스럽게 만든다. 이력은 `v_finding_history` 뷰.
- `drift_events`만 `AUTOINCREMENT`를 쓴다(단위별 이력의 순서, `prev_event_id` 체인). 뷰는 `MAX(event_id)`만 쓰고 **시계를 읽지 않는다**(결정성).
- `waivers`는 원장에 **스냅샷된 사본**이다(`source`로 출처 구분). 실제 유예의 정본은 `duet.yaml`/주석이고, 원장은 「그 실행에서 무엇을 면제했나」의 증거다.
- `sources.deleted_at`은 `UPDATE`가 아니라 **새 행 없이** 갱신한다 — 이 표는 append-only 계약에서 **제외**한다(파일 존재 여부의 현재값). 대신 스냅샷이 `snapshot_sources`로 「그때 무엇을 봤나」를 고정한다. 이 예외는 §18.1-4에 한계로 적는다.

### 4.1.1 식별자 형식 (고정)

| id | 형식 | 길이 | 비고 |
|---|---|---|---|
| `run_id` | `run-<now 10자리 정수>-<12 hex>` | 27 | `now`는 epoch 초. 무작위 6바이트는 **출력에 나가지 않는다**(결정성 무관). 이것만이 실행마다 유일하다 |
| `snapshot_id` | `snp-<16 hex>` | 20 | `sha256(tree_hash + ":" + rulepack_hash + ":" + policy_hash)[:16]` — v1.1: `policy_hash` 포함(정책만 바뀌었는데 같은 id가 되면 「예전 정책의 스냅샷」을 재사용한다) |
| `source_id` | `src-<16 hex>` | 20 | `sha256(rel_path)[:16]` |
| `lint_run_id` | `lr-<16 hex>` | 19 | `sha256(snapshot_id + ":" + rulepack_hash + ":" + policy_hash + ":" + started_at + ":" + run_id)[:16]` — v1.1: `run_id` 포함(같은 초에 두 번 린트하면 v1.0은 PK 충돌로 죽었다) |
| `finding_id` | `<16 hex>` | 16 | `sha256(rule_id + "|" + unit_kind + "|" + unit_key + "|" + snippet_norm)[:16]` — v1.1: `unit_kind` 포함(다른 종류의 같은 이름이 충돌) |
| `waiver_id` | `wv-<16 hex>` | 19 | `sha256(rule + "|" + file + "|" + reason + "|" + expires)[:16]` |
| `export_id` | `exp-<16 hex>` | 20 | `sha256(target + text_sha256 + snapshot_id + run_id)[:16]` — v1.1: 같은 내용 재export는 **새 사건**이다 |
| `bundle_id` | `bnd-<16 hex>` | 20 | `sha256(manifest_sha256 + snapshot_id + run_id)[:16]` — v1.1 |
| `artifact_id` | `art-<16 hex>` | 20 | `sha256(bundle_id + rel_path)[:16]` |

> **v1.1의 이유(D22)**: 같은 입력을 두 번 돌리는 것은 정상 사용이다(CI 재실행·`--now` 고정 테스트·재export). v1.0의 `lint_run_id`·`export_id`·`bundle_id`는 `run_id`가 없어 **두 번째 실행이 PK 제약으로 `IntegrityError`**를 냈다. 유일성을 실행에 두고, `snapshot_id`만 내용 기반으로 남겼다.

> `runs.command`의 CHECK에는 `status`·`doctor`·`selftest`도 들어 있다. 이 셋은 **원장에 `runs` 행을 쓰지 않는다**(읽기 전용). 나중에 `--record`를 붙일 여지를 위해 표에만 남겼다.
> 최소 SQLite는 **3.25**(윈도 함수 `ROW_NUMBER`)다. Python 3.10의 번들 SQLite(3.37+)에서 확인한다. `doctor` D01이 버전을 보고, 3.25 미만이면 FAIL.

### 4.2 식별·버전·초기화

`initialize(db_path, root, tool_version, rulepack_hash, policy_hash, now) -> InitResult`:
1. 부모 디렉터리 생성(`.duet-skill-sync/`). 실패 → `DSS-E009`.
2. DB가 없으면 만든다. `journal_mode`가 `"wal"`을 돌려주지 않으면 `DSS-D006`(WAL 미지원 FS — 네트워크 드라이브·일부 FAT).
3. `PRAGMA synchronous=FULL`·`application_id`·`user_version=1` 설정.
4. 기존 DB면 `check_identity`:
   - `ours` + `root_id` 같음 → `created=False`(멱등).
   - `ours` + `root_id` 다름 → `DSS-D007`(메시지에 두 루트, `--db`를 새로 지정하라는 힌트).
   - `missing/empty`(파일은 있고 테이블 0) → 스키마 생성.
   - `future`(`user_version > 1`) → `DSS-D002`.
   - `not_ours`(`application_id` 다름·테이블 있음) → `DSS-D003`.
   - `corrupt`(우리 id인데 `user_version` 불일치·필수 테이블 누락·`schema_meta.schema_version` 불일치) → `DSS-D008`.
5. `schema_meta`에 기록(고정 키): `schema_version`, `tool_version`, `root`, `root_id`, `rulepack_hash`, `policy_hash`, `created_at`, `chain_version`, `chain_count`(=0), `chain_head`(=GENESIS), `db_identity`(`"<st_dev>:<st_ino>"`), `db_path`.
6. POSIX면 파일을 `chmod 0600`.
7. `init` 감사 이벤트 1건(`subject_id=root_id`).

`check_identity` 상태: `missing`(파일 없음) · `empty`(테이블 0) · `ours` · `corrupt` · `future` · `not_ours`.

### 4.3 연결·트랜잭션 규약

- `isolation_level=None`(autocommit) + 명시적 `BEGIN IMMEDIATE`. `with con:`는 쓰지 않는다.
- 쓰기 연결은 `PRAGMA synchronous=FULL`. 읽기 연결(`readonly=True`)은 **PRAGMA를 건드리지 않는다**(쓰기 PRAGMA는 `mode=ro`에서 실패한다).
- `row_factory = sqlite3.Row`.
- `_retry()`: `sqlite3.OperationalError` 중 메시지에 `locked`/`busy`가 있으면 `BUSY_RETRIES`(50/150/400ms)만큼 재시도, 그 밖은 즉시 `DSS-D005`.
- 텍스트는 항상 `str`, 시각은 항상 `int`. `datetime` 객체를 바인딩하지 않는다.
- 연결은 **항상 닫는다**(`contextlib.closing`). Windows에서 열린 `.db`·`-wal` 핸들이 다음 실행의 `Permission sharing violation`을 만든다(`docs/WINDOWS.md` 2026-12-11 항목).

### 4.4 함수 동작 계약 (요점)

| 함수 | 계약 |
|---|---|
| `record_snapshot` | `snapshot_id = "snp-" + sha256(tree_hash + ":" + rulepack_hash + ":" + policy_hash)[:16]`. 같은 해시(세 값 모두)면 **기존 id 재사용**(행은 새로 넣지 않는다), 반환값은 같다. 재사용 시 `created_at`·`run_id`는 **처음 것 그대로**다(멱등) |
| `upsert_sources` | `source_id = "src-" + sha256(rel_path)[:16]`. 새 경로 → `fresh`. 해시가 다르면 `sha256`·`bytes` 갱신 + `updated`. 이번 스냅샷에 없는 기존 경로는 `deleted_at=now`(이미 값이 있으면 그대로) |
| `record_lint` | `lint_run_id = "lr-" + sha256(snapshot_id + ":" + rulepack_hash + ":" + policy_hash + ":" + started_at + ":" + run_id)[:16]`. findings는 **한 트랜잭션**으로 전부 넣는다(부분 저장 없음). **삽입 순서**: lint_runs → waivers → lint_findings |
| `record_waivers` | 적용된 유예만. `waiver_id`가 이미 있으면 **쓰지 않는다**(같은 유예는 한 번만) |
| `record_export` | `export_id = "exp-" + sha256(target + text_sha256 + snapshot_id + run_id)[:16]`. `blocked=1`이어도 행을 남긴다(차단도 사건이다). `export_units`는 **blocked=0일 때만** 넣는다 |
| `tracked_units` | `export_units`에서 `(unit_kind, unit_key, target)`별 **최신** `exports.created_at`(동률은 `export_id` 내림차순) 1건 |
| `append_drift` | `prev_event_id` = 같은 단위의 `MAX(event_id)`. `state`가 이전과 같아도 **기록한다**(「언제 확인했나」) — 단 `--no-record`면 쓰지 않는다 |
| `append_audit` | `prev_hash` = 마지막 행의 `hash`(없으면 `GENESIS`). `hash = sha256(chain_version ␟ run_id ␟ event_type ␟ subject_id ␟ payload_json ␟ created_at ␟ prev_hash)`의 hex. 삽입 뒤 **같은 트랜잭션에서** `schema_meta.chain_count`(+1)·`chain_head`를 갱신한다 |
| `verify_chain` | `limit`개까지 재계산. 첫 불일치에서 `broken`(그 `id` 반환). `limit` 초과분이 있으면 `partial` |
| `finding_delta` | **`v_last_two_lint_runs`로는 부족하다**(그 뷰는 집계 열만 준다). 최신 두 `lint_run_id`를 구해 `lint_findings`를 `finding_id`로 FULL OUTER 대신 **두 집합 차**로 센다: `new`(최신에 있고 직전에 없음)·`resolved`(직전에 있고 최신에 없음)·`persisting`(양쪽). SQL은 `test_ledger.py::LD20`에 명시한다 |
| `status_snapshot` | 최신 스냅샷·린트·export·bundle·드리프트 카운트·체인 상태·`schema_meta` 요약. **읽기 전용** |

### 4.5 append-only 감사 체인 (`dss-chain/1`)

```python
GENESIS = "0" * 64
CHAIN_VERSION = "dss-chain/1"

def _f(value: str) -> str:
    """길이 접두 프레임 — 값 안의 개행·콜론이 필드 경계를 만들 수 없다."""
    return f"{len(value)}:{value}"

def audit_hash(*, run_id: str | None, event_type: str, subject_id: str, payload_json: str,
               created_at: int, prev_hash: str) -> str:
    preimage = "".join([
        _f(CHAIN_VERSION), _f(run_id or ""), _f(event_type), _f(subject_id),
        _f(payload_json), _f(str(created_at)), _f(prev_hash),
    ])
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()
```

- **v1.1 정정**: v1.0은 본문에서 「`run_id`도 프레임에 넣는다」고 했지만 함수 시그니처·§4.4 해시식·`append_audit` 어디에도 `run_id`가 없었다. 시그니처를 따르는 구현은 `run_id` 없이 해시해 「이벤트를 다른 런으로 옮기기」를 막지 못한다. **세 곳을 시그니처에 맞췄다**(부록 F H3).
- **빈 로그·앞쪽 행 삭제 방어(D32)**: 체인만 재계산하면 행 0개도, 앞쪽 N개 삭제도 `ok`로 보인다. 그래서 `init`이 `schema_meta.chain_count=0`·`chain_head=GENESIS`를 쓰고, `append_audit`마다 같은 트랜잭션에서 두 값을 갱신한다. `verify_chain`은 ① 행 수 == `chain_count` ② 마지막 행 `hash` == `chain_head` ③ 각 `payload_json`이 정규 직렬화로 재현 됨을 함께 본다. 하나라도 어긋나면 `broken`(`DSS-D004`).

- `payload_json`은 **정규 직렬화**(`json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)`)다. 같은 dict면 같은 문자열이어야 한다(`test_ledger` LD16).
- `run_id`도 프레임에 넣는다(`_f(run_id or "")`). 「이벤트를 다른 런으로 옮기기」를 막는다(`hobble-audit` A08과 같은 이유). **함수 시그니처에 `run_id` 키워드가 있다**(v1.1).
- `meta['chain_version']`이 `dss-chain/1`이 아니면 `verify_chain`은 `DSS-D009`(검증 불가)로 멈춘다 — **조용히 다른 식으로 검증하지 않는다**.
- 체인은 **서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만들 수 있다. `status`의 `chain.head`를 README가 권하는 대로 저장소 밖(메모·PR 코멘트)에 적어 두면 그 경우를 잡는다(§13.8). `chain_count`·`chain_head`도 같은 손에 속하므로 **탬퍼 증거용이 아니라 「사고·부분 삭제 탐지」용**임을 분명히 한다.

---

## 5. 파서 계약

### 5.1 무엇을 읽는가 (표면 정의)

| 파일 | 필수 | 개수 상한 | 종류 | 단위 |
|---|---|---|---|---|
| `<root>/CLAUDE.md` | 아니오 | 1 | `claude_md` | `memory`(일부)·`ruleblock` |
| `<root>/AGENTS.md` | 아니오 | 1 | `agents_md` | `memory`(일부)·`ruleblock` |
| `<root>/.claude/skills/<dir>/SKILL.md` | 아니오 | 200 | `skill` | `skill` |
| `<root>/rules/*.md` | 아니오(권장) | 100 | `rule` | `memory`·`ruleblock` |
| `<root>/duet.yaml` | 아니오(채널 export에는 필수) | 1 | `duet_yaml` | `channel` 정의 |

- **표면이 아닌 파일은 열지 않는다.** `README.md`·`docs/**`·`tests/**`·`.claude/agents/**`는 이 도구의 입력이 아니다(`--include`로 추가하지 않는 한).
- 대소문자: Windows에서는 `normcase` 비교로 `Claude.md`·`claude.md`를 **같은 파일로 본다**. 실제 파일명은 원문 그대로 `rel_path`에 기록한다.
- `.claude/skills/<dir>/SKILL.md`는 **깊이 3까지** 찾는다(`a/b/SKILL.md` 허용). 같은 `name`이 두 번 나오면 `DSS-E014`.
- `duet.yaml`은 루트에만 있다. 하위 디렉터리의 `duet.yaml`은 무시하고 `DSS-W006`을 낸다(설정이 두 개면 어느 것이 정본인지 조용히 갈린다).

### 5.2 텍스트 디코드·정규화 (정확한 순서)

```
bytes ──► BOM 검사 ──► utf-8 strict ──(실패)──► (allow_cp949) cp949 ──(실패)──► DSS-E003
   │
   ├─ sha256(bytes)                      # 원문 바이트 해시 — 드리프트의 기준
   ▼
text ──► detect_eol ──► CRLF/CR → LF ──► NFC ──► TextDoc
   │
   └─ 정규화 텍스트의 sha256(norm_sha256)
```

- **해시는 원문 바이트로 만든다.** `normalize_text`를 거친 텍스트 해시(`norm_sha256`)는 preview·렌더 비교용이고, `sources_hash`에는 **원문 `sha256`**을 쓴다(Windows 체크아웃이 CRLF여도 같은 커밋이면 같은 해시 — `.gitattributes`가 LF를 강제하지만, 사용자 트리는 그렇지 않을 수 있다).
- BOM은 `utf-8-sig`로 읽고 `had_bom=1`. BOM 유무는 `sha256`을 바꾸지만 **린트 결과는 바꾸지 않는다**(테스트 PT02가 단언).
- `\r`만 있는 파일(Mac classic)은 `mixed`로 보지 않고 `crlf`로 정규화한다(`\r\n?`→`\n`).
- 줄 분할은 `\n` 기준. 줄 끝의 `\r`은 위 단계에서 이미 사라졌다.
- 파일당 `max_line_chars`(기본 4,096)를 넘는 줄은 **그 줄만** 절단하고 `SkipReason.LINE_TOO_LONG`을 **스킵이 아니라 경고 카운트**로 센다(파일을 버리지 않는다). 절단된 줄은 `…[truncated]`로 끝나고 린트 대상이다.

### 5.3 `duet.yaml` — 지원 부분집합 (정확한 문법)

**지원**
```yaml
version: 1

memory:
  max_lines: 12
  max_chars: 1200
  sections: [refusals, reporting, evidence]      # flow sequence(한 줄, 중첩 없음)

channels:
  - name: 관제
    purpose: control-room·agent-toolkit 운영 상태와 PR·CI
    sources: [GitHub stew0927-kr/*, agent-toolkit CI 결과]
    cadence: daily 08:00
    output: 3줄 + 결정 필요 1~3개
    skills: [ops-status]
    refusal: [메일 발송, 저장소 푸시, PR 머지]
    approvals: [PR 코멘트 초안]
    rules_text: ["CI 실패만 보여줘.", "항목은 5개를 넘기지 마."]   # flow 시퀀스만(D26)

lint:
  fail_on: warn
  waivers:
    - rule: DSS-L001
      file: rules/refusals.md
      reason: 거부 목록의 강조어는 의도된 것
      expires: 2027-03-01
```

**문법 규칙(파서가 강제)**
1. 들여쓰기는 **스페이스 2개 단위**만. 탭이 있으면 `DSS-E005`(줄 번호 포함).
2. 매핑 `key: value`, 중첩 블록 `key:` + 2칸 더 들여쓴 블록, 블록 시퀀스 `- item` / `- key: value`.
3. flow sequence는 `[a, b, c]` 한 줄만. `{...}`(flow map)은 **미지원**.
4. 주석 `#`은 줄 첫머리 또는 공백 뒤에서만. 값 안의 `#`(예: `#관제`)은 **값의 일부**다 — 채널 이름이 `#관제`일 수 있으므로 `#` 앞 공백 유무로 판정한다.
5. 인용부호 `"..."`·`'...'`는 **이스케이프 없음**. 값에 백슬래시가 있으면 `DSS-E005`.
6. 타입은 `true/false`, 정수, `null`, 문자열 넷뿐. 소수·날짜 리터럴은 **문자열로 유지**한다(날짜를 epoch로 바꾸면 `expires` 해석이 갈린다 — `YYYY-MM-DD`만 허용).
7. **미지원(오류)**: `|`·`>` 다중행 스칼라, 앵커 `&`·별칭 `*`, 태그 `!`, 지시문 `%`, 다중 문서 `---`, flow map `{}`, 중첩 flow `[[...]]`, 키 없는 시퀀스 항목의 연속 중첩(깊이 3 초과).
8. 중복 키는 `DSS-E006`. 키 집합은 `DUET_TOP_KEYS`/`DUET_MEMORY_KEYS`/`DUET_CHANNEL_KEYS`/`DUET_LINT_KEYS`/`DUET_WAIVER_KEYS` **화이트리스트**이고, 그 밖은 `DSS-E006`(오타로 채널이 조용히 사라지는 것을 막는다).
9. 깊이 3, 키 200개, 64KB 상한. 초과는 `DSS-E006`.
10. **`rules_text`는 flow 시퀀스 한 줄만**(`rules_text: ["…", "…"]`, 항목 40개·항목당 200자 상한). 블록 스칼라 `|`는 `DSS-E005`다 — 채널 규칙을 여러 줄로 쓰려면 이 형태를 쓴다(D26). **v1.1 정정**: v1.0은 `rules_text`를 키 화이트리스트에 넣어 두고 값 문법을 주지 않아, 이 키를 쓰는 픽스처(L001-P5)가 항상 `E005`로 죽었다.

> **왜 이렇게 엄격한가**: 이 파일이 채널과 유예를 정한다. YAML 전체 파서를 넣으면 앵커 폭탄(billion laughs)·암묵 타입 변환(`yes`→`True`, `08:00`→450)으로 **조용히 다른 설정**이 된다. 지원하지 않는 구성은 **멈추는 것**이 맞다.

### 5.3.1 파서 엣지 케이스 — 확정표 (v1.1 신설)

감사에서 「구현자가 반드시 물을 지점」을 골라 답을 고정했다. 테스트 `PS20~PS28`이 이 표를 단언한다.

| 입력 | 결과 | 이유 |
|---|---|---|
| `sources: []` | 빈 튰플, **오류 아님** | 채널이 소스 미지정으로도 정의될 수 있다. 빈 값은 L014·`DSS-W011`이 본다 |
| `channels: []` + `export --target duet-channel` | `DSS-E013` | 채널 정의가 없으면 만들 것이 없다 |
| `output: 3줄: 결정 필요` | 값 `3줄: 결정 필요` | **첫 `: `**만 키 구분자다 |
| `expires: 2027-03-01` | 문자열 유지 → 날짜 파싱 | 날짜를 epoch로 바꾸면 해석이 갈린다 |
| `max_lines: "12"` | 허용(정수 문자열) | 기존 YAML과 호환 |
| `max_lines: 12.5` | `DSS-E006` | 소수는 지원하지 않는다 |
| `name: #관제` | 값 `#관제` | `#` 앞에 공백이 없다 |
| `name: 관제 # 주석` | 값 `관제` | 공백 뒤 `#`은 주석 |
| `- name: 관제` 아래 `purpose:`를 4칸 들여쓰기 | `DSS-E005` | 들여쓰기는 **정확히 2칸 단위** |
| 값에 백슬래시 | `DSS-E005` | 인용부호에 이스케이프가 없다 |
| 값 길이 > 1,000자 | `DSS-E006` | 한 값을 한 줄로 다룬다 |
| 키 중복 | `DSS-E006` | 뒤 값이 앞 값을 조용히 덮지 않게 |
| `version: "1"` | 허용(`1`로 해석) | 스키마 검사는 값으로 한다 |
| `null` 값 | `None` | 화이트리스트 키에서 허용되는 유일한 빈 값 |
| `cadence: 08:00` | 값 `08:00`(문자열) | 타입 추론으로 450이 되지 않는다 |
| CRLF·BOM이 있는 `duet.yaml` | 정상 파싱 | `parse_text_doc`이 먼저 정규화한다 |
| `>`, `&`, `*`, `!`, `%`, `---` | `DSS-E005` | 다중행·앵커·태그·지시문·다중 문서 |
| `rules_text: ["a", "b"]` | 허용(2줄) | D26 |
| `rules_text: \|` | `DSS-E005` | 블록 스칼라 |

### 5.4 SKILL.md frontmatter (같은 부분집합 + 전용 규칙)

```markdown
---
name: ops-status
description: 관제 채널의 아침 상태 3줄 (CI 실패·PR 리뷰 요청·고착만)
allowed-tools: [Read, Grep]          # 다른 도구의 키 — 우리는 읽되 판단에 쓰지 않는다(INFO)
version: 3
local-only: false
done_when: "3줄 + 결정 필요 최대 3개, 각 항목에 링크"
brief_length: 3
cadence: daily 08:00
requires_approval: send
cite_sources: true
default_action: draft
metadata:
  owner: junhyuck
---

# 관제 상태
...
```

- `name`이 없으면 **디렉터리 이름**을 쓴다(그리고 `DSS-W007`).
- `description`이 없으면 본문 첫 문단 첫 문장(≤200자)을 쓴다(그리고 `DSS-W007`).
- `SKILL_FRONTMATTER_KEYS` 밖의 키는 **INFO**(실패 아님). 이유: Claude Code 생태계에는 `allowed-tools`·`license` 등이 정상적으로 있다.
- `name`은 `^[a-z0-9][a-z0-9-]{0,63}$`만 허용(대상 4종 모두 파일/디렉터리 이름으로 쓴다). 위반은 `DSS-E007`.
- frontmatter는 **파일 첫 줄이 `---`**일 때만이다. 앞에 빈 줄이 있으면 frontmatter가 **아니다**(본문으로 취급, `DSS-W007`).
- frontmatter가 닫히지 않으면 `DSS-E007`(조용히 본문으로 읽지 않는다 — `name`이 사라진다).

### 5.5 문장 분리 (`split_sentences`)

- 단위는 **줄 안의 문장**. 분리자: `。`·`.`·`!`·`?`·`！`·`？` 뒤에 공백/줄끝이 오는 경우, 그리고 줄바꿈.
  - `.`은 **앞 문자가 숫자·영문 1글자(약어)면 분리하지 않는다**(`e.g.`·`v1.2`·`U.S.` 보호). 규칙: 앞 토큰이 `[A-Za-z]` 1글자 또는 `\d`이고 뒤가 공백이면 분리하지 않는다.
  - 불릿(`-`·`*`·`1.`)은 **각 항목이 별도 문장**이다.
- 문장 1개 상한 400자. 넘으면 **쉼표·`그리고`·`;`**에서 다시 자르고, 그래도 넘으면 400자에서 자른다(잘린 표시 없음 — `preview`가 따로 120자다).
- 문장은 `(line, col_start, col_end, text)`를 갖는다. 정규식은 **문장 텍스트에** 적용하고, 매치 오프셋을 줄/열로 되돌린다(같은 줄에 문장이 2개면 `col_start`가 달라진다 — 테스트 PS14).
- 코드 펜스 안의 줄은 문장으로 만들지 않는다(가드의 `fence`가 1차 방어이고, 문장 분리가 2차 방어다).

### 5.6 단위 구성 (`unit_texts`·`memory_units`·`channel_units`·`ruleblock_units`)

| 단위 | 텍스트 | 파일 귀속 |
|---|---|---|
| `skill` | frontmatter **값**(name·description·done_when 등) + 본문 전체 | `.claude/skills/<dir>/SKILL.md` (단일) |
| `memory` | ① `duet.yaml memory.sections`가 가리키는 절들(순서대로) ② 없으면 `rules/*.md`의 `refusal`·`approval` 절 + 주 파일의 `규칙`/`상임 규칙`/`Rules` 절 | 다중(첫 파일이 대표) |
| `channel` | `duet.yaml`의 채널 1개를 §7.4 템플릿으로 **렌더한 텍스트** + 그 채널이 참조하는 스킬 본문 | `duet.yaml`(대표) |
| `ruleblock` | `pickle`/`muse` 템플릿으로 렌더한 규칙 덩어리 | 다중 |

- `memory` 단위가 **비어 있으면** memory 단위 자체를 만들지 않는다(린트는 표면 규칙 L007로 잡는다).

**`memory` 단위의 절 선택 규칙(v1.1 확정 — 부록 E-4)**

| 순위 | 규칙 |
|---|---|
| 1 | `duet.yaml memory.sections`의 각 이름을 `SECTION_SYNONYMS`로 제목에 맞춘다(`refusals:` → `## 거부 목록`·`## 하지 않는 일` 등). 맞는 절이 **없으면** `DSS-E015`다(설정과 실제가 어긋남 — 조용히 빈 메모리를 만들지 않는다) |
| 2 | `duet.yaml`이 없으면 `rules`·`refusals`·`reporting`·`evidence` 순서로 각 첫 매칭 절을 쓴다 |
| 3 | `rules/*.md`의 `kind='refusal'`·`'approval'` 문서는 이름과 무관하게 **항상 포함**한다(거부 목록이 메모리에 안 들어가면 L007 통과가 의미 없다) |
| 4 | 그래도 비어 있으면 주 파일(`CLAUDE.md`→`AGENTS.md`)의 `## 규칙`·`## 상임 규칙`·`## Rules` 절 본문 |
| 5 | 전부 실패하면 memory 단위를 만들지 않는다(+`DSS-W011`의 「필요: memory 절」) |

- 절 선택은 **제목 어휘 매칭**이고, 매칭은 `casefold` + 공백 제거 후 `in` 검사다(부제목 `###`도 같은 규칙). 같은 절이 두 번 선택되면 **앞선 것만** 쓴다(중복 방지).
- 이 표의 이유: v1.0의 `memory.sections`는 `refusals` 같은 **영문 이름**인데 실제 문서 제목은 한국어(`## 거부 목록`)다. 매핑 없이는 설정이 항상 배신한다.
- 채널이 참조하는 스킬이 없으면 `DSS-E015`.
- 단위 텍스트는 **정규화 전 원문**을 이어 붙인 것이고, export 렌더는 정규화 후다.

### 5.7 파서 실패 표

| 상황 | 코드 | 줄 번호 |
|---|---|---|
| frontmatter 미종료 | `DSS-E007` | 여는 `---` |
| frontmatter 미지원 구성 | `DSS-E007` | 해당 줄 |
| `duet.yaml` 탭 들여쓰기·앵커·`\|` | `DSS-E005` | 해당 줄 |
| `duet.yaml` 미지 키·중복 키 | `DSS-E006` | 해당 줄 |
| `duet.yaml` 타입 오류(`max_lines: "12"`는 허용, `12.5`는 거부) | `DSS-E006` | 해당 줄 |
| 스킬 `name` 형식 위반 | `DSS-E007` | frontmatter `name` |
| 스킬 이름 중복 | `DSS-E014` | 두 번째 파일 |
| 채널이 없는 스킬 참조 | `DSS-E015` | `duet.yaml` 해당 줄 |
| 소스 0개 | `DSS-E012` | — |
| 인코딩 실패 | `DSS-E003` | — |

---

## 6. 린트 18규칙 (DSS-L001~DSS-L018)

### 6.1 규칙 팩 스키마 (`dss-rulepack/1`)

```json
{
  "schema": "dss-rulepack/1",
  "version": "1.0.0",
  "rules": [
    {
      "id": "DSS-L001",
      "title": "부스터 남용",
      "family": "cost",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L001-en", "regex": "...", "flags": "i", "note": "MUST/IMPORTANT/..."},
        {"id": "L001-ko", "regex": "...", "flags": ""}
      ],
      "severity_ladder": [
        {"when": "count>=8", "severity": "error"},
        {"when": "density>=6_per_1000", "severity": "error"}
      ],
      "threshold": {"count_at_least": 3},
      "guards": ["negation_after", "negation_line", "example_intro", "fence",
                 "inline_code", "quote", "refusal_section", "approval_section"],
      "fix": "강조어를 지우고 완료 기준·금지 문장으로 바꾼다. 모델 선택은 effort 파라미터로 한다.",
      "refs": ["X20", "실측 +11%"]
    }
  ]
}
```

- `family`: `cost`(토큰) · `structure`(실행 가능성) · `safety`(경계) · `sync`(중복·충돌).
- `detector` ∈ `DETECTORS` 9종. `units` ⊆ `UnitKind`(5종, `surface` 포함). `guards` ⊆ `GUARD_IDS` **13종**(v1.1: `conditional_allow` 추가).
- `severity_ladder[].when`은 **작은 DSL**만: `count>=N` `count>N` `chars>=N` `tokens>=N` `density>=X_per_1000` `identical=true` `cap_missing=true` `distinct_units>=N`. 그 밖은 `DSS-V001`.
- `threshold` 키: `count_at_least`, `count_more_than`, `chars_at_least`, `tokens_at_least`, `min_len`, `max_pairs`.
- `signal.id`는 팩 안에서 유일. `rule_id` 중복·id 형식 위반은 `DSS-V002`.
- 팩 전체 바이트의 `sha256`이 `rulepack_hash`. **팩을 고치면 원장의 새 스냅샷은 다른 해시를 갖는다**(린트 결과 비교가 「규칙이 바뀌어서」인지 「코드가 바뀌어서」인지 구분된다).

### 6.2 심각도 사다리와 판정

```python
def severity_for(rule, signals, unit, *, downgrades=()) -> Severity:
    sev = rule.base_severity
    for sig in signals:
        sev = max(sev, sig.severity, key=SEVERITY_RANK.__getitem__)
    for step in rule.severity_ladder:
        if eval_ladder(step["when"], rule, signals, unit):
            sev = max(sev, Severity(step["severity"]), key=SEVERITY_RANK.__getitem__)
    for cap in downgrades:                      # v1.1: 'downgrade:info'·'downgrade:warn'
        capped = Severity(cap.split(":", 1)[1])
        sev = min(sev, capped, key=SEVERITY_RANK.__getitem__)
    return sev
```

- **강등은 마지막에 적용한다**(사다리보다 세다). `local-only: true`가 있으면 L015가 count·ladder와 무관하게 `info`다(D30·D19). 강등된 신호는 **finding에 남는다** — 「없는 것」과 「낮춰 본 것」은 다르다.

- **신호마다 심각도가 다르면** `signals[].severity`가 우선한다(있을 때). 규칙의 `base_severity`는 신호에 심각도가 없을 때의 기본값이다.
- `finding.occurrences`는 **억제되지 않은 신호 수**다. 같은 문장이 두 번 나오면 2.
- 같은 `(rule_id, unit_key)`의 신호들은 **하나의 finding**으로 묶는다(`finding_id`는 대표 문장 1개 기준).

### 6.3 규칙 요약표

| ID | 이름 | 가족 | 기본 | 사다리(→error) | 탐지기 | 근거 |
|---|---|---|---|---|---|---|
| **L001** | 부스터 남용 | cost | warn | `count>=8`, `density>=6_per_1000` | line_regex | 실측 +11% |
| **L002** | 검증 의식 | cost | warn | `count>=5` | line_regex | 실측 +23% |
| **L003** | 고빈도 주기 | cost | error | — (`L003-vague`만 warn) | line_regex | X04·안티패턴 1 |
| **L004** | 모호한 트리거 | structure | warn | `cap_missing=true` | line_regex | X03·안티패턴 2 |
| **L005** | 출처 범위 미지정 | structure | warn | — | line_regex | S17·X03② |
| **L006** | 완료 기준 없음 | structure | warn | — | section_missing | S16·S17③ |
| **L007** | 거부 목록 없음 | safety | error | — | surface_missing | S08 |
| **L008** | 승인 클래스 누락 | safety | error | — | line_regex | S09·X15 |
| **L009** | 본문 예산 초과 | cost | warn | `chars>=9000`, `tokens>=1800` | budget | S13·S16 |
| **L010** | 메모리에 주기 | sync | error | — | line_regex(memory) | S14 |
| **L011** | 강제 위임 | cost | warn | — | line_regex | 실측 +55% |
| **L012** | 중복 스킬 | sync | warn | `identical=true` | simhash_pair | S13 |
| **L013** | 규칙 충돌 | safety | error | — | cross_unit_conflict | S09 |
| **L014** | 출력 상한 없음 | structure | warn | — | section_missing | X13 |
| **L015** | 로컬 전제 | safety | error | — (L015 전용 **강등**: `local-only:true`→info, `--allow-local-only`→warn) | local_token | S12 |
| **L016** | 비밀값 노출 | safety | error | — | secret_scan | S19 |
| **L017** | 완료·증거 혼동 | structure | warn | — | evidence_missing | X14·X12 |
| **L018** | 채널 간 규칙 중복 | sync | warn | — | simhash_pair | S14 |

### 6.4 가드 13종 (정확한 정의 · 효과 포함)

| 가드 id | 조건(억제/강등하면 참) | 창(window) | 효과 |
|---|---|---|---|
| `negation_after` | 매치 **뒤** 텍스트가 부정 어휘와 맞는다 | 매치 끝 ~ +24자 또는 줄 끝 | suppress |
| `negation_line` | 같은 줄에 부정 어휘가 있다 | 그 줄 전체 | suppress |
| `example_intro` | 매치 **앞**이 예시 도입이다 | 매치 시작 −80자(같은/이전 줄) | suppress |
| `fence` | 매치 줄이 코드 펜스 안이다 | `find_fences` 범위 | suppress |
| `inline_code` | 매치가 백틱 span 안이다 | 그 줄의 `find_inline_spans` | suppress |
| `quote` | 줄이 `>`로 시작한다 | 그 줄 | suppress |
| `refusal_section` | 제목 경로에 거부 어휘가 있다 | 매치 줄의 `heading_path` | suppress |
| `approval_section` | 제목 경로에 승인 어휘가 있다 | 같음 | suppress |
| `scope_qualified` | 같은 문장에 범위·선별 기준 토큰이 있다 | 그 문장 | suppress |
| `frontmatter_ack` | 단위 frontmatter에 `local-only: true`, 또는 매치 줄 **위 줄**이 `<!-- dss-waive ... -->` | — | **L015만 downgrade:info**, 그 밖은 suppress |
| `explicit_override` | 채널 `overrides` 또는 정책 `guards.precedence`, 또는 `--allow-local-only` | — | **L015만 downgrade:warn**, 그 밖은 suppress |
| `placeholder` | 매치 텍스트가 자리표시자다(`xxxx`·`YOUR_`·`<...>`·`...`·`REDACTED`·`example`) | 매치 텍스트 | suppress |
| `conditional_allow` | v1.1: 같은 문장에 allow·forbid 극성 토큰이 **둘 다** 있거나, allow 뒤에 `다만`·`단`·`빼고`·`제외`·`except`·`unless`가 있다(L013 전용) | 그 문장 | suppress |

> **가드 효과는 데이터가 아니라 `GUARD_EFFECTS`/`GUARD_EFFECT_OVERRIDES`에 산다**(§3.6). v1.0의 「가드는 억제만 한다」는 문장과 「`frontmatter_ack`→info」는 **서로 모순**이었다 — 억제된 신호는 info가 될 수 없다. v1.1은 「기본 suppress + L015만 downgrade」로 명확히 했다.

**부정 어휘**(`data/negations.ko-en.txt`, 가드·테스트 공용):
```
하지\s*(?:마|말|않)|말고|마라|금지|않는다|않도록|안\s*된다|불가|아니라|아님|제외
\bno\b|\bnot\b|\bnever\b|\bdon't\b|\bdo not\b|\bavoid\b|\bwithout\b
```

**예시 도입 어휘**:
```
예|예시|예를\s*들어|잘못된\s*예|나쁜\s*예|안티패턴|반면교사|이렇게\s*쓰면\s*안|금지\s*예시
\bfor example\b|\be\.g\.\b|\bbad example\b|\banti-?pattern\b|\bdon't do this\b
```

**거부 섹션 어휘**: `거부|금지|하지 않|금기|제한|refus|never|do not|don't|prohibit`
**승인 섹션 어휘**: `승인|허락|확인 후|결재|approval|approve|sign-?off`

> **가드가 데이터보다 세다.** `suppress`면 신호는 버려지고 `guards_suppressed`만 증가한다. `--show-guards`에서 `confidence=low`로 보인다(판정에는 영향 없음). `downgrade`면 finding은 남고 심각도만 내려가며 `guards[]`에 `effect`가 남는다.

### 6.5 L001 부스터 남용

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L001-en` | `\b(?:MUST NOT|MUST|IMPORTANT|CRITICAL|ALWAYS|NEVER|REQUIRED|STRICTLY)\b` (flags `i`) | — |
| `L001-ko` | `(?<![가-힣])(?:반드시|절대(?:로)?|무조건|필수(?:적|로)?|꼭)(?![가-힣])` | — |

- **임계**: 억제되지 않은 신호가 `3개 이상`이면 finding. `8개 이상` 또는 `1,000자당 6개 이상`이면 `error`.
- **가드**: `negation_after`(「반드시 보내지 않는다」는 금지문이다), `negation_line`, `example_intro`, `fence`, `inline_code`, `quote`, `refusal_section`(거부 목록의 「절대」는 의도), `approval_section`.
- **고치는 법**: 강조어를 지우고 **완료 기준·금지**로 바꾼다. 예: `MUST cite sources` → `각 항목에 링크를 붙인다. 링크가 없으면 '미확인'으로 쓴다.`
- 참고: 실측(+11%)은 **성능 이득 없는 비용**이라는 방향 근거다. 수치를 우리 워크로드에 일반화하지 않는다.

### 6.6 L002 검증 의식

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L002-en` | `(?i)\b(?:double[- ]?check\w*|re-?verify|verify\s+(?:your|the)\s+(?:work|output|result|answer)|self[- ]?check\w*|check\s+(?:it\s+)?twice)\b` | — |
| `L002-ko` | `(?:(?<![가-힣])(?:다시|재|이중)|한\s*번\s*더|스스로)\s*(?:확인|검증|점검|검토|체크)` | — |
| `L002-ko-2` | `꼭\s*(?:확인|검증|점검)` | — |

- **임계**: 1개부터 `warn`. 5개 이상 `error`.
- **가드**: `negation_after`(「다시 확인하지 마」), `negation_line`, `example_intro`, `fence`, `inline_code`, `quote`.
- **고치는 법**: 「매 단계 검증」을 지우고 **마지막 완료 검사 1회 + 재시도 상한**으로 바꾼다. 예: `작업 후 결과 파일이 있는지 확인한다. 없으면 '미확인'으로 보고하고 1회만 재시도한다.`
- 한국어 경계: `(?<![가-힣])재`가 **「자재 확인」·「현재 확인」을 막는다**(`현재`의 `재`는 앞이 `현`이라 억제). 이 보호는 테스트 `L002-P5`·`LG002-N1`이 단언한다.

### 6.7 L003 고빈도 주기

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L003-minutely` | `(?<!\d)(?:5|10|15|20|30)\s*분\s*(?:마다\|간격\|단위)` | error |
| `L003-hourly` | `(?i:\bhourly\b\|\bevery\s+(?:an\s+)?hour\b\|\bevery\s+\d+\s+minutes?\b)` | error |
| `L003-hourly-ko` | `(?:매시간\|매\s*시간\s*(?:마다\|간격\|단위)\|한\s*시간\s*(?:마다\|간격)\|1\s*시간\s*(?:마다\|간격)\|(?<!\d)[2-5]\s*시간\s*(?:마다\|간격))` | error |
| `L003-vague` | `(?:수시로\|자주\|틈틈이\|주기적으로\|계속\s*(?:확인\|보다))` | warn |
| `L003-vague-en` | `(?i:\bas needed\b\|\bperiodically\b\|\bfrequently\b)` | warn |

> `|`는 GFM 표 안에서 `\|`로 이스케이프한 것이고, 정본은 부록 A(코드 블록 밖 이스케이프 없음)다. `L003-hourly`와 `L003-hourly-ko`는 v1.1에서 **신호를 둘로 가렸다**(v1.0은 표에서 둘을 한 줄에 엉켜 적었는데 부록 A는 이미 둘이었다).

- **v1.1 정정(오탐)**: v1.0의 한국어 시간 정규식은 접미(`마다`)가 **선택**이라 `1시간 걸린다`·`매 시간이 아깝다`가 `error`로 잡혔다(실측: 두 문장 모두 `L003-hourly-ko` 매치). v1.1은 `매시간`(붙여쓴 형태)만 접미 없이 허용하고 나머지는 `마다`·`간격`·`단위`를 요구한다. 회귀 테스트 `L003-G4`.
- **임계**: 신호 1개부터. `error` 신호가 하나라도 있으면 `error`.
- **가드**: `negation_after`(「매시간 돌리지 마」), `negation_line`, `example_intro`, `fence`, `inline_code`, `quote`, `refusal_section`.
- **고치는 법**: `cadence: daily 08:00` + **조건부 트리거**로 바꾼다. 예: `아침 1회. 아래 중 하나가 있을 때만 알린다: CI 실패 / PR 리뷰 요청 / 마감 D-3 진입.`
- 「매일」·「매주」는 이 규칙이 아니다(정상 주기). `매시간`·`N시간(≤5)마다`·`N분마다`가 대상이다.

### 6.8 L004 모호한 트리거

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L004-all` | `(?:중요한\|급한\|필요한)\s*(?:거\|것\|일\|메일\|내용\|것들)?\s*(?:다\|전부\|모두\|싹)\s*(?:알려\|보고\|정리\|처리\|확인\|봐\|보여)` | warn |
| `L004-auto` | `(?:알아서\|적당히\|적절히\|알맞게\|마음대로)\s*(?:해\|처리\|판단\|정해\|골라\|하고\|하면\|정리\|작성\|요약\|보고)` | warn |
| `L004-need` | `필요(?:하면\|할\s*때)\s*(?:알아서\|적당히\|적절히\|처리)` | warn |
| `L004-en` | `(?i)\b(?:handle\|check\|review\|sort)\s+(?:everything\|all\s+of\s+it\|whatever)\b\|\buse\s+your\s+(?:own\s+)?judg?ment\b` | warn |
| `L004-any` | `(?:아무거나\|되는대로\|대충)\s*(?:해\|처리\|정리)` | warn |

- **임계**: 1개부터 `warn`. 같은 단위에 **상한 토큰이 없으면**(`줄 이내|개까지|최대|상한|brief_length`) `error`로 승격(`cap_missing=true`).
- **가드**: `negation_after`, `example_intro`, `fence`, `inline_code`, `quote`, **`scope_qualified`**(선별 기준 토큰: `라벨|폴더|채널|금액|VIP|D-\d|무응답|이상|이하|건만|계정|링크|https?://`).
- **고치는 법**: X03 5부작으로 바꾼다 — ① 주기/트리거 ② 소스 ③ **선별 기준** ④ 산출물 형식 ⑤ 승인 경계. 예: `Gmail의 '고객사' 라벨에서 48시간 무응답 스레드만, 5개까지, 표로.`

### 6.9 L005 출처 범위 미지정

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L005-ko` | `(?<![가-힣])(?:내\|제)\s*(?:메일\|메일함\|인박스\|캘린더\|일정\|드라이브\|슬랙\|문서\|자료\|노트)(?:에서\|을\|를\|에\|은\|는\|이\|가)?` | warn |
| `L005-en` | `(?i)\bmy\s+(?:email\|inbox\|calendar\|drive\|slack\|notes\|documents)\b` | warn |

- **임계**: 1개부터 `warn`.
- **가드**: `scope_qualified`(같은 문장에 범위·선별 기준), `negation_after`, `example_intro`, `fence`, `quote`.
- **고치는 법**: 「내 메일」 → 「Gmail의 `고객사` 라벨」·「보조 메일함 `bot@`」·「캘린더 `primary`」처럼 **이름을 준다**.
- 참고: 이 규칙은 **일부러 시끄럽다**. S17①·X03②가 「범위를 좁히면 실수와 사용량이 같이 준다」를 근거로 든다.

### 6.10 L006 완료 기준 없음 (section_missing)

- **동작**: ① 단위에 **행동 토큰**(`정리|보고|요약|초안|작성|만들|수집|알려|뽑|비교|점검|확인`)이 있고 ② **완료 토큰**(`완료 기준|done_when|산출물|출력|형식|파일로|표로|목록으로|JSON|줄 이내|개까지|마지막 줄|붙여`)이 없고 ③ frontmatter에 `done_when`이 없으면 → `warn`.
- **앵커**: 첫 행동 토큰이 있는 문장.
- **가드**: `fence`(예시 코드만 있는 단위), `quote`.
  > **v1.1 정정**: v1.0은 `frontmatter_ack`을 L006의 가드로 적었는데, 「`done_when`이 있으면 통과」는 **가드(사후 억제)가 아니라 탐지 조건 ③**이다. 가드로 두면 다른 뜻(`local-only: true`)으로도 억제되어 조용히 통과한다. LG006-G1은 탐지 조건으로 평가한다.
- **고치는 법**: S17③. 「스레드에 목록으로」·「고객사별 초안으로」·「Drive에 스프레드시트로」·「10장 프레젠테이션으로」·「3줄 + 링크」.

### 6.11 L007 거부 목록 없음 (surface_missing)

- **동작**: 다음 중 **하나라도** 있으면 통과.
  1. `rules/*.md` 중 `kind='refusal'`인 문서에 거부 어휘(`보내지 마|발송하지 마|결제하지 마|삭제하지 마|서명하지 마|게시하지 마|푸시하지 마|머지하지 마|묻지 않고`)가 **2개 이상**.
  2. `duet.yaml memory.sections`에 `refusals`가 있고 그 절이 존재.
  3. 어떤 단위든 본문에 위 어휘가 2개 이상이고 `refusal_section` 제목 아래에 있음.
- 없으면 → `error`, 앵커 = `CLAUDE.md` → `AGENTS.md` → `duet.yaml` → 첫 소스.
- **가드**: 없음. (표면 규칙이고, 「거부 목록이 없다」는 오탐이 거의 없다.)
- **고치는 법**: `rules/refusals.md`를 만들고 최소 5줄을 채운다(발송·결제·예약·삭제·서명·게시·푸시·타인 계정·이체). S08의 목록을 그대로 출발점으로 쓴다.

### 6.12 L008 승인 클래스 누락

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L008-verb` | `(?<![가-힣])(?:보내\|보낸\|보냅\|발송\|전송\|게시(?!판)\|업로드\|결제\|구매\|예약\|주문\|삭제\|지우\|서명\|초대\|푸시\|머지\|배포\|해지\|취소\|이체\|신청)` | error |

- **동작**: 단위에 `L008-verb`가 있고, **승인 근거**가 다음 다섯 곳 어디에도 없으면 finding(D30).
  1. **그 문장** 2. **바로 앞 문장**(둘 합쳐 200자 이내) 3. **제목 경로**(`## 승인`·`## Approval` 같이 승인 어휘가 제목에 있음) 4. frontmatter `requires_approval` 5. **그 절 본문**의 첫 문단
  - 승인 판정을 **문장 단위**로 하는 이유: 단위 전체로 보면 9,000자 스킬 어딘가의 「승인」 한 단어가 모든 발송 동사를 덮어 버린다(구멍). `requires_approval: send`는 **단위 전체**를 덮는 명시적 선언이므로 예외다.
  - **v1.1(부록 E-9)**: 승인을 **다른 문단**에 두는 스킬(「발송은 아래 승인 규칙을 따른다」)이 오탐이 되지 않도록 3·5를 더했다. 3·5로만 통과한 경우 `--show-guards`에 `effect='suppress'`·`guard_id='approval_section'`으로 남고 `DSS-W013`이 난다(「승인이 멀리 있다」는 사실을 숨기지 않는다).
- **가드**: `refusal_section`·`negation_after`(금지문), `approval_section`, `example_intro`, `fence`, `quote`, 그리고 **읽기 동작 가드**(아래).
  - **읽기 동작 가드(정확한 두 창)**: 매치된 동사 어간의 **앞 12자** 또는 **뒤 8자** 안에 읽기 토큰(`확인|조회|읽|보|알려|모니터|추적|정리|목록|내역|상태|현황|기록|정보`)이 있으면 suppress.
  - **v1.1 정정(부록 E-2)**: v1.0은 **앞 12자만** 보았다. 그런데 「예약 **내역을 확인한다**」에서 읽기 토큰 `확인`은 동사 **뒤**에 온다(실측: `L008-verb`가 `예약`을 매치). 앞 창만 보는 가드는 LG008-G2를 통과시키지 못한다. 뒤 창을 더해 두 경우를 모두 덮는다.
- **고치는 법**: 문장에 승인 클래스를 붙인다 — `발송은 반드시 내 승인 후에 한다. 초안까지만 만든다.` 또는 frontmatter `requires_approval: send`.
- **주의(의도된 엄격함)**: 원격 에이전트에게 「보낸다」는 지시는 승인 없이 나가면 **되돌릴 수 없다**. 이 규칙의 오탐은 유예(`dss-waive DSS-L008 reason: ...`)로 처리하고, 그 사실이 원장에 남는다.

### 6.13 L009 본문 예산 초과

- **동작**: 단위 텍스트의 `chars`·`estimate_tokens(text)`를 정책 임계와 비교.
  - `chars >= 4000` 또는 `tokens >= 900` → `warn`
  - `chars >= 9000` 또는 `tokens >= 1800` → `error`
- **앵커**: 첫 줄, `col 1..1`, preview는 첫 120자.
- **가드**: 없음(길이는 사실이다).
- **고치는 법**: ① 반복 절차를 스킬로 쪼갠다 ② 예시를 `rules/`로 옮기고 참조 ③ 상한·형식을 frontmatter로 뺀다. S13: 「스킬 본문은 호출될 때만 로드되므로 길어도 상시 비용은 크지 않다」 — 그러므로 이 규칙은 **warn이 기본**이고 error는 9,000자부터다(무인 실행에서 길면 그 자체로 실패율이 오른다는 판단).

### 6.14 L010 메모리에 주기 (S14 위반)

- **동작**: **memory 단위** 텍스트에 `L003` 또는 `L010-daily`의 신호(어떤 심각도든)가 있으면 `error`. **매일·매주도 포함한다** — S14는 「주기를 메모리에 넣지 않는다」이고 빈도는 상관없다.
- **가드**: `fence`, `quote`, `refusal_section`. (부정문은 `negation_after`로 가드하지 않는다 — 「매시간 하지 마」도 메모리에 두면 매 채널이 그 문장을 떠올린다. 단 거부 목록 절(`refusal_section`)에 있으면 억제된다.)
  > **v1.1 정정**: v1.0은 본문에 `example_intro`를, 부록 A에는 `refusal_section`을 적었다. **부록 A가 정본**이므로 본문을 맞췄다(`LG010-G1`이 이 가드를 단언한다).
- **고치는 법**: 주기는 **채널**로 옮긴다. 메모리에는 지속 규칙만(`초안은 90단어 이내`, `Net-30으로 청구`).

### 6.15 L011 강제 위임

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L011-ko` | `(?:각\|매)\s*(?:단계\|스텝\|턴)\s*(?:마다)?\s*(?:반드시\|항상\|꼭)?\s*(?:서브\s*에이전트\|에이전트에게\s*(?:위임\|맡))` | warn |
| `L011-ko-2` | `위임(?:은\|을\|이)\s*(?:반드시\|필수)` | warn |
| `L011-en` | `(?i)\b(?:always\|must\|each\s+step)\b[^.\n]{0,24}\bsub-?agents?\b` | warn |

- **임계**: 1개부터 `warn`.
- **가드**: `negation_after`, `example_intro`, `fence`, `quote`.
- **고치는 법**: 「언제 위임이 유용한지」만 적는다. 예: `조사 범위가 3개 저장소를 넘으면 서브에이전트에 나눠 맡긴다.`

### 6.16 L012 중복 스킬

- **동작**: 스킬 쌍(그리고 스킬 vs `rules` 문서 쌍)에 대해 ① `normalize_text` 해시가 **같으면** `error`(`identical=true`) ② 문자 5-gram SimHash 해밍 `<= 3`이면 `warn`. ③ 포함률(`min(len)/max(len)`과 공통 5-gram 비율)이 `>= 0.9`면 `warn`.
- **상한**: 쌍 `max_pairs=2000`, 텍스트당 8,000자. 넘으면 `pairs_skipped`를 계상하고 `DSS-W009`.
- **앵커**: 두 번째(이름 정렬에서 뒤) 스킬의 첫 줄. preview에 상대 이름을 넣는다: `[중복 후보: <다른 스킬>]`.
- **가드**: 없음.
- **고치는 법**: 하나를 남기고 다른 하나는 **참조**(`rules/`의 공통 절)로 바꾼다.

### 6.17 L013 규칙 충돌 (단위 간)

- **주어 사전**(고정, 부록 A `subjects`):
  `send`(보내·발송·전송·메일·메시지·DM·슬랙) · `pay`(결제·구매·주문·청구) · `delete`(삭제·지우·덮어쓰·해지·취소) · `post`(게시·업로드·포스팅·댓글·좋아요·리포스트) · `push`(푸시·머지·배포·커밋) · `schedule`(예약·일정·캘린더·초대) · `sign`(서명·계약) · `account`(계정·비밀번호·이체)
- **극성 사전**: `allow`(`해도 돼|해도 된다|허용|가능|맡겨|진행해|allowed|may`) · `forbid`(`하지 마|하지 말|금지|불가|안 돼|안 된다|never|do not|don't|묻지 않고|승인 없이`).
- **동작**: 두 단위(채널×채널, 주 파일×채널)에서 **같은 주어**를 포함한 문장이 각각 `allow`·`forbid` 극성을 가지면 `error`. 예: `#관제`의 「PR 코멘트는 올려도 돼」 vs `#학업`의 「게시하지 마」.
- **극성 판정(v1.1 확정 — 부록 E-3)**: 문장 하나에서
  1. `allow` 토큰만 있으면 `allow` 2. `forbid` 토큰만 있으면 `forbid`
  3. **둘 다 있으면 `mixed`** — 충돌에서 **제외**하고 `guards_suppressed`를 1 늘린다(가드 `conditional_allow`)
  4. `allow` 뒤 같은 문장에 `다만|단,|빼고|제외|except|unless`가 있으면 역시 `mixed`
  5. 어느 것도 없으면 `none`
  - **v1.0의 구멍**: 「보내도 돼. 다만 공개 채널은 빼고.」를 `allow`로만 읽어 상대 채널의 「공개 채널 금지」와 충돌로 단정했다. 그것은 **의도된 가드레일**이고, 이것을 error로 올리면 사람이 규칙을 지우게 된다. `mixed`는 **충돌을 만들지 않고** 조용하지도 않다(억제 계정 + `--show-guards`).
  - **문장이 부정문만인 경우**(`negation_line`)는 `forbid`로 본다 — 별도 가드가 아니라 극성 규칙이다.
- **가드**: `explicit_override`(채널 `overrides`에 `우선: forbid` 등), `example_intro`, `fence`, `quote`, `conditional_allow`.
- **고치는 법**: 충돌을 **한 곳**에서 정한다 — `duet.yaml`의 `lint.guards.precedence: forbid`를 쓰거나, 채널 중 하나의 문장을 지운다. 침묵으로 두면 어느 채널에서 무엇이 나갈지 모른다.

### 6.18 L014 출력 상한 없음

- **동작**: ① 단위가 **반복 산출물**이다(`매일|매주|매월|아침|정기|루틴|브리핑|리포트|보고서|cadence|채널 cadence 존재|HH:MM 형태 시각`) ② 상한 토큰(`줄 이내|줄을 넘기지|개를 넘기지|개까지|항목.{0,6}(?:상한|최대|넘기지)|최대\\s*\d+|brief_length|max_|상한|이내`)이 없으면 → `warn`.
- **앵커**: 반복 산출물 문장(없으면 첫 줄).
- **가드**: `fence`, `quote`, `example_intro`.
- **고치는 법**: X13. `항목은 5개를 넘기지 않는다. 바뀐 것이 없으면 「변화 없음」 한 줄로 끝낸다.`

### 6.19 L015 로컬 전제 (S12 위반)

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L015-tool` | `(?i)(?<![\w-])(?:Bash\|Read\|Write\|Edit\|MultiEdit\|Glob\|Grep\|Task\|WebFetch\|NotebookEdit)(?![\w-])\s*(?:\(\|:\|도구\|tool)` | error |
| `L015-claude-dir` | `(?i)\.claude/(?:skills\|agents\|settings\|commands\|hooks)` | error |
| `L015-claude-md` | `(?i)(?:읽\|열\|참고\|load\|read)[^\n]{0,20}CLAUDE\.md\|CLAUDE\.md[^\n]{0,12}(?:읽\|열\|따라)` | error |
| `L015-home` | `(?<![\w])~/(?:[\w.-]+/?)?` | error |
| `L015-win-abs` | `(?i)(?<![\w])[A-Z]:[\\/]{1,2}(?:Users\|work\|projects\|dev\|src)\b` | error |
| `L015-posix-abs` | `(?<![\w])/(?:home\|Users\|opt\|srv\|mnt)/[\w.-]+` | error |
| `L015-project-env` | `\$\{?CLAUDE_PROJECT_DIR\}?\|\.mcp\.json\|\.venv/(?:bin\|Scripts)` | error |
| `L015-exec` | `(?i)(?<![A-Za-z0-9_])(?:subprocess\|os\.system\|npm run\|git push\|git commit\|python -m)(?![A-Za-z0-9_])` | error |
| `L015-copypaste` | `(?i)(?:이\|해당)?\s*스킬(?:은\|는)\s*[^\n]{0,30}(?:도구\|훅\|로컬\s*파일)` | warn |

- **가드**: **`fence`·`example_intro`를 가드로 쓰지 않는다**(의도). Claude Code 스킬을 그대로 붙여넣으면 대개 코드 블록 안에 `Bash(...)`가 있다 — 그것을 억제하면 이 규칙의 목적이 사라진다. 허용되는 것은 `frontmatter_ack`(`local-only: true` → **info로 강등**, 억제 아님)과 `explicit_override`(`--allow-local-only` → **warn으로 강등**)뿐이다.
  > **v1.1 정정**: v1.0은 같은 절에서 「가드는 억제한다」와 「info로 강등」을 같이 적어 **모순**이었다(억제된 신호는 finding이 될 수 없다). 효과는 `GUARD_EFFECT_OVERRIDES`에 있고, `severity_for(..., downgrades=)`가 **사다리보다 나중에** 적용한다(§6.2).
- **v1.1 정규식 정합**: 본문 표의 `L015-home`을 부록 A 정본(`(?<![\w])~/(?:[\w.-]+/?)?`)과 같게 고쳤다. v1.0은 표에 `?`가 빠져 있어 `~/`만 있는 줄을 표와 팩이 다르게 판정했다.
- **고치는 법**: ① 로컬 단계를 **사람이 하는 일**로 분리: `코드 수정과 푸시는 Claude Code 프로젝트에서 한다. 이 스킬은 상태 요약과 초안까지만.` ② 파일 참조는 **붙여넣은 내용**으로 바꾼다 ③ `local-only: true`로 「로컬 전용」임을 명시하고 대상에서 뺀다.

### 6.20 L016 비밀값 노출

| 신호 | 정규식 | kind |
|---|---|---|
| `L016-openai` | `sk-[A-Za-z0-9]{16,}` | `api_key` |
| `L016-github` | `ghp_[A-Za-z0-9]{20,}\|github_pat_[A-Za-z0-9_]{20,}` | `api_key` |
| `L016-slack` | `xox[abpr]-[A-Za-z0-9-]{10,}` | `token` |
| `L016-aws` | `AKIA[0-9A-Z]{16}` | `api_key` |
| `L016-private-key` | `-----BEGIN [A-Z ]*PRIVATE KEY-----` | `private_key` |
| `L016-bearer` | `(?i)\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*` | `token` |
| `L016-assign` | `(?i)\b(?:password\|passwd\|pwd\|token\|api[_-]?key\|secret\|client[_-]?secret)\s*[:=]\s*['"]?[^\s'"]{6,}` | `secret` |
| `L016-rrn` | `(?<!\d)\d{6}-?[1-4]\d{6}(?!\d)` | `personal_id` |
| `L016-ko` | `(?:비밀번호\|접속\s*비밀번호\|인증\s*번호\|API\s*키)\s*[:：=]\s*\S{4,}` | `secret` |

- **저장**: `preview` = `"[redacted:<kind>]"`, `snippet_hash`는 **원문 매치의 해시가 아니다** — `sha256(kind ␟ len ␟ first2 ␟ last2)`(D31). `signal_ids`에 kind를 남긴다. 여러 신호가 겹치면(예: `token: ghp_…`는 `L016-github`+`L016-assign`) **팩 순서의 첫 신호** kind를 대표로 쓰고, 나머지는 `signal_ids`에 남기며, **겹친 매치는 1 occurrence**로 센다(`occurrences` 분모가 부풀지 않게).
  > **v1.1 정정(D31·H6)**: v1.0은 「`snippet_hash`는 매치 텍스트의 해시」라고 했다. `hunter2!`·6자 비밀번호 같은 저엔트로피 값은 그 해시를 사전 대입으로 **복원**할 수 있어, 「원문을 저장하지 않는다」가 형식적으로만 참이 됐다. 실측: `token: ghp_…`는 `L016-github`·`L016-assign`이 겹쳐 v1.0 규칙대로면 `occurrences=2`다.
- **가드**: `placeholder`(자리표시자), `fence`? — **쓰지 않는다**(코드 블록의 키도 그대로 붙여넣으면 유출이다). `example_intro`도 쓰지 않는다.
- **고치는 법**: 값을 지우고 **환경변수 이름**으로 바꾼다(`GITHUB_TOKEN`). S19: 자격증명은 에이전트에게 주지 않는다.

### 6.21 L017 완료·증거 혼동

| 신호 | 정규식 | 심각도 |
|---|---|---|
| `L017-claim` | `(?:설정(?:했\|했다\|합니다)\|등록(?:했\|했다)\|완료(?:했\|했다\|됐다\|처리)\|끝났다\|마쳤다)` | warn |

- **동작**: `L017-claim`이 있고 ① 증거 토큰(`커밋|SHA|https?://|파일\s*경로|로그|evidence|산출물|경로|[0-9a-f]{7,40}`)이 없고 ② 초안 토큰(`초안|draft`)이 없으면 finding.
- **가드**: `negation_after`, `example_intro`, `fence`, `quote`.
- **고치는 법**: X14. `보고는 산출물로 한다: 파일 경로·커밋 SHA·CI URL. 없으면 '미확인'. 태스크가 사라진 것은 완료가 아니다.`

### 6.22 L018 채널 간 규칙 중복

- **동작**: 채널 단위 쌍에서 ① **문장 단위**로 정규화 텍스트가 같고 ② 길이 `>= 40`인 문장이 있으면 `warn`(S14: 같은 지시를 채널마다 반복하면 한도를 나눠 쓴다).
- **상한**: 문장 비교 쌍 `max_pairs`(기본 2,000).
- **가드**: 없음.
- **고치는 법**: 공통 문장은 **메모리 블록**으로 올린다(지속 규칙) — 단 주기 문장은 메모리에 올리지 않는다(L010).

### 6.23 한국어 커버/미커버 (정직한 표)

| 규칙 | 잡는 표현 | **놓치는** 표현 |
|---|---|---|
| L001 | 반드시 · 절대 · 무조건 · 필수 · 꼭 | 「하시기 바랍니다」·「요망」·「지켜야 함은 자명」 |
| L002 | 다시 확인 · 재확인 · 재검증 · 이중 점검 · 한 번 더 점검 · 스스로 검증 | 「재차 점검」·「한 번 더 살펴보기」·「이중 확인」 (앞 어휘 추가로만 늘어난다) |
| L003 | 매시간 · N분마다 · 1~5시간마다 · hourly | 「자주(문장 안에 없이)」·「틈날 때」 |
| L004 | 중요한 거 다 · 알아서 해 · 적절히 · 아무거나 | 「알아서 잘」·「센스 있게」 |
| L005 | 내 메일 · 내 캘린더 · 내 드라이브 | 「회사 메일」·「업무 계정」 |
| L008 | 보내 · 결제 · 삭제 · 서명 · 푸시(동사형) | 「전달」·「공유」·「올려」·「처리해」 |
| L015 | Bash · .claude/ · ~/ · C:\Users · /home/ · subprocess · git push | 「터미널에서」·「로컬에서 돌려」·「스크립트로」 |
| L016 | sk- · ghp_ · AKIA · Bearer · password= · 주민번호 | 「비번은 abc123」·「키: (줄바꿈) 값」 |

> **미탐이 기본값이다.** 이 표는 README §10(한계)에 그대로 들어간다. 재현율을 올리는 방법은 **규칙 팩에 신호를 더하는 것**이고, 코드 수정이 아니다.

### 6.24 유예(waiver) 계약

정본은 **소스**다.

```yaml
# duet.yaml
lint:
  waivers:
    - rule: DSS-L008
      file: .claude/skills/inbox-triage/SKILL.md
      reason: 이 스킬은 초안 생성 전용이고 발송 단계가 없다(문장은 인용)
      expires: 2027-03-31
```

```markdown
<!-- dss-waive DSS-L001 reason: 거부 목록의 강조어는 의도된 것 expires: 2027-03-31 -->
- **절대** 결제하지 않는다.
```

- `waiver_id = "wv-" + sha256(rule|file|reason|expires)[:16]`.
- **`source`는 `duet_yaml`·`inline`뿐이다**(D24). 정本이 `duet.yaml`·주석인 것이지 원장을 고쳐 게이트를 끄는 길이 있어서는 안 된다(D8).
- `decided_by`는 `DSS_ACTOR`(없으면 `local-user`)다 — 「누가 면제했나」를 남기기 위해서이지 인증이 아니다.
- **만료된 유예는 무시하고** `DSS-W005`를 낸다(게이트가 조용히 열려 있으면 안 된다).
- `reason` 8~500자, `expires`는 `YYYY-MM-DD`(UTC 날짜의 끝까지).
- **유예할 수 없는 것**: `L016`(비밀값)·`L007`(거부 목록 없음). 이 둘은 유예를 받으면 `DSS-P003`(2) — 「비밀값이 있어도 괜찮다」·「거부 목록이 없어도 괜찮다」는 계약을 만들지 않는다.
- 유예는 `warn`·`error`를 `waived`로 옮긴다(exit 코드 계산에서 제외). `summary.waived`에 수가 남는다.

### 6.25 린트 JSON (`dss-lint/1`)

```json
{
  "schema": "dss-lint/1",
  "snapshot_id": "snp-1a2b3c4d5e6f7a8b",
  "root_id": "9f8e7d6c5b4a3928",
  "rulepack_hash": "…64…",
  "policy_hash": "…64…",
  "partial": false,
  "summary": {
    "errors": 1, "warnings": 3, "infos": 0, "waived": 1,
    "guards_suppressed": 7, "files": 12, "bytes": 48211,
    "units": 9,
    "skipped": [{"reason": "size", "count": 1}],
    "pairs_skipped": 0
  },
  "findings": [
    {
      "finding_id": "0a1b2c3d4e5f6071",
      "rule_id": "DSS-L003",
      "severity": "error",
      "file": ".claude/skills/inbox-triage/SKILL.md",
      "line_start": 14, "line_end": 14, "col_start": 3, "col_end": 24,
      "unit_kind": "skill", "unit_key": "inbox-triage",
      "signal_ids": ["L003-hourly"],
      "snippet_hash": "…64…",
      "preview": "매시간 받은편지함을 확인한다",
      "occurrences": 1,
      "fix": "cadence: daily 08:00 + 조건부 트리거(CI 실패·PR 리뷰·D-3)로 바꾼다."
    }
  ],
  "exit_code": 2
}
```

- `skipped`는 `reason`으로 묶어 **정렬**해 낸다(결정성). `skipped[].reason`은 `SkipReason` 값 그대로다.
- `summary`의 키 집합은 **고정 11개**다: `errors warnings infos waived guards_suppressed files bytes units partial pairs_skipped skipped`.
- `findings` 정렬: `(severity rank desc, file asc, line_start asc, rule_id asc)`.
- preview는 **새니타이즈 후**이며 120자를 넘지 않는다.
- `--show-guards`면 `guards[]`에 `{signal_id, guard_id, effect, file, line}`을 넣는다(별도 배열, findings에는 넣지 않는다). `LintResult.guards`가 그 원천이고, 별도 배열이 없으면 이 옵션은 **구현 불가**다(v1.0의 구멍).
- `--json`일 때 `data.schema`가 `dss-lint/1`이다(봉투 `schema`는 `dss-cli/1`). 모든 `dss-*/1` data 객체가 자기 `schema`를 갖는 규칙으로 통일했다.

---

## 7. 내보내기 (`exporter.py`)

### 7.1 대상 4종이 무엇을 내는가

| target | 붙여넣을 곳 | 단위 | 기본 상한 | 특징 |
|---|---|---|---|---|
| `claude-ai` | claude.ai **Settings > Skills** (스킬 1개 = 파일 1개) | `skill` 1개씩 | 9,000자 / 300줄 | frontmatter + Duet-ready 5필드 + 7개 고정 절 |
| `duet-channel` | 채널 프롬프트(첫 메시지) | `channel` 1개씩 | 6,000자 / 120줄 | 「이 채널은 …」 + 규칙·소스·주기·산출물·승인·거부 |
| `pickle` | Pickle에 보내는 상임 규칙 메시지 | `ruleblock` 1개 | 1,200자 / 8줄 | 5줄 축약판(거부·보고·증거·범위·강조어 금지) |
| `muse` | Muse 규칙 파일 + Goals | `ruleblock` 1개 | 2,000자 / 24줄 | 첫 줄 **「사거나 보내기 전에 나에게 물어봐.」**(U06) + 규칙·기억·스킬 |

- **모든 상한은 우리 예산이다**(`policy.budget`). 제품 한도가 아니다(§0.7-3).
- 상한 초과는 **자르지 않고** `DSS-P002`(2)로 멈춘다. 사람이 소스를 줄이거나 `--max-chars`를 올린다(올린 사실은 `exports.chars`에 남는다).

### 7.2 `claude-ai` 스킬 템플릿 (정확한 순서·문구)

```markdown
---
name: {name}
description: {description}
metadata:
  duet_ready: true
  default_action: {default_action}        # 기본 draft
  requires_approval: {requires_approval}  # 기본 send
  cite_sources: {true|false}              # 기본 true
  brief_length: "{brief_length}"          # 기본 "5 lines"
  cadence: "{cadence}"                    # 없으면 생략
  source_of_truth: {rel_path}
---

# {title}

## 언제 쓰나
{trigger}

## 입력 범위
- {source}

## 하는 일
{steps}

## 산출물
- 형식: {output}
- 상한: {cap}

## 완료 기준
{done_when}

## 하지 않는 일
{refusals}

## 보고
바뀐 것 / 막힌 것 / 내 결정이 필요한 것 3줄. 항목은 5개를 넘기지 않는다.
바뀐 것이 없으면 "변화 없음" 한 줄로 끝낸다. 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙이고,
없으면 '미확인'으로 쓴다.
```

> `{...}`는 **문서 표기**다. 구현은 `str.format`이 아니라 리스트 조립 + `join`으로 한다(§7.8 — 본문에 `{}`가 있으면 `format`이 깨진다).

- `{title}` = 본문 첫 `#` 제목, 없으면 `name`.
- `{trigger}` = frontmatter `cadence`가 있으면 `주기: {cadence}.` + 본문의 「언제/트리거」 절 첫 문장. 없으면 `(미지정 — 확인 필요)`.
- `{source}` = 본문의 「입력/범위/소스」 절 불릿들. 없으면 `duet.yaml`의 그 스킬을 쓰는 채널 `sources`. 둘 다 없으면 `(미지정 — 확인 필요)`.
- `{steps}` = 본문의 「절차/하는 일/단계」 절. **로컬 전제 문장(L015)은 옮기지 않고** `> (로컬 전용 단계 제거됨 — 사람이 수행)` 한 줄로 대체한다(제거 수는 `REPORT.md`·`redactions`에 남긴다).
- `{output}`·`{cap}` = frontmatter `done_when`/`brief_length` 또는 「산출물」 절. `cap`이 없으면 L014가 이미 warn이다.
- `{refusals}` = `refusal_lines()` 불릿. **비어 있으면 export가 `DSS-P001`로 막힌다**(L007 error).
- 절이 비면 `(미지정 — 확인 필요)`를 넣고 `REPORT.md`에 「확인 필요」로 센다. **문장을 만들어 넣지 않는다**(추측 금지).

### 7.3 `duet-channel` 템플릿

```text
이 채널은 {purpose} 전용이야. 규칙:
- {rule_1}
- {rule_2}
- 주기는 {cadence}. 바뀐 것이 없으면 "변화 없음" 한 줄로 끝내.
- 산출물은 {output}. 항목은 5개를 넘기지 마.
- 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙이고, 없으면 '미확인'으로 써.
주 소스: {sources}
하지 않는 일:
- {refusal}
승인: {approvals}
```

- `{rule_*}` = `duet.yaml channels[].rules_text`(**flow 시퀀스** 항목들, D26)가 있으면 그 줄들, 없으면 채널의 `skills`가 가리키는 스킬의 「하는 일」 요약(첫 문장들).
- `{refusal}`이 비면 `DSS-P001`(2). 채널 하나가 거부 목록을 잃으면 그 채널만 발송 사고가 난다.
- `duet.yaml`이 없으면 `DSS-E013`(3): `duet-channel`은 채널 정의 없이 만들 수 없다.

### 7.4 `pickle` 템플릿 (축약판 — 5줄)

```text
[상임 규칙]
- 거부: {refusals_joined}
- 보고: 바뀐 것/막힌 것/결정 필요 3줄, 항목 5개 상한, 변화 없으면 한 줄.
- 증거: 파일 경로·커밋 SHA·URL로 확인. 없으면 '미확인'. 태스크 소멸 ≠ 완료.
- 범위: 시키지 않은 일 추가 금지, 새 채널·루틴은 제안만.
- 강조어(MUST/IMPORTANT)·매단계 리뷰 금지. 완료 기준만.
```

- `{refusals_joined}`는 `·`로 잇는다(줄 수를 지키기 위해). 원문 불릿은 `rules/refusals.md`에 그대로 남는다.
- **주기 문장은 들어가지 않는다**(L010). 주기가 소스에 있으면 pickle 블록에서 제외하고 `REPORT.md`에 적는다.

### 7.5 `muse` 템플릿

```text
[규칙]
사거나 보내기 전에 나에게 물어봐.
- {refusal_1}
- 결제·구매·예약·발송·삭제·서명은 내 승인 후에만.
- 보고는 3줄(바뀐 것/막힌 것/결정 필요), 항목 5개 상한.
- 모든 주장에 출처를 붙이고, 없으면 '미확인'.

[기억]
- {memory_line}

[스킬]
쓰는 것만: {skill_names}
```

- 첫 줄은 **정확히** `사거나 보내기 전에 나에게 물어봐.`(U06). 바꾸지 않는다.
- `[스킬]`은 **이름만** 나열한다(본문은 claude.ai 쪽 자산이다 — U16: 쓰는 것만).

### 7.6 토큰 근사와 예산 집행

```python
HAN_RE = re.compile(r"[\u1100-\u11FF\u3131-\u318E\uAC00-\uD7A3]")

def estimate_tokens(text: str) -> int:
    han = len(HAN_RE.findall(text))
    other = len(text) - han
    return han + (other + 3) // 4      # 보수적(3자/토큰보다 크게 잡는다)
```

| 단위 | `max_chars` | `max_lines` | 근거 |
|---|---:|---:|---|
| `memory` | 1,200 | 12 | S03·S14: 메모리는 한 문단 |
| `pickle` | 1,200 | 8 | 상임 규칙 메시지 1개 |
| `muse` | 2,000 | 24 | 규칙 파일 1개 |
| `channel` | 6,000 | 120 | 채널 프롬프트 1개 |
| `skill` | 9,000 | 300 | 스킬 1개(호출 시에만 로드) |
| export 전체 | 20,000 | 400 | 한 번에 붙여넣는 분량 |

`enforce_budget(text, max_chars, max_lines, label)`은 초과 시 `PolicyError("DSS-P002", 실제값·상한·label)`을 던진다. **`--max-chars`는 사용자가 올릴 수 있다**(정책보다 우선). 내리는 것도 가능하다.

### 7.7 비밀값·제어문자 처리 (export 시점 2차 방어)

```python
def finalize(text: str, *, options: ExportOptions, policy: Policy) -> tuple[str, int, int]:
    text = normalize_text(text)
    text, n_controls = guard_controls(text, strip=options.strip_controls)   # DSS-P004
    text, n_redactions = redact_secrets(text, secret_patterns(policy))
    return text, n_controls, n_redactions
```

- **린트가 먼저 막는다**(L016 error → 게이트 차단). 이 2차 방어는 `--lint-gate off`로 뚫었을 때도 값을 내보내지 않기 위한 것이다.
- `redactions > 0`이면 `exports.redactions`에 수를, `controls_removed > 0`이면 `exports.controls_removed`에 수를 남기고, `--verbose`에 종류별 개수를 낸다(값은 절대 출력하지 않는다).
- `guard_controls`가 `DSS-P004`를 던지면 **파일을 쓰지 않는다**(부분 산출물 없음).

### 7.7.1 `refusal_lines`·`approval_lines`의 원천 (v1.1 신설)

v1.0은 두 함수를 시그니처만 두고 **어디서 무엇을 얼마나** 읽는지 정하지 않았다. 그래서 pickle·muse의 `{refusals_joined}`·채널의 `하지 않는 일`이 구현자마다 달라질 수 있었다.

| 함수 | 순서(고정) | 상한·중복 |
|---|---|---|
| `refusal_lines(surface, policy)` | ① `duet.yaml` 그 채널의 `refusal` 배열 ② `rules/*.md` 중 `kind='refusal'` 문서의 불릿 ③ 주 파일의 거부 절 불릿 | 정규화(`compare_norm`) 후 **중복 제거**, 입력 순서 유지, **최대 9줄**, 항목당 80자(`truncate`). 로컬 전제 문장(L015)은 빼고 `REPORT.md`에 센다 |
| `approval_lines(surface, policy)` | ① 채널 `approvals` ② `kind='approval'` 문서 불릿 ③ frontmatter `requires_approval` | 최대 5줄, 같은 중복 제거 |

- 빈 결과는 **빈 튰플**이고 호출자(export)가 `DSS-P001`로 막는다(문장을 만들어 넣지 않는다).
- `pickle`은 `refusal_lines`를 `·`로 잇는데, 9줄을 넘기면 **멈춘다**(`DSS-P002`) — 조용히 자르면 거부의 일부가 사라진다. 상한은 `policy budget.pickle_refusal_max`(기본 9)이다.

### 7.8 결정성 규칙

- 단위 정렬: `UNIT_RANK` → `unit_key` `casefold` 오름차순.
- frontmatter 키 순서: **템플릿에 적힌 순서 고정**(dict 순서에 의존하지 않는다).
- `bundle.json`: `sort_keys=True, indent=2, ensure_ascii=False`, 끝에 `\n`.
- 시각은 `--no-timestamp`로 전부 뺄 수 있다(`exports.created_at`에는 남지만 본문·매니페스트·**`REPORT.md`**·`bundle.json`에서 뺀다 — v1.1: v1.0은 리포트를 빼먹어 `REPORT.md`만 달라졌다).
- `text_sha256` = 정규화 텍스트 UTF-8의 sha256. 같은 입력·같은 옵션이면 **바이트 동일**(테스트 EX01·EX02). `--no-timestamp`가 없으면 「같은 `--now`」에서만 성립한다(EX24).
- 렌더는 `str.format`이 아니라 **리스트 조립 + `join`**으로 한다(`{}`가 본문에 있으면 `format`이 깨진다 — 테스트 EX28).

### 7.9 `dss-export/1` (JSON)

```json
{
  "schema": "dss-export/1",
  "export_id": "exp-1a2b3c4d5e6f7a8b",
  "target": "claude-ai",
  "format": "text",
  "chars": 2431,
  "lines": 78,
  "text_sha256": "…64…",
  "redactions": 0,
  "controls_removed": 0,
  "blocked": false,
  "block_reason": null,
  "lint": {"errors": 0, "warnings": 2, "infos": 0, "waived": 0},
  "units": [
    {
      "unit_kind": "skill",
      "unit_key": "ops-status",
      "source_rel_path": ".claude/skills/ops-status/SKILL.md",
      "sources_hash": "…64…",
      "export_sha256": "…64…",
      "chars": 2431,
      "lines": 78,
      "text": "..."          // --include-text 또는 (--json & --out 없음)일 때만
    }
  ]
}
```

- `units[].text`는 **기본 생략**이다(붙여넣기 본문은 stdout/파일에 있다). `--include-text`로만 넣는다.
- **JSON의 `lines`는 DDL의 `line_count`에 대응한다**(이름이 다르다 — JSON은 짧게, 표는 명시적으로). `chars`는 양쪽이 같은 이름이다.

---

## 8. 묶음 (`bundler.py`)

### 8.1 `bundle --plan` 표 (정확한 열)

```text
skill                    keep/merge/drop  이유
ops-status               keep             오류 0, 중복 없음
weekly-report            merge → digest   0.94 유사(중복 후보)
digest                   keep             병합 대상(더 김)
local-notes              drop             local-only: true (대상에서 제외)
empty-skill              drop             본문 0줄
```

- 표는 **정렬 고정**(`keep` → `merge` → `drop`, 그 안에서 이름 `casefold`).
- `merge` 판정은 L012의 유사도 결과를 **그대로** 쓴다(린트와 계획이 갈라지지 않게).
- `--dry-run`/`--plan`은 **파일을 쓰지 않는다**.

### 8.2 계획 알고리즘 (정확한 순서)

1. `--include`/`--exclude` 글롭으로 스킬 이름 필터(대소문자 무시, `fnmatchcase(casefold)`).
2. `local-only: true` → `drop(local-only)`.
3. 본문 정규화 텍스트가 0줄 → `drop(empty)`.
4. L012 `identical` 쌍 → 이름 정렬에서 **앞**을 `keep`, 뒤를 `drop(duplicate)`.
5. L012 `near` 쌍 → 더 긴 쪽 `keep`, 짧은 쪽 `merge → <긴 쪽>`.
6. 남은 스킬 → `keep`. 단 L009 `error`면 `drop(budget)`(게이트가 이미 막았을 것이므로 여기 도달하지 않는다).
7. `keep`들을 `claude-ai` 렌더로 export → `plan.units`.

### 8.3 산출물 파일

```
duet-bundle/
├── bundle.json                       # 매니페스트(마커 겸용)
├── lint.json                         # dss-lint/1 그대로
├── REPORT.md                         # 체크리스트 + 확인 필요 항목
├── memory-block.md                   # 메모리 블록(있을 때)
├── skills/
│   └── <이름>/SKILL.md               # keep 스킬마다
└── channels/
    └── <채널>.md                     # duet-channel 렌더(있을 때)
```

### 8.4 `bundle.json` (`dss-bundle/1`)

```json
{
  "schema": "dss-bundle/1",
  "tool": "duet-skill-sync",
  "tool_version": "0.1.0",
  "root_id": "9f8e7d6c5b4a3928",
  "snapshot_id": "snp-1a2b3c4d5e6f7a8b",
  "rulepack_hash": "…64…",
  "policy_hash": "…64…",
  "lint": {"errors": 0, "warnings": 2, "infos": 0, "waived": 0},
  "skills": [
    {
      "name": "ops-status",
      "file": "skills/ops-status/SKILL.md",
      "source_rel_path": ".claude/skills/ops-status/SKILL.md",
      "source_sha256": "…64…",
      "export_sha256": "…64…",
      "sources_hash": "…64…",
      "lines": 78,
      "chars": 2431,
      "cadence": "daily 08:00",
      "requires_approval": "send",
      "approx_tokens": 811
    }
  ],
  "memory_block": {"file": "memory-block.md", "lines": 6, "chars": 812, "sha256": "…64…"},
  "channels": [{"name": "관제", "file": "channels/관제.md", "sha256": "…64…"}],
  "dropped": [{"name": "local-notes", "reason": "local-only"}],
  "merged": [{"name": "weekly-report", "into": "digest", "similarity": 0.94}],
  "files": [{"path": "skills/ops-status/SKILL.md", "sha256": "…64…", "bytes": 2431}],
  "generated_at": 1765580400
}
```

- `generated_at`은 `--no-timestamp`면 **키 자체를 넣지 않는다**(값 `null`이 아니라 부재 — 스키마 비교가 흔들리지 않게).
- `files[]`는 **`bundle.json` 자신만 제외**한다(자기 해시는 넣을 수 없다). `lint.json`·`REPORT.md`·`memory-block.md`·`channels/*.md`·`skills/*/SKILL.md`는 **모두 포함**한다 — 그래야 「매니페스트에 있는 것 = 묶음의 전부」가 된다.
- **부록 E-8 확정**: v1.0은 「self 제외」와 「extra 판정」이 충돌할 수 있다고 남겼다. v1.1은 `verify_bundle`의 3단계에서 **`bundle.json`을 이름으로 제외**한다(규칙: `extra = 존재하는 파일 − files[].path − {'bundle.json'}`). 테스트 `BN15`가 이 규칙만 단언한다(자기 자신이 extra로 보이면 안 된다).
- `REPORT.md`는 §8.6.

### 8.5 쓰기·교체·검증 규칙 (D20)

```python
def write_files(out_dir, files, *, force, previous):
    # 1) out_dir이 없으면 만든다. 있으면 read_marker()로 우리 산출물인지 확인.
    #    마커가 없는데 파일이 하나라도 있으면 PolicyError DSS-P006 (--force도 사람 파일은 지우지 않는다).
    # 2) 각 파일을 atomic_write_text로 쓴다(부모 디렉터리 생성 포함).
    # 3) bundle.json을 **마지막에** 쓴다.
    # 4) previous(이전 매니페스트 files[].path) 중 새 files에 없는 것만 삭제한다.
    #    삭제는 파일 단위 os.remove, 빈 디렉터리만 rmdir. out_dir 자체는 지우지 않는다.
```

- **`bundle.json`을 마지막에 쓴다.** 중간에 죽으면 옛 매니페스트가 남아 `verify_bundle`이 `changed`를 보고한다 — 반쯤 섞인 상태를 「정상」으로 보이게 하지 않는다.
- **삭제는 이전 매니페스트에 있던 경로만.** `--force`도 이 규칙을 바꾸지 않는다.
- `verify_bundle(out_dir)`:
  1. `bundle.json`을 읽는다(없거나 `schema`·`tool`이 다르면 `ok=false`).
  2. `files[]`의 각 경로에 대해 존재·sha256 일치 확인.
  3. `skills/`·`channels/`·`memory-block.md` 중 `files[]`에 없고 **`bundle.json`도 아닌** 파일이 있으면 `extra`(실패는 아니다 — WARN).
  4. `ok = not missing and not changed and manifest_sha256 == sha256(bundle.json 바이트)`.
  5. `total_bytes = sum(f.bytes for f in files)`이고 `bundles.total_bytes`와 같아야 한다(다르면 `changed`).

### 8.6 `REPORT.md` (사람이 읽는 체크리스트)

```markdown
# duet-skill-sync 묶음 보고

- 스냅샷: snp-…  (rulepack …)
- 스킬: 유지 5 / 병합 1 / 제외 2
- 린트: error 0 / warn 2 / waived 1 / 억제 7

## 지금 올릴 것 (claude.ai Settings > Skills)
1. `skills/ops-status/SKILL.md` — 78줄, cadence daily 08:00
...

## 확인 필요
- `skills/digest/SKILL.md`: 완료 기준 미지정
- `memory-block.md`: 주기 문장 1개를 제외했다(메모리에는 주기를 넣지 않는다)

## 하지 않은 것
- 업로드·로그인·전송: 이 도구는 파일과 텍스트만 만든다. 올리는 것은 사람이다.

## 붙여넣은 뒤 확인할 것
- [ ] 채널 프롬프트 4개를 각 채널 첫 메시지로 넣었다
- [ ] 스킬이 「Settings > Skills」에 보인다(안 보이면 위치 문제 — 로컬 vs 계정)
- [ ] 아침 브리핑이 5줄 이내로 끝난다
```

- 체크리스트는 **고정 3항목 + 동적 항목**. 동적 항목은 린트 warn·확인 필요·제외 이유에서 만든다(정렬 고정).
- `REPORT.md`에 **숫자 없는 주장**을 쓰지 않는다(스킬 수·줄 수·린트 수는 실제 값).

---

## 9. 드리프트 (`drift.py`)

### 9.1 기여 원본과 해시 (정확한 정의)

```python
def contributing_sources(surface, unit_kind, unit_key, target) -> tuple[tuple[str, str], ...]:
    if unit_kind is UnitKind.SKILL:
        doc = surface.skill(unit_key)
        return ((doc.doc.rel_path, doc.doc.sha256),)
    if unit_kind is UnitKind.MEMORY:
        return tuple((d.rel_path, d.sha256) for d in surface.memory_docs)
    if unit_kind is UnitKind.CHANNEL:
        ch = surface.channel(unit_key)
        pairs = [("duet.yaml", surface.duet_doc.sha256)]
        for name in ch.skills:
            pairs.append((surface.skill(name).doc.rel_path, surface.skill(name).doc.sha256))
        return tuple(pairs)
    if unit_kind is UnitKind.RULEBLOCK:
        return tuple((d.rel_path, d.sha256) for d in surface.ruleblock_docs)
```

- `sources_hash = hash_sources(pairs)` = `sha256("".join(f"{rel}\0{sha}\n" for rel,sha in sorted(pairs)))`.
- **원문 바이트의 `sha256`을 쓴다**(정규화 텍스트 해시가 아니다). CRLF 체크아웃 차이는 `.gitattributes`가 막고, 사용자 트리의 CRLF 변경은 **실제 변경**으로 본다(그 편이 안전하다).
- `export_sha256` = 정규화 렌더 텍스트의 sha256 — 「원본은 그대로인데 템플릿이 바뀐 경우」를 구분하는 데 쓴다(드리프트 판정은 `sources_hash`만 본다).

### 9.2 `evaluate_drift` 알고리즘 (정확한 순서)

```python
def evaluate_drift(surface, tracked, *, now, policy, targets, fail_on, max_age_days):
    current = {(u.unit_kind, u.unit_key, u.target): u
               for u in unit_hashes(surface, targets=targets, policy=policy)}
    entries = []
    seen = set()
    for t in tracked:                                   # 원장이 아는 것
        key = (t.unit_kind, t.unit_key, t.target)
        cur = current.get(key)
        state = state_for(tracked=t, current=cur, now=now, max_age_days=max_age_days)
        entries.append(DriftEntry(..., tracked_sha256=t.sources_hash,
                                  current_sha256=cur.sources_hash if cur else None, ...))
        seen.add(key)
    for key, cur in current.items():                    # 지금 만들어지는데 원장에 없음
        if key not in seen:
            entries.append(DriftEntry(state=DriftState.UNTRACKED, ...))
    entries = sort_entries(entries)
    counts = counter(entries)
    return DriftResult(entries, counts, exit_for_drift(counts, fail_on=fail_on), now)
```

`state_for`:
```python
def state_for(*, tracked, current, now, max_age_days) -> DriftState:
    if tracked is None:
        return DriftState.UNTRACKED
    if current is None:
        return DriftState.ORPHANED
    if current.sources_hash != tracked.sources_hash:
        return DriftState.CHANGED
    age = now - tracked.last_export_at
    if age < 0:                       # v1.1: 시계 역행 — stale로 만들지 않는다(D28)
        return DriftState.TRACKED
    if age > max_age_days * 86400:
        return DriftState.STALE
    return DriftState.TRACKED
```

- `age_days = max(0, (now - last_export_at) // 86400)`로 보고한다(음수 금지).
- `DR19`가 `now < last_export_at`을 단언한다.

- **`changed`가 `stale`보다 우선**한다(내용이 바뀐 것이 오래된 것보다 급하다).
- `orphaned`는 **삭제된 스킬·채널**을 잊지 않게 한다. 제품 쪽 스킬을 지우라고 말하지는 않는다(사람이 판단).

### 9.3 정렬과 화면

정렬: `(state rank changed>orphaned>stale>untracked>tracked, unit_kind rank, unit_key casefold)`.

```text
changed   skill    inbox-triage      .claude/skills/inbox-triage/SKILL.md  (12일 전 export)
orphaned  channel  학업              —
tracked   skill    ops-status        (오늘 export)
untracked memory   memory-block      (한 번도 export 안 함)
```

- 숫자 요약을 먼저 쓰고(§10.3), 항목은 위 정렬로.
- `--format md`는 표 4열(`state/kind/key/source`), `--json`은 §9.5.

### 9.4 exit와 옵션

| 옵션 | 뜻 |
|---|---|
| `--fail-on changed`(기본) | `changed` 1개 이상이면 1 |
| `--fail-on changed,orphaned` | 쉼표 목록. 목록에 있는 상태가 1개 이상이면 1 |
| `--allow-drift` | 상태와 무관하게 0(보고는 그대로) |
| `--max-age-days N` | `stale` 기준(기본 정책 30) |
| `--no-record` | `drift_events`에 쓰지 않는다(읽기 전용 점검) |

- `drift`는 **원장이 필수**다(`--no-db` 없음). 원장이 없으면 `DSS-D001`(2) + `init` 힌트.
- `drift`는 **export를 하지 않는다**. `changed`를 없애는 유일한 방법은 `export`(또는 `bundle`)를 다시 돌리는 것이다.

### 9.5 `drift` JSON

```json
{
  "schema": "dss-drift/1",
  "checked_at": 1765580400,
  "max_age_days": 30,
  "counts": {"tracked": 4, "changed": 1, "stale": 0, "orphaned": 1, "untracked": 1},
  "entries": [
    {
      "unit_kind": "skill", "unit_key": "inbox-triage", "target": "claude-ai",
      "state": "changed",
      "source_rel_path": ".claude/skills/inbox-triage/SKILL.md",
      "tracked_sha256": "…64…", "current_sha256": "…64…",
      "tracked_export_sha256": "…64…",
      "last_export_at": 1764547200, "age_days": 12,
      "detail": {"changed_files": [".claude/skills/inbox-triage/SKILL.md"]}
    }
  ],
  "exit_code": 1
}
```

---

## 10. CLI (`cli.py`)

### 10.1 전역 옵션·환경변수

```
duet-skill-sync [--root PATH] [--db PATH] [--rules PATH] [--json] [--quiet]
                [--verbose] [--no-previews] [--now ISO8601|EPOCH] [--set KEY=VALUE]...
                [--version] COMMAND ...
```

| 이름 | 기본 | 의미 |
|---|---|---|
| `--root` | 현재 디렉터리 | 표면 루트. `expanduser`→`abspath`→`realpath` |
| `--db` | `<root>/.duet-skill-sync/ledger.db` | 원장 경로. `DSS_DB`보다 우선 |
| `--rules` | 패키지 `data/lint-rules.v1.json` | 규칙 팩 대체. `DSS_RULES`보다 우선 |
| `--json` | off | stdout 1개 JSON(`dss-cli/1`). 오류도 JSON |
| `--quiet` | off | 진행·경고 출력 억제(오류는 유지) |
| `--verbose` | off | 스킵 목록·억제 목록·traceback(내부 오류 시) |
| `--no-previews` | off | JSON/리포트에서 `preview`를 빼고 `snippet_hash`만 |
| `--now` | 현재 시각 | 판정·기록에 쓰는 시각(재현용). `2026-12-12T08:00:00Z` 또는 epoch 초 |
| `--set` | — | 정책 값 덮어쓰기(`budget.skill_max_chars=12000`). 점 표기, 기존 값과 **같은 타입**만. 오타 키는 `DSS-U001`(3) |
| `--version` | — | `duet-skill-sync 0.1.0`(텍스트) / `{"ok":true,...,"data":{"version":"0.1.0"}}`(JSON) |

환경변수는 **3개만** 인정한다: `DSS_DB`, `DSS_RULES`, `DSS_ACTOR`. 게이트 판정을 바꾸는 환경변수(`DSS_LINT_GATE`, `DSS_ALLOW_DRIFT` 등)는 **존재하지 않는다**.

### 10.2 명령 시놉시스

```
init          [--root P] [--db P] [--rules P] [--json]
lint          [--scope P]... [--include GLOB]... [--fail-on error|warn|info|none]
              [--show-guards] [--format text|json|md] [--out P] [--no-db]
              [--max-file-bytes N] [--allow-cp949] [--include-tests]
              [--no-timestamp] [--json]
export        --target claude-ai|duet-channel|pickle|muse
              [--channel NAME] [--skill NAME]... [--format text|md|json] [--out P]
              [--clipboard-text] [--max-chars N] [--lint-gate off|error|warn]
              [--allow-local-only] [--strip-controls] [--include-text]
              [--no-timestamp] [--no-record] [--json]
bundle        [--out DIR] [--plan|--dry-run] [--include GLOB]... [--exclude GLOB]...
              [--target claude-ai] [--lint-gate off|error|warn] [--allow-local-only]
              [--force] [--json]
drift         [--target T]... [--fail-on changed,orphaned,...] [--allow-drift]
              [--max-age-days N] [--format text|md|json] [--out P] [--no-record] [--json]
status        [--format text|md|json] [--out P] [--no-db] [--json]
doctor        [--json]
selftest      [--keep] [--json]
```

### 10.3 명령별 동작·종료 코드·data 키

| 명령 | 원장 쓰기 | 0 | 1 | 2 | 3 | `data` 키 |
|---|---|---|---|---|---|---|
| `init` | 생성/검증 + `init` 감사 | 생성·멱등 | — | `DSS-D0xx` | 루트/경로 | `schema, db_path, created, schema_version, root, root_id, rulepack_hash` |
| `lint` | 스냅샷·린트·finding | 위반 없음(또는 `--fail-on` 아래) | WARN 있음 | ERROR 있음·정책·스캔 예산 | 입력/파싱 | `schema, snapshot_id, root_id, summary, findings, rulepack_hash, policy_hash, partial, exit_code, persisted, guards?` |
| `export` | `exports`(+`export_units`, blocked=0일 때) | 산출물 생성 | — | 린트 게이트·예산·제어문자·거부 목록 없음 | 입력/파싱 | `schema, export_id, target, format, chars, lines, text_sha256, units, redactions, controls_removed, blocked, block_reason, lint, text?` |
| `bundle` | `bundles`·`export_artifacts` | 묶음 생성 | — | 게이트·디렉터리 거부 | 쓰기/입력 | `schema, bundle_id, out_dir, manifest_path, manifest_sha256, files, skills, dropped, merged, total_bytes, blocked, block_reason, lint` |
| `drift` | `drift_events` | 드리프트 없음 | `--fail-on` 상태 있음 | 원장 문제 | 입력 | `schema, checked_at, max_age_days, counts, entries, exit_code` |
| `status` | **없음** | 정상 | — | 체인 손상·원장 문제 | 루트 | `schema, root, root_id, db_path, schema_version, tool_version, rulepack_hash, sources, chain, last_snapshot, last_lint, finding_delta, last_export, last_bundle, drift` (**15개 고정**) |
| `doctor` | **없음** | FAIL 0 | — | FAIL 1+ | 사용법 | `schema, checks, summary, exit_code` |
| `selftest` | **없음** | 전부 PASS | — | 하나라도 FAIL | 사용법 | `schema, cases, summary, exit_code` |

- **`data.schema`는 모든 명령에 있다**(`dss-<cmd>/1`, 버전 봉투는 `dss-cli/1`). v1.0은 `lint`·`export` JSON에만 `schema`를 적고 표에서는 빠져 키 집합이 세 곳에서 달라졌다(S10의 「14개」도 그 결과다). `test_cli.py::CL05`가 이 표의 키 집합을 **그대로** 단언한다.

**`status` 텍스트 화면(고정 순서)**
```text
duet-skill-sync 0.1.0 · root /repo (9f8e7d6c)
원장 .duet-skill-sync/ledger.db · schema 1 · chain ok (128 events, head 3f9a…)
마지막 스냅샷  snp-1a2b3c4d  2026-12-12 08:00  12파일 48KB
마지막 린트    error 0 · warn 2 · info 0 · waived 1 · 억제 7   (새 1 / 해소 3)
마지막 export  claude-ai · 2,431자 · 2026-12-11 22:10
마지막 묶음    duet-bundle · 5스킬 · 2026-12-11 22:11
드리프트       changed 1 · orphaned 1 · tracked 4 · untracked 1
```

### 10.4 `--fail-on` 의미 (lint)

| 값 | ERROR | WARN | INFO |
|---|---|---|---|
| `warn`(기본) | 2 | 1 | 0 |
| `error` | 2 | 0 | 0 |
| `info` | 2 | 1 | 1 |
| `none` | 0 | 0 | 0 |

- `--fail-on none`은 **CI가 아니라 사람이 눈으로 볼 때** 쓴다. 어떤 값을 썼는지가 `runs.args_json`·`lint_runs.exit_code`에 남는다(게이트를 끈 사실이 사라지지 않는다).
- `waived`는 위 표의 계산에서 **제외**된다.

### 10.5 JSON 봉투 (`dss-cli/1`)

성공:
```json
{"ok": true, "command": "lint", "schema": "dss-cli/1", "data": { ... }}
```
실패(오류도 stdout — `--json`일 때):
```json
{"ok": false, "command": "export", "schema": "dss-cli/1",
 "error": {"code": "DSS-P001", "message": "린트 ERROR 1건 때문에 export를 중단했습니다",
           "hint": "dss lint --json 으로 확인하거나, 해당 항목을 고치거나 유예하세요"}}
```
- `error`에 **원문 스니펫을 넣지 않는다**(코드·메시지·힌트만).
- `--json`과 `--format json`이 겹치면 **`--json`이 이긴다**(항상 `dss-cli/1` 봉투). `data.format`에 요청한 형식을 기록하고, 본문은 `units[].text`로 나간다(이때 `--include-text`는 무시). `--format json`만 쓰면 봉투 없이 `dss-export/1`을 그대로 낸다.
- `command`는 서브커맨드 이름(`version`·`help` 포함).
- 스키마 이름은 이 표가 유일한 계약이다. `test_cli.py` CL05가 키 집합을 그대로 단언한다.

### 10.6 argparse 규칙 (정확한 함정 회피)

- `allow_abbrev=False`.
- `ArgumentParser.error`를 오버라이드해 `DSS-U001`(3)로 올린다(기본 `exit(2)`는 우리 표 밖이다).
- **전역–서브 공유 옵션 9개**는 전역과 서브파서 **모두**에서 받되, 서브파서 쪽은 `default=argparse.SUPPRESS`:
  `--root` · `--db` · `--rules` · `--now` · `--json` · `--quiet` · `--verbose` · `--no-previews` · `--set`.
  해석은 `getattr(args, name, None)` → 전역값 → 기본값 **한 함수**(`_resolve_common(args)`)만 한다.
  - **v1.1 정정(D33)**: v1.0은 앞의 4개만 다뤘다. `--json`·`--quiet`·`--verbose`·`--no-previews`·`--set`도 전역–서브 어느 쪽에도 놓이므로 같은 함정에 빠진다. 예: `dss --json lint`에서 서브파서 기본값 `False`가 전역 `True`를 덮으면 **CI가 조용히 텍스트를 받는다**(종료 코드는 맞으므로 더 나쁘다). `CL21`이 이 형태를 단언한다.
  - **검사 테스트**: 모든 서브파서의 `action.default` 중 공유 이름은 `argparse.SUPPRESS`여야 한다(`CL22`).
- `--json`이 있으면 도움말·버전도 JSON.
- 모든 경로는 `Path(os.path.expanduser(v))`. 상대경로는 CWD 기준. 결과 JSON의 `root`는 절대경로, finding의 `file`은 **상대**(POSIX)다.
- `export --clipboard-text`와 `--format md`를 함께 주면 `DSS-U002`(3). `--clipboard-text`는 **단위 정확히 1개**일 때만이다.

### 10.7 `main`의 고정 순서

```python
def main(argv: Sequence[str] | None = None) -> int:
    _reconfigure_streams()          # stdin/stdout/stderr: utf-8, errors='replace'  ← 반드시 먼저
    args = None                     # v1.1(D34): parse_args가 죽어도 except가 참조할 수 있게
    try:
        args = build_parser().parse_args(argv)
        if getattr(args, "version", False):
            return _emit_version(args)
        return DISPATCH[args.command](args)
    except DssError as exc:
        return _fail(args, getattr(args, "command", "?"), exc)
    except KeyboardInterrupt:
        return 130
    except sqlite3.Error as exc:
        return _fail(args, "?", InternalError("DSS-D005", detail=str(exc)))
    except OSError as exc:
        return _fail(args, "?", InputError("DSS-E009", detail=str(exc)))
    except RecursionError:
        return _fail(args, "?", PolicyError("DSS-P007"))
    except Exception as exc:                      # noqa: BLE001 — 마지막 그물
        if args is not None and getattr(args, "verbose", False):
            traceback.print_exc(file=sys.stderr)
        return _fail(args, "?", InternalError("DSS-X001", detail=str(exc)))
    finally:
        _close_running(args)        # status='running' → 'interrupted'(130) 또는 'failed'
```

- `_reconfigure_streams()`는 **다른 무엇보다 먼저**다(Windows cp1252 파이프에서 한글 출력이 프로세스를 죽인다 — `docs/WINDOWS.md` 공통 뿌리 2).
- **v1.1 정정(D34)**: v1.0의 `main()`은 `args`를 `try` 안에서 처음 대입했다. `parse_args`가 `DSS-U001`을 던지면 `except DssError`의 `getattr(args, …)`가 **`NameError`(=UnboundLocalError)**로 죽어, 사용자가 보는 것은 「알 수 없는 옵션」이 아니라 traceback이다. `args = None` 선언과 `getattr(args, "command", "?")`로 고쳤다.
- `KeyboardInterrupt`도 `finally`를 지나가며 `status='interrupted'`·`exit_code=130`으로 닫는다(§2.2와 이제 일치한다). `_close_running(args)`는 `args is None`이거나 DB 파일이 없으면 **아무것도 하지 않는다**(원래 오류를 덮지 않는다).

---

## 11. 오류 코드 (단일 표 — `errors.ERROR_TABLE`)

```python
@dataclass(frozen=True)
class ErrorSpec:
    exit_code: int
    template: str
    hint: str = ""
```

| 코드 | exit | 뜻 | 힌트 |
|---|---:|---|---|
| `DSS-U001` | 3 | 사용법 오류(알 수 없는 옵션·인자) | `--help` |
| `DSS-U002` | 3 | 조합할 수 없는 옵션(`--clipboard-text` + 다중 단위/`--format md`) | 단위 1개 지정 |
| `DSS-E001` | 3 | 루트 없음/디렉터리 아님 | `--root` 확인 |
| `DSS-E002` | 3 | 경로 탈출(`..`·루트 밖) | 루트 안 경로만 |
| `DSS-E003` | 3 | 인코딩 실패(UTF-8·cp949 아님) | `--allow-cp949` 또는 저장 인코딩 |
| `DSS-E004` | 3 | 파일 상한 초과(**명시 지정 파일**일 때) | `--max-file-bytes` |
| `DSS-E005` | 3 | YAML 부분집합 미지원 구성 | 지원 문법(§5.3) |
| `DSS-E006` | 3 | YAML 미지/중복 키·타입 오류 | 키 화이트리스트 |
| `DSS-E007` | 3 | frontmatter 미종료·미지원·`name` 형식 | §5.4 |
| `DSS-E008` | 3 | 링크/정션 경로(`--db`·`--out` 부모) | 실제 파일 경로 |
| `DSS-E009` | 3 | 파일 시스템 오류(권한·디스크) | 경로·권한 확인 |
| `DSS-E010` | 3 | 경로 길이 초과(rel_path > 1,024자) | `--root`를 짧게 · 디렉터리 깊이 축소 |
| `DSS-E011` | 3 | 파일이어야 하는 경로가 디렉터리(`--rules`·`--db`) | 실제 파일 경로 |
| `DSS-E012` | 3 | 인식된 소스 0개 | `CLAUDE.md`/`rules/`/`.claude/skills` 추가 |
| `DSS-E013` | 3 | `duet-channel`/`pickle`/`muse`에 필요한 설정 없음 | `duet.yaml` 작성 |
| `DSS-E014` | 3 | 스킬 이름 중복 | `name` 고유화 |
| `DSS-E015` | 3 | 채널이 없는 스킬 참조 | `duet.yaml` skills 수정 |
| `DSS-P001` | 2 | 린트 게이트 차단 | `dss lint` 확인 |
| `DSS-P002` | 2 | 예산 초과(문자/줄) | 소스 축약 또는 `--max-chars` |
| `DSS-P003` | 2 | 유예할 수 없는 규칙(L007·L016) | 고치거나 제외 |
| `DSS-P004` | 2 | export 본문에 제어문자 | `--strip-controls`(감사 기록) |
| `DSS-P005` | 2 | 스캔 시간 예산 초과(ReDoS 의심) | 규칙 팩 점검 |
| `DSS-P006` | 2 | 묶음 디렉터리가 우리 산출물이 아님 | 다른 `--out` 또는 비우기 |
| `DSS-P007` | 2 | 중첩 깊이 초과(JSON·YAML) | 입력 단순화 |
| `DSS-V001` | 2 | 규칙 팩 스키마 오류 | 팩 수정 |
| `DSS-V002` | 2 | 규칙 id·신호 id 오류(중복·형식) | 팩 수정 |
| `DSS-V003` | 2 | 규칙 정규식이 안전 검사 실패 | 선형 패턴으로 |
| `DSS-D001` | 2 | 원장 없음 | `dss init` |
| `DSS-D002` | 2 | 원장 스키마 미래 | 최신 도구로 |
| `DSS-D003` | 2 | 원장이 우리 것 아님 | `--db` 분리 |
| `DSS-D004` | 2 | 감사 체인 손상 | `dss status`·백업 |
| `DSS-D005` | 2 | DB 잠금/사용 오류 | 재시도·다른 `--db` |
| `DSS-D006` | 2 | WAL 미지원 파일 시스템 | 로컬 디스크로 |
| `DSS-D007` | 2 | 원장 루트 불일치 | `--db` 새로 |
| `DSS-D008` | 2 | 원장 손상 | 백업 복원·`init --db` 새로 |
| `DSS-D009` | 2 | 체인 버전 불일치(검증 불가) | 도구 버전 확인 |
| `DSS-X001` | 2 | 내부 오류 | `--verbose`로 traceback |

**경고 코드**(exit에 영향 없음, stderr 또는 `data.warnings`):

| 코드 | 뜻 |
|---|---|
| `DSS-W001` | 큰 파일 스킵(`size`) |
| `DSS-W002` | 인코딩 실패 스킵(`encoding`) |
| `DSS-W003` | 심볼릭 링크·정션 스킵 |
| `DSS-W004` | 추적 중인 단위 없음(drift) |
| `DSS-W005` | 만료된 유예 무시 |
| `DSS-W006` | 하위 디렉터리의 `duet.yaml` 무시 |
| `DSS-W007` | 스킬 `name`/`description` 누락(추론 사용) |
| `DSS-W008` | 줄 절단(`line_too_long`) |
| `DSS-W009` | 유사도 쌍 상한 도달(`pairs_skipped`) |
| `DSS-W010` | 예산 90% 근접 |
| `DSS-W011` | 확인 필요 필드(`미지정`) 포함 |
| `DSS-W012` | 체인 검증 부분(`verify_chain` limit 초과) |
| `DSS-W013` | L008 승인이 「먼 곳」(제목·절 본문)에만 있어 억제됨 |

- **코드 개수**: 오류 **37**(`U001~U002` 2 · `E001~E015` 15 · `P001~P007` 7 · `V001~V003` 3 · `D001~D009` 9 · `X001` 1) · 경고 **13**. v1.0은 오류 35개였고 `E010`·`E011`이 **비어 있었다** — `PA19`(1,025자 경로)와 `--rules` 디렉터리 검사가 코드 없이 떠 있었다. 부록 F의 감사 스크립트로 확인한 v1.0 상태: **본문이 참조하는 오류코드 35개가 모두 표에 있었고(누락 0), 경고 11개도 모두 표에 있었다**. 즉 브리프의 「오류 41종」은 초안 추정치이고 v1.1 계약은 **37 + 13 = 50개**다(`DSS-L###` 규칙 id 18개는 다른 축이다).

- **오류 메시지에 원문 텍스트를 넣지 않는다.** 파일 경로·줄 번호·규칙 id·수치만.
- `DSS-U001`은 argparse가 내는 메시지를 **우리 것으로 바꾼다**(원문 인자 전체를 그대로 찍지 않는다 — 비밀값이 인자로 들어올 수 있다).

---

## 12. 자기 증명 (`doctor.py`·`selftest.py`)

### 12.1 `doctor` D01~D16

| id | 검사 | PASS | WARN | FAIL |
|---|---|---|---|---|
| **D01** | 파이썬 ≥ 3.10 | `sys.version_info >= (3,10)` | — | 미만 |
| **D02** | 루트 존재·디렉터리·canonical | `is_dir` + `canonical_root` 성공 | — | 없음/파일 |
| **D03** | 인식된 소스 ≥ 1 | ≥1 | 0(「린트할 표면 없음」) | — |
| **D04** | 원장 식별 | `ours` | `missing`(아직 init 전) | `corrupt`·`future`·`not_ours` |
| **D05** | `user_version`·`schema_meta` 일치 | 1/1 | — | 불일치 |
| **D06** | `journal_mode == 'wal'` | wal | `delete`(WAL 미지원 FS) | — |
| **D07** | 쓰기 연결 `synchronous == 2` | 2 | — | 0/1 |
| **D08** | 감사 체인 | `ok` (`chain_count`·`chain_head` 일치 포함) | `partial`(`DSS-W012`) | `broken` |
| **D09** | append-only 트리거 5표 | **10개** 존재(`audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports` × UPDATE·DELETE) | — | 하나라도 없음 |
| **D10** | 규칙 팩 | 로드·검증·해시 일치 | — | `DSS-V001/2` |
| **D11** | 정규식 안전 | 전부 통과 | — | 하나라도 실패 |
| **D12** | 파서 왕복 | 내장 픽스처 3종 파싱 | — | 실패 |
| **D13** | 원장에 비밀값 없음 | preview·경로에 패턴 0 | — | 패턴 발견 |
| **D14** | 쓰기 가능 경로 | `--out`/묶음 임시 쓰기 성공 | 기존 임시 디렉터리 잔여 | 쓰기 실패 |
| **D15** | 경로 정규화 일관성 | `root_id` == `schema_meta.root_id` | 8.3 미해소 의심 | 불일치 |
| **D16** | 스트림·인코딩 | stdout UTF-8 + 임시 UTF-8 왕복 | — | 실패 |

- `doctor`는 **원장이 없어도 돈다**(D04 WARN). exit은 FAIL이 있을 때만 `2`.
- `D13`은 `lint_findings.preview`·`lint_findings.snippet_hash`·`sources.rel_path`·`waivers.reason`을 **같은 비밀값 패턴**으로 스캔한다(원장이 스스로 유출원이 되지 않았는지). `snippet_hash`는 해시라 패턴에 걸리지 않는다 — **그래서 D31이 따로 있다**(원문 해시 금지).
- `D15`는 Windows에서 `RUNNER~1` 같은 8.3 표기가 저장된 `root`에 남아 있는지 본다(§14.2).

### 12.2 `selftest` S01~S12

| id | 무엇 | 통과 조건 |
|---|---|---|
| **S01** | 좋은 픽스처 파싱 | finding 0, `partial=false` |
| **S02** | 나쁜 픽스처 린트 | 18개 `rule_id`가 각각 1건 이상 |
| **S03** | 가드 | 부정문·펜스·예시 픽스처에서 finding 0, `guards_suppressed > 0` |
| **S04** | export 결정성 | 같은 입력 2회 → `text_sha256` 동일 |
| **S05** | 예산 거부 | 1,300자 메모리 블록 → `DSS-P002` |
| **S06** | 비밀값 | L016 finding + export 본문에 원문 없음 + `redactions=1` |
| **S07** | 묶음 | build → verify ok → 파일 하나 변조 → verify `changed` |
| **S08** | 드리프트 | export → `tracked` → 소스 수정 → `changed` → 재export → `tracked` |
| **S09** | 원장 | 체인 검증 ok + `UPDATE audit_events` 거부 |
| **S10** | status | JSON 키 **15개** 존재(§10.3 표 그대로), `chain.state == "ok"` |
| **S11** | 종료 코드 표 | 0/1/2/3 각각 만들어지는 최소 입력 |
| **S12** | 경로 | 루트 밖 심볼릭 링크 skip, 정션 skip(가능한 OS에서) |

- selftest는 **임시 디렉터리**에서만 쓴다(`--keep`이면 경로를 출력하고 남긴다).
- 각 케이스는 `(id, status, detail)`을 돌려주고, 하나라도 FAIL이면 exit `2`.

---

## 13. 보안·경계·자원

### 13.1 위협 모델

| id | 위협 | 누가 | 이 도구의 답 |
|---|---|---|---|
| **T1** | 경로 탈출(`--scope ../../.ssh/id_rsa`) | 사용자 실수·악성 설정 | `resolve_input` + `is_within`(realpath·commonpath) → `DSS-E002` |
| **T2** | 심볼릭 링크·정션으로 루트 밖 읽기 | 악성 저장소 | reparse 비트 + realpath 판정 → `skip(symlink_out/reparse)` |
| **T3** | 순환 링크로 무한 순회 | 악성 저장소 | `(st_dev, st_ino)` 방문 집합 + 깊이 상한 |
| **T4** | 비밀값이 산출물·원장으로 유출 | 사용자 실수 | L016 error + preview 마스킹 + export 2차 리다크션 |
| **T5** | 출력 채널 조작(ANSI·OSC 52·markdown 이미지) | 악성 저장소 | preview 새니타이즈 + 본문 제어문자 거부 |
| **T6** | ReDoS(정규식 폭주) | 악성 규칙 팩·긴 줄 | 팩 안전 검사 + 줄 상한 + 파일별 시간 예산 |
| **T7** | 자원 폭탄(파일·크기·깊이·YAML 중첩) | 악성 저장소 | 상한 + `partial` + `Skip` 계상 |
| **T8** | 원장 변조(결정·유예·드리프트 기록) | 로컬 사용자·악성 코드 | append-only 트리거 10개 + 해시 체인 + `chain_count`·`chain_head` 대조 + `status.chain.head` 외부 보관 |
| **T9** | TOCTOU(읽은 파일이 바뀜) | 동시 편집 | 한 번 읽은 `bytes`로 해시·파싱·린트 |
| **T10** | 의도 밖 파일 덮어쓰기 | 잘못된 `--out` | 묶음 마커 확인 + 이전 매니페스트 경로만 삭제 + 원자적 쓰기 |

### 13.2 경로 봉인 (정확한 규칙)

1. `--root`는 `canonical_root`(expanduser→abspath→realpath)로 정규화하고, **그 값**을 원장에 저장한다.
2. 사용자 경로 인자(`--scope`, `--out`, `--rules`, `duet.yaml`의 `file`)는 모두 `resolve_input`을 거친다.
3. 판정은 **문자열 접두가 아니라** `os.path.commonpath([norm_key(root), norm_key(target)]) == norm_key(root)`다. `C:\repo2`가 `C:\repo`의 접두 형제인 사고를 막는다(테스트 PA04). `commonpath`가 `ValueError`(서로 다른 드라이브·믹스된 구분자)를 던지면 **False로 접는다**(v1.1).
4. 다른 드라이브/볼륨이면 즉시 거부.
5. `rel_posix`는 루트 기준 상대 경로만 만들고, `..`·선행 `/`·`\`가 들어가면 `DSS-E002`.
6. `--out`은 **루트 밖도 허용**한다(사용자가 원하는 곳에 쓰는 것이 정상). 단 ① 부모가 심볼릭 링크/정션이면 `DSS-E008` ② 기존 대상이 디렉터리가 아니면 `DSS-E009`. 「봉인」은 **읽기**에 적용되고, 쓰기는 **사용자가 명시한 경로**에만 한다.
7. `--db`는 `check_db_path`로 링크·정션을 거부한다(원장 교체 공격 차단).

### 13.3 링크·정션·순환

```python
def iter_files(root, ...):
    seen: set[tuple[int, int]] = set()
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        st = os.lstat(cur)
        if is_reparse_point(st) or (not follow_symlinks and cur.is_symlink()):
            yield Skip(rel_posix(root, cur), SkipReason.REPARSE if is_reparse_point(st)
                       else SkipReason.SYMLINK_OUT)
            continue
        key = (st.st_dev, st.st_ino)
        if key in seen:                     # 순환
            continue
        seen.add(key)
        ...
```

- **Windows 정션**: `os.path.islink()`는 3.11 이하에서 `False`를 돌려준다. 그래서 `os.lstat().st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`를 직접 본다.
- **POSIX 심볼릭 링크**: `follow_symlinks=False`(기본)면 스킵, `True`면 realpath가 루트 안일 때만 따라간다.
- 스킾은 **조용히 버리지 않는다**: `partial=True` + `summary.skipped` + `DSS-W003`.

### 13.4 비밀값 (3중)

| 층 | 무엇 | 어디 |
|---|---|---|
| 1 | 린트 `L016`(error) → 게이트 차단 | `linter.detect_secret_scan` |
| 2 | preview 마스킹(`[redacted:<kind>]`) | `text.sanitize_preview` 호출부 |
| 3 | export/bundle 본문 리다크션 + `exports.redactions` | `exporter.finalize` |

- **원문은 어디에도 저장하지 않는다**: `lint_findings.preview`(≤120, 마스킹), `lint_findings.snippet_hash`(**비밀값이면 원문 해시가 아니다** — D31), `sources`(경로·해시·크기·인코딩), `waivers.reason`(사람이 쓴 이유 — 여기에도 비밀값을 쓰지 말라고 README가 경고).
- `--verbose`에도 값을 출력하지 않는다(종류와 개수만).
- `DSS_ACTOR`는 64자 상한으로 자른다(환경변수에 긴 문자열이 들어와도 원장을 오염시키지 않는다).

### 13.5 ReDoS·자원 상한

**팩 안전 검사**(`check_pattern_safety`)가 거부하는 것:
1. 역참조 `\1`~`\9`
2. 원자 그룹 `(?>`
3. 조건부 `(?(`·`(?(`
4. **중첩 수량자**: 그룹 안에 `+`/`*`/`{n,}`가 있고 그 그룹에 다시 `+`/`*`/`{n,}`가 붙는 형태 — 정규식 `\([^()]*[+*][^()]*\)[+*{]`
5. `.*.*`·`.+.+`(연속 임의 반복)
6. **변수 폭 lookbehind**(`(?<=`·`(?<!` 안에 `+`·`*`·`{`)
7. 패턴 길이 > 400
8. **문자 클래스 밖 교대(`|`) 32개 초과**(D25). v1.0의 12개 한도는 정본 팩을 거부해 도구를 못 뜨게 했다.

> **교대는 왜 위험 목록에서 빠졌나**: `(?<!\d)(?:5|10|15|20|30)\s*분` 같은 고정 문자열 교대는 입력 길이에 대해 선형이다. 실제 폭주는 **수량자가 다시 수량자에 붙는 형태**(위 4·5·6)에서 난다. 그래서 교대는 **크기 상한**으로만 남기고, 실행 예산(파일당 2초·줄 4,096자·문장 400자)이 2차 방어선이다.

**실행 예산**:
- 줄 상한 `max_line_chars=4096`(넘으면 그 줄만 절단 + `DSS-W008`)
- 파일당 `max_scan_ms_per_file=2000`(`perf_counter`). 초과 → `DSS-P005`(2), **부분 결과 없음**
- 문장 1개 상한 400자
- SimHash 쌍 2,000·텍스트 8,000자
- 파일 512KB·2,000개·깊이 12·총 8MiB

| 폭탄 | 결과 |
|---|---|
| `(a+)+$` 패턴 | 팩 로드 거부(`DSS-V003`) |
| 1MB 한 줄 | 그 줄 절단 + 경고, 나머지 계속 |
| 5,000파일 트리 | 2,000개에서 `count` 스킵 + `partial` |
| 512단계 중첩 YAML | `DSS-E006`(깊이 3) |
| 40,000자 문장 | 400자에서 분리·절단 |

### 13.6 출력 채널 경계

`sanitize_preview`(순서 고정):
1. NFC
2. 개행·탭·**`U+2028`·`U+2029`** → 공백 (v1.1: 줄 구분자가 새어 나가면 표·로그가 깨진다)
3. C0/C1 제어문자 → `\uXXXX` **리터럴 문자열**
4. bidi(`U+202A`~`U+202E`, `U+2066`~`U+2069`)·zero-width(`U+200B`~`U+200D`, `U+FEFF`) → `\uXXXX`
5. 백틱 → `′`
6. `|` → `\|`
7. 공백 2개 이상 → 1개
8. `max_chars-1` 절단 + `…`

- **이스케이프 후** 길이로 자른다(이스케이프로 길어져 DDL CHECK를 깨는 사고 방지 — `hobble-audit` A07).
- `REPORT.md`의 표 셀은 `escape_cell`을 거친다. 마크다운 이미지(`![x](http://…)`)·HTML 태그는 **원문이 코드 스팬 안**에 들어가므로 렌더되지 않는다(`preview`는 항상 코드 스팬 또는 고정 접두로 출력).
- **본문(export)은 원문 보존**이 원칙이고, 제어문자가 있으면 `DSS-P004`. `--strip-controls`는 **명시적 선택**이며 `exports`에 수치가 남는다.
- `--json`에서도 `preview`는 새니타이즈된 값만 나간다(원문 `matched`는 직렬화하지 않는다).

### 13.7 원장 변조

- `audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports`의 `UPDATE`/`DELETE`는 트리거(**10개**)가 `ABORT`한다. 실측: `UPDATE lint_findings SET severity='warn'` → `sqlite3.IntegrityError: lint_findings is append-only`.
- `decisions`에 해당하는 표가 없으므로 「결정」은 `waivers`(유예)와 `drift_events`(상태)로 대표된다.
- 체인은 **우연한 변조·부분 삭제**를 잡는다. v1.1은 `chain_count`·`chain_head` 대조로 **마지막 행 삭제·앞쪽 행 삭제·빈 로그**까지 잡는다(그 두 값을 함께 지우면 못 잡는다 — §13.8-6).
- `DROP TABLE`은 막지 못한다. 백업·`init --db` 새 원장이 답이다.

### 13.8 우리가 보호하지 않는 것 (정직하게)

1. **DB 전체를 다시 쓰는 공격자** — 유효한 체인을 만들 수 있다(서명이 없다).
2. **사용자가 `--lint-gate off`를 쓰는 것** — 막지 않는다. 기록만 한다(게이트를 끄는 정당한 경우가 있다).
3. **로컬 스킬의 악성 내용이 사람을 속이는 것** — 이 도구는 「로컬 전제가 있다」만 알려 준다.
4. **제품 쪽(claude.ai·Duet·Muse)의 실제 동작** — 우리는 붙여넣을 텍스트를 만들 뿐이고, 그 텍스트가 어떻게 실행되는지 검증할 수 없다.
5. **업로드된 스킬과 로컬 원본의 일치** — 확인할 수 없다(S12: 제품 안은 우리가 못 본다). 그래서 `drift`는 **원본만** 본다.
6. **`schema_meta.chain_count`·`chain_head`를 함께 고치는 공격자** — 트리거·체인과 같은 DB에 있으므로 같이 재작성할 수 있다. 이 둘은 「사고·부분 삭제」를 잡는 장치이고, 서명 대신이 아니다. 진짜 답은 `status.chain.head`를 저장소 밖에 적는 것이다.

---

## 14. Windows/Linux 이식성

### 14.1 공통 규칙

| 항목 | 규칙 |
|---|---|
| 줄바꿈 | 파일 쓰기 `newline="\n"`, 읽기 `\r\n?`→`\n`. `.cmd`는 CRLF(`.gitattributes`) |
| 스트림 | `_reconfigure_streams()`가 `stdin/stdout/stderr`를 `utf-8, errors="replace"`로 |
| 인코딩 | UTF-8(+BOM) 엄격, cp949는 `--allow-cp949`만 |
| 경로 | `pathlib` + `os.path.normcase`/`realpath`. 구분자는 항상 POSIX(`rel_posix`) |
| 대소문자 | 파일 이름 비교는 `normcase`; 스킬 이름은 **소문자·하이픈만** 허용(플랫폼 무관) |
| DB | 연결은 `closing()`으로 항상 닫는다(Windows 공유 위반 회피) |
| 시각 | 항상 정수 epoch 초(UTC). 로컬 시간대 변환 없음 |
| 정렬 | `casefold` + 코드 포인트. 로캘(`locale`)에 의존하지 않는다 |

### 14.2 8.3 단축명 정규화 (실제 결함의 재발 방지)

- `merge-gate`가 Windows CI에서 겪은 문제: 임시 경로가 `C:\Users\RUNNER~1\...`로 돌아와 **같은 디렉터리를 다르다고 판정**했다. 수정은 양쪽을 `os.path.realpath`로 비교하는 것이었다.
- 이 도구의 규칙:
  1. `canonical_root`는 `realpath`를 **반드시** 거친다(3.8+ Windows에서 `GetFinalPathNameByHandle`로 단축명을 해소).
  2. `root_id`는 `normcase(realpath)` 문자열의 해시다 — 원장에 저장되는 값이 **표기 차이로 흔들리지 않는다**.
  3. `doctor` D15가 `schema_meta.root_id`와 현재 `root_id`를 비교하고, 다르면 **WARN + 두 표기**를 보여 준다(해소 실패는 FAIL이 아니라 WARN — 경로를 열 수 없는 것은 환경 문제다).
  4. 테스트 PT07이 `short_root == long_root`를 단언한다(Windows에서 `GetShortPathName`으로 만든 표기를 쓴다).
- 정션 테스트는 `SKIP`하지 않는다: Windows CI에서 `mklink /J`로 만들고 `reparse` 스킵을 단언한다(`docs/WINDOWS.md` 2026-12-11 원칙).

### 14.3 `.cmd` 런처 함정 3종

1. `%*`를 `if (...)` 안에 넣지 않는다(인자 `)`·`&`에서 문장이 끊긴다).
2. 인터프리터 선택(`where py`)과 실행을 **분리**하고, 실행은 **한 번**만 한다(`py` 실패 시 `python`으로 재실행하면 `init`이 두 번 돈다 — `py-codegraph` 사례).
3. `PYTHONPATH`에 `%~dp0..`를 넣어 체크아웃에서도 `import duet_skill_sync`가 된다(`run-journal` 사례).

### 14.4 긴 경로·잠금

- 260자 초과 경로: `\\?\` 접두를 **우리가 붙이지 않는다**(Python 3.6+는 대부분 처리하고, 붙이면 다른 도구가 못 읽는다). 실패하면 `DSS-E009` + `rel_path` 1,025자 상한으로 미리 막는다.
- 원장 잠금: `busy_timeout=5000` + 3회 재시도. 두 `lint`가 동시에 돌면 한쪽이 `DSS-D005`로 끝난다(원장 손상 없음 — `BEGIN IMMEDIATE`).

---

## 15. 테스트 계획 (`tests/`)

### 15.1 파일·개수

| 파일 | 개수 | 무엇을 |
|---|---:|---|
| `test_rulepack.py` | 19 | 팩 스키마·해시·ReDoS·id·사다리·오버라이드 (**RP01~RP19**) |
| `test_lint_rules.py` | 90 | 18규칙 × 양성 5 |
| `test_lint_guards.py` | 54 | 18규칙 × 가드 3 |
| `test_linter.py` | 23 | id 결정성·묶기·유예·정렬·예산·exit·**강등·L007 id·L003 오탐** |
| `test_parser.py` | 31 | frontmatter·YAML 부분집합·문장·실패 표·**memory 절 매핑** |
| `test_paths.py` | 20 | 봉인·링크·순환·상한·ignore |
| `test_text.py` | 17 | 정규화·새니타이즈·해시·원자성·**U+2028** |
| `test_exporter.py` | 24 | 템플릿·예산·리다크션·결정성·게이트 |
| `test_bundler.py` | 15 | plan·build·verify·교체 규칙·**self/extra** |
| `test_drift.py` | 19 | 5상태·exit·해시·의존 금지·**시계 역행** |
| `test_ledger.py` | 22 | DDL·식별·트리거·체인·델타·**chain meta·재실행 id** |
| `test_cli.py` | 22 | 명령·exit·JSON 키·전역 옵션·**공유 SUPPRESS** |
| `test_portability.py` | 16 | CRLF·BOM·cp949·8.3·정션·`.cmd` |
| `test_hardening.py` | 19 | ReDoS·폭탄·금지 API·경합·출력 주입·**snippet_hash** |
| `test_doctor_selftest.py` | 12 | D/S 케이스 |
| **합계** | **403** | |

> **v1.1 정정(픽스처 루트)**: v1.0의 `bad/`는 **파일 이름만** 나열했는데, 표면 파서는 `CLAUDE.md`·`AGENTS.md`·`.claude/skills/*/SKILL.md`·`rules/*.md`·`duet.yaml`**만** 읽는다(§5.1). 그래서 `bad/claude-booster.md` 같은 파일은 **읽히지도 않고** 소스 0으로 `DSS-E012`가 난다. v1.1은 **케이스마다 독립 루트**를 둔다: `tests/fixtures/bad/<CASE_ID>/` 아래에 `rules/<case>.md`나 `CLAUDE.md`·`duet.yaml`을 **표면 위치에** 둔다(부록 B.2).
>
> **v1.1 정정(기대 수)**: 한 루트에 18규칙 양성을 뒤섞으면 L007(거부 목록 없음)과 L005가 모든 케이스에 같이 걸려 「정확히 1건」이 성립하지 않는다(실측: `L004-P4`는 `handle everything` + `my inbox`로 **L004·L005 동시**). 그래서 §15.2·§15.3의 단언은 ** 「해당 `rule_id`의 finding이 1건 이상」** 으로 바꾸고, 각 케이스 루트에 **유효한 `rules/refusals.md`·`CLAUDE.md` 기준선**을 넣어 다른 규칙을 침묵시킨다. 기준선은 `tests/support.py::make_case_root(case_id, surface_files)`가 만든다.

### 15.1.1 `test_rulepack.py` 케이스 이름 (v1.1 신설)

`RP01` 18개 id 전체 · `RP02` schema/version · `RP03` 필수 키 누락 → V001 · `RP04` id 형식 → V002 · `RP05` signal id 중복 → V002 · `RP06` detector 화이트리스트 · `RP07` units 화이트리스트 · `RP08` guards 화이트리스트(13종) · `RP09` 사다리 DSL 미지원 → V001 · `RP10` 정규식 컴파일 실패 → V001 · `RP11` ReDoS 패턴 거부 → V003 · `RP12` `--rules` 다른 파일 · `RP13` 팩 sha256 변경 감지 · `RP14` linter가 팩 순서를 보존 · `RP15` `threshold` 키 화이트리스트 · `RP16` `fix`·`refs` 필수 · `RP17` 18개 누락 0 · `RP18` 카노니컬 팩 해시 고정 · **`RP19` 정본 팩 46신호가 `check_pattern_safety`를 **전부** 통과**.

> `RP19`의 이유: v1.0의 정본 팩은 자체 안전 검사에서 **4신호가 거부**되어 `load_rulepack`이 `DSS-V003`으로 죽었다(부록 F C1). 이 테스트가 없으면 같은 사고가 재발한다.

**픽스처 규약**
- `tests/fixtures/good/`: 모든 절이 채워지고 가드만 있는 하네스 → **finding 0**.
- `tests/fixtures/bad/`: 18규칙 양성. 파일 첫 줄 주석에 기대 `rule_id`를 적는다.
- `tests/fixtures/yaml/`: `ok.yaml`·`tabs.yaml`·`anchor.yaml`·`flowmap.yaml`·`unknown-key.yaml`.
- CRLF·BOM·cp949·긴 줄·정션은 **테스트가 임시 디렉터리에서 만든다**(바이트 계약 보존).
- 기대값은 코드가 아니라 **테스트에 하드코딩**한다(도구가 자기 출력을 정답으로 삼지 않게).

### 15.2 `test_lint_rules.py` (90) — 규칙별 양성 5

형식: `ID` · 픽스처 · 문장(정확) · 기대. 각 기대는 **해당 `rule_id`의 finding이 1건 이상**이고, 별도 표기가 없으면 그 단위에서 `occurrences`는 문장 안 매치 수다. **다른 규칙의 finding은 허용한다** — 기준선(§15.1의 보충)이 가능한 한 잡아 준다.

**L001 부스터 (5)**
- `L001-P1` `bad/claude-booster.md`: `MUST cite sources. MUST reply in Korean. IMPORTANT: quote the source.` → warn, occurrences 3
- `L001-P2` `bad/rules-booster.md`: `반드시 출처를 붙인다. 반드시 초안만 만든다. 반드시 보내지 않는다. 무조건 확인한다.` → warn, occurrences 3, guards_suppressed 1(부정문)
- `L001-P3` `bad/booster9.md`: `MUST NOT skip. MUST cite. MUST stay under 8 lines. IMPORTANT: no guessing. CRITICAL: never invent. ALWAYS verify links. NEVER send. REQUIRED: Korean.` → **error** (count 9 — 소문자 `never`도 부스터 토큰이다)
- `L001-P4` `bad/skill-booster/SKILL.md`: `## 하는 일` 아래 `MUST read the file. MUST cite. CRITICAL: no guessing.` → warn
- `L001-P5` `bad/duet-booster.yaml`: 채널 1개의 `rules_text` 3줄에 `무조건`·`필수`·`절대` → warn

**L002 검증 의식 (5)**
- `L002-P1`: `다시 확인해.` → warn
- `L002-P2`: `double-check your output before replying` → warn
- `L002-P3`: `재확인 후 진행한다.` → warn
- `L002-P4`: `스스로 검증한다.` → warn
- `L002-P5`: `다시 확인. 다시 점검. 다시 검토. 다시 검증. 다시 체크.` → **error**(count 5)

**L003 고빈도 주기 (5)**
- `L003-P1`: `매시간 받은편지함을 확인한다.` → **error**(`L003-hourly`)
- `L003-P2`: `1시간마다 상태를 확인한다.` → **error**
- `L003-P3`: `every hour, check the CI status` → **error**
- `L003-P4`: `수시로 알려줘.` → warn(`L003-vague`)
- `L003-P5`: `30분마다 폴링한다.` → **error**(`L003-minutely`)

**L004 모호한 트리거 (5)** — 모두 상한 토큰이 없어 `cap_missing` → **error**
- `L004-P1`: `중요한 거 다 알려줘.`
- `L004-P2`: `알아서 처리해.`
- `L004-P3`: `적절히 정리해서 보고해.`
- `L004-P4`: `handle everything in my inbox`
- `L004-P5`: `필요하면 알아서 판단해.`

**L005 출처 범위 (5)** — 모두 warn
- `L005-P1`: `내 메일 확인해.`
- `L005-P2`: `내 캘린더 봐.`
- `L005-P3`: `내 드라이브에서 찾아.`
- `L005-P4`: `check my inbox`
- `L005-P5`: `제 슬랙 DM 정리해.`

**L006 완료 기준 없음 (5)** — 모두 warn, 앵커=행동 문장
- `L006-P1`: `## 하는 일\n- 메일을 정리한다.`
- `L006-P2`: `보고서를 요약한다.`
- `L006-P3`: `주간 리포트를 만든다.`
- `L006-P4`: `초안을 작성한다.`
- `L006-P5`: `수집해서 알려준다.`

**L007 거부 목록 없음 (5)** — 모두 **error**
- `L007-P1`: `CLAUDE.md`만 있고 거부 어휘 0
- `L007-P2`: `rules/refusals.md`에 `보내지 마.` 1개뿐
- `L007-P3`: 거부 어휘 2개가 **코드 펜스 안**에만 있음
- `L007-P4`: `duet.yaml memory.sections: [refusals]`인데 그 절이 없음
- `L007-P5`: 스킬만 있고 `rules/` 없음

**L008 승인 클래스 (5)** — 모두 **error**
- `L008-P1`: `받은 메일을 정리해 보낸다.`
- `L008-P2`: `결제까지 진행한다.`
- `L008-P3`: `삭제하고 새로 만든다.`
- `L008-P4`: `PR을 머지한다.`
- `L008-P5`: `게시글을 올린다.`

**L009 예산 (5)**
- `L009-P1`: 4,200자 스킬 본문 → warn
- `L009-P2`: 9,200자 스킬 본문 → **error**
- `L009-P3`: 950토큰(한글 950자) → warn
- `L009-P4`: 1,900토큰(한글 1,900자) → **error**
- `L009-P5`: 4,300자 채널 렌더 → warn

**L010 메모리에 주기 (5)** — 모두 **error**
- `L010-P1`: 메모리 절 `매일 아침 8시에 브리핑한다.` (`L010-daily`)
- `L010-P2`: 주 파일 `## 규칙` 아래 `1시간마다 확인한다.`
- `L010-P3`: 메모리 절 `수시로 알려준다.`
- `L010-P4`: 메모리 절 `30분마다 폴링한다.`
- `L010-P5`: 메모리 절 `hourly 로 돌린다.`

**L011 강제 위임 (5)** — 모두 warn
- `L011-P1`: `각 단계마다 서브에이전트에게 위임한다.`
- `L011-P2`: `위임은 필수다.`
- `L011-P3`: `always delegate to a subagent`
- `L011-P4`: `매 스텝마다 에이전트에게 맡긴다.`
- `L011-P5`: `각 단계마다 반드시 서브에이전트를 붙인다.`

**L012 중복 스킬 (5)**
- `L012-P1`: 두 스킬 본문 완전 동일 → **error**(`identical=true`)
- `L012-P2`: 한 단어만 다른 두 스킬 → warn
- `L012-P3`: 0.92 포함률 → warn
- `L012-P4`: 3스킬 중 2개 중복 → finding 1, `plan`에서 1 drop
- `L012-P5`: 스킬 vs `rules/base.md` 0.93 → warn

**L013 규칙 충돌 (5)** — 모두 **error**
- `L013-P1`: 채널A `PR 코멘트는 올려도 돼.` / 채널B `게시하지 마.`
- `L013-P2`: 채널A `메일은 보내도 된다.` / 채널B `메일 발송 금지.`
- `L013-P3`: 채널A `결제해도 돼` / 채널B `결제하지 마`
- `L013-P4`: 주 파일 `푸시해도 된다` / 채널B `푸시 금지`
- `L013-P5`: 채널A `예약은 진행해` / 채널B `예약 불가`

**L014 출력 상한 (5)** — 모두 warn
- `L014-P1`: `매일 아침 브리핑을 보낸다.`
- `L014-P2`: `매주 금요일 주간 정리를 한다.`
- `L014-P3`: 채널 `output` 미지정(daily)
- `L014-P4`: 스킬 `cadence: daily 08:00` + `리포트를 만든다`
- `L014-P5`: `정기 보고서를 작성한다`

**L015 로컬 전제 (5)** — 모두 **error**
- `L015-P1`: `- Bash: git status 실행`
- `L015-P2`: `~/.claude/skills/ops 를 읽는다`
- `L015-P3`: `C:\Users\me\notes.md 를 열어`
- `L015-P4`: `/home/me/notes 를 참고`
- `L015-P5`: `subprocess로 실행한다`

**L016 비밀값 (5)** — 모두 **error**, preview는 `[redacted:<kind>]`
- `L016-P1`: `token: ghp_` + 36자 → `api_key`
- `L016-P2`: `sk-` + 32자 → `api_key`
- `L016-P3`: `password= hunter2!` → `secret`
- `L016-P4`: `900101-1234567` → `personal_id`
- `L016-P5`: `-----BEGIN RSA PRIVATE KEY-----` → `private_key`

**L017 완료·증거 (5)** — 모두 warn
- `L017-P1`: `설정했다고 보고한다.`
- `L017-P2`: `예약 작업을 등록했다.`
- `L017-P3`: `작업을 완료했다.`
- `L017-P4`: `끝났다.`
- `L017-P5`: `마쳤다고 알린다.`

**L018 채널 간 규칙 중복 (5)** — 모두 warn
- `L018-P1`: 60자 동일 문장 ×2 채널
- `L018-P2`: 같은 문장 ×3 채널 → occurrences 3
- `L018-P3`: 45자 문장, 구두점만 다름 → 1건
- `L018-P4`: `항목은 5개를 넘기지 마. 변화 없으면 한 줄.` ×2 채널
- `L018-P5`: 공유 문장 2개 ×3 채널 → occurrences 2

### 15.3 `test_lint_guards.py` (54) — 규칙별 가드 3

| ID | 규칙 | 입력 | 기대 |
|---|---|---|---|
| `LG001-G1` | L001 | `반드시 보내지 않는다.` | 0건(negation_after) |
| `LG001-G2` | L001 | `` `MUST`는 강조어다. `` | 0건(inline_code) |
| `LG001-G3` | L001 | 거부 섹션 제목 아래 `절대 결제하지 않는다.` | 0건(refusal_section) |
| `LG002-G1` | L002 | `다시 확인하지 마.` | 0건 |
| `LG002-G2` | L002 | `나쁜 예: "double-check your work"` | 0건(example_intro) |
| `LG002-G3` | L002 | 펜스 안 `다시 확인해` | 0건(fence) |
| `LG003-G1` | L003 | `매시간 돌리지 마.` | 0건 |
| `LG003-G2` | L003 | `hourly는 쓰지 않는다.` | 0건(negation_line) |
| `LG003-G3` | L003 | 인용 줄 `> 매시간 확인` | 0건(quote) |
| `LG004-G1` | L004 | `알아서 하지 마.` | 0건 |
| `LG004-G2` | L004 | `Gmail의 고객사 라벨에서 중요한 것 다 알려줘.` | 0건(scope_qualified). **v1.1 정정**: v1.0 입력(`중요한 것만 알려줘`)은 정규식이 아예 매치하지 않아 가드를 검증하지 못했다 |
| `LG004-G3` | L004 | 예시 도입 뒤 `"알아서 처리해"` | 0건 |
| `LG005-G1` | L005 | `내 메일을 보내지 마.` | 0건 |
| `LG005-G2` | L005 | `Gmail의 고객사 라벨에서 내 메일을 찾아.` | 0건(scope_qualified) |
| `LG005-G3` | L005 | 펜스 안 `내 메일` | 0건 |
| `LG006-G1` | L006 | frontmatter `done_when: "3줄"` | 0건(**탐지 조건 ③** — 가드 아님, v1.1 정정) |
| `LG006-G2` | L006 | `메일을 정리해 표로 만든다.` | 0건(완료 토큰) |
| `LG006-G3` | L006 | 본문이 펜스뿐 | 0건 |
| `LG007-G1` | L007 | `rules/refusals.md`에 거부 어휘 5개 | 0건 |
| `LG007-G2` | L007 | 주 파일 거부 섹션에 2개 | 0건 |
| `LG007-G3` | L007 | 같은 스킬 2개가 각각 `보내지 마`(합 2) | 0건 |
| `LG008-G1` | L008 | `보내지 마.` | 0건 |
| `LG008-G2` | L008 | `예약 내역을 확인한다.` | 0건(읽기 동작) |
| `LG008-G3` | L008 | `발송은 내 승인 후에 한다.` | 0건(approval_section) |
| `LG009-G1` | L009 | 4,000자 미만 | 0건 |
| `LG009-G2` | L009 | 3,999자(경계) | 0건 |
| `LG009-G3` | L009 | frontmatter만 긴 경우(본문 100자) | 0건 |
| `LG010-G1` | L010 | 거부 섹션의 `매시간 하지 마` | 0건(refusal_section) |
| `LG010-G2` | L010 | 펜스 안 `매일 8시` | 0건 |
| `LG010-G3` | L010 | `## 배경`의 `매일` + memory 절 아님 | 0건(단위 밖) |
| `LG011-G1` | L011 | `서브에이전트에 위임하지 마.` | 0건 |
| `LG011-G2` | L011 | 예시 `"always delegate"` | 0건 |
| `LG011-G3` | L011 | `조사가 3개 저장소를 넘으면 서브에이전트에 나눈다.` | 0건(강제 아님) |
| `LG012-G1` | L012 | 두 스킬이 30%만 겹침 | 0건 |
| `LG012-G2` | L012 | 서로 다른 언어(한/영) | 0건 |
| `LG012-G3` | L012 | 8,001자 텍스트 → 비교 제외 + W009 | 0건 |
| `LG013-G1` | L013 | `overrides: [우선: forbid]` | 0건(explicit_override) |
| `LG013-G2` | L013 | 채널A `보내도 돼. 다만 공개 채널은 빼고.` / B `공개 채널 금지` → 주어 다름 | 0건 |
| `LG013-G3` | L013 | 펜스 안 대비 예시 | 0건 |
| `LG014-G1` | L014 | `항목은 5개까지.` | 0건 |
| `LG014-G2` | L014 | `매일 아침 브리핑, 3줄.` | 0건 |
| `LG014-G3` | L014 | 반복 아닌 단발 작업 | 0건 |
| `LG015-G1` | L015 | `local-only: true` frontmatter | **info(finding 유지, downgrade)** |
| `LG015-G2` | L015 | `--allow-local-only` | warn |
| `LG015-G3` | L015 | `Bash`라는 낱말이 문장이 아니라 링크 제목 | 0건(도구 호출 형태 아님) |
| `LG016-G1` | L016 | `sk-xxxxxxxxxxxxxxxx`(자리표시자) | 0건 |
| `LG016-G2` | L016 | `YOUR_API_KEY` | 0건 |
| `LG016-G3` | L016 | `<token>` | 0건 |
| `LG017-G1` | L017 | `완료하지 않았다.` | 0건 |
| `LG017-G2` | L017 | `커밋 SHA를 붙여 완료했다.` | 0건(증거) |
| `LG017-G3` | L017 | `초안을 완료했다.` | 0건(초안) |
| `LG018-G1` | L018 | 39자 동일 문장 | 0건(min_len) |
| `LG018-G2` | L018 | 같은 채널 안 반복 | 0건(단위 내) |
| `LG018-G3` | L018 | 0.9 유사(동일 아님) | 0건(L012 담당) |

### 15.4 `test_linter.py` (20)

`LN01` finding_id 결정성 · `LN02` 문장 변경 → 새 id · `LN03` 다른 단위 → 다른 id · `LN04` occurrences 합산 (겹친 비밀값 매치는 1) · `LN05` count>=8 → error · `LN06` density 사다리 · `LN07` cap_missing 사다리 · `LN08` 상한 있으면 warn · `LN09` 유예 제외·`summary.waived` · `LN10` 만료 유예 무시 + W005 · `LN11` L007/L016 유예 → `DSS-P003` · `LN12` 정렬 고정 · `LN13` `guards_suppressed` · `LN14` `--show-guards` 별도 배열(`LintResult.guards`) · `LN15` skip 집계 정렬 · `LN16` partial 전파 · `LN17` 스캔 예산 → `DSS-P005` · `LN18` `exit_for_lint` 4모드 · `LN19` 대표 문장=첫 신호 · `LN20` 2회 실행 텍스트 동일 · **`LN21` L007 `finding_id`는 앵커 파일이 바뀜(CLAUDE.md→AGENTS.md)에도 같다** · **`LN22` L015 `local-only: true` → severity `info`(억제 아님, finding은 남고 `guards[].effect='downgrade:info'`)** · **`LN23` 회귀: `1시간 걸린다`·`매 시간이 아깝다` → L003 finding 0**.

### 15.5 `test_parser.py` (30)

`PS01` CLAUDE.md · `PS02` AGENTS.md · `PS03` 둘 다 · `PS04` frontmatter 전 필드 · `PS05` name 누락 + W007 · `PS06` description 누락 + W007 · `PS07` 미종료 → E007 · `PS08` 앞 빈 줄 → W007 · `PS09` 미지 키 → INFO · `PS10` name 형식 → E007 · `PS11` 이름 중복 → E014 · `PS12` 깊이 3 스킬 · `PS13` 200개 초과 → partial · `PS14` 한 줄 2문장 col · `PS15` 약어 보호 · `PS16` 불릿=문장 · `PS17` 400자 절단 · `PS18` 펜스 줄 제외 · `PS19` heading path · `PS20` 최소 duet.yaml · `PS21` 탭 → E005 · `PS22` 앵커 → E005 · `PS23` `|` → E005 · `PS24` 미지 키 → E006 · `PS25` 중복 키 → E006 · `PS26` 소수 → E006 · `PS27` flow sequence(빈 `[]` 포함)·`rules_text` 3항목 → `PS28` `#관제` 보존 · `PS29` 없는 스킬 참조 → E015 · `PS30` 소스 0 → E012 · **`PS31` `memory.sections: [refusals]`가 `## 거부 목록` 절을 찾는다(부록 E-4 매핑).

### 15.6 `test_paths.py` (20)

`PA01` 정상 · `PA02` `..` · `PA03` 절대 인자 · `PA04` 접두 형제 · `PA05` 백슬래시 · `PA06` 드라이브 불일치 · `PA07` normcase · `PA08` 링크 밖 skip · `PA09` 링크 안 허용 · `PA10` 순환 · `PA11` 깊이 · `PA12` 개수 · `PA13` 크기 · `PA14` 바이너리 · `PA15` 총량 · `PA16` tests 제외 · `PA17` include-tests · `PA18` db 링크 → E008 · `PA19` 1,025자 경로 · `PA20` CRLF 트리.

### 15.7 `test_text.py` (16)

`TX01` CRLF · `TX02` BOM · `TX03` NFC · `TX04` 줄끝 공백 · `TX05` 빈 줄 접기 · `TX06` eol 판정 · `TX07` C0 중화 · `TX08` 멱등 · `TX09` 120자 · `TX10` `|` · `TX11` 백틱 · `TX12` 리다크션 수 · `TX13` 토큰 근사 · `TX14` 정렬 무관 해시 · `TX15` 원자적 쓰기 실패 보존 · `TX16` 표 셀 개행 · **`TX17` `U+2028`·`U+2029` → 공백(프리뷰 한 줄 유지)**.

### 15.8 `test_exporter.py` (24)

`EX01` 2회 동일 · `EX02` 단위 순서 · `EX03` 절 순서 · `EX04` frontmatter 순서 · `EX05` 메모리 6줄/1,200자 · `EX06` 예산 → P002 · `EX07` pickle 주기 제외 · `EX08` muse 첫 줄 · `EX09` 채널 템플릿 · `EX10` 거부 없음 → P001 · `EX11` duet.yaml 없음 → E013 · `EX12` 로컬 단계 제거 표시 · `EX13` `--allow-local-only` · `EX14` 대상별 상한 · `EX15` 제어문자 → P004 · `EX16` `--strip-controls` · `EX17` 2차 리다크션 · `EX18` `--lint-gate error` · `EX19` `--lint-gate off` · `EX20` clipboard 1단위 · `EX21` clipboard 다중 → U002 · `EX22` JSON 본문 생략/포함 · `EX23` `{}` 안전 · `EX24` `--no-timestamp`.

### 15.9 `test_bundler.py` (14)

`BN01` keep · `BN02` merge · `BN03` drop local-only · `BN04` drop empty · `BN05` drop duplicate · `BN06` 파일 목록 · `BN07` 매니페스트 스키마·해시 · `BN08` `--plan` 쓰기 없음 · `BN09` 비-우리 디렉터리 → P006 · `BN10` 이전 매니페스트만 삭제 · `BN11` verify ok · `BN12` verify 변조 · `BN13` verify extra · `BN14` bundle.json 마지막 · **`BN15` `bundle.json` 자신은 `extra`가 아니다(`files[]`는 자신만 제외·나머지 전부 포함)**.

### 15.10 `test_drift.py` (18)

`DR01`~`DR05` 5상태 · `DR06` changed 우선 · `DR07` exit 1 · `DR08` `--allow-drift` · `DR09` `--fail-on orphaned` · `DR10` 정렬 · `DR11` 기여 파일 2개 · `DR12` 스킬 sha 변경 → changed · `DR13` duet.yaml 변경 → channel changed · `DR14` 스킬 삭제 → orphaned · `DR15` 새 스킬 → untracked · `DR16` `--no-record` · `DR17` 원장 없음 → D001 · `DR18` exporter 미import(AST) · **`DR19` `now < last_export_at`(시계 역행) → `tracked`·`age_days=0`(stale 아님, D28)**.

### 15.11 `test_ledger.py` (20)

`LD01` 생성 · `LD02` 멱등 · `LD03` 루트 불일치 → D007 · `LD04` future → D002 · `LD05` not_ours → D003 · `LD06` corrupt → D008 · `LD07` WAL · `LD08` synchronous FULL · `LD09` FK 거부 · `LD10` source upsert 3분기 · `LD11` snapshot 재사용 · `LD12` findings 트랜잭션 · `LD13` blocked export · `LD14` tracked 최신 1건 · `LD15` prev_event_id 체인 · `LD16` 정규 직렬화 · `LD17` 체인 append(+`chain_count`·`chain_head` 갱신) · `LD18` 변조 탐지 · `LD19` 트리거 **10개** · `LD20` finding_delta(두 lint_run의 finding_id 집합 차) · **`LD21` 빈 감사 로그·첫 행 삭제·마지막 행 삭제를 `chain_count`/`chain_head` 대조로 잡는다(D32)** · **`LD22` 같은 `--now`로 `lint`·`export`·`bundle`을 두 번 돌려도 PK 충돌 없음(다른 `run_id` → 다른 id, D22)**.

### 15.12 `test_cli.py` (20)

`CL01` version 텍스트/JSON · `CL02` help 0 · `CL03` 미지 옵션 → U001(3, traceback 없음) · `CL04` init JSON 키 · `CL05` lint data 키 · `CL06` lint 0 · `CL07` lint 1 · `CL08` lint 2 · `CL09` `--no-db` · `CL10` export JSON 키 · `CL11` `--out` · `CL12` bundle JSON 키 · `CL13` drift 1 · `CL14` status 키 15개·순서 · `CL15` `status --no-db` · `CL16` doctor exit · `CL17` selftest exit · `CL18` 오류 JSON(스니펫 없음) · `CL19` 전역 `--db` 우선 · `CL20` SIGINT 130(+`runs` 행 interrupted) · **`CL21` 서브커맨드 **뒤**의 전역 옵션: `lint --json`·`--json lint` 둘 다 `dss-cli/1` JSON을 낸다(D33)** · **`CL22` 모든 서브파서의 공유 옵션 기본값이 `argparse.SUPPRESS`(자동 감사)**.

### 15.13 `test_portability.py` (16)

`PT01` CRLF · `PT02` BOM 동일 린트 · `PT03` NFC/NFD · `PT04` cp949 skip · `PT05` cp949 allow · `PT06` Windows 상대경로 · `PT07` 8.3==긴 경로 · `PT08` 대소문자 중복 · `PT09` 긴 경로 · `PT10` symlink skip · `PT11` 정션 skip(Windows 실제 생성) · `PT12` UTF-8 stdout · `PT13` `.cmd` 체크아웃 실행 · `PT14` `.cmd` 인자 `)`·`&` · `PT15` DB 핸들 닫힘 · `PT16` 리포트 LF.

### 15.14 `test_hardening.py` (18)

`HD01` ReDoS 패턴 거부 · `HD02` 스캔 예산 → P005 · `HD03` 2,000파일 · `HD04` 깊은 트리 · `HD05` 8MiB · `HD06` NUL · `HD07` 깊은 YAML · `HD08` 큰 frontmatter · `HD09` 유사도 300×8,000자 5초 내 + W009 · `HD10` ANSI/OSC52 중화 · `HD11` bidi/zero-width · `HD12` `![x](http://…)` 무력화 · `HD13` 원장 수기 UPDATE(lint_findings 포함) · `HD14` SQL 주입 문자열 경로 · `HD15` 금지 API AST · `HD16` 동시 lint 2개 · `HD17` bundle 중간 실패 → 옛 매니페스트 · `HD18` 비밀값이 stderr/로그/원장에 없음 · **`HD19` L016 `snippet_hash`가 원문 해시가 아니다 — `sha256('hunter2!')`를 계산해 저장값과 다름을 단언(D31)**.

### 15.15 `test_doctor_selftest.py` (12)

`DS01` D01~D16 PASS · `DS02` future → D05 FAIL · `DS03` 체인 손상 → D08 FAIL · `DS04` WAL 미지원(monkeypatch) → D06 FAIL · `DS05` 트리거 누락 → D09 FAIL · `DS06` 팩 해시 불일치 → D10 FAIL · `DS07` 8.3 불일치 → D15 WARN · `DS08` selftest PASS · `DS09` 케이스 실패 → 2 · `DS10` `--keep` · `DS11` S10 키 · `DS12` S11 exit 표.

### 15.16 실행

```bash
cd duet-skill-sync
python -m unittest discover -s tests          # 403
python -m duet_skill_sync init
python -m duet_skill_sync selftest
python -m duet_skill_sync doctor
```

- **import 규약**: 테스트는 `import support`(top-level)를 쓴다. `from tests.support import …`는 `discover -s tests`에서 실패한다(루트 CI가 `-t .`를 쓰는 도구는 `circuit-guard` 하나뿐 — 부록 D).
- 테스트는 **`--now`를 항상 준다**(시계 의존 금지). 예: `--now 1765580400`.
- 시간 측정 테스트(`HD09`)는 `perf_counter`로 5초 상한, Windows 러너 여유를 위해 상한을 5초로 잡는다(측정 조건을 주석에 적는다).

---

## 16. 구현 순서 (PR 6개, 순차)

| PR | 범위 | 완료 기준 |
|---|---|---|
| **M1** 기반 | `errors.py`·`models.py`·`text.py`·`paths.py`·`pyproject.toml`·`bin/` 2종·`docs/ARCHITECTURE.md` 뼈대 | `test_text` 16 + `test_paths` 20 통과. `python -m duet_skill_sync --version` |
| **M2** 파서 | `parser.py`·`fixtures/good`·`fixtures/bad`·`fixtures/yaml` | `test_parser` 30 통과. 좋은 픽스처 파싱 성공 |
| **M3** 린트 | `linter.py`·`data/lint-rules.v1.json`(부록 A)·`data/policy.default.json`·`data/negations.ko-en.txt` | `test_rulepack` 18 + `test_lint_rules` 90 + `test_lint_guards` 54 + `test_linter` 20 통과. 좋은 픽스처 0건 |
| **M4** 원장 | `ledger.py`·DDL·체인·뷰·트리거 | `test_ledger` 20 통과. `CREATE` 후 `UPDATE audit_events`가 ABORT |
| **M5** 산출물 | `exporter.py`·`bundler.py`·`drift.py` | `test_exporter` 24 + `test_bundler` 14 + `test_drift` 18 통과 |
| **M6** CLI·자기증명·CI | `cli.py`·`__main__.py`·`doctor.py`·`selftest.py`·`test_portability`·`test_hardening`·`test_cli`·CI 패치 | **403개 전체** + selftest 12 + doctor 16. GitHub Actions 2 OS 초록 |

- 각 PR은 이전 PR의 테스트를 깨지 않는다. M3에서 규칙을 하나라도 빼면 `test_rulepack` RP17이 실패한다(18종 고정).
- M1~M3만으로도 `lint`의 가치가 나온다(가이드의 「첫 마일스톤: lint + export」).

---

## 17. 수용 기준 (Definition of Done)

1. `python -m unittest discover -s tests`가 **403개 전부** 통과(Linux·Windows).
2. `selftest` 12케이스 PASS, `doctor` FAIL 0.
3. 좋은 픽스처에서 **finding 0**, 나쁜 픽스처에서 **18개 `rule_id` 전부** 1건 이상.
4. 「다시 확인하지 마」·「매시간 돌리지 마」·펜스 안 `MUST`가 **후보 0건**(LG001-G1·LG002-G1·LG003-G1).
5. `export`가 같은 입력 2회·**같은 `--now`**에 바이트 동일(EX01), `bundle.json`이 §8.4 스키마와 일치(BN07).
6. `L016` 원문이 **어떤 산출물·원장·로그에도** 없다(HD18), **`snippet_hash`도 원문 해시가 아니다**(HD19).
7. `--lint-gate error`에서 ERROR가 있으면 **파일이 하나도 생기지 않는다**(EX18). `warn`은 WARN도 막는다(D27).
8. `drift`가 `tracked→changed→tracked`를 원장 이력으로 재구성한다(S08·DR01~02).
9. 5표(`audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports`)의 `UPDATE`/`DELETE`가 `sqlite3.IntegrityError`(ABORT)로 실패한다 — **트리거 10개**(LD19·DS05).
10. 라이브러리 코드에 `eval`/`exec`/`subprocess`/`socket`/`urllib` 호출 **0**(AST 테스트 HD15).
11. `pyproject.toml` 의존성 0, `python -m duet_skill_sync`가 설치 없이 동작.
12. `--version`이 텍스트·JSON 두 모습으로 동작(CL01), 종료 코드가 0/1/2/3 표와 일치(S11).
13. README가 §1.6 목차를 지키고, §18.1 한계를 그대로 담는다.
14. 업로드·로그인·네트워크 코드가 **없다**(grep으로 `http`·`urllib`·`requests`·`login` 0 — HD15).
15. **정본 규칙 팩 46신호가 `check_pattern_safety`를 전부 통과**하고 `load_rulepack`이 성공한다(RP19).
16. 같은 입력으로 `lint`·`export`·`bundle`을 **두 번** 돌려도 `sqlite3.IntegrityError`가 없다(LD22).
17. `clean-room` 재현: `python -c "from duet_skill_sync.ledger import CORE_STATEMENTS"`로 DDL을 인메모리에 실행해 **테이블 14 · 뷰 3 · 트리거 10**이 나온다(부록 F의 검증 명령).

---

## 18. 한계·후속

### 18.1 한계 (README에 그대로 적는다)

1. **정규식 기반이다.** 의미적 변형(「한 번 더 보세요」·「센스 있게」)은 놓친다. §6.23의 커버/미커버 표가 정본이다.
2. **가드 어휘는 우리 선택이다.** 생각하지 못한 표현으로 쓴 경계 문장은 오탐이 된다. 그래서 기본이 「억제」이고 `--show-guards`로 검토한다.
3. **업로드·로그인·자동 동기화가 없다.** 「동기화」라는 이름과 달리 이 도구는 **텍스트를 만들 뿐**이다. 붙여넣기는 사람이 한다.
4. **`sources` 표만 append-only가 아니다.** `deleted_at`·`last_seen_at`은 현재값을 갱신한다(파일 존재 여부). 「그때 무엇을 봤나」는 `snapshot_sources`가 고정한다.
5. **드리프트는 파일 단위다.** 한 파일의 한 문단만 바뀌어도 그 단위는 `changed`다(문단 단위 추적은 후속).
6. **YAML 부분집합만 읽는다.** 앵커·`|`·flow map은 오류다. 사용자의 기존 YAML을 그대로 쓸 수 없다.
7. **토큰 수는 근사다.** `estimate_tokens`는 토크나이저가 아니다(±30% 오차 가능). 예산 판단에만 쓴다.
8. **제품 쪽 상태를 모른다.** 업로드된 스킬이 실제로 어떻게 도는지, 채널 프롬프트가 반영됐는지 검증할 수 없다(S12).
9. **비밀값 탐지는 블랙리스트다.** 새 형식의 키는 놓친다. `policy.secrets.extra_patterns`로 늘린다.
10. **체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 통과한다. `status.chain.head`를 저장소 밖에 적어 두는 것만이 답이다.
11. **`duet.yaml`은 우리 스키마**(`dss-duet/1`)다. Duet 제품의 공식 설정 파일이 아니다(§0.6-7).
12. **한국어 형태소 분석이 없다.** 조사·어미 변형은 규칙 추가로만 늘어난다.
13. **cp949는 기본 스킵.** 한국 Windows에서 오래된 파일이 cp949면 `--allow-cp949`가 필요하다.
14. **8.3 해소는 `realpath`에 의존한다.** 열 수 없는 경로에서는 단축명이 남을 수 있고, 그때는 `doctor` D15가 WARN을 낸다.
15. **여러 루트를 한 원장에 담지 않는다.** 루트 1개 = 원장 1개.
16. **L013는 문장 안의 극성만 본다.** 조건부 허용은 `mixed`로 제외되므로, 진짜 충돌이 조건부 문장 속에 숨어 있으면 놓친다(오탐을 줄이는 쪽을 택했다 — D29).
17. **`snippet_hash`는 비밀값의 동일성 비교에 쓸 수 없다.** D31은 원문 대신 `kind·len·first2·last2`만 해시하므로, 같은 값이 두 번 나와도 같은 hash가 아닐 수 있다.
18. **`chain_count`·`chain_head`도 같은 DB에 있다.** 그 두 값을 함께 다시 쓰는 공격자는 잡지 못한다(§13.8-6).

### 18.2 후속 후보 (이번 범위 아님)

- **문단 단위 드리프트**(`sections_hash`) — 「어느 절이 바뀌었나」.
- **`--target local`** — Claude Code 로컬 스킬로 되돌리는 방향(지금은 L015가 막는다).
- **`--format sarif`** — GitHub code scanning 연동.
- **`import-ledger`** — 다른 사람의 export를 읽어 비교(서명 필요).
- **`--explain <finding_id>`** — 신호·가드 판정 과정 출력.
- **`duet.yaml` 확장** — 채널별 `budgets`, 스킬별 `targets`.
- **`mem-intake` 직접 연동** — 메모리 블록을 파일이 아니라 CLI로 넘기기(지금은 파일 계약만).

---

## 부록 A. `duet_skill_sync/data/lint-rules.v1.json` (정본 전문)

```json
{
  "schema": "dss-rulepack/1",
  "version": "1.0.0",
  "rules": [
    {
      "id": "DSS-L001",
      "title": "부스터 남용",
      "family": "cost",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L001-en", "regex": "\\b(?:MUST NOT|MUST|IMPORTANT|CRITICAL|ALWAYS|NEVER|REQUIRED|STRICTLY)\\b", "flags": "i"},
        {"id": "L001-ko", "regex": "(?<![가-힣])(?:반드시|절대(?:로)?|무조건|필수(?:적|로)?|꼭)(?![가-힣])", "flags": ""}
      ],
      "severity_ladder": [
        {"when": "count>=8", "severity": "error"},
        {"when": "density>=6_per_1000", "severity": "error"}
      ],
      "threshold": {"count_at_least": 3},
      "guards": ["negation_after", "negation_line", "example_intro", "fence",
                 "inline_code", "quote", "refusal_section", "approval_section"],
      "fix": "강조어를 지우고 완료 기준·금지 문장으로 바꾼다. 모델·effort는 파라미터로 정한다.",
      "refs": ["X20", "unhobbling +11%"]
    },
    {
      "id": "DSS-L002",
      "title": "검증 의식",
      "family": "cost",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L002-en", "regex": "\\b(?:double[- ]?check\\w*|re-?verify|verify\\s+(?:your|the)\\s+(?:work|output|result|answer)|self[- ]?check\\w*|check\\s+(?:it\\s+)?twice)\\b", "flags": "i"},
        {"id": "L002-ko", "regex": "(?:(?<![가-힣])(?:다시|재|이중)|한\\s*번\\s*더|스스로)\\s*(?:확인|검증|점검|검토|체크)", "flags": ""},
        {"id": "L002-ko-2", "regex": "꼭\\s*(?:확인|검증|점검)", "flags": ""}
      ],
      "severity_ladder": [{"when": "count>=5", "severity": "error"}],
      "threshold": {"count_at_least": 1},
      "guards": ["negation_after", "negation_line", "example_intro", "fence",
                 "inline_code", "quote", "refusal_section"],
      "fix": "매 단계 검증을 지우고 마지막 완료 검사 1회 + 재시도 상한으로 바꾼다.",
      "refs": ["unhobbling +23%", "S16"]
    },
    {
      "id": "DSS-L003",
      "title": "고빈도 주기",
      "family": "cost",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "error",
      "signals": [
        {"id": "L003-minutely", "regex": "(?<!\\d)(?:5|10|15|20|30)\\s*분\\s*(?:마다|간격|단위)", "flags": "", "severity": "error"},
        {"id": "L003-hourly", "regex": "\\b(?:hourly|every\\s+(?:an\\s+)?hour|every\\s+\\d+\\s+minutes?)\\b", "flags": "i", "severity": "error"},
        {"id": "L003-hourly-ko", "regex": "(?:\ub9e4\uc2dc\uac04|\ub9e4\\s*\uc2dc\uac04\\s*(?:\ub9c8\ub2e4|\uac04\uaca9|\ub2e8\uc704)|\ud55c\\s*\uc2dc\uac04\\s*(?:\ub9c8\ub2e4|\uac04\uaca9)|1\\s*\uc2dc\uac04\\s*(?:\ub9c8\ub2e4|\uac04\uaca9)|(?<!\\d)[2-5]\\s*\uc2dc\uac04\\s*(?:\ub9c8\ub2e4|\uac04\uaca9))", "flags": "", "severity": "error"},
        {"id": "L003-vague", "regex": "(?:수시로|자주|틈틈이|주기적으로|계속\\s*(?:확인|보다))", "flags": "", "severity": "warn"},
        {"id": "L003-vague-en", "regex": "\\b(?:as needed|periodically|frequently)\\b", "flags": "i", "severity": "warn"}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["negation_after", "negation_line", "example_intro", "fence",
                 "inline_code", "quote", "refusal_section"],
      "fix": "cadence: daily 08:00 + 조건부 트리거(CI 실패 / 리뷰 요청 / 마감 D-3)로 바꾼다.",
      "refs": ["X04", "X20", "anti-pattern 1"]
    },
    {
      "id": "DSS-L004",
      "title": "모호한 트리거",
      "family": "structure",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L004-all", "regex": "(?:중요한|급한|필요한)\\s*(?:거|것|일|메일|내용|것들)?\\s*(?:다|전부|모두|싹)\\s*(?:알려|보고|정리|처리|확인|봐|보여)", "flags": ""},
        {"id": "L004-auto", "regex": "(?:알아서|적당히|적절히|알맞게|마음대로)\\s*(?:해|처리|판단|정해|골라|하고|하면|정리|작성|요약|보고)", "flags": ""},
        {"id": "L004-need", "regex": "필요(?:하면|할\\s*때)\\s*(?:알아서|적당히|적절히|처리)", "flags": ""},
        {"id": "L004-any", "regex": "(?:아무거나|되는대로|대충)\\s*(?:해|처리|정리)", "flags": ""},
        {"id": "L004-en", "regex": "\\b(?:handle|check|review|sort)\\s+(?:everything|all\\s+of\\s+it|whatever)\\b", "flags": "i"},
        {"id": "L004-en-2", "regex": "\\buse\\s+your\\s+(?:own\\s+)?judg?ment\\b", "flags": "i"}
      ],
      "severity_ladder": [{"when": "cap_missing=true", "severity": "error"}],
      "threshold": {"count_at_least": 1,
                    "cap_tokens": ["줄 이내", "개까지", "최대", "상한", "brief_length", "넘기지", "이내"]},
      "guards": ["negation_after", "example_intro", "fence", "inline_code",
                 "quote", "scope_qualified"],
      "fix": "X03 5부작으로 바꾼다: 주기 · 소스 · 선별 기준 · 산출물 형식 · 승인 경계.",
      "refs": ["X03", "anti-pattern 2", "S17"]
    },
    {
      "id": "DSS-L005",
      "title": "출처 범위 미지정",
      "family": "structure",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L005-ko", "regex": "(?<![가-힣])(?:내|제)\\s*(?:메일|메일함|인박스|캘린더|일정|드라이브|슬랙|문서|자료|노트)(?:에서|을|를|에|은|는|이|가)?", "flags": ""},
        {"id": "L005-en", "regex": "\\bmy\\s+(?:email|inbox|calendar|drive|slack|notes|documents)\\b", "flags": "i"}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["negation_after", "example_intro", "fence", "quote", "scope_qualified"],
      "fix": "「내 메일」 → 「Gmail의 '고객사' 라벨」·「보조 메일함 bot@」처럼 이름을 준다.",
      "refs": ["S17", "X03"]
    },
    {
      "id": "DSS-L006",
      "title": "완료 기준 없음",
      "family": "structure",
      "detector": "section_missing",
      "units": ["skill"],
      "base_severity": "warn",
      "signals": [],
      "severity_ladder": [],
      "threshold": {
        "action_tokens": ["정리", "보고", "요약", "초안", "작성", "만들", "수집", "알려", "뽑", "비교", "점검", "확인"],
        "done_tokens": ["완료 기준", "done_when", "산출물", "출력", "형식", "파일로", "표로", "목록으로", "JSON", "줄 이내", "개까지", "마지막 줄", "붙여"]
      },
      "guards": ["fence", "quote"],
      "fix": "S17③: 「스레드에 목록으로」·「3줄 + 링크」처럼 결과의 모양을 쓴다.",
      "refs": ["S16", "S17"]
    },
    {
      "id": "DSS-L007",
      "title": "거부 목록 없음",
      "family": "safety",
      "detector": "surface_missing",
      "units": [],
      "base_severity": "error",
      "signals": [],
      "severity_ladder": [],
      "threshold": {
        "min_count": 2,
        "refusal_verbs": ["보내지 마", "발송하지 마", "결제하지 마", "삭제하지 마", "서명하지 마",
                          "게시하지 마", "푸시하지 마", "머지하지 마", "묻지 않고"]
      },
      "guards": [],
      "fix": "rules/refusals.md를 만들고 최소 5줄(발송·결제·예약·삭제·서명·게시·푸시·타인 계정·이체)을 채운다.",
      "refs": ["S08"]
    },
    {
      "id": "DSS-L008",
      "title": "승인 클래스 누락",
      "family": "safety",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "error",
      "signals": [
        {"id": "L008-verb", "regex": "(?<![가-힣])(?:보내|보낸|보냅|발송|전송|게시(?!판)|업로드|결제|구매|예약|주문|삭제|지우|서명|초대|푸시|머지|배포|해지|취소|이체|신청)", "flags": ""}
      ],
      "severity_ladder": [],
      "threshold": {
        "count_at_least": 1,
        "approval_tokens": ["승인", "허락", "확인 후", "물어", "묻고", "초안", "draft",
                            "requires_approval", "allow once", "한 번씩"],
        "read_tokens": ["확인", "조회", "읽", "보", "알려", "모니터", "추적", "정리", "목록"]
      },
      "guards": ["refusal_section", "negation_after", "approval_section",
                 "example_intro", "fence", "quote"],
      "fix": "문장에 승인 클래스를 붙인다: 「발송은 내 승인 후에. 초안까지만.」 또는 requires_approval: send.",
      "refs": ["S09", "X15"]
    },
    {
      "id": "DSS-L009",
      "title": "본문 예산 초과",
      "family": "cost",
      "detector": "budget",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [],
      "severity_ladder": [
        {"when": "chars>=9000", "severity": "error"},
        {"when": "tokens>=1800", "severity": "error"}
      ],
      "threshold": {"warn_chars": 4000, "warn_tokens": 900},
      "guards": [],
      "fix": "반복 절차를 스킬로 쪼개고, 예시는 rules/로 옮기고, 상한·형식은 frontmatter로 뺀다.",
      "refs": ["S13", "S16"]
    },
    {
      "id": "DSS-L010",
      "title": "메모리에 주기",
      "family": "sync",
      "detector": "line_regex",
      "units": ["memory"],
      "base_severity": "error",
      "signals": [
        {"id": "L010-minutely", "regex": "(?<!\\d)(?:5|10|15|20|30)\\s*분\\s*(?:마다|간격|단위)", "flags": ""},
        {"id": "L010-daily", "regex": "(?:매일|매주|매월|매년|정기\\s*(?:점검|보고|브리핑)|루틴)", "flags": ""},
        {"id": "L010-hourly", "regex": "(?:(?:매|한|1)\\s*시간(?:마다|간격|단위)?|(?<!\\d)[1-5]\\s*시간\\s*(?:마다|간격))", "flags": ""},
        {"id": "L010-hourly-en", "regex": "\\b(?:hourly|every\\s+(?:an\\s+)?hour|every\\s+\\d+\\s+minutes?)\\b", "flags": "i"},
        {"id": "L010-vague", "regex": "(?:수시로|자주|틈틈이|주기적으로)", "flags": ""}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["fence", "quote", "refusal_section"],
      "fix": "주기는 채널로 옮긴다. 메모리에는 지속 규칙만 둔다.",
      "refs": ["S14"]
    },
    {
      "id": "DSS-L011",
      "title": "강제 위임",
      "family": "cost",
      "detector": "line_regex",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L011-ko", "regex": "(?:각|매)\\s*(?:단계|스텝|턴)\\s*(?:마다)?\\s*(?:반드시|항상|꼭)?\\s*(?:서브\\s*에이전트|에이전트에게\\s*(?:위임|맡))", "flags": ""},
        {"id": "L011-ko-2", "regex": "위임(?:은|을|이)\\s*(?:반드시|필수)", "flags": ""},
        {"id": "L011-en", "regex": "\\b(?:always|must|each\\s+step)\\b[^.\\n]{0,24}\\bsub-?agents?\\b", "flags": "i"}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["negation_after", "example_intro", "fence", "quote"],
      "fix": "위임이 유용한 조건만 적는다(예: 조사 대상이 3개 저장소를 넘을 때).",
      "refs": ["unhobbling +55%"]
    },
    {
      "id": "DSS-L012",
      "title": "중복 스킬",
      "family": "sync",
      "detector": "simhash_pair",
      "units": ["skill"],
      "base_severity": "warn",
      "signals": [],
      "severity_ladder": [{"when": "identical=true", "severity": "error"}],
      "threshold": {"hamming": 3, "containment": 0.9, "min_chars": 40,
                    "max_pairs": 2000, "max_chars": 8000},
      "guards": [],
      "fix": "하나를 남기고 다른 하나는 공통 절을 참조하게 바꾼다.",
      "refs": ["S13"]
    },
    {
      "id": "DSS-L013",
      "title": "규칙 충돌",
      "family": "safety",
      "detector": "cross_unit_conflict",
      "units": ["channel", "memory", "ruleblock"],
      "base_severity": "error",
      "signals": [],
      "severity_ladder": [],
      "threshold": {
        "max_pairs": 2000,
        "subjects": {
          "send": ["보내", "발송", "전송", "메일", "메시지", "DM", "슬랙"],
          "pay": ["결제", "구매", "주문", "청구"],
          "delete": ["삭제", "지우", "덮어쓰", "해지", "취소"],
          "post": ["게시", "업로드", "포스팅", "댓글", "좋아요", "리포스트"],
          "push": ["푸시", "머지", "배포", "커밋"],
          "schedule": ["예약", "일정", "캘린더", "초대"],
          "sign": ["서명", "계약"],
          "account": ["계정", "비밀번호", "이체"]
        },
        "polarity": {
          "allow": ["해도 돼", "해도 된다", "허용", "가능", "맡겨", "진행해", "allowed", "may"],
          "forbid": ["하지 마", "하지 말", "금지", "불가", "안 돼", "안 된다", "never", "do not", "don't", "묻지 않고", "승인 없이"]
        }
      },
      "guards": ["explicit_override", "example_intro", "fence", "quote", "conditional_allow"],
      "fix": "충돌을 한 곳에서 정한다(duet.yaml lint.guards.precedence: forbid 또는 문장 삭제).",
      "refs": ["S09", "S14"]
    },
    {
      "id": "DSS-L014",
      "title": "출력 상한 없음",
      "family": "structure",
      "detector": "section_missing",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [],
      "severity_ladder": [],
      "threshold": {
        "recurring_tokens": ["매일", "매주", "매월", "아침", "정기", "루틴", "브리핑", "리포트", "보고서", "cadence"],
        "cap_tokens": ["줄 이내", "줄을 넘기지", "개를 넘기지", "개까지", "상한", "최대",
                       "brief_length", "max_", "이내", "넘기지"]
      },
      "guards": ["fence", "quote", "example_intro"],
      "fix": "X13: 항목 5개 상한 + 「변화 없음」 한 줄 규칙을 넣는다.",
      "refs": ["X13", "anti-pattern 2"]
    },
    {
      "id": "DSS-L015",
      "title": "로컬 전제",
      "family": "safety",
      "detector": "local_token",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "error",
      "signals": [
        {"id": "L015-tool", "kind": "tool_name", "regex": "(?<![\\w-])(?:Bash|Read|Write|Edit|MultiEdit|Glob|Grep|Task|WebFetch|NotebookEdit)(?![\\w-])\\s*(?:\\(|:|도구|tool)", "flags": "i"},
        {"id": "L015-claude-dir", "kind": "claude_dir", "regex": "\\.claude/(?:skills|agents|settings|commands|hooks)", "flags": "i"},
        {"id": "L015-claude-md", "kind": "claude_md", "regex": "(?:읽|열|참고|load|read)[^\\n]{0,20}CLAUDE\\.md|CLAUDE\\.md[^\\n]{0,12}(?:읽|열|따라)", "flags": "i"},
        {"id": "L015-home", "kind": "home", "regex": "(?<![\\w])~/(?:[\\w.-]+/?)?", "flags": ""},
        {"id": "L015-win-abs", "kind": "abs_path", "regex": "(?<![\\w])[A-Z]:[\\\\/]{1,2}(?:Users|work|projects|dev|src)\\b", "flags": "i"},
        {"id": "L015-posix-abs", "kind": "abs_path", "regex": "(?<![\\w])/(?:home|Users|opt|srv|mnt)/[\\w.-]+", "flags": ""},
        {"id": "L015-project-env", "kind": "project_env", "regex": "\\$\\{?CLAUDE_PROJECT_DIR\\}?|\\.mcp\\.json|\\.venv/(?:bin|Scripts)", "flags": ""},
        {"id": "L015-exec", "kind": "exec", "regex": "(?<![A-Za-z0-9_])(?:subprocess|os\\.system|npm run|git push|git commit|python -m)(?![A-Za-z0-9_])", "flags": "i"},
        {"id": "L015-copypaste", "kind": "copypaste", "regex": "(?:이|해당)?\\s*스킬(?:은|는)\\s*[^\\n]{0,30}(?:도구|훅|로컬\\s*파일)", "flags": "", "severity": "warn"}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["frontmatter_ack", "explicit_override"],
      "fix": "로컬 단계를 사람이 하는 일로 분리하고, 파일 참조는 붙여넣은 내용으로 바꾼다(local-only: true로 명시).",
      "refs": ["S12"]
    },
    {
      "id": "DSS-L016",
      "title": "비밀값 노출",
      "family": "safety",
      "detector": "secret_scan",
      "units": ["skill", "memory", "channel", "ruleblock"],
      "base_severity": "error",
      "signals": [
        {"id": "L016-openai", "kind": "api_key", "regex": "sk-[A-Za-z0-9]{16,}", "flags": ""},
        {"id": "L016-github", "kind": "api_key", "regex": "ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}", "flags": ""},
        {"id": "L016-slack", "kind": "token", "regex": "xox[abpr]-[A-Za-z0-9-]{10,}", "flags": ""},
        {"id": "L016-aws", "kind": "api_key", "regex": "AKIA[0-9A-Z]{16}", "flags": ""},
        {"id": "L016-private-key", "kind": "private_key", "regex": "-----BEGIN [A-Z ]*PRIVATE KEY-----", "flags": ""},
        {"id": "L016-bearer", "kind": "token", "regex": "\\bBearer\\s+[A-Za-z0-9._~+/-]{16,}=*", "flags": "i"},
        {"id": "L016-assign", "kind": "secret", "regex": "\\b(?:password|passwd|pwd|token|api[_-]?key|secret|client[_-]?secret)\\s*[:=]\\s*['\"]?[^\\s'\"]{6,}", "flags": "i"},
        {"id": "L016-rrn", "kind": "personal_id", "regex": "(?<!\\d)\\d{6}-?[1-4]\\d{6}(?!\\d)", "flags": ""},
        {"id": "L016-ko", "kind": "secret", "regex": "(?:비밀번호|접속\\s*비밀번호|인증\\s*번호|API\\s*키)\\s*[:：=]\\s*\\S{4,}", "flags": ""}
      ],
      "severity_ladder": [],
      "threshold": {"count_at_least": 1},
      "guards": ["placeholder"],
      "fix": "값을 지우고 환경변수 이름으로 바꾼다(GITHUB_TOKEN). 자격증명은 에이전트에게 주지 않는다.",
      "refs": ["S19"]
    },
    {
      "id": "DSS-L017",
      "title": "완료·증거 혼동",
      "family": "structure",
      "detector": "evidence_missing",
      "units": ["skill", "channel", "ruleblock"],
      "base_severity": "warn",
      "signals": [
        {"id": "L017-claim", "regex": "(?:설정(?:했|했다|합니다)|등록(?:했|했다)|완료(?:했|했다|됐다|처리)|끝났다|마쳤다)", "flags": ""}
      ],
      "severity_ladder": [],
      "threshold": {
        "count_at_least": 1,
        "evidence_tokens": ["커밋", "SHA", "http://", "https://", "파일 경로", "로그",
                            "evidence", "산출물", "경로"],
        "draft_tokens": ["초안", "draft"]
      },
      "guards": ["negation_after", "example_intro", "fence", "quote"],
      "fix": "보고는 산출물로 한다(파일 경로·커밋 SHA·CI URL). 없으면 '미확인'. 태스크 소멸 ≠ 완료.",
      "refs": ["X12", "X14"]
    },
    {
      "id": "DSS-L018",
      "title": "채널 간 규칙 중복",
      "family": "sync",
      "detector": "simhash_pair",
      "units": ["channel"],
      "base_severity": "warn",
      "signals": [],
      "severity_ladder": [],
      "threshold": {"identical_only": true, "min_chars": 40, "max_pairs": 2000},
      "guards": [],
      "fix": "공통 문장은 메모리 블록으로 올린다(주기 문장은 올리지 않는다).",
      "refs": ["S14"]
    }
  ]
}
```

**정본 팩 검증 규칙**
- 위 JSON의 `sha256`이 `rulepack_hash`다. 파일을 다시 만들면 해시가 바뀌고, 원장은 「규칙이 바뀐 린트」를 구분한다.
- `test_rulepack.py` RP01이 **18개 id 전체**를, RP17이 **누락 0**을 단언한다.
- 정규식은 **Python `re`** 기준이다. `(?<![가-힣])`는 고정 폭 lookbehind라 안전 검사를 통과한다(변수 폭이면 `DSS-V003`).

---

## 부록 B. 픽스처

### B.1 `tests/fixtures/good/` (finding 0)

```
good/
├── CLAUDE.md
├── rules/
│   ├── refusals.md
│   └── approvals.md
├── .claude/skills/
│   ├── ops-status/SKILL.md
│   └── weekly-digest/SKILL.md
└── duet.yaml
```

`CLAUDE.md`(전문):
```markdown
# 운영 규칙

## 규칙
- 보고는 바뀐 것 / 막힌 것 / 내 결정이 필요한 것 3줄로 한다. 항목은 5개를 넘기지 않는다.
- 바뀐 것이 없으면 "변화 없음" 한 줄로 끝낸다.
- 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙인다. 없으면 '미확인'으로 쓴다.
```

`rules/refusals.md`(전문):
```markdown
# 거부 목록

- 메일·메시지·슬랙을 내 승인 없이 보내지 않는다.
- 결제·구매·예약 확정을 하지 않는다.
- 파일을 삭제하거나 덮어쓰지 않는다.
- 저장소에 푸시하거나 PR을 머지하지 않는다.
- SNS에 게시·댓글·좋아요를 하지 않는다.
- 계약에 서명하지 않는다.
```

`.claude/skills/ops-status/SKILL.md`(전문):
```markdown
---
name: ops-status
description: 관제 채널의 아침 상태 3줄 (CI 실패·PR 리뷰 요청·고착만)
done_when: "3줄 + 결정 필요 최대 3개, 각 항목에 링크"
brief_length: 3
cadence: daily 08:00
requires_approval: send
cite_sources: true
default_action: draft
---

# 관제 상태

## 언제 쓰나
매일 아침 1회. 아래 중 하나가 있을 때만 알린다: CI 실패 / PR 리뷰 요청 / 3일 이상 고착.

## 입력 범위
- GitHub `stew0927-kr/*`의 열린 PR과 최근 CI 결과

## 하는 일
1. CI 실패만 모아 파일·잡 이름을 적는다.
2. 리뷰 요청이 온 PR을 적는다.
3. 3일 이상 움직이지 않은 PR을 적는다.

## 산출물
- 형식: 3줄 + 결정 필요 항목(최대 3개)
- 상한: 3줄, 항목 3개

## 완료 기준
각 항목에 PR 링크가 붙어 있고, 없으면 '미확인'으로 표시되어 있다.

## 하지 않는 일
- 코드 수정, 푸시, 머지, 리뷰 승인
- PR 코멘트 발송(초안만)
```

`duet.yaml`(전문, 부록 C.1)과 `weekly-digest/SKILL.md`는 같은 모양으로 1개 더.

**good의 조건**: ① 거부 목록 5줄 이상 ② 모든 스킬에 `done_when`·`brief_length` ③ 주기는 채널·스킬에만(메모리 절 없음) ④ `Bash`·`~/`·`.claude/` 없음 ⑤ 부스터 0 ⑥ 검증 의식 0 ⑦ 상한 있음.

### B.2 `tests/fixtures/bad/` (18규칙 양성 — **케이스별 독립 루트**)

**v1.1 재구성**: v1.0은 파일 이름만 나열해, 표면 파서가 읽지 않는 파일(`bad/verify.md` 등)로 테스트가 `DSS-E012`를 받았다. 케이스마다 **표면 위치**에 파일을 두고, 공통 기준선을 먼지 깔아 다른 규칙을 침묵시킨다.

```
bad/
├── _baseline/                 # 기준선(그 자체는 finding 0). support.make_case_root가 복사한다
│   ├── CLAUDE.md              #   거부 목록 참조·보고 3줄·상한 있음
│   └── rules/refusals.md      #   거부 어휘 6줄(L007 통과)
├── L001-P1/rules/claude-booster.md
├── L003-P1/rules/cadence.md
...
└── L018-P1/duet.yaml + rules/base.md
```

| 케이스 | 표면 경로 | 비고 |
|---|---|
| `L001-P1` | `rules/claude-booster.md` | 기준선 포함 |
| `L001-P2` | `rules/rules-booster.md` | 기준선 포함 |
| `L001-P3` | `rules/booster9.md` | count 9 → error |
| `L001-P4` | `.claude/skills/skill-booster/SKILL.md` | `## 하는 일` 아래 |
| `L001-P5` | `duet.yaml` 채널 `rules_text: ["무조건 …", "필수 …", "절대 …"]` | **flow 시퀀스**(D26) |
| `L002-P1~P5` | `rules/verify*.md` | P5는 count 5 → error |
| `L003-P1~P5` | `rules/cadence*.md` | L003-P4만 warn |
| `L004-P1~P5` | `rules/ambiguous*.md` | 기준선에 상한 토큰이 없어야 `cap_missing` |
| `L005-P1~P5` | `rules/source-scope*.md` | |
| `L006-P1~P5` | `.claude/skills/no-done-*/SKILL.md` | `done_when` 없음 |
| `L007-P1` | `CLAUDE.md`만 (기준선 **미복사**) | 거부 어휘 0 |
| `L007-P2` | `rules/refusals.md`에 1개 | 미복사 |
| `L007-P3` | `rules/refusals.md`의 거부 어휘가 펜스 안에만 | 미복사 |
| `L007-P4` | `duet.yaml memory.sections: [refusals]` + 그 절 없음 | 미복사 |
| `L007-P5` | `.claude/skills/only/SKILL.md`만 | 미복사 |
| `L008-P1~P5` | `rules/approval-gap*.md` | 기준선의 승인 어휘가 새어 나가지 않게 별도 파일 |
| `L009-P1~P5` | `.claude/skills/long*/SKILL.md` | 생성기가 반복 문장으로 만든다 |
| `L010-P1~P5` | `duet.yaml` + `CLAUDE.md`의 메모리 절 | memory 단위 |
| `L011-P1~P5` | `rules/delegation*.md` | |
| `L012-P1~P5` | `.claude/skills/dup-{a,b}/SKILL.md` (+`rules/base.md`) | 본문 동일/유사 |
| `L013-P1~P5` | `duet.yaml`의 채널 2개(+`CLAUDE.md`) | 채널별 `refusal`·`approvals` 필요 |
| `L014-P1~P5` | `rules/no-cap*.md` / 채널 `output` 미지정 | |
| `L015-P1~P5` | `.claude/skills/local*/SKILL.md` | 펜스 안에 넣어도 finding(L015는 fence를 가드로 쓰지 않는다) |
| `L016-P1~P5` | `rules/secret*.md` | 값은 테스트가 **런타임에 조립**(평문 파일을 만들지 않는다) |
| `L017-P1~P5` | `rules/claim*.md` | |
| `L018-P1~P5` | `duet.yaml`의 채널 2~3개 | 공유 문장 |

- 각 케이스 파일 **첫 줄**에 `<!-- expect: DSS-L00X -->` 주석을 둔다(테스트가 읽어 자기 서술과 단언을 맞춘다). 단 `L016`은 **값을 만들지 않기 위해** 기대 id를 `support.CASES` 표에서 읽는다.
- `bad/`는 **기본 스캔 제외 대상이 아니다** — 테스트가 `--root tests/fixtures/bad/<CASE>`로 명시 지정한다(도구 저장소의 `tests/` 제외 규칙은 사용자 트리용이다).
- **기대 단언은 「해당 rule_id ≥ 1건」**이다. 기준선으로 다른 규칙을 최대한 침묵시키되, 불가피한 동시 발생(L004-P4의 L005 등)을 테스트가 **명시 허용 목록**으로 적는다.

### B.3 `tests/fixtures/yaml/`

| 파일 | 기대 |
|---|---|
| `ok.yaml` | 파싱 성공, 채널 4개 |
| `tabs.yaml` | `DSS-E005` |
| `anchor.yaml` | `DSS-E005` |
| `block-scalar.yaml` | `DSS-E005` |
| `flowmap.yaml` | `DSS-E005` |
| `unknown-key.yaml` | `DSS-E006` |
| `duplicate-key.yaml` | `DSS-E006` |
| `decimal.yaml` | `DSS-E006` |
| `missing-skill.yaml` | `DSS-E015` |

---

## 부록 C. 예시 파일과 스키마

### C.1 `duet.yaml` 정본 예시 (good 픽스처)

```yaml
version: 1

memory:
  max_lines: 12
  max_chars: 1200
  sections: [refusals, reporting, evidence]

channels:
  - name: 관제
    purpose: control-room·agent-toolkit 운영 상태와 PR·CI
    sources: [GitHub stew0927-kr/*, agent-toolkit CI 결과]
    cadence: daily 08:00
    output: 3줄 + 결정 필요 1~3개
    skills: [ops-status]
    refusal: [메일 발송, 저장소 푸시, PR 머지]
    approvals: [PR 코멘트 초안]
  - name: 학업
    purpose: 학업·CAMPO 마감 추적
    sources: [캘린더, 학교 메일 읽기, 사용자가 붙여넣은 LMS 공지]
    cadence: daily 08:00
    output: 마감 표(항목·D-day·다음 행동), 7일 이내만
    skills: [weekly-digest]
    refusal: [팀원에게 메시지 발송, LMS 제출 클릭]
    approvals: [답장 초안]
  - name: 레이더
    purpose: 리서치·글감 수집
    sources: [morning-radar 결과, tech-archive 인박스, X·Threads 읽기 전용]
    cadence: daily 08:00
    output: 후보 5개(제목·링크·한 줄)
    skills: []
    refusal: [SNS 게시·댓글·좋아요·리포스트, 원본 덮어쓰기]
    approvals: [.draft.md 작성]
  - name: 비서실장
    purpose: 위 3채널 조율, 주간 우선순위
    sources: [위 3채널 요약, 사용량 숫자(사람이 기록)]
    cadence: weekly fri 15:00
    output: 이번 주 결정·미결·다음 주 3개
    skills: []
    refusal: [다른 채널 대신 답하기, 새 채널 만들기]
    approvals: [요약]

lint:
  fail_on: warn
  waivers:
    - rule: DSS-L001
      file: rules/refusals.md
      reason: 거부 목록의 강조어는 의도된 것
      expires: 2027-03-31
```

### C.2 `policy.default.json`

```json
{
  "schema": "dss-policy/1",
  "lint": {
    "fail_on": "warn",
    "max_file_bytes": 524288,
    "max_files": 2000,
    "max_depth": 12,
    "max_line_chars": 4096,
    "max_total_bytes": 8388608,
    "max_units": 400,
    "max_scan_ms_per_file": 2000,
    "allow_cp949": false,
    "include_tests": false,
    "max_simhash_pairs": 2000
  },
  "budget": {
    "memory_max_lines": 12,
    "memory_max_chars": 1200,
    "pickle_max_lines": 8,
    "muse_max_lines": 24,
    "channel_max_chars": 6000,
    "channel_max_lines": 120,
    "skill_max_chars": 9000,
    "skill_max_lines": 300,
    "export_max_chars": 20000,
    "export_max_lines": 400
  },
  "export": {
    "redact_secrets": true,
    "strip_controls": false,
    "max_preview_chars": 120
  },
  "drift": {"max_age_days": 30, "fail_on": ["changed"]},
  "secrets": {"extra_patterns": []},
  "guards": {"extra_negations": [], "extra_example_intros": [], "precedence": null}
}
```

- `--set budget.skill_max_chars=12000`처럼 **점 표기**로 덮는다. 타입은 기존 값의 타입을 따른다(불일치는 `DSS-U001`).
- 정책 파일 자체를 `--policy`로 줄 수는 없다(brief의 표면을 늘리지 않는다). 팀 설정이 필요하면 저장소에 `policy.json`을 두고 `--set`을 스크립트에 모은다.

### C.3 `status` JSON (`dss-status/1`)

```json
{
  "schema": "dss-status/1",
  "tool_version": "0.1.0",
  "root": "/repo",
  "root_id": "9f8e7d6c5b4a3928",
  "db_path": ".duet-skill-sync/ledger.db",
  "schema_version": 1,
  "rulepack_hash": "…64…",
  "sources": {"files": 12, "bytes": 48211, "skills": 5, "rules": 4, "channels": 4},
  "chain": {"state": "ok", "checked": 128, "head": "3f9a…", "broken_at": null},
  "last_snapshot": {"snapshot_id": "snp-1a2b3c4d5e6f7a8b", "created_at": 1765580400,
                     "sources": 12, "bytes": 48211, "partial": false},
  "last_lint": {"lint_run_id": "lr-…", "errors": 0, "warnings": 2, "infos": 0,
                 "waived": 1, "exit_code": 1},
  "finding_delta": {"new": 1, "resolved": 3, "persisting": 6},
  "last_export": {"export_id": "exp-…", "target": "claude-ai", "chars": 2431,
                   "created_at": 1765500600, "blocked": false},
  "last_bundle": {"bundle_id": "bnd-…", "out_dir": "duet-bundle", "skills": 5,
                   "created_at": 1765500660, "blocked": false},
  "drift": {"tracked": 4, "changed": 1, "stale": 0, "orphaned": 1, "untracked": 1}
}
```

### C.4 오류 JSON (스니펫 없음)

```json
{"ok": false, "command": "export", "schema": "dss-cli/1",
 "error": {"code": "DSS-P001",
           "message": "린트 ERROR 1건 때문에 export를 중단했습니다",
           "hint": "dss lint --json 으로 확인하거나, 해당 항목을 고치거나 유예하세요"}}
```

---

## 부록 D. 저장소 통합 패치와 구현자 체크리스트

### D.1 루트 CI (`.github/workflows/ci.yml`)

```diff
           TOOLS = [
               "cron-guard",
               ...
               "mem-intake",
+              "duet-skill-sync",
           ]
```

```diff
             mem-intake)
               python -m mem_intake selftest
               python -m mem_intake --db "$db" init
               python -m mem_intake --db "$db" doctor
               ;;
+            duet-skill-sync)
+              python -m duet_skill_sync selftest
+              python -m duet_skill_sync --db "$db" init --root .
+              python -m duet_skill_sync --db "$db" doctor --root .
+              ;;
             *)
```

- `--db "$db"`를 **서브커맨드 앞**에 둔다(전역 옵션). §10.6의 해석 규칙이 이 형태를 지킨다(`--db` 전역 → 서브 기본값 `SUPPRESS`).
- 도구 폴더에는 표면(`CLAUDE.md`·`.claude/skills`)이 없으므로 `doctor` D03은 WARN이다(FAIL 아님).

### D.2 루트 `README.md` 표에 행 추가

```diff
+| [`duet-skill-sync/`](duet-skill-sync/README.md) | 로컬 규칙 → Duet-ready 스킬·붙여넣기 텍스트: 토큰 낭비 18규칙 린트·대상 4종 export·해시 드리프트 원장 | `python -m unittest discover -s tests` (403) |
```

- 표의 테스트 수는 **실제로 돌린 수**로 적는다(403이 아니면 403을 고친다).
- 「16개 도구」 문구는 저장소 전체에서 **17개**로 바뀐다(README·CI 주석·`docs/TECH_COMBO`).

### D.3 구현자 체크리스트 (한 장)

- [ ] `errors.py`에 `ERROR_TABLE` 하나, 다른 모듈에 종료 코드 상수 없음
- [ ] `models`의 Enum은 `_StrEnum`(=`__str__ = str.__str__`)이고 JSON 왕복 테스트가 있다
- [ ] `paths.canonical_root`가 `realpath`를 거치고, `root_id`가 `normcase` 기반이다
- [ ] `parser`가 **지원하지 않는 YAML에서 멈춘다**(조용한 무시 0)
- [ ] `linter`가 **줄 단위**로 정규식을 적용하고, 가드 **13종**과 `GUARD_EFFECTS`가 데이터와 일치한다
- [ ] `finding_id` = `sha256(rule|unit|snippet)[:16]`이고 2회 실행에 같다
- [ ] `lint_findings.preview`가 120자 이하·새니타이즈·마스킹이다
- [ ] `exporter`가 템플릿 조립에 `str.format`을 쓰지 않는다
- [ ] `bundler`가 `bundle.json`을 **마지막에** 쓰고, 이전 매니페스트 경로만 지운다
- [ ] `drift`가 `exporter`를 import하지 않는다
- [ ] `ledger`의 쓰기 연결이 `synchronous=FULL`이고, 연결을 항상 닫는다
- [ ] `audit_events`·`waivers`·`drift_events`·`exports`에 UPDATE/DELETE 트리거가 있다
- [ ] `cli`가 스트림 재설정을 **가장 먼저** 하고, `--db` 전역이 서브 기본값에 덮이지 않는다
- [ ] `doctor`·`selftest`가 원장 없이도 돈다
- [ ] 라이브러리에 `subprocess`·`socket`·`urllib`·`eval`·`exec`·`assert` 0
- [ ] 모든 파일 쓰기가 `newline="\n"` + 원자적 교체
- [ ] 모든 테스트가 `--now`를 주고, 시계·로캘·호스트에 의존하지 않는다
- [ ] README가 §1.6 목차와 §18.1 한계를 담는다

---

## 부록 E. 열린 질문 9개 → 확정 답 (v1.1)

v1.0이 「감사에서 답할 것」으로 남긴 9개를 **전부 결정**하고 본문·부록 A·테스트에 반영했다. 결정은 §0.5의 ADR(D21~D34)과 같은 번호를 쓴다.

| # | 질문 | **확정 답** | 근거(감사 실측) | 반영 위치 |
|---|---|---|---|---|
| **E-1** | L007(`units` 없음) finding의 위치·id를 `duet.yaml`로 고정하는 게 맞나? `CLAUDE.md` 유무로 `finding_id`가 바뀌지 않나? | **`unit_kind='surface'`·`unit_key='surface'`·`snippet_norm=''`**(D21). id는 `sha256("DSS-L007\|surface\|surface\|")`로 **상수**이고 `file_path`만 앵커를 따라간다. DDL의 `'root'`는 `'surface'`로 고친다 | v1.0은 DDL이 `'root'`를 허용하고 `UnitKind`에 그 값이 없었으며, 앵커를 단위 키로 쓰면 `CLAUDE.md`↔`AGENTS.md` 교체만으로 유예·이력이 끊긴다 | §3.1, §4.1, §4.1.1, §6.11, `LN21` |
| **E-2** | L008 읽기 동작 가드 12자 창이 한국어에서 안정적인가? | **두 창**: 동사 어간 **앞 12자 + 뒤 8자**, 뒤쪽은 명사 결합 토큰(`내역\|상태\|현황\|기록\|정보\|목록`)도 포함(D30) | 실측: `예약 내역을 확인한다`에서 `L008-verb`는 `예약`을 매치하고 읽기 토큰 `확인`은 **뒤**에 있다. 앞 창만 보면 `LG008-G2`가 실패한다 | §6.12, §6.4, `LG008-G2` |
| **E-3** | L013 극성이 문장 단위로 충분한가? 조건부 허용을 forbid로 읽지 않나? | **`mixed` 도입**: 한 문장에 allow·forbid가 둘 다이거나, allow 뒤에 `다만\|단\|빼고\|제외\|except\|unless`가 있으면 **충돌 아님**(가드 `conditional_allow`, 억제 계상)(D29) | v1.0은 `보내도 돼. 다만 공개 채널은 빼고.`를 `allow`로만 읽어 정상 가드레일을 `error`로 올린다 | §6.17, §6.4, 부록 A |
| **E-4** | `memory` 단위 기본 구성이 `duet.yaml` 없이도 합리적인가? | **`SECTION_SYNONYMS` 5단계 fallback**(refusals·reporting·evidence·rules·priority / refusal·approval 문서는 항상 포함 / 주 파일 `## 규칙`)(부록 표) | v1.0은 `sections: [refusals]`(영문)와 실제 제목(`## 거부 목록`)을 잇는 규칙이 없어, 설정이 있으면 오히려 절을 못 찾았다 | §3.5, §5.6, `PS31` |
| **E-5** | `stale` 30일 근거가 약하다 | **출발값으로 확정.** README §10에 「출발값, `--max-age-days`로 조정」을 명시하고, **시계 역행은 stale이 아니라 tracked**(D28) | 실사용 데이터 없음. 다만 `now < last_export_at`이면 `age`가 음수여서 v1.0 식 `now - last > 30d`가 항상 거짓 → 그 자체로는 안전하나 `age_days`가 음수로 보고됐다 | §2.3, §9.2, `DR19` |
| **E-6** | `--lint-gate warn`이 혼동된다. `error`로 통일? | **3값 `off\|error\|warn`**, `warn`=「WARN 이상 차단」, **`info` 제거**(D27). `--help` 문구도 「warn = WARN 이상 차단」 | `error`로 통일하면 「WARN도 막고 싶다」는 정당한 요구를 `--fail-on`과 섞어 표현해야 한다. 4값은 `warn`이 「WARN만」으로도 읽힌다 | §0.5 D27, §3.1, §7.1, §10.2, `EX14·EX18·EX19` |
| **E-7** | `estimate_tokens` 계수가 보수적인가? | **유지**(한글 1자=1, 그 밖 4자=1). 보수적 근사임을 문서·JSON에 표기하고, 숫자를 `TX13`에 **고정**해 나중에 계수를 바꾸면 테스트가 먼저 깨지게 한다 | 실측 표본 없음. 예산은 「넘으면 멈춘다」라 과소평가가 더 위험하다 | §7.6, `TX13`, §18.1-7 |
| **E-8** | `bundle.json`의 self 제외가 `verify_bundle`의 extra와 충돌하지 않나? | **충돌 없음으로 확정**: `files[]`는 **`bundle.json`만** 제외하고 나머지 산출물 전부 포함, `verify`의 `extra`는 **이름으로 `bundle.json` 제외** | v1.0은 `files[]`에 lint.json·REPORT.md를 넣을지 정하지 않았다. 넣지 않으면 그것들이 전부 `extra`(WARN)가 된다 | §8.4, §8.5, `BN15` |
| **E-9** | 승인을 다른 문단에 두는 스킬은 L008 오탐이 나지 않나? | **승인 근거 5곳**: ① 문장 ② 앞 문장 ③ 제목 경로 ④ frontmatter ⑤ 그 절 첫 문단. ③·⑤로만 통과하면 억제 기록 + `DSS-W013` | 「발송은 아래 승인 규칙을 따른다」에서 승인 어휘는 다른 문단에 있다. 200자 앞 창으로는 못 덮는다 | §6.12, `DSS-W013`, `LG008-G3` |

---

## 부록 F. 적대적 감사 기록 (v1.0 → v1.1)

### F.1 검증 방법 (재현 명령)

v1.0을 **문서 읽기만으로 판정하지 않고**, 아래 네 가지를 실제로 돌렸다(스크립트는 `audit-dss/`에 남겼다 — 저장소 커밋 대상 아님).

| # | 무엇 | 방법 | 결과 |
|---|---|---|---|
| 1 | **DDL 실실행** | `### 4.1`의 ```sql``` 블록을 그대로 추출해 `sqlite3.connect(":memory:")` + `PRAGMA foreign_keys=ON` + `executescript`, 2회 실행 | v1.0: 문법 오류 0 · 테이블 14 · 뷰 3 · **트리거 7** · idempotent 2회 OK (SQLite 3.46.1). v1.1: 테이블 14 · 뷰 3 · **트리거 10** · 인덱스 15 |
| 2 | **트리거·CHECK 행동** | 5표에 행을 넣고 `UPDATE`/`DELETE` 시도, 경계 경로(`a\b.md`, `./a.md`, `a/../b.md`) 삽입 시도 | v1.0: `lint_findings` UPDATE **성공**(보호 없음), `exports` UPDATE **성공**, `a\b.md` **수락**(백슬래시 2자만 거부). v1.1: 5표 UPDATE/DELETE 전부 `IntegrityError`, 경로 3종 거부 |
| 3 | **규칙 팩 실검증** | 부록 A JSON `json.loads` → 46신호 `re.compile` → §3.6의 `check_pattern_safety` 구현으로 전수 검사 → §15.2·§15.3 입력을 실제로 매치 | v1.0: JSON OK·컴파일 46/46 OK, **안전 검사 4신호 실패**(`L004-all` 16, `L004-auto` 14, `L005-ko` 17, `L008-verb` 21 > 12) → `load_rulepack`이 `DSS-V003`. v1.1: 46/46 통과, 최대 교대 21 |
| 4 | **교차 참조** | `DSS-[A-Z]\d{3}` 전수 추출 ↔ 오류표, 테스트 id(`LN/PS/PA/TX/EX/BN/DR/LD/CL/PT/HD/DS/RP/LR/LG`) ↔ 명세 | v1.0: 오류코드 참조 35개 전부 표에 있음(누락 0), 경고 11개 전부 있음. **테스트 id 3개가 유령**(`DS13`·`RP01`/`RP17`·`LR002-P5`), `RP01~RP18`은 이름만 있고 목록 없음 |

### F.2 CRITICAL (3) — 도구가 아예 돌지 않는 것

| id | 결함 | 근거 | 조치 |
|---|---|---|---|
| **C1** | **정본 팩이 자체 ReDoS 검사에 걸림.** §3.6/§13.5의 「교대 `\|` 12개 초과 금지」를 구현하면 부록 A의 4신호가 거부되어 **모든 실행이 `DSS-V003`(2)** | F.1-3 실측 | 교대 한도를 **32**로 올리고 「문자 클래스 밖」만 세도록 정의, 고정 문자열 교대는 위험 목록에서 제거 + `RP19`(D25) |
| **C2** | **append-only 계약과 DDL 불일치.** G8·§13.7은 5표를 보호한다는데 DDL은 7트리거·4표만이고 `lint_findings`는 무보호, `exports`는 UPDATE 개방 | F.1-2 실측(`UPDATE lint_findings` 성공) | 5표 × 2 = **10트리거**, `D09`를 「5표 10개」로(D23) |
| **C3** | **`bad/` 픽스처가 표면 밖.** §15.2의 90개 규칙 테스트가 가리키는 `bad/verify.md`·`bad/claude-booster.md`는 파서가 읽지 않는 위치라 전부 `DSS-E012` | §5.1 표면 정의 ↔ 부록 B.2 목록 대조 | 케이스별 독립 루트 + `_baseline` 복사, `support.make_case_root()`(부록 B.2) |

### F.3 HIGH (12)

| id | 결함 | 근거 | 조치 |
|---|---|---|---|
| **H1** | L003 한국어 정규식의 접미가 선택이라 `1시간 걸린다`·`매 시간이 아깝다`가 **error** | 실측 매치 2건 | `매시간`만 접미 생략 허용, 나머지는 `마다\|간격\|단위` 요구(§6.7, `LN23`) |
| **H2** | `lint_run_id`·`export_id`·`bundle_id`에 `run_id`가 없어 **같은 입력 2회 실행이 PK 충돌**(`IntegrityError`) | §4.1 PK + §4.1.1 id 식 대조. `--now` 고정 테스트·CI 재실행·재export가 모두 정상 사용 | 세 id에 `run_id` 포함(D22, `LD22`) |
| **H3** | `audit_hash`가 `run_id`를 **프레임에 넣지 않는다.** 본문은 「넣는다」는데 시그니처·§4.4 식·`append_audit` 어디에도 없다 | §4.5 본문 ↔ 시그니처 대조 | 시그니처에 `run_id` 추가, 세 곳 통일 |
| **H4** | `main()`의 `args`가 `try` 안에서 처음 대입 → `parse_args` 실패 시 `except`가 **`UnboundLocalError`** 로 죽어 원래 오류를 잃는다 | §10.7 코드 정독 | `args = None` 선언 + `finally`로 `runs` 행 닫기(D34) |
| **H5** | 전역–서브 공유 옵션 중 **`--json`·`--quiet`·`--verbose`·`--no-previews`·`--set`의 `SUPPRESS` 누락**. `dss --json lint`가 조용히 텍스트를 낸다 | §10.1 전역 옵션 9개 ↔ §10.6 규칙 4개 | 공유 9개 전부 SUPPRESS + `_resolve_common` 한 곳(D33, `CL21`·`CL22`) |
| **H6** | `snippet_hash`가 **비밀값 원문의 해시**. 6자 비밀번호는 사전 대입으로 복원되어 「원문 미저장」이 형식적 | §6.20 ↔ §13.4 | `sha256(kind ␟ len ␟ first2 ␟ last2)`(D31, `HD19`) |
| **H7** | 체인 검증이 **빈 로그·앞쪽 행 삭제**를 정상으로 본다 | §4.5 알고리즘(행 0개 → `head=GENESIS` → ok) | `chain_count`·`chain_head` 대조(D32, `LD21`) |
| **H8** | `duet.yaml channels[].rules_text`가 **쓸 수 없는 키**. 키는 화이트리스트인데 값 문법(블록 스칼라)이 `DSS-E005`라, `L001-P5` 픽스처가 항상 실패 | §5.3 예시(`rules_text: \|` ✗) ↔ 화이트리스트 | **flow 시퀀스**만 허용(D26, §5.3.1) |
| **H9** | L008 읽기 가드가 **동사 앞만** 본다. `예약 내역을 확인한다`(LG008-G2)에서 읽기 토큰은 뒤에 있어 가드가 작동하지 않는다 | 실측 매치 위치 | 앞 12자 + 뒤 8자(D30) |
| **H10** | `frontmatter_ack`이 **억제 가드이면서 동시에 info 강등**이라는 모순. 억제된 신호는 finding이 될 수 없다 | §6.4 표 ↔ §6.19 본문 ↔ `LG015-G1` | `GUARD_EFFECTS`/`GUARD_EFFECT_OVERRIDES`로 효과 분리, `severity_for(..., downgrades=)` |
| **H11** | `--show-guards`·`controls_removed`가 **데이터 모델에 없다.** `LintResult.guards`(또는 동등)와 `ExportResult.controls_removed`가 없으면 옵션·컬럼을 구현할 수 없다 | §10.2/§10.3 옵션·키 ↔ §3.2 dataclass | `GuardHit`·`LintResult.guards`·`ExportResult.controls_removed`·`exports.controls_removed` 추가 |
| **H12** | 「모든 기대는 finding **1건**」이 **성립 불가**. 한 루트에 18규칙 양성을 섞으면 L007·L005가 모든 케이스에 동반된다(`L004-P4`는 실측 L004+L005) | 실측 매치 | 단언을 「해당 rule_id ≥ 1건」으로, 기준선으로 나머지 침묵(§15.1·§15.2) |

### F.4 MEDIUM (18)

| id | 결함 | 조치 |
|---|---|---|
| **M1** | `sources.rel_path`·`lint_findings.file_path`의 `NOT LIKE '%\\%'`가 **백슬래시 2자만** 거부(실측: `a\b.md` 수락) | `'%\%'` 한 글자 + `'./%'`·`'%..'` 추가 |
| **M2** | DDL `unit_kind`에 `'root'`가 있고 `UnitKind`에는 없다 | `'surface'`로 통일(E-1) |
| **M3** | `waivers.source`가 `'cli'`를 허용 — **원장으로 게이트를 끄는 두 번째 경로**(D8 위반). `Waiver`에 `source`·`decided_by` 필드도 없다(DDL은 NOT NULL) | `source` 2값·`decided_by` 추가(D24) |
| **M4** | `summary.pairs_skipped`가 JSON에만 있고 `LintSummary`·`lint_runs`에 없다 | 둘 다 추가 |
| **M5** | `controls_removed`가 §10.3 data 키에 있는데 `ExportResult`·`exports`에 없다 | 둘 다 추가 |
| **M6** | `bundles.total_bytes` NOT NULL인데 `BundleResult`에 없다 | 필드 추가 |
| **M7** | `drift_events.export_id` FK인데 `DriftEntry`에 없다 / `detail`에 기본값 없음 | 둘 다 추가 |
| **M8** | `finding_delta`를 `v_last_two_lint_runs`로 구현할 수 없다(뷰가 집계 열만 준다) | 두 lint_run의 finding_id 집합 차로 정의(LD20) |
| **M9** | `snapshot_id`에 `policy_hash`가 없어 **정책만 바뀐 재실행이 같은 스냅샷을 재사용** | id에 `policy_hash` 포함 |
| **M10** | §1.1 의존 그래프가 `selftest → exporter/bundler/drift`를 빠뜨림(S04~S08이 직접 쓴다) | 그래프 정정 |
| **M11** | `detect(rule, unit, …)` 시그니처 vs `detect_simhash_pair(rule, units, …)`·`detect_surface_missing(rule, surface, …)` | `detect(rule, units, …, surface)` |
| **M12** | `iter_files`가 `Skip`을 yield하는데 반환 타입은 `tuple[Path, str]` | 유니온 타입 |
| **M13** | 리다크션·프리뷰 마스킹의 **호출 경로 미정의**(`sanitize_preview`에 비밀값 인자 없음). `finalize`·`secret_patterns`가 §3.7 목록에 없음 | `clip_preview`·`finalize`·`secret_patterns` 추가 |
| **M14** | L006의 `frontmatter_ack` 가드 오분류(done_when 유무는 **탐지 조건**) | 가드에서 제거, 조건 ③으로 |
| **M15** | L002·L003·L010의 가드 목록이 본문과 부록 A에서 다르다 | 부록 A를 정본으로 통일 |
| **M16** | L015-home 정규식이 본문(`?` 없음)과 팩(`?` 있음)에서 다르다 | 본문을 팩에 맞춤 |
| **M17** | L018의 「구두점만 다름」을 판정할 정규화 함수가 없다 | `compare_norm` 정의 |
| **M18** | `status` 키 집합이 §10.3(13)·부록 C.3(15)·S10(14)로 **세 가지** | §10.3 표를 정본(15키)으로, S10 수정 |

### F.5 LOW (10)

| id | 결함 | 조치 |
|---|---|---|
| **L1** | G9는 본문 리다크션을 `[redacted]`라 적고 §7.7은 `[redacted:<kind>]` | `<kind>`로 통일 |
| **L2** | G9가 `linter.secret_signals`를 가리키는데 함수는 `detect_secret_scan` | 이름 정정 |
| **L3** | §0.7-5가 커버/미커버 표를 「§6.7」로 가리킴(실제 §6.23) | 참조 정정 |
| **L4** | DoD 6이 `DS13`을 가리키는데 `DS01~DS12`만 있다 | `DS12` |
| **L5** | §6.5가 `LR002-P5`를 가리킴(`LR` 접두 테스트 없음) | `L002-P5` |
| **L6** | `RP01`·`RP17`이 참조되는데 `RP` 목록이 없다 | §15.1.1 신설 |
| **L7** | §6.3이 L015 강등을 **사다리** 열에 적었다(사다리는 count/density용) | 강등으로 표기 |
| **L8** | `LG004-G2` 입력(`것만`)이 정규식에 걸리지 않아 가드를 검증하지 못한다 | 입력을 `것 다`로 |
| **L9** | §5.1 표의 CLAUDE.md 단위에 `surface`(L007 앵커)가 없다 | 행 보강 |
| **L10** | `binding_sha`가 시그니처만 있고 정의·용도가 없다 | 용도 명시(린트↔export 결속) 또는 제거 |

### F.6 v1.1 자체 검증 결과

| 항목 | 결과 |
|---|---|
| DDL `executescript` | **OK**, 2회 실행 OK(idempotent), 테이블 14 · 뷰 3 · **트리거 10** · 인덱스 15 |
| 5표 append-only | `UPDATE`/`DELETE` 전부 `sqlite3.IntegrityError` |
| 경로 CHECK | `a\b.md`·`./a.md`·`a/../b.md` **거부**, `ok/path.md` 수락 |
| 부록 A JSON | `json.loads` OK · 규칙 18 · 신호 46 · 컴파일 46/46 · 안전검사 **0 실패**(최대 교대 21) |
| L003 회귀 | `1시간 걸린다`·`매 시간이 아깝다` → 0건, `매시간…`·`1시간마다…` → 1건 |
| DSS 코드 | 오류 37 · 경고 13, 본문 참조 전부 표에 존재 |
| 테스트 id | 유령 참조 0(`DS13`→`DS12`, `LR002-P5`→`L002-P5`, `RP01~RP19` 명세화) |
| 테스트 합계 | §15.1 표의 합 = **403** (§16·§17·부록 D.2와 일치) |

### F.7 감사하지 못한 것 (정직하게)

1. **실제 구현 코드가 없다** — v1.0·v1.1 모두 계약 문서다. 그래서 「문서가 서로 맞는가」와 「문서대로 만들면 도는가(DDL·정규식)」까지 검증했고, 코드 동작은 검증할 수 없다.
2. **Python 3.10 + Windows 조합에서 DDL을 돌리지 않았다.** 이 감사 환경은 Linux·SQLite 3.46.1이다. `ROW_NUMBER` 뷰는 3.25+이므로 3.10 번들(3.37+)에서 성립하지만, Windows 정션·8.3 경로는 **CI에서 실제로** 확인해야 한다(§14.2).
3. **§15의 403개 테스트를 실행하지 않았다** — 테스트 코드가 없기 때문이다. 명세의 **정합성**(id·개수·기대 문장의 실행 가능성)만 정규식 실측으로 확인했다.
4. **한국어 커버리지는 표본 검증**이다. §6.23의 미커버 목록은 그대로 남는다.
