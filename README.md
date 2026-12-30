# Invariant

Continuous data integrity monitoring for production applications.

Your application can be:

✓ Running
✓ Healthy
✓ Passing health checks
✓ Returning HTTP 200

...and still be corrupting your data.

Invariant checks the business rules your data must obey, and shows you the rows that break them. It works with PostgreSQL and only ever reads.

## Example

Write your rules in `invariant.yaml`. A rule is a SQL condition that must be true for every row:

```yaml
rules:
  - name: order_total_is_not_negative
    check: "orders.total_amount >= 0"

  - name: valid_order_status
    check: "orders.status IN ('PENDING', 'PAID', 'SHIPPED', 'CANCELLED')"

  - name: refund_within_order
    description: A refund can never exceed its order.
    check: "refunds.amount <= orders.total_amount"
```

The last rule compares two tables. You do not write the join: Invariant follows the foreign key from `refunds` to `orders`.

```
$ invariant check
Invariant v0.1.0

Database: PostgreSQL 16.15, shop on localhost:5432
Rules: 3
Records checked: 14

✗ order_total_is_not_negative: 1 violation in 6 rows
    check: orders.total_amount >= 0
    - orders.id=6, orders.total_amount=-25.00
✓ valid_order_status (6 rows)
✗ refund_within_order: 1 violation in 2 rows
    A refund can never exceed its order.
    check: refunds.amount <= orders.total_amount
    - refunds.id=2, refunds.amount=150.00, orders.total_amount=100.00

2 violations found in 2 rules.
Exit code: 1
```

## Get started

You need Python 3.12 or later and a PostgreSQL database.

```bash
pip install https://github.com/mkamrul9/invariant-data-integrity/archive/refs/tags/v0.1.0.zip
export DATABASE_URL=postgresql://user:password@localhost:5432/shop

invariant init       # creates invariant.yaml with examples to edit
invariant validate   # checks your rules against the database, reads no rows
invariant check      # looks for rows that break a rule
```

In PowerShell, set the variable with `$env:DATABASE_URL = "postgresql://..."`.

### Try it without a database of your own

The repository contains a small shop with five planted bugs. With Docker running:

```bash
git clone https://github.com/mkamrul9/invariant-data-integrity.git
cd invariant-data-integrity
docker compose up --detach --wait
invariant check --config demo-db/demo.yaml
```

## Why Invariant?

Monitoring tools like Prometheus or Datadog tell you if your application is *up* and *fast*. Invariant tells you if your data is *correct*.

Database constraints are the first line of defence, and you should use them. But a `CHECK` constraint sees only one row of one table. It cannot say that a refund must fit its order, or that a paid order must have enough payments.

Run Invariant:

*   **Locally**, to test complex logic.
*   **In CI/CD pipelines**, to catch regressions before production. The exit code is 0 if all rules hold, 1 if data is wrong, and 2 if the check could not be completed.
*   **Continuously in production**, with `invariant watch`, to log a problem soon after it appears.

## Good to know

*   **Totals and history:** a rule can contain subqueries, apply `when` a condition holds, or be a full `query` that returns the bad rows. See [the rules file](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/03-rules-file.md).
*   **Empty values:** if a value is `NULL`, a rule may be neither true nor false. Invariant reports those rows, and `on_null: fail` turns them into violations.
*   **Large tables:** a check reads the whole table. See [how to keep it cheap](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/04-validation-engine.md#5-cost).
*   **Safety:** checks run in a read-only transaction with a time limit. Rules are still SQL, so review them like code and use [a role that can only read](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/04-validation-engine.md#4-safety).

## Documentation

1.  [Problem & Scope](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/01-problem-and-scope.md)
2.  [Understanding PostgreSQL](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/02-postgresql.md)
3.  [The Rules File](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/03-rules-file.md)
4.  [The Validation Engine](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/04-validation-engine.md)
5.  [The Command Line](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/05-command-line.md)
6.  [Continuous Checking](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/06-watch.md)
7.  [Releasing](https://github.com/mkamrul9/invariant-data-integrity/blob/main/docs/07-releasing.md)

## Development

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install --editable ".[dev]"
docker compose up --detach --wait

export INVARIANT_TEST_DATABASE_URL=postgresql://invariant_user:invariant_password@localhost:5432/postgres
pytest
black src tests && flake8 src tests && mypy
```

The tests create databases with unique names and drop them afterwards. Without `INVARIANT_TEST_DATABASE_URL`, the tests that need a database are skipped.

## License

MIT
