"""Loads the rules file and turns it into validated, immutable objects.

Nothing here talks to a database. Whether the tables and columns really exist
is checked later, against the live schema.
"""

import difflib
import re
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml

from .errors import ConfigError
from .expression import (
    Expression,
    TableRef,
    parse_expression,
    parse_query,
    parse_table,
)

DEFAULT_CONFIG_PATH = Path("invariant.yaml")
DEFAULT_SCHEMA = "public"
DEFAULT_TIMEOUT_SECONDS = 30.0

_RULE_NAME = re.compile(r"[\w.-]+")
_ENV_VARIABLE = re.compile(r"\$\{([^}]*)\}")

_TOP_LEVEL_KEYS = ("database", "rules")
_DATABASE_KEYS = ("url", "schema", "statement_timeout")
_RULE_KEYS = (
    "name",
    "description",
    "check",
    "when",
    "table",
    "join",
    "on_null",
    "query",
)
_CHECK_ONLY_KEYS = ("when", "table", "join", "on_null")

T = TypeVar("T")


@dataclass(frozen=True)
class Join:
    table: TableRef
    on: Expression


@dataclass(frozen=True)
class Rule:
    """One business rule. Exactly one of `check` and `query` is set."""

    name: str
    description: str | None = None
    check: Expression | None = None
    query: str | None = None
    when: Expression | None = None
    table: TableRef | None = None
    joins: tuple[Join, ...] = ()
    null_is_violation: bool = False


@dataclass(frozen=True)
class DatabaseSettings:
    url: str | None = field(default=None, repr=False)  # may hold a password
    schema: str = DEFAULT_SCHEMA
    statement_timeout: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class Config:
    database: DatabaseSettings
    rules: tuple[Rule, ...]


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"{path} does not exist. Create one with: invariant init"
        ) from None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    try:
        return parse_config(text)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def parse_config(text: str) -> Config:
    try:
        document = yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as error:
        raise ConfigError(f"invalid YAML: {error}") from error
    if not isinstance(document, dict):
        raise ConfigError("expected a mapping with a 'rules' list")
    _reject_unknown_keys(document, _TOP_LEVEL_KEYS)

    database = _parse_database(document.get("database"))
    entries = document.get("rules")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("'rules' must be a list with at least one rule")

    # Report every broken rule at once, so they can be fixed in one pass.
    rules: dict[str, Rule] = {}
    problems: list[str] = []
    for position, entry in enumerate(entries, start=1):
        try:
            rule = _parse_rule(entry)
            if rule.name in rules:
                raise ConfigError("another rule already has this name")
            rules[rule.name] = rule
        except ConfigError as error:
            problems.append(f"{_label(entry, position)}: {error}")
    if problems:
        raise ConfigError("\n  ".join(["invalid rules", *problems]))
    return Config(database=database, rules=tuple(rules.values()))


def resolve_database_url(
    option: str | None, settings: DatabaseSettings, environment: Mapping[str, str]
) -> str:
    """Pick the connection URL: command line, then rules file, then DATABASE_URL."""
    if option:
        return option
    if settings.url:
        return _expand_variables(settings.url, environment)
    if environment.get("DATABASE_URL"):
        return environment["DATABASE_URL"]
    raise ConfigError(
        "no database to check. Set DATABASE_URL, pass --database-url, "
        "or add database.url to the rules file"
    )


def _expand_variables(value: str, environment: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if not environment.get(name):
            raise ConfigError(
                f"database.url uses ${{{name}}}, but that variable is not set"
            )
        return environment[name]

    return _ENV_VARIABLE.sub(replace, value)


def _parse_database(section: Any) -> DatabaseSettings:
    if section is None:
        return DatabaseSettings()
    if not isinstance(section, dict):
        raise ConfigError("'database' must be a mapping")
    _reject_unknown_keys(section, _DATABASE_KEYS, "database.")
    timeout = section.get("statement_timeout", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, int | float):
        raise ConfigError("database.statement_timeout must be a number of seconds")
    if not 0.001 <= timeout <= 86_400:
        raise ConfigError(
            "database.statement_timeout must be between 0.001 and 86400 seconds"
        )
    return DatabaseSettings(
        url=_optional_text(section, "url"),
        schema=_optional_text(section, "schema") or DEFAULT_SCHEMA,
        statement_timeout=float(timeout),
    )


def _parse_rule(entry: Any) -> Rule:
    if not isinstance(entry, dict):
        raise ConfigError("a rule must be a mapping with 'name' and 'check'")
    _reject_unknown_keys(entry, _RULE_KEYS)

    name = _optional_text(entry, "name")
    if name is None:
        raise ConfigError("'name' is missing")
    if not _RULE_NAME.fullmatch(name):
        raise ConfigError("'name' may only use letters, digits, '_', '-' and '.'")

    if ("check" in entry) == ("query" in entry):
        raise ConfigError("a rule needs either 'check' or 'query', and not both")
    description = _optional_text(entry, "description")
    if "query" in entry:
        extra = [key for key in _CHECK_ONLY_KEYS if key in entry]
        if extra:
            raise ConfigError(f"'{extra[0]}' only works with 'check', not 'query'")
        return Rule(
            name=name,
            description=description,
            query=_parse_with(parse_query, entry, "query"),
        )

    on_null = entry.get("on_null", "ignore")
    if on_null not in ("ignore", "fail"):
        raise ConfigError("'on_null' must be 'ignore' or 'fail'")
    return Rule(
        name=name,
        description=description,
        check=_parse_with(parse_expression, entry, "check"),
        when=_parse_with(parse_expression, entry, "when"),
        table=_parse_with(parse_table, entry, "table"),
        joins=_parse_joins(entry.get("join")),
        null_is_violation=on_null == "fail",
    )


def _parse_joins(section: Any) -> tuple[Join, ...]:
    if section is None:
        return ()
    if not isinstance(section, dict):
        raise ConfigError(
            "'join' must map each table to its condition, "
            'such as orders: "payments.order_id = orders.id"'
        )
    joins = []
    for table, condition in section.items():
        if not isinstance(table, str) or not isinstance(condition, str):
            raise ConfigError("'join' must map a table name to a SQL condition")
        try:
            joins.append(Join(parse_table(table), parse_expression(condition)))
        except ConfigError as error:
            raise ConfigError(f"in 'join' for {table}: {error}") from error
    return tuple(joins)


def _parse_with(
    parser: Callable[[str], T], entry: dict[Any, Any], key: str
) -> T | None:
    if key not in entry:
        return None
    text = _optional_text(entry, key)
    if text is None:
        raise ConfigError(f"'{key}' is empty")
    try:
        return parser(text)
    except ConfigError as error:
        raise ConfigError(f"in '{key}': {error}") from error


def _optional_text(section: dict[Any, Any], key: str) -> str | None:
    value = section.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"'{key}' must be text; put quotes around it")
    return value.strip() or None


def _reject_unknown_keys(
    section: dict[Any, Any], allowed: tuple[str, ...], prefix: str = ""
) -> None:
    for key in section:
        if key not in allowed:
            close = difflib.get_close_matches(str(key), allowed, n=1)
            hint = (
                f"did you mean '{prefix}{close[0]}'?"
                if close
                else f"allowed: {', '.join(allowed)}"
            )
            raise ConfigError(f"unknown key '{prefix}{key}'; {hint}")


def _label(entry: Any, position: int) -> str:
    name = entry.get("name") if isinstance(entry, dict) else None
    return f"rule {position} ({name})" if name else f"rule {position}"


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader keeps the last of two equal keys, which would drop a rule's check."""

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        seen = set()
        for key_node, _ in node.value:
            if isinstance(key_node, yaml.ScalarNode) and key_node.value != "<<":
                if key_node.value in seen:
                    raise yaml.constructor.ConstructorError(
                        None,
                        None,
                        f"duplicate key '{key_node.value}'",
                        key_node.start_mark,
                    )
                seen.add(key_node.value)
        return super().construct_mapping(node, deep=deep)
