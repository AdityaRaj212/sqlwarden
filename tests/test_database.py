"""M0 checks against the real PostgreSQL server.

The stacked-statement tests record how the driver behaves today, including the unsafe
path, so a driver or server upgrade that changes it makes these tests fail.
"""

import os
from collections.abc import Callable, Iterator

import psycopg
import pytest

pytestmark = pytest.mark.db

PROBE_TABLE = "m0_stacked_statement_probe"
STACKED = f"SELECT 1; CREATE TABLE {PROBE_TABLE} ()"


def _table_exists(conn: psycopg.Connection, name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (name,)).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.fixture
def clean_conn(admin_conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    admin_conn.execute(f"DROP TABLE IF EXISTS {PROBE_TABLE}")
    yield admin_conn
    admin_conn.execute(f"DROP TABLE IF EXISTS {PROBE_TABLE}")


def test_server_is_the_expected_version(admin_conn: psycopg.Connection) -> None:
    # 18 is the development server; scripts/test_versions.sh sets the version it runs on,
    # so a run can never report a version it did not test.
    major = int(os.environ.get("SQLWARDEN_TEST_PG_MAJOR", "18"))
    row = admin_conn.execute("SHOW server_version_num").fetchone()
    assert row is not None
    assert major * 10000 <= int(row[0]) < (major + 1) * 10000


def test_simple_protocol_runs_every_statement(clean_conn: psycopg.Connection) -> None:
    """The unsafe path: execute() without parameters uses the simple query protocol.

    This is why sqlwarden must never pass model SQL to a plain execute().
    """
    clean_conn.cursor().execute(STACKED)
    assert _table_exists(clean_conn, PROBE_TABLE)


def _server_side_cursor(conn: psycopg.Connection) -> None:
    with conn.transaction():
        cur = conn.cursor(name="m0_probe")
        cur.execute(STACKED)
        cur.fetchall()


def _stream(conn: psycopg.Connection) -> None:
    list(conn.cursor().stream(STACKED))


def _binary(conn: psycopg.Connection) -> None:
    conn.cursor().execute(STACKED, binary=True)


def _prepared(conn: psycopg.Connection) -> None:
    conn.cursor().execute(STACKED, prepare=True)


@pytest.mark.parametrize(
    "run",
    [_server_side_cursor, _stream, _binary, _prepared],
    ids=["server-side cursor", "stream", "binary", "prepare"],
)
def test_extended_protocol_refuses_second_statement(
    clean_conn: psycopg.Connection, run: Callable[[psycopg.Connection], None]
) -> None:
    with pytest.raises(psycopg.errors.SyntaxError, match="multiple commands"):
        run(clean_conn)
    assert not _table_exists(clean_conn, PROBE_TABLE)
