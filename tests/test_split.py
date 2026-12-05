import random
from collections import Counter

import pytest

from sqlwarden.evaluation.split import Question, stratified_split

# Shaped like the Mini-Dev PostgreSQL release: uneven strata, several of size 1 or 2.
STRATA = {
    ("card_games", "challenging"): 60,
    ("card_games", "moderate"): 7,
    ("card_games", "simple"): 2,
    ("financial", "challenging"): 41,
    ("financial", "moderate"): 4,
    ("financial", "simple"): 1,
    ("toxicology", "challenging"): 30,
    ("toxicology", "simple"): 2,
    ("superhero", "moderate"): 1,
}


def make_questions() -> list[Question]:
    questions = []
    next_id = 0
    for (db_id, difficulty), count in STRATA.items():
        for _ in range(count):
            questions.append(Question(next_id, db_id, difficulty))
            next_id += 1
    return questions


def test_same_inputs_give_the_same_split() -> None:
    assert stratified_split(make_questions(), 30, seed=7) == stratified_split(
        make_questions(), 30, seed=7
    )


def test_input_order_does_not_matter() -> None:
    shuffled = make_questions()
    random.Random(1).shuffle(shuffled)  # noqa: S311 (test data, not security)
    assert stratified_split(shuffled, 30, seed=7) == stratified_split(make_questions(), 30, seed=7)


def test_different_seed_gives_a_different_split() -> None:
    assert stratified_split(make_questions(), 30, seed=7) != stratified_split(
        make_questions(), 30, seed=8
    )


def test_split_is_disjoint_and_complete() -> None:
    questions = make_questions()
    split = stratified_split(questions, 30, seed=7)
    assert not set(split.tuning) & set(split.held_out)
    assert set(split.tuning) | set(split.held_out) == {q.question_id for q in questions}


def test_total_tuning_size_is_the_rounded_share() -> None:
    questions = make_questions()  # 148 questions; 30% is 44.4
    assert len(stratified_split(questions, 30, seed=7).tuning) == 44


def test_each_stratum_gets_floor_or_ceiling_of_its_share() -> None:
    questions = make_questions()
    split = stratified_split(questions, 30, seed=7)
    by_id = {q.question_id: q for q in questions}
    tuned = Counter((by_id[i].db_id, by_id[i].difficulty) for i in split.tuning)
    for stratum, size in STRATA.items():
        exact = size * 30 / 100
        assert int(exact) <= tuned[stratum] <= int(exact) + 1, stratum


def test_rejects_duplicate_ids() -> None:
    questions = [*make_questions(), Question(0, "financial", "simple")]
    with pytest.raises(ValueError, match="duplicate"):
        stratified_split(questions, 30, seed=7)


@pytest.mark.parametrize("percent", [0, 100, -5, 120])
def test_rejects_percent_outside_1_to_99(percent: int) -> None:
    with pytest.raises(ValueError, match="percent"):
        stratified_split(make_questions(), percent, seed=7)
