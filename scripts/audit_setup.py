"""Create the development audit database and its insert-only writer role (ADR 0009).

Creates the database, then runs `sqlwarden.audit.set_up` (the same as `sqlwarden
audit-setup`) with the container's administrator account, as an administrator would on
a real server. The script is idempotent, and running it again upgrades the audit tables.
The password is a development default unless SQLWARDEN_AUDIT_WRITER_PASSWORD is set.

Usage: uv run python scripts/audit_setup.py [ADMIN_DSN]
"""

import os
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sqlwarden.audit import set_up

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
    writer_dsn = make_conninfo(admin_dsn, dbname=DATABASE, user=ROLE, password=password)
    set_up(make_conninfo(admin_dsn, dbname=DATABASE), writer_dsn)
    print(f"{DATABASE}: audit tables ready; {ROLE} may only INSERT")
    print(f"export SQLWARDEN_AUDIT_DSN=postgresql://{ROLE}:<password>@127.0.0.1:54318/{DATABASE}")


if __name__ == "__main__":
    main()
