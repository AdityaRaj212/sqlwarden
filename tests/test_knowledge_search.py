"""The M10 search test's rules, fixed in ADR 0032 before any run."""

import pytest

from sqlwarden.evaluation.knowledge_search import (
    choose_k,
    decide,
    embedding_ranking,
    hit_rates,
    hits_at,
    keyword_ranking,
    rrf,
)
from sqlwarden.knowledge import Entry, KeywordIndex


def test_keyword_ranking_lists_only_entries_that_share_a_word() -> None:
    entries = (Entry("A", "refund policy"), Entry("B", "shipping time"), Entry("C", "refund rate"))
    assert keyword_ranking(KeywordIndex(entries), "refund policy?") == [0, 2]


def test_embedding_ranking_orders_every_entry_by_similarity() -> None:
    assert embedding_ranking([1.0, 0.0], [[0.0, 1.0], [1.0, 0.1], [1.0, 1.0]]) == [1, 2, 0]


def test_rrf_adds_one_over_sixty_plus_rank_from_each_list() -> None:
    keyword, meaning = [0, 2], [1, 2, 0]
    # 0: 1/61 + 1/63; 1: 1/61; 2: 1/62 + 1/62
    assert rrf(keyword, meaning) == [0, 2, 1]
    assert rrf([], [1, 0]) == [1, 0]  # keyword found nothing: meaning's order


def test_ties_keep_the_lower_index_first() -> None:
    assert rrf([0], [1]) == [0, 1]


def test_hits_at_k() -> None:
    rankings = {1: [4, 2, 9], 2: [], 3: [7]}
    targets = {1: 2, 2: 5, 3: 7}
    assert hits_at(rankings, targets, 1) == {1: False, 2: False, 3: True}
    assert hits_at(rankings, targets, 3) == {1: True, 2: False, 3: True}
    assert hit_rates(rankings, targets) == {1: 1 / 3, 3: 2 / 3, 5: 2 / 3}


@pytest.mark.parametrize(
    ("rates", "k"),
    [
        ({1: 0.50, 3: 0.70, 5: 0.71}, 3),  # 3 is within 2 points of the best
        ({1: 0.69, 3: 0.70, 5: 0.71}, 1),  # 1 is within 2 points: the smallest wins
        ({1: 0.50, 3: 0.60, 5: 0.70}, 5),
        ({1: 0.70, 3: 0.70, 5: 0.70}, 1),
    ],
)
def test_the_smallest_k_within_two_points_of_the_best(rates: dict[int, float], k: int) -> None:
    assert choose_k(rates) == k


def hits(*right: int, n: int = 40) -> dict[int, bool]:
    return {q: q in right for q in range(n)}


def test_a_challenger_must_win_at_p_below_0_025() -> None:
    keyword = hits(*range(10))
    better = hits(*range(10), *range(10, 20))  # 10 more, none fewer: p = 0.002
    slightly = hits(*range(10), 10, 11, 12)  # 3 more: p = 0.25
    result = decide(keyword, {"embeddings": better, "hybrid": slightly})
    assert result.winner == "embeddings"
    assert result.challengers["embeddings"].wins and not result.challengers["hybrid"].wins
    assert result.challengers["embeddings"].only_challenger == 10
    assert result.challengers["embeddings"].p == pytest.approx(0.001953125)


def test_no_challenger_passes_so_keyword_stays() -> None:
    keyword = hits(*range(10))
    assert decide(keyword, {"embeddings": keyword, "hybrid": hits(*range(12))}).winner == "keyword"


def test_a_challenger_that_is_measurably_worse_does_not_win() -> None:
    keyword = hits(*range(20))
    assert decide(keyword, {"embeddings": hits(), "hybrid": keyword}).winner == "keyword"


def test_both_pass_more_hits_wins_and_a_tie_goes_to_embeddings() -> None:
    keyword = hits()
    many, more = hits(*range(15)), hits(*range(16))
    assert decide(keyword, {"embeddings": many, "hybrid": more}).winner == "hybrid"
    assert decide(keyword, {"embeddings": many, "hybrid": many}).winner == "embeddings"


def test_the_threshold_is_five_percent_shared_by_the_challengers() -> None:
    keyword = hits(*range(10))
    eight_more = hits(*range(18))  # 8 more, none fewer: p = 0.0078
    two = decide(keyword, {"embeddings": eight_more, "hybrid": keyword})
    six = decide(
        keyword,
        {f"{method}:{model}": eight_more if model == "a" else keyword
         for model in ("a", "b", "c") for method in ("embeddings", "hybrid")},
    )  # fmt: skip
    assert two.challengers["embeddings"].alpha == pytest.approx(0.025)
    assert six.challengers["embeddings:a"].alpha == pytest.approx(0.05 / 6)
    assert two.winner == "embeddings" and six.winner == "embeddings:a"
    nine_more = hits(*range(19))  # p = 0.0039, under 0.05 / 6
    assert decide(keyword, {"hybrid:x": nine_more, "embeddings:y": eight_more}).winner == "hybrid:x"


def test_with_several_models_a_tie_still_prefers_embeddings_alone() -> None:
    keyword, better = hits(), hits(*range(15))
    winner = decide(keyword, {"hybrid:a": better, "embeddings:b": better, "embeddings:a": better})
    assert winner.winner == "embeddings:b"
