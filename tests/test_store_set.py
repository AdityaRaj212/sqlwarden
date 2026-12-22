"""The store test set's question file and freeze (ADR 0042)."""

from pathlib import Path

import pytest

from sqlwarden.evaluation.store_set import (
    frozen_problem,
    kinds,
    load_store_questions,
    set_digest,
)

DATA = Path(__file__).resolve().parent.parent / "data" / "store"
QUESTIONS = DATA / "questions.yaml"
KNOWLEDGE = DATA / "semantic" / "store.knowledge.md"


def test_the_set_has_100_questions_without_hints() -> None:
    questions = load_store_questions(QUESTIONS)
    assert [q.question_id for q in questions] == list(range(1, 101))
    assert all(q.evidence is None and q.db_id == "store" for q in questions)


def test_about_15_questions_use_business_terms() -> None:
    assert sum(k == "business" for k in kinds(QUESTIONS).values()) == 15


def test_a_malformed_entry_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text("- {id: 1, difficulty: simple, kind: lookup, question: q, sql: s, hint: h}\n")
    with pytest.raises(ValueError, match="fields"):
        load_store_questions(path)
    path.write_text(
        "- {id: 1, difficulty: simple, kind: lookup, question: q, sql: s}\n"
        "- {id: 1, difficulty: simple, kind: lookup, question: q, sql: s}\n"
    )
    with pytest.raises(ValueError, match="twice"):
        load_store_questions(path)


def copies(tmp_path: Path) -> tuple[Path, Path, Path]:
    questions, knowledge = tmp_path / "questions.yaml", tmp_path / "store.knowledge.md"
    questions.write_text(QUESTIONS.read_text())
    knowledge.write_text(KNOWLEDGE.read_text())
    return questions, knowledge, tmp_path / "FROZEN"


def test_an_unfrozen_set_may_not_run(tmp_path: Path) -> None:
    questions, knowledge, frozen = copies(tmp_path)
    assert "not frozen" in str(frozen_problem(questions, knowledge, frozen))


def test_the_frozen_set_may_run_and_any_change_stops_it(tmp_path: Path) -> None:
    questions, knowledge, frozen = copies(tmp_path)
    frozen.write_text(set_digest(questions, knowledge) + "  frozen by the owner\n")
    assert frozen_problem(questions, knowledge, frozen) is None
    knowledge.write_text(knowledge.read_text() + "\n## A new term\nAdded later.\n")
    assert "changed after it was frozen" in str(frozen_problem(questions, knowledge, frozen))
