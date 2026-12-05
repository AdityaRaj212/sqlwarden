"""Run every gold query against the loaded dump and record what happens.

Checks two things at once:
- whether the 2026 annotations (Hugging Face) work against the 2024 database dump;
- whether every gold query runs through a server-side cursor in a READ ONLY transaction,
  the path the M1 executor will use.

The timeout is 30 s, the official scorer's default. Results go to runs/m0/gold_check.jsonl
and a summary is printed. Gold SQL is trusted here; this is not the safety pipeline.

Usage: uv run python scripts/bird_check_gold.py [DSN]
"""

import json
import sys
import time
from collections import Counter
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
OUT = ROOT / "runs" / "m0" / "gold_check.jsonl"
DEFAULT_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"
TIMEOUT_MS = 30_000


def run_one(conn: psycopg.Connection, sql: str) -> dict[str, object]:
    start = time.perf_counter()
    detail: dict[str, object] = {}
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(f"SET LOCAL statement_timeout = {TIMEOUT_MS}")
            with conn.cursor(name="gold") as cur:
                cur.execute(sql)
                rows = cur.fetchall()
        outcome = "rows" if rows else "empty"
        detail = {"row_count": len(rows)}
    except psycopg.errors.QueryCanceled:
        outcome = "timeout"
    except psycopg.Error as exc:
        outcome = "error"
        detail = {"error": f"{type(exc).__name__}: {str(exc).splitlines()[0]}"}
    return {"outcome": outcome, "seconds": round(time.perf_counter() - start, 3), **detail}


def main() -> None:
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    questions = [json.loads(line) for line in QUESTIONS.read_text().splitlines()]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    outcomes: Counter[str] = Counter()
    slowest: list[tuple[float, int]] = []
    with psycopg.connect(dsn) as conn, OUT.open("w") as out:
        for q in questions:
            result = {
                "question_id": q["question_id"],
                "db_id": q["db_id"],
                **run_one(conn, q["SQL"]),
            }
            out.write(json.dumps(result) + "\n")
            outcomes[str(result["outcome"])] += 1
            slowest.append((float(str(result["seconds"])), int(q["question_id"])))
            if result["outcome"] in ("error", "timeout"):
                print(f"  {q['question_id']} {q['db_id']}: {result}")
    print(f"{len(questions)} gold queries: {dict(outcomes)}")
    print("slowest (seconds, question_id):", sorted(slowest, reverse=True)[:5])
    print(f"details: {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
