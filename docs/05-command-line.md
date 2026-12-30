# Phase 5 — The Command Line

## 1. Commands

| Command | What it does |
| --- | --- |
| `invariant init` | Creates `invariant.yaml` with examples. Never overwrites a file. |
| `invariant validate` | Checks the rules against the database without reading any rows. |
| `invariant check` | Checks every rule once. |
| `invariant watch` | Checks every rule again and again. See [Phase 6](06-watch.md). |

Run any of them with `--help` for all options. The common ones:

| Option | Meaning |
| --- | --- |
| `--config`, `-c` | The rules file. Default: `invariant.yaml` |
| `--database-url`, `-d` | The database. Default: see [Choosing the database](03-rules-file.md#5-choosing-the-database) |
| `--rule`, `-r` | Check only this rule. Can be repeated. |
| `--format`, `-f` | `text` (default) or `json` |
| `--samples` | Violating rows to show per rule. Default: 5. Use 0 to keep data out of logs. |

A URL given with `--database-url` is visible to other users of the machine in the process list. If it contains a password, use `DATABASE_URL` instead.

## 2. Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Every rule holds. |
| 1 | At least one rule is violated. |
| 2 | The check could not be completed: bad rules file, no connection, a rule that failed to run, or a report cut short, as by `| head`. |
| 130 | Interrupted with Ctrl-C. |

The difference between 1 and 2 is the point: 1 means "your data is wrong", 2 means "we do not know". If one rule is violated and another cannot run, the code is 2, and the report still shows the violation.

Many programs exit with 1 when they crash. Invariant exits with 2, so a crash can never be mistaken for bad data.

## 3. JSON output

`invariant check --format json` writes one JSON document to standard output:

```json
{
  "invariant_version": "0.1.0",
  "status": "violated",
  "exit_code": 1,
  "started_at": "2026-09-20T10:00:00.000+00:00",
  "duration_seconds": 0.042,
  "database": {"server_version": "16.4", "host": "localhost", "port": 5432, "name": "shop"},
  "summary": {"rules": 1, "passed": 0, "violated": 1, "errors": 0, "rows_checked": 2, "violations": 1},
  "rules": [
    {
      "name": "refund_limit",
      "description": "A refund can never exceed its order.",
      "status": "violated",
      "rows_checked": 2,
      "violations": 1,
      "undecided": 0,
      "samples": [
        {"refunds.id": "2", "refunds.amount": "150.00", "orders.total_amount": "100.00"}
      ],
      "error": null,
      "duration_seconds": 0.003
    }
  ]
}
```

* `status` is `passed`, `violated` or `error`, both for each rule and overall.
* `rows_checked` is `null` for `query` rules, which only return the violating rows.
* Sample values are strings, exactly as PostgreSQL prints them. Turning `150.00` into a floating-point number, or dropping an `infinity` timestamp, would hide the very details you need.
* If the check cannot start, the document has `"status": "error"` and an `error` object with `kind` and `message` in place of `rules`.

## 4. In CI

Run the application's tests or migrations against a database, then check what they left behind:

```yaml
- run: pip install https://github.com/mkamrul9/invariant-data-integrity/archive/refs/tags/v0.1.0.zip
- run: invariant check
  env:
    DATABASE_URL: postgresql://postgres:postgres@localhost:5432/test
```

The step fails when a rule is violated, and also when the check itself could not run.
