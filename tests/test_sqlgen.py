import pytest

from invariant.config import parse_config
from invariant.errors import RuleError
from invariant.expression import TableRef
from invariant.schema import ForeignKey, Schema, Table
from invariant.sqlgen import compile_rule


def table(name, *columns, schema="public", key=("id",)):
    return Table(TableRef(name, schema), ("id", *columns), key)


def link(child, column, parent, child_schema="public", parent_schema="public"):
    return ForeignKey(
        TableRef(child, child_schema),
        (column,),
        TableRef(parent, parent_schema),
        ("id",),
    )


SHOP = Schema(
    tables=[
        table("customers", "email"),
        table("orders", "customer_id", "total", "status"),
        table("payments", "order_id", "amount"),
        table("refunds", "order_id", "amount"),
        table("addresses", "city"),
        table("parcels", "from_id", "to_id", "weight"),
        table("chicken", "egg_id", "weight"),
        table("egg", "chicken_id", "weight"),
        table("events", "kind", key=()),
        table("invoices", "order_id", "amount", schema="billing"),
    ],
    foreign_keys=[
        link("orders", "customer_id", "customers"),
        link("payments", "order_id", "orders"),
        link("payments", "order_id", "orders"),  # declared twice
        link("refunds", "order_id", "orders"),
        link("parcels", "from_id", "addresses"),
        link("parcels", "to_id", "addresses"),
        link("chicken", "egg_id", "egg"),
        link("egg", "chicken_id", "chicken"),
        link("invoices", "order_id", "orders", child_schema="billing"),
    ],
)


def compiled(body):
    (rule,) = parse_config(f"rules:\n  - name: r\n{body}").rules
    return compile_rule(rule, SHOP)


def check(text, extra=""):
    return compiled(f'    check: "{text}"\n{extra}')


def test_single_table():
    result = check("orders.total > 0")
    assert result.count_sql == (
        "SELECT NOT (orders.total > 0) AS violated, count(*)\n"
        'FROM "public"."orders"\n'
        "GROUP BY 1"
    )
    assert result.sample_sql == (
        'SELECT "public"."orders"."id", "public"."orders"."total"\n'
        'FROM "public"."orders"\n'
        "WHERE NOT (orders.total > 0)\n"
        'ORDER BY "public"."orders"."id"'
    )
    assert result.sample_columns == ("orders.id", "orders.total")


@pytest.mark.parametrize(
    "text", ["refunds.amount <= orders.total", "orders.total >= refunds.amount"]
)
def test_the_child_is_checked_whatever_the_order(text):
    result = check(text)
    assert (
        'FROM "public"."refunds"\n'
        'LEFT JOIN "public"."orders" '
        'ON "public"."refunds"."order_id" = "public"."orders"."id"\n'
    ) in result.count_sql


def test_tables_in_between_are_joined_once():
    result = check("payments.amount > 0 AND customers.email <> '' AND orders.total > 0")
    assert result.count_sql.count("LEFT JOIN") == 2
    assert result.count_sql.index('"orders"') < result.count_sql.index('"customers"')


def test_when_limits_both_queries_and_its_columns_are_shown():
    result = check("orders.total > 0", "    when: \"orders.status = 'PAID' OR true\"")
    assert "WHERE (orders.status = 'PAID' OR true)\nGROUP" in result.count_sql
    assert (
        "WHERE (orders.status = 'PAID' OR true) AND NOT (orders.total > 0)"
        in result.sample_sql
    )
    assert "orders.status" in result.sample_columns


def test_null_can_count_as_a_violation():
    result = check("orders.total > 0", "    on_null: fail")
    assert "WHERE (orders.total > 0) IS NOT TRUE" in result.sample_sql


def test_explicit_join_replaces_the_foreign_key():
    result = check(
        "parcels.weight > 0 AND addresses.city <> ''",
        '    join: {addresses: "parcels.to_id = addresses.id"}',
    )
    assert result.count_sql.count("LEFT JOIN") == 1
    assert (
        'LEFT JOIN "public"."addresses" ON (parcels.to_id = addresses.id)'
        in result.count_sql
    )


def test_table_allows_bare_columns():
    result = check("total > 0", "    table: orders")
    assert result.sample_columns == ("orders.id", "orders.total")


def test_other_schemas_are_named_in_full():
    result = check("billing.invoices.amount <= orders.total")
    assert 'FROM "billing"."invoices"' in result.count_sql
    assert result.sample_columns == (
        "billing.invoices.id",
        "billing.invoices.amount",
        "orders.total",
    )


def test_table_without_a_key_shows_what_it_can():
    assert check("events.kind <> ''").sample_columns == ("events.kind",)
    everything = check("true", "    table: events").sample_columns
    assert everything == ("events.id", "events.kind")
    assert "ORDER BY" not in check("events.kind <> ''").sample_sql


def test_system_columns_are_allowed():
    assert check("events.ctid IS NOT NULL").sample_columns == ("events.ctid",)


def test_query_rule():
    result = compiled('    query: "SELECT id FROM orders"')
    assert "count(*)\nFROM (\nSELECT id FROM orders\n)" in result.count_sql
    assert result.sample_columns is None


@pytest.mark.parametrize(
    ("text", "extra", "message"),
    [
        ("order.total > 0", "", "did you mean 'orders'"),
        ("orders.totl > 0", "", "no column 'totl'; did you mean 'total'"),
        ("total > 0", "", "cannot tell which table to check"),
        ("payments.amount > refunds.amount", "", "no foreign keys lead from one"),
        ("chicken.weight > egg.weight", "", "point to each other"),
        ("parcels.weight > 0 AND addresses.city <> ''", "", "more than one way"),
        ("refunds.amount > 0", "    table: orders", "no foreign key leads from"),
        (
            "refunds.amount > 0",
            '    table: refunds\n    join: {refunds: "true"}',
            "both the checked table and in 'join'",
        ),
        ("orders.total > 0", '    join: {nope: "true"}', "'nope' does not exist"),
        (
            "orders.total > 0",
            '    join: {refunds: "refunds.oder_id = orders.id"}',
            "did you mean 'order_id'",
        ),
    ],
)
def test_unclear_rules_are_errors(text, extra, message):
    with pytest.raises(RuleError) as error:
        check(text, extra)
    assert message in str(error.value)


def test_mutual_references_are_settled_by_table():
    result = check("chicken.weight > egg.weight", "    table: egg")
    assert 'FROM "public"."egg"\nLEFT JOIN "public"."chicken"' in result.count_sql
