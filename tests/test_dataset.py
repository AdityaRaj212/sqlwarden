"""Loading BIRD questions and the official schema map."""

import json
from pathlib import Path

import pytest

from sqlwarden.evaluation.dataset import load_questions, tables_from_schema_map

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "bird"


def test_schema_map_keeps_table_order_per_database() -> None:
    text = json.dumps(
        {
            "shop": 'CREATE TABLE "orders" ("id" bigint);\nCREATE TABLE "Items" ("x" text);',
            "zoo": 'CREATE TABLE "animal" ("id" bigint);',
        }
    )
    assert tables_from_schema_map(text) == {"shop": ("orders", "Items"), "zoo": ("animal",)}


def test_questions_are_loaded_and_filtered(tmp_path: Path) -> None:
    lines = [
        {
            "question_id": i,
            "db_id": "shop",
            "question": f"q{i}",
            "evidence": "" if i == 1 else "hint",
            "SQL": "SELECT 1",
            "difficulty": "simple",
        }
        for i in range(3)
    ]
    path = tmp_path / "questions.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    questions = load_questions(path, ids=[2, 1])
    # Kept in file order, whatever order the IDs were given in.
    assert [q.question_id for q in questions] == [1, 2]
    assert questions[0].evidence is None  # empty evidence means no hint
    assert questions[1].evidence == "hint"
    assert questions[1].gold_sql == "SELECT 1"


def test_unknown_question_ids_are_an_error(tmp_path: Path) -> None:
    path = tmp_path / "questions.jsonl"
    path.write_text(
        json.dumps(
            {
                "question_id": 0,
                "db_id": "d",
                "question": "q",
                "evidence": "",
                "SQL": "SELECT 1",
                "difficulty": "simple",
            }
        )
        + "\n"
    )
    with pytest.raises(ValueError, match="7"):
        load_questions(path, ids=[0, 7])


@pytest.mark.bird
def test_the_pinned_dataset() -> None:
    questions = load_questions(DATA / "mini_dev_postgresql.jsonl")
    assert [q.question_id for q in questions] == list(range(500))
    tables = tables_from_schema_map((DATA / "baseline_schema_postgresql.json").read_text())
    assert len(tables) == 11
    assert sum(len(t) for t in tables.values()) == 75
    assert {q.db_id for q in questions} == set(tables)
