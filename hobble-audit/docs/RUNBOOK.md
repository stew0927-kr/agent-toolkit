# RUNBOOK — 게이트가 BLOCK일 때

`hobble-audit gate`가 `20`(BLOCK)을 냈다면 이유 코드를 위에서부터 처리한다.

## 1. 원장이 의심스러울 때 (`G009`, `G017`, `G018`, `G019`, `G021`, `G024`)

```bash
hobble-audit --db .hobble/ledger.db export-ledger --out .hobble/ledger.jsonl --verify
hobble-audit --db .hobble/ledger.db doctor --verbose
```

- `G009`(체인 깨짐): `export-ledger --verify`가 실패한다. 백업에서 복원하거나, 원장을
  새로 `init`하고 `scan`/`decide`를 다시 남긴다. 자동 복구는 없다.
- `G017`(다이제스트 불일치): 결정 행이 감사 기록과 다르다. 누군가 원장을 직접 고쳤다는
  뜻이므로 백업과 대조한다.
- `G018`(delta 불일치): `eval_delta_json`이 저장된 before/after 재계산과 다르다.
  `decide remove`를 다시 실행해 정규화 JSON을 새로 만든다.
- `G019`(동일 측정): before와 after가 같은 파일이거나 `sha256`·지표 값이 같다. **다시 측정**한다.
- `G021`(head 불일치): `--expect-head`와 원장 머리가 다르거나 머리가 없다(감사 0행).
  마지막 행 삭제·DB 교체를 의심한다. `export-ledger --head-file`로 보관한 값과 대조한다.
- `G024`(partial): 원장이 10,000행을 넘어 최근 구간만 검증했다. `--full-chain`으로
  전체를 검증하거나 `--expect-head`를 함께 쓴다.

## 2. 판정 대기 (`G001`, `G002`, `G006`, `G014`)

```bash
hobble-audit scan --root .                       # 최신 후보 확인
hobble-audit report --format md --out report.md  # 사람이 읽을 목록
hobble-audit decide <finding_id> --action keep|measure|defer --reason "..."
```

- `keep`: 경계·가드·실제로 필요한 규칙이다. 사유를 8자 이상 쓴다.
- `measure`: 아직 판단할 수 없다. `evidence`/eval로 채운 뒤 다시 결정한다.
- `defer --until YYYY-MM-DD`: **UTC 날짜**다. 그날의 끝(23:59:59.999Z)까지 유효하다.

## 3. 제거 (`G003`, `G004`, `G005`)

```bash
hobble-audit decide <id> --action remove --reason "..." \
  --eval-before before.json --eval-after after.json
```

- `G003`: eval이 없다. **우회 플래그는 없다.** 두 측정을 만든다.
- `G004`: 측정이 `regressed`/`incomparable`다. `measure`로 되돌리고 더 나은 변경을 한 뒤
  다시 `remove`한다.
- `G005`: 결정은 정상인데 파일에 후보가 남아 있다. 실제로 규칙을 지운 뒤 `scan`한다.

## 4. 스캔 범위 (`G010`, `G011`, `G012`, `G020`, `G022`, `G023`)

```bash
hobble-audit scan --root . --verbose       # 건너뛴 파일·이유
cat .hobbleignore                          # ignore가 표면을 가리고 있지 않은가
```

- `G012`: 크기·인코딩·깊이·개수·`unparsed`·유사도 쌍 예산 때문에 건너뛴 것이 있다.
  `--max-*`로 상한을 올리거나, 해당 파일을 고친다.
- `G022`/`G023`: `.hobbleignore`가 바뀌었거나 표면의 절반 이상을 가렸다. 의도한 변경인지
  리뷰하고 다시 `scan`한다.
- `G020`: 부분 스캔(`--scope`)이라 나머지를 판정하지 않았다. 루트 전체로 다시 스캔한다.

## 5. `--strict`가 켜져 있을 때

`--strict`는 엄격함만 올린다(느슨해지는 경로는 없다). 위 `G002/G005/G006/G012/G020/
G022/G023/G024/G025/G026/G027`가 BLOCK이 되므로, CI에서는 먼저 기본 모드로 통과시킨 뒤 strict로 승격한다.

- `G025`(표면 0개): `--root`가 하네스 루트가 아니다. 경로를 고친다.
- `G026`(결정 없이 사라진 high): 파일이 바뀌어 후보가 사라졌다. `keep`으로 되돌리거나
  `remove`+eval로 정식 제거한다.
- `G027`(규칙 오버라이드): `<root>/rules/patterns.json`이 탐지 범위를 바꿨다. 배포 규칙과 대조한다.

## 6. 원장을 옮겨야 할 때

원장 1개 = 루트 1개다. 다른 루트/다른 위치로 옮기려면:

```bash
hobble-audit --db old.db export-ledger --out ledger.jsonl --verify
hobble-audit --db new.db init --root /new/root
# 결정·측정은 사람이 다시 남긴다(자동 import는 범위 밖 — README §18.2 참고)
```
