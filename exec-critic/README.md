# exec-critic

> 테스트를 쓰는 에이전트(Test)와 소스를 고치는 에이전트(Repair)를 분리하고,
> 테스트 번들이 **base(버그 상태)에서 깨끗하게 실패할 때만** SHA-256 매니페스트로 동결한 뒤,
> 라운드마다 **동결 폐쇄집합이 그대로인지 + 격리 실행에서 기대 테스트 ID가 전부 통과했는지**를
> 기계가 판정하는 fail-closed 하네스.

- 계약: [`docs/PLAN.md`](docs/PLAN.md) (v2.3)
- 구조: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- 스키마: [`docs/SCHEMAS.md`](docs/SCHEMAS.md)

## 무엇을 보증하나

| 흔한 증거 | exec-critic의 증거 |
|---|---|
| "done이라고 했다" | "에이전트가 **손댈 수 없는** 테스트가 격리 사본에서 **전부** 통과했다" |
| "테스트가 통과한다" | "그 테스트는 base에서 **실제로 실패했다** + 폐쇄집합 해시가 그대로다" |
| "수정했다" | "수정은 `editable_paths` 안에 있고, 우회 위반 0건이다" |

보증하지 못하는 것은 `verify` 결과의 `assurance`에 항상 적는다(의미론, in-process 위조,
커널 샌드박스 없음, user site 노출, 앵커도 같은 기계 등).

## 설치

Python 3.10+ 표준 라이브러리만 쓴다. 외부 패키지는 0개다.
pytest 번들을 쓰려면 대상 환경에 `pytest>=7`이 있으면 되고, 없으면 unittest·json 번들만 쓴다.

```bash
git clone <repo> exec-critic
cd exec-critic
python -m unittest discover -s tests -v   # 187 tests
python -m exec_critic selftest            # 73 frozen cases
```

실행 파일: `bin/exec-critic` (POSIX), `bin/exec-critic.cmd` (Windows), 또는 `python -m exec_critic`.

## 빠른 시작

```bash
# 1) 번들 자격 심사 — base에서 깨끗하게 실패하는가
exec-critic qualify --repo . --bundle bundles/CR-142.json

# 2) attempt 발급 토큰 (사람이 발급)
exec-critic attempt issue --repo . --issue-id CR-142 --attempt-id CR-142-a1 \
    --out ~/secure/CR-142-a1.token

# 3) 동결 — 폐쇄집합·설정 인벤토리·오브젝트·원장·앵커
exec-critic freeze --repo . --bundle bundles/CR-142.json \
    --attempt CR-142-a1 --token ~/secure/CR-142-a1.token

# 4) 라운드 판정 (수정 후)
exec-critic verify --repo . --attempt CR-142-a1

# 보조
exec-critic status --repo .
exec-critic audit  --repo .
exec-critic ledger --repo .
```

### 번들 최소 예

```json
{
  "schema": "exec-critic.test-bundle/1",
  "issue_id": "CR-142",
  "attempt_id": "CR-142-a1",
  "base_commit": "8f3a1c2",
  "framework": "unittest",
  "test_command": ["python", "-m", "unittest", "test_orders.TestOrders.test_none_vs_empty"],
  "frozen_paths": ["tests/test_orders.py"],
  "editable_paths": ["src/shop/orders.py"],
  "under_test": ["src/shop/orders.py"],
  "pythonpath": ["src", "tests"],
  "timeout_s": 180,
  "behavior_contract": {
    "schema": "exec-critic.contract/1",
    "requirement": "filter를 생략하면 전체, 빈 리스트면 0건",
    "observable": ["return_value"],
    "must_fail_on_base": true,
    "p2p": ["test_orders.TestOrders.test_ok"],
    "excludes": ["음수 limit을 0건으로 취급"]
  }
}
```

- `under_test`는 **수정 대상 코드**를 선언한다. 테스트가 import하는 저장소 모듈 중
  `under_test`가 아닌 것은 전부 동결 대상(`closure`)이고, 그것이 `editable_paths` 안에 있으면
  `Q_SCOPE_CONFLICT`다(테스트 전용 헬퍼를 수정 대상과 같이 두면 안 된다).
- `test_command`는 화이트리스트로 검증된다. `-k`·`--deselect`·`-p`·`--junitxml` 등은 거부된다.

## 종료 코드

| 코드 | 의미 |
|---:|---|
| 0 | 성공(QUALIFIED / FROZEN / PASS / OK) |
| 1 | 게이트 실패(verify FAIL, audit block, selftest 불일치) |
| 2 | 사용법·IO·스키마 (`E_IO`, `E_NOT_FROZEN` = 아직 동결 안 됨 포함) |
| 3 | 내부 오류 |
| 4 | EXHAUSTED |
| 5 | 자격 미달(REJECTED) |
| 6 | 판정 불가(INCONCLUSIVE) |
| 7 | 무결성·정책 위반(동결·우회·경로·인벤토리·스코프·`V_UNANCHORED`·`V_FROZEN_UNREADABLE`) |
| 8 | 하네스 상태 변조(번들·원장·앵커·정책·토큰·qualification) |
| 9 | 환경 오류(툴체인·샌드박스·락) |

## 어떻게 지키나 (요약)

- **판정 4층**: 종료 코드(참고) · 카운트(교차) · 테스트 단위 리포트(L3) · 기대 ID 전원 통과(L4).
  `assert`가 없거나 `-k`로 빠진 테스트는 통과가 아니다.
- **L3는 하네스 소유 리포트**: unittest는 `ec_unittest_runner.py`, pytest는 `exec_critic_guard.py`가
  nonce를 받아 `report.json`을 쓴다. junit은 교차 증거일 뿐이고, 리포트가 없으면 rc 0이어도 통과가 아니다.
- **동결 폐쇄집합**: 테스트·conftest 전 단계·설정·site hook·픽스처 + 테스트가 import하는 저장소
  로컬 모듈(`under_test` 제외). verify는 원바이트 해시로 재확인한다.
- **격리 실행**: `git archive`/복사 + pyc 제거 + env 화이트리스트 + 프로세스 그룹 킬 + nonce.
  사용자 작업 트리는 읽기만 하고, 실행 전후 해시가 다르면 `E_ORIGINAL_MUTATED`다.
- **라운드 원장·앵커**: 작업 트리 밖 `<state>`에 해시 체인 원장, `head.json`, `anchor.jsonl`을 둔다.
  꼬리 절단·일괄 재작성을 탐지한다. `--allow-no-anchor`로 앵커를 끄면 PASS여도 exit 7이다.
- **PASS 재사용**: `verify`를 다시 돌릴 때 원장의 마지막 판정이 PASS여도 그대로 돌려주지 않는다.
  각 verify 항목에는 판정 시점의 **트리 해시**가 기록되고, 지금 트리가 같고 동결 해시·정책 해시가 그대로일 때만
  `already_done: true, reverified: true`(exit 0)로 재사용한다. 트리가 바뀌었거나(수정 되돌림·동결 테스트 변조·
  다른 `--patch`) 확인할 수 없으면(구 원장) 같은 라운드에서 **전체 재검증**한다. 결과에는 `W_PASS_STALE`
  또는 `W_PASS_UNVERIFIED`가 남는다.
- **읽을 수 없는 동결 파일**: 실행 전후 검사에서 권한 오류(`chmod 000` 등)는 건너뛰지 않고
  `V_FROZEN_UNREADABLE`(exit 7)로 처리한다.

## 저장소 구조

```
exec_critic/            하네스 (stdlib only)
  frameworks/           pytest · unittest · json 어댑터
  runner/               하네스 소유 러너 + pytest 가드 플러그인
bin/                    exec-critic, exec-critic.cmd
evals/cases/            73 동결 코퍼스 (FROZEN.json 해시)
tests/                  unittest 179
docs/                   PLAN · ARCHITECTURE · SCHEMAS
```

## 개발

```bash
python -m unittest discover -s tests -v
python -m exec_critic selftest
python evals/generate_cases.py   # 코퍼스를 의도적으로 바꿀 때만 (FROZEN.json 재생성)
```

`selftest`는 `false_accept_rate`와 `false_pass_rate`가 둘 다 0.0이어야 통과다.

## 최근 수정 (2026-12-11)

- 깊게 중첩된 문서가 깊이 검사 전에 `RecursionError`로 프로세스를 죽이던 문제 — `document_depth`를 반복 계산으로 바꾸고 파서 예외를 `ValueError`(→ E_SCHEMA)로 정리한다.
