import psycopg
import pytest

from invariant.config import DatabaseSettings
from invariant.database import describe, open_connection
from invariant.errors import ConfigError, DatabaseError, RuleError
from invariant.expression import TableRef
from invariant.schema import ForeignKey, load_schema

SETTINGS = DatabaseSettings()


def test_invalid_url_is_reported_without_repeating_it():
    with pytest.raises(DatabaseError) as error:
        with open_connection("admin:hunter2@db/x", SETTINGS):  # no postgresql://
            pass
    assert "not valid" in str(error.value)
    assert "hunter2" not in str(error.value)


@pytest.mark.parametrize(
    ("url", "hint"),
    [
        ("postgresql://u:hunter2@h/db?schema=x&sslmode=require", "know: schema$"),
        ("postgresql+psycopg://u:hunter2@h/db", r"without '\+psycopg'"),
        ("postgresql://u:hunter2%zz@h/db", "%40 for @"),
        ("postgresql://u:x@hunter2@127.0.0.1:1/db", "%40 for @"),
        ("postgresql://u:hunter2/x@127.0.0.1:1/db", "%40 for @"),
    ],
)
def test_common_url_mistakes_are_explained(url, hint):
    with pytest.raises(DatabaseError, match=f"not valid.*{hint}") as error:
        with open_connection(url, SETTINGS):
            pass
    assert "hunter2" not in str(error.value)


def test_unreachable_server():
    url = "postgresql://u:hunter2@127.0.0.1:1/x?connect_timeout=2"
    with pytest.raises(DatabaseError, match="cannot connect") as error:
        with open_connection(url, SETTINGS):
            pass
    assert "hunter2" not in str(error.value)


def test_describe(demo_url):
    with open_connection(demo_url, SETTINGS) as connection:
        info = describe(connection)
    assert info.name.startswith("invariant_test_")
    assert info.server_version[0].isdigit()


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO customers (email) VALUES ('x@example.com')",
        "DROP TABLE refunds",
        "SELECT nextval('orders_id_seq')",
        "SELECT set_config('transaction_read_only', 'off', false)",
    ],
)
def test_nothing_can_be_written(demo_url, statement):
    with open_connection(demo_url, SETTINGS) as connection:
        with pytest.raises(psycopg.Error, match="read-only|read-write"):
            connection.execute(statement)


def test_a_dead_network_is_noticed(demo_url):
    with open_connection(f"{demo_url} keepalives_count=5", SETTINGS) as connection:
        parameters = connection.info.get_parameters()
    assert parameters["keepalives_idle"] == "30"
    assert parameters["keepalives_count"] == "5"  # the user's own choice wins


def test_queries_have_a_time_limit(demo_url):
    settings = DatabaseSettings(statement_timeout=0.05)
    with open_connection(demo_url, settings) as connection:
        with pytest.raises(psycopg.errors.QueryCanceled):
            connection.execute("SELECT pg_sleep(5)")


def test_all_queries_see_one_snapshot(new_database):
    url = new_database("CREATE TABLE t (id int)")
    count = "SELECT count(*) FROM t"
    with open_connection(url, SETTINGS) as connection:
        assert connection.execute(count).fetchone() == (0,)
        with psycopg.connect(url, autocommit=True) as writer:
            writer.execute("INSERT INTO t VALUES (1)")
        assert connection.execute(count).fetchone() == (0,)


def test_connection_is_closed_after_an_error(demo_url):
    with pytest.raises(ValueError):
        with open_connection(demo_url, SETTINGS) as connection:
            raise ValueError
    assert connection.closed


def test_load_schema(demo_url):
    with open_connection(demo_url, SETTINGS) as connection:
        schema = load_schema(connection, "public")
    refunds = schema.table(TableRef("refunds"))
    assert refunds.ref == TableRef("refunds", "public")
    assert refunds.columns == ("id", "order_id", "amount", "created_at")
    assert refunds.primary_key == ("id",)
    assert schema.foreign_keys_from(refunds.ref) == [
        ForeignKey(
            TableRef("refunds", "public"),
            ("order_id",),
            TableRef("orders", "public"),
            ("id",),
        )
    ]


def test_unknown_names_get_a_suggestion(demo_url):
    with open_connection(demo_url, SETTINGS) as connection:
        schema = load_schema(connection, "public")
    with pytest.raises(RuleError, match="did you mean 'orders'"):
        schema.table(TableRef("order"))
    with pytest.raises(RuleError, match="did you mean 'total_amount'"):
        schema.require_column(schema.table(TableRef("orders")), "total_amuont")


def test_unusual_schemas(new_database):
    url = new_database("""
        CREATE SCHEMA "Sales Data";
        CREATE TABLE "Sales Data".parent (a int, b int, gone int, PRIMARY KEY (b, a));
        ALTER TABLE "Sales Data".parent DROP COLUMN gone;
        CREATE TABLE "Sales Data".child (
            x int, y int, FOREIGN KEY (y, x) REFERENCES "Sales Data".parent (b, a)
        );
        CREATE VIEW "Sales Data".empty_view AS SELECT;
        """)
    settings = DatabaseSettings(schema="Sales Data")
    with open_connection(url, settings) as connection:
        schema = load_schema(connection, settings.schema)
        connection.execute("SELECT x FROM child")  # found through search_path
    parent = schema.table(TableRef("parent"))
    assert parent.columns == ("a", "b")
    assert parent.primary_key == ("b", "a")
    (key,) = schema.foreign_keys_from(schema.table(TableRef("child")).ref)
    assert (key.child_columns, key.parent_columns) == (("y", "x"), ("b", "a"))
    assert schema.table(TableRef("empty_view")).columns == ()


def test_missing_default_schema(demo_url):
    with open_connection(demo_url, SETTINGS) as connection:
        with pytest.raises(ConfigError, match="schema 'sales' does not exist"):
            load_schema(connection, "sales")
