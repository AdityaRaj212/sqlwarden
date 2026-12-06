"""Shared test fixtures.

Database tests use the local container from compose.yaml. They fail, rather than skip,
when it is not running: a silently skipped safety test is worse than a red one.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from sqlwarden.config import Limits
from sqlwarden.roles import public_revoke_sql, read_only_role_sql

DEFAULT_TEST_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/sqlwarden"
TEST_SCHEMA = "sqlwarden_test"
TEST_TABLES = ("items", "secrets")
READER_ROLE = "sqlwarden_test_reader"
READER_PASSWORD = "sqlwarden_test_reader_only"


def database_dsn() -> str:
    return os.environ.get("SQLWARDEN_TEST_DSN", DEFAULT_TEST_DSN)


def _admin_connect() -> psycopg.Connection:
    try:
        return psycopg.connect(database_dsn(), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.fail(
            f"Cannot reach the test database ({exc}). Start it with: docker compose up -d --wait"
        )


@pytest.fixture
def admin_conn() -> Iterator[psycopg.Connection]:
    """A superuser connection to the development database, in autocommit mode."""
    with _admin_connect() as conn:
        yield conn


@pytest.fixture(scope="session")
def reader_dsn() -> str:
    """A read-only role created with sqlwarden's own role SQL, over a small test schema.

    `items` is granted to the role; `secrets` exists in the same schema but is not, so
    tests can show that privileges alone stop reads of other tables.
    """
    database = conninfo_to_dict(database_dsn())["dbname"]
    assert isinstance(database, str)
    with _admin_connect() as conn:
        s = sql.Identifier(TEST_SCHEMA)
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(s))
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(s))
        conn.execute(
            sql.SQL("CREATE TABLE {}.items (id integer PRIMARY KEY, name text NOT NULL)").format(s)
        )
        conn.execute(
            sql.SQL("INSERT INTO {}.items VALUES (1, 'apple'), (2, 'pear'), (3, 'plum')").format(s)
        )
        conn.execute(sql.SQL("CREATE TABLE {}.secrets (value text)").format(s))
        conn.execute(sql.SQL("INSERT INTO {}.secrets VALUES ('do not read')").format(s))
        statements = read_only_role_sql(READER_ROLE, database, TEST_SCHEMA, ("items",), Limits())
        for statement in statements + public_revoke_sql(database, TEST_SCHEMA):
            conn.execute(statement)
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(READER_ROLE), sql.Literal(READER_PASSWORD)
            )
        )
    return make_conninfo(database_dsn(), user=READER_ROLE, password=READER_PASSWORD)


@pytest.fixture
def bird_dsn() -> str:
    """The loaded BIRD database on the same server (scripts/bird_load.sh)."""
    return make_conninfo(database_dsn(), dbname="bird")
