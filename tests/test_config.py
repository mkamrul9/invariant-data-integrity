import pytest

from invariant.config import (
    DatabaseSettings,
    load_config,
    parse_config,
    resolve_database_url,
)
from invariant.errors import ConfigError
from invariant.expression import TableRef


def error_for(text):
    with pytest.raises(ConfigError) as error:
        parse_config(text)
    return str(error.value)


def rule_error(body):
    return error_for(f"rules:\n  - {{name: r, {body}}}")


def test_minimal_file_uses_defaults():
    config = parse_config('rules: [{name: positive, check: "orders.total > 0"}]')
    assert config.database == DatabaseSettings(None, "public", 30.0)
    (rule,) = config.rules
    assert rule.name == "positive"
    assert rule.check.text == "orders.total > 0"
    assert rule.null_is_violation is False


def test_full_rule():
    config = parse_config("""
database:
  url: postgresql://localhost/shop
  schema: sales
  statement_timeout: 2.5
rules:
  - name: paid_in_full
    description: Paid orders are fully paid.
    table: payments
    join:
      orders: "payments.order_id = orders.id"
    when: "orders.status = 'PAID'"
    check: "payments.amount >= orders.total_amount"
    on_null: fail
""")
    assert config.database.schema == "sales"
    assert config.database.statement_timeout == 2.5
    (rule,) = config.rules
    assert rule.table == TableRef("payments")
    assert rule.joins[0].table == TableRef("orders")
    assert rule.when.text == "orders.status = 'PAID'"
    assert rule.null_is_violation is True


def test_query_rule():
    config = parse_config('rules: [{name: r, query: "SELECT 1;"}]')
    assert config.rules[0].query == "SELECT 1"
    assert config.rules[0].check is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "expected a mapping"),
        ("- a", "expected a mapping"),
        ("rules: []", "at least one rule"),
        ("rules: {a: b}", "at least one rule"),
        ("rules: [", "invalid YAML"),
        ("ruels: []", "did you mean 'rules'?"),
        ("database: x\nrules: []", "'database' must be a mapping"),
        ("database: {uri: x}\nrules: []", "did you mean 'database.url'?"),
        ("database: {statement_timeout: 5s}", "number of seconds"),
        ("database: {statement_timeout: true}", "number of seconds"),
        ("database: {statement_timeout: 0}", "between"),
        ("rules: [x]", "rule 1: a rule must be a mapping"),
        ("rules: [{check: a.b}]", "rule 1: 'name' is missing"),
        ("rules: [{name: a b, check: a.b}]", "may only use letters"),
        ("rules: [{name: yes, check: a.b}]", "'name' must be text"),
    ],
)
def test_invalid_files(text, message):
    assert message in error_for(text)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("description: x", "either 'check' or 'query'"),
        ("check: a.b, query: SELECT 1", "either 'check' or 'query'"),
        ("chekc: a.b", "did you mean 'check'?"),
        ("check: true", "'check' must be text"),
        ("check: ''", "'check' is empty"),
        ("check: a.b, on_null: maybe", "'on_null' must be"),
        ("check: a.b, join: orders", "'join' must map"),
        ("check: a.b, join: {orders: 1}", "'join' must map"),
        ("check: a.b, join: {orders: a.b;}", "in 'join' for orders"),
        ("query: SELECT 1, when: a.b", "'when' only works with 'check'"),
        ("query: DROP TABLE x", "in 'query': the query must start with"),
        ("check: a.b; DROP TABLE x", "in 'check': ';' is not allowed"),
    ],
)
def test_invalid_rules(body, message):
    assert message in rule_error(body)


def test_duplicate_keys_are_an_error_instead_of_a_lost_check():
    message = error_for("rules:\n  - name: r\n    check: a.b\n    check: a.c")
    assert "duplicate key 'check'" in message


def test_every_broken_rule_is_reported_at_once():
    message = error_for(
        "rules:\n  - {name: one}\n  - {name: two, check: '('}\n"
        "  - {name: ok, check: a.b}\n  - {name: ok, check: a.b}"
    )
    assert "rule 1 (one)" in message
    assert "rule 2 (two)" in message
    assert "rule 4 (ok): another rule already has this name" in message


def test_anchors_and_merge_keys_work():
    config = parse_config("""
rules:
  - &base {name: a, table: orders, check: total > 0}
  - {<<: *base, name: b}
""")
    assert [rule.name for rule in config.rules] == ["a", "b"]
    assert config.rules[1].table == TableRef("orders")


def test_missing_file_suggests_init(tmp_path):
    with pytest.raises(ConfigError, match="invariant init"):
        load_config(tmp_path / "invariant.yaml")


def test_file_errors_name_the_file(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("rules: []", encoding="utf-8")
    with pytest.raises(ConfigError, match="bad.yaml"):
        load_config(path)


def test_url_precedence():
    environment = {"DATABASE_URL": "from-env", "PASSWORD": "secret"}
    in_file = DatabaseSettings(url="postgresql://u:${PASSWORD}@db/shop")
    assert resolve_database_url("flag", in_file, environment) == "flag"
    assert (
        resolve_database_url(None, in_file, environment)
        == "postgresql://u:secret@db/shop"
    )
    assert resolve_database_url(None, DatabaseSettings(), environment) == "from-env"


def test_url_errors():
    with pytest.raises(ConfigError, match="no database to check"):
        resolve_database_url(None, DatabaseSettings(), {})
    with pytest.raises(ConfigError, match="PASSWORD.*not set"):
        resolve_database_url(None, DatabaseSettings(url="x${PASSWORD}"), {})


def test_settings_do_not_print_the_url():
    assert "secret" not in repr(DatabaseSettings(url="postgresql://u:secret@db/x"))
