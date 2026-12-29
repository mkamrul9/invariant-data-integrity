"""Turns a rule into SQL that searches for rows where the rule is false.

Works on plain data (a rule and a schema) and never touches a connection.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from .config import Rule
from .database import quote_identifier
from .errors import RuleError
from .expression import ColumnRef, Expression, TableRef
from .schema import ForeignKey, Schema, Table

_SYSTEM_COLUMNS = {"ctid", "xmin", "xmax", "cmin", "cmax", "tableoid"}


@dataclass(frozen=True)
class CompiledRule:
    """The two queries for one rule.

    `count_sql` returns (violated, row count) pairs, where violated is NULL for
    rows that could not be decided. For a `query` rule it returns one pair.
    `sample_sql` returns the violating rows, and the caller adds a LIMIT.
    `sample_columns` names its columns, or is None to use the query's own names.
    """

    count_sql: str
    sample_sql: str
    sample_columns: tuple[str, ...] | None = None


@dataclass(frozen=True)
class _Route:
    """How to get from the checked table to one of its ancestors."""

    keys: tuple[ForeignKey, ...] = ()
    is_ambiguous: bool = False


def compile_rule(rule: Rule, schema: Schema) -> CompiledRule:
    if rule.query is not None:
        source = f"FROM (\n{rule.query}\n) AS violating_rows"
        return CompiledRule(
            count_sql=f"SELECT true AS violated, count(*)\n{source}",
            sample_sql=f"SELECT *\n{source}",
        )
    if rule.check is None:
        raise RuleError("the rule has neither 'check' nor 'query'")

    conditions = [rule.check] + ([rule.when] if rule.when else [])
    explicit = {schema.table(join.table).ref: join.on for join in rule.joins}
    _require_columns([*conditions, *explicit.values()], schema)

    mentioned = _tables_in([*conditions, *explicit.values()], schema)
    targets = [ref for ref in mentioned if ref not in explicit]
    base = _find_base(rule, schema, targets, explicit)

    lines = [f"FROM {_quote_table(base.ref)}"]
    for key in _foreign_key_joins(base.ref, targets, schema, explicit):
        lines.append(f"LEFT JOIN {_quote_table(key.parent)} ON {_key_condition(key)}")
    for ref, condition in explicit.items():
        lines.append(f"LEFT JOIN {_quote_table(ref)} ON ({condition.text})")
    source = "\n".join(lines)
    scope = f"({rule.when.text})" if rule.when else None

    # NOT makes PostgreSQL insist that the check is a boolean, and grouping by it
    # evaluates the check once per row.
    count_sql = f"SELECT NOT ({rule.check.text}) AS violated, count(*)\n{source}"
    if scope:
        count_sql += f"\nWHERE {scope}"
    count_sql += "\nGROUP BY 1"

    is_violated = (
        f"({rule.check.text}) IS NOT TRUE"
        if rule.null_is_violation
        else f"NOT ({rule.check.text})"
    )
    shown = _sample_columns(base, conditions, schema)
    sample_sql = (
        f"SELECT {', '.join(_quote_column(ref) for ref in shown)}\n{source}\n"
        f"WHERE {f'{scope} AND ' if scope else ''}{is_violated}"
    )
    if base.primary_key:
        keys = (_quote_column(ColumnRef(base.ref, c)) for c in base.primary_key)
        sample_sql += f"\nORDER BY {', '.join(keys)}"
    return CompiledRule(
        count_sql=count_sql,
        sample_sql=sample_sql,
        sample_columns=tuple(_label(ref, schema) for ref in shown),
    )


def _require_columns(expressions: Iterable[Expression], schema: Schema) -> None:
    for expression in expressions:
        for ref in expression.columns:
            table = schema.table(ref.table)
            if ref.column not in _SYSTEM_COLUMNS:
                schema.require_column(table, ref.column)


def _tables_in(expressions: Iterable[Expression], schema: Schema) -> list[TableRef]:
    refs = (schema.table(ref).ref for e in expressions for ref in e.tables)
    return list(dict.fromkeys(refs))


def _find_base(
    rule: Rule,
    schema: Schema,
    targets: list[TableRef],
    explicit: dict[TableRef, Expression],
) -> Table:
    """Find the table whose rows are checked: the one that points to the others."""
    if rule.table is not None:
        table = schema.table(rule.table)
        if table.ref in explicit:
            raise RuleError(f"'{rule.table}' is both the checked table and in 'join'")
        return table
    if not targets:
        raise RuleError(
            "cannot tell which table to check; "
            "set 'table', or write columns as table.column"
        )
    candidates = [
        ref
        for ref in targets
        if set(targets) <= _routes_from(ref, schema, explicit).keys()
    ]
    if len(candidates) == 1:
        return schema.table(candidates[0])

    names = ", ".join(_table_label(ref, schema) for ref in targets)
    if candidates:
        raise RuleError(
            f"{names} point to each other, so any of them could be checked; "
            "set 'table' to choose"
        )
    raise RuleError(
        f"no foreign keys lead from one of these tables to the others: {names}. "
        "Set 'table' and compare with a subquery, or describe the link in 'join'"
    )


def _routes_from(
    base: TableRef, schema: Schema, blocked: Iterable[TableRef]
) -> dict[TableRef, _Route]:
    """Find the shortest child-to-parent route to every ancestor of `base`."""
    blocked = set(blocked)
    routes = {base: _Route()}
    frontier = [base]
    while frontier:
        reached: dict[TableRef, _Route] = {}
        for ref in frontier:
            for key in schema.foreign_keys_from(ref):
                if key.parent in routes or key.parent in blocked:
                    continue
                reached[key.parent] = _Route(
                    keys=(*routes[ref].keys, key),
                    is_ambiguous=routes[ref].is_ambiguous or key.parent in reached,
                )
        routes.update(reached)
        frontier = list(reached)
    return routes


def _foreign_key_joins(
    base: TableRef,
    targets: list[TableRef],
    schema: Schema,
    explicit: Iterable[TableRef],
) -> list[ForeignKey]:
    routes = _routes_from(base, schema, explicit)
    keys: dict[ForeignKey, None] = {}
    for target in targets:
        route = routes.get(target)
        start, end = _table_label(base, schema), _table_label(target, schema)
        if route is None:
            raise RuleError(
                f"no foreign key leads from '{start}' to '{end}'; "
                "describe the link in 'join', or use a subquery"
            )
        if route.is_ambiguous:
            raise RuleError(
                f"foreign keys lead from '{start}' to '{end}' in more than one way; "
                "choose one in 'join'"
            )
        keys.update(dict.fromkeys(route.keys))
    return list(keys)


def _sample_columns(
    base: Table, conditions: list[Expression], schema: Schema
) -> list[ColumnRef]:
    """Show the primary key and the values the rule looked at, and nothing else."""
    shown = [ColumnRef(base.ref, column) for column in base.primary_key]
    for expression in conditions:
        shown += [
            ColumnRef(schema.table(ref.table).ref, ref.column)
            for ref in expression.columns
        ]
        shown += [
            ColumnRef(base.ref, name)
            for name in expression.bare_names
            if name in base.columns
        ]
    if not shown:
        shown = [ColumnRef(base.ref, column) for column in base.columns]
    return list(dict.fromkeys(shown))


def _key_condition(key: ForeignKey) -> str:
    pairs = zip(key.child_columns, key.parent_columns, strict=True)
    return " AND ".join(
        f"{_quote_column(ColumnRef(key.child, child))} = "
        f"{_quote_column(ColumnRef(key.parent, parent))}"
        for child, parent in pairs
    )


def _quote_table(ref: TableRef) -> str:
    return f"{quote_identifier(ref.schema or '')}.{quote_identifier(ref.name)}"


def _quote_column(ref: ColumnRef) -> str:
    return f"{_quote_table(ref.table)}.{quote_identifier(ref.column)}"


def _table_label(ref: TableRef, schema: Schema) -> str:
    return ref.name if ref.schema == schema.default_schema else str(ref)


def _label(ref: ColumnRef, schema: Schema) -> str:
    return f"{_table_label(ref.table, schema)}.{ref.column}"
