# Phase 4 — The Validation Engine

The engine takes validated rules and a live schema, searches for rows that break each rule, and returns the results. This page explains how, and what it can and cannot protect you from.

## 1. From rule to SQL

Take this rule:

```yaml
- name: refund_limit
  check: "refunds.amount <= orders.total_amount"
```

`refunds.order_id` is a foreign key to `orders.id`, so Invariant checks each refund against its own order. It runs two queries. The first counts:

```sql
SELECT NOT (refunds.amount <= orders.total_amount) AS violated, count(*)
FROM "public"."refunds"
LEFT JOIN "public"."orders" ON "public"."refunds"."order_id" = "public"."orders"."id"
GROUP BY 1
```

The second runs only if there are violations, and fetches a few of them:

```sql
SELECT "public"."refunds"."id", "public"."refunds"."amount", "public"."orders"."total_amount"
FROM ... WHERE NOT (refunds.amount <= orders.total_amount)
ORDER BY "public"."refunds"."id"
LIMIT 5
```

Run `invariant validate --show-sql` to see the queries for your own rules.

### Why it looks like this

* **`NOT (...)`** states the goal: find rows where the rule is false. It also makes PostgreSQL reject a check that is not a boolean.
* **`GROUP BY`** gives the violated, passed and undecided (`NULL`) counts in one pass over the table.
* **`LEFT JOIN`** keeps rows whose parent is missing. An inner join would drop an orphan payment from the check without a word.
* **Samples** contain the primary key and the columns the rule mentions. Other columns, which may hold personal data, never reach a log file.

## 2. One snapshot

All rules run in a single `REPEATABLE READ` transaction. If an order and its payment are committed while a check is running, the check sees both or neither, so concurrent writes cannot cause false alarms.

## 3. Failures

Each rule runs behind its own savepoint. If one fails, because of a type error or a timeout, it is reported as an error and the others still run. The check as a whole then exits with code 2, because an incomplete check must not look like a healthy one.

If the connection is lost, the whole check stops with code 2.

## 4. Safety

Rules are SQL, so treat the rules file like code: review changes to it, and do not run a file you do not trust. Invariant adds these layers:

1. The parser rejects fragments that could escape from their place in the query.
2. The transaction is `READ ONLY`, so PostgreSQL refuses writes.
3. The wire protocol allows one statement per query.
4. Every query has a time limit.

A read-only transaction can still *call functions*, and some functions act outside the transaction: `pg_terminate_backend`, for example, ends a connection. What stops those is the role's privileges. In production, give Invariant a role that can only read:

```sql
CREATE ROLE invariant_reader LOGIN PASSWORD '...';
GRANT CONNECT ON DATABASE shop TO invariant_reader;
GRANT USAGE ON SCHEMA public TO invariant_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO invariant_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO invariant_reader;
```

The last line covers tables created later by the role that runs it. Run it as the role that owns your migrations.

If your tables use row-level security, also run `ALTER ROLE invariant_reader BYPASSRLS`. Without it, PostgreSQL would hide rows from the check. Invariant turns that case into an error, since a rule that passes on half the rows is not a pass.

## 5. Cost

A check reads the whole table, plus the joined ones. For large tables:

* Point Invariant at a read replica.
* Use `when` with an indexed column to limit a rule to recent rows, for example `orders.created_at > now() - interval '1 day'`.
* Index the columns that subqueries look up. A subquery runs once per row.
* Keep `statement_timeout` as low as you can. A long transaction also delays `VACUUM`.
