# run-journal — architecture

The contract is `docs/PLAN.md` (v3.1). This document explains *why* the code is
shaped the way it is, for the next person who has to change it.

## Layers

```
cli.py        argparse, exit codes, human/JSON rendering
journal.py    the public API: every transition, one BEGIN IMMEDIATE each
sweep.py*     (inside journal.py) watchdog/recover engine
store.py      connection, PRAGMAs, schema, CAS, events, anchor write
anchor.py     the chain head kept outside the database
hashchain.py  canonical event hash + chain/anchor verification
canonical.py  byte-stable JSON and digests
models.py     dataclasses, the derived `effect` rule
clock.py      wall clock (persisted) vs monotonic clock (never persisted)
errors.py     code -> exception -> exit code, in one table
doctor.py     20 read-only checks
selftest.py   30 scenarios on a throw-away file DB
render.py     tables for humans
```

\* `sweep()` lives in `journal.py` because it needs the same transaction
helpers; the PLAN's file list mentioned a separate module, but a second module
importing private helpers would have been worse than one cohesive engine.

## Four decisions that carry the design

### 1. One row per generation

`steps` is keyed `(run_id, step_id, generation)`. A retry is a *new row*; the
current row is `MAX(generation)` through `v_current_steps`.

Why: a single row with a `generation` column lets an old worker's `complete`
overwrite the new attempt (WD-05), and a bare `SELECT ... fetchone()` silently
returns the old attempt. With separate rows the old worker's `UPDATE` matches
zero rows. `tests/test_generation.py::test_t42` fails the build if any module
except `store.py` reads `steps` directly.

### 2. Intent before effect, confirmation after

`intents` is keyed by the idempotency key and moves `INTENT → CONFIRMED` or
`→ VOID`. The *effect* is never stored; it is derived (`models.derive_effect`):

| situation | effect |
|---|---|
| `CONFIRMED` | `APPLIED` |
| `VOID` | `NONE` |
| `INTENT` while running with a live lease | `IN_FLIGHT` |
| `INTENT` otherwise | `UNCERTAIN` |
| no row, `pure=1` or `intent_free=1` | `NONE` |
| no row, `pure=0`, running with a live lease | `IN_FLIGHT` |
| no row, `pure=0`, anything else | **`UNCERTAIN`** |

The last line is M-1 from the audit: for a side-effecting step, "no reservation"
means "we do not know", not "nothing happened". That single line is what keeps
the journal from deciding to re-run a send. The only ways to declare `NONE` are
`---pure`, `step --no-intent` (recorded as `intent_free=1` on the generation)
and an explicit `VOID` by a worker or a human.

### 3. Conditions live in the WHERE clause

`store.cas_step()` takes the state, generation, token, lease-liveness, intent
state, deadline and digest conditions and puts them in **one** `UPDATE`. Callers
cannot forget one, because they cannot write the SQL themselves. Every place
that needs a re-check (the sweep after the candidate SELECT, approval after the
deadline, the claim after an intent) passes the condition rather than reading
and hoping.

`rowcount` decides. Zero means "someone else got there first", never "retry
blindly".

### 4. Rejections that must be recorded are raised after commit

Some refusals must leave an audit event (`late_approval_rejected`,
`digest_mismatch`, `late_result_rejected`, `heartbeat_rejected`,
`key_mismatch`). Raising inside the transaction would roll the event back, so
the transaction body returns a `Pending(exception)` and `_tx` raises it once the
commit is durable.

## The anchor

`<db>.anchor` holds `{db_id, seq, hash, at}`. It is written after the commit,
atomically, and only forward (N-2). Heartbeats do not touch it — the chain head
in `meta` is enough for integrity, and a heartbeat every few seconds must not
cost an fsync.

Verification distinguishes:

* `max(seq) < anchor.seq` → `E405` tail truncation / snapshot rollback
* `event[anchor.seq].hash != anchor.hash` → `E406` history rewrite
* `max(seq) > anchor.seq` → `W016` stale anchor (normal after a crash between
  commit and anchor write)
* no anchor → `W015`, chain-only verification

## Time

`clock.wall()` (`time.time()`) is the only clock that reaches the database.
`monotonic()` is used for in-process waiting only; a reboot resets it, so a
stored monotonic deadline would freeze for hours (CK-03). A forward jump larger
than `max(lease_ttl, 300s)` makes the watchdog skip one sweep, so a live worker
keeps its lease (G-05).

## Failure model

| failure | answer |
|---|---|
| process dies before `intent` | `TIMED_OUT`; `pure=1`/`intent_free=1` may re-queue, otherwise `UNCERTAIN` |
| dies after `intent`, before the call | `INTENT` → `UNCERTAIN`, never re-run |
| dies after the call, before `complete` | `INTENT` → `UNCERTAIN`; `recover --effect applied` finishes it without re-running |
| dies after `complete` | nothing to do: the step is `COMPLETED` |
| DB locked | exit 3, state unchanged, the sweep reports `unknown` |
| clock jumps | at worst a late or early expiry; safety comes from generations + intents |

## Cost

One commit per command, `synchronous=FULL`. Measured on the build host:
see `reports/self-check.md` and `scripts/bench.py`.
