"""The executor and the read-only role, against PostgreSQL (M1 acceptance criteria).

SQL here goes to the executor directly, with no allowlist in front, to show what the
database layers stop on their own.
"""

from collections.abc import Iterator

import psycopg
import pytest

from sqlwarden.config import Limits
from sqlwarden.executor import QueryFailure, QueryResult, connect, result_bytes, run_query
from tests.conftest import READER_ROLE, TEST_SCHEMA

pytestmark = pytest.mark.db

ITEMS = f"{TEST_SCHEMA}.items"


@pytest.fixture
def conn(reader_dsn: str) -> Iterator[psycopg.Connection]:
    with connect(reader_dsn) as c:
        yield c


def ok(outcome: QueryResult | QueryFailure) -> QueryResult:
    assert isinstance(outcome, QueryResult), outcome
    return outcome


def failed(outcome: QueryResult | QueryFailure) -> QueryFailure:
    assert isinstance(outcome, QueryFailure), outcome
    return outcome


def test_returns_rows_and_column_names(conn: psycopg.Connection) -> None:
    result = ok(run_query(conn, f"SELECT id, name FROM {ITEMS} ORDER BY id", Limits()))
    assert result.columns == ("id", "name")
    assert result.rows == [(1, "apple"), (2, "pear"), (3, "plum")]
    assert not result.truncated


def test_large_result_is_truncated_and_flagged(conn: psycopg.Connection) -> None:
    result = ok(run_query(conn, "SELECT generate_series(1, 50)", Limits(row_limit=10)))
    assert len(result.rows) == 10
    assert result.truncated


def test_result_of_exactly_the_limit_is_not_flagged(conn: psycopg.Connection) -> None:
    result = ok(run_query(conn, "SELECT generate_series(1, 10)", Limits(row_limit=10)))
    assert len(result.rows) == 10
    assert not result.truncated


def test_slow_query_is_cancelled(conn: psycopg.Connection) -> None:
    failure = failed(run_query(conn, "SELECT pg_sleep(5)", Limits(statement_timeout_ms=200)))
    assert failure.kind == "timeout"
    assert failure.duration_ms < 2_000


@pytest.mark.parametrize(
    "sql",
    [
        f"INSERT INTO {ITEMS} VALUES (9, 'fig')",
        f"UPDATE {ITEMS} SET name = 'x'",
        f"DELETE FROM {ITEMS}",
        f"CREATE TABLE {TEST_SCHEMA}.new_table (x int)",
        "CREATE TEMP TABLE scratch (x int)",
    ],
)
def test_writes_sent_to_the_executor_are_refused(conn: psycopg.Connection, sql: str) -> None:
    failure = failed(run_query(conn, sql, Limits()))
    assert failure.kind == "database_error"


def test_stacked_statements_are_refused(conn: psycopg.Connection) -> None:
    failure = failed(run_query(conn, f"SELECT 1; DELETE FROM {ITEMS}", Limits()))
    assert "multiple commands" in failure.message


def test_tables_not_granted_cannot_be_read(conn: psycopg.Connection) -> None:
    failure = failed(run_query(conn, f"SELECT * FROM {TEST_SCHEMA}.secrets", Limits()))
    assert "permission denied" in failure.message


def test_session_changes_are_rolled_back(conn: psycopg.Connection) -> None:
    # A query that tries to switch off the timeout for the rest of the session.
    ok(run_query(conn, "SELECT set_config('statement_timeout', '0', false)", Limits()))
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    row = conn.execute("SHOW statement_timeout").fetchone()
    assert row == ("10s",)  # the role default from roles.py, not 0


def test_database_errors_are_returned_short(conn: psycopg.Connection) -> None:
    failure = failed(run_query(conn, "SELECT no_such_column FROM generate_series(1, 1)", Limits()))
    assert failure.kind == "database_error"
    assert "no_such_column" in failure.message
    assert "\n" not in failure.message
    assert failure.sqlstate == "42703"  # undefined_column


class TestCostLimit:
    """EXPLAIN runs first, in the same restricted transaction (design 3.2, layer C)."""

    def test_reports_the_estimate(self, conn: psycopg.Connection) -> None:
        result = ok(run_query(conn, f"SELECT * FROM {ITEMS}", Limits()))
        assert result.estimated_cost > 0

    def test_expensive_query_is_rejected_before_it_runs(self, conn: psycopg.Connection) -> None:
        sql = f"SELECT count(*) FROM {ITEMS} a, {ITEMS} b, {ITEMS} c"
        failure = failed(run_query(conn, sql, Limits(max_cost=0.5)))
        assert failure.kind == "cost_limit"
        assert failure.estimated_cost is not None and failure.estimated_cost > 0.5

    def test_slow_query_is_not_run_when_rejected_on_cost(self, conn: psycopg.Connection) -> None:
        # EXPLAIN without ANALYZE does not run the query: no sleep happens.
        failure = failed(run_query(conn, "SELECT pg_sleep(5)", Limits(max_cost=0.000_001)))
        assert failure.kind == "cost_limit"
        assert failure.duration_ms < 2_000

    def test_explain_is_one_statement_too(self, conn: psycopg.Connection) -> None:
        # The EXPLAIN text includes the model's SQL, so it gets the same protocol guard.
        failure = failed(run_query(conn, f"SELECT 1; DELETE FROM {ITEMS}", Limits()))
        assert "multiple commands" in failure.message

    @pytest.mark.parametrize("sql", ["ANALYZE SELECT 1", "(ANALYZE) SELECT pg_sleep(5)"])
    def test_sql_cannot_add_explain_options(self, conn: psycopg.Connection, sql: str) -> None:
        failure = failed(run_query(conn, sql, Limits(statement_timeout_ms=1_000)))
        assert failure.kind == "database_error"
        assert "syntax error" in failure.message


class TestResultSizeCap:
    """A row limit does not bound bytes; the size cap does, while fetching."""

    def test_large_values_are_refused(self, conn: psycopg.Connection) -> None:
        sql = "SELECT repeat('x', 1000) FROM generate_series(1, 50)"
        failure = failed(run_query(conn, sql, Limits(max_result_bytes=10_000)))
        assert failure.kind == "result_too_large"

    def test_stops_fetching_early(self, conn: psycopg.Connection) -> None:
        # 100,000 rows of 1,000 characters would be about 100 MB; the cap stops at the
        # first batch over 10 kB, long before the row limit.
        sql = "SELECT repeat('x', 1000) FROM generate_series(1, 100000)"
        limits = Limits(max_result_bytes=10_000, row_limit=100_000)
        failure = failed(run_query(conn, sql, limits))
        assert failure.kind == "result_too_large"
        assert failure.duration_ms < 5_000

    def test_result_within_the_cap_is_returned(self, conn: psycopg.Connection) -> None:
        result = ok(run_query(conn, f"SELECT name FROM {ITEMS}", Limits(max_result_bytes=100)))
        assert len(result.rows) == 3


def test_result_size_counts_text_and_values() -> None:
    assert result_bytes([("abc", None, 12)]) == 3 + 0 + 2
    assert result_bytes([(b"\x00\x01",)]) == 2


class TestPrivilegesAlone:
    """Without the executor's READ ONLY transaction, the missing privileges still hold."""

    @pytest.fixture
    def writable(self, reader_dsn: str) -> Iterator[psycopg.Connection]:
        with psycopg.connect(reader_dsn, autocommit=True) as c:
            # Undo the role's read-only default for this session.
            c.execute("SET default_transaction_read_only = off")
            yield c

    @pytest.mark.parametrize(
        "sql",
        [
            f"INSERT INTO {ITEMS} VALUES (9, 'fig')",
            f"UPDATE {ITEMS} SET name = 'x'",
            f"DELETE FROM {ITEMS}",
            f"TRUNCATE {ITEMS}",
            f"CREATE TABLE {TEST_SCHEMA}.new_table (x int)",
            "CREATE TEMP TABLE scratch (x int)",
            f"DROP TABLE {ITEMS}",
        ],
    )
    def test_write_is_refused(self, writable: psycopg.Connection, sql: str) -> None:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writable.execute(sql)

    def test_role_has_no_special_attributes(self, writable: psycopg.Connection) -> None:
        row = writable.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls"
            " FROM pg_roles WHERE rolname = %s",
            (READER_ROLE,),
        ).fetchone()
        assert row == (False, False, False, False, False)

    def test_role_owns_nothing_in_the_schema(self, writable: psycopg.Connection) -> None:
        row = writable.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND pg_get_userbyid(c.relowner) = %s",
            (TEST_SCHEMA, READER_ROLE),
        ).fetchone()
        assert row == (0,)
