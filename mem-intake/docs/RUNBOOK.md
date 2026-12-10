# mem-intake RUNBOOK

## 1. REJECTED가 나왔을 때 5분

드리프트는 자동으로 지우지 않는다. 판정 코드별로 한 줄씩만 고치면 된다.

| 코드 | 뜻 | 복붙 명령 |
|---|---|---|
| `RE_READABLE` / `Q101` `Q102` | 도구로 다시 읽을 수 있는 값 | 저장하지 않는다. 필요하면 `history --match` 대신 해당 도구를 부른다 |
| `NOT_DERIVED` / `Q201` | 인용을 거의 그대로 옮겼다 | `layer`를 `L0`로 바꾸거나 claim을 다시 쓴다 |
| `NO_PROVENANCE` / `Q301` `Q302` | 출처 없음·인용 불일치 | `--source P --quote "원문 그대로"` |
| `C507` | 규칙 충돌(자동 대체 금지) | `mem-intake history --retired` 로 옛 id 확인 → `intake --supersedes <id>` |
| `C510` | 더 최신 사실이 있다 | 최신 사실을 유지한다. 정말 바꾸면 `--supersedes <id>` |
| `X402` | claim 길이 | 2,000자 이하 1줄. 상세는 `--note` |
| `X404` | 주어 문법 | `deploy.rule.force-push` 처럼 소문자·점 |

```bash
mem-intake history --root . --retired --json | head
mem-intake intake --root . --from-json fixed.jsonl --json
```

## 2. 드리프트 `DR702` (인용 소실)

**자동으로 지우지 않는다.** 원문에서 새 문장을 찾고, 새 사실로 대체하거나 명시 은퇴한다.

1. `mem-intake drift --root . --fix-list reports/drift.md`
2. 원문에서 새 문장을 찾아 `intake --supersedes <id>` 로 다시 넣는다.
3. 정말 사라졌으면 `mem-intake drift --root . --retire`

`DR701`은 인용이 살아 있으니 재검증만 한다. `DR703`은 원문 파일을 복구한다.

`drift`는 사실을 고치지 않지만 **관측 기록**은 남긴다(바뀜을 본 원문의 새 해시를
`mem_sources`에 추가 + `drift` 감사 1건). 읽기 전용 매체에서 돌리면 그 쓰기만
생략하고 경고 `source_record_skipped`를 낸다 — 판정·exit는 그대로다.

## 3. 원장 손상 `MI-I901` / `MI-L00x`

1. `mem-intake verify-chain --root . --json` → `first_bad_seq`
2. 백업 복원: 연결을 닫고 `mem.db`를 백업 파일로 교체
3. 백업이 없으면 새 원장 + 백업해 둔 `export-bridge` JSONL로 재입수

`--repair`는 **없다**. append-only 원장의 자동 수리는 "무엇이 진짜였는지"를 도구가
결정하는 일이다.

## 4. `export-bridge` 후 `bridge-mem`에서 안 보일 때

1. `ts`가 **ms 정수**인가 (`1796569200000`)
2. `--out -` 파이프가 성공했나
3. 상대가 `BM-U008`(모르는 키)을 냈나 — 우리는 허용 키의 **부분집합**만 쓴다
4. `state`는 기본 제외다 (`--include-state`)
5. `L0`은 기본 제외다 — 넣으려면 `--min-layer L0`(값은 `L0`~`L3`만, `l1` 같은 표기는 `MI-U004`)

## 5. 정책 조정

한 번에 한 키만 바꾼다.

```bash
mem-intake intake --root . --from-json c.jsonl --set gate.copy_ratio=0.8 --dry-run --json
mem-intake intake --root . --from-json c.jsonl --expect-policy-sha <sha>   # 전후 고정
```

`doctor D11`이 "기본과 다름"을 WARN으로 알린다. `X4xx`·`Q3xx`·`I9xx`는 덮을 수 없다.

`--now`에 날짜만 주면 **정책의 `time.local_offset_minutes`**(기본 540)로 해석한다.
다른 시간대에서 재현할 때는 `--set time.local_offset_minutes=0`을 함께 준다.

## 5.1 `MI-U004` 가 나올 때 (입력 값이 계약 밖)

조용히 다른 의미로 동작하는 대신 **아무것도 쓰지 않고(exit 2)** 멈춘 것이다.

| 옵션 | 허용 값 |
|---|---|
| `--limit`(verify-chain) | 1 ~ 1,000,000 |
| `--expect-head` | 64 hex (`verify-chain --json`의 `head`) |
| `--min-layer` | `L0`·`L1`·`L2`·`L3` |
| `--since` | `2026-12-11` / `2026-12-11T09:30[:00][Z\|+09:00]` |
| `--kind`·`--layer`(history) | kind 6종 · layer 4종 |
| `--only`(drift) | `DR701`~`DR705` |
| `--reverify-id` | 16 hex + 원장에 있는 사실 |

## 6. 백업·복원

```bash
sqlite3 .mem-intake/mem.db "VACUUM INTO 'mem.bak-20261211.db'"
```

`doctor D14`가 백업 나이(7일)를 경고한다. 복원은 연결을 모두 닫은 뒤 **파일 교체**다.
Windows에서 DB 파일을 `os.replace` 하지 않는다.
