"""Reads the SQL fragments that users write in `check`, `when` and `join`.

This is a tokenizer, not a SQL parser. PostgreSQL stays the authority on what
is valid SQL. The tokenizer does only two jobs:

1. Reject text that could break out of the place it is inserted into: an
   unbalanced parenthesis, a second statement, a comment or a parameter marker.
2. Find which tables and columns the fragment mentions, so that the engine can
   check them against the schema and work out the joins.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from .errors import ConfigError

_TOKEN = re.compile(
    r"""
      (?P<space>\s+)
    | (?P<comment>--|/\*)
    | (?P<string>[eE]'(?:[^'\\]|\\.|'')*'
                |'(?:[^']|'')*'
                |\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$)
    | (?P<quoted>"(?:[^"]|"")+")
    | (?P<number>(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
    | (?P<name>(?![eE]')[^\W\d][\w$]*)
    | (?P<cast>::)
    | (?P<dot>\.)
    | (?P<open>\()
    | (?P<close>\))
    | (?P<semicolon>;)
    | (?P<parameter>\$\d+)
    | (?P<operator>[-+*/<>=~!@\#%^&|`?:,\[\]])
    """,
    re.VERBOSE | re.DOTALL,
)

_SUBQUERY_STARTS = {"select", "with", "values", "table"}

# A name straight after one of these is a type, a collation or an alias.
_NOT_A_COLUMN_AFTER = {"as", "collate"}


@dataclass(frozen=True)
class TableRef:
    """A table as the user wrote it. `schema` is None when they left it out."""

    name: str
    schema: str | None = None

    def __str__(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


@dataclass(frozen=True)
class ColumnRef:
    table: TableRef
    column: str

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


@dataclass(frozen=True)
class Expression:
    """A checked SQL fragment and the names it uses outside any subquery."""

    text: str
    columns: tuple[ColumnRef, ...] = ()
    bare_names: tuple[str, ...] = ()

    @property
    def tables(self) -> tuple[TableRef, ...]:
        return tuple(dict.fromkeys(ref.table for ref in self.columns))


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str

    @property
    def is_identifier(self) -> bool:
        return self.kind in ("name", "quoted")

    @property
    def identifier(self) -> str:
        """The name as PostgreSQL stores it: unquoted names fold to lower case."""
        if self.kind == "quoted":
            return self.text[1:-1].replace('""', '"')
        return "".join(c.lower() if c.isascii() else c for c in self.text)

    def is_keyword(self, words: set[str]) -> bool:
        return self.kind == "name" and self.text.lower() in words


def parse_expression(text: str) -> Expression:
    """Check a boolean SQL expression and collect the columns it mentions."""
    tokens = _checked_tokens(text)
    if not tokens:
        raise ConfigError("the expression is empty")

    columns: list[ColumnRef] = []
    bare: list[str] = []
    for parts, previous, following in _outer_names(tokens):
        if following is not None and following.kind == "open":
            continue  # a function call
        if previous is not None and (
            previous.kind == "cast" or previous.is_keyword(_NOT_A_COLUMN_AFTER)
        ):
            continue
        if len(parts) == 1:
            bare.append(parts[0])
        elif len(parts) == 2:
            columns.append(ColumnRef(TableRef(parts[0]), parts[1]))
        elif len(parts) == 3:
            columns.append(ColumnRef(TableRef(parts[1], parts[0]), parts[2]))
        else:
            raise ConfigError(
                f"'{'.'.join(parts)}' has too many parts; "
                "use table.column or schema.table.column"
            )
    return Expression(
        text=text.strip(),
        columns=tuple(dict.fromkeys(columns)),
        bare_names=tuple(dict.fromkeys(bare)),
    )


def parse_query(text: str) -> str:
    """Check a full SELECT that returns the violating rows."""
    text = text.strip().removesuffix(";").rstrip()
    tokens = _checked_tokens(text)
    if not tokens or not tokens[0].is_keyword({"select", "with"}):
        raise ConfigError("the query must start with SELECT or WITH")
    return text


def parse_table(text: str) -> TableRef:
    """Read `orders`, `billing.orders` or a quoted form of either."""
    tokens = _checked_tokens(text)
    kinds = ["identifier" if t.is_identifier else t.kind for t in tokens]
    if kinds == ["identifier"]:
        return TableRef(tokens[0].identifier)
    if kinds == ["identifier", "dot", "identifier"]:
        return TableRef(tokens[2].identifier, tokens[0].identifier)
    raise ConfigError(f"'{text}' is not a table name")


def _checked_tokens(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    depth = 0
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            near = text[position : position + 20]
            if re.match(r"[eE]?'|[\"$]", near):
                raise ConfigError(f"unterminated quote near: {near}")
            raise ConfigError(f"unexpected character near: {near}")
        kind = match.lastgroup or ""
        if match.group("string") is not None:
            kind = "string"  # lastgroup would name the nested dollar-quote tag
        if kind == "comment":
            raise ConfigError("SQL comments are not allowed; use a YAML # comment")
        if kind == "semicolon":
            raise ConfigError("';' is not allowed; a rule is a single statement")
        if kind == "parameter":
            raise ConfigError(f"parameters such as {match.group()} are not allowed")
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
            if depth < 0:
                raise ConfigError("there is a ')' without a matching '('")
        if kind != "space":
            tokens.append(_Token(kind, match.group()))
        position = match.end()
    if depth:
        raise ConfigError("there is a '(' without a matching ')'")
    return tokens


def _outer_names(
    tokens: list[_Token],
) -> Iterator[tuple[list[str], _Token | None, _Token | None]]:
    """Yield each dotted name outside subqueries, with the tokens around it."""
    in_subquery: list[bool] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.kind == "open":
            starts_subquery = i + 1 < len(tokens) and tokens[i + 1].is_keyword(
                _SUBQUERY_STARTS
            )
            in_subquery.append(starts_subquery or any(in_subquery[-1:]))
        elif token.kind == "close":
            in_subquery.pop()
        elif token.is_identifier:
            start = i
            parts = [token.identifier]
            while (
                i + 2 < len(tokens)
                and tokens[i + 1].kind == "dot"
                and tokens[i + 2].is_identifier
            ):
                parts.append(tokens[i + 2].identifier)
                i += 2
            previous = tokens[start - 1] if start else None
            following = tokens[i + 1] if i + 1 < len(tokens) else None
            is_field_access = previous is not None and previous.kind == "dot"
            if not any(in_subquery[-1:]) and not is_field_access:
                yield parts, previous, following
        i += 1
