"""The only code that runs queries against a data source (design 3.1; ADR 0006, 0008).

Every query runs in a READ ONLY transaction with local timeouts, through a server-side
cursor, and is always rolled back. The server-side cursor matters twice:
- it uses the extended query protocol, so PostgreSQL itself refuses a second statement
  (verified in M0, tests/test_database.py);
- it lets us fetch at most `row_limit + 1` rows; the extra row only signals truncation,
  so the SQL is never edited to add a LIMIT.

The executor does not judge SQL; the allowlist does that first. It must be safe even
when handed hostile SQL directly, which the tests do.
"""

import time
from dataclasses import dataclass
from typing import Any, Literal

import psycopg

from sqlwarden.config import Limits

ERROR_TEXT_LIMIT = 300  # error text can quote data; keep it short (design 4.1)


class DatabaseUnavailable(Exception):
    """The data source cannot be reached. Another attempt or model cannot help."""


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    truncated: bool
    duration_ms: int


@dataclass(frozen=True)
class QueryFailure:
    kind: Literal["timeout", "database_error"]
    message: str
    duration_ms: int


def connect(dsn: str) -> psycopg.Connection:
    """A connection for the executor. Autocommit, so each `transaction()` is a real BEGIN."""
    try:
        return psycopg.connect(
            dsn, autocommit=True, connect_timeout=5, application_name="sqlwarden"
        )
    except psycopg.OperationalError as exc:
        raise DatabaseUnavailable(_first_line(exc)) from exc


def run_query(conn: psycopg.Connection, sql: str, limits: Limits) -> QueryResult | QueryFailure:
    if not conn.autocommit:
        raise ValueError("run_query needs an autocommit connection (see connect())")
    start = time.perf_counter()
    try:
        with conn.transaction():
            # Must be the first statement of the transaction.
            conn.execute("SET TRANSACTION READ ONLY")
            # set_config(..., true) is SET LOCAL with bound parameters.
            conn.execute(
                "SELECT set_config('statement_timeout', %s, true),"
                " set_config('lock_timeout', %s, true),"
                " set_config('idle_in_transaction_session_timeout', %s, true),"
                " set_config('cursor_tuple_fraction', '1.0', true)",
                (
                    str(limits.statement_timeout_ms),
                    str(limits.lock_timeout_ms),
                    str(limits.idle_in_transaction_timeout_ms),
                ),
            )
            with conn.cursor(name="sqlwarden_query") as cur:
                cur.execute(sql)
                rows = cur.fetchmany(limits.row_limit + 1)
                columns = tuple(d.name for d in cur.description or ())
            # Always roll back, even after a successful read: nothing a query did,
            # including session settings it changed, survives the transaction.
            raise psycopg.Rollback()
    except psycopg.errors.QueryCanceled:
        return QueryFailure("timeout", "statement timeout reached", _ms(start))
    except psycopg.Error as exc:
        if conn.broken or conn.closed:
            raise DatabaseUnavailable(_first_line(exc)) from exc
        return QueryFailure("database_error", _first_line(exc)[:ERROR_TEXT_LIMIT], _ms(start))
    truncated = len(rows) > limits.row_limit
    return QueryResult(columns, rows[: limits.row_limit], truncated, _ms(start))


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__
