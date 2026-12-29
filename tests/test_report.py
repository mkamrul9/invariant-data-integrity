import io
import json
from datetime import UTC, datetime

import pytest
from rich.console import Console

from invariant.config import parse_config
from invariant.database import DatabaseInfo
from invariant.engine import CheckResult, RuleResult, Status
from invariant.report import exit_code, print_result, result_as_dict, to_json

RULE, QUERY_RULE = parse_config("""
rules:
  - name: refund_limit
    description: A refund can never exceed its order.
    check: "refunds.amount <=\\n  orders.total"
    when: "orders.status = 'PAID'"
  - {name: duplicates, query: SELECT 1}
""").rules

PASSED = RuleResult(RULE, Status.PASSED, 0.1, rows_checked=1200)
VIOLATED = RuleResult(
    RULE,
    Status.VIOLATED,
    0.1,
    rows_checked=3,
    violations=3,
    undecided=1,
    samples=({"refunds.id": "7", "orders.total": None},),
)
BROKEN = RuleResult(RULE, Status.ERROR, 0.1, error="syntax error")
FOUND = RuleResult(QUERY_RULE, Status.VIOLATED, 0.1, violations=1)


def result(*rules):
    database = DatabaseInfo("16.4", "db.internal", 5432, "shop")
    return CheckResult(database, datetime(2026, 1, 2, tzinfo=UTC), 1.23456, rules)


def text_of(*rules, encoding="utf-8"):
    stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    print_result(Console(file=stream), result(*rules))
    stream.seek(0)
    return stream.read()


@pytest.mark.parametrize(
    ("rules", "code"),
    [
        ([PASSED], 0),
        ([PASSED, VIOLATED], 1),
        ([PASSED, BROKEN], 2),
        ([VIOLATED, BROKEN], 2),
    ],
)
def test_exit_codes(rules, code):
    assert exit_code(result(*rules)) == code


def test_healthy_report():
    text = text_of(PASSED)
    assert "Database: PostgreSQL 16.4, shop on db.internal:5432" in text
    assert "Records checked: 1,200" in text
    assert "✓ refund_limit (1,200 rows)" in text
    assert "No violations found." in text
    assert text.endswith("Exit code: 0\n")


def test_violation_report():
    text = text_of(VIOLATED, FOUND)
    assert "✗ refund_limit: 3 violations in 3 rows" in text
    assert "    A refund can never exceed its order.\n" in text
    assert "    check: refunds.amount <= orders.total\n" in text
    assert "    when: orders.status = 'PAID'\n" in text
    assert "    - refunds.id=7, orders.total=NULL\n    - and 2 more\n" in text
    assert "1 row could not be decided, because a value was NULL" in text
    assert "✗ duplicates: 1 violation\n" in text
    assert "4 violations found in 2 rules." in text


def test_error_report():
    text = text_of(BROKEN, FOUND)
    assert "! refund_limit: could not be checked\n    syntax error\n" in text
    assert "1 violation found in 1 rule. 1 rule could not be checked." in text


def test_output_that_cannot_show_symbols():
    text = text_of(PASSED, VIOLATED, BROKEN, encoding="cp1252")
    assert "ok refund_limit" in text
    assert "FAIL refund_limit" in text
    assert "ERROR refund_limit" in text


def test_data_cannot_control_the_terminal():
    hostile = "\x1b[2J[red]x[/red]\r\n" + "y" * 200
    sample = {"refunds.id": hostile}
    text = text_of(
        RuleResult(RULE, Status.VIOLATED, 0, violations=1, samples=(sample,))
    )
    assert "\x1b" not in text
    assert r"\x1b[2J[red]x[/red]\r\nyyy" in text
    assert "y" * 81 not in text


def test_json_document():
    document = json.loads(to_json(result_as_dict(result(PASSED, VIOLATED, BROKEN))))
    assert document["status"] == "error"
    assert document["exit_code"] == 2
    assert document["started_at"] == "2026-01-02T00:00:00.000+00:00"
    assert document["duration_seconds"] == 1.235
    assert document["database"]["name"] == "shop"
    assert document["summary"] == {
        "rules": 3,
        "passed": 1,
        "violated": 1,
        "errors": 1,
        "rows_checked": 1203,
        "violations": 3,
    }
    violated = document["rules"][1]
    assert violated["status"] == "violated"
    assert violated["undecided"] == 1
    assert violated["samples"] == [{"refunds.id": "7", "orders.total": None}]
    assert document["rules"][2]["error"] == "syntax error"
