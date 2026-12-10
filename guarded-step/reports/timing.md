# 단계당 오버헤드 측정

측정: `python -m guarded_step run --timing --json` 의 `timings_ms.overhead_total`
(하위 도구 호출 합계, 자식 실행 시간 제외). 회차: 경로별 50회, 2026-12-11.

측정 환경: Linux x86_64 컨테이너, Python 3.12.16, 로컬 디스크.
판단 기준(plan §4.1): **p95 ≤ 3000 ms**.

<!-- timing:start -->
| OS | 경로 | n | overhead p50 (ms) | overhead p95 (ms) | total p95 (ms) |
|---|---|---|---:|---:|---:|
| linux | OK | 50 | 846 | 1028 | 2056 |
| linux | HELD | 50 | 157 | 179 | 358 |
| linux | FAILED | 50 | 864 | 1048 | 2096 |
<!-- timing:end -->

- OK/FAILED 는 P1(2회) + P2 + P4(자식 제외) + P5(2~3회)의 파이썬 기동이다.
- HELD 는 P1의 `circuit-guard run --dry-run` 1회뿐이라 0.2초 안쪽이다.
- Windows 는 이 작업 환경에 없어 **측정하지 못했다**. 같은 명령으로 CI
  `windows-latest` 에서 재측정해 위 표에 행을 추가해야 한다. p95가 3000 ms를
  넘으면 plan §4.1 순서(`precheck: false` → `cooldown: null`)로 줄인 뒤 재측정한다.
