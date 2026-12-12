# RUNBOOK

「린트가 막았다 / 드리프트가 났다 / 원장이 이상하다」 때 이 순서대로 봅니다.
원칙: **원본을 고치지 않고**, 무엇이 왜 막혔는지 먼저 확인합니다.

## 1. export·bundle이 막혔다 (`DSS-P001`)

```bash
python3 -m duet_skill_sync lint --json
```

1. `summary.errors`가 0이 아니면 `findings`에서 `severity=error`를 봅니다.
2. 각 항목의 `fix`를 읽고 **원본**을 고칩니다(`--out` 산출물이 아니라 소스).
3. 정당한 예외면 유예를 씁니다 — `duet.yaml lint.waivers` 또는 `<!-- dss-waive ... -->`.
   `DSS-L007`·`DSS-L016`은 유예할 수 없습니다(`DSS-P003`).
4. 정말 지금 뽑아야 하면 `--lint-gate off`로 한 번만. 그 사실은 `exports.blocked`·감사에 남습니다.

## 2. 「린트가 안 잡는데 export가 막힌다」

- `lint`는 대상별 예산을 보지 않습니다. `export`는 **대상별 상한**을 봅니다(`DSS-P002`).
- 메시지에 실제값과 상한이 있습니다. 소스를 줄이거나 `--max-chars`를 올립니다(올린 값은 `exports.chars`에 남음).
- 본문에 제어문자가 있으면 `DSS-P004`입니다. 원인 파일을 고치거나, 명시적으로 `--strip-controls`.

## 3. 드리프트가 났다 (`changed`)

```bash
python3 -m duet_skill_sync drift --format text
python3 -m duet_skill_sync drift --json | python3 -m json.tool | head -40
```

1. `changed`의 `detail.changed_files`로 **어느 원본**이 바뀌었는지 봅니다.
2. 제품에 붙여넣은 내용을 다시 만들려면 그 단위를 다시 `export`합니다.
   ```bash
   python3 -m duet_skill_sync export --target claude-ai --skill <이름>
   ```
3. `orphaned`는 원본 스킬/채널이 사라진 것입니다. 제품 쪽 스킬을 지울지는 **사람이 판단**합니다.
4. `untracked`는 한 번도 export하지 않은 단위입니다(`DSS-W004` 아님 — 정상 신호).

## 4. 「원장이 없다 / 다르다」

| 코드 | 뜻 | 조치 |
|---|---|---|
| `DSS-D001` | 원장 없음 | `duet-skill-sync init` |
| `DSS-D007` | 원장의 루트가 다름 | `--db`를 새로 지정(루트 1개 = 원장 1개) |
| `DSS-D004` | 감사 체인 손상 | `status`로 `chain.head` 확인, 백업 복원 |
| `DSS-D002` | 원장 스키마가 미래 | 최신 도구로 올리기 |
| `DSS-D003` | 우리 원장이 아님 | `--db` 분리 |
| `DSS-D008` | 원장 손상 | 백업 복원 또는 새 원장 |

체인은 **서명이 아닙니다.** `status`의 `chain.head` 값을 저장소 밖(메모·PR 코멘트)에 적어 두면
DB 전체를 다시 쓰는 공격까지 잡을 수 있습니다.

## 5. 「같은 입력인데 결과가 다르다」

- `--now`를 고정했는지 확인합니다. `--no-timestamp`면 본문·매니페스트·리포트에서 시각이 빠집니다.
- 규칙 팩이 바뀌면 `rulepack_hash`가 바뀌고 린트 결과가 달라질 수 있습니다(`RP13`).
- 정책(`--set`)이 다르면 `policy_hash`가 다릅니다. `status`에서 hash를 비교하세요.

## 6. 「느리다 / 멈춘다」

- `DSS-P005`: 파일별 스캔 예산(기본 2초)을 넘었습니다. 규칙 팩의 정규식을 의심합니다(`--rules`).
- 큰 파일·많은 파일은 `partial=true`로 계상되고 계속 진행합니다. `summary.skipped`를 보세요.
- 원장 잠금(`DSS-D005`)은 동시 실행입니다. `busy_timeout` 5초 + 재시도 3회 뒤에도 잠겨 있으면 한쪽을 끝내고 다시 돌립니다.

## 7. 「묶음 디렉터리를 못 쓴다」 (`DSS-P006`)

`--out` 디렉터리에 `bundle.json`이 없는데 파일이 있습니다. 이 도구는 **사람 파일을 지우지 않습니다.**
다른 `--out`을 쓰거나, 디렉터리를 비운 뒤 다시 실행하세요. `--force`도 이 규칙을 바꾸지 않습니다.

## 8. 정기 점검

```bash
python3 -m duet_skill_sync doctor --json     # FAIL 0 이어야 한다
python3 -m duet_skill_sync selftest --json   # S01~S12 PASS
python3 -m duet_skill_sync status
```

`doctor` D13은 **원장 안에 비밀값 패턴이 없는지**를 봅니다. 여기서 FAIL이 나면
`lint_findings.preview`·`waivers.reason`에 값이 새어 들어간 것이므로 그 행을 만든 입력을 고칩니다
(원장 행은 append-only라 지울 수 없습니다 — 새 원장을 만드는 것이 답입니다).
