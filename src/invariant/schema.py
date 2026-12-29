"""Reads tables, columns and keys from PostgreSQL's system catalogs."""

import difflib
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg

from .database import Connection
from .errors import ConfigError, DatabaseError, RuleError
from .expression import TableRef

_TABLES = r"""
SELECT n.nspname::text,
       c.relname::text,
       coalesce(
           array_agg(a.attname::text ORDER BY a.attnum)
               FILTER (WHERE a.attname IS NOT NULL),
           '{}'
       )
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_attribute AS a
       ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND n.nspname <> 'information_schema'
  AND n.nspname NOT LIKE 'pg\_%'
GROUP BY n.nspname, c.relname
"""

_KEYS = """
SELECT con.contype::text,
       n.nspname::text,
       c.relname::text,
       (SELECT array_agg(a.attname::text ORDER BY k.position)
        FROM unnest(con.conkey) WITH ORDINALITY AS k (attnum, position)
        JOIN pg_catalog.pg_attribute AS a
          ON a.attrelid = con.conrelid AND a.attnum = k.attnum),
       pn.nspname::text,
       pc.relname::text,
       (SELECT array_agg(a.attname::text ORDER BY k.position)
        FROM unnest(con.confkey) WITH ORDINALITY AS k (attnum, position)
        JOIN pg_catalog.pg_attribute AS a
          ON a.attrelid = con.confrelid AND a.attnum = k.attnum)
FROM pg_catalog.pg_constraint AS con
JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_class AS pc ON pc.oid = con.confrelid
LEFT JOIN pg_catalog.pg_namespace AS pn ON pn.oid = pc.relnamespace
WHERE con.contype IN ('p', 'f')
  -- A key that points to a partitioned table is listed again for each partition.
  AND NOT EXISTS (
      SELECT FROM pg_catalog.pg_constraint AS whole
      WHERE whole.oid = con.conparentid AND whole.conrelid = con.conrelid
  )
ORDER BY n.nspname, c.relname, con.conname
"""


@dataclass(frozen=True)
class Table:
    ref: TableRef  # always has a schema
    columns: tuple[str, ...]
    primary_key: tuple[str, ...] = ()


@dataclass(frozen=True)
class ForeignKey:
    child: TableRef
    child_columns: tuple[str, ...]
    parent: TableRef
    parent_columns: tuple[str, ...]


class Schema:
    """The tables a rule may use, looked up the way the user writes them."""

    def __init__(
        self,
        tables: Iterable[Table],
        foreign_keys: Iterable[ForeignKey] = (),
        default_schema: str = "public",
    ) -> None:
        self._tables = {table.ref: table for table in tables}
        self._foreign_keys: dict[TableRef, list[ForeignKey]] = {}
        for key in foreign_keys:
            keys = self._foreign_keys.setdefault(key.child, [])
            if key not in keys:  # the same key is sometimes declared twice
                keys.append(key)
        self.default_schema = default_schema

    def table(self, ref: TableRef) -> Table:
        qualified = TableRef(ref.name, ref.schema or self.default_schema)
        table = self._tables.get(qualified)
        if table is None:
            known = [t.name for t in self._tables if t.schema == qualified.schema]
            raise RuleError(
                f"table '{ref}' does not exist in schema '{qualified.schema}'"
                + _suggestion(ref.name, known)
            )
        return table

    def require_column(self, table: Table, column: str) -> None:
        if column not in table.columns:
            raise RuleError(
                f"table '{table.ref.name}' has no column '{column}'"
                + _suggestion(column, table.columns)
            )

    def foreign_keys_from(self, child: TableRef) -> list[ForeignKey]:
        return self._foreign_keys.get(child, [])


def load_schema(connection: Connection, default_schema: str) -> Schema:
    try:
        table_rows = connection.execute(_TABLES).fetchall()
        key_rows = connection.execute(_KEYS).fetchall()
    except psycopg.Error as error:
        raise DatabaseError(f"cannot read the database schema: {error}") from error

    primary_keys: dict[TableRef, tuple[str, ...]] = {}
    foreign_keys: list[ForeignKey] = []
    for kind, schema, name, columns, parent_schema, parent, parent_columns in key_rows:
        ref = TableRef(name, schema)
        if kind == "p":
            primary_keys[ref] = tuple(columns)
        else:
            foreign_keys.append(
                ForeignKey(
                    child=ref,
                    child_columns=tuple(columns),
                    parent=TableRef(parent, parent_schema),
                    parent_columns=tuple(parent_columns),
                )
            )

    tables = [
        Table(ref, tuple(columns), primary_keys.get(ref, ()))
        for schema, name, columns in table_rows
        for ref in [TableRef(name, schema)]
    ]
    if not any(table.ref.schema == default_schema for table in tables):
        raise ConfigError(
            f"schema '{default_schema}' does not exist or has no tables; "
            "set database.schema in the rules file"
        )
    return Schema(tables, foreign_keys, default_schema)


def _suggestion(name: str, known: Iterable[str]) -> str:
    close = difflib.get_close_matches(name, list(known), n=1)
    return f"; did you mean '{close[0]}'?" if close else ""
