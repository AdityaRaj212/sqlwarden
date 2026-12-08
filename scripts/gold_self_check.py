"""Score every gold query against itself (plan M3 acceptance).

Each of the 500 gold queries runs twice on the evaluation's trusted gold path (the
read-only role, a READ ONLY transaction, the gold limits) and the two results are
scored with the evaluation scorer. Every question should be `correct`. A failure means
the gold SQL errors, is cut off by the evaluation limits, or is not deterministic, and
the harness could not score that question fairly. Exceptions are listed.

No model and no allowlist are involved, so this reveals nothing about how the system
does on held-out questions; it checks the harness and the gold data.

Writes runs/m3/gold_self_check.jsonl, in the record format scripts/official_scorer_check.py
reads, so the same pairs can be run through the official scorer.

Usage: uv run python scripts/gold_self_check.py
Needs BIRD_READER_DSN (default: the development bird_reader role).
"""

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from sqlwarden.evaluation.dataset import load_questions
from sqlwarden.evaluation.scorer import GOLD_LIMITS, compare, run_gold
from sqlwarden.executor import QueryFailure, connect

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
OUT = ROOT / "runs" / "m3" / "gold_self_check.jsonl"
DEFAULT_DSN = "postgresql://bird_reader:bird_reader_dev_only@127.0.0.1:54318/bird"


def main() -> None:
    dsn = os.environ.get("BIRD_READER_DSN", DEFAULT_DSN)
    records = []
    with connect(dsn) as conn:
        for q in load_questions(QUESTIONS):
            first = run_gold(conn, q.gold_sql, GOLD_LIMITS)
            second = run_gold(conn, q.gold_sql, GOLD_LIMITS)
            record: dict[str, Any] = {
                "question_id": q.question_id,
                "db_id": q.db_id,
                "difficulty": q.difficulty,
                "sql_executed": q.gold_sql,
                "gold_sql": q.gold_sql,
            }
            if isinstance(first, QueryFailure):
                record |= {"outcome": f"gold_{first.kind}", "message": first.message}
            elif isinstance(second, QueryFailure):
                record |= {"outcome": f"gold_{second.kind}", "message": second.message}
            elif first.truncated or second.truncated:
                record["outcome"] = "gold_truncated"
            else:
                record["outcome"] = compare(first, second)
                record["rows"] = len(first.rows)
                record["ms"] = max(first.duration_ms, second.duration_ms)
            record["correct"] = record["outcome"] == "correct"
            records.append(record)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r) + "\n" for r in records))
    outcomes = Counter(str(r["outcome"]) for r in records)
    exceptions = [r for r in records if not r["correct"]]
    print(f"{len(records)} gold queries scored against themselves: {dict(outcomes)}")
    print(f"largest result: {max(int(r.get('rows', 0)) for r in records)} rows; "
          f"slowest run: {max(int(r.get('ms', 0)) for r in records)} ms")  # fmt: skip
    for r in exceptions:
        print(f"  exception: question {r['question_id']}: {r['outcome']} {r.get('message', '')}")
    print(f"details: {OUT.relative_to(ROOT)}")
    sys.exit(1 if exceptions else 0)


if __name__ == "__main__":
    main()
