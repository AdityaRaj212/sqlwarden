"""Freeze the store test set after the owner's review (ADR 0042).

Writes data/store/FROZEN: the SHA-256 of the question file and the knowledge file, the
date, and who approved it. From then on scripts/evaluate.py --dataset store runs only
on exactly these files. Refuses to overwrite an existing freeze.

Usage: uv run python scripts/store_freeze.py "<who approved it>"
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlwarden.evaluation.store_set import load_store_questions, set_digest

STORE = Path(__file__).resolve().parent.parent / "data" / "store"
QUESTIONS, KNOWLEDGE = STORE / "questions.yaml", STORE / "semantic" / "store.knowledge.md"
FROZEN = STORE / "FROZEN"


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        sys.exit('usage: store_freeze.py "<who approved it>"')
    if FROZEN.exists():
        sys.exit(f"{FROZEN.name} exists: the set is already frozen")
    count = len(load_store_questions(QUESTIONS))  # refuses a malformed file
    digest = set_digest(QUESTIONS, KNOWLEDGE)
    today = datetime.now(UTC).date().isoformat()
    FROZEN.write_text(f"{digest}  {count} questions, frozen {today}, approved by {sys.argv[1]}\n")
    print(f"frozen: {digest}")


if __name__ == "__main__":
    main()
