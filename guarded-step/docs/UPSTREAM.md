# UPSTREAM — 하위 도구에서 확인한 동작과 이 어댑터의 우회

"기존 13개 도구 무수정" 계약 때문에 여기서 고치지 않은 것들이다. 각 항목은
재현 절차와, 그 동작에 기대는 guarded-step 코드 위치를 적는다.

## 사실 1 — `run-journal fail --retryable` 은 시도를 소모한다

`run_journal/journal.py` `fail()`:

```python
if retryable:
    if int(row["attempt"]) < int(row["max_attempts"]):
        create_retry = True
    else:
        target = "DEAD_LETTER"
```

재현:

```bash
cd run-journal
PYTHONPATH=. python -m run_journal --db /tmp/j.db start --run r --steps s
PYTHONPATH=. python -m run_journal --db /tmp/j.db step --run r --step s --key gs:r/s \
    --ttl 60 --max-attempts 3 --token-out /tmp/tok
PYTHONPATH=. python -m run_journal --db /tmp/j.db fail --run r --step s \
    --token "$(cat /tmp/tok)" --effect none --retryable
# → generation 2 PENDING (attempt 2)
```

**guarded-step의 대응**: HELD(20)는 `fail --effect none --retryable` 로 시도를
1회 쓴다. 그래서 `max_attempts` 기본값이 3이고, P1 사전 조회가 장기 장애를
원장 접촉 없이 걸러 시도를 아예 쓰지 않는다(`runner.py` P1).

## 사실 2 — 열린 intent 가 있으면 `fail --effect none` 이 VOID만 하고 재시도 세대를 만들지 않는다

같은 `fail()` 의 R-1 분기:

```python
if create_retry and intent_state in ("INTENT", "CONFIRMED"):
    create_retry = False       # 이미 열린 예약으로 새 세대를 만들면 또 보낸다
```

그런데 `intent_state` 는 함수 앞부분에서 읽은 값이라, `--effect none` 이 방금
`VOID` 로 바꿔도 여전히 `"INTENT"` 다. 결과: 단계는 FAILED로 남고 같은 키의 다음
`step` 은 **exit 2**("step FAILED")다.

재현:

```bash
PYTHONPATH=. python -m run_journal --db /tmp/j2.db start --run r --steps s
T=$(PYTHONPATH=. python -m run_journal --db /tmp/j2.db --json step --run r --step s \
     --key gs:r/s --ttl 60 --token-out /tmp/t2 | python -c 'import json,sys;print(json.load(sys.stdin)["lease_token"])')
PYTHONPATH=. python -m run_journal --db /tmp/j2.db intent --run r --step s --token "$T" --external-key gs/r/s
PYTHONPATH=. python -m run_journal --db /tmp/j2.db fail --run r --step s --token "$T" --effect none --retryable
PYTHONPATH=. python -m run_journal --db /tmp/j2.db step --run r --step s --key gs:r/s --ttl 60
# → exit 2, "step FAILED" (새 세대 없음)
```

설계서의 "intent 예약 → circuit-guard run" 순서였다면 서킷 경쟁(3·4)에서 이
경로를 타 단계가 영구 FAILED가 된다. **guarded-step은 intent 예약을
circuit-guard의 자식(shim) 안으로 옮겼다**(`guarded_step/shim.py`). circuit-guard가
자식을 띄우지 않으면 intent가 없으므로 `fail --retryable` 이 정상적으로 다음
세대를 만든다. 회귀 감시: `test_runner_fake.EdgeCases.test_e01_circuit_race_held_no_child`,
`test_integration_real.EdgeCases.test_e01_circuit_opened_between_precheck_and_run`.

## 사실 3 — `run-journal doctor` 는 손상이 있어도 exit 0 이다

`--json doctor` 는 `"ok": false` 를 출력하지만 종료 코드는 0이다. 그래서
guarded-step D08은 exit code가 아니라 `ok` 필드를 본다(`doctor.py`).

## 사실 4 — `journal.db` 만 지우면 `start` 가 체인을 새로 쓴다

앵커는 남아 있어도 `start` 는 `W014` 경고와 함께 새 체인을 받아들인다
(`resumed: false, created: true`). 그래서 통합 ⑤b는 2가 아니라 40(예산 원장이
`BC-D005`/`idempotent_hit` 로 막음)으로 끝난다. `test_integration_real.ScenarioA.test_s5b_journal_db_only_lost`.

## 사실 5 — 예약 한 건의 상태를 묻는 budgetctl CLI 가 없다

`status --json` 은 예약 **수**(`{"reserved": n, "settled": n}`)만 준다. 그래서
통합 테스트는 `status` 의 수와 `drift --job` 의 `total_actual_nano` 로 단언한다.
단건 상태 CLI가 생기면 `test_integration_real.ScenarioA.test_s1_success` 를
더 강하게 바꿀 수 있다.

## 사실 6 — circuit-guard 브레이커 키 이름

`breakers.<name>` 의 임계값 키는 `failure_rate`, `minimum_calls`,
`window: {kind, size, min_calls}` 다. `window.min_calls` 는 `size` 이하여야 하고
(`CG-E108`), 실제 판정은 `minimum_calls` 를 쓴다. 통합 ②의 픽스처가 이 조합을
쓴다(`tests/test_integration_real.py`).

## 사실 7 — stream-guard fingerprint

`request_fingerprint(method, url, body)` = `sha256(method + "\n" + url + "\n" +
sha256(body))`. 요청 본문(`data_file`)이 바뀌면 `--resume` 이 `SG-S005`(exit 7)로
거부된다. `stream_guard/store.py`.

## 사실 8 — stream-guard run-id 정규식

`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` 이고 `CON`·`NUL` 같은 Windows 예약 이름을
거부한다(`stream_guard/store.py`). guarded-step은 `<run>.<step>` 이 64자를 넘으면
설정 단계에서 `GS-U013` 으로 멈춘다.

## 사실 9 — 앵커 파일 손상의 두 얼굴

`journal.anchor` 를 **JSON이 아닌 문자열**로 덮으면 run-journal은 "stale"로 보고
`W016` 경고와 함께 앵커를 다시 쓴다(`doctor` ok=true). 해시만 틀리게(유효 JSON,
`hash` 값 변조) 하면 "rewritten"(`RJ-E406`)으로 `doctor` ok=false 가 된다.
그래서 F12 테스트는 해시를 변조한다(`test_integration_real.EdgeReal.test_f12_journal_anchor_tampered`).
