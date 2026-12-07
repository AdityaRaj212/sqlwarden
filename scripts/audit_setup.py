"""Create the development audit database and its insert-only writer role (ADR 0009).

Runs sqlwarden's own SQL (sqlwarden.audit.schema_sql, sqlwarden.roles) with the
container's administrator account, as an administrator would on a real server. The
script is idempotent. The password is a development default unless
SQLWARDEN_AUDIT_WRITER_PASSWORD is set.

Usage: uv run python scripts/audit_setup.py [ADMIN_DSN]
"""

import os
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sqlwarden.audit import schema_sql
from sqlwarden.roles import audit_database_sql, audit_writer_role_sql

DEFAULT_ADMIN_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/sqlwarden"
DATABASE = "sqlwarden_audit"
ROLE = "sqlwarden_audit_writer"


def main() -> None:
    admin_dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_ADMIN_DSN
    password = os.environ.get("SQLWARDEN_AUDIT_WRITER_PASSWORD", "sqlwarden_audit_writer_dev_only")
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,))
        if exists.fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
    with psycopg.connect(make_conninfo(admin_dsn, dbname=DATABASE), autocommit=True) as conn:
        conn.execute(schema_sql())
        for statement in audit_database_sql(DATABASE) + audit_writer_role_sql(ROLE, DATABASE):
            conn.execute(statement)
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password))
        )
    print(f"{DATABASE}: audit tables ready; {ROLE} may only INSERT")
    print(f"export SQLWARDEN_AUDIT_DSN=postgresql://{ROLE}:<password>@127.0.0.1:54318/{DATABASE}")


if __name__ == "__main__":
    main()
