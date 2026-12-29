"""Opens the one PostgreSQL connection that a check uses.

The connection is set up so that a check cannot change data and cannot give a
misleading answer:

* The transaction is READ ONLY, so PostgreSQL itself refuses every write.
* It is REPEATABLE READ, so all rules see the same snapshot of the data.
* Every query has a time limit.
* Row-level security raises an error instead of quietly hiding rows.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import IsolationLevel, conninfo

from .config import DatabaseSettings
from .errors import DatabaseError

CONNECT_TIMEOUT_SECONDS = 10

Connection = psycopg.Connection[tuple[Any, ...]]


@dataclass(frozen=True)
class DatabaseInfo:
    """What a report may show about the database. Never includes credentials."""

    server_version: str
    host: str
    port: int
    name: str


@contextmanager
def open_connection(url: str, settings: DatabaseSettings) -> Iterator[Connection]:
    """Connect, start the read-only transaction, and always close at the end."""
    try:
        parameters = conninfo.conninfo_to_dict(url)
    except psycopg.Error:
        # libpq quotes parts of the URL in its message, possibly the password.
        raise DatabaseError(
            "the database URL is not valid. "
            "Expected: postgresql://user:password@host:5432/database"
        ) from None
    parameters.setdefault("connect_timeout", CONNECT_TIMEOUT_SECONDS)
    parameters.setdefault("application_name", "invariant")
    parameters["client_encoding"] = "utf8"

    try:
        connection = psycopg.connect(**parameters)  # type: ignore[arg-type]
    except psycopg.Error as error:
        raise DatabaseError(f"cannot connect to the database: {error}") from error
    try:
        connection.read_only = True
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        _configure_transaction(connection, settings)
        yield connection
    finally:
        connection.close()


def _configure_transaction(connection: Connection, settings: DatabaseSettings) -> None:
    # set_config(..., true) lasts for this transaction only, which keeps it safe
    # behind a connection pooler such as PgBouncer.
    options = {
        "statement_timeout": f"{round(settings.statement_timeout * 1000)}ms",
        "search_path": f"{quote_identifier(settings.schema)}, public",
        "row_security": "off",
        "standard_conforming_strings": "on",  # the tokenizer relies on this
    }
    try:
        for name, value in options.items():
            connection.execute("SELECT set_config(%s, %s, true)", (name, value))
    except psycopg.Error as error:
        raise DatabaseError(f"cannot prepare the connection: {error}") from error


def describe(connection: Connection) -> DatabaseInfo:
    info = connection.info
    version = info.parameter_status("server_version") or "unknown"
    return DatabaseInfo(
        server_version=version.split()[0],
        host=info.host,
        port=info.port,
        name=info.dbname,
    )


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
