from conftest import DEMO_SQL

from invariant.config import load_config
from invariant.engine import run_check


def test_the_demo_finds_exactly_the_planted_bugs(demo_url):
    config = load_config(DEMO_SQL.parent / "demo.yaml")
    result = run_check(demo_url, config.database, config.rules)
    violations = {r.rule.name: r.violations for r in result.rules}
    assert [r.error for r in result.rules if r.error] == []
    assert violations == {
        "valid_order_status": 0,
        "order_total_is_not_negative": 1,
        "refund_within_order": 1,
        "shipped_after_ordered": 1,
        "payment_belongs_to_an_order": 1,
        "paid_orders_are_paid_in_full": 1,
        "no_duplicate_payments": 0,
    }
