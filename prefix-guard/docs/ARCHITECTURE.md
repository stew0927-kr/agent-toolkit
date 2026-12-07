# prefix-guard 구조 한 장

## 1. 데이터 흐름

```
스냅샷 JSONL
  │ snapshot.LineReader (바이트 상한·BOM·CRLF)
  ▼
raw dict ──snapshot.parse_line──► Snapshot(ts, session, model, system, tools, messages, settings, usage)
                                    │
              ┌─────────────────────┴─────────────────────┐
              ▼                                           ▼
     canon.render → 정규 렌더                   canon.render → 정렬 텍스트
     (해시·지문 전용)                           (접두 보존·오프셋 전용)
              └─────────────────────┬─────────────────────┘
                                    ▼
                     compare.classify (사다리: model → settings → tools → system → messages)
                                    │  ← below-min 후처리(여기서 끝낸다)
                                    ▼
                     compare.reconcile (§7.7 화해)
                                    │  ← ttl이면 원인/matched/lost만 덮어쓴다(재호출 없음)
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
 lint.lint_snapshot        loss.estimate_loss          SessionSummary 집계
 lint.lint_pair                    │
        └───────────────────────────┼───────────────────────────┘
                                    ▼
                            report / audit.AuditWriter / gate
```

쌍 하나의 처리 순서는 **고정**입니다(`compare.compare_pair` 하나로 묶여 있다):

1. `classify` — 사다리 + below-min 후처리. TTL을 보지 않는다.
2. `reconcile` — 관측 `cached`와 대조. 여기서만 `ttl`이 나온다.
3. ttl 후처리 — `cause=ttl-expiry`, `matched=0`, `lost=prev`. `reconcile`을 다시 부르지 않는다.
4. `loss.estimate_loss` — 정수 나노달러.
5. `lint`·집계 — 1~4를 되돌리지 않는다.

## 2. 두 렌더

| 렌더 | 형식 | 권한 | 이유 |
|---|---|---|---|
| 정규(canonical) | 원소 단위 길이 프레이밍 `[T:128]\n{...}\n` + 블록 태그 `\x1eT/\x1eS/\x1eM` | "바뀌었나?" — **해시(지문)** | 길이가 들어가 경계 이동·주입이 구조적으로 불가능 |
| 정렬(aligned) | 헤더 없이 `\x02도구` + 시스템 + `\x04역할\x00본문` | "어디서 바뀌었나?" — **오프셋** | 문자열 접두 관계가 토큰 접두 관계를 근사. append-only가 접두로 표현 |

두 렌더의 경계를 섞지 않는다. 정규 해시가 같은데 정렬 텍스트가 다르면 `PG-X002`(내부 오류)이고,
정규 해시는 다른데 정렬 접두가 유지되면 두 경우로 나뉜다:

- 마지막 메시지가 **길어짐** → `ok/tail-extend`
- 그 밖(예: `tool_call_id`만 변경) → `canonical_only=true`, `mid-insert/edit`, `confidence=low` — 손실을 0으로 숨기지 않는다.

정렬 텍스트는 제어문자 6종(`\x00\x01\x02\x04\x1e\x7f`)을 `\x7f`+2hex로 이스케이프해 **메시지 경계 위조**를 막는다(I22).

## 3. 지문 8종

```
H(t) = sha256(t.encode("utf-8")).hexdigest()[:32]
prefix    = H("PG-R1\n" + canonical_prefix)          # tools+system+messages (모델 제외)
tools     = H("PG-R1\n" + canonical_tools)           # 배열 순서 포함
tools_set = H("PG-R1\n" + canon(sorted(canon(normalize_tool(t)) ...)))  # 순서 무관
system    = H(...), messages = H(...), settings = H(...)
model     = H("PG-R1\n" + model)
message[i]= H("PG-R1\n" + frame_i)
cache_key = H("PG-R1\nK\n" + model + "\n" + canon(settings_effective) + "\n" + prefix)
```

골든 11개는 `doctor` D14가 지킨다. 렌더를 "조금 개선"하면 D14가 즉시 실패한다.

## 4. 원인 사다리

| 순위 | 조건(정규 렌더 해시) | cause |
|---:|---|---|
| 1 | model 다름 | `model-switch` |
| 2 | settings(무시 목록 제외) 다름 | `settings-mutation` |
| 3 | tools 다름 | `tools-order` (reorder/definition/add/remove/add+remove) |
| 4 | system 다름 | `system-edit` (append/edit) |
| 5 | messages 다름 | `ok`(append/tail-extend) 또는 `mid-insert`/`compaction` |
| 6 | 모두 같음 | `ok/identical` |

후처리 2개(사다리 밖, 순서 고정):

- **below-min**: `min_token_state == "below"`이고 원인이 `tools-order`·`system-edit`·`mid-insert`·`compaction`·`settings-mutation`이면 `below-min-tokens`로 바꾸고 `matched=prev`, `lost=0`, `never_formed += prev`. `ok`·`model-switch`는 덮지 않는다.
- **ttl-expiry**: `reconcile`이 `ttl`을 돌려줄 때만. `matched=0`, `lost=prev`.

## 5. 자원 수명과 경계

- **세션 상태**: 세션마다 직전 스냅샷 1개(`Snapshot`+`Rendered`+`Fingerprints`+`Counts`)만 보관. 메모리는 "세션 수 × 마지막 접두 크기".
- **파일 쓰기**: `audit.AuditWriter`(감사 로그)와 `cli._atomic_write`(`--out`)뿐. `--out`은 대상 디렉터리의 `mkstemp` → `fsync` → `os.replace`(3회 재시도, 실패 시 임시 파일 삭제).
- **파일 읽기**: `snapshot.LineReader` 하나. 라인 상한(기본 8 MiB) 초과는 skip 불가.
- **2패스(`--repair-order`)**: 1패스에서 `(ts, line_no, byte_offset, line_sha256)`만 세션별로 모아 정렬하고, 2패스에서 `seek` 후 재읽기. 읽는 동안 파일이 바뀌면 `PG-S001`.
- **시각**: `snapshot.parse_ts`와 `audit.AuditWriter(clock=...)` 두 곳뿐이며 둘 다 주입 가능.
- **네트워크·서브프로세스·외부 패키지 0**. `test_static.py`가 AST로 검사한다.

## 6. 모듈 의존 방향

```
cli ─► selftest ─► doctor ─► (audit, report, pricing)
 ├─► audit ─► report ─► loss ─► pricing ─► tokens
 ├─► snapshot ─► canon ─► tokens
 └─► compare ─► (canon, loss, pricing)
models ← errors (models는 패키지 내부를 import하지 않는다)
```

- `lint`는 `compare`를 import하지 않는다(`analyze`가 둘을 호출해 합친다).
- `compare`는 `lint`를 import하지 않는다.
- 종료 코드 표는 `errors.py`가 단일 소스이고, `cli.py`는 `errors.exit_code_for`만 쓴다.
