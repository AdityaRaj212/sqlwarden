"""The only code that runs queries against a data source (design 3.1; ADR 0006, 0008).

Every query runs in a READ ONLY transaction with local timeouts and is always rolled
back. Inside that transaction:
1. `EXPLAIN (FORMAT JSON)` estimates its cost, without running it; above the source's
   `max_cost` the query is rejected (layer C). The estimate can be wrong, so the
   statement timeout stays the backstop.
2. The query runs through a server-side cursor. That matters twice: it uses the extended
   query protocol, so PostgreSQL itself refuses a second statement (verified in M0,
   tests/test_database.py), and it lets us fetch at most `row_limit + 1` rows; the extra
   row only signals truncation, so the SQL is never edited to add a LIMIT (layer E).
3. Rows are fetched in batches and their size counted; over `max_result_bytes` the
   result is refused. The database has already built each value by then, so this bounds
   what we hold, not what the server computes.

The executor does not judge SQL; the allowlist does that first. It must be safe even
when handed hostile SQL directly, which the tests and the red-team suite do.
"""

import time
from dataclasses import dataclass
from typing import Any, Literal

import psycopg

from sqlwarden.config import Limits

ERROR_TEXT_LIMIT = 300  # error text can quote data; keep it short (design 4.1)
FETCH_BATCH = 100  # rows per fetch, so the size cap can stop early


class DatabaseUnavailable(Exception):
    """The data source cannot be reached. Another attempt or model cannot help."""


type Row = tuple[Any, ...]


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: list[Row]
    truncated: bool
    duration_ms: int
    estimated_cost: float


@dataclass(frozen=True)
class QueryFailure:
    kind: Literal["cost_limit", "timeout", "result_too_large", "database_error"]
    message: str
    duration_ms: int
    estimated_cost: float | None = None
    # PostgreSQL's error code, such as 42703 (undefined column): the repair loop and the
    # failure categories use it instead of matching message text.
    sqlstate: str | None = None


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
            _restrict_transaction(conn, limits)
            outcome = _plan_and_fetch(conn, sql, limits, start)
            # Always roll back, even after a successful read: nothing a query did,
            # including session settings it changed, survives the transaction.
            raise psycopg.Rollback()
    except psycopg.errors.QueryCanceled:
        return QueryFailure("timeout", "statement timeout reached", _ms(start))
    except psycopg.Error as exc:
        if conn.broken or conn.closed:
            raise DatabaseUnavailable(_first_line(exc)) from exc
        message = _first_line(exc)[:ERROR_TEXT_LIMIT]
        return QueryFailure("database_error", message, _ms(start), sqlstate=exc.sqlstate)
    return outcome


def estimate_cost(conn: psycopg.Connection, sql: str) -> float:
    """The planner's total cost for `sql`, from EXPLAIN without ANALYZE (it does not run).

    The model's SQL is part of the EXPLAIN text, so it is sent with the extended query
    protocol (binary=True), which carries exactly one statement. It comes after the
    option list, so it cannot add options such as ANALYZE.
    """
    with conn.cursor(binary=True) as cur:
        cur.execute(f"EXPLAIN (FORMAT JSON) {sql}")
        row = cur.fetchone()
    if row is None:
        raise psycopg.DataError("EXPLAIN returned no plan")
    return float(row[0][0]["Plan"]["Total Cost"])


def result_bytes(rows: list[Row]) -> int:
    """Approximate size: characters of text, bytes of binary, length of other values' text."""
    total = 0
    for row in rows:
        for value in row:
            if value is None:
                continue
            total += len(value) if isinstance(value, str | bytes) else len(str(value))
    return total


def _restrict_transaction(conn: psycopg.Connection, limits: Limits) -> None:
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


def _plan_and_fetch(
    conn: psycopg.Connection, sql: str, limits: Limits, start: float
) -> QueryResult | QueryFailure:
    cost = estimate_cost(conn, sql)
    if cost > limits.max_cost:
        return QueryFailure(
            "cost_limit",
            f"estimated cost {cost:,.0f} is above the limit {limits.max_cost:,.0f}",
            _ms(start),
            cost,
        )
    rows: list[Row] = []
    size = 0
    with conn.cursor(name="sqlwarden_query") as cur:
        cur.execute(sql)
        columns = tuple(d.name for d in cur.description or ())
        while len(rows) <= limits.row_limit:
            batch = cur.fetchmany(min(FETCH_BATCH, limits.row_limit + 1 - len(rows)))
            if not batch:
                break
            size += result_bytes(batch)
            if size > limits.max_result_bytes:
                return QueryFailure(
                    "result_too_large",
                    f"result is larger than {limits.max_result_bytes:,} bytes",
                    _ms(start),
                    cost,
                )
            rows.extend(batch)
    truncated = len(rows) > limits.row_limit
    return QueryResult(columns, rows[: limits.row_limit], truncated, _ms(start), cost)


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__
