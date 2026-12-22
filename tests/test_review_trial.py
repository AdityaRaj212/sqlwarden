"""Choosing the reviewer model from its verdicts on saved answers (ADR 0033)."""

from sqlwarden.evaluation.review_trial import Tally, choose, tally


def verdicts(*pairs: tuple[bool, str]) -> list[dict[str, object]]:
    return [{"correct": c, "verdict": v} for c, v in pairs]


def test_tally_counts_rejections_of_right_and_wrong_answers() -> None:
    found = tally(
        "m",
        verdicts(
            (True, "accept"),
            (True, "reject"),
            (False, "reject"),
            (False, "reject"),
            (False, "accept"),
            (True, "unreadable"),
        ),
        cost_usd=0.5,
    )
    assert found == Tally("m", right=3, wrong=3, right_rejected=1, wrong_rejected=2,
                          unreadable=1, cost_usd=0.5)  # fmt: skip
    assert found.difference == 1


def t(model: str, wrong_rejected: int, right_rejected: int, cost: float = 1.0) -> Tally:
    return Tally(model, 10, 10, right_rejected, wrong_rejected, 0, cost)


def test_the_larger_difference_wins() -> None:
    assert choose([t("a", 5, 1), t("b", 6, 1)]) == "b"


def test_no_difference_above_zero_means_no_reviewer() -> None:
    assert choose([t("a", 3, 3), t("b", 2, 4)]) is None


def test_a_tie_goes_to_the_cheaper_model() -> None:
    assert choose([t("a", 5, 1, cost=2.0), t("b", 6, 2, cost=0.3)]) == "b"
    assert choose([t("a", 5, 1, cost=0.3), t("b", 6, 2, cost=0.3)]) == "a"  # then given order
