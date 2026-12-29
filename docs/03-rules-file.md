# Phase 3 — The Rules File

Invariant reads its rules from a YAML file, `invariant.yaml` by default. This page is the reference for that file and explains the choices behind it.

## 1. Complete example

```yaml
database:
  url: ${SHOP_DATABASE_URL}   # optional
  schema: public              # optional, default: public
  statement_timeout: 30       # optional, seconds per query, default: 30

rules:
  - name: refund_limit
    description: A refund can never exceed its order.
    check: "refunds.amount <= orders.total_amount"

  - name: paid_orders_are_paid_in_full
    table: orders
    when: "orders.status = 'PAID'"
    check: >
      orders.total_amount <= (
        SELECT coalesce(sum(payments.amount), 0)
        FROM payments
        WHERE payments.order_id = orders.id AND payments.status = 'SUCCESS'
      )

  - name: no_duplicate_payments
    query: >
      SELECT order_id, amount, count(*) AS copies
      FROM payments
      WHERE status = 'SUCCESS'
      GROUP BY order_id, amount
      HAVING count(*) > 1
```

## 2. Rule keys

| Key | Meaning |
| --- | --- |
| `name` | Required and unique. Letters, digits, `_`, `-` and `.`. |
| `description` | Shown when the rule is violated. Say why the rule matters. |
| `check` | A SQL condition that must be true for every row. |
| `when` | A SQL condition that selects the rows the rule applies to. |
| `table` | The table whose rows are checked. Usually worked out from `check`. |
| `join` | How to reach other tables when there is no foreign key. |
| `on_null` | `ignore` (default) or `fail`. See section 4. |
| `query` | A full `SELECT` that returns the violating rows. Replaces `check`. |

A rule has either `check` or `query`. Prefer `check`: Invariant then knows how many rows were checked and can show the values that broke the rule.

## 3. Which rows are checked

Write columns as `table.column` (or `schema.table.column`) and Invariant works out the rest from the foreign keys.

* **One table:** every row of it is checked.
* **Several tables:** the checked table is the one that points to all the others. In `refunds.amount <= orders.total_amount`, each refund points to one order, so each refund is checked once against its own order.

Joins only ever follow a foreign key from the child to the parent. That way a join can never multiply rows, and "3 violations" always means three rows.

If the tables do not line up this way, Invariant stops and says so instead of guessing. You then have three options:

* set `table` and use a subquery, which is the right choice for totals;
* set `join`, when the relationship exists but has no foreign key:

  ```yaml
  - name: refund_limit
    table: refunds
    join:
      orders: "refunds.order_id = orders.id"
    check: "refunds.amount <= orders.total_amount"
  ```

* write a `query`.

With `table` set, columns of that table can be written without the prefix.

## 4. NULL values

In SQL, `NULL <= 100` is neither true nor false. Invariant follows PostgreSQL's own `CHECK` constraints: a row whose result is `NULL` does not violate the rule.

Such rows are never hidden, though. The report counts them as "could not be decided", because a payment without an order is often a bug of its own. Set `on_null: fail` to count them as violations.

## 5. Choosing the database

The first of these that is set wins:

1. `--database-url` on the command line
2. `database.url` in the rules file
3. the `DATABASE_URL` environment variable

`${NAME}` inside `database.url` is replaced by that environment variable. Keep passwords there and not in the file, so the file can be committed.

Two things to change in a URL copied from elsewhere:

* Settings that only another tool understands, such as Prisma's `?schema=shop`, are an error. Remove them, and set `database.schema` in the rules file if you need it.
* Special characters in the password must be written as codes: `%40` for `@`, `%2F` for `/`, `%25` for `%`.

## 6. Mistakes are errors

A monitoring tool that silently skips a rule is worse than none. The parser therefore rejects unknown keys (`chekc`), duplicate keys, duplicate rule names and empty checks, and it reports all broken rules at once.

It also rejects anything that could escape from the place where a condition is inserted into a query: `;`, SQL comments, `$1` parameters, and unbalanced parentheses or quotes. This is one layer of protection, not the only one. The next phase covers the others.
