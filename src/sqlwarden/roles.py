"""SQL for a data source's read-only role (design 3.2, layer A; ADR 0006).

The statements are generated, not run: an administrator reviews and runs them, so
sqlwarden never holds administrator credentials. M6's `role-sql` command prints them;
setup scripts and tests run them with their own administrator connection.

Every statement is idempotent, so running the list again repairs a drifted role.
Passwords are not part of the output; the administrator sets them separately.
"""

from psycopg import sql

from sqlwarden.config import Limits


def read_only_role_sql(
    role: str,
    database: str,
    schema: str,
    tables: tuple[str, ...],
    limits: Limits,
    connection_limit: int = 10,
) -> list[sql.Composed]:
    r = sql.Identifier(role)
    settings = {
        # A second line behind the missing privileges: sessions start read-only.
        "default_transaction_read_only": "on",
        "statement_timeout": f"{limits.statement_timeout_ms}ms",
        "lock_timeout": f"{limits.lock_timeout_ms}ms",
        "idle_in_transaction_session_timeout": f"{limits.idle_in_transaction_timeout_ms}ms",
        # Only a superuser may set this one, which is why it belongs on the role.
        "temp_file_limit": f"{limits.temp_file_limit_mb}MB",
    }
    statements = [
        sql.SQL(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {name}) "
            "THEN CREATE ROLE {role}; END IF; END $$"
        ).format(name=sql.Literal(role), role=r),
        sql.SQL(
            "ALTER ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {limit}"
        ).format(role=r, limit=sql.Literal(connection_limit)),
    ]
    statements += [
        sql.SQL("ALTER ROLE {role} SET {name} = {value}").format(
            role=r, name=sql.Identifier(name), value=sql.Literal(value)
        )
        for name, value in settings.items()
    ]
    statements += [
        sql.SQL("GRANT CONNECT ON DATABASE {db} TO {role}").format(
            db=sql.Identifier(database), role=r
        ),
        sql.SQL("GRANT USAGE ON SCHEMA {schema} TO {role}").format(
            schema=sql.Identifier(schema), role=r
        ),
        sql.SQL("GRANT SELECT ON {tables} TO {role}").format(
            tables=sql.SQL(", ").join(sql.Identifier(schema, t) for t in tables), role=r
        ),
    ]
    return statements


def public_revoke_sql(database: str, schema: str) -> list[sql.Composed]:
    """Defaults every role gets through PUBLIC that a read-only role must not have.

    On a team's shared database these affect every user, so the administrator decides
    whether to run them (design 3.2). The BIRD setup runs them.
    """
    return [
        sql.SQL("REVOKE CREATE ON SCHEMA {schema} FROM PUBLIC").format(
            schema=sql.Identifier(schema)
        ),
        sql.SQL("REVOKE TEMPORARY ON DATABASE {db} FROM PUBLIC").format(
            db=sql.Identifier(database)
        ),
    ]


AUDIT_TABLES = ("audit_request", "audit_event", "llm_call")


def audit_database_sql(database: str) -> list[sql.Composed]:
    """Close the audit database to every role not granted CONNECT (ADR 0009).

    A data source's read-only role must not reach the audit log (design 3.2).
    """
    return [
        sql.SQL("REVOKE ALL ON DATABASE {db} FROM PUBLIC").format(db=sql.Identifier(database)),
        sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC").format(),
    ]


def audit_writer_role_sql(
    role: str, database: str, statement_timeout_ms: int = 5_000, connection_limit: int = 20
) -> list[sql.Composed]:
    """The application's audit role: INSERT only, so the log is append-only for it.

    No SELECT either: the application never reads the log back, and INSERT ... RETURNING
    would need it. A short statement timeout makes a stuck audit database fail fast,
    and failing means nothing runs (fail closed).
    """
    r = sql.Identifier(role)
    return [
        sql.SQL(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {name}) "
            "THEN CREATE ROLE {role}; END IF; END $$"
        ).format(name=sql.Literal(role), role=r),
        sql.SQL(
            "ALTER ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
            "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT {limit}"
        ).format(role=r, limit=sql.Literal(connection_limit)),
        sql.SQL("ALTER ROLE {role} SET statement_timeout = {value}").format(
            role=r, value=sql.Literal(f"{statement_timeout_ms}ms")
        ),
        sql.SQL("GRANT CONNECT ON DATABASE {db} TO {role}").format(
            db=sql.Identifier(database), role=r
        ),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {role}").format(role=r),
        sql.SQL("GRANT INSERT ON {tables} TO {role}").format(
            tables=sql.SQL(", ").join(sql.Identifier("public", t) for t in AUDIT_TABLES), role=r
        ),
    ]
