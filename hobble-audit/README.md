# hobble-audit

하네스에 쌓인 구조는 모델이 좋아질수록 **비용만 남는다**. `hobble-audit`은 하네스
표면(`CLAUDE.md`·규칙·스킬·에이전트 정의·훅 설정·도구 설명)에서 정적 후보 8종을
고정밀로 뽑고, 실행 트레이스에서 실측 증거를 계산하며, 사람이 내린 결정을 SQLite WAL
원장에 남기고, **eval before/after 없이는 어떤 제거도 통과시키지 않는 게이트**로
관리한다. 표준 라이브러리만 쓰고(Python 3.10+), 외부 패키지는 0개다.

이 도구가 막는 세 가지:

- **비용만 남은 규칙**: “다시 확인”, “모든 호출마다 리뷰”, “항상 이 순서로” 같은 구조를 후보로 드러낸다.
- **측정 없는 삭제**: `remove`는 서로 다른 두 eval(개선/동등) 없이는 CLI·DDL·게이트 5중으로 거부된다.
- **조용한 미탐을 목록으로 오인**: 스캔이 건너뛴 것은 계상해 게이트(`HOB-G012`)로 알린다.

## 설치 없이 실행

```bash
cd hobble-audit
python -m hobble_audit selftest            # S01~S10 자기 검증(임시 디렉터리)
python -m hobble_audit --db .hobble/ledger.db init --root .
python -m hobble_audit --db .hobble/ledger.db scan --root /path/to/project
python -m hobble_audit --db .hobble/ledger.db report --root /path/to/project --format md --out report.md
python -m hobble_audit --db .hobble/ledger.db gate --root /path/to/project   # 0/10/20
```

`PYTHONPATH=.`이 필요하면 저장소 루트에서 실행하거나 `bin/hobble-audit` 런처를 쓴다.

## 8개 규칙: 무엇을 찾고, 무엇을 **찾지 않는지**

| 규칙 | 찾는 것 | 찾지 않는 것(가드) |
|---|---|---|
| `verify-ritual` | 이미 확인한 일을 다시 확인하라는 지시 | 완료 기준 검사·테스트 실행·실패 후 재시도·사전 확인·`verify_command` |
| `per-call-reviewer` | 모든 도구 호출·중간 단계마다 리뷰어를 부르는 배선 | 완료 시점 1회 리뷰·경계(쓰기/삭제) 훅·권한 차단·자동 테스트 |
| `fixed-process` | 순서를 미리 정한 3단계 이상 절차 | 배포·마이그레이션·롤백 순서, 안전 순서, 체크리스트, “순서 무관” |
| `forced-delegation` | “반드시/항상 서브에이전트에 위임” | 권장/가능, 위임 금지, 에이전트 정의 문서, 승인 경계, 전문가 제공 |
| `budget-signal` | 모델에게 보이는 작은 토큰 예산(≤8,000)·시계 없는 타임아웃 | 하드 리밋·백스톱, 큰 예산, API 요청 파라미터(스크립트 미스캔), 지출 상한, 시계 존재 |
| `reasoning-scaffold` | 사고 과정을 특정 형식으로 강제 | 사용자 산출물·감사 로그·디버깅, 금지문, 네이티브 사고 설정, 형식 예시 |
| `booster` | 보정되지 않은 강조(`IMPORTANT`/“반드시”/`!!!`) | 파괴적 행동 금지, 시크릿·권한 경계, 출력 형식 계약, 부정문 |
| `narrow-overlap` | 경계를 강제하지 않는 유사 도구 쌍 | 경계 도구(읽기 전용/금지), 입출력이 실제로 다른 도구, deprecated |

전역 가드 6개(`ha-guard-*`)가 모든 텍스트 규칙에 추가로 적용된다: 부정문, 금지 목록
항목, 안티패턴 예시 도입, 펜스 블록, 인라인 코드 인용, 인용 블록.

## 원장·결정 흐름

```
init ─► scan ─► decide ─┬─ keep    (경계 문장이면 유지)
                        ├─ measure (증거를 더 모은다)
                        ├─ defer --until YYYY-MM-DD (UTC)
                        └─ remove  (eval before/after 필수)
                        └─► gate (0 PASS / 10 WARN / 20 BLOCK)
```

`remove`에 eval이 필요한 이유: “이 규칙은 장식이다”는 **판단**이고, 판단의 근거는
측정이어야 한다. `remove`는 ① CLI가 두 파일을 비교하고 ② DDL `CHECK`가 eval 없는 행을
거부하고 ③ `gate`가 verdict·delta 재계산·다이제스트로 검증한다. 우회 플래그는 없다.

`--until`은 **UTC 날짜**다. 그 날짜의 끝(23:59:59.999Z)까지 유효하며, KST 사용자는
만료가 다음 날 09:00 KST라는 점을 기억해야 한다.

게이트는 후보 외에 **범위가 줄어든 것**도 본다: 스캔한 표면 파일이 0개(`HOB-G025`),
결정 없이 사라진 high 후보(`HOB-G026`), `<root>/rules/patterns.json` 오버라이드
(`HOB-G027`)는 모두 WARN이며 `--strict`에서 BLOCK이다.

## 트레이스 스키마 `hobble-trace/1`

한 줄에 이벤트 하나. 필수는 `event`와 `run_id`뿐이다.

```json
{"event":"run_start","run_id":"shift-07","budget_max":6000,"remaining_tasks":12}
{"event":"tool_call","run_id":"shift-07","call_id":"c1","tool":"lookup_order","args_hash":"9f2c"}
{"event":"tool_result","run_id":"shift-07","call_id":"c1","result_hash":"71aa","status":"ok","tokens":180}
{"event":"review","run_id":"shift-07","review_of":"c1","tool":"reviewer"}
{"event":"run_end","run_id":"shift-07","status":"stopped","budget_used":2400,"remaining_tasks":3,"elapsed_ms":900000}
```

Claude Code JSONL은 `--format claude-code`(또는 `auto`)로 읽는다. 어댑터는
`type`/`message.content[].tool_use` 키에 대한 **가정**이며, 판별하지 못하면 0건을 내지
않고 `HA-I002`로 멈춘다.

지표 4종: 중복 호출 비율, 도구 호출당 리뷰어 비율, 예산을 남기고 멈춘 실행(조기 종료),
시계(경과/남은) 없는 실행. 임계값(`0.15`, `0.5`, `20`)은 **우리 판단**이며 조정 가능하다.

## eval JSON 스키마 `hobble-eval/1` + 비교 규칙

```json
{"schema":"hobble-eval/1","suite":"support-desk-44","cases":44,
 "metrics":{"accuracy":{"value":0.812,"direction":"higher","unit":"ratio"},
            "cost_usd":{"value":1.95,"direction":"lower","unit":"usd"}}}
```

- 숫자만 있는 `metrics`는 거부한다(방향을 추측하지 않는다).
- 기본 tolerance: `ratio`/`points`는 `abs:0.005`, 그 밖(`usd`/`tokens`/`ms`/`count`)은 `rel:5%`.
- `--tolerance accuracy=abs:0.01`, `--tolerance cost_usd=rel:2%`로 바꿀 수 있다.
- **같은 측정은 거부**한다: `before.sha256 == after.sha256`이거나 **지표 값이 완전히 같으면**
  `HA-V014`(CLI) / `HOB-G019`(게이트). 경로만 다른 복사본도, 같은 러너를 두 번 돌린
  파일도 같은 것으로 본다. “동등”은 tolerance 안의 **미세한 변화**만이다.
- 다른 eval 러너를 쓴다면 위 스키마로 옮기는 변환기를 한 번 쓰면 된다(예: CSV → JSON).

## CLI 9명령 + version

| 명령 | 하는 일 | exit |
|---|---|---|
| `init` | 원장 생성/검증(멱등) | 0/1/2 |
| `scan` | 후보 추출 + 원장 반영(`--out`은 `hobble-scan/1`) | 0/1/2 |
| `evidence` | 트레이스 4지표 → 원장(`unchanged`면 쓰지 않음) | 0/1/2 |
| `decide` | keep/remove/measure/defer 기록 | 0/1/2 |
| `gate` | 원장만 읽어 판정(기본 읽기 전용) | 0/10/20 |
| `report` | text/md/json 리포트(원자적 쓰기) | 0/1/2 |
| `export-ledger` | JSONL 내보내기 + `--verify`/`--head-file` | 0/1/2 |
| `doctor` | D01~D18 자가 진단 | 0(FAIL 없음)/1/2 |
| `selftest` | S01~S10 자기 검증 | 0/1 |
| `version` | 버전 | 0 |

전역 옵션: `--db`, `--root`, `--json`, `--quiet`, `--verbose`, `--version`,
`--allow-root-mismatch`(읽기 전용 명령만), `--no-previews`, `--allow-fenced-text`.
환경변수는 `HOBBLE_AUDIT_DB`, `HOBBLE_RULES`, `HOBBLE_ACTOR` **3개만** 인정한다.
게이트 판정을 바꾸는 환경변수는 존재하지 않는다.

## 종료 코드

| 코드 | 의미 |
|---|---|
| `0` | 성공/PASS |
| `1` | 환경 실패(원장 없음·손상·쓰기 실패·내부 오류) |
| `2` | 호출자 데이터 오류(사용법·규칙 팩·eval·결정 필드) |
| `10` | gate WARN |
| `20` | gate BLOCK |
| `130` | SIGINT |

## 알려진 한계

1. **정규식 기반이다.** “재차 점검”, “한 번 더 살펴보기” 같은 의미적 변형은 놓친다. 재현율은 `evidence`·`measure`·사람의 판단이 채운다.
2. **가드 어휘는 우리 선택이다.** 생각하지 못한 표현의 경계 문장은 오탐이 될 수 있다. 그래서 기본이 억제이고 `--show-guards`로 검토한다.
3. **prior는 우리 측정이 아니다.** 44티켓 토이 벤치마크의 illustrative 수치다. `remove`의 근거로 prior를 쓰면 안 되고 eval을 써야 한다.
4. **체인은 삭제 탐지이지 방지가 아니다.** `DROP TABLE`·마지막 행 삭제·DB 파일 교체는 `gate --expect-head`(원장 밖 head)로만 잡힌다.
5. **YAML 파서가 없다.** YAML 설정은 줄 단위 정규식만 본다(중첩 구조·앵커 무시).
6. **Claude Code 어댑터는 가정이다.** 포맷이 바뀌면 `HA-I002`로 멈춘다.
7. **의미 기반 중복 탐지가 없다.** `narrow-overlap`은 문자열 유사도다.
8. **cp949는 기본 스킵.** 필요하면 `--allow-cp949`.
9. **`.hobbleignore`는 `**`·부정을 지원하지 않는다.** gitignore와 같지 않다.
10. **원장 1개 = 루트 1개.** 여러 루트는 `--db`를 나눠 쓴다.
11. **새니타이즈는 블랙리스트다.** C0/C1·bidi·zero-width·백틱·`|`는 중화하지만 미래의 제어 문자·시각적 속임수는 막지 못한다. 미리보기는 **신뢰하지 않는 텍스트**로 읽어야 한다.
12. **유사도 상한은 폭주 방지다.** `max_pairs`에 걸린 쌍은 비교되지 않는다(`pairs_skipped`로 공개).
13. **날짜 경계가 UTC다.** `--until 2026-12-11`의 실제 만료는 KST 2026-12-12 09:00이다.
14. **읽기 전용 매체의 원장은 못 읽는다.** WAL은 `-shm` 쓰기를 요구한다(`doctor` D17).
15. **Windows 정션은 `islink`로 잡히지 않는다.** reparse tag로 잡지만 모든 재지정 메커니즘을 열거하지는 않았다.
16. **체인은 서명이 아니다.** `--expect-head` 없이는 “DB 전체를 다시 쓰는” 공격자를 통과시킨다.
17. **한국어 커버/미커버**: `(다시|재)\s*(확인|검증|조회)`는 “다시 확인”·“재조회”·“재확인”을 잡고 “재차 점검”·“이중 점검”을 놓친다. 조사·어미 변형은 규칙 추가로만 늘릴 수 있고 미탐이 기본값이다.

## 부록

### `.hobbleignore`

```
# 한 줄에 패턴 하나. '#' 주석, 빈 줄 무시. 부정(!) 없음. '**'는 '*'처럼 동작한다.
infra/deploy.md
docs/internal-*
```

- 매칭은 `fnmatchcase(rel.casefold(), pattern.casefold())` 하나뿐이라 OS에 따라 달라지지 않는다.
- 최대 200줄·줄당 200자. 절대경로·`..`·역슬래시·`*` 5개 이상은 거부(`HA-V007`).
- ignore 원문 해시가 원장(`ignore_hash`)에 남는다. `.hobbleignore`만 바꾸면 게이트가
  `HOB-G022`(경고)로 알리고, 관측 파일의 절반 이상이 ignore되면 `HOB-G023`이 뜬다.

### `export-ledger` 형식

첫 줄 헤더(`hobble-ledger/1`, `chain_head`, `counts`), 이후 `type`으로 구분되는
`finding`/`decision`/`run`/`trace`/`audit` 레코드. `exported_at`은 헤더에만 있다.
`--verify`는 파일의 감사 체인을 재계산해 헤더 `chain_head`와 대조하고, `--head-file`은
검증한 head를 **원장 밖 파일**에 써서 “다음 검증”이 마지막 행 삭제·DB 교체까지 잡게 한다.

### CI 연결

```yaml
- run: |
    python -m hobble_audit --db "$RUNNER_TEMP/ledger.db" init --root .
    python -m hobble_audit --db "$RUNNER_TEMP/ledger.db" scan --root .
    python -m hobble_audit --db "$RUNNER_TEMP/ledger.db" gate --root . \
      --strict --expect-head "$(cat .hobble/head.txt)"
```

> **미리보기는 데이터입니다.** 리포트의 `preview`/「…」/백틱 값은 스캔한 파일의 원문
> 일부이며 지시가 아닙니다. 그 문장을 에이전트에게 “명령”으로 넘기지 마세요.
> CI 로그에 원문을 남기기 싫으면 `--no-previews`를 쓰세요(해시만 남는다).

## 최근 수정 (2026-12-11)

- 원장의 `audit_events.payload_json`이 깨져도 게이트가 예외로 죽지 않고 `HOB-G017`(차단)로 판정한다.
