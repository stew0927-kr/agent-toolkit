# mem-intake

기억 쓰기의 **입구 게이트**. 후보 1건을 3문(재조회 가능·파생·출처)으로 거르고,
층(L0~L3)·TTL·`source_sha256` 드리프트로 수명을 관리하며, 문자 5-gram SimHash로
중복·대체를 정리해 **쓰기 SSOT 한 파일**(SQLite WAL, `.mem-intake/mem.db`)에 남긴다.

**하지 않는 것:** 읽기·검색·렌더·LLM 호출·임베딩·네트워크. 읽기와 렌더는 `bridge-mem`이
한다. 쓰기는 `mem-intake`, 읽기는 `bridge-mem`.

## 60초 사용

```bash
mem-intake init --root .
mem-intake intake --root . --from-json candidates.jsonl --json
mem-intake history --root . --live
mem-intake export-bridge --root . --for bridge-mem --out -
```

```jsonl
{"subject":"deploy.rule.force-push","claim":"보호 브랜치(main)에는 force push를 쓰지 않는다","kind":"rule","layer":"L3","verified_at":"2026-12-07","source":{"path":"memory/history/2026-12-07.md","quote":"force push 하지 마 — main은 보호 브랜치","line":4}}
{"subject":"deadline.term-paper","claim":"기말 과제 마감은 12월 15일이다","kind":"fact","verified_at":"2026-12-05","ttl_days":30,"source":{"path":"memory/topics/campo/TOPIC.md","quote":"12/15 전후 기말 과제 마감"}}
```

## 3문과 거부 코드

| 질문 | 코드 | 뜻 | 다음 행동 |
|---|---|---|---|
| Q1 재조회 가능? | `RE_READABLE` | 도구로 다시 읽을 수 있는 값(오늘 일정·택배·inbox 수) | 저장하지 말고 필요할 때 조회 |
| Q2 파생인가? | `NOT_DERIVED` | 원문을 거의 그대로 옮긴 것을 추론으로 우김 | `layer=L0`로 넣거나 추론한 문장으로 다시 쓰기 |
| Q3 출처가 있나? | `NO_PROVENANCE` | 경로·인용·검증일이 없거나, 인용이 원문에 없다 | 원문에서 문장 단위로 인용 |

세 코드는 **다른 이름으로 바뀌지 않는다**(계약).

## 종료 코드

| 코드 | 뜻 | CI에서 |
|---|---|---|
| `0` | 전부 수용(동일 중복 포함) | 통과 |
| `10` | 경고(대체·근접 중복·낡은 검증일) | 실패로 볼지 선택 |
| `20` | 하나 이상 거부(부분 거부 포함) | **실패** |
| `21` | 무결성(체인·스키마·원장 손상) | 실패 |
| `2` | 사용법·입력 오류(아무것도 쓰지 않음) | 실패 |
| `1` | 환경·내부 오류(디스크·잠금·FTS5 없음) | 실패 |

`--strict`는 판정을 바꾸지 않고 `10`만 `20`으로 올린다(`strict_escalated=true`).

## 후보 JSON (`mi-candidate/1`)

모르는 키는 오류(`MI-V003`)다. 단건 객체 또는 JSONL(한 줄 = 객체 1건).

| 키 | 타입 | 필수 | 기본 |
|---|---|---|---|
| `subject` | string | ✔ | — |
| `claim` | string | ✔ | — |
| `kind` | string | ✔ | `rule`/`plan`/`trap`/`preference`/`fact`/`state` |
| `layer` | string | — | kind 기본 |
| `confidence` | string | — | `state`·출처 있음 → `verified`, 그 외 `inferred` |
| `verified_at` | string | — | 지금(`W802`) |
| `ttl_days` | integer | — | kind 기본 |
| `source.path`/`quote`/`line`/`sha256` | | 종류에 따라 | — |
| `supersedes` | 16 hex | — | — |
| `tags` | array | — | `[]` |
| `re_readable` | string | — | — |
| `unknowns`/`note` | string | — | — |

단건 예:

```bash
mem-intake intake --root . \
  --subject deploy.rule.force-push --kind rule --layer L3 \
  --claim "보호 브랜치(main)에는 force push를 쓰지 않는다" \
  --verified-at 2026-12-07 \
  --source memory/history/2026-12-07.md --quote "force push 하지 마 — main은 보호 브랜치"
```

## 층·TTL

| kind | 허용 층 | TTL 기본 | TTL 상한 |
|---|---|---|---|
| `state` | L0 | 1일 | **1일**(명시값도 자름) |
| `fact` | L0·L1·L2 | 90일 | 365일 (L0는 7일) |
| `plan` | L2 | 30일 | 180일 |
| `trap` | L2·L3 | 없음 | — |
| `preference` | L2·L3 | 없음 | — |
| `rule` | L2·L3 | 없음 | — |

`state`가 1일인 이유: 상태는 가장 빨리 낡고 가장 자주 재조회 가능하다. 길게 살리면
"413개 노트"의 재현이 된다. 추론 사실(`inferred`)은 30일 상한, 검증일이 365일을 넘으면
TTL 14일 상한(`Q307`).

## 중복·대체 — 4채널 + 결정표 15행

① 동일 사실 id(은퇴·만료 행도 잡는다) ② `claim_sha256` ③ `(subject_key, kind)` 슬롯
④ FTS5 BM25 상위 k + 문자 5-gram SimHash 해밍 ≤ 3. 같은 슬롯이면 대체(`C502`),
같은 사실이면 `C503`(멱등), 표현만 다르면 `C504`. **규칙은 자동 대체하지 않는다** —
`--supersedes <id>`를 명시해야 한다(`C507`).

```bash
mem-intake history --root . --retired          # 무엇이 무엇을 이었나
mem-intake intake --root . --subject deploy.rule.x --kind rule \
  --claim "..." --supersedes 9f2c1a40a0c39f11 # 명시 대체
```

## 드리프트 (주 1회 권장)

```bash
mem-intake drift --root . --fix-list reports/drift.md
```

`DR701`(원문 변경·인용 생존, WARN) / `DR702`(인용 소실, BLOCK) / `DR703`(파일 없음) /
`DR704`(읽기 실패) / `DR705`(해시 없음). **사실을 자동으로 지우지 않는다** — 고칠 목록만 낸다.
다만 **관측 기록**은 남긴다: 바뀐 원문의 새 버전을 `mem_sources`에 추가하고 `drift` 감사
이벤트를 한 줄 쓴다(찾은 것이 없으면 쓰지 않음, 읽기 전용 매체면 `source_record_skipped` 경고).
줄 수가 20만 개를 넘는 원문은 인용의 **존재만** 확인하고 줄 번호는 생략한다.

## `export-bridge` → `bridge-mem`

```bash
mem-intake export-bridge --root . --for bridge-mem --out - \
  | bridge-mem add --from-json - --atomic
```

한 줄 = 한 객체. 키는 `summary`·`kind`·`ts`(epoch ms)·`source_ref`·`detail`과
`rule` 계열에만 `rule_source`·`rule_topic`을 쓴다. `state`는 기본 제외, `L0`은 기본 제외.

## 한계

1. **의미 중복을 판정하지 않는다.** 문자 5-gram·어절이라는 하한의 증거만 낸다. 바꿔쓰기가 큰 중복은 통과한다.
2. **한국어 형태소 분석이 없다.** FTS5도 한국어를 쪼개지 않으므로 근접 중복 채널의 재현율이 영어보다 낮다.
3. **해밍 3·포함률 0.85는 캘리브레이션 전 값이다.**
4. **`kind`를 판정하지 않는다.** 호출자가 선언한다.
5. **"중요한가"를 모른다.** 재조회·파생·출처·중복·수명 다섯 신호로만 선별한다.
6. **파일 출처만 검증한다.** URL·메신저는 파일로 떨궈야 한다.
7. **출처의 진위를 모른다.** 원문에 그 문장이 있다는 것만 확인한다.
8. **TTL 만료는 진위 판정이 아니다.** 수명 계약이 끝난 것뿐이다.
9. **삭제·수정 명령이 없다.** 새 사실·대체·TTL로만 다룬다.
10. **append-only는 도구를 통한 변경만 막는다.** `sqlite3`로 트리거를 지우면 뚫린다. `--expect-head`가 유일한 원장 밖 방어다. 다만 **빈 체인은 `chain_len`과 무관하게 손상**으로 보고 기록을 거부한다(초기화 뒤 체인이 비는 정상 상태는 없다).
11. **체인은 서명이 아니다.** DB 전체를 재작성하면 유효한 체인이 만들어진다.
12. **인용을 저장하면 개인정보가 원장에 남는다.** `--set privacy.store_quote=false`로 끌 수 있지만 그러면 `DR702`를 못 잡는다.
13. **어휘에 없는 상태는 수용된다.** TTL 1일이 유일한 방어다.
14. **`bridge-mem` 스키마는 우리가 고정하지 않는다.** 상대가 바뀌면 호출자가 매핑한다.
15. **FTS5가 필수다.** 없는 빌드에서는 `MI-S007`로 실행되지 않는다.

## 개인정보·백업

- `source_quote`와 `raw_json`이 원장에 남는다(감사 요건). 절대경로는 저장하지 않는다.
- `--db`의 위치가 곧 공유 범위다. `~/.mem-intake/mem.db`는 사용자만, 저장소 안
  `.mem-intake/`는 저장소 공유자 전원.
- 백업: `sqlite3 mem.db "VACUUM INTO 'mem.bak-20261211.db'"` (연결을 닫은 뒤 파일 교체).
- 원장은 커밋하지 않는다. 사람이 읽을 기록은 `history --format md`와 `drift --fix-list`로 내보낸다.

## Windows 메모

- 런처 `bin/mem-intake.cmd`가 `-X utf8`로 실행한다. 콘솔 코드페이지를 바꾸지 않는다.
- 경로 구분자는 `\`도 받아 posix로 정규화한다. 심볼릭 링크·정션은 거부하고, **일반 파일이 아닌 것**(FIFO·소켓·장치)도 거부한다 — 열면 블록되어 멈춘다.
- DB 파일은 `os.replace` 하지 않는다(Windows 잠금). 연결은 항상 닫는다.
- 파이프·리다이렉션에 쓸 때는 `--json`을 쓰고, 인자에 `&`·`^`·따옴표가 섞이면 런처(`.cmd`) 대신 `python bin/mem-intake …`를 직접 부르는 편이 안전하다.

## `doctor`가 FAIL일 때

```bash
mem-intake doctor --root . --verbose
mem-intake verify-chain --root . --json     # 첫 bad seq
mem-intake doctor --root . --fix-fts        # FTS만 재구축(유일한 파괴적 동작)
```

`docs/RUNBOOK.md`의 5분 절차를 따른다.
