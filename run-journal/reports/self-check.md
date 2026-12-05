# run-journal — self-check (P1~P5 + final-audit fixes)

Build report for `docs/PLAN.md` **v3.1** (`6ca4a65`). Everything below was run on
the build host (Linux, CPython 3.12, ext4 work filesystem) against the code in
this commit range, and re-run after the `FINAL-AUDIT` fixes (§9).

## 1. Verdict

| gate | result |
|---|---|
| Contract v3.1 (M-1~M-5, N-1~N-11, R-1) | 반영 |
| `unittest` | **182 / 182 pass** (T01~T177) |
| `selftest` | **30 / 30 pass** |
| `doctor` | **20 checks, all ok** (fresh DB and post-workload DB) |
| `FINAL-AUDIT` (치명 0 · 중대 2 · 경미 6) | **F1~F8 전건 수정·검증** (§9) |
| `assert` in `run_journal/` | **0** |
| `os.kill` in `run_journal/` | **0** |
| non-stdlib imports | **0** |
| external dependencies | **0** |

## 2. How to reproduce

```bash
cd repos/run-journal
python -m unittest discover -s tests -q          # 182 tests
python -m run_journal --db /tmp/j.db selftest    # 30 scenarios
python -m run_journal --db /tmp/j.db doctor      # 20 checks
python scripts/bench.py --steps 100              # throughput (script fixes sys.path itself)
```

## 3. Test inventory

| file | IDs | count |
|---|---|---|
| `test_canonical.py` | T01~T06 | 6 |
| `test_clock.py` | T07~T12 | 6 |
| `test_store.py` | T13~T26 | 14 |
| `test_run.py` | T27~T34 | 8 |
| `test_generation.py` | T35~T48 | 14 |
| `test_intent.py` | T49~T60 | 12 |
| `test_lease.py` | T61~T64 | 4 |
| `test_fail.py` | T65~T70 | 6 |
| `test_approval.py` | T71~T86 | 16 |
| `test_watchdog.py` | T87~T100 | 14 |
| `test_recover.py` | T101~T110 | 10 |
| `test_anchor.py` | T111~T120 | 10 |
| `test_multiprocess.py` | T121~T128 | 8 |
| `test_cli.py` | T129~T143 | 15 |
| `test_static.py` | T144~T147 | 4 |
| `test_portability.py` | T148~T151 | 4 |
| `test_e2e.py` | T152~T158 | 7 |
| `test_audit_v3.py` | T159~T168 (+T161b) | 11 |
| `test_final_audit.py` | T169~T177 (T169b·T171b·T172b·T173b 포함) | 13 |
| **total** | | **182** |

The eight outcomes of `step` (0·2·10·11·12·13·14·16) are asserted end to end in
`test_t129_step_exit_codes`.

## 4. Audit findings — where each is closed and proven

| finding | code | test |
|---|---|---|
| M-1 `pure=0` without a reservation is *unknown* | `models.derive_effect`, sweep `may_have_run` CASE | T159, T160, T101, T87 |
| M-2 `fail --retryable --effect applied` / `PENDING`+`CONFIRMED` | `E109` at the top of `fail`; S5b in `claim_step` | T161, T70 |
| M-3 digest is mandatory when the body exists | `approve` pre-check + `approval_digest IS :digest` | T162, T78, T84 |
| M-4 `E410`/`E411` exit 4 | `errors.CODE_TABLE`; doctor D02/D03 | T163 |
| M-5 requeue reopens a closed run | `_reopen_run`, S29, `start` | T164, T106 |
| N-1 `--effect none` raises `max_attempts` | `resolve_effect` | T165 |
| N-2 anchor monotonic, heartbeat skips it | `Anchor.write`, `anchor_update_applies` | T166, T117, T118 |
| N-3 `run_state_repaired` used | `_reopen_run` | T164 |
| N-4 approved step is claimable | S11 → S3 | T167 |
| N-5 `E313` for a key shared across steps | `reserve_intent` | T168 |
| N-6 `W021` when `--ref` is missing | `complete` | T55 |
| N-7 `E311` sits in the 3xx table with exit 1 | `errors.CODE_TABLE` | T54, T132 |
| N-8 reserved warning numbers | `PLAN §15.5` | — |
| N-9 busy ceiling + `--busy-ms` | `Store.__init__` | T18 |
| N-10 `--effect none` needs `--reason` | `resolve_effect` | T102, T109 |
| N-11 S28 notation | `PLAN §6.2` | T143 |
| R-1 `PENDING` + `intent IN (INTENT, CONFIRMED)` | `claim` guard + `cas_step` | T161, T161b, T70 |

## 5. Measured throughput (this host)

`python scripts/bench.py --steps 100`:

```
claim+complete   100 steps   0.13s   1.26 ms/step
heartbeat        100 beats   0.11 ms/beat
verify chain     603 events  9.4 ms   ok=True
```

Well inside the PLAN targets (≤15 ms/transition, ≤12 ms/heartbeat, ≤2 s for
10,000 events — T120 verifies 10,000 events in well under 5 s even including
insert setup).

## 6. Code size

| part | files | lines |
|---|---|---|
| `run_journal/` | 14 | 5,005 |
| `tests/` | 20 | 2,789 |
| total Python | 35 | ~7,851 |

## 7. Deliberate deviations from PLAN §3.4

| PLAN | build | why |
|---|---|---|
| `sweep.py` separate | `sweep()` inside `journal.py` | it shares the transaction/event helpers; a separate module would import private state |
| `update_current(expect_state, token, sets)` | `store.cas_step(...)` with lease/intent/deadline/digest conditions | audit §6 recommendation 6 — the caller cannot forget a condition |
| `tests/test_*.py` 15 files | 20 files (incl. `support.py`, `test_audit_v3.py`, `test_final_audit.py`) | the v3.1 and final-audit findings got their own files |
| `step` options (§14.5) | + `--reset-approval` | §8.3 names the flag but §14.5 never listed it; without a `step` flag a runner could not clear an inherited approval on a same-key retry (F1) |

## 8. Known limits (repeated on purpose)

* Not exactly-once for external effects; the journal only records why a second
  attempt is unsafe. Pass `external_key` to the provider.
* No protection against someone with write access to both the DB and the anchor
  rewriting the whole chain (`--head` copies outside are the escape hatch).
* Single host only. SQLite over NFS/SMB is unsupported.
* `--by` is a claim, not authentication.

## 9. FINAL-AUDIT (2026-12-05) — F1~F8 closed

Input: `handoffs/🔎-검증-5-run-journal-최종감사/FINAL-AUDIT.md` (치명 0 · 중대 2 · 경미 6,
against `main` @ `727ea7f`). Every finding is fixed in code, covered by a test, and
re-run through scripts outside the unit suite.

| finding | fix | test | outside proof |
|---|---|---|---|
| **F1** (중대) approval survived a key change, so `--unattended` ran a changed body unapproved | `store.insert_generation` compares the key: `approval_state='NONE'` + `key_changed_at=now` on a key change (§5.4/§8.3), and `step --reset-approval` clears it for the same key | T169, T169b, T170 | repro §F1 → `step --key k2 --unattended` = **11 WAITING_APPROVAL**, `PENDING`; probe E2 no longer reproduces |
| **F2** (중대) `recover --effect none` accepted a `PENDING` generation → 2 live generations + `doctor` D08 permanently red | PENDING exception removed in `resolve_effect`; `insert_generation` now also refuses a non-terminal predecessor in its `WHERE` (I3 at the storage boundary) | T171, T171b | repro §F2 → exit **13**, rows `[(1,FAILED),(2,PENDING)]`, `D08 ok`, doctor **0**; probe E1 closed |
| **F3** (경미) `TIMED_OUT` + changed key returned 16 and left a stray old-key generation; `key_changed_at` was never written | `claim` judges a key change *before* the safe-retry branch: new generation with the **new key** (+`key_changed_at`, `key_mismatch`, `step_requeued`) and claims it | T172, T172b | repro §F3 → exit **0**, rows `[(1,TIMED_OUT,k1),(2,RUNNING,k2)]`, `key_changed_at` set; probe E3 closed |
| **F4** (경미) a late approve/deny left the run state stale (D14 red until the next sweep) | `_recompute_run` now runs inside `request_approval`, `approve`, `deny`, `_expire_approval` and the unattended route | T173, T173b | probe E7 → `approve=12 run=FAILED D14=True` |
| **F5** (경미) two concurrent sweeps double-counted `approvals_expired` | the sweep counts and reports only when `_expire_approval`'s CAS returns True | T174 | probe E5 → `reported_total=1 actual_events=1` (per process `[0, 1]`) |
| **F6** (경미) JSON schemas: `start/1` had no `steps[]`, `fail/1` no `duplicate`, `step/1` hid `approval_digest` | `start/1` adds `steps[{step_id,generation,state,attempt}]`; `fail/1` adds `duplicate` (W022); `step/1` adds `approval_digest`·`approval_deadline` so an approver need not call `inspect` | T175 | probe E4 → `start` keys include `steps`, `fail` keys include `duplicate` |
| **F7** (경미) attempts exhausted on `TIMED_OUT` reported the old generation | the returned step is re-read from the current generation after the `DEAD_LETTER` insert (same for the PENDING retry-exhausted path) | T176 | probe E8 → `reported=DEAD_LETTER/gen2 = actual` |
| **F8** (경미) `python scripts/bench.py` failed with `ModuleNotFoundError` | `scripts/bench.py` puts the repo root on `sys.path` itself, so the documented command works as written | T177 | probe E9 → `bare_exit=0` |

The audit's own harness was re-run unchanged (from a copy, so the audit folder stays
read-only): **23/23 A-checks pass** (A1~A10c, incl. 32 crash points with 0 double
sends), and every E-probe that used to reproduce F1~F8 now reports "no finding".

