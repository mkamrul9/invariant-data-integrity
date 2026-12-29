import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime
from itertools import islice

import psycopg
import pytest
from typer.testing import CliRunner

from invariant import cli
from invariant.config import parse_config
from invariant.database import DatabaseInfo
from invariant.engine import CheckResult, RuleResult, Status
from invariant.errors import DatabaseError
from invariant.watch import watch

RULES = """
rules:
  - {name: positive, check: "orders.total >= 0"}
  - {name: has_id, check: "orders.id > 0"}
"""
RULE, OTHER = parse_config(RULES).rules

GOOD = RuleResult(RULE, Status.PASSED, 0)
ONE_BAD = RuleResult(RULE, Status.VIOLATED, 0, violations=1)
TWO_BAD = RuleResult(RULE, Status.VIOLATED, 0, violations=2)
BROKEN = RuleResult(RULE, Status.ERROR, 0, error="timeout")
OTHER_GOOD = RuleResult(OTHER, Status.PASSED, 0)


def rounds_for(*outcomes):
    pending = iter(outcomes)

    def check():
        outcome = next(pending)
        if isinstance(outcome, Exception):
            raise outcome
        database = DatabaseInfo("16", "h", 1, "d")
        return CheckResult(database, datetime.now(UTC), 0, (outcome, OTHER_GOOD))

    pauses = []
    rounds = list(islice(watch(check, 5, pauses.append), len(outcomes)))
    assert pauses == [5] * (len(outcomes) - 1)
    return rounds


@pytest.mark.parametrize(
    ("outcomes", "changes"),
    [
        ([GOOD, GOOD], [0, 0]),
        ([ONE_BAD, ONE_BAD], [1, 0]),
        ([GOOD, ONE_BAD, TWO_BAD, GOOD], [0, 1, 1, 1]),
        ([GOOD, BROKEN, GOOD], [0, 1, 1]),
        ([ONE_BAD, DatabaseError("down"), ONE_BAD], [1, 0, 0]),
        ([GOOD, DatabaseError("down"), ONE_BAD], [0, 0, 1]),
    ],
)
def test_only_changes_are_reported(outcomes, changes):
    assert [len(r.changed) for r in rounds_for(*outcomes)] == changes


def test_an_outage_does_not_end_the_loop():
    down, up = rounds_for(DatabaseError("down"), GOOD)
    assert down.result is None and str(down.error) == "down"
    assert up.result is not None and up.error is None


@pytest.fixture
def shop_url(new_database):
    return new_database(
        "CREATE TABLE orders (id int PRIMARY KEY, total int);"
        "INSERT INTO orders VALUES (1, 10)"
    )


@pytest.fixture
def rules_file(tmp_path):
    path = tmp_path / "invariant.yaml"
    path.write_text(RULES, encoding="utf-8")
    return str(path)


def run_sql(url, statement):
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(statement)


def watch_command(monkeypatch, arguments, *between_checks):
    """Run `invariant watch`, calling one function in each pause."""
    pauses = iter(between_checks)
    monkeypatch.setattr(
        cli,
        "watch_rounds",
        lambda check, interval: watch(check, interval, lambda _: next(pauses)()),
    )
    return CliRunner().invoke(cli.app, ["watch", *arguments])


def test_watch_as_text(monkeypatch, shop_url, rules_file):
    result = watch_command(
        monkeypatch,
        ["-c", rules_file, "-d", shop_url],
        lambda: run_sql(shop_url, "UPDATE orders SET total = -1"),
        lambda: None,
        lambda: run_sql(shop_url, "UPDATE orders SET total = 1"),
        lambda: signal.raise_signal(signal.SIGTERM),
    )
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == "Rules: 2. Checking every 60 seconds."
    assert lines[1].endswith("Z  No violations found.")
    assert lines[2].endswith("Z  1 violation found in 1 rule.")
    assert lines[3] == "✗ positive: 1 violation in 1 row"
    assert lines[5] == "    - orders.id=1, orders.total=-1"
    assert lines[6].endswith("Z  1 violation found in 1 rule.")  # nothing new
    assert lines[7].endswith("Z  No violations found.")
    assert lines[8] == "✓ positive (1 row)"
    assert len(lines) == 9


def test_watch_survives_an_unreachable_database(monkeypatch, rules_file):
    url = "postgresql://u:hunter2@127.0.0.1:1/x?connect_timeout=2"

    def stop():
        raise KeyboardInterrupt

    result = watch_command(
        monkeypatch, ["-c", rules_file, "-d", url, "-f", "json"], stop
    )
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert document["status"] == "error"
    assert document["changed"] == []
    assert document["started_at"]
    assert "hunter2" not in result.output


def test_watch_needs_a_valid_rules_file(tmp_path):
    result = CliRunner().invoke(cli.app, ["watch", "-c", str(tmp_path / "no.yaml")])
    assert result.exit_code == 2


def test_watch_as_a_real_process(shop_url, rules_file):
    process = subprocess.Popen(
        [sys.executable, "-m", "invariant", "watch", "-i", "1", "-f", "json"]
        + ["-c", rules_file],
        env={
            **os.environ,
            "DATABASE_URL": shop_url,
            "PYTHONPATH": os.pathsep.join(sys.path),
        },
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        first = json.loads(process.stdout.readline())
        assert (first["status"], first["changed"]) == ("passed", [])
        run_sql(shop_url, "INSERT INTO orders VALUES (2, -5)")
        for line in process.stdout:
            document = json.loads(line)
            if document["changed"]:
                break
        assert document["changed"] == ["positive"]
        assert document["rules"][0]["samples"] == [
            {"orders.id": "2", "orders.total": "-5"}
        ]
        process.terminate()
        code = process.wait(timeout=20)
        if sys.platform != "win32":  # Windows has no SIGTERM to catch
            assert code == 0
    finally:
        process.kill()
        process.stdout.close()
