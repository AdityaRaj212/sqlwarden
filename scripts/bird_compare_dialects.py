"""Check every PostgreSQL gold answer against the original SQLite databases.

BIRD was built on SQLite; the PostgreSQL dump is a conversion of it. The manifest of the
pinned release says its maintainers ran the gold SQL of all three dialects and compared
the answers: all agree within an absolute float error below 0.001, except seven approved
exceptions. This script repeats the SQLite/PostgreSQL part on our own load, so every one
of the 500 answers is checked, not only the two the manifest lists.

For each question it runs:
- the PostgreSQL gold SQL against our database (READ ONLY, server-side cursor, 30 s);
- the SQLite gold SQL against the SQLite file for its db_id (read-only, 30 s);
then compares the answers, in this order:
- strict: equal by the official rule (set equality);
- tolerance: equal with numbers allowed to differ by less than 0.001, the maintainers' rule;
- types: equal (within the tolerance) once dialect-dependent types are converted: a date
  becomes ISO text, as SQLite stores it, and numeric text becomes a number;
- differs: none of these.

The codebase_community timestamps in the dump carry a +08 offset. The load script sets
the database time zone to match (Asia/Shanghai); the session time zone is printed so a
run in another zone is visible.

Per-question records go to runs/m0/dialect_compare.jsonl. Exits with status 1 if any
question differs and is not one of the manifest's approved exceptions.

Needs `scripts/bird_fetch.py --sqlite` and `scripts/bird_load.sh` first.

Usage: uv run python scripts/bird_compare_dialects.py [DSN]
"""

import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg

from sqlwarden.evaluation.result_compare import Row, equal_within, portable, strict_equal

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"
SQLITE_DIR = DATA / "minidev" / "MINIDEV" / "dev_databases"
OUT = ROOT / "runs" / "m0" / "dialect_compare.jsonl"
DEFAULT_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"
TIMEOUT_S = 30
TOLERANCE = 0.001  # the manifest's "absolute_float_error_strictly_less_than"
SAMPLE_ROWS = 3

type Answer = list[Row] | str  # rows, or an error message


def run_postgresql(conn: psycopg.Connection, sql: str) -> Answer:
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(f"SET LOCAL statement_timeout = {TIMEOUT_S * 1000}")
            with conn.cursor(name="gold") as cur:
                cur.execute(sql)
                return [tuple(row) for row in cur.fetchall()]
    except psycopg.Error as exc:
        return f"{type(exc).__name__}: {str(exc).splitlines()[0]}"


def run_sqlite(conn: sqlite3.Connection, sql: str) -> Answer:
    deadline = time.monotonic() + TIMEOUT_S
    # A non-zero return from the handler interrupts the query.
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    try:
        return [tuple(row) for row in conn.execute(sql).fetchall()]
    except sqlite3.Error as exc:
        return f"{type(exc).__name__}: {exc}"


def sample(rows: list[Row]) -> list[str]:
    distinct = sorted({repr(row) for row in rows})
    return [text[:200] for text in distinct[:SAMPLE_ROWS]]


def compare(pg: Answer, lite: Answer) -> dict[str, Any]:
    if isinstance(pg, str) or isinstance(lite, str):
        return {"verdict": "error", "postgresql_error": pg, "sqlite_error": lite}
    record: dict[str, Any] = {"postgresql_rows": len(pg), "sqlite_rows": len(lite)}
    if strict_equal(pg, lite):
        return {**record, "verdict": "strict"}
    if equal_within(pg, lite, TOLERANCE):
        return {**record, "verdict": "tolerance"}
    if equal_within(portable(pg), portable(lite), TOLERANCE):
        return {**record, "verdict": "types"}
    return {
        **record,
        "verdict": "differs",
        "postgresql_sample": sample(pg),
        "sqlite_sample": sample(lite),
    }


def load(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (DATA / name).read_text().splitlines()]


def main() -> None:
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    pg_questions = load("mini_dev_postgresql.jsonl")
    lite_sql = {q["question_id"]: q["SQL"] for q in load("mini_dev_sqlite.jsonl")}
    manifest = json.loads((DATA / "manifest.json").read_text())
    approved = set(manifest["owner_approved_cross_dialect_exception_ids"])

    verdicts: Counter[str] = Counter()
    not_equal: set[int] = set()
    lite_conns: dict[str, sqlite3.Connection] = {}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(dsn) as pg_conn, OUT.open("w") as out:
        time_zone = pg_conn.execute("SHOW TimeZone").fetchone()
        for q in pg_questions:
            qid, db_id = int(q["question_id"]), str(q["db_id"])
            if db_id not in lite_conns:
                path = SQLITE_DIR / db_id / f"{db_id}.sqlite"
                lite_conns[db_id] = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            result = compare(
                run_postgresql(pg_conn, q["SQL"]), run_sqlite(lite_conns[db_id], lite_sql[qid])
            )
            record = {"question_id": qid, "db_id": db_id, "approved_exception": qid in approved}
            out.write(json.dumps({**record, **result}, default=str) + "\n")
            verdicts[result["verdict"]] += 1
            if result["verdict"] in ("differs", "error"):
                not_equal.add(qid)
    for conn in lite_conns.values():
        conn.close()

    unexpected = sorted(not_equal - approved)
    print(f"{len(pg_questions)} questions, PostgreSQL vs SQLite gold answers")
    print(f"PostgreSQL session time zone:     {time_zone[0] if time_zone else '?'}")
    print(f"  equal (official rule):          {verdicts['strict']}")
    print(f"  equal within {TOLERANCE} only:        {verdicts['tolerance']}")
    print(f"  equal after type conversion:    {verdicts['types']}")
    print(f"  different:                      {verdicts['differs']}")
    print(f"  error on either side:           {verdicts['error']}")
    print(f"approved exceptions in manifest:  {sorted(approved)}")
    print(f"different and approved:           {sorted(not_equal & approved)}")
    print(f"approved but equal here:          {sorted(approved - not_equal)}")
    print(f"different and NOT approved:       {unexpected}")
    print(f"details: {OUT.relative_to(ROOT)}")
    if unexpected:
        sys.exit(1)


if __name__ == "__main__":
    main()
