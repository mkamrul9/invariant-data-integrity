"""Database fixtures.

Database tests run against the server in INVARIANT_TEST_DATABASE_URL. Each
database they need is created there under a unique name and dropped afterwards;
existing databases are never touched.
"""

import os
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo, sql

DEMO_SQL = Path(__file__).parent.parent / "demo-db" / "init.sql"


@pytest.fixture(scope="session")
def server_url():
    url = os.environ.get("INVARIANT_TEST_DATABASE_URL")
    if not url:
        message = "INVARIANT_TEST_DATABASE_URL is not set"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    return url


@pytest.fixture(scope="session")
def new_database(server_url):
    """Return a function that creates a database from SQL and returns its URL."""
    created = []

    def create(script):
        name = f"invariant_test_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(server_url, autocommit=True) as connection:
            connection.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(
                    sql.Identifier(name)
                )
            )
        created.append(name)
        url = conninfo.make_conninfo(server_url, dbname=name)
        with psycopg.connect(url, autocommit=True) as connection:
            connection.execute(script)
        return url

    yield create

    with psycopg.connect(server_url, autocommit=True) as connection:
        for name in created:
            connection.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.fixture(scope="session")
def demo_url(new_database):
    """The demo shop, including its intentional bugs. Tests must not change it."""
    return new_database(DEMO_SQL.read_text(encoding="utf-8"))
