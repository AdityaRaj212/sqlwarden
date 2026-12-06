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
