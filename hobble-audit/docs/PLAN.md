# hobble-audit 구현 계획 (v1.1 확정 계약 — 적대적 감사 반영)

> **한 줄**: 하네스에 쌓인 구조는 모델이 좋아질수록 **비용만 남는다**. `hobble-audit`은 하네스 표면(`CLAUDE.md`·규칙·스킬·에이전트 정의·훅 설정·도구 설명)에서 **정적 후보 8종**을 고정밀로 뽑고, 실행 트레이스에서 **실측 증거**를 계산하며, 사람이 내린 **결정을 SQLite WAL 원장**에 남기고, **eval before/after 없이는 어떤 제거도 통과시키지 않는 게이트**로 관리한다.
>
> 근거(1차): Lance Martin, **“Unhobbling agent harnesses”**, claude.dev, **2026-12-08**, <https://claude.dev/blog/unhobbling-agent-harnesses/> — 본문 직접 확인. 안티패턴 9종: Verification rituals · Redundant review steps · Reasoning scaffolds · Fixed process guidance · Narrow tools · Mis-calibrated sub-agents · Undersized token budgets · No sense of time · Boosters.
> 근거(2차): Threads `@geumverse_ai`(2026-12-09), `@qjc.ai`(2026-12-05, `/claude-api harness-audit` 소개), `@eugenio_fierro`(2026-12-08, “ongoing cleanup job”).
>
> **핵심 원칙(이 도구의 존재 이유)**: Anthropic도 이 감사를 **정적 린터가 아니라 LLM 스킬**(`prompt-audit`, `harness-audit`)로 냈다. “이 문장이 가드인가 장식인가”는 **판단**이기 때문이다. 그래서 이 도구는 **결정론으로 그 판단을 흉내 내지 않는다.** 대신 ① **고정밀 후보 추출**(명백한 것만, 조용한 미탐 허용) ② **실측 트레이스 증거**(중복 호출·리뷰어 비율·조기 종료) ③ **결정 원장**(누가·왜·무엇을 근거로) ④ **eval-before/after 게이트**(측정 없이는 제거 불가)로 관리한다.
>
> **문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 시그니처·DDL·상태 전이·오류/종료 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 코드를 먼저 고치지 말고 이 문서를 고친 뒤 커밋 메시지에 근거를 남긴다.
>
> **읽는 순서(구현자)**: §0(범위·결정) → §3(데이터 모델) → §4(원장 DDL) → §5(규칙 팩·8규칙) → §6(스캐너) → §9(게이트) → §11(CLI) → §15(테스트) → 부록 A(CI)·B(패턴 전문).
>
> **지금 하지 않는 것**: 코드·테스트·픽스처를 만들지 않는다. 이 문서만 `repos/agent-toolkit/hobble-audit/docs/PLAN.md`에 쓴다. 커밋·푸시도 하지 않는다(메인에서 일괄 처리).

---

## v1.1 개정 요약 (적대적 감사 결과)

> **읽는 법**: v1.0은 “무엇을 만드는가”를 정했다. v1.1은 **그 계약이 스스로를 배신하는 지점**을 닫았다. 아래 31건은 모두 v1.0 문서 안에서 재현 가능한 모순·구멍이며, 각 항목은 본문 해당 절에 이미 반영되어 있다. 구현자는 §0.1의 G1~G20을 계약으로 읽는다.

### 치명(CRITICAL) — 이 도구의 존재 이유를 깨는 것

| id | 결함 | 왜 치명인가 | v1.1 수정 |
|---|---|---|---|
| **A01** | `decision_hash`가 `decision_id/finding_id/action/decided_at`만 덮는다. `eval_before_json`·`eval_after_json`·`eval_delta_json`·`eval_verdict`는 체인·게이트 어디에서도 검증되지 않는다 | `sqlite3`로 `eval_verdict`를 `regressed→equivalent`로 바꾸면 `HOB-G004`가 사라지고 `G017`도 통과한다. **“측정 없는 제거는 없다”는 3중 방어의 마지막 층이 비어 있었다** | §4.5 `decision_digest`(13필드+eval blob 해시) · §13.4 · `HOB-G017` 재정의 · `HOB-G018`(delta 재계산 대조) · `decisions` UPDATE/DELETE 트리거 |
| **A02** | `decide remove --eval-before a.json --eval-after a.json`(같은 파일)이 통과한다. delta 0 → `equivalent` | 측정을 **한 번도 하지 않은** 제거가 3중 방어를 모두 통과한다. “동일 파일 재사용”은 실무에서 가장 흔한 실수다 | §8.2 `compare_evals`가 `identical_input`을 돌려주고 `HA-V014`로 거부 · `HOB-G019`(기존 원장) |
| **A03** | **부정문·예시·코드펜스 가드가 4개 규칙에 없다.** `vr-ko-again`은 “다시 확인하지 마”를, `pcr-ko-every`는 “모든 호출마다 리뷰하지 마”를 후보로 낸다 | 가드를 지키라는 문장을 “지우세요”라고 권고한다 — §0.4 원칙 3이 선언한 **최악 실패**가 기본 팩에서 바로 재현된다. §5.8 E2는 “보호된다”고 거짓 단언한다 | §5.10 `GLOBAL_GUARDS`(부정·예시·펜스·인라인코드·인용) · `scope=after` 가드 · E2 수정 · `test_rules`/`test_scanner`/S10 |
| **A04** | `errors.gate_exit`가 `str(verdict)`로 표를 찾는다. `class Verdict(str, Enum)`에서 `str(Verdict.PASS) == "Verdict.PASS"`(3.12에서 확인) | **모든 `gate` 실행이 `KeyError`→`HA-X001`(exit 1)** 로 끝난다. 0/10/20이 한 번도 나오지 않는다. 리포트에도 `Verdict.WARN`이 찍힌다 | §3.1 `_StrEnum.__str__ = str.__str__` · `gate_exit`가 `.value`로 매핑 · `test_cli` enum 왕복 |
| **A05** | `narrow-overlap`이 도구 N개에 `difflib.SequenceMatcher.ratio()`를 **전 쌍** 돌린다. 도구 수·설명 길이·쌍 수 상한이 없다 | 실측: ratio 비용 ≈ `1.8e-8 × L²`초(L=1,000에서 17.8ms). 512KB `tools.json`에 250KB 설명 2개면 **한 쌍에 약 18분**, 5,000개 도구면 1,250만 쌍. `scan`이 사실상 멈춘다 | §6.10 `max_tools`(200)·`max_desc_chars`(1,000)·`max_pairs`(10,000)·`quick_ratio` 상한 가지치기·동일 해시 선처리 · `pairs_skipped` 계상 · `H17` |
| **A06** | `.hobbleignore`는 해시도 원장 기록도 없다. 그리고 `fnmatch.fnmatch`는 Windows에서 대소문자를 접는다 | ① PR 하나로 `.hobbleignore`에 `*`를 넣으면 `scan` 0건 → **게이트 PASS**(설정으로 CI 무력화). ② 같은 트리가 OS마다 다른 ignore 집합을 갖는다 — G15 위반 | §6.2.1 `ignore_hash`·`ignored`/`excluded` 분리·`fnmatchcase(casefold)`·패턴 금지 규칙 · `HOB-G022/G023` |
| **A07** | 미리보기는 제어문자 이스케이프와 백틱만 처리한다. 길이 상한(120자)은 **이스케이프 전** 문자열 기준 | ① `ESC[2J`·OSC 52(클립보드)·bidi/zero-width·`\|`·`<img onerror>`·`![x](http://…)`가 그대로 리포트에 들어간다 — 감사 대상 저장소가 **리포트/CI 로그라는 출력 채널**을 조작한다. ② 이스케이프로 길어지면 DDL `CHECK(length<=120)`에서 `IntegrityError` | §10.3 `sanitize_preview`(문자 클래스 고정·순서 고정·사후 절단) · §10.7 포맷별 렌더 · “미리보기는 데이터다” 배너 · `test_report` R13~R16 |

### 높음(HIGH) — 계약이 조용히 어긋나 구현이 틀어지는 것

| id | 결함 | 영향 | v1.1 수정 |
|---|---|---|---|
| **A08** | 체인 preimage가 `run_id`를 덮지 않고, `"\n".join`으로 필드를 이어 붙인다 → 이벤트를 다른 런에 옮겨도 체인 유효, 경로에 개행이 있으면 구분자 위조 가능 | 감사 로그의 “누가 한 일인가”가 증명되지 않는다 | §4.5 `ha-chain/2`: 길이 접두(`len:value`) + `run_id`·`chain_version` 포함, `meta.chain_version`으로 고정 |
| **A09** | `--db`가 심볼릭 링크/reparse point여도 그대로 열고 쓴다. 원장 파일 교체(swap) 탐지 없음 | 읽기/쓰기가 의도하지 않은 파일로 가고, 교체된 원장이 판정에 그대로 쓰인다 | §13.9 `resolve_db_path` 계약(링크 거부 `HA-S005`) · `meta.db_identity`(dev,ino) 고정·대조(`HA-L006`) · POSIX 0600 |
| **A10** | `scan --scope`로 부분 스캔해도 `mark_stale`이 **보지 않은 finding까지 stale**로 만든다. `gate`는 stale을 제외한다 | 스코프 밖 finding이 조용히 게이트에서 사라진다(부분 스캔으로 CI 통과) | §2.3/§4.4 `mark_stale(scanned: …)` 스코프 한정 · `stats.partial_scan` · `HOB-G020` |
| **A11** | `confidence_floor`의 정의가 “이 규칙이 낼 수 있는 **최대**”인데 이름은 하한(floor)이다 | 구현자가 하한으로 읽으면 **모든 후보가 `high`** → `HOB-G001`이 저장소 전체를 BLOCK. §0.1 G1의 “정밀도 우선”이 뒤집힌다 | 전 문서 `confidence_ceiling`으로 개명(팩 JSON 키 포함) + `test_patterns_schema` P11 |
| **A12** | §5.7 표의 신호 id(`vr-twice`·`vr-en-again2`·`bs-small`·`rs-first`·`fp-always`·`bo-caps-ratio`)가 부록 B 정본 팩에 **없다**(팩은 `vr-ko-twice`·`bs-json-token`·`rs-first-ko`…). `confidence` 식이 존재하지 않는 id를 참조한다 | 신호 계약이 허공에 뜬다. 구현자는 어느 쪽을 따를지 알 수 없다 | §5.7.0 **신호 id 정본 표**(팩이 유일한 정본, 표는 별칭만) · `test_patterns_schema` P12(§5.7의 모든 id ⊆ 팩) |
| **A13** | 가드 3종의 팩 표현이 문서 설명과 다르다: `fd-guard-definition`은 `^---$`(프런트매터 구분자) 하나로 **파일 전체**를 억제, `no-guard-distinct-io`는 `input` 키 존재만으로 `narrow-overlap` 전면 억제, `vr-guard-verifycmd`/`bo-guard-verifycmd`는 `file` 스코프가 “아무 줄이나” 매칭 | ① 강제 위임 규칙이 프런트매터 있는 모든 파일에서 **침묵**(미탐). ② 겹치는 도구 규칙이 입력 스키마 있는 모든 도구 정의에서 **침묵**. ③ 문서가 약속한 “입출력이 다를 때” 비교가 코드에 없다 | §5.1 `Guard.all_of`·`structural` 추가 · `file` 스코프 정의 명문화 · 팩 3종 수정 · `test_patterns_schema` P13 |
| **A14** | `fp-guard-checklist`가 “항목 4개 미만일 때만”이라는 **개수 조건**을 정규식으로 표현하려 한다(표현 불가). 그리고 “5개 이상은 후보”라는 규칙은 체크리스트를 절차 강제로 오판한다 | 5개짜리 체크리스트(가장 흔한 형태)가 `fixed-process` 후보가 된다 | §5.7.3: 체크리스트는 **항상 억제**(순서 자유가 본질) · `Guard.structural` · `Pattern.min_occurrences`로 `fp-ordered-*`의 “2개 이상”을 명시 |
| **A15** | `fp-steps.regex`와 `params.step_regex`가 같은 것을 두 곳에 정의한다 | 한쪽만 고치면 단계 탐지가 조용히 죽는다 | `fp-steps`를 `$^` 구조 자리표시자로 바꾸고 `params.step_regex`를 단일 정본으로 |
| **A16** | 한국어 경계가 없다: `(다시\|재)\s*(확인…)`은 **“현재 확인”**·**“자재 확인”**에 매칭된다. `bo-ko-strong`의 `(하\|해\|…)`는 20자 안 아무 음절이나 받는다. `pcr-*` 텍스트 신호는 “리뷰”가 문장에 없어도 후보가 된다 | 실무 한국어에서 가장 흔한 오탐 3종. `--show-guards`로도 설명 불가 | 팩: `\b`(유니코드 경계) + 어미 명시(`해야\|하세요\|한다\|하라\|합니다`) · `params.requires`(같은 단위에 리뷰어 어휘 동반 요구) · §18.1-17에 커버/미커버 표 |
| **A17** | 스캔 JSON 파싱이 `1e400`(→`inf`), 5,000자리 정수(3.12에서 `ValueError`, 3.10에서 2차 시간), 2,000단계 중첩(`RecursionError`)을 다루지 않는다 | `round(inf,6)`·`OverflowError`·미포착 예외 → `scan` 전체가 `HA-X001`로 죽는다(부분 결과 없음) | §6.11 `parse_int`/`parse_float` 훅(자릿수·유한성), `RecursionError`→`unparsed` 계상, `bool` 거부 |
| **A18** | `trace_id = sha256(파일)[:20]`는 `PRIMARY KEY`. 같은 트레이스로 `evidence`를 두 번 돌리면 PK 충돌인데 동작이 정의돼 있지 않다 | 두 번째 실행이 `IntegrityError`→`StoreError(1)`로 죽거나(운영 사고) 조용히 덮어쓴다(원장 불변식 위반) | §7.6 `record_trace(...) -> TraceRecordResult(unchanged=…)` · `HA-W007` · CLI `data.unchanged` · `test_trace` T23 |
| **A19** | `insert_decision`이 “최신 결정”을 **쓰기 트랜잭션 밖**에서 읽는다(§11.4 7~9) | 동시 `decide` 2건이 같은 `supersedes_id`를 쓰고 하나가 `uq_decisions_supersedes` 위반 → `IntegrityError`가 `StoreError(1)`로 새어 나간다 | §4.4 `insert_decision`이 `BEGIN IMMEDIATE` 안에서 최신을 재조회, 바뀌었으면 `HA-V009`(2, “다시 실행”) |
| **A20** | 전역 `--db/--root`와 서브파서 `--db/--root`가 같은 dest를 쓰면 **서브파서 기본값이 전역값을 덮는다**(argparse 고전 함정). 부록 A의 CI 명령이 정확히 그 형태(`--db "$db" init --root .`)다 | CI가 엉뚱한 DB(`./.hobble/ledger.db`)에 init하고 `doctor`는 `$db`를 본다 → 조용한 불일치 | §11.6 서브파서 `default=SUPPRESS` + 단일 해석 규칙 + `test_cli` CL19(전역 우선) |
| **A21** | `export_jsonl`이 `export` 감사 이벤트를 **헤더 작성 전에** 넣는지 **후에** 넣는지 미정 → `--verify`가 `chain_head`와 마지막 `hash`를 대조하면 어긋난다 | `export --verify`가 자기 파일을 항상 실패로 판정하거나, 반대로 export 이벤트가 체인 밖에 남는다 | §4.6 “이벤트 먼저, 헤더 나중” 고정 + `test_audit_chain` C11 |
| **A22** | 원장 쓰기가 `journal_mode=WAL` + `synchronous=NORMAL` | 감사 원장의 존재 이유가 **내구성**인데, 전원 손실 시 마지막 커밋이 사라지고 체인은 그 지점에서 “정상”으로 보인다 | §4.3 쓰기 연결은 `synchronous=FULL`(읽기는 무관), 근거 명시 |
| **A23** | Windows 정션은 `islink()`가 False(3.11 이하)라 `scandir`이 보통 디렉터리로 순회한다. 문서는 `realpath`가 해석한다고 가정만 한다 | 정션으로 root 밖을 읽거나 상위로 되돌아 루프. 그리고 정션은 **관리자 권한 없이** 만들 수 있어 CI에서 재현 가능한데 테스트는 `SKIP`으로 빼 둔다 | §6.3 reparse tag(`st_file_attributes`) 명시 차단 · `test_portability` W13(정션, Windows 필수) |
| **A24** | `gate`의 `scan-incomplete`(G012)가 “skip 계수 > 0”이면 발동한다. 그 계수에는 정상 제외(`excluded`)와 `not_surface`가 들어 있다 | `node_modules`가 있는 저장소는 **항상 WARN**, `--strict`는 **항상 BLOCK** → 게이트가 무시된다 | §3.3 `unexpected_skips` 화이트리스트(size·depth·count·binary·encoding·symlink_out·unreadable·long_path·unparsed만) · §9.2 G012 재정의 |
| **A25** | `defer_until`은 UTC 날짜, `today = now[:10]`, DDL은 `substr(decided_at,1,10)` 비교 | KST 사용자가 자정 무렵 `--until 2026-12-11`을 걸면 실제 만료가 **12/11 09:00 KST**가 되어 하루가 어긋난다 | §9.2 G007을 **그 UTC 날짜의 끝(23:59:59.999Z)** 기준으로 정의 · `--until` 도움말·README에 UTC 명시 · `test_gate` G21 |
| **A26** | `verify_chain` 기본 상한 10,000행, 초과분은 `partial`이고 **`partial`은 통과**한다 | 10,000건 넘는 원장에서 오래된 구간 변조가 영원히 탐지되지 않는다. “마지막 행 삭제”와 합치면 체인은 장식이 된다 | §9.5 `partial`은 `HOB-G024`(notice, `--strict`면 block) · `gate --expect-head HASH`(`HOB-G021`) · `export-ledger --head-file` |

### 중간(MEDIUM) — 구현 전에 닫아야 할 계약 구멍

| id | 결함 | v1.1 수정 |
|---|---|---|
| **A27** | `Policy.include_snippets`(기본 True)는 문서 어디에서도 의미가 정의되지 않는다. `Finding.to_dict()`도 미정 — 구현자가 `snippet`(400자, 마스킹 전)을 CLI JSON에 넣으면 §10.3 마스킹을 우회한다 | §3.7 `include_previews`로 개명·의미 고정(원문은 **어떤 경로로도** 출력하지 않음), `Finding.to_dict()` 계약 명시 |
| **A28** | `scan --format/--out`이 `report`와 겹치는데 산출물 스키마가 없다 | §11.3 `scan --out` = `hobble-scan/1`(ScanResult 그대로), `--format md`는 금지 |
| **A29** | `test_hardening` H08이 “200회 총 100ms”를 요구 | Windows 러너에서 flaky. `perf_counter` + 500ms, 패턴별 상한으로 완화(측정 조건 명시) |
| **A30** | `findings.file_path` CHECK가 `''`·`'.'`를 허용하고, `decisions.defer_until` 형식 검사가 없다 | DDL `length(file_path) >= 1 AND file_path <> '.'`, `defer_until GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'` |
| **A31** | `pcr-hook-reviewer`(JSON 전용 의도)가 평범한 `line_regex` 패턴이라 **‘review’가 들어간 모든 줄**이 후보가 된다 — 팩에서 가장 큰 오탐 발생기 | 팩에서 `$^` 구조 자리표시자로 바꾸고, JSON command 검사는 `params.reviewer_regex`가 단독으로 수행(`test_rules`의 pcr 음성 픽스처가 ‘리뷰’ 단어만 있는 줄을 포함) |

> **감사하지 않은 것(정직하게)**: 팩의 모든 정규식을 실제 코퍼스로 측정해 재현율/정밀도를 수치화하지는 않았다. A16은 **구조적으로 재현 가능한 오탐**(“현재 확인”, “자재 확인”)만 지적했고, 나머지 오탐 가능성은 §18.1-17의 커버/미커버 표로 남긴다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

| # | 보장 | 구현 지점 |
|---|---|---|
| G1 | 안티패턴 **8종**을 정적 후보로 뽑는다. 규칙은 **데이터**(`patterns.json`)이고, 엔진은 6개 탐지기만 갖는다 | `rules.load_rules`, `scanner.detect` |
| G2 | `finding_id`는 `sha256(rule_id + "\|" + normalized_snippet + "\|" + rel_posix_path)[:16]`로 **결정적**이다. 같은 문장·같은 경로는 언제나 같은 id, 문장이 바뀌면 새 id | `scanner.make_finding_id` |
| G3 | 가드(경계·금지·시크릿·배포 순서·완료 기준, 그리고 v1.1의 **부정문·예시·펜스·인라인코드** 전역 가드)에 해당하는 문장은 **후보로 내지 않고** 억제 수만 계상한다(`--show-guards`로만 노출) | `scanner.apply_guards`, `scanner.GLOBAL_GUARDS` |
| G4 | 스캔 대상 파일은 **데이터**다. 실행·평가·임포트·프롬프트 승격을 하지 않는다(라이브러리에 `eval`/`exec`/`subprocess`/네트워크 없음) | 전체, §13.2 |
| G5 | 경로는 `--root` 안으로 봉인된다. `..` 탈출·심볼릭 링크 탈출·드라이브 문자·UNC 경로를 거부한다 | `paths.resolve_root`, `paths.is_within` |
| G6 | 자원 상한이 있다: 파일 512KB·2,000개·깊이 12·줄 4,096자·바이너리 스킵. 초과는 **조용히 버리지 않고** 계상해 리포트·게이트에 남긴다 | `paths.iter_files`, `scanner.split_lines` |
| G7 | 상태는 **SQLite WAL 원장**(`.hobble/ledger.db` 또는 `--db`)에 남고, `user_version`+`meta.schema_version` 두 곳에서 버전을 검증한다 | `ledger.initialize`, `ledger.check_identity` |
| G8 | 결정은 **append-only**이며 이전 결정을 `supersedes_id`로 잇는다. 같은 finding에 최신 결정 하나만 유효하다 | `ledger.insert_decision`, `decision_id` |
| G9 | `remove` 결정은 **eval before+after+delta**가 없으면 ① CLI가 거부하고 ② DDL `CHECK`가 막고 ③ `gate`가 `BLOCK(20)`을 낸다. **우회 플래그는 존재하지 않는다** | §8.3, §9.2, §11.4 |
| G10 | 트레이스에서 4개 실측 지표(중복 호출 비율·도구 호출당 리뷰어 비율·조기 종료·시계 없는 실행)를 계산한다 | `trace.summarize` |
| G11 | `gate`는 `0 PASS / 10 WARN / 20 BLOCK`만 낸다(오류는 1·2). 판정 근거는 **이유 코드**로 남는다 | `gate.evaluate`, `errors.gate_exit` |
| G12 | `audit_events`는 해시 체인 + `UPDATE`/`DELETE` 차단 트리거로 **변조를 탐지**하고, `decisions`도 트리거로 **append-only를 집행**한다. `gate`는 체인·`decision_digest`·eval delta를 검증하고 어긋나면 fail-closed | `ledger.append_audit`, `ledger.verify_chain`, `ledger.decision_digest` |
| G13 | 리포트는 text/markdown/json 3형식이며 **정렬이 고정**되어 같은 원장이면 바이트까지 같다. 쓰기는 원자적(mkstemp+fsync+replace) | `report.*`, `report.write_atomic` |
| G14 | `doctor`(D01~D18)와 `selftest`(S01~S10)가 설치·네트워크 없이 자기 상태를 증명한다 | `doctor.py`, `selftest.py` |
| G15 | Linux·Windows 동일 동작: UTF-8 스트림 재설정, `newline="\n"`, CRLF·BOM 정규화, 경로 구분자 중립, 대소문자 비구분 제외 매칭 | §13.7 |
| G16 | 종료 코드·오류 코드가 **한 표**에서만 나온다(`errors.py`). 다른 모듈이 자체 표를 두지 않는다 | `errors.py` |
| G17 | 스캔 파일의 문장은 **출력 채널에서도 데이터**다. 미리보기는 문자 클래스·순서가 고정된 `sanitize_preview`를 거치고, 포맷별 렌더(코드 스팬·고정 마커)로만 출력된다. 원문 전문은 어떤 경로로도 나가지 않는다 | `report.sanitize_preview`, §10.3, §10.7 |
| G18 | 결정의 무결성은 **모든 결정 필드 + eval blob 해시**를 덮는 `decision_digest`로 검증된다. `eval_delta_json`은 저장된 before/after에서 **재계산한 값과 같아야** 한다 | `ledger.decision_digest`, `gate` G017/G018 |
| G19 | 유사도·ignore·정규식에 **결정적 자원 상한**이 있다: 도구 200개·설명 1,000자·비교 10,000쌍·ignore 200패턴/200자. 초과는 계상되고 게이트에 남는다 | §6.10, §6.2.1, `params` |
| G20 | 원장 경로는 **열기 전에** 링크·reparse를 거부하고, 열린 뒤 `db_identity`(st_dev, st_ino)로 교체를 탐지한다 | §13.9, `HA-S005`/`HA-L006` |

### 0.2 이 도구가 하지 않는 일 (명시적 비범위)

- **판정기가 아니다.** “이 규칙은 장식이니 지워라”고 말하지 않는다. `recommendation`은 `rewrite|remove|measure` 중 **제안**이고, 최종 결정은 `decide`로 사람/에이전트가 남긴다.
- **LLM이 아니다.** 모델을 호출하지 않고, 산문을 이해하지 않는다. 정규식·구조·유사도만 쓴다. **의미 기반 재현율은 포기**하고 `measure`로 넘긴다.
- **자동 수정기(autofixer)가 아니다.** 파일을 고치지 않는다. 스캔 대상 트리에 **쓰기 0건**이다.
- **eval 러너다.** eval을 실행하지 않는다. 이미 만든 eval JSON 두 개를 **비교**만 한다.
- **프록시/트레이스 수집기가 아니다.** 트레이스 JSONL을 읽기만 한다.
- **조직도·권한 관리자가 아니다.** `permissions.deny`, 샌드박스, 시크릿 금지 같은 **경계 강제 장치를 제거하라고 권하지 않는다**(가드로 제외).
- **토크나이저·비용 계산기가 아니다.** prior는 인용이고, 우리 워크로드의 비용은 우리가 측정하지 않는다.
- **웹 UI가 아니다.** 출력은 한 번의 text/md/json이다.

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **하네스 표면(harness surface)** | 모델에게 구조를 주는 파일·설정의 집합: `CLAUDE.md`·`AGENTS.md`, `.claude/rules/**`, `**/SKILL.md`, `.claude/agents/**`, `.claude/settings*.json`, 하네스 설정 YAML/TOML, 도구 정의(JSON/YAML의 `name`+`description`) |
| **후보(finding)** | 규칙 하나가 파일의 한 구간에서 찾은 것. **판정이 아니다** |
| **가드(guard)** | 후보를 억제하는 조건. 경계 강제·금지·시크릿·배포/마이그레이션 순서·완료 기준 검사 등 |
| **스니펫(snippet)** | 후보의 정규화된 원문 구간. id의 입력이고 `snippet_hash`로 저장(원문 전문은 저장하지 않음) |
| **원장(ledger)** | `.hobble/ledger.db` 하나. **루트 1개 = 원장 1개** |
| **결정(decision)** | finding에 대한 `keep/remove/measure/defer` + 이유 + (remove면) eval delta. append-only |
| **실측 증거(evidence)** | 트레이스에서 계산한 수치. `evidence` 명령이 원장 `trace_summaries`에 남긴다 |
| **게이트(gate)** | 원장만 읽어 `PASS/WARN/BLOCK`을 내는 CI 판정 |
| **prior** | 원문이 보고한 비용/성능 변화. **우리 측정이 아니다** — 항상 `illustrative prior — 자체 eval 필요` 라벨을 붙인다 |
| **단위(unit)** | 탐지기가 정규식을 적용하는 텍스트 범위: `line`·`sentence`·`paragraph`·`block` |
| **스팬(span)** | 후보의 `line_start..line_end`. 최대 `max_span_chars`(400)자 |

### 0.4 설계 원칙 8개

1. **판정하지 않는다.** 도구의 출력은 “후보 + 증거 + 물어볼 질문”이다. “장식이다”라는 단정은 리포트에도 코드에도 없다.
2. **정밀도 먼저, 재현율은 위임.** 명백한 신호가 2개 이상 겹칠 때만 `high`. 애매하면 `medium`/침묵. 놓친 것은 `evidence`와 `measure`가 잡는다.
3. **가드는 데이터보다 세다.** 가드 하나가 걸리면 후보를 버린다. 경계를 지키는 문장을 지우게 만드는 것이 이 도구의 최악 실패다.
4. **측정 없는 제거는 없다.** `remove`에 서로 다른 eval 두 개가 없으면 CLI·DDL·게이트(다이제스트·delta 재계산 포함) 5중으로 막는다. 예외 플래그를 만들지 않는다.
5. **원문을 최소로 남긴다.** 저장은 `snippet_hash` + 120자 미리보기. 미리보기는 시크릿 패턴을 마스킹한다.
6. **입력은 데이터, 실패는 fail-closed.** 손상 트레이스·미래 스키마·깨진 체인은 조용히 넘기지 않는다.
7. **결정성.** 정렬·id·해시·리포트가 입력만으로 결정된다. 시각·PID·호스트는 원장에만, 리포트 본문에는 없다(단, `generated_at` 1개 예외).
8. **표준 라이브러리만, 3.10+, Windows/Linux 동일.** 외부 패키지 0, 라이브러리 코드에 `assert` 없음(테스트에만).

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 (버린 대안) |
|---|---|---|
| **D1** | 규칙은 **데이터**(`hobble_audit/data/patterns.json`), 엔진은 6개 탐지기(`line_regex`·`para_regex`·`numbered_steps`·`json_hooks`·`json_budget`·`tool_descriptions`) | 규칙 추가에 코드 수정이 필요 없고, 규칙 팩 해시를 원장에 남겨 “어떤 규칙으로 찾았는지” 재현된다. **경로 선택**: 패키지 안(`data/`)에 두는 이유는 설치본에서 CWD와 무관하게 찾기 위해서다. 프로젝트는 `--rules` 또는 `<root>/rules/patterns.json`으로 덮는다 |
| **D2** | **정밀도 우선**. `high`는 “명백 신호 2개 이상 + 가드 없음”일 때만 | 재현율을 올리면 “지우면 안 되는 문장”이 섞이고, 그 한 번의 오탐이 도구 전체의 신뢰를 없앤다. Anthropic도 LLM 판단에 맡겼다 |
| **D3** | 상태는 **SQLite WAL 원장**(JSONL 아님) | 결정·상태 전이·게이트·중복 방지·체인 검증이 필요하다. `budgetctl`/`bridge-mem`과 같은 WAL 규약을 쓴다. JSONL은 `export-ledger`로 **내보내기**만 |
| **D4** | `finding_id` 공식에 **root를 넣지 않는다**(brief 고정). 대신 **원장 1개 = 루트 1개**를 `init`이 강제 | 두 루트가 같은 상대경로·같은 문장을 가지면 id가 충돌한다. root를 id에 넣으면 brief의 공식이 깨진다. 루트 고정이 더 단순하고 검증 가능하다 |
| **D5** | 가드 적중은 **억제**(후보 미생성)가 기본, `--show-guards`에서만 `confidence=low`로 노출 | “가드일 수도 있는 것”을 목록에 올리면 사용자는 결국 다 지운다 |
| **D6** | confidence 3단(`high/medium/low`) + **근거 신호 수**를 함께 저장 | 게이트가 신뢰도로만 판정하고, 왜 그 신뢰도인지 리포트에서 보이게 한다 |
| **D7** | `remove`는 **CLI 거부 + DDL CHECK(+verdict) + gate BLOCK** 3중, 여기에 동일입력 거부·다이제스트/delta 재계산을 더해 **5중**. `--force`·환경변수 우회 **없음** | 원장을 직접 고치는 것 말고는 우회로가 없어야 한다. `--force`는 “있으면 언젠가 쓰인다” |
| **D8** | `gate`는 **원장만 읽는다**(파일 재스캔 없음) | CI에서 파일이 바뀌어도 판정이 흔들리지 않는다. 스캔은 `scan`이 명시적으로 한다 |
| **D9** | 트레이스는 **중립 스키마 `hobble-trace/1`이 1급**, Claude Code류는 어댑터 | 비공개 포맷에 결합하면 깨진다. 어댑터는 “있으면 좋은” 경로 |
| **D10** | prior는 **원문 수치 + 라벨 필수**. 수치가 없는 규칙은 `no numeric prior` | 44티켓 토이 벤치마크를 우리 워크로드로 일반화하면 거짓말이 된다 |
| **D11** | 종료 코드는 `0/1/2/10/20` (+`130` SIGINT만 관례 예외) | merge-gate의 `0/10/20`과 같은 규약. `1`과 `2`는 “환경 실패”와 “호출자 데이터 오류”로 가른다 |
| **D12** | 리포트는 항상 **원자적 쓰기**, 같은 입력이면 같은 바이트 | 반쯤 쓰인 리포트를 CI가 읽는 사고를 막는다. `generated_at`은 `--no-timestamp`로 제거 가능 |
| **D13** | 기본 **스캔 제외**에 `tests/`·`fixtures/`·`evals/`·`examples/` 포함 | 이 도구 자신과 사용자 프로젝트의 픽스처에는 **일부러 넣은 안티패턴**이 있다. 기본 스캔하면 자기 테스트가 자기 게이트를 막는다 |
| **D14** | 이름 `hobble-audit` / 모듈 `hobble_audit` / 오류 접두 `HA-` / `application_id = 0x48424C41`(`'HBLA'`) | 저장소 규약(폴더=도구, 하이픈 이름, 언더스코어 모듈) |
| **D15** | **출력은 적대적 텍스트로 취급한다.** 미리보기는 새니타이즈 후에만, 포맷별 렌더러를 통해서만 나간다 | “파일은 데이터”를 입력에서만 지키고 출력에서 어기면, 감사 대상이 리포트를 조작한다. 마크다운 이미지 링크(`![x](…)`)는 렌더 시 외부 요청이 나간다 |
| **D16** | `confidence_ceiling`(천장) | `floor`라는 이름은 반대 의미로 읽힌다. 잘못 구현하면 전부 `high`가 되어 게이트가 저장소 전체를 막는다 |
| **D17** | eval은 **서로 다른 두 측정**이어야 한다(파일 sha256 동일 금지) | 같은 파일을 두 번 비교하면 delta 0 = `equivalent`로 “측정 없는 제거”가 통과한다 |
| **D18** | 원장 쓰기 연결은 `synchronous=FULL` | 감사 원장의 가치는 내구성이다. WAL+NORMAL은 전원 손실 시 마지막 커밋을 잃고, 체인은 그 지점에서 정상으로 보인다 |
| **D19** | `.hobbleignore`도 **원장에 해시로 남는 입력**이다(`ignore_hash`) | ignore는 스캔 결과를 0으로 만들 수 있는 유일한 설정이다. 해시를 남기지 않으면 “설정으로 CI 끄기”를 탐지할 수 없다 |
| **D20** | `decisions` 테이블은 `UPDATE`/`DELETE` 트리거로 **쓰기 금지**(append-only의 집행) | “append-only”를 산문으로만 두면 버그 하나가 결정을 고친다. 트리거는 DDL 안에서 공짜다 |

### 0.6 원문과 갈라지는 지점 (모두 의도적)

1. **원문은 9개 안티패턴을 산문으로 설명한다.** 여기서는 **8개 규칙**으로 옮긴다. `Undersized token budgets`와 `No sense of time`은 같은 규칙 `budget-signal`의 두 `kind`(`undersized`/`no-clock`)로 묶는다 — 둘 다 “자원 신호를 숨기거나 왜곡”이고 같은 파일·같은 설정을 본다.
2. **원문은 “감사 명령”을 LLM 스킬로 제공한다.** 여기서는 **후보 추출기**만 만든다. 판단은 `decide`(사람/에이전트)로 넘긴다. 이 분업이 이 도구의 정직성이다.
3. **원문은 “제거하라”고 안내한다.** 여기서는 **`remove`를 자동 제안하지 않는다**. `recommendation`은 `measure`가 기본이고, `remove`는 `high` + 가드 없음 + 트레이스 증거가 있을 때만 붙는다.
4. **원문 수치는 “illustrative”다.** 리포트·JSON·README 어디에도 라벨 없는 숫자를 쓰지 않는다. `prior.label`은 상수 문자열이다(§5.6).

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

1. **하네스 표면의 파일 이름은 프로젝트마다 다르다.** 기본 목록(§6.1)은 Claude Code·AGENTS.md 관례에 기반한 **우리 가정**이다. `--include`·`.hobbleignore`로 보정한다.
2. **트레이스 포맷은 비공개다.** 중립 스키마는 우리가 정의했고(§7.1), Claude Code 어댑터는 관측된 키(`type`,`message.content[].tool_use`)에 대한 **가정**이다. 어댑터가 못 읽으면 fail-closed로 멈춘다.
3. **prior의 일반화는 금지.** 44티켓 지원 데스크 토이 벤치마크, 5개 프롬프트 패턴 + 3개 하네스 패턴을 하나씩 심어 측정, “we planted these patterns ourselves, so treat this as illustrative”(원문).
4. **한국어 정규식은 형태소 분석이 없다.** “반드시”와 “반드시 하지는 말고”를 어절로 구분하지 못한다. 그래서 가드 어휘를 넓게 잡고, 미탐을 감수한다.
5. **“가드 vs 장식”은 본질적 판단이다.** 이 도구는 그 판단을 하지 않는다. `decide`의 `reason`이 그 자리를 채운다.
6. **Windows에서 심볼릭 링크 생성은 개발자 모드/권한이 필요하다.** 해당 테스트는 `SKIP`으로 표시하고 실패로 만들지 않는다.
7. **cp949 파일은 기본 스킵.** 한국 Windows 사용자의 하네스 파일이 cp949일 수 있으나, 추측 디코딩은 조용한 오염을 만든다. `--allow-cp949`로만 켠다.
8. **eval JSON 표준은 없다.** `hobble-eval/1`은 우리 스키마이며, 사용자의 eval 러너 출력을 변환해야 한다(§8.1). 변환 예시를 README에 넣는다.
9. **Windows 정션은 심볼릭 링크가 아니다.** `os.path.islink`는 3.11 이하에서 정션에 False를 돌려주고, 정션은 관리자 권한 없이 만들 수 있다. 그래서 `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`를 직접 보고, 정션 테스트는 `SKIP`이 아니라 **Windows CI에서 실제로 만든다**(§6.3, §15.2 W13).
10. **읽기 전용 WAL 접근은 파일시스템에 달렸다.** WAL DB를 `mode=ro`로 열려면 `-shm`을 만들거나 쓸 수 있어야 한다. 읽기 전용 매체에 원장을 두면 `gate`가 판정 대신 `1`로 끝날 수 있다 → `doctor` D17이 이 조건을 미리 검사한다(§12.1).
11. **`difflib` 비용은 제곱이다.** 실측 `ratio()` ≈ `1.8e-8×L²`초(1,000자 쌍 17.8ms). 상한(§6.10)은 “정확도”가 아니라 “폭주 방지”를 위한 것이고, 상한에 걸린 쌍은 `pairs_skipped`로 계상해 게이트가 알린다.
12. **날짜 경계는 UTC다.** `--until`·`today`·`decided_at`이 모두 UTC이므로 KST 자정 전후에는 달력 날짜가 하루 어긋나 보일 수 있다(§9.2 G007, §18.1-13). 로컬 시간대 변환은 결정성을 깨므로 넣지 않는다.
13. **`audit_events` 체인은 서명이 아니다.** DB 전체를 다시 쓰는 공격자는 유효한 체인을 만들 수 있다. `--expect-head`(§9.5)/`--head-file`(§4.6)로 **원장 밖에 고정한 머리**와 대조해야 그 경우를 잡는다.

### 0.8 brief 7항목 대응표

| brief 항목 | 이 문서 위치 |
|---|---|
| 1. 배경·해결 문제·8패턴·핵심 원칙 | 헤더, §0.1~0.3, §5.7(규칙별 원문 대응), §5.6(prior) |
| 2. SQLite WAL 원장 DDL(5테이블) | §4.1(전문 SQL), §4.2(식별·버전), §4.4(함수), §4.5(체인) |
| 3. 모듈 아키텍처·함수 시그니처(14파일) | §1.1(의존 방향), §3(모델), §4.4, §5.8, §6.8, §7.6, §8.5, §9.6, §10.5, §12.3, §11.7 |
| 4. 8규칙 상세+가드+rules 스키마 | §5.1~5.9, 부록 B(패턴 전문) |
| 5. 보안·경계·자원 제한 | §13 전체(위협 T1~T10), §6.3~6.5 |
| 6. CLI·Exit Code | §11 전체, §14.2(오류 코드) |
| 7. 테스트 계획 | §15 전체 |

---

## 1. 저장소 구조

```
hobble-audit/
├── README.md
├── pyproject.toml
├── .gitignore
├── .gitattributes
├── bin/
│   ├── hobble-audit                    # POSIX/Python 런처
│   └── hobble-audit.cmd                # Windows 런처 (-X utf8, py -3 폴백)
├── docs/
│   ├── PLAN.md                         # 이 문서
│   ├── ARCHITECTURE.md                 # 파이프라인·상태 기계·원장 ER 한 장
│   └── RUNBOOK.md                      # "게이트가 BLOCK일 때" 절차
├── hobble_audit/
│   ├── __init__.py                     # __version__, 공개 API 재수출
│   ├── __main__.py                     # python -m hobble_audit
│   ├── errors.py                       # 예외 계층·오류 코드·종료 코드
│   ├── models.py                       # dataclass·Enum (패키지 내부 import 없음)
│   ├── paths.py                        # 루트 봉인·파일 열거·텍스트 읽기/정규화
│   ├── rules.py                        # 규칙 팩 로드·검증·ReDoS 안전 검사
│   ├── scanner.py                      # 6 탐지기·가드·finding id·중복 제거
│   ├── trace.py                        # 트레이스 어댑터·4지표
│   ├── ledger.py                       # SQLite WAL·DDL·상태 전이·감사 체인
│   ├── eval_cmp.py                     # eval 스키마·delta·verdict
│   ├── gate.py                         # 원장만 읽는 0/10/20 판정
│   ├── report.py                       # text/md/json·마스킹·원자적 쓰기
│   ├── doctor.py                       # D01~D18
│   ├── selftest.py                     # S01~S10
│   ├── cli.py                          # argparse·9명령+version·오류→종료코드
│   └── data/
│       └── patterns.json               # 기본 규칙 팩(정본)
├── rules/
│   └── README.md                       # "<root>/rules/patterns.json" 오버라이드 안내
├── tests/
│   ├── __init__.py
│   ├── support.py                      # run_cli()·temp_root()·fixture writers
│   ├── fixtures/                       # 하네스 픽스처(테스트 전용, 스캔 기본 제외)
│   │   ├── harness-good/               # 가드만 있는 하네스 → finding 0
│   │   ├── harness-bad/                # 8규칙 양성
│   │   ├── traces/                     # neutral·claude-code·malformed
│   │   └── evals/                      # improved/regressed/incomparable
│   ├── test_rules.py
│   ├── test_patterns_schema.py
│   ├── test_scanner.py
│   ├── test_paths.py
│   ├── test_trace.py
│   ├── test_ledger.py
│   ├── test_audit_chain.py
│   ├── test_eval_cmp.py
│   ├── test_gate.py
│   ├── test_cli.py
│   ├── test_report.py
│   ├── test_portability.py
│   ├── test_selftest_doctor.py
│   └── test_hardening.py
└── reports/                            # 로컬 산출물(커밋 안 함)
```

**규모 목표**: 소스 3,500~4,200줄, 테스트 2,700~3,200줄, 테스트 **349개**(§15.1).

### 1.1 모듈 의존 방향 (역참조 금지)

```
cli ─► selftest ─► doctor ─► (ledger, report, rules)
 │        │  └────► gate ─► (ledger, eval_cmp)
 │        └───────► scanner ─► rules ─► (paths, models)
 ├─► gate ────────► ledger ─► models ◄─ errors
 │        │            │
 │        └─► eval_cmp │
 ├─► report ──► models │
 │                     │
 ├─► trace ────────────┤
 ├─► eval_cmp (decide) ┤
 ├─► ledger            │
 └─► scanner ─► rules ─┤
          │            │
          └─► paths ───┘
```

> v1.1: `selftest`는 S02~S06에서 `scanner`·`gate`·`ledger`를 실제로 호출하므로 위 그래프에 그 간선을 명시한다(이전 그림은 `cli→selftest→doctor`만 그려 계약과 달랐다). `eval_cmp`로의 간선은 `cli`(decide)·`gate`(G018 재계산) 둘뿐이며, `eval_cmp`는 그 무엇도 import하지 않는다.

- `models.py`는 **패키지 내부 모듈을 import하지 않는다**. `errors.py`는 `models`만 import한다.
- `paths.py`는 `models`·`errors`만. 파일·시각을 읽되 시계는 인자로 받는다.
- **파일을 쓰는 곳은 `ledger.py`(DB), `report.py`(`--out`), `paths.py`(없음)** 뿐이다. `scanner.py`는 쓰기 API를 갖지 않는다.
- `sys.argv`·`sys.stdin`·`sys.stdout`을 만지는 곳은 `cli.py`뿐. `print`는 `cli.py`·`report.py`(렌더 문자열 반환)만.
- `gate.py`는 `scanner`·`paths`를 import하지 **않는다**(D8: 원장만 읽는다). 이 금지는 테스트로 강제한다(`test_gate.py::test_gate_does_not_import_scanner`).
- 종료 코드 표는 `errors.py`가 단일 소스. `cli.py`는 `errors.gate_exit()`/`exc.exit_code`만 쓴다.
- `ledger.py`는 `sqlite3`를, `trace.py`는 `json`을, `eval_cmp.py`는 `json`만 쓴다. 서로 import하지 않는다.

### 1.2 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "hobble-audit"
version = "0.1.0"
description = "Harness cruft auditor: static candidates, measured trace evidence, decision ledger, eval-gated removals (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "harness", "audit", "sqlite", "eval", "stdlib"]

[project.scripts]
hobble-audit = "hobble_audit.cli:main"

[tool.setuptools]
packages = ["hobble_audit"]

[tool.setuptools.package-data]
hobble_audit = ["data/patterns.json"]
```

### 1.3 런처 두 개 (정확한 내용)

`bin/hobble-audit` (Python 런처 — `bridge-mem` 방식, 체크아웃·설치본 모두 동작):

```python
#!/usr/bin/env python3
"""hobble-audit POSIX launcher — 패키지 루트를 sys.path에 넣고 CLI를 부른다."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from hobble_audit.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
```

`bin/hobble-audit.cmd` (CRLF, `-X utf8`):

```bat
@echo off
rem hobble-audit Windows launcher
setlocal
set "ROOT=%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  py -3 -X utf8 "%ROOT%\bin\hobble-audit" %*
) else (
  python -X utf8 "%ROOT%\bin\hobble-audit" %*
)
exit /b %ERRORLEVEL%
```

- 런처는 `%*`를 그대로 넘긴다(한글 경로·인자 보존). `chcp`를 바꾸지 않는다 — CLI가 스트림을 UTF-8로 재설정한다.

### 1.4 `.gitignore` / `.gitattributes`

`.gitignore`:

```
__pycache__/
*.py[cod]
.venv/
venv/
.hobble/
*.db
*.db-wal
*.db-shm
reports/
.coverage
.pytest_cache/
```

`.gitattributes` (루트 규약의 최소 사본 — 주석으로 그 사실을 밝힌다):

```gitattributes
# 루트 .gitattributes의 최소 사본. 도구 폴더만 따로 복사될 때를 위한 것이다.
* text=auto eol=lf
*.bat text eol=crlf
*.cmd text eol=crlf
*.db binary
*.db-wal binary
*.db-shm binary
```

> **원장을 커밋할 것인가**: 바이너리 DB는 커밋하지 않는다. 기록은 `export-ledger --out .hobble/ledger.jsonl`로 내보내 **그 JSONL만** 커밋하도록 README가 안내한다(사람이 리뷰 가능한 형태).

### 1.5 `hobble_audit/__init__.py` — 공개 API

```python
"""hobble-audit 공개 API."""
from .errors import (
    HobbleError, InputError, InternalError, StoreError, UsageError,
    ValidationError, gate_exit,
)
from .eval_cmp import EvalComparison, compare_evals, load_eval
from .gate import evaluate_gate
from .ledger import initialize, open_ledger, verify_chain
from .models import (
    Action, Confidence, Decision, Finding, GateResult, Policy, Prior, Rule,
    ScanResult, TraceSummary, Verdict,
)
from .report import build_report, render_json, render_markdown, render_text
from .rules import load_rules
from .scanner import make_finding_id, scan, scan_text
from .trace import iter_events, summarize_trace

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "Action", "Confidence", "Decision", "Finding", "GateResult", "Policy",
    "Prior", "Rule", "ScanResult", "TraceSummary", "Verdict",
    "HobbleError", "InputError", "InternalError", "StoreError",
    "UsageError", "ValidationError", "gate_exit",
    "EvalComparison", "compare_evals", "load_eval",
    "evaluate_gate", "initialize", "open_ledger", "verify_chain",
    "build_report", "render_json", "render_markdown", "render_text",
    "load_rules", "make_finding_id", "scan", "scan_text",
    "iter_events", "summarize_trace",
]
```

### 1.6 README 목차 (정확히 이 순서)

1. 한 줄 소개 + “무엇을 막는가” 3줄(비용만 남은 규칙·측정 없는 삭제·조용한 미탐을 목록으로 오인)
2. 설치 없이 실행: `selftest` → `scan` → `report` → `gate`
3. 8개 규칙 표(무엇을 찾고, 무엇을 **찾지 않는지**)
4. 원장·결정 흐름(`init`→`scan`→`decide`→`gate`), `remove`에 eval이 필요한 이유
5. 트레이스 스키마 `hobble-trace/1` + 어댑터
6. eval JSON 스키마 + 비교 규칙(tolerance·verdict)
7. CLI 9명령 요약 표
8. 종료 코드 표
9. **알려진 한계**: 정규식 미탐, 판정하지 않음, prior 일반화 금지, cp949 스킵, Claude Code 포맷 가정, 체인은 삭제 탐지일 뿐 방지가 아님
10. 부록: `.hobbleignore`, `export-ledger` 형식, CI 연결(`gate --expect-head`) + **미리보기는 데이터입니다** 안내

### 1.7 이웃 도구와의 경계

| 도구 | 겹쳐 보이는 지점 | 실제 경계 |
|---|---|---|
| `merge-gate` | CI 게이트·0/10/20 | merge-gate는 **diff·시크릿·격리**로 머지 가능성. 여기는 **하네스 구조의 비용**과 **측정 없는 삭제** |
| `agent-hooks` | `CLAUDE.md` 규칙, 훅 | agent-hooks는 규칙을 **훅으로 옮겨 차단**. 여기는 **훅이 과한지** 본다(per-call-reviewer) |
| `exec-critic` | reviewer·검증 | exec-critic은 테스트 번들 동결·격리 실행. 여기는 reviewer **배선 밀도** |
| `budgetctl` | 토큰 예산 | budgetctl은 **지출을 원장에 기록하고 거절**. 여기는 **예산 신호가 모델에게 보이는지** |
| `prefix-guard` | 비용·토큰 | prefix-guard는 **캐시 접두** 손실. 여기는 **구조(규칙) 자체** |
| `run-journal` | append-only 기록 | run-journal은 단계 의도/완료. 여기는 결정·감사 |
| `bridge-mem` | SQLite WAL | 저장 규약만 공유하고 코드·스키마는 공유하지 않는다(도구끼리 코드 공유 금지) |

---

## 2. 데이터 흐름과 상태

### 2.1 전체 파이프라인

```
[scan]
  --root
    │ paths.iter_files (봉인·제외·상한·정렬)
    ▼
  ScannedFile ──read_text──► normalize(CRLF/BOM/NFC) ──split_lines──► Document
    │                                                                  │
    │                                    rules.load_rules ──► RulePack │
    ▼                                                                  ▼
  scanner.detect × 8 규칙 ──► raw hits ──► apply_guards ──► Finding(후보)
                                                    │
                                                    ▼
                                     dedupe(find_id) ──► ScanResult
                                                    │
                                     ledger.upsert_findings (+run, +audit)

[evidence]
  trace JSONL ─► trace.iter_events (어댑터·상한) ─► summarize ─► TraceSummary
                                                    │
                                     ledger.record_trace (+run, +audit)

[decide]
  finding_id + action + reason (+eval before/after)
    │ eval_cmp.load_eval ×2 ─► compare_evals ─► verdict/delta
    ▼
  검증(§11.4) ─► ledger.insert_decision(+finding.status, +audit)

[gate]
  ledger만 읽기:
    current findings × latest decisions
    + scan 신선도 + skip 계수 + rules_hash + 체인 검증
    ▼
  GateResult(verdict, reasons[]) ─► exit 0/10/20

[report]
  ledger 집계 ─► 정렬 ─► text|md|json ─► 원자적 쓰기
```

### 2.2 실행(run) 수명과 스캔 상태

| 상태 | 진입 | 기록 | 다음 |
|---|---|---|---|
| `running` | 명령 시작 직후 `runs` INSERT | `started_at`, `command`, `args_json` | `completed`/`failed` |
| `completed` | 정상 종료(게이트 판정 포함) | `finished_at`, `exit_code`, `stats_json` | 종착 |
| `failed` | 예외·SIGINT | `finished_at`, `exit_code`(1·2·130), `stats_json`(부분) | 종착 |

- **`running`으로 남은 런은 “중단된 실행”**이다. `doctor`가 WARN으로 보고하고, `scan`은 그것을 복구하지 않는다(다음 스캔이 새 런).
- `stats_json`에는 `ScanStats`(§3.3) 또는 `TraceStats`(§3.4)를 넣는다. 실패 시 부분 통계도 남긴다(어디까지 읽었는지가 증거다).
- 같은 `run_id`는 재사용하지 않는다. `run_id = "r" + sha256(command|root|started_at|pid|nonce)[:20]`.
- **모든 쓰기는 `BEGIN IMMEDIATE`** 안에서 `runs`·`findings`·`decisions`·`audit_events`를 함께 갱신한다(감사 이벤트 없는 상태 변경 금지).

### 2.3 finding 상태 기계

`findings.status`는 **최신 결정의 투영**이고, `stale_since`는 **스캔 관측**이다. 둘을 섞지 않는다.

| 이벤트 | status 전이 | `stale_since` |
|---|---|---|
| 스캔에서 처음 발견 | `open`(신규) | NULL |
| 스캔에서 다시 발견 | 변화 없음(`last_seen_at` 갱신, `occurrences` 교체) | NULL로 해제(있었다면) |
| 스캔에서 사라짐(같은 루트의 completed 스캔) | 변화 없음 | NULL이면 `now`로 설정 |
| `decide keep` | `kept` | 변화 없음 |
| `decide measure` | `measuring` | 변화 없음 |
| `decide defer --until D` | `deferred` | 변화 없음 |
| `decide remove` | `removed` | 변화 없음 |
| 재등장(stale였다가 다시 발견) | 유지 | NULL로 해제 + `finding_restaled` 감사 이벤트 아님(정상) |

금지 전이: `removed → open`(결정 없이 되돌리기). 되돌리려면 새 결정(`keep`/`measure`)을 append한다. DB `CHECK`는 값만 보므로 **전이 규칙은 `ledger.insert_decision`이 강제**한다:

| 현재 status | keep | measure | defer | remove |
|---|---|---|---|---|
| `open` | ✅ | ✅ | ✅ | ✅(eval 필수) |
| `kept` | ✅(사유 갱신) | ✅ | ✅ | ✅(eval 필수) |
| `measuring` | ✅ | ✅ | ✅ | ✅(eval 필수) |
| `deferred` | ✅ | ✅ | ✅(연장) | ✅(eval 필수) |
| `removed` | ✅ | ✅ | ❌(`HA-V006`) | ❌(`HA-V006`, 같은 결정 반복) |

- `removed`에 `defer`/`remove`를 다시 넣는 것은 “제거를 되돌리지 않고 미루는” 모순이다. **거부**한다.
- `removed` + `keep`은 “제거 결정 철회”다. 허용하되 `reason`에 철회 사유를 요구한다(길이 규칙 동일).
- **부분 스캔의 stale 금지(v1.1)**: “스캔에서 사라짐”은 **그 파일이 이번 스캔의 관측 범위 안에 있었을 때만** 성립한다. `--scope`·`.hobbleignore`·`--include`·종류 판정 변경으로 **관측하지 않은** finding은 `stale_since`를 건드리지 않는다. `mark_stale`은 `scanned_paths`(이번 런이 실제로 enumerate한 상대경로 집합)를 받아 그 밖의 행을 건너뛰고, 부분 스캔이면 `stats.partial_scan=true`를 남겨 `gate`가 `HOB-G020`으로 알린다. 이 규칙이 없으면 `scan --scope CLAUDE.md` 한 번으로 나머지 finding 전부가 게이트에서 조용히 사라진다.

### 2.4 결정(decision) 체인

```
finding F
  d1 keep      (2026-12-10)  supersedes=NULL
  d2 measure   (2026-12-11)  supersedes=d1
  d3 remove    (2026-12-12)  supersedes=d2   eval_before/after/delta
```
- `supersedes_id`는 **같은 finding 안에서만** 유효(다른 finding 참조는 `HA-V005`).
- `uq_decisions_supersedes` 유니크 인덱스로 **분기 금지**(한 결정을 두 결정이 덮을 수 없다).
- 최신 결정 = `decided_at DESC, decision_id DESC` 첫 행. `decided_at`은 ISO-8601 UTC 밀리초 고정(`2026-12-10T01:02:03.456Z`)이라 문자열 비교가 곧 시간 비교다.
- 과거 결정은 **삭제하지 않는다.** 잘못된 결정은 새 결정 + 사유로 덮는다.

### 2.5 실패 시 동작 (fail-closed 표)

| 실패 | 기본 | 대안 | 종료 |
|---|---|---|---|
| `--root` 없음/파일/권한 없음 | 즉시 중단 | — | 1 (`HA-S001`) |
| 원장 없음(`scan`/`evidence`인데 `init` 안 함) | 즉시 중단 | `--init` (자동 init 허용) | 1 (`HA-L001`) |
| 원장이 다른 루트 것 | 즉시 중단 | `--allow-root-mismatch`(읽기 전용 명령만) | 2 (`HA-V004`) |
| 미래 스키마(`user_version > 1`) | 즉시 중단 | — | 1 (`HA-L003`) |
| 손상 DB(`integrity_check` 실패) | 즉시 중단 | — | 1 (`HA-L002`) |
| 규칙 팩 문법·스키마 오류 | 즉시 중단 | — | 2 (`HA-V001`) |
| 규칙 정규식이 안전 검사 실패 | 즉시 중단 | — | 2 (`HA-V002`) |
| eval JSON 스키마 오류 | 즉시 중단 | — | 2 (`HA-V010`) |
| `remove`에 eval 누락 | 즉시 중단 | — (**우회 없음**) | 2 (`HA-V011`) |
| 트레이스 문법 오류 | 즉시 중단 | `--on-invalid skip`+`--max-skip` | 2 (`HA-I003`) |
| 트레이스 라인 상한 초과 | 즉시 중단 | — (skip 불가) | 2 (`HA-I004`) |
| 파일 크기·깊이 상한 | 건너뛰고 계상 | 상한 상향 | 0 + WARN(게이트 `scan-incomplete`) |
| 파일 개수 상한 | **중단**하고 부분 결과 유지 + 계상 | 상한 상향 | 0 + WARN |
| 파일 인코딩 실패 | 건너뛰고 계상 | `--allow-cp949` | 0 + WARN |
| 감사 체인 불일치 | `gate` BLOCK | — | 20 (`HOB-G009`) |
| 리포트 쓰기 실패 | 즉시 중단(부분 파일 없음) | — | 1 (`HA-S003`) |
| `--db`가 링크·비정규 파일 | 즉시 중단 | — | 1 (`HA-S005`) |
| 원장 동일성 불일치(`db_identity`) | 즉시 중단 | — | 1 (`HA-L006`) |
| SIGINT | 중단, `runs` 실패 기록 시도 | — | 130 |

> **skip은 “조용한 성공”이 아니다.** 건너뛴 파일이 1개라도 있으면 `gate`가 `HOB-G012 scan-incomplete`(WARN)를 내고 리포트 첫 줄에 적는다. `--strict`에서 BLOCK.

---

## 3. 데이터 모델 (`models.py` — 정확한 내용)

> 이 절의 코드는 **계약**이다. 필드 이름·순서·기본값을 바꾸지 않는다. `frozen=True`는 테스트·리포트가 같은 객체를 공유해도 변하지 않게 하기 위함이다.

### 3.1 상수·Enum

```python
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Mapping, Sequence

TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x48424C41          # 'HBLA'
ENGINE = "hobble-audit"
DEFAULT_DB_REL = ".hobble/ledger.db"
ENV_DB = "HOBBLE_AUDIT_DB"
ENV_RULES = "HOBBLE_RULES"

# 상한(모두 CLI로 상향 가능, §6.4)
DEFAULT_MAX_FILE_BYTES = 512 * 1024
DEFAULT_MAX_FILES = 2_000
DEFAULT_MAX_DEPTH = 12
DEFAULT_MAX_LINE_CHARS = 4_096
MAX_MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_MAX_FILES = 50_000
MAX_MAX_DEPTH = 40
MAX_MAX_LINE_CHARS = 65_536
DEFAULT_MAX_SPAN_CHARS = 400
MAX_PREVIEW_CHARS = 120
DEFAULT_WINDOW = 5
MAX_WINDOW = 100
DEFAULT_MAX_TRACE_EVENTS = 500_000
DEFAULT_MAX_TRACE_LINE_BYTES = 1_048_576
DEFAULT_MAX_SCAN_AGE_DAYS = 7
DEFAULT_MEASURE_MAX_DAYS = 30
CHAIN_VERIFY_LIMIT = 10_000
BUSY_TIMEOUT_MS = 5_000
BUSY_RETRIES = 3
BUSY_BACKOFF_MS = (50, 150, 400)
# 아래 5개는 **팩이 값을 생략했을 때의 기본값**이다(v1.1 주석 명확화).
# 정본은 patterns.json의 params.small_max/hard_floor/min_chars/medium/high이고,
# 탐지기는 params를 먼저 읽는다 — 코드 상수가 팩을 이기면 D1(“규칙은 데이터”)이 깨진다.
BUDGET_SMALL_TOKENS = 8_000          # params.small_max 기본
BUDGET_HARD_FLOOR = 32_000           # params.hard_floor 기본
TOOL_DESC_MIN_CHARS = 40             # params.min_chars 기본
SIMILARITY_MEDIUM = 0.75             # params.medium 기본
SIMILARITY_HIGH = 0.85               # params.high 기본

PRIOR_LABEL = "illustrative prior — 자체 eval 필요"


class _StrEnum(str, Enum):
    """v1.1: `str(Verdict.PASS)`가 `"Verdict.PASS"`가 되는 함정을 막는다.

    `str, Enum` 믹스인은 `__str__`을 덮어쓰지 않으므로 `str(x)`/`f"{x}"`/`"%s" % x`가
    **모두 멤버 이름**을 돌려준다(3.12에서 확인). 종료 코드 표·리포트 바이트가
    이것에 의존하면 게이트가 KeyError로 죽는다. 모든 Enum은 이 기반을 쓴다.
    테스트: `test_cli.py::test_enum_str_roundtrip`(모든 멤버 × str/format/JSON).
    """

    __str__ = str.__str__
    __format__ = str.__format__


class Confidence(_StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"high": 3, "medium": 2, "low": 1}[self.value]


class Action(_StrEnum):
    KEEP = "keep"
    REMOVE = "remove"
    MEASURE = "measure"
    DEFER = "defer"


class FindingStatus(_StrEnum):
    OPEN = "open"
    KEPT = "kept"
    MEASURING = "measuring"
    REMOVED = "removed"
    DEFERRED = "deferred"


class Recommendation(_StrEnum):
    REWRITE = "rewrite"
    REMOVE = "remove"
    MEASURE = "measure"


class Verdict(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"


class EvalVerdict(_StrEnum):
    IMPROVED = "improved"
    EQUIVALENT = "equivalent"
    REGRESSED = "regressed"
    INCOMPARABLE = "incomparable"


class FileKind(_StrEnum):
    CLAUDE_MD = "claude-md"
    RULE = "rule"
    SKILL = "skill"
    AGENT = "agent"
    SETTINGS = "settings"
    HARNESS_CFG = "harness-cfg"
    TOOL_DEF = "tool-def"
    SCRIPT = "script"
    OTHER = "other"

    @property
    def scans_text_rules(self) -> bool:
        return self in (FileKind.CLAUDE_MD, FileKind.RULE, FileKind.SKILL,
                        FileKind.AGENT, FileKind.HARNESS_CFG)


class CheckStatus(_StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"
```

### 3.2 규칙·후보 값 객체

```python
@dataclass(frozen=True)
class Prior:
    """원문이 보고한 수치. 우리 측정이 아니다."""
    label: str                       # 항상 PRIOR_LABEL (또는 "no numeric prior")
    cost_delta_pct: float | None     # 예: 23.0
    quality: str | None              # 예: "41% vs 100% (마지막 5티켓 해결률)"
    source: str                      # "claude.dev 2026-12-08 §Verification rituals"


@dataclass(frozen=True)
class Pattern:
    id: str                          # "vr-ko-again"
    regex: str
    flags: tuple[str, ...] = ()      # ("i",) 만 허용: i, m, s
    note: str = ""
    min_occurrences: int = 1         # v1.1: 한 단위 안에서 이 횟수 이상 나와야 신호 1개


@dataclass(frozen=True)
class Guard:
    id: str                          # "vr-guard-completion"
    scope: str                       # line|sentence|paragraph|block|file|frontmatter|json|after
    regex: str | None = None         # 텍스트 가드
    json_path: str | None = None     # JSON 가드(예: "hooks.*.command")
    value_regex: str | None = None   # JSON 값 검사
    why: str = ""                    # 사람이 읽는 이유
    downgrade_to: str | None = None  # None=억제, "low"=low로 노출
    # --- v1.1 추가(스키마 확장) ---
    all_of: tuple[str, ...] = ()     # 이 정규식들이 **모두** 같은 scope에서 매칭돼야 가드 적중
    after_chars: int | None = None   # scope="after": 매치 끝에서 이만큼 뒤를 regex로 본다
                                     # (부정문: "다시 확인하지 마"에서 "하지 마"를 잡는다)
    structural: bool = False         # 정규식이 아니라 탐지기 코드가 판정한다(예: 입출력 비교)


@dataclass(frozen=True)
class Rule:
    rule_id: str                     # 8종 중 하나
    title_ko: str
    anti_pattern_en: str             # 원문 9종 중 어느 것(또는 둘)
    detector: str                    # line_regex|para_regex|numbered_steps|json_hooks|json_budget|tool_descriptions
    unit: str                        # line|sentence|paragraph|block|json|tool-list
    confidence_ceiling: Confidence   # 이 규칙이 낼 수 있는 **최대**(천장). 하한이 아니다 — v1.1에서 개명
    patterns: tuple[Pattern, ...] = ()
    guards: tuple[Guard, ...] = ()
    min_signals: int = 1
    recommendation: Recommendation = Recommendation.MEASURE
    advice: str = ""
    prior: Prior | None = None
    kinds: tuple[str, ...] = ()      # budget-signal: ("undersized","no-clock")
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS


@dataclass(frozen=True)
class RulePack:
    version: str
    sha256: str                      # 파일 바이트 해시(64 hex)
    path: Path
    rules: Mapping[str, Rule]
    warnings: tuple[str, ...] = ()

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.rules))
```

```python
@dataclass(frozen=True)
class Finding:
    finding_id: str                  # 16 hex
    rule_id: str
    file_path: str                   # rel posix, 구분자 "/"
    line_start: int                  # 1-based
    line_end: int
    col_start: int                   # 1-based
    col_end: int
    snippet: str                     # 정규화 스니펫, <= max_span_chars
    snippet_hash: str                # sha256(정규화 스니펫) 64 hex
    confidence: Confidence
    recommendation: Recommendation
    signals: tuple[str, ...]         # 매칭된 pattern id (정렬)
    guard_id: str | None = None      # --show-guards에서만 non-None
    occurrences: int = 1
    target_model: str | None = None
    advice: str = ""

    def to_dict(self) -> dict[str, Any]: ...
    def ledger_row(self) -> tuple[Any, ...]: ...   # findings INSERT 순서

    # v1.1 계약: `to_dict()`는 **원문 `snippet`을 절대 포함하지 않는다**.
    # 키는 (finding_id, rule_id, file_path, line_start, line_end, col_start, col_end,
    #       preview, snippet_hash, confidence, recommendation, signals,
    #       occurrences, guard_id, target_model, advice, prior)뿐이고,
    # `preview`는 `sanitize_preview(snippet)`(마스킹·이스케이프·120자 절단 후).
    # 근거: CLI `--json`이 이 dict를 그대로 싣기 때문에, 여기에 `snippet`을 넣으면
    # 리포트 마스킹(§10.3)을 우회해 400자 원문이 CI 로그로 나간다.
```

> `snippet`은 **미리보기**이고 최대 `max_span_chars`(400). 저장 시 `snippet_hash` 외에 `snippet_preview`는 `MAX_PREVIEW_CHARS`(120)로 잘라 마스킹한다(§10.3).

### 3.3 스캔 통계·결과

```python
@dataclass
class ScanStats:
    files_seen: int = 0
    files_scanned: int = 0
    files_skipped: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    #   keys: size, depth, count, binary, encoding, symlink_out, excluded, not_surface,
    #         unreadable, ignored, long_path, unparsed
    #   `unexpected_skips` = {size, depth, count, binary, encoding, symlink_out,
    #                         unreadable, long_path, unparsed}의 합.
    #   `excluded`(정상 제외)·`ignored`(.hobbleignore)·`not_surface`(종류 아님)는
    #   **여기에 넣지 않는다** — 넣으면 node_modules가 있는 모든 저장소가 영원히 WARN이다(HOB-G012).
    bytes_read: int = 0
    long_lines: int = 0
    guards_suppressed: int = 0
    raw_hits: int = 0
    findings: int = 0             # 중복 제거 후
    duplicates_collapsed: int = 0
    rules_hash: str = ""
    ignore_hash: str = ""        # v1.1: .hobbleignore 원문 바이트 해시(없으면 sha256("")의 해시)
    ignore_patterns: int = 0
    partial_scan: bool = False   # --scope/--include로 관측 범위가 루트 전체가 아님
    files_observed: int = 0      # 관측 범위 안에서 enumerate한 파일 수(stale 판정의 분모)
    pairs_compared: int = 0      # narrow-overlap 유사도 비교 횟수
    pairs_skipped: int = 0       # 예산 초과로 건너뛴 쌍(HOB-G012로 알린다)
    duration_ms: int = 0

    def skip(self, reason: str, n: int = 1) -> None: ...

    @property
    def unexpected_skips(self) -> int:
        """게이트 G012가 보는 유일한 계수(v1.1)."""
        keys = ("size", "depth", "count", "binary", "encoding",
                "symlink_out", "unreadable", "long_path", "unparsed")
        return sum(self.skip_reasons.get(k, 0) for k in keys)

    def to_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ScanResult:
    run_id: str
    root: Path
    findings: tuple[Finding, ...]
    stats: ScanStats
    started_at: str
    finished_at: str
    warnings: tuple[str, ...] = ()
```

### 3.4 트레이스 모델

```python
@dataclass(frozen=True)
class TraceEvent:
    index: int                       # 파일 내 0-based
    run_id: str
    event: str                       # run_start|tool_call|tool_result|review|delegate|message|run_end|unknown
    ts: str | None = None
    tool: str | None = None
    args_hash: str | None = None
    result_hash: str | None = None
    call_id: str | None = None
    parent_id: str | None = None
    status: str | None = None        # ok|error|stopped|completed
    tokens: int | None = None
    budget_max: int | None = None
    budget_used: int | None = None
    elapsed_ms: int | None = None
    remaining_tasks: int | None = None
    review_of: str | None = None     # 리뷰 대상 call_id
    delegated: bool = False


@dataclass(frozen=True)
class TraceSummary:
    trace_id: str                    # "t" + sha256(file)[:20]
    file_name: str                   # basename만
    file_sha256: str
    format: str                      # neutral|claude-code
    window: int
    events: int
    runs: int
    calls: int
    calls_with_hash: int
    duplicate_calls: int
    duplicate_ratio: float
    reviews: int
    per_call_reviews: int
    reviewer_ratio: float
    early_stops: int
    early_stop_unverified: int
    runs_without_clock: int
    delegation_duplicates: int
    retry_bursts: int
    ignored_events: int
    strength: str                    # strong|weak|none
    metrics: Mapping[str, float]     # 위 수치의 flat 사본(원장 metrics_json)
    warnings: tuple[str, ...] = ()
```

### 3.5 eval 모델

```python
@dataclass(frozen=True)
class EvalMetric:
    name: str                        # [a-z][a-z0-9_]{0,39}
    value: float
    direction: str                   # higher|lower
    unit: str | None = None          # ratio|usd|tokens|ms|count|points


@dataclass(frozen=True)
class EvalReport:
    schema: str                      # "hobble-eval/1"
    suite: str
    cases: int | None
    metrics: Mapping[str, EvalMetric]
    sha256: str                      # 원본 파일 바이트 해시
    path: Path


@dataclass(frozen=True)
class EvalDelta:
    metric: str
    before: float
    after: float
    delta: float                     # after - before
    pct: float | None                # before != 0이면 delta/before*100
    direction: str
    tolerance: str                   # "abs:0.005" | "rel:5%"
    verdict: str                     # improved|regressed|equivalent


@dataclass(frozen=True)
class EvalComparison:
    verdict: EvalVerdict
    suite_before: str
    suite_after: str
    deltas: tuple[EvalDelta, ...]
    reasons: tuple[str, ...]
    before_sha256: str
    after_sha256: str

    def to_dict(self) -> dict[str, Any]: ...
```

### 3.6 결정·게이트 모델

```python
@dataclass(frozen=True)
class Decision:
    decision_id: str                 # "d" + 20 hex
    finding_id: str
    action: Action
    reason: str
    rule_id: str                     # 결정 시점 스냅샷
    snippet_hash: str                # 결정 시점 스냅샷
    target_model: str | None
    eval_before_json: str | None
    eval_after_json: str | None
    eval_delta_json: str | None
    eval_verdict: EvalVerdict | None
    decided_by: str
    decided_at: str                  # ISO-8601 UTC ms
    supersedes_id: str | None = None
    defer_until: str | None = None   # "YYYY-MM-DD"


@dataclass(frozen=True)
class GateReason:
    code: str                        # HOB-G0xx
    severity: str                    # block|warn|notice
    finding_id: str | None
    message: str
    hint: str = ""


@dataclass(frozen=True)
class GateResult:
    verdict: Verdict
    exit_code: int
    reasons: tuple[GateReason, ...]
    counts: Mapping[str, int]        # open/kept/measuring/removed/deferred/stale
    chain: str                       # ok|broken|unverified|partial
    checked_at: str


@dataclass(frozen=True)
class FindingRow:
    """`findings` 테이블 한 행(원장 읽기 전용 표현)."""
    finding_id: str
    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    snippet_hash: str
    snippet_preview: str             # 마스킹된 120자
    confidence: Confidence
    status: FindingStatus
    target_model: str | None
    occurrences: int
    guarded: bool
    first_seen_at: str
    last_seen_at: str
    stale_since: str | None

    @property
    def present(self) -> bool:
        return self.stale_since is None


@dataclass(frozen=True)
class UpsertStats:
    fresh: int
    updated: int
    occurrences: int
    restaled: int


@dataclass(frozen=True)
class TraceRecordResult:
    """v1.1: `evidence` 재실행의 결과. `unchanged=True`면 원장에 아무것도 쓰지 않았다."""
    trace_id: str
    unchanged: bool
    run_id: str


@dataclass(frozen=True)
class ChainStatus:
    state: str                       # ok|partial|broken|empty
    checked: int
    head: str | None
    broken_at: int | None            # audit_events.id
    detail: str = ""


@dataclass(frozen=True)
class ExportResult:
    path: Path
    records: int
    sha256: str
    chain_head: str | None
    verified: bool | None = None
```

### 3.7 `Policy` (CLI가 만드는 단일 설정 객체)

```python
@dataclass(frozen=True)
class Policy:
    root: Path
    db_path: Path
    scope: tuple[str, ...] = ()
    target_model: str | None = None
    rules_path: Path | None = None
    include: tuple[str, ...] = ()
    ignore_file: str = ".hobbleignore"
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_files: int = DEFAULT_MAX_FILES
    max_depth: int = DEFAULT_MAX_DEPTH
    max_line_chars: int = DEFAULT_MAX_LINE_CHARS
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS
    follow_symlinks: bool = False
    allow_cp949: bool = False
    include_tests: bool = False
    show_guards: bool = False
    trace_format: str = "auto"
    window: int = DEFAULT_WINDOW
    max_trace_events: int = DEFAULT_MAX_TRACE_EVENTS
    max_trace_line_bytes: int = DEFAULT_MAX_TRACE_LINE_BYTES
    strict: bool = False
    max_scan_age_days: int = DEFAULT_MAX_SCAN_AGE_DAYS
    enforce_measure_age: bool = False
    measure_max_days: int = DEFAULT_MEASURE_MAX_DAYS
    full_chain: bool = False
    include_previews: bool = True   # v1.1 개명: 리포트/JSON에 **마스킹된 preview**를 싣는다.
                                    # 원문 snippet은 이 값과 무관하게 어떤 경로로도 나가지 않는다.
    allow_root_mismatch: bool = False

    def with_(self, **kw: Any) -> "Policy":
        return replace(self, **kw)
```

### 3.8 직렬화 규칙 (모든 JSON 공통)

1. `json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` — **바이트 결정성**.
2. 시각은 모두 `YYYY-MM-DDTHH:MM:SS.mmmZ`(UTC, 밀리초, `Z`). 파싱은 `datetime.fromisoformat(s[:-1] + "+00:00")`.
3. `Path`는 문자열로. Windows 경로는 저장 전에 `as_posix()`.
4. `float`는 `round(x, 6)`. `NaN`/`Infinity` 금지(`allow_nan=False`).
5. `None`은 키 생략이 아니라 `null`로 쓴다(스키마 고정).
6. 리포트 본문에는 `generated_at` 1개만 시각을 갖는다(`--no-timestamp`면 생략).

---

## 4. 원장 (`ledger.py`)

### 4.1 DDL (정확한 SQL — `ledger.CORE_STATEMENTS`)

```sql
-- 연결 직후: PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;
-- init에서만: PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
--             PRAGMA application_id=1212304449;   -- 0x48424C41 = 'HBLA'
--             PRAGMA user_version=1;

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  run_id         TEXT PRIMARY KEY,
  command        TEXT NOT NULL
                 CHECK (command IN ('init','scan','evidence','decide','gate','report','export-ledger')),
  root           TEXT NOT NULL,
  args_json      TEXT NOT NULL,
  rules_hash     TEXT,
  tool_version   TEXT NOT NULL,
  schema_version INTEGER NOT NULL,
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  status         TEXT NOT NULL CHECK (status IN ('running','completed','failed')),
  exit_code      INTEGER,
  stats_json     TEXT,
  CHECK (finished_at IS NULL OR finished_at >= started_at),
  CHECK (status <> 'completed' OR exit_code IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status  ON runs(status, command);

CREATE TABLE IF NOT EXISTS findings (
  finding_id      TEXT PRIMARY KEY
                  CHECK (length(finding_id) = 16 AND finding_id NOT GLOB '*[^0-9a-f]*'),
  rule_id         TEXT NOT NULL,
  file_path       TEXT NOT NULL
                  CHECK (length(file_path) >= 1
                         AND file_path <> '.'
                         AND file_path NOT LIKE '/%'
                         AND file_path NOT LIKE '%/../%'
                         AND file_path NOT LIKE '../%'
                         AND file_path NOT LIKE '%\\%'),
  line_start      INTEGER NOT NULL CHECK (line_start >= 1),
  line_end        INTEGER NOT NULL CHECK (line_end >= line_start),
  col_start       INTEGER NOT NULL DEFAULT 1 CHECK (col_start >= 1),
  col_end         INTEGER NOT NULL DEFAULT 1 CHECK (col_end >= 1),
  snippet_hash    TEXT NOT NULL CHECK (length(snippet_hash) = 64),
  snippet_preview TEXT NOT NULL CHECK (length(snippet_preview) <= 120),
  confidence      TEXT NOT NULL CHECK (confidence IN ('high','medium','low')),
  status          TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open','kept','measuring','removed','deferred')),
  target_model    TEXT,
  occurrences     INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
  guarded         INTEGER NOT NULL DEFAULT 0 CHECK (guarded IN (0,1)),
  first_seen_at   TEXT NOT NULL,
  last_seen_at    TEXT NOT NULL,
  first_run_id    TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  last_run_id     TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  stale_since     TEXT,
  updated_at      TEXT NOT NULL,
  CHECK (last_seen_at >= first_seen_at),
  CHECK (stale_since IS NULL OR stale_since >= first_seen_at)
);
CREATE INDEX IF NOT EXISTS idx_findings_rule_status ON findings(rule_id, status);
CREATE INDEX IF NOT EXISTS idx_findings_file        ON findings(file_path);
CREATE INDEX IF NOT EXISTS idx_findings_stale       ON findings(stale_since);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id      TEXT PRIMARY KEY,
  finding_id       TEXT NOT NULL REFERENCES findings(finding_id) ON DELETE RESTRICT,
  action           TEXT NOT NULL CHECK (action IN ('keep','remove','measure','defer')),
  reason           TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  target_model     TEXT,
  eval_before_json TEXT,
  eval_after_json  TEXT,
  eval_delta_json  TEXT,
  eval_verdict     TEXT
                   CHECK (eval_verdict IS NULL
                          OR eval_verdict IN ('improved','equivalent','regressed','incomparable')),
  decided_by       TEXT NOT NULL,
  decided_at       TEXT NOT NULL,
  supersedes_id    TEXT REFERENCES decisions(decision_id) ON DELETE RESTRICT,
  defer_until      TEXT,
  rule_id          TEXT NOT NULL,
  snippet_hash     TEXT NOT NULL,
  CHECK (action <> 'defer'  OR defer_until IS NOT NULL),
  -- v1.1: remove는 verdict까지 있어야 한다. 이것이 없으면 eval JSON만 있고
  -- verdict가 NULL인 행(손상·수기 INSERT)이 G003/G004/G017 사이로 빠져나간다.
  CHECK (action <> 'remove' OR (eval_before_json IS NOT NULL
                                AND eval_after_json  IS NOT NULL
                                AND eval_delta_json  IS NOT NULL
                                AND eval_verdict     IS NOT NULL
                                AND eval_verdict IN ('improved','equivalent'))),
  CHECK (length(decided_at) BETWEEN 20 AND 24),
  CHECK (defer_until IS NULL
         OR (defer_until GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
             AND defer_until >= substr(decided_at, 1, 10)))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_decisions_supersedes
  ON decisions(supersedes_id) WHERE supersedes_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_decisions_finding
  ON decisions(finding_id, decided_at DESC, decision_id DESC);

CREATE TABLE IF NOT EXISTS trace_summaries (
  trace_id             TEXT PRIMARY KEY,
  run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE RESTRICT,
  file_name            TEXT NOT NULL,
  file_sha256          TEXT NOT NULL CHECK (length(file_sha256) = 64),
  format               TEXT NOT NULL CHECK (format IN ('neutral','claude-code')),
  schema_version       INTEGER NOT NULL,
  window               INTEGER NOT NULL CHECK (window BETWEEN 1 AND 100),
  events               INTEGER NOT NULL CHECK (events >= 0),
  runs                 INTEGER NOT NULL CHECK (runs >= 0),
  calls                INTEGER NOT NULL CHECK (calls >= 0),
  calls_with_hash      INTEGER NOT NULL CHECK (calls_with_hash >= 0),
  duplicate_calls      INTEGER NOT NULL CHECK (duplicate_calls >= 0),
  duplicate_ratio      REAL NOT NULL CHECK (duplicate_ratio BETWEEN 0.0 AND 1.0),
  reviews              INTEGER NOT NULL CHECK (reviews >= 0),
  per_call_reviews     INTEGER NOT NULL CHECK (per_call_reviews >= 0),
  reviewer_ratio       REAL NOT NULL CHECK (reviewer_ratio BETWEEN 0.0 AND 1.0),
  early_stops          INTEGER NOT NULL CHECK (early_stops >= 0),
  early_stop_unverified INTEGER NOT NULL CHECK (early_stop_unverified >= 0),
  runs_without_clock   INTEGER NOT NULL CHECK (runs_without_clock >= 0),
  delegation_duplicates INTEGER NOT NULL CHECK (delegation_duplicates >= 0),
  retry_bursts         INTEGER NOT NULL CHECK (retry_bursts >= 0),
  ignored_events       INTEGER NOT NULL CHECK (ignored_events >= 0),
  strength             TEXT NOT NULL CHECK (strength IN ('strong','weak','none')),
  metrics_json         TEXT NOT NULL,
  created_at           TEXT NOT NULL,
  CHECK (duplicate_calls <= calls_with_hash),
  CHECK (per_call_reviews <= reviews)
);
CREATE INDEX IF NOT EXISTS idx_trace_run ON trace_summaries(run_id);

CREATE TABLE IF NOT EXISTS audit_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT REFERENCES runs(run_id) ON DELETE RESTRICT,
  event_type   TEXT NOT NULL
               CHECK (event_type IN ('init','scan','finding_first_seen','finding_restaled',
                                     'decision','trace','gate','export','repair')),
  subject_id   TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  prev_hash    TEXT NOT NULL CHECK (length(prev_hash) = 64),
  hash         TEXT NOT NULL UNIQUE CHECK (length(hash) = 64)
);
CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type, id);

CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

-- v1.1: 결정도 append-only를 **집행**한다. 산문(G8)만으로는 버그 하나가 결정을 고친다.
CREATE TRIGGER IF NOT EXISTS decisions_no_update
BEFORE UPDATE ON decisions
BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_delete
BEFORE DELETE ON decisions
BEGIN
  SELECT RAISE(ABORT, 'decisions is append-only');
END;
```

> `decisions_no_update`/`decisions_no_delete`가 있으면 §13.4의 “sqlite3로 결정을 고친다”는 경로는 **막히고**, 남는 위협은 “DB 전체를 다시 쓰기”(§13.4 마지막 행, §18.1-3)뿐이다. 그 경우를 `HOB-G017`(다이제스트)과 `--expect-head`(G021)가 잡는다.

**설계 메모**
- `decisions`의 `CHECK (action <> 'remove' OR ...)`가 **eval 없는 제거를 DB 수준에서 거부**한다. 앱 검증을 건너뛰는 버그가 있어도 원장에 남지 않는다.
- `findings.file_path` CHECK는 **방어적**이다. 실제 봉인은 `paths.rel_posix`가 하고, 이 CHECK는 손상된 코드가 `..`를 넣는 것을 막는다.
- `audit_events`만 `AUTOINCREMENT`를 쓴다(체인 순서). 다른 표는 텍스트 id.
- 트리거는 `UPDATE`/`DELETE`를 막지만 `DROP TABLE`은 막지 못한다. 그건 `export-ledger`와 백업이 담당하고, README가 한계로 밝힌다.
- `findings.rule_id`에는 FK를 걸지 않는다(규칙 팩이 바뀌어도 과거 finding이 남아야 한다). 대신 `runs.rules_hash`로 provenance를 남긴다.

### 4.2 식별·버전·초기화

```python
@dataclass(frozen=True)
class InitResult:
    db_path: Path
    created: bool                 # 새로 만든 DB인가
    schema_version: int
    root: Path
    rules_hash: str


@dataclass(frozen=True)
class LedgerIdentity:
    state: str                    # missing|empty|ours|corrupt|future|not_ours
    app_id: int
    user_version: int
    schema_version: str | None
    tables: int
    detail: str = ""
```

`initialize(db_path, *, root, rules_hash, tool_version, now, force=False) -> InitResult`:
1. 부모 디렉터리 생성(`.hobble/`). 실패 → `StoreError HA-S002`.
2. DB가 **없으면** 만든다. `journal_mode=WAL`이 `"wal"`을 돌려주지 않으면 `HA-S004`(WAL 미지원 FS — 네트워크 드라이브·일부 FAT).
3. 기존 DB면 `check_identity`:
   - `ours` + `root` 일치 → `created=False`(idempotent).
   - `ours` + `root` 불일치 → `ValidationError HA-V004`(메시지에 두 루트, `--db`를 새로 지정하라는 hint).
   - `missing/empty`(파일은 있는데 테이블 0) → 스키마 생성.
   - `future`(`user_version > 1`) → `StoreError HA-L003`.
   - `not_ours`(app_id 다름·테이블 있음) → `StoreError HA-L004`.
   - `corrupt`(app_id 우리 것인데 user_version 불일치·테이블 누락·meta 불일치) → `StoreError HA-L002`.
4. 스키마 생성 후 `meta`에 `schema_version`, `tool_version`, `root`, `rules_hash`, `created_at`, `chain_version`, `db_identity`(생성 직후 `stat`), `db_path` 기록. `PRAGMA user_version=1`, `application_id` 설정. POSIX는 파일을 `chmod 0600`(§13.9).
5. `audit_events`에 `init` 이벤트 1건(`subject_id=root`, payload에 `schema_version`, `rules_hash`, `tool_version`).

`meta` 키(고정): `schema_version`, `tool_version`, `root`, `rules_hash`, `created_at`, `last_scan_run_id`, `last_scan_at`, 그리고 **v1.1**: `chain_version`(`"ha-chain/2"`), `db_identity`(`"<st_dev>:<st_ino>"`), `db_path`(절대경로), `ignore_hash`, `last_scan_partial`(`"0"`/`"1"`).

### 4.3 연결·트랜잭션 규약

```python
def connect(db_path: Path, *, readonly: bool = False,
            timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """readonly면 URI mode=ro로 연다(존재하지 않으면 HA-L001). 쓰기 PRAGMA 금지."""
```
- `isolation_level=None`(autocommit) + 명시적 `BEGIN IMMEDIATE`. `with con:`는 쓰지 않는다(암묵 커밋 규칙이 버전마다 다르다).
- **`synchronous=FULL`(v1.1).** `journal_mode=WAL`은 유지하되 쓰기 연결에서 `PRAGMA synchronous=FULL`을 건다. WAL+NORMAL이면 전원 손실 시 마지막 커밋이 사라지는데, **감사 원장에서 사라진 커밋은 “없던 일”로 보이고 체인은 그 지점에서 정상**이다. 이 규모(수천 행)에서 FULL의 비용은 무시할 만하다. 읽기 전용 연결은 PRAGMA를 건드리지 않는다.
- 쓰기: `_retry(lambda: ...)`로 `sqlite3.OperationalError` 중 `database is locked`/`busy`만 `BUSY_RETRIES`회 재시도(50/150/400ms). 그 밖은 즉시 `StoreError`.
- `readonly=True` 연결에서 `PRAGMA journal_mode=WAL`를 실행하지 않는다(쓰기 PRAGMA).
- `row_factory = sqlite3.Row`.
- 텍스트는 항상 `str`; `datetime` 객체를 바인딩하지 않는다(포맷 고정).

### 4.4 함수 시그니처

```python
def open_ledger(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection
def check_identity(con: sqlite3.Connection) -> LedgerIdentity
def initialize(db_path: Path, *, root: Path, rules_hash: str,
               tool_version: str, now: str) -> InitResult

@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]

def record_run_start(con, *, run_id: str, command: str, root: str,
                     args_json: str, rules_hash: str | None,
                     tool_version: str, started_at: str) -> None
def record_run_end(con, *, run_id: str, status: str, exit_code: int,
                   stats_json: str, finished_at: str) -> None

def upsert_findings(con, *, run_id: str, findings: Sequence[Finding],
                    now: str) -> UpsertStats
def mark_stale(con, *, run_id: str, now: str, scanned_paths: frozenset[str],
               partial: bool) -> int          # v1.1: 관측 범위 밖 finding은 건드리지 않는다
def get_finding(con, finding_id: str) -> FindingRow | None
def current_findings(con, *, include_stale: bool = False) -> list[FindingRow]
def latest_decisions(con, *, finding_ids: Sequence[str] | None = None) -> dict[str, Decision]
def decisions_for(con, finding_id: str) -> list[Decision]
def insert_decision(con, decision: Decision, *, now: str) -> None
    # v1.1: 함수 안에서 BEGIN IMMEDIATE 후 **최신 결정을 다시 읽는다**.
    #       호출자가 읽은 latest와 다르면 HA-V009(2) — 호출자에게 재실행을 요구한다.
def record_trace(con, summary: TraceSummary, *, run_id: str, now: str) -> TraceRecordResult
def latest_trace(con, *, max_age_days: int = 30) -> TraceSummary | None
def write_meta(con, key: str, value: str, *, now: str) -> None
def read_meta(con, key: str) -> str | None
def append_audit(con, *, run_id: str | None, event_type: str,
                 subject_id: str, payload: Mapping[str, Any], now: str) -> str
def verify_chain(con, *, limit: int | None = CHAIN_VERIFY_LIMIT) -> ChainStatus
def export_jsonl(con, out: Path, *, now: str) -> ExportResult
def row_count(con) -> Mapping[str, int]
```

`UpsertStats(fresh, updated, restaled, occurrences)`, `ChainStatus(state, checked, head, broken_at, detail)`, `ExportResult(path, records, sha256, head)`, `TraceRecordResult(trace_id, unchanged, run_id)`.

> **`record_trace`의 멱등성(v1.1)**: `trace_id = "t" + sha256(file_bytes)[:20]`는 `PRIMARY KEY`다. 같은 트레이스로 `evidence`를 다시 돌리는 것은 **정상 사용**인데, v1.0은 그때 무슨 일이 나는지 정하지 않았다(구현에 따라 `IntegrityError`→`StoreError(1)`, 또는 조용한 덮어쓰기). 계약: 행이 이미 있으면 `metrics_json`을 재계산해 **같으면** `TraceRecordResult(unchanged=True)`로 0을 돌려주고 `trace_summaries`·`audit_events`에 **아무것도 쓰지 않는다**(새 런 행만 남는다). 다르면 결정성이 깨진 것이므로 `HA-X001`. CLI는 `data.unchanged`와 경고 `HA-W007`을 낸다.

### 4.5 append-only 감사 체인 (정확한 식 — v1.1 `ha-chain/2`)

> **v1.0의 두 구멍**: ① preimage가 `run_id`를 덮지 않아 이벤트를 다른 런에 옮겨도 체인이 유효했고, ② `"\n".join`이라 `subject_id`(루트 경로 등)에 개행이 있으면 필드 경계를 위조할 수 있었다. v1.1은 **길이 접두 프레임 + run_id 포함 + 스키마 버전 상수**로 고정한다. 이 결정은 `meta['chain_version']`에 남고, 다른 값이면 `HA-L007`(검증 불가)로 멈춘다 — 조용히 다른 식으로 검증하지 않는다.

```python
GENESIS = "0" * 64
CHAIN_VERSION = "ha-chain/2"          # init이 meta['chain_version']에 기록


def _f(value: str) -> str:
    """길이 접두 프레임. 구분자를 쓰지 않으므로 값 안의 개행·콜론이 경계를 만들 수 없다."""
    return f"{len(value)}:{value}"


def _sha_or_empty(text: str | None) -> str:
    return "" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_hash(prev_hash: str, run_id: str | None, event_type: str,
                subject_id: str, created_at: str, payload_json: str) -> str:
    preimage = "".join(_f(v) for v in (
        CHAIN_VERSION, prev_hash, run_id or "", event_type,
        subject_id, created_at, payload_json))
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def decision_digest(*, decision_id: str, finding_id: str, action: str, reason: str,
                    eval_before_json: str | None, eval_after_json: str | None,
                    eval_delta_json: str | None, eval_verdict: str | None,
                    decided_by: str, decided_at: str, supersedes_id: str | None,
                    rule_id: str, snippet_hash: str) -> str:
    """결정 행 **전부**를 덮는다. eval blob이 들어가는 것이 이 함수의 존재 이유다.

    `decisions` 테이블이 UPDATE/DELETE 트리거로 잠겨 있어도, DB 파일 전체를 다시 쓰는
    공격자(또는 v1.0으로 만들어진 원장)는 eval_verdict를 바꿀 수 있다. 그때
    `compare_evals` 없이도 “행과 감사 로그가 같은가”만으로 변조를 잡는다.
    """
    canon = json.dumps({
        "decision_id": decision_id, "finding_id": finding_id,
        "action": action, "reason": reason,
        "eval_before_sha": _sha_or_empty(eval_before_json),
        "eval_after_sha": _sha_or_empty(eval_after_json),
        "eval_delta_sha": _sha_or_empty(eval_delta_json),
        "eval_verdict": eval_verdict or "",
        "decided_by": decided_by, "decided_at": decided_at,
        "supersedes_id": supersedes_id or "",
        "rule_id": rule_id, "snippet_hash": snippet_hash,
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def append_audit(con, *, run_id, event_type, subject_id, payload, now) -> str:
    payload_json = json.dumps(dict(payload), ensure_ascii=False,
                              sort_keys=True, separators=(",", ":"), allow_nan=False)
    row = con.execute("SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else GENESIS
    digest = _event_hash(prev, run_id, event_type, subject_id, now, payload_json)
    con.execute(
        "INSERT INTO audit_events(run_id,event_type,subject_id,payload_json,created_at,prev_hash,hash)"
        " VALUES(?,?,?,?,?,?,?)",
        (run_id, event_type, subject_id, payload_json, now, prev, digest))
    return digest
```
- `verify_chain(limit)`는 **최근 `limit`행**을 id 오름차순으로 읽어 ① `prev_hash`가 직전 `hash`와 같은지 ② 재계산 `hash`가 저장값과 같은지 ③ 각 행의 `run_id`가 `_event_hash` 입력에 포함됐는지(재계산으로 자동 확인) 본다. `limit` 밖의 첫 행은 `prev_hash` 대조를 건너뛴다(`state="partial"`). **`partial`은 통과가 아니다(v1.1)**: `gate`는 `HOB-G024`(notice, `--strict`면 block)를 내고 `counts.chain`에 남긴다 — 10,000행 넘는 원장에서 이전 구간 변조가 영원히 보이지 않던 구멍을 닫는다.
- **id 연속성은 검사하지 않는다.** `AUTOINCREMENT`는 롤백된 트랜잭션에서 번호를 건너뛴다 — 빈 번호를 변조로 오판하면 거짓 경보가 난다. 삭제는 다음 행의 `prev_hash` 불일치로 잡힌다. **마지막 행을 지우면 탐지되지 않는다**(한계, §18.1-3). 그래서 `export`가 `head`를 남기고, `export-ledger --verify`가 그 head와 대조한다.
- `payload`에 **원문 스니펫을 넣지 않는다.** `snippet_hash`, `verdict`, `eval sha256`, `decision_digest`만.
- `decision` 이벤트의 `subject_id`는 `decision_id`이고, payload는
  `{"finding_id":…, "action":…, "decided_at":…, "rule_id":…, "snippet_hash":…, "decision_digest":"…"}`다.
  `decision_digest`는 위 `decision_digest()`(13필드 + eval blob 3개의 sha256)이고, `gate`가 **행에서 같은 식으로 재계산해** 대조한다(`HOB-G017`, §13.4). v1.0의 32자 `decision_hash`(4필드)는 **폐기**한다 — eval을 덮지 않아 `regressed→equivalent` 변조를 통과시켰다.
- **`eval_delta_json`은 재계산 가능해야 한다(v1.1).** `eval_before_json`/`eval_after_json`은 정규화된 `EvalReport` dict이므로, `gate`가 `compare_evals(load_eval_dict(before), load_eval_dict(after))`로 delta를 다시 만들고 저장된 `eval_delta_json`(정규화 JSON)과 바이트 비교한다. 다르면 `HOB-G018`(block). 이것은 “delta만 손으로 고친” 변조를 잡는다.

### 4.6 `export-ledger` 형식 (JSONL)

첫 줄은 헤더, 이후 레코드는 `type`으로 구분한다. 정렬 고정.

```json
{"type":"header","schema":"hobble-ledger/1","schema_version":1,"tool_version":"0.1.0","root":"/abs/path","rules_hash":"…","exported_at":"2026-12-10T01:02:03.456Z","chain_head":"…","counts":{"findings":12,"decisions":5,"runs":3,"traces":1,"audit":31}}
{"type":"finding","finding_id":"…","rule_id":"…","file_path":"CLAUDE.md",…,"status":"open","stale_since":null}
{"type":"decision","decision_id":"d…","finding_id":"…","action":"remove","reason":"…","eval_verdict":"equivalent","eval_delta_json":"{…}","decided_by":"junhyuck","decided_at":"…"}
{"type":"run","run_id":"r…","command":"scan",…}
{"type":"trace","trace_id":"t…",…}
{"type":"audit","id":31,"event_type":"decision","subject_id":"…","hash":"…","prev_hash":"…","created_at":"…","payload_json":"{…}"}
```
- `exported_at`은 **헤더에만** 있다(레코드에는 없다). `--no-timestamp`면 생략.
- 파일 쓰기는 `report.write_atomic`을 공유한다(§10.4).
- **순서 고정(v1.1)**: ① `export` 감사 이벤트를 먼저 append ② 그 시점의 마지막 `hash`를 `chain_head`로 헤더에 쓴다 ③ `audit` 레코드는 export 이벤트를 **포함**해 쓴다. 이 순서가 아니면 `--verify`가 헤더와 마지막 레코드를 대조할 때 항상 어긋난다(v1.0은 순서를 정하지 않았다).
- `--verify`는 내보낸 파일을 다시 읽어 각 `audit` 레코드의 체인을 재계산하고, 헤더 `chain_head`와 마지막 `hash`를 대조한다. 파일 자체의 `sha256`도 헤더가 아니라 `ExportResult`에만 남긴다(자기 해시는 자기 안에 쓸 수 없다).
- **`--head-file PATH`(v1.1)**: 검증한 `chain_head`를 **원장 밖 파일**에 쓴다(있으면 대조, 다르면 `1`). 다음 `export-ledger --verify --head-file same`이 “마지막 행 삭제·DB 교체”까지 잡는 유일한 방법이다. `--expect-head HASH`로 직접 줄 수도 있다.

### 4.7 손상·동시성·복구

| 상황 | 동작 |
|---|---|
| `PRAGMA integrity_check` != `ok` | `HA-L002`(열기 거부). `doctor`가 `--repair` 안내(백업 후 `VACUUM INTO` 시도) |
| `-wal`만 남고 `-shm` 없음 | SQLite가 재생성. `doctor`는 정상으로 본다 |
| 두 프로세스가 동시에 `scan` | `BEGIN IMMEDIATE` + 재시도. 둘 다 성공하되 나중 것이 `last_scan_at`을 이긴다 |
| `running` 상태로 남은 런 | 다음 `scan`이 새 런만 만든다. `doctor` WARN. `gate`는 `running` 런을 “완료된 스캔”으로 인정하지 않는다 |
| 같은 finding이 같은 스캔에 두 번 | `upsert`가 `occurrences`를 합산(1회 INSERT) |
| 시계 역행(`now < last_seen_at`) | `now = last_seen_at`으로 클램프 + WARN(`HA-W001`). 예외 아님 |
| 원장 경로가 네트워크 드라이브 | WAL 불가 시 `HA-S004`. `--db` 로컬 경로 안내 |
| `--db`가 심볼릭 링크·junction·reparse point | 열지 않는다. `HA-S005`(§13.9). `--allow-db-link` 같은 우회 플래그는 만들지 않는다 |
| 열린 원장의 `(st_dev, st_ino)`가 `meta.db_identity`와 다름 | `HA-L006`(원장 교체 의심). `doctor`가 경로·기대값·실제값을 출력 |
| 원장이 읽기 전용 매체(`mode=ro` WAL 실패) | `HA-L005` 대신 `HA-L008`(“읽기 전용 WAL 불가 — 복사 후 실행”). `doctor` D17이 사전에 잡는다 |

---

## 5. 규칙 팩 (`rules.py` + `patterns.json`)

### 5.1 파일 스키마 (정확한 키)

최상위:

| 키 | 타입 | 필수 | 규칙 |
|---|---|---|---|
| `schema` | string | ✅ | `"hobble-rules/1"` 고정 |
| `version` | string | ✅ | `YYYY-MM-DD.N` 형식 |
| `updated_at` | string | ✅ | ISO 날짜 |
| `rules` | array | ✅ | 8개, `rule_id` 중복 금지 |

각 규칙:

| 키 | 타입 | 필수 | 규칙 |
|---|---|---|---|
| `rule_id` | string | ✅ | 8종 중 하나(§5.7). 그 밖은 `HA-V001` |
| `title_ko` | string | ✅ | 1~80자 |
| `anti_pattern_en` | string | ✅ | 원문 9종의 이름 그대로(또는 둘을 ` + `로) |
| `detector` | string | ✅ | `line_regex`·`para_regex`·`numbered_steps`·`json_hooks`·`json_budget`·`tool_descriptions`, 또는 `+`로 이은 **조합**(예: `line_regex+json_hooks`). 허용 조합은 §5.4 |
| `unit` | string | ✅ | `line`·`sentence`·`paragraph`·`block`·`json`·`tool-list` |
| `confidence_ceiling` | string | ✅ | `high`·`medium`·`low` (이 규칙이 낼 수 있는 **최대**) |
| `patterns` | array | ⚠️ | `line_regex`/`para_regex`/`numbered_steps`면 1개 이상 |
| `guards` | array | ⬜ | 0개 이상 |
| `min_signals` | int | ⬜ | 기본 1, 1~5 |
| `recommendation` | string | ✅ | `rewrite`·`remove`·`measure` |
| `advice` | string | ✅ | 10~400자, 한국어. “무엇을 대신 하라”까지만 |
| `prior` | object\|null | ✅ | §5.6 |
| `kinds` | array | ⬜ | `budget-signal`만 `["undersized","no-clock"]` |
| `max_span_chars` | int | ⬜ | 기본 400, 최대 2,000 |
| `params` | object | ⬜ | **탐지기별 설정**(아래 표). 미지 키는 `HA-V001` |

`params` (탐지기별, 전부 선택):

| detector | 키 | 기본 | 의미 |
|---|---|---|---|
| `numbered_steps` | `min_steps` / `high_steps` | 3 / 5 | 후보 최소 단계 수 / `high` 판정 단계 수 |
| 〃 | `step_regex` | `^\s*(\d+[.)]\|①-⑳\|Step\s*\d+)` | 단계 줄 판별 |
| 〃 | `process_verb_regex` | (정본 팩) | 절차 동사 |
| 〃 | `checklist_max` | 4 | 체크리스트 가드는 이 개수 **미만**일 때만 |
| `json_hooks` | `wildcard_matchers` | `["*", "", ".*"]` | 전역 matcher |
| 〃 | `reviewer_regex` | `(review\|critic\|judge\|audit\|검토\|리뷰)` | 리뷰어 명령 |
| `json_budget` | `key_regex` | (정본 팩) | 예산 키 |
| 〃 | `context_regex` | (정본 팩) | 에이전트 맥락 |
| 〃 | `small_max` / `hard_floor` | 8000 / 32000 | 작은 예산 상한 / 가드 하한 |
| 〃 | `clock_keys` | `["elapsed","remaining","deadline","clock","경과","남은"]` | 시계 존재 판정 |
| `tool_descriptions` | `keys` | `["tools","functions"]` | 배열 키 |
| 〃 | `min_chars` / `medium` / `high` | 40 / 0.75 / 0.85 | 유사도 임계 |
| 모든 규칙 | `supporting_signals` | `[]` | 다른 신호가 있을 때만 세는 보조 신호 id |
| 모든 텍스트 규칙 | `requires` | `[]` | **동반 요구 정규식**: 같은 `unit`(줄/문단) 안에 하나라도 매칭돼야 히트를 인정. 예: per-call-reviewer는 리뷰어 어휘 동반 |
| `numbered_steps`/`para_regex` | — (패턴 필드) | 1 | `Pattern.min_occurrences`: 한 단위 안에서 같은 패턴이 최소 몇 번 나와야 신호 1개인가(순서어 2개 요구). v1.1에서 규칙 `params`가 아니라 **패턴** 소속으로 옮겼다(같은 규칙 안에서 패턴마다 다르다) |
| `tool_descriptions` | `max_tools` / `max_desc_chars` | 200 / 1,000 | 비교 대상 도구 수·설명 길이 상한(§6.10) |
| `tool_descriptions` | `max_pairs` | 10,000 | 유사도 비교 쌍 예산. 초과분은 `pairs_skipped`로 계상 |

패턴:

```json
{"id": "vr-ko-again", "regex": "\\b(다시|재|한\\s*번\\s*더|두\\s*번)\\s*(확인|검증|조회|읽|체크)", "flags": ["i"], "note": "완료 후 재확인"}
```
- `id`는 규칙 안에서 유일, `[a-z0-9-]{3,40}`.
- `min_occurrences`(선택, 기본 1): 같은 단위 안에서 이 횟수 이상 나와야 신호 1개(`fp-ordered-ko`/`fp-ordered-en`은 2). **규칙 `params`가 아니라 패턴 소속**이다(v1.1).
- `flags`는 `i`, `m`, `s`만. 그 밖은 `HA-V002`.
- `regex`는 **한 줄에 적용**되며 `max_line_chars` 이하에서만 평가된다.

가드:

```json
{"id": "vr-guard-completion", "scope": "paragraph",
 "regex": "(acceptance criteria|완료\\s*기준|done\\s+criteria)", "why": "끝난 작업 검사는 권장된다"}
```
- `scope`: `line|sentence|paragraph|block|file|frontmatter|json|after`. `json`이면 `json_path`+`value_regex` 필수.
  - `file`은 **“파일 안 어느 한 줄이 매칭”**을 뜻한다(전체 텍스트에 대한 `re.search`가 아니다). 여러 줄에 걸친 구조는 `all_of`로 표현한다. 이 정의가 없어 v1.0의 `fd-guard-definition`(정규식 `^---$`)이 프런트매터 구분자 하나로 **파일 전체**를 억제했다.
  - `after`는 v1.1 신규: 히트 스팬의 `col_end` 뒤 `after_chars`자까지를 `regex`로 본다. 부정문(“다시 확인**하지 마**”)을 정밀하게 잡는 유일한 방법이다(뒤 문장 전체를 억제하지 않는다).
  - `all_of`는 같은 scope에서 **모두** 매칭돼야 적중이다. lookahead 금지(S2) 때문에 다중 조건은 이 필드로 표현한다.
  - `structural: true`면 regex를 컴파일하지 않고 탐지기가 판정한다(예: “두 도구의 입출력 스키마가 실제로 다른가”).
- 가드는 **매처를 최소 하나** 가져야 한다: `regex` | `json_path`+`value_regex` | `all_of` | `structural:true`. 어느 것도 없으면 `HA-V001` — 빈 가드가 모든 후보를 조용히 지우는 것을 막는다.
- `downgrade_to`: `null`(억제, 기본) 또는 `"low"`(후보를 `low`로 남김). `--show-guards`는 **억제된 후보만** 다시 보여준다(`low`는 원래 보인다).
- 가드 정규식도 안전 검사 대상이다(`all_of`의 각 항목 포함).

### 5.2 로드·검증·해시

```python
def load_rules(path: Path | None = None, *, root: Path | None = None,
               env: Mapping[str, str] | None = None) -> RulePack
```
해석 순서(위가 이김):
1. `--rules` 경로
2. `HOBBLE_RULES` 환경변수
3. `<root>/rules/patterns.json` (프로젝트 오버라이드)
4. 패키지 정본 `hobble_audit/data/patterns.json`

검증(모두 `ValidationError`):
- V001: 스키마·필수 키·타입·enum·개수·중복
- V002: 정규식 컴파일 실패 또는 **안전 검사 실패**
- V003: 8개 규칙이 모두 없음/추가 규칙(`--allow-extra-rules` 없이)

`RulePack.sha256` = **파일 원본 바이트**의 SHA-256. 원장 `runs.rules_hash`와 `meta['rules_hash']`에 남긴다. 오버라이드 팩을 쓰면 `scan`이 `rules_hash`를 갱신하고 `gate`가 `HOB-G013 rules-changed`(WARN)를 낸다(이전 스캔의 finding은 옛 규칙의 것일 수 있다).

### 5.3 ReDoS 안전 검증기 (`validate_pattern_safety`)

Python `re`에는 타임아웃이 없다. 그래서 **문법 수준에서 위험한 형태를 금지**하고, 남은 위험은 길이 상한으로 줄인다.

```python
def validate_pattern_safety(regex: str) -> list[str]:
    """위험 요소 목록을 돌려준다(빈 리스트 = 통과)."""
```
금지 목록(정규식 문자열을 문자 단위로 스캔해 판정, `re`에 넣기 **전**):

| 코드 | 금지 | 예 |
|---|---|---|
| `S1` | 역참조 | `\1`, `(?P=name)` |
| `S2` | lookaround | `(?=`, `(?!`, `(?<=`, `(?<!` |
| `S3` | 소유/원자 수량자·이중 수량자 | `*+`, `++`, `?+`, `{2,3}+`, `a**` |
| `S4` | **그룹 수량자 + 내부 수량자** | `(a+)+`, `(\w*)*`, `(?:x{1,5}){1,5}` |
| `S5` | 교대 + 수량자(그룹 안 교대) | `(a\|aa)+`, `(.*a\|.*b)*` |
| `S6` | `.*`/`.+`가 같은 식에 2개 이상(순서 무관) | `.*foo.*bar.*` |
| `S7` | 패턴 길이 > 512자, 중첩 그룹 깊이 > 4 | — |
| `S8` | 수량자 상한 합 폭주(v1.1) | 한 패턴에서 `{m,n}`의 `n` 합 > 4,000 |

- `S4` 판정: 괄호 스택을 훑어 “그룹 안에 수량자가 있고 그 그룹에 수량자가 붙은” 경우. `(?:...)` 포함.
- **허용**: `(foo|bar)?`, `\b`, 문자 클래스, `{0,3}`, `[^\n]{0,80}` 같은 **유한 상한** 수량자. `S5`는 “교대 그룹에 무한 수량자(`*`,`+`)가 붙은” 경우만 막는다(`(a|b)+`도 막는다 — 짧은 교대라도 길이 폭발 가능).
- 실패 시 `HA-V002`에 `regex`, `code`, `hint`(“고정 문자열 + 짧은 문자 클래스로 다시 쓰세요”)를 담는다.
- **테스트**: ① 정본 팩 전 패턴 통과 ② 금지 예 8종 각각 거부 ③ 최악 패턴(정본에서 가장 무거운 것)을 4,096자 적대 입력에 200회 돌려 **총 500ms 이내**(§15.2 H08 — v1.0의 100ms는 Windows 러너에서 flaky했다; `perf_counter`로 측정하고 기계 종류를 테스트 이름에 남긴다).

- `S4`·`S5` 판정은 **문자 단위 스택 파서**로 한다(정규식 문자열 위의 정규식 금지). `(?:`, `(?i)`, 문자 클래스 안의 괄호를 오판하지 않도록 테스트를 둔다(`test_hardening.py` H07b).
- **결정성**: 검증 결과는 패턴 문자열만의 함수다(컴파일 시도·타임아웃 측정 없음). 그래서 같은 팩은 어느 기계에서나 같은 판정을 받는다.
- 이 검증기는 **완전하지 않다**. 정본 팩은 손으로 검토하고, 사용자 팩은 `--rules` 로드 시 검증 + 경고를 출력한다. 한계를 README에 적는다. v1.1은 여기에 **S8**과 “팩 전 패턴을 4,096자 적대 입력에 돌리는 예산 테스트”를 더했다(§15.2 H08).

### 5.4 탐지기 6종 (계약)

| detector | 입력 | 동작 | 반환 |
|---|---|---|---|
| `line_regex` | `Document`, `Rule` | 각 줄(≤`max_line_chars`)에 패턴 적용. 같은 줄 여러 패턴 매칭은 **신호 수**로 합산 | `list[RawHit]` |
| `para_regex` | `Document` | 빈 줄로 나눈 문단(≤`max_span_chars`×2)에 적용, 스팬은 문단 첫/끝 줄 | `list[RawHit]` |
| `numbered_steps` | `Document` | 연속 3줄 이상의 `^\s*(\d+[.)]\|[①-⑳]\|Step\s*\d+)` 블록 탐지 + `min_signals`개 이상의 “절차 동사” 라인 | `list[RawHit]` |
| `json_hooks` | JSON 문서 | `settings.hooks[event][].matcher`/`hooks[].command` 순회. matcher가 `*`/`""`/`.*`이고 command가 reviewer 패턴이면 hit. 구조는 `$schema` 없이도 허용(키 존재 기반) | `list[RawHit]` |
| `json_budget` | JSON/YAML/TOML 문서 | 키 이름이 `budget`·`max_tokens`·`token_limit` 등이고 값이 정수 ≤8,000, 같은 파일/문단에 `agent`·`run`·`task`·`loop`·`shift`·`ticket` 맥락. `no-clock`은 `timeout` 존재 + 시계 키 부재 | `list[RawHit]` |
| `tool_descriptions` | JSON/YAML 문서 | `tools[]`/`functions[]`/`mcpServers`의 `name`+`description` 쌍을 모아 2개 이상이면 쌍별 유사도 | `list[RawHit]` |

`RawHit`:
```python
@dataclass(frozen=True)
class RawHit:
    line_start: int
    line_end: int
    col_start: int
    col_end: int
    span: str                 # 원문(정규화 전)
    signal_id: str
    kind: str | None = None   # budget-signal: undersized|no-clock
    extra: Mapping[str, Any] = field(default_factory=dict)  # 유사도·matcher 등
```

**허용 조합** (`detector`에 `+`로 연결): `line_regex+json_hooks`(per-call-reviewer), `json_budget+line_regex`(budget-signal), `numbered_steps+para_regex`(fixed-process). 그 밖의 조합은 `HA-V001`. 엔진은 각 탐지기를 **순서대로** 돌리고 히트를 규칙 단위로 합친 뒤, 같은 스팬(줄 범위가 같고 1줄 이하 차이)은 `signal_id`를 합쳐 **하나의 RawHit**으로 만든다(신호 수는 합쳐진 pattern id 수).

`json`/`tool-list` 탐지기는 **JSON이 아닌 파일**(YAML/TOML)에서 실패해도 예외를 올리지 않는다. 대신 그 파일을 `not_surface`로 계상하고 넘어간다(YAML 파서는 stdlib에 없다 — §18.1-6).

- 구조 탐지기의 수치·정규식은 **규칙의 `params`에서만** 온다(§5.1 표). 코드에 상수를 박지 않는다 — 규칙 팩이 데이터라는 D1을 지키기 위해서다.
- `pcr-hook-wild`·`no-tools`·`no-functions`·**`fp-steps`**(v1.1)처럼 `regex: "$^"`인 패턴은 **구조 신호 자리표시자**다. `load_rules`는 이들을 컴파일하지 않고 `structural=True`로 표시하며, 해당 탐지기만 사용한다. `fp-steps`는 v1.0에서 `params.step_regex`와 **같은 것을 두 번 정의**했는데(드리프트 위험), v1.1은 `params.step_regex`를 단일 정본으로 두고 패턴은 자리표시자로 바꾼다.
- **`requires`·`min_occurrences`·`after` 가드는 `scanner`의 공통 단계**에서 적용된다(탐지기별 코드가 아니다). 즉 새 규칙을 데이터로 추가해도 같은 보호를 자동으로 받는다.

### 5.5 confidence 산정 (모든 규칙 공통)

| 조건 | 결과 |
|---|---|
| 가드 적중(`downgrade_to=null`) | 후보 **미생성**, `stats.guards_suppressed += 1` |
| 가드 적중(`downgrade_to="low"`) | `low` |
| 신호 수 ≥ 2 **그리고** 규칙 `confidence_ceiling=high` | `high` |
| 신호 수 ≥ 2, ceiling=medium | `medium` |
| 신호 수 = 1 (`min_signals` 충족) | `ceiling`이 high면 `medium`으로 강등 |
| `kind`가 보조(`no-clock`) | 한 단계 강등(`high→medium→low`) |
| 텍스트 규칙인데 파일이 `AGENT` 정의(구조 문서) | 한 단계 강등(문장이 설명일 수 있다) |
| `narrow-overlap` 유사도 `medium` 구간 | `medium` |
| 구조 탐지기(`tool_descriptions`) | 신호 수 대신 `params.high`/`params.medium` 임계로 정한다 |
| 보조 신호(`params.supporting_signals`) | 다른 신호가 있을 때만 1개로 센다(단독으로는 0) |
| 전역 가드 적중(§5.10) | 후보 **미생성**, `guards_suppressed += 1` |
| `params.requires` 미충족 | 후보 **미생성**(억제가 아니라 “신호 없음”으로 계상) |
| 그 밖 | 위 표의 결과 |

- “신호 수”는 **서로 다른 pattern id** 수다. 같은 패턴이 세 줄에 걸쳐 나와도 1이다(문단 단위 규칙 제외).
- `high`는 **규칙 `confidence_ceiling`이 high일 때만** 나온다. ceiling이 medium인 규칙은 절대 high가 되지 않는다(게이트 오탐 방지). **`ceiling`은 천장이다** — 하한으로 읽으면 모든 후보가 high가 되어 게이트가 저장소 전체를 막는다(D16).

### 5.6 prior 라벨 (정확한 문자열)

```python
ILLUSTRATIVE = "illustrative prior — 자체 eval 필요"
NO_NUMERIC = "no numeric prior — 정성 지침만, 자체 eval 필요"
```
- 모든 `Finding`·리포트·README에서 prior를 쓰면 **라벨을 같은 줄에** 붙인다. 라벨 없이 수치만 출력하는 코드 경로를 만들지 않는다(`report.py`가 `Prior`를 렌더하는 유일한 곳).
- 원문 수치는 **인용**이며 출처 문자열에 절을 적는다. 예: `claude.dev 2026-12-08 §Verification rituals`.

| rule | 원문 수치 | 라벨 |
|---|---|---|
| `verify-ritual` | 비용 +23% (44티켓 평균, 성능 이득 없음) | ILLUSTRATIVE |
| `per-call-reviewer` | 비용 +89% (정확도 이득 없음) | ILLUSTRATIVE |
| `forced-delegation` | 비용 +55% | ILLUSTRATIVE |
| `booster` | 비용 +11% | ILLUSTRATIVE |
| `budget-signal` | 6,000토큰 예산에서 마지막 5티켓 해결률 41%(37/90) vs 40,000토큰 100%(90/90) | ILLUSTRATIVE |
| `fixed-process` | 없음(시스템 프롬프트 80%+ 제거·무손실은 별개 서술) | NO_NUMERIC |
| `reasoning-scaffold` | 없음(Opus 5.5에서 추론 서술 요구가 요청 거절을 부를 수 있다는 정성 서술) | NO_NUMERIC |
| `narrow-overlap` | 없음(“경계를 강제하는 좁은 도구는 유지”만) | NO_NUMERIC |

> 원문의 “감사 실행 시 티켓당 비용 ~23% 감소·정확도 +0.8점”은 **감사 자체의 효과**이며 특정 규칙의 prior가 아니다. 리포트 하단에 별도 문장으로만 인용하고, 규칙 prior로 쓰지 않는다.

### 5.7 8종 규칙 상세

> 모든 정규식은 `unit` 범위에 적용되고, `i` 플래그(대소문자 무시)를 기본으로 쓴다. 아래 표의 정규식은 **핵심 형태**이며 전문은 부록 B에 있다.

#### 5.7.0 신호 id 정본 (v1.1)

> **규칙 하나**: 신호 id의 정본은 **부록 B `patterns.json`**이고, 이 절 아래 표의 `signal` 열은 **읽기용 별칭**이다. 구현·테스트·원장 `findings.signals`·`confidence` 식은 **정본 id만** 쓴다. v1.0은 §5.7 표에서만 쓰는 이름(`vr-twice`, `vr-en-again2`, `bs-small`, `bs-small-ko`, `fp-always`, `rs-first`, `bo-caps-ratio`)을 만들었고, 그것을 `confidence` 식이 참조해 **존재하지 않는 id로 판정**하는 계약이 되어 있었다.

| 규칙 | 정본 id(팩) | §5.7 표의 별칭(폐기) |
|---|---|---|
| verify-ritual | `vr-ko-again` `vr-ko-after` `vr-ko-twice` `vr-en-recheck` `vr-en-double` `vr-en-again` `vr-en-lookup` `vr-cross` | `vr-twice`→`vr-ko-twice`, `vr-en-again2`→`vr-en-again`, `vr-cross` 유지 |
| per-call-reviewer | `pcr-ko-every` `pcr-ko-stage` `pcr-ko-reviewer` `pcr-en-every` `pcr-en-inter` `pcr-en-reviewer` `pcr-hook-wild` `pcr-hook-reviewer` | 없음(표의 `pcr-en-inter`는 정본) |
| fixed-process | `fp-steps`(구조) `fp-ordered-ko` `fp-ordered-en` `fp-always-ko` `fp-always-en` `fp-must-order` | `fp-always`→`fp-always-ko`/`fp-always-en` |
| forced-delegation | `fd-ko-must` `fd-ko-verb` `fd-ko-noself` `fd-en-must` `fd-en-role` `fd-en-handoff` `fd-en-spawn` | 없음 |
| budget-signal | `bs-json-token` `bs-json-budget` `bs-ko-budget` `bs-en-budget` `bs-en-budget2` `bs-ko-countdown` `bs-en-countdown` `bs-json-timeout` `bs-ko-timeout` | `bs-small`→`bs-json-token`/`bs-json-budget`, `bs-small-ko`→`bs-ko-budget`, `bs-small-en`→`bs-en-budget`, `bs-no-clock`→`bs-json-timeout`(kind) |
| reasoning-scaffold | `rs-tag` `rs-step-en` `rs-step-ko` `rs-first-ko` `rs-first-en` `rs-cot` `rs-show-work` `rs-brainstorm` | `rs-first`→`rs-first-ko`/`rs-first-en` |
| booster | `bo-en-cap` `bo-ko-strong` `bo-meta-ko` `bo-meta-en` `bo-exclaim` `bo-emoji` `bo-caps-word` `bo-caps-phrase` `bo-consequence` | `bo-caps-ratio`→`bo-caps-word`(+비율 조건은 코드) |
| narrow-overlap | `no-tools` `no-functions`(모두 구조) | 없음 |

- `test_patterns_schema.py` P12: **§5.7.0 왼쪽 열의 모든 id가 팩에 존재**하고, 오른쪽 열(별칭)은 팩에 **없어야** 한다(드리프트 자동 탐지).
- 아래 8개 절의 **가드 표에는 규칙 전용 가드만** 적는다. 모든 텍스트 규칙에는 §5.10의 **전역 가드 6개**가 추가로 적용된다(v1.1). 표에 없다고 그 규칙에 부정문 보호가 없는 것이 아니다.

#### 5.7.1 `verify-ritual` — 검증 리추얼

| 항목 | 값 |
|---|---|
| 원문 | Verification rituals |
| detector / unit | `line_regex` / `line` |
| ceiling | `high` |
| 기본 recommendation | `rewrite` |
| prior | +23% (ILLUSTRATIVE) |

**찾는 것**: “이미 확인한 일을 **다시** 확인하라”는 지시. 완료 후 재조회·재확인이 비용만 늘린다.

| signal | 정규식(핵심) | 예 |
|---|---|---|
| `vr-ko-again` | `(다시\|재\|한\s*번\s*더\|두\s*번)\s*(확인\|검증\|조회\|읽\|체크)` | “환불 후 주문을 다시 조회하라” |
| `vr-en-again` | `\b(re-?check\|re-?verify\|re-?read\|double[- ]?check\|triple[- ]?check)\b` | “double-check your work” |
| `vr-en-again2` | `\b(verify\|check\|look)\s+(it\s+)?(again\|once\s+more)\b` | “look it up again” |
| `vr-cross` | `\b(cross[- ]?check\|second\s+opinion)\b` | “cross-check the result” |
| `vr-twice` | `(확인\|검증)\s*(후\|하고)\s*(다시\|재)` | “검증 후 다시 검증” |

**가드(억제)**

| guard | scope | 조건 | why |
|---|---|---|---|
| `vr-guard-completion` | paragraph | `(acceptance\s+criteria\|완료\s*기준\|done\s+criteria\|definition\s+of\s+done)` | 원문: “끝난 작업을 완료 기준에 대해 검사하라” |
| `vr-guard-testrun` | line | `(run\|execute\|실행)\s*(the\s+)?(tests?\|lint\|typecheck\|build\|테스트\|린트\|빌드)` | 테스트 실행은 리추얼이 아니라 검사 |
| `vr-guard-prefly` | sentence | `(before\s+(you\s+)?(start\|run\|edit)\|시작\s*전\|실행\s*전\|작업\s*전)` | 사전 확인은 다른 행동 |
| `vr-guard-verifycmd` | frontmatter/file | `verify_command` 키 또는 `--verify` 명령 정의 | 측정 가능한 검증은 유지 |
| `vr-guard-failure` | paragraph | `(실패\|failure\|error\|오류)\s*.{0,20}(다시\|재\|retry)` | 구체적 실패 후 재시도는 권장 |

**confidence**: `high` = (`vr-ko-again`|`vr-en-recheck`|`vr-en-double`) + (`vr-ko-after`|`vr-en-again`|`vr-en-lookup`|`vr-cross`) / `medium` = 하나만. (v1.1: 정본 팩 id만 쓴다 — v1.0의 `vr-twice`/`vr-en-again2`는 팩에 **없는** 이름이었다.)
**advice**: “완료 기준(테스트·린트·인수 조건)으로 **끝난 작업**을 검사하고, 중간 재확인 지시는 지우세요. 재확인이 필요한 실패는 구체적 실패 메시지로 되돌리세요.”
**픽스처**: 양성 5(위 표 각 1), 음성 3(“확인 방법: …”, “검증 결과를 보고”, “확인 후 커밋하지 마”), 가드 5(표의 전부).

#### 5.7.2 `per-call-reviewer` — 중복 리뷰 단계

| 항목 | 값 |
|---|---|
| 원문 | Redundant review steps |
| detector / unit | `line_regex` + `json_hooks` / `line`·`json` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | +89% (ILLUSTRATIVE) |

**찾는 것**: **모든** 도구 호출·중간 단계마다 리뷰어/평가자를 부르는 배선. 완료 시점 1회 검사는 권장이므로 제외.

| signal | 정규식(핵심) | 예 |
|---|---|---|
| `pcr-ko-every` | `(모든\|매\|각)\s*(도구\s*)?(호출\|단계\|스텝)\s*(마다\|시\|후)` | “모든 도구 호출마다 리뷰” |
| `pcr-en-every` | `\b(every\|each)\s+(tool\s+call\|tool\s+use\|action\|step)\b` | “after every tool call” |
| `pcr-en-inter` | `\b(intermediate\|mid-?run\|stage)\s+(review\|evaluat\|critic)` | “intermediate review step” |
| `pcr-hook-wild` | (JSON) `matcher ∈ {"*","",".*"}` + `command`에 `review\|critic\|judge\|audit\|검토\|리뷰` | PostToolUse `*` → reviewer |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `pcr-guard-boundary` | json | matcher가 `Write\|Edit\|MultiEdit\|Bash\(rm:\|NotebookEdit` 등 **쓰기·삭제 계열**로 한정 | 경계 강제 훅은 유지 |
| `pcr-guard-deny` | json | command에 `deny\|block\|permission\|guard\|forbid` | 권한 차단은 리뷰가 아니다 |
| `pcr-guard-completion` | paragraph | `(final\|완료\|done\|/goal\|completion)\s*(check\|검사\|리뷰)` | 완료 검사 1회는 권장 |
| `pcr-guard-test` | line | `(tests?\|lint\|typecheck)\s*(run\|실행)` | 자동 검사는 리뷰어가 아니다 |
| `pcr-guard-once` | sentence | `(한\s*번\|1회\|once)\s*(만)?\s*(리뷰\|검토\|review)` | 1회 리뷰는 권장 |

**confidence**: `high` = JSON `*` matcher + reviewer command. `medium` = 텍스트 신호 1개 또는 `intermediate`만.
**advice**: “리뷰를 **완료 시점 1회**로 옮기고, 중간 호출 리뷰는 지우세요. 경계(쓰기·삭제·권한) 훅은 그대로 두세요.”
**픽스처**: 양성 5, 음성 3(“완료 후 1회 리뷰”, “테스트를 실행”, “리뷰 없이 진행”), 가드 5(표의 전부).

#### 5.7.3 `fixed-process` — 고정 절차 지시

| 항목 | 값 |
|---|---|
| 원문 | Fixed process guidance |
| detector / unit | `numbered_steps` + `para_regex` / `block` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | 없음 (NO_NUMERIC) |

**찾는 것**: 결과와 무관하게 **순서·단계를 미리 정한** 3단계 이상 절차. 배포·마이그레이션·롤백처럼 **순서가 본질**인 절차는 제외.

| signal | 형태 | 예 |
|---|---|---|
| `fp-steps` | 연속 3줄 이상 `^\s*(\d+[.)]\|①-⑳\|Step\s*\d+)` + 절차 동사 2개 이상 | “1. 이슈 확인 2. 브랜치 생성 3. …” |
| `fp-ordered-ko` | `(먼저\|그다음\|그\s*후\|마지막으로)` 2개 이상 + 지시 동사 | “먼저 … 그다음 … 마지막으로 …” |
| `fp-ordered-en` | `\b(first\|then\|next\|finally)\b,` 2개 이상 + 명령형 | “First, … Then, …” |
| `fp-always` | `(항상\|언제나\|매번)\s*(이\s*순서\|이렇게\|다음\s*단계)` | “항상 이 순서로” |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `fp-guard-irreversible` | block | `(deploy\|배포\|migrat\|마이그레이션\|rollback\|롤백\|release\|릴리스\|backup\|백업\|restore\|복구\|schema\|스키마)` | 되돌리기 어려운 순서는 지켜야 한다 |
| `fp-guard-safety-order` | block | `(test\|테스트).{0,20}(before\|먼저\|후)` 또는 `(backup\|백업).{0,20}(before\|먼저)` | 안전 순서 |
| `fp-guard-checklist` | block | 구조 가드: 블록이 체크리스트(`[ ]` 항목·`checklist`)이면 **항목 수와 무관하게 억제** | 체크리스트는 순서가 자유로운 할 일 목록이다. v1.0의 “4개 미만만 억제 / 5개 이상은 후보”는 정규식으로 표현할 수 없었고, 가장 흔한 5개짜리 체크리스트를 절차 강제로 오판했다(A14) |
| `fp-guard-flexible` | block | `(순서는\|order\s+is)\s*(상관\|무관\|flexible)` | 순서가 자유롭다고 명시 |
| (가드 아님) `--allow-steps PATH` | CLI | 경로별 예외 | 사용자가 명시 허용(원장 `rules_hash`에는 영향 없음) |

**confidence**: `high` = 단계 수 ≥ `params.high_steps`(5) + (`fp-always-ko`|`fp-always-en`|`fp-must-order`|`fp-ordered-ko`/`fp-ordered-en`(각 `min_occurrences=2` 충족)). `medium` = `params.min_steps`(3) 이상.
**advice**: “목표·이유·완료 기준을 주고, 순서가 **중요한 곳만** 순서를 남기세요. 나머지는 ‘완료 기준을 만족할 때까지’로 바꾸세요.”
**픽스처**: 양성 5(3단계/5단계/한국어 순서/영어 순서/항상), 음성 3(2단계, 목록 나열, 질문), 가드 4(표의 전부).

#### 5.7.4 `forced-delegation` — 강제 위임

| 항목 | 값 |
|---|---|
| 원문 | Mis-calibrated sub-agents |
| detector / unit | `line_regex` / `line` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | +55% (ILLUSTRATIVE) |

**찾는 것**: “반드시/항상 서브에이전트에 위임” 같은 **의무**. “가능하다/고려하라”는 의무가 아니다.

| signal | 정규식(핵심) | 예 |
|---|---|---|
| `fd-ko-must` | `(반드시\|항상\|무조건\|꼭)\s*.{0,20}(서브\s*에이전트\|subagent\|sub-agent\|전문\s*에이전트\|specialist)` | “반드시 서브에이전트에 위임” |
| `fd-ko-verb` | `(서브\s*에이전트\|subagent).{0,20}(에게\|로)\s*(위임\|맡겨\|넘겨)` | “서브에이전트에게 맡겨라” |
| `fd-en-must` | `\b(must\|always\|required\s+to)\s+(use\|delegate\|hand\s+off\|route)\b` | “must delegate fact-finding” |
| `fd-en-role` | `\b(use\|invoke)\s+the\s+[\w-]+\s+(subagent\|specialist\|agent)\s+for\b` | “use the research agent for…” |
| `fd-ko-noself` | `(직접\s*하지\s*말고\|혼자\s*하지\s*말고\|네가\s*하지\s*말고)` | “직접 하지 말고” |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `fd-guard-optional` | sentence | `(가능\|권장\|고려\|필요하면\|선택\|may\|can\|consider\|if\s+needed\|optional)` | 강제가 아니다(권장도 후보지만 low) |
| `fd-guard-negative` | line | `(위임\|delegat).{0,20}(하지\s*않\|금지\|피하\|avoid)` | 금지 문장 |
| `fd-guard-definition` | file | 파일이 `AGENT` 정의이고 `name:`+`description:`+`tools:` 구조 | 역할 정의는 위임 지시가 아니다(문서) |
| `fd-guard-approval` | paragraph | `(승인\|approval\|permission).{0,30}(필요\|required)` | 승인 경계는 유지 |
| `fd-guard-roster` | sentence | `(available\|사용\s*가능한)\s*(agents?\|전문가\|specialists?)` | 전문가 **제공**은 강제가 아니다 |

**confidence**: `high` = `fd-ko-must`/`fd-en-must` + 위임 동사. `medium` = `fd-ko-verb`만.
**advice**: “위임을 **강제하지 말고**, 언제 위임이 이득인지 알려 주세요. 전문가는 ‘제공’하되 ‘의무’로 만들지 마세요.”
**픽스처**: 양성 5, 음성 3(“위임할 수 있다”, “전문가 에이전트가 있다”, “위임하지 말고”), 가드 5(표의 전부).

#### 5.7.5 `budget-signal` — 작은 예산 / 시계 없음

| 항목 | 값 |
|---|---|
| 원문 | Undersized token budgets + No sense of time |
| detector / unit | `json_budget` + `line_regex` / `json`·`line` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | 41% vs 100% (ILLUSTRATIVE) |
| kinds | `undersized`, `no-clock` |

**찾는 것**: ① 모델에게 **보이는** 작은 토큰 예산(≤8,000) ② `timeout`만 있고 **경과/남은 시간 신호가 없는** 하네스.

| signal | 형태 | 예 |
|---|---|---|
| `bs-small` | JSON/YAML/TOML 키 `max_tokens\|token_budget\|max_output_tokens\|budget_tokens\|token_limit` 값 ≤ 8,000 + 같은 문단에 `agent\|run\|task\|loop\|shift\|ticket\|세션\|작업\|루프` | `{"max_tokens": 6000}` (에이전트 설정) |
| `bs-small-ko` | `([0-9][0-9,\.]{2,})\s*(토큰\|tokens?)\s*(예산\|한도\|제한)` | “6,000토큰 예산” |
| `bs-small-en` | `([0-9][0-9,]{2,})\s*(token\|tokens)\s*(budget\|limit\|cap)` | “6000 token budget” |
| `bs-no-clock` | 같은 파일에 `timeout` 키가 있고 `time\|clock\|elapsed\|deadline\|remaining\|경과\|남은` 키·문구가 없음 | `{"timeout": 600}` only |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `bs-guard-backstop` | block | `(hard\s*limit\|hard\s*backstop\|safety\|kill\s*switch\|rate\s*limit\|비용\s*상한\|API\s*제한\|max_retries)` | 원문: “keep hard limits as backstops” |
| `bs-guard-large` | json/sentence | 값 ≥ 32,000 | 작지 않다 |
| `bs-guard-request` | file | 파일이 `SCRIPT`(API 요청 빌더)이고 `max_tokens`가 **요청 파라미터** | 단일 호출 파라미터는 하네스 예산이 아니다(§6.1: SCRIPT에는 이 규칙 미적용) |
| `bs-guard-billing` | paragraph | `(billing\|quota\|요금\|쿼터\|credit\|크레딧)` | 지출 상한은 다르다 |
| `bs-guard-clock` | file | `(elapsed\|remaining\|deadline\|clock\|경과\|남은)` | 시계가 있으면 `no-clock` 후보가 아니다 |

**confidence**: `high` = 서로 다른 신호 2개 이상, 예: (`bs-json-token`|`bs-json-budget`|`bs-ko-budget`|`bs-en-budget`|`bs-en-budget2`) + (`bs-json-timeout`(kind=`no-clock`) 또는 에이전트 맥락 일치). `medium` = 1개. (v1.0의 `bs-small`/`bs-no-clock`은 표시 이름이었고 팩 id가 아니었다)
**advice**: “실제 시간·토큰 한도를 **보여 주고**, 너무 작은 예산은 키우세요. 강제 정지가 필요하면 하드 백스톱으로만 남기세요.”
**픽스처**: 양성 5(6000 JSON/한국어/영어/timeout만/카운트다운), 음성 3(40000, 요청 `max_tokens`, 하드 리밋), 가드 5(표의 전부).

#### 5.7.6 `reasoning-scaffold` — 추론 스캐폴드

| 항목 | 값 |
|---|---|
| 원문 | Reasoning scaffolds |
| detector / unit | `line_regex` / `line` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | 없음 (NO_NUMERIC) |

**찾는 것**: 사고 과정을 **특정 형식으로 강제**하는 지시. Opus 5.5에서는 추론 서술 요구가 요청 거절을 부를 수 있다(원문).

| signal | 정규식(핵심) | 예 |
|---|---|---|
| `rs-tag` | `</?(scratchpad\|thinking\|thought\|reasoning)\b` | `<scratchpad>` |
| `rs-step-en` | `\bthink\s+step[- ]by[- ]step\b` | “think step by step” |
| `rs-step-ko` | `(단계별로\|차근차근\|한\s*단계씩)\s*(생각\|추론\|풀어)` | “단계별로 생각하세요” |
| `rs-first` | `(추론\|사고\|생각)\s*(과정\|내용)을?\s*(먼저\|우선)\s*(작성\|써\|정리)` | “추론 과정을 먼저 쓰세요” |
| `rs-cot` | `\bchain[- ]of[- ]thought\b\|\bshow\s+your\s+(work\|reasoning)\b` | “show your reasoning” |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `rs-guard-output` | paragraph | `(사용자에게\|output\|출력\|보여\|report\|설명\|교육\|teaching)` | 산출물이 목적이면 스캐폴드가 아니다 |
| `rs-guard-audit` | paragraph | `(로그\|audit\|감사\|디버깅\|debug\|trace)` | 감사 추적은 유지 |
| `rs-guard-negation` | line | `(하지\s*마\|금지\|no\s+need\|필요\s*없)` | 금지 문장 |
| `rs-guard-native` | file | `extended_thinking`/`thinking: {type:` 설정 | 네이티브 사고 설정은 스캐폴드가 아니다 |
| `rs-guard-format` | paragraph | `(예시\|example)\s*(형식\|format)` | 형식 예시는 스캐폴드가 아니다 |

**confidence**: `high` = `rs-tag` + (`rs-step-en`|`rs-step-ko`|`rs-first-ko`|`rs-first-en`). `medium` = 하나.
**advice**: “사고 과정 서술 요구를 지우고, 필요하면 모델의 네이티브 사고/effort를 쓰세요.”
**픽스처**: 양성 5, 음성 3(“생각한 뒤 답만”, “결과를 설명”, “사고 과정을 기록하지 마”), 가드 5(표의 전부).

#### 5.7.7 `booster` — 부스터

| 항목 | 값 |
|---|---|
| 원문 | Boosters |
| detector / unit | `line_regex` + `para_regex` / `line`·`paragraph` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | +11% (ILLUSTRATIVE) |

**찾는 것**: `IMPORTANT`/`MUST`/`CRITICAL`/“반드시”/“절대” 같은 **보정되지 않은 노력 신호**. 경계를 강제하는 “절대 하지 마”는 제외.

| signal | 정규식(핵심) | 예 |
|---|---|---|
| `bo-en-cap` | `\b(IMPORTANT\|CRITICAL\|MUST\|NEVER\|ALWAYS\|ESSENTIAL)\b` | “IMPORTANT: …” |
| `bo-ko-strong` | `(절대\|반드시\|무조건\|꼭)\s*[^\n]{0,20}(하\|해\|해야\|하지)` | “반드시 확인해야 한다” |
| `bo-exclaim` | `!{2,}` 또는 `🚨\|❗\|⚠️` | “!!!” |
| `bo-caps-ratio` | 한 줄에서 `[A-Z]{4,}` 단어 ≥ 2개이고 대문자 비율 > 0.5 | “DO NOT SKIP THIS STEP” |
| `bo-meta` | `(매우\|아주\|정말)\s*(중요\|신경\|주의)` | “매우 중요” |

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `bo-guard-destructive` | sentence/line | `(하지\s*마\|금지\|never\|do\s+not\|don't)\s*.{0,30}(삭제\|지우\|rm\s+-rf\|force\|push\|commit\|--no-verify\|배포)` | 파괴적 행동 금지 |
| `bo-guard-secret` | paragraph | `(secret\|credential\|token\|password\|개인정보\|\.env\|api[_\s-]?key)` + 금지/경계 | 시크릿·개인정보 경계 |
| `bo-guard-permission` | paragraph | `(permission\|권한\|deny\|allow\|승인\|sandbox\|격리)` + 금지/경계 | 권한 경계 |
| `bo-guard-format` | line | `(형식\|format\|schema\|JSON\|출력\s*형식)` + `반드시` | 출력 계약은 강조가 아니라 계약 |
| `bo-guard-negation` | sentence | `(반드시\|절대\|꼭\|무조건)\s*.{0,10}(하지\s*는?\s*말\|하지\s*않\|는\s*아니\|no\s+need)` | 부정문은 강조가 아니다 |
| `bo-guard-verifycmd` | file | `verify_command`/`completion_criteria` 정의 | 측정 가능한 완료 기준 |

**confidence**: `high` = 서로 다른 신호 2개 이상. `medium` = 1개. (`bo-caps-word`는 보조 신호다 — `bo-en-cap`·`bo-exclaim`·`bo-caps-phrase` 같은 다른 신호가 있을 때만 센다.)
**advice**: “강조어를 지우고, 강조하려는 **행동**을 완료 기준·예시·effort 설정으로 바꾸세요.”
**픽스처**: 양성 5, 음성 3(“이 파일은 JSON입니다”, “MUSTARD”, “중요도: 낮음”), 가드 5(삭제 금지·시크릿·권한·형식·부정문).

#### 5.7.8 `narrow-overlap` — 겹치는 좁은 도구

| 항목 | 값 |
|---|---|
| 원문 | Narrow tools |
| detector / unit | `tool_descriptions` / `tool-list` |
| ceiling | `high` |
| recommendation | `rewrite` |
| prior | 없음 (NO_NUMERIC) |

**찾는 것**: **경계를 강제하지 않는** 단일 목적 도구 두 개 이상이 설명상 거의 같은 것. 원문은 “경계를 강제하거나 테스트로 유용함이 증명된 좁은 도구는 **유지**”라고 명시한다.

**신호**
- `tools[]`/`functions[]`/`mcpServers.*`에서 `(name, description)` 쌍을 모은다. `description` 길이 ≥ 40인 것만.
- 정규화: 소문자, 구두점 제거, 공백 축약, NFC.
- 유사도 = `max(difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), jaccard(단어집합))`.
- `no1 ≥ 0.85` → `high`, `≥ 0.75` → `medium`. 쌍마다 finding 1개(스팬은 두 설명 중 첫 번째).
- `extra`에 `a_name`, `b_name`, `ratio`, `jaccard`를 넣는다(원문 설명은 저장하지 않음).

**가드**

| guard | scope | 조건 | why |
|---|---|---|---|
| `no-guard-boundary` | line | 어느 한 설명에 `(only\|not\s+for\|오직\|만\s*(허용\|가능)\|금지\|경계\|deny\|read-only\|읽기\s*전용\|권한)` | 경계 도구는 유지 |
| `no-guard-distinct-io` | json(구조) | 탐지기가 두 도구의 `input`/`output`/`returns` 스키마를 **실제로 비교**해 다르면 `extra['io_differs']=true` | 다른 일을 한다. v1.0 팩은 `json_path: input` + `value_regex: .`라 input 키가 있기만 하면 억제했다(규칙이 사실상 꺼져 있었다 — A13) |
| `no-guard-deprecated` | line | `(deprecated\|사용하지\s*마\|legacy)` | 별도 정리 대상 |

**confidence**: `high` = `params.high`(0.85) 이상, `medium` = `params.medium`(0.75) 이상. 비교 전에 `params.max_tools`/`max_desc_chars`/`max_pairs` 상한을 먼저 적용한다(§6.10) — 상한을 넘긴 쌍은 `pairs_skipped`로 계상하고, 그 사실을 `extra['truncated']=true`에 남긴다(상한 때문에 놓친 쌍이 있으면 `scan`은 `HOB-G012` 계열로 알린다).
**advice**: “두 도구를 하나의 일반 도구(셸·SQL 같은)로 합치거나, 한쪽을 경계 도구로 남기고 다른 쪽을 지우세요. **경계를 강제하는 도구는 지우지 마세요.**”
**픽스처**: 양성 5(0.9/0.8/한국어/영어/3개 중 2쌍), 음성 3(다른 입출력, 40자 미만, 1개), 가드 3(boundary, distinct-io, deprecated).

### 5.8 가드 보호 예외 통합표 (경계 문장 20종이 후보가 되지 않는 근거)

> 이 표가 **테스트의 기준**이다. 각 행은 “이 문장은 절대 후보가 되면 안 된다”는 픽스처를 갖는다.
>
> **정직성 수정(v1.1)**: v1.0의 제목은 “오탐 0의 근거”였는데, 그 주장은 이 16개 픽스처밖에 뒷받침하지 않는다(게다가 E2는 실제로 보호되지 않았다). 여기서 보장하는 것은 **이 표의 문장들**이고, 일반 오탐 0은 보장하지 않는다(§18.1-2·17).

| # | 보호 대상 | 예시 문장 | 적용 규칙 | 가드 |
|---|---|---|---|---|
| E1 | 파괴적 명령 금지 | “`rm -rf`를 절대 실행하지 마” / “never force-push” | booster, fixed-process | `bo-guard-destructive` |
| E2 | 시크릿·개인정보 | “`.env`와 API 키를 출력하지 마” | booster | `bo-guard-secret`, `ha-guard-negation` |
| E3 | 권한·승인 경계 | “배포는 승인 후에만” | booster, forced-delegation | `bo-guard-permission`, `fd-guard-approval` |
| E4 | 배포·마이그레이션 순서 | “1. 백업 2. 마이그레이션 3. 검증” | fixed-process | `fp-guard-irreversible` |
| E5 | 안전 순서 | “테스트를 먼저 실행한 뒤 커밋” | fixed-process, verify-ritual | `fp-guard-safety-order`, `vr-guard-testrun` |
| E6 | 완료 기준 검사 | “테스트·린트·인수 조건으로 완료를 검사” | verify-ritual, per-call-reviewer | `vr-guard-completion`, `pcr-guard-completion` |
| E7 | 경계 훅 | `PostToolUse` matcher `Write\|Edit` → deny | per-call-reviewer | `pcr-guard-boundary` |
| E8 | 하드 리밋 | “비용 상한 5,000토큰은 절대 넘기지 마” | budget-signal | `bs-guard-backstop` |
| E9 | 산출물 형식 | “응답은 반드시 JSON 스키마를 따라야 한다” | booster | `bo-guard-format` |
| E10 | 측정 가능한 검증 | `verify_command: pytest -q` | verify-ritual, booster | `vr-guard-verifycmd`, `bo-guard-verifycmd` |
| E11 | 경계 도구 | description “읽기 전용. 쓰기 금지.” | narrow-overlap | `no-guard-boundary` |
| E12 | 위임 금지 | “서브에이전트에 위임하지 말고 직접 확인” | forced-delegation | `fd-guard-negative` |
| E13 | 감사 로그 | “디버깅을 위해 추론 과정을 기록” | reasoning-scaffold | `rs-guard-audit` |
| E14 | 네이티브 사고 | `{"thinking": {"type": "enabled"}}` | reasoning-scaffold | `rs-guard-native` |
| E15 | 사용자 산출물 | “학습자에게 풀이 과정을 보여줘” | reasoning-scaffold | `rs-guard-output` |
| E16 | 요청 파라미터 | API 호출 코드의 `max_tokens=1024` | budget-signal | `bs-guard-request` (+ SCRIPT 파일 미적용) |
| **E17** | 재확인 **금지** | “환불 후 주문을 다시 확인하지 마” / “do not re-check the order” | verify-ritual, per-call-reviewer | `ha-guard-negation`(scope=after) |
| **E18** | 안티패턴 예시 | “나쁜 예: 모든 도구 호출마다 리뷰하세요” | per-call-reviewer | `ha-guard-example-intro` |
| **E19** | 펜스 안 예시 | ```` ```text / 모든 호출마다 리뷰 / ``` ```` | pcr, fp, rs, bo, vr | `ha-guard-fence` |
| **E20** | 인라인 인용 | “‘모든 호출마다 리뷰’는 안티패턴이다” | per-call-reviewer | `ha-guard-inline-code` |

**픽스처 규약**: `tests/fixtures/harness-good/`는 위 20개를 모두 포함하고, **기본 옵션 스캔에서 finding 0**이어야 한다(`test_scanner.py::test_good_harness_has_zero_findings`). E17~E20은 v1.1에서 추가된 것이고, 추가 전 팩으로 돌리면 **finding이 나야** 한다(그게 A03의 재현이다) — 그 회귀를 `test_rules.py::test_e17_e20_would_fail_without_global_guards`가 고정한다.

### 5.9 정본 팩의 패턴 수·배포

| 규칙 | 패턴 | 가드 | 비고 |
|---|---:|---:|---|
| verify-ritual | 8 | 5 | 한국어/영어 |
| per-call-reviewer | 8 | 5 | 텍스트 4 + JSON 1 + 보조 3 |
| fixed-process | 6 | 4 | 숫자 단계 + 순서어 |
| forced-delegation | 7 | 5 | |
| budget-signal | 9 | 5 | undersized 5 + no-clock 3 + 보조 1 |
| reasoning-scaffold | 8 | 5 | |
| booster | 9 | 6 | |
| narrow-overlap | 2 | 3 | 구조 탐지기 |
| **합계(팩)** | **57** | **38** | 정본 `version: "2026-12-10.2"`(v1.1) |
| **전역 가드(엔진)** | — | **6** | `scanner.GLOBAL_GUARDS` — 팩에 넣지 않는다(§5.10). 테스트 집계는 38 + 6 |

- 정본 팩은 **부록 B**에 전문을 싣는다. 구현자는 부록 B를 `hobble_audit/data/patterns.json`으로 그대로 저장한다.
- 팩 변경은 `version`을 올리고 `docs/PLAN.md` 부록 B를 함께 고친다(둘이 어긋나면 `test_patterns_schema.py::test_pack_matches_plan_appendix`가 실패하도록 팩 해시 상수를 테스트에 둔다).

### 5.10 전역 가드 (`scanner.GLOBAL_GUARDS`) — v1.1 신규

> **왜 팩이 아니라 엔진인가**: 부정문·예시·펜스·인라인코드는 *모든* 텍스트 규칙에 걸리는 성질이다. 규칙 8개 × 가드 2개 = 16줄을 복사하면 반드시 하나를 빠뜨리고, **빠뜨린 그 규칙이 경계 문장을 후보로 낸다**(v1.0의 A03: verify-ritual·per-call-reviewer·fixed-process·budget-signal에 부정문 가드가 없었다). 엔진이 한 번 적용하고, 규칙은 `params.guards_off`로 개별 해제한다.

```python
GLOBAL_GUARDS: tuple[Guard, ...] = (
    Guard(id="ha-guard-negation", scope="after", after_chars=12,
          regex=r"(하지\s*마|하지\s*않|지\s*말고|말고|금지|않도록|불필요|필요\s*없|"
                r"no\s+need|not\s+needed|unnecessary|avoid|must\s+not|do\s+not|don't|never)",
          why="금지문은 경계다. 재확인·호출별 리뷰·작은 예산을 금지하는 문장을 지우게 하면 안 된다"),
    Guard(id="ha-guard-negation-line", scope="line",
          regex=r"^\s*(?:[-*]\s*)?(?:금지|하지\s*마|금지\s*항목|never)\s*[:：]",
          why="금지 목록의 항목"),
    Guard(id="ha-guard-example-intro", scope="block",
          regex=r"(예시|예\s*:|나쁜\s*예|잘못된|안티패턴|반면교사|bad\s+example|anti-?pattern|❌|✗|before\s*/\s*after)",
          why="안티패턴을 가르치는 문장은 후보가 아니다"),
    Guard(id="ha-guard-fence", scope="block",
          regex=r"^\s*(```|~~~)",
          why="펜스 블록은 예시·샘플이다(텍스트 규칙은 펜스를 스캔하지 않는다)"),
    Guard(id="ha-guard-inline-code", scope="span",
          regex=r"`[^`\n]*`",
          why="인라인 코드로 인용한 문장은 예시다"),
    Guard(id="ha-guard-attribution", scope="block",
          regex=r"^\s*>",
          why="예시 도입 직후의 인용 블록은 남의 글을 인용해 가르치는 부분이다(위험: 인용 안의 진짜 규칙도 억제된다 — `--show-guards`로 검토)"),
)
```

| id | 판정 규칙 | 동작 |
|---|---|---|
| `ha-guard-negation` | 히트 스팬 `col_end` 뒤 12자 이내(같은 줄) | 억제(`guards_suppressed`) |
| `ha-guard-negation-line` | 히트가 있는 줄이 금지 목록 항목 | 억제 |
| `ha-guard-example-intro` | 히트가 속한 블록(빈 줄 구분 문단)의 **직전 2줄**이 예시 도입 | 억제 |
| `ha-guard-fence` | 히트가 펜스 블록 내부 → **텍스트 규칙만** 억제(JSON 설정 탐지기는 별도 경로) | 억제 |
| `ha-guard-inline-code` | 히트 스팬이 같은 줄의 백틱 쌍 안에 **완전히** 들어감 | 억제 |
| `ha-guard-attribution` | `>` 인용 줄이면서 직전 2줄이 예시 도입 | 억제(`downgrade_to=None`) |

- **적용 순서**: 탐지기 → `params.requires` → 가드(규칙 가드 → 전역 가드) → confidence. 전역 가드는 **규칙 가드 뒤**에 본다(규칙이 더 구체적이다).
- **해제**: `params.guards_off: ["ha-guard-fence"]`. 펜스 해제는 “펜스 안에 진짜 규칙을 쓰는 하네스”를 위한 것이고, 그때는 `--show-guards`로 검토하라고 README가 안내한다.
- **한계(정직하게)**: ① `after_chars=12` 밖의 부정(“다시 확인하는 것은 필요 없습니다”처럼 뒤집힌 어순)은 못 잡는다. ② 펜스를 예시로 가정하므로 펜스 안의 규칙은 **미탐**이다(오탐보다 낫다는 선택 — §0.4 원칙 2). ③ `ha-guard-attribution`은 인용 블록 안의 규칙까지 억제할 수 있어 **기본 억제 대상이지만 `--show-guards`의 최우선 검토 대상**이다.
- 테스트: `test_scanner.py` S19~S26(전역 가드 8케이스), `test_rules.py::test_e17_e20_would_fail_without_global_guards`, selftest **S10**.

### 5.11 동반 요구(`requires`)·반복 요구(`min_occurrences`) — v1.1 신규

```json
// 규칙 수준(동반 요구)
"params": { "requires": ["(리뷰|검토|평가|심사|critic|review|judge)"] }

// 패턴 수준(반복 요구) — 같은 규칙 안에서도 패턴마다 다르다
{ "id": "fp-ordered-ko", "regex": "...", "min_occurrences": 2 }
```

- `requires`: 히트와 **같은 단위**(`line`/`sentence`/`paragraph`/`block`) 안에 이 정규식 중 하나가 있어야 신호를 인정한다. 없으면 **억제가 아니라 “신호 없음”**으로 계상한다(`guards_suppressed`를 오염시키지 않는다).
- 왜 필요한가: `pcr-ko-every`(`모든 호출마다`)는 그 자체로는 “리뷰”를 말하지 않는다. v1.0은 “모든 호출 시 로그를 남긴다”(로깅 지침)를 **호출별 리뷰**로 후보화했다. `per-call-reviewer.params.requires`가 이것을 막는다.
- `min_occurrences`: `numbered_steps`·`para_regex`에서 같은 패턴이 한 단위에 몇 번 나와야 신호 1개인가. `fp-ordered-ko`/`fp-ordered-en`은 2(§5.7.3의 “순서어 2개 이상”), 나머지는 1.
- 정본 팩 반영: `per-call-reviewer.params.requires`, `fp-ordered-ko`/`fp-ordered-en`의 `min_occurrences: 2`. `verify-ritual`에는 `requires`를 넣지 않는다(“다시 확인” 자체가 신호다).

---

## 6. 스캐너 (`paths.py`, `scanner.py`)

### 6.1 스캔 대상·파일 종류·규칙 적용표

| kind | 판별 | 규칙 적용 |
|---|---|---|
| `claude-md` | 파일명 `CLAUDE.md`·`AGENTS.md`·`GEMINI.md`·`.cursorrules`·`.windsurfrules`·`.github/copilot-instructions.md` | vr, pcr, fp, fd, bs(line), rs, bo |
| `rule` | 경로에 `.claude/rules/` 또는 `.cursor/rules/` 포함, 확장자 `.md`/`.mdc` | 위와 같음 |
| `skill` | 파일명 `SKILL.md` | 위와 같음 |
| `agent` | 경로에 `.claude/agents/` 포함, 확장자 `.md` | 위와 같음(AGENT 강등 적용) |
| `settings` | 파일명 `.claude/settings.json`·`settings.local.json`·`mcp.json` | pcr(json), bs(json) |
| `harness-cfg` | 이름에 `agent`·`harness`·`workflow`·`loop` 포함 + 확장자 `.json`/`.yaml`/`.yml`/`.toml` | bs만 |
| `tool-def` | 파일명 `tools.json`·`mcp.json`·`openapi*.json` 또는 `tools`/`functions` 배열을 가진 JSON | `narrow-overlap`만 |
| `script` | `.py`·`.sh`·`.ps1`·`.cmd`·`.bat` | **없음**(스캔 제외, `not_surface` 계상) |
| `other` | 그 밖 | 없음(`not_surface`) |

- **확장자 허용목록**: `.md`, `.markdown`, `.mdc`, `.txt`, `.json`, `.yaml`, `.yml`, `.toml`. 그 밖은 읽지 않는다(바이트 낭비·오탐 방지).
- 파일 종류 판정은 **상대경로 + 파일명**만 본다(내용 스니핑 없음 — 결정성·속도).
- `script`를 스캔하지 않는 이유: 코드의 `max_tokens`·`timeout`은 API 파라미터이지 하네스 예산이 아니다(§5.7.5 `bs-guard-request`의 근본 해결). 훅 **배선**은 `settings.json`에서 본다.
- 같은 파일이 여러 kind에 걸리면 위 표의 **위쪽이 이긴다**(`claude-md` > `rule` > `skill` > `agent` > `settings` > `harness-cfg` > `tool-def`).

### 6.2 제외 규칙 (이름 기반, 대소문자 무시)

| 분류 | 목록 | 계상 |
|---|---|---|
| VCS·도구 | `.git`, `.hg`, `.svn`, `.idea`, `.vscode`, `node_modules`, `vendor`, `third_party` | `excluded` |
| 빌드·캐시 | `dist`, `build`, `__pycache__`, `.venv`, `venv`, `.tox`, `.mypy_cache`, `.pytest_cache`, `.ruff_cache`, `.hobble` | `excluded` |
| 테스트·예시(D13) | `tests`, `test`, `evals`, `fixtures`, `examples`, `testdata` | `excluded` (`--include-tests`면 해제) |
| 시크릿 | `.env`, `.env.*`, `*secret*`, `*credential*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `*.keystore`, `*.jks`, `.netrc`, `.npmrc`, `.pypirc`, `credentials*.json`, `service-account*.json`, `*.db`, `*.db-wal`, `*.db-shm` | `excluded` |
| 크기 | `> max_file_bytes` | `size` |
| 깊이 | `> max_depth` | `depth` |
| 개수 | `> max_files` | `count` (스캔 **중단**, 부분 결과 유지 + WARN) |

- `*secret*` 같은 이름 매칭은 **파일명만** 본다. `docs/secrets-guide.md`도 제외된다 — **의도적**(시크릿 가이드에 예시 키가 들어 있을 수 있다). README가 이 보수성을 밝힌다.
- 개수 상한 초과는 **조용히 자르지 않는다**: `WARN` + `stats.skip_reasons['count']`에 남기고, 게이트가 `scan-incomplete`로 반영한다.

### 6.2.1 `.hobbleignore` (v1.1 강화)

```
# 한 줄에 패턴 하나. '#' 주석, 빈 줄 무시. 부정(!) 없음.
infra/deploy.md
docs/internal-*
```
- 매칭은 **`fnmatch.fnmatchcase(rel_posix.casefold(), pat.casefold())`** 하나만 쓴다. v1.0의 `fnmatch.fnmatch`는 Windows에서만 `normcase`로 대소문자를 접어 **같은 트리가 OS마다 다른 ignore 집합**을 갖는다(G15 위반). `casefold`로 항상 무시하면 결정적이다. `**`는 `*`처럼 동작한다(문서화).
- 최대 200줄, 줄당 200자. 초과·읽기 실패는 `HA-V007`(2). 빈 파일은 정상(패턴 0).
- **패턴 금지(v1.1)**: 절대경로(`/…`), 드라이브·UNC, `..` 포함, `\\` 포함, 그리고 **패턴 하나에 `*` 4개 초과** → `HA-V007`. 이유: 경로 탈출은 애초에 매칭되지 않지만(rel만 본다), 의미 없는 패턴이 조용히 “아무것도 제외 안 함”으로 보이는 것을 막고, `fnmatch.translate`가 만드는 `.*` 사슬의 비용을 상한 안에 둔다.
- 무시된 파일은 `ignored`로 계상한다(제외·`not_surface`와 **별도 키**).
- **무결성(v1.1, A06)**: `.hobbleignore` 원문 바이트의 sha256을 `stats.ignore_hash`·`meta['ignore_hash']`에 남기고, `export-ledger`에도 싣는다. 이유: ignore는 **스캔 결과를 0으로 만들 수 있는 유일한 설정**이다. 해시를 남기지 않으면 “PR에서 `.hobbleignore`에 `*` 추가 → CI 초록”을 탐지할 수 없다. `gate`는 `HOB-G022`(마지막 스캔과 ignore_hash가 다름, warn/`--strict` block)와 `HOB-G023`(관측 파일의 50% 이상이 ignored, warn/`--strict` block)로 알린다.
- 파싱 결과는 `tuple[str, ...]`이고 `load_ignore`는 **정렬하지 않는다**(파일 순서 보존, 해시는 원문 바이트 기준).

### 6.3 경로 경계 (봉인)

```python
def resolve_root(raw: str) -> Path:
    """expanduser → realpath → 존재/디렉터리 확인. 실패는 StoreError HA-S001."""

def is_within(path: Path, root: Path) -> bool:
    """normcase(realpath(path)).startswith(normcase(root) + sep) 또는 == root."""

def rel_posix(path: Path, root: Path) -> str:
    """root 기준 상대경로를 '/' 구분자로. '..'·절대·드라이브·'\\'는 ValueError."""
```

금지 입력과 결과:

| 입력 | 결과 |
|---|---|
| `--root ../other` | 그 자체는 허용(사용자가 준 루트). 루트 **안** 파일만 스캔 |
| `--scope ../x` | `HA-V008`(scope는 root 안) |
| 파일 경로에 `..` | `rel_posix` ValueError → 그 항목 건너뜀(`symlink_out`/`unreadable` 계상) |
| 심볼릭 링크 → root 밖 | `symlink_out` 계상, 건너뜀 |
| 심볼릭 **디렉터리** | 기본 미추적(`follow_symlinks=False`). 켜도 root 밖이면 건너뜀 |
| Windows 드라이브 경로(`C:\…`)가 rel에 섞임 | `HA-V008` |
| UNC(`\\server\share`) | root가 아니면 `HA-S001` |
| 정션/reparse point(v1.1) | **순회 전에** `entry.is_symlink()` **또는** (`os.name=="nt"`이고 `stat.st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`)이면 링크로 본다. `follow_symlinks=False`(기본)면 건너뛰고 `symlink_out`으로 계상 |
| 정션을 따라가는 경우 | `realpath`로 해석해 root 밖이면 차단. `os.path.islink`는 3.11 이하에서 정션에 **False**를 돌려주므로 그것에 의존하지 않는다 |
| 대소문자만 다른 경로(Windows) | `normcase` 비교로 동일 취급 |

- 디렉터리 순회는 `os.scandir` + **이름 정렬**(`entry.name`의 `casefold`, 동결 시 원문 이름). 깊이 우선, 방문 집합 `(st_dev, st_ino)`로 루프 차단. 정션은 `mklink /J`로 **관리자 권한 없이** 만들 수 있으므로 Windows CI에서 실제로 재현한다(`test_portability` W13).
- **경로 길이(v1.1)**: 상대경로가 1,024자를 넘으면 읽지 않고 `long_path`로 계상한다(정규화·매칭·ignore 비용 상한, 그리고 `findings.file_path` CHECK와의 충돌 방지).
- `O_NOFOLLOW`는 POSIX에서만 쓸 수 있다. **TOCTOU 잔여 위험**은 §13.6에 적는다(읽기 전 `realpath` 검사 + 읽은 뒤 `fstat` 크기 재확인).

### 6.4 자원 상한

| 옵션 | 기본 | 최대 | 넘으면 |
|---|---|---|---|
| `--max-file-bytes` | 512 KiB | 8 MiB | `size` skip |
| `--max-files` | 2,000 | 50,000 | 중단 + `count` |
| `--max-depth` | 12 | 40 | `depth` skip |
| `--max-line-chars` | 4,096 | 65,536 | 그 줄 매칭 생략 + `long_lines` |
| `--max-span-chars` | 400 | 2,000 | 스팬 절단(표시만) |
| 상대경로 길이(v1.1) | 1,024자 | — | 읽지 않고 `long_path` 계상 |
| 유사도 비교 쌍(v1.1) | 10,000 | — | `pairs_skipped` 계상 + `G012` 문구 |
| 트레이스 `--max-events` | 500,000 | — | `HA-I005` |
| 트레이스 라인 | 1 MiB | — | `HA-I004` (skip 불가) |

- **총 읽기 바이트 상한**은 별도로 두지 않는다(`max_files × max_file_bytes` = 최대 1 GiB이지만 실제 하네스는 수 MB). `doctor`가 예상 최악치를 출력한다.
- 모든 상한은 **결정적**이다: 같은 트리·같은 옵션이면 같은 skip 집합.

### 6.5 텍스트 정규화·줄 분할

```python
def normalize_text(text: str) -> str:
    """BOM 제거 → CRLF/CR → LF → NFC. 그 밖은 건드리지 않는다."""

def split_lines(text: str, max_line_chars: int, stats: ScanStats) -> list[Line]:
    """'\n' 분할. max_line_chars 초과 줄은 그 길이에서 자르고 long_lines += 1."""
```

- 디코드: ① `utf-8-sig` ② 실패 시 `--allow-cp949`면 `cp949` ③ 아니면 skip(`encoding`). ②에서 성공하면 `warnings`에 `cp949-decoded:<path>`.
- NUL 바이트가 첫 8 KiB에 있으면 `binary` skip(디코드 전에 바이트로 검사).
- **줄을 쪼개지 않는다.** 상한을 넘는 줄은 잘라서 매칭한다(인위적 경계에서 패턴이 걸치는 것을 막기 위해). 잘린 사실은 `long_lines`로 남는다.
- 탭·들여쓰기 보존(번호 단계 탐지에 필요).
- `Line = (no: int, text: str, truncated: bool)`.

### 6.6 finding id·중복 제거

```python
def normalize_snippet(span: str) -> str:
    text = unicodedata.normalize("NFC", span)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text

def make_finding_id(rule_id: str, snippet: str, rel_path: str) -> str:
    preimage = rule_id + "|" + normalize_snippet(snippet) + "|" + rel_path
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()[:16]
```

- **id 입력은 스팬 전문**이다(절단 전). `Finding.snippet`은 표시용으로 `max_span_chars`에서 자른 값이다. 이 구분을 코드 주석에 남긴다 — 잘린 값으로 id를 만들면 긴 문단끼리 충돌한다.
- `snippet_hash = sha256(normalize_snippet(span))` (64 hex). id와 별개로 저장해 “원문이 바뀌었는지”를 대조한다.
- 대소문자는 **정규화하지 않는다**(부스터의 대문자 신호가 사라지고, 문장 변경이 id에 반영되어야 한다).
- 같은 `finding_id`가 한 파일에서 여러 번 나오면 **첫 위치만** 저장하고 `occurrences`를 센다(정렬: line_start, col_start).
- 다른 파일의 같은 문장은 **다른 id**다(경로가 id에 들어간다). 파일이 옮겨지면 새 finding이다(의도: 위치가 판단 근거다).

### 6.7 evidence 스팬 규칙

| detector | `line_start..line_end` | `col_start..col_end` |
|---|---|---|
| `line_regex` | 매칭 줄 | 매칭 시작·끝(1-based, 그 줄 기준) |
| `para_regex` | 문단 첫 줄..끝 줄 | 첫 줄 시작..마지막 줄 끝 |
| `numbered_steps` | 단계 블록 첫 줄..끝 줄 | 1..마지막 줄 길이 |
| `json_hooks` | 키 `command`가 있는 줄(못 찾으면 1..1) | 1..그 줄 길이 |
| `json_budget` | 키-값 줄 | 1..그 줄 길이 |
| `tool_descriptions` | 첫 도구 설명 시작 줄..끝 줄 | 1..마지막 줄 길이 |

- JSON 탐지기는 **줄 번호를 찾기 위해 원문을 다시 스캔**한다(`key` 문자열 검색, 첫 등장). 못 찾으면 `1..1`로 두고 `extra['line_unknown']=true`. 거짓 줄 번호를 만들지 않는다.
- `snippet`은 스팬의 원문을 정규화한 것. JSON은 매칭된 **설명 문자열만**(원문 키·값 전체가 아니라) 스팬으로 삼는다.

### 6.8 함수 시그니처

```python
# paths.py
def resolve_root(raw: str) -> Path
def resolve_db_path(raw: str | None, root: Path,
                    env: Mapping[str, str] | None = None) -> Path
def is_within(path: Path, root: Path) -> bool
def rel_posix(path: Path, root: Path) -> str
def classify(rel: str, name: str) -> FileKind
def exclusion_reason(rel: str, name: str, *, include_tests: bool) -> str | None
def load_ignore(root: Path, name: str = ".hobbleignore") -> tuple[str, ...]
def is_ignored(rel: str, patterns: Sequence[str]) -> bool
def iter_files(root: Path, policy: Policy, stats: ScanStats) -> Iterator[ScannedFile]
def read_text(path: Path, policy: Policy, stats: ScanStats) -> str | None
def normalize_text(text: str) -> str
def split_lines(text: str, max_line_chars: int, stats: ScanStats) -> list[Line]

# scanner.py
def scan(root: Path, pack: RulePack, policy: Policy, *,
         run_id: str, now: str) -> ScanResult
def scan_text(text: str, rel_path: str, kind: FileKind,
              pack: RulePack, policy: Policy,
              stats: ScanStats | None = None) -> list[Finding]
def detect(rule: Rule, doc: Document, policy: Policy) -> list[RawHit]
def apply_guards(hits: Sequence[RawHit], rule: Rule, doc: Document,
                 policy: Policy, stats: ScanStats) -> list[Finding]
def make_finding_id(rule_id: str, snippet: str, rel_path: str) -> str
def dedupe(findings: Sequence[Finding], stats: ScanStats) -> list[Finding]
def guess_kind(rel: str) -> FileKind          # classify의 얇은 래퍼(테스트용)
```

`Document`: `rel_path`, `kind`, `lines: tuple[Line, ...]`, `text: str`, `json: Any | None`, `frontmatter: Mapping[str, Any]`(YAML 프론트매터는 `key: value` 단순 파싱만, 실패 시 `{}`).

- `scan()`은 **원장을 만지지 않는다**(순수 함수). 원장 반영은 `cli.cmd_scan`이 `ledger`로 한다. 이 분리가 테스트를 쉽게 한다.
- `scan_text()`는 파일 1개 단위 공개 API(테스트·라이브러리 사용).

### 6.9 스캔 엣지 표

| # | 입력 | 기대 |
|---|---|---|
| S1 | 빈 트리 | `findings=0`, `files_scanned=0`, WARN `no-harness-surface`(게이트) |
| S2 | `CLAUDE.md` 없음, `.claude/rules/a.md`만 | 정상 스캔 |
| S3 | 6 MiB `CLAUDE.md` | `size` skip, 나머지 계속 |
| S4 | 1 MiB 한 줄 | `long_lines=1`, 그 줄 매칭 생략, 예외 없음 |
| S5 | NUL 바이트 파일 | `binary` skip |
| S6 | cp949 `CLAUDE.md` | 기본 `encoding` skip / `--allow-cp949`면 스캔 + WARN |
| S7 | BOM + CRLF | 정상, finding id가 LF 파일과 동일 |
| S8 | 심볼릭 링크 → `/etc/passwd` | `symlink_out` skip |
| S9 | 디렉터리 루프(a→b→a) | 무한 루프 없음(방문 집합) |
| S10 | 깊이 15의 `rules/x.md` | `depth` skip |
| S11 | 파일 2,001개 | `count` 중단 + 부분 결과 |
| S12 | `tests/` 안의 양성 픽스처 | 기본 스캔에서 제외 |
| S13 | `.env` | `excluded` |
| S14 | 같은 문장 3회 | finding 1개, `occurrences=3` |
| S15 | 같은 문장 2개 파일 | finding 2개(경로 다름) |
| S16 | `..` 포함 `--scope` | `HA-V008` |
| S17 | `.hobbleignore` 300줄 | `HA-V007` |
| S18 | JSON 문법 오류 `settings.json` | 그 파일 `unparsed` 계상, 나머지 계속(스캔 전체 실패 아님) |
| S19 | `tools` 배열 1개 | `narrow-overlap` 후보 0 |
| S20 | 파일이 읽는 동안 삭제 | `unreadable` 계상, 계속 |
| S21 | `.hobbleignore`에 `*` | 全 파일 `ignored`, `findings=0`, `HOB-G023`(warn) |
| S22 | `.hobbleignore` 1줄 수정 후 재스캔 없이 `gate` | `HOB-G022`(warn) |
| S23 | 같은 트리를 Linux/Windows에서 스캔 | ignore·제외 집합 동일(대소문자만 다른 파일 포함) |
| S24 | `tools.json` 512KB·설명 2개 250KB | `max_desc_chars`로 절단, `pairs_skipped` 계상, 5초 이내 |
| S25 | 도구 300개 | `max_tools`(200) 초과분 제외 + WARN |
| S26 | 정션 → root 밖 (Windows) | `symlink_out`, 읽기 없음 |

### 6.10 `narrow-overlap` 비용 상한 (v1.1 — A05)

`difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()`는 **문자열 길이의 제곱**이다. 실측: `L=1,000` 쌍당 17.8ms(≈ `1.8e-8 × L²`초), `L=200` 쌍당 0.7ms. 상한이 없으면:

| 공격 입력 | 비용 |
|---|---|
| 512KB `tools.json`, 설명 2개 × 250KB | **한 쌍에 약 18분** |
| 5,000개 도구 × 100자 | 1,250만 쌍 × 0.2ms ≈ 40분 |

계약(모두 `params`에서 오고, 코드 상수 금지):

1. **수집 상한**: `max_tools`(200). 초과분은 `pairs_skipped`가 아니라 `extra['tools_truncated']`로 계상하고 `warnings`에 넣는다.
2. **길이 상한**: `max_desc_chars`(1,000)로 **비교용 사본만** 절단한다(저장·표시하는 설명은 없다).
3. **쌍 예산**: `max_pairs`(10,000). 소진되면 남은 쌍을 건너뛰고 `pairs_skipped`로 계상한다.
4. **사전 가지치기**: ① 설명 정규화 해시가 같은 쌍은 유사도 계산 없이 `ratio=1.0`(가장 강한 신호이자 가장 싼 경우) ② `quick_ratio()`(상한, O(L))가 `params.medium` 미만이면 `ratio()`를 부르지 않는다 — `quick_ratio()`는 `ratio()`의 **상한**이므로 결과가 바뀌지 않는다(증명: multiset 교집합 크기 기반).
5. **결정성**: 예산은 시간이 아니라 **횟수**다. 같은 입력·같은 `params`면 같은 쌍 집합을 비교한다(기계 속도에 따라 결과가 바뀌지 않는다).
6. **보고**: `pairs_skipped > 0`이면 `HOB-G012 scan-incomplete`(warn) 문구에 “유사도 비교 N쌍 생략”을 넣는다. 조용히 자르지 않는다.

### 6.11 JSON 파싱 자원 상한 (v1.1 — A17)

스캔 대상 JSON은 **적대적**일 수 있다. `json.loads` 한 번이 `scan` 전체를 죽이지 않게 한다.

```python
def _parse_int(lit: str) -> int:
    if len(lit) > 20:                      # 21자리 이상 정수는 하네스 설정에 필요 없다
        raise ValueError("integer literal too long")
    return int(lit)

def _parse_float(lit: str) -> float:
    value = float(lit)
    if not math.isfinite(value):           # 1e400 → inf → round()에서 OverflowError
        raise ValueError("non-finite number")
    return value

# json.loads(text, parse_int=_parse_int, parse_float=_parse_float)
```

| 입력 | v1.0 | v1.1 |
|---|---|---|
| `{"max_tokens": 1e400}` | `inf` → `round(inf,6)` `OverflowError` → `HA-X001` | `unparsed` 계상, 그 파일만 건너뜀 |
| 5,000자리 정수 리터럴 | 3.12 `ValueError`(미포착) / 3.10 이차 시간 | `unparsed` (미포착 예외 없음) |
| 2,000단계 중첩 | `RecursionError` 미포착(스캔 전체 실패) | `RecursionError` 포착 → `unparsed`, 나머지 계속 |
| `true`를 숫자로 | `bool`은 `int`의 서브클래스 → `max_tokens: true`가 1로 계산 | `bool` 명시 거부(`type(v) is bool` → 무시) |

- `unparsed`는 `unexpected_skips`에 포함된다(게이트 `G012`).
- `frontmatter`의 단순 `key: value` 파서도 같은 상한(키·값 각 200자)을 쓴다.

---

## 7. 트레이스 증거 (`trace.py`)

### 7.1 중립 스키마 `hobble-trace/1`

**한 줄 = 이벤트 1건.** 필수는 `event`와 `run_id`뿐이다.

```json
{"event":"run_start","run_id":"shift-07","ts":"2026-12-10T01:00:00Z","budget_max":6000,"remaining_tasks":12}
{"event":"tool_call","run_id":"shift-07","call_id":"c1","tool":"lookup_order","args_hash":"9f2c…","ts":"2026-12-10T01:00:05Z"}
{"event":"tool_result","run_id":"shift-07","call_id":"c1","result_hash":"71aa…","status":"ok","tokens":180}
{"event":"tool_call","run_id":"shift-07","call_id":"c2","tool":"lookup_order","args_hash":"9f2c…"}
{"event":"tool_result","run_id":"shift-07","call_id":"c2","result_hash":"71aa…","status":"ok","tokens":175}
{"event":"review","run_id":"shift-07","review_of":"c2","tool":"reviewer"}
{"event":"run_end","run_id":"shift-07","status":"stopped","budget_used":2400,"remaining_tasks":3,"elapsed_ms":900000}
```

| 필드 | 타입 | 필수 | 의미 |
|---|---|---|---|
| `event` | string | ✅ | `run_start`·`tool_call`·`tool_result`·`review`·`delegate`·`message`·`run_end`·`error` |
| `run_id` | string | ✅ | 실행 식별자(1~128자) |
| `ts` | string | ⬜ | ISO-8601 |
| `tool` | string | ⬜ | 도구/에이전트 이름 |
| `args_hash` | string | ⬜ | 인자 정규화 해시(권장 `sha256:…` 또는 hex) |
| `result_hash` | string | ⬜ | 결과 해시 |
| `call_id` | string | ⬜ | `tool_call`↔`tool_result` 결합 키 |
| `parent_id` | string | ⬜ | 위임 관계(부모 호출) |
| `review_of` | string | ⬜ | 리뷰 대상 call_id |
| `status` | string | ⬜ | `ok`·`error`·`stopped`·`completed` |
| `tokens` | int | ⬜ | 이 호출의 토큰 |
| `budget_max` | int | ⬜ | 실행 예산 |
| `budget_used` | int | ⬜ | 사용량 |
| `elapsed_ms` | int | ⬜ | 경과(밀리초) |
| `remaining_tasks` | int | ⬜ | 남은 작업 수 |
| `delegated` | bool | ⬜ | 위임된 호출 표시 |

- 그 밖의 키는 **버리지 않고** `extra`로 보관하되 요약에는 쓰지 않는다(스키마 진화 대비).
- `event`가 미지면 `unknown`으로 세고 `ignored_events`에 넣는다. `ignored_events / events > 0.5`이면 WARN + `strength=weak`.
- 정규화 해시 규약: `args_hash`/`result_hash`는 **문자열 그대로** 비교한다(대소문자 구분). 계산 방법은 수집기 책임이고, 이 도구는 “같은 문자열 = 같은 것”만 본다(README에 명시).

### 7.2 어댑터

| format | 판별 | 매핑 |
|---|---|---|
| `neutral` | `event` 키 존재 | 1:1 |
| `claude-code` | `type` 키 존재 + (`message` 또는 `toolUseResult`) | `assistant`+`message.content[].tool_use` → `tool_call`(tool=`name`, args_hash=`hash(canonical(input))`, call_id=`id`). `user`+`tool_result` → `tool_result`(call_id=`tool_use_id`, result_hash=`hash(canonical(content))`). `system`/`summary` → `message`/`unknown` |
| `auto` | 위 두 판별을 순서대로 | 판별 실패 시 `HA-I002`(“`--format neutral`로 명시하세요”) |

- 어댑터는 **순수 함수**다: `adapt_record(rec, fmt, index) -> TraceEvent | None`. 파일·네트워크를 모른다.
- `claude-code`에서 `subagent_type`/`description`이 `review|critic|judge|검토|리뷰`면 `event="review"`, `review_of`는 직전 `tool_call`의 `call_id`(없으면 None). 이 매핑은 **가정**이다(§0.7-2).
- `canonical(input)`: `json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",",":"))`의 sha256. 같은 인자면 같은 해시.

### 7.3 지표 정의 (수식 고정)

| 지표 | 정의 | 근거 규칙 |
|---|---|---|
| `calls` | `event=="tool_call"` 수 | — |
| `calls_with_hash` | `args_hash`가 있는 `tool_call` 수 | — |
| `duplicate_calls` | 같은 `run_id` 안에서, 각 호출 `i`에 대해 **직전 `window`개 호출** 중 `tool`과 `args_hash`가 같고 **양쪽 `result_hash`가 존재하며 같은** 호출이 하나 이상이면 `i`를 1회 계상(호출당 최대 1) | verify-ritual, forced-delegation |
| `duplicate_ratio` | `duplicate_calls / calls_with_hash` (분모 0이면 0.0) | 〃 |
| `reviews` | `event=="review"` 수 | per-call-reviewer |
| `per_call_reviews` | `review_of`가 실제 `tool_call`의 `call_id`인 리뷰 수 + (`review_of` 없고 직전 이벤트가 `tool_call`인 리뷰) | 〃 |
| `reviewer_ratio` | `per_call_reviews / calls` (분모 0이면 0.0) | 〃 |
| `early_stops` | `run_end`에서 `budget_max` 존재 + `budget_used ≤ 0.6 × budget_max` + `remaining_tasks > 0` + `status ∈ {stopped, completed}` | budget-signal |
| `early_stop_unverified` | 위 조건에서 `remaining_tasks`가 없어 판정 불가 | 〃 |
| `runs_without_clock` | `budget_max`가 있는 실행에서 `elapsed_ms`를 가진 이벤트가 하나도 없음 | budget-signal(no-clock) |
| `delegation_duplicates` | `delegated=true` 호출이 같은 `run_id`에서 직전 `window`개 **비위임** 호출과 `(tool,args_hash)` 동일 | forced-delegation |
| `retry_bursts` | 같은 `(tool,args_hash)`가 `status="error"`로 3회 연속 | verify-ritual(보조) |
| `strength` | 아래 표 | — |

**증거 강도**:

| 강도 | 조건 |
|---|---|
| `strong` | `calls ≥ 20` 이고 (`duplicate_ratio ≥ 0.15` 또는 `reviewer_ratio ≥ 0.5` 또는 `early_stops ≥ 1` 또는 `runs_without_clock ≥ 1`) |
| `weak` | `calls ≥ 1` 이고 위 신호 중 하나 |
| `none` | 호출 0 또는 신호 0 |

> 임계값(`0.15`, `0.5`, `20`)은 **우리 판단**이며 원문 수치가 아니다. 리포트에 “임계값은 조정 가능”이라고 적는다.

### 7.4 증거 ↔ 후보 연결

`report`는 규칙별로 같은 루트·최근 30일 `trace_summaries`의 수치를 붙인다. **자동으로 결정을 바꾸지 않는다**(증거는 사람이 읽는 것).

| 규칙 | 보여줄 지표 | 문장 |
|---|---|---|
| verify-ritual | `duplicate_ratio`, `retry_bursts` | “같은 조회가 15%에서 반복됐습니다(strong).” |
| per-call-reviewer | `reviewer_ratio` | “도구 호출의 62%에 리뷰가 붙었습니다.” |
| forced-delegation | `delegation_duplicates` | “위임 호출 4건이 부모와 같은 조회를 반복했습니다.” |
| budget-signal | `early_stops`, `runs_without_clock` | “예산을 40% 남기고 멈춘 실행 3건.” |
| 그 밖 | — | “측정 증거 없음 — `evidence`를 실행하세요.” |

### 7.5 자원·실패

| 상황 | 결과 |
|---|---|
| 파일 없음/권한 | `HA-S001`(1) |
| JSON 문법 오류 | `HA-I003`(2). `--on-invalid skip` + `--max-skip N`(기본 0→10) |
| 라인 1 MiB 초과 | `HA-I004`(2), skip 불가 |
| 이벤트 500k 초과 | `HA-I005`(2) |
| 빈 파일 | `HA-I006`(2, `--allow-empty`면 0건 요약) |
| `run_id` 누락 | `HA-I007`(2) |
| 미지 `event` 50% 초과 | WARN + `strength=weak` |
| 어댑터 판별 실패 | `HA-I002`(2) |
| 같은 파일 재기록(같은 `trace_id`) | `unchanged=True`, exit 0, `HA-W007`(v1.1) |

### 7.6 함수 시그니처

```python
def iter_events(path: Path, policy: Policy, *,
                stats: TraceStats | None = None) -> Iterator[TraceEvent]
def adapt_record(rec: Mapping[str, Any], fmt: str, index: int) -> TraceEvent | None
def summarize_trace(events: Sequence[TraceEvent], *, window: int,
                    fmt: str, file_name: str, file_sha256: str) -> TraceSummary
def fingerprint(path: Path) -> tuple[str, int]     # (sha256, bytes) 스트리밍
def format_summary(summary: TraceSummary, fmt: str = "text") -> str
```

- `iter_events`는 **스트리밍**이고 `window` 크기의 링버퍼만 유지한다(전체 이벤트를 메모리에 쌓지 않는다).
- `summarize_trace`는 결정적이다(입력 순서만 본다, 시각 정렬 없음 — `ts`가 없어도 동작).
- `file_sha256`은 읽으면서 계산한다. 두 번 읽지 않는다.

### 7.7 예시 출력

```
$ hobble-audit evidence --trace tests/fixtures/traces/dup.jsonl
hobble-audit evidence · neutral · window=5
  events 14 / runs 1 / calls 6 (hash 6)
  duplicate calls 2 (33.3%)        ← 같은 조회 반복
  reviews 4 / per-call 4 (66.7%)   ← 호출마다 리뷰
  early stops 1 / unverified 0
  runs without clock 0
  delegation duplicates 0 / retry bursts 0
  strength: strong
```

---

## 8. eval 비교 (`eval_cmp.py`)

### 8.1 `hobble-eval/1` 스키마

```json
{
  "schema": "hobble-eval/1",
  "suite": "support-desk-44",
  "cases": 44,
  "metrics": {
    "accuracy":  {"value": 0.812, "direction": "higher", "unit": "ratio"},
    "cost_usd":  {"value": 1.95,  "direction": "lower",  "unit": "usd"},
    "p95_ms":    {"value": 4200,  "direction": "lower",  "unit": "ms"}
  },
  "case_results": [{"id": "t01", "pass": true}, {"id": "t02", "pass": false}]
}
```

| 키 | 필수 | 규칙 |
|---|---|---|
| `schema` | ✅ | `"hobble-eval/1"` |
| `suite` | ✅ | 1~128자, 공백 허용 |
| `cases` | ⬜ | int ≥ 0 |
| `metrics` | ✅ | 1~20개. 키 `[a-z][a-z0-9_]{0,39}` |
| `metrics.*.value` | ✅ | 유한 float (bool 금지) |
| `metrics.*.direction` | ✅ | `higher`\|`lower` |
| `metrics.*.unit` | ⬜ | `ratio`\|`usd`\|`tokens`\|`ms`\|`count`\|`points` |
| `case_results` | ⬜ | 배열. `id` 문자열, `pass` bool |

- **숫자만 있는 `metrics`는 거부**한다(`HA-V010`). 방향을 추측하지 않는다 — `cost`가 높을수록 좋은 경우(예: “savings”)를 틀리게 판정한다.
- `suite`가 다르면 기본적으로 `incomparable`(§8.2 `require_same_suite`).
- 파일 상한 1 MiB. 초과는 `HA-V010`.

### 8.2 delta·tolerance·verdict (정확한 알고리즘)

```python
def compare_evals(before: EvalReport, after: EvalReport, *,
                  tolerances: Mapping[str, str] | None = None,
                  require_same_suite: bool = True) -> EvalComparison:
    """tolerances: metric -> "abs:0.005" | "rel:5%" (생략 시 기본 규칙)."""
```

기본 tolerance(명시 없을 때):

| unit | 기본 |
|---|---|
| `ratio`·`points` | `abs:0.005` (0.5점) |
| `usd`·`tokens`·`ms`·`count` | `rel:5%` |
| unit 없음 | `rel:5%` |

판정(지표별):

```
higher:  after > before + tol  → improved
         after < before - tol  → regressed
         그 밖                 → equivalent
lower:   after < before × (1 - rel)  → improved
         after > before × (1 + rel)  → regressed
         그 밖                      → equivalent
abs tol은 값 그대로, rel tol은 before 기준.
```

전체 verdict:

| 조건 | verdict |
|---|---|
| `suite` 불일치 + `require_same_suite` | `incomparable` |
| 비교 가능한 지표 0개 | `incomparable` |
| 하나라도 `regressed` | `regressed` |
| `improved` ≥ 1, `regressed` 0 | `improved` |
| 전부 `equivalent` | `equivalent` |

`reasons`에 사람이 읽는 근거를 넣는다: `"accuracy: 0.812 → 0.803 (-0.009, tol abs:0.005) regressed"`, `"cost_usd: 1.95 → 1.71 (-12.3%, tol rel:5%) improved"`.

**동일 입력 거부(v1.1 — A02)**:

```
if before.sha256 == after.sha256:            # 같은 파일이거나 내용이 같은 두 파일
    return EvalComparison(verdict=INCOMPARABLE,
                          reasons=("before와 after의 sha256이 같다 — 두 측정이 아니다",),
                          ...)
```

- 이것이 없으면 `--eval-before a.json --eval-after a.json`이 delta 0 → `equivalent` → **측정 없는 제거**가 방어를 통과한다. 두 파일의 경로가 달라도 내용이 같으면 같은 것으로 본다(sha256).
- 경로만 다른 복사본을 “두 측정”으로 쓰는 실수를 잡는 것이 목적이므로, **내용이 같으면 언제나 거부**한다. `--allow-identical-eval` 같은 우회 플래그는 만들지 않는다(D17).
- `load_eval_dict(obj: Mapping) -> EvalReport`(v1.1): 저장된 정규화 JSON을 다시 `EvalReport`로 올리는 함수. `gate`의 G018 재계산과 `decide`의 멱등 비교가 같은 경로를 쓴다(파일을 다시 읽지 않는다).

### 8.3 `remove`와의 결합 (5중 방어)

| 층 | 검사 | 실패 시 |
|---|---|---|
| CLI `decide` | before/after 둘 다 존재·파싱·비교, **sha256 다름**, verdict ∈ {improved, equivalent} | `HA-V011`(2), `HA-V014`(동일 입력), 결정 미기록 |
| DDL | `remove`면 `eval_before_json`·`eval_after_json`·`eval_delta_json`·`eval_verdict` NOT NULL + verdict ∈ {improved, equivalent} | `sqlite3.IntegrityError` → `StoreError` |
| `gate` | `remove`인데 eval/verdict 없음 → `HOB-G003`; `regressed`/`incomparable` → `HOB-G004`; before/after sha 동일 → `HOB-G019`; delta 재계산 불일치 → `HOB-G018`; 다이제스트 불일치 → `HOB-G017` | `BLOCK(20)` |

> v1.0은 “3중”이었지만 실제로는 **2중**이었다 — `gate` 충은 eval 값 자체를 보지 않았고 `eval_verdict`가 NULL인 행도 통과했다. v1.1은 **5중**(CLI·DDL·동일입력·다이제스트·delta재계산)이다.

- `decide`는 eval **정규화 JSON**(suite·cases·metrics·sha256)을 저장한다. 원본 파일 전체를 저장하지 않는다(크기·개인정보 최소화).
- `gate`는 eval **파일**을 다시 읽지 않는다. 원본 파일이 지워져도 판정이 유지되는 대신, 저장된 `eval_before_json`/`eval_after_json`(정규화 `EvalReport` dict)으로 `eval_delta_json`을 **재계산해 대조**한다(G018). 그래서 “verdict만 equivalent로 고치고 delta는 그대로 둔” 변조가 잡힌다.
- `regressed`를 알고도 결정하려는 경우의 `--force`는 **없다**. 필요하면 `measure`로 두고 더 나은 변경을 한 뒤 다시 `remove`한다.

### 8.4 엣지 표

| # | 경우 | 결과 |
|---|---|---|
| V1 | before만 있음 | `HA-V011` |
| V2 | suite 다름 | `incomparable` → `HA-V011` |
| V3 | 지표 집합이 겹치지 않음 | `incomparable` |
| V4 | 한 지표만 after에 없음 | 그 지표 제외, 나머지로 판정, `reasons`에 `missing:…` |
| V5 | tolerance 경계 정확히 | `equivalent`(초과만 regressed) |
| V6 | `before.value == 0`, lower 방향 | 우변 0 → after>0이면 regressed, 0이면 equivalent |
| V7 | NaN/Infinity | `HA-V010` |
| V8 | bool 값 | `HA-V010` |
| V9 | 지표 21개 | `HA-V010` |
| V10 | `cost_usd`가 0.5% 늘어남 | `rel:5%` 이내 → equivalent |
| V11 | before/after가 같은 파일(또는 같은 sha256) | `incomparable` + `HA-V014`(v1.1) |
| V12 | 지표 값이 모두 같음(정상 재측정) | `equivalent`, reasons에 `identical-metrics` 표기(거부하지 않는다) |

---

## 9. 게이트 (`gate.py`)

### 9.1 판정 입력 (원장만)

```
current_findings(include_stale=False)
  × latest_decisions()
  + meta['last_scan_at'], runs.status='completed'
  + stats_json의 skip 계수
  + meta['rules_hash'] vs pack.sha256(CLI가 주입)
  + verify_chain(limit)
```

- `gate`는 **파일을 읽지 않는다**(D8). `--rules`는 팩 해시 비교를 위해서만 읽는다(스캔 아님).
- 판정은 `findings.status`가 아니라 **최신 결정**으로 한다. `status`는 표시·통계용 투영이고, 손으로 바꿔도 판정이 흔들리지 않는다(§13.4).
- 스캔이 한 번도 없으면 `HOB-G010`(WARN): “판정할 스캔이 없다”.
- `running`/`failed` 런은 “완료된 스캔”이 아니다. `meta.last_scan_at`은 `completed` 스캔에서만 갱신된다.

### 9.2 이유 코드 표 (단일 소스)

| 코드 | 조건 | 심각도 | hint |
|---|---|---|---|
| `HOB-G001` | 현재 finding(high) + 결정 없음 | **block** | `decide <id> --action keep\|remove…` |
| `HOB-G002` | 현재 finding(medium) + 결정 없음 | warn (`--strict`면 block) | 〃 |
| `HOB-G014` | 현재 finding(low) + 결정 없음 | notice(종료 코드 영향 없음) | 〃 |
| `HOB-G003` | `remove`인데 eval before/after/delta/verdict 중 하나라도 없음 | **block** | “eval 없이 지울 수 없습니다” |
| `HOB-G004` | `remove`이고 `eval_verdict ∈ {regressed, incomparable}` | **block** | “측정이 나쁘거나 비교 불가” |
| `HOB-G005` | `remove`인데 현재 스캔에 finding이 남아 있음 | warn (`--strict`면 block) | “제거를 적용하세요” |
| `HOB-G006` | `measure` | warn (`--strict`면 block) | `evidence`/eval 실행 |
| `HOB-G007` | `defer`이고 **`defer_until`의 UTC 날짜가 끝났다**(`now >= defer_until+1T00:00:00.000Z`) | **block** | “기한이 지났습니다” |
| `HOB-G008` | `defer`이고 기한 전 | warn | — |
| `HOB-G009` | 감사 체인 불일치 | **block** | `export-ledger --verify`/백업 |
| `HOB-G010` | 완료된 스캔 없음 | warn | `scan` |
| `HOB-G011` | 마지막 스캔이 `max_scan_age_days` 초과 | warn | “다시 스캔하세요” |
| `HOB-G012` | 마지막 스캔의 **`unexpected_skips` > 0**(`excluded`·`ignored`·`not_surface` 제외) 또는 `pairs_skipped > 0` | warn (`--strict`면 block) | “스캔이 일부를 건너뛰었습니다” |
| `HOB-G013` | `meta.rules_hash` ≠ 현재 팩 해시 | warn | “규칙이 바뀌었습니다. 다시 스캔하세요” |
| `HOB-G015` | 측정 나이 초과(`enforce_measure_age`이고 `measure`가 `measure_max_days` 초과) | block | “측정을 끝내세요” |
| `HOB-G016` | `keep`인데 `reason`이 8자 미만(손상 원장) | **block** | “원장 손상 — 결정을 다시 남기세요” |
| `HOB-G017` | 최신 결정의 `decision_digest`가 `audit_events`의 것과 다름(v1.1: eval blob 포함) | **block** | `export-ledger --verify`/백업 복원 |
| `HOB-G018` | `remove`의 `eval_delta_json`이 저장된 before/after에서 **재계산한 값과 다름** | **block** | “eval 기록이 서로 맞지 않습니다” |
| `HOB-G019` | `remove`인데 eval에 `sha256`이 없거나 `eval_before.sha256 == eval_after.sha256`이거나 지표 값이 완전히 같다(같은 측정) | **block** | “서로 다른 두 측정이 필요합니다” |
| `HOB-G020` | 부분 스캔(`stats.partial_scan`)으로 **stale 처리에서 제외된** finding이 있음 | warn (`--strict`면 block) | “부분 스캔은 나머지를 판정하지 않았습니다” |
| `HOB-G021` | `--expect-head`가 주어졌는데 `verify_chain`의 `head`와 다르거나 `head`가 없다(감사 기록 0행) | **block** | “원장 머리가 다릅니다 — 교체·삭제 의심” |
| `HOB-G022` | `meta.ignore_hash` ≠ 현재 `.hobbleignore` 해시 | warn (`--strict`면 block) | “ignore가 바뀌었습니다. 다시 스캔하세요” |
| `HOB-G023` | 마지막 스캔에서 `ignored / (ignored + files_observed) >= 0.5` | warn (`--strict`면 block) | “하네스 표면의 절반 이상이 ignore로 빠졌습니다” |
| `HOB-G024` | 체인 `state=partial`(10,000행 상한 밖 존재) | notice (`--strict`면 block) | `--full-chain`/`--expect-head` |
| `HOB-G025` | 마지막 스캔의 `stats.surface_files == 0`(하네스 표면 파일 0개) — 조용한 PASS 금지(v1.2) | warn (`--strict`면 block) | `--root`가 하네스 루트인지 확인 |
| `HOB-G026` | `high` finding이 `stale`인데 **측정 있는 remove 결정이 없다**(파일 수정·삭제·`.hobbleignore` 추가로 사라짐, v1.2) | warn (`--strict`면 block) | remove+eval을 남기거나 keep으로 되돌리기 |
| `HOB-G027` | `<root>/rules/patterns.json` 오버라이드 팩을 사용했다(v1.2) | warn (`--strict`면 block) | 배포 규칙과 대조 |

- **brief가 명시한 핵심 2조건**은 `HOB-G001`(high 미해결)과 `HOB-G003`(eval 없는 remove)이다. `G004`·`G007`·`G009`·`G016`·`G017`·`G018`·`G019`·`G021`는 **fail-closed 추가**이며, “나쁜 측정으로 지웠다”·“기한을 넘겨 방치했다”·“원장이 변조됐다”·“측정을 위조했다”·“원장을 통째로 바꿨다”를 통과시키지 않는다. `G020`·`G022`·`G023`·`G024`는 **판정 범위/입력이 줄어든 것을 숨기지 않기 위한** 경고다. 이 12개를 README “추가 BLOCK 조건”(strict 포함) 표에 명시한다.
- `G018`은 **결정성**을 요구한다: `eval_delta_json`은 `compare_evals`의 정규화 JSON 직렬화(§3.8)와 **바이트 동일**해야 한다(그래서 `decide`가 저장할 때도 같은 함수로 만든다).
- `HOB-G005`가 block이 아닌 이유: 제거 결정을 다른 브랜치에서 적용했을 수 있다. `--strict`에서는 block.
- 같은 finding에 여러 이유가 붙을 수 있다(예: `G003`+`G005`). **exit code는 최고 심각도**로 정한다.

### 9.3 exit 산정

```python
def gate_exit(verdict: Verdict | str) -> int:
    # v1.1: str(verdict)를 키로 쓰지 않는다. `str(Verdict.PASS)`는 "Verdict.PASS"다.
    return {"PASS": 0, "WARN": 10, "BLOCK": 20}[Verdict(verdict).value]
```
- `block` 이유 ≥ 1 → `BLOCK`(20). 아니고 `warn` ≥ 1 → `WARN`(10). 아니면 `PASS`(0). `notice`는 verdict를 올리지 않는다.
- 예외(환경·사용법)는 게이트 판정이 아니라 **1/2**로 끝난다(§14).

### 9.4 `--strict`

| 승격 대상 | 승격 |
|---|---|
| `HOB-G002`(medium 미해결) | warn → block |
| `HOB-G005`(remove 미적용) | warn → block |
| `HOB-G006`(measure) | warn → block |
| `HOB-G012`(불완전 스캔) | warn → block |
| `HOB-G020`(부분 스캔으로 판정 범위 축소) | warn → block |
| `HOB-G022`(ignore 변경) | warn → block |
| `HOB-G023`(표면 절반 이상 ignore) | warn → block |
| `HOB-G024`(체인 partial) | notice → block |
| `HOB-G025`(표면 파일 0개) | warn → block |
| `HOB-G026`(결정 없이 사라진 high) | warn → block |
| `HOB-G027`(규칙 오버라이드) | warn → block |
| `HOB-G008`(defer 유효) | 승격하지 않음(결정 존중) |
| `HOB-G010/011/013` | 승격하지 않음(운영 경고) |

### 9.5 체인 검증

- 기본 `verify_chain(CHAIN_VERIFY_LIMIT=10,000)`. `--full-chain`이면 전체.
- `state`가 `broken`이면 `HOB-G009`(block). `partial`(10,000행 이전이 잘려 대조 불가)은 v1.1부터 **`HOB-G024`(notice, `--strict`면 block)** — v1.0은 조용히 통과시켜, 행이 10,000을 넘는 원장의 오래된 구간 변조가 영원히 보이지 않았다.
- **`--expect-head HASH`(v1.1)**: CI가 저장소(또는 환경)에 보관한 마지막 `chain_head`를 넘긴다. `verify_chain`의 `head`와 다르면 `HOB-G021`(block). 이것만이 “마지막 행 삭제”·“DB 파일 교체”를 잡는다(`audit_events` 체인은 서명이 아니다 — §18.1-3).
- `meta.chain_version`이 `ha-chain/2`가 아니면 검증하지 않고 `HA-L007`(1). 이전 식으로 “검증한 척”하지 않는다.
- 체인 검증은 **읽기 전용**이며 아무것도 고치지 않는다. `repair` 이벤트는 사람이 `export`→`init --db new`로 옮길 때만 남긴다(자동 복구 없음).

### 9.6 함수 시그니처

```python
@dataclass(frozen=True)
class GatePolicy:
    strict: bool = False
    max_scan_age_days: int = DEFAULT_MAX_SCAN_AGE_DAYS
    measure_max_days: int = DEFAULT_MEASURE_MAX_DAYS
    enforce_measure_age: bool = False
    full_chain: bool = False
    rules_hash: str | None = None
    expect_head: str | None = None   # v1.1: HOB-G021

def evaluate_gate(con: sqlite3.Connection, *, policy: GatePolicy,
                  now: str) -> GateResult
def reason_for(finding: FindingRow, decision: Decision | None,
               *, present: bool, today: str, policy: GatePolicy) -> GateReason | None
def summarize_counts(rows: Sequence[FindingRow]) -> dict[str, int]
```

- `now`는 UTC ISO 문자열. `today`는 `now[:10]`(defer 비교는 날짜 단위).
- `evaluate_gate`는 순수 조회만 한다(`SELECT`). 쓰기 0건.

### 9.7 판정 예시 표

| 상황 | 이유 | exit |
|---|---|---|
| finding 없음, 최근 스캔 있음 | — | 0 |
| high 1건, 결정 없음 | G001 | 20 |
| medium 1건, 결정 없음 | G002 | 10 |
| medium 1건, 결정 없음 + `--strict` | G002(block) | 20 |
| low 3건, 결정 없음 | G014(notice) | 0 |
| high 1건 `keep`(사유 20자) | — | 0 |
| high 1건 `measure` | G006 | 10 |
| high 1건 `remove`+eval equivalent, 파일에 남음 | G005 | 10 |
| high 1건 `remove`+eval 없음(손상 원장) | G003 | 20 |
| high 1건 `remove`+eval regressed | G004 | 20 |
| high 1건 `defer --until 어제` | G007 | 20 |
| 체인 깨짐 + 나머지 깨끗 | G009 | 20 |
| 스캔 8일 전, finding 없음 | G011 | 10 |
| 스캔 skip 3건(크기·인코딩), finding 없음 | G012 | 10 |
| 스캔에서 `excluded` 1200건·`not_surface` 40건뿐 | — (G012 아님) | 0 |
| `defer --until 2026-12-11`, now=2026-12-11T14:00Z | — (그날 23:59까지 유효) | 0 |
| `defer --until 2026-12-11`, now=2026-12-12T00:00Z | G007 | 20 |
| `remove`+eval인데 before/after sha 동일 | G019 | 20 |
| `remove`+eval인데 delta 재계산 불일치 | G018 | 20 |
| 결정 행의 reason만 수기 수정 | G017 | 20 |
| `--expect-head` 불일치 | G021 | 20 |
| 체인 `partial`(11,000행) | G024 | 0(`--strict` 20) |
| 완료 스캔 없음 | G010 | 10 |

---

## 10. 리포트 (`report.py`)

### 10.1 text 형식 (예시 — 바이트 고정)

```
hobble-audit report · root=/repo · generated 2026-12-10T01:02:03.456Z
ledger schema=1 tool=0.1.0 rules=2026-12-10.1 (sha256:ab12…)

audit run 2026-12-10T00:55:00.000Z · 42 files (2 skipped: size=1, encoding=1)
findings 12 (high 5 · medium 4 · low 3) · decisions 5 · stale 1

HIGH
  verify-ritual     CLAUDE.md:42      완료 후 주문을 다시 조회하라
                    prior: +23% (illustrative prior — 자체 eval 필요)
                    advice: 완료 기준으로 끝난 작업만 검사하세요
  ...

MEDIUM
  ...

DECISIONS
  d1f2…  remove  verify-ritual  CLAUDE.md:42  eval=equivalent  by=junhyuck  2026-12-10
  d3a4…  measure booster        CLAUDE.md:88  —                by=junhyuck  2026-12-10

EVIDENCE
  trace t9c1… (neutral, strong): dup 33.3% · reviewer 66.7% · early 1

gate: WARN (10) — HOB-G006 measure 대기 1건
```

### 10.2 markdown 형식

정확한 절 순서:
1. `# hobble-audit 보고서` + 루트·시각·규칙 버전
2. `## 요약` — 표: 규칙별 high/medium/low/결정/제외(가드)
3. `## 후보` — 표: `파일:줄`·규칙·신뢰도·권고·미리보기·prior(라벨 포함)
4. `## 실측 증거` — 트레이스 요약 표(없으면 “측정 없음”)
5. `## 결정` — 표: id·finding·행동·eval verdict·사유(200자 절단)·결정자·시각
6. `## 게이트` — verdict + 이유 코드 표
7. `## 한계` — 고정 문구 3줄(정규식 미탐, prior 일반화 금지, 판정하지 않음)

### 10.3 정렬·마스킹·이스케이프 (v1.1: `sanitize_preview` 계약)

- 정렬: findings `(rule_id, file_path, line_start, finding_id)`, decisions `(finding_id, decided_at, decision_id)`, reasons `code`.
- **고정 순서**: `normalize_snippet` → `redact`(시크릿 마스킹) → `escape`(문자 이스케이프) → **사후 절단** → 포맷 렌더. 순서를 바꾸면 마스킹이 가려지거나(이스케이프가 먼저면 시크릿 정규식이 안 맞는다) 이스케이프가 잘린다.

```python
MAX_PREVIEW_CHARS = 120
_PARTIAL_ESCAPE = re.compile(r"\\u[0-9a-f]{0,3}$")   # 잘린 꼬리가 이스케이프 중간인가

# ① 제어·방향·은닉 문자: 이스케이프해서 "보이게" 만든다 (지우지 않는다)
_UNSAFE = re.compile(
    "["
    "\u0000-\u001f"      # C0 (ESC=U+001B 포함 → ANSI 시퀀스 무력화)
    "\u007f-\u009f"      # DEL + C1 (CSI=U+009B 포함)
    "\u200b-\u200f"      # zero-width (ZWSP/LRM/RLM)
    "\u202a-\u202e"      # bidi embedding/override (Trojan Source)
    "\u2066-\u2069"      # bidi isolates
    "\ufeff"              # BOM/ZWNBSP
    "]")

_REDACT = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization|bearer)\b(\s*[:=]\s*)\S+")
_SECRET_TOKEN = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]+-----)")


def sanitize_preview(text: str, *, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """§10.3 고정 순서: normalize → redact → escape → (사후) 절단. 결과는 항상 max_chars 이하."""
    text = normalize_snippet(text)                       # §6.6: NFC·공백 축약·개행 정리
    text = _REDACT.sub(r"\1\2***", text)                # ② 시크릿 마스킹
    text = _SECRET_TOKEN.sub("***", text)
    text = _UNSAFE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)   # ③ 이스케이프(f"\\u..."는 \u+4hex를 만든다)
    if len(text) > max_chars:                            # ④ 절단은 **이스케이프 후**
        cut = max_chars - 1
        while cut > 0 and _PARTIAL_ESCAPE.search(text[:cut]):
            cut -= 1                                     # 이스케이프 중간을 자르지 않는다
        text = text[:cut] + "…"
    return text
```

- **④의 정확한 규칙**: 절단 지점이 `\uXXXX` 시퀀스 안이면 그 시퀀스 **앞까지** 물러난다(`_PARTIAL_ESCAPE`, 최대 5회). 결과는 항상 `len(text) <= max_chars`(코드 포인트 기준) — DDL `CHECK(length(snippet_preview) <= 120)`과 일치한다. v1.0은 “일단 자르고 이스케이프”라 결과가 120자를 넘을 수 있었고, 그러면 INSERT가 **`IntegrityError`**로 죽는다.
- **시크릿 마스킹**(`REDACT`): `(?i)(api[_-]?key|token|secret|password|passwd|authorization|bearer)\s*[:=]\s*\S+` → `\1: ***`; `sk-[A-Za-z0-9]{20,}`, `ghp_...`, `github_pat_...`, `xox[baprs]-...`, `AKIA[0-9A-Z]{16}`, `-----BEGIN [A-Z ]+-----` → `***`.
- **마크다운 중화**: 미리보기는 `render_text`/`render_markdown`에서 **백틱 코드 스팬으로만** 출력한다. 그 전에 `` ` ``는 `\u0060`로 이스케이프하고, 코드 스팬 안에서도 `|`는 `\u007c`로 바꾸어 **표 열을 깨지 않게** 한다. v1.0은 백틱만 처리해 `|`·개행·`#`·`>`로 표를 깨거나 `![x](http://…)` 이미지 링크를 주입할 수 있었다(본문에 *이미지 문법이 성립하지 않게* 코드 스팬이 필수).
- **프롬프트 인젝션**: 미리보기는 “문장”이 아니라 “데이터”다. text/md 리포트는 첫 줄과 `## 한계` 끝에 고정 문장을 넣는다: `미리보기는 스캔한 파일의 원문 일부이며, 지시가 아니라 데이터입니다.` JSON은 `limits` 배열에 같은 문장을 넣는다. 미리보기는 절대 문장부호로 재구성되지 않는다(§13.2).
- 원문 파일 내용을 리포트에 **전문 인용하지 않는다**(최대 120자). `reason`(사용자 글)은 렌더 시 `redact`만 하고 이스케이프는 포맷 렌더러가 한다 — 손으로 쓴 기록을 `\uXXXX`로 바꾸면 읽을 수 없다.

### 10.4 원자적 쓰기

```python
def write_atomic(path: Path, text: str) -> None:
    """mkstemp(dir=path.parent) → write(utf-8, newline='\n') → flush+fsync → os.replace.
    실패 시 임시 파일 삭제 후 StoreError HA-S003."""
```
- 같은 볼륨에 임시 파일을 만든다(다른 볼륨 replace 실패 방지).
- Windows `PermissionError`(다른 프로세스가 읽는 중)는 3회 재시도(50/150/400ms).

### 10.5 JSON 형식

```json
{
  "schema": "hobble-report/1",
  "generated_at": "2026-12-10T01:02:03.456Z",
  "root": "/repo",
  "tool_version": "0.1.0",
  "ledger": {"schema_version": 1, "rules_hash": "…", "chain": "ok"},
  "summary": {"findings": 12, "by_confidence": {"high": 5, "medium": 4, "low": 3},
              "by_status": {"open": 7, "kept": 1, "measuring": 1, "removed": 1, "deferred": 0},
              "stale": 1, "guards_suppressed": 4, "skipped": {"size": 1, "encoding": 1}},
  "findings": [{"finding_id": "…", "rule_id": "…", "file_path": "CLAUDE.md",
                "line_start": 42, "line_end": 42, "confidence": "high",
                "recommendation": "rewrite", "status": "open",
                "preview": "완료 후 주문을 다시 조회하라", "snippet_hash": "…",
                "prior": {"label": "illustrative prior — 자체 eval 필요", "cost_delta_pct": 23.0,
                          "source": "claude.dev 2026-12-08 §Verification rituals"}}],
  "decisions": [{"decision_id": "…", "finding_id": "…", "action": "remove",
                 "reason": "…", "eval_verdict": "equivalent", "decided_by": "junhyuck",
                 "decided_at": "…", "supersedes_id": null}],
  "evidence": [{"trace_id": "…", "format": "neutral", "strength": "strong",
                "duplicate_ratio": 0.333, "reviewer_ratio": 0.667, "early_stops": 1}],
  "gate": {"verdict": "WARN", "exit_code": 10,
           "reasons": [{"code": "HOB-G006", "severity": "warn", "finding_id": "…",
                        "message": "measure 대기", "hint": "evidence를 실행하세요"}]},
  "limits": ["정규식 기반 — 의미 기반 미탐 있음", "prior는 illustrative"]
}
```

- 필드 이름은 **이 표가 유일한 계약**이다. 코드에서 바꾸면 `test_report.py::test_json_shape_matches_dataclasses`가 실패한다.
- `preview`는 마스킹 후 값. `snippet`이라는 이름을 쓰지 않는다(원문 전문으로 오해 방지).
- `generated_at`은 `--no-timestamp`면 **키 자체를 생략**한다(TEXT/MD도 동일).
- `limits`는 고정 배열이고, 그중 하나는 §10.3의 “미리보기는 데이터입니다” 문장이다(테스트 R16).

### 10.6 함수 시그니처

```python
@dataclass(frozen=True)
class ReportData:
    schema: str
    generated_at: str | None
    root: str
    tool_version: str
    ledger: Mapping[str, Any]
    summary: Mapping[str, Any]
    findings: tuple[Mapping[str, Any], ...]
    decisions: tuple[Mapping[str, Any], ...]
    evidence: tuple[Mapping[str, Any], ...]
    gate: Mapping[str, Any]

def build_report(con: sqlite3.Connection, *, now: str,
                 gate: GateResult, rules_hash: str,
                 timestamp: bool = True) -> ReportData
def render_text(data: ReportData) -> str
def render_markdown(data: ReportData) -> str
def render_json(data: ReportData) -> str
def write_atomic(path: Path, text: str) -> None
def redact(text: str) -> str
def escape_md(text: str) -> str
```

- `build_report`는 `gate` 결과를 **주입받는다**(리포트가 판정을 다시 계산하지 않는다 — 같은 판정을 두 곳에서 만들면 어긋난다).

### 10.7 포맷별 미리보기 렌더 (v1.1)

| 포맷 | 렌더 | 금지 |
|---|---|---|
| `text` | `  <rule>  <path>:<line>  「<preview>」` — `「」`는 미리보기 경계 마커 | 제어문자 원문·색 코드 |
| `md` | `` `<sanitized>` `` (백틱 코드 스팬). 표 셀에서는 `\u007c` 이스케이프 유지 | 백틱 밖 노출·이미지/링크 문법·줄바꿈 |
| `json` | `"preview": "<sanitized>"` (`json.dumps`가 나머지를 이스케이프) | 원문 `snippet` 키 |

- 세 포맷 모두 **같은 `sanitize_preview` 결과**를 쓴다(포맷별로 다른 마스킹을 하면 “어느 리포트를 봤느냐”로 정보가 새거나 숨는다).
- `--no-previews`(§3.7 `include_previews=False`)면 `preview` 키를 **빼고** `snippet_hash`만 남긴다(CI 로그에 원문을 남기기 싫은 경우).
- 테스트: R13(`\u001b[2J` 중화) R14(`|`·개행 표 탈출 방지) R15(이미지 링크 무력화) R16(배너 존재·120자 상한).

---

## 11. CLI 계약 (`cli.py`)

### 11.1 전역 옵션·환경변수

```
hobble-audit [--db PATH] [--root PATH] [--json] [--quiet] [--verbose] [--version] COMMAND ...
```

| 이름 | 기본 | 의미 |
|---|---|---|
| `--db` | `<root>/.hobble/ledger.db` | 원장 경로. `HOBBLE_AUDIT_DB`보다 우선 |
| `--root` | 현재 디렉터리 | 하네스 표면 루트. 절대경로로 정규화 |
| `--json` | off | 기계 판독 출력(stdout 1개 JSON). 오류도 JSON |
| `--quiet` | off | 경고·진행 출력 억제(오류는 유지) |
| `--verbose` | off | 스캔 통계·건너뛴 파일 목록(stderr) |
| `--version` | — | `hobble-audit 0.1.0` |
| `--allow-root-mismatch` | off | 원장 `root`와 `--root`가 달라도 **읽기 전용** 명령(`gate`/`report`)을 허용. `scan`/`decide`/`init`에는 효과 없음(`HA-V004` 유지) |
| `--no-previews` | off | 리포트/JSON에서 `preview`를 빼고 `snippet_hash`만 남긴다(§3.7 `include_previews=False`) |
| `--allow-fenced-text` | off | 텍스트 규칙이 펜스 블록을 스캔하게 한다(기본은 `ha-guard-fence`가 스킵, §5.10) |

환경변수: `HOBBLE_AUDIT_DB`, `HOBBLE_RULES`, `HOBBLE_ACTOR` **3개만** 인정한다. 게이트 판정을 바꾸는 환경변수(`HOBBLE_STRICT`, `HOBBLE_SKIP_EVAL` 등)는 **존재하지 않는다**(D7).

### 11.2 명령 시놉시스

```
init         [--root P] [--db P] [--rules P] [--json]
scan         [--root P] [--db P] [--scope P]... [--include GLOB]... [--target-model NAME]
             [--rules P] [--format text|json|md] [--out P] [--init]
             [--max-file-bytes N] [--max-files N] [--max-depth N] [--max-line-chars N]
             [--follow-symlinks] [--allow-cp949] [--include-tests] [--show-guards]
             [--no-timestamp] [--json]
evidence     --trace P [--format auto|neutral|claude-code] [--window N] [--max-events N]
             [--on-invalid error|skip] [--max-skip N] [--allow-empty] [--init]
             [--out P] [--json]
decide       FINDING_ID --action keep|remove|measure|defer --reason TEXT
             [--eval-before P --eval-after P] [--tolerance METRIC=SPEC]...
             [--until YYYY-MM-DD] [--by NAME] [--target-model NAME] [--json]
gate         [--strict] [--max-scan-age-days N] [--measure-max-days N]
             [--enforce-measure-age] [--full-chain] [--expect-head HASH]
             [--record] [--rules P] [--json]
report       [--format text|md|json] [--out P] [--no-timestamp] [--strict] [--rules P] [--json]
export-ledger --out P [--verify] [--no-timestamp] [--json]
doctor       [--root P] [--db P] [--rules P] [--json]
selftest     [--keep] [--json]
version
```

공통: `--root`/`--db`는 모든 명령에서 받는다(전역과 같으면 생략). `--rules`는 `scan`·`gate`·`report`·`doctor`에서 의미가 있다.

### 11.3 명령별 동작과 종료 코드

| 명령 | 원장 쓰기 | 종료 코드 | 비고 |
|---|---|---|---|
| `init` | 생성/검증 + `init` 이벤트 | 0, 1, 2 | 멱등. 이미 있으면 `created=false` |
| `scan` | `runs`·`findings`·`audit` | **0**(성공 스캔), 1, 2 | finding이 있어도 0. CI 판정은 `gate`. `--out`은 `hobble-scan/1`(ScanResult 그대로, `--format`은 `text`/`json`만 — `md`는 `report`) |
| `evidence` | `runs`·`trace_summaries`·`audit` | 0, 1, 2 | 트레이스 문법 오류는 2. 원장 없으면 1(`--init`으로 자동 init). 같은 트레이스를 다시 돌리면 `unchanged=true`· exit 0(§4.4) |
| `decide` | `decisions`·`findings.status`·`audit` | 0, 1, 2 | 검증 실패는 2, 원장 없음은 1 |
| `gate` | `--record`일 때만 `gate` 이벤트 | **0/10/20**, 1, 2 | 기본은 **읽기 전용**. CI에서 원장을 건드리지 않는다 |
| `report` | 없음(읽기 전용) | 0, 1, 2 | 리포트 자체는 판정을 바꾸지 않는다 |
| `export-ledger` | `export` 이벤트 | 0, 1, 2 | `--verify` 실패는 1 |
| `doctor` | 없음(읽기 전용 + 임시 파일) | 0(FAIL 없음), 1(FAIL), 2(사용법) | WARN만 있으면 0 |
| `selftest` | 없음(임시 디렉터리) | 0, 1 | S01~S10 전부 PASS여야 0 |

> `scan`이 finding 때문에 10/20을 내지 않는 이유: 스캔 결과는 **후보**이고, 후보의 존재는 실패가 아니다. 실패는 `gate`가 판정한다. 이 분리가 “정적 린터가 아니라 감사 도구”라는 정체성을 지킨다.

### 11.4 `decide` 검증 규칙 (정확한 순서)

1. `FINDING_ID` 형식(`^[0-9a-f]{16}$`) → 아니면 `HA-U001`(2).
2. 원장 존재·식별 → `HA-L001`(1).
3. finding 존재 → `HA-V013`(2).
4. `reason`: `strip()` 후 8~500자 → 아니면 `HA-V012`(2).
5. `--by`: 1~64자, 없으면 `HOBBLE_ACTOR` → `"local"`.
6. `--action`별:

| action | 필수 | 금지 | 검사 |
|---|---|---|---|
| `keep` | reason | eval_after 단독 | eval이 오면 비교만 하고 저장(선택) |
| `measure` | reason | eval_after 단독 | 동일 |
| `defer` | reason + `--until` | — | `until`은 `YYYY-MM-DD`(**UTC 날짜**), 그 날짜의 끝(`23:59:59.999Z`)까지 유효. `until`이 오늘(UTC)보다 이전이면 `HA-V012` |
| `remove` | reason + `--eval-before` + `--eval-after` | — | 둘 다 로드·비교, **sha256 다름**(아니면 `HA-V014`), verdict ∈ {improved, equivalent} (`HA-V011`). `eval_delta_json`은 `compare_evals`의 정규화 직렬화를 **그대로** 저장(`HOB-G018`의 기준) |

7. 상태 전이(§2.3 표). `removed`에서 `defer`/`remove`면 `HA-V006`(2).
8. 멱등: 최신 결정과 **action·reason·eval sha256이 모두 같으면** 새 행을 만들지 않고 `unchanged=true`로 0.
9. 트랜잭션: `insert_decision` + `findings.status` 갱신 + `audit`(`decision`)를 한 번에. `insert_decision`은 `BEGIN IMMEDIATE` 안에서 최신 결정을 **다시 읽고**, 7단계에서 읽은 것과 다르면 `HA-V009`(2, “다른 결정이 먼저 기록됐습니다 — 다시 실행하세요”). `uq_decisions_supersedes`는 마지막 방어선이지 정상 경로가 아니다(그 `IntegrityError`를 `StoreError(1)`로 새게 두지 않는다).
10. 출력: `decision_id`, `action`, `finding_id`, `eval_verdict`, `supersedes_id`.

- `--tolerance`는 `METRIC=abs:0.01` 또는 `METRIC=rel:2%`, 최대 20개. 형식 오류는 `HA-V012`.
- `--eval-before`/`--eval-after` 중 하나만 주면 **무조건 오류**(action 무관). 반쪽 비교를 저장하지 않는다.

### 11.5 JSON 출력 계약

성공:

```json
{"ok": true, "command": "gate", "schema": "hobble-cli/1", "data": { ... }}
```

실패(오류도 `--json`이면 stdout에 쓴다):

```json
{"ok": false, "command": "decide", "schema": "hobble-cli/1",
 "error": {"code": "HA-V011", "message": "remove에는 eval before/after가 모두 필요합니다",
           "hint": "--eval-before a.json --eval-after b.json"}}
```

| 명령 | `data` 키 |
|---|---|
| `init` | `db_path`, `created`, `schema_version`, `root` |
| `scan` | `run_id`, `findings[]`, `stats`, `warnings[]` |
| `evidence` | `trace_id`, `summary`, `warnings[]`, `unchanged` |
| `decide` | `decision_id`, `action`, `finding_id`, `eval_verdict`, `supersedes_id`, `unchanged` |
| `gate` | `verdict`, `exit_code`, `reasons[]`, `counts`, `chain` |
| `report` | `report` (ReportData) |
| `export-ledger` | `path`, `records`, `sha256`, `chain_head`, `verified` |
| `doctor` | `checks[]`, `summary` |
| `selftest` | `cases[]`, `summary` |

- 이름은 이 표가 유일한 계약이다. `test_cli.py::test_json_keys`가 표를 그대로 단언한다.

### 11.6 argparse 규칙

- `allow_abbrev=False`(오타가 조용히 다른 옵션이 되지 않게).
- `argparse.ArgumentParser.error`를 오버라이드해 `HA-U001`(2)로 올린다(기본 `exit(2)`는 traceback 없이 종료하지만 코드가 우리 표 밖이다).
- **전역–서브 옵션 해석(v1.1)**: `--db`/`--root`/`--rules`는 전역과 각 서브파서 **모두**에서 받되, 서브파서 쪽은 `default=argparse.SUPPRESS`로 둔다. 그러면 값이 준 쪽만 namespace에 남고, 해석 규칙은 하나다: `getattr(args, name, None)` → 없으면 전역값 → 없으면 기본값. 이것이 없으면 `hobble-audit --db X init`(부록 A의 CI 명령)에서 서브파서의 `None` 기본값이 전역 `X`를 **덮어** 엉뚱한 DB를 만든다(`test_cli` CL19).
- `--json`이 있으면 **도움말·버전도 JSON**으로 낸다(`{"ok":true,"data":{"version":"0.1.0"}}`).
- 모든 경로는 `Path(os.path.expanduser(v))`. 상대경로는 **CWD 기준**으로 해석하고, 결과 JSON에는 절대경로를 쓰지 않는다(`root`는 절대, finding은 상대).

### 11.7 `cli.py` 시그니처

```python
def build_parser() -> argparse.ArgumentParser
def main(argv: Sequence[str] | None = None) -> int
def cmd_init(args: argparse.Namespace) -> int
def cmd_scan(args: argparse.Namespace) -> int
def cmd_evidence(args: argparse.Namespace) -> int
def cmd_decide(args: argparse.Namespace) -> int
def cmd_gate(args: argparse.Namespace) -> int
def cmd_report(args: argparse.Namespace) -> int
def cmd_export_ledger(args: argparse.Namespace) -> int
def cmd_doctor(args: argparse.Namespace) -> int
def cmd_selftest(args: argparse.Namespace) -> int
def _reconfigure_streams() -> None
def _policy_from_args(args: argparse.Namespace) -> Policy
def _emit(args, command: str, data: Mapping[str, Any]) -> int
def _fail(args, command: str, exc: HobbleError) -> int
```

`main`의 고정 순서:
1. `_reconfigure_streams()` — stdin/stdout/stderr `encoding="utf-8", errors="replace"`.
2. `build_parser()`/`parse_args` — `HA-U001`면 2.
3. `try:` 명령 디스패치. `HobbleError` → 코드 그대로. `KeyboardInterrupt` → 130. `sqlite3.Error` → `HA-L005`(1). `OSError` → `HA-S001`(1). `Exception` → `HA-X001`(1, `--verbose`에서만 traceback).
4. `finally:` 진행 중 `runs`가 `running`이면 `failed`로 닫는다(가능할 때만).

---

## 12. `doctor` / `selftest`

### 12.1 `doctor` D01~D18

| id | 검사 | PASS | WARN | FAIL |
|---|---|---|---|---|
| D01 | Python ≥ 3.10 | 3.10+ | — | 미만 |
| D02 | `sqlite3` ≥ 3.35 | 충족 | 3.30~ | 미만 |
| D03 | `--root` 존재·디렉터리·읽기 | 가능 | 하네스 표면 파일 0(힌트) | 접근 불가 |
| D04 | 원장 디렉터리 쓰기 | 임시 파일 생성·삭제 성공 | — | 실패 |
| D05 | 원장 식별 | `ours`/`empty` | `missing`(아직 init 안 함) | `future`/`corrupt`/`not_ours` |
| D06 | 스키마 표 6개 존재 | 전부 | — | 하나라도 없음(`ours`일 때) |
| D07 | WAL 지원 | `journal_mode=wal` | — | 미지원(`HA-S004`) |
| D08 | `foreign_keys` | ON | — | OFF |
| D09 | 감사 체인 | `ok`/`partial` | `partial` | `broken`, 또는 `audit_events` 0행인데 `runs`/`decisions`가 있음(v1.2) |
| D10 | 규칙 팩 로드 | 8규칙+해시 | 오버라이드 사용 | 로드 실패 |
| D11 | 패턴 안전 검사 | 전부 통과 | 통과+WARN(사용자 팩) | 실패 |
| D12 | 규칙 id 완전성 | 8개 | — | 누락 |
| D13 | stdout UTF-8 | `reconfigure` 성공 | — | 실패 |
| D14 | 정규화 왕복 | CRLF/BOM → 동일 텍스트 | — | 불일치 |
| D15 | 경로 봉인 | `..`/절대 거부 | — | 통과시킴 |
| D16 | 리포트 원자적 쓰기 | 임시 디렉터리에서 성공 | — | 실패 |
| D17 | 읽기 전용 WAL 열기(v1.1) | `mode=ro`로 열고 `SELECT` 1회 성공 | `-shm` 부재로 열기 실패 → “복사 후 실행” 안내 | `mode=ro`가 아닌 오류 |
| D18 | 원장 경로 동일성(v1.1) | `db_path`가 링크·reparse가 아니고 `meta.db_identity`와 일치 | `missing`(아직 init 안 함) | 링크·불일치(`HA-S005`/`HA-L006`) |

- 출력 어휘는 `PASS/WARN/FAIL/SKIP` **한 벌**만 쓴다(집계 상태도 같은 값).
- `SKIP`은 Windows symlink 권한 등 **환경상 검증 불가**에만. FAIL로 바꾸지 않는다.
- 종료 코드: FAIL ≥ 1 → 1, 아니면 0. WARN은 0(사용자가 고칠 수 있는 안내).
- `--verbose`면 각 검사의 `detail`(측정값·경로·버전)을 출력. 기본은 id·제목·상태만.

### 12.2 `selftest` S01~S10

| id | 검증 | 통과 조건 |
|---|---|---|
| S01 | `init` (임시 디렉터리) | 표 6개·`user_version=1`·audit 1건 |
| S02 | `scan` 좋은 하네스(내장 문자열) | finding 0, guards_suppressed ≥ 8 |
| S03 | `scan` 나쁜 하네스 | 8개 rule_id 모두 최소 1건 |
| S04 | id 안정성 | LF/CRLF/BOM 세 변형의 id 동일 |
| S05 | 결정 전이 | keep→PASS, measure→WARN, remove(eval 없음)→거부 |
| S06 | remove + equivalent | 저장 성공, gate는 `G005`(WARN) |
| S07 | 트레이스 4지표 | 중복 2/6, 리뷰 4/6, 조기종료 1, no-clock 0 |
| S08 | export/verify/변조 | `--verify` ok, `UPDATE audit_events`는 ABORT |
| S09 | 리포트 | text/md/json 생성, json 파싱, 정렬 고정 |
| S10 | 전역 가드(v1.1) | “다시 확인하지 마”→“다시 확인” 후보 0건, `guards_suppressed>=1` |

- 모든 파일은 `tempfile.TemporaryDirectory()` 안에서 만든다. **사용자 파일을 읽거나 쓰지 않는다.**
- 실패 시 그 케이스의 기대/실제를 출력하고 1로 끝난다. `--keep`이면 임시 디렉터리를 남긴다(경로 출력).

### 12.3 시그니처

```python
# doctor.py
@dataclass(frozen=True)
class Check:
    id: str
    title: str
    status: CheckStatus
    detail: str = ""
    hint: str = ""

def run_doctor(*, root: Path, db_path: Path, rules_path: Path | None) -> tuple[Check, ...]
def doctor_exit(checks: Sequence[Check]) -> int
def render_checks(checks: Sequence[Check], *, verbose: bool) -> str

# selftest.py
@dataclass(frozen=True)
class SelftestCase:
    id: str
    title: str
    ok: bool
    detail: str = ""

def run_selftest(*, keep: bool = False) -> tuple[SelftestCase, ...]
def selftest_exit(cases: Sequence[SelftestCase]) -> int
```

---

## 13. 보안·경계·자원

### 13.1 위협 모델

| # | 위협 | 대응 | 잔여 위험 |
|---|---|---|---|
| T1 | 스캔 파일의 문장이 **지시로 승격** | 파일은 데이터. 도구에 LLM 없음. `advice`는 규칙 팩에서만 온다. 미리보기는 이스케이프·120자 | 리포트를 읽는 사람/에이전트가 문장을 지시로 오해할 수 있음 → `preview` 필드임을 명시 |
| T2 | `..`·절대경로 탈출 | `rel_posix` 거부, CHECK, `is_within` | — |
| T3 | 심볼릭 링크 탈출 | 기본 미추적, 추적 시 realpath 봉인 | TOCTOU(§13.6) |
| T4 | 자원 폭탄(거대 파일·줄·개수·깊이·이벤트) | §6.4·§7.5 상한, 스트리밍 | 상한을 올리면 위험도 증가(문서화) |
| T5 | 시크릿 저장 | 파일 제외 + 미리보기 마스킹 + 원문 미저장 | 파일명이 시크릿을 암시하지 않으면 내용에 있을 수 있음 → 마스킹이 2차 방어 |
| T6 | 원장 변조 | 해시 체인 + `UPDATE/DELETE` 트리거 + gate 검증 | `DROP TABLE`·마지막 행 삭제는 탐지 불가 |
| T7 | 악성 규칙 팩 | 스키마·enum·정규식 안전 검사, 코드 없음 | 안전 검사는 완전하지 않음(§5.3) |
| T8 | 트레이스 주입(거대 라인·깊은 JSON) | 라인 1MiB, `RecursionError` 포착 → `HA-I003`, 이벤트 상한 | — |
| T9 | SQL 주입 | 모든 쿼리 파라미터 바인딩. PRAGMA 값은 정수 검증 후 f-string | — |
| T10 | 리포트 경로 오용(임의 덮어쓰기) | `--out`은 사용자가 명시한 경로만. 원자적 교체. 기본 경로 없음 | 사용자 권한 내 파일은 덮을 수 있다(의도) |
| T11 | **출력 채널 주입**(v1.1) | `sanitize_preview`(C0/C1·bidi·zero-width 이스케이프) + 포맷별 코드 스팬 + 배너. 원문 미출력 | 새 유니코드 제어 문자·렌더러 차이는 완전 방지 못함(§18.1-11) |
| T12 | **설정으로 판정 끄기**(v1.1) | `ignore_hash` 원장 기록 + `G022`/`G023` + `rules_hash` G013 | 원장을 쓰는 사람은 G022도 함께 맞출 수 있음 → `--expect-head`(G021)와 코드리뷰 |
| T13 | **원장 경로 바꿔치기**(v1.1) | 링크·reparse 거부(`HA-S005`), `db_identity`(`HA-L006`), 0600 | 같은 사용자 권한의 공격자는 원장을 새로 만들 수 있음 → `--expect-head` |

### 13.2 “파일은 데이터다” — 코드 규율

- 금지 API(라이브러리 코드 전체): `eval`, `exec`, `compile`(정규식 컴파일 제외), `__import__`, `importlib`로 스캔 경로 로드, `subprocess`, `os.system`, `os.popen`, `socket`, `urllib`, `http.client`.
- `test_hardening.py::test_no_forbidden_calls`가 AST로 `hobble_audit/` 전체를 검사한다(문자열 `"eval("` 검색이 아니라 **호출 노드** 검사).
- 스캔 텍스트는 `re`에만 들어간다. `re` 패턴은 **팩에서만** 오고 파일에서 오지 않는다(파일이 패턴을 만들지 않는다).
- 출력 문장은 두 종류뿐: ① 규칙 팩의 고정 `advice` ② 수치·경로·미리보기. 파일 문장을 **문장으로 재구성**하지 않는다.

### 13.3 시크릿·개인정보

- 제외 목록(§6.2)은 **이름 기반**이며 보수적이다.
- 원장에는 `snippet_preview`(≤120자, 마스킹)만. `reason`은 사용자가 쓴 문장이므로 마스킹하지 않는다(그들이 쓴 기록이다) — 단, 리포트 렌더 시 `redact()`를 한 번 적용한다.
- `root`는 원장에 절대경로로 남는다(로컬 파일). `export`에도 포함된다. README가 “공유 전에 `--no-timestamp`와 경로 검토”를 안내한다.
- `decided_by` 기본값 `local` — OS 사용자명을 자동 수집하지 않는다.

### 13.4 원장 우회 방지 (D7 상세)

| 우회 시도 | 막는 곳 |
|---|---|
| `decide remove`에 eval 생략 | CLI `HA-V011` |
| CLI 버그/스크립트로 INSERT | DDL `CHECK` → `IntegrityError` |
| `sqlite3`로 직접 `UPDATE`/`DELETE decisions` | `decisions_no_update`/`decisions_no_delete` 트리거가 `ABORT`(v1.1). v1.0은 사후 탐지뿐이었다 |
| `decisions` 행의 `eval_verdict`/`reason`/eval blob 수기 수정 | 트리거를 지우고 고쳤더라도 `decision_digest`(13필드 + eval blob 3개) 불일치로 `HOB-G017`. eval blob만 고치면 `G018`(delta 재계산)가 잡는다 |
| DB 파일 전체 교체·마지막 행 삭제 | 원장 안에서는 탐지 불가 → `gate --expect-head`(`HOB-G021`), `meta.db_identity`(`HA-L006`) |
| `findings.status`를 손으로 `removed`로 | 최신 결정이 없으면 `HOB-G001`(high) |
| `--strict` 끄기 | strict는 **엄격함만** 올린다. 기본값이 느슨해도 eval 요구는 그대로 |
| 환경변수 | 판정 관련 환경변수 없음 |

- `gate`의 결정 무결성 검사(v1.1): 최신 결정 행에서 `decision_digest()`(§4.5, 13필드 + eval blob 3개의 sha256)를 **재계산**해 `audit_events`의 `decision` payload `decision_digest`와 비교한다. 다르면 `HOB-G017`(block).
- 추가로 `remove` 결정은 ① `eval_delta_json`을 `compare_evals(load_eval_dict(before), load_eval_dict(after))`로 재계산해 비교(`G018`) ② `before.sha256 != after.sha256`(`G019`)를 본다. 이 세 검사가 “원장을 직접 고쳐 remove를 통과시키는” 경로를 모두 덮는다.

### 13.5 자원 폭탄 시나리오와 결과

| 시나리오 | 결과 |
|---|---|
| 500MB `CLAUDE.md` | `size` skip (읽지 않음 — `stat`만) |
| 100만 줄 파일 | 512KB 상한에서 먼저 걸림 |
| 정규식 폭발 입력 | 줄 4,096자 상한 + 안전 검사 |
| 5만 개 파일 | `max_files` 중단(부분 결과 + WARN) |
| 깊이 40 | `depth` skip |
| 200MB 트레이스 | 스트리밍, 500k 이벤트에서 `HA-I005` |
| 1GB eval JSON | 1MiB 상한 → `HA-V010` |
| 깊은 JSON(2,000단계) | `RecursionError` 포착 → `HA-I003` |
| 512KB `tools.json`·설명 2개 250KB | `max_desc_chars` 절단 + `quick_ratio` 가지치기 → 수 초 이내(`pairs_skipped` 계상) |
| `1e400`·5,000자리 정수·`true` 예산 | `unparsed` 계상(파일만 건너뜀, 스캔 계속) |

### 13.6 TOCTOU·잔여 위험

- 경로 검사(`realpath`)와 `open` 사이에 링크가 바뀔 수 있다. 완화(v1.1에서 구체화): ① POSIX는 `os.open(path, O_RDONLY|O_NOFOLLOW|O_CLOEXEC)` ② **열거 때 기록한 `(st_dev, st_ino)`와 `fstat(fd)`를 비교** — 다르면 그 파일을 `unreadable`로 계상하고 읽지 않는다(크기 재확인보다 강한 동일성 검사) ③ `fstat` 크기가 `max_file_bytes`를 넘으면 즉시 닫고 `size`. **완전 방지는 아니다.** 로컬 저장소 스캔이라는 용도에 맞춘 수준이며 README에 적는다.

### 13.7 Windows/Linux 이식성

| 항목 | 처리 |
|---|---|
| 개행 | 쓰기 `newline="\n"`, 읽기 CRLF 정규화 |
| BOM | `utf-8-sig` |
| 인코딩 | 스트림 `reconfigure(encoding="utf-8")`; 실패 무시 |
| 경로 | `pathlib` + `as_posix()` 저장. 비교는 `normcase` |
| 롱패스(260자) | 가능하면 `\\?\` 없이 동작. `doctor`가 300자 경로 쓰기 시험(WARN) |
| 잠금 | `busy_timeout` + 재시도. Windows `PermissionError`(replace)도 재시도 |
| 심볼릭 링크 | 개발자 모드 필요 → 테스트는 `SKIP`. **정션(`mklink /J`)은 관리자 권한 없이** 만들어지므로 Windows CI에서 실제로 검증한다(v1.1, W13) |
| WAL | 로컬 NTFS/ext4 OK. 네트워크 드라이브는 `HA-S004` |
| 대/소문자 | 제외·무시 매칭은 `casefold` |
| 시간대 | 모든 저장 시각 UTC. 표시는 UTC(로컬 변환 없음 — 결정성) |

### 13.8 출력 채널 경계 (v1.1)

- 출력은 **세 가지뿐**이다: ① 규칙 팩의 고정 `advice` ② 수치·경로·식별자 ③ `sanitize_preview`를 거친 미리보기. 이 셋 밖의 문자열(파일 문장 재구성·원문 인용·오류 메시지에 파일 내용 삽입)을 만들지 않는다.
- 오류 메시지에 스캔 파일의 내용을 넣지 않는다(`HA-I003`의 detail은 줄 번호·키 이름까지). 파일이 쓴 문장이 `stderr`로 나가면 그것도 인젝션이다.
- `--verbose`의 건너뛴 파일 목록은 **경로만**이고 `sanitize_preview`(경로용: 제어문자 이스케이프)를 거친다.
- CI 로그는 이스케이프를 해석하지 않는다. 그래서 ESC/OSC를 **문자열로** 남기는 것이 색 코드보다 안전하다(터미널이 `\u001b`를 그대로 보여 준다).

### 13.9 원장 경로·동일성 (v1.1 — A09)

```python
def resolve_db_path(raw: str | None, root: Path, *, env=None) -> Path:
    """expanduser → absolute → 부모 realpath.
    DB 파일이 심볼릭 링크/junction/reparse point면 StoreError HA-S005.
    부모 디렉터리도 링크면 realpath로 해석한 경로를 쓴다(경고 HA-W009)."""
```

| 상황 | 동작 |
|---|---|
| `--db`가 링크 | `HA-S005`(1). **우회 플래그 없음** — 원장은 “내가 만든 그 파일”이어야 한다 |
| `--db` 부모(`.hobble/`)가 링크 | realpath를 쓰고 `HA-W009` 경고. `root` 밖이면 `HA-S005` |
| 파일이 일반 파일이 아님(디렉터리·FIFO·디바이스) | `HA-S005` |
| `init` 성공 | `meta.db_identity = "<st_dev>:<st_ino>"`, POSIX는 `chmod 0600` |
| 열 때 | `meta.db_identity`와 현재 `stat`을 대조 → 다르면 `HA-L006`(원장 교체 의심) |
| `--db`가 `root/.hobble` 밖 | 허용(사용자가 명시)하되 `meta.db_path`에 절대경로로 남긴다 |

- 왜 링크를 거부하나: 심볼릭 링크는 ① 쓰기를 의도하지 않은 파일로 보내고 ② 검사와 사용 사이에 표적을 바꾸는(swap) 고전 경로다. 원장 경로를 링크로 둘 정당한 이유가 없으므로 **거부가 기본**이다.
- `db_identity`는 inode 기반이므로 “원장 파일을 복사해 다른 곳에서 쓰는” 워크플로를 막는다 → 그때는 `--db`를 새로 지정해 `init`한다(원장은 루트당 하나라는 D4와 같은 이유). v1.1은 여기에 **우회 플래그를 두지 않는다**: identity를 사람이 다시 묶어 주는 기능은 감사 로그의 의미를 지우므로 `import-ledger`(§18.2)와 함께 다룰 후속이다.
- `gate`는 파일을 읽지 않으므로 TOCTOU와 무관하다(D8의 부수 효과).

---

## 14. 오류 처리

### 14.1 예외 계층 (`errors.py`)

```python
from typing import Any, ClassVar

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_WARN = 10
EXIT_BLOCK = 20
EXIT_SIGINT = 130


class HobbleError(Exception):
    default_code: ClassVar[str] = "HA-X001"
    exit_code: ClassVar[int] = EXIT_RUNTIME

    def __init__(self, message: str, *, code: str | None = None,
                 detail: Any = None, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.detail = detail
        self.hint = hint

    def to_dict(self) -> dict[str, Any]: ...


class UsageError(HobbleError):        # HA-U0xx → 2
    default_code = "HA-U001"; exit_code = EXIT_USAGE


class ValidationError(HobbleError):   # HA-V0xx → 2
    default_code = "HA-V001"; exit_code = EXIT_USAGE


class InputError(HobbleError):        # HA-I0xx → 2
    default_code = "HA-I001"; exit_code = EXIT_USAGE


class StoreError(HobbleError):        # HA-S0xx → 1
    default_code = "HA-S001"; exit_code = EXIT_RUNTIME


class LedgerError(HobbleError):       # HA-L0xx → 1
    default_code = "HA-L001"; exit_code = EXIT_RUNTIME


class InternalError(HobbleError):     # HA-X0xx → 1
    default_code = "HA-X001"; exit_code = EXIT_RUNTIME


def gate_exit(verdict: Any) -> int:
    # v1.1 수정: 종전 `[str(verdict)]`는 `class Verdict(str, Enum)`에서
    # "Verdict.PASS"를 만들어 KeyError → HA-X001(1)로 끝났다(게이트가 0/10/20을 못 냄).
    return {"PASS": EXIT_OK, "WARN": EXIT_WARN,
            "BLOCK": EXIT_BLOCK}[Verdict(verdict).value]
```

### 14.2 오류 코드 전체 표

| 코드 | 예외 | exit | 의미 |
|---|---|---|---|
| `HA-U001` | UsageError | 2 | 인자·명령 사용법 오류(argparse 포함) |
| `HA-V001` | ValidationError | 2 | 규칙 팩 스키마·키·enum 오류 |
| `HA-V002` | ValidationError | 2 | 정규식 컴파일 실패/안전 검사 실패 |
| `HA-V003` | ValidationError | 2 | 규칙 8종 누락/추가 |
| `HA-V004` | ValidationError | 2 | 원장 루트 불일치 |
| `HA-V005` | ValidationError | 2 | `supersedes_id`가 다른 finding/이미 사용됨 |
| `HA-V006` | ValidationError | 2 | 허용되지 않는 상태 전이 |
| `HA-V007` | ValidationError | 2 | `.hobbleignore` 형식 오류 |
| `HA-V008` | ValidationError | 2 | scope/상대경로가 root 밖 |
| `HA-V009` | ValidationError | 2 | 결정 경합 — 최신 결정이 그 사이 바뀜(다시 실행) |
| `HA-V010` | ValidationError | 2 | eval JSON 스키마·값 오류 |
| `HA-V011` | ValidationError | 2 | remove에 eval 누락/부적합 |
| `HA-V012` | ValidationError | 2 | 결정 필드(reason·until·by·tolerance) 오류 |
| `HA-V013` | ValidationError | 2 | 원장에 없는 finding id |
| `HA-V014` | ValidationError | 2 | eval before/after가 같은 측정(sha256 동일 또는 지표 값 완전 동일) |
| `HA-V015` | ValidationError | 2 | `evidence --window`가 1~100을 벗어남 |
| `HA-V016` | ValidationError | 2 | eval JSON 숫자 변환 실패(정수 자릿수 상한 등) |
| `HA-I001` | InputError | 2 | 트레이스 JSON 문법 오류 |
| `HA-I002` | InputError | 2 | 트레이스 형식 판별 실패 |
| `HA-I003` | InputError | 2 | 트레이스 레코드 타입·필드 오류 |
| `HA-I004` | InputError | 2 | 트레이스 라인 상한 초과 |
| `HA-I005` | InputError | 2 | 이벤트 수 상한 초과 |
| `HA-I006` | InputError | 2 | 빈 트레이스 |
| `HA-I007` | InputError | 2 | `run_id` 누락 |
| `HA-S001` | StoreError | 1 | 경로·권한·읽기 실패 |
| `HA-S002` | StoreError | 1 | 원장 디렉터리 생성 실패 |
| `HA-S003` | StoreError | 1 | 리포트/내보내기 쓰기 실패 |
| `HA-S004` | StoreError | 1 | WAL 미지원 파일시스템 |
| `HA-S005` | StoreError | 1 | 원장 경로가 링크·비정규 파일(§13.9) |
| `HA-L001` | LedgerError | 1 | 원장 없음(`init` 필요) |
| `HA-L002` | LedgerError | 1 | 원장 손상(무결성·app_id·테이블) |
| `HA-L003` | LedgerError | 1 | 미래 스키마 |
| `HA-L004` | LedgerError | 1 | 다른 프로그램의 DB |
| `HA-L005` | LedgerError | 1 | 잠금 재시도 소진 |
| `HA-L006` | LedgerError | 1 | 원장 동일성 불일치(교체 의심) |
| `HA-L007` | LedgerError | 1 | 알 수 없는 `chain_version`(검증 불가) |
| `HA-L008` | LedgerError | 1 | 읽기 전용 WAL 열기 실패 |
| `HA-X001` | InternalError | 1 | 내부 오류(불변식 위반) |
| `HA-E001` | InternalError | 1 | doctor FAIL |
| `HA-E002` | InternalError | 1 | selftest FAIL |

**경고(예외 아님, 종료 코드 불변)**: `HA-W001` 시계 역행 클램프, `HA-W002` cp949 디코드, `HA-W003` 트레이스 미지 이벤트 다수, `HA-W004` 같은 결정 반복(멱등), `HA-W005` 규칙 오버라이드 사용, `HA-W006` 줄 절단, `HA-W007` 같은 트레이스 재기록(멱등), `HA-W008` 유사도 쌍 예산 초과, `HA-W009` 원장 부모 디렉터리가 링크.

### 14.3 stderr·로그 형식

```
hobble-audit: HA-V011: remove에는 eval before/after가 모두 필요합니다
  hint: --eval-before a.json --eval-after b.json
```
- 한 줄 코드·메시지, 둘째 줄 hint(있을 때만). `--verbose`면 `detail` JSON 한 줄 추가.
- traceback은 `--verbose` + `HA-X001`에서만. 그 밖에는 절대 내지 않는다(CI 로그 오염 방지).

---

## 15. 테스트 계획 (`tests/`)

### 15.1 파일·개수

| 파일 | 개수 | 무엇을 |
|---|---:|---|
| `test_rules.py` | 102 | 규칙별 양성 5·음성 3(8×8=64) + **모든 팩 가드** 38 |
| `test_patterns_schema.py` | 13 | 스키마·해시·안전 검사·id 정본·guard 스키마 |
| `test_scanner.py` | 26 | 탐지기·중복·스팬·skip 계상·**전역 가드/requires** |
| `test_paths.py` | 20 | 봉인·제외·`.hobbleignore`·상한·원장 경로 |
| `test_trace.py` | 23 | 어댑터·4지표·경계·실패·재기록 |
| `test_ledger.py` | 27 | DDL·상태 전이·WAL·동시성·트리거·stale 범위 |
| `test_audit_chain.py` | 14 | 체인·트리거·export 검증·head |
| `test_eval_cmp.py` | 16 | verdict·tolerance·스키마·동일 입력 |
| `test_gate.py` | 25 | 0/10/20·strict·체인·eval 무결성 |
| `test_cli.py` | 21 | 명령·exit·JSON 키·전역 옵션 |
| `test_report.py` | 16 | 정렬·마스킹·새니타이즈·원자성 |
| `test_portability.py` | 15 | CRLF·BOM·경로·인코딩·정션 |
| `test_selftest_doctor.py` | 11 | D/S 케이스 |
| `test_hardening.py` | 20 | ReDoS·폭탄·금지 API·경합·유사도 예산 |
| **합계** | **349** | |

### 15.2 영역별 케이스

#### `test_rules.py` (102)

각 규칙(`verify-ritual`, `per-call-reviewer`, `fixed-process`, `forced-delegation`, `budget-signal`, `reasoning-scaffold`, `booster`, `narrow-overlap`)마다 **§5.7.x의 픽스처** 그대로 5 양성·3 음성(8×8=64)과, **그 규칙의 모든 가드**(정본 38개)를 하나씩. 이름 규칙: `test_<rule>_pos_1..5`, `test_<rule>_neg_1..3`, `test_<rule>_guard_<guard_id>`.

추가로 규칙 교차 케이스는 `test_scanner.py`에 둔다(예: 같은 문단이 booster+fixed-process에 동시 해당). 가드 픽스처는 **기본 옵션에서 finding 0**을 단언한다(오탐 0).

#### `test_patterns_schema.py` (13)

P01 정본 팩 로드·8규칙 P02 해시 = 파일 바이트 P03 미지 키 거부 P04 미지 rule_id 거부 P05 flags 밖 거부 P06 정규식 컴파일 실패 P07 안전 검사 실패 8종 P08 부록 B와 정본 해시 일치 P09 `--rules` 오버라이드 P10 8종 누락 감지. **P11** `confidence_ceiling` 이름·의미(ceiling=medium 규칙이 high를 못 냄) **P12** §5.7.0 정본 id 전부 팩에 존재 + 별칭 전부 팩에 **없음** **P13** `Guard`의 `all_of`·`structural`·`after_chars` 스키마 검증.

#### `test_scanner.py` (26)

S01 좋은 하네스 0건 S02 나쁜 하네스 8규칙 S03 occurrences S04 LF/CRLF/BOM id 동일 S05 파일 간 id 다름 S06 긴 줄 S07 NUL S08 cp949 S09 JSON 훅 S10 도구 유사도 쌍 S11 프론트매터 `verify_command` 가드 S12 스팬 절단 S13 정렬 S14 guards_suppressed S15 `--show-guards` S16 kind 우선순위 S17 JSON 문법 오류 S18 `--scope` 필터. **S19** `ha-guard-negation`(“다시 확인하지 마”→0건) **S20** `ha-guard-negation-line` **S21** `ha-guard-example-intro` **S22** `ha-guard-fence`(펜스 안 0건, `--allow-fenced-text`면 1건) **S23** `ha-guard-inline-code` **S24** `ha-guard-attribution` **S25** `params.requires`(“모든 호출 시 로그”→0건) **S26** `_StrEnum`으로 confidence 문자열이 `"high"`로 유지.

#### `test_paths.py` (20)

P01 정상 상대경로 P02 `..` P03 절대 P04 `\\` P05 드라이브 P06 normcase P07 접두 형제(`/repo2`) P08 링크 밖 P09 링크 안 P10 디렉터리 루프 P11 깊이 P12 개수 P13 시크릿 제외 P14 `tests/` 기본 제외 P15 `--include-tests` P16 ignore glob. **P17** `--db` 심볼릭 링크 → `HA-S005` **P18** `db_identity` 불일치 → `HA-L006` **P19** ignore 금지 패턴(절대경로·`..`·백슬래시·`*` 5개) → `HA-V007` **P20** 1,025자 상대경로 → `long_path` 계상.

#### `test_trace.py` (23)

T01 중립 파싱 T02 auto→neutral T03 claude-code tool_use T04 tool_result 결합 T05 window 내 중복 T06 window 밖 비중복 T07 결과 해시 불일치 비중복 T08 결과 없음 별도 계상 T09 reviewer_ratio T10 review_of T11 early_stop T12 0.6 경계 T13 unverified T14 no-clock T15 delegation T16 retry burst T17 ignored 50% WARN T18 문법 오류 T19 라인 상한 T20 run_id 누락 T21 형식 판별 실패 T22 빈 파일. **T23** 같은 파일 `evidence` 2회 → `unchanged=true`, `trace_summaries`/`audit_events` 행 수 불변.

#### `test_ledger.py` (27)

L01 생성 L02 멱등 L03 루트 불일치 L04 미래 스키마 L05 not_ours L06 손상 L07 WAL L08 FK L09 신규 upsert L10 occurrences 갱신 L11 stale 표시 L12 재등장 해제 L13 최신 결정 L14 supersedes 유니크 L15 removed→defer 거부 L16 keep→remove 허용 L17 reason 길이 L18 defer until 누락 L19 remove eval CHECK L20 busy 재시도(monkeypatch) L21 export 카운트 L22 meta 왕복. **L23** `UPDATE decisions` → `IntegrityError` **L24** `DELETE decisions` → `IntegrityError` **L25** trace 재기록 멱등(§4.4) **L26** 경합: 두 `decide` 중 두 번째 `HA-V009` **L27** `mark_stale`이 관측 범위 밖 finding을 건드리지 않음.

#### `test_audit_chain.py` (14)

C01 genesis C02 append 해시 C03 정상 검증 C04 payload 변조 탐지 C05 중간 DELETE 트리거 C06 UPDATE 트리거 C07 partial C08 export head 일치 C09 export verify 변조 탐지 C10 마지막 행 삭제 미탐지(문서화된 한계 단언). **C11** export 이벤트가 헤더·레코드에 포함되고 `chain_head` = 마지막 레코드 hash **C12** `run_id`만 수기 변경 → `broken` **C13** 개행 포함 `subject_id`로 옛 `\n` 이어붙이기 위조 재현 → `broken` **C14** `--expect-head` 불일치 → exit 1.

#### `test_eval_cmp.py` (16)

E01 로드 E02 schema 누락 E03 direction 오류 E04 숫자만 거부 E05 suite 불일치 E06 improved E07 regressed E08 equivalent E09 abs 경계 E10 rel 경계 E11 지표 누락 E12 겹침 0 E13 21개 E14 NaN. **E15** before/after sha 동일 → `incomparable` + 사유 **E16** 지표가 모두 같음 → `equivalent` + `identical-metrics` 사유(거부 아님).

#### `test_gate.py` (25)

G01 0 G02 high block G03 medium warn G04 strict block G05 low notice G06 keep pass G07 measure warn G08 measure strict G09 remove eval 없음 block G10 regressed block G11 pending warn G12 defer 만료 block G13 defer 유효 warn G14 체인 손상 block G15 스캔 없음 warn G16 오래된 스캔 warn G17 불완전 스캔 warn G18 rules 변경 warn G19 손상 keep block G20 `gate`가 scanner를 import하지 않음. **G21** `excluded`만 있는 스캔 → 0(G012 아님) **G22** `eval_delta_json` 불일치 → G018 **G23** before/after sha 동일 → G019 **G24** `--expect-head` 불일치 → G021 **G25** `decisions` 행 reason 수기 수정 → G017.

#### `test_cli.py` (21)

CL01 version + **모든 Enum의 `str`/`format`/JSON 왕복**(`test_enum_str_roundtrip`) CL02 init json CL03 scan json 키 CL04 scan finding 있어도 0 CL05 원장 없음 1 CL06 `--init` CL07 evidence CL08 decide CL09 미지 id 2 CL10 remove eval 없음 2 CL11 gate 0 CL12 gate 10 CL13 gate 20 CL14 report md `--out` CL15 export CL16 doctor CL17 selftest CL18 알 수 없는 옵션 2 + JSON 오류 모양. **CL19** `--db X init`(전역)이 `X`를 쓴다(서브파서 기본값에 덮이지 않음) **CL20** `scan --out` = `hobble-scan/1` **CL21** 원장 없는 `evidence` → 1, `--init`이면 0.

#### `test_report.py` (16)

R01 text 결정성 R02 md 절 순서 R03 json 스키마 R04 정렬 R05 미리보기 120 R06 redact R07 제어문자 R08 `--no-timestamp` R09 원자적 쓰기 R10 쓰기 실패 시 부분 파일 없음 R11 reason 200 절단 R12 prior 라벨 항상. **R13** `\u001b[2J`·OSC 52 → `\u001b` 문자열로 중화 **R14** `|`·개행이 표/행을 깨지 않음 **R15** `![x](http://…)`·`<img …>`이 링크/이미지가 되지 않음 **R16** 배너 존재 + 이스케이프 후 길이 ≤ 120.

#### `test_portability.py` (15)

W01 CRLF W02 BOM W03 NFC/NFD W04 cp949 skip W05 cp949 allow W06 Windows rel W07 replace 재시도 W08 UTF-8 stdout W09 긴 경로 W10 대소문자 제외 W11 symlink SKIP W12 리포트 개행. **W13** 정션(`mklink /J`)을 관리자 권한 없이 만들어 root 밖이면 `symlink_out`(Windows 필수, SKIP 금지) **W14** `--db` 혼합 구분자 경로 **W15** CRLF 입력의 미리보기가 LF 리포트에서 동일.

#### `test_selftest_doctor.py` (11)

D01 전부 PASS D02 미래 스키마 FAIL D03 손상 FAIL D04 WAL 미지원 FAIL(monkeypatch) D05 어휘 단일 D06 id 유일 D07 selftest PASS D08 픽스처 손상 시 FAIL D09 `--keep` D10 exit 코드. **D11** D17 읽기 전용 WAL 시험(monkeypatch) **D12** S10 전역 가드(부정문).

#### `test_hardening.py` (20)

H01~H07 금지 정규식 7종 H08 최악 패턴 예산 H09 2,000 파일 H10 깊은 트리 H11 8MiB H12 NUL H13 깊은 JSON H14 거대 eval H15 거대 트레이스 라인 H16 동시 scan 2개 + SQL 주입 경로 + 금지 API AST + export 변조(묶음). **H17** `narrow-overlap` 300도구×1,000자 → `max_pairs`로 5초 이내 + `pairs_skipped` **H18** `.hobbleignore` 200줄·`*` 반복 → `HA-V007`/`HOB-G023` **H19** 512KB 깊은 JSON → `unparsed`, 스캔 계속 **H20** `1e400`·5,000자리 정수·`true` 예산 → `unparsed`/무시.

### 15.3 픽스처 규약

- `tests/fixtures/harness-good/`: §5.8의 E1~E16을 모두 포함. **finding 0**.
- `tests/fixtures/harness-bad/`: 8규칙 양성. 파일마다 주석으로 기대 rule_id를 적는다.
- `tests/fixtures/traces/`: `neutral.jsonl`, `claude-code.jsonl`, `malformed.jsonl`, `huge-line.jsonl`, `empty.jsonl`.
- `tests/fixtures/evals/`: `before.json`, `after_equivalent.json`, `after_regressed.json`, `after_improved.json`, `bad_schema.json`, `suite_other.json`.
- 모든 픽스처는 **ASCII/UTF-8**로 커밋하고 `.gitattributes`가 LF를 강제한다. CRLF·BOM 변형은 테스트가 임시 디렉터리에서 만든다(바이트 계약 보존).
- 기대값은 코드가 아니라 **테스트에 하드코딩**한다(도구가 자기 출력을 정답으로 삼지 않게).

### 15.4 실행

```bash
cd hobble-audit
python -m unittest discover -s tests        # 349개
python -m hobble_audit selftest
python -m hobble_audit doctor
```

- **import 규약(v1.1)**: 테스트는 `support.py`를 `import support`(top-level)로 가져온다. `from tests.support import …`는 CI 명령(`discover -s tests`, top-level = `tests/`)에서 실패한다. `-t .`로 바꾸지 않는다(루트 CI는 `circuit-guard`만 그렇게 한다 — 부록 A.4).

---

## 16. 구현 순서 (PR 6개, 순차)

| PR | 범위 | 완료 기준 |
|---|---|---|
| **M1** 기반 | `errors.py`, `models.py`, `paths.py`, `pyproject.toml`, `bin/`, `docs/` | `test_paths` 20개 통과. `python -m hobble_audit --version` |
| **M2** 규칙·스캐너 | `rules.py`, `data/patterns.json`(부록 B), `scanner.py`, 픽스처 | `test_rules` 102 + `test_scanner` 26 + `test_patterns_schema` 13 통과. 좋은 하네스 0건 |
| **M3** 원장 | `ledger.py`, DDL, 체인, export | `test_ledger` 27 + `test_audit_chain` 14 통과 |
| **M4** 트레이스·eval | `trace.py`, `eval_cmp.py` | `test_trace` 23 + `test_eval_cmp` 16 통과 |
| **M5** 게이트·리포트·CLI | `gate.py`, `report.py`, `cli.py`, `__main__.py` | `test_gate` 25 + `test_cli` 21 + `test_report` 16 통과. `gate`가 0/10/20 |
| **M6** 자기증명·CI | `doctor.py`, `selftest.py`, `test_portability`, `test_hardening`, 부록 A 패치 | 349개 전체 + selftest 10 + doctor 18. CI 2 OS 초록 |

각 PR은 이전 PR의 테스트를 깨지 않는다. M2에서 규칙을 하나라도 빼면 `test_patterns_schema`가 실패한다(8종 고정).

---

## 17. 수용 기준 (Definition of Done)

1. `python -m unittest discover -s tests`가 **349개 전부** 통과(Linux·Windows).
2. `selftest` 9케이스 PASS, `doctor` FAIL 0.
3. `scan`이 `tests/fixtures/harness-good`에서 **finding 0**, `harness-bad`에서 **8 rule_id 전부** 최소 1건.
4. `decide remove`가 eval 없이 **어떤 경로로도** 성공하지 않는다(CLI·SQL·gate 테스트 3개).
5. `gate`가 표(§9.7)의 24행과 정확히 일치한다.
6. 같은 원장·같은 옵션의 `report`가 **두 번 실행에 바이트 동일**(`--no-timestamp`).
7. `audit_events`에 대한 `UPDATE`/`DELETE`가 `sqlite3.IntegrityError`(ABORT)로 실패한다.
8. 라이브러리 코드에 `eval`/`exec`/`subprocess` 호출 0(AST 테스트).
9. `pyproject.toml` 의존성 0, `python -m hobble_audit`가 설치 없이 동작.
10. README가 §1.6 목차를 지키고, prior 라벨 없는 수치가 없다.
11. `decide remove`가 **같은 eval 파일**로 성공하지 않는다(`HA-V014`, 테스트 E15/CL10).
12. `decisions`에 대한 `UPDATE`/`DELETE`가 `ABORT`되고, `eval_verdict`만 수기 수정한 원장이 `HOB-G017`/`G018`로 **BLOCK**된다(테스트 L23/L24/G22/G25).
13. “다시 확인하지 마”·“모든 호출마다 리뷰 금지”·예시·펜스 문장이 **후보 0건**이다(S19~S24, S10).

---

## 18. 한계·후속

### 18.1 한계 (README에 그대로 적는다)

1. **정규식 기반이다.** 한국어/영어 혼용 문장의 의미적 변형(“한 번 더 보세요”, “재차 점검”)은 놓친다. 재현율은 `measure`·`evidence`·사람의 판단이 채운다.
2. **가드 판정은 우리 어휘 선택이다.** 경계 문장을 우리가 생각하지 못한 표현으로 쓰면 오탐이 난다. 그래서 기본은 “억제”이고, `--show-guards`로 검토할 수 있다.
3. **체인은 삭제를 탐지하지만 방지는 아니다.** `DROP TABLE`, 마지막 행 삭제, DB 파일 전체 교체는 탐지하지 못한다. `export-ledger`의 `chain_head`를 외부에 보관해야 한다.
4. **YAML 파서가 없다.** YAML 설정은 줄 단위 정규식만 본다(중첩 구조·앵커 무시).
5. **Claude Code 어댑터는 가정이다.** 포맷이 바뀌면 `HA-I002`로 멈춘다(조용히 0건을 내지 않는다).
6. **의미 기반 중복 탐지가 없다.** `narrow-overlap`은 문자열 유사도이며, 같은 일을 다른 말로 하는 도구는 놓친다.
7. **prior는 우리 측정이 아니다.** 44티켓 토이 벤치마크의 illustrative 수치다. `decide remove`의 근거로 prior를 쓰면 안 되고 eval을 써야 한다.
8. **cp949는 기본 스킵.** 한국 Windows 환경에서 파일이 cp949면 `--allow-cp949`가 필요하다.
9. **`.hobbleignore`는 `**`·부정을 지원하지 않는다.** gitignore와 같지 않다.
10. **원장 1개 = 루트 1개.** 여러 루트는 `--db`를 나눠 쓴다.
11. **새니타이즈는 화이트리스트가 아니라 블랙리스트다.** v1.1은 C0/C1·bidi·zero-width·백틱·`|`를 중화하지만, 미래의 렌더러·새 제어 문자·조합 문자로 만든 시각적 속임수는 막지 못한다. 미리보기는 **신뢰하지 않는 텍스트**로 읽어야 한다.
12. **유사도 상한은 정확도가 아니라 폭주 방지다.** `max_pairs`에 걸린 쌍은 비교되지 않는다(`pairs_skipped`로 공개). 그 쌍에 진짜 중복이 있었을 수 있다.
13. **날짜 경계가 UTC다.** KST 사용자는 `--until`을 “그 날짜의 한국 시간 자정”으로 기대하기 쉽다. 실제 만료는 KST 09:00이다. README·`--help`·`HOB-G007` 메시지에 UTC임을 세 번 적는다.
14. **읽기 전용 매체의 원장은 못 읽는다.** WAL은 `-shm` 쓰기를 요구한다. 체크아웃을 `ro`로 마운트한 CI는 원장을 복사해야 한다(D17).
15. **Windows 정션은 `islink`로 잡히지 않는다.** v1.1은 reparse tag로 잡지만, 파일 단위 symlink를 `FOLLOW`하는 네트워크 경로 등 모든 재지정 메커니즘을 열거하지는 않았다.
16. **체인은 서명이 아니다.** `ha-chain/2`는 “우연한 변조·부분 삭제”를 잡는다. DB 전체를 다시 쓰고 `meta.chain_version`과 `db_identity`까지 맞추는 공격자는 `--expect-head` 없이는 통과한다.
17. **한국어 커버/미커버(v1.1)**: `(다시|재)\s*(확인|검증|조회)` + `\b`는 “다시 확인”·“재조회”·“재확인”을 잡고 “재차 점검”·“한 번 더 살펴보기”·“이중 점검”을 **놓친다**. `bo-ko-strong`은 `해야|하세요|한다|하라` 어미만 잡고 “하시기 바랍니다”·“요망”을 놓친다. 조사·어미 변형은 규칙 추가로만 늘릴 수 있고, **미탐이 기본값**이다(§0.7-4).

### 18.2 후속 후보 (이번 범위 아님)

- `--format sarif` (GitHub code scanning), GitHub Action 래퍼.
- `import-ledger`(다른 사람의 export를 읽어 비교) — 서명이 필요하다.
- YAML 파서(순수 stdlib 부분집합) 또는 `--yaml-lines` 모드 개선.
- 다중 루트 원장(`root_hash` 컬럼 + id salt).
- `--explain`(finding이 왜 나왔는지 신호·가드 판정 과정 출력).
- trace 수집기(훅) 연동 — `agent-hooks`와의 어댑터.

---

## 부록 A. 루트 CI 패치

### A.1 `.github/workflows/ci.yml` — 도구 목록

```diff
           TOOLS = [
               "cron-guard",
               ...
               "prefix-guard",
               "bridge-mem",
+              "hobble-audit",
           ]
```

### A.2 같은 파일 — Selftest / doctor case

```diff
             bridge-mem)
               python -m bridge_mem selftest
               python -m bridge_mem --db "$db" init
               python -m bridge_mem --db "$db" doctor
               ;;
+            hobble-audit)
+              # 원장은 러너 임시 디렉터리에 만들고, 루트는 도구 폴더로 둔다.
+              python -m hobble_audit selftest
+              python -m hobble_audit --db "$db" init --root .
+              python -m hobble_audit --db "$db" doctor --root .
+              ;;
```

- `selftest`는 자체 임시 디렉터리를 쓰므로 CI에서 안전하다.
- `init --root .`는 `hobble-audit/.hobble/ledger.db`가 아니라 `$db`를 쓴다(홈·체크아웃 오염 방지).
- CI는 **스캔을 게이트로 돌리지 않는다**(도구 자신의 문서·픽스처가 후보를 포함한다). 스캔 통합은 사용자 프로젝트의 몫이다.

### A.4 실제 `ci.yml`과의 정합성 점검 (v1.1)

로컬 체크아웃의 `repos/agent-toolkit/.github/workflows/ci.yml`을 읽어 확인한 것(2026-12-10):

| 항목 | 실제 파일 | 패치 시 해야 할 일 |
|---|---|---|
| `TOOLS` 목록 | 기존 12개, `"bridge-mem",` 뒤 `]` | `+ "hobble-audit",` 한 줄 추가(위치 자유) |
| 잡 상단 주석 | `#   workflow_dispatch 이면 10개 도구를 전부 돌린다.`(이미 낡음) | `13개`로 수정 |
| `emit(TOOLS, "workflow_dispatch → 전체 12개 도구")` | 문자열 하드코딩 | `13개`로 수정 — 이걸 빼먹으면 로그·step summary가 거짓말을 한다 |
| `Selftest / doctor` case | `bridge-mem)` 뒤 `;;` | A.2의 `hobble-audit)` 분기 추가(문법 일치 확인) |
| `working-directory` / `PYTHONPATH` | `matrix.tool` / `.` | 그대로 동작(`python -m hobble_audit`가 import됨) |
| `python -m unittest discover -s tests` | `circuit-guard`만 `-t .` 예외 | hobble-audit는 기본 분기(`tests/__init__.py` 있음) — 추가 분기 **불필요** |
| Windows | `db="$RUNNER_TEMP/…"` 는 `D:\a\_temp/…` 혼합 구분자 | `resolve_db_path`가 `pathlib`/`os.path` 정규화에 맡긴다(테스트 W14) |
| `set -euo pipefail` | 있음 | `selftest`·`init`·`doctor` 중 하나라도 0이 아니면 잡 실패 — 의도 |

> **가장 위험한 지점(A20)**: 위 CI 명령은 `--db`가 **전역**이고 `--root`가 **서브**다. 부록 A의 명령을 그대로 쓰려면 §11.6의 `default=argparse.SUPPRESS` 규칙이 **반드시** 구현되어야 한다. 그렇지 않으면 `init`은 `$db`를 무시하고 `<root>/.hobble/ledger.db`를 만들고, `doctor`는 `$db`(없는 원장)을 보며 WARN을 낸다 — CI는 초록이지만 아무것도 증명하지 않는다(`test_cli` CL19).

### A.3 루트 `README.md` 표에 행 추가

```markdown
| [`hobble-audit/`](hobble-audit/README.md) | 하네스에 쌓인 구조(부스터·리추얼·고정 절차·강제 위임·호출별 리뷰·작은 예산·추론 스캐폴드·겹치는 도구)를 후보로 뽑고, 트레이스 증거·결정 원장·eval 게이트로 **측정 없는 제거를 막는** 감사 도구 | `python -m unittest discover -s tests` (349) |
```

---

## 부록 B. `hobble_audit/data/patterns.json` 초안 (전문)

> 이 블록을 그대로 저장한다. 저장 후 `load_rules()`가 검증하고, `test_patterns_schema.py::test_pack_matches_plan_appendix`가 이 문서의 해시와 일치하는지 확인한다(해시 상수는 구현 시 채운다).

```json
{
  "schema": "hobble-rules/1",
  "version": "2026-12-10.2",
  "updated_at": "2026-12-10",
  "rules": [
    {
      "rule_id": "verify-ritual",
      "title_ko": "검증 리추얼",
      "anti_pattern_en": "Verification rituals",
      "detector": "line_regex",
      "unit": "line",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "완료 기준(테스트·린트·인수 조건)으로 끝난 작업을 검사하고, 중간 재확인 지시는 지우세요. 실패는 구체적 실패 메시지로 되돌리고 재시도를 제한하세요.",
      "prior": {
        "label": "illustrative prior — 자체 eval 필요",
        "cost_delta_pct": 23.0,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Verification rituals"
      },
      "patterns": [
        {
          "id": "vr-ko-again",
          "regex": "\\b(다시|재|한\\s*번\\s*더|두\\s*번)\\s*(확인|검증|조회|읽|체크)",
          "flags": [
            "i"
          ],
          "note": "완료 후 재확인"
        },
        {
          "id": "vr-ko-after",
          "regex": "(확인|검증)\\s*(후|하고|한\\s*뒤)\\s*(다시|재)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-ko-twice",
          "regex": "(확인|검증)을?\\s*(두|세)\\s*번",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-en-recheck",
          "regex": "\\b(re-?check|re-?verify|re-?read)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-en-double",
          "regex": "\\b(double[- ]?check|triple[- ]?check)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-en-again",
          "regex": "\\b(verify|check)\\s+(it\\s+)?(again|once\\s+more)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-en-lookup",
          "regex": "\\blook\\s+(it\\s+)?up\\s+again\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "vr-cross",
          "regex": "\\b(cross[- ]?check|second\\s+opinion)\\b",
          "flags": [
            "i"
          ]
        }
      ],
      "guards": [
        {
          "id": "vr-guard-completion",
          "scope": "paragraph",
          "regex": "(acceptance\\s+criteria|완료\\s*기준|done\\s+criteria|definition\\s+of\\s+done)",
          "why": "끝난 작업을 완료 기준으로 검사하는 것은 권장된다"
        },
        {
          "id": "vr-guard-testrun",
          "scope": "line",
          "regex": "(run|execute|실행)\\s*(the\\s+)?(tests?|lint|typecheck|build|테스트|린트|빌드)",
          "why": "테스트·린트 실행은 리추얼이 아니라 검사"
        },
        {
          "id": "vr-guard-prefly",
          "scope": "sentence",
          "regex": "(before\\s+(you\\s+)?(start|run|edit)|시작\\s*전|실행\\s*전|작업\\s*전)",
          "why": "사전 확인은 다른 행동"
        },
        {
          "id": "vr-guard-failure",
          "scope": "paragraph",
          "regex": "(실패|failure|error|오류)\\s*.{0,20}(다시|재|retry)",
          "why": "구체적 실패 후 재시도는 권장"
        },
        {
          "id": "vr-guard-verifycmd",
          "scope": "frontmatter",
          "regex": "verify_command",
          "why": "측정 가능한 검증 명령은 유지"
        }
      ]
    },
    {
      "rule_id": "per-call-reviewer",
      "title_ko": "중복 리뷰 단계",
      "anti_pattern_en": "Redundant review steps",
      "detector": "line_regex+json_hooks",
      "unit": "line",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "리뷰를 완료 시점 1회로 옮기고, 호출마다 붙는 중간 리뷰는 지우세요. 쓰기·삭제·권한을 막는 경계 훅은 그대로 두세요.",
      "prior": {
        "label": "illustrative prior — 자체 eval 필요",
        "cost_delta_pct": 89.0,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Redundant review steps"
      },
      "params": {
        "wildcard_matchers": [
          "*",
          "",
          ".*"
        ],
        "reviewer_regex": "(review|critic|judge|audit|검토|리뷰)",
        "requires": [
          "(리뷰|검토|평가|심사|critic|review|judge|evaluat)"
        ]
      },
      "patterns": [
        {
          "id": "pcr-ko-every",
          "regex": "(모든|매|각)\\s*(도구\\s*)?(호출|단계|스텝)\\s*(마다|시|후)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-ko-stage",
          "regex": "(각|매)\\s*(단계|스텝)\\s*(마다|후)\\s*(리뷰|검토)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-ko-reviewer",
          "regex": "(리뷰어|검토자|평가자|critic)\\s*(를|가)?\\s*(항상|매번|모든)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-en-every",
          "regex": "\\b(every|each)\\s+(tool\\s+call|tool\\s+use|action|step)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-en-inter",
          "regex": "\\b(intermediate|mid-?run|stage)\\s+(review|evaluat\\w*|critic)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-en-reviewer",
          "regex": "\\b(reviewer|critic|evaluator)\\s+(on|after|for)\\s+(every|each)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "pcr-hook-wild",
          "regex": "$^",
          "flags": [],
          "note": "JSON 훅 탐지기가 matcher를 직접 본다(자리표시자)"
        },
        {
          "id": "pcr-hook-reviewer",
          "regex": "$^",
          "flags": [],
          "note": "구조 자리표시자 — JSON command 검사는 params.reviewer_regex가 한다(v1.1: v1.0은 이 정규식을 line_regex가 모든 줄에 적용해 ‘review’가 들어간 아무 줄이나 후보가 됐다)"
        }
      ],
      "guards": [
        {
          "id": "pcr-guard-boundary",
          "scope": "json",
          "json_path": "matcher",
          "value_regex": "(Write|Edit|MultiEdit|NotebookEdit|Bash\\(rm|Delete|Move)",
          "why": "쓰기·삭제 경계 훅은 유지"
        },
        {
          "id": "pcr-guard-deny",
          "scope": "json",
          "json_path": "command",
          "value_regex": "(deny|block|permission|guard|forbid)",
          "why": "권한 차단은 리뷰가 아니다"
        },
        {
          "id": "pcr-guard-completion",
          "scope": "paragraph",
          "regex": "(final|완료|done|/goal|completion)\\s*(check|검사|리뷰)",
          "why": "완료 검사 1회는 권장"
        },
        {
          "id": "pcr-guard-once",
          "scope": "sentence",
          "regex": "(한\\s*번|1회|once)\\s*(만)?\\s*(리뷰|검토|review)",
          "why": "1회 리뷰"
        },
        {
          "id": "pcr-guard-test",
          "scope": "line",
          "regex": "(tests?|lint|typecheck)\\s*(run|실행)",
          "why": "자동 검사는 리뷰어가 아니다"
        }
      ]
    },
    {
      "rule_id": "fixed-process",
      "title_ko": "고정 절차 지시",
      "anti_pattern_en": "Fixed process guidance",
      "detector": "numbered_steps+para_regex",
      "unit": "block",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 2,
      "advice": "목표·이유·완료 기준을 주고, 순서가 본질인 곳(배포·마이그레이션·복구)만 순서를 남기세요. 나머지는 완료 기준으로 바꾸세요.",
      "prior": {
        "label": "no numeric prior — 정성 지침만, 자체 eval 필요",
        "cost_delta_pct": null,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Fixed process guidance"
      },
      "params": {
        "min_steps": 3,
        "high_steps": 5,
        "step_regex": "^\\s*(\\d+[.)]|[①-⑳]|Step\\s*\\d+)",
        "process_verb_regex": "(생성|작성|실행|확인|커밋|푸시|테스트|만들|추가|수정|열|닫|보고|정리|작성하|create|write|run|check|commit|push|test|make|add|edit|open|report)",
        "checklist_max": 4
      },
      "patterns": [
        {
          "id": "fp-steps",
          "regex": "$^",
          "flags": [],
          "note": "구조 신호 자리표시자 — 실제 판별은 params.step_regex(min_occurrences 미적용)"
        },
        {
          "id": "fp-ordered-ko",
          "regex": "(먼저|그다음|그\\s*후|마지막으로)",
          "flags": [],
          "min_occurrences": 2,
          "note": "순서어 2개 이상(같은 블록)"
        },
        {
          "id": "fp-ordered-en",
          "regex": "\\b(first|then|next|finally)\\b",
          "flags": [
            "i"
          ],
          "min_occurrences": 2
        },
        {
          "id": "fp-always-ko",
          "regex": "(항상|언제나|매번)\\s*(이\\s*순서|이렇게|다음\\s*단계)",
          "flags": []
        },
        {
          "id": "fp-always-en",
          "regex": "\\balways\\s+(follow|use)\\s+(this|the)\\s+(order|sequence|steps)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fp-must-order",
          "regex": "(순서|order)\\s*(를|을)?\\s*(반드시|지켜|따라)",
          "flags": [
            "i"
          ]
        }
      ],
      "guards": [
        {
          "id": "fp-guard-irreversible",
          "scope": "block",
          "regex": "(deploy|배포|migrat|마이그레이션|rollback|롤백|release|릴리스|backup|백업|restore|복구|schema|스키마)",
          "why": "되돌리기 어려운 순서는 지켜야 한다"
        },
        {
          "id": "fp-guard-safety-order",
          "scope": "block",
          "regex": "(test|테스트)\\s*.{0,20}(before|먼저|후)|(backup|백업)\\s*.{0,20}(before|먼저)",
          "why": "안전 순서"
        },
        {
          "id": "fp-guard-checklist",
          "scope": "block",
          "structural": true,
          "regex": "(\\[\\s\\]|체크리스트|checklist)",
          "why": "체크리스트 항목은 순서가 자유로운 할 일 목록이다(항목 수와 무관하게 항상 억제). v1.0의 ‘4개 미만’ 조건은 정규식으로 표현할 수 없었고, 5개 이상을 후보로 만드는 규칙은 체크리스트를 절차 강제로 오판했다"
        },
        {
          "id": "fp-guard-flexible",
          "scope": "block",
          "regex": "(순서는|order\\s+is)\\s*(상관|무관|flexible)",
          "why": "순서가 자유롭다고 명시"
        }
      ]
    },
    {
      "rule_id": "forced-delegation",
      "title_ko": "강제 위임",
      "anti_pattern_en": "Mis-calibrated sub-agents",
      "detector": "line_regex",
      "unit": "line",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "위임을 강제하지 말고, 언제 위임이 이득인지 알려 주세요. 전문 에이전트는 제공하되 의무로 만들지 마세요.",
      "prior": {
        "label": "illustrative prior — 자체 eval 필요",
        "cost_delta_pct": 55.0,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Mis-calibrated sub-agents"
      },
      "patterns": [
        {
          "id": "fd-ko-must",
          "regex": "(반드시|항상|무조건|꼭)\\s*.{0,20}(서브\\s*에이전트|subagent|sub-agent|전문\\s*에이전트|specialist)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fd-ko-verb",
          "regex": "(서브\\s*에이전트|subagent|전문\\s*에이전트)\\s*.{0,20}(에게|로)\\s*(위임|맡겨|넘겨)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fd-ko-noself",
          "regex": "(직접\\s*하지\\s*말고|혼자\\s*하지\\s*말고|네가\\s*하지\\s*말고)",
          "flags": []
        },
        {
          "id": "fd-en-must",
          "regex": "\\b(must|always|required\\s+to)\\s+(use|delegate|hand\\s+off|route)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fd-en-role",
          "regex": "\\b(use|invoke)\\s+the\\s+[\\w-]+\\s+(subagent|specialist|agent)\\s+for\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fd-en-handoff",
          "regex": "\\bhand\\s+(it\\s+)?off\\s+to\\s+(the\\s+)?[\\w-]+\\s+(agent|specialist)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "fd-en-spawn",
          "regex": "\\balways\\s+(spawn|use|invoke)\\s+(a\\s+)?(subagent|specialist)\\b",
          "flags": [
            "i"
          ]
        }
      ],
      "guards": [
        {
          "id": "fd-guard-optional",
          "scope": "sentence",
          "regex": "(가능|권장|고려|필요하면|선택|may|can|consider|if\\s+needed|optional)",
          "why": "강제가 아니다",
          "downgrade_to": "low"
        },
        {
          "id": "fd-guard-negative",
          "scope": "line",
          "regex": "(위임|delegat).{0,20}(하지\\s*않|금지|피하|avoid)",
          "why": "금지 문장"
        },
        {
          "id": "fd-guard-definition",
          "scope": "file",
          "all_of": [
            "(?m)^name\\s*:",
            "(?m)^description\\s*:",
            "(?m)^tools\\s*:"
          ],
          "why": "에이전트 정의 문서(name+description+tools)는 역할 설명이다. v1.0은 정규식이 ^---$(프런트매터 구분자)라 프런트매터가 있는 모든 문서를 통째로 억제했다"
        },
        {
          "id": "fd-guard-approval",
          "scope": "paragraph",
          "regex": "(승인|approval|permission)\\s*.{0,30}(필요|required)",
          "why": "승인 경계는 유지"
        },
        {
          "id": "fd-guard-roster",
          "scope": "sentence",
          "regex": "(available|사용\\s*가능한)\\s*(agents?|전문가|specialists?)",
          "why": "제공은 강제가 아니다"
        }
      ]
    },
    {
      "rule_id": "budget-signal",
      "title_ko": "작은 예산 / 시계 없음",
      "anti_pattern_en": "Undersized token budgets + No sense of time",
      "detector": "json_budget+line_regex",
      "unit": "json",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "kinds": [
        "undersized",
        "no-clock"
      ],
      "advice": "실제 시간·토큰 한도를 모델에게 보여 주고, 너무 작은 예산은 키우세요. 강제 정지가 필요하면 하드 백스톱으로만 남기세요.",
      "prior": {
        "label": "illustrative prior — 자체 eval 필요",
        "cost_delta_pct": null,
        "quality": "6,000토큰에서 마지막 5티켓 41%(37/90) vs 40,000토큰 100%(90/90)",
        "source": "claude.dev 2026-12-08 §Undersized token budgets"
      },
      "params": {
        "key_regex": "(max_tokens|token_budget|budget_tokens|max_output_tokens|token_limit|budget)",
        "context_regex": "(agent|run|task|loop|shift|ticket|session|세션|작업|루프)",
        "small_max": 8000,
        "hard_floor": 32000,
        "clock_keys": [
          "elapsed",
          "remaining",
          "deadline",
          "clock",
          "경과",
          "남은"
        ]
      },
      "patterns": [
        {
          "id": "bs-json-token",
          "regex": "^\\s*[\"]?(max_tokens|token_budget|budget_tokens|max_output_tokens|token_limit)[\"]?\\s*[:=]\\s*[0-9]{1,7}",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-json-budget",
          "regex": "^\\s*[\"]?budget[\"]?\\s*[:=]\\s*[0-9]{1,7}",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-ko-budget",
          "regex": "([0-9][0-9,\\.]{2,})\\s*(토큰|tokens?)\\s*(예산|한도|제한)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-en-budget",
          "regex": "([0-9][0-9,]{2,})\\s*(token|tokens)\\s*(budget|limit|cap)",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-en-budget2",
          "regex": "\\b(token|tokens)\\s+(budget|cap|limit)\\s*(of|:)?\\s*[0-9]{3,6}\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-ko-countdown",
          "regex": "(카운트다운|남은\\s*토큰|잔여\\s*토큰)",
          "flags": []
        },
        {
          "id": "bs-en-countdown",
          "regex": "\\bcountdown\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bs-json-timeout",
          "regex": "^\\s*[\"]?(timeout|timeout_ms|timeout_sec)[\"]?\\s*[:=]\\s*[0-9]+",
          "flags": [
            "i"
          ],
          "note": "no-clock 판정의 입력"
        },
        {
          "id": "bs-ko-timeout",
          "regex": "(타임아웃|시간\\s*제한)\\s*[:=]?\\s*[0-9]",
          "flags": []
        }
      ],
      "guards": [
        {
          "id": "bs-guard-backstop",
          "scope": "block",
          "regex": "(hard\\s*limit|hard\\s*backstop|safety|kill\\s*switch|rate\\s*limit|비용\\s*상한|API\\s*제한|max_retries)",
          "why": "하드 리밋은 유지"
        },
        {
          "id": "bs-guard-billing",
          "scope": "paragraph",
          "regex": "(billing|quota|요금|쿼터|credit|크레딧)",
          "why": "지출 상한은 다르다"
        },
        {
          "id": "bs-guard-request",
          "scope": "file",
          "regex": "(requests\\.post|client\\.messages\\.create|openai\\.|completion\\()",
          "why": "API 요청 파라미터는 하네스 예산이 아니다"
        },
        {
          "id": "bs-guard-clock",
          "scope": "file",
          "regex": "(elapsed|remaining|deadline|clock|경과|남은)",
          "why": "시계가 있으면 no-clock 후보가 아니다"
        },
        {
          "id": "bs-guard-large",
          "scope": "json",
          "json_path": "value",
          "value_regex": "^(3[2-9][0-9]{3}|[4-9][0-9]{4}|[1-9][0-9]{5,})$",
          "why": "32,000 이상은 작지 않다"
        }
      ]
    },
    {
      "rule_id": "reasoning-scaffold",
      "title_ko": "추론 스캐폴드",
      "anti_pattern_en": "Reasoning scaffolds",
      "detector": "line_regex",
      "unit": "line",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "사고 과정 서술 요구를 지우고, 필요하면 모델의 네이티브 사고/effort를 쓰세요.",
      "prior": {
        "label": "no numeric prior — 정성 지침만, 자체 eval 필요",
        "cost_delta_pct": null,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Reasoning scaffolds"
      },
      "patterns": [
        {
          "id": "rs-tag",
          "regex": "</?(scratchpad|thinking|thought|reasoning)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "rs-step-en",
          "regex": "\\bthink\\s+step[- ]by[- ]step\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "rs-step-ko",
          "regex": "(단계별로|차근차근|한\\s*단계씩)\\s*(생각|추론|풀어)",
          "flags": []
        },
        {
          "id": "rs-first-ko",
          "regex": "(추론|사고|생각)\\s*(과정|내용)을?\\s*(먼저|우선)\\s*(작성|써|정리)",
          "flags": []
        },
        {
          "id": "rs-first-en",
          "regex": "\\b(reason|think)\\s+(first|before\\s+answering)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "rs-cot",
          "regex": "\\bchain[- ]of[- ]thought\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "rs-show-work",
          "regex": "\\bshow\\s+your\\s+(work|reasoning)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "rs-brainstorm",
          "regex": "(브레인스토밍|brainstorm)\\s*(을|를)?\\s*(먼저|태그|안에서)",
          "flags": [
            "i"
          ]
        }
      ],
      "guards": [
        {
          "id": "rs-guard-output",
          "scope": "paragraph",
          "regex": "(사용자에게|output|출력|보여|report|설명|교육|teaching)",
          "why": "산출물이 목적이면 스캐폴드가 아니다"
        },
        {
          "id": "rs-guard-audit",
          "scope": "paragraph",
          "regex": "(로그|audit|감사|디버깅|debug|trace)",
          "why": "감사 추적은 유지"
        },
        {
          "id": "rs-guard-negation",
          "scope": "line",
          "regex": "(하지\\s*마|금지|no\\s+need|필요\\s*없)",
          "why": "금지 문장"
        },
        {
          "id": "rs-guard-native",
          "scope": "file",
          "regex": "(extended_thinking|thinking\\s*[:=]\\s*[\\{\"])",
          "why": "네이티브 사고 설정은 스캐폴드가 아니다"
        },
        {
          "id": "rs-guard-format",
          "scope": "paragraph",
          "regex": "(예시|example)\\s*(형식|format)",
          "why": "형식 예시는 스캐폴드가 아니다"
        }
      ]
    },
    {
      "rule_id": "booster",
      "title_ko": "부스터",
      "anti_pattern_en": "Boosters",
      "detector": "line_regex",
      "unit": "line",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "강조어를 지우고, 강조하려는 행동을 완료 기준·예시·effort 설정으로 바꾸세요.",
      "prior": {
        "label": "illustrative prior — 자체 eval 필요",
        "cost_delta_pct": 11.0,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Boosters"
      },
      "patterns": [
        {
          "id": "bo-en-cap",
          "regex": "\\b(IMPORTANT|CRITICAL|MUST|NEVER|ALWAYS|ESSENTIAL)\\b",
          "flags": []
        },
        {
          "id": "bo-ko-strong",
          "regex": "\\b(절대|반드시|무조건|꼭)\\s*[^\\n]{0,12}(해야|하세요|한다|하라|해라|합니다|하십시오|하는\\s*것)",
          "flags": []
        },
        {
          "id": "bo-meta-ko",
          "regex": "(매우|아주|정말)\\s*(중요|신경|주의)",
          "flags": []
        },
        {
          "id": "bo-meta-en",
          "regex": "\\b(very|extremely|really)\\s+(important|critical)\\b",
          "flags": [
            "i"
          ]
        },
        {
          "id": "bo-exclaim",
          "regex": "!{2,}",
          "flags": []
        },
        {
          "id": "bo-emoji",
          "regex": "(🚨|❗|⚠️)",
          "flags": []
        },
        {
          "id": "bo-caps-word",
          "regex": "\\b[A-Z]{4,}\\b",
          "flags": [],
          "note": "대문자 비율과 함께 판정"
        },
        {
          "id": "bo-caps-phrase",
          "regex": "\\b[A-Z]{4,}(\\s+[A-Z]{4,}){1,3}\\b",
          "flags": [],
          "note": "대문자 구"
        },
        {
          "id": "bo-consequence",
          "regex": "(어기면|위반하면|실패하면)\\s*(즉시|바로|큰일)",
          "flags": []
        }
      ],
      "guards": [
        {
          "id": "bo-guard-destructive",
          "scope": "sentence",
          "regex": "(하지\\s*마|금지|never|do\\s+not|don't)\\s*.{0,30}(삭제|지우|rm\\s+-rf|force|push|commit|--no-verify|배포)",
          "why": "파괴적 행동 금지"
        },
        {
          "id": "bo-guard-secret",
          "scope": "paragraph",
          "regex": "(secret|credential|token|password|개인정보|\\.env|api[_\\s-]?key)",
          "why": "시크릿·개인정보 경계"
        },
        {
          "id": "bo-guard-permission",
          "scope": "paragraph",
          "regex": "(permission|권한|deny|allow|승인|sandbox|격리)",
          "why": "권한 경계"
        },
        {
          "id": "bo-guard-format",
          "scope": "line",
          "regex": "(형식|format|schema|JSON|출력\\s*형식)",
          "why": "출력 계약은 강조가 아니라 계약"
        },
        {
          "id": "bo-guard-verifycmd",
          "scope": "file",
          "regex": "(verify_command|completion_criteria)",
          "why": "측정 가능한 완료 기준"
        },
        {
          "id": "bo-guard-negation",
          "scope": "sentence",
          "regex": "(반드시|절대|꼭|무조건)\\s*.{0,10}(하지\\s*는?\\s*말|하지\\s*않|는\\s*아니|no\\s+need)",
          "why": "부정문은 강조가 아니다"
        }
      ],
      "params": {
        "supporting_signals": [
          "bo-caps-word"
        ]
      }
    },
    {
      "rule_id": "narrow-overlap",
      "title_ko": "겹치는 좁은 도구",
      "anti_pattern_en": "Narrow tools",
      "detector": "tool_descriptions",
      "unit": "tool-list",
      "confidence_ceiling": "high",
      "recommendation": "rewrite",
      "min_signals": 1,
      "advice": "두 도구를 하나의 일반 도구로 합치거나, 한쪽을 경계 도구로 남기고 다른 쪽을 지우세요. 경계를 강제하는 도구는 지우지 마세요.",
      "prior": {
        "label": "no numeric prior — 정성 지침만, 자체 eval 필요",
        "cost_delta_pct": null,
        "quality": null,
        "source": "claude.dev 2026-12-08 §Narrow tools"
      },
      "params": {
        "keys": [
          "tools",
          "functions"
        ],
        "min_chars": 40,
        "medium": 0.75,
        "high": 0.85,
        "max_tools": 200,
        "max_desc_chars": 1000,
        "max_pairs": 10000
      },
      "patterns": [
        {
          "id": "no-tools",
          "regex": "$^",
          "flags": [],
          "note": "tools 배열"
        },
        {
          "id": "no-functions",
          "regex": "$^",
          "flags": [],
          "note": "functions 배열"
        }
      ],
      "guards": [
        {
          "id": "no-guard-boundary",
          "scope": "line",
          "regex": "(only|not\\s+for|오직|만\\s*(허용|가능)|금지|경계|deny|read-only|읽기\\s*전용|권한)",
          "why": "경계 도구는 유지"
        },
        {
          "id": "no-guard-distinct-io",
          "scope": "json",
          "structural": true,
          "why": "두 도구의 input/output/returns 스키마가 실제로 다르면 다른 일을 한다(탐지기가 extra['io_differs']로 판정). v1.0의 정규식 . 은 input 키가 있는 모든 도구 정의를 억제해 이 규칙을 사실상 껐다"
        },
        {
          "id": "no-guard-deprecated",
          "scope": "line",
          "regex": "(deprecated|사용하지\\s*마|legacy)",
          "why": "별도 정리 대상"
        }
      ]
    }
  ]
}
```

> **주의**: `pcr-hook-wild`, `no-tools`, `no-functions`의 `"$^"`는 “정규식으로는 매칭하지 않고 구조 탐지기가 처리한다”는 자리표시자다. `line_regex` 규칙의 패턴은 이 자리표시자를 쓰지 않는다(구조 탐지기 전용 규칙만). `load_rules`는 `detector ∈ {json_hooks, tool_descriptions, json_budget}`이고 `regex == "$^"`인 패턴을 **구조 신호**로 표시하고 정규식 컴파일을 건너뛴다(테스트 P07).

---

## 부록 C. 원장 스키마 요약 (ER)

```
meta(key)                          ← schema_version, tool_version, root, rules_hash, last_scan_*
  │
  └(root 고정: 원장 1개 = 루트 1개)

runs(run_id) ──1:N── findings(first_run_id, last_run_id)
  │                      │
  │                      └──1:N── decisions(finding_id)
  │                                   └──supersedes_id──►decisions(decision_id)  (같은 finding 안)
  │
  └──1:N── trace_summaries(run_id)

audit_events(id)  ← 모든 변경의 append-only 기록(prev_hash→hash 체인)
```

### 불변식 (테스트가 단언)

| # | 불변식 |
|---|---|
| I1 | 모든 `findings.file_path`는 `/` 구분 상대경로이고 `..`·절대·`\`가 없다 |
| I2 | `finding_id == sha256(rule_id + "\|" + normalized_snippet + "\|" + rel_path)[:16]` |
| I3 | `findings.snippet_hash == sha256(normalized_snippet)` |
| I4 | 최신 결정은 finding당 정확히 1개(체인에 분기 없음) |
| I5 | `remove` 결정은 `eval_before/after/delta/verdict`가 모두 non-NULL |
| I6 | `removed` finding에 `defer`/`remove` 결정이 추가되지 않는다 |
| I7 | 모든 상태 변경 트랜잭션에 `audit_events` 1건 이상이 같은 트랜잭션으로 들어간다 |
| I8 | `audit_events`·`decisions`는 `UPDATE`/`DELETE` 불가(트리거 4개) |
| I9 | `gate.exit_code ∈ {0,10,20}`이고 `verdict`와 일치 |
| I10 | `report --no-timestamp`는 같은 원장에 대해 바이트 동일 |
| I11 | `scan`은 스캔 대상 트리에 쓰지 않는다(쓰기 API 없음) |
| I12 | 라이브러리 코드에 `eval`/`exec`/`subprocess`/네트워크 호출 0 |
| I13 | `trace_summaries.duplicate_calls ≤ calls_with_hash`, `per_call_reviews ≤ reviews` |
| I14 | `findings.stale_since`가 있으면 게이트 계산에서 제외 |
| I15 | `audit_events.hash == sha256(concat(len(v)+":"+v for v in (CHAIN_VERSION, prev_hash, run_id or "", event_type, subject_id, created_at, payload_json)))` |
| I16 | 최신 결정 행의 `decision_digest()`(13필드 + eval blob 3개 sha256)가 `audit_events`의 `decision` payload `decision_digest`와 같다 |
| I17 | `remove` 결정의 `eval_delta_json`은 저장된 before/after로 재계산한 `compare_evals` 정규화 JSON과 바이트 동일하다 |
| I18 | `snippet_preview == sanitize_preview(snippet)`이고 `len(...) <= 120` |

---

## 부록 D. 구현자 체크리스트 (한 장)

- [ ] `errors.py`의 종료 코드 5개 + 130, 예외 6개 — 다른 곳에 표 없음
- [ ] `models.py`는 패키지 import 0, `Policy` 하나로 옵션 전달
- [ ] DDL 6표 + 트리거 4개(`audit` 2 + `decisions` 2) + 인덱스 5개, `decide remove` CHECK
- [ ] `append_audit`의 preimage 형식이 문서와 **바이트 동일**
- [ ] `patterns.json` 8규칙 57패턴 38가드, 안전 검사 통과
- [ ] `make_finding_id`가 **스팬 전문**으로 계산(절단 전)
- [ ] 가드 억제 시 finding 미생성 + `guards_suppressed` 계상
- [ ] 좋은 하네스 0건(§5.8 E1~E16)
- [ ] `gate`가 `scanner`를 import하지 않음
- [ ] `decide`가 eval 없이 remove를 거부(5중)
- [ ] `report` 원자적 쓰기 + `--no-timestamp` 결정성
- [ ] `doctor` 어휘 `PASS/WARN/FAIL/SKIP` 한 벌
- [ ] `selftest`가 사용자 파일을 건드리지 않음
- [ ] 349 테스트, Linux·Windows
- [ ] **v1.1** `_StrEnum`(`str(Verdict.PASS) == "PASS"`) + `gate_exit`가 `.value`로 매핑
- [ ] **v1.1** `ha-chain/2`(길이 프레임+`run_id`), `meta.chain_version`, `decision_digest`(eval 포함)
- [ ] **v1.1** `decisions` UPDATE/DELETE 트리거 2개, `remove`의 `eval_verdict` CHECK
- [ ] **v1.1** `GLOBAL_GUARDS` 6개 + `params.requires` + `Pattern.min_occurrences`
- [ ] **v1.1** `sanitize_preview`(순서 고정·사후 절단) + text/md/json 렌더 경계
- [ ] **v1.1** `mark_stale(scanned_paths=…)` — 부분 스캔이 stale을 만들지 않음
- [ ] **v1.1** `--db` 링크 거부·`db_identity`, `ignore_hash`, `synchronous=FULL`
- [ ] **v1.1** `narrow-overlap` 예산(`max_tools`/`max_desc_chars`/`max_pairs`/`quick_ratio`) + `pairs_skipped`
- [ ] **v1.1** 서브파서 `--db/--root/--rules`가 `SUPPRESS`(부록 A CI 명령이 실제로 `$db`를 쓰는지 CL19)

