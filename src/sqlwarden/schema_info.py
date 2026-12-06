"""Schema text for prompts, read from the catalog with the data source's own role.

M1's prompt uses plain column lists. M4 replaces this with the semantic layer.

The catalog only shows the role the columns it may read, so a configured table the role
cannot see is reported here, before any model call, instead of failing later.
"""

import re

import psycopg


class SchemaError(Exception):
    """Configuration and database disagree about the tables of a data source."""


_PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def describe_tables(conn: psycopg.Connection, schema: str, tables: tuple[str, ...]) -> str:
    rows = conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = ANY(%s)"
        " ORDER BY table_name, ordinal_position",
        (schema, list(tables)),
    ).fetchall()
    columns: dict[str, list[str]] = {}
    for table, column, data_type in rows:
        columns.setdefault(table, []).append(f"  {_quote(column)} {data_type}")
    missing = [t for t in tables if t not in columns]
    if missing:
        raise SchemaError(
            f"tables {missing} in schema {schema!r} do not exist or are not readable by this role"
        )
    return "\n\n".join(
        f"CREATE TABLE {_quote(t)} (\n" + ",\n".join(columns[t]) + "\n);" for t in tables
    )


def _quote(name: str) -> str:
    return name if _PLAIN_NAME.fullmatch(name) else '"' + name.replace('"', '""') + '"'
