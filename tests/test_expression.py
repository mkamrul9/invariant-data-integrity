import pytest

from invariant.errors import ConfigError
from invariant.expression import (
    ColumnRef,
    TableRef,
    parse_expression,
    parse_query,
    parse_table,
)


def columns(text):
    return [str(ref) for ref in parse_expression(text).columns]


def test_finds_columns_from_several_tables():
    expression = parse_expression("refunds.amount <= orders.total_amount")
    assert expression.columns == (
        ColumnRef(TableRef("refunds"), "amount"),
        ColumnRef(TableRef("orders"), "total_amount"),
    )
    assert expression.tables == (TableRef("refunds"), TableRef("orders"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Orders.Total > 0", ["orders.total"]),
        ('"Orders"."Total" > 0', ["Orders.Total"]),
        ("billing.orders.total > 0", ["billing.orders.total"]),
        ("orders.total > 1.5", ["orders.total"]),
        ("orders.total>.5", ["orders.total"]),
        ("orders.a > 0 AND orders.a < 9", ["orders.a"]),
        ("orders.note <> 'refunds.amount; -- (('", ["orders.note"]),
        ("orders.note <> 'it''s refunds.amount'", ["orders.note"]),
        (r"orders.note <> E'it\'s refunds.amount'", ["orders.note"]),
        ("orders.note <> $$refunds.amount$$", ["orders.note"]),
        ("orders.note <> $a$x $$ refunds.amount$a$", ["orders.note"]),
        ("app.is_valid(orders.total)", ["orders.total"]),
        ("orders.kind::app.kind = 'x'", ["orders.kind"]),
        ("CAST(orders.kind AS app.kind) = 'x'", ["orders.kind"]),
        ("orders.name COLLATE pg_catalog.\"C\" > 'a'", ["orders.name"]),
        ("(orders.address).city = 'Dhaka'", ["orders.address"]),
    ],
)
def test_columns(text, expected):
    assert columns(text) == expected


def test_escaped_quote_does_not_end_an_escape_string():
    assert columns(r"orders.note = E'\' OR refunds.x = '") == ["orders.note"]


def test_names_inside_a_subquery_are_left_to_postgresql():
    text = (
        "(SELECT sum(refunds.amount) FROM refunds "
        "WHERE (refunds.order_id = orders.id)) <= orders.total_amount"
    )
    assert columns(text) == ["orders.total_amount"]


def test_bare_names_are_reported_separately():
    expression = parse_expression("total_amount::numeric > round(discount)")
    assert expression.columns == ()
    assert expression.bare_names == ("total_amount", "discount")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("orders.total > 0; DROP TABLE users", "';' is not allowed"),
        ("orders.total > 0) OR (1 = 1", "without a matching '('"),
        ("(orders.total > 0", "without a matching ')'"),
        ("orders.total > 0 -- comment", "comments are not allowed"),
        ("orders.total /* x */ > 0", "comments are not allowed"),
        ("orders.total > $1", "parameters such as $1"),
        ("orders.note = 'open", "unterminated quote"),
        ('orders."note = 1', "unterminated quote"),
        (r"orders.note = E'\'", "unterminated quote"),
        ("orders.note = $x$ open", "unterminated quote"),
        ("orders.total > 0 \\", "unexpected character"),
        ("a.b.c.d > 0", "too many parts"),
        ("   ", "empty"),
    ],
)
def test_rejects_unsafe_or_broken_text(text, message):
    with pytest.raises(ConfigError) as error:
        parse_expression(text)
    assert message in str(error.value)


def test_query_drops_one_trailing_semicolon():
    assert parse_query(" SELECT 1 ;\n") == "SELECT 1"


@pytest.mark.parametrize("text", ["DELETE FROM orders", "SELECT 1; SELECT 2", ";"])
def test_query_must_be_one_select(text):
    with pytest.raises(ConfigError):
        parse_query(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Orders", TableRef("orders")),
        ("billing.orders", TableRef("orders", "billing")),
        ('"Order Items"', TableRef("Order Items")),
    ],
)
def test_table_names(text, expected):
    assert parse_table(text) == expected


@pytest.mark.parametrize("text", ["orders o", "a.b.c", "orders.", "1"])
def test_invalid_table_names(text):
    with pytest.raises(ConfigError, match="is not a table name"):
        parse_table(text)
