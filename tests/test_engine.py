import psycopg
import pytest

from invariant.config import DatabaseSettings, parse_config
from invariant.engine import Status, run_check, validate_rules
from invariant.errors import DatabaseError

SETTINGS = DatabaseSettings()


def run(url, text, settings=SETTINGS, **options):
    return run_check(url, settings, parse_config(text).rules, **options)


def run_one(url, body, **options):
    result = run(url, f"rules:\n  - name: r\n{body}", **options)
    return result.rules[0]


def test_healthy_rule(demo_url):
    result = run_one(demo_url, "    check: \"customers.email LIKE '%@%'\"")
    assert result.status is Status.PASSED
    assert (result.rows_checked, result.violations) == (2, 0)
    assert result.samples == ()


def test_refund_above_order_total(demo_url):
    result = run_one(demo_url, '    check: "refunds.amount <= orders.total_amount"')
    assert result.status is Status.VIOLATED
    assert (result.rows_checked, result.violations) == (2, 1)
    assert result.samples == (
        {
            "refunds.id": "2",
            "refunds.amount": "150.00",
            "orders.total_amount": "100.00",
        },
    )


def test_when_limits_the_rows(demo_url):
    result = run_one(
        demo_url,
        '    check: "payments.amount >= orders.total_amount"\n'
        "    when: \"orders.status = 'PAID'\"",
    )
    assert (result.rows_checked, result.violations) == (2, 1)
    assert result.samples[0]["payments.id"] == "4"


def test_subquery(demo_url):
    result = run_one(
        demo_url,
        """
    check: >
      (SELECT coalesce(sum(payments.amount), 0) FROM payments
       WHERE payments.order_id = orders.id) >= orders.total_amount
""",
    )
    assert (result.rows_checked, result.violations) == (6, 1)
    assert result.samples[0]["orders.id"] == "4"


def test_undecided_rows_are_counted_or_fail(demo_url):
    body = '    check: "payments.amount >= orders.total_amount"'
    result = run_one(demo_url, body)
    assert (result.rows_checked, result.violations, result.undecided) == (6, 1, 1)

    strict = run_one(demo_url, body + "\n    on_null: fail")
    assert (strict.violations, strict.undecided) == (2, 0)
    assert strict.samples[1] == {
        "payments.id": "6",
        "payments.amount": "50.00",
        "orders.total_amount": None,
    }


def test_query_rule(demo_url):
    result = run_one(
        demo_url,
        '    query: "SELECT o.id, p.id FROM orders o JOIN payments p '
        'ON p.order_id = o.id WHERE p.amount < o.total_amount AND 5 % 2 = 1"',
    )
    assert result.status is Status.VIOLATED
    assert (result.rows_checked, result.violations) == (None, 1)
    assert result.samples == ({"id": "4", "id_2": "4"},)


def test_query_rule_without_rows_passes(demo_url):
    result = run_one(demo_url, '    query: "SELECT 1 WHERE false"')
    assert (result.status, result.violations) == (Status.PASSED, 0)


def test_percent_signs_survive(demo_url):
    result = run_one(demo_url, '    check: "orders.id % 2 = 0"')
    assert [s["orders.id"] for s in result.samples] == ["1", "3", "5"]


def test_sample_limit(demo_url):
    body = '    check: "orders.id < 0"'
    assert len(run_one(demo_url, body, sample_limit=2).samples) == 2
    none = run_one(demo_url, body, sample_limit=0)
    assert (none.violations, none.samples) == (6, ())


def test_values_python_cannot_represent(new_database):
    url = new_database(
        "CREATE TABLE t (id int PRIMARY KEY, at timestamp, n numeric);"
        "INSERT INTO t VALUES (1, 'infinity', 'NaN'), (2, '0044-03-15 BC', 1)"
    )
    result = run_one(url, "    check: \"t.at < '2000-01-01' AND t.n > 5\"")
    assert result.samples == (
        {"t.id": "1", "t.at": "infinity", "t.n": "NaN"},
        {"t.id": "2", "t.at": "0044-03-15 00:00:00 BC", "t.n": "1"},
    )


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ("orders.total_amount > 'abc'", "invalid input syntax for type numeric"),
        ("orders.total_amount", "must be type boolean"),
        ("orders.total_amount >", "syntax error"),
        ("sum(orders.total_amount) > 0", "aggregate functions are not allowed"),
        ("orders.total_amount / (orders.id - 1) > 0", "division by zero"),
        ("orders.nope > 0", "no column 'nope'"),
    ],
)
def test_a_broken_rule_does_not_stop_the_others(demo_url, check, message):
    result = run(
        demo_url,
        f"""
rules:
  - {{name: broken, check: "{check}"}}
  - {{name: works, check: "refunds.amount <= orders.total_amount"}}
""",
    )
    broken, works = result.rules
    assert broken.status is Status.ERROR
    assert message in broken.error
    assert works.status is Status.VIOLATED
    assert result.status is Status.ERROR


def test_partitions_do_not_make_a_join_ambiguous(new_database):
    url = new_database("""
        CREATE TABLE customers (id int PRIMARY KEY, credit int);
        CREATE TABLE orders (
            id int PRIMARY KEY, customer_id int REFERENCES customers
        ) PARTITION BY RANGE (id);
        CREATE TABLE orders_1 PARTITION OF orders FOR VALUES FROM (0) TO (100);
        CREATE TABLE orders_2 PARTITION OF orders FOR VALUES FROM (100) TO (200);
        CREATE TABLE refunds (
            id int PRIMARY KEY, order_id int REFERENCES orders, amount int
        ) PARTITION BY RANGE (id);
        CREATE TABLE refunds_1 PARTITION OF refunds FOR VALUES FROM (0) TO (100);
        INSERT INTO customers VALUES (1, 10);
        INSERT INTO orders VALUES (1, 1), (150, 1);
        INSERT INTO refunds VALUES (1, 1, 20), (2, 150, 7);
        """)
    for table in ("refunds", "refunds_1"):
        result = run_one(url, f'    check: "{table}.amount <= customers.credit"')
        assert (result.error, result.rows_checked) == (None, 2)
        assert [sample[f"{table}.id"] for sample in result.samples] == ["1"]


def test_a_rule_cannot_write(demo_url):
    result = run_one(demo_url, "    check: \"nextval('orders_id_seq') > orders.id\"")
    assert "read-only transaction" in result.error


def test_time_limit_is_explained(demo_url):
    settings = DatabaseSettings(statement_timeout=0.1)
    result = run_one(
        demo_url,
        '    check: "orders.id > 0 AND pg_sleep(1) IS NOT NULL"',
        settings=settings,
    )
    assert "statement_timeout is 0.1 seconds" in result.error


def test_hidden_rows_are_an_error(new_database, server_url):
    """Row-level security must not turn a violation into a pass."""
    url = new_database("""
        CREATE TABLE t (id int PRIMARY KEY, amount int);
        INSERT INTO t VALUES (1, -5);
        ALTER TABLE t ENABLE ROW LEVEL SECURITY;
        ALTER TABLE t FORCE ROW LEVEL SECURITY;
        DROP ROLE IF EXISTS invariant_test_reader;
        CREATE ROLE invariant_test_reader LOGIN PASSWORD 'reader';
        GRANT SELECT ON t TO invariant_test_reader;
        """)
    reader = psycopg.conninfo.make_conninfo(
        url, user="invariant_test_reader", password="reader"
    )
    try:
        result = run_one(reader, '    check: "t.amount >= 0"')
    finally:
        with psycopg.connect(url, autocommit=True) as connection:
            connection.execute("DROP OWNED BY invariant_test_reader")
            connection.execute("DROP ROLE invariant_test_reader")
    assert result.status is Status.ERROR
    assert "row-level security" in result.error


def test_lost_connection_stops_the_check(demo_url):
    with pytest.raises(DatabaseError, match="connection was lost"):
        run_one(
            demo_url,
            '    check: "orders.id > 0 AND pg_terminate_backend(pg_backend_pid())"',
        )


def test_totals(demo_url):
    result = run(
        demo_url,
        """
rules:
  - {name: a, check: "orders.total_amount >= 0"}
  - {name: b, check: "refunds.amount <= orders.total_amount"}
  - {name: c, check: "customers.id > 0"}
""",
    )
    assert result.rows_checked == 6 + 2 + 2
    assert result.violations == 2
    assert result.count(Status.VIOLATED) == 2
    assert result.status is Status.VIOLATED


def test_validate_plans_without_running(demo_url):
    rules = parse_config("""
rules:
  - {name: good, check: "refunds.amount <= orders.total_amount"}
  - {name: slow, check: "orders.id > 0 AND pg_sleep(60) IS NOT NULL"}
  - {name: type, check: "orders.created_at > 5"}
  - {name: column, check: "orders.nope > 5"}
  - {name: query, query: "SELECT nope FROM orders"}
""").rules
    validations = validate_rules(demo_url, SETTINGS, rules)
    errors = {v.rule.name: v.error for v in validations}
    assert errors["good"] is None
    assert errors["slow"] is None
    assert "operator does not exist" in errors["type"]
    assert "no column 'nope'" in errors["column"]
    assert "does not exist" in errors["query"]
