"""Opens the one PostgreSQL connection that a check uses.

The connection is set up so that a check cannot change data and cannot give a
misleading answer:

* The transaction is READ ONLY, so PostgreSQL itself refuses every write.
* It is REPEATABLE READ, so all rules see the same snapshot of the data.
* Every query has a time limit.
* Row-level security raises an error instead of quietly hiding rows.
* A connection that died silently is noticed after about a minute.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import IsolationLevel, conninfo, pq

from .config import DatabaseSettings
from .errors import DatabaseError

# Used unless the URL sets them.
_CONNECTION_DEFAULTS = {
    "application_name": "invariant",
    "connect_timeout": 10,
    # Without these, a check could hang for hours after a firewall or a failover
    # drops the connection. The last one is in milliseconds.
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60_000,
}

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
    parameters = {
        **_CONNECTION_DEFAULTS,
        **_parse_url(url),
        "client_encoding": "utf8",
    }
    try:
        connection = psycopg.connect(**parameters)
    except psycopg.Error as error:
        raise DatabaseError(f"cannot connect to the database: {error}") from error
    try:
        connection.read_only = True
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        _configure_transaction(connection, settings)
        yield connection
    finally:
        connection.close()


def _parse_url(url: str) -> dict[str, Any]:
    """Split the URL. Errors never repeat it, because it may hold a password."""
    try:
        parameters = conninfo.conninfo_to_dict(url)
    except psycopg.Error:
        raise DatabaseError(_url_problem(url)) from None
    # An unescaped '@' or '/' ends the password early. The rest of it lands in the
    # host or the port, and connection errors print those.
    hosts = str(parameters.get("host") or "").split(",")
    port = str(parameters.get("port") or "")
    if any("@" in host[1:] for host in hosts) or not re.fullmatch(r"[\d,]*", port):
        raise DatabaseError(_url_problem(url))
    return parameters


def _url_problem(url: str) -> str:
    problem = "the database URL is not valid"
    if match := re.match(r"postgres(?:ql)?(\+\w+)://", url):
        return f"{problem}: write it without '{match.group(1)}'"
    # Only look behind the last '@', where there cannot be a password.
    settings = url.rpartition("@")[2].partition("?")[2]
    names = [setting.partition("=")[0] for setting in settings.split("&")]
    known = {option.keyword.decode() for option in pq.Conninfo.get_defaults()}
    unknown = [name for name in names if name and name not in known | {"ssl"}]
    if unknown:
        return (
            f"{problem}: it ends with settings that PostgreSQL does not know: "
            + ", ".join(unknown)
        )
    return (
        f"{problem}. Expected: postgresql://user:password@host:5432/database. "
        "Write special characters in the password as codes, such as %40 for @"
    )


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
