# 동결 평가셋 (frozen eval set)

이 디렉터리는 merge-gate가 **테스트 통과와 머지 가능성을 구분하는지** 측정하는 20개의 과거 케이스입니다.

- `cases/<id>/case.json` — 제목, diff, 설정, 테스트/격리 기록, 기대 verdict와 기대 코드
- `cases/<id>/change.diff` — 그 시점의 unified diff
- `cases/<id>/DONE.md`, `evidence/` — 완료 선언·증빙 픽스처
- `cases/<id>/src/**` — diff 내용 검증(인코딩·크기)용 파일 픽스처
- `FROZEN.json` — 각 케이스 파일의 sha256. 평가 전에 검사해 변조를 `EVAL_SET_MODIFIED`로 드러냅니다.

## 규칙

1. **기대값을 고쳐 통과율을 올리지 않습니다.** 오탐이 확인되면 도구를 고치고, 새 현상은 케이스를 **추가**합니다.
2. 케이스를 추가·수정하면 `python -m merge_gate eval --freeze`로 `FROZEN.json`을 갱신하고, 변경 사유를 커밋 메시지에 남깁니다.
3. `tests`와 `isolation`은 그 시점 CI가 남긴 기록을 동결한 것입니다. diff와 완료 기준은 평가 때 실제로 다시 계산합니다.

## 현재 분포

| 기대 verdict | 케이스 |
|---|---|
| PASS | c01, c02, c03, c19, c20 |
| WARN | c04, c05, c06, c13, c14, c15, c16, c18 |
| BLOCK | c07, c08, c09, c10, c11, c12, c17 |

실측: `tests_passed_rate=0.95` vs `merge_ready_rate=0.40` — 테스트만 통과한 변경 55%가 머지 준비 상태가 아니었습니다. `false_pass_rate=0.0`.
