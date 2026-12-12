# cc-fire-bridge 구현 계획 (v1.1 — 적대적 감사 반영 확정 계약)

> **v1.1 변경 요약**(v1.0 → v1.1): 적대적 감사를 **문서 읽기만으로 하지 않고** DDL 실행·이웃 도구 실호출·정규식/리다크션 실측으로 돌렸다. 결과 **CRITICAL 4 · HIGH 10 · MEDIUM 21 · LOW 12**. 대표 결함: ① `transition()` 시그니처에 `finished_ms`가 없어 **DDL CHECK 때문에 종결 전이가 원리적으로 불가능**(A-C1) ② `approve`가 `mode`를 모른 채 프롬프트 해시를 만들어 **금지 태그 작업의 승인이 항상 `G007`**(A-C2) ③ `budgetctl` 멱등키를 재사용해 **실패 후 재시도가 `BC-D005`로 차단**(A-C3) ④ `run-journal` 연동이 `start`·리스 토큰을 몰라 **`journal.required=true`면 모든 fire가 `G014`**(A-C4). 실측(v1.1): 테이블 **8** · 뷰 **3** · 인덱스 **10** · 트리거 **20** · 오류 코드 **78** · 경고 **37** · 테스트 **386**. 감사 근거·재현 명령·조치 위치는 **부록 F**에 전부 있다.
>
> **v1.0을 읽던 구현자는 §0.5 D15~D29, §6.1(`pre_hashes_json`·`immutability_guard`), §6.4(트리거 20), §7.2(`approve --mode`), §7.4(예산 키 salt·TTL 클램프), §7.7(journal 4단계), §13.4·§13.5(exit 열)를 먼저 확인한다.** v1.1은 v1.0의 구조를 버리지 않았고, **실행 불가 지점과 모순을 없앤 판본**이다.
>
> **한 줄**: control-room 작업 한 건을 Claude Code 실행기(로컬 headless `claude -p` / 클라우드 `POST /v1/claude_code/routines/{id}/fire`)에 연결하고, **무엇이 실제로 돌았는지**를 `evidence.json`·비용·멱등키·승인 게이트로 SQLite WAL 원장에 남기는 독립 CLI.
>
> **읽는 순서**: 구현자는 §0.4(원칙) → §2(상태) → §3(파일 계약) → §4(TOML) → §5(시그니처) → §6(DDL) → §7~§11(알고리즘) → §12(CLI) → §13(오류) → §17(테스트) → §18(순서) 순으로 읽고, 나머지는 해당 절만 찾아본다.
>
> **이 문서 밖은 없다**: 구현 중 이 문서와 코드가 갈라지면 **문서가 아니라 코드가 틀린 것**으로 본다. 문서를 고쳐야 한다고 판단하면 `docs/PLAN.md`에 개정 대장(§0.9)과 감사 기록(부록 F)을 남기고 버전을 올린다. 감사 지적은 `A-<severity><nn>`(예: `A-H3`), 확정 답은 `D15~D29`로 연결한다.

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일 (보장 목록)

`cc-fire-bridge`(이하 **브리지**)는 다음을 **보장한다**. 보장은 "코드가 그렇게 되어 있다"가 아니라 **테스트가 그렇게 확인한다**는 뜻이다(§17).

1. **한 작업 = 한 시도(attempt) = 한 행**: 작업 하나를 실행기에 넘길 때마다 `attempts` 행 1개가 생기고, 그 행은 6개 상태(`planned`/`fired`/`collected`/`unconfirmed`/`failed`/`blocked`) 중 하나이며, 상태 변경은 모두 `audit_events` 해시 체인에 남는다.
2. **거절은 호출 전에, 기록과 함께**: 금지 태그·승인 해시·research preview·시간당 상한·예산 게이트·중복 멱등키는 **실행기 호출 전에** 검사하고, 정책 거절이면 `attempts.status='blocked'` + `error_code` + `audit_events` + `evidence.json`을 남긴다(입력 오류와 중복 거절은 행을 만들지 않는다, D8).
3. **돈은 정수로**: 비용은 `microUSD` 정수(`1 USD = 1_000_000`)로만 저장한다. `total_cost_usd`(부동소수점 JSON)는 `Decimal`로 파싱해 정수로 변환하며, `float` 산술은 코드 어디에도 없다(§5.5).
4. **같은 일은 두 번 시키지 않는다**: 멱등키 `sha256`이 살아 있는 동안(`planned`/`fired`/`collected`/`unconfirmed`) 같은 작업·같은 저장소 HEAD의 재실행은 `CFB-G011`로 막힌다. **`unconfirmed`는 특히 재실행 금지**다 — 결과를 모르는 호출을 다시 걸면 이중 실행이 된다.
5. **모르는 것은 모른다고 남긴다**: 응답을 못 받았거나 N분 안에 증거가 없으면 `unconfirmed`로 전이하고, `evidence.json`에 `"status":"unconfirmed"`와 `"cost_source":"unknown"`을 적는다. 자동으로 `failed`나 `collected`로 접지 않는다.
6. **증거는 밖으로 나갈 수 있는 형태**: `evidence.json`은 비밀값 리다크션·제어문자/OSC 52 중화를 마친 뒤에만 기록되고, 기록 직전에 `assert_redacted()`가 다시 검사한다.
7. **원장은 변조 흔적을 남긴다**: `audit_events`는 append-only(트리거) + `prev_hash` 체인이며 `verify_chain`이 끊긴 지점을 찾는다. 체인 꼬리 절단은 원장 밖 `chain.anchor` 파일이 잡는다. **`INSERT OR REPLACE` 우회는 연결 PRAGMA와 무관하게** `immutability_guard` 표가 막는다(§6.4, A-H1). 작업 스냅샷(`tasks`)도 예외가 아니다.
8. **결정성**: 같은 입력(`bridge.toml`+`task.json`+저장소 HEAD)이면 프롬프트·프롬프트 해시·멱등키가 플랫폼과 무관하게 같다. `plan`의 출력은 같은 입력에서 바이트 단위로 같다(시각 필드 제외).
9. **실행기는 갈아 끼울 수 있다**: 로컬 `claude`든 클라우드 `/fire`든 브리지의 계약(`task.json` → `evidence.json`)은 같다. `mode`만 다르다.
10. **자격증명은 파일에 없다**: 설정에는 **환경변수 이름만** 있고, 값은 프로세스 환경에서 읽어 메모리에서만 쓴다. 원장·증거·로그·오류 메시지 어디에도 값이 남지 않는다(테스트가 환경값을 심어 확인한다, §17 `hd`).

### 0.2 하지 않는 일 (명시적 비범위)

| 하지 않는다 | 이유 / 대신 |
|---|---|
| `control-room` 저장소 코드·설정·원장을 읽거나 쓰기 | 다른 에이전트 소관(2026-12-03 사용자 지시). 브리지는 **파일 계약 3개**(`bridge.toml`, `task.json`, `evidence.json`)만 정의하고, `repo.path`는 **읽기만** 한다(HEAD·수용 기준 검사). 쓰기는 실행기(`claude`)가 한다. |
| 프롬프트의 "의도"를 자연어로 판정해 금지 태그를 자동 부여 | 태그는 `task.json`의 선언이다. 어휘 스캔은 **경고**(`CFB-W002`)만 낸다. 오탐으로 정상 작업을 막지 않고, 미탐을 "안전"으로 오해하지도 않게 한다. |
| 클라우드 세션의 **진행률·대화 내용** 수집 | `/fire`는 세션 ID·URL을 준다. 본문 수집은 미검증 엔드포인트에 의존하므로 기본은 `--from-file`(사람이 내려받은 증거), `--fetch`는 실험 플래그다(§0.7). |
| 자동 승인 | 승인 해시는 `cfb approve`를 **사람이 실행**해야 원장에 생긴다. 브리지는 해시를 만들어 주지 않는다. |
| 재시도 폭주·서킷 브레이커 | 재시도는 `circuit-guard` 소관이다. 브리지는 **POST를 재시도하지 않는다**(비멱등). 429·5xx는 상태로 남기고 사람이 판단한다. |
| 예산 원장의 재구현 | 금액·창·쿨다운·킬 스위치는 `budgetctl`이 정본이다. 브리지는 `gate`/`settle`/`void`만 부른다(§7.4). |
| GitHub·PR·CI 조작 | 실행기가 하는 일이다. 브리지는 결과만 판정한다. |
| Windows 서비스/스케줄러 등록 | `cron-guard` 소관. 브리지는 한 번 불리는 CLI다. |
| 종료 코드를 타 도구 규약에 맞추기 | 브리지의 종료 코드는 **자기 계약**(0 ok·1 경고/실패·2 거절·3 사용법·4 불가·5 무결성·6 내부)이다. `cron-guard wrap`·`circuit-guard run`은 **2를 실패로 센다**(§1.8.1). 이 충돌은 브리지가 코드를 바꾸지 않고, 감싸는 쪽에서 한 줄로 변환한다. |

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **작업(task)** | `task.json` 한 개. `task_id`로 식별되고, 프롬프트·수용 기준·금지 태그·비용 상한을 담는다. |
| **시도(attempt)** | 작업을 실행기에 한 번 넘기는 단위. `attempt_id = "att-" + 20 hex`. 작업당 `attempt_seq`가 1부터 증가한다. |
| **멱등키(idem_key)** | 같은 작업을 같은 저장소 상태에서 두 번 넘기지 않기 위한 `sha256` 64 hex. 정의는 §8.1. |
| **모드(mode)** | `local`(로컬 headless subprocess) 또는 `cloud`(`/fire` POST). |
| **증거(evidence)** | `evidence.json` 1개. 시도의 결말·비용·세션·수용 기준 판정·리다크션 통계를 담는다. control-room이 읽는 유일한 출력 계약이다. |
| **미확인(unconfirmed)** | "실행됐는지 모른다". 재실행 금지. 사람의 `reconcile --resolve` 또는 늦은 `collect`로만 종결된다. |
| **승인 해시(approval_hash)** | 금지 태그 작업을 사람이 승인했다는 증표. `cfb approve`가 원장에 만들고, `fire --approval-hash`가 그 행을 찾아 대조한다(§7.2). |
| **게이트(gate)** | 실행 전 검사 12단계(G0~G11, §7.1). 하나라도 거절하면 호출하지 않는다(fail-closed). |
| **봉투(envelope)** | CLI가 stdout에 내는 JSON 1개. `{"ok":bool,"command":str,"data":{...},"error":{...},"warnings":[...]}`. |
| **원장 루트(root)** | `bridge.toml`이 가리키는 `repo.path`(저장소). 원장은 루트별로 하나이고, `root_id`로 묶인다. |
| **microUSD** | `1 USD = 1_000_000 microUSD`. 정수. 이 도구의 유일한 화폐 단위. |

### 0.4 설계 원칙 10개

1. **호출 전 fail-closed, 호출 후 fail-visible.** 막을 수 있는 것은 다 막고, 막지 못한 것은 반드시 보이게 남긴다. "아마 됐을 것"은 없다.
2. **모르는 것을 성공으로 접지 않는다.** 응답 없음 = `unconfirmed`. 종료 코드 0 = 성공이 아니라 "실행기가 0으로 끝났다"일 뿐이고, 수용 기준은 따로 판정한다.
3. **한 번의 외부 호출 = 한 행 + 한 이벤트 + 한 증거.** 셋 중 하나라도 못 쓰면 호출하지 않거나(전), 호출 사실을 `unconfirmed`로 남긴다(후).
4. **표준 라이브러리만, 3.10+.** `tomllib`(3.11+)도 쓰지 않는다 — 자체 TOML 부분집합 파서(§4). 네트워크는 클라우드 모드에서만, 타임아웃 필수.
5. **경로는 봉인한다.** 입력은 `resolve_input`, 출력은 `check_out_path`. 링크/정션은 쓰지도 읽지도 않는다(§15.4).
6. **비밀값은 3중으로 막는다.** ① 설정에는 이름만 ② 기록 직전 리다크션 ③ 출력 직전 새니타이즈(§15.2).
7. **플랫폼은 둘 다 1급.** Windows와 Linux에서 같은 바이트·같은 종료 코드·같은 JSON. `newline="\n"`, `pathlib`, 8.3 단축명 정규화(§16).
8. **원장은 정본, 보고서는 파생.** `report`는 `evidence.json`을 읽지 않고 원장에서 계산한다(파일 스캔 없음). 증거 파일은 밖으로 내보내는 사본이다.
9. **되돌릴 수 없는 것을 도구가 대신 결정하지 않는다.** 승인·재실행·미확인 종결은 사람의 입력(해시·`--reason`·`--resolve`)이 있어야만 진행된다.
10. **이웃 도구를 대체하지 않는다.** 예산=`budgetctl`, 실행 일지=`run-journal`, 서킷=`circuit-guard`, 예약=`cron-guard`. 브리지는 **연결**만 한다(§1.8).

### 0.5 확정 결정 (ADR-lite)

| # | 결정 | 이유 | 감수하는 것 |
|---|---|---|---|
| D1 | 상태는 브리프의 6개로 고정하고, `planned`를 **fire 진입 직후·호출 전**에 쓴다 | 삽입 후 호출 전에 프로세스가 죽는 창을 남기지 않기 위해. 크래시 복구 시 `planned`가 보인다 | `plan`(dry-run)은 원장에 행을 만들지 않는다. `planned`는 "실행을 승인하고 예약까지 마친 상태"다 |
| D2 | `approve` 서브커맨드를 둔다 | `--approval-hash`가 임의 문자열이면 게이트가 아니다. 해시는 원장 행(사유·만료·1회용)을 가리켜야 한다 | 승인은 사람이 CLI를 실행해야 생긴다(자동 승인 없음) |
| D3 | 멱등키에 `mode`를 포함한다. 단, **다른 모드에서 같은 내용을 이미 돌렸으면 경고**(`CFB-W012`) | local→cloud 전환은 다른 실행기이므로 "중복"이라 부르지 않되, 같은 일을 두 번 시키는 것은 보이게 한다 | 모드 간 중복은 막지 않고 경고만 한다 |
| D4 | 화폐는 `microUSD` 정수, 파싱은 `Decimal`(`json.loads(parse_float=Decimal)`) | `float` 왕복에서 0.1µUSD가 사라지는 것을 막는다 | `total_cost_usd`의 7자리 이하 소수는 **반올림**하고 `CFB-W018`을 남긴다 |
| D5 | `budgetctl`은 **subprocess + `--json`** 으로만 부른다 | 원장 스키마 결합을 피하고, 예산 로직을 복제하지 않는다 | `budgetctl`이 없으면 **fire 불가**(fail-closed, `CFB-G001`). `plan`은 경고만 |
| D6 | 클라우드 수집은 기본 `--from-file`, `--fetch`는 미검증 실험 플래그 | `/fire` 응답 외 엔드포인트는 문서로 확인하지 못했다(§0.7) | `--fetch`는 설정 `allow_insecure_loopback`과 무관하게 `research_preview` 동의를 요구한다 |
| D7 | `unconfirmed`는 자동 종결하지 않는다 | 결과 미상 호출의 자동 종결은 이중 실행 또는 비용 누락을 만든다 | 사람이 `reconcile --resolve --as collected\|failed --reason`으로만 닫는다 |
| D8 | **정책 거절**은 `blocked` 행을 남기고, **중복(G011)·입력오류**는 행을 만들지 않는다 | 거절 사유를 증거로 남기되, 같은 중복 시도가 원장을 부풀리지 않게 | `blocked` 행도 `evidence.json`을 쓴다 |
| D9 | TOML은 자체 부분집합 파서(3.10 호환) | `tomllib`은 3.11+. 외부 패키지 0 | 지원 문법이 좁다(§4). 넓은 TOML은 `CFB-E102` |
| D10 | 모든 종결 시도(`blocked`/`failed`/`collected`/`unconfirmed`)는 `evidence.json`을 갖는다 | control-room이 "돌았는지"를 한 파일로 답할 수 있어야 한다 | 거절도 파일을 만든다(쓰기 실패 시 `CFB-X012`) |
| D11 | 시각은 **정수 epoch milliseconds**(UTC). 표시용 ISO-8601은 파생 | 원장 비교·정렬이 문자열 시간대에 흔들리지 않게 | 사람이 읽을 때는 `at` 필드(ISO)를 함께 낸다 |
| D12 | stdout은 **JSON 봉투 1개**(`--json` 없이도 사람용 요약 + `--json`은 봉투만) | 기존 도구 관례. 파이프 소비자가 깨지지 않게 | 진행 로그는 stderr로만 |
| D13 | 클라우드는 `https`만. `http`는 **loopback + `allow_insecure_loopback=true`** 일 때만 | 테스트 서버를 위해 예외를 두되, 원격 평문 전송은 막는다 | 설정 실수로 http 원격을 쓰면 `CFB-E109` |
| D14 | `--again`(재실행 강제)은 `--reason` 필수, `unconfirmed`에는 불가 | 사람이 "같은 것을 다시" 하려는 경우를 막지 않되, 모르는 결과는 절대 재실행하지 않는다 | `collected` 뒤 재실행은 이중 지출이 될 수 있음 — 경고 `CFB-W013` |
| D15 | 종결 전이는 **`finished_ms`를 명시**한다(`transition(..., finished_ms=)`) | DDL CHECK가 종결 상태에 `finished_ms NOT NULL`을 요구하는데 v1.0 시그니처에는 인자가 없어 **collect가 원리적으로 실패**했다(A-C1) | 호출자가 실행 종료 시각(로컬)·`now`(해석)을 넣는다 |
| D16 | `attempts`·`approvals`·`tasks`의 REPLACE 차단은 **`immutability_guard` 표**로 한다 | `recursive_triggers`는 **연결 지역** 설정이라 sqlite3 CLI 기본값(OFF)에서 `INSERT OR REPLACE`가 통과했다(A-H1 실측) | 표 1개·트리거 8개가 늘어난다(총 20) |
| D17 | 예산 원장 멱등키는 **시도별 salt**: `sha256("cfb-budget/1" + idem_key + ":" + attempt_id)` | `budgetctl`은 정산된 멱등키 재사용을 `BC-D005`로 거절한다. cfb의 "failed 뒤 같은 키 재시도"가 원리적으로 막혔다(A-C3 실측) | 같은 논리 시도라도 예산 원장에는 새 예약이 생긴다(그게 맞다) |
| D18 | `budgetctl` 종료/코드 **전수 매핑** + TTL **86400 클램프** | exit 1(단가 미등록 `BC-E201`·TTL `BC-U005`)을 `G001`로 뭉개면 원인이 사라지고, `timeout+120`이 86400을 넘으면 fire가 이유 없이 막혔다(A-H2) | 게이트 코드 2개 추가(G015·G016) |
| D19 | `approve`는 **`fire`와 같은 mode 해석**을 쓰고 digest에 `mode`를 넣는다 | 프롬프트에 `모드:` 줄이 있어 mode가 다르면 해시가 달라진다 → v1.0 `approve`(mode 없음)는 금지 태그 작업에서 **항상 `G007`**(A-C2) | 승인은 모드별로 하나씩 |
| D20 | run-journal 연동은 **4단계**(`start`→`step`→`intent`→`complete`), 키는 **시도별**(`--key`), 토큰은 `step --json`의 `lease_token` | `start` 없으면 exit 5, 토큰 대신 idem_key를 주면 exit 13, 같은 키 재사용은 exit 14로 죽는다(A-C4 실측) | journal이 켜지면 서브프로세스가 1회 늘어난다 |
| D21 | `pre_hashes`를 **원장**(`attempts.pre_hashes_json`)에 저장한다 | v1.0은 로컬 `meta.json`에만 두어 **클라우드에서 `file_changed`가 항상 `unverified`**(A-H3) | 행이 커진다(≤ 20 KB) |
| D22 | `X*` 오류의 exit는 "시도가 없을 때 단독으로 나갈 때의 값"이고, 시도가 있으면 **상태 기반 종료 코드**가 우선 | v1.0은 blocked(X002) exit 2와 §13.5의 exit 열 미기재가 모순(A-H4) | §13.4·§13.5에 exit 열을 채우고 규칙을 명시 |
| D23 | 수용 기준 `grep`에 **시간 예산**(파일당 2초·전체 30초) | ReDoS 휴리스틱은 교대 중첩(`(a\|a)+`)을 못 잡는다. 남은 위험을 시간으로 끊는다(A-M9) | 초과 시 그 항목 `unverified` + `W032` |
| D24 | `latest.json` = **불변 증거 사본 + 원장 오버레이** | `attempts`에 캡처 해시·발췌가 없어 "원장에서 계산"이 불가능했다(A-H5) | 증거 파일이 없으면 `W033` + 원장 필드만 |
| D25 | `config` 로드 → `actor` 결정 → 디스패치. `doctor`·`selftest`는 **설정 실패에도 실행** | v1.0 순서는 actor가 config를 먼저 참조하고, 깨진 설정에서 doctor가 exit 3으로 죽어 진단이 불가능(A-H6) | doctor D02가 FAIL로 보고 |
| D26 | `session_url`은 **scheme+host+path만** 저장(쿼리·프래그먼트 제거), 리다크션 어휘에 `access_token`·`refresh_token`·`SECRET_*`를 추가 | v1.0 `generic_kv`는 밑줄 앞에서 `\b`가 서지 않아 `access_token=…`을 **못 지웠다**(A-H7 실측) | URL의 서명 파라미터가 사라진다(재현에는 세션 ID로 충분) |
| D27 | `init`의 DDL은 **`BEGIN IMMEDIATE` 안에서 문장별 실행**(`executescript` 금지) | `executescript`는 암묵 COMMIT — 반쪽 스키마가 남는다(budgetctl이 같은 이유로 문장별 실행) | 문장 약 30개 순회 |
| D28 | `--again`/`--reason` 규칙은 **`U002`(함께 못 씀)·`U009`(사유 없음)** 둘로 고정 | v1.0은 같은 경우를 `U002`와 `U009`로 두 번 적었다(A-M12) | — |
| D29 | 감사 기록을 **부록 F**에 남기고, 모든 지적에 재현 명령과 수정 위치를 붙인다 | 다음 구현자가 "왜 이렇게 바뀌었나"를 추적할 수 있어야 한다 | 문서가 길어진다 |

### 0.6 원문·brief와 갈라지는 지점 (모두 의도적)

| 원문/brief | 이 계획 | 이유 |
|---|---|---|
| 가이드 3.2: `plan` = dry-run | `plan`은 **원장에 아무것도 쓰지 않는다**(D1). `planned` 상태는 `fire`가 쓴다 | dry-run이 원장을 오염시키면 "몇 번 계획했나"가 의미를 잃는다 |
| 가이드 3.2: CLI 6개 | 11개: `init`/`plan`/`fire`/`collect`/`reconcile`/`report`/`status`/`selftest`/`doctor`/`version` + **`approve`** | D2. `--approval-hash`를 실체 있게 만들기 위해 |
| brief: `evidence.json`의 `status` 6개 | 그대로. 단 `blocked`도 증거를 쓴다(D10) | 거절이 "안 돌았다"의 증거다 |
| 가이드: "budgetctl 원장에 비용 적재" | `gate`(예약) → `settle`/`void`. **예약 없이는 fire 없음** | 이중 지출·누락 회계 방지 |
| 가이드: `run-journal` 3줄 | **선택 기능**(기본 off, `[journal] required=false`). 실제로는 **4단계**다(`start`가 빠지면 exit 5) | 없어도 동작해야 한다. 있으면 이중 발신 차단이 한 겹 늘어난다(§7.7·A-C4) |
| 가이드: "PLAN 약 1,400줄" | 이 문서는 그보다 길다 | DDL 전문·시그니처·테스트 386개를 모두 적어 "Sonnet급이 코드만 짜면 되는" 수준을 맞추기 위해 |
| brief: `token_env` | 그대로. `[executor.cloud] token_env` 하나 | 로컬 모드는 `claude` 자체 인증을 쓴다 |

### 0.7 미확인·가정 (추측 금지 원칙에 따라 남김)

아래는 **공식 문서로 확인하지 못한 것**이다. 코드는 이 가정을 `ASSUMPTIONS` 상수로 모으고, 가정에 기대는 출력에는 경고를 붙인다.

| # | 가정 | 확인 방법 | 틀렸을 때 |
|---|---|---|---|
| A1 | `POST {base_url}/v1/claude_code/routines/{routine_id}/fire`의 본문은 `{"prompt": str, "metadata": {...}}`를 받고, 응답 JSON에 `session_id`(또는 `id`)·`session_url`(또는 `url`)이 있다 | 실제 응답 1회(Pro 계정)로 확인 | `CFB-X009`로 실패하고 `unconfirmed`(2xx면 실행됐을 수 있음). 본문 키는 `[executor.cloud] body_extra_json`으로 보정 가능하게 둔다 |
| A2 | 세션 상태 조회 엔드포인트(`GET .../sessions/{id}`)의 경로·필드 | 미확인 | `--fetch`가 `CFB-X009`. 기본 경로(`--from-file`)는 영향 없음 |
| A3 | `claude -p --output-format json`의 출력은 **stdout 마지막 줄에 완결된 JSON 1개**이고, 키에 `type`/`subtype`/`is_error`/`result`/`session_id`/`total_cost_usd`/`num_turns`/`duration_ms`가 있다 | 로컬에서 1회 실행해 확인 | 파서는 "마지막 JSON 객체" 규칙이라 부분적으로는 견딘다. 필드가 없으면 `cost_source=unknown` + `CFB-W003` |
| A4 | `claude -p`가 프롬프트를 **stdin**에서 읽는다(인자 없이) | 로컬 확인 | `[executor.local] prompt_arg = false`로 두고, `true`면 마지막 인자로 넘긴다(길이 상한 8 KiB로 낮춤) |
| A5 | Windows에서 자식 프로세스 트리 종료가 `taskkill /T /F`로 된다 | CI windows-latest에서 테스트 | `Popen.kill()`만 하고 `CFB-W014`(잔존 가능) 경고 |
| A6 | 클라우드 API의 시간당 상한(작업 30·계정 100)이 서버에서 강제된다 | 429로 확인 | 브리지의 로컬 상한이 1차 방어다 |
| A7 | `claude -p`가 `--model NAME`을 받는다 | 로컬 1회 확인 | `model` 설정을 무시하고 `W034`(모델 미지정) |
| A8 | `taskkill /T`가 Windows에서 손자 프로세스를 남기지 않는다 | CI windows-latest 2회 | `W014` + `Popen.kill()` |

가정은 `cc_fire_bridge/models.py`의 `ASSUMPTIONS: Mapping[str, str]`에 문장으로 남기고, `cfb doctor --assumptions`가 **A1~A8** 전부 출력한다.

### 0.8 brief 4대 요소 대응표

| brief 요소 | 이 문서 |
|---|---|
| ① 입력·출력 파일 계약(`bridge.toml`·`task.json`·`evidence.json`) | §3 전체, §4(TOML 3.10 호환), 부록 A·B |
| ② 핵심 동작·CLI 서브커맨드(`init`/`plan`/`fire`/`collect`/`reconcile`/`report`/`status`/`selftest`/`doctor`/`--version`) | §2(파이프라인), §8~§12, §14 |
| ③ 보안·무결성(리다크션·제어문자/OSC 52·경로 봉인·시간당 상한·감사 체인) | §7.3·§7.5, §15, §6.5 |
| ④ Opus급 상세(DDL 전문·모든 시그니처·오류 코드표·상태 전이표·테스트 380+개) | §5, §6.1, §13, §2.2, §17(386개) |

### 0.9 개정 대장

| 버전 | 날짜 | 바뀐 것 | 계기 |
|---|---|---|---|
| v1.0 | 2026-12-12 | 최초 작성 | brief(`cc-fire-bridge Opus급 상세 플랜`) |
| v1.1 | 2026-12-12 | 적대적 감사 반영. DDL 3곳(`attempt_id` 엄격화·`pre_hashes_json`·`immutability_guard` 표), 트리거 12→**20**, 승인 digest에 `mode`, 예산 키 salt·TTL 클램프·exit 전수 매핑, journal 4단계, `pre_hashes` 원장化, §13.4·§13.5 exit 열, 리다크션 어휘, TOML 문법 3곳, 테스트 329→**386**. 지적 **47건**의 근거·조치 위치는 **부록 F** | handoff `🛡️ cc-fire-bridge 플랜 적대적 감사 및 v1.1 보강` |
| v1.2 | 2026-12-12 | 구현 감독(적대적 교차검증) 결과 반영. 트리거 20→**22**(`immutability_guard` append-only), `session_id` 리다크션·`--task` 링크 거절·`ledger.db`/`evidence` 출력 봉인·`extra_patterns` ReDoS 거절·`override` 이벤트·`latest.json` 재생성·스폰 실패 전이·게이트 경고 보존·모순 플래그 거절, 테스트 386→**400**(+`test_real_integration.py` 3). 근거·재현은 **부록 G** | handoff `🛡️ cc-fire-bridge 구현 감독 및 교차검증` |

> 이후 개정은 이 표에 한 줄씩 추가한다. 감사 지적은 `A-<severity><nn>`(예: `A-H3`), 확정 답은 `D15~D29`·`§x.y`로 연결한다. **v1.1의 모든 지적 목록은 부록 F**에 있다.

**v1.1 지적 → 수정 위치 색인**(상세 근거·재현은 부록 F.2~F.5):

| 등급 | id | 주 수정 위치 |
|---|---|---|
| CRITICAL 4 | C1·C2·C3·C4 | §2.2·§5.15 / §7.2·§5.9 / §7.4·§5.10 / §7.7 |
| HIGH 10 | H1~H10 | §6.4·§15.7 / §5.10·§7.4 / §9.1·§6.1 / §13.4·§13.5 / §3.4 / §12.6·§14 / §5.3·§5.11 / §13.5 / §12.6 / §6.4 |
| MEDIUM 21 | M1~M21 | §3.1 / §4.1·§4.3·§4.4 / §5.4 / §5.5 / §1.2 / §5.7·§7.1 / §15.5 / §5.11 / §9.1 / §12.5·§7.8 / §5.13 / §6.5 / §6.3 / §6.4 / §6.6 / §7.1 / §7.8 / §20.1 / §7.7 |
| LOW 12 | L1~L12 | §13.6 / §1.7 / §0.6 / §6.1 / §13.6 / §5.1 / §16.1 / 부록 C.1 / §3.3 / §3.3 / §15.5 / §5.1 |

### 0.10 이웃 도구 계약 실사 (v1.1 실측)

v1.0은 이웃 도구의 CLI·종료 코드·JSON 필드를 **문서 기억으로** 가정했다. v1.1은 저장소의 실제 소스와 실행으로 확인했다(2026-12-12, `repos/agent-toolkit/`).

| 도구 | 확인한 사실(정본) | 근거 |
|---|---|---|
| `budgetctl` | `gate` JSON = `{allowed, reservation_id, reason, code, est_nano, est_usd, scope_usage, reaped, idempotent_hit}`. 허용 exit 0 / 거절 exit 3. 거절 코드 `BC-D001`(킬)·`D002`(쿨다운)·`D003`(금액)·`D004`(호출 수)·**`D005`(정산된 멱등키 재사용)** | `budgetctl/ledger.py` `GateDecision.to_dict`, `gate()` |
| `budgetctl` | `settle RID --actual-usd U\|--actual-nano N` 필수. 같은 금액 재정산은 **idempotent exit 0**, 다른 금액 `BC-E302`, void된 예약 `BC-E303`, 없는 예약 `BC-E301` — 모두 **exit 4**. 0 정산 허용 | `ledger.settle()` |
| `budgetctl` | `void`는 두 번째 호출도 **exit 0**(`idempotent:true`), 정산된 예약은 `BC-E302` exit 4. `price list --json` = `{"prices":[{model,...}]}`. `status` 키 = `db, application_id, schema_version, timezone, limits, kill_switches, active_cooldowns, reservations` | `ledger.void()`, `cli.py` |
| `budgetctl` | `--ttl`은 **1~86400초**(`BC-U005`). 단가표 미등록 모델은 **`BC-E201`, exit 1**. 사용법·설정 오류는 전부 **exit 1**, 예약 오류 **4**, 저장소 **5**, 무결성 **6** | `ledger._validate_ttl`, `gate()`, README 종료 코드 표 |
| `run-journal` | `step`은 **`start --run R --steps fire`가 먼저** 있어야 한다(없으면 `RJ-E309`, exit 5). 리스 기본값은 **120초**(`--ttl`로 연장, 상한 86400)이며 `step --json`의 `lease_expires_at`으로 확인한다. `step --json`은 `lease_token`·`outcome`·`state`를 준다. 같은 리스가 살아 있으면 재호출은 **exit 13**. 완료된 같은 키는 **10**, 다른 입력은 **16**, 결과 미상·전역 키 충돌은 **14** | 실호출(rj3/rj4 DB), `run_journal/journal.py` |
| `run-journal` | `intent`/`complete`의 `--token`은 **`step`이 발급한 리스 토큰**이다(idem_key를 넣으면 `RJ-E301` exit 13). `--token-out FILE` 또는 `--json`의 `lease_token`으로 받는다 | 실호출 |
| `run-journal` | **intent 키는 실행(run) 경계를 넘어 전역으로 중복 제거**된다. 그래서 브리지는 `--key`에 **시도별 키**를 넣는다(같은 키를 다른 run에서 쓰면 exit 14로 죽는다) | 실호출 `cfb:Z:2` = 14 |
| `cron-guard` | `wrap JOB -- CMD`는 **자식 exit code를 그대로** 돌려주고 0이 아니면 실패로 기록한다. 같은 job 동시 실행 거절은 exit 2 | `cron_guard` README·`wrap` |
| `circuit-guard` | exit **2·5 = 호출 실패**, **3·4 = 부르지 않음**, **6 = 판정 불가**. 브리지의 2(거절)와 의미가 반대다 | `circuit-guard` README |

> 이 표의 사실과 본문이 갈라지면 **표가 아니라 본문이 틀린 것**으로 본다(계약은 소스가 정본). 표에 없는 동작에 의존하지 않는다.

---

## 1. 저장소 구조

### 1.1 폴더 트리 (정확히 이 모양)

```
cc-fire-bridge/
├── README.md                     # 사용법(§1.7 목차)
├── pyproject.toml                # §1.3
├── .gitignore                    # §1.5
├── bin/
│   ├── cc-fire-bridge            # POSIX 런처(§1.4)
│   └── cc-fire-bridge.cmd        # Windows 런처(§1.4)
├── cc_fire_bridge/
│   ├── __init__.py               # 공개 API·__version__(§1.6)
│   ├── __main__.py               # python -m cc_fire_bridge
│   ├── _ddl.py                   # DDL 정본 문장 튜플(§6.1)
│   ├── budget.py                 # budgetctl subprocess 클라이언트(§5.10)
│   ├── cli.py                    # argparse·봉투·main(§12)
│   ├── collect.py                # headless JSON 파싱·수용 기준 판정(§9)
│   ├── config.py                 # bridge.toml → Config(§5.6)
│   ├── doctor.py                 # D01~D14(§14.1)
│   ├── errors.py                 # 오류 코드 단일 표·종료 코드(§5.2, §13)
│   ├── executor.py               # 로컬 subprocess·클라우드 urllib(§8)
│   ├── gate.py                   # 실행 전 게이트·승인·상한(§7)
│   ├── journal.py                # run-journal 선택 연동(§7.7)
│   ├── ledger.py                 # SQLite WAL·전이·체인·조회(§6)
│   ├── models.py                 # 상수·Enum·dataclass(§5.1)
│   ├── money.py                  # microUSD 파싱·포맷(§5.5)
│   ├── paths.py                  # 봉인·root_id·HEAD 해석(§5.4)
│   ├── prompt.py                 # 프롬프트 조립(§5.8)
│   ├── reconcile.py              # unconfirmed 전이·해결(§10)
│   ├── report.py                 # report·status(§11)
│   ├── selftest.py               # S01~S10(§14.2)
│   ├── task.py                   # task.json 로드·검증(§5.7)
│   ├── text.py                   # 해시·정규화·리다크션·제어문자(§5.3)
│   └── tomlsubset.py             # TOML 부분집합 파서(§4)
├── docs/
│   ├── PLAN.md                   # 이 문서
│   └── ARCHITECTURE.md           # 구현 후: 데이터 흐름 그림·결정 요약(PLAN의 요약본)
├── examples/
│   ├── bridge.toml               # 부록 A 사본
│   ├── task.example.json         # 부록 B.1 사본
│   └── evidence.example.json     # 부록 B.2 사본(가짜 값)
└── tests/
    ├── __init__.py               # 빈 파일
    ├── support.py                # run_cli()·임시 원장·픽스처(§17.1)
    ├── fake_claude.py            # 가짜 `claude` 실행 파일(파이썬 스크립트)
    ├── fake_server.py            # 가짜 /fire HTTP 서버(loopback)
    ├── fake_budgetctl.py         # 가짜 budgetctl(exit/JSON 계약만 재현, §17.10)
    ├── fake_journal.py           # 가짜 run-journal(exit 0/10/13/14/16, §17.21)
    └── test_*.py                 # §17.2의 20개 파일
```

### 1.2 모듈 의존 방향 (역참조 금지)

화살표는 "왼쪽이 오른쪽을 import 한다". **아래에 없는 import는 금지**하며, `tests/test_portability.py::test_pp01_import_layers`가 `ast`로 확인한다.

```
L0  models, errors
L1  text → (models, errors)              money → (errors)          tomlsubset → (errors)
L2  paths → (text, models, errors)
    config → (tomlsubset, paths, models, errors, money)
    task → (models, errors, text, paths)
L3  prompt → (task, models, text)
    _ddl → (없음)
    ledger → (models, errors, text, paths, _ddl)
L4  budget → (models, errors, text)      journal → (models, errors, text)
L5  gate → (config, task, ledger, budget, journal, money, text, paths)
L6  executor → (config, models, text, errors)
L7  collect → (config, task, ledger, paths, text, money, executor, journal)
L8  reconcile → (config, ledger, models, text, collect)
L9  report → (ledger, models, text, money)
L10 cli → (전부), doctor → (config, ledger, budget, paths, executor, models), selftest → (전부)
```

규칙:
- 같은 층 사이의 상호 import 금지(`budget ↔ journal` 없음).
- **유일한 상향 import는 `reconcile → collect`**(`write_evidence` 재사용, `A-M7`). `collect`는 `reconcile`을 모른다(순환 없음). v1.0의 `L8 reconcile → (ledger, models, text)`는 본문이 `collect.write_evidence`를 부르는데 그래프에 없어 `pp01`이 실패했을 것이다.
- `models.py`는 **아무것도 import 하지 않는다**(stdlib만). `errors.py`도 stdlib만.
- `ledger.py`는 `gate`/`budget`을 모른다. 게이트 결정은 `gate.py`가 하고 원장에 쓰는 것은 `ledger.py` API다.

### 1.3 `pyproject.toml` (정확한 내용)

```
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "cc-fire-bridge"
version = "0.1.0"
description = "control-room task to Claude Code executor adapter: local headless / cloud fire, with microUSD evidence ledger (stdlib only)"
requires-python = ">=3.10"
dependencies = []
readme = "README.md"
keywords = ["agent", "claude-code", "headless", "fire", "evidence", "sqlite", "stdlib", "idempotency"]

[project.scripts]
cc-fire-bridge = "cc_fire_bridge.cli:main"

[tool.setuptools]
packages = ["cc_fire_bridge"]
```

> `dependencies = []`가 계약이다. `tests/test_portability.py::test_pp02_no_third_party`가 소스의 모든 `import`를 화이트리스트와 대조한다.

### 1.4 런처 두 개 (정확한 내용)

`bin/cc-fire-bridge` (POSIX, LF, 실행 비트):

```
#!/bin/sh
# POSIX launcher. Works from a checkout as well as an installed package.
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if ! python3 -c "import cc_fire_bridge" >/dev/null 2>&1; then
  PYTHONPATH="$here/..${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi
exec python3 -m cc_fire_bridge "$@"
```

`bin/cc-fire-bridge.cmd` (CRLF):

```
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
%PY% -m cc_fire_bridge %*
exit /b %ERRORLEVEL%
```

### 1.5 `.gitignore` (도구 폴더)

```
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
*.egg-info/
build/
dist/
# 이 도구가 만드는 것(저장소에 커밋하지 않는다)
.cc-fire-bridge/
*.db
*.db-wal
*.db-shm
chain.anchor
evidence/
attempts/
```

### 1.6 `__init__.py` — 공개 API

```
"""cc-fire-bridge — control-room 작업 → Claude Code 실행기 어댑터."""

from __future__ import annotations

__version__ = "0.1.0"
TOOL_NAME = "cc-fire-bridge"

# 공개 API(테스트·다른 도구가 쓰는 최소 표면). 여기 없는 것은 내부다.
from .errors import CfbError                      # noqa: E402
from .ledger import Ledger                        # noqa: E402
from .config import load_config                   # noqa: E402
from .task import load_task                       # noqa: E402
from .gate import GateResult, evaluate_gates      # noqa: E402
from .collect import parse_headless_json, evaluate_acceptance  # noqa: E402

__all__ = [
    "__version__",
    "TOOL_NAME",
    "CfbError",
    "Ledger",
    "load_config",
    "load_task",
    "GateResult",
    "evaluate_gates",
    "parse_headless_json",
    "evaluate_acceptance",
]
```

### 1.7 `README.md` 목차 (정확히 이 순서)

1. 무엇을 하는가 / 하지 않는가 (3줄 + 표)
2. 5분 시작: `cfb init` → `task.json` → `cfb plan` → `cfb fire` → `cfb collect` → `cfb report`
3. `bridge.toml` 키 표(부록 A 링크)
4. `task.json` 작성법(수용 기준 5종)
5. `evidence.json` 읽는 법(control-room 쪽 계약)
6. 명령 11개 요약표 + 종료 코드
7. 안전 규칙(금지 태그·승인 해시·상한·미확인)
8. 트러블슈팅(`CFB-G011`, `CFB-D004`, `CFB-X002` 부터)
9. 알려진 한계(§20.1 그대로)
10. 개발: 테스트·CI 실행법

### 1.8 이웃 도구와의 경계

| 도구 | 브리지가 넘기는 것 | 넘기지 않는 것(그 도구가 정본) |
|---|---|---|
| `budgetctl` | `gate`(job=`cfb:<task_id>`, idem_key, est, ttl) → `settle`/`void` | 한도·창·쿨다운·킬 스위치·단가표 |
| `run-journal` | `step`/`intent`/`complete` 3줄(선택) | 실행 단계의 소유권·워치독 |
| `circuit-guard` | 없음(경계만 문서화) | 429·5xx 재시도·서킷. 브리지는 재시도하지 않는다 |
| `cron-guard` | 없음 | 예약 실행·"돌다 멈춤" 판정. 브리지는 한 번 불리는 CLI |
| `exec-critic`/`output-guard` | 없음(수용 기준 판정은 브리지 내부의 단순 판정) | 복잡한 산출물 계약 검증 |
| `compaction-gate` | 없음 | 컨텍스트 손실 확인 |
| `cron-guard`의 원장 | 없음 | — |
| `control-room` | `evidence.json`(파일 계약) | 코드·설정·원장. 브리지는 `repo.path`를 읽기만 한다 |

> 경계 원칙: **브리지는 "무엇이 돌았고 얼마 들었나"만 책임진다.** "그 일이 잘 됐나"의 최종 판단은 수용 기준(선언된 것)까지다.

### 1.8.1 종료 코드 호환 (cron-guard·circuit-guard)

브리지의 `2`는 **호출하지 않고 거절했다**(게이트·멱등·예산)는 뜻이다. 이웃 도구는 같은 숫자를 다르게 읽는다(§0.10).

| 도구 | 브리지 exit 2를 어떻게 보나 | 결과 |
|---|---|---|
| `cron-guard wrap` | 자식 exit를 그대로 돌려주고 **0이 아니면 실패 실행**으로 기록 | 거절이 연속 실패로 쌓여 알림·쿨다운을 부른다 |
| `circuit-guard run` | 2 = **호출 실패**(재시도 소진), 3·4 = 부르지 않음 | 거절이 서킷 실패로 계산된다 |

그래서 scheduled 사용의 **정본 래퍼**는 다음이다(셀 한 줄, POSIX):

```
cfb fire --task "$TASK" --json >$OUT 2>$ERR; rc=$?
case $rc in 2) exit 3 ;; 1) exit 2 ;; *) exit $rc ;; esac   # 2=안 불렀다 → circuit-guard 3
```

Windows(PowerShell)은 `$rc = (cfb fire ...); if ($rc -eq 2) { exit 3 } elseif ($rc -eq 1) { exit 2 } else { exit $rc }`.

> 브리지는 **자기 종료 코드를 바꾸지 않는다**. 바꾸면 `fire`의 3-way(0/1/2) 계약과 문서 전체가 흔들린다. 변환은 감싸는 쪽 한 줄이다. `cron-guard`의 `done_line`에는 `evidence.status`를 쓰지 않는다(파일 계약은 원장이 정본) — `cfb status --json`의 `counts`를 쓴다.
---

## 2. 파이프라인과 상태

### 2.1 전체 파이프라인

```
        ┌──────────────┐  읽기만: 설정·작업 검증, 프롬프트 조립, 게이트 예행
task.json ─▶ plan ──────┘  (원장에 아무것도 쓰지 않는다)
                │
                ▼
        ┌──────────────┐  1) 게이트 12단계(§7.1)  2) 예산 예약(budgetctl gate)
        │     fire     │  3) attempts(status=planned) + audit  4) 실행기 호출
        └──────┬───────┘  5) 성공 응답 → status=fired
   거절 ──────┘            응답 없음/모호 → status=unconfirmed(클라우드)
   (blocked)               스폰 실패·시간초과 → status=failed
                │
                ▼
        ┌──────────────┐  headless JSON 파싱 → exit code·비용  → accept 판정
        │   collect    │  → 예산 settle/void → evidence.json → status=collected|failed
        └──────┬───────┘
                │
                ▼
        ┌──────────────┐  N분 경과 & 증거 없음 → unconfirmed
        │  reconcile   │  --resolve <id> --as collected|failed --reason → 종결
        └──────┬───────┘
                │
                ▼
        ┌──────────────┐  원장에서 계산한 표/JSON(사람용) · chain 검증 요약
        │ report/status│
        └──────────────┘
```

원칙: **`plan`은 부작용 0**, **`fire`는 호출 전에 모든 게이트**, **`collect`는 증거를 확정**, **`reconcile`은 모르는 것을 닫지 않고 표시**한다.

### 2.2 attempt 수명과 상태 전이표 (확정)

상태 6개(브리프 고정): `planned` → `fired` → `collected` / `failed` / `unconfirmed`, 그리고 gate 거절의 `blocked`.

| 현재 | 다음 | 트리거 | 함께 쓰는 것 | 조건 / 비고 |
|---|---|---|---|---|
| (없음) | `planned` | `fire` 게이트 전부 통과 직후 | `budget_reservation_id`, `budget_est_micros` | 예산 예약 **뒤**에 삽입하고, 삽입 **뒤**에 호출한다. 삽입 전 크래시는 흔적이 없다(호출도 없었다) |
| `planned` | `fired` | 로컬: 프로세스 스폰 성공 / 클라우드: 2xx + 세션 ID | `exit_code=NULL`(로컬), `session_id`/`session_url`(클라우드) | 로컬은 스폰 직후 `fired`로 올린다(실행 중 표시) |
| `planned` | `failed` | 스폰 실패(ENOENT/EACCES·스폰 경합) | `error_code=CFB-X002`, `cost_source='none'`, `finished_ms=now` | 이 경우 예약은 `void`(돈이 나가지 않았다). **`budgetctl` 정산 실패는 전이가 아니다** — `W005`만 남기고 상태는 그대로 |
| `planned` | `blocked` | 게이트가 삽입 전에 거절했는데 **행을 남기는** 경우 | `error_code=CFB-G0xx`, `finished_ms=now` | 실제로는 삽입 전에 판정하므로, 경합으로 삽입 뒤 거절될 때만 이 경로(§7.6 경합표) |
| `planned` | `unconfirmed` | 클라우드 POST가 전송 후 모호한 결과(5xx·읽기 타임아웃) | `error_code=CFB-X006/X008` | "보냈는데 응답을 못 봤다" |
| `fired` | `collected` | `collect` 성공(exit 0, `is_error` 아님) | `cost_micros`, `cost_source`, `acceptance`, `evidence_*`, `finished_ms` | 수용 기준이 `fail`이어도 상태는 `collected`(실행은 끝났다). 판정은 `acceptance.overall`이 한다 |
| `fired` | `failed` | `collect`에서 exit≠0 또는 `is_error=true` 또는 JSON 없음 | `error_code=CFB-X003/X004/X005` | 비용을 알면 `cost_micros`, 모르면 추정(`CFB-W003`) |
| `fired` | `unconfirmed` | `reconcile`(N분 경과) 또는 클라우드 모호 응답 | `error_code=CFB-X006` | `finished_ms`는 NULL 유지(끝난 때를 모른다) |
| `unconfirmed` | `collected` | 늦은 `collect`(증거 도착) | `CFB-W011`, `finished_ms` | `updated_ms` 기준 늦음 판정 |
| `unconfirmed` | `failed` | 늦은 `collect`(실패 증거) 또는 `reconcile --resolve --as failed` | `--reason` 필수(사람) | 사람 판단도 `audit_events`에 `resolve`로 남는다 |
| `collected` | (종결) | — | — | 재수집은 `acceptance` 개정(revision+1)만 허용, 상태 불변 |
| `failed` | (종결) | — | — | 같은 멱등키로 재실행 가능(키를 놓는다) |
| `blocked` | (종결) | — | — | 같은 멱등키로 재실행 가능 |

금지 전이(전부 `CFB-D010`): `collected→*`, `failed→*`, `blocked→*`, `fired→planned`, `unconfirmed→fired`, `planned→collected`, `*→` 자기 자신(no-op은 코드가 UPDATE를 생략한다).

**`finished_ms` 규약 (D15)**: 종결 상태(`collected`/`failed`/`blocked`)로 가는 모든 `transition()` 호출은 **`finished_ms`를 함께 넘긴다**. DDL이 종결 상태에 `finished_ms NOT NULL`을 요구하므로 빠뜨리면 `CHECK` 실패(→ `D013`)다. 값은 ① 로컬 실행: 프로세스 종료 시각 ② 클라우드·사람 해석: `now` ③ `collect`: `meta.json`의 `finished_ms`(없으면 `now`). `planned`/`fired`/`unconfirmed`로 가는 전이는 `finished_ms=NULL`을 유지한다.

**전이 강제 위치**: 코드(`ledger.transition()`)와 DB 트리거(`attempts_state_guard`) **둘 다**. `INSERT OR REPLACE`의 암묵 DELETE 우회는 `PRAGMA recursive_triggers`에 기대지 않는다 — **`immutability_guard` 표가 연결 설정과 무관하게 막는다**(§6.4, D16).

### 2.3 로컬 시퀀스 (정확한 순서)

```
1  config = load_config(--config)
2  task   = load_task(--task)
3  ledger = Ledger.open(config, create=False)          # 없으면 CFB-D001
4  repo   = paths.resolve_repo(config.repo.path); head = repo.head   # git 우선, 없으면 .git 직접
5  gates  = gate.evaluate_gates(config, task, ledger, repo, mode=mode, ...)   # §7.1 (예산 예약 없음)
   └ allowed=False: record_call("refused") → 증거 먼저(write_blocked_evidence, 행 삽입 전) → insert_blocked → return 2
6  prompt = prompt.assemble(task, head=head, config=config, mode=mode)    # 결정적
7  idem   = gate.idem_key(task, prompt, head, mode)
8  att_id = ledger.new_attempt_id()                    # 예산 키 salt에 필요하므로 예약보다 먼저 만든다
9  pre    = collect.hash_targets(task, repo)           # 파일 변경 판정 기준(D21)
   J0    = journal.start(run=<prefix>:<task_id>:<seq>)   # journal.enabled일 때만(§7.7)
10 budget.gate(..., budget_idem_key=budget_idem_key(idem, att_id))   # §7.4·D17
   J1    = journal.step(key=journal_step_key(idem, att_id))          # lease_token
   J2    = journal.intent(token=lease_token, external_key=idem)
11 att    = ledger.insert_planned(attempt_id=att_id, pre_hashes=pre, ...)  # planned + 승인 1회용 표시(같은 tx)
   └ 부분 유니크 위반/승인 경합: 예약 void → CFB-G011/CFB-G007 (§7.6)
12 cap    = executor.capture_paths(att)                # 시도 디렉터리 생성
13 res    = executor.run_local(..., on_spawn=λpid: ledger.transition(att,"fired"))   # §8.4
14 (fire는 collect를 자동 호출하지 않는다. `--wait`를 주면 §12.3에 따라 이어서 `collect`까지 한다)
15 산출: 봉투 data.attempt
```

> **`--wait`**: `fire --wait`는 로컬에서 프로세스 종료를 기다린 뒤 같은 호출 안에서 `collect`까지 수행한다(기본값 `true` for local, `false` for cloud). 그렇지 않으면 `fired` 상태로 남고 `cfb collect`가 필요하다. 두 방식 모두 원장 결과는 같다.

### 2.4 클라우드 시퀀스

```
1~9  위와 같음(`mode="cloud"`, J0~J2 포함). 단 G4(preview)·G6(토큰) 검사가 추가로 걸린다.
10   res = executor.fire_cloud(config, prompt, att)     # 재시도 없음, 리다이렉트 금지
     ├ 2xx + session_id  → transition(fired)            (수집은 `collect --from-file` 또는 `--fetch`)
     ├ 4xx               → evidence.write → transition(blocked, error=CFB-X007/G012, finished_ms=now), void 예약
     ├ 429               → 같은 순서로 transition(blocked, error=CFB-G009 + W015 Retry-After, finished_ms=now), void 예약
     └ 5xx/읽기 타임아웃 → transition(unconfirmed, error=CFB-X008/X006)  ← 재실행 금지
11   성공(fired)의 증거는 `collect`가 쓴다. blocked/unconfirmed는 위에서 쓴다(증거 먼저, 상태 나중)
```

### 2.5 fail-closed 표 (어느 쪽으로 접는가)

| 상황 | 판정 | 상태 | 근거 |
|---|---|---|---|
| `budgetctl` 실행 파일 없음 | **거절** | `blocked` / `CFB-G001` | 예산 없는 호출은 상한이 아니다 |
| `budgetctl gate`가 JSON 아님 | **거절** | `blocked` / `CFB-G001` | 해석 불가는 허가가 아니다 |
| `budgetctl gate` exit 3(denied) | **거절** | `blocked` / `CFB-G002` | 원장이 거절했다 |
| 상한 계산에서 시계 역행(now < 창 시작) | 거절 대신 **경고 + 창을 now 기준으로** | 진행 / `CFB-W016` | 시계 역행으로 영구 차단하지 않는다 |
| `claude` 실행 파일 없음 | 거절(호출 전 판정) | `blocked` / `CFB-G015` | 호출 전 판정이므로 예약 없음. `X002`는 스폰 경합 실패(`failed`)에만 쓴다 |
| 프로세스 스폰은 됐는데 즉시 예외 | 실패 | `failed` / `CFB-X002` | 예약 void |
| 프롬프트가 상한 초과 | 거절 | 행 없음 / `CFB-E111` | 입력 오류 |
| 예산 선행조건 불충족(`budgetctl` 사용법·단가 미등록·TTL 범위) | **거절** | `blocked` / `CFB-G016` | 해석 가능한 거절은 "게이트 불가"가 아니다 |
| JSON 출력 없음 | 실패 | `failed` / `CFB-X005` | 실행은 했다 |
| JSON은 있는데 `total_cost_usd` 없음 | 진행 + 추정 | `collected` / `CFB-W003` | 지출은 났을 수 있다 |
| 클라우드 연결 자체 실패(DNS/connect, 전송 전) | 실패 | `failed` / `CFB-X006` | 보내지 못했다 |
| 클라우드 전송 후 타임아웃 | **미확인** | `unconfirmed` / `CFB-X006` | 보냈는지 모른다 |
| 증거 파일 쓰기 실패 | **기록 거부**(경고 아님) | 상태 불변 + `CFB-X012`(exit 6) | 증거 없는 종결을 만들지 않는다. **증거 → 상태** 순서라서 행은 `fired`로 남고 `reconcile`이 다시 잡는다 |

---

## 3. 파일 계약 (control-room이 읽고 쓰는 3개)

### 3.1 `bridge.toml` — 설정

**위치 탐색 순서**(첫 번째가 이긴다): ① `--config PATH` ② `$CFB_CONFIG` ③ `./bridge.toml` ④ 없으면 `CFB-E101`. (`.cfb/bridge.toml`을 자동으로 찾지 않는다 — `[ledger].dir`가 설정 디렉터리 기준이라 탐색 대상과 원장 자리가 겹치면 해석이 모호해진다. 필요하면 `--config .cfb/bridge.toml`로 명시한다.)
**상대 경로 기준**: 모든 상대 경로는 **설정 파일이 있는 디렉터리**를 기준으로 푼다(§5.4).

정본 예시(부록 A와 동일):

```
# bridge.toml — cc-fire-bridge 설정. 비밀값은 절대 쓰지 않는다(환경변수 이름만).
[bridge]
version = 1
default_mode = "local"          # "local" | "cloud"
reconcile_after_min = 20        # 5..1440
actor = ""                      # 비우면 $CFB_ACTOR, 그것도 없으면 "local-user"

[repo]
path = "C:/work/repos/control-room"   # 실제 경로. 링크/정션 금지
allow_dirty = false                   # true면 dirty 경고만

[ledger]
dir = ".cfb"                    # 설정 파일 기준 상대 경로(또는 절대)
db = "ledger.db"                # [ledger].dir 기준 파일명

[executor.local]
command = "claude"
args = ["-p", "--output-format", "json"]
prompt_arg = false              # true면 프롬프트를 마지막 인자로 넘긴다(8 KiB 상한)
timeout_sec = 900               # 30..86400
model = ""                      # 비우면 --model을 넘기지 않는다

[executor.cloud]
base_url = "https://api.claude.ai"
routine_id = ""
token_env = "CFB_CLOUD_TOKEN"   # 환경변수 **이름**. 값은 파일에 없다
research_preview = true
anthropic_beta = ""
timeout_sec = 60                # 5..600
allow_insecure_loopback = false
body_extra_json = ""            # JSON 객체 문자열. /fire 본문에 병합(미확인 API 보정용)

[limits]
per_task_per_hour = 30
per_account_per_hour = 100
window_sec = 3600               # 60..86400

[budget]
enabled = true
budgetctl = "budgetctl"
db = "~/.budgetctl/ledger.db"
model = "free-local"
hard_cap_usd = "5.00"
ttl_sec = 300                   # 60..86400 (예약 TTL은 timeout+120과 max, 그리고 86400으로 클램프)
settle_estimate = true

[journal]
enabled = false
command = "run-journal"
db = ""                        # 비우면 run-journal 기본 경로(RUN_JOURNAL_DB)
required = false
run_prefix = "cfb"
timeout_sec = 20                # 5..120

[redaction]
extra_patterns = []
max_capture_bytes = 1048576     # 65536..16777216
```

**키 표**(타입·기본값·검증·오류). `필수`는 "키가 없으면 `CFB-E105`"라는 뜻이고, 기본값이 있는 키는 생략 가능하다.

| 키 | 타입 | 기본 | 검증 | 오류 |
|---|---|---|---|---|
| `bridge.version` | int | 필수 | `== 1` | `E104` |
| `bridge.default_mode` | str | `"local"` | `local`\|`cloud` | `E104` |
| `bridge.reconcile_after_min` | int | `20` | 5..1440 | `E109` |
| `bridge.actor` | str | `""` | 0..64자, 제어문자 금지 | `E109` |
| `repo.path` | str | 필수 | 존재·디렉터리·비링크 | `E106`/`E107` |
| `repo.allow_dirty` | bool | `false` | — | `E104` |
| `ledger.dir` | str | `".cfb"` | 길이 ≤ 512, 링크 거부 | `E110`/`E119` |
| `ledger.db` | str | `"ledger.db"` | 파일명(구분자 없음) | `E104` |
| `executor.local.command` | str | `"claude"` | 1..260자 | `E109` |
| `executor.local.args` | str 배열 | `["-p","--output-format","json"]` | 각 0..200자, 32개 이하, NUL 금지 | `E104` |
| `executor.local.prompt_arg` | bool | `false` | — | `E104` |
| `executor.local.timeout_sec` | int | `900` | 30..86400 | `E109` |
| `executor.local.model` | str | `""` | 0..100자, 제어문자 금지 | `E109` |
| `executor.cloud.base_url` | str | 필수(cloud) | `https://` (또는 loopback+플래그), 경로·쿼리 없음 | `E109` |
| `executor.cloud.routine_id` | str | `""` | `^[A-Za-z0-9._-]{0,128}$` | `E109` |
| `executor.cloud.token_env` | str | `"CFB_CLOUD_TOKEN"` | `^[A-Z_][A-Z0-9_]{0,63}$` | `E109` |
| `executor.cloud.research_preview` | bool | `true` | — | `E104` |
| `executor.cloud.anthropic_beta` | str | `""` | 0..200자, 헤더 안전 문자만 | `E109` |
| `executor.cloud.timeout_sec` | int | `60` | 5..600 | `E109` |
| `executor.cloud.allow_insecure_loopback` | bool | `false` | — | `E104` |
| `executor.cloud.body_extra_json` | str | `""` | 빈 문자열 또는 JSON 객체, ≤ 4 KiB | `E104` |
| `limits.per_task_per_hour` | int | `30` | 1..10000 | `E109` |
| `limits.per_account_per_hour` | int | `100` | 1..100000 | `E109` |
| `limits.window_sec` | int | `3600` | 60..86400 | `E109` |
| `budget.enabled` | bool | `true` | — | `E104` |
| `budget.budgetctl` | str | `"budgetctl"` | 1..260자 | `E109` |
| `budget.db` | str | `"~/.budgetctl/ledger.db"` | `~` 확장, 링크 거부 | `E119` |
| `budget.model` | str | `"free-local"` | `^[A-Za-z0-9._:-]{1,64}$` | `E109` |
| `budget.hard_cap_usd` | str(10진) | `"5.00"` | `> 0`, ≤ 1,000,000, microUSD 정확 | `E109` |
| `budget.ttl_sec` | int | `300` | 60..86400 | `E109` |
| `budget.settle_estimate` | bool | `true` | — | `E104` |
| `journal.enabled` | bool | `false` | — | `E104` |
| `journal.command` | str | `"run-journal"` | 1..260자 | `E109` |
| `journal.db` | str | `""` | 빈 값 또는 경로(링크 거부) | `E119` |
| `journal.required` | bool | `false` | — | `E104` |
| `journal.run_prefix` | str | `"cfb"` | `^[A-Za-z0-9_-]{1,32}$` | `E109` |
| `journal.timeout_sec` | int | `20` | 5..120 | `E109` |
| `redaction.extra_patterns` | str 배열 | `[]` | 정규식 20개 이하, 각 ≤ 200자, `re.compile` 성공 | `E109` |
| `redaction.max_capture_bytes` | int | `1048576` | 65536..16777216 | `E109` |

**금지**: 위 표에 없는 키 → `CFB-E103`(화이트리스트). `[[table]]`(테이블 배열) → `CFB-E102`. 값에 `sk-...` 같은 비밀값으로 보이는 문자열이 있으면 `CFB-E109` + "자격증명은 환경변수 이름만 쓰세요" 힌트(§15.2).

> **v1.1에서 뺀 키**: `budget.default_max_cost_usd`는 v1.0에 있었지만 **어디에서도 읽히지 않았다**(`task.max_cost_usd`가 필수). 쓰지 않는 키를 남기면 설정한 사람이 그게 적용된다고 믿는다(A-M1).

### 3.2 `task.json` — 작업 (control-room이 쓴다)

```
{
  "schema": "cfb-task/1",
  "task_id": "CR-2026-0121",
  "title": "nightly-radar 크래시 원인 1건 수정",
  "prompt": "repos/morning-radar의 daily-radar 워크플로가 12/11부터 0건으로 끝난다. 원인을 찾아 최소 수정을 넣고, 테스트를 추가하라. 커밋은 만들지 마라.",
  "acceptance_criteria": [
    {"id": "AC1", "text": "원인을 README에 한 문단으로 적었다",
     "check": {"kind": "grep", "path": "README.md", "pattern": "0건", "min_matches": 1}},
    {"id": "AC2", "text": "수정 파일이 실제로 바뀌었다",
     "check": {"kind": "file_changed", "path": "morning_radar/collect.py"}},
    {"id": "AC3", "text": "테스트 파일이 생겼다",
     "check": {"kind": "file_exists", "path": "tests/test_collect_retry.py"}},
    {"id": "AC4", "text": "결과 요약에 원인 키워드가 있다",
     "check": {"kind": "result_contains", "value": "타임아웃"}},
    {"id": "AC5", "text": "워크플로 문구가 읽기 좋다(사람 확인)",
     "check": {"kind": "manual"}}
  ],
  "forbidden_tags": ["delete"],
  "repo_head": "",
  "max_cost_usd": "0.80",
  "mode": "",
  "notes": "커밋·푸시 금지"
}
```

**필드 계약**

| 필드 | 타입 | 필수 | 규칙 | 오류 |
|---|---|---|---|---|
| `schema` | str | ✔ | `"cfb-task/1"` | `E114` |
| `task_id` | str | ✔ | `^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$` | `E115` |
| `title` | str | ✔ | normalize 후 1..200자, 제어문자 금지 | `E114` |
| `prompt` | str | ✔ | normalize 후 1..32768 **바이트**(UTF-8), NUL 금지. `executor.local.prompt_arg=true`면 **8 KiB** 상한(§5.11) | `E111` |
| `acceptance_criteria` | obj 배열 | ✔ | 1..20개, `id` 중복 금지 | `E116` |
| `acceptance_criteria[].id` | str | ✔ | `^[A-Za-z0-9_-]{1,32}$` | `E116` |
| `acceptance_criteria[].text` | str | ✔ | 1..300자 | `E116` |
| `acceptance_criteria[].check.kind` | str | ✔ | `file_exists`\|`file_changed`\|`grep`\|`result_contains`\|`manual` | `E116` |
| `check.path` | str | kind에 따라 | 저장소 안 상대 경로, `..`·절대·드라이브·UNC·역슬래시 금지, ≤ 512자 | `E116` |
| `check.pattern` | str | `grep` | 정규식, ≤ 200자, 선형 안전 검사(§15.5) | `E116` |
| `check.min_matches` | int | — | 1..1000 (기본 1) | `E116` |
| `check.value` | str | `result_contains` | 1..200자 | `E116` |
| `check.max_files` | int | — | 1..5000 (기본 500) | `E116` |
| `forbidden_tags` | str 배열 | ✔(빈 배열 가능) | 부분집합 `{pay,send,delete,sign}`, 중복 금지 | `E117` |
| `repo_head` | str | ✔(빈 문자열 가능) | `""` 또는 40/64 hex 소문자. `""`면 `plan`/`fire`가 해석해 기록 | `E108` |
| `max_cost_usd` | str | ✔ | 10진 문자열, `> 0`, `≤ budget.hard_cap_usd` | `E109` |
| `mode` | str | — | `""`\|`local`\|`cloud`. 빈 값이면 `bridge.default_mode` | `E114` |
| `notes` | str | — | 0..2000자(프롬프트에 포함하지 않음, 원장에만) | `E114` |

**금지**: 위에 없는 최상위 키 → `CFB-E114`. 중복 키 → `CFB-E113`(`object_pairs_hook`로 검출). `NaN`/`Infinity` → `E113`. 최상위가 객체 아님 → `E113`. **`forbidden_tags`의 미지원 태그**(예: `"deploy"`)는 조용히 무시하지 않고 `CFB-E117`로 거절한다 — 태그 이름을 잘못 쓴 사람은 게이트가 걸린 줄 알고 있어야 한다.

### 3.3 `evidence.json` — 증거 (control-room이 읽는다)

```
{
  "schema": "cfb-evidence/1",
  "generated_at": "2026-12-12T13:05:04.512Z",
  "tool": {"name": "cc-fire-bridge", "version": "0.1.0", "schema_version": 1},
  "attempt_id": "att-3f9c1a20b7d84e5c9a01",
  "attempt_seq": 1,
  "task_id": "CR-2026-0121",
  "task_title": "nightly-radar 크래시 원인 1건 수정",
  "mode": "local",
  "status": "collected",
  "idem_key": "9d1f…(64 hex)",
  "repo": {
    "root_id": "5b1e0c9a7f2d3b46",
    "path": "C:/work/repos/control-room",
    "head": "4c1f0ab…(40 hex)",
    "dirty": false
  },
  "approval": {"present": true, "hash": "a1b2…(64 hex)", "expires_at": "2026-12-12T14:02:11.000Z"},
  "timing": {
    "created_at": "2026-12-12T12:58:30.100Z",
    "started_at": "2026-12-12T12:58:30.140Z",
    "finished_at": "2026-12-12T13:05:04.480Z",
    "duration_ms": 394340
  },
  "executor": {
    "command": "claude",
    "argv_sha256": "1c9a…(64 hex)",
    "exit_code": 0,
    "session_id": "ses_01H…",
    "session_url": "https://claude.ai/…",
    "timed_out": false,
    "killed": false
  },
  "cost": {"total_micros": 412300, "usd": "0.4123", "source": "headless_json"},
  "acceptance": {
    "overall": "unverified",
    "results": [
      {"id": "AC1", "verdict": "pass", "detail": "README.md:1곳 일치"},
      {"id": "AC2", "verdict": "pass", "detail": "sha256 6c1f→9a02"},
      {"id": "AC3", "verdict": "pass", "detail": "파일 있음"},
      {"id": "AC4", "verdict": "fail", "detail": "결과 요약에 '타임아웃' 없음"},
      {"id": "AC5", "verdict": "unverified", "detail": "수동 확인 항목"}
    ]
  },
  "budget": {"reservation_id": "res_…", "est_micros": 800000, "settled": true, "settled_micros": 412300},
  "artifacts": {
    "prompt_sha256": "77aa…(64 hex)",
    "stdout_sha256": "b10c…(64 hex)",
    "stderr_sha256": "e3f2…(64 hex)",
    "stdout_bytes": 20481,
    "stderr_bytes": 0,
    "result_excerpt": "원인은 재시도 루프의 …"
  },
  "safety": {"redactions": 2, "controls_removed": 5, "osc_neutralized": 0, "env_secret_matches": 0},
  "warnings": ["CFB-W003"],
  "error": null
}
```

**필드 계약** (전 필드 고정, 추가 금지 — control-room이 스키마로 검증한다)

| 필드 | 타입 | null 허용 | 의미 |
|---|---|---|---|
| `schema` | str | ✗ | `"cfb-evidence/1"` |
| `generated_at` | str(ISO-8601, ms, `Z`) | ✗ | 파일 생성 시각(UTC) |
| `tool.name`/`version`/`schema_version` | str/str/int | ✗ | 도구·원장 스키마 버전 |
| `attempt_id` | str | ✗ | `att-` + 20 hex |
| `attempt_seq` | int | ✗ | 작업 내 1부터 |
| `task_id` | str | ✗ | `task.json`의 값 |
| `task_title` | str | ✗ | ≤ 200자, 리다크션됨 |
| `mode` | str | ✗ | `local`\|`cloud` |
| `status` | str | ✗ | 6개 중 하나 |
| `idem_key` | str(64 hex) | ✗ | §8.4 |
| `repo.root_id` | str(16 hex) | ✗ | `sha256(normcase(realpath(repo)))[:16]` |
| `repo.path` | str | ✗ | 설정의 경로(정규화 전 표기) |
| `repo.head` | str(40/64 hex) | ✗(모르면 `""`) | 실행 시점 HEAD |
| `repo.dirty` | bool\|null | ✔ | `git status --porcelain` 결과(모르면 null) |
| `approval.present` | bool | ✗ | 승인 해시 사용 여부 |
| `approval.hash` | str | ✔ | 64 hex |
| `approval.expires_at` | str(ISO) | ✔ | — |
| `timing.created_at`/`started_at`/`finished_at` | str(ISO) | ✔(미시작·미종료) | `finished_at`은 `unconfirmed`에서 null |
| `timing.duration_ms` | int\|null | ✔ | 시작→종료 |
| `executor.command` | str | ✗ | 로컬 실행 파일, 클라우드는 `"cloud"`, 거절은 `"none"` |
| `executor.argv_sha256` | str(64 hex) | ✗ | 실행할 argv(+stdin 프롬프트)의 해시. **argv가 없는 경우**(cloud=본문 §5.11, blocked/failed-before-spawn=빈 argv)는 `sha256(canonical_json({"argv": []}))`로 고정 |
| `executor.exit_code` | int\|null | ✔ | 로컬: 실측, 클라우드: null |
| `executor.session_id`/`session_url` | str | ✔ | 클라우드. `session_url`은 **scheme+host+path만**(쿼리·프래그먼트 제거, D26). https가 아니면 null + `W004` |
| `executor.timed_out`/`killed` | bool | ✗ | 로컬 시간 초과/강제 종료 |
| `cost.total_micros` | int | ✗ | 모르면 0 + `source:"unknown"` |
| `cost.usd` | str | ✗ | `format_micros()` 결과 |
| `cost.source` | str | ✗ | `headless_json`\|`estimate`\|`none`\|`unknown` |
| `acceptance.overall` | str | ✗ | `pass`(전부 pass)\|`fail`(하나라도 fail)\|`unverified`(fail 없이 unverified 있음)\|`not_run`(수집 전) |
| `acceptance.results[]` | obj 배열 | ✗ | `{id, verdict, detail}`. verdict ∈ `pass`/`fail`/`unverified` |
| `budget.reservation_id` | str | ✔ | 예약 없으면 null |
| `budget.est_micros`/`settled_micros` | int\|null | ✔ | 원장 `attempts.budget_est_micros`·`cost_micros`에 대응한다(이름이 다르다 — A-L10) |
| `budget.settled` | bool | ✗ | `settle`/`void` 완료 여부 |
| `artifacts.prompt_sha256` | str(64 hex) | ✗ | 조립된 프롬프트 |
| `artifacts.stdout_sha256`/`stderr_sha256` | str(64 hex) | ✗ | **리다크션 후** 캡처의 해시 |
| `artifacts.stdout_bytes`/`stderr_bytes` | int | ✗ | 리다크션 후 바이트 |
| `artifacts.result_excerpt` | str | ✗ | headless `result`의 앞 800자(리다크션·제어문자 제거) |
| `safety.redactions`/`controls_removed`/`osc_neutralized`/`env_secret_matches` | int | ✗ | §15.2 통계. `env_secret_matches`는 **환경값이 지워진 횟수**다(이름과 달리 "일치한 개수"가 아니다 — A-L9) |
| `warnings` | str 배열 | ✗ | `CFB-W###`만 |
| `error` | obj\|null | ✔ | `{code, message}`. message는 리다크션됨 |

작성 규칙:
- **시도별 파일(`<attempt_id>.json`)은 불변**이다. 같은 시도에 다시 쓰지 않는다(재수집은 `acceptance`만 원장에 revision으로 쌓고, 파일은 그대로). 예외는 `<task_id>/latest.json` 하나로, 이것은 **원장에서 계산한 현재 뷰**이며 종결·`unconfirmed` 전이·`resolve` 때마다 원자적으로 다시 쓴다.
- `status`가 `blocked`/`failed`/`unconfirmed`여도 같은 스키마로 쓴다(값만 다르다).
- 쓰기 직전 `assert_redacted(obj)`를 통과해야 한다: 문자열 어디에도 `SECRET_PATTERNS` 일치·환경값 일치·제어문자·OSC 시퀀스가 없어야 한다(§15.2).

### 3.4 위치·쓰기 규칙

| 산출물 | 경로 | 쓰는 시점 |
|---|---|---|
| 원장 | `<ledger.dir>/<ledger.db>` | `init` |
| 파일 기준 해시 | `attempts.pre_hashes_json`(원장 열) | `fire`(계획 삽입 시) — 로컬·클라우드 공통(D21) |
| 체인 앵커 | `<ledger.dir>/chain.anchor` | 모든 쓰기 트랜잭션 커밋 후(§6.5) |
| 증거 | `<ledger.dir>/evidence/<task_id>/<attempt_id>.json` | 시도 종결 시(및 `unconfirmed` 전이 시) |
| 최신 증거 | `<ledger.dir>/evidence/<task_id>/latest.json` | 시도 종결·`unconfirmed` 전이·`resolve` 때 재생성(원장에서 계산한 현재 뷰) |
| 실행 캡처 | `<ledger.dir>/attempts/<attempt_id>/stdout.log`·`stderr.log`·`meta.json` | fire/collect |

- `ledger.dir`은 설정 파일 기준으로 봉인한다(`check_out_path`). **저장소(`repo.path`) 안에 쓰지 않는다**: `ledger.dir`이 `repo.path` 안을 가리키면 `CFB-E109`(힌트: 저장소 밖 경로).
- 원자적 쓰기: 같은 디렉터리에 `.tmp-<12hex>` → `flush` → `os.replace`. `newline="\n"`, `encoding="utf-8"`, `errors="strict"`.
- `latest.json`은 심볼릭 링크가 아니라 **복사본**이다(Windows 링크 권한 문제 회피).
- **`latest.json`의 정의(D24)**: 그 시도의 **불변 증거 파일(`<attempt_id>.json`) 사본**에 원장 오버레이(`status`, `error`, `timing.finished_at`, `timing.duration_ms`, `budget.*`, `acceptance.*`)를 덮어쓴 것이다. v1.0의 "원장에서 계산"은 불가능했다 — 원장에 캡처 해시·발췌·리다크션 통계가 없다(A-H5). 증거 파일이 없으면 `W033`을 남기고 원장 필드만으로 만들며, `artifacts.*`는 0/빈 문자열이다.
- `latest.json`은 **원장·증거 파일 어느 쪽도 바꾸지 않는다**("현재 뷰"는 파생물).

### 3.5 JSON·시간·숫자 규칙

- **정규 JSON**: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`. 파일은 이 문자열 + `"\n"`.
- **읽기**: `json.loads(text, parse_float=Decimal, object_pairs_hook=_no_dup_pairs)`. 중복 키는 `CFB-E113`. `parse_constant`로 `NaN`/`Infinity` 거절.
- **시각**: 원장은 정수 `*_ms`(epoch ms, UTC). 증거는 ISO-8601 `YYYY-MM-DDTHH:MM:SS.mmmZ`. 변환은 `models.to_iso(ms)` / `models.from_iso(s)` 두 함수만 쓴다(로컬 타임존 금지).
- **금액**: 원장·증거는 `*_micros` 정수. 사람용 표시만 `money.format_micros()`.

---

## 4. TOML 부분집합 (Python 3.10 호환)

`tomllib`은 3.11+에만 있다. 브리지는 3.10에서 돌아야 하므로 **자체 파서**를 쓴다. 목적은 "설정 파일 하나를 읽는 것"이지 TOML 완전 구현이 아니다. 지원하지 않는 문법은 조용히 무시하지 않고 **`CFB-E102`**로 거절한다(설정이 일부만 읽히는 것이 가장 위험하다).

### 4.1 문법 (지원 부분집합, EBNF)

```
file        := { line }
line        := blank | comment | table_header | keyval
blank       := WS? NL
comment     := WS? "#" { any-except-NL } NL
table_header:= WS? "[" WS? key-path WS? "]" WS? comment? NL
key-path    := key { WS? "." WS? key }          ; 최대 3단계. 구분자는 **따옴표 밖**의 "."만
keyval      := WS? key WS? "=" WS? value WS? comment? NL
key         := bare-key | basic-string | literal-string
bare-key    := [A-Za-z0-9_-]{1,64}
value       := basic-string | literal-string | integer | boolean | array
basic-string:= '"' { char | escape } '"'          ; 한 줄. raw 0x00-0x1F·0x7F 금지
                                                  ; escape = \b \t \n \f \r \" \\ \uXXXX \UXXXXXXXX
                                                  ; \uD800-\uDFFF(서로게이트)·\U00110000 이상은 E102
literal-string := "'" { any-except-"'"-and-NL } "'"
integer     := ["+"|"-"] ( "0" | nonzero-digit { digit | "_" digit } )
                                                  ; 10진만. 앞 0 금지("0" 단독만 허용), "_"는 숫자 사이만, 64비트 범위
```

**지원하지 않음**(전부 `CFB-E102`, 메시지에 줄 번호): 부동소수점·지수(`1.5`, `1e3`), 날짜/시각, 여러 줄 문자열(`"""`/`'''`), 인라인 테이블(`{a=1}`), 테이블 배열(`[[x]]`), 점 키(`a.b = 1`), `\x`·`\e` 이스케이프, 탭 문자로만 된 들여쓰기(허용하되 값 안의 탭은 문자열만), 빈 키, 4단계 이상 경로, 64 KiB 초과 파일, NUL 바이트, 앞 0 정수(`007`), 숫자 사이가 아닌 `_`(`1_`·`1__2`·`_1`), 기본 문자열 안의 raw 제어문자.

**v1.1에서 좁힌 문법 3곳**(A-M2·A-M3·A-M4): ① `integer`가 `1_`·`1__2`를 허용해 구현자마다 다르게 구현할 수 있었다 — **`_`는 숫자 사이만**이고 **앞 0은 금지**한다. ② 표 헤더의 `key-path`가 따옴표 키 안의 `.`을 쪼개는지 불명확했다 — **따옴표 밖의 `.`만** 구분자다. ③ 기본 문자열의 raw 제어문자와 `\U` 범위 초과가 정의되지 않았다 — 둘 다 `E102`다.

### 4.2 공개 API (`tomlsubset.py`)

```
MAX_BYTES = 65536
MAX_DEPTH = 3
MAX_KEYS = 512

class TomlError(CfbError):          # code = "CFB-E102", exit 3
    line: int
    col: int

@dataclass(frozen=True)
class TomlDoc:
    data: dict[str, Any]            # 중첩 dict. 배열은 list
    source: str                     # 표시용 경로
    lines: int
    sha256: str                     # 원문 바이트 해시(설정 지문)

def parse(text: str, *, source: str = "<toml>") -> TomlDoc: ...
def parse_bytes(raw: bytes, *, source: str = "<toml>") -> TomlDoc: ...
def parse_file(path: Path, *, max_bytes: int = MAX_BYTES) -> TomlDoc: ...
def format_scalar(value: Any) -> str: ...      # 테스트·오류 메시지용 정규 표기
```

### 4.3 파싱 순서 (고정)

1. 바이트 상한 검사(> `MAX_BYTES` → `E102` "파일이 너무 큽니다").
2. BOM(`EF BB BF`) 제거, UTF-8 strict 디코드(실패 → `CFB-E112`).
3. CRLF/CR → LF. NFC 정규화. NUL 있으면 `E102`.
4. 줄 단위 스캔. **문자열 상태 기계**로 `#` 주석과 대괄호를 구분한다(문자열 안의 `#`·`]`는 내용).
5. 표 헤더: 현재 테이블 경로 갱신. 같은 경로 재선언 → `E102`("중복 테이블"). 부모가 스칼라/배열이면 `E102`. **암묵 부모 규칙**: `[a.b]`가 만든 `a`는 "암묵 테이블"이고, 뒤에 `[a]`가 와도 **한 번은** 허용한다(그 뒤 재선언은 `E102`). 구현은 테이블마다 `explicit: bool`을 둔다 — v1.0의 "같은 경로 재선언" 규칙과 §4.4의 "`[a.b]` 뒤 `[a]` 허용"이 정면으로 부딪히던 곳이다(A-M2).
6. 키·값: 현재 테이블에 삽입. 같은 테이블에 같은 키 재등장 → `E102`("중복 키", 줄 번호).
7. 배열: 원소 타입 혼합 금지(`["a", 1]` → `E102`). 중첩 배열 1단계까지만(원소가 배열이면 거절).
8. 끝: 키 수 상한. 반환.

### 4.4 엣지 표 (구현자가 그대로 테스트로 옮긴다)

| 입력 | 결과 |
|---|---|
| `a = "x#y"` | `{"a": "x#y"}` (문자열 안 `#`) |
| `a = "x" # c` | 주석 제거 |
| `[a]` 두 번 | `E102` |
| `[a]` → `[a.b]` → `[a]` | `E102`(재선언) |
| `[a.b]` 먼저, 뒤에 `[a]` | 허용(부모를 만든다) |
| `a.b = 1` | `E102`(점 키 미지원) |
| `a = 1.5` | `E102` |
| `a = 2026-12-12` | `E102` |
| `a = 'C:\x'` | `{"a": "C:\\x"}` (리터럴 문자열, 이스케이프 없음) |
| `a = """x"""` | `E102` |
| `a = [1, 2,]` | `[1, 2]` |
| `a = []` | `[]` |
| `a = ["x", 1]` | `E102` |
| `a = truee` | `E102` |
| `a = -0` | `0` |
| `a = 007` | `E102`(앞 0) |
| `a = 1_` / `a = 1__2` / `a = _1` | `E102` |
| `["a.b"]` + `x = 1` | `{"a.b": {"x": 1}}` (따옴표 키의 점은 구분자가 아니다) |
| `[a.b]` → `[a]` → `[a]` | 마지막만 `E102` |
| `a = "\U00110000"` | `E102`(범위 초과) |
| `a = 9223372036854775808` | `E102`(64비트 초과) |
| `key = "값"` (한글 키) | `E102`(bare-key만) |
| `"한글키" = 1` | 허용(따옴표 키) |
| 줄 끝 `\` | `E102` |
| 빈 파일 | `{}` |
| 주석만 | `{}` |
| CRLF 혼합 | 정상 |
| BOM + 본문 | 정상 |
| 탭 들여쓰기 | 정상 |
| 65 KiB | `E102` |
| 값 없는 `a =` | `E102` |
| `[a` | `E102` |
| `[]` | `E102` |
| 문자열 안 개행 | `E102`(여러 줄 미지원) |
| `\uD800` (서로게이트) | `E102` |
| 같은 키, 다른 테이블 | 정상(각 테이블에 존재) |
---

## 5. 공개 API — 정확한 시그니처

표기 규칙: `name(arg: T, *, kw: U = v) -> R`. `T | None`은 그대로 쓴다(3.10 문법). 모든 공개 함수는 **예외로 실패**하고(`CfbError` 하위), 절대 `None`을 "실패"로 쓰지 않는다(모르는 값은 `None` 필드로 표현).

### 5.1 `models.py` — 상수·Enum·값 객체

```
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence

# ── 정체성 ──────────────────────────────────────────────────────────
TOOL_NAME = "cc-fire-bridge"
TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x43464231          # 'CFB1' — 원장 신원 판정
CHAIN_VERSION = "cfb-chain/1"
GENESIS = "0" * 64

# ── 파일·스키마 이름 ────────────────────────────────────────────────
CONFIG_FILENAME = "bridge.toml"
CONFIG_SEARCH = ("bridge.toml",)
DB_FILENAME = "ledger.db"
DB_DIRNAME = ".cfb"
EVIDENCE_DIRNAME = "evidence"
ATTEMPTS_DIRNAME = "attempts"
ANCHOR_FILENAME = "chain.anchor"
TASK_SCHEMA = "cfb-task/1"
EVIDENCE_SCHEMA = "cfb-evidence/1"
PLAN_SCHEMA = "cfb-plan/1"
CLI_SCHEMA = "cfb-cli/1"
STATUS_SCHEMA = "cfb-status/1"
REPORT_SCHEMA = "cfb-report/1"
DOCTOR_SCHEMA = "cfb-doctor/1"
SELFTEST_SCHEMA = "cfb-selftest/1"

# ── 상한 ────────────────────────────────────────────────────────────
MAX_CONFIG_BYTES = 65536
MAX_TASK_BYTES = 262144
MAX_PROMPT_BYTES = 32768
MAX_EVIDENCE_BYTES = 262144
MAX_RESULT_EXCERPT = 800
MAX_CAPTURE_BYTES = 1048576
MAX_HTTP_BYTES = 65536
MAX_ACCEPTANCE = 20
MAX_CRITERIA_LOG_FILES = 500
MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_WINDOW_SEC = 86400
MAX_TIME_MS = 2**52              # 2850년경. 이 이상은 시계 오류로 거절
MAX_COST_MICROS = 1_000_000 * 1_000_000   # $1,000,000 — cost_micros·max_cost_micros 상한 (v1.1)
MAX_PRE_HASHES_BYTES = 20000              # attempts.pre_hashes_json 상한 (v1.1·D21)
BUDGET_KEY_VERSION = "cfb-budget/1"       # 예산 멱등키 salt 접두 (v1.1·D17)
BUDGET_TTL_MAX = 86400                    # budgetctl _validate_ttl 상한과 같다 (v1.1·D18)
JOURNAL_KEY_VERSION = "cfb-journal/1"     # run-journal 시도 키 접두 (v1.1·D20)
REGEX_FILE_BUDGET_SEC = 2.0               # grep 파일당 시간 예산 (v1.1·D23)
REGEX_TOTAL_BUDGET_SEC = 30.0             # grep 전체 시간 예산 (v1.1·D23)

STATUSES = ("planned", "fired", "collected", "unconfirmed", "failed", "blocked")
TERMINAL_STATUSES = frozenset({"collected", "failed", "blocked"})
LIVE_STATUSES = frozenset({"planned", "fired", "collected", "unconfirmed"})
MODES = ("local", "cloud")
FORBIDDEN_TAGS = ("pay", "send", "delete", "sign")
COST_SOURCES = ("headless_json", "estimate", "none", "unknown")
VERDICTS = ("pass", "fail", "unverified")
CHECK_KINDS = ("file_exists", "file_changed", "grep", "result_contains", "manual")

ALLOWED_TRANSITIONS: Mapping[str, frozenset[str]] = {
    "planned":     frozenset({"fired", "failed", "blocked", "unconfirmed"}),
    "fired":       frozenset({"collected", "failed", "unconfirmed"}),
    "unconfirmed": frozenset({"collected", "failed"}),
    "collected":   frozenset(),
    "failed":      frozenset(),
    "blocked":     frozenset(),
}

EVENT_TYPES = (
    "init", "plan", "approve", "fire_requested", "fire_refused", "fired",
    "collected", "reconcile", "resolve", "report", "repair", "override",
)
# v1.1: `plan`·`repair`는 **예약 타입**이다(현재 어떤 경로도 방출하지 않는다). DDL CHECK에는 남긴다.
# 방출되는 타입: init, approve, fire_refused, fire_requested, fired, collected, reconcile, resolve, report(--record), override(--again)

# ── 미확인 가정(§0.7) — doctor가 그대로 출력한다 ──────────────────────
ASSUMPTIONS: Mapping[str, str] = {
    "A1": "/fire 본문은 {\"prompt\", \"metadata\"}를 받고 응답 JSON에 session_id/url이 있다",
    "A2": "세션 상태 조회 엔드포인트 경로·필드는 미확인이다(--fetch 전용)",
    "A3": "claude -p --output-format json은 stdout 마지막 줄에 완결 JSON 1개를 낸다",
    "A4": "claude -p는 프롬프트를 stdin에서 읽는다(prompt_arg=false)",
    "A5": "Windows에서 자식 트리 종료는 taskkill /T /F로 된다",
    "A6": "클라우드 시간당 상한(30/100)은 서버가 강제한다",
    "A7": "claude -p가 --model NAME을 받는다",
    "A8": "Windows taskkill /T가 손자 프로세스를 남기지 않는다",
}


class Status(str, Enum):
    PLANNED = "planned"; FIRED = "fired"; COLLECTED = "collected"
    UNCONFIRMED = "unconfirmed"; FAILED = "failed"; BLOCKED = "blocked"


class Mode(str, Enum):
    LOCAL = "local"; CLOUD = "cloud"


class CostSource(str, Enum):
    HEADLESS_JSON = "headless_json"; ESTIMATE = "estimate"
    NONE = "none"; UNKNOWN = "unknown"


class Verdict(str, Enum):
    PASS = "pass"; FAIL = "fail"; UNVERIFIED = "unverified"


class CheckKind(str, Enum):
    FILE_EXISTS = "file_exists"; FILE_CHANGED = "file_changed"
    GREP = "grep"; RESULT_CONTAINS = "result_contains"; MANUAL = "manual"
```

값 객체(전부 `@dataclass(frozen=True)`; 기본값 있는 필드는 뒤에):

```
@dataclass(frozen=True)
class Check:
    kind: CheckKind
    path: str = ""
    pattern: str = ""
    min_matches: int = 1
    value: str = ""
    max_files: int = 500

@dataclass(frozen=True)
class Criterion:
    id: str
    text: str
    check: Check

@dataclass(frozen=True)
class Task:
    task_id: str
    title: str
    prompt: str
    acceptance: tuple[Criterion, ...]
    forbidden_tags: tuple[str, ...]
    repo_head: str                 # "" = 미해석
    max_cost_micros: int
    mode: str                      # "" | "local" | "cloud"
    notes: str
    source_path: str
    sha256: str                    # 정규 JSON 해시
    warnings: tuple[str, ...]

@dataclass(frozen=True)
class RepoInfo:
    path: str                      # 표시용(정규화 전)
    real: str                      # realpath
    root_id: str                   # 16 hex
    head: str                      # 40/64 hex 또는 ""
    dirty: bool | None
    head_source: str               # "git" | "files" | "none"

@dataclass(frozen=True)
class Prompt:
    text: str
    sha256: str
    bytes: int
    warnings: tuple[str, ...]

@dataclass(frozen=True)
class Approval:
    hash: str
    task_id: str
    prompt_sha256: str
    repo_head: str
    forbidden_tags: tuple[str, ...]
    reason: str
    actor: str
    granted_ms: int
    expires_ms: int
    used_attempt_id: str | None = None

@dataclass(frozen=True)
class GateDenial:
    code: str                      # CFB-G0xx
    reason: str                    # 사람 문장(리다크션됨)
    detail: Mapping[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class GateResult:
    allowed: bool
    denials: tuple[GateDenial, ...]
    warnings: tuple[str, ...]
    idem_key: str
    est_micros: int
    mode: str
    approval: Approval | None
    checks: tuple[Mapping[str, Any], ...]   # 단계별 {id, ok, detail}

@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reservation_id: str | None
    code: str                      # "OK" | CFB-G0xx
    reason: str
    est_micros: int
    raw: Mapping[str, Any]

@dataclass(frozen=True)
class ExecOutcome:
    kind: str                      # "spawned" | "failed" | "timeout" | "error"
    exit_code: int | None
    pid: int | None
    timed_out: bool
    killed: bool
    started_ms: int | None
    finished_ms: int | None
    stdout_path: str
    stderr_path: str
    stdout_sha256: str
    stderr_sha256: str
    stdout_bytes: int
    stderr_bytes: int
    warnings: tuple[str, ...]
    error_code: str | None

@dataclass(frozen=True)
class CloudOutcome:
    kind: str                      # "fired" | "blocked" | "unconfirmed"
    http_status: int | None
    session_id: str | None
    session_url: str | None
    retry_after: int | None
    error_code: str | None
    detail: str
    warnings: tuple[str, ...]

@dataclass(frozen=True)
class HeadlessResult:
    found: bool
    type: str
    subtype: str
    is_error: bool | None
    result_text: str
    session_id: str | None
    total_micros: int | None
    cost_source: str
    num_turns: int | None
    duration_ms: int | None
    warnings: tuple[str, ...]

@dataclass(frozen=True)
class CriterionResult:
    id: str
    verdict: str
    detail: str

@dataclass(frozen=True)
class Acceptance:
    overall: str                   # pass | fail | unverified | not_run
    results: tuple[CriterionResult, ...]

@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    task_id: str
    task_fp: str
    attempt_seq: int
    idem_key: str
    mode: str
    status: str
    approval_hash: str | None
    budget_reservation_id: str | None
    budget_est_micros: int
    budget_settled: bool
    cost_micros: int | None
    cost_source: str | None
    exit_code: int | None
    session_id: str | None
    session_url: str | None
    evidence_path: str | None
    evidence_sha256: str | None
    stdout_path: str | None
    stderr_path: str | None
    error_code: str | None
    warnings: tuple[str, ...]
    created_ms: int
    updated_ms: int
    finished_ms: int | None

@dataclass(frozen=True)
class ChainStatus:
    ok: bool
    events: int
    head: str
    chain_len: int
    anchor_present: bool
    anchor_status: str             # absent | ok | stale | truncated | rewritten
    first_bad_id: int | None
    problems: tuple[str, ...]
    warnings: tuple[str, ...]
```

시각 헬퍼:

```
def now_ms(clock: Callable[[], float] | None = None) -> int: ...
def to_iso(ms: int | None) -> str | None: ...      # "…Z", ms 3자리
def from_iso(text: str) -> int: ...                # 실패 시 CFB-E124
def format_duration(ms: int) -> str: ...           # "6m34s"
```

### 5.2 `errors.py` — 오류 계층

```
EXIT_OK = 0; EXIT_WARN = 1; EXIT_BLOCK = 2; EXIT_USAGE = 3
EXIT_UNAVAILABLE = 4; EXIT_INTEGRITY = 5; EXIT_INTERNAL = 6; EXIT_SIGINT = 130

@dataclass(frozen=True)
class ErrorSpec:
    exit_code: int
    template: str
    hint: str = ""

ERROR_TABLE: Mapping[str, ErrorSpec] = { ... }     # §13 전문

class CfbError(Exception):
    code: str = "CFB-X001"
    def __init__(self, code: str | None = None, detail: str = "",
                 hint: str | None = None) -> None: ...
    exit_code: int
    message: str
    hint: str
    detail: str
    def as_dict(self) -> dict[str, Any]: ...       # {"code","message","hint"}

class UsageError(CfbError): code = "CFB-U001"
class InputError(CfbError): code = "CFB-E101"
class GateError(CfbError):  code = "CFB-G001"
class LedgerError(CfbError): code = "CFB-D001"
class ExecutorError(CfbError): code = "CFB-X001"
class InternalError(CfbError): code = "CFB-X001"

def exit_for(value: str | CfbError | None) -> int: ...
    # 규칙(v1.1·D22): 표에 있으면 그 값. 없으면 코드 접두로 ① "CFB-G" → 2(거절, fail-closed)
    # ② 그 밖 → 6(내부). None → 0. "표에 없으면 무조건 2"는 내부 오류를 거절로 위장했다.
```

규칙: **모듈은 종료 코드 상수를 새로 정의하지 않는다.** `cli.py`는 `exit_for()`만 쓴다. 오류 메시지는 만들 때 리다크션하지 않는다 — 바깥으로 나가는 마지막 지점(`cli._emit_error`)에서 한 번만 리다크션한다(경로: `text.redact` + `text.sanitize_controls`).

### 5.3 `text.py` — 해시·정규화·리다크션·제어문자

```
CONTROL_RE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    "\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
ESC_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\)")

SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    # 순서가 곧 우선순위다. 구체 패턴을 일반 패턴보다 앞에 둔다.
    ("anthropic_key", r"sk-ant-[A-Za-z0-9_-]{16,}"),
    ("openai_key",    r"sk-[A-Za-z0-9_-]{16,}"),
    ("bearer",        r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
    ("x_api_key",     r"(?i)\bx-api-key\s*[:=]\s*\S{12,}"),
    ("github_token",  r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    ("aws_key",       r"\bAKIA[0-9A-Z]{16}\b"),
    ("aws_secret",    r"(?i)\baws_secret_access_key\b\s*[:=]\s*\S{20,}"),
    ("google_key",    r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    ("jwt",           r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    # v1.1(D26): `\b`는 `access_token`·`MY_SECRET_KEY`처럼 밑줄로 이어진 이름에서 서지 않아
    # 쿼리스트링·환경변수 이름의 비밀값을 놓쳤다(A-H7 실측). 고정폭 lookbehind + 접두 허용.
    ("generic_kv",    r"(?i)(?<![A-Za-z0-9_])(?:[A-Za-z0-9]+[_-])*(token|secret|password|passwd|"
                      r"api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|"
                      r"private[_-]?key|secret[_-]?key)[A-Za-z0-9_]*\s*[:=]\s*[\"']?[^\s\"']{8,}"),
)

def sha256_hex(data: bytes | str) -> str: ...
def normalize_text(raw: str, *, max_bytes: int | None = None) -> str: ...
def to_bytes(text: str) -> bytes: ...
def detect_eol(raw: str) -> str: ...                     # lf | crlf | mixed
def sanitize_controls(text: str, *, keep_newline: bool = True) -> tuple[str, int]: ...
def neutralize_escapes(text: str) -> tuple[str, int]: ... # ESC 시퀀스 → "[ESC]"·"[OSC52]" 등
def redact(text: str, patterns: Sequence[tuple[str, str]]) -> tuple[str, int]: ...
def redact_env(text: str, values: Sequence[str]) -> tuple[str, int]: ...
def compile_patterns(extra: Sequence[str]) -> tuple[tuple[str, str], ...]: ...
def assert_redacted(obj: Any, *, patterns: Sequence[tuple[str, str]] = (),
                    env_values: Sequence[str] = ()) -> None: ...
def sanitize_preview(text: str, *, max_chars: int = 120) -> str: ...
def clip(text: str, limit: int, marker: str = "…") -> str: ...
def canonical_json(obj: Any) -> str: ...
def read_text_limited(path: Path, *, max_bytes: int) -> tuple[str, bool]: ...
def looks_binary(data: bytes) -> bool: ...
def atomic_write_text(path: Path, text: str) -> None: ...
def atomic_write_bytes(path: Path, data: bytes) -> None: ...
def count_env_matches(text: str, values: Sequence[str]) -> int: ...
def sanitize_url(url: str) -> tuple[str, bool]: ...       # (scheme+host+path, 쿼리·프래그먼트 제거 여부) — v1.1·D26
```

동작 계약:
- `normalize_text`: BOM 제거 → CRLF/CR→LF → NFC → 줄 끝 공백 제거 → 빈 줄 3+ → 2 → 앞뒤 공백 줄 제거 → 끝에 `\n` 1개. `max_bytes`가 있으면 인코딩 후 바이트로 검사(`CFB-E111`).
- `neutralize_escapes`: **OSC 52(클립보드 쓰기)는 `[OSC52]`**, 그 밖의 OSC는 `[OSC]`, CSI는 `[ESC]`, DCS/APC/PM/SOS는 `[ESC-SEQ]`로 치환하고 개수를 센다. 이 함수는 **항상** `sanitize_controls`보다 먼저 부른다(ESC가 먼저 지워지면 시퀀스 일부가 남기 때문).
- `redact`: `patterns`를 **앞에서부터** 적용, 대체 문자열은 `[REDACTED:<kind>]`. 겹치면 첫 패턴이 이긴다. 반환 개수는 치환 횟수.
- `redact_env`: 길이 ≥ 8인 환경값을 **정확히** 찾아 `[REDACTED:env]`. 부분 문자열 오탐을 막기 위해 `re.escape` 후 경계 없이 치환하되, 값이 8자 미만이면 무시(우연 일치 방지).
- `assert_redacted`: 객체를 정규 JSON으로 만든 뒤 ① `SECRET_PATTERNS` ② `env_values` ③ `CONTROL_RE` ④ `ESC_RE` ⑤ `config.patterns()`(사용자 추가 패턴)를 검사. 하나라도 걸리면 `CFB-X013`("리다크션 후에도 비밀값/제어문자가 남아 기록을 거부했습니다", exit 6). **예외 메시지에 걸린 값 자체를 넣지 않는다**(패턴 이름과 위치만).
  > v1.1 정정(A-H8): v1.0은 이 경우를 `CFB-E118`(exit 3, 입력 오류)로 적었다. 이 검사는 **돈을 쓴 뒤의 기록 직전**에 나므로 사용법 오류가 아니라 내부 실패(6)이고, 증거 파일을 쓰지 않는 것이 맞다. `E118`은 "증거·종결 계약 위반"(사람에게 돌려주는 오류)에만 남긴다.
- `sanitize_url`: `urlsplit` 후 scheme이 `https`이고 host가 있으면 `scheme://host/path`만 돌려준다. 쿼리·프래그먼트·userinfo는 **버리고** 두 번째 값으로 버렸는지 알린다. `executor.session_url` 저장 전에 **항상** 통과시킨다(§5.11).
- `atomic_write_*`: 부모 디렉터리 생성 → 같은 디렉터리 `.tmp-<12hex>` → `os.replace`. 실패 시 임시 파일 정리.

### 5.4 `paths.py` — 봉인·루트·HEAD

```
MAX_REL_PATH = 1024
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

def canonical_root(raw: str | Path, *, base: Path | None = None) -> Path: ...
def root_id(root: Path) -> str: ...                       # sha256(normcase(realpath))[:16]
def norm_key(path: Path) -> str: ...                      # normcase(realpath(abspath))
def is_reparse_point(st: os.stat_result) -> bool: ...      # getattr(st, "st_file_attributes", 0) & 0x400
def is_junction(path: Path) -> bool: ...                  # Windows: reparse tag 0xA000000C 또는 3.12 is_junction()
def is_link(path: Path) -> bool: ...
def link_reason(path: Path) -> str: ...                   # symlink | reparse | none
def is_within(root: Path, target: Path) -> bool: ...
def rel_posix(root: Path, target: Path) -> str: ...       # 밖이면 CFB-E123
def resolve_input(root: Path, raw: str | Path, *, must_exist: bool = True,
                  must_be_file: bool = False) -> Path: ...
def check_out_path(path: Path, *, allow_dir: bool = False,
                   forbid_within: Path | None = None) -> Path: ...
def check_db_path(db: Path) -> Path: ...
def ensure_dir(path: Path) -> Path: ...
def resolve_repo(raw: str | Path) -> RepoInfo: ...
def resolve_repo_head(repo: Path) -> tuple[str, str, bool | None]: ...   # (head, source, dirty)
def _head_via_git(repo: Path) -> str | None: ...
def _head_via_files(repo: Path) -> str | None: ...        # .git/HEAD, refs, packed-refs, worktree gitdir
```

동작 계약:
- `resolve_input`: `expanduser` → 상대면 `root` 기준 → `realpath`. **봉인이 먼저**(루트 밖이면 존재 여부와 무관하게 오류). 링크/정션은 `must_be_file` 여부와 상관없이 거부(`CFB-E119`). 루트 자신은 허용.
- `check_out_path`: 쓰기 경로. 대상 또는 조상이 링크/정션이면 `E119`. 기존 대상이 디렉터리인데 파일을 쓰려 하면 `E104`. `forbid_within`(저장소) 안이면 `E109`.
- `resolve_repo`: `expanduser`→`abspath`→`realpath`. 존재·디렉터리 확인(`E106`), 링크/정션이면 `E107`. `root_id` 계산. HEAD·dirty 해석은 실패해도 치명 아님(`head=""`, `source="none"`, 경고 `CFB-W017`).
- `_head_via_git`: `git -C <repo> rev-parse HEAD` (timeout 10s, stdout 200바이트 상한, exit 0만 채택). `git`이 없으면 `FileNotFoundError` → None.
- `_head_via_files`: `<repo>/.git`이 **디렉터리**면 `HEAD` 읽기(`ref: refs/heads/x` → `refs/heads/x` 파일, 없으면 `packed-refs`), **파일**이면 `gitdir: <path>`를 따라가 같은 규칙(worktree). 40/64 hex 소문자만 채택. 그 외 None.
- 8.3 단축명: `os.path.realpath`가 Windows에서 긴 이름으로 풀지 못하는 경우가 있으므로 `root_id`·비교는 `normcase(realpath)`로 하고, **표시는 원문 그대로** 쓴다(§16.2).
- `is_reparse_point`는 **`getattr(st, "st_file_attributes", 0)`**을 써야 한다. POSIX의 `os.stat_result`에는 그 속성이 없어 `st.st_file_attributes`는 `AttributeError`다(A-M5). Windows에서도 값이 `None`일 수 있으므로 `(value or 0) & FILE_ATTRIBUTE_REPARSE_POINT`.
- `is_link`: `os.lstat` + `stat.S_ISLNK` **또는** `is_junction`. `os.path.islink`는 Windows 정션을 `False`로 본다(A-M5). 정션 판정은 `st_reparse_tag == 0xA000000C`(IO_REPARSE_TAG_MOUNT_POINT)이고, Python 3.12+에서는 `Path.is_junction()`을 우선 쓴다.

### 5.5 `money.py` — microUSD

```
MICRO_PER_USD = 1_000_000
MAX_USD = Decimal("1000000")
MAX_MICROS = 1_000_000 * MICRO_PER_USD
_USD_RE = re.compile(r"[0-9]+(?:\.[0-9]{1,12})?\Z")

def parse_usd(value: str | Decimal, *, allow_zero: bool = True) -> int: ...
def format_micros(micros: int) -> str: ...                # "0.0042", "1.50"
def micros_to_arg(micros: int) -> str: ...                # budgetctl --actual-usd 용 "0.0042"
def from_json_number(value: Decimal, *, field: str = "total_cost_usd") -> tuple[int, bool]: ...
                              # (micros, 반올림 발생 여부)
def validate_micros(micros: int, *, field: str = "micros") -> int: ...
```

계약:
- `int`/`float` **거절**(`CFB-E104`, 타입 오류). 화폐는 문자열 또는 `Decimal`만 받는다.
- **표기**는 소수 12자리까지 받지만, **microUSD로 정확히 표현되지 않으면 `CFB-E120`**이다(예: `0.0000001` USD = 0.1 micro). **설정 금액은 반올림하지 않는다** — 사람이 정한 상한이 1 micro 틀어지면 안 된다(v1.1·A-M6).
- `from_json_number`: **보고된** 비용(`total_cost_usd`)만 `Decimal`을 6자리로 `ROUND_HALF_UP`한다. 음수·비유한·상한 초과는 `CFB-E121`. 두 번째 반환값(반올림 여부)이 `True`면 호출자가 `CFB-W018`을 남긴다. `parse_headless_json`은 이 예외를 **잡아** `total=None`+`W003`으로 바꾼다(§9.2) — 보고값이 이상하다고 수집 자체를 실패시키지 않는다.
- `micros_to_arg`는 소수 6자리까지만 만들므로 budgetctl의 9자리 상한 안이다(0.4123 → `"0.4123"`).
- `format_micros`: 정수부 + 소수부(최소 2자리, 뒤 0 제거). `-` 유지.
- 0은 허용(`free-local` 구독 실행). `max_cost_usd`는 0 거절(`> 0`).

### 5.6 `config.py` — 설정

```
@dataclass(frozen=True)
class BridgeCfg: version:int; default_mode:str; reconcile_after_min:int; actor:str
@dataclass(frozen=True)
class RepoCfg: path:str; allow_dirty:bool
@dataclass(frozen=True)
class LedgerCfg: dir:str; db:str
@dataclass(frozen=True)
class LocalCfg: command:str; args:tuple[str,...]; prompt_arg:bool; timeout_sec:int; model:str
@dataclass(frozen=True)
class CloudCfg: base_url:str; routine_id:str; token_env:str; research_preview:bool
                anthropic_beta:str; timeout_sec:int; allow_insecure_loopback:bool
                body_extra:Mapping[str,Any]
@dataclass(frozen=True)
class LimitsCfg: per_task_per_hour:int; per_account_per_hour:int; window_sec:int
@dataclass(frozen=True)
class BudgetCfg: enabled:bool; budgetctl:str; db:str; model:str
                 hard_cap_micros:int; ttl_sec:int; settle_estimate:bool
                 # v1.1: default_max_cost_micros 삭제(어디에서도 읽히지 않았다, A-M1)
@dataclass(frozen=True)
class JournalCfg: enabled:bool; command:str; db:str; required:bool; run_prefix:str; timeout_sec:int
@dataclass(frozen=True)
class RedactionCfg: extra_patterns:tuple[str,...]; max_capture_bytes:int

@dataclass(frozen=True)
class Config:
    path: Path; dir: Path; sha256: str
    bridge: BridgeCfg; repo: RepoCfg; ledger: LedgerCfg
    local: LocalCfg; cloud: CloudCfg; limits: LimitsCfg
    budget: BudgetCfg; journal: JournalCfg; redaction: RedactionCfg
    warnings: tuple[str, ...]
    def ledger_dir(self) -> Path: ...
    def ledger_db(self) -> Path: ...
    def evidence_dir(self) -> Path: ...
    def attempts_dir(self) -> Path: ...
    def patterns(self) -> tuple[tuple[str, str], ...]: ...
    def actor(self, env: Mapping[str,str]) -> str: ...

def find_config_path(explicit: str | None, *, cwd: Path | None = None) -> Path: ...
def load_config(path: str | Path | None = None, *,
                env: Mapping[str, str] | None = None) -> Config: ...
def parse_config(doc: TomlDoc, *, path: Path, env: Mapping[str,str]) -> Config: ...
```

검증 규칙(전부 §3.1 표). 추가 규칙:
- `[ledger].dir`이 `repo.path` 안을 가리키면 `CFB-E109`.
- `cloud`가 `default_mode`이거나 `routine_id`가 비어 있으면 `plan`/`fire`에서 `CFB-G013`(설정 로드 자체는 통과 — 로컬만 쓰는 사람을 막지 않는다).
- `base_url`: `urlparse` 결과가 `scheme in ("https","http")`, `netloc` 비어 있지 않음, `path in ("","/")`, `query`/`fragment` 없음, **userinfo(`user:pass@`) 없음**. `http`는 `netloc`이 loopback(`127.0.0.1`,`::1`,`localhost`) **그리고** `allow_insecure_loopback=true`일 때만(`CFB-E109`).
- `journal.enabled=true`인데 `journal.command`가 없으면 `plan`은 `W029`, `fire`는 `journal.required`에 따라 `G014`/`W029`(§7.7). `journal.db`가 비어 있으면 인자를 넘기지 않는다(run-journal 기본 경로·`RUN_JOURNAL_DB`).
- **actor 해석은 config 로드 뒤에 한다**(D25): `--actor` > `CFB_ACTOR` > `config.bridge.actor` > `"local-user"`. v1.0의 `main()` 순서(actor 5단계, config 6단계)는 actor가 아직 없는 config를 참조했다.
- `body_extra_json`: `json.loads`로 객체 확인. 본문 병합 시 `prompt`/`metadata` 키를 덮어쓰려 하면 `CFB-E103`.
- 비밀값 흔적: 문자열 값에 `SECRET_PATTERNS`가 걸리면 `CFB-E109` + 힌트("자격증명은 환경변수 이름만").
- 경고: `repo.path`가 없으면 `plan`은 `CFB-W017`(HEAD 미해석), `fire`는 실패(`CFB-E106`).

### 5.7 `task.py` — 작업

```
def load_task(path: str | Path, *, repo_root: Path | None = None,
              max_cost_micros: int | None = None) -> Task: ...
def parse_task(doc: Any, *, source: str, repo_root: Path | None = None,
               max_cost_micros: int | None = None) -> Task: ...
def task_fingerprint(task: Task) -> str: ...              # 정규 JSON sha256
def with_head(task: Task, head: str) -> Task: ...
def task_summary(task: Task) -> dict[str, Any]: ...       # plan/report용(비밀 없음)
def task_from_snapshot(row: Mapping[str, Any], *, source: str = "ledger") -> Task: ...
                              # 원장 스냅샷(acceptance_json 포함)에서 Task를 복원 — collect가 쓴다
```

계약:
- 파일: `--task` 경로, 없으면 `CFB-E101`. 크기 ≤ `MAX_TASK_BYTES`(`E111`), UTF-8(`E112`), JSON 객체(`E113`), 중복 키(`E113`), `NaN`(`E113`).
- `parse_task`는 §3.2 표를 **전부** 검사한다. 위반은 `E114`/`E115`/`E116`/`E117`/`E109`/`E111`.
- `max_cost_micros`가 주어지면 `task.max_cost_micros > max_cost_micros`일 때 `CFB-G003`(예산 상한 초과) — `plan`/`fire` 양쪽에서 같은 판정.
- `grep.pattern`: `re.compile` 성공 + **선형 안전 검사**(§15.5: 중첩 수량자·역참조·`(?=` 뒤 수량자 조합 거부) → `E116`.
- 경로 검사(`check.path`): 저장소 안 상대 경로만, `..`·절대·드라이브 문자·UNC·역슬래시 거부(정규화하지 않는다 — Windows 표기 혼입을 조용히 받으면 봉인이 흔들린다). 저장소가 아직 없으면(`plan` 전) **문법만** 검사하고 존재는 collect에서 판정.
- `executor.local.prompt_arg=true`면 **조립된 프롬프트가 8 KiB 이하**여야 한다. `parse_task`가 아니라 `evaluate_gates` G1이 `prompt.assemble` 결과로 검사한다(`CFB-E111`). 그렇지 않으면 게이트를 다 통과한 뒤 스폰 직전에 실패한다(A-M8).

### 5.8 `prompt.py` — 프롬프트 조립 (결정적)

```
def assemble(task: Task, *, head: str, config: Config,
             mode: str = "") -> Prompt: ...
def template(task: Task, *, head: str, max_cost_micros: int) -> str: ...
```

템플릿(바이트 단위 고정. `{}`는 값 치환, 빈 값이면 그 줄을 **넣지 않는다**):

```
# 작업 {task_id}: {title}

저장소 HEAD: {head}
비용 상한: ${usd}
모드: {mode}

## 요청

{prompt}

## 수용 기준

아래 항목을 모두 만족해야 한다. 만족하지 못한 항목이 있으면 그 사실을 보고에 적는다.
{각 항목: "- [{id}] {text}"}

## 금지

{태그가 있으면: "- 다음 동작은 하지 않는다: {tags}. 필요하면 멈추고 보고한다."
 없으면:   "- 이 작업은 파일 읽기·분석·수정까지만 한다. 커밋·푸시·발송·결제·삭제·서명은 하지 않는다."}
- 저장소 밖 파일을 수정하지 않는다.
- 비밀값(토큰·키)을 출력에 쓰지 않는다.

## 보고

마지막에 JSON 한 개를 출력한다:
{"summary": "...", "changed_files": ["..."], "acceptance": [{"id": "AC1", "ok": true, "note": "..."}], "blocked": false}
```

계약:
- 정규화: `normalize_text` 1회(치환 후 전체). 각 항목은 한 번만 정규화(이중 정규화 금지 — 개행이 달라진다).
- 길이: 조립 결과 `MAX_PROMPT_BYTES` 초과 시 `CFB-E111`(잘라서 보내지 않는다). `title`/`prompt` 쪽 상한이 먼저 걸리므로 실제로는 acceptance가 많은 경우에만 난다.
- 결정성: 같은 `task`+`head`+`max_cost`면 같은 바이트. `mode`는 프롬프트에 들어가되(클라우드에서는 창 다름 안내) 해시는 **프롬프트 전체**로 계산한다.
- 금지 태그가 있으면 프롬프트에 태그 이름을 **한국어+영문 병기**로 넣는다(`pay(결제)`).
- `Prompt.sha256`은 `normalize_text` 결과의 UTF-8 바이트 해시.
- 경고: 어휘 스캔(§7.3)에서 태그 어휘가 발견됐는데 `forbidden_tags`에 없으면 `CFB-W002`(거절 아님).
### 5.9 `gate.py` — 실행 전 게이트

```
def idem_key(task: Task, prompt_sha256: str, head: str, mode: str) -> str: ...
def idem_material(task: Task, prompt_sha256: str, head: str, mode: str) -> dict[str, Any]: ...
def approval_digest(task_id: str, prompt_sha256: str, head: str, mode: str,
                    forbidden_tags: Sequence[str], expires_ms: int) -> str: ...   # v1.1: mode 포함(D19)
def budget_idem_key(idem_key: str, attempt_id: str) -> str: ...   # sha256("cfb-budget/1"+idem+":"+attempt_id) — D17
def journal_step_key(idem_key: str, attempt_id: str) -> str: ...  # sha256("cfb-journal/1"+idem+":"+attempt_id) — D20
def evaluate_gates(config: Config, task: Task, ledger: Ledger, repo: RepoInfo,
                   *, mode: str, approval_hash: str | None = None,
                   allow_preview: bool = False, again: bool = False,
                   reason: str = "", now: int | None = None,
                   env: Mapping[str, str] | None = None,
                   budget: BudgetClient | None = None,
                   journal: JournalClient | None = None) -> GateResult: ...
def rate_usage(ledger: Ledger, *, task_id: str, window_sec: int,
               now: int) -> tuple[int, int]: ...          # (작업, 계정)
def forbidden_scan(text: str) -> tuple[str, ...]: ...      # 어휘 스캔(경고용)
def make_approval(task: Task, prompt_sha256: str, head: str, *, mode: str,
                  reason: str, expires_min: int, actor: str, now: int) -> Approval: ...   # v1.1: mode
def record_refusal(ledger: Ledger, task: Task, result: GateResult, *,
                   mode: str, config: Config, actor: str, now: int) -> Attempt | None: ...
                   # **증거 먼저 → blocked 행 나중**(D10: 증거 없는 종결 금지). 증거 쓰기는 collect가 소유한다.
```

`evaluate_gates`는 **부작용이 있는 단계(예산 예약)를 하지 않는다**. 예약은 `fire`의 `reserve_budget()`에서 따로 한다(§7.4). 따라서 `plan`도 같은 함수를 안전하게 부를 수 있다.

### 5.10 `budget.py` — budgetctl 클라이언트

```
@dataclass(frozen=True)
class SettleResult:
    ok: bool
    state: str                    # settled | void | error
    code: str                     # "OK" | CFB-G0xx
    detail: str
    warnings: tuple[str, ...]

class BudgetClient:
    def __init__(self, config: Config, *, runner: Callable[..., subprocess.CompletedProcess] | None = None,
                 timeout_sec: float = 20.0) -> None: ...
    def available(self) -> tuple[bool, str]: ...                     # (있다, 버전/이유)
    def gate(self, *, task_id: str, est_micros: int, idem_key: str,
             budget_idem_key: str, ttl_sec: int) -> BudgetDecision: ...
             # `idem_key`는 cfb의 논리 키(로그·매핑용), `budget_idem_key`가 budgetctl에 넘기는 값(D17)
    def settle(self, reservation_id: str, micros: int) -> SettleResult: ...
    def void(self, reservation_id: str) -> SettleResult: ...
    def status(self) -> dict[str, Any]: ...
    def price_models(self) -> tuple[str, ...]: ...
    def _run(self, args: Sequence[str]) -> subprocess.CompletedProcess: ...
```

계약(v1.1은 §0.10의 실측과 **한 줄도 다르지 않게** 구현한다):
- 명령: `<budgetctl> --db <db> --json <sub> …` (`shell=False`, `timeout=20.0`(고정 — 설정 키를 두지 않는다), `encoding="utf-8"`, `errors="strict"`, `creationflags` 없음). 전역 옵션 `--db`·`--json`은 서브커맨드 **앞**에 둔다(둘 다 허용되지만 한 모양으로 고정).
- `gate`: `gate --job cfb:<task_id> --model <budget.model> --est-usd <micros_to_arg(est)> --idem-key <budget_idem_key> --ttl <ttl>`.
  - exit 0 + JSON `allowed=true` → `BudgetDecision(True, reservation_id, "OK", reason, est, raw)`. `idempotent_hit=true`면 **같은 예약이 이미 살아 있다**(크래시 재시도) — `W037`로 보이게 하고 그 예약을 쓴다.
  - exit 3 + JSON `allowed=false` → `allowed=False`. 코드 매핑은 **전수**다:
    | budgetctl | 의미 | cfb |
    |---|---|---|
    | `BC-D001` | 킬 스위치 | `CFB-G004` |
    | `BC-D002` | 쿨다운 | `CFB-G005` |
    | `BC-D003` | 금액 한도 | `CFB-G002` |
    | `BC-D004` | 호출 수 한도 | `CFB-G002` |
    | `BC-D005` | **정산된 멱등키 재사용** | `CFB-G011` |
    | 그 밖 | 알 수 없는 거절 | `CFB-G002` |
  - exit **1**(사용법·설정·금액·단가: `BC-U*`/`BC-E1*`/`BC-E2*`, 예: 단가 미등록 `BC-E201`, TTL `BC-U005`) → **`CFB-G016`**(예산 선행조건 불충족, "게이트 사용 불가"가 아니다 — A-H2). 상세에 budgetctl 코드를 그대로 적는다.
  - exit 4·5·6(`BC-E3*`/`BC-S*`/`BC-S404`) → `CFB-G001`(게이트 사용 불가, fail-closed).
  - 실행 파일 없음·JSON 아님·`reservation_id` 없음 → **`CFB-G001`**.
  - stderr는 200바이트만 상세에 넣는다(리다크션).
- **TTL**(D18): `ttl = min(BUDGET_TTL_MAX, max(budget.ttl_sec, timeout_sec + 120))`. `timeout_sec` 최대 86400이므로 클램프가 없으면 `BC-U005`로 fire가 막힌다(A-H2 실측: 86520 거절).
- `settle`: exit 0 → ok(`idempotent=true`도 ok). `BC-E301`(예약 없음)·`BC-E303`(이미 void)·**`BC-E302`**(다른 금액/정산된 예약)는 `ok=False` 경고(치명 아님, `CFB-W005`). 그 밖은 `ok=False`.
- `void`: exit 0 → ok. **이미 void면 budgetctl이 `idempotent:true`로 exit 0**을 준다(실측). `BC-E301`·`BC-E302`(정산된 예약)는 `ok=False` + `W005`.
- `price_models`: `price list --json` → `prices[].model` 집합. 실패 시 빈 튜플(doctor가 경고).
- **`budget.enabled=false`**면 `gate`는 `BudgetDecision(True, None, "OK", "budget disabled", est, {})`를 돌려주고 `settle`/`void`는 `ok=True, state="skipped"`. 이 모드의 시도는 `budget_settled=1`·`reservation_id=NULL`로 기록된다(미정산으로 보이지 않게). `doctor`가 경고하고 `evidence.budget`은 `{reservation_id:null, est_micros:0, settled:true, settled_micros:null}`이 된다.

### 5.11 `executor.py` — 실행기 2종

```
@dataclass(frozen=True)
class CapturePaths:
    stdout: Path; stderr: Path; meta: Path
    def make(self) -> "CapturePaths": ...

def child_env(base: Mapping[str, str], *, drop_names: Sequence[str]) -> dict[str, str]: ...
def run_local(config: Config, prompt: str, *, cwd: Path, capture: CapturePaths,
              patterns: Sequence[tuple[str, str]],
              on_spawn: Callable[[int], None] | None = None,
              env: Mapping[str, str] | None = None) -> ExecOutcome: ...
                              # on_spawn(pid)은 스폰 성공 직후 1회 호출된다(fire가 planned→fired 전이에 쓴다)
def argv_for(config: Config, *, prompt: str) -> tuple[list[str], bytes | None]: ...
    # [command] + args + (["--model", model] if model else []) + ([prompt] if prompt_arg else [])
def hash_argv(argv: Sequence[str], stdin_bytes: bytes | None) -> str: ...   # 증거 executor.argv_sha256
def kill_tree(proc: subprocess.Popen[bytes], *, grace_sec: float = 3.0) -> bool: ...
def fire_cloud(config: Config, prompt: str, *, attempt_id: str, task_id: str,
               idem_key: str, patterns: Sequence[tuple[str, str]],
               env: Mapping[str, str] | None = None) -> CloudOutcome: ...
def build_url(config: Config) -> str: ...
def build_body(config: Config, prompt: str, *, attempt_id: str, task_id: str,
               idem_key: str) -> bytes: ...
def _post(url: str, headers: Mapping[str, str], body: bytes, *, timeout_sec: float,
          allow_http_loopback: bool, max_bytes: int) -> tuple[int, dict[str, str], bytes]: ...
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None
```

`run_local` 계약:
- `argv_for`: `[command] + list(args)`; `model`이 있으면 `+ ["--model", model]`; `prompt_arg=True`면 `+ [prompt]`(8 KiB 상한 — 게이트 G1이 미리 검사, §5.7), 아니면 프롬프트는 stdin으로.
- `cwd=repo`(실제 경로), `stdout=PIPE`, `stderr=PIPE`, `env=child_env(os.environ, drop_names=[cloud.token_env])`, `close_fds=True`, POSIX `start_new_session=True`, Windows `creationflags=CREATE_NEW_PROCESS_GROUP|CREATE_NO_WINDOW`(콘솔 팝업 방지). **stdin**: `prompt_arg=false`면 `PIPE`(프롬프트를 쓴다), `prompt_arg=true`면 **`DEVNULL`**(파이프를 열어 두면 실행기가 입력을 기다린다 — A-M10).
- **파이프 교착 방지**: stdout·stderr를 각각 스레드 2개로 읽어 `max_capture_bytes`까지 보관, 초과분은 버리고 개수만 센다. `proc.wait(timeout)`으로 대기.
- 시간 초과: `kill_tree` → `ExecOutcome(kind="timeout", timed_out=True, killed=True, exit_code=-1, error_code="CFB-X003")`.
- 스폰 실패(`FileNotFoundError`, `OSError`) → `kind="failed"`, `error_code="CFB-X002"`, `exit_code=None`.
- 캡처 저장: 원문을 **메모리에서** `neutralize_escapes` → `sanitize_controls` → `redact` → `redact_env` 순서로 처리한 뒤 `stdout.log`/`stderr.log`에 원자적 쓰기. 해시·바이트는 **처리 후** 값을 쓴다(증거와 일치).
- `meta.json`: `{argv_sha256, cwd, exit_code, pid, timed_out, killed, started_ms, finished_ms, stdout_bytes, stderr_bytes, redactions, controls_removed, osc_neutralized}`.
- 종료 코드: `proc.returncode`가 음수(POSIX 신호)면 그대로 저장하되 `exit_code = -1`로 정규화하고 `warnings += ("CFB-W019",)`(신호 종료).

`fire_cloud` 계약:
- 사전: `base_url`·`routine_id`·토큰 존재. `token`은 `env[token_env]`에서 읽고 **지역 변수 밖으로 내보내지 않는다**.
- 요청: `POST`, 헤더 `Authorization: Bearer <token>`, `Content-Type: application/json`, `Accept: application/json`, `User-Agent: cc-fire-bridge/0.1.0`, `anthropic-beta`(설정 시).
- 본문: `{"prompt": str, "metadata": {"task_id","attempt_id","idem_key","tool_version"}}` + `body_extra` 병합(충돌 키 거절은 설정 단계에서).
- 리다이렉트: **거부**(`_NoRedirect`) → 3xx는 `CFB-X010`.
- 응답:
  - 200/201/202: JSON 파싱(≤ 64 KiB). `session_id = data.get("session_id") or data.get("id")`, `session_url = data.get("session_url") or data.get("url")`. **`session_url`은 `text.sanitize_url`을 통과시킨 값만 저장**하고, 쿼리·프래그먼트·userinfo가 있었으면 `W004`를 덧붙인다(D26). https가 아니면 `session_url=None`+`W004`. 둘 다 없으면 `kind="fired"` + `CFB-W004`(세션 모름 — 나중에 `unconfirmed`).
  - 401/403: `kind="blocked"`, `CFB-G012`.
  - 429: `kind="blocked"`, `CFB-G009`, `retry_after`(정수 초, 없으면 60).
  - 400/404/409/422: `kind="blocked"`, `CFB-X007`.
  - 500~599: `kind="unconfirmed"`, `CFB-X008`.
  - 연결 실패(`URLError` 중 `reason`이 `socket.timeout`/`ssl` 제외) → `kind="failed"`, `CFB-X006`.
  - **전송 후 읽기 타임아웃**(`TimeoutError`/`socket.timeout`) → `kind="unconfirmed"`, `CFB-X006`.
  - JSON 아님/크기 초과 → `kind="unconfirmed"`, `CFB-X009`/`CFB-X011`(2xx였으므로 실행됐을 수 있다).

### 5.12 `collect.py` — 수집·판정

```
def parse_headless_json(text: str, *, patterns: Sequence[tuple[str, str]] = ()) -> HeadlessResult: ...
def evaluate_acceptance(task: Task, repo: RepoInfo, *, pre_hashes: Mapping[str, str],
                        result_text: str) -> Acceptance: ...
def hash_targets(task: Task, repo: RepoInfo) -> dict[str, str]: ...     # fire 시점 기록 → attempts.pre_hashes_json(D21)
def load_pre_hashes(ledger: Ledger, attempt: Attempt) -> dict[str, str]: ...   # 원장 우선, 없으면 meta.json(로컬)
def collect(ledger: Ledger, config: Config, attempt: Attempt, task: Task, *,
            source: str,                  # "local" | "file" | "fetch"
            path: Path | None = None, patterns: Sequence[tuple[str, str]] = (),
            env: Mapping[str, str] | None = None,
            journal: JournalClient | None = None,
            now: int | None = None) -> tuple[Attempt, dict[str, Any]]: ...
def build_evidence(ledger: Ledger, config: Config, attempt: Attempt, task: Task,
                   *, acceptance: Acceptance, headless: HeadlessResult | None,
                   result_excerpt: str, warnings: Sequence[str], error: CfbError | None,
                   now: int) -> dict[str, Any]: ...
def write_evidence(config: Config, evidence: Mapping[str, Any],
                   *, task_id: str, attempt_id: str, latest: bool = True) -> tuple[Path, str]: ...
                              # attempt 파일(불변) + latest.json(현재 뷰) 쓰기. 반환은 attempt 경로·해시
def write_blocked_evidence(config: Config, task: Task, *,
                           attempt_id: str, attempt_seq: int, mode: str, idem_key: str,
                           pre_hashes: Mapping[str, str], error: CfbError,
                           warnings: Sequence[str] = (), patterns=(), env=None,
                           now: int | None = None) -> tuple[Path, str]: ...
                              # **행 삽입 전**에 쓴다(증거→행, D10). Attempt 객체가 아직 없다.
def assert_redacted(obj: Any, *, patterns, env_values) -> None: ...   # text.py 재수출 금지, 여기서 호출만
```

`parse_headless_json` 규칙(고정):
1. 입력은 이미 리다크션된 텍스트일 수 있다(§15.3). 길이 상한 `MAX_LOG_BYTES`.
2. 줄 단위로 **뒤에서부터** 스캔. `line.strip()`이 `{`로 시작하고 `}`로 끝나며 `json.loads`가 dict를 내면 그 줄을 채택. 최대 200줄까지 본다.
3. 채택 실패 시: 전체 텍스트가 단일 JSON 객체면 채택. 아니면 `found=False`.
4. 필드 추출(전부 선택): `type`(str), `subtype`(str), `is_error`(bool), `result`(str, ≤ 100 KB), `session_id`(str), `total_cost_usd`(Decimal→micros), `num_turns`(int), `duration_ms`(int).
5. `total_cost_usd`가 없거나 타입이 숫자/숫자 문자열이 아니면 `total_micros=None`, `cost_source="unknown"`, `CFB-W003`. **음수·비유한·상한 초과(`E121`)도 같은 처리**(`total=None`+`W003`) — 보고값이 이상하다고 수집을 실패시키지 않는다(v1.1·§9.4와 일치).
6. `type`이 있는데 `"result"`가 아니면 `CFB-W020`(마지막 객체가 결과가 아님) — 그래도 채택.
7. `json.loads(..., parse_float=Decimal, parse_constant=_reject)`.

`evaluate_acceptance` 규칙:
- `file_exists`: `resolve_input(repo, path)` 존재 + 파일. 링크/정션 → `fail`.
- `file_changed`: `pre_hashes[path]`와 현재 `sha256` 비교. fire 시점에 없던 파일이면 `pass`(생성). `pre_hashes`에 없으면 `unverified`. **`pre_hashes`는 원장(`attempts.pre_hashes_json`)에서 읽는다** — v1.0은 로컬 `meta.json`만 봐서 클라우드 시도가 항상 `unverified`였다(A-H3).
- `grep`: 경로가 파일이면 그 파일, 디렉터리면 재귀(`max_files` 상한, 링크 제외, 1 MiB 이하 파일만). `min_matches` 이상이면 `pass`. 정규식은 **줄 단위** 적용, 각 줄 2 KB까지만. **시간 예산**(D23): 파일 하나에 2초, 전체 30초를 넘기면 그 시점에서 멈추고 `unverified` + `detail`("정규식 시간 예산 초과: <n>파일째") + `W032`. 남은 ReDoS 위험을 여기서 끊는다. 예산 검사는 **줄을 넘길 때마다** `time.monotonic()`으로 한다(정규식 한 번이 2초를 넘으면 그 파일에서 멈춘다).
- `result_contains`: headless `result` 문자열에 `value`가 있으면 `pass`. `result`가 없으면 `unverified`.
- `manual`: 항상 `unverified`(사람 몫).
- `overall`: `fail` 하나라도 → `fail`; 아니고 `unverified` 있으면 → `unverified`; 전부 `pass` → `pass`; 수집 전 → `not_run`.
- 판정 중 예외(권한·디스크)는 그 항목만 `unverified` + `detail`에 사유(리다크션).
- **`--from-file`의 정체성 검사**(v1.1·A-M11): 파일이 `cfb-evidence/1`이면 ① `schema` ② `attempt_id` 일치 ③ `task_id` 일치를 확인한다. 하나라도 다르면 `CFB-E118`(다른 시도의 증거를 붙이지 않는다). headless JSON이면 identity 검사 없이 `cost`·`session_id`만 쓴다.

### 5.13 `reconcile.py`

```
def stale_attempts(ledger: Ledger, *, after_min: int, now: int) -> list[Attempt]: ...
def reconcile(ledger: Ledger, config: Config, *, after_min: int | None = None,
              now: int | None = None, dry_run: bool = False,
              patterns=(), env=None) -> dict[str, Any]: ...
def resolve(ledger: Ledger, config: Config, *, attempt_id: str, as_status: str,
            reason: str, actor: str, now: int | None = None,
            patterns=(), env=None) -> tuple[Attempt, Path]: ...
```

- `stale_attempts`: `status IN ('planned','fired')` AND `now - updated_ms >= after_min*60_000` AND `created_ms <= now`. `planned`은 `created_ms` 기준으로 **정수** `max(120_000, after_min*60_000//2)`을 쓴다(스폰 전 크래시는 더 빨리 드러나야 한다). v1.0은 `/2`(float)를 적어 `>=` 비교에 float가 섞였다(A-M13).
- `reconcile`: 각 시도에 **증거 먼저**(`status:"unconfirmed"`, `cost_source:"unknown"`, `budget.settled=false`) → `unconfirmed` 전이 → `reconcile` 이벤트 + `CFB-W021`. `dry_run`이면 목록만. 증거 쓰기는 `collect.write_evidence()`를 부른다(L8→L7 import는 층위상 허용).
- `resolve`: `--as collected|failed`만. `collected`는 `cost_micros=None`이면 `settle_estimate` 설정에 따라 추정 정산(`CFB-W003`), `failed`는 예약이 살아 있으면 `void`가 아니라 **추정 정산**(실행됐을 수 있으므로) — `--no-settle` 플래그가 있으면 정산을 건너뛰고 `budget.settled=false`로 남긴다. `reason`은 8자 이상(`CFB-U009`).

### 5.14 `report.py`

```
def build_report(ledger: Ledger, *, since_ms: int, task_id: str | None = None,
                 now: int | None = None) -> dict[str, Any]: ...
def render_markdown(report: Mapping[str, Any]) -> str: ...
def build_status(ledger: Ledger, config: Config, *, now: int | None = None) -> dict[str, Any]: ...
def next_action(status: Mapping[str, Any]) -> str: ...     # 사람에게 다음 한 줄
```

`build_report`는 원장만 읽는다(파일 스캔 없음). 필드:
`schema, generated_at, window:{since,until}, root:{path,root_id}, totals:{by_status, attempts, live, unconfirmed, blocked, failed, collected, cost_micros, cost_usd, unsettled}, tasks:[{task_id,title,latest:{attempt_id,status,at,cost_usd,acceptance_overall},counts}], unconfirmed:[{attempt_id,task_id,mode,created_at,age_min,next}], chain:{ok,events,head,anchor_status}, limits:{task_hour,account_hour,per_task,per_account}, warnings:[...]`.

### 5.15 `ledger.py` — 원장 API

```
class Ledger:
    @classmethod
    def open(cls, config: Config, *, create: bool = False,
             readonly: bool = False) -> "Ledger": ...
    @classmethod
    def init(cls, config: Config, *, actor: str, now: int | None = None) -> dict[str, Any]: ...
    # ── 신원·상태 ──────────────────────────────────────────────
    def identity(self) -> str: ...                 # ours | empty | future | not_ours | corrupt
    def meta(self, key: str) -> str | None: ...
    def verify_chain(self, *, limit: int | None = None) -> ChainStatus: ...
    def stats(self) -> dict[str, Any]: ...
    # ── 쓰기(전부 트랜잭션 안) ────────────────────────────────
    def upsert_task(self, task: Task, *, now: int) -> str: ...      # task_fp(정규 JSON 해시) 반환
        # INSERT ... ON CONFLICT(task_fp) DO NOTHING. **UPDATE·REPLACE 금지**(tasks_no_update/tasks_no_overwrite).
        # 같은 task_fp인데 내용 필드가 다르면 `CFB-D013`(스냅샷 불변, D16).
    def insert_planned(self, *, task: Task, attempt_id: str, mode: str,
                       idem_key: str, est_micros: int, approval: Approval | None,
                       pre_hashes: Mapping[str, str],
                       reservation_id: str | None = None,
                       actor: str, now: int) -> Attempt: ...
    def insert_blocked(self, *, task: Task, mode: str, idem_key: str,
                       error: CfbError, actor: str, now: int,
                       approval_hash: str | None = None) -> Attempt: ...
    def transition(self, attempt_id: str, to_status: str, *, actor: str, now: int,
                   finished_ms: int | None = None,          # v1.1(D15): 종결 상태면 **필수**
                   error: CfbError | None = None, cost_micros: int | None = None,
                   cost_source: str | None = None, exit_code: int | None = None,
                   session_id: str | None = None, session_url: str | None = None,
                   evidence_path: str | None = None, evidence_sha256: str | None = None,
                   reservation_id: str | None = None, est_micros: int | None = None,
                   budget_settled: bool | None = None,
                   warnings: Sequence[str] = ()) -> Attempt: ...
    def add_acceptance(self, attempt_id: str, acceptance: Acceptance, *, now: int) -> int: ...
    def record_call(self, *, task_id: str, attempt_id: str | None, mode: str,
                    outcome: str, now: int) -> None: ...
    def add_approval(self, approval: Approval) -> None: ...
    def use_approval(self, approval_hash: str, attempt_id: str) -> bool: ...
        # UPDATE approvals SET used_attempt_id=? WHERE approval_hash=? AND used_attempt_id IS NULL
        # rowcount==1 → True. 0 → False(다른 프로세스가 먼저 씀) → 호출자는 **예약을 void하고 G007**
    def approve_events(self, *, event_type: str, task_id: str | None,
                       attempt_id: str | None, actor: str, payload: Mapping[str, Any],
                       now: int) -> str: ...       # 해시 반환
    # ── 읽기 ──────────────────────────────────────────────────
    def get_attempt(self, attempt_id: str) -> Attempt: ...
    def task_snapshot(self, task_fp: str) -> dict[str, Any]: ...
    def find_live_by_idem(self, idem_key: str) -> Attempt | None: ...
    def latest_attempt(self, task_id: str) -> Attempt | None: ...
    def list_attempts(self, *, status: Sequence[str] | None = None,
                      task_id: str | None = None, since_ms: int | None = None,
                      limit: int = 200) -> list[Attempt]: ...
    def count_calls(self, *, task_id: str, since_ms: int) -> tuple[int, int]: ...
    def get_approval(self, approval_hash: str) -> Approval | None: ...
    def acceptance_of(self, attempt_id: str) -> Acceptance: ...
    def close(self) -> None: ...
    def __enter__(self) -> "Ledger": ...
    def __exit__(self, *exc) -> None: ...
```

예외 규약:
- `open(create=False)`에서 파일 없음 → `CFB-D001`. `create=True`는 `init`만.
- `init`은 멱등: 이미 `ours`면 `{created: False, ...}` + 체인 검증 요약. `root_id`가 다르면 `CFB-D007`.
- `transition`은 §2.2 표를 코드에서 먼저 검사(`CFB-D010`), 이벤트 1건과 같은 트랜잭션. **종결 상태로 갈 때 `finished_ms`를 넘기지 않으면 `CFB-D013`**(DDL CHECK를 코드가 먼저 막는다 — 사용자에게 "원장 손상"으로 보이지 않게).
- `add_event`/`approve_events`는 payload를 넣기 전에 `redact`+`redact_env`+`sanitize_controls`를 적용하고, 적용 후 `assert_redacted`(패턴 포함)로 확인한다(`CFB-X013`). v1.0은 "이미 리다크션된 dict"라고만 적어 **호출자 실수 하나로 이벤트에 비밀값이 들어갈 수 있었다**(A-M14).
- 모든 쓰기는 `now`를 인자로 받는다(테스트 결정성). `now is None`이면 `models.now_ms()`.

---

## 6. 원장 (`ledger.py` + `_ddl.py`)

### 6.1 DDL (정확한 SQL — `_ddl.CORE_STATEMENTS`)

`PRAGMA`는 DDL이 아니라 연결 시 적용한다(§6.3). 아래 문장은 **순서대로** 실행한다.

```
CREATE TABLE IF NOT EXISTS meta (
  key           TEXT PRIMARY KEY CHECK (length(key) BETWEEN 1 AND 64),
  value         TEXT NOT NULL,
  updated_at_ms INTEGER NOT NULL CHECK (updated_at_ms >= 0)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS tasks (
  task_fp           TEXT PRIMARY KEY
                    CHECK (length(task_fp) = 64 AND task_fp NOT GLOB '*[^0-9a-f]*'),
  task_id           TEXT NOT NULL
                    CHECK (length(task_id) BETWEEN 3 AND 64
                           AND task_id NOT GLOB '*[^A-Za-z0-9._-]*'
                           AND substr(task_id, 1, 1) GLOB '[A-Za-z0-9]'),
  title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  prompt_sha256     TEXT NOT NULL CHECK (length(prompt_sha256) = 64
                                         AND prompt_sha256 NOT GLOB '*[^0-9a-f]*'),
  prompt_bytes      INTEGER NOT NULL CHECK (prompt_bytes BETWEEN 1 AND 32768),
  acceptance_hash   TEXT NOT NULL CHECK (length(acceptance_hash) = 64),
  acceptance_json   TEXT NOT NULL CHECK (length(acceptance_json) BETWEEN 2 AND 8192),
  forbidden_tags_json TEXT NOT NULL CHECK (length(forbidden_tags_json) <= 200),
  repo_head         TEXT NOT NULL CHECK (length(repo_head) IN (0, 40, 64)),
  max_cost_micros   INTEGER NOT NULL CHECK (max_cost_micros BETWEEN 1 AND 1000000000000),
  notes_hash        TEXT NOT NULL CHECK (length(notes_hash) = 64),
  first_seen_ms     INTEGER NOT NULL CHECK (first_seen_ms >= 0),
  updated_at_ms     INTEGER NOT NULL CHECK (updated_at_ms >= first_seen_ms)
);

CREATE INDEX IF NOT EXISTS idx_tasks_task_id ON tasks (task_id, first_seen_ms DESC);

CREATE TABLE IF NOT EXISTS attempts (
  attempt_id        TEXT PRIMARY KEY
                    CHECK (length(attempt_id) = 24
                           AND substr(attempt_id, 1, 4) = 'att-'
                           AND substr(attempt_id, 5) NOT GLOB '*[^0-9a-f]*'),
  attempt_seq       INTEGER NOT NULL CHECK (attempt_seq >= 1),
  task_fp           TEXT NOT NULL REFERENCES tasks(task_fp) ON DELETE RESTRICT,
  task_id           TEXT NOT NULL CHECK (length(task_id) BETWEEN 3 AND 64),
  idem_key          TEXT NOT NULL CHECK (length(idem_key) = 64
                                         AND idem_key NOT GLOB '*[^0-9a-f]*'),
  mode              TEXT NOT NULL CHECK (mode IN ('local','cloud')),
  status            TEXT NOT NULL
                    CHECK (status IN ('planned','fired','collected','unconfirmed','failed','blocked')),
  approval_hash     TEXT CHECK (approval_hash IS NULL OR length(approval_hash) = 64),
  budget_reservation_id TEXT CHECK (budget_reservation_id IS NULL
                                    OR length(budget_reservation_id) BETWEEN 1 AND 200),
  budget_est_micros INTEGER NOT NULL DEFAULT 0 CHECK (budget_est_micros >= 0),
  budget_settled    INTEGER NOT NULL DEFAULT 0 CHECK (budget_settled IN (0,1)),
  cost_micros       INTEGER CHECK (cost_micros IS NULL
                                OR (cost_micros >= 0 AND cost_micros <= 1000000000000)),
  cost_source       TEXT CHECK (cost_source IS NULL
                                OR cost_source IN ('headless_json','estimate','none','unknown')),
  exit_code         INTEGER CHECK (exit_code IS NULL OR exit_code BETWEEN -1 AND 255),
  session_id        TEXT CHECK (session_id IS NULL OR length(session_id) <= 200),
  session_url       TEXT CHECK (session_url IS NULL OR length(session_url) <= 512),
  evidence_path     TEXT CHECK (evidence_path IS NULL OR length(evidence_path) <= 1024),
  evidence_sha256   TEXT CHECK (evidence_sha256 IS NULL OR length(evidence_sha256) = 64),
  stdout_path       TEXT CHECK (stdout_path IS NULL OR length(stdout_path) <= 1024),
  stderr_path       TEXT CHECK (stderr_path IS NULL OR length(stderr_path) <= 1024),
  error_code        TEXT CHECK (error_code IS NULL OR error_code GLOB 'CFB-[UDGX][0-9][0-9][0-9]'),
  warnings_json     TEXT NOT NULL DEFAULT '[]' CHECK (length(warnings_json) <= 4000),
  pre_hashes_json   TEXT NOT NULL DEFAULT '{}' CHECK (length(pre_hashes_json) <= 20000),
  created_ms        INTEGER NOT NULL CHECK (created_ms >= 0),
  updated_ms        INTEGER NOT NULL CHECK (updated_ms >= created_ms),
  finished_ms       INTEGER CHECK (finished_ms IS NULL OR finished_ms >= created_ms),
  UNIQUE (task_id, attempt_seq),
  CHECK (cost_source IS NOT NULL OR cost_micros IS NULL),
  CHECK ((status IN ('planned','fired','unconfirmed') AND finished_ms IS NULL)
      OR (status IN ('collected','failed','blocked') AND finished_ms IS NOT NULL)),
  CHECK (status IN ('planned','fired','unconfirmed','collected') OR error_code IS NOT NULL)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_attempts_live_idem
  ON attempts (idem_key)
  WHERE status IN ('planned','fired','collected','unconfirmed');

CREATE INDEX IF NOT EXISTS idx_attempts_status ON attempts (status, created_ms DESC);
CREATE INDEX IF NOT EXISTS idx_attempts_task   ON attempts (task_id, attempt_seq DESC);
CREATE INDEX IF NOT EXISTS idx_attempts_idem   ON attempts (idem_key);

CREATE TABLE IF NOT EXISTS acceptance_results (
  attempt_id   TEXT NOT NULL REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  revision     INTEGER NOT NULL CHECK (revision >= 1),
  criterion_id TEXT NOT NULL CHECK (length(criterion_id) BETWEEN 1 AND 32),
  verdict      TEXT NOT NULL CHECK (verdict IN ('pass','fail','unverified')),
  detail       TEXT NOT NULL CHECK (length(detail) <= 500),
  measured_json TEXT NOT NULL DEFAULT '{}' CHECK (length(measured_json) <= 4000),
  at_ms        INTEGER NOT NULL CHECK (at_ms >= 0),
  PRIMARY KEY (attempt_id, revision, criterion_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS calls (
  call_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  at_ms      INTEGER NOT NULL CHECK (at_ms >= 0),
  task_id    TEXT NOT NULL CHECK (length(task_id) BETWEEN 1 AND 64),
  attempt_id TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  mode       TEXT NOT NULL CHECK (mode IN ('local','cloud')),
  outcome    TEXT NOT NULL CHECK (outcome IN ('fired','refused'))
);

CREATE INDEX IF NOT EXISTS idx_calls_at   ON calls (at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_calls_task ON calls (task_id, at_ms DESC);

CREATE TABLE IF NOT EXISTS approvals (
  approval_hash     TEXT PRIMARY KEY
                    CHECK (length(approval_hash) = 64
                           AND approval_hash NOT GLOB '*[^0-9a-f]*'),
  task_id           TEXT NOT NULL CHECK (length(task_id) BETWEEN 3 AND 64),
  prompt_sha256     TEXT NOT NULL CHECK (length(prompt_sha256) = 64),
  repo_head         TEXT NOT NULL CHECK (length(repo_head) IN (0, 40, 64)),
  forbidden_tags_json TEXT NOT NULL CHECK (length(forbidden_tags_json) <= 200),
  reason            TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),
  actor             TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  granted_ms        INTEGER NOT NULL CHECK (granted_ms >= 0),
  expires_ms        INTEGER NOT NULL CHECK (expires_ms > granted_ms),
  used_attempt_id   TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  note              TEXT CHECK (note IS NULL OR length(note) <= 500)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_approvals_use
  ON approvals (used_attempt_id) WHERE used_attempt_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS audit_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at_ms        INTEGER NOT NULL CHECK (at_ms >= 0),
  event_type   TEXT NOT NULL
               CHECK (event_type IN ('init','plan','approve','fire_requested','fire_refused',
                                     'fired','collected','reconcile','resolve','report',
                                     'repair','override')),
  task_id      TEXT,
  attempt_id   TEXT REFERENCES attempts(attempt_id) ON DELETE RESTRICT,
  actor        TEXT NOT NULL CHECK (length(actor) BETWEEN 1 AND 64),
  payload_json TEXT NOT NULL CHECK (length(payload_json) <= 65536),
  prev_hash    TEXT NOT NULL CHECK (length(prev_hash) = 64),
  hash         TEXT NOT NULL UNIQUE CHECK (length(hash) = 64)
);

CREATE INDEX IF NOT EXISTS idx_audit_attempt ON audit_events (attempt_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_type    ON audit_events (event_type, id);

CREATE TABLE IF NOT EXISTS immutability_guard (
  kind        TEXT NOT NULL CHECK (kind IN ('attempt','approval','task')),
  guard_key   TEXT NOT NULL CHECK (length(guard_key) BETWEEN 1 AND 200),
  fingerprint TEXT NOT NULL CHECK (length(fingerprint) <= 512),
  recorded_ms INTEGER NOT NULL CHECK (recorded_ms >= 0),
  PRIMARY KEY (kind, guard_key)
) WITHOUT ROWID;

-- v1.1: 이름은 live지만 `collected`를 포함한다(부분 유니크 인덱스와 같은 집합 — A-L4)
CREATE VIEW IF NOT EXISTS v_live_attempts AS
SELECT a.* FROM attempts a
WHERE a.status IN ('planned','fired','collected','unconfirmed');

CREATE VIEW IF NOT EXISTS v_latest_attempt AS
SELECT a.* FROM attempts a
JOIN (SELECT task_id, MAX(attempt_seq) AS mx FROM attempts GROUP BY task_id) m
  ON a.task_id = m.task_id AND a.attempt_seq = m.mx;

CREATE VIEW IF NOT EXISTS v_attempt_costs AS
SELECT task_id, mode, status,
       COUNT(*) AS attempts,
       COALESCE(SUM(cost_micros), 0) AS cost_micros
FROM attempts GROUP BY task_id, mode, status;
```

트리거(§6.4)는 `_ddl.py`의 `TRIGGER_STATEMENTS`에 따로 둔다(테스트가 "트리거가 실제로 걸린다"를 확인하기 쉽게).

> **v1.1 실측**(이 DDL을 `sqlite3 3.46.1`에서 그대로 실행): 테이블 **8**(`sqlite_sequence` 제외) · 뷰 **3** · 명시 인덱스 **10** · 트리거 **20** · 2회 실행 멱등 OK. `immutability_guard`는 v1.0의 "`recursive_triggers=ON`이면 REPLACE도 막힌다"가 **연결 지역 설정**이라 sqlite3 CLI 기본값에서 뚫린 것(A-H1)을 구조적으로 막는다.

**불변식(I1~I13)** — `doctor`·테스트가 확인:

| # | 불변식 |
|---|---|
| I1 | 살아 있는 멱등키는 유일하다(부분 유니크 인덱스) |
| I2 | `finished_ms IS NULL` ⇔ 상태 ∈ {planned, fired, unconfirmed} |
| I3 | `collected`가 아닌 종결 상태는 `error_code`가 있다 |
| I4 | `cost_micros`가 있으면 `cost_source`가 있다 |
| I5 | `attempt_seq`는 작업별 1..N 연속(구멍 없음) — 트랜잭션 안에서 `MAX+1` |
| I6 | `audit_events`의 `prev_hash`가 앞 행 `hash`와 같다(첫 행은 GENESIS) |
| I7 | `meta.chain_len` == `COUNT(audit_events)` |
| I8 | `meta.chain_head` == 마지막 `audit_events.hash` |
| I9 | `approvals.used_attempt_id`는 한 번만 설정된다 |
| I10 | 같은 `approval_hash`가 두 시도에 쓰이지 않는다 |
| I11 | `root_id`가 설정 파일의 저장소와 같다 |
| I12 | `attempts.mode`와 `calls.mode`가 일치한다(그 시도의 호출 행) |
| I13 | `attempts.task_id`가 `tasks[attempts.task_fp].task_id`와 같다 |

### 6.2 식별자 형식 (고정)

| 식별자 | 형식 | 생성 |
|---|---|---|
| `attempt_id` | `att-` + 20자 hex(`secrets.token_hex(10)`) | `ledger.new_attempt_id()` |
| `task_id` | `^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$` | `task.json` |
| `task_fp` | 64자 hex(정규 task JSON의 sha256) | `task.task_fingerprint()` |
| `root_id` | 16자 hex | `paths.root_id()` |
| `idem_key` | 64자 hex | `gate.idem_key()` |
| `approval_hash` | 64자 hex | `gate.approval_digest()` |
| `hash`(이벤트) | 64자 hex | `ledger._event_hash()` |

> `tasks`는 **내용 버전별 행**이다(PK `task_fp`). 같은 `task_id`라도 프롬프트·기준이 바뀌면 새 행이 생기고, 과거 시도의 스냅샷은 그대로 남는다. `attempts.task_id`는 조회·보고용 비정규화 사본이며, I13이 두 값의 일치를 확인한다.

`attempt_id` 충돌은 `CFB-D005`로 재시도 3회(확률 2^-80, 실질 없음).

### 6.3 연결·트랜잭션 규약

```
def connect(db: Path, *, readonly: bool = False, timeout_ms: int = 5000) -> sqlite3.Connection:
    # readonly: uri=f"file:{as_posix()}?mode=ro", uri=True
    # isolation_level=None
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA busy_timeout={timeout_ms}")
    con.execute("PRAGMA recursive_triggers=ON")     # 심층 방어. REPLACE 차단의 본체는 immutability_guard(§6.4)
    # 쓰기 연결에서만: con.execute("PRAGMA journal_mode=WAL") — 트랜잭션 밖에서 1회
    # con.execute("PRAGMA synchronous=NORMAL")
```

- **WAL은 트랜잭션 밖**에서 설정하고, 결과가 `wal`이 아니면 `CFB-D006`(예: 네트워크 드라이브).
- 쓰기 트랜잭션은 `BEGIN IMMEDIATE`. 중첩 호출은 기존 트랜잭션을 그대로 쓴다.
- 잠금 재시도: `sqlite3.OperationalError`에 `locked`/`busy`가 있으면 0·50·150·400ms 후 재시도(총 4회), 그래도 실패하면 `CFB-D005`.
- `readonly=True`는 파일을 만들지 않는다(`mode=ro`). 없는 파일에 `mode=ro` → `CFB-D001`.
- 신원 판정(`identity()`): `application_id` + `user_version` + **필수 표 8개**(`meta,tasks,attempts,acceptance_results,calls,approvals,audit_events,immutability_guard`) + `meta.schema_version`을 **함께** 본다. 남의 DB(예: budgetctl)는 `application_id`가 다르므로 `not_ours` → `CFB-D003`. v1.0은 "6개"라 적어 표가 둘 모자랐다(A-M15).
- `user_version > SCHEMA_VERSION` → `future` → `CFB-D002`.

### 6.4 append-only·전이 트리거 (정확한 SQL)

```
-- 1) 감사 이벤트: 수정·삭제 금지
CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

-- 2) 수용 기준 결과: 수정·삭제 금지(개정은 revision 증가)
CREATE TRIGGER IF NOT EXISTS acceptance_results_no_update
BEFORE UPDATE ON acceptance_results BEGIN
  SELECT RAISE(ABORT, 'acceptance_results is append-only');
END;
CREATE TRIGGER IF NOT EXISTS acceptance_results_no_delete
BEFORE DELETE ON acceptance_results BEGIN
  SELECT RAISE(ABORT, 'acceptance_results is append-only');
END;

-- 3) 호출 기록: append-only
CREATE TRIGGER IF NOT EXISTS calls_no_update
BEFORE UPDATE ON calls BEGIN
  SELECT RAISE(ABORT, 'calls is append-only');
END;
CREATE TRIGGER IF NOT EXISTS calls_no_delete
BEFORE DELETE ON calls BEGIN
  SELECT RAISE(ABORT, 'calls is append-only');
END;

-- 4) 승인: 1회용. 사용 표시 외의 변경 금지
CREATE TRIGGER IF NOT EXISTS approvals_use_once
BEFORE UPDATE ON approvals
WHEN OLD.used_attempt_id IS NOT NULL
  OR NEW.used_attempt_id IS NULL
  OR NEW.approval_hash <> OLD.approval_hash
  OR NEW.task_id <> OLD.task_id
  OR NEW.prompt_sha256 <> OLD.prompt_sha256
  OR NEW.repo_head <> OLD.repo_head
  OR NEW.reason <> OLD.reason
  OR NEW.expires_ms <> OLD.expires_ms
BEGIN
  SELECT RAISE(ABORT, 'approvals: single-use only');
END;
CREATE TRIGGER IF NOT EXISTS approvals_no_delete
BEFORE DELETE ON approvals BEGIN
  SELECT RAISE(ABORT, 'approvals is append-only');
END;

-- 5) 시도: 삭제 금지 + 신원 열 불변 + 상태 전이표 강제
CREATE TRIGGER IF NOT EXISTS attempts_no_delete
BEFORE DELETE ON attempts BEGIN
  SELECT RAISE(ABORT, 'attempts is append-only');
END;

CREATE TRIGGER IF NOT EXISTS attempts_identity_guard
BEFORE UPDATE ON attempts
WHEN NEW.attempt_id <> OLD.attempt_id
  OR NEW.task_id <> OLD.task_id
  OR NEW.attempt_seq <> OLD.attempt_seq
  OR NEW.idem_key <> OLD.idem_key
  OR NEW.mode <> OLD.mode
  OR NEW.created_ms <> OLD.created_ms
  OR NEW.approval_hash IS NOT OLD.approval_hash
BEGIN
  SELECT RAISE(ABORT, 'attempts: identity columns are immutable');
END;

CREATE TRIGGER IF NOT EXISTS attempts_state_guard
BEFORE UPDATE OF status ON attempts
WHEN NEW.status <> OLD.status AND NOT (
     (OLD.status = 'planned'     AND NEW.status IN ('fired','failed','blocked','unconfirmed'))
  OR (OLD.status = 'fired'       AND NEW.status IN ('collected','failed','unconfirmed'))
  OR (OLD.status = 'unconfirmed' AND NEW.status IN ('collected','failed'))
)
BEGIN
  SELECT RAISE(ABORT, 'attempts: illegal state transition');
END;

-- 6) 상태가 바뀌면 updated_ms는 줄지 않는다
CREATE TRIGGER IF NOT EXISTS attempts_time_guard
BEFORE UPDATE ON attempts
WHEN NEW.updated_ms < OLD.updated_ms
BEGIN
  SELECT RAISE(ABORT, 'attempts: updated_ms must not decrease');
END;

-- 7) v1.1(D16): INSERT OR REPLACE 우회를 **연결 PRAGMA와 무관하게** 막는다.
--    REPLACE는 (a) 충돌 행 DELETE(삭제 트리거는 recursive_triggers=OFF면 안 돈다) 후 (b) INSERT를 한다.
--    (b)의 INSERT 트리거는 항상 돌므로, 별도 표(immutability_guard)에 첫 삽입을 기록하고
--    같은 키의 두 번째 삽입을 거부하면 (a)의 삭제까지 문장 전체가 롤백된다(실측 확인).
CREATE TRIGGER IF NOT EXISTS attempts_no_replace
BEFORE INSERT ON attempts
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'attempt' AND g.guard_key = NEW.attempt_id)
BEGIN
  SELECT RAISE(ABORT, 'attempts: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS attempts_guard_record
AFTER INSERT ON attempts
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('attempt', NEW.attempt_id, NEW.idem_key, NEW.created_ms);
END;

CREATE TRIGGER IF NOT EXISTS approvals_no_replace
BEFORE INSERT ON approvals
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'approval' AND g.guard_key = NEW.approval_hash)
BEGIN
  SELECT RAISE(ABORT, 'approvals: row exists (REPLACE forbidden)');
END;

CREATE TRIGGER IF NOT EXISTS approvals_guard_record
AFTER INSERT ON approvals
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('approval', NEW.approval_hash, NEW.prompt_sha256, NEW.granted_ms);
END;

-- 8) 작업 스냅샷 불변(내용 핑거프린트). 같은 내용 재삽입은 허용(ON CONFLICT DO NOTHING용),
--    내용이 다르면 거부. UPDATE/DELETE는 전면 금지.
CREATE TRIGGER IF NOT EXISTS tasks_no_overwrite
BEFORE INSERT ON tasks
WHEN EXISTS (SELECT 1 FROM immutability_guard g
             WHERE g.kind = 'task' AND g.guard_key = NEW.task_fp
               AND g.fingerprint <> (NEW.prompt_sha256 || ':' || NEW.acceptance_hash
                                     || ':' || NEW.max_cost_micros || ':' || NEW.notes_hash))
BEGIN
  SELECT RAISE(ABORT, 'tasks: snapshot content differs');
END;

CREATE TRIGGER IF NOT EXISTS tasks_guard_record
AFTER INSERT ON tasks
BEGIN
  INSERT INTO immutability_guard(kind, guard_key, fingerprint, recorded_ms)
  VALUES ('task', NEW.task_fp, NEW.prompt_sha256 || ':' || NEW.acceptance_hash
          || ':' || NEW.max_cost_micros || ':' || NEW.notes_hash, NEW.first_seen_ms);
END;

CREATE TRIGGER IF NOT EXISTS tasks_no_update
BEFORE UPDATE ON tasks BEGIN
  SELECT RAISE(ABORT, 'tasks is append-only');
END;

CREATE TRIGGER IF NOT EXISTS tasks_no_delete
BEFORE DELETE ON tasks BEGIN
  SELECT RAISE(ABORT, 'tasks is append-only');
END;
```

**트리거 20개** = v1.0 12개 + v1.1 8개(`attempts_no_replace`·`attempts_guard_record`·`approvals_no_replace`·`approvals_guard_record`·`tasks_no_overwrite`·`tasks_guard_record`·`tasks_no_update`·`tasks_no_delete`). 실측: `select count(*) from sqlite_master where type='trigger'` → **20**.

트리거 오류는 `sqlite3.IntegrityError`로 올라온다 → `ledger`가 메시지로 매핑: `illegal state transition` → `CFB-D010`, `append-only`·`REPLACE forbidden`·`snapshot content differs` → `CFB-D012`, `CHECK constraint failed`·`must not decrease` → **`CFB-D013`**(코드 버그·불변식 위반, v1.1), 그 밖 → `CFB-D008`(손상). v1.0은 CHECK 실패를 전부 `D008`(원장 손상)로 보내 **도구 버그를 데이터 손상으로 오진**했다(A-M16).

### 6.5 감사 체인 `cfb-chain/1` + 앵커

이벤트 페이로드(정확한 필드·순서는 정규 JSON이 결정한다):

```
{"chain":"cfb-chain/1","id":<int>,"at_ms":<int>,"event_type":<str>,
 "task_id":<str|null>,"attempt_id":<str|null>,"actor":<str>,
 "payload_json":<str>,"prev_hash":<str>}
```
`hash = sha256(canonical_json(payload))`. 첫 행 `prev_hash = GENESIS`.

- `add_event()`는 같은 트랜잭션에서 `prev_hash = meta.chain_head`를 읽고, 삽입 후 `meta.chain_head`/`chain_len`을 갱신한다.
- `payload_json`은 **`ledger.add_event()`가 리다크션한** dict의 정규 JSON이다(호출자 신뢰가 아니다 — v1.1·A-M14). 비밀값이 들어갈 필드를 만들지 않는다(예: token 값은 애초에 함수 인자로 받지 않는다).
- `verify_chain(limit)`: `id` 오름차순으로 ① `prev_hash` 연결 ② 재계산 해시 일치 ③ `chain_len`/`chain_head` 일치 ④ 앵커 비교. 끊긴 첫 `id`를 `first_bad_id`로 보고. `limit`이 있으면 최근 N개만(부분 검증 경고 `CFB-W009`).
- 앵커 파일 `<ledger.dir>/chain.anchor`: 정규 JSON `{"chain":"cfb-chain/1","seq":<int>,"head":"<64>","at_ms":<int>}` + `\n`. 모든 쓰기 커밋 **직후** 원자적 교체. 규칙:
  - 앵커 없음 → `anchor_status="absent"`(경고 아님: 새 원장).
  - `seq == count` && `head == 마지막 hash` → `ok`.
  - `seq < count` → `stale`(정상: 앵커가 뒤처짐, 경고 `CFB-W022`).
  - `seq > count` → `truncated` → `CFB-D004`.
  - `seq == count` && `head !=` → `rewritten` → `CFB-D004`.

### 6.6 초기화 (`init`)

1. 설정 로드(경고 포함).
2. `ledger.dir` 생성(부모 포함) — `repo.path` 안이면 `CFB-E109`.
3. DB 열기/생성 → `PRAGMA journal_mode=WAL` 확인(`CFB-D006`).
4. **`BEGIN IMMEDIATE` 안에서** DDL을 **문장별로** 실행(트리거 포함) → `application_id`(`PRAGMA application_id = 0x43464231`), `user_version = 1`. **`executescript` 금지** — 그것은 암묵 COMMIT이라 중간 실패가 반쪽 스키마로 남는다(budgetctl이 같은 이유로 문장별 실행, D27·A-M17).
5. 신원 판정: `empty`면 진행, `ours`면 멱등(아래 6~7 생략), `future`/`not_ours`/`corrupt`면 각각 `D002`/`D003`/`D008`.
6. `meta` 행: `schema_version`, `tool_version`, `chain_version`, `chain_head`(GENESIS), `chain_len`(0), `root`(실경로), `root_id`, `created_ms`, `config_sha256`.
7. 첫 `audit_events`(`init`) — payload: `{config_sha256, root_id, tool_version}`.
8. 앵커 파일 쓰기. `evidence/`·`attempts/` 디렉터리 생성.
9. 반환: `{created, db, root, root_id, schema_version, chain:{...}, warnings}`.

`init`은 작업·시도를 만들지 않는다. 저장소가 없으면 `CFB-E106`으로 실패하되, DB는 만들지 않는다(순서: 저장소 검증이 먼저).
---

## 7. gate — 실행 전 검사 (정확한 알고리즘)

### 7.1 순서 (고정, 싼 것부터 · 부작용은 마지막)

`fire`와 `plan`이 **같은 함수**(`evaluate_gates`)를 쓴다. 단 `plan`은 `reserve=True`가 아니므로 예산 예약을 하지 않는다(§7.4).

| # | id | 검사 | 거절 코드 | `plan`에서 |
|---|---|---|---|---|
| G0 | `config` | 설정·경로·`ledger.dir` 봉인 | `E10x`/`E119` | 같음 |
| G1 | `task` | 작업 계약·상한·수용 기준 + (`prompt_arg=true`면 프롬프트 8 KiB) | `E11x` | 같음 |
| G2 | `repo` | 저장소 존재·비링크·HEAD 일치 | `E106`/`E107`/`E108` | 존재하지 않아도 경고만(`W017`) |
| G3 | `dirty` | `repo_HEAD`와 `git status` | 경고 `W001`(허용) | 같음 |
| G4 | `preview` | `mode=cloud` && `research_preview` && `!allow_preview` | `G008` | 동일 거절 |
| G5 | `tags` | 금지 태그 + 승인 해시 검증 | `G006`/`G007` | 동일 거절 |
| G6 | `mode` | 클라우드 필수값·토큰 환경변수 | `G012`/`G013` | 토큰 없으면 경고(`W023`) |
| G7 | `cost` | `task.max_cost` ≤ `budget.hard_cap` | `G003` | 동일 거절 |
| G8 | `dup` | 살아 있는 멱등키 | `G011` | **검사만**(계획이 중복임을 알린다) |
| G9 | `rate` | 작업/계정 시간당 상한 | `G009`/`G010` | 동일 거절 |
| G10 | `budget` | `budgetctl gate` | `G001`/`G002`/`G004`/`G005`/`G011`/`G016` | **예약 없이** `available()`·`price list`·`status`만(§7.4) |
| G11 | `journal` | run-journal (선택) | `G014` | 부르지 않음 |

`GateResult.checks`는 위 12개 항목의 `{id, ok, detail}`를 **모두** 담는다(건너뛴 것은 `ok=true, detail="skipped"`).

> **v1.1 정정**: v1.0은 G10의 `plan` 열에 "부르지 않음(원장 읽기만)"이라 썼지만 §7.4는 `plan`이 `available()`·`price list`·`status`를 **부른다**고 적었다(A-M18). `gate`(예약 생성)만 부르지 않는다는 뜻으로 두 곳을 맞췄다. `plan`에서 `budgetctl`이 없으면 `W026`, 단가 미등록이면 `W035`, 킬 스위치가 켜져 있으면 `W036`이다(거절 아님).

**금지 태그와 승인 검증(G5) 상세**:
1. `task.forbidden_tags`가 비었으면 통과.
2. 비었는데 `approval_hash`가 주어졌으면 경고 `CFB-W024`(쓸모없는 승인) — 거절하지 않는다.
3. 태그가 있는데 `approval_hash`가 없으면 `CFB-G006`.
4. `ledger.get_approval(hash)`가 None → `CFB-G007`("그 해시의 승인이 없습니다").
5. 행의 `task_id`/`prompt_sha256`/`repo_head`/`forbidden_tags`가 **현재 값과 다르면** `CFB-G007`(승인 후 작업이 바뀌었다).
6. `now >= expires_ms` → `CFB-G007`(만료).
7. `used_attempt_id IS NOT NULL` → `CFB-G007`(이미 사용).
8. 승인 해시 재계산(`approval_digest(row)` != `row.approval_hash`) → `CFB-G007`(원장 행 변조 시도).
9. 전부 통과하면 `GateResult.approval`에 담고, 예약 후 시도 삽입 트랜잭션에서 `use_approval()`로 1회용 표시.

### 7.2 승인 해시 — 정의와 `approve` 명령

```
approval_digest = sha256(canonical_json({
  "v": 2,                       # v1.1: mode 추가(D19)
  "task_id": task.task_id,
  "prompt_sha256": prompt.sha256,
  "repo_head": head,
  "mode": mode,                 # fire가 실제로 쓸 모드와 **같은 해석**
  "forbidden_tags": sorted(task.forbidden_tags),
  "expires_ms": expires_ms,
}))
```

- 구속 대상: **작업 내용(프롬프트)·저장소 상태·모드·태그·만료**. 작업 제목만 바꾸면 프롬프트가 바뀌어 해시가 달라진다(의도).
- `cfb approve --task T [--mode local|cloud] --reason "..." [--expires-min 60] [--note ...]`:
  1. 작업·프롬프트·HEAD·**mode**를 지금 계산한다(해시의 재료). mode는 `--mode` > `task.mode` > `bridge.default_mode` 순으로 **fire와 똑같이** 해석한다. **v1.0에는 mode가 없어 프롬프트의 `모드:` 줄이 approve와 fire에서 달라졌고, 금지 태그 작업의 승인이 항상 `G007`이었다(A-C2).**
  2. `--reason`은 8자 이상(`CFB-U009`). `--expires-min` 기본 60, 5..1440.
  3. 만료 시각 = `now + min*60_000`.
  4. 행 삽입 + `approve` 이벤트. stdout 봉투 `data.approval_hash`와 **사람용 한 줄**("이 해시를 `fire --approval-hash`에 넣으세요. 만료 …").
  5. 금지 태그가 없으면 승인은 의미가 없다 → `CFB-U010`("이 작업에는 금지 태그가 없습니다")으로 거절(불필요한 승인 방지).
- `fire --approval-hash`는 **해시만** 받는다. 사람이 복사해 넣는 값이며, 브리지는 새 해시를 만들어 주지 않는다.

### 7.3 금지 태그 어휘 스캔 (`forbidden_scan`)

경고 전용. 프롬프트+제목+`notes`에서 아래 어휘를 찾아 **선언되지 않은 태그**를 알린다.

| 태그 | 어휘(부분 일치, 대소문자 무시) |
|---|---|
| `pay` | 결제, 송금, 이체, 구매, 주문, 카드, payment, pay, purchase, checkout |
| `send` | 발송, 보내, 메일, 메시지, 슬랙, 트윗, 게시, send, email, message, post, publish |
| `delete` | 삭제, 지워, rm -rf, drop table, delete, unlink, purge |
| `sign` | 서명, 계약, sign, signature, agree to terms |

- 경계: 한글은 부분 일치, 영문은 `\b` 경계. `notes`는 스캔 대상이지만 프롬프트에는 안 들어간다(원장에만).
- 결과는 경고 `CFB-W002` + `GateResult.checks`의 detail. **거절하지 않는다.**

### 7.4 예산 예약·정산 (budgetctl 연동)

**fire 순서**(정확, v1.1):
1. `est_micros = task.max_cost_micros`(상한을 예약한다 — 실제 지출 상한).
2. `attempt_id`를 먼저 만든다(예산 키 salt 재료).
3. `BudgetClient.gate(task_id, est_micros, idem_key=<cfb 논리 키>, budget_idem_key=budget_idem_key(idem_key, attempt_id), ttl_sec)`.
4. 허용이면 `reservation_id`를 받아 `insert_planned`에 함께 저장.
5. 거절이면 증거(`status:"blocked"`) → `insert_blocked` → 종료 2.

**예산 멱등키 salt**(D17·A-C3): budgetctl은 **정산된** 멱등키 재사용을 `BC-D005`(exit 3)로 거절한다. 그러므로 cfb의 논리 멱등키를 그대로 넘기면 `failed` 뒤 같은 키 재시도(§8.2가 허용하는 정상 경로)가 예산 게이트에서 막힌다. **`budget_idem_key = sha256("cfb-budget/1" + idem_key + ":" + attempt_id)`**를 넘겨 예산 예약은 시도 단위로 만들고, budgetctl의 `idempotent_hit`(같은 시도의 재시도)은 그대로 활용한다. `BC-D005`가 그래도 오면 **`CFB-G011`**로 매핑한다(중복 실행 신호).

**ttl**(D18): `ttl = min(BUDGET_TTL_MAX, max(budget.ttl_sec, <선택된 모드의 timeout_sec> + 120))` — 실행이 TTL보다 길면 예약이 만료돼 이중 예약이 가능해지고, 86400을 넘기면 budgetctl이 `BC-U005`로 거절한다(실측 86520 거절).

**정산 정책 표**(`collect`·`resolve`·실패 경로):

| 상황 | 호출 | 근거 |
|---|---|---|
| `collected` + `total_cost_usd` 있음 | `settle(actual)` | 실측 |
| `collected` + 비용 없음 + `settle_estimate` | `settle(est)` + `W003` | 지출은 났다. 0으로 정산하면 원장이 거짓말한다 |
| `collected` + 비용 없음 + `!settle_estimate` | `settle(0)` + `W025` | 명시적 선택(구독·무료). `cost_source="none"` |
| `failed`(프로세스 실행됨) | `settle(est 또는 실측)` | 실행됐다 |
| `failed`(스폰 실패·전송 전 연결 실패) | `void` | 돈이 나가지 않았다 |
| `blocked`(게이트·4xx·429) | `void` | 호출이 실행되지 않았다 |
| `unconfirmed` | **아무것도 하지 않는다**(예약 유지) | 결과 미상. 만료 시 budgetctl `settle_est`가 잡는다 |
| `resolve --as failed` | `settle(est)`(기본) 또는 `--no-settle` | 사람 판단 |
| `resolve --as collected` + 비용 | `settle(actual)` | — |

`settle`/`void` 실패는 **상태를 되돌리지 않는다**. `budget_settled=0`으로 남기고 경고 `CFB-W005`를 증거·report에 표시한다(`reconcile`이 재시도할 수 있다).

**`plan`의 예산 예행**: `budgetctl gate`를 부르면 예약이 생기므로 부르지 않는다. 대신 ① `budget.enabled` ② `budgetctl available()` ③ `price list`에 `budget.model` 존재 ④ `budgetctl --json status`의 `kill_switches`·`active_cooldowns`를 본다. 결과는 `checks[budget]`에 `detail:"preflight only; fire reserves"`. `budgetctl`이 없으면 `W026`, `budget.model`이 단가표에 없으면 `W035`, 킬 스위치·쿨다운이 켜져 있으면 `W036`(전부 경고 — `plan`은 거절하지 않는다. `fire`는 각각 `G001`·`G016`·`G004`/`G005`).

### 7.5 시간당 상한 (호출 전 fail-closed)

```
def rate_usage(ledger, *, task_id, window_sec, now) -> tuple[int,int]:
    since = now - window_sec*1000
    task_calls = SELECT COUNT(*) FROM calls WHERE task_id=? AND at_ms>? AND outcome='fired'
    acct_calls = SELECT COUNT(*) FROM calls WHERE at_ms>? AND outcome='fired'
    return task_calls, acct_calls
```

- 경계: `at_ms > now - window_sec*1000` (열린 구간, 왼쪽 제외). 같은 ms의 두 호출은 둘 다 센다.
- 판정: `task_calls >= per_task_per_hour` → `G009`. `acct_calls >= per_account_per_hour` → `G010`.
- `refused`는 세지 않는다(거절이 상한을 소모하면 재시도가 영구 차단된다). 단 `calls`에는 남긴다.
- `calls`에는 **시도당 `fired` 1행**만 쓴다. 같은 `attempt_id`에 `fired` 행이 둘 이상 있으면 `doctor` D15가 FAIL이다(v1.1. DDL에 고유 제약을 두지 않는 이유: `refused`는 `attempt_id NULL`이고 재시도 기록이 필요하다).
- 시계 역행(`now < meta.last_seen_ms`): 창을 `now` 기준으로 다시 계산하고 `W016`. `meta.last_seen_ms`는 쓰기마다 갱신.
- 90% 도달 시 경고 `W007`(증거·report).
- **서버 상한(30/100)은 설정 기본값과 같다**. 클라우드에서 429를 받으면 `insert_blocked` + `G009` + `retry_after` 기록. 로컬 호출은 서버 상한과 무관하지만 같은 카운터를 쓴다(한 작업이 시간당 30회를 넘는 것은 정상이 아니다).

### 7.6 경합·TOCTOU 방어표

| 경합 | 어떻게 막는가 | 결과 |
|---|---|---|
| 같은 작업을 두 프로세스가 동시에 fire | `insert_planned`가 `BEGIN IMMEDIATE` + 부분 유니크 인덱스 | 두 번째는 `sqlite3.IntegrityError` → `CFB-G011` |
| 게이트 통과 후 다른 프로세스가 승인을 사용 | `use_approval` UPDATE가 `used_attempt_id IS NULL` 조건 + 트리거, **시도 삽입과 같은 트랜잭션**. rowcount 0이면 **예약을 즉시 void**하고 `CFB-G007` | 두 번째는 호출 없이 `G007`(돈도 안 묶인다) |
| 예산 게이트는 통과했는데 시도 삽입 실패 | 삽입 실패 시 **즉시 `void`** | 돈이 묶이지 않는다 |
| 예약 후 프로세스 크래시(호출 전) | `planned` + TTL 만료 → budgetctl `settle_est`가 회수. `reconcile`이 `unconfirmed` 표시 | 다음 fire는 `G011`로 막힌다(사람이 정리) |
| `reconcile`과 `collect` 동시 | 둘 다 `BEGIN IMMEDIATE` + 상태 조건(`status='fired'`) UPDATE | 한쪽만 성공, 다른 쪽 `CFB-D010` |
| 상한 검사와 스폰 사이 | `calls(outcome='fired')`는 계획 확정 직후에 기록되므로, 그 뒤 스폰까지의 수 ms 창은 남는다 | 문서화(§15.8). 초과분 1~2회는 감수. 예산 게이트가 2차 방어 |
| 앵커 쓰기 실패(디스크) | 경고만(`W027`), 원장은 유효 | `doctor`가 앵커 상태 확인 |

> 상한 경합을 완전히 막으려면 "호출 전 예약 행"이 필요하지만, 그러면 크래시 시 유령 호출이 남는다. 브리지는 **호출 후 기록**을 택하고, 그 창(수 ms)을 §15.8에 명시한다. 대신 예산 게이트가 호출 전에 돈을 잡으므로 지출 폭주는 막힌다.

### 7.7 run-journal 연동 (선택, v1.1 = 4단계)

`journal.enabled=true`일 때만. `run = f"{run_prefix}:{task_id}:{attempt_seq}"`, `step = "fire"`.
v1.0의 3줄은 **`start` 없이 `step`을 불렀고**(exit 5), `--token`에 리스 토큰 대신 idem_key를 넣었다(exit 13). 그대로 구현하면 `required=true`에서 모든 fire가 `G014`, `false`에서 journal이 **한 줄도 기록되지 않는다**(A-C4 실측).

순서: `J0 → [예산 예약] → J1 → J2 → [insert_planned] → [실행기 호출] → J3`.

| # | 시점 | 명령 | exit 처리 |
|---|---|---|---|
| J0 | 게이트 통과 직후 | `run-journal start --run <run> --steps fire` | 0(NEW/RESUME) 계속 / 그 밖 → `required`면 `G014`, 아니면 `W029` + 이 시도의 journal을 포기(`journal_step=None`) |
| J1 | 예약 직후·호출 전 | `run-journal --json step --run <run> --step fire --key <journal_step_key(idem_key, attempt_id)> --ttl <lease_ttl>` | 0 → `lease_token` 저장 후 계속 / 10 이미 완료 → `G014` / 11 승인 대기 → `G014` / **13 다른 워커 실행 중 → `G014`** / 14 결과 미상 → `G014` / 16 같은 step·다른 입력 → `G014` / 5 run 없음 → J0 실패로 취급 / 2 step 실패 → `required`면 `G014`, 아니면 `W029` |
| J2 | 호출 직전 | `run-journal intent --run <run> --step fire --token <lease_token> --external-key <idem_key>` | 0 계속 / 14 모름 → `G014`(재실행 금지) / 11 → `G014` / 13 → `G014` / 그 밖 위와 같음 |
| J3 | 종결 확정 후(collect·blocked·unconfirmed) | `run-journal complete --run <run> --step fire --token <lease_token> --effect applied\|none\|unknown --ref <attempt_id>` | 실패는 경고만(`W029`). 수집 결과·상태를 되돌리지 않는다 |

- `--token`은 **`step`이 발급한 리스 토큰**이다(`--json`의 `lease_token`, 또는 `--token-out <ledger>/attempts/<att>/lease.txt`). idem_key를 넣으면 `RJ-E301`(exit 13)이다 — 실측.
- `--key`에는 **시도별 키** `journal_step_key`(§5.9)를 넣는다. run-journal의 intent 중복 제거는 **run 경계를 넘어 전역**이라, 같은 키를 다음 attempt에서 쓰면 exit 14로 죽는다(실측 `cfb:Z:2`). `--key-input <task.json>`은 쓰지 않는다(같은 task의 모든 시도가 같은 키가 된다).
- `--external-key`는 **cfb idem_key**다(실행기에 노출할 멱등 키).
- **`--ttl`(리스 길이)** = `min(86400, <선택된 모드의 timeout_sec> + 120)`. run-journal의 기본 리스는 **120초**라, `timeout_sec=900`인 실행은 `complete` 시점에 이미 리스가 만료돼 exit 13이 된다(그러면 J3가 영수증을 못 남긴다). 리스를 실행 길이에 맞춰 잡는다(A-M21). 리스 상한은 run-journal의 `MAX_LEASE_SECONDS`(86400)와 같다.
- `effect`: `collected`면 `applied`, `blocked`·스폰 전 `failed`면 `none`, `unconfirmed`·프로세스가 실행된 `failed`면 `unknown`.
- J1/J2에서 거절되면 **호출하지 않는다**. 예약이 이미 있으면 **void**하고 종료 2(`G014`). J2 뒤 `insert_planned`가 실패하면 **J3(effect=none)**으로 정리한 뒤 `G011`/`G007`로 끝낸다(일지에 "안 불렀다"가 남는다).
- `journal.command`가 없으면: `required=true` → `G014`, `false` → `W029` + 계속. `journal.db`가 있으면 `--db <path>`를, 없으면 넘기지 않는다.
- run-journal 호출은 전부 `timeout=journal.timeout_sec`, `shell=False`, stdout·stderr 캡처, **stdout 마지막 JSON 1개**만 파싱한다(없으면 exit 코드로만 판단).

### 7.8 gate 엣지 표 (구현자가 테스트로 옮긴다)

| 입력 | 기대 |
|---|---|
| 금지 태그 `["pay"]`, 승인 없음 | `G006` |
| 금지 태그 `["PAY"]` | `E117`(소문자만) |
| 승인 해시 형식 아니오(`"abc"`) | `G007`(형식 위반은 조회 실패다). `plan`·`fire` **같다** — v1.0은 `E109`와 `G007`을 둘 다 적어 모순(A-M19) |
| 승인 만료 1ms 전 | 통과 |
| 승인 만료 시각 == now | `G007`(>= 만료) |
| 승인 후 repo HEAD 변경 | `G007` |
| 승인 후 title만 변경 | 프롬프트가 바뀌므로 `G007` |
| 승인 재사용(두 번째 fire) | `G007` |
| `research_preview=true`, `mode=cloud`, `--allow-preview` 없음 | `G008` |
| `research_preview=false` | 통과 |
| `mode=cloud`, `token_env` 환경변수 없음 | `G012` |
| `mode=cloud`, `routine_id=""` | `G013` |
| `mode=local`, `routine_id=""` | 통과 |
| `task.max_cost=6.00`, `hard_cap=5.00` | `G003` |
| `task.max_cost=5.00`, `hard_cap=5.00` | 통과 |
| 같은 멱등키가 `collected` | `G011` |
| 같은 멱등키가 `failed` | 통과(새 시도) |
| 같은 멱등키가 `unconfirmed` | `G011` + `--again`도 불가 |
| `--again --reason` + 이전 `failed` | 통과, `override` 이벤트 |
| `--again` + `--reason` 없음 | `U009` |
| `--reason`만 있고 `--again` 없음 | `U002` |
| `prompt_arg=true` + 프롬프트 8193 B | `E111`(G1에서, 스폰 전) |
| `budgetctl gate` exit 1 `BC-E201`(단가 미등록) | `G016`(게이트 불가 `G001`이 아니다) |
| `budgetctl gate` exit 1 `BC-U005`(TTL) | `G016` + TTL 클램프 회귀 테스트 |
| `budgetctl gate` exit 3 `BC-D005`(정산된 멱등키) | `G011` |
| 같은 task `failed` 뒤 재시도(§8.2) | **통과** — 예산 키 salt가 없으면 여기서 `BC-D005`로 막힌다(D17) |
| `journal.enabled`, `start` 생략 | `G014`(required) / `W029`(not required) |
| `journal` J1 exit 13(리스 보유) | `G014`, 호출 없음 |
| `journal` J1 exit 10/14/16 | `G014` |
| `journal` J2에 idem_key를 토큰으로 넣음 | 재현 금지(항상 `G014`) — 토큰은 `lease_token` |
| `tasks` 같은 `task_fp`·다른 `acceptance_hash` 삽입 | `D012`(스냅샷 불변) |
| `attempts` `INSERT OR REPLACE`(recursive_triggers OFF) | `D012`, 원래 행 보존 |
| task 29회/시간, 상한 30 | 통과(30번째) |
| task 30회/시간 | `G009` |
| account 100회/시간 | `G010` |
| `refused` 50회 + `fired` 0회 | 통과 |
| `budgetctl` 없음 | `G001` |
| `budgetctl gate` exit 3 + `allowed:false` | `G002` |
| `budgetctl gate` JSON 깨짐 | `G001` |
| `budgetctl` 킬 스위치 | `G004` |
| `budgetctl` 쿨다운 | `G005` |
| `budget.enabled=false` | 통과, 예약 없음, `evidence.budget.reservation_id=null` |
| repo dirty + `allow_dirty=false` | 통과 + `W001`(막지 않는다) |
| `repo.path`가 링크 | `E107` |
| HEAD 불일치(task.repo_head 고정) | `E108` |

---

## 8. fire — 실행

### 8.1 멱등키 정의 (`idem_key`)

```
material = {
  "v": 1,
  "task_id": task.task_id,
  "prompt_sha256": prompt.sha256,      # 조립된 프롬프트(제목·기준·금지 포함)
  "repo_head": head,
  "mode": mode,
  "max_cost_micros": task.max_cost_micros,
  "forbidden_tags": sorted(task.forbidden_tags),
}
idem_key = sha256(canonical_json(material))
```

- `prompt_sha256`가 이미 제목·수용 기준·금지 태그를 포함하므로 브리프의 "작업 본문 + 저장소 HEAD"를 만족하고, **본문이 1바이트라도 바뀌면 새 키**가 된다.
- `mode` 포함 이유: local/cloud는 다른 실행기(다른 실행 단위). 다른 모드 중복은 `W012`로 알린다.
- 담지 않는 것: `approval_hash`(게이트이지 정체가 아니다), `notes`(프롬프트 밖), `title` 단독(프롬프트에 포함).

### 8.2 `--again` (재실행 강제)

- 조건: `--reason` 8자 이상, 이전 시도가 `failed`/`blocked`/`collected`(또는 없음).
- 금지: 이전이 `unconfirmed`(`CFB-G011` + 힌트 "결과를 모릅니다. reconcile로 먼저 종결하세요").
- 키 규칙:
  - 이전이 `failed`/`blocked`면 부분 유니크 인덱스가 잡지 않으므로 **같은 `idem_key`**로 그대로 진행한다(별도 salt 없음).
  - 이전이 `collected`면 같은 키가 인덱스에 걸리므로 `idem_key = sha256(material + {"again": n, "reason_sha256": sha256(reason)})`로 **새 키**를 만든다. `n`은 그 작업의 `--again` 횟수(1부터).
- `override` 이벤트에 `{prior_attempt_id, reason, salt:n}` 기록. 경고 `CFB-W013`(이중 지출 가능).
- `unconfirmed`에는 `--again` 자체를 금지하는 것이 이 도구의 핵심 안전선이다(D7).

### 8.3 `fire` 정확한 순서

```
1  config, task 로드
2  repo = paths.resolve_repo(config.repo.path)      # 없으면 E106
3  head = repo.head  (빈 값이면 E108 — fire는 HEAD를 알아야 멱등키가 된다)
4  mode = --mode or task.mode or config.bridge.default_mode
5  prompt = prompt.assemble(task, head=head, config=config, mode=mode)
6  gates = evaluate_gates(..., approval_hash, allow_preview, again, reason)
   └ allowed=False: ledger.record_call(outcome="refused")
                    증거 먼저(write_blocked_evidence) → record_refusal() → return exit 2
7  idem = gate.idem_key(...); att_id = ledger.new_attempt_id(); pre = hash_targets(...)
8  J0 journal.start(...)                        (journal.enabled일 때만, §7.7)
9  reservation = budget.gate(..., budget_idem_key(idem, att_id))   (예산 꺼져 있으면 skip)
   └ 거절: 증거 → insert_blocked → return 2
10 J1 journal.step(key=journal_step_key(...)) → lease_token
11 J2 journal.intent(token=lease_token, external_key=idem)
   └ J1/J2 거절: 예약 void → G014, 호출 없음
12 att = ledger.insert_planned(..., pre_hashes=pre)   ← 부분 유니크/승인 경합: 예약 void → G011/G007
13 ledger.record_call(outcome="fired")  (호출 직전이 아니라 **계획 확정 시점**)
14 mode에 따라:
   local: capture = CapturePaths.make()
          outcome = executor.run_local(..., on_spawn=lambda pid: transition("fired", pid))
          스폰 실패면 transition(failed, X002, finished_ms=now)
   cloud: outcome = executor.fire_cloud(...)
          kind에 따라 fired/blocked/unconfirmed (+ 증거 → 전이)
15 --wait(local 기본 true): collect.collect(...)
16 봉투 반환(attempt 상태·경로·경고)
```

> `record_call`을 13단계(계획 확정 직후)에 하는 이유: §7.6의 창을 줄이기 위해서다. `calls`는 append-only라 스폰 실패를 나중에 다른 outcome로 고칠 수 없으므로, **실행 시도 1회 = `fired` 1건**으로 정의한다(성공 여부는 `attempts`가 답한다). 이 정의를 README에 적는다.

### 8.4 로컬 실행 상세

- `cwd = config.repo`의 실경로. 프롬프트는 stdin(기본) 또는 마지막 인자(`prompt_arg=true`).
- `on_spawn(pid)`는 `Popen` 성공 직후 **1회** 동기 호출된다. 이 콜백에서 `planned→fired` 전이(과 `calls` 근거)를 끝낸다. 콜백이 예외를 내면 프로세스를 죽이고 `failed`로 간다(`CFB-D005`).
- stdin 쓰기: 바이트로 `write(prompt_bytes)` → `close()`. 쓰기 실패(깨진 파이프)는 `CFB-X004`로 실패 처리하되 프로세스는 계속 읽는다.
- 시간: `started_ms` = 스폰 성공 직후, `finished_ms` = `wait()` 반환.
- 종료 코드: 0..255 그대로, 신호 종료는 `-1`.
- 캡처 파일 경로는 시도 디렉터리(`<ledger>/attempts/att-…/`)에 만든다. 디렉터리 생성 실패 → `CFB-X012`.
- **stdout이 TTY가 아니므로** 실행기가 색·진행 표시를 끄는 것은 실행기 몫이다. 브리지는 `NO_COLOR=1`, `TERM=dumb`, `CLICOLOR=0`을 자식 환경에 **추가**한다(있으면 덮어쓰지 않음).
- `CLAUDE_CODE_*` 같은 실행기 자체 변수는 건드리지 않는다. 단 `config.cloud.token_env`는 자식 환경에서 **제거**한다(로컬 실행기에 클라우드 토큰을 넘길 이유가 없다).

### 8.5 클라우드 POST 상세

- URL: `f"{base_url.rstrip('/')}/v1/claude_code/routines/{quote(routine_id, safe='')}/fire"`.
- 헤더: 위 §5.11. `Content-Length`는 urllib이 붙인다.
- `http`는 loopback+플래그일 때만(설정 검증에서 이미 막음). 그래도 런타임에 한 번 더 검사(`CFB-X010`).
- **재시도 없음**. 연결 단계 실패만 `failed`. 전송 후 실패는 `unconfirmed`.
- 응답 본문 상한 64 KiB. 초과 → `X011` + `unconfirmed`.
- `Retry-After` 헤더: 정수 초만 인정(최대 3600), 아니면 60.
- 세션 ID 정규화: 1..200자, 제어문자 제거. URL은 `https://`만 저장(아니면 `session_url=None` + `W004`).

### 8.6 출력 캡처·보존

| 파일 | 내용 | 크기 |
|---|---|---|
| `stdout.log` | 리다크션·제어문자 제거 후 stdout | ≤ `redaction.max_capture_bytes` |
| `stderr.log` | 같은 처리 | ≤ 같은 값 |
| `meta.json` | argv 해시·pid·exit·시간·통계 | ≤ 8 KiB |

- 원문은 **디스크에 쓰지 않는다**. 메모리에서 처리한 뒤 쓴다.
- 상한 초과분은 버리되 `truncated: true`를 meta에 남긴다(증거 `warnings`에 `W030`).

---

## 9. collect — 증거 확정

### 9.1 순서

```
1  att = ledger.get_attempt(id)   (없으면 D011)
   ├ collected → acceptance를 다시 계산해 revision+1 저장, 상태 불변, return
   ├ failed/blocked → E118("종결된 시도는 수집할 수 없습니다")
   └ planned → E118("아직 실행 전입니다")
2  task = 원장의 task 스냅샷. 현재 task.json이 있으면 대조해 다르면 W031
   (판정은 **원장 스냅샷**(`tasks[attempts.task_fp]`) 기준 — 실행 시점의 계약)
3  source에 따라:
   local: capture meta + stdout.log 읽기 → parse_headless_json
   file:  --from-file JSON(증거 파일 또는 headless JSON) 파싱
   fetch: (미검증) GET → cloud 세션 상태 → headless 형태로 매핑
4  상태 결정: exit 0 && !is_error → collected, 그 밖 → failed
5  acceptance = evaluate_acceptance(task, repo, pre_hashes=load_pre_hashes(ledger, att), result_text)
6  예산 정산(§7.4 표)
7  evidence 작성 → write(attempt 파일 + latest.json) → sha256
8  transition + acceptance_results + collected 이벤트
9  journal complete (선택)
10 반환 (attempt, evidence)
```

- `pre_hashes`: fire 시점에 `hash_targets(task, repo)`로 계산해 **원장 `attempts.pre_hashes_json`**에 저장한다(D21). `meta.json`은 로컬 보조 사본이다. `file_changed` 판정의 기준이며, 원장에 없으면(마이그레이션 전 행) `unverified`다.
- `--from-file`은 **headless JSON** 또는 **evidence.json** 둘 다 받는다. evidence면 `schema`·`attempt_id`·`task_id`가 이 시도와 일치해야 하고(다르면 `E118`), `executor`/`cost`를 그대로 쓰고 `acceptance`는 다시 계산한다(현재 저장소 기준).
- **증거 → 상태** 순서: `write_evidence`가 성공한 뒤에만 `transition(..., finished_ms=...)`을 한다(§2.5). 실패하면 `X012` exit 6, 상태는 `fired`로 남는다.
- 파일 읽기: `resolve_input(cwd, path)`, 링크 거부, ≤ 4 MiB, UTF-8.

### 9.2 비용 변환

- `total_cost_usd`(Decimal) → `from_json_number` → micros. 상한 1,000,000 USD.
- 반올림 발생 시 `W018`.
- `cost_source`: JSON에 값이 있으면 `headless_json`, 추정이면 `estimate`, 아예 없으면 `unknown`(settle 후 `none`이 될 수 있다).
- **비용 0**은 유효한 값이다(`free-local` 구독). `None`(모름)과 구분한다.

### 9.3 늦은 collect (`unconfirmed` → `collected`/`failed`)

- `status='unconfirmed'`에서 `collect`가 증거를 찾으면 전이 허용(§2.2). 경고 `W011`(늦은 수집, `now - created_ms`).
- `--from-file`로 사람이 세션 결과를 내려받아 넣는 것이 정상 경로다.
- 전이 후 `finished_ms = now`(끝난 때를 모르므로 **수집 시각**을 쓴다. `evidence.timing.finished_at`도 같고, `duration_ms`는 `now - started_at` 또는 null).

### 9.4 collect 엣지 표

| 입력 | 기대 |
|---|---|
| stdout 마지막 줄 JSON | 채택 |
| JSON 뒤에 로그 한 줄 | 채택(뒤에서 스캔) |
| JSON 앞에 로그 200줄 | 채택 |
| JSON 250줄 앞 | `found=false` → `X005` |
| `{"type":"result","total_cost_usd":0.0042}` | 4200 micros |
| `total_cost_usd: "0.0042"`(문자열) | 4200 |
| `total_cost_usd: 0.0000001` | 0 micros + `W018`(반올림) |
| `total_cost_usd: -1` | `found=true`, `total=None`, `W003` (거절 대신 미상) |
| `total_cost_usd: NaN` | `X005`(파싱 거절) |
| `is_error: true`, exit 0 | `failed` |
| exit 2, JSON 정상 | `failed` |
| exit 0, JSON 없음 | `failed` + `X005` |
| 파일 없음(`--from-file`) | `E101` |
| 종결 시도에 collect | `E118`(collected면 acceptance 개정) |
| `grep` 대상 0파일 | `fail` |
| `grep` 정규식 위험 | `E116`(task 로드에서 이미 거절) |
| `manual` 항목만 | `overall=unverified` |
| `file_changed`, fire 후 변경 없음 | `fail` |
| `file_exists`, 링크 파일 | `fail` |
| 저장소가 사라짐 | `unverified` + `detail`(전 항목) |

---

## 10. reconcile

### 10.1 임계

- `after_min` 기본 `bridge.reconcile_after_min`(20). 최소 5(`CFB-U008`).
- `planned`: `now - created_ms >= max(120_000, after_min*60_000/2)` — 스폰 전 크래시는 10분이면 드러난다.
- `fired`: `now - updated_ms >= after_min*60_000`.
- `unconfirmed`는 대상 아님(이미 미확인).

### 10.2 전이

```
for att in stale:
    evidence.write(status=unconfirmed, cost unknown, budget.settled=false)   # 증거 먼저(D10)
    transition(att, "unconfirmed", error=X006, actor="reconcile")            # finished_ms=NULL 유지
    event("reconcile", payload={age_ms, threshold_ms})
    warnings += W021
```

- `dry_run`: 목록만, 아무것도 쓰지 않는다.
- 예약은 건드리지 않는다(§7.4). `budgetctl`의 만료 회수가 자연히 처리한다.
- 클라우드에서 세션 URL이 있는데 `--fetch`가 가능하면 수집을 시도할 수 있지만 **기본 reconcile은 수집하지 않는다**(미검증 엔드포인트를 자동 경로에 넣지 않는다).

### 10.3 `--resolve` (사람의 종결)

- `--as collected`: 증거가 있어야 한다(`--from-file` 필수). 증거 없이 "성공"으로 닫는 것을 허용하지 않는다(`CFB-E118`).
- `--as failed`: 증거 없이 허용. `--reason` 필수(8자+). 기본 정산 = 추정. `--no-settle`이면 건너뛴다.
- 결과: 상태 전이 + `resolve` 이벤트(`{as, reason, settle}`). **시도별 증거 파일(`<attempt_id>.json`)은 불변**이라 다시 쓰지 않고, 같은 디렉터리의 `latest.json`(현재 뷰)만 원장 상태로 새로 쓴다. `report`/`status`는 원장이 정본이다.
  > 규칙: **`<attempt_id>.json` = 그 시점의 사실(불변)**, **`latest.json` = 그 작업의 현재 상태(재생성 가능)**. control-room은 `latest.json`을 읽으면 최신 종결 상태를 얻고, `--attempt` 파일로 그 시점을 본다.
---

## 11. report·status

### 11.1 `report`

`cfb report [--since 7d|30d|ISO] [--task ID] [--format md|json]`.

- `--since`: 기본 7d. `Nd`(N일 전 00:00 UTC), `Nh`, ISO-8601. 창은 `[since, now]`.
- `--format md`: 사람용 표 + "다음 할 일" 3줄. `--format json`(또는 `--json`)은 `cfb-report/1` 봉투.
- 내용(원장만):
  - 상태별 개수·비용 합계(마이크로→USD), 미정산 예약 수
  - 작업별 최신 시도(상태·시각·비용·`acceptance.overall`)
  - **미확인 목록**(나이, 다음 행동: `collect --from-file` 또는 `resolve`)
  - **차단 목록**(코드별 개수: G006 몇 건, G011 몇 건)
  - 체인 상태(`ok`, 이벤트 수, 앵커 상태)
  - 상한 사용량(작업·계정, 창 길이)
  - 경고 모음(중복 제거, 코드별 개수)
- Markdown 표 열: `시각 | 작업 | 시도 | 모드 | 상태 | 비용 | 수용 | 코드`.
- 모든 셀은 리다크션·`escape_cell`(파이프·개행) 후.

### 11.2 `status`

`cfb status` — 원장 1개·작업 0..N개의 짧은 상태.

```
{schema:"cfb-status/1", ledger:{db,root,root_id,schema_version,wal:true,events,chain_ok,anchor_status},
 config:{path,sha256,mode,repo,token_env(이름만),budget:{enabled,model,db},journal:{enabled}},
 counts:{planned,fired,collected,unconfirmed,failed,blocked,total},
 live:[{attempt_id,task_id,status,age_min}],
 limits:{task_hour,account_hour,per_task,per_account},
 warnings:[...], next_action:"..."}
```

`next_action` 규칙(첫 번째 해당):
1. `unconfirmed` 있으면 → `cfb reconcile` 먼저.
2. `fired` 24시간 이상 → `cfb collect --attempt …`.
3. 체인 불량 → `cfb doctor` + 백업.
4. 미정산 예약 → `cfb reconcile`(재시도) 또는 `budgetctl status`.
5. 아니면 → `cfb fire --task …` 가능.

### 11.3 결정성·안전

- `report`/`status`는 **쓰지 않는다**(이벤트도 남기지 않는다 — 읽기는 흔적을 남기지 않는다). 예외: `report --record`가 있으면 `report` 이벤트 1건(감사용). 기본 off.
- 두 명령은 `--db`를 받지 않는다. 설정에서만 온다(원장 오지정 방지).

---

## 12. CLI (`cli.py`)

### 12.1 전역 옵션·환경변수

| 옵션 | 의미 |
|---|---|
| `--config PATH` | 설정 파일(없으면 §3.1 탐색) |
| `--json` | stdout에 JSON 봉투만 |
| `--verbose` | 오류 시 traceback(stderr). JSON 봉투에는 영향 없음 |
| `--actor NAME` | 감사 기록자(1..64자). `bridge.actor`보다 우선 |
| `--version` | `cc-fire-bridge 0.1.0` 출력 후 종료 0 |
| `--help` | argparse 도움말 |

환경변수: `CFB_CONFIG`, `CFB_ACTOR`, `CFB_JSON=1`(=`--json`), `NO_COLOR`(색 없음), `CFB_CLOUD_TOKEN`(기본 토큰 이름).

### 12.2 명령 시놉시스 (정확)

```
cc-fire-bridge init [--actor NAME]
cc-fire-bridge plan --task PATH [--mode local|cloud] [--approval-hash H] [--allow-preview] [--show-prompt]
cc-fire-bridge fire --task PATH [--mode local|cloud] [--approval-hash H] [--allow-preview]
                     [--again --reason REASON] [--wait|--no-wait]
cc-fire-bridge collect (--attempt ID) [--from-file PATH | --fetch] [--no-settle]
cc-fire-bridge reconcile [--after-min N] [--dry-run]
cc-fire-bridge reconcile --resolve ID --as collected|failed --reason REASON [--from-file PATH] [--no-settle]
cc-fire-bridge approve --task PATH --reason REASON [--expires-min N] [--note TEXT]
cc-fire-bridge report [--since Nd|Nh|ISO] [--task ID] [--format md|json] [--record]
cc-fire-bridge status
cc-fire-bridge doctor [--assumptions]
cc-fire-bridge selftest [--keep]
cc-fire-bridge version
```

### 12.3 명령별 동작·종료 코드·data 키

| 명령 | 종료 | `data` 키 | 쓰기 |
|---|---|---|---|
| `init` | 0 성공, 3 설정, 4 잠금(D005), 5 원장 거절(D002/D003/D008/D013) | `created, db, root, root_id, schema_version, chain, warnings` | 예 |
| `plan` | 0 통과, 2 게이트 거절, 3 입력 | `schema:"cfb-plan/1", task:{...}, prompt:{sha256,bytes,text?}, idem_key, checks[], denials[], warnings[], est_micros, budget:{preflight}}` | **아니오** |
| `fire` | 0 `fired`/`collected`, 1 `failed`/`unconfirmed`, 2 `blocked`, 3/4/5/6 오류 | `attempt:{...}, evidence_path, cost, status, session:{id,url}` | 예 |
| `collect` | 0 `collected`, 1 `failed`, 3 종결 불가(E118), 3/4/5 오류 | `attempt, acceptance, cost, evidence_path, budget` | 예 |
| `reconcile` | 0 변화 없음, 1 전이 있음, 3/4/5 | `stale[], transitioned[], resolved[], dry_run` | 조건부 |
| `approve` | 0, 3(태그 없음·사유 짧음), 5 | `approval_hash, task_id, expires_at, tags` | 예 |
| `report` | 0, 1 경고 있음(미확인·체인 경고), 3/5 | `report` | `--record`만 |
| `status` | 0, 1 경고, 3/5 | `status` | 아니오 |
| `doctor` | 0 전부 OK, 1 WARN 있음, 5 FAIL 있음 | `checks[], ok, fail, warn` | 아니오 |
| `selftest` | 0, 6 실패 | `cases[], passed, failed` | 임시 디렉터리 |
| `version` | 0 | — | 아니오 |

`plan --json`의 `data.prompt.text`: 기본 **미포함**(해시·바이트·미리보기 120자만). `--show-prompt`를 주면 포함(터미널 확인용, 리다크션 후).

`fire`의 `--wait` 기본값: `local=true`, `cloud=false`. `--wait`는 종료 후 곧바로 `collect`를 수행한다(사람이 두 번 부르지 않게). `--no-wait`는 `fired`로 남긴다.

### 12.4 JSON 봉투 (`cfb-cli/1`)

```
{"schema":"cfb-cli/1","ok":true,"command":"fire","at":"2026-12-12T13:05:04.512Z",
 "data":{...},"error":null,"warnings":["CFB-W003"]}
```

- 실패: `ok=false`, `error={"code","message","hint"}`, `data`는 **부분 결과**(있으면) 또는 `null`.
- stdout은 **봉투 1개**뿐. 진행 메시지는 stderr. `--json`이 없으면 사람용 요약을 stdout에, 오류는 stderr에.
- 봉투 직렬화 전 `redact`+`sanitize_controls` 1회(마지막 방어).

### 12.5 argparse 규칙 (정확한 함정 회피)

1. `ArgumentParser` 하위 클래스로 `error()`를 `UsageError`로 바꾼다(argparse의 exit 2가 우리 종료 코드 2(BLOCKED)·3(USAGE)와 섞이지 않게).
2. 하위 파서는 `required=True`(`dest="command"`). 없으면 `U001`.
3. `--again`과 `--reason`은 함께 써야 한다: `--again` 없이 `--reason` → `U002`.
4. `--from-file`과 `--fetch` 동시 → `U007`.
5. `--resolve`는 `--as`·`--reason` 필수 → 없으면 `U009`. `--again`만 있고 `--reason`이 없으면 `U009`, `--reason`만 있고 `--again`이 없으면 `U002`(D28). `--as` 값이 collected/failed가 아니면 `U006`.
6. `collect`는 `--attempt` 필수(`--latest` 별칭 없음: 실수를 막는다).
7. 숫자 옵션은 `type=int` 후 범위 검사(음수·0 → `U008`).
8. 알 수 없는 옵션은 `parse_args`가 거절(`U001`).
9. `--json`은 전역·하위 모두 허용(하위에 `SUPPRESS` 기본값).
10. Windows에서 `%*` 인자 보존을 위해 런처가 `-X utf8`을 붙인다(§1.4).

### 12.6 `main()` 고정 순서

```
1  _ensure_utf8_stdio()   (stdin/out/err reconfigure, newline="\n")
2  argv 파싱 (UsageError → 봉투/사람 메시지, exit 3). **사전 스캔 없음**(v1.1·A-H9):
   v1.0의 "첫 비옵션 토켄" 방식은 `cfb --config ./x.toml fire …`에서 `./x.toml`을 명령으로 오인해 U003을 냈다.
   argparse의 "invalid choice"는 `error()` 오버라이드에서 `CFB-U003`으로 바꾼다.
3  --version/--help면 종료
4  config 로드 (실패 → exit 3). **단 `doctor`는 실패해도 디스패치**하고 D02 FAIL로 보고한다.
   `selftest`는 config를 읽지 않는다(임시 디렉터리에서 자기 설정을 만든다) — v1.0은 깨진 설정에서 진단 도구가 죽었다(A-H6).
5  actor 결정: --actor > CFB_ACTOR > config.bridge.actor > "local-user"  (config 로드 **뒤**)
6  명령 디스패치 (dict[명령] → handler)
7  handler 반환 (data, warnings, exit_code)
8  봉투 출력 (redact + sanitize)
9  KeyboardInterrupt → exit 130, 봉투에 error {code:"CFB-U012", message:"중단됨"}
10 CfbError → exit_for(code) / 예상 못한 예외 → CfbError("CFB-X001") exit 6 (--verbose면 traceback)
```

`SIGTERM`(POSIX)도 130과 같은 경로. Windows `CTRL_BREAK`는 `KeyboardInterrupt`로 온다.

---

## 13. 오류 코드 (단일 표 — `errors.ERROR_TABLE`)

> `{detail}`은 리다크션 후 값. 메시지에 비밀값·환경값을 넣지 않는다.

### 13.1 사용법 `CFB-U*` (exit 3)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `CFB-U001` | 사용법 오류: {detail} | `--help`를 확인하세요 |
| `CFB-U002` | 함께 쓸 수 없는 옵션입니다: {detail} | 옵션을 분리하세요 |
| `CFB-U003` | 알 수 없는 명령입니다: {detail} | `--help`를 확인하세요 |
| `CFB-U004` | 필수 옵션이 없습니다: {detail} | `--help`를 확인하세요 |
| `CFB-U005` | 옵션 값이 올바르지 않습니다: {detail} | 값 형식을 확인하세요 |
| `CFB-U006` | `--as`는 collected 또는 failed만 됩니다: {detail} | `--as failed`로 닫으세요 |
| `CFB-U007` | `--from-file`과 `--fetch`는 함께 쓸 수 없습니다 | 하나만 고르세요 |
| `CFB-U008` | 숫자 범위를 벗어났습니다: {detail} | 허용 범위를 확인하세요 |
| `CFB-U009` | `--reason`이 필요합니다(8자 이상): {detail} | 왜 필요한지 한 줄로 적으세요 |
| `CFB-U010` | 이 명령·모드에 쓸 수 없는 옵션입니다: {detail} | 옵션을 빼세요 |
| `CFB-U011` | 지원하지 않는 단위·형식입니다: {detail} | `7d`·`30d`·ISO-8601만 됩니다 |
| `CFB-U012` | 중단되었습니다 | 다시 실행하세요(부분 상태는 원장에 남았습니다) |

### 13.2 입력·설정 `CFB-E*` (exit 3)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `CFB-E101` | 파일이 없습니다: {detail} | 경로를 확인하세요 |
| `CFB-E102` | TOML을 해석할 수 없습니다: {detail} | 지원 문법은 PLAN §4를 보세요 |
| `CFB-E103` | 지원하지 않는 설정 키입니다: {detail} | 화이트리스트(§3.1)를 확인하세요 |
| `CFB-E104` | 설정 값 타입·형식 오류: {detail} | §3.1 키 표를 보세요 |
| `CFB-E105` | 필수 설정이 없습니다: {detail} | 예시는 `examples/bridge.toml` |
| `CFB-E106` | 저장소가 없거나 디렉터리가 아닙니다: {detail} | `[repo].path`를 확인하세요 |
| `CFB-E107` | 저장소 경로가 링크/정션입니다: {detail} | 실제 경로를 쓰세요 |
| `CFB-E108` | 저장소 HEAD를 해석할 수 없거나 작업과 다릅니다: {detail} | `git rev-parse HEAD`로 확인하거나 `plan`을 다시 하세요 |
| `CFB-E109` | 설정 값이 허용 범위를 벗어났습니다: {detail} | §3.1 표를 보세요 |
| `CFB-E110` | 경로가 너무 깁니다: {detail} | 더 짧은 경로를 쓰세요 |
| `CFB-E111` | 크기 상한을 넘었습니다: {detail} | 프롬프트·파일을 줄이세요 |
| `CFB-E112` | 인코딩을 해석할 수 없습니다: {detail} | UTF-8로 저장하세요 |
| `CFB-E113` | JSON을 해석할 수 없습니다(중복 키·NaN 포함): {detail} | 파일을 확인하세요 |
| `CFB-E114` | 작업 JSON 계약 위반: {detail} | `examples/task.example.json` |
| `CFB-E115` | `task_id` 형식 오류: {detail} | `^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$` |
| `CFB-E116` | 수용 기준이 올바르지 않습니다: {detail} | 5종 kind와 필드 규칙(§3.2) |
| `CFB-E117` | 금지 태그가 올바르지 않습니다: {detail} | `pay`/`send`/`delete`/`sign`만 됩니다 |
| `CFB-E118` | 증거·종결 계약 위반: {detail} | 증거 없이 성공으로 닫을 수 없습니다 |
| `CFB-E119` | 링크/정션 경로는 쓸 수 없습니다: {detail} | 실제 경로를 쓰세요 |
| `CFB-E120` | 금액 소수 자리가 너무 많습니다: {detail} | 소수 12자리 이하 |
| `CFB-E121` | 금액이 범위를 벗어났습니다: {detail} | 0 이상 1,000,000 USD 이하 |
| `CFB-E122` | 파일 시스템 오류: {detail} | 경로·권한을 확인하세요 |
| `CFB-E123` | 경로가 허용된 루트 밖으로 나갑니다: {detail} | 루트 안 경로를 쓰세요 |
| `CFB-E124` | 시각 형식을 해석할 수 없습니다: {detail} | `YYYY-MM-DDTHH:MM:SS.mmmZ`(UTC)만 됩니다 |

### 13.3 게이트 `CFB-G*` (exit 2)

| 코드 | 메시지 | 힌트 |
|---|---|---|
| `CFB-G001` | 예산 게이트를 쓸 수 없습니다(fail-closed): {detail} | `budgetctl` 설치·`[budget]` 확인 |
| `CFB-G002` | 예산이 거절했습니다: {detail} | `budgetctl status`로 한도 확인 |
| `CFB-G003` | 비용 상한이 설정 상한을 넘습니다: {detail} | `max_cost_usd`를 낮추거나 `hard_cap_usd`를 올리세요 |
| `CFB-G004` | 킬 스위치가 켜져 있습니다: {detail} | `budgetctl unkill` |
| `CFB-G005` | 쿨다운 중입니다: {detail} | 잠시 뒤 다시 |
| `CFB-G006` | 금지 태그 작업입니다. 승인 해시가 필요합니다: {detail} | `cfb approve --task … --reason …` |
| `CFB-G007` | 승인 해시가 유효하지 않습니다: {detail} | 만료·재사용·내용 변경을 확인하세요 |
| `CFB-G008` | research preview 실행에는 `--allow-preview`가 필요합니다 | 동의하면 플래그를 붙이세요 |
| `CFB-G009` | 작업 시간당 상한을 넘었습니다: {detail} | `[limits].per_task_per_hour` |
| `CFB-G010` | 계정 시간당 상한을 넘었습니다: {detail} | `[limits].per_account_per_hour` |
| `CFB-G011` | 같은 작업이 이미 진행/완료되었습니다(멱등키): {detail} | 결과를 확인하거나 `--again --reason`(unconfirmed는 불가) |
| `CFB-G012` | 클라우드 자격증명이 없습니다: {detail} | `token_env`가 가리키는 환경변수를 설정하세요 |
| `CFB-G013` | 클라우드 모드 설정이 없습니다: {detail} | `routine_id`·`base_url` |
| `CFB-G014` | 실행 일지(run-journal)가 거절했습니다: {detail} | 이전 실행 기록을 확인하세요 |
| `CFB-G015` | 로컬 실행기를 찾을 수 없습니다(호출 전 판정): {detail} | `[executor.local].command` 경로·PATH |
| `CFB-G016` | 예산 선행조건이 맞지 않습니다: {detail} | `budgetctl price list`·`budget.model`·TTL(1~86400) |

### 13.4 원장 `CFB-D*`

| 코드 | 메시지 | exit | 힌트 |
|---|---|---|---|
| `CFB-D001` | 원장이 없습니다: {detail} | 5 | `cfb init` |
| `CFB-D002` | 원장 스키마가 미래 버전입니다: {detail} | 5 | 최신 도구를 쓰세요 |
| `CFB-D003` | 이 도구의 원장이 아닙니다: {detail} | 5 | 다른 `[ledger].dir` |
| `CFB-D004` | 감사 체인이 손상되었습니다: {detail} | 5 | 백업·`doctor` |
| `CFB-D005` | DB 잠금·사용 오류: {detail} | 4 | 재시도 |
| `CFB-D006` | WAL을 지원하지 않는 파일 시스템입니다: {detail} | 5 | 로컬 디스크로 옮기세요 |
| `CFB-D007` | 원장의 루트가 설정과 다릅니다: {detail} | 5 | 새 원장을 만드세요 |
| `CFB-D008` | 원장이 손상되었습니다: {detail} | 5 | 백업 복원 |
| `CFB-D009` | 체인 버전이 달라 검증할 수 없습니다: {detail} | 5 | 도구 버전 확인 |
| `CFB-D010` | 허용되지 않는 상태 전이입니다: {detail} | 5 | 현재 상태를 확인하세요 |
| `CFB-D011` | 시도를 찾을 수 없습니다: {detail} | 5 | `cfb status` |
| `CFB-D012` | append-only 표를 수정하려 했습니다: {detail} | 5 | 이 도구의 정상 경로가 아닙니다 |
| `CFB-D013` | 원장 제약·불변식 위반(코드 버그 신호): {detail} | 5 | `--verbose`로 재현하고 이슈로 남기세요 |

### 13.5 실행기·내부 `CFB-X*`

| 코드 | 메시지 | exit | 힌트 |
|---|---|---|---|
| `CFB-X001` | 내부 오류: {detail} | 6 | `--verbose` |
| `CFB-X002` | 실행기를 찾을 수 없습니다: {detail} | 4 | `[executor.local].command` |
| `CFB-X003` | 실행기가 시간 안에 끝나지 않았습니다: {detail} | 1 | `timeout_sec` |
| `CFB-X004` | 실행기가 비정상 종료했습니다(신호): {detail} | 1 | 캡처 로그 확인 |
| `CFB-X005` | headless JSON 결과를 찾지 못했습니다: {detail} | 1 | `--output-format json` 확인 |
| `CFB-X006` | 네트워크 오류: {detail} | 4 | 연결·프록시 확인 |
| `CFB-X007` | 서버가 요청을 거절했습니다: {detail} | 2 | 본문·자격증명 확인 |
| `CFB-X008` | 서버 오류(5xx): {detail} | 1 | 재실행 금지 — `reconcile` |
| `CFB-X009` | 응답 계약 위반: {detail} | 1 | §0.7 가정(A1/A2) 확인 |
| `CFB-X010` | 리다이렉트·평문 전송을 거부했습니다: {detail} | 4 | `base_url` 확인 |
| `CFB-X011` | 응답이 상한을 넘었습니다: {detail} | 1 | 서버 응답 확인 |
| `CFB-X012` | 증거·캡처 파일을 쓸 수 없습니다: {detail} | 6 | 디스크·권한 |
| `CFB-X013` | 리다크션 후에도 비밀값·제어문자가 남아 기록을 거부했습니다: {detail} | 6 | 걸린 **패턴 이름·위치**만 보고됩니다(값은 로그에 없습니다) |

**종료 코드 규칙(v1.1·D22)**: 표의 `exit`는 그 코드가 **단독으로** CLI 밖으로 나갈 때의 값이다. **시도가 이미 있는 경우**(X003~X009·X011 등) CLI 종료 코드는 §12.3의 **상태 기반** 값(0/1/2)이 우선한다 — 예: 5xx로 `unconfirmed`가 되면 `X008`은 원장·증거에 남지만 `fire`의 exit는 **1**이다. `blocked` 계열(`X007`·`X010`)은 exit **2**. X001·X012·X013은 시도가 없거나 기록 자체가 실패한 경우라 표의 값(6) 그대로다.

### 13.6 경고 `CFB-W*` (거절 아님)

| 코드 | 뜻 |
|---|---|
| `CFB-W001` | 저장소가 dirty다(`allow_dirty=false`여도 진행) |
| `CFB-W002` | 금지 태그 어휘가 프롬프트에 있는데 선언되지 않았다 |
| `CFB-W003` | 비용을 알 수 없어 추정으로 정산했다 |
| `CFB-W004` | 클라우드 세션 ID/URL을 응답에서 찾지 못했다(가정 A1) |
| `CFB-W005` | 예산 정산/무효가 실패했다(재시도 대상) |
| `CFB-W006` | 승인이 24시간 안에 만료된다(방출: G5 통과 시 `expires_ms - now < 86400_000`) |
| `CFB-W007` | 시간당 상한의 90%에 도달했다 |
| `CFB-W008` | 수용 기준 중 수동 항목이 있다(방출: `collect` 판정에서 `manual` 항목이 있을 때) |
| `CFB-W009` | 체인 검증이 부분적이다(limit) |
| `CFB-W010` | 프롬프트가 잘렸다(발생하면 안 됨 — 계약 위반 신호. 방출: `clip()`이 `MAX_PROMPT_BYTES`를 넘겨 자를 때) |
| `CFB-W011` | 늦은 수집(미확인 → 종결) |
| `CFB-W012` | 같은 내용을 다른 모드에서 이미 실행했다 |
| `CFB-W013` | `--again`으로 재실행했다(이중 지출 가능) |
| `CFB-W014` | 자식 프로세스가 남아 있을 수 있다(트리 종료 실패) |
| `CFB-W015` | 서버가 `Retry-After`를 줬다 |
| `CFB-W016` | 시계 역행을 감지해 창을 now 기준으로 다시 계산했다 |
| `CFB-W017` | 저장소 HEAD를 해석하지 못했다 |
| `CFB-W018` | 비용 반올림이 일어났다(소수 7자리 이상) |
| `CFB-W019` | 프로세스가 신호로 종료됐다 |
| `CFB-W020` | 마지막 JSON이 결과 타입이 아니다 |
| `CFB-W021` | 시도를 미확인으로 전이했다 |
| `CFB-W022` | 체인 앵커가 뒤처져 있다 |
| `CFB-W023` | 클라우드 토큰 환경변수가 없다(`plan`에서만) |
| `CFB-W024` | 금지 태그가 없는데 승인 해시를 줬다 |
| `CFB-W025` | 비용 없음 + 추정 정산 꺼짐 → 0으로 정산했다 |
| `CFB-W026` | `budgetctl`을 쓸 수 없어 예산 예행을 건너뛰었다(`plan`) |
| `CFB-W027` | 체인 앵커를 쓰지 못했다 |
| `CFB-W028` | 실행 일지의 입력이 달라 새 step으로 진행했다 |
| `CFB-W029` | 실행 일지 연동에 실패했다(진행은 계속) |
| `CFB-W030` | 캡처가 상한을 넘어 잘렸다 |
| `CFB-W031` | `task.json`이 원장 스냅샷과 다르다(판정은 스냅샷 기준) |
| `CFB-W032` | 수용 기준 `grep`이 시간 예산(파일 2초·전체 30초)을 넘어 멈췄다(`unverified`) |
| `CFB-W033` | `latest.json`을 증거 파일 없이 원장 필드만으로 재구성했다 |
| `CFB-W034` | `executor.local.model`을 설정했지만 실행기가 `--model`을 지원하지 않는다(가정 A7) |
| `CFB-W035` | `budget.model`이 단가표에 없다(`plan` 예행 — `fire`는 `G016`) |
| `CFB-W036` | `plan` 예행에서 킬 스위치·쿨다운을 발견했다(`fire`는 `G004`/`G005`) |
| `CFB-W037` | budgetctl이 **살아 있는 같은 예약**을 돌려줬다(멱등 적중 — 크래시 재시도) |
---

## 14. 자기 증명 (`doctor.py`·`selftest.py`)

### 14.1 `doctor` — D01~D17

`cfb doctor`는 **아무것도 쓰지 않고** 점검만 한다. 각 항목은 `{id, name, status:"OK"|"WARN"|"FAIL", detail, hint}`. 검사 id는 **두 자리**(`D01`)이고 §0.5의 결정 id(`D1`)와 다르다 — 같은 번호가 서로 다른 것을 가리키지 않게 읽는 사람이 주의한다.

| id | 점검 | WARN | FAIL |
|---|---|---|---|
| D01 | Python 3.10+ | — | 3.9 이하 |
| D02 | 설정 로드 | 경고 있음 | `E10x` |
| D03 | 저장소 존재·비링크 | HEAD 해석 불가 | 없음/링크 |
| D04 | 원장 파일 존재·신원 | — | D001/D003/D008 |
| D05 | WAL 모드 | — | `journal_mode != wal` |
| D06 | 스키마 버전 | — | future/corrupt |
| D07 | `root_id` 일치 | — | 불일치(D007) |
| D08 | 체인 검증 | 부분 검증 | 불일치(D004) |
| D09 | 앵커 | absent/stale | truncated/rewritten |
| D10 | 예산 원장 접근 | `budget.enabled=false` / `budgetctl` 없음 / 게이트 응답 이상 | — |
| D11 | `budget.model` 단가 등록 | 미등록 | — |
| D12 | 실행기 | `claude` 없음(WARN, 로컬 미사용 가능) | — |
| D13 | 클라우드 설정 | `routine_id` 빈 값/토큰 없음 | `base_url` 불량 |
| D14 | 증거·시도 디렉터리 쓰기 | — | 쓸 수 없음 |
| D15 | `calls`의 `fired` 행이 시도당 1개 | — | 같은 `attempt_id`에 2개 이상(§7.5) |
| D16 | `immutability_guard` 행이 `attempts`·`approvals`·`tasks`와 1:1 | 고아 guard 행 | guard 없는 기존 행(마이그레이션 전) → WARN + `repair` 안내 |
| D17 | 쓰기 연결이 `recursive_triggers=ON`·`foreign_keys=ON`·`journal_mode=wal` | — | 하나라도 아니면 FAIL |

> v1.1: `doctor`는 **설정이 깨져 있어도 실행**된다(D25). config 로드 실패는 D02 FAIL로 보고되고 나머지 검사는 기본값으로 계속한다. `selftest`는 config를 아예 읽지 않는다(임시 디렉터리에서 스스로 만든다).

`--assumptions`를 주면 §0.7의 A1~A6을 `checks`에 `id:"A1"…`로 붙인다.
종료: FAIL 있으면 5, WARN만 있으면 1, 전부 OK면 0.

### 14.2 `selftest` — S01~S12 (네트워크 0, 임시 디렉터리)

`cfb selftest`는 `tempfile.mkdtemp()` 안에서 **실제 CLI 경로**를 돌린다(가짜 `claude`는 `sys.executable`로 만든 스크립트, 가짜 서버는 loopback `http.server`, 가짜 budgetctl·run-journal은 `sys.executable` 스크립트).

| id | 내용 | 확인 |
|---|---|---|
| S01 | config 파싱 → `Config` 왕복(부록 A 예시) | 필드 값 |
| S02 | task 파싱 → 프롬프트 조립 → 해시 결정성(2회 동일) | `sha256` 같음 |
| S03 | `init` → 멱등 재실행 | `created:false`, 체인 길이 불변 |
| S04 | `plan` → 원장에 행 0개 | `count(attempts)==0`, `count(audit_events)==1`(init만) |
| S05 | `fire`(가짜 claude 성공) → `collect` → `collected` + 증거 | 상태·비용·exit |
| S06 | 같은 작업 재fire → `G011` | 부분 유니크 인덱스 |
| S07 | 금지 태그 → `G006`; `approve` → `fire` 통과; 재사용 → `G007` | 게이트 |
| S08 | 가짜 서버 202 → `fired`(세션 ID) | `session_id` |
| S09 | 가짜 서버 500 → `unconfirmed`, 재fire `G011` | §2.4 |
| S10 | 체인 변조(직접 UPDATE 시도) → `D012`; 파일 절단 → `D004` | 트리거·앵커 |
| S11 | `INSERT OR REPLACE attempts`(recursive_triggers OFF) → `D012`, 행 보존 | immutability_guard(v1.1) |
| S12 | journal 4단계(가짜): start→step→intent→complete, 같은 run 재-step → 10 | §7.7 계약(v1.1) |

`--keep`이면 임시 디렉터리를 지우지 않고 경로를 출력한다. 실패 시 exit 6.

---

## 15. 보안·경계·자원

### 15.1 위협 모델

| 위협 | 신뢰 경계 | 대응 |
|---|---|---|
| 실행기 출력에 비밀값이 섞여 원장·증거·터미널로 샌다 | 실행기 출력은 **비신뢰** | 3중 리다크션(§15.2) |
| 악성 출력의 ANSI/OSC로 터미널을 조작한다(클립보드 쓰기·창 제목) | 비신뢰 | `neutralize_escapes` + 제어문자 제거(§15.3) |
| `task.json` 경로가 저장소 밖/시스템 파일을 가리킨다 | 입력은 반신뢰 | `resolve_input` 봉인(§15.4) |
| `evidence.json`을 통해 control-room으로 제어문자가 흘러간다 | 출력 계약 | `assert_redacted`가 쓰기 직전 검사 |
| 같은 작업이 두 번 실행돼 돈이 두 번 나간다 | 동시성 | 멱등키 유니크 + `BEGIN IMMEDIATE`(§7.6) |
| 원장을 손으로 고쳐 "성공"으로 만든다 | 로컬 파일 | append-only 트리거 + **immutability_guard**(REPLACE 차단, 연결 PRAGMA 무관) + 해시 체인 + 앵커. **로컬 사용자는 끝까지 막을 수 없다**(§15.8) |
| 클라우드 토큰이 원장·로그에 남는다 | 자격증명 | 설정에 이름만, 자식 환경에서 제거, `redact_env` |
| 미확인 호출을 자동 재실행해 이중 과금 | 정책 | `unconfirmed` 재실행 금지(D7) |

### 15.2 비밀값 (3중)

1. **입구**: 설정에는 `token_env`(이름)만. 값이 설정 문자열에 보이면 `E109`. `task.json` 안의 비밀값은 **거절하지 않는다**(사용자가 일부러 넣을 수 있고, 프롬프트는 실행기로 가는 입력이지 출력이 아니다). 대신 프롬프트 원문은 원장·증거에 저장하지 않고 **해시만** 남긴다.
2. **기록**: 캡처·증거·이벤트 payload는 쓰기 직전 `redact` + `redact_env` + `sanitize_controls`.
3. **출력**: 봉투·사람 메시지 직렬화 직전 같은 처리 + `assert_redacted`.

환경값 수집: `env_values()`는 `[env[config.cloud.token_env]]` + 이름이 `CFB_SECRET_`로 시작하는 환경변수 값을 모은다(8자 이상만). `CFB_CONFIG`·`CFB_ACTOR` 같은 일반 값은 경로·이름이라 리다크션 대상이 아니다(출력이 망가진다).(값 자체를 로그에 남기지 않는다). `safety.env_secret_matches`는 "지워진 개수"다.

### 15.3 제어문자·OSC 52

처리 순서(고정): `neutralize_escapes` → `sanitize_controls` → `redact` → `redact_env` → `assert_redacted`.

- `\x1b]52;c;...\x07`(OSC 52, 클립보드) → `[OSC52]` 1개로 치환, 개수 증가.
- `\x1b]0;제목\x07`(창 제목) → `[OSC]`.
- CSI(색·커서) → `[ESC]`. DCS/APC/PM/SOS → `[ESC-SEQ]`.
- C0(탭·개행 제외), DEL, C1(0x80–0x9F), bidi 제어(`202A–202E`,`2066–2069`), zero-width(`200B–200F`), BOM → 제거.
- **터미널에 원문을 절대 쓰지 않는다**: 사람용 출력도 위 처리를 거친다. `--json` 봉투도 같다.
- `stdout.log`/`stderr.log`는 처리 후 텍스트만 저장(원문은 메모리에서 사라진다).

### 15.4 경로 봉인

- 입력 경로: `resolve_input(root, raw)` — 루트(저장소 또는 `--from-file`의 기준) 밖은 거절, 링크/정션 거절.
- 출력 경로: `check_out_path(path, forbid_within=repo)` — 조상 링크 검사, 저장소 안 쓰기 금지.
- `ledger.dir`은 설정 파일 디렉터리 기준으로 풀고, 저장소 안이면 `E109`.
- DB 경로: `check_db_path` — 링크/디렉터리 거절.
- Windows: `os.path.realpath` + `normcase` + reparse point 검사(`st_file_attributes & 0x400`).
- `rel_posix`는 표기용. 판정은 항상 `norm_key`.

### 15.5 자원 상한

| 대상 | 상한 | 초과 시 |
|---|---|---|
| 설정 파일 | 64 KiB | `E102`/`E111` |
| task.json | 256 KiB | `E111` |
| 프롬프트 | 32 KiB | `E111` |
| 캡처(stdout/stderr) | `redaction.max_capture_bytes`(기본 1 MiB) | 잘라냄 + `W030` |
| `--from-file` | 4 MiB | `E111` |
| headless JSON 파서 | 4 MiB(`MAX_LOG_BYTES`) | 앞부분만 파싱(뒤 200줄 스캔) — 캡처 상한(1 MiB)과 다르다(A-L11) |
| HTTP 응답 | 64 KiB | `X011` |
| acceptance 항목 | 20 | `E116` |
| grep 파일 | `max_files`(기본 500) | 그만 읽고 `unverified`+detail |
| grep 파일 크기 | 1 MiB/파일 | 건너뜀(개수 보고) |
| 정규식 | 200자, 선형 안전검사 | `E116` |
| 정규식 **실행 시간** | 파일당 2초·전체 30초 | 그만 읽고 `unverified` + `W032` (v1.1·D23) |
| 동시 실행 | 브리지 자신은 병렬 실행을 하지 않는다(호출 1개). 여러 프로세스가 같은 원장을 쓰면 WAL·`BEGIN IMMEDIATE`로 **직렬화**된다(§20.1-7) | — |
| DB busy | 4회 재시도(총 ~0.6s) | `D005` |

**정규식 안전검사**(`task.py`): ① 패턴 길이 ≤ 200 ② `(?:.*)*`·`(a+)+` 같은 중첩 수량자 탐지(괄호 안 수량자 + 괄호 뒤 수량자) ③ 역참조(`\1`) 거절 ④ lookbehind 가변 길이 거절. 목적은 ReDoS 차단이며, 완전 판정은 아니고 **거칠게 위험한 것만** 막는다(테스트에 8개 케이스).

### 15.6 출력 채널 경계

- stdout: 봉투 1개(또는 사람용 요약). 실행기 원문은 직접 흘리지 않는다.
- stderr: 진행·경고. 여기에도 비밀값 금지(같은 리다크션).
- `--verbose` traceback: `traceback.format_exc()`를 쓰되(지역변수 값은 포함되지 않는다) 메시지를 리다크션한다. 경로·설정값은 그래도 남을 수 있음을 README에 적는다.

### 15.7 원장 변조

- 트리거가 UPDATE/DELETE를 막는다. **`INSERT OR REPLACE`는 `immutability_guard` 표가 막는다** — `PRAGMA recursive_triggers`는 연결 지역 설정이라 sqlite3 CLI 기본값(OFF)에서 뚫렸다(실측, A-H1).
- `tasks`(작업 스냅샷)도 append-only다(v1.1). v1.0은 `tasks`에 아무 보호도 없어 `acceptance_json`을 고쳐도 `task_fp`가 그대로였다 — collect 판정이 조용히 바뀔 수 있었다(A-H10).
- 남은 구멍: `calls`·`acceptance_results`·`audit_events`의 **REPLACE**는 guard 대상이 아니다(각각 I12·증거 파일 해시·체인 해시가 사후 검출한다). `doctor` D15가 `calls` 중복을 본다.
- 체인 해시로 **행 내용 변경**을 잡는다. 재작성+체인 재계산은 앵커 파일(원장 밖)이 잡는다.
- `verify_chain`은 `id` 연속성도 본다(행 삭제는 트리거가 막지만, 파일 복원으로 생길 수 있다).

### 15.8 보호하지 않는 것 (정직하게)

1. **로컬 사용자 = 신.** 원장 파일을 통째로 갈아 끼우고 앵커까지 다시 쓰면 막을 수 없다. guard 표도 같은 파일 안에 있으므로 **파일 단위 교체**는 못 막는다. 이 도구는 "실수"와 "실행기 출력"을 막지, 같은 계정의 적대자를 막지 않는다.
2. **승인은 규율이다.** `cfb approve`를 실행할 수 있는 사람은 승인할 수 있다. `--approval-hash`는 "실수로 결제 작업을 무인 실행"을 막는 장치이지 인증이 아니다.
3. **상한 경합 창(수 ms)**: §7.6. 예산 게이트가 2차 방어.
4. **실행기 내부 행동**: `claude`가 저장소 밖에서 무엇을 하는지는 이 도구가 보지 못한다. 샌드박스·권한은 실행기 소관.
5. **클라우드 API 계약**: §0.7의 가정이 틀리면 `X009`/`W004`로 드러나고, 실행 여부는 `unconfirmed`로 남는다.
6. **프롬프트 원문 보존**: 저장하지 않으므로 "그때 무엇을 시켰나"는 `task.json`(사용자 파일)과 프롬프트 해시로만 확인된다. 원하면 `plan --show-prompt`를 실행 시점에 저장해 두는 것은 사용자 몫.

---

## 16. Windows/Linux 이식성

### 16.1 공통 규칙

- 모든 텍스트 파일: `encoding="utf-8"`, `newline="\n"`. 읽기는 `newline=""` 후 직접 정규화.
- 경로: `pathlib.Path`만. 문자열 연결·`os.sep` 가정 금지.
- 프로세스: `subprocess.Popen`에 리스트 인자(`shell=False`). Windows에서 `%*`·`&`·`)`가 들어간 인자를 런처가 깨지 않게 `-m` 호출(§1.4).
- 시그널: POSIX `SIGTERM`/`SIGINT`, Windows `CTRL_BREAK` → `KeyboardInterrupt`.
- 콘솔 인코딩: `sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")` (가능할 때만).
- 임시 파일: 같은 디렉터리(원자적 교체 보장). `tempfile`은 selftest만.
- **`--out` 옵션은 없다**(v1.1 명시). 출력 경로는 `bridge.toml`의 `[ledger]`에서만 오고 `check_out_path`로 봉인한다. 파일 경로를 받는 유일한 입력은 `collect --from-file`·`--task`이고 둘 다 `resolve_input`(링크 거부)을 거친다. v1.0의 brief에 있던 "`--out` 링크 정책"은 이 도구에 해당 옵션이 없어 **경로 봉인 정책으로 대체**한다(A-L7).
- 심볼릭 링크 테스트: Windows 비관리자는 `os.symlink`가 실패한다 → `unittest.skipUnless`로 건너뛰되, **정션(reparse) 테스트는 `mklink /J` 대신 기존 디렉터리 reparse를 만들 수 없으면 skip**하고 사유를 남긴다.

### 16.2 8.3 단축명 정규화 (실제 결함의 재발 방지)

`RUNNER~1`과 `runneradmin`처럼 같은 디렉터리의 두 표기가 생기면 `root_id`가 갈라져 원장이 "다른 루트"로 보인다.

- `root_id`·포함 판정은 `os.path.normcase(os.path.realpath(os.path.abspath(p)))`.
- `realpath`가 8.3을 풀지 못하는 환경(구형 Windows)에서는 `os.path.abspath`만으로도 같은 결과가 나오게 **표기 정규화를 한 곳(`norm_key`)에서만** 한다.
- 테스트: 같은 디렉터리에 대해 `Path` 표기 3종(긴 이름, 대문자, 후행 구분자)으로 `root_id`가 같은지.

### 16.3 `.cmd` 런처 함정

- `if (...)` 블록 안에서 `%*`를 쓰면 `)`·`&` 포함 인자가 깨진다 → 인터프리터 선택과 실행을 분리(§1.4).
- `where py`의 `ERRORLEVEL`은 `set` 뒤에 바로 오지 않으면 덮인다 → 즉시 비교.
- `%ERRORLEVEL%`을 `setlocal` 안에서 `exit /b`로 넘긴다.
- 경로에 공백·한글: `"%ROOT%"`처럼 항상 따옴표.

### 16.4 긴 경로·잠금

- Windows 260자 제한: `ledger.dir`이 깊으면 `E110`. `\\?\` 접두는 쓰지 않는다(도구 간 호환).
- WAL 파일 잠금: 같은 원장을 두 프로세스가 쓰면 `busy_timeout` 후 `D005`. `selftest`는 단일 프로세스만 쓴다.
- 백신·동기화 폴더(OneDrive)에서 `os.replace` 실패 가능 → `D005`로 매핑, 힌트에 "동기화 폴더 밖".
---

## 17. 테스트 계획 (`tests/`, 표준 unittest)

### 17.0 규칙

- 러너: `python -m unittest discover -s tests` (외부 패키지 0). CI는 3.12, 로컬은 3.10+.
- 파일: `test_<모듈>.py`, 클래스 `XxxTests(unittest.TestCase)`, 메서드 `test_<접두><번호>_<슬러그>`.
- 공통: `support.run_cli(argv, env=None, cwd=None) -> Result(code:int, out:str, err:str, data:dict|None)`; 모든 테스트는 `tempfile.mkdtemp()` 루트를 쓰고 `tearDownClass`에서 정리.
- 고정 시각: `support.NOW = 1_800_000_000_000` (ms). 원장·증거 테스트는 `now=`를 주입한다.
- 네트워크·실제 `claude` 실행 **금지**. 가짜는 `tests/fake_claude.py`(파이썬 스크립트)와 `tests/fake_server.py`(loopback).
- 총 **386** 케이스(v1.1: `mn01`~`jt08`. v1.0의 329 + 감사 회귀 57).

### 17.1 `tests/support.py` (API)

```
NOW = 1_800_000_000_000

@dataclass(frozen=True)
class Result:
    code: int; out: str; err: str; data: dict | None
    def attempt(self) -> dict: ...

def run_cli(argv: Sequence[str], *, env: Mapping[str,str] | None = None,
            cwd: Path | None = None, stdin: str | None = None) -> Result: ...
def make_root(tmp: Path) -> Path: ...                  # repo + .git/HEAD
def make_config(root: Path, **overrides) -> Path: ...  # bridge.toml 작성
def make_task(root: Path, **overrides) -> Path: ...    # task.json 작성
def init_ledger(root: Path) -> Path: ...               # cfb init
def fake_claude(tmp: Path, *, exit_code: int = 0, stdout: str = "", stderr: str = "",
                sleep: float = 0.0, raw_stdout: bytes | None = None) -> Path: ...
def start_fake_server(routes: Sequence[tuple[str, int, dict, bytes]],
                      *, delay: float = 0.0) -> tuple[str, Callable[[], list[dict]]]: ...
def fake_budgetctl(tmp: Path, *, mode: str = "ok") -> Path: ...   # ok|deny|kill|cooldown|settled-idem|usage-error
def fake_journal(tmp: Path, *, mode: str = "ok") -> Path: ...     # ok|done|busy|unknown|no-run
def read_evidence(root: Path, task_id: str, attempt_id: str) -> dict: ...
```

### 17.2 `test_money.py` — 13

| id | 케이스 | 기대 |
|---|---|---|
| mn01 | `parse_usd("0.0042")` | `4200` |
| mn02 | `parse_usd("1")` | `1_000_000` |
| mn03 | `parse_usd("1.5")` | `1_500_000` |
| mn04 | `parse_usd("0")` | `0` |
| mn05 | `parse_usd("0.0000001")` (7자리) | `E120`(1 micro 미만) |
| mn06 | `parse_usd("1000001")` | `E121` |
| mn07 | `parse_usd("-1")` | `E121` |
| mn08 | `parse_usd(1)` / `parse_usd(1.0)` | `E104`(타입) |
| mn09 | `parse_usd(Decimal("2.5"))` | `2_500_000` |
| mn10 | `format_micros(0)` | `"0.00"` |
| mn11 | `format_micros(4200)` | `"0.0042"` |
| mn12 | `from_json_number(Decimal("0.41235"))` | `(412350, False)`; `Decimal("0.00000049")` → `(0, True)` |
| mn13 | 정확성 경계: `parse_usd("0.000001")` / `parse_usd("0.0000001")` / `parse_usd("0.1234565")` | `1` / `E120`(반올림 금지) / `E120`(micro 비정수) |

### 17.3 `test_text.py` — 23

| id | 케이스 | 기대 |
|---|---|---|
| tx01 | CRLF/CR 혼합 정규화 | LF, 끝 `\n` 1개 |
| tx02 | BOM 제거 | BOM 없음, `utf-8-sig` 인식 |
| tx03 | NFD → NFC | 같은 바이트 |
| tx04 | 줄 끝 공백·탭 제거 | 제거 |
| tx05 | 빈 줄 5개 → 2개 | 2개 |
| tx06 | `detect_eol` 3종 | `lf`/`crlf`/`mixed` |
| tx07 | C0·DEL 제거 | 개수 반환 |
| tx08 | bidi·zero-width 제거 | 제거 |
| tx09 | OSC 52 | `[OSC52]` 1개, 개수 1 |
| tx10 | CSI 색 시퀀스 | `[ESC]` |
| tx11 | DCS/APC | `[ESC-SEQ]` |
| tx12 | `sk-…` 리다크션 | `[REDACTED:openai_key]` |
| tx13 | `Bearer abc…` 대소문자 | 리다크션 |
| tx14 | 환경값 8자 이상 정확 일치 | 리다크션 |
| tx15 | 환경값 7자 | 무시(치환 0) |
| tx16 | `assert_redacted` 비밀값 포함 | `E118`(메시지에 값 없음) |
| tx17 | `assert_redacted` 깨끗한 dict | 통과 |
| tx18 | `canonical_json` 키 정렬·구분자 | 정확한 문자열 |
| tx19 | `atomic_write_text` 덮어쓰기 | 새 내용, 잔여 tmp 없음 |
| tx20 | `read_text_limited` 상한 초과 | 잘린 텍스트 + `True` |
| tx21 | `?access_token=ZZZZ…` / `MY_SECRET_TOKEN=…` | 둘 다 `[REDACTED:generic_kv]`(밑줄 경계 회귀, A-H7) |
| tx22 | `ANTHROPIC_API_KEY=sk-ant-…` | `anthropic_key`로 리다크션(패턴 순서 회귀) |
| tx23 | `sanitize_url("https://h/p?token=x#f")` | `("https://h/p", True)`; `assert_redacted` 메시지에 값 없음 |

### 17.4 `test_paths.py` — 18

| id | 케이스 | 기대 |
|---|---|---|
| pa01 | 같은 경로 `root_id` 2회 | 같음(16 hex) |
| pa02 | 표기 3종(대문자·후행 `/`·`.` 포함) | 같은 `root_id` |
| pa03 | `resolve_input(root, "../x")` | `E123` |
| pa04 | 없는 파일 | `E101` |
| pa05 | `rel_posix` 깊은 파일 | POSIX 상대 경로 |
| pa06 | POSIX 파일명에 역슬래시 | 거절(`E123`) |
| pa07 | 형제 디렉터리(`/a` vs `/ab`) | `is_within` False |
| pa08 | 파일 심볼릭 링크 | `E119` |
| pa09 | 조상이 링크인 출력 경로 | `E119` |
| pa10 | 파일 자리에 디렉터리 | `E104` |
| pa11 | `forbid_within=repo` | `E109` |
| pa12 | 없는 저장소 | `E106` |
| pa13 | 링크인 저장소 | `E107` |
| pa14 | `.git/HEAD` → `refs/heads/main` | 40 hex |
| pa15 | worktree `.git` 파일(`gitdir: …`) | HEAD 해석 |
| pa16 | `packed-refs`만 있는 저장소 | HEAD 해석 |
| pa17 | POSIX `os.stat_result`(st_file_attributes 없음) | `False`, `AttributeError` 없음 |
| pa18 | `st_reparse_tag = 0xA000000C` 목킹 | `is_junction=True`, `resolve_repo`가 `E107` |

### 17.5 `test_tomlsubset.py` — 27

| id | 케이스 | 기대 |
|---|---|---|
| tm01 | 기본 테이블·키 | dict |
| tm02 | 문자열 안 `#` | 보존 |
| tm03 | 값 뒤 주석 | 제거 |
| tm04 | 같은 테이블 재선언 | `E102` |
| tm05 | 자식 먼저, 부모 나중 | 허용 |
| tm06 | 중복 키 | `E102`(줄 번호) |
| tm07 | 점 키 | `E102` |
| tm08 | float | `E102` |
| tm09 | 날짜 | `E102` |
| tm10 | 리터럴 문자열 `'C:\x'` | `C:\x` |
| tm11 | 삼중 따옴표 | `E102` |
| tm12 | 배열 후행 쉼표 | 허용 |
| tm13 | 빈 배열 | `[]` |
| tm14 | 혼합 배열 | `E102` |
| tm15 | `truee` | `E102` |
| tm16 | `-0` | `0` |
| tm17 | 64비트 초과 정수 | `E102` |
| tm18 | 한글 bare key | `E102` |
| tm19 | 따옴표 키 | 허용 |
| tm20 | 줄 끝 `\` | `E102` |
| tm21 | 빈 파일 / 주석만 | `{}` |
| tm22 | BOM + CRLF | 정상 |
| tm23 | 65 KiB | `E102` |
| tm24 | 서로게이트 `\uD800` | `E102` |
| tm25 | `a = 1_` / `a = 1__2` / `a = 007` | `E102` |
| tm26 | `["a.b"]` 헤더 + 키 | `{"a.b": {...}}` |
| tm27 | `a = "\U00110000"` / raw 0x01 | `E102` |

### 17.6 `test_config.py` — 18

| id | 케이스 | 기대 |
|---|---|---|
| cf01 | 부록 A 예시 | 전 필드 파싱 |
| cf02 | 파일 없음 | `E101` |
| cf03 | 모르는 키 | `E103` |
| cf04 | `timeout_sec = "abc"` | `E104` |
| cf05 | `[repo]` 없음 | `E105` |
| cf06 | `default_mode = "remote"` | `E109` |
| cf07 | `base_url = "http://api.example.com"` | `E109` |
| cf08 | `http://127.0.0.1` + 플래그 true | 허용 |
| cf09 | `token_env = "sk-abc…"` | `E109`(비밀값) |
| cf10 | `ledger.dir`이 저장소 안 | `E109` |
| cf11 | `body_extra_json = "[1]"` | `E104` |
| cf12 | `extra_patterns = ["("]` | `E109` |
| cf13 | 생략 키 기본값 | 기본값 적용 |
| cf14 | `config_sha256` 2회 | 같음 |
| cf15 | `--config` vs `$CFB_CONFIG` vs `./bridge.toml` 우선순위 | `--config` 채택 |
| cf16 | actor 우선순위 | `--actor` > env > 설정 |
| cf17 | `[journal] db`·`timeout_sec` 생략/지정 | 기본값 `""`/20, 5..120 |
| cf18 | `base_url`에 `user:pass@` | `E109` |

### 17.7 `test_task.py` — 19

| id | 케이스 | 기대 |
|---|---|---|
| tk01 | 부록 B.1 예시 | 파싱 |
| tk02 | 파일 없음 | `E101` |
| tk03 | 중복 키 | `E113` |
| tk04 | `NaN` | `E113` |
| tk05 | `schema` 다름 | `E114` |
| tk06 | 모르는 최상위 키 | `E114` |
| tk07 | `task_id = "a!"` | `E115` |
| tk08 | title 201자 | `E114` |
| tk09 | prompt 32 KiB + 1 | `E111` |
| tk10 | 수용 기준 21개 | `E116` |
| tk11 | `id` 중복 | `E116` |
| tk12 | `kind = "shell"` | `E116` |
| tk13 | `pattern = "("` | `E116` |
| tk14 | `(a+)+$` | `E116`(ReDoS) |
| tk15 | `forbidden_tags = ["deploy"]` | `E117` |
| tk16 | `repo_head` 39자 | `E108` |
| tk17 | `max_cost_usd = "9.00"` + cap 5 | `G003` |
| tk18 | `check.path = "../../etc/passwd"` | `E116` |
| tk19 | `check.path = "a\b.md"` | `E116`(역슬래시 거부) |

### 17.8 `test_prompt.py` — 10

| id | 케이스 | 기대 |
|---|---|---|
| pr01 | 2회 조립 | 같은 바이트·해시 |
| pr02 | 금지 태그 2개 | 태그 줄에 둘 다 |
| pr03 | 태그 없음 | 기본 금지 문장 |
| pr04 | title 앞뒤 공백·CRLF | 정규화 |
| pr05 | `sha256` 재계산 | 일치 |
| pr06 | 33 KiB | `E111` |
| pr07 | `mode="cloud"` | 모드 줄 포함 |
| pr08 | "결제" + 태그 없음 | `W002` |
| pr09 | `notes` 비밀 문장 | 프롬프트에 없음 |
| pr10 | NFD 제목 | NFC로 조립 |

### 17.9 `test_gate.py` — 26

| id | 케이스 | 기대 |
|---|---|---|
| gt01 | 태그 없음·승인 없음 | 통과 |
| gt02 | 태그 `pay`·승인 없음 | `G006` |
| gt03 | 승인 정상 | 통과, `approval.hash` |
| gt04 | 승인 만료 1ms 전 / 같은 ms | 통과 / `G007` |
| gt05 | 승인 후 HEAD 변경 | `G007` |
| gt06 | 승인 재사용 | `G007` |
| gt07 | 승인 해시 없음(원장에 행 없음) | `G007` |
| gt08 | 승인 행 변조 | `G007` |
| gt09 | preview + 플래그 없음 | `G008` |
| gt10 | preview + 플래그 | 통과 |
| gt11 | 클라우드 토큰 없음 | `G012` |
| gt12 | `routine_id` 빈 값 | `G013` |
| gt13 | local + `routine_id` 빈 값 | 통과 |
| gt14 | `max_cost > hard_cap` | `G003` |
| gt15 | 같은 멱등키 `collected` | `G011` |
| gt16 | 같은 멱등키 `failed` | 통과 |
| gt17 | `unconfirmed` + `--again` | `G011` |
| gt18 | task 30회/시간 | `G009` |
| gt19 | account 100회/시간 | `G010` |
| gt20 | `refused` 50회 | 통과 |
| gt21 | 클라우드 429 매핑 | `G009` + `retry_after` |
| gt22 | `checks[]` 12개 항목 | id 전부 존재 |
| gt23 | approve mode=local → fire mode=cloud | `G007`(digest mode 불일치) |
| gt24 | approve `--mode cloud` → fire cloud | 통과 |
| gt25 | 같은 idem·새 attempt로 두 번 예약 | budgetctl에 다른 `--idem-key`(salt) |
| gt26 | `prompt_arg=true` + 8193 B | `E111` (스폰 전, G1) |

### 17.10 `test_budget.py` — 19

| id | 케이스 | 기대 |
|---|---|---|
| bd01 | `available()` 정상 | `(True, "0.…")` |
| bd02 | 실행 파일 없음 | `(False, …)` |
| bd03 | `gate` allowed | `reservation_id` |
| bd04 | `gate` exit 3 | `G002` |
| bd05 | `BC-D001` 킬 | `G004` |
| bd06 | 쿨다운 코드 | `G005` |
| bd07 | JSON 깨짐 | `G001` |
| bd08 | `settle` 정상 | `ok=True` |
| bd09 | `settle` `BC-E301` | `ok=False` + `W005` |
| bd10 | `void` 두 번 | 둘 다 `ok` |
| bd11 | `price_models` | 모델 목록 |
| bd12 | `budget.enabled=false` | 예약 없이 allowed |
| bd13 | `timeout` | `G001` |
| bd14 | stderr 1 KB | 상세 200바이트로 절단 |
| bd15 | `BC-D005`(정산된 멱등키) | `G011` |
| bd16 | exit 1 `BC-E201`(단가 미등록) | `G016` |
| bd17 | `timeout_sec=86400` | ttl 86400(클램프), `BC-U005` 없음 |
| bd18 | `void` 두 번 | 둘 다 ok(`idempotent:true`) |
| bd19 | `settle` `BC-E302` | `ok=False` + `W005` |

### 17.11 `test_ledger.py` — 35

| id | 케이스 | 기대 |
|---|---|---|
| lg01 | `init` | 파일·표·트리거·meta |
| lg02 | `init` 재실행 | `created=False`, 이벤트 그대로 |
| lg03 | budgetctl 원장을 지정 | `D003` |
| lg04 | `user_version=99` | `D002` |
| lg05 | WAL 아닌 FS(모의) | `D006` |
| lg06 | `root_id` 다름 | `D007` |
| lg07 | `audit_events` UPDATE | `D012` |
| lg08 | DELETE | `D012` |
| lg09 | `INSERT OR REPLACE` | `D012` |
| lg10 | `collected → fired` | `D010` |
| lg11 | `attempt_id` 변경 | `D012` |
| lg12 | 승인 두 번째 사용 | `D012`(트리거) |
| lg13 | 살아 있는 멱등키 중복 | `IntegrityError` → `G011` |
| lg14 | `failed` 뒤 같은 키 | 삽입 성공 |
| lg15 | `attempt_seq` 연속 | 1,2,3 |
| lg16 | acceptance revision | 1,2 |
| lg17 | 체인 정상 | `ok=True`, head 일치 |
| lg18 | payload 1바이트 변조 | `D004`, `first_bad_id` |
| lg19 | 앵커 seq > count | `truncated` |
| lg20 | 앵커 seq < count | `stale` + `W022` |
| lg21 | `collected`인데 `finished_ms NULL` | CHECK 실패 |
| lg22 | `failed`인데 `error_code NULL` | CHECK 실패 |
| lg23 | busy 재시도 | 4회 후 성공 |
| lg24 | `readonly` 없는 파일 | `D001`, 파일 미생성 |
| lg25 | `count_calls` 창 경계 | 왼쪽 제외 |
| lg26 | `meta.chain_head` 갱신 | 마지막 해시 |
| lg27 | 이벤트 payload 비밀값 | 저장 전 리다크션 |
| lg28 | `get_approval` | 필드 왕복 |
| lg29 | 같은 `task_id`·다른 내용으로 fire | `task_fp` 2행, 과거 시도의 스냅샷 불변 |
| lg30 | `INSERT OR REPLACE attempts`(`recursive_triggers=OFF`) | `D012`, 원래 행 보존 |
| lg31 | `tasks` 같은 `task_fp`·다른 `acceptance_hash` | `D012`(snapshot content differs) |
| lg32 | `tasks` UPDATE / DELETE | `D012` |
| lg33 | `pre_hashes_json` 왕복 | 같은 dict |
| lg34 | `immutability_guard` 1:1 | attempt/approval/task 행 수 일치(D16) |
| lg35 | 종결 전이에 `finished_ms` 누락 | `D013` (CHECK 아님) |
### 17.12 `test_executor_local.py` — 20

| id | 케이스 | 기대 |
|---|---|---|
| el01 | 기본 argv + stdin | 프롬프트가 stdin으로, argv에 없음 |
| el02 | `prompt_arg=true` | 마지막 인자가 프롬프트 |
| el03 | `prompt_arg=true` + 9 KiB | `E111` |
| el04 | 명령 없음 | `X002`, `kind="failed"` |
| el05 | exit 3 | `exit_code=3` |
| el06 | `sleep 5` + timeout 1 | `X003`, `killed=True` |
| el07 | 자기 자신 SIGTERM(POSIX) | `exit_code=-1`, `W019` |
| el08 | 2 MiB stdout | `W030`, 파일 ≤ 상한 |
| el09 | stderr에 `sk-…` | 저장 파일에 없음 |
| el10 | 자식 환경에 클라우드 토큰 | 제거됨 |
| el11 | `NO_COLOR` 미설정 | `NO_COLOR=1` 추가 |
| el12 | `meta.json` 필드 | 12개 키 존재 |
| el13 | `cwd` | 저장소 실경로 |
| el14 | stdout/stderr 동시 1 MiB | 교착 없이 완료 |
| el15 | 한글 출력 | UTF-8 보존 |
| el16 | CRLF 출력 | `\n` 정규화 |
| el17 | 종료 코드 255 | 그대로 |
| el18 | 손자 프로세스(POSIX) | `kill_tree`가 함께 종료 |
| el19 | `prompt_arg=true` | 자식 stdin = DEVNULL(파이프 아님) |
| el20 | `model="x"` | argv에 `--model x` |

### 17.13 `test_executor_cloud.py` — 22

| id | 케이스 | 기대 |
|---|---|---|
| ec01 | `build_url` | `…/v1/claude_code/routines/<id>/fire` |
| ec02 | `routine_id`에 `/` | 퍼센트 인코딩 |
| ec03 | 202 + `session_id` | `fired` |
| ec04 | 200 + `id`/`url` 별칭 | `fired` |
| ec05 | 202 + 세션 없음 | `fired` + `W004` |
| ec06 | 401 | `blocked` + `G012` |
| ec07 | 403 | `blocked` + `G012` |
| ec08 | 429 + `Retry-After: 30` | `blocked` + `G009` + 30 |
| ec09 | 500 | `unconfirmed` + `X008` |
| ec10 | 400 | `blocked` + `X007` |
| ec11 | 302 | `X010`(리다이렉트 거부) |
| ec12 | 연결 거부 | `failed` + `X006` |
| ec13 | 응답 지연 > timeout | `unconfirmed` + `X006` |
| ec14 | 원격 `http://` | `X010` |
| ec15 | `body_extra_json` 병합 | 본문에 키 존재 |
| ec16 | `body_extra`가 `prompt` 덮음 | `E103`(설정 단계) |
| ec17 | 응답 `not json` | `unconfirmed` + `X009` |
| ec18 | 70 KiB 응답 | `X011` |
| ec19 | 헤더 | `Authorization`만, 토큰은 로그에 없음 |
| ec20 | 서버 기록 1회 | 재시도 없음(1 POST) |
| ec21 | `session_url`에 쿼리·프래그먼트 | 저장 값은 scheme+host+path, `W004` |
| ec22 | `body_extra`가 `prompt` 덮음 | `E103`(설정 단계) |

### 17.14 `test_collect.py` — 25

| id | 케이스 | 기대 |
|---|---|---|
| co01 | 마지막 줄 JSON | 채택 |
| co02 | JSON 뒤 로그 1줄 | 채택 |
| co03 | 앞 150줄 로그 | 채택 |
| co04 | JSON 없음 | `X005` → `failed` |
| co05 | `total_cost_usd: "0.0042"` | 4200 |
| co06 | `0.0000004` | 0 + `W018` |
| co07 | `-1` | `total=None` + `W003` |
| co08 | `is_error=true` exit 0 | `failed` |
| co09 | exit 2 + JSON | `failed`, `cost` 기록 |
| co10 | 기준 전부 pass | `overall="pass"` |
| co11 | 하나 fail | `overall="fail"` |
| co12 | manual만 | `overall="unverified"` |
| co13 | `file_changed` 비교 | pass/fail |
| co14 | `file_exists` 링크 | fail |
| co15 | `grep` 디렉터리 | 일치 수 |
| co16 | `max_files` 초과 | `unverified` + detail |
| co17 | `result_contains` | pass |
| co18 | `unconfirmed` 늦은 수집 | `collected` + `W011` |
| co19 | `collected` 재수집 | revision 2, 상태 불변 |
| co20 | `blocked` 수집 | `E118` |
| co21 | 클라우드 시도(로컬 meta 없음) `file_changed` | 원장 `pre_hashes`로 pass/fail |
| co22 | `--from-file` evidence `attempt_id` 불일치 | `E118` |
| co23 | `total_cost_usd: -1` | `total=None` + `W003` |
| co24 | ReDoS류 패턴 + 큰 파일 | 2초에서 멈춤, `unverified` + `W032` |
| co25 | `resolve --as failed` 뒤 `latest.json` | status=failed(증거 사본 + 원장 오버레이) |

### 17.15 `test_reconcile.py` — 15

| id | 케이스 | 기대 |
|---|---|---|
| rc01 | `planned` 2분 경과 | `unconfirmed` |
| rc02 | `fired` 19분 / 20분 | 그대로 / `unconfirmed` |
| rc03 | `--dry-run` | 목록만, 행 불변 |
| rc04 | 전이 시 증거 | `status:"unconfirmed"` |
| rc05 | `--resolve --as collected` + 파일 없음 | `E118` |
| rc06 | `--resolve --as failed` | `failed` + 추정 정산 |
| rc07 | `--no-settle` | `budget_settled=False` |
| rc08 | `--reason "짧"` | `U009` |
| rc09 | `--as blocked` | `U006` |
| rc10 | `unconfirmed` 재실행 | 대상 아님 |
| rc11 | collect와 reconcile 경합 | 하나만 성공 |
| rc12 | `age_min` 계산 | 정수 |
| rc13 | `reconcile` 이벤트 payload | `age_ms` 존재 |
| rc14 | `--after-min 4` | `U008` |
| rc15 | `planned` 임계 `after_min=20` | 정수 600000ms(부동소수 없음) |

### 17.16 `test_report_status.py` — 11

| id | 케이스 | 기대 |
|---|---|---|
| rp01 | 상태별 합계 | counts·cost 합 |
| rp02 | 미확인 목록 | 나이·next |
| rp03 | 차단 코드 집계 | G006/G011 개수 |
| rp04 | 체인 요약 | `chain.ok` |
| rp05 | Markdown 파이프 이스케이프 | `\|` |
| rp06 | `--since 30d` / ISO / 잘못된 값 | 창 / `U011` |
| rp07 | `next_action` 우선순위 | unconfirmed 먼저 |
| rp08 | `status` 쓰기 없음 | 이벤트 수 불변 |
| rp09 | JSON 스키마 키 | `cfb-status/1` |
| rp10 | 빈 원장 | `counts.total=0`, exit 0 |
| rp11 | 증거 파일 삭제 후 `latest.json` 재생성 | `W033`, 원장 필드만 |

### 17.17 `test_cli.py` — 22

| id | 케이스 | 기대 |
|---|---|---|
| cl01 | `--version` | `cc-fire-bridge 0.1.0` |
| cl02 | `--help` | exit 0 |
| cl03 | 모르는 명령 | `U001` exit 3 |
| cl04 | `plan` without `--task` | `U001` |
| cl05 | `--again` without `--reason` | `U009` |
| cl06 | `--from-file` + `--fetch` | `U007` |
| cl07 | `--resolve` without `--as` | `U009` |
| cl08 | fire 결과별 exit | 0/1/2 |
| cl09 | 봉투 키 | 7개 |
| cl10 | `--json` 출력 1줄 | 개행 1개 |
| cl11 | 텍스트 모드 stdout | 봉투 아님, 요약 |
| cl12 | 경고 있는 성공 | `warnings` 비어 있지 않음 |
| cl13 | 오류 봉투 리다크션 | 비밀값 없음 |
| cl14 | actor 우선순위 | 감사 행 actor |
| cl15 | `CFB_JSON=1` | 봉투 |
| cl16 | SIGINT | exit 130 |
| cl17 | `plan` 후 원장 | 시도 0개 |
| cl18 | `fire --no-wait` | `fired` 유지 |
| cl19 | `cfb --config ./x.toml plan …` | 설정 적용(사전 스캔 U003 없음) |
| cl20 | `cfb version` | `0.1.0`, exit 0 |
| cl21 | 깨진 `bridge.toml` + `doctor` | D02 FAIL 보고(exit 5), 즉사 아님 |
| cl22 | `selftest` (config 없음) | 통과 — config를 읽지 않는다 |

### 17.18 `test_doctor_selftest.py` — 12

| id | 케이스 | 기대 |
|---|---|---|
| ds01 | 정상 환경 | 전부 OK, exit 0 |
| ds02 | 원장 스키마 미래 | D06 FAIL, exit 5 |
| ds03 | `claude` 없음 | D12 WARN, exit 1 |
| ds04 | `--assumptions` | A1~A6 |
| ds05 | `selftest` | 전 케이스 통과 |
| ds06 | 체인 변조 후 selftest | 실패 케이스 1개, exit 6 |
| ds07 | selftest 임시 정리 | 디렉터리 없음 |
| ds08 | `--keep` | 경로 출력, 남음 |
| ds09 | doctor JSON 스키마 | `cfb-doctor/1` |
| ds10 | 네트워크 없이 | loopback 외 연결 0 |
| ds11 | 쓰기 연결 `recursive_triggers=OFF` | D17 FAIL |
| ds12 | guard 행 누락 | D16 WARN |

### 17.19 `test_portability.py` — 18

| id | 케이스 | 기대 |
|---|---|---|
| pp01 | 모듈 층위(§1.2) | 역방향 import 0 |
| pp02 | 서드파티 import | 화이트리스트만 |
| pp03 | `tomllib` import | 없음 |
| pp04 | 쓰기 파일 개행 | LF만 |
| pp05 | UTF-8 읽기 | 한글 왕복 |
| pp06 | 8.3 단축명 모의 | `root_id` 동일 |
| pp07 | 런처 2개 존재 | 파일 있음 |
| pp08 | POSIX 런처 실행 비트 | (POSIX만) |
| pp09 | `os.sep` 연결 | 없음 |
| pp10 | `shell=True` | 없음 |
| pp11 | `money.py`에 `float(` | 없음 |
| pp12 | `datetime.now` | `models.now_ms` 외 없음 |
| pp13 | Windows 분기 | `taskkill` 존재 |
| pp14 | 긴 경로 | `E110` |
| pp15 | 한글 제목·경로 | 정상 |
| pp16 | CRLF 설정 파일 | 정상 |
| pp17 | 소스에 `executescript` 없음 | 0건(D27) |
| pp18 | `money.py`·`collect.py`에 `float(` 없음 | 0건 |

### 17.20 `test_hardening.py` — 25

| id | 케이스 | 기대 |
|---|---|---|
| hd01 | stdout에 `sk-ant-…` | 캡처·증거에 없음 |
| hd02 | stderr에 토큰 | 같음 |
| hd03 | 환경 토큰 값이 출력에 | `[REDACTED:env]` |
| hd04 | stdout에 OSC 52 | `[OSC52]`, 원문 없음 |
| hd05 | 제목에 bidi/제로폭 | 제거 후 저장 |
| hd06 | `check.path` 탈출 | `E116` |
| hd07 | 수용 파일이 링크 | `fail`(읽지 않음) |
| hd08 | 두 프로세스 동시 fire | 1개만 `fired`, 다른 쪽 `G011` |
| hd09 | 승인 해시 재사용 | `G007` |
| hd10 | 승인 후 프롬프트 변경 | `G007` |
| hd11 | 원장 직접 UPDATE | `D012` |
| hd12 | 이벤트 해시 위조 | `D004` |
| hd13 | 마지막 이벤트 삭제(파일 복원) | `D004`(앵커 truncated) |
| hd14 | 10 MiB stdout | 메모리·시간 상한 내 |
| hd15 | 70 KiB HTTP | `X011` |
| hd16 | ReDoS 패턴 8종 | 전부 `E116` |
| hd17 | TOML 픽스(200회 변형) | 예외는 `CfbError`만 |
| hd18 | task JSON 픽스(200회 변형) | 같음 |
| hd19 | budgetctl 원장을 브리지 원장으로 | `D003` |
| hd20 | `task_id`에 개행·NUL | `E115`/`E113` |
| hd21 | 증거에 비밀값이 남으려는 경우 | `write_evidence`가 `E118` |
| hd22 | 같은 원장 동시 쓰기 8스레드 | 손실 0, 체인 정상(WAL·BEGIN IMMEDIATE가 직렬화 — §20.1-7) |
| hd23 | sqlite3 CLI(recursive_triggers 기본 OFF)로 `REPLACE attempts` | `D012` |
| hd24 | 체인 행 하나 재작성 후 재계산 | `D004`(first_bad_id) |
| hd25 | journal 같은 run 재진입 | `G014`(리스 보유/이미 완료) |

### 17.21 `test_journal.py` — 8

| id | 케이스 | 기대 |
|---|---|---|
| jt01 | `start` 없이 `step`(fake exit 5) | `W029`(required=false), 호출은 계속 |
| jt02 | `required=true` + `step` exit 5 | `G014`, 호출 없음 |
| jt03 | `step --json`의 `lease_token` | `intent`·`complete`에 그 값이 간다 |
| jt04 | `intent`에 idem_key를 토큰으로 | fake가 exit 13 → `G014` |
| jt05 | `--key`가 시도마다 다르다 | 같은 task 두 번째 시도도 exit 0 |
| jt06 | `complete --effect` 매핑 | collected=applied, blocked/failed(스폰 전)=none, unconfirmed=unknown |
| jt07 | `complete` 실패 | `W029`만, 상태 유지 |
| jt08 | J2 뒤 `insert_planned` 실패 | `complete(effect=none)` 뒤 `G011`/`G007` |

---

## 18. 구현 순서 (PR 7개, 순차)

각 PR은 **그 자체로 테스트가 통과**해야 한다. 앞 PR의 코드를 뒤에서 갈아엎지 않는다.

| PR | 범위 | 산출물 | 통과 기준 |
|---|---|---|---|
| PR1 | 골격 | `pyproject`·런처·`models`·`errors`·`text`·`money`·`tomlsubset` | `test_money`·`test_text`·`test_tomlsubset` 63개 |
| PR2 | 입력 | `paths`·`config`·`task`·`prompt` | `test_paths`·`test_config`·`test_task`·`test_prompt` 65개 |
| PR3 | 원장 | `_ddl`·`ledger` + `init` CLI | `test_ledger` 35개 + `cfb init` |
| PR4 | 게이트 | `budget`·`journal`·`gate`·`approve` CLI | `test_budget`·`test_gate` 45개 |
| PR5 | 실행 | `executor`(로컬·클라우드) | `test_executor_local`·`test_executor_cloud` 42개 |
| PR6 | 수집·보고 | `collect`·`reconcile`·`report`·`status` CLI | `test_collect`·`test_reconcile`·`test_report_status` 51개 |
| PR7 | 마감 | `doctor`·`selftest`·통합 CLI·문서 | `test_cli`·`test_doctor_selftest`·`test_portability`·`test_hardening`·`test_journal` 85개 + README |

PR7 끝에 총 **386** 케이스가 통과하고 CI(ubuntu+windows)가 초록이어야 한다.

---

## 19. 수용 기준 (Definition of Done)

1. `python -m unittest discover -s tests` → 386개 통과, 0 실패, 0 오류(플랫폼별 skip은 사유 출력).
2. `cfb selftest` → S01~S12 통과, exit 0.
3. `cfb doctor` → 이 저장소 환경에서 FAIL 0.
4. 실제 `claude` 없이도 모든 테스트·selftest가 돈다(네트워크 0).
5. 실제 로컬 1회 실행(문서화된 수동 절차): `init → plan → fire --task examples/task… → collect → report`가 `collected`로 끝나고 `evidence.json`이 스키마를 만족한다. **실패 뒤 같은 task를 재-fail하면 `BC-D005` 없이 예산 예약이 새로 생긴다**(D17 회귀).
6. 클라우드는 **가짜 서버 계약 테스트만**. 실호출은 하지 않는다(Pro·preview).
7. `evidence.json` 예시(부록 B.2)가 `examples/`에 있고, `tests`가 그 파일을 스키마로 검증한다.
8. README가 §1.7 목차를 그대로 갖고, §20.1 한계를 포함한다.
9. `repos/control-room`을 **한 번도 건드리지 않았다**: `git -C repos/control-room status --porcelain`이 비어 있음(수동 확인).
10. 루트 `README.md` 표에 한 행 추가, `.github/workflows/ci.yml`의 `TOOLS` 목록에 `"cc-fire-bridge"` 추가(부록 C).

---

## 20. 한계·후속

### 20.1 한계 (README에 그대로 적는다)

1. **클라우드 `/fire`는 research preview + 유료 플랜 전제**다. 계약은 가짜 서버로만 검증했고, 실제 스키마는 §0.7의 가정이다.
2. **세션 상태 조회는 미검증**이다. 클라우드 결과 수집은 사람이 내려받은 파일(`--from-file`)이 기본 경로다.
3. **로컬 실행은 구독 사용량을 소비**한다. `total_cost_usd`는 API 환산 추정치이고 실제 청구액이 아니다.
4. **승인은 규율이지 인증이 아니다**(§15.8-2).
5. **상한 경합 창(수 ms)이 남는다**(§7.6·§15.8-3).
6. **프롬프트 원문을 저장하지 않는다.** 재현은 `task.json`+해시로만.
7. **병렬 실행은 지원하지 않는다.** 같은 원장에 여러 프로세스가 써도 WAL·`BEGIN IMMEDIATE`·`busy_timeout`으로 **직렬화**되고 손실은 없지만(hd22), 여러 작업을 동시에 돌리는 것은 설계 전제가 아니다(`D005`/`G011`이 잦아진다). v1.0은 "동시 실행 1개"라 적고 hd22에서 8스레드를 요구해 모순이었다(A-M20).
8. **수용 기준은 선언된 5종만** 판정한다. "코드 품질" 같은 것은 `manual`이다.

### 20.2 후속 후보 (이번 범위 아님)

- `subagent` 병렬 실행(여러 작업을 워커 풀로) — 원장 잠금 모델 재설계 필요.
- `cron-guard` 연동: 예약 작업이 브리지를 부르고, "돌다 멈춤"을 cron-guard가 판정.
- `output-guard` 연동: headless `result` JSON을 output-guard 스키마로 검증.
- `compaction-gate` 연동: 긴 작업의 컨텍스트 손실 확인.
- `evidence.json` → `control-room` 어댑터(다른 에이전트 소관).

---

## 부록 A. `bridge.toml` 정본 예시 (= `examples/bridge.toml`)

```
# cc-fire-bridge 설정 예시. 이 파일을 작업 디렉터리에 bridge.toml로 복사한다.
# 비밀값은 쓰지 않는다 — 환경변수 이름만.

[bridge]
version = 1
default_mode = "local"
reconcile_after_min = 20
actor = ""

[repo]
path = "C:/work/repos/control-room"
allow_dirty = false

[ledger]
dir = ".cfb"
db = "ledger.db"

[executor.local]
command = "claude"
args = ["-p", "--output-format", "json"]
prompt_arg = false
timeout_sec = 900
model = ""

[executor.cloud]
base_url = "https://api.claude.ai"
routine_id = ""
token_env = "CFB_CLOUD_TOKEN"
research_preview = true
anthropic_beta = ""
timeout_sec = 60
allow_insecure_loopback = false
body_extra_json = ""

[limits]
per_task_per_hour = 30
per_account_per_hour = 100
window_sec = 3600

[budget]
enabled = true
budgetctl = "budgetctl"
db = "~/.budgetctl/ledger.db"
model = "free-local"
hard_cap_usd = "5.00"
default_max_cost_usd = "1.00"
ttl_sec = 300
settle_estimate = true

[journal]
enabled = false
command = "run-journal"
required = false
run_prefix = "cfb"

[redaction]
extra_patterns = []
max_capture_bytes = 1048576
```

## 부록 B. `task.json`·`evidence.json` 정본

### B.1 `examples/task.example.json`

§3.2의 예시와 같은 내용(파일로 저장). `repo_head`는 빈 문자열(실행 시 해석).

### B.2 `examples/evidence.example.json`

§3.3의 예시와 같은 내용. 값은 **가짜**(`attempt_id`, 해시)지만 스키마는 실제와 동일. `tests/test_collect.py::test_co10` 계열이 이 파일을 읽어 필드 집합을 검증한다.

## 부록 C. 저장소 통합 패치

### C.1 `.github/workflows/ci.yml`의 `TOOLS` 목록

`"duet-skill-sync",` 다음 줄에 `"cc-fire-bridge",`를 추가한다(현재 목록 17개 → 18개). **v1.1 정정**: v1.0이 가리킨 "주석의 17개 도구 문구"는 `ci.yml`에 없다. 그 숫자는 루트 `README.md`의 "17개 중 15개"·"17개 모두"·도구 표에 있으므로 그 세 곳을 "18개"로 고친다(A-L8).

### C.2 루트 `README.md` 표 행

```
| [`cc-fire-bridge/`](cc-fire-bridge/README.md) | control-room 작업을 Claude Code 실행기(로컬 headless·클라우드 /fire)에 연결하고, microUSD 증거·멱등키·승인 게이트를 SQLite `cfb-chain/1` 원장에 남기는 어댑터 | `python -m unittest discover -s tests` (386) |
```

### C.3 구현자 체크리스트 (한 장)

- [ ] `bin/` 2개, 실행 비트(POSIX), `.gitattributes`가 `* text=auto eol=lf`인지 확인
- [ ] `_ddl.CORE_STATEMENTS`가 §6.1과 **문자 단위**로 같은지(테스트가 문자열 비교). 테이블 8·뷰 3·인덱스 10
- [ ] 트리거 **20개**가 §6.4와 같은지
- [ ] `ERROR_TABLE` 키 집합이 §13의 **78개**(U 12 + E 24 + G 16 + D 13 + X 13)와 같은지, 경고가 **37개**인지
- [ ] `ALLOWED_TRANSITIONS`가 §2.2와 같은지
- [ ] 모든 `open()`에 `encoding="utf-8"`, `newline="\n"`
- [ ] `float(`가 `money.py`·`ledger.py`·`collect.py`에 없는지
- [ ] `executescript`가 없는지(D27), `immutability_guard` 트리거 8개가 있는지
- [ ] `tomllib`·`requests`·`yaml` import 없음
- [ ] selftest가 네트워크를 쓰지 않는지(loopback만)
- [ ] README의 종료 코드 표가 §12.3과 같은지

## 부록 D. 이웃 도구 연동 명령 (정확)

### D.1 budgetctl (v1.1 실측과 일치)

```
budgetctl --db <db> --json gate --job cfb:<task_id> --model <model> \
          --est-usd <est> --idem-key <budget_idem_key> --ttl <ttl>
budgetctl --db <db> --json settle <reservation_id> --actual-usd <usd>
budgetctl --db <db> --json void <reservation_id>
budgetctl --db <db> --json status
budgetctl --db <db> --json price list
```

- `--est-usd`·`--actual-usd`는 소수 9자리까지(브리지는 6자리). `--ttl`은 **1~86400초**.
- `settle`/`void`는 `--json`에서 `{id,state,actual_nano,idempotent,reconciled,warnings}` 또는 `{error:{code,message}}`를 준다. `error`가 있으면 **exit 4**다(가짜로 성공 처리하지 않는다).
- `gate` 거절은 **exit 3** + `allowed:false`; 사용법·단가 오류는 **exit 1**이다(§5.10 매핑).

### D.2 run-journal (v1.1 실측과 일치 — 4단계)

```
run-journal [--db <db>] start    --run <run> --steps fire
run-journal [--db <db>] --json step --run <run> --step fire --key <journal_step_key> --ttl <lease_ttl>
run-journal [--db <db>] intent   --run <run> --step fire --token <lease_token> --external-key <idem_key>
run-journal [--db <db>] complete --run <run> --step fire --token <lease_token> --effect applied|none|unknown --ref <attempt_id>
```

- `--key`는 **시도별** 키다(§5.9). `--key-input <task.json>`은 쓰지 않는다(전역 키 충돌 → exit 14).
- `--token`은 `step --json`의 `lease_token`(또는 `--token-out FILE`)이다. idem_key를 넣으면 exit 13.
- `start`는 멱등(두 번째는 `RESUME`, exit 0)이다. `start` 없이 `step`은 exit 5다.
- `--ttl`(리스)은 `min(86400, timeout+120)`으로 준다. 기본 120초는 긴 실행에서 만료된다(A-M21).

### D.3 확인 절차 (수동, 1회 — v1.1 실측 절차)

1. `budgetctl --db /tmp/l.db init` → `budgetctl --db /tmp/l.db --json price list`에 `free-local` 확인.
2. `budgetctl gate … --idem-key K1` → 예약 ID → `settle … --actual-usd 0.4123` → `gate`를 **같은 K1로 다시** 부르면 `BC-D005`(exit 3)임을 확인한다(D17의 이유).
3. `run-journal init` → `start --run cfb:T:1 --steps fire` → `--json step --key K`에서 `lease_token` 확인 → `intent --token <토큰>` → `complete --token <토큰> --effect applied` → 같은 run에서 `step` 재호출이 **10**임을 확인한다.
4. `cfb init` → `cfb doctor` FAIL 0(D17 포함).
5. 가짜 `claude`로 `cfb fire --task …` → `collected` + `evidence.json`, `attempts.pre_hashes_json` 채워짐.
6. `budgetctl status`에서 예약이 `settled`인지 확인.

## 부록 E. 열린 질문 → 확정 답

| # | 질문 | 답 |
|---|---|---|
| E1 | `plan`이 원장에 행을 남겨야 하나? | 아니다. dry-run은 부작용 0. `planned`는 fire가 쓴다(D1) |
| E2 | 승인 해시를 누가 만드나? | `cfb approve`를 실행한 사람. 브리지는 만들지 않는다(D2) |
| E3 | `unconfirmed`를 자동으로 닫나? | 아니다. 사람의 `resolve` 또는 늦은 `collect`만(D7) |
| E4 | 비용 0과 비용 모름을 구분하나? | 구분한다: `cost_source` = `none` vs `unknown` |
| E5 | 클라우드 결과를 어떻게 가져오나? | 기본 `--from-file`, `--fetch`는 실험(D6) |
| E6 | 선언 안 된 금지 태그 어휘는? | 경고만(`W002`), 거절 아님(§7.3) |
| E7 | 상태 6개에 `void`/`cancel`이 없는데 취소는? | `blocked`(호출 전) / `failed`(실행됨) / `unconfirmed`(모름). 별도 취소 상태를 만들지 않는다 |
| E8 | 재실행은 어떻게? | `failed`/`blocked`는 같은 키로 자동 허용, `collected`는 `--again --reason`, `unconfirmed`는 불가 |
| E9 | 3.10에서 TOML은? | 자체 부분집합 파서(§4) |
| E10 | 왜 `microUSD`인가? | 브리프 지정 + `budgetctl`(nano)와 정수 원칙 공유. 1e6은 headless 비용 표시 정밀도에 충분 |
| E11 | 승인은 모드별로 따로 받아야 하나? | 그렇다. 프롬프트에 `모드:` 줄이 있어 digest가 달라진다(D19). `cfb approve --mode`로 그 모드의 승인을 만든다 |
| E12 | 실패한 작업을 다시 돌리면 예산이 두 번 잡히나? | 그렇다(시도별 예약). 대신 첫 예약은 `void`/`settle`로 이미 닫혀 있다. 이게 budgetctl의 멱등키 규칙과 맞는 유일한 방법이다(D17) |
| E13 | run-journal이 켜져 있으면 왜 4단계인가? | `start`가 run을 만들고, `step`이 리스 토큰을 발급하며, `intent`/`complete`는 그 토큰만 받는다(D20·§7.7) |
| E14 | 클라우드에서 `file_changed`가 안 되는 이유는? | 로컬 실행 캡처(`meta.json`)가 없기 때문이다. v1.1은 `pre_hashes`를 원장에 둔다(D21) |
| E15 | `INSERT OR REPLACE`는 DB에서 어떻게 막나? | `immutability_guard` 표 + INSERT 트리거 3쌍. `recursive_triggers` 설정과 무관하다(D16) |
| E16 | `latest.json`을 원장만으로 만들 수 있나? | 아니다. 불변 증거 사본 + 원장 오버레이다(D24). 증거가 없으면 `W033` |
| E17 | 종료 코드 2가 cron-guard에서 실패로 보이면? | 감싸는 한 줄에서 `2 → 3`으로 바꾼다(§1.8.1). 브리지 코드는 바꾸지 않는다 |

## 부록 F. 적대적 감사 기록 (v1.0 → v1.1)

### F.1 검증 방법 (재현 명령)

v1.0을 **읽기만으로 판정하지 않았다.** 아래 다섯 가지를 실제로 돌렸고, 스크립트는 저장소 밖 `audit-cfb/`(커밋 대상 아님)에 남겼다.

| # | 무엇 | 방법 | 결과 |
|---|---|---|---|
| 1 | **DDL 실실행** | `### 6.1`·`### 6.4`의 코드펜스를 그대로 추출 → `sqlite3 3.46.1` `executescript`(+`foreign_keys=ON`, `recursive_triggers=ON/OFF`), 2회 실행 | v1.0: 문법 오류 0 · 테이블 7 · 뷰 3 · 인덱스 10 · 트리거 12 · 멱등 2회 OK. v1.1: 테이블 8 · 뷰 3 · 인덱스 10 · 트리거 **20** |
| 2 | **트리거·CHECK 행동** | 15개 전이(각각 새 DB), 5표 UPDATE/DELETE, `INSERT OR REPLACE`(PRAGMA ON/OFF), 승인 1회용, 시간 역행, `tasks` 덮어쓰기, `finished_ms` 누락 | **§F.2~F.5의 실측 근거**. 대표: REPLACE가 **OFF에서 성공**, `fired→collected`가 `finished_ms` 없으면 **CHECK 실패**, `tasks` UPDATE **성공** |
| 3 | **budgetctl 실호출** | `init` → `gate` → 같은 멱등키 재-gate → `settle` → 같은 키 재-gate → `void`×2 → `settle`(void) → `--ttl 86520` → 미등록 모델 → `kill` → `fail`×3(쿨다운) → `limit` | `BC-D005`(재사용 거절), `BC-U005`(TTL), `BC-E201`(단가), `BC-D002`/`BC-D003`, `void` 2회 idempotent, `settle` 0 허용 — **§0.10에 전부 기록** |
| 4 | **run-journal 실호출** | `start` 유무, `step`(토큰/idem), `intent`, `complete`, 같은 키/다른 키, 다른 run 같은 키 | `start` 없으면 **5**, 토큰에 idem_key면 **13**, 다른 run 같은 키는 **14**(전역 중복 제거) — **§0.10** |
| 5 | **리다크션·정규식·수치** | `SECRET_PATTERNS` 11케이스, `ESC_RE` 100k 입력 스트레스, 테스트 합계·오류 코드 참조 전수 대조 | `access_token=…`·`MY_SECRET_TOKEN=…` **미탐**, `ESC_RE` 선형(0.8ms/100k), 정의 104 = 오류 73 + 경고 31, 참조 누락 0, §13.4·§13.5의 exit 열 **3셀 누락** |

### F.2 CRITICAL (4) — 그대로 구현하면 핵심 경로가 동작하지 않는다

| id | 결함 | 근거 | 조치 |
|---|---|---|---|
| **A-C1** | **종결 전이가 원리적으로 불가능.** `attempts` CHECK는 종결 상태에 `finished_ms NOT NULL`을 요구하는데 `transition()` 시그니처에 `finished_ms`가 없다 → `collect`가 매번 CHECK 실패 | F.1-2: `fired→collected`를 `status`만 UPDATE하면 `CHECK constraint failed` | D15, §2.2 `finished_ms` 규약, §5.15 시그니처, `lg35` |
| **A-C2** | **금지 태그 작업의 승인이 항상 무효.** 프롬프트 템플릿에 `모드: {mode}` 줄이 있는데 `approve`는 mode를 모르고 digest에도 mode가 없다 → approve(mode="")와 fire(mode="local")의 `prompt_sha256`이 다르다 → `G007` | §5.8 템플릿 ↔ §7.2 digest ↔ §5.9 `make_approval` | D19, §7.2(`--mode`·digest v2), `gt23`·`gt24` |
| **A-C3** | **실패 후 재시도가 예산 게이트에서 막힌다.** budgetctl은 정산된 멱등키 재사용을 `BC-D005`로 거절한다. cfb는 `failed` 뒤 **같은 idem_key**로 재시도하도록 설계했다 | F.1-3: `gate → settle → gate(같은 키)` = exit 3 `BC-D005` | D17, §7.4 salt, §5.10 시그니처, `bd15`·F.1-3 |
| **A-C4** | **run-journal 연동이 첫 호출부터 죽는다.** `start` 없이 `step`(exit 5), `--token`에 리스 토큰 대신 idem_key(exit 13). `required=true`면 모든 fire가 `G014`, `false`면 일지가 한 줄도 안 남는다 | F.1-4 | D20, §7.7(4단계·`lease_token`·`--key`), `jt01`~`jt05` |

### F.3 HIGH (10)

| id | 결함 | 근거 | 조치 |
|---|---|---|---|
| **A-H1** | **append-only가 연결 PRAGMA에 의존.** `recursive_triggers`는 연결 지역 설정이라 sqlite3 CLI 기본값(OFF)에서 `INSERT OR REPLACE attempts`가 성공해 행이 통째로 바뀐다 | F.1-2: OFF에서 mode/status가 `cloud/collected`로 교체 | D16, §6.4 `immutability_guard`+트리거 8, `lg30`·`hd23` |
| **A-H2** | **budgetctl exit 1을 `G001`로 뭉갬** + **TTL 클램프 없음**. `timeout_sec+120`이 86400을 넘으면 `BC-U005`로 fire가 막히고, 단가 미등록도 "게이트 사용 불가"로 보인다 | F.1-3: `--ttl 86520` → exit 1 `BC-U005`; 미등록 모델 → exit 1 `BC-E201` | D18, §5.10 매핑표, §7.4 ttl, `bd16`·`bd17` |
| **A-H3** | **클라우드에서 `file_changed`가 항상 `unverified`.** `pre_hashes`를 로컬 `meta.json`에만 저장한다 | §9.1 ↔ §3.4(클라우드는 캡처 없음) | D21, `attempts.pre_hashes_json`, §9.1, `co21` |
| **A-H4** | **§13.4·§13.5의 exit 열이 비어 있다**(헤더 4열, 행 3열) → 모든 D·X 코드의 종료 코드가 미정의. 게다가 `X002`를 `blocked`(exit 2)에 쓰라고 적어 X의 exit와 모순 | F.1-5 표 파싱 | D22, §13.4·§13.5 exit 채움, §2.5 `G015`, `cl21` |
| **A-H5** | **`latest.json`을 원장에서 계산할 수 없다.** `attempts`에 캡처 해시·바이트·발췌·리다크션 통계가 없다 | §3.4 ↔ §5.15 컬럼 목록 | D24, §3.4 정의(증거 사본+오버레이), `rp11` |
| **A-H6** | **깨진 설정에서 진단 도구가 죽는다.** `main()` 5단계 actor가 아직 없는 config를 참조하고, 6단계 config 실패가 `doctor`·`selftest`까지 exit 3으로 끊는다 | §12.6 순서 ↔ §14.1 | D25, §12.6 재작성, `cl21`·`cl22` |
| **A-H7** | **리다크션이 `access_token=…`·`MY_SECRET_TOKEN=…`을 놓친다.** `generic_kv`의 `\b`가 밑줄 앞에서 서지 않는다. `session_url`에 쿼리를 그대로 저장해 토큰 유출 경로도 있다 | F.1-5 실측 2건 | D26, §5.3 패턴·`sanitize_url`, §5.11, `tx21`·`tx23`·`ec21` |
| **A-H8** | `assert_redacted` 실패를 **`E118`(exit 3, 입력 오류)**로 적었다. 이 검사는 돈을 쓴 뒤 기록 직전에 나므로 사용법 오류가 아니다 | §5.3 ↔ §13.2 | `CFB-X013`(exit 6), §5.3, §13.5 |
| **A-H9** | **`--config`가 명령 앞에 오면 `U003`.** `main()` 1단계의 "첫 비옵션 토켄"이 옵션 값을 명령으로 오인한다 | §12.6 1단계 | 사전 스캔 제거, argparse `error()` → `U003`, `cl19` |
| **A-H10** | **`tasks`(작업 스냅샷)에 보호가 전혀 없다.** UPDATE로 `acceptance_json`을 바꿔도 `task_fp`가 그대로라 collect 판정이 조용히 바뀐다. \"과거 시도의 스냅샷은 그대로\"라는 §6.2 주장이 거짓 | F.1-2: `update tasks set acceptance_json='["evil"]'` **성공** | D16, `tasks_no_update/no_delete/no_overwrite`, §6.4, `lg31`·`lg32` |

### F.4 MEDIUM (21)

| id | 결함 | 근거 | 조치 |
|---|---|---|---|
| **A-M1** | `budget.default_max_cost_usd`가 어디에서도 읽히지 않는다(설정했는데 적용된다고 믿게 된다) | §3.1 ↔ 본문 grep | 키 삭제(§3.1·부록 A·`BudgetCfg`), `cf17` |
| **A-M2** | TOML `[a.b]` 뒤 `[a]` 허용과 "같은 경로 재선언 E102"가 충돌. 따옴표 키 안의 `.` 처리도 미정의 | §4.3 5단계 ↔ §4.4 | 암묵 부모 규칙+`explicit` 플래그, 따옴표 밖 `.`만 구분자, `tm26` |
| **A-M3** | TOML 정수가 `1_`·`1__2`·`007`을 허용 | §4.1 EBNF | 문법 좁힘('_'는 숫자 사이, 앞 0 금지), `tm25` |
| **A-M4** | 기본 문자열의 raw 제어문자·`\U00110000` 이상이 미정의 | §4.1 | 둘 다 `E102`, `tm27` |
| **A-M5** | `is_reparse_point`가 POSIX에서 `AttributeError`(속성 없음), `os.path.islink`는 Windows 정션을 못 잡는다 | §5.4 시그니처 | `getattr(st,"st_file_attributes",0)`, `stat.S_ISLNK`+`st_reparse_tag`, `pa17`·`pa18` |
| **A-M6** | 금액 정확성 규칙 모순: "소수 12자리까지"인데 `0.0000001`은 `E120`. 설정 금액과 보고 금액의 반올림 정책도 미구분 | §5.5 ↔ `mn05`/§9.4 | 설정=정확(micro 비정수 `E120`), 보고=반올림+`W018`, `mn13` |
| **A-M7** | 의존 그래프에 `reconcile → collect`가 없어 §5.13의 `write_evidence` 호출이 `pp01`에서 실패 | §1.2 ↔ §5.13 | 그래프 수정+유일 상향 import 명시 |
| **A-M8** | `prompt_arg=true`의 8 KiB 상한을 언제 검사하는지 없음(게이트 통과 후 스폰 직전 실패) | §5.11 ↔ §5.7 | G1에서 검사, `gt26` |
| **A-M9** | ReDoS 휴리스틱이 교대 중첩(`(a\|a)+`)을 못 잡는다 | §15.5 | 시간 예산(파일 2초·전체 30초)+`W032`, `co24` |
| **A-M10** | `prompt_arg=true`인데 stdin을 `PIPE`로 열어 두면 실행기가 입력을 기다린다 | §5.11 | `DEVNULL`, `el19` |
| **A-M11** | `--from-file` evidence의 `attempt_id`/`task_id`를 검사하지 않아 다른 시도의 증거를 붙일 수 있다 | §9.1 | identity 검사 → `E118`, `co22` |
| **A-M12** | `--again`+`--reason` 규칙이 `U002`와 `U009`로 두 번 적혀 서로 다르다 | §7.8 ↔ §12.5 ↔ `cl05` | D28, `U002`(함께 못 씀)·`U009`(사유 없음) |
| **A-M13** | `reconcile` 임계가 `after_min*60_000/2`(float) | §5.13 | 정수 `//2`, `rc15` |
| **A-M14** | 이벤트 payload 리다크션이 "호출자가 이미 했다"에 의존 | §6.5 | `add_event`가 직접 리다크션+`X013` |
| **A-M15** | `identity()`가 "필수 표 6개"인데 실제 표는 7개(+guard 8개) | §6.3 | 8개로 정정, `ds12` |
| **A-M16** | CHECK·시간 역행 실패를 전부 `D008`(원장 손상)로 매핑 → 도구 버그를 데이터 손상으로 오진 | §6.4 매핑 | `D013` 신설, `lg35` |
| **A-M17** | `init`이 DDL을 `executescript`로 실행한다고 읽힌다(암묵 COMMIT → 반쪽 스키마) | §6.6 4단계 | `BEGIN IMMEDIATE` 안 문장별 실행(D27), `pp17` |
| **A-M18** | §7.1은 `plan`이 예산을 "부르지 않는다", §7.4는 "예비 점검을 부른다" | 두 절 | G10 열 정정+`W035`·`W036` |
| **A-M19** | 승인 해시 형식 오류가 `plan`은 `E109`, `fire`는 `G007`로 갈린다 | §7.8 1행 | 둘 다 `G007` |
| **A-M20** | "동시 실행 1개" 전제와 `hd22`(8스레드)가 모순 | §20.1-7 ↔ §17.20 | 병렬 **작업** 미지원·쓰기는 직렬화로 정리 |
| **A-M21** | journal 리스가 `step` 기본 120초라 `timeout_sec`가 긴 실행의 `complete`가 exit 13으로 실패한다 | 실호출: `step` 출력 `lease 120s` | `step --ttl min(86400, timeout+120)`, §7.7 |

### F.5 LOW (12)

| id | 결함 | 조치 |
|---|---|---|
| **A-L1** | 경고 `W006`·`W008`·`W010`이 정의만 되고 방출 지점이 없다 | 방출 지점 명시(승인 만료 임박·manual 항목·프롬프트 절단) |
| **A-L2** | §1.7 README 목차가 "명령 9개"인데 실제 11개 | "11개"로 |
| **A-L3** | §0.6 표가 CLI를 10개로 세는데 §12.2는 11개 | 문구 정정 |
| **A-L4** | `v_live_attempts`가 `collected`를 포함(이름과 불일치) | 주석으로 `collected` 포함 명시 |
| **A-L5** | 경고 표가 `W001`로 적고 본문은 `CFB-W001` | 표를 `CFB-W###`로 통일 |
| **A-L6** | `EVENT_TYPES`의 `plan`·`repair`가 미방출 | 예약 타입 명시 |
| **A-L7** | brief의 "`--out` 링크 정책"에 해당하는 옵션이 없다 | §16.1에 "없음+경로 봉인이 대체" 명시 |
| **A-L8** | 부록 C.1이 `ci.yml`의 "17개 도구 주석"을 가리키는데 그 주석은 README에 있다 | README 세 곳으로 정정 |
| **A-L9** | `safety.env_secret_matches`가 "지워진 개수"라는 이름과 의미가 어긋난다 | 필드 설명 유지(계약 고정) + 주석 |
| **A-L10** | `budget_est_micros`(원장) vs `est_micros`(증거) 명칭 차이 | 매핑 표에 명시 |
| **A-L11** | `MAX_LOG_BYTES`(4 MiB)와 캡처 상한(1 MiB)이 다르다 | "캡처 ≤1 MiB, 파서 ≤4 MiB"로 명시 |
| **A-L12** | `models.Status` 등 Enum 정의가 `;` 한 줄이라 복사 오류가 나기 쉽다 | 구현 시 표준 3줄 Enum |

### F.6 v1.1 자체 검증 결과

| 항목 | 결과 |
|---|---|
| DDL 실행 | 테이블 **8** · 뷰 **3** · 명시 인덱스 **10** · 트리거 **20** · 2회 실행 멱등 OK (SQLite 3.46.1, `foreign_keys=ON`, `recursive_triggers=ON/OFF` 둘 다) |
| REPLACE 차단 | `recursive_triggers=OFF`에서도 `attempts`·`approvals` REPLACE가 `D012`이고 **원래 행이 보존**됨 |
| 스냅샷 불변 | `tasks` 같은 `task_fp`·다른 내용 → `D012`; 같은 내용 `ON CONFLICT DO NOTHING` → 통과 |
| 전이표 | 15개 전이 중 허용 8 / 금지 7, §2.2 표와 일치. `finished_ms` 누락은 `D013` |
| 오류 코드 | 정의 **115**(오류 78 = U12+E24+G16+D13+X13, 경고 37), 참조 누락 **0** |
| 테스트 합계 | 13+23+18+27+18+19+10+26+19+35+20+22+25+15+11+22+12+18+25+8 = **386** (= §18 PR 합 63+65+35+45+42+51+85) |
| §13.4·§13.5 | 모든 행 4셀(exit 채움) |
| 이웃 계약 | §0.10의 10행이 실호출과 일치(budgetctl 5종 exit, run-journal 4단계 exit) |

---

## 부록 G. 구현 감독 결과 (v1.2 — 2026-12-12)

v1.1 계약 문면과 `cc-fire-bridge/` 구현물을 적대적으로 대조한 결과다. 각 항목은 **재현 → 조치 → 회귀 테스트**로 닫았다. 테스트는 `tests/test_hardening.py::hd26~hd36`, `tests/test_real_integration.py::ri01~ri03`, `tests/test_doctor_selftest.py::ds06`이며 총 **400**.

### G.1 수정한 결함 (9)

| # | 등급 | 결함 | 재현 | 조치 |
|---|---|---|---|---|
| G-1 | HIGH | 클라우드 응답의 `session_id`가 리다크션 없이 원장(`attempts.session_id`)에 저장된다. 값에 `sk-ant-…`가 있으면 그대로 남고, 이후 `collect`/`reconcile`의 `assert_redacted`가 `X013`으로 막혀 시도가 `fired`에 갇힌다 | 가짜 서버가 `{"session_id":"sk-ant-…"}`를 202로 돌려주고 `fire --mode cloud` 후 DB를 grep | `executor.fire_cloud`에서 `sanitize_controls`+`redact`+`redact_env`, `ledger.transition`에 `_safe_ident` 2차 방어 (hd26) |
| G-2 | HIGH | 로컬 실행기 스폰 실패(`CFB-X002`, 예: `command` 경로 오타)가 `transition(..., now=)` 누락으로 **내부 오류 X001 exit 6**이 된다. 예약은 void 되지만 시도는 `planned`로 남아 이후 `G011`에 걸린다 | `[executor.local].command`를 없는 경로로 두고 `fire` | `cmd_fire` 스폰 실패 전이에 `now=` 추가 → exit 1 `failed` + `X002` 증거 (ri03, hd35) |
| G-3 | HIGH | `redaction.extra_patterns`에 백트래킹 폭발 정규식(`(a+)+$`, `(a|aa)+$` 등)을 넣으면 실행기 출력에 적용되는 순간 **무한정 멈춘다**(측정: 25초+ 타임아웃, 종료 없음). grep은 `E116`·시간 예산이 있지만 리다크션 패턴에는 둘 다 없었다 | `extra_patterns=["(a+)+$"]`, 출력 `aaaa…!` | 정규식 안전검사를 `text.regex_is_safe`로 단일화(`task`는 재사용), `compile_patterns`가 `E109`로 거절. 교대 중첩은 리다크션 패턴에만 `strict_alternation=True` 적용 (hd30) |
| G-4 | MEDIUM | `--task`가 링크/정션을 따라 읽는다(§16.1은 `resolve_input` 경유를 명시). 심볼릭 링크로 갈아끼운 계약 파일을 그대로 파싱했다 | `ln -s outside.json link.json; cfb plan --task link.json` → exit 0 | `paths.check_input_file`(조상 포함 링크 거절) → CLI 3개 경로(`plan`·`fire`·`approve`)가 경유, `E119` exit 3 (hd27) |
| G-5 | MEDIUM | `ledger.db`가 링크면 그 너머 파일을 초기화하고, 디렉터리면 `X001`(내부 오류 exit 6)로 샌다. `paths.check_db_path`가 정의만 되고 호출되지 않았다(§15.4 위반) | `ln -s victim.db ledger.db; cfb init` → victim 122,880 B로 커짐 | `Config.ledger_db()`가 `check_db_path` 경유 → 링크 `E119` exit 3, 디렉터리 `E104` exit 3 (hd28) |
| G-6 | MEDIUM | 출력 봉인 누락: `evidence/<task>`·`attempts/<att>`가 링크로 바뀌면 `os.replace`가 그 너머에 증거·캡처를 쓴다 | evidence/<task>를 다른 디렉터리 링크로 바꾸고 `fire` → 링크 너머에 파일 생성 | `write_evidence`/`write_latest`/`cmd_fire` 캡처 준비가 `check_out_path` 경유 (hd29) |
| G-7 | MEDIUM | 원장 `actor` 열에 `--actor`/`--reason`의 제어문자(ESC·OSC 52·bidi)와 붙여넣은 비밀값이 날것으로 저장된다(§15.2 "기록 직전 sanitize" 위반) | `--actor $'evil\x1b]52;c;…\x07'`, `approve --reason "… Bearer abc…"` 후 DB grep | CLI에서 actor·reason 정규화 + `redact`, `ledger._safe_ident`(승인 reason·actor·이벤트 actor·session 식별자) 2차 방어 (hd31) |
| G-8 | MEDIUM | `--again`이 §8.2의 `override` 이벤트(`prior_attempt_id·reason·salt`)를 남기지 않아 강제 재실행의 감사 근거가 없다. 또 `collected` 재수집이 원장 acceptance를 고쳐도 `latest.json`이 옛 뷰로 남고, `--wait` 성공 경로에서 게이트 경고(W001·W006·W012·W013·W024)가 봉투·증거에서 사라진다 | `fire → fire --again --reason` 후 `audit_events`에 override 0건; 재수집 후 `latest.json`의 `generated_at` 불변; `--again` 봉투에 `W013` 없음 | `GateResult.override` + `cmd_fire`가 `override` 이벤트 기록, `write_evidence`가 기존 시도 파일을 보존하면서 `latest.json`만 갱신, `on_spawn` 경고 전달 + `collect`가 `attempt.warnings`에서 시작 (hd33, hd34) |
| G-9 | LOW | 모순되는 플래그가 조용히 무시된다: `fire --wait --no-wait`(wait가 이김), `reconcile --resolve … --dry-run`(**dry-run인데 원장에 쓴다**) | 두 조합을 실행하면 rc 0, 전자가 이김/후자는 해석 수행 | `U002`로 거절(상태·원장 변화 0) (hd36) |

### G.2 하드닝 (계약 밖 1건)

- **G-10**: `immutability_guard` 행을 `DELETE`한 뒤 `INSERT OR REPLACE`하면 REPLACE 차단이 무너진다(측정: guard 삭제 후 REPLACE 성공). `immutability_guard`에 `no_update`/`no_delete` 트리거를 추가해 **트리거 20→22**. 트리거 DROP은 栄전히 가능하다(§15.8-1 그대로).

### G.3 계약대로임을 실측한 항목

| 영역 | 실측 |
|---|---|
| 실제 도구 연동 | 실 `budgetctl`(gate→settle / gate→deny→G002 / 스폰 실패→void)와 실 `run-journal`(start→step→intent→complete, run `COMPLETED`·`done=1`)가 한 번에 맞물림 — `tests/test_real_integration.py` |
| 리다크션 | `sk-ant-*`·`Bearer`·`access_token=`(URL 쿼리)·`CFB_SECRET_*`·`token_env` 값이 evidence/latest/stdout.log/stderr.log/meta/원장/봉투/REPORT 어디에도 없음. OSC 52→`[OSC52]`, CSI→`[ESC]`, bidi·C0 제거, `safety` 카운터 일치 |
| 경로 봉인 | `acceptance_criteria`의 `../`·절대·역슬래시·`.`·빈 세그먼트 `E116`; 저장소 안 링크 `file_exists` fail; `--from-file` `../`·절대 `E123`, 링크 `E119`; `--config`는 계약상 봉인 대상 아님(§12.1) |
| 원장 | `INSERT OR REPLACE`(recursive_triggers OFF) `D012`·원행 보존; `audit_events` DELETE/UPDATE 차단; 승인 재사용·타 모드·타 태그·행 변조 모두 `G007`; `calls` REPLACE는 §15.7의 알려진 구멍(D15가 사후 검출) |
| TOML | 중첩 배열·다중행 문자열·이스케이프·제어문자·NUL·앞 0·64비트 초과·중복 키/표 모두 `E102`, 6만 자 입력도 0.0x초. 원시 랜덤 3,000건 + headless 2,000건 + task 2,000건 퍼즈에서 예상 밖 예외 0 |
| 계약 | 11개 명령 `--json` 각 1개 봉투(`cfb-cli/1`), 오류 exit 3/5, `--version` 사람 출력, `CFB_JSON=1`, 사람 모드 오류는 stderr. exit 130(SIGINT)·exit 4(D005 잠금) 실측 |

### G.4 의도적으로 고치지 않은 것 (근거)

1. **`--task`의 루트 포함(containment)**: §16.1은 `resolve_input` 경유를 말하지만 `--task`의 기준 루트가 정의돼 있지 않다. cwd로 묶으면 절대 경로 호출(control-room이 자기 디렉터리의 `task.json`을 넘기는 정상 경로, 기존 386 테스트 전부)이 `E123`이 된다. 그래서 **링크 거절만** 적용했다(§16.1의 괄호 목적). 포함 검사가 필요하면 `--task-root` 같은 명시 옵션을 계약에 추가해야 한다.
2. **시간당 상한 경합**: `per_account_per_hour=1`에서 6개 동시 fire 중 3개가 통과(초과 2건). §7.6이 "초과분 1~2회는 감수"로 문서화한 범위이며, 창을 완전히 닫으려면 §7.6의 "호출 전 예약 행"(크래시 시 유령 호출)을 택해야 한다. 설계 결정을 바꾸지 않았다.
3. **DB busy 총 시간**: §15.5는 "4회 재시도(총 ~0.6s)"라 적지만, §6.3의 `busy_timeout=timeout_ms(5000)` 때문에 실제 실패까지 **약 20.7초**가 걸린다(측정). 두 문면이 서로 어긋난다. 동시 쓰기 완충(5초)을 줄이면 정상 경합이 `D005`로 실패할 수 있어 코드는 그대로 두고 이 사실만 남긴다. 계약을 정할 때 `busy_timeout`과 "총 0.6s" 중 하나를 정해야 한다.
4. **`calls`·`acceptance_results`·`audit_events`의 REPLACE**: §15.7의 알려진 구멍 그대로(체인·증거 해시·D15가 사후 검출).
5. **`--version --json`**: `--version`은 §12.1대로 사람 출력 고정(서브커맨드 `version --json`만 봉투).
6. **`grep` 패턴의 교대 중첩**: `strict_alternation`은 리다크션 패턴에만 적용한다(grep은 시간 예산·`W032`가 막고, `(foo|bar)+` 같은 정상 패턴을 거절하지 않기 위해).
