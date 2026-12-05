"""Shared test fixtures.

Database tests use the local container from compose.yaml. They fail, rather than skip,
when it is not running: a silently skipped safety test is worse than a red one.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

DEFAULT_TEST_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/sqlwarden"


def database_dsn() -> str:
    return os.environ.get("SQLWARDEN_TEST_DSN", DEFAULT_TEST_DSN)


@pytest.fixture
def admin_conn() -> Iterator[psycopg.Connection]:
    """A superuser connection to the development database, in autocommit mode."""
    try:
        conn = psycopg.connect(database_dsn(), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.fail(
            f"Cannot reach the test database ({exc}). Start it with: docker compose up -d --wait"
        )
    with conn:
        yield conn


@pytest.fixture
def bird_dsn() -> str:
    """The loaded BIRD database on the same server (scripts/bird_load.sh)."""
    return make_conninfo(database_dsn(), dbname="bird")
