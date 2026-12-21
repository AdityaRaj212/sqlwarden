"""Write BIRD's hints as knowledge files, one per database (plan M10 task 2, ADR 0032).

Every distinct hint of the 500 Mini-Dev questions becomes an entry of
data/bird/semantic/<db_id>.knowledge.md, shuffled, under a heading that is a hash of its
text (sqlwarden.evaluation.hints). The files are drawn from BIRD's data, so they are not
committed, like the other BIRD semantic files.

The agent reads them only when its `knowledge` setting is on, so runs without it are
unaffected; evaluate.py's `--hints` option says how each run uses the hints.

Usage: uv run python scripts/bird_knowledge.py [--check]
  --check: exit 1 if a file is missing or differs from what would be written.
"""

import argparse
import sys
from pathlib import Path

from sqlwarden.evaluation.dataset import load_questions
from sqlwarden.evaluation.hints import knowledge_files
from sqlwarden.knowledge import knowledge_path, parse_knowledge

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
SEMANTIC_DIR = ROOT / "data" / "bird" / "semantic"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    files = knowledge_files(load_questions(QUESTIONS))
    stale = []
    for db_id, text in files.items():
        path = knowledge_path(SEMANTIC_DIR, db_id)
        entries = parse_knowledge(text, path.name)  # the agent must be able to read it
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(path.name)
            continue
        path.write_text(text)
        print(f"{path.relative_to(ROOT)}: {len(entries)} entries")
    if stale:
        print(f"missing or different: {', '.join(stale)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
