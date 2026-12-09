"""The plain schema text of M1's prompt and the baseline (ADR 0013).

Column names and data types only, read from information_schema with the data source's
own role (through the executor, sqlwarden.catalog). The agent uses the semantic layer
instead (sqlwarden.semantic).

The catalog only shows the role the columns it may read, so a configured table the role
cannot see is reported here, before any model call, instead of failing later.
"""

import re

import psycopg

from sqlwarden.catalog import SchemaError, information_schema_columns

__all__ = ["SchemaError", "describe_tables", "quote_name"]

_PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def describe_tables(conn: psycopg.Connection, schema: str, tables: tuple[str, ...]) -> str:
    columns: dict[str, list[str]] = {}
    for table, column, data_type in information_schema_columns(conn, schema, tables):
        columns.setdefault(table, []).append(f"  {quote_name(column)} {data_type}")
    missing = [t for t in tables if t not in columns]
    if missing:
        raise SchemaError(
            f"tables {missing} in schema {schema!r} do not exist or are not readable by this role"
        )
    return "\n\n".join(
        f"CREATE TABLE {quote_name(t)} (\n" + ",\n".join(columns[t]) + "\n);" for t in tables
    )


def quote_name(name: str) -> str:
    """A name as PostgreSQL needs it written: quoted unless plain lower case."""
    return name if _PLAIN_NAME.fullmatch(name) else '"' + name.replace('"', '""') + '"'
