# Phase 6 — Continuous Checking

`invariant watch` repeats a check and reports what changed.

```
$ invariant watch --interval 60
Rules: 3. Checking every 60 seconds.
2026-09-20 10:00:00Z  No violations found.
2026-09-20 10:01:00Z  1 violation found in 1 rule.
✗ refund_limit: 1 violation in 3 rows
    A refund can never exceed its order.
    check: refunds.amount <= orders.total_amount
    - refunds.id=3, refunds.amount=150.00, orders.total_amount=100.00
2026-09-20 10:02:00Z  1 violation found in 1 rule.
2026-09-20 10:03:00Z  No violations found.
✓ refund_limit (3 rows)
```

## 1. What it reports

* **One line per check.** If the lines stop, the watcher has stopped. Silence never means "all is well".
* **Details only on change:** when a rule becomes violated, when its number of violations changes, when it stops working, and when it recovers. A known problem does not fill the log with copies of itself.

If one bad row is fixed while another appears, the number stays the same and no change is reported. The one-line summary still shows that the rule is violated.

## 2. How it behaves

* The pause starts when a check ends. A slow check never overlaps the next one, and the database always gets a rest.
* If the database is unreachable, the watcher logs `check failed` and tries again after the pause. Each check opens a new connection, so a restart or failover needs no action. A connection that dies silently is given up after about a minute.
* The rules file and the database URL are read once, at the start. Restart the watcher after changing them.
* Ctrl-C and `SIGTERM` (which `docker stop` and systemd send) stop it with exit code 0.

## 3. Alerts

Invariant does not send alerts itself. It gives the tools you already have something reliable to act on:

* **Logs:** `invariant watch --format json` writes one JSON object per line. It is the [document from `check`](05-command-line.md#3-json-output) plus `changed`, the names of the rules that changed. Alert on `status` being `violated` or `error`.
* **Schedulers:** run `invariant check` from cron, a Kubernetes CronJob or a CI schedule, and let a non-zero exit code raise the alert.

Also alert when the log lines stop arriving. No watcher can report its own death.
