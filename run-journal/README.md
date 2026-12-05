# run-journal

A durable run journal for unattended jobs.

> **What this is not.** `run-journal` does not make an external effect
> exactly-once. It leaves the evidence you need in order *not to repeat it*:
> which generation ran, whether an intent was reserved before the call, and
> what is still unknown. Pass the `external_key` to the provider as its
> idempotency key if you want the provider to absorb a duplicate.

## The problem

A cron script sends mail, then dies before it records that it sent. The next
run starts from the top and sends again. The mirror failure is worse: the
script records "done" first and then dies before sending — zero mails, reported
as success. Both are invisible from the outside.

`run-journal` puts three lines around each step:

```bash
run-journal step  --run "$RUN" --step send_mail --key-input inputs/mail.json
run-journal intent --run "$RUN" --step send_mail --token "$TOKEN" --external-key "daily-mail"
./send_mail.sh --idempotency-key "daily-mail"
run-journal complete --run "$RUN" --step send_mail --token "$TOKEN" \
            --effect applied --ref "$MESSAGE_ID"
```

A step that was interrupted now answers with an exit code, not a guess:

| exit | meaning | what the script does |
|---|---|---|
| 0 | claimed, run it | continue |
| 10 | already done | skip |
| 11 | waiting for approval | stop, let a human decide |
| 12 | denied / canceled | stop |
| 13 | someone else is running it | re-check later |
| 14 | **outcome unknown** | stop and look — never re-run |
| 16 | same step, different input | new step id |

## Guarantees

* The current generation of a step is always `MAX(generation)`; an old worker
  can never complete a newer attempt (separate rows, token + generation CAS).
* A side-effecting step cannot be confirmed as applied without a reserved
  intent (`E311`); a reservation that survives an interruption is reported as
  `UNCERTAIN` and is never re-run automatically.
* `pure=0` with no reservation is *unknown*, not "nothing happened" (M-1).
* Approval expiry is re-checked in the same SQL statement that grants it; a
  late approval is rejected and recorded.
* Every state change commits with a hash-chained event; an anchor file outside
  the database catches tail truncation and snapshot rollback.
* `assert`-free, standard library only, Python 3.10+, Windows and Linux.

## Install

No dependencies. Copy the repository or put `bin/` on `PATH`:

```bash
python -m run_journal init
python -m run_journal start --run daily-20261205 --steps fetch,summarize,send_mail
python -m run_journal inspect daily-20261205
```

The database lives at `$XDG_STATE_HOME/run-journal/journal.db` (Linux),
`%LOCALAPPDATA%\run-journal\journal.db` (Windows) or
`~/Library/Application Support/run-journal/journal.db` (macOS). Override with
`--db` or `RUN_JOURNAL_DB`.

## Commands

`init` · `start` · `step` · `intent` · `heartbeat` · `await-approval` ·
`approve` · `deny` · `complete` · `fail` · `watchdog` · `recover` ·
`inspect` · `doctor` · `selftest`

`run-journal --help`, and `docs/RUNBOOK.md` for the three-line script pattern,
the cron layout and what to do when something stops.

## Checking the installation

```bash
python -m run_journal selftest     # 30 scenarios, throw-away DB
python -m run_journal doctor       # 20 checks, read-only
python -m unittest discover -s tests -q
```

## Documentation

* `docs/PLAN.md` — the contract (v3.1): DDL, state machine, SQL, codes, tests.
* `docs/ARCHITECTURE.md` — modules and why they are shaped this way.
* `docs/RUNBOOK.md` — operating it.
* `reports/self-check.md` — measured results of this build.
