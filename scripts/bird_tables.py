"""List the loaded BIRD tables per db_id, and check them against the official schema map.

The dump puts every table of every BIRD database into one schema (public of database
"bird"). Which tables belong to which db_id comes from the official baseline schema map
(baseline_schema_postgresql.json). The script fails if the two disagree.

Usage: uv run python scripts/bird_tables.py [DSN]
"""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import psycopg

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "bird"
DEFAULT_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"


def tables_by_db_id() -> dict[str, set[str]]:
    schema_map = json.loads((DATA_DIR / "baseline_schema_postgresql.json").read_text())
    return {
        db_id: set(re.findall(r'CREATE TABLE "([^"]+)"', ddl)) for db_id, ddl in schema_map.items()
    }


def main() -> None:
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    expected = tables_by_db_id()
    owner: dict[str, list[str]] = defaultdict(list)
    for db_id, tables in expected.items():
        for table in tables:
            owner[table].append(db_id)

    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            """
            SELECT c.relname, c.reltuples::bigint
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            ORDER BY c.relname
            """
        ).fetchall()
    loaded = {name: estimate for name, estimate in rows}

    problems = [f"{t} is in several db_ids: {d}" for t, d in owner.items() if len(d) > 1]
    problems += [f"{t} is in the schema map but not loaded" for t in sorted(owner.keys() - loaded)]
    problems += [f"{t} is loaded but in no db_id" for t in sorted(loaded.keys() - owner.keys())]

    for db_id in sorted(expected):
        names = sorted(expected[db_id])
        print(f"{db_id} ({len(names)} tables)")
        for table in names:
            print(f"    {table:28} ~{loaded.get(table, 0):>10,} rows (estimate)")
    print(f"\n{len(loaded)} tables loaded, {len(expected)} db_ids")
    if problems:
        sys.exit("problems:\n  " + "\n  ".join(problems))
    print("every table belongs to exactly one db_id")


if __name__ == "__main__":
    main()
