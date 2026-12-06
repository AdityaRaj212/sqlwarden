"""Create `bird_reader`, the read-only role for the BIRD data sources (development only).

It runs sqlwarden's own role SQL (src/sqlwarden/roles.py) with the container's
administrator account. All BIRD data sources share this one role and database, so
isolation between them rests on the allowlist alone (ADR 0006).

The script is idempotent: running it again repairs the role. The password is a
development default unless SQLWARDEN_BIRD_READER_PASSWORD is set.

Usage: uv run python scripts/bird_role.py [ADMIN_DSN]
"""

import os
import sys

import psycopg
from psycopg import sql

from sqlwarden.config import Limits
from sqlwarden.roles import public_revoke_sql, read_only_role_sql

DEFAULT_ADMIN_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"
ROLE = "bird_reader"
DATABASE = "bird"
SCHEMA = "public"


def main() -> None:
    admin_dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_ADMIN_DSN
    password = os.environ.get("SQLWARDEN_BIRD_READER_PASSWORD", "bird_reader_dev_only")
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename", (SCHEMA,)
        ).fetchall()
        tables = tuple(str(r[0]) for r in rows)
        if not tables:
            sys.exit(f"no tables in {DATABASE}.{SCHEMA}; run scripts/bird_load.sh first")
        statements = read_only_role_sql(ROLE, DATABASE, SCHEMA, tables, Limits())
        for statement in statements + public_revoke_sql(DATABASE, SCHEMA):
            conn.execute(statement)
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password))
        )
    print(f"{ROLE}: SELECT on {len(tables)} tables in {DATABASE}.{SCHEMA}")
    print(f"export BIRD_READER_DSN=postgresql://{ROLE}:<password>@127.0.0.1:54318/{DATABASE}")


if __name__ == "__main__":
    main()
