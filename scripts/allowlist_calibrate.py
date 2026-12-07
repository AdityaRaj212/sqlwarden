"""Calibrate the allowlist and the execution limits on the tuning split only (M2).

For each of the 150 tuning questions, the gold SQL is:
1. checked by the allowlist with its db_id's tables; a legitimate query that is rejected
   shows the allowlist is too narrow (design section 9);
2. run through the executor's own path (EXPLAIN, then the server-side cursor) with
   measuring limits that never stop it, recording the planner's estimated cost, the
   duration, the row count and the result size.

The held-out questions are never read here (ADR 0007, ADR 0013). The chosen limits cite
the summary this script writes; they are not computed by it.

Writes runs/m2/calibration.jsonl (per question) and runs/m2/calibration_summary.json.

Usage: uv run python scripts/allowlist_calibrate.py [DSN]
"""

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from bird_tables import tables_by_db_id

from sqlwarden.config import Limits
from sqlwarden.executor import QueryResult, connect, result_bytes, run_query
from sqlwarden.safety.allowlist import Rejected, check_sql, regenerate

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"
SPLIT = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
OUT = ROOT / "runs" / "m2" / "calibration.jsonl"
SUMMARY = ROOT / "runs" / "m2" / "calibration_summary.json"
DEFAULT_DSN = "postgresql://postgres:sqlwarden_dev_only@127.0.0.1:54318/bird"
SCHEMA = "public"

# Limits that measure without stopping anything (a gold query runs in under 30 s, M0).
MEASURING = Limits(
    statement_timeout_ms=120_000,
    row_limit=10_000_000,
    max_cost=float("inf"),
    max_result_bytes=10**12,
)


def tuning_questions() -> list[dict[str, Any]]:
    tuning = set(json.loads(SPLIT.read_text())["tuning"])
    lines = (DATA / "mini_dev_postgresql.jsonl").read_text().splitlines()
    return [q for q in map(json.loads, lines) if q["question_id"] in tuning]


def spread(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": ordered[0],
        "median": statistics.median(ordered),
        "p90": ordered[int(0.9 * (len(ordered) - 1))],
        "max": ordered[-1],
    }


def main() -> None:
    dsn = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DSN
    tables = tables_by_db_id()
    questions = tuning_questions()
    rejected: dict[str, list[int]] = defaultdict(list)
    details: Counter[str] = Counter()
    records = []
    with connect(dsn) as conn:
        for q in questions:
            qid, sql = int(q["question_id"]), str(q["SQL"])
            verdict = check_sql(sql, SCHEMA, frozenset(tables[q["db_id"]]))
            record: dict[str, Any] = {"question_id": qid, "db_id": q["db_id"]}
            if isinstance(verdict, Rejected):
                record |= {"allowlist": "rejected", "reason": verdict.reason}
                record["detail"] = verdict.detail
                rejected[verdict.reason].append(qid)
                details[f"{verdict.reason}: {verdict.detail[:60]}"] += 1
                runnable = regenerate(sql, SCHEMA)  # still measured, for the limits
            else:
                record["allowlist"] = "accepted"
                runnable = verdict.sql
            outcome = run_query(conn, runnable, MEASURING)
            if isinstance(outcome, QueryResult):
                record |= {
                    "estimated_cost": outcome.estimated_cost,
                    "duration_ms": outcome.duration_ms,
                    "rows": len(outcome.rows),
                    "result_bytes": result_bytes(outcome.rows),
                }
            else:
                record |= {"failure": outcome.kind, "message": outcome.message}
            records.append(record)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r) + "\n" for r in records))
    measured = [r for r in records if "estimated_cost" in r]
    summary = {
        "questions": len(records),
        "split": "tuning",
        "accepted": sum(r["allowlist"] == "accepted" for r in records),
        "rejected_by_reason": dict(rejected),
        "rejection_details": dict(details),
        "failed_to_run": [r["question_id"] for r in records if "failure" in r],
        "estimated_cost": spread([r["estimated_cost"] for r in measured]),
        "duration_ms": spread([r["duration_ms"] for r in measured]),
        "rows": spread([r["rows"] for r in measured]),
        "result_bytes": spread([r["result_bytes"] for r in measured]),
        "top_cost": sorted(
            ((r["estimated_cost"], r["question_id"]) for r in measured), reverse=True
        )[:5],
        "top_duration_ms": sorted(
            ((r["duration_ms"], r["question_id"]) for r in measured), reverse=True
        )[:5],
    }
    SUMMARY.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"details: {OUT.relative_to(ROOT)}, {SUMMARY.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
