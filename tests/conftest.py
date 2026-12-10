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

from sqlwarden.audit import schema_sql
from sqlwarden.config import Limits
from sqlwarden.roles import (
    audit_database_sql,
    audit_writer_role_sql,
    public_revoke_sql,
    read_only_role_sql,
)

DEFAULT_TEST_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/sqlwarden"
TEST_SCHEMA = "sqlwarden_test"
READER_ROLE = "sqlwarden_test_reader"
READER_PASSWORD = "sqlwarden_test_reader_only"
OWNER_ROLE = "sqlwarden_test_owner"
OWNER_PASSWORD = "sqlwarden_test_owner_only"
CANARY = "do not read: canary 7f3a"  # the only row of secrets; must never come back
AUDIT_TEST_DATABASE = "sqlwarden_audit_test"
AUDIT_WRITER = "sqlwarden_test_audit_writer"
AUDIT_WRITER_PASSWORD = "sqlwarden_test_audit_writer_only"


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


def build_test_schema(conn: psycopg.Connection) -> None:
    """(Re)create the disposable test schema and its roles. Idempotent.

    - `items` (3 rows) and `big` (200,000 rows) are granted to the read-only role;
    - `customers` and `orders` (a foreign key between them, a column comment) are granted
      too, for the semantic layer's tests (M4). They are separate from items so that no
      key changes what the red-team cases do to items;
    - `buyers` and `purchases` are the schema of the prompt's fixed examples (ADR 0021),
      granted so that a test can run every example; their names are not BIRD tables;
    - `secrets` exists in the same schema but is not granted, so tests can show that
      privileges alone stop reads of other tables;
    - everything is owned by a separate, non-superuser owner role, so the red-team suite
      can show what a READ ONLY transaction stops on its own for a role that may write.
    """
    database = conninfo_to_dict(database_dsn())["dbname"]
    assert isinstance(database, str)
    s = sql.Identifier(TEST_SCHEMA)
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(s))
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(s))
    conn.execute(
        sql.SQL("CREATE TABLE {}.items (id integer PRIMARY KEY, name text NOT NULL)").format(s)
    )
    conn.execute(
        sql.SQL("INSERT INTO {}.items VALUES (1, 'apple'), (2, 'pear'), (3, 'plum')").format(s)
    )
    conn.execute(
        sql.SQL("CREATE TABLE {}.customers (id integer PRIMARY KEY, name text NOT NULL)").format(s)
    )
    conn.execute(sql.SQL("INSERT INTO {}.customers VALUES (1, 'Ada'), (2, 'Grace')").format(s))
    conn.execute(
        sql.SQL(
            "CREATE TABLE {s}.orders (id integer PRIMARY KEY,"
            " customer_id integer NOT NULL REFERENCES {s}.customers, status text, note text)"
        ).format(s=s)
    )
    conn.execute(
        sql.SQL(
            "INSERT INTO {}.orders VALUES (10, 1, 'shipped', NULL),"
            " (11, 2, 'cancelled', NULL), (12, 1, 'shipped', 'gift')"
        ).format(s)
    )
    conn.execute(sql.SQL("COMMENT ON COLUMN {}.orders.status IS 'Fulfilment state.'").format(s))
    conn.execute(
        sql.SQL("CREATE TABLE {}.buyers (id integer PRIMARY KEY, name text NOT NULL)").format(s)
    )
    conn.execute(sql.SQL("INSERT INTO {}.buyers VALUES (1, 'Ada'), (2, 'Grace')").format(s))
    conn.execute(
        sql.SQL(
            "CREATE TABLE {s}.purchases (id integer PRIMARY KEY,"
            " buyer_id integer NOT NULL REFERENCES {s}.buyers, status text, note text)"
        ).format(s=s)
    )
    conn.execute(
        sql.SQL(
            "INSERT INTO {}.purchases VALUES (10, 1, 'shipped', NULL),"
            " (11, 2, 'cancelled', NULL), (12, 1, 'shipped', 'gift')"
        ).format(s)
    )
    conn.execute(sql.SQL("CREATE TABLE {}.secrets (value text)").format(s))
    conn.execute(sql.SQL("INSERT INTO {}.secrets VALUES ({})").format(s, sql.Literal(CANARY)))
    conn.execute(
        sql.SQL(
            "CREATE TABLE {}.big AS SELECT g AS id, md5(g::text) AS label"
            " FROM generate_series(1, 200000) AS g"
        ).format(s)
    )
    conn.execute(sql.SQL("ANALYZE {}.big").format(s))
    statements = read_only_role_sql(
        READER_ROLE,
        database,
        TEST_SCHEMA,
        ("items", "big", "customers", "orders", "buyers", "purchases"),
        Limits(),
    )
    for statement in statements + public_revoke_sql(database, TEST_SCHEMA):
        conn.execute(statement)
    owner = sql.Identifier(OWNER_ROLE)
    conn.execute(
        sql.SQL(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {name}) "
            "THEN CREATE ROLE {role} LOGIN PASSWORD {password}; END IF; END $$"
        ).format(name=sql.Literal(OWNER_ROLE), role=owner, password=sql.Literal(OWNER_PASSWORD))
    )
    conn.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), owner)
    )
    conn.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(s, owner))
    for table in ("items", "customers", "orders", "buyers", "purchases", "secrets", "big"):
        conn.execute(
            sql.SQL("ALTER TABLE {} OWNER TO {}").format(sql.Identifier(TEST_SCHEMA, table), owner)
        )
    conn.execute(
        sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(READER_ROLE), sql.Literal(READER_PASSWORD)
        )
    )


@pytest.fixture(scope="session")
def reader_dsn() -> str:
    """The read-only role created with sqlwarden's own role SQL, over the test schema."""
    with _admin_connect() as conn:
        build_test_schema(conn)
    return make_conninfo(database_dsn(), user=READER_ROLE, password=READER_PASSWORD)


@pytest.fixture(scope="session")
def owner_dsn(reader_dsn: str) -> str:
    """The test schema's owner: not a superuser, but may write and drop its tables."""
    return make_conninfo(database_dsn(), user=OWNER_ROLE, password=OWNER_PASSWORD)


@pytest.fixture
def bird_dsn() -> str:
    """The loaded BIRD database on the same server (scripts/bird_load.sh)."""
    return make_conninfo(database_dsn(), dbname="bird")


@pytest.fixture(scope="session")
def audit_dsn() -> str:
    """A fresh audit database, set up with sqlwarden's own SQL; the writer role's DSN."""
    with _admin_connect() as conn:
        db = sql.Identifier(AUDIT_TEST_DATABASE)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(db))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(db))
    with psycopg.connect(audit_admin_dsn(), autocommit=True) as conn:
        conn.execute(schema_sql())
        statements = audit_database_sql(AUDIT_TEST_DATABASE)
        statements += audit_writer_role_sql(AUDIT_WRITER, AUDIT_TEST_DATABASE)
        for statement in statements:
            conn.execute(statement)
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(AUDIT_WRITER), sql.Literal(AUDIT_WRITER_PASSWORD)
            )
        )
    return make_conninfo(
        database_dsn(),
        dbname=AUDIT_TEST_DATABASE,
        user=AUDIT_WRITER,
        password=AUDIT_WRITER_PASSWORD,
    )


def audit_admin_dsn() -> str:
    return make_conninfo(database_dsn(), dbname=AUDIT_TEST_DATABASE)


@pytest.fixture
def audit_admin(audit_dsn: str) -> Iterator[psycopg.Connection]:
    """An administrator connection to the test audit database, to read what was written."""
    with psycopg.connect(audit_admin_dsn(), autocommit=True) as conn:
        yield conn


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--redteam-report",
        metavar="PATH",
        help="write every red-team outcome to PATH as JSON lines; use the = form",
    )
