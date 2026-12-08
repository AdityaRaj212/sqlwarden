"""BIRD Mini-Dev questions and the tables of each database (ADR 0013).

All 11 BIRD databases share one PostgreSQL schema (docs/verification.md), so which
tables belong to which `db_id` comes from the official schema map that ships with the
baseline prompts.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_CREATE_TABLE = re.compile(r'CREATE TABLE "([^"]+)"')


@dataclass(frozen=True)
class BirdQuestion:
    question_id: int
    db_id: str
    question: str
    evidence: str | None  # BIRD's hint; None when the dataset gives none
    gold_sql: str
    difficulty: str


def load_questions(path: Path, ids: Iterable[int] | None = None) -> list[BirdQuestion]:
    """Questions in file order; with `ids`, only those, and every one must exist."""
    questions = [
        BirdQuestion(
            question_id=int(row["question_id"]),
            db_id=str(row["db_id"]),
            question=str(row["question"]),
            evidence=str(row["evidence"]) or None,
            gold_sql=str(row["SQL"]),
            difficulty=str(row["difficulty"]),
        )
        for row in map(json.loads, path.read_text().splitlines())
    ]
    if ids is None:
        return questions
    wanted = set(ids)
    missing = wanted - {q.question_id for q in questions}
    if missing:
        raise ValueError(f"question IDs not in {path.name}: {sorted(missing)}")
    return [q for q in questions if q.question_id in wanted]


def tables_from_schema_map(text: str) -> dict[str, tuple[str, ...]]:
    """db_id -> its tables, in the order the schema map lists them."""
    schema_map: dict[str, str] = json.loads(text)
    return {db_id: tuple(_CREATE_TABLE.findall(ddl)) for db_id, ddl in schema_map.items()}
