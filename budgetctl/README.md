# budgetctl

SQLite WAL + 정수 나노달러(`1 USD = 1,000,000,000 nanoUSD`) 기반의 AI 호출 예산 원장 및 게이트입니다.

## 기능
- **원자적 `BEGIN IMMEDIATE` 예약·정산**: 동시 호출에서도 예약(`reserved`)·정산(`settled`)·무효(`void`) 3단계로 예산 초과를 차단합니다.
- **정수 나노달러 금액 모델**: `float`·단위 없는 `int`를 거절하고, `Decimal`/`str`만 받아 부동소수점 오차를 없앱니다.
- **다중 스코프·창**: `global` / `job` / `model` / `session` × `day` / `month` / `rolling` / `total` (금액 및 호출 횟수 상한).
- **만료 회수(`reap`)·연속 실패 쿨다운·킬 스위치·`drift` p50/p90·타 도구 DB 보호(`application_id=0x42554354`)**.

## 실행
```bash
PYTHONPATH=. python -m budgetctl selftest
PYTHONPATH=. python -m budgetctl doctor
PYTHONPATH=. python -m unittest discover -s tests
```
