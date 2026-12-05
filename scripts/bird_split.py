"""Create, or check, the fixed tuning/held-out split of BIRD Mini-Dev PostgreSQL.

The split was created once, before any tuning, and is committed. It contains only
question IDs; the questions themselves stay in data/bird/ (CC BY-SA 4.0, not committed).
Never regenerate it with different settings: that would leak held-out questions.

Usage:
    uv run python scripts/bird_split.py --check   # verify the committed file
    uv run python scripts/bird_split.py --write   # only for the initial creation
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from sqlwarden.evaluation.split import Question, stratified_split

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "bird" / "mini_dev_postgresql.jsonl"
SPLIT_FILE = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"

QUESTIONS_SHA256 = "ff8b561724d8e643bc906434e9e612cc43a782a385764f1c288ffe82c73cbc2c"
HF_REVISION = "5b256b5a9c17478f06ed6912612e9a14d17065c8"
TUNING_PERCENT = 30
SEED = 20261204


def build() -> dict[str, object]:
    raw = QUESTIONS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != QUESTIONS_SHA256:
        sys.exit(f"{QUESTIONS} does not match the pinned hash; run scripts/bird_fetch.py")
    rows = [json.loads(line) for line in raw.decode().splitlines()]
    split = stratified_split(
        (Question(r["question_id"], r["db_id"], r["difficulty"]) for r in rows),
        TUNING_PERCENT,
        SEED,
    )
    return {
        "dataset": "birdsql/bird_mini_dev, data/mini_dev_postgresql.jsonl",
        "revision": HF_REVISION,
        "questions_sha256": QUESTIONS_SHA256,
        "method": "stratified by (db_id, difficulty), largest remainder, seeded shuffle",
        "tuning_percent": TUNING_PERCENT,
        "seed": SEED,
        "tuning": list(split.tuning),
        "held_out": list(split.held_out),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()

    expected = build()
    if args.write:
        if SPLIT_FILE.exists():
            sys.exit(f"{SPLIT_FILE} exists; the split is fixed and must not be rewritten")
        SPLIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        SPLIT_FILE.write_text(json.dumps(expected, indent=2) + "\n")
        print(f"wrote {SPLIT_FILE.relative_to(ROOT)}")
        return
    if json.loads(SPLIT_FILE.read_text()) != expected:
        sys.exit("the committed split does not match the question file and settings")
    print("split matches the question file and settings")


if __name__ == "__main__":
    main()
