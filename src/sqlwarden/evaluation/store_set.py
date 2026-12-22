"""The store test set's questions and its freeze (ADR 0042).

The questions live in `data/store/questions.yaml`, the business definitions they use in
`data/store/semantic/store.knowledge.md`. Once the owner has reviewed them, the SHA-256 of
both files goes into `data/store/FROZEN`; `frozen_problem` says why a run must not start,
so nothing is measured on a set that changed after the freeze.
"""

import hashlib
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from sqlwarden.evaluation.dataset import BirdQuestion

DB_ID = "store"
KINDS = ("lookup", "aggregate", "join", "advanced", "business")
DIFFICULTIES = ("simple", "moderate", "challenging")


def load_store_questions(path: Path) -> list[BirdQuestion]:
    """Every question, in file order, checked for shape. There are no hints."""
    entries: list[dict[str, Any]] = yaml.safe_load(path.read_text())
    questions, seen = [], set()
    for entry in entries:
        if set(entry) != {"id", "difficulty", "kind", "question", "sql"}:
            raise ValueError(f"question {entry.get('id')}: fields {sorted(entry)}")
        if entry["id"] in seen:
            raise ValueError(f"question {entry['id']} appears twice")
        if entry["kind"] not in KINDS or entry["difficulty"] not in DIFFICULTIES:
            raise ValueError(f"question {entry['id']}: unknown kind or difficulty")
        seen.add(entry["id"])
        questions.append(
            BirdQuestion(
                question_id=int(entry["id"]),
                db_id=DB_ID,
                question=str(entry["question"]).strip(),
                evidence=None,
                gold_sql=str(entry["sql"]).strip(),
                difficulty=str(entry["difficulty"]),
            )
        )
    return questions


def kinds(path: Path) -> dict[int, str]:
    """Question id -> kind, for reporting results by kind."""
    return {int(e["id"]): str(e["kind"]) for e in yaml.safe_load(path.read_text())}


def set_digest(questions: Path, knowledge: Path) -> str:
    """One SHA-256 over the question file and the knowledge file."""
    h = hashlib.sha256()
    for path in (questions, knowledge):
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def frozen_problem(questions: Path, knowledge: Path, frozen: Path) -> str | None:
    """Why the set may not be run, or None if it is the frozen one."""
    if not frozen.exists():
        return (
            f"the store set is not frozen yet ({frozen.name} is missing): "
            "the owner reviews it first"
        )
    recorded = frozen.read_text().split()[0]
    found = set_digest(questions, knowledge)
    if recorded != found:
        return f"the store set changed after it was frozen ({found[:12]}, frozen {recorded[:12]})"
    return None
