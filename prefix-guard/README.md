# prefix-guard

프롬프트 캐시의 비용은 "무엇을 보냈나"가 아니라 **"앞부분이 지난번과 같은가"** 에서 갈립니다.
`prefix-guard`는 프록시가 남긴 **요청 스냅샷 JSONL**을 읽어 캐시를 깨는 변경을 찾아내고,
`usage`의 캐시 토큰으로 실제 히트율과 재처리 손실을 계산합니다. 표준 라이브러리만, 네트워크 0.

무엇을 막는가:

- 도구 목록 순서·설명 한 글자 변경으로 접두 **전부**가 무효가 되는 일(실측: 도구 순서 하나로 1,520토큰 중 1,514토큰 손실).
- 시스템 프롬프트에 날짜·세션ID를 넣어 매 요청 캐시가 죽는 일.
- 대화 중간 삽입·압축으로 뒤 전부가 다시 처리되는 일.
- `usage`를 잘못 나눠 히트율을 100%가 넘게 읽는 일(Anthropic의 `input_tokens`는 캐시 토큰을 **제외**합니다).

## 설치 없이 실행

```bash
cd prefix-guard
PYTHONPATH=. python -m prefix_guard selftest
PYTHONPATH=. python -m prefix_guard doctor
PYTHONPATH=. python -m prefix_guard analyze snapshots.jsonl --audit cache.audit.jsonl
```

설치하지 않고 `bin/prefix-guard`(POSIX) 또는 `bin\prefix-guard.cmd`(Windows)로도 실행할 수 있습니다.

## 입력 형식 (스냅샷 JSONL)

한 줄 = 요청 1건. 미지의 최상위 키는 `extras`에 보존되고, 미지의 content 파트는 버리지 않고 렌더에 포함됩니다.

| 필드 | 필수 | 형식 | 없을 때 |
|---|---|---|---|
| `ts` | ✅ | ISO8601 문자열 또는 epoch 숫자(초/ms) | `PG-I002` |
| `session_id` | ✅ | 비어 있지 않은 문자열 | `--default-session` 없으면 `PG-I005` |
| `model` | ✅ | 문자열 | `PG-I002` |
| `system` | ⬜ | 문자열 또는 블록 배열 | `""` |
| `tools` | ⬜ | 배열 | `[]` |
| `messages` | ⬜ | 배열 | `[]` |
| `settings` | ⬜ | 객체 | `{}` |
| `usage` | ⬜ | 객체 | 집계 제외 |
| 그 밖 | ⬜ | 아무 JSON | `Snapshot.extras` |

별칭: `ts|timestamp|time|created_at`, `session_id|session|conversation_id|thread_id`,
`model|model_id`, `system|system_prompt|instructions`, `tools|functions`,
`messages|conversation|input`(모든 원소가 `role`일 때만), `settings|config|params|options`,
`usage|token_usage`. `--strict-schema`는 별칭을 끕니다.

Anthropic 예:

```json
{"ts":"2026-12-08T02:27:57Z","session_id":"s-01","model":"claude-sonnet-4-6",
 "system":"You are ...","tools":[{"name":"read_file","description":"...","input_schema":{}}],
 "messages":[{"role":"user","content":"..."}],"settings":{"effort":"high"},
 "usage":{"input_tokens":120,"cache_read_input_tokens":3400,"cache_creation_input_tokens":0,"output_tokens":80}}
```

OpenAI 예:

```json
{"timestamp":"2026-12-08T02:27:57Z","conversation_id":"s-01","model_id":"gpt-5.6",
 "messages":[{"role":"user","content":"..."}],
 "usage":{"prompt_tokens":1000,"prompt_tokens_details":{"cached_tokens":800},"completion_tokens":42}}
```

## 명령 7개

| 명령 | 하는 일 | 종료 코드 |
|---|---|---|
| `analyze INPUT` | 세션·쌍·원인·손실·히트율·finding, 감사 로그 | 게이트 실패 3 |
| `lint INPUT` | 요청 조립 린트(단일 규칙 10개). JSONL 다중 레코드 허용 | 게이트 실패 3 |
| `diff A B` | 두 요청의 접두 비교. 접두가 다르면 3 | 접두 불일치 3 |
| `report AUDIT...` | 감사 로그 집계(가중 히트율·원인·그룹) | 0 |
| `selftest` | S01~S05 자기검사 | 실패 7 |
| `doctor` | D01~D14 환경·계약 검사 | FAIL 6 |
| `version` | `prefix-guard 0.1.0 (render PG-R1)` | 0 |

## `analyze` — 지표 4개

- **히트율(가중)** = `Σ cached_read / Σ input_total` (valid usage만). 길이 가중이라 짧은 요청이 왜곡하지 않습니다.
  `hit_rate_mean`(평균)과 `hit_rate_p50`(중앙값, 200만 레코드까지)도 함께 냅니다.
- **재처리 손실** = `lost_tokens = prev_prefix_tokens - matched_tokens`(구성적). 금액은 `lost × (W − R)`.
- **미형성(never formed)** = 접두가 최소 캐시 토큰 미만이라 캐시가 **애초에 만들어지지 않은** 토큰. 손실이 아니라 `never_formed_tokens`로 따로 셉니다.
- **화해(reconciliation)** = 정적 예측과 관측 `cached`를 대조해 `consistent`·`partial-hit`·`unexplained-miss`·`ttl`·`unknown`으로 판정합니다.

원인 8종 + 보조 2종: `tools-order`·`system-edit`·`mid-insert`·`model-switch`·`compaction`·`settings-mutation`·`below-min-tokens`·`ok` + `ttl-expiry`·`unknown`.
사다리 순서는 **모델 → 설정 → 도구 → 시스템 → 메시지**입니다(모델·설정은 접두 블록이 아니라 캐시 키 구성요소).

## `lint` — 규칙 20개

| id | 이름 | 기본 severity |
|---|---|---|
| PG-L101 | below-min-tokens | 계산(`below`=error, `indeterminate`=warning) |
| PG-L102 | dynamic-system-value | 계산(그 지점 뒤 접두 비율: ≥20% error, ≥5% warning) |
| PG-L103 | dynamic-tool-definition | 계산(같은 식, 도구 좌표) |
| PG-L104 | tools-unsorted | warning |
| PG-L105 | tools-duplicate | error |
| PG-L106 | tool-schema-invalid | error(불안정 키는 warning) |
| PG-L107 | tool-choice-unknown | error |
| PG-L108 | request-scoped-settings | info |
| PG-L109 | no-cache-breakpoint | info |
| PG-L110 | mid-conversation-instruction | info |
| PG-L201 | tools-removed | warning |
| PG-L202 | unknown-cause | error |
| PG-L203 | compaction-detected | warning |
| PG-L204 | mid-insert-detected | warning |
| PG-L205 | settings-mutation | warning |
| PG-L206 | ttl-expiry-suspected | warning |
| PG-L207 | below-min-break | error |
| PG-L208 | unexplained-miss | warning |
| PG-L209 | partial-hit | warning |
| PG-L210 | model-switch | info |

쌍 규칙(L201~L210)은 `analyze` 전용입니다(`lint`의 입력은 요청 하나일 수 있어 `prev`가 없습니다).

## `diff` — CI 게이트

```bash
prefix-guard diff before.json after.json --unified 2   # 접두가 다르면 exit 3
prefix-guard diff before.json after.json --no-gate      # 항상 0
```

`--unified`는 마스킹된 문맥 diff를 냅니다. `--raw`는 `--include-snippets`와 tty를 **모두** 요구합니다(CI 로그에 원문을 남기지 않기 위해).

## `report` — 감사 로그 집계

```bash
prefix-guard report cache.audit.jsonl --since 2026-12-01 --by cause --top 10 --format md
```

감사 레코드는 4종(`run`/`request`/`session`/`run_end`)의 append-only JSONL이고 **프롬프트 원문을 담지 않습니다**(해시·길이·수치·이름만).
`run_end`가 없는 런은 미완료로 표시되어 기본 집계에서 제외됩니다(`--include-partial`로 포함). 같은 `run_id`는 `--dedupe`(기본)로 최신만 셉니다.

## 종료 코드

| 코드 | 의미 |
|---:|---|
| 0 | 정상(게이트 통과 포함) |
| 1 | 사용법·설정·단가 파일 오류(`PG-U0xx`) |
| 2 | 내부 오류(`PG-X0xx`) |
| 3 | **게이트 실패** — `--fail-on`·`--max-loss-usd`·`--min-hit-rate`, `diff`의 접두 불일치 |
| 4 | 입력 오류(`PG-I0xx`) |
| 5 | 저장/IO 오류(`PG-S0xx`) |
| 6 | 환경 오류(`doctor` FAIL) |
| 7 | `selftest` 실패 |
| 130 | SIGINT |

exit 3은 게이트 경로에서만 나옵니다. 내부 오류를 3으로 바꾸지 않습니다.

## 알려진 한계

1. 렌더는 프로바이더 템플릿의 **근사**입니다. 지문이 같다는 것은 캐시가 맞는다는 **필요조건**입니다(화해로 확인하세요).
2. 토큰은 문자 기반 근사이며 **±40%** 오차가 있습니다(`--chars-per-token`으로 보정). 그래서 `--max-loss-usd`는 **자릿수 판정용**으로 쓰고, 정밀 게이트는 보정 뒤에 거세요.
3. `properties` 키 **순서** 변경은 지문에 반영되지 않습니다(`sort_keys`).
4. 단가표는 **예시값**입니다. 실제 청구와 다릅니다.
5. 요청 스냅샷을 만드는 **배선은 이 도구 밖**에 있습니다(형식은 3절).
6. 본문은 같고 `tool_call_id` 같은 필드만 바뀐 변경은 `canonical_only`(`confidence=low`)로 표시됩니다. 손실 금액이 작을 수 있으니 **분류와 플래그**를 보세요.
7. 오프셋은 **이스케이프된 정렬 텍스트** 기준입니다(제어문자가 본문에 있으면 원본 문자 위치와 2~3자 다를 수 있습니다).
8. 압축 판정은 휴리스틱입니다(`summary`의 `confidence` 확인). `opcode`는 512자 넘는 삽입/삭제에서 `replace`로 근사됩니다(오프셋은 정확).
9. 감사 로그는 **한 번에 한 작성자**만 안전합니다. `report`의 p50은 200만 건까지만 계산합니다.
10. 렌더는 요청마다 접두 전체를 다시 만듭니다(접두 증분 렌더는 후속). 1,000요청·최종 접두 30만 자 세션에서 `analyze`가 약 16초 걸립니다.

## 부록: 단가표 형식

```json
{
  "version": 1,
  "unit": "usd_per_million_tokens",
  "default": null,
  "models": {
    "claude-sonnet-4-6": {"input": 3.00, "cache_read": 0.30, "cache_write": 3.75, "output": 15.00},
    "gpt-5.6": {"input": 1.25, "cache_read": 0.125, "cache_write": null, "output": 10.00}
  }
}
```

`cache_write: null`은 암묵 캐시(쓰기를 따로 과금하지 않음)이며 계산에서 `W := I`로 씁니다. 가격 파일을 주면 내장 시드를 **완전히 대체**합니다.

## 부록: CI 연결

루트 `.github/workflows/ci.yml`에 넣을 정확한 패치 블록은 [`docs/CI-PATCH.md`](docs/CI-PATCH.md)에 있습니다.
로컬 명령은 CI와 동일합니다:

```bash
python -m unittest discover -s tests
python -m prefix_guard selftest
python -m prefix_guard doctor --json
```

## 문서

- [`docs/PLAN.md`](docs/PLAN.md) — 확정 계약(v1.1)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 두 렌더·사다리·자원 수명 한 장
- [`docs/RUNBOOK.md`](docs/RUNBOOK.md) — "히트율이 떨어졌을 때" 5단계
- [`docs/CI-PATCH.md`](docs/CI-PATCH.md) — 루트 ci.yml/README 패치

## 최근 수정 (2026-12-11)

- `--rules-file` 사용자 정규식을 **한 번만 컴파일**한다(메시지·레코드마다 재컴파일 제거).
- 사용자 규칙 수(200)·정규식 길이(4,096자) 상한을 두어 한 파일로 스캔 비용을 통제 불가능하게 만들지 못한다. ReDoS 노출면 64 KiB 슬라이스는 그대로다.
