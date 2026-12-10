"""Catalog reads and sample values, with the data source's own read-only role (M4).

Every statement here goes through `executor.run_query`, like the model's SQL: a READ ONLY
transaction with timeouts, always rolled back. The SQL is fixed and written here, names
and values are quoted by psycopg, so it does not pass the allowlist (which would reject
the catalog tables it reads).

- Columns come from pg_attribute, filtered by `has_column_privilege`: a column the role
  cannot read is not described, so it cannot be asked for.
- Keys come from pg_constraint. Only keys between the tables asked for are reported.
- Sample values: the first few distinct non-null values of a column, cast to text and
  truncated. They are database contents, so they are untrusted (design 4.2).
- Distinct values for the value index (ADR 0019): every distinct value of a short text
  column, or nothing if there are too many or one is too long. This scans the whole
  column, so the cost limit is lifted for this fixed query; the statement timeout of
  the source still bounds it, and a column that times out is skipped.
"""

from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from sqlwarden.config import Limits
from sqlwarden.executor import QueryFailure, QueryResult, run_query


class SchemaError(Exception):
    """Configuration, semantic files and database disagree about a data source's tables."""


# Catalog queries are small and trusted, so only the row limit matters.
CATALOG_LIMITS = Limits(row_limit=100_000, max_result_bytes=100_000_000, max_cost=float("inf"))
SAMPLE_ROWS = 100  # rows read to find distinct values; LIMIT keeps the scan short
SAMPLE_COUNT = 3
SAMPLE_CHARS = 40
INDEX_VALUES = 1_000  # ADR 0019: more distinct values than this is free text or names
INDEX_CHARS = 60


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool
    comment: str | None


@dataclass(frozen=True)
class Table:
    name: str
    comment: str | None
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]


@dataclass(frozen=True)
class ForeignKey:
    table: str
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]


_COLUMNS = """
SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       col_description(c.oid, a.attnum), obj_description(c.oid, 'pg_class')
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = {schema} AND c.relname = ANY({tables})
  AND has_column_privilege(c.oid, a.attnum, 'SELECT')
ORDER BY c.relname, a.attnum
"""

# Primary and foreign keys, with column names in the constraint's order.
_KEYS = """
SELECT con.contype, c.relname,
       ARRAY(SELECT a.attname FROM unnest(con.conkey) WITH ORDINALITY AS k(num, pos)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num
             ORDER BY k.pos),
       fc.relname,
       ARRAY(SELECT a.attname FROM unnest(con.confkey) WITH ORDINALITY AS k(num, pos)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num
             ORDER BY k.pos)
FROM pg_catalog.pg_constraint con
JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_class fc ON fc.oid = con.confrelid
LEFT JOIN pg_catalog.pg_namespace fn ON fn.oid = fc.relnamespace
WHERE n.nspname = {schema} AND c.relname = ANY({tables}) AND con.contype IN ('p', 'f')
  AND (con.contype = 'p' OR (fn.nspname = {schema} AND fc.relname = ANY({tables})))
ORDER BY c.relname, con.conname
"""

# The plain schema of M1's prompt and the baseline (ADR 0013), unchanged since M1.
_INFORMATION_SCHEMA = """
SELECT table_name, column_name, data_type FROM information_schema.columns
WHERE table_schema = {schema} AND table_name = ANY({tables})
ORDER BY table_name, ordinal_position
"""


def read_tables(conn: psycopg.Connection, schema: str, tables: tuple[str, ...]) -> dict[str, Table]:
    """The tables, in the order given, with the columns the role can read."""
    rows = _catalog(conn, _COLUMNS, schema, tables)
    columns: dict[str, list[Column]] = {}
    comments: dict[str, str | None] = {}
    for table, name, type_, nullable, comment, table_comment in rows:
        columns.setdefault(table, []).append(Column(name, type_, nullable, comment))
        comments[table] = table_comment
    _check_found(schema, tables, columns)
    keys = _catalog(conn, _KEYS, schema, tables)
    primary = {table: tuple(cols) for kind, table, cols, _, _ in keys if kind == "p"}
    return {t: Table(t, comments[t], tuple(columns[t]), primary.get(t, ())) for t in tables}


def read_foreign_keys(
    conn: psycopg.Connection, schema: str, tables: tuple[str, ...]
) -> list[ForeignKey]:
    rows = _catalog(conn, _KEYS, schema, tables)
    return [
        ForeignKey(table, tuple(cols), ref_table, tuple(ref_cols))
        for kind, table, cols, ref_table, ref_cols in rows
        if kind == "f"
    ]


def information_schema_columns(
    conn: psycopg.Connection, schema: str, tables: tuple[str, ...]
) -> list[tuple[str, str, str]]:
    return [
        (str(t), str(c), str(d)) for t, c, d in _catalog(conn, _INFORMATION_SCHEMA, schema, tables)
    ]


def sample_values(
    conn: psycopg.Connection,
    schema: str,
    table: str,
    column: str,
    limits: Limits,
    count: int = SAMPLE_COUNT,
    chars: int = SAMPLE_CHARS,
) -> tuple[str, ...]:
    """Up to `count` distinct values from the first SAMPLE_ROWS non-null ones, truncated."""
    statement = sql.SQL("SELECT {col}::text FROM {table} WHERE {col} IS NOT NULL LIMIT {n}").format(
        col=sql.Identifier(column),
        table=sql.Identifier(schema, table),
        n=sql.Literal(SAMPLE_ROWS),
    )
    outcome = run_query(
        conn, statement.as_string(conn), limits.model_copy(update={"row_limit": SAMPLE_ROWS})
    )
    if isinstance(outcome, QueryFailure):
        raise SchemaError(f"sampling {table}.{column} failed: {outcome.kind}: {outcome.message}")
    seen: list[str] = []
    for (value,) in outcome.rows:
        text = _truncate(" ".join(str(value).split()), chars)
        if text not in seen:
            seen.append(text)
        if len(seen) == count:
            break
    return tuple(seen)


def distinct_values(
    conn: psycopg.Connection,
    schema: str,
    table: str,
    column: str,
    limits: Limits,
    max_values: int = INDEX_VALUES,
    max_chars: int = INDEX_CHARS,
) -> tuple[str, ...] | str:
    """Every distinct non-null value of a column, sorted, or why the column is skipped."""
    statement = sql.SQL(
        "SELECT DISTINCT {col}::text FROM {table} WHERE {col} IS NOT NULL LIMIT {n}"
    ).format(
        col=sql.Identifier(column),
        table=sql.Identifier(schema, table),
        n=sql.Literal(max_values + 1),
    )
    outcome = run_query(
        conn,
        statement.as_string(conn),
        limits.model_copy(update={"row_limit": max_values + 1, "max_cost": float("inf")}),
    )
    if isinstance(outcome, QueryFailure):
        if outcome.kind == "timeout":
            return "timed out"
        raise SchemaError(f"reading {table}.{column} failed: {outcome.kind}: {outcome.message}")
    values = [str(value) for (value,) in outcome.rows]
    if len(values) > max_values or outcome.truncated:
        return f"more than {max_values:,} values"
    if any(len(v) > max_chars for v in values):
        return f"a value longer than {max_chars} characters"
    return tuple(sorted(values))


def _truncate(text: str, chars: int) -> str:
    return text if len(text) <= chars else text[:chars] + "…"


def _catalog(
    conn: psycopg.Connection, template: str, schema: str, tables: tuple[str, ...]
) -> list[tuple[Any, ...]]:
    statement = sql.SQL(template).format(
        schema=sql.Literal(schema), tables=sql.Literal(list(tables))
    )
    outcome = run_query(conn, statement.as_string(conn), CATALOG_LIMITS)
    if isinstance(outcome, QueryFailure):
        raise SchemaError(f"cannot read the catalog: {outcome.kind}: {outcome.message}")
    if outcome.truncated:
        raise SchemaError("the catalog result is larger than the catalog row limit")
    return _rows(outcome)


def _rows(result: QueryResult) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in result.rows]


def _check_found(schema: str, tables: tuple[str, ...], found: dict[str, Any]) -> None:
    missing = [t for t in tables if t not in found]
    if missing:
        raise SchemaError(
            f"tables {missing} in schema {schema!r} do not exist or are not readable by this role"
        )
