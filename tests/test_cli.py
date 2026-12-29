import json
import os
import subprocess
import sys

import pytest
from rich.text import Text
from typer.testing import CliRunner

from invariant import __version__, cli
from invariant.config import load_config

HEALTHY = 'rules: [{name: healthy, check: "customers.id > 0"}]'
REFUNDS = '{name: refunds, check: "refunds.amount <= orders.total_amount"}'
VIOLATED = f"rules: [{REFUNDS}]"
BROKEN = f'rules: [{REFUNDS}, {{name: broken, check: "orders.nope > 0"}}]'


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return tmp_path


def invoke(*arguments, rules=None, url=None):
    if rules is not None:
        with open("invariant.yaml", "w", encoding="utf-8") as file:
            file.write(rules)
    environment = {"DATABASE_URL": url} if url else {}
    return CliRunner().invoke(cli.app, arguments, env=environment)


@pytest.mark.parametrize(("rules", "code"), [(HEALTHY, 0), (VIOLATED, 1), (BROKEN, 2)])
def test_check_exit_codes(demo_url, rules, code):
    result = invoke("check", rules=rules, url=demo_url)
    assert result.exit_code == code
    assert f"Exit code: {code}" in result.stdout


def test_check_as_json(demo_url):
    result = invoke("check", "--format", "json", rules=VIOLATED, url=demo_url)
    assert result.exit_code == 1
    document = json.loads(result.stdout)
    assert document["summary"]["violations"] == 1
    assert document["rules"][0]["samples"][0]["refunds.id"] == "2"


def test_check_selected_rules(demo_url):
    options = ["check", "--rule", "refunds", "--samples", "0"]
    result = invoke(*options, rules=BROKEN, url=demo_url)
    assert result.exit_code == 1
    assert "Rules: 1" in result.stdout
    assert "refunds.id=" not in result.stdout


def test_database_option_and_config_option(demo_url, folder):
    (folder / "other.yaml").write_text(HEALTHY, encoding="utf-8")
    result = invoke("check", "-c", "other.yaml", "-d", demo_url)
    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("arguments", "rules", "message"),
    [
        (["check"], None, "invariant.yaml does not exist"),
        (["check"], "rules: []", "at least one rule"),
        (["check"], HEALTHY, "no database to check"),
        (["check", "--rule", "nope"], HEALTHY, "no rule named 'nope'"),
        (["check", "-d", "nonsense"], HEALTHY, "URL is not valid"),
        (["check", "--samples", "-1"], HEALTHY, "--samples"),
        (["check", "--format", "xml"], HEALTHY, "--format"),
        (["validate", "--offline", "--show-sql"], HEALTHY, "needs a database"),
    ],
)
def test_failures_exit_with_2(arguments, rules, message):
    result = invoke(*arguments, rules=rules)
    assert result.exit_code == 2
    # On GitHub, Typer always adds colour codes.
    assert message in Text.from_ansi(result.stderr).plain
    assert result.stdout == ""


def test_failures_are_json_too():
    result = invoke("check", "--format", "json")
    assert result.exit_code == 2
    document = json.loads(result.stdout)
    assert document["status"] == "error"
    assert document["error"]["kind"] == "config"
    assert "does not exist" in document["error"]["message"]


@pytest.mark.parametrize(
    ("problem", "code"), [(RuntimeError("bug"), 2), (KeyboardInterrupt(), 130)]
)
def test_a_crash_never_looks_like_a_violation(monkeypatch, problem, code):
    def fail(*_):
        raise problem

    monkeypatch.setattr(cli, "run_check", fail)
    assert invoke("check", rules=HEALTHY, url="unused").exit_code == code


def test_validate(demo_url):
    good = invoke("validate", "--show-sql", rules=VIOLATED, url=demo_url)
    assert good.exit_code == 0
    assert 'LEFT JOIN "public"."orders"' in good.stdout
    assert "1 rule can be checked" in good.stdout

    bad = invoke("validate", rules=BROKEN, url=demo_url)
    assert bad.exit_code == 2
    assert "no column 'nope'" in bad.stdout
    assert "1 of 2 rules cannot be checked." in bad.stdout


def test_validate_offline():
    assert invoke("validate", "--offline", rules=BROKEN).exit_code == 0
    assert invoke("validate", "--offline", rules="rules: [x]").exit_code == 2


def test_init_creates_a_file_that_works(demo_url, folder):
    assert invoke("init").exit_code == 0
    assert len(load_config(folder / "invariant.yaml").rules) == 3
    assert invoke("validate", url=demo_url).exit_code == 0


def test_init_never_overwrites(folder):
    result = invoke("init", rules="mine")
    assert result.exit_code == 2
    assert (folder / "invariant.yaml").read_text(encoding="utf-8") == "mine"


def test_init_reports_an_unwritable_path():
    result = invoke("init", "missing/folder/rules.yaml")
    assert result.exit_code == 2
    assert "cannot write" in result.stderr


def test_version():
    result = invoke("--version")
    assert result.exit_code == 0
    assert result.stdout.strip() == f"invariant {__version__}"


@pytest.mark.parametrize("output", ["text", "json"])
def test_closed_output_never_looks_like_a_violation(demo_url, folder, output):
    """A pipe such as `invariant check | head -1` stops reading early."""
    (folder / "invariant.yaml").write_text(HEALTHY, encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "invariant", "check", "--format", output],
        env={
            **os.environ,
            "DATABASE_URL": demo_url,
            "PYTHONPATH": os.pathsep.join(sys.path),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    process.stdout.close()
    with process.stderr:
        assert process.stderr.read() == b""
    assert process.wait(timeout=60) == 2


def test_real_process_with_a_limited_encoding(new_database, folder):
    """Older consoles and CI logs cannot show every character in the data."""
    url = new_database(
        "CREATE TABLE people (id int PRIMARY KEY, name text);"
        "INSERT INTO people VALUES (1, 'কামরুল')"
    )
    (folder / "invariant.yaml").write_text(
        "rules: [{name: ascii, check: \"people.name = ''\"}]", encoding="utf-8"
    )
    process = subprocess.run(
        [sys.executable, "-m", "invariant", "check"],
        env={
            **os.environ,
            "DATABASE_URL": url,
            "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "cp1252",
            "PYTHONPATH": os.pathsep.join(sys.path),
        },
        capture_output=True,
        timeout=60,
    )
    output = process.stdout.decode("cp1252")
    assert process.returncode == 1, process.stderr
    assert "FAIL ascii: 1 violation in 1 row" in output
    assert r"people.name=\u0995" in output
