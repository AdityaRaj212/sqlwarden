"""Create the store test set's database (ADR 0042), for development only.

It generates the rows (sqlwarden.evaluation.store_data, a fixed seed), loads them as
database `store`, owned by `store_owner`, a role that cannot log in, and creates
`store_reader`, the read-only role, with sqlwarden's own role SQL. The database's time
zone is UTC, the zone the data was generated in.

The password is a development default unless SQLWARDEN_STORE_READER_PASSWORD is set.

Usage: uv run python scripts/store_setup.py [--reload] [--admin-dsn DSN]
"""

import argparse
import os
import sys

import psycopg
from psycopg import sql

from sqlwarden.config import Limits
from sqlwarden.evaluation.store_data import COMMENTS, SCHEMA, TABLES, generate
from sqlwarden.roles import public_revoke_sql, read_only_role_sql

DEFAULT_ADMIN_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/sqlwarden"
DATABASE, OWNER, READER = "store", "store_owner", "store_reader"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reload", action="store_true", help="drop the database and load it again")
    parser.add_argument("--admin-dsn", default=DEFAULT_ADMIN_DSN)
    args = parser.parse_args()
    password = os.environ.get("SQLWARDEN_STORE_READER_PASSWORD", "store_reader_dev_only")

    with psycopg.connect(args.admin_dsn, autocommit=True) as admin:
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DATABASE,))
        if exists.fetchone():
            if not args.reload:
                sys.exit(f"database {DATABASE} already exists; use --reload to load it again")
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(DATABASE)))
        admin.execute(
            sql.SQL(
                "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {r}) THEN "
                "CREATE ROLE {i} NOLOGIN; END IF; END $$"
            ).format(r=sql.Literal(OWNER), i=sql.Identifier(OWNER))
        )
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(DATABASE), sql.Identifier(OWNER)
            )
        )
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET timezone TO 'UTC'").format(sql.Identifier(DATABASE))
        )

    store = generate()
    store_dsn = psycopg.conninfo.make_conninfo(args.admin_dsn, dbname=DATABASE)
    with psycopg.connect(store_dsn) as conn:
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(OWNER)))
        conn.execute("SET TIME ZONE 'UTC'")
        conn.execute(SCHEMA)
        conn.execute(COMMENTS)
        with conn.cursor() as cur:
            for table in TABLES:
                with cur.copy(sql.SQL("COPY {} FROM STDIN").format(sql.Identifier(table))) as copy:
                    for row in store.rows[table]:
                        copy.write_row(row)
        conn.commit()
    with psycopg.connect(store_dsn, autocommit=True) as conn:
        conn.execute("ANALYZE")
        for statement in read_only_role_sql(READER, DATABASE, "public", TABLES, Limits()) + (
            public_revoke_sql(DATABASE, "public")
        ):
            conn.execute(statement)
        conn.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(READER), sql.Literal(password)
            )
        )
    counts = ", ".join(f"{t} {len(store.rows[t])}" for t in TABLES)
    print(f"loaded {DATABASE} (data digest {store.digest()[:16]}): {counts}")
    print(f"export STORE_READER_DSN=postgresql://{READER}:<password>@127.0.0.1:54318/{DATABASE}")


if __name__ == "__main__":
    main()
