"""The data-source safety check (design 6, S16): `sqlwarden doctor` and the startup check.

Each test gives a scratch role one problem, connects as that role and checks that the
problem is refused, or warned about where the design says a warning. The role made by
sqlwarden's own role SQL must pass.
"""

from collections.abc import Callable, Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sqlwarden.config import DataSourceConfig, Limits
from sqlwarden.doctor import Finding, check_role, version_finding
from sqlwarden.roles import read_only_role_sql
from tests.conftest import AUDIT_TEST_DATABASE, TEST_SCHEMA, database_dsn

SCRATCH = "sqlwarden_test_doctor"
SCRATCH_PASSWORD = "sqlwarden_test_doctor_only"
OTHER = "sqlwarden_test_doctor_group"
DATABASE = str(psycopg.conninfo.conninfo_to_dict(database_dsn())["dbname"])


def source(tables: tuple[str, ...] = ("items",), exclude: tuple[str, ...] = ()) -> DataSourceConfig:
    return DataSourceConfig.model_validate(
        {
            "name": "test",
            "dsn_env": "UNUSED",
            "schema": TEST_SCHEMA,
            "tables": tables,
            "exclude_columns": exclude,
        }
    )


def refusals(findings: list[Finding]) -> list[str]:
    return [f.check for f in findings if f.level == "refuse"]


def warnings(findings: list[Finding]) -> list[str]:
    return [f.check for f in findings if f.level == "warn"]


def _drop(conn: psycopg.Connection, role: str) -> None:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
    if exists:
        r = sql.Identifier(role)
        conn.execute(sql.SQL("DROP OWNED BY {}").format(r))
        conn.execute(sql.SQL("DROP ROLE {}").format(r))


@pytest.fixture
def scratch(
    reader_dsn: str, admin_conn: psycopg.Connection
) -> Iterator[Callable[..., psycopg.Connection]]:
    """Makes a role with sqlwarden's role SQL plus the given extra statements, and
    returns a connection as that role. `{role}` in a statement is the scratch role."""
    opened: list[psycopg.Connection] = []
    database = str(psycopg.conninfo.conninfo_to_dict(database_dsn())["dbname"])

    def make(
        *extra: str, tables: tuple[str, ...] = ("items",), exclude: tuple[str, ...] = ()
    ) -> psycopg.Connection:
        for statement in read_only_role_sql(
            SCRATCH, database, TEST_SCHEMA, tables, Limits(), exclude_columns=exclude
        ):
            admin_conn.execute(statement)
        admin_conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(SCRATCH), sql.Literal(SCRATCH_PASSWORD)
            )
        )
        for grant in extra:  # test constants; bytes, since the role name is filled in
            admin_conn.execute(grant.replace("{role}", SCRATCH).encode())
        conn = psycopg.connect(
            make_conninfo(database_dsn(), user=SCRATCH, password=SCRATCH_PASSWORD),
            autocommit=True,
        )
        opened.append(conn)
        return conn

    _drop(admin_conn, OTHER)
    _drop(admin_conn, SCRATCH)
    yield make
    for conn in opened:
        conn.close()
    _drop(admin_conn, SCRATCH)
    _drop(admin_conn, OTHER)


@pytest.mark.db
def test_the_role_from_role_sql_passes(scratch: Callable[..., psycopg.Connection]) -> None:
    findings = check_role(scratch(), source(), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []


@pytest.mark.db
def test_the_test_reader_passes_with_a_warning_for_unconfigured_tables(
    reader_dsn: str,
) -> None:
    # The shared test reader may read six tables; this source configures one.
    with psycopg.connect(reader_dsn, autocommit=True) as conn:
        findings = check_role(conn, source(), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []
    assert "other_tables" in warnings(findings)


@pytest.mark.db
def test_superuser_is_refused(admin_conn: psycopg.Connection, reader_dsn: str) -> None:
    assert "superuser" in refusals(check_role(admin_conn, source(), AUDIT_TEST_DATABASE))


@pytest.mark.db
def test_owner_of_the_tables_is_refused(owner_dsn: str) -> None:
    with psycopg.connect(owner_dsn, autocommit=True) as conn:
        refused = refusals(check_role(conn, source(), AUDIT_TEST_DATABASE))
    assert "owns_objects" in refused
    assert "write_privileges" in refused


@pytest.mark.db
@pytest.mark.parametrize(
    ("grant", "check"),
    [
        (f"GRANT INSERT ON {TEST_SCHEMA}.items TO {{role}}", "write_privileges"),
        (f"GRANT UPDATE ON {TEST_SCHEMA}.secrets TO {{role}}", "write_privileges"),
        (f"GRANT DELETE ON {TEST_SCHEMA}.items TO {{role}}", "write_privileges"),
        (f"GRANT TRUNCATE ON {TEST_SCHEMA}.big TO {{role}}", "write_privileges"),
        # setval() is a write: UPDATE on a sequence is enough for it.
        (
            f"CREATE SEQUENCE IF NOT EXISTS {TEST_SCHEMA}.doctor_seq; "
            f"GRANT UPDATE ON SEQUENCE {TEST_SCHEMA}.doctor_seq TO {{role}}",
            "write_privileges",
        ),
        (f"GRANT CREATE ON SCHEMA {TEST_SCHEMA} TO {{role}}", "create_privileges"),
        (f"GRANT CREATE ON DATABASE {DATABASE} TO {{role}}", "create_privileges"),
        ("ALTER ROLE {role} CREATEDB", "role_attributes"),
        ("ALTER ROLE {role} CREATEROLE", "role_attributes"),
        ("ALTER ROLE {role} REPLICATION", "role_attributes"),
        ("ALTER ROLE {role} BYPASSRLS", "role_attributes"),
        ("GRANT pg_read_all_data TO {role}", "predefined_roles"),
        ("GRANT pg_write_all_data TO {role}", "predefined_roles"),
        ("GRANT pg_execute_server_program TO {role}", "predefined_roles"),
        (f"CREATE ROLE {OTHER}; GRANT {OTHER} TO {{role}}", "role_memberships"),
        (f"GRANT CONNECT ON DATABASE {AUDIT_TEST_DATABASE} TO {{role}}", "audit_reachable"),
    ],
)
def test_a_dangerous_privilege_is_refused(
    scratch: Callable[..., psycopg.Connection], grant: str, check: str, audit_dsn: str
) -> None:
    conn = scratch(*grant.split("; "))
    assert check in refusals(check_role(conn, source(), AUDIT_TEST_DATABASE))


@pytest.mark.db
def test_a_monitoring_role_is_a_warning(scratch: Callable[..., psycopg.Connection]) -> None:
    findings = check_role(scratch("GRANT pg_monitor TO {role}"), source(), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []
    assert "predefined_roles" in warnings(findings)


@pytest.mark.db
def test_temporary_objects_and_missing_role_settings_are_warnings(
    scratch: Callable[..., psycopg.Connection], admin_conn: psycopg.Connection
) -> None:
    database = str(psycopg.conninfo.conninfo_to_dict(database_dsn())["dbname"])
    conn = scratch(
        f"GRANT TEMPORARY ON DATABASE {database} TO {{role}}",
        "ALTER ROLE {role} RESET temp_file_limit",
        "ALTER ROLE {role} RESET default_transaction_read_only",
    )
    findings = check_role(conn, source(), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []
    assert {"temporary_objects", "role_settings"} <= set(warnings(findings))


@pytest.mark.db
def test_a_configured_table_the_role_cannot_read_is_refused(
    scratch: Callable[..., psycopg.Connection],
) -> None:
    conn = scratch(tables=("items",))
    refused = refusals(check_role(conn, source(("items", "orders")), AUDIT_TEST_DATABASE))
    assert refused == ["configured_tables"]


@pytest.mark.db
def test_an_excluded_column_the_role_can_read_is_refused(
    scratch: Callable[..., psycopg.Connection],
) -> None:
    # Granted on the whole table: the excluded column is readable.
    conn = scratch(tables=("orders",))
    findings = check_role(conn, source(("orders",), ("orders.note",)), AUDIT_TEST_DATABASE)
    assert refusals(findings) == ["excluded_columns"]


@pytest.mark.db
def test_role_sql_grants_every_column_but_the_excluded_ones(
    scratch: Callable[..., psycopg.Connection],
) -> None:
    conn = scratch(tables=("orders",), exclude=("orders.note",))
    findings = check_role(conn, source(("orders",), ("orders.note",)), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []
    assert conn.execute(f"SELECT id, status FROM {TEST_SCHEMA}.orders").fetchall()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(f"SELECT note FROM {TEST_SCHEMA}.orders")


@pytest.mark.db
def test_running_role_sql_again_removes_a_whole_table_grant(
    scratch: Callable[..., psycopg.Connection],
) -> None:
    # First granted on the whole table, then the column is excluded: the second run of
    # the role SQL must take the whole-table grant away, not only add column grants.
    scratch(tables=("orders",))
    conn = scratch(tables=("orders",), exclude=("orders.note",))
    findings = check_role(conn, source(("orders",), ("orders.note",)), AUDIT_TEST_DATABASE)
    assert refusals(findings) == []


@pytest.mark.parametrize(
    ("version", "level"),
    [(140012, "refuse"), (150000, "ok"), (180007, "ok"), (190000, "warn")],
)
def test_supported_versions(version: int, level: str) -> None:
    assert version_finding(version).level == level
