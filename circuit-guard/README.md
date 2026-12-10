# circuit-guard 🛡️

**"이번엔 실패했나, 아니면 부르지도 않았나?"**

cron은 5분마다 새 프로세스로 뜹니다. 프로세스 안에 든 서킷은 아무것도 기억하지 못하고, 다운스트림이
죽어 있어도 매번 다시 두드립니다. circuit-guard는 외부 호출을
**타임아웃 → 벌크헤드 → 서킷 브레이커 → 재시도(백오프+지터)** 순서로 감싸고,
서킷 상태를 **SQLite에 영속화**해 프로세스가 바뀌어도 같은 판정을 이어 갑니다.

파이썬 3.10+ 표준 라이브러리만 씁니다. 설치·의존성·네트워크가 없습니다.

## 30초 시작

```bash
cd repos/circuit-guard

# 기존 스크립트를 그대로 감싼다 (코드 수정 0)
./bin/circuit-guard run --name rss_feed_a --timeout 10 --max-elapsed 30 \
    -- python fetch.py --date 2026-12-05
echo $?     # 0 성공 / 2 실패 / 3 서킷 열림(안 부름) / 4 벌크헤드 / 5 타임아웃 / 6 판정 불가
```

```python
from circuit_guard import Guard, RetryPolicy

with Guard.open("guard.json") as guard:
    res = guard.invoke(fetch_json, url, name="rss_feed_a",
                       retry=RetryPolicy(max_attempts=2, idempotent=True))
    if res.outcome.value == "rejected_open":
        print("부르지 않았다 —", res.retry_after, "초 뒤 재개")
```

## 판정은 종료 코드로 구분된다

| 코드 | 뜻 | cron이 할 일 |
|---|---|---|
| 0 | 성공(또는 4xx 무시) | 다음 주기 |
| 2 | 호출 실패(재시도 소진·자식 비정상) | **실패로 센다** |
| 5 | 타임아웃·예산 소진 | **실패로 센다** |
| 3 | 서킷 열림 — **부르지 않음** | 보류(다음 주기) |
| 4 | 벌크헤드 가득 — **부르지 않음** | 보류 |
| 6 | 판정 불가 — **호출 여부·결과 미확정** | 보류, `called`면 중복 확인 후 재개 |

`exit 3·4·6`은 장애 건수가 아닙니다. 그래서 "실패 0건 / 보류 12건"을 정직하게 보고할 수 있습니다.

> **재시도 중 회로가 열려 멈춘 실행은 3이 아니라 2/5로 나갑니다.** 이미 다운스트림을 불렀기 때문입니다
> (`reason="stopped_by_open"`, `warnings=["CG-W019"]`).

## cron 패턴

```bash
ok=0; failed=0; held=0
for url in "${URLS[@]}"; do
  circuit-guard run --name "rss_${url##*/}" --timeout 10 --max-elapsed 25 \
      --retry 2 --idempotent -- python fetch.py "$url"
  case $? in
    0) ok=$((ok+1)) ;;
    2|5) failed=$((failed+1)) ;;
    3|4|6) held=$((held+1)) ;;
    *) failed=$((failed+1)) ;;
  esac
done
echo "ok=$ok failed=$failed held=$held"
```

`held`가 연속으로 늘면 서킷이 열려 있다는 뜻입니다. `circuit-guard status`로 이유를 봅니다.

## 상태 보기

```
$ circuit-guard status
NAME        STATE   CALLS  FAIL  SLOW  FAIL%  SLOW%  OPEN-FOR  TRIPS  LAST
fetch_api   open       20    11     9  55.0%  45.0%     27.4s      2   failure 6.02s
rss_feed_a  closed     12     1     0   8.3%   0.0%         -      0   success 0.31s
```

```
circuit-guard events fetch_api        # 왜 열렸는지 시간순
circuit-guard trip fetch_api --duration 300 --reason "점검"
circuit-guard reset fetch_api
circuit-guard doctor --fix            # 만료 lease/probe 정리, 무결성
circuit-guard selftest                # 내장 40 시나리오
```

## 설정 (JSON)

```json
{
  "version": 1,
  "storage": {"path": null, "busy_timeout_ms": 5000},
  "defaults": {"timeout": 10.0, "slow_after": 5.0, "max_elapsed": 30.0},
  "breakers": {
    "gmail_api": {"failure_rate": 0.5, "slow_rate": 0.5, "slow_after": 3.0,
                   "window": {"kind": "count", "size": 20}, "timeout": 10.0},
    "lms_cdp":   {"window": {"kind": "time", "size": 120}, "slow_after": 20.0, "timeout": 30.0}
  },
  "bulkheads": {"gmail_api": {"limit": 2, "queue": 1}}
}
```

우선순위: **플래그 > `CIRCUIT_GUARD_DB` > 설정(이름별) > 설정(defaults) > 내장 기본값**.
모르는 키는 오류입니다(오타 방지, `CG-E101`).

## 보증하지 못하는 것 (= 정직한 구멍)

| 한계 | 내용 | 완화 |
|---|---|---|
| **soft 타임아웃** | 인프로세스 타임아웃은 호출자를 풀어줄 뿐 스레드를 죽이지 못한다. 슬롯은 작업이 끝날 때까지 쥔다 | 하드가 필요하면 `run`(프로세스 킬). `status`의 `stuck`으로 보인다 |
| **DNS** | `getaddrinfo`에 timeout이 없다 | 호출자는 데드라인에 돌아온다. `run`만 완전히 끊는다 |
| **소켓 타임아웃** | `urlopen(timeout)`은 연산별 상한이다(0.4초마다 1B → 1.21초에 "성공") | `Deadline` + `http_adapter.http_get` |
| **다중 호스트** | SQLite는 한 호스트 안에서만 일관적 | 범위 밖(v2 Redis) |
| **부작용 중복** | 재시도는 멱등일 때만 안전 | `max_attempts>1`에 `--idempotent` 강제 |
| **429** | "지금 과하다"는 신호일 뿐 부작용 여부는 모른다 | 멱등 선언 + `Retry-After` 준수 |
| **네트워크 FS** | WAL은 NFS/SMB에서 잠금이 깨질 수 있다 | `doctor` 경고, 로컬 디스크만 |
| **lease 반납 시점** | lease 모드는 반납을 `task.complete` **직전**(함수 반환 시)에 한다. 완료 직후의 다음 호출이 `bulkhead_full`로 새지 않게 하려는 의도된 맞바꿈이며, 그 짧은 창에는 프로세스 간 실행 수가 상한을 아주 조금 넘을 수 있다(G-3) | lease는 `count` 상한이 아니라 "폭주 방지"로 보고, 엄격한 상한은 워커 프로세스 수로 관리 |
| **버려진 half-open 프로브** | 프로브 도중 워커가 죽으면 만료 sweep이 실패로 집계해 열림 시간이 늘어난다(최대 600초)(G-4) | `trip_count`·이벤트로 확인하고 `reset`으로 되돌린다 |
| **capture 메모리** | `--capture`는 자식 출력을 전부 받은 뒤 64KB로 자른다. 수 GB를 뿜는 자식이면 그 전에 메모리가 늘어난다(CIG-07) | 큰 출력은 자식이 직접 파일로 쓰게 하고 capture를 쓰지 않는다 |

## 명령

```
run | status | list | trip | reset | disable | enable | events
doctor | bench | selftest | export | prune | config show|validate
```

`--json`은 정규 JSON(키 정렬·float 6자리)을 stdout에만 씁니다. 진단은 stderr.
`run`은 기본적으로 자식의 stdout/stderr를 그대로 흘려보냅니다(`--quiet-child`로 끔, `--json`일 때는
JSON 순도를 위해 자동으로 끔). `--timeout`만 주고 `--slow-after`를 생략하면 slow 임계값이
`timeout/2`로 따라가며 `CG-W103`을 남깁니다. `prune --older-than`은 음수를 거부하고,
`0`(전부 삭제)은 `--yes`가 있어야 실행합니다. 사용법 오류는 이 도구의 계약대로 **exit 1**입니다.
`python -m circuit_guard`도 같습니다.

## 개발

```bash
python3 -m unittest discover -s tests -t . -v     # 182 tests
./bin/circuit-guard selftest                      # 40/40
./bin/circuit-guard bench --store sqlite --calls 2000
```

- Python 3.10/3.12, Linux/Windows. `assert` 문 0, 외부 패키지 0.
- `Guard`는 `close()` 없이 버려져도 finalizer가 워커 풀을 닫고, 살아 있는 풀은 `atexit`에서 정리한다
  (`bulkhead.open_pool_count()`로 확인). `selftest`는 시나리오마다 만든 Guard를 닫으므로 40개를
  돌려도 스레드가 남지 않는다(감사 G-1/CIG-02).
- 계약·설계: `docs/PLAN.md`(v2.1), 구현 지도: `docs/ARCHITECTURE.md`.
- 시각판정은 `Clock` 주입(테스트는 `ManualClock`), 난수는 `random.Random(seed)`.

## 최근 수정 (2026-12-11)

- 설정의 `NaN`/`Infinity`를 거절한다. `json.load`는 이를 받아들이고 `NaN <= 0`이 False라 `"timeout": NaN`이 검증을 통과해 타임아웃·개방 시간이 무력화됐다.
