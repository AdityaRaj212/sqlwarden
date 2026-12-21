"""BIRD's hints as knowledge files, for the M10 runs (ADR 0032)."""

from sqlwarden.evaluation.dataset import BirdQuestion
from sqlwarden.evaluation.hints import entry_heading, hint_of, knowledge_files
from sqlwarden.knowledge import parse_knowledge


def q(qid: int, db: str, evidence: str | None) -> BirdQuestion:
    return BirdQuestion(qid, db, f"question {qid}", evidence, "SELECT 1", "simple")


QUESTIONS = [
    q(7, "shop", "refund means status = 'R'"),
    q(8, "shop", "  VIP refers to spend > 1000  "),
    q(9, "shop", None),
    q(10, "shop", "refund means status = 'R'"),  # the same hint as question 7
    q(11, "zoo", "big cat refers to lion or tiger"),
    q(12, "zoo", "   "),  # blank: no hint
]


def test_one_file_per_database_with_each_distinct_hint_once() -> None:
    files = knowledge_files(QUESTIONS)
    assert set(files) == {"shop", "zoo"}
    shop = parse_knowledge(files["shop"], "shop.knowledge.md")
    assert sorted(e.text for e in shop) == [
        "VIP refers to spend > 1000",
        "refund means status = 'R'",
    ]
    assert [e.text for e in parse_knowledge(files["zoo"], "f")] == [
        "big cat refers to lion or tiger"
    ]


def test_headings_depend_only_on_the_hint_so_carry_no_question_number() -> None:
    for text in knowledge_files(QUESTIONS).values():
        for entry in parse_knowledge(text, "f"):
            assert entry.heading == entry_heading(entry.text)
    assert entry_heading("x") == entry_heading("x")
    assert entry_heading("x") != entry_heading("y")
    assert entry_heading("x").startswith("Note ")


def test_the_order_is_shuffled_but_fixed() -> None:
    many = [q(i, "big", f"hint number {i}") for i in range(40)]
    texts = [e.text for e in parse_knowledge(knowledge_files(many)["big"], "f")]
    assert texts != [f"hint number {i}" for i in range(40)]  # not the questions' order
    assert knowledge_files(many) == knowledge_files(list(reversed(many)))  # nor the input's


def test_a_questions_hint_is_found_by_its_text() -> None:
    assert hint_of(QUESTIONS[1]) == "VIP refers to spend > 1000"
    assert hint_of(QUESTIONS[2]) is None
    assert hint_of(QUESTIONS[5]) is None
