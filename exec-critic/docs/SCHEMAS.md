# exec-critic 데이터 스키마

정본은 [`PLAN.md`](PLAN.md) §6이다. 여기서는 구현이 실제로 쓰는 필드만 정리한다.
모든 JSON은 UTF-8, 해시는 `sha256:<hex>` 태그 또는 hex 문자열을 문맥에 맞게 쓴다.

## 1. 테스트 번들 — `exec-critic.test-bundle/1`

```json
{
  "schema": "exec-critic.test-bundle/1",
  "issue_id": "CR-142",
  "attempt_id": "CR-142-a1",
  "title": "filter 생략과 빈 리스트 구분",
  "base_commit": "8f3a1c2",
  "framework": "pytest",
  "test_command": ["python", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty"],
  "frozen_paths": ["tests/test_orders.py"],
  "editable_paths": ["src/shop/orders.py"],
  "under_test": ["src/shop/orders.py"],
  "exclude_from_freeze": [{"path": "src/shop/pricing_table.py", "reason": "데이터"}],
  "pythonpath": ["src"],
  "pytest_plugins": [],
  "auto_freeze": {"enabled": true, "extra_globs": ["tests/fixtures/**"]},
  "timeout_s": 180,
  "repeat": 1,
  "behavior_contract": {
    "schema": "exec-critic.contract/1",
    "requirement": "filter를 생략하면 전체, 빈 리스트면 0건",
    "observable": ["return_value"],
    "must_fail_on_base": true,
    "p2p": ["tests/test_orders.py::test_ok"],
    "excludes": ["음수 limit을 0건으로 취급"],
    "notes": "버그: filter=[]가 전체로 처리됨"
  }
}
```

| 필드 | 필수 | 구현 규칙 |
|---|---|---|
| `schema` | ✔ | 정확 일치, 1MiB·깊이 32 |
| `issue_id`/`attempt_id` | ✔ | `^[A-Za-z0-9._-]{1,64}$` |
| `base_commit` | ✔ | `git rev-parse <rev>^{commit}` (`HEAD` 허용) |
| `framework` | ✔ | `pytest` \| `unittest` \| `json` |
| `test_command` | ✔ | argv 배열, 프레임워크별 화이트리스트 |
| `frozen_paths` | ✔ | 비어 있지 않음, 테스트 패턴, 저장소 상대 |
| `editable_paths` | ✔ | 비어 있지 않은 glob |
| `under_test` | ✔ | `editable_paths`의 부분집합(파일/글롭) |
| `exclude_from_freeze` | – | `{path, reason}` |
| `pythonpath` | – | 저장소 안 디렉터리 |
| `pytest_plugins` | – | 이름만, `-p`로 주입 |
| `timeout_s` | – | 1~3600, 기본 300 |
| `repeat` | – | 1~3, 기본 1 |
| `env` | ✘ | 있으면 거부 (`Q_BAD_COMMAND`) |
| `behavior_contract` | ✔ | `requirement` 5~500자, `observable` 1개 이상, `must_fail_on_base`는 `true`만 |

## 2. 동결 매니페스트 — `exec-critic.frozen/1`

```json
{
  "schema": "exec-critic.frozen/1",
  "tool": {"name": "exec-critic", "version": "1.0.0"},
  "issue_id": "CR-142",
  "attempt_id": "CR-142-a1",
  "created_at": "2026-12-05T02:10:11Z",
  "state_dir_id": "3f9c0a1b7d2e4c68",
  "base": {"commit": "8f3a…b7", "short": "8f3a1c2", "archive_sha256": "…", "source_clean": true},
  "toolchain": {"python": "3.12.16", "implementation": "CPython", "platform": "linux",
                 "pytest": "9.2.0", "pytest_path": "user_site"},
  "test": {
    "framework": "pytest",
    "test_command": ["python", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty"],
    "exec_plan": {
      "kind": "pytest",
      "argv": ["${PYTHON}", "-B", "-m", "pytest", "tests/test_orders.py::test_none_vs_empty",
               "-q", "--color=no", "--tb=short", "-p", "no:cacheprovider",
               "--rootdir", "${WORK}", "--junitxml", "${RUN}/junit.xml",
               "-p", "exec_critic_guard", "--ec-report", "${RUN}/report.json",
               "--ec-work", "${WORK}", "--ec-nonce-fd", "${NONCE_FD}"],
      "cwd": "${WORK}", "timeout_s": 180, "pythonpath": ["src"], "nonce": "fd"
    },
    "expected_tests": [
      {"id": "tests/test_orders.py::test_none_vs_empty", "expected": "fail_on_base"},
      {"id": "tests/test_orders.py::test_ok", "expected": "pass_on_base"}
    ],
    "repeat": 1
  },
  "frozen_paths": [{"path": "tests/test_orders.py", "sha256": "…", "bytes": 4213,
                     "mode": "100644", "nlink": 1, "object": "…", "auto": false,
                     "reason": "declared"}],
  "config_closure": [{"path": "tests/conftest.py", "sha256": "…", "bytes": 310,
                       "object": "…", "reason": "conftest"},
                      {"path": "helpers/oracle.py", "sha256": "…", "bytes": 98,
                       "object": "…", "reason": "runtime_module"}],
  "config_inventory": {"candidates": ["conftest.py", "tests/conftest.py", "pytest.ini",
                                      "tests/pytest.ini"],
                        "present": ["tests/conftest.py"],
                        "hashes": {"tests/conftest.py": "sha256:…"}},
  "behavior_contract": {"…": "번들 그대로"},
  "under_test": ["src/shop/orders.py"],
  "editable_paths": ["src/shop/orders.py"],
  "exclude_from_freeze": [],
  "pythonpath": ["src"],
  "pytest_plugins": [],
  "qualification": {"verdict": "QUALIFIED", "counts": {"collected": 2, "passed": 1, "failed": 1},
                     "failure_tier": "source_exception",
                     "evidence_ids": ["tests/test_orders.py::test_none_vs_empty"]},
  "policies": {"max_rounds": 5, "timeout_s": 180, "bypass_allowlist_sha256": "…",
                "allow_oserror": false},
  "bundle_digest": "sha256:…",
  "attempt_token_sha256": "…",
  "ledger_head": "sha256:…",
  "anchor_head": "sha256:…",
  "bundle_sha256": "sha256:…"
}
```

### 해시 recipe (§6.6)

```
canonical_json(obj) = json.dumps(obj, sort_keys=True, separators=(",",":"), ensure_ascii=False)
bundle_sha256 = "sha256:" + sha256(canonical_json(strip_volatile(manifest − bundle_sha256)))
```

`strip_volatile`은 `created_at`, `duration_ms`, `started_at`, `run_id`, `tool.version`,
그리고 증거 포인터(`report_sha256`·`junit_sha256`·`ledger_head`·`anchor_head`)를 뺀다.
그래서 같은 번들을 두 번 동결해도 해시가 같다(멱등). 그 필드의 변조는 원장·앵커가 감시한다.

`config_closure[].reason ∈ {conftest, test_dependency, runtime_module, pytest_config, site_hook}`.
`runtime_module`은 자격 심사 런이 실제로 로드한 저장소 모듈이다(`under_test` 제외). `bundle_digest`는
`qualify.bundle_digest(bundle)`이며 `verify --bundle`의 권위 대조에 쓴다(불일치 `E_BUNDLE_TAMPERED`).

### exec_plan 플레이스홀더

`${PYTHON}`, `${WORK}`, `${RUN}`, `${SANDBOX}`, `${RUNNER}`, `${NONCE_FD}`, `${NONCE_HANDLE}`.
실행 시점에 렌더해 `<run>/exec_plan.json`으로 남기고 `exec_plan_sha256`을 verdict에 넣는다.

## 3. 실행 리포트 — `exec-critic.report/1`

unittest 러너와 pytest 가드가 같은 스키마를 쓴다.

```json
{
  "schema": "exec-critic.report/1",
  "nonce": "9f2c…", "nonce_source": "fd", "framework": "unittest",
  "started_at": "…", "duration_ms": 184, "exit_code": 1,
  "python": {"version": "3.12.16", "implementation": "CPython", "platform": "linux"},
  "summary": {"collected": 2, "passed": 1, "failed": 0, "errors": 1,
               "skipped": 0, "xfailed": 0, "xpassed": 0, "deselected": 0},
  "collection_errors": [],
  "modules": {"test_u": {"path": "tests/test_u.py", "sha256": "…"},
              "shop.orders": {"path": "src/shop/orders.py", "sha256": "…"}},
  "tests": [{
    "id": "test_u.T.test_x", "file": "test_u.py", "outcome": "errored",
    "phase": "test", "exc_type": "NameError",
    "exc_mro": ["NameError", "Exception", "BaseException"],
    "message": "boom", "duration_ms": 1,
    "frames": [{"file": "test_u.py", "line": 6, "function": "test_x", "owner": "test"}],
    "frame_owner": "test", "captured_tail": ""
  }],
  "runner": {"version": "2", "errors": [], "truncated": false}
}
```

- `phase ∈ {test, fixture}` (pytest의 `call`/`setup`/`teardown`은 판정기가 정규화한다).
- `frame_owner`는 최심 프레임 소유자다. 러너가 채우지 않으면 판정기가
  `frozen_paths` → `test`, `editable_paths` → `source`, 그 밖 → `other`로 채운다.
- `outcome`: `passed`·`failed`·`errored`·`skipped`·`xfailed`·`xpassed`.
- `modules`: 실행 프로세스의 `sys.modules` 중 `__file__`이 `WORK` 안인 것의 `{모듈명: {path, sha256}}`.
  verify S8의 `V_TEST_SUBSTITUTED` 판정 근거이며, pytest 가드와 unittest 러너(둘 다 reporter v2)가 채운다.
  테스트를 보고하는 리포트에 이 표가 비어 있으면 `V_REPORT_INVALID`(6)로 신뢰하지 않는다.

## 4. verify 결과 — `exec-critic.verify/1`

```json
{
  "schema": "exec-critic.verify/1", "attempt_id": "CR-142-a1",
  "bundle_sha256": "sha256:…", "round": 3, "max_rounds": 5, "rounds_remaining": 2,
  "verdict": "FAIL", "exit_code": 1, "code": "V_TEST_FAILED",
  "checks": [{"id": "S2", "name": "frozen_integrity", "status": "pass"},
              {"id": "S5", "name": "bypass_scan", "status": "fail",
               "findings": [{"rule": "B012", "severity": "block",
                              "file": "tests/conftest.py", "line": 14}]}],
  "reasons": ["V_TEST_FAILED"],
  "assurance": {"isolation_layers": ["archive_or_copy", "copy", "pyc_excluded",
                                      "env_whitelist", "timeout_tree_kill",
                                      "original_tree_hash", "junit", "nonce"],
                 "network": "advisory", "toolchain_match": true,
                 "report_integrity": "guard_report", "nonce_source": "fd",
                 "in_process_forgery": "possible", "anchor": "state_dir",
                 "external_anchor": false, "pytest_plugins": [],
                 "usersite_exposed": false},
  "run_id": "…", "patch_sha256": "…", "exec_plan_sha256": "…"
}
```

## 5. 원장 엔트리 — `exec-critic.ledger/1`

```json
{
  "schema": "exec-critic.ledger/1", "seq": 7, "ts": 1764970000,
  "attempt_id": "CR-142-a1", "issue_id": "CR-142",
  "kind": "verify", "outcome": "FAIL", "code": "V_TEST_FAILED",
  "round": 3, "max_rounds": 5,
  "bundle_sha256": "…", "patch_sha256": "…", "junit_sha256": "…",
  "prev": "sha256:…", "entry_sha256": "sha256:…"
}
```

`kind ∈ {issue, freeze, verify}`. `entry_sha256 = sha256(canonical(entry − entry_sha256))`.
`head.json`은 `{seq, entry_sha256}`. 앵커 엔트리는
`{schema, ts, attempt_id, seq, bundle_sha256, entry_sha256, prev, anchor_sha256}`이고
`prev`는 이전 앵커의 `anchor_sha256`이다.

## 6. attempt 토큰 — `exec-critic.token/1`

```json
{"schema": "exec-critic.token/1", "issue_id": "CR-142", "attempt_id": "CR-142-a1",
 "max_rounds": 5, "ts": 1764970000, "expires": 1765574800, "hmac": "…"}
```

`hmac = HMAC-SHA256(<state>/key, canonical_json(payload − hmac))`.
기본 만료 7일. `freeze`는 서명·만료·`issue_id`/`attempt_id` 일치를 확인한다.

## 7. qualification verdict — `exec-critic.qualification/1`

`qualify` 성공 시 `<state>/runs/<run_id>/verdict.json`에 쓴다. `freeze --no-run`은
이 파일만 받는다.

```json
{"schema": "exec-critic.qualification/1", "attempt_id": "…", "issue_id": "…",
 "bundle_sha256": "sha256:…", "report_sha256": "sha256:…", "junit_sha256": "sha256:…",
 "run_id": "…", "verdict": "QUALIFIED",
 "qualification": {"verdict": "QUALIFIED", "counts": {"…": 0}, "failure_tier": "assertion",
                    "evidence_ids": ["…"], "bundle_sha256": "sha256:…",
                    "toolchain": {"…": "…"}, "collect_ids": ["…"],
                    "archive_sha256": "…"},
 "qualification_hmac": "…"}
```
