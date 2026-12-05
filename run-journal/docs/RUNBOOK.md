# run-journal — runbook

## 1. The script pattern

```bash
#!/usr/bin/env bash
set -u
DB=${RUN_JOURNAL_DB:-$HOME/.local/state/run-journal/journal.db}
R="daily-digest-$(date +%Y%m%d)"
J="run-journal --db $DB"

$J start --run "$R" --steps fetch,summarize,send_mail >/dev/null

run_step() {            # $1=step  $2=key-input
  $J step --run "$R" --step "$1" --key-input "$2" --token-out /tmp/rj.token
  case $? in
    0)  return 0 ;;
    10) echo "skip $1 (already done)"; return 3 ;;
    11) echo "waiting approval for $1"; exit 11 ;;
    14) echo "needs resolution for $1"; exit 14 ;;
    *)  exit $? ;;
  esac
}

run_step fetch inputs/fetch.json || [ $? -eq 3 ] || exit $?
$J complete --run "$R" --step fetch --token "$(cat /tmp/rj.token)" --pure \
              --result '{"items":12}'

if run_step send_mail inputs/mail.json; then
  $J intent --run "$R" --step send_mail --token "$(cat /tmp/rj.token)" \
            --external-key "daily-$(date +%Y%m%d)-mail"
  ./send_mail.sh --idempotency-key "daily-$(date +%Y%m%d)-mail" --ref-out /tmp/msgid
  $J complete --run "$R" --step send_mail --token "$(cat /tmp/rj.token)" \
              --effect applied --ref "$(cat /tmp/msgid)"
fi
```

Add `--unattended` in a nightly job: effectful steps stop at exit 11 with an
approval request instead of running.

## 2. Cron

```cron
*/1 * * * *  run-journal watchdog --once --db "$DB" >>"$LOG" 2>&1
30 6 * * *   run-journal recover --policy quarantine --db "$DB" >>"$LOG" 2>&1
```

The watchdog only transitions state. `recover`'s default policy quarantines;
nothing is executed automatically.

## 3. "It stopped" — the reading order

1. `run-journal inspect <run>` — state, generations, effect, `held N`.
2. `W007` stuck · `W009` approval expired unswept · `W006` planned step never
   started · `W016` anchor behind.
3. `EFFECT=UNCERTAIN` / `MAY-HAVE-RUN` → **check the outside world** (mailbox,
   provider dashboard, file), then:
   * it left: `recover --run R --step S --effect applied --ref <id> --reason "..."`
   * it did not: `recover --run R --step S --effect none --reason "..."`
   * cannot tell: leave it. `14` is the honest answer.
4. `DEAD_LETTER` → `recover --requeue --reason "..."` (new generation, new
   approval request) or give up.
5. `run-journal doctor` — chain, anchor, invariants, size.

Nothing in step 3 is automatic, and that is the point.

## 4. Common situations

| symptom | cause | action |
|---|---|---|
| exit 13 every run | another worker holds the lease, or a crash left it | wait for TTL, or `recover --policy timeout` |
| exit 14 forever | an intent was reserved and nothing confirmed it | inspect the outside world, then `recover --effect ...` |
| exit 11 forever | nobody approves | approve, deny, or let it expire (`on_expire`) |
| exit 3 | the DB is locked | re-run; state did not change |
| `W004` | `start --steps` differs from the stored plan | keep the old plan or use a new run id |
| `W015` | anchor disabled/missing | tail truncation is no longer detectable |

## 5. Backup

Copy `journal.db`, `-wal`, `-shm` **and** `journal.db.anchor` together while no
writer runs, or use `sqlite3.Connection.backup()`. Restoring the anchor to the
same snapshot weakens rollback detection; keep a copy of the anchor elsewhere
(the `inspect --head` line is enough for a monitor).

## 6. Approvals

```
run-journal await-approval --run R --step S --token T --reason "12 recipients" \
    --ttl 900 --request '{"count":12}'      # -> exit 11, prints the digest
run-journal approve --run R --step S --by jun --digest sha256:... --note ok
run-journal deny   --run R --step S --by jun --reason "not today"
```

A body-bound approval requires the digest (`E305` without it). A decision that
arrives after the deadline is rejected and written to the journal as
`late_approval_rejected`; it is never revived.
