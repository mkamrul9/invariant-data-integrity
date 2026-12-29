"""Runs rules against the database and collects what they found."""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import psycopg

from .config import DatabaseSettings, Rule
from .database import Connection, DatabaseInfo, describe, open_connection
from .errors import DatabaseError, RuleError
from .schema import Schema, load_schema
from .sqlgen import CompiledRule, compile_rule

DEFAULT_SAMPLE_LIMIT = 5

# Values are kept exactly as PostgreSQL prints them. Python cannot represent all
# of them ('infinity' timestamps, for one), and bad data is what we look for.
Sample = dict[str, str | None]


class Status(StrEnum):
    PASSED = "passed"
    VIOLATED = "violated"
    ERROR = "error"  # the rule could not be checked


@dataclass(frozen=True)
class RuleResult:
    rule: Rule
    status: Status
    duration: float
    rows_checked: int | None = None  # None for `query` rules and errors
    violations: int = 0
    undecided: int = 0  # rows where the check was NULL
    samples: tuple[Sample, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class CheckResult:
    database: DatabaseInfo
    started_at: datetime
    duration: float
    rules: tuple[RuleResult, ...]

    def count(self, status: Status) -> int:
        return sum(result.status is status for result in self.rules)

    @property
    def rows_checked(self) -> int:
        return sum(result.rows_checked or 0 for result in self.rules)

    @property
    def violations(self) -> int:
        return sum(result.violations for result in self.rules)

    @property
    def status(self) -> Status:
        """An error outranks a violation: the check as a whole is incomplete."""
        for status in (Status.ERROR, Status.VIOLATED):
            if self.count(status):
                return status
        return Status.PASSED


@dataclass(frozen=True)
class RuleValidation:
    rule: Rule
    compiled: CompiledRule | None
    error: str | None


def run_check(
    url: str,
    settings: DatabaseSettings,
    rules: Sequence[Rule],
    sample_limit: int = DEFAULT_SAMPLE_LIMIT,
) -> CheckResult:
    """Check every rule against one snapshot. One broken rule does not stop the rest."""
    started_at = datetime.now(UTC)
    started = time.monotonic()
    with open_connection(url, settings) as connection:
        database = describe(connection)
        schema = load_schema(connection, settings.schema)
        results = tuple(
            _check_rule(connection, schema, settings, rule, sample_limit)
            for rule in rules
        )
    return CheckResult(database, started_at, time.monotonic() - started, results)


def validate_rules(
    url: str, settings: DatabaseSettings, rules: Sequence[Rule]
) -> list[RuleValidation]:
    """Let PostgreSQL plan every rule without reading any data."""
    validations = []
    with open_connection(url, settings) as connection:
        schema = load_schema(connection, settings.schema)
        for rule in rules:
            compiled = error = None
            try:
                compiled = compile_rule(rule, schema)
                with connection.transaction():
                    _execute(connection, f"EXPLAIN {compiled.count_sql}")
            except RuleError as rule_error:
                error = str(rule_error)
            except psycopg.Error as database_error:
                error = _explain(connection, database_error, settings)
            validations.append(RuleValidation(rule, compiled, error))
    return validations


def _check_rule(
    connection: Connection,
    schema: Schema,
    settings: DatabaseSettings,
    rule: Rule,
    sample_limit: int,
) -> RuleResult:
    started = time.monotonic()
    counts: dict[bool | None, int] = {}
    samples: tuple[Sample, ...] = ()
    error = None
    try:
        compiled = compile_rule(rule, schema)
        with connection.transaction():  # a savepoint, so the next rule can still run
            for violated, count in _execute(connection, compiled.count_sql):
                counts[violated] = count
            violations = counts.get(True, 0)
            if rule.null_is_violation:
                violations += counts.get(None, 0)
            if violations and sample_limit:
                samples = _fetch_samples(connection, compiled, sample_limit)
    except RuleError as rule_error:
        error = str(rule_error)
    except psycopg.Error as database_error:
        error = _explain(connection, database_error, settings)

    duration = time.monotonic() - started
    if error is not None:
        return RuleResult(rule, Status.ERROR, duration, error=error)
    return RuleResult(
        rule=rule,
        status=Status.VIOLATED if violations else Status.PASSED,
        duration=duration,
        rows_checked=None if rule.query else sum(counts.values()),
        violations=violations,
        undecided=0 if rule.null_is_violation else counts.get(None, 0),
        samples=samples,
    )


def _execute(connection: Connection, query: str) -> list[tuple[Any, ...]]:
    # Binary results select PostgreSQL's extended protocol, which refuses more
    # than one statement per call.
    return connection.execute(query.encode(), binary=True).fetchall()


def _fetch_samples(
    connection: Connection, compiled: CompiledRule, limit: int
) -> tuple[Sample, ...]:
    # With parameters, psycopg reads '%' as a placeholder, so double the real ones.
    query = compiled.sample_sql.replace("%", "%%") + "\nLIMIT %s"
    cursor = connection.execute(query.encode(), (limit,))
    result = cursor.pgresult
    if result is None or cursor.description is None:
        return ()
    names = compiled.sample_columns or _unique([c.name for c in cursor.description])
    rows = []
    for row in range(result.ntuples):
        values = (result.get_value(row, column) for column in range(result.nfields))
        texts = (None if v is None else v.decode("utf-8", "replace") for v in values)
        rows.append(dict(zip(names, texts, strict=True)))
    return tuple(rows)


def _unique(names: list[str]) -> list[str]:
    """Number repeated column names, so that no value replaces another."""
    seen: dict[str, int] = {}
    unique = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        unique.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return unique


def _explain(
    connection: Connection, error: psycopg.Error, settings: DatabaseSettings
) -> str:
    if connection.closed:
        raise DatabaseError(f"the connection was lost: {error}") from error
    message = error.diag.message_primary or str(error)
    if isinstance(error, psycopg.errors.QueryCanceled):
        limit = f"{settings.statement_timeout:g}"
        return f"{message} (database.statement_timeout is {limit} seconds)"
    if error.diag.message_hint:
        message += f" ({error.diag.message_hint})"
    return message
