"""Does executing regenerated SQL change results? (ADR 0007, design 3.2)

sqlwarden never runs the model's SQL string. It runs the SQL that sqlglot regenerates
from the checked tree, with every table qualified by its schema. This script measures
whether that step changes meaning: it runs every BIRD gold query (all 500) as written
and as regenerated, and compares the two results.

It calls only the regeneration step (`allowlist.regenerate`), never the allowlist's
checks, so it says nothing about which held-out queries the allowlist would accept.
Calibrating the allowlist uses the tuning split only (scripts/allowlist_calibrate.py).

Verdicts, strictest first:
- identical: the same rows in the same order;
- same_rows: the same rows, duplicates included, in another order;
- same_set: equal by BIRD's rule (set equality) only;
- differs: different results;
- error: either side failed (both messages are recorded).

Runs against the loaded BIRD database on a trusted connection, READ ONLY, 30 s per
query. Per-question records go to runs/m2/regeneration_fidelity.jsonl. Exits with
status 1 if any question is `differs`, or fails on one side only.

Usage: uv run python scripts/regeneration_fidelity.py [DSN]
"""

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg

from sqlwarden.evaluation.result_compare import Row, strict_equal
from sqlwarden.safety.allowlist import regenerate

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"
OUT = ROOT / "runs" / "m2" / "regeneration_fidelity.jsonl"
DEFAULT_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"
SCHEMA = "public"
TIMEOUT_MS = 30_000

type Answer = list[Row] | str  # rows, or an error message


def run(conn: psycopg.Connection, sql: str) -> Answer:
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(f"SET LOCAL statement_timeout = {TIMEOUT_MS}")
            with conn.cursor(name="fidelity") as cur:
                cur.execute(sql)
                rows = [tuple(row) for row in cur.fetchall()]
            raise psycopg.Rollback()
    except psycopg.Error as exc:
        return f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    return rows


def compare(original: Answer, regenerated: Answer) -> dict[str, Any]:
    if isinstance(original, str) or isinstance(regenerated, str):
        return {
            "verdict": "error",
            "original_error": original if isinstance(original, str) else None,
            "regenerated_error": regenerated if isinstance(regenerated, str) else None,
        }
    record: dict[str, Any] = {"rows": len(original)}
    if original == regenerated:
        return {**record, "verdict": "identical"}
    if Counter(original) == Counter(regenerated):
        return {**record, "verdict": "same_rows"}
    if strict_equal(original, regenerated):
        return {**record, "verdict": "same_set"}
    return {**record, "verdict": "differs", "regenerated_rows": len(regenerated)}


def main() -> None:
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    questions = [
        json.loads(line) for line in (DATA / "mini_dev_postgresql.jsonl").read_text().splitlines()
    ]
    verdicts: Counter[str] = Counter()
    failing: list[int] = []
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(dsn, autocommit=True) as conn, OUT.open("w") as out:
        for q in questions:
            qid, original = int(q["question_id"]), str(q["SQL"])
            try:
                regenerated = regenerate(original, SCHEMA)
            except ValueError as exc:
                result: dict[str, Any] = {"verdict": "regenerate_error", "error": str(exc)}
            else:
                result = compare(run(conn, original), run(conn, regenerated))
                result["regenerated_sql"] = regenerated
            out.write(json.dumps({"question_id": qid, "db_id": q["db_id"], **result}) + "\n")
            verdicts[result["verdict"]] += 1
            one_sided = result["verdict"] == "error" and not (
                result["original_error"] and result["regenerated_error"]
            )
            if result["verdict"] in ("differs", "regenerate_error") or one_sided:
                failing.append(qid)

    print(f"{len(questions)} gold queries, as written vs regenerated")
    for verdict in ("identical", "same_rows", "same_set", "differs", "error", "regenerate_error"):
        print(f"  {verdict:18} {verdicts[verdict]}")
    print(f"changed results or failed on one side: {failing}")
    print(f"details: {OUT.relative_to(ROOT)}")
    if failing:
        sys.exit(1)


if __name__ == "__main__":
    main()
